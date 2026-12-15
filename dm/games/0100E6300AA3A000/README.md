# Batman: The Enemy Within (`0100E6300AA3A000`)

Switch update 1.0.3 (`v65536` over `v0`) uses Telltale Tool, Nintendo SDK 8.2.1, NVN and FMOD. The shared rewriter and host run `main` and `sdk` without title-specific patches. The 3.14 GiB heap fits the 3.25 GiB region. The game keeps NVN's default depth mode.

## Mac validation

On an Apple M6 with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52), the windowed development host reached Episode 1's interactive casino investigation with audio and the Metal HUD enabled. With a fresh save, press A at the title, select **Play Classic Edition**, **Use Default Choices** and **Start Episode 1**, then accept the brightness and blue Bat-Tech defaults.

The [Telltale effect pack reader](../../../docs/reference/shaders.md#telltale-effect-packs-in-ttarch2-archives) found all 69,672 shader keys in `BAT2_nx_Shaders_mem.ttarch2`. Chain `66275447bbe9` built 3,808 vertex and 65,864 pixel shaders for Mac with no unresolved binding slots or unfillable driver reads.

## Frame rate

The game requests two 60 Hz ticks per frame at 1280 × 720. The first run rendered 30.0 fps in the main menu and 30.0 fps at the casino table (300 frames in each 10-second sample). From the Bat-Tech selection through the casino, including loading, it averaged 29.6 fps over 210 seconds (6,214 frames, median 33.34 ms). These are host frame counts from `DM_NVN_TSV`. [Drawable timestamps](../../../docs/reference/frame-rate.md#a-virtual-display-reports-every-drawable-without-a-presentation-time) were unavailable throughout the run.

The bundled prewarm list contains the 264 distinct render pipelines recorded through the casino. A second run with a fresh save and empty pipeline archive prepared all 264 from 236 shaders in 1.42 seconds. The first frame moved from 1.29 to 4.20 seconds. The main menu's first heavy frame fell from 987 to 55 ms and Episode 1's from 1,246 to 181 ms (the same 455 texture uploads). The second run covered the start of the episode and averaged 29.9 fps over 15 seconds after loading.

## Diagnostics and limits

- Both boots logged `[RED] color clear target 1 invalid`. The first three frames each issued four color clears with only one color target bound. The pass trace shows slot 0 cleared and the host ignores the unbound slot. No visible defect appeared.
- Audio started before pipeline preparation. The first ten seconds logged 115 ms of silence from underruns without the list and 2,678 ms with it. Subsequent audio reports in both runs showed zero underruns.
- The longer run logged two [slow Metal residency commits](../../../docs/reference/memory.md#upload-retirement-can-block-metal-4-feedback) of 183 and 115 ms during scene changes. Both completed and play continued.
- Later gameplay, save reload, Shadows Edition, online features and the unpatched base game remain untested. Final Mac and iOS packaging and iPhone testing were skipped.
