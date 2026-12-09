# eFootball Kick-Off! (`0400984020BE8000`)

A Switch 2 game: base `v0` (the NUP carries no display version), Nintendo SDK 20.5.24 built for the Switch 2 (`Ounce`), NVN2. Unreal Engine 5.4.2 (`SDK MW+EpicGames+UnrealEngine-5_4_2` in `main`). Modules `main`, `subsdk2` (NintendoSDK_movie) and `sdk`; `subsdk0` and `subsdk1` (C / libc) have no imports from `main` and are not loaded.

**Plays on the Mac**: two matches, about 20 minutes, with no issues (Apple M4 Pro, 24 GB, macOS 27.3, 2026-12-09). In the tested session: 59.8 fps at a 2560×1440 drawable, no crash and no red line. Sound needs the host's OutputStream start event ([`hle_audio.c`](../../../dm/host/hle_audio.c), `StartOutputStream`): without it the game's three 6-channel streams get no samples and it plays silent.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `modules main subsdk2 sdk` | [`game.tsv`](game.tsv) | `subsdk2` is the movie library; `subsdk0` and `subsdk1` are unused |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000` | `game.tsv` | 5 GiB block with a 4.375 GiB alias region; in its first 15 s in `nnMain` the game reaches alias +62.06 GB, past it only by Unreal's engine region, which the host makes fit |
| `mem_stack 0x10000000`, `app_pool 0x240000000`, `sys_resource 0x5000000` | `game.tsv` | the Switch 2's 9 GiB pool and the NPDM's 80 MiB system resource |
| `depth_mode zero` | `game.tsv` | the game calls `nvnDeviceSetDepthMode` with near = 0 |

## Files

- One NUP container of 28.0 GB: the base program (`v0`, `RomFS.img` 28.3 GB) and a licence-only add-on (`0400984020BE9001`, 1 KB, no content).
- The RomFS holds Unreal IoStore containers (`.utoc` / `.ucas`) and `.pak` / `.cpk` files under `pak/`.

## Shaders

- The shader code archives split into 19,415 shaders (`ShaderArchive-Global-` = `global`, the rest `game`); all 19,415 built for the Mac with 0 failures.

## Sound

The game opens one stereo `AudioOut` and three 6-channel SDK 21 `OutputStream`s (call site `main+0x73050e4`), starts them, and waits on each stream's event before its first write. The host fired that event only when a written block finished playing, so the streams never got a sample: every 2,000 device callbacks logged 2,000 underruns. With the event fired at start the streams hold about 2 blocks at each callback and underrun about once per 2,000.
