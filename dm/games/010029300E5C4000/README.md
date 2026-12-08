# The Stanley Parable: Ultra Deluxe (`010029300E5C4000`)

Switch update 1.10 (`v458752`) over the base game. Unity 2019.4.33f1 IL2CPP with FMOD, Nintendo SDK 13.3.2 and NVN 55.15. The modules are `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

- The NPDM declares 16 MiB of system resource. The game uses virtual address memory and makes no heap request in the startup probe. The profile keeps the Switch application pool and the standard 4.375 GiB alias region for iOS.
- Unity selects near-zero NVN depth at startup. `depth_mode zero` makes the offline pipeline bases use the same vertex entry as the live draws.
- The full controller layout gives the first-person camera a right stick.

## Files and shaders

The updated RomFS has 883 files, including 419 UnityFS bundles. The shared split finds 78,496 NVN programs under `Data/` and in `main`: 43,181 vertex, 35,292 pixel, 20 compute and 3 geometry. The development build uses the observed shaders in [`shader_seen.tsv`](shader_seen.tsv). It exercises the opening without compiling the complete catalog.

## Mac validation

- On an M6 Mac mini running macOS 27.2.1, update 1.10 reached Stanley's office. A right-stick input changed the camera view while standing in place. Over 20 seconds in the office after that input, the host measured 60.8 presented FPS, a median display interval of 16.67 ms and a p95 game frame time of 18.82 ms. The game used its own frame pacing and a 1920×1080 swap chain.
- The boot-only shader subset left the intro black with “Press … to Skip” visible. The log named missing vertex, pixel and compute libraries from the office load. With those shaders included, all 295 programs in the development build compiled, the office rendered and the retest logged no missing shader or crash. The expected partial-build diagnostics refer to the absent full-library uniform tables.
- FMOD opened stereo output and the callback reported zero underruns during the measurement. With `DM_ALIAS_SIZE=0x118000000`, the office fit in the 4.375 GiB alias region on the Mac. The live layout had about 499 MiB in gaps, with a largest gap of about 127 MiB.

## Mac route

Use `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac --seen-shaders` and run the printed command. On a fresh save, confirm the language, previous-play question, brightness, clock and accessibility prompts. Advance any clock dialogue with A. Let the opening run until the office camera responds. The right stick looks around and the left stick moves.

## Open

- Only the opening is in the Mac smoke test. Later routes, the complete shader catalog and iPhone/iPad gameplay remain unverified. Final Mac and iOS packages were skipped.
