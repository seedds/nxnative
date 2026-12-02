# WITCH ON THE HOLY NIGHT (`0100751018DBA000`)

Switch update 1.0.3 (`v196608`), Nintendo SDK 14.3.0, NVN. The Mac development host reached the English prologue on an Apple M6 Mac mini (`Mac18,5`, macOS 27.2.1).

## What it needs

- The [profile](game.tsv) loads `main`, `subsdk0` (GLSLC), `subsdk1` (NintendoSDK_movie) and `sdk`. The NPDM declares zero system resource, so the profile uses the standard 4 GB address-space layout with virtual address memory disabled.
- The shader split finds 77 stages in the update, 60 from the loose BNSH files under `shader/` and 17 embedded in `main`. All 77 built with Xcode 27.2. The large `.mrg` texture archives use the [existing NXCX scanner](../../../docs/reference/shaders.md#a-large-nxcx-texture-archive-stalls-the-shader-split).

## Mac validation

Run `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`, then run the command it prints with `DM_METAL_HUD=1`. A fresh save starts in the opening sequence. Press A when the prologue pauses to advance the text.

A 70-second run reached the English narration at 1920×1080 and advanced through several lines, with no crash, `[RED]` line, or missing shader. The host reported a median frame time of 16.67 ms during the prologue.

Both audio outputs logged underruns in their first 2,000 callbacks. A 15-second repeat reproduced the counters and captured over 14 seconds of all-zero PCM from each output. The gameplay run rendered non-silent audio later and logged zero underruns in the next 10,000 callbacks per output.

## Open

- The base build alone, later scenes, and other languages were outside the Mac smoke test. The packaged Mac app and iOS build and device validation were skipped for this port.
