# fsbench: one translated shader, timed alone

fsbench times a translated fragment or compute shader and variants of its source, one at a time, on a single full-screen draw or compute dispatch. It reports the GPU time of each library, checks each variant's output against the first, and prints Apple's compiler statistics. It runs offline, with no game: a scene file describes the draw or dispatch.

Use it to measure what a translation choice costs in one hot shader before changing the chain, then confirm the result in game ([GPU measurement](../../../../docs/development.md#gpu-measurement)).

## Commands

```bash
python3 dm/gfx/tools/fsbench/fsbench.py tool [--bin <path>]                 # build the fsbench binary (default: beside this file; FSBENCH_BIN)
python3 dm/gfx/tools/fsbench/fsbench.py fetch <image> <key> <dir>          # <key>_b.metal / .json / .metallib from a build's shader image
python3 dm/gfx/tools/fsbench/fsbench.py scene --log game.log --frame F --pass P --key K --json K_b.json --msl K_b.metal --cb DIR [--draw N] [--fill rich|zero] [--lights N] --out scene.json
python3 dm/gfx/tools/fsbench/fsbench.py synth --key K --json K_b.json --msl K_b.metal [--cb DIR] [--fill rich|zero] [--w W] [--h H] --out scene.json
python3 dm/gfx/tools/fsbench/fsbench.py cscene --log game.log --frame F --key K --json K_b.json --msl K_b.metal [--cb DIR] [--groups AxBxC] [--draw N] [--fill rich|zero] --out scene.json
python3 dm/gfx/tools/fsbench/fsbench.py variants <base.metal> <dir> [name...]   # source variants (VARIANTS in fsbench.py), "+" combines
python3 dm/gfx/tools/fsbench/fsbench.py compile <in.metal> <out.metallib> [extra...]   # the chain's Metal flags (dmsh_chain.MAC_METAL)
fsbench stats <lib.metallib> [fn] [colour MTLPixelFormat] [--msl <file>]   # registers, spill, instruction mix of the fragment stage; its interpolants come from
                                                                           # <lib>.metal beside the library or --msl, and stats stops without one
fsbench vstats <lib.metallib> [fn]                                         # a vertex function's statistics beside a null fragment (every stage printed)
fsbench cstats <lib.metallib> [fn]                                         # a compute kernel's statistics, threadgroup memory, threads a threadgroup
fsbench mstats <mesh lib> <fragment lib> [object lib]                      # a mesh pipeline's statistics (every stage Metal reports)
fsbench run <scene.json> <out dir> <lib[@whole4|@spec]>…                   # time of each fragment library; output of each against the first
fsbench crun <scene.json> <out dir> <lib[@t<N>]>…                          # time of each compute library; written resources against the first
```

`stats`, `vstats`, `cstats`, `mstats`, `run` and `crun` specialize a library's function constants (with none set unless `FSBENCH_FC` is given): libraries that declare function constants (such as `dm_border_off`) refuse a plain function without specialization.

### Pipeline arm suffixes

- `run` accepts `<lib.metallib>@whole4` (compile the render pipeline whole through `MTL4Compiler`) and `<lib.metallib>@spec` (compile an unspecialized Metal 4 base pipeline and specialize it to the scene's attachment formats with blending off and all channels written). A plain `<lib.metallib>` builds a Metal 3 pipeline.
- `crun` accepts `<lib.metallib>@t<N>` to build the compute pipeline with `maxTotalThreadsPerThreadgroup = N`, constraining register allocation to fit `N` threads per threadgroup.

### Output comparison and timing

`run` prints one `output` line for the first library and a `diff` line for each of the others: bit-exact, or the share of pixels that differ and by how much. It ends with a `time` table: the median ms of a pass with its IQR, the net ms after subtracting a null shader, and the change against the first library. The output images (`.png`, `.diff.png`) and float dumps (`.rgba32f`) go to the out dir.

`run` pairs the fragment shader with a synthetic trivial full-screen vertex stage generated from its `main0_in` interpolants, so timings measure fragment cost under that synthetic VS rather than the game's vertex stage. Any `user(locnN)` mismatch between the generated VS and the compiled fragment library fails pipeline creation.

`crun` compares each written buffer or storage image in place, and where words differ, also as a multiset of 32-bit words. Some kernels differ from themselves between dispatches (atomic appends in scheduling order, or racing writes), so judge a variant against the first library run against a copy of itself.

### Environment variables

- `FSBENCH_BIN`: default output path for `fsbench.py tool` (otherwise `dm/gfx/tools/fsbench/fsbench`).
- `FSBENCH_R`: timing rounds (default `40`).
- `FSBENCH_P`: passes or dispatches per command buffer (default `20`).
- `FSBENCH_FC="216=1,208=0"`: comma-separated `index=0|1` boolean function constants applied when specializing every function (for example `216=1` sets `dm_border_off`).
- `FSBENCH_ARCHIVE=<path>`: serialize every pipeline built by `stats`, `vstats`, `cstats` or `run` into a Metal binary archive for offline disassembly.
- `FSBENCH_DIRECT=<file>`: in `run`, lines of `<arg id> tex|samp <slot>` also bind those textures or samplers to direct fragment slots (`setFragmentTexture` / `setFragmentSamplerState`) alongside the argument buffer.
- `FSBENCH_STATS4=1`: in `run`, probe Metal 4 pipeline objects for `performanceStatistics` and log available statistics methods.
- `FSBENCH_STATSKEYS=1`: in `cstats` / `mstats`, print the top-level keys of `performanceStatistics`.
- `FSBENCH_DIFFMAP=<file>`: in `crun`, append every differing 32-bit output word as `<library>\t<resource>\t<word>\t<reference>\t<value>`.
- `FSBENCH_ABDUMP=1`: in `run`, print argument-buffer slots where `MTLArgumentEncoder` differs from the host's 8-byte-per-id raw layout.
- `FSBENCH_RAWAB=1`: in `run`, overwrite the argument buffer with the host's raw 8-byte-per-id layout (`gpuAddress` / `gpuResourceID`).
- `FSBENCH_CAPTURE=<path>.gputrace`: in `run`, write a Metal GPU trace of one draw per library for Xcode's shader profiler (requires `MTL_CAPTURE_ENABLED=1`).
- `FSBENCH_PERFSTATE=<n>`: in `run`, request a GPU performance state assertion (requires an entitlement).
- `FSBENCH_REMARKS=1`: print compiler remarks in `stats` and `cstats`.

## Inputs from a run

A dumped draw or dispatch scene (`scene` / `cscene`) needs:
- `DM_NVN_PASSDUMP=<frame>` with `DM_NVN_PASSDUMP_ALL=1`, which records the draw's `K`, `B` and `d` lines (or a compute dispatch's `K`, `B`, `W` and `X`/`g` lines) and the pass's `P` lines.
- `DM_NVN_CBDUMP=<dir>`, which saves uniform blocks. `DM_NVN_CBDUMP_KEY=<key>` limits the dump to one shader.

For `scene`, a uniform block that was not dumped falls back to the same slot of another dumped draw of the pass, or failing that of the frame, and `scene` prints which file it used. For shaders with no dumped draw, `synth` builds a synthetic fragment scene directly from reflection JSON and MSL (`--fill zero` zeros storage buffers and undumped uniform blocks so data-driven loops terminate). Game data (logs, dumps, scenes, shader sources) stays in the game's work folder, never in this repository.

## The scene file

`scene.json` is written by `fsbench.py scene`, `synth` or `cscene`. It can also be written by hand.

| field | meaning |
|---|---|
| `kind` | omitted for fragment scenes; `"compute"` for compute scenes |
| `key`, `frame`, `pass`, `draw` | where the draw or dispatch came from (information only) |
| `w`, `h` | render target size (fragment) |
| `color` | colour attachments' `MTLPixelFormat` values (fragment) |
| `groups`, `tg` | dispatch threadgroup grid and threadgroup size (compute) |
| `msl`, `fn` | shader source path and entry point (`main0`) |
| `fill` | `rich` (textures and synthetic buffers filled with finite non-zero values), `zero`, `synthetic` or `synthetic-zero` |
| `lights` | optional: when `--lights N` is passed to `scene` with `--fill rich`, fills storage buffers `reg 0..3` with a synthetic clustered-lighting preset (`N` lights per cell, 96-byte records, float vectors, bindless handles); `0` when unused |
| `vary` | optional (fragment): how each interpolant varies over the screen (the generated vertex function makes them linear in screen position) |
| `args` | one entry for each argument-buffer slot, by its `id` |

Each `args` entry has an `id` (the `[[id(n)]]` of `spvDescriptorSet0`) and a `kind`:

| kind | fields |
|---|---|
| `buffer` | `size`, and optionally `file` (raw bytes, such as a uniform dump), `hex`, `fill` (`random` / `zero`), `words`, `floats`, and `out` (compute: compare after dispatch) |
| `tex` | `type` (`2d`, `2da`, `cube`, `cubea`, `3d`; taken from the shader's declaration; for `cubea`, `d` counts layers, 6 per cube), `fmt` (`MTLPixelFormat`), `w`, `h`, `d` (depth or layers), `mips`, and optionally `write`/`out` (compute storage image). Contents are random: finite values for float/depth formats, valid void-extent blocks for ASTC, random bits otherwise |
| `samp` | `min`, `mag` (linear or not), `mip` (0 none, 1 nearest, 2 linear), `wrap` (three of: 0 repeat, 1 mirrored repeat, 2 clamp to edge, 3 clamp to border, 4 mirror clamp to edge), `aniso`, `lodmin`, `lodmax`, `cmp` (optional: `MTLCompareFunction` for `sample_compare` / `gather_compare`) |
| `texpool`, `samppool` | `n` entries of one `tex` or `samp`, laid out as the host's bindless pools (`{uint n; ulong seen; T e[n + 1]}`) |

## Reading the numbers

- Time comes from the GPU's own clock, after warm-up rounds. Compare variants within one `run` or `crun`, where they share the scene and the clock, rather than across runs.
- The ratio between variants carries over to the game better than the absolute time. A scene's random textures can send a shader down a cheaper path than the game's: one that discards or returns early on sky depth runs much faster on random depth.
- A variant that is not bit-exact changes behaviour. Read its `diff` line before taking its time.
