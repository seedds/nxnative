# Overcooked! 2 – Nintendo Switch 2 Edition (`04006FD0080B2001`)

The [profile](game.tsv) registers display version 1.0.19. The supplied NUP is labelled `v1245184` and contains a base record (`v0`, 9.68 GB) plus add-on index 6 (`01006FD0080B3006`, licence only, no content). The game uses Unity 6000.0.46f1 IL2CPP, FMOD, Nintendo SDK 20.5.14 (Ounce), and NVN2 API 231.30. See the [original Switch edition](../01006FD0080B2000/README.md) for its separate profile.

## What it needs

| Setting | Why |
|---|---|
| `modules main sdk` | This Switch 2 SDK includes `NintendoSDK_movie`; there is no separate movie module. |
| `sys_resource 0x1000000`, `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0x240000000` | The NPDM requests 16 MiB of system resource for virtual address memory. Unity maps its own regions inside the 9 GiB Switch 2 application pool. The Mac startup check reached +3.28 GB in the alias region during the first 15 s of `nnMain`, and the opening kitchen reached +4.01 GB (3.01 GB mapped in the application pool), within the profile's 4.375 GiB alias region. |
| `depth_mode zero` | The game sets NVN2's near depth to zero; the offline pipeline bases match that entry point. |
| `romfs_marker Data/resources.assets.resS`, `shader_groups /Data/=data` | Identifies the Unity RomFS (6,636 files, 9.63 GB, including 3,305 UnityFS archives) and groups shader sources under `Data/`. |

The shared SDK function match reduces the [address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area) from 1 GB to 62 MB (`sdk+0x14df18`, `sdk+0x14dfa4`). No game-specific rewriter cuts or host workarounds are needed.

## Mac verification

- Tested in the Mac development host (`scripts/build_ipa_from_nsp.py --platform mac`) on an Apple M6 (macOS 27.3, Xcode 27.3, 1280×720 window drawable, 3840×2160 game output, Metal HUD enabled, fresh save, `DM_LANG=en-GB`).
- The opening VP8 movie (1920×1080, 30 fps) decoded cleanly and reached the title screen. Pressing L+R passed the title screen, A confirmed the screen bounds and EULA, holding A skipped the Play With Friends prompt, and Story → New Game → Slot 01 played the Necronomnomicon intro into the opening kitchen.
- Left-stick movement and A moved the active chef to the lettuce crate and picked up a lettuce, advancing the tutorial prompt.
- Stereo 48 kHz polling AudioOut (`nn::audio::OpenAudioOut`) ran with zero underruns across steady-state callbacks after startup. Add-on index 6 was reported, mounted, and unmounted cleanly. Resident memory stayed flat at 3,772–3,773 MB (1,958 MB GPU allocated) across steady-state kitchen frames. No `[RED]` diagnostics or missing shaders occurred.

## Frame rate

Unlike the original Switch release (which runs at present interval 2), the Switch 2 Edition requests present interval 1 (60 Hz) natively and needs no frame-rate override.

Standing still in the opening kitchen on the Apple M6 with the window visible and no screenshot capture during the window, the host recorded **1,200 frames in 20 seconds (60.00 fps)** at 3840×2160:

| Metric | p50 | p95 | p99 | max |
|---|---:|---:|---:|---:|
| Frame time (`@frame_ms`) | 16.67 ms | 16.75 ms | 16.79 ms | 17.29 ms |
| GPU time (`@gpu_ms`) | 5.08 ms | 5.91 ms | 6.16 ms | 7.15 ms |

Zero frames were dropped or merged by the display link during the sample window.

## Files and shaders

- The splitter found 110,221 shader stages (55,070 vertex, 55,074 pixel, 68 compute, 9 geometry), 54,519 shader pairs, and 9 geometry pairs (including 11 GLSLC outputs in `main`).
- All 110,221 compiled cleanly for Mac on chain `61b12039b76a` (profile inputs `ea4edf20693a`), and the offline Metal 4 pipeline archive opened 29 base files (7,585 indexed pipelines).

## Open

- Later kitchens, cooking orders, save reload, multiplayer, and DLC play.
- Final Mac `.app` and iOS IPA builds were skipped; iPhone and iPad gameplay remain untested.
