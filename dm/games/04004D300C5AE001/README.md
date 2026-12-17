# Kirby and the Forgotten Land – Nintendo Switch 2 Edition + Star-Crossed World (`04004D300C5AE001`)

Version 1.1.0, SDK 19.3.7 (Ounce). HAL Laboratory's NintendoWare-based engine uses NVN2 and `nn::atk2`. The NUP supplies the Switch 2 executable and add-on `01004D300C5AF001`. The game mounts add-on index 1 as `aoc1:` for both the original adventure and Star-Crossed World. Its own RomFS is empty.

## What it needs

| Setting | Reason |
|---|---|
| `modules main subsdk0 sdk` | These modules supply the game's imports. The NUP includes the movie code. |
| `mem_reserve 0x928000000`, `mem_alias 0x900000000` | Three startup regions of 20, 10 and 5 GiB reach alias +35.07 GiB. The profile reserves 36 GiB for them and another 640 MiB for the rest of the guest layout. |
| `app_pool 0x240000000`, `sys_resource 0x1000000` | The Switch 2's 9 GiB application pool and the program's 16 MiB system resource. |
| `depth_mode zero` | The game sets NVN depth near to zero. The offline pipeline build uses the same mode. |
| NUP add-on index 1 | The packer extracts `aoc/1.img` and scans it for shaders. The host reports the add-on and mounts it in the game. |

The provisional 4.375 GiB alias layout aborted in `StandardAllocator::Initialize` at `sdk+0x13c5d8` after the first region was capped at 4.06 GiB. A Mac probe at 36 GiB acquired all three regions and reached the frame loop. The Mac normally supplies the Switch 2's 128 GiB alias region. On iOS, the 36.625 GiB reservation needs an entitlement that raises the address-space limit. The default Increased Memory Limit entitlement raised it to 64 GiB on the [devices tested with iOS and iPadOS 27.2.1](../../../docs/reference/memory.md#partitioning-the-guest-block-between-alias-region-stacks-and-heap).

## Files and shaders

The add-on has 11,326 files, including HAL's size-prefixed `.cmp` archives and 42 WebM movies. The shader split found 66,100 shaders (49,738 pixel, 16,195 vertex, 145 compute and 22 geometry). It found 54 of them in `main` and the rest in the add-on. All 66,100 compiled for the Mac with no reported shader losses.

## Mac run

Build with `scripts/build_ipa_from_nsp.py <NUP folder> --platform mac`. The script prints the launch command at the end. On a fresh save, choose **Do Not Use** for online play, confirm the difficulty and wait for the opening sequence to reach the beach.

## Testing

- 2026-12-02, Apple M6 (16 GiB), macOS 27.2.1, Xcode 27.2 (27B52). Fresh-save setup through the opening sequence and the first playable beach, with the 3840×2160 swapchain and the full shader library. The beach ran at 60 fps while Kirby stood still (17.5–17.9 ms p99 in successive 300-frame samples). Resident memory reached about 8.3 GiB. The cold transition included a 15.8 s frame that built 241 pipelines on demand while offline pipeline preparation was running separately.
- The test logged one unregistered sampler (4095) and layout texture-type warnings in `HeroPanel` and `ScopeCine`, the same layouts discussed in the [Switch 1 rendering notes](../01004D300C5AE000/README.md#rendering). The inspected beach frames showed Kirby, the terrain and the scene effects. All shader keys requested in the run were available.
- A second launch used the registered profile, the full Mac shader library and the iOS-sized 36 GiB alias region on the Mac. The Switch 2 title screen displayed Star-Crossed World, and Continue loaded the same beach from the test save. Both runs built pipelines on demand. Offline archive preparation on this Mac remained in Metal's pipeline compiler after about 11 minutes, so the registered build was checked with archive preparation disabled.
- Star-Crossed World stages remain open.

## iOS build

`KirbyAndTheForgottenLandSwitch2Edition.ipa` is 11.93 GiB. It includes add-on image 1, all 66,100 iOS shaders and the Increased Memory Limit entitlement in the arm64 executable. The archive and its contents were checked on the Mac. iPhone and iPad gameplay remain untested.

## Found on this game

- [Built-in fonts and the audio device notification of SDK 21](../../../docs/reference/services.md#built-in-fonts-and-the-audio-device-notification-of-sdk-21). This program calls the Switch 2 `GetBuiltInFontDataSet` overload at boot.
- [Fallback to `dm_sparse_off = false` when Apple's GPU compiler crashes under `dm_sparse_off = true`](../../../docs/reference/shaders.md#fallback-to-dm_sparse_off--false-when-apples-gpu-compiler-crashes-under-dm_sparse_off--true). Four pixel shaders (`9e61b5313eb7500b`, `66e7e6c68c4e4b6d`, `bf73d6a68477b198`, `010d6ae88890afc2`) crash Apple's `libLLVM.dylib` `RegisterCoalescer` when `dm_sparse_off = true` and compile cleanly when `dm_sparse_off = false` ([GitHub issue #4112](https://github.com/seedds/nxnative/issues/4112); reporter retest open).
- [Implicit-LOD samples after discarded early returns](../../../docs/reference/shaders.md#implicit-lod-samples-after-discarded-early-returns). Box-clipped decals such as `26de0f5404a32171` (`DcCvHole.bfres.cmp`) returned early after `discard_fragment()` before sampling an implicit-LOD mask, producing thin black lines along split 2×2 quad edges around the pits (13,142 of 49,738 pixel shaders have this pattern; fixed generally in `discard_unify`, [GitHub issue #4115](https://github.com/seedds/nxnative/issues/4115), confirmed fixed on M5).
- [Color feedback snapshots invalidated when a writing pass closes](../../../docs/reference/rendering.md#color-feedback-snapshots-invalidated-when-a-writing-pass-closes). With Kirby's Fire ability, `b6abf0a1d1c6a604` (`Kirby/Fire/Dragon.ptcl`) snapshotted scene depth (`ser=37195`) before 554 opaque draws closed across `pass_split_try` and `SetRenderTargets` without a barrier, so door shadow decals (`15b184c8711e0cc5`, `222248ecd489f605`) reused the stale depth snapshot and drew a dark outline on the pipe wall and the star doorway shadow over Kirby ([GitHub issue #4115](https://github.com/seedds/nxnative/issues/4115); reporter retest open).
