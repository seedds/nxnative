// DM_NVN_ANISO single-level texture handling in the NVN Metal replay layer (nvn_aniso.h, nvn_mtl.m, nvn_refl.m):
// verifies raised vs game-anisotropy sampler states (including border-colour twins), cached treg_t.view_nl / treg_levels,
// argument-block sampler selection across SAMPT, SAMP, border twins, SAMPU (single & array), SAMPI, SAMPA (driver table),
// SAMPH (htab_gpu), and SAMPD, plus a real GPU explicit-gradient LUT-strip pass through both SAMP and SAMPA.
#include "../nvn/nvn_mtl.m"
#include <math.h>
uint64_t g_t0_ns;
int dm_guest_as_contains(uintptr_t address) { (void)address; return 0; }
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, ...) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL (line %d): ", __LINE__); fprintf(stderr, __VA_ARGS__); fprintf(stderr, "\n"); } } while (0)

static NvShader *make_shader(id<MTLLibrary> lib, NSString *name) {
    static uint64_t id_seq = 0x8100000000000000ull;
    NvShader *s = [NvShader new]; s->stage = 5; s->fn = [lib newFunctionWithName:name];
    snprintf(s->key, sizeof s->key, "%016llx_b", (unsigned long long)id_seq++);
    s->ae = [s->fn newArgumentEncoderWithBufferIndex:0]; s->arg_len = s->ae.encodedLength;
    return s;
}

static uint64_t encoded_slot(NvShader *sh, int aid) {
    return ((const uint64_t *)(const void *)sh->ab_cpu)[aid];
}

