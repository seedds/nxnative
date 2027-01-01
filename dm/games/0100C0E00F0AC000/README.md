# Double Dragon & Kunio-kun: Retro Brawler Bundle (`0100C0E00F0AC000`)

Switch base NSP 1.0.0 (`v0`). The game runs on Unity 2018.2.21f1 IL2CPP with FMOD and NVN on Nintendo SDK 6.4.2. The shared host and rewriter load `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk`. [Game profile](game.tsv)

## Profile and shaders

- The NPDM declares zero system resource. The game requests a 3.14 GiB heap within the 3.25 GiB heap region.
- The game sets NVN's near depth to zero. The profile uses `depth_mode zero` to match when building offline pipelines.
- `shader_split.py` splits 370 shaders (179 vertex, 179 pixel, 12 compute; 366 from `Data/` Unity assets and 4 embedded in `main`), and all 370 compile for macOS with Xcode 27.2 (27B52).

## Found on this game

- **`friends::GetFriendList` succeeds empty offline** (`hle_friends.c`, `hle_offline.c`): during startup right after committing the bundle's saves, the game wraps `nn::friends::GetFriendList` in `NN_ABORT_UNLESS_RESULT_SUCCESS` (`main+0x3439674`, `main+0x3439728`). See [`friends::GetFriendList` succeeds empty offline](../../../docs/reference/services.md#friendsgetfriendlist-succeeds-empty-offline).

## Mac playtest

On a MacBook Pro (Mac16,7) with Apple M4 Pro and macOS 27.2.1 (26B131), the game booted cleanly, created and committed its saves, reached the title screen and bundle game-select menu, launched **Double Dragon** (NES), and entered live Mission 1 gameplay with responsive movement and combat inputs. Over the final 600 frames of live Mission 1 gameplay, it averaged 60.00 fps (16.67 ms median, 16.80 ms p95, 17.04 ms max; 59.85 fps over the final 3,600 frames, 16.66 ms median, 16.80 ms p95). Resident memory held flat at 1,096–1,097 MiB across more than 63,000 frames (~1,031–1,040 MiB in the menus). The host played stereo 48 kHz audio with zero underruns across 214,000 callbacks and logged zero `[RED]` lines.

Build with `scripts/build_ipa_from_nsp.py --platform mac` and run the command it prints. Press L+R at the title screen, select **Offline Play**, and press A on **Double Dragon**. In the NES emulator, default controls map Y to Select, X to Start, A/B to the action buttons, and Plus to the emulator menu; press Y on Double Dragon's title screen to open mode select, then X to start Mission 1.

## Open

The other 17 titles in the bundle, online play, and iOS gameplay remain untested. The final Mac app and iOS IPA were skipped.
