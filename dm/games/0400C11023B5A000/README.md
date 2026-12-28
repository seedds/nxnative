# Indiana Jones and the Great Circle (`0400C11023B5A000`)

A Switch 2 game: base `v0` (`1.0.3`), SDK `21.4.2` built for the Switch 2 (`Ounce`), NVN2. MachineGames' Motor (`id Tech 7+`) engine with Wwise, Havok, DLSS, and hardware ray-traced global illumination (`NintendoSDK_Raytracing`). Modules `main` and `sdk`; `subsdk0` (`NintendoSDK_Raytracing`), `subsdk1` (C / libc), and `subsdk2` (`NintendoSDK_DLSS`) are not loaded. It boots and runs on the Mac development host through initial setup, the real-time 3D Main Menu, and live 3D Peru jungle gameplay with RTGI, shadows, volumetric lighting, and MetalFX temporal upscaling. Final Mac `.app` / iOS `.ipa` bundles and iPhone/iPad runs have not been validated.

## What it needs

| Setting | Where | Why |
|---|---|---|
| `mem_reserve 0x140000000`, `mem_alias 0x118000000`, `mem_stack 0x10000000`, `app_pool 0x240000000` | [`game.tsv`](game.tsv) | Switch 2 9 GB pool; `main` maps virtual address memory itself (Mac uses the 128 GB Switch 2 virtual reservation; guest alias regions reach +21.31 GB) |
| `sys_resource 0x1000000` | `game.tsv` | the NPDM declares 16 MB of system resource, enabling virtual address memory |
| `modules main sdk` | `game.tsv` | `main` takes nothing from `subsdk0`–`subsdk2` that the host does not supply |
| `romfs_marker base/gameresources_kiwi_20.streamdb`, `zip_store .bin:.bk2:.pack:.resources:.streamdb:.metallib` | `game.tsv` | RomFS holds 400 IDCL v13 `.resources` / `.pack` archives and 21 `.streamdb` files |
| `shader_groups /base/=base` | `game.tsv` | shaders live in [id Tech IDCL v13 shader archives](../../../docs/reference/shaders.md#id-tech-idcl-v13-shader-archives) |
| `depth_mode zero` | `game.tsv` | the game calls `nvnDeviceSetDepthMode` with near = 0 |

[`pso_manifest.tsv`](pso_manifest.tsv.gz) seeds pipeline prewarm from 1.0.3 captures.

## Shaders

7,055 distinct NVN2 shaders extracted with 0 unreadable files from the IDCL v13 `.resources` / `.pack` archives (`6,939` ordinary vertex/pixel/compute shaders plus `116` NVN2 ray-tracing modules: 58 debug + 58 retail, with 60/121 retail RT functions compiled lazily into sharded visible function tables). All 6,940 Mac shaders in `b-c051f79e5173.img` build cleanly with 0 Metal compile failures.

## Found on this game

- [id Tech IDCL v13 shader archives](../../../docs/reference/shaders.md#id-tech-idcl-v13-shader-archives) — IDCL v13 `.resources` / `.pack` parsing in `dm/gfx/tools/idcl.py` and `shader_split.py`.
- [NVN2 ray-tracing sharded VFT dispatch, null SBT records, and lazy active-membership compilation](../../../docs/reference/shaders.md#nvn2-ray-tracing-sharded-vft-dispatch-null-sbt-records-and-lazy-active-membership-compilation) — O(1) indirect VFT dispatch, pure-SSA null Miss/Hit SBT record handling (`DMSH_CHAIN = b28212b162f0`), lazy active-membership RT VFT compilation, `callableDepth <= 31` when unused, and sparse virtual SBT ranges.
- [NVN2 acceleration-structure relocation, extended API stubs, and pooled RT fault buffers](../../../docs/reference/nvn-objects.md#nvn2-acceleration-structure-relocation-extended-api-stubs-and-pooled-rt-fault-buffers) — 2-arg `nvnCommandBufferRelocateAccelerationStructure`, 7 NVN2 APIs, `as_note_b2b` in `OP_COPY_B2B`, and dedicated 16-byte RT fault buffer ring preventing `arena_alloc` reuse races before `g_commit_blocks`.
- [Motor / id Tech offline NVIDIA hardware BVH toggle](../../../docs/reference/rewriter.md#motor--id-tech-offline-nvidia-hardware-bvh-toggle) — structural engine patch (`_locate_idtech_offline_blas` in `dm/tools/engine_patches.py`) forcing `r_accelerationStructureEnableOfflineKiwi` readers to 0 so the engine builds Metal BLASes at runtime instead of loading pre-baked Switch 2 hardware BVHs.
- [Resolution-family `tex_upgrade` migration, `res_bytes` heap dedup, and `CPU_UNCACHED` GPU-only texture residency/writeback](../../../docs/reference/memory.md#resolution-family-tex_upgrade-migration-res_bytes-heap-dedup-and-cpu_uncached-gpu-only-texture-residencywriteback) — five general NVN host memory/bandwidth fixes that cut GPU memory by `−2.68 GB` (`9,163 → 6,480 MB`), system wired RAM by `−3.52 GB` (`13,385 → 9,862 MB`), eliminated `86.2 GB / 40 s` of wasted `swz` writebacks, and eliminated critical memory pressure on a 16 GB Mac.
- [Sparse indirect index buffer compaction (`sib_plan` / `sib_copy`)](../../../docs/reference/rendering.md#sparse-indirect-index-buffer-compaction-sib_plan--sib_copy) — GPU-side sparse index compaction through the sparse page table for `DrawElementsIndirect` and `MultiDrawElementsIndirectCount` whose `indexBuffer` lies in a sparse virtual pool with mapped runs past an unmapped hole (fixing completely missing opaque world and character geometry on Motor's 1.11 GB virtual geometry pool).
- [A uniform word << 4 taken for a bindless handle where it is the offset](../../../docs/reference/shaders.md#a-uniform-word--4-taken-for-a-bindless-handle-where-it-is-the-offset) — `TryUnwrapHandle` in `GlobalToStorage.cs` now requires the load's high address word to match `ABindlessConstant`'s `((hi << 4) | (lo >> 28)) & 0x1ffff`, fixing all 6 `computeterrainblocklodsfixup` / `strandsupdateconstraintsperparticle*` shaders where a 16-byte-strided push-constant integer (`c[24][off] << 4`) was mistaken for a bindless handle base over the UBO 64-bit buffer pointer (`DMSH_CHAIN = ebadfbdaf0cf`).

## Driving it on the Mac

`python3 scripts/build_ipa_from_nsp.py <folder> --platform mac` extracts, splits, builds shaders, and builds the Mac app. On first launch, advance past logos (`A`), press `+` at `PRESS (+) TO START`, and confirm the EULA, photosensitivity, difficulty, brightness, and framing prompts (`A`; saved automatically and skipped on later boots). On the Main Menu, press `A` on `STORY` to start Peru gameplay.

**Measured on Apple M6 (16 GB unified memory, macOS 27.x, Metal `32023.928`, chain `c051f79e5173`, headless Mac development host, 0 crashes, 0 RT faults, 0 audio underruns):**
- **Main Menu (real-time 3D RTGI scene):** `27.6–27.7 fps` (Switch 2's 30 fps target) — GPU p50 `32.2 ms`, NVN submit+present CPU p50 `10.3 ms`, `GPU allocated 6,582 MB`, `residency set 6,346 MB`, `system wired 10,281 MB`, memory pressure `warn 0, critical 0`.
- **Peru 3D gameplay (opening jungle path):** `27.8–28.0 fps` — frame time p50 `33.69 ms` (p95 `66.53 ms`), GPU p50 `33.14 ms`, NVN submit+present CPU p50 `10.79 ms`, `GPU allocated 6,657 MB`, `residency set 6,421 MB`, `system wired 10,173 MB`, memory pressure `critical 0`, `audren` render time mean `0.01 ms` / max `0.03 ms`.

## Open

- **Extended gameplay and final app packaging:** only the Main Menu and opening Peru jungle sequence were exercised on the Mac development host; final Mac `.app` / iOS `.ipa` builds were not run.
- **iPhone/iPad:** not tested; guest virtual alias regions reach +21.31 GB and Mac GPU allocated memory reaches ~6.6 GB (~10.2 GB system wired) in 3D scenes, exceeding 8 GB iOS device limits.
- **Minor `[RED]` log:** `nvnCommandBufferSetFloatBlendClamp 1` is logged once (Metal stores infinity instead of clamping float blend overflow — a [Metal platform limit](../../../docs/reference/nvn-objects.md#float-blend-clamp-nvncommandbuffersetfloatblendclamp), no visible artifacts in tested scenes).
