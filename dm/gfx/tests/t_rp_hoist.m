// Unit tests for DM_NVN_RP_HOIST (T-294): dependency-safe render-pass hoisting & coalescing.
// Tests:
//   (a) P0 S1 P1 S2 P2 with disjoint S1, S2 sampled by P1, P2 -> 1 M pass, pixel-identical to mode 0.
//   (b) WAR: S2 targets a texture read by P1 -> refuses WAR boundary / merges prefix only.
//   (c) Refusals: S reads M, P reads M, OP_UPDATE_UB inside, OP_CLEAR_COLOR on M after P0.
//   (d) P0 has initial clear on M -> preserved on merged pass, pixel-identical to mode 0.
#include "../nvn/nvn_mtl.m"

void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

static uint8_t g_ops[16384];
static size_t g_nops;
static void ops_reset(void) { g_nops = 0; }
static void *op_add(uint32_t code, size_t size) {
    op_hdr h = {code, (uint32_t)(sizeof h + size)};
    memcpy(g_ops + g_nops, &h, sizeof h);
    void *a = g_ops + g_nops + sizeof h;
    memset(a, 0, size);
    g_nops += h.size;
    return a;
}

static tex_t mk_tex(uint64_t ser, uint32_t w, uint32_t h, id<MTLTexture> *out_mtl) {
    tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .serial = ser,
        .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8,
              .width = w, .height = h, .depth = 1, .levels = 1, .samples = 1}};
    t.L.size = (uint64_t)w * (uint64_t)h * 4u;
    MTLTextureDescriptor *desc = tex_desc(&t, 0);
    desc.usage |= MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
    id<MTLTexture> mt = [g_dev newTextureWithDescriptor:desc];
    CHECK(mt != nil, "target texture allocates");
    if (mt) { res_add(mt); mtl_tex_init(&t); serial_put(t.serial, mt); }
    *out_mtl = mt;
    return t;
}

static const prog_t *mk_prog(const char *msl_src, int has_tex0, uint64_t key_id) {
    static prog_t progs[16];
    static int nprogs = 0;
    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@(msl_src) options:nil error:&err];
    CHECK(lib != nil && !err, "test shader library compiles");
    if (!lib) return NULL;
    NvShader *vs = [NvShader new];
    vs->stage = 0;
    vs->fn = [lib newFunctionWithName:@"vs_main"];
    snprintf(vs->key, sizeof vs->key, "rph_vs_%llu", (unsigned long long)key_id);
    NvShader *fs = [NvShader new];
    fs->stage = 1;
    fs->fn = [lib newFunctionWithName:@"fs_main"];
    snprintf(fs->key, sizeof fs->key, "rph_fs_%llu", (unsigned long long)key_id);
    if (has_tex0) {
        fs->rf.nb = 1;
        fs->rf.abi = 0;
        fs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = 0, .aid = 0, .dtt = MTLTextureType2D};
        fs->ae = [fs->fn newArgumentEncoderWithBufferIndex:0];
        fs->arg_len = fs->ae.encodedLength;
        CHECK(fs->ae != nil, "argument encoder created for fs_main");
    }
    NvProg *pr = [NvProg new];
    pr->sh[0] = vs;
    pr->sh[1] = fs;
    prog_t *p = &progs[nprogs++ & 15];
    *p = (prog_t){.magic = MAGIC('P', 'R', 'O', 'G'), .serial = 970000 + key_id};
    serial_put(p->serial, pr);
    return p;
}

static void read_pixels(id<MTLTexture> mt, uint8_t *dst, uint32_t w, uint32_t h) {
    uint32_t row = (w * 4u + 255u) & ~255u;
    id<MTLBuffer> buf = [g_dev newBufferWithLength:(NSUInteger)row * h options:MTLResourceStorageModeShared];
    res_add(buf);
    enc_b_copy_texture_buffer(blit(), mt, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(w, h, 1), buf, 0, row, (NSUInteger)row * h);
    CHECK(mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error(), "readback completes cleanly");
    for (uint32_t y = 0; y < h; y++)
        memcpy(dst + y * w * 4u, (const uint8_t *)buf.contents + y * row, w * 4u);
}

