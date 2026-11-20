/* JoJo's Bizarre Adventure: Eyes of Heaven (CUSA04909 EU 1.00): the engine's frame pacing, observed and overridden.
 *
 * The engine (CyberConnect2's nucc framework) paces itself, not through sceVideoOutSetFlipRate (it always passes 0):
 * its 'numm VSyncCallbackThread' (guest 0xca77b0) calls sceVideoOutWaitVblank in a loop and sets bit 1 of an event
 * flag every <interval> vblanks; the frame step (0xca4ce0) waits for that bit at 0xca4eb4 when the interval is not 0.
 * The interval is a field of the frame-system object (*(image+0x22af8a0) + 0xd8); the game sets it to 2 (30 fps on
 * a 60 Hz vblank). The same field feeds the engine's frame-rate helpers (0xcb8630/0xcb8660/0xcb8690: 59.94/interval
 * fps, 1e6/fps us), which game code uses for frame-counted timeouts.
 *
 * BB_JOJO_FRAME_LOG=1: every 5 s, the engine's frame count (+0xd0) per wall second and the interval.
 * BB_JOJO_VSYNC_INTERVAL=<n> (1..4): the interval the engine paces itself to (1 = every vblank = 60 fps), written into
 * the field and kept there. Experimental; see docs/jojo/framerate.md for what it does to the game's speed.
 *
 * The vsync thread counts vblanks with "if (count < interval && ++count == interval) { set bit; count = 0; }", so a
 * count already at a lowered interval would never fire again (the game hangs on a black screen). With the override
 * its "count >= interval" branch (0xca7816, jae) goes to the set-and-reset path instead: one byte, the jump's target.
 *
 * Both act only when the frame step's wait is seen at its known place and the code there matches this release. */
#include "runtime.h"
#ifdef _WIN32
#include <windows.h>
#else
#include <sys/mman.h>
#endif
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define WAIT_RETURN  0xca4eb9u   /* return address of the frame step's sceKernelWaitEventFlag */
#define WAIT_CHECK   0xca4e91u   /* cmp dword ptr [r14+0xd8],0 just before it */
#define FRAME_OBJECT 0x22af8a0u  /* pointer to the frame-system object */
#define VSYNC_JAE    0xca7816u  /* jae +0x1c (skip) in the vsync thread; +0x06 = set the bit and reset the count */
#define OFF_FRAMES   0xd0u
#define OFF_INTERVAL 0xd8u

static int env_int(const char *name, int fallback) {
    const char *e=getenv(name);
    return e && *e ? atoi(e) : fallback;
}
/* One byte of guest code (the page made writable for the store, then restored). */
static int patch_byte(uintptr_t at, unsigned char from, unsigned char to) {
    volatile unsigned char *p=(volatile unsigned char *)at;
    if (*p==to) return 1;
    if (*p!=from) return 0;
#ifdef _WIN32
    DWORD old;
    if (!VirtualProtect((void *)at,1,PAGE_EXECUTE_READWRITE,&old)) return 0;
    *p=to;
    VirtualProtect((void *)at,1,old,&old);
    FlushInstructionCache(GetCurrentProcess(),(void *)at,1);
#else
    const uintptr_t page=at&~(uintptr_t)4095;
    if (mprotect((void *)page,4096,PROT_READ|PROT_WRITE|PROT_EXEC)) return 0;
    *p=to;
    mprotect((void *)page,4096,PROT_READ|PROT_EXEC);
#endif
    return 1;
}
static double now_s(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC,&ts);
    return (double)ts.tv_sec+ts.tv_nsec*1e-9;
}

/* Called by sceKernelWaitEventFlag with the guest return address (runtime_eventflag.c). */
void runtime_framerate_flag_wait(const void *ret) {
    static int state=-1, log_on, want;
    const uintptr_t base=runtime_image_base();
    if (state==0) return;
    if (state<0) {
        log_on=env_int("BB_JOJO_FRAME_LOG",0)==1;
        want=env_int("BB_JOJO_VSYNC_INTERVAL",0);
        if (want<0 || want>4) want=0;
        state=(log_on || want) ? 1 : 0;
        if (!state) return;
    }
    if ((uintptr_t)ret!=base+WAIT_RETURN) return;
    static int checked;
    static volatile int32_t *interval; static volatile int32_t *frames;
    if (!checked) {
        static const unsigned char code[]={0x41,0x83,0xbe,0xd8,0x00,0x00,0x00,0x00};
        checked=1;
        static const unsigned char vsync[]={0x39,0xcb,0x73,0x1c,0xff,0xc3,0x39,0xcb,0x75,0x16}; /* cmp ebx,ecx; jae; inc; cmp; jne */
        if (runtime_image_size()<=FRAME_OBJECT+8 || memcmp((const void *)(base+WAIT_CHECK),code,sizeof(code)) ||
            (memcmp((const void *)(base+VSYNC_JAE-2),vsync,sizeof(vsync)) && *(const unsigned char *)(base+VSYNC_JAE+1)!=0x06)) {
            printf("Frame rate: the frame step's code is not the known release's; BB_JOJO_* frame options off\n");
            state=0;
            return;
        }
        const uintptr_t object=*(const uintptr_t *)(base+FRAME_OBJECT);
        if (!object) { checked=0; return; }
        interval=(volatile int32_t *)(object+OFF_INTERVAL);
        frames=(volatile int32_t *)(object+OFF_FRAMES);
        printf("Frame rate: the engine paces to every %d vblanks%s\n",*interval,
               want ? "" : " (BB_JOJO_VSYNC_INTERVAL not set)");
        if (want && !patch_byte(base+VSYNC_JAE+1,0x1c,0x06)) {
            printf("Frame rate: the vsync thread's counter could not be patched; BB_JOJO_VSYNC_INTERVAL off\n");
            want=0;
        }
        if (want) printf("Frame rate: BB_JOJO_VSYNC_INTERVAL=%d: the engine paces to every %d vblank%s\n",want,want,
                         want==1 ? "" : "s");
    }
    if (want && *interval!=want) {
        static int rewrites;
        if (rewrites++<20) printf("Frame rate: the game set the interval to %d; %d kept\n",*interval,want);
        *interval=want;
    }
    if (log_on) {
        static double t0, start; static int32_t f0, seen;
        const double t=now_s();
        if (start==0.0) start=t;
        if (!want && *interval!=seen) {
            printf("Frame rate: the game set the interval to %d at %.1f s\n",*interval,t-start);
            seen=*interval;
        }
        if (t0==0.0) { t0=t; f0=*frames; return; }
        if (t-t0>=5.0) {
            const int32_t f=*frames;
            printf("Frame rate: %d engine frames in %.2f s (%.2f per second), interval %d, at %.0f s\n",f-f0,t-t0,
                   (f-f0)/(t-t0),*interval,t-start);
            fflush(stdout);
            t0=t; f0=f;
        }
    }
}
