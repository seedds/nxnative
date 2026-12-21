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
    CHECK(pa && pb, "pipelines");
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
        CHECK(pvc != nil, "cbsize pipeline");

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
        CHECK(pvd != nil, "ub_padded pipeline");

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
        CHECK(pvp && pvp2, "bindless-pool pipelines");

        // Verify SAMPP, IMGP, and TEXQUERY are also accepted by args_cbuf_only while TEXH/TEXU remain rejected
        static const uint8_t ok_kinds[] = {NVN_RB_TEXP, NVN_RB_SAMPP, NVN_RB_IMGP, NVN_RB_TEXQUERY};
        for (size_t k = 0; k < sizeof ok_kinds / sizeof ok_kinds[0]; k++) {
            NvShader *s = [NvShader new]; s->rf.nb = 2;
            s->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0};
            s->rf.b[1] = (nvn_rbind){.kind = ok_kinds[k], .aid = 1};
            CHECK(args_cbuf_only(s) == 1, "bindless pool/query kind allows CBUF-only patching");
        }
        static const uint8_t no_kinds[] = {NVN_RB_TEXH, NVN_RB_SAMPH, NVN_RB_TEXU, NVN_RB_IMGU, NVN_RB_IMGQ};
        for (size_t k = 0; k < sizeof no_kinds / sizeof no_kinds[0]; k++) {
            NvShader *s = [NvShader new]; s->rf.nb = 2;
            s->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0};
            s->rf.b[1] = (nvn_rbind){.kind = no_kinds[k], .aid = 1};
            CHECK(args_cbuf_only(s) == 0, "UBO-handle kind stays excluded from CBUF-only patching");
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
        CHECK(encode_args((id<MTLCommandEncoder>)en4, vp, 2, 0), "vp re-encoded after pool snapshot gen bump");
        CHECK(enc_n() == ep0 + 3 && patch_n() == pp0 + 1, "pool snapshot bump forces full encode instead of patching");
        enc_c_end(en4);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "bindless pool patch submission completed"); mtl_drain();
        serial_del(p1.serial); serial_del(p2.serial); serial_del(pc.serial);
    }
    printf("t_args_gen: %d checks, %d failed\n", checks, failed); return failed != 0;
} }
