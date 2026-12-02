# Wingspan (`0100E05011350000`)

Switch update 1.7.723 (`v4063232`), Unity 6000.0.58f2 IL2CPP with FMOD, Nintendo SDK 20.5.15 and NVN. The [game profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

- The NPDM declares 16 MiB of system resource. During the first 15 seconds in `nnMain`, Unity's regions reached +2.35 GiB against the profile's 4.375 GiB alias region. The existing [SDK node-area rule](../../../docs/reference/memory.md#the-sdks-address-region-node-area) matched. The optional Unity `ALLOC_BUCKET` matcher left the original reservation in place because the name reference used a different register. The startup reservations fit without that cut.
- The game sets NVN depth to near = 0. The profile uses that mode for offline pipeline bases.
- The standard shader split found 3,483 stages in Unity data and `main`. All compiled for the Mac with zero unresolved binding slots. The development pipeline prebuild produced 1,665 bases and left 13 pairs for the draws, with zero failures.

## Mac testing

On an Apple M6 Mac mini with macOS 27.2.1 and Xcode 27.2 (27B52), a fresh save reached the title and the first-turn prompt of a local Custom Game. The 32-second board check enforced the 4.375 GiB alias limit, rendered the board, and committed saves. The host reported add-on licenses 1, 2 and 10. They have no separate RomFS content. The two rendered runs had no crash, missing shader, or red diagnostic. Stereo output produced non-silent 48 kHz PCM, with underruns in the first ten seconds and zero afterward.

From the title, press A (J on the Mac) for **Play**, then A for **Custom Game**. Press Y (I on the Mac) to start with the default players.

## Open

- Full matches, save reload, DLC gameplay, online play, the base-only package and iOS remain untested. Final Mac and iOS packages were skipped.
