// GPU readback tests for TBDR render-pass load/store bandwidth elision:
// 1. Explicit NVN DiscardColor / DiscardDepthStencil (pre-pass LoadActionDontCare, mid-pass StoreActionDontCare, draw-after-discard restore)
// 2. udc_note_draw sb_ro read-only SSBO store elision
// 3. First-draw fullscreen MTLLoadActionDontCare (fv + fa affine triangle/strip/indexed/UBO-Z/R16F + negative soundness guards)
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)

static tex_t g_col = {.magic = MAGIC('T','E','X',0), .serial = 99801};
static tex_t g_dep = {.magic = MAGIC('T','E','X',0), .serial = 99802};
static tex_t g_r16 = {.magic = MAGIC('T','E','X',0), .serial = 99803};

static void seed_targets(id<MTLTexture> ctex, id<MTLTexture> dtex, MTLClearColor cc, double cd) {
    MTL4RenderPassDescriptor *p = [MTL4RenderPassDescriptor new];
    if (ctex) {
        p.colorAttachments[0].texture = ctex;
        p.colorAttachments[0].loadAction = MTLLoadActionClear;
        p.colorAttachments[0].storeAction = MTLStoreActionStore;
        p.colorAttachments[0].clearColor = cc;
    }
    if (dtex) {
        p.depthAttachment.texture = p.stencilAttachment.texture = dtex;
        p.depthAttachment.loadAction = p.stencilAttachment.loadAction = MTLLoadActionClear;
        p.depthAttachment.storeAction = p.stencilAttachment.storeAction = MTLStoreActionStore;
        p.depthAttachment.clearDepth = cd;
        p.stencilAttachment.clearStencil = 0x2d;
    }
    enc_r_end(enc_r_begin(p));
}

static void read_rgba8(tex_t *t, uint8_t out[256]) {
    id<MTLBuffer> b = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
    id<MTLTexture> mt = tex_mtl(t);
    CHECK(b && mt, "RGBA8 readback buffer and texture exist");
    if (!b || !mt) return;
    res_add(b);
    [blit() copyFromTexture:mt sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(8, 8, 1) toBuffer:b destinationOffset:0 destinationBytesPerRow:32 destinationBytesPerImage:256];
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "RGBA8 readback completes");
    CHECK(!mtl_last_commit_error(), "RGBA8 readback has no GPU error");
    memcpy(out, b.contents, 256);
}

static void read_r16f(tex_t *t, __fp16 out[64]) {
    id<MTLBuffer> b = [g_dev newBufferWithLength:128 options:MTLResourceStorageModeShared];
    id<MTLTexture> mt = tex_mtl(t);
    CHECK(b && mt, "R16F readback buffer and texture exist");
    if (!b || !mt) return;
    res_add(b);
    [blit() copyFromTexture:mt sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(8, 8, 1) toBuffer:b destinationOffset:0 destinationBytesPerRow:16 destinationBytesPerImage:128];
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "R16F readback completes");
    CHECK(!mtl_last_commit_error(), "R16F readback has no GPU error");
    memcpy(out, b.contents, 128);
}

static void set_rt_cmd(tex_t *c, tex_t *d) {
    struct { op_hdr h; p_set_rt rt; op_hdr end; } code = {0};
    code.h = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
    code.rt.n = c ? 1 : 0; code.rt.color[0] = c; code.rt.depth = d;
    code.end = (op_hdr){OP_END, sizeof(op_hdr)};
    mtl_exec((const uint8_t *)&code);
}

static void bind_prog_cmd(prog_t *p) {
    struct { op_hdr h; p_bind_program b; op_hdr end; } code = {0};
    code.h = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
    code.b = (p_bind_program){p, 3};
    code.end = (op_hdr){OP_END, sizeof(op_hdr)};
    mtl_exec((const uint8_t *)&code);
}

static void draw_arr_cmd(int prim, int first, int count) {
    struct { op_hdr h; p_draw d; op_hdr end; } code = {0};
    code.h = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
    code.d = (p_draw){.prim = prim, .first = first, .count = count, .instances = 1};
    code.end = (op_hdr){OP_END, sizeof(op_hdr)};
    mtl_exec((const uint8_t *)&code);
}

static void draw_idx_cmd(int prim, int itype, int count, uint64_t ibuf) {
    struct { op_hdr h; p_draw_idx d; op_hdr end; } code = {0};
    code.h = (op_hdr){OP_DRAW_IDX, sizeof(op_hdr) + sizeof(p_draw_idx)};
    code.d = (p_draw_idx){.prim = prim, .itype = itype, .count = count, .instances = 1, .ibuf = ibuf};
    code.end = (op_hdr){OP_END, sizeof(op_hdr)};
    mtl_exec((const uint8_t *)&code);
}