static const char *kMSL_Const =
    "#include <metal_stdlib>\nusing namespace metal;\n"
    "struct V { float4 pos [[position]]; };\n"
    "vertex V vs_main(uint vid [[vertex_id]]) {\n"
    "  float2 p[3] = { {-1,-1}, {3,-1}, {-1,3} };\n"
    "  V o; o.pos = float4(p[vid], 0, 1); return o;\n"
    "}\n"
    "fragment float4 fs_main() { return float4(0.25, 0.5, 0.75, 1.0); }\n";

static const char *kMSL_Sample =
    "#include <metal_stdlib>\nusing namespace metal;\n"
    "struct V { float4 pos [[position]]; };\n"
    "struct A { texture2d<float> t [[id(0)]]; };\n"
    "vertex V vs_main(uint vid [[vertex_id]]) {\n"
    "  float2 p[3] = { {-1,-1}, {3,-1}, {-1,3} };\n"
    "  V o; o.pos = float4(p[vid], 0, 1); return o;\n"
    "}\n"
    "fragment float4 fs_main(constant A &a [[buffer(0)]]) {\n"
    "  return float4(a.t.read(uint2(0,0)).rgb * 0.5 + 0.1, 1.0);\n"
    "}\n";

static void run_case_a_and_d(int with_clear_m, uint8_t out_px[8 * 8 * 4], int hoist_mode, uint64_t *out_m_passes) {
    id<MTLTexture> mM = nil, mS1 = nil, mS2 = nil;
    tex_t M = mk_tex(88100 + (uint64_t)with_clear_m * 10 + (uint64_t)hoist_mode * 30, 8, 8, &mM);
    tex_t S1 = mk_tex(88101 + (uint64_t)with_clear_m * 10 + (uint64_t)hoist_mode * 30, 8, 8, &mS1);
    tex_t S2 = mk_tex(88102 + (uint64_t)with_clear_m * 10 + (uint64_t)hoist_mode * 30, 8, 8, &mS2);
    if (!mM || !mS1 || !mS2) return;

    const int tid_s1 = 601, tid_s2 = 602;
    mtl_reg_tex(tid_s1, &S1, NULL);
    mtl_reg_tex(tid_s2, &S2, NULL);

    const prog_t *pr_const = mk_prog(kMSL_Const, 0, 1);
    const prog_t *pr_samp = mk_prog(kMSL_Sample, 1, 2);
    if (!pr_const || !pr_samp) return;

    ops_reset();
    p_set_rt *rt;
    p_bind_program *bp;
    p_draw *dw;

    // P0 on M
    rt = op_add(OP_SET_RT, sizeof *rt); rt->n = 1; rt->color[0] = &M;
    if (with_clear_m) {
        p_clear_color *cl = op_add(OP_CLEAR_COLOR, sizeof *cl);
        cl->index = 0; cl->mask = 0xf;
        cl->rgba[0] = 0.0f; cl->rgba[1] = 1.0f; cl->rgba[2] = 0.0f; cl->rgba[3] = 1.0f;
    }
    bp = op_add(OP_BIND_PROGRAM, sizeof *bp); bp->prog = pr_const; bp->stages = 0x3;
    dw = op_add(OP_DRAW, sizeof *dw); dw->prim = 4; dw->count = 3; dw->instances = 1;

    // S1 on S1
    rt = op_add(OP_SET_RT, sizeof *rt); rt->n = 1; rt->color[0] = &S1;
    p_clear_color *cl1 = op_add(OP_CLEAR_COLOR, sizeof *cl1);
    cl1->index = 0; cl1->mask = 0xf; cl1->rgba[0] = 1.0f; cl1->rgba[1] = 0.0f; cl1->rgba[2] = 0.0f; cl1->rgba[3] = 1.0f;
    bp = op_add(OP_BIND_PROGRAM, sizeof *bp); bp->prog = pr_const; bp->stages = 0x3;
    dw = op_add(OP_DRAW, sizeof *dw); dw->prim = 4; dw->count = 3; dw->instances = 1;

    // P1 on M sampling S1
    rt = op_add(OP_SET_RT, sizeof *rt); rt->n = 1; rt->color[0] = &M;
    bp = op_add(OP_BIND_PROGRAM, sizeof *bp); bp->prog = pr_samp; bp->stages = 0x3;
    p_bind_tex1 *bt = op_add(OP_BIND_TEX1, sizeof *bt); bt->stage = 1; bt->slot = 0; bt->h = (uint64_t)(unsigned)tid_s1;
    dw = op_add(OP_DRAW, sizeof *dw); dw->prim = 4; dw->count = 3; dw->instances = 1;

    // S2 on S2
    rt = op_add(OP_SET_RT, sizeof *rt); rt->n = 1; rt->color[0] = &S2;
    p_clear_color *cl2 = op_add(OP_CLEAR_COLOR, sizeof *cl2);
    cl2->index = 0; cl2->mask = 0xf; cl2->rgba[0] = 0.0f; cl2->rgba[1] = 0.0f; cl2->rgba[2] = 1.0f; cl2->rgba[3] = 1.0f;
    bp = op_add(OP_BIND_PROGRAM, sizeof *bp); bp->prog = pr_const; bp->stages = 0x3;
    dw = op_add(OP_DRAW, sizeof *dw); dw->prim = 4; dw->count = 3; dw->instances = 1;

    // P2 on M sampling S2
    rt = op_add(OP_SET_RT, sizeof *rt); rt->n = 1; rt->color[0] = &M;
    bp = op_add(OP_BIND_PROGRAM, sizeof *bp); bp->prog = pr_samp; bp->stages = 0x3;
    bt = op_add(OP_BIND_TEX1, sizeof *bt); bt->stage = 1; bt->slot = 0; bt->h = (uint64_t)(unsigned)tid_s2;
    dw = op_add(OP_DRAW, sizeof *dw); dw->prim = 4; dw->count = 3; dw->instances = 1;

    op_add(OP_END, 0);

    state_reset(); memset(&R, 0, sizeof R);
    memset(&g_rph, 0, sizeof g_rph);
    g_rph_cfg = hoist_mode;
    g_rph_runs = g_rph_merges = g_rph_draws_def = g_rph_bytes_saved = 0;

    mtl_sub_begin();
    uint64_t p0 = g_stat_pass;
    mtl_exec(g_ops);
    if (g_enc) rp_end();
    *out_m_passes = g_stat_pass - p0;

    read_pixels(mM, out_px, 8, 8);
    mtl_tex_release(&M); mtl_tex_release(&S1); mtl_tex_release(&S2);
}

