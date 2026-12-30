// Per-run misaligned sparse mappings, sparse alias visibility in resource_vis, CPU_NO_ACCESS 16 KB re-backing,
// >32 handle binding splits, compressed IMAGE textures in sparse pools, geometry GPU-only scratch reuse + mem_trim,
// and clipped buffer texture / storage buffer length bounds. Runs under Metal validation (MTL_DEBUG_LAYER=1).
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#define g_ft g_ft_hle
#include "../nvn/hle_nvn.c"
#undef g_ft
uint64_t g_t0_ns;
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(label, c) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)
static uint64_t g_race_commit_fence;
static void commit_between_active_fence_reads(void) {
    g_active_fence_between = NULL;
    g_race_commit_fence = mtl_sub_commit();
}

static void init_pool(NVNdevice *dev, NVNmemoryPool *p, void *mem, size_t size, int flags) {
    NVNmemoryPoolBuilder b;
    h_nvnMemoryPoolBuilderSetDefaults(&b);
    h_nvnMemoryPoolBuilderSetDevice(&b, dev);
    h_nvnMemoryPoolBuilderSetStorage(&b, mem, size);
    h_nvnMemoryPoolBuilderSetFlags(&b, flags);
    CHECK("pool init", h_nvnMemoryPoolInitialize(p, &b));
}

void crash_install(void);

