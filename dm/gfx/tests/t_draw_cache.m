// Per-draw replay caches (Slice 4): cbsize_table_u epoch/sgen cache, encode_args_patch_cb zero-alloc reuse and dirty-slot patching,
// g_args_geo_only patching (preserving writable SSBO sbw_note), g_ed_dirty dynamic-state tracking and early exits,
// per-program PSO cache (NvProg.pso_c_* with packed border / early_read_only / pm_off flags), g_vbuf_dirty with enc_r_vbuf
// slot-14..29 collision tracking, border_need memo invalidation, vbuf_prepare / vconv_bind / udc_note_draw fast paths, state_restore_caches,
// and a program's pipelines by what they are made from (pso_keyed_find).
#include "../nvn/nvn_mtl.m"
#include <sys/mman.h>

void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL (line %d): %s\n", __LINE__, label); } } while (0)

static id<MTLTexture> make_tex(tex_t *t, uint64_t serial, int fmt) {
    *t = (tex_t){.magic = MAGIC('T', 'E', 'X', 0), .serial = serial};
    t->d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = fmt, .width = 4, .height = 4, .depth = 1, .levels = 1, .samples = 1};
    MTLTextureDescriptor *d = tex_desc(t, 0); d.storageMode = MTLStorageModeShared;
    id<MTLTexture> mt = [g_dev newTextureWithDescriptor:d];
    CHECK(mt != nil, "created Metal texture");
    res_add(mt); mtl_tex_init(t); serial_put(serial, mt);
    return mt;
}

static void bind_ubo(int stage, int idx, uint64_t addr, uint64_t size, int small) {
    if (small) {
        p_bind_ubo_small b = {.stage = (uint16_t)stage, .index = (uint16_t)idx, .size = (uint32_t)size, .addr = addr};
        state_op(OP_BIND_UBO_SMALL, &b);
    } else {
        p_bind_buf b = {.stage = stage, .index = idx, .addr = addr, .size = size};
        state_op(OP_BIND_UBO, &b);
    }
}

static void bind_ssbo(int stage, int idx, uint64_t addr, uint64_t size) {
    p_bind_buf b = {.stage = stage, .index = idx, .addr = addr, .size = size};
    state_op(OP_BIND_SSBO, &b);
}

static void test_cbsize_and_arg_patch(uint8_t *pool) {
    uint32_t *out = (uint32_t *)(pool + 0x0000);
    uint32_t *u0a = (uint32_t *)(pool + 0x1000);
    uint32_t *u0b = (uint32_t *)(pool + 0x2000);
    uint32_t *u1a = (uint32_t *)(pool + 0x3000);
    uint32_t *u5a = (uint32_t *)(pool + 0x4000);
    out[0] = 0; out[1] = 0;
    u0a[0] = 10; u0b[0] = 40; u1a[0] = 7; u5a[0] = 999;

    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct Args { device uint *o [[id(0)]]; constant uint *c0 [[id(1)]]; constant uint *c1 [[id(2)]]; constant uint *cbs [[id(3)]]; };\n"
        "kernel void k_cb(constant Args &a [[buffer(0)]]) { a.o[0] = a.c0[0] + a.c1[0]; a.o[1] = a.cbs[1]; }\n"
        options:nil error:&err];
    CHECK(lib != nil, "compiled cbsize/patch compute shader");

    NvShader *sh = [NvShader new];
    sh->stage = 0; sh->fn = [lib newFunctionWithName:@"k_cb"]; sh->rf.nb = 4;
    snprintf(sh->key, sizeof sh->key, "8800000000000001_c");
    sh->ae = [sh->fn newArgumentEncoderWithBufferIndex:0];
    sh->arg_len = sh->ae.encodedLength;
    sh->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 0};
    sh->rf.b[1] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 1};
    sh->rf.b[2] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 1, .aid = 2};
    sh->rf.b[3] = (nvn_rbind){.kind = NVN_RB_CBSIZE, .reg = 0, .aid = 3};
    id<MTLComputePipelineState> pso = [g_dev newComputePipelineStateWithFunction:sh->fn error:&err];
    CHECK(pso != nil, "created cbsize/patch compute pipeline");

    // 1. cbsize_table_u epoch + sgen cache checks on stage 0.
    mtl_sub_begin(); state_reset();
    bind_ubo(0, 0, (uint64_t)(uintptr_t)u0a, 256, 0);
    bind_ubo(0, 1, (uint64_t)(uintptr_t)u1a, 256, 0);
    __unsafe_unretained id<MTLBuffer> b1 = nil, b2 = nil, b3 = nil, b4 = nil;
    uint64_t g1 = cbsize_table_u(0, &b1);
    size_t used_after_1 = g_cur_arena->used;
    // Same size, different address: g_cbsize_gen[0] does not bump, exact same GPU address returned with no arena alloc.
    uint64_t cgen0 = g_cbsize_gen[0];
    bind_ubo(0, 0, (uint64_t)(uintptr_t)u0b, 256, 1);
    CHECK(g_cbsize_gen[0] == cgen0, "same-size OP_BIND_UBO_SMALL keeps g_cbsize_gen unchanged");
    uint64_t g2 = cbsize_table_u(0, &b2);
    CHECK(g2 == g1 && b2 == b1 && g_cur_arena->used == used_after_1, "cbsize_table_u reuses cached table without allocating");
    // Size change bumps g_cbsize_gen and writes a new table.
    bind_ubo(0, 1, (uint64_t)(uintptr_t)u1a, 512, 0);
    CHECK(g_cbsize_gen[0] > cgen0, "size-changing OP_BIND_UBO bumps g_cbsize_gen");
    uint64_t g3 = cbsize_table_u(0, &b3);
    CHECK(g3 != g1 && g_cur_arena->used > used_after_1, "cbsize_table_u allocates fresh table when bound size changes");
    // Unbind (addr == 0) bumps g_cbsize_gen.
    uint64_t cgen1 = g_cbsize_gen[0];
    bind_ubo(0, 1, 0, 512, 0);
    CHECK(g_cbsize_gen[0] > cgen1, "unbinding UBO slot bumps g_cbsize_gen");
    bind_ubo(0, 1, (uint64_t)(uintptr_t)u1a, 256, 0);
    // Arena rollover / new epoch invalidates g_cbsc.
    uint64_t ep0 = g_arena_epoch;
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "cbsize sub 1 completed");
    CHECK(g_arena_epoch > ep0, "arena_commit bumps g_arena_epoch");
    mtl_sub_begin();
    uint64_t g4 = cbsize_table_u(0, &b4);
    CHECK(g4 != 0 && g_cbsc[0].epoch == g_arena_epoch, "cbsize_table_u rebuilds for new arena epoch");

    // 2. encode_args_patch_cb zero-alloc reuse vs dirty-slot-only patch on stage 2 (compute table, patchable).
    sh->stage = 2;
    bind_ssbo(2, 0, (uint64_t)(uintptr_t)out, 64);
    bind_ubo(2, 0, (uint64_t)(uintptr_t)u0a, 256, 0);
    bind_ubo(2, 1, (uint64_t)(uintptr_t)u1a, 256, 0);
    bind_ubo(2, 5, (uint64_t)(uintptr_t)u5a, 256, 0);   // pre-bind unused slot 5 so same-size rebind keeps cbsize_gen unchanged
    id<MTL4ComputeCommandEncoder> ce = enc_c_begin();
    args_dirty_all();
    uint64_t enc0 = g_stat_args_enc, reuse0 = g_stat_args_reuse, patch0 = g_stat_args_patch;
    CHECK(encode_args((id<MTLCommandEncoder>)ce, sh, 2, 0), "initial full encode");
    CHECK(g_stat_args_enc == enc0 + 1, "first call did full encode");
    uint64_t ab_gpu0 = sh->ab_gpu;
    // Same-size address change on unused UBO slot 5 triggers patch check but zero-alloc reuses sh->ab_buf (dirty_cb == 0 && !cbs_dirty).
    bind_ubo(2, 5, (uint64_t)(uintptr_t)(pool + 0x4100), 256, 1);
    size_t arena_before_reuse = g_cur_arena->used;
    CHECK(encode_args((id<MTLCommandEncoder>)ce, sh, 2, 0), "unused UBO slot same-size encode");
    CHECK(g_stat_args_reuse == reuse0 + 1 && g_stat_args_patch == patch0, "unused UBO slot hit zero-alloc reuse in encode_args_patch_cb");
    CHECK(sh->ab_gpu == ab_gpu0 && g_cur_arena->used == arena_before_reuse, "zero-alloc reuse kept ab_gpu and arena cursor");
    // Size change on unused UBO slot 5 bumps g_cbsize_gen -> MUST patch cbsize slot even though dirty_cb == 0.
    bind_ubo(2, 5, (uint64_t)(uintptr_t)(pool + 0x4100), 512, 0);
    CHECK(encode_args((id<MTLCommandEncoder>)ce, sh, 2, 0), "unused UBO slot size change patched cbsize");
    CHECK(g_stat_args_patch == patch0 + 1, "unused UBO slot size change refreshed cbsize via patch path");
    uint64_t ab_gpu1 = sh->ab_gpu;
    // Changing slot 0 (same size) patches only slot 0 and keeps cbsize cached.
    uint64_t cbs_gpu_before = g_cbsc[2].gpu;
    bind_ubo(2, 0, (uint64_t)(uintptr_t)u0b, 256, 1);
    CHECK(encode_args((id<MTLCommandEncoder>)ce, sh, 2, 0), "dirty UBO slot 0 patched");
    CHECK(g_stat_args_patch == patch0 + 2 && sh->ab_gpu != ab_gpu1, "dirty bound UBO slot took patch path");
    CHECK(g_cbsc[2].gpu == cbs_gpu_before, "same-size patch reused cached cbsize table");
    // Changing slot 1's size updates cbsize in the patched block.
    bind_ubo(2, 1, (uint64_t)(uintptr_t)u1a, 768, 0);
    CHECK(encode_args((id<MTLCommandEncoder>)ce, sh, 2, 0), "dirty UBO slot 1 size patched");
    CHECK(g_stat_args_patch == patch0 + 3 && g_cbsc[2].gpu != cbs_gpu_before, "size change refreshed cbsize slot during patch");
    enc_c_pso(ce, pso);
    enc_c_dispatch(ce, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));
    enc_c_end(ce);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "arg patch GPU submission completed");
    CHECK(out[0] == 47 && out[1] == 768, "GPU observed patched u0b (40) + u1a (7) and updated cbsize[1] (768)");

    // 3. g_args_geo_only path preserves writable SSBO sbw_note even when SSBO binding is unchanged.
    mtl_sub_begin();
    NvShader *gsh = [NvShader new];
    gsh->stage = 2; gsh->fn = sh->fn; gsh->ae = sh->ae; gsh->arg_len = sh->arg_len; gsh->rf.nb = 3;
    snprintf(gsh->key, sizeof gsh->key, "8800000000000002_g");
    gsh->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 0};
    gsh->rf.b[1] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 1};
    gsh->rf.b[2] = (nvn_rbind){.kind = NVN_RB_GEOMETRY, .reg = 3, .aid = 2};
    bind_ssbo(2, 0, (uint64_t)(uintptr_t)out, 64);
    bind_ubo(2, 0, (uint64_t)(uintptr_t)u0a, 256, 0);
    g_geo_bind[3] = g_cur_arena ? g_cur_arena->gpu : (uint64_t)(uintptr_t)u0a;
    id<MTL4ComputeCommandEncoder> ce2 = enc_c_begin();
    args_dirty_all();
    CHECK(encode_args((id<MTLCommandEncoder>)ce2, gsh, 2, 0), "geo shader full encode");
    // Simulate a new submission clearing sbw state; a subsequent g_args_geo_only patch MUST still note the writable SSBO.
    g_pend_gen++; g_nsbw = 0; gwi_clear(&g_sbw_w); g_sbw_over = 0;
    CHECK(!sbw_hits((uint64_t)(uintptr_t)out, (uint64_t)(uintptr_t)out + 64), "sbw cleared before geo patch");
    uint64_t patch_g0 = g_stat_args_patch;
    g_geo_bind[3] = g_cur_arena->gpu + 256;
    args_dirty(2);   // as geo_mesh_encode does before g_args_geo_only = 1
    g_args_geo_only = 1;
    CHECK(encode_args((id<MTLCommandEncoder>)ce2, gsh, 2, 0), "geo shader patched encode");
    g_args_geo_only = 0;
    CHECK(g_stat_args_patch == patch_g0 + 1, "g_args_geo_only took patch path");
    CHECK(sbw_hits((uint64_t)(uintptr_t)out, (uint64_t)(uintptr_t)out + 64), "g_args_geo_only still recorded writable SSBO in sbw_note");
    enc_c_end(ce2);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "geo patch sub completed");
}

