# RAIDOU Remastered: The Mystery of the Soulless Army (`04003FB022F4E000`)

The [profile](game.tsv) registers Switch 2 version `1.11` (`v0` base package from the `v262144` NUP). The game uses Unity 6000.0.28f1 IL2CPP, Nintendo SDK 19.3.7 (Ounce), NVN2 (`device API 231.16`), CRIWARE, and FMOD. `subsdk0` supplies `NintendoSDK_movie`, and both `subsdk0` and `sdk` share the exact build IDs of [Bravely Default Flying Fairy HD Remaster](../0400DC401FCE6000/README.md). The shared rewriter and host handle `main`, `subsdk0`, and `sdk` with no game-specific patches.

## Address space and shaders

Unity allocates virtual address regions directly and does not set a heap. The NPDM declares 16 MiB of system resource on the Switch 2's 9 GiB application pool. The 15-second startup address-region check reached alias `+2.10 GB`, and opening gameplay in the Kuzunoha Training Hall peaked at alias `+2.76 GB` (`2.00 GB` mapped simultaneously), leaving headroom within the default 4.375 GiB alias layout (`mem_alias 0x118000000`, `mem_reserve 0x140000000`). Actual iOS address space and later-game memory headroom remain unverified.

`shader_split.py` extracts **21,124** shaders (`21,113` from Unity assets and `11` from `main`: `10,479` vertex, `10,483` pixel, `161` compute, `1` geometry). All 21,124 compiled cleanly for the Mac on chain `704fe5a1b6bd` with zero failures. Unity selects near = 0, so the profile sets `depth_mode zero`. Pipeline prebuild indexed **8,146** bases into the archive, and the opening playtest recorded `144` prewarm entries in [`pso_manifest.tsv.gz`](pso_manifest.tsv.gz).

## Mac testing

Build the development host and Mac shaders with `scripts/build_ipa_from_nsp.py "<game folder>" --platform mac`, then run its printed `dmhost` command. On a fresh save:

- Press **A** during the opening movie to skip to **PRESS ANY BUTTON**, then press **A** promptly (the title screen and main menu return to the attract movie after 20 seconds idle).
- Select **New Game**, choose **Private Eye** (or another difficulty), move **Up** to **Yes** and press **A**.
- Confirm the disclaimer and Autosave notice with **A**, hold **X** to skip the opening cutscene, enter First Name and Last Name (via the native `nn::swkbd` dialog, or pass `DM_KBD=Raidou` for automated testing), confirm **Exit** and **Is this okay?**, advance/fast-forward (`X`) the Village Head dialogue (choose **I'm ready.**), and press **B** to close the Basic Controls screen and move Raidou in the **Kuzunoha Training Hall**.

The windowed development host (`DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`) reached playable 3D movement in the Kuzunoha Training Hall cleanly: zero `[RED]` lines, zero audio underruns across 444,000 stereo 48 kHz callbacks (6-channel guest `AudioOut` mixed to stereo), and zero runtime pipeline misses or shader compilations during standing gameplay.

### Frame rate

Measured on an Apple M6 (16 GB, macOS 27.3, Xcode 27.3, chain `704fe5a1b6bd`, `DM_WINDOW=1 DM_AUDIO=1 DM_METAL_HUD=1`). The game requests a `1920×1080` crop (`WindowCrop 0,0 1920x1080` on a `3840×2160` swapchain, present interval `1`) displayed in a `1280×720` Mac window:

| Scene | Settled FPS | Frame time p50 / p95 | Submit+present p50 / p95 | GPU p50 / p95 | CPU / Energy |
|---|---:|---:|---:|---:|---:|
| Kuzunoha Training Hall (playable 3D) | 60.0 | 16.67 / 17.00–17.03 ms | 1.90–2.15 / 2.65–2.74 ms | 5.83–5.95 / 8.60–8.76 ms | 76–82%, 0.43–0.51 W |

In the Kuzunoha Training Hall, the Metal residency set held 1,082 MB across 323 allocations.

Later gameplay (including combat and Tokyo exploration) and iPhone/iPad operation remain untested. The final Mac `.app` and iOS `.ipa` builds were skipped.
