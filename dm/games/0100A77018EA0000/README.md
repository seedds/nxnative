# DRAGON QUEST MONSTERS: The Dark Prince (`0100A77018EA0000`)

Switch update 1.0.6 (`v393216`) uses Unity 2020.3.32f1 IL2CPP, Nintendo SDK 13.3.5, NVN and CRIWARE audio. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Build and boot

The base game and update passed extraction and file checks. The 32 supplied add-ons packed as separate images and the game displayed its claimed-content list at the title screen. The shader splitter found 35,126 unique programs in Unity assets and `main`. All 35,126 compiled for the Mac development host. The game chooses near depth zero during NVN device setup.

The NPDM declares 16 MiB of system resource. The SDK's shared node-area and alignment rules match without any title-specific NSO cuts. With the hardware application pool, the SDK's StandardAllocator reserves 3.125 GiB and maps 0.46 GiB in the opening. On the Mac's 64 GiB alias region, the last live region in Rosehill ended at +5.95 GiB. The profile caps the allocator reservation at 1.5 GiB and preserves the hardware application pool. A Mac run constrained to the 4.375 GiB alias region reached the end-of-prologue title card, with its last live region at +4.15 GiB. Both runs exited cleanly without red lines.

## Mac playtest

The development host reached the title, showed claimed add-ons, accepted the player's name, and ran the prologue through the first movement tutorial in Rosehill. The run used a visible window with the Metal HUD and isolated saves. On a new save, choose English and confirm. Dismiss the add-on list, start a new game, enter a name, and press + on the settings screens. Hold Y to skip each opening story segment.

## Frame rate

The game uses a two-vsync present interval in Rosehill. On an Apple M6 Mac with 16 GiB RAM and macOS 27.2.1, the game produced 300 frames in each 10-second sample at the title screen and while standing in the first house in Rosehill. Median frame time was 33.33 ms in both samples, with a 95th percentile of 33.52 ms at the title and 33.41 ms in Rosehill. The game rendered at 1920 × 1080 with a 1280 × 720 Mac drawable. Drawable presentation timestamps were unavailable, so these measurements use the game's frame timings.

The development build used shader chain `c530e37ad90e` and Xcode 27.2 (Metal 32023.922). The checkout's Metal fingerprint was missing, so the build used `--allow-other-metal`.

## Found on this game

- [Suspending a thread waiting for an applet notification](../../../docs/reference/threads.md#suspending-a-thread-waiting-for-an-applet-notification).

## Open

- Rosehill and later gameplay with the constrained alias region, combat, add-on gameplay, standalone base-game boot, and iPhone testing remain open. Final Mac and iOS builds were skipped.
