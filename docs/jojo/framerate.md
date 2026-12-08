# Frame rate: can Eyes of Heaven run above 30 fps? (2026-11-20)

CUSA04909 EU 1.00. All addresses are guest image offsets (`out/eboot/boot.bin`, image at 0 = load base).

## Where the 30 comes from

It is not the flip rate and not the flip mode:
- Video init at `0xcf8149` calls `sceVideoOutSetFlipRate(handle, 0)`. That means 60 Hz. The engine has a mapping 20 fps -> 2, 30 fps -> 1 at `0xce9530`, but it only stores the result at `[port+0x30]`; the call always passes 0. There is a second call with 0 at `0xcf86e2`.
- The flip at `0xcf89af` is `sceVideoOutSubmitFlip(handle, buf, flipMode=1 (vsync), flipArg=0)`. Afterwards it waits on the FLIP QUEUE equeue (`0xcf89cd`). `0xcf87f0` waits on the EOP QUEUE (GPU end-of-pipe), and `0xcf8750` usleeps while 2 or more flips are pending. None of these sets the rate.
- **The engine paces itself.** The thread `numm VSyncCallbackThread` (entry `0xca77b0`, started at `0xca461f`) loops on `sceVideoOutWaitVblank` (`0xca7805`). It counts vblanks and, every *interval* of them, sets bit 1 of an event flag (`0xca782d`): `if (count < interval && ++count == interval) { set; count = 0; }`.
- The frame step `0xca4ce0` (CyberConnect2's nucc frame system, called from `0xca49f8`/`0xca4a00`/`0xca50ae`) runs the task lists. Then, when the interval is not 0, it waits for that bit at `0xca4eb4` (`sceKernelWaitEventFlag`, AND|CLEAR).
- The interval is a field of the frame-system object: `*(image+0x22af8a0) + 0xd8`. It is written only in `0xca4670` (`mov [r14+0xd8], r9d` at `0xca4692`). The game passes **2**, twice during boot. So 60 Hz / 2 = 30 fps.
- The same object holds the frame counter `+0xd0` and measured times `+0xe0`/`+0xe8` (`sceRtcGetCurrentTick` via `0xcd64d0`). Only the debug performance meter (`0x9e2e40..`) reads those times.

## Fixed or variable timestep: fixed (game time = frames)

- No delta time reaches the task callbacks. The frame system invokes the `+0x18` virtual slot in `0xca1940` and the `+0x08` slot in `0xca18b0`, without a time argument. The separate `0xce4040` helper merges scheduler task lists; it is not the game update callback.
- The engine's frame-rate helpers derive everything from the interval, not a clock: `0xcb8660` returns 59.94/interval (fps), and `0xcb8630`/`0xcb8690` return 1e6/fps (µs per frame). Game code uses them for frame-counted timeouts: for example `0x99e06e` waits 2*fps frames, and `0x772b08`/`0x773d6c`/`0x773dde` compare a frame count against 40*fps.
- The image has no float 1/30, 1/60, 0.0333 or 0.0167 constant at all. It has 309 references to 30.0f, so durations are counted in 30-per-second frames throughout.
- Clocks: `clock_gettime` (11 sites), `sceKernelReadTsc` (6 sites, a CRI/sound worker at `0xd655f0` that only measures itself), `time`, gettimeofday. They feed play-time stamps (`0x9e2614`, whole seconds), the debug meter and middleware. No game-update path uses them.
- CRI audio and movies (CRI Mana) run on their own clocks, so they keep real speed while the game logic does not.

## Unlock test

Runtime option, env-gated and off by default: `src/runtime_framerate.c` (hooked in `sceKernelWaitEventFlag`, runtime_eventflag.c).
- `BB_JOJO_FRAME_LOG=1` logs the engine frames per wall second and the interval every 5 s.
- `BB_JOJO_VSYNC_INTERVAL=1..4` writes the interval and keeps it, because the game writes 2 again later in boot.
  - It also patches one byte in the vsync thread: the `jae` at `0xca7816` goes from +0x1c to +0x06, so that `count >= interval` sets the bit and resets the count.
  - Without that patch, lowering the interval while the thread's count was 1 hung the game on a black screen (first test run).
  - Both options check the code bytes at `0xca4e91` and `0xca7814` first and turn themselves off on another release.

Results (RTX 5080, 1080p, 60 Hz guest vblank):
- Default: 30.00 engine frames/s, presents 30.0 FPS (slowest frame 33.8 ms), interval 2.
- `BB_JOJO_VSYNC_INTERVAL=1`: 60.00 engine frames/s, presents 60.0 FPS (slowest frame about 17.2 ms in steady state). It is stable through boot, menus and a story battle (El Cairo City Rooftop), with no hang.
- **Speed: the game runs at double speed.** A tester watched the unlocked run and saw it visibly sped up. That matches the static result: every engine frame is one 1/30 s game step.
- Measured on the boot logos. These are the game's own frame-timed sprites, not movies. Screenshots every ~130 ms, same build, no input:

  | | 30 fps (default) | 60 fps (interval 1) | ratio |
  |---|---|---|---|
  | BANDAI NAMCO hold | 2.76 s | 1.27 s | 2.2 |
  | CRIWARE hold | 1.90 s | 1.00 s | 1.9 |
  | CyberConnect2 hold | 2.05 s | 1.01 s | 2.0 |
  | first logo fade-in to last fade-out | 9.2 s (6.15-15.3) | 4.7 s (5.70-10.4) | 1.96 |

  So game logic runs at 2.0x wall time. The error is about one screenshot interval.
- Audio is not on the game's frame clock. CRI audio runs on its own threads and audio ports, so music and streamed voice keep normal speed. Game-triggered sound effects and lines come twice as fast and no longer line up with the music or animation. This comes from how the engine works, not from the port.

One test start ended silently at 3.5 s, after 'SkinnningThread' and before the hook's first line. That is before the override acts, so it is the known intermittent early crash (boot_progress.txt), not this change.

The generic route behaves the same way: `BB_VBLANK_HZ=120` would let the vsync thread count 2 vblanks of 120 Hz, which also gives 60 fps at double speed. So a flip-rate or vblank override cannot unlock this game on its own.

## Native 60 FPS implementation

The raw interval-1 experiment established that the game can execute and submit 60 engine frames per second, but its frame-counted systems then ran too quickly. The new EU 1.00 patch keeps interval 1 and adjusts the game-side timing systems that assume 30 Hz: battle time scale, frame counters, task cadence, combat timers, hit-stop, movement and camera sequences, and selected UI/action timers. Menus and cutscene input are gated to their matching half-rate task ticks; combat input stays available every frame.

The patch uses exact byte signatures for the `CUSA04909` EU 1.00 EBOOT and is refused when those signatures do not match. It does not add a general-purpose delta-time argument to the game callbacks; instead, it corrects the known frame-counted systems at their call sites. The normal EoH launch profile enables it with `BB_JOJO_NATIVE60=1`, can be forced back to 30 FPS with `BB_JOJO_NATIVE60=0`, and sets `BB_FRAME_GEN=off`.

The earlier scheduler tracing remains useful for follow-up work. In paired 20-second runs (`BB_FRAME_GEN=off`), counts were:

| Guest entry | Default interval 2 | Diagnostic interval 1 | Calls per engine step |
|---|---:|---:|---:|
| `0xca4ce0` frame-step entry | 306 | 595 | reference |
| `0xca1940` virtual slot `+0x18` | 306 | 595 | 1 in both runs |
| `0xca18b0` virtual slot `+0x08` | 307 | 596 | about 1 in both runs |
| `0xca1990` task-list phase | 612 | 1,190 | 2 in both runs |

The callback targets behind the virtual slots remain only partially classified, so those counts alone do not prove that every gameplay draw path shares the same task list. The native patch therefore remains version-gated and should be checked against combat timing on additional actions and stages.

A render-only repeat at 60 Hz would leave game animation and simulation at 30 Hz and does not meet the native 60-update target. Frame generation is out of scope and was disabled for these runs.

## Commits

- `ba191d09`: src/runtime_framerate.c (new), hooked from runtime_eventflag.c, declared in runtime.h.

## Earlier raw interval test on Acer (2026-12-07)

The EU 1.00 dump was tested with isolated save/cache directories and the game window forced to the secondary Acer at 1366x768. The guest's render buffer still reports 1920x1080; that is the internal output size and does not determine the desktop window size.

Paired measurements on the rebuilt port, after the 10-second warm-up:

| Setting | Engine updates | VideoOut vblank waits | Successful buffer submissions |
|---|---:|---:|---:|
| Default interval 2 | 30.00 Hz | 59.99 Hz | 30.00 Hz |
| Diagnostic interval 1 | 59.99 Hz | 60.00 Hz | 59.995 Hz |

This confirms the unlock reaches 60 engine steps and submits a new game buffer on each step. It does not establish correct game speed: the title's update calls have no delta-time parameter, and the existing logo timing comparison shows interval 1 advances frame-counted game time about twice as fast. Do not treat interval 1 as a finished 60 FPS patch.

The per-flip trace records monotonic timestamps and buffer indices for every successful `sceVideoOutSubmitFlip`. The stable section alternates buffers at about 33.3 ms in default mode and 16.7 ms in interval 1. The two tests also detected `XInput Controller #1` as connected and in use. Visual inspection on the Acer reached Character Select after boot, without returning to the Iggy loading screen. The network trace saw NP availability checks and NetCtl initialization/termination, but no dialog API calls or offline dialog in these tested sessions; that observation is limited to the recorded startup/menu path.

Use `tools/jojo_framerate_trace.py` to repeat the capture. It validates the EBOOT hash, selects the requested display, isolates saves and caches, records frame-rate windows, VideoOut timing, submitted flips, event flags, guest-function entries, network calls, dialogs and controller detection, then writes a JSON summary and sidecar CSV/logs. `compare` ignores the first ten seconds when calculating the median engine rate so shader/load startup does not skew the steady-state comparison. The Vulkan `BB_FRAME_TRACE` hook did not emit an armed message or trace file in these EoH runs; the HLE VideoOut flip ledger is the verified presentation measurement.

Example:

```powershell
python tools\jojo_framerate_trace.py run --game C:\Games\CUSA04909 --session work\eoh-30 --interval 0
python tools\jojo_framerate_trace.py run --game C:\Games\CUSA04909 --session work\eoh-60 --interval 1
python tools\jojo_framerate_trace.py compare work\eoh-30 work\eoh-60
```

## Native patch live run (2026-12-07)

The rebuilt `bb-probe.exe` ran the exact EU 1.00 EBOOT (`FAAD64688F5AC9DD63C998E0DB509BA8CB4E4D527FD7E389CBD3F259D4B4EAC1`) with `BB_JOJO_NATIVE60=1`, isolated save/cache folders, and `BB_FRAME_GEN=off`. The session ran to the trace collector's 300-second limit without a patch signature rejection. The window was moved from the Acer to the primary `DISPLAY1`; the captured game client filled the primary 1920x1080 display.

After the first 10 seconds, 57 five-second engine-rate windows had a 60.00 FPS median and a 56.78–60.06 FPS range. Three windows fell below 59.9 FPS (59.60, 56.78, and 57.82); the other 54 were at or above 59.97. Across the recorded two-second VideoOut windows, vblank waits and successful buffer submissions were both about 60 per second. This confirms native engine updates and game-buffer submissions near 60 Hz on the primary display, with a few brief performance dips; it is not a claim of mathematically perfect 60.000 FPS.

The windowed capture showed an active training battle rather than the Iggy loading screen. The HUD counter changed from 40 to 28 over 20.689 seconds. Its exact meaning was not independently instrumented, so this observation cannot by itself establish a simulation-speed error or prove wall-clock equivalence. No controlled movement/physics comparison against the 30 FPS baseline was performed in this run; the engine/FPS data establish the native 60 Hz path, while complete physical equivalence remains unproven. The detected XInput controller was connected, but no manual input sequence was recorded.

Reproduce the native run on the primary display with:

```powershell
python tools\jojo_framerate_trace.py run --game C:\Games\CUSA04909 --session work\eoh-native60 --native60 --display primary --timeout 300 --render-trace-seconds 0
```
