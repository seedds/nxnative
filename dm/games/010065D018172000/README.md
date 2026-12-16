# Moving Out 2 (`010065D018172000`)

Switch update 1.3.315 (`v327680`), Unity 2021.3.16f1 IL2CPP with FMOD,
Nintendo SDK 14.3.1, NVN. The host loads `main`, `subsdk0` and `sdk`. The
tested dump also held one DLC package (`010065D018173001`). The host reported
it as owned (`aoc: reporting 1 add-on contents {1}`). The route below never
asked for it, so what it unlocks was not checked.

## What it needs

| Setting | Why |
|---|---|
| `sys_resource 0x1000000`, `mem_alias 0x118000000` | The NPDM declares 16 MiB of system resource for virtual address memory. The startup check reached +2.32 GiB in the alias region during the first 15 seconds of `nnMain`. The profile gives it 4.375 GiB. |
| `stdalloc_cap 0x40000000` | `main` sets no heap. In the heap check boot the alias region was used up to +4.25 GiB of its 4.38 GiB. A 1 GiB address space for StandardAllocator leaves the game room for its own regions. |
| `depth_mode zero` | The game sets the NVN near depth to zero. The pipeline bases use the same vertex entry point as the live renderer. |
| `romfs_marker Data/StreamingAssets/aa/Switch/basecampaignlevels_scenes_all.bundle` | The file identifies the game's RomFS for the packer. |

The profile is the one the NSP script writes for a game with no profile. It
booted and played without changes, patches or host changes. The `sdk` and
`subsdk0` builds are the same as Super Mario RPG's. The shader split gives
6,986 shaders.

## Mac verification

- MacBook Air M1 (8 GB, macOS 27.0.1, Xcode 27.2), a `--platform mac` build
  of `main` at `9a4d682b` (pipeline prebuild included), run headless with
  `DM_CTL` input and a fresh save.
- Route: the intro movie (A) → the title (A) → the EULA (A on Accept) → in
  the main menu a second controller pressed A to join (`P2 A`) → Play → a
  save slot → the opening dialogue (B held to skip) → the first level, the
  company headquarters, with both movers on screen.
- The host logged no red diagnostics and did not crash through frame 5,700.
- The game asks for present interval 2, 30 fps as on the Switch. Over 300
  frames in the level, frame time p50 was 33.25 ms and p95 34.53 ms (max
  35.12 ms); GPU time p50 was 11.95 ms and p95 16.20 ms. Resident memory was
  about 1.5 GB at frame 4,200.

Not checked: a full level to its end, two physical controllers, and iPhone.
