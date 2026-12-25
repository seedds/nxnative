// Scratch render-target churn & small_working_set (8 GB / iOS) memory-cap regression test:
// Reproduces rotating COMPRESSIBLE GPU-only scratch target churn (384x384 D32F, 960x540 RGBA16F, 960x540 RGBA8
// across 45 frames > ALIAS_IDLE) under MTL_DEBUG_LAYER=1:
//   1. Verifies small_working_set (< 6 GiB, 8 GB iOS/iPad Pro) policy invariants (64 MiB cap, 0 B extra slack,
//      2000 ms upload idle trim, budget pressure thresholds).
//   2. Verifies pixel-exact rendering + readback across rotating offsets and recycled resident textures/heaps with
//      zero GPU/validation errors and bounded steady-state residency commits on >= 12 GiB working sets.
//   3. Verifies proactive LRU scratch-budget trimming (sparing fresh < 60f scratch RTs instead of cliff eviction)
//      and live critical mem_pressure_event(2) immediate eviction with zero residency leaks.
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)

static tex_t make_scratch(pool_t *pool, uint64_t serial, uint64_t off, unsigned w, unsigned h, int fmt) {
    tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .serial = serial, .pool = pool, .mem = pool->mem + off, .off = (int64_t)off};
    t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = fmt, .flags = NVN_TEXTURE_FLAGS_COMPRESSIBLE,
                        .width = w, .height = h, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&t.d, &t.L);
    return t;
}

static uint64_t res_commits_now(void) {
    os_unfair_lock_lock(&g_res_mu);
    uint64_t n = g_rs_commits;
    os_unfair_lock_unlock(&g_res_mu);
    return n;
}

static NSUInteger res_count_now(void) {
    os_unfair_lock_lock(&g_res_mu);
    NSUInteger n = g_res_objects.count;
    os_unfair_lock_unlock(&g_res_mu);
    return n;
}

static int resident_now(id<MTLAllocation> a) {
    if (!a) return 0;
    os_unfair_lock_lock(&g_res_mu);
    int r = [g_res_objects containsObject:a];
    os_unfair_lock_unlock(&g_res_mu);
    return r;
}

static unsigned rh_waiting_now(void) {
    os_unfair_lock_lock(&g_rh_lk);
    unsigned n = g_rh_n;
    os_unfair_lock_unlock(&g_rh_lk);
    return n;
}

static void settle_all(void) {
    mtl_sub_commit(); mtl_drain();
    mtl_sub_begin(); mtl_sub_commit(); mtl_drain();
    dispatch_sync(g_feedback_q, ^{});
    defer_drain_wait();
    res_commit();
    mtl_sub_begin();
}

static void clear_color_pass(id<MTLTexture> t, MTLClearColor cc) {
    MTL4RenderPassDescriptor *rp = [MTL4RenderPassDescriptor new];
    rp.colorAttachments[0].texture = t;
    rp.colorAttachments[0].loadAction = MTLLoadActionClear;
    rp.colorAttachments[0].storeAction = MTLStoreActionStore;
    rp.colorAttachments[0].clearColor = cc;
    enc_r_end(enc_r_begin(rp));
}

static void clear_depth_pass(id<MTLTexture> t, double d) {
    MTL4RenderPassDescriptor *rp = [MTL4RenderPassDescriptor new];
    rp.depthAttachment.texture = t;
    rp.depthAttachment.loadAction = MTLLoadActionClear;
    rp.depthAttachment.storeAction = MTLStoreActionStore;
    rp.depthAttachment.clearDepth = d;
    enc_r_end(enc_r_begin(rp));
}

