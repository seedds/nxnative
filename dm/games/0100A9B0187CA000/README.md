# ANONYMOUS;CODE (`0100A9B0187CA000`)

The [profile](game.tsv) registers Switch update 1.2.0 (`v131072`) over the base NSP (`v0`). It uses M2's ADV engine (`advengine`, `m2lib`, E-mote player), Nintendo SDK 13.3.2, `NintendoSDK_movie` (`subsdk0`), hardware Opus audio decoding (`nn::codec::HardwareOpusDecoder`), and NVN. `sdk` (`357efc19…`) and `subsdk0` (`a8cb9780…`) match the SDK 13.3.2 builds shared with [Bayonetta 3](../01004A4010FEA000/README.md) and [Another Code: Recollection](../0100CB9018F5A000/README.md).

## What it needs

- The NPDM declares 0 MB of system resource (`sys_resource 0x0`, `IsVirtualAddressMemoryEnabled` false), so the game allocates a 3.05 GB heap via `SetHeapSize` inside the standard 4 GB layout (`mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`).
- The shared SDK address-region matchers (`AddressRegionManager node area 1 GB → 62 MB` at `sdk+0x37bd30` / `0x37bdcc`, and `AllocateAddressRegion: regions of 4 MB and more aligned to 2 MB, as SDK 20` at `sdk+0x37bf24` / `0x37bf2c` / `0x37bf30`) matched automatically; no game-specific code patches, host overrides, or profile workarounds are needed.
- RomFS holds the engine's PSB archives (`*.psb.m` / `*_body.bin`, marker `image_body.bin`) and 46 H.264 / AAC MP4 videos in `movie/`.

## Graphics

The splitter extracted all 487 shader stages from `main` (483 pixel, 4 vertex; 483 variation pairs; RomFS holds no shaders). All 487 translated and compiled cleanly for the Mac development host on shader chain `db333cfca3b9` with zero undecoded bindings, zero unbounded `c1` shaders, and 483 bounded uniform read extents. Offline pipeline prebuild built all 483 of 483 bases with zero failures (0 left to draws). `pso_manifest.tsv.gz` records the 19 render pipelines seen across boot, logos, title screen, save/load UI, opening movie playback, and Chapter 00 dialogue.

The game renders natively at 1920 × 1080 in docked mode (`nvn` picture shape 1920 × 1080, default depth mode).

## Mac validation

Tested on an Apple M6 Mac (`Mac18,5`, 16 GB, macOS 27.3 build `26C62`, Xcode 27.3 build `27C47`, 1920 × 1080 game image in a 1280 × 720 drawable window) with `DM_WINDOW=1 DM_AUDIO=1 DM_SHOW_FPS=1`:

- **First run (65 s, fresh save):** Booted cleanly through the first-launch system-data notice, MAGES. / Spike Chunsoft logos, animated title screen, Chapter 00 `LOAD` prompt, and into the opening Graper bike sequence with H.264 1280 × 720 30 fps VideoToolbox movie decoding (`output 4 mode 1`, 1,382,400-byte NV12 buffers), creating system and Chapter 00 save data (`data_000_0000.bin`, `data_001_0000.bin`, `data_002_0063.bin`).
- **Second run (55 s, saved data):** Loaded system data cleanly without the first-launch warning, navigated the title screen and Chapter 00 `LOAD` confirmation, and advanced into the voiced opening Graper bike dialogue with Momo's animated portrait and subtitle bar.
- **Audio & memory:** Stereo 48 kHz `AudioRenderer` output produced clear non-zero audio (`peak=5862`, `rms=623.3`) with 0 underruns across 10,000 callbacks (0.0 ms zero-padded) on the second run. Resident memory settled at 628–632 MB (GPU allocated 319–320 MB) with storage takeover keeping shared textures bounded (30 entries, 5 MB after 230 takeovers). Both runs finished with zero `[RED]` lines, zero unimplemented calls, and no crashes.

On the default Mac keyboard (`J` = A, `K` = B, arrows = D-pad), press A on the title screen to open the `LOAD` menu, press A on Chapter 00 and confirm `YES` with A to start the opening sequence, and press A to advance dialogue.

## Frame rate

The game runs natively at 60 fps (present interval 1; no frame-rate patch needed). On the Apple M6 Mac window, settled 300-frame windows across logos, title menu, save/load screen, and the opening Graper bike video + dialogue scene held **60.0 fps** (frame time p50 16.67 ms, p95 16.73–16.77 ms, max 17.14–19.15 ms; GPU p50 0.24–1.08 ms, p95 0.24–2.02 ms; CPU 7–9% of one core, 0.15–0.23 W CPU energy). Intervals including synchronous PNG screenshot readbacks measured **59.4–59.8 fps**.

## Open

- Final Mac app (`--platform mac-app`) and iOS IPA (`--platform ios`) builds were skipped.
- The base-only package (`v0`), gameplay beyond the opening Chapter 00 sequence, and iOS runtime remain unverified.
