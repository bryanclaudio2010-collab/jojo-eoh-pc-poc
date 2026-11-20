/* What libc's unwinder (C++ exceptions, backtraces) asks the kernel about the loaded modules, and the context switch
 * it ends with.
 *  - sceKernelGetModuleInfoForUnwind / sceKernelGetModuleInfoFromAddr: the module holding an address, with its
 *    .eh_frame_hdr (the binary search table of FDEs) and .eh_frame. The modules are the linked image's parts: the
 *    executable from offset 0 up to the first linked module, then each linked PRX (probe.c's module table). Each
 *    one's header is found in its readable segments (version 1, pcrel sdata4 .eh_frame pointer, udata4 count,
 *    datarel sdata4 table: the form every PS4 module uses; red_zone.c reads the same) and checked entry by entry.
 *  - __Ux86_64_setcontext / sigreturn: resume a ucontext. The layout is the one libc's own getcontext writes
 *    (libc.prx 0x53f4c, SDK 2.508): mcontext at +0x40, rdi +0x48 rsi +0x50 rdx +0x58 rcx +0x60 r8 +0x68 r9 +0x70
 *    rax +0x78 rbx +0x80 rbp +0x88 r10 +0x90 r11 +0x98 r12-r15 +0xa0.. rip +0xe0 rflags +0xf0 rsp +0xf8, fxsave
 *    area +0x120 (owned-fp word +0x118).
 *  - __elf_phdr_match_addr, __pthread_cxa_finalize, _is_signal_return: libc's __cxa_finalize and the unwinder's
 *    signal-frame check. */
#define _GNU_SOURCE
#include "runtime.h"
#include <stdio.h>
#include <string.h>

#define ERR(n) ((int32_t)(UINT32_C(0x80020000)|(n)))
typedef struct {
    uint64_t base, size;
    char name[32];
    uint64_t hdr, hdr_size, eh_frame, eh_frame_size; /* absolute addresses */
} UnwindModule;
static UnwindModule modules[17];
static int module_count;
typedef struct { uint64_t address, size, flags; } UnwindSegment;
static UnwindSegment segments[64];
static int segment_count;

