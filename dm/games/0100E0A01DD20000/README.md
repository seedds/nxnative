# Beyond Good & Evil - 20th Anniversary Edition (`0100E0A01DD20000`)

Base game 1.0.0 (`v0`), Ubisoft's Jade engine with Wwise sound and Bink 2 movies, Nintendo SDK 16.2.0 and NVN. The host loads `main` and `sdk`; the profile uses the shared host and rewriter, with no per-build cuts.

## On the Mac

Use the command printed by `scripts/build_ipa_from_nsp.py --platform mac`. On an Apple M2 Max Mac Studio (32 GB, macOS 27.0.1 `26A434`, Xcode 27.2 `27B52`), headless and without sound, driven through `DM_CTL`:

- the health warning, the Ubisoft logo movie and the main menu (**Play Game**, **Ubisoft Connect**, **Help & Options**, **Bonus**);
- **Play Game**, **New Game**, the opening movie and cutscene at the lighthouse, then Jade playable in the first fight against the DomZ, which wrote the lighthouse autosave;
- after a relaunch, **Play Game**, **Load Game** and that autosave, back in the fight.

The game paces itself at 30 fps: over the three runs, every 300-frame window had a median frame time of 33.28 to 33.37 ms. After loading the autosave, the host reported about 4.0 GB resident and 3.3 GB of Metal allocations. No `[RED]` line appeared in the build or the runs. The main menu, **Load Game** and the fight were played again with this commit's Mac build: medians of 33.30 to 33.35 ms, the same memory, no `[RED]` line.

The Bink movies are decoded by the game's own Bink library and drawn through its shaders; they played on the Mac in the runs above.

## What it needs

| Setting | Why |
|---|---|
| `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000`, `sys_resource 0x0` | The NPDM declares no system resource. `main` asks for a 3.14 GB heap, which fits the 3.25 GB heap region. |
| `modules main sdk` | `subsdk0` is GLSLC, which `main` does not call. |
| `depth_mode zero` | The game selects near = 0 at run time. The pipeline prebuild uses the same vertex entry point. |
| `pad_layout full` | A 3D game played with both sticks. |

## iPhone

- **Plays at 30 fps** on an iPhone 17 Pro Max (A19 Pro, iOS 27.2.1) with this commit's IPA (`--romfs separate`, 178 MB; signed with a test bundle ID, the RomFS image copied beforehand): the main menu, **Load Game** on the lighthouse autosave (A held, as on the Mac) and the fight, about 4 minutes driven through `DM_CTL`. Every 300-frame window had a median frame time of 33.33 to 33.35 ms; about 1.5 GB resident and 3.4 GB of Metal allocations after loading; no `[RED]` line.

## Shaders

`Data/Paks/Shaders.pak` holds 12,829 `.sbc` entries, each one LZ4 block: 2,001 unique shaders (43 vertex, 1,957 pixel, 1 compute). The engine binds vertex and pixel programs apart, so the split pairs the 43 vertex shaders with a cover of 2 pixel shaders (86 pairs). The game's 22 other paks hold no shaders. See [BPAK archives of single-stage `.sbc` shaders](../../../docs/reference/shaders.md#bpak-archives-of-single-stage-sbc-shaders).

## Mac controls

The menus take A; Y attacks. These are the game's own rules, not the port's:

- loading a save takes A held for about a second (`A~1.5` in `DM_CTL`), and leaving the Gallery takes B held the same way;
- the **Ubisoft Connect** row does nothing offline;
- save dates are shown in UTC.

## Found on this game

- **Resolved.** [BPAK archives of single-stage `.sbc` shaders](../../../docs/reference/shaders.md#bpak-archives-of-single-stage-sbc-shaders): the split found no shaders before the BPAK reader.

## Open

- The game's interface is laid out for 16:9 (or exactly 4:3); a taller screen shape is not supported.
- Later chapters, the hovercraft, photography and the Gallery were not checked on this commit.
- On an iPhone, this commit's app was played only from the main menu to the first fight (above), and no iPad was tried. On an iPhone 17 Pro Max and an iPhone Duo, the game was played further (new game, combat, save and load, movies) with the same BPAK reader on an earlier `main` (`eed6ffc`) and a locally modified app.
- That locally modified app (touch controls laid out for this game, other changes outside nxnative's standard interface) is kept as patches in a separate personal repository: [optimisation-ios-beyond-good-and-evil-nxnative](https://github.com/LEBRUNtho/optimisation-ios-beyond-good-and-evil-nxnative).
