// Concurrency and cache-invalidation tests for the g_mu decoupling fixes:
//   1. O(1) vrange_index_del with 4,000 single-cell + multi-cell + large ranges and cell_pos invariant audit.
//   2. big_pool untracked NVNbuffer fast path + re-init without Finalize cleanup.
//   3. Ordinary-pool NVNbuffers do not bump g_vbuf_gen; virtual-pool buffers do.
//   4. 6-thread concurrent hammer (nvnBufferInitialize/Finalize vs mtl_addr_known/mtl_pool_span_flags/gmem_map/vtex_add/del)
//      proving zero deadlocks and Dekker gmem_skip correctness.
//   5. Replay-thread g_pc_rep_l2 (1,500 pools > 1,024 L1 slots) and g_sp_rep invalidation on pool delete.
//   6. big_prepare_gmem clean-generation cache hit and subsequent promotion after mtl_pool_addressed.
//   7. vtouch_drop_range_locked bumps g_vtouch_drop_gen for gmem_discover invalidation.
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#define g_ft g_ft_hle
#include "../nvn/hle_nvn.c"
#undef g_ft
#include <pthread.h>

uint64_t g_t0_ns;
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(label, c) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)

static void *pages(size_t n) {
    void *p = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (p == MAP_FAILED) abort();
    return p;
}

static void pool_init_sz(pool_t *p, void *mem, uint64_t sz, uint32_t flags) {
    NVNmemoryPoolBuilder pb;
    h_nvnMemoryPoolBuilderSetDefaults(&pb);
    h_nvnMemoryPoolBuilderSetStorage(&pb, mem, sz);
    h_nvnMemoryPoolBuilderSetFlags(&pb, flags);
    CHECK("pool init", h_nvnMemoryPoolInitialize((NVNmemoryPool *)p, &pb));
}

static int map_req1(pool_t *virt, pool_t *phys, int64_t vo, int64_t po, uint64_t sz) {
    map_req r = { .phys = (NVNmemoryPool *)phys, .poff = po, .voff = vo, .size = sz };
    return h_nvnMemoryPoolMapVirtual((NVNmemoryPool *)virt, 1, (const NVNmappingRequest *)&r);
}

static int audit_vrange_cell_pos(vrange_tab *t) {
    for (size_t i = 0; i < t->n; i++) {
        uintptr_t lo = t->ent[i].lo, hi = t->ent[i].hi;
        uint64_t c0 = (uint64_t)lo >> VRANGE_SHIFT, c1 = (uint64_t)(hi - 1) >> VRANGE_SHIFT;
        if (c0 == c1) {
            vrange_cell *cell = nvn_hm_get(&t->cells, &c0);
            if (!cell) return 0;
            uint32_t pos = t->ent[i].cell_pos;
            if (pos >= cell->n || cell->e[pos].key != t->ent[i].key) return 0;
        } else {
            if (t->ent[i].cell_pos != UINT32_MAX) return 0;
        }
    }
    return 1;
}

typedef struct {
    int tid;
    pool_t *virt, *ord, *big;
    uint64_t ops;
} worker_arg;

static void *vbuf_worker(void *arg) {
    worker_arg *w = (worker_arg *)arg;
    enum { NBUF = 64 };
    NVNbuffer bufs[NBUF];
    memset(bufs, 0, sizeof bufs);
    uint64_t rng = 0x123456789abcdef0ull ^ ((uint64_t)(w->tid + 1) * 0x9e3779b97f4a7c15ull);
    for (int iter = 0; iter < 6000; iter++) {
        rng = rng * 6364136223846793005ull + 1442695040888963407ull;
        int idx = (int)((rng >> 16) & (NBUF - 1));
        int which = (int)((rng >> 24) % 3);
        if (((buf_t *)&bufs[idx])->magic) h_nvnBufferFinalize(&bufs[idx]);
        buf_builder_t bb = {0};
        if (which == 0) {
            bb.pool = w->virt;
            bb.off = (int64_t)(((rng >> 32) & 0xff) * 4096ull);
            bb.size = 4096;
        } else if (which == 1) {
            bb.pool = w->ord;
            bb.off = (int64_t)(((rng >> 32) & 0xff) * 4096ull);
            bb.size = 4096;
        } else {
            bb.pool = w->big;
            bb.off = (int64_t)(((rng >> 32) & 0xfff) * 4096ull);
            bb.size = 4096;
        }
        h_nvnBufferInitialize(&bufs[idx], (const NVNbufferBuilder *)&bb);
        w->ops++;
    }
    for (int i = 0; i < NBUF; i++) {
        if (((buf_t *)&bufs[i])->magic) h_nvnBufferFinalize(&bufs[i]);
    }
    return NULL;
}

