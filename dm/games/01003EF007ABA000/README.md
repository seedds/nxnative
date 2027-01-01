# Minecraft: Story Mode - Season Two (`01003EF007ABA000`)

Switch 1.0.0 (`v0`) uses Telltale Tool, FMOD, Nintendo SDK 4.5.0 and NVN. The [profile](game.tsv) loads `main` and `sdk` with the shared rewriter. The game needs no title-specific patches. Its 3.14 GiB heap fits the standard 3.25 GiB region.

## Mac verification

Use the NSP script with `--platform mac --seen-shaders` for the opening. From a fresh save, press A at the title, choose **Play Episodes**, **Start New Story**, the first appearance and **Start Episode 1**, then confirm the default brightness. The windowed host with audio and the Metal HUD enabled reached the 3D recap in **Hero in Residence** with `DM_KEYS=12:A*9/5`.

The [Telltale effect pack reader](../../../docs/reference/shaders.md#telltale-effect-packs-in-ttarch2-archives) found 102,136 distinct shaders in `MC2_nx_Shaders_mem.ttarch2`. Chain `f7bc1b4600d0` built all 80 vertex and 129 pixel shaders in the [recorded subset](shader_seen.tsv). The 112-second retest had no missing shader requests or crashes. The partial build omits the full library stamp and buffer tables, so the host uses conservative uniform buffer sizes.

## Frame rate

**59.1 fps** over 50 seconds of the Episode 1 recap (seconds 60–110, 2,956 frames) at 1280 × 720 on an Apple M6, macOS 27.2.1 (26B131), Xcode 27.2 (27B52). The game requests one tick at 60 Hz. Host present intervals (`DM_NVN_TSV`, `@call_ms`) had a median of 16.67 ms and a 95th percentile of 17.10 ms. Metal supplied no on-screen timestamps.

The longest interval in that run was 114.1 ms, including 113.7 ms building four pipelines. This run recorded the [prewarm list](pso_manifest.tsv.gz) with prewarming off. A separate Metal prebuild with an empty archive processed all 166 distinct render pipelines in 1.1 seconds with zero failures.

A retest on host `53bb19026` with the prewarm list and an existing archive averaged **58.2 displayed fps** over the same 50 seconds and **59.9 displayed fps** over seconds 80–110 (Metal timestamps, `@pres_at_ms`). Several frames stalled around seconds 76–77. The longest host interval was 512.6 ms with 1.8 ms of GPU work and no pipeline builds. The cause is unknown.

## Diagnostics and limits

- `[RED] color clear target 1 invalid` at startup. Each of the first three frames issued four color clears. The pass trace showed one bound color target, slot 0, which cleared correctly. The host ignored the unbound slot. No related visual defect was apparent.
- Core Audio reported 79 ms of underruns in the first ten seconds of the recording run and 350 ms in the prewarmed retest. Neither run reported further underruns.
- Testing stopped during the recap. Interactive story choices, later gameplay, save reload and Season One import remain unverified. The full shader set, final Mac and iOS packages and iPhone testing were skipped.
