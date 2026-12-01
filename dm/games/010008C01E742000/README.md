# Pokémon Friends (`010008C01E742000`)

Switch update 1.1.5 (`v262144`) uses Unity 2022.3.62f1 IL2CPP with FMOD, Nintendo SDK 19.3.11 and NVN. The [profile](game.tsv) loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`. The base NSP is required to extract the merged update. The shader splitter reads Unity assets and UnityFS bundles under `Data/` and the player's embedded GLSLC outputs in `main`.

## Memory and graphics

The NPDM declares 16 MiB of system resource. In the first heap check the game made no `SetHeapSize` call and used alias addresses up to +4.26 GiB of the 4.375 GiB available in the iOS layout. With the shared 1 GiB StandardAllocator address cap and the original Switch memory pool (`0xCD500000`), reservations reached up to +2.73 GiB in the first 15 seconds of `nnMain`. The cap fits the platform's address-space limit while preserving the pool size Unity uses to choose graphics quality. The game sets NVN near depth to zero at boot, so the profile sets the same mode for offline pipeline builds.

All 19,619 unique shader stages compiled for the Mac development host, with zero unresolved binding slots or kinds. Pipeline prebuild produced 9,771 bases and left 13 pairs to the draw path, with zero failed bases. The port uses the shared host and rewriter without a patch to the game's executable.

## Mac playtest

Run the Mac development host with `DM_METAL_HUD=1`. Press J (Switch A) and use the arrow keys through **Begin Game**, the first-run notices, and the nickname and birthday setup. In the opening room choose **Untangle**, then **Start** and **Ready**. Set `DM_OPMODE=0` to use the mouse as the touchscreen.

On an Apple M6 Mac mini with macOS 27.2.1 (26B131) and Xcode 27.2 (27B52), the docked run advanced past nickname and birthday confirmation from a fresh scratch save and reached the **Today's Puzzles** menu. The opening room drew into 1920 × 1080 color and depth targets. Its steady frame time was 16.67 ms median over 300 frames, and alias addresses reached +3.50 GiB through the puzzle load. The host wrote the save and produced non-silent 48 kHz stereo audio.

The registered-profile host reopened the scratch save in handheld mode and accepted taps from the title through to the playable **Pikachu's Power Line** board. Both runs shut down cleanly. The first host compiled its built-in shaders at runtime because Xcode's macOS `xcrun` lookup failed. Rebuilding the development host with the installed Metal compiler directly embedded all 18 host libraries, and the handheld run logged zero `[RED]` lines.

## Found on this game

- [The heap check's 1 GB pool picked a game's low graphics](../../../docs/reference/memory.md#the-heap-checks-1-gb-pool-picked-a-games-low-graphics).
- [An account AsyncContext needs its SDK constructor](../../../docs/reference/services.md#an-account-asynccontext-needs-its-sdk-constructor).
- [Touch samples on a 4 ms grid, with a history](../../../docs/reference/services.md#touch-samples-on-a-4-ms-grid-with-a-history).
- [An add-on content mount name used again after Unmount](../../../docs/reference/services.md#an-add-on-content-mount-name-used-again-after-unmount).

## Open

The standalone base version, add-ons, furniture dragging, and play beyond the first puzzle board remain untested in this port. The supplied folder held the base and update NSPs. Final Mac and iOS builds and iOS device testing were skipped.
