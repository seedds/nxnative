# Umineko no Naku Koro ni Saku (`01006A300BA2C000`)

The [profile](game.tsv) registers the Japanese release's Switch update 1.0.3 (`v196608`; in full *Umineko no Naku Koro ni Saku ~Nekobako to Musou no Koukyoukyoku~*). It uses Nintendo SDK 9.3.1 and NVN; the engine is not identified. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`; `subsdk0` and `sdk` are the builds that [The House in Fata Morgana](../010016101100A000/README.md) ships. The profile and the Mac test are `qingjliu`'s ([issue #3838](https://github.com/seedds/nxnative/issues/3838)): the unmodified game reached Episode 1, and a save loaded after a restart.

## What it needs

| Setting | Why |
|---|---|
| `sys_resource 0x0` and the 4 GB layout in `game.tsv` | The NPDM declares no system resource, so `main` sets a heap: 3.14 GB, the pool less 64 MB, in a 3.25 GB heap region (iPhone log in [issue #1636](https://github.com/seedds/nxnative/issues/1636): 1.0.3 with a translated `patch.rom`, same layout). |
| `romfs_marker data.rom`, `zip_store .rom` | The RomFS holds two archives, `data.rom` (11,086,969,856 bytes, `ROM2` format) and `patch.rom` (26,515,456 bytes). |

There is no `patches.py`. The same iPhone log shows a present interval of 1 at 1920×1080 and no `nvnDeviceSetDepthMode` call, so `present_interval` and `depth_mode` keep their defaults.

The split finds 60 shaders (49 pixel, 11 vertex), all in `main` and none in the archives. All 60 compiled for the Mac on chain `db333cfca3b9`. The [prewarm list](pso_manifest.tsv.gz) holds 35 render pipelines from inbox recordings of 1.0.3.

## Mac validation

Run by `qingjliu` on 2026-12-25 with the original 1.0.3 files, a fresh save and these profile values: MacBook Air (Mac17,4, Apple M5, 16 GB), macOS 27.3, Xcode 27.3, commit `9cdb33734d10`, `--platform mac --language ja`, development host.

- The title, the menus and Scenario Select rendered, and Episode 1 started and advanced through its Japanese dialogue.
- The opening movie played at 1920×1080 and 30 fps until it was skipped.
- A save to slot 1 showed its thumbnail and date. A new process loaded it, restored the scene and went on with the dialogue.
- The two runs (201 s and 109 s) had no `[RED]` line, unimplemented call or crash, and no audio underrun in the logged 48 kHz callback intervals.
- The last six 300-frame samples after the load ran at 59.8 to 60.0 fps. The log excerpts show 425 to 704 MB resident and 139 to 478 MB of Metal allocations up to frame 6000.

To repeat it on the default Mac keyboard: Return (+) skips the opening movie, J (A) selects **Start** and **Episode 1** and advances the text. I (Y) opens the game menu, where **Save** and **Load** ask for confirmation: Left, then J for Yes. Wait for each menu animation before the next press.

## Found on this game

- [A large file no reader takes is read whole in a split worker](../../../docs/reference/shaders.md#a-large-file-no-reader-takes-is-read-whole-in-a-split-worker): on the real `data.rom` the shader split now takes about 45 s, and the build's processes together peaked at 1.99 GiB resident (sampled every second).
- **Resolved:** [H.264 output without end of stream](../../../docs/reference/movies.md#h264-output-without-end-of-stream): the opening movie stopped after four pictures on an iPhone (issue #1636). The decoder held a fixed four pictures back; since `488087529` and `f0af6c80b` it takes the reorder limit from the stream's header, which is 1 for this game's movies.

## Open

- Later episodes, long sessions, the whole opening movie and its audio sync are untested.
- The Mac app (`--platform mac-app`) and iOS are untested with this profile. In issue #1636, `bugjump1` reported the opening movie and all Movie Box movies playing to the end with audio on an iPad Pro M5, with their own change that read the reorder limit from the header; the fix on main has not been retested on iOS.
- Only 1.0.3 is registered, not the base game.
