#include "runtime_audio_mixer.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

enum { FADE_FRAMES = 32 };

static unsigned min_frames(unsigned a, unsigned b) { return a < b ? a : b; }

bool audio_voice_open(AudioMixer *mixer, unsigned port, unsigned frames) {
    AudioVoice *voice = &mixer->voices[port];
    unsigned capacity = 4096;
    while (capacity < 4 * frames) capacity *= 2;
    voice->samples = malloc((size_t)capacity * (size_t)mixer->channels * sizeof(float));
    if (!voice->samples) return false;
    voice->capacity = capacity;
    voice->block = frames;
    atomic_store_explicit(&voice->read_frame, 0, memory_order_relaxed);
    atomic_store_explicit(&voice->write_frame, 0, memory_order_relaxed);
    voice->playing = false;
    voice->fade_in = 0;
    return true;
}

void audio_voice_close(AudioMixer *mixer, unsigned port) {
    AudioVoice *voice = &mixer->voices[port];
    free(voice->samples);
    voice->samples = NULL;
}

unsigned audio_voice_queued(const AudioVoice *voice) {
    unsigned write = atomic_load_explicit(&voice->write_frame, memory_order_relaxed);
    unsigned read = atomic_load_explicit(&voice->read_frame, memory_order_acquire);
    return write - read;
}

unsigned audio_voice_target(const AudioMixer *mixer, const AudioVoice *voice) {
    unsigned quantum = atomic_load_explicit(&mixer->quantum, memory_order_relaxed);
    unsigned lead = quantum > voice->block ? quantum : voice->block;
    return min_frames(lead + voice->block, voice->capacity - voice->block);
}

void audio_pcm_frame(float *samples, const AudioInput *input, const void *data, unsigned frame) {
    /* Canonical order is FL FR FC LFE BL BR SL SR. Legacy ports swap the back and side pairs. */
    static const int legacy_order[] = {0, 1, 2, 3, 6, 7, 4, 5};
    int channels = input->channels;
    for (int channel = 0; channel < channels; ++channel) {
        size_t index = (size_t)frame * (size_t)channels + (size_t)channel;
        float sample;
        if (input->floating) {
            memcpy(&sample, (const char *)data + index * sizeof(float), sizeof(float));
            if (!isfinite(sample)) sample = 0;
        } else {
            int16_t value;
            memcpy(&value, (const char *)data + index * sizeof(value), sizeof(value));
            sample = value / 32768.0f;
        }
        int target = channels == 8 && !input->standard_order ? legacy_order[channel] : channel;
        samples[target] = sample * (input->volume[channel] / 32768.0f);
    }
}

static void map_speakers(float *dst, int channels, const float *src, int inputs) {
    const float surround_gain = 0.70710678f;
    if (inputs <= 2) {
        dst[0] = src[0];
        dst[1] = src[inputs - 1];
        for (int c = 2; c < channels; ++c) dst[c] = 0;
    } else if (channels == 2) {
        dst[0] = src[0] + surround_gain * (src[2] + src[4] + src[6]);
        dst[1] = src[1] + surround_gain * (src[2] + src[5] + src[7]);
    } else if (channels == 6) {
        memcpy(dst, src, 4 * sizeof(float));
        dst[4] = src[6] + surround_gain * src[4];
        dst[5] = src[7] + surround_gain * src[5];
    } else {
        memcpy(dst, src, AUDIO_CHANNELS * sizeof(float));
    }
}

