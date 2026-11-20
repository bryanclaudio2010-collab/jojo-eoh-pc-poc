# Building the Windows package

The port builds on 64-bit Windows 10 (1903+) / 11 with MSYS2's CLANG64 toolchain. Players get the zip; they need
nothing else installed (see `README-Port.txt`, which ships in the package as `README.txt`).

## Toolchain

Install [MSYS2](https://www.msys2.org) (`winget install MSYS2.MSYS2`), open the **MSYS2 CLANG64** shell and install
the toolchain and libraries:

```bash
pacman -S --needed git patch \
  mingw-w64-clang-x86_64-{toolchain,cmake,ninja,pkgconf,python} \
  mingw-w64-clang-x86_64-{vulkan-headers,vulkan-loader,vulkan-memory-allocator,glslang} \
  mingw-w64-clang-x86_64-{sdl3,fmt,boost,robin-map,xxhash,ffmpeg,zydis} \
  mingw-w64-clang-x86_64-{spirv-tools,spirv-headers,spirv-cross} \
  mingw-w64-clang-x86_64-{protobuf,openssl,zlib,miniupnpc,nlohmann-json}
```

magic_enum, miniz, xbyak, imgui, FSR-Vulkan and LibAtrac9 are git submodules. Packaging also needs a python.org
Windows Python 3.10+ (`WINPYTHON=path/to/python.exe` picks one); it makes a private venv in `out/pyenv` with
PyInstaller and Pillow.

## Build and package

```bash
git -c core.autocrlf=false submodule update --init --recursive
BB_PGO=off bash ./build.sh                 # out/bb-probe.exe, out/bb-gpu-capabilities.exe, out/bb-play.exe
bash packaging/windows/package.sh          # dist/ps4port-windows/ and dist/ps4port-windows.zip
```

The FSR-Vulkan submodule must be checked out with LF line endings: build.sh applies `gpu/patches/fsr-vulkan/*.patch`
to it, and those patches do not apply to a CRLF checkout (a clone with `core.autocrlf=true`). To fix an existing
checkout: `git -C gpu/third_party/fsr-vulkan config core.autocrlf false`, then
`git -C gpu/third_party/fsr-vulkan rm --cached -r -q .` and `git -C gpu/third_party/fsr-vulkan reset --hard -q`.

There is no PGO profile for this game, so always build with `BB_PGO=off` (plain -O2, no LTO).

The package holds `PS4Port.exe` (the launcher, frozen with PyInstaller; it also runs `run.py` with `--run`, the
preparation scripts with `--script` and the game without a window with `--play`), `Play PS4Port.exe`
(`packaging/windows/play.c`: runs `PS4Port.exe --play` and waits for it), `bin/bb-probe.exe` with the CLANG64 DLLs
it loads, the preparation scripts and `run.py`.

Optional, shipped by package.sh when present (the launcher of this port does not offer upscalers, so they are not
needed to play):

- DLSS: `DLSS_SDK_ROOT=<checkout of github.com/NVIDIA/DLSS> bash packaging/windows/build_dlss.sh` builds
  `bbport_dlss.dll` (`gpu/dlss_bridge`, the only code that uses the NVIDIA SDK, compiled with MSVC) and copies it
  with `nvngx_dlss.dll` next to `out/bb-probe.exe`.
- XeSS: `bash packaging/windows/fetch_xess.sh` downloads Intel's `libxess.dll` and its licence into `out/`.

## What is different from Linux

The code base came from a port that also ran on Linux; this port is only built and tested on Windows.

| Linux | Windows |
|---|---|
| `mov rax, fs:[0]` rewritten to `gs:[0]`, GS base set with `arch_prctl` | GS is the TEB and cannot move. The loader rewrites the displacement to `gs:[0x1480 + 8*slot]` (the TEB's `TlsSlots[slot]`, same 9-byte instruction) and each guest thread keeps its TCB in that TLS slot. The slot is claimed first thing in `main` (Vulkan drivers take many). |
| One memfd for direct + flexible memory, `mmap(MAP_FIXED)` views | A pagefile-backed section; the PS4 range 64 GiB-1 TiB is reserved as one placeholder and views replace placeholders (`VirtualAlloc2`/`MapViewOfFile3`, as in shadPS4). Partial unmaps split views and restore page protections (GPU tracking). |
| `-no-pie`, heap below 1 TiB | `--disable-high-entropy-va`: heaps and thread stacks stay low and out of the PS4 range. |
| SIGSEGV handler, `sigsetjmp` recovery | Vectored exception handler; `bb_setjmp`/`bb_longjmp` (`src/compat_win.c`) restore all Win64 callee-saved registers without SEH unwinding (guest frames have no unwind data). |
| Guest thread stacks from `runtime_low_map` | Windows allocates them, fully committed (`pthread_attr_setstacksize`): guest code has no stack probes and would skip the guard page. The main thread stack is 16 MiB committed. |
| glibc `nanosleep`, monotonic condition variables | High-resolution waitable timers (`compat_sleep_ns`); semaphore deadlines use `CLOCK_REALTIME` (winpthreads rejects monotonic condition variables). |
| `libbbgpu.so` | `libbbgpu.a`, linked into `bb-probe.exe` by CMake (`gpu/CMakeLists.txt`), with a manifest for UTF-8 paths and long paths. |
