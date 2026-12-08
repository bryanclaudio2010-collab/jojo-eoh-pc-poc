/* PS4 AudioOut compatibility. Producers see a monotonic buffer clock, while
 * the SDL device thread pulls from one shared mixer on the hardware clock. */
#define _GNU_SOURCE
#include "runtime.h"
#include "runtime_audio_backend.h"

#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define ERR_NOT_OPENED ((int32_t)0x80260001)
#define ERR_INVALID_PORT ((int32_t)0x80260003)
#define ERR_INVALID_POINTER ((int32_t)0x80260004)
#define ERR_PORT_FULL ((int32_t)0x80260005)
#define ERR_INVALID_SIZE ((int32_t)0x80260006)
#define ERR_INVALID_FORMAT ((int32_t)0x80260007)
#define ERR_INVALID_FREQ ((int32_t)0x80260008)
#define ERR_INVALID_VOLUME ((int32_t)0x80260009)
#define ERR_INVALID_TYPE ((int32_t)0x8026000A)
#define ERR_OUT_OF_MEMORY ((int32_t)0x8026000D)
#define ERR_ALREADY_INIT ((int32_t)0x8026000E)
#define ERR_NOT_INIT ((int32_t)0x8026000F)
#define ERR_INVALID_MIXLEVEL ((int32_t)0x80260014)
#define VOLUME_0DB 32768

typedef struct {
    int32_t handle;
    int type, pad_level;
    unsigned generation, frames, min_depth, window_count;
    AudioInput input;
    uint64_t next_deadline_ns, last_output_us;
    int64_t adjustment_ns;
    FILE *dump;
} Port;

typedef struct {
    uint16_t output;
    uint8_t channel, reserved;
    int16_t volume;
    uint16_t reroute;
    uint64_t flag, reserved64[2];
} PortState;
typedef struct { int32_t handle; const void *data; } OutputParam;
_Static_assert(sizeof(PortState) == 32, "AudioOut port state layout");
_Static_assert(sizeof(OutputParam) == 16, "AudioOut batch entry layout");

static pthread_mutex_t table_lock = PTHREAD_MUTEX_INITIALIZER;
static AudioMixer mixer;
static Port ports[AUDIO_PORTS];
static bool initialized;
static atomic_size_t ports_opened, buffers_out;

static uint64_t monotonic_ns(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (uint64_t)now.tv_sec * UINT64_C(1000000000) + (uint64_t)now.tv_nsec;
}

static void sleep_until(uint64_t deadline) {
#ifdef _WIN32
    for (uint64_t now = monotonic_ns(); now < deadline; now = monotonic_ns())
        compat_sleep_ns(deadline - now);
#else
    struct timespec date = {(time_t)(deadline / 1000000000), (long)(deadline % 1000000000)};
    while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &date, NULL)) {}
#endif
}

static bool port_range(int type, int *first, int *last) {
    switch (type) {
    case 0: *first = 0; *last = 7; return true;      /* main */
    case 1: *first = 8; *last = 8; return true;      /* BGM */
    case 2: *first = 9; *last = 12; return true;     /* voice */
    case 3: *first = 13; *last = 16; return true;    /* personal */
    case 4: *first = 17; *last = 20; return true;    /* controller speaker */
    case 126: *first = 21; *last = 22; return true;  /* audio3d */
    case 127: *first = 23; *last = 24; return true;  /* aux */
    default: return false;
    }
}

/* Callers hold table_lock throughout their access to a port. */
static Port *find_port(int32_t handle, int32_t *error) {
    unsigned index = (unsigned)handle & 0xff;
    if (((unsigned)handle & 0xe0000000) != 0x20000000 || index >= AUDIO_PORTS) {
        *error = ERR_INVALID_PORT;
        return NULL;
    }
    Port *port = &ports[index];
    if (!port->handle || port->handle != handle) {
        *error = ERR_NOT_OPENED;
        return NULL;
    }
    return port;
}

