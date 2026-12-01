# Rune Factory: Guardians of Azuma (`01003AF0200B0000`)

The [game profile](game.tsv) registers Switch update 1.1.4 (`v589824`) over the base package. This build uses Unreal Engine 5.4.4, Nintendo SDK 18.3.1, NVN 55.15, CRIWARE audio and Bink 2 movies. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. All six supplied add-ons extract as small licence files.

## Memory

The NPDM declares 32 MiB of system resources. The shared SDK rules match the node area and large-region alignment. The shared Unreal engine-region gate fits the game's 62 GiB reservation into the profile's 4.375 GiB alias region, and the shared FMallocBinned3 rule runs the Unreal heap on the host allocator. [Engine address region](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options) · [Unreal allocator](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator)

## Shaders

The global and material libraries are in `Game/Content/Paks/Game-Switch.utoc` and its `.ucas`. The existing IoStore reader decodes the Oodle blocks and shader groups with the game's decoder. The split found 21,434 distinct NVN stages (2,530 vertex, 16,770 pixel and 2,134 compute), including all 204 shader keys requested in the address-space check. All 21,434 compiled for the Mac development host with shader chain `da51882ee408`. The game selects near-zero depth and the profile carries that setting into offline pipeline builds.

With dynamic slot binding disabled, the host rejected vertex shader `3aa42c18c9fe6f94` and skipped its draws in the title scene. The translated shader selects a driver buffer-texture word from `c2` and combines it with a sampler word from the same table. The library has 52 vertex shaders with these buffer-texture and sampler arrays. With `tex_dyn_slots on`, the title shader loaded and the draw bound buffer textures in the array. [Texture slots picked at run time](../../../docs/reference/shaders.md#texture-slots-picked-at-run-time)

## Mac verification

The HUD-enabled development host ran on an Apple M6 with macOS 27.2.1 (26B131), Xcode 27.2 (27B52) and the profile's 4.375 GiB alias region. A fresh save mounted all six add-ons and reached the title, protagonist selection and opening cutscene after confirming Subaru and Balanced difficulty. The run committed three save writes, presented more than 4,800 frames and shut down cleanly with zero red diagnostics or audio underruns. The highest reported alias mapping was +0.76 GiB.

On the Mac, J (Switch A) dismisses the autosave and add-on notices, enters **New Game** and confirms the name and difficulty. The arrow keys select the protagonist.

## Open

- Free movement, save reload, later gameplay, the base package alone and iOS remain unverified. The final Mac app and iOS IPA builds were skipped.
