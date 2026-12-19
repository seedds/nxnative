# Clubhouse Games: 51 Worldwide Classics (`010047700D540000`)

Switch base version 1.0.0 (`v0`) uses NintendoWare Bezel Engine 1.44.0, Nintendo SDK 9.3.1 and NVN. The host loads `main`, `subsdk0` (GLSLC), `subsdk1` (NintendoSDK_movie) and `sdk`. One NRR registers the 55 NROs in `nro/NX_Release`, which the standard loader and rewriter handle. [NRO loading](../../../docs/reference/services.md#nnro-and-its-port)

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
- **Resolved.** Local Play opened outside a room searched for lobbies, then showed error 2162-0001: every `nn::ldn` call answered `0x2a2`. It now gets the console's "wireless communication off" Result, `0x2ECB`, which the game checks for. [Local wireless with wireless communication off](../../../docs/reference/services.md#local-wireless-with-wireless-communication-off)
- **Resolved.** Pixel shaders `1b21987d06be98ad` and `3e566bc6dda7706b` from `System.nx.bea` lost the `BRX` at `0x2938`. Both load their three destinations from `c[1]` starting at byte `0x24`. The unsigned minimum bounds the index with `R51 = 2` and the value at `c[9][0x12c]`. [Maxwell jump tables bounded by a register](../../../docs/reference/shaders.md#maxwell-jump-tables-bounded-by-a-register)
- **Resolved.** The second game of one iPad app run started with no save: `[RED] fs mount save data accountslot0: save … is in use by another process`, because the first game's save lock stayed held by its dormant image. [A session's end gives back the save store locks](../../../docs/reference/services.md#a-sessions-end-gives-back-the-save-store-locks)

All 27,697 shaders compiled for macOS and iOS with chain `5a6428b1823c`. The two recovered branches pass SPIR-V validation, and the final build reports zero unresolved bindings.

## Mac playtest

Press L+R at the title screen, then tap **Single System** and **1 Player**. Tap the first dialogue in the center, then use A to continue through figurine setup. On the first Game Guides globe, move the left stick up to center Halim, press A to look at the guide, and press X to invite him. The game writes `TblSaveData` when the guide is invited. Reopening that save goes straight to the games list after selecting **1 Player**.

On an Apple M6 running macOS 27.2.1, the final host restored this save, entered Mancala, skipped the skit with X, and loaded `gam045.nro` after tapping **Play**. A tap on the leftmost player pit moved the stones and the CPU played its turn. The last 300 frames had a median frame time of 16.67 ms and a 95th percentile of 16.69 ms. The run exited cleanly with zero `[RED]` lines. Device and multiplayer checks remain open.

## Update 2.0.1

The supplied update (`v393216`) failed the RomFS table integrity check. The SHA-256 of `7363f4442ac76eedb809af25a4a18c43.nca` starts with `2d825850231c6bb2a0c75cf9ae27d56b`. All four NCAs in the base package matched their names. A clean copy of the update is needed to validate 2.0.1.
