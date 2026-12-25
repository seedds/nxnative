// Argument blocks are valid by binding generation (g_args_gen / g_args_ugen, encode_args_), not by a stage flag the latest encode clears: after a binding change and another shader's
// encode on the same stage, the first shader writes its block again (PR #2249's sequence); with no change, shaders that take turns on a stage keep their blocks; a uniform-only change
// patches each block once. bind_stages never hands back the slot of the bound combined program for a new combination, so OP_BIND_PROGRAM sees the change.
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int test_ounce;
int dm_sdk_ounce(void) { return test_ounce; }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

static NvShader *shader(id<MTLLibrary> lib, NSString *name) {
    static uint64_t identity = 0x7200000000000000ull;
    NvShader *s = [NvShader new]; s->stage = 2; s->fn = [lib newFunctionWithName:name]; s->rf.nb = 2;
    snprintf(s->key, sizeof s->key, "%016llx_b", (unsigned long long)identity++);
    s->ae = [s->fn newArgumentEncoderWithBufferIndex:0]; s->arg_len = s->ae.encodedLength;
    s->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 0};
    s->rf.b[1] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 1};
    return s;
}
static uint64_t enc_n(void) { uint64_t e, r, p; mtl_args_stats(&e, &r, &p); return e; }
static uint64_t reuse_n(void) { uint64_t e, r, p; mtl_args_stats(&e, &r, &p); return r; }
static uint64_t patch_n(void) { uint64_t e, r, p; mtl_args_stats(&e, &r, &p); return p; }
static void bind_ssbo(void *addr) { p_bind_buf b = {.stage = 2, .index = 0, .addr = (uint64_t)addr, .size = 64}; state_op(OP_BIND_SSBO, &b); }
static void bind_ubo(void *addr) { p_bind_buf b = {.stage = 2, .index = 0, .addr = (uint64_t)addr, .size = 16}; state_op(OP_BIND_UBO, &b); }

// Exercise the graphics c0 layout through a geometry-stage kernel. Its only explicit SBUFP is slot 0,
// but c0 also exposes slot 5 and the NVN2 acceleration structure address table.
static void c0_delta(uint8_t *data, id<MTLTexture> t1, id<MTLTexture> t2) {
    const nvn_rbind excluded[] = {
        {.kind = NVN_RB_IMG}, {.kind = NVN_RB_TEXU, .n = 2}, {.kind = NVN_RB_SAMPU, .sreg = DMSH_SREG_C2, .soff = 1},
        {.kind = NVN_RB_TEX, .dtt = MTLTextureTypeTextureBuffer}, {.kind = NVN_RB_TEX, .f1d = 1, .tbx = 1},
        {.kind = NVN_RB_TEX, .reg = 32}, {.kind = NVN_RB_TEXP}, {.kind = NVN_RB_DRV2}
    };
    for (size_t i = 0; i < sizeof excluded / sizeof *excluded; i++) {
        NvShader *other = [NvShader new]; other->rf.nb = 2; other->rf.drv_read[0] = 1;
        other->rf.drv_read[2] = excluded[i].kind == NVN_RB_DRV2;
        other->rf.b[0] = (nvn_rbind){.kind = NVN_RB_DRV0}; other->rf.b[1] = excluded[i];
        CHECK(!args_delta_ok(other), "c0 delta excludes images, arrays, buffer views, pools and c2");
    }
    NSString *src = [NSString stringWithFormat:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
         "struct A { device uint4 *out [[id(0)]]; constant uint *cb [[id(1)]]; constant uint *c0 [[id(2)]];"
         "texture2d<float> tex [[id(3)]]; sampler samp [[id(4)]]; };\n"
         "kernel void test_c0(constant A &a [[buffer(0)]]) {"
         "  uint r = uint(round(a.tex.sample(a.samp, float2(0.5f), level(0)).r * 255.0f));"
         "  a.out[a.cb[0]] = uint4(r, a.c0[%d], a.c0[%d], a.c0[%d]); }\n",
         (DMSH_C0_SSBO_GS + 5 * DMSH_C0_ROW + 8) / 4, DMSH_C0_AS / 4, DMSH_C0_BASE_INSTANCE / 4];
    NSError *error = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:src options:nil error:&error];
    CHECK(lib != nil, "c0 shader compiles"); if (!lib) return;
    NvShader *s = shader(lib, @"test_c0");
    s->rf.nb = 5; s->rf.drv_read[0] = 1;
    s->rf.b[2] = (nvn_rbind){.kind = NVN_RB_DRV0, .aid = 2};
    s->rf.b[3] = (nvn_rbind){.kind = NVN_RB_TEX, .aid = 3, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    s->rf.b[4] = (nvn_rbind){.kind = NVN_RB_SAMPT, .aid = 4};
    id<MTLComputePipelineState> ps = [g_dev newComputePipelineStateWithFunction:s->fn error:&error];
    CHECK(ps != nil, "c0 pipeline"); if (!ps) return;
    uint8_t pixels[64];
    memset(pixels, 10, sizeof pixels); [t1 replaceRegion:MTLRegionMake2D(0, 0, 4, 4) mipmapLevel:0 withBytes:pixels bytesPerRow:16];
    memset(pixels, 20, sizeof pixels); [t2 replaceRegion:MTLRegionMake2D(0, 0, 4, 4) mipmapLevel:0 withBytes:pixels bytesPerRow:16];
    samp_par sp = {0}; mtl_reg_samp(95, &sp);
    const uint32_t expected[][4] = {{10,64,0,0}, {20,64,0,0}, {10,32,0,0}, {20,32,0x123400,0}, {10,32,0x123400,7}};
    uint32_t *out = (uint32_t *)(data + 8192);
    memset(out, 0, sizeof expected);
    test_ounce = 1;
    mtl_sub_begin(); state_reset(); args_dirty_all();
    id<MTL4ComputeCommandEncoder> en = enc_c_begin();
    p_bind_buf dst = {.stage = 2, .index = 0, .addr = (uintptr_t)out, .size = sizeof expected};
    p_bind_buf extra = {.stage = 2, .index = 5, .addr = (uintptr_t)(data + 12288), .size = 64};
    state_op(OP_BIND_SSBO, &dst); state_op(OP_BIND_SSBO, &extra);
    uint64_t e = enc_n(), r = reuse_n(), p = patch_n(), c0 = 0;
    uint32_t old_base = g_draw_binst; g_draw_binst = 0;
    for (unsigned i = 0; i < sizeof expected / sizeof *expected; i++) {
        uint32_t *cb = (uint32_t *)(data + 16384 + i * 256); cb[0] = i; bind_ubo(cb);
        if (i == 2) { extra.size = 32; state_op(OP_BIND_SSBO, &extra); }
        if (i == 3) {
            p_bind_as as = {.stage = 2, .index = 0, .address = 0x123400};
            as_exec_bind(&as);
            uint64_t gen = g_args_seq;
            CHECK(g_args_dgen[2] == gen && gen > s->ab_dgen, "AS bind invalidates c0 in the stage generation sequence");
            as_exec_bind(&as);
            CHECK(g_args_seq == gen, "rebinding the same AS preserves the generation");
        }
        if (i == 4) g_draw_binst = 7;
        p_bind_tex1 tex = {.stage = 2, .slot = 0, .h = (95u << 20) | (925u + (i & 1))};
        state_op(OP_BIND_TEX1, &tex);
        CHECK(encode_args((id<MTLCommandEncoder>)en, s, 2, 0), "c0 encoded");
        if (i == 0) {
            c0 = ((uint64_t *)s->ab_cpu)[2];
            tex.slot = 7; state_op(OP_BIND_TEX1, &tex);
            CHECK(encode_args((id<MTLCommandEncoder>)en, s, 2, 0) && reuse_n() == r + 1, "unused TEX slot reuses c0 block");
        } else if (i == 1) {
            CHECK(enc_n() == e + 1 && patch_n() == p + 1 && ((uint64_t *)s->ab_cpu)[2] == c0, "TEX + UBO patch keeps c0");
        } else CHECK(enc_n() == e + i, "SSBO outside reflection, AS and base instance each refresh c0");
        enc_c_pso(en, ps); enc_c_dispatch(en, MTLSizeMake(1,1,1), MTLSizeMake(1,1,1));
    }
    p_bind_handles img = {.stage = 2, .n = 1, .h = {925}};
    state_op(OP_BIND_IMG, &img);
    CHECK(encode_args((id<MTLCommandEncoder>)en, s, 2, 0) && enc_n() == e + 5, "image changes still invalidate the whole stage");
    s->ab_sbuf_epoch = 1;
    state_op(OP_BIND_TEX1, &(p_bind_tex1){.stage = 2, .slot = 0, .h = (95u << 20) | 926u});
    CHECK(encode_args((id<MTLCommandEncoder>)en, s, 2, 0) && enc_n() == e + 6, "sparse-buffer blocks stay off the TEX delta path");
    enc_c_end(en);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "c0 GPU submission completed"); mtl_drain();
    CHECK(!memcmp(out, expected, sizeof expected), "GPU read each draw's texture, SSBO size, AS address and base instance");
    // The same c0 guard also covers stage-specific fields outside the slot-generation counters.
    NvShader *other = [NvShader new]; other->rf.drv_read[0] = 1;
    other->ab_cbgen = g_cbgen + 1; other->ab_epoch = g_arena_epoch; other->ab_pass = g_pass.serial + 1;
    other->ab_samples = g_pass.samples + 1;
    CHECK(!ab_scope_ok(other, 1), "different sample count forbids cross-pass fragment c0 reuse");
    memcpy(other->ab_mtk_dim, g_mtk_dim, sizeof g_mtk_dim); other->ab_mtk_dim[0]++;
    other->mesh_kind = 1; CHECK(!ab_mtk_c0_ok(other, 3), "different grid invalidates task c0");
    other->mesh_kind = 2; CHECK(!ab_mtk_c0_ok(other, 4), "different grid invalidates mesh c0");
    mtl_reg_samp(95, NULL);
    g_draw_binst = old_base; test_ounce = 0;
}

