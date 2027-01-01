// Standalone CPU-only unit test for Layer 3 nvn_pso.m (linked with Layer 0 nvn_device.m +
// nvn_arch_file.m + nvn_arch_trim.c + nvn_gpuarchiver.m, Layer 1 nvn_owner.m + nvn_mem.m,
// Layer 2 nvn_shader.m + nvn_tex_mtl.m, plus pure helpers — no nvn_mtl.m, no hle_nvn.c, no Metal GPU).
// Verifies zero reverse link-time dependencies on Layer 4, downward runtime hook dispatch,
// testable system op hooks, format/blend/ROP helpers, two-generation pipeline cache rotation,
// prewarm manifest parsing/filtering/budget helpers, and dual-source/MRT validation.
#import "../nvn/nvn_pso.h"
#include "../nvn/host_msl.h"
#include "../../host/dm.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

// Minimal host / crash / hle_nvn stubs for standalone linking without hle_nvn.c or nvn_mtl.m.
module_t *g_mod;
int g_nmod;
module_t *module_of(const void *p) { (void)p; return NULL; }
int dm_guest_file_active(void) { return 0; }
int dm_sdk_ounce(void) { return 0; }
_Atomic uint64_t g_nvn_vp_gen;
_Atomic uint64_t dm_present_ns;
__thread _Atomic int dm_host_work;
uint64_t now_ns(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }
void *front_metal_layer(void) { return NULL; }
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

static uint64_t g_stub_sub = 7;
static int g_quit_calls, g_freeze_calls, g_freeze_last_reason, g_freeze_last_on;
static uint64_t stub_sub_serial(void) { return g_stub_sub; }
static uint64_t stub_mp_count(int level) { return level == 2 ? 3 : level == 1 ? 5 : 0; }
static void stub_bc_stats(uint64_t *draws, uint64_t *skipped_fs) { *draws = 11; *skipped_fs = 2; }
static void stub_gpu_keep_quit(void) { g_quit_calls++; }
static void stub_clock_freeze(int reason, int on) { g_freeze_calls++; g_freeze_last_reason = reason; g_freeze_last_on = on; }

static int g_retired_n;
static void test_retire(id obj) { (void)obj; g_retired_n++; }

