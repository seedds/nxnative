# MIO: Memories in Orbit (`01000A001E978000`)

Switch update 1.2.0.0 (`v196608`) uses Nintendo SDK 20.5.17, NVN and FMOD. The profile loads `main` and `sdk`. The RomFS and executable identify the engine as Tonic, Douze Dixièmes’ in-house engine. [Game profile](game.tsv) · [Publisher’s release announcement](https://www.focus-entmt.com/en/news/mio-memories-in-orbit-is-out-now-on-consoles-pc)

## Build and boot

- The NPDM declares 32 MiB of system resource. The game asks for a 3.14 GiB heap. The 5 GiB reservation and `mem_alias=0x50000000` give it a 3.25 GiB heap region. The shared host’s memory accounting satisfies the request with the default `mem_used`. [Heap accounting](../../../docs/reference/memory.md#heap-sized-from-the-application-pool-less-used-memory)
- The shared GLSLC scanner found 1,251 shader stages in `tonic/build/nx-ship/shaders.gin`. All compiled for the Mac and the binding census reported zero unresolved slots. The game selects NVN near-depth zero at startup. The profile uses the same depth mode for pipeline prebuilds.

## Mac testing

The development host reached the first 3D room with audio and the Metal HUD enabled. It saved progress in an isolated save. An earlier run verified a clean exit and resume through the title menu. The tests used an Apple M6 Mac mini with macOS 27.2.1 and Xcode 27.2 (27B52), a 1632×918 NVN frame, a 2560×1440 drawable and the game's original two-refresh interval on a 60 Hz display.

| Scene | Sample | Average FPS | 95th-percentile display interval |
| --- | ---: | ---: | ---: |
| First-run license screen | 9.97 s | 30.0 | 33.33 ms |
| Prologue, standing on the first platform | 9.95 s | 29.1 | 41.67 ms |
| Opening 3D area, standing by the first junk pile | 9.95 s | 29.6 | 33.33 ms |

The flat shading reported in #941 did not reproduce in the operating-table room or by the nearby junk pile. The captures show material colors, outlines and local lighting across the room. The junk-pile frame used resolve shader `967a32fa1a31e797` with depth, a visibility ID target and the 21 MiB storage buffer. The pass readback showed 1,915 active indirect records using visibility shader `fadfe2baf27efe12` and zero active records out of 397 for `cf1df95194da749e`, the variant named in the report. A scene with active draws through that variant remains unverified. No indirect-count truncation or CPU count waits were logged. Startup logs showed two unimplemented NVN checkpoint diagnostic controls and occasional slow residency commits while making a 650 MiB allocation resident. [Original rendering report](https://github.com/seedds/nxnative/issues/941)

The base release and iOS remain unverified. Final Mac and iOS packages were skipped.

## Frame rate

The profile defaults to **60 FPS** through shared NVN display pacing. The game asks for a two-refresh present interval and the host presents once per refresh at the 60 FPS target. The opening gameplay advances with elapsed time. A 0.32-second left-stick hold from copies of the same autosave stopped Mio at the same part of the operating table at both rates. [Shared display pacing](../../../docs/reference/frame-rate.md#a-present-interval-that-is-the-games-only-limit-in-display-mode)

In matched runs standing at the operating table on the M6 Mac mini at 1632×918, the launcher-equivalent 30 FPS setting averaged 29.3 FPS and the 60 FPS setting averaged 59.5 FPS over 10 seconds each. The 95th-percentile display interval fell from 33.3 to 16.7 ms. A rebuilt development host using the profile defaults averaged 60.0 FPS over a 10-second sample in the opening area. Select **30 fps** in the launcher's **Frame rate** setting or set `DM_FPS_TARGET=30` for a direct development run.

## Running on the Mac

Use `--platform mac` with the NSP build script and run the command it prints. Add `DM_METAL_HUD=1` for the HUD. The game shows its license screen on a fresh save. After the intro, move right through the prologue. On the default Mac keyboard map, **A** and **D** move and **K** jumps. Press **K** again in the air to double-jump. [NSP build script](../../../scripts/build_ipa_from_nsp.py)
