# Cadence of Hyrule: Crypt of the NecroDancer featuring The Legend of Zelda (`01000B900D8B0000`)

Switch update 1.5.0 (`v458752`) over the base NSP, with Nintendo SDK 6.5.0, NVN and FMOD. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie), `subsdk1` (GLSLC) and `sdk` through the shared rewriter and host.

## Profile and shaders

- The NPDM declares no system resource. The 3.14 GiB heap request fits in the profile's 3.25 GiB heap region.
- The shared shader splitter found 22 stages, 18 from `shaders_bin/` and four from `main`. All compiled for the Mac with Xcode 27.2 (27B52). The registered profile generated the same shader package and tables as the playtested profile.
- The four supplied add-ons were reported as owned and mounted during boot.

## Mac playtest

On an Apple M6 with macOS 27.2.1 (26B131), a fresh save reached the opening fairy dialogue after the story movie. The title, movie, tutorial scene and HUD rendered, and the game responded to controller input. The standing tutorial ran at about 60 fps with a median frame time of 16.7 ms. Resident memory settled near 1.9 GB. The log contained no runtime errors. Stereo output started with 19 underruns in the first 10 seconds and recorded none in the rest of the run.

Start a new game, choose an empty slot and select **Start Game**. To skip latency calibration in a smoke test, press B, then A on the adjustment screen. After the story movie, press Up to wake Cadence and reach the fairy dialogue.

## Open

- Rhythm calibration, later gameplay, co-op, DLC gameplay, the base NSP on its own and iOS remain untested. The final Mac app and iOS IPA were skipped.