static void audio_shutdown(void) {
    /* Join the audio and supervisor threads before releasing port storage. */
    pthread_mutex_lock(&table_lock);
    audio_backend_stop();
    for (unsigned i = 0; i < AUDIO_PORTS; ++i) {
        Port *port = &ports[i];
        if (port->dump) fclose(port->dump);
        port->dump = NULL;
        port->handle = 0;
        audio_voice_close(&mixer, i);
    }
    pthread_mutex_unlock(&table_lock);
}

static ABI int32_t audio_init(void) {
    pthread_mutex_lock(&table_lock);
    if (initialized) {
        pthread_mutex_unlock(&table_lock);
        return ERR_ALREADY_INIT;
    }
    audio_backend_start(&mixer, getenv("BB_AUDIO"), getenv("BB_AUDIO_STATS") != NULL);
    atexit(audio_shutdown);
    initialized = true;
    pthread_mutex_unlock(&table_lock);
    return 0;
}

static ABI int32_t audio_open(int32_t user, int32_t type, int32_t index, uint32_t frames,
                              uint32_t rate, uint32_t param) {
    (void)user;
    (void)index;
    if (!frames || frames > AUDIO_BLOCK || (frames & 0xff)) return ERR_INVALID_SIZE;
    if (rate != AUDIO_RATE) return ERR_INVALID_FREQ;
    uint32_t format = param & 0xff;
    if (format > 7) return ERR_INVALID_FORMAT;
    int first, last;
    if (!port_range(type, &first, &last)) return ERR_INVALID_TYPE;
    static const int channels[] = {1, 2, 8, 1, 2, 8, 8, 8};

    pthread_mutex_lock(&table_lock);
    if (!initialized) {
        pthread_mutex_unlock(&table_lock);
        return ERR_NOT_INIT;
    }
    int id = first;
    while (id <= last && ports[id].handle) ++id;
    if (id > last) {
        pthread_mutex_unlock(&table_lock);
        return ERR_PORT_FULL;
    }
    audio_backend_lock();
    bool opened = audio_voice_open(&mixer, (unsigned)id, frames);
    audio_backend_unlock();
    if (!opened) {
        pthread_mutex_unlock(&table_lock);
        return ERR_OUT_OF_MEMORY;
    }
    Port *port = &ports[id];
    unsigned gen = port->generation;
    /* Preserve the initial handles and port type bits. Reopening changes the generation. */
    int32_t handle = (int32_t)(0x20000000u | ((uint32_t)type << 16) | (unsigned)id |
                              ((gen & 0xff) << 8) | ((gen & 0x3f00) << 15));
    *port = (Port){ .handle = handle, .type = type, .pad_level = VOLUME_0DB,
                    .generation = gen, .frames = frames, .min_depth = UINT32_MAX,
                    .input = { .channels = channels[format], .floating = format >= 3 && format != 6,
                               .standard_order = format >= 6 } };
    for (int c = 0; c < AUDIO_CHANNELS; ++c) port->input.volume[c] = VOLUME_0DB;
    const char *dump = getenv("BB_AUDIO_DUMP");
    if (dump && *dump) {
        char path[4096];
        snprintf(path, sizeof(path), "%s.port%d.%dch.%s", dump, id, port->input.channels,
                 port->input.floating ? "f32" : "s16");
        port->dump = fopen(path, "wb");
    }
    bool floating = port->input.floating;
    atomic_fetch_add_explicit(&ports_opened, 1, memory_order_relaxed);
    pthread_mutex_unlock(&table_lock);
    printf("Runtime: audio port %d opened (type %d, %d ch, %s, %u frames)\n",
           id, type, channels[format], floating ? "float" : "S16", frames);
    return handle;
}

static ABI int32_t audio_close(int32_t handle) {
    int32_t error = 0;
    pthread_mutex_lock(&table_lock);
    Port *port = find_port(handle, &error);
    if (port) {
        audio_backend_lock();
        audio_voice_close(&mixer, (unsigned)(port - ports));
        audio_backend_unlock();
        if (port->dump) fclose(port->dump);
        port->dump = NULL;
        port->handle = 0;
        ++port->generation;
    }
    pthread_mutex_unlock(&table_lock);
    return error;
}

