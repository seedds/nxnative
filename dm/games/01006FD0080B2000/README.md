# Overcooked! 2 (`01006FD0080B2000`)

Switch update 1.0.19 (`v1245184`), Unity 6000.0.51f1 IL2CPP with FMOD,
Nintendo SDK 20.5.14, and NVN API 55.15. The host loads `main`, `subsdk0`
(NintendoSDK_movie), and `sdk`.

## What it needs

| Setting | Why |
|---|---|
| `sys_resource 0x1000000`, `mem_alias 0x118000000` | The NPDM requests 16 MiB of system resource for virtual address memory. The Mac startup check reached +2.40 GiB in the alias region during the first 15 seconds of `nnMain`. The profile gives it 4.375 GiB. |
| `depth_mode zero` | The game sets the NVN near depth to zero. The pipeline bases use the same vertex entry point as the live renderer. |
| `romfs_marker Data/resources.assets.resS` | The file identifies the game's RomFS for the packer. |

The shared SDK function match reduces the address-region node area to 62 MiB.
The Unity allocator matcher finds the `ALLOC_BUCKET` name in a different
register and leaves the shipped reservation in place. The measured alias use
fits within the profile's range.

## Mac verification

- In the packaged app on an Apple M6 Mac mini (16 GB, macOS 27.2.1, Xcode
  27.2), L+R passed the title screen, A confirmed the screen bounds, and
  Story → New Game → Slot 01 loaded the opening kitchen. A advanced the
  dialogue and a left-stick press moved the active chef.
- The test used a fresh save, the Metal HUD, `DM_ALIAS_SIZE=0x118000000`,
  and on-demand pipeline compilation (`DM_PSO_PREBUILD=0`). The alias
  mapping reached +3.25 GiB in the kitchen. The host reported no red
  diagnostics or audio underruns and exited cleanly.
- In the original 30 fps port check, 300 kitchen frames through frame 8400
  had a median of 33.33 ms and p95 of 33.39 ms at 1920×1080. Stereo
  AudioOut opened at 48 kHz.

On the Mac keyboard, press Q+E for L+R at the title, then J for A to
confirm. WASD moves the active chef.

## Frame rate

The profile defaults to 60 fps and offers 30 fps in the launcher's **Frame rate**
setting. Unity reads the current quality level's vSync count and passes it to
`nvnWindowBuilderSetPresentInterval` at `main+0x10bd610` on 1.0.19. The stock
window starts at interval 2. The shared NVN display pacing uses the selected
cap to present every tick at 60 fps or every second tick at 30 fps. The
profile selects the policy through `present_interval display` and
`fps_target 60`. [NVN display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode)

On the Apple M6 Mac mini, both settings reached the first kitchen from empty
saves with the Metal HUD and on-demand pipelines. A 0.50 s left-stick hold
moved the active chef about 263 pixels at 30 fps and 254 pixels at 60 fps
in the 1920×1080 game image. Neither run logged red diagnostics or audio underruns.

| Target | Frames in 10 s | Frame time p50 | Frame time p95 | GPU time p50 |
|---|---:|---:|---:|---:|
| 30 fps | 299 | 33.33 ms | 33.46 ms | 4.77 ms |
| 60 fps | 598 | 16.66 ms | 16.91 ms | 4.25 ms |

These are host frame timings while standing in the kitchen. The display
link submitted frames at both rates. Metal returned no usable on-screen
timestamps in either run.

## Files and shaders

- The merged RomFS has 3,377 files (4.39 GiB), including 1,677 UnityFS archives.
- The splitter found 110,221 shaders (55,070 vertex, 55,074 pixel, 68 compute,
  and 9 geometry). Eleven are GLSLC outputs in `main`. The shader tables are
  generated from the game's files during packing. All 110,221 compiled for
  Mac and iOS with chain `289e751de886` and profile inputs `f65875f13464`.
- DLC indices 1 through 5 are licences. Each add-on builds an empty RomFS
  image so the existing add-on-content service can report ownership. The
  Mac run reported all five indices and mounted each image.

## Open

- Cooking orders, later levels, save reload, multiplayer, and DLC play.
- iPhone and iPad gameplay. The base Switch version is untested.