int main(void) { @autoreleasepool {
    mtl_init();
    mtl_pc_claim();
    const uint64_t MB = 1ull << 20;
    const uint64_t SEG = 4 * MB;
    const uint32_t ORD_FLAGS = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED;
    const uint32_t PHYS_FLAGS = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED | NVN_MEMORY_POOL_FLAGS_PHYSICAL;
    const uint32_t VIRT_FLAGS = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED | NVN_MEMORY_POOL_FLAGS_VIRTUAL;

    // 1. O(1) vrange_index_del correctness & scaling (4,000 single-cell + 10 multi-cell + 4 large)
    {
        vrange_tab vt = {.map = {.klen = 8}, .cells = {.klen = 8}};
        const void *pa = (const void *)0x2001;
        uintptr_t base = 0x400000000ull;
        uint64_t t0 = now_ns();
        for (uint64_t i = 0; i < 4000; i++)
            vrange_put(&vt, 1 + i, pa, base + i * 256, base + i * 256 + 256);
        for (uint64_t i = 0; i < 10; i++)
            vrange_put(&vt, 5000 + i, pa, base + 0x1000, base + 6 * MB + i * 4096);
        for (uint64_t i = 0; i < 4; i++)
            vrange_put(&vt, 6000 + i, pa, base + 16 * MB + i * MB, base + 300 * MB + i * MB);
        CHECK("cell_pos invariant holds after 4,014 inserts", audit_vrange_cell_pos(&vt));
        // Delete half in strided pseudo-random order
        for (uint64_t k = 0; k < 2000; k++) {
            uint64_t key = 1 + ((k * 7919) % 4000);
            vrange_del(&vt, key, NULL, NULL);
        }
        // Delete half of multi-cell entries (mixes swap-del across multi-cell and single-cell)
        for (uint64_t i = 0; i < 5; i++) vrange_del(&vt, 5000 + i * 2, NULL, NULL);
        CHECK("cell_pos invariant holds after mixed single/multi-cell deletes", audit_vrange_cell_pos(&vt));
        // Update 100 entries in place
        for (uint64_t i = 1; i <= 100; i++)
            vrange_put(&vt, i, pa, base + i * 512, base + i * 512 + 512);
        CHECK("cell_pos invariant holds after in-place updates", audit_vrange_cell_pos(&vt));
        // Delete everything
        vrange_drop_pool(&vt, pa);
        uint64_t dt_ms = (now_ns() - t0) / 1000000ull;
        CHECK("vrange_drop_pool empties all 4,014 entries cleanly", vt.n == 0 && vt.cells.n == 0 && vt.large_n == 0);
        CHECK("4,000-entry single-cell O(1) churn completes well under 2,000 ms", dt_ms < 2000);
        free(vt.ent); free(vt.large); nvn_hm_clear(&vt.map, NULL); nvn_hm_clear(&vt.cells, NULL);
    }

    // 2. big_pool untracked skip + re-init without Finalize + g_vbuf_gen isolation
    {
        const size_t nb = (size_t)BIG_MIN + (32u << 20);
        uint8_t *big_m = pages(nb), *ord_m = pages(SEG), *p0_m = pages(SEG);
        pool_t big_p, ord_p, p0_p, virt_p;
        pool_init_sz(&big_p, big_m, nb, ORD_FLAGS);
        pool_init_sz(&ord_p, ord_m, SEG, ORD_FLAGS);
        pool_init_sz(&p0_p, p0_m, SEG, PHYS_FLAGS);
        pool_init_sz(&virt_p, NULL, 64 * MB, VIRT_FLAGS);
        CHECK("map virt seg0", map_req1(&virt_p, &p0_p, 0, 0, SEG));

        size_t vn0 = atomic_load(&g_vbuf_n);
        uint64_t vg0 = atomic_load(&g_vbuf_gen);
        NVNbuffer b; memset(&b, 0, sizeof b);
        buf_builder_t bb = {.pool = &big_p, .off = 0x10000, .size = 4096};
        CHECK("init buffer on big_pool succeeds", h_nvnBufferInitialize(&b, (const NVNbufferBuilder *)&bb));
        CHECK("big_pool buffer is untracked (magic BUF0, g_vbuf_n and g_vbuf_gen unchanged)",
              ((buf_t *)&b)->magic == MAGIC('B', 'U', 'F', 0) && atomic_load(&g_vbuf_n) == vn0 && atomic_load(&g_vbuf_gen) == vg0);

        // Init same NVNbuffer on small ordinary pool: tracked in g_vbuf_s, does NOT bump g_vbuf_gen
        bb = (buf_builder_t){.pool = &ord_p, .off = 0x2000, .size = 4096};
        CHECK("init buffer on small ordinary pool succeeds", h_nvnBufferInitialize(&b, (const NVNbufferBuilder *)&bb));
        CHECK("small ordinary buffer is tracked (BUF1) without bumping g_vbuf_gen",
              ((buf_t *)&b)->magic == MAGIC('B', 'U', 'F', 1) && atomic_load(&g_vbuf_n) == vn0 + 1 && atomic_load(&g_vbuf_gen) == vg0);
        h_nvnBufferFinalize(&b);
        CHECK("small ordinary finalize clears entry without bumping g_vbuf_gen",
              atomic_load(&g_vbuf_n) == vn0 && atomic_load(&g_vbuf_gen) == vg0);

        // Init on virtual pool -> bumps g_vbuf_gen; then re-init directly on big_pool WITHOUT Finalize -> cleans old entry!
        bb = (buf_builder_t){.pool = &virt_p, .off = 0x1000, .size = 4096};
        CHECK("init buffer on virtual pool succeeds", h_nvnBufferInitialize(&b, (const NVNbufferBuilder *)&bb));
        CHECK("virtual buffer tracked and bumps g_vbuf_gen",
              ((buf_t *)&b)->magic == MAGIC('B', 'U', 'F', 1) && atomic_load(&g_vbuf_n) == vn0 + 1 && atomic_load(&g_vbuf_gen) == vg0 + 1);
        bb = (buf_builder_t){.pool = &big_p, .off = 0x20000, .size = 4096};
        CHECK("re-init same NVNbuffer onto big_pool without Finalize succeeds", h_nvnBufferInitialize(&b, (const NVNbufferBuilder *)&bb));
        CHECK("re-init onto big_pool drops stale virtual entry from g_vbuf_s",
              ((buf_t *)&b)->magic == MAGIC('B', 'U', 'F', 0) && atomic_load(&g_vbuf_n) == vn0 && atomic_load(&g_vbuf_gen) == vg0 + 2);

        // Re-init on virtual pool, then fail init (NULL pool) without Finalize -> drops stale virtual entry
        bb = (buf_builder_t){.pool = &virt_p, .off = 0x1000, .size = 4096};
        CHECK("init virtual again", h_nvnBufferInitialize(&b, (const NVNbufferBuilder *)&bb));
        bb = (buf_builder_t){.pool = NULL, .off = 0, .size = 4096};
        CHECK("failed re-init returns 0 and cleans prior virtual entry", !h_nvnBufferInitialize(&b, (const NVNbufferBuilder *)&bb) && atomic_load(&g_vbuf_n) == vn0);

        // 3. 6-thread concurrent hammer + Dekker gmem_skip stress
        uint64_t va = (uint64_t)h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&virt_p);
        uint64_t oa = (uint64_t)h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&ord_p);
        NVNtextureBuilder tb; NVNtexture vtx;
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D);
        h_nvnTextureBuilderSetWidth(&tb, 512); h_nvnTextureBuilderSetHeight(&tb, 512);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt_p, 0);
        CHECK("init block-linear texture on virt seg0", h_nvnTextureInitialize(&vtx, &tb));
        (void)gmem_map();

        pthread_t th[6];
        worker_arg wa[6];
        for (int t = 0; t < 6; t++) {
            wa[t] = (worker_arg){ .tid = t, .virt = &virt_p, .ord = &ord_p, .big = &big_p, .ops = 0 };
            pthread_create(&th[t], NULL, vbuf_worker, &wa[t]);
        }
        uint64_t plo = 0, phi = 0; uint32_t pfl = 0;
        for (int r = 0; r < 1000; r++) {
            CHECK("concurrent mtl_addr_known(virt)", mtl_addr_known(va + 0x1000, 4096));
            CHECK("concurrent mtl_addr_known(ord)", mtl_addr_known(oa + 0x1000, 4096));
            CHECK("concurrent mtl_pool_span_flags(ord)", mtl_pool_span_flags(oa + 0x2000, &plo, &phi, &pfl) && plo == oa && phi == oa + SEG);
            if ((r & 31) == 0) (void)gmem_map();
            if ((r & 63) == 17) { vtex_del(999100); vtex_add(999100, &virt_p, (uintptr_t)va, (uintptr_t)va + 4096); }
        }
        for (int t = 0; t < 6; t++) pthread_join(th[t], NULL);
        vtex_del(999100);
        CHECK("after 36,000 concurrent buffer ops across 6 threads, g_vbuf_n returns cleanly to 0", atomic_load(&g_vbuf_n) == vn0);

        // Verify Dekker invariant directly: put seg0 into gmem_skip=1, then add a live buffer on seg0 -> gmem_skip MUST clear to 0!
        // Reset n_other via fresh seg1 with texture
        uint8_t *p1_m = pages(SEG); pool_t p1_p;
        pool_init_sz(&p1_p, p1_m, SEG, PHYS_FLAGS);
        CHECK("map virt seg1", map_req1(&virt_p, &p1_p, SEG, 0, SEG));
        NVNtexture vtx1;
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt_p, SEG);
        CHECK("init block-linear texture on virt seg1", h_nvnTextureInitialize(&vtx1, &tb));
        (void)gmem_map();
        pthread_mutex_lock(&g_mu);
        int i1 = pool_peek(va + SEG);
        int was_skip = i1 >= 0 && g_pools[i1].gmem_skip;
        pthread_mutex_unlock(&g_mu);
        CHECK("seg1 starts with gmem_skip == 1 and g_gmem_skip_n > 0", was_skip && atomic_load(&g_gmem_skip_n) > 0);
        NVNbuffer b_wake; memset(&b_wake, 0, sizeof b_wake);
        bb = (buf_builder_t){.pool = &virt_p, .off = SEG + 0x1000, .size = 4096};
        CHECK("init buffer on skipped seg1 wakes gmem_skip via bloom", h_nvnBufferInitialize(&b_wake, (const NVNbufferBuilder *)&bb));
        pthread_mutex_lock(&g_mu);
        i1 = pool_peek(va + SEG);
        int cleared_skip = i1 >= 0 && !g_pools[i1].gmem_skip;
        pthread_mutex_unlock(&g_mu);
        CHECK("Dekker bloom cleared seg1 gmem_skip to 0", cleared_skip);
        h_nvnBufferFinalize(&b_wake);
        h_nvnTextureFinalize(&vtx1);
        h_nvnTextureFinalize(&vtx);

        // 4. big_prepare_gmem clean-generation cache + promotion on mtl_pool_addressed
        uint8_t *big2_m = pages(nb);
        mtl_pool_add(big2_m, nb);
        void *mb = NULL; uint64_t mo = 0;
        CHECK("create one chunk on unaddressed big2", mtl_addr((uint64_t)(uintptr_t)big2_m + (32u << 20), 4096, &mb, &mo));
        big_prepare_gmem();
        CHECK("big_prepare_gmem caches g_big_gmem_clean_gen when unaddressed", atomic_load(&g_big_gmem_clean_gen) == atomic_load(&g_pool_gen));
        mtl_pool_addressed(big2_m, nb);
        CHECK("mtl_pool_addressed bumps g_pool_gen past g_big_gmem_clean_gen", atomic_load(&g_pool_gen) != atomic_load(&g_big_gmem_clean_gen));
        big_prepare_gmem();
        pthread_mutex_lock(&g_mu);
        int b2i = big_by_mem(big2_m);
        int b2_full = b2i >= 0 && g_big[b2i].full != 0;
        pthread_mutex_unlock(&g_mu);
        CHECK("big_prepare_gmem promotes big2 once addressed", b2_full);
        mtl_pool_del(big2_m);
        munmap(big2_m, nb);

        // 5. vtouch_drop_range_locked bumps g_vtouch_drop_gen
        uint64_t tg0 = atomic_load(&g_vtouch_drop_gen);
        mtl_vtouch_add(ord_m, 4096);
        mtl_vbuf_drop_range(ord_m, 4096);
        CHECK("vtouch_drop_range_locked bumps g_vtouch_drop_gen", atomic_load(&g_vtouch_drop_gen) == tg0 + 1);

        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt_p);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p1_p);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p0_p);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&ord_p);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&big_p);
        mtl_drain();
        munmap(p1_m, SEG); munmap(p0_m, SEG); munmap(ord_m, SEG); munmap(big_m, nb);
    }

    // 6. g_pc_rep_l2 (1,500 distinct pools > 1,024 L1 slots) & g_sp_rep non-resident hit + invalidation
    {
        enum { NPOOLS = 1500 };
        const size_t PSZ = 65536;
        uint8_t *arena = pages((size_t)NPOOLS * PSZ);
        for (int i = 0; i < NPOOLS; i++) mtl_pool_add(arena + (size_t)i * PSZ, PSZ);
        int res_before = g_pool_res_n;
        // First pass: mtl_addr_known populates g_sp_rep without making any pool resident
        for (int i = 0; i < NPOOLS; i++)
            CHECK("mtl_addr_known non-resident pool", mtl_addr_known((uint64_t)(uintptr_t)(arena + (size_t)i * PSZ + 0x100), 256));
        CHECK("mtl_addr_known left all 1,500 pools non-resident", g_pool_res_n == res_before);
        // Second pass: sp_get hits g_sp_rep lock-free for all 1,500 pools
        int sp_hits = 0;
        for (int i = 0; i < NPOOLS; i++) {
            const sp_ent *se = sp_get((uint64_t)(uintptr_t)(arena + (size_t)i * PSZ + 0x200));
            if (se && se->lo == (uintptr_t)(arena + (size_t)i * PSZ)) sp_hits++;
        }
        CHECK("g_sp_rep retains >85% of 1,500 pools lock-free", sp_hits > 1275);
        // Now populate g_pc_rep + g_pc_rep_l2 across all 1,500 pools (> 1,024 L1 slots)
        void *mb = NULL; uint64_t mo = 0, gpu = 0;
        for (int i = 0; i < NPOOLS; i++)
            CHECK("mtl_gpu_addr populates L1+L2", mtl_gpu_addr((uint64_t)(uintptr_t)(arena + (size_t)i * PSZ + 0x100), 16, &mb, &mo, &gpu));
        int l2_hits = 0;
        for (int i = 0; i < NPOOLS; i++) {
            if (pc_get((uint64_t)(uintptr_t)(arena + (size_t)i * PSZ + 0x200), 16) != NULL) l2_hits++;
        }
        CHECK("g_pc_rep + g_pc_rep_l2 retain >90% of 1,500 pools lock-free", l2_hits > 1350);
        // Delete pool 0 -> immediately invalidates BOTH g_sp_rep and g_pc_rep_l2!
        mtl_pool_del(arena);
        CHECK("pool_del invalidates g_sp_rep and mtl_addr_known immediately", sp_get((uint64_t)(uintptr_t)(arena + 0x100)) == NULL && !mtl_addr_known((uint64_t)(uintptr_t)(arena + 0x100), 16));
        CHECK("pool_del invalidates g_pc_rep_l2 immediately", pc_get((uint64_t)(uintptr_t)(arena + 0x100), 16) == NULL);
        for (int i = 1; i < NPOOLS; i++) mtl_pool_del(arena + (size_t)i * PSZ);
        mtl_drain();
        munmap(arena, (size_t)NPOOLS * PSZ);
    }

    printf("t_vbuf_concurrent: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
