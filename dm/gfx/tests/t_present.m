// Standalone CPU-only unit test for Layer 4 nvn_present.m (linked with Layer 0..3 modules
// only — no nvn_mtl.m, no hle_nvn.c, no Metal GPU).
// Verifies zero reverse link-time dependencies on nvn_mtl.m, downward runtime hook dispatch,
// testable system op hooks, HDR mode/route/headroom rules, viewport/letterbox/shape math,
// raw pixel format mapping, present history & link pacing/rate queries, and snapshot/suspend flags.
#import "../nvn/nvn_present.h"
#include "../nvn/host_msl.h"
#include "../../host/dm.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

// Minimal host / crash / hle_nvn stubs for standalone linking without hle_nvn.c or nvn_mtl.m.
module_t *g_mod;
int g_nmod;
module_t *module_of(const void *p) { (void)p; return NULL; }
int dm_guest_file_active(void) { return 0; }
int dm_sdk_ounce(void) { return 0; }
_Atomic uint64_t g_nvn_vp_gen;
_Atomic uint64_t dm_present_ns;
__thread _Atomic int dm_host_work;
static uint64_t g_stub_now = 10000000000ull;
uint64_t now_ns(void) { return g_stub_now; }
static void *g_stub_layer;
void *front_metal_layer(void) { return g_stub_layer; }
void nvn_ctl_lens(const void *control, uint32_t *nctl, uint32_t *ncode) { (void)control; if (nctl) *nctl = 0; if (ncode) *ncode = 0; }
int nvn_flushed(const void *p, uint64_t n) { (void)p; (void)n; return 0; }
int nvn_sparse_alias(uint64_t lo, uint64_t hi) { (void)lo; (void)hi; return 0; }
int nvn_sparse_read_alias(uint64_t lo, uint64_t hi) { (void)lo; (void)hi; return 0; }
int nvn_sparse_pool(const void *pool) { (void)pool; return 0; }
uint64_t nvn_sparse_gen(void) { return 0; }
uint64_t nvn_sparse_shadow_gen(void) { return 0; }
int nvn_sparse_shadow_since(const void *pool, uint64_t a, uint64_t n, uint64_t stamp) { (void)pool; (void)a; (void)n; (void)stamp; return 0; }
int nvn_sparse_pages(const void *pool, uint64_t a, uint64_t n, const uint8_t **out) { (void)pool; (void)a; (void)n; (void)out; return 0; }
int nvn_sparse_dirty_info(const void *pool, uint64_t a, uint64_t n, uint64_t gen, uint64_t stamp, uint32_t out[5]) { (void)pool; (void)a; (void)n; (void)gen; (void)stamp; (void)out; return 0; }
int nvn_sparse_mapped(const void *pool, uint64_t a, uint64_t n) { (void)pool; (void)a; (void)n; return 0; }
uint64_t nvn_sparse_copy(const void *pool, void *dst, uint64_t a, uint64_t n) { (void)pool; (void)dst; (void)a; (void)n; return 0; }
int nvn_sparse_tile_state(const void *pool, uint64_t a, uint64_t n, uint64_t gen, uint64_t stamp) { (void)pool; (void)a; (void)n; (void)gen; (void)stamp; return 0; }
const uint8_t *nvn_sparse_tile_phys(const void *pool, uint64_t a) { (void)pool; (void)a; return NULL; }
uint64_t nvn_sparse_log_seq(const void *pool) { (void)pool; return 0; }
int nvn_sparse_log_read(const void *pool, uint64_t *seq, uint64_t (*out)[2], int max) { (void)pool; (void)seq; (void)out; (void)max; return 0; }
void nvn_sparse_protect_tile(const void *pool, uint64_t a, uint64_t n) { (void)pool; (void)a; (void)n; }
const void *host_msl_bytes(const char *name, size_t *out_len) { (void)name; if (out_len) *out_len = 0; return NULL; }
id<MTLLibrary> host_msl_lib(id<MTLDevice> dev, id<MTL4Compiler> compiler, const char *name, NSError **out_error) { (void)dev; (void)compiler; (void)name; if (out_error) *out_error = nil; return nil; }

static int checks, failed;
#define CHECK(label, cond) do { checks++; if (!(cond)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)

static int g_stub_fps = 60;
static int stub_game_fps(void) { return g_stub_fps; }
static int stub_clock_gettime(clockid_t clock, struct timespec *t) {
    (void)clock;
    t->tv_sec = (time_t)(g_stub_now / 1000000000ull);
    t->tv_nsec = (long)(g_stub_now % 1000000000ull);
    return 0;
}
static double stub_media_time(void) { return g_stub_now / 1e9; }

