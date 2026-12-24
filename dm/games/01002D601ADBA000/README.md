# RAIDOU Remastered: The Mystery of the Soulless Army (`01002D601ADBA000`)

The [profile](game.tsv) registers Switch version `1.10` (base `v0` + update `v262144`; 9 DLC packages `01002D601ADBB001`–`009`). The game uses Unity 2022.3.47f1 IL2CPP, Nintendo SDK 18.3.2, NVN (`device API 55.15`), CRIWARE, and FMOD. `subsdk0` supplies `NintendoSDK_movie`, and both `subsdk0` and `sdk` share the exact build IDs of [Atelier Ryza: Ever Darkness & the Secret Hideout DX](../0100199023B2E000/README.md) and [DRAGON QUEST I & II HD-2D Remake](../0100D7C01F254000/README.md). The shared rewriter's SDK-wide function patches match the `sdk` AddressRegionManager node-area cut (`1 GB → 62 MB`) and 2 MiB large-region alignment automatically, and `main` needs no game-specific patches.

## Address space and shaders

The NPDM declares 16 MiB of system resource (virtual address memory) on the Switch's 3.21 GiB application pool (`app_pool 0xCD500000`), and Unity never sets a process heap. Without a cap, `StandardAllocator::Initialize` (returning to `main+0x9fedb0`) reserves 3.14 GiB at alias `+0.06 GB` (mapping 0.18 GiB in the 15-second startup check), and Unity's own virtual address regions (`main+0x1491b1c`) push alias reach to `+4.49 GB` at 15 seconds and `+5.26 GB` in the Kuzunoha Training Hall while total mapped memory peaks at `1.51 GB`. Setting `stdalloc_cap 0x40000000` (1 GiB) keeps the hardware application pool while reducing startup/opening alias reach to `+2.50 GB` (peaking at `1.26 GB` mapped through the opening cutscene and name entry) under the unentitled iPhone's 4.375 GiB alias layout (`DM_ALIAS_SIZE=0x118000000`, `mem_alias 0x118000000`, `mem_reserve 0x140000000`). Actual iOS operation and later-game memory headroom remain unverified.

`shader_split.py` extracts **18,606** shaders (`18,595` from Unity assets and `11` from `main`: `9,244` vertex, `9,248` pixel, `113` compute, `1` geometry). All 18,606 compiled cleanly for the Mac on chain `db333cfca3b9` with zero failures. Unity selects near = 0, so the profile sets `depth_mode zero`. Pipeline prebuild indexed **9,228** bases (`9,241` pairs, `13` left to draws, `0` failed), and the opening playtest recorded `139` prewarm entries in [`pso_manifest.tsv.gz`](pso_manifest.tsv.gz).

## Mac testing

Build the development host and Mac shaders with `scripts/build_ipa_from_nsp.py "<game folder>" -k <prod.keys> --platform mac`, then run its printed `dmhost` command. On a fresh save:

- Press **A** during the opening movie to skip to the title screen, confirm each enabled DLC notice with **A**, then press **A** at **PRESS ANY BUTTON** promptly (the title screen and main menu return to the attract movie after 20 seconds idle).
- Select **New Game**, choose **Private Eye** (or another difficulty), confirm the difficulty-change notice with **A**, move **Up** to **Yes** on **Begin with this difficulty?**, and press **A**.
- Confirm the disclaimer and Autosave notice with **A**, hold **X** to skip the opening cutscene, enter First Name and Last Name (via the native `nn::swkbd` dialog, or pass `DM_KBD=Raidou` for automated testing), press **Plus** (Finish), move **Up** to **Yes** on **Is this okay?** and press **A**, hold **X** to skip the post-naming cutscene, select **I'm ready.** in the Village Head dialogue, and press **B** to close the Basic Controls screen and move Raidou in the **Kuzunoha Training Hall**.

The windowed development host (`DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`) reached playable 3D movement in the Kuzunoha Training Hall cleanly with all 9 DLCs detected and `SaveData` written: zero `[RED]` lines, zero audio underruns across 1,554,000 stereo 48 kHz callbacks (6-channel guest `AudioOut` mixed to stereo), and zero runtime pipeline misses or shader compilations during standing gameplay. A follow-up boot with the permanent profile under `DM_ALIAS_SIZE=0x118000000` confirmed `stdalloc_cap 0x40000000` (`1.00 GB`) and loaded all 139 prewarm entries (`187` shaders, `128` render pipelines, `11` compute pipelines) in 620.2 ms with zero missing shader keys.

### Frame rate

Measured on an Apple M6 (16 GB, macOS 27.3, Xcode 27.3, chain `db333cfca3b9`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`). The game runs natively at 60 fps (`present interval 1`, `WindowCrop 0,0 1920x1080` on a `1920×1080` swapchain) with no frame-rate patch:

| Scene | Settled FPS | Frame time p50 / p95 | Submit+present p50 / p95 | GPU p50 / p95 | CPU / Energy |
|---|---:|---:|---:|---:|---:|
| Kuzunoha Training Hall (playable 3D) | 59.8–60.0 | 16.66–16.67 / 16.75–16.76 ms | 0.67–0.68 / 0.78–1.38 ms | 2.54–2.64 / 3.59–3.91 ms | 25–27%, 0.96–0.98 W |

In the Kuzunoha Training Hall, the Metal residency set held 729 MB across 352 allocations (process footprint 2,402–2,404 MiB).

Later gameplay (including combat and Tokyo exploration), `stdalloc_cap` headroom under extended play, and iPhone/iPad operation remain untested. The final Mac `.app` and iOS `.ipa` builds were skipped.
