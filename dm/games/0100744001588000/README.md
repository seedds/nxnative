# Cars 3: Driven to Win (`0100744001588000`)

Switch update 1.0.2 (`v131072`) over the base game (`v0`). Avalanche Software's
Octane engine with Wwise audio and Bink video on Nintendo SDK 1.6.0. NVN lives
in `subsdk1`. The host loads `main`, `subsdk0` (`nn::sf`), `subsdk1` (NVN),
`subsdk2` (`libcurl`), and `sdk`.

## What it needs

- [The profile](game.tsv) uses the older 4 GiB non-VAM guest layout (`sys_resource 0x0`); startup requests a 3.14 GiB heap within its 3.25 GiB heap region.
- The game selects upper-left window origin and zero-to-one depth (`near=0`) at device setup. No game-specific code patches (`patches.py`) are required.

## Shaders

The RomFS holds 5,069 files (4.56 GB), including 4,576 Avalanche Octane indexed
ZIP archives (`PK\xff\xff` header table ahead of a standard ZIP stream). Shaders
live inside `/assets/shaders/shaders.zip` (base, 1,211 programs: 607 vertex,
600 pixel, 4 compute; control length `0x7d1`) and
`/update/assets/shaders/shaders.zip` (1.0.2, 1,218 programs: 608 vertex, 606
pixel, 4 compute; control length `0x838`), each member stored as
`{u64 control_size, control, code}` and indexed by `shaderPrograms.list`.
`shader_split.py` splits all 2,428 distinct shaders in 3 s; all 2,428 translate
and compile for Mac with zero failures.

## Found on this game

- [Avalanche Octane indexed ZIP shader archives (`shaders.zip`)](../../../docs/reference/shaders.md#avalanche-octane-indexed-zip-shader-archives-shaderszip): indexed ZIP archives and `{u64 ctl_len, control, code}` shader members in `shader_split.py`.
- [`nvnCommandBufferFenceSync` and `nvnCommandBufferWaitSync` belong in control memory](../../../docs/reference/nvn-objects.md#nvncommandbufferfencesync-and-nvncommandbufferwaitsync-belong-in-control-memory): the game's `OUT_OF_COMMAND_MEMORY` callback (`main+0x555f8`) calls `nvnCommandBufferFenceSync` on the overflowing command buffer before adding new command memory; recording sync tokens as `CTL_SYNC` control entries prevents infinite recursion and matches real NVN (`subsdk1` `0x7c3ec` / `0x7c668`).
- [Large `nvnCommandBufferUpdateUniformBuffer` calls split to `MIN_COMMAND_SIZE`](../../../docs/reference/nvn-objects.md#large-nvncommandbufferupdateuniformbuffer-calls-split-to-min_command_size): splitting overflowing uniform updates to at most `512` B per `cmd_alloc` matches Tegra NVN inline pushbuffer semantics so the game's 32 MB ring wraps cleanly instead of leaking host-lent segments.
- [Short-bound uniform buffer padding reading stale pre-blit memory](../../../docs/reference/rendering.md#short-bound-uniform-buffer-padding-reading-stale-pre-blit-memory): compute skinning shaders `7c68281c982d5bfe_b` and `ee4103d9e19c1bac_b` read bone matrices from a short-bound `cp_c7` updated by non-deferred `OP_UPDATE_UB` (issue #4510).

## Mac smoke test

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac`
and run its printed command. On first boot, press A on the language screen
(English), skip the intro logos with A / Plus, and let **Thomasville
Flashback** load into the opening race. Hold ZR to accelerate and steer with the
left stick.

On an Apple M4 Pro (`Mac16,7`, macOS 27.3, Xcode 27.2 / Metal 32023.928), a
fresh save rendered the language selector, Warner Bros. Games and Disney/Pixar
Bink intros, the Joy-Con notice screen, the Thomasville Flashback loading screen,
intro cutscene, and active 3D racing at 1600×900 with crisp shadows, foliage,
reflections, motion blur, and boost effects. Wwise opened 6-channel AudioOut
(downmixed to stereo) with 0 underruns across 14,000 callbacks in the 65 s race
test. Resident memory stabilized at ~4.0 GB (GPU allocated 845–941 MB) with zero
host-lent command segments.

The SDK 1.6.0 NVN loader probes `nvnDeviceWaitForError` (`main+0x1015bc9`) once
during startup; the host returns NULL and logs the single lookup, matching
[Overcooked! Special Edition](../01009B900401E000/README.md).

## Frame rate

The profile defaults to 60 fps (`present_interval display`, `fps_target 60`).
The game sets present interval 2 (30 fps stock), but simulation, dialogue
subtitles, cutscenes, and racing run delta-timed at normal 1x speed when paced
at 60 Hz (verified by wall-clock screenshots at 10 s, 16 s, and 25 s after the
intros at both 30 fps and 60 fps). Players can select 30 fps in the launcher or
with `DM_FPS_TARGET=30`.

Measured on Apple M4 Pro (`Mac16,7`, macOS 27.3) during Thomasville Flashback
racing at 1600×900 (steady-state 300-frame windows):

| Target | Host FPS | Frame time p50 | Frame time p95 | Submit+present p50 | GPU time p50 |
|---|---:|---:|---:|---:|---:|
| Stock 30 fps | 30.0 | 33.33 ms | 33.39–33.46 ms | 2.53–2.75 ms | 8.49–8.89 ms |
| Profile 60 fps | 60.0 | 16.66–16.67 ms | 16.72–16.75 ms | 2.35–2.68 ms | 7.37–9.29 ms |

## Open

- Longer races, additional tracks, split-screen multiplayer, and menu progression beyond Thomasville Flashback.
- Final Mac app and iPhone/iPad IPA builds and on-device iOS gameplay testing (skipped for this Mac bring-up).
- Standalone base version (`v0`) untested directly (its shaders are included in the split).
