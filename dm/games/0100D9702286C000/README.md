# BEYBLADE X EVOBATTLE (`0100D9702286C000`)

Switch update 1.1.6 (`v1114112`), Unity 6000.0.23f1 IL2CPP, Nintendo SDK
18.3.5, NVN. The host loads `main`, `subsdk0` (NintendoSDK_movie), and `sdk`.
The tested dump also held 20 DLC packages (licence and add-on content). The
game recognised them at boot and listed each one in a dialog.

## What it needs

| Setting | Why |
|---|---|
| `sys_resource 0x1000000`, `mem_alias 0x118000000` | The NPDM declares 16 MiB of system resource for virtual address memory. The startup check reached +2.39 GiB in the alias region during the first 15 seconds of `nnMain`. The profile gives it 4.375 GiB. |
| `depth_mode zero` | The game sets the NVN near depth to zero. The pipeline bases use the same vertex entry point as the live renderer. |
| `romfs_marker Data/StreamingAssets/aa/Switch/dc3b33c6db3a60f1cbbf5617c17f3565.bundle` | The file identifies the game's RomFS for the packer. |

The profile is the one the NSP script writes for a game with no profile. It
booted and played without changes, patches or host changes. The shader split
gives 90,556 shaders.

## Mac verification

- MacBook Air M1 (8 GB, macOS 27.0.1, Xcode 27.2), a `--platform mac` build
  of `main` at `40b04a94`, run headless with `DM_CTL` input, a fresh save, and
  on-demand pipeline compilation (`DM_PSO_PREBUILD=0`).
- Route: the DLC dialogs at boot (A for each) → Protagonist Selection (the
  default name, LDown + A, then LUp + A for YES) → the opening story (Plus
  skips it) → the tutorial pages (LRight, B to close) → Launch Phase (A) → the
  first Beybattle, played with A (attack), B (counter) and X (avoid).
- The host logged no red diagnostics and did not crash through frame 10,800.
- The game caps itself at 30 fps. Over 300 frames in the battle, frame time
  p50 was 33.33 ms and p95 33.58 ms (max 120.7 ms); GPU time p50 was
  10.56 ms and p95 15.69 ms. Resident memory was about 2.7 GB at frame 8,700.
- A packaged Mac app built from the same profile on an earlier `main` was
  played by hand on the same Mac.

The story does not save until the first battle ends, so a fresh save that
quits earlier starts at Protagonist Selection again. Local two-player versus
was not reached and is untested.