static int32_t rd32(uint64_t a) { int32_t v; memcpy(&v,(const void *)(uintptr_t)a,4); return v; }
static uint32_t ru32(uint64_t a) { uint32_t v; memcpy(&v,(const void *)(uintptr_t)a,4); return v; }
static int readable(uint64_t a, uint64_t n) {
    for (int i=0;i<segment_count;++i)
        if ((segments[i].flags&4) && a>=segments[i].address && n<=segments[i].size && a-segments[i].address<=segments[i].size-n) return 1;
    return 0;
}
/* .eh_frame from its start: CIE/FDE records up to the zero terminator (or the end of readable memory). */
static uint64_t eh_frame_length(uint64_t start, uint64_t limit) {
    uint64_t at=start;
    while (at+4<=limit && readable(at,4)) {
        uint64_t length=ru32(at), header=4;
        if (!length) { at+=4; break; }
        if (length==0xffffffffu) {
            if (!readable(at+4,8)) break;
            memcpy(&length,(const void *)(uintptr_t)(at+4),8); header=12;
        }
        if (length>limit-at) break;
        at+=header+length;
    }
    return at-start;
}
static void find_header(UnwindModule *m) {
    const uint64_t lo=m->base, hi=m->base+m->size;
    uint32_t best=0;
    for (int s=0;s<segment_count;++s) {
        if (!(segments[s].flags&4)) continue;
        uint64_t a=segments[s].address>lo ? segments[s].address : lo;
        const uint64_t e=segments[s].address+segments[s].size<hi ? segments[s].address+segments[s].size : hi;
        for (a=(a+3)&~(uint64_t)3; a+12<=e; a+=4) {
            const unsigned char *h=(const unsigned char *)(uintptr_t)a;
            if (h[0]!=1 || h[1]!=0x1b || h[2]!=0x03 || h[3]!=0x3b) continue;
            const uint32_t count=ru32(a+8);
            if (!count || count<=best || a+12+(uint64_t)count*8>e) continue;
            const uint64_t frame=a+4+(uint64_t)(int64_t)rd32(a+4);
            if (frame<lo || frame>=hi) continue;
            int good=1; uint64_t previous=0;
            for (uint32_t i=0;i<count && good;++i) {
                const uint64_t start=a+(uint64_t)(int64_t)rd32(a+12+8*(uint64_t)i), fde=a+(uint64_t)(int64_t)rd32(a+16+8*(uint64_t)i);
                if (start<lo || start>=hi || start<previous || fde<lo || fde>=hi) good=0;
                previous=start;
            }
            if (!good) continue;
            best=count;
            m->hdr=a; m->hdr_size=12+(uint64_t)count*8; m->eh_frame=frame;
            const uint64_t frame_end=hi;
            m->eh_frame_size=eh_frame_length(frame,frame_end);
        }
    }
}
/* probe.c, after relocation: the image, its segments (image offsets) and the linked modules (offsets, sizes). */
void runtime_unwind_configure(const uint64_t (*segs)[3], int nsegs, const uint64_t *bases, const uint64_t *sizes, int count) {
    const uint64_t image=(uint64_t)runtime_image_base(), size=runtime_image_size();
    segment_count=0;
    for (int i=0;i<nsegs && segment_count<64;++i)
        segments[segment_count++]=(UnwindSegment){image+segs[i][0],segs[i][1],segs[i][2]};
    uint64_t first=size;
    for (int i=0;i<count;++i) if (bases[i]<first) first=bases[i];
    module_count=0;
    modules[module_count++]=(UnwindModule){image,first,"eboot.bin",0,0,0,0};
    for (int i=0;i<count && module_count<17;++i) {
        UnwindModule m={image+bases[i],sizes[i],"",0,0,0,0};
        snprintf(m.name,sizeof(m.name),i==0 ? "libc.prx" : "module%d.prx",i);
        modules[module_count++]=m;
    }
    for (int i=0;i<module_count;++i) {
        find_header(&modules[i]);
        printf("Unwind: %s at image offset %#llx: .eh_frame_hdr %#llx (%llu FDEs), .eh_frame %llu bytes\n",modules[i].name,
               (unsigned long long)(modules[i].base-image),(unsigned long long)(modules[i].hdr ? modules[i].hdr-image : 0),
               (unsigned long long)(modules[i].hdr_size>12 ? (modules[i].hdr_size-12)/8 : 0),(unsigned long long)modules[i].eh_frame_size);
    }
}
static const UnwindModule *module_of(uint64_t address, int *index) {
    for (int i=0;i<module_count;++i)
        if (address>=modules[i].base && address-modules[i].base<modules[i].size) { if (index) *index=i; return &modules[i]; }
    return NULL;
}

