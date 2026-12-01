# LEGO MARVEL Super Heroes (`01006F600FFC8000`)

Update 1.0.1 (`v65536`) uses the Traveller's Tales engine with Havok, Nintendo SDK 9.3.1 and NVN. The [profile](game.tsv) loads `main`, `subsdk0` (GLSLC), `subsdk1` (NintendoSDK_movie) and `sdk`. The NPDM declares zero system resource, and the 3.14 GiB boot heap fits in the standard 3.25 GiB heap region. The game sets NVN near depth to zero, which the profile uses for offline pipeline builds.

The existing BNSH scan finds 10,456 unique stages in the RomFS and 331 in `main`. An independent walk of the DAT indices located 2,052 stored `.nnx_shaders` members and recovered exactly the same RomFS keys from their BNSH records. All 10,787 stages (9,166 pixel and 1,621 vertex) compiled for the Mac development host with Xcode 27.2 (27B52).

## First save

On a fresh save, the game can try to auto-load gameplay from `slot5`, which contains the language settings. The missing `game0` leaves a pending callback in `MarvelFrontend::EventNotify`. On the unpatched run, that callback set the selected index to −1 at `main+0x19b60` after the player chose Slot 1. The save worker wrote `slot0`. Its next directory scan treated `slot0` as index −1 and wrote the timestamp over the save-buffer pointer. Confirming the slot again crashed at `main+0x271850`.

The [rewriter patch](patches.py) limits the first-run auto-load to the four gameplay slots and uses the existing new-game path for other indices. The separate settings read still runs. The callback matches in 1.0.0 and 1.0.1. On 1.0.1 a patched fresh run created `slot5/global0` for settings, committed `slot1/game0` and `slot1/time` for gameplay, and reached the autosave notice. A restart read both Slot 1 files and offered **Load Game**.

## Frame rate

The game asks NVN to present every two refreshes. In both 1.0.0 and 1.0.1, `NuFrameEnd` returns the elapsed time from `NuTime` to `GameFramework::Process`, which accumulates it for game updates. The [profile](game.tsv) selects `fps_target 60` and `present_interval display` so the existing host pacing presents once per refresh at 60 Hz.

On the M6 Mac mini at 1920×1080, the same 1.0.1 development host went from a median displayed interval of 33.33 ms with game pacing to 16.67 ms with display pacing, over 300 frames standing in the opening mission. The 60 fps run reached the playable scene about 3½ minutes after dismissing the autosave notice, as did the 30 fps run. The framework clock advanced 10.20 seconds over 10.21 seconds of wall time in the mission at 60 fps. Audio and switching from Hulk to Iron Man worked in the brief test.

## Mac playtest

On an Apple M6 Mac mini running macOS 27.2.1 (26B131), 1.0.1 booted, reloaded Slot 1 and entered the opening mission with working audio and HUD. The host logged no `[RED]` lines and exited cleanly.

Choose a language, skip the logo animation with **X** when prompted, then press **Plus** at the title. Choose **New Game**, select an empty slot and confirm it, then acknowledge the autosave notice. On the Mac keyboard, Return is **Plus**, J is **A** and U is **X**.

## Open

The standalone base game has only had its rewrite checked. Later levels, local co-op and iOS device gameplay remain untested. Final Mac and iOS builds were skipped.
