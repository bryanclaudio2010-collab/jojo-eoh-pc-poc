#include "runtime_audio_backend.h"

#include <SDL3/SDL.h>
#include <inttypes.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { POLL_MS = 500, RETRY_MS = 1000, MIX_FRAMES = 1024 };
static const uint64_t stall_ns = UINT64_C(2000000000);
static const uint64_t report_ns = UINT64_C(5000000000);

static struct {
    pthread_mutex_t lock;
    AudioMixer *mixer;
    SDL_AudioStream *stream;
    SDL_Semaphore *quit;
    SDL_Thread *worker;
    bool initialized, stats;
    atomic_bool active, put_failed;
    atomic_uint_fast64_t last_pull, max_callback_ns, frames, failures;
} backend = { .lock = PTHREAD_MUTEX_INITIALIZER };

static int speaker_count(void) {
    const char *mode = getenv("BB_SPEAKERS");
    if (mode && (!strcmp(mode, "7.1") || !strcmp(mode, "8"))) return 8;
    if (mode && (!strcmp(mode, "5.1") || !strcmp(mode, "6"))) return 6;
    if (mode && (!strcmp(mode, "stereo") || !strcmp(mode, "2"))) return 2;
    SDL_AudioSpec spec = {0};
    if (backend.initialized && SDL_GetAudioDeviceFormat(SDL_AUDIO_DEVICE_DEFAULT_PLAYBACK, &spec, NULL)) {
        if (spec.channels >= 8) return 8;
        if (spec.channels >= 6) return 6;
    }
    return 2;
}

static void SDLCALL fill_stream(void *userdata, SDL_AudioStream *stream, int extra_bytes, int total_bytes) {
    AudioMixer *mixer = userdata;
    const int frame_bytes = mixer->channels * (int)sizeof(float);
    const unsigned quantum = total_bytes > 0 ? (unsigned)total_bytes / (unsigned)frame_bytes : 0;
    uint64_t started = SDL_GetTicksNS();
    atomic_store_explicit(&backend.last_pull, started, memory_order_relaxed);
    unsigned pending = extra_bytes > 0 ? ((unsigned)extra_bytes + frame_bytes - 1) / (unsigned)frame_bytes : 0;
    float buffer[MIX_FRAMES * AUDIO_CHANNELS];
    while (pending) {
        unsigned frames = pending > MIX_FRAMES ? MIX_FRAMES : pending;
        audio_mix_render(mixer, buffer, frames, quantum);
        if (!SDL_PutAudioStreamData(stream, buffer, (int)frames * frame_bytes)) {
            atomic_store_explicit(&backend.put_failed, true, memory_order_relaxed);
            atomic_fetch_add_explicit(&backend.failures, 1, memory_order_relaxed);
            break;
        }
        atomic_fetch_add_explicit(&backend.frames, frames, memory_order_relaxed);
        pending -= frames;
    }
    if (backend.stats) {
        uint_fast64_t elapsed = SDL_GetTicksNS() - started;
        uint_fast64_t peak = atomic_load_explicit(&backend.max_callback_ns, memory_order_relaxed);
        while (elapsed > peak && !atomic_compare_exchange_weak_explicit(&backend.max_callback_ns,
                 &peak, elapsed, memory_order_relaxed, memory_order_relaxed)) {}
    }
}

static SDL_AudioStream *open_output(void) {
    SDL_AudioSpec input = { SDL_AUDIO_F32, backend.mixer->channels, AUDIO_RATE };
    SDL_AudioStream *stream = SDL_OpenAudioDeviceStream(SDL_AUDIO_DEVICE_DEFAULT_PLAYBACK, &input,
                                                       fill_stream, backend.mixer);
    if (!stream) return NULL;
    atomic_store_explicit(&backend.last_pull, SDL_GetTicksNS(), memory_order_relaxed);
    atomic_store_explicit(&backend.put_failed, false, memory_order_relaxed);
    pthread_mutex_lock(&backend.lock);
    if (SDL_ResumeAudioStreamDevice(stream)) {
        backend.stream = stream;
        atomic_store_explicit(&backend.active, true, memory_order_release);
    } else {
        SDL_DestroyAudioStream(stream);
        stream = NULL;
    }
    pthread_mutex_unlock(&backend.lock);
    return stream;
}

static void close_output(void) {
    pthread_mutex_lock(&backend.lock);
    atomic_store_explicit(&backend.active, false, memory_order_release);
    if (backend.stream) SDL_DestroyAudioStream(backend.stream);
    backend.stream = NULL;
    audio_mix_discard(backend.mixer);
    pthread_mutex_unlock(&backend.lock);
}