/* OrbisModuleInfoForUnwind: st_size, name[256], eh_frame_hdr, eh_frame, eh_frame_size, seg0 address, seg0 size. */
typedef struct { uint64_t st_size; char name[256]; uint64_t eh_frame_hdr, eh_frame, eh_frame_size, seg0, seg0_size; } InfoForUnwind;
_Static_assert(sizeof(InfoForUnwind)==0x130,"OrbisModuleInfoForUnwind layout");
static ABI int32_t module_info_for_unwind(uint64_t address, int32_t flags, InfoForUnwind *info) {
    if (flags>=3) { if (info) memset(info,0,sizeof(*info)); return ERR(22); }
    if (!info) return ERR(14);
    if (info->st_size<sizeof(*info)) return ERR(22);
    const UnwindModule *m=module_of(address,NULL);
    if (!m) return ERR(3);
    const uint64_t st_size=info->st_size;
    memset(info,0,sizeof(*info));
    info->st_size=st_size;
    snprintf(info->name,sizeof(info->name),"%s",m->name);
    info->eh_frame_hdr=m->hdr; info->eh_frame=m->eh_frame; info->eh_frame_size=m->eh_frame_size;
    info->seg0=m->base; info->seg0_size=m->size;
    return 0;
}
/* OrbisKernelModuleInfoEx (0x1a8 bytes). */
typedef struct {
    uint64_t st_size; char name[256]; int32_t id; uint32_t tls_index; uint64_t tls_init; uint32_t tls_init_size, tls_size,
    tls_offset, tls_align; uint64_t init_proc, fini_proc, reserved1, reserved2, eh_frame_hdr, eh_frame;
    uint32_t eh_frame_hdr_size, eh_frame_size;
    struct { uint64_t address; uint32_t size; int32_t prot; } segments[4];
    uint32_t segment_count, ref_count;
} ModuleInfoEx;
_Static_assert(sizeof(ModuleInfoEx)==0x1a8,"OrbisKernelModuleInfoEx layout");
static ABI int32_t module_info_from_address(uint64_t address, int32_t flags, ModuleInfoEx *info) {
    if (flags!=1 && flags!=2) return ERR(22);
    if (!info) return ERR(14);
    int index=0;
    const UnwindModule *m=module_of(address,&index);
    if (!m) return ERR(3);
    memset(info,0,sizeof(*info));
    info->st_size=sizeof(*info);
    snprintf(info->name,sizeof(info->name),"%s",m->name);
    info->id=index; info->ref_count=1;
    info->eh_frame_hdr=m->hdr; info->eh_frame=m->eh_frame;
    info->eh_frame_hdr_size=(uint32_t)m->hdr_size; info->eh_frame_size=(uint32_t)m->eh_frame_size;
    info->segments[0].address=m->base; info->segments[0].size=(uint32_t)m->size; info->segments[0].prot=5;
    info->segment_count=1;
    return 0;
}
/* libc's __cxa_finalize(module): does a registered destructor belong to that module? */
static ABI int32_t elf_phdr_match_addr(const ModuleInfoEx *info, uint64_t address) {
    if (!info) return 0;
    int index=-1;
    if (!module_of(address,&index)) return 0;
    return index==info->id;
}
static ABI void pthread_cxa_finalize(const void *info) { (void)info; } /* no thread-specific destructors per module */
static ABI int32_t is_signal_return(uint64_t address) { (void)address; return 0; } /* no signal trampolines */

/* __Ux86_64_setcontext(const ucontext_t *): the FP/SSE state when the context owns it (+0x118 != 0x20000 "none"),
 * then every general register, rsp, and a jump to rip (pushed onto the target stack, as libunwind does). */
void runtime_unwind_setcontext(const void *context);
__asm__(".text\n.globl runtime_unwind_setcontext\nruntime_unwind_setcontext:\n"
        "  testq $15, %rdi\n  jnz 1f\n"
        "  cmpq $0x20001, 0x118(%rdi)\n  jne 1f\n"
        "  fxrstor 0x120(%rdi)\n"
        "1:\n"
        "  movq 0x68(%rdi), %r8\n  movq 0x70(%rdi), %r9\n  movq 0x90(%rdi), %r10\n  movq 0x98(%rdi), %r11\n"
        "  movq 0xa0(%rdi), %r12\n  movq 0xa8(%rdi), %r13\n  movq 0xb0(%rdi), %r14\n  movq 0xb8(%rdi), %r15\n"
        "  movq 0x80(%rdi), %rbx\n  movq 0x88(%rdi), %rbp\n  movq 0x78(%rdi), %rax\n  movq 0x58(%rdi), %rdx\n"
        "  movq 0x50(%rdi), %rsi\n  movq 0xf8(%rdi), %rsp\n  pushq 0xe0(%rdi)\n  movq 0x60(%rdi), %rcx\n"
        "  movq 0x48(%rdi), %rdi\n  ret\n");

static const RuntimeExport exports[]={
    {"sceKernelGetModuleInfoForUnwind",module_info_for_unwind}, {"sceKernelGetModuleInfoFromAddr",module_info_from_address},
    {"__elf_phdr_match_addr",elf_phdr_match_addr}, {"__pthread_cxa_finalize",pthread_cxa_finalize},
    {"_is_signal_return",is_signal_return},
    {"__Ux86_64_setcontext",runtime_unwind_setcontext}, {"_Ux86_64_setcontext",runtime_unwind_setcontext},
    {"sigreturn",runtime_unwind_setcontext},
};
uintptr_t runtime_unwind_resolve(const char *name) { return RUNTIME_LOOKUP(exports,name); }
