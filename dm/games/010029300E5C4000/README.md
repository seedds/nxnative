# The Stanley Parable: Ultra Deluxe (`010029300E5C4000`)

Update 1.10 (`v458752`) over the base game (`v0`), Nintendo SDK 13.3.2, Unity 2019.4.33f1 IL2CPP with FMOD on NVN. The [game profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. A headless Mac boot reaches `nnMain` and the language-selection screen at 60 fps; no playthrough has been made.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `depth_mode zero` | [`game.tsv`](game.tsv) | the heap check boot showed the game calls `nvnDeviceSetDepthMode` with near = 0, so the offline pipeline bases use that vertex entry |
| `sys_resource 0x1000000` | [`game.tsv`](game.tsv) | the NPDM declares 16 MiB of system resource: virtual address memory, so the game uses address regions rather than a heap at startup |
| 5 GB block: `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | [`game.tsv`](game.tsv) | the survey's layout (the same one The Sokoban and Subnautica use). **Not measured**: the heap check saw no heap request in 28 s. See [Memory](#memory) |
| `shader_groups /Data/=data` | [`game.tsv`](game.tsv) | every shader lives under `Data/`: Unity `Shader` objects in the UnityFS bundles and 11 GLSLC outputs in `main` |
| no `patches.py` | — | no cuts, observation gates or stubs are needed for `main`, `subsdk0` or `sdk`; the shared rewriter and host run the registered builds as they are |

## Memory

- The NPDM declares 16 MiB of system resource. `nninitStartup` gives StandardAllocator 3.14 GB at alias +0.06 GB through `nn::mem::StandardAllocator::Initialize`, returning to `main+0x216220`: 1.18 GB mapped, opened up to +3.14 GB.
- In its first 15 s in `nnMain` the game's regions reached alias **+3.71 GB**, within the profile's 4.375 GiB alias region. What it takes later in play is not measured here.
- The heap check ran 28 s and saw **no heap request**, so `mem_reserve` / `mem_alias` are still the survey's values, not a measured split. A wrong split would surface as an allocation failure in `nnMain`; none appeared across 5,400 frames.

## Files and shaders

- RomFS: 883 files + 8 directories, 1,651,318,789 bytes; 419 UnityFS bundles (1.10 GB) and one FMOD bank.
- The split found **78,496** stages (compute 20, geometry 3, pixel 35,292, vertex 43,181) in the UnityFS bundles and `main`. All 78,496 compiled on the Mac (`shaders 78496: ok 78496`), `lost without failing: nothing`.
- `c1_guard` reports **21** shaders not proven bounded; they take the full-c1 path through `c1_full.tsv`. `cb_extent.tsv` covers 76,681 shaders. Both name chain `b-d593a9e54a01` and inputs `a00984ea5971`, so the host accepts them.

## Frame rate

- The game's own pacing: **60.0 fps** in every `power up` sample of the longest headless run (17 samples, frames 600 to 5,400), and in the registered-profile boot's five samples (frames 600 to 1,800).
- 30 draws per frame at 600 and **35** from 1,200 on. The long run's last 300 frames: p50 16.50 ms, p95 19.59 ms. No frame-rate patch or profile override.

## Mac testing

- The registered profile's headless boot reached `>>> nnMain`, ran to frame 1,800 at 60.0 fps, drew 35 times a frame and logged **0 `[RED]`** lines. The earlier provisional build ran the same way to frame 5,400.
- The screenshot at frame 900 on a fresh save is the game's "Please choose a Screen and Subtitle Language." screen, 1920×1080, 313,607 bytes, sha256 `e23f94f01bd9f3fdca8ad7338ae90fd3be87fba9d9d2e9ee079bef7877d1c46d` — byte-identical to the provisional build's frame.
- Only that screen was reached. No menu input, language confirmation or gameplay was exercised.

## Open

- No full playthrough: the language-selection screen is the only scene reached.
- The heap / alias split is unmeasured (no heap request in the 28 s check); it is carried from the survey.
- 21 shaders are not proven bounded and use the full-c1 path.
- iOS is untested and no IPA has been built.
