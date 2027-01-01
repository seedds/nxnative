# Harvest Moon: Echoes of Teradea – Nintendo Switch 2 Edition (`0400839022642001`)

The [profile](game.tsv) registers display version 1.1.0. The supplied NUP is labelled `v65536` but contains a base record (`v0`) and add-on index 1. It has no separate update. The game uses Unity 6000.3.7f1 IL2CPP, FMOD and Nintendo SDK 20.5.24 (Ounce).

## Profile

- The shared rewriter handles `main` and `sdk`. The SDK includes NintendoSDK_movie.
- `Data/globalgamemanagers` identifies the Unity installation across bundle revisions. The base game contains 2,286 UnityFS bundles under `Data/StreamingAssets/aa/Switch/`. The add-on has its own bundles at its root.
- The NPDM declares 16 MiB of system resource. Unity maps its own address regions and uses the Switch 2 application pool of 9 GiB.
- The shared SDK rule matched the [address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area). The optional Unity `ALLOC_BUCKET` rule left the reservation intact because the name reference at `main+0x1a144d0` did not use x1. With `DM_ALIAS_SIZE=0x118000000` and `DM_STACK_SIZE=0x10000000` on Mac, the last reported mapping reached +4.00 GiB in the 4.375 GiB alias region in the opening forest.
- Unity sets NVN2 (231.30) to near = 0, so `depth_mode zero` prepares the matching pipelines. All 25,895 shader stages compiled on Mac with chain `78da4208e6ca`. Of 12,893 pairs, the host built 12,880 bases and deferred 13 to draw time, with no failures.

## Mac opening

Use the [NSP script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac` and its printed launch command. Select **New Game**, confirm appearance, birthday and name with **A**, then move right to **Start!** and press **A**. Press **B** to close **Movement & Camera Controls** in the forest.

The windowed development host reached **Venture deeper into the forest** with audio and the Metal HUD enabled. No runtime red diagnostics, missing shaders or audio underruns appeared in the opening. The test stopped at the first movement prompt.

## Frame rate

Standing still at that prompt on an Apple M6 (macOS 27.3, Xcode 27.3, 2560×1440 drawable), the host recorded 1,195 game frames in 20 seconds, **59.8 fps** at the game's original interval. Median frame time was 16.67 ms, p95 was 16.96 ms and the longest frame took 34.56 ms. The presentation log marked 13 frames dropped. The sample excluded loading and screenshot capture.

Later areas and iOS remain untested. The final Mac app and iOS IPA builds were skipped.
