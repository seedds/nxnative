# Minecraft: Nintendo Switch 2 Edition (`04008A90274EC000`)

The [profile](game.tsv) registers update `v262144` (title-screen version `v26.60`, `851 MB` update-only NUP holding `13,232` RomFS files / `1.08 GB`, `2` RomFS NROs, and `154` RenderDragon material binaries). The game runs on RenderDragon (bgfx / Vulkan 1.3 with Vibrant Visuals enabled by default) and FMOD on Nintendo SDK `20.5.14` (Ounce / Switch 2). The Mac host loads `main` and `sdk` (plus the two RomFS NROs on demand) and supplies Vulkan in place of `subsdk0`.

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | RenderDragon resolves `vkGetInstanceProcAddr` through `nn::ro::LookupSymbol` and calls Vulkan 1.3 functions supplied by the host in place of `subsdk0` (`NintendoSDK_Vulkan`). |
| `mem_reserve 0x1C0000000`, `mem_alias 0x198000000`, `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x1000000` | The NPDM declares `16 MiB` of system resource on the Switch 2's `9 GiB` pool; RenderDragon maps its own alias regions and never sets a heap. Live 3D Vibrant Visuals world gameplay reached alias `+5.04 GiB` (`0.75 GiB` mapped at once), so the alias region is sized to `6.375 GiB` (`0x198000000`) for headroom. |
| `romfs_marker resource_packs/vanilla/__brarchive/font/smooth.brarchive` | Identifies the `13,232`-file Minecraft RomFS. |
| `zip_store .bin:.dat:.fsb:.hdr:.ldb:.nro:.ogg:.otf:.png:.metallib` | Stores already-packed RenderDragon materials, FMOD banks, audio, NROs, and Metal shader libraries without recompression. |

No game-specific rewriter cuts or host workarounds are needed.

## Found on this game

- [Vulkan 1.3 dynamic rendering, synchronization2, and copy_commands2](../../../docs/reference/rendering.md#vulkan-13-dynamic-rendering-synchronization2-and-copy_commands2) (plus core aliases for extended dynamic state and push descriptors, and 1:1 combined depth-stencil blits).
- [RenderDragon's unsigned integer vertex inputs](../../../docs/reference/rendering.md#renderdragons-unsigned-bone-indices) (`a_texcoord4` scalar `int` supplied as `VK_FORMAT_R16G16_UINT` across 102 PBR/Vibrant Visuals vertex shaders in 13 materials).

## Mac verification

- Tested in the Mac development host (`scripts/build_ipa_from_nsp.py --platform mac`) on an Apple M4 Pro (`48 GB`, `macOS 27.3`, Xcode `27.3` / `metalfe-32023.928.1`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`).
- `vk_shaders.py` translated all `1,828` Vulkan shaders cleanly (`0` failures) in `56 s`, repairing `186` `a_indices` and `102` `a_texcoord4` scalar integer vertex inputs.
- Booted cleanly at `2560×1440` (docked Switch 2 tier) through the first-run screen-reader prompt, title screen (`v26.60`), game mode / difficulty / 3D character selection, Microsoft sign-in dismissal, world creation, save reload (`My World`), and live 3D Vibrant Visuals gameplay (terrain chunks, PBR lighting/shadows, volumetric fog, clouds, reflective water with underwater flora, camera panning, and movement) with `0` skipped draws, `0` skipped dispatches, `0` game `[RED]` lines, and atomic save commits working across runs.
- Stereo 48 kHz audio (`audio #0` via `OpenAudioOut OutputStream`, `240` frames) ran with `0` underruns (`0.0 ms` zero-padded) across `10,000` device callbacks.
- Resident memory settled flat at `3,240 MiB` (`1,256 MiB` Metal GPU allocated, `810 MiB` guest resident, `0.75 GiB` mapped at once in the alias region, `+5.04 GiB` alias peak) and verified inside `DM_ALIAS_SIZE=0x198000000`.

## Frame rate

The game paces natively at `60.0 fps` on the host display link (`2560×1440`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`, Apple M4 Pro, `macOS 27.3`):

| Scene | Resolution | Average FPS | Draws / frame |
|---|---|---:|---:|
| Title screen & Play menu (`v26.60`) | `2560×1440` | `60.0` (`59.95–59.99`) | `33–59` |
| World load / initial chunk streaming | `2560×1440` | `55.3–56.3` | `70–1,475` |
| Live 3D Vibrant Visuals world (standing, camera pan, walking) | `2560×1440` | `60.0` (`59.94–60.12`) | `2,302–2,369` |

## Driving it on the Mac

Build the Mac development host and shaders with `scripts/build_ipa_from_nsp.py "<game folder>" --platform mac`, then run the printed `dmhost` command (`DM_WINDOW=1 DM_AUDIO=1`). Dismiss the first-run screen-reader prompt (`Up`, `A`), press `A` on **Get started** / **Play**, use the left stick (`LDown`) and `A` to confirm character selection and open or create a world, and press `B` to dismiss the Microsoft sign-in prompt on subsequent launches. Use **WASD** for movement and **Shift+arrow keys** for the right stick, or use a controller.

## Open

- Extended gameplay (Nether/End dimensions, combat, crafting, split-screen multiplayer), online/Microsoft account services, final Mac `.app` and iOS `.ipa` builds, and iOS device testing remain unverified.
