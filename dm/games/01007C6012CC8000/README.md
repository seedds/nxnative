# Minecraft Legends (`01007C6012CC8000`)

Switch update 1.18.19068.0 (`v720896`), Nintendo SDK 14.3.0 and NVN API 55.15. The game uses RenderDragon, FMOD and Bink 2. The host loads `main` and `sdk`.

## What it needs

- The NPDM declares 8 MiB of system resource. The first 15 seconds in `nnMain` use address regions up to +1.42 GiB within the profile's 4.375 GiB alias region.
- The game sets the NVN near depth to zero during startup. The profile uses that mode for pipeline prebuilds.
- The shader split finds 1,940 material stages (970 vertex and fragment pairs) and 11 built-in stages from `main`. The NSP script generates the shader tables from the supplied game files.

## Mac controls

Build the development host with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` and run the command it prints. Return starts from the title, `J` confirms, `K` goes back and the arrow keys select menu items. At the account-linking prompt, press `I` (Y) to skip it for offline play. Set `DM_METAL_HUD=1` to show the Metal HUD.

## Mac verification

- On 2026-11-30, an Apple M6 Mac mini on macOS 27.2.1 (26B131) and Xcode 27.2 (27B52) compiled all 1,951 shader libraries. Pipeline prebuild checked all 970 material pairs with zero failures.
- A smoke test in a visible window with the Metal HUD covered the startup movies, first-run settings, title, hero selection, main menu and creation of an offline campaign through its opening cutscene. The campaign run had zero `[RED]` diagnostics and exited cleanly. A restart retained the first-run settings and hero choice.
- The game logs failed `nn::nsd::ResolveEx` and `nn::nifm::GetCurrentProxySetting` calls. These are the host's existing offline responses. The game's Skip option allows the campaign to load.
- Live campaign controls, campaign save reload, the base version, online features and iOS remain untested. Final Mac app and iOS IPA builds were skipped.

## Found on this game

- The shader splitter missed the material stages before it could read the [RenderDragon NVN material records](../../../docs/reference/shaders.md#renderdragon-nvn-material-shaders).
