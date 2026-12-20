# Pokémon Pokopia (`0400A3A01EE4C000`)

Both Switch 2 updates use SDK 20.5.25 (`Ounce`). Koei Tecmo's KTGL engine on NVN2, modules `main`, `subsdk0` (WebM movies) and `sdk`. **Plays on the Mac.**

- **3.0.0 (v720896)** reached the walking tutorial from a fresh save on an M4 Pro (macOS 27.2.1, Xcode 27.2, `--platform mac --seen-shaders`). The host reported both add-ons and the game offered nine languages. With the expanded shader list, a second fresh run through character selection and the cave reached the walking prompt without a shader load failure or GPU error. Standing there, three 300-frame samples ran at 59.0–59.6 fps (median frame times 16.72–16.89 ms). Later areas, DLC unlocks and iOS remain untested on 3.0.0.
- **2.0.1 (v655360)** reached the opening, the character choice and the first area's tutorial at about 60 fps, including 31 minutes of the user's playtest with no GPU error and no crash. A save from an earlier run loads and continues. No IPA has been built.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `mem_reserve 0x270000000`, `app_pool 0x240000000` | [`game.tsv`](game.tsv) | Donkey Kong Bananza's 9 GB layout, not measured here. The NPDM declares no system resource |
| `mem_used 0x5600000` | `game.tsv` | the rewritten modules take 82 MB, more than the default 64 MB that `SetHeapSize` checks the game's request against |
| `pad_layout full` | `game.tsv` | |
| `depth_mode zero` | `game.tsv` | the game sets near = 0 (the log's `depth mode` line). Without the key the pipeline archive made offline holds the other entry point, and the host refuses it |

## Files

- A dump folder whose `updates/<version>/` holds the whole RomFS; [`pack_dump.py`](../../../scripts/pack_dump.py) packs it without a base RomFS. RomFS: the newer RDB (as ROMANCE OF THE THREE KINGDOMS 8 REMAKE's) under `motor_asset_re/KIDS_PLATFORM_OUNCE`, and a `LD_C0_R.BIN` / `LI_C0_R.IDX` LINKDATA pair.
- The 3.0.0 NUP (v720896) contains the complete update and two add-ons (indices 1 and 2). The packer extracts both automatically.
- The earlier v655360 NUP lists no DLC. The separate package `0400A3A01EE4D001` (index 1) has one empty `placeholder.txt` in its RomFS. Extract it with `nx_extract <prod.keys> --aoc <DLC NSP> <DLC folder>/1.img 0400a3a01ee4d001 --romfs-image`, then pass `--aoc-dir <DLC folder>` when building from the NUP. On the reporter's Apple silicon MacBook Air (macOS 27, v655360), the host reported one add-on and the game unlocked the content already in the update's RomFS. [PR #2905](https://github.com/seedds/nxnative/pull/2905)
- The 3.0.0 files contain 131,505 shader keys. Compared with v655360, 92 are new and 13 are gone. Of the 92, 16 appear in 21 recorded render pipelines in [`pso_manifest.tsv.gz`](pso_manifest.tsv.gz). The first Mac run requested another 105 keys through the walking tutorial, 31 of them during prewarm alone. [`shader_seen.tsv`](shader_seen.tsv) keeps the older keys and adds all 121. A fresh `--seen-shaders` build selects 8,285 of the 8,297 listed keys for 3.0.0.
- The v655360 build had 131,426 shaders in `shader_map.tsv` ([KTGL on NVN2](../../../docs/reference/shaders.md#ktgl-on-nvn2-switch-2-glslc-outputs-and-ld_--li_-linkdata)). The Mac playtest's library held only the 8,157 that its runs asked for (with their pixel shaders); the v655360 list grew to 8,176 (adding 5 first-area world and Pokedex shaders from [PR #3171](https://github.com/seedds/nxnative/pull/3171) and 14 more from longer update 2.0.1 desktop runs in [PR #1892](https://github.com/seedds/nxnative/pull/1892)); the NSP script's `--seen-shaders` builds those alone ([Building selected Mac shaders](../../../docs/development.md#building-selected-mac-shaders)). Such a library has no stamp and no `c1_full.tsv`, and each start logs that in red. On chain `20b9b1c2e4e4` an M4 Pro with other jobs running took 18 minutes for the 8,158 shaders of the list and the last logs (Metal's compile cache held nearly all of its libraries: 113 compiled), or 16 minutes with all of them cached, then about 5 minutes for the 7.9 GB Mac app. That app boots to walking at about 16.7 ms a frame with no GPU error and no shader reported missing, and later areas are untested on it. A full v655360 build covers all 131,426 shaders in an estimated 2.5 hours on an M4 Pro (from 1,001 shaders; no full build has run) since [the builder stopped keeping the 4.4 GB of packages in memory](../../../docs/reference/shaders.md#a-shader-build-that-keeps-its-packages-in-memory-runs-one-worker-at-a-time) and [its compiles stopped instantiating Metal's texture classes again](../../../docs/reference/shaders.md#each-metal-compile-instantiates-metals-texture-classes-again) and [its Python stopped limiting it](../../../docs/reference/shaders.md#rewrites-that-try-every-character-of-a-large-source) (before all of these, players saw about one shader a second and ETAs of 20 to 200 hours: GitHub issue #1036). The map's 105,534 pixel shaders each have `_ba` and `_bl` libraries, 57% of its compiles before those whose MSL matches another's, while the runs on the 8,157-shader library opened none of them (file access times; 7,985 of its 8,157 `_b` libraries were opened). Those runs only reached the first area (open).
- The original v655360 playtest had no prewarm seed list, which the host logged in red. No draw waited on it. The profile now ships the compressed list above. The iOS packager now accepts the missing list, as the host does. A complete IPA build and the reported repeated shader compilation remain unverified.

## Shaders

- Resolved: `cc679c7b4d3e703c` did not translate (`LDC with a bindless bank or an address mode`): an indexed read of c1 with the bank in the address register, found on Hyrule Warriors: Age of Imprisonment, which ships the same shader ([LDC with the bank in its address register](../../../docs/reference/shaders.md#ldc-with-the-bank-in-its-address-register-is)); all 8,158 shaders of the playtest library now translate, and the walk below logged no shader failing to load. The census also lists f55 three times, two more of that LDC and 16 BRX with no target: whether they are the forms since translated ([Barrier moves around warp shuffles](../../../docs/reference/shaders.md#barrier-moves-around-warp-shuffles)) is not checked (open).
- A `3D binding fallback` line fires once at about frame 2100: a 2D 8x8 texture in a 3D slot. The shader is not identified (open).

## Rendering

- Frames take about 16.7 ms. A cold file cache, as after a reboot, keeps the game on the loading icon for over a minute, and a clean run there says nothing: check that `[nvn] frame N: … calls` reached about 3,500.
- The lit HDR target is RG11B10, exposure a 2x1 RGBA32F image, tone map `075fd7285c64b798` with a 32³ LUT, final `ed5f4c6386ca621d`, the luminance histogram compute `2118ab534fac88c6`.
- `texraw` pads rows: an RG11B10 dump has a 16-byte stride with 4-byte pixels at the head of each row. It returns one slice of a 3D texture, and serials shift between runs.

## Driving it on the Mac

The first boot shows the language list: `A`, `LUp`, `A` picks English. The character choice takes `LLeft` before `A`. From a warm cache, `A A LLeft A A Plus` reaches walking in about 300 s. On later boots, `A` at the title screen a few times continues the save and reaches walking in about 110 s. The work folder has `run/boot.sh`, `run/hdrive.sh` (no window, timed control lines) and `run/spam.sh`. The packed app takes about a minute to reach the language list (14 s of it the prepare step on a second start), so the fixed times in `run/spam.sh` miss it: press the keys once the list shows.

## Open

- The picture has not been compared with a Switch 2. The user's playtest found it fine. Sunlit ground matches published iPhone shots of the game. Shaded ground and walls are lavender. The player carries fine contour lines, already present in colour target 5435, which may be the material. In some moving shots far blocks showed through near ones; this has not been rechecked since the fixes below.
- Only the first area has been tested on either build. A new save written through the game has not been checked: the 31-minute playtest wrote none.
- The pipeline archive saved nothing on the walk from the language list to the first area, on the partial library: archive lookups found 0 and found none 655 times, and 216 bases were compiled, though the host's probe found the archive's bases. The draws' pairs seem not to be those of `shader_pairs.tsv`, which come from BNSH variations. Whether a full library differs is not checked.
- An IPA has not been built. A full iOS shader build would be needed first.

## Found on this game

- [Control data at the root of a NUP package](../../../docs/reference/packing.md#a-nup-loses-the-version-and-languages-in-its-controlnacp) supplies the update's display version and nine languages (resolved).
- [Separate DLC for a NUP](../../../docs/reference/packing.md#separate-dlc-for-a-nup): the build omitted the marker add-on (resolved).
- [An iOS build stops when the profile has no prewarm seed list](../../../docs/reference/packing.md#an-ios-build-stops-when-the-profile-has-no-prewarm-seed-list): the framework packaging step required an optional recorded list (resolved).

- [One compile for a pixel shader's side entry points](../../../docs/reference/shaders.md#one-compile-for-a-pixel-shaders-side-entry-points): 57% of the map's compiles were `_ba` and `_bl` libraries; a cold build of 1,021 shaders now takes 48% of the CPU on the Mac's flags and 47% on the iPhone's.
- [KTGL on NVN2: Switch 2 GLSLC outputs and LD_ / LI_ LINKDATA](../../../docs/reference/shaders.md#ktgl-on-nvn2-switch-2-glslc-outputs-and-ld_--li_-linkdata): the split found almost none of its shaders.
- [HADD2 and HMUL2 with an immediate](../../../docs/reference/shaders.md#hadd2-and-hmul2-with-an-immediate): the GPU hang and 88 ms frames.
- [Scaled shared memory addresses](../../../docs/reference/shaders.md#scaled-shared-memory-addresses): stride 3 in use, on accesses of every size.
- [HFMA2 .H0_NH1](../../../docs/reference/shaders.md#hfma2-h0_nh1).
- [Ampere instructions new in Pokémon Pokopia](../../../docs/reference/shaders.md#ampere-instructions-new-in-pokémon-pokopia).
- [A shader build that keeps its packages in memory runs one worker at a time](../../../docs/reference/shaders.md#a-shader-build-that-keeps-its-packages-in-memory-runs-one-worker-at-a-time): the full build at one or two shaders a second (resolved).
- [Each Metal compile instantiates Metal's texture classes again](../../../docs/reference/shaders.md#each-metal-compile-instantiates-metals-texture-classes-again): the full build's remaining hours.
- [Rewrites that try every character of a large source](../../../docs/reference/shaders.md#rewrites-that-try-every-character-of-a-large-source): the builder's Python limited the full build at about 0.12 s a shader, 0.05 s after.
- [A library that depends on its source's file name](../../../docs/reference/shaders.md#a-library-that-depends-on-its-sources-file-name): two `_bl` files differed between cold builds of the same code.
- [Integer buffer textures read through float slots](../../../docs/reference/rendering.md#integer-buffer-textures-read-through-float-slots).
- [The Joy-Con mouse pointer](../../../docs/reference/services.md#the-joy-con-mouse-pointer) and [GameShare guest displays](../../../docs/reference/services.md#gameshare-guest-displays): boot aborts.
- [Block-compressed storage the CPU wrote before first use](../../../docs/reference/nvn-objects.md#block-compressed-storage-the-cpu-wrote-before-first-use): its `IMAGE` BC1 / BC7 icons showed other items' pictures once their storage was reused (resolved).
- [VOTEU writes the uniform predicate](../../../docs/reference/shaders.md#voteu-writes-the-uniform-predicate): 471 of its shaders change; in the first area only the full-screen `075fd7285c64b798` draws, its votes all false, so the picture is unchanged there.
- [Local album screenshot saving](../../../docs/reference/services.md#local-album-screenshot-saving): in-game camera exports via `nn::album::SaveScreenshot` (1920×1080 RGBA8888, GitHub issue #3211).
- [Whole-pool promotion kept prior chunks resident and doubled GPU memory](../../../docs/reference/memory.md#whole-pool-promotion-kept-prior-chunks-resident-and-doubled-gpu-memory): destroying glowing ground on an 8 GB iPhone promoted its 3,500 MB pool while retaining 75–80 prior chunks (2.4–2.6 GB), exceeding the 5,461 MB working set (GitHub issue #3693; immediate freeze confirmed resolved in #3395 and #4250).
- [Indirect indexed draw promoted a multi-GB chunked pool and exhausted wired RAM](../../../docs/reference/memory.md#indirect-indexed-draw-promoted-a-multi-gb-chunked-pool-and-exhausted-wired-ram): even after retiring the 84 prior chunks, `DrawElementsIndirect` promoted the 3,500 MB pool whole on terrain destruction, wiring +1,858 MB (`wired 3,859 → 5,717 MB` of 7,672 MB) and driving an 8 GB iPhone into critical memory pressure and jetsam within a minute (GitHub issue #4250; iPhone retest pending).
- [Depth sampled in the pass that writes it](../../../docs/reference/rendering.md#depth-sampled-in-the-pass-that-writes-it): interleaved depth-writing and read-only depth-sampling soft-particle draws across `0x3` ordering barriers split the 1920×1080 HDR+depth pass repeatedly (GitHub issue #3394; water-fountain FPS drop confirmed resolved on M1 Pro in `3b1e6820`).
- [Float colours rounded into normalized targets as NVIDIA's colour unit does](../../../docs/reference/rendering.md#float-colours-rounded-into-normalized-targets-as-nvidias-colour-unit-does): specializing `dm_bz_fc` and `dm_rop_fc` per pipeline eliminates dead `dm_bz`/`dm_f32_to_f16`/unrounded-output code in 5-MRT G-buffer fragment shaders (-32.4% fragment `__text` offline on `applegpu_g13s`, -31.1% on `applegpu_g16s`; live M4 Pro outdoor GPU p50 7.82 → 7.45 ms mean, matching Nov 11's 7.36 ms; GitHub issue #3394, M1 Pro retest pending).
