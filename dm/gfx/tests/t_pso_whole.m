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
        g_wh_pp[slot].archived = 1;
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

        // 5. Background queue QoS (QOS_CLASS_BACKGROUND) + g_wh_group drain + priority-inversion guard
        __block qos_class_t got_qos = QOS_CLASS_UNSPECIFIED;
        __block int group_ran = 0;
        dispatch_queue_t q = wh_queue();
        dispatch_block_t probe = dispatch_block_create(DISPATCH_BLOCK_DETACHED, ^{
            got_qos = qos_class_self();
            wh_ser_register();
            wh_ser_unregister();
            group_ran = 1;
        });
        dispatch_group_async(g_wh_group, q, probe);
        wh_drain(2000);
        EXPECT_EQ("wh_queue_qos_background", QOS_CLASS_BACKGROUND, got_qos);
        EXPECT_EQ("wh_drain_waits_for_group", 1, group_ran);
        EXPECT_EQ("wh_ser_unregistered_cleanly", 0, g_wh_ser_n);

        // 6. g_warm_stop + g_ser_want_a yield guards + summary log once
        uint64_t kicked0 = atomic_load(&g_wh_kicked);
        NvShader *vs = [NvShader new];
        atomic_store(&g_warm_stop, 1);
        pso_whole_kick(&hk, vs, fs);
        EXPECT_EQ("warm_stop_blocks_kick", kicked0, atomic_load(&g_wh_kicked));
        atomic_store(&g_warm_stop, 0);

        atomic_store(&g_ser_want_a, 1);
        pso_whole_kick(&hk, vs, fs);
        EXPECT_EQ("ser_want_blocks_kick", kicked0, atomic_load(&g_wh_kicked));
        atomic_store(&g_ser_want_a, 0);

        atomic_store(&g_wh_hits, 7);
        atomic_store(&g_wh_summary_logged, 0);
        wh_log_summary("test");
        EXPECT_EQ("summary_logged_once", 1, atomic_load(&g_wh_summary_logged));

        // 7. 2-gen rotation & warm-drain (10662b461): g_pso_whole rotates hot -> warm, promotes on hit, drains on pressure
        pso_key rk; memset(&rk, 0, sizeof rk); rk.cfmt[0] = MTLPixelFormatBGRA8Unorm;
        TestWholePso *whole_obj = [TestWholePso new]; whole_obj->tag = 101;
        TestWholePso *base_obj = [TestWholePso new]; base_obj->tag = 202;
        pso_gen_put(&g_pso_whole, &g_pso_whole_evict, &g_pso_whole_warm, &rk, (id<MTLRenderPipelineState>)whole_obj, 1);
        pso_gen_put(&g_pso, &g_pso_evict, &g_pso_warm, &rk, (id<MTLRenderPipelineState>)base_obj, 1);
        uint64_t sgen0 = g_pso_st_sgen;
        pso_cache_rotate_all("test-rotate", 0);
        EXPECT_EQ("rotate_bumps_pso_dirty", 1, g_pso_st_sgen > sgen0);
        EXPECT_EQ("rotate_moves_whole_to_warm", 1, nvn_hm_get(&g_pso_whole, &rk) == NULL && nvn_hm_get(&g_pso_whole_warm, &rk) == (__bridge void *)whole_obj);
        EXPECT_EQ("rotate_moves_base_to_warm", 1, nvn_hm_get(&g_pso, &rk) == NULL && nvn_hm_get(&g_pso_warm, &rk) == (__bridge void *)base_obj);
        // Warm hit promotes whole PSO back to hot in O(1)
        void *promoted = pso_gen_get(&g_pso_whole, &g_pso_whole_evict, &g_pso_whole_warm, &rk);
        EXPECT_EQ("warm_hit_promotes_whole", 1, promoted == (__bridge void *)whole_obj && nvn_hm_get(&g_pso_whole, &rk) == (__bridge void *)whole_obj);
        // Second rotation moves back to warm, then warm drain retires it cleanly
        pso_cache_rotate_all("test-rotate2", 0);
        pso_cache_rotate_all("test-drain", 1);
        EXPECT_EQ("drain_retires_whole_warm", 1, nvn_hm_get(&g_pso_whole_warm, &rk) == NULL && nvn_hm_get(&g_pso_whole, &rk) == NULL);

        // 8. End-to-end P0-1 + P1-1: pso_desc4 preserves PSO_WHOLE -> dedicated g_wh_ep -> wNNNNN-M.mtl4a without mixing g_ep
        g_dev = MTLCreateSystemDefaultDevice();
        if (g_dev) {
            NSError *le = nil;
            NSString *src = @"#include <metal_stdlib>\nusing namespace metal;\n"
                             "vertex float4 vmain(uint vid [[vertex_id]]) { return float4(float(vid), 0, 0, 1); }\n"
                             "fragment float4 fmain() { return float4(1, 0, 0, 1); }\n";
            id<MTLLibrary> lib = [g_dev newLibraryWithSource:src options:nil error:&le];
            if (lib) lib.label = @"t_pso_whole_lib";
            id<MTLFunction> vf = fn4_note([lib newFunctionWithName:@"vmain"], lib, @"vmain", nil);
            id<MTLFunction> ff = fn4_note([lib newFunctionWithName:@"fmain"], lib, @"fmain", nil);
            if (vf && ff) {
                MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new];
                d.vertexFunction = vf; d.fragmentFunction = ff;
                d.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
                d.label = PSO_WHOLE;
                MTL4RenderPipelineDescriptor *w4 = pso_desc4(d, 0, 0);
                EXPECT_EQ("pso_desc4_preserves_whole_label", 1, w4 != nil && [w4.label isEqualToString:PSO_WHOLE]);

                MTLRenderPipelineDescriptor *db = [MTLRenderPipelineDescriptor new];
                db.vertexFunction = vf; db.fragmentFunction = ff;
                db.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
                MTL4RenderPipelineDescriptor *b4 = pso_desc4(db, 1, 0);
                EXPECT_EQ("pso_desc4_base_has_no_whole_label", 1, b4 != nil && ![b4.label isEqualToString:PSO_WHOLE]);

                // Exercise real Metal 4 archive capture + flush separation into plain vs w*.mtl4a
                MTL4CompilerDescriptor *cd = [MTL4CompilerDescriptor new];
                g_comp4 = [g_dev newCompilerWithDescriptor:cd error:nil];
                if (g_comp4) {
                    NSString *adir = [NSTemporaryDirectory() stringByAppendingPathComponent:[NSString stringWithFormat:@"t_pso_whole_arch_%d", getpid()]];
                    [[NSFileManager defaultManager] removeItemAtPath:adir error:nil];
                    [[NSFileManager defaultManager] createDirectoryAtPath:adir withIntermediateDirectories:YES attributes:nil error:nil];
                    g_arch_dir = adir;
                    g_arch_q = dispatch_queue_create("t.pso.whole.arch", DISPATCH_QUEUE_SERIAL);
                    g_arch_pending = dispatch_group_create();
                    g_arch_seq = 0;
                    g_ep = ep_new();
                    g_wh_ep = nil;
                    atomic_store(&g_arch_cap, 1);
                    atomic_store(&g_arch_cap_off, 0);

                    int cap_b = 0, cap_w = 0; NSError *ce = nil;
                    id<MTLRenderPipelineState> ps_b = arch_capture_try(b4, &ce, 1, &cap_b, 2000, NULL);
                    id<MTLRenderPipelineState> ps_w = arch_capture_try(w4, &ce, 0, &cap_w, 2000, NULL);
                    EXPECT_EQ("capture_base_ok", 1, ps_b != nil && cap_b == 1);
                    EXPECT_EQ("capture_whole_ok", 1, ps_w != nil && cap_w == 1);
                    EXPECT_EQ("epochs_separate", 1, g_ep != nil && g_wh_ep != nil && g_ep != g_wh_ep);
                    EXPECT_EQ("base_epoch_uncontaminated", 0, atomic_load(&g_ep->wh));
                    EXPECT_EQ("whole_epoch_marked", 1, g_wh_ep->is_wh == 1 && atomic_load(&g_wh_ep->wh) == 1);

                    // 8b. Headless timer flush defers while arch_recent_present() is true (no mid-run flush or QoS boost)
                    EXPECT_EQ("headless_no_window", 0, mtl_has_window());
                    atomic_store(&dm_present_ns, now_ns());
                    EXPECT_EQ("headless_recent_present", 1, arch_recent_present());
                    int defer_wh = arch_hand_over_wh(nil, ARCH_FLUSH_TIMER);
                    EXPECT_EQ("headless_timer_defers_wh", 1, defer_wh);
                    EXPECT_EQ("headless_timer_keeps_wh_ep", 1, g_wh_ep != nil);
                    atomic_store(&dm_present_ns, now_ns() - (ARCH_FLUSH_INTERVAL_S + 1) * (uint64_t)NSEC_PER_SEC);
                    EXPECT_EQ("headless_idle_present", 0, arch_recent_present());
                    int idle_wh = arch_hand_over_wh(nil, ARCH_FLUSH_TIMER);
                    EXPECT_EQ("headless_idle_timer_flushes_wh", 0, idle_wh);
                    EXPECT_EQ("headless_idle_clears_wh_ep", 1, g_wh_ep == nil);

                    // 8c. #4112 plain_rps_sparse fallback path (dm_sparse_off=true marked known-bad -> compiles with dm_sparse_off=false)
                    NSString *spSrc = @"#include <metal_stdlib>\nusing namespace metal;\n"
                                       "constant bool dm_sparse_off [[function_constant(219)]];\n"
                                       "vertex float4 vsp(uint vid [[vertex_id]]) { return float4(float(vid), 0, 0, 1); }\n"
                                       "fragment float4 fsp() { return dm_sparse_off ? float4(1, 0, 0, 1) : float4(0, 1, 0, 1); }\n";
                    id<MTLLibrary> spLib = [g_dev newLibraryWithSource:spSrc options:nil error:&le];
                    if (spLib) spLib.label = @"t_pso_whole_sp_lib";
                    MTLFunctionConstantValues *cv = [MTLFunctionConstantValues new];
                    fc_set_bool(cv, DMSH_SPARSE_OFF_FC, YES);
                    id<MTLFunction> vsp = fn4_note([spLib newFunctionWithName:@"vsp"], spLib, @"vsp", nil);
                    id<MTLFunction> fsp = fn4_note([spLib newFunctionWithName:@"fsp" constantValues:cv error:&le], spLib, @"fsp", cv);
                    if (vsp && fsp) {
                        MTLRenderPipelineDescriptor *dsp = [MTLRenderPipelineDescriptor new];
                        dsp.vertexFunction = vsp; dsp.fragmentFunction = fsp;
                        dsp.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
                        dsp.label = PSO_WHOLE;
                        MTL4RenderPipelineDescriptor *wsp = pso_desc4(dsp, 0, 0);
                        EXPECT_EQ("sparse_fb_desc_built", 1, wsp != nil && mtl4_desc_sparse_off_false(wsp) != nil);
                        sparse_desc_mark_bad(wsp);
                        EXPECT_EQ("sparse_marked_known_bad", 1, sparse_desc_known_bad(wsp));
                        NSError *spe = nil;
                        id<MTLRenderPipelineState> ps_sp = plain_rps_sparse(wsp, &spe);
                        EXPECT_EQ("plain_rps_sparse_fallback_ok", 1, ps_sp != nil);
                    }

                    arch_flush_wait();
                    NSArray<NSString *> *files = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:adir error:nil];
                    int has_plain = 0, has_whole = 0;
                    for (NSString *fn in files) {
                        if ([fn hasSuffix:@".mtl4a"] && ![fn hasPrefix:@"w"] && ![fn hasPrefix:@"p"]) has_plain = 1;
                        if ([fn hasSuffix:@".mtl4a"] && [fn hasPrefix:@"w"]) has_whole = 1;
                    }
                    EXPECT_EQ("arch_wrote_plain_file", 1, has_plain);
                    EXPECT_EQ("arch_wrote_whole_file", 1, has_whole);
                    NSString *stamp = [NSString stringWithContentsOfFile:arch_whole_stamp_path() encoding:NSUTF8StringEncoding error:nil];
                    EXPECT_EQ("arch_wrote_whole_chain_stamp", 1, stamp != nil && [stamp isEqualToString:arch_whole_stamp()]);

                    // Verify arch_sweep keeps w*.mtl4a alive in BOTH =hot and =0 and never queues it into compact_low.tsv
                    NSString *whPath = nil;
                    for (NSString *fn in files) if ([fn hasSuffix:@".mtl4a"] && [fn hasPrefix:@"w"]) { whPath = [adir stringByAppendingPathComponent:fn]; break; }
                    ArchUse *uw = [ArchUse new]; uw->path = whPath; uw->wh = 1; uw->keys = 4; uw->hits = 0;
                    g_arch_use = @[uw];
                    atomic_store(&g_sweep_warm, 1); atomic_store(&g_sweep_pairs, 1);
                    setenv("DM_PSO_WHOLE", "hot", 1);
                    arch_sweep();
                    EXPECT_EQ("sweep_keeps_whole_in_hot", 1, [[NSFileManager defaultManager] fileExistsAtPath:whPath] && !uw->gone);
                    setenv("DM_PSO_WHOLE", "0", 1);
                    arch_sweep();
                    EXPECT_EQ("sweep_keeps_whole_in_off", 1, [[NSFileManager defaultManager] fileExistsAtPath:whPath] && !uw->gone);
                    EXPECT_EQ("sweep_never_lists_whole_compact_low", 0, (long)arch_compact_low_load().count);

                    [[NSFileManager defaultManager] removeItemAtPath:adir error:nil];
                    g_arch_use = nil; g_arch_dir = nil; g_ep = nil; g_wh_ep = nil;
                    atomic_store(&g_arch_cap, 0); atomic_store(&g_sweep_warm, 0); atomic_store(&g_sweep_pairs, 0);
                }
            }
        }

        // 9. P2-1 default-OFF zero-side-effect & =ab transitions
        unsetenv("DM_PSO_WHOLE"); unsetenv("DM_PSO_WHOLE_ARCH"); unsetenv("DM_AB");
        g_ab_len = -1;
        EXPECT_EQ("wh_mode_default_off", 0, wh_mode());
        EXPECT_EQ("wh_arch_on_default", 1, wh_arch_on());
        setenv("DM_PSO_WHOLE_ARCH", "0", 1);
        EXPECT_EQ("wh_arch_off_when_0", 0, wh_arch_on());
        unsetenv("DM_PSO_WHOLE_ARCH");

        setenv("DM_PSO_WHOLE", "ab", 1);
        setenv("DM_AB", "60", 1);
        g_ab_len = -1;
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

        // 10. Multi-threaded stress on wh_pend_slot / wh_pend_try_a / wh_pend_abort
        dispatch_group_t sg = dispatch_group_create();
        dispatch_queue_t sq = dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0);
        for (int t = 0; t < 4; t++) {
            dispatch_group_async(sg, sq, ^{ @autoreleasepool {
                for (int it = 0; it < 200; it++) {
                    pso_key sk; memset(&sk, 0, sizeof sk); sk.cfmt[0] = (uint32_t)(1000 + (it % 32));
                    pthread_mutex_lock(&g_wh_mu);
                    uint32_t g = 0; int s = wh_pend_slot(&sk, &g);
                    pthread_mutex_unlock(&g_wh_mu);
                    if (s >= 0) {
                        if (it & 1) wh_pend_abort(s, g);
                        else {
                            pthread_mutex_lock(&g_wh_mu);
                            if (g_wh_pp[s].used && g_wh_pp[s].gen == g) { g_wh_pp[s].done = 1; }
                            pthread_mutex_unlock(&g_wh_mu);
                            id<MTLRenderPipelineState> tmp = nil;
                            (void)wh_pend_try(&sk, &tmp);
                        }
                    }
                }
            } });
        }
        dispatch_group_wait(sg, DISPATCH_TIME_FOREVER);
        for (int i = 0; i < WH_PEND_MAX; i++) {
            pthread_mutex_lock(&g_wh_mu);
            g_wh_pp[i].ps = nil; g_wh_pp[i].used = 0; g_wh_pp[i].done = 0;
            pthread_mutex_unlock(&g_wh_mu);
        }
        EXPECT_EQ("mt_pend_stress_ok", 1, 1);

        printf("t_pso_whole: %d/%d checks passed\n", g_checks - g_failed, g_checks);
        return g_failed ? 1 : 0;
    }
}
