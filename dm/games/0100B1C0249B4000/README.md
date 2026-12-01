# Frostpunk (`0100B1C0249B4000`)

The profile registers Switch update 1.0.1 (`v65536`) over the base package. The game uses 11 bit studios' Liquid Engine and Nintendo SDK 20.5.19 with NVN. The host loads `main` and `sdk`. It reported the supplied licence-only add-on as owned at the main menu. [Game profile](game.tsv)

## What it needs

The NPDM declares zero system resource bytes. Frostpunk sizes its heap from the application pool and requested 3.14 GiB in the Mac boot, within the profile's 3.25 GiB heap region. The renderer selects upper-left window origin and near-zero depth. The profile uses that depth mode for offline pipeline bases.

The renderer uses the shared NVN device limits for its 32 separate sampler slots per stage.

## Shaders

The indexed archive reader found 2,550 stages in `common.dat` in 3 seconds on the Apple M6. The Mac development build compiled all 833 vertex, 1,577 pixel, 75 compute, 32 hull, 32 domain and one geometry stage on chain `b91ab434df2e`.

All 40 SMAA pixel stages that previously failed reflection resolved after the binding fix. The next fresh boot reported zero reflection failures.

## Found on this game

- Incorrect NVN sampler limits overflowed the renderer's binding table before the first frame. [Separate sampler bindings per stage](../../../docs/reference/nvn-objects.md#separate-sampler-bindings-per-stage)
- The shader split needed the engine's archive index to find the NVN stages. [Shader files in Liquid Engine archives](../../../docs/reference/shaders.md#shader-files-in-liquid-engine-archives)
- The SMAA stages read whole handles from the separate-sampler table. [A direct texture instruction reads a sampler-table word](../../../docs/reference/shaders.md#a-direct-texture-instruction-reads-a-sampler-table-word)

## Mac verification

The HUD-enabled development host ran on a 16 GB Apple M6 Mac mini with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52). A fresh save reached the title and main menu at about 30 fps and played the A New Home intro. A separate test-clock run confirmed the scenario briefing and showed the Generator, terrain and wreckage in the opening city.

On the Mac, J (Switch A) continues from the title, selects **A New Home** and confirms **We Have to Survive**.

## Open

- The physical sky shader `1e7e00b64456ac66` reported an unbound fragment uniform at frame zero. The fullscreen shader `9776ec1d1fd3b32f` reported a 3D texture in a slot declared as 2D. Their visual impact remains unverified.
- Later scenarios, the base package alone and iOS remain unverified. The final Mac app and iOS IPA builds were skipped.
