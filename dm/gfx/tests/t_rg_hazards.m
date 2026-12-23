// Render-pass hazard matrix (same-submission overwrite StoreActionDontCare vs preservation, and lazy-clear survival vs landing):
// Pixel-exact Metal 4 GPU readback tests under MTL_DEBUG_LAYER=1, DM_NVN_BARRIER=game/full, and DM_NVN_ENC_THREAD=0/1:
//   SD-1: Same-submission full clear + overwrite of RT -> final readback matches Pass 2.
//   SD-2: Pass 1 writes T -> Pass 2 samples T (NVN_RB_TEX) into U -> Pass 3 overwrites T -> U keeps Pass 1 color.
//   SD-3: Pass 1 writes T -> OP_COPY_T2T (T->U) & OP_COPY_T2B (T->buf) -> Pass 2 overwrites T -> U & buf keep Pass 1 color.
//   SD-4: Pass 1 writes T -> OP_DISPATCH reads T into SSBO -> Pass 2 overwrites T -> SSBO keeps Pass 1 color.
//   SD-5: Pass 1 writes T -> Pass 2 overwrites only top-left 4x4 scissor of T -> bottom-right retains Pass 1 color.
//   LC-1: Lazy clear of T survives unrelated OP_UPDATE_UB, OP_COPY_B2B, OP_CLEAR_BUF, then folds into Pass 1 + scissored draw.
//   LC-2: Lazy clear of T lands cleanly before OP_COPY_T2T (T->U) and OP_COPY_T2B (T->buf) with no intervening draw.
//   LC-3: Lazy clear of T lands cleanly before Pass 2 bindless UBO-handle read (NVN_RB_TEXU) into U.
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)

typedef struct { uint8_t p[32768]; size_t n; } chain_t;
static void emit_op(chain_t *c, uint32_t op, const void *payload, size_t len) {
    size_t sz = (sizeof(op_hdr) + len + 7u) & ~7ull;
    if (c->n + sz > sizeof c->p) abort();
    op_hdr h = {op, (uint32_t)sz};
    memcpy(c->p + c->n, &h, sizeof h);
    if (len) memcpy(c->p + c->n + sizeof h, payload, len);
    if (sz > sizeof h + len) memset(c->p + c->n + sizeof h + len, 0, sz - sizeof h - len);
    c->n += sz;
}
static void emit_update_ub(chain_t *c, uint64_t addr, const void *data, uint64_t len) {
    uint8_t tmp[16 + 256];
    if (len > 256) abort();
    memcpy(tmp, &addr, 8);
    memcpy(tmp + 8, &len, 8);
    memcpy(tmp + 16, data, (size_t)len);
    emit_op(c, OP_UPDATE_UB, tmp, 16 + (size_t)len);
}
static void emit_copy_b2b(chain_t *c, uint64_t src, uint64_t dst, uint64_t len) {
    uint64_t args[3] = {src, dst, len};
    emit_op(c, OP_COPY_B2B, args, sizeof args);
}
static void emit_clear_buf(chain_t *c, uint64_t addr, uint64_t size, uint32_t val) {
    p_clear_buf cb = {.addr = addr, .size = size, .value = val};
    emit_op(c, OP_CLEAR_BUF, &cb, sizeof cb);
}
static void emit_rt(chain_t *c, const tex_t *t) {
    p_set_rt r = {.n = 1}; r.color[0] = t;
    emit_op(c, OP_SET_RT, &r, sizeof r);
}
static void emit_clear_c(chain_t *c, float r, float g, float b, float a) {
    p_clear_color cc = {.index = 0, .mask = 0xf, .rgba = {r, g, b, a}};
    emit_op(c, OP_CLEAR_COLOR, &cc, sizeof cc);
}
static void emit_scissor(chain_t *c, int x, int y, int w, int h) {
    p_scissor sc = {x, y, w, h};
    emit_op(c, OP_SCISSOR, &sc, sizeof sc);
}
static void emit_vp(chain_t *c, float w, float h) {
    p_viewports vp = {.first = 0, .n = 1};
    vp.v[0][0] = 0; vp.v[0][1] = 0; vp.v[0][2] = w; vp.v[0][3] = h; vp.v[0][4] = 0; vp.v[0][5] = 1;
    emit_op(c, OP_VIEWPORTS, &vp, sizeof vp);
}
static void emit_prog(chain_t *c, const prog_t *p, int stages) {
    p_bind_program bp = {p, stages};
    emit_op(c, OP_BIND_PROGRAM, &bp, sizeof bp);
}
static void emit_draw(chain_t *c) {
    p_draw d = {.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .first = 0, .count = 3, .instances = 1};
    emit_op(c, OP_DRAW, &d, sizeof d);
}
static void emit_ubo(chain_t *c, int stage, int slot, uint64_t addr, uint64_t size) {
    p_bind_buf b = {stage, slot, addr, size};
    emit_op(c, OP_BIND_UBO, &b, sizeof b);
}
static void emit_ssbo(chain_t *c, int stage, int slot, uint64_t addr, uint64_t size) {
    p_bind_buf b = {stage, slot, addr, size};
    emit_op(c, OP_BIND_SSBO, &b, sizeof b);
}
static void emit_tex1(chain_t *c, int stage, int slot, uint64_t h) {
    p_bind_tex1 bt = {stage, slot, h};
    emit_op(c, OP_BIND_TEX1, &bt, sizeof bt);
}
static void emit_copy_t2t(chain_t *c, const tex_t *src, const tex_t *dst) {
    p_copy_t2t cp = {.src = src, .dst = dst, .sr = {0, 0, 0, 8, 8, 1}, .dr = {0, 0, 0, 8, 8, 1}};
    emit_op(c, OP_COPY_T2T, &cp, sizeof cp);
}
static void emit_copy_t2b(chain_t *c, const tex_t *src, uint64_t dst_addr) {
    p_copy_b2t cp = {.src = dst_addr, .tex = src, .r = {0, 0, 0, 8, 8, 1}};
    emit_op(c, OP_COPY_T2B, &cp, sizeof cp);
}

