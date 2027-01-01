# Picross S+ (`0100D7B01AE58000`)

The [profile](game.tsv) registers Switch 1.0.0 (`v0`). It uses Unity 2021.3.30f1 IL2CPP, FMOD and NVN 55.15 on Nintendo SDK 16.2.0.

## Build and boot

The first 15 seconds of `nnMain` reached +4.28 GiB within the 4.375 GiB alias region, including the full 3.14 GiB StandardAllocator reservation. The profile keeps the default allocator and sets `depth_mode zero` to match the near plane at boot.

## Mac testing

Use the [NSP script](../../../scripts/build_ipa_from_nsp.py) with `--platform mac` and run the command it prints.

All 579 Mac shaders compiled (568 from Unity data and 11 from `main`), and pipeline prebuild passed. Both development runs exited cleanly with no runtime `[RED]` lines.

Press `J` (A) to advance and `K` (B) to leave Options. On the first **e Picross** page, choose **Picross**, open **e_P001** and decline Hint Roulette. The 5×5 grid rendered, the cursor moved with the left stick and the game marked a mistake with an orange X.

On an Apple M4 Pro running macOS 27.2.1 with the Metal HUD enabled, the game rendered at 1920 × 1080 in a 2560 × 1440 drawable. The host averaged **59.4 fps** over puzzle frames 5101–6900, including input and screenshots. The six 300-frame samples ranged from 58.1 to 59.8 fps. Metal reported two discarded frames in that span.

Later puzzles, other modes, DLC and iOS gameplay remain untested. Final Mac app and iOS builds were skipped.