int main(void) {
    crash_install();
    mtl_init();
    nvn_dirty_own_thread();
    NVNdevice dev; NVNdeviceBuilder db;
    h_nvnDeviceBuilderSetDefaults(&db);
    h_nvnDeviceInitialize(&dev, &db);

    const size_t pg = (size_t)getpagesize();
    CHECK("host page >= 16 KB", pg >= 0x4000);

    // 1. resource_vis() enables MTL4VisibilityOptionResourceAlias when a sparse pool has mapped runs, and drops it on Finalize
    CHECK("resource_vis starts without sparse alias", !(resource_vis() & MTL4VisibilityOptionResourceAlias) || g_image_heap_n || g_big_n || g_pair_n);
    void *raw_noacc = mmap(NULL, 8 * pg, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    CHECK("mmap raw_noacc", raw_noacc != MAP_FAILED);
    uint8_t *mis_noacc = (uint8_t *)raw_noacc + 0x3000;
    memset(mis_noacc, 0x5A, 2 * pg);

    // 2. PHYSICAL | CPU_NO_ACCESS pool at +0x3000 is re-backed on a host page boundary and vm_remapped zero-copy (no shadow copy)
    NVNmemoryPool phys_noacc, virt;
    init_pool(&dev, &phys_noacc, mis_noacc, 2 * pg, NVN_MEMORY_POOL_FLAGS_PHYSICAL | NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    init_pool(&dev, &virt, NULL, 16 * pg, NVN_MEMORY_POOL_FLAGS_VIRTUAL | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    uint8_t *vbase = ((pool_t *)&virt)->mem;
    CHECK("CPU_NO_ACCESS physical pool aligned", (((uintptr_t)((pool_t *)&phys_noacc)->mem) & (pg - 1)) == 0);
    CHECK("CPU_NO_ACCESS pre-init data preserved", ((pool_t *)&phys_noacc)->mem[0] == 0x5A && ((pool_t *)&phys_noacc)->mem[2 * pg - 1] == 0x5A);

    map_req mr0 = { &phys_noacc, 0, 0, 2 * pg, 0, 0 };
    CHECK("map CPU_NO_ACCESS into virtual pool", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&mr0));
    CHECK("resource_vis has ResourceAlias with active sparse pool", (resource_vis() & MTL4VisibilityOptionResourceAlias) != 0);
    CHECK("CPU_NO_ACCESS mapping used zero-copy vm_remap (no shadow bytes)", atomic_load(&g_sh_bytes) == 0);
    CHECK("virtual address reads pre-init data", vbase[0] == 0x5A && vbase[2 * pg - 1] == 0x5A);

    // 3. Misaligned CPU-accessible physical mappings (+0x1000 and +0x3000) join into one contiguous run, sync CPU writes,
    //    write back GPU writes through zero-fault RW alias, and preserve concurrent CPU + GPU writes in the same host page
    void *raw_cpu = mmap(NULL, 12 * pg, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    CHECK("mmap raw_cpu", raw_cpu != MAP_FAILED);
    uint8_t *p1_mem = (uint8_t *)raw_cpu + 0x1000;
    uint8_t *p2_mem = (uint8_t *)raw_cpu + 4 * pg + 0x3000;
    memset(p1_mem, 0x11, 3 * pg);
    memset(p2_mem, 0x22, 2 * pg);

    NVNmemoryPool phys1, phys2;
    init_pool(&dev, &phys1, p1_mem, 3 * pg, NVN_MEMORY_POOL_FLAGS_PHYSICAL | NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    init_pool(&dev, &phys2, p2_mem, 2 * pg, NVN_MEMORY_POOL_FLAGS_PHYSICAL | NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);

    map_req mrs[2] = {
        { &phys2, 0, (int64_t)(4 * pg), 2 * pg, 0, 0 },
        { &phys1, 0, (int64_t)(2 * pg), 2 * pg, 0, 0 },
    };
    CHECK("map two misaligned CPU physical pools adjacently", h_nvnMemoryPoolMapVirtual(&virt, 2, (const NVNmappingRequest *)mrs));
    CHECK("g_sh_bytes tracks exact shadow bytes", atomic_load(&g_sh_bytes) == 4 * pg);
    CHECK("all 3 runs merged into 1 contiguous run", ((pool_t *)&virt)->vp->nrun == 1);
    CHECK("shadow copies initialized", vbase[2 * pg] == 0x11 && vbase[4 * pg] == 0x22);
    CHECK("static CPU-only shadow has no snap allocated", ((pool_t *)&virt)->vp->sh[0].snap == NULL && ((pool_t *)&virt)->vp->sh[1].snap == NULL);

    // CPU write to phys1 syncs at mtl_sub_begin without allocating snap
    p1_mem[128] = 0x77;
    mtl_sub_begin();
    CHECK("CPU write synced into shadow copy", vbase[2 * pg + 128] == 0x77);
    CHECK("CPU-only sync still allocates no snap", ((pool_t *)&virt)->vp->sh[0].snap == NULL);

    // GPU fill on offset 0..64 of phys1's shadow, plus concurrent CPU write at offset 256 (same 4 KB & 16 KB page!)
    uint64_t sh_va = (uint64_t)(uintptr_t)(vbase + 2 * pg);
    mtl_sub_fill(sh_va, 64, 0xDEADBEEFu);
    // Simulate concurrent CPU write to another offset in the same 4 KB page before GPU completion
    p1_mem[256] = 0x99;
    uint64_t faults_before = 0, prots_before = 0, faults_after = 0, prots_after = 0;
    nvn_dirty_stats(&faults_before, &prots_before);
    uint64_t f1 = mtl_sub_commit();
    CHECK("GPU fill submission completed", mtl_wait(f1, 5000000000ull));
    nvn_dirty_stats(&faults_after, &prots_after);
    uint32_t wb_word = 0; memcpy(&wb_word, p1_mem, 4);
    CHECK("GPU fill written back to misaligned physical pool", wb_word == 0xDEADBEEFu);
    CHECK("writeback through RW alias triggered 0 dirty faults", faults_after == faults_before);
    CHECK("concurrent CPU write at offset 256 preserved across writeback", p1_mem[256] == 0x99);

    // Next submission syncs the CPU write at offset 256 without clobbering GPU write at offset 0
    mtl_sub_begin();
    uint32_t sh_word = 0; memcpy(&sh_word, vbase + 2 * pg, 4);
    CHECK("GPU write at offset 0 survived next CPU sync", sh_word == 0xDEADBEEFu);
    CHECK("concurrent CPU write at offset 256 synced to shadow", vbase[2 * pg + 256] == 0x99);
    // Event signal into shadowed virtual address writes back 4 bytes to physical memory
    mtl_sub_event((volatile uint32_t *)(vbase + 2 * pg + 512), NVN_EVENT_SIGNAL_MODE_WRITE, 0x12345678u);
    // ReportValue into shadowed virtual address writes back 16-byte NVNcounterData { value, timestamp }
    memset(p1_mem + 528, 0xff, 16);
    mtl_sub_report_value((uint64_t)(uintptr_t)(vbase + 2 * pg + 528), 0x89abcdefu);
    uint64_t f2 = mtl_sub_commit();
    CHECK("event submission completed", mtl_wait(f2, 5000000000ull));
    uint32_t ev_word = 0; memcpy(&ev_word, p1_mem + 512, 4);
    CHECK("event writeback reached physical page", ev_word == 0x12345678u);
    uint64_t rv_data[2] = {0, 0}; memcpy(rv_data, p1_mem + 528, 16);
    CHECK("ReportValue 16-byte writeback reached physical page", rv_data[0] == 0x89abcdefull && rv_data[1] != 0);

    // A wide writeback starts and ends in partial pages, with an unchanged
    // whole page between them and GPU changes on both sides.
    uint64_t wide_start = sh_va + 13, wide_size = 2 * pg - 30;
    CHECK("wide writeback armed", nvn_shadow_arm(wide_start, wide_size));
    p1_mem[pg] = 0x55;
    vbase[2 * pg + 13] = 0xA3;
    vbase[4 * pg - 18] = 0xB4;
    uint64_t wb_before = atomic_load(&g_sh_wb);
    nvn_shadow_writeback(wide_start, wide_size);
    CHECK("wide writeback reaches both partial pages", p1_mem[13] == 0xA3 && p1_mem[2 * pg - 18] == 0xB4);
    CHECK("wide writeback skips the unchanged whole page", p1_mem[pg] == 0x55 && atomic_load(&g_sh_wb) - wb_before == (64 - 13) + (64 - 17));

    // Completion must publish the physical bytes even when a mapping holds
    // the sparse mutex and no subsequent rendering submission runs.
    const uint64_t waited_offset = 768;
    CHECK("contended writeback armed", nvn_shadow_arm(sh_va + waited_offset, 1));
    vbase[2 * pg + waited_offset] = 0xC5;
    dispatch_semaphore_t started = dispatch_semaphore_create(0), finished = dispatch_semaphore_create(0);
    __block post_rec completion = {.n = 1, .ops = malloc(sizeof(post_op))};
    *completion.ops = (post_op){.kind = POST_SHADOW_WB, .addr = sh_va + waited_offset, .copy_end = sh_va + waited_offset + 1};
    os_unfair_lock_lock(&g_vp_mu);
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        pthread_mutex_lock(&g_post_mu);
        dispatch_semaphore_signal(started);
        post_run(&completion, 0, 0);
        dispatch_semaphore_signal(finished);
    });
    dispatch_semaphore_wait(started, DISPATCH_TIME_FOREVER);
    long waiting = dispatch_semaphore_wait(finished, dispatch_time(DISPATCH_TIME_NOW, 50 * NSEC_PER_MSEC));
    CHECK("completion waits for the sparse mutex", waiting != 0 && !atomic_load(&completion.claimed));
    os_unfair_lock_unlock(&g_vp_mu);
    if (waiting) dispatch_semaphore_wait(finished, DISPATCH_TIME_FOREVER);
    CHECK("completion publishes the GPU write without another submit", atomic_load(&completion.claimed) && p1_mem[waited_offset] == 0xC5);

    // Coalesce repeats that the short look-back missed without including
    // gaps or moving a writeback across a CPU-side effect.
    g_npost = 0;
    post((post_op){.kind = POST_SHADOW_WB, .addr = 512, .copy_end = 576});
    post((post_op){.kind = POST_SHADOW_WB, .addr = 128, .copy_end = 192});
    post((post_op){.kind = POST_SHADOW_WB, .addr = 160, .copy_end = 256});
    post((post_op){.kind = POST_BUFFER_COPY, .addr = 384, .copy_end = 448});
    post((post_op){.kind = POST_SHADOW_WB, .addr = 576, .copy_end = 640});
    post_shadow_coalesce();
    CHECK("writeback coalescing merges the overlap and leaves the gap", g_npost == 4 && g_post[0].addr == 128 && g_post[0].copy_end == 256 && g_post[1].addr == 512 && g_post[1].copy_end == 576);
    CHECK("writeback coalescing keeps the CPU-side effect in order", g_npost == 4 && g_post[2].kind == POST_BUFFER_COPY && g_post[3].addr == 576);
    g_npost = 0;

    // A raw shader's predicted set can include two sparse pools while the
    // GPU's write log names only one. Completion must read that log itself.
    mtl_sub_begin();
    id<MTLBuffer> raw_map = [g_dev newBufferWithLength:3 * DMSH_GMEM_MAP_ENTRY options:MTLResourceStorageModeShared];
    uint64_t *table = raw_map.contents;
    table[DMSH_GMEM_MAP_ENTRY / 8] = sh_va;
    table[DMSH_GMEM_MAP_ENTRY / 8 + 1] = sh_va + 2 * pg;
    table[2 * DMSH_GMEM_MAP_ENTRY / 8] = sh_va + 2 * pg;
    table[2 * DMSH_GMEM_MAP_ENTRY / 8 + 1] = sh_va + 4 * pg;
    g_gml_n = g_gml_stable = 2;
    g_gml_lo[0] = sh_va; g_gml_hi[0] = g_gml_lo[1] = sh_va + 2 * pg; g_gml_hi[1] = sh_va + 4 * pg;
    (void)gml_take(raw_map);
    CHECK("raw shadow tracking preserves hazards without predicted writebacks", sbw_hits(sh_va, sh_va + 1) && sbw_hits(sh_va + 2 * pg, sh_va + 2 * pg + 1) && g_npost == 0);
    ((uint32_t *)g_gml_last->b.contents)[0] = 1u << 1;
    vbase[2 * pg + 1024] = 0xA1;
    vbase[4 * pg + 1024] = 0xB2;
    CHECK("raw GPU writeback completed", mtl_wait(mtl_sub_commit(), 5000000000ull));
    CHECK("raw writeback uses the recorded pool before fence completion", p1_mem[1024] == 0xA1 && p2_mem[1024] == 0x22);
    vbase[4 * pg + 1024] = 0x22;

    // 4. Clipped buffer texture over sparse pool (declared 16 * pg bytes, only 6 * pg mapped)
    NVNtextureBuilder tb; NVNtexture t_buf, t_bc, t_rgba;
    h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetDevice(&tb, &dev);
    h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_BUFFER);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_R32UI);
    h_nvnTextureBuilderSetSize1D(&tb, (int)((16 * pg) / 4));
    h_nvnTextureBuilderSetStorage(&tb, &virt, 0);
    CHECK("buffer texture init", h_nvnTextureInitialize(&t_buf, &tb));
    id<MTLTexture> mt_buf = tex_buffer((const tex_t *)&t_buf);
    CHECK("clipped buffer texture created", mt_buf != nil && mt_buf.width == (6 * pg) / 4);

    // 4b. Buffer texture over completely unmapped pages of a sparse pool returns nil without RED_ONCE(37)
    //     (callers bind the zero dummy), materializes once pages are mapped, drops cleanly on unmap, and
    //     nvn_vpool_note() formats unmapped pages without a stray trailing '0'. An address outside any
    //     pool still trips RED_ONCE(37).
    {
        NVNtexture t_unmap;
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetDevice(&tb, &dev);
        h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_BUFFER);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_R32UI);
        h_nvnTextureBuilderSetSize1D(&tb, (int)((2 * pg) / 4));
        h_nvnTextureBuilderSetStorage(&tb, &virt, (ptrdiff_t)(8 * pg));
        CHECK("unmapped sparse buffer texture init", h_nvnTextureInitialize(&t_unmap, &tb));
        uint64_t unmap_va = (uint64_t)(uintptr_t)(vbase + 8 * pg);
        char note[256] = "";
        nvn_vpool_note(unmap_va, note, sizeof note);
        CHECK("nvn_vpool_note formats unmapped page without trailing zero",
              strstr(note, "page not mapped, in no run") != NULL && strstr(note, "page not mapped0") == NULL);
        CHECK("unmapped sparse address reported by nvn_vpool_unmapped", nvn_vpool_unmapped(unmap_va) == 1);
        CHECK("unmapped sparse buffer texture returns nil with no RED_ONCE(37)",
              tex_buffer((const tex_t *)&t_unmap) == nil && atomic_load(&g_red_once[37]) == 0);

        map_req m_tbuf = { &phys1, 0, (int64_t)(8 * pg), 2 * pg, 0, 0 };
        CHECK("map pages under unmapped buffer texture", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&m_tbuf));
        id<MTLTexture> mt_now = tex_buffer((const tex_t *)&t_unmap);
        CHECK("buffer texture materializes after MapVirtual", mt_now != nil && mt_now.width == (2 * pg) / 4 && atomic_load(&g_red_once[37]) == 0);

        map_req u_tbuf = { NULL, 0, (int64_t)(8 * pg), 2 * pg, 0, 0 };
        CHECK("unmap pages under buffer texture", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&u_tbuf));
        CHECK("sparse_buf_tex_refresh drops view on unmap without RED_ONCE(37)",
              sparse_buf_tex_refresh((const tex_t *)&t_unmap, mt_now, mt_now, 0) == nil && atomic_load(&g_red_once[37]) == 0);
        CHECK("fresh tex_buffer after unmap returns nil without RED_ONCE(37)",
              tex_buffer((const tex_t *)&t_unmap) == nil && atomic_load(&g_red_once[37]) == 0);

        tex_t t_oob = *(const tex_t *)&t_unmap;
        t_oob.mem = vbase + 16 * pg;   // past end of sparse pool reservation
        CHECK("out-of-reservation address is not nvn_vpool_unmapped", nvn_vpool_unmapped((uint64_t)(uintptr_t)t_oob.mem) == 0);
        CHECK("out-of-reservation buffer texture still trips RED_ONCE(37)",
              tex_buffer(&t_oob) == nil && atomic_load(&g_red_once[37]) != 0);
    }

    // 4c. Unmapped sparse buffer textures in a bindless pool (dm_pool_read_1d): pool_entry claims each unmapped
    //     sparse TARGET_BUFFER in its natural-class buffer table with dummy_tbuf and lead = 0, so a GPU read via
    //     dm_pool_read_1d returns 0 and marks MTLTextureTypeTextureBuffer rather than falling through to 2D and
    //     causing false-positive [pool-type] diagnostics once MapVirtual later maps pages.
    {
        const int tid_f = 40, tid_u = 41;
        NVNtexture t_uf, t_uu;
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetDevice(&tb, &dev);
        h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_BUFFER);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_R32F);
        h_nvnTextureBuilderSetSize1D(&tb, (int)(pg / 4));
        h_nvnTextureBuilderSetStorage(&tb, &virt, (ptrdiff_t)(8 * pg));
        CHECK("unmapped sparse float buffer texture init", h_nvnTextureInitialize(&t_uf, &tb));
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_R32UI);
        h_nvnTextureBuilderSetStorage(&tb, &virt, (ptrdiff_t)(9 * pg));
        CHECK("unmapped sparse uint buffer texture init", h_nvnTextureInitialize(&t_uu, &tb));
        mtl_reg_tex(tid_f, (const tex_t *)&t_uf, NULL);
        mtl_reg_tex(tid_u, (const tex_t *)&t_uu, NULL);

        unsigned tlog0 = g_pool_tlog_n;
        id<MTLBuffer> rows2d = nil, fbufs = nil, ubufs = nil, sbufs = nil;
        __unsafe_unretained id<MTLBuffer> br = nil, bf = nil, bu = nil, bs = nil;
        mtl_sub_begin();
        os_unfair_lock_lock(&g_rmu);
        pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &br); rows2d = br;
        pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_FLOAT, 0, &bf); fbufs = bf;
        pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_UINT, 0, &bu); ubufs = bu;
        pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_SINT, 0, &bs); sbufs = bs;
        os_unfair_lock_unlock(&g_rmu);
        CHECK("unmapped sparse pool tables commit", mtl_wait(mtl_sub_commit(), 5000000000ull));
        const uint32_t *fl = (const uint32_t *)((const uint8_t *)fbufs.contents + ((const uint32_t *)fbufs.contents)[DMSH_POOL_BIAS / 4]);
        const uint32_t *ul = (const uint32_t *)((const uint8_t *)ubufs.contents + ((const uint32_t *)ubufs.contents)[DMSH_POOL_BIAS / 4]);
        const uint32_t *sl = (const uint32_t *)((const uint8_t *)sbufs.contents + ((const uint32_t *)sbufs.contents)[DMSH_POOL_BIAS / 4]);
        const uint64_t *fe = (const uint64_t *)((const uint8_t *)fbufs.contents + DMSH_POOL_HEAD);
        const uint64_t *ue = (const uint64_t *)((const uint8_t *)ubufs.contents + DMSH_POOL_HEAD);
        CHECK("unmapped float sparse buffer claimed in float buffer table with lead 0",
              fl[tid_f] == 0 && fe[tid_f] == g_dummy_tbuf_rid[NVN_DPF_FLOAT] && ul[tid_f] == DMSH_POOL_BUFFER_ABSENT && sl[tid_f] == DMSH_POOL_BUFFER_ABSENT);
        CHECK("unmapped uint sparse buffer claimed in uint buffer table with lead 0",
              ul[tid_u] == 0 && ue[tid_u] == g_dummy_tbuf_rid[NVN_DPF_UINT] && fl[tid_u] == DMSH_POOL_BUFFER_ABSENT && sl[tid_u] == DMSH_POOL_BUFFER_ABSENT);

        NSString *src = @"#include <metal_stdlib>\nusing namespace metal;\n"
            "template<typename P> static inline uint dm_pool_mark(constant P* p, uint i) { if (p->seen) { device atomic_uint* w = reinterpret_cast<device atomic_uint*>(p->seen) + (i >> 5); uint b = 1u << (i & 31); if (!(*reinterpret_cast<device uint*>(w) & b)) atomic_fetch_or_explicit(w, b, memory_order_relaxed); } return i; }\n"
            "struct Rows { uint n; ulong seen; array<texture2d<float>, 1> e; };\n"
            "struct FBuf { uint n; uint bias; ulong seen; array<texture_buffer<float>, 1> e; };\n"
            "struct UBuf { uint n; uint bias; ulong seen; array<texture_buffer<uint>, 1> e; };\n"
            "struct SBuf { uint n; uint bias; ulong seen; array<texture_buffer<int>, 1> e; };\n"
            "struct Pool { uint n; constant Rows* rows; constant FBuf* buffers; constant UBuf* ubuffers; constant SBuf* sbuffers; };\n"
            "template<typename P> static inline auto dm_pool_read_1d(constant P* p, uint i, uint2 xy, uint lod) {\n"
            "    constant auto* r = p->rows; using R = decltype((&r->e[0])[0].read(xy, lod));\n"
            "    constant auto* b = p->buffers; uint lead = reinterpret_cast<constant uint*>(reinterpret_cast<constant uchar*>(b) + b->bias)[i];\n"
            "    if (lead != uint(-1)) { uint c = xy.x | (xy.y << 14); return as_type<R>((&b->e[0])[dm_pool_mark(b, i)].read(c <= uint(-1) - lead ? c + lead : uint(-1))); }\n"
            "    constant auto* ub = p->ubuffers; lead = reinterpret_cast<constant uint*>(reinterpret_cast<constant uchar*>(ub) + ub->bias)[i];\n"
            "    if (lead != uint(-1)) { uint c = xy.x | (xy.y << 14); return as_type<R>((&ub->e[0])[dm_pool_mark(ub, i)].read(c <= uint(-1) - lead ? c + lead : uint(-1))); }\n"
            "    constant auto* sb = p->sbuffers; lead = reinterpret_cast<constant uint*>(reinterpret_cast<constant uchar*>(sb) + sb->bias)[i];\n"
            "    if (lead != uint(-1)) { uint c = xy.x | (xy.y << 14); return as_type<R>((&sb->e[0])[dm_pool_mark(sb, i)].read(c <= uint(-1) - lead ? c + lead : uint(-1))); }\n"
            "    return (&r->e[0])[dm_pool_mark(r, i)].read(xy, lod);\n"
            "}\n"
            "kernel void k(constant Pool* p [[buffer(0)]], constant uint2* ids [[buffer(1)]], device uint4* out [[buffer(2)]]) {\n"
            "    out[0] = as_type<uint4>(dm_pool_read_1d(p, min(ids[0].x, p->n), uint2(0u, 0u), 0u));\n"
            "    out[1] = as_type<uint4>(dm_pool_read_1d(p, min(ids[0].y, p->n), uint2(0u, 0u), 0u));\n"
            "}\n";
        NSError *err = nil; id<MTLLibrary> lib = [g_dev newLibraryWithSource:src options:nil error:&err];
        id<MTLFunction> fn = lib ? [lib newFunctionWithName:@"k"] : nil;
        id<MTLComputePipelineState> cps = fn ? [g_dev newComputePipelineStateWithFunction:fn error:&err] : nil;
        CHECK("sparse dm_pool_read_1d pipeline created", cps != nil);
        if (cps) {
            uint32_t ids_val[2] = {(uint32_t)tid_f, (uint32_t)tid_u};
            id<MTLBuffer> ib = [g_dev newBufferWithBytes:ids_val length:sizeof ids_val options:MTLResourceStorageModeShared];
            id<MTLBuffer> ob = [g_dev newBufferWithLength:32 options:MTLResourceStorageModeShared];
            // 1. Read while unmapped -> both return 0 and mark TextureBuffer (not 2D)
            {
                uint32_t rn = *(const uint32_t *)rows2d.contents, bn = *(const uint32_t *)fbufs.contents, un = *(const uint32_t *)ubufs.contents, sn = *(const uint32_t *)sbufs.contents;
                uint64_t hdr[DMSH_POOL_ROW_WORDS] = {MIN(MIN(rn, bn), MIN(un, sn)), rows2d.gpuAddress, fbufs.gpuAddress, ubufs.gpuAddress, sbufs.gpuAddress};
                id<MTLBuffer> hb = [g_dev newBufferWithBytes:hdr length:sizeof hdr options:MTLResourceStorageModeShared];
                memset(ob.contents, 0xff, 32);
                id<MTLCommandBuffer> cb = q_cb(); id<MTLComputeCommandEncoder> en = [cb computeCommandEncoder];
                [en setComputePipelineState:cps]; [en setBuffer:hb offset:0 atIndex:0]; [en setBuffer:ib offset:0 atIndex:1]; [en setBuffer:ob offset:0 atIndex:2];
                [en useResource:rows2d usage:MTLResourceUsageRead]; [en useResource:fbufs usage:MTLResourceUsageRead];
                [en useResource:ubufs usage:MTLResourceUsageRead]; [en useResource:sbufs usage:MTLResourceUsageRead];
                [en useResource:dummy_tbuf(NVN_DPF_FLOAT) usage:MTLResourceUsageRead]; [en useResource:dummy_tbuf(NVN_DPF_UINT) usage:MTLResourceUsageRead];
                if (g_seen_buf) [en useResource:g_seen_buf usage:MTLResourceUsageRead | MTLResourceUsageWrite];
                [en dispatchThreads:MTLSizeMake(1, 1, 1) threadsPerThreadgroup:MTLSizeMake(1, 1, 1)]; [en endEncoding]; [cb commit]; [cb waitUntilCompleted];
                const uint32_t *out = ob.contents;
                CHECK("unmapped sparse buffer textures read zero via dm_pool_read_1d", cb.status == MTLCommandBufferStatusCompleted && out[0] == 0 && out[4] == 0);
            }
            // 2. Map physical pages with distinct float/uint values -> tables upgrade with zero [pool-type] logs and GPU reads real data
            float fval = 3.25f; uint32_t fbits = 0, uval = 0x13572468u; memcpy(&fbits, &fval, 4);
            dm_guest_write_prepare(p1_mem, 2 * pg);
            memcpy(p1_mem, &fbits, 4);
            memcpy(p1_mem + pg, &uval, 4);
            map_req m_both = { &phys1, 0, (int64_t)(8 * pg), 2 * pg, 0, 0 };
            CHECK("map pages under sparse buffer textures", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&m_both));
            mtl_sub_begin();
            os_unfair_lock_lock(&g_rmu);
            pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &br); rows2d = br;
            pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_FLOAT, 0, &bf); fbufs = bf;
            pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_UINT, 0, &bu); ubufs = bu;
            pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_SINT, 0, &bs); sbufs = bs;
            os_unfair_lock_unlock(&g_rmu);
            CHECK("mapped sparse pool tables commit", mtl_wait(mtl_sub_commit(), 5000000000ull));
            CHECK("unmapped sparse buffer reads did not mark 2D seen bitmap", !pool_seen_t(tid_f, MTLTextureType2D) && !pool_seen_t(tid_u, MTLTextureType2D));
            CHECK("unmapped sparse buffer reads marked TextureBuffer seen bitmap", pool_seen_t(tid_f, MTLTextureTypeTextureBuffer) && pool_seen_t(tid_u, MTLTextureTypeTextureBuffer));
            CHECK("mapping sparse buffer textures after probe-frame read fires zero [pool-type] logs", g_pool_tlog_n == tlog0);
            fe = (const uint64_t *)((const uint8_t *)fbufs.contents + DMSH_POOL_HEAD);
            ue = (const uint64_t *)((const uint8_t *)ubufs.contents + DMSH_POOL_HEAD);
            CHECK("mapped sparse buffer textures upgraded from dummy to real views",
                  fe[tid_f] != g_dummy_tbuf_rid[NVN_DPF_FLOAT] && ue[tid_u] != g_dummy_tbuf_rid[NVN_DPF_UINT]);
            {
                uint32_t rn = *(const uint32_t *)rows2d.contents, bn = *(const uint32_t *)fbufs.contents, un = *(const uint32_t *)ubufs.contents, sn = *(const uint32_t *)sbufs.contents;
                uint64_t hdr[DMSH_POOL_ROW_WORDS] = {MIN(MIN(rn, bn), MIN(un, sn)), rows2d.gpuAddress, fbufs.gpuAddress, ubufs.gpuAddress, sbufs.gpuAddress};
                id<MTLBuffer> hb = [g_dev newBufferWithBytes:hdr length:sizeof hdr options:MTLResourceStorageModeShared];
                memset(ob.contents, 0, 32);
                id<MTLCommandBuffer> cb = q_cb(); id<MTLComputeCommandEncoder> en = [cb computeCommandEncoder];
                [en setComputePipelineState:cps]; [en setBuffer:hb offset:0 atIndex:0]; [en setBuffer:ib offset:0 atIndex:1]; [en setBuffer:ob offset:0 atIndex:2];
                [en useResource:rows2d usage:MTLResourceUsageRead]; [en useResource:fbufs usage:MTLResourceUsageRead];
                [en useResource:ubufs usage:MTLResourceUsageRead]; [en useResource:sbufs usage:MTLResourceUsageRead];
                if (g_treg[tid_f].view) [en useResource:(__bridge id<MTLTexture>)g_treg[tid_f].view usage:MTLResourceUsageRead];
                if (g_treg[tid_u].view) [en useResource:(__bridge id<MTLTexture>)g_treg[tid_u].view usage:MTLResourceUsageRead];
                if (g_treg[tid_u].palt[4]) [en useResource:(__bridge id<MTLTexture>)g_treg[tid_u].palt[4] usage:MTLResourceUsageRead];
                if (g_seen_buf) [en useResource:g_seen_buf usage:MTLResourceUsageRead | MTLResourceUsageWrite];
                [en dispatchThreads:MTLSizeMake(1, 1, 1) threadsPerThreadgroup:MTLSizeMake(1, 1, 1)]; [en endEncoding]; [cb commit]; [cb waitUntilCompleted];
                const uint32_t *out = ob.contents;
                CHECK("mapped sparse buffer textures read live float and uint data via dm_pool_read_1d",
                      cb.status == MTLCommandBufferStatusCompleted && out[0] == fbits && out[4] == uval);
            }
            // 3. Unmap pages again -> reverts to dummy with lead 0 and still zero [pool-type] logs
            map_req u_both = { NULL, 0, (int64_t)(8 * pg), 2 * pg, 0, 0 };
            CHECK("unmap pages under sparse buffer textures", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&u_both));
            mtl_sub_begin();
            os_unfair_lock_lock(&g_rmu);
            pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &br); rows2d = br;
            pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_FLOAT, 0, &bf); fbufs = bf;
            pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_UINT, 0, &bu); ubufs = bu;
            os_unfair_lock_unlock(&g_rmu);
            CHECK("re-unmapped sparse pool tables commit", mtl_wait(mtl_sub_commit(), 5000000000ull));
            fl = (const uint32_t *)((const uint8_t *)fbufs.contents + ((const uint32_t *)fbufs.contents)[DMSH_POOL_BIAS / 4]);
            ul = (const uint32_t *)((const uint8_t *)ubufs.contents + ((const uint32_t *)ubufs.contents)[DMSH_POOL_BIAS / 4]);
            fe = (const uint64_t *)((const uint8_t *)fbufs.contents + DMSH_POOL_HEAD);
            ue = (const uint64_t *)((const uint8_t *)ubufs.contents + DMSH_POOL_HEAD);
            CHECK("re-unmapped sparse buffer textures revert to dummy with lead 0 and no [pool-type] logs",
                  fl[tid_f] == 0 && fe[tid_f] == g_dummy_tbuf_rid[NVN_DPF_FLOAT] && ul[tid_u] == 0 && ue[tid_u] == g_dummy_tbuf_rid[NVN_DPF_UINT] && g_pool_tlog_n == tlog0);
            // 4. Evicted mapped sparse buffer texture (r->evicted=1, !pool_seen): pool_entry claims it in its natural
            //    buffer table with dummy_tbuf and lead = 0; dm_pool_read_1d marks TextureBuffer (not 2D) and wakes it
            //    on the next pool_seen_scan with zero [pool-type] logs.
            CHECK("remap pages for evicted sparse buffer check", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&m_both));
            os_unfair_lock_lock(&g_rmu);
            treg_drop_views(&g_treg[tid_f]); treg_drop_views(&g_treg[tid_u]);
            g_treg[tid_f].evicted = 1; g_treg[tid_u].evicted = 1;
            pool_seen_clear(tid_f); pool_seen_clear(tid_u);
            reg_bump(tid_f, 0); reg_bump(tid_u, 0);
            os_unfair_lock_unlock(&g_rmu);
            mtl_sub_begin();
            os_unfair_lock_lock(&g_rmu);
            pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &br); rows2d = br;
            pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_FLOAT, 0, &bf); fbufs = bf;
            pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_UINT, 0, &bu); ubufs = bu;
            pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_SINT, 0, &bs); sbufs = bs;
            os_unfair_lock_unlock(&g_rmu);
            CHECK("evicted sparse pool tables commit", mtl_wait(mtl_sub_commit(), 5000000000ull));
            fl = (const uint32_t *)((const uint8_t *)fbufs.contents + ((const uint32_t *)fbufs.contents)[DMSH_POOL_BIAS / 4]);
            ul = (const uint32_t *)((const uint8_t *)ubufs.contents + ((const uint32_t *)ubufs.contents)[DMSH_POOL_BIAS / 4]);
            fe = (const uint64_t *)((const uint8_t *)fbufs.contents + DMSH_POOL_HEAD);
            ue = (const uint64_t *)((const uint8_t *)ubufs.contents + DMSH_POOL_HEAD);
            CHECK("evicted sparse buffers stay deferred with dummy_tbuf and lead 0",
                  g_treg[tid_f].evicted && g_treg[tid_u].evicted && !g_treg[tid_f].view && !g_treg[tid_u].view &&
                  fl[tid_f] == 0 && fe[tid_f] == g_dummy_tbuf_rid[NVN_DPF_FLOAT] &&
                  ul[tid_u] == 0 && ue[tid_u] == g_dummy_tbuf_rid[NVN_DPF_UINT]);
            {
                uint32_t rn = *(const uint32_t *)rows2d.contents, bn = *(const uint32_t *)fbufs.contents, un = *(const uint32_t *)ubufs.contents, sn = *(const uint32_t *)sbufs.contents;
                uint64_t hdr[DMSH_POOL_ROW_WORDS] = {MIN(MIN(rn, bn), MIN(un, sn)), rows2d.gpuAddress, fbufs.gpuAddress, ubufs.gpuAddress, sbufs.gpuAddress};
                id<MTLBuffer> hb = [g_dev newBufferWithBytes:hdr length:sizeof hdr options:MTLResourceStorageModeShared];
                memset(ob.contents, 0xff, 32);
                id<MTLCommandBuffer> cb = q_cb(); id<MTLComputeCommandEncoder> en = [cb computeCommandEncoder];
                [en setComputePipelineState:cps]; [en setBuffer:hb offset:0 atIndex:0]; [en setBuffer:ib offset:0 atIndex:1]; [en setBuffer:ob offset:0 atIndex:2];
                [en useResource:rows2d usage:MTLResourceUsageRead]; [en useResource:fbufs usage:MTLResourceUsageRead];
                [en useResource:ubufs usage:MTLResourceUsageRead]; [en useResource:sbufs usage:MTLResourceUsageRead];
                [en useResource:dummy_tbuf(NVN_DPF_FLOAT) usage:MTLResourceUsageRead]; [en useResource:dummy_tbuf(NVN_DPF_UINT) usage:MTLResourceUsageRead];
                if (g_seen_buf) [en useResource:g_seen_buf usage:MTLResourceUsageRead | MTLResourceUsageWrite];
                [en dispatchThreads:MTLSizeMake(1, 1, 1) threadsPerThreadgroup:MTLSizeMake(1, 1, 1)]; [en endEncoding]; [cb commit]; [cb waitUntilCompleted];
                CHECK("evicted sparse buffer first dm_pool_read_1d completed", cb.status == MTLCommandBufferStatusCompleted);
            }
            mtl_sub_begin();
            os_unfair_lock_lock(&g_rmu);
            pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &br); rows2d = br;
            pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_FLOAT, 0, &bf); fbufs = bf;
            pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_UINT, 0, &bu); ubufs = bu;
            os_unfair_lock_unlock(&g_rmu);
            CHECK("evicted sparse wake-up tables commit", mtl_wait(mtl_sub_commit(), 5000000000ull));
            fe = (const uint64_t *)((const uint8_t *)fbufs.contents + DMSH_POOL_HEAD);
            ue = (const uint64_t *)((const uint8_t *)ubufs.contents + DMSH_POOL_HEAD);
            CHECK("evicted sparse buffers woke via TextureBuffer mark with zero [pool-type] logs",
                  !g_treg[tid_f].evicted && !g_treg[tid_u].evicted &&
                  fe[tid_f] != g_dummy_tbuf_rid[NVN_DPF_FLOAT] && ue[tid_u] != g_dummy_tbuf_rid[NVN_DPF_UINT] &&
                  !pool_seen_t(tid_f, MTLTextureType2D) && !pool_seen_t(tid_u, MTLTextureType2D) &&
                  pool_seen_t(tid_f, MTLTextureTypeTextureBuffer) && pool_seen_t(tid_u, MTLTextureTypeTextureBuffer) &&
                  g_pool_tlog_n == tlog0);
            // 5. Genuine 2D read mark on a mapped buffer texture still triggers [pool-type]
            pool_seen_gpu();
            atomic_fetch_or((_Atomic uint32_t *)g_seen_buf.contents + seen_sec(MTLTextureType2D) * POOL_SEEN_WORDS + tid_f / 32, 1u << (tid_f % 32));
            mtl_sub_begin();
            os_unfair_lock_lock(&g_rmu);
            pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &br); rows2d = br;
            os_unfair_lock_unlock(&g_rmu);
            CHECK("genuine [pool-type] table walk commit", mtl_wait(mtl_sub_commit(), 5000000000ull));
            CHECK("genuine 2D read of mapped buffer texture still fires [pool-type]", g_pool_tlog_n == tlog0 + 1);
            CHECK("unmap pages after genuine [pool-type] check", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&u_both));
        }
        mtl_reg_tex(tid_f, NULL, NULL);
        mtl_reg_tex(tid_u, NULL, NULL);
        h_nvnTextureFinalize(&t_uf);
        h_nvnTextureFinalize(&t_uu);
    }

    // 4d. Retired sparse TARGET_BUFFER spanning multiple virtual pages: remapping or unmapping a subset of its pages
    //     via MapVirtual (mtl_alias_drop_range) must drop its cached view and emit a targeted note without bumping g_treg_ep
    //     (own_epoch), without marking it evicted or clearing pool_seen, and without entering g_ghost. The next pool_gpu
    //     rematerializes it immediately (no dummy_tbuf frame, no dm_pool_mark required). Full unmap -> remap also recovers
    //     immediately on remap without dm_pool_mark.
    {
        const int tid_r = 42;
        NVNtexture t_ret;
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetDevice(&tb, &dev);
        h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_BUFFER);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_R32UI);
        h_nvnTextureBuilderSetSize1D(&tb, (int)((2 * pg) / 4));
        h_nvnTextureBuilderSetStorage(&tb, &virt, (ptrdiff_t)(10 * pg));
        CHECK("retired sparse 2-page buffer texture init", h_nvnTextureInitialize(&t_ret, &tb));
        uint64_t ret_ser = ((const tex_t *)&t_ret)->serial;
        mtl_reg_tex(tid_r, (const tex_t *)&t_ret, NULL);
        h_nvnTextureFinalize(&t_ret);

        map_req m2 = { &phys1, 0, (int64_t)(10 * pg), 2 * pg, 0, 0 };
        CHECK("map 2 pages for retired sparse buffer", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&m2));
        __unsafe_unretained id<MTLBuffer> bu = nil;
        mtl_sub_begin();
        os_unfair_lock_lock(&g_rmu);
        pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_UINT, 0, &bu);
        os_unfair_lock_unlock(&g_rmu);
        CHECK("initial retired sparse buffer table commit", mtl_wait(mtl_sub_commit(), 5000000000ull));
        const uint64_t *ue = (const uint64_t *)((const uint8_t *)bu.contents + DMSH_POOL_HEAD);
        CHECK("retired sparse buffer resolves in g_alias without g_ghost",
              g_treg[tid_r].retired && g_treg[tid_r].view && !g_treg[tid_r].evicted && own_peek_ref(ret_ser) == NULL &&
              ue[tid_r] != g_dummy_tbuf_rid[NVN_DPF_UINT]);

        // Unmap only the second page while the first page stays mapped -> triggers mtl_alias_drop_range.
        uint64_t ep0 = g_treg_ep;
        map_req u1 = { NULL, 0, (int64_t)(11 * pg), pg, 0, 0 };
        CHECK("unmap second page of retired sparse buffer", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&u1));
        CHECK("partial page unmap drops cached view without epoch reset or eviction",
              !g_treg[tid_r].view && !g_treg[tid_r].evicted && g_treg_ep == ep0);

        // Next submission materializes the updated live view immediately without dm_pool_mark.
        mtl_sub_begin();
        os_unfair_lock_lock(&g_rmu);
        pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_UINT, 0, &bu);
        os_unfair_lock_unlock(&g_rmu);
        CHECK("post-partial-unmap retired sparse buffer table commit", mtl_wait(mtl_sub_commit(), 5000000000ull));
        ue = (const uint64_t *)((const uint8_t *)bu.contents + DMSH_POOL_HEAD);
        CHECK("retired sparse buffer stays live (not deferred dummy) and out of g_ghost after partial page unmap",
              g_treg[tid_r].view && !g_treg[tid_r].evicted && g_treg_ep == ep0 && own_peek_ref(ret_ser) == NULL &&
              ue[tid_r] != g_dummy_tbuf_rid[NVN_DPF_UINT]);

        // Remap the second page onto phys2 (disjoint physical pages -> NvSparseTbuf staging via sparse_buf_tex_refresh).
        map_req m_p2 = { &phys2, 0, (int64_t)(11 * pg), pg, 0, 0 };
        CHECK("remap second page onto phys2", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&m_p2));
        mtl_sub_begin();
        os_unfair_lock_lock(&g_rmu);
        pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_UINT, 0, &bu);
        os_unfair_lock_unlock(&g_rmu);
        CHECK("post-remap retired sparse buffer table commit", mtl_wait(mtl_sub_commit(), 5000000000ull));
        ue = (const uint64_t *)((const uint8_t *)bu.contents + DMSH_POOL_HEAD);
        CHECK("retired sparse buffer rematerializes immediately after remap without g_ghost",
              g_treg[tid_r].view && !g_treg[tid_r].evicted && own_peek_ref(ret_ser) == NULL &&
              ue[tid_r] != g_dummy_tbuf_rid[NVN_DPF_UINT]);

        // Overwriting an already-mapped page (phys2 -> phys1) goes through mtl_alias_drop_range without an epoch reset.
        uint64_t ep1 = g_treg_ep;
        map_req m_ov = { &phys1, (int64_t)pg, (int64_t)(11 * pg), pg, 0, 0 };
        CHECK("overwrite mapped second page back to phys1", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&m_ov));
        mtl_sub_begin();
        os_unfair_lock_lock(&g_rmu);
        pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_UINT, 0, &bu);
        os_unfair_lock_unlock(&g_rmu);
        CHECK("post-overwrite retired sparse buffer commit", mtl_wait(mtl_sub_commit(), 5000000000ull));
        ue = (const uint64_t *)((const uint8_t *)bu.contents + DMSH_POOL_HEAD);
        CHECK("overwriting a mapped page of a retired sparse buffer avoids epoch reset, eviction, and g_ghost",
              g_treg[tid_r].view && !g_treg[tid_r].evicted && g_treg_ep == ep1 && own_peek_ref(ret_ser) == NULL &&
              ue[tid_r] != g_dummy_tbuf_rid[NVN_DPF_UINT]);

        // Direct sparse_buf_tex_refresh upgrade on a retired buffer texture must not insert it into g_ghost.
        CHECK("remap second page onto phys2 for refresh test", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&m_p2));
        mtl_sub_begin();
        os_unfair_lock_lock(&g_rmu);
        pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_UINT, 0, &bu);
        os_unfair_lock_unlock(&g_rmu);
        CHECK("pre-refresh retired sparse buffer commit", mtl_wait(mtl_sub_commit(), 5000000000ull));
        id<MTLTexture> cur_r = (__bridge id<MTLTexture>)g_treg[tid_r].view;
        dm_guest_write_prepare(p2_mem, pg);
        p2_mem[0] ^= 0x5Au;
        id<MTLTexture> up_r = sparse_buf_tex_refresh(&g_treg[tid_r].t, cur_r, cur_r, 1);
        CHECK("sparse_buf_tex_refresh upgrades retired sparse buffer without inserting into g_ghost",
              up_r != nil && own_peek_ref(ret_ser) == NULL);

        // Unmap all pages -> reverts to deferred dummy with evicted=0; remapping wakes immediately without dm_pool_mark.
        map_req u_all = { NULL, 0, (int64_t)(10 * pg), 2 * pg, 0, 0 };
        CHECK("unmap all pages of retired sparse buffer", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&u_all));
        mtl_sub_begin();
        os_unfair_lock_lock(&g_rmu);
        pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_UINT, 0, &bu);
        os_unfair_lock_unlock(&g_rmu);
        CHECK("fully unmapped retired sparse buffer commit", mtl_wait(mtl_sub_commit(), 5000000000ull));
        ue = (const uint64_t *)((const uint8_t *)bu.contents + DMSH_POOL_HEAD);
        CHECK("fully unmapped retired sparse buffer binds dummy_tbuf without setting evicted",
              !g_treg[tid_r].view && !g_treg[tid_r].evicted && ue[tid_r] == g_dummy_tbuf_rid[NVN_DPF_UINT]);

        CHECK("remap pages after full unmap of retired sparse buffer", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&m2));
        mtl_sub_begin();
        os_unfair_lock_lock(&g_rmu);
        pool_gpu(0, MTLTextureTypeTextureBuffer, NVN_DPF_UINT, 0, &bu);
        os_unfair_lock_unlock(&g_rmu);
        CHECK("post-full-remap retired sparse buffer commit", mtl_wait(mtl_sub_commit(), 5000000000ull));
        ue = (const uint64_t *)((const uint8_t *)bu.contents + DMSH_POOL_HEAD);
        CHECK("retired sparse buffer immediately rematerializes after full unmap+remap without dm_pool_mark",
              g_treg[tid_r].view && !g_treg[tid_r].evicted && own_peek_ref(ret_ser) == NULL &&
              ue[tid_r] != g_dummy_tbuf_rid[NVN_DPF_UINT]);

        CHECK("cleanup unmap for retired sparse buffer", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&u_all));
        mtl_reg_tex(tid_r, NULL, NULL);
    }

    // 5. tex_from_storage allows NVN_TEXTURE_FLAGS_IMAGE on compressed formats (BC1) in sparse pool, rejects uncompressed
    h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetDevice(&tb, &dev);
    h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGB_DXT1);
    h_nvnTextureBuilderSetSize2D(&tb, 64, 64);
    h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_IMAGE);
    h_nvnTextureBuilderSetStorage(&tb, &virt, 0);
    CHECK("BC1 IMAGE texture init", h_nvnTextureInitialize(&t_bc, &tb));
    CHECK("tex_from_storage accepts BC1+IMAGE in sparse pool", tex_from_storage((const tex_t *)&t_bc) == 1);

    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    CHECK("RGBA8 IMAGE texture init", h_nvnTextureInitialize(&t_rgba, &tb));
    CHECK("tex_from_storage rejects RGBA8+IMAGE in sparse pool", tex_from_storage((const tex_t *)&t_rgba) == 0);

    // 6. Cutting across two shadows leaves their outer portions addressable.
    map_req middle = { NULL, 0, (int64_t)(3 * pg), 2 * pg, 0, 0 };
    CHECK("unmap spans the tail and head of two shadows", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&middle));
    CHECK("only outer pages count as shadow bytes", atomic_load(&g_sh_bytes) == 2 * pg);
    CHECK("lowest remaining shadow can be armed", nvn_shadow_arm(sh_va + pg - 1, 1));
    CHECK("shadow lookup skips the gap", !nvn_shadow_arm(sh_va + pg, 2 * pg));
    CHECK("highest remaining shadow can be armed", nvn_shadow_arm(sh_va + 3 * pg, 1));

    map_req unmap = { NULL, 0, (int64_t)(2 * pg), 4 * pg, 0, 0 };
    CHECK("unmap shadowed ranges", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&unmap));
    CHECK("g_sh_bytes returned to 0 after unmap", atomic_load(&g_sh_bytes) == 0);

    // Consecutive requests over one backing range share a shadow. GPU stores
    // can cross the old request boundary, and an unmap can still trim one side.
    map_req adjacent[2] = {
        { &phys1, 0, (int64_t)(2 * pg), pg, 0, 0 },
        { &phys1, (int64_t)pg, (int64_t)(3 * pg), pg, 0, 0 },
    };
    CHECK("map adjacent physical and virtual ranges", h_nvnMemoryPoolMapVirtual(&virt, 2, (const NVNmappingRequest *)adjacent));
    CHECK("adjacent requests use one shadow", ((pool_t *)&virt)->vp->nsh == 1);
    CHECK("combined shadow contains both source ranges", !memcmp(vbase + 2 * pg, p1_mem, 2 * pg));
    mtl_sub_begin();
    mtl_sub_fill(sh_va + pg - 32, 64, 0x5C5C5C5Cu);
    CHECK("GPU write across the former boundary completes", mtl_wait(mtl_sub_commit(), 5000000000ull));
    CHECK("GPU writeback reaches both sides", p1_mem[pg - 1] == 0x5C && p1_mem[pg] == 0x5C);
    map_req tail = { NULL, 0, (int64_t)(3 * pg), pg, 0, 0 };
    CHECK("unmap the tail of a combined shadow", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&tail));
    CHECK("trimming leaves only the first side", atomic_load(&g_sh_bytes) == pg && nvn_shadow_arm(sh_va, pg) && !nvn_shadow_arm(sh_va + pg, pg));
    p1_mem[pg - 1] = 0x91;
    mtl_sub_begin();
    CHECK("CPU write still syncs into the trimmed shadow", vbase[3 * pg - 1] == 0x91);
    CHECK("submission after trimming completes", mtl_wait(mtl_sub_commit(), 5000000000ull));
    CHECK("unmap the remaining side", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&unmap));

    // Cutting the middle of one shadow must retain both ends.
    map_req whole = { &phys1, 0, (int64_t)(2 * pg), 3 * pg, 0, 0 };
    CHECK("map a single three-page shadow", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&whole));
    CHECK("split one shadow by unmapping its middle", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&tail));
    CHECK("split keeps exactly two pages", atomic_load(&g_sh_bytes) == 2 * pg && ((pool_t *)&virt)->vp->nsh == 2);
    CHECK("both sides of the split stay mapped", nvn_shadow_arm(sh_va, pg) && !nvn_shadow_arm(sh_va + pg, pg) && nvn_shadow_arm(sh_va + 2 * pg, pg));
    CHECK("unmap both sides of the split", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&unmap));

    // A new mapping spanning two existing shadows can keep their backing.
    CHECK("map adjacent shadows for remap", h_nvnMemoryPoolMapVirtual(&virt, 2, (const NVNmappingRequest *)mrs));
    void *before = NULL, *after = NULL;
    uint64_t before_off = 0, after_off = 0;
    CHECK("original run resolves", mtl_addr(sh_va, 4 * pg, &before, &before_off));
    id<MTLBuffer> original_run = (__bridge id<MTLBuffer>)before;
    uint64_t old_gen = nvn_sparse_gen(), old_stamp = nvn_dirty_now();
    map_req replace = { &phys2, 0, (int64_t)(3 * pg), 2 * pg, 0, 0 };
    CHECK("remap across both shadows", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&replace));
    CHECK("remap keeps the existing run buffer", mtl_addr(sh_va, 4 * pg, &after, &after_off) &&
          after == (__bridge void *)original_run && before_off == after_off);
    CHECK("remap updates sparse texture generation", nvn_sparse_since(&virt, sh_va + pg, 2 * pg, old_gen, old_stamp));
    CHECK("remap copies only the replaced span", !memcmp(vbase + 2 * pg, p1_mem, pg) &&
          !memcmp(vbase + 3 * pg, p2_mem, 2 * pg) && !memcmp(vbase + 5 * pg, p2_mem + pg, pg));
    uint8_t old_source = p1_mem[pg];
    mtl_sub_begin();
    mtl_sub_fill(sh_va + pg, 4, 0x75757575u);
    CHECK("GPU write through remapped run completes", mtl_wait(mtl_sub_commit(), 5000000000ull));
    CHECK("remapped run writes back to the new source", p2_mem[0] == 0x75 && p1_mem[pg] == old_source);
    CHECK("unmap the remapped shadows", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&unmap));

    // 6b. Unrelated pool write advances nvn_dirty_now() without advancing nvn_dirty_shadow_writes(),
    // while a subsequent CPU write to the shadowed physical page still bumps nvn_dirty_shadow_writes() and syncs cleanly.
    {
        uint8_t *other_mem = mmap(NULL, 2 * pg, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
        NVNmemoryPool other_pool;
        init_pool(&dev, &other_pool, other_mem, 2 * pg, NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
        map_req one = { &phys1, 0, (int64_t)(2 * pg), pg, 0, 0 };
        CHECK("map one shadow for unrelated-fault skip check", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&one));
        uint64_t d0 = nvn_dirty_now(), sw0 = nvn_dirty_shadow_writes();
        nvn_dirty_protect(other_mem, pg);
        other_mem[0] = 0x7a;   // unrelated pool (never shadowed)
        CHECK("unrelated pool fault moved nvn_dirty_now without moving shadow_writes", nvn_dirty_now() > d0 && nvn_dirty_shadow_writes() == sw0);
        nvn_shadow_sync();   // fast-path no-op
        p1_mem[32] = 0x6c;
        CHECK("shadowed physical page fault bumped shadow_writes", nvn_dirty_shadow_writes() > sw0);
        nvn_shadow_sync();
        CHECK("shadow sync copied updated byte after unrelated-fault skip", vbase[2 * pg + 32] == 0x6c);
        CHECK("unmap shadow after unrelated-fault skip check", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&unmap));
        h_nvnMemoryPoolFinalize(&other_pool);
        munmap(other_mem, 2 * pg);
    }

    // 6c. Shadow snapshot reclamation (nvn_shadow_trim), exact g_sh_snap_bytes accounting, cold g_gml aging + unarmed writeback wake-up,
    //     and g_gml coalescing + fast repeated gml_take at Cyberpunk-like scale (2,000 disjoint learned ranges).
    {
        uint64_t shb0 = 0, shs0 = 0;
        nvn_shadow_stats(&shb0, &shs0);
        CHECK("snap bytes start at 0 with no shadows mapped", shb0 == 0 && shs0 == 0);

        // Map two disjoint shadows with a gap: phys1 at +2*pg..+4*pg, phys2 at +6*pg..+8*pg
        map_req two[2] = {
            { &phys1, 0, (int64_t)(2 * pg), 2 * pg, 0, 0 },
            { &phys2, 0, (int64_t)(6 * pg), 2 * pg, 0, 0 },
        };
        CHECK("map two disjoint shadows for snap trim and gml aging", h_nvnMemoryPoolMapVirtual(&virt, 2, (const NVNmappingRequest *)two));
        uint64_t va1 = (uint64_t)(uintptr_t)(vbase + 2 * pg);
        uint64_t va2 = (uint64_t)(uintptr_t)(vbase + 6 * pg);

        // Explicit GPU fill arms shadow 0; trim refuses while fence is in flight, then reclaims once completed + idle.
        mtl_sub_begin();
        mtl_sub_fill(va1, 64, 0xCAFEBABEu);
        uint64_t f_fill = mtl_sub_commit();
        nvn_shadow_stats(&shb0, &shs0);
        CHECK("GPU fill allocated snap bytes", shb0 == 4 * pg && shs0 >= pg);
        CHECK("trim does not free snap while its fence is still in flight", nvn_shadow_trim(f_fill - 1, g_sub_serial + 500, 256) == 0);
        CHECK("GPU fill completed", mtl_wait(f_fill, 5000000000ull));
        CHECK("trim keeps recently armed snap before idle threshold", nvn_shadow_trim(g_done, g_sub_serial, 256) == 0);
        uint64_t freed_snap = nvn_shadow_trim(g_done, g_sub_serial + 300, 256);
        nvn_shadow_stats(&shb0, &shs0);
        CHECK("trim reclaimed completed idle snap bytes down to 0", freed_snap >= pg && shs0 == 0 && ((pool_t *)&virt)->vp->sh[0].snap == NULL);

        // After snap reclamation, a CPU write syncs directly into shadow without losing the completed GPU fill.
        p1_mem[512] = 0x5E;
        mtl_sub_begin();
        uint32_t w_fill = 0; memcpy(&w_fill, vbase + 2 * pg, 4);
        CHECK("completed GPU fill survived snap trim + CPU sync", w_fill == 0xCAFEBABEu && vbase[2 * pg + 512] == 0x5E);
        CHECK("CPU sync after snap trim keeps snap at 0", atomic_load(&g_sh_snap_bytes) == 0);
        CHECK("post-trim submission completed", mtl_wait(mtl_sub_commit(), 5000000000ull));

        // g_gml_insert_locked coalesces adjacent/overlapping intervals in sorted order.
        pthread_mutex_lock(&g_gml_mu);
        g_gml_n = 0; g_gml_over = 0; g_gml_stable = GML_STABLE; g_gml_gen++;
        CHECK("insert va2 first", gml_insert_locked(va2, va2 + 2 * pg, g_sub_serial) == 1);
        CHECK("insert second half of va1", gml_insert_locked(va1 + pg, va1 + 2 * pg, g_sub_serial) == 1);
        CHECK("insert first half of va1 merges adjacently", gml_insert_locked(va1, va1 + pg, g_sub_serial) == 1 && g_gml_n == 2 && g_gml_lo[0] == va1 && g_gml_hi[0] == va1 + 2 * pg);
        CHECK("re-inserting subrange returns 0 (already known)", gml_insert_locked(va1 + 64, va1 + 128, g_sub_serial) == 0 && g_gml_n == 2);
        // Age va1 past GML_ARM_IDLE so va1 is cold while va2 stays hot.
        g_gml_last_sub[0] = 1;
        g_gml_last_sub[1] = g_sub_serial + 500;
        g_gml_gen++;
        pthread_mutex_unlock(&g_gml_mu);

        // Advance sub serial so va1 is cold (> GML_ARM_IDLE) while va2 is hot.
        g_sub_serial += 500;
        mtl_sub_begin();
        id<MTLBuffer> map2 = [g_dev newBufferWithLength:3 * DMSH_GMEM_MAP_ENTRY options:MTLResourceStorageModeShared];
        uint64_t *t2 = map2.contents;
        memset(t2, 0, map2.length);
        t2[DMSH_GMEM_MAP_ENTRY / 8] = va1; t2[DMSH_GMEM_MAP_ENTRY / 8 + 1] = va1 + 2 * pg;
        t2[2 * DMSH_GMEM_MAP_ENTRY / 8] = va2; t2[2 * DMSH_GMEM_MAP_ENTRY / 8 + 1] = va2 + 2 * pg;
        (void)gml_take(map2);
        CHECK("cold g_gml range was not armed while hot g_gml range was armed", ((pool_t *)&virt)->vp->sh[0].snap == NULL && ((pool_t *)&virt)->vp->sh[1].snap != NULL);
        // Cold range va1 wakes up and writes on the GPU: writeback must still land in physical memory without dropping,
        // and gml_read must refresh va1 back to hot so the next submission arms it.
        ((uint32_t *)g_gml_last->b.contents)[0] = 1u << 1;
        vbase[2 * pg + 2048] = 0xD3;
        CHECK("cold wake-up submission completed", mtl_wait(mtl_sub_commit(), 5000000000ull));
        CHECK("unarmed cold shadow writeback still landed in physical memory", p1_mem[2048] == 0xD3);
        mtl_sub_begin();
        (void)gml_take(map2);
        CHECK("cold g_gml range woke up to hot and armed on next submission", ((pool_t *)&virt)->vp->sh[0].snap != NULL);
        CHECK("wake-up re-arm submission completed", mtl_wait(mtl_sub_commit(), 5000000000ull));

        // Scale/dedup test: 2,000 disjoint learned g_gml ranges x 200 gml_take calls in one submission must
        // snapshot/arm/note once (g_gml_snap_key unchanged after call 1) while still invalidating overlapping bound UBOs.
        pthread_mutex_lock(&g_gml_mu);
        g_gml_n = 0; g_gml_over = 0; g_gml_stable = GML_STABLE;
        for (int i = 0; i < 2000; i++) {
            uint64_t lo = 0x7000000000ull + (uint64_t)i * 0x100000ull;
            gml_insert_locked(lo, lo + 0x40000ull, g_sub_serial);
        }
        pthread_mutex_unlock(&g_gml_mu);
        mtl_sub_begin();
        uint64_t target_ubo = 0x7000000000ull + 1500ull * 0x100000ull + 0x1000ull;
        uint64_t miss_ubo = 0x7000000000ull + 1500ull * 0x100000ull + 0x80000ull;
        S.ubo[0][3] = (p_bind_buf){ .addr = target_ubo, .size = 256 };
        S.ubo[0][4] = (p_bind_buf){ .addr = miss_ubo, .size = 256 };
        uint64_t ugen_hit0 = g_ubo_sgen[0][3], ugen_miss0 = g_ubo_sgen[0][4];
        (void)gml_take(map2);
        uint64_t snap_key_after_first = g_gml_snap_key;
        for (int call = 1; call < 200; call++) (void)gml_take(map2);
        CHECK("2000 learned g_gml ranges x 200 gml_take calls invalidated only overlapping UBO", g_ubo_sgen[0][3] > ugen_hit0 && g_ubo_sgen[0][4] == ugen_miss0);
        CHECK("200 repeated gml_take calls in one submission reused snapshot/sbw/arm state", g_gml_snap_n == 2000 && g_gml_snap_key == snap_key_after_first && g_gml_arm_sub == g_sub_serial && g_gml_sbw_pgen == g_pend_gen);
        S.ubo[0][3] = (p_bind_buf){0}; S.ubo[0][4] = (p_bind_buf){0};
        CHECK("scale test submission completed", mtl_wait(mtl_sub_commit(), 5000000000ull));

        // Reset g_gml and unmap both shadows; verify snap bytes return to 0.
        pthread_mutex_lock(&g_gml_mu); g_gml_n = 0; g_gml_over = 0; g_gml_gen++; pthread_mutex_unlock(&g_gml_mu);
        map_req unmap_all = { NULL, 0, (int64_t)(2 * pg), 6 * pg, 0, 0 };
        CHECK("unmap all shadows after 6c", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&unmap_all));
        nvn_shadow_stats(&shb0, &shs0);
        CHECK("shadow and snap bytes both returned to 0", shb0 == 0 && shs0 == 0);
    }

    // 6d. In-flight GPU write coherence for wb_locked, nvn_shadow_sync, and fresh vshadow_map:
    //   - wb_locked must call nvn_dirty_gpu_written on modified physical spans so other shadows and non-shadowed readers see it;
    //   - nvn_shadow_sync must wait for overlapping in-flight GPU writes to e->src before copying and advancing e->stamp;
    //   - a fresh vshadow_map (over == 0) while a GPU write to src is in flight must sync the completed bytes on the next submission.
    {
        // (1) wb_locked propagation to both a non-shadowed dirty span and a second misaligned shadow over phys1
        map_req twin[2] = {
            { &phys1, 0, (int64_t)(2 * pg), pg, 0, 0 },
            { &phys1, 0, (int64_t)(6 * pg), pg, 0, 0 },
        };
        CHECK("map two misaligned shadows over the same physical page", h_nvnMemoryPoolMapVirtual(&virt, 2, (const NVNmappingRequest *)twin));
        uint64_t st_phys = nvn_dirty_now();
        nvn_dirty_protect(p1_mem, pg);
        mtl_sub_begin();
        mtl_sub_fill((uint64_t)(uintptr_t)(vbase + 2 * pg), 64, 0x42424242u);
        CHECK("GPU fill to shadow A completed", mtl_wait(mtl_sub_commit(), 5000000000ull));
        CHECK("wb_locked wrote back to physical memory and dirtied physical page",
              p1_mem[0] == 0x42 && nvn_dirty_since(p1_mem, pg, st_phys) == 1);
        mtl_sub_begin();   // nvn_shadow_sync propagates physical writeback to shadow B
        uint32_t sb_val = 0; memcpy(&sb_val, vbase + 6 * pg, 4);
        CHECK("wb_locked writeback propagated to second shadow mapping over same physical memory", sb_val == 0x42424242u);
        CHECK("post-propagation submission completed", mtl_wait(mtl_sub_commit(), 5000000000ull));
        map_req unmap_twin[2] = {
            { NULL, 0, (int64_t)(2 * pg), pg, 0, 0 },
            { NULL, 0, (int64_t)(6 * pg), pg, 0, 0 },
        };
        CHECK("unmap twin shadows", h_nvnMemoryPoolMapVirtual(&virt, 2, (const NVNmappingRequest *)unmap_twin));

        // (2) In-flight OP_COPY_B2B into e->src racing nvn_shadow_sync AND racing a fresh vshadow_map (over == 0)
        const size_t big_len = 16u << 20;
        uint8_t *dsrc = mmap(NULL, big_len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
        uint8_t *ddst = mmap(NULL, big_len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
        uint8_t *ksrc = mmap(NULL, 2 * pg, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
        CHECK("allocated in-flight B2B test buffers", dsrc != MAP_FAILED && ddst != MAP_FAILED && ksrc != MAP_FAILED);
        memset(dsrc, 0x11, big_len); memset(ddst, 0, big_len); memset(ksrc, 0xAB, 2 * pg);
        NVNmemoryPool p_dsrc, p_ddst, p_ksrc;
        init_pool(&dev, &p_dsrc, dsrc, big_len, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
        init_pool(&dev, &p_ddst, ddst, big_len, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
        init_pool(&dev, &p_ksrc, ksrc, 2 * pg, NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);

        // Zero both physical targets; map phys1 BEFORE Sub 1 (tests nvn_shadow_sync), leave phys2 unmapped until AFTER Sub 1 commits (tests fresh vshadow_map).
        dm_guest_write_prepare(p1_mem, pg); memset(p1_mem, 0, pg);
        dm_guest_write_prepare(p2_mem, pg); memset(p2_mem, 0, pg);
        map_req m_p1 = { &phys1, 0, (int64_t)(2 * pg), pg, 0, 0 };
        map_req m_p2 = { &phys2, 0, (int64_t)(6 * pg), pg, 0, 0 };
        CHECK("map phys1 shadow before in-flight B2B", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&m_p1));
        CHECK("phys1 shadow starts zeroed", vbase[2 * pg] == 0);

        enum { N_DUMMY = 6 };
        uint8_t b2b_cmd[(N_DUMMY + 2) * 32 + 8];
        size_t pos = 0;
        op_hdr hc = {.op = OP_COPY_B2B, .size = 32}, he = {.op = OP_END, .size = 8};
        for (int i = 0; i < N_DUMMY; i++) {
            uint64_t s = (uint64_t)(uintptr_t)dsrc, d = (uint64_t)(uintptr_t)ddst, n = big_len;
            memcpy(b2b_cmd + pos, &hc, 8); memcpy(b2b_cmd + pos + 8, &s, 8); memcpy(b2b_cmd + pos + 16, &d, 8); memcpy(b2b_cmd + pos + 24, &n, 8); pos += 32;
        }
        uint64_t s1 = (uint64_t)(uintptr_t)ksrc, d1 = (uint64_t)(uintptr_t)p1_mem, n1 = pg;
        uint64_t s2 = (uint64_t)(uintptr_t)ksrc, d2 = (uint64_t)(uintptr_t)p2_mem, n2 = pg;
        memcpy(b2b_cmd + pos, &hc, 8); memcpy(b2b_cmd + pos + 8, &s1, 8); memcpy(b2b_cmd + pos + 16, &d1, 8); memcpy(b2b_cmd + pos + 24, &n1, 8); pos += 32;
        memcpy(b2b_cmd + pos, &hc, 8); memcpy(b2b_cmd + pos + 8, &s2, 8); memcpy(b2b_cmd + pos + 16, &d2, 8); memcpy(b2b_cmd + pos + 24, &n2, 8); pos += 32;
        memcpy(b2b_cmd + pos, &he, 8);

        // Sub 1: commit WITHOUT waiting so the GPU copies into p1_mem and p2_mem are still in flight.
        mtl_sub_begin();
        mtl_exec(b2b_cmd);
        uint64_t f_b2b = mtl_sub_commit();

        // Map phys2 onto a fresh unmapped virtual range (over == 0) while Sub 1 is in flight.
        CHECK("fresh vshadow_map during in-flight B2B succeeded", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&m_p2));

        // Sub 2 immediately after Sub 1: nvn_shadow_sync must drain the overlapping GPU writes and populate BOTH shadows with 0xAB.
        mtl_sub_begin();
        CHECK("nvn_shadow_sync waited for in-flight B2B into existing shadow source", vbase[2 * pg] == 0xAB && vbase[3 * pg - 1] == 0xAB);
        CHECK("nvn_shadow_sync synced completed B2B bytes into freshly mapped shadow", vbase[6 * pg] == 0xAB && vbase[7 * pg - 1] == 0xAB);
        CHECK("Sub 1 and Sub 2 completed", mtl_wait(f_b2b, 5000000000ull) && mtl_wait(mtl_sub_commit(), 5000000000ull));

        // (3) Commit landing between mtl_active_fence()'s reads during fresh vshadow_map:
        // Sub 3 encodes B2B into p2_mem (b2b_flush stamps p2_mem while it still holds 0x00), then commits right inside mtl_active_fence().
        CHECK("unmap in-flight B2B shadows before commit-between-reads test", h_nvnMemoryPoolMapVirtual(&virt, 2, (const NVNmappingRequest *)unmap_twin));
        mtl_drain();
        dm_guest_write_prepare(p1_mem, pg); memset(p1_mem, 0, pg);
        dm_guest_write_prepare(p2_mem, pg); memset(p2_mem, 0, pg);
        mtl_sub_begin();
        mtl_exec(b2b_cmd);
        g_race_commit_fence = 0;
        g_active_fence_between = commit_between_active_fence_reads;
        CHECK("fresh vshadow_map with commit between mtl_active_fence reads succeeded", h_nvnMemoryPoolMapVirtual(&virt, 1, (const NVNmappingRequest *)&m_p2));
        CHECK("commit-between-reads hook fired during vshadow_map", g_active_fence_between == NULL && g_race_commit_fence != 0);
        mtl_sub_begin();
        CHECK("nvn_shadow_sync synced completed B2B bytes after commit between mtl_active_fence reads",
              p2_mem[0] == 0xAB && vbase[6 * pg] == 0xAB && vbase[7 * pg - 1] == 0xAB);
        CHECK("commit-between-reads submissions completed", mtl_wait(g_race_commit_fence, 5000000000ull) && mtl_wait(mtl_sub_commit(), 5000000000ull));

        CHECK("unmap in-flight B2B shadows", h_nvnMemoryPoolMapVirtual(&virt, 2, (const NVNmappingRequest *)unmap_twin));
        h_nvnMemoryPoolFinalize(&p_dsrc); h_nvnMemoryPoolFinalize(&p_ddst); h_nvnMemoryPoolFinalize(&p_ksrc);
        mtl_drain();
        munmap(dsrc, big_len); munmap(ddst, big_len); munmap(ksrc, 2 * pg);
    }

    // 7. bind_handles_ex & BindTexturesDeferred >32 handles (49 handles)
    NVNcommandBuffer cmd; NVNmemoryPool cpool;
    uint8_t *cmem = calloc(1, 64 << 10);
    init_pool(&dev, &cpool, cmem, 64 << 10, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    h_nvnCommandBufferInitialize(&cmd, &dev);
    uint8_t ctl_mem[4096];
    h_nvnCommandBufferAddCommandMemory(&cmd, &cpool, 0, 64 << 10);
    h_nvnCommandBufferAddControlMemory(&cmd, ctl_mem, sizeof ctl_mem);
    NVNtextureHandle handles[49];
    for (size_t i = 0; i < 49; i++) handles[i] = i + 100;
    h_nvnCommandBufferBeginRecording(&cmd);
    h_nvnCommandBufferBindTextures(&cmd, NVN_SHADER_STAGE_FRAGMENT, 0, 49, handles);
    NVNcommandHandle ch = h_nvnCommandBufferEndRecording(&cmd);
    mtl_sub_begin();
    memset(S.tex[1], 0, sizeof S.tex[1]);
    uint8_t *lin = nvn_rec_linear(ch, NULL);
    mtl_exec(lin); free(lin);
    int all49 = 1; for (size_t i = 0; i < 49; i++) if (S.tex[1][i] != i + 100) all49 = 0;
    CHECK("BindTextures 49 handles replayed across split records", all49);
    // Deferred bind >32 handles: mutate array after recording, before replay
    h_nvnCommandBufferBeginRecording(&cmd);
    h_nvnCommandBufferBindTexturesDeferred(&cmd, NVN_SHADER_STAGE_VERTEX, 0, 49, handles);
    NVNcommandHandle ch_def = h_nvnCommandBufferEndRecording(&cmd);
    for (size_t i = 0; i < 49; i++) handles[i] = i + 500;
    memset(S.tex[0], 0, sizeof S.tex[0]);
    lin = nvn_rec_linear(ch_def, NULL);
    mtl_exec(lin); free(lin);
    int def49 = 1; for (size_t i = 0; i < 49; i++) if (S.tex[0][i] != i + 500) def49 = 0;
    CHECK("BindTexturesDeferred 49 handles read updated handles at replay", def49);

    // 8. Geometry GPU-only scratch pool: reuses multiple blocks across geo_big_reset, trims completed blocks on memory pressure
    uint64_t made0 = g_gb_made;
    uint64_t a1 = geo_big_take(40ull << 20);
    uint64_t a2 = geo_big_take(40ull << 20);   // spills into 2nd 64 MB block
    CHECK("two 40 MB takes allocated 2 private blocks", g_gb_made == made0 + 2 && a1 != a2);
    geo_big_reset();
    uint64_t b1 = geo_big_take(40ull << 20);
    uint64_t b2 = geo_big_take(40ull << 20);
    CHECK("geo_big_reset reused BOTH blocks without allocating", g_gb_made == made0 + 2 && ((b1 == a1 && b2 == a2) || (b1 == a2 && b2 == a1)));
    uint64_t f3 = mtl_sub_commit();
    CHECK("scratch submission completed", mtl_wait(f3, 5000000000ull));
    unsigned trimmed = 0;
    uint64_t freed = geo_big_trim(0, &trimmed);
    CHECK("geo_big_trim(0) reclaimed completed geometry scratch blocks", trimmed == 2 && freed == (128ull << 20) && g_gb_live_bytes == 0);

    // Cleanup and verify resource_vis drops sparse alias flag
    h_nvnMemoryPoolFinalize(&cpool); free(cmem);
    h_nvnMemoryPoolFinalize(&virt);
    h_nvnMemoryPoolFinalize(&phys1);
    h_nvnMemoryPoolFinalize(&phys2);
    h_nvnMemoryPoolFinalize(&phys_noacc);
    CHECK("resource_vis cleared sparse alias after Finalize", g_sparse_n == 0);
    munmap(raw_noacc, 8 * pg);
    munmap(raw_cpu, 12 * pg);

    printf("t_sparse_shadow: %d/%d checks passed\n", checks - failed, checks);
    return failed ? 1 : 0;
}
