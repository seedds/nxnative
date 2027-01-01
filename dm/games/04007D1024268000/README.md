# Yakuza Kiwami 2 (`04007D1024268000`)

The [profile](game.tsv) registers Switch 2 version `2.13` (`v0` base package from the `v262144` NUP). The game uses Ryu Ga Gotoku Studio's Dragon Engine, Nintendo SDK `20.5.14` (Ounce), NVN2, DLSS (handled by MetalFX's temporal scaler), and CRIWARE. `subsdk2` supplies `NintendoSDK_movie`, and both `subsdk2` and `sdk` share the exact build IDs of [Yakuza 0 Director's Cut](../0400BBB020FF0000/README.md) and [Yakuza Kiwami (Switch 2)](../0400F65024266000/README.md). `subsdk0` and `subsdk1` are not loaded (the host supplies libc). The RomFS registers three minigame NROs (`4.0 MB` total: `omg-pxd-noz-retail.nro`, `toylets-noz-retail.nro`, `vf2-pxd-noz-retail.nro`), which the build collects and rewrites automatically. The shared rewriter and host run `main`, `subsdk2`, `sdk`, and all three NROs with no game-specific patches.

## Address space and shaders

The NPDM declares 64 MiB of system resource on the Switch 2's 9 GiB application pool (`app_pool 0x240000000`), and the game maps its virtual address regions directly. At boot it reserves 1.00 GiB at alias `+0.06 GiB` through `nn::mem::StandardAllocator::Initialize` (`main+0x1829794`), 56.00 GiB at alias `+1.06 GiB` (`main+0x17d4258`), and 32.00 GiB at alias `+57.07 GiB` (`main+0x17d4258`), reaching alias `+89.17 GiB` in its first 15 seconds. On macOS the host automatically uses the 128 GiB Switch 2 alias floor, so no alias override is needed; iOS virtual address space compatibility remains unverified.

`shader_split.py` extracts **1,838** shader stages (`1,656` from `data` PARC archives, `112` from `m2ftg`, and `70` from `main`: `433` vertex, `1,016` pixel, `59` geometry, `330` compute), `572` graphics variation pairs (`+ 171` single-stage covers), and `65` vertex–geometry pairs. All 1,838 stages compiled for the Mac on chain `75a951a8fad8` with zero failures, using `depth_mode zero` (matching the near = 0 depth mode selected at boot). [`pso_manifest.tsv.gz`](pso_manifest.tsv.gz) merges the prior inbox seed list with the opening playtest captures for `289` unique pipeline entries (`243` render, `46` compute).

## Mac playtest

On 2026-12-31, a windowed development run (`DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`) on an Apple M6 (16 GB, macOS 27.3.1, Xcode 27.3 build 27C47, chain `75a951a8fad8`) reached playable Chapter 1 (**Visit the Graves**) from a fresh save:

- Confirm English text language with **A**, advance past the splash logos, select **NEW GAME** (**A**) on **NORMAL** (**A**), confirm brightness (**A**) and the autosave notice (**A**), skip the prologue cutscenes (**+**, **A**, **Left**, **A**), and advance Kiryu and Haruka's cemetery dialogue with **A** to reach playable Chapter 1 (**Visit the Graves**).
- Verified sharp 3D Dragon Engine rendering across prologue cutscenes (lighting, fire particles, smoke, depth of field) and playable cemetery gameplay, responsive left-stick movement and right-stick camera rotation, crisp UI and minimap, zero missing shaders across `24,900+` frames, and clean shutdown (`SIGTERM`, exit `0`).
- Audio ran 6-channel guest `AudioOut` mixed to stereo at 48 kHz across `168,000` callbacks with **0 underruns** (`0.0 ms` zero-padded).

### Frame rate

The game creates a `1920 × 1080` swapchain with DLSS temporal upscaling from `1280 × 720` (handled by MetalFX's temporal scaler) and ships with Dragon Engine's native `uint32_t` FPS mode global (`main+0x1e07680` in `2.13`) initialized to `4` (30 fps, present interval `2` at `main+0x182f6ac`). Overriding `DM_PRESENT_INTERVAL=display` alone runs at double speed because the engine clamps `dt` up to `33,333,333 ns` in mode `4`. Instead, `fps_target 60` uses the structural [Dragon Engine FPS mode locator](../../../docs/reference/frame-rate.md#dragon-engines-native-fps-mode-global-dragon_fps_mode) (`DRAGON_FPS_MODE`, `engine`/`structural`) to switch the global to `3` (60 fps: native present interval `1`, `16,666,666 ns` minimum/fixed `dt`, pipelined present path) while preserving `DM_FPS_TARGET=30` (`4`).

Measured standing in Chapter 1 (cemetery, **Visit the Graves**, 1,500 frames each across five consecutive 300-frame windows on Apple M6 16 GB, macOS 27.3.1, Xcode 27.3 build 27C47):

| Mode / Scene | Settled FPS | Frame time p50 / p95 / p99 | Submit+present p50 / p95 | GPU p50 / p95 | CPU / Energy |
|---|---:|---:|---:|---:|---:|
| Stock 30 fps (`DM_FPS_TARGET=0`, frames `22,801`–`24,300`, chain `75a951a8fad8`) | 30.0 | 33.37–33.39 / 33.82–33.89 / 34.08–34.35 ms | 4.22–4.43 / 5.02–5.11 ms | 9.45–9.93 / 13.00–13.56 ms | 49–52%, 0.31–0.35 W |
| Native 60 fps (`fps_target 60`, baseline, frames `6,601`–`8,100`, chain `dae97bef2523`) | 59.6–60.0 | 16.67 / 16.91–18.42 / 17.80–19.72 ms | 2.03–2.35 / 2.64–3.31 ms | 8.55–9.21 / 9.64–10.16 ms | 67–74%, 1.13–1.46 W |
| Native 60 fps (`fps_target 60`, post-optimization, frames `4,200`–`4,500`, chain `dae97bef2523`) | 60.0 | 16.66 / 16.84–16.87 / 17.09–17.24 ms | 1.79 / 2.54 ms | 7.97–8.01 / 8.94–8.99 ms | 111 passes, 93/316 MB att. |

A paired 2.0-second straight walk (`LUp~2.0`) from the same Chapter 1 autosave spawn landed on the exact same paving-stone seam at 30 fps and native 60 fps (confirming 1.00× real-time speed), and `DM_FPS_TARGET=30` kept native 30 fps pacing (`33.33 ms` p50). In the 60 fps run, resident memory stabilized at `2,682 MB` with `939 MB` GPU allocated (`26,000` audio callbacks, `0` underruns, zero missing shaders).

### Known notes and remaining validation

- **Known `[RED]` lines (no visible defect observed):**
  - `nvnCommandBufferSetFloatBlendClamp 1` logged once ([Float blend clamp](../../../docs/reference/nvn-objects.md#float-blend-clamp-nvncommandbuffersetfloatblendclamp), Metal platform limit).
  - Six Dragon Engine compute shaders (`cs_dof_taa_lp` `9bd8922f62d3b6dc`, `cs_cinedof_taa_q3` `b69b85dae6e347a9`, `cs_particle_vs_b_lx` `77e939b6dbda3bbb`, `cs_particle_vs_m_lx` `3bbb3eaf602c640d`, `cs_particle_vs_b_lt` `443c6422873364d7`, `cs_particle_vs_m_lt` `faad5f3b03150ca2`) issue Ampere `TLD.MS` sample-0 fetches (`texture2d_ms<float>`) on slots 129, 130, or 131 while the game binds regular 1-sample `NVN_TEXTURE_TARGET_2D` textures in DLSS/TAA mode, logging `texture type mismatch ... declares slot ... as Metal type 4, texture ID ... is type 2 ...; bound as is` once per shader/slot. Depth of field and particles rendered without visible artifacts in the tested scenes.
- Kamurocho street exploration, combat, later chapters, minigames (including the three RomFS NROs), and iPhone/iPad remain untested. Final Mac `.app` and iOS `.ipa` builds were skipped.

## Running on the Mac

Run the [build script](../../../scripts/build_ipa_from_nsp.py) on the NUP folder with `--platform mac`, then launch the `dmhost` command it prints. On the keyboard, press **J** for **A**, **Return** for **+**, and **WASD** for the left stick.

## Found on this game

- [Dragon Engine's native FPS mode global (`DRAGON_FPS_MODE`)](../../../docs/reference/frame-rate.md#dragon-engines-native-fps-mode-global-dragon_fps_mode).
- [Lazy `OP_CLEAR_TEX` folding, deferred unused target switches, 3-vertex strip load elision, and replay hot-path overhead](../../../docs/reference/frame-rate.md#lazy-op_clear_tex-folding-deferred-unused-target-switches-3-vertex-strip-load-elision-and-replay-hot-path-overhead).
