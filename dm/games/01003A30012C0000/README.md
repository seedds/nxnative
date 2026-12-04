# LEGO CITY UNDERCOVER (`01003A30012C0000`)

Nintendo Switch update 1.0.2 (`v131072`) uses Traveller's Tales' engine, Nintendo SDK 1.3.1 and NVN. The [profile](game.tsv) loads `main`, `sdk`, NVN, GLSLC, `nn::sf` and the movie module. The 3.14 GiB boot heap fits the 3.25 GiB heap region, and the game selects NVN near depth zero.

## Mac validation

The `--platform mac` development build compiled all 24,063 stages with Xcode 27.2 (27B52) and booted on an Apple M6 Mac with macOS 27.2.1 (26B131). The SDK 1 loader queries `nvnDeviceWaitForError` twice at startup, a diagnostic also seen in [Rayman Legends](../01005FF002E2A000/README.md#rendering). Startup continues with the host's existing null response.

Press **Plus** at the title, then choose **New Game**, select an empty slot, and confirm the save and subtitle prompts. Acknowledge the autosave notice and let the opening movie finish to enter Auburn. The Mac test created Slot 1, reloaded it with **Load Game**, and reached Chase's first playable scene at the docks with the HUD and the police-car objective visible.

## Frame rate

Standing at the Auburn docks after the opening movie, the Mac host counted 300 frames over 10 seconds at the game's stock 30 fps cadence. Frame time was 33.33 ms at the median and 33.37 ms at the 95th percentile, with 1920 × 1080 game output. Metal supplied no positive on-screen timestamps in the sample.

The cold transition to the 3D title took 1.80 seconds, including 1.59 seconds of Metal pipeline creation. A one-second NVN sync wait expired before the queue published its receipt. On restart, the recorded pipeline cache reduced the equivalent frame to 0.41 seconds and the wait did not recur at the title. First entry to Auburn also recovered from a one-second sync timeout. Startup there included a 106 ms residency commit and a 1.83-second frame with 1.32 seconds of pipeline creation. The run reported no missing shaders and exited cleanly after the sample. Some newly built pipelines exceeded the shutdown cache-write budget and can compile again on the next run.

## Found on this game

- [TT Games CC4 layout -11 shader archives](../../../docs/reference/packing.md#tt-games-cc4-layout--11-shader-archives-are-unreadable). The five DAT archives contain 3,527 `.nnx_shaders` members.

## Open

- The standalone base version, later gameplay, local co-op, and iOS device gameplay await validation. Final Mac and iOS builds were skipped.
