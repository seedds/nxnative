# Guns of the Patriots (`0100D0B01C4F4002`)

Program 2 of [Metal Gear Solid 4](../0100D0B01C4F4000/README.md), update
1.4.4 (v393216), SDK 18.3.2. The game uses NVN with near depth zero and
FMOD. The NPDM has no system resource. The 2.61 GiB heap fits the
2.75 GiB heap region. No game-specific code changes are required.

## Launch and test

The standalone `launch_param` reproduces the launcher's 63 bytes for
the installed Japanese data, `-region jp -lan jp -selfregion JP -resolution 0 -launcherpath 0`.
A launch from program 0 supplies its own parameters.

Confirm the autosave notice with A. At the cemetery title screen press
Plus, move down five rows to Virtual Range and press A. Choose the second
option (start without loading a save), then press A at the prompt.
Check Snake, the HUD, distance markings and holographic targets. The
[triangle list restart fix](../../../docs/reference/rendering.md#restart-markers-in-direct-triangle-lists)
keeps stray triangles from crossing the scene.

## Found on this game

- The two `common/shaders/vfp_Switch.*.pak` archives supplied 983 distinct
  shaders and `main` supplied 15. All 998 compiled on the Mac.
- [Queue builder size getters](../../../docs/reference/nvn-objects.md#queue-builder-size-getters)
  covers the size requested at startup.

## Mac validation

On an M4 Pro, the launcher passed the same 63 bytes captured for standalone
boot. The game reached the Virtual Range and displayed Snake, the HUD,
the range markings and both rows of targets. Standing still at the spawn
point averaged 29.3 fps across frames 1801–3900 (seven 300-frame samples
at 28.5–29.8 fps). The earlier standalone run varied from 22.2 to 29.8 fps.
These are separate observations under varying system load. The queue
getter runs at setup and no speedup is attributed to it.

Campaign performance and later transitions remain untested.

**Open.** The linked run logged a skipped draw on entry to the range
(vertex stream 0 outside a tracked pool). Neither standalone run showed
it. Repeating the transition with the linked host started on program 2
and `DM_NVN_VLOG=1` showed the same scene and no red lines. The cause
and any visible effect are unknown. The warning is reported only once
per process, so it cannot establish a count of dropped draws.
