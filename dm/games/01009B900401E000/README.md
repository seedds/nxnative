# Overcooked! Special Edition (`01009B900401E000`)

Switch update 1.1.1 (`v262144`) over the base game. Unity 5.5.0p1 IL2CPP with
FMOD on Nintendo SDK 1.6.0. NVN lives in `subsdk2`. The host loads `main`,
`subsdk0` (service framework), `subsdk1` (libcurl), `subsdk2` (NVN),
`subsdk3` (movies), `subsdk4` (software keyboard), and `sdk`.

## What it needs

- [The profile](game.tsv) uses the older 4 GiB guest layout. The NPDM declares
  zero system resource, and startup requests a 3.14 GiB heap within its
  3.25 GiB heap region.
- The shared NVN host uses its default near depth of −w and honours the
  game's present interval of two. The profile has no game-specific patches.

## Shaders

The RomFS contains 189 files and about 0.72 GiB. The split finds 5,183 shaders
in Unity's `Data` files (2,320 vertex, 2,861 pixel, one geometry and one compute).
All 5,183 compile for Mac and iOS. The compute shader is
`EyeHistogram#KEyeHistogram.0` in `Data/resources.assets` (key `2aec57f31c474875`).
Its [Unity 5.5 compute layout](../../../docs/reference/shaders.md#unity-computeshader-objects)
adds the Switch kernel to the split.

## Mac smoke test

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`
and use its printed command. Set `DM_METAL_HUD=1` to show the Metal HUD.
Press Q+E (L+R) at the title and J (A) to confirm the screen edges, select the
chef and start the campaign. Press J to advance the Onion King's opening
dialogue.

On an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2), a fresh save reached the
rooftop tutorial with both chefs, the first salad order and the timer on
screen. In the kitchen at rest, 300 windowed frames had a median of 33.33 ms
and a p95 of 34.32 ms. FMOD opened stereo AudioOut. One run reported nine
underruns during the first ten seconds, with zero in the subsequent samples.

The Switch SDK loader fetches `nvnDeviceWaitForError` twice during startup.
The host returns NULL and logs both lookups. The loader at `main+0x1376700`
stores the result at `main+0x1f9d840` through GOT entry `main+0x1e3a890`.
A scan for direct address references found no reader of that slot. The
smoke test advanced past both lookups without a fault.

## Open

- Completing an order, later kitchens, and local multiplayer.
- iPhone and iPad gameplay. The unsigned 1.1.1 IPA was built and checked for
  archive integrity. The standalone base version is untested.