static tex_t make_rt(uint64_t serial) {
    tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .serial = serial, .off = (int64_t)serial << 20};
    t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&t.d, &t.L);
    return t;
}

static void read_rgba8(id<MTLTexture> t, uint8_t out[8 * 8 * 4]) {
    id<MTLBuffer> b = [g_dev newBufferWithLength:2048 options:MTLResourceStorageModeShared];
    res_add(b); res_commit();
    enc_b_copy_texture_buffer(blit(), t, 0, 0, MTLOriginMake(0, 0, 0), MTLSizeMake(8, 8, 1), b, 0, 256, 2048);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "readback submission completes cleanly");
    const uint8_t *p = b.contents;
    for (int y = 0; y < 8; y++) memcpy(out + y * 32, p + y * 256, 32);
    res_remove(b);
}

static int px_eq(const uint8_t px[8 * 8 * 4], int x, int y, uint8_t r, uint8_t g, uint8_t b, uint8_t a) {
    const uint8_t *p = px + 4 * (y * 8 + x);
    return abs((int)p[0] - r) <= 1 && abs((int)p[1] - g) <= 1 && abs((int)p[2] - b) <= 1 && abs((int)p[3] - a) <= 1;
}

static int all_px_eq(const uint8_t px[8 * 8 * 4], uint8_t r, uint8_t g, uint8_t b, uint8_t a) {
    for (int y = 0; y < 8; y++) for (int x = 0; x < 8; x++) if (!px_eq(px, x, y, r, g, b, a)) return 0;
    return 1;
}

static const char *const kShaders =
    "#include <metal_stdlib>\n"
    "using namespace metal;\n"
    "vertex float4 v_full(uint n [[vertex_id]]) {\n"
    "    float2 p[3] = {float2(-1,-1), float2(3,-1), float2(-1,3)};\n"
    "    return float4(p[n], 0.5, 1.0);\n"
    "}\n"
    "struct UboColor { constant float4 *c [[id(0)]]; };\n"
    "fragment float4 f_ubo(constant UboColor &a [[buffer(0)]]) { return a.c[0]; }\n"
    "fragment float4 f_red() { return float4(1, 0, 0, 1); }\n"
    "fragment float4 f_blue() { return float4(0, 0, 1, 1); }\n"
    "fragment float4 f_magenta() { return float4(1, 0, 1, 1); }\n"
    "fragment float4 f_yellow() { return float4(1, 1, 0, 1); }\n"
    "fragment float4 f_green() { return float4(0, 1, 0, 1); }\n"
    "struct SampleArg { texture2d<float> t [[id(0)]]; sampler s [[id(1)]]; };\n"
    "fragment float4 f_sample(constant SampleArg &a [[buffer(0)]]) {\n"
    "    return a.t.read(uint2(4, 4));\n"
    "}\n"
    "struct TexuArg { texture2d<float> t [[id(0)]]; };\n"
    "fragment float4 f_texu(constant TexuArg &a [[buffer(0)]]) {\n"
    "    return a.t.read(uint2(4, 4));\n"
    "}\n"
    "struct CsArg { texture2d<float> t [[id(0)]]; device uint4 *out [[id(1)]]; };\n"
    "kernel void cs_read_tex(constant CsArg &a [[buffer(0)]], uint gid [[thread_position_in_grid]]) {\n"
    "    if (gid != 0) return;\n"
    "    float4 c = a.t.read(uint2(4, 4));\n"
    "    a.out[0] = uint4(uint(c.r * 255.0 + 0.5), uint(c.g * 255.0 + 0.5), uint(c.b * 255.0 + 0.5), uint(c.a * 255.0 + 0.5));\n"
    "}\n";

