# Dicevaders (`01000C0029156000`)

The [profile](game.tsv) registers Switch update 1.0.1 (`v65536`) over the base NSP. It uses Unity 6000.3.10f1 IL2CPP, FMOD, Nintendo SDK 21.4.0 and NVN. `subsdk0` is NintendoSDK_movie. The shared rewriter applies the SDK's function-matched address-region node-area cut. The game needs no title-specific code patches. [The SDK's address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area)

## Memory and shaders

The NPDM declares 16 MiB of system resources. Unity maps memory through SDK address regions. In the first 15 seconds in `nnMain`, those regions reached 1.40 GiB into the profile's 4.375 GiB alias region. The rewriter left Unity's bucket allocator reservation intact because the call did not match its allocator pattern. `Data/boot.config` has no bucket allocator overrides, and the observed regions fit within the profile's layout. In the opening tutorial, host resident memory stayed near 2.0 GiB between frames 1,500 and 1,800.

The shader split found 6,136 stages in Unity assets and bundles under `Data/` and in GLSLC outputs in `main`. All compiled for the Mac development host with shader chain `b1ae71a6f159`. The game selects near-zero depth at NVN initialization, which the profile also uses for offline pipeline bases. The pipeline prebuild finished with no failures.

## Mac verification

On an Apple M6 Mac mini with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52), the title screen averaged 30.0 displayed fps over 8 seconds, the main menu 29.8 over 7 seconds, and the idle opening tutorial 30.0 over 7 seconds. Median displayed frame time was 33.33 ms in all three. The game requests two vblanks at 60 Hz and the profile leaves its frame pacing at the default. The run reached the tutorial and advanced a prompt without a crash, missing shader or pipeline error.

To reach the tutorial from a fresh save, press A at the title screen, B to dismiss **Got It**, then A on **Start Game**. On the default Mac key map, J is Switch A and K is Switch B.

## Open

- Later gameplay, the base package alone and iOS runtime are unverified. Final Mac app and iOS IPA packaging were skipped.
