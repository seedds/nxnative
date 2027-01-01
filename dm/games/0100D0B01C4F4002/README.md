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
- [A vertex stream bound past its memory pool](../../../docs/reference/rendering.md#a-vertex-stream-bound-past-its-memory-pool):
  MGS4 double-buffers its 3 MiB dynamic VFX vertex stream inside an
  `0x810000`-byte physical pool and uploads its indices via
  `CopyBufferToBuffer`, causing 52–68 indexed soft-particle draws to be
  skipped on every odd frame (flickering smoke, [GitHub issue #4345](https://github.com/seedds/nxnative/issues/4345)).
  `vbuf_pool_prefix()` binds the mapped pool tail so all odd-frame draws
  execute cleanly with zero `[RED]` lines.

## Frame rate

Program 2 targets 60 fps. The engine reads `[FPSLimiter]` from
`config/mgs4.scalability_NX.ini` at startup. [ini_defaults.tsv](ini_defaults.tsv)
sets the unique `FPS_NX` integer from 30 to 60 in the staged image. NVN
still requests interval 2, so [game.tsv](game.tsv) uses display pacing
with a 60 fps cap. Both settings belong to this program. Neither depends
on a code address or build ID. The original image stays untouched.

On an M4 Pro in the Virtual Range, display pacing alone gave 30.0 fps
and the INI change alone gave 29.8 fps. With both, four consecutive
300-frame samples at spawn measured 59.4, 59.4, 60.0 and 59.8 fps.

The staged image also ran at 59.0–59.4 fps while testing the camera.
With the same image, `DM_FPS_TARGET=30` restored 29.5–29.8 fps.
The engine clock (1.4.4 `main+0x2367b9d0`, inspected only for this test)
advanced 8.00 s at 30 fps and 7.95 s at 60 fps over approximately eight
wall-clock seconds each. The frame delta at `main+0x2367b910` fell from
about 33.4 ms to 16.7 ms.

**Camera sensitivity.** At the default speed of 5, full right stick for
0.70 s turned the camera about twice as far at 60 fps. A 0.35 s hold at
60 fps gave roughly the original 0.70 s view. The game has a normal
camera speed setting under Options → Camera Controls. Lower it if needed.
The profile leaves player settings alone. Campaign timing remains untested.

## Mac validation at the original 30 fps

On an M4 Pro, the launcher passed the same 63 bytes captured for standalone
boot. The game reached the Virtual Range and displayed Snake, the HUD,
the range markings and both rows of targets. Standing still at the spawn
point averaged 29.3 fps across frames 1801–3900 (seven 300-frame samples
at 28.5–29.8 fps). The earlier standalone run varied from 22.2 to 29.8 fps.
These are separate observations under varying system load. The queue
getter runs at setup and no speedup is attributed to it.

Campaign performance and later transitions remain untested.

**Resolved.** The skipped vertex stream 0 draws (reported once per process
on entry to the range and during Act 1 gameplay) were the odd-frame dynamic
VFX draws fixed by [A vertex stream bound past its memory pool](../../../docs/reference/rendering.md#a-vertex-stream-bound-past-its-memory-pool);
a 6-frame Act 1 Ground Zero pass dump after the fix logged 0 skipped draws
and 0 `[RED]` lines (53–70 odd-frame draws bound via `vbuf_pool_prefix`).