static int g_bootprof_calls;
static uint64_t g_bootprof_last_n;
static void stub_bootprof(uint64_t n) { g_bootprof_calls++; g_bootprof_last_n = n; }
static int g_rec_note_calls;
static uint64_t g_rec_note_last;
static void stub_rec_note(_Atomic uint64_t *slot, uint64_t target) { (void)slot; g_rec_note_calls++; g_rec_note_last = target; }

int main(void) { @autoreleasepool {
    // 1. Runtime hooks & sys_ops dispatch.
    nvn_present_set_runtime_hooks(&(nvn_present_hooks){
        .bootprof_log = stub_bootprof,
        .rec_note_wait = stub_rec_note,
    });
    nvn_present_set_sys_ops(&(nvn_present_sys_ops){
        .clock_gettime_fn = stub_clock_gettime,
        .media_time_fn = stub_media_time,
        .game_fps_fn = stub_game_fps,
    });

    CHECK("mtl_fps_target honors sys_ops.game_fps_fn (60/30/40/120/fallback)",
          (g_stub_fps = 60, mtl_fps_target() == 60) &&
          (g_stub_fps = 30, mtl_fps_target() == 30) &&
          (g_stub_fps = 40, mtl_fps_target() == 40) &&
          (g_stub_fps = 120, mtl_fps_target() == 120) &&
          (g_stub_fps = 45, mtl_fps_target() == 60));

    snap_commit_wait(42);
    CHECK("snap_commit_wait dispatches rec_note_wait hook", g_rec_note_calls == 1 && g_rec_note_last == 42);
    snap_commit_wait(0);
    CHECK("snap_commit_wait skips zero fence", g_rec_note_calls == 1);

    // present_now(nil) runs bootprof hook and returns 0 safely without a window or GPU.
    int ret = present_now(nil, 77, 1.0 / 60.0, 1, 1, NULL, 0, 0, nil, 0, 0, 0, 0, NULL);
    CHECK("present_now(nil) invokes bootprof hook and advances present count",
          ret == 0 && g_bootprof_calls == 1 && g_bootprof_last_n == 1 && mtl_present_count() == 1 && g_present_ser == 77);
    t_present_vi = -1;
    t_present_origin_ll = 0;

    // 2. Window & link state queries.
    CHECK("mtl_has_window reflects front_metal_layer()", !mtl_has_window());
    int dummy_layer = 1;
    g_stub_layer = &dummy_layer;
    CHECK("mtl_has_window becomes 1 when front_metal_layer() is non-NULL", mtl_has_window() == 1);
    g_stub_layer = NULL;

    mtl_link_mode_set(2);
    CHECK("mtl_link_mode_set updates g_dm_present_link", g_dm_present_link == 2);
    g_link_mode = 1; CHECK("mtl_link_rate returns 60 for mode 1", mtl_link_rate() == 60);
    g_link_mode = 2; CHECK("mtl_link_rate returns 120 for mode 2", mtl_link_rate() == 120);
    g_link_mode = 3; CHECK("mtl_link_rate returns 30 for mode 3", mtl_link_rate() == 30);
    CHECK("mtl_link_active is 0 when g_link is nil", !mtl_link_active());
    CHECK("mtl_link_ready_ticks returns 1 when link inactive", mtl_link_ready_ticks(2) == 1);

    // 3. HDR mode rules, EDR headroom, and route selection.
    CHECK("mtl_hdr_mode_shown maps Game HDR -> BT.2446 for non-native games",
          mtl_hdr_mode_shown(0, 0) == 0 && mtl_hdr_mode_shown(1, 0) == 1 &&
          mtl_hdr_mode_shown(2, 0) == 1 && mtl_hdr_mode_shown(2, 1) == 2 &&
          mtl_hdr_mode_shown(99, 1) == 0);
    CHECK("mtl_hdr_mode_allowed requires EDR screen and native game for mode 2",
          mtl_hdr_mode_allowed(0, 0, 0) == 1 &&
          mtl_hdr_mode_allowed(1, 0, 0) == 0 &&
          mtl_hdr_mode_allowed(1, 0, 1) == 1 &&
          mtl_hdr_mode_allowed(2, 0, 1) == 0 &&
          mtl_hdr_mode_allowed(2, 1, 1) == 1);
    CHECK("mtl_hdr_mode_next cycles allowed modes and stays put without EDR",
          mtl_hdr_mode_next(1, 1, 0) == 1 &&
          mtl_hdr_mode_next(0, 0, 1) == 1 &&
          mtl_hdr_mode_next(1, 0, 1) == 0 &&
          mtl_hdr_mode_next(1, 1, 1) == 2 &&
          mtl_hdr_mode_next(2, 1, 1) == 0);

    mtl_hdr_set_requested(2);
    CHECK("mtl_hdr_requested reads atomic override", mtl_hdr_requested() == 2);
    mtl_present_edr(4.0f, 3.0f);
    uint16_t peak = 0;
    int vi_hdr = mtl_hdr_vi(&peak);
    CHECK("mtl_hdr_vi reports HDR and peak nits for DM_HDR=2 on EDR screen", vi_hdr == 1 && peak > 500 && peak <= 10000);
    CHECK("mtl_hdr_vi_answer caches last vi answer", mtl_hdr_vi_answer() == 1);
    CHECK("present_route picks PQ routes for 10-bit window when vi HDR is active",
          present_route(MTLPixelFormatRGB10A2Unorm, MTLPixelFormatRGBA16Float) == ROUTE_PQ_LINEAR &&
          present_route(MTLPixelFormatRGB10A2Unorm, MTLPixelFormatBGRA8Unorm) == ROUTE_PQ_SDR &&
          present_route(MTLPixelFormatRGBA8Unorm, MTLPixelFormatRGBA16Float) == ROUTE_ITM &&
          present_route(MTLPixelFormatRGBA8Unorm, MTLPixelFormatBGRA8Unorm) == ROUTE_COPY);
    mtl_hdr_set_requested(0);
    vi_hdr = mtl_hdr_vi(&peak);
    CHECK("mtl_hdr_vi reports SDR and peak 0 when DM_HDR=0", vi_hdr == 0 && peak == 0 && mtl_hdr_vi_answer() == 0);

    // 4. Pixel format, viewport letterboxing, layer shape, and MetalFX size predicate.
    CHECK("present_raw_pf strips sRGB only for 8-bit sRGB formats",
          present_raw_pf(MTLPixelFormatRGBA8Unorm_sRGB) == MTLPixelFormatRGBA8Unorm &&
          present_raw_pf(MTLPixelFormatBGRA8Unorm_sRGB) == MTLPixelFormatBGRA8Unorm &&
          present_raw_pf(MTLPixelFormatRGBA8Unorm) == MTLPixelFormatInvalid);
    double sw = 0, sh = 0;
    present_shape(&sw, &sh);
    CHECK("present_shape defaults to 1920x1080", sw == 1920 && sh == 1080);
    mtl_present_layer(1600, 1200);
    present_shape(&sw, &sh);
    CHECK("mtl_present_layer updates present_shape", sw == 1600 && sh == 1200);
    mtl_present_layer(0, 0);

    MTLViewport vp_fit = present_viewport(1920, 1080, 2868, 1320);
    CHECK("present_viewport pillarboxes 16:9 inside 19.5:9 canvas",
          vp_fit.originY == 0 && vp_fit.height == 1320 && vp_fit.originX > 0 && vp_fit.width < 2868);
    MTLViewport vp_near = present_viewport(1952, 900, 2868, 1320);
    CHECK("present_viewport fills canvas when aspect differs < 1%",
          vp_near.originX == 0 && vp_near.originY == 0 && vp_near.width == 2868 && vp_near.height == 1320);
    CHECK("fx_wanted triggers only when viewport strictly upscales",
          fx_wanted((MTLViewport){0, 0, 1920, 1080, 0, 1}, 1280, 720) == 1 &&
          fx_wanted((MTLViewport){0, 0, 1280, 720, 0, 1}, 1280, 720) == 0 &&
          fx_wanted((MTLViewport){0, 0, 960, 540, 0, 1}, 1280, 720) == 0);

    // 5. Present history, progress, suspend/discard flags, and capture cancellation.
    nvn_present_history_put(&g_present_history, 10, 12.5);
    CHECK("mtl_presented_time reads back present history", fabs(mtl_presented_time(10) - 12.5) < 1e-9);
    nvn_queue_history_put(&g_present_history, 10, 2.25);
    double qms = 0;
    CHECK("mtl_present_queue_ms reads back queue latency", mtl_present_queue_ms(10, &qms) == 1 && fabs(qms - 2.25) < 1e-6);

    uint64_t qd = 0, dn = 0;
    mtl_present_progress(&qd, &dn);
    CHECK("mtl_present_progress starts at 0/0", qd == 0 && dn == 0);
    mtl_set_present_suspended(1);
    CHECK("mtl_set_present_suspended toggles g_present_suspended", atomic_load(&g_present_suspended) == 1);
    mtl_set_present_suspended(0);
    mtl_present_discard(1);
    CHECK("mtl_present_discard toggles g_present_discard", atomic_load(&g_present_discard) == 1);
    mtl_present_discard(0);

    // Clean reset of hooks & sys_ops.
    nvn_present_set_sys_ops(NULL);
    nvn_present_set_runtime_hooks(NULL);

    printf("t_present: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
