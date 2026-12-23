// [C] <-> [C, D] depth-preattach and depth-drop render pass continuation (DM_NVN_RT_SUB_DEPTH).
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

static void depth_state(chain *c, int dt, int dw, int df) {
    ds_st ds = {.dt = dt, .dw = dw, .df = df,
        .st = 0, .sf_f = NVN_STENCIL_FUNC_ALWAYS, .sf_b = NVN_STENCIL_FUNC_ALWAYS,
        .fail_f = NVN_STENCIL_OP_KEEP, .zfail_f = NVN_STENCIL_OP_KEEP, .zpass_f = NVN_STENCIL_OP_KEEP,
        .fail_b = NVN_STENCIL_OP_KEEP, .zfail_b = NVN_STENCIL_OP_KEEP, .zpass_b = NVN_STENCIL_OP_KEEP};
    p_bind_state bind = {.kind = 5};
    memcpy(bind.bytes, &ds, sizeof ds);
    emit(c, OP_BIND_STATE, &bind, sizeof bind);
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

static uint64_t seeded_replay(const chain *seed, chain *draws) {
    chain init = *seed, warm = *draws;
    run_chain(&init);
    run_chain(&warm);
    init = *seed;
    run_chain(&init);
    uint64_t before = g_stat_pass;
    run_chain(draws);
    return g_stat_pass - before;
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

static void stencil_state(chain *c, int dt, int dw, int df, int st, int sf, int op, uint32_t ref) {
    ds_st ds = {.dt = dt, .dw = dw, .df = df,
        .st = st, .sf_f = sf, .sf_b = sf,
        .fail_f = op, .zfail_f = op, .zpass_f = op,
        .fail_b = op, .zfail_b = op, .zpass_b = op};
    p_bind_state bind = {.kind = 5};
    memcpy(bind.bytes, &ds, sizeof ds);
    emit(c, OP_BIND_STATE, &bind, sizeof bind);
    for (int k = 0; k < 3; k++) {
        p_stencil s = {.face = NVN_FACE_FRONT_AND_BACK, .which = k, .value_mask = 255, .mask = 255, .ref = ref};
        emit(c, OP_STENCIL, &s, sizeof s);
    }
}

// Static cached synthetic shaders/programs (never freed or reallocated).
static NvShader *s_vs_z0, *s_vs_z1, *s_fs_red, *s_fs_green, *s_fs_blue, *s_fs_read_d, *s_fs_pool_green, *s_gs_read_d;
static NvShader *s_fs_sbufp_red, *s_fs_gmem_green;
static NvProg *s_pr_z0_green, *s_pr_z0_blue, *s_pr_z1_red, *s_pr_z1_blue, *s_pr_read_d, *s_pr_pool_green, *s_pr_gs_read_d;
static NvProg *s_pr_sbufp_red, *s_pr_gmem_green;
static prog_t s_pg_z0_green   = {.serial = 892001};
static prog_t s_pg_z0_blue    = {.serial = 892002};
static prog_t s_pg_z1_red     = {.serial = 892003};
static prog_t s_pg_z1_blue    = {.serial = 892004};
static prog_t s_pg_read_d     = {.serial = 892005};
static prog_t s_pg_pool_green = {.serial = 892006};
static prog_t s_pg_gs_read_d  = {.serial = 892007};
static prog_t s_pg_sbufp_red  = {.serial = 892008};
static prog_t s_pg_gmem_green = {.serial = 892009};

static NvShader *make_shader(id<MTLLibrary> lib, NSString *entry, int stage) {
    NvShader *sh = [NvShader new];
    sh->stage = stage;
    sh->fn = [lib newFunctionWithName:entry];
    snprintf(sh->key, sizeof sh->key, "rsd-%s", entry.UTF8String);
    if (stage == 1) { sh->rf.color_known = 1; sh->rf.color_mask = 1; }
    return sh;
}

static void init_programs(void) {
    if (s_pr_z0_green) return;
    NSError *error = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "float2 tri(uint i) { float2 p[3]={float2(-1,-1),float2(3,-1),float2(-1,3)}; return p[i]; }\n"
        "vertex float4 v_z0(uint i [[vertex_id]]) { return float4(tri(i), 0.25, 1.0); }\n"
        "vertex float4 v_z1(uint i [[vertex_id]]) { return float4(tri(i), 0.75, 1.0); }\n"
        "fragment float4 fs_red()   { return float4(1, 0, 0, 1); }\n"
        "fragment float4 fs_green() { return float4(0, 1, 0, 1); }\n"
        "fragment float4 fs_blue()  { return float4(0, 0, 1, 1); }\n"
        "struct D { depth2d<float,access::read> source [[id(0)]]; };\n"
        "fragment float4 fs_read_d(float4 p [[position]], constant D &a [[buffer(0)]]) {\n"
        "    return float4(a.source.read(uint2(p.xy)), 1.0, 0.0, 1.0);\n"
        "}\n"
        "struct SB { const device uint *buf [[id(0)]]; };\n"
        "fragment float4 fs_sbufp_red(constant SB &a [[buffer(0)]]) {\n"
        "    return a.buf[0] ? float4(1, 0, 0, 1) : float4(0, 0, 1, 1);\n"
        "}\n" options:nil error:&error];
    if (!lib) { fprintf(stderr, "%s\n", error.localizedDescription.UTF8String); abort(); }
    s_vs_z0 = make_shader(lib, @"v_z0", 0);
    s_vs_z1 = make_shader(lib, @"v_z1", 0);
    s_fs_red = make_shader(lib, @"fs_red", 1);
    s_fs_green = make_shader(lib, @"fs_green", 1);
    s_fs_blue = make_shader(lib, @"fs_blue", 1);
    s_fs_read_d = make_shader(lib, @"fs_read_d", 1);
    s_fs_read_d->ae = [s_fs_read_d->fn newArgumentEncoderWithBufferIndex:0];
    s_fs_read_d->arg_len = s_fs_read_d->ae.encodedLength;
    s_fs_read_d->rf.nb = 1;
    s_fs_read_d->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = 2, .dtt = MTLTextureType2D, .dpf = NVN_DPF_DEPTH};

    s_fs_pool_green = make_shader(lib, @"fs_green", 1);
    s_fs_pool_green->rf.pool = 1;
    s_gs_read_d = [NvShader new];
    s_gs_read_d->stage = 2;
    snprintf(s_gs_read_d->key, sizeof s_gs_read_d->key, "rsd-gs_read_d");
    s_gs_read_d->rf.nb = 1;
    s_gs_read_d->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = 2, .dtt = MTLTextureType2D, .dpf = NVN_DPF_DEPTH};

    s_fs_sbufp_red = make_shader(lib, @"fs_sbufp_red", 1);
    s_fs_sbufp_red->ae = [s_fs_sbufp_red->fn newArgumentEncoderWithBufferIndex:0];
    s_fs_sbufp_red->arg_len = s_fs_sbufp_red->ae.encodedLength;
    s_fs_sbufp_red->rf.nb = 1;
    s_fs_sbufp_red->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 0, .aid = 0};

    s_fs_gmem_green = make_shader(lib, @"fs_green", 1);
    s_fs_gmem_green->rf.nb = 1;
    s_fs_gmem_green->rf.b[0] = (nvn_rbind){.kind = NVN_RB_GMEM};

    s_pr_z0_green   = [NvProg new]; s_pr_z0_green->sh[0]   = s_vs_z0; s_pr_z0_green->sh[1]   = s_fs_green;      serial_put(s_pg_z0_green.serial,   s_pr_z0_green);
    s_pr_z0_blue    = [NvProg new]; s_pr_z0_blue->sh[0]    = s_vs_z0; s_pr_z0_blue->sh[1]    = s_fs_blue;       serial_put(s_pg_z0_blue.serial,    s_pr_z0_blue);
    s_pr_z1_red     = [NvProg new]; s_pr_z1_red->sh[0]     = s_vs_z1; s_pr_z1_red->sh[1]     = s_fs_red;        serial_put(s_pg_z1_red.serial,     s_pr_z1_red);
    s_pr_z1_blue    = [NvProg new]; s_pr_z1_blue->sh[0]    = s_vs_z1; s_pr_z1_blue->sh[1]    = s_fs_blue;       serial_put(s_pg_z1_blue.serial,    s_pr_z1_blue);
    s_pr_read_d     = [NvProg new]; s_pr_read_d->sh[0]     = s_vs_z0; s_pr_read_d->sh[1]     = s_fs_read_d;     serial_put(s_pg_read_d.serial,     s_pr_read_d);
    s_pr_pool_green = [NvProg new]; s_pr_pool_green->sh[0] = s_vs_z0; s_pr_pool_green->sh[1] = s_fs_pool_green; serial_put(s_pg_pool_green.serial, s_pr_pool_green);
    s_pr_gs_read_d  = [NvProg new]; s_pr_gs_read_d->sh[0]  = s_vs_z1; s_pr_gs_read_d->sh[1]  = s_fs_red; s_pr_gs_read_d->sh[2] = s_gs_read_d; serial_put(s_pg_gs_read_d.serial, s_pr_gs_read_d);
    s_pr_sbufp_red  = [NvProg new]; s_pr_sbufp_red->sh[0]  = s_vs_z1; s_pr_sbufp_red->sh[1]  = s_fs_sbufp_red;  serial_put(s_pg_sbufp_red.serial,  s_pr_sbufp_red);
    s_pr_gmem_green = [NvProg new]; s_pr_gmem_green->sh[0] = s_vs_z0; s_pr_gmem_green->sh[1] = s_fs_gmem_green; serial_put(s_pg_gmem_green.serial, s_pr_gmem_green);
}

