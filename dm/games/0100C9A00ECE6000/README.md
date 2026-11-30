# Nintendo 64 – Nintendo Classics (`0100C9A00ECE6000`)

Update 4.2.0 (`v1769472`) uses Nintendo SDK 19.3.11. The supplied NSPs use the older Nintendo Switch Online name. The app uses Nintendo's Hovercraft emulator, a Lua library interface and Vulkan rendering.

## What it needs

The [profile](game.tsv) loads `main` and `sdk`. The host supplies the Vulkan imports from `subsdk0`. The NPDM declares zero system resource. The guest asks for a 2.65 GiB heap, which fits the profile's 2.75 GiB heap region. Its main module also has a 511 MiB BSS.

The game has 71 title NROs in `.dtz` archives and the loose `libHovercraftJITPlugin.nro`. The collector matches all 72 to their NRR hashes. One additional registration, `l-classics-app.nrr`, has no matching module in the supplied files. Its exact hash is optional for packing. The runtime still requires a matching NRO if the game requests it.

The two iOS JIT boot captures select the first title from a fresh save. The library opens the JIT environment only after a title launches.

## Mac playtest

Open **One Player**, select a title and press A. On the Mac keyboard, use the arrow keys to move the selection, J for A, K for B and Return for Plus. The visible Mac run used the standard offline services.

On an Apple M6 running macOS 27.2.1, the packaged app loaded the library and rendered the opening of the North American **Donkey Kong 64** at 1920 × 1080 with emulated audio. Hovercraft generated 23.3 MiB of native code for this title in 29 ms. A second run reached the Game 1 save screen at about 60 host presents per second, with zero skipped draws through frame 4200.

## Found on this game

- [Vulkan push descriptors](../../../docs/reference/rendering.md#vulkan-push-descriptors), [Vulkan shader modules with multiple entry points](../../../docs/reference/rendering.md#vulkan-shader-modules-with-multiple-entry-points) and [Vulkan shaders in Hovercraft title archives](../../../docs/reference/rendering.md#vulkan-shaders-in-hovercraft-title-archives).
- [Vulkan scaled depth blits](../../../docs/reference/rendering.md#vulkan-scaled-depth-blits) are used during the Donkey Kong 64 opening. The Mac run with this fix reached save-file selection without the unsupported blit diagnostic.
- [Title modules in zlib archives](../../../docs/reference/services.md#title-modules-in-zlib-archives) and [JIT initialization returns a result](../../../docs/reference/services.md#jit-initialization-returns-a-result).

## Open

- Other catalogue titles, suspend points and multiplayer remain untested.
- All 46 Vulkan shader entries compile for macOS and iOS. Two Donkey Kong 64 captures produced the same three JIT requests after offline relocation. The Mac host served that image and reached frame 1500 without running the JIT plugin. An iOS build still needs JIT coverage across the catalogue and device testing.
