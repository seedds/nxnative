# Unavowed (`0100C18014DC0000`)

Switch update 1.1.0 (`v65536`), Adventure Game Studio with bgfx on Vulkan 1.0, Nintendo SDK 10.4.1. The [game profile](game.tsv) loads `main` and `sdk` and uses the shared Vulkan and audio paths. The Mac development host booted from a fresh save and opened the title screen, controls tutorial and opening rooftop scene in a 110-second run. It logged no `[RED]` lines, no skipped draws and no audio underruns in the first 20,000 callbacks.

## Frame rate

Displayed FPS on an Apple M6 Mac mini with 16 GB RAM, macOS 27.2.1 and Xcode 27.2. The game rendered at 1280×720 in a 2560×1440 drawable with audio and the Metal HUD enabled. Each sample measures 600 displayed frames with the game's default frame pacing.

| Scene | Displayed FPS | Vulkan draws per frame | Vulkan copies per frame | Vulkan submits per frame |
|---|---:|---:|---:|---:|
| Title menu | 60.7 | 28 | 28 | 39 |
| Controls tutorial | 47.5 | 139 | 139 | 150 |
| Opening rooftop scene | 60.9 | 66 | 65 | 78 |

### Controls tutorial slowdown

**Open.** On the Mac, the tutorial produces more small submissions and copies per frame than either adjacent scene. Over one steady 300-frame tutorial interval, the display link recorded 81 additional ticks without a fresh frame and zero merged drops. The pipeline count stayed at eight throughout that interval.

- **HUD and pacing check.** With the HUD off and the window covered, the host fell back to clock pacing. The same tutorial page made 600 Vulkan presents in 12.376 s (48.5 presents/s). This is a game-side present count in a covered window.
- **Thread samples.** In a four-second macOS `sample` of the visible tutorial with the HUD off, 1,322 of 1,579 guest main-thread samples (83.7%) were inside `vkQueueWaitIdle`. A separate HUD-on title-menu sample also spent most of its samples there (1,228 of 1,444). The dominant sampled guest caller PCs in the 1.1.0 `main` were `+0x1ef498` for `vkQueueSubmit` and `+0x1ef4ac` for `vkQueueWaitIdle`. The submit stack reached the buffer-to-buffer copy encoder.
- **Host path.** `vkQueueSubmit` replays the guest commands into a Metal command buffer and commits it. `vkQueueWaitIdle` waits on the last submission serial. The Metal completion handler publishes that serial after writing query results and wakes the waiter. [Shared Vulkan queue implementation](../../gfx/vk/hle_vk.m)
- **What is still unknown.** Waits per frame and the time spent queued in Metal, running on the GPU, processing completion and waking the guest remain unmeasured. The Switch FPS for this page is also unknown. To isolate the cost, count waits by caller and time commit, GPU start and end, completion publication and guest wake on the same serial in the title menu and tutorial. Keep the Vulkan queue-idle and query-visibility semantics in any comparison.

To reproduce, use the Mac development run command with a fresh test save and `DM_SAVE_SYNC=0`. Open **New Game** and idle on **Tutorial: Controls**. The follow-up runs used `DM_KEYS='22:L1.0/1.0~0.9,23.15:L-0.8/-0.8~0.14,23.55:A'` after a fresh launch. Use `DM_WINDOW_TOP=1` for a visible run. For displayed FPS, time the intervals between the host's `over 300 frames shown` records. Use the `[vk] frame` records for draw, copy and submit counts. Run `sample <pid> 4 1` in a separate interval from the FPS measurement. [Mac development build and run](../../../docs/development.md#a-mac-only-build-for-development)

The original FPS log and the follow-up logs are in `run/opening/`, `run/fps-diagnosis-link/`, `run/fps-diagnosis-no-hud/`, and `run/fps-diagnosis-tutorial-sample/` under the local build folder.

## Mac controls

Move the cursor with WASD or the left stick. Use the arrow keys or D-pad to jump between buttons and hotspots. Press J (A) or K (B) to select. Choose **New Game**, then **Exit Tutorial** to enter the opening scene.

## Found on this game

- **Resolved: the packer needed a boot capture for shaders already in `main`.** The offline reader found 21 records containing 20 unique SPIR-V modules. All 20 matched the boot capture byte for byte and translated for the Mac. The capture boot took 21 seconds on the test Mac. [Vulkan shaders in bgfx v6 and v8 records](../../../docs/reference/shaders.md#vulkan-shaders-in-bgfx-v6-and-v8-records)

## Open

- Later scenes and save reload remain untested. Final Mac app and iOS IPA builds were skipped, and iOS device behavior remains unverified.
