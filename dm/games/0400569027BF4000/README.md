# Resident Evil 4 (`0400569027BF4000`)

A Switch 2 game: update v131072, SDK 21.4.3 built for the Switch 2 (`Ounce`), NVN2. Capcom's RE Engine, with Havok and Wwise. Modules `main`, `subsdk2` (`NintendoSDK_movie`) and `sdk`; `subsdk0` (C / libc) and `subsdk1` (`NintendoSDK_DLSS`) are not loaded. It plays on the Mac: from an empty save through the first-start screens, the title, New Game (Standard), the opening movie and cutscene, to walking the forest path of the first chapter. Only v131072 has been run; the base game has not.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0x240000000` | [`game.tsv`](game.tsv) | the Switch 2's 9 GB pool; `main` sets a heap, which the heap check sized at 0.12 GB |
| `sys_resource 0x1400000` | `game.tsv` | the NPDM declares 20 MB, so virtual address memory is on |
| `modules main subsdk2 sdk` | `game.tsv` | `main` takes nothing from `subsdk0` and `subsdk1` that the host does not supply; it calls the movie library in `subsdk2` |
| `romfs_marker re_chunk_000.pak`, `zip_store .pak:.metallib` | `game.tsv` | the RomFS is RE Engine PAKs (26.5 GB with the update's patch PAK) |
| `shader_groups re_chunk=sdf` | `game.tsv` | the shaders are [SDF definitions inside the PAKs](../../../docs/reference/shaders.md#sdf-definitions-in-re-engine-paks), in a third layout |
| `depth_mode zero` | `game.tsv` | the game calls `nvnDeviceSetDepthMode` with near = 0 (`depth mode: near=0` in the log) |

## Ultrawide on Mac

**Current for v131072.** [Match Display](../../../docs/settings.md#aspect-ratio) preserves vertical framing and widens the scene on a display wider than 16:9. Original (16:9) remains the default. The game's render targets keep their original dimensions.

Four perspective paths in [patches.py](patches.py) scale the horizontal projection coefficient by the original aspect divided by the display aspect. Only the 16:9 camera paths change. The view-projection join checks the camera type so orthographic and identity matrices pass through. Square scope views retain their own projection. Each site branches to the back patch area because the front one is out of range.

The [HUD rules](ultrawide.h) apply to this main build's final blended 1920×1080 RG11B10Float passes on Metal. Text and sprites stay centered. Interaction prompts use the projected X in vertex constant buffer 0, row 11. Applying a second position adjustment moves the button away from the object. The scene blur and the pause menu's shading cover the whole picture. The offscreen masks and depth-tested scope geometry keep their original viewport.

**Checked on Apple M4, macOS 27.2.1.** With the camera and HUD changes on the installed shader-compatible host, Chapter 4 expanded from 2844 to 3840 columns on a 3840×1600 display. Three static landmarks stayed within two pixels of the original positions. Checked the typewriter prompt, rifle reticle, map, treasure screen, inventory and pause menu. A faint boundary remains in the pause artwork. Some fixed images keep their 16:9 framing. Later scenes, cutscenes, edge culling and iOS gameplay remain unchecked.

## Shaders

42,313 in `shader_map.tsv`: 18,248 pixel, 15,705 vertex, 7,568 compute, 680 mesh, 49 domain, 33 hull, 30 geometry, from 23 SDF files and one OCIO file. On chain `6e1d6cb7b703` all build for the Mac; a full Mac build with nothing cached took about 35 minutes on the M6.

- Resolved: 7,225 pixel shaders read an attribute at each vertex of the triangle ([LDTRAM](../../../docs/reference/shaders.md#ldtram-an-attribute-at-each-vertex-of-the-triangle)); before, 7,246 shaders did not build and the draws with them were skipped. In the first minutes of play 112 of them were used, and the forest path draws whole.
- Resolved: 21 compute shaders with [YIELD](../../../docs/reference/shaders.md#yield).
- Resolved: the SR M1903 scope magnified the scene but lost its crosshairs and red center mark at 1× and 2×. Pixel shader `7e387a93193f687d` at instruction offset `0x270` reads the scene and reticle texture IDs with [`ULDC.64 UR4, cx[UR4][0x20]`](../../../docs/reference/shaders.md#bindless-uldc64-overwrites-its-own-handle).

## Driving it on the Mac

`python3 scripts/build_ipa_from_nsp.py <folder> --platform mac` builds the Mac shaders and the host and prints the run command; its last step, the pipeline prebuild, can be stopped, and `DM_PSO_PREPARE=0` skips the prepare step at boot. The first start asks for the brightness, an age (any adult age) and analytics consent ("I do not consent" works). The title then shows a series of notices of bonus content (The Mercenaries, Separate Ways, costumes, a deluxe weapon, the treasure map), each closed with A. Main Story → New Game → Standard starts the opening movie (H.264 1080p, decoded by VideoToolbox) and then a real-time cutscene, which + pauses and X skips. In play, the left stick walks and B crouches.

Measured on the M6 (16 GB), in a 1280x720 window: 60 fps at the title (frame time p50 16.67 ms) and on the forest path (p50 16.66 ms, GPU p50 12.75 ms), with one hitch of 1.1 s while a pipeline compiled; the host's footprint was 6.8 GB in play.

## Validation

Raw-pointer discovery validation (2026-11-18, Apple M6 16 GB, macOS 27.2, Xcode 27.2): main `2925d7af`, chain `5ea15f2c8240`, against `039676b4017a`. Both revisions build all 42,313 shaders; 12,689 raw-table reflections change, with zero MSL or variant changes. The 31,613 pipeline-base interface warnings are identical to baseline (issue #283), with none newly introduced. The temporary 120-second no-input startup route reaches the title screen and passes `regress.py check` as `CHANGED`, with pipeline prebuild off, no new red logs or missing libraries, and screenshots within tolerance. Its raw stores and the known unmapped sparse-buffer read at frame 5 run; no supported fixed pointer source is read on this route. In the measured startup window, 59.5 → 59.4 fps and p99 frame time 25.62 → 23.31 ms; peak footprint 3,587 → 3,595 MB. This single comparison does not isolate discovery cost. The temporary route was not retained; gameplay and iOS were not rerun.

## Found on this game

- [Ultrawide camera and layout on Mac](../../../docs/reference/rendering.md#ultrawide-camera-and-layout-on-mac) covers the shared display path. See [Ultrawide on Mac](#ultrawide-on-mac) for the projection and HUD checks.
- [Bindless ULDC.64 overwrites its own handle](../../../docs/reference/shaders.md#bindless-uldc64-overwrites-its-own-handle) in the rifle scope shader.
- On an M4 running macOS 27.2.1, a Bluetooth Pro Controller still sent left stick movement in report `0x30` while GameController read zero. Reconnecting restored movement. See [Switch Pro Controller stick stays zero in GameController](../../../docs/reference/services.md#switch-pro-controller-stick-stays-zero-in-gamecontroller) for the recovery test.
- Turning the camera on the Chapter 1 forest path could stretch dark triangles across the screen ([sparse index buffer lookup](../../../docs/reference/memory.md#stretched-triangles-after-a-sparse-index-buffer-lookup)). On an M4 Mac with macOS 27.2.1 and update `v131072`, the corrected host drew the path and character through repeated turns with the original shader libraries. A separate trace of eight vertex shaders found no non-finite world positions over 2,442 consecutive gameplay frames.
- The rewriter could not place patch areas for `main`, 185 MB of text with 90 MB of data after it ([Hops for sites neither patch area reaches](../../../docs/reference/rewriter.md#hops-for-sites-neither-patch-area-reaches)).
- The shader split found no shaders: its SDF stage records have 0x60-byte headers ([SDF definitions in RE Engine PAKs](../../../docs/reference/shaders.md#sdf-definitions-in-re-engine-paks)).
- A crash after graphics initialize, in `nn::vi::InitializeWithVrrLfcEnabled` ([`vi::InitializeWithVrrLfcEnabled`](../../../docs/reference/services.md#viinitializewithvrrlfcenabled)).
- LDTRAM ([an attribute at each vertex of the triangle](../../../docs/reference/shaders.md#ldtram-an-attribute-at-each-vertex-of-the-triangle)); its shaders read the third perspective barycentric coordinate, which the translator had computed as 1 - x - y ([the barycentric coordinates](../../../docs/reference/shaders.md#ipa-at-an-offset-and-the-barycentric-coordinates)).
- [YIELD](../../../docs/reference/shaders.md#yield) in 21 compute shaders.
- `nvnCommandBufferSetRepresentativeFragmentTest` was unimplemented ([Representative fragment test](../../../docs/reference/nvn-objects.md#representative-fragment-test-nvncommandbuffersetrepresentativefragmenttest)).
- Its streamed textures are sampled through views from level 1 or 2 while only their smallest levels are mapped; the host counted those levels from the first mapped one, so the views were left out or read a smaller level ([Texture views of a sparse texture bound from a later level](../../../docs/reference/rendering.md#texture-views-of-a-sparse-texture-bound-from-a-later-level)).
- Its streamed textures live in sparse pools and it is past the pool walk's budget, so a streamed texture's first read found the dummy, about 700 times on the way to the forest path; they now hold stand-ins read through the page table, and 27 first reads found the dummy ([A sparse pool's streamed textures read 0 at their first read](../../../docs/reference/rendering.md#a-sparse-pools-streamed-textures-read-0-at-their-first-read)).
- It puts its 1x1 default texture into the IDs of cubes it lets go, which the host reported as read through a cube table ([Read marks of a texture type kept when an ID changes type](../../../docs/reference/nvn-objects.md#read-marks-of-a-texture-type-kept-when-an-id-changes-type)).
- At frame 5 one shader is pushed a buffer address on a page of a sparse pool the game has not mapped yet: it reads 0, as on the console ([A buffer address on an unmapped page of a sparse pool](../../../docs/reference/nvn-objects.md#a-buffer-address-on-an-unmapped-page-of-a-sparse-pool)).
- It binds compute uniform slot 1 empty (address 0, size 0) before every dispatch of one shader, which read as 0 on the console; the host reported it as unbound, in red ([A uniform slot the game binds empty](../../../docs/reference/rendering.md#a-uniform-slot-the-game-binds-empty)).
- Its streamed textures, gathered on the GPU from the physical memory behind its sparse pools, put every pool behind them into the residency set for good, and the forest entry fell to a few frames a second ([GPU copies into a sparse pool's textures, stored through the page table](../../../docs/reference/nvn-objects.md#gpu-copies-into-a-sparse-pools-textures-stored-through-the-page-table)).
- It sets the float blend clamp to the largest finite value, which Metal cannot do; no colour target held a non-finite pixel over the opening, so nothing drawn differs ([Float blend clamp](../../../docs/reference/nvn-objects.md#float-blend-clamp-nvncommandbuffersetfloatblendclamp)).
- 6 of its 7,568 compute shaders run a block with subgroup operations at a loop exit ([A loop exit's subgroup block run by the lanes of every iteration together](../../../docs/reference/shaders.md#a-loop-exits-subgroup-block-run-by-the-lanes-of-every-iteration-together)): found by a translator A/B, not by a picture.
- A first-run prebuild wrote 15,764 pulling bases to `pso_archive/p*.mtl4a` without opening them in the same session, leaving gameplay draws waiting on `pulling base not made yet` ([Prebuilt pipeline archives not opened during the first run](../../../docs/reference/shaders.md#prebuilt-pipeline-archives-not-opened-during-the-first-run); [GitHub issue #3030](https://github.com/seedds/nxnative/issues/3030)).

## Open

- Gameplay beyond the first minutes of the forest path: the village, combat, the menus in play, sound by ear.
- The red line left in play, once: `nvnCommandBufferSetFloatBlendClamp 1` (as on [PRAGMATA](../0400C76024710000/README.md)), a platform limit that changes nothing drawn over the opening (above); a scene with very bright additive effects could still overflow a half-float target.
- One run with the build's host froze at frame 5351 (93 s), as New Game loaded, under `DM_NVN_MAGSCAN` and a frame 0 pass dump; the next run with the same scan went through. Not reproduced.
- The iPhone / pre-Apple10 GPUs: no IPA has been built locally. Its 7,225 LDTRAM pixel shaders use MSL 4.0 `vertex_value<float4>` on Apple10+ GPUs (M5 / M6 / A19) and fall back to the MSL 3.2 single-pass mesh path (`<key>_bm` + `<key>_bpv`, [LDTRAM](../../../docs/reference/shaders.md#ldtram-an-attribute-at-each-vertex-of-the-triangle); [#3102](https://github.com/seedds/nxnative/issues/3102), [#4199](https://github.com/seedds/nxnative/issues/4199)) on Apple7–9 GPUs (M1–M4, A14–A18). The M4 Mac retest is described [above](#found-on-this-game). A retest on iPad remains open.
- The prewarm list (`pso_manifest.tsv`) is empty.
