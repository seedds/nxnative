// Verify unwritten color RT elision (DM_NVN_COLOR_NEED) and draw_color_writes && semantics:
// 1. Default-on (unset): wm==0 color RT with depth attached is omitted from the render pass (no load/store, pixel preserved).
// 2. Fragment shader with color_mask==0 (no color output) omits the bound color RT.
// 3. Pending OP_CLEAR_COLOR on a color RT is NEVER omitted even when draws have wm==0 (pixel cleared).
// 4. Mid-pass chmask enable (wm==0 on draw 1, wm==0xf on draw 2) keeps the color RT attached and writes it.
// 5. Partial MRT: slot 0 written, slot 1 unwritten -> omits slot 1 only, preserves slot 1 and writes slot 0.
// 6. Explicit DM_NVN_COLOR_NEED=0 disables elision (keeps color0 attached).
// 7. Explicit DM_NVN_COLOR_NEED=1 enables elision (omits color0).
// 8. Remapped outputs (g_pso_lmap != NULL) bail out so physical slot 0 is kept and written.
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

static tex_t color0 = {.magic=MAGIC('T','E','X',0), .serial=99601};
static tex_t color1 = {.magic=MAGIC('T','E','X',0), .serial=99602};
static tex_t depth  = {.magic=MAGIC('T','E','X',0), .serial=99603};
static prog_t prog_c0    = {.serial=99604};
static prog_t prog_noc   = {.serial=99605};

static void seed_targets(void) {
    MTL4RenderPassDescriptor *p = [MTL4RenderPassDescriptor new];
    p.colorAttachments[0].texture = tex_mtl(&color0);
    p.colorAttachments[0].loadAction = MTLLoadActionClear;
    p.colorAttachments[0].storeAction = MTLStoreActionStore;
    p.colorAttachments[0].clearColor = MTLClearColorMake(0.25, 0.5, 0.75, 1.0);
    p.colorAttachments[1].texture = tex_mtl(&color1);
    p.colorAttachments[1].loadAction = MTLLoadActionClear;
    p.colorAttachments[1].storeAction = MTLStoreActionStore;
    p.colorAttachments[1].clearColor = MTLClearColorMake(0.75, 0.25, 0.5, 1.0);
    p.depthAttachment.texture = p.stencilAttachment.texture = tex_mtl(&depth);
    p.depthAttachment.loadAction = p.stencilAttachment.loadAction = MTLLoadActionClear;
    p.depthAttachment.storeAction = p.stencilAttachment.storeAction = MTLStoreActionStore;
    p.depthAttachment.clearDepth = 1.0; p.stencilAttachment.clearStencil = 0;
    enc_r_end(enc_r_begin(p));
}

static void readback_rgba(tex_t *t, uint8_t out[4]) {
    id<MTLBuffer> b = [g_dev newBufferWithLength:256 options:MTLResourceStorageModeShared];
    [blit() copyFromTexture:tex_mtl(t) sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0)
                 sourceSize:MTLSizeMake(8,8,1) toBuffer:b destinationOffset:0 destinationBytesPerRow:32 destinationBytesPerImage:256];
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "GPU submission completes");
    CHECK(!mtl_last_commit_error(), "GPU submission has no error");
    memcpy(out, b.contents, 4);
}

static int px_eq(const uint8_t a[4], uint8_t r, uint8_t g, uint8_t b, uint8_t al) {
    return abs((int)a[0] - r) <= 1 && abs((int)a[1] - g) <= 1 && abs((int)a[2] - b) <= 1 && abs((int)a[3] - al) <= 1;
}

