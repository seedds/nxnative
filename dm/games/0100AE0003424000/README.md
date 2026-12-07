# Shantae: Half-Genie Hero (`0100AE0003424000`)

Switch update 1.05 (`v327680`) uses WayForward's engine, FMOD, Nintendo SDK 1.4.0 and NVN 53.313. The host loads `main`, the SDK's NVN driver (`subsdk0`), `nn::sf` (`subsdk1`), NintendoSDK_movie (`subsdk3`) and `sdk`.

## What it needs

- The 3.5 GiB reservation leaves a 2.75 GiB heap region, which fits the 2.62 GiB request observed at boot. The profile's application pool follows the host's accounting for the 532 MiB of BSS in `main`. The NPDM declares zero bytes of system resource.
- The existing GLSLC scanner finds 786 unique shaders in `_wfshaders.pak` (394 vertex and 392 pixel). All 786 compiled for Mac and iOS with zero unresolved bindings. `global.pak` identifies the RomFS.

## Mac playtest

On an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2), the publisher movie played through to the title screen, a fresh game wrote `data0.sav`, and Shantae responded to a jump in the opening lighthouse. One standing 300-frame sample had a median frame time of 16.67 ms and a p95 of 16.69 ms. The host reported stereo audio output with zero underruns in its periodic samples.

The packaged Mac app passed signature verification and reached the title screen with `DM_ALIAS_SIZE=0x10000000`, the profile's iOS alias size.

Run the command printed by `scripts/build_ipa_from_nsp.py --platform mac` with `DM_METAL_HUD=1`. Press J (A) at the title. On the first run, confirm **Nope** at the eShop prompt, then choose an empty slot, **Shantae**, and **New Game**. Control begins in the lighthouse. K (B) jumps.

## iOS build

The unsigned IPA passed archive integrity and resource checks, including the five modules embedded in its arm64 executable.

## Open

- The host logs one `nvnDeviceWaitForError` lookup at boot, also observed in [Rayman Legends](../01005FF002E2A000/README.md#rendering). The game continued into gameplay and the log showed no missing shaders or GPU errors during the check.
- Later areas, other modes, save reload, the base version and iPhone and iPad gameplay remain untested.
