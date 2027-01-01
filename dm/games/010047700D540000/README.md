# Clubhouse Games: 51 Worldwide Classics (`010047700D540000`)

The [game profile](game.tsv) registers Switch base 1.0.0 (`v0`, Nintendo SDK 9.3.1) and update 2.0.1 (`v393216`, Nintendo SDK 20.5.3). Both use NintendoWare Bezel Engine 1.44.0 and NVN, and neither needs a game-specific patch. The host loads `main`, `subsdk0` (GLSLC), `subsdk1` (NintendoSDK_movie) and `sdk`. One NRR registers the 55 NROs in `nro/NX_Release`, which the standard loader and rewriter handle. [NRO loading](../../../docs/reference/services.md#nnro-and-its-port)

## What it needs

| Setting | Why |
|---|---|
| `sys_resource 0` and the 4 GiB layout | The NPDM declares no system resource. The game sets a 3.14 GiB heap in a 3.25 GiB heap region. |
| `depth_mode zero` | The game sets near depth to zero. The pipeline prebuild uses the matching vertex entry point. |
| `op_mode handheld` | The single-player menu and first-run introduction accept touchscreen input in handheld mode. |
| `romfs_marker Archive/menu2.nx.bea` | This menu archive identifies the game's RomFS. |

The splitter found 27,697 shaders, including 10,755 vertex, 16,920 pixel and 22 compute shaders. Most are in Bezel Engine archives. The game also carries BFSTM audio and WebM movies. [Bezel Engine archives](../../../docs/reference/shaders.md#bnsh-in-bezel-engine-archives)

## Found on this game

- **Resolved.** Pixel shaders `85074e1ef52dd515` and `8667f498be65a493` from `Archive/system_boot.nx.bea` failed during translation. [Raw global memory writes in another shader function](../../../docs/reference/shaders.md#raw-global-memory-writes-in-another-shader-function)
- **Mosaic Mode's placing swipe (current, read in update 2.0.1's code, not yet played on devices).** The game takes one finger at a time. On the first console it must start within 128 units of the centre and lift within 100 units of an edge, on a picture of 1920 x 1080 units (main+0x43bc68, main+0x45c4d8); the finger then enters the next console from its edge. On a phone the on-screen controls lie over those edges and take that finger, so use the Tap layout. [Swipes across the picture's edge](../../../docs/reference/rendering.md#swipes-across-the-pictures-edge)
- **Resolved in the host, not yet played on devices.** Mosaic Mode opened the controller applet every 3 seconds. It needs a single Joy-Con on each console and asks the applet for one, and the host answered Handheld. [A controller applet that does not take Handheld](../../../docs/reference/services.md#a-controller-applet-that-does-not-take-handheld)
- **Resolved.** Pixel shaders `1b21987d06be98ad` and `3e566bc6dda7706b` from `System.nx.bea` lost the `BRX` at `0x2938`. Both load their three destinations from `c[1]` starting at byte `0x24`. The unsigned minimum bounds the index with `R51 = 2` and the value at `c[9][0x12c]`. [Maxwell jump tables bounded by a register](../../../docs/reference/shaders.md#maxwell-jump-tables-bounded-by-a-register)

All 27,697 shaders compiled for macOS and iOS with chain `5a6428b1823c`. The two recovered branches pass SPIR-V validation, and the final build reports zero unresolved bindings.

## Mac playtest

Press L+R at the title screen, then tap **Single System** and **1 Player**. Tap the first dialogue in the center, then use A to continue through figurine setup. On the first Game Guides globe, move the left stick up to center Halim, press A to look at the guide, and press X to invite him. The game writes `TblSaveData` when the guide is invited. Reopening that save goes straight to the games list after selecting **1 Player**.

On an Apple M6 running macOS 27.2.1, the final host restored this save, entered Mancala, skipped the skit with X, and loaded `gam045.nro` after tapping **Play**. A tap on the leftmost player pit moved the stones and the CPU played its turn. The last 300 frames had a median frame time of 16.67 ms and a 95th percentile of 16.69 ms. The run exited cleanly with zero `[RED]` lines. Device and multiplayer checks remain open.

## Update 2.0.1

Update 2.0.1 (`v393216`) rebuilds all four modules on Nintendo SDK 20.5.3 (`nnSdk`, `NVN`, `gfx` and `NintendoSDK_movie`) while keeping NintendoWare Bezel Engine 1.44.0, `sys_resource 0`, `depth_mode zero`, `op_mode handheld` and the 55 registered NROs. The shared SDK-wide `AddressRegionManager` node-area patch applies automatically to `sdk`.

The shader split found 27,795 shaders (10,821 vertex, 16,952 pixel and 22 compute). All 27,795 compiled for macOS with chain `450272bea827` (zero unresolved bindings and zero lost branches). The Mac pipeline prebuild built all 48,898 of 48,898 pairs with zero failures, and 1,558 of the 3,520 entries in the existing prewarm list matched (`1,554` render and `4` compute, zero failed).

On an Apple M6 running macOS 27.3 (Xcode 27.3), the 2.0.1 Mac development host booted cleanly to `Ver. 2.0.1`, completed first-run setup with touch and controller input, invited Halim to write `TblSaveData`, opened Dots and Boxes (`nro/NX_Release/gam034.nro`), and completed a player move and CPU turn. Steady gameplay ran at 60.0 fps (frame time p50 16.67 ms, p95 16.70–16.75 ms; GPU p50 2.60–3.37 ms) with zero `[RED]` lines. Final Mac app, iOS IPA, save reload, device and multiplayer checks remain open.