int main(void) { @autoreleasepool {
    unsetenv("DM_NVN_COLOR_NEED");
    mtl_init();
    color0.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D, .format=NVN_FORMAT_RGBA8, .width=8, .height=8, .depth=1, .levels=1, .samples=1};
    color1.d = color0.d;
    depth.d  = color0.d; depth.d.format = NVN_FORMAT_DEPTH32F_STENCIL8;
    id<MTLTexture> mt0 = [g_dev newTextureWithDescriptor:tex_desc(&color0, 0)];
    id<MTLTexture> mt1 = [g_dev newTextureWithDescriptor:tex_desc(&color1, 0)];
    id<MTLTexture> mtd = [g_dev newTextureWithDescriptor:tex_desc(&depth, 0)];
    CHECK(mt0 && mt1 && mtd, "test textures allocate"); if (!mt0 || !mt1 || !mtd) return 1;
    res_add(mt0); serial_put(color0.serial, mt0);
    res_add(mt1); serial_put(color1.serial, mt1);
    res_add(mtd); serial_put(depth.serial, mtd);

    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
         "vertex float4 v(uint n[[vertex_id]]){float2 p[3]={float2(-1,-1),float2(3,-1),float2(-1,3)};return float4(p[n],0.5,1);}\n"
         "fragment float4 f_red(){return float4(1,0,0,1);}\n"
         "fragment void f_none(){}\n" options:nil error:&err];
    CHECK(lib != nil, "test shaders compile"); if (!lib) return 1;

    NvProg *p0 = [NvProg new]; p0->sh[0] = [NvShader new]; p0->sh[1] = [NvShader new];
    p0->sh[0]->fn = [lib newFunctionWithName:@"v"]; p0->sh[1]->fn = [lib newFunctionWithName:@"f_red"];
    p0->sh[1]->stage = 1; p0->sh[1]->rf.color_known = 1; p0->sh[1]->rf.color_mask = 1;
    serial_put(prog_c0.serial, p0);

    NvProg *pn = [NvProg new]; pn->sh[0] = p0->sh[0]; pn->sh[1] = [NvShader new];
    pn->sh[1]->fn = [lib newFunctionWithName:@"f_none"];
    pn->sh[1]->stage = 1; pn->sh[1]->rf.color_known = 1; pn->sh[1]->rf.color_mask = 0;
    serial_put(prog_noc.serial, pn);

    static uint64_t frame = 1;
    uint8_t px[4];

    // Case 1: wm==0 with depth attached -> color0 omitted, load bytes drop, pixel preserved
    {
        mtl_set_frame(frame++); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); seed_targets();
        S.ds = (ds_st){.dt=1, .dw=1, .df=NVN_DEPTH_FUNC_LESS};
        S.chmask.mask = 0;
        struct { op_hdr rth; p_set_rt rt; op_hdr prh; p_bind_program pr; op_hdr dh; p_draw d; op_hdr end; } c = {0};
        c.rth = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
        c.rt = (p_set_rt){.n=1, .depth=&depth}; c.rt.color[0] = &color0;
        c.prh = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
        c.pr = (p_bind_program){&prog_c0, 3};
        c.dh = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
        c.d = (p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3};
        c.end = (op_hdr){OP_END, sizeof(op_hdr)};
        uint64_t cn0 = g_cn_slots;
        mtl_exec((const uint8_t *)&c);
        CHECK(g_pass.color_omit == 1 && g_pass.cfmt[0] == 0 && g_cn_slots == cn0 + 1, "case1: wm==0 omits color0");
        rp_end();
        readback_rgba(&color0, px);
        CHECK(px_eq(px, 64, 128, 191, 255), "case1: color0 pixel preserved");
    }

    // Case 2: fs color_mask==0 (with chmask==0xffffffff) -> color0 omitted, pixel preserved
    {
        mtl_set_frame(frame++); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); seed_targets();
        S.ds = (ds_st){.dt=1, .dw=1, .df=NVN_DEPTH_FUNC_LESS};
        struct { op_hdr rth; p_set_rt rt; op_hdr prh; p_bind_program pr; op_hdr dh; p_draw d; op_hdr end; } c = {0};
        c.rth = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
        c.rt = (p_set_rt){.n=1, .depth=&depth}; c.rt.color[0] = &color0;
        c.prh = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
        c.pr = (p_bind_program){&prog_noc, 3};
        c.dh = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
        c.d = (p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3};
        c.end = (op_hdr){OP_END, sizeof(op_hdr)};
        mtl_exec((const uint8_t *)&c);
        CHECK(g_pass.color_omit == 1 && g_pass.cfmt[0] == 0, "case2: fs color_mask==0 omits color0");
        rp_end();
        readback_rgba(&color0, px);
        CHECK(px_eq(px, 64, 128, 191, 255), "case2: color0 pixel preserved");
    }

    // Case 3: Pending OP_CLEAR_COLOR with wm==0 draw -> color0 MUST NOT be omitted; clear lands
    {
        mtl_set_frame(frame++); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); seed_targets();
        S.ds = (ds_st){.dt=1, .dw=1, .df=NVN_DEPTH_FUNC_LESS};
        S.chmask.mask = 0;
        struct { op_hdr rth; p_set_rt rt; op_hdr clh; p_clear_color cl; op_hdr prh; p_bind_program pr; op_hdr dh; p_draw d; op_hdr end; } c = {0};
        c.rth = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
        c.rt = (p_set_rt){.n=1, .depth=&depth}; c.rt.color[0] = &color0;
        c.clh = (op_hdr){OP_CLEAR_COLOR, sizeof(op_hdr) + sizeof(p_clear_color)};
        c.cl = (p_clear_color){.index=0, .mask=0xf, .rgba={0.0f, 1.0f, 0.0f, 1.0f}};
        c.prh = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
        c.pr = (p_bind_program){&prog_c0, 3};
        c.dh = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
        c.d = (p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3};
        c.end = (op_hdr){OP_END, sizeof(op_hdr)};
        mtl_exec((const uint8_t *)&c);
        CHECK(g_pass.color_omit == 0 && g_pass.cfmt[0] != 0, "case3: pending ClearColor keeps color0");
        rp_end();
        readback_rgba(&color0, px);
        CHECK(px_eq(px, 0, 255, 0, 255), "case3: color0 cleared to green");
    }

    // Case 4: Mid-pass chmask change (draw1 wm==0, draw2 wm==0xf) -> keeps color0, draw2 writes red
    {
        mtl_set_frame(frame++); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); seed_targets();
        S.ds = (ds_st){.dt=1, .dw=1, .df=NVN_DEPTH_FUNC_LEQUAL};
        S.chmask.mask = 0;
        uint8_t buf[1024] __attribute__((aligned(8)));
        size_t off = 0; memset(buf, 0, sizeof buf);
        #define EMIT(OP, VAL) do { size_t z = (sizeof(op_hdr) + sizeof(VAL) + 7) & ~7ull; op_hdr _h = {(OP), (uint32_t)z}; memcpy(buf + off, &_h, sizeof _h); memcpy(buf + off + sizeof _h, &(VAL), sizeof(VAL)); off += z; } while (0)
        p_set_rt rt = {.n=1, .depth=&depth}; rt.color[0] = &color0;
        p_bind_program pr = {&prog_c0, 3};
        p_draw d1 = {NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3};
        p_bind_state st = {0}; st.kind = 2; chmask_st cm = {.mask = 0xffffffffu}; memcpy(st.bytes, &cm, sizeof cm);
        p_draw d2 = {NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3};
        EMIT(OP_SET_RT, rt);
        EMIT(OP_BIND_PROGRAM, pr);
        EMIT(OP_DRAW, d1);
        EMIT(OP_BIND_STATE, st);
        EMIT(OP_DRAW, d2);
        op_hdr endh = {OP_END, sizeof(op_hdr)}; memcpy(buf + off, &endh, sizeof endh);
        #undef EMIT
        mtl_exec(buf);
        CHECK(g_pass.color_omit == 0 && g_pass.cfmt[0] != 0, "case4: mid-pass chmask enable keeps color0");
        rp_end();
        readback_rgba(&color0, px);
        CHECK(px_eq(px, 255, 0, 0, 255), "case4: draw2 wrote red to color0");
    }

    // Case 5: Partial MRT (slot 0 written, slot 1 unwritten) -> omits slot 1 only
    {
        mtl_set_frame(frame++); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); seed_targets();
        S.ds = (ds_st){.dt=1, .dw=1, .df=NVN_DEPTH_FUNC_LESS};
        struct { op_hdr rth; p_set_rt rt; op_hdr prh; p_bind_program pr; op_hdr dh; p_draw d; op_hdr end; } c = {0};
        c.rth = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
        c.rt = (p_set_rt){.n=2, .depth=&depth}; c.rt.color[0] = &color0; c.rt.color[1] = &color1;
        c.prh = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
        c.pr = (p_bind_program){&prog_c0, 3};
        c.dh = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
        c.d = (p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3};
        c.end = (op_hdr){OP_END, sizeof(op_hdr)};
        mtl_exec((const uint8_t *)&c);
        CHECK(g_pass.color_omit == 2 && g_pass.cfmt[0] != 0 && g_pass.cfmt[1] == 0, "case5: partial MRT omits slot 1 only");
        rp_end();
        uint8_t px0[4], px1[4];
        readback_rgba(&color0, px0);
        mtl_set_frame(frame++); mtl_sub_begin();
        readback_rgba(&color1, px1);
        CHECK(px_eq(px0, 255, 0, 0, 255), "case5: color0 written red");
        CHECK(px_eq(px1, 191, 64, 128, 255), "case5: color1 preserved");
    }

    // Case 6: Explicit DM_NVN_COLOR_NEED=0 keeps unwritten color0 attached
    {
        setenv("DM_NVN_COLOR_NEED", "0", 1); g_cn_mode = -1;
        mtl_set_frame(frame++); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); seed_targets();
        S.ds = (ds_st){.dt=1, .dw=1, .df=NVN_DEPTH_FUNC_LESS};
        S.chmask.mask = 0;
        struct { op_hdr rth; p_set_rt rt; op_hdr prh; p_bind_program pr; op_hdr dh; p_draw d; op_hdr end; } c = {0};
        c.rth = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
        c.rt = (p_set_rt){.n=1, .depth=&depth}; c.rt.color[0] = &color0;
        c.prh = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
        c.pr = (p_bind_program){&prog_c0, 3};
        c.dh = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
        c.d = (p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3};
        c.end = (op_hdr){OP_END, sizeof(op_hdr)};
        mtl_exec((const uint8_t *)&c);
        CHECK(g_pass.color_omit == 0 && g_pass.cfmt[0] != 0, "case6: DM_NVN_COLOR_NEED=0 keeps color0");
        rp_end();
        readback_rgba(&color0, px);
        CHECK(px_eq(px, 64, 128, 191, 255), "case6: color0 pixel preserved");
    }

    // Case 7: Explicit DM_NVN_COLOR_NEED=1 omits unwritten color0
    {
        setenv("DM_NVN_COLOR_NEED", "1", 1); g_cn_mode = -1;
        mtl_set_frame(frame++); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); seed_targets();
        S.ds = (ds_st){.dt=1, .dw=1, .df=NVN_DEPTH_FUNC_LESS};
        S.chmask.mask = 0;
        struct { op_hdr rth; p_set_rt rt; op_hdr prh; p_bind_program pr; op_hdr dh; p_draw d; op_hdr end; } c = {0};
        c.rth = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
        c.rt = (p_set_rt){.n=1, .depth=&depth}; c.rt.color[0] = &color0;
        c.prh = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
        c.pr = (p_bind_program){&prog_c0, 3};
        c.dh = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
        c.d = (p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3};
        c.end = (op_hdr){OP_END, sizeof(op_hdr)};
        mtl_exec((const uint8_t *)&c);
        CHECK(g_pass.color_omit == 1 && g_pass.cfmt[0] == 0, "case7: DM_NVN_COLOR_NEED=1 omits color0");
        rp_end();
        readback_rgba(&color0, px);
        CHECK(px_eq(px, 64, 128, 191, 255), "case7: color0 pixel preserved");
    }

    // Case 8: Remapped outputs (g_pso_lmap != NULL) must NOT omit physical slot 0
    {
        static const uint8_t lmap[8] = {1, 255, 255, 255, 255, 255, 255, 255};
        prog_t prog_remap = {.serial = 99606};
        NvProg *pr = [NvProg new]; pr->sh[0] = p0->sh[0]; pr->sh[1] = [NvShader new];
        pr->sh[1]->fn = p0->sh[1]->fn; pr->sh[1]->stage = 1; pr->sh[1]->rf.color_known = 1; pr->sh[1]->rf.color_mask = 2;
        serial_put(prog_remap.serial, pr);
        mtl_set_frame(frame++); state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin(); seed_targets();
        S.ds = (ds_st){.dt=1, .dw=1, .df=NVN_DEPTH_FUNC_LESS};
        S.chmask.mask &= ~0xfu;
        g_pso_lmap = lmap; g_pso_fsfn = pr->sh[1]->fn;
        struct { op_hdr rth; p_set_rt rt; op_hdr prh; p_bind_program pr; op_hdr dh; p_draw d; op_hdr end; } c = {0};
        c.rth = (op_hdr){OP_SET_RT, sizeof(op_hdr) + sizeof(p_set_rt)};
        c.rt = (p_set_rt){.n=1, .depth=&depth}; c.rt.color[0] = &color0;
        c.prh = (op_hdr){OP_BIND_PROGRAM, sizeof(op_hdr) + sizeof(p_bind_program)};
        c.pr = (p_bind_program){&prog_remap, 3};
        c.dh = (op_hdr){OP_DRAW, sizeof(op_hdr) + sizeof(p_draw)};
        c.d = (p_draw){NVN_DRAW_PRIMITIVE_TRIANGLES, 0, 3};
        c.end = (op_hdr){OP_END, sizeof(op_hdr)};
        mtl_exec((const uint8_t *)&c);
        CHECK(g_pass.color_omit == 0 && g_pass.cfmt[0] != 0, "case8: g_pso_lmap keeps remapped color0");
        rp_end();
        readback_rgba(&color0, px);
        CHECK(px_eq(px, 255, 0, 0, 255), "case8: remapped color0 written red");
    }

    printf("t_color_need: %d/%d checks passed\n", checks - failed, checks);
    return failed ? 1 : 0;
} }
