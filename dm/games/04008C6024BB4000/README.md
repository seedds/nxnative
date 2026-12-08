# The Elder Scrolls V: Skyrim Anniversary Edition (`04008C6024BB4000`)

Version 1.7.86.0 from the supplied Switch 2 NUP. Bethesda's Creation Engine uses Havok, Bink and NVN2 with SDK 20.5.17 (Ounce). The NUP contains the game and a licence-only add-on. The host loads `main` and `sdk` and supplies the imports that would come from `subsdk0` and `subsdk1`.

## What it needs

- The game maps its own memory. The NPDM declares 8 MiB of system resource, and its startup reservations reach +9.67 GiB into the alias region. The profile provides 12 GiB of alias space and keeps the 9 GiB Switch 2 application pool.
- The game selects NVN depth mode near zero at boot. The offline pipeline bases use the same mode.

## Mac validation

The Mac development build reached the title menu and the opening carriage ride in a 95-second windowed run with the Metal HUD and the profile's 12 GiB alias region. It logged no crashes or missing shaders. The audio renderer produced non-silent frames. Press J for A at the title, select **New**, then acknowledge the controller notice. The test used `DM_KEYS=12:A,16:A,20:A` from a fresh save.

## Frame rate

The game uses present interval 2 at 60 Hz. On Apple M6 with 16 GiB, macOS 27.2.1 and Xcode 27.2, the 2560×1440 carriage scene ran at 29.95 fps from frames 1460–1759. The median and p95 intervals were both 33.33 ms. The title screen ran at 30.00 fps from frames 192–280. Both samples use display-link target times.

## Found on this game

- [Creation Engine FXP shaders in BSA archives](../../../docs/reference/shaders.md#creation-engine-fxp-shaders-in-bsa-archives). The Mac build compiled all 8,045 shaders, 7,993 from the archive and 52 from `main`.
- [NVN2's DLSS on MetalFX](../../../docs/reference/rendering.md#nvn2s-dlss-on-metalfx). The game reads the builder's output size and preset before deciding when to rebuild the network.

## Open

- The title text renders with a fallback sampler. The game registers sampler slot 317 in its current pool at `main+0xc02640`, then changes pools after copying 32 bytes per descriptor with `memcpy` at `main+0xbf5960`. The host keeps registrations outside the game's pool memory, so the copy leaves slot 317 unregistered in the destination pool. The title-screen trace reached the warning in the font-atlas draw. The carriage check showed no visible rendering failure.
- Gameplay beyond the opening and iOS device behavior remain unverified. The final Mac app and iOS IPA were skipped.
