# Shovel Knight: Treasure Trove (`010057D0021E8000`)

The [profile](game.tsv) registers Switch update 4.2 (`v458752`) over the base NSP. It uses Nintendo SDK 6.5.0, NVN 53.310 and the SDK audio renderer. The shared host loads `main`, `subsdk0` for GLSLC and `sdk`.

## Memory and shaders

- The NPDM declares zero system resource memory. Startup requested a 3.14 GiB heap and fit in the profile's 3.25 GiB heap region.
- The NSP script captures 36 GLSLC programs at startup. The [shader map](shader_map.tsv) and [program pairs](shader_pairs.tsv) describe 36 vertex and 36 pixel stages. Metal 32023.922 compiled all 72 stages on chain `cb83384d4e4b`, and the development prebuild made all 36 pipeline bases. The splitter reproduced the registered tables and the tested shader package.

## On the Mac

The HUD-enabled development run on Apple M6, macOS 27.2.1 (26B131), Xcode 27.2 (27B52), rendered the title, campaign selection, the Shovel of Hope intro and standing gameplay in Plains of Passage. It wrote a fresh save and exited cleanly with zero runtime `[RED]` lines. The 300-frame sample ending at frame 16,800 had 16.67 ms median and 16.68 ms p95 frame time. The audio renderer produced non-silent output, with device underruns confined to the first 2,000 callbacks.

A 24-second restart reopened the saved profile and reached the intro using the registered shader map and matching generated tables. The run logged zero runtime `[RED]` lines, audio underruns or display-link stalls.

On a Mac keyboard, J is Switch A. Confirm the display setup on first launch. At the title menu select **Start Game**, then **Shovel of Hope**. Create a profile and select that slot again to start the campaign. The intro advances to Plains of Passage.

## Open

- The longer windowed run logged five 135–137 ms frames when the macOS display link stopped delivering callbacks and the host retried it. The trigger for the callback silence on this Mac is unconfirmed. [Display-link rescue](../../../docs/reference/frame-rate.md#a-display-link-tried-again-after-a-rescue-stays-silent)
- Final Mac app and iOS IPA builds were skipped. The base package alone, later levels, other campaigns and modes, and iPhone and iPad play remain untested.
