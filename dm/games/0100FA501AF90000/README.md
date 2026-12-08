# Castlevania Dominus Collection (`0100FA501AF90000`)

Switch update 1.3.1 (`v196608`) over the base NSP. M2's collection uses NVN and Nintendo SDK 17.5.4, including `NintendoSDK_movie`. [Game profile](game.tsv)

## Build and boot

The shared packer found and rewrote all five modules registered by `m2engage.nrr`. The host loaded the M2 integration module and each of the four title modules as the collection launched its games. The shader split found 499 shaders in `main`, all of which compiled for the Mac development build. The pipeline prebuild made all 494 bases. The profile uses the existing host and graphics paths with the game's original present interval.

## Mac validation

The development host opened the collection menu, reached the opening dialogue in **Order of Ecclesia**, the title screens of **Portrait of Ruin** and **Dawn of Sorrow**, and the high-score screen of the original **Haunted Castle (JP)**. **Haunted Castle Revisited** reached Stage 1, Graveyard, and the character moved right in response to the D-pad. The run logged zero `[RED]` lines.

An isolated boot with an empty pipeline archive recorded startup audio underruns while building the bases. The boot with the prebuilt archive showed zero underruns.

On an Apple M6 Mac mini running macOS 27.2.1 (26B131), **Haunted Castle Revisited** averaged **59.9 submitted fps** over 10.38 seconds standing still at 1920 × 1080. The 95th-percentile host frame time was 17.43 ms. The opening dialogue in **Order of Ecclesia** averaged **59.9 submitted fps** over 10.25 seconds. Metal supplied no on-screen timestamps for either sample. The development build used Xcode 27.2 (27B52) and shader chain `ffed2188ff44`.

Use `scripts/build_ipa_from_nsp.py --platform mac` and run the command it prints with `DM_METAL_HUD=1`. Select **Extra** with R and choose **Haunted Castle Revisited**, then dismiss the notices and press A to start. ZL opens the collection's pause menu.

## Open

Later stages, the standalone base version and iOS gameplay remain untested. Final Mac app and iOS IPA builds were skipped.
