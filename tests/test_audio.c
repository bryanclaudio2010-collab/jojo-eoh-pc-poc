#define _GNU_SOURCE
#include "runtime.h"
#include "runtime_audio_backend.h"

#include <SDL3/SDL.h>
#include <assert.h>
#include <math.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Standalone harness: resolve textual names and omit the game's debugger pause. */
uintptr_t runtime_lookup(const RuntimeExport *table, size_t count, const char *name) {
    for (size_t i = 0; i < count; ++i)
        if (!strcmp(table[i].name, name)) return (uintptr_t)table[i].function;
    return 0;
}

volatile int runtime_freeze_flag;
void runtime_freeze_wait(void) {}
#ifdef _WIN32
void compat_sleep_ns(uint64_t ns) { SDL_DelayPrecise(ns); }
#endif

static const AudioInput mono = { .channels = 1, .floating = true, .volume = {32768} };

static void check_mix(void) {
    AudioMixer mixer = { .channels = 2 };
    float source[256], output[512];
    int16_t stereo_pcm[512];
    for (unsigned i = 0; i < 256; ++i) {
        source[i] = 0.25f;
        stereo_pcm[2 * i] = 16384;
        stereo_pcm[2 * i + 1] = -16384;
    }
    const AudioInput stereo = { .channels = 2, .volume = {32768, 16384} };
    assert(audio_voice_open(&mixer, 0, 256));
    assert(audio_voice_open(&mixer, 8, 256));
    assert(audio_voice_submit(&mixer, 0, &mono, source));
    audio_mix_render(&mixer, output, 256, 256);
    assert(output[128] == 0);
    assert(audio_voice_submit(&mixer, 0, &mono, source));
    for (int i = 0; i < 2; ++i) assert(audio_voice_submit(&mixer, 8, &stereo, stereo_pcm));
    audio_mix_render(&mixer, output, 256, 256);
    assert(output[128] == 0.75f && output[129] == 0);
    audio_mix_render(&mixer, output, 256, 256);
    assert(output[510] == 0 && atomic_load(&mixer.underruns) == 2);

    for (unsigned i = 0; i < 16; ++i) assert(audio_voice_submit(&mixer, 0, &mono, source));
    assert(!audio_voice_submit(&mixer, 0, &mono, source));
    assert(audio_voice_queued(&mixer.voices[0]) == 4096 && atomic_load(&mixer.dropped) == 256);
    audio_mix_discard(&mixer);
    assert(audio_voice_queued(&mixer.voices[0]) == 0);
    assert(audio_voice_submit(&mixer, 0, &mono, source));
    assert(audio_voice_submit(&mixer, 0, &mono, source));
    audio_mix_render(&mixer, output, 256, 256);
    float partial[768];
    audio_mix_render(&mixer, partial, 384, 384);
    assert(atomic_load(&mixer.missing) == 128 && partial[600] == 0);
    audio_voice_close(&mixer, 0);
    audio_voice_close(&mixer, 8);
    assert(audio_voice_open(&mixer, 0, 256));
    assert(audio_voice_queued(&mixer.voices[0]) == 0);
    audio_voice_close(&mixer, 0);
}

static void check_channels(void) {
    for (int channels = 2; channels <= 8; channels += channels == 2 ? 4 : 2) {
        AudioMixer mixer = { .channels = channels };
        AudioInput input = { .channels = 8, .floating = true,
                             .volume = {32768,32768,32768,32768,32768,32768,32768,32768} };
        float source[256][8] = {{0}}, out[256 * 8];
        for (unsigned f = 0; f < 256; ++f) {
            source[f][4] = 0.5f;  /* legacy SL */
            source[f][7] = 0.125f; /* legacy BR */
        }
        assert(audio_voice_open(&mixer, 0, 256));
        for (int i = 0; i < 2; ++i) assert(audio_voice_submit(&mixer, 0, &input, source));
        audio_mix_render(&mixer, out, 256, 256);
        const float *frame = out + 64 * channels;
        if (channels == 2) {
            assert(fabsf(frame[0] - 0.35355339f) < 1e-6f);
            assert(fabsf(frame[1] - 0.08838834f) < 1e-6f);
        } else if (channels == 6) {
            assert(frame[4] == 0.5f);
            assert(fabsf(frame[5] - 0.08838834f) < 1e-6f);
        } else {
            assert(frame[4] == 0 && frame[5] == 0.125f && frame[6] == 0.5f && frame[7] == 0);
        }
        audio_voice_close(&mixer, 0);
    }
}

