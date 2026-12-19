# Batman: The Enemy Within (`0100E6300AA3A000`)

Switch update 1.0.3 (`v65536` over `v0`) uses Telltale Tool, Nintendo SDK 8.2.1, NVN and FMOD. The shared rewriter and host run `main` and `sdk` without title-specific patches. The 3.14 GiB heap fits the 3.25 GiB region. The game keeps NVN's default depth mode.

## Mac validation

On an Apple M6 with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52), the windowed development host reached Episode 1's interactive casino investigation with audio and the Metal HUD enabled. With a fresh save, press A at the title, select **Play Classic Edition**, **Use Default Choices** and **Start Episode 1**, then accept the brightness and blue Bat-Tech defaults.

The [Telltale effect pack reader](../../../docs/reference/shaders.md#telltale-effect-packs-in-ttarch2-archives) found all 69,672 shader keys in `BAT2_nx_Shaders_mem.ttarch2`. Chain `66275447bbe9` built 3,808 vertex and 65,864 pixel shaders for Mac with no unresolved binding slots or unfillable driver reads.

## Frame rate

**60 fps by default.** Choose 30 in **Frame rate** or set `DM_FPS_TARGET=30` in the development host. The game requests two 60 Hz ticks per frame at 1280 × 720. Its [present interval is the only limit](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode), so `present_interval display` and `fps_target 60` let the host use one tick at 60 and two at 30. This choice belongs to the game profile. Neither the SDK version nor the Telltale archive format establishes how a game advances time. No addresses or build-specific patches are required.

On the M6, the interactive casino table rendered 600 frames in 10 seconds at 60 fps, up from 300 at 30 fps. Median frame time fell from 33.37 to 16.66 ms. The 60 fps run rendered 10,800 frames over three minutes after loading (16.96 ms at p95). From the Bat-Tech choice through the casino, including loading, the 210-second runs averaged 59.8 and 29.6 fps respectively. The original 30 fps run had no prewarm list.

These are host frame counts from `DM_NVN_TSV`. The long 60 fps run used `DM_PRESENT_INTERVAL=display DM_FPS_TARGET=60` before adding the equivalent profile keys. macOS reported the window [covered](../../../docs/reference/frame-rate.md#a-covered-windows-presents-follow-the-hosts-clock) during the casino sample, so the host paced frames by its clock. [Drawable timestamps](../../../docs/reference/frame-rate.md#a-virtual-display-reports-every-drawable-without-a-presentation-time) were unavailable.

The story progressed at the same speed. From the first 76-draw frame of the recap, the cut to the surveillance monitors came at 78.00 seconds at 60 fps and 78.21 seconds at 30. The transition to the interactive casino view (156 to 587 draws) came at 172.15 and 172.56 seconds respectively.

For a repeatable comparison, start with a fresh save and the same prewarmed archive. Use `DM_KEYS=14:A,32:A,36:A,41:A,46:A,53:A` and compare seconds 70–100 in `DM_NVN_TSV`. This gave 1,800 frames with the 60 fps settings and 899 with the player's 30 fps cap. After aligning the audio at the start of the episode, four later samples of the volume envelope matched within 30 ms over 40 seconds.

Two retests used the rebuilt profile without frame-rate overrides. At seconds 70–90, the first averaged 54.7 fps as the window became visible again and the display link stalled (1,011 ms waiting for a drawable, 1.9 ms on the GPU). With screenshots off and the window still covered, the same interval averaged 59.9 fps.

## Pipeline prewarm

The bundled prewarm list contains the 264 distinct render pipelines recorded through the casino. At the original 30 fps, a second run with a fresh save and empty pipeline archive prepared all 264 from 236 shaders in 1.42 seconds. The first frame moved from 1.29 to 4.20 seconds. The main menu's first heavy frame fell from 987 to 55 ms and Episode 1's from 1,246 to 181 ms (the same 455 texture uploads). The second run covered the start of the episode and averaged 29.9 fps over 15 seconds after loading.

## Diagnostics and limits

- Both rates logged `[RED] color clear target 1 invalid`. The first three frames each issued four color clears with only one color target bound. The pass trace shows slot 0 cleared and the host ignores the unbound slot. No visible defect appeared.
- Audio started before pipeline preparation. In the original 30 fps tests, the first ten seconds logged 115 ms of silence from underruns without the list and 2,678 ms with it. At 60 fps, the audio capture run also logged 873 ms of underruns during episode loading. Neither 60 fps retest without audio capture reported underruns after startup.
- The original 30 fps run logged two [slow Metal residency commits](../../../docs/reference/memory.md#upload-retirement-can-block-metal-4-feedback) of 183 and 115 ms during scene changes. Both completed and play continued.
- Later gameplay, save reload, Shadows Edition, online features and the unpatched base game remain untested. Final Mac and iOS packaging and iPhone testing were skipped.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports **60 fps** on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main` (title, menu or intro only; gameplay remains untested).
