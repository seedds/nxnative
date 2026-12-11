# Unavowed (`0100C18014DC0000`)

Switch update 1.1.0 (`v65536`), Adventure Game Studio with bgfx on Vulkan 1.0, Nintendo SDK 10.4.1. The [game profile](game.tsv) loads `main` and `sdk` and uses the shared Vulkan and audio paths. The Mac development host booted from a fresh save and opened the title screen, controls tutorial and opening rooftop scene in a 110-second run. It logged no `[RED]` lines, no skipped draws and no audio underruns in the first 20,000 callbacks.

## Frame rate

Displayed FPS on an Apple M6 Mac mini with 16 GB RAM, macOS 27.2.1 and Xcode 27.2. The game rendered at 1280×720 in a 2560×1440 drawable with audio and the Metal HUD enabled. Each sample measures 600 displayed frames with the game's default frame pacing.

| Scene | Displayed FPS | Vulkan draws per frame | Vulkan copies per frame | Vulkan submits per frame |
|---|---:|---:|---:|---:|
| Title menu | 60.7 | 28 | 28 | 39 |
| Controls tutorial | 60.1 | 139 | 139 | 150 |
| Opening rooftop scene | 60.9 | 66 | 65 | 78 |

### Controls tutorial slowdown

**Resolved.** Before the fix, the Controls tutorial ran at 47.5 FPS (81 empty display-link ticks over one steady 300-frame interval; 48.5 presents/s in a covered window with clock pacing). Disassembly of `main` 1.1.0 (`+0x1ef1c0`) and per-submission timing showed bgfx's `BufferVK::update` staging every 32-byte dynamic buffer update through a one-time `vkCmdCopyBuffer` + `vkQueueSubmit` (`+0x1ef498`) + `vkQueueWaitIdle` (`+0x1ef4ac`) — 139 times per frame, plus 7 empty barrier-only submits, all arriving with the Metal queue already idle. Each 32-byte copy paid ~144 µs of Metal round-trip (~69 µs queued, ~19 µs GPU, ~54 µs completion dispatch, ~4 µs guest wake), totaling ~20.1 ms/frame vs ~1.2 ms/frame for all four render passes.

Completing empty submits and small (≤ 1 MiB) idle-queue buffer-only transfers directly on shared buffer memory in `vkQueueSubmit` ([Synchronous small Vulkan buffer copies stall on Metal command-buffer round-trips](../../../docs/reference/rendering.md#synchronous-small-vulkan-buffer-copies-stall-on-metal-command-buffer-round-trips)) raised the Controls tutorial from 47.5 FPS to 60.1 FPS (900 steady frames in 14.982 s, 0 additional empty display-link ticks, 0 merged drops, 0 `[RED]` lines with audio and the Metal HUD enabled).

To reproduce, use the Mac development run command with a fresh test save and `DM_SAVE_SYNC=0`. Open **New Game** and idle on **Tutorial: Controls** (`DM_KEYS='22:L1.0/1.0~0.9,23.15:L-0.8/-0.8~0.14,23.55:A'`, `DM_WINDOW_TOP=1`). [Mac development build and run](../../../docs/development.md#a-mac-only-build-for-development)

The original FPS log and the follow-up logs are in `run/opening/`, `run/fps-diagnosis-link/`, `run/fps-diagnosis-no-hud/`, and `run/fps-diagnosis-tutorial-sample/` under the local build folder.

## Mac controls

Move the cursor with WASD or the left stick. Use the arrow keys or D-pad to jump between buttons and hotspots. Press J (A) or K (B) to select. Choose **New Game**, then **Exit Tutorial** to enter the opening scene.

## Found on this game

- **Resolved: the packer needed a boot capture for shaders already in `main`.** The offline reader found 21 records containing 20 unique SPIR-V modules. All 20 matched the boot capture byte for byte and translated for the Mac. The capture boot took 21 seconds on the test Mac. [Vulkan shaders in bgfx v6 and v8 records](../../../docs/reference/shaders.md#vulkan-shaders-in-bgfx-v6-and-v8-records)
- **Resolved: Controls tutorial dropped to 47.5 FPS from 139 synchronous 32-byte `vkCmdCopyBuffer` submits per frame.** [Synchronous small Vulkan buffer copies stall on Metal command-buffer round-trips](../../../docs/reference/rendering.md#synchronous-small-vulkan-buffer-copies-stall-on-metal-command-buffer-round-trips)

## Open

- Later scenes and save reload remain untested. Final Mac app and iOS IPA builds were skipped, and iOS device behavior remains unverified.
