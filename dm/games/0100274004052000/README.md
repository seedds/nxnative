# PAYDAY 2 (`0100274004052000`)

The [profile](game.tsv) selects the Switch update 1.1.0 (`v65536`). It runs the Diesel engine with Nintendo SDK 3.5.1, NVN graphics and Wwise audio. It loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The rewriter uses its shared rules without per-build cuts.

## Shaders

`assets/bundle_db.blb` maps Diesel resource type hashes to asset IDs. Its seven shader library IDs appear in `stream_default_h.bundle`, whose zlib chunks unpack the range tables for the numbered bundles. `diesel_bundle.py` reads only those resources. The existing BNSH reader extracts 767 vertex and pixel pairs, 1,534 distinct stages, from them. The Mac development build compiled every stage. The extracted keys include all 26 keys captured by the host through the startup movie.

## Address space

The NPDM declares 16 MiB of system resource, and the startup heap request is 64 MiB. Diesel reserves 16 GiB of virtual address space at offset `0x6000000` in the alias region. The first 15 seconds mapped about 1.90 GiB there. The Mac host's standard 64 GiB alias region covers it. The reservation extends past both the profile's 4.375 GiB iOS fallback and the host's 16 GiB iOS probe. An iOS build and device validation remain open. [Alias region sizing](../../../docs/reference/memory.md#the-macs-alias-region-is-the-switchs-64-gb)

## Mac smoke test

The development host on Apple M6 with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52) rendered the opening movie, loaded the briefing and reached the offline Bain: The Basics tutorial. On a fresh save, press Plus during the opening sequence and X at the briefing's Ready prompt. Standing at the tutorial spawn, the game submitted 899 frames over 30 seconds at 1600×900, averaging 30.0 fps with a 35.4 ms 95th-percentile frame time. The game requested two refresh intervals per frame on the 60 Hz display. The run logged no `[RED]` diagnostics. Final packaging, longer play, multiplayer and the standalone base build were outside this check.
