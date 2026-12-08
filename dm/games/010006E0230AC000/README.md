# Tales of Eternia Remastered (`010006E0230AC000`)

Updates 2.0.0 (`v65536`) and 2.1.0 (`v131072`) over the 1.0.0 base game. Unity 6000.0.66f2 IL2CPP with CRIWARE, SDK 21.4.4, NVN. Early gameplay was tested on a Mac and an iPhone. The base game alone and a full playthrough have not been tested.

## What it needs

The survey's profile, plus the depth mode observed during the Mac boot. No game-specific rewriter cuts or host changes were needed.

| Setting | Why |
|---|---|
| `modules main subsdk0 sdk` | `subsdk0` is NintendoSDK_movie, used for the opening movies. |
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000` | Unity maps its own memory and does not request a heap. The first 15 seconds of `nnMain` reached alias +3.63 GB within the 4.375 GiB alias region. |
| `app_pool 0xCD500000`, `sys_resource 0x10000000` | The application pool comes from the survey. The NPDM declares 256 MiB of system resource. |
| `depth_mode zero` | The game calls `nvnDeviceSetDepthMode` with near = 0. Offline pipeline bases need that mode. |

See [`game.tsv`](game.tsv) for the module build IDs. Per-build shader tables are generated at pack time from the player's own game files rather than committed here; the split found 15,983 shaders (Unity shader objects from the RomFS and GLSLC outputs in `main`), all compiled for Mac and iOS in the original test.

The 2.1.0 rewriter log flags `ALLOC_BUCKET` at `main+0x612034` because Unity passes the name in `x0` to a settings wrapper. The wrapper forwards it in `x1` to the allocator after resolving the `memorysetup-bucket-allocator-*` values. The defaults are 4 MiB blocks and one block, with no overrides in `Data/boot.config`, so the older Unity allocator cut is unnecessary.

## Testing

- 2026-11-18, NX2Apple 1.5.0 (engine upstream base `94a0944755da1a443f42651bf7ee49ab24ed5ee5`, with the bundled fork patches), Xcode 27.2: Apple M1 Pro, macOS 27.0.1. The Mac app showed the opening, Simplified Chinese menus and character movement in the first playable scene.
- Same build inputs, iPhone 15 Pro Max (A17 Pro), iOS 27.2: the tester entered gameplay and played a battle in the NX2Apple shared app. The standalone iOS IPA was built with separate game data (about 557 MiB) but was not installed; the shared app framework was tested instead.
- 2026-11-18, upstream `2dacca8d003137dfeab5c3baebb914f32ed8e9de` with this profile, shader chain `b-63853cc4c4e3`: rebuilt the signed Mac app with all 15,983 shaders. On the same M1 Pro, rendered the 2.0.0 title screen and the Simplified Chinese first-run dialog. No new iOS build or gameplay test on this upstream revision.
- 2026-11-18, 2.1.0 (`v131072`): changes the `main` build ID to `b52625611ef77737706f69c3187a5df3`; the other module IDs and shader/PSO tables are unchanged. On the Mac, loaded an existing save and moved in the forest. On iPhone 15 Pro Max in the NX2Apple shared app, RomFS assembly completed and runtime reached frame 16,500; combat was not separately retested on 2.1.0.
- On 2026-12-07, a 2.1.0 (`v131072`) Mac development build from the base and update NSPs passed the file checks and compiled all 15,983 shaders (upstream `272ebd991`, shader chain `b-e86505cd196b`, Xcode 27.2 `27B52`). On an Apple M6 Mac mini with macOS 27.2.1, the opening movie presented at 60.0 fps over 10 seconds, the title screen at 59.8 fps over 3 seconds, and the opening forest in a fresh game at 59.9 fps over 9 seconds. All three used the game's default pacing. The host exited cleanly with no `[RED]` lines during the run.
- Reference build: `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac-app --package v65536`. NX2Apple's bundled `nxb` 0.9.3 reported an IVFC hash failure on the base NSP; the LibHac reference extraction passed without allowing damaged data. See [NX2Apple compatibility report](https://github.com/LNPANDY/NX2Apple/issues/1428). This profile does not change the extractors.

## Open

- Clean standalone upstream verification of movement and combat on both registered updates (`v65536` and `v131072`), base-game-only launch, standalone iOS IPA runtime, a full playthrough, and recording `pso_manifest.tsv`.
