# Green Hell (`0100453012FEA000`)

The [profile](game.tsv) registers the Switch base game 1.0 (`v0`). It uses Unity 2019.4.4f1 IL2CPP, FMOD and NVN. Nintendo SDK 10.4.1 and the `subsdk0` movie module match the builds in [Advance Wars 1+2](../0100300012F2A000/README.md).

## Memory and rewriting

The NPDM declares 16 MiB of system resources. `nnMain` reaches NVN initialization without requesting a conventional heap. StandardAllocator reserves 3.14 GiB, and the live reservations reached +3.37 GiB in the first 15 seconds of `nnMain`. The profile gives them a 4.375 GiB alias region. The shared rewriter applies the SDK's existing function-matched node-area and size-class alignment rules. The `main` build needs no title-specific instruction cuts. [Address-region rules](../../../docs/reference/memory.md#the-sdks-address-region-node-area)

## Frame rate

The profile defaults to 60 fps. The launcher also offers 30 fps. A direct Mac host run can use `DM_FPS_TARGET=0` to restore the game's original timing. Green Hell requests two vblanks per frame. The rewriter locates `Application.targetFrameRate` and `QualitySettings.vSyncCount` through Unity's internal-call registration. At 60 fps the host changes the active quality level's count from two to one and uses its existing present cap. The matcher resolves the field locations from each compatible executable. [Unity frame pacing](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table)

On an M6 Mac mini, 13-second stationary samples at different fresh Survival spawns measured a median game frame time of 32.87 ms at the stock limit and 16.67 ms at the new default. The default run's window was covered during measurement. A separate visible run with the 60 fps override displayed about 62 fps. At the default, Unity's render and physics clocks both advanced within 0.1% of wall time over 15.17 seconds, and the fixed physics step was 33.33 ms at both settings. Both timed runs exited cleanly. The default run logged two slow Metal residency commits before the timing sample.

## Mac validation

The Unity splitter finds 137,250 shader stages in `Data/` and `main`. The game calls `nvnDeviceSetDepthMode` with near = 0, which the profile uses for offline pipeline bases. The [observed shader list](shader_seen.tsv) selects 3,146 stages. The development build compiled all 3,400 selected stages and generated variants with shader chain `b91ab434df2e`. Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac --seen-shaders` and use its printed launch command.

The registered profile played the opening movies and reached a fresh **Survival → A Walk in the Park** game on an M6 Mac mini with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52). From the main menu, press Down for Survival and use J (Switch A) to select the mode, difficulty and first empty slot. The jungle and HUD rendered while standing at spawn with audio enabled. The last 300 gameplay frames had a median frame time of 33.33 ms and a p95 of 33.59 ms at the game's original present interval. The live address regions ended at +3.37 GiB in the compact layout. The host exited cleanly.

An earlier development run showed a black, noisy scene after loading Survival. It requested 52 stages that the boot and menu library lacked, including Unity's skinning and ambient occlusion stages. The registered profile's development build included all of them and reproduced the route with no missing shaders or pipeline errors. Its two startup diagnostics concern the intentionally unstamped partial library and its uniform tables.

## Open

- Later gameplay, save reload, all shaders outside the development set and iOS runtime remain unverified. The final Mac app and iOS IPA builds were skipped.
