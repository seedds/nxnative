# Immortals Fenyx Rising (`01004A600EC0A000`)

Update 1.3.4 (`v720896`) over the supplied base NSP. Ubisoft's Anvil engine uses NVN, Havok and Wwise. ExeFS loads `main` and SDK 10.4.0. The host reports the five supplied add-on indices (1, 2, 3, 12 and 13) and mounts the three content images.

## Memory

Anvil requests a 40 GiB virtual region through `nn::mem::StandardAllocator::Initialize` (`main+0x9c6c68`). The first 15 seconds mapped 1.78 GiB on the Mac's console-sized alias layout. With the profile's 4.375 GiB alias region, the host gave the allocator 4.06 GiB. The SDK already matches the shared address-region rewrites. [The SDK's address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area)

## Shaders

The split reads 372 Anvil v28 forge archives from the merged base and update, plus archives from the DLC and the loose `ShaderDataNVN.bin`. It found 25,713 unique shaders, including 905 compute shaders. All 25,713 Mac libraries built with Metal 32023.922, chain `a0fb8eef2e8a`. The game uses NVN 53.313, sets depth near to zero and uses upper-left window origin and present interval 2. [Scimitar and Anvil forge archives](../../../docs/reference/shaders.md#control-sections-and-code-areas-in-scimitar--anvil-forge-archives)

## Mac testing

On 2026-12-02, a 25-second headless boot on an Apple M6 Mac running macOS 27.2.1 reached 600 frames with the full shader library and the profile's alias layout. Median frame time was 33.33 ms with a 33.41 ms p95 over the last 300 frames. Graphics suspension exceeded the 1.5-second shutdown wait, and the host exited successfully.

The two visible runs used the same alias layout, the Metal HUD and Core Audio. The fresh run rendered the title, setup, the Typhon scene and the ship sequence, then wrote an autosave. **Continue** reloaded the copied autosave into the ship sequence. Both runs exited successfully. All 597 distinct shader keys in the fresh run's pipeline record were present in the extracted map. It includes both terrain compute pipelines from the earlier report. The two visible runs took 9 minutes 49 seconds in total.

On a fresh save, press A at the title, then + to advance each setup screen. Move the cursor with the left stick and press A on **New Game** and the difficulty. Hold + to confirm the difficulty. The profile selects the iOS touch layout with both sticks.

## Open

- Character creation, playable terrain at **A Stranger Shore**, and the previously reported sea-facing slowdown still need a current-build visual check. The Typhon scene rendered in this test. [Earlier bring-up](https://github.com/seedds/nxnative/pull/3126)
- Both visible logs report unregistered sampler 315. The fresh run also reports that Metal kept eight of the ten requested levels of a 128×128×8 texture. The translation log reports unsupported `PIXLD.COVMASK` instructions in 2,677 shaders. The visual effect of these diagnostics remains unverified.
- Core Audio reported underruns during startup (9 in the fresh run and 1,087 on reload), then reported zero in each subsequent sample.
- DLC gameplay and iOS remain unverified. Final Mac app and iOS builds were skipped.

## Found on this game

- [Misaligned physical mappings into a sparse virtual pool](../../../docs/reference/nvn-objects.md#misaligned-physical-mappings-into-a-sparse-virtual-pool).
- [Reads past a storage buffer's bound address](../../../docs/reference/shaders.md#reads-past-a-storage-buffer-bound-by-address).
