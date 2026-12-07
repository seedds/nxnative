# LEGO Harry Potter Collection (`010052A00B5D2000`)

Update 1.0.1 (`v65536`) uses Nintendo SDK 5.4.0 and NVN. The collection launcher, Years 1–4, and Years 5–7 each load as an NRO.

## What it needs

- The [profile](game.tsv) loads `main` and `sdk`. The packer collects all three NROs through the RomFS registration file. The NPDM declares zero system resource. The game opens a 3.14 GiB heap in the 3.25 GiB heap region, and the launcher and both games set zero-to-one depth.
- The shader split finds 7,294 unique keys. The four `.DATNX` archives provide 1,469 Years 1–4 and 5,440 Years 5–7 shaders. The NROs contribute 372 shaders and the launcher pack contributes 13. All 7,294 shaders compile for Mac and iOS.

## Found on this game

- **Resolved** — [TT Games / Double Eleven DATNX gameplay shaders](../../../docs/reference/packing.md#tt-games--double-eleven-datnx-gameplay-shaders-are-missing) and [uncompressed launcher pack members](../../../docs/reference/shaders.md#uncompressed-pkdswitch-members).
- **Resolved** — [Depth mode warnings when the game replaces its NVN device](../../../docs/reference/shaders.md#depth-mode-reset-across-nvndeviceinitialize).

## Mac playtest

In the collection launcher, select the left cover for Years 1–4 or the right cover for Years 5–7, then press **A**. At the game's title screen, press **A**, choose **New Game**, then choose and confirm a save slot. The opening cinematic plays before the first level.

On an Apple M6 running macOS 27.2.1, Years 1–4 rendered the opening cinematic and Years 5–7 reached the playable playground with both characters, scenery and HUD. Both games wrote local saves and produced non-silent audio. The tests used a 256 MiB alias region, matching the profile's iOS layout.

## Open

- Playable levels in Years 1–4, later levels in Years 5–7, local co-op, and iPhone and iPad gameplay.
