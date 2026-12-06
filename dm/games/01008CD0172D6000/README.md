# DREDGE (`01008CD0172D6000`)

Update 1.5.3 (`v786432`, build 2879), Unity 2021.3.5f1 IL2CPP, FMOD, Nintendo SDK 14.3.0 and NVN. The `sdk` and NintendoSDK_movie (`subsdk0`) build IDs match [Chained Echoes](../0100C510166F0000/README.md). The four supplied add-ons are licences for content in the game. The host reports all four and the title screen shows Complete Edition.

## Memory

The NPDM declares 16 MiB of system resource. The SDK uses virtual address regions and takes the existing SDK-wide cuts that reduce the node area to 62 MiB and align large regions to 2 MiB. DREDGE's own `main` has no title-specific code patches.

The shaderless startup check saw regions extend to alias +4.03 GiB. Loading the opening on the Mac's 64 GiB layout took 4.91 GiB of live reservations, with addresses reaching +6.41 GiB. The first 3.14 GiB came from `StandardAllocator::Initialize` at `main+0x8156f0`, of which the game had committed 0.28 GiB. On a Mac run restricted to the unentitled iPhone's 4.375 GiB alias region and 256 MiB stack region, starting the opening scene crashed at `main+0x407e8c`. The store writes a header through the backing pointer that `main+0x407cfc` saved from Unity's allocator. That pointer was null.

The [profile](game.tsv) caps the SDK allocator's reservation at 1 GiB through the existing SDK-symbol hook, preserving the game's 3.21 GiB application pool. This works around the single-reservation limit on unentitled iOS builds and leaves more alias space for Unity's scene allocations. The cap is game-specific because the default allowance cannot infer how much address space Unity will reserve later. With the cap and the compact layout on the Mac, the same opening reached the mayor's dialogue. The final region table reached alias +4.24 GiB and showed 2.02 GiB committed.

## Graphics and frame rate

- All 7,853 Mac shader libraries built (3,896 vertex, 3,900 pixel, 56 compute and one geometry). The binding census found no unresolved bindings or driver-bank reads the host could not fill. Unity sets the NVN near plane to zero, which also sets the depth mode for offline pipeline bases. Pipeline prebuild made 3,876 bases with zero failures and left 13 pairs to their draws.
- On an Apple M6 with macOS 27.2.1 and Xcode 27.2, the uncapped Mac run presented at 30.0 FPS in the title menu and at the opening dock. At 1920 × 1080 game output, median presented frame time was 33.33 ms in both samples (16.3 seconds at the title and 14.6 seconds at the dock, zero dropped presents). The capped compact-layout run also presented at 30.0 FPS at the dock (100 frames, median 33.33 ms, zero dropped presents). The game requests present interval 2 at 60 Hz.

## Mac testing

- 2026-12-06: booted the development host with the Metal HUD and audio, started a fresh game, saw the opening cinematic, and reached the mayor's dialogue at the Greater Marrow dock. The shader-backed run logged no red lines. Audio drained while first-run pipelines were prepared, then ran without underruns in the steady samples.
- On a fresh save, hold the Switch A button at Begin, choose New Game, then advance the dialogue with A. B skips the rest of the opening cinematic.
- Final Mac app and iOS IPA packaging were skipped. Later gameplay, add-on areas and iOS hardware were outside this smoke test.

## Found on this game

- [Sizing the pool and alias region for virtual address memory](../../../docs/reference/memory.md#sizing-the-pool-and-alias-region-for-virtual-address-memory).
