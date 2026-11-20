# Strip inventory: Uncharted-specific vs generic (jojo_eoh_pc, 2026-11-20)

Base: copy of the Uncharted Collection port v0.3.6.64 (d2be3657). Work commits on `main`: eefc152e .. 367b3a76.

## The gate: game profile

`src/runtime.c` `runtime_game_profile_configure(TITLE_ID)` runs in `probe.c main()` right after param.sfo is read,
before the image is mapped, patched or the GPU starts. CUSA02343 / CUSA02320 / CUSA02344 / CUSA02826 -> profile
`uncharted`; anything else (CUSA04909 included) -> `generic`. `BB_GAME_PROFILE=generic|uncharted` overrides.
Log: `Game profile: generic (title id CUSA04909)` and `Game patches: none (game profile generic)`.
C: `runtime_game_uncharted()`; C++ (GPU): `extern "C" int runtime_game_uncharted(void)` (declared in
`gpu/shim/bbport_keyicons.h`, `bbport_saves.cpp`, `videoout/driver.cpp`; stubbed 0 in `tests/test_gpu_runtime_stubs.cpp`).

With the generic profile nothing Uncharted-specific patches guest memory. Checked writers of guest memory:
`probe.c` patch block (gated), `install_game_callbacks` (gated: covers runtime_pad / mouselook / menumouse /
exit_menu / checkpoint / onehit / u2sniper / buddyzone / camadditive / npcdiag callbacks), `bbport_hints.cpp`
WriteProcessMemory (gated), `runtime_pad.c` dev text/dev menu (only with BB_DEV_TEXT_SWITCH / BB_DEV_MENU=1, name
checked, run.py no longer sets them), `keep_bytes_thread` (only BB_KEEP_BYTES, no longer set), `--patches` (no longer
passed). HLE copy shaders (`vk_shader_hle.cpp`) write guest buffers only for 3 Uncharted shader hashes.

## Uncharted-specific pieces

Legend: **G** = disabled by the game profile (code kept, inert for other titles), **H** = inert by itself (matched by
Uncharted shader/texture hash, fixed offset + byte signature, or an env var nothing sets now), **R** = removed,
**C** = changed to generic.

### Loader patches (src/probe.c), formerly always attempted on any image

