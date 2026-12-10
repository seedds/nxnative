# River City: Rival Showdown (`0100C0401921A000`)

The [profile](game.tsv) registers Switch update 1.0.4 (`v262144`). It uses Unity 2020.3.36f1 IL2CPP, FMOD, Nintendo SDK 14.3.0 and NVN 55.15. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

- The NPDM declares 16 MiB of system resource. StandardAllocator reserves 3.14 GiB and Unity creates more regions as it loads the opening. The startup probe reached +3.97 GiB, and loading the first encounter mapped pages as far as +4.52 GiB. The profile gives the alias region 4.875 GiB within a 5.5 GiB reservation. It keeps the original allocator request and uses the existing SDK rules for [node-area size](../../../docs/reference/memory.md#standardallocators-over-12-to-62-gb-of-address-space) and [region alignment](../../../docs/reference/memory.md#size-class-alignment-doubles-unitys-regions).
- The game selects near-zero NVN depth. `depth_mode zero` gives the prebuilt pipelines the vertex shader entry point that live draws use. The Unity shader splitter found 6,908 shaders in `Data/` and 11 in `main`. All 6,919 compiled for Mac with every binding slot decoded.

## Mac controls

Run the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. At the title, press Q and E together (L and R), then press J (A) to select **Rival Showdown**, **Solo**, a **New Game** slot and **Beginner**. Confirm and dismiss the save notice with J. Set `DM_METAL_HUD=1` to show the Metal HUD.

## Testing

- The Mac development host booted, created a fresh save and reached the first school-gate fight on an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2). The brief run verified menu input, save writes and stationary gameplay. The host exited cleanly with no `[RED]` lines.
- At a 2560 × 1440 drawable, on-screen presentations averaged **60.0 fps** over 7.0 seconds at the title and **59.8 fps** over 6.0 seconds standing in the opening fight. The 95th-percentile presentation interval was 16.67 ms in both samples. The game requested one refresh per present at 60 Hz.
- A 71-second repeat used `DM_ALIAS_SIZE=0x138000000` and `DM_STACK_SIZE=0x10000000` to reproduce the profile's compact layout on the Mac. The first fight reached +4.56 GiB in the live region table and averaged **59.9 fps** over 8.0 seconds. The host exited cleanly with no `[RED]` lines. Reusing the prepared pipelines cut startup audio underruns to 0.10 seconds of zero padding. The next 10,000 logged audio callbacks had zero underruns.
- Later gameplay, multiplayer, save reload, the base version and iOS gameplay remain unverified. Final Mac app and iOS builds were skipped.
