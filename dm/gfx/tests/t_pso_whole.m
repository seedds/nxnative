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

        printf("t_pso_whole: %d/%d checks passed\n", g_checks - g_failed, g_checks);
        return g_failed ? 1 : 0;
    }
}
