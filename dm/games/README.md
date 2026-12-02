# Game profiles

Each game the port knows has a folder `dm/games/<id>/`, named after the base game's title ID: Mario's is `010015100B514000`, Engage's `0100A6301214E000`. The folder holds:

- **`game.tsv`**: the game's constants, one `key<TAB>value` row each, with comments on their own lines.
- **`shader_facts_manual.tsv`** (optional): hand-written translation facts in `shader_facts.tsv`'s row format, for what the machine code cannot tell (Link's Awakening: a vertex input the integer-input guess gets wrong; FINAL FANTASY RESONANCE's Asian release: the types of buffer textures; fragment output classes need none, since every pixel shader has the [typed-output entry point](../../docs/reference/shaders.md#typed-outputs-for-every-pixel-shader)). `shader_split.py` merges it over the generated rows; since the table is on the chain, changing it changes only that profile's chain version.
- **`pso_manifest.tsv.gz`** (or plain `pso_manifest.tsv`): the prewarm seed list (repository manifests are stored gzipped at level 6 with `mtime=0`; the host and tools accept both).
- **`shader_seen.tsv`** (optional): shader keys a game's Mac runs asked for. The NSP script's `--seen-shaders` builds a partial library of only those, and it stops for a profile without this table ([Building selected Mac shaders](../../docs/development.md#building-selected-mac-shaders)). No other tool reads it, and it is not a shader input.
- **`bench.tsv`** (optional): benchmark routes for `scripts/bench.py` ([A benchmark on the Mac](../../docs/development.md#a-benchmark-on-the-mac)): a name, the scripted input (`DM_KEYS`), the measured window and a description, one route per line.
- **`vk_capture.tsv`** (a Vulkan game that generates its shaders at run time, Super Mario Galaxy): the keys of the SPIR-V modules it generates.
- **`gl_capture.tsv`** (a game that builds GLSL at run time, such as Balatro or Naruto Storm Connections): the files (`<key>.vert` / `<key>.frag`) of the shaders it compiles. For a game that presents through NVN, this table also requests the GL library beside the NVN libraries. A game whose renderer makes each shader only on first use (DOOM 3, id Tech 4's BFG renderer) has the capture run call the renderer's own finders for every render program (`dm/gfx/tools/idtech4_programs.py`).
- **`validated.tsv`** (optional): the chain this game was last green on, written by `scripts/regress.py check --record` (or `baseline --record`) when its comparison status is `PASS` or `CHANGED` and every tested boot run succeeds. A boot failure shared with the baseline still prevents recording. `quick` / `full` rows (the latest of each), `mode<TAB>chain=<DMSH_CHAIN> commit=<short SHA>[+dirty] date=<UTC day> machine=<model> macos=<version>`; a red result leaves the rows as they were. A build using a derived profile does not validate the repository profile. `regress.py list` shows it and whether that chain is the current one. It holds no game data; commit it with the pull request.
- **`geo_mesh.tsv`** (optional): vertex / geometry shader pairs drawn with a passthrough geometry shader, by hand, for pairs that neither `geo_pairs.tsv` (the split's shader variations) nor the prewarm list's `G` rows name: a game whose stages are separate programs (NieR:Automata); `dmsh_build.py` builds a mesh library for each pair of both (`dmsh_mesh.py`), and the host draws such a pair's triangle lists as mesh draws ([Passthrough geometry shaders drawn by the vertex shader](../../docs/reference/shaders.md#passthrough-geometry-shaders-drawn-by-the-vertex-shader)). A pair in neither takes the compute path, and the pipeline record names it as a `G` row.
- **`README.md`**: the game's notes: what its profile needs and why, what was found on it, how to reach a scene on the Mac, what is still open. Listed in [Games](#games).
- **`patches.py`** (optional): the rewriter's patches of the game's own builds (`main`), keyed by NSO build ID: `CUTS` (byte cuts, each original asserted), `OBS` (observation gates), `FRAME_STEP` (frame-step stubs) and `STUBS` (code a fix needs in the patch area, with no frame step state page: Ori and the Will of the Wisps' lock around Unity's constant-buffer table). `dm/tools/patch_nso.py` loads every profile's file and applies those of a module's build, wherever it comes from; a build claimed twice stops the rewrite. A provisional profile (in `DM_GAMES_DIR`) may have one too, which the rewriter and the NSP script's rewrite step take as well. Cuts of Nintendo's `sdk` modules, which several games ship, are in `dm/tools/sdk_patches.py`. Opt-in `MATCH_CUTS` can locate verified cuts in unregistered builds of the selected game by function fingerprints (a patch of several functions applies whole or not at all); see [Function-matched cuts](../../docs/reference/rewriter.md#function-matched-cuts-for-unregistered-builds) for enrollment, profile precedence and limits. A game without patches has no file, and a derived profile uses its repository profile's rules. `dm/tools/tests/test_patches.py` checks that a file names only its own profile's builds. `BINDING` (not read by the rewriter, required by `test_patches.py`) states each patch's binding now, the loosest it could have, its purpose and why ([Binding](../../docs/agents/game-patches.md#binding)); a bring-up that cannot yet judge a build-bound patch's goal says `'goal': 'unreviewed'` rather than guess; after changing a patch file, a build-keyed host table or a profile key, run `dm/tools/docs_patches.py` to update the [patch index](../../docs/agents/game-patches.md).

The chain version is not in the profile: one version serves every game (`dm/gfx/nvn/dmsh_chain.h`, written by `dmsh_chain.py --header`). Generated per-build shader tables are not committed in `dm/games/<id>/`: the NSP script materializes a working profile in `<id>_build/profile/<id>/` and populates the `shader_split.py` outputs (`shader_map.tsv`, `shader_facts.tsv`, `shader_pairs.tsv`, `pso_pairs.tsv`, `geo_pairs.tsv`) from the player's own game files; `shader_map.tsv.conflicts.tsv` and `bf_want.tsv` are optional and omitted when empty. A full `dmsh_build.py` run also writes two tables from its Mac outputs (git ignores them), and stamps its libraries with the digest of the profile's inputs (`b-<V>/inputs.tsv`, `dmsh_chain.py --inputs`). The host takes a table only when its header names its library's chain version and that digest.
- **`c1_full.tsv`**: written by `c1_guard.py`. Without it every shader's c1 gets its own 64 KiB.
- **`cb_extent.tsv`**: how far into each uniform slot every shader can read, written by `cb_extent.py`. Without it a uniform block the game updates in part inside a render pass is copied whole.

Everything game-specific belongs here. Code reads the profile; it does not hard-code a game.

| Who | Picks the profile with | Reads |
|---|---|---|
| Shader tools (`shader_split.py`, `dmsh_chain.py`, `dmsh_build.py`, `dmsh_facts.py`) | `DM_GAME=<id>` | tables, `shader_*` keys |
| Host (`make -C dm/host`, `dm/gfx/tests`) | `GAME=<id>` | `gen/<id>/game_profile.h`, generated from `game.tsv` by `game.py header` |
| `dm/ios/tools/build_ipa.sh` | `GAME=<id>` | app name, bundle ID, IPA name, modules, RomFS marker, tables |
| `scripts/build_ipa_from_nsp.py` | the NSPs' title ID | everything above. With no matching profile it writes a survey, then a provisional profile outside the repository and a best-effort IPA (`--survey-only` stops after the survey) |

None of them has a default game: without one they stop and list the profiles. To query a profile:
- `python3 dm/games/game.py list` lists the profiles.
- `python3 dm/games/game.py <id> <key>` prints one key.

**Launcher settings.** `settings.tsv` lists the player-facing settings once (the environment variable each sets, its kind, default, the condition under which a game offers it and its section on the single settings screen, **Game**, **Controls** or **Performance**; Reset to tested defaults sets the screen back to the profile's defaults, and Play then forgets the launcher choices; its header describes the columns). A profile key a setting defaults to (`DM_GAME_<NAME>`) is the value the game was tested with, which the player page [docs/settings.md](../../docs/settings.md#tested-defaults) explains. `build_ipa.sh` runs `settings.py <id> <rewritten modules> <control.nacp> <out.json> [<other programs' rewritten modules>...]`, which keeps the rows that hold for the game: a profile macro (`DM_GAME_FPS_TARGET!=0`), a key in `main`'s rewriter table (`RENDER_SCALE`, written by `patch_nso.py` for the builds with a render-scale stub), the game's languages, a symbol its modules import (`vi-hdr`, `vi-res`, `mac-mic`). A choice value with conditions after its label (`value=label?<condition>`) is listed only when they hold: the HDR setting's Game's HDR only for a game that imports `nn::vi::QueryDisplayHdrStatus`. It writes them into the app as `dm/launcher.json`, from which the iOS launcher (`dm/ios/Sources/Launcher.swift`) draws its screen; the NSP script packs the Mac app's copy (`SETTINGS_PLATFORM=mac`, without the rows marked `platform:ios`, `Contents/Resources/dm/launcher.json`) for the Mac app's settings window (`dm/mac/Launcher.swift`) and Mac front ends. A row's optional last column, `meta`, carries `key=value` fields front ends read (`level=basic`, `needs=<VAR>=<value>`; [Front ends](../../docs/frontends.md#the-settings-list), with the JSON Schema in `docs/launcher.schema.json`), and a profile's `render_base` goes into the render scale's row as `base`, so a front end can show that setting in pixels. A new player setting is one row; diagnostic switches stay environment-only.

Defaults may use `<ios>|<mac>` to select the platform's value before resolving a profile macro or build variable. For example, `DM_GAME_PSO_MTL4|1` follows the profile on iOS and the Mac host's always-on default on Mac; `1|0` matches the encode thread's iOS-on, Mac-off defaults. `SETTINGS_PLATFORM` accepts `ios` (the default) or `mac`; other values are rejected.

## Games

One row per profile. Entries marked provisional have a successful Mac playtest. Entries marked Mac boot only were verified through startup in the development host. The linked notes record the remaining validation.

| Game | Title ID | Build | SDK | Engine | Graphics |
|---|---|---|---|---|---|
| [13 Sentinels: Aegis Rim](01003FC01670C000/README.md) | `01003FC01670C000` | 1.10 | 11.4.3 | Vanillaware's engine | NVN |
| [13 Sentinels: Aegis Rim, Asian release](01008D7016438000/README.md) | `01008D7016438000` | 1.00 (base) | 11.4.3 | Vanillaware's engine | NVN |
| [13 Sentinels: Aegis Rim, Japanese release](010045C014650000/README.md) | `010045C014650000` | 1.00 (base) | 10.8.2 | Vanillaware's engine | NVN |
| [Absolum](0100A83022A22000/README.md) | `0100A83022A22000` | 1.1.2 | 18.3.2 | FNA / .NET NativeAOT (FNA3D's NVN driver) | NVN |
| [Ace Attorney Investigations Collection](010005501E68C000/README.md) | `010005501E68C000` | 1.0.0.2 | 17.5.3 | Unity 2022.3.17f1 IL2CPP | NVN |
| [Advance Wars 1+2: Re-Boot Camp](0100300012F2A000/README.md) | `0100300012F2A000` | 1.0.0 (base) | 10.4.1 | Unity 2020.2.1f3 IL2CPP | NVN |
| [AI: THE SOMNIUM FILES](010089B00D09C000/README.md) | `010089B00D09C000` | 1.0.1 | 6.4.2 | Unity 2017.4.17f1 IL2CPP | NVN |
| [ASTRAL CHAIN](01007300020FA000/README.md) | `01007300020FA000` | 1.0.1 | 6.4.0 | PlatinumGames' engine | NVN |
| [AI: THE SOMNIUM FILES - nirvanA Initiative](0100713016CCC000/README.md) | `0100713016CCC000` | 1.0.2 | 13.3.5 | Unity 2020.3.30f1 IL2CPP | NVN |
| [ANIMAL WELL](010020D01AD24000/README.md) | `010020D01AD24000` | 1.0.10 | 20.5.7 | its own (not named) | NVN |
| [Animal Crossing: New Horizons](01006F8002326000/README.md) | `01006F8002326000` | 3.0.3 | 20.5.4 | Nintendo EPD (sead / agl / gsys) | NVN |
| [Atelier Ryza: Ever Darkness & the Secret Hideout DX](0100199023B2E000/README.md) | `0100199023B2E000` | 1.2.0 | 18.3.2 | Gust's engine on Koei Tecmo's KTGL | NVN |
| [Baba Is You](01002CD00A51C000/README.md) | `01002CD00A51C000` | 1.0.12 | 19.3.3 | Multimedia Fusion 2 game on MP2 Games' runtime (Lua) | NVN |
| [BALL x PIT](010086A022444000/README.md) | `010086A022444000` | 1.293 | 20.5.19 | Unity 6000.0.62f1 IL2CPP | NVN |
| [Balatro](0100CD801CE5E000/README.md) | `0100CD801CE5E000` | 1.1.3 | 18.3.2 | LÖVE 11.4 (love-nx, LuaJIT, SDL) | OpenGL |
| [Bastion](010038600B27E000/README.md) | `010038600B27E000` | 1.0.0 (base) | 5.4.0 | Supergiant Games' engine on MonoGame 3.0 | NVN |
| [Batman: Arkham Knight](0100ACD0163D0000/README.md) | `0100ACD0163D0000` | 1.0.5 | 14.3.0 | Unreal Engine 3 (Rocksteady), Wwise | NVN |
| [Bayonetta](010076F0049A2000/README.md) | `010076F0049A2000` | 1.1 | 3.6.0 | PlatinumGames' engine (Wii U form) | NVN |
| [Bayonetta 2](01007960049A0000/README.md) | `01007960049A0000` | 1.2 | 3.6.0 | PlatinumGames' engine (Wii U form) | NVN |
| [Bayonetta 3](01004A4010FEA000/README.md) | `01004A4010FEA000` | 1.2.0 | 13.3.2 | PlatinumGames' engine | NVN |
| [The Binding of Isaac: Rebirth](01009BC00C38A000/README.md) | `01009BC00C38A000` | 1.0 (base) | 5.5.0 | its own engine | NVN |
| [Big Brain Academy: Brain vs. Brain](0100620012D6E000/README.md) | `0100620012D6E000` | 1.2.0 | 11.4.3 | NintendoWare Bezel Engine 1.56 | NVN |
| [Blasphemous](0100698009C6E000/README.md) | `0100698009C6E000` | 1.0.8 | 8.3.1 | Unity 2017.4.28f1 IL2CPP, FMOD | NVN |
| [Blasphemous 2](010040801A4C8000/README.md) | `010040801A4C8000` | 1.0.8 | 15.3.2 | Unity 2021.3.20f1 IL2CPP, FMOD | NVN |
| [Brain Memory Training Academy](0100F5D01DA3A000/README.md) | `0100F5D01DA3A000` | 1.0.0 (base) | 16.2.4 | Unity 2022.3.5f1 IL2CPP | NVN |
| [Burnout Paradise Remastered](0100DBF01000A000/README.md) | `0100DBF01000A000` | 1.0.0 (base) | 9.3.0 | Criterion's engine | NVN |
| [Captain Toad: Treasure Tracker](01009BF0072D4000/README.md) | `01009BF0072D4000` | 1.4.2 | 8.2.0 | Nintendo EPD Tokyo (`al` over sead / agl) | NVN |
| [Castlevania: Belmont's Curse](0100BA4026E94000/README.md) | `0100BA4026E94000` | 1.1.0 | 19.3.16 | Unity 2022.3.62f2 IL2CPP, FMOD | NVN |
| [Catherine: Full Body](0100BF00112C0000/README.md) | `0100BF00112C0000` | 1.0.1a | 8.2.1 | Atlus GFD (CRI middleware) | NVN |
| [Celeste](01002B30028F6000/README.md) | `01002B30028F6000` | 1.4.1.1 | 15.3.2 | MonoGame (C# → C++ by BRUTE) | NVN |
| [Chained Echoes](0100C510166F0000/README.md) | `0100C510166F0000` | 1.1.1 | 14.3.0 | Unity 2020.3.36f1 IL2CPP, NintendoSDK_movie | NVN |
| [Cozy Land](0100777022394000/README.md) | `0100777022394000` | 1.0.0 (base) | 17.5.8 | Unity 2023.2.20f1 IL2CPP | NVN |
| [Cult of the Lamb](01002E7016C46000/README.md) | `01002E7016C46000` | 1.5.28 | 19.3.14 | Unity 2022.3.62f3 IL2CPP, FMOD | NVN |
| [Cuphead](0100A5C00D162000/README.md) | `0100A5C00D162000` | 1.3.7 | 5.5.0 | Unity 2017.4.9f1 IL2CPP | NVN |
| [DARK SOULS: REMASTERED](01004AB00A260000/README.md) | `01004AB00A260000` | 1.0.3 | 4.5.0 | FromSoftware's engine | NVN |
| [DAVE THE DIVER](010097F018538000/README.md) | `010097F018538000` | 1.0.6.1267 | 20.5.29 | Unity 6000.0.52f1 IL2CPP, FMOD | NVN |
| [Dead Cells](0100646009FBE000/README.md) | `0100646009FBE000` | 1.25.0 | 13.3.5 | Heaps / HashLink (HL/C) | NVN |
| [Diablo II: Resurrected](0100726014352000/README.md) | `0100726014352000` | 1.0.34.0 | 11.4.3 | Blizzard's D2R engine, FMOD | NVN |
| [Diablo III: Eternal Collection](01001B300B9BE000/README.md) | `01001B300B9BE000` | 2.7.7.92380 | 8.2.0 | Blizzard's engine, FMOD | NVN |
| [Digimon Story Cyber Sleuth: Complete Edition](010014E00DB56000/README.md) | `010014E00DB56000` | 1.0.3 | 6.4.0 | Media.Vision MVGL | OpenGL |
| [Divinity: Original Sin 2 - Definitive Edition](010027400CDC6000/README.md) | `010027400CDC6000` | 1.0.12 | 9.3.0 | Larian's engine, Wwise | NVN |
| [Donkey Kong Bananza](040074A01BF12000/README.md) | `040074A01BF12000` | v458752 (Switch 2) | 20.5.19 (Ounce) | Nintendo EPD (sead / agl / gsys) | NVN2 |
| [Splatoon Raiders](0400380020056000/README.md) | `0400380020056000` | v65536 (Switch 2) | 21.4.4 (Ounce) | Nintendo EPD (sead / agl / gsys) | NVN2 |
| [Star Fox](0400E88025B1A000/README.md) | `0400E88025B1A000` | v131072 (Switch 2) | 21.4.4 (Ounce) | Its own engine (`vrender`, `vfs`), Wwise | NVN2 |
| [Donkey Kong Country Returns HD](01009D901BC56000/README.md) | `01009D901BC56000` | 1.1.0 | 18.3.5 | Unity 6000.0.28f1 IL2CPP | NVN |
| [Donkey Kong Country: Tropical Freeze](0100C1F0051B6000/README.md) | `0100C1F0051B6000` | 1.0.2 | 4.4.0 | Retro Studios' engine | NVN |
| [DOOM 3](010029D00E740000/README.md) | `010029D00E740000` | 1.0.5 | 14.3.0 | id Tech 4 (BFG Edition renderer), FMOD | OpenGL |
| [DRAGON BALL: Sparking! ZERO](010035F022078000/README.md) | `010035F022078000` | 2.0.76 | 14.3.0 | Unreal Engine 5.1.1, CRIWARE | NVN |
| [DRAGON QUEST BUILDERS 2](010042000A986000/README.md) | `010042000A986000` | 1.7.3d | 5.4.0 | Koei Tecmo's KTGL | NVN |
| [DRAGON QUEST I & II HD-2D Remake](0100D7C01F254000/README.md) | `0100D7C01F254000` | 1.0.2 | 18.3.2 | Unreal Engine 4.27.2 | NVN |
| [DRAGON QUEST III HD-2D Remake](01003E601E324000/README.md) | `01003E601E324000` | 1.1.2 | 16.2.6 | Unreal Engine 4.27 | NVN |
| [DRAGON QUEST VII Reimagined](0100A9D01C446000/README.md) | `0100A9D01C446000` | 1.2.0 | 19.3.1 | Unreal Engine 4.27 | NVN |
| [DRAGON QUEST XI S: Echoes of an Elusive Age – Definitive Edition](01006C300E9F0000/README.md) | `01006C300E9F0000` | 1.0.4 | 7.3.2 | Unreal Engine 4.18 | NVN |
| [EA SPORTS FC 27](0100C49025D3E000/README.md) | `0100C49025D3E000` | 1.8d.310c | 22.2.0 | Frostbite 2025.1.2 (its NVN renderer in an NRO) | NVN |
| [FINAL FANTASY CRYSTAL CHRONICLES Remastered Edition](0100CE4010AAC000/README.md) | `0100CE4010AAC000` | 1.0.3 | 8.2.1 | Unity 2018.4.2f1 IL2CPP, FMOD | NVN |
| [FINAL FANTASY RESONANCE](0100606026F12000/README.md) | `0100606026F12000` | 1.0.1 | 20.5.17 | Unreal Engine 5.6.1 | NVN |
| [FINAL FANTASY RESONANCE, Asian release](0100B8A026F14000/README.md) | `0100B8A026F14000` | 1.0.1 | 20.5.17 | Unreal Engine 5.6.1 | NVN |
| [FINAL FANTASY TACTICS - The Ivalice Chronicles](010038B015560000/README.md) | `010038B015560000` | 1.4.0 | 19.3.9 | Square Enix's engine | NVN |
| [FINAL FANTASY V](0100AA201415C000/README.md) | `0100AA201415C000` | 1.2.0_5 | 14.3.0 | Unity 2020.3.37f1 IL2CPP | NVN |
| [FINAL FANTASY VI](0100AA001415E000/README.md) | `0100AA001415E000` | 1.2.1_5 | 14.3.0 | Unity 2020.3.37f1 IL2CPP | NVN |
| [FINAL FANTASY X/X-2 HD Remaster](0100BC300CB48000/README.md) | `0100BC300CB48000` | 1.0.0 (base) | 5.4.0 | PhyreEngine (Virtuos) | NVN |
| [FINAL FANTASY XII THE ZODIAC AGE](0100EB100AB42000/README.md) | `0100EB100AB42000` | 1.1.0 | 6.4.0 | PhyreEngine | NVN |
| [Fast Fusion](040041E0212AE000/README.md) | `040041E0212AE000` | v262144 (Switch 2) | 20.5.13 (Ounce) | Shin'en's engine | NVN2 |
| [Fire Emblem Engage](0100A6301214E000/README.md) | `0100A6301214E000` | 2.0.0 | 12.3.7 | Unity 2020.3.18f1 IL2CPP, Wwise | NVN |
| [Fire Emblem Fortune's Weave](04007EF01F8AE000/README.md) | `04007EF01F8AE000` | v131072 (Switch 2) | 22.2.0 (Ounce) | Intelligent Systems' engine, NintendoWare | NVN2 |
| [Fire Emblem: Three Houses](010055D009F78000/README.md) | `010055D009F78000` | 1.2.0 | 6.5.0 | Koei Tecmo's KTGL | NVN |
| [Ghost Trick: Phantom Detective](010029B018432000/README.md) | `010029B018432000` | 1.0.0 (base) | 13.3.0 | Capcom's RE Engine, Wwise | NVN |
| [Hades](0100535012974000/README.md) | `0100535012974000` | 1.0.38233 | 9.3.0 | Supergiant Games' engine (The Forge) | Vulkan |
| [Hades II](0100A00019DE0000/README.md) | `0100A00019DE0000` | 1.0.141667 (and base game) | 20.5.15 (base game: 19.3.9) | Supergiant Games' engine | NVN |
| [Hollow Knight](0100633007D48000/README.md) | `0100633007D48000` | 1.5.12620 | 20.5.21 | Unity 6000.0.61f1 IL2CPP, FMOD | NVN |
| [Hollow Knight: Silksong](010013C00E930000/README.md) | `010013C00E930000` | 1.0.30000 | 20.5.8 | Unity 6000.0.50f1 IL2CPP | NVN |
| [Hyrule Warriors: Age of Calamity](01002B00111A2000/README.md) | `01002B00111A2000` | 1.3.0 | 9.6.0 | Koei Tecmo's KTGL | NVN |
| [Hyrule Warriors: Age of Imprisonment](04003F40232DE000/README.md) | `04003F40232DE000` | v196608 (Switch 2) | 20.5.15 (Ounce) | Koei Tecmo's KTGL | NVN2 |
| [Hyrule Warriors: Definitive Edition](0100AE00096EA000/README.md) | `0100AE00096EA000` | 1.0.1 | 3.5.1 | Koei Tecmo's KTGL | NVN |
| [Kirby Air Riders](040077201BE50000/README.md) | `040077201BE50000` | v458752 (Switch 2) | 20.5.26 (Ounce) | Its own engine (`phx`, `Aurora`) | NVN2 |
| [Kirby and the Forgotten Land](01004D300C5AE000/README.md) | `01004D300C5AE000` | 1.1.0 | 11.4.0 | HAL Laboratory's engine (NintendoWare) | NVN |
| [Kirby Star Allies](01007E3006DDA000/README.md) | `01007E3006DDA000` | 4.0.0a | 4.4.1 | HAL Laboratory's engine (NintendoWare) | NVN |
| [Luigi's Mansion 3](0100DCA0064A6000/README.md) | `0100DCA0064A6000` | 1.4.0 | 7.3.2 | Next Level Games' engine | NVN |
| [Mario & Luigi: Brothership](01006D0017F7A000/README.md) | `01006D0017F7A000` | 1.0.0 | 12.3.2 | Unreal Engine 4.27.2, Wwise | NVN |
| [Mario Golf: Super Rush](0100C9C00E25C000/README.md) | `0100C9C00E25C000` | 4.0.0 | 11.4.0 | Camelot's engine, NintendoWare | NVN |
| [Mario Kart World](0400C3F00006E000/README.md) | `0400C3F00006E000` | v0 (Switch 2) | 19.3.3 (Ounce) | Nintendo EPD (sead / agl / gsys, Pia) | NVN2 |
| [Mario Tennis Fever](0400D4201C6EA000/README.md) | `0400D4201C6EA000` | v327680 (Switch 2) | 20.5.17 (Ounce) | Camelot's engine, NintendoWare | NVN2 |
| [Mario Kart 8 Deluxe](0100152000022000/README.md) | `0100152000022000` | 4.0.0, 4.0.1 | 4.4.0 | Nintendo (sead / agl / gsys, NintendoWare, Pia) | NVN |
| [Mario + Rabbids Kingdom Battle](010067300059A000/README.md) | `010067300059A000` | 1.9.589692 | 4.4.0 | Ubisoft Snowdrop | NVN |
| [Mario + Rabbids Sparks of Hope](0100317013770000/README.md) | `0100317013770000` | 1.6.2225577 | 13.3.5 | Ubisoft Snowdrop | NVN |
| [Mario Party Superstars](01006FE013472000/README.md) | `01006FE013472000` | 1.1.1 | 11.4.3 | NintendoWare Bezel Engine 1.55 | NVN |
| [Mario vs. Donkey Kong](0100B99019412000/README.md) | `0100B99019412000` | 1.0.1 (cartridge base) | 15.3.0 | Nintendo (sead / agl / gsys) | NVN |
| [Mega Man Legacy Collection](01002D4007AE0000/README.md) | `01002D4007AE0000` | 1.0.3 | 3.7.0 | Digital Eclipse's NES emulation | OpenGL |
| [Metro 2033 Redux](0100D4900E82C000/README.md) | `0100D4900E82C000` | 1.0.0 (base) | 8.2.0 | 4A Engine | NVN |
| [Metroid Dread](010093801237C000/README.md) | `010093801237C000` | 2.1.0 | 11.4.3 | MercurySteam's engine | NVN |
| [Metroid Prime 4: Beyond](010019A01E2F2000/README.md) | `010019A01E2F2000` | 1.1.0 | 19.3.15 | Retro Studios' engine | NVN |
| [Metroid Prime Remastered](010012101468C000/README.md) | `010012101468C000` | 1.0.0 (base) | 12.3.1 | Retro Studios' engine | NVN |
| [Minecraft Dungeons II](0100A7C01B792000/README.md) | `0100A7C01B792000` | 1.1.3.0 | 20.5.15 | Unreal Engine 5, Wwise, Havok | NVN |
| [Monster Hunter Rise](0100B04011742000/README.md) | `0100B04011742000` | 16.0.2 | 11.4.3 | Capcom's RE Engine | NVN |
| [Monster Train 2](010051701FB46000/README.md) | `010051701FB46000` | 1.1.1 | 18.3.5 | Unity 2022.3.54f1 IL2CPP | NVN |
| [Need for Speed: Hot Pursuit Remastered](010029B0118E8000/README.md) | `010029B0118E8000` | 1.0.3 | 10.4.1 | Criterion's engine (Stellar Entertainment port) | NVN |
| [NieR:Automata The End of YoRHa Edition](010056B015FE8000/README.md) | `010056B015FE8000` | 1.0.3 | 12.3.9 | PlatinumGames' engine | NVN |
| [NieR:Automata The End of YoRHa Edition, Asian release](0100B8E016F76000/README.md) | `0100B8E016F76000` | 1.0.3 | 12.3.9 | PlatinumGames' engine | NVN |
| [Nintendo Switch 2 Welcome Tour](040057C02159A000/README.md) | `040057C02159A000` | v262144 (Switch 2) | 20.5.29 (Ounce) | NintendoWare Bezel Engine 2.16.0 | NVN2 |
| [Nintendo Switch Sports Resort](04008E001F098000/README.md) | `04008E001F098000` | v65536 (Switch 2) | 22.2.10 (Ounce) | sead / agl / gsys, Havok | NVN2 |
| [OCTOPATH TRAVELER](010057D006492000/README.md) | `010057D006492000` | 1.0.5 | 3.5.1 | Unreal Engine 4.18 | NVN |
| [Octopath Traveler 0](01005270232F2000/README.md) | `01005270232F2000` | 1.0.5 | 19.3.13 | Unreal Engine 5 | NVN |
| [OCTOPATH TRAVELER II](0100A3501946E000/README.md) | `0100A3501946E000` | 1.1.1 | 12.3.2 | Unreal Engine 4.27 | NVN |
| [ŌKAMI HD](0100276009872000/README.md) | `0100276009872000` | 1.0.0 (base) | 4.5.0 | Clover Studio's PS2 engine, remastered; CRIWARE | NVN |
| [Orbitals](040032B023CA4000/README.md) | `040032B023CA4000` | 1.1.2.0 (Switch 2) | 21.4.2 (Ounce) | Unreal Engine 5.6.1, Wwise, Bink 2 | NVN2 |
| [Ori and the Blind Forest: Definitive Edition](010061D00DB74000/README.md) | `010061D00DB74000` | 1.0.2 | 8.2.0 | Unity 2018.4.1f1 IL2CPP, FMOD | NVN |
| [Ori and the Will of the Wisps](01008DD013200000/README.md) | `01008DD013200000` | 1.2.1 | 9.4.0 | Unity 2018.4.24f1 IL2CPP, Wwise | NVN |
| [Overcooked! All You Can Eat](0100F28011892000/README.md) | `0100F28011892000` | 1.0.12 | 10.4.1 | Unity 2019.4.11f1 IL2CPP, FMOD | NVN |
| [Paper Mario: The Origami King](0100A3900C3E2000/README.md) | `0100A3900C3E2000` | 1.0.1 | 8.3.1 | Intelligent Systems' engine on NintendoWare | NVN |
| [Paper Mario: The Thousand-Year Door](0100ECD018EBE000/README.md) | `0100ECD018EBE000` | 1.0.1 | 15.3.2 | Intelligent Systems' engine on NintendoWare | NVN |
| [Patrick's Parabox](0100E44016C22000/README.md) | `0100E44016C22000` | 1.0.1 | 13.3.7 | Unity 2020.3.30f1 IL2CPP | NVN |
| [Persona 4 Golden](010062B01525C000/README.md) | `010062B01525C000` | 1.0.2 | 14.3.0 | Atlus in-house (CRI middleware) | NVN |
| [Persona 5 Royal](01005CA01580E000/README.md) | `01005CA01580E000` | 1.0.2 | 13.3.2 | Atlus GFD / Needle (CRI middleware) | NVN |
| [Pikmin 4](0100B7C00933A000/README.md) | `0100B7C00933A000` | 1.1.1 | 10.4.8 | Unreal Engine 4.26.2 | NVN |
| [Pokémon Brilliant Diamond](0100000011D90000/README.md) | `0100000011D90000` | 1.3.0 | 11.4.3 | Unity 2019.4.27f1 IL2CPP | NVN |
| [Pokémon Legends: Arceus](01001F5010DFA000/README.md) | `01001F5010DFA000` | 1.1.1 | 11.4.0 | Game Freak's engine (between Sword's and Trinity) | NVN |
| [Pokémon Legends: Z-A](0100F43008C44000/README.md) | `0100F43008C44000` | 2.0.2 | 19.3.11 | Game Freak's Trinity engine | NVN |
| [Pokémon Pokopia](0400A3A01EE4C000/README.md) | `0400A3A01EE4C000` | v655360 (Switch 2) | 20.5.25 (Ounce) | Koei Tecmo's KTGL | NVN2 |
| [Pokémon Scarlet](0100A3D008C5C000/README.md) | `0100A3D008C5C000` | 1.0.0 | 13.3.5 | Game Freak's Trinity engine | NVN |
| [Pokémon Shield](01008DB008C2C000/README.md) | `01008DB008C2C000` | 1.3.2 | 7.3.2 | Game Freak's engine (before Trinity) | NVN |
| [Pokémon Sword](0100ABF008968000/README.md) | `0100ABF008968000` | 1.3.2 | 7.3.2 | Game Freak's engine (before Trinity) | NVN |
| [Pokémon Violet](01008F6008C5E000/README.md) | `01008F6008C5E000` | 1.0.0 | 13.3.5 | Game Freak's Trinity engine | NVN |
| [Portal](01007BB017812000/README.md) | `01007BB017812000` | 1.0.3 | 13.3.0 | Valve's Source engine (28 NROs) | NVN |
| [Portal 2](0100ABD01785C000/README.md) | `0100ABD01785C000` | 1.0.3 | 13.3.0 | Valve's Source engine (21 NROs) | NVN |
| [PRAGMATA](0400C76024710000/README.md) | `0400C76024710000` | v196608 (Switch 2) | 20.5.15 (Ounce) | RE Engine, Havok, Wwise | NVN2 |
| [Princess Peach: Showtime!](01007A3009184000/README.md) | `01007A3009184000` | 1.0.0 | 15.3.2 | Unreal Engine 4.27 (Good-Feel), Wwise | NVN |
| [Raging Loop](010020400E1C2000/README.md) | `010020400E1C2000` | 1.0.0 (base) | 7.3.2 | Unity 2018.3.10f1 IL2CPP | NVN |
| [Rayman Legends: Definitive Edition](01005FF002E2A000/README.md) | `01005FF002E2A000` | 1.2 | 1.3.1 | Ubisoft's UbiArt Framework | NVN |
| [Red Dead Redemption](01007820196A6000/README.md) | `01007820196A6000` | 1.0.7 | 15.3.2 | Rockstar's RAGE (Double Eleven port) | NVN |
| [Resident Evil 4](0400569027BF4000/README.md) | `0400569027BF4000` | v131072 (Switch 2) | 21.4.3 (Ounce) | RE Engine, Havok, Wwise | NVN2 |
| [Return of the Obra Dinn](010032E00E6E2000/README.md) | `010032E00E6E2000` | 1.0.1 | 8.2.0 | Unity 2017.4.28f1 IL2CPP | NVN |
| [Rhythm Heaven Groove](0100D9F01D474000/README.md) | `0100D9F01D474000` | 1.0.0 (base) | 21.4.0 | Nintendo's own 2D engine | NVN |
| [ROMANCE OF THE THREE KINGDOMS 8 REMAKE](0100C2A01A730000/README.md) | `0100C2A01A730000` | 1.1.3 | 17.5.3 | Koei Tecmo's KTGL | NVN |
| [ROMANCE OF THE THREE KINGDOMS XIV: Diplomacy and Strategy Expansion Pack](0100ED7012DB2000/README.md) | `0100ED7012DB2000` | 1.0.10 | 10.4.1 | Koei Tecmo's KTGL | NVN |
| [Sea of Stars](01008C0016544000/README.md) | `01008C0016544000` | 2.0.59001 | 16.2.0 | Unity 2021.3.25f1 IL2CPP | NVN |
| [SHIN MEGAMI TENSEI V: Vengeance](010069C01AB82000/README.md) | `010069C01AB82000` | 1.0.3 | 15.3.2 | Unreal Engine 4.27 | NVN |
| [Sid Meier's Civilization VI](010044500C182000/README.md) | `010044500C182000` | 1.2.19 | 8.2.1 | Firaxis, Havok, Wwise | NVN |
| [Sid Meier's Civilization VII](0100C3601518C000/README.md) | `0100C3601518C000` | 1.5.0.1 (Mac; iOS address space open) | 19.3.11 | Firaxis, Coherent Gameface / V8, Wwise | NVN |
| [Silver Pines](0100D5B026844000/README.md) | `0100D5B026844000` | 1.0.0 (base) | 21.4.7 | Unity 6000.3.15f1 IL2CPP | NVN |
| [Sonic Frontiers Definitive Edition](0400921025B32000/README.md) | `0400921025B32000` | v65536 (Switch 2) | 21.4.1 (Ounce) | Hedgehog Engine 2, CRIWARE | NVN2 |
| [Sonic Superstars](01008F701C074000/README.md) | `01008F701C074000` | 1.1.8 | 16.2.0 | Unity 2021.3.25f1 IL2CPP, CRIWARE, FMOD | NVN |
| [STEINS;GATE RE:BOOT](01008BC024FDE000/README.md) | `01008BC024FDE000` | 1.0.3 | 20.5.17 | M2's ADV engine | NVN |
| [Stardew Valley](0100E65002BB8000/README.md) | `0100E65002BB8000` | 1.6.15.13 | 20.5.27 | MonoGame (C# → C++ by BRUTE) | NVN |
| [SteamWorld Dig](01009320084A4000/README.md) | `01009320084A4000` | 1.12.0 | 3.4.0 | Image & Form's own engine (SteamWorld) | NVN |
| [SteamWorld Dig 2](0100CA9002322000/README.md) | `0100CA9002322000` | 4.1.1 | 3.4.0 | Image & Form's own engine (SteamWorld) | NVN |
| [SteamWorld Heist II](010089C01E9CA000/README.md) | `010089C01E9CA000` | 1.5.1 | 17.5.6 | Thunderful's own engine (SteamWorld) | NVN |
| [SteamWorld Heist: Ultimate Edition](010016100A186000/README.md) | `010016100A186000` | 2.2.1 | 4.5.0 | Image & Form's own engine (SteamWorld) | NVN |
| [Streets of Rage 4](0100EC9010258000/README.md) | `0100EC9010258000` | 1.0.9 | 9.3.1 | MonoGame (C# → C++ by BRUTE) | NVN |
| [Subnautica](0100429011144000/README.md) | `0100429011144000` | 1.23.83358 | 13.3.5 | Unity 2019.4.36f1 IL2CPP, FMOD | NVN |
| [Subnautica: Below Zero](010014C011146000/README.md) | `010014C011146000` | 1.23.55063 | 13.3.5 | Unity 2019.4.36f1 IL2CPP, FMOD | NVN |
| [Super Mario 3D All-Stars](010049900F546000/README.md) | `010049900F546000` | 1.1.4 | 10.8.1, 9.5.1 | a launcher (sead / agl), [Super Mario 64](010049900F546001/README.md) (Nintendo's N64 layer), [Super Mario Sunshine](010049900F546002/README.md) (NERD's Hagi); Galaxy is 32-bit ARM | NVN, Vulkan |
| [Super Mario 3D World + Bowser's Fury](010028600EBDA000/README.md) | `010028600EBDA000` | 1.2.2 | 10.4.0 | Nintendo EPD (sead / agl, NintendoWare) | NVN |
| [Super Mario Bros. Wonder](010015100B514000/README.md) | `010015100B514000` | 1.2.1 (and 1.0.0) | 16.2.12 (1.0.0: 16.2.0) | Nintendo EPD (sead / agl) | NVN |
| [Super Mario Galaxy](010099C022B96000/README.md) | `010099C022B96000` | 1.3.1 | 18.3.5 | NERD's Hagi Wii layer (recompiled PowerPC) | Vulkan |
| [Super Mario Galaxy 2](0100FD8022DAA000/README.md) | `0100FD8022DAA000` | 1.4.0 | 18.3.5 | NERD's Hagi Wii layer (recompiled PowerPC) | Vulkan |
| [Super Mario Odyssey](0100000000010000/README.md) | `0100000000010000` | 1.4.1 | 7.3.2 | Nintendo EPD (sead / agl, NintendoWare) | NVN |
| [Super Mario Party Jamboree](0100965017338000/README.md) | `0100965017338000` | 2.3.0 | 17.5.9 | NintendoWare Bezel Engine 2.9 | NVN |
| [Super Mario RPG](0100BC0018138000/README.md) | `0100BC0018138000` | 1.0.1 | 14.3.1 | Unity 2021.3.15f1 IL2CPP, CRIWARE | NVN |
| [Super Monkey Ball Banana Rumble](010031F019294000/README.md) | `010031F019294000` | 2.20 | 17.5.8 | Unity 2022.3.30f1 IL2CPP, CRIWARE, FMOD | NVN |
| [SUPER ROBOT WARS Y](010063301BD50000/README.md) | `010063301BD50000` | 1.4.1 | 18.3.5 | Unity 2022.3.44f1 IL2CPP, CRIWARE | NVN |
| [Super Smash Bros. Ultimate](01006A800016E000/README.md) | `01006A800016E000` | 13.0.5 | 8.2.1 | Bandai Namco / Sora's engine | NVN |
| [Taiko Risshiden V DX](0100346017304000/README.md) | `0100346017304000` | 1.1.1 | 12.3.3 | Koei Tecmo's KTGL | NVN |
| [Team Sonic Racing](010092B0091D0000/README.md) | `010092B0091D0000` | 1.0.3 | 5.6.0 | Sumo Digital's engine, Wwise | NVN |
| [The Great Ace Attorney Chronicles](010036E00FB20000/README.md) | `010036E00FB20000` | 1.0.0 (base) | 10.4.1 | Capcom's MT Framework | NVN |
| [The Legend of Zelda: Breath of the Wild](01007EF00011E000/README.md) | `01007EF00011E000` | 1.9.0 | 20.5.22 | Nintendo EPD (sead / agl / gsys / ksys, Havok) | NVN |
| [The Legend of Zelda: Echoes of Wisdom](01008CF01BAAC000/README.md) | `01008CF01BAAC000` | 1.1.0 | 20.5.1 | NintendoWare (G3d / Ui2d / Vfx) | NVN |
| [The Legend of Zelda: Link's Awakening](01006BB00C6F0000/README.md) | `01006BB00C6F0000` | 1.1.0 | 8.2.0 | Grezzo's engine on NintendoWare | NVN |
| [The Legend of Zelda: Ocarina of Time](0400486024DEC000/README.md) | `0400486024DEC000` | v131072 (Switch 2) | 22.2.8 (Ounce) | Nintendo EPD's sead, agl, gsys, Havok, CRIWARE | NVN2 |
| [The Legend of Zelda: Skyward Sword HD](01002DA013484000/README.md) | `01002DA013484000` | 1.0.1 | 11.4.0 | Nintendo's Wii-era engine, ported by Tantalus | NVN |
| [The Legend of Zelda: Tears of the Kingdom](0100F2C0115B6000/README.md) | `0100F2C0115B6000` | 1.4.3 | 20.5.22 | Nintendo EPD (sead / agl / gsys) | NVN |
| [The Patrick Star Game](01008AF01AD22000/README.md) | `01008AF01AD22000` | 1.0.1 | 16.2.4 | Unity 2022.3 IL2CPP, FMOD | NVN |
| [The Rogue Prince of Persia](01008D9022462000/README.md) | `01008D9022462000` | 1.1.0 | 20.5.29 | Unity 6000.0.64f1 IL2CPP, FMOD | NVN |
| [Trails in the Sky 2nd Chapter](01007A2027548000/README.md) | `01007A2027548000` | 1.0.4 | 21.4.4 | Nihon Falcom's engine | NVN |
| [TRIANGLE STRATEGY](0100CC80140F8000/README.md) | `0100CC80140F8000` | 1.1.1 | 12.3.2 | Unreal Engine 4.27 | NVN |
| [TUNIC](0100DA801624E000/README.md) | `0100DA801624E000` | 1.0.3 | 14.3.0 | Unity 2020.3.36f1 IL2CPP, FMOD | NVN |
| [Unicorn Overlord](010069401ADB8000/README.md) | `010069401ADB8000` | 1.05 | 16.2.4 | Vanillaware's engine | NVN |
| [Unicorn Overlord, Asian release](010054B01AD92000/README.md) | `010054B01AD92000` | 1.05 | 16.2.4 | Vanillaware's engine | NVN |
| [Warhammer Survivors](0100CAA026246000/README.md) | `0100CAA026246000` | 1.0.0 (base) | 21.4.7 | Unity 6000.0.74f1 IL2CPP, FMOD | NVN |
| [Well Dweller](0100217023F6C000/README.md) | `0100217023F6C000` | 1.0.0 | 22.2.0 | GameMaker Studio 2 (its runner) | OpenGL |
| [Xenoblade Chronicles: Definitive Edition](0100FF500E34A000/README.md) | `0100FF500E34A000` | 1.1.2 | 9.3.1 | Monolith's engine | NVN |
| [Xenoblade Chronicles 2](0100E95004038000/README.md) | `0100E95004038000` | 2.1.0 | 3.5.0 | Monolith's engine | NVN |
| [Xenoblade Chronicles 3](010074F013262000/README.md) | `010074F013262000` | 2.2.1 | 12.3.9 | Monolith's engine | NVN |
| [Xenoblade Chronicles X: Definitive Edition](0100453019AA8000/README.md) | `0100453019AA8000` | 1.0.1 | 19.3.2 | Monolith's engine | NVN |
| [Yoshi and the Mysterious Book](0400245021D2C000/README.md) | `0400245021D2C000` | 1.0.2 (Switch 2) | 20.5.15 (Ounce) | Unreal Engine 5.4.4 | NVN2 |
| [Yoshi's Crafted World](01006000040C2000/README.md) | `01006000040C2000` | 1.0.1 | 4.4.1 | Unreal Engine 4.18 era (Good-Feel) | NVN |
**Frame rate** shows the profile's default target or a documented mode for the listed build. A dash means no setting is listed here. The [120 fps option](../../docs/settings.md#frame-rate) was tested on Mac and needs a 120 Hz display. See each game note for measured rates and test conditions.

| Game | Title ID | Build | SDK | Engine | Graphics | Frame rate |
|---|---|---|---|---|---|---|
| [13 Sentinels: Aegis Rim](01003FC01670C000/README.md) | `01003FC01670C000` | 1.10 | 11.4.3 | Vanillaware's engine | NVN | — |
| [13 Sentinels: Aegis Rim, Asian release](01008D7016438000/README.md) | `01008D7016438000` | 1.00 (base) | 11.4.3 | Vanillaware's engine | NVN | — |
| [13 Sentinels: Aegis Rim, Japanese release](010045C014650000/README.md) | `010045C014650000` | 1.00 (base) | 10.8.2 | Vanillaware's engine | NVN | — |
| [A Little to the Left](0100354017668000/README.md) | `0100354017668000` | 3.6.0 | 13.3.7 | Unity 2020.3.26f1 IL2CPP, FMOD | NVN | 60 fps target |
| [Absolum](0100A83022A22000/README.md) | `0100A83022A22000` | 1.1.2 | 18.3.2 | FNA / .NET NativeAOT (FNA3D's NVN driver) | NVN | — |
| [Ace Angler: Fishing Spirits](01007C50132C8000/README.md) | `01007C50132C8000` | 1.2.3 (provisional Mac profile) | 13.3.5 | Unity 2021.2.17f1 IL2CPP, CRIWARE | NVN | — |
| [Ace Attorney Investigations Collection](010005501E68C000/README.md) | `010005501E68C000` | 1.0.0.2 | 17.5.3 | Unity 2022.3.17f1 IL2CPP | NVN | — |
| [ACE COMBAT 7: SKIES UNKNOWN DELUXE EDITION](0100E3401D660000/README.md) | `0100E3401D660000` | 1.0.0 (provisional Mac profile) | 15.3.2 | Unreal Engine 4.18.2, trueSKY, CRIWARE, Wwise | NVN | [60 fps target](0100E3401D660000/README.md#frame-rate) |
| [ACE COMBAT 7: SKIES UNKNOWN DELUXE EDITION (cartridge)](010039301B7E0000/README.md) | `010039301B7E0000` | 1.0.0 (provisional Mac profile) | 15.3.2 | Unreal Engine 4.18.2, trueSKY, CRIWARE, Wwise | NVN | [60 fps target](010039301B7E0000/README.md#frame-rate) |
| [Advance Wars 1+2: Re-Boot Camp](0100300012F2A000/README.md) | `0100300012F2A000` | 1.0.0 (base) | 10.4.1 | Unity 2020.2.1f3 IL2CPP | NVN | — |
| [AI: THE SOMNIUM FILES](010089B00D09C000/README.md) | `010089B00D09C000` | 1.0.1 | 6.4.2 | Unity 2017.4.17f1 IL2CPP | NVN | — |
| [ASTRAL CHAIN](01007300020FA000/README.md) | `01007300020FA000` | 1.0.1 | 6.4.0 | PlatinumGames' engine | NVN | 60 fps target |
| [AI: THE SOMNIUM FILES - nirvanA Initiative](0100713016CCC000/README.md) | `0100713016CCC000` | 1.0.2 | 13.3.5 | Unity 2020.3.30f1 IL2CPP | NVN | — |
| [Alien: Isolation](010075D00E8BA000/README.md) | `010075D00E8BA000` | 1.1.5_64113 | 8.2.0 | Creative Assembly's Cathode, Havok, Wwise | NVN | [60 fps target](010075D00E8BA000/README.md#frame-rate) |
| [ANIMAL WELL](010020D01AD24000/README.md) | `010020D01AD24000` | 1.0.10 | 20.5.7 | its own (not named) | NVN | — |
| [Animal Crossing: New Horizons](01006F8002326000/README.md) | `01006F8002326000` | 3.0.3 | 20.5.4 | Nintendo EPD (sead / agl / gsys) | NVN | — |
| [Aokana - Four Rhythms Across the Blue](0100990011866000/README.md) | `0100990011866000` | 1.01 | 9.4.1 | Unity 2018.4.22f1 IL2CPP, FMOD | NVN | — |
| [Apollo Justice: Ace Attorney Trilogy](010020D01B890000/README.md) | `010020D01B890000` | 1.0.1 | 15.3.2 | Capcom's RE Engine, Havok, Wwise | NVN | [60 fps target](010020D01B890000/README.md#frame-rate) |
| [Assassin's Creed III Remastered](01007F600B134000/README.md) | `01007F600B134000` | 1.0.0 (provisional Mac profile) | 5.4.0 | Ubisoft Scimitar / Anvil | NVN | — |
| [Atelier Ryza 2: Lost Legends & the Secret Fairy](01009A9012022000/README.md) | `01009A9012022000` | 1.0.7 | 9.6.0 | Gust's engine on Koei Tecmo's KTGL | NVN | — |
| [Atelier Ryza 3: Alchemist of the End & the Secret Key](010095E018944000/README.md) | `010095E018944000` | 1.6.0 | 14.3.0 | Gust's engine on Koei Tecmo's KTGL | NVN | [60 fps target](010095E018944000/README.md#frame-rate-and-memory) |
| [Atelier Ryza: Ever Darkness & the Secret Hideout DX](0100199023B2E000/README.md) | `0100199023B2E000` | 1.2.0 | 18.3.2 | Gust's engine on Koei Tecmo's KTGL | NVN | — |
| [Avatar Legends: The Fighting Game](0100CBB027BA4000/README.md) | `0100CBB027BA4000` | 1.0.5 | 21.4.1 | Abare Engine, bgfx, FMOD | NVN | — |
| [Axiom Verge](0100052004384000/README.md) | `0100052004384000` | 1.0.3 | 4.4.0 | MonoGame (C# → C++ by BRUTE) | NVN | — |
| [Baba Is You](01002CD00A51C000/README.md) | `01002CD00A51C000` | 1.0.12 | 19.3.3 | Multimedia Fusion 2 game on MP2 Games' runtime (Lua) | NVN | — |
| [BALL x PIT](010086A022444000/README.md) | `010086A022444000` | 1.293 | 20.5.19 | Unity 6000.0.62f1 IL2CPP | NVN | — |
| [Balatro](0100CD801CE5E000/README.md) | `0100CD801CE5E000` | 1.1.3 | 18.3.2 | LÖVE 11.4 (love-nx, LuaJIT, SDL) | OpenGL | — |
| [Bastion](010038600B27E000/README.md) | `010038600B27E000` | 1.0.0 (base) | 5.4.0 | Supergiant Games' engine on MonoGame 3.0 | NVN | — |
| [Baten Kaitos I & II HD Remaster](0100C07018CA6000/README.md) | `0100C07018CA6000` | 1.0.3 | 16.2.0 | Unity 2021.3.27f1 IL2CPP (launcher, [Baten Kaitos I](0100C07018CA6001/README.md), [Baten Kaitos II](0100C07018CA6002/README.md)) | NVN | — |
| [Batman: Arkham Asylum](0100E870163CA000/README.md) | `0100E870163CA000` | 1.0.1 (provisional Mac profile) | 14.3.0 | Unreal Engine 3 (Rocksteady), FMOD, Scaleform, Bink | NVN | — |
| [Batman: Arkham Knight](0100ACD0163D0000/README.md) | `0100ACD0163D0000` | 1.0.5 | 14.3.0 | Unreal Engine 3 (Rocksteady), Wwise | NVN | — |
| [Bayonetta](010076F0049A2000/README.md) | `010076F0049A2000` | 1.1 | 3.6.0 | PlatinumGames' engine (Wii U form) | NVN | — |
| [Bayonetta 2](01007960049A0000/README.md) | `01007960049A0000` | 1.2 | 3.6.0 | PlatinumGames' engine (Wii U form) | NVN | — |
| [Bayonetta 3](01004A4010FEA000/README.md) | `01004A4010FEA000` | 1.2.0 | 13.3.2 | PlatinumGames' engine | NVN | — |
| [Bayonetta Origins: Cereza and the Lost Demon](0100CF5010FEC000/README.md) | `0100CF5010FEC000` | 1.0.0 (base) | 13.3.2 | PlatinumGames' engine | NVN | — |
| [The Binding of Isaac: Rebirth](01009BC00C38A000/README.md) | `01009BC00C38A000` | 1.0 (base) | 5.5.0 | its own engine | NVN | — |
| [Big Brain Academy: Brain vs. Brain](0100620012D6E000/README.md) | `0100620012D6E000` | 1.2.0 | 11.4.3 | NintendoWare Bezel Engine 1.56 | NVN | — |
| [BioShock Remastered](0100AD10102B2000/README.md) | `0100AD10102B2000` | 1.0.2 (provisional Mac profile) | 9.3.1 | Unreal Engine 3 (Blind Squirrel), Scaleform, Bink | NVN | — |
| [BioShock 2 Remastered](01002620102C6000/README.md) | `01002620102C6000` | 1.0.2 (provisional Mac profile) | 9.3.1 | Unreal Engine 3 (Blind Squirrel), Scaleform, Bink | NVN | — |
| [Blasphemous](0100698009C6E000/README.md) | `0100698009C6E000` | 1.0.8 | 8.3.1 | Unity 2017.4.28f1 IL2CPP, FMOD | NVN | — |
| [Blasphemous 2](010040801A4C8000/README.md) | `010040801A4C8000` | 1.0.8 | 15.3.2 | Unity 2021.3.20f1 IL2CPP, FMOD | NVN | — |
| [Bloodstained: Curse of the Moon](01004B800AF5A000/README.md) | `01004B800AF5A000` | 1.1.1 | 4.5.0 | Inti Creates' engine | NVN | — |
| [Bloodstained: Curse of the Moon 2](01004680124E6000/README.md) | `01004680124E6000` | 1.3.2 | 10.6.0 | Inti Creates' engine | NVN | — |
| [Bloodstained: Ritual of the Night](0100BF500207C000/README.md) | `0100BF500207C000` | 1.60 | 7.6.0 | Unreal Engine 4, CRIWARE | NVN | 60 fps target |
| [Bluey's Happy Snaps](01005970258FE000/README.md) | `01005970258FE000` | 1.0.6 | 20.5.17 | Unreal Engine 5.7.3, Wwise | NVN | [60 fps target](01005970258FE000/README.md#frame-rate) |
| [Bluey's Quest For The Gold Pen](0100EF802631A000/README.md) | `0100EF802631A000` | 1.0.4 | 20.5.29 | Unity 6000.0.62f1 IL2CPP, FMOD | NVN | — |
| [Bluey: The Videogame](01008C2019598000/README.md) | `01008C2019598000` | 1.0.13 | 19.3.14 | Unity 2022.3.62f2 IL2CPP, FMOD | NVN | — |
| [Boomerang Fu](010081A00EE62000/README.md) | `010081A00EE62000` | 1.3.7 | 18.3.5 | Unity 2022.3.54f1 IL2CPP, FMOD | NVN | — |
| [Borderlands: Game of the Year Edition](010064800F66A000/README.md) | `010064800F66A000` | 1.0.2 | 9.3.0 | Unreal Engine 3 (package version 595), FMOD | NVN | 60 fps target |
| [Brain Memory Training Academy](0100F5D01DA3A000/README.md) | `0100F5D01DA3A000` | 1.0.0 (base) | 16.2.4 | Unity 2022.3.5f1 IL2CPP | NVN | — |
| [BRAVELY DEFAULT Ⅱ](01006DC010326000/README.md) | `01006DC010326000` | 1.0.0 (base) | 10.4.0 | Unreal Engine 4.23, CRIWARE | NVN | [60 fps target](01006DC010326000/README.md#frame-rate) |
| [Bridge Constructor Portal](010016E004796000/README.md) | `010016E004796000` | 1.1 | 8.3.2 | Unity 2019.1.14f1 IL2CPP, FMOD | NVN | — |
| [Burnout Paradise Remastered](0100DBF01000A000/README.md) | `0100DBF01000A000` | 1.0.0 (base) | 9.3.0 | Criterion's engine | NVN | — |
| [Cadence of Hyrule: Crypt of the NecroDancer featuring The Legend of Zelda](01000B900D8B0000/README.md) | `01000B900D8B0000` | 1.5.0 | 6.5.0 | FMOD | NVN | — |
| [Capcom Arcade 2nd Stadium](0100DC60167B4000/README.md) | `0100DC60167B4000` | 1.0.5 | 13.3.0 | Capcom's RE Engine | NVN | — |
| [Capcom Arcade Stadium](01001E0013208000/README.md) | `01001E0013208000` | 1.0.9 | 10.4.1 | Capcom's RE Engine, Havok, Wwise | NVN | — |
| [CAPCOM BEAT 'EM UP BUNDLE](010094E00B52E000/README.md) | `010094E00B52E000` | 1.0.1 | 5.4.0 | Capcom's MT Framework | NVN | — |
| [CAPCOM FIGHTING COLLECTION](01002DD016E50000/README.md) | `01002DD016E50000` | 1.0.5 | 16.2.4 | Capcom's MT Framework | NVN | — |
| [Captain Toad: Treasure Tracker](01009BF0072D4000/README.md) | `01009BF0072D4000` | 1.4.2 | 8.2.0 | Nintendo EPD Tokyo (`al` over sead / agl) | NVN | — |
| [CAPTAIN TSUBASA 2: WORLD FIGHTERS](01009720213B0000/README.md) | `01009720213B0000` | 1.0.6 | 18.3.1 | Unreal Engine 5.5.4, Wwise, Bink 2 | NVN | — |
| [Castlevania: Belmont's Curse](0100BA4026E94000/README.md) | `0100BA4026E94000` | 1.1.0 | 19.3.16 | Unity 2022.3.62f2 IL2CPP, FMOD | NVN | — |
| [Catherine: Full Body](0100BF00112C0000/README.md) | `0100BF00112C0000` | 1.0.1a | 8.2.1 | Atlus GFD (CRI middleware) | NVN | [60 fps mode](0100BF00112C0000/README.md#frame-rate) |
| [Celeste](01002B30028F6000/README.md) | `01002B30028F6000` | 1.4.1.1 | 15.3.2 | MonoGame (C# → C++ by BRUTE) | NVN | — |
| [Chained Echoes](0100C510166F0000/README.md) | `0100C510166F0000` | 1.1.1 | 14.3.0 | Unity 2020.3.36f1 IL2CPP, NintendoSDK_movie | NVN | — |
| [Clubhouse Games: 51 Worldwide Classics](010047700D540000/README.md) | `010047700D540000` | 1.0.0 (base) | 9.3.1 | NintendoWare Bezel Engine 1.44.0 | NVN | — |
| [Core Keeper](010070201D1BA000/README.md) | `010070201D1BA000` | 1.3.0.5 | 20.5.21 | Unity 6000.0.59f2 IL2CPP, FMOD | NVN | [60 fps target](010070201D1BA000/README.md#frame-rate) |
| [Cozy Land](0100777022394000/README.md) | `0100777022394000` | 1.0.0 (base) | 17.5.8 | Unity 2023.2.20f1 IL2CPP | NVN | — |
| [Cult of the Lamb](01002E7016C46000/README.md) | `01002E7016C46000` | 1.5.28 | 19.3.14 | Unity 2022.3.62f3 IL2CPP, FMOD | NVN | — |
| [Cuphead](0100A5C00D162000/README.md) | `0100A5C00D162000` | 1.3.7 | 5.5.0 | Unity 2017.4.9f1 IL2CPP | NVN | — |
| [Curious Expedition](010079500E0DA000/README.md) | `010079500E0DA000` | 1.0.4 | 9.3.1 | Unity 2018.4.11f1 IL2CPP, FMOD | NVN | — |
| [Curious Expedition 2](010033500E0DC000/README.md) | `010033500E0DC000` | 3.3.2 | 12.3.6 | Unity 2020.3.14f1 IL2CPP, FMOD | NVN | — |
| [Cyberpunk 2077](0400DDB020648000/README.md) | `0400DDB020648000` | v262144 (Switch 2) | 20.5.3 (Ounce) | REDengine 4, Wwise | NVN2 | — |
| [Cytus α](010063100B2C2000/README.md) | `010063100B2C2000` | 1.0.6 | 6.4.2 | Unity 2018.2.18f1 IL2CPP, FMOD | NVN | — |
| [Danganronpa: Trigger Happy Havoc Anniversary Edition](0100812014172000/README.md) | `0100812014172000` | 1.0.1 (provisional Mac profile) | 10.4.1 | Unity 2020.1.17f1 IL2CPP, FMOD | NVN | — |
| [Danganronpa 2: Goodbye Despair Anniversary Edition](010083A014174000/README.md) | `010083A014174000` | 1.0.1 (provisional Mac profile) | 10.4.1 | Unity 2020.1.17f1 IL2CPP, FMOD | NVN | — |
| [Danganronpa S: Ultimate Summer Camp](0100DF3014170000/README.md) | `0100DF3014170000` | 1.0.3 (provisional Mac profile) | 10.4.1 | Unity 2020.1.17f1 IL2CPP, FMOD | NVN | — |
| [Danganronpa V3: Killing Harmony Anniversary Edition](010063F014176000/README.md) | `010063F014176000` | 1.0.2 (provisional Mac profile) | 10.4.1 | Unity 2020.1.17f1 IL2CPP, FMOD | NVN | [60 fps target](010063F014176000/README.md#frame-rate) |
| [DARK SOULS: REMASTERED](01004AB00A260000/README.md) | `01004AB00A260000` | 1.0.3 | 4.5.0 | FromSoftware's engine | NVN | [60 fps mode](01004AB00A260000/README.md#frame-rate) |
| [DAVE THE DIVER](010097F018538000/README.md) | `010097F018538000` | 1.0.6.1267 | 20.5.29 | Unity 6000.0.52f1 IL2CPP, FMOD | NVN | — |
| [Dead Cells](0100646009FBE000/README.md) | `0100646009FBE000` | 1.25.0 | 13.3.5 | Heaps / HashLink (HL/C) | NVN | — |
| [Demon Slayer -Kimetsu no Yaiba- The Hinokami Chronicles 2](0100AD80208A8000/README.md) | `0100AD80208A8000` | 2.01 | 20.5.17 | Unreal Engine 5, CRIWARE | NVN | [60 fps target](0100AD80208A8000/README.md#frame-rate) |
| [Devil May Cry 3 Special Edition](01007B600D5BC000/README.md) | `01007B600D5BC000` | 1.0.1 | 8.2.0 | Capcom's DMC3 engine, FMOD | NVN | — |
| [Diablo II: Resurrected](0100726014352000/README.md) | `0100726014352000` | 1.0.34.0 | 11.4.3 | Blizzard's D2R engine, FMOD | NVN | [60 fps mode](0100726014352000/README.md#what-it-needs) |
| [Diablo III: Eternal Collection](01001B300B9BE000/README.md) | `01001B300B9BE000` | 2.7.7.92380 | 8.2.0 | Blizzard's engine, FMOD | NVN | — |
| [Digimon Story Cyber Sleuth: Complete Edition](010014E00DB56000/README.md) | `010014E00DB56000` | 1.0.3 | 6.4.0 | Media.Vision MVGL | OpenGL | — |
| [Digimon Story Time Stranger](010062E01FE0C000/README.md) | `010062E01FE0C000` | 1.2.2 | 20.5.21 | Media.Vision MVGL | NVN | — |
| [Divinity: Original Sin 2 - Definitive Edition](010027400CDC6000/README.md) | `010027400CDC6000` | 1.0.12 | 9.3.0 | Larian's engine, Wwise | NVN | 60 fps target |
| [Donkey Kong Bananza](040074A01BF12000/README.md) | `040074A01BF12000` | v458752 (Switch 2) | 20.5.19 (Ounce) | Nintendo EPD (sead / agl / gsys) | NVN2 | — |
| [Splatoon Raiders](0400380020056000/README.md) | `0400380020056000` | v65536 (Switch 2) | 21.4.4 (Ounce) | Nintendo EPD (sead / agl / gsys) | NVN2 | — |
| [Star Fox](0400E88025B1A000/README.md) | `0400E88025B1A000` | v131072 (Switch 2) | 21.4.4 (Ounce) | Its own engine (`vrender`, `vfs`), Wwise | NVN2 | — |
| [Donkey Kong Country Returns HD](01009D901BC56000/README.md) | `01009D901BC56000` | 1.1.0 | 18.3.5 | Unity 6000.0.28f1 IL2CPP | NVN | — |
| [Donkey Kong Country: Tropical Freeze](0100C1F0051B6000/README.md) | `0100C1F0051B6000` | 1.0.2 | 4.4.0 | Retro Studios' engine | NVN | — |
| [DOOM + DOOM II](01008CB01E52E000/README.md) | `01008CB01E52E000` | 1.0.6 | 17.5.3 | KEX Engine | NVN | — |
| [DOOM 3](010029D00E740000/README.md) | `010029D00E740000` | 1.0.5 | 14.3.0 | id Tech 4 (BFG Edition renderer), FMOD | OpenGL | — |
| [DRAGON BALL FighterZ](0100A250097F0000/README.md) | `0100A250097F0000` | 01.50 | 4.5.0 | Unreal Engine 4.19.1 | NVN | — |
| [DRAGON BALL XENOVERSE 2 FOR NINTENDO SWITCH](010078D000F88000/README.md) | `010078D000F88000` | 1.26.01 | 10.4.1 | Dimps' engine, Havok, CRIWARE | NVN | — |
| [DRAGON BALL: Sparking! ZERO](010035F022078000/README.md) | `010035F022078000` | 2.0.76 | 14.3.0 | Unreal Engine 5.1.1, CRIWARE | NVN | 60 fps target, [120 fps option](010035F022078000/README.md#frame-rate) |
| [DRAGON BALL Z: KAKAROT + A NEW POWER AWAKENS SET](010051C0134F8000/README.md) | `010051C0134F8000` | 1.70 | 9.3.1 | Unreal Engine 4.24, CRIWARE | NVN | — |
| [DRAGON QUEST BUILDERS 2](010042000A986000/README.md) | `010042000A986000` | 1.7.3d | 5.4.0 | Koei Tecmo's KTGL | NVN | — |
| [DRAGON QUEST I & II HD-2D Remake](0100D7C01F254000/README.md) | `0100D7C01F254000` | 1.0.2 | 18.3.2 | Unreal Engine 4.27.2 | NVN | 60 fps target |
| [DRAGON QUEST III HD-2D Remake](01003E601E324000/README.md) | `01003E601E324000` | 1.1.2 | 16.2.6 | Unreal Engine 4.27 | NVN | 60 fps target |
| [DRAGON QUEST VII Reimagined](0100A9D01C446000/README.md) | `0100A9D01C446000` | 1.2.0 | 19.3.1 | Unreal Engine 4.27 | NVN | 60 fps target |
| [DRAGON QUEST XI S: Echoes of an Elusive Age – Definitive Edition](01006C300E9F0000/README.md) | `01006C300E9F0000` | 1.0.4 | 7.3.2 | Unreal Engine 4.18 | NVN | 60 fps target |
| [EA SPORTS FC 27](0100C49025D3E000/README.md) | `0100C49025D3E000` | 1.8d.310c | 22.2.0 | Frostbite 2025.1.2 (its NVN renderer in an NRO) | NVN | 60 fps target |
| [ENDER LILIES: Quietus of the Knights](0100CCF012E9A000/README.md) | `0100CCF012E9A000` | 1.1.5c | 10.4.0 | Unreal Engine 4.27, FMOD | NVN | — |
| [ESP Ra.De. Ψ](0100F9600E746000/README.md) | `0100F9600E746000` | 1.4.1 | 7.4.0 | M2's engine (`m2engage`), emulating Cave's 1998 arcade board in NROs | NVN | — |
| [Factorio](01004200189F4000/README.md) | `01004200189F4000` | 2.0.76 | 21.4.2 | Wube Software's engine, SDL | OpenGL | — |
| [Farming Simulator 26: Nintendo Switch Edition](0100D440269E8000/README.md) | `0100D440269E8000` | 1.0.1.0 | 20.5.4 | GIANTS Engine | NVN | — |
| [Fate/hollow ataraxia REMASTERED](010070E022546000/README.md) | `010070E022546000` | 1.0.2 | 16.2.6 | TYPE-MOON's Fuzz engine (`smash::fw`) | OpenGL | — |
| [Fate/stay night REMASTERED](010023301E41C000/README.md) | `010023301E41C000` | 1.4.1 | 16.2.6 | TYPE-MOON's Fuzz engine (`smash::fw`) | OpenGL | — |
| [FINAL FANTASY CRYSTAL CHRONICLES Remastered Edition](0100CE4010AAC000/README.md) | `0100CE4010AAC000` | 1.0.3 | 8.2.1 | Unity 2018.4.2f1 IL2CPP, FMOD | NVN | — |
| [FINAL FANTASY RESONANCE](0100606026F12000/README.md) | `0100606026F12000` | 1.0.1 | 20.5.17 | Unreal Engine 5.6.1 | NVN | 60 fps target |
| [FINAL FANTASY RESONANCE, Asian release](0100B8A026F14000/README.md) | `0100B8A026F14000` | 1.0.1 | 20.5.17 | Unreal Engine 5.6.1 | NVN | 60 fps target |
| [FINAL FANTASY TACTICS - The Ivalice Chronicles](010038B015560000/README.md) | `010038B015560000` | 1.4.0 | 19.3.9 | Square Enix's engine | NVN | — |
| [FINAL FANTASY V](0100AA201415C000/README.md) | `0100AA201415C000` | 1.2.0_5 | 14.3.0 | Unity 2020.3.37f1 IL2CPP | NVN | — |
| [FINAL FANTASY VI](0100AA001415E000/README.md) | `0100AA001415E000` | 1.2.1_5 | 14.3.0 | Unity 2020.3.37f1 IL2CPP | NVN | — |
| [FINAL FANTASY VIII Remastered](01008B900DC0A000/README.md) | `01008B900DC0A000` | 1.0.1_5 | 7.4.0 | BaseEngine | OpenGL | — |
| [FINAL FANTASY X/X-2 HD Remaster](0100BC300CB48000/README.md) | `0100BC300CB48000` | 1.0.0 (base) | 5.4.0 | PhyreEngine (Virtuos) | NVN | — |
| [FINAL FANTASY XII THE ZODIAC AGE](0100EB100AB42000/README.md) | `0100EB100AB42000` | 1.1.0 | 6.4.0 | PhyreEngine | NVN | — |
| [Fast Fusion](040041E0212AE000/README.md) | `040041E0212AE000` | v262144 (Switch 2) | 20.5.13 (Ounce) | Shin'en's engine | NVN2 | — |
| [FIFA 23 Legacy Edition](01001C8016B4E000/README.md) | `01001C8016B4E000` | 1.0.0, 1.0.3 | 13.3.5 | EA proprietary engine | NVN | — |
| [Fire Emblem Engage](0100A6301214E000/README.md) | `0100A6301214E000` | 2.0.0 | 12.3.7 | Unity 2020.3.18f1 IL2CPP, Wwise | NVN | 60 fps target |
| [Fire Emblem Fortune's Weave](04007EF01F8AE000/README.md) | `04007EF01F8AE000` | v131072 (Switch 2) | 22.2.0 (Ounce) | Intelligent Systems' engine, NintendoWare | NVN2 | 60 fps target, [120 fps option](04007EF01F8AE000/README.md#frame-rate) |
| [Fire Emblem: Three Houses](010055D009F78000/README.md) | `010055D009F78000` | 1.2.0 | 6.5.0 | Koei Tecmo's KTGL | NVN | [60 fps mode](010055D009F78000/README.md#frame-rate) |
| [Frostpunk](0100B1C0249B4000/README.md) | `0100B1C0249B4000` | 1.0.1 (Mac tested) | 20.5.19 | 11 bit studios' Liquid Engine | NVN | [60 fps target](0100B1C0249B4000/README.md#frame-rate) |
| [Game Boy – Nintendo Classics](0100C62011050000/README.md) | `0100C62011050000` | 3.1.0 | 20.5.3 | Nintendo's own Game Boy / Game Boy Color emulator (Lua UI, NintendoSDK_movie) | NVN | — |
| [Game Boy Advance – Nintendo Classics](010012F017576000/README.md) | `010012F017576000` | 3.2.0 | 20.5.3 | Nintendo's own Game Boy Advance emulator (Lua UI, NintendoSDK_movie) | NVN | — |
| [Ghost Trick: Phantom Detective](010029B018432000/README.md) | `010029B018432000` | 1.0.0 (base) | 13.3.0 | Capcom's RE Engine, Wwise | NVN | — |
| [Grand Theft Auto III – The Definitive Edition](0100C3C012718000/README.md) | `0100C3C012718000` | 1.0.8 (Mac tested) | 10.4.1 | Unreal Engine 4.26, NintendoSDK_movie | NVN | [60 fps target](0100C3C012718000/README.md#frame-rate) |
| [Grand Theft Auto: San Andreas – The Definitive Edition](010065A014024000/README.md) | `010065A014024000` | 1.0.8 (Mac tested) | 10.4.1 | Unreal Engine 4.26, NintendoSDK_movie | NVN | [60 fps target](010065A014024000/README.md#frame-rate) |
| [Grand Theft Auto: Vice City – The Definitive Edition](0100182014022000/README.md) | `0100182014022000` | 1.0.8 (Mac tested) | 10.4.1 | Unreal Engine 4.26, NintendoSDK_movie | NVN | [60 fps target](0100182014022000/README.md#frame-rate) |
| [Graveyard Keeper](0100B6800B5C8000/README.md) | `0100B6800B5C8000` | 1.0.0.4633 | 7.3.2 | Unity 2018.3.6f1 IL2CPP, FMOD, NintendoSDK_movie | NVN | [60 fps target](0100B6800B5C8000/README.md#frame-rate) |
| [Graveyard Keeper 2](0100005027A18000/README.md) | `0100005027A18000` | 1.0.5 | 21.4.4 | Unity 6000.3.9f1 IL2CPP, FMOD, NintendoSDK_movie | NVN | [60 fps target](0100005027A18000/README.md#frame-rate) |
| [Green Hell](0100453012FEA000/README.md) | `0100453012FEA000` | 1.0 (base, Mac tested) | 10.4.1 | Unity 2019.4.4f1 IL2CPP, FMOD | NVN | [60 fps target](0100453012FEA000/README.md#frame-rate) |
| [GRIME](0100F300169B6000/README.md) | `0100F300169B6000` | 1.3.9 (Mac tested) | 16.2.6 | Unity 2021.3.30f1 IL2CPP, FMOD, NintendoSDK_movie | NVN | [60 fps target](0100F300169B6000/README.md#frame-rate) |
| [GRIME II](010003402954C000/README.md) | `010003402954C000` | 1.3.19000 (Mac tested) | 21.4.4 | Unity 6000.3.13f1 IL2CPP, FMOD, NintendoSDK_movie | NVN | [60 fps target](010003402954C000/README.md#frame-rate) |
| [Guacamelee! 2](01007E100456C000/README.md) | `01007E100456C000` | 1.0.4 (provisional Mac profile) | 5.3.0 | DrinkBox Studios' engine, FMOD | NVN | — |
| [Hades](0100535012974000/README.md) | `0100535012974000` | 1.0.38233 | 9.3.0 | Supergiant Games' engine (The Forge) | Vulkan | — |
| [Hades II](0100A00019DE0000/README.md) | `0100A00019DE0000` | 1.0.141667 (and base game) | 20.5.15 (base game: 19.3.9) | Supergiant Games' engine | NVN | — |
| [Hogwarts Legacy](0100F7E00C70E000/README.md) | `0100F7E00C70E000` | 1.0.5 | 17.5.4 | Unreal Engine 4.27, Wwise, Bink | NVN | [60 fps target](0100F7E00C70E000/README.md#frame-rate) |
| [Hollow Knight](0100633007D48000/README.md) | `0100633007D48000` | 1.5.12620 | 20.5.21 | Unity 6000.0.61f1 IL2CPP, FMOD | NVN | 60 fps target, [120 fps option](0100633007D48000/README.md#frame-rate) |
| [Hollow Knight: Silksong](010013C00E930000/README.md) | `010013C00E930000` | 1.0.30000 | 20.5.8 | Unity 6000.0.50f1 IL2CPP | NVN | 60 fps target, [120 fps option](010013C00E930000/README.md#frame-rate) |
| [Hyrule Warriors: Age of Calamity](01002B00111A2000/README.md) | `01002B00111A2000` | 1.3.0 | 9.6.0 | Koei Tecmo's KTGL | NVN | 60 fps target |
| [Hyrule Warriors: Age of Imprisonment](04003F40232DE000/README.md) | `04003F40232DE000` | v196608 (Switch 2) | 20.5.15 (Ounce) | Koei Tecmo's KTGL | NVN2 | — |
| [Hyrule Warriors: Definitive Edition](0100AE00096EA000/README.md) | `0100AE00096EA000` | 1.0.1 | 3.5.1 | Koei Tecmo's KTGL | NVN | — |
| [Iconoclasts](0100BC60099FE000/README.md) | `0100BC60099FE000` | 1.15p | 5.3.0 | its own engine | NVN | — |
| [Immortals Fenyx Rising](01004A600EC0A000/README.md) | `01004A600EC0A000` | 1.3.4 (Mac prologue verified) | 10.4.0 | Ubisoft Anvil, Havok, Wwise | NVN | — |
| [It Takes Two](010092A0172E4000/README.md) | `010092A0172E4000` | 1.0.3 | 13.3.5 | Unreal Engine 4 (Hazelight, AngelScript), Wwise | NVN | 60 fps target |
| [Kirby Air Riders](040077201BE50000/README.md) | `040077201BE50000` | v458752 (Switch 2) | 20.5.26 (Ounce) | Its own engine (`phx`, `Aurora`) | NVN2 | — |
| [Kirby and the Forgotten Land](01004D300C5AE000/README.md) | `01004D300C5AE000` | 1.1.0 | 11.4.0 | HAL Laboratory's engine (NintendoWare) | NVN | — |
| [Kirby and the Forgotten Land – Nintendo Switch 2 Edition + Star-Crossed World](04004D300C5AE001/README.md) | `04004D300C5AE001` | 1.1.0 (Switch 2) | 19.3.7 (Ounce) | HAL Laboratory's engine (NintendoWare) | NVN2 | — |
| [Kirby's Dream Buffet](0100A8E016236000/README.md) | `0100A8E016236000` | 1.0.0 | 13.3.0 | HAL Laboratory's engine (Basil, NintendoWare) | NVN | — |
| [Kirby Star Allies](01007E3006DDA000/README.md) | `01007E3006DDA000` | 4.0.0a | 4.4.1 | HAL Laboratory's engine (NintendoWare) | NVN | — |
| [L.A. Noire](0100830004FB6000/README.md) | `0100830004FB6000` | 1.2 | 1.3.1 | Team Bondi's engine (Havok, FMOD) | NVN | — |
| [LEGO Harry Potter Collection](010052A00B5D2000/README.md) | `010052A00B5D2000` | 1.0.1 | 5.4.0 | Traveller's Tales / Double Eleven | NVN | — |
| [LEGO MARVEL Super Heroes](01006F600FFC8000/README.md) | `01006F600FFC8000` | 1.0.1 | 9.3.1 | Traveller's Tales' engine, Havok | NVN | 60 fps target |
| [LEGO Star Wars: The Skywalker Saga](010042D00D900000/README.md) | `010042D00D900000` | 1.10.0 | 12.3.6 | Traveller's Tales' engine | NVN | 60 fps target |
| [Love Is All Around 2](0100D2C024D06000/README.md) | `0100D2C024D06000` | 1.16.0.223 (provisional Mac profile) | 19.3.14 | Unity 2022.3.62f1 IL2CPP, FMOD | NVN | — |
| [Luigi's Mansion 3](0100DCA0064A6000/README.md) | `0100DCA0064A6000` | 1.4.0 | 7.3.2 | Next Level Games' engine | NVN | 60 fps target |
| [Mario & Luigi: Brothership](01006D0017F7A000/README.md) | `01006D0017F7A000` | 1.0.0 | 12.3.2 | Unreal Engine 4.27.2, Wwise | NVN | 60 fps target, [120 fps option](01006D0017F7A000/README.md#frame-rate) |
| [Mario Golf: Super Rush](0100C9C00E25C000/README.md) | `0100C9C00E25C000` | 4.0.0 | 11.4.0 | Camelot's engine, NintendoWare | NVN | — |
| [Mario Kart World](0400C3F00006E000/README.md) | `0400C3F00006E000` | v0, v917504 (Switch 2) | 19.3.3 (Ounce) | Nintendo EPD (sead / agl / gsys, Pia) | NVN2 | 60 fps target |
| [Mario Tennis Fever](0400D4201C6EA000/README.md) | `0400D4201C6EA000` | v327680 (Switch 2) | 20.5.17 (Ounce) | Camelot's engine, NintendoWare | NVN2 | — |
| [Mario Kart 8 Deluxe](0100152000022000/README.md) | `0100152000022000` | 4.0.0, 4.0.1 | 4.4.0 | Nintendo (sead / agl / gsys, NintendoWare, Pia) | NVN | — |
| [Mario + Rabbids Kingdom Battle](010067300059A000/README.md) | `010067300059A000` | 1.9.589692 | 4.4.0 | Ubisoft Snowdrop | NVN | [60 fps target](010067300059A000/README.md#frame-rate) |
| [Mario + Rabbids Sparks of Hope](0100317013770000/README.md) | `0100317013770000` | 1.6.2225577 | 13.3.5 | Ubisoft Snowdrop | NVN | — |
| [Mario Party Superstars](01006FE013472000/README.md) | `01006FE013472000` | 1.1.1 | 11.4.3 | NintendoWare Bezel Engine 1.55 | NVN | — |
| [Mario vs. Donkey Kong](0100B99019412000/README.md) | `0100B99019412000` | 1.0.1 (cartridge base) | 15.3.0 | Nintendo (sead / agl / gsys) | NVN | — |
| [Mega Man Legacy Collection](01002D4007AE0000/README.md) | `01002D4007AE0000` | 1.0.3 | 3.7.0 | Digital Eclipse's NES emulation | OpenGL | — |
| [METAL GEAR SOLID: Peace Walker - Master Collection Version](010099801C4FA000/README.md) | `010099801C4FA000` | 1.3.0 | 19.3.11 | a launcher (Unity 6000.1.2f1 IL2CPP, FMOD), [Peace Walker HD Edition](010099801C4FA001/README.md) (Konami's PSP/HD engine) | NVN | — |
| [METAL GEAR SOLID: Peace Walker - Master Collection Version, Japanese release](0100C6F01C4F8000/README.md) | `0100C6F01C4F8000` | 1.3.0 | 19.3.11 | a launcher (Unity 6000.1.2f1 IL2CPP, FMOD), [Peace Walker HD Edition](0100C6F01C4F8001/README.md) (Konami's PSP/HD engine) | NVN | — |
| [Metro 2033 Redux](0100D4900E82C000/README.md) | `0100D4900E82C000` | 1.0.0 (base) | 8.2.0 | 4A Engine | NVN | — |
| [Metroid Dread](010093801237C000/README.md) | `010093801237C000` | 2.1.0 | 11.4.3 | MercurySteam's engine | NVN | — |
| [Metroid Prime 4: Beyond](010019A01E2F2000/README.md) | `010019A01E2F2000` | 1.1.0 | 19.3.15 | Retro Studios' engine | NVN | — |
| [Metroid Prime Remastered](010012101468C000/README.md) | `010012101468C000` | 1.0.0 (base) | 12.3.1 | Retro Studios' engine | NVN | — |
| [Minecraft Dungeons II](0100A7C01B792000/README.md) | `0100A7C01B792000` | 1.1.3.0 | 20.5.15 | Unreal Engine 5, Wwise, Havok | NVN | 60 fps target, [120 fps option](0100A7C01B792000/README.md#frame-rate) |
| [Minecraft for Nintendo Switch](0100D71004694000/README.md) | `0100D71004694000` | 1.26.62 | 20.5.14 | RenderDragon, FMOD | Vulkan | — |
| [Minecraft Legends](01007C6012CC8000/README.md) | `01007C6012CC8000` | 1.18.19068.0 (Mac campaign intro checked) | 14.3.0 | RenderDragon, FMOD, Bink 2 | NVN | — |
| [Minecraft: Nintendo Switch Edition](01006BD001E06000/README.md) | `01006BD001E06000` | 1.0.17 | 4.4.1 | 4J Studios' engine | NVN | — |
| [Monster Hunter Rise](0100B04011742000/README.md) | `0100B04011742000` | 16.0.2 | 11.4.3 | Capcom's RE Engine | NVN | 60 fps target |
| [Monster Train 2](010051701FB46000/README.md) | `010051701FB46000` | 1.1.1 | 18.3.5 | Unity 2022.3.54f1 IL2CPP | NVN | [60 fps mode](010051701FB46000/README.md#frame-rate) |
| [Monument Valley](0100A0D02127E000/README.md) | `0100A0D02127E000` | 1.0.643 (base) | 18.3.2 | Unity 2022.3.53f1 IL2CPP, FMOD | NVN | 60 fps in the opening puzzle on Mac |
| [Monument Valley 2](010078C021280000/README.md) | `010078C021280000` | 1.0.385 (base) | 18.3.2 | Unity 2022.3.53f1 IL2CPP, Wwise | NVN | 60 fps in the opening puzzle on Mac |
| [Monument Valley 3](0100EC70226F0000/README.md) | `0100EC70226F0000` | 1.5.20461 | 20.5.19 | Unity 6000.0.54f1 IL2CPP, Wwise | NVN | 60 fps in the opening puzzle on Mac |
| [Mortal Kombat 11](0100F2200C984000/README.md) | `0100F2200C984000` | 1.0.26 | 9.3.1 | NetherRealm's Unreal Engine 3, Wwise, Havok | NVN | — |
| [NARUTO SHIPPUDEN: Ultimate Ninja STORM 3 Full Burst](01006BB00800A000/README.md) | `01006BB00800A000` | 1.0.1 | 4.4.0 | CyberConnect2, CRIWARE | NVN | [60 fps in Mac VS Battle](01006BB00800A000/README.md#frame-rate) |
| [NARUTO SHIPPUDEN: ULTIMATE NINJA STORM 4 ROAD TO BORUTO](01003F800CF5C000/README.md) | `01003F800CF5C000` | 1.1.0 | 8.2.1 | CyberConnect2, CRIWARE | NVN + OpenGL ES | [60 fps in Mac VS Battle](01003F800CF5C000/README.md#frame-rate) |
| [NARUTO X BORUTO Ultimate Ninja STORM CONNECTIONS](0100D2D0190A4000/README.md) | `0100D2D0190A4000` | 1.7.1 | 14.3.0 | CyberConnect2, CRIWARE | NVN + OpenGL ES | [60 fps target](0100D2D0190A4000/README.md#frame-rate) |
| [NBA 2K26](0100CBF022E18000/README.md) | `0100CBF022E18000` | 1.10 | 19.3.11 | Visual Concepts | NVN | [60 fps in Mac Quick Play](0100CBF022E18000/README.md#frame-rate) |
| [Need for Speed: Hot Pursuit Remastered](010029B0118E8000/README.md) | `010029B0118E8000` | 1.0.3 | 10.4.1 | Criterion's engine (Stellar Entertainment port) | NVN | 60 fps target |
| [NEEDY STREAMER OVERLOAD](0100918018510000/README.md) | `0100918018510000` | 1.4.0 | 17.5.8 | Unity 2022.3.22f1 IL2CPP, FMOD | NVN | — |
| [NieR:Automata The End of YoRHa Edition](010056B015FE8000/README.md) | `010056B015FE8000` | 1.0.3 | 12.3.9 | PlatinumGames' engine | NVN | 60 fps target |
| [NieR:Automata The End of YoRHa Edition, Asian release](0100B8E016F76000/README.md) | `0100B8E016F76000` | 1.0.3 | 12.3.9 | PlatinumGames' engine | NVN | 60 fps target |
| [Night in the Woods](0100921006A04000/README.md) | `0100921006A04000` | 1.0.2 | 3.5.2 | Unity 5.6.4p1 IL2CPP, FMOD | NVN | — |
| [NINJA GAIDEN: Ragebound](0100781020710000/README.md) | `0100781020710000` | 1.0.7 | 19.3.15 | Unity 2022.3.62f3 IL2CPP | NVN | — |
| [Nintendo 64 – Nintendo Classics](0100C9A00ECE6000/README.md) | `0100C9A00ECE6000` | 4.2.0 | 19.3.11 | Nintendo's N64 emulator (Hovercraft JIT, Lua UI) | Vulkan | — |
| [Nintendo Entertainment System – Nintendo Classics](0100D870045B6000/README.md) | `0100D870045B6000` | 9.1.0 | 20.5.21 | Nintendo's NES emulator (Lua UI) | NVN | — |
| [Nintendo Switch 2 Welcome Tour](040057C02159A000/README.md) | `040057C02159A000` | v262144 (Switch 2) | 20.5.29 (Ounce) | NintendoWare Bezel Engine 2.16.0 | NVN2 | — |
| [Nintendo Switch Sports](0100D2F00D5C0000/README.md) | `0100D2F00D5C0000` | 1.5.0 | 13.3.4 | sead / agl / gsys, Havok | NVN | [60 fps target](0100D2F00D5C0000/README.md#frame-rate) |
| [Nintendo Switch Sports Resort](04008E001F098000/README.md) | `04008E001F098000` | v65536 (Switch 2) | 22.2.10 (Ounce) | sead / agl / gsys, Havok | NVN2 | — |
| [Oceanhorn: Monster of Uncharted Seas](01007D7001D0E000/README.md) | `01007D7001D0E000` | 1.0.1 | 3.7.0 | Cornfox & Bros.' engine | NVN | — |
| [Oceanhorn 2: Knights of the Lost Realm](01006CB010840000/README.md) | `01006CB010840000` | 1.1 | 10.4.1 | Unreal Engine 4.24 | NVN | [60 fps target](01006CB010840000/README.md#frame-rate) |
| [OCTOPATH TRAVELER](010057D006492000/README.md) | `010057D006492000` | 1.0.5 | 3.5.1 | Unreal Engine 4.18 | NVN | 60 fps target |
| [Octopath Traveler 0](01005270232F2000/README.md) | `01005270232F2000` | 1.0.5 | 19.3.13 | Unreal Engine 5 | NVN | 60 fps target |
| [OCTOPATH TRAVELER II](0100A3501946E000/README.md) | `0100A3501946E000` | 1.1.1 | 12.3.2 | Unreal Engine 4.27 | NVN | 60 fps target |
| [ŌKAMI HD](0100276009872000/README.md) | `0100276009872000` | 1.0.0 (base) | 4.5.0 | Clover Studio's PS2 engine, remastered; CRIWARE | NVN | — |
| [Opus Magnum: Complete Edition](0100BE1025DA8000/README.md) | `0100BE1025DA8000` | 1.4.1 | 20.5.19 | Unity 6000.0.58f2 IL2CPP, FMOD | NVN | — |
| [Orbitals](040032B023CA4000/README.md) | `040032B023CA4000` | 1.1.2.0 (Switch 2) | 21.4.2 (Ounce) | Unreal Engine 5.6.1, Wwise, Bink 2 | NVN2 | — |
| [Ori and the Blind Forest: Definitive Edition](010061D00DB74000/README.md) | `010061D00DB74000` | 1.0.2 | 8.2.0 | Unity 2018.4.1f1 IL2CPP, FMOD | NVN | — |
| [Ori and the Will of the Wisps](01008DD013200000/README.md) | `01008DD013200000` | 1.2.1 | 9.4.0 | Unity 2018.4.24f1 IL2CPP, Wwise | NVN | — |
| [Outer Wilds](01003DC0144B6000/README.md) | `01003DC0144B6000` | 1.1.15.1027 | 14.3.0 | Unity 2019.4.40f1 IL2CPP, FMOD | NVN | [60 fps target](01003DC0144B6000/README.md#frame-rate) |
| [Overcooked! 2](01006FD0080B2000/README.md) | `01006FD0080B2000` | 1.0.19 | 20.5.14 | Unity 6000.0.51f1 IL2CPP, FMOD | NVN | [60 fps target](01006FD0080B2000/README.md#frame-rate) |
| [Overcooked! All You Can Eat](0100F28011892000/README.md) | `0100F28011892000` | 1.0.12 | 10.4.1 | Unity 2019.4.11f1 IL2CPP, FMOD | NVN | 60 fps target |
| [Overcooked! Special Edition](01009B900401E000/README.md) | `01009B900401E000` | 1.1.1 | 1.6.0 | Unity 5.5.0p1 IL2CPP, FMOD | NVN | [60 fps target](01009B900401E000/README.md#frame-rate) |
| [Paper Mario: The Origami King](0100A3900C3E2000/README.md) | `0100A3900C3E2000` | 1.0.1 | 8.3.1 | Intelligent Systems' engine on NintendoWare | NVN | — |
| [Paper Mario: The Thousand-Year Door](0100ECD018EBE000/README.md) | `0100ECD018EBE000` | 1.0.1 | 15.3.2 | Intelligent Systems' engine on NintendoWare | NVN | 60 fps target |
| [PARANORMASIGHT: The Mermaid's Curse](0100FA801DB0A000/README.md) | `0100FA801DB0A000` | 1.1.1 | 19.3.13 | Unity 6000.0.46f1 IL2CPP, FMOD | NVN | — |
| [PARANORMASIGHT: The Seven Mysteries of Honjo](01006E5019C5A000/README.md) | `01006E5019C5A000` | 1.2 | 14.3.0 | Unity 2021.3.8f1 IL2CPP, FMOD | NVN | [60 fps target](01006E5019C5A000/README.md#frame-rate) |
| [Patrick's Parabox](0100E44016C22000/README.md) | `0100E44016C22000` | 1.0.1 | 13.3.7 | Unity 2020.3.30f1 IL2CPP | NVN | — |
| [Pentiment](010036F01AE9E000/README.md) | `010036F01AE9E000` | 1.3.2 | 16.2.0 | Unity 2021.3.23f1 IL2CPP, FMOD | NVN | — |
| [Persona 3 Portable](0100DCD01525A000/README.md) | `0100DCD01525A000` | 1.0.2 | 14.3.0 | Atlus in-house (CRI middleware) | NVN | — |
| [Persona 4 Golden](010062B01525C000/README.md) | `010062B01525C000` | 1.0.2 | 14.3.0 | Atlus in-house (CRI middleware) | NVN | — |
| [Persona 5 Royal](01005CA01580E000/README.md) | `01005CA01580E000` | 1.0.2 | 13.3.2 | Atlus GFD / Needle (CRI middleware) | NVN | — |
| [Persona 5 Strikers](0100801011C3E000/README.md) | `0100801011C3E000` | 1.0.0 (base) | 8.3.2 | Koei Tecmo's KTGL | NVN | [60 fps mode](0100801011C3E000/README.md#frame-rate) |
| [Persona 5 Tactica](010087701B092000/README.md) | `010087701B092000` | 1.1.0 | 16.2.0 | Unity 2021.3.23f1 IL2CPP, CRIWARE, FMOD | NVN | 60 fps target |
| [Phoenix Wright: Ace Attorney Trilogy](0100CB000A142000/README.md) | `0100CB000A142000` | 1.1.0 | 5.5.0 | Unity 2017.4.8f1 IL2CPP, FMOD | NVN | — |
| [Pikmin 4](0100B7C00933A000/README.md) | `0100B7C00933A000` | 1.1.1 | 10.4.8 | Unreal Engine 4.26.2 | NVN | 60 fps target, [120 fps option](0100B7C00933A000/README.md#frame-rate) |
| [Pokémon Brilliant Diamond](0100000011D90000/README.md) | `0100000011D90000` | 1.3.0 | 11.4.3 | Unity 2019.4.27f1 IL2CPP | NVN | 60 fps target |
| [Pokémon FireRed Version](0100554023408000/README.md) | `0100554023408000` | 1.0.0 | 20.5.19 | Game Boy Advance emulator | NVN | — |
| [Pokémon Friends](010008C01E742000/README.md) | `010008C01E742000` | 1.1.5 | 19.3.11 | Unity 2022.3.62f1 IL2CPP, FMOD | NVN | — |
| [Pokémon LeafGreen Version](010034D02340E000/README.md) | `010034D02340E000` | 1.0.0 | 20.5.19 | Game Boy Advance emulator | NVN | — |
| [Pokémon Legends: Arceus](01001F5010DFA000/README.md) | `01001F5010DFA000` | 1.1.1 | 11.4.0 | Game Freak's engine (between Sword's and Trinity) | NVN | — |
| [Pokémon Legends: Z-A](0100F43008C44000/README.md) | `0100F43008C44000` | 2.0.2 | 19.3.11 | Game Freak's Trinity engine | NVN | — |
| [Pokémon: Let's Go, Eevee!](0100187003A36000/README.md) | `0100187003A36000` | 1.0.2 | 5.4.151 | Game Freak's engine | NVN | [60 fps target on matching builds](0100187003A36000/README.md#frame-rate) |
| [Pokémon: Let's Go, Pikachu!](010003F003A34000/README.md) | `010003F003A34000` | 1.0.2 (provisional Mac profile) | 5.4.151 | Game Freak's engine | NVN | [60 fps target on matching builds](010003F003A34000/README.md#frame-rate) |
| [Pokémon Pokopia](0400A3A01EE4C000/README.md) | `0400A3A01EE4C000` | v655360 (Switch 2) | 20.5.25 (Ounce) | Koei Tecmo's KTGL | NVN2 | — |
| [Pokémon Scarlet](0100A3D008C5C000/README.md) | `0100A3D008C5C000` | 1.0.0 | 13.3.5 | Game Freak's Trinity engine | NVN | — |
| [Pokémon Shield](01008DB008C2C000/README.md) | `01008DB008C2C000` | 1.3.2 | 7.3.2 | Game Freak's engine (before Trinity) | NVN | — |
| [Pokémon Shining Pearl](010018E011D92000/README.md) | `010018E011D92000` | 1.3.0 | 11.4.3 | Unity 2019.4.27f1 IL2CPP | NVN | [60 fps target](010018E011D92000/README.md#frame-rate) |
| [Pokémon Sword](0100ABF008968000/README.md) | `0100ABF008968000` | 1.3.2 | 7.3.2 | Game Freak's engine (before Trinity) | NVN | — |
| [Pokémon Violet](01008F6008C5E000/README.md) | `01008F6008C5E000` | 1.0.0 | 13.3.5 | Game Freak's Trinity engine | NVN | — |
| [Portal](01007BB017812000/README.md) | `01007BB017812000` | 1.0.3 | 13.3.0 | Valve's Source engine (28 NROs) | NVN | — |
| [Portal 2](0100ABD01785C000/README.md) | `0100ABD01785C000` | 1.0.3 | 13.3.0 | Valve's Source engine (21 NROs) | NVN | — |
| [PRAGMATA](0400C76024710000/README.md) | `0400C76024710000` | v196608 (Switch 2) | 20.5.15 (Ounce) | RE Engine, Havok, Wwise | NVN2 | — |
| [Princess Peach: Showtime!](01007A3009184000/README.md) | `01007A3009184000` | 1.0.0 | 15.3.2 | Unreal Engine 4.27 (Good-Feel), Wwise | NVN | 60 fps target |
| [Raging Loop](010020400E1C2000/README.md) | `010020400E1C2000` | 1.0.0 (base) | 7.3.2 | Unity 2018.3.10f1 IL2CPP | NVN | — |
| [Rayman Legends: Definitive Edition](01005FF002E2A000/README.md) | `01005FF002E2A000` | 1.2 | 1.3.1 | Ubisoft's UbiArt Framework | NVN | — |
| [Re:ZERO -Starting Life in Another World- The Prophecy of the Throne](01000B20117B8000/README.md) | `01000B20117B8000` | 1.0.0 (base) | 9.5.0 | The Forge renderer | Vulkan | — |
| [Re:ZERO -Starting Life in Another World- The Prophecy of the Throne](0100D800117F4000/README.md) | `0100D800117F4000` | 1.0.2 | 9.5.0 | The Forge renderer | Vulkan | — |
| [Red Dead Redemption](01007820196A6000/README.md) | `01007820196A6000` | 1.0.7 | 15.3.2 | Rockstar's RAGE (Double Eleven port) | NVN | 60 fps target |
| [Resident Evil](010050F00BC1A000/README.md) | `010050F00BC1A000` | 1.0.0 (base) | 5.4.0 | Capcom's MT Framework | NVN | — |
| [Resident Evil 4](0400569027BF4000/README.md) | `0400569027BF4000` | v131072 (Switch 2) | 21.4.3 (Ounce) | RE Engine, Havok, Wwise | NVN2 | — |
| [Réussir : Code de la route](0100EA300DE6E000/README.md) | `0100EA300DE6E000` | 1.0.1 | 7.3.2 | Unity 2018.3.9f1 IL2CPP, FMOD | NVN | — |
| [Return of the Obra Dinn](010032E00E6E2000/README.md) | `010032E00E6E2000` | 1.0.1 | 8.2.0 | Unity 2017.4.28f1 IL2CPP | NVN | — |
| [Rhythm Heaven Groove](0100D9F01D474000/README.md) | `0100D9F01D474000` | 1.0.0 (base) | 21.4.0 | Nintendo's own 2D engine | NVN | — |
| [RIVE: Ultimate Edition](010069C00401A000/README.md) | `010069C00401A000` | 1.22 | 8.2.0 | — | NVN | — |
| [ROMANCE OF THE THREE KINGDOMS 8 REMAKE](0100C2A01A730000/README.md) | `0100C2A01A730000` | 1.1.3 | 17.5.3 | Koei Tecmo's KTGL | NVN | — |
| [ROMANCE OF THE THREE KINGDOMS XIV: Diplomacy and Strategy Expansion Pack](0100ED7012DB2000/README.md) | `0100ED7012DB2000` | 1.0.10 | 10.4.1 | Koei Tecmo's KTGL | NVN | — |
| [ROMANCE OF THE THREE KINGDOMS XIV with Power-Up Kit (Asia)](0100CD4012DCA000/README.md) | `0100CD4012DCA000` | 1.1.1 | 10.4.1 | Koei Tecmo's KTGL | NVN | — |
| [Romancing SaGa 2: Revenge of the Seven](010045301B86C000/README.md) | `010045301B86C000` | 1.1.0 | 16.2.6 | Unreal Engine 4.27, Bink 2 | NVN | [60 fps target](010045301B86C000/README.md#frame-rate) |
| [Romancing SaGa 3](0100D0400D27A000/README.md) | `0100D0400D27A000` | 1.0.2 (provisional Mac profile) | 7.3.0 | Unity 2017.4.20f2 IL2CPP, FMOD | [60 fps option (experimental)](0100D0400D27A000/README.md#frame-rate) |
| [Rune Factory 3 Special](0100E000191B4000/README.md) | `0100E000191B4000` | 1.0.4 | 14.3.0 | Unity 2020.3.40f1 IL2CPP, CRIWARE, FMOD | NVN | — |
| [Rune Factory: Guardians of Azuma](01003AF0200B0000/README.md) | `01003AF0200B0000` | 1.1.4 | 18.3.1 | Unreal Engine 5.4.4, CRIWARE, Bink 2 | NVN | [60 fps target](01003AF0200B0000/README.md#frame-rate) |
| [Sam & Max: The Devil's Playhouse](0100D5501857E000/README.md) | `0100D5501857E000` | 1.8.0 (provisional Mac profile) | 17.5.6 | Telltale Tool, FMOD | NVN | — |
| [SD GUNDAM G GENERATION CROSS RAYS](010055700CEA8000/README.md) | `010055700CEA8000` | 1.6.3 | 9.4.1 | TOM CREATE's engine on CRIWARE | NVN | — |
| [Sea of Stars](01008C0016544000/README.md) | `01008C0016544000` | 2.0.59001 | 16.2.0 | Unity 2021.3.25f1 IL2CPP | NVN | — |
| [SEGA Genesis – Nintendo Switch Online](0100B3C014BDA000/README.md) | `0100B3C014BDA000` | 3.1.1 | 18.3.0 | Genesis emulator (Lua UI) | NVN | — |
| [Sega Mega Drive Classics](0100F7300B24E000/README.md) | `0100F7300B24E000` | 1.0.2 | 4.5.0 | Unity 2017.4.4f1 IL2CPP | NVN | — |
| [Shantae](0100430013120000/README.md) | `0100430013120000` | 1.0.1 | 10.4.1 | Limited Run Games' Carbon Engine | NVN / OpenGL | — |
| [Shantae Advance: Risky Revolution](010031101D400000/README.md) | `010031101D400000` | 1.0.925387 (provisional Mac profile) | 19.3.13 | Unity 2022.3.61f1 IL2CPP, FMOD | NVN | 60 fps |
| [Shantae: Half-Genie Hero](0100AE0003424000/README.md) | `0100AE0003424000` | 1.05 (provisional Mac profile) | 1.4.0 | WayForward's engine, FMOD | NVN | — |
| [Shantae: Risky's Revenge - Director's Cut](0100ADA012370000/README.md) | `0100ADA012370000` | 1.01 (provisional Mac profile) | 9.3.1 | WayForward's engine, FMOD | NVN | — |
| [SHIN MEGAMI TENSEI V: Vengeance](010069C01AB82000/README.md) | `010069C01AB82000` | 1.0.3 | 15.3.2 | Unreal Engine 4.27 | NVN | 60 fps target |
| [Shin chan: Shiro and the Coal Town](010049901D704000/README.md) | `010049901D704000` | 1.0.2 | 15.3.2 | Unity 2021.3.18f1 IL2CPP, FMOD | NVN | — |
| [SHINOBI: Art of Vengeance](010046701B488000/README.md) | `010046701B488000` | 1.21 | 18.3.5 | Unity 2021.3.45f2 IL2CPP, Wwise | NVN | — |
| [Shovel Knight Dig](0100B62017E68000/README.md) | `0100B62017E68000` | 2.0.3 | 14.3.0 | Unity 2021.3.4f1 IL2CPP, FMOD | NVN | — |
| [Shovel Knight: Treasure Trove](010057D0021E8000/README.md) | `010057D0021E8000` | 4.2 | 6.5.0 | Nintendo audio renderer | NVN | — |
| [Sid Meier's Civilization VI](010044500C182000/README.md) | `010044500C182000` | 1.2.19 | 8.2.1 | Firaxis, Havok, Wwise | NVN | — |
| [Sid Meier's Civilization VII](0100C3601518C000/README.md) | `0100C3601518C000` | 1.5.0.1 (Mac; iOS address space open) | 19.3.11 | Firaxis, Coherent Gameface / V8, Wwise | NVN | — |
| [Silver Pines](0100D5B026844000/README.md) | `0100D5B026844000` | 1.0.0 (base) | 21.4.7 | Unity 6000.3.15f1 IL2CPP | NVN | — |
| [Slay the Spire](010026300BA4A000/README.md) | `010026300BA4A000` | 1.0 (base) | 7.3.2 | libGDX on MonoGame.Switch (BRUTE) | OpenGL | — |
| [SONIC FORCES](0100111004460000/README.md) | `0100111004460000` | 1.1.0 | 1.5.0 | Hedgehog Engine 2, Havok, CRIWARE | NVN | [60 fps target](0100111004460000/README.md#frame-rate) |
| [SONIC FORCES (01001270012B6000)](01001270012B6000/README.md) | `01001270012B6000` | 1.1.0 (Mac boot only) | 1.5.0 | Hedgehog Engine 2, Havok, CRIWARE | NVN | [60 fps target](01001270012B6000/README.md#frame-rate) |
| [Sonic Frontiers](01004AD014BF0000/README.md) | `01004AD014BF0000` | 1.4.1 | 13.3.2 | Hedgehog Engine 2, CRIWARE | NVN | [60 fps target](01004AD014BF0000/README.md#frame-rate) |
| [Sonic Frontiers Definitive Edition](0400921025B32000/README.md) | `0400921025B32000` | v65536 (Switch 2) | 21.4.1 (Ounce) | Hedgehog Engine 2, CRIWARE | NVN2 | — |
| [Sonic Racing: CrossWorlds](01006E001823C000/README.md) | `01006E001823C000` | 1.41 | 18.3.1 | Unreal Engine 5, CRIWARE | NVN | [60 fps in one-player races](01006E001823C000/README.md#frame-rate) |
| [Sonic Superstars](01008F701C074000/README.md) | `01008F701C074000` | 1.1.8 | 16.2.0 | Unity 2021.3.25f1 IL2CPP, CRIWARE, FMOD | NVN | — |
| [SONIC X SHADOW GENERATIONS](01005EA01C0FC000/README.md) | `01005EA01C0FC000` | v131072 (Shadow 1.10, Sonic 1.01) | 17.5.3 | Hedgehog Engine 2 / Hedgehog Engine, CRIWARE | NVN | 60 fps target ([Shadow](01005EA01C0FC000/README.md#frame-rate), [Sonic](01005EA01C0FC001/README.md#frame-rate)) |
| [South Park: The Fractured But Whole](01008F2005154000/README.md) | `01008F2005154000` | 1.05 | 3.5.1 | Ubisoft Snowdrop | NVN | 60 fps target |
| [South Park: The Stick of Truth](010095300B6A4000/README.md) | `010095300B6A4000` | 1.01 | 4.5.0 | Obsidian's Onyx engine, Bink | NVN | [60 fps mode](010095300B6A4000/README.md#frame-rate) |
| [Spelunky 2](01007EC013ABC000/README.md) | `01007EC013ABC000` | 1.28.0 (Mac tested) | 13.3.0 | Mossmouth's engine, FMOD | NVN | — |
| [Splatoon 2](01003BC0000A0000/README.md) | `01003BC0000A0000` | 5.5.2 (provisional Mac profile) | 3.4.1 | Nintendo EPD (sead / agl / gsys) | NVN | — |
| [Splatoon 3](0100C2500FC20000/README.md) | `0100C2500FC20000` | 12.0.0 (provisional Mac profile) | 20.5.32 | Nintendo EPD (sead / agl / gsys), Pia / NPLN | NVN | — |
| [SpongeBob SquarePants: Titans of the Tide](0100A0902789A000/README.md) | `0100A0902789A000` | 1.4.0 | 20.5.6 | Unreal Engine 5 | NVN | — |
| [STEINS;GATE RE:BOOT](01008BC024FDE000/README.md) | `01008BC024FDE000` | 1.0.3 | 20.5.17 | M2's ADV engine | NVN | — |
| [Star Ocean: The Second Story R](010065301A2E0000/README.md) | `010065301A2E0000` | 1.1.0 | 15.3.2 | Unity 2021.3.22f1 IL2CPP, CRIWARE, FMOD | NVN | — |
| [STAR WARS: Battlefront Classic Collection](010040701B948000/README.md) | `010040701B948000` | 1.0.4 (Mac, first-run screens) | 16.2.0 | REI renderer | Vulkan | — |
| [Stardew Valley](0100E65002BB8000/README.md) | `0100E65002BB8000` | 1.6.15.13 | 20.5.27 | MonoGame (C# → C++ by BRUTE) | NVN | — |
| [Starlink: Battle for Atlas](01002CC003FE6000/README.md) | `01002CC003FE6000` | 1.0.6 (Mac, flight tutorial) | 6.4.0 | Ubisoft Snowdrop, Havok, Wwise | NVN | [60 fps target](01002CC003FE6000/README.md#frame-rate) |
| [SteamWorld Dig](01009320084A4000/README.md) | `01009320084A4000` | 1.12.0 | 3.4.0 | Image & Form's own engine (SteamWorld) | NVN | — |
| [SteamWorld Dig 2](0100CA9002322000/README.md) | `0100CA9002322000` | 4.1.1 | 3.4.0 | Image & Form's own engine (SteamWorld) | NVN | — |
| [SteamWorld Heist II](010089C01E9CA000/README.md) | `010089C01E9CA000` | 1.5.1 | 17.5.6 | Thunderful's own engine (SteamWorld) | NVN | — |
| [SteamWorld Heist: Ultimate Edition](010016100A186000/README.md) | `010016100A186000` | 2.2.1 | 4.5.0 | Image & Form's own engine (SteamWorld) | NVN | — |
| [stitch.](010025801CEA8000/README.md) | `010025801CEA8000` | 1.2 | 21.4.4 | Unity 6000.0.68f1 IL2CPP, FMOD | NVN | [60 fps target](010025801CEA8000/README.md#frame-rate) |
| [STORY OF SEASONS: Friends of Mineral Town](0100ED400EEC2000/README.md) | `0100ED400EEC2000` | 1.0.5 | 8.2.0 | — | NVN | — |
| [STORY OF SEASONS: Grand Bazaar](0100DAE01E4C8000/README.md) | `0100DAE01E4C8000` | 1.5.0 | 18.3.5 | Unity 6000.0.28f1 IL2CPP, CRIWARE | NVN | [60 fps target](0100DAE01E4C8000/README.md#frame-rate) |
| [Stray](010075101EF84000/README.md) | `010075101EF84000` | 1.6.0 | 17.5.6 | Unreal Engine 4.27.2, Bink | NVN | [60 fps target](010075101EF84000/README.md#frame-rate) |
| [Streets of Rage 4](0100EC9010258000/README.md) | `0100EC9010258000` | 1.0.9 | 9.3.1 | MonoGame (C# → C++ by BRUTE) | NVN | — |
| [Subnautica](0100429011144000/README.md) | `0100429011144000` | 1.23.83358 | 13.3.5 | Unity 2019.4.36f1 IL2CPP, FMOD | NVN | [60 fps target](0100429011144000/README.md#frame-rate) |
| [Subnautica: Below Zero](010014C011146000/README.md) | `010014C011146000` | 1.23.55063 | 13.3.5 | Unity 2019.4.36f1 IL2CPP, FMOD | NVN | [60 fps target](010014C011146000/README.md#frame-rate) |
| [SUPER BOMBERMAN R 2](0100B87017D94000/README.md) | `0100B87017D94000` | 1.3.1 | 14.3.0 | Unity 2020.3.36f1 IL2CPP, FMOD | NVN | — |
| [Super Mario 3D All-Stars](010049900F546000/README.md) | `010049900F546000` | 1.1.4 | 10.8.1, 9.5.1 | a launcher (sead / agl), [Super Mario 64](010049900F546001/README.md) (Nintendo's N64 layer), [Super Mario Sunshine](010049900F546002/README.md) (NERD's Hagi); Galaxy is 32-bit ARM | NVN, Vulkan | — |
| [Super Mario 3D World + Bowser's Fury](010028600EBDA000/README.md) | `010028600EBDA000` | 1.2.2 | 10.4.0 | Nintendo EPD (sead / agl, NintendoWare) | NVN | — |
| [Super Mario Bros. 35](0100277011F1A000/README.md) | `0100277011F1A000` | 1.0.2 | 9.6.0 | NintendoWare Bezel Engine 1.48.0 | NVN | Offline Course Practice |
| [Super Mario Bros. Wonder](010015100B514000/README.md) | `010015100B514000` | 1.2.1 (and 1.0.0) | 16.2.12 (1.0.0: 16.2.0) | Nintendo EPD (sead / agl) | NVN | — |
| [Super Mario Bros. Wonder – Nintendo Switch 2 Edition + Meetup in Bellabel Park](040015100B514001/README.md) | `040015100B514001` | 1.2.1 (Switch 2) | 21.4.1 (Ounce) | Nintendo EPD (sead / agl) | NVN2 | — |
| [Super Mario Galaxy](010099C022B96000/README.md) | `010099C022B96000` | 1.3.1 | 18.3.5 | NERD's Hagi Wii layer (recompiled PowerPC) | Vulkan | — |
| [Super Mario Galaxy 2](0100FD8022DAA000/README.md) | `0100FD8022DAA000` | 1.4.0 | 18.3.5 | NERD's Hagi Wii layer (recompiled PowerPC) | Vulkan | — |
| [Super Mario Odyssey](0100000000010000/README.md) | `0100000000010000` | 1.4.1 | 7.3.2 | Nintendo EPD (sead / agl, NintendoWare) | NVN | — |
| [Super Mario Party](010036B0034E4000/README.md) | `010036B0034E4000` | 1.1.0 | 9.4.0 | NintendoWare Bezel Engine 1.21.1 | NVN | — |
| [Super Mario Party Jamboree](0100965017338000/README.md) | `0100965017338000` | 2.3.0 | 17.5.9 | NintendoWare Bezel Engine 2.9 | NVN | — |
| [Super Mario RPG](0100BC0018138000/README.md) | `0100BC0018138000` | 1.0.1 | 14.3.1 | Unity 2021.3.15f1 IL2CPP, CRIWARE | NVN | — |
| [Super Monkey Ball Banana Rumble](010031F019294000/README.md) | `010031F019294000` | 2.20 | 17.5.8 | Unity 2022.3.30f1 IL2CPP, CRIWARE, FMOD | NVN | — |
| [Super Nintendo Entertainment System – Nintendo Classics](01008D300C50C000/README.md) | `01008D300C50C000` | 6.0.0 | 20.5.21 | Nintendo's own SNES emulator (Lua UI) | NVN | — |
| [SUPER ROBOT WARS Y](010063301BD50000/README.md) | `010063301BD50000` | 1.4.1 | 18.3.5 | Unity 2022.3.44f1 IL2CPP, CRIWARE | NVN | — |
| [Super Smash Bros. Ultimate](01006A800016E000/README.md) | `01006A800016E000` | 13.0.5 | 8.2.1 | Bandai Namco / Sora's engine | NVN | — |
| [Tactics Ogre: Reborn](0100E12013C1A000/README.md) | `0100E12013C1A000` | 1.0.6 (provisional Mac profile) | 13.3.0 | BL | NVN | — |
| [Taiko Risshiden V DX](0100346017304000/README.md) | `0100346017304000` | 1.1.1 | 12.3.3 | Koei Tecmo's KTGL | NVN | [60 fps in menus and town](0100346017304000/README.md#frame-rate) |
| [Tales of Eternia Remastered](010006E0230AC000/README.md) | `010006E0230AC000` | 2.0.0, 2.1.0 | 21.4.4 | Unity 6000.0.66f2 IL2CPP, CRIWARE | NVN | — |
| [Team Sonic Racing](010092B0091D0000/README.md) | `010092B0091D0000` | 1.0.3 | 5.6.0 | Sumo Digital's engine, Wwise | NVN | — |
| [Teenage Mutant Ninja Turtles: Shredder's Revenge](0100FE701475A000/README.md) | `0100FE701475A000` | 1.0.9 | 13.3.2 | Tribute Games' ParisEngine / MonoGame | NVN | Offline |
| [Teenage Mutant Ninja Turtles: Splintered Fate](01005CF01E784000/README.md) | `01005CF01E784000` | 2.1.1 | 17.5.0 | Super Evil Megacorp's engine, FMOD | NVN | Offline |
| [Tetris Effect: Connected](0100DE501433A000/README.md) | `0100DE501433A000` | 1.0.0 (base) | 10.4.0 | Unreal Engine 4.26.2, Wwise | NVN | Offline |
| [Tetris Forever](0100FAA020246000/README.md) | `0100FAA020246000` | 1.0.7 (Mac tested) | 21.4.2 | Digital Eclipse's Bakesale Engine, NintendoSDK_movie | NVN | — |
| [The Elder Scrolls V: Skyrim](01000A10041EA000/README.md) | `01000A10041EA000` | 1.1.404.0 (provisional Mac profile) | 14.3.0 | Bethesda's Creation Engine, Havok, Bink | NVN | [60 fps target](01000A10041EA000/README.md#frame-rate) |
| [The Great Ace Attorney Chronicles](010036E00FB20000/README.md) | `010036E00FB20000` | 1.0.0 (base) | 10.4.1 | Capcom's MT Framework | NVN | — |
| [The Legend of Heroes: Trails into Reverie](01008CB0156BC000/README.md) | `01008CB0156BC000` | 1.0.4 | 14.3.0 | PhyreEngine (PH3 Switch port) | NVN | [60 fps target](01008CB0156BC000/README.md#frame-rate) |
| [The Legend of Zelda: Breath of the Wild](01007EF00011E000/README.md) | `01007EF00011E000` | 1.9.0 | 20.5.22 | Nintendo EPD (sead / agl / gsys / ksys, Havok) | NVN | 60 fps target |
| [The Legend of Zelda: Echoes of Wisdom](01008CF01BAAC000/README.md) | `01008CF01BAAC000` | 1.1.0 | 20.5.1 | NintendoWare (G3d / Ui2d / Vfx) | NVN | — |
| [The Legend of Zelda: Link's Awakening](01006BB00C6F0000/README.md) | `01006BB00C6F0000` | 1.1.0 | 8.2.0 | Grezzo's engine on NintendoWare | NVN | — |
| [The Legend of Zelda: Ocarina of Time](0400486024DEC000/README.md) | `0400486024DEC000` | 1.1.1 (Switch 2) | 22.2.8 (Ounce) | Nintendo EPD's sead, agl, gsys, Havok, CRIWARE | NVN2 | 60 fps target |
| [The Legend of Zelda: Skyward Sword HD](01002DA013484000/README.md) | `01002DA013484000` | 1.0.1 | 11.4.0 | Nintendo's Wii-era engine, ported by Tantalus | NVN | — |
| [The Legend of Zelda: Tears of the Kingdom](0100F2C0115B6000/README.md) | `0100F2C0115B6000` | 1.4.3 | 20.5.22 | Nintendo EPD (sead / agl / gsys) | NVN | 60 fps target |
| [The Rogue Prince of Persia](01008D9022462000/README.md) | `01008D9022462000` | 1.1.0 | 20.5.29 | Unity 6000.0.64f1 IL2CPP, FMOD | NVN | 60 fps target, [120 fps option](01008D9022462000/README.md#frame-rate) |
| [The Sokoban](01003B4015BE4000/README.md) | `01003B4015BE4000` | 1.0.0 (base, Mac tested) | 11.4.3 | Unity 2019.4.28f1 IL2CPP, FMOD | NVN | — |
| [The Witcher 3: Wild Hunt](0100E67012924000/README.md) | `0100E67012924000` | 4.04b | 15.3.0 | CD PROJEKT RED's REDengine 3 (Saber Interactive port) | NVN | 60 fps target |
| [The Witcher 3: Wild Hunt — Complete Edition](0100A0800E9C4000/README.md) | `0100A0800E9C4000` | 4.04b | 15.3.0 | CD PROJEKT RED's REDengine 3 (Saber Interactive port) | NVN | 60 fps target |
| [The World Ends with You -Final Remix-](0100C1500B82E000/README.md) | `0100C1500B82E000` | 1.0.0 (provisional Mac profile) | 4.4.1 | Unity 2017.2.1p3 IL2CPP | NVN | — |
| [Thronebreaker: The Witcher Tales](0100E910103B4000/README.md) | `0100E910103B4000` | 1.0.2 (provisional Mac profile) | 8.2.1 | Unity 2018.4.2f1 IL2CPP, Wwise | NVN | [60 fps target](0100E910103B4000/README.md#frame-rate) |
| [Ticket to Ride](010081D01E246000/README.md) | `010081D01E246000` | 1.10.0 (Mac tested) | 20.5.19 | Unity 6000.0.60f1 IL2CPP, FMOD | NVN | — |
| [Tomodachi Life: Living the Dream](010051F0207B2000/README.md) | `010051F0207B2000` | 1.0.2 | 20.5.3 | Nintendo EPD (sead / agl / gsys, NintendoWare) | NVN | [60 fps target](010051F0207B2000/README.md#frame-rate) |
| [Trails in the Sky 1st Chapter](01002C9022770000/README.md) | `01002C9022770000` | 1.0.6 | 19.3.13 | Nihon Falcom's SORA engine | NVN | — |
| [Trails in the Sky 2nd Chapter](01007A2027548000/README.md) | `01007A2027548000` | 1.0.4 | 21.4.4 | Nihon Falcom's engine | NVN | — |
| [TRIANGLE STRATEGY](0100CC80140F8000/README.md) | `0100CC80140F8000` | 1.1.1 | 12.3.2 | Unreal Engine 4.27 | NVN | 60 fps target |
| [TSUKIHIME A piece of blue glass moon](010057A01E4D4000/README.md) | `010057A01E4D4000` | 1.0.2 | 17.5.4 | its own (not named) | NVN | — |
| [TUNIC](0100DA801624E000/README.md) | `0100DA801624E000` | 1.0.3 | 14.3.0 | Unity 2020.3.36f1 IL2CPP, FMOD | NVN | 60 fps target |
| [Twelve Minutes](0100CD701434C000/README.md) | `0100CD701434C000` | 1.0.1 (base) | 12.3.7 | Unity 2019.4.31f1 IL2CPP, FMOD | NVN | — |
| [ULTRA STREET FIGHTER II: The Final Challengers](01007330027EE000/README.md) | `01007330027EE000` | 1.1.1 | 1.3.1 | Capcom's MT Framework | NVN | — |
| [Uncharted Waters IV with Power-Up Kit HD Version](0100F0E0136BE000/README.md) | `0100F0E0136BE000` | 1.0.2 (Mac tested) | 10.4.1 | Koei Tecmo's KTGL, KTSL2 | NVN | [60 fps](0100F0E0136BE000/README.md#frame-rate) |
| [Unicorn Overlord](010069401ADB8000/README.md) | `010069401ADB8000` | 1.05 | 16.2.4 | Vanillaware's engine | NVN | — |
| [Unicorn Overlord, Asian release](010054B01AD92000/README.md) | `010054B01AD92000` | 1.05 | 16.2.4 | Vanillaware's engine | NVN | — |
| [UnMetal](01008F4014A74000/README.md) | `01008F4014A74000` | 1.2.0 | 14.3.0 | Unepic Fran's own engine (`arcadix`) | OpenGL | — |
| [Voice of Cards: The Beasts of Burden](010022D016030000/README.md) | `010022D016030000` | 1.0.1 (Mac opening verified) | 13.3.5 | Unity 2019.4.36f1 IL2CPP, CRIWARE | NVN | — |
| [Volcano Princess](01007CB025C58000/README.md) | `01007CB025C58000` | 1.0.2 | 21.4.7 | Unity 6000.4.7f1 IL2CPP, FMOD | NVN | — |
| [Wargroove](01000F0002BB6000/README.md) | `01000F0002BB6000` | 2.1.7 | 9.3.0 | Halley | NVN | — |
| [Wargroove 2](0100AD401A2F0000/README.md) | `0100AD401A2F0000` | 1.2.12 | 20.5.17 | Halley 3.3.48 | NVN | — |
| [Warhammer Survivors](0100CAA026246000/README.md) | `0100CAA026246000` | 1.0.0 (base) | 21.4.7 | Unity 6000.0.74f1 IL2CPP, FMOD | NVN | — |
| [WarioWare: Get It Together!](0100563010E0C000/README.md) | `0100563010E0C000` | 1.0.0 (provisional Mac profile) | 10.4.1 | NintendoWare Bezel Engine | NVN | 60 fps target |
| [WarioWare: Move It!](010045B018EC2000/README.md) | `010045B018EC2000` | 1.0.0 (Mac Story setup verified) | 14.3.0 | NintendoWare Bezel Engine 1.58.0 | NVN | 60 fps at title |
| [Well Dweller](0100217023F6C000/README.md) | `0100217023F6C000` | 1.0.0 | 22.2.0 | GameMaker Studio 2 (its runner) | OpenGL | — |
| [What Remains of Edith Finch](010038900DFE0000/README.md) | `010038900DFE0000` | 1.0.0 (Mac opening verified) | 7.3.0 | Unreal Engine 4, Wwise | NVN | [60 fps target](010038900DFE0000/README.md#frame-rate) |
| [Wingspan](0100E05011350000/README.md) | `0100E05011350000` | 1.7.723 (Mac tested) | 20.5.15 | Unity 6000.0.58f2 IL2CPP, FMOD | NVN | — |
| [WITCH ON THE HOLY NIGHT](0100751018DBA000/README.md) | `0100751018DBA000` | 1.0.3 (Mac prologue verified) | 14.3.0 | its own (not named) | NVN | — |
| [Wolfenstein II: The New Colossus](01009040091E0000/README.md) | `01009040091E0000` | 1.2 (Mac opening verified) | 4.4.0 | id Tech 6, Havok, Wwise, Bink 2 | NVN | 60 fps target |
| [WRC Generations - The FIA WRC Official Game](0100041018810000/README.md) | `0100041018810000` | 1.2.2 (Mac rally verified) | 13.3.0 | KT Engine, FMOD | NVN | 60 fps target |
| [XCOM 2 Collection](0100D0B00FB74000/README.md) | `0100D0B00FB74000` | 1.0.3 (`v131072`) | 9.3.1 | Unreal Engine 3, Wwise | NVN | Mac |
| [Xenoblade Chronicles: Definitive Edition](0100FF500E34A000/README.md) | `0100FF500E34A000` | 1.1.2 | 9.3.1 | Monolith's engine | NVN | — |
| [Xenoblade Chronicles: Definitive Edition – Nintendo Switch 2 Edition](0400FF500E34A001/README.md) | `0400FF500E34A001` | 2.0.0 (Switch 2) | 21.4.4 (Ounce) | Monolith's engine | NVN2 | — |
| [Xenoblade Chronicles 2](0100E95004038000/README.md) | `0100E95004038000` | 2.1.0 | 3.5.0 | Monolith's engine | NVN | — |
| [Xenoblade Chronicles 2 – Nintendo Switch 2 Edition](0400E95004038001/README.md) | `0400E95004038001` | 3.0.1 (Switch 2) | 21.4.4 (Ounce) | Monolith's engine | NVN2 | — |
| [Xenoblade Chronicles 2: Torna - The Golden Country](0100C9F009F7A000/README.md) | `0100C9F009F7A000` | 2.0.1 | 3.5.0 | Monolith's engine | NVN | [60 fps target](0100C9F009F7A000/README.md#frame-rate) |
| [Xenoblade Chronicles 3](010074F013262000/README.md) | `010074F013262000` | 2.2.1 | 12.3.9 | Monolith's engine | NVN | — |
| [Xenoblade Chronicles X: Definitive Edition](0100453019AA8000/README.md) | `0100453019AA8000` | 1.0.1 | 19.3.2 | Monolith's engine | NVN | 60 fps target |
| [Xenoblade Chronicles X: Definitive Edition – Nintendo Switch 2 Edition](0400453019AA8001/README.md) | `0400453019AA8001` | 2.0.0 (Switch 2) | 20.5.14 (Ounce) | Monolith's engine | NVN2 | Mac |
| [Yoshi and the Mysterious Book](0400245021D2C000/README.md) | `0400245021D2C000` | 1.0.2 (Switch 2) | 20.5.15 (Ounce) | Unreal Engine 5.4.4 | NVN2 | — |
| [Yoshi's Crafted World](01006000040C2000/README.md) | `01006000040C2000` | 1.0.1 | 4.4.1 | Unreal Engine 4.18 era (Good-Feel) | NVN | — |

## Keys

| Key | Meaning |
|---|---|
| `title_id`, `program_id` | Identity. `program_id` is what `svcGetInfo(ProgramId)` reports. The game's name is not stored: the NSP script reads it from the NSP's control data (NACP) |
| `name` | The game's name, only a label for `game.py list`, error messages and the Mac window title. The iOS app's name is the game name in the base NSP's control data and its bundle ID is `org.nxnative.<title ID in lowercase>`; the NSP script's `APP_NAME` / `BUNDLE_ID` and `build_ipa.sh`'s `DM_DISPLAY_NAME` / `DM_BUNDLE_ID` override them |
| `ipa`, `app_category` | iOS app: the default IPA file name and the App Store category |
| `build <ver> <display version> <module>=<build ID>…` | One row per version the game was brought up on. The NSP script builds any version (the base game alone, any update): a registered one from the profile as it is, any other from a profile derived from it (`<id>_build/profile`: the same keys, that version's own shader tables; `derive_profile`), with a red line naming the modules whose build no row registers, which the per-build cuts and host fixes do not reach. The host reports the display version by `main`'s build ID |
| `package` | The version the profile's tables, prewarm list and notes were made on. The NSP script packs the newest version in the folder (`-p` / `PACKAGE` picks another) |
| `shader_versions` | Versions whose union the shader tables are (base game first). A registered version is built from the profile as it is only when it is in `shader_versions` or `shader_covers` and all of `shader_versions` are in the folder; otherwise from a derived profile, with tables from the packed version alone |
| `shader_covers` | Optional, whitespace-separated registered `build` versions not in `shader_versions` whose shaders have been verified to be covered by the committed tables (Hades II `v655360`, FIFA 23 `v196608`). Omitting a registered build from both keys makes the NSP script derive that build's own shader tables even when `shader_versions` is present (Mario Kart World `v917504`) |
| `modules` | Code modules rewritten and loaded, in load order. `rtld` is replaced by the host. A game whose versions differ in modules lists them all (Mario Kart World: `main subsdk0 subsdk1 sdk`, the base game has no `subsdk1`): each `build` row names its own, the host loads the modules of the row of `main`'s build (`main.c` `profile_modules`; all of `modules` for a build with no row), `build_ipa.sh` packs the same (`game.py modules`), and the NSP script rewrites the ones the packed version's ExeFS holds. A module a row names that `modules` does not list stays unloaded (Hades' `subsdk0` and `subsdk1`) |
| `romfs_marker` | A path that must exist in the RomFS; empty checks the directory itself for a program without a data section (ANIMAL WELL) |
| `zip_store` | Extensions the IPA stores without compressing |
| `nro_optional` | SHA-256 hashes of registered NROs known to be absent from the supplied files and unnecessary for the tested route. The packer does not wait for them in its boot capture. An NRO with that hash is still collected if present. |
| `mem_reserve`, `mem_alias`, `mem_stack`, `app_pool` | Guest address-space partition and application pool (`hle_svc.c`); `mem_alias` is the iPhone's alias region, and [the Mac's is at least the console's](../../docs/reference/memory.md#the-macs-alias-region-is-the-switchs-64-gb) (64 GB for Switch 1, 128 GB for Switch 2) |
| `mem_alias_align` | Required guest alias base alignment in bytes (power of two, at least a host page; default `0` uses the host's natural alignment). [Spelunky 2's window selection](../../docs/reference/memory.md#an-allocator-needs-a-fixed-alias-base-alignment) needs a 4 GiB boundary. |
| `snowdrop_pools` | Snowdrop games: the address ranges of the large, 512 KB and 64 KB page pools in MB, under 4 GB in all (`dm/tools/snowdrop_pools.py`, which finds the allocator in any build; [Separate virtual ranges in Snowdrop's page allocator](../../docs/reference/memory.md#separate-virtual-ranges-in-snowdrops-page-allocator)). Without it, 2048 512 1280. Each pool's peak must fit: one that outgrows its range aborts the game |
| `mem_used` | Memory `GetInfo(UsedMemorySize)` reports beside the heap (default `0x4000000`, 64 MB), which `SetHeapSize` and `MapPhysicalMemory` charge too: a game that sizes its heap as total − used gets the pool less this, so it decides the heap size, not whether the request fits ([Heap sized from the application pool less used memory](../../docs/reference/memory.md#heap-sized-from-the-application-pool-less-used-memory)). Monster Hunter Rise: 328 MB for its 2.88 GB heap. Most profiles' values are their rewritten modules' size plus 4 MB (Hyrule Warriors: Age of Calamity 72 MB, Cuphead 84 MB), which `SetHeapSize` once charged; they give a heap close to hardware's |
| `sys_resource` | The system resource size the NPDM declares (main.npdm META +0x14), which `GetInfo(TotalSystemResourceSize)` reports (`hle_svc.c`). The SDK's `IsVirtualAddressMemoryEnabled` is "that size is not 0", and some games choose their memory setup by it: Big Brain Academy: Brain vs. Brain's `nninitStartup` asks StandardAllocator for a 60 GB address region with virtual address memory and sets a heap without it, and its NPDM declares none (`0`). The survey writes it from the NPDM for every new game; a profile without it gets the host's earlier answer, 32 MB, for every game |
| `game_args` | Arguments the game gets when the command line gives none (the iOS app and the NSP script's Mac runs), split at spaces. `dmhost <dir> -- …` overrides them. The SDK hands them to the game before `nninitStartup`, as on hardware (`main.c`). [Wolfenstein II](01009040091E0000/README.md#frame-rate) sets its native swap interval and adaptive tick ceiling here. |
| `game_env` | `KEY=VALUE` pairs, separated by spaces, that the game's `getenv` returns (`hle_os.c`; any other name goes to the SDK's own `getenv`, whose environment is empty as on Horizon). For runtimes that take their settings from the environment. Absolum (.NET NativeAOT) sets `DOTNET_GCRegionRange=60000000`: the GC reserves 5 × its heap hard limit as its region range otherwise, 3.75 GB, which only the Switch's 64 GB alias region holds. `DM_GAME_ENV` overrides it, also from `Documents/env.txt` |
| `launch_param` | What `oe::TryPopLaunchParameter` hands a program of a game of several programs once, when it runs alone (`hle_oe.c`; started by another program it gets what that handed over): fields separated by spaces, `lang8` (the language code `GetDesiredLanguage` gives, 8 bytes), `f32:<value>`, `u32:<value>`, `hex:<bytes>`. |
| `programs` | A game of several programs, packed as one (Super Mario 3D All-Stars): in its first program's profile, `<index>=<profile>` for each of the others. The host is built over all of them (`game.py` `header_multi`, `DM_PROGRAM`), and the NSP script packs them as one IPA, Mac app or run command. |
| `program_of` | In the profile of such a program, the first program's profile. It has a note and no row in the games table. |
| `jit_key_data`, `jit_out_code`, `jit_route` | A game whose code comes through `nn::jit`, for the image an iPhone serves it from (`dm/tools/jit_capture.py`): per command, the data bytes that make a request (`4:0-7,24-27`), where its output lists the code's entry points (`4:entries=4,count=0x20004,size=0x20000`), and `jit_route`, a `DM_KEYS` route from a fresh save that the capture plays, for what the game compiles past its boot. |
| `jit_boot_route` | `DM_KEYS` for each of the two JIT boot captures when the app opens the JIT environment only after input. Nintendo 64 – Nintendo Classics opens it when a title launches. |
| `mem_map_limit` | `on` / `off` (unset: `on` for Switch 2 `spec: Ounce`, `off` for Switch 1): `MapPhysicalMemory` fails with ResultLimitReached when it would take the process past the application pool (the pool less the used memory `GetInfo` reports), as on Horizon (`hle_svc.c`). Pokémon Legends: Z-A allocates and frees everything it can at startup and the SDK keeps the freed pages mapped until a map fails, then unmaps them and retries; without the limit they stay mapped and the game maps past the pool. Off by default on Switch 1: Ace Attorney Investigations Collection maps a little more than the 1 GB pool its profile reports |
| `stdalloc_cap` | With virtual address memory, the address space `StandardAllocator::Initialize(nullptr, size)` gets when `size` is more than the alias region has room for (`hle_svc.c` "StandardAllocator's address space", a gate the rewriter places by symbol in every `sdk`). Default `0`: the room, the alias region less the regions already made (at least the 62 MB node area) and 256 MB for the regions made after it. Needed when those need more (Absolum's .NET garbage collector takes 1.5 GB after its `malloc`): the NSP script's address region check sets it in a provisional or derived profile from what it measured, and checks a value set by hand. A request that fits is never changed |
| `present_interval` | `game` (the default): frames are paced by the present interval the game sets, as on the Switch (a frame presented with interval 2 stays on screen for two display ticks; a game that keeps asking for 2 for a second gets the 30 fps target, and on iOS the display link then runs at 30 Hz; Mario 1.2.1 switches to 2 for single frames after a slow one; Engage asks for 2 on the Switch, and a rewriter cut on its 2.0.0 `main` makes it ask for 1, see `0100A6301214E000/game.tsv`). `display`: one frame per display tick whatever the game asks, which is only right for games whose logic does not count frames (D2R's runs on its own 25 Hz clock; Monster Train 2 asks for 2 and steps by Unity's frame time, so it runs at 60 fps: screenshots at the same moments match at 30 and 60 fps). `DM_PRESENT_INTERVAL=game` / `display` overrides it, also from `Documents/env.txt` |
| `present_snap` | `on` / `off` (the default): present snapshots by default (`nvn_mtl.m` `mtl_snap_on`, a ring of 2 host textures): each present is copied and the game's swapchain texture is free at once, so the GPU does not idle between frames ([Present snapshots](../../docs/reference/frame-rate.md#present-snapshots-the-games-swapchain-texture-free-at-once)). A setting the game was tested with: the iOS launcher's **Frame buffering** defaults to it, and `DM_PRESENT_SNAP` / `Documents/env.txt` override it. Breath of the Wild sets it on |
| `pso_mtl4` | `on` / `off` (the default): on iOS, render pipelines through MTL4Compiler by default, with the pipeline archive, the prepare step, the hybrid pipelines and the prebuild (on by default on the Mac; `DM_PSO_MTL4=1` / `0` overrides). A setting the game was tested with on an iPhone. It also gives the app the [pipeline archive made offline](../../docs/development.md#the-pipeline-archive-made-offline) (`build_ipa.sh` builds it for the `pso_gpu` key's list when present, else for `g18p`, unless `DM_PSO_GPUS` says otherwise). An iOS build carries the pulling libraries (`_bp`) whatever this key says, since the launcher's Metal 4 pipelines toggle can turn the path on. Profiles with `pso_mtl4 off` get no archive unless a build override selects one. Breath of the Wild sets it on |
| `pso_gpu` | Optional, whitespace-separated GPU architectures: the ones the [pipeline archive made offline](../../docs/development.md#the-pipeline-archive-made-offline) is made for when the profile also sets `pso_mtl4 on`. The bases are made per GPU family and each family's archive costs its own `metal-tt` run, so a profile names exactly the devices it serves. 1-4 tokens, each alphanumeric, with or without the `applegpu_` prefix (for example `g18p applegpu_g19p`); `none` is not a value. Without this key, `pso_mtl4 on` keeps the A19 / A19 Pro default `g18p`; `pso_mtl4 off` gets no archive. The `DM_PSO_GPUS` switch / the NSP script's `--gpu` overrides the archive selection; this key does not enable Metal 4 pipelines |
| `fps_target` | Frame rate cap of the rewriter's frame step, for builds that have one (`FRAME_STEP` in the profile's `patches.py`: Tears of the Kingdom 1.4.3, Breath of the Wild 1.9.0, Hyrule Warriors: Age of Calamity 1.3.0, Paper Mario: The Thousand-Year Door 1.0.1, ASTRAL CHAIN 1.0.1), or the engine's own frame limit the host writes into game memory (`hle_fpslock.c`: Monster Hunter Rise 16.0.2, which also needs `present_interval display`; any Unreal Engine 4.2x / 5 build, its `t.MaxFPS` (or `ue_fps_cvar`) and `rhi.SyncInterval` or `nvn.SyncInterval`, found by name by the rewriter, so the game asks for present interval 1 itself, and its fixed frame rate `GEngine->FixedFrameRate`, found by its reflection entry and written while the engine's `bUseFixedFrameRate` is set (DRAGON BALL: Sparking! ZERO's battles, Pikmin 4); Luigi's Mansion 3 1.4.0, its frame limiter's milliseconds per frame, with `present_interval display`; Pokémon Brilliant Diamond 1.3.0, Unity's integer `Application.targetFrameRate`, also with `present_interval display`; EA SPORTS FC 27, Frostbite's simulation rate and frame regulator, found dynamically on any build, also with `present_interval display`; Fire Emblem Fortune's Weave, a target frame rate the game steps by, found by its readers on any build, so the game asks for present interval 1 itself; Monolith's [native interval](../../docs/reference/frame-rate.md#monoliths-native-frame-interval), found from reviewed engine implementations, with required game timing corrections matched separately). `0` (the default): the game's own step. `30` / `60`: the host decides each frame's step in whole vsyncs and keeps the frame on screen that long (`hle_nvn.c` `fstep_tick`, `nvn_fstep.h`): 1 at a 60 cap, 2 when 60 does not hold or at a 30 cap (and while a prerendered movie plays), plus one vsync while the game is behind real time after a late frame. Presents follow that hold instead of the interval the game sets. `DM_FPS_TARGET` overrides it, also from `Documents/env.txt`; the log line `frame step: game time … of real time` checks the game's speed. A derived profile (`derive_profile`) whose `main` has no `FRAME_STEP` stubs, while the profile has them for other builds, gets `fps_target 0`: without the stubs the host would present every vsync and the game would run at double speed. On a main with neither a frame step nor an engine limit the host writes, the host keeps the game's own present interval whatever `fps_target` or `DM_FPS_TARGET` says (`hle_fpslock.c` `dm_fps_lock_engine`), except with `present_interval display`, where the cap is the present interval alone: a game whose only limit is its present interval and that steps by the time that passed (Red Dead Redemption) |
| `fps_max` | `60` (the default) or `120`: the highest rate `fps_target` and the player's **Frame rate** take. `120` only for a game with an engine limit the host writes and whose speed was measured at 120 against 60 over the same inputs: the target then follows the frames that fit, 120 or 60 ([120 fps follows the frame step](../../docs/reference/frame-rate.md#120-fps-follows-the-frame-step)). |
| `fps_hold` | `on` (the default): with `fps_target`, three late frames in a row raise the hold above the cap's vsyncs (30 or 20 fps) when the last 30 frames also fall short of the cap on average, and steady frames that fit try the lower hold again. `off`: frames are never held longer than the cap's vsyncs; each is shown as soon as it is ready. For a game whose updates do not wait for the presents and step by the cap whatever the hold (Age of Calamity): there the hold only paces the screen. `DM_FPS_HOLD=on` / `off` overrides it, also from `Documents/env.txt` Paper Mario: The Thousand-Year Door sets it off too: its frame waits for three render worker threads, and holding frames left them idle, so a frame cost more the longer the hold (the hold stuck at 3 vsyncs, 20 fps, on a loaded Mac; 32–58 fps without holds) |
| `ue_fps_cvar` | Unreal Engine games: the console variable the host writes `fps_target` into (`hle_fpslock.c`). `t.MaxFPS` (the default) is the engine's frame limit; a game whose settings apply a variable of its own to `t.MaxFPS` names that one, or the next settings change sets the game's 30 again (SHIN MEGAMI TENSEI V: Vengeance: `Project.FrameRateLimit`). The rewriter finds it by its registered name, so a name set here must be in `dm/tools/ue_cvar.py`'s `NAMES` (a red line otherwise): [Unreal's frame limit and present interval, found by name](../../docs/reference/frame-rate.md#unreals-frame-limit-and-present-interval-found-by-name) |
| `ue_texture_pool` | Unreal Engine games: megabytes of the texture streaming pool (`r.Streaming.PoolSize`) the host raises the game's own to, on the Mac (`hle_uecvar.c`; the rewriter finds the variable by its name, `dm/tools/ue_cvar.py`): past its pool the streamer drops the top mips of what is in view, and the Switch's pool is small (DRAGON QUEST VII Reimagined: 200 MB, 1000 on Windows). `0` (the default): the game's own pool. A larger value the game sets, or −1, stays. `DM_UE_TEXTURE_POOL` overrides it; on iOS only that switch turns it on (`Documents/env.txt`). An improvement over the Switch, not a fix: [Unreal's texture streaming pool](../../docs/reference/rendering.md#unreals-texture-streaming-pool) |
| `core_preempt` | `on` / `off` (the default): additionally check higher-priority runnable threads pinned to the caller's core after every thread SVC (`hle_thread.c`). `DM_PREEMPT=0` / `1` overrides it. Wake-triggered same-core handoffs apply to every game with either setting and wait until the threads the wake made runnable block, with no wall-clock cap. Metroid Dread no longer needs this key or its movie request-ring gates; see [Same-core wake handoffs](../../docs/reference/threads.md#same-core-wake-handoffs) |
| `alloc_big_align` | `on` / `off` (the default): `nn::mem::StandardAllocator::Allocate` aligns blocks of 64 KB or more to 64 KB (`hle_os.c`). Vanillaware's engine (13 Sentinels: Aegis Rim, Unicorn Overlord) takes a memory pool's storage from malloc and cuts ring heaps out of it at 64 KB alignment relative to the pool's GPU address. On the Switch that address is big-page aligned; the host's is the CPU address, only 4 KB aligned, so the last ring heap does not fit and keeps base 0, and the game writes through a null pointer (13 Sentinels entering its first battle, Unicorn Overlord past the title screen) |
| `shared_font` | Optional, decided by the game files without it (the SDK version the host reads from the `sdk` module, `loader.c` `dm_sdk_major`, and `main`'s imports, `dm_game_imports`): what the shared-font address points at. `bfttf` (SDK 11 and later, when `main` imports `ScalableFontEngineHelper::Decode`) = the 8-byte BFTTF header (with the "already decoded" marker) followed by the TTF, which Mario passes to `Decode`; `ttf` = the TTF itself, which SDK 10 and older games hand straight to `ScalableFontEngine::LoadFont` (Super Mario 3D World + Bowser's Fury: with the header the engine fails with error 403 and the game crashes looking up a glyph; Odyssey, Link's Awakening, Age of Calamity and Three Houses alike) and Unity's player to FreeType (Patrick's Parabox: with the header its Japanese, Korean and Chinese text drew nothing). No profile sets it |
| `device_api` | Optional override for the NVN API version `major.minor` that `nvnDeviceGetInteger` reports. For SDK 10 and older, the host reads the 53.x minor from a recognized device-info table, with 53.313 as the fallback. Later Switch 1 SDKs use 55.15. Switch 2 SDKs report 231.x. `DM_NVN_API` also overrides the reported version. This key does not affect the shader chain. |
| `depth_mode` | `gl` (the default, NVN's near = −w) or `zero` (near = 0): the depth mode the game sets with `nvnDeviceSetDepthMode`, for the pipeline bases made before the game runs: the [pipeline archive made offline](../../docs/development.md#the-pipeline-archive-made-offline) for the iPhone (`main0` or `main0_z` vertex entries; built for a game with `pso_mtl4 on` or with `DM_PSO_GPUS`) and the NSP script's Mac prebuild (`DM_PSO_PREBUILD_DEPTH`). The host itself follows the mode the game sets; a wrong value only costs the device its own prebuild. The heap and address region checks of a provisional or derived profile set it when their boot reaches the game's call; without that call they leave it, as no call means unknown, not GL. Keep the key when the profile moves into `dm/games`: it is no shader input. Great Ace Attorney Chronicles, 13 Sentinels (both releases), Big Brain Academy, Link's Awakening, Engage, ASTRAL CHAIN, Luigi's Mansion 3, Octopath Traveler 0 and Kirby Air Riders set `zero` |
| `render_base` | The 3D views' base size, docked then handheld (`1600x900 1280x720`): what `DM_RENDER_SCALE` scales. `settings.py` writes it into the render scale's row of `launcher.json` as `base`, so a front end can show the setting in pixels. Only for a game with a render scale stub, and only a size its note documents. The slider's top is the stub's largest scale, which the rewriter writes as `RENDER_SCALE` in the fixups table (1.0, or 3.0 for Hades II, whose stub also raises its 1280x720) |
| `op_mode` | The operation mode the game sees at start: `console` (the default, docked) or `handheld`. Super Mario Galaxy and Captain Toad: Treasure Tracker use `handheld`: docked, their pointer is the Joy-Con gyro, which the host does not have; handheld, it is the touch screen, which the iPhone front end feeds with the touches no gamepad control takes (in the 3D layout, outside the right third of the screen, which is the right stick; `DmGamepad.m`). Handheld also renders at 720p. `DM_OPMODE=0` / `1` overrides, also from `Documents/env.txt` |
| `perf_mode` | `follow` (the default): the performance mode follows the operation mode (Boost docked, Normal handheld); `boost`: Boost whatever the operation mode (`hle_oe.c`), a combination a Switch 1 never reports, so a profile choice. Rhythm Heaven Groove plays handheld with Boost: docked means a TV to the game, which then asks for a latency calibration, and only Boost gives its 1920x1080 draw size (handheld Normal draws 1280x720) |
| `pad_layout` | The iPhone virtual gamepad's layout on first launch: `simple` (the default) = 2D (left stick, A/B/X/Y, shoulders, − / +), `full` = 3D (adds a D-pad, a right stick and L3 / R3; the right stick is not drawn: a touch landing in the right third of the screen on no control holds it, centred where it lands), `touch` = Tap (no control but the layout button: every touch goes to the game's touch screen; needs `op_mode handheld`, Balatro). The layout button at the top centre goes to the next layout in game (Tap only in handheld mode) and the app remembers the player's choice (`DmGamepad.m`) |
| `tex_flush_upload` | `on` / `off` (the default): a texture the game fills from the CPU in place (no packaged layout, no `WriteTexels`) and publishes with `nvnMemoryPoolFlushMappedRange` is uploaded from guest memory like a packaged one, and re-uploaded when its pages change (`ft_add` in `hle_nvn.c`). Tears of the Kingdom streams all its textures this way; without it the 3D scene is black. Off by default because a flushed range in another game could cover an image a shader writes, whose GPU content the upload would replace. Without the key, every game still gets a texture's storage once when the game flushed it before the texture's first use (`nvn_flushed` in `hle_nvn.c`: Breath of the Wild's sky tables); the key is for textures the CPU writes again after that |
| `tex_dirty_upload` | `on` / `off` (the default), needs `tex_flush_upload`: a registered texture whose pages the CPU writes after `nvnTextureInitialize` without any NVN flush is uploaded as well (its pages are write-protected at registration, checked on first use; `nvn_ft_written` in `hle_nvn.c`). Tears of the Kingdom fills its ASTC terrain material arrays this way; without it the cave is magenta. FINAL FANTASY TACTICS - The Ivalice Chronicles loads its UI textures straight into CPU-uncached pools, which need no flush, after creating them; without both keys its screen stays black. The Great Ace Attorney Chronicles copies every texture into a CPU-cached pool after creating it and never flushes (its `main` has no cache maintenance at all): black too. The Legend of Zelda: Ocarina of Time writes its terrain tiles' height, blend and hole maps this way, and without the keys has holes in the ground |
| `tex_copy_staging` | `<main build ID>:<return address offset>`: keep a record-time copy of the CPU staging bytes supplied by this verified caller of `nvnCommandBufferCopyBufferToTexture`. Use it for a loader that recycles its staging block as soon as the command is recorded. See [CPU staging recycled before a texture upload](../../docs/reference/nvn-objects.md#cpu-staging-recycled-before-a-texture-upload). |
| `tex_dyn_slots` | `on` / `off` (the default): a shader whose buffer-texture handle the translator could not trace to one slot gets Ryujinx's fallback arrays (`<stage>_<tb|s>_cb0_40000000`: 32 buffer textures and samplers indexed by the handle's texture / sampler ID; any other sampled texture indexes the whole pool without a key, [Texture handles from game memory index the pools](../../docs/reference/shaders.md#texture-handles-from-game-memory-index-the-pools)). With the key the replay puts slot indices in that shader's c2 texture and sampler tables (texture slot r → r, sampler slot r → r << 20) and binds slot k at element k, so the shader's own arithmetic picks the binding (`NVN_RB_TEXD` / `NVN_RB_SAMPD` in `nvn_mtl.m`). Right only where the handle comes from c2's tables: Octopath Traveler 0's 61 such vertex shaders read separate texture slots 0-10 and samplers 0-4 there and nothing else (FINAL FANTASY RESONANCE's 2,077 the texture table words 0x168-0x1c0 and sampler table words 0x568-0x590). Off, such shaders do not load. Not part of the shader chain version |
| `draw_barriers` | `full` (the default) / `game`: how draw passes are ordered. `full`: each waits for all earlier GPU work. `game`: by the game's own barriers (NVN asks for one before results of rendering are read), so a pass's vertex work overlaps the previous pass's fragments. Ocarina of Time's GPU time 25 → 18 ms, about 180 full barriers a frame halved. Only a barrier that orders primitives or indirect data waits for all earlier work; a fragment-only one keeps the overlap. Only vertex-stage reads of the previous pass's output without a barrier change order. `DM_NVN_BARRIER` overrides it |
| `vconv_range` | `on` / `off` (the default): vertex attributes the replay converts on the CPU (integer shader inputs fed float-type formats and the like, `vconv_bind` in `nvn_mtl.m`) are converted only over the vertices each draw reads (first / count, or the smallest and largest index of a direct indexed draw, kept while the index pages stay unwritten) instead of the whole bound range. Age of Calamity binds whole mesh pools: in a battle that was millions of vertices a frame. Indirect draws, per-instance streams and indices with a GPU write queued on them keep the whole range. `DM_NVN_VCONV_CHECK=1` scans the indices again at every reuse and reports differences; `DM_NVN_VCONV_RANGE=0` / `1` overrides it |
| `shader_key_skip` | `<offset>+<length>` (none by default): control-section bytes every shader key hashes as zeros, in `shader_split.py` (`key_ctl`) and the host (`hle_nvn.c` `keys_hash`), for an engine that shares one control section among shaders that differ only there. Batman: Arkham Knight: `0x770+0x78`, GLSLC's compile information (+0x778..+0x791 and +0x7d0..+0x7e7); without it the game asks for shaders the map does not have, each the control section of one record with the code area of another. It must stay clear of `+0x700..+0x75f`, which the tools read; it is a shader chain input, as every `shader_*` key |
| `shader_groups`, `shader_note` | `shader_split.py` source groups and the map header note (Engage: `engine` for `data.unity3d` and `Resources/`, `assets` for the Addressables bundles). Both are shader inputs, the note too: changing either one, even by a word, builds every shader of the game again. Keep them as they are when a provisional profile moves into `dm/games` |

### What the game files decide at every build

These are not profile keys: the tools read them from the game files each time, by rules checked against every profile (`dm/games/profile_guess.py` `shader_sources`).

- **Graphics API.** Vulkan games import the API directly (Hades, Super Mario Galaxy) or [resolve it by name](../../docs/reference/rendering.md#vulkan-functions-looked-up-by-name) (Minecraft). The host implements Vulkan on Metal. `dm/gfx/tools/vk_shaders.py <RomFS> <ExeFS/main> <shader dir> [--ios <dir>]` writes the Vulkan library and tables to `<dir>/vk/`, and `build_ipa.sh` ships `$MSL_IOS/vk` for the Vulkan API. The NVN shader tables stay empty.
- **SPIR-V generated at run time.** A Vulkan game without SPIR-V files in its RomFS generates its shaders at run time (Super Mario Galaxy: Hagi's GX shaders, 3,089 modules created from its pipeline database while it shows "Initializing system..."). The NSP script captures them on the Mac with `DM_VK_CAPTURE=<dir>` (`dm/gfx/vk/hle_vk.m`), booting the game in the Mac host until every key the profile's `vk_capture.tsv` lists is there, and `vk_shaders.py` translates the capture folder with the RomFS. An OpenGL game with no GLSL source in its RomFS or `main` (Balatro: LÖVE puts its shaders together in Lua) is captured the same way with `DM_GL_CAPTURE=<dir>` (`dm/gfx/gl/hle_gl.m`) until every file in `gl_capture.tsv` is there, and `gl_shaders.py` translates the capture.
- **Shaders compiled at run time.** A game that calls `glslcCompile` in a module it loads, with GLSL sources in `main` (Fire Emblem: Three Houses: 9 built-in KTGL shaders at boot) or, with none there, `.vert` / `.frag` files of plain text in its RomFS (Turrican Anthology; Skyward Sword HD's are encrypted and compiled only for a program its archive lacks, [so they do not count](../../docs/reference/shaders.md#encrypted-vert-and-frag-files-are-no-run-time-glsl)), compiles some shaders at run time with its own GLSLC, so no game file holds them. The NSP script captures them on the Mac with `DM_GLSLC_CAPTURE=<dir>` (`dm/host/hle_glslc.c`), booting the game in the Mac host until every capture file the profile's `shader_map.tsv` names is there, and `shader_split.py` reads `<version dir>/glslc_capture/*.glslc` (beside that version's `RomFS`) or `$DM_GLSLC_CAPTURE`. A build that needs captured files fails if they are missing. When the profile names no captures, see [Offline coverage after an empty GLSLC capture](../../docs/reference/shaders.md#offline-coverage-after-an-empty-glslc-capture).
- **Unreal paks.** An Unreal Engine game keeps its shaders in the shader code archives of its paks (`*.ushaderbytecode`; a pak is Unreal's when its footer has Unreal's magic, `uepak.py` `unreal_paks`), each shader Oodle-compressed, which only the game's own Oodle decodes. The NSP script (`decode_ue_shaders`) takes the archives out of the paks with `dm/gfx/tools/uepak.py` (the pak index is AES-encrypted with a key it finds in `main`), boots the game in the Mac host with `DM_OODLE_JOB` (`dm/host/hle_oodle.c`: the game's `OodleLZ_Decompress`, found as the one function that references the library's own name string, decodes every shader right before `nnMain`, then the host exits) and writes the decoded archives to `<version dir>/ue_shaders`, where `shader_split.py` reads them (`DM_UE_SHADERS` overrides; without them it stops). Octopath Traveler 0: 10,596 shaders in 2 s. Unreal Engine 4.26 and later compress shaders with LZ4 unless the project picks another format (DRAGON QUEST VII Reimagined, 4.27: 64,949 shaders, its packages in IoStore containers beside the pak); `uepak.py` decodes those itself (`lz4_shaders`) and the NSP script skips the host run. A pak whose index lists cooked packages and no `.ushaderbytecode` (`uepak.py` `inline_shaders`: legacy version 4 paks, and OCTOPATH TRAVELER II's version 11 pak with `bShareMaterialShaderCode` off) keeps its shaders inline in the packages; `shader_split.py` reads those file by file (`ue_legacy_jobs`) and the NSP script decodes no archive. With IoStore on, the packages are the export bundles of the containers beside the pak (Mario & Luigi: Brothership), unless those containers hold shader libraries, which the NSP script decodes (FINAL FANTASY RESONANCE), and Unreal Engine 5.4 for the Switch 2 (Yoshi and the Mysterious Book) compresses each shader with Oodle and writes an NVN2 record (`uepak.py` `shader_map_entries`, `sage_record`).
- **Trinity packs.** Game Freak's Trinity engine keeps nearly every file in Oodle-compressed packs (`arc/data.trpfs`, files starting `ONEPACK`; Pokémon Legends: Z-A). `shader_split.py` decodes them with the game's own `OodleLZ_Decompress`, run by the Mac host in its tool mode (`dm/host/hle_oodle.c`, `DM_OODLE_SERVE`). The split needs `DM_OODLE_HOST` (the Mac host) and `DM_OODLE_MODULES` (the rewritten modules); the NSP script builds the host and sets both when the split runs.
- **GLSLC outputs in `main` and loose files.** `shader_split.py` reads GLSLC compiler outputs (magic `0x19866891`, each one checked whole) in every game's `main`: 13 Sentinels and Unicorn Overlord keep all their shaders there, the KTGL games some; Unity's player has 11 of its own beside the game's shaders in its bundles (Engage, Ace Attorney Investigations Collection). It reads them as well in any RomFS file no other reader takes: FINAL FANTASY TACTICS - The Ivalice Chronicles keeps 257 in its technique files (`resources_nx/release/master/shader/*.tec`), Absolum (FNA3D) 163 in `shaders.nx.bin`.
- **MonoGame effects.** `shader_split.py` reads MonoGame's MGFX effects wherever they are (`mgfx_effect`): Celeste keeps 13 in its XNB files (`Content/Effects/*.xnb`) and SpriteBatch's built-in one is in `main`.
- **Single-stage programs.** A GLSLC output, an Unreal shader record or a MonoGame effect's shader is a program of one stage, combined with others per draw (a MonoGame pass may name no vertex shader and keep SpriteBatch's), so its real vertex / pixel pairs exist only at run time. `shader_split.py` pairs each such vertex shader with a cover of pixel shaders that together read every input any pixel shader reads, and `dmsh_build.py`'s `vs_pad` makes it link with any pixel shader (13 Sentinels, Unicorn Overlord, the KTGL games, Octopath Traveler 0, Celeste). BNSH variations, Unity programs and the MSHD and SDF files pair their own shaders.
- **NVN driver tables.** The driver's constant segments have one layout in every game (`dmsh_build.py`, filled by `nvn_mtl.m`): c2 holds the handles bound with `nvnCommandBufferBindTexture` at `0x20 + 8 × slot`, images at `0x120 + 8 × slot`, separate textures at `0x168 + 8 × slot` and separate samplers at `0x568 + 8 × slot`; c0 the storage buffer tables (vertex 0x110, compute 0x310, pixel 0x510). Separate texture binds are texture slots 128 + n of the host's table (`NVN_SEPTEX_SLOT0`), so a game may bind both kinds in one frame (Monster Hunter Rise: combined slot 0 beside separate slots 0-4), and a combined slot past 31 (Hades II binds slot 34) lies in the image table, where a bound texture wins over an unbound image. The translator (`dmsh_xlate/Program.cs`) numbers slots the same way when it looks up per-slot texture / image types in `shader_facts.tsv`.

## Adding a game

The packer can apply a title's native settings in a staged RomFS, including for provisional profiles. The defaults live in the title's repository directory as `feral_defaults.tsv` for Feral's `specifications.xml` or `kt_defaults.tsv` for the KT Engine Switch device table. [Hitman: Absolution](010037C022390000/README.md#frame-rate), [WRC Generations](0100041018810000/README.md#frame-rate)

1. **Survey.** Run `scripts/build_ipa_from_nsp.py` on the game's NSP folder. Without a profile it extracts only the code modules and a RomFS list, then writes `<NSP folder>/<title ID>_survey/survey.md`. The survey covers modules and build IDs, SDK, engine and graphics API markers, RomFS containers, the rewrite-site census, and imports compared with the host hooks.
   Unless told `--survey-only`, the script then writes a **provisional profile** to `<NSP folder>/<title ID>_build/profile/<title ID>/` (outside the repository) and carries on to a best-effort IPA. `dm/games/profile_guess.py` fills its `game.tsv` from the game files, each key under the reason for it (the survey lists them too):
   - identity and name, the build row it found, the largest RomFS file as `romfs_marker`, big file types in `zip_store`, `shader_groups` by RomFS top-level folder;
   - `modules`: a subsdk is loaded only when `main` imports something from it that the host does not supply itself, or, once the rewrite stage has collected the game's NROs, when one of them does (`nro_modules`: Portal's Source engine NROs use the movie module and GLSLC, which its `main` does not). Under the Vulkan layer the Vulkan loader and GLSLC are dropped; movie modules and a GLSLC that `main` calls stay. NVIDIA's OpenGL and Vulkan drivers are never loaded: they program the GPU through NvRm, which the host does not have (Absolum imports EGL for SDL3's GL support and renders with NVN);
   - the memory partition. Without a system resource in the NPDM: the 4 GB layout, its heap region the pool − 64 MB − the bss of giant modules (Metroid Dread: 0x90000000). When `main` never sets a heap: a 1 GB block (Super Mario Galaxy). With a system resource: Engage's 5 GB block with the hardware pool, which the heap check corrects when the game sets a heap (without one the game maps everything in the alias region itself: Hollow Knight: Silksong, Absolum, Pokémon Legends: Z-A);
   - Engine presets: Hagi (`hagi.config`) gets `op_mode handheld` and `pad_layout full`.

   `python3 dm/games/profile_guess.py --check` runs these rules on every profile in `dm/games` (with the extractions under `/Volumes/T7/nsp`) and lists the keys where the guess differs.

   After the rewrite, a game with a system resource that sets a heap gets a **heap check**: it boots in the Mac host (headless, no shader libraries) until its first heap request, or 5 s into `nnMain` without one, at most 30 s (`HEAP_CHECK_SECS`). A request the heap region cannot hold (`SetHeapSize OOM`) sets the alias / heap split (Tears of the Kingdom asks for 0x86000000, which gives its hand-made 0x98000000 alias region; Wonder's 1.44 GB gives 0xc0000000). A boot that resized the heap region is followed by another on the new layout (up to 3, `HEAP_CHECK_ROUNDS`), since the pool check behind the request runs only once the request fits ([memory.md](../../docs/reference/memory.md#the-heap-check-stopped-before-the-app-pool-check)). A run with no heap set whose alias region is used up to within 0.25 GB of its end sets `stdalloc_cap` to 1 GB: `nninitStartup` handed pool − used to StandardAllocator as one address region and the game reserves regions of its own beside it (Unity 2020 and 2022: AI: THE SOMNIUM FILES - nirvanA Initiative reached +4.26 GB of 4.38 in 5 s with the hardware pool; Unity 2018.3's Raging Loop maps only inside StandardAllocator's region and keeps it). The pool stays the hardware's, since games read it as the machine's memory (a 1 GB pool, which the check set until GitHub issue #2830, made Pokémon Friends pick its Low graphics: [memory.md](../../docs/reference/memory.md#the-heap-checks-1-gb-pool-picked-a-games-low-graphics)). The 1 GB is a starting point, not a measurement: Advance Wars 1+2: Re-Boot Camp (Unity 2020.2) ran its malloc dry at its first loading screen with a 1 GB pool and needs 2 GB. The profile gets a `# heap check:` line, and later runs keep its keys (delete the line to check again; `--no-heap-check` / `HEAP_CHECK = False` skips it). Other games skip the check, so it costs nothing for them and a few seconds plus a Mac host build for the rest.

   No short run decides `tex_flush_upload`, `tex_dirty_upload`, `core_preempt`, `vconv_range` or `present_interval`, nor `op_mode` / `pad_layout` outside the presets: they keep their defaults for a developer. A minute's boot without input saw Breath of the Wild flush 32 CPU-filled textures with data (it needs no `tex_flush_upload`) and Age of Calamity none (its movie frames come later), and the old host's Metroid Dread movie crash showed in about half the runs (now resolved by [shared wake handoffs](../../docs/reference/threads.md#same-core-wake-handoffs)). On the iPhone, `Documents/env.txt` can still set `DM_OPMODE`, `DM_NVN_GPU_TS` and `DM_NVN_FB_SNAP`, and the pad layout switches in game.

   The shader tables, `c1_full.tsv` and `cb_extent.tsv` are written into the same folder. A second run reuses that `game.tsv` (delete it to survey again), so it can be edited by hand. `--provisional` builds from a provisional profile even for a game that has one in `dm/games`, to test the guesses: `DM_GAMES_FIRST=1` makes every tool search `DM_GAMES_DIR` first, and the IPA gets `-provisional` in its name. Tools find profiles outside `dm/games` through `DM_GAMES_DIR` (folders separated by `:`, searched after `dm/games`); `make -C dm/host` reaches such a profile through the symlink `dm/host/gen/<id>/profile`. To keep a game, move the folder into `dm/games/` and bring it up as below.
2. **Profile.** Copy `010015100B514000/game.tsv` (or the provisional profile) to `dm/games/<title ID>/game.tsv` (the base game's title ID, as the folder name) and fill in the identity, `build` rows and `modules`. Leave the memory values as Mario's until the bring-up measures them ([docs/agents](../../docs/agents/README.md)).
3. **Shader tables.** Run `DM_GAME=<id> shader_split.py … dm/games/<id>/shader_map.tsv dm/games/<id>/shader_facts.tsv dm/games/<id>/shader_pairs.tsv dm/games/<id>/pso_pairs.tsv`; it also writes `geo_pairs.tsv` beside `shader_pairs.tsv`, which a profile does not commit: delete it (the NSP script keeps the split's copy beside the shader package). Add an empty `shader_map.tsv.conflicts.tsv`, `bf_want.tsv` and `pso_manifest.tsv` (copy Mario's headers).
4. **Shaders.** `DM_GAME=<id> [IOSOUT=…] dmsh_build.py <pkg> <cache>`, with a cache directory of the game's own. A full build also writes `c1_full.tsv` and `cb_extent.tsv` (local files, not committed). The chain version needs nothing: it is the same for every game.
5. **Host bring-up.** Run `make -C dm/host GAME=<id>`, then work through the bring-up loop in docs/agents. Code that only fits one game is gated by its build ID (`dm_main_build()`), never left to run on every game.
6. **IPA.** Use `GAME=<id> dm/ios/tools/build_ipa.sh`, or the NSP script, which now finds the profile.