static void dump_pcm(FILE *file, unsigned frames, const AudioInput *input, const void *data) {
    /* This opt-in diagnostic runs only on the producer. Keep the original dump layout. */
    float samples[64 * AUDIO_CHANNELS];
    int16_t integer[64 * AUDIO_CHANNELS];
    unsigned channels = (unsigned)input->channels;
    for (unsigned base = 0; base < frames; base += 64) {
        unsigned count = frames - base < 64 ? frames - base : 64;
        for (unsigned f = 0; f < count; ++f)
            audio_pcm_frame(samples + f * channels, input, data, base + f);
        if (input->floating) {
            fwrite(samples, sizeof(*samples), count * channels, file);
        } else {
            for (unsigned i = 0; i < count * channels; ++i) integer[i] = (int16_t)(samples[i] * 32768.0f);
            fwrite(integer, sizeof(*integer), count * channels, file);
        }
    }
}

static void correct_clock(Port *port, unsigned index, uint64_t period) {
    if (!audio_backend_active()) {
        port->adjustment_ns = 0;
        port->window_count = 0;
        port->min_depth = UINT32_MAX;
        return;
    }
    AudioVoice *voice = &mixer.voices[index];
    unsigned depth = audio_voice_queued(voice);
    if (depth < port->min_depth) port->min_depth = depth;
    if (++port->window_count < 32) return;
    unsigned target = audio_voice_target(&mixer, voice);
    /* Minimum depth is sampled after submission, so account for the block we just wrote.
     * Slow drift correction is not a catch-up burst after game stalls. */
    if (port->min_depth > target + port->frames) port->adjustment_ns = (int64_t)(period / 128);
    else if (port->min_depth + port->frames < target) port->adjustment_ns = -(int64_t)(period / 128);
    else port->adjustment_ns = 0;
    port->min_depth = UINT32_MAX;
    port->window_count = 0;
}

static int32_t submit(const OutputParam *params, uint32_t count) {
    OutputParam batch[AUDIO_PORTS];
    memcpy(batch, params, count * sizeof(*batch));
    runtime_freeze_point();
    pthread_mutex_lock(&table_lock);
    Port *selected[AUDIO_PORTS];
    int32_t result = 0;
    for (uint32_t i = 0; i < count; ++i) {
        selected[i] = find_port(batch[i].handle, &result);
        if (!selected[i]) {
            pthread_mutex_unlock(&table_lock);
            return result;
        }
    }
    Port *clock_port = NULL;
    uint64_t deadline = monotonic_ns();
    for (uint32_t i = 0; i < count; ++i) {
        Port *port = selected[i];
        const void *data = batch[i].data;
        result = 0;
        if (!data) continue;
        unsigned index = (unsigned)(port - ports);
        AudioInput input = port->input;
        if (port->type == 4) {
            for (int c = 0; c < input.channels; ++c)
                input.volume[c] = (int32_t)((int64_t)input.volume[c] * port->pad_level / VOLUME_0DB);
        }
        if (audio_backend_active()) audio_voice_submit(&mixer, index, &input, data);
        if (port->dump) dump_pcm(port->dump, port->frames, &input, data);
        atomic_fetch_add_explicit(&buffers_out, 1, memory_order_relaxed);
        result = (int32_t)port->frames * input.channels;
        if (!clock_port) {
            const uint64_t period = port->frames * UINT64_C(1000000000) / AUDIO_RATE;
            correct_clock(port, index, period);
            uint64_t now = monotonic_ns();
            deadline = port->next_deadline_ns;
            if (deadline && now > deadline + period / 2) {
                atomic_fetch_add_explicit(&mixer.late, 1, memory_order_relaxed);
                deadline = now;
            }
            if (!deadline) deadline = now;
            port->next_deadline_ns = deadline + (uint64_t)((int64_t)period + port->adjustment_ns);
            clock_port = port;
        }
    }
    pthread_mutex_unlock(&table_lock);
    sleep_until(deadline);
    uint64_t now = monotonic_ns() / 1000;
    pthread_mutex_lock(&table_lock);
    for (uint32_t i = 0; i < count; ++i) {
        Port *port = selected[i];
        if (port->handle == batch[i].handle && port->last_output_us < now) port->last_output_us = now;
    }
    pthread_mutex_unlock(&table_lock);
    return result;
}

