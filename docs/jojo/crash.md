# Known crash: silent exit as a fight starts

**Symptom.** Rarely, the game closes without any message while a fight loads. The run log (`user/last_run.log`)
simply stops; there is no fault line, no exception report and no error box. In the logs seen so far the last lines
are the many `Runtime: guest thread 'Xfbin read' created` lines of the fight's asset loading, ending with
`Runtime: guest thread 'NavigationPathFind' created`, which is where a fight starts.

**What it is not, as far as known.**
- Not an import stop: those print a `STOP` line with the import name.
- Not a fault the port's vectored exception handler sees: it would print the fault and the guest offset.
- An early variant was seen once during boot, a few seconds after a 157 MB flexible memory map
  (`mapped flexible memory ... size=157351936`), which every run does; the same map is in runs without any crash.

**Not reproducible under the debugger.** `tools/catch_exit.c` runs the game under a minimal Windows debugger and
reports every second-chance exception, stack overflows and low-memory faults, and the last first-chance exceptions
before an exit with none. `tools/catch_play.sh` plays the game under it with no time limit:

    clang -O2 tools/catch_exit.c -o out/catch_exit.exe
    BB_GAME_DIR=<game folder> bash tools/catch_play.sh out/crash_catch.log

(start the game once with run.py or the launcher first, so `out/eboot/boot-linked.bin` exists). Two long sessions
under it, one with frame generation on, played through many fights and ended only by closing the window. The
first-chance exceptions it lists are access violations at one address in a system DLL on one thread, at
addresses just inside and at page boundaries of guest memory: that pattern matches the port's own write tracking of
GPU-visible memory (pages protected and faulted on purpose), not a crash.

**Ideas for whoever continues.**
- A timing-dependent race: the debugger slows exceptions and thread start-up, which may hide it. Candidates are the
  many `Xfbin read` threads that start and finish in a burst at fight load, and the GPU memory tracking that faults
  on the same pages from several threads.
- Run with Windows Error Reporting local dumps on (`HKLM\SOFTWARE\Microsoft\Windows\Windows Error
  Reporting\LocalDumps`, DumpType 2) so a crash outside the debugger leaves a full dump.
- `tools/stacks.py` prints every thread's host and guest stack of a running `bb-probe.exe`, for hangs.
