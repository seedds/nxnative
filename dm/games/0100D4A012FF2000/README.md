# Two Point Campus (`0100D4A012FF2000`)

Switch update 10.2.144623 (`v1900544`), Unity 2020.3.47f1 IL2CPP with FMOD, Nintendo SDK 16.2.0, and NVN. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie), and `sdk`. The SDK and movie builds are shared with [Sonic Superstars](../01008F701C074000/README.md).

## What it needs

- The existing SDK-wide address-region node area and alignment rules match this SDK. The profile sets `stdalloc_cap` to 1 GiB to leave room for Unity's own reservations in the iPhone-sized 4.375 GiB alias region. Without the cap, `StandardAllocator::Initialize` reserved 3.14 GiB at alias +0.06 GiB. The compact heap check reached +4.25 GiB before the 64 MiB allocation at `main+0x962db4` returned null. The caller's initialization loop wrote through that pointer at `main+0x962df0`. With the cap, StandardAllocator had about 0.29 GiB mapped in the first 15 seconds. The rendered run reached +3.50 GiB in the compact layout and kept the Switch's 3.21 GiB application pool. [StandardAllocator's address space](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space)
- Unity selects NVN depth with near = 0. The profile uses that mode for the offline pipeline bases. The standard shader split and build compiled all 14,657 Mac stages with zero unresolved binding slots. The pipeline prebuild built 7,232 of 7,245 pairs, with 13 left to the draws and zero failures.

## Mac testing

On Apple M6 with macOS 27.2.1 and Xcode 27.2 (27B52), the development build booted with the 4.375 GiB alias region enforced. From a fresh save, it played the opening movie, loaded Freshleigh Meadows, and wrote the career and campus saves. The host reported all five supplied add-ons, and FMOD opened stereo output. The rendered run had no red diagnostics or crash. The checkout's lock listed the Metal compiler as missing, so the development build used `--allow-other-metal` with Xcode 27.2's compiler (32023.922).

| Scene | Sample | Mean FPS | Median frame time | p95 frame time |
|---|---:|---:|---:|---:|
| Title prompt | 20 s | 60.0 | 16.71 ms | 17.45 ms |
| Main menu | 15 s | 29.9 | 33.34 ms | 33.65 ms |
| Freshleigh Meadows opening | 18 s | 29.9 | 33.33 ms | 33.95 ms |

Frame times are measured between NVN presents at 1920 × 1080. The game requests present interval 2 in the main menu and first campus.

On a controller, press A at the title prompt, then A for **New Game**. After the opening movie, press X through the advisor dialogue and A on the highlighted first campus.

## Open

- Longer gameplay, save reload, DLC gameplay, online features, the base-only package, and iOS remain untested. Final Mac and iOS packages were skipped.
