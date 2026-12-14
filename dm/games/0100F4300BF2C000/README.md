# New Pokémon Snap (`0100F4300BF2C000`)

The [profile](game.tsv) covers update v262144 (2.0.1), Bandai Namco's engine with Wwise, Nintendo SDK 10.8.2 and NVN. It loads `main` and `sdk` without game patches.

## What it needs

The game's virtual memory regions reached 4.46 GiB into the alias space during the boot check and 4.504 GiB in the first camera lesson. Both exceed the provisional 4.375 GiB layout. The profile reserves 5 GiB for aliases and keeps the original heap and stack sizes. The game sets near depth to zero at boot.

## Found on this game

- [Shader databases in little-endian DRP packs](../../../docs/reference/shaders.md#shader-databases-in-little-endian-drp-packs) (resolved). The initial split found just eight stages in main. The 2,626 shader databases in `nx/Pack/Resident/master/Resident.drp` and `resource/nx/resource.drp` added 3,482 unique stages, covering all 66 missing keys from the early boot log. All 3,490 stages built for Mac.
- [A pipeline lookup aborts after its archive file was removed](../../../docs/reference/rendering.md#a-pipeline-lookup-aborts-after-its-archive-file-was-removed) (resolved). The second start compacted the first one's 20 small archive files and aborted about 7 s later, at the first draw that wanted a base from one of them.

## Mac testing

On a fresh save, press A at the autosave notice, choose the text and voice languages and appearance, then select Yes. Advance the camp and lab conversations with A until Rita asks you to line up the camera with Pikachu.

The Mac development host ran with a 5 GiB alias region (`DM_ALIAS_SIZE=0x140000000`), the Metal HUD and a 60 Hz display on an Apple M4 Pro, macOS 27.2.1, Xcode 27.2 (27B52). Captures were 1920×1080. The opening camp sequence averaged 59.4 FPS over 33.6 seconds and the stationary Pikachu camera lesson averaged 59.7 FPS over 15.1 seconds, from positive `@presented_ms` intervals. The run logged no `[RED]` lines. A repeat split with the checked-in profile reproduced the tested shader packages and tables byte for byte.

## Open

Camera aiming, taking and scoring photos, later courses, save reload and iOS remain untested. The test used the Mac development host only.
