# Super Mario Galaxy 2 (Switch 2) (`0400FD8022DAA000`)

Nintendo distributes this Switch 2 build as a [free update](https://www.nintendo.com/us/gaming-systems/switch-2/transfer-guide/games-with-free-updates/), not a separate Nintendo Switch 2 Edition.

The [profile](game.tsv) registers display version `1.4.0` (`v393216`, `2.58 GB` NUP, update-only container holding the full game). Like the Switch 1 release ([0100FD8022DAA000](../0100FD8022DAA000/README.md)), it runs on NERD's Hagi Wii layer (statically recompiled PowerPC code in `main` over **Vulkan** with SPIR-V generated at run time), rebuilt on Nintendo SDK `20.5.16` (Ounce). Only `main` and `sdk` are loaded; `subsdk0`–`subsdk2` (GLSLC, `NintendoSDK_OpenGL`, `NintendoSDK_Vulkan`) are replaced by the host's Vulkan layer.

## What it needs

| Setting | Where | Why |
|---|---|---|
| Node area cut 1 GB → 62 MB | `dm/tools/sdk_patches.py` (`MATCH_CUTS`, matched automatically at `sdk+0x14df18`, `sdk+0x14dfa4`) | keeps the SDK's address-region node area compact for `StandardAllocator::Initialize` |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x800000` | [`game.tsv`](game.tsv) | NPDM declares 8 MB of system resource on the 9 GB Switch 2 application pool; `main` sets no heap (its memory is its 2.8 GB bss) and reserves 384 MB at alias `+64 MB` (`main+0x656140`) |
| `op_mode handheld` | `game.tsv` | the Wii pointer (star bits, menus, file select) is the touch screen in handheld mode; docked uses Joy-Con gyro. Switch 2 handheld renders at native `1920×1080` |
| `pad_layout full` | `game.tsv` | 3D gamepad layout |
| `modules main sdk` | `game.tsv` | `subsdk0`–`subsdk2` (GLSLC, OpenGL, Vulkan) are replaced by the host's Vulkan layer |
| `vk_capture.tsv` | profile | keys of all 3,797 SPIR-V modules Hagi generates at run time (identical keys to Switch 1 `1.4.0`), captured on the Mac by `scripts/build_ipa_from_nsp.py` |

No game-specific rewriter cuts or host workarounds are needed.

## Memory

- `main`'s bss is `2,803.4 MB`; NPDM system resource is `8 MB`; no `SetHeapSize`.
- Address region check: `StandardAllocator::Initialize` reserves `0.38 GB` (`0x18000000`) at alias `+0.06 GB` (`main+0x656140`), reaching alias `+0.44 GB` within the `4.375 GB` alias region.
- Physical footprint on the Mac (`Mac18,5` / Apple M6, first storybook stage): `1,981 MB` (`1.93 GiB`; `1,121 MB` graphics = `841 MB` unmapped graphics + `280 MB` IOAccelerator, `288.0 MB` Vulkan buffer memory).

## Shaders

- `3,797` SPIR-V modules captured at boot in 22 s (all 3,797 keys match Switch 1 `0100FD8022DAA000` `1.4.0`).
- `dm/gfx/tools/vk_shaders.py` translates all `3,797` shaders cleanly into `vk_shaders.metallib` for macOS with `0` skipped — including the 2 GX point/line geometry shaders (`f9c78c4522a97cf9`, `fab1fcd581c6fa1f`) lowered to Metal mesh shaders ([Vulkan geometry shaders lowered to Metal mesh shaders](../../../docs/reference/shaders.md#vulkan-geometry-shaders-lowered-to-metal-mesh-shaders)).
- `romfs_marker` is `hagi.config` (`6,763` RomFS files, `2.58 GB`).

## Mac verification

- Tested in the Mac development host (`scripts/build_ipa_from_nsp.py --platform mac`) on `Mac18,5` (Apple M6, `macOS 27.3`, Xcode `27.3` / `metalfe-32023.928.1`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, fresh save, `op_mode handheld`).
- Booted cleanly at native `1920×1080` (unclipped File Select and new-save dialogs via [Switch 2 Vulkan surface is smaller than the VI layer](../../../docs/reference/rendering.md#switch-2-vulkan-surface-is-smaller-than-the-vi-layer)) through the title screen, File Select, Mario icon selection, Regular Mode, File 1 preview, opening storybook cutscenes, and walking/jumping in the first playable storybook stage (`75,900+` frames on initial port + `22,200+` frames with translated geometry shaders, `5,930` Vulkan pipelines, `0` skipped draws, `5` atomic save commits, `0` `[RED]` lines).
- Stereo 48 kHz audio (`audio #0`, 240 frames) completed `254,000` device callbacks with `0` underruns (`0.0 ms` zero-padded).

## Frame rate

Paces natively at 60 fps on the host display link (`DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1` on `Mac18,5` / Apple M6, `macOS 27.3`):

| Scene | Resolution | Window | Average FPS | Display-link tick mean | Present GPU p50 / p95 |
|---|---|---|---:|---:|---:|
| Title, file select, opening storybook, and first playable stage (handheld) | `1920×1080` | 300 presents / 300 60 Hz ticks steady (`75,901` total presents, `0` dropped by merging) | 60.0 | 16.61 ms | 0.217 / 0.474–0.477 ms |

## Rendering

- **Resolved: character materials washed out to white in the lower-left screen quadrant (`x < 0, y < 0`)** on Apple M6 (pale right iris and bright terminators across the File 1 Mario save icon, and washed-out Mario and Toads in the first storybook stage). Uninitialized `GXLightObj::lightDir` slots hold 64-bit guest pointers (`0x00000070…`, fp32 denormals + near-`FLT_MIN`), which `fast::normalize` turned into `(+inf, +inf, +inf)` on Apple Silicon, dropping `L2` rim-light attenuation from `1` to `0` (`Color0.w: 255 → 140`) whenever `ldir` had three positive components. Fixed generally via `precise::normalize` and `-fmetal-math-mode=relaxed` on macOS offline Vulkan/GL builds ([Subnormal and near-zero normalize inputs produce Inf in Metal](../../../docs/reference/shaders.md#subnormal-and-near-zero-normalize-inputs-produce-inf-in-metal)); re-verified clean on both the rotating Mario icon and Stage 1 gameplay at 60.0 fps (`p50 0.175–0.178 ms`, `p95 0.220–0.242 ms`).

## Driving it on the Mac

Build the Mac development host and Vulkan shaders with `scripts/build_ipa_from_nsp.py <game folder> --platform mac`, then run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). Press `A` at the title screen, tap File 1 (`T0.268x0.579`), confirm (`T0.641x0.778`), pick an icon (Mario: `T0.128x0.426`, OK: `T0.641x0.778`), choose Regular Mode (`T0.659x0.366`), tap Start (`T0.8125x0.889`), and press `A` through the opening storybook pages.

## Found on this game

- [Vulkan geometry shaders lowered to Metal mesh shaders](../../../docs/reference/shaders.md#vulkan-geometry-shaders-lowered-to-metal-mesh-shaders) (`vk_geom.py`, `vk_shaders.py`, `hle_vk.m`): translates both GX point and line geometry shaders (`f9c78c4522a97cf9`, `fab1fcd581c6fa1f`) cleanly into Metal mesh pipelines with zero `[RED]` lines.
- [Subnormal and near-zero normalize inputs produce Inf in Metal](../../../docs/reference/shaders.md#subnormal-and-near-zero-normalize-inputs-produce-inf-in-metal) (`vk_shaders.py`, `vk_spirv.cpp`, `gl_shaders.py`): rewrites `fast::normalize(` to `precise::normalize(` and compiles macOS offline Vulkan/GL libraries with `-fmetal-math-mode=relaxed`, fixing washed-out lower-left character lighting on Apple Silicon.

## Open

- Extended gameplay beyond the first storybook stage, docked mode (`DM_OPMODE=1`) verification in this port pass, final Mac `.app` and iOS `.ipa` builds, and iOS device runs remain unverified.
