// Sparse virtual pool 4 MiB segmentation, cross-segment REACH_SPAN lookups, NVNbuffer-bounded MTL_LEN_UNKNOWN,
// lazy physical-pool MTLBuffer materialization, block-linear texture-only sparse segment exclusion from gmem_map,
// and residency-budget-triggered trimming (GitHub issue #3940).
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
static void finish(void) { CHECK("submission completes", mtl_wait(mtl_sub_commit(), 5000000000ull)); CHECK("GPU has no submission error", !mtl_last_commit_error()); }
static uint8_t *pages(size_t sz) { uint8_t *m = mmap(NULL, sz, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0); if (m == MAP_FAILED) abort(); return m; }
static void pool_init_sz(pool_t *p, uint8_t *mem, size_t sz, uint32_t flags) {
    memset(p, 0, sizeof *p);
    pool_builder_t pb = {.mem = mem, .size = sz, .flags = flags};
    if (!h_nvnMemoryPoolInitialize((NVNmemoryPool *)p, (const NVNmemoryPoolBuilder *)&pb)) abort();
}
static int map_req1(pool_t *virt, pool_t *phys, uint64_t voff, uint64_t poff, uint64_t size) {
    map_req r = {.phys = (NVNmemoryPool *)phys, .poff = (int64_t)poff, .voff = (int64_t)voff, .size = size};
    return h_nvnMemoryPoolMapVirtual((NVNmemoryPool *)virt, 1, (const NVNmappingRequest *)&r);
}
static int in_table(uint64_t addr) {
    id<MTLBuffer> t = gmem_map();
    const uint8_t *e = (const uint8_t *)t.contents;
    for (int k = 1; k < DMSH_GMEM_MAP_ENTRIES; k++) {
        uint64_t r[2]; memcpy(r, e + (size_t)k * DMSH_GMEM_MAP_ENTRY, sizeof r);
        if (r[0] <= addr && addr < r[1]) return 1;
    }
    return 0;
}
static int count_span_entries(void) {
    int c = 0;
    pthread_mutex_lock(&g_mu);
    for (int i = 0; i < g_npool; i++) if (g_pools[i].reach == REACH_SPAN) c++;
    pthread_mutex_unlock(&g_mu);
    return c;
}
static int gpu_fill_ok(uint64_t addr, uint64_t len, uint8_t val) {
    void *mb = NULL; uint64_t mo = 0, gpu = 0;
    if (!mtl_gpu_addr(addr, len, &mb, &mo, &gpu)) return 0;
    id<MTLBuffer> b = (__bridge id<MTLBuffer>)mb;
    if (!b || mo + len > b.length || (uint64_t)(uintptr_t)b.contents + mo != addr || gpu != b.gpuAddress + mo) return 0;
    id<MTLCommandBuffer> cb = q_cb();
    id<MTLBlitCommandEncoder> ce = [cb blitCommandEncoder];
    [ce fillBuffer:b range:NSMakeRange(mo, len) value:val];
    [ce endEncoding]; [cb commit]; [cb waitUntilCompleted];
    if (cb.status != MTLCommandBufferStatusCompleted) return 0;
    const uint8_t *p = (const uint8_t *)(uintptr_t)addr;
    for (uint64_t i = 0; i < len; i++) if (p[i] != val) return 0;
    return 1;
}
enum { SEG = 4u << 20, PHYS = 0x18c, VIRT_GPU = 0x2a1 };

