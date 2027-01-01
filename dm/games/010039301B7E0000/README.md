# ACE COMBAT 7: SKIES UNKNOWN DELUXE EDITION (cartridge, `010039301B7E0000`)

The 1.0.0 cartridge (`v0`) ships its own main executable and shares the Nintendo SDK 15.3.2 and NintendoSDK_movie modules with [release `0100E3401D660000`](../0100E3401D660000/README.md). The profile records the cartridge's build ID. The supplied set has 12 licence-only add-ons.

## Memory and graphics

The NPDM declares 16 MiB of system resource. Startup reserved a 16 GiB engine region on the Mac. The rewriter found the reservation site for the shared Unreal engine region gate that sizes it on iOS. The game sets NVN near depth to zero at startup, which the profile uses for pipeline bases. [Unreal's engine address region](../../../docs/reference/memory.md#unreals-engine-address-region-and-its-options)

RomFS contains `Nimbus/Content/Paks/Nimbus-Switch.pak` and 85 CRI USM movies. The version 4 pak uses Zlib blocks and an unencrypted index. The shader split found 19,913 unique stages, including 67 distinct shader keys from 68 standalone trueSKY `.nvn` files. [Unreal Engine 4.18 inline shaders](../../../docs/reference/shaders.md#unreal-engine-418-shaders-inline-in-cooked-packages)

## Frame rate

The profile targets 60 fps through the shared Unreal `t.MaxFPS` lookup and NVN present cap. The Mac run confirmed the original value of 90 was set to 60 on both Unreal threads. The first-run licence screen submitted 59.6 fps at 1920 × 1080 over a 10-second sample, with a median frame time of 16.69 ms. [Unreal's frame limit and present interval](../../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name)

## Mac verification

The development host on an Apple M6 Mac mini with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52) rendered the title backdrop, autosave notice and first-run licence agreement with the Metal HUD enabled. All 19,913 shader stages built, with zero unresolved bindings. The host reported all 12 supplied add-ons and logged zero `[RED]` lines during the run.

Campaign flight and iOS gameplay await verification. Testing used the development host, and packaging for macOS and iOS was skipped.

## Found on this game

- Reported cloud mosaic cutoffs (GitHub issue #4313) from query-only 3D `TXQ` on slot 131 in shared trueSKY shaders `1ab0afe629408955` and `47617f333997d188`. [A query-only texture slot with no other instruction gets a 2D binding](../../../docs/reference/shaders.md#a-query-only-texture-slot-with-no-other-instruction-gets-a-2d-binding)
