# ZENONIA 1

Nintendo Switch, update 1.1.1 (`v131072`, in-game version 1.1.1_11102). Unity 6000.3.21f1 IL2CPP with FMOD, Nintendo SDK 22.2.5 and NVN.

## Profile

- `subsdk0` is the Nintendo SDK movie module and supplies imports used by `main`.
- The NPDM declares 16 MiB of system resource. Unity maps memory in the alias region without requesting a heap. The first 15 seconds of `nnMain` reached 1.75 GiB into the 4.375 GiB alias range in the profile.
- Unity calls `nvnDeviceSetDepthMode` with near = 0. `depth_mode zero` selects the corresponding vertex entry points during pipeline prebuild.
- The shader split reads the player assets and Addressables bundles under `Data/` and the 11 GLSLC outputs in `main`. All 5,183 shaders translated for both Mac and iOS, with every driver binding decoded.

## Mac routes

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and use the printed command. Use `--platform mac-app` for the standalone app.

From a fresh save, press A at the title, choose New Game, select an empty slot and confirm the default Paladin. Press A to advance the intro or R to skip each scene. Close the controller guide with B, then use the left stick to walk through the glowing exit at the bottom of the house. The first village conversation starts outside.

Hold Plus to quick-save. At the title, use Load Game and select the slot to resume.

## Validation

- On the Mac, tested the title, character creation, the opening dialogue, the controller guide, player movement and the transition from the house to the village. The headless run reached 23,100 presented frames without a crash or a `[RED]` line. The stereo PCM dump contained game audio.
- Resident memory stayed around 1,900 MB from frames 17,700 to 19,800 in the opening gameplay scene, with 934 MB allocated by Metal.
- Verified the standalone Mac app's ad-hoc signature. The bundled host loaded the quick-save and resumed at the saved position in the house.
- Built and checked the unsigned iOS 26.0 IPA.

## Open

- Later gameplay, physical controller and keyboard input, and audible output through the Mac frontend.
- iPhone and iPad runtime testing.
- The base game without the update.