static void report_stats(void) {
    AudioMixer *mixer = backend.mixer;
    unsigned peak_depth = 0, active_ports = 0;
    audio_backend_lock();
    for (unsigned i = 0; i < AUDIO_PORTS; ++i) {
        AudioVoice *voice = &mixer->voices[i];
        if (!voice->samples) continue;
        ++active_ports;
        /* The audio thread is paused by the stream lock, so read_frame cannot advance. */
        unsigned depth = audio_voice_queued(voice);
        if (depth > peak_depth) peak_depth = depth;
    }
    audio_backend_unlock();
    printf("Audio stats: ports=%u, max queue=%u frames (%.2f ms), submitted=%" PRIuFAST64
           ", consumed=%" PRIuFAST64 ", underruns=%" PRIuFAST64 ", missing=%" PRIuFAST64
           ", discarded=%" PRIuFAST64 ", clipped=%" PRIuFAST64 ", late producer periods=%" PRIuFAST64
           ", device frames=%" PRIuFAST64
           ", write errors=%" PRIuFAST64 ", max callback=%.3f ms\n",
           active_ports, peak_depth, peak_depth / (AUDIO_RATE / 1000.0),
           atomic_load(&mixer->submitted), atomic_load(&mixer->consumed), atomic_load(&mixer->underruns),
           atomic_load(&mixer->missing), atomic_load(&mixer->dropped), atomic_load(&mixer->clipped),
           atomic_load(&mixer->late),
           atomic_load(&backend.frames), atomic_load(&backend.failures),
           atomic_exchange(&backend.max_callback_ns, 0) / 1e6);
    fflush(stdout);
}

static int SDLCALL supervise_output(void *unused) {
    (void)unused;
    uint64_t next_report = SDL_GetTicksNS() + report_ns;
    unsigned starts = 0;
    bool reported_failure = false;
    do {
        uint64_t now = SDL_GetTicksNS();
        uint64_t last_pull = atomic_load_explicit(&backend.last_pull, memory_order_relaxed);
        if (backend.stream && ((now > last_pull && now - last_pull > stall_ns) || atomic_load(&backend.put_failed))) {
            fprintf(stderr, "Runtime: audio device stopped delivering samples, reopening output\n");
            close_output();
        }
        if (!backend.stream) {
            if (!backend.initialized) backend.initialized = SDL_InitSubSystem(SDL_INIT_AUDIO);
            SDL_AudioStream *stream = backend.initialized ? open_output() : NULL;
            if (stream) {
                SDL_AudioSpec spec = {0};
                int device_frames = 0;
                SDL_GetAudioDeviceFormat(SDL_GetAudioStreamDevice(stream), &spec, &device_frames);
                printf("Runtime: audio backend %s, %d ch %d Hz F32 mix -> %d ch %d Hz %s"
                       " (%d device frames, starts=%u)\n", SDL_GetCurrentAudioDriver(), backend.mixer->channels,
                       AUDIO_RATE, spec.channels, spec.freq, SDL_GetAudioFormatName(spec.format), device_frames,
                       ++starts);
                fflush(stdout);
                reported_failure = false;
            } else if (!reported_failure) {
                fprintf(stderr, "Runtime: audio output unavailable, retrying (%s)\n", SDL_GetError());
                reported_failure = true;
            }
        }
        if (backend.stats && now >= next_report) {
            report_stats();
            next_report = now + report_ns;
        }
    } while (!SDL_WaitSemaphoreTimeout(backend.quit, backend.stream ? POLL_MS : RETRY_MS));
    close_output();
    return 0;
}

void audio_backend_start(AudioMixer *mixer, const char *mode, bool stats) {
    bool silent = mode && !strcmp(mode, "none");
    if (!silent) backend.initialized = SDL_InitSubSystem(SDL_INIT_AUDIO);
    backend.mixer = mixer;
    backend.stats = stats;
    mixer->channels = speaker_count();
    if (silent) {
        puts("Runtime: audio backend timer (silent)");
        return;
    }
    backend.quit = SDL_CreateSemaphore(0);
    if (backend.quit) backend.worker = SDL_CreateThread(supervise_output, "PS4 audio device", NULL);
    if (!backend.worker) fprintf(stderr, "Runtime: could not start the audio device supervisor (%s)\n", SDL_GetError());
}

void audio_backend_stop(void) {
    if (backend.worker) {
        SDL_SignalSemaphore(backend.quit);
        SDL_WaitThread(backend.worker, NULL);
        backend.worker = NULL;
    }
    if (backend.quit) {
        SDL_DestroySemaphore(backend.quit);
        backend.quit = NULL;
    }
    if (backend.initialized) {
        SDL_QuitSubSystem(SDL_INIT_AUDIO);
        backend.initialized = false;
    }
}

bool audio_backend_active(void) { return atomic_load_explicit(&backend.active, memory_order_acquire); }

void audio_backend_lock(void) {
    pthread_mutex_lock(&backend.lock);
    if (backend.stream) SDL_LockAudioStream(backend.stream);
}

void audio_backend_unlock(void) {
    if (backend.stream) SDL_UnlockAudioStream(backend.stream);
    pthread_mutex_unlock(&backend.lock);
}
