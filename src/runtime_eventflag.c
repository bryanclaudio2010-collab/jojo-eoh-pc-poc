/* libkernel event flags: a 64-bit pattern that threads wait on for all (AND) or any (OR) of a set of bits,
 * optionally clearing all bits or the waited bits when the wait is satisfied. Waiters are served in arrival order
 * (FIFO; the PRIO attribute is treated the same), so a waiter that clears bits hides them from those behind it,
 * as on the PS4. A SINGLE flag allows one waiter at a time (a second gets EPERM); MULTI allows any number.
 * Cancel and delete wake every waiter with ECANCELED / EACCES. */
#define _GNU_SOURCE
#include "runtime.h"
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <errno.h>

#define ERR(n) ((int32_t)(UINT32_C(0x80020000)|(n)))
#define E_PERM ERR(1)
#define E_SRCH ERR(3)
#define E_NOMEM ERR(12)
#define E_ACCES ERR(13)
#define E_FAULT ERR(14)
#define E_BUSY ERR(16)
#define E_INVAL ERR(22)
#define E_TIMEDOUT ERR(60)
#define E_NAMETOOLONG ERR(63)
#define E_CANCELED ERR(85)
enum { ATTR_TH_FIFO=0x01, ATTR_TH_PRIO=0x02, ATTR_SINGLE=0x10, ATTR_MULTI=0x20 };
enum { WAIT_AND=0x01, WAIT_OR=0x02, WAIT_CLEAR_ALL=0x10, WAIT_CLEAR_PAT=0x20 };
enum { WAITING=0, SATISFIED, CANCELED, DELETED };

typedef struct Waiter {
    struct Waiter *next;
    uint64_t bits, result;
    uint32_t mode;
    int state;
    pthread_cond_t cond;
} Waiter;
typedef struct {
    uint32_t magic, attr;
    uint64_t pattern;
    pthread_mutex_t lock;
    Waiter *head, *tail;
    unsigned waiters;
    int deleted;
    char name[32];
} EventFlag;
#define MAGIC 0x45464c47u /* "EFLG" */

static _Atomic uint64_t created, deleted_count, waits, sets, timeouts;

/* BB_EVF_TRACE=1 (diagnosis): every create, set, clear and wait with the flag's name, bits, mode and pattern, and the
 * game code that asked (first 2000 lines). */
static int trace_on(void) {
    static int on=-1;
    if (on<0) { const char *e=getenv("BB_EVF_TRACE"); on=e && e[0]=='1'; }
    return on;
}
static void trace(const char *op, const void *f, const char *name, uint64_t bits, uint32_t mode, uint64_t pattern, const void *ret) {
    static _Atomic int lines;
    if (!trace_on() || ++lines>2000) return;
    const uintptr_t base=runtime_image_base(), at=(uintptr_t)ret;
    printf("EVF %s %p '%s' bits=%#llx mode=%#x pattern=%#llx from %#llx\n",op,f,name,(unsigned long long)bits,mode,
           (unsigned long long)pattern,(unsigned long long)(at>=base && at-base<runtime_image_size() ? at-base : at));
}
#define TRACE(op,f,bits,mode) trace(op,f,(f) ? (f)->name : "",bits,mode,(f) ? (f)->pattern : 0,__builtin_return_address(0))
static int valid(const EventFlag *f) { return f && f->magic==MAGIC && !f->deleted; }
static int matches(uint64_t pattern, uint64_t bits, uint32_t mode) {
    return (mode&WAIT_AND) ? (pattern&bits)==bits : (pattern&bits)!=0;
}
static void clear_for(EventFlag *f, uint64_t bits, uint32_t mode) {
    if (mode&WAIT_CLEAR_ALL) f->pattern=0;
    else if (mode&WAIT_CLEAR_PAT) f->pattern&=~bits;
}
static int check_mode(uint32_t mode) {
    const uint32_t wait=mode&0xf, clear=mode&0xf0;
    if (wait!=WAIT_AND && wait!=WAIT_OR) return 0;
    if (clear && clear!=WAIT_CLEAR_ALL && clear!=WAIT_CLEAR_PAT) return 0;
    return !(mode&~0x33u);
}
static void unlink_waiter(EventFlag *f, Waiter *w) {
    Waiter **p=&f->head, *prev=NULL;
    while (*p && *p!=w) { prev=*p; p=&(*p)->next; }
    if (!*p) return;
    *p=w->next;
    if (f->tail==w) f->tail=prev;
    --f->waiters;
}
/* Serves the waiting threads in order with the current pattern (lock held). */
static void serve(EventFlag *f) {
    for (Waiter *w=f->head, *next; w; w=next) {
        next=w->next;
        if (!matches(f->pattern,w->bits,w->mode)) continue;
        w->result=f->pattern;
        clear_for(f,w->bits,w->mode);
        w->state=SATISFIED;
        unlink_waiter(f,w);
        pthread_cond_signal(&w->cond);
    }
}

