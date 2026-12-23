// Dead-load elision: MTLLoadActionLoad -> MTLLoadActionDontCare for unread, unwritten attachments (DM_NVN_DEAD_LOAD).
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

static tex_t make_tex(uint64_t serial, int fmt) {
    tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .serial = serial, .off = (int64_t)serial << 20};
    t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = fmt, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1};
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

static void set_chmask(chain *c, uint32_t mask) {
    chmask_st cm = {.mask = mask};
    p_bind_state bind = {.kind = 2};
    memcpy(bind.bytes, &cm, sizeof cm);
    emit(c, OP_BIND_STATE, &bind, sizeof bind);
}

static void set_blend_add(chain *c, int on) {
    color_st cs = {.blend_en = on ? 1u : 0u, .logic_op = NVN_LOGIC_OP_COPY, .alpha_func = NVN_ALPHA_FUNC_ALWAYS};
    p_bind_state b1 = {.kind = 1};
    memcpy(b1.bytes, &cs, sizeof cs);
    emit(c, OP_BIND_STATE, &b1, sizeof b1);
    blend_st bs = {.target = 0, .src_rgb = NVN_BLEND_FUNC_ONE, .dst_rgb = NVN_BLEND_FUNC_ONE,
                   .src_a = NVN_BLEND_FUNC_ONE, .dst_a = NVN_BLEND_FUNC_ZERO,
                   .eq_rgb = NVN_BLEND_EQUATION_ADD, .eq_a = NVN_BLEND_EQUATION_ADD};
    p_bind_state b0 = {.kind = 0};
    memcpy(b0.bytes, &bs, sizeof bs);
    emit(c, OP_BIND_STATE, &b0, sizeof b0);
}

static void set_ds(chain *c, int dt, int dw, int df, int st, int sf, int op, uint32_t ref) {
    ds_st ds = {.dt = dt, .dw = dw, .df = df,
        .st = st, .sf_f = sf, .sf_b = sf,
        .fail_f = op, .zfail_f = op, .zpass_f = op,
        .fail_b = op, .zfail_b = op, .zpass_b = op};
    p_bind_state bind = {.kind = 5};
    memcpy(bind.bytes, &ds, sizeof ds);
    emit(c, OP_BIND_STATE, &bind, sizeof bind);
    if (st) {
        for (int k = 0; k < 3; k++) {
            p_stencil s = {.face = NVN_FACE_FRONT_AND_BACK, .which = k, .value_mask = 255, .mask = 255, .ref = ref};
            emit(c, OP_STENCIL, &s, sizeof s);
        }
    }
}

static void set_scissor(chain *c, int x, int y, int w, int h) {
    p_scissor sc = {.x = x, .y = y, .w = w, .h = h};
    emit(c, OP_SCISSOR, &sc, sizeof sc);
}

static void run_chain(chain *c) {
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

static id<MTLBuffer> read_pixels(tex_t *t, MTLBlitOption option) {
    id<MTLTexture> mt = tex_mtl(t);
    id<MTLBuffer> b = [g_dev newBufferWithLength:2048 options:MTLResourceStorageModeShared];
    CHECK(mt && b, "readback resources allocate");
    if (!mt || !b) return nil;
    id<MTLCommandQueue> q = [g_dev newCommandQueue];
    id<MTLCommandBuffer> cb = [q commandBuffer];
    id<MTLBlitCommandEncoder> en = [cb blitCommandEncoder];
    [en copyFromTexture:mt sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0)
             sourceSize:MTLSizeMake(8, 8, 1) toBuffer:b destinationOffset:0
     destinationBytesPerRow:256 destinationBytesPerImage:2048 options:option];
    [en endEncoding];
    [cb commit];
    [cb waitUntilCompleted];
    CHECK(cb.status == MTLCommandBufferStatusCompleted, "GPU readback completes");
    return cb.status == MTLCommandBufferStatusCompleted ? b : nil;
}

static void check_color_halves(tex_t *t, int lr, int lg, int lb, int rr, int rg, int rb, const char *label) {
    id<MTLBuffer> b = read_pixels(t, MTLBlitOptionNone);
    if (!b) return;
    int ok = 1;
    for (int y = 0; y < 8; y++) {
        for (int x = 0; x < 8; x++) {
            const uint8_t *p = (const uint8_t *)b.contents + y * 256 + x * 4;
            int er = x < 4 ? lr : rr, eg = x < 4 ? lg : rg, eb = x < 4 ? lb : rb;
            ok &= abs((int)p[0] - er) <= 1 && abs((int)p[1] - eg) <= 1 && abs((int)p[2] - eb) <= 1 && p[3] == 255;
        }
    }
    CHECK(ok, label);
}