static NvProg *make_gfx_prog(id<MTLLibrary> lib, prog_t *pg, const char *fs_name) {
    static uint64_t next_s = 970000;
    pg->serial = ++next_s;
    NvProg *p = [NvProg new];
    p->sh[0] = [NvShader new]; p->sh[0]->fn = [lib newFunctionWithName:@"v_full"]; p->sh[0]->stage = 0;
    p->sh[1] = [NvShader new]; p->sh[1]->fn = [lib newFunctionWithName:@(fs_name)]; p->sh[1]->stage = 1;
    p->sh[1]->rf.color_known = 1; p->sh[1]->rf.color_mask = 1;
    serial_put(pg->serial, p);
    return p;
}

int main(void) { @autoreleasepool {
    mtl_init();
    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@(kShaders) options:nil error:&err];
    CHECK(lib != nil, "RG hazard test shaders compile");
    if (!lib) { fprintf(stderr, "%s\n", err.description.UTF8String); return 1; }

    // CPU-visible pool backing UBOs, SSBOs, and copy-readback destinations
    void *pmem = NULL;
    if (posix_memalign(&pmem, 16384, 256 * 1024)) abort();
    memset(pmem, 0, 256 * 1024);
    mtl_pool_add(pmem, 256 * 1024);
    const uint64_t g_base = (uint64_t)(uintptr_t)pmem;
    const uint64_t addr_u1 = g_base + 0x0000;   // UBO 1 (256 B)
    const uint64_t addr_b2 = g_base + 0x1000;   // COPY_B2B dst
    const uint64_t addr_b3 = g_base + 0x2000;   // CLEAR_BUF dst
    const uint64_t addr_sb = g_base + 0x3000;   // Compute SSBO output
    const uint64_t addr_t2b = g_base + 0x4000;  // COPY_T2B dst
    const uint64_t addr_hu = g_base + 0x5000;   // Bindless handle UBO

    tex_t T = make_rt(971001), U = make_rt(971002);
    mtl_tex_init(&T); mtl_tex_init(&U);
    id<MTLTexture> mT = tex_mtl(&T), mU = tex_mtl(&U);
    CHECK(mT && mU, "render targets T and U allocate");
    const int tid_T = 12;
    mtl_reg_tex(tid_T, &T, NULL);
    samp_t smp = {.magic = MAGIC('S', 'A', 'M', 'P')};
    smp.p = (samp_par){.minf = NVN_MIN_FILTER_NEAREST, .magf = NVN_MAG_FILTER_NEAREST,
                       .ws = NVN_WRAP_MODE_CLAMP_TO_EDGE, .wt = NVN_WRAP_MODE_CLAMP_TO_EDGE, .wr = NVN_WRAP_MODE_CLAMP_TO_EDGE};
    mtl_reg_samp(1, &smp.p);
    const uint64_t h_T = (uint64_t)tid_T | (1ull << 20);

    prog_t pg_red = {0}, pg_blue = {0}, pg_mag = {0}, pg_yel = {0}, pg_grn = {0}, pg_ubo = {0}, pg_samp = {0}, pg_texu = {0}, pg_cs = {0};
    make_gfx_prog(lib, &pg_red, "f_red");
    make_gfx_prog(lib, &pg_blue, "f_blue");
    make_gfx_prog(lib, &pg_mag, "f_magenta");
    make_gfx_prog(lib, &pg_yel, "f_yellow");
    make_gfx_prog(lib, &pg_grn, "f_green");

    NvProg *p_ubo = make_gfx_prog(lib, &pg_ubo, "f_ubo");
    p_ubo->sh[1]->ae = [p_ubo->sh[1]->fn newArgumentEncoderWithBufferIndex:0];
    p_ubo->sh[1]->rf.nb = 1;
    p_ubo->sh[1]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0};

    NvProg *p_samp = make_gfx_prog(lib, &pg_samp, "f_sample");
    p_samp->sh[1]->ae = [p_samp->sh[1]->fn newArgumentEncoderWithBufferIndex:0];
    p_samp->sh[1]->rf.nb = 2;
    p_samp->sh[1]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = 0, .aid = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    p_samp->sh[1]->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SAMP, .reg = 0, .aid = 1};

    NvProg *p_texu = make_gfx_prog(lib, &pg_texu, "f_texu");
    p_texu->sh[1]->ae = [p_texu->sh[1]->fn newArgumentEncoderWithBufferIndex:0];
    p_texu->sh[1]->rf.bindless = 1;
    p_texu->sh[1]->rf.nb = 1;
    p_texu->sh[1]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEXU, .reg = 0, .off = 0, .aid = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};

    pg_cs.serial = 970099;
    NvProg *p_cs = [NvProg new];
    p_cs->sh[5] = [NvShader new];
    p_cs->sh[5]->fn = [lib newFunctionWithName:@"cs_read_tex"];
    p_cs->sh[5]->ae = [p_cs->sh[5]->fn newArgumentEncoderWithBufferIndex:0];
    p_cs->sh[5]->stage = 5;
    p_cs->sh[5]->rf.tg[0] = p_cs->sh[5]->rf.tg[1] = p_cs->sh[5]->rf.tg[2] = 1;
    p_cs->sh[5]->rf.nb = 2;
    p_cs->sh[5]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = 0, .aid = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    p_cs->sh[5]->rf.b[1] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 0, .aid = 1, .rw = 1};
    serial_put(pg_cs.serial, p_cs);

    uint8_t pxT[8 * 8 * 4], pxU[8 * 8 * 4];

    // ---- SD-1: Same-submission full clear + overwrite ----
    {
        chain_t c = {0};
        emit_vp(&c, 8, 8); emit_scissor(&c, 0, 0, 8, 8);
        emit_rt(&c, &T); emit_clear_c(&c, 0, 0, 0, 1); emit_prog(&c, &pg_red, 3); emit_draw(&c);
        emit_rt(&c, &T); emit_clear_c(&c, 0, 1, 0, 1); emit_prog(&c, &pg_blue, 3); emit_draw(&c);
        emit_op(&c, OP_END, NULL, 0);
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); mtl_exec(c.p);
        read_rgba8(mT, pxT);
        CHECK(all_px_eq(pxT, 0, 0, 255, 255), "SD-1: same-submission full overwrite produces exact Pass 2 blue");
    }

    // ---- SD-2: Pass 1 writes T -> Pass 2 samples T into U -> Pass 3 overwrites T ----
    {
        chain_t c = {0};
        emit_vp(&c, 8, 8); emit_scissor(&c, 0, 0, 8, 8);
        emit_rt(&c, &T); emit_clear_c(&c, 0, 0, 0, 1); emit_prog(&c, &pg_red, 3); emit_draw(&c);
        uint32_t bar = NVN_BARRIER_ORDER_FRAGMENTS_BIT | NVN_BARRIER_INVALIDATE_TEXTURE_BIT;
        emit_op(&c, OP_BARRIER, &bar, sizeof bar);
        emit_rt(&c, &U); emit_clear_c(&c, 0, 0, 0, 1); emit_prog(&c, &pg_samp, 3); emit_tex1(&c, 1, 0, h_T); emit_draw(&c);
        emit_op(&c, OP_BARRIER, &bar, sizeof bar);
        emit_rt(&c, &T); emit_clear_c(&c, 0, 0, 1, 1); emit_prog(&c, &pg_blue, 3); emit_draw(&c);
        emit_op(&c, OP_END, NULL, 0);
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); mtl_exec(c.p);
        read_rgba8(mU, pxU);
        mtl_sub_begin(); read_rgba8(mT, pxT);
        CHECK(all_px_eq(pxU, 255, 0, 0, 255), "SD-2: Pass 2 sampling T before Pass 3 overwrite preserves Pass 1 red");
        CHECK(all_px_eq(pxT, 0, 0, 255, 255), "SD-2: Pass 3 overwrite produces exact blue in T");
    }

    // ---- SD-3: Pass 1 writes T -> OP_COPY_T2T (T->U) & OP_COPY_T2B (T->buf) -> Pass 2 overwrites T ----
    {
        memset((uint8_t *)pmem + 0x4000, 0, 256);
        chain_t c = {0};
        emit_vp(&c, 8, 8); emit_scissor(&c, 0, 0, 8, 8);
        emit_rt(&c, &T); emit_clear_c(&c, 0, 0, 0, 1); emit_prog(&c, &pg_mag, 3); emit_draw(&c);
        emit_copy_t2t(&c, &T, &U);
        emit_copy_t2b(&c, &T, addr_t2b);
        emit_rt(&c, &T); emit_clear_c(&c, 0, 1, 1, 1); emit_prog(&c, &pg_blue, 3); emit_draw(&c);
        emit_op(&c, OP_END, NULL, 0);
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); mtl_exec(c.p);
        read_rgba8(mU, pxU);
        const uint8_t *t2b = (const uint8_t *)pmem + 0x4000;
        CHECK(all_px_eq(pxU, 255, 0, 255, 255), "SD-3: OP_COPY_T2T before overwrite preserves Pass 1 magenta");
        CHECK(t2b[0] == 255 && t2b[1] == 0 && t2b[2] == 255 && t2b[3] == 255, "SD-3: OP_COPY_T2B before overwrite preserves Pass 1 magenta");
    }

    // ---- SD-4: Pass 1 writes T -> OP_DISPATCH reads T into SSBO -> Pass 2 overwrites T ----
    {
        memset((uint8_t *)pmem + 0x3000, 0, 64);
        chain_t c = {0};
        emit_vp(&c, 8, 8); emit_scissor(&c, 0, 0, 8, 8);
        emit_rt(&c, &T); emit_clear_c(&c, 0, 0, 0, 1); emit_prog(&c, &pg_yel, 3); emit_draw(&c);
        uint32_t bar = NVN_BARRIER_ORDER_FRAGMENTS_BIT | NVN_BARRIER_INVALIDATE_TEXTURE_BIT;
        emit_op(&c, OP_BARRIER, &bar, sizeof bar);
        emit_prog(&c, &pg_cs, 1 << 5);
        emit_tex1(&c, 5, 0, h_T);
        emit_ssbo(&c, 5, 0, addr_sb, 64);
        p_dispatch dp = {.x = 1, .y = 1, .z = 1};
        emit_op(&c, OP_DISPATCH, &dp, sizeof dp);
        emit_rt(&c, &T); emit_clear_c(&c, 0, 0, 0, 1); emit_prog(&c, &pg_blue, 3); emit_draw(&c);
        emit_op(&c, OP_END, NULL, 0);
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); mtl_exec(c.p);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "SD-4: compute-read submission completes cleanly");
        const uint32_t *sb = (const uint32_t *)((const uint8_t *)pmem + 0x3000);
        CHECK(sb[0] == 255 && sb[1] == 255 && sb[2] == 0 && sb[3] == 255, "SD-4: OP_DISPATCH reading T before Pass 2 overwrite preserves Pass 1 yellow");
    }

    // ---- SD-5: Partial scissor overwrite preserves pixels outside scissor ----
    {
        chain_t c = {0};
        emit_vp(&c, 8, 8); emit_scissor(&c, 0, 0, 8, 8);
        emit_rt(&c, &T); emit_clear_c(&c, 0, 0, 0, 1); emit_prog(&c, &pg_grn, 3); emit_draw(&c);
        emit_rt(&c, &T); emit_scissor(&c, 0, 0, 4, 4); emit_prog(&c, &pg_red, 3); emit_draw(&c);
        emit_op(&c, OP_END, NULL, 0);
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); mtl_exec(c.p);
        read_rgba8(mT, pxT);
        CHECK(px_eq(pxT, 1, 1, 255, 0, 0, 255) && px_eq(pxT, 6, 6, 0, 255, 0, 255),
              "SD-5: partial scissor overwrite keeps Pass 1 green outside scissor and Pass 2 red inside");
    }

    // ---- LC-1: Lazy clear survives unrelated OP_UPDATE_UB, OP_COPY_B2B, OP_CLEAR_BUF ----
    {
        memset((uint8_t *)pmem + 0x0000, 0, 256);
        memset((uint8_t *)pmem + 0x1000, 0, 256);
        memset((uint8_t *)pmem + 0x2000, 0, 256);
        const float ubo_val[4] = {1.0f, 0.5f, 0.0f, 1.0f};
        chain_t c = {0};
        emit_vp(&c, 8, 8); emit_scissor(&c, 0, 0, 8, 8);
        emit_rt(&c, &T); emit_clear_c(&c, 0.25f, 0.5f, 0.75f, 1.0f);
        // Unrelated buffer operations between clear and draw:
        emit_update_ub(&c, addr_u1, ubo_val, sizeof ubo_val);
        emit_copy_b2b(&c, addr_u1, addr_b2, sizeof ubo_val);
        emit_clear_buf(&c, addr_b3, 16, 0x12345678u);
        // Now draw scissored quadrant using updated UBO into T:
        emit_rt(&c, &T); emit_scissor(&c, 0, 0, 4, 4); emit_prog(&c, &pg_ubo, 3);
        emit_ubo(&c, 1, 0, addr_u1, 16); emit_draw(&c);
        emit_op(&c, OP_END, NULL, 0);
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); mtl_exec(c.p);
        read_rgba8(mT, pxT);
        const float *b2f = (const float *)((const uint8_t *)pmem + 0x1000);
        const uint32_t *b3u = (const uint32_t *)((const uint8_t *)pmem + 0x2000);
        CHECK(px_eq(pxT, 1, 1, 255, 128, 0, 255) && px_eq(pxT, 6, 6, 64, 128, 191, 255),
              "LC-1: lazy clear + updated UBO produce exact pixels across OP_UPDATE_UB/OP_COPY_B2B/OP_CLEAR_BUF");
        CHECK(fabsf(b2f[0] - 1.0f) < 1e-5f && fabsf(b2f[1] - 0.5f) < 1e-5f && b3u[0] == 0x12345678u && b3u[3] == 0x12345678u,
              "LC-1: OP_COPY_B2B and OP_CLEAR_BUF wrote exact expected buffer words");
    }

    // ---- LC-2: Lazy clear lands before OP_COPY_T2T and OP_COPY_T2B with no draw ----
    {
        memset((uint8_t *)pmem + 0x4000, 0, 256);
        chain_t c = {0};
        emit_vp(&c, 8, 8); emit_scissor(&c, 0, 0, 8, 8);
        emit_rt(&c, &T); emit_clear_c(&c, 0.0f, 1.0f, 0.5f, 1.0f);
        emit_copy_t2t(&c, &T, &U);
        emit_copy_t2b(&c, &T, addr_t2b);
        emit_op(&c, OP_END, NULL, 0);
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); mtl_exec(c.p);
        read_rgba8(mU, pxU);
        const uint8_t *t2b = (const uint8_t *)pmem + 0x4000;
        CHECK(all_px_eq(pxU, 0, 255, 128, 255), "LC-2: lazy clear lands before OP_COPY_T2T");
        CHECK(t2b[0] == 0 && t2b[1] == 255 && abs((int)t2b[2] - 128) <= 1 && t2b[3] == 255, "LC-2: lazy clear lands before OP_COPY_T2B");
    }

    // ---- LC-3: Lazy clear lands before bindless TEXU sample in another pass ----
    {
        uint32_t hbuf[4] = {(uint32_t)tid_T, 0, 0, 0};
        memcpy((uint8_t *)pmem + 0x5000, hbuf, sizeof hbuf);
        chain_t c = {0};
        emit_vp(&c, 8, 8); emit_scissor(&c, 0, 0, 8, 8);
        emit_rt(&c, &T); emit_clear_c(&c, 0.5f, 0.25f, 1.0f, 1.0f);
        emit_rt(&c, &U); emit_clear_c(&c, 0, 0, 0, 1);
        emit_prog(&c, &pg_texu, 3);
        emit_ubo(&c, 1, 0, addr_hu, 16);
        emit_draw(&c);
        emit_op(&c, OP_END, NULL, 0);
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); mtl_exec(c.p);
        read_rgba8(mU, pxU);
        CHECK(all_px_eq(pxU, 128, 64, 255, 255), "LC-3: lazy clear of T lands before Pass 2 bindless TEXU read into U");
    }

    mtl_tex_release(&T); mtl_tex_release(&U);
    mtl_pool_del(pmem);
    mtl_drain();
    free(pmem);
    printf("t_rg_hazards (barrier=%s enc=%d): %d checks, %d failed\n", barrier_game() ? "game" : "full", rec_on(), checks, failed);
    return failed != 0;
} }
