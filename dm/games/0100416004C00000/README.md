# DOOM (2016) (`0100416004C00000`)

The [profile](game.tsv) registers Switch update 1.4.1 (`v327680`). It runs id Tech 6, with Wwise audio, Bink movies and NVN 53.310 on Nintendo SDK 6.4.0. Startup requests a 3.10 GiB heap. The game selects NVN depth mode near = 0, which the profile uses for its offline pipeline bases.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `pad_layout full` | [`game.tsv`](game.tsv) | both sticks are used, for movement and for the camera |

## Frame rate

The profile requests one refresh with `r_swapInterval 1` and gives the adaptive clock a 15–90 Hz range. The Switch presenter imposed a two-refresh minimum even when the variable read 1 in Resource Operations. The shared [id Tech presenter rule](../../../docs/reference/frame-rate.md#id-techs-two-refresh-floor-in-adaptive-gameplay) honors the one-refresh request during live play with the adaptive game clock enabled. The engine keeps its original interval in fixed-rate scenes and front-end screens. The rule matches the 1.4.1 engine functions, and the supplied 1.0 executable has a different implementation, which the rule skips. [FPSLocker 1.4.1 timing configuration](https://github.com/masagrator/FPSLocker-Warehouse/blob/v4/SaltySD/plugins/FPSLocker/patches/0100416004C00000/C638A0730217792B.yaml)

Standing in either the opening room or Resource Operations on an Apple M6 Mac mini at 1280×720 output, the game went from **30.0 to 60.0 fps**. At seconds 32–42 the opening room's median frame interval fell from 33.34 to 16.64 ms and p95 fell from 35.33 to 18.82 ms. In Resource Operations the median fell from 33.32 to 16.68 ms and p95 fell from 33.88 to 17.23 ms. The game clock advanced 28.00 seconds over 28.07 seconds of wall time in the opening room and 16.00 seconds over a steady 16.03-second interval in Resource Operations. Loading used the original 30 fps interval.

Two general NVN host fixes removed the remaining MegaTexture re-upload/residency storms and shadow-atlas copy overhead: direct sub-region `nvnTextureWriteTexels` staging with tight dirty-prepare bounds (`DM_NVN_WT_SUBREGION=1`) and defaulting bounded depth snapshots on (`DM_NVN_FB_DEPTH_RECT=1`). On the Apple M6 Mac mini at 1280×720, uncapped opening-room frame rate rose from **100.4 to 192.3 fps** (+92%, median frame time `10.28 → 5.18 ms`, GPU `6.80 → 4.86 ms`, upload GPU `4.02 → 0.00 ms`, submit CPU `6.78 → 2.00 ms`). At 60 fps, steady-state residency commits and full texture re-uploads dropped to 0 in both the opening room (frame time p50 16.67 / p95 17.00–17.06 / max 17.24–17.39 ms, submit CPU `3.97 → 1.63 ms`, CPU power `2.99 W` / `49.8 mJ/frame`) and Resource Operations (p50 16.67 / p95 17.00–17.05 / max 17.29 ms, submit CPU `2.65 → 1.11 ms`, CPU power `2.28 W` / `38.1 mJ/frame`).

In the first level's stairwell, loaded from a save, on a 14-inch MacBook Pro with an Apple M2 Pro (2026-12-10, a Mac app built on `main` 3dd40f2d8dc7 with a change to the host's texture uploads under test on top, started by its own launcher, two windows): 60.0 pictures a second in play, the loading screens at the original 30 fps. With the 15–90 Hz range the adaptive clock wanders between 64 and 72 Hz (read at two dumps in each of five windows) and runs one game frame in each picture, 15.2 ms of game time a picture, and the game clock, read from the game's memory twice a known wall time apart, advances 0.915 s a second (55.7 s in 60.9 s of wall time in each window): the game runs **about 9 % slow**. The cause is in the game's own ticker (read from its code, `main+0x1ecff90`): it keeps a residual of the real time it owes the game and takes `trunc(1000 / rate) + 1` ms out of it for every game frame, one millisecond more than the frame adds to the game clock, so with the ceiling above the picture rate the rate settles where a frame is about a millisecond shorter than a picture, and one game frame runs in each picture. Given 60 Hz on the command line, the clock rests at 60 Hz and runs 1.005 s a second (61.2 s in 60.9 s). The M6 record above reads real time with the same arguments; that clock was read another way, which the record does not describe, and the two records are not reconciled ([issue #3962](https://github.com/seedds/nxnative/issues/3962)).

## Shaders

The update's newest resource index lists 1,278 Switch shader binaries. The split finds 863 distinct stages (262 vertex, 560 pixel, 6 geometry and 35 compute) and 584 vertex–pixel pairs. The Mac development build compiled all 863 libraries and verified that all 584 graphics pipeline bases were available.

### Resolved: black triangles in the opening room

The first material pass already showed black triangles on the floor, arms and doorway. The pass used `EQUAL` against the depth prepass. The wedges persisted through the full geometry kernel. In the prepass, geometry shader `38d8127afde928b3` bound its 16-bit output index buffer at addresses ending in `0x3b9a` and `0xd602`, among others. The material pass reused those buffers for indirect draws. Substituting native halfword stores in the geometry kernels restored the surfaces with the original depth comparisons. [Switch footage of the same room](https://www.youtube.com/watch?v=8mZcptMmw7Q&t=41s)

## Mac validation

Update 1.4.1, played on the Mac (a 14-inch MacBook Pro with an Apple M2 Pro): the title, and the first level from a save, the stairwell, the landing, the door at its top opened by its prompt, and the room beyond it, where the game shows its first demon in a close-up and the demon charges at once: crouched, the scripted player fires until it falls, then looks around. A Mac app built on `main` 3dd40f2d8dc7 with this profile, a change to the host's texture uploads under test on top, and `+set image_anisotropy 16 +set vt_maxAniso 16` on its command line (the game's own anisotropy setting, which changes nothing measurable: [Rendering](#rendering)), started by its own launcher (2026-12-10, two windows of 150 s, 0 red lines; the choices saved in that app's launcher: fullscreen with the present upscale at 2x): frame time p50 16.65–16.68 ms and p95 17.05–17.09 ms over the last 300 frames, GPU p50 10.8–11.0 ms. The same app's host started directly in a window (2560×1440 drawable, no upscaler; five windows): p50 16.65–16.68 ms, p95 17.07–17.27 ms, GPU p50 8.6–8.8 ms. The second walk's pictures were read blind by two vision models, the first walk's by one, and the second walk's last three again by a third, with an older walk's fight pictures beside them. All place the twenty pictures along the route: the first walk stops at the closed door and turns back down the stairs; the second goes through the door, into the fight and to the wall beside it. None reports a stray surface; one takes a dark patch of the fight's floor for an unlit surface, where the others see shadow. What is flagged: the weapon drawn as a dark silhouette when it points at a shadowed wall (the first walk's seventh picture, the second walk's last; older builds show it too, at the closed door), the door's texture blocky from up close, and in the fight the corridor's red light and haze, read as the damage vignette by one model and as a veil over the frame by two. One model describes a second, clipped copy of the ammo panel and a white blob in the corner of the last picture; neither is in that picture's pixels.

The first-run flow reached the agreement screen. The engine's `+map game/sp/intro/intro` command started the offline campaign on a separate save. The fixed build rendered the opening room at 1280×720 and wrote its first autosave. The live draws logged no missing shaders. The prewarm skipped one manifest entry from an earlier version.

On an Apple M6 Mac mini with macOS 27.2.1 and Xcode 27.2, the standing opening view averaged **30.0 fps** over 300 frame intervals using the stock present interval. The median was 33.33 ms and the 95th percentile was 35.26 ms. The same scene before the store fix averaged 30.0 fps, with a 33.32 ms median and 33.80 ms at the 95th percentile. These are game present-call intervals.

The normal menu-to-campaign path after the agreement, later missions, multiplayer and iOS remain untested.

## Rendering

- The game renders at the full 1280x720 of docked mode. Its dynamic resolution never moves on this host: the GPU time it reads is 0.0 ms, so it holds the scale at 1.00 (with `rs_showResolutionChanges 2` every frame of a window reads `GPU msec: 0.0 resolutionScale: 1.00`). A scale forced to 2.0 on the command line (`rs_enable 1`, `rs_forceFractionX` and `rs_forceFractionY`) changes nothing: the readout stays at 1.00 and the pictures stay 1280x720. No setting raises the resolution above 1280x720.
- The game's own anisotropy setting changes nothing measurable on the Mac: with `+set image_anisotropy 16 +set vt_maxAniso 16` on the command line and the host's floor (`DM_NVN_ANISO`) off, the stairwell view's GPU time is that of the stock command line (p50 8.5–8.8 ms against 8.5–8.9 ms, two windows each) and its pictures do not differ measurably from stock (read blind by two vision models, then compared pixel by pixel). So the profile sets neither. The launcher's Texture filtering setting is the host's floor on the game's samplers, which these windows did not have on. Why the game's setting shows nothing here was not traced.

## Input

- The update 1.4.1 checks on the Mac were driven by scripted keys ([Mac routes](#mac-routes)); the game was played with a Pro Controller on update 1.4. The keyboard and the virtual gamepad were not tried.

## Mac routes

- From the title, A three times loads the save of GAME SLOT 1, and B ends its loading screen (the load waits for it). The first level opens at the foot of a stairwell. One second of walking (the left stick fully tilted) climbs the whole flight to the landing, 3–4 m from a door; 1.5 s is within its prompt's range, and the right stick pressed opens it. Past it is a room where an imp attacks at once: crouch before firing at it (B; `pm_crouchToggle` is 1), since the imp is short and, when it charges, gets below the gun of a standing player, and keep firing until it falls before standing to look around.
- For screenshots on the stairs, tap the stick for 0.2–0.4 s and take one after each tap; a longer walk ends against the door, where the weapon is a dark silhouette.

## Found on this game

- [id Tech GLSLC programs in RES archives](../../../docs/reference/shaders.md#id-tech-glslc-programs-in-res-archives).
- [Subword stores into halfword-aligned storage buffers](../../../docs/reference/shaders.md#subword-stores-into-halfword-aligned-storage-buffers).
- [A UDP socket with SOCK_NONBLOCK in its type is refused offline](../../../docs/reference/services.md#a-udp-socket-with-sock_nonblock-in-its-type-is-refused-offline).
- [id Tech's two-refresh floor in adaptive gameplay](../../../docs/reference/frame-rate.md#id-techs-two-refresh-floor-in-adaptive-gameplay).
- [Sub-region `nvnTextureWriteTexels` re-upload and residency storms](../../../docs/reference/frame-rate.md#sub-region-nvntexturewritetexels-re-upload-and-residency-storms).

## Open

- The game runs about 9 % slow with the profile's 90 Hz range at 60 pictures a second: its adaptive ticker takes one millisecond more of real time than it credits for every game frame ([Frame rate](#frame-rate)): [issue #3962](https://github.com/seedds/nxnative/issues/3962).
- The game's GPU timer reads 0.0 (the cause is not found), which leaves its dynamic resolution dead.
- Not run on the iPhone.