static void check_depth_halves(tex_t *t, float left, float right, const char *label) {
    id<MTLBuffer> b = read_pixels(t, MTLBlitOptionDepthFromDepthStencil);
    if (!b) return;
    int ok = 1;
    for (int y = 0; y < 8; y++) {
        const float *row = (const float *)((const uint8_t *)b.contents + y * 256);
        for (int x = 0; x < 8; x++) {
            float exp_v = x < 4 ? left : right;
            ok &= fabsf(row[x] - exp_v) < 1e-4f;
        }
    }
    CHECK(ok, label);
}

static void check_stencil_halves(tex_t *t, uint8_t left, uint8_t right, const char *label) {
    id<MTLBuffer> b = read_pixels(t, MTLBlitOptionStencilFromDepthStencil);
    if (!b) return;
    int ok = 1;
    for (int y = 0; y < 8; y++) {
        const uint8_t *row = (const uint8_t *)b.contents + y * 256;
        for (int x = 0; x < 8; x++) {
            uint8_t exp_v = x < 4 ? left : right;
            ok &= row[x] == exp_v;
        }
    }
    CHECK(ok, label);
}

// Static cached synthetic shaders/programs (never freed or reallocated).
static NvShader *s_vs_z25, *s_vs_z50, *s_fs_red, *s_fs_green;
static NvProg *s_pr_z25_red, *s_pr_z50_red, *s_pr_z50_green;
static prog_t s_pg_z25_red   = {.serial = 893001};
static prog_t s_pg_z50_red   = {.serial = 893002};
static prog_t s_pg_z50_green = {.serial = 893003};

static NvShader *make_shader(id<MTLLibrary> lib, NSString *entry, int stage) {
    NvShader *sh = [NvShader new];
    sh->stage = stage;
    sh->fn = [lib newFunctionWithName:entry];
    snprintf(sh->key, sizeof sh->key, "dl-%s", entry.UTF8String);
    if (stage == 1) { sh->rf.color_known = 1; sh->rf.color_mask = 1; }
    return sh;
}

static void init_programs(void) {
    if (s_pr_z25_red) return;
    NSError *error = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "float2 tri(uint i) { float2 p[3]={float2(-1,-1),float2(3,-1),float2(-1,3)}; return p[i]; }\n"
        "vertex float4 v_z25(uint i [[vertex_id]]) { return float4(tri(i), 0.25, 1.0); }\n"
        "vertex float4 v_z50(uint i [[vertex_id]]) { return float4(tri(i), 0.50, 1.0); }\n"
        "fragment float4 fs_red()   { return float4(1, 0, 0, 1); }\n"
        "fragment float4 fs_green() { return float4(0, 1, 0, 1); }\n"
        options:nil error:&error];
    if (!lib) { fprintf(stderr, "%s\n", error.localizedDescription.UTF8String); abort(); }
    s_vs_z25   = make_shader(lib, @"v_z25", 0);
    s_vs_z50   = make_shader(lib, @"v_z50", 0);
    s_fs_red   = make_shader(lib, @"fs_red", 1);
    s_fs_green = make_shader(lib, @"fs_green", 1);

    s_pr_z25_red   = [NvProg new]; s_pr_z25_red->sh[0]   = s_vs_z25; s_pr_z25_red->sh[1]   = s_fs_red;   serial_put(s_pg_z25_red.serial,   s_pr_z25_red);
    s_pr_z50_red   = [NvProg new]; s_pr_z50_red->sh[0]   = s_vs_z50; s_pr_z50_red->sh[1]   = s_fs_red;   serial_put(s_pg_z50_red.serial,   s_pr_z50_red);
    s_pr_z50_green = [NvProg new]; s_pr_z50_green->sh[0] = s_vs_z50; s_pr_z50_green->sh[1] = s_fs_green; serial_put(s_pg_z50_green.serial, s_pr_z50_green);
}

