# Jack Jeanne (`010036D01937E000`)

The [profile](game.tsv) registers Switch update 1.0.2 (`v131072`, English). It uses Unity 2020.3.36f1 IL2CPP, FMOD, Nintendo SDK 14.3.0 and NVN 55.15. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## What it needs

- The NPDM declares 16 MiB of system resource. Unity's StandardAllocator reserves 3.14 GiB of virtual address space. The startup probe reached +3.94 GiB of the 4.375 GiB alias region. The same layout on the Mac reached the opening dialogue.
- The game sets near depth to zero. `depth_mode zero` selects the same vertex entry point for pipeline prebuild as the game uses for live draws. The Unity splitter found 890 shaders in `Data/` and 11 in `main`. All 901 compiled for the Mac with every binding slot decoded.

## Mac controls

Run the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. Press `J` to create system data on first launch, open the title menu, select **New Game** and advance dialogue. Press Return (Plus) on the name screen to keep the default name, then `J` to confirm. Set `DM_METAL_HUD=1` for the Metal HUD.

## Testing

- The Mac development host created system data, played the startup movies, entered **New Game** and advanced several lines of the illustrated prologue. The 150-second run on an Apple M6 Mac mini (macOS 27.2.1, Xcode 27.2) exited cleanly with no `[RED]` lines. CoreAudio reported zero underruns across 28,000 logged callbacks.
- At a 2560 × 1440 drawable, on-screen presentations averaged **60.0 fps** in 10-second samples at the title and in the prologue. The 95th-percentile presentation interval was 16.67 ms in both samples. The game used its original one-refresh present interval at 60 Hz.
- Later story scenes, rhythm gameplay, save reload, the base game and iOS gameplay remain unverified. The final Mac app and iOS package builds were skipped.