static void check_many_ports(void) {
    AudioMixer mixer = { .channels = 2 };
    float source[256], output[512];
    for (unsigned f = 0; f < 256; ++f) source[f] = 1.0f / 64;
    for (unsigned i = 0; i < AUDIO_PORTS; ++i) {
        assert(audio_voice_open(&mixer, i, 256));
        assert(audio_voice_submit(&mixer, i, &mono, source));
        assert(audio_voice_submit(&mixer, i, &mono, source));
    }
    audio_mix_render(&mixer, output, 256, 256);
    assert(output[128] == AUDIO_PORTS / 64.0f && output[129] == output[128]);
    audio_voice_close(&mixer, 0);
    audio_mix_render(&mixer, output, 256, 256);
    assert(output[128] == (AUDIO_PORTS - 1) / 64.0f);
    for (unsigned i = 1; i < AUDIO_PORTS; ++i) audio_voice_close(&mixer, i);
}

enum { STRESS_BLOCKS = 512 };
static float block_value(unsigned i) { return (float)(i % 32 + 1) / 64; }

static void *producer(void *argument) {
    AudioMixer *mixer = argument;
    float source[256];
    for (unsigned i = 0; i <= STRESS_BLOCKS; ++i) {
        while (audio_voice_queued(&mixer->voices[0]) > 1024) SDL_Delay(1);
        for (unsigned f = 0; f < 256; ++f) source[f] = block_value(i);
        assert(audio_voice_submit(mixer, 0, &mono, source));
    }
    return NULL;
}

static void check_concurrency(void) {
    AudioMixer mixer = { .channels = 2 };
    float out[512];
    assert(audio_voice_open(&mixer, 0, 256));
    pthread_t thread;
    assert(!pthread_create(&thread, NULL, producer, &mixer));
    for (unsigned i = 0; i < STRESS_BLOCKS; ++i) {
        while (atomic_load(&mixer.submitted) < (uint64_t)(i + 2) * 256) SDL_Delay(1);
        audio_mix_render(&mixer, out, 256, 256);
        assert(out[128] == block_value(i) && out[129] == block_value(i));
    }
    pthread_join(thread, NULL);
    assert(atomic_load(&mixer.underruns) == 0 && atomic_load(&mixer.dropped) == 0);
    assert(atomic_load(&mixer.consumed) == STRESS_BLOCKS * 256);
    audio_voice_close(&mixer, 0);
}

static bool wait_device(unsigned milliseconds) {
    uint64_t stop = SDL_GetTicks() + milliseconds;
    while (!audio_backend_active() && SDL_GetTicks() < stop) SDL_Delay(10);
    return audio_backend_active();
}

static void check_backend(const char *mode) {
    AudioMixer mixer = {0};
    audio_backend_start(&mixer, mode, false);
    if (mode) {
        assert(!audio_backend_active());
    } else {
        assert(wait_device(5000));
        audio_backend_lock();
        assert(audio_voice_open(&mixer, 0, 256));
        audio_backend_unlock();
        float tone[256];
        for (unsigned i = 0; i < 256; ++i) tone[i] = 0.01f * sinf(i * 0.125f);
        for (unsigned block = 0; block < 50; ++block) {
            assert(audio_voice_submit(&mixer, 0, &mono, tone));
            SDL_Delay(5);
        }
        assert(atomic_load(&mixer.consumed) > 0);
    }
    audio_backend_stop();
    assert(!audio_backend_active());
    audio_voice_close(&mixer, 0);
}

