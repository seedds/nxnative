# Mario Tennis Fever (`0400D4201C6EA000`)

A Switch 2 game: update v327680 (1.1.1) over the base game, SDK 20.5.17 built for the Switch 2 (`Ounce`), NVN2. Camelot's engine (`nxe`) on NintendoWare (G3d, Ui2d, Vfx, Atk), with Enlighten, Pia and NPLN. Modules `main` and `sdk`, plus one NRO that `main` decodes at run time. **Plays on the Mac** (M4 Pro): the title movie, the practice, the main menu, Adventure's opening story, and Free Play singles on Stadium Court (Grass) with real rallies, at 60 fps. No IPA has been built.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `mem_alias 0x500000000`, `mem_reserve 0x650000000` | [`game.tsv`](game.tsv) | `nninitStartup` asks `StandardAllocator` for 16 GB of address space, and this SDK keeps its 1 GB node area (no node-area cut matches it): with a 16 GB alias region `CentralHeap::Init` aborted (`sdk+0x13f698`) |
| `mem_stack 0x10000000`, `app_pool 0x240000000` | `game.tsv` | Splatoon Raiders' values, the Switch 2's 9 GB, not measured here |
| `sys_resource 0x2000000` | `game.tsv` | the NPDM declares 32 MB, so virtual address memory is on |
| `pad_layout full` | `game.tsv` | the game asks for most of the controller |

