# Alan Wake Remastered (`0100623017A58000`)

Base game 1.0.0 (`v0`), NintendoSDK 13.3.0, NVN. Remedy's in-house engine for NX64, with Havok physics and FMOD audio. Modules `main` (`e3d4c44d41e65899946655ca9f1a83f3`) and `sdk` (`2bf3519216f5b9d3e8ce26863c2e98b6`); the RomFS holds 405 files (15.5 GB).

**Mac gameplay tested, 2026-12-08 (headless):** on a MacBook Pro (Apple M5 Max, 36 GB) with macOS 27.0.1 (26A434), the game reached the title screen and Chapter 1 — the difficulty screen, the opening cinematics and the road scene — at 30.0 fps, the game's own present interval 2 on a 60 Hz display. The run logged 0 shader misses and 0 failed render pipelines, and the game committed a chapter-1 checkpoint (`savegame.aws`, `gameworld:level_01`).

## Shaders

The programs are 75 `RFX ` version 9 `.shaderbin` files under `/shaders/build/switch` in the RomFS (238,313,154 B); `main` holds none. No table indexes the records, so `shader_split.py`'s `rfx_shaders` walks the control-section marker and accepts a candidate only when its length, code link and both code magics agree. The split reads 48,950 records into 2,273 distinct shaders (609 vertex, 1,660 pixel, 4 compute) with 0 unread files, and keeps 3,803 vertex/pixel pairs from the record order. All 2,273 translated and compiled on the Mac (`shaders 2273: ok 2273`), and the 3,803 pairs built as pipeline bases with 0 failures. The container is described in [Remedy RFX v9 shader containers](../../../docs/reference/shaders.md#remedy-rfx-v9-shader-containers).

## Memory

`mem_reserve 0x100000000`, `mem_alias 0x10000000` and `mem_stack 0x10000000` give a 4 GiB block with a 256 MiB alias region and 256 MiB of stacks; `app_pool 0xCD500000` is the hardware application pool. The NPDM declares no system resource (`sys_resource 0x0`), so `IsVirtualAddressMemoryEnabled` is false and the Mac runs no heap check. These are the survey's values, and they carried the Mac build through `nnMain`, the title screen and Chapter 1; no heap request was measured to confirm them from below.

## Rebuild

Build with `scripts/build_ipa_from_nsp.py <NSP folder> -k <prod.keys> --platform mac` (or `--platform mac-app`); it rewrites the modules, runs the split into the working profile and builds the shader libraries and the host. The split alone, over an extracted `v0`:

```
DM_GAME=0100623017A58000 python3 dm/gfx/tools/shader_split.py \
  --json-paths '["v0/RomFS.img"]' '["v0/ExeFS/main"]' \
  <out>/pkg <out>/tables/shader_map.tsv <out>/tables/shader_facts.tsv \
  <out>/tables/shader_pairs.tsv <out>/tables/pso_pairs.tsv
```

The generated tables belong in the working profile (`<id>_build/profile/<id>/`), not in `dm/games/`.

## Open

- Chapter 1 is the whole tested route: later chapters and the iPhone are untested.
- The 3,803 vertex/pixel pairs come from each file's record order (a vertex record followed directly by a pixel record). The Mac build made all 3,803 bases, but only this route's passes were drawn.
- The memory keys are the survey's values that carried this build, not a measured heap request: with `sys_resource 0x0` no heap check runs, so the boot proves they work, not that they are minimal.
- No frame-rate work: 30 fps is the game's own present interval, and the profile carries no frame-rate patch.
