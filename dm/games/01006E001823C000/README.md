# Sonic Racing: CrossWorlds (`01006E001823C000`)

The [game profile](game.tsv) registers Switch update 1.41 (`v589824`) over the base package. The game uses Unreal Engine 5, Nintendo SDK 18.3.1, NVN 55.15 and CRIWARE. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

The NPDM declares 20 MiB of system resources. The shared Unreal allocator and engine-region rules support the 5 GiB guest layout. Startup asks for 62 GiB of virtual address space for the engine. With the profile's 4.375 GiB alias region, the host sizes the engine region to about 4.06 GiB. [Unreal's engine address region](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options)

The renderer selects upper-left window origin and near-zero depth. The profile uses that depth mode to build offline pipeline bases. The shared Unreal shader reader decoded 72,193 Oodle records across 12 shader code archives from the paks without a decode failure. The split produced 48,657 unique shader stages.

The host's existing offline path handles the game's attempt to load Epic Online Services. [Online SDKs in NROs](../../../docs/reference/services.md#online-sdks-in-nros-are-never-loaded)

## Found on this game

- The 1.41 `main` stopped rewriting at `0x726afc`. The general rewriter fixes preserve the spilled 32-bit index and stop the false fall-through from a fatal call. The reporter then reached races on an M5 Pro with macOS 26.6.2 using an automatically generated profile. [Stack-slot tracking](../../../docs/reference/rewriter.md#a-32-bit-jump-table-index-spilled-to-the-stack) [Calls that never return](../../../docs/reference/rewriter.md#a-call-that-never-returns-read-as-falling-into-the-next-function) [Issue #3383](https://github.com/seedds/nxnative/issues/3383)
- E-Stadium reached vertex shaders `286343998c8fbbaf`, `2a69f273ffafeaac` and `918e27d7bebdea1d`. Their translated code reads separate texture and sampler words from `c2` and uses the resulting handles to index 32-entry arrays. The host refused those shaders with `tex_dyn_slots` off. The profile enables the existing dynamic slot binding for them. [Texture slots picked at run time](../../../docs/reference/shaders.md#texture-slots-picked-at-run-time)

## Frame rate

One-player races on update 1.41 select Sonic's native 60 fps timing mode. The same game code sets the Unreal rate, race tick interval and time scale from that mode. Forcing 60 through the shared Unreal override left the game on the 30 Hz race step and shortened the roughly three-second countdown to under two seconds. Use the game's default frame-rate setting (`DM_FPS_TARGET=0`) so the two rates stay in sync. Menus retain their 30 fps setting, and the original multiplayer selection is preserved.

The two-instruction patch is keyed to the 1.41 main build ID. The base build has the same race timing choices in an out-of-line selector. In 1.41 the compiler inlines the selector, and neither location has an unwind record for the rewriter's function matcher.

The bundled prewarm list covers startup and the opening of E-Stadium. With an empty local archive, the M6 Mac prepared its 377 render and 49 compute pipeline records in 3.78 seconds before the first frame.

## Mac verification

The HUD-enabled development run used a 16 GB Apple M6 Mac mini, macOS 27.2.1 (26B131), Xcode 27.2 (27B52) and the profile's 4.375 GiB alias region. The local build compiled 445 game shader stages selected from the smoke runs. All three previously rejected shaders drew with buffer textures bound, and the host reported all eight supplied add-ons as owned. It exited cleanly after the E-Stadium introduction. The highest reported alias mapping was +2.00 GiB.

The race introduction showed red block noise when the first partial library was missing race shaders. The track and rival rendered on the replay with the expanded library. The partial library still logged missing stages for other draws. The frame-time median was about 33.4 ms, with first-use pipeline hitches.

The 60 fps rewrite booted with the same development host. From the first captured countdown numeral to GO, the stock run submitted 88 frames and the native 60 fps run submitted 179. The engine-only 60 fps probe submitted 81. During 20 seconds at the E-Stadium grid with pipelines warmed and screenshots off, the native mode averaged 59.9 fps, with a median submit interval of 16.7 ms. The displayed interval was 27.8 ms at the 95th percentile. GPU work had a 4.4 ms median, and no new pipelines compiled in that sample. For 78 of the 98 displayed intervals above 25 ms, the display link had taken a frame on consecutive callbacks. The alternate host pacer averaged 49.7 fps in a separate 20-second grid sample with the same warm-up list.

On the Mac, press J (Switch A) to continue. Choose **Play**, **1P**, **Grand Prix**, then select a racer, vehicle, class and the **Donpa Grand Prix**. Confirm **Go!** to reach E-Stadium.

## Open

- A complete local shader build, an entire race, later tracks, base-only boot and iOS remain unverified locally. Final Mac app and iOS IPA builds were skipped.
