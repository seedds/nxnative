# art of rally (`0100A88012504000`)

Switch update 1.1.9 (`v458752`) uses Unity 2019.4.40f1 IL2CPP, FMOD, Nintendo SDK 13.3.2 and NVN 55.15. The main menu shows the internal version `v1.1.5.30`. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The existing rewriter handles all three modules.

## Build and boot

- Unity's serialized assets and 11 UnityFS bundles under `Data/` contain 48,672 shader stages. The game executable supplies another 11 GLSLC stages. All 48,683 compiled for macOS with zero unresolved bindings. The game selects near-zero depth. All 466 entries in the prewarm list prepared successfully.
- Unity takes a 3.14 GiB address reservation through `nn::mem::StandardAllocator::Initialize` at `main+0x414b60`. Startup fits in the 4.375 GiB alias region. The Finland scene reached +5.03 GiB on the Mac's 64 GiB layout. With the 4.375 GiB layout and the full reservation, Finland showed block corruption and the host skipped passes with invalid render targets. The profile caps the reservation at 2 GiB through the existing host mechanism and gives the game its 3.21 GiB Switch application pool. The scene rendered correctly and reached +3.86 GiB with the cap and the 4.375 GiB layout. This works around the virtual address space available on iPhones without the increased-memory entitlement. [StandardAllocator's address space](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space)

## Running on the Mac

Use the [NSP build script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac` and run the command it prints. Add `DM_METAL_HUD=1` for the performance HUD. From a fresh save, press J (A) at the title and through setup, choose Decline for offline play, then confirm the default Group 2 car to load Finland Free Roam.

## Mac testing

The development host reached the title, saved the first-run settings and rendered the Finland Free Roam opening. It also reopened the scratch save and loaded Korkatti Lakes from the Free Roam menu. The runs with the capped profile used a 4.375 GiB alias region, initialized stereo CoreAudio and exited cleanly with zero red diagnostics.

On an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2 build 27B52), with a 1920 × 1080 game output and a 2560 × 1440 Mac drawable, Metal's display timestamps averaged **60.0 FPS** over 6 seconds on the title screen and **30.7 FPS** over 10 seconds during the Finland opening sequence. The game uses its own frame pacing.

Driving after the opening sequence, other courses, the base release and iOS remain unverified. Final Mac and iOS packages were skipped.
