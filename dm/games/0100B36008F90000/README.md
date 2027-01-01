# INAZUMA ELEVEN: Victory Road (`0100B36008F90000`)

Update `v1376256` displays version `7.3.0` over the base package (`v0`), with two licence-only DLCs (`0100B36008F91001`, `0100B36008F91002`). The game uses Level-5's engine, Nintendo SDK `20.5.15` (`nnSdk-20_5_15-Release`), NVN, CRIWARE (936 `.cpk` packs totaling 28.8 GB and `.usm` movies), and Epic Online Services / KITT (`nro/EOSSDK-Switch-Shipping.nro` and four `kitt*` NROs registered by `.nrr` files). The [profile](game.tsv) loads `main`, `subsdk0` (`NintendoSDK_movie`), and `sdk` with no game-specific code patches.

## Memory

The NPDM declares 16 MiB of system resource (`sys_resource 0x1000000`, virtual address memory). The shared [SDK address-region node-area cut](../../../docs/reference/memory.md#the-sdks-address-region-node-area) matches `sdk` automatically.

The game reserves three alias address regions:

- `StandardAllocator::Initialize(nullptr, 32.00 GB)` at startup (`main+0x4a6d34`),
- a `0.75 GB` region at `main+0x4ad07c`, and
- a second `StandardAllocator::Initialize(nullptr, 0.50 GB)` at `main+0x51ca24` after language setup.

The 15-second address-region check only observes the first two regions and would cap the first allocator to `3.28 GB`, leaving ~`0.28 GB` inside unentitled iOS's `4.375 GB` alias region (`0x118000000`) and causing `main+0x51ca24` to abort in `nn::mem::StandardAllocator::Initialize` (`sdk+0x137654`). Setting `stdalloc_cap 0xb8000000` (`2.875 GB`) fits all three regions up to alias `+4.20 GB` (`192 MiB` spare) inside `DM_ALIAS_SIZE=0x118000000`, with mapped memory peaking at `2.50 GB` of the `3.21 GB` application pool.

## Shaders

The game stores its compiled stages inside two CRI CPK archives in Level-5's [`NNDXDHSC`](../../../docs/reference/shaders.md#level-5-nndxdhsc-shader-files) format: 2,043 Switch 1 NVN stages under `data/nx/shader/1.00.41/` (`230e5e3af34f86e91f2673d1230645d6.cpk`, 1,450 unique keys) and 2,042 Switch 2 NVN2 stages under `data/ounce/shader/1.00.41/` (`b969c42e4921ff619ebe5fd1de62adfb.cpk`, 1,449 unique keys), beside 28 NDSR stages in `ba74609ac22f91f7d506ab2d1a12d490.cpk` and 13 GLSLC stages in the KITT NROs.

All **2,940** unique stages (1,413 vertex, 1,417 pixel, 72 compute, 38 geometry) extract and compile cleanly for the Mac development host with shader chain `d0cbcd9c004e` (`0` failures, `0` lost accesses, `0` undecoded bindings). The game calls `nvnDeviceSetDepthMode` with `near = 0`, recorded as `depth_mode zero`. The community prewarm seed list (`pso_manifest.tsv.gz`, 1,733 lines covering 420 unique shader keys) matches 100% of its keys and prebuilds 1,713 render pipelines (1,485 bases) and 7 compute pipelines with `0` failures in 12.1 s.

## Frame rate

The game sets `nvnWindowSetPresentInterval(2)` from `main+0x4a204c`, targeting native **30 fps**.

## Mac testing

Tested on an Apple M4 Pro MacBook Pro running macOS 27.2.1 (`26B131`) with Xcode 27.2 (`27B52`) at `1920×1080` (`DM_WINDOW=1 DM_METAL_HUD=1 DM_AUDIO=1`):

- **Fresh-save boot (`play3`, default Mac alias, 110 s / 3,000+ frames):** Booted cleanly through `NOW LOADING...`, Language Settings (`English`), transactional save commit (`save commit #2`), confirm-button prompt, opening logos, animated 3D Title Screen (`ver.7.3.0`), Avatar prompt, and 3D Avatar Editor. Zero `[RED]` diagnostics and **0 audio underruns** across 20,000 callbacks.
- **Unentitled iOS alias check (`play5`, `DM_ALIAS_SIZE=0x118000000`, `stdalloc_cap 0xb8000000`, 115 s / 3,300+ frames):** Booted from existing save through Title Screen and interactive 3D Avatar Editor (switching avatar styles `01 Boyish` / `02 Girly`). All three alias regions fit (`+0.06` to `+4.20 GB` of `4.38 GB`), with `2.50 GB` mapped of the `3.21 GB` pool, flat memory in the Avatar Editor (`3,333 MB` resident, `1,158 MB` GPU allocated), **zero `[RED]` diagnostics**, and **0 audio underruns** across 22,000 callbacks.
- **Frame rate:** Locked native **30.0 fps** across menus, Title Screen, and 3D Avatar Editor (`frame time p50 33.30–33.46 ms`, `NVN submit+present p50 0.23–1.00 ms`, `GPU p50 1.33–7.27 ms`).

## Running on the Mac

Run [`scripts/build_ipa_from_nsp.py`](../../../scripts/build_ipa_from_nsp.py) with `--platform mac` on the NSP folder, then start the printed launch command with `DM_WINDOW=1 DM_METAL_HUD=1 DM_AUDIO=1`. On a fresh save, move down three times to `OK` on Language Settings and press `A`, then press `A` on the confirm-button notice and Title Screen.

## Found on this game

- [Level-5 NNDXDHSC shader files](../../../docs/reference/shaders.md#level-5-nndxdhsc-shader-files) (`dm/gfx/tools/shader_split.py`).

## Open

- Main Menu modes, Story Mode exploration, live soccer matches, multiplayer/EOS features, the base package alone (`v0`), final Mac app and iOS IPA builds, and on-device iOS testing remain untested.
