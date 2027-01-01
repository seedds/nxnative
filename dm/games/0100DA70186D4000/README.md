# Pinball FX (`0100DA70186D4000`)

Switch update `1.7.0.0` (`v1507328`) over the base game (`v0`) uses Unreal Engine `4.27.2`, PhysX `3.4.0`, Nintendo SDK `14.3.0`, and NVN. The [profile](game.tsv) loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk` with no game-specific code patches.

## What it needs

- **Address space**: the NPDM declares 80 MiB of system resource (`sys_resource 0x5000000`, virtual address memory enabled). Unreal reserves a 62 GiB engine region (`main+0x114d330`) that the shared Unreal region rule fits inside the 4.375 GiB alias region (`mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`).
- **Near-zero depth (`depth_mode zero`)**: the game calls `nvnDeviceSetDepthMode` with near = 0; setting `depth_mode zero` matches offline pipeline preparation to runtime `main0_z` vertex entries so archived bases from `pso_manifest.tsv.gz` are reused at boot.
- **Native 60 fps**: the game runs at 1920 × 1080 with present interval 1 (`game` pacing) by default, so no `fps_target` or `present_interval` override is needed.

## Shaders

The base/update RomFS holds 11 encrypted UE 4.27 version 11 `.pak` files containing 9 LZ4-compressed shader code archives (`ShaderArchive-Global-SF_GLSL_SWITCH.ushaderbytecode` and 8 `ShaderArchive-PinballFX_Chunk*-SF_GLSL_SWITCH.ushaderbytecode`, 13,580 entries -> 10,693 unique shaders). Each add-on table DLC ships one or more encrypted `.pak` files containing its own `ShaderArchive-PinballFX_Chunk2xxx-SF_GLSL_SWITCH.ushaderbytecode` (44 archives, 29,140 entries -> 8,103 additional unique shaders across the 20 valid DLCs).

On 2026-12-19 with Xcode 27.3 (`27C47`), Apple Metal `32023.928` (`metalfe-32023.928.1`), and shader chain `83e32e466ca8`, `shader_split.py` found all 18,796 unique shaders (705 compute, 46 geometry, 16,306 pixel, 1,739 vertex; 17,242 game, 1,554 global) and `dmsh_build.py` compiled all 18,796 stages for Mac with zero failures, zero unresolved bindings, zero silent losses, 4,003 unbounded `c1` shaders, and 72,635 bounded uniform slots across 18,687 shaders (`cb_extent.tsv`). `pso_prebuild` prepared all 351 prewarm lines from `pso_manifest.tsv.gz` (plus 20 user lines, 0 failed), and the permanent-profile boot reused all 324 archived pipeline bases in 0.03 s.

## Found on this game

- [Unreal Engine DLC shader code archives](../../../docs/reference/shaders.md#unreal-engine-dlc-shader-code-archives): DLC table `.pak` files ship `ShaderArchive-*.ushaderbytecode` archives that `decode_ue_shaders` and `shader_split.py` previously omitted, leaving DLC-only materials unshaded (`[RED] shader ... is not in the shader map`).

## Mac controls

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and launch with the printed command. Press **A** at the title screen, accept the initial legal dialogs with the left stick and **A**, then select a table from **Home** or **Tables** (**L**/**R** switch tabs). In-table: **A** auto-launches the ball (right stick pulls manually), **ZL**/**ZR** control the left and right flippers, **Y** changes the camera, and **+** opens the pause menu. Set `DM_METAL_HUD=1` for the Metal performance HUD.

## Mac validation

- On 2026-12-19 on an Apple M6 (16 GB) with macOS 27.3 (`26C62`), Xcode 27.3 (`27C47`), and shader chain `83e32e466ca8`, the windowed Mac development host (1920 × 1080 swapchain in a 1280 × 720 window, audio and Metal HUD enabled) booted `1.7.0.0` (`v1507328`) with 20 valid DLCs reported (`{1..19, 21}`; DLC index 20 `0100DA70186D5014` in the local NSP set was damaged `[ERR]` and failed NCA hash verification, so it was excluded).
- **Base table play (`Wild West Rampage`, first-run save)**: booted through the title screen, accepted Terms & Conditions and Privacy Policy (atomic transactional save commit), entered the 3D PinHall, loaded **Wild West Rampage**, launched the ball into active flipper play in the 1 Minute Challenge, settled at 2,464–2,493 MB resident / ~1,500 MB GPU allocated across 9,000+ steady frames, reported zero `[RED]` lines and zero audio underruns across 96,000 callbacks, and exited cleanly on `SIGTERM`.
- **DLC table play (`Crypt of the NecroDancer Pinball`, `aoc12:`, permanent profile)**: reloaded the saved profile cleanly (skipping initial legal prompts and restoring the PinHall cabinet), reused all 324 archived pipeline bases in 0.03 s, mounted `aoc12:`, loaded and started Classic mode with all table geometry (including the previously unshaded gold wire ramp) rendered cleanly, settled at 3,303–3,310 MB resident / 1,786 MB GPU allocated across 3,000+ steady frames, reported zero `[RED]` lines and zero audio underruns across 50,000 callbacks, and exited cleanly on `SIGTERM` (0.217 s).

## Frame rate

Windowed Mac development host on Apple M6 (16 GB), macOS 27.3 (`26C62`), audio and Metal HUD enabled, rendering at 1920 × 1080 into a 1280 × 720 drawable (300-frame host timing windows):

| Scene | Game FPS | Frame time p50 / p95 | GPU p50 / p95 |
|---|---:|---:|---:|
| Title & legal dialogs (frames 601–1,800) | 60.0 | 16.65–16.69 / 17.27–17.45 ms | 1.55–1.57 / 1.65–1.66 ms |
| Main menu / PinHall (frames 4,501–5,700) | 59.8–60.0 | 16.65–16.71 / 17.27–17.59 ms | 2.26–2.28 / 2.37–2.39 ms |
| Wild West Rampage — active play (frames 31,501–35,100) | 59.2–60.0 | 16.61–16.71 / 18.10–18.64 ms | 3.42–3.58 / 3.74–4.50 ms |
| Crypt of the NecroDancer Pinball (`aoc12:`, permanent profile, frames 12,001–14,700) | 58.8–60.0 | 16.64–16.68 / 16.98–17.64 ms | 2.48–2.87 / 2.70–3.47 ms |

## Open

Other DLC tables beyond `aoc12:`, DLC index 20 (`0100DA70186D5014`, damaged `[ERR]` NSP in local set), online leaderboards/events (offline host), handheld/portrait mode, base-only (`v0`) play, and iOS remain untested. Final Mac app and iOS IPA builds were skipped.
