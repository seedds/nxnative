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
static uint64_t table_gpu(uint64_t addr) {
    id<MTLBuffer> t = gmem_map();
    const uint8_t *e = (const uint8_t *)t.contents;
    for (int k = 1; k < DMSH_GMEM_MAP_ENTRIES; k++) {
        uint64_t r[3]; memcpy(r, e + (size_t)k * DMSH_GMEM_MAP_ENTRY, sizeof r);
        if (r[0] <= addr && addr < r[1]) return addr + r[2];
    }
    return 0;
}
static int count_span_entries(void) {
    int c = 0;
    os_unfair_lock_lock(&g_mu);
    for (int i = 0; i < g_npool; i++) if (g_pools[i].reach == REACH_SPAN) c++;
    os_unfair_lock_unlock(&g_mu);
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
        os_unfair_lock_lock(&g_mu);
        int i = pool_peek((uint64_t)(uintptr_t)m);
        CHECK("physical pool starts with no eager MTLBuffer", i >= 0 && g_pools[i].buf == nil && !g_pools[i].res);
        os_unfair_lock_unlock(&g_mu);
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

        // RE4 binds the indirect indices in the last segment before the vertex data at the start.
        CHECK("indirect indices in the last segment", mtl_gpu_addr_len_why(va + 9 * MB, MTL_LEN_UNKNOWN, &ub, &uo, &ug, &ulen, "test-indices"));
        const pc_ent *vb = pc_get(va + 2 * MB, 8 * MB);
        CHECK("index lookup never advertises vertices outside the cached Metal buffer",
              !vb || (vb->base <= va + 2 * MB && va + 10 * MB - vb->base <= vb->blen));
        CHECK("vertex stream after tail indices fits the backing buffer",
              mtl_gpu_addr_len_why(va + 2 * MB, 8 * MB, &ub, &uo, &ug, &ulen, "test-vertices")
              && uo <= ulen && 8 * MB <= ulen - uo);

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
        os_unfair_lock_lock(&g_mu);
        int i1_mid = pool_peek(va + SEG);
        CHECK("interior seg1 strictly inside REACH_SPAN stays unmaterialized and non-resident", i1_mid >= 0 && !g_pools[i1_mid].buf && !g_pools[i1_mid].res);
        os_unfair_lock_unlock(&g_mu);
        // Direct lookup inside unmaterialized seg1 reuses the resident REACH_SPAN instead of wiring seg1
        void *mid_b = NULL; uint64_t mid_o = 0;
        CHECK("direct lookup inside seg1 reuses resident REACH_SPAN", mtl_addr(va + SEG + 0x1000, 0x1000, &mid_b, &mid_o) && mid_b == span_b);
        os_unfair_lock_lock(&g_mu);
        i1_mid = pool_peek(va + SEG);
        CHECK("seg1 remains unmaterialized after interior direct lookup", i1_mid >= 0 && !g_pools[i1_mid].buf && !g_pools[i1_mid].res);
        os_unfair_lock_unlock(&g_mu);
        const uint32_t *gmw = (const uint32_t *)gmt;
        const uint32_t *hdr = gmw + DMSH_GMEM_HDR_WORD;
        uint64_t l1_base = (uint64_t)hdr[2] | ((uint64_t)hdr[3] << 32);
        uint64_t l1_span = (uint64_t)hdr[4] | ((uint64_t)hdr[5] << 32);
        uint32_t l1_off = hdr[6];
        uint64_t l2_gpu = (uint64_t)hdr[7] | ((uint64_t)hdr[8] << 32);
        uint64_t l2_off = (l2_gpu - gm.gpuAddress) / sizeof(uint32_t);
        uint64_t a2 = va + SEG;
        uint32_t blk0 = (va - l1_base < l1_span) ? gmw[l1_off + ((va - l1_base) >> 20)] : 0u;
        uint32_t blk2 = (a2 - l1_base < l1_span) ? gmw[l1_off + ((a2 - l1_base) >> 20)] : 0u;
        const uint32_t *lf0 = gmw + l2_off + (((size_t)blk0 << 8) | ((va >> 12) & 255u)) * 4u;
        const uint32_t *lf2 = gmw + l2_off + (((size_t)blk2 << 8) | ((a2 >> 12) & 255u)) * 4u;
        unsigned e0 = blk0 ? (lf0[3] >> 16) : 0u, e2 = blk2 ? (lf2[3] >> 16) : 0u;
        uint64_t r0[2] = {0, 0}, r2[2] = {0, 0};
        if (e0) memcpy(r0, gmt + (size_t)e0 * DMSH_GMEM_MAP_ENTRY, sizeof r0);
        if (e2) memcpy(r2, gmt + (size_t)e2 * DMSH_GMEM_MAP_ENTRY, sizeof r2);
        CHECK("4 MiB aligned segments and interior REACH_SPAN resolve via unified L1/L2 leaves",
              hdr[9] == 0u && e0 && e2 && r0[0] <= va && va < r0[1] && r2[0] <= a2 && a2 < r2[1]);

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

    // 3. Pure block-linear texture sparse segments excluded from gmem_map only when fully covered (vrange_covers),
    // late reclaim, partial-coverage retention (#4035), and immediate re-admission
    {
        uint8_t *p0m = pages(SEG), *p1m = pages(SEG), *p2m = pages(SEG), *p3m = pages(SEG);
        pool_t p0, p1, p2, p3, virt;
        pool_init_sz(&p0, p0m, SEG, PHYS);
        pool_init_sz(&p1, p1m, SEG, PHYS);
        pool_init_sz(&p2, p2m, SEG, PHYS);
        pool_init_sz(&p3, p3m, SEG, PHYS);
        pool_init_sz(&virt, NULL, 64 * MB, VIRT_GPU);
        uint64_t va = (uint64_t)h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&virt);
        CHECK("map seg0..3 for texture filter test",
              map_req1(&virt, &p0, 0, 0, SEG) && map_req1(&virt, &p1, SEG, 0, SEG) &&
              map_req1(&virt, &p2, 2 * SEG, 0, SEG) && map_req1(&virt, &p3, 3 * SEG, 0, SEG));

        // Full-segment (4 MiB = 1024x1024 RGBA8) block-linear texture in seg0 BEFORE gmem_map: seg0 never wired!
        // Partial-segment (1 MiB = 512x512 RGBA8) block-linear texture in seg3 BEFORE gmem_map: seg3 MUST stay admitted (#4035)!
        NVNtextureBuilder tb, tb_part; NVNtexture t0, t1, t2, t3, t1_part;
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D);
        h_nvnTextureBuilderSetWidth(&tb, 1024); h_nvnTextureBuilderSetHeight(&tb, 1024);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);   // 1024x1024 RGBA8 block-linear = exactly 4 MiB (SEG)
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, 0);
        CHECK("init full-segment block-linear tex in seg0", h_nvnTextureInitialize(&t0, &tb));
        h_nvnTextureBuilderSetDefaults(&tb_part);
        h_nvnTextureBuilderSetTarget(&tb_part, NVN_TEXTURE_TARGET_2D);
        h_nvnTextureBuilderSetWidth(&tb_part, 512); h_nvnTextureBuilderSetHeight(&tb_part, 512);
        h_nvnTextureBuilderSetFormat(&tb_part, NVN_FORMAT_RGBA8);   // 512x512 RGBA8 block-linear = 1 MiB (partial SEG)
        h_nvnTextureBuilderSetStorage(&tb_part, (NVNmemoryPool *)&virt, 3 * SEG);
        CHECK("init partial-segment block-linear tex in seg3", h_nvnTextureInitialize(&t3, &tb_part));
        CHECK("fully-covered seg0 excluded from gmem_map while empty seg1 and uncovered portion of partial seg3 are admitted",
              !in_table(va + 4096) && in_table(va + SEG + 4096) && !in_table(va + 3 * SEG + 4096) && in_table(va + 3 * SEG + 2 * MB));
        os_unfair_lock_lock(&g_mu);
        int i0 = pool_peek(va), i1 = pool_peek(va + SEG), i3 = pool_peek(va + 3 * SEG);
        CHECK("seg0 never materialized or made resident", i0 >= 0 && !g_pools[i0].buf && !g_pools[i0].res && g_pools[i0].gmem_skip);
        CHECK("empty seg1 was wired by gmem_map", i1 >= 0 && g_pools[i1].buf && g_pools[i1].res);
        CHECK("partially-covered seg3 carves out 1 MiB texture and wires only 3 MiB uncovered sub-buffer",
              i3 >= 0 && !g_pools[i3].buf && !g_pools[i3].res && !g_pools[i3].gmem_skip &&
              g_pools[i3].ngsubs == 1 && pool_gsubs_bytes_locked(&g_pools[i3]) == 3 * MB);
        os_unfair_lock_unlock(&g_mu);

        // Late partial texture init on already-wired seg1 shrinks seg1 to a 3 MiB carved sub-buffer while keeping uncovered [1 MiB, 4 MiB) mapped (#4035 + #4800)
        h_nvnTextureBuilderSetStorage(&tb_part, (NVNmemoryPool *)&virt, SEG);
        CHECK("init partial block-linear tex in already-wired seg1", h_nvnTextureInitialize(&t1_part, &tb_part));
        CHECK("partial texture keeps uncovered seg1 mapped while carving covered interior",
              !in_table(va + SEG + 4096) && in_table(va + SEG + 2 * MB));
        os_unfair_lock_lock(&g_mu);
        i1 = pool_peek(va + SEG);
        CHECK("already-wired seg1 transitions to 3 MiB carved sub-buffer on late partial texture",
              i1 >= 0 && !g_pools[i1].res && g_pools[i1].ngsubs == 1 && pool_gsubs_bytes_locked(&g_pools[i1]) == 3 * MB);
        os_unfair_lock_unlock(&g_mu);
        h_nvnTextureFinalize(&t1_part);
        CHECK("finalizing late partial texture immediately restores full seg1 in gmem_map",
              in_table(va + SEG + 4096) && in_table(va + SEG + 2 * MB));

        // Late full-segment texture init on already-wired seg1 reclaims its gmem_map-only buffer
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, SEG);
        CHECK("init full-segment block-linear tex in already-wired seg1", h_nvnTextureInitialize(&t1, &tb));
        CHECK("seg1 removed from gmem_map on late full-segment texture init", !in_table(va + SEG + 4096));
        os_unfair_lock_lock(&g_mu);
        i1 = pool_peek(va + SEG);
        CHECK("seg1 buffer defer-reclaimed", i1 >= 0 && !g_pools[i1].buf && !g_pools[i1].res && g_pools[i1].gmem_skip);
        os_unfair_lock_unlock(&g_mu);

        // Adding an NVNbuffer in seg0 immediately re-admits seg0 to gmem_map
        NVNbuffer b0; buf_builder_t bb = {.pool = &virt, .off = 2 * MB, .size = 64 * 1024};
        CHECK("init NVNbuffer in seg0", h_nvnBufferInitialize(&b0, (const NVNbufferBuilder *)&bb));
        CHECK("NVNbuffer re-admits seg0 to gmem_map", in_table(va + 4096));

        // Finalizing full-segment texture in seg2 immediately re-admits seg2 to gmem_map
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, 2 * SEG);
        CHECK("init full-segment block-linear tex in seg2", h_nvnTextureInitialize(&t2, &tb));
        CHECK("seg2 excluded from gmem_map while tex2 lives", !in_table(va + 2 * SEG + 4096));
        h_nvnTextureFinalize(&t2);
        CHECK("finalizing tex2 re-admits seg2 to gmem_map", in_table(va + 2 * SEG + 4096));

        h_nvnBufferFinalize(&b0);
        h_nvnTextureFinalize(&t0);
        h_nvnTextureFinalize(&t1);
        h_nvnTextureFinalize(&t3);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt);
        // Verify mtl_pool_unaddress cleaned g_addr
        os_unfair_lock_lock(&g_mu);
        CHECK("virtual pool finalize cleans g_addr", !addr_meets(va, va + 64 * MB));
        os_unfair_lock_unlock(&g_mu);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p0);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p1);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p2);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p3);
        mtl_drain();
        munmap(p0m, SEG); munmap(p1m, SEG); munmap(p2m, SEG); munmap(p3m, SEG);
    }

    // 4. Residency-budget-triggered trimming (res_budget_pressure + pkg_sweep + mem_trim)
    {
        uint64_t ws16 = 12124ull << 20;
        CHECK("budget pressure 0 below 75%", res_budget_pressure((ws16 * 74) / 100, ws16) == 0 && res_budget_pressure(0, ws16) == 0 && res_budget_pressure(ws16, 0) == 0);
        CHECK("budget pressure 1 at 75..84%", res_budget_pressure((ws16 * 75) / 100, ws16) == 1 && res_budget_pressure((ws16 * 84) / 100, ws16) == 1);
        CHECK("budget pressure 2 at 85..91%", res_budget_pressure((ws16 * 85) / 100, ws16) == 2 && res_budget_pressure((ws16 * 91) / 100, ws16) == 2);
        CHECK("budget pressure 3 at >=92%", res_budget_pressure((ws16 * 92) / 100, ws16) == 3 && res_budget_pressure(ws16, ws16) == 3);

        // Live integration: simulate residency set at 76% (sweep) and 93% (critical budget trim) with zero OS memory pressure
        g_tu_manual = 1; g_tu_now = 2000; g_sweep_on = 0; g_sweep_last = 0; g_budget_trim_last = 0; g_budget_trim_lv = 0;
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

        // Immediate next submission is rate-limited (no back-to-back trim within cooldown)
        uint64_t tr1 = atomic_load(&g_mp_trims);
        mtl_sub_begin(); finish();
        CHECK("budget-triggered mem_trim is rate-limited", atomic_load(&g_mp_trims) == tr1);

        // Escalating from 86% (bp==2 warn) to 93% (bp==3 critical) fires immediately without waiting PKG_SWEEP_DS,
        // oscillating across 85% (86% -> 80% -> 86%) does not bypass PKG_SWEEP_DS, dropping below 75% resets hysteresis,
        // and sustained critical re-trims after BUDGET_TRIM_CRIT_DS (1 s)
        g_budget_trim_last = 0; g_budget_trim_lv = 0;
        g_tu_now += 200;
        atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 86ull);
        uint64_t trw = atomic_load(&g_mp_trims);
        mtl_sub_begin(); finish();
        CHECK("86% residency budget triggers warn mem_trim", atomic_load(&g_mp_trims) == trw + 1 && g_budget_trim_lv == 2);
        g_tu_now += 2;   // 0.2 s later: dip to 80% (bp==1) and bounce back to 86% (bp==2) must NOT re-trim
        atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 80ull);
        mtl_sub_begin(); finish();
        atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 86ull);
        mtl_sub_begin(); finish();
        CHECK("86%->80%->86% oscillation respects PKG_SWEEP_DS hysteresis", atomic_load(&g_mp_trims) == trw + 1 && g_budget_trim_lv == 2);
        defer_drain(); res_commit();
        atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 93ull);
        mtl_sub_begin(); finish();
        CHECK("86%->93% escalation triggers critical mem_trim immediately", atomic_load(&g_mp_trims) == trw + 2 && g_budget_trim_lv == 3);
        g_tu_now += BUDGET_TRIM_CRIT_DS;
        atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 93ull);
        mtl_sub_begin(); finish();
        CHECK("sustained 93% critical mem_trim re-runs after BUDGET_TRIM_CRIT_DS", atomic_load(&g_mp_trims) == trw + 3);
        atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 70ull);
        mtl_sub_begin(); finish();
        CHECK("dropping below 75% resets budget trim hysteresis", g_budget_trim_lv == 0);
        g_tu_now += 2;
        atomic_store(&g_res_alloc_bytes, (real_ws / 100ull) * 86ull);
        mtl_sub_begin(); finish();
        CHECK("re-entering 86% after <75% triggers warn mem_trim again", atomic_load(&g_mp_trims) == trw + 4 && g_budget_trim_lv == 2);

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
        mtl_drain(); defer_drain_wait(); res_commit();
        @autoreleasepool {
            id<MTLTexture> cf = texf_w, cv = texv_w;
            os_unfair_lock_lock(&g_res_mu);
            int rf = cf && [g_res_objects containsObject:cf], rv = cv && [g_res_objects containsObject:cv];
            os_unfair_lock_unlock(&g_res_mu);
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
        mtl_sub_begin(); finish(); mtl_drain(); defer_drain_wait(); res_commit();
        CHECK("unmapping seg0 evicts finalized rt0 and live rt1 from g_alias and clears gws",
              own_alias_peek(&(alias_key){.pool = (uint64_t)(uintptr_t)&virt, .off = 0, .d = t0->d}) == nil &&
              own_alias_peek(&(alias_key){.pool = (uint64_t)(uintptr_t)&virt, .off = 2 * MB, .d = t1->d}) == nil &&
              tex_get(t1->serial) == nil && !g_treg[512].view && !gws_owned(va, va + MB));
        CHECK("rt_other in untouched seg1 stays in g_alias", own_alias_peek(&(alias_key){.pool = (uint64_t)(uintptr_t)&virt, .off = SEG, .d = to->d}) != nil);
        @autoreleasepool {
            id<MTLTexture> c0 = w0, c1 = w1, co = wo;
            os_unfair_lock_lock(&g_res_mu);
            int r0 = c0 && [g_res_objects containsObject:c0], r1 = c1 && [g_res_objects containsObject:c1], ro = co && [g_res_objects containsObject:co];
            os_unfair_lock_unlock(&g_res_mu);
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
        os_unfair_lock_lock(&g_mu);
        int i1_pre = pool_peek(va + SEG);
        CHECK("seg1 is wired gmem_map-only before REACH_SPAN", i1_pre >= 0 && g_pools[i1_pre].res && !g_pools[i1_pre].n_other);
        os_unfair_lock_unlock(&g_mu);
        NVNbuffer span_buf; buf_builder_t sbb = {.pool = &virt, .off = 2 * MB, .size = 8 * MB};
        CHECK("init 8 MiB buffer spanning seg0..seg2", h_nvnBufferInitialize(&span_buf, (const NVNbufferBuilder *)&sbb));
        void *sb_ptr = NULL; uint64_t sb_off = 0, sb_gpu = 0, sb_len = 0;
        CHECK("lookup creates REACH_SPAN over seg0..seg2", mtl_gpu_addr_len_why(va + 2 * MB, MTL_LEN_UNKNOWN, &sb_ptr, &sb_off, &sb_gpu, &sb_len, "late-reclaim") && sb_len == 8 * MB);
        os_unfair_lock_lock(&g_mu);
        int i1_post = pool_peek(va + SEG);
        CHECK("newly resident REACH_SPAN reclaims covered gmem_map-only seg1", i1_post >= 0 && !g_pools[i1_post].buf && !g_pools[i1_post].res);
        os_unfair_lock_unlock(&g_mu);
        CHECK("gmem_map still covers seg1 through REACH_SPAN", in_table(va + SEG + 4096));
        os_unfair_lock_lock(&g_smu); char why[256] = ""; int inv_ok = own_check_locked(why, sizeof why); os_unfair_lock_unlock(&g_smu);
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

        // Full-coverage multi-texture skip test on seg2:
        // - two contiguous 2 MiB textures (tx0 + tx1) plus a redundant overlapping 2 MiB texture (tx2) cover all 4 MiB;
        // - finalizing redundant tx2 must NOT clear gmem_skip or bump g_pool_gen (full coverage remains);
        // - finalizing tx0 uncovers [0, 2 MiB) and MUST immediately clear gmem_skip and bump g_pool_gen even while tx1 lives.
        NVNtextureBuilder tb; NVNtexture tx0, tx1, tx2;
        uint8_t *p2m = pages(SEG); pool_t p2; pool_init_sz(&p2, p2m, SEG, PHYS);
        CHECK("map seg2 for multi-texture skip test", map_req1(&virt, &p2, 2 * SEG, 0, SEG));
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D);
        h_nvnTextureBuilderSetWidth(&tb, 1024); h_nvnTextureBuilderSetHeight(&tb, 512);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);   // 1024x512 RGBA8 block-linear = 2 MiB
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, 2 * SEG);
        CHECK("init tx0 (first 2 MiB) in seg2", h_nvnTextureInitialize(&tx0, &tb));
        CHECK("half-covered seg2 stays in gmem_map", in_table(va + 2 * SEG + 2 * MB + 4096));
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, 2 * SEG + 2 * MB);
        CHECK("init tx1 (second 2 MiB) in seg2", h_nvnTextureInitialize(&tx1, &tb));
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, 2 * SEG);
        CHECK("init redundant overlapping tx2 in seg2", h_nvnTextureInitialize(&tx2, &tb));
        CHECK("seg2 excluded from gmem_map when full 4 MiB covered", !in_table(va + 2 * SEG + 4096));
        uint64_t pgen_tex = atomic_load(&g_pool_gen);
        id<MTLBuffer> gm_tex = gmem_map();
        h_nvnTextureFinalize(&tx2);
        os_unfair_lock_lock(&g_mu);
        int i2 = pool_peek(va + 2 * SEG);
        CHECK("finalizing redundant texture keeps seg2 gmem_skip and g_pool_gen unchanged", i2 >= 0 && g_pools[i2].gmem_skip && atomic_load(&g_pool_gen) == pgen_tex && gmem_map() == gm_tex);
        os_unfair_lock_unlock(&g_mu);
        h_nvnTextureFinalize(&tx0);
        CHECK("finalizing texture that uncovers half of seg2 clears gmem_skip and bumps g_pool_gen", atomic_load(&g_pool_gen) != pgen_tex && in_table(va + 2 * SEG + 4096));
        h_nvnTextureFinalize(&tx1);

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

        CHECK("fully-covered ordinary pool excluded from gmem_map; partial uncovered half & empty pools admitted",
              !in_table(va_full + 4096) && !in_table(va_part + 4096) && in_table(va_part + MB + 4096) && in_table(va_late + 4096));
        os_unfair_lock_lock(&g_mu);
        int ifull = pool_peek(va_full), ipart = pool_peek(va_part), ilate = pool_peek(va_late);
        CHECK("fully-covered ordinary pool not resident and marked gmem_skip", ifull >= 0 && !g_pools[ifull].res && g_pools[ifull].gmem_skip);
        CHECK("partially-covered ordinary pool carves out 1 MiB texture and wires only 1 MiB uncovered sub-buffer",
              ipart >= 0 && !g_pools[ipart].res && !g_pools[ipart].gmem_skip &&
              g_pools[ipart].ngsubs == 1 && pool_gsubs_bytes_locked(&g_pools[ipart]) == MB);
        CHECK("empty ordinary pool wired before late texture init", ilate >= 0 && g_pools[ilate].res && !g_pools[ilate].gmem_skip);
        os_unfair_lock_unlock(&g_mu);

        // Late full-coverage texture init on already-wired ordinary pool reclaims its gmem_map-only buffer
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&p_late, 0);
        CHECK("init full-coverage tex in already-wired ordinary pool", h_nvnTextureInitialize(&t_late, &tb));
        CHECK("late full-coverage ordinary pool removed from gmem_map and reclaimed", !in_table(va_late + 4096));
        os_unfair_lock_lock(&g_mu);
        ilate = pool_peek(va_late);
        CHECK("late ordinary pool buffer defer-reclaimed", ilate >= 0 && !g_pools[ilate].buf && !g_pools[ilate].res && g_pools[ilate].gmem_skip);
        os_unfair_lock_unlock(&g_mu);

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

        // BIG_MIN ordinary pool routes NVNbuffer into g_bbuf (in_vbuf == 2) without touching g_vbuf, and cleans up on Finalize.
        {
            uint8_t *m_big = mmap(NULL, MTL_BIG_POOL_MIN, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
            CHECK("alloc BIG_MIN ordinary pool memory", m_big != MAP_FAILED);
            pool_t p_big; pool_init_sz(&p_big, m_big, MTL_BIG_POOL_MIN, UE_FLAGS);
            NVNbuffer b_big; buf_builder_t bbb = {.pool = &p_big, .off = 4096, .size = 65536};
            size_t bbuf_n0 = atomic_load(&g_bbuf_n), vbuf_n1 = atomic_load(&g_vbuf_n);
            CHECK("BIG_MIN NVNbuffer tracks in g_bbuf (in_vbuf=2) without entering g_vbuf",
                  h_nvnBufferInitialize(&b_big, (const NVNbufferBuilder *)&bbb) &&
                  ((const buf_t *)&b_big)->in_vbuf == 2 &&
                  atomic_load(&g_bbuf_n) == bbuf_n0 + 1 && atomic_load(&g_vbuf_n) == vbuf_n1);
            h_nvnBufferFinalize(&b_big);
            CHECK("BIG_MIN NVNbuffer finalize removes g_bbuf entry", atomic_load(&g_bbuf_n) == bbuf_n0);
            CHECK("BIG_MIN NVNbuffer re-init before pool finalize", h_nvnBufferInitialize(&b_big, (const NVNbufferBuilder *)&bbb));
            h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p_big);
            CHECK("BIG_MIN pool finalize drops remaining g_bbuf entries", atomic_load(&g_bbuf_n) == bbuf_n0);
            munmap(m_big, MTL_BIG_POOL_MIN);
        }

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

    // 5. pv_mesh_draw indirect indexed draw on a multi-segment sparse virtual pool, 32-bit restart index on 16-bit draw,
    //    in-pass vertex barrier (g_pass_vbar) pass split, and chunked big pool promotion (GitHub issue #4199).
    {
        MTLCompileOptions *opts = [MTLCompileOptions new];
        opts.languageVersion = MTLLanguageVersion3_2;
        NSError *err = nil;
        NSString *pvmSrc =
            @"#include <metal_stdlib>\nusing namespace metal;\n"
             "struct dm_vstream { device const uchar *base; uint stride; uint divisor; };\n"
             "struct dm_vlayout { dm_vstream s[16]; uint attr[32]; };\n"
             "struct dm_pv_draw { device const uchar *ib; device const uint *ind; uint itype, prim, first, count; int base_vertex; uint base_instance, restart, ri; };\n"
             "struct dm_pv_vout { float4 pos [[position]]; };\n"
             "struct dm_pv_prim { bool culled [[primitive_culled]]; float4 pv0 [[user(locn70)]]; float4 pv1 [[user(locn71)]]; float4 pv2 [[user(locn72)]]; };\n"
             "[[mesh]] void dm_pvm(metal::mesh<dm_pv_vout, dm_pv_prim, 96, 32, metal::topology::triangle> m,\n"
             "                     constant dm_vlayout &lay [[buffer(16)]], constant dm_pv_draw &d [[buffer(12)]],\n"
             "                     uint t [[thread_index_in_threadgroup]], uint3 tg [[threadgroup_position_in_grid]]) {\n"
             "    threadgroup uint4 s[96]; threadgroup uchar cut[96];\n"
             "    uint cnt = d.ind ? d.ind[0] : d.count;\n"
             "    uint first = d.ind ? d.ind[2] : d.first;\n"
             "    int bv = d.ind ? int(d.ind[3]) : d.base_vertex;\n"
             "    uint np = min(32u, cnt / 3u - tg.x * 32u);\n"
             "    if (t < np * 3u) {\n"
             "        uint raw = uint(((device const ushort *)d.ib)[first + tg.x * 96u + t]);\n"
             "        bool r = d.restart != 0u && raw == d.ri;\n"
             "        cut[t] = uchar(r);\n"
             "        uint vid = r ? 0u : (raw + uint(bv) + tg.y * 3u);\n"
             "        device const uint *v = (device const uint *)(lay.s[0].base + vid * 32u);\n"
             "        m.set_vertex(t, dm_pv_vout{float4(as_type<float>(v[0]), as_type<float>(v[1]), as_type<float>(v[2]), as_type<float>(v[3]))});\n"
             "        s[t] = uint4(v[4], v[5], v[6], v[7]);\n"
             "    }\n"
             "    if (t == 0u) m.set_primitive_count(np);\n"
             "    threadgroup_barrier(mem_flags::mem_threadgroup);\n"
             "    if (t < np) {\n"
             "        uint b = t * 3u;\n"
             "        bool c0 = (cut[b] | cut[b + 1u] | cut[b + 2u]) != 0u;\n"
             "        m.set_index(b, b); m.set_index(b + 1u, b + 1u); m.set_index(b + 2u, b + 2u);\n"
             "        m.set_primitive(t, dm_pv_prim{c0, as_type<float4>(s[b]), as_type<float4>(s[b + 1u]), as_type<float4>(s[b + 2u])});\n"
             "    }\n"
             "}\n"
             "struct fs_in { float4 pos [[position]]; float4 pv0 [[user(locn70), flat]]; float4 pv1 [[user(locn71), flat]]; float4 pv2 [[user(locn72), flat]]; };\n"
             "fragment float4 main0(fs_in in [[stage_in]]) {\n"
             "    bool ok = as_type<uint4>(in.pv0).x == 0x00123456u && as_type<uint4>(in.pv1).x == 0x007fffffu && as_type<uint4>(in.pv2).x == 0x80123456u;\n"
             "    return ok ? float4(0.0f, 1.0f, 0.0f, 1.0f) : float4(1.0f, 0.0f, 0.0f, 1.0f);\n"
             "}\n";
        id<MTLLibrary> pvLib = [g_dev newLibraryWithSource:pvmSrc options:opts error:&err];
        id<MTLFunction> mfn = pvLib ? [pvLib newFunctionWithName:@"dm_pvm"] : nil;
        id<MTLFunction> ffn = pvLib ? [pvLib newFunctionWithName:@"main0"] : nil;
        CHECK("pv_mesh synthetic MSL 3.2 library compiles", pvLib != nil && mfn != nil && ffn != nil);

        NvShader *vs = [NvShader new]; vs->stage = 0; strlcpy(vs->key, "pvm_vs_test", sizeof vs->key);
        vs->rf.pvm_prims = 32; vs->rf.pvm_mask = 1u << 2; vs->rf.pvm_pull = 1; vs->rf.nv = 1; vs->rf.v[0].nvn = 0;
        vs->pvm_lib = pvLib; vs->pvm_fn = mfn; vs->pvm_state = 1;
        NvShader *fs = [NvShader new]; fs->stage = 1; strlcpy(fs->key, "pvm_fs_test", sizeof fs->key);
        fs->rf.pv_mask = 1u << 2; fs->rf.color_known = 1; fs->rf.color_mask = 1;
        fs->fn = ffn; fs->pv_lib = pvLib; fs->pv_lib_state = 1;
        NvProg *npr = [NvProg new]; npr->sh[0] = vs; npr->sh[1] = fs; npr->stages = 3;
        prog_t prog = {.magic = MAGIC('P', 'R', 'O', 'G'), .serial = nvn_new_serial()};
        prog_serial_put(prog.serial, npr);

        MTLTextureDescriptor *rtd = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:16 height:16 mipmapped:NO];
        rtd.storageMode = MTLStorageModeShared; rtd.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
        id<MTLTexture> rtTex = [g_dev newTextureWithDescriptor:rtd];
        res_add(rtTex);
        tex_t rt = {.magic = MAGIC('T', 'E', 'X', 0), .serial = nvn_new_serial(),
                    .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 16, .height = 16, .depth = 1, .levels = 1, .samples = 1}};
        serial_put(rt.serial, rtTex);

        // 5a. Multi-segment 8 MiB sparse virtual pool index buffer (indices live in seg1 at 4 MiB + 0x1000)
        uint8_t *pm0 = pages(SEG), *pm1 = pages(SEG);
        pool_t p0, p1, virt;
        pool_init_sz(&p0, pm0, SEG, PHYS);
        pool_init_sz(&p1, pm1, SEG, PHYS);
        pool_init_sz(&virt, NULL, 2 * SEG, VIRT_GPU);
        CHECK("map pv_mesh sparse seg0 and seg1", map_req1(&virt, &p0, 0, 0, SEG) && map_req1(&virt, &p1, SEG, 0, SEG));
        NVNbuffer ibBuf; buf_builder_t ibb = {.pool = &virt, .off = 0, .size = 2 * SEG};
        CHECK("init 8 MiB sparse NVNbuffer for indirect index buffer", h_nvnBufferInitialize(&ibBuf, (const NVNbufferBuilder *)&ibb));
        uint64_t ibVa = h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&virt);
        // Fullscreen CCW triangle vertices in p0 at +0x1000
        typedef struct { float pos[4]; uint32_t pv[4]; } PvVert;
        PvVert *verts = (PvVert *)(pm0 + 0x1000);
        verts[0] = (PvVert){{-1.0f, -1.0f, 0.5f, 1.0f}, {0x00123456u, 0, 0, 0}};
        verts[1] = (PvVert){{ 3.0f, -1.0f, 0.5f, 1.0f}, {0x007fffffu, 0, 0, 0}};
        verts[2] = (PvVert){{-1.0f,  3.0f, 0.5f, 1.0f}, {0x80123456u, 0, 0, 0}};
        // Indices in seg1 (p1 + 0x1000): first draw {0, 1, 2}, second draw {65533, 65534, 65535} with baseVertex=-65533
        uint16_t *idx1 = (uint16_t *)(pm1 + 0x1000);
        idx1[0] = 0; idx1[1] = 1; idx1[2] = 2;
        idx1[3] = 65533u; idx1[4] = 65534u; idx1[5] = 65535u;
        // Indirect records in p0 at +0x2000 and +0x2020
        uint32_t *rec0 = (uint32_t *)(pm0 + 0x2000);
        rec0[0] = 3u; rec0[1] = 1u; rec0[2] = (uint32_t)((SEG + 0x1000u) / 2u); rec0[3] = 0u; rec0[4] = 0u;
        uint32_t *rec1 = (uint32_t *)(pm0 + 0x2020);
        rec1[0] = 3u; rec1[1] = 1u; rec1[2] = (uint32_t)((SEG + 0x1000u) / 2u) + 3u; rec1[3] = (uint32_t)(int32_t)-65533; rec1[4] = 0u;

        int save_pv_hw = g_pv_hw; g_pv_hw = 0;
        state_reset(); memset(&R, 0, sizeof R);
        S.prog = &prog; S.bst[0] = &prog; S.bst[1] = &prog;
        S.nattr = 1; S.attr[0] = (va_st){.fmt = 0x2e, .offset = 0, .stream = 0};
        S.stream[0].stride = 32; S.vbuf[0] = (NVNbufferRange){.address = ibVa + 0x1000, .size = 96};
        R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &rt; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 1);

        mtl_sub_begin();
        p_draw_idx di0 = {.prim = 4, .itype = 1, .instances = 1, .ibuf = ibVa, .ind = ibVa + 0x2000};
        CHECK("pv_mesh_draw handles multi-segment sparse indirect indexed draw", pv_mesh_draw(npr, NULL, &di0) == 1);
        CHECK("pv_mesh_draw builds 8 MiB REACH_SPAN for indirect index buffer", count_span_entries() == 1);
        finish();
        uint8_t px[4] = {0};
        [rtTex getBytes:px bytesPerRow:64 fromRegion:MTLRegionMake2D(8, 8, 1, 1) mipmapLevel:0];
        CHECK("pv_mesh_draw reads indices past 4 MiB segment boundary (green pixel)", px[0] == 0 && px[1] == 255 && px[2] == 0 && px[3] == 255);

        // 5b. 32-bit restart index 0xffffffff on 16-bit indirect draw must NOT cull vertex 0xffff,
        //     and an open render pass with g_pass_vbar=1 must split before MTLStageMesh draws.
        S.restart = (p_prim_restart){.on = 1, .index = 0xffffffffu};
        R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 1);
        mtl_sub_begin();
        void *open_enc = rp_begin_ex_ref(0);
        CHECK("open render pass before g_pass_vbar test", open_enc != NULL);
        uint64_t pass_before = g_stat_pass;
        g_rp.vbar = 1;
        p_draw_idx di1 = {.prim = 4, .itype = 1, .instances = 1, .ibuf = ibVa, .ind = ibVa + 0x2020};
        CHECK("pv_mesh_draw handles 16-bit draw with 0xffffffff restart and g_pass_vbar", pv_mesh_draw(npr, NULL, &di1) == 1);
        CHECK("pv_mesh_draw splits render pass after in-pass vertex barrier", g_stat_pass > pass_before);
        finish();
        memset(px, 0, sizeof px);
        [rtTex getBytes:px bytesPerRow:64 fromRegion:MTLRegionMake2D(8, 8, 1, 1) mipmapLevel:0];
        CHECK("0xffffffff restart index does not mask to 0xffff on 16-bit draw (green pixel)", px[0] == 0 && px[1] == 255 && px[2] == 0 && px[3] == 255);
        S.restart.on = 0;

        // 5c. Chunked 256 MiB big pool: pv_mesh_draw must promote via big_prepare_draw before resolving di->ibuf,
        //     so indices at +48 MiB (past the 16-32 MiB stride-0 chunk) draw cleanly instead of reading out-of-bounds/retired chunks.
        uint8_t *bigMem = pages(BIG_MIN);
        pool_t bigPool; pool_init_sz(&bigPool, bigMem, BIG_MIN, PHYS);
        uint64_t bigVa = (uint64_t)(uintptr_t)bigMem;
        // Touch stride 0 with a small lookup so bigPool starts chunked (g_big_chunked_n > 0)
        void *cb = NULL; uint64_t co = 0, cg = 0;
        CHECK("small lookup creates stride-0 chunk on 256 MiB pool", mtl_gpu_addr(bigVa, 4096, &cb, &co, &cg) && atomic_load(&g_big_chunked_n) > 0);
        memcpy(bigMem + 0x1000, verts, sizeof(PvVert) * 3);
        uint16_t *bigIdx = (uint16_t *)(bigMem + 48 * MB);
        bigIdx[0] = 0; bigIdx[1] = 1; bigIdx[2] = 2;
        uint32_t *bigRec = (uint32_t *)(bigMem + 0x2000);
        bigRec[0] = 3u; bigRec[1] = 1u; bigRec[2] = (uint32_t)((48 * MB) / 2u); bigRec[3] = 0u; bigRec[4] = 0u;
        S.vbuf[0] = (NVNbufferRange){.address = bigVa + 0x1000, .size = 96};
        R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 1);
        mtl_sub_begin();
        p_draw_idx di2 = {.prim = 4, .itype = 1, .instances = 1, .ibuf = bigVa, .ind = bigVa + 0x2000};
        CHECK("pv_mesh_draw handles chunked 256 MiB big pool indirect index buffer", pv_mesh_draw(npr, NULL, &di2) == 1);
        finish();
        memset(px, 0, sizeof px);
        [rtTex getBytes:px bytesPerRow:64 fromRegion:MTLRegionMake2D(8, 8, 1, 1) mipmapLevel:0];
        CHECK("pv_mesh_draw reads indices at +48 MiB after big-pool promotion (green pixel)", px[0] == 0 && px[1] == 255 && px[2] == 0 && px[3] == 255);

        // 5d. mdx_run_core / mdx_prescan across OP_UPDATE_UB:
        //     Draw 1 (indirect at recA) triggers mdx_run_core lookahead past OP_UPDATE_UB writing recB (a different address)
        //     before Draw 2 (indirect at recB). Previously mdx_run_core skipped OP_UPDATE_UB because recB was not yet in q[],
        //     pre-masked stale red bytes of recB, and never set g_mdx_stop, so Draw 2 drew stale red instead of fresh green.
        //     Also verify a subsequent OP_UPDATE_UB overwriting recB again (now cached in g_mdx) invalidates g_mdx_epoch.
        PvVert *v6 = (PvVert *)(pm0 + 0x3000);
        // Verts 0..2: red (bad pv0) fullscreen; Verts 3..5: green (good pv0) fullscreen; Verts 6..8: offscreen
        v6[0] = (PvVert){{-1.0f, -1.0f, 0.5f, 1.0f}, {0xDEADBEEFu, 0, 0, 0}};
        v6[1] = (PvVert){{ 3.0f, -1.0f, 0.5f, 1.0f}, {0xDEADBEEFu, 0, 0, 0}};
        v6[2] = (PvVert){{-1.0f,  3.0f, 0.5f, 1.0f}, {0xDEADBEEFu, 0, 0, 0}};
        v6[3] = verts[0]; v6[4] = verts[1]; v6[5] = verts[2];
        v6[6] = (PvVert){{-10.0f, -10.0f, 0.5f, 1.0f}, {0, 0, 0, 0}};
        v6[7] = (PvVert){{ -9.0f, -10.0f, 0.5f, 1.0f}, {0, 0, 0, 0}};
        v6[8] = (PvVert){{-10.0f,  -9.0f, 0.5f, 1.0f}, {0, 0, 0, 0}};
        uint16_t *idxU = (uint16_t *)(pm0 + 0x4000);
        idxU[0] = 0; idxU[1] = 1; idxU[2] = 2;   // red
        idxU[3] = 3; idxU[4] = 4; idxU[5] = 5;   // green
        idxU[6] = 6; idxU[7] = 7; idxU[8] = 8;   // offscreen
        uint32_t *recA = (uint32_t *)(pm0 + 0x5000);
        uint32_t *recB = (uint32_t *)(pm0 + 0x5100);
        recA[0] = 3u; recA[1] = 1u; recA[2] = 6u; recA[3] = 0u; recA[4] = 0u;   // offscreen
        recB[0] = 3u; recB[1] = 1u; recB[2] = 0u; recB[3] = 0u; recB[4] = 0u;   // STALE: points to RED!
        uint32_t freshGreen[5] = {3u, 1u, 3u, 0u, 0u};                          // FRESH: points to GREEN!
        uint8_t cmdBuf[512]; size_t co2 = 0;
        #define EMIT_OP(OP, PTR, SZ) do { op_hdr h_ = {(OP), (uint32_t)(8 + (SZ))}; memcpy(cmdBuf + co2, &h_, 8); if (SZ) memcpy(cmdBuf + co2 + 8, (PTR), (SZ)); co2 += 8 + (SZ); } while (0)
        p_draw_idx dA = {.prim = 4, .itype = 1, .instances = 1, .ibuf = ibVa + 0x4000, .ind = ibVa + 0x5000};
        p_draw_idx dB = {.prim = 4, .itype = 1, .instances = 1, .ibuf = ibVa + 0x4000, .ind = ibVa + 0x5100};
        struct { uint64_t dst, n; uint32_t data[5]; } updB = {ibVa + 0x5100, sizeof freshGreen, {3u, 1u, 3u, 0u, 0u}};
        EMIT_OP(OP_DRAW_IDX, &dA, sizeof dA);
        EMIT_OP(OP_UPDATE_UB, &updB, sizeof updB);
        EMIT_OP(OP_DRAW_IDX, &dB, sizeof dB);
        EMIT_OP(OP_END, NULL, 0);
        S.vbuf[0] = (NVNbufferRange){.address = ibVa + 0x3000, .size = sizeof(PvVert) * 9};
        R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 1);
        mtl_sub_begin();
        mtl_exec(cmdBuf);
        finish();
        memset(px, 0, sizeof px);
        [rtTex getBytes:px bytesPerRow:64 fromRegion:MTLRegionMake2D(8, 8, 1, 1) mipmapLevel:0];
        CHECK("mdx_run_core does not pre-mask pv_mesh indirect draw past intervening OP_UPDATE_UB (green pixel)", px[0] == 0 && px[1] == 255 && px[2] == 0 && px[3] == 255);

        // 5d-2. mdx_prescan() (non-indirect draw opens pass with nq==0) -> OP_UPDATE_UB(recB) -> indirect pv_mesh(recB):
        //       g_mdx_runs > 0 from earlier draws, so the leading direct draw invokes mdx_prescan() before OP_UPDATE_UB.
        recB[0] = 3u; recB[1] = 1u; recB[2] = 0u; recB[3] = 0u; recB[4] = 0u;   // STALE: points to RED!
        co2 = 0;
        p_draw_idx dDir = {.prim = 4, .itype = 1, .count = 3, .instances = 1, .ibuf = ibVa + 0x4000 + 12};   // offscreen direct draw
        EMIT_OP(OP_DRAW_IDX, &dDir, sizeof dDir);
        EMIT_OP(OP_UPDATE_UB, &updB, sizeof updB);
        EMIT_OP(OP_DRAW_IDX, &dB, sizeof dB);
        EMIT_OP(OP_END, NULL, 0);
        R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 1);
        mtl_sub_begin();
        mtl_exec(cmdBuf);
        finish();
        memset(px, 0, sizeof px);
        [rtTex getBytes:px bytesPerRow:64 fromRegion:MTLRegionMake2D(8, 8, 1, 1) mipmapLevel:0];
        CHECK("mdx_prescan does not pre-mask pv_mesh indirect draw past intervening OP_UPDATE_UB (green pixel)", px[0] == 0 && px[1] == 255 && px[2] == 0 && px[3] == 255);

        // 5e. Same-address reuse across OP_UPDATE_UB + deferred OP_UPDATE_UB into indirect index buffer:
        //     Draw 1 (recB -> red), OP_UPDATE_UB overwrites idxU[0..2] from {0,1,2} (red) to {3,4,5} (green),
        //     OP_UPDATE_UB rewrites recB -> {first=0}, Draw 2 (recB) must see BOTH updates (green pixel).
        recB[0] = 3u; recB[1] = 1u; recB[2] = 0u; recB[3] = 0u; recB[4] = 0u;
        idxU[0] = 0; idxU[1] = 1; idxU[2] = 2;   // red initially
        co2 = 0;
        struct { uint64_t dst, n; uint16_t idx[4]; } updIdx = {ibVa + 0x4000, 6, {3, 4, 5, 0}};
        struct { uint64_t dst, n; uint32_t data[5]; } updB2 = {ibVa + 0x5100, 20, {3u, 1u, 0u, 0u, 0u}};
        EMIT_OP(OP_DRAW_IDX, &dB, sizeof dB);
        EMIT_OP(OP_UPDATE_UB, &updIdx, sizeof updIdx);
        EMIT_OP(OP_UPDATE_UB, &updB2, sizeof updB2);
        EMIT_OP(OP_DRAW_IDX, &dB, sizeof dB);
        EMIT_OP(OP_END, NULL, 0);
        R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 1);
        mtl_sub_begin();
        mtl_exec(cmdBuf);
        finish();
        memset(px, 0, sizeof px);
        [rtTex getBytes:px bytesPerRow:64 fromRegion:MTLRegionMake2D(8, 8, 1, 1) mipmapLevel:0];
        CHECK("OP_UPDATE_UB invalidates cached mdx entry and lands before indirect index read (green pixel)", px[0] == 0 && px[1] == 255 && px[2] == 0 && px[3] == 255);

        // 5e-2. Two indirect-count multi-draws of two records, one record apart, with the same count (1): the record both reach (green) is past
        //       the count at index 1 of the first call and live at index 0 of the second, so it needs a mask for each index (mdx_idx).
        uint32_t *recM = (uint32_t *)(pm0 + 0x5200);
        for (int r = 0; r < 3; r++) memcpy(recM + 8 * r, (uint32_t[5]){3u, 1u, r == 1 ? 3u : 6u, 0u, 0u}, 20);   // offscreen, green, offscreen
        *(uint32_t *)(pm0 + 0x5300) = 1u;
        co2 = 0;
        for (int k = 0; k < 4; k++) {
            p_draw_idx dM = {.prim = 4, .itype = 1, .instances = 1, .ibuf = ibVa + 0x4000, .ind = ibVa + 0x5200 + 32u * (uint32_t)(k / 2 + k % 2), .mdi_cnt = ibVa + 0x5300, .mdi_i = k % 2};
            EMIT_OP(OP_DRAW_IDX, &dM, sizeof dM);
        }
        EMIT_OP(OP_END, NULL, 0);
        R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 1);
        mtl_sub_begin();
        mtl_exec(cmdBuf);
        finish();
        memset(px, 0, sizeof px);
        [rtTex getBytes:px bytesPerRow:64 fromRegion:MTLRegionMake2D(8, 8, 1, 1) mipmapLevel:0];
        CHECK("pv_mesh multi-draws one record apart mask the shared record at each index (green pixel)", px[0] == 0 && px[1] == 255 && px[2] == 0 && px[3] == 255);
        #undef EMIT_OP

        // 5f. Direct instanced pv_mesh draw (instances=2) verifies RO_R_MESH preserves grid height under DM_NVN_ENC_THREAD=1:
        //     with idx={0,1,2}, instance 0 (tg.y=0) draws offscreen verts 0..2 and instance 1 (tg.y=1) draws green verts 3..5.
        v6[0] = v6[6]; v6[1] = v6[7]; v6[2] = v6[8];
        idxU[0] = 0; idxU[1] = 1; idxU[2] = 2;
        R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 1);
        mtl_sub_begin();
        p_draw_idx dInst = {.prim = 4, .itype = 1, .count = 3, .instances = 2, .ibuf = ibVa + 0x4000};
        CHECK("pv_mesh_draw handles direct instanced draw (instances=2)", pv_mesh_draw(npr, NULL, &dInst) == 1);
        finish();
        memset(px, 0, sizeof px);
        [rtTex getBytes:px bytesPerRow:64 fromRegion:MTLRegionMake2D(8, 8, 1, 1) mipmapLevel:0];
        CHECK("direct instanced pv_mesh draw renders instance 1 under encode thread (green pixel)", px[0] == 0 && px[1] == 255 && px[2] == 0 && px[3] == 255);

        // 5g. Truncated cross-segment explicit-size REACH_SPAN must NOT satisfy MTL_LEN_UNKNOWN for indirect index buffers:
        //     3 contiguous 4 MiB segments (12 MiB total), explicit 6 MiB lookup builds a 6 MiB REACH_SPAN and caches it in t_pc,
        //     then indirect pv_mesh_draw at seg0 with firstIndex in seg2 (+8 MiB + 0x1000) must widen to 12 MiB instead of reading OOB.
        {
            uint8_t *sm0 = pages(SEG), *sm1 = pages(SEG), *sm2 = pages(SEG);
            pool_t sp0, sp1, sp2, svirt;
            pool_init_sz(&sp0, sm0, SEG, PHYS);
            pool_init_sz(&sp1, sm1, SEG, PHYS);
            pool_init_sz(&sp2, sm2, SEG, PHYS);
            pool_init_sz(&svirt, NULL, 3 * SEG, VIRT_GPU);
            CHECK("map 12 MiB 3-segment sparse pool for 5g", map_req1(&svirt, &sp0, 0, 0, SEG) && map_req1(&svirt, &sp1, SEG, 0, SEG) && map_req1(&svirt, &sp2, 2 * SEG, 0, SEG));
            uint64_t sva = h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&svirt);
            memcpy(sm0 + 0x1000, verts, sizeof(PvVert) * 3);
            uint16_t *sidx = (uint16_t *)(sm2 + 0x1000);
            sidx[0] = 0; sidx[1] = 1; sidx[2] = 2;
            uint32_t *srec = (uint32_t *)(sm0 + 0x2000);
            srec[0] = 3u; srec[1] = 1u; srec[2] = (uint32_t)((2 * SEG + 0x1000u) / 2u); srec[3] = 0u; srec[4] = 0u;
            void *smb = NULL; uint64_t smo = 0, sgpu = 0;
            CHECK("explicit 6 MiB cross-segment lookup succeeds and caches REACH_SPAN", mtl_gpu_addr(sva, 6 * MB, &smb, &smo, &sgpu) && smb);
            uint64_t ib_g = 0, ib_rem = 0;
            CHECK("MTL_LEN_UNKNOWN does not reuse truncated 6 MiB REACH_SPAN (widens to 12 MiB)", ib_gpu_addr_why(sva, MTL_LEN_UNKNOWN, &ib_g, &ib_rem, "test 5g") && ib_rem >= 3 * SEG);
            S.vbuf[0] = (NVNbufferRange){.address = sva + 0x1000, .size = 96};
            R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 1);
            mtl_sub_begin();
            p_draw_idx d5g = {.prim = 4, .itype = 1, .instances = 1, .ibuf = sva, .ind = sva + 0x2000};
            CHECK("pv_mesh_draw handles indirect index buffer in seg2 after 6 MiB REACH_SPAN", pv_mesh_draw(npr, NULL, &d5g) == 1);
            finish();
            memset(px, 0, sizeof px);
            [rtTex getBytes:px bytesPerRow:64 fromRegion:MTLRegionMake2D(8, 8, 1, 1) mipmapLevel:0];
            CHECK("pv_mesh_draw reads seg2 indices past prior 6 MiB REACH_SPAN (green pixel)", px[0] == 0 && px[1] == 255 && px[2] == 0 && px[3] == 255);
            h_nvnMemoryPoolFinalize((NVNmemoryPool *)&svirt);
            h_nvnMemoryPoolFinalize((NVNmemoryPool *)&sp0);
            h_nvnMemoryPoolFinalize((NVNmemoryPool *)&sp1);
            h_nvnMemoryPoolFinalize((NVNmemoryPool *)&sp2);
            mtl_drain(); munmap(sm0, SEG); munmap(sm1, SEG); munmap(sm2, SEG);
        }

        // 5h. Mid-pass mdx_run_core whose rp_end() bumps g_mdx_epoch (via rt_mirror_defer on a CPU-readable render target):
        //     previously g_mdx_ep stayed at the pre-rp_end() epoch, so mdx_find_ex() immediately failed and logged
        //     [RED] pre-Apple10 LDTRAM fallback unavailable: indirect draw arguments not in GPU memory.
        {
            uint8_t *rtm = pages(65536);
            pool_t rtp; pool_init_sz(&rtp, rtm, 65536, PHYS);
            tex_t rt_cpu = rt;
            rt_cpu.serial = nvn_new_serial();
            rt_cpu.mem = rtm; rt_cpu.L.size = 1024; rt_cpu.pool = &rtp;
            serial_put(rt_cpu.serial, rtTex);
            S.vbuf[0] = (NVNbufferRange){.address = ibVa + 0x1000, .size = 96};
            R.rt.color[0] = &rt_cpu; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 1);
            mtl_sub_begin();
            void *enc5h = rp_begin_ex_ref(0);
            CHECK("open render pass with CPU-readable RT for 5h", enc5h != NULL);
            // Register rt_cpu in g_rtm so rp_end() triggers rt_mirror_defer() -> g_mdx_epoch++
            g_rtm[g_nrtm++] = (typeof(g_rtm[0])){rt_cpu, (void *)CFBridgingRetain(rtTex), 0, 0, 1};
            uint64_t ep_before = g_mdx_epoch;
            p_draw_idx d5h = {.prim = 4, .itype = 1, .instances = 1, .ibuf = ibVa, .ind = ibVa + 0x2000};
            CHECK("pv_mesh_draw succeeds when mid-pass rp_end() bumps g_mdx_epoch", pv_mesh_draw(npr, NULL, &d5h) == 1);
            CHECK("rp_end() bumped g_mdx_epoch and mdx_live() stayed valid", g_mdx_epoch > ep_before && mdx_live());
            // Also verify mtl_sub_coalesce_step() invalidates cached mdx entries and g_mdx_stop
            g_mdx_stop = (const uint8_t *)0x1234;
            mtl_sub_coalesce_step(0, 1, 0, 1);
            CHECK("mtl_sub_coalesce_step invalidates mdx_live and clears g_mdx_stop", !mdx_live() && g_mdx_stop == NULL);
            finish();
            memset(px, 0, sizeof px);
            [rtTex getBytes:px bytesPerRow:64 fromRegion:MTLRegionMake2D(8, 8, 1, 1) mipmapLevel:0];
            CHECK("mid-pass rp_end() pv_mesh indirect draw renders cleanly (green pixel)", px[0] == 0 && px[1] == 255 && px[2] == 0 && px[3] == 255);
            R.rt.color[0] = &rt;
            h_nvnMemoryPoolFinalize((NVNmemoryPool *)&rtp);
            mtl_drain(); munmap(rtm, 65536);
        }

        // 5i. Sparse virtual pool with an unmapped hole:
        //     - standalone DrawElementsIndirect (pv_mesh_draw + sib_plan)
        //     - inline multi-draw OP_DRAW_IDX (pv_mesh_draw + pv_mdx_next + sib_plan)
        //     - prescanned OP_MULTI_DRAW after a leading direct draw (mdx_prescan + sib_plan_range + pv_mdx_draw_range, 0 pass splits)
        {
            const size_t HPSZ = 65536, HVSZ = 320u << 10, HOLE_END = 256u << 10;
            uint8_t *hm0 = pages(HPSZ), *hm1 = pages(HPSZ);
            pool_t hp0, hp1, hvirt;
            pool_init_sz(&hp0, hm0, HPSZ, PHYS);
            pool_init_sz(&hp1, hm1, HPSZ, PHYS);
            pool_init_sz(&hvirt, NULL, HVSZ, VIRT_GPU);
            CHECK("map sparse pool with unmapped hole for 5i", map_req1(&hvirt, &hp0, 0, 0, HPSZ) && map_req1(&hvirt, &hp1, HOLE_END, 0, HPSZ));
            uint64_t hva = h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&hvirt);
            PvVert *hv = (PvVert *)(hm0 + 0x1000);
            hv[0] = v6[6]; hv[1] = v6[7]; hv[2] = v6[8];                 // offscreen
            hv[3] = verts[0]; hv[4] = verts[1]; hv[5] = verts[2];        // green
            hv[6] = (PvVert){{-1.0f, -1.0f, 0.5f, 1.0f}, {0xDEADBEEFu, 0, 0, 0}};   // red (masked out)
            hv[7] = (PvVert){{ 3.0f, -1.0f, 0.5f, 1.0f}, {0xDEADBEEFu, 0, 0, 0}};
            hv[8] = (PvVert){{-1.0f,  3.0f, 0.5f, 1.0f}, {0xDEADBEEFu, 0, 0, 0}};
            uint16_t *hidx = (uint16_t *)hm1;
            for (uint16_t k = 0; k < 9; k++) hidx[k] = k;
            uint32_t *hrec = (uint32_t *)(hm0 + 0x2000);
            memset(hrec, 0, 16 * 20);
            uint32_t base_fi = (uint32_t)(HOLE_END / 2u);
            hrec[0]  = 3u; hrec[1]  = 1u; hrec[2]  = base_fi + 0u;   // offscreen
            hrec[5]  = 3u; hrec[6]  = 1u; hrec[7]  = base_fi + 3u;   // green
            hrec[10] = 3u; hrec[11] = 1u; hrec[12] = base_fi + 6u;   // red (index 2 >= count 2)
            *(uint32_t *)(hm0 + 0x3000) = 2u;
            CHECK("5i sparse pool with hole reports ib_is_sparse", ib_is_sparse(hva) == 1);
            S.vbuf[0] = (NVNbufferRange){.address = hva + 0x1000, .size = sizeof(PvVert) * 9};
            R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 1);
            mtl_sub_begin();
            p_draw_idx d5i = {.prim = 4, .itype = 1, .instances = 1, .ibuf = hva, .ind = hva + 0x2000 + 20};
            CHECK("pv_mesh_draw handles standalone DrawElementsIndirect across sparse hole", pv_mesh_draw(npr, NULL, &d5i) == 1);
            finish();
            memset(px, 0, sizeof px);
            [rtTex getBytes:px bytesPerRow:64 fromRegion:MTLRegionMake2D(8, 8, 1, 1) mipmapLevel:0];
            CHECK("pv_mesh_draw reads indices past unmapped sparse hole (green pixel)", px[0] == 0 && px[1] == 255 && px[2] == 0 && px[3] == 255);

            // Inline indirect-count multi-draw (OP_DRAW_IDX x 3) chains via pv_mdx_next over compacted sparse indices.
            uint8_t icmd[256]; size_t ico = 0;
            for (int k = 0; k < 3; k++) {
                p_draw_idx dm = {.prim = 4, .itype = 1, .instances = 1, .ibuf = hva, .ind = hva + 0x2000 + 20u * (uint32_t)k, .mdi_cnt = hva + 0x3000, .mdi_i = k};
                op_hdr hd = {OP_DRAW_IDX, (uint32_t)(8 + sizeof dm)};
                memcpy(icmd + ico, &hd, 8); memcpy(icmd + ico + 8, &dm, sizeof dm); ico += 8 + sizeof dm;
            }
            op_hdr hend = {OP_END, 8}; memcpy(icmd + ico, &hend, 8);
            uint64_t fast_before = g_pvm_fast;
            R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 1);
            mtl_sub_begin();
            mtl_exec(icmd);
            finish();
            memset(px, 0, sizeof px);
            [rtTex getBytes:px bytesPerRow:64 fromRegion:MTLRegionMake2D(8, 8, 1, 1) mipmapLevel:0];
            CHECK("pv_mesh inline multi-draw chains via pv_mdx_next over sparse compacted IB", g_pvm_fast == fast_before + 2);
            CHECK("pv_mesh inline multi-draw across sparse hole renders live green and masks past count", px[0] == 0 && px[1] == 255 && px[2] == 0 && px[3] == 255);

            // Prescanned OP_MULTI_DRAW (leading offscreen direct draw opens pass -> mdx_prescan uses MDXR_TAKE / sib_plan_range -> 0 splits, pv_mdx_draw_range).
            uint16_t *hdir = (uint16_t *)(hm0 + 0x3100);
            hdir[0] = 0; hdir[1] = 1; hdir[2] = 2;   // offscreen
            uint8_t mcmd[256]; size_t mco = 0;
            p_draw_idx lead = {.prim = 4, .itype = 1, .count = 3, .instances = 1, .ibuf = hva + 0x3100};   // offscreen direct draw
            op_hdr hlead = {OP_DRAW_IDX, (uint32_t)(8 + sizeof lead)};
            memcpy(mcmd + mco, &hlead, 8); memcpy(mcmd + mco + 8, &lead, sizeof lead); mco += 8 + sizeof lead;
            p_multi_draw md5i = {.ind = hva + 0x2000, .cnt = hva + 0x3000, .ibuf = hva, .stride = 20, .max = 16, .prim = 4, .itype = 1};
            op_hdr hmd = {OP_MULTI_DRAW, (uint32_t)(8 + sizeof md5i)};
            memcpy(mcmd + mco, &hmd, 8); memcpy(mcmd + mco + 8, &md5i, sizeof md5i); mco += 8 + sizeof md5i;
            memcpy(mcmd + mco, &hend, 8);
            fast_before = g_pvm_fast;
            uint64_t splits_before = g_mdx_splits;
            R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 1);
            mtl_sub_begin();
            mtl_exec(mcmd);
            finish();
            memset(px, 0, sizeof px);
            [rtTex getBytes:px bytesPerRow:64 fromRegion:MTLRegionMake2D(8, 8, 1, 1) mipmapLevel:0];
            CHECK("pv_mesh OP_MULTI_DRAW is prescanned via MDXR_TAKE / sib_plan_range without splitting pass", g_mdx_splits == splits_before && g_mdxr_n > 0);
            CHECK("pv_mesh OP_MULTI_DRAW uses pv_mdx_draw_range fast loop for trailing draws", g_pvm_fast == fast_before + 15);
            CHECK("pv_mesh OP_MULTI_DRAW across sparse hole renders live green and masks past count", px[0] == 0 && px[1] == 255 && px[2] == 0 && px[3] == 255);
            h_nvnMemoryPoolFinalize((NVNmemoryPool *)&hvirt);
            h_nvnMemoryPoolFinalize((NVNmemoryPool *)&hp0);
            h_nvnMemoryPoolFinalize((NVNmemoryPool *)&hp1);
            mtl_drain(); munmap(hm0, HPSZ); munmap(hm1, HPSZ);
        }

        g_pv_hw = save_pv_hw;
        memset(&R, 0, sizeof R); state_reset();
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&bigPool);
        h_nvnBufferFinalize(&ibBuf);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p0);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p1);
        mtl_drain(); munmap(bigMem, BIG_MIN); munmap(pm0, SEG); munmap(pm1, SEG);
    }

    // 7. Issue #4800 fixes:
    //    (a) partial-vtex sub-range carving (inward host-page shrink for non-page-aligned boundaries + tail-only wiring +
    //        no-churn redundant vtex_del + direct-lookup / up_big_src interaction),
    //    (b) exact-range g_vtouch on REACH_SPAN (no downstream texture segment poisoning), and
    //    (c) REACH_SPAN retirement view-drop (big_retire_chunks_note) + drain-before-replace on tail unmap.
    {
        const size_t PSZ = SEG;
        uint8_t *pm[5];
        pool_t ph[5], virt;
        for (int i = 0; i < 5; i++) {
            pm[i] = mmap(NULL, PSZ, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
            CHECK("alloc phys pool for #4800 tests", pm[i] != MAP_FAILED);
            memset(pm[i], 0x20 + i, PSZ);
            pool_init_sz(&ph[i], pm[i], PSZ, NVN_MEMORY_POOL_FLAGS_PHYSICAL | NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS);
        }
        pool_init_sz(&virt, NULL, 6 * SEG, NVN_MEMORY_POOL_FLAGS_VIRTUAL);
        h_nvnMemoryPoolGetBufferAddress((NVNmemoryPool *)&virt);
        uint64_t va = (uint64_t)(uintptr_t)virt.mem;
        mtl_sub_begin();

        // 7a. Non-64KB-aligned texture in a 1.5 MiB mapped run + non-page-aligned boundary safety (PRAGMATA #4035)
        const size_t RUN15 = 1536 * 1024;   // 1.5 MiB (24 x 64 KiB pages)
        CHECK("map 1.5 MiB run in seg0 for tail-carve test", map_req1(&virt, &ph[0], 0, 0, RUN15));
        // 512x512 RGBA8 = 1 MiB at +4 KiB (shares the first 16 KiB host page [0, 16 KiB) and trailing page [1 MiB, 1 MiB + 16 KiB)!)
        NVNtexture t_unaligned;
        NVNtextureBuilder tb_u;
        h_nvnTextureBuilderSetDefaults(&tb_u);
        h_nvnTextureBuilderSetTarget(&tb_u, NVN_TEXTURE_TARGET_2D);
        h_nvnTextureBuilderSetWidth(&tb_u, 512); h_nvnTextureBuilderSetHeight(&tb_u, 512);
        h_nvnTextureBuilderSetFormat(&tb_u, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetStorage(&tb_u, (NVNmemoryPool *)&virt, 4096);
        CHECK("init 1 MiB texture at +4 KiB inside 1.5 MiB run", h_nvnTextureInitialize(&t_unaligned, &tb_u));
        // Shared leading page [0, 16 KiB) and trailing [1 MiB, 1.5 MiB) stay mapped; interior [16 KiB, 1 MiB) is carved out!
        CHECK("shared boundary page [0, 16 KiB) and uncovered tail stay mapped while interior [16 KiB, 1 MiB) is carved",
              in_table(va + 0) && in_table(va + 8192) && !in_table(va + 32768) && !in_table(va + 512 * 1024) &&
              in_table(va + MB + 4096) && in_table(va + RUN15 - 4096));
        os_unfair_lock_lock(&g_mu);
        int i_u = pool_peek(va);
        uint64_t wired_u = i_u >= 0 ? pool_gsubs_bytes_locked(&g_pools[i_u]) : 0;
        CHECK("inward page-aligned carving keeps 2 sub-buffers totaling <= 544 KiB (saved ~1 MiB)",
              i_u >= 0 && !g_pools[i_u].res && g_pools[i_u].ngsubs == 2 && wired_u <= 544 * 1024);
        CHECK("pool_gmem_whole_locked returns 0 for carved partial-vtex pool (up_big_src uses temp src)",
              i_u >= 0 && !pool_gmem_whole_locked(&g_pools[i_u]));
        os_unfair_lock_unlock(&g_mu);

        // Redundant smaller texture inside already-wired tail does NOT bump g_pool_gen when finalized
        NVNtexture t_tail_small;
        h_nvnTextureBuilderSetWidth(&tb_u, 64); h_nvnTextureBuilderSetHeight(&tb_u, 64);   // 16 KiB (< 128 KiB min hole)
        h_nvnTextureBuilderSetStorage(&tb_u, (NVNmemoryPool *)&virt, MB + 64 * 1024);
        CHECK("init small 16 KiB texture in wired tail", h_nvnTextureInitialize(&t_tail_small, &tb_u));
        uint64_t pgen_before_del = atomic_load(&g_pool_gen);
        h_nvnTextureFinalize(&t_tail_small);
        CHECK("finalizing texture inside already-wired sub-buffer leaves g_pool_gen unchanged",
              atomic_load(&g_pool_gen) == pgen_before_del);

        // Direct lookup on carved pool cleanly drops gsubs, bumps g_pool_gen, and promotes to whole pool buffer
        uint64_t pgen_before_promote = atomic_load(&g_pool_gen);
        void *db = NULL; uint64_t doff = 0;
        CHECK("direct lookup on carved partial-vtex pool succeeds", mtl_addr(va + 0x1000, 0x1000, &db, &doff) && db);
        uint64_t whole_gpu = ((__bridge id<MTLBuffer>)db).gpuAddress;
        CHECK("promoting carved partial-vtex pool in pool_res bumps g_pool_gen so gmem_map drops retired sub-buffers",
              atomic_load(&g_pool_gen) > pgen_before_promote);
        os_unfair_lock_lock(&g_mu);
        i_u = pool_peek(va);
        CHECK("direct lookup drops gsubs and wires whole pool once",
              i_u >= 0 && g_pools[i_u].res && g_pools[i_u].ngsubs == 0 && g_pools[i_u].gsubs == NULL);
        os_unfair_lock_unlock(&g_mu);
        // Drain the submission so the retired sub-buffers are deallocated and un-residented; gmem_map must point to db!
        mtl_sub_commit(); mtl_drain(); defer_drain(); mtl_sub_begin();
        CHECK("gmem_map after carved-pool promotion resolves whole pool to live buffer (not freed sub-buffer)",
              table_gpu(va + 0x1000) == whole_gpu + 0x1000 && table_gpu(va + 512 * 1024) == whole_gpu + 512 * 1024);
        h_nvnTextureFinalize(&t_unaligned);
        CHECK("unmap seg0 after 7a", map_req1(&virt, NULL, 0, 0, RUN15));
        mtl_sub_commit(); mtl_drain(); defer_drain(); mtl_sub_begin();

        // 7b. Exact-range g_vtouch on REACH_SPAN: downstream pure-texture segments are NOT poisoned
        for (int i = 0; i < 5; i++) CHECK("map seg for 7b/7c", map_req1(&virt, &ph[i], (uint64_t)i * SEG, 0, SEG));
        NVNtexture t_s1, t_s2;
        NVNtextureBuilder tb_full;
        h_nvnTextureBuilderSetDefaults(&tb_full);
        h_nvnTextureBuilderSetTarget(&tb_full, NVN_TEXTURE_TARGET_2D);
        h_nvnTextureBuilderSetWidth(&tb_full, 1024); h_nvnTextureBuilderSetHeight(&tb_full, 1024);
        h_nvnTextureBuilderSetFormat(&tb_full, NVN_FORMAT_RGBA8);   // 4 MiB = full SEG
        h_nvnTextureBuilderSetStorage(&tb_full, (NVNmemoryPool *)&virt, SEG);
        CHECK("init full texture in seg1", h_nvnTextureInitialize(&t_s1, &tb_full));
        h_nvnTextureBuilderSetStorage(&tb_full, (NVNmemoryPool *)&virt, 2 * SEG);
        CHECK("init full texture in seg2", h_nvnTextureInitialize(&t_s2, &tb_full));

        // Unbuffered MTL_LEN_UNKNOWN lookup at seg0 creates a 20 MiB REACH_SPAN across seg0..seg4
        void *sp1 = NULL; uint64_t so1 = 0, sg1 = 0, sl1 = 0;
        CHECK("unbuffered MTL_LEN_UNKNOWN at seg0 creates 20 MiB REACH_SPAN",
              mtl_gpu_addr_len_why(va + 0x1000, MTL_LEN_UNKNOWN, &sp1, &so1, &sg1, &sl1, "test-7b") &&
              sp1 && sl1 >= 20 * MB - 0x1000);
        os_unfair_lock_lock(&g_mu);
        CHECK("REACH_SPAN marks seg0 in g_vtouch without poisoning downstream seg1/seg2",
              vtouch_overlaps(va, va + SEG) && !vtouch_overlaps(va + SEG, va + 2 * SEG) && !vtouch_overlaps(va + 2 * SEG, va + 3 * SEG));
        os_unfair_lock_unlock(&g_mu);

        // 7c. Create a registered TARGET_BUFFER texture viewing the 20 MiB REACH_SPAN, then unmap 64 KiB at tail of seg4.
        //     Verify:
        //       (1) mtl_gpu_addr_len_why mid-submission does NOT call gpu_read_wait / swap g_cb out from under callers,
        //       (2) big_prepare_addr at a safe pre-pass boundary drains the retired 20 MiB span, drops the view, and
        //           advances frozen g_sub_reg_gen so bindless pool tables do not retain the unresident gpuResourceID.
        NVNtexture t_buf;
        NVNtextureBuilder tb_buf;
        h_nvnTextureBuilderSetDefaults(&tb_buf);
        h_nvnTextureBuilderSetTarget(&tb_buf, NVN_TEXTURE_TARGET_BUFFER);
        h_nvnTextureBuilderSetWidth(&tb_buf, 1024);
        h_nvnTextureBuilderSetFormat(&tb_buf, NVN_FORMAT_R32F);
        h_nvnTextureBuilderSetStorage(&tb_buf, (NVNmemoryPool *)&virt, 0x2000);
        CHECK("init TARGET_BUFFER texture over 20 MiB REACH_SPAN", h_nvnTextureInitialize(&t_buf, &tb_buf));
        const int tbuf_tid = 17;
        mtl_reg_tex(tbuf_tid, (const tex_t *)&t_buf, NULL);
        @autoreleasepool {
            os_unfair_lock_lock(&g_rmu);
            id<MTLTexture> mt_tbuf = tex_by_id(tbuf_tid);
            CHECK("registered TARGET_BUFFER texture views the 20 MiB REACH_SPAN buffer",
                  mt_tbuf != nil && (__bridge void *)mt_tbuf.buffer == sp1);
            os_unfair_lock_unlock(&g_rmu);
        }
        __weak id<MTLBuffer> old_span_weak = (__bridge id<MTLBuffer>)sp1;
        mtl_sub_commit(); mtl_drain(); mtl_sub_begin();

        // Tail unmap of 64 KiB at end of seg4 (exact 0x7bcb970000+0x15e80000 -> +0x15e20000 pattern from #4800)
        CHECK("tail-unmap 64 KiB of seg4 invalidates 20 MiB REACH_SPAN",
              map_req1(&virt, NULL, 5 * SEG - 65536, 0, 65536));
        CHECK("dead span counter is non-zero after REACH_SPAN retirement",
              atomic_load(&g_dead_span_n) > 0);

        // Verify pure-texture seg1/seg2 stay skipped in gmem_map after REACH_SPAN removal (not poisoned by vtouch!)
        CHECK("pure-texture seg1 and seg2 stay out of gmem_map after REACH_SPAN removal",
              !in_table(va + SEG + 4096) && !in_table(va + 2 * SEG + 4096));

        // Freeze g_sub_reg_gen as nq_worker does, then run big_prepare_addr (pre-pass/pre-dispatch boundary):
        // big_drop_chunk_textures must advance g_sub_reg_gen and drain old 20 MiB span BEFORE replacement!
        uint64_t frozen_rg = mtl_reg_gen_now();
        mtl_sub_set_reg_gen(frozen_rg);
        big_prepare_addr(va + 0x1000, "test-7c");
        CHECK("big_drop_chunk_textures advances frozen g_sub_reg_gen when dropping retired-span views",
              g_sub_reg_gen > frozen_rg);
        mtl_sub_set_reg_gen(0);
        id<MTLBuffer> old_span_strong = old_span_weak;
        os_unfair_lock_lock(&g_res_mu);
        int old_still_res = old_span_strong ? res_has_locked(old_span_strong) : 0;
        os_unfair_lock_unlock(&g_res_mu);
        int dead_ov = 0;
        os_unfair_lock_lock(&g_mu);
        vspan_dead_query_locked(va, va + 5 * SEG, &dead_ov, NULL, NULL);
        os_unfair_lock_unlock(&g_mu);
        CHECK("retired 20 MiB REACH_SPAN deallocated and left residency set before replacement (no 2x overlap)",
              !old_span_strong && !old_still_res && !dead_ov);
        old_span_strong = nil;

        void *sp2 = NULL; uint64_t so2 = 0, sg2 = 0, sl2 = 0;
        CHECK("replacement MTL_LEN_UNKNOWN creates shrunk REACH_SPAN after draining predecessor",
              mtl_gpu_addr_len_why(va + 0x1000, MTL_LEN_UNKNOWN, &sp2, &so2, &sg2, &sl2, "test-7c") &&
              sp2 && sl2 < sl1);

        // Verify direct mtl_gpu_addr_len_why mid-submission does NOT call gpu_read_wait / swap g_cb!
        CHECK("tail-unmap another 64 KiB of seg4 invalidates shrunk REACH_SPAN",
              map_req1(&virt, NULL, 5 * SEG - 131072, 0, 65536));
        id cb_before = g_cb;
        void *sp3 = NULL; uint64_t so3 = 0, sg3 = 0, sl3 = 0;
        CHECK("mid-submission mtl_gpu_addr_len_why succeeds without swapping g_cb",
              mtl_gpu_addr_len_why(va + 0x1000, MTL_LEN_UNKNOWN, &sp3, &so3, &sg3, &sl3, "test-7c-noswap") &&
              sp3 && g_cb == cb_before);

        mtl_reg_tex(tbuf_tid, NULL, NULL);
        h_nvnTextureFinalize(&t_buf);
        h_nvnTextureFinalize(&t_s1);
        h_nvnTextureFinalize(&t_s2);
        CHECK("unmap seg0..4 after 7c", map_req1(&virt, NULL, 0, 0, 5 * SEG));
        mtl_sub_commit(); mtl_drain(); defer_drain(); mtl_sub_begin();

        // 7d. Virtual unmap drops stale non-sparse g_vtex so remapped buffer storage is not carved out (#4800)
        CHECK("map seg0 for 7d", map_req1(&virt, &ph[0], 0, 0, SEG));
        NVNtexture t_unmap;
        NVNtextureBuilder tb_u2;
        h_nvnTextureBuilderSetDefaults(&tb_u2);
        h_nvnTextureBuilderSetTarget(&tb_u2, NVN_TEXTURE_TARGET_2D);
        h_nvnTextureBuilderSetWidth(&tb_u2, 512); h_nvnTextureBuilderSetHeight(&tb_u2, 512);
        h_nvnTextureBuilderSetFormat(&tb_u2, NVN_FORMAT_RGBA8);   // 1 MiB non-sparse block-linear
        h_nvnTextureBuilderSetStorage(&tb_u2, (NVNmemoryPool *)&virt, 0);
        CHECK("init non-sparse 1 MiB texture at seg0+0 (intentionally left unfinalized across unmap)",
              h_nvnTextureInitialize(&t_unmap, &tb_u2));
        CHECK("initial non-sparse texture carves [0, 1 MiB) from gmem_map",
              !in_table(va + 512 * 1024) && in_table(va + 2 * MB));
        CHECK("unmap seg0 without finalizing texture", map_req1(&virt, NULL, 0, 0, SEG));
        CHECK("remap seg0 for raw buffer reuse", map_req1(&virt, &ph[0], 0, 0, SEG));
        CHECK("virtual unmap dropped stale non-sparse g_vtex so remapped seg0 is fully mapped in gmem_map",
              in_table(va + 512 * 1024) && in_table(va + 2 * MB));
        h_nvnTextureFinalize(&t_unmap);
        CHECK("unmap seg0 after 7d", map_req1(&virt, NULL, 0, 0, SEG));
        mtl_sub_commit(); mtl_drain(); defer_drain(); mtl_sub_begin();

        // 7e. Async game-thread vtex_add for Frame N+1 must NOT carve memory out of Frame N's gmem_map (#4800)
        CHECK("map seg0 for 7e", map_req1(&virt, &ph[0], 0, 0, SEG));
        CHECK("empty seg0 wired whole in gmem_map for Frame N", in_table(va + 512 * 1024));
        uint64_t seq_n = mtl_vtex_publish_seq();
        mtl_sub_set_vtex_seq(seq_n);
        // Game thread runs ahead into Frame N+1 and initializes a 1 MiB texture at seg0+0
        NVNtexture t_future;
        CHECK("Frame N+1 game-thread TextureInitialize at seg0+0", h_nvnTextureInitialize(&t_future, &tb_u2));
        CHECK("Frame N replay still sees seg0+0..1 MiB mapped in gmem_map (not carved by Frame N+1 texture)",
              in_table(va + 512 * 1024) && in_table(va + 2 * MB));
        // Now Frame N+1 begins replay: deferred reclaim carves [0, 1 MiB)
        uint64_t seq_n1 = mtl_vtex_publish_seq();
        mtl_sub_set_vtex_seq(seq_n1);
        CHECK("Frame N+1 replay carves [0, 1 MiB) while keeping [1 MiB, 4 MiB) mapped",
              !in_table(va + 512 * 1024) && in_table(va + 2 * MB));
        // Out-of-order earlier queue replay (seq_n) restores full mapping, and advancing back to seq_n1 re-carves
        mtl_sub_set_vtex_seq(seq_n);
        CHECK("out-of-order earlier queue seq restores seg0+0..1 MiB in gmem_map",
              in_table(va + 512 * 1024));
        mtl_sub_set_vtex_seq(seq_n1);
        CHECK("advancing back to seq_n1 re-carves [0, 1 MiB)",
              !in_table(va + 512 * 1024) && in_table(va + 2 * MB));
        h_nvnTextureFinalize(&t_future);
        mtl_sub_set_vtex_seq(UINT64_MAX);
        CHECK("unmap seg0 after 7e", map_req1(&virt, NULL, 0, 0, SEG));
        mtl_sub_commit(); mtl_drain(); defer_drain(); mtl_sub_begin();

        // 7f & 7g. Giant (> 16 MiB) virtual-pool NVNbuffer must NOT blow up small known-length cross-segment
        //          lookups or MTL_LEN_UNKNOWN tail lookups into full [clo, chi) REACH_SPANs (#4800 follow-up).
        {
            enum { NSEG6 = 6 };   // 24 MiB > VSPAN_COALESCE_MAX (16 MiB)
            uint8_t *pm6[NSEG6];
            pool_t ph6[NSEG6], v6;
            for (int i = 0; i < NSEG6; i++) {
                pm6[i] = mmap(NULL, SEG, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
                CHECK("alloc phys pool for 7f/7g", pm6[i] != MAP_FAILED);
                memset(pm6[i], 0x40 + i, SEG);
                pool_init_sz(&ph6[i], pm6[i], SEG, NVN_MEMORY_POOL_FLAGS_PHYSICAL | NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS);
            }
            pool_init_sz(&v6, NULL, (size_t)NSEG6 * SEG, NVN_MEMORY_POOL_FLAGS_VIRTUAL);
            h_nvnMemoryPoolGetBufferAddress((NVNmemoryPool *)&v6);
            uint64_t va6 = (uint64_t)(uintptr_t)v6.mem;
            for (int i = 0; i < NSEG6; i++) CHECK("map seg for 7f/7g", map_req1(&v6, &ph6[i], (uint64_t)i * SEG, 0, SEG));
            NVNbuffer mega_buf;
            buf_builder_t bb_mega = {.pool = &v6, .off = 0, .size = (size_t)NSEG6 * SEG};
            CHECK("init 24 MiB mega NVNbuffer over 6 segments", h_nvnBufferInitialize(&mega_buf, (const NVNbufferBuilder *)&bb_mega));

            // 7f: Known-length 128 KiB lookup straddling seg0/seg1 creates a ~128 KiB span (NOT 24 MiB!)
            void *xb = NULL; uint64_t xo = 0, xg = 0, xlen = 0;
            CHECK("known-length 128 KiB cross-segment lookup inside 24 MiB NVNbuffer stays compact",
                  mtl_gpu_addr_len_why(va6 + SEG - 65536, 131072, &xb, &xo, &xg, &xlen, "test-7f") &&
                  xb && xlen <= 262144 && count_span_entries() == 1);
            char note7f[160] = "";
            CHECK("pool_res_note tags compact explicit span with reason",
                  pool_res_note((__bridge id<MTLBuffer>)xb, note7f, sizeof note7f) && strstr(note7f, ", span(test-7f)") != NULL);
            os_unfair_lock_lock(&g_mu);
            int i_s3 = pool_peek(va6 + 3 * SEG);
            CHECK("unrelated downstream seg3 stays unmaterialized after compact cross-segment lookup",
                  i_s3 >= 0 && !g_pools[i_s3].buf && !g_pools[i_s3].res);
            os_unfair_lock_unlock(&g_mu);

            // 7g: MTL_LEN_UNKNOWN in last segment (seg5) stays in 4 MiB base segment (no 24 MiB span);
            //     MTL_LEN_UNKNOWN in seg4 creates an ~8 MiB span [seg4+0x1000, seg6), NOT 24 MiB!
            void *tb5 = NULL; uint64_t to5 = 0, tg5 = 0, tlen5 = 0;
            CHECK("MTL_LEN_UNKNOWN in tail seg5 of 24 MiB NVNbuffer stays in 4 MiB seg5 (no new span)",
                  mtl_gpu_addr_len_why(va6 + 5 * SEG + 4096, MTL_LEN_UNKNOWN, &tb5, &to5, &tg5, &tlen5, "SBUFQ") &&
                  tb5 && tlen5 == SEG && count_span_entries() == 1);
            void *tb4 = NULL; uint64_t to4 = 0, tg4 = 0, tlen4 = 0;
            CHECK("MTL_LEN_UNKNOWN in seg4 of 24 MiB NVNbuffer creates ~8 MiB span (not 24 MiB)",
                  mtl_gpu_addr_len_why(va6 + 4 * SEG + 4096, MTL_LEN_UNKNOWN, &tb4, &to4, &tg4, &tlen4, "SBUFQ") &&
                  tb4 && tlen4 <= 2 * SEG && tlen4 >= 2 * SEG - 65536 && count_span_entries() == 2);
            char note7g[160] = "";
            CHECK("pool_res_note tags SBUFQ vbuf-bounded span",
                  pool_res_note((__bridge id<MTLBuffer>)tb4, note7g, sizeof note7g) && strstr(note7g, ", span(SBUFQ, vbuf)") != NULL);

            h_nvnBufferFinalize(&mega_buf);
            h_nvnMemoryPoolFinalize((NVNmemoryPool *)&v6);
            for (int i = 0; i < NSEG6; i++) {
                h_nvnMemoryPoolFinalize((NVNmemoryPool *)&ph6[i]);
                munmap(pm6[i], SEG);
            }
            mtl_sub_commit(); mtl_drain(); defer_drain(); mtl_sub_begin();
        }

        // 7h. Mixed vbuf / vtouch + disjoint block-linear texture in one 4 MiB segment:
        //     carve out the disjoint texture interior while keeping the buffer/vtouch mapped,
        //     and immediately restore the full segment if a buffer overlaps the texture.
        {
            CHECK("map seg0 for 7h", map_req1(&virt, &ph[0], 0, 0, SEG));
            NVNtexture t_mix;
            NVNtextureBuilder tb_mix;
            h_nvnTextureBuilderSetDefaults(&tb_mix);
            h_nvnTextureBuilderSetTarget(&tb_mix, NVN_TEXTURE_TARGET_2D);
            h_nvnTextureBuilderSetWidth(&tb_mix, 1024); h_nvnTextureBuilderSetHeight(&tb_mix, 512);
            h_nvnTextureBuilderSetFormat(&tb_mix, NVN_FORMAT_RGBA8);   // 2 MiB block-linear at [0, 2 MiB)
            h_nvnTextureBuilderSetStorage(&tb_mix, (NVNmemoryPool *)&virt, 0);
            CHECK("init 2 MiB block-linear tex at seg0+0 for 7h", h_nvnTextureInitialize(&t_mix, &tb_mix));
            NVNbuffer b_disj;
            buf_builder_t bb_disj = {.pool = &virt, .off = 3 * MB, .size = 65536};
            CHECK("init disjoint 64 KiB NVNbuffer at seg0+3 MiB", h_nvnBufferInitialize(&b_disj, (const NVNbufferBuilder *)&bb_disj));
            mtl_vtouch_add((const void *)(va + 3 * MB + 131072), 65536);
            CHECK("mixed vbuf/vtouch segment carves disjoint 2 MiB texture while keeping 3 MiB buffer/vtouch mapped",
                  !in_table(va + 1 * MB) && in_table(va + 3 * MB + 4096) && in_table(va + 3 * MB + 135168));
            os_unfair_lock_lock(&g_mu);
            int imix = pool_peek(va);
            CHECK("mixed vbuf/vtouch segment wires only 2 MiB sub-buffer (saved 2 MiB)",
                  imix >= 0 && !g_pools[imix].res && g_pools[imix].ngsubs == 1 && pool_gsubs_bytes_locked(&g_pools[imix]) == 2 * MB);
            os_unfair_lock_unlock(&g_mu);

            // Overlapping NVNbuffer over the 2 MiB texture immediately restores the full 4 MiB segment
            NVNbuffer b_ov;
            buf_builder_t bb_ov = {.pool = &virt, .off = 1 * MB, .size = 65536};
            CHECK("init overlapping 64 KiB NVNbuffer inside 2 MiB texture", h_nvnBufferInitialize(&b_ov, (const NVNbufferBuilder *)&bb_ov));
            CHECK("overlapping NVNbuffer restores entire 4 MiB segment in gmem_map",
                  in_table(va + 4096) && in_table(va + 1 * MB + 4096) && in_table(va + 3 * MB + 4096));

            h_nvnBufferFinalize(&b_ov);
            h_nvnBufferFinalize(&b_disj);
            h_nvnTextureFinalize(&t_mix);
            CHECK("unmap seg0 after 7h", map_req1(&virt, NULL, 0, 0, SEG));
            mtl_sub_commit(); mtl_drain(); defer_drain(); mtl_sub_begin();
        }

        // 7i. Proactive submission-boundary drain in mtl_sub_begin() reclaims large (>= 64 MiB) retired REACH_SPANs
        //     (and drops their buffer-backed views) even without an explicit big_prepare_addr call.
        {
            const int NSEG16 = 16;   // 64 MiB == VSPAN_SUB_DRAIN_MIN (reuses ph[0] 16 times, only 4 MiB physical RAM)
            pool_t v16;
            pool_init_sz(&v16, NULL, (size_t)NSEG16 * SEG, NVN_MEMORY_POOL_FLAGS_VIRTUAL);
            h_nvnMemoryPoolGetBufferAddress((NVNmemoryPool *)&v16);
            uint64_t va16 = (uint64_t)(uintptr_t)v16.mem;
            for (int i = 0; i < NSEG16; i++) CHECK("map seg for 7i", map_req1(&v16, &ph[0], (uint64_t)i * SEG, 0, SEG));
            void *sp7i = NULL; uint64_t so7i = 0, sg7i = 0, sl7i = 0;
            CHECK("create 64 MiB REACH_SPAN for 7i",
                  mtl_gpu_addr_len_why(va16, MTL_LEN_UNKNOWN, &sp7i, &so7i, &sg7i, &sl7i, "SBUFQ") &&
                  sp7i && sl7i == (uint64_t)NSEG16 * SEG);
            NVNtexture t7i;
            NVNtextureBuilder tb7i;
            h_nvnTextureBuilderSetDefaults(&tb7i);
            h_nvnTextureBuilderSetTarget(&tb7i, NVN_TEXTURE_TARGET_BUFFER);
            h_nvnTextureBuilderSetWidth(&tb7i, 1024);
            h_nvnTextureBuilderSetFormat(&tb7i, NVN_FORMAT_R32F);
            h_nvnTextureBuilderSetStorage(&tb7i, (NVNmemoryPool *)&v16, 8192);
            CHECK("init TARGET_BUFFER view over 64 MiB span for 7i", h_nvnTextureInitialize(&t7i, &tb7i));
            mtl_reg_tex(18, (const tex_t *)&t7i, NULL);
            @autoreleasepool {
                os_unfair_lock_lock(&g_rmu);
                id<MTLTexture> mt7i = tex_by_id(18);
                CHECK("7i TARGET_BUFFER views the 64 MiB span", mt7i != nil && (__bridge void *)mt7i.buffer == sp7i);
                os_unfair_lock_unlock(&g_rmu);
            }
            __weak id<MTLBuffer> weak7i = (__bridge id<MTLBuffer>)sp7i;
            mtl_sub_commit();
            CHECK("tail-unmap retires 64 MiB span for 7i", map_req1(&v16, NULL, (uint64_t)NSEG16 * SEG - 65536, 0, 65536));
            CHECK("dead span queued before mtl_sub_begin", atomic_load(&g_dead_span_n) > 0);
            mtl_sub_begin();
            id<MTLBuffer> strong7i = weak7i;
            int ov7i = 0, und7i = 0;
            os_unfair_lock_lock(&g_mu);
            vspan_dead_query_locked(va16, va16 + (uintptr_t)NSEG16 * SEG, &ov7i, NULL, &und7i);
            os_unfair_lock_unlock(&g_mu);
            CHECK("mtl_sub_begin proactively drained and freed 64 MiB retired span + view",
                  !strong7i && !ov7i && !und7i);
            strong7i = nil;
            mtl_reg_tex(18, NULL, NULL);
            h_nvnTextureFinalize(&t7i);
            h_nvnMemoryPoolFinalize((NVNmemoryPool *)&v16);
        }

        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt);
        for (int i = 0; i < 5; i++) {
            h_nvnMemoryPoolFinalize((NVNmemoryPool *)&ph[i]);
            munmap(pm[i], PSZ);
        }
        mtl_sub_commit(); mtl_drain(); defer_drain();
    }

    printf("t_sparse_seg: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
