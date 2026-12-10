# Horizon Chase 2 (`0100001019F6E000`)

Switch update 1.6.9 (`v524288`) uses Unreal Engine 4.27, FMOD and NVN from Nintendo SDK 14.3.1. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The existing NRO loader collects five modules from the game's NRR files, including Epic Online Services and the KITT support modules.

## Build and memory

The Mac development build decoded 3,424 LZ4 shader records across two shader code archives in the game's Unreal pak. The shader split produced 3,313 distinct stages and all compiled for Metal. The game selects near-zero depth in NVN. The existing Unreal allocator and SDK address-region rules matched this build.

The NPDM declares 80 MiB of system resource. Unreal asks for 60 GiB of virtual address space, then `kitt_support-Switch-shipping.nro` separately reserves 512 MiB. In a Mac boot limited to the profile's 4.375 GiB alias region, the shared host cap gave Unreal 4.0625 GiB and the KITT reservation did not fit. Only EOS and the KITT support module loaded. With `-SwitchVirtualAddressSpaceSize=3584`, Unreal reserved 3.5 GiB, KITT reserved its 512 MiB, and all five NROs loaded. The two reservations ended 318 MiB below the alias limit, and the boot reached the frame loop with zero `[RED]` diagnostics. This uses Unreal's startup option to accommodate the smaller address-space layout. [Unreal's engine address region](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options)

## Mac testing

On 2026-12-05, the Mac development host booted from an empty save, played the opening movies and entered the introductory race after the player accepted the first-run agreement. The Apple M6 Mac mini ran macOS 27.2.1 with Xcode 27.2 (27B52), the 3.5 GiB budget, a 2560×1440 drawable, the Metal HUD and audio. The first 10-second driving sample averaged **30.0 on-screen FPS**, with a median frame interval of 33.33 ms and zero discarded presents. A second 10-second driving sample averaged **29.0 FPS** and included a 267 ms display interval during first-use pipeline and shader-library creation. The race produced no `[RED]` diagnostics during those samples.

The standalone base version, races beyond the introductory race and first Florida event, online play and iOS devices remain unverified. Final Mac and iOS packages were skipped.

## Frame rate

The Switch console and handheld profiles set `t.MaxFPS=30` in `HorizonChase2/Platforms/Switch/Config/SwitchDeviceProfiles.ini`. The game's settings offer no frame-rate control. `fps_target 60` uses the shared Unreal mechanism. The rewriter finds `t.MaxFPS` and `rhi.SyncInterval` by their registered names. The host gives them values of 60 and one refresh per present, including after the game reapplies its frame limit when loading a race. The profile contains no executable offsets. `DM_FPS_TARGET=0` restores the original game settings. [Unreal's frame limit and present interval](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name)

In the first Florida event in World Tour, the same save, car and straight-line input were used on the M6 Mac mini, with a 2560×1440 drawable. While waiting on the starting straight, a nine-second sample averaged 29.9 FPS at stock settings and 59.8 FPS with the profile default. The 5.5-second acceleration sample averaged 59.1 FPS with the profile default. Median frame interval fell from 33.33 ms to 16.67 ms. The race clock advanced 9.70 s and 9.60 s respectively across about ten seconds of wall time, and the car reached 228 km/h after about six seconds of throttle in both runs. There were no `[RED]` diagnostics.

## Running on the Mac

Use `--platform mac --title-id 0100001019F6E000` with the [NSP build script](../../../scripts/build_ipa_from_nsp.py), then run the command it prints. A fresh save shows the license agreement after the title screen. The player chooses whether to accept it.
