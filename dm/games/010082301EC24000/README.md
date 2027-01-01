# Touhou Danmaku Kagura Phantasia Lost (`010082301EC24000`)

The [profile](game.tsv) registers Switch update 1.18.1 (`v2490368`). It uses Unity 6000.0.68f1 IL2CPP, CRIWARE, FMOD, Nintendo SDK 21.4.0 and NVN 55.15. The host reported all 19 supplied DLC licences (indices 1, 3, 5, 7 and 9–23).

## Memory and graphics

The shared [SDK node-area rule](../../../docs/reference/memory.md#the-sdks-address-region-node-area) matched. The rewriter warned that the `ALLOC_BUCKET` name reference did not load `x1` directly and left Unity's reservation intact. The first 15 seconds of `nnMain` reached +0.97 GiB. With the profile's 4.375 GiB alias limit enforced on the Mac, live regions reached +1.48 GiB during the opening song. No game-specific cut was needed.

The game sets NVN near depth to zero, so the profile uses that mode for pipeline prebuild. All 5,333 Mac shader stages built (5,322 from Unity assets and 11 from `main`) with zero unresolved bindings. Of 2,603 pairs, prebuild made 2,590 bases and left 13 to the draws with no failures. The existing [prewarm list](pso_manifest.tsv.gz) from 1.17.1 still covers the opening. All 47 entries matched and the run added no new pipelines.

## Mac opening

From a fresh save, press A to dismiss the autosave notice, select **New Game** and choose **Standard**. Press + and confirm **Skip** during the narration. Press B to close **How to Play Kagura Stages** and start **LOSTPHANTASIA** on Easy.

On an Apple M6 running macOS 27.2.1, the windowed development host used 1920×1080 game frames, audio and the Metal HUD. The game requested one vsync per frame. On-screen timestamps (`DM_NVN_TSV`, `@pres_at_ms`) measured **60.0 FPS** at the title (seconds 18–22) and **60.0 FPS** during the chart with no input (seconds 88–96, between screenshots). The chart sample had 16.67 ms median and 25.00 ms p95 intervals. Including the screenshot requests, seconds 84–97 averaged 59.2 FPS.

The run exited cleanly with no runtime `[RED]` lines or underruns in 18,000 reported audio callbacks. Hit timing, full songs, later stages, DLC playback, save reload and the base game alone remain unverified. Final Mac and iOS builds were skipped. No iOS device was tested.