static void composite_slots(void) {
    // NCMP + 1 vertex programs and one fragment program: every vertex program with the fragment one is a combination of its own
    enum { N = 65 }; static prog_t pv[N], pf = {.serial = 930000};
    NvShader *fs = [NvShader new]; fs->stage = 1; NvProg *fp = [NvProg new]; fp->sh[1] = fs; serial_put(pf.serial, fp);
    NSMutableArray *keep = [NSMutableArray array];
    for (int k = 0; k < N; k++) { pv[k].serial = 930001 + k; NvShader *vs = [NvShader new]; vs->stage = 0; NvProg *vp = [NvProg new]; vp->sh[0] = vs; serial_put(pv[k].serial, vp); [keep addObject:vs]; }
    memset(S.bst, 0, sizeof S.bst); S.prog = NULL;
    bind_stages(&pf, 2);
    const prog_t *first = NULL;
    for (int k = 0; k < N - 1; k++) { const prog_t *c = bind_stages(&pv[k], 1); if (!k) first = c; S.prog = c; }   // the ring full, the first combination next to be replaced
    S.prog = bind_stages(&pv[0], 1);
    CHECK(S.prog == first, "binding the first combination again finds its slot");
    uint64_t sg_before = atomic_load(&g_ser_gen), pg_before = atomic_load(&g_prog_ser_gen);
    const prog_t *np = bind_stages(&pv[N - 1], 1);
    CHECK(np != S.prog, "a new combination never takes the bound combination's slot");
    CHECK(atomic_load(&g_ser_gen) == sg_before && atomic_load(&g_prog_ser_gen) > pg_before,
          "bind_stages ring churn advances g_prog_ser_gen without bumping texture g_ser_gen");
    CHECK(np && prog_get(np)->sh[0] == keep[N - 1] && prog_get(np)->sh[1] == fs, "the new combination holds its own stages");
    CHECK(prog_get(S.prog)->sh[0] == keep[0], "the bound combination is left as it was");
    memset(S.bst, 0, sizeof S.bst); S.prog = NULL;
}

