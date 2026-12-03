# GRIME II (`010003402954C000`)

Base game 1.3.19000 (v0), SDK 21.4.4, Unity 6000.3.13f1 IL2CPP with FMOD and NVN. A brief Mac playtest reached the opening room and its movement prompt.

## What it needs

| Setting | Where | Why |
|---|---|---|
| 5 GiB guest block with a 4.375 GiB alias region and 16 MiB of system resource | [`game.tsv`](game.tsv) | The NPDM declares virtual address memory. The game maps its own memory and reached 1.35 GiB into the alias region in the initial boot check. |
| `depth_mode zero` | `game.tsv` | The game sets near=0 at startup. The offline Metal pipeline bases use that depth convention. |
| `shader_groups /Data/=data` | `game.tsv` | The serialized assets and Addressables bundles are under `Data/`. |
| First-run load order | [`patches.py`](patches.py) | Finish the license flow before queuing the inactive menu scene. Keep parallel loading when acceptance is already saved. |
| `fps_target 60` | `game.tsv` | Default to one vblank per frame. **Frame rate** can also select 30 fps. |

## First-run loading

The unpatched build played the Kwalee splash and kept rendering a black loading screen beyond 110 seconds. The movie completion callback fired. The `Bootstrap` object had finished framework initialization and preloading, but its splash coroutine was waiting on the license prefab's Addressables handle. The preload coroutine had already started loading the main-menu scene with activation disabled. It waited for the splash coroutine before allowing activation. Unity stalls its async operation queue when a loaded scene is held at the activation gate. [Unity documentation](https://docs.unity3d.com/6000.3/Documentation/ScriptReference/AsyncOperation-allowSceneActivation.html)

The patch changes the order in `Bootstrap.<Preload>.MoveNext`. It keeps the existing resource-ready flag, which the splash coroutine needs to show the agreement. If the game's acceptance check is false, the preload coroutine yields until the splash coroutine finishes. It then runs the original scene load and activation path. Both sites assert the original instructions and apply only to the registered `main` build. A function match of the startup state machine could carry the change to future updates with the same code.

## Frame rate

GRIME II sets Unity's vSync count to two after the startup movie. `unity_fps.py` reads the registered QualitySettings getter and verifies the NVN device's setter and waiter. The host applies the profile's target through the detected fields. The rewriter resolves those locations on each build from the Unity code and vtable. [Unity's NVN vblank wait](../../../docs/reference/frame-rate.md#unitys-nvn-device-waits-for-its-own-vblank-period)

On the M6 Mac mini, using the same opening-room save and a 16-second standing window, the **30 fps** setting produced 25.2 displayed fps and a 35.6 ms game-frame median. The **60 fps** default produced 63.1 displayed fps and a 15.7 ms median (20.1 ms p95) with the Mac's display link. The render and physics clocks each advanced by one game second per wall second at both settings, within 0.04%. The checks used the development host and produced no runtime `[RED]` lines.

## Mac route and validation

Use the command printed by `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` to run the development host. On a fresh save, let the splash play. The game displays the agreement before the title. At the title choose **Start**, **Create a New Save**, then **Standard**. Press A to advance the opening dialogue. On the Mac keyboard, J is A.

- On the M6 Mac mini running macOS 27.2.1 (26B131), the fresh-save boot reached the agreement in about 12 seconds with no runtime `[RED]` lines. After acceptance the main menu initialized about 0.5 seconds later. A second boot copied the accepted settings, queued the menu scene while the splash was playing, and reached the title in about 11 seconds.
- The Standard opening advanced through the dialogue and cutscenes into the first room and created a save slot. The idle opening was around a 34 ms median frame time on that Mac. Loading the first scene produced transient long frames. Audio underruns in the startup window settled to zero.
- On a third run, **Continue** reloaded that slot and returned to the movement prompt using `DM_ALIAS_SIZE=0x118000000`. Mappings reached 2.26 GiB into the 4.375 GiB alias region. This run had no runtime `[RED]` lines.
- The Mac development build produced 52,774 shader libraries. It compiled 26,212 of 26,226 offline Metal pipeline bases. The other 14 are deferred to first use.
- The rewriter keeps the full Unity allocator reservation because it cannot identify the bucket name. The opening checks passed with that reservation.

## Open

- Movement, combat and later areas.
- Final Mac app and iOS builds were skipped. iPhone and iPad runtime validation remains open.