static void test_case_a_and_d(void) {
    for (int cl = 0; cl <= 1; cl++) {
        uint8_t px0[8 * 8 * 4] = {0}, px1[8 * 8 * 4] = {0};
        uint64_t np0 = 0, np1 = 0;
        run_case_a_and_d(cl, px0, 0, &np0);
        run_case_a_and_d(cl, px1, 1, &np1);
        CHECK(np1 < np0, cl ? "case (d) with initial clear reduces total render passes" : "case (a) P0 S1 P1 S2 P2 merges M passes");
        CHECK(g_rph_merges == 2, cl ? "case (d) proves 2 merges" : "case (a) proves 2 merges");
        int same = (memcmp(px0, px1, sizeof px0) == 0);
        if (!same) {
            for (int i = 0; i < 64; i++) {
                if (memcmp(px0 + i * 4, px1 + i * 4, 4) != 0) {
                    fprintf(stderr, "DIAG cl=%d np0=%llu np1=%llu merges=%llu def=%llu first diff px(%d,%d): mode0=(%u,%u,%u,%u) mode1=(%u,%u,%u,%u)\n",
                            cl, (unsigned long long)np0, (unsigned long long)np1,
                            (unsigned long long)g_rph_merges, (unsigned long long)g_rph_draws_def,
                            i % 8, i / 8,
                            px0[i*4], px0[i*4+1], px0[i*4+2], px0[i*4+3],
                            px1[i*4], px1[i*4+1], px1[i*4+2], px1[i*4+3]);
                    break;
                }
            }
        }
        CHECK(same, cl ? "case (d) pixel-identical with initial clear on M" : "case (a) pixel-identical to DM_NVN_RP_HOIST=0");
    }
}

