# Life is Strange: Before the Storm Remastered (`010008501186E000`)

The [profile](game.tsv) registers the Switch base game 1.0 (`v0`). It uses Unity 2019.4.36f1 IL2CPP, CRIWARE, Nintendo SDK 13.3.5 and NVN 55.15. The movie module is `subsdk0`.

## Memory and graphics

The shared [SDK address-region rules](../../../docs/reference/memory.md#the-sdks-address-region-node-area) matched the node area and alignment code. StandardAllocator reserved 3.14 GiB. The live regions reached +3.80 GiB of the 4.375 GiB alias region in the first 15 seconds of `nnMain`.

Unity sets NVN near depth to zero at startup. The profile uses that mode for pipeline prebuilds. The shader splitter found 57,087 stages under `Data/` and 11 in `main`. The NSP script generates the tables from the game files.

The legacy Unity pairs cover vertex outputs for shader translation and supply no pipeline prebuild pairs. On a cold run, frame 121 took 581 ms with 59 new pipelines and frame 10,815 took 801 ms with 142 new pipelines entering Episode 1. The [prewarm list](pso_manifest.tsv.gz) records 342 render pipelines through the first walking prompt. The Mac prebuild tool prepared all 342 in 1.5 seconds with an empty archive and zero failures. The resulting in-game hitch reduction was not measured.

## Mac controls

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and use the command it prints. Set `DM_METAL_HUD=1` to show the Metal HUD. Press J for A, K for B and Return for +.

On first launch the player reviews the Privacy Policy and Terms of Service. Select **Episodes**, then **Episode 1: Awake**. After the train sequence, the game prompts you to walk with the left stick (WASD).

## Mac validation

On 17–18 December 2026 the Mac development build compiled all 57,098 shader stages with Xcode 27.3 (27C47). An Apple M6 on macOS 27.3 ran the game in a window at 1920 × 1080 with audio, the Metal HUD and the game's own frame pacing. Metal supplied no usable on-screen timestamps. Rates use the elapsed host frame intervals (`DM_NVN_TSV`, `@frame_ms`) before adding the prewarm list.

| Scene | Frames | Average FPS |
|---|---:|---:|
| Main menu | 8,801–9,400 | 59.9 |
| Episode 1 train sequence | 12,101–13,000 | 59.9 |
| Standing still at the first walking prompt | 16,001–16,900 | 59.9 |

At the walking prompt the median frame took 16.67 ms and the 95th percentile was 16.98 ms. With the profile's alias limit applied, the last live region ended at +4.371 GiB. Gaps beyond the SDK's first 64 MiB totalled 446 MiB, with a largest gap of 74 MiB. The run exited cleanly with no runtime `[RED]` lines or underruns in 58,000 reported audio callbacks.

Movement, later gameplay, save reload and iOS remain unverified. Final Mac and iOS builds were skipped.