static void test_pso_dyn_vbuf_border_udc(uint8_t *pool) {
    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct VOut { float4 pos [[position]]; };\n"
        "vertex VOut vs_a(uint vid [[vertex_id]]) {\n"
        "    float2 p[3] = {float2(-1,-1), float2(3,-1), float2(-1,3)};\n"
        "    return {float4(p[vid % 3], 0.5, 1.0)};\n"
        "}\n"
        "vertex VOut vs_b(uint vid [[vertex_id]]) {\n"
        "    float2 p[3] = {float2(-1,-1), float2(3,-1), float2(-1,3)};\n"
        "    return {float4(p[vid % 3], 1.0, 1.0)};\n"
        "}\n"
        "fragment float4 fs_a() { return float4(1, 0, 0, 1); }\n"
        "fragment float4 fs_b() { return float4(0, 1, 0, 1); }\n"
        "[[early_fragment_tests]] fragment float4 fs_b_early() { return float4(0, 1, 0, 1); }\n"
        options:nil error:&err];
    CHECK(lib != nil, "compiled render test shaders");

    NvShader *vsa = [NvShader new]; vsa->stage = 0; vsa->fn = [lib newFunctionWithName:@"vs_a"]; snprintf(vsa->key, sizeof vsa->key, "8800000000000010_b");
    NvShader *vsb = [NvShader new]; vsb->stage = 0; vsb->fn = [lib newFunctionWithName:@"vs_b"]; snprintf(vsb->key, sizeof vsb->key, "8800000000000011_b");
    vsb->rf.pos_far = 1;
    NvShader *fsa = [NvShader new]; fsa->stage = 1; fsa->fn = [lib newFunctionWithName:@"fs_a"]; snprintf(fsa->key, sizeof fsa->key, "8800000000000012_b");
    fsa->rf.color_known = 1; fsa->rf.color_mask = 1;
    NvShader *fsb = [NvShader new]; fsb->stage = 1; fsb->fn = [lib newFunctionWithName:@"fs_b"]; snprintf(fsb->key, sizeof fsb->key, "8800000000000013_b");
    fsb->early_fn = [lib newFunctionWithName:@"fs_b_early"]; fsb->early_read_only = 1;
    fsb->rf.color_known = 1; fsb->rf.color_mask = 1;
    fsb->rf.border = 2; fsb->rf.nb = 2;
    fsb->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SAMP, .reg = 0, .bw = 1};
    fsb->rf.b[1] = (nvn_rbind){.kind = NVN_RB_BORDER, .aid = 0};

    NvProg *prA = [NvProg new]; prA->sh[0] = vsa; prA->sh[1] = fsa;
    NvProg *prB = [NvProg new]; prB->sh[0] = vsb; prB->sh[1] = fsb;
    prog_t pA = {.magic = MAGIC('P','R','O','G'), .serial = 93001}; serial_put(pA.serial, prA);
    prog_t pB = {.magic = MAGIC('P','R','O','G'), .serial = 93002}; serial_put(pB.serial, prB);

    tex_t ctex, dtex;
    make_tex(&ctex, 93010, NVN_FORMAT_RGBA8);
    make_tex(&dtex, 93011, NVN_FORMAT_DEPTH32F);

    // Register normal sampler (sid=1) and custom-border sampler (sid=2).
    samp_par sp_norm = {.ws = NVN_WRAP_MODE_CLAMP_TO_EDGE, .wt = NVN_WRAP_MODE_CLAMP_TO_EDGE, .wr = NVN_WRAP_MODE_CLAMP_TO_EDGE};
    samp_par sp_bord = {.ws = NVN_WRAP_MODE_CLAMP_TO_BORDER, .wt = NVN_WRAP_MODE_CLAMP_TO_BORDER, .wr = NVN_WRAP_MODE_CLAMP_TO_BORDER, .border = {0.25f, 0.5f, 0.75f, 1.0f}};
    mtl_reg_samp(1, &sp_norm);
    mtl_reg_samp(2, &sp_bord);

    mtl_sub_begin(); state_reset();
    memset(&R, 0, sizeof R);
    R.rt.n = 1; R.rt.color[0] = &ctex; R.rt.depth = &dtex; R.has_rt = 1; g_setrt_n++;
    R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 1);
    R.clear_d = 1; R.cd = 1.0;

    p_bind_program bpA = {.prog = &pA, .stages = 3};
    p_bind_program bpB = {.prog = &pB, .stages = 3};
    p_draw tri = {.prim = 4, .first = 0, .count = 3, .instances = 1};
    p_bind_handles bs1 = {.stage = 1, .first = 0, .n = 1}; bs1.h[0] = (uint64_t)1 << 20;
    p_bind_handles bs2 = {.stage = 1, .first = 0, .n = 1}; bs2.h[0] = (uint64_t)2 << 20;
    state_op(OP_BIND_SAMP, &bs1);

    // 1. Per-program PSO cache + g_ed_dirty initialization.
    state_op(OP_BIND_PROGRAM, &bpA);
    draw_(&tri, NULL);
    CHECK(g_enc != nil, "render pass opened");
    CHECK(prA->pso_c_ps != NULL && prA->pso_c_pass == g_pass.serial && prA->pso_c_stgen == g_pso_st_sgen && prA->pso_c_flags == 0, "prA populated pso_c_* cache");
    CHECK(g_ed_dirty == 0 && (g_ed.ok & ED_ALL_DYN) == ED_ALL_DYN, "draw_ initialized all dynamic state and cleared g_ed_dirty");
    CHECK(g_ed.bias[0] == 0.0f && g_ed.clip == 1 && g_ed.pos_far == 0, "prA has no pos_far bias");

    // 2. Switch to prB (pos_far == 1): g_pso_st_sgen unchanged, pos_far updates bias/clip, prB caches its PSO.
    uint64_t stgen0 = g_pso_st_sgen, mgen0 = g_mpso_sgen;
    state_op(OP_BIND_PROGRAM, &bpB);
    CHECK(g_pso_st_sgen == stgen0 && g_mpso_sgen == mgen0, "OP_BIND_PROGRAM does not bump g_pso_st_sgen or g_mpso_sgen");
    draw_(&tri, NULL);
    CHECK(prB->pso_c_ps != NULL && prB->pso_c_ps != prA->pso_c_ps && prB->pso_c_stgen == stgen0, "prB cached distinct PSO at same stgen");
    CHECK(g_ed.pos_far == 1 && g_ed.bias[0] == 16.0f && g_ed.clip == 0, "pos_far mismatch applied 16-unit depth bias and disabled depth clip");

    // 3. Reversing depth range clears pos_far bias via ED_VP | ED_BIAS | ED_CLIP.
    p_depth_range dr_rev = {.n = 1.0f, .f = 0.0f};
    state_op(OP_DEPTH_RANGE, &dr_rev);
    CHECK((g_ed_dirty & (ED_VP | ED_BIAS | ED_CLIP)) == (ED_VP | ED_BIAS | ED_CLIP), "OP_DEPTH_RANGE dirties ED_VP | ED_BIAS | ED_CLIP");
    p_viewports vp0 = {.first = 0, .n = 1, .v = {{0, 0, 4, 4}}};
    state_op(OP_VIEWPORTS, &vp0);
    draw_(&tri, NULL);
    CHECK(g_ed.bias[0] == 0.0f && g_ed.clip == 1, "reversed depth range disables pos_far bias");
    p_depth_range dr_fwd = {.n = 0.0f, .f = 1.0f};
    state_op(OP_DEPTH_RANGE, &dr_fwd);
    draw_(&tri, NULL);
    CHECK(g_ed.bias[0] == 16.0f && g_ed.clip == 0, "forward depth range restores pos_far bias");

    // 4. Alternating back to prA hits per-program PSO cache and restores pos_far == 0.
    state_op(OP_BIND_PROGRAM, &bpA);
    uint64_t d0 = g_stat_draw;
    draw_(&tri, NULL);
    CHECK(g_stat_draw == d0 + 1 && g_ed.pos_far == 0 && g_ed.bias[0] == 0.0f && g_ed.clip == 1, "alternating back to prA hit cache and cleared pos_far bias");

    // 5. Empty scissor skips draw and keeps g_ed_dirty nonzero; restoring valid scissor updates g_ed.sc.
    p_scissor sc_empty = {.x = 0, .y = 0, .w = 0, .h = 0};
    state_op(OP_SCISSOR, &sc_empty);
    CHECK((g_ed_dirty & ED_SC) != 0, "OP_SCISSOR sets ED_SC");
    d0 = g_stat_draw;
    draw_(&tri, NULL);
    CHECK(g_stat_draw == d0 && (g_ed_dirty & ED_SC) != 0, "empty scissor skipped draw without clearing g_ed_dirty");
    p_scissor sc_ok = {.x = 1, .y = 1, .w = 2, .h = 2};
    state_op(OP_SCISSOR, &sc_ok);
    draw_(&tri, NULL);
    CHECK(g_stat_draw == d0 + 1 && g_ed.sc.x == 1 && g_ed.sc.y == 1 && g_ed.sc.width == 2 && g_ed.sc.height == 2 && g_ed_dirty == 0, "valid scissor updated g_ed.sc and drew");

    // 6. Front+back cull skips draw without clearing g_ed_dirty; polygon state is dynamic and does not dirty PSOs.
    p_bind_state st_poly = {.kind = 4};
    poly_st ps_fb = {.cull = NVN_FACE_FRONT_AND_BACK, .front = NVN_FRONT_FACE_CCW, .mode = NVN_POLYGON_MODE_FILL};
    memcpy(st_poly.bytes, &ps_fb, sizeof ps_fb);
    state_op(OP_BIND_STATE, &st_poly);
    CHECK(g_pso_st_sgen == stgen0 && g_mpso_sgen == mgen0 && (g_ed_dirty & ED_CULL) != 0, "OP_BIND_STATE(poly) dirties dynamic state without bumping PSO gens");
    CHECK(bound_tex(-1, 0) == 0 && bound_tex(NVN_RESOURCE_STAGES, 0) == 0 && bound_tex(0, NTEX) == 0, "bound_tex rejects out-of-range stage/reg");
    CHECK(bound_img(-1, 0) == 0 && bound_img(NVN_RESOURCE_STAGES, 0) == 0 && bound_img(0, 32) == 0, "bound_img rejects out-of-range stage/reg");
    {
        int prev_nattr = S.nattr, prev_nstream = S.nstream;
        p_bind_vattr va_neg = {.n = -1}; p_bind_vstream vs_neg = {.n = -1};
        state_bind_vattr(&va_neg); state_bind_vstream(&vs_neg);
        CHECK(S.nattr == 0 && S.nstream == 0, "negative vattr/vstream counts clamp to 0");
        S.nattr = prev_nattr; S.nstream = prev_nstream;
    }
    d0 = g_stat_draw;
    draw_(&tri, NULL);
    CHECK(g_stat_draw == d0 && g_ed_dirty != 0, "front+back cull skipped draw without clearing g_ed_dirty");
    poly_st ps_none = {.cull = NVN_FACE_NONE, .front = NVN_FRONT_FACE_CCW, .mode = NVN_POLYGON_MODE_FILL};
    memcpy(st_poly.bytes, &ps_none, sizeof ps_none);
    state_op(OP_BIND_STATE, &st_poly);
    draw_(&tri, NULL);
    CHECK(g_stat_draw == d0 + 1 && g_ed_dirty == 0, "restoring cull NONE resumed drawing and cleared g_ed_dirty");

    // 7. OP_STENCIL (ref) and OP_BLEND_COLOR update g_ed selectively.
    p_stencil sref = {.face = 3, .which = 2, .ref = 0x5a};
    state_op(OP_STENCIL, &sref);
    CHECK(g_ed_dirty == ED_SREF, "OP_STENCIL(ref) dirties only ED_SREF");
    p_blend_color bc = {.rgba = {0.25f, 0.5f, 0.75f, 1.0f}};
    state_op(OP_BLEND_COLOR, &bc);
    CHECK(g_ed_dirty == (ED_SREF | ED_BLEND), "OP_BLEND_COLOR adds ED_BLEND");
    draw_(&tri, NULL);
    CHECK(g_ed.sref == 0x5a && g_ed.sref_b == 0x5a && g_ed.blend[0] == 0.25f && g_ed.blend[2] == 0.75f && g_ed_dirty == 0, "stencil ref and blend color applied");

    // 8. Mid-pass clear triangle invalidates g_ed.ok (except ED_DBND) so next draw re-applies dynamic state even with g_ed_dirty == 0.
    p_clear_color cc_mid = {.index = 0, .mask = 0xf, .rgba = {0, 0, 1, 1}};
    clear_color_tri(&cc_mid);
    CHECK((g_ed.ok & ~ED_DBND) == 0 && g_ed_dirty == 0, "clear_color_tri cleared g_ed.ok dynamic bits");
    draw_(&tri, NULL);
    CHECK((g_ed.ok & ED_ALL_DYN) == ED_ALL_DYN && g_ed.sc.width == 2 && g_ed.sref == 0x5a, "draw after clear_color_tri re-applied dynamic state");

    // 9. early_read_only and border flip pso_c_flags and invalidate per-program PSO cache without bumping g_pso_st_sgen.
    state_op(OP_BIND_PROGRAM, &bpB);
    draw_(&tri, NULL);
    void *psB_base = prB->pso_c_ps;
    CHECK(prB->pso_c_flags == 0, "prB starts with border=0, early_read_only=0, pm_off=0");
    // Enable depth test (read-only: dt=1, dw=0, df=LESS, st=0) -> early_read_only becomes 1 (pso_c_flags bit 1).
    p_bind_state st_ds = {.kind = 5};
    ds_st ds_ro = {.dt = 1, .dw = 0, .df = NVN_DEPTH_FUNC_LESS, .st = 0, .sf_f = NVN_STENCIL_FUNC_ALWAYS, .sf_b = NVN_STENCIL_FUNC_ALWAYS, .fail_f = 1, .zfail_f = 1, .zpass_f = 1, .fail_b = 1, .zfail_b = 1, .zpass_b = 1};
    memcpy(st_ds.bytes, &ds_ro, sizeof ds_ro);
    uint64_t stgen1 = g_pso_st_sgen;
    state_op(OP_BIND_STATE, &st_ds);
    CHECK(g_pso_st_sgen == stgen1, "OP_BIND_STATE(ds) does not bump g_pso_st_sgen");
    draw_(&tri, NULL);
    CHECK(prB->pso_c_flags == 2 && prB->pso_c_ps != psB_base, "early_read_only flipped pso_c_flags bit 1 and selected early_fn PSO");
    // Bind custom-border sampler (sid=2) -> border becomes 1 (pso_c_flags bit 0) and border_need memo updates.
    CHECK(border_need(fsb, 1) == 0, "border_need cached 0 for clamp-to-edge sampler");
    state_op(OP_BIND_SAMP, &bs2);
    CHECK(border_need(fsb, 1) == 1, "OP_BIND_SAMP invalidated border_need memo and detected border twin");
    void *psB_early = prB->pso_c_ps;
    draw_(&tri, NULL);
    CHECK(prB->pso_c_flags == 3 && prB->pso_c_ps != psB_early, "border twin flipped pso_c_flags bit 0 and selected border PSO");
    // Re-registering sampler 2 in-place to clamp-to-edge invalidates border_need via g_reg_gen.
    mtl_reg_samp(2, &sp_norm);
    CHECK(border_need(fsb, 1) == 0, "mtl_reg_samp invalidated border_need memo via g_reg_gen");

    // 10. OP_BIND_VATTR / OP_BIND_VSTREAM bump g_pso_st_sgen (not g_mpso_sgen), g_vattr_gen / g_vstream_gen, and invalidate vs_streams & vconv_bind.
    uint64_t stgen2 = g_pso_st_sgen, mgen2 = g_mpso_sgen, vagen0 = g_vattr_gen, vsgen0 = g_vstream_gen;
    p_bind_vattr va = {.n = 2};
    va_st v0 = {.fmt = 0x22, .offset = 0, .stream = 0}, v1 = {.fmt = 0x22, .offset = 0, .stream = 14};
    memcpy(&va.st[0], &v0, 4); memcpy(&va.st[1], &v1, 4);
    state_op(OP_BIND_VATTR, &va);
    CHECK(g_pso_st_sgen == stgen2 + 1 && g_mpso_sgen == mgen2 && g_vattr_gen == vagen0 + 1, "OP_BIND_VATTR bumps g_pso_st_sgen and g_vattr_gen, not g_mpso_sgen");
    p_bind_vstream vs = {.n = 15};
    vs.st[0] = (vs_st){.stride = 12, .divisor = 0};
    vs.st[14] = (vs_st){.stride = 12, .divisor = 0};
    state_op(OP_BIND_VSTREAM, &vs);
    CHECK(g_pso_st_sgen == stgen2 + 2 && g_mpso_sgen == mgen2 && g_vstream_gen == vsgen0 + 1, "OP_BIND_VSTREAM bumps g_pso_st_sgen and g_vstream_gen, not g_mpso_sgen");

    // 11. g_vbuf_dirty + enc_r_vbuf slot-14..29 collision + vbuf_prepare + vconv_bind + udc_note_draw.
    nvn_refl rf_vb = {.nv = 2};
    rf_vb.v[0].nvn = 0; rf_vb.v[0].ct = NVN_CT_FLOAT;
    rf_vb.v[1].nvn = 1; rf_vb.v[1].ct = NVN_CT_FLOAT;
    CHECK(vs_streams(&rf_vb) == ((1u << 0) | (1u << 14)), "vs_streams returns streams 0 and 14");
    uint64_t vb0 = (uint64_t)(uintptr_t)(pool + 0x5000);
    uint64_t vb14 = (uint64_t)(uintptr_t)(pool + 0x6000);
    p_bind_vbuf1 bv0 = {.index = 0, .addr = vb0, .size = 256};
    p_bind_vbuf1 bv14 = {.index = 14, .addr = vb14, .size = 256};
    state_op(OP_BIND_VBUF1, &bv0);
    state_op(OP_BIND_VBUF1, &bv14);
    p_draw_idx di = {.prim = 4, .itype = 1, .count = 3, .instances = 1, .ibuf = (uint64_t)(uintptr_t)(pool + 0x7000)};
    vbuf_prepare(&rf_vb, NULL, &di);
    CHECK((g_vbuf_unaligned_mask & 0x10000u) == 0 && (g_vbuf_unaligned_mask & ((1u << 0) | (1u << 14))) == 0, "vbuf_prepare scanned aligned streams");
    // Bind streams 0 and 14 -> clears bits 0 and 14 in g_vbuf_dirty.
    CHECK(bind_vbufs(g_enc, &rf_vb, NULL, &di) == -1, "bind_vbufs succeeded for streams 0 and 14");
    CHECK((g_vbuf_dirty & ((1u << 0) | (1u << 14))) == 0, "bind_vbufs cleared dirty bits for bound streams 0 and 14");
    uint64_t set_before = g_vbuf_set;
    CHECK(bind_vbufs(g_enc, &rf_vb, NULL, &di) == -1 && g_vbuf_set == set_before, "second bind_vbufs with clean dirty mask performed zero table sets");
    // Simulate pull_bind writing PULL_SLOT (16 == VB_SLOT(0)) and tessellation writing slot 14 (== VB_SLOT(14)).
    enc_r_vbuf(g_enc, PULL_SLOT, g_cur_arena->gpu);
    CHECK((g_vbuf_dirty & (1u << 0)) != 0, "enc_r_vbuf(PULL_SLOT=16) re-dirtied stream 0");
    enc_r_vbuf(g_enc, 14, g_cur_arena->gpu);
    CHECK((g_vbuf_dirty & (1u << 14)) != 0, "enc_r_vbuf(14) re-dirtied stream 14");
    uint64_t set_after_collision = g_vbuf_set;
    CHECK(bind_vbufs(g_enc, &rf_vb, NULL, &di) == -1 && g_vbuf_set == set_after_collision + 2, "bind_vbufs rebound streams 0 and 14 after slot-14/16 overwrite");
    CHECK((g_vbuf_dirty & ((1u << 0) | (1u << 14))) == 0, "g_vbuf_dirty cleared again after rebind");
    // Unaligned stream update sets bit 0 in g_vbuf_unaligned_mask.
    p_bind_vbuf1 bv0_un = {.index = 0, .addr = vb0 + 2, .size = 64};
    state_op(OP_BIND_VBUF1, &bv0_un);
    CHECK((g_vbuf_unaligned_mask & 1u) != 0 && (g_vbuf_dirty & 1u) != 0, "unaligned OP_BIND_VBUF1 set unaligned and dirty bits");
    state_op(OP_BIND_VBUF1, &bv0);
    CHECK((g_vbuf_unaligned_mask & 1u) == 0, "re-aligning OP_BIND_VBUF1 cleared unaligned bit");

    // vconv_bind negative memo populates and invalidates on OP_BIND_VATTR.
    vsa->rf = rf_vb;
    vconv_bind(g_enc, vsa, 0, NULL, &di);
    CHECK(vsa->vc_vgen == g_vattr_gen && vsa->vc_any == 0, "vconv_bind populated negative memo");
    v0.offset = 4; memcpy(&va.st[0], &v0, 4);
    state_op(OP_BIND_VATTR, &va);
    CHECK(vsa->vc_vgen != g_vattr_gen, "OP_BIND_VATTR invalidated vconv_bind negative memo");

    // udc_note_draw cleared pending color bit once written, and sd_finish resets g_sd_pend.
    CHECK((g_sd_pend & 1u) == 0, "udc_note_draw cleared color-0 pending bit after raster draw");
    rp_end();
    CHECK(g_sd_pend == 0 && g_sd_dup_mask == 0, "sd_finish cleared g_sd_pend and g_sd_dup_mask");

    // 12. state_restore_caches invalidates every Slice 4 cache together.
    uint64_t r_stgen = g_pso_st_sgen, r_mgen = g_mpso_sgen, r_vagen = g_vattr_gen, r_vsgen = g_vstream_gen, r_cgen = g_cbsize_gen[0];
    g_ed_dirty = 0; g_vbuf_dirty = 0; g_vbuf_unaligned_mask = 0;
    state_restore_caches();
    CHECK(g_ed_dirty == ED_ALL_DYN && g_vbuf_dirty == 0xffffu && g_vbuf_unaligned_mask == 0x10000u, "state_restore_caches resets dirty masks");
    CHECK(g_pso_st_sgen > r_stgen && g_mpso_sgen > r_mgen && g_vattr_gen > r_vagen && g_vstream_gen > r_vsgen && g_cbsize_gen[0] > r_cgen,
          "state_restore_caches bumps all generation counters");

    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "render cache sub completed");
}