Render conditions, which the host evaluates for every game ([Conditional rendering evaluated at replay](../../../docs/reference/rendering.md#conditional-rendering-evaluated-at-replay); until 2026-11-12 the profile key `render_cond`): as the console does. Off, a rally looks the same and takes about 0.7 of 9.5 ms more GPU (one run each, with another job on the Mac) and logs a red line.

The NRO and the archive need no key: the NSP script captures one and `shader_split.py` reads the other (below).

## Files

- A dump folder (`base/`, `updates/327680/`): `build_ipa_from_nsp.py <folder> --platform mac` packs it with no keys. The display version `v327680` is a placeholder, as a dump has no control data.
- `main` has about 600 KB of code. It is a boot stub (`nxboot`): six threads unscramble and unpack the game's code, a 24.7 MB NRO, out of its data segment, and it loads that with `nn::ro` ([A game that decodes its code at run time](../../../docs/reference/services.md#a-game-that-decodes-its-code-at-run-time)). The NSP script captures it from a boot in about 2 s. Its SHA-256 is the one the RomFS's NRR registers ([NRR version 1](../../../docs/reference/services.md#nrr-version-1)). The stub obfuscates its strings and streams, but runs as it is: no game code is changed for this.
- The RomFS is `42` (7.6 GB, magic `CRA.`) and the NRR. `42` holds 8,671 files, listed only in the NRO: 5,474 sound, 164 WebM movies, the rest NARC containers of FRES, FSHA, BNTX, VFXB, SARC ([One scrambled archive indexed by the NRO](../../../docs/reference/shaders.md#one-scrambled-archive-indexed-by-the-nro)). `dm/gfx/tools/cra.py <42> <NRO> <folder>` writes them out.
- Movies: VP9 WebM with Vorbis, up to 2560x1440 at 60 fps; the title movie is 368 MB. The game reads them itself from the archive and feeds the SDK's extractor (`AppendMediaSourceData`).

## Shaders

- **Resolved: duplicate representative labels (2026-11-18, [issue #2924](https://github.com/seedds/nxnative/issues/2924#issuecomment-6950980547)).** A fresh macOS split of the registered v327680 dump and its captured `nro0.nro` changes 36 map rows from BNSH blocks at `0x176e000` and `0x1793000` (22 source labels, plus 14 rows with only a package index change). All 96 embedded occurrences reduce to 40 keys with byte-identical complete controls and code within each key. All 35,045 package records match the prior split byte for byte by key. Shader facts and both pair tables match the profile. A full Mac shader build and host rebuild on macOS 27.2.1 with Xcode 27.2 pass on chain `cf3be507e0eb`. The library stamp matches the refreshed profile. Gameplay and iPhone verification remain open for this refresh.

35,045 in `shader_map.tsv`: 26,096 from models (one FSHA each), 5,331 from `ssg_system`, 3,316 from effects, 138 from `shader/`, 124 from layouts, 40 in the NRO's data. All translate. A full build takes about an hour on an M4 Pro with another job running (not timed from an empty cache in one go). [`pso_manifest.tsv`](pso_manifest.tsv.gz) (1,351 lines) is one Mac session: boot, the movie, the menus, a match.

- **Resolved: `3032440e5027bbe5` (`shader/audience/audience_compute`).** Before [Indexed texture handles in NVN2 compute c0](../../../docs/reference/shaders.md#indexed-texture-handles-in-nvn2-compute-c0) (`174f1e92`), its workgroup-indexed array of 32 combined texture handles in NVN2 compute `c[0]` emitted `array<texture2d<float>, 32> cp_t2d_cb0_0` and failed reflection (`B binding cp_t2d_cb0_0 has no resolved slot number`), skipping the dispatch. `BindlessToArray` now remaps those indexed `c[0]` handles to canonical `c[2]` (`cp_t2d_cb2_0`, `tex_c2a` / `samp_c2a`), and all 78 compute shaders translate with zero undecoded bindings; `3032440e5027bbe5_b` built and loaded in the 2026-11-15 Mac build/prewarm. The kernel computes clamped non-transparent UV bounding boxes for up to 32 audience sprite textures into `cp_s0` and is unrelated to outdoor Adventure lighting or Trial Towers GPU hangs ([issue #1246](https://github.com/seedds/nxnative/issues/1246)).
- **Resolved: Donkey Kong fur GPU hangs (`e27206787bc56841`, `5c1269abdfe46d99`, [issue #1723](https://github.com/seedds/nxnative/issues/1723)).** Both shaders (and 120 other multi-discard pixel shaders in the title) tripped Apple's Metal 4 compiler bug on multi-branch early-return discards ([Multiple conditional discards with early returns on Metal 4](../../../docs/reference/shaders.md#multiple-conditional-discards-with-early-returns-on-metal-4)), causing black fur speckles and repeated M4 GPU lockups. Fixed generally by `discard_unify` in `dmsh_rewrite.py` (chain `ee3f55572aaa`, 0 hangs / 0 errors / clean fur across 8,100 frames on M4 Pro; M4 Max reporter retest open).

## Rendering

- The scene renders at 2048x1152 into a 2560x1440 window texture, and the game crops the window to that (`nvnWindowSetCrop`). `DM_NVN_SHOT` takes the whole texture, so shots have a black band on the right and bottom; the window does not.
- Deferred: albedo and normals, then lighting into R11G11B10F, the atmosphere over it, bloom, an ACES tonemap. The atmosphere's table is a 3D texture of 8x8x64, filled once per stage with one draw per plane through a geometry shader that picks the layer ([A passthrough geometry shader that writes the layer](../../../docs/reference/shaders.md#a-passthrough-geometry-shader-that-writes-the-layer): the blue wash).
- **Resolved: dark lighting flicker on dynamic-resolution switches ([issue #4058](https://github.com/seedds/nxnative/issues/4058)).** `lightprepass.narc` (24 fullscreen draws into the R11G11B10F HDR target) ends for compute dispatch `805b4332ea11578a_b` and is followed by `atmosphere.narc` (`3219a41b487f61ff_b`, `blend=0` fullscreen into the same HDR target) with no barrier between them. Whenever Atmosphere fell back from tile reads to a snapshot (frame 1 of each dynamic-resolution serial missing `fb_early_keyof`, or permanently with `DM_NVN_FB_TILE=0`), it reused `lightprepass`'s stale pre-lighting snapshot and erased direct lighting/shadows for that frame. Fixed generally by invalidating colour feedback snapshots when a writing pass closes or a direct colour write runs ([Color feedback snapshots invalidated when a writing pass closes](../../../docs/reference/rendering.md#color-feedback-snapshots-invalidated-when-a-writing-pass-closes)); verified on M4 Pro at `DM_DISPLAY_RES=2160` (0/96 dark frames on both default settings and `DM_NVN_FB_TILE=0`; reporter M3 8 GB retest open).
- Frame time in a rally, in a window of 300 frames, with another session's regression on the Mac: p50 16.6–17.2 ms, p95 about 18 ms, GPU p50 about 9 ms, p95 about 11 ms. A few single frames take 90–140 ms, not traced (open); a run after the prewarm list has not been compared.

## Driving it on the Mac

The work folder `0400D4201C6EA000-work` beside the dump has `run/boot.sh <log> <secs> [VAR=value…]`, `run/drive.py` (control lines, `wait S`, `snap NAME`), `run/tomatch.py <log>` (from a save, to the first serve of a Free Play match in about 100 s) and `run/rally.py`. With no save, A from 25 s goes through the movie into the practice, and Plus twice leaves it for the main menu. The stick moves the menus (`LDown`). A tosses and hits. The opponent and court are the menu's defaults or random.

## Open

- **Tessellated grass is not drawn.** `shader/grass` and `shader/sea_of_clouds` use hull and domain shaders (two each), which the host has no path for: `primitive type 14 not implemented` and `geometry draw cannot capture this pipeline` (tessellation with a geometry shader), and those draws are skipped. The court's own texture and stripes draw, so grass courts look flat; compared with nothing yet.
- Nothing past the first Adventure scenes and one Free Play match has been played: no other court, doubles, the online modes (no network on the host).
- Not checked: game speed against the console; the host's `IsRunningOnOunce` answers false.
- `linear texture storage is not in a memory pool (1024x1024 format 0x26)`, once in some runs, no effect seen.
- An IPA: the 20 GB alias region is over iOS's limit until this SDK gets a node-area cut ([An SDK 21 Switch 2 game with a 4.5 GB alias region](../../../docs/reference/memory.md#an-sdk-21-switch-2-game-with-a-45-gb-alias-region)).
- [Stack slots reused after `ro::Initialize`](../../../docs/reference/threads.md#a-threads-arguments-in-slots-its-starter-reuses-after-connecting-to-a-service) are held off by a modelled time, not an order.

## Found on this game

- [The split shader tables differ from a game profile's](../../../docs/reference/packing.md#the-split-shader-tables-differ-from-a-game-profiles).
- [A game that decodes its code at run time](../../../docs/reference/services.md#a-game-that-decodes-its-code-at-run-time) and [NRR version 1](../../../docs/reference/services.md#nrr-version-1).
- [The NRO capture takes the AppleDouble file for the captured module](../../../docs/reference/packing.md#the-nro-capture-takes-the-appledouble-file-for-the-captured-module): the build stopped after the capture boot on an exFAT drive.
- [One scrambled archive indexed by the NRO](../../../docs/reference/shaders.md#one-scrambled-archive-indexed-by-the-nro).
- [Shared font stand-ins sized for the game's font engines](../../../docs/reference/services.md#shared-font-stand-ins-sized-for-the-games-font-engines): a null pointer in `nn::font` at boot (resolved: the host's fonts load in the game's own 50 KB engine).
- [A thread's arguments in slots its starter reuses after connecting to a service](../../../docs/reference/threads.md#a-threads-arguments-in-slots-its-starter-reuses-after-connecting-to-a-service): a crash at boot about once in a dozen runs.
- [The submission-ready event counted as packets](../../../docs/reference/movies.md#the-submission-ready-event-counted-as-packets): black movies, then corrupt frames.
- [A passthrough geometry shader that writes the layer](../../../docs/reference/shaders.md#a-passthrough-geometry-shader-that-writes-the-layer): a blue wash over every 3D scene with atmosphere.
- [Null vertex buffers bound past stream 15](../../../docs/reference/rendering.md#null-vertex-buffers-bound-past-stream-15).
- [One libvpx setup for both decoder paths](../../../docs/reference/movies.md#one-libvpx-setup-for-both-decoder-paths): chopped sound in the opening movie, gone before the decoder had its own thread and not run since; one or two short gaps near its start are open.
- [Multiple conditional discards with early returns on Metal 4](../../../docs/reference/shaders.md#multiple-conditional-discards-with-early-returns-on-metal-4): GPU hangs and black fur speckles with Donkey Kong (`e27206787bc56841`, `5c1269abdfe46d99`; resolved by `discard_unify`).
- [Color feedback snapshots invalidated when a writing pass closes](../../../docs/reference/rendering.md#color-feedback-snapshots-invalidated-when-a-writing-pass-closes): intermittent dark frames on dynamic-resolution switches (and permanently dark outdoor scenes with `DM_NVN_FB_TILE=0`) when `atmosphere.narc` (`3219a41b487f61ff_b`) reused `lightprepass.narc`'s pre-lighting HDR snapshot without an intervening barrier ([issue #4058](https://github.com/seedds/nxnative/issues/4058)).
- [Local wireless (`nn::ldn`) over `DM_NETWORK=lan`](../../../docs/reference/services.md#local-wireless-nnldn-over-dm_networklan): null service dereference in `nn::ldn::SetProtocol(4)` (`sdk+0x6a492c`) on entering Local Play (entering Local Play, scanning, creating a room, and leaving verified on Mac in [PR #4192](https://github.com/seedds/nxnative/pull/4192); two-device join and match play pending).