static void test_case_b_war(void) {
    id<MTLTexture> mM = nil, mS1 = nil;
    tex_t M = mk_tex(88200, 8, 8, &mM);
    tex_t S1 = mk_tex(88201, 8, 8, &mS1);
    if (!mM || !mS1) return;
    const int tid_s1 = 610;
    mtl_reg_tex(tid_s1, &S1, NULL);
    const prog_t *pr_const = mk_prog(kMSL_Const, 0, 3);
    const prog_t *pr_samp = mk_prog(kMSL_Sample, 1, 4);
    if (!pr_const || !pr_samp) return;

    // P0 -> S1 -> P1(samples S1) -> S2(writes S1 -> WAR!) -> P2
    ops_reset();
    p_set_rt *rt; p_bind_program *bp; p_draw *dw; p_bind_tex1 *bt;
    rt = op_add(OP_SET_RT, sizeof *rt); rt->n = 1; rt->color[0] = &M;
    bp = op_add(OP_BIND_PROGRAM, sizeof *bp); bp->prog = pr_const; bp->stages = 0x3;
    dw = op_add(OP_DRAW, sizeof *dw); dw->prim = 4; dw->count = 3; dw->instances = 1;

    rt = op_add(OP_SET_RT, sizeof *rt); rt->n = 1; rt->color[0] = &S1;
    bp = op_add(OP_BIND_PROGRAM, sizeof *bp); bp->prog = pr_const; bp->stages = 0x3;
    dw = op_add(OP_DRAW, sizeof *dw); dw->prim = 4; dw->count = 3; dw->instances = 1;

    rt = op_add(OP_SET_RT, sizeof *rt); rt->n = 1; rt->color[0] = &M;
    bp = op_add(OP_BIND_PROGRAM, sizeof *bp); bp->prog = pr_samp; bp->stages = 0x3;
    bt = op_add(OP_BIND_TEX1, sizeof *bt); bt->stage = 1; bt->slot = 0; bt->h = (uint64_t)(unsigned)tid_s1;
    dw = op_add(OP_DRAW, sizeof *dw); dw->prim = 4; dw->count = 3; dw->instances = 1;

    // S2 reuses S1 -> WAR against P1's read of S1
    rt = op_add(OP_SET_RT, sizeof *rt); rt->n = 1; rt->color[0] = &S1;
    bp = op_add(OP_BIND_PROGRAM, sizeof *bp); bp->prog = pr_const; bp->stages = 0x3;
    dw = op_add(OP_DRAW, sizeof *dw); dw->prim = 4; dw->count = 3; dw->instances = 1;

    rt = op_add(OP_SET_RT, sizeof *rt); rt->n = 1; rt->color[0] = &M;
    bp = op_add(OP_BIND_PROGRAM, sizeof *bp); bp->prog = pr_const; bp->stages = 0x3;
    dw = op_add(OP_DRAW, sizeof *dw); dw->prim = 4; dw->count = 3; dw->instances = 1;
    op_add(OP_END, 0);

    state_reset(); memset(&R, 0, sizeof R); memset(&g_rph, 0, sizeof g_rph);
    g_rph_cfg = 1; g_rph_merges = 0; memset(g_rph_bnd, 0, sizeof g_rph_bnd);
    mtl_sub_begin();
    mtl_exec(g_ops);
    if (g_enc) rp_end();
    mtl_wait(mtl_sub_commit(), 10000000000ull);
    // Prefix P0-S1-P1 merges (1 merge), WAR blocks S2-P2
    CHECK(g_rph_merges == 1 && g_rph_bnd[RD_WAR] >= 1, "case (b) WAR merges prefix only and blocks S2 reuse");
    mtl_tex_release(&M); mtl_tex_release(&S1);
}

