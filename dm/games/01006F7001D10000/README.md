# Monster Boy and the Cursed Kingdom (`01006F7001D10000`)

Switch update 1.0.5 (`v327680`) uses Game Atelier's engine, Nintendo SDK 8.3.1 and NVN 53.312. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. Both SDK modules are the same builds as [Blasphemous 1.0.8](../0100698009C6E000/README.md).

## What it needs

- The [profile](game.tsv) uses the Switch application pool and the NPDM's zero system resource. The Mac boot requested a 3.01 GiB heap within its 3.25 GiB heap region.
- The existing SDK hooks, rewriter and NVN runtime boot the game. The shader split reads the [paired NVN stages in GLSLCOBJ files](../../../docs/reference/shaders.md#paired-nvn-stages-in-glslcobj-files). Xcode 27.2 built all 398 Mac shader libraries, and prebuild compiled all 199 pipeline bases.

## Mac validation

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`, then run the command it prints with `DM_METAL_HUD=1`. Press J (Switch A) to dismiss the intro movie, choose Play and select an empty save slot. During the fishing cutscene, press Return (Switch +) when the skip prompt appears to reach the beach outside the hut.

An Apple M6 Mac mini running macOS 27.2.1 rendered at 1920×1080. With the pipeline archive warmed, a 20-second standing sample on the opening dock averaged 60.0 fps (1,199 frames, 16.86 ms p95, zero discarded presents). The 74-second run reached the title screen, played the intro, loaded an empty save slot, rendered the opening in-engine cutscene and gameplay, and shut down cleanly with zero `[RED]` lines or audio underruns.

An earlier standing sample outside the hut averaged 57.0 fps over 20 seconds. It included a 549 ms frame and 18 audio callback underruns across two reporting windows. The same stretch of gameplay ran smoothly on the repeat. The cause of the earlier stalls is unknown.

## Open

- The base version and later areas are untested. Final Mac and iOS app builds and iOS device testing were skipped.
