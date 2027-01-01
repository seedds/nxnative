# Istanbul: Digital Edition (`01008E700CAAC000`)

The [profile](game.tsv) registers Switch update 1.2.6 (`v524288`). It uses Unity 6000.0.58f2 IL2CPP, FMOD, Nintendo SDK 20.5.19 and NVN. The modules are `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Profile and startup

- The NPDM declares 16 MiB of system resource. Unity maps memory in the alias region. The startup probe reached +3.57 GiB. A normal Mac run reached +5.01 GiB at name entry, so a second run explicitly limited the region to 4.375 GiB with `DM_ALIAS_SIZE=0x118000000`. The tutorial loaded within that limit.
- The rewriter warns about `ALLOC_BUCKET` at `main+0x418ac4`. Unity passes the name in x0 to a settings wrapper at `main+0x41b87c`, which forwards it in x1 to the constructor at `main+0x423520`. `Data/boot.config` has no bucket overrides. The original allocation worked under the smaller limit.
- The game selects near depth zero, so `depth_mode zero` matches pipeline prebuild to live draws. All 898 Mac shader stages compiled (887 from Unity assets and 11 from `main`). Of 410 pairs, 397 built pipeline bases and 13 were left for live draws. None failed.

## Mac test

Run the development command printed by `scripts/build_ipa_from_nsp.py --platform mac`. On first launch select English with A and confirm with R. Press A in the name field, enter a local name and accept it. Choose **Play Tutorial** and press A to advance.

On an Apple M4 Pro the board, player panels and location highlights rendered through tutorial step 3 of 22. With the smaller alias region, the opening tutorial board averaged **60.0 FPS** over 600 consecutive on-screen intervals (`DM_NVN_TSV`, `@presented_ms`, frames 2300–2899). The game image was 1920 × 1080 in a 2560 × 1440 drawable. Neither windowed run logged runtime errors.

Testing stopped there. A full match, online play and iOS remain untested.
