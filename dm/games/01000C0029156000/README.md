# Dicevaders (`01000C0029156000`)

The [profile](game.tsv) registers Switch update 1.0.1 (`v65536`) over the base NSP. It uses Unity 6000.3.10f1 IL2CPP, FMOD, Nintendo SDK 21.4.0 and NVN. `subsdk0` is NintendoSDK_movie. The shared rewriter applies the SDK's function-matched address-region node-area cut. The game needs no title-specific code patches. [The SDK's address-region node area](../../../docs/reference/memory.md#the-sdks-address-region-node-area)

## Memory and shaders

The NPDM declares 16 MiB of system resources. Unity maps memory through SDK address regions. In the first 15 seconds in `nnMain`, those regions reached 1.40 GiB into the profile's 4.375 GiB alias region. The rewriter left Unity's bucket allocator reservation intact because the call did not match its allocator pattern. `Data/boot.config` has no bucket allocator overrides, and the observed regions fit within the profile's layout. In the opening tutorial, host resident memory stayed near 2.0 GiB between frames 1,500 and 1,800.

The shader split found 6,136 stages in Unity assets and bundles under `Data/` and in GLSLC outputs in `main`. All compiled for the Mac development host with shader chain `b1ae71a6f159`. The game selects near-zero depth at NVN initialization, which the profile also uses for offline pipeline bases. The pipeline prebuild finished with no failures.

## Frame rate

The Switch build sets `Application.targetFrameRate` to 30 and `QualitySettings.vSyncCount` to 2. The profile defaults to 60 fps through the shared Unity support. The rewriter finds the engine settings and NVN vblank wait from Unity's internal calls and the device code on each compatible build. At 60 fps, the host sets one vblank per frame and uses Unity's wait for a fresh vblank notification. The launcher offers 30 fps, and `DM_FPS_TARGET=0` restores the game's own pacing. [Unity frame-rate settings](../../../docs/reference/frame-rate.md#unitys-vsynccount-and-targetframerate-found-through-the-internal-call-table) · [Unity's NVN vblank wait](../../../docs/reference/frame-rate.md#unitys-nvn-device-waits-for-its-own-vblank-period)

On the same M6 Mac mini with macOS 27.2.1, the idle opening tutorial went from 30.0 to 60.1 displayed fps over seven seconds at each setting. The median and 95th-percentile display intervals fell from 33.33 to 16.67 ms. Unity's game clock advanced 7.90 s in 7.91 s at the stock rate and 7.85 s in 7.85 s at 60 fps.

## Mac verification

On an Apple M6 Mac mini with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52), the development host reached the tutorial and advanced a prompt without a crash, missing shader or pipeline error. During the original bring-up at stock pacing, the title screen averaged 30.0 displayed fps over 8 seconds and the main menu averaged 29.8 over 7 seconds.

To reach the tutorial from a fresh save, press A at the title screen, B to dismiss **Got It**, then A on **Start Game**. On the default Mac key map, J is Switch A and K is Switch B.

## Open

- Later gameplay, the base package alone and iOS runtime are unverified. Final Mac app and iOS IPA packaging were skipped.