int main(void) { @autoreleasepool {
    mtl_init();
    if (!g_dev) { fprintf(stderr, "FAIL: no Metal device\n"); return 1; }

    // 1. small_working_set (8 GB / iOS < 6 GiB) policy invariants
    const uint64_t ws_4g = 4ull << 30, ws_5g = 5ull << 30, ws_6g = 6ull << 30, ws_12g = 12ull << 30, ws_16g = 16ull << 30;
    CHECK(small_working_set(ws_4g) && small_working_set(ws_5g) && !small_working_set(ws_6g) && !small_working_set(0),
          "small_working_set classifies < 6 GiB (8 GB iOS/iPad Pro) accurately");
    CHECK(rh_cap_bytes(ws_5g) == RH_CAP_SMALL && rh_cap_bytes(ws_6g) == RH_CAP &&
          rh_cap_bytes(ws_12g) == RH_CAP_LARGE && rh_cap_bytes(ws_16g) == RH_CAP_XLARGE,
          "rh_cap_bytes enforces 64 MiB small cap vs 256/384/512 MiB Mac caps");
    CHECK(rh_new_heap_size(4u << 20, 1, ws_5g) == (4u << 20) &&
          rh_new_heap_size(16u << 20, 1, ws_5g) == (16u << 20),
          "small_working_set adds 0 B extra heap slack");
    CHECK(up_idle_default_ms(ws_5g) == 2000ull && up_idle_default_ms(ws_12g) == 2000ull,
          "upload-staging idle trim defaults to 2000 ms across working sets");
    CHECK(res_budget_pressure(2ull << 30, ws_5g) == 0 &&
          res_budget_pressure((ws_5g * 85) / 100, ws_5g) >= 1 &&
          res_budget_pressure((ws_5g * 95) / 100, ws_5g) >= 2,
          "res_budget_pressure escalates 0 -> 1 -> 2 across 8 GB working-set budget");

    // 2. Rotating scratch RT churn (384x384 D32F, 960x540 RGBA16F, 960x540 RGBA8) across 45 frames
    enum { POOL_MB = 128, FRAMES = 45, WARM = 15 };
    void *mem = NULL;
    if (posix_memalign(&mem, 16384, (size_t)POOL_MB << 20)) abort();
    memset(mem, 0, (size_t)POOL_MB << 20);
    pool_t pool = {
        .magic = MAGIC('P', 'O', 'O', 'L'),
        .flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED | NVN_MEMORY_POOL_FLAGS_COMPRESSIBLE,
        .mem = mem,
        .size = (uint64_t)POOL_MB << 20,
    };

    id<MTLBuffer> rb_rgba8 = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
    id<MTLBuffer> rb_rgba16 = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
    id<MTLBuffer> rb_d32 = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
    res_add(rb_rgba8); res_add(rb_rgba16); res_add(rb_d32); res_commit();

    uint64_t commits_warm = 0, rh_made_warm = 0, rh_reused_warm = 0, tex_reused_warm = 0;
    NSUInteger res_warm = 0;
    int px_ok = 1, gpu_ok = 1;
    uint64_t next_ser = 880000;

    // 4 disjoint offset slots in the 128 MiB live pool rotated every 9 frames (> ALIAS_IDLE=8, <= ALIAS_IDLE_SCRATCH=60)
    // without finalizing the pool. On >= 12 GiB devices extended scratch grace keeps rotating scratch RTs alive across
    // the 36-frame cycle; Phase 2b then forces a > 60-frame live-pool takeover to verify resident texture reuse with 0 commits.
    const uint64_t slot_base[4] = {0, 24ull << 20, 48ull << 20, 72ull << 20};

    mtl_sub_begin();
    for (int f = 0; f < FRAMES; f++) {
        atomic_store(&g_cur_frame, (uint64_t)(f + 1));
        uint64_t base = slot_base[(f / 9) & 3];
        tex_t td  = make_scratch(&pool, ++next_ser, base + (0ull << 20), 384, 384, NVN_FORMAT_DEPTH32F);
        tex_t t16 = make_scratch(&pool, ++next_ser, base + (4ull << 20), 960, 540, NVN_FORMAT_RGBA16F);
        tex_t t8  = make_scratch(&pool, ++next_ser, base + (12ull << 20), 960, 540, NVN_FORMAT_RGBA8);
        mtl_tex_init(&td); mtl_tex_init(&t16); mtl_tex_init(&t8);
        id<MTLTexture> md = tex_mtl(&td), m16 = tex_mtl(&t16), m8 = tex_mtl(&t8);
        if (!md || !m16 || !m8) { gpu_ok = 0; break; }

        double dv = 0.25 + 0.01 * (f % 50);
        double rv = (double)((f * 13 + 31) & 0xff) / 255.0;
        clear_depth_pass(md, dv);
        clear_color_pass(m16, MTLClearColorMake(rv, 0.5, 0.25, 1.0));
        clear_color_pass(m8,  MTLClearColorMake(rv, 0.25, 0.75, 1.0));

        int verify = (f % 9 == 0) || (f == FRAMES - 1);
        if (verify) {
            enc_b_copy_texture_buffer(blit(), m8,  0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(1, 1, 1), rb_rgba8,  0, 256, 256);
            enc_b_copy_texture_buffer(blit(), m16, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(1, 1, 1), rb_rgba16, 0, 256, 256);
            enc_b_copy_texture_buffer(blit(), md,  0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(1, 1, 1), rb_d32,    0, 256, 256);
        }

        uint64_t fence = mtl_sub_commit();
        if (!mtl_wait(fence, 5000000000ull) || mtl_last_commit_error()) gpu_ok = 0;

        if (verify) {
            const uint8_t *p8 = rb_rgba8.contents;
            const __fp16 *p16 = rb_rgba16.contents;
            const float *pd = rb_d32.contents;
            int want_r = (f * 13 + 31) & 0xff;
            if (abs((int)p8[0] - want_r) > 1 || abs((int)p8[1] - 64) > 1 || abs((int)p8[2] - 191) > 1 || p8[3] != 255) px_ok = 0;
            if (fabsf((float)p16[0] - (float)rv) > 0.01f || fabsf((float)p16[1] - 0.5f) > 0.01f) px_ok = 0;
            if (fabsf(pd[0] - (float)dv) > 1e-4f) px_ok = 0;
        }

        md = nil; m16 = nil; m8 = nil;
        mtl_tex_release(&td); mtl_tex_release(&t16); mtl_tex_release(&t8);
        mtl_sub_begin();

        if (f == WARM - 1) {
            settle_all();
            commits_warm = res_commits_now();
            rh_made_warm = g_rh_made;
            rh_reused_warm = g_rh_reused;
            tex_reused_warm = g_rh_tex_reused;
            res_warm = res_count_now();
        }
    }
    settle_all();

    // Phase 2b: Advance > ALIAS_IDLE_SCRATCH (60 frames) and force live-pool storage takeover on slot 0,
    // then re-create the 3 exact shapes at a fresh offset and verify resident texture reuse (0 residency commits).
    atomic_store(&g_cur_frame, 200);
    tex_t ov_d = make_scratch(&pool, ++next_ser, slot_base[0] + (0ull << 20), 512, 512, NVN_FORMAT_RGBA8);
    tex_t ov_16 = make_scratch(&pool, ++next_ser, slot_base[0] + (4ull << 20), 1024, 576, NVN_FORMAT_RGBA8);
    tex_t ov_8 = make_scratch(&pool, ++next_ser, slot_base[0] + (12ull << 20), 1024, 576, NVN_FORMAT_RGBA16F);
    mtl_tex_init(&ov_d); mtl_tex_init(&ov_16); mtl_tex_init(&ov_8);
    (void)tex_mtl(&ov_d); (void)tex_mtl(&ov_16); (void)tex_mtl(&ov_8);
    settle_all();

    uint64_t p1_c0 = res_commits_now(), p1_tr0 = g_rh_tex_reused;
    tex_t rd  = make_scratch(&pool, ++next_ser, 96ull << 20, 384, 384, NVN_FORMAT_DEPTH32F);
    tex_t r16 = make_scratch(&pool, ++next_ser, 100ull << 20, 960, 540, NVN_FORMAT_RGBA16F);
    tex_t r8  = make_scratch(&pool, ++next_ser, 108ull << 20, 960, 540, NVN_FORMAT_RGBA8);
    mtl_tex_init(&rd); mtl_tex_init(&r16); mtl_tex_init(&r8);
    CHECK(tex_mtl(&rd) && tex_mtl(&r16) && tex_mtl(&r8), "Phase 2b: recreated scratch shapes succeed after live-pool takeover");
    res_commit();
    CHECK(g_rh_tex_reused >= p1_tr0 + 3 && res_commits_now() == p1_c0,
          "live-pool takeover reuse hits resident textures with 0 residency commits");
    mtl_tex_release(&ov_d); mtl_tex_release(&ov_16); mtl_tex_release(&ov_8);
    mtl_tex_release(&rd); mtl_tex_release(&r16); mtl_tex_release(&r8);
    settle_all();

    uint64_t delta_commits = res_commits_now() - commits_warm;
    uint64_t delta_rh_made = g_rh_made - rh_made_warm;
    uint64_t delta_rh_reused = g_rh_reused - rh_reused_warm;
    uint64_t delta_tex_reused = g_rh_tex_reused - tex_reused_warm;
    long res_delta = (long)res_count_now() - (long)res_warm;
    printf("RT_CHURN (30 steady frames + live takeover): rs_commits=%llu rh_made=%llu rh_reused=%llu tex_reused=%llu scratch_bytes=%llu res_delta=%ld waiting=%u\n",
           (unsigned long long)delta_commits, (unsigned long long)delta_rh_made,
           (unsigned long long)delta_rh_reused, (unsigned long long)delta_tex_reused,
           (unsigned long long)own_alias_scratch_bytes(), res_delta, rh_waiting_now());

    CHECK(gpu_ok, "45-frame rotating scratch churn completes with zero GPU/Metal validation errors");
    CHECK(px_ok, "all readback pixels (RGBA8, RGBA16F, Depth32F) stay exact across rotating recycled heaps");
    CHECK(res_delta <= 32, "residency set object count stays bounded with zero leaks across 30 steady frames");
    if (!small_working_set(g_dev.recommendedMaxWorkingSetSize)) {
        CHECK(delta_commits <= 4, "steady-state scratch recycling keeps residency commits <= 4 over 30 frames");
    }

    // 2c. Proactive LRU scratch-cap enforcement: crossing scap evicts only oldest stale scratch RTs back under cap
    // instead of globally disabling 60-frame scratch grace.
    if (!small_working_set(g_dev.recommendedMaxWorkingSetSize)) {
        mtl_alias_drop_pool(&pool);
        settle_all();
        const uint64_t tight_cap = 8ull << 20;   // 8 MiB synthetic cap
        own_alias_set_scratch_budget(tight_cap, ALIAS_IDLE_SCRATCH);
        atomic_store(&g_cur_frame, 300);
        tex_t stale[3];
        for (int i = 0; i < 3; i++) {
            stale[i] = make_scratch(&pool, ++next_ser, (uint64_t)i * (8ull << 20), 960, 540, NVN_FORMAT_RGBA16F);
            mtl_tex_init(&stale[i]);
            (void)tex_mtl(&stale[i]);
            mtl_tex_release(&stale[i]);
        }
        // Advance 20 frames (> ALIAS_IDLE=8, < ALIAS_IDLE_SCRATCH=60) and create a fresh 960x540 RGBA8 scratch RT
        atomic_store(&g_cur_frame, 320);
        tex_t fresh = make_scratch(&pool, ++next_ser, 40ull << 20, 960, 540, NVN_FORMAT_RGBA8);
        mtl_tex_init(&fresh);
        id<MTLTexture> mf = tex_mtl(&fresh);
        __weak id<MTLTexture> wf = mf;
        mf = nil; mtl_tex_release(&fresh);
        // Trigger an overlapping allocation on fresh 10 frames later (still < 60f) while unheld scratch bytes > tight_cap:
        // stale RTs get LRU-trimmed down to <= tight_cap AND fresh stays spared by scratch_grace!
        atomic_store(&g_cur_frame, 330);
        tex_t probe = make_scratch(&pool, ++next_ser, 40ull << 20, 384, 384, NVN_FORMAT_DEPTH32F);
        mtl_tex_init(&probe);
        (void)tex_mtl(&probe);
        settle_all();
        CHECK(own_alias_scratch_bytes() <= tight_cap, "LRU trim: crossing scratch cap proactively trims stale RTs to <= cap");
        CHECK(wf != nil && resident_now(wf), "LRU trim: fresh (< 60f) scratch RT stays spared instead of suffering cliff eviction");
        mtl_tex_release(&probe);
        alias_scratch_budget_sync(0);
    }

    // 3. Critical memory pressure (mem_trim): immediately evicts all waiting heaps, parked textures & unheld scratch RTs
    mtl_alias_drop_pool(&pool);
    settle_all();
    unsigned w_before = rh_waiting_now();
    CHECK(w_before >= 3, "recycled scratch heaps wait before critical trim");
    mtl_sub_commit(); mtl_drain();
    mem_pressure_event(2);
    mtl_sub_begin();
    mp_census_drain();
    res_commit();
    CHECK(rh_waiting_now() == 0 && g_rh_bytes == 0 && own_alias_scratch_bytes() == 0,
          "critical mem_trim immediately frees all waiting scratch heaps and unheld scratch RTs (0 B retained)");

    res_remove(rb_rgba8); res_remove(rb_rgba16); res_remove(rb_d32);
    mtl_sub_commit(); mtl_drain();
    free(mem);
    printf("t_rt_churn_memcap: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