bool audio_voice_submit(AudioMixer *mixer, unsigned port, const AudioInput *input,
                        const void *data) {
    AudioVoice *voice = &mixer->voices[port];
    unsigned write = atomic_load_explicit(&voice->write_frame, memory_order_relaxed);
    unsigned read = atomic_load_explicit(&voice->read_frame, memory_order_acquire);
    unsigned frames = voice->block;
    if (voice->capacity - (write - read) < frames) {
        atomic_fetch_add_explicit(&mixer->dropped, frames, memory_order_relaxed);
        return false;
    }
    for (unsigned f = 0; f < frames; ++f) {
        unsigned slot = (write + f) & (voice->capacity - 1);
        float *dst = voice->samples + (size_t)slot * (size_t)mixer->channels;
        float src[AUDIO_CHANNELS];
        audio_pcm_frame(src, input, data, f);
        map_speakers(dst, mixer->channels, src, input->channels);
    }
    atomic_store_explicit(&voice->write_frame, write + frames, memory_order_release);
    atomic_fetch_add_explicit(&mixer->submitted, frames, memory_order_relaxed);
    return true;
}

static unsigned mix_voice(AudioMixer *mixer, AudioVoice *voice, float *output, unsigned frames) {
    unsigned read = atomic_load_explicit(&voice->read_frame, memory_order_relaxed);
    unsigned write = atomic_load_explicit(&voice->write_frame, memory_order_acquire);
    unsigned available = write - read;
    if (!voice->playing) {
        if (available < audio_voice_target(mixer, voice)) return 0;
        voice->playing = true;
        voice->fade_in = FADE_FRAMES;
    }
    unsigned count = min_frames(available, frames);
    /* Fade at a known discontinuity, including a draw that exactly drains a queue. */
    unsigned fade_out = count == available ? min_frames(count, FADE_FRAMES) : 0;
    for (unsigned f = 0; f < count; ++f) {
        unsigned slot = (read + f) & (voice->capacity - 1);
        float *dst = output + (size_t)f * (size_t)mixer->channels;
        const float *src = voice->samples + (size_t)slot * (size_t)mixer->channels;
        float gain = 1;
        if (voice->fade_in) gain = (float)(FADE_FRAMES - --voice->fade_in) / FADE_FRAMES;
        if (fade_out && count - f <= fade_out) gain *= (float)(count - f - 1) / (float)fade_out;
        for (int c = 0; c < mixer->channels; ++c) dst[c] += src[c] * gain;
    }
    atomic_store_explicit(&voice->read_frame, read + count, memory_order_release);
    if (count == available) {
        voice->playing = false;
        atomic_fetch_add_explicit(&mixer->underruns, 1, memory_order_relaxed);
        atomic_fetch_add_explicit(&mixer->missing, frames - count, memory_order_relaxed);
    }
    return count;
}

void audio_mix_render(AudioMixer *mixer, float *output, unsigned frames, unsigned quantum) {
    atomic_store_explicit(&mixer->quantum, min_frames(quantum, AUDIO_BLOCK), memory_order_relaxed);
    size_t samples = (size_t)frames * (size_t)mixer->channels;
    memset(output, 0, samples * sizeof(float));
    unsigned consumed = 0, clipped = 0;
    for (unsigned i = 0; i < AUDIO_PORTS; ++i) {
        AudioVoice *voice = &mixer->voices[i];
        if (voice->samples) consumed += mix_voice(mixer, voice, output, frames);
    }
    for (size_t i = 0; i < samples; ++i) {
        if (isnan(output[i])) {
            output[i] = 0;
            ++clipped;
        } else if (output[i] > 1 || output[i] < -1) {
            output[i] = output[i] > 1 ? 1 : -1;
            ++clipped;
        }
    }
    atomic_fetch_add_explicit(&mixer->consumed, consumed, memory_order_relaxed);
    atomic_fetch_add_explicit(&mixer->clipped, clipped, memory_order_relaxed);
}

void audio_mix_discard(AudioMixer *mixer) {
    for (unsigned i = 0; i < AUDIO_PORTS; ++i) {
        AudioVoice *voice = &mixer->voices[i];
        if (!voice->samples) continue;
        unsigned pending = audio_voice_queued(voice);
        unsigned read = atomic_load_explicit(&voice->read_frame, memory_order_relaxed);
        atomic_store_explicit(&voice->read_frame, read + pending, memory_order_release);
        voice->playing = false;
        atomic_fetch_add_explicit(&mixer->dropped, pending, memory_order_relaxed);
    }
}
