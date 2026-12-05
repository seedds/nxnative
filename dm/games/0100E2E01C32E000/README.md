# MLB® The Show™ 24 (`0100E2E01C32E000`)

Update 1.0.21 (`v1310720`) over the base game (`0100E2E01C32E000`, licence-only DLC `0100E2E01C32F...`), SDK 17.5.0. San Diego Studio's engine on NVN. Code modules: `main` (build `e6b38d0aebf5f76cfe510f7b7e10f7de`: 25.0 MB text / 4.8 MB ro / 7.3 MB data / 36.0 MB bss) and `sdk` (`nnSdk`, build `849bbf194a39b4092420bfebf4e97323`: 5.9 MB text / 4.8 MB ro / 0.4 MB data / 0.8 MB bss). Renders internally at `1440x810` (`MainRenderFrameBuffer` `R8G8B8A8_UNORM`, `mip0size` `4665600` bytes; `MainRenderDepthBuffer` `DEPTH`, swap chain 3 textures at interval 1) presented to `1920x1080` docked and 60 fps.

## What it needs

| Setting / HLE | Where | Why |
|---|---|---|
| `fps_target 60` | [`game.tsv`](game.tsv) | exposes the 30/60 fps toggle (`DM_FPS_TARGET`) in `launcher.json`; the game natively requests present interval 1 |
| `depth_mode zero` | [`game.tsv`](game.tsv) | matches `nvnDeviceSetDepthMode(near=0)` at boot |
| `pad_layout full` | [`game.tsv`](game.tsv) | dual-stick + D-pad controller layout |
| `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0`, `mem_used 0x5c00000` | [`game.tsv`](game.tsv) | 4 GB address block with `IsVirtualAddressMemoryEnabled` false (`sys_resource 0x0`) and rewritten-module floor |
| `romfs_marker PS4/ANIMATION/MLBSCENECORE.XBN`, `zip_store` | [`game.tsv`](game.tsv) | `DMROMFS1` archive (`75,375` files, `34.59 GB`) and uncompressed media/shader asset suffixes |
| Packed 10:10:10:2 integer vertex formats (`0x3E`, `0x6A`, `0x6B`, `0x6C`) | `dm/gfx/nvn/nvn_mtl.m`, `dm/gfx/tools/dmsh_pull.metal` | converts non-normalized `RGB10A2` integer / int-to-float vertex attributes (`vconv_10a2` and GPU pulling) |
| `NVN_REFL_MAXARG 2048` | `dm/gfx/nvn/nvn_refl.h` | supports shaders binding two 301-entry `c2` handle+sampler arrays alongside scalar/border bindings (up to `max_aid = 1222`) |
| `nn::audio::ContainsAudioOutBuffer`, `GetAudioOut*` fallback, `nn::ec::ShopServiceAccessor`, `nn::oe::GetServerEnvironmentType` | `dm/host/hle_audio.c`, `hle_misc.c`, `hle_oe.c` | audio buffer status queries, `nnSdk`-matching guest `au_info` fallback when queried before `OpenAudioOut` finishes, and offline shop/environment stubs |

## Frame rate

- Native 60 fps: `main+0x4f5f9c` calls `nvnWindowBuilderSetPresentInterval(window, 1)`.
- `fps_target 60` in [`game.tsv`](game.tsv) exposes `DM_FPS_TARGET` (`30=30 fps,60=60 fps`) in `launcher.json` via `fps_present_cap()` in `dm/gfx/nvn/hle_nvn.c`.
- Runs at full 1.0x simulation speed at both 60 fps and `DM_FPS_TARGET=30`.

## Rendering, shaders, and media

- **Shaders:** `1,869/1,869` shaders compile with 0 failures across shader groups `/NSW/=nsw /AND/=and /CROSS/=cross /PS4/=ps4 /FLUX/=flux /FRONTEND/=frontend /BOOT/=boot` (`.fxbnvn`).
- **Alpha test & IBL cubemap / crowd storage sharing:** Relies on upstream typed-output fixed-function alpha test (`SetAlphaRef`), `img_fit` 2D mip view adaptation for compute `texture2d_array` crowd culling, and `tex_alias_key` `CUBEMAP` <-> `2D_ARRAY` (`128x128x6` `RG11B10F`) shared storage for shaded 3D players.
- **Audio & cutscenes:** `.bik`/`.bk2` Bink movies (`CROSS/MOVIES`, 257 files; `.bik` 208, `.bk2` 529 total) and `.xvag`/`.bnk` audio (`NSW/AUDIO`, 880 files) using `nn::audio` (`ContainsAudioOutBuffer` checked in `t_audio.c`) and `nn::codec` (`HardwareOpusDecoder`), verified at 48 kHz CoreAudio (`0 underruns`).
- **Smoke route:** [`smoke.tsv`](smoke.tsv) boots from the post-setup `run` save into Globe Life Field (`ARI @ TEX`).

## Stadium Creator (Switch build limitation)

Forensic analysis of Switch retail `main` (`e6b38d0aebf5f76cfe510f7b7e10f7de`) and `RomFS.img` shows Stadium Creator was stripped at build time on Nintendo Switch:

1. `FRONTEND.NSW` hides the `Stadium Creator` entry via `BranchOnPlatform` (`main+0x449c44`, returning `3` for Switch). Patching it to PS5 (`0`) exposes the button, which pushes UIScreen `0x9c5d7078` (`"CRAS"`).
2. UIScreen `0x9c5d7078` is absent from `FRONTEND.NSW` (253 screens), `FRONTEND.PS4` (253 screens), and `GAME.NSW` (64 screens), so `PushScreen` finds `NULL` (`0x77be34`) and falls back immediately to `[TitleLoadingScreen->GameModesMain (0)]`. (`GAME.NSW` retains only editor overlay stubs `[17] SC_StadiumProperties` and `[18] sc_Inventory`.)
3. `main` contains zero calls to `SetGameOption(0, 9)` (`0x15d43dc`), `ViewCreateAStadium` allocation (`[x19, #0x3a8]`) is omitted from `GameUI::Init()` (`0xd758c8..0xd75940`), and Switch RomFS omits `Audio/CRAS_EDITOR_PROPS_BIOMES.bnk`, `Audio/CRAS_PROPS_BIOMES.bnk`, `Audio/GameMenu_CRAS.bnk`, and `PS5/STADIUMS/CRAS/MSDFs/ifMSDF_*.dds`.
4. `StadiumSelect` (`0xb0fa18`) also gates Created Stadiums behind an active online UGC session (`[x0, #0x201] & 8`).

The profile therefore keeps `main` free of binary cuts (`patches.py` is omitted).
