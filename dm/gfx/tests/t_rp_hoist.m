// Direct-execution ping-pong render-pass hoisting (DM_NVN_RP_HOIST):
// (a) 2-way M -> S -> M with and without initial clear on M (pixel-exact, 3 -> 2 passes)
// (b) 3-way S1 -> G(color+depth) -> S2 x2 collapsing 6 -> 3 passes (pixel-exact color+depth)
// (c) Target pass's own draw 0 failing hazard (P_1 reads M or rast_discard=1): clean rollback, 0 merges
// (d) Early-returning draws (zero-count / empty scissor) in M and S: g_rph_run never sticks
// (e) Repeated OP_CALL to the same sub-list: step-indexed cursor handles both calls cleanly
// (f) OP_END at end of command list: never crosses into g_rest[]
// (g) Cross-bucket read hazard (RAW + WAR) and mid-run clear rejection
// (h) 0-merge ping-pong O(1) latch and 32-frame cooldown verification
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

typedef struct { uint8_t p[16384]; size_t n; } chain;
static void emit(chain *c, unsigned op, const void *a, size_t n) {
    size_t size = (8 + n + 7) & ~7ull;
    if (c->n + size > sizeof c->p) abort();
    op_hdr h = {op, (uint32_t)size};
    memcpy(c->p + c->n, &h, 8);
    if (n) memcpy(c->p + c->n + 8, a, n);
    c->n += size;
}
static void *alloc_pool(size_t bytes) {
    void *mem = NULL;
    if (posix_memalign(&mem, (size_t)getpagesize(), bytes)) abort();
    memset(mem, 0, bytes);
    mtl_pool_add(mem, bytes);
    return mem;
}
static tex_t make_tex(uint64_t serial, void *mem, uint32_t fmt) {
    tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .serial = serial, .mem = mem, .off = (int64_t)serial << 20};
    t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = fmt, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&t.d, &t.L);
    return t;
}
static void set_rt1(chain *c, tex_t *col, tex_t *dep) {
    p_set_rt rt = {.n = col ? 1 : 0};
    rt.color[0] = col;
    rt.depth = dep;
    emit(c, OP_SET_RT, &rt, sizeof rt);
}
static void clear_col(chain *c, float r, float g, float b, float a) {
    p_clear_color cc = {.index = 0, .mask = 0xf, .rgba = {r, g, b, a}};
    emit(c, OP_CLEAR_COLOR, &cc, sizeof cc);
}
static void clear_dep(chain *c, float d) {
    p_clear_ds cd = {.depth = d, .depth_mask = 1};
    emit(c, OP_CLEAR_DS, &cd, sizeof cd);
}
static void set_scissor(chain *c, int x, int y, int w, int h) {
    p_scissor sc = {.x = x, .y = y, .w = w, .h = h};
    emit(c, OP_SCISSOR, &sc, sizeof sc);
}
static void set_prog(chain *c, const prog_t *pg) {
    p_bind_program bp = {.prog = pg, .stages = 3};
    emit(c, OP_BIND_PROGRAM, &bp, sizeof bp);
}
static void draw_tri(chain *c, int count) {
    p_draw d = {.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .count = count, .instances = 1};
    emit(c, OP_DRAW, &d, sizeof d);
}
static void set_depth_state(chain *c, int test, int write, int func) {
    p_bind_state st = {.kind = 5};
    ds_st ds = {.dt = (uint8_t)test, .dw = (uint8_t)write, .df = (uint8_t)func};
    memcpy(st.bytes, &ds, sizeof ds);
    emit(c, OP_BIND_STATE, &st, sizeof st);
}
static void run_chain(chain *c, const uint64_t *rest, int nrest) {
    emit(c, OP_END, NULL, 0);
    state_reset();
    memset(&R, 0, sizeof R);
    mtl_sub_begin();
    mtl_exec_rest(rest, nrest);
    mtl_exec(c->p);
    mtl_exec_rest(NULL, 0);
    mtl_sub_commit();
    mtl_drain();
    CHECK(!mtl_last_commit_error(), "submission has no GPU error");
    CHECK(!g_rph_run.active && !g_rph_hoisting, "rph state clean after submit");
}
static void read_rgba(tex_t *t, uint8_t out[8][8][4]) {
    id<MTLTexture> mt = tex_mtl(t);
    id<MTLBuffer> b = [g_dev newBufferWithLength:2048 options:MTLResourceStorageModeShared];
    CHECK(mt && b, "readback resources allocate");
    if (!mt || !b) { memset(out, 0, 8 * 8 * 4); return; }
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
    for (int y = 0; y < 8; y++) memcpy(out[y], (const uint8_t *)b.contents + y * 256, 32);
}
static void check_rect(const uint8_t px[8][8][4], int x0, int y0, int x1, int y1,
                       int r, int g, int b, const char *label) {
    int ok = 1;
    for (int y = y0; y < y1; y++)
        for (int x = x0; x < x1; x++)
            ok &= px[y][x][0] == r && px[y][x][1] == g && px[y][x][2] == b && px[y][x][3] == 255;
    CHECK(ok, label);
}