static ABI int32_t create_flag(EventFlag **out, const char *name, uint32_t attr, uint64_t pattern, const void *param) {
    (void)param;
    if (!out || !name) return E_INVAL;
    if (strlen(name)>31) return E_NAMETOOLONG;
    uint32_t th=attr&0x0f, multi=attr&0xf0;
    if (attr&~0x33u || th==(ATTR_TH_FIFO|ATTR_TH_PRIO) || multi==(ATTR_SINGLE|ATTR_MULTI)) return E_INVAL;
    if (!multi) attr|=ATTR_SINGLE;
    EventFlag *f=calloc(1,sizeof(*f));
    if (!f) return E_NOMEM;
    f->magic=MAGIC; f->attr=attr; f->pattern=pattern;
    pthread_mutex_init(&f->lock,NULL);
    snprintf(f->name,sizeof(f->name),"%s",name);
    *out=f;
    ++created;
    TRACE("create",f,pattern,attr);
    return 0;
}
static ABI int32_t delete_flag(EventFlag *f) {
    if (!valid(f)) return E_SRCH;
    pthread_mutex_lock(&f->lock);
    f->deleted=1;
    for (Waiter *w=f->head; w; w=w->next) { w->state=DELETED; pthread_cond_signal(&w->cond); }
    f->head=f->tail=NULL;
    const int busy=f->waiters!=0;
    f->waiters=0;
    pthread_mutex_unlock(&f->lock);
    /* Woken waiters still touch the object while they return: it is kept (a few dozen bytes per deleted flag). */
    if (!busy) { f->magic=0; }
    ++deleted_count;
    return 0;
}
static ABI int32_t set_flag(EventFlag *f, uint64_t bits) {
    if (!valid(f)) return E_SRCH;
    pthread_mutex_lock(&f->lock);
    f->pattern|=bits;
    TRACE("set",f,bits,0);
    serve(f);
    pthread_mutex_unlock(&f->lock);
    ++sets;
    return 0;
}
static ABI int32_t clear_flag(EventFlag *f, uint64_t bits) {
    if (!valid(f)) return E_SRCH;
    pthread_mutex_lock(&f->lock);
    f->pattern&=bits;
    TRACE("clear",f,bits,0);
    pthread_mutex_unlock(&f->lock);
    return 0;
}
static ABI int32_t cancel_flag(EventFlag *f, uint64_t pattern, int32_t *woken) {
    if (!valid(f)) return E_SRCH;
    pthread_mutex_lock(&f->lock);
    if (woken) *woken=(int32_t)f->waiters;
    for (Waiter *w=f->head; w; w=w->next) { w->state=CANCELED; w->result=pattern; pthread_cond_signal(&w->cond); }
    f->head=f->tail=NULL; f->waiters=0;
    f->pattern=pattern;
    pthread_mutex_unlock(&f->lock);
    return 0;
}
static ABI int32_t poll_flag(EventFlag *f, uint64_t bits, uint32_t mode, uint64_t *result) {
    if (!valid(f)) return E_SRCH;
    if (!bits || !check_mode(mode)) return E_INVAL;
    pthread_mutex_lock(&f->lock);
    if ((f->attr&ATTR_SINGLE) && f->waiters) { pthread_mutex_unlock(&f->lock); return E_PERM; }
    int32_t r=0;
    TRACE("poll",f,bits,mode);
    if (matches(f->pattern,bits,mode)) {
        if (result) *result=f->pattern;
        clear_for(f,bits,mode);
    } else {
        if (result) *result=f->pattern;
        r=E_BUSY;
    }
    pthread_mutex_unlock(&f->lock);
    return r;
}
static int64_t now_ns(void) { struct timespec t; clock_gettime(CLOCK_REALTIME,&t); return (int64_t)t.tv_sec*1000000000+t.tv_nsec; }
static ABI int32_t wait_flag(EventFlag *f, uint64_t bits, uint32_t mode, uint64_t *result, uint32_t *timeout_us) {
    if (!valid(f)) return E_SRCH;
    if (!bits || !check_mode(mode)) return E_INVAL;
    runtime_framerate_flag_wait(__builtin_return_address(0)); /* JoJo's frame pacing (runtime_framerate.c) */
    const double t0=runtime_wait_begin();
    pthread_mutex_lock(&f->lock);
    if ((f->attr&ATTR_SINGLE) && f->waiters) { pthread_mutex_unlock(&f->lock); return E_PERM; }
    ++waits;
    TRACE("wait",f,bits,mode);
    if (matches(f->pattern,bits,mode)) {
        if (result) *result=f->pattern;
        clear_for(f,bits,mode);
        pthread_mutex_unlock(&f->lock);
        return 0;
    }
    if (timeout_us && !*timeout_us) {
        if (result) *result=f->pattern;
        pthread_mutex_unlock(&f->lock);
        ++timeouts;
        return E_TIMEDOUT;
    }
    Waiter w={.bits=bits,.mode=mode,.state=WAITING};
    pthread_cond_init(&w.cond,NULL);
    if (f->tail) f->tail->next=&w; else f->head=&w;
    f->tail=&w; ++f->waiters;
    const int64_t start=now_ns(), deadline=timeout_us ? start+(int64_t)*timeout_us*1000 : 0;
    while (w.state==WAITING) {
        if (!timeout_us) { pthread_cond_wait(&w.cond,&f->lock); continue; }
        struct timespec ts={.tv_sec=(time_t)(deadline/1000000000),.tv_nsec=(long)(deadline%1000000000)};
        if (pthread_cond_timedwait(&w.cond,&f->lock,&ts)==ETIMEDOUT && w.state==WAITING) {
            unlink_waiter(f,&w);
            break;
        }
    }
    int32_t r=0;
    switch (w.state) {
    case SATISFIED: if (result) *result=w.result; break;
    case CANCELED: if (result) *result=w.result; r=E_CANCELED; break;
    case DELETED: r=E_ACCES; break;
    default: if (result) *result=f->pattern; r=E_TIMEDOUT; ++timeouts; break;
    }
    if (timeout_us) {
        const int64_t left=deadline-now_ns();
        *timeout_us=r==E_TIMEDOUT || left<=0 ? 0 : (uint32_t)(left/1000);
    }
    pthread_mutex_unlock(&f->lock);
    pthread_cond_destroy(&w.cond);
    TRACE(r ? "wait-fail" : "woken",f,bits,mode);
    runtime_wait_end("event flag",t0);
    return r;
}

static const RuntimeExport exports[]={
    {"sceKernelCreateEventFlag",create_flag}, {"sceKernelDeleteEventFlag",delete_flag},
    {"sceKernelSetEventFlag",set_flag}, {"sceKernelClearEventFlag",clear_flag},
    {"sceKernelCancelEventFlag",cancel_flag}, {"sceKernelPollEventFlag",poll_flag},
    {"sceKernelWaitEventFlag",wait_flag},
};
uintptr_t runtime_eventflag_resolve(const char *name) { return RUNTIME_LOOKUP(exports,name); }
void runtime_eventflag_report(void) {
    printf("Runtime: event flags created=%llu, deleted=%llu, waits=%llu, sets=%llu, timeouts=%llu\n",
           (unsigned long long)created,(unsigned long long)deleted_count,(unsigned long long)waits,
           (unsigned long long)sets,(unsigned long long)timeouts);
}