static id<MTLTexture> make_tex_sz(tex_t *t, uint64_t serial, int fmt, int w, int h, MTLStorageMode mode) {
    *t = (tex_t){.magic = MAGIC('T', 'E', 'X', 0), .serial = serial};
    t->d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = fmt, .width = (uint32_t)w, .height = (uint32_t)h, .depth = 1, .levels = 1, .samples = 1};
    MTLTextureDescriptor *d = tex_desc(t, 0); d.storageMode = mode;
    id<MTLTexture> mt = [g_dev newTextureWithDescriptor:d];
    CHECK(mt != nil, "created sized Metal texture");
    res_add(mt); mtl_tex_init(t); serial_put(serial, mt);
    return mt;
}

static void test_probe_split_depth(void) {
    NSError *err = nil;
    MTLCompileOptions *opt = [MTLCompileOptions new];
    opt.preserveInvariance = YES;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
        "constant bool dm_pool_mark_off [[function_constant(218)]];\n"
        "template<typename P> static inline __attribute__((always_inline)) uint dm_pool_mark(constant P* p, uint i) {\n"
        "    if (!is_function_constant_defined(dm_pool_mark_off) || !dm_pool_mark_off) {\n"
        "        device uint* w = reinterpret_cast<device uint*>(p->seen) + (i >> 5);\n"
        "        uint b = 1u << (i & 31u);\n"
        "        if (!(*w & b)) atomic_fetch_or_explicit(reinterpret_cast<device atomic_uint*>(w), b, memory_order_relaxed);\n"
        "    }\n"
        "    return i;\n"
        "}\n"
        "struct spvPool_t { uint n; ulong seen; array<texture2d<float>, 1> e; };\n"
        "struct Args { constant spvPool_t* t [[id(0)]]; };\n"
        "struct VO { float4 p [[position, invariant]]; };\n"
        "static inline float4 slope_v(uint i, uint j) {\n"
        "    float x = -0.95f + 1.9f * float(i) / 16.0f + 0.015f * sin(float(i * 7 + j * 3));\n"
        "    float y = -0.95f + 1.9f * float(j) / 16.0f + 0.015f * cos(float(i * 5 + j * 11));\n"
        "    float z = 0.3f + 0.25f * x + 0.17f * y + 0.05f * sin(7.0f * x) * cos(5.0f * y);\n"
        "    float w = 1.0f + 0.6f * (x + 1.0f);\n"
        "    return float4(x * w, y * w, z * w, w);\n"
        "}\n"
        "vertex VO vs_slope(uint vid [[vertex_id]]) {\n"
        "    uint q = vid / 6u, c = vid % 6u, i = q / 16u, j = q % 16u;\n"
        "    uint di[6] = {0, 1, 0, 1, 1, 0}, dj[6] = {0, 0, 1, 0, 1, 1};\n"
        "    return {slope_v(i + di[c], j + dj[c])};\n"
        "}\n"
        "fragment float4 fs_pool_discard(VO in [[stage_in]], constant Args& a [[buffer(0)]]) {\n"
        "    uint idx = dm_pool_mark(a.t, min(7u, a.t->n));\n"
        "    float4 s = (&a.t->e[0])[idx].read(uint2(0, 0), 0);\n"
        "    if (in.p.x < -10.0f) discard_fragment();\n"
        "    return float4(0.2f, s.g, 0.2f, 1.0f);\n"
        "}\n"
        "fragment float4 fs_eq_red(VO in [[stage_in]]) { (void)in; return float4(1.0f, 0.0f, 0.0f, 1.0f); }\n"
        options:opt error:&err];
    CHECK(lib != nil, "compiled probe split depth test shaders");
    if (!lib) { fprintf(stderr, "%s\n", err.localizedDescription.UTF8String); return; }

    NvShader *vs = [NvShader new]; vs->stage = 0; vs->fn = fn_load(lib, @"vs_slope", &err); snprintf(vs->key, sizeof vs->key, "8800000000000020_b");
    NvShader *fsp = [NvShader new]; fsp->stage = 1; fsp->fn = fn_load(lib, @"fs_pool_discard", &err); snprintf(fsp->key, sizeof fsp->key, "8800000000000021_b");
    fsp->rf.color_known = 1; fsp->rf.color_mask = 1; fsp->rf.may_discard = 1;
    fsp->rf.bindless = 1; fsp->rf.pool = 1; fsp->rf.tex_pool = 1; fsp->rf.nb = 1;
    fsp->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEXP, .aid = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    fsp->ae = [fsp->fn newArgumentEncoderWithBufferIndex:0]; fsp->arg_len = fsp->ae.encodedLength;
    NvShader *fsr = [NvShader new]; fsr->stage = 1; fsr->fn = fn_load(lib, @"fs_eq_red", &err); snprintf(fsr->key, sizeof fsr->key, "8800000000000022_b");
    fsr->rf.color_known = 1; fsr->rf.color_mask = 1;

    NvProg *prP = [NvProg new]; prP->sh[0] = vs; prP->sh[1] = fsp;
    NvProg *prR = [NvProg new]; prR->sh[0] = vs; prR->sh[1] = fsr;
    prog_t pP = {.magic = MAGIC('P','R','O','G'), .serial = 94001}; serial_put(pP.serial, prP);
    prog_t pR = {.magic = MAGIC('P','R','O','G'), .serial = 94002}; serial_put(pR.serial, prR);

    const int W = 256, H = 256;
    tex_t ctex, dtex, sampled;
    id<MTLTexture> ct = make_tex_sz(&ctex, 94010, NVN_FORMAT_RGBA8, W, H, MTLStorageModeShared);
    make_tex_sz(&dtex, 94011, NVN_FORMAT_DEPTH32F, W, H, MTLStorageModePrivate);
    make_tex_sz(&sampled, 94012, NVN_FORMAT_RGBA8, 4, 4, MTLStorageModeShared);
    mtl_reg_tex(7, &sampled, NULL);
    (void)pool_seen_gpu_t(MTLTextureType2D);   // ensure g_seen_buf exists so pool_mark_off() is active
    pool_seen_clear(7);

    // Force a probe frame (f % 30 == 0 -> pool_mark_off() == 0).
    uint64_t saved_frame = atomic_load(&g_cur_frame);
    atomic_store(&g_cur_frame, 30);
    CHECK(pool_mark_off() == 0, "frame 30 is a probe frame (pool_mark_off == 0)");

    mtl_sub_begin(); state_reset();
    memset(&R, 0, sizeof R);
    R.rt.n = 1; R.rt.color[0] = &ctex; R.rt.depth = &dtex; R.has_rt = 1; g_setrt_n++;
    R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0, 0, 0, 0);
    R.clear_d = 1; R.cd = 1.0;

    p_viewports vp = {.first = 0, .n = 1, .v = {{0, 0, (float)W, (float)H}}};
    state_op(OP_VIEWPORTS, &vp);
    p_depth_range dr = {.n = 0.0f, .f = 1.0f};
    state_op(OP_DEPTH_RANGE, &dr);
    p_scissor sc = {.x = 0, .y = 0, .w = W, .h = H};
    state_op(OP_SCISSOR, &sc);
    p_bind_state st_col = {.kind = 1}; color_st col_plain = {.alpha_func = NVN_ALPHA_FUNC_ALWAYS, .logic_op = NVN_LOGIC_OP_COPY}; memcpy(st_col.bytes, &col_plain, sizeof col_plain);
    state_op(OP_BIND_STATE, &st_col);
    p_bind_state st_ch = {.kind = 2}; chmask_st cm_all = {.mask = 0xfu}; memcpy(st_ch.bytes, &cm_all, sizeof cm_all);
    state_op(OP_BIND_STATE, &st_ch);
    p_bind_state st_ms = {.kind = 3}; ms_st ms_plain = {0}; memcpy(st_ms.bytes, &ms_plain, sizeof ms_plain);
    state_op(OP_BIND_STATE, &st_ms);
    p_bind_state st_ds1 = {.kind = 5};
    ds_st ds1 = {.dt = 1, .dw = 1, .df = NVN_DEPTH_FUNC_LESS, .st = 0, .sf_f = NVN_STENCIL_FUNC_ALWAYS, .sf_b = NVN_STENCIL_FUNC_ALWAYS, .fail_f = 1, .zfail_f = 1, .zpass_f = 1, .fail_b = 1, .zfail_b = 1, .zpass_b = 1};
    memcpy(st_ds1.bytes, &ds1, sizeof ds1);
    state_op(OP_BIND_STATE, &st_ds1);

    // Pass 1 (first probe frame, cold marking pipeline): primary draw uses steady pipeline; marking pipeline builds
    // off the submit thread on pp_bg_queue and records its R row immediately so prewarm covers it and arch_sweep keeps it (#4145).
    p_bind_program bpP = {.prog = &pP, .stages = 3}, bpR = {.prog = &pR, .stages = 3};
    state_op(OP_BIND_PROGRAM, &bpP);
    unsigned long long splits0 = g_pm_split_draws, def0 = g_pm_split_deferred, skip0 = g_pm_split_skipped;
    uint64_t kicked0 = atomic_load(&g_pp_kicked);
    p_draw mesh_draw = {.prim = 4, .first = 0, .count = 16 * 16 * 6, .instances = 1};
    draw_(&mesh_draw, NULL);
    CHECK(g_pm_split_draws == splits0 && g_pm_split_deferred == def0 + 1 && g_pm_split_skipped == skip0,
          "first cold probe frame deferred marking pipeline off the submit thread without logging failure");
    CHECK(atomic_load(&g_pp_kicked) >= kicked0 + 1, "cold marking pipeline was queued on pp_bg_queue");
    CHECK(S.chmask.mask == 0xfu && S.ds.dt == 1 && S.ds.dw == 1 && g_pso_dirty == 0 && g_dss_dirty == 0,
          "deferred pm_mark_draw preserved S and did not dirty PSO/DSS caches");
    rp_end();

    // Pass 2 on first probe frame: EQUAL depth redraw must still match every covered pixel.
    p_bind_state st_ds2 = {.kind = 5};
    ds_st ds2 = {.dt = 1, .dw = 0, .df = NVN_DEPTH_FUNC_EQUAL, .st = 0, .sf_f = NVN_STENCIL_FUNC_ALWAYS, .sf_b = NVN_STENCIL_FUNC_ALWAYS, .fail_f = 1, .zfail_f = 1, .zpass_f = 1, .fail_b = 1, .zfail_b = 1, .zpass_b = 1};
    memcpy(st_ds2.bytes, &ds2, sizeof ds2);
    state_op(OP_BIND_STATE, &st_ds2);
    state_op(OP_BIND_PROGRAM, &bpR);
    draw_(&mesh_draw, NULL);
    rp_end();

    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "first probe split depth sub completed");

    // Verify demand_record wrote the marking pipeline's R row before background compilation finished.
    const char *user_path = getenv("DM_PSO_USER");
    int mark_rows_early = 0;
    if (user_path && *user_path) {
        NSString *txt = [NSString stringWithContentsOfFile:@(user_path) encoding:NSUTF8StringEncoding error:nil];
        for (NSString *line in [txt componentsSeparatedByString:@"\n"]) {
            if (![line hasPrefix:@"R\t"]) continue;
            pso_skey sk;
            if (!pso_skey_parse([line substringFromIndex:2].UTF8String, &sk) &&
                !strcmp(sk.vs, vs->key) && !strcmp(sk.fs, fsp->key) &&
                sk.k.chmask == 0 && sk.k.blend_en == 0 && sk.k.a2c == 0 && sk.k.atest == 0 &&
                sk.k.logic == 0 && sk.k.early_read_only == 0 && sk.k.pool_mark_off == 0)
                mark_rows_early++;
        }
    }
    CHECK(mark_rows_early == 1, "deferred marking pipeline recorded its canonical R row to pso_user.tsv");

    // Drain pp_bg_queue so the background marking pipeline build completes before the next probe frame.
    {
        dispatch_queue_t qs[8]; int nq = 0;
        for (int i = 0; i < 9; i++) {
            dispatch_queue_t q = pp_bg_queue(); int seen = 0;
            for (int j = 0; j < nq; j++) seen |= q == qs[j];
            if (seen) break;
            if (nq < 8) qs[nq++] = q;
        }
        for (int i = 0; i < nq; i++) dispatch_sync(qs[i], ^{});
    }

    // Second probe frame (frame 60): claims completed marking pipeline, issues mark draw, counts it, sets g_seen_buf.
    atomic_store(&g_cur_frame, 60);
    uint64_t taken0 = g_pp_taken, bp_n0 = g_bp_pso_n;
    mtl_sub_begin();
    R.clear_c[0] = 1; R.clear_d = 1;
    state_op(OP_BIND_STATE, &st_ds1);
    state_op(OP_BIND_PROGRAM, &bpP);
    draw_(&mesh_draw, NULL);
    CHECK(g_pm_split_draws == splits0 + 1, "next probe frame claimed background marking pipeline and issued mark draw");
    CHECK(g_pp_taken == taken0 + 1 && g_bp_pso_n == bp_n0 + 1, "claimed marking pipeline accounted in g_pp_taken and g_bp_pso_n");
    CHECK(S.chmask.mask == 0xfu && S.ds.dt == 1 && S.ds.dw == 1 && g_pso_dirty == 0 && g_dss_dirty == 0,
          "pm_mark_draw preserved S and did not dirty PSO/DSS caches");
    rp_end();

    state_op(OP_BIND_STATE, &st_ds2);
    state_op(OP_BIND_PROGRAM, &bpR);
    draw_(&mesh_draw, NULL);
    rp_end();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "second probe split depth sub completed");

    uint8_t *px = calloc((size_t)W * H * 4, 1);
    [ct getBytes:px bytesPerRow:(NSUInteger)W * 4 fromRegion:MTLRegionMake2D(0, 0, W, H) mipmapLevel:0];
    int covered = 0, eq_fail = 0;
    for (int i = 0; i < W * H * 4; i += 4) if (px[i + 3]) { covered++; if (px[i] != 255) eq_fail++; }
    free(px);
    CHECK(covered > 40000, "sloped perspective mesh rasterized over target");
    CHECK(eq_fail == 0, "probe-frame split preserved rasterizer depth (0 Pass-2 EQUAL failures)");
    uint32_t seen0 = g_seen_buf ? ((const uint32_t *)g_seen_buf.contents)[0] : 0;
    CHECK((seen0 & (1u << 7)) != 0, "marking draw recorded texture ID 7 in g_seen_buf");

    // Verify completion did not append a duplicate R row.
    int mark_rows_after = 0;
    if (user_path && *user_path) {
        NSString *txt = [NSString stringWithContentsOfFile:@(user_path) encoding:NSUTF8StringEncoding error:nil];
        for (NSString *line in [txt componentsSeparatedByString:@"\n"]) {
            if (![line hasPrefix:@"R\t"]) continue;
            pso_skey sk;
            if (!pso_skey_parse([line substringFromIndex:2].UTF8String, &sk) &&
                !strcmp(sk.vs, vs->key) && !strcmp(sk.fs, fsp->key) &&
                sk.k.chmask == 0 && sk.k.blend_en == 0 && sk.k.a2c == 0 && sk.k.atest == 0 &&
                sk.k.logic == 0 && sk.k.early_read_only == 0 && sk.k.pool_mark_off == 0)
                mark_rows_after++;
        }
    }
    CHECK(mark_rows_after == 1, "marking pipeline completion deduplicated R row in pso_user.tsv");

    // Third probe frame (frame 90): hot g_pso cache hit without re-counting g_bp_pso_n.
    atomic_store(&g_cur_frame, 90);
    uint64_t bp_n1 = g_bp_pso_n;
    mtl_sub_begin();
    R.clear_c[0] = 1; R.clear_d = 1;
    state_op(OP_BIND_STATE, &st_ds1);
    state_op(OP_BIND_PROGRAM, &bpP);
    draw_(&mesh_draw, NULL);
    CHECK(g_pm_split_draws == splits0 + 2 && g_bp_pso_n == bp_n1, "cached marking pipeline hit g_pso without recounting g_bp_pso_n");
    rp_end();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "third probe split depth sub completed");

    // Resident g_pbase fast path (e.g. after g_pp slot reclamation): specializes directly without deferring.
    if (g_comp4) {
        pso_key mk; pso_key_fill(&mk, vs, fsp, g_pass.cfmt, g_pass.dfmt, g_pass.sfmt, g_pass.samples, 0);
        mk.chmask = 0; mk.blend_en = 0; memset(mk.blend, 0, sizeof mk.blend);
        mk.a2c = 0; mk.atest = 0; mk.logic = 0; mk.early_read_only = 0; mk.pool_mark_off = 0;
        pso_key_norm(&mk, 0);
        hm_rel(nvn_hm_del(&g_pso, &mk));
        atomic_store(&g_cur_frame, 120);
        unsigned long long def1 = g_pm_split_deferred;
        uint64_t bp_n2 = g_bp_pso_n;
        mtl_sub_begin();
        R.clear_c[0] = 1; R.clear_d = 1;
        state_op(OP_BIND_STATE, &st_ds1);
        state_op(OP_BIND_PROGRAM, &bpP);
        draw_(&mesh_draw, NULL);
        CHECK(g_pm_split_draws == splits0 + 3 && g_pm_split_deferred == def1 && g_bp_pso_n == bp_n2 + 1,
              "resident g_pbase marking base specialized immediately without deferring");
        rp_end();
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "resident-base probe split depth sub completed");
    }
    atomic_store(&g_cur_frame, saved_frame);
}