static void check_recovery(void) {
    AudioMixer mixer = {0};
    assert(SDL_SetHintWithPriority(SDL_HINT_AUDIO_DRIVER, "test-unavailable", SDL_HINT_OVERRIDE));
    audio_backend_start(&mixer, NULL, false);
    assert(!wait_device(150));
    assert(SDL_SetHintWithPriority(SDL_HINT_AUDIO_DRIVER, "dummy", SDL_HINT_OVERRIDE));
    assert(wait_device(5000));
    audio_backend_stop();
    assert(!audio_backend_active());
}

static void check_audio_api(void) {
    typedef struct { int32_t port; const void *data; } Pair;
    int32_t (ABI *init)(void) = (void *)runtime_audio_resolve("sceAudioOutInit");
    int32_t (ABI *open)(int32_t,int32_t,int32_t,uint32_t,uint32_t,uint32_t) =
        (void *)runtime_audio_resolve("sceAudioOutOpen");
    int32_t (ABI *close)(int32_t) = (void *)runtime_audio_resolve("sceAudioOutClose");
    int32_t (ABI *outputs)(const Pair *,uint32_t) = (void *)runtime_audio_resolve("sceAudioOutOutputs");
    int32_t (ABI *pad)(int32_t,int32_t) = (void *)runtime_audio_resolve("sceAudioOutSetMixLevelPadSpk");
    int32_t (ABI *last)(int32_t,uint64_t *) = (void *)runtime_audio_resolve("sceAudioOutGetLastOutputTime");
    assert(init() == 0 && init() < 0);
    int32_t main = open(0,0,0,256,48000,4);
    int32_t bgm = open(0,1,0,256,48000,4);
    int32_t controller = open(0,4,0,256,48000,3);
    assert(main > 0 && bgm > 0 && controller > 0);
    assert(pad(main,16384) < 0 && pad(controller,32769) < 0 && pad(controller,16384) == 0);
    float data[512] = {0};
    Pair batch[] = {{main,data}, {bgm,data}};
    for (int i = 0; i < 40; ++i) assert(outputs(batch,2) == 512);
    uint64_t time = 0;
    assert(last(bgm,&time) == 0 && time != 0);
    assert(close(bgm) == 0);
    int32_t replacement = open(0,1,0,256,48000,4);
    assert(replacement > 0 && replacement != bgm);
    assert(outputs(batch,2) < 0 && close(bgm) < 0);
    assert(close(replacement) == 0 && close(controller) == 0 && close(main) == 0);
}

