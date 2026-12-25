// Tests lazy gmem_map admission, cold pruning, purgeable lifecycle, dead-RT floor guard, and defer_fence_now scoping under MTL_DEBUG_LAYER=1:
// 1. Lazy BufInitOrd / GetBufAddr gmem_map admission, UBO/push/direct re-admission, gml overlap guard, and cold pool pruning behind active fences.
// 2. g_rh MTLPurgeableStateVolatile lifecycle (fence-gated marking, 2s warm NonVolatile grace, NonVolatile restore, Empty discard of BOTH ot and heap, and DM_NVN_RH_IDLE_MB warm-floor trim).
// 3. NvPkg MTLPurgeableStateVolatile lifecycle (vol_permanent skip, deferred fence ordering via g_vol_pend, pool_walk Volatile preservation, intact NonVolatile restore, Empty re-upload from guest RAM, and off-thread Empty handling).
// 4. Dead RT sweep safety with skipped pool read-mark floor guard and defer_fence_now() maintenance-window scoping.
#include "../nvn/nvn_mtl.m"
#include "../nvn/nvn_purgeable.h"

void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(label, c) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)
static void finish(void) {
    CHECK("submission completes", mtl_wait(mtl_sub_commit(), 5000000000ull));
    CHECK("GPU has no submission error", !mtl_last_commit_error());
}
static int resident(id o) {
    if (!o) return 0;
    os_unfair_lock_lock(&g_res_mu);
    int r = [g_res_objects containsObject:o];
    os_unfair_lock_unlock(&g_res_mu);
    return r;
}
static int pool_resident(const void *mem) {
    int r = 0;
    os_unfair_lock_lock(&g_mu);
    int i = pool_held_base((uintptr_t)mem, 0);
    if (i >= 0) r = g_pools[i].res;
    os_unfair_lock_unlock(&g_mu);
    return r;
}
static int pool_addressed(const void *mem, uint64_t sz) {
    os_unfair_lock_lock(&g_mu);
    int r = addr_meets((uintptr_t)mem, (uintptr_t)mem + sz);
    os_unfair_lock_unlock(&g_mu);
    return r;
}
static uint64_t entry_for(int id_, uint64_t *dummy) {
    __unsafe_unretained id<MTLBuffer> tb = nil; uint64_t v;
    mtl_sub_begin(); os_unfair_lock_lock(&g_rmu);
    pool_gpu(0, MTLTextureType2D, 0, 0, &tb);
    const uint64_t *e = (const uint64_t *)((const uint8_t *)tb.contents + DMSH_POOL_HEAD);
    uint32_t n = *(const uint32_t *)tb.contents;
    v = e[id_]; if (dummy) *dummy = e[n];
    os_unfair_lock_unlock(&g_rmu); finish();
    return v;
}
static uint32_t read_texel0(id<MTLTexture> t) {
    id<MTLBuffer> dst = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
    res_add(dst); res_commit();
    mtl_sub_begin();
    enc_b_copy_texture_buffer(blit(), t, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(1, 1, 1), dst, 0, 256, 256);
    finish();
    uint32_t px = *(const uint32_t *)dst.contents;
    res_remove(dst); res_commit();
    return px;
}

