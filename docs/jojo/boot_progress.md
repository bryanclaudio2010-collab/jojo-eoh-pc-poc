# Boot progress (2026-11-20)

How Eyes of Heaven (CUSA04909 EU 1.00) got from the first start to playable, in the order of the work.

1. **Imports.** 231 import names added to `src/import_names.inc` (`tools/import_names.py`), plus event flags,
   `sceKernelAvailable{Direct,Flexible}MemorySize`, `sceKernelSleep`, `sceKernelGetdents`, `sceKernelFchmod`,
   libc's `mmap`/`msync`, the Rtc FileTime and parse calls, and offline stubs for the dialogs, NP, VoiceQoS, Ime,
   ScreenShot and similar libraries (about 120 functions). The next stop was a silent crash: a stack overflow from
   endless recursion at guest offset 0x9e3180.
2. **Return values.** `sceKernelAvailableDirectMemorySize` returns ENOMEM (not EAGAIN) when nothing is free, and
   `sceRtcGetWin32FileTime` takes a DateTime. The game then boots past the CRI file system and Xfbin threads to
   sysmodule 0x2c and seemed to hang there.
3. **No import stops left on the boot path.** The "hang" after sysmodule 0x2c was only slow loading. Event flags
   were traced (`BB_EVF_TRACE=1`) and behave correctly (the main/render/vsync handshake on `mainThCond`). A 130 s run
   reached the title screen, mounted the save `JOJOEOH.S`, created `NavigationPathFind` (in a fight) and took pad
   and keyboard input.
4. **C++ exceptions.** `src/runtime_unwind.c` gives libc.prx the unwinder imports it lacked
   (`sceKernelGetModuleInfoForUnwind`, `sceKernelGetModuleInfoFromAddr`, `__Ux86_64_setcontext`, `sigreturn`,
   `__elf_phdr_match_addr`, `__pthread_cxa_finalize`, `_is_signal_return`, `__progname`).
5. **Frame rate.** Investigated in [framerate.md](framerate.md): the game is frame-locked at 30 fps.
6. **Launcher.** Cut down to the options that work for this game (no frame rate, anti-aliasing, upscalers, frame
   generation, render resolution or HDR).

After that, story fights, menus, saves, pad and keyboard and trophies work in play tests. See
[crash.md](crash.md) for the one known crash.
