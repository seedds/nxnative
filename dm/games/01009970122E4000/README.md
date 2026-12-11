# Borderlands 3 (`01009970122E4000`)

Update 1.0.3 (`v196608`), Nintendo SDK 16.2.3, Unreal Engine 4.24 on NVN, Wwise audio and Havok. The host loads `main` and `sdk`. The game selects zero for near depth. The supplied DLC indices are 2, 3, 4, 5, 11 and 12.

## Mac validation

The development host on Apple M6, macOS 27.2.1 and Xcode 27.2 reached the title, started Normal difficulty as the Siren, and reloaded Chapter 1, Children of the Vault, from an isolated save. The repaired title terrain drew without the vertical stretching seen before the texture fix. The focused Metal test checks that all three mips of a CPU-populated physical sparse texture sample correctly after an older alias has already been resolved.

The packer split 85,636 shader stages from the game and DLC with zero unreadable packages. The Mac development build used the 2,087-shader opening subset. Use `--platform mac --seen-shaders` with the usual NSP command to reproduce that subset.

## Frame rate

The Chapter 1 scene beside Claptrap averaged 59.7 fps over 10 seconds while standing still on the M6 Mac. The host recorded 597 game frames at a 16.67 ms median and a 17.33 ms 95th-percentile frame time. The captured game output was 1920 × 1080, and the Mac window drawable was 1280 × 720. The run used the game's own present interval and requested no shaders outside the opening subset.

## Open

- Later gameplay, DLC gameplay and the base release await validation.
- Final Mac and iOS builds and iPhone testing were skipped.

## Memory

The Mac boot check reached `nnMain` and the NVN frame loop. Unreal requests a 62 GiB virtual region at startup. The existing Unreal engine region gate fits that request into the 4.375 GiB alias region when the host uses the profile's 5 GiB guest layout. The rewriter recognizes the UE 4.24 allocator by the name getter in vtable slot 17. See [Unreal's allocator replacement](../../../docs/reference/memory.md#unreals-fmallocbinned3-replaced-by-the-host-allocator).

## Found on this game

- [Compact version 6 Unreal paks](../../../docs/reference/shaders.md#compact-version-6-unreal-paks)
- [Inline Unreal shaders in framed Oodle streams](../../../docs/reference/shaders.md#inline-unreal-shaders-in-framed-oodle-streams)
- [Small command-memory grants lose their guest origin](../../../docs/reference/nvn-objects.md#small-command-memory-grants-lose-their-guest-origin)
- [CPU-filled sparse sampled textures reuse old GPU aliases](../../../docs/reference/nvn-objects.md#cpu-filled-sparse-sampled-textures-reuse-old-gpu-aliases)

Kr0gtv's [earlier Mac bring-up](https://github.com/seedds/nxnative/pull/826) identified the compact pak and Oodle layouts, the command-memory failure and the sparse sampled heightmaps.
