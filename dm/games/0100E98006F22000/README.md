# Bad North (`0100E98006F22000`)

Switch update 2.00 (`v524288`) over the base game. Unity 2018.4.0f1 IL2CPP with FMOD, Nintendo SDK 7.4.0 and NVN 53.311. The Mac host reached playable opening island gameplay. Later islands, full battles and iOS remain untested.

## Profile

[`game.tsv`](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The NPDM declares 16 MB of system resource (`sys_resource 0x1000000`). At startup `nn::mem::StandardAllocator::Initialize` (returning to `main+0x1934fd0`) reserves a 3.14 GiB block reaching alias +3.21 GiB, which fits the 4.38 GiB alias region (`mem_alias 0x118000000`, `mem_reserve 0x140000000`). The general rewriter automatically matched the shared Unity 2018 `ThreadedStreamBuffer` memory-ordering patch at 8 sites in `main` and Unity's `targetFrameRate` / `vSyncCount` internal calls. No game-specific code patches or frame-rate overrides were needed.

The shader split found 10,889 shaders under `Data` and 4 in `main` (10,893 total: 5,440 vertex, 5,438 pixel, 15 compute). All 10,893 compiled cleanly on Mac. `depth_mode zero` matches the near plane Unity selects through `nvnDeviceSetDepthMode` at startup. All 244 render pipelines in [`pso_manifest.tsv.gz`](pso_manifest.tsv.gz) prebuilt with zero failures, and Mac runs recorded zero additional runtime pipelines (`pso_user.tsv` empty).

## Mac check

On Apple M6 with macOS 27.3, the development host booted through the splash screens, title screen, main menu and campaign island generation into the first island tutorial, saved `user` to `DM_SAVE`, reloaded cleanly, and responded to camera rotation (`RRight`, advancing from the camera-rotation prompt to the zoom prompt). The tested input was `DM_KEYS="f540:A,f720:A,f900:A,f1080:A,f1260:A,f1800:RRight~f90,f1950:A"`.

At 1920×1080 in a windowed Mac run (60 seconds), the last two unperturbed 300-frame samples on the first island (frames 2701–3000 and 3001–3300, no screenshots) each measured 60.0 fps (median frame time 16.66–16.67 ms, p95 16.97–16.99 ms, max 17.47–17.69 ms; GPU p50 2.30 ms, p95 3.26 ms). Memory stabilized after island load at 2,707 MB resident and 553 MB GPU allocated with no further growth over the next 30 seconds. Audio ran with 0 underruns across 10,000 Core Audio callbacks (240 frames at 48 kHz), and no `[RED]` diagnostics or `UNIMPL` calls appeared.

## Found on this game

- [Multisample textures of 8 samples on GPUs with 4](../../../docs/reference/rendering.md#multisample-textures-of-8-samples-on-gpus-with-4) (PR #4370, M2 Max / Apple8).
