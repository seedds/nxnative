# Capcom Arcade Stadium (`01001E0013208000`)

Switch update 1.0.9 (`v589824`) over the base NSP. Capcom's RE Engine uses NVN with Nintendo SDK 10.4.1, Havok and Wwise. The [game profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk` with the shared host and rewriter.

## Profile and shaders

- The NPDM declares zero system resource memory. The startup check confirmed that the 3.14 GiB heap request fits the profile's 3.25 GiB heap region.
- The game sets NVN near depth to zero. The profile uses that depth mode for offline pipelines.
- The update's RomFS contains `natives/NSW/runtime.args`, the base RE Engine PAK and nine patch PAKs. The [shared SDF reader](../../../docs/reference/shaders.md#sdf-definitions-in-re-engine-paks) found 9,342 shaders and 10,126 variation pairs. All shaders compiled for macOS on chain `16f68fea1b49` with Metal 32023.922. The pipeline prebuild built 10,122 bases and left four pairs to the draw path, with zero failures.
- The shared add-on content path extracted and mounted all 33 supplied add-ons.

## On the Mac

On an Apple M6 with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52), the development host created and reopened a save, rendered the title and 3D cabinet selector, and entered the opening of **Forgotten Worlds**. The standing-still test used the profile's 256 MiB alias region. The last 300 frames in the cabinet had a 16.67 ms median frame time and a 16.84 ms p95. The host opened six-channel audio with no underruns in the last logged sample and exited cleanly. Neither run logged a `[RED]` line.

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and run the command it prints with `DM_METAL_HUD=1`.

On a fresh save, confirm save creation and scroll through the new titles notice before dismissing it. Choose **Type 1** for the standard controller, **No** on the network prompt, and **Disagree** after scrolling through the play-data notice to play offline. Dismiss the introductory help pages with B. In **Select Game**, choose **Forgotten Worlds** and confirm **Start Game**. Dismiss the rewind help with B, click the right stick to insert a coin, then press Minus to start.

## Open

- Four domain shaders (`3eb5c001b401d89e`, `60c435159b2fe608`, `c102c12599569029`, `c8fa84b1979abb4d`) compiled with unresolved storage-buffer slots. The shared translator's reflection lacks the NVN domain-stage slot mapping. The title, cabinet selector and Forgotten Worlds test did not load those shaders. Their effect elsewhere is unverified.
- The other cabinets, the base NSP alone, online features and iOS gameplay remain untested. The final Mac app and iOS IPA were skipped.
