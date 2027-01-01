// NVN_TEXTURE_TARGET_RECTANGLE unnormalized-coordinate sampling in the NVN Metal replay layer (nvn_mtl.m):
// verifies lazy per-sampler unnormalized twins (including border twins and reserved pool sampler 0),
// repeat-wrap clamping and NotMipmapped/maxAnisotropy=1 Metal validation compliance, shared sampler IDs
// paired with both 2D (normalized) and RECTANGLE (unnormalized) textures/views in the same pass across
// SAMPT, SAMP, border twins, SAMPI, SAMPU (single & array), SAMPA, SAMPH (htab_gpu), and SAMPD,
// real GPU readback under MTL_DEBUG_LAYER=1, and texture/sampler re-registration invalidation.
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
    static uint64_t id_seq = 0x8200000000000000ull;
    NvShader *s = [NvShader new]; s->stage = 5; s->fn = [lib newFunctionWithName:name];
    snprintf(s->key, sizeof s->key, "%016llx_b", (unsigned long long)id_seq++);
    s->ae = [s->fn newArgumentEncoderWithBufferIndex:0]; s->arg_len = s->ae.encodedLength;
    return s;
}

static uint64_t encoded_slot(NvShader *sh, int aid) {
    return ((const uint64_t *)(const void *)sh->ab_cpu)[aid];
}

