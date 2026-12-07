# SONIC FORCES (`01001270012B6000`)

The base NSP reports display version 1.0.0 (`v0`). The update `01001270012B6800` reports 1.1.0 (`v65536`), which the profile selects. Both `main.npdm` files identify program `01001270012B6000`. The supplied set has no add-ons.

| Module | 1.0.0 build ID | 1.1.0 build ID |
|---|---|---|
| `main` | `a6a61ae32dfe1f721d3308281888c636` | `6d9ea94f8aac00a8dbae3098d3b5739a` |
| `subsdk0` (libcurl) | `e165e336493441a04b3b2fb01ac5f112` | Same |
| `subsdk1` (NVN) | `d6dbd45b4d7251926484f54813a32bdc` | Same |
| `subsdk2` (`nn::sf`) | `b43e2fdcf4b3fad2eb10e3680981223f` | Same |
| `sdk` | `14dc7d4a236a3ffb82e7da0c321ad897` | Same |
| `rtld` (replaced by the host) | `f682412495a4fdfb967204749c40b68a` | Same |

## Profile

The five loaded 1.1.0 modules have the same build IDs as [release `0100111004460000`](../0100111004460000/README.md). The [profile](game.tsv) uses the same 4 GiB memory layout and NVN near-depth setting. Both builds declare zero system resource. The shared Needle shader extractor reads this release's three CRI CPKs, including the update's `disk/wars_patch.cpk`.

## Frame rate

Both release profiles use the same function-matched [60 fps render divisor rule](../0100111004460000/README.md#frame-rate). The matcher found both functions in the 1.0.0 and 1.1.0 executables, and the development build applied both cuts to 1.1.0.

## Mac smoke test

The 1.1.0 development host on Apple M6 with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52) rendered the autosave and offline notices, then the SONIC FORCES title card. It ran with a fresh save and the Metal HUD, received no game input, and exited cleanly. Startup confirmed the 3.14 GiB heap request and NVN near depth of zero. All 12,288 shader stages built with zero unresolved bindings.

The only `[RED]` lines were two lookups of `nvnDeviceWaitForError`, the same non-blocking startup diagnostic documented for the other release. [Startup findings for `0100111004460000`](../0100111004460000/README.md#found-on-this-game)

Standalone 1.0.0 and gameplay are untested on this release. The smoke test used only the Mac development build.
