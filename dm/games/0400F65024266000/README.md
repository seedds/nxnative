# Yakuza Kiwami (`0400F65024266000`)

The [profile](game.tsv) registers Switch 2 version `2.12` (`v0` base package from the `v196608` NUP). The game uses Ryu Ga Gotoku Studio's engine, Nintendo SDK `20.5.14` (Ounce), NVN2, and CRIWARE. `subsdk0` supplies `NintendoSDK_movie`, and both `subsdk0` and `sdk` share the exact build IDs of [Yakuza 0 Director's Cut](../0400BBB020FF0000/README.md). The RomFS registers one minigame NRO (`1` NRO, `2.8 MB`), which the build collects and rewrites automatically. The shared rewriter and host run `main`, `subsdk0`, and `sdk` with no game-specific patches.

## Address space and shaders

The NPDM declares 64 MiB of system resource on the Switch 2's 9 GiB application pool (`app_pool 0x240000000`), and the game maps its own virtual address regions directly. At boot it reserves 1.00 GiB at alias `+0.06 GiB` (`main+0xb8104`), 0.52 GiB at alias `+1.06 GiB` (`main+0x6da00`), and 32.00 GiB at alias `+1.59 GiB` (`main+0x6ddf8`); surrounding regions reach alias `+33.65 GiB`, with up to `4.50 GiB` mapped simultaneously during opening gameplay. The profile configures a 36 GiB alias region (`mem_alias 0x900000000`, `mem_reserve 0x928000000`) and 256 MiB stack (`mem_stack 0x10000000`), matching [Yakuza 0 Director's Cut](../0400BBB020FF0000/README.md). iOS virtual address space compatibility remains unverified.

`shader_split.py` extracts **2,332** shader stages (`2,267` from `data` PARC archives and `65` from `main`: `1,149` vertex, `1,173` pixel, `9` geometry, `1` compute), `535` graphics variation pairs, and `9` vertex–geometry pairs. All 2,332 stages compiled for the Mac on chain `db333cfca3b9` with zero failures, and pipeline prebuild indexed all `535` graphics pipeline bases using `depth_mode zero` (matching the near = 0 depth mode selected at boot). The opening playtest recorded `312` render pipeline entries in [`pso_manifest.tsv.gz`](pso_manifest.tsv.gz).

## Mac playtest

On 2026-12-24, a windowed development run (`DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1 DM_ALIAS_SIZE=0x900000000 DM_STACK_SIZE=0x10000000`) on an Apple M6 (16 GB, macOS 27.3, Xcode 27.3 build 27C47, chain `db333cfca3b9`) reached playable Chapter 1 in Kamurocho from a fresh save:

- Confirm English text language with **A**, press **A** on the title screen, select **NEW GAME** (**A**) on **NORMAL** (**A**), and wait past the disclaimer (or press **+**) to enter Tenkaichi Street (**Follow Shinji**).
- Verified responsive movement and puddle reflections on Tenkaichi Street, crisp UI and subtitles, attract movie playback, and clean shutdown (`SIGTERM`, exit `0`).
- Zero `[RED]` lines and zero missing shaders across the entire run (`139,500+` frames). Audio ran 6-channel guest `AudioOut` mixed to stereo at 48 kHz across `466,000` callbacks with 2 underruns (`5.0 ms` zero-padded) in one callback window (`446,000`) and zero underruns during the standing street sample.

### Frame rate

The game creates a native `1920 × 1080` swapchain with present interval `1` (no frame-rate patch needed). Measured standing in Kamurocho (Chapter 1, Tenkaichi Street, 1,500 frames: `127,501`–`129,000`, five consecutive 300-frame windows):

| Scene | Settled FPS | Frame time p50 / p95 / p99 | Submit+present p50 / p95 | GPU p50 / p95 | CPU / Energy |
|---|---:|---:|---:|---:|---:|
| Kamurocho (Tenkaichi Street, 1920 × 1080) | 60.0 | 16.65–16.68 / 16.91–16.95 / 17.03–17.09 ms | 1.69–1.83 / 1.94–2.18 ms | 6.79–6.96 / 10.24–11.74 ms | 64–68%, 1.24–1.49 W |

The display link delivered 300 presents per 300 ticks across every window in the standing sample (0 empty ticks added, 0 frames dropped by merging). Resident memory stabilized at `2,570 MB` with `780 MB` GPU allocated (`747 MB` residency set).

Combat, later chapters, minigames (including the RomFS NRO), save reload, and iPhone/iPad remain untested. Final Mac `.app` and iOS `.ipa` builds were skipped.

## Running on the Mac

Run the [build script](../../../scripts/build_ipa_from_nsp.py) on the NUP folder with `--platform mac`, then launch the `dmhost` command it prints. On the keyboard, press **J** for **A**, **Return** for **+**, and **WASD** for the left stick.
