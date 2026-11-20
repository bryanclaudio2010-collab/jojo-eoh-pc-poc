/* Runs a program under a minimal Windows debugger and reports what ends it: every second-chance exception and,
 * when the process dies without one, the last first-chance exceptions before the exit (code, address, thread,
 * registers). For crashes that kill the process before its own exception handler can say anything (a fault
 * whose exception frame cannot be pushed, a corrupted stack).
 * Usage: catch_exit.exe [-q] program args...   (-q: no line per first-chance exception)
 * Build: clang -O2 tools/catch_exit.c -o out/catch_exit.exe */
#include <windows.h>
#include <stdio.h>
#include <string.h>

#define RING 16
typedef struct { DWORD code, tid; DWORD64 address, info0, info1, rsp, rip; } Seen;
static Seen ring[RING];
static HANDLE process;
#define MODULES 512
static struct { DWORD64 base; char name[260]; } modules[MODULES];
static int module_count;
static void add_module(HANDLE file, void *base) {
    if (module_count>=MODULES) return;
    modules[module_count].base=(DWORD64)base;
    if (!file || !GetFinalPathNameByHandleA(file,modules[module_count].name,260,0)) strcpy(modules[module_count].name,"?");
    ++module_count;
}
static void print_module(DWORD64 address) {
    int best=-1;
    for (int i=0;i<module_count;++i) if (modules[i].base<=address && (best<0 || modules[i].base>modules[best].base)) best=i;
    if (best>=0) fprintf(stderr,"  in %s+0x%llx\n",modules[best].name,address-modules[best].base);
}
static unsigned ring_n;

static void print_context(DWORD tid) {
    HANDLE t=OpenThread(THREAD_GET_CONTEXT|THREAD_QUERY_INFORMATION,FALSE,tid);
    if (!t) return;
    CONTEXT c; memset(&c,0,sizeof(c)); c.ContextFlags=CONTEXT_FULL;
    if (GetThreadContext(t,&c))
        fprintf(stderr,"  rip=%016llx rsp=%016llx rbp=%016llx rax=%016llx rbx=%016llx\n  rcx=%016llx rdx=%016llx rsi=%016llx rdi=%016llx\n"
                "  r8=%016llx r9=%016llx r10=%016llx r11=%016llx r12=%016llx\n  r13=%016llx r14=%016llx r15=%016llx\n",
                c.Rip,c.Rsp,c.Rbp,c.Rax,c.Rbx,c.Rcx,c.Rdx,c.Rsi,c.Rdi,c.R8,c.R9,c.R10,c.R11,c.R12,c.R13,c.R14,c.R15);
    /* The memory around rsp: which allocation the stack is in, and how far it reaches. */
    for (int k=0;k<3;++k) {
        MEMORY_BASIC_INFORMATION m;
        const DWORD64 at=c.Rsp+(DWORD64)k*0x100000-(k==0 ? 0x100 : 0);
        if (VirtualQueryEx(process,(void *)(uintptr_t)at,&m,sizeof(m)))
            fprintf(stderr,"  memory at %#llx: allocation %p, region %p+%#llx, state %#lx, protect %#lx\n",(unsigned long long)at,
                    m.AllocationBase,m.BaseAddress,(unsigned long long)m.RegionSize,m.State,m.Protect);
    }
    /* Code addresses on the stack above rsp: modules by name, the guest image (CATCH_IMAGE=base,size) as offsets. */
    static DWORD64 words[0x1000];
    SIZE_T got=0;
    DWORD64 image=0, image_size=0;
    const char *env=getenv("CATCH_IMAGE");
    if (env) sscanf(env,"%llx,%llx",&image,&image_size);
    /* From the first committed page at or above rsp (rsp may sit in reserved memory after an overflow); then the
     * top 32 KiB of that committed stretch (where the thread started). */
    DWORD64 from=c.Rsp, top=0;
    for (int k=0;k<64;++k) {
        MEMORY_BASIC_INFORMATION m;
        if (!VirtualQueryEx(process,(void *)(uintptr_t)from,&m,sizeof(m))) break;
        if (m.State==MEM_COMMIT) { top=(DWORD64)(uintptr_t)m.BaseAddress+m.RegionSize; break; }
        from=(DWORD64)(uintptr_t)m.BaseAddress+m.RegionSize;
    }
    for (int pass=0;pass<2;++pass) {
    const DWORD64 start=pass==0 ? from : (top>sizeof(words) ? top-sizeof(words) : 0);
    if (!start) continue;
    fprintf(stderr,"  stack words from %#llx:\n",(unsigned long long)start);
    got=0;
    if (ReadProcessMemory(process,(void *)(uintptr_t)start,words,sizeof(words),&got) || got) {
        int shown=0;
        for (SIZE_T i=0;i<got/8 && shown<80;++i) {
            DWORD64 v=words[i];
            if (image && v>=image && v<image+image_size) { fprintf(stderr,"  [rsp+%#llx] guest+%#llx\n",(unsigned long long)i*8,v-image); ++shown; }
            else if (!image && v>=0x8000000ull && v<0x20000000ull) { fprintf(stderr,"  [rsp+%#llx] low %#llx\n",(unsigned long long)i*8,v); ++shown; }
            else if (v>=0x7ff000000000ull && v<0x800000000000ull) { fprintf(stderr,"  [rsp+%#llx] ",(unsigned long long)i*8); print_module(v); ++shown; }
        }
    }
    }
    CloseHandle(t);
}
static void print_seen(const Seen *s) {
    fprintf(stderr,"  exception %08lx at %016llx thread %lu info %llx %llx\n",s->code,s->address,s->tid,s->info0,s->info1);
}

