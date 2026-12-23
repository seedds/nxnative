// Continued render passes with bindless handles and storage buffers:
// - SBUFP / SBUFU / SBUFQ disjoint-range proof when !pool && !dyn
// - TEXA / IMGU / TBUFU exact handle resolution
// - Unbound/short UBO handles on TEXU / IMGU / TBUFU match encode_args (dummy texture, no false split)
// - Pass-level memoization invalidates on g_ubo_rc_gen, g_prog_ser_gen, and pool_gen_cur changes
// - Conservative splits for overlapping buffers, GMEM, pool, and DM_NVN_RT_TEXU=0
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

typedef struct { uint8_t p[8192]; size_t n; } chain;
static void emit(chain *c, unsigned op, const void *a, size_t n) {
    size_t size = (8 + n + 7) & ~7ull;
    if (c->n + size > sizeof c->p) abort();
    op_hdr h = {op, (uint32_t)size};
    memcpy(c->p + c->n, &h, 8);
    if (n) memcpy(c->p + c->n + 8, a, n);
    c->n += size;
}
static tex_t make_tex(uint64_t serial, void *mem) {
    tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .serial = serial, .mem = mem, .off = (int64_t)serial << 20};
    t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&t.d, &t.L);
    return t;
}
static void triangle(chain *c) {
    p_draw d = {.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .count = 3, .instances = 1};
    emit(c, OP_DRAW, &d, sizeof d);
}
static void program(chain *c, const prog_t *pg, unsigned stages) {
    p_bind_program bind = {.prog = pg, .stages = stages};
    emit(c, OP_BIND_PROGRAM, &bind, sizeof bind);
}
static void run(chain *c) {
    emit(c, OP_END, NULL, 0);
    state_reset();
    memset(&R, 0, sizeof R);
    mtl_sub_begin();
    mtl_exec(c->p);
    mtl_sub_commit();
    mtl_drain();
    CHECK(!mtl_last_commit_error(), "submission has no GPU error");
    CHECK(!g_unb, "submission leaves no deferred unbind");
}
static void check_pixels(tex_t *t, int red, int green, const char *label) {
    id<MTLTexture> mt = tex_mtl(t);
    id<MTLBuffer> b = [g_dev newBufferWithLength:2048 options:MTLResourceStorageModeShared];
    CHECK(mt && b, "readback resources allocate");
    if (!mt || !b) return;
    id<MTLCommandQueue> q = [g_dev newCommandQueue];
    id<MTLCommandBuffer> cb = [q commandBuffer];
    id<MTLBlitCommandEncoder> en = [cb blitCommandEncoder];
    [en copyFromTexture:mt sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0)
             sourceSize:MTLSizeMake(8, 8, 1) toBuffer:b destinationOffset:0
      destinationBytesPerRow:256 destinationBytesPerImage:2048 options:MTLBlitOptionNone];
    [en endEncoding];
    [cb commit];
    [cb waitUntilCompleted];
    CHECK(cb.status == MTLCommandBufferStatusCompleted, "GPU readback completes");
    if (cb.status != MTLCommandBufferStatusCompleted) return;
    int ok = 1;
    for (int y = 0; y < 8; y++) {
        for (int x = 0; x < 8; x++) {
            const uint8_t *p = (const uint8_t *)b.contents + y * 256 + x * 4;
            ok &= p[0] == red && p[1] == green && p[2] == 0 && p[3] == 255;
        }
    }
    CHECK(ok, label);
}
static void *alloc_pool(size_t bytes) {
    void *mem = NULL;
    if (posix_memalign(&mem, (size_t)getpagesize(), bytes)) abort();
    memset(mem, 0, bytes);
    mtl_pool_add(mem, bytes);
    return mem;
}
static uint64_t replay_after_barrier(const prog_t *red_pg, const prog_t *second_pg, tex_t *target,
                                     const p_bind_buf *ub, const p_bind_buf *sb,
                                     const p_bind_tex1 *t0, const p_bind_tex1 *t1) {
    p_set_rt rt = {.n = 1};
    rt.color[0] = target;
    uint32_t bar_bits = NVN_BARRIER_ORDER_FRAGMENTS_BIT | NVN_BARRIER_INVALIDATE_TEXTURE_BIT;
    chain c = {0};
    emit(&c, OP_SET_RT, &rt, sizeof rt);
    program(&c, red_pg, 3);
    triangle(&c);
    emit(&c, OP_BARRIER, &bar_bits, 4);
    emit(&c, OP_SET_RT, &rt, sizeof rt);
    program(&c, second_pg, 3);
    if (ub) emit(&c, OP_BIND_UBO, ub, sizeof *ub);
    if (sb) emit(&c, OP_BIND_SSBO, sb, sizeof *sb);
    if (t0) emit(&c, OP_BIND_TEX1, t0, sizeof *t0);
    if (t1) emit(&c, OP_BIND_TEX1, t1, sizeof *t1);
    triangle(&c);
    chain warm = c;
    run(&warm);
    uint64_t before = g_stat_pass;
    run(&c);
    return g_stat_pass - before;
}

