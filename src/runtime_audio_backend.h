#ifndef BB_RUNTIME_AUDIO_BACKEND_H
#define BB_RUNTIME_AUDIO_BACKEND_H

#include "runtime_audio_mixer.h"

void audio_backend_start(AudioMixer *mixer, const char *mode, bool stats);
void audio_backend_stop(void);
bool audio_backend_active(void);
void audio_backend_lock(void);
void audio_backend_unlock(void);

#endif
