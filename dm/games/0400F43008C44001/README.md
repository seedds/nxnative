# Pokémon Legends: Z-A – Nintendo Switch 2 Edition (`0400F43008C44001`)

Version 2.0.2 (`v0` in the NUP), SDK 19.3.11 (Ounce). Game Freak's Trinity engine uses NVN2, Havok and Wwise. The Nintendo Switch 2 executable has its own build ID, SDK and Trinity archive. A dump with `0100F43008C44000` as its program ID uses the [other profile](../0100F43008C44000/README.md#nintendo-switch-2-edition).

## What it needs

| Setting | Reason |
|---|---|
| `modules main sdk` | The host supplies the imports from `subsdk0` and `subsdk1`. |
| `app_pool 0x240000000`, `sys_resource 0x1000000` | The Switch 2's 9 GiB application pool and the NPDM's 16 MiB system resource. |
| Address regions | `StandardAllocator::Initialize` reserves 12 GiB at alias +64 MiB, returning to `main+0xa56918`. The existing SDK-wide node-area rule matches at `sdk+0x14a9d8` and `sdk+0x14aa64`. The startup check mapped 3.83 GiB within the region in its first 15 seconds in `nnMain`. |
| `depth_mode zero` | The game selects near = 0. The offline pipeline prebuild selects the same depth mode. |
| Upgrade add-on index 1 | The NUP carries licence `0100F43008C45001`. The packer stages the empty add-on image at `aoc/1.img`. |

The game selects present interval 1 itself.

## Files and shaders

The RomFS has 22 files. Its `arc/data.trpfs` uses the existing Trinity/Oodle reader. The split found 28,649 shaders (11,656 vertex, 16,868 pixel and 125 compute), including 40 in `main`, and 25,884 variation pairs. All 28,649 compiled for the Mac. The packer generates the shader tables from this build's files.

## Rendering

- [An NVN2 shader captures to more than one buffer](../../../docs/reference/shaders.md#an-nvn2-shader-captures-to-more-than-one-buffer). Twenty-eight vertex shaders in `special/imgui.trsha` need multiple capture buffers for skinning. Each compiled library reflects the expected strides, and the opening displayed skinned characters and Pokémon.
- [One out-of-range DLSS frame disables temporal scaling](../../../docs/reference/rendering.md#one-out-of-range-dlss-frame-disables-temporal-scaling). The game requests 848×476 into a 2560×1440 output. The 3.03× scale exceeds MetalFX's 3× limit on this Mac, so the opening and station were drawn with bilinear scaling.

## Mac run

Run `scripts/build_ipa_from_nsp.py <NUP folder> --platform mac` and use the launch command it prints.

## Testing

- 2026-12-11, Apple M6 Mac mini (16 GiB), macOS 27.2.1, Xcode 27.2 (27B52). Booted from a fresh save through character creation, the opening and a short walk at Lumiose Station. The host reported the upgrade add-on at index 1. All three refused zero-copy allocations succeeded on their first retry.
- Standing on the platform, the display link scheduled 60.0 fps for 20 s (frames 15,150–16,350, median and p95 intervals 16.67 ms). Reloading the test save gave 59.7 fps over 20.1 s at the station. The game output was 2560×1440 in a 1280×720 window drawable. Metal supplied no drawable presentation timestamps in either run.
- The opening ran with the completed shader library and pipelines compiled as needed. The full offline pipeline prebuild was stopped after more than 25,000 pairs. Final Mac app and iOS IPA builds were skipped.