| Piece | How it was activated | Now |
|---|---|---|
| install_game_callbacks (runtime_pad guest_callbacks: one-hit, jetski, sniper, buddy zone, camera additive, exit menu, checkpoint frames, NPC diag; mouse look sites; menu mouse sites) | fixed offset + signature per release, always | G |
| runtime_mouselook_install_patches | prepared sites, always | G |
| install_ndgi_hooks (render command context Begin/End) | byte pattern scan, always | G |
| install_job_idle_yield, patch_job_sleep, install_job_resume_wake, patch_job_lock_wait(_us) | ND job system byte patterns, always (env to disable) | G |
| patch_eop_tick_wait | string "GetRenderFrameParams(...)->m_gfxEopTick" + lea scan, always | G |
| patch_collection_skip | BB_SKIP_COLLECTION_MENU=1, U1 offsets | G |
| patch_unlock_chapters | BB_UNLOCK_CHAPTERS=1, patterns | G |
| patch_u1_sticky, patch_u1_frame_time | U1 patterns, always | G |
| patch_null_binding_handler | pattern, always | G |
| patch_dev_menu_camera | BB_DEV_MENU=1, U3 EU fixed offsets | G |
| patch_rdtsc (u2/u3[_us]_rdtsc_sites.h tables) | BB_TIME_SCALE / site tables | G |
| runtime_patch_ultrawide, runtime_patch_resolution (runtime_ultrawide.c) | patterns, always | G |
| runtime_patch_projection_jitter + runtime_reserve_projection_jitter | fixed offsets + bytes, always | G |
| patch_movie_start | ultrawide fill or BB_SKIP_INTRO | G |
| patch_u2_convoy_ticks / _sink, patch_package_load_slice | patterns / "ReleaseLoadedVramPages", always | G |
| keep_bytes_thread (BB_KEEP_BYTES, cheats' debug switches) | env from run.py/cheats.py | H (generic mechanism; nothing sets it) |
| apply_patches (--patches BBPATCH2) | run.py from cheats.py | generic mechanism kept; run.py passes none |
| install_guest_hooks (BB_GUEST_HOOKS counters), TCB redirect, red zone, ISA rewrite | | generic, unchanged |

### Runtime modules (src/)

| File | What | Now |
|---|---|---|
| runtime_mouselook.c/.h, runtime_menumouse.c/.h | Bilal mouse look, antik menu mouse (U1/U2/U3 sites) | G (only reachable through the gated install); entangled with runtime_pad.c, kept |
| runtime_exit_menu.c, runtime_checkpoint.c, runtime_onehit.c, runtime_u2sniper.c, runtime_buddyzone.c, runtime_camadditive.c, runtime_npcdiag.c | Quit item, checkpoint jumps, fixes for specific chapters | G (callbacks only); referenced by runtime_pad.c and bbport_saves.cpp, kept |
| runtime_ultrawide.c | Hor+ ultrawide, render resolution, projection jitter tables (U1-3 1.00/1.02) | G; `runtime_uncharted_game` stays 0, its GPU user (vk_temporal_upscaler) then does nothing special |
| u2_rdtsc_sites.h, u2_us_rdtsc_sites.h, u3_rdtsc_sites.h, u3_us_rdtsc_sites.h | rdtsc site tables | G (used by patch_rdtsc), kept |
| runtime_pad.c dev menu tables (dev_menu_builds), dev text switch | BB_DEV_MENU / BB_DEV_TEXT_SWITCH, name-checked | H |
| runtime_savedata.c / runtime_services.c save list + practice copies | via bbport_saves (BbSaves::Game) | G (Game() = 0) |
| runtime_file.c BB_SKIP_INTRO logo stand-in | file name sce-ndi-logos.bsf | H |
| Comments naming U1/U2/U3 in runtime_kernel/memory/thread/ajm/audio | behaviour generic | generic, unchanged |

### GPU layer (gpu/)

| Piece | Activation | Writes guest memory? | Now |
|---|---|---|---|
| BbSaves::Game() (bbport_saves.cpp) + checkpoints table (bbport_checkpoints.inc), overlay Saves/Checkpoints tabs, thumbnails, HDR scene mode 2, U2 DLSS fade reset | BB_EXE name: "eboot.bin" counted as U1 (would have hit JoJo) | host files (saves, backups) | G: Game() returns 0 unless Uncharted |
| KeyIcons (bbport_keyicons.cpp, bbport_xbox_bilal.cpp, cursor data) | on by default; texture hash tables | no (Vulkan uploads); font read from psarc | G: Enabled() false; texture-cache hooks skipped |
| Hint/button-name worker (bbport_hints.cpp) | started by KeyIcons input mode changes | **yes** (WriteProcessMemory scan 0x10_0000_0000-0x14_0000_0000, generic L1/R1 pattern) | G (RequestHintPatch/SetHintsMode return) |
| button_prompts.cpp (older pictures), Prebuild thread | always at start; hash matched | no | G (Prebuild, replacement and UpdateButtonPrompts skipped) |
| Fast boot vblank 480 Hz until title (videoout/driver.cpp) | always, ended by menu mouse title detection | no, but changes guest timing | G |
| Exposure fix, focus fix, bloom clamp, DOF skip, SSAO linear samplers, effect-loop clamp, U3 barrier split, HDR tone fs_3371ae8d + motion-blur HDR reruns, Scaleform/UI composition hashes, movie ps, HLE copy shaders | shader hash | HLE copies write guest buffers (as the shader would) | H |
| Upscaler hooks (velocity / upscale-before / HUD-less / jitter PS), camera and object motion, stencil term | BB_VELOCITY_PS etc. from run.py; trigger defaults are Uncharted hashes | no | H; run.py no longer sets the Uncharted hashes (C) |
| NaN guard (all float RT exports, BB_NAN_GUARD default 1) | always | no | generic, kept (note: changes shader cache name) |
| Overlay texts/title, exit title, controls header | always | no | C (placeholder "PS4 Port", "Game controls") |
| bbnet / bloodborne_re.h | Bloodborne co-op leftovers | no | left (not Uncharted; not called for this game) |

### Scripts, launcher, packaging, data

| Piece | Now |
|---|---|
| shaders/*.txt (u1-u3 variants/keys/compute keys, tiling lists, shader_locations_CUSA02343/02320/02344/02826) | R (folder kept with .gitkeep) |
| pgo/merged.profdata (Uncharted PGO profile) | R; build.sh now defaults to PGO off |
| scripts/cheats.py, tests/test_cheats.py | R |
| tools/make_checkpoint_table.py | R |
| tests/test_saves.cpp, test_ultrawide_u1_guard.c (+ build.sh --test step), test_uncharted_i18n.py | R |
| launcher/covers/u1-u3.jpg | R (painted scene / custom game.jpg instead) |
| docs: release notes (68), change logs, bug reports, investigations, perf notes, history, screenshots, status, roadmap, Russian dev log, keyboard-prompts, original-readme | R (kept: SHADER_PREPARATION, upscaler, motion_vectors, parallel_gpu, HDR, PERF_BUILD, DEPTH_ADAPTIVE_TAA, MODS) |
| run.py: U1/U2/U3 executables, BB_GAME_DIR_U1..3, collection folder test, collection-menu skip, cheats/patch build, Uncharted shader-hash defaults | C: one folder (BB_GAME_DIR), BB_EXE=game -> eboot.bin, no patches |
| scripts/trophies.py: trophy01-03.trp + Uncharted NPWR ids | C: trophy00.trp, id from npbind.dat (tests adapted) |
| tools/missing.py: Uncharted exe list + default path | C: eboot.bin, folder argument |
| Launcher (uncharted_launcher.py): 3 games, per-game folders, collection menu, cheats page, GAME_CODE/SHADER_INDEXES, Uncharted 2/3 texture/shadow switches, update check, name/branding | C: one game, one Game folder, cheats page empty, no update check, NAME "PS4 Port", VERSION 0.0.1-jojo, %APPDATA%/ps4port-launcher, PS4Port.exe/.lnk |
| Packaging (package.sh, play.c, README-Uncharted.txt, CI artifact names) | C: PS4Port.exe, Play PS4Port.exe, ps4port-windows, README-Port.txt |
| README.md | C: describes the generic base |
| prepare.py `collection_folder` / COLLECTION_TITLE_IDS; resource census of dvdroot_ps4/ | left (unused for JoJo, harmless) |

### Left as is (not Uncharted, or naming only)

- Bloodborne-era files (patches/Bloodborne.xml, scripts/patches.py, mods.py, run.sh, the bbport_* launchers, AppImage/Nix
  packaging, README-Windows.txt and their tests) were removed later, before publishing.
- The launcher modules were renamed later (port_launcher.py, port_widgets.py, port_i18n*.py), their translation
  tables cut to the launcher's own texts, and the options that do nothing for this game (frame rate, anti-aliasing,
  upscalers, frame generation, render resolution, HDR) removed.
- .github/workflows/build.yml (later changed to publish this proof of concept).

## Build

`git -c core.autocrlf=false -c protocol.file.allow=always submodule update --init --recursive`, then
`BB_PGO=off bash ./build.sh` (MSYS2 CLANG64). Result: `out/bb-probe.exe`, `out/bb-gpu-capabilities.exe`,
`out/bb-play.exe`; plain -O2, no PGO, no LTO.
Gotcha: in a clone with core.autocrlf=true the FSR-Vulkan patches or the submodule's files can be checked out with
CRLF, and build.sh then fails to apply the patches. .gitattributes now keeps the patches LF; for the submodule see
packaging/windows/README.md.