static chain make_seed(tex_t *color, tex_t *color2, tex_t *depth) {
    chain seed = {0};
    p_set_rt rt = {.n = 1, .depth = depth}; rt.color[0] = color;
    emit(&seed, OP_SET_RT, &rt, sizeof rt);
    p_clear_color black = {.mask = 15, .rgba = {0, 0, 0, 1}};
    p_clear_ds cd = {.depth = 0.5f, .depth_mask = 1, .stencil = 0, .stencil_mask = 255};
    emit(&seed, OP_CLEAR_COLOR, &black, sizeof black);
    emit(&seed, OP_CLEAR_DS, &cd, sizeof cd);
    if (color2) {
        p_set_rt rt2 = {.n = 1}; rt2.color[0] = color2;
        emit(&seed, OP_SET_RT, &rt2, sizeof rt2);
        emit(&seed, OP_CLEAR_COLOR, &black, sizeof black);
    }
    return seed;
}

int main(void) { @autoreleasepool {
    alarm(60); setvbuf(stdout, NULL, _IONBF, 0);
    mtl_init();
    init_programs();

    tex_t c = make_tex(892101, NVN_FORMAT_RGBA8);
    tex_t c2 = make_tex(892102, NVN_FORMAT_RGBA8);
    tex_t d = make_tex(892103, NVN_FORMAT_DEPTH32F_STENCIL8);
    mtl_reg_tex(701, &d, NULL);
    p_bind_tex1 bind_d = {.stage = 1, .slot = 2, .h = 701};

    p_set_rt rt_c = {.n = 1}; rt_c.color[0] = &c;
    p_set_rt rt_cd = {.n = 1, .depth = &d}; rt_cd.color[0] = &c;
    p_set_rt rt_c2 = {.n = 1}; rt_c2.color[0] = &c2;
    chain seed = make_seed(&c, &c2, &d);

    // Case 1: [C] -> [C, D(load)] depth-preattach merges into 1 pass (=1) vs 2 passes (=0).
    // [C] must ignore depth test and not touch D; [C, D] must apply depth test (dw=0).
    {
        chain ch = {0};
        emit(&ch, OP_SET_RT, &rt_c, sizeof rt_c);
        depth_state(&ch, 1, 1, NVN_DEPTH_FUNC_LESS);
        set_scissor(&ch, 0, 0, 8, 8);
        program(&ch, &s_pg_z1_red, 3);
        triangle(&ch);
        emit(&ch, OP_SET_RT, &rt_cd, sizeof rt_cd);
        // Exercise >35 state/binding ops between OP_SET_RT [C, D] and the first draw (Orbitals pattern).
        for (int k = 0; k < 40; k++) depth_state(&ch, 1, 0, NVN_DEPTH_FUNC_LESS);
        set_scissor(&ch, 0, 0, 4, 8);
        program(&ch, &s_pg_z0_green, 3);
        triangle(&ch);
        set_scissor(&ch, 4, 0, 4, 8);
        program(&ch, &s_pg_z1_blue, 3);
        triangle(&ch);
        uint64_t passes = seeded_replay(&seed, &ch);
        CHECK(passes == (rt_sub_depth_on() && rtc_on() ? 1u : 2u),
              "case 1: [C] -> [C, D(load)] merges when enabled and splits when disabled");
        check_color_halves(&c, 0, 255, 0, 255, 0, 0, "case 1: [C] ignores depth and [C, D] tests against loaded depth");
        check_depth_halves(&d, 0.5f, 0.5f, "case 1: [C] does not touch D and read-only [C, D] preserves D");
    }

    // Case 2: [C, D] -> [C] depth-drop merges into 1 pass (=1) vs 2 passes (=0).
    // [C] must ignore depth test and must not clobber D.
    {
        chain ch = {0};
        emit(&ch, OP_SET_RT, &rt_cd, sizeof rt_cd);
        depth_state(&ch, 1, 1, NVN_DEPTH_FUNC_LESS);
        set_scissor(&ch, 0, 0, 4, 8);
        program(&ch, &s_pg_z0_green, 3);
        triangle(&ch);
        emit(&ch, OP_SET_RT, &rt_c, sizeof rt_c);
        depth_state(&ch, 1, 1, NVN_DEPTH_FUNC_LESS);
        set_scissor(&ch, 4, 0, 4, 8);
        program(&ch, &s_pg_z1_red, 3);
        triangle(&ch);
        uint64_t passes = seeded_replay(&seed, &ch);
        CHECK(passes == (rt_sub_depth_on() && rtc_on() ? 1u : 2u),
              "case 2: [C, D] -> [C] merges when enabled and splits when disabled");
        check_color_halves(&c, 0, 255, 0, 255, 0, 0, "case 2: [C, D] draws green left and [C] draws red right ignoring depth");
        check_depth_halves(&d, 0.25f, 0.5f, "case 2: [C] does not clobber D");
    }

    // Case 3a: hazard refusal in preattach ([C] samples D -> [C, D]) MUST split into 2 passes.
    {
        chain ch = {0};
        emit(&ch, OP_SET_RT, &rt_c, sizeof rt_c);
        emit(&ch, OP_BIND_TEX1, &bind_d, sizeof bind_d);
        set_scissor(&ch, 0, 0, 8, 8);
        program(&ch, &s_pg_read_d, 3);
        triangle(&ch);
        emit(&ch, OP_SET_RT, &rt_cd, sizeof rt_cd);
        depth_state(&ch, 1, 1, NVN_DEPTH_FUNC_LESS);
        set_scissor(&ch, 0, 0, 4, 8);
        program(&ch, &s_pg_z0_blue, 3);
        triangle(&ch);
        uint64_t passes = seeded_replay(&seed, &ch);
        CHECK(passes == 2u, "case 3a: [C] sampling D before [C, D] refuses preattach and splits");
        check_color_halves(&c, 0, 0, 255, 128, 255, 0, "case 3a: pixel-exact color after hazard split");
        check_depth_halves(&d, 0.25f, 0.5f, "case 3a: depth updated cleanly in second pass");
    }

    // Case 3b: hazard refusal in depth-drop ([C, D] -> [C] sampling D) MUST split into 2 passes.
    {
        chain ch = {0};
        emit(&ch, OP_SET_RT, &rt_cd, sizeof rt_cd);
        depth_state(&ch, 1, 1, NVN_DEPTH_FUNC_ALWAYS);
        set_scissor(&ch, 0, 0, 4, 8);
        program(&ch, &s_pg_z0_blue, 3);
        triangle(&ch);
        emit(&ch, OP_SET_RT, &rt_c, sizeof rt_c);
        emit(&ch, OP_BIND_TEX1, &bind_d, sizeof bind_d);
        set_scissor(&ch, 0, 0, 8, 8);
        program(&ch, &s_pg_read_d, 3);
        triangle(&ch);
        uint64_t passes = seeded_replay(&seed, &ch);
        CHECK(passes == 2u, "case 3b: [C] sampling D after [C, D] splits the pass");
        check_color_halves(&c, 64, 255, 0, 128, 255, 0, "case 3b: [C] reads stored depth written by [C, D]");
    }

    // Case 4: depth write in [C, D] after preattach is properly stored and visible to a later pass reading D.
    {
        chain ch = {0};
        emit(&ch, OP_SET_RT, &rt_c, sizeof rt_c);
        depth_state(&ch, 1, 1, NVN_DEPTH_FUNC_LESS);
        set_scissor(&ch, 0, 0, 8, 8);
        program(&ch, &s_pg_z1_red, 3);
        triangle(&ch);
        emit(&ch, OP_SET_RT, &rt_cd, sizeof rt_cd);
        depth_state(&ch, 1, 1, NVN_DEPTH_FUNC_LESS);
        set_scissor(&ch, 0, 0, 4, 8);
        program(&ch, &s_pg_z0_green, 3);
        triangle(&ch);
        emit(&ch, OP_SET_RT, &rt_c2, sizeof rt_c2);
        emit(&ch, OP_BIND_TEX1, &bind_d, sizeof bind_d);
        set_scissor(&ch, 0, 0, 8, 8);
        program(&ch, &s_pg_read_d, 3);
        triangle(&ch);
        uint64_t passes = seeded_replay(&seed, &ch);
        CHECK(passes == (rt_sub_depth_on() && rtc_on() ? 2u : 3u),
              "case 4: [C]+[C, D(dw=1)] merges and stores depth for later pass");
        check_color_halves(&c, 0, 255, 0, 255, 0, 0, "case 4: C has green left and red right");
        check_color_halves(&c2, 64, 255, 0, 128, 255, 0, "case 4: later pass reads stored depth from [C, D]");
        check_depth_halves(&d, 0.25f, 0.5f, "case 4: D stores 0.25 left and preserves 0.5 right");
    }

    // Case 5: depth-clear rejection ([C] -> [C, D] -> OP_CLEAR_DS -> draw) MUST refuse preattach and split.
    {
        chain ch = {0};
        emit(&ch, OP_SET_RT, &rt_c, sizeof rt_c);
        set_scissor(&ch, 0, 0, 8, 8);
        program(&ch, &s_pg_z1_red, 3);
        triangle(&ch);
        emit(&ch, OP_SET_RT, &rt_cd, sizeof rt_cd);
        p_clear_ds cd_clear = {.depth = 0.1f, .depth_mask = 1, .stencil = 0, .stencil_mask = 0};
        emit(&ch, OP_CLEAR_DS, &cd_clear, sizeof cd_clear);
        depth_state(&ch, 1, 0, NVN_DEPTH_FUNC_LESS);
        set_scissor(&ch, 0, 0, 4, 8);
        program(&ch, &s_pg_z0_green, 3);   // z=0.25 fails LESS against cleared 0.1
        triangle(&ch);
        uint64_t pre0 = g_rt_sub_depth_n;
        uint64_t passes = seeded_replay(&seed, &ch);
        CHECK(g_rt_sub_depth_n == pre0, "case 5: [C] -> [C, D] followed by OP_CLEAR_DS refuses preattach");
        CHECK(passes == 2u, "case 5: [C] -> [C, D(clear)] splits into 2 passes");
        check_color_halves(&c, 255, 0, 0, 255, 0, 0, "case 5: [C, D] depth test sees cleared 0.1");
        check_depth_halves(&d, 0.1f, 0.1f, "case 5: D holds cleared 0.1 across the whole target");
    }

    // Case 6: stencil test and writes are suppressed during [C] (both preattach and depth-drop),
    // and active during [C, D].
    {
        chain ch = {0};
        emit(&ch, OP_SET_RT, &rt_c, sizeof rt_c);
        stencil_state(&ch, 0, 0, NVN_DEPTH_FUNC_ALWAYS, 1, NVN_STENCIL_FUNC_NEVER, NVN_STENCIL_OP_REPLACE, 0x55);
        set_scissor(&ch, 0, 0, 8, 8);
        program(&ch, &s_pg_z1_red, 3);
        triangle(&ch);
        emit(&ch, OP_SET_RT, &rt_cd, sizeof rt_cd);
        stencil_state(&ch, 0, 0, NVN_DEPTH_FUNC_ALWAYS, 1, NVN_STENCIL_FUNC_ALWAYS, NVN_STENCIL_OP_REPLACE, 0x33);
        set_scissor(&ch, 0, 0, 4, 8);
        program(&ch, &s_pg_z0_green, 3);
        triangle(&ch);
        emit(&ch, OP_SET_RT, &rt_c, sizeof rt_c);
        stencil_state(&ch, 0, 0, NVN_DEPTH_FUNC_ALWAYS, 1, NVN_STENCIL_FUNC_NEVER, NVN_STENCIL_OP_REPLACE, 0x77);
        set_scissor(&ch, 4, 0, 4, 8);
        program(&ch, &s_pg_z1_blue, 3);
        triangle(&ch);
        uint64_t passes = seeded_replay(&seed, &ch);
        CHECK(passes == (rt_sub_depth_on() && rtc_on() ? 1u : 3u),
              "case 6: [C] -> [C, D] -> [C] merges into 1 pass with stencil active only in [C, D]");
        check_color_halves(&c, 0, 255, 0, 0, 0, 255, "case 6: [C] ignores NEVER stencil test in both directions");
        check_stencil_halves(&d, 0x33, 0, "case 6: [C] does not overwrite stencil; [C, D] writes 0x33 left");
    }

    // Case 7: [C] followed by a bindless-pool [C, D] draw MUST refuse preattach (avoid wasted depth load).
    {
        chain ch = {0};
        emit(&ch, OP_SET_RT, &rt_c, sizeof rt_c);
        set_scissor(&ch, 0, 0, 8, 8);
        program(&ch, &s_pg_z1_red, 3);
        triangle(&ch);
        emit(&ch, OP_SET_RT, &rt_cd, sizeof rt_cd);
        depth_state(&ch, 1, 0, NVN_DEPTH_FUNC_LESS);
        set_scissor(&ch, 0, 0, 4, 8);
        program(&ch, &s_pg_pool_green, 3);
        triangle(&ch);
        uint64_t pre0 = g_rt_sub_depth_n;
        uint64_t passes = seeded_replay(&seed, &ch);
        CHECK(g_rt_sub_depth_n == pre0, "case 7: bindless-pool [C, D] draw refuses preattach upfront");
        CHECK(passes == 2u, "case 7: [C] -> [C, D(pool)] stays 2 passes");
        check_color_halves(&c, 0, 255, 0, 255, 0, 0, "case 7: pixel-exact color after refusal");
    }

    // Case 8: when g_geo_program is a stripped raster stand-in (mesh_tasks_draw / geo_mesh_draw),
    // rt_depth_preattach_try must still inspect S.prog's non-raster stages for D hazards.
    {
        chain tail = {0};
        emit(&tail, OP_SET_RT, &rt_cd, sizeof rt_cd);
        program(&tail, &s_pg_z0_green, 3);
        triangle(&tail);
        emit(&tail, OP_END, NULL, 0);

        state_reset();
        memset(&R, 0, sizeof R);
        R.rt = rt_c; R.has_rt = 1;
        S.prog = &s_pg_gs_read_d;
        for (int st = 0; st < 3; st++) S.bst[st] = &s_pg_gs_read_d;
        p_bind_tex1 bind_gs_d = {.stage = 2, .slot = 2, .h = 701};
        state_bind_tex1(&bind_gs_d);

        NvProg *standin = [NvProg new];
        standin->sh[0] = s_vs_z1;
        standin->sh[1] = s_fs_red;
        g_geo_program = standin;
        g_exec_next = tail.p;
        p_set_rt out_super = {0};
        int pre = rt_depth_preattach_try(&out_super);
        g_exec_next = NULL;
        g_geo_program = nil;
        CHECK(pre == 0, "case 8: stripped g_geo_program still checks S.prog stages for depth sampling hazard");
    }

    // Case 9: storage-buffer (SBUFP / SBUFU / SBUFQ) and GMEM overlap with D must be checked
    // even when rf.bindless == 0, in both depth-preattach and depth-drop continuations.
    {
        size_t page = (size_t)getpagesize();
        void *pool_d = NULL, *pool_buf = NULL, *pool_ubo = NULL;
        if (posix_memalign(&pool_d, page, page) || posix_memalign(&pool_buf, page, page) || posix_memalign(&pool_ubo, page, page)) abort();
        memset(pool_d, 0, page); memset(pool_buf, 0, page); memset(pool_ubo, 0, page);
        *(uint32_t *)pool_d = 1;
        *(uint32_t *)pool_buf = 1;
        mtl_pool_add(pool_d, page);
        mtl_pool_add(pool_buf, page);
        mtl_pool_add(pool_ubo, page);

        tex_t dm = make_tex(892104, NVN_FORMAT_DEPTH32F_STENCIL8);
        dm.mem = pool_d;
        p_set_rt rt_cdm = {.n = 1, .depth = &dm}; rt_cdm.color[0] = &c;
        chain seed_dm = make_seed(&c, NULL, &dm);

        // 9a: Direct rt_depth_preattach_try matrix (disjoint vs overlapping x bindless 0/1) + SBUFU/SBUFQ/GMEM.
        chain tail = {0};
        emit(&tail, OP_SET_RT, &rt_cdm, sizeof rt_cdm);
        program(&tail, &s_pg_z0_green, 3);
        triangle(&tail);
        emit(&tail, OP_END, NULL, 0);

        prog_t test_pg = {.serial = 892010};
        static NvProg *test_pr;
        static NvShader *test_fs;
        test_pr = [NvProg new];
        test_fs = [NvShader new];
        test_fs->stage = 1;
        test_fs->rf.color_known = 1; test_fs->rf.color_mask = 1;
        test_pr->sh[0] = s_vs_z1;
        test_pr->sh[1] = test_fs;
        serial_put(test_pg.serial, test_pr);

        int expect_allow = rt_sub_depth_on() && rtc_on() ? 1 : 0;
        for (int bindless = 0; bindless < 2; bindless++) {
            for (int overlap = 0; overlap < 2; overlap++) {
                state_reset();
                memset(&R, 0, sizeof R);
                R.rt = rt_c; R.has_rt = 1;
                S.prog = &test_pg;
                S.bst[0] = S.bst[1] = &test_pg;
                memset(&test_fs->rf, 0, sizeof test_fs->rf);
                test_fs->rf.color_known = 1; test_fs->rf.color_mask = 1;
                test_fs->rf.bindless = (uint8_t)bindless;
                test_fs->rf.nb = 1;
                test_fs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 0};
                S.ssbo[1][0] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)(overlap ? pool_d : pool_buf), .size = 64};
                g_exec_next = tail.p;
                p_set_rt out_super = {0};
                int pre = rt_depth_preattach_try(&out_super);
                g_exec_next = NULL;
                CHECK(pre == (overlap ? 0 : expect_allow),
                      overlap ? (bindless ? "case 9a: overlapping bindless SBUFP refuses preattach"
                                          : "case 9a: overlapping non-bindless SBUFP refuses preattach")
                              : (bindless ? "case 9a: disjoint bindless SBUFP allows preattach"
                                          : "case 9a: disjoint non-bindless SBUFP allows preattach"));
            }
        }
        // Non-bindless SBUFU and SBUFQ: disjoint allows, overlapping refuses.
        for (int kind_i = 0; kind_i < 2; kind_i++) {
            for (int overlap = 0; overlap < 2; overlap++) {
                state_reset();
                memset(&R, 0, sizeof R);
                R.rt = rt_c; R.has_rt = 1;
                S.prog = &test_pg;
                S.bst[0] = S.bst[1] = &test_pg;
                memset(&test_fs->rf, 0, sizeof test_fs->rf);
                test_fs->rf.color_known = 1; test_fs->rf.color_mask = 1;
                test_fs->rf.nb = 1;
                uint64_t addr = (uint64_t)(uintptr_t)(overlap ? pool_d : pool_buf);
                if (kind_i == 0) {
                    test_fs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFU, .reg = 2, .off = 0};
                    S.ubo[1][2] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)pool_ubo, .size = 64};
                    memcpy(pool_ubo, &addr, 8);
                } else {
                    test_fs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFQ, .off = 0};
                    memcpy(S.push[0], &addr, 8);
                }
                g_exec_next = tail.p;
                p_set_rt out_super = {0};
                int pre = rt_depth_preattach_try(&out_super);
                g_exec_next = NULL;
                CHECK(pre == (overlap ? 0 : expect_allow),
                      overlap ? (kind_i == 0 ? "case 9a: overlapping non-bindless SBUFU refuses preattach"
                                             : "case 9a: overlapping non-bindless SBUFQ refuses preattach")
                              : (kind_i == 0 ? "case 9a: disjoint non-bindless SBUFU allows preattach"
                                             : "case 9a: disjoint non-bindless SBUFQ allows preattach"));
            }
        }
        // Non-bindless GMEM on either the opening [C] draw or upcoming [C, D] draw refuses preattach upfront.
        {
            state_reset();
            memset(&R, 0, sizeof R);
            R.rt = rt_c; R.has_rt = 1;
            S.prog = &s_pg_gmem_green;
            S.bst[0] = S.bst[1] = &s_pg_gmem_green;
            g_exec_next = tail.p;
            p_set_rt out_super = {0};
            int pre = rt_depth_preattach_try(&out_super);
            g_exec_next = NULL;
            CHECK(pre == 0, "case 9a: non-bindless GMEM on opening draw refuses preattach");

            chain tail_gmem = {0};
            emit(&tail_gmem, OP_SET_RT, &rt_cdm, sizeof rt_cdm);
            program(&tail_gmem, &s_pg_gmem_green, 3);
            triangle(&tail_gmem);
            emit(&tail_gmem, OP_END, NULL, 0);
            state_reset();
            memset(&R, 0, sizeof R);
            R.rt = rt_c; R.has_rt = 1;
            S.prog = &s_pg_z1_red;
            S.bst[0] = S.bst[1] = &s_pg_z1_red;
            g_exec_next = tail_gmem.p;
            pre = rt_depth_preattach_try(&out_super);
            g_exec_next = NULL;
            CHECK(pre == 0, "case 9a: non-bindless GMEM on upcoming [C, D] draw refuses preattach upfront");
        }

        // 9b: Real replay [C] -> [C, D] with non-bindless SBUFP: disjoint merges, overlapping splits.
        for (int overlap = 0; overlap < 2; overlap++) {
            p_bind_buf sb = {.stage = 1, .index = 0, .addr = (uint64_t)(uintptr_t)(overlap ? pool_d : pool_buf), .size = 64};
            chain ch = {0};
            emit(&ch, OP_SET_RT, &rt_c, sizeof rt_c);
            depth_state(&ch, 1, 1, NVN_DEPTH_FUNC_LESS);
            set_scissor(&ch, 0, 0, 8, 8);
            emit(&ch, OP_BIND_SSBO, &sb, sizeof sb);
            program(&ch, &s_pg_sbufp_red, 3);
            triangle(&ch);
            emit(&ch, OP_SET_RT, &rt_cdm, sizeof rt_cdm);
            depth_state(&ch, 1, 0, NVN_DEPTH_FUNC_LESS);
            set_scissor(&ch, 0, 0, 4, 8);
            program(&ch, &s_pg_z0_green, 3);
            triangle(&ch);
            uint64_t passes = seeded_replay(&seed_dm, &ch);
            uint64_t want = (!overlap && rt_sub_depth_on() && rtc_on()) ? 1u : 2u;
            CHECK(passes == want, overlap ? "case 9b: [C] with overlapping non-bindless SBUFP -> [C, D] refuses preattach"
                                          : "case 9b: [C] with disjoint non-bindless SBUFP -> [C, D] merges when enabled");
            check_color_halves(&c, 0, 255, 0, 255, 0, 0, "case 9b: color exact after [C] -> [C, D] SBUFP replay");
            check_depth_halves(&dm, 0.5f, 0.5f, "case 9b: depth preserved after [C] -> [C, D] SBUFP replay");
        }

        // 9c: Real replay [C, D] -> [C] depth-drop with non-bindless SBUFP: disjoint merges, overlapping splits.
        for (int overlap = 0; overlap < 2; overlap++) {
            p_bind_buf sb = {.stage = 1, .index = 0, .addr = (uint64_t)(uintptr_t)(overlap ? pool_d : pool_buf), .size = 64};
            chain ch = {0};
            emit(&ch, OP_SET_RT, &rt_cdm, sizeof rt_cdm);
            depth_state(&ch, 1, 1, NVN_DEPTH_FUNC_LESS);
            set_scissor(&ch, 0, 0, 4, 8);
            program(&ch, &s_pg_z0_green, 3);
            triangle(&ch);
            emit(&ch, OP_SET_RT, &rt_c, sizeof rt_c);
            depth_state(&ch, 1, 1, NVN_DEPTH_FUNC_LESS);
            set_scissor(&ch, 4, 0, 4, 8);
            emit(&ch, OP_BIND_SSBO, &sb, sizeof sb);
            program(&ch, &s_pg_sbufp_red, 3);
            triangle(&ch);
            uint64_t passes = seeded_replay(&seed_dm, &ch);
            uint64_t want = (!overlap && rt_sub_depth_on() && rtc_on()) ? 1u : 2u;
            CHECK(passes == want, overlap ? "case 9c: [C, D] -> [C] with overlapping non-bindless SBUFP splits"
                                          : "case 9c: [C, D] -> [C] with disjoint non-bindless SBUFP merges when enabled");
            check_color_halves(&c, 0, 255, 0, 255, 0, 0, "case 9c: color exact after [C, D] -> [C] SBUFP replay");
            check_depth_halves(&dm, 0.25f, 0.5f, "case 9c: depth preserved after [C, D] -> [C] SBUFP replay");
        }

        mtl_tex_release(&dm);
        mtl_pool_del(pool_d); free(pool_d);
        mtl_pool_del(pool_buf); free(pool_buf);
        mtl_pool_del(pool_ubo); free(pool_ubo);
    }

    mtl_tex_release(&c);
    mtl_tex_release(&c2);
    mtl_tex_release(&d);
    printf("rt_sub_depth: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
