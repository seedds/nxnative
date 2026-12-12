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

## Frame rate

The Switch build sets NVN present interval 2 when creating its window (`main+0xbc97a4` in 1.3.4). The profile uses the shared [display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode) and defaults to 60 fps. Set **Frame rate** to **30 fps** in the launcher, or launch the development host with `DM_FPS_TARGET=30`.

On an Apple M6 Mac running macOS 27.2.1, the 60 fps trial reached character creation, rendered the opening beach with terrain and water, and created the first **A Stranger Shore** checkpoint. The rebuilt host showed 33.33 ms median frame time at the 30 fps cap and 16.67 ms at 60 in the title menu.

From copies of the same shore checkpoint, a two-second forward input and a 1.2-second camera input moved the camera a similar distance and angle at both caps. Facing the cliff, ten seconds averaged 29.2 fps at the 30 cap and 36.6 fps at 60. Frame time p95 rose from 39 ms to 137 ms in those samples. Facing the sea, the samples averaged about 9 fps at both caps. The sea-facing 30 fps sample was 4.6 seconds and included a 2.74-second frame. At the 60 cap, GPU time p95 was 145 ms facing the cliff and 446 ms facing the sea. The host ran point-list geometry through its compute path in these scenes.

### Shore profiling

The slow frames spent most of their time rasterizing the output of point-list geometry shaders in the G-buffer and shadow maps. In one 307 ms Metal profile, render passes took 262 ms and compute and copies took 24 ms. A single 1,024 × 1,024 depth pass using geometry shader `55c2ce60d70a6df5` and fragment shader `aa8b3a6677208e2a` drew 589,824 triangles and took 73 ms. All eight sampled positions in one 98,304-point draw matched in clip space.

Culling shaders `31f233eeb98fea35` and `c221fd01f1212d68` write draw arguments through a writable R32 buffer image (texture serial 1368 in the trace). In a diagnostic run, the CPU found no recorded overlap at one such draw and read 5,472 vertices for one instance. Waiting for the producer changed the same command to one vertex for six instances. The [shared NVN fix](../../../docs/reference/nvn-objects.md#buffer-image-writes-and-cpu-reads-of-indirect-draw-arguments) records these writes so CPU geometry assembly waits only for overlapping producers.

With all draws enabled at the 60 fps cap on the same M6 Mac, the sea-facing checkpoint sample went from 9.56 to 59.75 fps and GPU time p95 fell from 446 to 10.6 ms. The cliff-facing sample reached 60.0 fps with GPU time p95 of 10.9 ms. The replay used timed inputs and separate stationary samples of each view.

The [sparse storage binding fix](../../../docs/reference/shaders.md#sized-storage-bindings-across-holes-in-sparse-pools) restored Fenyx's skinning throughout the game's rotating buffer. Fenyx stayed visible in 64 captures across the cliff- and sea-facing views. The sea-facing sample averaged 60.1 fps on the M6. A separate 14-second cliff-facing comparison with warmed pipelines averaged 55.2 fps before the fix and 56.0 after, with median GPU time falling from 11.88 to 11.02 ms.

The [Anvil culling barrier](../../../docs/reference/rendering.md#indirect-instance-count-clear-races-terrain-culling) keeps the beach's terrain grid from disappearing under the water. In dry frames, the 98,304-index draw (`b918bcbcc6fe24b7` / `30f5724bd487a333`) drew four instances and changed the scene depth at (400, 600) from 0.01055 to 0.01447. The same near-water geometry was at 0.01175, so reversed-Z correctly rejected it. Skipping the terrain draw reproduced the wet frame. With the single producer barrier alternating on and off, the beach went dry, wet, and dry at the same camera angle.

The rewritten 1.3.4 module kept the ground and Fenyx visible in all 64 cliff- and sea-facing captures. In separate stationary samples without captures, the M6 averaged 60.0 fps facing the cliff and 59.9 facing the sea. In the diagnostic A/B run's steady cliff view, nine phases per setting averaged 60.0 fps without the barrier and 59.7 with it. The median of the phases' median GPU times was 10.01 and 10.05 ms, respectively.

## Open

- Reloading **A Stranger Shore** showed stretched geometry in the original 30 fps mode. The earlier 30 fps observation has yet to be repeated with the shore fixes. [Earlier bring-up](https://github.com/seedds/nxnative/pull/3126)
- Both visible logs report unregistered sampler 315. The fresh run also reports that Metal kept eight of the ten requested levels of a 128×128×8 texture. The translation log reports unsupported `PIXLD.COVMASK` instructions in 2,677 shaders. The visual effect of these diagnostics remains unverified.
- Core Audio reported underruns during startup (9 in the fresh run and 1,087 on reload), then reported zero in each subsequent sample.
- DLC gameplay and iOS remain unverified. Final Mac app and iOS builds were skipped.

## Found on this game

- [Misaligned physical mappings into a sparse virtual pool](../../../docs/reference/nvn-objects.md#misaligned-physical-mappings-into-a-sparse-virtual-pool).
- [Reads past a storage buffer's bound address](../../../docs/reference/shaders.md#reads-past-a-storage-buffer-bound-by-address).
- [Sized storage bindings across holes in sparse pools](../../../docs/reference/shaders.md#sized-storage-bindings-across-holes-in-sparse-pools).
- [Buffer image writes and CPU reads of indirect draw arguments](../../../docs/reference/nvn-objects.md#buffer-image-writes-and-cpu-reads-of-indirect-draw-arguments).
- [Indirect instance count clear races terrain culling](../../../docs/reference/rendering.md#indirect-instance-count-clear-races-terrain-culling).
- [`CreateThread` inherits the creator's `FPCR` and `FPSR`](../../../docs/reference/threads.md#createthread-inherits-the-creators-fpcr-and-fpsr) (resolved mid-air cube freeze on `X` drop, issue #3903).