int main(int argc, char **argv) {
    int quiet=0, first=1;
    if (argc>1 && !strcmp(argv[1],"-q")) { quiet=1; first=2; }
    if (argc<=first) { fprintf(stderr,"usage: catch_exit [-q] program args...\n"); return 2; }
    char command[32768]; size_t n=0;
    for (int i=first;i<argc;++i) n+=(size_t)snprintf(command+n,sizeof(command)-n,"%s\"%s\"",i>first?" ":"",argv[i]);
    STARTUPINFOA si; PROCESS_INFORMATION pi; memset(&si,0,sizeof(si)); si.cb=sizeof(si);
    if (!CreateProcessA(NULL,command,NULL,NULL,TRUE,DEBUG_ONLY_THIS_PROCESS,NULL,NULL,&si,&pi)) {
        fprintf(stderr,"catch_exit: CreateProcess failed (%lu)\n",GetLastError()); return 2;
    }
    process=pi.hProcess;
    DEBUG_EVENT e;
    DWORD exit_code=0;
    int initial_break=1, detailed=0;
    while (WaitForDebugEvent(&e,INFINITE)) {
        DWORD status=DBG_CONTINUE;
        switch (e.dwDebugEventCode) {
        case EXCEPTION_DEBUG_EVENT: {
            const EXCEPTION_RECORD *r=&e.u.Exception.ExceptionRecord;
            if (initial_break && r->ExceptionCode==EXCEPTION_BREAKPOINT) { initial_break=0; break; }
            Seen s={r->ExceptionCode,e.dwThreadId,(DWORD64)r->ExceptionAddress,
                    r->NumberParameters>0 ? r->ExceptionInformation[0] : 0,r->NumberParameters>1 ? r->ExceptionInformation[1] : 0,0,0};
            ring[ring_n++%RING]=s;
            if (!e.u.Exception.dwFirstChance) {
                fprintf(stderr,"catch_exit: SECOND-CHANCE exception:\n"); print_seen(&s); print_module(s.address); print_context(e.dwThreadId);
            } else if ((r->ExceptionCode==EXCEPTION_STACK_OVERFLOW ||
                        (r->ExceptionCode==EXCEPTION_ACCESS_VIOLATION && s.info1<0x8000000ull)) && detailed<8) {
                /* A stack overflow, or a fault in low memory (thread stacks; the GPU-tracked guest memory lies far
                 * above): the process may die before its own handler can report it. */
                ++detailed;
                fprintf(stderr,"catch_exit: first-chance %s:\n",r->ExceptionCode==EXCEPTION_STACK_OVERFLOW ? "STACK OVERFLOW" : "low-memory fault");
                print_seen(&s); print_module(s.address); print_context(e.dwThreadId);
            } else if (!quiet && r->ExceptionCode!=0x406D1388 && r->ExceptionCode!=0x40010006 && r->ExceptionCode!=0x4001000A) {
                fprintf(stderr,"catch_exit: first-chance:\n"); print_seen(&s);
            }
            /* Not handled here: the program's own handlers see it as without a debugger. */
            status=DBG_EXCEPTION_NOT_HANDLED;
            if (r->ExceptionCode==0x406D1388 || r->ExceptionCode==0x40010006 || r->ExceptionCode==0x4001000A) status=DBG_CONTINUE;
            break;
        }
        case CREATE_PROCESS_DEBUG_EVENT: add_module(e.u.CreateProcessInfo.hFile,e.u.CreateProcessInfo.lpBaseOfImage); if (e.u.CreateProcessInfo.hFile) CloseHandle(e.u.CreateProcessInfo.hFile); break;
        case LOAD_DLL_DEBUG_EVENT: add_module(e.u.LoadDll.hFile,e.u.LoadDll.lpBaseOfDll); if (e.u.LoadDll.hFile) CloseHandle(e.u.LoadDll.hFile); break;
        case EXIT_PROCESS_DEBUG_EVENT:
            exit_code=e.u.ExitProcess.dwExitCode;
            fprintf(stderr,"catch_exit: process exited with 0x%08lx; last exceptions (oldest first):\n",exit_code);
            for (unsigned i=ring_n>RING ? ring_n-RING : 0;i<ring_n;++i) print_seen(&ring[i%RING]);
            ContinueDebugEvent(e.dwProcessId,e.dwThreadId,DBG_CONTINUE);
            return (int)exit_code;
        default: break;
        }
        ContinueDebugEvent(e.dwProcessId,e.dwThreadId,status);
    }
    return 2;
}