static void test_case_c_refusals(void) {
    id<MTLTexture> mM = nil, mS = nil;
    tex_t M = mk_tex(88300, 8, 8, &mM);
    tex_t S = mk_tex(88301, 8, 8, &mS);
    if (!mM || !mS) return;
    const int tid_m = 620;
    mtl_reg_tex(tid_m, &M, NULL);
    const prog_t *pr_const = mk_prog(kMSL_Const, 0, 5);
    const prog_t *pr_samp = mk_prog(kMSL_Sample, 1, 6);
    if (!pr_const || !pr_samp) return;
    void *ub_mem = NULL;
    size_t ub_sz = 16384;
    if (posix_memalign(&ub_mem, (size_t)getpagesize(), ub_sz) != 0 || !ub_mem) {
        CHECK(0, "allocate ub pool memory");
        return;
    }
    memset(ub_mem, 0, ub_sz);
    mtl_pool_add(ub_mem, ub_sz);

    for (int kind = 0; kind < 4; kind++) {
        ops_reset();
        p_set_rt *rt; p_bind_program *bp; p_draw *dw; p_bind_tex1 *bt;
        rt = op_add(OP_SET_RT, sizeof *rt); rt->n = 1; rt->color[0] = &M;
        bp = op_add(OP_BIND_PROGRAM, sizeof *bp);
        bp->prog = (kind == 1 ? pr_samp : pr_const);
        bp->stages = 0x3;
        if (kind == 1) { bt = op_add(OP_BIND_TEX1, sizeof *bt); bt->stage = 1; bt->slot = 0; bt->h = (uint64_t)(unsigned)tid_m; }
        dw = op_add(OP_DRAW, sizeof *dw); dw->prim = 4; dw->count = 3; dw->instances = 1;

        if (kind == 2) {
            uint64_t *up = op_add(OP_UPDATE_UB, 24);
            up[0] = (uint64_t)(uintptr_t)ub_mem; up[1] = 8; up[2] = 0;
        }

        rt = op_add(OP_SET_RT, sizeof *rt); rt->n = 1; rt->color[0] = &S;
        bp = op_add(OP_BIND_PROGRAM, sizeof *bp);
        bp->prog = (kind == 0 ? pr_samp : pr_const);
        bp->stages = 0x3;
        if (kind == 0) { bt = op_add(OP_BIND_TEX1, sizeof *bt); bt->stage = 1; bt->slot = 0; bt->h = (uint64_t)(unsigned)tid_m; }
        dw = op_add(OP_DRAW, sizeof *dw); dw->prim = 4; dw->count = 3; dw->instances = 1;

        rt = op_add(OP_SET_RT, sizeof *rt); rt->n = 1; rt->color[0] = &M;
        if (kind == 3) {
            p_clear_color *cl = op_add(OP_CLEAR_COLOR, sizeof *cl);
            cl->index = 0; cl->mask = 0xf; cl->rgba[0] = 0.5f; cl->rgba[3] = 1.0f;
        }
        bp = op_add(OP_BIND_PROGRAM, sizeof *bp); bp->prog = pr_const; bp->stages = 0x3;
        dw = op_add(OP_DRAW, sizeof *dw); dw->prim = 4; dw->count = 3; dw->instances = 1;
        op_add(OP_END, 0);

        state_reset(); memset(&R, 0, sizeof R); memset(&g_rph, 0, sizeof g_rph);
        g_rph_cfg = 1; g_rph_merges = 0; memset(g_rph_bnd, 0, sizeof g_rph_bnd);
        mtl_sub_begin();
        mtl_exec(g_ops);
        if (g_enc) rp_end();
        mtl_wait(mtl_sub_commit(), 10000000000ull);
        CHECK(g_rph_merges == 0, kind == 0 ? "case (c0) S reads M refused" :
                                 kind == 1 ? "case (c1) P reads M refused" :
                                 kind == 2 ? "case (c2) OP_UPDATE_UB refused" :
                                             "case (c3) OP_CLEAR_COLOR on M after P0 refused");
    }
    mtl_tex_release(&M); mtl_tex_release(&S);
}

int main(void) {
    mtl_init();
    if (!g_dev) { fprintf(stderr, "skip: no Metal device\n"); return 0; }
    test_case_a_and_d();
    test_case_b_war();
    test_case_c_refusals();
    printf("t_rp_hoist: %d checks, %d failed\n", checks, failed);
    return failed ? 1 : 0;
}
