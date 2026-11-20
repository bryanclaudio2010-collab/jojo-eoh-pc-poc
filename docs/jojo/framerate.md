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

- No delta time reaches the game. The frame step calls each task's virtual update (`call [rax+0x18]`, `ce4040`, `ca1940`) with no time argument.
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

## Can it be fixed properly?

- **Halve the per-frame step:** not feasible. There is no single step value. Game time is integer and float frame counts in 30-per-second units all over the code: animations, hit-stun, AI, timers, the helpers' timeouts. Only the timeouts built on `0xcb8660` would scale with the interval.
- **Update at 30 Hz, render at 60 Hz with interpolation:** the nucc frame step runs update and draw tasks in the same lists. This would need:
  - splitting the task lists into update and draw;
  - running the update every other vblank;
  - saving the previous state of every transform, bone palette, camera, particle and trail, and interpolating it on the in-between frames.
  This is a large reverse-engineering job on a binary engine: weeks, with a high risk of artefacts such as UI, effects and hit-stop. Not recommended now.
- **Repeat the frame:** running only the draw tasks on in-between frames gives no gain. They would show the same state.
- **Frame generation:** a 30 fps simulation with FSR 3 or DLSS frame generation presenting 60. This already exists in the port (`frame_gen=fsr3|dlss`, `BB_FRAME_GEN`), but it has not been tested on JoJo yet. It needs good motion vectors (the port's object-motion pass) and a clean HUD split. It is the realistic way to show 60 fps at normal game speed.

## Recommendation

- Do not ship a 60 fps launcher option: the game logic is frame-locked and would run at double speed.
- Keep `BB_JOJO_VSYNC_INTERVAL` as a diagnostic only (off by default; useful for a "turbo" or for checking how long the CPU and GPU take per frame).
- For a smoother picture, try frame generation on JoJo next, with output to a 60 Hz or higher display.

## Commits

- `ba191d09`: src/runtime_framerate.c (new), hooked from runtime_eventflag.c, declared in runtime.h.