static void test_direct_guards(tex_t *rt_tex, tex_t *other_tex, void *pool_rt, void *pool_buf, void *pool_ubo) {
    state_reset();
    memset(&R, 0, sizeof R);
    R.rt.n = 1;
    R.rt.color[0] = rt_tex;
    g_samples_fb_left = 1;

    static NvProg *pr;
    static NvShader *fs;
    if (!pr) {
        pr = [NvProg new];
        fs = [NvShader new];
        fs->stage = 1;
        pr->sh[1] = fs;
    }

    // IMGU: disjoint vs colliding vs unbound UBO (dummy, as in encode_args)
    memset(&fs->rf, 0, sizeof fs->rf);
    fs->rf.bindless = 1;
    fs->rf.nb = 1;
    fs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_IMGU, .reg = 2, .off = 0};
    S.ubo[1][2] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)pool_ubo, .size = 64};
    *(uint32_t *)pool_ubo = 702;   // other_tex
    CHECK(draw_samples_rt(pr) == (rt_texu_on() ? 0 : 1), "IMGU disjoint handle continues when DM_NVN_RT_TEXU=1");
    *(uint32_t *)pool_ubo = 701;   // rt_tex
    CHECK(draw_samples_rt(pr) == 1, "IMGU colliding handle splits");
    S.ubo[1][2] = (p_bind_buf){0};
    CHECK(draw_samples_rt(pr) == (rt_texu_on() ? 0 : 1), "IMGU unbound UBO binds dummy without false split when DM_NVN_RT_TEXU=1");

    // TBUFU: disjoint vs colliding vs unbound UBO vs array cap
    fs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TBUFU, .reg = 2, .off = 0};
    S.ubo[1][2] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)pool_ubo, .size = 64};
    *(uint32_t *)pool_ubo = 702;
    CHECK(draw_samples_rt(pr) == (rt_texu_on() ? 0 : 1), "TBUFU disjoint handle continues when DM_NVN_RT_TEXU=1");
    *(uint32_t *)pool_ubo = 701;
    CHECK(draw_samples_rt(pr) == 1, "TBUFU colliding handle splits");
    S.ubo[1][2] = (p_bind_buf){0};
    CHECK(draw_samples_rt(pr) == (rt_texu_on() ? 0 : 1), "TBUFU unbound UBO binds dummy without false split when DM_NVN_RT_TEXU=1");
    S.ubo[1][2] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)pool_ubo, .size = 64};
    fs->rf.b[0].n = 600;
    *(uint32_t *)pool_ubo = 702;
    CHECK(draw_samples_rt(pr) == 1, "TBUFU array exceeding cap stays conservative");

    // SBUFQ: disjoint vs colliding vs null address
    memset(&fs->rf, 0, sizeof fs->rf);
    fs->rf.bindless = 1;
    fs->rf.nb = 2;
    fs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEXU, .reg = 2, .off = 0};
    fs->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SBUFQ, .off = 0};
    *(uint32_t *)pool_ubo = 702;
    uint64_t buf_addr = (uint64_t)(uintptr_t)pool_buf;
    memcpy(S.push[0], &buf_addr, 8);
    CHECK(draw_samples_rt(pr) == (rt_texu_on() ? 0 : 1), "SBUFQ disjoint pool continues when DM_NVN_RT_TEXU=1");
    uint64_t rt_addr = (uint64_t)(uintptr_t)pool_rt;
    memcpy(S.push[0], &rt_addr, 8);
    CHECK(draw_samples_rt(pr) == 1, "SBUFQ overlapping RT pool splits");
    uint64_t zero_addr = 0;
    memcpy(S.push[0], &zero_addr, 8);
    CHECK(draw_samples_rt(pr) == 1, "SBUFQ null address stays conservative");

    // Non-bindless (rf.bindless == 0) SBUFP / SBUFU / SBUFQ / GMEM: disjoint continues when DM_NVN_RT_TEXU=1, overlapping and GMEM always split
    memset(&fs->rf, 0, sizeof fs->rf);
    fs->rf.nb = 1;
    fs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 0};
    S.ssbo[1][0] = (p_bind_buf){.addr = buf_addr, .size = 64};
    CHECK(draw_samples_rt(pr) == (rt_texu_on() ? 0 : 1), "non-bindless SBUFP disjoint continues when DM_NVN_RT_TEXU=1");
    S.ssbo[1][0] = (p_bind_buf){.addr = rt_addr, .size = 64};
    CHECK(draw_samples_rt(pr) == 1, "non-bindless SBUFP overlapping RT splits");
    S.ssbo[1][0] = (p_bind_buf){0};
    CHECK(draw_samples_rt(pr) == 1, "non-bindless SBUFP null address stays conservative");
    fs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFU, .reg = 2, .off = 8};
    S.ubo[1][2] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)pool_ubo, .size = 64};
    memcpy((uint8_t *)pool_ubo + 8, &buf_addr, 8);
    CHECK(draw_samples_rt(pr) == (rt_texu_on() ? 0 : 1), "non-bindless SBUFU disjoint continues when DM_NVN_RT_TEXU=1");
    memcpy((uint8_t *)pool_ubo + 8, &rt_addr, 8);
    CHECK(draw_samples_rt(pr) == 1, "non-bindless SBUFU overlapping RT splits");
    fs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFQ, .off = 0};
    memcpy(S.push[0], &buf_addr, 8);
    CHECK(draw_samples_rt(pr) == (rt_texu_on() ? 0 : 1), "non-bindless SBUFQ disjoint continues when DM_NVN_RT_TEXU=1");
    memcpy(S.push[0], &rt_addr, 8);
    CHECK(draw_samples_rt(pr) == 1, "non-bindless SBUFQ overlapping RT splits");
    fs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_GMEM};
    CHECK(draw_samples_rt(pr) == 1, "non-bindless GMEM always splits");

    // TEXU with unbound UBO stays dummy (no regression vs main)
    memset(&fs->rf, 0, sizeof fs->rf);
    fs->rf.bindless = 1;
    fs->rf.nb = 1;
    fs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEXU, .reg = 2, .off = 0};
    S.ubo[1][2] = (p_bind_buf){0};
    CHECK(draw_samples_rt(pr) == 0, "TEXU unbound UBO binds dummy without false split");

    // Memoization invalidates on g_ubo_rc_gen (e.g. GPU write / snapshot change) inside an open pass
    if (rt_texu_on()) {
        fs->rf.bindless = 1;
        fs->rf.nb = 2;
        fs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEXU, .reg = 2, .off = 0};
        fs->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SBUFU, .reg = 2, .off = 8};
        S.ubo[1][2] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)pool_ubo, .size = 64};
        *(uint32_t *)pool_ubo = 702;
        memcpy((uint8_t *)pool_ubo + 8, &buf_addr, 8);
        id saved_enc = g_enc; uint64_t saved_pser = g_pass.serial;
        uint64_t saved_fbar = g_fb_bar, saved_pfbar = g_pass_fb_bar;
        g_enc = (id)pr; g_pass.serial = 999999; g_fb_bar = 2; g_pass_fb_bar = 1;
        CHECK(draw_samples_rt(pr) == 0, "memo warm: disjoint SBUFU continues in open pass");
        memcpy((uint8_t *)pool_ubo + 8, &rt_addr, 8);
        g_ubo_rc_gen++;
        CHECK(draw_samples_rt(pr) == 1, "memo invalidates on g_ubo_rc_gen bump");
        // Memoization also invalidates on g_prog_ser_gen (program table change)
        memcpy((uint8_t *)pool_ubo + 8, &buf_addr, 8);
        g_ubo_rc_gen++;
        CHECK(draw_samples_rt(pr) == 0, "memo warm again after g_ubo_rc_gen bump");
        fs->rf.b[1] = (nvn_rbind){.kind = NVN_RB_GMEM};
        atomic_fetch_add(&g_prog_ser_gen, 1);
        CHECK(draw_samples_rt(pr) == 1, "memo invalidates on g_prog_ser_gen bump");
        g_enc = saved_enc; g_pass.serial = saved_pser;
        g_fb_bar = saved_fbar; g_pass_fb_bar = saved_pfbar;
    }

    g_samples_fb_left = 0;
    (void)other_tex;
}

