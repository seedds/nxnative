# Super Mario Party Jamboree – Nintendo Switch 2 Edition + Jamboree TV (`0400965017338001`)

Jamboree TV: program 1 of the Nintendo Switch 2 Edition of [Super Mario Party Jamboree](../0100965017338000/README.md), packed with it (`program_of`). Build 2.3.0 (`v0`), SDK 20.5.8 built for the Switch 2 (`Ounce`), NVN2, NintendoWare Bezel Engine. Modules `main`, `subsdk0` to `subsdk3` and `sdk`; `subsdk4` (`dlss.nss`) and `subsdk5` (`raytracing.nss`) are in the ExeFS, but no module imports from them.

The game starts in program 0, the Edition's own build of the Switch 1 program (`0100965017338000` 2.3.0, `main a48358d0…`), whose title screen offers Jamboree and Jamboree TV. It starts this program with `oe::ExecuteProgram(1)`; with the launch parameter `sh00` this program shows an extra boot screen first (`boot::Scene::GameFlow`, `bq::UiBootModule::IsShurikenL`). Every way out of Jamboree TV (the menu's way back to the title, the staff roll, the `sh00` exit, accepting a friend's invitation) calls `ExecuteProgram(0, "", 0)` (`boot.nro`, `menu_w00.nro`, `sh00.nro`). This program's own RomFS is 114 files (the `Ounce` NROs, `.nrr`, `boot.nbinit`, `aoc0.timestamp`) over program 0's; it loads NROs from `nro/Ounce_Release/` only. The Jamboree TV add-on `0100965017339001` carries the Switch 2 layouts, menus and ray-tracing shaders. Packed alone (`--program 1`) it starts in Jamboree TV and its way back ends the game.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `mem_reserve 0x280000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0` | [`game.tsv`](game.tsv) | see [Memory](#memory) |
| `depth_mode zero` | `game.tsv` | the game sets near = 0 before the first pipelines are made |
| `nn::oe::IsTensorRtSupported` | the host (`hle_oe.c`) | a null call at `sdk+0x51882c` early in the boot: [Whether TensorRT is supported](../../../docs/reference/services.md#whether-tensorrt-is-supported) |
| the GameChat local camera zoom and member audio stream calls | the host (`hle_misc.c`) | a null call at `sdk+0x639208` at boot: [GameChat queries from the title screen (SDK 21)](../../../docs/reference/services.md#gamechat-queries-from-the-title-screen-sdk-21) |
| the ray-tracing library | the shader build (`RayTracingHitContext.cs`, `dmsh_rt_build.py`) | the game aborts on `shader-group handle requires an initialized RT program and output` without it: [A closest-hit shader that hands on its acceleration structure address carry](../../../docs/reference/shaders.md#a-closest-hit-shader-that-hands-on-its-acceleration-structure-address-carry), [Ray-tracing modules from multiple RTCore builds](../../../docs/reference/shaders.md#ray-tracing-modules-from-multiple-rtcore-builds) |

## Memory

- The NPDM declares 16 MB of system resource. With it, the game takes its virtual-address path: malloc's `StandardAllocator` asks for a 2 GB region and Bezel's for 56 GB, and with that region capped at 1 GB (the provisional profile's `stdalloc_cap`) Vfx2's `System::Initialize` runs out of memory, leaving a null that crashes at `main+0x6f40c8`.
- With `sys_resource 0` the game takes its plain-heap path, as in the Switch 1 profile, and sets a heap of the pool less what is used.
- The Switch 1 pool (`app_pool 0xCD500000`, a 3.14 GB heap) is too small: as the Jamboree TV menu (`menu_w00.nro`) loads, the game reads 4 MB into a null buffer (`[RED] fs ReadFile into 0x0+0x400000 failed`) and aborts at `main+0x7c39c0`. The Switch 2's 9 GB pool gives an 8.94 GB heap, and the game goes on.

## Files

- Packed with program 0 from a NUP or a KaiDump of the cartridge holding both programs, and the add-on `0100965017339001` at v196608 (7.4 GB) as DLC: [A Switch 2 Edition whose game starts in its Switch 1 program boots into its Switch 2 mode](../../../docs/reference/packing.md#a-switch-2-edition-whose-game-starts-in-its-switch-1-program-boots-into-its-switch-2-mode). The NUPs found first held only this program, its RomFS already merged with an older program 0's (1,651 files: 23 the cartridge has are missing, among them `flow~boot_w.nx.bea`, and 122 differ in size), and the add-on; packed from them the app started in Jamboree TV.
- Shaders: 49,527 built, plus the ray-tracing libraries. The add-on's 12 ray-tracing modules come from two RTCore builds (the three `_sdk20` visibility-buffer modules and nine others), so the build makes one library for each and the host loads the one a program's modules belong to.

## Tested and open

- M4 Pro (Mac16,8, macOS 27.3, 2026-12-12): headless from a fresh save, 6,600 frames through the Jamboree TV and map menus at 60 fps, no crash. The user played it in a window into a board. Packed with program 0 from the cartridge's files, the user played from the Edition's title screen into Jamboree and Jamboree TV and back.
- Red lines: `stage 0 cb7 has no uniform buffer bound` (shader `cdf8a55caccd8c6c_b`, frame 69) and `sampler ID 4095 not registered`, once each; nothing visibly missing.
- Open: 2.4.0 (v524288). Its `main` looks up the loading screen's GameChat text panes `x_text_sab_00` / `x_text_sab_01` in the add-on's `flow/boot/layout.lyt` (`boot_loading_share_00_w`) and aborts at `main+0x3ce834` when they are missing. No data we had has them: not the program's RomFS, not the add-on at v196608 nor an earlier build of it, not the Switch 1 game's 2.4.0 update. No 2.4.0 dump of the cartridge's two programs was at hand. Past that, the Jamboree TV menu's layout misses a part (`main+0x713430`).
- Open: minigames and online play beyond a board, the camera, a prewarm list, an IPA.