static void discard_color_cmd(int index) {
    struct { op_hdr h; p_discard_color d; op_hdr end; } code = {0};
    code.h = (op_hdr){OP_DISCARD_COLOR, sizeof(op_hdr) + sizeof(p_discard_color)};
    code.d.index = index;
    code.end = (op_hdr){OP_END, sizeof(op_hdr)};
    mtl_exec((const uint8_t *)&code);
}

static void discard_ds_cmd(void) {
    struct { op_hdr h; p_discard_ds d; op_hdr end; } code = {0};
    code.h = (op_hdr){OP_DISCARD_DS, sizeof(op_hdr) + sizeof(p_discard_ds)};
    code.end = (op_hdr){OP_END, sizeof(op_hdr)};
    mtl_exec((const uint8_t *)&code);
}

int main(void) { @autoreleasepool {
    mtl_init();
    g_col.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1};
    g_dep.d = g_col.d; g_dep.d.format = NVN_FORMAT_DEPTH32F_STENCIL8;
    g_r16.d = g_col.d; g_r16.d.format = NVN_FORMAT_R16F;

    NSString *src = @"#include <metal_stdlib>\n"
        "using namespace metal;\n"
        "struct VIn { float4 p [[attribute(0)]]; };\n"
        "struct Ubo { float4 v[4]; };\n"
        "struct Arg { constant Ubo *u [[id(0)]]; };\n"
        "vertex float4 vs_vid(uint n [[vertex_id]]) {\n"
        "    float2 p[3] = { float2(-1, -1), float2(3, -1), float2(-1, 3) };\n"
        "    return float4(p[n], 0.25, 1.0);\n"
        "}\n"
        "vertex float4 vs_agl(VIn in [[stage_in]]) {\n"
        "    return float4(in.p.x * 2.0, in.p.y * 2.0, 0.5, 1.0);\n"
        "}\n"
        "vertex float4 vs_ubo(VIn in [[stage_in]], constant Arg &a [[buffer(0)]]) {\n"
        "    return float4(in.p.x * 2.0, in.p.y * 2.0, a.u->v[1].z, 1.0);\n"
        "}\n"
        "vertex float4 vs_uclamp(VIn in [[stage_in]], constant Arg &a [[buffer(0)]]) {\n"
        "    float z = min(max(a.u->v[1].z, a.u->v[2].x), a.u->v[2].y);\n"
        "    return float4(in.p.x * 2.0, in.p.y * 2.0, z, 1.0);\n"
        "}\n"
        "fragment float4 fs_green() { return float4(0.0, 1.0, 0.0, 0.5); }\n"
        "fragment float4 fs_blue()  { return float4(0.0, 0.0, 1.0, 1.0); }\n"
        "fragment float  fs_r16()   { return 0.75; }\n";
    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:src options:nil error:&err];
    CHECK(lib != nil, "test Metal library compiles");
    if (!lib) { fprintf(stderr, "shader err: %s\n", err.localizedDescription.UTF8String); return 1; }

    // Guest CPU-visible memory pool for vertices, indices, and UBOs
    uint8_t *pool = NULL;
    if (posix_memalign((void **)&pool, (size_t)getpagesize(), 65536)) abort();
    memset(pool, 0, 65536);
    mtl_pool_add(pool, 65536);

    // Strip quad in agl coords [-0.5, 0.5]^2 (CCW: (-0.5,-0.5), (0.5,-0.5), (-0.5,0.5), (0.5,0.5))
    float *v_strip = (float *)(pool + 0);
    float strip_pts[8] = {-0.5f, -0.5f,  0.5f, -0.5f,  -0.5f, 0.5f,  0.5f, 0.5f};
    memcpy(v_strip, strip_pts, sizeof strip_pts);
    // CW strip quad (reversed winding)
    float *v_cw = (float *)(pool + 256);
    float cw_pts[8] = {-0.5f, -0.5f,  -0.5f, 0.5f,  0.5f, -0.5f,  0.5f, 0.5f};
    memcpy(v_cw, cw_pts, sizeof cw_pts);
    // Half2 4-corner quad + 16-bit indices for 2 TRIANGLES (6 indices)
    __fp16 *v_half = (__fp16 *)(pool + 512);
    __fp16 half_pts[8] = {(__fp16)-0.5f, (__fp16)-0.5f, (__fp16)0.5f, (__fp16)-0.5f, (__fp16)0.5f, (__fp16)0.5f, (__fp16)-0.5f, (__fp16)0.5f};
    memcpy(v_half, half_pts, sizeof half_pts);
    uint16_t *idx6 = (uint16_t *)(pool + 768);
    uint16_t idx6_v[6] = {0, 1, 2, 0, 2, 3};
    memcpy(idx6, idx6_v, sizeof idx6_v);
    // Partial triangle (missing (1, 1) corner: covers only lower-left half)
    float *v_part = (float *)(pool + 1024);
    float part_pts[6] = {-0.5f, -0.5f,  0.5f, -0.5f,  -0.5f, 0.5f};
    memcpy(v_part, part_pts, sizeof part_pts);
    // Split 2 triangles with a gap/slit in the middle (each covers 2 corners, NO shared diagonal!)
    float *v_slit = (float *)(pool + 1280);
    float slit_pts[12] = {-0.5f, -0.5f,  0.5f, -0.5f,  -0.5f, -0.1f,
                          -0.5f,  0.1f,  0.5f,  0.5f,  -0.5f,  0.5f};
    memcpy(v_slit, slit_pts, sizeof slit_pts);
    // UBO at pool + 4096
    float *ubo = (float *)(pool + 4096);
    ubo[4 + 2] = 0.5f;   // vec[1].z = 0.5

    // Register test programs
    prog_t p_vid = {.serial = 99810}, p_agl = {.serial = 99811}, p_ubo = {.serial = 99812}, p_r16 = {.serial = 99813}, p_disc_fs = {.serial = 99814}, p_uclamp = {.serial = 99815};
    NvShader *vs_vid = [NvShader new]; vs_vid->fn = [lib newFunctionWithName:@"vs_vid"]; vs_vid->fs_cov = (nvn_fs_cov){.kind = 1, .wind = 1, .zmode = 0};
    NvShader *vs_agl = [NvShader new]; vs_agl->fn = [lib newFunctionWithName:@"vs_agl"];
    vs_agl->rf.nv = 1; vs_agl->rf.v[0].loc = 0; vs_agl->rf.v[0].nvn = 0; vs_agl->rf.v[0].ct = NVN_CT_FLOAT;
    vs_agl->fs_cov = (nvn_fs_cov){.kind = 2, .attr = 0, .w1 = 1, .sx = 2.0f, .sy = 2.0f, .z_kind = 0, .z_val = 0.5f};
    NvShader *vs_ubo = [NvShader new]; vs_ubo->fn = [lib newFunctionWithName:@"vs_ubo"];
    vs_ubo->rf.nv = 1; vs_ubo->rf.v[0].loc = 0; vs_ubo->rf.v[0].nvn = 0; vs_ubo->rf.v[0].ct = NVN_CT_FLOAT;
    vs_ubo->rf.nb = 1; vs_ubo->rf.abi = 0; vs_ubo->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0};
    vs_ubo->ae = [vs_ubo->fn newArgumentEncoderWithBufferIndex:0]; vs_ubo->arg_len = vs_ubo->ae.encodedLength;
    vs_ubo->fs_cov = (nvn_fs_cov){.kind = 2, .attr = 0, .w1 = 1, .sx = 2.0f, .sy = 2.0f, .z_kind = 2, .z_slot = {0}, .z_vec = {1}, .z_comp = {2}};
    NvShader *vs_uclamp = [NvShader new]; vs_uclamp->fn = [lib newFunctionWithName:@"vs_uclamp"];
    vs_uclamp->rf.nv = 1; vs_uclamp->rf.v[0].loc = 0; vs_uclamp->rf.v[0].nvn = 0; vs_uclamp->rf.v[0].ct = NVN_CT_FLOAT;
    vs_uclamp->rf.nb = 1; vs_uclamp->rf.abi = 0; vs_uclamp->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0};
    vs_uclamp->ae = [vs_uclamp->fn newArgumentEncoderWithBufferIndex:0]; vs_uclamp->arg_len = vs_uclamp->ae.encodedLength;
    vs_uclamp->fs_cov = (nvn_fs_cov){.kind = 2, .attr = 0, .w1 = 1, .sx = 2.0f, .sy = 2.0f, .z_kind = 3, .z_slot = {0, 0, 0}, .z_vec = {1, 2, 2}, .z_comp = {2, 0, 1}};

    NvShader *fs_green = [NvShader new]; fs_green->fn = [lib newFunctionWithName:@"fs_green"]; fs_green->stage = 1;
    fs_green->rf.color_known = 1; fs_green->rf.color_mask = 1; fs_green->rf.omap_known = 1; fs_green->rf.omap = 0xfu;
    NvShader *fs_r16 = [NvShader new]; fs_r16->fn = [lib newFunctionWithName:@"fs_r16"]; fs_r16->stage = 1;
    fs_r16->rf.color_known = 1; fs_r16->rf.color_mask = 1; fs_r16->rf.omap_known = 1; fs_r16->rf.omap = 0x1u;
    NvShader *fs_disc = [NvShader new]; fs_disc->fn = [lib newFunctionWithName:@"fs_blue"]; fs_disc->stage = 1;
    fs_disc->rf.color_known = 1; fs_disc->rf.color_mask = 1; fs_disc->rf.omap_known = 1; fs_disc->rf.omap = 0xfu; fs_disc->rf.may_discard = 1;

    NvProg *pr_vid = [NvProg new]; pr_vid->sh[0] = vs_vid; pr_vid->sh[1] = fs_green; serial_put(p_vid.serial, pr_vid);
    NvProg *pr_agl = [NvProg new]; pr_agl->sh[0] = vs_agl; pr_agl->sh[1] = fs_green; serial_put(p_agl.serial, pr_agl);
    NvProg *pr_ubo = [NvProg new]; pr_ubo->sh[0] = vs_ubo; pr_ubo->sh[1] = fs_green; serial_put(p_ubo.serial, pr_ubo);
    NvProg *pr_r16 = [NvProg new]; pr_r16->sh[0] = vs_vid; pr_r16->sh[1] = fs_r16; serial_put(p_r16.serial, pr_r16);
    NvProg *pr_dfs = [NvProg new]; pr_dfs->sh[0] = vs_vid; pr_dfs->sh[1] = fs_disc; serial_put(p_disc_fs.serial, pr_dfs);
    NvProg *pr_uclamp = [NvProg new]; pr_uclamp->sh[0] = vs_uclamp; pr_uclamp->sh[1] = fs_green; serial_put(p_uclamp.serial, pr_uclamp);

    uint64_t frame = 0;

    // --- 1. Explicit OP_DISCARD_COLOR & OP_DISCARD_DS (pre-pass load, mid-pass store, draw-after-discard restore) ---
    {
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), tex_mtl(&g_dep), MTLClearColorMake(1, 0, 0, 1), 0.75);
        uint64_t ld0 = g_discard_load_bytes, st0 = g_discard_store_bytes;
        set_rt_cmd(&g_col, &g_dep);
        discard_color_cmd(0);
        discard_ds_cmd();
        bind_prog_cmd(&p_vid);
        draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
        rp_end();
        CHECK(g_discard_load_bytes > ld0, "pre-pass OP_DISCARD_COLOR + OP_DISCARD_DS elides attachment loads");
        uint8_t px[256]; read_rgba8(&g_col, px);
        int all_green = 1;
        for (int i = 0; i < 64; i++) all_green &= (px[4*i] == 0 && px[4*i+1] == 255 && px[4*i+2] == 0 && px[4*i+3] == 128);
        CHECK(all_green, "pre-pass discard followed by fullscreen draw yields exact green pixels");

        // Mid-pass discard before rp_end -> StoreActionDontCare
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), tex_mtl(&g_dep), MTLClearColorMake(1, 0, 0, 1), 0.75);
        st0 = g_discard_store_bytes;
        set_rt_cmd(&g_col, &g_dep);
        bind_prog_cmd(&p_vid);
        draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
        discard_color_cmd(0);
        rp_end();
        CHECK(g_discard_store_bytes >= st0 + 256, "mid-pass OP_DISCARD_COLOR elides color store");
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "mid-pass discard submission completes");

        // Mid-pass discard followed by another draw -> draw clears discarded and stores exact pixels
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), tex_mtl(&g_dep), MTLClearColorMake(1, 0, 0, 1), 0.75);
        st0 = g_discard_store_bytes;
        set_rt_cmd(&g_col, &g_dep);
        bind_prog_cmd(&p_vid);
        draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
        discard_color_cmd(0);
        draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
        rp_end();
        CHECK(g_discard_store_bytes == st0, "draw after mid-pass discard cancels StoreActionDontCare");
        read_rgba8(&g_col, px);
        all_green = 1;
        for (int i = 0; i < 64; i++) all_green &= (px[4*i] == 0 && px[4*i+1] == 255 && px[4*i+2] == 0 && px[4*i+3] == 128);
        CHECK(all_green, "draw after mid-pass discard preserves exact rendered pixels");
    }

    // --- 2. udc_note_draw sb_ro (read-only SSBO preserves unwritten store elision; writable SSBO blocks it) ---
    {
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), tex_mtl(&g_dep), MTLClearColorMake(1, 0, 0, 1), 0.75);
        uint64_t udc0 = g_udc_saved_bytes;
        set_rt_cmd(&g_col, &g_dep);
        S.ds = (ds_st){.dt = 1, .dw = 0, .df = NVN_DEPTH_FUNC_ALWAYS};
        bind_prog_cmd(&p_vid);
        draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
        NvProg *ro_sb = [NvProg new]; ro_sb->sh[1] = [NvShader new];
        ro_sb->sh[1]->rf.nb = 1; ro_sb->sh[1]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 2, .rw = 1};
        ro_sb->sh[1]->sb_ro = 1u << 2;
        udc_note_draw(ro_sb, 1);
        rp_end();
        CHECK(g_udc_saved_bytes > udc0, "sb_ro read-only SSBO does not block unwritten depth/stencil store elision");
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "sb_ro submission completes");
    }

    // --- 3. Positive first_draw_dontcare tests: fv+0, fa Float2 strip, fa Half2 indexed, fa UBO-Z inline update, R16F omap=0x1 ---
    {
        // 3a. fv+0 with color + depth write
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), tex_mtl(&g_dep), MTLClearColorMake(1, 0, 0, 1), 0.75);
        uint64_t fp0 = g_fdc_passes, fb0 = g_fdc_load_bytes, bw0 = g_bw_load;
        S.ds = (ds_st){.dt = 1, .dw = 1, .df = NVN_DEPTH_FUNC_ALWAYS};
        set_rt_cmd(&g_col, &g_dep);
        bind_prog_cmd(&p_vid);
        draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
        rp_end();
        CHECK(g_fdc_passes == fp0 + 1 && g_fdc_load_bytes == fb0 + 256 + 256, "fv+0 elides both RGBA8 and depth loads");
        CHECK(g_bw_load == bw0 + 64, "bw_load counts only untouched stencil plane (64 B)");
        uint8_t px[256]; read_rgba8(&g_col, px);
        int ok = 1; for (int i = 0; i < 64; i++) ok &= (px[4*i] == 0 && px[4*i+1] == 255 && px[4*i+2] == 0 && px[4*i+3] == 128);
        CHECK(ok, "fv+0 DontCare readback is pixel-exact");

        // 3b. fa Float2 TRIANGLE_STRIP quad (* 2.0)
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), NULL, MTLClearColorMake(1, 0, 0, 1), 0.75);
        fp0 = g_fdc_passes; fb0 = g_fdc_load_bytes;
        S.nattr = 1; S.attr[0] = (va_st){.fmt = 0x16, .offset = 0, .stream = 0};
        S.nstream = 1; S.stream[0] = (vs_st){.stride = 8, .divisor = 0};
        S.vbuf[0] = (NVNbufferRange){(uint64_t)(uintptr_t)v_strip, 32};
        set_rt_cmd(&g_col, NULL);
        bind_prog_cmd(&p_agl);
        draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLE_STRIP, 0, 4);
        rp_end();
        CHECK(g_fdc_passes == fp0 + 1 && g_fdc_load_bytes == fb0 + 256, "fa Float2 TRIANGLE_STRIP elides RGBA8 load");
        read_rgba8(&g_col, px);
        ok = 1; for (int i = 0; i < 64; i++) ok &= (px[4*i] == 0 && px[4*i+1] == 255 && px[4*i+2] == 0 && px[4*i+3] == 128);
        CHECK(ok, "fa Float2 TRIANGLE_STRIP readback is pixel-exact");

        // 3c. fa Half2 indexed 6-vertex TRIANGLES quad
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), NULL, MTLClearColorMake(1, 0, 0, 1), 0.75);
        fp0 = g_fdc_passes; fb0 = g_fdc_load_bytes;
        S.nattr = 1; S.attr[0] = (va_st){.fmt = 0x11, .offset = 0, .stream = 0};
        S.nstream = 1; S.stream[0] = (vs_st){.stride = 4, .divisor = 0};
        S.vbuf[0] = (NVNbufferRange){(uint64_t)(uintptr_t)v_half, 16};
        set_rt_cmd(&g_col, NULL);
        bind_prog_cmd(&p_agl);
        draw_idx_cmd(NVN_DRAW_PRIMITIVE_TRIANGLES, NVN_INDEX_TYPE_UNSIGNED_SHORT, 6, (uint64_t)(uintptr_t)idx6);
        rp_end();
        CHECK(g_fdc_passes == fp0 + 1 && g_fdc_load_bytes == fb0 + 256, "fa Half2 indexed 6-vert TRIANGLES elides RGBA8 load");
        read_rgba8(&g_col, px);
        ok = 1; for (int i = 0; i < 64; i++) ok &= (px[4*i] == 0 && px[4*i+1] == 255 && px[4*i+2] == 0 && px[4*i+3] == 128);
        CHECK(ok, "fa Half2 indexed quad readback is pixel-exact");

        // 3d. fa UBO-Z updated inline via mtl_sub_update (z = 0.25 -> unclipped -> DontCare!)
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), NULL, MTLClearColorMake(1, 0, 0, 1), 0.75);
        fp0 = g_fdc_passes;
        float z_in = 0.25f;
        mtl_sub_update(&z_in, (uint64_t)(uintptr_t)(ubo + 4 + 2), 4);
        S.nattr = 1; S.attr[0] = (va_st){.fmt = 0x16, .offset = 0, .stream = 0};
        S.nstream = 1; S.stream[0] = (vs_st){.stride = 8, .divisor = 0};
        S.vbuf[0] = (NVNbufferRange){(uint64_t)(uintptr_t)v_strip, 32};
        S.ubo_set[0] = 1; S.ubo[0][0] = (p_bind_buf){.stage = 0, .index = 0, .addr = (uint64_t)(uintptr_t)ubo, .size = 64};
        set_rt_cmd(&g_col, NULL);
        bind_prog_cmd(&p_ubo);
        draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLE_STRIP, 0, 4);
        rp_end();
        CHECK(g_fdc_passes == fp0 + 1, "fa UBO-Z via inline mtl_sub_update (z=0.25) elides load");
        read_rgba8(&g_col, px);
        ok = 1; for (int i = 0; i < 64; i++) ok &= (px[4*i] == 0 && px[4*i+1] == 255 && px[4*i+2] == 0 && px[4*i+3] == 128);
        CHECK(ok, "fa UBO-Z readback is pixel-exact");

        // 3e. R16F target with omap=0x1 and chmask=0x1 (single-channel format!)
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_r16), NULL, MTLClearColorMake(0.125, 0, 0, 0), 0.75);
        fp0 = g_fdc_passes; fb0 = g_fdc_load_bytes;
        S.chmask.mask = 0x1u;
        set_rt_cmd(&g_r16, NULL);
        bind_prog_cmd(&p_r16);
        draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3);
        rp_end();
        CHECK(g_fdc_passes == fp0 + 1 && g_fdc_load_bytes == fb0 + 128, "R16F with omap=0x1 + chmask=0x1 elides load");
        __fp16 rpx[64]; read_r16f(&g_r16, rpx);
        ok = 1; for (int i = 0; i < 64; i++) ok &= ((float)rpx[i] == 0.75f);
        CHECK(ok, "R16F DontCare readback is exact (0.75)");

        // 3f. fa UBO clamped Z (z_kind == 3: min(max(u[1].z=5.0, u[2].x=0.0), u[2].y=0.5) = 0.5 -> unclipped -> DontCare!)
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), NULL, MTLClearColorMake(1, 0, 0, 1), 0.75);
        fp0 = g_fdc_passes;
        float cz_vals[4] = {5.0f, 0.0f, 0.5f, 0.0f};
        mtl_sub_update(&cz_vals[0], (uint64_t)(uintptr_t)(ubo + 4 + 2), 4);
        mtl_sub_update(&cz_vals[1], (uint64_t)(uintptr_t)(ubo + 8 + 0), 8);
        S.nattr = 1; S.attr[0] = (va_st){.fmt = 0x16, .offset = 0, .stream = 0};
        S.nstream = 1; S.stream[0] = (vs_st){.stride = 8, .divisor = 0};
        S.vbuf[0] = (NVNbufferRange){(uint64_t)(uintptr_t)v_strip, 32};
        S.ubo_set[0] = 1; S.ubo[0][0] = (p_bind_buf){.stage = 0, .index = 0, .addr = (uint64_t)(uintptr_t)ubo, .size = 64};
        set_rt_cmd(&g_col, NULL); bind_prog_cmd(&p_uclamp); draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLE_STRIP, 0, 4); rp_end();
        CHECK(g_fdc_passes == fp0 + 1, "fa UBO clamped Z (clamp(5,0,0.5)=0.5) elides load");
        read_rgba8(&g_col, px);
        ok = 1; for (int i = 0; i < 64; i++) ok &= (px[4*i] == 0 && px[4*i+1] == 255 && px[4*i+2] == 0 && px[4*i+3] == 128);
        CHECK(ok, "fa UBO clamped Z readback is pixel-exact");

        // 3g. Identity overwrite blend (blend_en=1 with ONE/ZERO/ADD) elides load and overwrites exactly
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), NULL, MTLClearColorMake(1, 0, 0, 1), 0.75);
        fp0 = g_fdc_passes;
        S.color.blend_en = 1;
        S.blend[0] = (blend_st){.target = 0, .src_rgb = NVN_BLEND_FUNC_ONE, .dst_rgb = NVN_BLEND_FUNC_ZERO,
                                .src_a = NVN_BLEND_FUNC_ONE, .dst_a = NVN_BLEND_FUNC_ZERO,
                                .eq_rgb = NVN_BLEND_EQUATION_ADD, .eq_a = NVN_BLEND_EQUATION_ADD};
        set_rt_cmd(&g_col, NULL); bind_prog_cmd(&p_vid); draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3); rp_end();
        CHECK(g_fdc_passes == fp0 + 1, "identity overwrite blend (ONE/ZERO/ADD) elides load");
        read_rgba8(&g_col, px);
        ok = 1; for (int i = 0; i < 64; i++) ok &= (px[4*i] == 0 && px[4*i+1] == 255 && px[4*i+2] == 0 && px[4*i+3] == 128);
        CHECK(ok, "identity overwrite blend readback is pixel-exact");
    }

    // --- 4. Negative soundness tests (NONE of these may trigger g_fdc_passes!) ---
    {
        uint8_t px[256];
        // 4a. Blending enabled
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), NULL, MTLClearColorMake(1, 0, 0, 1), 0.75);
        uint64_t fp0 = g_fdc_passes;
        S.color.blend_en = 1; S.blend[0] = (blend_st){.target = 0, .src_rgb = 5, .dst_rgb = 6, .src_a = 2, .dst_a = 1, .eq_rgb = 1, .eq_a = 1};
        set_rt_cmd(&g_col, NULL); bind_prog_cmd(&p_vid); draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3); rp_end();
        CHECK(g_fdc_passes == fp0, "blending enabled blocks DontCare");
        read_rgba8(&g_col, px);
        CHECK(px[0] >= 126 && px[0] <= 129 && px[1] >= 126 && px[1] <= 129, "blending preserves destination red (50/50 blend)");

        // 4b. Partial channel mask (0x7 on RGBA8 -> alpha must be preserved at 255!)
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), NULL, MTLClearColorMake(1, 0, 0, 1), 0.75);
        fp0 = g_fdc_passes; S.chmask.mask = 0x7u;
        set_rt_cmd(&g_col, NULL); bind_prog_cmd(&p_vid); draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3); rp_end();
        CHECK(g_fdc_passes == fp0, "partial chmask blocks DontCare");
        read_rgba8(&g_col, px);
        CHECK(px[1] == 255 && px[3] == 255, "partial chmask preserves seeded alpha=255");

        // 4c. Partial scissor (4x8)
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), NULL, MTLClearColorMake(1, 0, 0, 1), 0.75);
        fp0 = g_fdc_passes; R.has_sc = 1; R.sc = (p_scissor){0, 0, 4, 8};
        set_rt_cmd(&g_col, NULL); bind_prog_cmd(&p_vid); draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3); rp_end();
        CHECK(g_fdc_passes == fp0, "partial scissor blocks DontCare");
        read_rgba8(&g_col, px);
        CHECK(px[0] == 0 && px[1] == 255 && px[4 * 7] == 255 && px[4 * 7 + 1] == 0, "partial scissor preserves outside pixels");

        // 4d. Partial viewport (4x8)
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), NULL, MTLClearColorMake(1, 0, 0, 1), 0.75);
        fp0 = g_fdc_passes; S.has_vp = 1; S.vp[0][0] = 0; S.vp[0][1] = 0; S.vp[0][2] = 4; S.vp[0][3] = 8; S.dr[0] = 0; S.dr[1] = 1;
        set_rt_cmd(&g_col, NULL); bind_prog_cmd(&p_vid); draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3); rp_end();
        CHECK(g_fdc_passes == fp0, "partial viewport blocks DontCare");
        read_rgba8(&g_col, px);
        CHECK(px[0] == 0 && px[1] == 255 && px[4 * 7] == 255 && px[4 * 7 + 1] == 0, "partial viewport preserves outside pixels");

        // 4e. Fragment may_discard
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), NULL, MTLClearColorMake(1, 0, 0, 1), 0.75);
        fp0 = g_fdc_passes;
        set_rt_cmd(&g_col, NULL); bind_prog_cmd(&p_disc_fs); draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3); rp_end();
        CHECK(g_fdc_passes == fp0, "fs may_discard blocks DontCare");
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "may_discard submission completes");

        // 4f. Depth test LESS
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), tex_mtl(&g_dep), MTLClearColorMake(1, 0, 0, 1), 0.1);
        fp0 = g_fdc_passes; S.ds = (ds_st){.dt = 1, .dw = 1, .df = NVN_DEPTH_FUNC_LESS};
        set_rt_cmd(&g_col, &g_dep); bind_prog_cmd(&p_vid); draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3); rp_end();
        CHECK(g_fdc_passes == fp0, "depth test LESS blocks DontCare");
        read_rgba8(&g_col, px);
        CHECK(px[0] == 255 && px[1] == 0, "depth test LESS rejects z=0.25 against 0.1 and preserves red");

        // 4g. Culled winding (CW quad with cull=BACK, front=CCW) + fv+0 with cull=FRONT
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), NULL, MTLClearColorMake(1, 0, 0, 1), 0.75);
        fp0 = g_fdc_passes;
        S.poly.cull = NVN_FACE_BACK; S.poly.front = NVN_FRONT_FACE_CCW;
        S.nattr = 1; S.attr[0] = (va_st){.fmt = 0x16, .offset = 0, .stream = 0};
        S.nstream = 1; S.stream[0] = (vs_st){.stride = 8, .divisor = 0};
        S.vbuf[0] = (NVNbufferRange){(uint64_t)(uintptr_t)v_cw, 32};
        set_rt_cmd(&g_col, NULL); bind_prog_cmd(&p_agl); draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLE_STRIP, 0, 4); rp_end();
        CHECK(g_fdc_passes == fp0, "backface-culled CW strip blocks DontCare");
        read_rgba8(&g_col, px);
        CHECK(px[0] == 255 && px[1] == 0, "culled CW strip preserves red background");

        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), NULL, MTLClearColorMake(1, 0, 0, 1), 0.75);
        fp0 = g_fdc_passes; S.poly.cull = NVN_FACE_FRONT; S.poly.front = NVN_FRONT_FACE_CCW;
        set_rt_cmd(&g_col, NULL); bind_prog_cmd(&p_vid); draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3); rp_end();
        CHECK(g_fdc_passes == fp0, "frontface-culled fv+0 blocks DontCare");
        read_rgba8(&g_col, px);
        CHECK(px[0] == 255 && px[1] == 0, "culled fv+0 preserves red background");

        // 4h. Z-clipped UBO-Z (z = 2.0 without depth clamp)
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), NULL, MTLClearColorMake(1, 0, 0, 1), 0.75);
        fp0 = g_fdc_passes;
        float z_out = 2.0f; mtl_sub_update(&z_out, (uint64_t)(uintptr_t)(ubo + 4 + 2), 4);
        S.nattr = 1; S.attr[0] = (va_st){.fmt = 0x16, .offset = 0, .stream = 0};
        S.nstream = 1; S.stream[0] = (vs_st){.stride = 8, .divisor = 0};
        S.vbuf[0] = (NVNbufferRange){(uint64_t)(uintptr_t)v_strip, 32};
        S.ubo_set[0] = 1; S.ubo[0][0] = (p_bind_buf){.stage = 0, .index = 0, .addr = (uint64_t)(uintptr_t)ubo, .size = 64};
        set_rt_cmd(&g_col, NULL); bind_prog_cmd(&p_ubo); draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLE_STRIP, 0, 4); rp_end();
        CHECK(g_fdc_passes == fp0, "Z-clipped UBO-Z=2.0 blocks DontCare");
        read_rgba8(&g_col, px);
        CHECK(px[0] == 255 && px[1] == 0, "Z-clipped draw preserves red background");

        // 4h2. Clamped UBO-Z outside clip range (clamp(5, 1.5, 2.0) = 2.0 -> clipped -> MUST NOT fire!)
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), NULL, MTLClearColorMake(1, 0, 0, 1), 0.75);
        fp0 = g_fdc_passes;
        float cz_out[3] = {5.0f, 1.5f, 2.0f};
        mtl_sub_update(&cz_out[0], (uint64_t)(uintptr_t)(ubo + 4 + 2), 4);
        mtl_sub_update(&cz_out[1], (uint64_t)(uintptr_t)(ubo + 8 + 0), 8);
        S.nattr = 1; S.attr[0] = (va_st){.fmt = 0x16, .offset = 0, .stream = 0};
        S.nstream = 1; S.stream[0] = (vs_st){.stride = 8, .divisor = 0};
        S.vbuf[0] = (NVNbufferRange){(uint64_t)(uintptr_t)v_strip, 32};
        S.ubo_set[0] = 1; S.ubo[0][0] = (p_bind_buf){.stage = 0, .index = 0, .addr = (uint64_t)(uintptr_t)ubo, .size = 64};
        set_rt_cmd(&g_col, NULL); bind_prog_cmd(&p_uclamp); draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLE_STRIP, 0, 4); rp_end();
        CHECK(g_fdc_passes == fp0, "Z-clipped clamped UBO-Z=2.0 blocks DontCare");
        read_rgba8(&g_col, px);
        CHECK(px[0] == 255 && px[1] == 0, "Z-clipped clamped draw preserves red background");

        // 4i. Partial triangle (missing (1, 1) corner)
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), NULL, MTLClearColorMake(1, 0, 0, 1), 0.75);
        fp0 = g_fdc_passes;
        S.nattr = 1; S.attr[0] = (va_st){.fmt = 0x16, .offset = 0, .stream = 0};
        S.nstream = 1; S.stream[0] = (vs_st){.stride = 8, .divisor = 0};
        S.vbuf[0] = (NVNbufferRange){(uint64_t)(uintptr_t)v_part, 24};
        set_rt_cmd(&g_col, NULL); bind_prog_cmd(&p_agl); draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3); rp_end();
        CHECK(g_fdc_passes == fp0, "partial triangle blocks DontCare");
        read_rgba8(&g_col, px);
        CHECK(px[4 * 7] == 255 && px[4 * 7 + 1] == 0, "partial triangle preserves uncovered top-right pixel");

        // 4j. Disjoint 2-triangle slit (covers 4 corners split across gap -> MUST NOT fire!)
        mtl_set_frame(++frame); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        seed_targets(tex_mtl(&g_col), NULL, MTLClearColorMake(1, 0, 0, 1), 0.75);
        fp0 = g_fdc_passes;
        S.nattr = 1; S.attr[0] = (va_st){.fmt = 0x16, .offset = 0, .stream = 0};
        S.nstream = 1; S.stream[0] = (vs_st){.stride = 8, .divisor = 0};
        S.vbuf[0] = (NVNbufferRange){(uint64_t)(uintptr_t)v_slit, 48};
        set_rt_cmd(&g_col, NULL); bind_prog_cmd(&p_agl); draw_arr_cmd(NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 6); rp_end();
        CHECK(g_fdc_passes == fp0, "slit 2-triangle draw without shared diagonal blocks DontCare");
        read_rgba8(&g_col, px);
        CHECK(px[4 * (4 * 8 + 4)] == 255 && px[4 * (4 * 8 + 4) + 1] == 0, "slit 2-triangle draw preserves center gap");
    }

    mtl_pool_del(pool);
    mtl_drain();
    free(pool);
    printf("LOAD_DC %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
