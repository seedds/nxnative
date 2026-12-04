# Horizon Chase 2 (`0100001019F6E000`)

Switch update 1.6.9 (`v524288`) uses Unreal Engine 4.27, FMOD and NVN from Nintendo SDK 14.3.1. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The existing NRO loader collects five modules from the game's NRR files, including Epic Online Services and the KITT support modules.

## Build and memory

The Mac development build decoded 3,424 LZ4 shader records across two shader code archives in the game's Unreal pak. The shader split produced 3,313 distinct stages and all compiled for Metal. The game selects near-zero depth in NVN. The existing Unreal allocator and SDK address-region rules matched this build.

The NPDM declares 80 MiB of system resource. Unreal asks for 60 GiB of virtual address space, then `kitt_support-Switch-shipping.nro` separately reserves 512 MiB. In a Mac boot limited to the profile's 4.375 GiB alias region, the shared host cap gave Unreal 4.0625 GiB and the KITT reservation did not fit. Only EOS and the KITT support module loaded. With `-SwitchVirtualAddressSpaceSize=3584`, Unreal reserved 3.5 GiB, KITT reserved its 512 MiB, and all five NROs loaded. The two reservations ended 318 MiB below the alias limit, and the boot reached the frame loop with zero `[RED]` diagnostics. This uses Unreal's startup option to accommodate the smaller address-space layout. [Unreal's engine address region](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options)

## Mac testing

On 2026-12-05, the Mac development host booted from an empty save, played the opening movies and entered the introductory race after the player accepted the first-run agreement. The Apple M6 Mac mini ran macOS 27.2.1 with Xcode 27.2 (27B52), the 3.5 GiB budget, a 2560×1440 drawable, the Metal HUD and audio. The first 10-second driving sample averaged **30.0 on-screen FPS**, with a median frame interval of 33.33 ms and zero discarded presents. A second 10-second driving sample averaged **29.0 FPS** and included a 267 ms display interval during first-use pipeline and shader-library creation. The race produced no `[RED]` diagnostics during those samples.

The standalone base version, later races, online play and iOS devices remain unverified. Final Mac and iOS packages were skipped.

## Running on the Mac

Use `--platform mac --title-id 0100001019F6E000` with the [NSP build script](../../../scripts/build_ipa_from_nsp.py), then run the command it prints. A fresh save shows the license agreement after the title screen. The player chooses whether to accept it.
