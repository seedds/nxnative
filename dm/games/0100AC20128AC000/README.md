# CHRONO CROSS: THE RADICAL DREAMERS EDITION (`0100AC20128AC000`)

Update 1.0.3 (`v262144`). The collection has three AArch64 programs. All use SDK 13.3.0 and NVN 55.15. The launcher opens either title with [`oe::ExecuteProgram`](../../../docs/reference/services.md#multi-program-applications-oeexecuteprogram), with zero bytes of launch parameters. The programs share the collection's save directory.

| Program | Mac smoke test on Apple M6, macOS 27.2.1 |
|---|---|
| 0, collection launcher | 59.5 FPS displayed over 10 seconds on the selection screen |
| 1, [Chrono Cross](../0100AC20128AC001/README.md) | 59.9 FPS submitted over 9 seconds in the first controllable room while macOS marked the window covered |
| 2, [Radical Dreamers](../0100AC20128AC002/README.md) | 60.0 FPS displayed over 10 seconds in the opening story |

The [profile](game.tsv) lists both siblings in `programs`. Each uses `main sdk` and a 4 GiB reservation. The NPDMs declare zero system resource. The Mac development build extracted and rewrote all three programs and compiled all 73 shader entries with Xcode 27.2 and Metal 32023.922.4. The split found 4 entries for the launcher, 63 for Chrono Cross and 6 for Radical Dreamers.

## Mac input

Press A on Chrono Cross, or Down then A from the initial selection to start Radical Dreamers. Hold L+R+ZL+ZR+Plus to return from Chrono Cross. The smoke test launched both titles through the collection menu and returned from Chrono Cross to it.

## Found on this game

- [Fullscreen program hand-over leaves the window covered on the Mac](../../../docs/reference/services.md#fullscreen-program-hand-over-leaves-the-window-covered-on-the-mac) ([GitHub issue #4485](https://github.com/seedds/nxnative/issues/4485)).

## Open

- Final Mac app packaging and iOS build and device testing were skipped for this bring-up. Playtesting covered the openings of both titles.
