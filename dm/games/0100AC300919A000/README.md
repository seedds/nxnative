# Firewatch (`0100AC300919A000`)

The [profile](game.tsv) registers the Switch base game, 1.0.0 (`v0`). It uses Unity 2017.4.4f1 IL2CPP, Wwise, Nintendo SDK 4.5.0 and NVN. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`; `subsdk0` and `sdk` are the builds that [Hand of Fate 2](../01003620068EA000/README.md) and [Enter the Gungeon](../01009D60076F6000/README.md) ship.

**This profile has not been run.** It was written from a player's report ([issue #3848](https://github.com/seedds/nxnative/issues/3848), by `kirankaranth1`): the survey of the game files, and a Mac run on the provisional profile that the NSP script generated.

## What it needs

| Setting | Why | Source |
|---|---|---|
| `build`, `modules` | Version, build IDs and the modules `main` imports from | The report's survey |
| `sys_resource 0x0` and the 4 GB layout in `game.tsv` | The NPDM declares no system resource, so `main` sets a heap: at most the pool less 64 MB (3.14 GiB), in a 3.25 GiB heap region | The report's provisional profile, which the player ran unchanged |
| `depth_mode zero` | The game sets near = 0. The provisional profile lacked the key, so the host passed over the app's pipeline archive, made for near = −w, at every start. The host follows the game's mode at run time either way | The run logs attached to the report; Hand of Fate 2 and Enter the Gungeon set the same mode |
| `shader_groups`, `shader_note` | Every RomFS file is under `Data/` | The NSP script's rule for a provisional profile |
| `romfs_marker Data/StreamingAssets` | A folder, because the survey names no single file. It holds 1.77 of the RomFS's 2.10 GB | The report's survey |
| `zip_store` | `.bnk` and `.png` follow from the survey's sizes and file headers. `.assets`, `.dat` and `.ress` are Hand of Fate 2's; the survey lists these types but not their sizes. The key only decides what the IPA stores uncompressed | The survey and Hand of Fate 2 |

There is no `patches.py`. The [prewarm list](pso_manifest.tsv.gz) holds 803 render and 2 compute pipelines from players' recordings of 1.0.0.

## Mac run on the provisional profile

Reported by `kirankaranth1` on 2026-12-08: MacBook Pro (M1 Pro, 32 GB), macOS 26.6.2, commit `5930e18`, `--platform mac-app`, no environment overrides, about 20 minutes over two sessions.

- The game booted and played through the opening text sequence into the first open-world section, up to the start of the first mission (checking on the fireworks).
- A save made there loaded after quitting and starting the game again.
- The player saw no graphics or audio problems, and both runs exited with code 0. The attached logs show 6,095 shaders built with none failed, and no `[RED]` line in either run.

## Frame rate

The game sets its own present interval, and the profile keeps it. The reporter saw 60 fps (interval 1) in menus and some scenes and a steady 30 fps (interval 2) in the open world. The run logs attached to the report show the game asking for interval 2 itself, so the 30 fps is its own choice. On the M1 Pro they give a GPU time of 6 to 11 ms a frame at the median, and 14 to 15 ms at the 95th percentile in the heaviest windows.

Another player reports in the same issue that `DM_FPS_TARGET=60` with `DM_PRESENT_INTERVAL=display` runs well at 60 fps on an M4 MacBook Air. An M1 Pro would have little room for it: the 14 to 15 ms above are close to the 16.7 ms of a 60 fps frame. Nobody has measured whether the game keeps its normal speed that way, so the profile sets neither `fps_target` nor `present_interval display`.

## Open

- A run on this profile, with a check that the host takes the pipeline archive made for near = 0.
- Everything after the start of the first mission.
- iOS. The rewriter found no reference to Unity's `ALLOC_BUCKET` in `main` and left that allocator's reservation whole (build log in the report), as it does on Hand of Fate 2 and Enter the Gungeon. Their openings also ran with the profile's 256 MiB alias region enforced; nobody has tried that here.
- The game's speed at 60 fps.
