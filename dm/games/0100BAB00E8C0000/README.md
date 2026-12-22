# Langrisser I & II (`0100BAB00E8C0000`)

The Switch base package `v0` has display version 1.0.0. It uses Unity 2018.1.3f1 IL2CPP, Nintendo SDK 5.4.0, NVN and FMOD. The two supplied DLC packages carry licenses for indices 4 and 5. [Game profile](game.tsv)

## Build

The profile loads `main`, Nintendo's movie module (`subsdk0`) and `sdk`. The game's NPDM declares no system resource. The rewriter applies its standard instruction transformations.

The Mac development build compiled all 2,095 shaders, including 38 compute kernels. The game reports NVN API 53.209 and selects a depth range starting at zero. The profile selects the same depth mode for offline pipelines.

## Mac testing

The title screen averaged 60.0 FPS over five seconds, Langrisser I's stationary Chapter 1 battlefield (**Castle Escape**) averaged 60.0 FPS over ten seconds, and Langrisser II's opening dialogue averaged 59.8 FPS over five seconds. These measurements use Metal display-link present intervals at 1920 × 1080 on an Apple M6 Mac mini with macOS 27.2.1 and Xcode 27.2 (27B52).

The Mac boot and opening logs had no `[RED]` lines. Some launches logged about 0.2 seconds of silence padding during startup. The later callback windows and the confirmed Langrisser II run had zero underruns. Langrisser I beyond the first battlefield, Langrisser II combat, and iOS remain unverified. Final Mac and iOS builds were skipped.

## Running on the Mac

Run `scripts/build_ipa_from_nsp.py --platform mac` with the package folder and key file, then use the command it prints. Add `DM_METAL_HUD=1` to show the performance HUD.

In Langrisser I, select **New Game** and advance through the introduction to reach the Chapter 1 preparation menu. Choose **Deploy** and confirm to open the battlefield.

## Found on this game

- [Unity ComputeShader objects](../../../docs/reference/shaders.md#unity-computeshader-objects) explains the missing layout. The Unity 2018.1 type tree reads all 13 stripped objects to their exact ends and recovers 38 Switch kernels, including GPU skinning in `unity default resources` and post-processing in `sharedassets0.assets`.
- [A thread dump did not say which threads are paused](../../../docs/reference/threads.md#a-thread-dump-did-not-say-which-threads-are-paused): 2 of about 9 boots of a provisional build hung on an M2 Pro with every guest thread waiting ([issue #3836](https://github.com/seedds/nxnative/issues/3836)). Open; that entry names a candidate cause to check in this game's `main`.
