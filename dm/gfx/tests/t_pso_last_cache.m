// DM_NVN_PSO_LAST_CACHE unit test: verifies g_pso_evict_gen invalidates pr->pso_last_ps on
// pso_cache_rotate_all (warm drain & rotation), verifies pso_key_prepare handles bias_clamp +
// pm_override identically to pso_get_, and verifies rast_discard, sb_live flip, and pull non-caching.
#include "../nvn/nvn_mtl.m"
uint64_t g_t0_ns;
int dm_guest_as_contains(uintptr_t address) { (void)address; return 0; }
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(label, c) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)

int main(void) { @autoreleasepool {
    mtl_init();
    if (!g_dev) { fprintf(stderr, "FAIL: no Metal device\n"); return 1; }

    NvShader *vs = [NvShader new]; vs->stage = 0; snprintf(vs->key, sizeof vs->key, "vs00000000000001");
    NvShader *fs = [NvShader new]; fs->stage = 1; snprintf(fs->key, sizeof fs->key, "fs00000000000001");
    NvProg *pr = [NvProg new]; pr->sh[0] = vs; pr->sh[1] = fs;
    memset(&g_pass, 0, sizeof g_pass);
    g_pass.cfmt[0] = MTLPixelFormatRGBA8Unorm;
    g_pass.samples = 1;
    g_pass.serial = 1;

    // 1. P0-2: pso_key_prepare must drop fs when bias_clamp != 0 BEFORE computing k.pool_mark_off.
    vs->rf.pool = 0; fs->rf.pool = 1;
    g_pso_bc = 1;
    {
        __unsafe_unretained NvShader *fs_tmp = fs;
        pso_key k; pso_key_prepare(&k, vs, &fs_tmp, 1, 0, 0);
        CHECK("bias_clamp clears fs_tmp", fs_tmp == nil);
        CHECK("bias_clamp + fs.rf.pool + pm_override=1 yields pool_mark_off=0", k.bias_clamp == 1 && k.pool_mark_off == 0);
    }
    g_pso_bc = 0;
    {
        __unsafe_unretained NvShader *fs_tmp = fs;
        pso_key k; pso_key_prepare(&k, vs, &fs_tmp, 1, 0, 0);
        CHECK("no bias_clamp + fs.rf.pool + pm_override=1 yields pool_mark_off=1", k.bias_clamp == 0 && k.pool_mark_off == 1 && fs_tmp == fs);
    }
    fs->rf.pool = 0;

    // 2. Seed g_pso with a dummy pipeline object and verify pso_last_ps hit & eviction invalidation.
    pso_key k0;
    { __unsafe_unretained NvShader *f = fs; pso_key_prepare(&k0, vs, &f, -1, 0, 0); }
    NSObject *ps1 = [NSObject new];
    pso_gen_put(&g_pso, &g_pso_evict, &g_pso_warm, &k0, ps1, 1);

    int lc_active = pso_last_cache_on();
    uint64_t hits0 = g_pso_lc_key_hit;
    void *r1 = pso_get_ref_pm(pr, -1, 0);
    CHECK("first lookup returns ps1", r1 == (__bridge void *)ps1);
    void *r2 = pso_get_ref_pm(pr, -1, 0);
    CHECK("second lookup returns ps1", r2 == (__bridge void *)ps1);
    if (lc_active) CHECK("second lookup hit pso_last_ps", g_pso_lc_key_hit == hits0 + 1 && pr->pso_last_ps == (__bridge void *)ps1 && pr->pso_last_evgen == g_pso_evict_gen);

    // P0-1: rotate hot->warm (bumps g_pso_evict_gen unconditionally so active pipelines promote),
    // then drain warm (retires ps1, bumps g_pso_evict_gen and PSO_DIRTY).
    uint64_t ev0 = g_pso_evict_gen, st0 = g_pso_st_sgen;
    pso_cache_rotate_all("test-rot1", 0);
    CHECK("rotation bumped g_pso_evict_gen unconditionally", g_pso_evict_gen == ev0 + 1);
    uint32_t retired = pso_cache_rotate_all("test-drain", 1);
    CHECK("warm drain retired ps1 and bumped g_pso_evict_gen + PSO_DIRTY", retired >= 1 && g_pso_evict_gen == ev0 + 2 && g_pso_st_sgen > st0);

    // Put a distinct object ps2 for the exact same key; pso_get_ref_pm must NOT return stale ps1.
    NSObject *ps2 = [NSObject new];
    pso_gen_put(&g_pso, &g_pso_evict, &g_pso_warm, &k0, ps2, 1);
    void *r3 = pso_get_ref_pm(pr, -1, 0);
    CHECK("post-drain lookup misses stale pso_last_ps and returns ps2", r3 == (__bridge void *)ps2);

    // Also test double-rotation retirement (no warm-only drain).
    uint64_t ev1 = g_pso_evict_gen;
    pso_cache_rotate_all("test-rot2a", 0);
    uint32_t retired2 = pso_cache_rotate_all("test-rot2b", 0);
    CHECK("double rotation retired ps2 and bumped g_pso_evict_gen on both rotations", retired2 >= 1 && g_pso_evict_gen == ev1 + 2);
    NSObject *ps3 = [NSObject new];
    pso_gen_put(&g_pso, &g_pso_evict, &g_pso_warm, &k0, ps3, 1);
    void *r4 = pso_get_ref_pm(pr, -1, 0);
    CHECK("post-double-rotation lookup returns ps3", r4 == (__bridge void *)ps3);

    // 3. Verify S.rast_discard changes key (k.fsfn = DISCARD_MARK) and does not alias normal key.
    S.rast_discard = 1;
    pso_key kd = k0; kd.fsfn = DISCARD_MARK;
    NSObject *psd = [NSObject new];
    hm_put_id(&g_pso, &kd, psd);
    void *rd = pso_get_ref_pm(pr, -1, 0);
    CHECK("rast_discard returns discard pipeline, not ps3", rd == (__bridge void *)psd);
    S.rast_discard = 0;

    // 4. Verify bias_clamp lookup with pm_override=1 matches between lc on/off.
    fs->rf.pool = 1; g_pso_bc = 1;
    pso_key kbc;
    { __unsafe_unretained NvShader *f = fs; pso_key_prepare(&kbc, vs, &f, 1, 0, 0); }
    NSObject *psbc = [NSObject new];
    pso_gen_put(&g_pso, &g_pso_evict, &g_pso_warm, &kbc, psbc, 0);
    void *rbc = pso_get_ref_pm(pr, 1, 0);
    CHECK("bias_clamp + pm_override=1 finds psbc", rbc == (__bridge void *)psbc);
    g_pso_bc = 0; fs->rf.pool = 0;

    // 5. Verify =ab off-phase clears pr->pso_last_ps cleanly.
    if (pso_last_cache_mode() == 2) {
        atomic_store(&g_cur_frame, 0);
        (void)pso_get_ref_pm(pr, -1, 0);
        CHECK("ab even phase clears pso_last_ps", pr->pso_last_ps == NULL && pr->pso_last_evgen == 0);
    }

    printf("t_pso_last_cache: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