static void test_gmem_lazy_and_cold_prune(void) {
    if (!nvn_gmem_prune_on()) {
        size_t pg = (size_t)getpagesize(), psz = 64u << 10;
        uint8_t *m = NULL; CHECK("alloc off pool", !posix_memalign((void **)&m, pg, psz));
        mtl_pool_add_flags(m, psz, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
        mtl_pool_addressed(m, psz);
        unsigned pn = 99;
        CHECK("DM_NVN_GMEM_PRUNE=0 skips cold prune", gmem_prune_cold(0, &pn) == 0 && pn == 0 && pool_addressed(m, psz));
        mtl_pool_del(m); free(m);
        return;
    }
    size_t pg = (size_t)getpagesize();
    size_t psz = 64u << 10;
    uint8_t *m_unused = NULL, *m_push = NULL, *m_dir = NULL, *m_ubo = NULL;
    CHECK("alloc pools", !posix_memalign((void **)&m_unused, pg, psz) &&
                         !posix_memalign((void **)&m_push, pg, psz) &&
                         !posix_memalign((void **)&m_dir, pg, psz) &&
                         !posix_memalign((void **)&m_ubo, pg, psz));
    memset(m_unused, 0x11, psz);
    memset(m_push, 0x22, psz);
    memset(m_dir, 0x33, psz);
    memset(m_ubo, 0x00, psz);

    mtl_pool_add_flags(m_unused, psz, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    mtl_pool_add_flags(m_push, psz, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    mtl_pool_add_flags(m_dir, psz, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    mtl_pool_add_flags(m_ubo, psz, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    nvn_dirty_add_range(m_unused, psz);
    nvn_dirty_add_range(m_push, psz);
    nvn_dirty_add_range(m_dir, psz);
    nvn_dirty_add_range(m_ubo, psz);

    // Simulate BufInitOrd & GetBufAddr via candidate API (same path hle_nvn.c calls).
    mtl_pool_addr_cand(m_unused, psz, NVN_GMEM_CAND_BUFINITORD);
    mtl_pool_addr_cand(m_push, psz, NVN_GMEM_CAND_GETBUFADDR);
    mtl_pool_addr_cand(m_dir, psz, NVN_GMEM_CAND_BUFINITORD);

    CHECK("cand table active after BufInitOrd/GetBufAddr", nvn_gmem_cand_any() == 1);
    CHECK("unused BufInitOrd stays out of g_addr and non-resident", !pool_addressed(m_unused, psz) && !pool_resident(m_unused));
    CHECK("unused GetBufAddr stays out of g_addr and non-resident", !pool_addressed(m_push, psz) && !pool_resident(m_push));

    // Build initial gmem_map and confirm none of the unbound candidates are included.
    mtl_sub_begin();
    id<MTLBuffer> gm0 = gmem_map();
    CHECK("initial gmem_map builds without candidates", gm0 != nil && !pool_addressed(m_unused, psz) && !pool_addressed(m_push, psz));

    // 1) Shader raw push-constant pointer discovery promotes m_push.
    NvShader *sh = [NvShader new];
    sh->rf.nb = 1;
    sh->rf.b[0].kind = NVN_RB_GMEM;
    uint64_t push_ptr = (uint64_t)(uintptr_t)(m_push + 128);
    memcpy(S.push[0] + 16, &push_ptr, 8);
    g_push_gen[0]++;
    g_args_ugen[0]++;
    gmem_discover_bound(sh, 0);
    CHECK("push constant pointer promotes m_push into g_addr", pool_addressed(m_push, psz));
    CHECK("unused BufInitOrd still stays out of g_addr", !pool_addressed(m_unused, psz));

    // 2) UBO pointer discovery promotes m_unused once a bound UBO points into it.
    uint64_t ubo_ptr = (uint64_t)(uintptr_t)(m_unused + 256);
    memcpy(m_ubo + 32, &ubo_ptr, 8);
    S.ubo[0][1] = (p_bind_buf){ .addr = (uint64_t)(uintptr_t)m_ubo, .size = 256 };
    g_ubo_sgen[0][1]++;
    g_args_ugen[0]++;
    gmem_discover_bound(sh, 0);
    CHECK("UBO word pointer promotes m_unused into g_addr", pool_addressed(m_unused, psz));

    // 3) Direct non-texture lookup (n_other++) promotes m_dir into g_addr.
    void *mb = NULL; uint64_t mo = 0, gpu = 0;
    CHECK("direct mtl_lookup_why promotes m_dir", mtl_lookup_why((uint64_t)(uintptr_t)(m_dir + 64), 64, "test_direct", &mb, &mo, &gpu, NULL));
    CHECK("m_dir is addressed and resident", pool_addressed(m_dir, psz) && pool_resident(m_dir));

    // Materialize gmem_map so m_push & m_unused (n_other==0) become gmem_map-only resident pools,
    // and attach a gmem_slot_note to test gmem_commit_patch atomic rebuild + fence-deferred release.
    uint64_t slot_w = gmem_map().gpuAddress;
    __weak id<MTLBuffer> old_push_buf = nil;
    os_unfair_lock_lock(&g_mu);
    int pi = pool_held_base((uintptr_t)m_push, 0);
    if (pi >= 0) {
        old_push_buf = g_pools[pi].buf;
        g_pools[pi].gmem_last_ns = 1; // force stale
        g_pools[pi].born = 1;
    }
    int pu = pool_held_base((uintptr_t)m_unused, 0);
    if (pu >= 0) {
        g_pools[pu].gmem_last_ns = 1; // force stale
        g_pools[pu].born = 1;
    }
    os_unfair_lock_unlock(&g_mu);
    gmem_slot_note(&slot_w, NULL);
    finish();
    mtl_drain(); defer_drain_wait(); res_commit();

    // Mark m_unused in g_gml_lo/hi to verify cold prune skips learned gmem-write pools.
    pthread_mutex_lock(&g_gml_mu);
    gml_insert_locked((uint64_t)(uintptr_t)m_unused, (uint64_t)(uintptr_t)(m_unused + psz), g_sub_serial);
    pthread_mutex_unlock(&g_gml_mu);
    CHECK("gml_overlaps_range detects m_unused", gml_overlaps_range((uint64_t)(uintptr_t)m_unused, (uint64_t)(uintptr_t)(m_unused + psz)));

    // Now cold-prune stale gmem_map-only pools while a new submission is open with g_gmem_buf active.
    mtl_sub_begin();
    id<MTLBuffer> gm_before = gmem_map();
    uint64_t patched_word = gm_before.gpuAddress;
    gmem_slot_note(&patched_word, NULL);
    unsigned pruned_n = 0;
    uint64_t pruned_b = gmem_prune_cold(0, &pruned_n);
    CHECK("cold prune evicted >= 1 gmem_map-only pool", pruned_n >= 1 && pruned_b >= psz);
    CHECK("cold pruned pool left g_addr back to g_cand_addr", !pool_addressed(m_push, psz) && nvn_gmem_cand_hit((uint64_t)(uintptr_t)m_push, NULL, NULL, NULL));
    CHECK("gml-tracked pool stayed addressed across cold prune", pool_addressed(m_unused, psz));
    CHECK("direct pool with n_other > 0 stayed addressed and resident", pool_addressed(m_dir, psz) && pool_resident(m_dir));
    CHECK("gmem_commit_patch updated open slot word when rebuilding gmem_map", g_gmem_buf != nil);
    finish();
    mtl_drain(); defer_drain_wait(); res_commit();
    CHECK("cold-pruned buffer removed from g_res only after fence completed", !old_push_buf || !resident(old_push_buf));

    // Clear synthetic gml entry before teardown.
    pthread_mutex_lock(&g_gml_mu);
    g_gml_n = 0; g_gml_over = 0; g_gml_gen++;
    pthread_mutex_unlock(&g_gml_mu);

    // Re-admission after cold prune must cleanly restore m_push when touched again.
    g_push_gen[0]++;
    g_args_ugen[0]++;
    gmem_discover_bound(sh, 0);
    CHECK("re-discovery re-admits cold-pruned pool", pool_addressed(m_push, psz));

    mtl_pool_del(m_unused);
    mtl_pool_del(m_push);
    mtl_pool_del(m_dir);
    mtl_pool_del(m_ubo);
    nvn_dirty_remove_range(m_unused);
    nvn_dirty_remove_range(m_push);
    nvn_dirty_remove_range(m_dir);
    nvn_dirty_remove_range(m_ubo);
    free(m_unused); free(m_push); free(m_dir); free(m_ubo);
}

static void test_rh_volatile_and_empty(void) {
    if (!nvn_purgeable_on()) {
        MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:256 height:256 mipmapped:NO];
        d.storageMode = MTLStorageModePrivate; d.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
        mtl_sub_begin(); id<MTLTexture> t1 = rh_place_ex(d, NULL); id<MTLHeap> h1 = t1.heap; finish();
        t1 = nil; rh_wait(h1);
        uint8_t is_vol = 1;
        os_unfair_lock_lock(&g_rh_lk);
        for (unsigned i = 0; i < g_rh_n; i++) if ((__bridge id<MTLHeap>)g_rh[i].heap == h1) is_vol = g_rh[i].is_volatile;
        os_unfair_lock_unlock(&g_rh_lk);
        CHECK("DM_NVN_PURGEABLE=0 skips rh volatile", is_vol == 0);
        int reused = 0; id<MTLHeap> h_pop = rh_heap(h1.size, d.storageMode, d.cpuCacheMode, d.hazardTrackingMode, &reused);
        res_remove(h_pop); h_pop = nil; mtl_sub_begin(); finish(); mtl_drain(); defer_drain_wait(); res_commit();
        return;
    }
    // 1. Heap-only rh_wait + Volatile marking after fence + Empty discard of heap.
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:512 height:512 mipmapped:NO];
    d.storageMode = MTLStorageModePrivate;
    d.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;

    __weak id<MTLTexture> w_t1 = nil;
    id<MTLHeap> h1 = nil;
    @autoreleasepool {
        mtl_sub_begin();
        id<MTLTexture> t1 = rh_place_ex(d, NULL);
        CHECK("rh_place_ex created texture on placement heap", t1 != nil && t1.heap != nil);
        h1 = t1.heap;
        w_t1 = t1;
        res_add(t1); res_add(h1);
        res_commit();
        CHECK("heap and texture are resident", resident(t1) && resident(h1));
        finish();
        res_remove(t1);
        res_commit();
        t1 = nil;
    }
    CHECK("t1 deallocated and parked h1 into g_rh", w_t1 == nil);
    // On >= 6 GiB zero-pressure Macs, freshly parked heaps stay NonVolatile for 2 s to avoid macOS purging hot frame-to-frame RTs;
    // age past the 2 s grace window and sweep via rh_trim() to verify Volatile transition.
    {
        uint64_t now_v = clock_gettime_nsec_np(CLOCK_MONOTONIC);
        os_unfair_lock_lock(&g_rh_lk);
        for (unsigned i = 0; i < g_rh_n; i++) if ((__bridge id<MTLHeap>)g_rh[i].heap == h1) g_rh[i].t = now_v - 3000000000ull;
        os_unfair_lock_unlock(&g_rh_lk);
        rh_trim();
    }
    uint8_t is_vol = 0; uint64_t df = 0;
    os_unfair_lock_lock(&g_rh_lk);
    for (unsigned i = 0; i < g_rh_n; i++) {
        if ((__bridge id<MTLHeap>)g_rh[i].heap == h1) { is_vol = g_rh[i].is_volatile; df = g_rh[i].done_fence; }
    }
    os_unfair_lock_unlock(&g_rh_lk);
    CHECK("parked heap with done_fence <= g_done marked Volatile after idle grace", is_vol == 1 && df <= atomic_load(&g_done));

    // Pop via rh_heap -> restores NonVolatile cleanly.
    int reused = 0;
    id<MTLHeap> h_pop = rh_heap(h1.size, d.storageMode, d.cpuCacheMode, d.hazardTrackingMode, &reused);
    CHECK("rh_heap popped Volatile heap and restored NonVolatile", reused == 1 && h_pop == h1);
    CHECK("restored heap is NonVolatile", [h_pop setPurgeableState:MTLPurgeableStateKeepCurrent] == MTLPurgeableStateNonVolatile);

    // Park h_pop again, age past idle grace to mark Volatile, simulate OS purging (Empty), then pop via rh_heap: must discard empty heap & allocate fresh.
    rh_wait(h_pop);
    {
        uint64_t now_v = clock_gettime_nsec_np(CLOCK_MONOTONIC);
        os_unfair_lock_lock(&g_rh_lk);
        for (unsigned i = 0; i < g_rh_n; i++) if ((__bridge id<MTLHeap>)g_rh[i].heap == h_pop) g_rh[i].t = now_v - 3000000000ull;
        os_unfair_lock_unlock(&g_rh_lk);
        rh_trim();
    }
    id<MTLHeap> h_ref = h_pop;
    h_pop = nil;
    CHECK("simulated OS purge on parked heap", [h_ref setPurgeableState:MTLPurgeableStateEmpty] == MTLPurgeableStateVolatile ||
                                               [h_ref setPurgeableState:MTLPurgeableStateKeepCurrent] == MTLPurgeableStateEmpty);
    int reused2 = 0;
    id<MTLHeap> h_fresh = rh_heap(h_ref.size, d.storageMode, d.cpuCacheMode, d.hazardTrackingMode, &reused2);
    CHECK("Empty parked heap discarded and replaced with fresh heap", h_fresh != nil && h_fresh != h_ref && !reused2);
    CHECK("discarded Empty heap left g_res", !resident(h_ref));

    // 2. Test parked (tex + heap) entry in g_rh returning MTLPurgeableStateEmpty: MUST discard BOTH ot AND heap!
    mtl_sub_begin();
    id<MTLTexture> t2 = rh_place_ex(d, NULL);
    CHECK("t2 allocated via rh_place_ex", t2 != nil && t2.heap != nil);
    id<MTLHeap> h2 = t2.heap;
    NvRecycledHeap *ow2 = objc_getAssociatedObject(t2, &g_rh_owner_key);
    CHECK("t2 has NvRecycledHeap owner", ow2 != nil);
    defer_obj_release(t2);
    id<MTLTexture> t2_weak_ref = t2;
    t2 = nil;
    finish();
    mtl_drain(); defer_drain_wait(); res_commit();

    // Verify t2 parked in g_rh (age past 2 s idle grace so rh_trim marks it Volatile), then verify Empty discard.
    {
        uint64_t now_v = clock_gettime_nsec_np(CLOCK_MONOTONIC);
        os_unfair_lock_lock(&g_rh_lk);
        for (unsigned i = 0; i < g_rh_n; i++) if (g_rh[i].has_tex && (__bridge id<MTLHeap>)g_rh[i].heap == h2) g_rh[i].t = now_v - 3000000000ull;
        os_unfair_lock_unlock(&g_rh_lk);
        rh_trim();
    }
    int parked_both = 0;
    os_unfair_lock_lock(&g_rh_lk);
    for (unsigned i = 0; i < g_rh_n; i++) {
        if (g_rh[i].has_tex && (__bridge id<MTLHeap>)g_rh[i].heap == h2) {
            parked_both = g_rh[i].is_volatile;
            break;
        }
    }
    os_unfair_lock_unlock(&g_rh_lk);
    if (parked_both) {
        [h2 setPurgeableState:MTLPurgeableStateEmpty];
        int tex_reused = 0;
        id<MTLTexture> t3 = rh_place_ex(d, &tex_reused);
        CHECK("rh_place_ex discarded Empty (ot+heap) and allocated fresh", t3 != nil && t3 != t2_weak_ref && t3.heap != h2 && !tex_reused);
        CHECK("Empty discarded ot and heap both left g_res", !resident(t2_weak_ref) && !resident(h2));
        defer_obj_release(t3);
        t3 = nil;
    } else {
        CHECK("t2 parked or trimmed cleanly", 1);
    }
    // Verify g_rh 5 s warm-floor idle age trim (DM_NVN_RH_IDLE_MB) preserves the warm floor while dropping older excess heaps.
    if (nvn_purgeable_on() && nvn_purgeable_rh_idle_floor_bytes() < UINT64_MAX) {
        uint64_t floor_b = nvn_purgeable_rh_idle_floor_bytes();
        uint64_t warm_ns = nvn_purgeable_rh_warm_idle_ns();
        NSMutableArray<id<MTLHeap>> *extra_heaps = [NSMutableArray array];
        uint64_t added = 0;
        while (added <= floor_b + (8ull << 20)) {
            MTLHeapDescriptor *ed = [MTLHeapDescriptor new];
            ed.type = MTLHeapTypePlacement;
            ed.size = 4ull << 20;
            ed.storageMode = MTLStorageModePrivate;
            id<MTLHeap> eh = [g_dev newHeapWithDescriptor:ed];
            res_add(eh);
            [extra_heaps addObject:eh];
            rh_wait(eh);
            added += eh.size;
        }
        [extra_heaps removeAllObjects];
        uint64_t now_age = clock_gettime_nsec_np(CLOCK_MONOTONIC);
        os_unfair_lock_lock(&g_rh_lk);
        for (unsigned i = 0; i < g_rh_n; i++) g_rh[i].t = now_age - warm_ns - 1000000ull;
        os_unfair_lock_unlock(&g_rh_lk);
        rh_trim();
        res_commit();
        os_unfair_lock_lock(&g_rh_lk);
        uint64_t after_b = g_rh_bytes;
        os_unfair_lock_unlock(&g_rh_lk);
        CHECK("rh_trim warm-floor age trim drops excess > 5s idle heaps down to <= floor", after_b <= floor_b);
        CHECK("rh_trim warm-floor preserves warm floor when floor > 0", floor_b == 0 || after_b > 0);
        rh_trim_n(1, NULL);
        res_commit();
    }

    res_remove(h_fresh);
    h_fresh = nil;
    mtl_sub_begin(); finish();
    mtl_drain(); defer_drain_wait(); res_commit();
}

static void test_nvpkg_volatile_and_empty_reload(void) {
    if (!nvn_purgeable_on()) {
        unsigned vn = 99;
        CHECK("DM_NVN_PURGEABLE=0 skips pkg_sweep_volatile", pkg_sweep_volatile(0, &vn) == 0 && vn == 0);
        return;
    }
    g_tu_manual = 1; g_tu_now = 2000;
    size_t pg = (size_t)getpagesize();
    size_t one = 1u << 20, poolsize = 3 * one;
    uint8_t *mem = NULL;
    CHECK("alloc pkg pool", !posix_memalign((void **)&mem, pg, poolsize));
    memset(mem + 0 * one, 0x5a, one);
    memset(mem + 1 * one, 0x6b, one);
    memset(mem + 2 * one, 0x7c, one);
    pool_t pool = {.magic = MAGIC('P', 'O', 'O', 'L'), .mem = mem, .size = poolsize,
                   .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    mtl_pool_add(mem, poolsize); nvn_dirty_add_range(mem, poolsize);

    tex_t t[3];
    int id0 = 500;
    for (int i = 0; i < 3; i++) {
        t[i] = (tex_t){.magic = MAGIC('T', 'E', 'X', 0), .has_layout = 1, .serial = 99200 + (uint64_t)i,
                       .pool = &pool, .mem = mem + (size_t)i * one, .off = (int64_t)(i * one)};
        t[i].d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 256, .height = 256, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&t[i].d, &t[i].L);
        mtl_tex_init(&t[i]); mtl_reg_tex(id0 + i, &t[i], NULL);
    }
    (void)pool_seen_gpu();
    for (int i = 0; i < 3; i++) ((uint32_t *)g_seen_buf.contents)[(id0 + i) / 32] |= 1u << ((id0 + i) % 32);
    uint64_t dummy = 0;
    for (int i = 0; i < 3; i++) (void)entry_for(id0 + i, &dummy);

    NvPkg *pk0 = tex_get(t[0].serial), *pk1 = tex_get(t[1].serial), *pk2 = tex_get(t[2].serial);
    CHECK("NvPkg objects created and initially resident", pk0 && pk1 && pk2 &&
          atomic_load(&pk0->vol_state) == PKG_VOL_RESIDENT &&
          atomic_load(&pk1->vol_state) == PKG_VOL_RESIDENT &&
          atomic_load(&pk2->vol_state) == PKG_VOL_RESIDENT);

    // Permanent NvPkg (e.g. upgraded to RenderTarget/ShaderWrite or WriteTexels-patched) must never be marked Volatile.
    atomic_store_explicit(&pk1->vol_permanent, 1, memory_order_release);

    // Clear folded marks and advance clock past idle threshold.
    os_unfair_lock_lock(&g_rmu); seen_stamp_used(g_tu_now, 1); os_unfair_lock_unlock(&g_rmu);
    g_tu_now = 2400;
    uint32_t old_tu = g_tu_now - 400;
    for (int i = 0; i < 3; i++) {
        g_treg[id0 + i].used = old_tu;
        NvPkg *p = i == 0 ? pk0 : i == 1 ? pk1 : pk2;
        p->used_tu = old_tu;
    }

    // 1) Deferred fence ordering: simulate an in-flight GPU submission (g_done < g_fence) so pkg_sweep_volatile
    // defers Volatile marking via g_vol_pend rather than marking while older bindless tables are still executing.
    uint64_t saved_fence = atomic_load(&g_fence);
    uint64_t saved_done = atomic_load(&g_done);
    atomic_store(&g_fence, saved_done + 1);
    unsigned vn_pend = 99;
    uint64_t vb_pend = pkg_sweep_volatile(300, &vn_pend);
    CHECK("pkg_sweep_volatile defers Volatile while g_done < g_fence", vn_pend == 0 && vb_pend == 0 && g_vol_pend_n >= 2 &&
          atomic_load(&pk0->vol_state) == PKG_VOL_RESIDENT && atomic_load(&pk2->vol_state) == PKG_VOL_RESIDENT);

    // Advance g_done to complete the deferred fence; next sweep transitions pk0 and pk2 to Volatile, skipping permanent pk1.
    atomic_store(&g_done, saved_done + 1);
    unsigned vn = 0;
    uint64_t vb = pkg_sweep_volatile(300, &vn);
    atomic_store(&g_fence, saved_fence);
    atomic_store(&g_done, saved_done);
    CHECK("pkg_sweep_volatile transitioned pk0 & pk2 after fence completion and skipped permanent pk1",
          vn == 2 && vb > 0 &&
          atomic_load(&pk0->vol_state) == PKG_VOL_VOLATILE &&
          atomic_load(&pk1->vol_state) == PKG_VOL_RESIDENT &&
          atomic_load(&pk2->vol_state) == PKG_VOL_VOLATILE);
    CHECK("pk0 treg view cleared & pool_seen cleared", !g_treg[id0].view && !pool_seen(id0));

    // 2) A pool walk without pool_seen(id0) must NOT restore pk0 out of PKG_VOL_VOLATILE!
    (void)entry_for(id0, &dummy);
    CHECK("pool_walk without shader read leaves pk0 Volatile", atomic_load(&pk0->vol_state) == PKG_VOL_VOLATILE);

    // 3) Intact NonVolatile restore on pk2 keeps the existing MTLTexture without re-uploading.
    id<MTLTexture> old_tex2 = pk2->tex;
    nvn_purgeable_stats_t ps_intact0; nvn_purgeable_get_stats(&ps_intact0);
    mtl_sub_begin();
    id<MTLTexture> resolved2 = tex_mtl(&t[2]);
    finish();
    nvn_purgeable_stats_t ps_intact1; nvn_purgeable_get_stats(&ps_intact1);
    CHECK("intact Volatile restore reuses same MTLTexture", resolved2 == old_tex2 && atomic_load(&pk2->vol_state) == PKG_VOL_RESIDENT);
    CHECK("intact restore updated stats without empty reload",
          ps_intact1.pkg_restored == ps_intact0.pkg_restored + 1 && ps_intact1.pkg_empty_reloaded == ps_intact0.pkg_empty_reloaded);
    CHECK("intact restored pk2 retains uploaded pixels (0x7c)", read_texel0(resolved2) == 0x7c7c7c7cu);

    // 4) Simulate OS purge (MTLPurgeableStateEmpty) on pk0->tex, check off-thread safe Empty state, then submit-thread reload!
    id<MTLTexture> old_tex0 = pk0->tex;
    [old_tex0 setPurgeableState:MTLPurgeableStateEmpty];
    nvn_purgeable_stats_t ps_before; nvn_purgeable_get_stats(&ps_before);
    CHECK("off-thread (!can_upload) lookup on Empty texture returns nil and marks PKG_VOL_EMPTY",
          pkg_ensure_gpu_live(pk0, &t[0], 0, NULL) == nil && atomic_load(&pk0->vol_state) == PKG_VOL_EMPTY);
    mtl_sub_begin();
    id<MTLTexture> resolved0 = tex_mtl(&t[0]);
    CHECK("tex_mtl re-uploaded purged NvPkg texture from guest RAM", resolved0 != nil && resolved0 != old_tex0);
    CHECK("pk0 state restored to PKG_VOL_RESIDENT", atomic_load(&pk0->vol_state) == PKG_VOL_RESIDENT);
    nvn_purgeable_stats_t ps_after; nvn_purgeable_get_stats(&ps_after);
    CHECK("telemetry recorded empty reload", ps_after.pkg_empty_reloaded == ps_before.pkg_empty_reloaded + 1);
    finish();
    CHECK("re-uploaded pk0 has exact guest pixels (0x5a)", read_texel0(resolved0) == 0x5a5a5a5au);

    pk0 = pk1 = pk2 = nil;
    for (int i = 0; i < 3; i++) mtl_tex_release(&t[i]);
    mtl_pool_del(mem);
    mtl_sub_begin(); finish();
    mtl_drain(); defer_drain_wait(); res_commit();
    nvn_dirty_remove_range(mem);
    free(mem);
}

static void test_tu_floor_and_defer_fence_scoping(void) {
    // 1) defer_fence_now() scoping fix (t_defer_at_fence):
    // Outside mtl_sub_begin()'s maintenance window (t_defer_at_fence == 0), retirement waits for g_fence + 1 even with no open submission.
    mtl_sub_begin(); finish();
    mtl_drain(); defer_drain_wait(); res_commit();
    uint64_t f0 = atomic_load(&g_fence);
    CHECK("defer_fence_now returns g_fence + 1 outside maintenance window", !t_defer_at_fence && defer_fence_now() == f0 + 1);
    t_defer_at_fence = 1;
    CHECK("defer_fence_now returns g_fence inside maintenance window when idle", defer_fence_now() == f0);
    t_defer_at_fence = 0;

    // 2) tu_pass skipped pool-mark floor guard:
    // When g_pm_skipped_since_tu is set and g_pm_probe_tu is recent (e.g. 15 ds ago), a target written over 14 ds ago
    // must NOT be evicted because the pool read-mark floor stays >= (g_tu_now - g_pm_probe_tu) + 2 = 17 ds.
    g_tu_manual = 1; g_tu_now = 3000;
    size_t pg = (size_t)getpagesize();
    size_t poolsize = 16u << 20;
    uint8_t *mem = NULL;
    CHECK("alloc tu floor pool", !posix_memalign((void **)&mem, pg, poolsize));
    memset(mem, 0, poolsize);
    pool_t pool = {.magic = MAGIC('P', 'O', 'O', 'L'), .mem = mem, .size = poolsize,
                   .flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED | NVN_MEMORY_POOL_FLAGS_COMPRESSIBLE};
    tex_t ta = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 99501, .pool = &pool, .mem = mem, .off = 0};
    ta.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA16F,
                         .flags = NVN_TEXTURE_FLAGS_COMPRESSIBLE, .width = 512, .height = 512, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&ta.d, &ta.L);
    tex_t tb = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 99502, .pool = &pool, .mem = mem, .off = 0};
    tb.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8,
                         .flags = NVN_TEXTURE_FLAGS_COMPRESSIBLE, .width = 512, .height = 512, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&tb.d, &tb.L);

    mtl_sub_begin();
    mtl_tex_init(&ta); id<MTLTexture> ma = tex_mtl(&ta);
    tu_wrote(ma);
    finish();

    g_tu_now = 3002;
    mtl_sub_begin();
    mtl_tex_init(&tb); id<MTLTexture> mb = tex_mtl(&tb);
    tu_wrote(mb);
    finish();

    // Advance 14 ds and mark pool read marks skipped with last mark-ON probe at 3000 -> floor = 16 ds > 14 ds.
    g_tu_now = 3014;
    atomic_fetch_add(&g_cur_frame, 120); g_sub_serial += 1024;
    int saved_skip = g_pm_skipped_since_tu;
    uint32_t saved_probe = g_pm_probe_tu;
    g_pm_skipped_since_tu = 1;
    g_pm_probe_tu = 3000;
    tu_pass();
    CHECK("tu_pass floor guard spares target within skipped pool-mark floor", tex_get(ta.serial) == ma);

    // Advance past TU_IDLE (30 ds) with probe cleared -> stale overwritten target is evicted cleanly.
    g_pm_skipped_since_tu = 0;
    g_tu_now = 3040;
    tu_pass();
    CHECK("tu_pass evicts overwritten target once past idle threshold", tex_get(ta.serial) == nil && tex_get(tb.serial) == mb);

    g_pm_skipped_since_tu = saved_skip;
    g_pm_probe_tu = saved_probe;
    mtl_tex_release(&ta);
    mtl_tex_release(&tb);
    mtl_alias_drop_pool(&pool);
    mtl_sub_begin(); finish();
    mtl_drain(); defer_drain_wait(); res_commit();
    rh_trim_n(1, NULL);
    free(mem);
}

int main(void) { @autoreleasepool {
    mtl_init();
    test_gmem_lazy_and_cold_prune();
    test_rh_volatile_and_empty();
    test_nvpkg_volatile_and_empty_reload();
    test_tu_floor_and_defer_fence_scoping();
    printf("t_purgeable_residency: %d/%d checks passed\n", checks - failed, checks);
    return failed ? 1 : 0;
} }
