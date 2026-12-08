# Ni no Kuni II: Revenant Kingdom PRINCE’S EDITION

The [profile](game.tsv) registers Switch update 1.10 (`v65536`) over the base game. Level-5's engine uses NVN through Nintendo SDK 11.4.3 and CRIWARE for audio and movies. The game boots with `main` and `sdk` and sets NVN depth to near = 0.

## Shaders

The split found 902 distinct GLSLC stages in `data/preload_zstd.vfs` (463 vertex, 415 pixel, 12 geometry and 12 compute). All 902 compiled for macOS. The depth setting in the profile selects the same vertex entry point for offline pipeline prebuild that the game uses at runtime.

## Mac verification

The HUD-enabled development build reached the title menu after first-launch license acceptance, then played the New Game opening on Normal through the first free movement in the castle. A short left-stick input moved Roland. The host recorded save commits and ran CRIWARE's six-channel audio output through the Mac's stereo route. The run had zero missing shaders, audio underruns or runtime `[RED]` lines.

## Frame rate

The game requested NVN present interval 1 at startup. On an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2), the windowed development build used the game's default pacing at 1920×1080. During 12.0 seconds standing in the castle corridor at the New Horizons objective, the host measured 59.8 displayed fps. Displayed frame times were 16.67 ms at p50, p95 and p99, with a 33.33 ms maximum. The license screen displayed 60.0 fps over a separate 10-second sample.

## Open

Later gameplay, the base game by itself and iOS runtime remain unchecked. Final Mac app and iOS IPA builds were skipped.

## Found on this game

- [Level-5 VFS3 shader archives](../../../docs/reference/shaders.md#level-5-vfs3-shader-archives)
