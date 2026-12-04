# DRAGON QUEST MONSTERS: The Withered World (`01000F1021FB0000`)

Switch update 1.0.1 (`v65536`) uses Unreal Engine 5, Nintendo SDK 21.4.4, NVN and CRIWARE. The host loads `main`, `subsdk0` (NintendoSDK_movie) and `sdk`.

## Build and boot

The game keeps its shaders in two encrypted IoStore libraries. The NSP script decoded 26,828 shader records and compiled all 26,397 unique shaders for the Mac development build. The full extraction also produced images for the 20 supplied add-on packages.

The NPDM declares 20 MiB of system resource. The 15-second diagnostic boot saw the game map 0.47 GiB within the first 1.53 GiB of Unreal's 62 GiB region. With the profile's 4.375 GiB alias size, the shared Unreal region gate would give the engine 4.06 GiB. The game sets NVN near depth to zero.

All 414 vertex shaders with dynamic buffer-texture arrays use the separate texture slots 0–10 and sampler slots 0–3 in c2. The profile enables the host's existing slot-array bindings. See [Texture slots picked at run time](../../../docs/reference/shaders.md#texture-slots-picked-at-run-time).

## Mac playtest

The development host reached the title, name entry, the VP9 opening movie, character selection and Fluffy's dialogue in the first canyon. The game recognized the supplied add-ons at the title screen. The tests used a visible window with the Metal HUD and isolated saves. They exercised four dynamic buffer-texture shaders and logged no crash, missing shader or `[RED]` line.

On first launch, select English, choose Yes and dismiss the autosave notice. Press + to dismiss the add-on list. Start a new game, confirm the name and use + to confirm the default settings. Hold Y to skip the opening narration and canyon cutscenes, then select a character and confirm the choice.

## Frame rate

The host counted 300 frames during 10 seconds of Fluffy's dialogue in the opening canyon (118–128 seconds from startup). That averaged 30.0 game fps, with a 33.33 ms median and a 33.98 ms 95th percentile. The development build used the game's native two-tick present interval on an Apple M6 Mac running macOS 27.2.1 and Xcode 27.2 (Metal 32023.922). The game output was 1920 × 1080 in a 1280 × 720 window drawable. The measurement used the host based on `041c0d837` and shader chain `70e34f20fce1`. The shader build used `--allow-other-metal` because that checkout's lock had no Metal compiler fingerprint.

## Found on this game

- [Encrypted IoStore shader libraries](../../../docs/reference/shaders.md#encrypted-iostore-shader-libraries).

## Open

- Standalone base build, player-controlled exploration, later areas, add-on gameplay and iPhone testing await validation. Final Mac and iOS builds were skipped.