static void check_decoder(const char *mp3_path) {
    int32_t (ABI *init)(int64_t,uint32_t *) = (void *)runtime_ajm_resolve("sceAjmInitialize");
    int32_t (ABI *finish)(uint32_t) = (void *)runtime_ajm_resolve("sceAjmFinalize");
    int32_t (ABI *reg)(uint32_t,uint32_t,int64_t) = (void *)runtime_ajm_resolve("sceAjmModuleRegister");
    int32_t (ABI *create)(uint32_t,uint32_t,uint64_t,uint32_t *) =
        (void *)runtime_ajm_resolve("sceAjmInstanceCreate");
    int32_t (ABI *destroy)(uint32_t,uint32_t) = (void *)runtime_ajm_resolve("sceAjmInstanceDestroy");
    int32_t (ABI *start)(uint32_t,void *,uint32_t,int,void *,uint32_t *) =
        (void *)runtime_ajm_resolve("sceAjmBatchStartBuffer");
    int32_t (ABI *wait)(uint32_t,uint32_t,uint32_t,void *) = (void *)runtime_ajm_resolve("sceAjmBatchWait");
    void *(ABI *control)(void *,uint32_t,uint64_t,void *,uint64_t,void *,uint64_t,void *) =
        (void *)runtime_ajm_resolve("sceAjmBatchJobControlBufferRa");
    void *(ABI *run)(void *,uint32_t,uint64_t,void *,uint64_t,void *,uint64_t,void *,uint64_t,void *) =
        (void *)runtime_ajm_resolve("sceAjmBatchJobRunBufferRa");
    uint32_t context, other, decoder, token, previous;
    assert(init(0,&context) == 0 && init(0,&other) == 0);
    assert(reg(context,1,0) == 0 && create(context,1,1,&decoder) == 0);
    uint8_t commands[256];
    uint8_t config[] = {0xfe,0x70,0x07,0xe0,0,0,0,0}; /* 48 kHz, mono, 64 bytes */
    int32_t control_result[8] = {-1,-1};
    uint8_t *end = control(commands,decoder,1 | (1u<<14) | (UINT64_C(1)<<46),config,sizeof(config),
                           control_result,sizeof(control_result),NULL);
    assert(start(context,commands,(uint32_t)(end-commands),0,NULL,&token) == 0);
    previous = token;
    assert(wait(other,token,0,NULL) < 0);
    assert(wait(context,token,UINT32_MAX,NULL) == 0 && control_result[0] == 0);
    assert(control_result[2] == 1 && control_result[4] == 48000);
    assert(wait(context,previous,0,NULL) < 0);
    assert(start(context,NULL,0,0,NULL,&token) == 0 && token != previous);
    assert(wait(context,token,0,NULL) == 0);
    /* One mono block with fixed-length zero scale factors and zero spectral values. */
    unsigned char silent_frame[68] = {[4] = 0x04};
    int16_t decoded[256];
    struct { int32_t result, internal, consumed, written; uint64_t samples; } atrac = {0};
    end = run(commands,decoder,1 | (UINT64_C(1)<<47),silent_frame,64,
              decoded,sizeof(decoded),&atrac,sizeof(atrac),NULL);
    assert(start(context,commands,(uint32_t)(end-commands),0,NULL,&token) == 0);
    assert(wait(context,token,UINT32_MAX,NULL) == 0);
    if (atrac.result || atrac.consumed != 64 || atrac.written != sizeof(decoded))
        fprintf(stderr,"ATRAC9 fixture: result=%#x, internal=%#x, consumed=%d, written=%d\n",
                (unsigned)atrac.result,(unsigned)atrac.internal,atrac.consumed,atrac.written);
    assert(atrac.result == 0 && atrac.consumed == 64 && atrac.written == sizeof(decoded));
    assert(destroy(context,decoder) == 0);

    if (mp3_path) {
        FILE *file = fopen(mp3_path,"rb");
        assert(file);
        unsigned char bytes[65536];
        size_t size = fread(bytes,1,sizeof(bytes),file);
        fclose(file);
        assert(size > 0 && size < sizeof(bytes));
        assert(reg(context,0,0) == 0 && create(context,0,1,&decoder) == 0);
        int16_t pcm[16384] = {0};
        struct { int32_t result, internal, consumed, written; uint64_t samples; } side = {0};
        end = run(commands,decoder,1 | (1u<<12) | (UINT64_C(1)<<47),bytes,size,
                  pcm,sizeof(pcm),&side,sizeof(side),NULL);
        assert(start(context,commands,(uint32_t)(end-commands),0,NULL,&token) == 0);
        assert(wait(context,token,UINT32_MAX,NULL) == 0);
        assert(side.result == 0 && side.written > 0 && side.consumed > 0);
        bool nonzero = false;
        for (size_t i = 0; i < (size_t)side.written/sizeof(*pcm); ++i) if (pcm[i]) nonzero = true;
        assert(nonzero);
    }
    assert(finish(other) == 0 && finish(context) == 0);
    assert(finish(context) < 0);
    runtime_ajm_report();
}

int main(int argc, char **argv) {
    if (argc > 1 && !strcmp(argv[1],"--backend")) {
        check_backend(NULL);
        check_backend(NULL);
        puts("PASS: device stream, PCM consumption, shutdown and reopen");
        return 0;
    }
    if (argc > 1 && !strcmp(argv[1],"--recover")) {
        check_recovery();
        puts("PASS: device unavailable at init then recovered");
        return 0;
    }
    check_mix();
    check_channels();
    check_many_ports();
    check_concurrency();
    check_backend("none");
    check_decoder(argc > 1 ? argv[1] : NULL);
    check_audio_api();
    puts("PASS: PCM mapping, mixing, queue recovery, concurrency, AudioOut and AJM");
    return 0;
}
