# WarioWare: Move It! (`010045B018EC2000`)

Switch base build 1.0.0 (`v0`), NintendoWare Bezel Engine 1.58.0 on NVN and Nintendo SDK 14.3.0. The host loads `main`, `subsdk0` (GLSLC), `subsdk1` (NintendoSDK_movie) and `sdk` in Horizon's order. The `sdk` is the same build as Batman: Arkham Knight's and matches the shared address-region rules. [SDK address regions](../../../docs/reference/memory.md#the-sdks-address-region-node-area)

## What it needs

| Setting | Why |
|---|---|
| `sys_resource 0x1000000`, `mem_alias 0x118000000` | The NPDM declares 16 MiB of system resource. Startup calls `StandardAllocator::Initialize` (return address `main+0x10c358c`) to reserve 60 GiB and maps 1.87 GiB in the first 15 seconds. The host's existing allocator handling gives it 4.06 GiB of address space with the iPhone layout. The Mac boot probe reached the frame loop with that layout. [Allocator address-space handling](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space) |
| `depth_mode zero` | The game sets the near plane to zero and the window origin to upper left. Prebuilt pipelines use the `main0_z` vertex entry, as live rendering does. |

The Bezel Engine archive reader and the module and movie scans find 27,773 shader stages across 5,383 vertex, 22,359 pixel, 12 geometry and 19 compute stages. Xcode 27.2 (`metalfe-32023.922.4`) compiled all stages for macOS and iOS with zero undecoded bindings. The Mac host built all 75,408 pipeline bases. [Bezel Engine shader archives](../../../docs/reference/shaders.md#bnsh-in-bezel-engine-archives)

## Mac checks

On an Apple M4 Pro with macOS 27.2.1, a fresh save played the VP9 opening movie, reached the title and mode menu, created a save, and reached Wario's Choo Choo stage on the one-player Story map. The title held a median frame time of 16.67 ms (about 60 fps) at 1600 × 900. The audio callback logs showed zero underruns, and the check had no `[RED]` lines.

In the Mac window, J sends A and K sends B. To try Story with motion, pair a left and right Joy-Con over Bluetooth, press a controller button to join, choose Story and one player, and follow the handedness and strap prompts. See [Mac Joy-Con input](../../../docs/reference/services.md#an-original-joy-cons-sensors-are-read-by-the-host) and [Nintendo's controller requirements](https://www.nintendo.com/us/store/products/warioware-move-it-118742/).

## Packaging

The standalone Mac app passed signature verification and rendered its opening safety screen from the bundled RomFS and shader library. This build prepares its pipeline bases on first launch. The same Mac built those bases in 3 minutes 47 seconds during development.

The unsigned iOS IPA passed archive integrity and bundle checks with the RomFS and iOS shader library included.

## Open

- Physical Joy-Con motion in the Choo Choo tutorial, later microgames, Party mode and on-device iPhone gameplay.
- Some microgames rely on the right Joy-Con's IR camera. The host reports this camera as unconnected. [Host IR behavior](../../../docs/reference/services.md#ir-camera-reported-unconnected) · [Nintendo's IR camera compatibility notes](https://www.nintendo.com/en-gb/Hardware/Nintendo-Switch-2/Compatibility-with-Nintendo-Switch-games-2786092.html)
