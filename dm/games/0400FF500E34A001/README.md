# Xenoblade Chronicles: Definitive Edition – Nintendo Switch 2 Edition (`0400FF500E34A001`)

Program ID `0400FF500E34A001`, display version 2.0.0 (`v0`), SDK 21.4.4 built for the Switch 2 (`Ounce`),
Monolith's engine, NVN2 with DLSS. Modules: `main`, `subsdk0` and `subsdk3` (two builds of the SDK's
movie module), `sdk`; `subsdk1` (`NintendoSDK_DLSS`) and `subsdk2` (the C library) are shipped but
`main` imports nothing from them the host does not supply. The `sdk` and `subsdk0` are
[Star Fox](../0400E88025B1A000/README.md)'s builds. The Switch 1 game is
[its own profile](../0100FF500E34A000/README.md).

## Current status

Mac gameplay tested (2026-11-17, Apple M6, macOS 27.0.1, a Mac app from
`scripts/build_ipa_from_nsp.py --platform mac-app`): title screen and menu, New Game, the
prologue's real-time cutscenes and the Sword Valley battle as Dunban through its tutorials,
targeting, Monado arts and the first Mechon M63 defeated, with sound. About 12 minutes from
launch with no `[RED]` line and no crash. The title screen and the battle run at 60 fps
(frame time p50 16.62 ms); the cutscenes at about 29 fps (p50 35 ms), which looks like the
game's own cap (not checked). Memory was flat through the battle: 3.4 GB resident, 2.9 GB on
the GPU. Further story progression, saving and reloading, and the iPhone remain open; no IPA
has been built.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `romfs_marker dummy.bin` | [`game.tsv`](game.tsv) | the Switch 2 program's own RomFS holds one 5-byte file, `dummy.bin`. The game reads its data from the Switch 1 program's RomFS (index 0) and the upgrade add-on (`0100FF500E34B001`), which the NSP script packs beside it ([A Switch 2 Edition NUP](../../../docs/reference/packing.md#a-switch-2-edition-nup-stops-at-2-base-packages-or-is-not-a-base-title-id)). The provisional profile guessed `sound/jp.pck`, a file of the Switch 1 program's RomFS |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x6000000` | `game.tsv` | the NPDM declares 96 MB of system resource (`sys_resource 0x6000000`), so virtual address memory is on, and `main` never sets a heap. `nninitStartup` reserves a 60 GB address region (returning to `main+0x969a64`), as [Xenoblade Chronicles X](../0100453019AA8000/README.md)'s does; on Mac the host's [Switch 2 layout](../../../docs/reference/memory.md#the-macs-alias-region-is-the-switchs-64-gb) supplies the 128 GB alias region. The pool is the Switch 2's 9 GB, and Switch 2 enforces Horizon's physical-pool limit (`mem_map_limit`) by default, stopping the engine's capacity probe at +8.25 GB below the 9 GB pool |
| `pad_layout full` | `game.tsv` | a 3D game, as the Switch 1 profile |

There is no game-specific patch and no rewriter cut. The SDK takes the existing
function-matched `AddressRegionManager` cut (`rewrite_sdk.log`).

## Files

- A NUP container of the Switch 2 Edition 2.0.0: the Switch 2 program (this profile, 0.07 GB),
  the Switch 1 program with the game data and the upgrade add-on (20 GB).
- The merged RomFS: 18,530 files, 13.61 GB, Monolith's loose HCPS / XBC1 / DRSM containers
  as on Switch 1 ([Monolith containers](../../../docs/reference/shaders.md#monolith-arh1-xbc1-and-hcpsslct-shader-containers)),
  and 18 `DMPA` model packages (`/chr/obj/oj*.wimdo`) with plain HCPS programs, the same
  files in the Switch 1 program and the add-on.

## Shaders

16,971 in `shader_map.tsv`: 11,417 pixel, 5,518 vertex, 33 compute, 3 geometry;
by source 8,933 map, 4,332 character, 2,826 `monolib`, 874 effect and 6 from `main`. All of them
translate; a Mac build takes 1 min 33 s on the M6. The split leaves out 6 control sections in
`main` (`@0xa0e928` to `@0xa0ed38`, 0xd0 apart) with no code area it can find; none was asked
for through the first battle.

Before `DMPA` was read the split found 16,506, and New Game logged 14 `is not in the shader map`
keys and `program has no vertex shader`. `DM_NVN_SHDUMP` showed all 14 code areas uncompressed in
the add-on's `oj300001.wimdo` and `oj300021.wimdo`. Resolved by the general fix in the split.

## Driving it on the Mac

The Mac app's first launch after each pack spends about 70 s in macOS's launch check before
the launcher writes anything; the log is `~/Library/Logs/nxnative/0400FF500E34A001.log`. Headless:
`<app>/Contents/MacOS/nxnative --no-launcher` with `DM_CTL=<file>`. The title screen is up
about 30 s after the host starts. Then `A` (the Switch 2 Edition's "News Update"), `A` (to the
menu), `A` (New Game). The prologue's cutscenes run about 6 minutes to "Battle Introduction 1"
with no input. In battle, `R` targets, the D-pad picks an art and `A` uses it (not `B`), and `A`
closes each tutorial page, of which several come up in the first fight.

A `shot` during the cutscenes was written several seconds late: the host's present runs far
less often than the game's frames there (an `on-screen` line counted 269 of 300 frames
dropped, 268 discarded), while the battle showed none dropped. Not looked into.

## Found on this game

- [Monolith containers](../../../docs/reference/shaders.md#monolith-arh1-xbc1-and-hcpsslct-shader-containers):
  `DMPA` model packages hold the only copy of 14 shaders the prologue draws with.
- [An acquired image comes back once the present after it has run](../../../docs/reference/frame-rate.md#an-acquired-image-comes-back-once-the-present-after-it-has-run):
  two-image swapchain CPU-GPU race on alternating per-frame constants caused flat-colour frames and NaN exposure.
- [MetalFX temporal scaler async initialization aborts and dynamic-resolution texture switches](../../../docs/reference/rendering.md#metalfx-temporal-scaler-async-initialization-aborts-and-dynamic-resolution-texture-switches):
  synchronous scaler init avoids the M2 Pro async ANE swap abort and descriptor-keyed caching removes ~88 ms dynamic-resolution stalls.
- [An upscaler's colour read from its code](../../../docs/reference/rendering.md#an-upscalers-colour-read-from-its-code):
  `f809de4b7aab2c96` (no-curve NDSR variant, `RGBA8Unorm` → `RGBA8Unorm`, 1920x1080 → 3840x2160 docked) drawn by MetalFX as `UP_COLOR_SAME` ([PR #3399](https://github.com/seedds/nxnative/pull/3399), M2 Pro: GPU 24 → 14.2 ms, 25 → 16.62 ms locked 60 fps).
- [Cube filter chains drawn face by face, level by level](../../../docs/reference/rendering.md#cube-filter-chains-drawn-face-by-face-level-by-level):
  the X menu's character-card lighting chains (six 6-layer × 6-level 64x64 arrays, 36 one-draw passes each) never regrouped while the frame's occlusion queries were open; lifting the refusal lets the menu hold 60 fps docked (M5, 54.42 → 59.94 fps, GPU p50 16.30 → 12.81 ms, passes 466 → 286 a frame) and drops field passes from 167 to 107 ([PR #3640](https://github.com/seedds/nxnative/pull/3640)).
- [Projections through a computed clip w](../../../docs/reference/rendering.md#projections-through-a-computed-clip-w):
  the map decals (`ps_map.bin`) divide by a clip w they compute, so their G-buffer samples were not read from the tile; Colony 9's field
  ended about 220 passes a frame for them (462 passes, 35.6 fps at 2560x1440 on the M6), 142 passes and 60 fps after. The regression route
  (`smoke.tsv`) now loads a Colony 9 save from `<NSP folder>/0400FF500E34A001-work/smoke-save` so checks reach the field.

## Open

- iPhone: the 60 GB address region does not fit the iPhone's alias region. Xenoblade
  Chronicles X shrinks the same reservation with build-bound cuts; this build has none.
- A `pso_manifest.tsv` has not been recorded.
- Story past the first battle, saving and reloading.
- The 6 control sections in `main` the split leaves out.
- The cutscenes' discarded presents (above).
- The Switch 1 profile's `shader_map.tsv` was made before `DMPA` was read: the same 18 files
  hold shaders it does not list.
