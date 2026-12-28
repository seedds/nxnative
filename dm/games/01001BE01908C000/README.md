# HOT WHEELS UNLEASHED 2 - Turbocharged (`01001BE01908C000`)

Switch update 1.0.9 (`v589824`), Unreal Engine 4 with Wwise, Nintendo SDK
15.3.0, NVN. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.
The RomFS holds one NRO, the Epic Online Services SDK, which the game loads
through `nn::ro`; the host maps and binds it. The tested dump
also held six DLC packages (`01001BE01908D001` to `01001BE01908D006`). The
host reported them as owned (`aoc: reporting 6 add-on contents`). The route
below never asked for them, so what they unlock was not checked.

## What it needs

| Setting | Why |
|---|---|
| `sys_resource 0x2000000`, `mem_alias 0x110000000` | The NPDM declares 32 MiB of system resource for virtual address memory. In the heap check the game asked for a 0.20 GB heap. In the first 15 seconds of `nnMain` its regions went past the 4.25 GiB alias region only by Unreal's engine region, which the host makes fit. |
| `depth_mode zero` | The game sets the NVN near depth to zero. The pipeline bases use the same convention as the live renderer. |
| `romfs_marker hotwheels2/Content/Paks/pakchunk0-Switch.pak` | The file identifies the game's RomFS for the packer. |

The profile is the one the NSP script writes for a game with no profile. It
booted and played without changes, patches or host changes. The ten version
11 paks keep their shaders in shader code archives: 34,061 shaders decoded,
25,073 after the split.

## Mac verification

- MacBook Air M1 (8 GB, macOS 27.0.1, Xcode 27.2), a `--platform mac` build
  of `main` at `9a4d682b` (pipeline prebuild included), run headless with
  `DM_CTL` input, a fresh save and `DM_PSO_PREBUILD=0`.
- Route: the autosave notice → the title (A) → the EULA (A on Accept) → two
  offline dialogs ("A communication error has occurred", OK; "Milestone
  services can not be reached", Cancel) → the first-run language and
  settings screens → the gift vehicles → the garage (Rodger Dodger) → the
  intro flyover → the tutorial cards → the first tutorial race, driven with
  ZR held.
- The host logged no red diagnostics and did not crash through frame
  18,600.
- The game runs at 30 fps as on the Switch. From frame 11,400 to 18,600
  (the tutorial cards and the race), every 300-frame window had frame time p50 33.3 ms and p95 34.0 to 34.4 ms; GPU time p50
  was 10.6 to 12.3 ms and p95 13.6 to 18.2 ms. A few single frames in the
  race took 56 to 211 ms with no new pipelines or shader libraries; the
  longest frames, up to 756 ms, came while the intro flyover loaded. Resident
  memory peaked at about 3.7 GB, and the host reported no headroom left to
  the system memory limit on this 8 GB Mac.

Not checked: a race to its end (the headless input cannot steer), the
camera, two players, and iPhone.
