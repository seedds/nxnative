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
        CHECK("GPU fill across 4 MiB boundary through REACH_SPAN writes both physical pools", gpu_fill_ok(va + SEG - 4096, 8192, 0xab));
        CHECK("p0 tail received GPU fill", p0m[SEG - 1] == 0xab && p1m[0] == 0xab);

        // Unbuffered MTL_LEN_UNKNOWN past big_buf (at 10 MiB, inside seg2) stays in seg2 (no successor)
        CHECK("unbuffered MTL_LEN_UNKNOWN in final segment stays in seg2", mtl_gpu_addr_len_why(va + 10 * MB, MTL_LEN_UNKNOWN, &ub, &uo, &ug, &ulen, "test-tail") && ulen == SEG);

        // gmem_map skips REACH_SPAN and gives every 4 MiB segment exact 2 MiB hints
        id<MTLBuffer> gm = gmem_map();
        const uint8_t *gmt = (const uint8_t *)gm.contents;
        int n_entries = 0;
        for (int k = 1; k < DMSH_GMEM_MAP_ENTRIES; k++) {
            uint64_t r[2]; memcpy(r, gmt + (size_t)k * DMSH_GMEM_MAP_ENTRY, sizeof r);
            if (r[0] < r[1] && r[0] >= va && r[1] <= va + 3 * SEG) n_entries++;
        }
        CHECK("gmem_map lists 3 base segments and skips REACH_SPAN", n_entries == 3);
        uint64_t c0 = va >> DMSH_GMEM_HINT_SHIFT, c2 = (va + SEG) >> DMSH_GMEM_HINT_SHIFT;
        uint32_t h0, h2;
        memcpy(&h0, gmt + (c0 % DMSH_GMEM_MAP_ENTRIES) * DMSH_GMEM_MAP_ENTRY + 24, sizeof h0);
        memcpy(&h2, gmt + (c2 % DMSH_GMEM_MAP_ENTRIES) * DMSH_GMEM_MAP_ENTRY + 24, sizeof h2);
        CHECK("4 MiB aligned segments get exact O(1) 2 MiB gmem_map hints", (h0 / DMSH_GMEM_MAP_ENTRIES) == c0 && (h2 / DMSH_GMEM_MAP_ENTRIES) == c2);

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
        atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 93ull);
        ev0 = g_evict_n; uint64_t tr0 = atomic_load(&g_mp_trims);
        mtl_sub_begin(); finish();
        CHECK("93% residency budget triggers critical mem_trim (5 s cutoff)", g_evict_n == ev0 + 1 && atomic_load(&g_mp_trims) == tr0 + 1 && tex_get(tx.serial) == nil);

        // Immediate next submission is rate-limited (no back-to-back trim within PKG_SWEEP_DS)
        uint64_t tr1 = atomic_load(&g_mp_trims);
        mtl_sub_begin(); finish();
        CHECK("budget-triggered mem_trim is rate-limited by PKG_SWEEP_DS", atomic_load(&g_mp_trims) == tr1);

        atomic_store(&g_res_alloc_bytes, saved_res);
        mtl_reg_tex(501, NULL, NULL); mtl_tex_release(&tx);
        mtl_drain(); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pool); mtl_drain(); munmap(mem, 1 << 20);
    }

    printf("t_sparse_seg: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
