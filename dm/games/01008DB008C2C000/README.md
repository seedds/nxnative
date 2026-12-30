# Pokémon Shield (`01008DB008C2C000`)

Update 1.3.2 (`v458752`) over the base game, SDK 7.3.2. Pokémon Sword's twin ([0100ABF008968000](../0100ABF008968000/README.md)): the same engine, and the same `sdk`, `subsdk0` (movie) and `subsdk1` (GLSLC) builds; only `main` is a build of its own (`a1680262…`, Sword's is `a3b75bcd…`). Everything in Sword's note about the engine, its services, files, shaders and rendering holds here; this note gives only what differs or was checked again. The profile is Sword's with Shield's title, name, IPA name, build row and shader tables. The original 30 fps build plays on the iPhone (IPA 12.4 GB, user, 2026-10-26).

## What it needs

The same keys as Sword's profile, for the same reasons ([Sword, What it needs](../0100ABF008968000/README.md#what-it-needs)): the 4 GB layout with a 3.13 GB heap (`main.npdm` declares no system resource either), `mem_used 0x4c00000`, `pad_layout full`. The node area cut and the alignment of large regions come with the `sdk` build (`fcf93a41…`, `dm/tools/sdk_patches.py`). No host code is keyed to either game's `main`.

## Frame rate

[Shield's profile](patches.py) opts in to [the structurally matched 60 Hz scheduler, cutscene, battle, text and input timing rules it shares with Sword](../0100ABF008968000/README.md#frame-rate) (`fps_target 60`, switchable to 30 fps in the launcher via `DM_FPS_TARGET`). At 60 fps it selects the native 60 Hz periods for presentation and updates, steps the `.bseq` cutscene and battle sequence clocks by one 60 Hz tick per update, samples material float tracks on whole 30 Hz frames, activates the game's built-in 60 fps text-speed tables and wait timer, doubles auto-wait and held-input repeat counts, interpolates all 22 `Task` curve evaluators at clamped half-ticks on alternating 0/1 battle task steps, and paces the 5 `w1`-ignoring frame-counted battle tasks to 30 Hz after their initial spawn tick; at 30 fps every site restores stock Switch timing. Shield 1.0.0 and 1.3.2 both match all 31 `fps_60` cuts and 11 battle stub sites structurally offline.

## Files and shaders

- The profile also selects [Sword's interned path lifetime fix](../0100ABF008968000/README.md#interned-path-lifetime). The match and gameplay remain unverified on Shield.
- The RomFS has the same layout as Sword's (GFPAK archives under `bin/archive`, Wwise banks, loose BNSH files); `bin/sound/NX64/wwise/bank/Stream.pck` is the `romfs_marker` again.
- Shaders: 41,516, the same as Sword's. The split's three tables have the same data rows byte for byte (the game's own shaders, the GFPAK and loose BNSH files, and YEBIS's `.tfxo` stream in `main`, at the same offset); only the map's header note differs. The prewarm list is Sword's (it names shaders by content key).
- Each shader's cache key covers the profile's `shader_*` keys, so Shield's build does not hit Sword's cache entries; with `DMSH_PREFILL` naming Sword's library roots, the Metal compile cache takes Sword's libraries and only the translation runs again (the Mac build: 21,974 filled from Sword's, 45,728 reused, 176 compiled; 15 minutes for the 41,516; the iOS build: 21,684 filled, 175 compiled). IPA 12.4 GB.

## Performance

- On an Apple M6 Mac mini (macOS 27.2.1, 1920×1080), 1.3.2 rendered 240 stock frames and 480 patched frames over the same eight seconds at startup. Median frame time went from 33.34 to 16.67 ms and p95 from 33.76 to 17.03 ms. The game requested a two-refresh interval stock and one refresh with the patch.
- The Mac launcher reached free movement in Postwick from a fresh save, moved the player and saved. It rendered 899 frames over 15 seconds in the living room (59.9 fps, p50 16.66 ms, p95 17.28 ms). Both builds reloaded copies of that save and a half-second stick input brought the player to nearly the same spot by the rug. In the two seconds after movement, stock rendered 60 frames (p50 33.35 ms) and the patch rendered 120 (p50 16.65 ms). None of the runs logged a red line.
- An earlier 30 fps run covered the house and outdoors in Postwick (p95 34–35 ms over ten minutes from a fresh save). Battles and iPhone play at 60 fps are unchecked.

## Mac routes

- The work folder's `run/boot.sh`, `run/ctl.sh` and `run/step.sh` are Sword's, run headless as there; `run/mash.sh <prefix> <rounds>` presses A ten times a round and takes a screenshot after each.
- From a fresh save (`DM_KBD` answers the name; without it the keyboard counts as cancelled and the game goes back to the photo), A at the language (about frame 600), the photo and the name reach the opening; A presses lead through it to the living room in Postwick, and the stairs to the bedroom with the Bag.
- `run/save_ref` is a save in the bedroom with the Bag taken, the same place as Sword's: Sword's route out of the front door (`LDown~0.8 LLeft~2.5 LRight~0.5 LDown~2.5 LLeft~0.3 LDown~2`, `run/route_out.sh`) works unchanged.
- The route checked on the Mac: the first boot's language, photo and name choices, the opening (the Champion's broadcast, the stadium), Postwick (the house, Hop's visit, the bedroom and the Bag), a save, and out of the front door to Hop.
