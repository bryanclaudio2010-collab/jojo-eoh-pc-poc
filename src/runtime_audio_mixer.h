#ifndef BB_RUNTIME_AUDIO_MIXER_H
#define BB_RUNTIME_AUDIO_MIXER_H

#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>

enum { AUDIO_RATE = 48000, AUDIO_PORTS = 25, AUDIO_CHANNELS = 8, AUDIO_BLOCK = 2048 };

typedef struct {
    float *samples;
    unsigned capacity, block;
    atomic_uint read_frame, write_frame;
    unsigned fade_in;
    bool playing;
} AudioVoice;

typedef struct {
    AudioVoice voices[AUDIO_PORTS];
    int channels;
    atomic_uint quantum;
    atomic_uint_fast64_t submitted, consumed, underruns, missing, dropped, clipped, late;
} AudioMixer;

typedef struct {
    int channels;
    bool floating, standard_order;
    int32_t volume[AUDIO_CHANNELS];
} AudioInput;

/* Open/close require the render thread to be excluded. A single producer
 * publishes each complete block. Only the render thread advances read_frame. */
bool audio_voice_open(AudioMixer *mixer, unsigned port, unsigned frames);
void audio_voice_close(AudioMixer *mixer, unsigned port);
unsigned audio_voice_queued(const AudioVoice *voice);
unsigned audio_voice_target(const AudioMixer *mixer, const AudioVoice *voice);
bool audio_voice_submit(AudioMixer *mixer, unsigned port, const AudioInput *input,
                        const void *data);
void audio_mix_render(AudioMixer *mixer, float *output, unsigned frames, unsigned quantum);
void audio_mix_discard(AudioMixer *mixer);
void audio_pcm_frame(float *samples, const AudioInput *input, const void *data, unsigned frame);

#endif