int main(void) { @autoreleasepool {
    // 1. Runtime hooks & system ops dispatch.
    nvn_pso_hooks hooks = {
        .sub_serial = stub_sub_serial,
        .mp_count = stub_mp_count,
        .bc_stats = stub_bc_stats,
        .gpu_keep_quit = stub_gpu_keep_quit,
    };
    nvn_pso_set_runtime_hooks(&hooks);
    nvn_pso_sys_ops sys_ops = {
        .clock_freeze_fn = stub_clock_freeze,
    };
    nvn_pso_set_sys_ops(&sys_ops);

    CHECK("pso_predict_due fires once per submission serial", pso_predict_due(1) == 1);
    CHECK("pso_predict_due suppresses repeat in same submission", pso_predict_due(1) == 0);
    g_stub_sub = 8;
    CHECK("pso_predict_due fires again on next submission serial", pso_predict_due(1) == 1);
    CHECK("pso_predict_due skips when fresh=0", pso_predict_due(0) == 0);

    nvn_pso_clock_freeze(4, 1);
    CHECK("nvn_pso_clock_freeze dispatches sys_ops.clock_freeze_fn",
          g_freeze_calls == 1 && g_freeze_last_reason == 4 && g_freeze_last_on == 1);

    char line[1024] = "";
    mtl_pso_line(line, sizeof line);
    CHECK("mtl_pso_line includes bias-clamp stats from downward hook", strstr(line, "bias-clamp draws 11 (skipped active-FS 2") != NULL);

    mtl_warm_stop();
    CHECK("mtl_warm_stop invokes gpu_keep_quit hook and sets g_warm_stop", g_quit_calls == 1 && atomic_load(&g_warm_stop) == 1);
    atomic_store(&g_warm_stop, 0);

    // 2. Vertex format, blend, color mask, and ROP helpers.
    int ib = 0, is = 0;
    CHECK("vattr_bytes computes RGBA8, RGBA32F, RGB10A2, and UI2F widths",
          vattr_bytes(NVN_FORMAT_RGBA8) == 4 && vattr_bytes(NVN_FORMAT_RGBA32F) == 16 &&
          vattr_bytes(0x3D) == 4 && vattr_bytes(0x51) == 1 && vattr_bytes(0xFF) == 0);
    CHECK("vconv_i2f decodes R8_UI2F and rejects RGBA8",
          vconv_i2f(0x51, &ib, &is) == 1 && ib == 8 && is == 0 && vconv_i2f(NVN_FORMAT_RGBA8, &ib, &is) == 0);
    CHECK("vfmt maps RGBA8/RGBA32F/invalid",
          vfmt(NVN_FORMAT_RGBA8) == MTLVertexFormatUChar4Normalized &&
          vfmt(NVN_FORMAT_RGBA32F) == MTLVertexFormatFloat4 &&
          vfmt(0xFF) == MTLVertexFormatInvalid);
    CHECK("vfmt_for_ct reinterprets float4 -> uint4 for uint shader input",
          vfmt_for_ct(MTLVertexFormatFloat4, NVN_CT_UINT, NVN_FORMAT_RGBA32F) == MTLVertexFormatUInt4);
    CHECK("bfac / bop map NVN blend enums to Metal",
          bfac(NVN_BLEND_FUNC_SRC_ALPHA) == MTLBlendFactorSourceAlpha &&
          bfac(NVN_BLEND_FUNC_SRC1_COLOR) == MTLBlendFactorSource1Color &&
          bop(NVN_BLEND_EQUATION_SUB) == MTLBlendOperationSubtract &&
          bop(NVN_BLEND_EQUATION_ADD) == MTLBlendOperationAdd);
    CHECK("blend_zero_src1 folds SRC1 factors and preserves non-SRC1",
          blend_zero_src1(NVN_BLEND_FUNC_SRC1_COLOR) == NVN_BLEND_FUNC_ZERO &&
          blend_zero_src1(NVN_BLEND_FUNC_ONE_MINUS_SRC1_ALPHA) == NVN_BLEND_FUNC_ONE &&
          blend_zero_src1(NVN_BLEND_FUNC_SRC_ALPHA) == NVN_BLEND_FUNC_SRC_ALPHA);
    blend_st bs = { .src_rgb = NVN_BLEND_FUNC_ONE, .dst_rgb = NVN_BLEND_FUNC_ONE_MINUS_SRC1_COLOR, .src_a = NVN_BLEND_FUNC_ONE, .dst_a = NVN_BLEND_FUNC_ZERO };
    CHECK("blend_reads_src1 detects SRC1 factors", blend_reads_src1(bs) == 1);
    blend_st adv = { .adv = NVN_BLEND_ADVANCED_MODE_SRC_OVER };
    blend_st adv_out = adv_blend(adv);
    CHECK("adv_blend converts Porter-Duff SRC_OVER to fixed-function factors",
          adv_out.src_rgb == NVN_BLEND_FUNC_ONE && adv_out.dst_rgb == NVN_BLEND_FUNC_ONE_MINUS_SRC_ALPHA);
    CHECK("mtl_color_write_mask maps RGBA bits and promotes partial RGB9E5Float to All",
          mtl_color_write_mask(MTLPixelFormatRGBA8Unorm, 0x5) == (MTLColorWriteMaskRed | MTLColorWriteMaskBlue) &&
          mtl_color_write_mask(MTLPixelFormatRGB9E5Float, 0x7) == MTLColorWriteMaskAll &&
          mtl_color_write_mask(MTLPixelFormatRGB9E5Float, 0x0) == MTLColorWriteMaskNone);
    CHECK("pf_is_float and pf_int_kind classify float vs uint vs sint",
          pf_is_float(MTLPixelFormatRGBA16Float) && !pf_is_float(MTLPixelFormatRGBA8Unorm) &&
          pf_int_kind(MTLPixelFormatR32Uint) == 1 && pf_int_kind(MTLPixelFormatR32Sint) == 2 && pf_int_kind(MTLPixelFormatRGBA8Unorm) == 0);

    // bz_word_for & rop_word_for.
    uint32_t cfmt[8] = { MTLPixelFormatRGBA16Float, MTLPixelFormatRGBA8Unorm, 0 };
    blend_st bl[8] = {0};
    bl[0].src_rgb = NVN_BLEND_FUNC_SRC_ALPHA;
    bl[0].dst_rgb = NVN_BLEND_FUNC_ONE_MINUS_SRC_ALPHA;
    bl[0].eq_rgb = NVN_BLEND_EQUATION_ADD;
    CHECK("bz_word_for marks SRC_ALPHA float target", bz_word_for(cfmt, NULL, 1u, bl) == 1u);
    g_rop_f16_hw_rtz = 1;
    CHECK("rop_word_for marks unblended RGBA8 target and skips RTZ F16",
          rop_word_for(cfmt, NULL, 1u, bl, 0) == ((uint32_t)DMSH_ROUND_8 << DMSH_BLEND_ROUND_BITS));

    // 3. Dual-source + MRT validation & pso_key_drop_mrt_for_dual.
    MTLRenderPipelineDescriptor *rpd = [MTLRenderPipelineDescriptor new];
    rpd.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
    rpd.colorAttachments[0].blendingEnabled = YES;
    rpd.colorAttachments[0].destinationRGBBlendFactor = MTLBlendFactorOneMinusSource1Color;
    CHECK("pso_desc_has_src1_mrt allows single-RT SRC1", !pso_desc_has_src1_mrt(rpd));
    rpd.colorAttachments[1].pixelFormat = MTLPixelFormatRGBA8Unorm;
    CHECK("pso_desc_has_src1_mrt flags SRC1 combined with MRT", pso_desc_has_src1_mrt(rpd) == 1);

    pso_key dk = {0};
    dk.cfmt[0] = MTLPixelFormatRGBA8Unorm;
    dk.cfmt[1] = MTLPixelFormatRGBA8Unorm;
    dk.blend_en = 1;
    dk.blend[0] = bs;
    pso_key_drop_mrt_for_dual(&dk);
    CHECK("pso_key_drop_mrt_for_dual clears secondary color attachments", dk.cfmt[0] == MTLPixelFormatRGBA8Unorm && dk.cfmt[1] == 0);

    // 4. Two-generation pipeline cache helpers (hot/evict/warm/trimmed).
    nvn_hmap hot = {.klen = sizeof(uint64_t)}, evict = {.klen = sizeof(uint64_t)}, warm = {.klen = sizeof(uint64_t)}, trimmed = {.klen = sizeof(uint64_t)};
    uint64_t k1 = 101, k2 = 202;
    NSString *v1 = @"pinned-pso", *v2 = @"evictable-pso";
    pso_gen_put(&hot, &evict, &warm, &k1, v1, 0);
    pso_gen_put(&hot, &evict, &warm, &k2, v2, 1);
    CHECK("pso_gen_peek sees both inserted keys", pso_gen_peek(&hot, &warm, &k1) != NULL && pso_gen_peek(&hot, &warm, &k2) != NULL);
    uint32_t rot1 = pso_gen_rotate(&hot, &evict, &warm, &trimmed, test_retire, nil);
    CHECK("first rotation moves evictable key to warm without dropping yet",
          rot1 == 0 && nvn_hm_get(&hot, &k1) != NULL && nvn_hm_get(&hot, &k2) == NULL && nvn_hm_get(&warm, &k2) != NULL);
    uint32_t rot2 = pso_gen_rotate(&hot, &evict, &warm, &trimmed, test_retire, nil);
    CHECK("second rotation retires unpromoted warm entry and keeps pinned entry",
          rot2 == 1 && g_retired_n == 1 && nvn_hm_get(&hot, &k1) != NULL && nvn_hm_get(&warm, &k2) == NULL && nvn_hm_get(&trimmed, &k2) != NULL);
    nvn_hm_clear(&hot, (void (*)(void *))CFRelease);
    nvn_hm_clear(&evict, NULL);
    nvn_hm_clear(&warm, (void (*)(void *))CFRelease);
    nvn_hm_clear(&trimmed, NULL);

    // 5. Prewarm budget & pair parser helpers.
    CHECK("warm_mac_avail_bytes subtracts max(footprint, gpu_alloc) with floor 1",
          warm_mac_avail_bytes(1000, 300, 200) == 700 && warm_mac_avail_bytes(1000, 200, 600) == 400 && warm_mac_avail_bytes(1000, 1200, 400) == 1 && warm_mac_avail_bytes(0, 100, 100) == 0);
    CHECK("warm_budget_floor reserves 75% on macOS and >= 384 MiB on iOS",
          warm_budget_floor(4ull << 30, 0) == (3ull << 30) && warm_budget_floor(2ull << 30, 1) >= (384ull << 20));
    NSArray<NSArray<NSString *> *> *pairs = pre_parse(@"# comment\n1111222233334444\t5555666677778888\n1111222233334444\t5555666677778888\n");
    CHECK("pre_parse deduplicates shader pair rows", pairs.count == 1 && [pairs[0][0] isEqualToString:@"1111222233334444"]);
    CHECK("pre_pair_key formats tab-separated key", [pre_pair_key(@"aaaa", @"bbbb") isEqualToString:@"aaaa\tbbbb"]);

    nvn_pso_set_sys_ops(NULL);
    nvn_pso_set_runtime_hooks(NULL);

    printf("t_pso: %d/%d checks passed\n", checks - failed, checks);
    return failed ? 1 : 0;
} }
