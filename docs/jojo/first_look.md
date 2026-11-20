# JoJo's Bizarre Adventure: Eyes of Heaven: first static look

Target: CUSA04909 EU 1.00 (`EP0700-CUSA04909_00-JOJOEOH000000000`), the user's own dump (read only). Checked 2026-11-20 without running anything. The game and bb-probe were not started.
Tools: `scripts/prepare.py` + `link_modules.py` (run with `--out` into a scratch folder), shadPS4 `aerolib.inl` names (from shadPS4's sources, `src/core/aerolib/`), llvm-objdump for the ISA scan.
The scratch output folder holds analysis.json, link.json and imports.json (every import and how it resolves).

## 1. Executable format

**eboot.bin is a plaintext (fake-signed) SELF, so the port can use it.** It has SELF magic `4F 15 3D 1D` and 10 SELF segments. All data segments have flags `0x..2804`: the data is present, not encrypted (0x2) and not compressed (0x8). prepare.py rebuilds the ELF without changes. The two PRXs in sce_module are plaintext SELFs too.

| | eboot.bin | libc.prx | libSceFios2.prx |
|---|---|---|---|
| File size | 40,320,498 | 930,514 | 399,241 |
| ELF type | 0xFE10 ET_SCE_DYNEXEC (PIE, base 0) | 0xFE18 ET_SCE_DYNAMIC | 0xFE18 ET_SCE_DYNAMIC |
| Program headers / SELF segments | 11 / 10 | 10 / 10 | 9 / 8 |
| SDK (param) | procparam `ORBI`, **0x02508051** | moduleparam, 0x02508061 | moduleparam, 0x02508061 |
| Internal module name | `asb2_ORBIS_Release_EU` | libc | libSceFios2 |

eboot program headers:

| # | Type | Flags | vaddr | filesz | memsz |
|---|---|---|---|---|---|
| 0 | LOAD (text) | R X | 0x0 | 0x1E1BAC8 (31.6 MB) | same |
| 1 | SCE_RELRO 0x61000010 | R | 0x1E1C000 | 0x204EC8 | 0x208000 |
| 2 | LOAD (data+bss) | RW | 0x2024000 | 0x591C0 | 0x29AD7A0 (43.6 MB, mostly bss) |
| 3 | SCE_PROCPARAM | R | 0x2024000 | 0x40 | 0x40 |
| 4 | DYNAMIC | RW | - | 0xF30 | |
| 5 | INTERP | R | - | 0x15 | |
| 6 | TLS | R | 0x2024040 | 0xD0 | 0x2BA0 (11 KB), align 16 |
| 7 | GNU_EH_FRAME | R | 0x1C3F49C | 0x1DC62C | |
| 8 | SCE_DYNLIBDATA 0x61000000 | R | - | 0x5E4CA0 | |
| 9 | SCE_COMMENT 0x6FFFFF00 | - | - | 0x64 | |
| 10 | SCE_VERSION 0x6FFFFF01 | - | - | 0x193E | not in the SELF ("unavailable metadata"); harmless |

- **Entry and size:** entry 0x920C30, image 77,404,064 bytes (0x49D17A0), far below the 512 MiB limit.
- **Procparam (0x40 bytes):** size 0x40, magic `ORBI`, version 1, SDK 0x02508051. The rest is zero: **no sceLibcParam, sceKernelMemParam or FS param pointers**, so libc's default heap settings apply.
- **Dynamic table:** DT_NEEDED x53, INIT/FINI, and the usual SCE tags (0x61000007..0x6100003F: hash, JMPREL, RELA, strtab, symtab, module and library IDs). No unusual tags.
- **Relocations (eboot):** 254,513 R_X86_64_RELATIVE (8), 651 R_X86_64_64 (1), 706 JUMP_SLOT (7), 15 GLOB_DAT (6). **prepare.py and probe.c handle all four kinds.**
  - The eboot has no TPOFF or DTPMOD relocations.
  - The PRXs have DTPMOD64 (16) relocations to their own TLS (libc 13, Fios2 3); link_modules handles them.
- **TLS:** static, initial-exec. link_modules rewrote 697 `mov rax, fs:[0]` to GS across the eboot and both PRXs. The main TLS (11 KB) is well below the 1 MiB limit.
- **libc:** the `_init_env` is RET check passes; `ios_base::Init` is present.

## 2. Imports and runtime coverage

The eboot imports **727 symbols from 51 libraries** (14 of them data). All 727 NIDs have names in aerolib. After linking, the shared import table has 810 entries: the eboot's 727 plus the imports of libc.prx (80) and Fios2 (81), minus duplicates.

How the runtime resolves an import: `src/runtime.c: runtime_resolve`, then the chain of `runtime_*_resolve`, then `bbgpu_resolve`.
- **Exact scoped strings.** Some C modules match strings like `"NID#p#J"`: mutex, thread, sema, rwlock, memory, content, time.
- **By symbol name.** Other modules use `RUNTIME_LOOKUP` tables keyed by symbol name. The name comes from `src/import_names.inc` via the scoped NID, so **an import that is implemented by name still fails if its scoped NID is not in import_names.inc**.
- **GPU layer.** `bbgpu_resolve` matches on the NID only and ignores the library suffix.
- **Native PRX exports.** link_modules binds what the C runtime does not take to the native libc.prx and Fios2.prx exports. libc.prx also serves libSceLibcInternal imports.
- **Anything left** becomes a trap stub (`traps`/`data_traps` in probe.c), so it fails on the first call, not at load time.

link_modules spells scoped names with the Bloodborne/Uncharted codes (`RUNTIME_SPELLING`). JoJo's module names match the expected ones (for example AppContent -> libSceAppContentUtil), so a known NID gets the same scoped string as in Uncharted.

eboot imports by provider (static estimate; the GPU set follows tools/missing.py's `gpu_nids`):

| Provider | Count |
|---|---|
| C runtime, exact scoped NID | 64 |
| C runtime, by name (entry already in import_names.inc) | 215 |
| GPU/NP layer (LIB_FUNCTION NIDs in missing.py's file set) | 128 |
| Native libc.prx (link_modules bindings) | 191 |
| **Not provided** | **129** |
| - no implementation anywhere | 119 |
| - shadPS4 source exists but is not registered (in a file missing.py excludes: np_trophy, commerce, profile/facebook dialog) | 8 |
| - implemented by name, but the scoped NID is missing from import_names.inc (`getpid#libScePosix`, `sceRtcGetCurrentTick`) | 2 |

The PRXs:
- **libc.prx:** 80 imports, 10 not provided (libkernel unwind, signal and mmap helpers; see the appendix).
- **libSceFios2.prx:** 81 imports, all provided.

Missing eboot imports by library (full list in the appendix):

| Library | Missing / imported | Note |
|---|---|---|
| libSceNpUtility | 13 / 17 | word filter, bandwidth test (online) |
| libSceVoiceQoS | 13 / 13 | voice chat (online) |
| **libkernel** | **11 / 79** | **event flags x6**, sceKernelSleep, Getdents, Fchmod, Available{Direct,Flexible}MemorySize |
| libSceIme | 9 / 9 | on-screen keyboard (non-dialog IME) |
| libSceNpManager | 6 / 23 | NpInGameMessage |
| GameCustomDataDialog, InvitationDialog, NpFriendListDialog, NpSnsFacebookDialog | 5 each | online dialogs |
| libSceJpegDec / JpegEnc / PngDec / PngEnc | 5 / 4 / 5 / 4 | image codecs (every import) |
| libSceRtc | 5 / 11 | Win32FileTime, ParseDateTime/RFC3339 (GetCurrentTick also needs a names entry) |
| libSceNpTrophy | 4 / 12 | icons and group info (not registered) |
| libSceScreenShot | 4 / 4 | |
| AppContent 3, GameLiveStreaming 3, NpSns 3, Remoteplay 3, SharePlay 3, NpCommerce 2, PlayGo 2 | | mostly enable/terminate calls; easy stubs |
| AudioOut 1 (SetMixLevelPadSpk), ErrorDialog 1, MsgDialog 1 (GetResult), NpProfileDialog 1, SystemService 1 (ParamGetString), VideoRecording 1, Posix 1 (getpid) | | |

Libraries in DT_NEEDED that have no imports: libSceAudiodec, libSceContentExport, libSceNpSignaling, libSceNpScoreRanking (module of NpScore), libSceGnmDriver_padebug (module of GnmDriver).

Bound in full:
- **System:** GnmDriver 57/57, VideoOut 11/11, Ajm 10/10, Pad 6/6, Mouse 4/4, SaveData 7/7, SaveDataDialog 5/5, UserService 6/6, Sysmodule 3/3.
- **Network/NP:** NpMatching2 32/32, NpTus 23/23, NpScore 19/19, NpWebApi 22/22, and all of Net, NetCtl, Http and Ssl.

"Bound" only means something is linked. For the NP libraries that is an offline stub or shadPS4 behaviour.

### Do the scripts run cleanly?
- **`prepare.py GAME --out <scratch>`: runs cleanly.** It reports 727 imports, 255,885 relocations, 53 required modules, `_init_env` RET verified, and 1 unavailable metadata header (SCE_VERSION). It writes only into `--out`.
- **`link_modules.py GAME --out <scratch>`: runs cleanly.**
  - libc.prx at 0x49E0000 (2,030 exports), libSceFios2.prx at 0x4AC0000 (168 exports).
  - 229 native bindings, 581 imports left to the host runtime, 697 fs->gs patches.
  - On Git Bash, pass `--out C:/...`: an MSYS-style `/c/...` path is not translated for Python.

Uncharted-specific details (none of them blocks anything):
- **prepare.py:**
  - `collection_folder`/`COLLECTION_TITLE_IDS` is not used by `prepare()`.
  - The resource census reads `dvdroot_ps4/` (the Uncharted layout), so it reports 0 for JoJo, which uses `data/`.
  - `import_name_hints` knows only a small candidate list. Neither matters for boot.
- **tools/missing.py:** `EXECUTABLES` (eboot plus the big2/big3 ELFs) and its default game path were Uncharted's. It needs `('eboot.bin',)` and a game folder argument (since changed).
- **tools/import_names.py** must be run for this game: it adds JoJo-only scoped names to `src/import_names.inc`. Without them the RUNTIME_LOOKUP implementations cannot be reached. Today that affects 2 imports; it will affect more as by-name stubs are added.
- **isa_rewrite.py** needs `iced_x86`, which this Python does not have. That only matters on CPUs without MOVBE/BMI1.

## 3. sce_module PRXs

- **libc.prx** (SCE libc, SDK 2.508):
  - Plaintext SELF, ET_SCE_DYNAMIC, 2,030 exports, its own TLS (memsz 1,168, 13 DTPMOD relocations).
  - Imports 69 libkernel functions (10 missing, listed in the appendix) and **11 libSceFios2 functions** (sceFiosFH*Sync, Seek, Rename/Delete, FHToFileno and others). libc's stdio runs on Fios2.
- **libSceFios2.prx:**
  - Plaintext SELF, ET_SCE_DYNAMIC, 168 exports, TLS 64 bytes.
  - Imports 61 libkernel functions (all provided) and 16 from libSceLibcInternal. libc.prx serves 14 of the 16; the runtime serves `Need_sceLibcInternal` (data) and `time`.
  - Also imports 2 from libSceDiscMap (`sceDiscMapIsRequestOnHDD` and `sceDiscMap_8A828CAEE7EDD5E9`, both by name in the runtime) and Sysmodule Load/Unload.
- **Fios2 is linked natively, not HLE.** There is no Fios code in `src/` or `gpu/`. link_modules links it (DEFAULT_MODULES = libc.prx, libSceFios2.prx). Its kernel file I/O lands in runtime_file.c (`/app0` and `/hostapp` map to the game folder).
- **The eboot imports nothing from libSceFios2 directly.** The game does its own I/O through CRI File System (CPK) on top of libc/kernel calls; only libc's FILE layer uses Fios2. The Uncharted port uses the same setup, so this path is known.

Possible issues:
- **C++ exceptions:** libc's `sceKernelGetModuleInfoForUnwind`, `__elf_phdr_match_addr` and `_Unwind` helpers are missing. The eboot imports `_Unwind_Resume` and `__cxa_begin_catch`, so it does use exceptions.
- **mmap/msync:** libc's `mmap` and `msync` are missing; they are probably used only by malloc fallbacks.
- **Not checked:** whether these libc and Fios2 binaries are byte-identical to Uncharted's. Their SHA-256 hashes are in link.json (`fb4fd36f...` libc, `75414d62...` Fios2).

## 4. Engine and data

**Engine: CyberConnect2's in-house "NUCC" engine**, the Naruto Ultimate Ninja Storm / All-Star Battle line. Evidence:
- Build paths `D:\JenkinsJobs\asb2\ASB2_Create_ROM_PKG_PS4_EU\{asb_prog\prog\source, system\nucc\source, system\ccFramework\source}`. ASB2 = All-Star Battle 2, the internal name.
- The string `CyberConnect2TitleName`.
- About 950 `.xfbin` references (CC2's big-endian NUCC container, magic `NUCC`) and about 1,600 `nucc` strings.

Middleware:
- **CRI ADX2** audio (CriAtom, ACB/ACF), via `nuccCriAdx2Manager.cpp`.
- **CRI Sofdec2/CriMana** video (`nuccCriSofdec2Manager.cpp`, `CriManaSofdecDecoderConfig_PS4`). It decodes in software: there are no sceAvPlayer or sceVideodec imports.
- **CRI CPK archives** (CRI File System).
- **Lua 5.1.4** (`disc:data/no_release/convert/{pt,adv}/*.lua`).
- Bandai Namco **NUS3** sound config (`data/sound/config.nus3conf`).
- **Not found:** Havok, Scaleform, Bink, Wwise, FMOD, PhyreEngine, PhysX. The "Bullet" hits are game effect names, not Bullet Physics.
- Ajm (10 imports) is probably used by ADX2 for ATRAC9. Movie audio goes through sceAudioOut.

Paths:
- The engine's path prefixes `ROOT:`, `sim:` and `disc:` map to `/app0/data/...`.
- The game probes `sim:data/patch/{1..5}/data.cpk`. Those files come with updates and are absent on 1.00, so the game must tolerate missing files.
- It also uses `/app0/session_image.jpg`, `/app0/data/save/PS4/%s/icon0.png` and `/app0/data/os/PS4/{JP,CH,EU,NA}/screenshotoverlayimage.png`.

`data/` layout (5.0 GB):

| Path | Contents |
|---|---|
| `data/sim/` | 7 `.cpk` (CRI CPK, magic `CPK `): data0 1.55 GB, data1 0.40, dataRegion0 1.33, dataRegion1 0.63, sound0 0.27, sound1 0.23, stream0 0.91 GB |
| `data/system/` | 6 `.xfbin` (textures, font `xftool.fnt.xfbin`); 2 `.nsh` shader packs (`nuccMaterial_ps4.nsh` 0.8 MB, `nuccPostEffect_ps4.nsh`) |
| `data/out/` | 78 files, 26 each of `.sb` (PS4 shader binaries), `.fxo` (DXBC containers) and `.fxx`: compute skinning, morphing and spritebatch, plus line and sprite shaders |
| `data/sound/` | `config.nus3conf`; empty dirs LipSync, PS4/US, sndev |
| `data/os/PS4/EU`, `data/save/PS4/EU` | one PNG each (screenshot overlay, save icon) |
| `data/` root | `error64x64.dds`, `sprite.eft`, `sprite.fx`; `disc/` is empty |

## 5. What the loader may not support yet

- **Segments, size, relocations and TLS are all fine:**
  - 3 loadable eboot segments, 7 after linking (limit 64).
  - The linked image is about 80 MB (limit 512 MiB).
  - 256k relocations (probe limit 1M), of kinds 1/6/7/8, plus 16 in the PRXs.
  - Static IE TLS, handled by the fs->gs patch.
- **No dynamic module loading:** there are no sceKernelLoadStartModule imports or strings. The game imports only `sceSysmoduleLoadModule/IsLoaded/Unload`, and runtime_content.c accepts any module ID.
- **ISA:** counted with llvm-objdump over the 31.6 MB text segment; counts are approximate because data inside text decodes as junk.
  - **Used:** MOVBE about 650 sites (big-endian xfbin/CPK reads), BMI1 BEXTR about 1,280 and ANDN about 120, LZCNT about 16, POPCNT, and AVX-128/256 (vinsertf128, vextractf128, vpermilps, vbroadcastss; about 4,000 ymm uses).
  - **Not used:** AVX2, BMI2, FMA/FMA4, XOP, SSE4a, F16C (their 1-2 apparent hits are junk decodes).
  - Fine on Haswell+/Zen. Older CPUs need isa_rewrite, which covers MOVBE, BMI1 and LZCNT.
  - The text has 21 rdtsc and 11 cpuid sites.
- **GPU:**
  - The Gnm imports include `sceGnmSet{Ls,Hs,Es,Gs}Shader`, `UpdateGsShader`, `UpdateHsShader`, `SetGsRingSizes` and `GetTheTessellationFactorRingBufferBaseAddress`. **Geometry and tessellation stages are probably used**, unlike Uncharted's mostly VS/PS/CS workload.
  - The eboot links the **padebug** Gnm module (`sceGnmValidate*`, `sceRazor*`, `DriverCapture*`); these calls must report "off".
  - It maps compute queues (`MapComputeQueue[WithPriority]`).
  - The port's shader lists and prep index cover Uncharted only.
- **Kernel:** event flags, `sceKernelGetdents` (directory listing), `Available*MemorySize` and `sceKernelSleep` are missing. Equeue comes from the GPU layer. No fibers or AIO imports.
- **Audio:** AudioOut 8 imports (SetMixLevelPadSpk missing); Ajm 10, all present. No libSceNgs2.
- **Movies:** CRI Sofdec2 in software; no AvPlayer.
- **Net/NP:** a large surface. NpManager, Matching2, Tus, Score, WebApi, Commerce and Auth are mostly stubbed offline. NpUtility, VoiceQoS, Sns/Facebook, InGameMessage and the Invitation/FriendList dialogs are not. Signaling is a module dependency only.
- **Save data:** SaveData 7/7 and SaveDataDialog 5/5 are present. The save icon is a PNG, and PngEnc/Dec are missing.
- **Trophies:** 8 of 12 are present; the icon and group info calls are missing.
- **Dialogs:** CommonDialog, MsgDialog and ErrorDialog are present, except MsgDialogGetResult and ErrorDialogGetStatus. The IME (non-dialog, 9 imports) and GameCustomData dialogs are missing.
- **Images:** every libSceJpegDec/Enc and libScePngDec/Enc import is missing. Likely uses: share/session image, screenshot overlay, save icon.
- **Port side (at the time):** `probe.c` still carries Uncharted hooks: `install_game_callbacks`, ndgi hooks, job-sleep byte patterns, rdtsc site tables and the `/app0/eboot.bin` argv. They must be gated off for this title so they cannot pattern-match JoJo code.

## 6. Top risks for a first boot (ranked)

1. ~~**Uncharted-specific patches in probe.c and the runtime** would run on a foreign image.~~ Done 2026-11-20: the game profile (src/runtime.c, from param.sfo TITLE_ID) keeps every Uncharted hook and byte patch, the GPU-side save/prompt/hint tools and the fast-boot vblank boost off for CUSA04909 (log line `Game profile: generic (title id CUSA04909)`, then `Game patches: none`). See strip_inventory.md.
2. **Missing libkernel calls: event flags (6), sceKernelSleep, Getdents and Available*MemorySize.** Engine and CRI thread sync and the CPK/directory scans probably hit these in the first seconds. They are cheap to add, with shadPS4 as the reference.
3. **GPU stages beyond VS/PS/CS:** LS/HS/ES/GS, the tessellation ring, GS ring sizes, and the padebug validation/Razor calls. This is the most likely source of the first rendering failures in the shadPS4-derived layer.
4. **C++ exceptions:** libc's unwinder imports are missing (`sceKernelGetModuleInfoForUnwind`, `__elf_phdr_match_addr`, `_is_signal_return`). Any `throw`, even one that is caught, ends in a trap.
5. **Memory budgeting at init:** `sceKernelAvailableDirectMemorySize` and `FlexibleMemorySize` are missing. Direct-memory pool sizing may also differ from what the runtime gives Uncharted; this was not checked statically.
6. **NP/online init on the boot path:** NpInGameMessageInitialize, VoiceQoSInit, NpWordFilterCreateTitleCtx, and the SharePlay/Remoteplay/GameLiveStreaming/ScreenShot init calls. Games often call these unconditionally at startup, so they need stubs that return OK (or "not signed in").
7. **Image codecs:** PngDec and JpegDec are missing and may be used early for save icons or the session image (title screen or save load).
8. **System services:** `sceSystemServiceParamGetString` (system language/name strings) and the `sceRtc*` parsing and FileTime calls are missing. They could be used at boot or for save timestamps.
9. **File layer:** CRI CPK reads from archives up to 1.5 GB, at large offsets; probes for patch cpks that do not exist; translation of `ROOT:`, `sim:` and `disc:`. This should work through libc/kernel file calls but is untested.
10. **IME and custom dialogs:** missing, but probably only hit on demand (name entry, online menus).

### Cross-check with the built loader (2026-11-20)

`python -I tools/missing.py <dump> <scratch>` with the stripped build's `out/bb-probe.exe` (`--cpu-only --list-missing`: reads the boot file and returns before the image is mapped; no guest code runs) reports **139 missing** for the linked image: the 129 eboot imports plus libc.prx's 10, matching the static count. The loader prints `?` for most names because `src/import_names.inc` has no entries for JoJo's NIDs yet (run tools/import_names.py for this game).

## Appendix: imports not provided (static, 2026-11-20)

`*` = data import. Notes in parentheses: shadPS4 source exists but is not registered, or implemented but needs an import_names.inc entry. Everything else has no implementation.

### eboot.bin (129)
- **libSceNpUtility** (13): `sceNpBandwidthTestGetStatus`, `sceNpBandwidthTestInitStart`, `sceNpBandwidthTestShutdown`, `sceNpLookupCreateRequest`, `sceNpWordFilterAbortRequest`, `sceNpWordFilterCensorComment`, `sceNpWordFilterCreateAsyncRequest`, `sceNpWordFilterCreateRequest`, `sceNpWordFilterCreateTitleCtx`, `sceNpWordFilterDeleteRequest`, `sceNpWordFilterDeleteTitleCtx`, `sceNpWordFilterPollAsync`, `sceNpWordFilterSanitizeComment`
- **libSceVoiceQoS** (13): `sceVoiceQoSConnect`, `sceVoiceQoSCreateLocalEndpoint`, `sceVoiceQoSCreateRemoteEndpoint`, `sceVoiceQoSDeleteLocalEndpoint`, `sceVoiceQoSDeleteRemoteEndpoint`, `sceVoiceQoSDisconnect`, `sceVoiceQoSEnd`, `sceVoiceQoSGetLocalEndpointAttribute`, `sceVoiceQoSGetStatus`, `sceVoiceQoSInit`, `sceVoiceQoSReadPacket`, `sceVoiceQoSSetLocalEndpointAttribute`, `sceVoiceQoSWritePacket`
- **libkernel** (11): `sceKernelAvailableDirectMemorySize`, `sceKernelAvailableFlexibleMemorySize`, `sceKernelClearEventFlag`, `sceKernelCreateEventFlag`, `sceKernelDeleteEventFlag`, `sceKernelFchmod`, `sceKernelGetdents`, `sceKernelPollEventFlag`, `sceKernelSetEventFlag`, `sceKernelSleep`, `sceKernelWaitEventFlag`
- **libSceIme** (9): `sceImeClose`, `sceImeGetPanelSize`, `sceImeKeyboardClose`, `sceImeKeyboardOpen`, `sceImeOpen`, `sceImeParamInit`, `sceImeSetCaret`, `sceImeSetText`, `sceImeUpdate`
- **libSceNpManager** (6): `sceNpInGameMessageCreateHandle`, `sceNpInGameMessageDeleteHandle`, `sceNpInGameMessageInitialize`, `sceNpInGameMessagePrepare`, `sceNpInGameMessageSendData`, `sceNpInGameMessageTerminate`
- **libSceGameCustomDataDialog** (5): `sceGameCustomDataDialogGetResult`, `sceGameCustomDataDialogInitialize`, `sceGameCustomDataDialogOpen`, `sceGameCustomDataDialogTerminate`, `sceGameCustomDataDialogUpdateStatus`
- **libSceInvitationDialog** (5): `sceInvitationDialogClose`, `sceInvitationDialogGetResult`, `sceInvitationDialogInitialize`, `sceInvitationDialogOpen`, `sceInvitationDialogUpdateStatus`
- **libSceJpegDec** (5): `sceJpegDecCreate`, `sceJpegDecDecode`, `sceJpegDecDelete`, `sceJpegDecParseHeader`, `sceJpegDecQueryMemorySize`
- **libSceNpFriendListDialog** (5): `sceNpFriendListDialogClose`, `sceNpFriendListDialogInitialize`, `sceNpFriendListDialogOpen`, `sceNpFriendListDialogTerminate`, `sceNpFriendListDialogUpdateStatus`
- **libSceNpSnsFacebookDialog** (5): `sceNpSnsFacebookDialogGetResult`, `sceNpSnsFacebookDialogInitialize`, `sceNpSnsFacebookDialogOpen`, `sceNpSnsFacebookDialogTerminate`, `sceNpSnsFacebookDialogUpdateStatus` (shadPS4 source, not registered)
- **libScePngDec** (5): `scePngDecCreate`, `scePngDecDecode`, `scePngDecDelete`, `scePngDecParseHeader`, `scePngDecQueryMemorySize`
- **libSceRtc** (5): `sceRtcGetCurrentTick` (implemented; needs import_names.inc entry), `sceRtcGetWin32FileTime`, `sceRtcParseDateTime`, `sceRtcParseRFC3339`, `sceRtcSetWin32FileTime`
- **libSceJpegEnc** (4): `sceJpegEncCreate`, `sceJpegEncDelete`, `sceJpegEncEncode`, `sceJpegEncQueryMemorySize`
- **libSceNpTrophy** (4): `sceNpTrophyGetGameIcon` (shadPS4 source, not registered), `sceNpTrophyGetGroupIcon` (shadPS4 source, not registered), `sceNpTrophyGetGroupInfo` (shadPS4 source, not registered), `sceNpTrophyGetTrophyIcon` (shadPS4 source, not registered)
- **libScePngEnc** (4): `scePngEncCreate`, `scePngEncDelete`, `scePngEncEncode`, `scePngEncQueryMemorySize`
- **libSceScreenShot** (4): `sceScreenShotDisable`, `sceScreenShotEnable`, `sceScreenShotSetOverlayImage`, `sceScreenShotSetParam`
- **libSceAppContent** (3): `sceAppContentAddcontUnmount`, `sceAppContentGetAddcontInfo`, `sceAppContentGetEntitlementKey`
- **libSceGameLiveStreaming** (3): `sceGameLiveStreamingEnableLiveStreaming`, `sceGameLiveStreamingInitialize`, `sceGameLiveStreamingTerminate`
- **libSceNpSns** (3): `sceNpSnsFacebookCreateRequest`, `sceNpSnsFacebookDeleteRequest`, `sceNpSnsFacebookGetAccessToken`
- **libSceRemoteplay** (3): `sceRemoteplayApprove`, `sceRemoteplayProhibit`, `sceRemoteplayTerminate`
- **libSceSharePlay** (3): `sceSharePlayInitialize`, `sceSharePlaySetProhibition`, `sceSharePlayTerminate`
- **libSceNpCommerce** (2): `sceNpCommerceDialogClose` (shadPS4 source, not registered), `sceNpCommerceDialogGetResult` (shadPS4 source, not registered)
- **libScePlayGo** (2): `scePlayGoClose`, `scePlayGoTerminate`
- **libSceAudioOut** (1): `sceAudioOutSetMixLevelPadSpk`
- **libSceErrorDialog** (1): `sceErrorDialogGetStatus`
- **libSceMsgDialog** (1): `sceMsgDialogGetResult`
- **libSceNpProfileDialog** (1): `sceNpProfileDialogClose` (shadPS4 source, not registered)
- **libScePosix** (1): `getpid` (implemented; needs import_names.inc entry)
- **libSceSystemService** (1): `sceSystemServiceParamGetString`
- **libSceVideoRecording** (1): `sceVideoRecordingSetInfo`
### libc.prx (10)
- **libkernel** (10): `__Ux86_64_setcontext`, `__elf_phdr_match_addr`, `__progname*`, `__pthread_cxa_finalize`, `_is_signal_return`, `mmap`, `msync`, `sceKernelGetModuleInfoForUnwind`, `sceKernelGetModuleInfoFromAddr`, `sigreturn`
