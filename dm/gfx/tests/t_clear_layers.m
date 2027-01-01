// A clear covers every layer of the bound render target view, as NVN's does, not only the layer a pass that is not layered attaches.
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

enum { W = 4, OLD_D = 0x3f400000, NEW_D = 0x3e800000, OLD_C = 0x11223344, NEW_C = 0x80808080 };   // depth .75 → .25; RGBA8 → 0.5 in every channel

typedef struct { uint8_t p[4096]; size_t n; } op_chain;
static void emit_op(op_chain *c, unsigned op, const void *a, size_t n) {
    size_t sz = (8 + n + 7) & ~7ull; if (c->n + sz > sizeof c->p) abort();
    op_hdr h = {op, (uint32_t)sz}; memcpy(c->p + c->n, &h, 8);
    if (n) memcpy(c->p + c->n + 8, a, n); c->n += sz;
}
static void run_chain(op_chain *c) {
    emit_op(c, OP_END, NULL, 0);
    state_reset(); memset(&R, 0, sizeof R);
    mtl_sub_begin(); mtl_exec(c->p); mtl_sub_commit(); mtl_drain();
    CHECK(!mtl_last_commit_error(), "layered pass replay completes without GPU error");
}

static void test_layered_pass_view_bounds(id<MTLCommandQueue> queue) {
    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct L { float4 p [[position]]; uint l [[render_target_array_index]]; };\n"
        "vertex L vl(uint i [[vertex_id]]) { float2 p[3]={float2(-1,-1),float2(3,-1),float2(-1,3)}; return {float4(p[i],0,1),0u}; }\n"
        "fragment float4 blue() { return float4(0,0,1,1); }\n" options:nil error:&err];
    CHECK(lib != nil, "layered test shaders compile"); if (!lib) return;
    prog_t pg = {.serial = 99550};
    NvProg *pr = [NvProg new]; pr->sh[0] = [NvShader new]; pr->sh[1] = [NvShader new];
    pr->sh[0]->fn = [lib newFunctionWithName:@"vl"]; pr->sh[0]->layer_out = 1;
    pr->sh[1]->fn = [lib newFunctionWithName:@"blue"]; pr->sh[1]->stage = 1;
    pr->sh[1]->rf.color_known = 1; pr->sh[1]->rf.color_mask = 1;
    serial_put(pg.serial, pr);

    // 1. Deferred single-slice ClearTexture adopted into a layer_out render pass must not corrupt
    //    untouched slices when the attachment view restricts the layer count (via nlayers or 2D target).
    for (int mode = 0; mode < 2; mode++) {
        tex_t t = {.magic = MAGIC('T','E','X',0), .serial = 99560 + (unsigned)mode};
        t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D_ARRAY, .format = NVN_FORMAT_RGBA8,
                            .width = 8, .height = 8, .depth = 2, .levels = 1, .samples = 1};
        nvn_tex_layout(&t.d, &t.L);
        MTLTextureDescriptor *d = tex_desc(&t, 0); d.usage |= MTLTextureUsageRenderTarget;
        id<MTLTexture> mt = [g_dev newTextureWithDescriptor:d];
        CHECK(mt != nil && mt.arrayLength == 2, "2-slice array target allocates"); if (!mt) continue;
        res_add(mt); mtl_tex_init(&t); serial_put(t.serial, mt);

        p_clear_tex init = {.tex = &t, .r = {0, 0, 0, 8, 8, 2}, .mask = 0xf, .c.f = {0, 1, 0, 1}};
        p_clear_tex clear0 = {.tex = &t, .r = {0, 0, 0, 8, 8, 1}, .mask = 0xf, .c.f = {1, 0, 0, 1}};
        p_set_rt rt = {.n = 1, .color = {&t}, .has_cview = {1}};
        if (mode == 0) rt.cview[0] = (view_t){.set_layers = 1, .min_layer = 0, .nlayers = 1};
        else rt.cview[0] = (view_t){.set_target = 1, .target = NVN_TEXTURE_TARGET_2D};
        p_bind_program bp = {.prog = &pg, .stages = 3};
        p_scissor left = {.w = 4, .h = 8};
        p_draw tri = {.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .count = 3, .instances = 1};

        uint64_t taken0 = g_lc_taken;
        op_chain c = {0};
        emit_op(&c, OP_CLEAR_TEX, &init, sizeof init);
        emit_op(&c, OP_CLEAR_TEX, &clear0, sizeof clear0);
        emit_op(&c, OP_SET_RT, &rt, sizeof rt);
        emit_op(&c, OP_BIND_PROGRAM, &bp, sizeof bp);
        emit_op(&c, OP_SCISSOR, &left, sizeof left);
        emit_op(&c, OP_DRAW, &tri, sizeof tri);
        run_chain(&c);
        if (lc_on()) CHECK(g_lc_taken > taken0, mode == 0 ? "single-slice ClearTexture adopted via nlayers view" : "single-slice ClearTexture adopted via 2D target view");

        id<MTLBuffer> out = [g_dev newBufferWithLength:4096 options:MTLResourceStorageModeShared];
        CHECK(out != nil, "layered pass readback buffer allocates");
        if (out) {
            id<MTLCommandBuffer> cb = [queue commandBuffer]; id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
            for (int s = 0; s < 2; s++)
                [b copyFromTexture:mt sourceSlice:s sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1)
                          toBuffer:out destinationOffset:(NSUInteger)(s * 2048) destinationBytesPerRow:256 destinationBytesPerImage:2048];
            [b endEncoding]; [cb commit]; [cb waitUntilCompleted];
            CHECK(cb.status == MTLCommandBufferStatusCompleted, "layered pass view bounds readback completes");
            const uint8_t *px = out.contents;
            int bad0 = 0, bad1 = 0;
            for (int y = 0; y < 8; y++) for (int x = 0; x < 8; x++) {
                const uint8_t *p = px + y * 256 + x * 4;
                bad0 += p[0] != (x >= 4 ? 255 : 0) || p[1] != 0 || p[2] != (x < 4 ? 255 : 0) || p[3] != 255;
                bad1 += p[2048] != 0 || p[2049] != 255 || p[2050] != 0 || p[2051] != 255;
            }
            CHECK(!bad0 && !bad1, mode == 0 ? "deferred single-slice clear in layer_out pass preserves slice 1 (nlayers=1)"
                                            : "deferred single-slice clear in layer_out pass preserves slice 1 (2D target view)");
        }
        mtl_tex_release(&t);
    }

    // 2. Mismatched layer counts in a layer_out pass: a 2-layer cleared color target paired with a
    //    1-layer depth target must still clear both color layers (standalone clear) while clamping
    //    the layered pass extent to 1 layer.
    {
        tex_t col = {.magic = MAGIC('T','E','X',0), .serial = 99562};
        col.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D_ARRAY, .format = NVN_FORMAT_RGBA8,
                              .width = 8, .height = 8, .depth = 2, .levels = 1, .samples = 1};
        nvn_tex_layout(&col.d, &col.L);
        tex_t dep = {.magic = MAGIC('T','E','X',0), .serial = 99563};
        dep.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_DEPTH32F,
                              .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&dep.d, &dep.L);
        MTLTextureDescriptor *cd = tex_desc(&col, 0); cd.usage |= MTLTextureUsageRenderTarget;
        MTLTextureDescriptor *dd = tex_desc(&dep, 0); dd.usage |= MTLTextureUsageRenderTarget;
        id<MTLTexture> mcol = [g_dev newTextureWithDescriptor:cd], mdep = [g_dev newTextureWithDescriptor:dd];
        CHECK(mcol && mdep, "mismatched-layer targets allocate");
        if (mcol && mdep) {
            res_add(mcol); mtl_tex_init(&col); serial_put(col.serial, mcol);
            res_add(mdep); mtl_tex_init(&dep); serial_put(dep.serial, mdep);
            p_clear_tex init = {.tex = &col, .r = {0, 0, 0, 8, 8, 2}, .mask = 0xf, .c.f = {0, 1, 0, 1}};
            p_set_rt rt = {.n = 1, .color = {&col}, .depth = &dep};
            p_clear_color red = {.index = 0, .mask = 0xf, .rgba = {1, 0, 0, 1}};
            p_bind_program bp = {.prog = &pg, .stages = 3};
            p_scissor left = {.w = 4, .h = 8};
            p_draw tri = {.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .count = 3, .instances = 1};

            op_chain c = {0};
            emit_op(&c, OP_CLEAR_TEX, &init, sizeof init);
            emit_op(&c, OP_SET_RT, &rt, sizeof rt);
            emit_op(&c, OP_CLEAR_COLOR, &red, sizeof red);
            emit_op(&c, OP_BIND_PROGRAM, &bp, sizeof bp);
            emit_op(&c, OP_SCISSOR, &left, sizeof left);
            emit_op(&c, OP_DRAW, &tri, sizeof tri);
            run_chain(&c);

            id<MTLBuffer> out = [g_dev newBufferWithLength:4096 options:MTLResourceStorageModeShared];
            CHECK(out != nil, "mismatched layer_out readback buffer allocates");
            if (out) {
                id<MTLCommandBuffer> cb = [queue commandBuffer]; id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
                for (int s = 0; s < 2; s++)
                    [b copyFromTexture:mcol sourceSlice:s sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(8,8,1)
                              toBuffer:out destinationOffset:(NSUInteger)(s * 2048) destinationBytesPerRow:256 destinationBytesPerImage:2048];
                [b endEncoding]; [cb commit]; [cb waitUntilCompleted];
                const uint8_t *px = out.contents;
                int bad0 = 0, bad1 = 0;
                for (int y = 0; y < 8; y++) for (int x = 0; x < 8; x++) {
                    const uint8_t *p = px + y * 256 + x * 4;
                    bad0 += p[0] != (x >= 4 ? 255 : 0) || p[1] != 0 || p[2] != (x < 4 ? 255 : 0) || p[3] != 255;
                    bad1 += p[2048] != 255 || p[2049] != 0 || p[2050] != 0 || p[2051] != 255;
                }
                CHECK(!bad0 && !bad1, "mismatched layer_out pass clears both color layers while clamping pass to 1 layer");
            }
            mtl_tex_release(&col); mtl_tex_release(&dep);
        }
    }

    // 3. rt_view_layers / lc_same account for 2D_MULTISAMPLE_ARRAY depth and non-layered target views.
    {
        tex_t ms = {.magic = MAGIC('T','E','X',0), .serial = 99564};
        ms.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D_MULTISAMPLE_ARRAY, .format = NVN_FORMAT_RGBA8,
                             .width = 8, .height = 8, .depth = 4, .levels = 1, .samples = 4};
        view_t one = {.set_layers = 1, .min_layer = 0, .nlayers = 1};
        view_t v2d = {.set_target = 1, .target = NVN_TEXTURE_TARGET_2D_MULTISAMPLE};
        CHECK(rt_view_layers(&ms, NULL, 0, 0, 0) == 4, "2D_MULTISAMPLE_ARRAY reports full depth");
        CHECK(rt_view_layers(&ms, &one, 1, 0, 0) == 1, "2D_MULTISAMPLE_ARRAY respects nlayers=1");
        CHECK(rt_view_layers(&ms, &v2d, 1, 0, 0) == 1, "2D_MULTISAMPLE target view caps to 1 layer");
        p_set_rt full = {.n = 1, .color = {&ms}};
        p_set_rt single = {.n = 1, .color = {&ms}, .has_cview = {1}, .cview = {one}};
        CHECK(!lc_same(&single, 0, &full, 0), "single-slice MSAA array clear does not match full-array attachment");
    }
}