static void test_m4_end_up_preserves_cb_state(void) {
    // Ending encoders on the separate upload command buffer (g_up_cb) must not clear g_cb's barrier/relaxed state.
    g_last_end_relaxed = 1;
    g_prim_pend = 1;
    g_rp_wrote_buf = 1;
    up_begin();
    up_flush();
    CHECK(g_last_end_relaxed == 1 && g_prim_pend == 1 && g_rp_wrote_buf == 1,
          "up_flush (m4_end_up) preserves g_cb relaxed/prim/wrote state");
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatDepth32Float width:8 height:8 mipmapped:NO];
    td.storageMode = MTLStorageModePrivate;
    td.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
    id<MTLTexture> dt = [g_dev newTextureWithDescriptor:td];
    CHECK(dt != nil, "created depth texture for tex_zero_fill check");
    if (dt) {
        tex_zero_fill(dt);
        CHECK(g_last_end_relaxed == 1 && g_prim_pend == 1 && g_rp_wrote_buf == 1,
              "tex_zero_fill render clear on g_up_cb preserves g_cb relaxed/prim/wrote state");
    }
    g_last_end_relaxed = 0;
    g_prim_pend = 0;
    g_rp_wrote_buf = 0;
}

// A program's pipelines by what they are made from (pso_keyed_find, DM_NVN_PSO_KEYED): a draw that finds its program's pipeline there must draw with the pipeline pso_get_ returns
// for the state as it is, whichever way that state was written. For each writer of what pso_key_fill reads (the four blend-side states, the vertex attributes and streams, the pass
// formats, the draw's flags, a whole-state restore, a PSO_DIRTY() of another reason and the pipeline tables' rotation): changed, the draw asks the pipeline table and draws with
// its answer; changed back, it finds the first pipeline again without asking
static uint64_t k_hit(void) { uint64_t h, m; mtl_pso_keyed_stats(&h, &m); return h; }
static uint64_t k_miss(void) { uint64_t h, m; mtl_pso_keyed_stats(&h, &m); return m; }
static void *k_draw(const p_draw *d, NvProg *pr, const char *what, int want_hit, void *want_ps, void *not_ps) {
    uint64_t h0 = k_hit(), m0 = k_miss();
    draw_(d, NULL);
    void *used = (__bridge void *)g_enc_pso, *table = pso_get_ref_pm(pr, -1, 0);
    char l[200];
    snprintf(l, sizeof l, "keyed: %s: the draw used the pipeline the table gives for this state", what); CHECK(used && used == table, l);
    if (want_hit > 0) { snprintf(l, sizeof l, "keyed: %s: found by its state, the table not asked", what); CHECK(k_hit() == h0 + 1 && k_miss() == m0, l); }
    if (want_hit == 0) { snprintf(l, sizeof l, "keyed: %s: the table was asked", what); CHECK(k_hit() == h0 && k_miss() == m0 + 1, l); }
    if (want_ps) { snprintf(l, sizeof l, "keyed: %s: the first pipeline again", what); CHECK(used == want_ps, l); }
    if (not_ps) { snprintf(l, sizeof l, "keyed: %s: another pipeline than the first", what); CHECK(used != not_ps, l); }
    return used;
}
static void test_pso_keyed(uint8_t *pool) {
    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct VOut { float4 pos [[position]]; };\n"
        "vertex VOut vs_k(uint vid [[vertex_id]]) {\n"
        "    float2 p[3] = {float2(-1,-1), float2(3,-1), float2(-1,3)};\n"
        "    return {float4(p[vid % 3], 0.5, 1.0)};\n"
        "}\n"
        "struct VIn { float3 p [[attribute(0)]]; };\n"
        "vertex VOut vs_kin(VIn in [[stage_in]], uint vid [[vertex_id]]) {\n"
        "    float2 p[3] = {float2(-1,-1), float2(3,-1), float2(-1,3)};\n"
        "    return {float4(p[vid % 3] + in.p.xy * 0.0, 0.5, 1.0)};\n"
        "}\n"
        "fragment float4 fs_k() { return float4(1, 0.5, 0, 0.5); }\n"
        "fragment float4 fs_k2() { return float4(0, 0.5, 1, 0.5); }\n"
        "[[early_fragment_tests]] fragment float4 fs_k2_early() { return float4(0, 0.5, 1, 0.5); }\n"
        options:nil error:&err];
    CHECK(lib != nil, "keyed: compiled test shaders");
    if (!lib) return;
    NvShader *vs = [NvShader new]; vs->stage = 0; vs->fn = [lib newFunctionWithName:@"vs_k"]; snprintf(vs->key, sizeof vs->key, "8800000000000030_b");
    NvShader *fs = [NvShader new]; fs->stage = 1; fs->fn = [lib newFunctionWithName:@"fs_k"]; snprintf(fs->key, sizeof fs->key, "8800000000000031_b");
    fs->rf.color_known = 1; fs->rf.color_mask = 1;
    NvShader *fs2 = [NvShader new]; fs2->stage = 1; fs2->fn = [lib newFunctionWithName:@"fs_k2"]; snprintf(fs2->key, sizeof fs2->key, "8800000000000032_b");
    fs2->early_fn = [lib newFunctionWithName:@"fs_k2_early"]; fs2->early_read_only = 1; fs2->rf.color_known = 1; fs2->rf.color_mask = 1;
    NvShader *vsin = [NvShader new]; vsin->stage = 0; vsin->fn = [lib newFunctionWithName:@"vs_kin"]; snprintf(vsin->key, sizeof vsin->key, "8800000000000033_b");
    vsin->rf.nv = 1; vsin->rf.v[0].loc = 0; vsin->rf.v[0].nvn = 0; vsin->rf.v[0].ct = NVN_CT_FLOAT; memset(vsin->rf.v[0].sh, 0xff, sizeof vsin->rf.v[0].sh);
    NvProg *prv = [NvProg new]; prv->sh[0] = vsin; prv->sh[1] = fs;
    prog_t pgv = {.magic = MAGIC('P','R','O','G'), .serial = 95003}; serial_put(pgv.serial, prv);
    NvProg *pr = [NvProg new]; pr->sh[0] = vs; pr->sh[1] = fs;
    NvProg *pr2 = [NvProg new]; pr2->sh[0] = vs; pr2->sh[1] = fs2;
    prog_t pg = {.magic = MAGIC('P','R','O','G'), .serial = 95001}; serial_put(pg.serial, pr);
    prog_t pg2 = {.magic = MAGIC('P','R','O','G'), .serial = 95002}; serial_put(pg2.serial, pr2);
    tex_t c8, c16, dtex;
    make_tex(&c8, 95010, NVN_FORMAT_RGBA8); make_tex(&c16, 95011, NVN_FORMAT_RGBA16F); make_tex(&dtex, 95012, NVN_FORMAT_DEPTH32F);

    mtl_sub_begin(); state_reset();
    memset(&R, 0, sizeof R);
    R.rt.n = 1; R.rt.color[0] = &c8; R.rt.depth = &dtex; R.has_rt = 1; g_setrt_n++;
    p_bind_state st_col = {.kind = 1}; color_st col = {.blend_en = 1, .alpha_func = NVN_ALPHA_FUNC_ALWAYS, .logic_op = NVN_LOGIC_OP_COPY}; memcpy(st_col.bytes, &col, sizeof col);
    state_op(OP_BIND_STATE, &st_col);
    p_bind_state st_ch = {.kind = 2}; chmask_st cm = {.mask = 0xfu}; memcpy(st_ch.bytes, &cm, sizeof cm);
    state_op(OP_BIND_STATE, &st_ch);
    p_bind_state st_ms = {.kind = 3}; ms_st ms = {0}; memcpy(st_ms.bytes, &ms, sizeof ms);
    state_op(OP_BIND_STATE, &st_ms);
    p_bind_state st_bl = {.kind = 0}; blend_st bl = S.blend[0]; bl.src_rgb = NVN_BLEND_FUNC_SRC_ALPHA; bl.dst_rgb = NVN_BLEND_FUNC_ONE_MINUS_SRC_ALPHA; memcpy(st_bl.bytes, &bl, sizeof bl);
    state_op(OP_BIND_STATE, &st_bl);
    p_bind_state st_ds = {.kind = 5};
    ds_st ds = {.dt = 1, .dw = 1, .df = NVN_DEPTH_FUNC_LEQUAL, .sf_f = NVN_STENCIL_FUNC_ALWAYS, .sf_b = NVN_STENCIL_FUNC_ALWAYS, .fail_f = 1, .zfail_f = 1, .zpass_f = 1, .fail_b = 1, .zfail_b = 1, .zpass_b = 1};
    memcpy(st_ds.bytes, &ds, sizeof ds);
    state_op(OP_BIND_STATE, &st_ds);
    p_bind_program bp = {.prog = &pg, .stages = 3}, bp2 = {.prog = &pg2, .stages = 3};
    p_bind_program bpv = {.prog = &pgv, .stages = 3};
    p_draw tri = {.prim = 4, .first = 0, .count = 3, .instances = 1};
    state_op(OP_BIND_PROGRAM, &bp);
    CHECK(pso_keyed_on(), "keyed: on by default");

    void *ps0 = k_draw(&tri, pr, "first draw", 0, NULL, NULL);
    CHECK(g_enc != nil, "keyed: render pass opened");

    // The blend state of target 0, and back
    p_bind_state st_bl2 = {.kind = 0}; blend_st bl2 = bl; bl2.src_rgb = NVN_BLEND_FUNC_ONE; bl2.dst_rgb = NVN_BLEND_FUNC_ONE; memcpy(st_bl2.bytes, &bl2, sizeof bl2);
    state_op(OP_BIND_STATE, &st_bl2);
    void *ps_bl2 = k_draw(&tri, pr, "blend function changed", 0, NULL, ps0);
    state_op(OP_BIND_STATE, &st_bl);
    k_draw(&tri, pr, "blend function back", 1, ps0, NULL);
    state_op(OP_BIND_STATE, &st_bl2);
    k_draw(&tri, pr, "blend function changed again", 1, ps_bl2, NULL);
    state_op(OP_BIND_STATE, &st_bl);
    k_draw(&tri, pr, "blend function back again", 1, ps0, NULL);

    // The colour state (blend enable), the channel mask and the multisample state (alpha to coverage)
    p_bind_state st_col2 = {.kind = 1}; color_st col2 = col; col2.blend_en = 0; memcpy(st_col2.bytes, &col2, sizeof col2);
    state_op(OP_BIND_STATE, &st_col2);
    k_draw(&tri, pr, "blending off", 0, NULL, ps0);
    state_op(OP_BIND_STATE, &st_col);
    k_draw(&tri, pr, "blending on again", 1, ps0, NULL);
    p_bind_state st_ch2 = {.kind = 2}; chmask_st cm2 = {.mask = 0x7u}; memcpy(st_ch2.bytes, &cm2, sizeof cm2);
    state_op(OP_BIND_STATE, &st_ch2);
    k_draw(&tri, pr, "channel mask changed", 0, NULL, ps0);
    state_op(OP_BIND_STATE, &st_ch);
    k_draw(&tri, pr, "channel mask back", 1, ps0, NULL);
    p_bind_state st_ms2 = {.kind = 3}; ms_st ms2 = {.a2c = 1}; memcpy(st_ms2.bytes, &ms2, sizeof ms2);
    state_op(OP_BIND_STATE, &st_ms2);
    k_draw(&tri, pr, "alpha to coverage on", 0, NULL, ps0);
    state_op(OP_BIND_STATE, &st_ms);
    k_draw(&tri, pr, "alpha to coverage off", 1, ps0, NULL);

    // The bounded storage slots whose length tests a pipeline keeps (NvShader.sb_live, the upper byte of pso_flags): one more slot is another pipeline, and nothing else changed
    fs->rf.sblen_fits = 1;
    atomic_store(&fs->sb_live, 1u);
    void *ps_sb1 = k_draw(&tri, pr, "one storage slot keeps its length tests", 0, NULL, NULL);
    atomic_store(&fs->sb_live, 3u);
    k_draw(&tri, pr, "a second storage slot keeps its length tests", 0, NULL, NULL);
    atomic_store(&fs->sb_live, 1u);   // the host never clears a slot: here only to find the kept pipelines again
    k_draw(&tri, pr, "one slot again", 1, ps_sb1, NULL);
    atomic_store(&fs->sb_live, 0u); fs->rf.sblen_fits = 0;
    k_draw(&tri, pr, "no bounded storage again", 1, ps0, NULL);

    // The vertex layout, as far as the program's vertex shader reads it (pso_keyed_vl). This one reads no attribute: whatever is bound, it finds its pipeline
    p_bind_vattr va0 = {.n = 0}, va1 = {.n = 1}, va2 = {.n = 2}, va1o = {.n = 1};
    va_st a0 = {.fmt = NVN_FORMAT_RGB32F, .offset = 0, .stream = 0}, a1 = {.fmt = NVN_FORMAT_RG32F, .offset = 0, .stream = 1}, a0o = {.fmt = NVN_FORMAT_RGB32F, .offset = 4, .stream = 0};
    memcpy(&va1.st[0], &a0, 4); memcpy(&va2.st[0], &a0, 4); memcpy(&va2.st[1], &a1, 4); memcpy(&va1o.st[0], &a0o, 4);
    p_bind_vstream vst = {.n = 2}; vst.st[0] = (vs_st){.stride = 16, .divisor = 0}; vst.st[1] = (vs_st){.stride = 8, .divisor = 0};
    p_bind_vstream vst_s0 = vst; vst_s0.st[0].stride = 20;
    p_bind_vstream vst_s1 = vst; vst_s1.st[1].stride = 12;
    state_op(OP_BIND_VSTREAM, &vst);
    k_draw(&tri, pr, "vertex streams bound, no attribute read", 1, ps0, NULL);
    state_op(OP_BIND_VATTR, &va1);
    k_draw(&tri, pr, "an attribute bound that the shader does not read", 1, ps0, NULL);
    // A vertex shader that reads attribute 0: the attribute and the stream it names are the pipeline's; attribute 1 and its stream are not
    p_bind_vbuf1 bv0 = {.index = 0, .addr = (uint64_t)(uintptr_t)(pool + 0x5000), .size = 256}, bv1 = {.index = 1, .addr = (uint64_t)(uintptr_t)(pool + 0x6000), .size = 256};
    state_op(OP_BIND_VBUF1, &bv0); state_op(OP_BIND_VBUF1, &bv1);
    state_op(OP_BIND_PROGRAM, &bpv);
    void *v0 = k_draw(&tri, prv, "a shader reading attribute 0", 0, NULL, ps0);
    state_op(OP_BIND_VATTR, &va2);
    k_draw(&tri, prv, "attribute 1 bound, which it does not read", 1, v0, NULL);
    state_op(OP_BIND_VSTREAM, &vst_s1);
    k_draw(&tri, prv, "the stride of attribute 1's stream changed", 1, v0, NULL);
    state_op(OP_BIND_VATTR, &va1o);
    void *v1 = k_draw(&tri, prv, "attribute 0's offset changed", 0, NULL, v0);
    state_op(OP_BIND_VATTR, &va2);
    k_draw(&tri, prv, "attribute 0's offset back", 1, v0, NULL);
    state_op(OP_BIND_VSTREAM, &vst_s0);
    void *v2 = k_draw(&tri, prv, "the stride of attribute 0's stream changed", 0, NULL, v0);
    CHECK(v2 != v1, "keyed: a pipeline of its own for the other stride");
    state_op(OP_BIND_VSTREAM, &vst);
    k_draw(&tri, prv, "the stride of attribute 0's stream back", 1, v0, NULL);
    state_op(OP_BIND_VATTR, &va1o);
    k_draw(&tri, prv, "attribute 0's offset changed again", 1, v1, NULL);
    state_op(OP_BIND_PROGRAM, &bp);
    k_draw(&tri, pr, "the first program under that layout", 1, ps0, NULL);
    state_op(OP_BIND_VATTR, &va0);
    k_draw(&tri, pr, "vertex attributes unbound", 1, ps0, NULL);

    // More states than a program keeps pipelines for: each draw still uses the table's pipeline for its state
    for (int round = 0; round < 2; round++) for (unsigned m = 1; m <= 2 * PSO_K_WAYS; m++) {
        p_bind_state st = {.kind = 2}; chmask_st c = {.mask = m}; memcpy(st.bytes, &c, sizeof c);
        state_op(OP_BIND_STATE, &st);
        k_draw(&tri, pr, "channel masks in turn", -1, NULL, NULL);
    }
    state_op(OP_BIND_STATE, &st_ch);
    k_draw(&tri, pr, "after the channel masks", -1, ps0, NULL);

    // The draw's flags: a fragment shader with an early-test entry point draws with it under a read-only depth test (pso_early_read_only)
    state_op(OP_BIND_PROGRAM, &bp2);
    void *q0 = k_draw(&tri, pr2, "second program", 0, NULL, ps0);
    p_bind_state st_dsro = {.kind = 5}; ds_st dsro = ds; dsro.dw = 0; memcpy(st_dsro.bytes, &dsro, sizeof dsro);
    state_op(OP_BIND_STATE, &st_dsro);
    void *q1 = k_draw(&tri, pr2, "read-only depth test (early fragment tests)", 0, NULL, q0);
    state_op(OP_BIND_STATE, &st_ds);
    k_draw(&tri, pr2, "depth writes again", 1, q0, NULL);
    state_op(OP_BIND_STATE, &st_dsro);
    k_draw(&tri, pr2, "read-only depth test again", 1, q1, NULL);
    state_op(OP_BIND_STATE, &st_ds);
    state_op(OP_BIND_PROGRAM, &bp);
    k_draw(&tri, pr, "first program again", -1, ps0, NULL);

    // The pass: another colour format is another pipeline; a new pass with the first formats finds the first one
    rp_end();
    R.rt.color[0] = &c16; g_setrt_n++;
    void *ps16 = k_draw(&tri, pr, "pass with an RGBA16F target", 0, NULL, ps0);
    rp_end();
    R.rt.color[0] = &c8; g_setrt_n++;
    uint64_t pass0 = g_pass.serial;
    k_draw(&tri, pr, "new pass with the first formats", 1, ps0, NULL);
    CHECK(g_pass.serial != pass0, "keyed: that was another pass");
    rp_end();
    R.rt.color[0] = &c16; g_setrt_n++;
    k_draw(&tri, pr, "RGBA16F target again", 1, ps16, NULL);
    rp_end();
    R.rt.color[0] = &c8; g_setrt_n++;
    k_draw(&tri, pr, "first target again", 1, ps0, NULL);

    // The whole state replaced and restored (the lookahead scans and the internal draws: memcpy of S, state_restore_caches)
    static typeof(S) save, other;
    memcpy(&save, &S, sizeof S);
    state_op(OP_BIND_STATE, &st_bl2); memcpy(&other, &S, sizeof S);
    memcpy(&S, &save, sizeof S); state_restore_caches(); prog_resolve();
    k_draw(&tri, pr, "state restored to the first", 1, ps0, NULL);
    memcpy(&S, &other, sizeof S); g_pso_dirty = 1; state_restore_caches(); prog_resolve();   // as state_reset and mtl_queue_activate replace it
    k_draw(&tri, pr, "state replaced with the other blend function", 1, ps_bl2, NULL);
    memcpy(&S, &save, sizeof S); g_pso_dirty = 1; state_restore_caches(); prog_resolve();
    k_draw(&tri, pr, "state restored again", 1, ps0, NULL);

    // A PSO_DIRTY() of another reason, and the pipeline tables' rotation: the entries fall, the table is asked
    PSO_DIRTY();
    k_draw(&tri, pr, "after PSO_DIRTY()", 0, ps0, NULL);
    k_draw(&tri, pr, "the same draw again", -1, ps0, NULL);
    state_op(OP_BIND_STATE, &st_bl2);
    k_draw(&tri, pr, "other blend function after PSO_DIRTY()", 0, ps_bl2, NULL);
    state_op(OP_BIND_STATE, &st_bl);
    k_draw(&tri, pr, "first blend function after PSO_DIRTY()", 1, ps0, NULL);
    pso_cache_rotate_all("test", 0);
    k_draw(&tri, pr, "after the pipeline tables' rotation", 0, NULL, NULL);
    state_op(OP_BIND_STATE, &st_bl2);
    k_draw(&tri, pr, "other blend function after the rotation", 0, NULL, NULL);
    state_op(OP_BIND_STATE, &st_bl);
    k_draw(&tri, pr, "first blend function after the rotation", 1, NULL, NULL);

    // Rasterizer discard: neither kept nor found by state
    { uint64_t h0 = k_hit(), m0 = k_miss(); p_rast_discard rd = {.on = 1};
      state_op(OP_RAST_DISCARD, &rd); draw_(&tri, NULL);
      CHECK(k_hit() == h0 && k_miss() == m0, "keyed: a draw under rasterizer discard neither looks its pipeline up by state nor keeps it");
      rd.on = 0; state_op(OP_RAST_DISCARD, &rd);
      k_draw(&tri, pr, "after rasterizer discard (its switch does not drop what the program keeps)", 1, NULL, NULL); }
    rp_end();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "keyed: submission completed");

    // The numbers (pso_cid): the same bytes keep their number while the table lasts (it is emptied when three quarters full), and no number ever stands for two contents
    { enum { N = 6000, KEYS = 500, ROWS = 64 }; static pso_cid_row rows[ROWS]; pso_cid_tab tab = {rows, ROWS, 0}; static uint64_t owner[N + 8], last[KEYS]; uint64_t first = g_pso_cid_next; int bad = 0, kept = 0, same = 0; uint64_t rng = 88172645463325252ull;
      for (int i = 0; i < N; i++) {
          rng ^= rng << 13; rng ^= rng >> 7; rng ^= rng << 17;
          uint32_t key = (uint32_t)(rng % (i < N / 2 ? 40 : KEYS)), len = 4 + key % 7; uint8_t b[16] = {0}; memcpy(b, &key, 4);   // first fewer contents than the table holds, then more
          uint64_t id = pso_cid(&tab, b, len), id2 = pso_cid(&tab, b, len);
          if (id != id2) bad++; else kept++;
          if (id < first || id - first >= N) { bad++; continue; }
          if (owner[id - first] && owner[id - first] != key + 1ull) bad++;
          owner[id - first] = key + 1ull;
          if (i < N / 2) { if (last[key] && last[key] != id) bad++; else if (last[key]) same++; last[key] = id; }
      }
      CHECK(same > N / 2 - 100, "keyed: contents that fit the table keep their numbers");
      CHECK(!bad && kept == N, "keyed: a number stands for one content only, and the same content asked twice in a row keeps its number"); }
}

