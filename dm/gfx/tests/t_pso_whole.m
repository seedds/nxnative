#include "../nvn/nvn_mtl.m"
#include <stdio.h>
#include <stdlib.h>

void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int g_checks, g_failed;
#define EXPECT_EQ(name, want, got) do { \
    long long w_ = (long long)(want), g_ = (long long)(got); g_checks++; \
    printf("%s expected %lld -> got %lld %s\n", name, w_, g_, w_ == g_ ? "OK" : "FAIL"); \
    g_failed += w_ != g_; \
} while (0)

@interface TestWholePso : NSObject { @public int tag; } @end
@implementation TestWholePso @end

int main(void) {
    @autoreleasepool {
        setenv("DM_PSO_WHOLE_HOT", "3", 1);
        setenv("DM_PSO_WHOLE_HOT_F", "10", 1);

        // 1. wh_eligible: normal rasterizing key vs !fs, merged, reads_prim_id, and #4148 src1+MRT
        NvShader *fs = [NvShader new];
        pso_key k; memset(&k, 0, sizeof k);
        k.cfmt[0] = MTLPixelFormatRGBA8Unorm;
        EXPECT_EQ("eligible_normal", 1, wh_eligible(&k, fs, 0));
        EXPECT_EQ("eligible_no_fs", 0, wh_eligible(&k, nil, 0));
        EXPECT_EQ("eligible_merged", 0, wh_eligible(&k, fs, 1));

        fs->rf.reads_prim_id = 1;
        EXPECT_EQ("eligible_prim_id", 0, wh_eligible(&k, fs, 0));
        fs->rf.reads_prim_id = 0;

        // #4148 safety: dual-source blending + MRT (color 0 + color 1 active, SRC1 blend factor, fs writes dual + color 1)
        k.cfmt[1] = MTLPixelFormatRGBA8Unorm;
        k.blend_en = 1;
        k.blend[0].src_rgb = NVN_BLEND_FUNC_SRC1_ALPHA;
        k.blend[0].dst_rgb = NVN_BLEND_FUNC_ONE_MINUS_SRC1_ALPHA;
        k.blend[0].eq_rgb = NVN_BLEND_EQUATION_ADD;
        k.blend[0].src_a = NVN_BLEND_FUNC_ONE;
        k.blend[0].dst_a = NVN_BLEND_FUNC_ZERO;
        k.blend[0].eq_a = NVN_BLEND_EQUATION_ADD;
        k.chmask = 0xffu;
        fs->rf.color_known = 1;
        fs->rf.color_mask = 0x3u;
        fs->u_dual = 1;
        EXPECT_EQ("src1_mrt_detected", 1, pso_key_keeps_src1_mrt(&k, fs));
        EXPECT_EQ("eligible_src1_mrt_skipped", 0, wh_eligible(&k, fs, 0));

        // 2. wh_hot windowing (3 draws within 10 frames)
        pso_key hk; memset(&hk, 0, sizeof hk); hk.cfmt[0] = NVN_FORMAT_RGBA8;
        atomic_store(&g_cur_frame, 100);
        EXPECT_EQ("hot_draw1", 0, wh_hot(&hk));
        EXPECT_EQ("hot_draw2", 0, wh_hot(&hk));
        // Advance past window (10 frames) -> counter resets
        atomic_store(&g_cur_frame, 111);
        EXPECT_EQ("hot_reset_draw1", 0, wh_hot(&hk));
        EXPECT_EQ("hot_reset_draw2", 0, wh_hot(&hk));
        EXPECT_EQ("hot_reset_draw3", 1, wh_hot(&hk));

        // 3. wh_pend_slot / wh_pend_try non-blocking lifecycle
        id<MTLRenderPipelineState> out = nil;
        EXPECT_EQ("pend_absent", 0, wh_pend_try(&hk, &out));
        pthread_mutex_lock(&g_wh_mu);
        uint32_t gen = 0;
        int slot = wh_pend_slot(&hk, &gen);
        int dup = wh_pend_slot(&hk, &gen);
        pthread_mutex_unlock(&g_wh_mu);
        EXPECT_EQ("pend_slot_ok", 1, slot >= 0);
        EXPECT_EQ("pend_dup_rejected", -1, dup);
        EXPECT_EQ("pend_in_flight", 1, wh_pend_try(&hk, &out));
        TestWholePso *fake = [TestWholePso new]; fake->tag = 42;
        pthread_mutex_lock(&g_wh_mu);
        g_wh_pp[slot].ps = (id<MTLRenderPipelineState>)fake;
        g_wh_pp[slot].done = 1;
        pthread_mutex_unlock(&g_wh_mu);
        EXPECT_EQ("pend_ready", 2, wh_pend_try(&hk, &out));
        EXPECT_EQ("pend_returns_pso", 1, out == (id)fake);
        EXPECT_EQ("pend_freed_after_take", 0, wh_pend_try(&hk, &out));

        // 4. WH_PEND_MAX saturation, reclaim, and wh_pend_abort
        uint32_t gens[WH_PEND_MAX];
        pthread_mutex_lock(&g_wh_mu);
        int all_ok = 1;
        for (int i = 0; i < WH_PEND_MAX; i++) {
            pso_key tk; memset(&tk, 0, sizeof tk); tk.cfmt[0] = (uint32_t)(i + 1);
            int s = wh_pend_slot(&tk, &gens[i]);
            if (s < 0) all_ok = 0;
        }
        pso_key extra; memset(&extra, 0, sizeof extra); extra.cfmt[0] = 9999;
        uint32_t egen = 0;
        int full_res = wh_pend_slot(&extra, &egen);
        g_wh_pp[0].done = 1;
        int reclaimed = wh_pend_slot(&extra, &egen);
        pthread_mutex_unlock(&g_wh_mu);
        EXPECT_EQ("pend_fill_all_slots", 1, all_ok);
        EXPECT_EQ("pend_full_drops_new", -1, full_res);
        EXPECT_EQ("pend_reclaims_oldest_done", 0, reclaimed);
        wh_pend_abort(0, egen);
        EXPECT_EQ("pend_abort_frees_slot", 0, wh_pend_try(&extra, &out));
        for (int i = 1; i < WH_PEND_MAX; i++) wh_pend_abort(i, gens[i]);

        // 5. Background queue QoS verification (QOS_CLASS_BACKGROUND so E-cores handle compiles)
        __block qos_class_t got_qos = QOS_CLASS_UNSPECIFIED;
        dispatch_semaphore_t sem = dispatch_semaphore_create(0);
        dispatch_block_t probe = dispatch_block_create(DISPATCH_BLOCK_DETACHED, ^{
            got_qos = qos_class_self();
            dispatch_semaphore_signal(sem);
        });
        dispatch_async(wh_queue(), probe);
        dispatch_semaphore_wait(sem, DISPATCH_TIME_FOREVER);
        EXPECT_EQ("wh_queue_qos_background", QOS_CLASS_BACKGROUND, got_qos);

        // 6. g_warm_stop shutdown guard + summary log once
        uint64_t kicked0 = atomic_load(&g_wh_kicked);
        atomic_store(&g_warm_stop, 1);
        NvShader *vs = [NvShader new];
        pso_whole_kick(&hk, vs, fs);
        EXPECT_EQ("warm_stop_blocks_kick", kicked0, atomic_load(&g_wh_kicked));
        atomic_store(&g_wh_hits, 7);
        atomic_store(&g_wh_summary_logged, 0);
        wh_log_summary("test");
        EXPECT_EQ("summary_logged_once", 1, atomic_load(&g_wh_summary_logged));
        atomic_store(&g_warm_stop, 0);

        // 7. 2-gen rotation & warm-drain safety (10662b461): g_pso_whole stays pinned and UAF-free while g_pso rotates
        pso_key rk; memset(&rk, 0, sizeof rk); rk.cfmt[0] = MTLPixelFormatBGRA8Unorm;
        TestWholePso *whole_obj = [TestWholePso new]; whole_obj->tag = 101;
        TestWholePso *base_obj = [TestWholePso new]; base_obj->tag = 202;
        hm_put_id(&g_pso_whole, &rk, (id<MTLRenderPipelineState>)whole_obj);
        pso_gen_put(&g_pso, &g_pso_evict, &g_pso_warm, &rk, (id<MTLRenderPipelineState>)base_obj, 1);
        uint64_t sgen0 = g_pso_st_sgen;
        pso_cache_rotate_all("test-rotate", 0);
        EXPECT_EQ("rotate_bumps_pso_dirty", 1, g_pso_st_sgen > sgen0);
        EXPECT_EQ("rotate_keeps_whole_pinned", 1, nvn_hm_get(&g_pso_whole, &rk) == (__bridge void *)whole_obj);
        EXPECT_EQ("rotate_moves_base_to_warm", 1, nvn_hm_get(&g_pso, &rk) == NULL && nvn_hm_get(&g_pso_warm, &rk) == (__bridge void *)base_obj);
        pso_cache_rotate_all("test-drain", 1);
        EXPECT_EQ("drain_keeps_whole_pinned", 1, nvn_hm_get(&g_pso_whole, &rk) == (__bridge void *)whole_obj);
        EXPECT_EQ("drain_retires_base_warm", 1, nvn_hm_get(&g_pso_warm, &rk) == NULL);

        // 8. Archive sweep/compaction guard (88d6a09ff) & =ab transitions
        unsetenv("DM_PSO_WHOLE"); unsetenv("DM_PSO_WHOLE_ARCH"); unsetenv("DM_AB");
        g_ab_len = -1;
        EXPECT_EQ("arch_guard_off_default", 0, wh_arch_active());
        setenv("DM_PSO_WHOLE", "hot", 1);
        EXPECT_EQ("arch_guard_on_hot", 1, wh_arch_active());
        // Verify arch_sweep keeps w*.mtl4a (u->wh == 1) alive when DM_PSO_WHOLE=hot and does not list it in compact_low.tsv
        NSString *tmpDir = [NSTemporaryDirectory() stringByAppendingPathComponent:[NSString stringWithFormat:@"t_pso_whole_%d", getpid()]];
        [[NSFileManager defaultManager] createDirectoryAtPath:tmpDir withIntermediateDirectories:YES attributes:nil error:nil];
        NSString *whFile = [tmpDir stringByAppendingPathComponent:@"w00001-4.mtl4a"];
        [@"stub" writeToFile:whFile atomically:YES encoding:NSUTF8StringEncoding error:nil];
        ArchUse *u = [ArchUse new]; u->path = whFile; u->wh = 1; u->keys = 4; u->hits = 0;
        g_arch_dir = tmpDir; g_arch_use = @[u];
        atomic_store(&g_sweep_warm, 1); atomic_store(&g_sweep_pairs, 1);
        arch_sweep();
        EXPECT_EQ("arch_sweep_preserves_whole_file_hot", 1, [[NSFileManager defaultManager] fileExistsAtPath:whFile] && !u->gone);
        EXPECT_EQ("arch_sweep_skips_compact_low_for_whole", 0, (long)arch_compact_low_load().count);
        [[NSFileManager defaultManager] removeItemAtPath:tmpDir error:nil];
        g_arch_use = nil; g_arch_dir = nil;
        atomic_store(&g_sweep_warm, 0); atomic_store(&g_sweep_pairs, 0);

        setenv("DM_PSO_WHOLE_ARCH", "0", 1);
        EXPECT_EQ("arch_guard_off_when_arch0", 0, wh_arch_active());
        unsetenv("DM_PSO_WHOLE_ARCH");

        setenv("DM_PSO_WHOLE", "ab", 1);
        setenv("DM_AB", "60", 1);
        g_ab_len = -1;
        EXPECT_EQ("arch_guard_on_ab", 1, wh_arch_active());
        int wm = sw_mode("DM_PSO_WHOLE", 0);
        EXPECT_EQ("ab_mode_encoded", 1, wm >= 2);
        atomic_store(&g_ab_phase, 0);
        EXPECT_EQ("ab_phase0_off", 0, sw_on(wm));
        atomic_store(&g_ab_phase, 1);
        EXPECT_EQ("ab_phase1_on", 1, sw_on(wm));
        atomic_store(&g_ab_phase, 2);
        EXPECT_EQ("ab_phase2_off", 0, sw_on(wm));
        atomic_store(&g_ab_phase, 3);
        EXPECT_EQ("ab_phase3_on", 1, sw_on(wm));

        printf("t_pso_whole: %d/%d checks passed\n", g_checks - g_failed, g_checks);
        return g_failed ? 1 : 0;
    }
}