static NvProg *make_prog(id<MTLLibrary> lib, NvShader *vs, NSString *fs_name, uint64_t serial, int reads_tex0) {
    static NvProg *cache[32];
    static int ncache;
    NvProg *pr = [NvProg new];
    NvShader *fs = [NvShader new];
    fs->fn = [lib newFunctionWithName:fs_name];
    fs->stage = 1;
    fs->rf.color_known = 1;
    fs->rf.color_mask = 1;
    if (reads_tex0) {
        fs->ae = [fs->fn newArgumentEncoderWithBufferIndex:0];
        fs->arg_len = fs->ae.encodedLength;
        fs->rf.nb = 1;
        fs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = 0, .aid = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    }
    pr->sh[0] = vs;
    pr->sh[1] = fs;
    serial_put(serial, pr);
    if (ncache < 32) cache[ncache++] = pr;
    return pr;
}

int main(void) { @autoreleasepool {
    alarm(60);
    setvbuf(stdout, NULL, _IONBF, 0);
    mtl_init();

    NSError *error = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
         "float4 pos_z(uint i, float z) { float2 p[3]={float2(-1,-1),float2(3,-1),float2(-1,3)}; return float4(p[i],z,1); }\n"
         "vertex float4 v0(uint i [[vertex_id]]) { return pos_z(i, 0.25); }\n"
         "vertex float4 v_far(uint i [[vertex_id]]) { return pos_z(i, 0.75); }\n"
         "fragment float4 red()   { return float4(1,0,0,1); }\n"
         "fragment float4 green() { return float4(0,1,0,1); }\n"
         "fragment float4 blue()  { return float4(0,0,1,1); }\n"
         "fragment float4 yellow(){ return float4(1,1,0,1); }\n"
         "struct Tex0 { texture2d<float,access::read> t [[id(0)]]; };\n"
         "fragment float4 sample_t0(float4 p [[position]], constant Tex0 &a [[buffer(0)]]) {\n"
         "    float4 c = a.t.read(uint2(p.xy));\n"
         "    return float4(c.b, c.r, c.g, 1.0);\n"
         "}\n" options:nil error:&error];
    if (!lib) { fprintf(stderr, "%s\n", error.localizedDescription.UTF8String); return 2; }

    static NvShader *vs0, *vs_far;
    vs0 = [NvShader new]; vs0->fn = [lib newFunctionWithName:@"v0"]; vs0->stage = 0;
    vs_far = [NvShader new]; vs_far->fn = [lib newFunctionWithName:@"v_far"]; vs_far->stage = 0;

    prog_t p_red = {.serial = 992001}, p_green = {.serial = 992002}, p_blue = {.serial = 992003};
    prog_t p_yellow = {.serial = 992004}, p_sample = {.serial = 992005}, p_blue_far = {.serial = 992006};
    make_prog(lib, vs0, @"red", p_red.serial, 0);
    make_prog(lib, vs0, @"green", p_green.serial, 0);
    make_prog(lib, vs0, @"blue", p_blue.serial, 0);
    make_prog(lib, vs0, @"yellow", p_yellow.serial, 0);
    make_prog(lib, vs0, @"sample_t0", p_sample.serial, 1);
    make_prog(lib, vs_far, @"blue", p_blue_far.serial, 0);

    size_t page = (size_t)getpagesize();
    tex_t M  = make_tex(992101, alloc_pool(page), NVN_FORMAT_RGBA8);
    tex_t S1 = make_tex(992102, alloc_pool(page), NVN_FORMAT_RGBA8);
    tex_t S2 = make_tex(992103, alloc_pool(page), NVN_FORMAT_RGBA8);
    tex_t G  = make_tex(992104, alloc_pool(page), NVN_FORMAT_RGBA8);
    tex_t D  = make_tex(992105, alloc_pool(page), NVN_FORMAT_DEPTH32F);
    mtl_reg_tex(711, &M, NULL);
    mtl_reg_tex(712, &S1, NULL);

    int expect_hoist = rph_on() && rtc_on();
    atomic_store(&g_cur_frame, 0);   // warmup frame: always scans

    // (a) 2-way M -> S1 -> M with and without initial clear on M
    for (int with_clear = 0; with_clear <= 1; with_clear++) {
        // Seed M = blue, S1 = black
        chain seed = {0};
        set_rt1(&seed, &M, NULL); clear_col(&seed, 0, 0, 1, 1); set_prog(&seed, &p_blue); set_scissor(&seed, 0, 0, 1, 1); draw_tri(&seed, 3);
        set_rt1(&seed, &S1, NULL); clear_col(&seed, 0, 0, 0, 1); set_prog(&seed, &p_blue); set_scissor(&seed, 0, 0, 1, 1); draw_tri(&seed, 3);
        run_chain(&seed, NULL, 0);

        chain c = {0};
        set_rt1(&c, &M, NULL);
        if (with_clear) { set_scissor(&c, 0, 0, 8, 8); clear_col(&c, 0, 0, 0, 1); }
        set_prog(&c, &p_red); set_scissor(&c, 0, 0, 4, 8); draw_tri(&c, 3);
        set_rt1(&c, &S1, NULL);
        set_prog(&c, &p_green); set_scissor(&c, 0, 0, 8, 8); draw_tri(&c, 3);
        set_rt1(&c, &M, NULL);
        set_prog(&c, &p_yellow); set_scissor(&c, 4, 0, 4, 8); draw_tri(&c, 3);

        uint64_t p0 = g_stat_pass;
        run_chain(&c, NULL, 0);
        uint64_t dp = g_stat_pass - p0;
        CHECK(dp == (uint64_t)(expect_hoist ? 2 : 3), with_clear ? "(a) 2-way with clear pass count" : "(a) 2-way no clear pass count");

        uint8_t pxM[8][8][4], pxS[8][8][4];
        read_rgba(&M, pxM); read_rgba(&S1, pxS);
        check_rect(pxM, 0, 0, 4, 8, 255, 0, 0, "(a) M left half red");
        check_rect(pxM, 4, 0, 8, 8, 255, 255, 0, "(a) M right half yellow");
        check_rect(pxS, 0, 0, 8, 8, 0, 255, 0, "(a) S1 green");
    }

    // (b) 3-way S1 -> G(color+depth) -> S2 x2 collapsing 6 -> 3 passes (depth-tested)
    {
        chain c = {0};
        // Round 1: S1 left red, G(c+d) clear depth=1.0 + draw near(0.25) green, S2 left blue
        set_rt1(&c, &S1, NULL); set_scissor(&c, 0, 0, 8, 8); clear_col(&c, 0, 0, 0, 1);
        set_prog(&c, &p_red); set_scissor(&c, 0, 0, 4, 8); draw_tri(&c, 3);

        set_rt1(&c, &G, &D); set_scissor(&c, 0, 0, 8, 8); clear_col(&c, 0, 0, 0, 1); clear_dep(&c, 1.0f);
        set_depth_state(&c, 1, 1, NVN_DEPTH_FUNC_LESS);
        set_prog(&c, &p_green); set_scissor(&c, 0, 0, 8, 8); draw_tri(&c, 3);   // z=0.25 wins, writes depth=0.25

        set_rt1(&c, &S2, NULL); set_scissor(&c, 0, 0, 8, 8); clear_col(&c, 0, 0, 0, 1);
        set_prog(&c, &p_blue); set_scissor(&c, 0, 0, 4, 8); draw_tri(&c, 3);

        // Round 2: S1 right yellow, G(c+d) draw far(0.75) blue (must FAIL depth test!), S2 right red
        set_rt1(&c, &S1, NULL);
        set_prog(&c, &p_yellow); set_scissor(&c, 4, 0, 4, 8); draw_tri(&c, 3);

        set_rt1(&c, &G, &D);
        set_depth_state(&c, 1, 1, NVN_DEPTH_FUNC_LESS);
        set_prog(&c, &p_blue_far); set_scissor(&c, 0, 0, 8, 8); draw_tri(&c, 3);   // z=0.75 rejected by z=0.25

        set_rt1(&c, &S2, NULL);
        set_prog(&c, &p_red); set_scissor(&c, 4, 0, 4, 8); draw_tri(&c, 3);

        uint64_t p0 = g_stat_pass;
        run_chain(&c, NULL, 0);
        uint64_t dp = g_stat_pass - p0;
        CHECK(dp == (uint64_t)(expect_hoist ? 3 : 6), "(b) 3-way x2 collapses 6 -> 3 passes");

        uint8_t pxS1[8][8][4], pxG[8][8][4], pxS2[8][8][4];
        read_rgba(&S1, pxS1); read_rgba(&G, pxG); read_rgba(&S2, pxS2);
        check_rect(pxS1, 0, 0, 4, 8, 255, 0, 0, "(b) S1 left red");
        check_rect(pxS1, 4, 0, 8, 8, 255, 255, 0, "(b) S1 right yellow");
        check_rect(pxG,  0, 0, 8, 8, 0, 255, 0, "(b) G kept near green via depth test");
        check_rect(pxS2, 0, 0, 4, 8, 0, 0, 255, "(b) S2 left blue");
        check_rect(pxS2, 4, 0, 8, 8, 255, 0, 0, "(b) S2 right red");
    }

    // (c1) Target pass P_1 draw 0 reads M -> clean rollback, 0 merges, pixel-exact
    {
        chain c = {0};
        set_rt1(&c, &M, NULL); set_scissor(&c, 0, 0, 8, 8); clear_col(&c, 0, 0, 0, 1);
        set_prog(&c, &p_red); draw_tri(&c, 3);
        set_rt1(&c, &S1, NULL); set_prog(&c, &p_green); draw_tri(&c, 3);
        set_rt1(&c, &M, NULL);
        p_bind_tex1 bt = {.stage = 1, .slot = 0, .h = 711};   // M
        emit(&c, OP_BIND_TEX1, &bt, sizeof bt);
        set_prog(&c, &p_sample); draw_tri(&c, 3);   // reads M (red -> green via swizzle)

        uint64_t m0 = g_rph_merges, p0 = g_stat_pass;
        run_chain(&c, NULL, 0);
        CHECK(g_rph_merges == m0 && (g_stat_pass - p0) == 3, "(c1) P_1 self-read rolls back cleanly (0 merges, 3 passes)");
        uint8_t pxM[8][8][4]; read_rgba(&M, pxM);
        check_rect(pxM, 0, 0, 8, 8, 0, 255, 0, "(c1) M sampled red -> green");
    }

    // (c2) Target pass P_1 draw 0 has rast_discard=1 -> clean rollback, 0 merges
    {
        chain c = {0};
        set_rt1(&c, &M, NULL); set_scissor(&c, 0, 0, 8, 8); clear_col(&c, 0, 0, 0, 1);
        set_prog(&c, &p_red); draw_tri(&c, 3);
        set_rt1(&c, &S1, NULL); set_prog(&c, &p_green); draw_tri(&c, 3);
        set_rt1(&c, &M, NULL);
        p_rast_discard rd = {.on = 1};
        emit(&c, OP_RAST_DISCARD, &rd, sizeof rd);
        set_prog(&c, &p_yellow); draw_tri(&c, 3);

        uint64_t m0 = g_rph_merges;
        run_chain(&c, NULL, 0);
        CHECK(g_rph_merges == m0, "(c2) P_1 rast_discard=1 rolls back cleanly (0 merges)");
    }

    // (d) Early-returning draws (zero-count / empty scissor) in M and S
    {
        chain c = {0};
        set_rt1(&c, &M, NULL); set_scissor(&c, 0, 0, 8, 8); clear_col(&c, 0, 0, 0, 1);
        set_prog(&c, &p_red); set_scissor(&c, 0, 0, 0, 0); draw_tri(&c, 3);   // empty scissor in P_0
        set_rt1(&c, &S1, NULL);
        set_prog(&c, &p_green); set_scissor(&c, 0, 0, 8, 8); draw_tri(&c, 0);   // zero-count in S1
        set_prog(&c, &p_green); draw_tri(&c, 3);
        set_rt1(&c, &M, NULL);
        set_prog(&c, &p_yellow); set_scissor(&c, 0, 0, 8, 8); draw_tri(&c, 3);

        run_chain(&c, NULL, 0);
        uint8_t pxM[8][8][4], pxS[8][8][4];
        read_rgba(&M, pxM); read_rgba(&S1, pxS);
        check_rect(pxM, 0, 0, 8, 8, 255, 255, 0, "(d) M yellow after empty-scissor P_0");
        check_rect(pxS, 0, 0, 8, 8, 0, 255, 0, "(d) S1 green after zero-count draw");
    }

    // (e) Repeated OP_CALL to the same sub-list
    {
        chain sub = {0};
        set_rt1(&sub, &S1, NULL); set_scissor(&sub, 0, 0, 8, 8); set_prog(&sub, &p_green); draw_tri(&sub, 3);
        set_rt1(&sub, &M, NULL);  set_scissor(&sub, 4, 0, 4, 8); set_prog(&sub, &p_yellow); draw_tri(&sub, 3);
        emit(&sub, OP_END, NULL, 0);

        chain c = {0};
        set_rt1(&c, &M, NULL); set_scissor(&c, 0, 0, 8, 8); clear_col(&c, 0, 0, 0, 1);
        set_prog(&c, &p_red); set_scissor(&c, 0, 0, 4, 8); draw_tri(&c, 3);
        uint64_t sub_addr = (uint64_t)(uintptr_t)sub.p;
        emit(&c, OP_CALL, &sub_addr, 8);
        emit(&c, OP_CALL, &sub_addr, 8);

        uint64_t m0 = g_rph_merges, p0 = g_stat_pass;
        run_chain(&c, NULL, 0);
        uint64_t dp = g_stat_pass - p0;
        CHECK(!expect_hoist || (g_rph_merges > m0 && dp == 2), "(e) repeated OP_CALL merges cleanly into 2 passes");
        uint8_t pxM[8][8][4], pxS[8][8][4];
        read_rgba(&M, pxM); read_rgba(&S1, pxS);
        check_rect(pxM, 0, 0, 4, 8, 255, 0, 0, "(e) M left red");
        check_rect(pxM, 4, 0, 8, 8, 255, 255, 0, "(e) M right yellow");
        check_rect(pxS, 0, 0, 8, 8, 0, 255, 0, "(e) S1 green");
    }

    // (f) OP_END stops cleanly, never crosses into g_rest[]
    {
        chain list2 = {0};
        set_rt1(&list2, &M, NULL); set_scissor(&list2, 4, 0, 4, 8); set_prog(&list2, &p_yellow); draw_tri(&list2, 3);
        emit(&list2, OP_END, NULL, 0);

        chain list1 = {0};
        set_rt1(&list1, &M, NULL); set_scissor(&list1, 0, 0, 8, 8); clear_col(&list1, 0, 0, 0, 1);
        set_prog(&list1, &p_red); set_scissor(&list1, 0, 0, 4, 8); draw_tri(&list1, 3);
        set_rt1(&list1, &S1, NULL); set_scissor(&list1, 0, 0, 8, 8); set_prog(&list1, &p_green); draw_tri(&list1, 3);

        uint64_t rest[1] = {(uint64_t)(uintptr_t)list2.p};
        uint64_t m0 = g_rph_merges;
        run_chain(&list1, rest, 1);
        CHECK(g_rph_merges == m0, "(f) OP_END stops cleanly and never crosses into g_rest[]");
    }

    // (g1) Cross-bucket RAW hazard (S1 reads M) + (g2) WAR hazard (P_0(M) reads S1) + (g3) mid-run clear on M
    {
        // RAW: M writes red, S1 reads M, M draws yellow
        chain c = {0};
        set_rt1(&c, &M, NULL); set_scissor(&c, 0, 0, 8, 8); clear_col(&c, 0, 0, 0, 1);
        set_prog(&c, &p_red); draw_tri(&c, 3);
        set_rt1(&c, &S1, NULL);
        p_bind_tex1 btM = {.stage = 1, .slot = 0, .h = 711};
        emit(&c, OP_BIND_TEX1, &btM, sizeof btM);
        set_prog(&c, &p_sample); draw_tri(&c, 3);
        set_rt1(&c, &M, NULL); set_prog(&c, &p_yellow); draw_tri(&c, 3);
        uint64_t m0 = g_rph_merges;
        run_chain(&c, NULL, 0);
        CHECK(g_rph_merges == m0, "(g1) RAW cross-bucket read rejected");

        // WAR: P_0(M) reads S1 (seeded red), then S1 overwritten with blue, then P_1(M) draws right half
        chain seed = {0};
        set_rt1(&seed, &S1, NULL); set_scissor(&seed, 0, 0, 8, 8); set_prog(&seed, &p_red); draw_tri(&seed, 3);
        run_chain(&seed, NULL, 0);

        chain c2 = {0};
        set_rt1(&c2, &M, NULL); set_scissor(&c2, 0, 0, 8, 8);
        p_bind_tex1 btS1 = {.stage = 1, .slot = 0, .h = 712};
        emit(&c2, OP_BIND_TEX1, &btS1, sizeof btS1);
        set_prog(&c2, &p_sample); draw_tri(&c2, 3);   // must read OLD S1 (red -> green)
        set_rt1(&c2, &S1, NULL); set_prog(&c2, &p_blue); draw_tri(&c2, 3);
        set_rt1(&c2, &M, NULL); set_prog(&c2, &p_yellow); set_scissor(&c2, 4, 0, 4, 8); draw_tri(&c2, 3);
        m0 = g_rph_merges;
        run_chain(&c2, NULL, 0);
        CHECK(g_rph_merges == m0, "(g2) WAR cross-bucket hazard rejected");
        uint8_t pxM[8][8][4]; read_rgba(&M, pxM);
        check_rect(pxM, 0, 0, 4, 8, 0, 255, 0, "(g2) M left read OLD S1 (red -> green)");

        // Mid-run clear on M in P_1
        chain c3 = {0};
        set_rt1(&c3, &M, NULL); set_scissor(&c3, 0, 0, 8, 8); set_prog(&c3, &p_red); draw_tri(&c3, 3);
        set_rt1(&c3, &S1, NULL); set_prog(&c3, &p_green); draw_tri(&c3, 3);
        set_rt1(&c3, &M, NULL); clear_col(&c3, 0, 0, 1, 1); set_prog(&c3, &p_yellow); set_scissor(&c3, 4, 0, 4, 8); draw_tri(&c3, 3);
        m0 = g_rph_merges;
        run_chain(&c3, NULL, 0);
        CHECK(g_rph_merges == m0, "(g3) mid-run clear on M rejected");
        read_rgba(&M, pxM);
        check_rect(pxM, 0, 0, 4, 8, 0, 0, 255, "(g3) M left cleared to blue");

        // P0-2: VBUF WAR hazard (P_0 binds vbuf aliasing S1's pool, then S1 is written) -> rejected
        chain c4 = {0};
        p_bind_vbuf1 vb = {.index = 0, .size = 64, .addr = (uint64_t)(uintptr_t)S1.mem};
        set_rt1(&c4, &M, NULL); set_scissor(&c4, 0, 0, 8, 8); emit(&c4, OP_BIND_VBUF1, &vb, sizeof vb);
        set_prog(&c4, &p_red); draw_tri(&c4, 3);
        set_rt1(&c4, &S1, NULL); set_prog(&c4, &p_green); draw_tri(&c4, 3);
        set_rt1(&c4, &M, NULL); set_prog(&c4, &p_yellow); draw_tri(&c4, 3);
        m0 = g_rph_merges;
        run_chain(&c4, NULL, 0);
        CHECK(g_rph_merges == m0, "(g4) VBUF WAR hazard aliasing S1 rejected");

        // P0-2: Unresolved non-zero texture handle -> rejected
        chain c5 = {0};
        set_rt1(&c5, &M, NULL); set_scissor(&c5, 0, 0, 8, 8);
        p_bind_tex1 btBad = {.stage = 1, .slot = 0, .h = 1ull << 20};
        emit(&c5, OP_BIND_TEX1, &btBad, sizeof btBad);
        set_prog(&c5, &p_sample); draw_tri(&c5, 3);
        set_rt1(&c5, &S1, NULL); set_prog(&c5, &p_green); draw_tri(&c5, 3);
        set_rt1(&c5, &M, NULL); set_prog(&c5, &p_yellow); draw_tri(&c5, 3);
        m0 = g_rph_merges;
        run_chain(&c5, NULL, 0);
        CHECK(g_rph_merges == m0, "(g5) unresolved non-zero texture handle rejected");

        // P1-1: Clear-only side pass followed by second clear on same bucket -> P3 downgrades to P1 (no S1 merge across 2nd clear)
        chain c6 = {0};
        set_rt1(&c6, &M, NULL); set_scissor(&c6, 0, 0, 8, 8); set_prog(&c6, &p_red); draw_tri(&c6, 3);
        set_rt1(&c6, &S1, NULL); clear_col(&c6, 0, 1, 0, 1);
        set_rt1(&c6, &M, NULL); set_prog(&c6, &p_yellow); draw_tri(&c6, 3);
        set_rt1(&c6, &S1, NULL); clear_col(&c6, 0, 0, 1, 1); set_prog(&c6, &p_blue); draw_tri(&c6, 3);
        set_rt1(&c6, &M, NULL); set_prog(&c6, &p_red); draw_tri(&c6, 3);
        run_chain(&c6, NULL, 0);
        uint8_t pxS1c[8][8][4]; read_rgba(&S1, pxS1c);
        check_rect(pxS1c, 0, 0, 8, 8, 0, 0, 255, "(g6) S1 keeps 2nd clear + blue draw pixel-exact");

        // (i) OoT shadow-map pattern: M -> empty -> S1 -> empty -> M(reads S1) -> S2 -> M -> S3 -> M -> S4 -> M
        // 4 distinct side targets (> nb=4!) + M reading already-written S1 + empty OP_SET_RT unbinds -> collapses 9 -> 5 passes!
        tex_t S3 = make_tex(992106, alloc_pool(page), NVN_FORMAT_RGBA8);
        tex_t S4 = make_tex(992107, alloc_pool(page), NVN_FORMAT_RGBA8);
        chain c7 = {0};
        p_set_rt empty_rt = {.n = 0};
        set_rt1(&c7, &M, NULL); set_scissor(&c7, 0, 0, 8, 8); clear_col(&c7, 0, 0, 0, 1);
        set_prog(&c7, &p_red); set_scissor(&c7, 0, 0, 2, 8); draw_tri(&c7, 3);
        emit(&c7, OP_SET_RT, &empty_rt, sizeof empty_rt);
        set_rt1(&c7, &S1, NULL); set_scissor(&c7, 0, 0, 8, 8); clear_col(&c7, 0, 0, 0, 1); set_prog(&c7, &p_red); draw_tri(&c7, 3);
        emit(&c7, OP_SET_RT, &empty_rt, sizeof empty_rt);
        set_rt1(&c7, &M, NULL);
        p_bind_tex1 btS1b = {.stage = 1, .slot = 0, .h = 712};
        emit(&c7, OP_BIND_TEX1, &btS1b, sizeof btS1b);
        set_prog(&c7, &p_sample); set_scissor(&c7, 2, 0, 2, 8); draw_tri(&c7, 3);   // reads S1 (red -> green)
        set_rt1(&c7, &S2, NULL); set_scissor(&c7, 0, 0, 8, 8); set_prog(&c7, &p_green); draw_tri(&c7, 3);
        set_rt1(&c7, &M, NULL); set_prog(&c7, &p_blue); set_scissor(&c7, 4, 0, 2, 8); draw_tri(&c7, 3);
        set_rt1(&c7, &S3, NULL); set_scissor(&c7, 0, 0, 8, 8); set_prog(&c7, &p_yellow); draw_tri(&c7, 3);
        set_rt1(&c7, &M, NULL); set_prog(&c7, &p_yellow); set_scissor(&c7, 6, 0, 2, 8); draw_tri(&c7, 3);
        set_rt1(&c7, &S4, NULL); set_scissor(&c7, 0, 0, 8, 8); set_prog(&c7, &p_blue); draw_tri(&c7, 3);
        set_rt1(&c7, &M, NULL); set_prog(&c7, &p_yellow); set_scissor(&c7, 6, 0, 2, 8); draw_tri(&c7, 3);

        uint64_t p0_i = g_stat_pass;
        run_chain(&c7, NULL, 0);
        CHECK((g_stat_pass - p0_i) == (uint64_t)(expect_hoist ? 5 : 9), "(i) OoT 4-shadow + read-after-write + empty unbind collapses 9 -> 5 passes");
        read_rgba(&M, pxM);
        check_rect(pxM, 0, 0, 2, 8, 255, 0, 0, "(i) M[0..2] red");
        check_rect(pxM, 2, 0, 4, 8, 0, 255, 0, "(i) M[2..4] read hoisted S1 (red -> green)");
        check_rect(pxM, 4, 0, 6, 8, 0, 0, 255, "(i) M[4..6] blue");
        check_rect(pxM, 6, 0, 8, 8, 255, 255, 0, "(i) M[6..8] yellow");
    }

    // (h) 0-merge ping-pong O(1) latch + 32-frame cooldown verification
    if (expect_hoist) {
        memset(g_rph_hot, 0, sizeof g_rph_hot);
        memset(g_rph_hit_frame, 0, sizeof g_rph_hit_frame);
        memset(g_rph_fail, 0, sizeof g_rph_fail);
        memset(g_rph_cool, 0, sizeof g_rph_cool);
        memset(g_rph_ring_ser, 0, sizeof g_rph_ring_ser);
        g_rph_cool_frame = 10;
        atomic_store(&g_cur_frame, 10);

        // Unlatched single-pass M -> 0 scans at frame 10
        chain single = {0};
        set_rt1(&single, &M, NULL); set_scissor(&single, 0, 0, 8, 8); set_prog(&single, &p_red); draw_tri(&single, 3);
        uint64_t s0 = g_rph_scans;
        run_chain(&single, NULL, 0);
        CHECK(g_rph_scans == s0, "(h) unlatched target skips scan in O(1) after warmup");

        // Latched ping-pong that fails hazard (0 merges) twice -> enters 32-frame cooldown
        chain fail_pp = {0};
        set_rt1(&fail_pp, &M, NULL); set_scissor(&fail_pp, 0, 0, 8, 8); set_prog(&fail_pp, &p_red); draw_tri(&fail_pp, 3);
        set_rt1(&fail_pp, &S1, NULL); set_prog(&fail_pp, &p_green); draw_tri(&fail_pp, 3);
        set_rt1(&fail_pp, &M, NULL); p_rast_discard rd = {.on = 1}; emit(&fail_pp, OP_RAST_DISCARD, &rd, sizeof rd); set_prog(&fail_pp, &p_yellow); draw_tri(&fail_pp, 3);

        // Submit 1 (frame 10): M -> S1 -> M latches M at P_1(M) and records 1st failed scan (fail[M]=1)
        run_chain(&fail_pp, NULL, 0);
        CHECK(g_rph_hot[M.serial & 63] == M.serial && g_rph_fail[M.serial & 63] == 1, "(h) ping-pong latched M");

        // Submit 2 (frame 11, after frame-boundary break_gen): P_0(M) fails 2nd scan -> arms 32-frame cooldown
        g_rph_break_gen++;
        s0 = g_rph_scans;
        atomic_store(&g_cur_frame, 11); run_chain(&fail_pp, NULL, 0);
        CHECK(g_rph_scans - s0 == 1 && g_rph_cool[M.serial & 63] == 32, "(h) 2 failed scans arm 32-frame cooldown");

        // During cooldown (frame 20): 0 scans, cooldown decrements 32 -> 23
        g_rph_break_gen++;
        s0 = g_rph_scans;
        atomic_store(&g_cur_frame, 20); run_chain(&fail_pp, NULL, 0);
        CHECK(g_rph_scans == s0 && g_rph_cool[M.serial & 63] == 23, "(h) cooldown suppresses scans and decrements per frame");

        // After cooldown expires (frame 44 refreshes latch & cool hits 0; frame 45 scans again)
        g_rph_break_gen++;
        atomic_store(&g_cur_frame, 44); run_chain(&fail_pp, NULL, 0);
        g_rph_break_gen++;
        s0 = g_rph_scans;
        atomic_store(&g_cur_frame, 45); run_chain(&fail_pp, NULL, 0);
        CHECK(g_rph_scans > s0, "(h) resumes scanning after cooldown expires");
    }

    printf("t_rp_hoist: %d/%d passed (rph_on=%d, runs=%llu, merges=%llu, scans=%llu)\n",
           checks - failed, checks, rph_on(), (unsigned long long)g_rph_runs,
           (unsigned long long)g_rph_merges, (unsigned long long)g_rph_scans);
    return failed ? 1 : 0;
}}
