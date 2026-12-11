# DREDGE (`01008CD0172D6000`)

Update 1.5.3 (`v786432`, build 2879), Unity 2021.3.5f1 IL2CPP, FMOD, Nintendo SDK 14.3.0 and NVN. The `sdk` and NintendoSDK_movie (`subsdk0`) build IDs match [Chained Echoes](../0100C510166F0000/README.md). The four supplied add-ons are licences for content in the game. The host reports all four and the title screen shows Complete Edition.

## Memory

The NPDM declares 16 MiB of system resource. The SDK uses virtual address regions and takes the existing SDK-wide cuts that reduce the node area to 62 MiB and align large regions to 2 MiB. DREDGE's own `main` has no title-specific code patches.

The shaderless startup check saw regions extend to alias +4.03 GiB. Loading the opening on the Mac's 64 GiB layout took 4.91 GiB of live reservations, with addresses reaching +6.41 GiB. The first 3.14 GiB came from `StandardAllocator::Initialize` at `main+0x8156f0`, of which the game had committed 0.28 GiB. On a Mac run restricted to the unentitled iPhone's 4.375 GiB alias region and 256 MiB stack region, starting the opening scene crashed at `main+0x407e8c`. The store writes a header through the backing pointer that `main+0x407cfc` saved from Unity's allocator. That pointer was null.

The [profile](game.tsv) caps the SDK allocator's reservation at 1 GiB through the existing SDK-symbol hook, preserving the game's 3.21 GiB application pool. This works around the single-reservation limit on unentitled iOS builds and leaves more alias space for Unity's scene allocations. The cap is game-specific because the default allowance cannot infer how much address space Unity will reserve later. With the cap and the compact layout on the Mac, the same opening reached the mayor's dialogue. The final region table reached alias +4.24 GiB and showed 2.02 GiB committed.

## Graphics

- All 7,853 Mac shader libraries built (3,896 vertex, 3,900 pixel, 56 compute and one geometry). The binding census found no unresolved bindings or driver-bank reads the host could not fill. Unity sets the NVN near plane to zero, which also sets the depth mode for offline pipeline bases. Pipeline prebuild made 3,876 bases with zero failures and left 13 pairs to their draws.

## Frame rate

DREDGE requests two refreshes per frame at stock settings. The profile selects 60 FPS through the shared Unity frame-rate discovery. The rewriter found `Application.targetFrameRate` and `QualitySettings.vSyncCount` through the internal-call table at different addresses in the base NSP and update 1.5.3. In the update the host set the quality level's count from 2 to 1 and paced NVN presentation at 60 FPS. The launcher still offers 30 FPS, and `DM_FPS_TARGET=0` restores the game's own settings. [Unity's frame-rate settings](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table)

On Apple M6, macOS 27.2.1, at 1920 × 1080 game output, update 1.5.3 went from 30.0 to 60.0 displayed FPS at the title and from 29.7 to 59.7 at the Greater Marrow dock. Median display interval fell from 33.33 ms to 16.67 ms in both scenes. At the dock, Unity's game clock advanced 8.08 seconds in 8.08 wall seconds at stock settings and 8.07 seconds in 8.08 wall seconds at 60 FPS. Both runs reached the opening dock with zero red lines.

The 60 FPS development host also reached the dock with the compact iPhone layout simulated on the Mac. The final region table reached alias +4.19 GiB with the 1 GiB allocator cap. The covered window produced 480 game presents in eight seconds using the host clock.

## Mac testing

- 2026-12-06: booted the development host with the Metal HUD and audio, started a fresh game, saw the opening cinematic, and reached the mayor's dialogue at the Greater Marrow dock. The shader-backed run logged no red lines. Audio drained while first-run pipelines were prepared, then ran without underruns in the steady samples.
- On a fresh save, hold the Switch A button at Begin, choose New Game, then advance the dialogue with A. B skips the rest of the opening cinematic.
- Final Mac app and iOS IPA packaging were skipped. Later gameplay, add-on areas and iOS hardware were outside this smoke test.

## Found on this game

- [Sizing the pool and alias region for virtual address memory](../../../docs/reference/memory.md#sizing-the-pool-and-alias-region-for-virtual-address-memory).
