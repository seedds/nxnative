# No More Heroes (`0100F0400F202000`)

Switch 1.2.0 (`v196608`), SDK 9.6.0. The [profile](game.tsv) selects ARM32 ahead-of-time translation for `nmh.nss`, the movie module, GLSLC and the SDK. The last three modules have the same build IDs as [No More Heroes 2](../010071400F204000/README.md). The game sets the NVN near plane to zero, so `depth_mode zero` matches its pipeline bases. It presents at interval 1 on a 1600×900 swap chain. No game patches or frame-rate override.

## Mac verification

The development build compiled all 870 shaders from [the VFS3 archive](../../../docs/reference/shaders.md#vfs3-archives-with-64-bit-file-offsets) `data.vfs`, including 857 from `Shaders/pipeline.nx32.cache`.

Press A at the title and confirm Sweet difficulty. When the camera pulls back to show the motel, Travis is already under player control. Hold the left stick right along the balcony toward the stairs, then down. Press Plus to show Skip and hold Plus to skip the movie. In the mansion, press A to activate the beam katana, then choose No at the tutorial prompt to reach the first two enemies.

Standing still at the mansion checkpoint on Apple M6 (macOS 27.3, windowed with audio and Metal HUD), frames 6001–7200 averaged **59.7 fps** over about 20 seconds. The four 300-frame windows measured 59.0, 60.2, 59.6 and 60.0 fps. No red diagnostics or audio underruns were logged.

Combat controls, later levels, save and reload, the base release and iOS remain untested. Final Mac and iOS packages were skipped.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports **60 fps** on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main` (title, menu or intro only; gameplay remains untested).