static void seed_rt(tex_t *color, tex_t *ds, float cr, float cg, float cb, float d_left, float d_right, uint32_t st) {
    chain c = {0};
    p_set_rt rt = {.n = 1, .depth = ds}; rt.color[0] = color;
    emit(&c, OP_SET_RT, &rt, sizeof rt);
    p_clear_color cc = {.mask = 15, .rgba = {cr, cg, cb, 1.0f}};
    p_clear_ds cd = {.depth = d_right, .depth_mask = 1, .stencil = st, .stencil_mask = 255};
    emit(&c, OP_CLEAR_COLOR, &cc, sizeof cc);
    emit(&c, OP_CLEAR_DS, &cd, sizeof cd);
    if (fabsf(d_left - d_right) > 1e-4f) {
        set_scissor(&c, 0, 0, 4, 8);
        set_chmask(&c, 0);
        set_ds(&c, 1, 1, NVN_DEPTH_FUNC_ALWAYS, 0, NVN_STENCIL_FUNC_ALWAYS, NVN_STENCIL_OP_KEEP, 0);
        program(&c, &s_pg_z25_red, 3);
        triangle(&c);
    }
    run_chain(&c);
}

int main(void) { @autoreleasepool {
    mtl_init();
    if (!g_dev) { printf("SKIP: no Metal device\n"); return 0; }
    init_programs();

    const int dl_expected = dead_load_on();
    tex_t c0 = make_tex(93001, NVN_FORMAT_RGBA8);
    tex_t ds = make_tex(93002, NVN_FORMAT_DEPTH32F_STENCIL8);
    p_set_rt rt = {.n = 1, .depth = &ds}; rt.color[0] = &c0;
    const uint64_t col_b = 8 * 8 * 4, dep_b = 8 * 8 * 4, st_b = 8 * 8 * 1;

    // (a) SR-exact stencil-only pass: wm=0, blend=0, dt=0, dw=0, st=1 -> c0 & depth loads elided, stencil kept, DRAM intact.
    seed_rt(&c0, &ds, 64.0f / 255.0f, 128.0f / 255.0f, 192.0f / 255.0f, 0.5f, 0.5f, 0x11);
    {
        chain c = {0};
        emit(&c, OP_SET_RT, &rt, sizeof rt);
        set_scissor(&c, 0, 0, 4, 8);
        set_chmask(&c, 0);
        set_blend_add(&c, 0);
        set_ds(&c, 0, 0, NVN_DEPTH_FUNC_ALWAYS, 1, NVN_STENCIL_FUNC_ALWAYS, NVN_STENCIL_OP_REPLACE, 0x5a);
        program(&c, &s_pg_z50_red, 3);
        triangle(&c);
        uint64_t el0 = g_dl_elided, bw0 = g_bw_load;
        run_chain(&c);
        uint64_t d_el = g_dl_elided - el0, d_bw = g_bw_load - bw0;
        if (dl_expected) {
            CHECK(d_el == 1, "(a) SR stencil-only elides c0+depth load");
            CHECK(d_bw == st_b, "(a) SR stencil-only @rt_load_mb counts stencil plane only");
        } else {
            CHECK(d_el == 0, "(a) DEAD_LOAD=0 does not elide");
            CHECK(d_bw == col_b + dep_b + st_b, "(a) DEAD_LOAD=0 loads color+depth+stencil");
        }
        check_stencil_halves(&ds, 0x5a, 0x11, "(a) stencil test/write pixel-exact");
        check_color_halves(&c0, 64, 128, 192, 64, 128, 192, "(a) prior c0 intact in DRAM");
        check_depth_halves(&ds, 0.5f, 0.5f, "(a) prior depth intact in DRAM");
    }

    // (b) Read-only depth (dt=1, dw=0) -> depth load MUST be kept; depth test pixel-exact.
    seed_rt(&c0, &ds, 20.0f / 255.0f, 40.0f / 255.0f, 60.0f / 255.0f, 0.25f, 0.75f, 0x11);
    {
        chain c = {0};
        emit(&c, OP_SET_RT, &rt, sizeof rt);
        set_scissor(&c, 0, 0, 8, 8);
        set_chmask(&c, 0xf);
        set_blend_add(&c, 0);
        set_ds(&c, 1, 0, NVN_DEPTH_FUNC_LESS, 0, NVN_STENCIL_FUNC_ALWAYS, NVN_STENCIL_OP_KEEP, 0);
        program(&c, &s_pg_z50_green, 3);
        triangle(&c);
        uint64_t bw0 = g_bw_load;
        run_chain(&c);
        uint64_t d_bw = g_bw_load - bw0;
        if (dl_expected) {
            CHECK(d_bw == col_b + dep_b, "(b) read-only depth keeps color+depth load, elides unused stencil");
        } else {
            CHECK(d_bw == col_b + dep_b + st_b, "(b) DEAD_LOAD=0 loads all");
        }
        check_color_halves(&c0, 20, 40, 60, 0, 255, 0, "(b) read-only depth test result pixel-exact");
        check_depth_halves(&ds, 0.25f, 0.75f, "(b) read-only depth preserved in DRAM");
        check_stencil_halves(&ds, 0x11, 0x11, "(b) unused stencil preserved in DRAM");
    }

    // (c) Same-target continuation: pass 1 has wm=0, dt=0, st=1; pass 2 continues on same RT with dt=1, wm=0xf.
    seed_rt(&c0, &ds, 64.0f / 255.0f, 128.0f / 255.0f, 192.0f / 255.0f, 0.25f, 0.75f, 0x11);
    {
        chain c = {0};
        emit(&c, OP_SET_RT, &rt, sizeof rt);
        set_scissor(&c, 0, 0, 4, 8);
        set_chmask(&c, 0);
        set_blend_add(&c, 0);
        set_ds(&c, 0, 0, NVN_DEPTH_FUNC_ALWAYS, 1, NVN_STENCIL_FUNC_ALWAYS, NVN_STENCIL_OP_REPLACE, 0x33);
        program(&c, &s_pg_z50_red, 3);
        triangle(&c);
        // Same-target continuation: now read depth and write color
        emit(&c, OP_SET_RT, &rt, sizeof rt);
        set_scissor(&c, 0, 0, 8, 8);
        set_chmask(&c, 0xf);
        set_ds(&c, 1, 0, NVN_DEPTH_FUNC_LESS, 0, NVN_STENCIL_FUNC_ALWAYS, NVN_STENCIL_OP_KEEP, 0);
        program(&c, &s_pg_z50_red, 3);
        triangle(&c);
        uint64_t p0 = g_stat_pass;
        run_chain(&c);
        CHECK(g_stat_pass - p0 == 1, "(c) same-target continuation stays one merged pass");
        check_color_halves(&c0, 64, 128, 192, 255, 0, 0, "(c) continued pass preserves prior c0 on depth-fail half");
        check_depth_halves(&ds, 0.25f, 0.75f, "(c) continued pass preserves depth in DRAM");
        check_stencil_halves(&ds, 0x33, 0x11, "(c) continued pass preserves stencil writes");
    }

    // (d) Written color with blend (wm=0xf, blend=1) -> c0 load MUST be kept, blended output pixel-exact.
    seed_rt(&c0, &ds, 100.0f / 255.0f, 0.0f, 0.0f, 0.5f, 0.5f, 0x11);
    {
        chain c = {0};
        emit(&c, OP_SET_RT, &rt, sizeof rt);
        set_scissor(&c, 0, 0, 8, 8);
        set_chmask(&c, 0xf);
        set_blend_add(&c, 1);
        set_ds(&c, 0, 0, NVN_DEPTH_FUNC_ALWAYS, 0, NVN_STENCIL_FUNC_ALWAYS, NVN_STENCIL_OP_KEEP, 0);
        program(&c, &s_pg_z50_green, 3);
        triangle(&c);
        uint64_t bw0 = g_bw_load;
        run_chain(&c);
        uint64_t d_bw = g_bw_load - bw0;
        if (dl_expected) {
            CHECK(d_bw == col_b, "(d) blended color keeps c0 load, elides unused depth+stencil");
        } else {
            CHECK(d_bw == col_b + dep_b + st_b, "(d) DEAD_LOAD=0 loads all");
        }
        check_color_halves(&c0, 100, 255, 0, 100, 255, 0, "(d) additive blend result pixel-exact");
        check_depth_halves(&ds, 0.5f, 0.5f, "(d) unused depth intact in DRAM");
        check_stencil_halves(&ds, 0x11, 0x11, "(d) unused stencil intact in DRAM");
    }

    printf("%d/%d checks passed (DM_NVN_DEAD_LOAD=%d)\n", checks - failed, checks, dl_expected);
    return failed ? 1 : 0;
} }