int main(void) { @autoreleasepool {
    mtl_init();

    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct S1 { texture2d<float> t [[id(0)]]; sampler s [[id(1)]]; sampler sw [[id(2)]]; device float *out [[id(3)]]; };\n"
        "struct SA { array<texture2d<float>, 2> t [[id(0)]]; array<sampler, 2> s [[id(2)]]; device float *out [[id(4)]]; };\n"
        "struct SH { constant uint64_t *h [[id(0)]]; };\n"
        "struct Wide { array<texture2d<float>, 301> t0; array<sampler, 301> s0; array<texture2d<float>, 301> t1; array<sampler, 301> s1; };\n"
        "kernel void k_wide(constant Wide &a [[buffer(0)]]) { (void)a.s1; }\n"
        // out[0..1]: sample at pixel centre (7.5, 3.5); out[2..3]: sample at normalized (7.5/32, 3.5/16)
        "kernel void k_one(constant S1 &a [[buffer(0)]]) {\n"
        "    float4 u = a.t.sample(a.s, float2(7.5f, 3.5f), level(0.0f));\n"
        "    float4 n = a.t.sample(a.s, float2(7.5f / 32.0f, 3.5f / 16.0f), level(0.0f));\n"
        "    a.out[0] = u.x; a.out[1] = u.y; a.out[2] = n.x; a.out[3] = n.y;\n"
        "}\n"
        // element 0 = RECTANGLE view (unnormalized 12.5, 9.5), element 1 = 2D texture (normalized 12.5/32, 9.5/16)
        "kernel void k_arr(constant SA &a [[buffer(0)]]) {\n"
        "    float4 r0 = a.t[0].sample(a.s[0], float2(12.5f, 9.5f), level(0.0f));\n"
        "    float4 r1 = a.t[1].sample(a.s[1], float2(12.5f / 32.0f, 9.5f / 16.0f), level(0.0f));\n"
        "    a.out[0] = r0.x; a.out[1] = r0.y; a.out[2] = r1.x; a.out[3] = r1.y;\n"
        "}\n"
        "kernel void k_htab(constant SH &a [[buffer(0)]]) { (void)a.h; }\n"
        options:nil error:&err];
    CHECK(lib != nil, "synthetic Metal shaders compile: %s", err ? err.localizedDescription.UTF8String : "");
    if (!lib) return 1;

    // 1. Before any RECTANGLE texture is registered, g_has_rect_tex stays 0 and samplers create no unnormalized twins
    CHECK(atomic_load_explicit(&g_has_rect_tex, memory_order_relaxed) == 0, "g_has_rect_tex starts at 0");
    // 257: repeat wrap + mipmapped + aniso 4 (all illegal on unnormalized Metal samplers unless clamped/stripped)
    samp_par sp = {.minf = 5, .magf = 1, .ws = 1, .wt = 1, .wr = 1, .lod_min = 0, .lod_max = 15, .aniso = 4};
    mtl_reg_samp(257, &sp);
    // 258: custom border colour 0.5 (requires border twin)
    samp_par sp_b = {.minf = 1, .magf = 1, .ws = 5, .wt = 5, .wr = 5, .lod_min = 0, .lod_max = 1000, .aniso = 1};
    memcpy(sp_b.border, (float[4]){0.5f, 0.5f, 0.5f, 0.5f}, 16);
    mtl_reg_samp(258, &sp_b);

    os_unfair_lock_lock(&g_rmu);
    CHECK(samp_by_id(257) != nil && samp_by_id(258) != nil, "normalized samplers created");
    CHECK(g_sview_u[257] == NULL && g_sview_u[258] == NULL && g_sview_wu[258] == NULL,
          "no unnormalized sampler twins created before RECTANGLE use");
    uint64_t r257 = g_srid[257], r258 = g_srid[258], r258_w = g_srid_w[258];
    uint64_t r257_g = g_srid_g[257];
    os_unfair_lock_unlock(&g_rmu);

    // 2. Register 2D texture (101), RECTANGLE view of it (102), and direct RECTANGLE texture (103)
    const int W = 32, H = 16;
    tex_t t2d = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 99901};
    t2d.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA32F, .width = W, .height = H, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&t2d.d, &t2d.L);
    mtl_tex_init(&t2d);
    mtl_reg_tex(101, &t2d, NULL);
    CHECK(atomic_load_explicit(&g_has_rect_tex, memory_order_relaxed) == 0, "plain 2D texture leaves g_has_rect_tex 0");

    view_t vrect = {.set_target = 1, .target = NVN_TEXTURE_TARGET_RECTANGLE};
    mtl_reg_tex(102, &t2d, &vrect);
    CHECK(atomic_load_explicit(&g_has_rect_tex, memory_order_relaxed) == 1, "RECTANGLE view sets g_has_rect_tex");

    tex_t trect = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 99902, .off = 0x100000};
    trect.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_RECTANGLE, .format = NVN_FORMAT_RGBA32F, .width = W, .height = H, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&trect.d, &trect.L);
    mtl_tex_init(&trect);
    mtl_reg_tex(103, &trect, NULL);

    os_unfair_lock_lock(&g_rmu);
    CHECK(!treg_is_rect(101) && treg_is_rect(102) && treg_is_rect(103), "treg_is_rect distinguishes 2D vs RECTANGLE view & direct");
    id<MTLTexture> mt101 = tex_by_id(101), mt102 = tex_by_id(102), mt103 = tex_by_id(103);
    CHECK(mt101 && mt102 && mt103, "2D and RECTANGLE Metal textures created");
    os_unfair_lock_unlock(&g_rmu);

    // Upload unique per-texel coordinates (x + 1, y + 1, 0, 1) to both backing textures
    id<MTLBuffer> stage = [g_dev newBufferWithLength:(size_t)W * H * 16 options:MTLResourceStorageModeShared];
    float *px = (float *)stage.contents;
    for (int y = 0; y < H; y++) for (int x = 0; x < W; x++) {
        float *p = &px[(y * W + x) * 4]; p[0] = (float)(x + 1); p[1] = (float)(y + 1); p[2] = 0.0f; p[3] = 1.0f;
    }
    id<MTLCommandBuffer> ucb = q_cb(); id<MTLBlitCommandEncoder> ube = [ucb blitCommandEncoder];
    [ube copyFromBuffer:stage sourceOffset:0 sourceBytesPerRow:(size_t)W * 16 sourceBytesPerImage:(size_t)W * H * 16 sourceSize:MTLSizeMake(W, H, 1) toTexture:mt101 destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)];
    [ube copyFromBuffer:stage sourceOffset:0 sourceBytesPerRow:(size_t)W * 16 sourceBytesPerImage:(size_t)W * H * 16 sourceSize:MTLSizeMake(W, H, 1) toTexture:mt103 destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)];
    [ube endEncoding]; [ucb commit]; [ucb waitUntilCompleted];

    // Guest memory pool for UBO handles and GPU outputs
    uint8_t *mem = NULL; if (posix_memalign((void **)&mem, getpagesize(), 16384)) return 1;
    memset(mem, 0, 16384); mtl_pool_add(mem, 16384);
    uint32_t *ubo = (uint32_t *)mem;
    float *out_rect_view = (float *)(mem + 4096);
    float *out_2d        = (float *)(mem + 4160);
    float *out_rect_dir  = (float *)(mem + 4224);
    float *out_sampa     = (float *)(mem + 4288);

    uint64_t h2d_257   = (uint64_t)101 | ((uint64_t)257 << 20);
    uint64_t hrv_257   = (uint64_t)102 | ((uint64_t)257 << 20);
    uint64_t hrd_257   = (uint64_t)103 | ((uint64_t)257 << 20);
    uint64_t exp_2d257 = r257_g ? r257_g : r257;

    mtl_sub_begin(); state_reset();
    id<MTL4ComputeCommandEncoder> en = enc_c_begin();

    // 3. SAMPT: same sampler ID 257 paired with RECTANGLE view 102, then 2D texture 101 in the same pass
    NvShader *sh_sampt = make_shader(lib, @"k_one");
    sh_sampt->rf.nb = 3;
    sh_sampt->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = 0, .aid = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    sh_sampt->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SAMPT, .reg = 0, .aid = 1};
    sh_sampt->rf.b[2] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 3};
    id<MTLComputePipelineState> p_one = [g_dev newComputePipelineStateWithFunction:sh_sampt->fn error:&err];
    CHECK(p_one != nil, "k_one pipeline builds");

    S.ssbo[5][0] = (p_bind_buf){.stage = 5, .index = 0, .addr = (uint64_t)(uintptr_t)out_rect_view, .size = 64};
    S.tex[5][0] = hrv_257; args_dirty(5); encode_args((id<MTLCommandEncoder>)en, sh_sampt, 5, 0);
    os_unfair_lock_lock(&g_rmu);
    uint64_t r257_u = g_srid_u[257];
    os_unfair_lock_unlock(&g_rmu);
    CHECK(r257_u != 0 && r257_u != r257 && r257_u != r257_g, "RECTANGLE created distinct unnormalized twin for sid 257");
    CHECK(encoded_slot(sh_sampt, 1) == r257_u, "SAMPT RECTANGLE view uses unnormalized sampler twin");
    enc_c_pso(en, p_one); enc_c_dispatch(en, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));

    // Now switch to 2D texture 101 with the SAME sampler ID 257
    S.ssbo[5][0] = (p_bind_buf){.stage = 5, .index = 0, .addr = (uint64_t)(uintptr_t)out_2d, .size = 64};
    S.tex[5][0] = h2d_257; args_dirty(5); encode_args((id<MTLCommandEncoder>)en, sh_sampt, 5, 0);
    CHECK(encoded_slot(sh_sampt, 1) == exp_2d257, "SAMPT 2D texture keeps normalized sampler with same sid 257");
    enc_c_pso(en, p_one); enc_c_dispatch(en, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));

    // 4. SAMP + border twin (via ptex) on direct RECTANGLE texture 103
    NvShader *sh_samp = make_shader(lib, @"k_one");
    sh_samp->rf.nb = 4;
    sh_samp->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = NVN_SEPTEX_SLOT0 + 0, .aid = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    sh_samp->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SAMP, .reg = 0, .aid = 1, .ptex = 1};
    sh_samp->rf.b[2] = (nvn_rbind){.kind = NVN_RB_SAMP, .reg = 0, .aid = 2, .bw = 1, .ptex = 1};
    sh_samp->rf.b[3] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 3};

    S.ssbo[5][0] = (p_bind_buf){.stage = 5, .index = 0, .addr = (uint64_t)(uintptr_t)out_rect_dir, .size = 64};
    S.tex[5][NVN_SEPTEX_SLOT0 + 0] = 103; S.samp[5][0] = (uint64_t)258 << 20; args_dirty(5);
    encode_args((id<MTLCommandEncoder>)en, sh_samp, 5, 0);
    os_unfair_lock_lock(&g_rmu);
    uint64_t r258_u = g_srid_u[258], r258_wu = g_srid_wu[258];
    os_unfair_lock_unlock(&g_rmu);
    CHECK(r258_u != 0 && r258_wu != 0 && r258_u != r258 && r258_wu != r258_w && r258_u != r258_wu,
          "custom-border sampler creates distinct unnormalized primary and border twins");
    CHECK(encoded_slot(sh_samp, 1) == r258_u && encoded_slot(sh_samp, 2) == r258_wu,
          "SAMP + border twin on direct RECTANGLE both use unnormalized twins");
    enc_c_pso(en, p_one); enc_c_dispatch(en, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));

    // 5. SAMPI: reserved pool sampler 0 (SAMP_POOL_ZERO) and sid 257
    NvShader *sh_sampi0 = make_shader(lib, @"k_one");
    sh_sampi0->rf.nb = 3;
    sh_sampi0->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = NVN_SEPTEX_SLOT0 + 0, .aid = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    sh_sampi0->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SAMPI, .reg = 0, .aid = 1, .ptex = 1};
    sh_sampi0->rf.b[2] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 3};
    S.tex[5][NVN_SEPTEX_SLOT0 + 0] = 102; args_dirty(5); encode_args((id<MTLCommandEncoder>)en, sh_sampi0, 5, 0);
    os_unfair_lock_lock(&g_rmu);
    uint64_t rz = g_samp_zero_rid, rzu = g_samp_zero_u_rid;
    os_unfair_lock_unlock(&g_rmu);
    CHECK(rzu != 0 && rzu != rz, "SAMP_POOL_ZERO has distinct unnormalized twin");
    CHECK(encoded_slot(sh_sampi0, 1) == rzu, "SAMPI reg=0 on RECTANGLE uses unnormalized pool-zero sampler");
    S.tex[5][NVN_SEPTEX_SLOT0 + 0] = 101; args_dirty(5); encode_args((id<MTLCommandEncoder>)en, sh_sampi0, 5, 0);
    CHECK(encoded_slot(sh_sampi0, 1) == rz, "SAMPI reg=0 on 2D uses normalized pool-zero sampler");

    // 6. SAMPU single & array
    ubo[0] = (uint32_t)hrv_257; ubo[2] = (uint32_t)h2d_257;
    S.ubo[5][0] = (p_bind_buf){.stage = 5, .index = 0, .addr = (uint64_t)(uintptr_t)ubo, .size = 64};
    NvShader *sh_sampu1 = make_shader(lib, @"k_one");
    sh_sampu1->rf.nb = 3; sh_sampu1->rf.bindless = 1;
    sh_sampu1->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEXU, .reg = 0, .off = 0, .aid = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    sh_sampu1->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SAMPU, .reg = 0, .off = 0, .aid = 1, .ptex = 1};
    sh_sampu1->rf.b[2] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 3};
    args_dirty(5); encode_args((id<MTLCommandEncoder>)en, sh_sampu1, 5, 0);
    CHECK(encoded_slot(sh_sampu1, 1) == r257_u, "SAMPU single RECTANGLE uses unnormalized twin");

    NvShader *sh_sampua = make_shader(lib, @"k_arr");
    sh_sampua->rf.nb = 3; sh_sampua->rf.bindless = 1;
    sh_sampua->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEXU, .reg = 0, .off = 0, .n = 2, .aid = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    sh_sampua->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SAMPU, .reg = 0, .off = 0, .n = 2, .aid = 2, .ptex = 1};
    sh_sampua->rf.b[2] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 4};
    args_dirty(5); encode_args((id<MTLCommandEncoder>)en, sh_sampua, 5, 0);
    CHECK(encoded_slot(sh_sampua, 2) == r257_u && encoded_slot(sh_sampua, 3) == exp_2d257,
          "SAMPU array distinguishes RECTANGLE vs 2D elements");

    // 7. SAMPA (driver-table c2 array with separate sampler word soff) + GPU compute dispatch
    S.tex[5][NVN_SEPTEX_SLOT0 + 0] = 102;
    S.tex[5][NVN_SEPTEX_SLOT0 + 1] = 101;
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
    CHECK(encoded_slot(sh_sampa, 2) == r257_u && encoded_slot(sh_sampa, 3) == exp_2d257,
          "SAMPA array pairs RECTANGLE with unnormalized twin and 2D with normalized");
    enc_c_pso(en, p_arr); enc_c_dispatch(en, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));

    // Two full c2 pairs exceed the old 768-slot scratch buffer. Each array includes the
    // sampler table itself, where 257 | 258 produces 259 without a binding for that ID.
    S.samp[5][1] = (uint64_t)258 << 20;
    NvShader *wide = make_shader(lib, @"k_wide");
    wide->rf.nb = 4;
    for (int i = 0; i < 4; i++) {
        nvn_rbind *b = &wide->rf.b[i];
        *b = sh_sampa->rf.b[i % 2];
        b->aid = 301 * i; b->n = 301; b->off = 0;
    }
    CHECK(wide->arg_len == 1204 * 8, "Metal layout holds both c2 pairs");
    args_dirty(5); encode_args((id<MTLCommandEncoder>)en, wide, 5, 0);
    CHECK(encoded_slot(wide, 903 + DMSH_C2_SEPTEX / 8) == r257_u, "second c2 sampler array reaches the rectangle twin");
    CHECK(encoded_slot(wide, 903 + DMSH_C2_SAMP / 8 + 1) == dummy_samp_rid() && !g_red_once[12], "unregistered sampler combination stays empty");
    S.samp[5][1] = 0;

    // 8. SAMPH (htab_gpu UBO handle table)
    os_unfair_lock_lock(&g_rmu);
    nvn_rbind hb = {.kind = NVN_RB_SAMPH, .reg = 0, .off = 0};
    __unsafe_unretained id<MTLBuffer> hbuf = nil;
    (void)htab_gpu(5, &hb, &hbuf);
    CHECK(hbuf != nil && g_htab_last && g_htab_last->n == 2, "SAMPH handle table built");
    if (g_htab_last && g_htab_last->n >= 2)
        CHECK(g_htab_last->elems[0] == r257_u && g_htab_last->elems[1] == exp_2d257,
              "SAMPH handle table distinguishes RECTANGLE vs 2D elements");
    os_unfair_lock_unlock(&g_rmu);

    // 9. SAMPD (dynamic handle array)
    S.samp[5][0] = 0; S.tex[5][0] = hrd_257;
    S.samp[5][1] = 0; S.tex[5][1] = h2d_257;
    NvShader *sh_sampd = make_shader(lib, @"k_arr");
    sh_sampd->rf.nb = 2; sh_sampd->rf.dyn = 1;
    sh_sampd->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SAMPD, .n = 2, .aid = 2};
    sh_sampd->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 4};
    args_dirty(5); encode_args((id<MTLCommandEncoder>)en, sh_sampd, 5, 0);
    CHECK(encoded_slot(sh_sampd, 2) == r257_u && encoded_slot(sh_sampd, 3) == exp_2d257,
          "SAMPD combined slots distinguish RECTANGLE vs 2D");

    // 10. Texture ID re-registration from RECTANGLE back to 2D switches sampler back to normalized
    mtl_reg_tex(102, &t2d, NULL);
    S.tex[5][0] = hrv_257; args_dirty(5); encode_args((id<MTLCommandEncoder>)en, sh_sampt, 5, 0);
    CHECK(encoded_slot(sh_sampt, 1) == exp_2d257, "re-registering tid 102 as 2D switches back to normalized sampler");

    enc_c_end(en);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "GPU submission completed without Metal validation errors"); mtl_drain();

    // 11. Verify real GPU sample readbacks
    CHECK(fabsf(out_rect_view[0] - 8.0f) < 1e-4f && fabsf(out_rect_view[1] - 4.0f) < 1e-4f,
          "GPU SAMPT RECTANGLE view at (7.5,3.5) reads texel (7,3) -> (8,4) (got %g,%g)", out_rect_view[0], out_rect_view[1]);
    CHECK(fabsf(out_2d[2] - 8.0f) < 1e-4f && fabsf(out_2d[3] - 4.0f) < 1e-4f,
          "GPU SAMPT 2D at (7.5/32,3.5/16) reads texel (7,3) -> (8,4) (got %g,%g)", out_2d[2], out_2d[3]);
    // Positive contrast: 2D Repeat at (7.5, 3.5) wraps to fractional (0.5, 0.5) -> midpoint of texture (16.5, 8.5), NOT (8, 4)
    CHECK(fabsf(out_2d[0] - 8.0f) > 1.0f, "GPU SAMPT 2D at (7.5,3.5) uses normalized coords, not pixel coords (got %g,%g)", out_2d[0], out_2d[1]);
    CHECK(fabsf(out_rect_dir[0] - 8.0f) < 1e-4f && fabsf(out_rect_dir[1] - 4.0f) < 1e-4f,
          "GPU SAMP direct RECTANGLE at (7.5,3.5) reads texel (7,3) -> (8,4) (got %g,%g)", out_rect_dir[0], out_rect_dir[1]);
    CHECK(fabsf(out_sampa[0] - 13.0f) < 1e-4f && fabsf(out_sampa[1] - 10.0f) < 1e-4f &&
          fabsf(out_sampa[2] - 13.0f) < 1e-4f && fabsf(out_sampa[3] - 10.0f) < 1e-4f,
          "GPU SAMPA reads RECTANGLE (12.5,9.5) and 2D (12.5/32,9.5/16) as (13,10) in one dispatch (got %g,%g / %g,%g)",
          out_sampa[0], out_sampa[1], out_sampa[2], out_sampa[3]);

    // 12. Sampler re-registration clears unnormalized primary and border twins
    mtl_reg_samp(258, &sp);
    os_unfair_lock_lock(&g_rmu);
    CHECK(!g_sview[258] && !g_sview_w[258] && !g_sview_u[258] && !g_sview_wu[258] && !g_srid_u[258] && !g_srid_wu[258],
          "re-registration releases normalized and unnormalized sampler twins");
    os_unfair_lock_unlock(&g_rmu);

    printf("t_rect_tex: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
