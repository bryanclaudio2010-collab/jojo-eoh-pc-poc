JoJo's Bizarre Adventure: Eyes of Heaven PC port - PROOF OF CONCEPT, version 0.0.1-jojo
=====================================================================================

This is a proof of concept, not a finished or maintained port. It is published for someone else
to pick up and continue. There is no support.

The original PS4 game code runs directly on Windows. No game files are included: you need your
own legally dumped copy of the game (CUSA04909 EU 1.00; the folder with eboot.bin, sce_sys and
sce_module).

Known problems
- A rare silent crash as a fight starts (the game closes without a message).
- Fixed 30 FPS: the game's logic is tied to the frame rate.
- No upscalers, frame generation or HDR.

Requirements
- Windows 10 (1903 or later) or Windows 11, 64-bit.
- A Vulkan 1.3 graphics card with a current driver.

Starting
- PS4Port.exe opens the launcher. On the Game page choose the game folder and press PLAY.
- Play PS4Port.exe starts the game with the settings saved in the launcher, without opening it.
- Saves, shader caches and last_run.log are kept in the user folder next to the launcher
  (or the Saves folder chosen on the Game page).
