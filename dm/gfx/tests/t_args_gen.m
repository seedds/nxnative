// Argument blocks are valid by binding generation (g_args_gen / g_args_ugen, encode_args_), not by a stage flag the latest encode clears: after a binding change and another shader's
// encode on the same stage, the first shader writes its block again (PR #2249's sequence); with no change, shaders that take turns on a stage keep their blocks; a uniform-only change
// patches each block once. bind_stages never hands back the slot of the bound combined program for a new combination, so OP_BIND_PROGRAM sees the change.
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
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
    uint64_t e1 = enc_n(), p1 = patch_n(), r1 = reuse_n();
    RUN(a, pa);   // y[0] += 1
    CHECK((enc_n() + patch_n() == e1 + p1 + 1) && reuse_n() == r1, "the first shader writes its block again after another shader's encode");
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
        {   // Up to 8 writable SBUFU/SBUFQ bindings stay patchable (matching sh_ab_rw.sbufu_addr[8]); 9+ stay excluded.
            NvShader *s8 = [NvShader new]; s8->rf.nb = 9;
            s8->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0};
            for (int k = 0; k < 8; k++) s8->rf.b[1 + k] = (nvn_rbind){.kind = NVN_RB_SBUFU, .rw = 1, .reg = 2, .off = 8 * k, .aid = 1 + k};
            CHECK(args_cbuf_only(s8) == 1 && s8->ab_hu_mask == (1u << 2), "up to 8 writable SBUFU bindings allow CBUF patching");
            NvShader *s9 = [NvShader new]; s9->rf.nb = 10;
            s9->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0};
            for (int k = 0; k < 9; k++) s9->rf.b[1 + k] = (nvn_rbind){.kind = NVN_RB_SBUFU, .rw = 1, .reg = 2, .off = 8 * k, .aid = 1 + k};
            CHECK(args_cbuf_only(s9) == 0, "more than 8 writable SBUFU bindings stay excluded from patching");
            NvShader *sq = [NvShader new]; sq->rf.nb = 2;
            sq->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0};
            sq->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SBUFQ, .rw = 1, .off = 0, .aid = 1};
            CHECK(args_cbuf_only(sq) == 1 && args_push_patchable(sq) == 1, "NVN_RB_SBUFQ allows CBUF and push patching");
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
        RUN5(vbl, pvbl);   // handle UBO changed (RO SBUFU) -> differential handle-UBO patch: x[0] += 2 + 1000 (= 1307)
        CHECK(enc_n() == e5 + 1 && patch_n() == p5 + 2, "changing RO SBUFU in handle UBO uses differential handle-UBO patch");

        // Unrelated deferred OP_UPDATE_UB (on u3, disjoint from h2) leaves bindless patch eligible when cb0 changes
        ubd_dirty((uint64_t)(uintptr_t)u3, (uint64_t)(uintptr_t)u3 + 16);
        bu0.addr = (uint64_t)(uintptr_t)u1; state_op(OP_BIND_UBO, &bu0);
        RUN5(vbl, pvbl);   // patch hit: x[0] += 1 + 1000 (= 2308)
        CHECK(enc_n() == e5 + 1 && patch_n() == p5 + 3, "unrelated ubd_dirty keeps bindless shader patchable");

        // Overlapping ubd_dirty on handle UBO reg 1 re-reads the updated handle UBO and differentially patches RO SBUFU
        h2[0] = (uint64_t)(uintptr_t)sb1;
        ubd_dirty((uint64_t)(uintptr_t)h2, (uint64_t)(uintptr_t)h2 + 16);
        RUN5(vbl, pvbl);   // differential handle-UBO patch: x[0] += 1 + 100 (= 2409)
        CHECK(enc_n() == e5 + 1 && patch_n() == p5 + 4, "overlapping ubd_dirty on readable handle UBO differentially patches RO SBUFU");

        // sbw_note invalidates bindless patch epoch
        sbw_note((uint64_t)(uintptr_t)y, 64, SBW_GPU);
        bu0.addr = (uint64_t)(uintptr_t)u2; state_op(OP_BIND_UBO, &bu0);
        RUN5(vbl, pvbl);   // full encode: x[0] += 2 + 100 (= 2511)
        CHECK(enc_n() == e5 + 2 && patch_n() == p5 + 4, "sbw_note forces full encode on bindless shader");

        // pool_gen_cur() bump invalidates bindless patch epoch
        uint8_t *tmp_pool = NULL;
        if (posix_memalign((void **)&tmp_pool, getpagesize(), 4096) == 0) {
            mtl_pool_add(tmp_pool, 4096);
            bu0.addr = (uint64_t)(uintptr_t)u1; state_op(OP_BIND_UBO, &bu0);
            RUN5(vbl, pvbl);   // full encode: x[0] += 1 + 100 (= 2612)
            CHECK(enc_n() == e5 + 3 && patch_n() == p5 + 4, "pool_gen bump forces full encode on bindless shader");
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
        mtl_reg_tex(925, NULL, NULL);
        mtl_tex_release(&pt1); mtl_tex_release(&pt2);
    }
    // Stage 5 (compute) reuse/patching, incremental TEX/SAMPT/SBUFP dirty-slot patching, zero-copy reuse on unrelated slot binds, and sblen skip + sb_live flip retry.
    {
        id<MTLLibrary> libs = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
            "struct ArgsS { device uint *out [[id(0)]]; constant uint *cb0 [[id(1)]]; texture2d<float> t0 [[id(2)]]; sampler s0 [[id(3)]]; device uint *sblen [[id(4)]]; };\n"
            "kernel void ks(constant ArgsS &a [[buffer(0)]]) {\n"
            "    float4 c = a.t0.sample(a.s0, float2(0.5, 0.5));\n"
            "    uint r = (uint)(c.r * 255.0 + 0.5);\n"
            "    a.out[a.cb0[0]] = r + (a.cb0[1] << 8) + ((a.sblen[1] > 0u ? 1u : 0u) << 16);\n"
            "}\n" options:nil error:&error];
        CHECK(libs != nil, "stage-5 slot-patch shader compiles");
        NvShader *ss = [NvShader new]; ss->stage = 5; ss->fn = [libs newFunctionWithName:@"ks"]; ss->rf.nb = 5; ss->rf.sblen = 1; ss->rf.sblen_fits = 1;
        snprintf(ss->key, sizeof ss->key, "72000000000000f8_s");
        ss->ae = [ss->fn newArgumentEncoderWithBufferIndex:0]; ss->arg_len = ss->ae.encodedLength;
        ss->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 0, .sbx = 1};
        ss->rf.b[1] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 1};
        ss->rf.b[2] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = 0, .aid = 2, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
        ss->rf.b[3] = (nvn_rbind){.kind = NVN_RB_SAMPT, .reg = 0, .aid = 3};
        ss->rf.b[4] = (nvn_rbind){.kind = NVN_RB_SBLEN, .aid = 4};
        id<MTLComputePipelineState> pss = [g_dev newComputePipelineStateWithFunction:ss->fn error:&e];
        CHECK(pss != nil, "stage-5 slot-patch pipeline"); if (!pss) return 1;

        tex_t st1 = {.magic = MAGIC('T','E','X',0), .serial = 93601, .mem = data}, st2 = {.magic = MAGIC('T','E','X',0), .serial = 93602, .mem = data + 4096};
        st1.d = st2.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 2, .height = 2, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&st1.d, &st1.L); nvn_tex_layout(&st2.d, &st2.L);
        MTLTextureDescriptor *td = tex_desc(&st1, 0); td.storageMode = MTLStorageModeShared;
        id<MTLTexture> mt1 = [g_dev newTextureWithDescriptor:td], mt2 = [g_dev newTextureWithDescriptor:td];
        uint8_t px1[16], px2[16];
        for (int i = 0; i < 4; i++) { px1[4*i]=10; px1[4*i+1]=0; px1[4*i+2]=0; px1[4*i+3]=255; px2[4*i]=42; px2[4*i+1]=0; px2[4*i+2]=0; px2[4*i+3]=255; }
        [mt1 replaceRegion:MTLRegionMake2D(0, 0, 2, 2) mipmapLevel:0 withBytes:px1 bytesPerRow:8];
        [mt2 replaceRegion:MTLRegionMake2D(0, 0, 2, 2) mipmapLevel:0 withBytes:px2 bytesPerRow:8];
        res_add(mt1); res_add(mt2); mtl_tex_init(&st1); mtl_tex_init(&st2);
        serial_put(st1.serial, mt1); serial_put(st2.serial, mt2);
        mtl_reg_tex(930, &st1, NULL); mtl_reg_tex(931, &st2, NULL);
        samp_par sp_lin = {.magf = 1, .minf = 1};
        mtl_reg_samp(93, &sp_lin);
        uint32_t h_t1 = 930u | (93u << 20), h_t2 = 931u | (93u << 20);

        uint32_t *outs = (uint32_t *)(data + 4096);
        uint32_t *outs2 = (uint32_t *)(data + 4352);
        memset(outs, 0, 64); memset(outs2, 0, 64);
        uint32_t *cu0 = (uint32_t *)(data + 8192), *cu1 = (uint32_t *)(data + 8448), *cu2 = (uint32_t *)(data + 8704), *cu3 = (uint32_t *)(data + 8960);
        cu0[0] = 0; cu0[1] = 1; cu1[0] = 1; cu1[1] = 2; cu2[0] = 2; cu2[1] = 3; cu3[0] = 3; cu3[1] = 4;

        mtl_sub_begin(); state_reset();
        id<MTL4ComputeCommandEncoder> ens = enc_c_begin(); args_dirty_all();
        p_bind_buf bss = {.stage = 5, .index = 0, .addr = (uint64_t)(uintptr_t)outs, .size = 64};
        p_bind_buf bsu = {.stage = 5, .index = 0, .addr = (uint64_t)(uintptr_t)cu0, .size = 256};
        p_bind_tex1 bt0 = {.stage = 5, .slot = 0, .h = h_t1};
        p_bind_tex1 bt_unrel = {.stage = 5, .slot = 7, .h = h_t2};
        state_op(OP_BIND_SSBO, &bss); state_op(OP_BIND_UBO, &bsu); state_op(OP_BIND_TEX1, &bt0);
        uint64_t es0 = enc_n(), rs0 = reuse_n(), ps0 = patch_n();
        #define RUNS() do { CHECK(encode_args((id<MTLCommandEncoder>)ens, ss, 5, 0), "stage5 encoded"); enc_c_pso(ens, pss); enc_c_dispatch(ens, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1)); [ens barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice]; } while (0)
        // 1. Initial full encode: sblen skipped (dm_sb_fits + sb_live==0), writes outs[0] = 10 + (1<<8) + (0<<16)
        RUNS();
        CHECK(enc_n() == es0 + 1 && ss->ab_sblen_skipped == 1 && ss->ab_sblen_cpu == NULL, "stage-5 initial full encode skips dead sblen table");
        // 2. Unchanged stage-5 dispatch reuses block directly
        RUNS();
        CHECK(enc_n() == es0 + 1 && reuse_n() == rs0 + 1, "stage-5 unchanged dispatch reuses cached block");
        // 3. Binding unrelated texture slot 7 reuses with zero copy/alloc!
        id<MTLBuffer> kept_sbuf = ss->ab_buf; size_t kept_soff = ss->ab_off;
        state_op(OP_BIND_TEX1, &bt_unrel);
        RUNS();
        CHECK(enc_n() == es0 + 1 && reuse_n() == rs0 + 2 && ss->ab_buf == kept_sbuf && ss->ab_off == kept_soff, "unrelated texture slot bind reuses block with zero copy");
        // 4. Changing used TEX slot 0 + UBO slot 0 patches incrementally without full encode
        bt0.h = h_t2; state_op(OP_BIND_TEX1, &bt0);
        bsu.addr = (uint64_t)(uintptr_t)cu1; state_op(OP_BIND_UBO, &bsu);
        RUNS();   // outs[1] = 42 + (2<<8)
        CHECK(enc_n() == es0 + 1 && patch_n() == ps0 + 1, "changing TEX+SAMPT+CBUF uses incremental slot patch");
        // 5. Changing used SSBO slot 0 + UBO slot 0 patches incrementally without full encode
        bss.addr = (uint64_t)(uintptr_t)outs2; state_op(OP_BIND_SSBO, &bss);
        bsu.addr = (uint64_t)(uintptr_t)cu2; state_op(OP_BIND_UBO, &bsu);
        RUNS();   // outs2[2] = 42 + (3<<8)
        CHECK(enc_n() == es0 + 1 && patch_n() == ps0 + 2, "changing SBUFP+CBUF uses incremental slot patch");
        // 6. Trigger sb_live flip (size=0 unbounded SSBO): retries encode_args_slow with live sblen allocated
        bss.addr = (uint64_t)(uintptr_t)outs; bss.size = 0; state_op(OP_BIND_SSBO, &bss);
        bsu.addr = (uint64_t)(uintptr_t)cu3; state_op(OP_BIND_UBO, &bsu);
        RUNS();   // outs[3] = 42 + (4<<8) + (1<<16) because sblen[1] > 0!
        CHECK(enc_n() == es0 + 2 && atomic_load(&ss->sb_live) != 0 && ss->ab_sblen_skipped == 0 && ss->ab_sblen_cpu != NULL,
              "sb_live flip falls back and retries encode_args_slow with sblen allocated");
        #undef RUNS
        enc_c_end(ens);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "stage-5 slot-patch GPU submission completed"); mtl_drain();
        CHECK(outs[0] == (10u | (1u << 8)), "stage-5 slot 0 read tex1=10 with sblen zero bank");
        CHECK(outs[1] == (42u | (2u << 8)), "stage-5 slot 1 read patched tex2=42");
        CHECK(outs2[2] == (42u | (3u << 8)), "stage-5 slot 2 wrote patched SSBO outs2");
        CHECK(outs[3] == (42u | (4u << 8) | (1u << 16)), "stage-5 slot 3 received live sblen length after sb_live flip");
        mtl_reg_tex(930, NULL, NULL); mtl_reg_tex(931, NULL, NULL);
        mtl_tex_release(&st1); mtl_tex_release(&st2);
    }

    // 7. Lazy c[1] materialization on first NVN_RB_C1 bind, content deduplication across keys, dedicated isolation, and ae == nil dispatch.
    {
        NSError *c1err = nil;
        id<MTLLibrary> c1lib = [g_dev newLibraryWithSource:
            @"#include <metal_stdlib>\nusing namespace metal;\n"
             "struct Args { constant uint *c1 [[id(0)]]; device uint *out [[id(1)]]; };\n"
             "kernel void rd_c1(constant Args &a [[buffer(0)]]) { a.out[0] = a.c1[0]; a.out[1] = a.c1[1]; }\n"
            options:nil error:&c1err];
        if (!c1lib) { fprintf(stderr, "c1 compile: %s\n", c1err.localizedDescription.UTF8String); return 1; }
        id<MTLFunction> c1fn = [c1lib newFunctionWithName:@"rd_c1"];
        id<MTLComputePipelineState> c1ps = [g_dev newComputePipelineStateWithFunction:c1fn error:&c1err];
        if (!c1ps) { fprintf(stderr, "c1 pso: %s\n", c1err.localizedDescription.UTF8String); return 1; }

        uint32_t vals[4] = {0x11223344u, 0x55667788u, 0, 0};
        uint64_t cnt0 = g_c1_count;
        int saved_c1_valid = g_c1_full_valid;
        NSMutableSet<NSString *> *saved_c1_full = g_c1_full;
        g_c1_full_valid = 1;
        g_c1_full = [NSMutableSet setWithObject:@"c1ded00000000003"];

        NvShader *sa = [[NvShader alloc] initCompact];
        NvShader *sb = [[NvShader alloc] initCompact];
        NvShader *sd = [[NvShader alloc] initCompact];
        NvShader *sz = [[NvShader alloc] initCompact];
        NvShader *arr[4] = {sa, sb, sd, sz};
        const char *keys[4] = {"c1nza00000000001_b", "c1nzb00000000002_b", "c1ded00000000003_b", "c1zer00000000004_b"};
        for (int i = 0; i < 4; i++) {
            arr[i]->stage = 5; arr[i]->fn = c1fn;
            strlcpy(arr[i]->key, keys[i], sizeof arr[i]->key);
            arr[i]->rf.nb = 2;
            arr[i]->rf.b = calloc(2, sizeof(nvn_rbind));
            arr[i]->rf.b_cap = 2;
            arr[i]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_C1, .aid = 0};
            arr[i]->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 0, .aid = 1, .rw = 1};
            size_t c1len = sizeof vals;
            arr[i]->rf.has_c1 = 1; arr[i]->rf.c1_len = (uint16_t)c1len;
            arr[i]->rf.c1 = calloc(c1len, sizeof(uint8_t));
            if (i < 3) memcpy(arr[i]->rf.c1, vals, sizeof vals);
        }

        uint8_t *c1pool = NULL;
        if (posix_memalign((void **)&c1pool, getpagesize(), 4096) != 0) abort();
        memset(c1pool, 0xaa, 4096);
        mtl_pool_add(c1pool, 4096);
        uint32_t *c1out = (uint32_t *)c1pool;
        mtl_sub_begin();
        id<MTL4ComputeCommandEncoder> en_c1 = enc_c_begin();
        p_bind_buf b_out = {.stage = 5, .index = 0, .addr = (uint64_t)(uintptr_t)c1out, .size = 64};
        state_op(OP_BIND_SSBO, &b_out);
        CHECK(sa->ae == nil && sa->c1buf == nil && g_c1_count == cnt0, "lazy c1 has no allocation and ae==nil before first bind");
        enc_c_pso(en_c1, c1ps);
        encode_args((id)en_c1, sa, 5, 0);
        enc_c_dispatch(en_c1, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));
        CHECK(sa->c1buf != nil && !sa->rf.c1 && g_c1_count == cnt0 + 1 && sa->ae == nil && sa->arg_len == 16,
              "first NVN_RB_C1 bind lazily allocates slice, frees rf.c1, and encodes with ae==nil");
        c1_ensure(sb);
        CHECK(sb->c1buf == sa->c1buf && sb->c1_gpu == sa->c1_gpu && sb->c1off == sa->c1off && !sb->rf.c1 && g_c1_count == cnt0 + 1,
              "identical non-zero c1 deduplicates across distinct keys");
        c1_ensure(sd);
        CHECK(sd->c1buf != nil && !(sd->c1buf == sa->c1buf && sd->c1off == sa->c1off) && !sd->rf.c1 && g_c1_count == cnt0 + 2,
              "dedicated c1 stays isolated from non-dedicated slice");
        b_out.addr = (uint64_t)(uintptr_t)(c1out + 4);
        state_op(OP_BIND_SSBO, &b_out);
        encode_args((id)en_c1, sz, 5, 0);
        enc_c_dispatch(en_c1, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));
        CHECK(sz->c1_zero && !sz->c1buf && !sz->rf.c1 && g_c1_count == cnt0 + 2,
              "all-zero c1 binds shared zero_bank without allocating a c1 slice");
        enc_c_end(en_c1);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "lazy c1 GPU submission completed"); mtl_drain();
        CHECK(c1out[0] == 0x11223344u && c1out[1] == 0x55667788u, "GPU read materialized lazy c1 values");
        CHECK(c1out[4] == 0u && c1out[5] == 0u, "GPU read zeros from shared zero_bank for all-zero c1");

        mtl_pool_del(c1pool); free(c1pool);
        g_c1_full_valid = saved_c1_valid;
        g_c1_full = saved_c1_full;
    }
    // NVN2 argument-block reuse/patching: NVN_RB_SAMPI slot patchable, OP_PUSH_CONST spares non-push shaders, cross-pass reuse respects drv_read[0].
    {
        NvShader *s_sampi = [NvShader new]; s_sampi->rf.nb = 2;
        s_sampi->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = 0, .aid = 0};
        s_sampi->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SAMPI, .reg = 0, .aid = 1, .ptex = 1};
        CHECK(args_slot_patchable(s_sampi) == 1 && s_sampi->ab_sp_samp_n == 1, "NVN_RB_SAMPI is accepted by args_slot_patchable");

        NvShader *s_nopush = [NvShader new]; s_nopush->rf.nb = 1;
        s_nopush->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0};
        NvShader *s_push = [NvShader new]; s_push->rf.nb = 1;
        s_push->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFQ, .off = 0, .aid = 0};
        CHECK(args_uses_push(s_nopush) == 0 && args_uses_push(s_push) == 1, "args_uses_push distinguishes push-constant shaders");

        uint64_t og0 = g_args_other_gen[0], og1 = g_args_other_gen[1], pg0 = g_push_gen[0];
        uint8_t pc_buf[sizeof(p_push_const) + 16] = {0};
        p_push_const *pc = (p_push_const *)pc_buf;
        pc->compute = 0; pc->offset = 0; pc->size = 16; pc_buf[sizeof(p_push_const)] = 1;
        state_op(OP_PUSH_CONST, pc);
        CHECK(g_push_gen[0] != pg0 && g_args_other_gen[0] == og0 && g_args_other_gen[1] == og1,
              "OP_PUSH_CONST bumps g_push_gen without dirtying g_args_other_gen");

        // Cross-pass graphics reuse: allowed for non-mesh drv_read[0] when sample count matches; refused when sample count differs or mesh_kind is set.
        id<MTLBuffer> dummy = [g_dev newBufferWithLength:64 options:MTLResourceStorageModeShared];
        NvShader *s_xpass = [NvShader new]; s_xpass->ab_buf = dummy; s_xpass->ab_epoch = g_arena_epoch; s_xpass->ab_ubs_gen = g_ubs_gen; s_xpass->ab_pass = g_pass.serial + 99;
        s_xpass->ab_gmem_aid = 0xff; s_xpass->ab_drv0_samples = (uint8_t)g_pass.samples;
        CHECK(ab_block_live(s_xpass, 1) == 1, "graphics argument block stays live across render passes when !drv_read[0]");
        s_xpass->rf.drv_read[0] = 1;
        CHECK(ab_block_live(s_xpass, 1) == 1, "graphics non-mesh argument block with drv_read[0] stays live across passes with matching sample count");
        s_xpass->ab_drv0_samples = (uint8_t)(g_pass.samples + 4);
        CHECK(ab_block_live(s_xpass, 1) == 0, "graphics argument block with drv_read[0] does not reuse across passes when sample count changes");
        s_xpass->ab_drv0_samples = (uint8_t)g_pass.samples; s_xpass->mesh_kind = 2;
        CHECK(ab_block_live(s_xpass, 3) == 0, "mesh argument block with drv_read[0] does not reuse across passes");

        // End-to-end GPU test of NVN2 incremental push-constant patching (NVN_RB_PUSH + NVN_RB_SBUFQ + CBUF + cached DRV0/DRV2)
        // and non-push shader zero-copy reuse across OP_PUSH_CONST.
        id<MTLLibrary> lib_p = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
            "struct ArgsPush { constant uint *push [[id(0)]]; device uint *dst [[id(1)]]; const device uint *src [[id(2)]]; constant uint *c [[id(3)]]; constant uint *d0 [[id(4)]]; constant uint *d2 [[id(5)]]; };\n"
            "kernel void vpush(constant ArgsPush &a [[buffer(0)]]) { a.dst[0] = a.push[0] + a.src[0] + a.c[0] + a.d0[0x644/4]; }\n" options:nil error:&error];
        CHECK(lib_p != nil, "synthetic push-patch shader compiles");
        NvShader *sp = [NvShader new]; sp->stage = 2; sp->fn = [lib_p newFunctionWithName:@"vpush"]; sp->rf.nb = 6;
        sp->rf.drv_read[0] = 1; sp->rf.drv_read[2] = 1;
        snprintf(sp->key, sizeof sp->key, "72000000000000a1_p");
        sp->rf.b[0] = (nvn_rbind){.kind = NVN_RB_PUSH, .aid = 0};
        sp->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SBUFQ, .rw = 1, .off = 16, .aid = 1};
        sp->rf.b[2] = (nvn_rbind){.kind = NVN_RB_SBUFQ, .rw = 0, .off = 24, .aid = 2};
        sp->rf.b[3] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 3};
        sp->rf.b[4] = (nvn_rbind){.kind = NVN_RB_DRV0, .aid = 4};
        sp->rf.b[5] = (nvn_rbind){.kind = NVN_RB_DRV2, .aid = 5};
        id<MTLComputePipelineState> psp = [g_dev newComputePipelineStateWithFunction:sp->fn error:&e];
        CHECK(psp != nil, "push-patch pipeline");
        if (psp) {
            uint32_t *out1 = (uint32_t *)(data + 20480), *out2 = (uint32_t *)(data + 24576), *in1 = (uint32_t *)(data + 28672);
            out1[0] = 0; out2[0] = 0; in1[0] = 100; u1[0] = 7; u2[0] = 20;
            mtl_sub_begin(); state_reset();
            id<MTL4ComputeCommandEncoder> enp = enc_c_begin(); args_dirty_all();
            p_bind_buf bu = {.stage = 2, .index = 0, .addr = (uint64_t)(uintptr_t)u1, .size = 16};
            state_op(OP_BIND_UBO, &bu);
            // Non-push shader on stage 2 to verify OP_PUSH_CONST preserves its block
            NvShader *snp = [NvShader new]; snp->stage = 2; snp->fn = a->fn; snp->rf.nb = 2;
            snprintf(snp->key, sizeof snp->key, "72000000000000a2_n");
            snp->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 0};
            snp->rf.b[1] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 1};
            p_bind_buf bs = {.stage = 2, .index = 0, .addr = (uint64_t)(uintptr_t)x, .size = 64};
            state_op(OP_BIND_SSBO, &bs);
            g_draw_binst = 3;
            uint8_t pcb[sizeof(p_push_const) + 32] = {0};
            p_push_const *pp = (p_push_const *)pcb;
            pp->compute = 0; pp->offset = 0; pp->size = 32;
            uint32_t v0 = 10; uint64_t dst1 = (uint64_t)(uintptr_t)out1, src1 = (uint64_t)(uintptr_t)in1;
            memcpy(pcb + sizeof(p_push_const) + 0, &v0, 4);
            memcpy(pcb + sizeof(p_push_const) + 16, &dst1, 8);
            memcpy(pcb + sizeof(p_push_const) + 24, &src1, 8);
            state_op(OP_PUSH_CONST, pp);
            CHECK(encode_args((id<MTLCommandEncoder>)enp, snp, 2, 0), "non-push shader initial encode");
            uint64_t ep = enc_n(), pp_n = patch_n();
            CHECK(encode_args((id<MTLCommandEncoder>)enp, sp, 2, 0), "push shader initial encode");
            CHECK(enc_n() == ep + 1, "push shader first encode uses full path");
            enc_c_pso(enp, psp); enc_c_dispatch(enp, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));
            [enp barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
            // Update push constants + SBUFQ dst + UBO + binst: sp should take incremental push-patch path, snp should stay reusable once UBO matches!
            v0 = 50; uint64_t dst2 = (uint64_t)(uintptr_t)out2; uint64_t src_zero = 0;
            memcpy(pcb + sizeof(p_push_const) + 0, &v0, 4);
            memcpy(pcb + sizeof(p_push_const) + 16, &dst2, 8);
            memcpy(pcb + sizeof(p_push_const) + 24, &src_zero, 8);
            state_op(OP_PUSH_CONST, pp);
            uint64_t r_before = reuse_n();
            CHECK(encode_args((id<MTLCommandEncoder>)enp, snp, 2, 0), "non-push shader after OP_PUSH_CONST");
            CHECK(reuse_n() == r_before + 1, "OP_PUSH_CONST preserves non-push shader reuse");
            bu.addr = (uint64_t)(uintptr_t)u2; state_op(OP_BIND_UBO, &bu);
            g_draw_binst = 5;
            ep = enc_n(); pp_n = patch_n();
            CHECK(encode_args((id<MTLCommandEncoder>)enp, sp, 2, 0), "push shader patched encode");
            CHECK(enc_n() == ep && patch_n() == pp_n + 1, "push + SBUFQ (including null slot) + UBO + binst took incremental push-patch path");
            enc_c_pso(enp, psp); enc_c_dispatch(enp, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));
            enc_c_end(enp);
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "push-patch GPU submission completed"); mtl_drain();
            CHECK(out1[0] == 10u + 100u + 7u + 3u, "first push dispatch read push + SBUFQ + CBUF + DRV0");
            CHECK(out2[0] == 50u + 0u + 20u + 5u, "patched push dispatch read updated push + null SBUFQ dummy + CBUF + DRV0");
        }
    }
    // Compute stage (stage 5) slot patching with DRV0 + DRV2 + SBLEN + SBUFP + CBUF:
    // changing dispatch grid dims, SSBO, and UBO takes encode_args_patch_slots (with incremental drv0_cs + sblen patching),
    // and args_dirty_all() invalidates the incremental drv0_cs cache cleanly.
    {
        id<MTLLibrary> lib_cs = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
            "struct ArgsCs { device uint *dst [[id(0)]]; constant uint *cb [[id(1)]]; constant uint *sblen [[id(2)]]; constant uint *d0 [[id(3)]]; constant uint *d2 [[id(4)]]; };\n"
            "kernel void vcs(constant ArgsCs &a [[buffer(0)]]) { a.dst[0] = a.cb[0] + a.d0[0x200/4] + (a.sblen[0] > 0u ? 1000u : 0u); }\n" options:nil error:&error];
        CHECK(lib_cs != nil, "synthetic compute drv0+drv2+sblen shader compiles");
        NvShader *sc = [NvShader new]; sc->stage = 5; sc->fn = [lib_cs newFunctionWithName:@"vcs"]; sc->rf.nb = 5;
        sc->rf.drv_read[0] = 1; sc->rf.drv_read[2] = 1; sc->rf.sblen = 1;
        snprintf(sc->key, sizeof sc->key, "72000000000000b1_c");
        sc->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 0, .sbx = 1};
        sc->rf.b[1] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 1};
        sc->rf.b[2] = (nvn_rbind){.kind = NVN_RB_SBLEN, .aid = 2};
        sc->rf.b[3] = (nvn_rbind){.kind = NVN_RB_DRV0, .aid = 3};
        sc->rf.b[4] = (nvn_rbind){.kind = NVN_RB_DRV2, .aid = 4};
        id<MTLComputePipelineState> psc = [g_dev newComputePipelineStateWithFunction:sc->fn error:&e];
        CHECK(psc != nil, "compute drv0+drv2+sblen pipeline");
        if (psc) {
            uint32_t *o1 = (uint32_t *)(data + 20480), *o2 = (uint32_t *)(data + 24576), *o3 = (uint32_t *)(data + 28672);
            o1[0] = 0; o2[0] = 0; o3[0] = 0; u1[0] = 11; u2[0] = 22;
            mtl_sub_begin(); state_reset();
            id<MTL4ComputeCommandEncoder> encs = enc_c_begin(); args_dirty_all();
            g_dispatch_ind = 0; g_dispatch_dim[0] = 3; g_dispatch_dim[1] = 1; g_dispatch_dim[2] = 1;
            p_bind_buf bs = {.stage = 5, .index = 0, .addr = (uint64_t)(uintptr_t)o1, .size = 64};
            p_bind_buf bu = {.stage = 5, .index = 0, .addr = (uint64_t)(uintptr_t)u1, .size = 16};
            state_op(OP_BIND_SSBO, &bs); state_op(OP_BIND_UBO, &bu);
            uint64_t ec0 = enc_n(), pc0 = patch_n();
            CHECK(encode_args((id<MTLCommandEncoder>)encs, sc, 5, 0), "compute drv0+drv2+sblen initial encode");
            CHECK(enc_n() == ec0 + 1, "compute drv0+drv2+sblen initial encode uses full path");
            enc_c_pso(encs, psc); enc_c_dispatch(encs, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));
            [encs barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
            // Change dispatch grid dims, SSBO, and UBO -> must take encode_args_patch_slots
            g_dispatch_dim[0] = 7;
            bs.addr = (uint64_t)(uintptr_t)o2; bs.size = 128; state_op(OP_BIND_SSBO, &bs);
            bu.addr = (uint64_t)(uintptr_t)u2; state_op(OP_BIND_UBO, &bu);
            ec0 = enc_n(); pc0 = patch_n();
            CHECK(encode_args((id<MTLCommandEncoder>)encs, sc, 5, 0), "compute drv0+drv2+sblen slot-patched encode");
            CHECK(enc_n() == ec0 && patch_n() == pc0 + 1, "compute drv0+drv2+sblen took incremental slot-patch path");
            enc_c_dispatch(encs, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));
            [encs barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
            // args_dirty_all() must invalidate incremental drv0_cs cache and rebuild cleanly
            args_dirty_all();
            g_dispatch_dim[0] = 9;
            bs.addr = (uint64_t)(uintptr_t)o3; bs.size = 64; state_op(OP_BIND_SSBO, &bs);
            CHECK(encode_args((id<MTLCommandEncoder>)encs, sc, 5, 0), "compute drv0+drv2+sblen after args_dirty_all");
            enc_c_dispatch(encs, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));
            enc_c_end(encs);
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "compute drv0+drv2+sblen submission completed"); mtl_drain();
            CHECK(o1[0] == 11u + 3u + 1000u, "first compute dispatch read u1 + dim 3 + sblen");
            CHECK(o2[0] == 22u + 7u + 1000u, "slot-patched compute dispatch read u2 + dim 7 + patched sblen");
            CHECK(o3[0] == 22u + 9u + 1000u, "post-dirty compute dispatch read u2 + dim 9 + sblen");
        }
    }
    // Bindless-in-UBO (SBUFU) content-verified patching (sh_hu_snap): rebinding a handle-bearing UBO to a new ring-buffer address
    // with the same SBUFU address patches CBUF without falling back to encode_args_slow; changing the SBUFU address re-encodes.
    {
        id<MTLLibrary> lib_hu = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
            "struct ArgsHu { device uint *dst [[id(0)]]; constant uint *cb [[id(1)]]; };\n"
            "kernel void vhu(constant ArgsHu &a [[buffer(0)]]) { a.dst[0] += a.cb[2]; }\n" options:nil error:&error];
        CHECK(lib_hu != nil, "synthetic handle-UBO shader compiles");
        NvShader *shu = [NvShader new]; shu->stage = 2; shu->fn = [lib_hu newFunctionWithName:@"vhu"]; shu->rf.nb = 2;
        snprintf(shu->key, sizeof shu->key, "72000000000000c2_c");
        shu->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFU, .rw = 1, .reg = 0, .off = 0, .aid = 0};
        shu->rf.b[1] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 1};
        id<MTLComputePipelineState> phu = [g_dev newComputePipelineStateWithFunction:shu->fn error:&e];
        CHECK(phu != nil, "handle-UBO pipeline");
        if (phu) {
            uint32_t *dst1 = (uint32_t *)(data + 20480), *dst2 = (uint32_t *)(data + 24576);
            uint8_t *hb1 = data + 8192, *hb2 = data + 12288, *hb3 = data + 16384;
            dst1[0] = 0; dst2[0] = 0;
            uint64_t a1 = (uint64_t)(uintptr_t)dst1, a2 = (uint64_t)(uintptr_t)dst2;
            uint32_t p1 = 10, p2 = 25, p3 = 77;
            memcpy(hb1, &a1, 8); memcpy(hb1 + 8, &p1, 4);
            memcpy(hb2, &a1, 8); memcpy(hb2 + 8, &p2, 4);   // new UBO address, same SBUFU target, new uniform payload
            memcpy(hb3, &a2, 8); memcpy(hb3 + 8, &p3, 4);   // new UBO address, different SBUFU target
            mtl_sub_begin(); state_reset();
            id<MTL4ComputeCommandEncoder> enhu = enc_c_begin(); args_dirty_all();
            p_bind_buf bu = {.stage = 2, .index = 0, .addr = (uint64_t)(uintptr_t)hb1, .size = 16};
            state_op(OP_BIND_UBO, &bu);
            uint64_t eh0 = enc_n(), ph0 = patch_n();
            CHECK(encode_args((id<MTLCommandEncoder>)enhu, shu, 2, 0), "handle-UBO initial encode");
            CHECK(enc_n() == eh0 + 1, "handle-UBO initial encode uses full path");
            enc_c_pso(enhu, phu); enc_c_dispatch(enhu, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));
            [enhu barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
            // Rebind to hb2 (different address, same SBUFU address a1, new CBUF payload p2): must patch CBUF without full re-encode.
            bu.addr = (uint64_t)(uintptr_t)hb2; state_op(OP_BIND_UBO, &bu);
            eh0 = enc_n(); ph0 = patch_n();
            CHECK(encode_args((id<MTLCommandEncoder>)enhu, shu, 2, 0), "handle-UBO same-handle rebind");
            CHECK(enc_n() == eh0 && patch_n() == ph0 + 1, "handle-UBO rebind with identical handle word takes CBUF patch path");
            enc_c_dispatch(enhu, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));
            [enhu barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
            // Rebind to hb3 (different SBUFU address a2): must miss sh_hu_snap and run full encode.
            bu.addr = (uint64_t)(uintptr_t)hb3; state_op(OP_BIND_UBO, &bu);
            eh0 = enc_n(); ph0 = patch_n();
            CHECK(encode_args((id<MTLCommandEncoder>)enhu, shu, 2, 0), "handle-UBO changed-handle rebind");
            CHECK(enc_n() == eh0 + 1 && patch_n() == ph0, "handle-UBO rebind with changed handle word falls back to full encode");
            enc_c_dispatch(enhu, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));
            enc_c_end(enhu);
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "handle-UBO submission completed"); mtl_drain();
            CHECK(dst1[0] == 35u, "initial + CBUF-patched dispatches both wrote dst1 with payloads 10 + 25");
            CHECK(dst2[0] == 77u, "changed-handle dispatch wrote dst2 with payload 77");
        }
    }
    // Dynamic sh_hu_snap (>32 bindless handles), negative sh_hu_snap_match caching, differential TEXU+SAMPU handle-UBO patching
    // (encode_args_patch_hu), and lock-free treg_span_read mirror for dsr_check_tids.
    {
        // 1. Dynamic sh_hu_snap accepts > 32 bindings (40 TEXU bindings)
        NvShader *s40 = [NvShader new]; s40->rf.nb = 40;
        for (int i = 0; i < 40; i++)
            s40->rf.b[i] = (nvn_rbind){.kind = NVN_RB_TEXU, .reg = 0, .off = i * 4, .aid = (uint16_t)i, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
        ab_hu_snap_build(s40);
        CHECK(s40->ab_hu_ok == 1 && s40->ab_hu_snap != NULL && s40->ab_hu_snap->n == 40 && s40->ab_hu_snap->bix[39] == 39,
              "ab_hu_snap_build dynamically sizes snapshot past 32 bindings");

        // 2. Differential TEXU+SAMPU handle-UBO patching + negative sh_hu_snap_match cache
        id<MTLLibrary> lib_dhu = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
            "struct ArgsDHU { device uint *out [[id(0)]]; constant uint *cb0 [[id(1)]]; texture2d<float> t0 [[id(2)]]; texture2d<float> t1 [[id(3)]]; sampler s0 [[id(4)]]; };\n"
            "kernel void vdhu(constant ArgsDHU &a [[buffer(0)]]) {\n"
            "    uint r0 = (uint)(a.t0.sample(a.s0, float2(0.5, 0.5)).r * 255.0 + 0.5);\n"
            "    uint r1 = (uint)(a.t1.sample(a.s0, float2(0.5, 0.5)).r * 255.0 + 0.5);\n"
            "    a.out[a.cb0[0]] = r0 + (r1 << 8) + (a.cb0[1] << 16);\n"
            "}\n" options:nil error:&error];
        CHECK(lib_dhu != nil, "differential handle-UBO TEXU+SAMPU shader compiles");
        NvShader *sdhu = [NvShader new]; sdhu->stage = 2; sdhu->fn = [lib_dhu newFunctionWithName:@"vdhu"]; sdhu->rf.nb = 5;
        snprintf(sdhu->key, sizeof sdhu->key, "72000000000000c3_d");
        sdhu->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 0};
        sdhu->rf.b[1] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 1};
        sdhu->rf.b[2] = (nvn_rbind){.kind = NVN_RB_TEXU, .reg = 1, .off = 0, .aid = 2, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
        sdhu->rf.b[3] = (nvn_rbind){.kind = NVN_RB_TEXU, .reg = 1, .off = 4, .aid = 3, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
        sdhu->rf.b[4] = (nvn_rbind){.kind = NVN_RB_SAMPU, .reg = 1, .off = 0, .aid = 4};
        id<MTLComputePipelineState> pdhu = [g_dev newComputePipelineStateWithFunction:sdhu->fn error:&e];
        CHECK(pdhu != nil, "differential handle-UBO TEXU+SAMPU pipeline");
        if (pdhu) {
            tex_t dt1 = {.magic = MAGIC('T','E','X',0), .serial = 93701, .mem = data}, dt2 = {.magic = MAGIC('T','E','X',0), .serial = 93702, .mem = data + 4096}, dt3 = {.magic = MAGIC('T','E','X',0), .serial = 93703, .mem = data + 8192};
            dt1.d = dt2.d = dt3.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 2, .height = 2, .depth = 1, .levels = 1, .samples = 1};
            nvn_tex_layout(&dt1.d, &dt1.L); nvn_tex_layout(&dt2.d, &dt2.L); nvn_tex_layout(&dt3.d, &dt3.L);
            MTLTextureDescriptor *td = tex_desc(&dt1, 0); td.storageMode = MTLStorageModeShared;
            id<MTLTexture> m1 = [g_dev newTextureWithDescriptor:td], m2 = [g_dev newTextureWithDescriptor:td], m3 = [g_dev newTextureWithDescriptor:td];
            uint8_t p1[16], p2[16], p3[16];
            for (int i = 0; i < 4; i++) { p1[4*i]=11; p1[4*i+3]=255; p2[4*i]=22; p2[4*i+3]=255; p3[4*i]=33; p3[4*i+3]=255; }
            [m1 replaceRegion:MTLRegionMake2D(0, 0, 2, 2) mipmapLevel:0 withBytes:p1 bytesPerRow:8];
            [m2 replaceRegion:MTLRegionMake2D(0, 0, 2, 2) mipmapLevel:0 withBytes:p2 bytesPerRow:8];
            [m3 replaceRegion:MTLRegionMake2D(0, 0, 2, 2) mipmapLevel:0 withBytes:p3 bytesPerRow:8];
            res_add(m1); res_add(m2); res_add(m3); mtl_tex_init(&dt1); mtl_tex_init(&dt2); mtl_tex_init(&dt3);
            serial_put(dt1.serial, m1); serial_put(dt2.serial, m2); serial_put(dt3.serial, m3);
            mtl_reg_tex(940, &dt1, NULL); mtl_reg_tex(941, &dt2, NULL); mtl_reg_tex(942, &dt3, NULL);
            // Verify treg_span_read mirrors (serial, mem, L.size) lock-free
            uint64_t rs = 0, rm = 0, rsz = 0;
            CHECK(treg_span_read(940, &rs, &rm, &rsz) && rs == dt1.serial && rm == (uint64_t)dt1.mem && rsz == dt1.L.size,
                  "treg_span_read returns registered texture serial, mem, and size lock-free");
            samp_par sp_l = {.magf = 1, .minf = 1}; mtl_reg_samp(94, &sp_l);
            uint32_t *outd = (uint32_t *)(data + 4096); memset(outd, 0, 64);
            uint32_t *dc0 = (uint32_t *)(data + 8192), *dc1 = (uint32_t *)(data + 8448), *dc2 = (uint32_t *)(data + 8704);
            uint32_t *hu0 = (uint32_t *)(data + 12288), *hu1 = (uint32_t *)(data + 12544), *hu2 = (uint32_t *)(data + 12800);
            dc0[0] = 0; dc0[1] = 1; dc1[0] = 1; dc1[1] = 2; dc2[0] = 2; dc2[1] = 3;
            hu0[0] = 940u | (94u << 20); hu0[1] = 941u | (94u << 20);
            hu1[0] = 940u | (94u << 20); hu1[1] = 942u | (94u << 20);   // only t1 changed (941 -> 942)
            hu2[0] = 940u | (94u << 20); hu2[1] = 942u | (94u << 20);   // new address, identical handles to hu1
            mtl_pc_claim();
            mtl_sub_begin(); state_reset();
            id<MTL4ComputeCommandEncoder> endhu = enc_c_begin(); args_dirty_all();
            p_bind_buf bs = {.stage = 2, .index = 0, .addr = (uint64_t)(uintptr_t)outd, .size = 64};
            p_bind_buf bu0 = {.stage = 2, .index = 0, .addr = (uint64_t)(uintptr_t)dc0, .size = 16};
            p_bind_buf bu1 = {.stage = 2, .index = 1, .addr = (uint64_t)(uintptr_t)hu0, .size = 16};
            state_op(OP_BIND_SSBO, &bs); state_op(OP_BIND_UBO, &bu0); state_op(OP_BIND_UBO, &bu1);
            uint64_t ed0 = enc_n(), pd0 = patch_n();
            CHECK(encode_args((id<MTLCommandEncoder>)endhu, sdhu, 2, 0), "dhu initial encode");
            CHECK(enc_n() == ed0 + 1 && sdhu->ab_hu_snap && sdhu->ab_hu_snap->valid, "dhu initial full encode populates sh_hu_snap");
            uint64_t id0 = sdhu->ab_hu_snap->id;
            enc_c_pso(endhu, pdhu); enc_c_dispatch(endhu, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));
            [endhu barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
            // Change only t1 inside handle UBO (hu0 -> hu1): sh_hu_snap_match caches negative result (match_res == 0), then encode_args_patch_hu patches t1 + cb0 without encode_args_slow!
            bu0.addr = (uint64_t)(uintptr_t)dc1; state_op(OP_BIND_UBO, &bu0);
            bu1.addr = (uint64_t)(uintptr_t)hu1; state_op(OP_BIND_UBO, &bu1);
            CHECK(sh_hu_snap_match(sdhu, 2) == 0 && sdhu->ab_hu_snap->match_ugen == g_args_ugen[2] && sdhu->ab_hu_snap->match_res == 0,
                  "sh_hu_snap_match caches negative mismatch result");
            CHECK(encode_args((id<MTLCommandEncoder>)endhu, sdhu, 2, 0), "dhu differential patch encode");
            CHECK(enc_n() == ed0 + 1 && patch_n() == pd0 + 1 && sdhu->ab_hu_snap->id != id0,
                  "changing 1 TEXU in handle UBO uses encode_args_patch_hu and advances sh_hu_snap->id");
            enc_c_dispatch(endhu, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));
            [endhu barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
            // New UBO address hu2 with same updated handles as hu1: sh_hu_snap_match now hits positive (match_res == 1) and patches CBUF only
            bu0.addr = (uint64_t)(uintptr_t)dc2; state_op(OP_BIND_UBO, &bu0);
            bu1.addr = (uint64_t)(uintptr_t)hu2; state_op(OP_BIND_UBO, &bu1);
            CHECK(sh_hu_snap_match(sdhu, 2) == 1 && sdhu->ab_hu_snap->match_res == 1, "sh_hu_snap_match hits positive against updated snapshot");
            CHECK(encode_args((id<MTLCommandEncoder>)endhu, sdhu, 2, 0), "dhu post-patch CBUF patch");
            CHECK(enc_n() == ed0 + 1 && patch_n() == pd0 + 2, "identical updated handles at new UBO address take CBUF patch path");
            enc_c_dispatch(endhu, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1));
            enc_c_end(endhu);
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "dhu submission completed"); mtl_drain();
            CHECK(outd[0] == (11u | (22u << 8) | (1u << 16)), "dhu dispatch 0 read t0=11, t1=22, cb0=1");
            CHECK(outd[1] == (11u | (33u << 8) | (2u << 16)), "dhu dispatch 1 read unchanged t0=11, patched t1=33, cb0=2");
            CHECK(outd[2] == (11u | (33u << 8) | (3u << 16)), "dhu dispatch 2 read t0=11, t1=33, cb0=3 after UBO move");
            mtl_reg_tex(940, NULL, NULL); mtl_reg_tex(941, NULL, NULL); mtl_reg_tex(942, NULL, NULL);
            CHECK(treg_span_read(940, &rs, &rm, &rsz) && rs == 0 && rm == 0 && rsz == 0,
                  "treg_span_read zeroes serial, mem, and size after unregister");
            mtl_tex_release(&dt1); mtl_tex_release(&dt2); mtl_tex_release(&dt3);
        }
    }
    printf("t_args_gen: %d checks, %d failed\n", checks, failed); return failed != 0;
} }