static ABI int32_t audio_output(int32_t handle, const void *data) {
    const OutputParam param = {handle, data};
    return submit(&param, 1);
}

static ABI int32_t audio_outputs(const OutputParam *params, uint32_t count) {
    if (!params) return ERR_INVALID_POINTER;
    if (!count || count > AUDIO_PORTS) return ERR_PORT_FULL;
    return submit(params, count);
}

static ABI int32_t audio_volume(int32_t handle, int32_t flags, const int32_t *volume) {
    if (!volume) return ERR_INVALID_POINTER;
    int32_t error = 0;
    pthread_mutex_lock(&table_lock);
    Port *port = find_port(handle, &error);
    if (port) {
        for (int c = 0; c < AUDIO_CHANNELS; ++c)
            if ((flags & (1 << c)) && (volume[c] < 0 || volume[c] > VOLUME_0DB)) error = ERR_INVALID_VOLUME;
        if (!error)
            for (int c = 0; c < AUDIO_CHANNELS; ++c)
                if (flags & (1 << c)) port->input.volume[c] = volume[c];
    }
    pthread_mutex_unlock(&table_lock);
    return error;
}

static ABI int32_t audio_pad_level(int32_t handle, int32_t level) {
    int32_t error = 0;
    pthread_mutex_lock(&table_lock);
    Port *port = find_port(handle, &error);
    if (port) {
        if (port->type != 4) error = ERR_INVALID_TYPE;
        else if (level < 0 || level > VOLUME_0DB) error = ERR_INVALID_MIXLEVEL;
        else port->pad_level = level;
    }
    pthread_mutex_unlock(&table_lock);
    return error;
}

static ABI int32_t audio_state(int32_t handle, PortState *state) {
    if (!state) return ERR_INVALID_POINTER;
    int32_t error = 0;
    pthread_mutex_lock(&table_lock);
    Port *port = find_port(handle, &error);
    if (port) {
        memset(state, 0, sizeof(*state));
        if (port->type == 2 || port->type == 3) {
            state->output = 0x40;
            state->channel = 1;
        } else if (port->type == 4) {
            state->output = 0x04;
            state->channel = 1;
            state->volume = 127;
        } else {
            state->output = 1;
            state->channel = (uint8_t)(port->input.channels > 2 ? mixer.channels : port->input.channels);
        }
    }
    pthread_mutex_unlock(&table_lock);
    return error;
}

static ABI int32_t audio_last_time(int32_t handle, uint64_t *time) {
    if (!time) return ERR_INVALID_POINTER;
    int32_t error = 0;
    pthread_mutex_lock(&table_lock);
    Port *port = find_port(handle, &error);
    if (port) *time = port->last_output_us;
    pthread_mutex_unlock(&table_lock);
    return error;
}

static const RuntimeExport exports[] = {
    {"sceAudioOutInit", audio_init}, {"sceAudioOutOpen", audio_open}, {"sceAudioOutClose", audio_close},
    {"sceAudioOutOutput", audio_output}, {"sceAudioOutOutputs", audio_outputs},
    {"sceAudioOutSetVolume", audio_volume}, {"sceAudioOutGetPortState", audio_state},
    {"sceAudioOutGetLastOutputTime", audio_last_time}, {"sceAudioOutSetMixLevelPadSpk", audio_pad_level},
};

uintptr_t runtime_audio_resolve(const char *name) { return RUNTIME_LOOKUP(exports, name); }

void runtime_audio_report(void) {
    printf("Runtime: audio ports opened=%zu, buffers output=%zu\n",
           atomic_load(&ports_opened), atomic_load(&buffers_out));
}