int main(void) { @autoreleasepool {
    mtl_init();
    const uint64_t MB = 1ull << 20;

    // 1. Lazy MTLBuffer creation for PHYSICAL pools
    {
        uint8_t *m = pages(SEG);
        pool_t phys; pool_init_sz(&phys, m, SEG, PHYS);
        pthread_mutex_lock(&g_mu);
        int i = pool_peek((uint64_t)(uintptr_t)m);
        CHECK("physical pool starts with no eager MTLBuffer", i >= 0 && g_pools[i].buf == nil && !g_pools[i].res);
        pthread_mutex_unlock(&g_mu);
        void *mb = NULL; uint64_t mo = 0;
        CHECK("direct lookup materializes physical pool on demand", mtl_addr((uint64_t)(uintptr_t)m + 4096, 4096, &mb, &mo) && mb && mo == 4096);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&phys);
        mtl_drain(); munmap(m, SEG);
    }

    // 2. 4 MiB sparse segmentation, VRUN_SEG alignment, cross-segment REACH_SPAN, and NVNbuffer-bounded MTL_LEN_UNKNOWN
    {
        uint8_t *p0m = pages(SEG), *p1m = pages(SEG), *p2m = pages(SEG);
        pool_t p0, p1, p2, virt;
        pool_init_sz(&p0, p0m, SEG, PHYS);
        pool_init_sz(&p1, p1m, SEG, PHYS);
        pool_init_sz(&p2, p2m, SEG, PHYS);
        pool_init_sz(&virt, NULL, 64 * MB, VIRT_GPU);
        uint64_t va = (uint64_t)h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&virt);
        CHECK("sparse virtual reservation aligns to VRUN_SEG (4 MiB)", va && !(va & (SEG - 1)));

        // Sub-4 MiB adjacent mappings inside segment 0 merge into one segment
        CHECK("map seg0 first half", map_req1(&virt, &p0, 0, 0, 2 * MB));
        CHECK("map seg0 second half", map_req1(&virt, &p0, 2 * MB, 2 * MB, 2 * MB));
        CHECK("adjacent mappings inside same 4 MiB bucket merge", virt.vp->nrun == 1 && virt.vp->run[0].lo == 0 && virt.vp->run[0].hi == SEG);

        // Materialize segment 0 via direct lookup
        void *b0_before = NULL; uint64_t o0 = 0;
        CHECK("lookup inside seg0 succeeds", mtl_addr(va + 0x1000, 0x1000, &b0_before, &o0) && b0_before);

        // Mapping segment 1 and segment 2 leaves segment 0 untouched
        CHECK("map seg1", map_req1(&virt, &p1, SEG, 0, SEG));
        CHECK("map seg2", map_req1(&virt, &p2, 2 * SEG, 0, SEG));
        CHECK("three 4 MiB buckets stay three separate runs", virt.vp->nrun == 3);
        void *b0_after = NULL;
        CHECK("seg0 keeps identical MTLBuffer after adjacent seg1/seg2 maps", mtl_addr(va + 0x1000, 0x1000, &b0_after, &o0) && b0_after == b0_before);

        // Contiguous helpers span all 3 segments (12 MiB)
        uint64_t slo = 0, shi = 0;
        CHECK("mtl_addr_known spans across 4 MiB segments", mtl_addr_known(va + 2 * MB, 8 * MB));
        CHECK("nvn_host_readable spans across 4 MiB segments", nvn_host_readable(va + 2 * MB, 8 * MB));
        CHECK("mtl_pool_span returns full contiguous mapped span", mtl_pool_span(va + 2 * MB, &slo, &shi) && slo == va && shi == va + 3 * SEG);

        // Small NVNbuffer inside segment 0: MTL_LEN_UNKNOWN stays inside segment 0 (no REACH_SPAN)
        NVNbuffer small_buf, big_buf;
        buf_builder_t bb0 = {.pool = &virt, .off = 0, .size = 64 * 1024};
        buf_builder_t bb1 = {.pool = &virt, .off = 2 * MB, .size = 8 * MB};
        CHECK("small NVNbuffer init", h_nvnBufferInitialize(&small_buf, (const NVNbufferBuilder *)&bb0));
        CHECK("8 MiB cross-segment NVNbuffer init", h_nvnBufferInitialize(&big_buf, (const NVNbufferBuilder *)&bb1));

        void *ub = NULL; uint64_t uo = 0, ug = 0, ulen = 0;
        CHECK("MTL_LEN_UNKNOWN inside small NVNbuffer stays in seg0", mtl_gpu_addr_len_why(va + 0x2000, MTL_LEN_UNKNOWN, &ub, &uo, &ug, &ulen, "test-small") && ub == b0_before && ulen == SEG && count_span_entries() == 0);
        // Second call hits t_pc lock-free
        const pc_ent *pc = pc_get(va + 0x2000, MTL_LEN_UNKNOWN);
        CHECK("small NVNbuffer MTL_LEN_UNKNOWN caches REACH_END in t_pc", pc && pc->buf == (__bridge id<MTLBuffer>)b0_before && pc->reach == REACH_END);

        // MTL_LEN_UNKNOWN inside 8 MiB NVNbuffer creates an 8 MiB REACH_SPAN (not 12 MiB!)
        CHECK("MTL_LEN_UNKNOWN inside 8 MiB NVNbuffer creates bounded REACH_SPAN", mtl_gpu_addr_len_why(va + 2 * MB + 0x1000, MTL_LEN_UNKNOWN, &ub, &uo, &ug, &ulen, "test-8m") && ulen == 8 * MB && uo == 0x1000 && count_span_entries() == 1);
        void *span_b = ub;
        CHECK("GPU fill across 4 MiB boundary through REACH_SPAN writes both physical pools", gpu_fill_ok(va + SEG - 4096, 8192, 0xab));
        CHECK("p0 tail received GPU fill", p0m[SEG - 1] == 0xab && p1m[0] == 0xab);

        // Unbuffered MTL_LEN_UNKNOWN past big_buf (at 10 MiB, inside seg2) stays in seg2 (no successor)
        CHECK("unbuffered MTL_LEN_UNKNOWN in final segment stays in seg2", mtl_gpu_addr_len_why(va + 10 * MB, MTL_LEN_UNKNOWN, &ub, &uo, &ug, &ulen, "test-tail") && ulen == SEG);

        // gmem_map emits resident REACH_SPAN so interior seg1 is never materialized or wired, while keeping exact 2 MiB hints
        id<MTLBuffer> gm = gmem_map();
        const uint8_t *gmt = (const uint8_t *)gm.contents;
        int n_entries = 0;
        for (int k = 1; k < DMSH_GMEM_MAP_ENTRIES; k++) {
            uint64_t r[2]; memcpy(r, gmt + (size_t)k * DMSH_GMEM_MAP_ENTRY, sizeof r);
            if (r[0] < r[1] && r[0] >= va && r[1] <= va + 3 * SEG) n_entries++;
        }
        CHECK("gmem_map covers 3 segments using resident REACH_SPAN", n_entries == 3 && in_table(va + SEG + 4096));
        pthread_mutex_lock(&g_mu);
        int i1_mid = pool_peek(va + SEG);
        CHECK("interior seg1 strictly inside REACH_SPAN stays unmaterialized and non-resident", i1_mid >= 0 && !g_pools[i1_mid].buf && !g_pools[i1_mid].res);
        pthread_mutex_unlock(&g_mu);
        // Direct lookup inside unmaterialized seg1 reuses the resident REACH_SPAN instead of wiring seg1
        void *mid_b = NULL; uint64_t mid_o = 0;
        CHECK("direct lookup inside seg1 reuses resident REACH_SPAN", mtl_addr(va + SEG + 0x1000, 0x1000, &mid_b, &mid_o) && mid_b == span_b);
        pthread_mutex_lock(&g_mu);
        i1_mid = pool_peek(va + SEG);
        CHECK("seg1 remains unmaterialized after interior direct lookup", i1_mid >= 0 && !g_pools[i1_mid].buf && !g_pools[i1_mid].res);
        pthread_mutex_unlock(&g_mu);
        uint64_t c0 = va >> DMSH_GMEM_HINT_SHIFT, c2 = (va + SEG) >> DMSH_GMEM_HINT_SHIFT;
        uint32_t h0, h2;
        memcpy(&h0, gmt + (c0 % DMSH_GMEM_MAP_ENTRIES) * DMSH_GMEM_MAP_ENTRY + 24, sizeof h0);
        memcpy(&h2, gmt + (c2 % DMSH_GMEM_MAP_ENTRIES) * DMSH_GMEM_MAP_ENTRY + 24, sizeof h2);
        CHECK("4 MiB aligned segments and interior REACH_SPAN get exact O(1) 2 MiB gmem_map hints", (h0 / DMSH_GMEM_MAP_ENTRIES) == c0 && (h2 / DMSH_GMEM_MAP_ENTRIES) == c2);

        // Unmapping seg1 invalidates overlapping REACH_SPAN while preserving seg0 and seg2
        CHECK("unmap seg1", map_req1(&virt, NULL, SEG, 0, SEG));
        CHECK("unmapping seg1 removes overlapping REACH_SPAN", count_span_entries() == 0);
        CHECK("seg0 stays untouched after seg1 unmap", mtl_addr(va + 0x1000, 0x1000, &b0_after, &o0) && b0_after == b0_before);
        CHECK("mtl_addr_known rejects gap across unmapped seg1", !mtl_addr_known(va + 2 * MB, 8 * MB));

        h_nvnBufferFinalize(&small_buf);
        h_nvnBufferFinalize(&big_buf);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p0);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p1);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p2);
        mtl_drain();
        munmap(p0m, SEG); munmap(p1m, SEG); munmap(p2m, SEG);
    }

    // 3. Pure block-linear texture sparse segments excluded from gmem_map, late reclaim, and immediate re-admission
    {
        uint8_t *p0m = pages(SEG), *p1m = pages(SEG), *p2m = pages(SEG);
        pool_t p0, p1, p2, virt;
        pool_init_sz(&p0, p0m, SEG, PHYS);
        pool_init_sz(&p1, p1m, SEG, PHYS);
        pool_init_sz(&p2, p2m, SEG, PHYS);
        pool_init_sz(&virt, NULL, 64 * MB, VIRT_GPU);
        uint64_t va = (uint64_t)h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&virt);
        CHECK("map seg0..2 for texture filter test", map_req1(&virt, &p0, 0, 0, SEG) && map_req1(&virt, &p1, SEG, 0, SEG) && map_req1(&virt, &p2, 2 * SEG, 0, SEG));

        // Block-linear texture created in seg0 BEFORE gmem_map: seg0 never wired!
        NVNtextureBuilder tb; NVNtexture t0, t1, t2;
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D);
        h_nvnTextureBuilderSetWidth(&tb, 512); h_nvnTextureBuilderSetHeight(&tb, 512);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, 0);
        CHECK("init block-linear tex in seg0", h_nvnTextureInitialize(&t0, &tb));
        CHECK("seg0 excluded from gmem_map while empty seg1 is admitted", !in_table(va + 4096) && in_table(va + SEG + 4096));
        pthread_mutex_lock(&g_mu);
        int i0 = pool_peek(va), i1 = pool_peek(va + SEG);
        CHECK("seg0 never materialized or made resident", i0 >= 0 && !g_pools[i0].buf && !g_pools[i0].res && g_pools[i0].gmem_skip);
        CHECK("empty seg1 was wired by gmem_map", i1 >= 0 && g_pools[i1].buf && g_pools[i1].res);
        pthread_mutex_unlock(&g_mu);

        // Late texture init on already-wired seg1 reclaims its gmem_map-only buffer
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, SEG);
        CHECK("init block-linear tex in already-wired seg1", h_nvnTextureInitialize(&t1, &tb));
        CHECK("seg1 removed from gmem_map on late texture init", !in_table(va + SEG + 4096));
        pthread_mutex_lock(&g_mu);
        i1 = pool_peek(va + SEG);
        CHECK("seg1 buffer defer-reclaimed", i1 >= 0 && !g_pools[i1].buf && !g_pools[i1].res && g_pools[i1].gmem_skip);
        pthread_mutex_unlock(&g_mu);

        // Adding an NVNbuffer in seg0 immediately re-admits seg0 to gmem_map
        NVNbuffer b0; buf_builder_t bb = {.pool = &virt, .off = 2 * MB, .size = 64 * 1024};
        CHECK("init NVNbuffer in seg0", h_nvnBufferInitialize(&b0, (const NVNbufferBuilder *)&bb));
        CHECK("NVNbuffer re-admits seg0 to gmem_map", in_table(va + 4096));

        // Finalizing texture in seg2 immediately re-admits seg2 to gmem_map
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, 2 * SEG);
        CHECK("init block-linear tex in seg2", h_nvnTextureInitialize(&t2, &tb));
        CHECK("seg2 excluded from gmem_map while tex2 lives", !in_table(va + 2 * SEG + 4096));
        h_nvnTextureFinalize(&t2);
        CHECK("finalizing tex2 re-admits seg2 to gmem_map", in_table(va + 2 * SEG + 4096));

        h_nvnBufferFinalize(&b0);
        h_nvnTextureFinalize(&t0);
        h_nvnTextureFinalize(&t1);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt);
        // Verify mtl_pool_unaddress cleaned g_addr
        pthread_mutex_lock(&g_mu);
        CHECK("virtual pool finalize cleans g_addr", !addr_meets(va, va + 64 * MB));
        pthread_mutex_unlock(&g_mu);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p0);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p1);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p2);
        mtl_drain();
        munmap(p0m, SEG); munmap(p1m, SEG); munmap(p2m, SEG);
    }

    // 4. Residency-budget-triggered trimming (res_budget_pressure + pkg_sweep + mem_trim)
    {
        uint64_t ws16 = 12124ull << 20;
        CHECK("budget pressure 0 below 75%", res_budget_pressure((ws16 * 74) / 100, ws16) == 0 && res_budget_pressure(0, ws16) == 0 && res_budget_pressure(ws16, 0) == 0);
        CHECK("budget pressure 1 at 75..84%", res_budget_pressure((ws16 * 75) / 100, ws16) == 1 && res_budget_pressure((ws16 * 84) / 100, ws16) == 1);
        CHECK("budget pressure 2 at 85..91%", res_budget_pressure((ws16 * 85) / 100, ws16) == 2 && res_budget_pressure((ws16 * 91) / 100, ws16) == 2);
        CHECK("budget pressure 3 at >=92%", res_budget_pressure((ws16 * 92) / 100, ws16) == 3 && res_budget_pressure(ws16, ws16) == 3);

        // Live integration: simulate residency set at 76% (sweep) and 93% (critical budget trim) with zero OS memory pressure
        g_tu_manual = 1; g_tu_now = 2000; g_sweep_on = 0; g_sweep_last = 0; g_budget_trim_last = 0;
        atomic_store(&g_mp_cur, 0); atomic_store(&g_mp_want, 0);
        uint8_t *mem = pages(1 << 20); memset(mem, 0x33, 1 << 20);
        pool_t pool; pool_init_sz(&pool, mem, 1 << 20, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
        tex_t tx = {.magic = MAGIC('T', 'E', 'X', 0), .has_layout = 1, .serial = 77101, .pool = &pool, .mem = mem, .off = 0};
        tx.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 256, .height = 256, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&tx.d, &tx.L);
        mtl_tex_init(&tx); mtl_reg_tex(501, &tx, NULL);
        (void)pool_seen_gpu();
        ((uint32_t *)g_seen_buf.contents)[501 / 32] |= 1u << (501 % 32);
        __unsafe_unretained id<MTLBuffer> tb = nil;
        mtl_sub_begin(); os_unfair_lock_lock(&g_rmu); pool_gpu(0, MTLTextureType2D, 0, 0, &tb); os_unfair_lock_unlock(&g_rmu); finish();
        os_unfair_lock_lock(&g_rmu); seen_stamp_used(g_tu_now, 1); os_unfair_lock_unlock(&g_rmu);
        CHECK("budget test texture uploaded", [tex_get(tx.serial) isKindOfClass:[NvPkg class]]);

        // At 76% working set, idle 40s texture is evicted by pkg_sweep without any OS pressure event
        uint64_t real_ws = (uint64_t)g_dev.recommendedMaxWorkingSetSize;
        uint64_t saved_res = atomic_load(&g_res_alloc_bytes);
        g_tu_now = 2400;
        g_treg[501].used = 2000; { NvPkg *pk = tex_get(tx.serial); if (pk) pk->used_tu = 2000; }
        dispatch_sync(g_feedback_q, ^{}); defer_drain(); res_commit();
        atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 76ull);
        uint64_t ev0 = g_evict_n;
        mtl_sub_begin(); finish();
        CHECK("76% residency budget triggers idle texture sweep with 0 OS pressure", g_evict_n == ev0 + 1 && tex_get(tx.serial) == nil);

        // Reload and test 93% critical budget trim (5 s cutoff, rate-limited by PKG_SWEEP_DS)
        atomic_store(&g_res_alloc_bytes, saved_res);
        ((uint32_t *)g_seen_buf.contents)[501 / 32] |= 1u << (501 % 32);
        mtl_sub_begin(); os_unfair_lock_lock(&g_rmu); pool_gpu(0, MTLTextureType2D, 0, 0, &tb); os_unfair_lock_unlock(&g_rmu); finish();
        os_unfair_lock_lock(&g_rmu); seen_stamp_used(g_tu_now, 1); os_unfair_lock_unlock(&g_rmu);
        g_tu_now += 100;   // 10 s later (>= 5 s critical cutoff, < 30 s normal cutoff)
        g_treg[501].used = g_tu_now - 100; { NvPkg *pk = tex_get(tx.serial); if (pk) pk->used_tu = g_tu_now - 100; }
        defer_drain(); res_commit();
        atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 93ull);
        ev0 = g_evict_n; uint64_t tr0 = atomic_load(&g_mp_trims);
        mtl_sub_begin(); finish();
        CHECK("93% residency budget triggers critical mem_trim (5 s cutoff)", g_evict_n == ev0 + 1 && atomic_load(&g_mp_trims) == tr0 + 1 && tex_get(tx.serial) == nil);

        // Immediate next submission is rate-limited (no back-to-back trim within PKG_SWEEP_DS)
        uint64_t tr1 = atomic_load(&g_mp_trims);
        mtl_sub_begin(); finish();
        CHECK("budget-triggered mem_trim is rate-limited by PKG_SWEEP_DS", atomic_load(&g_mp_trims) == tr1);

        atomic_store(&g_res_alloc_bytes, saved_res);
        mp_census_drain();
        mtl_reg_tex(501, NULL, NULL); mtl_tex_release(&tx);
        mtl_drain(); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pool); mtl_drain(); munmap(mem, 1 << 20);
    }

    // 5. Idle eviction and reload of whole-uploaded sparse virtual-pool NvPkg textures (including sparse_view mip views)
    {
        uint8_t *p0m = pages(SEG); memset(p0m, 0x55, SEG);
        pool_t p0, virt;
        pool_init_sz(&p0, p0m, SEG, PHYS);
        pool_init_sz(&virt, NULL, 64 * MB, VIRT_GPU);
        // Map [0, 2 MiB) for full texture, and map only tail mips at [3 MiB + 128 KB, 4 MiB) for partial-mip sparse_view texture
        CHECK("map sparse ranges for pkg_evict test", map_req1(&virt, &p0, 0, 0, 2 * MB) && map_req1(&virt, &p0, 3 * MB + 128 * 1024, 2 * MB, 512 * 1024));
        NVNtextureBuilder tb; NVNtexture tf, tv;
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D);
        h_nvnTextureBuilderSetWidth(&tb, 256); h_nvnTextureBuilderSetHeight(&tb, 256);
        h_nvnTextureBuilderSetLevels(&tb, 1);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, 0);
        CHECK("init full sparse pkg tex", h_nvnTextureInitialize(&tf, &tb));
        // 256x256 RGBA8 with 5 levels: level 0 starts at 0 (unmapped at 3 MiB), finer levels lie in the mapped tail -> sparse_view creates pk->view
        h_nvnTextureBuilderSetLevels(&tb, 5);
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, 3 * MB);
        CHECK("init partial-mip sparse pkg tex", h_nvnTextureInitialize(&tv, &tb));
        const tex_t *txf = (const tex_t *)&tf, *txv = (const tex_t *)&tv;
        mtl_reg_tex(510, txf, NULL); mtl_reg_tex(511, txv, NULL);
        (void)pool_seen_gpu();
        ((uint32_t *)g_seen_buf.contents)[510 / 32] |= 1u << (510 % 32);
        ((uint32_t *)g_seen_buf.contents)[511 / 32] |= 1u << (511 % 32);
        __unsafe_unretained id<MTLBuffer> tb_buf = nil;
        g_tu_manual = 1; g_tu_now = 5000; g_sweep_on = 0; g_sweep_last = 0;
        atomic_store(&g_mp_cur, 0); atomic_store(&g_mp_want, 0);
        mtl_sub_begin(); os_unfair_lock_lock(&g_rmu); pool_gpu(0, MTLTextureType2D, 0, 0, &tb_buf); os_unfair_lock_unlock(&g_rmu); finish();
        os_unfair_lock_lock(&g_rmu); seen_stamp_used(g_tu_now, 1); os_unfair_lock_unlock(&g_rmu);
        NvPkg *pkf = tex_get(txf->serial), *pkv = tex_get(txv->serial);
        __weak id<MTLTexture> texf_w = pkf ? pkf->tex : nil, texv_w = pkv ? pkv->tex : nil;
        CHECK("both sparse virtual textures uploaded as non-placement NvPkg",
              [pkf isKindOfClass:[NvPkg class]] && pkf->sparse && !pkf->ps && pkf->tex &&
              [pkv isKindOfClass:[NvPkg class]] && pkv->sparse && !pkv->ps && pkv->tex && pkv->view != nil);
        pkf = pkv = nil;
        // Advance clock past 30 s and trigger memory pressure trim: both sparse NvPkgs (with and without pk->view) must evict!
        g_tu_now = 5400;
        g_treg[510].used = 5000; g_treg[511].used = 5000;
        { NvPkg *p = tex_get(txf->serial); if (p) p->used_tu = 5000; p = tex_get(txv->serial); if (p) p->used_tu = 5000; }
        uint64_t ev0 = g_evict_n;
        atomic_store(&g_mp_want, 2);
        mtl_sub_begin(); finish();
        CHECK("idle sparse NvPkgs (full and sparse_view) are evicted on trim",
              g_evict_n == ev0 + 2 && tex_get(txf->serial) == nil && tex_get(txv->serial) == nil && g_treg[510].evicted && g_treg[511].evicted);
        mtl_sub_begin(); finish(); mtl_drain();
        @autoreleasepool {
            id<MTLTexture> cf = texf_w, cv = texv_w;
            pthread_mutex_lock(&g_res_mu);
            int rf = cf && [g_res_objects containsObject:cf], rv = cv && [g_res_objects containsObject:cv];
            pthread_mutex_unlock(&g_res_mu);
            CHECK("evicted sparse NvPkg Metal textures left residency set", !rf && !rv);
        }
        // Shader read reloads both cleanly
        ((uint32_t *)g_seen_buf.contents)[510 / 32] |= 1u << (510 % 32);
        ((uint32_t *)g_seen_buf.contents)[511 / 32] |= 1u << (511 % 32);
        mtl_sub_begin(); os_unfair_lock_lock(&g_rmu); pool_gpu(0, MTLTextureType2D, 0, 0, &tb_buf); os_unfair_lock_unlock(&g_rmu); finish();
        pkf = tex_get(txf->serial); pkv = tex_get(txv->serial);
        CHECK("evicted sparse NvPkgs reload cleanly on next read",
              [pkf isKindOfClass:[NvPkg class]] && pkf->sparse && [pkv isKindOfClass:[NvPkg class]] && pkv->sparse && pkv->view != nil);
        pkf = pkv = nil;
        mtl_reg_tex(510, NULL, NULL); mtl_reg_tex(511, NULL, NULL);
        h_nvnTextureFinalize(&tf); h_nvnTextureFinalize(&tv);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p0);
        mtl_drain(); munmap(p0m, SEG);
    }

    // 6. Sparse virtual-pool unmap and overwrite evict overlapping g_alias shared textures and clear gws
    {
        uint8_t *p0m = pages(SEG), *p1m = pages(SEG);
        pool_t p0, p1, virt;
        pool_init_sz(&p0, p0m, SEG, PHYS);
        pool_init_sz(&p1, p1m, SEG, PHYS);
        pool_init_sz(&virt, NULL, 64 * MB, VIRT_GPU);
        uint64_t va = (uint64_t)h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&virt);
        CHECK("map seg0 and seg1 for virtual unmap g_alias test", map_req1(&virt, &p0, 0, 0, SEG) && map_req1(&virt, &p1, SEG, 0, SEG));
        NVNtextureBuilder tb; NVNtexture rt0, rt1, rt_other;
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_COMPRESSIBLE);
        h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D);
        h_nvnTextureBuilderSetWidth(&tb, 512); h_nvnTextureBuilderSetHeight(&tb, 512);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, 0);
        CHECK("init compressible rt0 in seg0", h_nvnTextureInitialize(&rt0, &tb));
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, 2 * MB);
        CHECK("init compressible rt1 in seg0", h_nvnTextureInitialize(&rt1, &tb));
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, SEG);
        CHECK("init compressible rt_other in seg1", h_nvnTextureInitialize(&rt_other, &tb));
        const tex_t *t0 = (const tex_t *)&rt0, *t1 = (const tex_t *)&rt1, *to = (const tex_t *)&rt_other;
        mtl_reg_tex(512, t1, NULL);
        mtl_sub_begin();
        id<MTLTexture> m0 = tex_mtl(t0);
        id<MTLTexture> m1 = tex_mtl(t1);
        id<MTLTexture> mo = tex_mtl(to);
        finish();
        __weak id<MTLTexture> w0 = m0, w1 = m1, wo = mo;
        CHECK("all three GPU-only virtual textures materialized in g_alias", m0 && m1 && mo && own_alias_peek(&(alias_key){.pool = (uint64_t)(uintptr_t)&virt, .off = 0, .d = t0->d}) != nil);
        // Finalize rt0 so it is kept by g_alias alone; mark gws over seg0
        h_nvnTextureFinalize(&rt0);
        pthread_mutex_lock(&g_gws_mu); gws_set(va, va + MB); pthread_mutex_unlock(&g_gws_mu);
        CHECK("rt0 stays in g_alias after finalize and gws is set", own_alias_peek(&(alias_key){.pool = (uint64_t)(uintptr_t)&virt, .off = 0, .d = t0->d}) != nil && gws_owned(va, va + MB));
        m0 = m1 = mo = nil;
        // Unmap seg0: rt0 (finalized) and rt1 (live) must leave g_alias and residency, gws cleared, rt_other untouched
        CHECK("unmap seg0", map_req1(&virt, NULL, 0, 0, SEG));
        mtl_sub_begin(); finish(); mtl_drain();
        CHECK("unmapping seg0 evicts finalized rt0 and live rt1 from g_alias and clears gws",
              own_alias_peek(&(alias_key){.pool = (uint64_t)(uintptr_t)&virt, .off = 0, .d = t0->d}) == nil &&
              own_alias_peek(&(alias_key){.pool = (uint64_t)(uintptr_t)&virt, .off = 2 * MB, .d = t1->d}) == nil &&
              tex_get(t1->serial) == nil && !g_treg[512].view && !gws_owned(va, va + MB));
        CHECK("rt_other in untouched seg1 stays in g_alias", own_alias_peek(&(alias_key){.pool = (uint64_t)(uintptr_t)&virt, .off = SEG, .d = to->d}) != nil);
        @autoreleasepool {
            id<MTLTexture> c0 = w0, c1 = w1, co = wo;
            pthread_mutex_lock(&g_res_mu);
            int r0 = c0 && [g_res_objects containsObject:c0], r1 = c1 && [g_res_objects containsObject:c1], ro = co && [g_res_objects containsObject:co];
            pthread_mutex_unlock(&g_res_mu);
            CHECK("unmapped seg0 textures left residency set while seg1 texture stayed resident", !r0 && !r1 && ro);
        }
        // Overwriting seg1 with a different physical pool (p0 over p1) also evicts rt_other from g_alias
        CHECK("overwrite seg1 with p0", map_req1(&virt, &p0, SEG, 0, SEG));
        mtl_sub_begin(); finish(); mtl_drain();
        CHECK("overwriting seg1 with new physical pool evicts rt_other from g_alias",
              own_alias_peek(&(alias_key){.pool = (uint64_t)(uintptr_t)&virt, .off = SEG, .d = to->d}) == nil && tex_get(to->serial) == nil);
        // Finalize rt1 and rt_other before late REACH_SPAN reclaim so seg1 has no live texture blocking gmem_map
        mtl_reg_tex(512, NULL, NULL);
        h_nvnTextureFinalize(&rt1); h_nvnTextureFinalize(&rt_other);
        // Late REACH_SPAN reclaim: wire seg1 via gmem_map first, then create a REACH_SPAN covering seg0..seg2 and verify interior seg1 is reclaimed
        CHECK("remap seg0 and seg2 for late REACH_SPAN reclaim", map_req1(&virt, &p0, 0, 0, SEG) && map_req1(&virt, &p1, 2 * SEG, 0, SEG));
        CHECK("gmem_map wires seg1 first", in_table(va + SEG + 4096));
        pthread_mutex_lock(&g_mu);
        int i1_pre = pool_peek(va + SEG);
        CHECK("seg1 is wired gmem_map-only before REACH_SPAN", i1_pre >= 0 && g_pools[i1_pre].res && !g_pools[i1_pre].n_other);
        pthread_mutex_unlock(&g_mu);
        NVNbuffer span_buf; buf_builder_t sbb = {.pool = &virt, .off = 2 * MB, .size = 8 * MB};
        CHECK("init 8 MiB buffer spanning seg0..seg2", h_nvnBufferInitialize(&span_buf, (const NVNbufferBuilder *)&sbb));
        void *sb_ptr = NULL; uint64_t sb_off = 0, sb_gpu = 0, sb_len = 0;
        CHECK("lookup creates REACH_SPAN over seg0..seg2", mtl_gpu_addr_len_why(va + 2 * MB, MTL_LEN_UNKNOWN, &sb_ptr, &sb_off, &sb_gpu, &sb_len, "late-reclaim") && sb_len == 8 * MB);
        pthread_mutex_lock(&g_mu);
        int i1_post = pool_peek(va + SEG);
        CHECK("newly resident REACH_SPAN reclaims covered gmem_map-only seg1", i1_post >= 0 && !g_pools[i1_post].buf && !g_pools[i1_post].res);
        pthread_mutex_unlock(&g_mu);
        CHECK("gmem_map still covers seg1 through REACH_SPAN", in_table(va + SEG + 4096));
        pthread_mutex_lock(&g_smu); char why[256] = ""; int inv_ok = own_check_locked(why, sizeof why); pthread_mutex_unlock(&g_smu);
        CHECK("resource owner invariants hold after sparse eviction and virtual unmaps", inv_ok);
        if (!inv_ok) fprintf(stderr, "own_check_locked: %s\n", why);
        h_nvnBufferFinalize(&span_buf);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p0);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p1);
        mtl_drain(); munmap(p0m, SEG); munmap(p1m, SEG);
    }

    // 7. Decoupled g_vbuf_gen (no g_pool_gen/gmem_map churn on NVNbuffer init/finalize or non-last texture finalize) and 4 MiB cell-indexed vrange_tab
    {
        uint8_t *p0m = pages(SEG), *p1m = pages(SEG);
        pool_t p0, p1, virt;
        pool_init_sz(&p0, p0m, SEG, PHYS);
        pool_init_sz(&p1, p1m, SEG, PHYS);
        pool_init_sz(&virt, NULL, 64 * MB, VIRT_GPU);
        uint64_t va = (uint64_t)h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&virt);
        CHECK("map seg0..1 for vbuf_gen/vtex_del test", map_req1(&virt, &p0, 0, 0, SEG) && map_req1(&virt, &p1, SEG, 0, SEG));
        // Build gmem_map once so both segments are admitted (gmem_skip == 0)
        id<MTLBuffer> gm0 = gmem_map();
        uint64_t pgen0 = atomic_load(&g_pool_gen);

        // NVNbuffer init/finalize on already-admitted segments must NOT bump g_pool_gen or rebuild gmem_map
        NVNbuffer b_small, b_span;
        buf_builder_t bb_s = {.pool = &virt, .off = 0, .size = 64 * 1024};
        buf_builder_t bb_m = {.pool = &virt, .off = 2 * MB, .size = 4 * MB};
        CHECK("init small NVNbuffer on admitted seg0", h_nvnBufferInitialize(&b_small, (const NVNbufferBuilder *)&bb_s));
        CHECK("small NVNbuffer init keeps g_pool_gen and gmem_map unchanged", atomic_load(&g_pool_gen) == pgen0 && gmem_map() == gm0);

        // Cache an MTL_LEN_UNKNOWN lookup in t_pc bounded by b_small (stays in seg0)
        void *ub = NULL; uint64_t uo = 0, ug = 0, ulen = 0;
        CHECK("MTL_LEN_UNKNOWN inside b_small stays in seg0", mtl_gpu_addr_len_why(va + 0x1000, MTL_LEN_UNKNOWN, &ub, &uo, &ug, &ulen, "vbuf-gen-1") && ulen == SEG && count_span_entries() == 0);
        // Finalize b_small: g_pool_gen stays unchanged, but g_vbuf_gen invalidates MTL_LEN_UNKNOWN in t_pc
        h_nvnBufferFinalize(&b_small);
        CHECK("NVNbuffer finalize keeps g_pool_gen and gmem_map unchanged", atomic_load(&g_pool_gen) == pgen0 && gmem_map() == gm0);
        CHECK("pc_get misses MTL_LEN_UNKNOWN after b_small finalize", pc_get(va + 0x1000, MTL_LEN_UNKNOWN) == NULL);
        // Explicit-size lookup still hits t_pc cleanly even after g_vbuf_gen bumped
        CHECK("pc_get still hits explicit-size lookup after g_vbuf_gen bump", pc_get(va + 0x1000, 0x1000) != NULL);
        // Re-running MTL_LEN_UNKNOWN now sees the full 2-segment contiguous span (no live b_small)
        CHECK("MTL_LEN_UNKNOWN after b_small finalize expands to full 2-segment REACH_SPAN", mtl_gpu_addr_len_why(va + 0x1000, MTL_LEN_UNKNOWN, &ub, &uo, &ug, &ulen, "vbuf-gen-2") && ulen == 2 * SEG && uo == 0x1000 && count_span_entries() == 1);

        // Adding b_span on already-admitted segments also leaves g_pool_gen unchanged while invalidating MTL_LEN_UNKNOWN
        uint64_t pgen1 = atomic_load(&g_pool_gen);
        id<MTLBuffer> gm1 = gmem_map();
        CHECK("init cross-segment NVNbuffer on admitted seg0..1", h_nvnBufferInitialize(&b_span, (const NVNbufferBuilder *)&bb_m));
        CHECK("cross-segment NVNbuffer init keeps g_pool_gen and gmem_map unchanged", atomic_load(&g_pool_gen) == pgen1 && gmem_map() == gm1);
        h_nvnBufferFinalize(&b_span);
        CHECK("cross-segment NVNbuffer finalize keeps g_pool_gen unchanged", atomic_load(&g_pool_gen) == pgen1);

        // Two textures in the same skipped 4 MiB segment: finalizing the first must NOT clear gmem_skip or bump g_pool_gen; finalizing the second MUST
        NVNtextureBuilder tb; NVNtexture tx0, tx1;
        uint8_t *p2m = pages(SEG); pool_t p2; pool_init_sz(&p2, p2m, SEG, PHYS);
        CHECK("map seg2 for multi-texture skip test", map_req1(&virt, &p2, 2 * SEG, 0, SEG));
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D);
        h_nvnTextureBuilderSetWidth(&tb, 512); h_nvnTextureBuilderSetHeight(&tb, 512);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, 2 * SEG);
        CHECK("init tx0 in seg2", h_nvnTextureInitialize(&tx0, &tb));
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, 2 * SEG + 2 * MB);
        CHECK("init tx1 in seg2", h_nvnTextureInitialize(&tx1, &tb));
        CHECK("seg2 excluded from gmem_map with two live textures", !in_table(va + 2 * SEG + 4096));
        uint64_t pgen_tex = atomic_load(&g_pool_gen);
        id<MTLBuffer> gm_tex = gmem_map();
        h_nvnTextureFinalize(&tx0);
        pthread_mutex_lock(&g_mu);
        int i2 = pool_peek(va + 2 * SEG);
        CHECK("finalizing non-last texture keeps seg2 gmem_skip and g_pool_gen unchanged", i2 >= 0 && g_pools[i2].gmem_skip && atomic_load(&g_pool_gen) == pgen_tex && gmem_map() == gm_tex);
        pthread_mutex_unlock(&g_mu);
        h_nvnTextureFinalize(&tx1);
        CHECK("finalizing last texture clears seg2 gmem_skip and bumps g_pool_gen", atomic_load(&g_pool_gen) != pgen_tex && in_table(va + 2 * SEG + 4096));

        // Direct unit checks on 4 MiB cell-indexed vrange_tab (single-cell, multi-cell, large > 256 MiB, update, find_max, drop_range, drop_pool)
        vrange_tab vt = {.map = {.klen = 8}, .cells = {.klen = 8}};
        const void *pa = (const void *)0x1001, *pb = (const void *)0x1002;
        uintptr_t base = 0x100000000ull;
        CHECK("vrange_put single/multi/large",
              vrange_put(&vt, 1, pa, base + 0x1000, base + 0x20000) &&
              vrange_put(&vt, 2, pa, base + 0x1000, base + 6 * MB) &&
              vrange_put(&vt, 3, pb, base + 10 * MB, base + 12 * MB) &&
              vrange_put(&vt, 4, pb, base + 16 * MB, base + 300 * MB));   // > 64 cells -> large
        uintptr_t flo = 0, fhi = 0;
        CHECK("vrange_find_max picks widest overlapping cell entry", vrange_find_max(&vt, base + 0x5000, &flo, &fhi) && flo == base + 0x1000 && fhi == base + 6 * MB);
        CHECK("vrange_find_max finds large (>256 MiB) entry", vrange_find_max(&vt, base + 200 * MB, &flo, &fhi) && flo == base + 16 * MB && fhi == base + 300 * MB);
        CHECK("vrange_overlaps exact inside cell and across large", vrange_overlaps(&vt, base + 5 * MB, base + 7 * MB) && !vrange_overlaps(&vt, base + 6 * MB, base + 10 * MB) && vrange_overlaps(&vt, base + 299 * MB, base + 301 * MB));
        // Update key 2 to shrink inside cell 0
        CHECK("vrange_put update re-indexes cells", vrange_put(&vt, 2, pa, base + 0x1000, base + 0x30000) && !vrange_overlaps(&vt, base + 4 * MB, base + 6 * MB));
        // drop_range spanning cell 2..3 and touching large entry 4
        CHECK("vrange_drop_range drops overlapping cell and large entries", vrange_drop_range(&vt, base + 11 * MB, base + 20 * MB) && !vrange_overlaps(&vt, base + 10 * MB, base + 12 * MB) && !vrange_overlaps(&vt, base + 200 * MB, base + 201 * MB) && vt.large_n == 0);
        // drop_pool removes remaining pa entries and leaves zero cells behind
        CHECK("vrange_drop_pool empties table and frees all cells", vrange_drop_pool(&vt, pa) && vt.n == 0 && vt.cells.n == 0 && vt.large_n == 0);
        free(vt.ent); free(vt.large); nvn_hm_clear(&vt.map, NULL); nvn_hm_clear(&vt.cells, NULL);

        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p0);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p1);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p2);
        mtl_drain(); munmap(p0m, SEG); munmap(p1m, SEG); munmap(p2m, SEG);
    }

    // 3. Sparse NVN_TEXTURE_TARGET_BUFFER across disjoint runs, growth from single run, and unmapped page 0
    {
        uint8_t *pm0 = pages(SEG), *pm1 = pages(SEG), *pm2 = pages(SEG);
        pool_t p0, p1, p2, virt;
        pool_init_sz(&p0, pm0, SEG, PHYS);
        pool_init_sz(&p1, pm1, SEG, PHYS);
        pool_init_sz(&p2, pm2, SEG, PHYS);
        pool_init_sz(&virt, NULL, 16 * MB, VIRT_GPU);
        for (size_t i = 0; i < 4096; i++) ((uint32_t *)pm0)[i] = 0x11223344u;
        for (size_t i = 0; i < 4096; i++) ((uint32_t *)pm1)[i] = 0xaabbccddu;
        for (size_t i = 0; i < 4096; i++) ((uint32_t *)pm2)[i] = 0x99887766u;

        // 3a: start with a single 16 KB run at off=0 inside a 128 KB buffer texture -> zero-copy 1-run view clipped to 4096 elems
        CHECK("map run0 at 0 (16 KB)", map_req1(&virt, &p0, 0, 0, 16 * 1024));
        NVNtextureBuilder tb; NVNtexture tx_grow;
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_BUFFER);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_R32UI);
        h_nvnTextureBuilderSetWidth(&tb, 32768);   // 128 KB declared
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, 0);
        CHECK("init buffer texture on sparse pool", h_nvnTextureInitialize(&tx_grow, &tb));
        const tex_t *tg = (const tex_t *)&tx_grow;
        id<MTLTexture> mt1 = tex_mtl_(tg, NULL);
        CHECK("initial single-run tbuf uses zero-copy clipped to 4096", mt1 != nil && mt1.width == 4096 && objc_getAssociatedObject(mt1, &g_tbuf_sparse_key) == nil);

        // 3b: map run1 at 64 KB (leaving 48 KB unmapped hole [16KB..64KB)) and verify upgrade without thrashing
        CHECK("map run1 at 64 KB (16 KB)", map_req1(&virt, &p1, 64 * 1024, 0, 16 * 1024));
        own_note(tg->serial);
        id<MTLTexture> mt2 = tex_mtl_(tg, NULL);
        CHECK("disjoint tbuf upgrades to 80 KB (20480 elems)", mt2 != nil && mt2 != mt1 && mt2.width == 20480 && objc_getAssociatedObject(mt2, &g_tbuf_sparse_key) != nil);
        if (mt2 && mt2.buffer && mt2.buffer.contents) {
            const uint32_t *u = (const uint32_t *)((const uint8_t *)mt2.buffer.contents + mt2.bufferOffset);
            CHECK("disjoint tbuf run0, hole, run1 data match", u[0] == 0x11223344u && u[4096] == 0u && u[16383] == 0u && u[16384] == 0xaabbccddu && u[20479] == 0xaabbccddu);
        }
        id<MTLTexture> mt2_again = tex_mtl_(tg, NULL);
        CHECK("unchanged sparse tbuf reuses cached MTLTexture without rebuild", mt2_again == mt2);
        h_nvnTextureFinalize(&tx_grow);

        // 3c: unmapped page 0 ([0..64KB) unmapped, [64KB..80KB) mapped at pool offset 2*SEG)
        CHECK("map run2 at 2*SEG+64 KB with unmapped head", map_req1(&virt, &p2, 2 * SEG + 64 * 1024, 0, 16 * 1024));
        NVNtexture tx_head0;
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, 2 * SEG);
        CHECK("init tbuf with unmapped page 0", h_nvnTextureInitialize(&tx_head0, &tb));
        id<MTLTexture> mt3 = tex_mtl_((const tex_t *)&tx_head0, NULL);
        CHECK("tbuf with unmapped page 0 builds to mapped end (20480 elems)", mt3 != nil && mt3.width == 20480);
        if (mt3 && mt3.buffer && mt3.buffer.contents) {
            const uint32_t *u3 = (const uint32_t *)((const uint8_t *)mt3.buffer.contents + mt3.bufferOffset);
            CHECK("tbuf unmapped head is 0 and tail run matches", u3[0] == 0u && u3[16383] == 0u && u3[16384] == 0x99887766u);
        }
        h_nvnTextureFinalize(&tx_head0);

        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p0);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p1);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p2);
        mtl_drain(); munmap(pm0, SEG); munmap(pm1, SEG); munmap(pm2, SEG);
    }

    // 10. Ordinary non-virtual pools fully covered by live block-linear textures are excluded from gmem_map,
    // while partially covered pools stay admitted (preserving sub-allocated raw buffers such as UE 4.27 GPUScene).
    {
        const uint32_t UE_FLAGS = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED |
                                  NVN_MEMORY_POOL_FLAGS_SHADER_CODE | NVN_MEMORY_POOL_FLAGS_COMPRESSIBLE;
        uint8_t *m_full = pages(MB), *m_part = pages(2 * MB), *m_late = pages(MB);
        pool_t p_full, p_part, p_late;
        pool_init_sz(&p_full, m_full, MB, UE_FLAGS);
        pool_init_sz(&p_part, m_part, 2 * MB, UE_FLAGS);
        pool_init_sz(&p_late, m_late, MB, UE_FLAGS);
        uint64_t va_full = (uint64_t)h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&p_full);
        uint64_t va_part = (uint64_t)h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&p_part);
        uint64_t va_late = (uint64_t)h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&p_late);

        NVNtextureBuilder tb; NVNtexture t_full, t_part, t_late;
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D);
        h_nvnTextureBuilderSetWidth(&tb, 512); h_nvnTextureBuilderSetHeight(&tb, 512);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);   // 512x512 RGBA8 block-linear = exactly 1 MiB
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&p_full, 0);
        CHECK("init full-coverage block-linear tex in ordinary pool", h_nvnTextureInitialize(&t_full, &tb));
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&p_part, 0);
        CHECK("init partial-coverage block-linear tex in 2 MiB ordinary pool", h_nvnTextureInitialize(&t_part, &tb));

        CHECK("fully-covered ordinary pool excluded from gmem_map; partial & empty pools admitted",
              !in_table(va_full + 4096) && in_table(va_part + 4096) && in_table(va_late + 4096));
        pthread_mutex_lock(&g_mu);
        int ifull = pool_peek(va_full), ipart = pool_peek(va_part), ilate = pool_peek(va_late);
        CHECK("fully-covered ordinary pool not resident and marked gmem_skip", ifull >= 0 && !g_pools[ifull].res && g_pools[ifull].gmem_skip);
        CHECK("partially-covered ordinary pool stays resident in gmem_map", ipart >= 0 && g_pools[ipart].res && !g_pools[ipart].gmem_skip);
        CHECK("empty ordinary pool wired before late texture init", ilate >= 0 && g_pools[ilate].res && !g_pools[ilate].gmem_skip);
        pthread_mutex_unlock(&g_mu);

        // Late full-coverage texture init on already-wired ordinary pool reclaims its gmem_map-only buffer
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&p_late, 0);
        CHECK("init full-coverage tex in already-wired ordinary pool", h_nvnTextureInitialize(&t_late, &tb));
        CHECK("late full-coverage ordinary pool removed from gmem_map and reclaimed", !in_table(va_late + 4096));
        pthread_mutex_lock(&g_mu);
        ilate = pool_peek(va_late);
        CHECK("late ordinary pool buffer defer-reclaimed", ilate >= 0 && !g_pools[ilate].buf && !g_pools[ilate].res && g_pools[ilate].gmem_skip);
        pthread_mutex_unlock(&g_mu);

        // Finalizing the texture in p_full immediately re-admits p_full
        h_nvnTextureFinalize(&t_full);
        CHECK("finalizing texture re-admits ordinary pool to gmem_map", in_table(va_full + 4096));

        // Adding an NVNbuffer in p_late immediately re-admits p_late via a one-shot pool touch without entering g_vbuf (issue #4217)
        uint64_t vbuf_gen0 = atomic_load(&g_vbuf_gen);
        size_t vbuf_n0 = atomic_load(&g_vbuf_n);
        NVNbuffer b_late, b_late2; buf_builder_t bb = {.pool = &p_late, .off = 0, .size = 4096};
        CHECK("init NVNbuffer in skipped ordinary pool", h_nvnBufferInitialize(&b_late, (const NVNbufferBuilder *)&bb));
        CHECK("NVNbuffer re-admits ordinary pool to gmem_map", in_table(va_late + 4096));
        CHECK("ordinary NVNbuffer marks pool once without entering g_vbuf",
              p_late.has_buf == 1 && p_late.addr_whole == 1 && ((const buf_t *)&b_late)->in_vbuf == 0 &&
              atomic_load(&g_vbuf_n) == vbuf_n0 && atomic_load(&g_vbuf_gen) == vbuf_gen0);
        // Subsequent ordinary buffer init/finalize on the marked pool takes neither g_mu nor g_vbuf
        bb.off = 4096;
        CHECK("second ordinary NVNbuffer init succeeds without touching g_vbuf",
              h_nvnBufferInitialize(&b_late2, (const NVNbufferBuilder *)&bb) &&
              ((const buf_t *)&b_late2)->in_vbuf == 0 &&
              atomic_load(&g_vbuf_n) == vbuf_n0 && atomic_load(&g_vbuf_gen) == vbuf_gen0);

        h_nvnBufferFinalize(&b_late2);
        h_nvnBufferFinalize(&b_late);
        h_nvnTextureFinalize(&t_part);
        h_nvnTextureFinalize(&t_late);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p_full);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p_part);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p_late);

        // Finalizing p_late drops its g_vtouch range so a new texture-only ordinary pool reusing m_late is skippable again
        pool_t p_reuse;
        pool_init_sz(&p_reuse, m_late, MB, UE_FLAGS);
        (void)h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&p_reuse);
        NVNtexture t_reuse;
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&p_reuse, 0);
        CHECK("reused ordinary pool memory has cleared flags and init succeeds", p_reuse.has_buf == 0 && h_nvnTextureInitialize(&t_reuse, &tb));
        CHECK("reused ordinary pool is excluded from gmem_map after prior pool finalize", !in_table(va_late + 4096));
        h_nvnTextureFinalize(&t_reuse);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p_reuse);
        mtl_drain(); munmap(m_full, MB); munmap(m_part, 2 * MB); munmap(m_late, MB);
    }

    printf("t_sparse_seg: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