int main(void) { @autoreleasepool {
    mtl_init();
    NSError *error = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct Args { device uint *p [[id(0)]]; constant uint *c [[id(1)]]; };\n"
        "kernel void va(constant Args &a [[buffer(0)]]) { a.p[0] += a.c[0]; }\n"
        "kernel void vb(constant Args &a [[buffer(0)]]) { a.p[1] = 0xb; }\n" options:nil error:&error];
    CHECK(lib != nil, "synthetic shaders compile"); if (!lib) return 1;
    NvShader *a = shader(lib, @"va"), *b = shader(lib, @"vb");
    uint8_t *data; if (posix_memalign((void **)&data, getpagesize(), 32768)) return 1;
    memset(data, 0, 32768); mtl_pool_add(data, 32768);
    uint32_t *x = (uint32_t *)data, *y = (uint32_t *)(data + 4096), *u1 = (uint32_t *)(data + 8192), *u2 = (uint32_t *)(data + 12288), *u3 = (uint32_t *)(data + 16384);
    u1[0] = 1; u2[0] = 16;
    NSError *e = nil;
    id<MTLComputePipelineState> pa = [g_dev newComputePipelineStateWithFunction:a->fn error:&e], pb = [g_dev newComputePipelineStateWithFunction:b->fn error:&e];
    CHECK(pa && pb, "pipelines"); if (!pa || !pb) return 1;
    mtl_sub_begin(); state_reset();
    id<MTL4ComputeCommandEncoder> en = enc_c_begin(); args_dirty_all();
    #define RUN(sh, ps) do { CHECK(encode_args((id<MTLCommandEncoder>)en, sh, 2, 0), #sh " encoded"); enc_c_pso(en, ps); enc_c_dispatch(en, MTLSizeMake(1,1,1), MTLSizeMake(1,1,1)); \
                             [en barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice]; } while (0)
    bind_ssbo(x); bind_ubo(u1);
    uint64_t e0 = enc_n(), r0 = reuse_n();
    RUN(a, pa);   // x[0] += 1
    CHECK(enc_n() == e0 + 1, "the first encode writes a block");
    RUN(a, pa);   // x[0] += 1
    CHECK(enc_n() == e0 + 1 && reuse_n() == r0 + 1, "the same shader with nothing changed reuses its block");
    // the sequence of PR #2249: a binding change, another shader of the stage writes its block, then the first shader again
    bind_ssbo(y);
    CHECK(args_changed(2), "a storage binding changes the stage's generation");
    RUN(b, pb);   // y[1] = 0xb
    CHECK(!args_changed(2), "the other shader's block is written at the new generation");
    uint64_t e1 = enc_n(), r1 = reuse_n();
    RUN(a, pa);   // y[0] += 1
    CHECK(enc_n() == e1 + 1 && reuse_n() == r1, "the first shader writes its block again after another shader's encode");
    // nothing changed: shaders that take turns on the stage keep their blocks
    uint64_t e2 = enc_n(), r2 = reuse_n();
    RUN(b, pb); RUN(a, pa); RUN(b, pb);   // y[0] += 1
    CHECK(enc_n() == e2 && reuse_n() == r2 + 3, "shaders taking turns with no binding change reuse their blocks");
    // a uniform-only change: each shader's block is patched once, then reused
    bind_ubo(u2);
    uint64_t e3 = enc_n(), p3 = patch_n(), r3 = reuse_n();
    RUN(a, pa);   // y[0] += 16
    RUN(b, pb);
    RUN(a, pa);   // y[0] += 16
    CHECK(enc_n() == e3 && patch_n() == p3 + 2 && reuse_n() == r3 + 1, "a uniform change patches each shader's block once");
    enc_c_end(en);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "submission completed"); mtl_drain();
    CHECK(x[0] == 2, "the first two dispatches wrote the first storage binding");
    CHECK(y[0] == 34 && y[1] == 0xb, "after the change every dispatch wrote the new binding, with the uniform buffer bound at the time");
    composite_slots();
    // args_cbuf_only patch across an arena rollover: allocate the patched block at the end of the current arena,
    // then let cbsize_table inside the patch loop roll g_cur_arena over to a new arena.
    {
        id<MTLLibrary> lib2 = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
            "struct Args2 { device uint *p [[id(0)]]; constant uint *c [[id(1)]]; constant uint *sz [[id(2)]]; };\n"
            "kernel void vc(constant Args2 &a [[buffer(0)]]) { a.p[0] += a.c[0] + (a.sz[0] > 0 ? 1u : 0u); }\n" options:nil error:&error];
        CHECK(lib2 != nil, "synthetic cbsize shader compiles");
        NvShader *vc = [NvShader new]; vc->stage = 2; vc->fn = [lib2 newFunctionWithName:@"vc"]; vc->rf.nb = 3;
        snprintf(vc->key, sizeof vc->key, "72000000000000ff_c");
        vc->ae = [vc->fn newArgumentEncoderWithBufferIndex:0]; vc->arg_len = vc->ae.encodedLength;
        vc->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 0};
        vc->rf.b[1] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 1};
        vc->rf.b[2] = (nvn_rbind){.kind = NVN_RB_CBSIZE, .reg = 0, .aid = 2};
        id<MTLComputePipelineState> pvc = [g_dev newComputePipelineStateWithFunction:vc->fn error:&e];
        CHECK(pvc != nil, "cbsize pipeline"); if (!pvc) return 1;

        x[0] = 0;
        mtl_sub_begin(); state_reset();
        id<MTL4ComputeCommandEncoder> en2 = enc_c_begin(); args_dirty_all();
        bind_ssbo(x); bind_ubo(u1);
        #define RUN2(sh, ps) do { CHECK(encode_args((id<MTLCommandEncoder>)en2, sh, 2, 0), #sh " encoded"); enc_c_pso(en2, ps); enc_c_dispatch(en2, MTLSizeMake(1,1,1), MTLSizeMake(1,1,1)); \
                                  [en2 barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice]; } while (0)
        RUN2(vc, pvc);   // full encode: x[0] += u1[0] + 1 (= 2)

        bind_ubo(u2);
        size_t arg_step = (vc->arg_len + 255) & ~(size_t)255;
        if (!g_cur_arena || g_cur_arena->used + arg_step > g_cur_arena->len) {
            id<MTLBuffer> tmp; arena_alloc(arg_step, &tmp);
        }
        g_cur_arena->used = g_cur_arena->len - arg_step;
        NvArena *old_arena = g_cur_arena;
        size_t expected_off = old_arena->used;
        uint64_t expected_gpu = old_arena->gpu + expected_off;

        uint64_t p_before = patch_n();
        g_arena_epoch++; // force cbsize_table_u to allocate so this test exercises arena rollover inside patch
        RUN2(vc, pvc);   // patched encode across arena rollover: x[0] += u2[0] + 1 (= 17 -> total 19)
        CHECK(patch_n() == p_before + 1, "cbsize shader used args_cbuf_only patch path");
        CHECK(g_cur_arena != old_arena, "cbsize_table inside patch rolled over to a new arena");
        CHECK(vc->ab_buf == old_arena->buf && vc->ab_off == expected_off, "patched block stayed in the old arena at the expected offset");
        CHECK(vc->ab_gpu == expected_gpu, "patched block GPU address matches its own arena, not the rolled-over arena");
        enc_c_end(en2);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "rollover submission completed"); mtl_drain();
        CHECK(x[0] == 19, "GPU read the patched argument block from the old arena");
        #undef RUN2
    }
    // ub_padded across an arena rollover: short UBO + partial deferred update (ubp_get) after ub_padded takes the last slot of g_cur_arena.
    {
        id<MTLLibrary> lib3 = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
            "struct Args3 { device uint *p [[id(0)]]; constant uint *c [[id(1)]]; };\n"
            "kernel void vd(constant Args3 &a [[buffer(0)]]) { a.p[0] = a.c[0] + a.c[1] + a.c[79]; }\n" options:nil error:&error];
        CHECK(lib3 != nil, "synthetic ub_padded shader compiles");
        NvShader *vd = [NvShader new]; vd->stage = 2; vd->fn = [lib3 newFunctionWithName:@"vd"]; vd->rf.nb = 2;
        snprintf(vd->key, sizeof vd->key, "72000000000000fe_d");
        vd->ae = [vd->fn newArgumentEncoderWithBufferIndex:0]; vd->arg_len = vd->ae.encodedLength;
        vd->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 0};
        vd->rf.b[1] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 1, .fixw = 80};
        id<MTLComputePipelineState> pvd = [g_dev newComputePipelineStateWithFunction:vd->fn error:&e];
        CHECK(pvd != nil, "ub_padded pipeline"); if (!pvd) return 1;

        x[0] = 0; u3[0] = 7; u3[1] = 0;
        mtl_sub_begin(); state_reset();
        id<MTL4ComputeCommandEncoder> en3 = enc_c_begin(); args_dirty_all();
        bind_ssbo(x);
        p_bind_buf b3 = {.stage = 2, .index = 0, .addr = (uint64_t)u3, .size = 16};
        state_op(OP_BIND_UBO, &b3);
        uint32_t patch_val = 42;
        mtl_sub_update(&patch_val, (uint64_t)u3 + 4, 4);   // partial deferred update inside [u3, u3+16) -> ub_padded calls ubp_get

        size_t pad_step = (4u * 80u + 255u) & ~(size_t)255u;   // 512 bytes
        if (!g_cur_arena || g_cur_arena->used + pad_step > g_cur_arena->len) {
            id<MTLBuffer> tmp; arena_alloc(pad_step, &tmp);
        }
        g_cur_arena->used = g_cur_arena->len - pad_step;
        NvArena *old_arena = g_cur_arena;

        CHECK(encode_args((id<MTLCommandEncoder>)en3, vd, 2, 0), "vd encoded");
        CHECK(g_cur_arena != old_arena, "ubp_get inside ub_padded rolled over to a new arena");
        enc_c_pso(en3, pvd); enc_c_dispatch(en3, MTLSizeMake(1,1,1), MTLSizeMake(1,1,1));
        enc_c_end(en3);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "ub_padded rollover submission completed"); mtl_drain();
        CHECK(x[0] == 49, "GPU read the zero-padded UBO copy from the old arena");
    }
    // Switching graphics or compute programs preserves unaffected stages' argument blocks, and bindless pool shaders still patch on UBO-only changes while rebuilding on pool snapshot/base changes
    {
        id<MTLLibrary> lib4 = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
            "struct ArgsP { device uint *p [[id(0)]]; constant uint *c [[id(1)]]; const device uint64_t *pool [[id(2)]]; };\n"
            "kernel void vp(constant ArgsP &a [[buffer(0)]]) { a.p[0] = a.c[0] + (uint)(a.pool[0] != 0); }\n"
            "kernel void vp2(constant ArgsP &a [[buffer(0)]]) { a.p[0] = a.c[0] + 2u; }\n" options:nil error:&error];
        CHECK(lib4 != nil, "synthetic bindless-pool shader compiles");
        NvShader *vp = [NvShader new]; vp->stage = 2; vp->fn = [lib4 newFunctionWithName:@"vp"]; vp->rf.nb = 3; vp->rf.pool = 1; vp->rf.bindless = 1;
        snprintf(vp->key, sizeof vp->key, "72000000000000fd_p");
        vp->ae = [vp->fn newArgumentEncoderWithBufferIndex:0]; vp->arg_len = vp->ae.encodedLength;
        vp->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 0};
        vp->rf.b[1] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 1};
        vp->rf.b[2] = (nvn_rbind){.kind = NVN_RB_TEXP, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT, .aid = 2};
        NvShader *vp2 = [NvShader new]; vp2->stage = 2; vp2->fn = [lib4 newFunctionWithName:@"vp2"]; vp2->rf.nb = 2;
        snprintf(vp2->key, sizeof vp2->key, "72000000000000fc_p");
        vp2->ae = [vp2->fn newArgumentEncoderWithBufferIndex:0]; vp2->arg_len = vp2->ae.encodedLength;
        vp2->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 0};
        vp2->rf.b[1] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 1};
        prog_t p1 = {.magic = MAGIC('P', 'R', 'O', 'G'), .serial = 940001}, p2 = {.magic = MAGIC('P', 'R', 'O', 'G'), .serial = 940002}, pc = {.magic = MAGIC('P', 'R', 'O', 'G'), .serial = 940003};
        NvProg *np1 = [NvProg new]; np1->sh[2] = vp; serial_put(p1.serial, np1);
        NvProg *np2 = [NvProg new]; np2->sh[2] = vp2; serial_put(p2.serial, np2);
        NvProg *npc = [NvProg new]; npc->sh[5] = vp2; serial_put(pc.serial, npc);
        id<MTLComputePipelineState> pvp = [g_dev newComputePipelineStateWithFunction:vp->fn error:&e];
        id<MTLComputePipelineState> pvp2 = [g_dev newComputePipelineStateWithFunction:vp2->fn error:&e];
        CHECK(pvp && pvp2, "bindless-pool pipelines"); if (!pvp || !pvp2) return 1;

        // Verify SAMPP, IMGP, TEXQUERY, and TEXMETA are accepted with empty ab_hu_mask, while handle tables / push / RW bindless kinds stay excluded
        static const uint8_t ok_kinds[] = {NVN_RB_TEXP, NVN_RB_SAMPP, NVN_RB_IMGP, NVN_RB_TEXQUERY, NVN_RB_TEXMETA};
        for (size_t k = 0; k < sizeof ok_kinds / sizeof ok_kinds[0]; k++) {
            NvShader *s = [NvShader new]; s->rf.nb = 2;
            s->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0};
            s->rf.b[1] = (nvn_rbind){.kind = ok_kinds[k], .aid = 1};
            CHECK(args_cbuf_only(s) == 1 && s->ab_hu_mask == 0, "bindless pool/query kind allows CBUF-only patching");
        }
        static const nvn_rbind no_binds[] = {
            {.kind = NVN_RB_TEXH, .reg = 1, .aid = 1},
            {.kind = NVN_RB_SAMPH, .reg = 1, .aid = 1},
            {.kind = NVN_RB_IMGQ, .reg = 1, .aid = 1},
            {.kind = NVN_RB_SBUFQ, .reg = 1, .aid = 1},
            {.kind = NVN_RB_UBOP, .reg = 1, .aid = 1},
            {.kind = NVN_RB_SBUFU, .rw = 1, .reg = 16, .aid = 1},
            {.kind = NVN_RB_IMGU, .rw = 1, .reg = 1, .aid = 1},
            {.kind = NVN_RB_IMGU, .atom = 1, .reg = 1, .aid = 1},
            {.kind = NVN_RB_TEXU, .reg = 16, .aid = 1},
            {.kind = NVN_RB_TEXU, .reg = 1, .soff = 1, .sreg = 16, .aid = 1},
        };
        for (size_t k = 0; k < sizeof no_binds / sizeof no_binds[0]; k++) {
            NvShader *s = [NvShader new]; s->rf.nb = 2;
            s->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0};
            s->rf.b[1] = no_binds[k];
            CHECK(args_cbuf_only(s) == 0, "disallowed bindless/UBO kind stays excluded from patching");
        }
        {   // Up to 4 writable SBUFU bindings stay patchable (with ab_hu_mask tracking their UBO slot and sbw_note replay); 5+ stay excluded.
            NvShader *s4 = [NvShader new]; s4->rf.nb = 5;
            s4->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0};
            for (int k = 0; k < 4; k++) s4->rf.b[1 + k] = (nvn_rbind){.kind = NVN_RB_SBUFU, .rw = 1, .reg = 2, .off = 8 * k, .aid = 1 + k};
            CHECK(args_cbuf_only(s4) == 1 && s4->ab_hu_mask == (1u << 2), "up to 4 writable SBUFU bindings allow CBUF patching");
            NvShader *s5 = [NvShader new]; s5->rf.nb = 6;
            s5->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0};
            for (int k = 0; k < 5; k++) s5->rf.b[1 + k] = (nvn_rbind){.kind = NVN_RB_SBUFU, .rw = 1, .reg = 2, .off = 8 * k, .aid = 1 + k};
            CHECK(args_cbuf_only(s5) == 0, "more than 4 writable SBUFU bindings stay excluded from patching");
        }

        mtl_sub_begin(); state_reset();
        id<MTL4ComputeCommandEncoder> en4 = enc_c_begin(); args_dirty_all();
        bind_ssbo(x); bind_ubo(u1);
        p_bind_program bp1 = {&p1, 0x1f}, bp2 = {&p2, 0x1f}, bpc = {&pc, 0x20};
        uint64_t ep0 = enc_n(), pp0 = patch_n(), rp0 = reuse_n();
        state_op(OP_BIND_PROGRAM, &bp1);
        CHECK(encode_args((id<MTLCommandEncoder>)en4, vp, 2, 0), "vp encoded");
        state_op(OP_BIND_PROGRAM, &bp2);
        CHECK(encode_args((id<MTLCommandEncoder>)en4, vp2, 2, 0), "vp2 encoded");
        uint64_t g0 = g_args_gen[0], g1 = g_args_gen[1], g2 = g_args_gen[2], g3 = g_args_gen[3], g4 = g_args_gen[4], g5 = g_args_gen[5];
        state_op(OP_BIND_PROGRAM, &bpc);
        CHECK(g_args_gen[0] == g0 && g_args_gen[1] == g1 && g_args_gen[2] == g2 && g_args_gen[3] == g3 && g_args_gen[4] == g4 && g_args_gen[5] != g5, "compute program switch dirties only stage 5");
        state_op(OP_BIND_PROGRAM, &bp1);
        CHECK(encode_args((id<MTLCommandEncoder>)en4, vp, 2, 0), "vp reused after program switch");
        CHECK(enc_n() == ep0 + 2 && reuse_n() == rp0 + 1, "OP_BIND_PROGRAM switch with unchanged bindings reuses block");
        {   // Creating a new combined program in bind_stages must not invalidate cached argument blocks via g_ser_gen
            prog_t pf_mix = {.magic = MAGIC('P', 'R', 'O', 'G'), .serial = 940004};
            NvProg *npf = [NvProg new]; npf->sh[1] = vp2; prog_serial_put(pf_mix.serial, npf);
            p_bind_program bpf = {&pf_mix, 0x2};
            uint64_t sg_m = atomic_load(&g_ser_gen), e_m = enc_n(), r_m = reuse_n();
            state_op(OP_BIND_PROGRAM, &bpf);
            CHECK(atomic_load(&g_ser_gen) == sg_m, "per-stage combined program creation leaves g_ser_gen unchanged");
            CHECK(encode_args((id<MTLCommandEncoder>)en4, vp, 2, 0), "vp reused after combined program creation");
            CHECK(enc_n() == e_m && reuse_n() == r_m + 1, "combined program creation does not flush cached argument blocks");
            prog_serial_del(pf_mix.serial);
        }
        bind_ubo(u2);
        CHECK(encode_args((id<MTLCommandEncoder>)en4, vp, 2, 0), "vp patched after UBO change");
        CHECK(enc_n() == ep0 + 2 && patch_n() == pp0 + 1, "bindless pool shader uses patch path when only UBO changes");
        g_psnap_gen++;
        bind_ubo(u1);
        CHECK(encode_args((id<MTLCommandEncoder>)en4, vp, 2, 0), "vp patched after unrelated pool snapshot gen bump");
        CHECK(enc_n() == ep0 + 2 && patch_n() == pp0 + 2, "TEXP shader patches instead of full-encoding on pool snapshot bump");
        vp->rf.htab = 1; vp->ab_pool_ok = 0; g_psnap_gen++;
        bind_ubo(u2);
        CHECK(encode_args((id<MTLCommandEncoder>)en4, vp, 2, 0), "htab shader re-encoded after pool snapshot gen bump");
        CHECK(enc_n() == ep0 + 3 && patch_n() == pp0 + 2, "htab pool snapshot bump still forces full encode instead of patching");
        vp->rf.htab = 0; vp->ab_pool_ok = 0;
        enc_c_end(en4);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "bindless pool patch submission completed"); mtl_drain();
        serial_del(p1.serial); serial_del(p2.serial); serial_del(pc.serial);
    }
    // Bindless UBO-handle patching (ab_hu_mask) and replay-thread ubo_read base-pointer cache (g_ubo_rc).
    {
        // 1. ab_hu_mask exactness, including SAMPU/DMSH_SREG_C2 tracking b->reg when !raw_id
        {
            NvShader *s = [NvShader new]; s->rf.nb = 8;
            s->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0};
            s->rf.b[1] = (nvn_rbind){.kind = NVN_RB_TEXU, .reg = 1, .soff = 1, .sreg = 2, .aid = 1};
            s->rf.b[2] = (nvn_rbind){.kind = NVN_RB_SAMPU, .reg = 3, .soff = 1, .sreg = DMSH_SREG_C2, .raw_id = 0, .aid = 2};
            s->rf.b[3] = (nvn_rbind){.kind = NVN_RB_SAMPU, .reg = 7, .soff = 1, .sreg = DMSH_SREG_C2, .raw_id = 1, .aid = 3};
            s->rf.b[4] = (nvn_rbind){.kind = NVN_RB_SAMPU, .reg = 20, .soff = 1, .sreg = DMSH_SREG_C2, .raw_id = 0, .aid = 4};
            s->rf.b[5] = (nvn_rbind){.kind = NVN_RB_TBUFU, .reg = 4, .aid = 5};
            s->rf.b[6] = (nvn_rbind){.kind = NVN_RB_SBUFU, .rw = 0, .reg = 5, .aid = 6};
            s->rf.b[7] = (nvn_rbind){.kind = NVN_RB_IMGU, .rw = 0, .atom = 0, .reg = 6, .aid = 7};
            uint16_t want = (uint16_t)((1u << 1) | (1u << 2) | (1u << 3) | (1u << 4) | (1u << 5) | (1u << 6));
            CHECK(args_cbuf_only(s) == 1 && s->ab_hu_mask == want, "ab_hu_mask tracks TEXU/SAMPU(C2 !raw_id)/TBUFU/RO-SBUFU/RO-IMGU");
        }
        // 2. End-to-end GPU dispatch test: CBUF reg 0 changes patch cleanly while RO SBUFU in UBO reg 1 is unchanged;
        //    changing reg 1, sbw_note, pool_gen_cur() bump, or overlapping deferred OP_UPDATE_UB forces full encode.
        id<MTLLibrary> lib5 = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
            "struct Args5 { device uint *out [[id(0)]]; constant uint *cb0 [[id(1)]]; device const uint *sbufu [[id(2)]]; };\n"
            "kernel void vbl(constant Args5 &a [[buffer(0)]]) { a.out[0] += a.cb0[0] + a.sbufu[0]; }\n" options:nil error:&error];
        CHECK(lib5 != nil, "bindless SBUFU shader compiles");
        NvShader *vbl = [NvShader new]; vbl->stage = 2; vbl->fn = [lib5 newFunctionWithName:@"vbl"]; vbl->rf.nb = 3;
        snprintf(vbl->key, sizeof vbl->key, "72000000000000fb_u");
        vbl->ae = [vbl->fn newArgumentEncoderWithBufferIndex:0]; vbl->arg_len = vbl->ae.encodedLength;
        vbl->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 0};
        vbl->rf.b[1] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 1};
        vbl->rf.b[2] = (nvn_rbind){.kind = NVN_RB_SBUFU, .rw = 0, .reg = 1, .off = 0, .aid = 2};
        id<MTLComputePipelineState> pvbl = [g_dev newComputePipelineStateWithFunction:vbl->fn error:&e];
        CHECK(pvbl != nil, "bindless SBUFU pipeline"); if (!pvbl) return 1;

        uint32_t *sb1 = (uint32_t *)(data + 20480), *sb2 = (uint32_t *)(data + 24576);
        uint64_t *h1 = (uint64_t *)(data + 28672), *h2 = (uint64_t *)(data + 28928);
        sb1[0] = 100; sb2[0] = 1000;
        h1[0] = (uint64_t)(uintptr_t)sb1; h2[0] = (uint64_t)(uintptr_t)sb2;
        u1[0] = 1; u2[0] = 2; u3[0] = 5; x[0] = 0;

        mtl_pc_claim();
        mtl_sub_begin(); state_reset();
        id<MTL4ComputeCommandEncoder> en5 = enc_c_begin(); args_dirty_all();
        bind_ssbo(x);
        p_bind_buf bu0 = {.stage = 2, .index = 0, .addr = (uint64_t)(uintptr_t)u1, .size = 16};
        p_bind_buf bu1 = {.stage = 2, .index = 1, .addr = (uint64_t)(uintptr_t)h1, .size = 16};
        state_op(OP_BIND_UBO, &bu0); state_op(OP_BIND_UBO, &bu1);

        #define RUN5(sh, ps) do { CHECK(encode_args((id<MTLCommandEncoder>)en5, sh, 2, 0), #sh " encoded"); enc_c_pso(en5, ps); enc_c_dispatch(en5, MTLSizeMake(1,1,1), MTLSizeMake(1,1,1)); \
                                  [en5 barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice]; } while (0)
        uint64_t e5 = enc_n(), p5 = patch_n(), r5 = reuse_n();
        RUN5(vbl, pvbl);   // full encode: x[0] += 1 + 100 (= 101)
        CHECK(enc_n() == e5 + 1, "bindless shader first draw full-encodes");

        bu0.addr = (uint64_t)(uintptr_t)u2; state_op(OP_BIND_UBO, &bu0);
        RUN5(vbl, pvbl);   // patch hit (only cb0 changed): x[0] += 2 + 100 (= 203)
        CHECK(enc_n() == e5 + 1 && patch_n() == p5 + 1, "changing plain CBUF slot patches bindless shader");

        RUN5(vbl, pvbl);   // exact reuse: x[0] += 2 + 100 (= 305)
        CHECK(enc_n() == e5 + 1 && reuse_n() == r5 + 1, "unchanged bindings reuse patched bindless block");

        bu1.addr = (uint64_t)(uintptr_t)h2; state_op(OP_BIND_UBO, &bu1);
        RUN5(vbl, pvbl);   // handle UBO changed -> full encode: x[0] += 2 + 1000 (= 1307)
        CHECK(enc_n() == e5 + 2 && patch_n() == p5 + 1, "changing handle UBO reg forces full encode");

        // Unrelated deferred OP_UPDATE_UB (on u3, disjoint from h2) leaves bindless patch eligible when cb0 changes
        ubd_dirty((uint64_t)(uintptr_t)u3, (uint64_t)(uintptr_t)u3 + 16);
        bu0.addr = (uint64_t)(uintptr_t)u1; state_op(OP_BIND_UBO, &bu0);
        RUN5(vbl, pvbl);   // patch hit: x[0] += 1 + 1000 (= 2308)
        CHECK(enc_n() == e5 + 2 && patch_n() == p5 + 2, "unrelated ubd_dirty keeps bindless shader patchable");

        // Overlapping ubd_dirty on handle UBO reg 1 forces full encode
        h2[0] = (uint64_t)(uintptr_t)sb1;
        ubd_dirty((uint64_t)(uintptr_t)h2, (uint64_t)(uintptr_t)h2 + 16);
        RUN5(vbl, pvbl);   // full encode: x[0] += 1 + 100 (= 2409)
        CHECK(enc_n() == e5 + 3 && patch_n() == p5 + 2, "overlapping ubd_dirty on handle UBO forces full encode");

        // sbw_note invalidates bindless patch epoch
        sbw_note((uint64_t)(uintptr_t)y, 64, SBW_GPU);
        bu0.addr = (uint64_t)(uintptr_t)u2; state_op(OP_BIND_UBO, &bu0);
        RUN5(vbl, pvbl);   // full encode: x[0] += 2 + 100 (= 2511)
        CHECK(enc_n() == e5 + 4 && patch_n() == p5 + 2, "sbw_note forces full encode on bindless shader");

        // pool_gen_cur() bump invalidates bindless patch epoch
        uint8_t *tmp_pool = NULL;
        if (posix_memalign((void **)&tmp_pool, getpagesize(), 4096) == 0) {
            mtl_pool_add(tmp_pool, 4096);
            bu0.addr = (uint64_t)(uintptr_t)u1; state_op(OP_BIND_UBO, &bu0);
            RUN5(vbl, pvbl);   // full encode: x[0] += 1 + 100 (= 2612)
            CHECK(enc_n() == e5 + 5 && patch_n() == p5 + 2, "pool_gen bump forces full encode on bindless shader");
            mtl_pool_del(tmp_pool);
            free(tmp_pool);
        } else {
            x[0] += 101;
        }
        enc_c_end(en5);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "bindless UBO patch submission completed"); mtl_drain();
        CHECK(x[0] == 2612, "bindless UBO patch GPU results match across patch, reuse, handle swap, and invalidations");
        #undef RUN5

        // 3. g_ubo_rc bounds, wraparound, caching, and invalidation
        {
            p_bind_buf saved = S.ubo[1][0];
            memset(&g_ubo_rc[1][0], 0, sizeof g_ubo_rc[1][0]);
            uint32_t v = 0;
            S.ubo[1][0] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)sb1, .size = 64};
            CHECK(ubo_read(1, 0, -4, sizeof v, &v) == 0 && v == 0, "ubo_read rejects negative offset");
            S.ubo[1][0] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)sb1, .size = (UINT64_MAX - (uint64_t)(uintptr_t)sb1) + 16ull};
            CHECK(ubo_read(1, 0, 0, sizeof v, &v) == 1 && v == 100, "ubo_read handles wrapping u->addr + u->size via slow path");
            CHECK(g_ubo_rc[1][0].base == NULL, "g_ubo_rc refuses to cache wrapping UBO");
            S.ubo[1][0] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)sb1, .size = 64};
            CHECK(ubo_read(1, 0, 0, sizeof v, &v) == 1 && v == 100 && g_ubo_rc[1][0].base == (const uint8_t *)sb1, "g_ubo_rc caches valid UBO base pointer");
            uint64_t pg0 = g_ubo_rc[1][0].pgen;
            uint8_t *tp = NULL;
            if (posix_memalign((void **)&tp, getpagesize(), 4096) == 0) {
                mtl_pool_add(tp, 4096);
                CHECK(ubo_read(1, 0, 0, sizeof v, &v) == 1 && v == 100 && g_ubo_rc[1][0].pgen != pg0, "g_ubo_rc refreshes on pool_gen bump");
                mtl_pool_del(tp); free(tp);
            }
            uint64_t dg0 = g_ubo_rc[1][0].dgen;
            sbw_note((uint64_t)(uintptr_t)y, 64, SBW_GPU);
            CHECK(ubo_read(1, 0, 0, sizeof v, &v) == 1 && v == 100 && g_ubo_rc[1][0].dgen != dg0, "g_ubo_rc refreshes on sbw_note");

            // Disjoint pend_add preserves c->base and c->dgen while advancing c->pend_n
            pend_reset();
            uint32_t saved_sb1_1 = sb1[1];
            sb1[1] = 200;
            CHECK(ubo_read(1, 0, 0, sizeof v, &v) == 1 && v == 100 && g_ubo_rc[1][0].base == (const uint8_t *)sb1, "g_ubo_rc primes after pend_reset");
            uint64_t dg1 = g_ubo_rc[1][0].dgen;
            int pn0 = g_ubo_rc[1][0].pend_n;
            CHECK(pend_add((uint64_t)(uintptr_t)y, 16, 1) >= 0, "disjoint pend_add succeeds");
            v = 0xdeadbeefu;
            CHECK(ubo_read(1, 0, 0, sizeof v, &v) == 1 && v == 100 && g_ubo_rc[1][0].base == (const uint8_t *)sb1 && g_ubo_rc[1][0].dgen == dg1 && g_ubo_rc[1][0].pend_n == g_npend && g_ubo_rc[1][0].pend_n > pn0,
                  "disjoint pend_add preserves ubo_read cache and returns guest data");
            v = 0xdeadbeefu;
            CHECK(ubo_read(1, 0, 4, sizeof v, &v) == 1 && v == 200 && g_ubo_rc[1][0].base == (const uint8_t *)sb1, "second read after disjoint pend_add hits fast path");

            // Overlapping inline pend_add invalidates c->base and returns the inline-updated bytes
            id<MTLBuffer> ubuf = [g_dev newBufferWithLength:64 options:MTLResourceStorageModeShared];
            uint32_t nv = 777;
            memcpy(ubuf.contents, &nv, sizeof nv);
            int pi = pend_add((uint64_t)(uintptr_t)sb1, 4, 1);
            CHECK(pi >= 0, "overlapping inline pend_add succeeds");
            if (pi >= 0) { g_upd[g_nupd] = (upd_ent){(uint64_t)(uintptr_t)sb1, 0, ubuf}; g_pend_upd[pi] = (uint32_t)++g_nupd; }
            v = 0xdeadbeefu;
            CHECK(ubo_read(1, 0, 0, sizeof v, &v) == 1 && v == 777 && g_ubo_rc[1][0].base == NULL && g_ubo_rc[1][0].state == 2,
                  "overlapping inline pend_add invalidates c->base and returns new inline bytes");
            v = 0xdeadbeefu;
            CHECK(ubo_read(1, 0, 4, sizeof v, &v) == 1 && v == 200 && g_ubo_rc[1][0].base == NULL,
                  "non-overlapping offset in inline-dirtied UBO still returns clean guest data");

            // Overlapping non-inline GPU pend_add and g_pend_over invalidate c->base and zero out on failed read
            pend_reset();
            CHECK(ubo_read(1, 0, 0, sizeof v, &v) == 1 && v == 100 && g_ubo_rc[1][0].base == (const uint8_t *)sb1, "g_ubo_rc re-primes before GPU copy test");
            CHECK(pend_add((uint64_t)(uintptr_t)sb1, 16, 2) >= 0, "overlapping non-inline pend_add succeeds");
            v = 0xdeadbeefu;
            CHECK(ubo_read(1, 0, 0, sizeof v, &v) == 1 && v == 100 && g_ubo_rc[1][0].base == NULL,
                  "overlapping non-inline GPU pend_add invalidates c->base and falls back cleanly");
            pend_reset();
            CHECK(ubo_read(1, 0, 0, sizeof v, &v) == 1 && v == 100 && g_ubo_rc[1][0].base == (const uint8_t *)sb1, "g_ubo_rc re-primes before g_pend_over test");
            g_pend_over = 1;
            v = 0xdeadbeefu;
            CHECK(ubo_read(1, 0, 0, sizeof v, &v) == 1 && v == 100 && g_ubo_rc[1][0].base == NULL,
                  "g_pend_over invalidates c->base and falls back cleanly");
            S.ubo[1][0] = (p_bind_buf){.addr = 0x10000ull, .size = 64};
            v = 0xdeadbeefu;
            CHECK(ubo_read(1, 0, 0, sizeof v, &v) == 0 && v == 0, "failed ubo_read under g_pend_over zeroes output");
            pend_reset();

            // Non-pend_add invalidations (snapshot, arena, deferred flush, sparse gen) invalidate c->base / refresh dgen/sgen
            S.ubo[1][0] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)sb1, .size = 64};
            CHECK(ubo_read(1, 0, 0, sizeof v, &v) == 1 && v == 100 && g_ubo_rc[1][0].base == (const uint8_t *)sb1, "g_ubo_rc re-primes for non-pend invalidations");
            dg1 = g_ubo_rc[1][0].dgen;
            mtl_ubq_set(NULL);
            CHECK(ubo_read(1, 0, 0, sizeof v, &v) == 1 && v == 100 && g_ubo_rc[1][0].dgen != dg1, "g_ubo_rc refreshes on mtl_ubq_set");
            dg1 = g_ubo_rc[1][0].dgen;
            arena_begin();
            CHECK(ubo_read(1, 0, 0, sizeof v, &v) == 1 && v == 100 && g_ubo_rc[1][0].dgen != dg1, "g_ubo_rc refreshes on arena_begin");
            dg1 = g_ubo_rc[1][0].dgen;
            arena_commit(0);
            CHECK(ubo_read(1, 0, 0, sizeof v, &v) == 1 && v == 100 && g_ubo_rc[1][0].dgen != dg1, "g_ubo_rc refreshes on arena_commit");
            dg1 = g_ubo_rc[1][0].dgen;
            ubd_flush();
            CHECK(ubo_read(1, 0, 0, sizeof v, &v) == 1 && v == 100 && g_ubo_rc[1][0].dgen != dg1, "g_ubo_rc refreshes on ubd_flush");
            g_ubo_rc[1][0].sgen = nvn_sparse_gen() + 1;
            CHECK(ubo_read(1, 0, 0, sizeof v, &v) == 1 && v == 100 && g_ubo_rc[1][0].sgen == nvn_sparse_gen(), "g_ubo_rc refreshes on sparse_gen mismatch");
            sb1[1] = saved_sb1_1;
            S.ubo[1][0] = saved;
        }
    }
    // Per-slot descriptor metadata (NVN_RB_TEXMETA): GPU reads the 6-word row for a 3D separate texture slot and an image slot,
    // preserves the metadata across UBO-only patches, and refreshes on texture re-bind and descriptor re-registration (g_reg_gen).
    {
        id<MTLLibrary> libm = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
            "struct Meta { uint data[6]; };\n"
            "struct ArgsM { device uint *out [[id(0)]]; constant uint *cb0 [[id(1)]]; const device Meta *m131 [[id(2)]]; const device Meta *m32 [[id(3)]]; };\n"
            "kernel void km(constant ArgsM &a [[buffer(0)]]) {\n"
            "    uint base = a.cb0[0] * 12u;\n"
            "    for (uint i = 0; i < 6; i++) { a.out[base + i] = a.m131->data[i]; a.out[base + 6 + i] = a.m32->data[i]; }\n"
            "}\n" options:nil error:&error];
        CHECK(libm != nil, "texmeta shader compiles");
        NvShader *sm = [NvShader new]; sm->stage = 2; sm->fn = [libm newFunctionWithName:@"km"]; sm->rf.nb = 4;
        snprintf(sm->key, sizeof sm->key, "72000000000000fa_m");
        sm->ae = [sm->fn newArgumentEncoderWithBufferIndex:0]; sm->arg_len = sm->ae.encodedLength;
        sm->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 0};
        sm->rf.b[1] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 1};
        sm->rf.b[2] = (nvn_rbind){.kind = NVN_RB_TEXMETA, .reg = 131, .aid = 2};
        sm->rf.b[3] = (nvn_rbind){.kind = NVN_RB_TEXMETA, .reg = 32, .aid = 3};
        id<MTLComputePipelineState> psm = [g_dev newComputePipelineStateWithFunction:sm->fn error:&e];
        CHECK(psm != nil, "texmeta pipeline"); if (!psm) return 1;

        tex_t vol = {.d = {.target = NVN_TEXTURE_TARGET_3D, .width = 256, .height = 256, .depth = 32, .levels = 4}};
        tex_t img0 = {.d = {.target = NVN_TEXTURE_TARGET_2D_ARRAY, .width = 64, .height = 48, .depth = 6, .levels = 2}, .L = {.layers = 6}};
        mtl_reg_tex(920, &vol, NULL);
        mtl_reg_tex(921, &img0, NULL);

        uint32_t *outm = (uint32_t *)(data + 4096);
        memset(outm, 0xff, 48 * sizeof(uint32_t));
        uint32_t *c0 = (uint32_t *)(data + 8192), *c1 = (uint32_t *)(data + 8448), *c2 = (uint32_t *)(data + 8704), *c3 = (uint32_t *)(data + 8960);
        c0[0] = 0; c1[0] = 1; c2[0] = 2; c3[0] = 3;

        mtl_sub_begin(); state_reset();
        id<MTL4ComputeCommandEncoder> enm = enc_c_begin(); args_dirty_all();
        p_bind_buf bs = {.stage = 2, .index = 0, .addr = (uint64_t)(uintptr_t)outm, .size = 256};
        state_op(OP_BIND_SSBO, &bs);
        p_bind_buf bu = {.stage = 2, .index = 0, .addr = (uint64_t)(uintptr_t)c0, .size = 256};
        state_op(OP_BIND_UBO, &bu);
        S.tex[2][131] = 920; S.img[2][0] = 921; args_dirty(2);
        uint64_t em0 = enc_n(), pm0 = patch_n();
        #define RUNM() do { CHECK(encode_args((id<MTLCommandEncoder>)enm, sm, 2, 0), "texmeta encoded"); enc_c_pso(enm, psm); enc_c_dispatch(enm, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1)); } while (0)
        RUNM();   // slot 0: full encode, vol 256x256x32 l=4 + img0 64x48x6 l=2
        CHECK(enc_n() == em0 + 1, "texmeta initial full encode");
        // UBO-only change patches CBUF while preserving both 24-byte metadata pointers
        bu.addr = (uint64_t)(uintptr_t)c1; state_op(OP_BIND_UBO, &bu);
        RUNM();   // slot 1: CBUF-only patch, same dimensions
        CHECK(enc_n() == em0 + 1 && patch_n() == pm0 + 1, "texmeta uses CBUF-only patch when only UBO changes");
        // Re-registering tid 920 with a base_level=1 view bumps g_reg_gen -> full encode refreshes dimensions to 128x128x16 l=2
        view_t mv = {.set_levels = 1, .base_level = 1, .nlevels = 2};
        mtl_reg_tex(920, &vol, &mv);
        bu.addr = (uint64_t)(uintptr_t)c2; state_op(OP_BIND_UBO, &bu);
        RUNM();   // slot 2: full encode after g_reg_gen bump
        CHECK(enc_n() == em0 + 2 && patch_n() == pm0 + 1, "texmeta re-encodes after texture re-registration");
        // Unbinding slot 131 zeroes its metadata while keeping image slot 0 intact
        S.tex[2][131] = 0; args_dirty(2);
        bu.addr = (uint64_t)(uintptr_t)c3; state_op(OP_BIND_UBO, &bu);
        RUNM();   // slot 3: full encode with unbound slot 131
        CHECK(enc_n() == em0 + 3, "texmeta re-encodes after texture unbind");
        #undef RUNM
        enc_c_end(enm);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "texmeta GPU submission completed"); mtl_drain();
        const uint32_t w_vol0[6] = {256, 256, 32, 4, 1, 7};
        const uint32_t w_vol1[6] = {128, 128, 16, 2, 1, 7};
        const uint32_t w_img0[6] = {64, 48, 6, 2, 1, 3};
        const uint32_t w_zero[6] = {0, 0, 0, 0, 0, 0};
        CHECK(!memcmp(outm + 0, w_vol0, sizeof w_vol0) && !memcmp(outm + 6, w_img0, sizeof w_img0), "texmeta slot 0 reads 3D texture and 2D-array image metadata");
        CHECK(!memcmp(outm + 12, w_vol0, sizeof w_vol0) && !memcmp(outm + 18, w_img0, sizeof w_img0), "texmeta slot 1 preserves metadata across CBUF-only patch");
        CHECK(!memcmp(outm + 24, w_vol1, sizeof w_vol1) && !memcmp(outm + 30, w_img0, sizeof w_img0), "texmeta slot 2 reflects re-registered mip view");
        CHECK(!memcmp(outm + 36, w_zero, sizeof w_zero) && !memcmp(outm + 42, w_img0, sizeof w_img0), "texmeta slot 3 zeroes unbound slot while keeping image slot 0");
        mtl_reg_tex(920, NULL, NULL);
        mtl_reg_tex(921, NULL, NULL);
    }
    // Pool-table slot patching (encode_args_patch_pool): when g_psnap_gen bumps because an unrelated pool changed,
    // a TEXP shader reuses its existing argument block with 0 allocations; when its own TEXP pool forks, it patches
    // only the pool pointer without falling back to encode_args_slow.
    {
        id<MTLLibrary> libp = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
            "struct Pool { uint n; uint pad; uint64_t seen; uint64_t rids[1]; };\n"
            "struct ArgsP { device uint64_t *out [[id(0)]]; constant uint *cb0 [[id(1)]]; const device Pool *pool [[id(2)]]; };\n"
            "kernel void kp(constant ArgsP &a [[buffer(0)]]) { a.out[a.cb0[0]] = a.pool->rids[925]; }\n" options:nil error:&error];
        CHECK(libp != nil, "pool patch shader compiles");
        NvShader *sp = [NvShader new]; sp->stage = 2; sp->fn = [libp newFunctionWithName:@"kp"]; sp->rf.nb = 3; sp->rf.pool = 1;
        snprintf(sp->key, sizeof sp->key, "72000000000000f9_p");
        sp->ae = [sp->fn newArgumentEncoderWithBufferIndex:0]; sp->arg_len = sp->ae.encodedLength;
        sp->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 0};
        sp->rf.b[1] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 1};
        sp->rf.b[2] = (nvn_rbind){.kind = NVN_RB_TEXP, .reg = 0, .aid = 2, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
        id<MTLComputePipelineState> psp = [g_dev newComputePipelineStateWithFunction:sp->fn error:&e];
        CHECK(psp != nil, "pool patch pipeline"); if (!psp) return 1;

        tex_t pt1 = {.magic = MAGIC('T','E','X',0), .serial = 93501, .mem = data}, pt2 = {.magic = MAGIC('T','E','X',0), .serial = 93502, .mem = data + 4096};
        pt1.d = pt2.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 4, .height = 4, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&pt1.d, &pt1.L); nvn_tex_layout(&pt2.d, &pt2.L);
        MTLTextureDescriptor *td = tex_desc(&pt1, 0); td.storageMode = MTLStorageModeShared;
        id<MTLTexture> mt1 = [g_dev newTextureWithDescriptor:td], mt2 = [g_dev newTextureWithDescriptor:td];
        res_add(mt1); res_add(mt2); mtl_tex_init(&pt1); mtl_tex_init(&pt2);
        serial_put(pt1.serial, mt1); serial_put(pt2.serial, mt2);
        mtl_reg_tex(925, &pt1, NULL);

        uint64_t *outp = (uint64_t *)(data + 4096);
        memset(outp, 0, 64);
        uint32_t *cp0 = (uint32_t *)(data + 8192), *cp1 = (uint32_t *)(data + 8448), *cp2 = (uint32_t *)(data + 8704);
        cp0[0] = 0; cp1[0] = 1; cp2[0] = 2;

        mtl_sub_begin(); state_reset();
        id<MTL4ComputeCommandEncoder> enp = enc_c_begin(); args_dirty_all();
        p_bind_buf bs = {.stage = 2, .index = 0, .addr = (uint64_t)(uintptr_t)outp, .size = 64};
        state_op(OP_BIND_SSBO, &bs);
        p_bind_buf bu = {.stage = 2, .index = 0, .addr = (uint64_t)(uintptr_t)cp0, .size = 256};
        state_op(OP_BIND_UBO, &bu);
        uint64_t ep0 = enc_n(), rp0 = reuse_n(), pp0 = patch_n();
        #define RUNP() do { CHECK(encode_args((id<MTLCommandEncoder>)enp, sp, 2, 0), "pool patch encoded"); enc_c_pso(enp, psp); enc_c_dispatch(enp, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1)); [enp barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice]; } while (0)
        RUNP();   // slot 0: initial full encode -> reads mt1 rid
        CHECK(enc_n() == ep0 + 1, "pool patch initial full encode");

        // Unrelated g_psnap_gen bump (e.g., another texture type or sampler pool patched): 0 allocs, reuses sp->ab_buf!
        id<MTLBuffer> kept_ab = sp->ab_buf;
        size_t kept_off = sp->ab_off;
        g_psnap_gen++;
        RUNP();   // slot 0 again: reuses existing block
        CHECK(enc_n() == ep0 + 1 && reuse_n() == rp0 + 1 && sp->ab_buf == kept_ab && sp->ab_off == kept_off,
              "unrelated g_psnap_gen bump reuses TEXP argument block with 0 allocations");

        // Copy-on-write fork of the 2D pool table (as pool_seen_scan / pool_stand_scan does mid-submission) swaps slot 925 -> mt2:
        // encode_args_patch_pool refreshes the TEXP pointer + CBUF slot without falling back to encode_args_slow.
        os_unfair_lock_lock(&g_rmu);
        pool_snap *q2d = NULL;
        for (int k = 0; k < POOL_SNAPS; k++) if (g_psnap[k].buf && !g_psnap[k].samp && g_psnap[k].dtt == MTLTextureType2D && g_psnap[k].dpf == NVN_DPF_FLOAT && !g_psnap[k].base) { q2d = &g_psnap[k]; break; }
        CHECK(q2d != NULL, "located active 2D float pool snapshot");
        uint32_t forked = 0;
        if (q2d) { q2d->handed_out = 1; pool_snap_set(q2d, 925, mt2.gpuResourceID._impl, &forked); }
        os_unfair_lock_unlock(&g_rmu);
        CHECK(forked != 0, "pool_snap_set forked the 2D pool buffer via copy-on-write");
        bu.addr = (uint64_t)(uintptr_t)cp1; state_op(OP_BIND_UBO, &bu);
        RUNP();   // slot 1: patches pool slot + CBUF slot -> reads mt2 rid
        CHECK(enc_n() == ep0 + 1 && patch_n() == pp0 + 1,
              "forked TEXP pool table patches argument block via encode_args_patch_pool without encode_args_slow");

        // Next draw with same pool table stays on CBUF patch path
        bu.addr = (uint64_t)(uintptr_t)cp2; state_op(OP_BIND_UBO, &bu);
        RUNP();   // slot 2: CBUF-only patch -> still reads mt2 rid
        CHECK(enc_n() == ep0 + 1 && patch_n() == pp0 + 2, "subsequent UBO change stays on CBUF patch path");
        #undef RUNP
        enc_c_end(enp);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "pool patch GPU submission completed"); mtl_drain();
        CHECK(outp[0] == mt1.gpuResourceID._impl, "slot 0 read mt1 resource ID before pool fork");
        CHECK(outp[1] == mt2.gpuResourceID._impl && outp[2] == mt2.gpuResourceID._impl, "slots 1 & 2 read mt2 resource ID after encode_args_patch_pool");
        mtl_reg_tex(926, &pt2, NULL);
        c0_delta(data, mt1, mt2);
        mtl_reg_tex(926, NULL, NULL);
        mtl_reg_tex(925, NULL, NULL);
        mtl_tex_release(&pt1); mtl_tex_release(&pt2);
    }
    printf("t_args_gen: %d checks, %d failed\n", checks, failed); return failed != 0;
} }
