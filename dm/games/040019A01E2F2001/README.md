# Metroid Prime 4: Beyond – Nintendo Switch 2 Edition (`040019A01E2F2001`)

Program 1 of a two-program application (`010019A01E2F2000`), 1.1.0, SDK 19 built for the Switch 2 (`Ounce`), NVN2. Retro Studios' engine (RFRM forms, as in Metroid Prime Remastered). Modules `main`, `subsdk0` and `sdk`. Program 0 (`040019A01E2F2000`) holds `MaterialArchive.arc` and the `.pak` archives; this program's own RomFS holds the Switch 2 patches and the cinematics' Rouleau file. The upgrade add-on is index 1 (`010019A01E2F3001`). Build it from a NUP holding both programs with `--program 1`.

**Plays on the Mac** (Apple M4 Pro, 24 GB, macOS 27.3, 2026-12-10): gameplay and cinematics render, gameplay holds 60 fps, and cinematics run at 60 fps with the host's NDVE network. Needs the PRs below.

## What it needs

| Setting or change | Where | Why |
|---|---|---|
| `rfrm_chunk NVN2` | [`game.tsv`](game.tsv) | the MTRL forms hold both the Switch 1 `SNVN` programs and the Switch 2 `NVN2` ones; this program reads the second (`shader_split.py`, PR: Retro's NVN2 chunks and Rouleau files) |
| program 0's RomFS in the split | `build_ipa_from_nsp.py` (PR: lower programs' RomFS) | without it the split sees only this program's RomFS and the material programs are missing from the map |
| AL2P (Ampere `0x920`) | the translator (PR: AL2P) | 44,958 of the vertex shaders index their attributes with it; without it they fail to translate and their draws are dropped (`failed to load shader … cannot open`) |
| `ROUL` files | `shader_split.py` (same PR as `rfrm_chunk`) | `RouleauForCinematics-Nvn2[-Legacy]-vid_seq_2.dat` holds the cinematics' 12 shaders (an NDSR pack and 9 roulibr networks); without them the game logs `not in the shader map` at every cinematic and skips the dispatch |
| the RouleauForCinematics model | `nvn_ndve.inc` (PR: NDVE) | the cinematics' upscaling network as translated dispatches costs about 21 ms of GPU a frame (47 fps on an M4 Pro); the host's network brings them to 60 |
| `mem_reserve 0x270000000`, `app_pool 0x240000000` | `game.tsv` | the Switch 2's 9 GB pool; `main` sets a heap of at most the pool less 64 MB |
| `sys_resource 0x0` | `game.tsv` | the NPDM declares no system resource |

## Shaders

267,889 shaders from the split before the `ROUL` reader, 12 more with it; with AL2P all of them build for the Mac. The pipeline archive for `applegpu_g16s` is about 23.5 GB and took about 1 h 20 min to compile on an M4 Pro (160 batches).

## Known

- `NVN address lookup of an unknown name: nvnInstallGlobalDebugCallback` at boot: harmless.