int main(void) {
    @autoreleasepool {
        char pso_user_tmp[] = "/tmp/t_draw_cache_pso_user.XXXXXX";
        int ufd = mkstemp(pso_user_tmp);
        if (ufd >= 0) {
            close(ufd);
            setenv("DM_PSO_USER", pso_user_tmp, 1);
            setenv("DM_PSO_MANIFEST", "off", 1);
            setenv("DM_PSO_ARCHIVE", "off", 1);
        }
        mtl_init();
        mtl_pc_claim();   // exercise replay-thread fast paths (same thread identity as nq_worker)
        size_t plen = 65536;
        uint8_t *pool = mmap(NULL, plen, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
        CHECK(pool != MAP_FAILED, "allocated guest memory pool");
        if (pool != MAP_FAILED) {
            mtl_pool_add(pool, plen);
            test_cbsize_and_arg_patch(pool);
            test_pso_dyn_vbuf_border_udc(pool);
            test_probe_split_depth();
            test_pso_keyed(pool);
            test_m4_end_up_preserves_cb_state();
            mtl_drain();
            mtl_pool_del(pool);
            munmap(pool, plen);
        }
        if (g_pso_user) { fclose(g_pso_user); g_pso_user = NULL; }
        if (ufd >= 0) unlink(pso_user_tmp);
        printf("t_draw_cache: %d checks, %d failed\n", checks, failed);
        return failed ? 1 : 0;
    }
}
