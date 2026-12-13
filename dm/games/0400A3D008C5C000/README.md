# Pokémon Scarlet – Nintendo Switch 2 Edition (`0400A3D008C5C000`)

Version 4.0.0 (`v0` in the NUP, `v786432`), SDK 19.3.9 (Ounce). Game Freak's Trinity engine uses NVN2, Havok and Wwise. The Switch 2 build has its own program ID, SDK (`dac74593…`, shared with [ELDEN RING Tarnished Edition](../0400F5802371E000/README.md)) and Trinity archive. The original Switch release uses [profile `0100A3D008C5C000`](../0100A3D008C5C000/README.md).

## What it needs

| Setting | Reason |
|---|---|
| `modules main sdk` | The host supplies the imports from `subsdk0`, `subsdk1` and `subsdk2` (`NintendoSDK_movie`). |
| `app_pool 0x240000000`, `sys_resource 0x1000000` | The Switch 2's 9 GiB application pool and the NPDM's 16 MiB system resource. |
| Address regions | Startup reserves a 32 GiB address region at alias +64 MiB (`main+0x8dff64`) and hits the 9 GiB pool limit once during its initial probe; the SDK frees cached pages and retries (`mem_map_limit` defaults on for Ounce). The existing SDK-wide node-area rule matches at `sdk+0x14a9d8` and `sdk+0x14aa64`. |
| `depth_mode zero` | The game calls `nvnDeviceSetDepthMode` with near = 0; offline pipeline prebuilds select the same depth mode. |
| Add-on index 1 | The NUP carries licence-only DLC `0100A3D008C5D001`. The packer stages `aoc/1.img` and the host mounts it at `aoc1:`. |

The game selects present interval 1 (60 fps) natively at 2560×1440 with MetalFX temporal scaling standing in for DLSS (1920×1080 → 2560×1440).

## Files and shaders

The RomFS has 30 files (9.34 GB), with `arc/data.trpfs` decoded by the existing Trinity/Oodle reader. The split found 113,037 unique shaders (55,676 vertex, 57,171 pixel and 190 compute; 40 in `main`) and 67,416 variation pairs. On chain `68160c9d3b83` (inputs `3be6c3d7a6f7`), 113,036 of 113,037 compiled for Mac; the one failing pixel shader (`3f474981ab7d7c14` in `special/imgui.trsha`, `SURED` form `01114000`, resolved by [SURED memory order and eviction priority](../../../docs/reference/shaders.md#sured-memory-order-and-eviction-priority)) was preloaded at startup without affecting gameplay draws. The packer generates the shader tables from this build's files.

## Found on this game

- [Bluetooth LE at boot](../../../docs/reference/services.md#bluetooth-le-at-boot): SDK 19.3.9 (Ounce) links `nn::bluetooth` and `nn::btm` statically into `main`, so `InitializeBle` connects directly to `bt` and `btm:u` via HIPC (`hle_bt_sv.c`).
- [An NVN2 shader captures to more than one buffer](../../../docs/reference/shaders.md#an-nvn2-shader-captures-to-more-than-one-buffer): all 64 skinning vertex shaders set control byte `+0xa7` to `0` (packed vec4 attribute slices with start component and width). Before decoding that mode in `dmsh_ampere.py`, the Enrollment Application portrait was blank and skinned characters exploded in the academy cutscene; after rebuilding, all 64 compiled cleanly and characters rendered normally.
- [SURED memory order and eviction priority](../../../docs/reference/shaders.md#sured-memory-order-and-eviction-priority): `3f474981ab7d7c14` (`special/imgui.trsha`) encodes `.STRONG.SYS` (`77..80 = 0xa`) on `SURED.D.2D.MAX.U32`.

## Mac run

Run `scripts/build_ipa_from_nsp.py <NUP folder> --platform mac` and use the launch command it prints.

## Testing

- 2026-12-11, Apple M6 Mac mini (16 GiB), macOS 27.2.1, Xcode 27.2 (27B52), chain `68160c9d3b83`. Booted from a fresh save through language selection, character creation, the Enrollment Application portrait, the academy cutscene, the opening movie, and getting up, walking and turning the camera in the bedroom, writing a 4.4 MB save cleanly.
- Language screen (2560×1440 in a 1280×720 window drawable): 59.63 fps mean (p50 16.67 ms, p95 17.02 ms, GPU mean 6.97 ms) over 1,807 frames.
- Standing still in the 3D bedroom after getting up and walking (2560×1440 output, 1920×1080 → 2560×1440 MetalFX temporal DLSS): 59.90 fps mean over 20 s (frames 65,990–67,188, n=1,199; frame/display p50 16.67 ms, p95 16.81 ms; display link 60.00 fps; GPU mean 7.32 ms / p50 7.11 ms; CPU mean 1.41 ms). Resident memory held flat at 4,316–4,317 MB (GPU 1,862 MB) across frames 61,200–67,200 with zero audio underruns across 226,000 callbacks.
- Remaining `[RED]` lines during the run: `nvnCommandBufferSetConservativeRasterDilate` (unimplemented, same as Switch 1), `3f474981ab7d7c14` failing to load at startup, and four zero-copy buffer allocations that succeeded on retry 1.
- The opening ran with on-demand pipeline compilation (`DM_PSO_PREBUILD=0`); the full 67,416-pair offline pipeline prebuild and final Mac app / iOS IPA builds were skipped. Outdoor exploration, battles and iPhone testing remain open.
