# Unrailed 2: Back on Track (`01006D00241E6000`)

Switch update `v458752` displays `v1032.4e57e661`. It uses W4 Games' Godot 4.6.2 console renderer (Forward Mobile on NVN 55.15), .NET NativeAOT, FMOD and Nintendo SDK 20.5.28. The host loads `main`, GLSLC (`subsdk0`), the movie SDK (`subsdk1`) and `sdk`. The registered EOS module uses the shared NRO loader.

## What it needs

- The shipped Godot shader caches in `nx.pck` provide 5,527 unique stages and 7,110 vertex/pixel pairs. The Mac compiler built every stage and the pipeline prebuild linked every pair. The game sets near depth to zero, which the [profile](game.tsv) uses for pipeline prebuild. [Godot 4 shader caches](../../../docs/reference/shaders.md#nvn-shader-caches-in-godot-4-resource-packs)
- W4 Games' `ThreadNN` worker pool can run out of SDK allocator space while growing. The uncapped rendered boot made 28 workers before `main+0xac0930` asked `StandardAllocator` for another `0x4003000`-byte stack and got a null pointer. The game takes the `!stack` failure branch and traps at `main+0xac0a70`. The same failure occurred with the 64 GiB Mac alias and the 4.375 GiB compact alias, and with the prebuilt pipelines. The profile passes `--nn_thread_pool_max_size=16`, the engine's own option. The capped boot reached the tutorial using the same shader libraries and prebuilt pipelines. The worker limit is a workaround for the console engine's large stack allocations.
- The game reserves 3.11 GiB through the SDK allocator during startup. The .NET runtime then asks for a separate 20 GiB region. The profile's `DOTNET_GCRegionRange=40000000` sets this to 1 GiB. The rendered Mac run with `DM_ALIAS_SIZE=0x118000000` fit both, with the last recorded region ending 4.18 GiB into the 4.375 GiB alias. [Garbage collector region sizing](../../../docs/reference/memory.md#net-nativeaot-malloc-and-the-gc-region-range)

## Mac testing

The development host reached the title, local lobby and first playable tutorial scene from a fresh save. On an Apple M6 Mac mini with 16 GB RAM, macOS 27.2.1 and Xcode 27.2, the 1920×1080 game averaged **59.6 displayed FPS** at the title (595 presentation intervals in 9.98 s) and **59.6 displayed FPS** while standing still in the tutorial (596 intervals in 10.01 s). The run used Metal presentation timestamps, the compact alias layout, the prebuilt pipelines and an offline disposable save. The Metal HUD and audio were enabled. A separate 47-second run verified that the registered profile supplied both settings and reached the local game setup, with zero audio underruns in the first 6,000 callbacks.

Press J (A) to join. On a fresh save, use Down to scroll through the privacy notice and Return (Plus) to decline for offline play. Move with WASD or the left stick onto **New Game** and press J. Use the blue play tile in **Endless** to enter the **Train-ing Facility**.

## Found on this game

- **Resolved:** the shader split previously found no stages. All 88 keys submitted during boot came from [the Godot PCK cache](../../../docs/reference/shaders.md#nvn-shader-caches-in-godot-4-resource-packs).
- **Resolved:** Frame 1 skipped 30 `RGB32F` (`0x22`) buffer-to-texture uploads (22 `256×1`, `912×1` and `5×1` textures plus 8 partial `64×1` updates) because Metal has no native three-component float pixel format. Verified on the Mac (Apple M6, `MTL_DEBUG_LAYER=1`): all 30 uploads complete via GPU 3→4 expansion into `RGBA32Float` with alpha swizzled to 1, with zero `[RED]` lines and 60.0 FPS at the title. [Three-component textures (RGB8 / RGB16 / RGB32)](../../../docs/reference/rendering.md#three-component-textures-rgb8--rgb16--rgb32)

## Open

- Later gameplay, multiplayer and the base version were untested. Final Mac app and iOS builds were skipped. The compact alias run was on the Mac.
