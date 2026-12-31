# Wolfenstein: Youngblood (`01003BD00CAAE000`)

The [profile](game.tsv) registers Switch update 1.6 (`v393216`) over the base NSP. It uses id Tech 6 with Havok, Wwise, Bink 2 and NVN on Nintendo SDK 8.2.0. The host loads `main` and `sdk` with no game-specific code patches.

## Required bundled entitlement DLC

On Switch, `01003BD00CAAE000` is a shared base image whose edition is selected by Switch add-on content (`01003BD00CAAF001`–`004`, indices 1–4) checked in `idSessionLocalNX::CheckEntitlementLevel` (`nn::aoc::CountAddOnContent` / `ListAddOnContent`). Packing without the bundled entitlement DLC NSPs boots cleanly to the main menu, where the game shows the non-dismissible dialog `"Bundled add-on content missing, please re-download."` Supplying the bundled DLC NSPs alongside the base and update NSPs lets the packer extract `aoc/1.img`–`4.img` and unlocks the menu normally.

## Memory and graphics

The NPDM declares 12 MiB of system resource. Startup allocates a 4.66 GiB `StandardAllocator` address region at alias `+0.06 GiB` (the host caps it to 4.06 GiB on unentitled iOS layouts). The game sets NVN depth to near = 0 before presenting.

The 1.6 RomFS holds 53 IDCL v13 `.resources` and `.pack` archives using the standard `0x78`-byte header layout (directory pointer at `+0x58`, matching IDCL v12 standard rather than Motor's `0x88`-byte v13 layout). Four archives (`gameresources_nx.resources`, `patch_1_nx.resources`, `patch_3_nx.resources`, `patch_4_nx.resources`) contain 3,780 Oodle-compressed `renderProgResource` entries, yielding 6,627 distinct NVN shaders (3,011 vertex, 2,904 pixel, 465 compute and 247 geometry). All 6,627 Mac shader libraries (including all 247 geometry mesh libraries) compiled with zero failures and zero unresolved bindings, and pipeline prebuild built all 2,904 / 2,904 graphics pipeline bases.

## Frame rate

The profile keeps the game's native 30 fps target (`r_swapInterval` 2). Standing in the opening *Der Nachtfalter* hangar on an Apple M6 Mac (macOS 27.2.1, `DM_WINDOW=1 DM_AUDIO=1`, 1280×720), stock timing held **30.0 fps** cleanly (`frame time p50 33.32–33.34 ms`, `p95 33.77–33.83 ms`, `NVN submit+present p50 10.48–10.72 ms`, `GPU p50 13.34–13.64 ms`, `p95 14.37–14.52 ms`, resident 3.90 GB, GPU allocated 1.53 GB, 0 audio underruns).

Passing `+set r_swapInterval 1 +set com_adaptiveTickMaxHz 90` switches the swap interval to 1 and ran the intro/title at **60.0 fps** (`p50 16.67 ms`), and *Der Nachtfalter* gameplay at **42.2–47.2 fps** (`frame time p50 21.16–23.89 ms`, `GPU p50 10.50–12.93 ms`, `NVN submit+present p50 13.39–14.16 ms` across ~1,468 draws/frame and ~525 single-draw mesh runs/frame). Because gameplay did not hold 60 fps on M6, the profile leaves the native 30 fps cap active.

## Mac validation

On an Apple M6 Mac with macOS 27.2.1 and Xcode 27.2 (Metal compiler 32023.928), with DLC indices 1–4 supplied:

- Booted cleanly with zero `[RED]` lines through intro videos, photosensitivity warning, title screen (`PRESS +`), brightness calibration, Deluxe Edition unlock prompt, loadout setup, `HOST GAME` → `NOBODY (OFFLINE)` → `START GAME`, opening Bink and real-time catacombs cutscenes (`A` to skip), and into first-person gameplay in *Der Nachtfalter* (Paris 1980).
- Verified responsive movement, clean 3D rendering and HUD, audio playback (0 underruns on active streams), flat resident memory (~3.90 GB), and checkpoint save creation and reload (`PROFILE` / `PROFILE-SLOT-0`).
- Use `DM_FOCUS_KEEP=1` for scripted runs because id Tech suppresses input when the window loses focus.
- Final macOS `.app` and iOS `.ipa` packaging were skipped; iOS remains untested.

## Found on this game

- [Deferred inline updates reach geometry-stage mesh bindings](../../../docs/reference/rendering.md#deferred-inline-updates-reach-geometry-stage-mesh-bindings) — the original iPhone report traced smearing during movement to a stage-2 uniform update.
- [id Tech IDCL v13 shader archives](../../../docs/reference/shaders.md#id-tech-idcl-v13-shader-archives) — standard `0x78`-byte IDCL v13 header layout alongside Motor's `0x88`-byte v13 layout in `dm/gfx/tools/idcl.py`.