int main(void) { @autoreleasepool {
    alarm(60);
    setvbuf(stdout, NULL, _IONBF, 0);
    mtl_init();

    NSError *error = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
         "float4 position(uint i) { float2 p[3]={float2(-1,-1),float2(3,-1),float2(-1,3)}; return float4(p[i],0,1); }\n"
         "vertex float4 v(uint i [[vertex_id]]) { return position(i); }\n"
         "fragment float4 red() { return float4(1,0,0,1); }\n"
         "fragment float4 green() { return float4(0,1,0,1); }\n"
         "struct TexSbuf { texture2d<float,access::read> tex [[id(0)]]; const device uint *buf [[id(1)]]; };\n"
         "fragment float4 read_tex_sbuf(float4 p [[position]], constant TexSbuf &a [[buffer(0)]]) {\n"
         "    float4 c = a.tex.read(uint2(p.xy));\n"
         "    return a.buf[0] ? c : float4(0,0,1,1);\n"
         "}\n"
         "struct TexArr { array<texture2d<float,access::read>, 2> tex [[id(0)]]; };\n"
         "fragment float4 read_texa(float4 p [[position]], constant TexArr &a [[buffer(0)]]) {\n"
         "    return a.tex[0].read(uint2(p.xy));\n"
         "}\n"
         "struct OnlySbuf { const device uint *buf [[id(0)]]; };\n"
         "fragment float4 read_only_sbuf(constant OnlySbuf &a [[buffer(0)]]) {\n"
         "    return a.buf[0] ? float4(0,1,0,1) : float4(0,0,1,1);\n"
         "}\n" options:nil error:&error];
    if (!lib) { fprintf(stderr, "%s\n", error.localizedDescription.UTF8String); return 2; }

    size_t page = (size_t)getpagesize();
    void *pool_rt = alloc_pool(page);
    void *pool_other = alloc_pool(page);
    void *pool_buf = alloc_pool(page);
    void *pool_ubo = alloc_pool(page);
    *(uint32_t *)pool_rt = 1;
    *(uint32_t *)pool_buf = 1;

    tex_t rt_tex = make_tex(991001, pool_rt);
    tex_t green_tex = make_tex(991002, pool_other);
    mtl_reg_tex(701, &rt_tex, NULL);
    mtl_reg_tex(702, &green_tex, NULL);

    static NvShader *vs;
    vs = [NvShader new];
    vs->fn = [lib newFunctionWithName:@"v"];
    vs->stage = 0;

    prog_t red_pg = {.serial = 991010}, green_pg = {.serial = 991011};
    static NvProg *red_pr, *green_pr;
    red_pr = [NvProg new]; red_pr->sh[0] = vs; red_pr->sh[1] = [NvShader new];
    red_pr->sh[1]->fn = [lib newFunctionWithName:@"red"]; red_pr->sh[1]->stage = 1;
    red_pr->sh[1]->rf.color_known = 1; red_pr->sh[1]->rf.color_mask = 1;
    serial_put(red_pg.serial, red_pr);

    green_pr = [NvProg new]; green_pr->sh[0] = vs; green_pr->sh[1] = [NvShader new];
    green_pr->sh[1]->fn = [lib newFunctionWithName:@"green"]; green_pr->sh[1]->stage = 1;
    green_pr->sh[1]->rf.color_known = 1; green_pr->sh[1]->rf.color_mask = 1;
    serial_put(green_pg.serial, green_pr);

    // Seed green_tex with solid green (0, 255, 0, 255).
    {
        chain seed = {0};
        p_set_rt rt = {.n = 1};
        rt.color[0] = &green_tex;
        emit(&seed, OP_SET_RT, &rt, sizeof rt);
        program(&seed, &green_pg, 3);
        triangle(&seed);
        run(&seed);
        check_pixels(&green_tex, 0, 255, "seed green texture renders green");
    }

    // Programs for Cases 1-4 (kept in static strong refs so ARC never reuses pointers in g_pso).
    prog_t sbufp_pg = {.serial = 991012}, sbufu_pg = {.serial = 991013};
    prog_t gmem_pg = {.serial = 991014}, pool_pg = {.serial = 991015}, texa_pg = {.serial = 991016};
    prog_t nb_sbufp_pg = {.serial = 991017};
    static NvProg *sbufp_pr, *sbufu_pr, *gmem_pr, *pool_pr, *texa_pr, *nb_sbufp_pr;

    sbufp_pr = [NvProg new]; sbufp_pr->sh[0] = vs; sbufp_pr->sh[1] = [NvShader new];
    sbufp_pr->sh[1]->stage = 1; sbufp_pr->sh[1]->fn = [lib newFunctionWithName:@"read_tex_sbuf"];
    strcpy(sbufp_pr->sh[1]->key, "rt-texu-sbufp");
    sbufp_pr->sh[1]->ae = [sbufp_pr->sh[1]->fn newArgumentEncoderWithBufferIndex:0];
    sbufp_pr->sh[1]->arg_len = sbufp_pr->sh[1]->ae.encodedLength;
    sbufp_pr->sh[1]->rf.bindless = 1; sbufp_pr->sh[1]->rf.nb = 2;
    sbufp_pr->sh[1]->rf.color_known = 1; sbufp_pr->sh[1]->rf.color_mask = 1;
    sbufp_pr->sh[1]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEXU, .reg = 2, .off = 0, .aid = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    sbufp_pr->sh[1]->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 0, .aid = 1};
    serial_put(sbufp_pg.serial, sbufp_pr);

    sbufu_pr = [NvProg new]; sbufu_pr->sh[0] = vs; sbufu_pr->sh[1] = [NvShader new];
    sbufu_pr->sh[1]->stage = 1; sbufu_pr->sh[1]->fn = [lib newFunctionWithName:@"read_tex_sbuf"];
    strcpy(sbufu_pr->sh[1]->key, "rt-texu-sbufu");
    sbufu_pr->sh[1]->ae = [sbufu_pr->sh[1]->fn newArgumentEncoderWithBufferIndex:0];
    sbufu_pr->sh[1]->arg_len = sbufu_pr->sh[1]->ae.encodedLength;
    sbufu_pr->sh[1]->rf.bindless = 1; sbufu_pr->sh[1]->rf.nb = 2;
    sbufu_pr->sh[1]->rf.color_known = 1; sbufu_pr->sh[1]->rf.color_mask = 1;
    sbufu_pr->sh[1]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEXU, .reg = 2, .off = 0, .aid = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    sbufu_pr->sh[1]->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SBUFU, .reg = 2, .off = 8, .aid = 1};
    serial_put(sbufu_pg.serial, sbufu_pr);

    gmem_pr = [NvProg new]; gmem_pr->sh[0] = vs; gmem_pr->sh[1] = [NvShader new];
    gmem_pr->sh[1]->stage = 1; gmem_pr->sh[1]->fn = [lib newFunctionWithName:@"green"];
    strcpy(gmem_pr->sh[1]->key, "rt-texu-gmem");
    gmem_pr->sh[1]->rf.bindless = 1; gmem_pr->sh[1]->rf.nb = 2;
    gmem_pr->sh[1]->rf.color_known = 1; gmem_pr->sh[1]->rf.color_mask = 1;
    gmem_pr->sh[1]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEXU, .reg = 2, .off = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    gmem_pr->sh[1]->rf.b[1] = (nvn_rbind){.kind = NVN_RB_GMEM};
    serial_put(gmem_pg.serial, gmem_pr);

    pool_pr = [NvProg new]; pool_pr->sh[0] = vs; pool_pr->sh[1] = [NvShader new];
    pool_pr->sh[1]->stage = 1; pool_pr->sh[1]->fn = [lib newFunctionWithName:@"green"];
    strcpy(pool_pr->sh[1]->key, "rt-texu-pool");
    pool_pr->sh[1]->rf.bindless = 1; pool_pr->sh[1]->rf.pool = 1; pool_pr->sh[1]->rf.nb = 1;
    pool_pr->sh[1]->rf.color_known = 1; pool_pr->sh[1]->rf.color_mask = 1;
    pool_pr->sh[1]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEXP, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    serial_put(pool_pg.serial, pool_pr);

    texa_pr = [NvProg new]; texa_pr->sh[0] = vs; texa_pr->sh[1] = [NvShader new];
    texa_pr->sh[1]->stage = 1; texa_pr->sh[1]->fn = [lib newFunctionWithName:@"read_texa"];
    strcpy(texa_pr->sh[1]->key, "rt-texu-texa");
    texa_pr->sh[1]->ae = [texa_pr->sh[1]->fn newArgumentEncoderWithBufferIndex:0];
    texa_pr->sh[1]->arg_len = texa_pr->sh[1]->ae.encodedLength;
    texa_pr->sh[1]->rf.nb = 1;
    texa_pr->sh[1]->rf.color_known = 1; texa_pr->sh[1]->rf.color_mask = 1;
    texa_pr->sh[1]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEXA, .off = DMSH_C2_TEX, .n = 2, .aid = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    serial_put(texa_pg.serial, texa_pr);

    nb_sbufp_pr = [NvProg new]; nb_sbufp_pr->sh[0] = vs; nb_sbufp_pr->sh[1] = [NvShader new];
    nb_sbufp_pr->sh[1]->stage = 1; nb_sbufp_pr->sh[1]->fn = [lib newFunctionWithName:@"read_only_sbuf"];
    strcpy(nb_sbufp_pr->sh[1]->key, "rt-texu-nb-sbufp");
    nb_sbufp_pr->sh[1]->ae = [nb_sbufp_pr->sh[1]->fn newArgumentEncoderWithBufferIndex:0];
    nb_sbufp_pr->sh[1]->arg_len = nb_sbufp_pr->sh[1]->ae.encodedLength;
    nb_sbufp_pr->sh[1]->rf.nb = 1;
    nb_sbufp_pr->sh[1]->rf.color_known = 1; nb_sbufp_pr->sh[1]->rf.color_mask = 1;
    nb_sbufp_pr->sh[1]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 0, .aid = 0};
    serial_put(nb_sbufp_pg.serial, nb_sbufp_pr);

    p_bind_buf ub = {.stage = 1, .index = 2, .addr = (uint64_t)(uintptr_t)pool_ubo, .size = 64};
    uint64_t expected_cont = rt_texu_on() && rtc_on() ? 1u : 2u;

    // Case 1: bindless=1 (TEXU disjoint) + disjoint SBUFP / SBUFU -> continues when DM_NVN_RT_TEXU=1 (splits when =0)
    *(uint32_t *)pool_ubo = 702;
    {
        p_bind_buf sb = {.stage = 1, .index = 0, .addr = (uint64_t)(uintptr_t)pool_buf, .size = 64};
        uint64_t passes = replay_after_barrier(&red_pg, &sbufp_pg, &rt_tex, &ub, &sb, NULL, NULL);
        CHECK(passes == expected_cont, rt_texu_on() ? "Case 1a: disjoint TEXU + SBUFP continues (1 pass)" : "Case 5a: DM_NVN_RT_TEXU=0 splits disjoint TEXU + SBUFP (2 passes)");
        check_pixels(&rt_tex, 0, 255, "Case 1a: disjoint TEXU + SBUFP pixels exact");
    }
    {
        uint64_t buf_addr = (uint64_t)(uintptr_t)pool_buf;
        memcpy((uint8_t *)pool_ubo + 8, &buf_addr, 8);
        uint64_t passes = replay_after_barrier(&red_pg, &sbufu_pg, &rt_tex, &ub, NULL, NULL, NULL);
        CHECK(passes == expected_cont, rt_texu_on() ? "Case 1b: disjoint TEXU + SBUFU continues (1 pass)" : "Case 5b: DM_NVN_RT_TEXU=0 splits disjoint TEXU + SBUFU (2 passes)");
        check_pixels(&rt_tex, 0, 255, "Case 1b: disjoint TEXU + SBUFU pixels exact");
    }

    // Case 2: bindless=1 (TEXU disjoint) + colliding SBUFP / SBUFU overlapping rt_tex's backing pool -> splits (2 passes)
    {
        p_bind_buf sb = {.stage = 1, .index = 0, .addr = (uint64_t)(uintptr_t)pool_rt, .size = 64};
        uint64_t passes = replay_after_barrier(&red_pg, &sbufp_pg, &rt_tex, &ub, &sb, NULL, NULL);
        CHECK(passes == 2u, "Case 2a: overlapping SBUFP splits (2 passes)");
        check_pixels(&rt_tex, 0, 255, "Case 2a: overlapping SBUFP pixels exact");
    }
    {
        uint64_t rt_addr = (uint64_t)(uintptr_t)pool_rt;
        memcpy((uint8_t *)pool_ubo + 8, &rt_addr, 8);
        uint64_t passes = replay_after_barrier(&red_pg, &sbufu_pg, &rt_tex, &ub, NULL, NULL, NULL);
        CHECK(passes == 2u, "Case 2b: overlapping SBUFU splits (2 passes)");
        check_pixels(&rt_tex, 0, 255, "Case 2b: overlapping SBUFU pixels exact");
    }

    // Case 3: bindless=1 + NVN_RB_GMEM or sh->rf.pool=1 -> conservative split (2 passes)
    {
        uint64_t passes = replay_after_barrier(&red_pg, &gmem_pg, &rt_tex, &ub, NULL, NULL, NULL);
        CHECK(passes == 2u, "Case 3a: NVN_RB_GMEM stays conservative (2 passes)");
        check_pixels(&rt_tex, 0, 255, "Case 3a: NVN_RB_GMEM pixels exact");
    }
    {
        uint64_t passes = replay_after_barrier(&red_pg, &pool_pg, &rt_tex, &ub, NULL, NULL, NULL);
        CHECK(passes == 2u, "Case 3b: sh->rf.pool=1 stays conservative (2 passes)");
        check_pixels(&rt_tex, 0, 255, "Case 3b: sh->rf.pool=1 pixels exact");
    }

    // Case 4: TEXA disjoint vs colliding -> continues vs splits
    {
        p_bind_tex1 t0 = {.stage = 1, .slot = 0, .h = 702};
        p_bind_tex1 t1 = {.stage = 1, .slot = 1, .h = 702};
        uint64_t passes = replay_after_barrier(&red_pg, &texa_pg, &rt_tex, NULL, NULL, &t0, &t1);
        CHECK(passes == expected_cont, rt_texu_on() ? "Case 4a: disjoint TEXA continues (1 pass)" : "Case 5c: DM_NVN_RT_TEXU=0 splits disjoint TEXA (2 passes)");
        check_pixels(&rt_tex, 0, 255, "Case 4a: disjoint TEXA pixels exact");
    }
    {
        p_bind_tex1 t0 = {.stage = 1, .slot = 0, .h = 702};
        p_bind_tex1 t1 = {.stage = 1, .slot = 1, .h = 701};
        uint64_t passes = replay_after_barrier(&red_pg, &texa_pg, &rt_tex, NULL, NULL, &t0, &t1);
        CHECK(passes == 2u, "Case 4b: colliding TEXA splits (2 passes)");
        check_pixels(&rt_tex, 0, 255, "Case 4b: colliding TEXA pixels exact");
    }

    // Case 4b: non-bindless SBUFP (rf.bindless == 0) disjoint vs colliding -> continues vs splits
    {
        p_bind_buf sb = {.stage = 1, .index = 0, .addr = (uint64_t)(uintptr_t)pool_buf, .size = 64};
        uint64_t passes = replay_after_barrier(&red_pg, &nb_sbufp_pg, &rt_tex, NULL, &sb, NULL, NULL);
        CHECK(passes == expected_cont, rt_texu_on() ? "Case 4c: non-bindless disjoint SBUFP continues (1 pass)" : "Case 5d: DM_NVN_RT_TEXU=0 splits non-bindless SBUFP (2 passes)");
        check_pixels(&rt_tex, 0, 255, "Case 4c: non-bindless disjoint SBUFP pixels exact");
    }
    {
        p_bind_buf sb = {.stage = 1, .index = 0, .addr = (uint64_t)(uintptr_t)pool_rt, .size = 64};
        uint64_t passes = replay_after_barrier(&red_pg, &nb_sbufp_pg, &rt_tex, NULL, &sb, NULL, NULL);
        CHECK(passes == 2u, "Case 4d: non-bindless overlapping SBUFP splits (2 passes)");
        check_pixels(&rt_tex, 0, 255, "Case 4d: non-bindless overlapping SBUFP pixels exact");
    }

    test_direct_guards(&rt_tex, &green_tex, pool_rt, pool_buf, pool_ubo);

    mtl_tex_release(&rt_tex);
    mtl_tex_release(&green_tex);
    mtl_pool_del(pool_rt); free(pool_rt);
    mtl_pool_del(pool_other); free(pool_other);
    mtl_pool_del(pool_buf); free(pool_buf);
    mtl_pool_del(pool_ubo); free(pool_ubo);

    printf("rt_continue_texu (DM_NVN_RT_TEXU=%d): %d checks, %d failed\n", rt_texu_on(), checks, failed);
    return failed != 0;
} }
