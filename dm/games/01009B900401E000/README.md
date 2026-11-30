# Overcooked! Special Edition (`01009B900401E000`)

Switch update 1.1.1 (`v262144`) over the base game. Unity 5.5.0p1 IL2CPP with
FMOD on Nintendo SDK 1.6.0. NVN lives in `subsdk2`. The host loads `main`,
`subsdk0` (service framework), `subsdk1` (libcurl), `subsdk2` (NVN),
`subsdk3` (movies), `subsdk4` (software keyboard), and `sdk`.

## What it needs

- [The profile](game.tsv) uses the older 4 GiB guest layout. The NPDM declares
  zero system resource, and startup requests a 3.14 GiB heap within its
  3.25 GiB heap region.
- The shared NVN host uses its default near depth of −w. The profile has no
  game-specific code patches.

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

## Frame rate

The profile defaults to 60 fps. Unity requests present interval 2, which
holds stock pacing at 30 fps on a 60 Hz screen. The existing NVN display
mode applies the selected cap through the present interval. The launcher
offers 30 fps, and a direct Mac host launch can use `DM_FPS_TARGET=30`.
The pacing mechanism is shared. The choice of default is game-bound.
[NVN display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode)

On the Apple M6 Mac mini at 1920×1080, the [rooftop route](bench.tsv)
measured 10 seconds at rest from fresh saves. Wall-clock screenshots from
both runs showed the same phases of the opening fly-in and both reached the
first ingredient prompt by the 104-second sample.

| Target | Host FPS | Frame time p50 | Frame time p95 | GPU time p50 |
|---|---:|---:|---:|---:|
| Stock 30 fps | 30.0 | 33.33 ms | 34.37 ms | 4.46 ms |
| Profile 60 fps | 59.9 | 16.67 ms | 17.71 ms | 5.19 ms |

The display link logged one present per tick through the 60 fps timing
window. Metal supplied no usable on-screen timestamps for either run.

## Open

- Chef movement, the active cooking countdown, later kitchens, and
  local multiplayer at 60 fps.
- iPhone and iPad gameplay. The unsigned 1.1.1 IPA was built and checked for
  archive integrity. The standalone base version is untested.