int main(void) { @autoreleasepool {
    mtl_init();
    id<MTLCommandQueue> queue = [g_dev newCommandQueue];
    // depth: a cube (6 faces) or a 2D array of colour; view: none, or min_layer / nlayers (0: the rest)
    struct { int depth, target, layers, view, min_layer, nlayers; const char *label; } cases[] = {
        {1, NVN_TEXTURE_TARGET_CUBEMAP, 6, 0, 0, 0, "depth clear of a cube without a view clears all six faces"},
        {1, NVN_TEXTURE_TARGET_CUBEMAP, 6, 1, 2, 1, "depth clear through a one-face view clears that face only"},
        {0, NVN_TEXTURE_TARGET_2D_ARRAY, 4, 0, 0, 0, "colour clear of a 2D array without a view clears every layer"},
        {0, NVN_TEXTURE_TARGET_2D_ARRAY, 4, 1, 1, 0, "colour clear through a view from layer 1 on clears layers 1-3"},
        {0, NVN_TEXTURE_TARGET_2D_ARRAY, 4, 1, 1, 2, "colour clear through a two-layer view clears layers 1-2"},
        {0, NVN_TEXTURE_TARGET_2D, 1, 0, 0, 0, "colour clear of a 2D target stays one layer"},
    };
    for (unsigned i = 0; i < sizeof cases / sizeof *cases; i++) {
        tex_t t = {.magic = MAGIC('T','E','X',0), .serial = 99501 + i};
        t.d = (nvn_texdesc){.target = cases[i].target, .format = cases[i].depth ? NVN_FORMAT_DEPTH32F_STENCIL8 : NVN_FORMAT_RGBA8, .width = W, .height = W,
                            .depth = cases[i].target == NVN_TEXTURE_TARGET_2D_ARRAY ? cases[i].layers : 1, .levels = 1, .samples = 1};
        MTLTextureDescriptor *descriptor = tex_desc(&t, 0);
        id<MTLTexture> base = [g_dev newTextureWithDescriptor:descriptor];
        CHECK(base != nil && base.arrayLength == (NSUInteger)cases[i].layers, "synthetic layered target allocates");
        if (!base) continue;
        id<MTLCommandBuffer> cb = [queue commandBuffer];
        for (int s = 0; s < cases[i].layers; s++) {   // every layer starts at the old value
            MTLRenderPassDescriptor *init = [MTLRenderPassDescriptor renderPassDescriptor];
            if (cases[i].depth) { init.depthAttachment.texture = base; init.depthAttachment.slice = s; init.depthAttachment.loadAction = MTLLoadActionClear;
                init.depthAttachment.storeAction = MTLStoreActionStore; init.depthAttachment.clearDepth = .75; }
            else { init.colorAttachments[0].texture = base; init.colorAttachments[0].slice = s; init.colorAttachments[0].loadAction = MTLLoadActionClear;
                init.colorAttachments[0].storeAction = MTLStoreActionStore; init.colorAttachments[0].clearColor = MTLClearColorMake(0x44 / 255., 0x33 / 255., 0x22 / 255., 0x11 / 255.); }
            [[cb renderCommandEncoderWithDescriptor:init] endEncoding];
        }
        [cb commit]; [cb waitUntilCompleted];
        CHECK(cb.status == MTLCommandBufferStatusCompleted, "initial layers reach the GPU");
        res_add(base); mtl_tex_init(&t); serial_put(t.serial, base);
        state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
        view_t v = {0}; if (cases[i].view) { v.set_layers = 1; v.min_layer = (uint16_t)cases[i].min_layer; v.nlayers = (uint16_t)cases[i].nlayers; }
        R.has_rt = 1;
        if (cases[i].depth) { R.rt.depth = &t; R.rt.dview = v; R.rt.has_dview = (uint8_t)cases[i].view; }
        else { R.rt.n = 1; R.rt.color[0] = &t; R.rt.cview[0] = v; R.rt.has_cview[0] = (uint8_t)cases[i].view; }
        struct { op_hdr head; union { p_clear_ds ds; p_clear_color c; } clear; op_hdr end; } ops = {0};
        if (cases[i].depth) { ops.head = (op_hdr){OP_CLEAR_DS, sizeof(op_hdr) + sizeof(p_clear_ds)}; ops.clear.ds = (p_clear_ds){.depth = .25, .depth_mask = 1}; }
        else { ops.head = (op_hdr){OP_CLEAR_COLOR, sizeof(op_hdr) + sizeof(p_clear_color)}; ops.clear.c = (p_clear_color){.index = 0, .mask = 0xf, .rgba = {.5f, .5f, .5f, .5f}}; }
        ((op_hdr *)((uint8_t *)&ops + ops.head.size))->op = OP_END; ((op_hdr *)((uint8_t *)&ops + ops.head.size))->size = sizeof(op_hdr);
        mtl_exec((const uint8_t *)&ops);
        mtl_sub_commit(); mtl_drain();
        CHECK(!mtl_last_commit_error(), "production clear completes without GPU error");
        id<MTLBuffer> result = [g_dev newBufferWithLength:W * W * 4 * cases[i].layers options:MTLResourceStorageModeShared];
        cb = [queue commandBuffer]; id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
        for (int s = 0; s < cases[i].layers; s++)
            [b copyFromTexture:base sourceSlice:s sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(W, W, 1) toBuffer:result destinationOffset:(NSUInteger)(W * W * 4 * s)
                destinationBytesPerRow:W * 4 destinationBytesPerImage:W * W * 4 options:cases[i].depth ? MTLBlitOptionDepthFromDepthStencil : MTLBlitOptionNone];
        [b endEncoding]; [cb commit]; [cb waitUntilCompleted];
        CHECK(cb.status == MTLCommandBufferStatusCompleted, "every layer is read back");
        const uint32_t *px = result.contents; int valid = 1;
        int lo = cases[i].view ? cases[i].min_layer : 0, hi = cases[i].view && cases[i].nlayers ? lo + cases[i].nlayers : cases[i].layers;
        for (int s = 0; s < cases[i].layers; s++) {
            uint32_t want = s >= lo && s < hi ? (cases[i].depth ? NEW_D : NEW_C) : (cases[i].depth ? OLD_D : OLD_C);
            for (int k = 0; k < W * W; k++) if (px[s * W * W + k] != want) { valid = 0; fprintf(stderr, "case %u layer %d texel %d: %#x, want %#x\n", i, s, k, px[s * W * W + k], want); break; }
        }
        CHECK(valid, cases[i].label);
        printf("case %u: %s %s\n", i, cases[i].label, valid ? "PASS" : "FAIL");
        mtl_tex_release(&t);
    }
    test_layered_pass_view_bounds(queue);
    printf("layered clears: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
