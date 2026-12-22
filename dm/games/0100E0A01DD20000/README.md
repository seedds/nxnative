# Beyond Good & Evil - 20th Anniversary Edition (`0100E0A01DD20000`)

Switch update 1.0.1 (`v65536`) over the base NSP. Ubisoft's Jade engine uses NVN 55.15, Wwise and Bink movies. The profile loads `main` and Nintendo SDK 16.2.0. The ExeFS also carries GLSLC in `subsdk0`. [Game profile](game.tsv)

## Shaders

`Data/Paks/Shaders.pak` holds 12,829 stages. All 2,001 unique shaders compiled for Metal on the Mac. The game sets NVN's near-zero depth mode, which the profile records for offline pipeline prebuilds. [BPAK shader archives](../../../docs/reference/shaders.md#jade-bpak-shader-archives)

## Mac testing

On 2026-12-05, the development build reached the title menu, the opening cinematic and the first playable lighthouse fight on an Apple M6, macOS 27.2.1 and Xcode 27.2 (27B52). The title menu presented 30.0 FPS at 1920×1080. With Jade standing still during the fight at 1600×900, the host recorded 300 game presents in 10 seconds (30.0 FPS), with about 30 FPS on screen. The test logs recorded no missing shaders, crashes, audio underruns or `[RED]` lines.

Later gameplay remains unverified. Final Mac and iOS packages of 1.0.1 were skipped.

## iPhone testing

The base version 1.0.0 (`v0`) was played on an iPhone 17 Pro Max (A19 Pro, iOS 27.2.1) on 2026-11-28, with the profile and BPAK reader of [#3469](https://github.com/seedds/nxnative/pull/3469), before the native 60 FPS configuration below. The IPA was built with `--romfs separate` (178 MB). The main menu, **Load Game** on the lighthouse autosave and the first fight ran for about 4 minutes, driven through `DM_CTL`. Every 300-frame window had a median frame time of 33.33 to 33.35 ms (30 FPS). After loading, the host reported about 1.5 GB resident and 3.4 GB of Metal allocations. The build and the run logged no `[RED]` line.

Update 1.0.1 and the 60 FPS configuration were not tried on an iPhone, and no iPad was tried.

The profile sets `pad_layout full`, as the game is played with both sticks. Touch controls laid out for this game are kept as patches in a separate personal repository: [optimisation-ios-beyond-good-and-evil-nxnative](https://github.com/LEBRUNtho/optimisation-ios-beyond-good-and-evil-nxnative).

## Frame rate

The packer stages Jade's native 60 FPS configuration in `Config/BGE.ini`. The stock Switch values are `RefreshRate_Switch=30` and `PresentationInterval_Switch=2`. The staged values are 60 and 1. Jade derives a frame budget in microseconds from the first value and sets its NVN present interval from the second. The host's display-interval override reached 60 FPS at startup while Jade still requested interval 2. With the staged settings, Jade itself requested interval 1. The rules apply by file and setting name, with known values checked, across builds with the same configuration. [INI defaults](ini_defaults.tsv)

On Apple M6 with macOS 27.2.1, the staged image reached the playable lighthouse fight and recorded 600 game presents in 10 seconds at 1600×900. The stock build recorded 300 in 10 seconds in the same fight. In separate boot checks, the game clock advanced 9.97 seconds at 30 FPS and 10.05 seconds at 60 FPS over 10 seconds of wall time. The staged gameplay run logged no missing shaders, crashes, audio underruns or `[RED]` lines.

## Found on this game

- [Jade BPAK shader archives](../../../docs/reference/shaders.md#jade-bpak-shader-archives) supply the NVN stages used by the renderer.
- [Native frame-rate settings in a loose INI](../../../docs/reference/frame-rate.md#native-frame-rate-settings-in-a-loose-ini) select Jade's 60 FPS mode during packing.

## Running on the Mac

Pass `--platform mac` to the NSP build script and run the command it prints. Add `DM_METAL_HUD=1` for the Metal performance HUD. Select **Play Game**, then **New Game**. Let the opening cinematic play or hold **A** at its skip prompt to reach the lighthouse fight. [NSP build script](../../../scripts/build_ipa_from_nsp.py)