int main(void) { @autoreleasepool {
    int want_floor = nvn_aniso_env(getenv("DM_NVN_ANISO"));
    mtl_init();

    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct S1 { texture2d<float> t [[id(0)]]; sampler s [[id(1)]]; sampler sw [[id(2)]]; device float *out [[id(3)]]; };\n"
        "struct SA { array<texture2d<float>, 2> t [[id(0)]]; array<sampler, 2> s [[id(2)]]; device float *out [[id(4)]]; };\n"
        "struct SH { constant uint64_t *h [[id(0)]]; };\n"
        // Explicit horizontal gradient at the left edge of a 16-texel LUT tile (x = 4*16 + 1.5, matching dark R~0 pixels next to tile 3's R=1 right edge):
        // aniso=1 reads strictly inside tile 4 (0.0); aniso=16 spreads taps left into tile 3 (1.0) and bleeds bright red (> 0.25)
        "kernel void k_one(constant S1 &a [[buffer(0)]]) {\n"
        "    a.out[0] = a.t.sample(a.s, float2((4.0f * 16.0f + 1.5f) / 256.0f, 0.5f), gradient2d(float2(16.0f / 256.0f, 0.0f), float2(0.0f, 1.0f / 16.0f))).x;\n"
        "}\n"
        "kernel void k_arr(constant SA &a [[buffer(0)]]) {\n"
        "    a.out[0] = a.t[0].sample(a.s[0], float2((4.0f * 16.0f + 1.5f) / 256.0f, 0.5f), gradient2d(float2(16.0f / 256.0f, 0.0f), float2(0.0f, 1.0f / 16.0f))).x;\n"
        "    a.out[1] = a.t[1].sample(a.s[1], float2((4.0f * 16.0f + 1.5f) / 256.0f, 0.5f), gradient2d(float2(16.0f / 256.0f, 0.0f), float2(0.0f, 1.0f / 16.0f))).x;\n"
        "}\n"
        "kernel void k_ctrl(texture2d<float> t [[texture(0)]], sampler s [[sampler(0)]], device float *out [[buffer(0)]]) {\n"
        "    out[0] = t.sample(s, float2((4.0f * 16.0f + 1.5f) / 256.0f, 0.5f), gradient2d(float2(16.0f / 256.0f, 0.0f), float2(0.0f, 1.0f / 16.0f))).x;\n"
        "}\n"
        "kernel void k_htab(constant SH &a [[buffer(0)]]) { (void)a.h; }\n"
        options:nil error:&err];
    CHECK(lib != nil, "synthetic Metal shaders compile: %s", err ? err.localizedDescription.UTF8String : "");
    if (!lib) return 1;

    // 1. Samplers: 257 = UE4-style linear clamp with mips (aniso 1); 258 = same with custom border colour 0.5 (border twin)
    samp_par sp = {.minf = 5, .magf = 1, .ws = 0, .wt = 0, .wr = 0, .lod_min = 0, .lod_max = 15, .aniso = 1};
    mtl_reg_samp(257, &sp);
    samp_par sp_b = sp; sp_b.ws = sp_b.wt = sp_b.wr = 5;
    memcpy(sp_b.border, (float[4]){0.5f, 0.5f, 0.5f, 0.5f}, 16);
    mtl_reg_samp(258, &sp_b);

    os_unfair_lock_lock(&g_rmu);
    id<MTLSamplerState> s257 = samp_by_id(257);
    id<MTLSamplerState> s258 = samp_by_id(258);
    CHECK(s257 != nil && s258 != nil, "samplers created");
    uint64_t r257 = g_srid[257], r257_g = g_srid_g[257];
    uint64_t r258 = g_srid[258], r258_g = g_srid_g[258], r258_w = g_srid_w[258], r258_wg = g_srid_wg[258];
    if (want_floor > 1) {
        CHECK(g_sview_g[257] != NULL && r257_g != 0 && r257_g != r257, "raised sampler keeps distinct game-anisotropy state");
        CHECK(g_sview_w[257] == NULL && g_sview_wg[257] == NULL, "native-border sampler has no border twins");
        CHECK(g_sview_g[258] != NULL && g_sview_w[258] != NULL && g_sview_wg[258] != NULL, "raised custom-border sampler keeps all four states");
        CHECK(r258_g != r258 && r258_wg != r258_w && r258_wg != r258_g, "border twin game-anisotropy state is distinct");
    } else {
        CHECK(g_sview_g[257] == NULL && r257_g == 0, "DM_NVN_ANISO=0 creates no game-anisotropy twin");
        CHECK(g_sview_g[258] == NULL && g_sview_wg[258] == NULL && g_sview_w[258] != NULL, "DM_NVN_ANISO=0 keeps only border twin");
    }
    os_unfair_lock_unlock(&g_rmu);

    // 2. Textures: 101 = 256x16 1-level LUT strip; 102 = 256x16 mipmapped (5 levels); 103 = 1-level view of 102
    tex_t t1 = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 99801};
    t1.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 256, .height = 16, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&t1.d, &t1.L);
    mtl_tex_init(&t1);
    mtl_reg_tex(101, &t1, NULL);

    tex_t tm = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 99802, .off = 0x100000};
    tm.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 256, .height = 16, .depth = 1, .levels = 5, .samples = 1};
    nvn_tex_layout(&tm.d, &tm.L);
    mtl_tex_init(&tm);
    mtl_reg_tex(102, &tm, NULL);

    view_t v1 = {.set_levels = 1, .base_level = 0, .nlevels = 1};
    mtl_reg_tex(103, &tm, &v1);

    // Check treg_levels BEFORE tex_by_id (descriptor fallback) and AFTER tex_by_id (cached view_nl)
    os_unfair_lock_lock(&g_rmu);
    CHECK(treg_levels(101) == 1 && treg_levels(102) == 5 && treg_levels(103) == 1 && treg_levels(999) == 0,
          "treg_levels descriptor fallback before view creation (%u %u %u %u)", treg_levels(101), treg_levels(102), treg_levels(103), treg_levels(999));
    id<MTLTexture> mt1 = tex_by_id(101), mtm = tex_by_id(102), mtv = tex_by_id(103);
    CHECK(mt1 && mtm && mtv, "textures created");
    CHECK(g_treg[101].view_nl == 1 && g_treg[102].view_nl == 5 && g_treg[103].view_nl == 1, "view_nl cached on treg_t");
    CHECK(treg_levels(101) == 1 && treg_levels(102) == 5 && treg_levels(103) == 1, "treg_levels uses cached view_nl");
    os_unfair_lock_unlock(&g_rmu);

    // Populate the 256x16 1-level LUT strip: tile 4 (x in [64, 79]) = 0, all other tiles = 255
    id<MTLBuffer> stage = [g_dev newBufferWithLength:256 * 16 * 4 options:MTLResourceStorageModeShared];
    uint8_t *strip = (uint8_t *)stage.contents;
    for (int y = 0; y < 16; y++) for (int x = 0; x < 256; x++) {
        int tile = x / 16; uint8_t v = tile == 4 ? 0 : 255;
        uint8_t *p = &strip[(y * 256 + x) * 4]; p[0] = v; p[1] = 0; p[2] = 0; p[3] = 255;
    }
    id<MTLCommandBuffer> ucb = q_cb(); id<MTLBlitCommandEncoder> ube = [ucb blitCommandEncoder];
    [ube copyFromBuffer:stage sourceOffset:0 sourceBytesPerRow:256 * 4 sourceBytesPerImage:256 * 16 * 4 sourceSize:MTLSizeMake(256, 16, 1) toTexture:mt1 destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)];
    [ube copyFromBuffer:stage sourceOffset:0 sourceBytesPerRow:256 * 4 sourceBytesPerImage:256 * 16 * 4 sourceSize:MTLSizeMake(256, 16, 1) toTexture:mtm destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)];
    [ube endEncoding]; [ucb commit]; [ucb waitUntilCompleted];

    // Guest memory pool for UBO handles and GPU output buffer
    uint8_t *mem = NULL; if (posix_memalign((void **)&mem, getpagesize(), 16384)) return 1;
    memset(mem, 0, 16384); mtl_pool_add(mem, 16384);
    uint32_t *ubo = (uint32_t *)mem;
    float *out_samp = (float *)(mem + 4096), *out_sampa = (float *)(mem + 4160);
    uint64_t h1_257 = (uint64_t)101 | ((uint64_t)257 << 20);
    uint64_t hm_257 = (uint64_t)102 | ((uint64_t)257 << 20);
    uint64_t hv_257 = (uint64_t)103 | ((uint64_t)257 << 20);
    uint64_t h1_258 = (uint64_t)101 | ((uint64_t)258 << 20);
    uint64_t hm_258 = (uint64_t)102 | ((uint64_t)258 << 20);

    uint64_t exp_1 = want_floor > 1 ? r257_g : r257;
    uint64_t exp_m = r257;
    uint64_t exp_b1 = want_floor > 1 ? r258_g : r258, exp_bw1 = want_floor > 1 ? r258_wg : r258_w;
    uint64_t exp_bm = r258, exp_bwm = r258_w;

    mtl_sub_begin(); state_reset();
    id<MTL4ComputeCommandEncoder> en = enc_c_begin();

    // 3. SAMPT (combined handle): 1-level, mipmapped, and 1-level view of mipmapped
    NvShader *sh_sampt = make_shader(lib, @"k_one");
    sh_sampt->rf.nb = 3;
    sh_sampt->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = 0, .aid = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    sh_sampt->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SAMPT, .reg = 0, .aid = 1};
    sh_sampt->rf.b[2] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 3};
    S.ssbo[5][0] = (p_bind_buf){.stage = 5, .index = 0, .addr = (uint64_t)(uintptr_t)out_samp, .size = 64};

    S.tex[5][0] = h1_257; args_dirty(5); encode_args((id<MTLCommandEncoder>)en, sh_sampt, 5, 0);
    CHECK(encoded_slot(sh_sampt, 1) == exp_1, "SAMPT 1-level texture uses game sampler");
    S.tex[5][0] = hm_257; args_dirty(5); encode_args((id<MTLCommandEncoder>)en, sh_sampt, 5, 0);
    CHECK(encoded_slot(sh_sampt, 1) == exp_m, "SAMPT mipmapped texture keeps raised sampler");
    S.tex[5][0] = hv_257; args_dirty(5); encode_args((id<MTLCommandEncoder>)en, sh_sampt, 5, 0);
    CHECK(encoded_slot(sh_sampt, 1) == exp_1, "SAMPT 1-level view of mipmapped texture uses game sampler");

    // 4. SAMP + border twin (via ptex): primary and border twin must agree on anisotropy
    NvShader *sh_samp = make_shader(lib, @"k_one");
    sh_samp->rf.nb = 4;
    sh_samp->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = NVN_SEPTEX_SLOT0 + 0, .aid = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    sh_samp->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SAMP, .reg = 0, .aid = 1, .ptex = 1};
    sh_samp->rf.b[2] = (nvn_rbind){.kind = NVN_RB_SAMP, .reg = 0, .aid = 2, .bw = 1, .ptex = 1};
    sh_samp->rf.b[3] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 3};

    S.tex[5][NVN_SEPTEX_SLOT0 + 0] = 101; S.samp[5][0] = (uint64_t)258 << 20; args_dirty(5);
    encode_args((id<MTLCommandEncoder>)en, sh_samp, 5, 0);
    CHECK(encoded_slot(sh_samp, 1) == exp_b1 && encoded_slot(sh_samp, 2) == exp_bw1, "SAMP + border twin on 1-level both take game anisotropy");
    S.tex[5][NVN_SEPTEX_SLOT0 + 0] = 102; args_dirty(5);
    encode_args((id<MTLCommandEncoder>)en, sh_samp, 5, 0);
    CHECK(encoded_slot(sh_samp, 1) == exp_bm && encoded_slot(sh_samp, 2) == exp_bwm, "SAMP + border twin on mipmapped both take raised anisotropy");

    // Also run GPU compute pass on SAMP with sampler 257 and 1-level LUT strip
    id<MTLComputePipelineState> p_one = [g_dev newComputePipelineStateWithFunction:sh_samp->fn error:&err];
    CHECK(p_one != nil, "k_one pipeline builds");
    S.tex[5][NVN_SEPTEX_SLOT0 + 0] = 101; S.samp[5][0] = (uint64_t)257 << 20; args_dirty(5);
    encode_args((id<MTLCommandEncoder>)en, sh_samp, 5, 0);
    CHECK(encoded_slot(sh_samp, 1) == exp_1, "SAMP 1-level LUT uses game sampler");
    enc_c_pso(en, p_one); enc_c_dispatch(en, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));

    // 5. SAMPI (constant sampler ID paired with TEX)
    NvShader *sh_sampi = make_shader(lib, @"k_one");
    sh_sampi->rf.nb = 3;
    sh_sampi->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = NVN_SEPTEX_SLOT0 + 0, .aid = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    sh_sampi->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SAMPI, .reg = 257, .aid = 1, .ptex = 1};
    sh_sampi->rf.b[2] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 3};
    S.tex[5][NVN_SEPTEX_SLOT0 + 0] = 101; args_dirty(5); encode_args((id<MTLCommandEncoder>)en, sh_sampi, 5, 0);
    CHECK(encoded_slot(sh_sampi, 1) == exp_1, "SAMPI 1-level texture uses game sampler");
    S.tex[5][NVN_SEPTEX_SLOT0 + 0] = 102; args_dirty(5); encode_args((id<MTLCommandEncoder>)en, sh_sampi, 5, 0);
    CHECK(encoded_slot(sh_sampi, 1) == exp_m, "SAMPI mipmapped texture keeps raised sampler");

    // 6. SAMPU single & array (UBO handles)
    ubo[0] = (uint32_t)h1_257; ubo[2] = (uint32_t)hm_257;
    S.ubo[5][0] = (p_bind_buf){.stage = 5, .index = 0, .addr = (uint64_t)(uintptr_t)ubo, .size = 64};
    NvShader *sh_sampu1 = make_shader(lib, @"k_one");
    sh_sampu1->rf.nb = 3; sh_sampu1->rf.bindless = 1;
    sh_sampu1->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEXU, .reg = 0, .off = 0, .aid = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    sh_sampu1->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SAMPU, .reg = 0, .off = 0, .aid = 1, .ptex = 1};
    sh_sampu1->rf.b[2] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 3};
    args_dirty(5); encode_args((id<MTLCommandEncoder>)en, sh_sampu1, 5, 0);
    CHECK(encoded_slot(sh_sampu1, 1) == exp_1, "SAMPU single 1-level texture uses game sampler");
    ubo[0] = (uint32_t)hm_257; args_dirty(5); encode_args((id<MTLCommandEncoder>)en, sh_sampu1, 5, 0);
    CHECK(encoded_slot(sh_sampu1, 1) == exp_m, "SAMPU single mipmapped texture keeps raised sampler");

    ubo[0] = (uint32_t)h1_257; ubo[2] = (uint32_t)hm_257;
    NvShader *sh_sampua = make_shader(lib, @"k_arr");
    sh_sampua->rf.nb = 3; sh_sampua->rf.bindless = 1;
    sh_sampua->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEXU, .reg = 0, .off = 0, .n = 2, .aid = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    sh_sampua->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SAMPU, .reg = 0, .off = 0, .n = 2, .aid = 2, .ptex = 1};
    sh_sampua->rf.b[2] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 4};
    args_dirty(5); encode_args((id<MTLCommandEncoder>)en, sh_sampua, 5, 0);
    CHECK(encoded_slot(sh_sampua, 2) == exp_1 && encoded_slot(sh_sampua, 3) == exp_m, "SAMPU array distinguishes 1-level vs mipmapped elements");

    // 7. SAMPA (driver-table c2 array with separate sampler word soff) + GPU compute pass!
    S.tex[5][NVN_SEPTEX_SLOT0 + 0] = 101;
    S.tex[5][NVN_SEPTEX_SLOT0 + 1] = 102;
    S.samp[5][0] = (uint64_t)257 << 20;
    S.ssbo[5][0] = (p_bind_buf){.stage = 5, .index = 0, .addr = (uint64_t)(uintptr_t)out_sampa, .size = 64};
    NvShader *sh_sampa = make_shader(lib, @"k_arr");
    sh_sampa->rf.nb = 3;
    sh_sampa->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEXA, .off = DMSH_C2_SEPTEX, .soff = DMSH_C2_SAMP, .n = 2, .aid = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    sh_sampa->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SAMPA, .off = DMSH_C2_SEPTEX, .soff = DMSH_C2_SAMP, .n = 2, .aid = 2};
    sh_sampa->rf.b[2] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 4};
    id<MTLComputePipelineState> p_arr = [g_dev newComputePipelineStateWithFunction:sh_sampa->fn error:&err];
    CHECK(p_arr != nil, "k_arr pipeline builds");
    args_dirty(5); encode_args((id<MTLCommandEncoder>)en, sh_sampa, 5, 0);
    CHECK(encoded_slot(sh_sampa, 2) == exp_1 && encoded_slot(sh_sampa, 3) == exp_m, "SAMPA driver-table array distinguishes 1-level vs mipmapped elements");
    enc_c_pso(en, p_arr); enc_c_dispatch(en, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));

    // 8. SAMPH (htab_gpu UBO handle table)
    os_unfair_lock_lock(&g_rmu);
    nvn_rbind hb = {.kind = NVN_RB_SAMPH, .reg = 0, .off = 0};
    __unsafe_unretained id<MTLBuffer> hbuf = nil;
    (void)htab_gpu(5, &hb, &hbuf);
    CHECK(hbuf != nil && g_htab_last && g_htab_last->n == 2, "SAMPH handle table built");
    if (g_htab_last && g_htab_last->n >= 2)
        CHECK(g_htab_last->elems[0] == exp_1 && g_htab_last->elems[1] == exp_m, "SAMPH handle table distinguishes 1-level vs mipmapped elements");
    os_unfair_lock_unlock(&g_rmu);

    // 9. SAMPD (dynamic handle array): combined handle in slot 0 vs separate sampler in slot 1
    S.samp[5][0] = 0; S.tex[5][0] = h1_257;
    S.samp[5][1] = (uint64_t)257 << 20; S.tex[5][1] = h1_257;
    NvShader *sh_sampd = make_shader(lib, @"k_arr");
    sh_sampd->rf.nb = 2; sh_sampd->rf.dyn = 1;
    sh_sampd->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SAMPD, .n = 2, .aid = 2};
    sh_sampd->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 4};
    args_dirty(5); encode_args((id<MTLCommandEncoder>)en, sh_sampd, 5, 0);
    CHECK(encoded_slot(sh_sampd, 2) == exp_1 && encoded_slot(sh_sampd, 3) == exp_m, "SAMPD combined slot uses game sampler; separate sampler slot keeps raised");

    enc_c_end(en);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "replay submission completed"); mtl_drain();

    // 10. Verify GPU LUT-strip outputs + positive control directly binding raised 16x sampler
    CHECK(fabsf(out_samp[0]) < 1e-4f, "GPU SAMP 1-level LUT strip stays clean (got %g)", out_samp[0]);
    CHECK(fabsf(out_sampa[0]) < 1e-4f, "GPU SAMPA driver-table 1-level LUT strip stays clean (got %g)", out_sampa[0]);

    if (want_floor > 1) {
        id<MTLFunction> fctrl = [lib newFunctionWithName:@"k_ctrl"];
        id<MTLComputePipelineState> pctrl = [g_dev newComputePipelineStateWithFunction:fctrl error:&err];
        id<MTLBuffer> obuf = [g_dev newBufferWithLength:16 options:MTLResourceStorageModeShared];
        id<MTLCommandBuffer> cb = q_cb(); id<MTLComputeCommandEncoder> ce = [cb computeCommandEncoder];
        [ce setComputePipelineState:pctrl]; [ce setTexture:mt1 atIndex:0]; [ce setSamplerState:s257 atIndex:0]; [ce setBuffer:obuf offset:0 atIndex:0];
        [ce dispatchThreads:MTLSizeMake(1, 1, 1) threadsPerThreadgroup:MTLSizeMake(1, 1, 1)]; [ce endEncoding];
        [cb commit]; [cb waitUntilCompleted];
        float ctrl = *(const float *)obuf.contents;
        CHECK(ctrl > 0.25f, "positive control: raised 16x sampler bleeds across 1-level LUT tiles (got %g)", ctrl);
    }

    // 11. Re-registration of sampler 258 clears all four cached sampler states
    mtl_reg_samp(258, &sp);
    os_unfair_lock_lock(&g_rmu);
    CHECK(!g_sview[258] && !g_sview_w[258] && !g_sview_g[258] && !g_sview_wg[258], "re-registration releases all four sampler states");
    os_unfair_lock_unlock(&g_rmu);

    // Unused-variable silencer for border handle constants
    (void)h1_258; (void)hm_258;
    printf("t_aniso_replay (DM_NVN_ANISO=%d): %d checks, %d failed\n", want_floor, checks, failed);
    return failed != 0;
} }
