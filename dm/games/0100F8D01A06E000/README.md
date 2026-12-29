# ASTLIBRA Revision (`0100F8D01A06E000`)

The Switch update v393216 reports 1.1.0 in the NACP. The title screen also shows the game's own V1.6.0 label. The tested `main` build is `41d74a97c43ac72ca58f1173a618081a`. It uses DxLib, SDK 16.2.0 and NVN 55.15.

## Profile and shaders

The game requests a 3.14 GiB heap in the 3.25 GiB heap region. It uses the SDK's normal startup path without a per-game code patch. `subsdk0` supplies GLSLC. The four packed source groups in `main` have no precompiled program outputs.

Boot and the title menus produced 29 distinct GLSLC outputs. Jumping and fighting in the prologue added two. The profile's `glslc_capture_route` waits for the logos to finish, enters the demo on a disposable save, jumps and attacks the first slimes. Its 31 outputs (8 vertex, 23 pixel) matched the prologue byte for byte. `glslc_capture_min` rejects a short run even on a first build without a shader map. The [smoke route](smoke.tsv) repeats those inputs.

## On the Mac

Build with `python3 scripts/build_ipa_from_nsp.py "<NSP folder>" -k "<path to prod.keys>" -p v393216 --platform mac -l zh-Hans`, then use the command printed at the end. The language selects Simplified Chinese.

From a fresh save, choose **New Game**, decline the demo, confirm the normal difficulty and skip the opening movie. Advance the raven's dialogue, walk left past the crystal, then go right. After the raven brings a branch, open the menu with **+**, choose Equipment, open the weapon slot, move right and confirm the branch. **B** jumps and **Y** attacks.

On an M5 Pro with macOS 27.3.1, the Mac host reached the Chinese title, the demo and the prologue. Two saves at the first crystal survived a restart. Loading the second restored the hero at the crystal with 155 HP. The prologue test continued through equipping the branch and fighting the first slimes.

For a scripted prologue, send **A** by time during the branch dialogue. The game can wait for confirmation without presenting another frame. A button scheduled for a later frame then never fires and the host reports a freeze. A live **A** press resumes the dialogue.

## Frame rate

The game requests present interval 1 on a 60 Hz tick. The profile sets the target and maximum to 60 fps. There is no frame-step patch or engine limiter for the host to change.

At the first crystal, the host submitted 9,591 frames in 160 seconds (59.9 fps). The median frame time was 16.67 ms and the 99th percentile was 17.13 ms. The host marked 72 frames as dropped. The play timer advanced from 00:01:03 to 00:04:03 between saves written 180.07 seconds apart.

With the window visible, a 60-second sample including the first fight and screenshots averaged 59.4 fps. All six frame intervals over 100 ms in that sample followed a screenshot. Keep the window visible when measuring. Covering it switched presentation to the host clock and once delayed a frame by about a second.

## Found on this game

- [Packed GLSL in DxLib](../../../docs/reference/shaders.md#packed-glsl-in-dxlib).

## Open

The base game alone, later chapters, speaker output, the Mac app bundle and iOS have not been tested.
