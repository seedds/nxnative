# FEZ (`01008D900B984000`)

The [profile](game.tsv) registers Switch update 1.0.2 (`v131072`) over the base game. FEZ uses MonoGame, Nintendo SDK 10.4.1 and NVN 53.313.

## Profile and shaders

- The host loads `main` and `sdk`. The NPDM declares zero system resource. The game's 2.63 GiB heap request fits in the 2.75 GiB heap region. The rewriter applied the existing SDK address-region rules and made no FEZ-specific cuts.
- The standard shader split found 120 distinct stages in `Content/Effects_NVN/*.nxef` and two more in `Content/Effects/SpriteEffect.xnb`. All 51 vertex and 71 pixel shaders compiled for the Mac on chain `25b5449adec0`, with every resource binding decoded. [MonoGame version 5 effects](../../../docs/reference/shaders.md#mgfx-version-5-effects-monogame-30)
- FEZ selects near-zero depth. The Mac prebuild used that mode and successfully built all 35 render pipelines recorded from startup through the opening village. [Prewarm list](pso_manifest.tsv.gz)

## Mac gameplay

From a fresh save, press **A** at the title, select the first empty slot, then choose **Start New Game**. In Gomez’s house, move right from the bed to the doorway and press **Up** to enter the village. The test reached the mailbox tutorial, produced non-silent audio and wrote `SaveSlot0`. The host exited cleanly with no `[RED]` lines.

## Frame rate

FEZ requested one present per 60 Hz tick. On an Apple M4 Pro with macOS 27.2.1, the game rendered at 1280 × 720 in a 2560 × 1440 drawable. The Metal HUD was enabled. Rates below count frames that reached the screen during the indicated gameplay samples.

| Scene | Sample | Frames displayed | Average FPS | Median / p95 display interval |
|---|---:|---:|---:|---:|
| Standing at the door in Gomez’s house | 10 s | 594 | 59.4 | 16.67 / 16.67 ms |
| Outside in the opening village | 30 s | 1,795 | 59.8 | 16.67 / 16.67 ms |

The longest display intervals in those samples were 116.7 ms indoors and 100.0 ms outdoors. In both cases the host logged a 52 ms save commit on the external SSD immediately before reporting the long frame. The run began with an empty pipeline archive. A separate 236 ms game frame occurred during the village introduction, before the outdoor sample.

## Test scope

The Mac test covered the opening house and village. Later puzzles, the standalone base version and iOS remain untested. Final Mac and iOS packages were skipped.
