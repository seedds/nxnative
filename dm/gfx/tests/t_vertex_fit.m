// Vertex attributes that metal-tt (the offline compiler of iOS and cross-GPU Mac prewarm files) would refuse: offset + size past the layout's stride.
// Strided streams with any overflowing attribute use MTLBufferLayoutStrideDynamic (preserving exact Maxwell fetch semantics, including offset >= stride
// and packed/BGRA formats), while bind_vbufs supplies S.stream[st].stride on g_vt. Constant streams (stride 0) declare a stride covering every attribute
// of the stream, rounded up to 4 bytes. Each descriptor pso_desc builds is checked against metal-tt's rule, then drawn through the Metal 4 host path
// (both direct and deferred encoding) under MTL_DEBUG_LAYER=1.
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int failed, checks;
#define CHECK(c, ...) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL " __VA_ARGS__); fprintf(stderr, "\n"); } } while (0)

// metal-tt's rule for every attribute the descriptor uses: either dynamic stride, or offset + size <= layout stride
static int fits(MTLVertexDescriptor *vd, const pso_key *k, int nattr) {
    for (int i = 0; i < nattr; i++) {
        MTLVertexAttributeDescriptor *a = vd.attributes[i];
        NSUInteger stride = vd.layouts[a.bufferIndex].stride;
        if (stride == MTLBufferLayoutStrideDynamic) continue;
        uint32_t sz = (uint32_t)vattr_bytes(pso_key_attr(k, i).fmt);
        if (!sz) sz = 16;
        if (a.offset + sz > stride) return 0;
    }
    return 1;
}

static NvShader *shader(id<MTLLibrary> lib, NSString *name, int nv) {
    NvShader *vs = [NvShader new];
    vs->fn = [lib newFunctionWithName:name];
    vs->rf.nv = nv;
    for (int v = 0; v < nv; v++) {
        vs->rf.v[v].loc = vs->rf.v[v].nvn = (uint8_t)v;
        vs->rf.v[v].ct = NVN_CT_FLOAT;
        memset(vs->rf.v[v].sh, 0xff, sizeof vs->rf.v[v].sh);
    }
    return vs;
}

// Draws n points through the production Metal 4 path (mtl_sub_begin / bind_vbufs / enc_r_draw) with out at buffer(13)
static int fit_draw(MTLRenderPipelineDescriptor *d, NvShader *vs, id<MTLBuffer> out, int n) {
    NSError *error = nil;
    d.rasterizationEnabled = NO;
    id<MTLRenderPipelineState> ps = [g_dev newRenderPipelineStateWithDescriptor:d error:&error];
    if (!ps) { fprintf(stderr, "%s\n", error.localizedDescription.UTF8String); return 0; }
    p_draw dw = {0}; dw.count = n; dw.instances = 1;
    memset(out.contents, 0xEE, out.length);
    mtl_sub_begin();
    vbuf_prepare(&vs->rf, &dw, NULL);
    if (g_blit) { enc_b_end(g_blit); g_blit = nil; }
    MTL4RenderPassDescriptor *rd = [MTL4RenderPassDescriptor new];
    rd.renderTargetWidth = rd.renderTargetHeight = rd.defaultRasterSampleCount = 1;
    id<MTL4RenderCommandEncoder> en = enc_r_begin(rd);
    enc_r_pso(en, ps);
    if (bind_vbufs(en, &vs->rf, &dw, NULL) >= 0) { fprintf(stderr, "bind_vbufs failed\n"); enc_r_end(en); return 0; }
    enc_r_vbuf(en, 13, out.gpuAddress);
    enc_r_draw(en, MTLPrimitiveTypePoint, 0, (NSUInteger)n);
    enc_r_end(en);
    if (!mtl_wait(mtl_sub_commit(), 5000000000ull)) { fprintf(stderr, "commit timeout\n"); return 0; }
    if (mtl_last_commit_error()) { fprintf(stderr, "GPU commit error\n"); return 0; }
    return 1;
}

static int near4(const float *got, const float *want) {
    for (int i = 0; i < 4; i++) if (fabsf(got[i] - want[i]) > 1e-6f) return 0;
    return 1;
}

int main(void) { @autoreleasepool {
    mtl_init();
    size_t pg = (size_t)getpagesize();
    uint8_t *pool = NULL;
    if (posix_memalign((void **)&pool, pg, pg * 2)) return 2;
    memset(pool, 0, pg * 2);
    mtl_pool_add(pool, pg * 2);

    NSString *source = @"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct A { float4 a [[attribute(0)]]; };\n"
        "struct B { float4 a [[attribute(0)]]; float4 b [[attribute(1)]]; };\n"
        "vertex void va(A in [[stage_in]], uint id [[vertex_id]], device float4 *o [[buffer(13)]]) { o[2 * id] = in.a; }\n"
        "vertex void vb(B in [[stage_in]], uint id [[vertex_id]], device float4 *o [[buffer(13)]]) { o[2 * id] = in.a; o[2 * id + 1] = in.b; }\n";
    NSError *error = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:source options:nil error:&error];
    if (!lib) { fprintf(stderr, "%s\n", error.localizedDescription.UTF8String); return 2; }
    id<MTLBuffer> out = [g_dev newBufferWithLength:128 options:MTLResourceStorageModeShared];
    res_add(out);
    pso_key key; uint32_t formats[8] = {0};

    // 1. RGBA16F (0x29) at offset 0 of 6-byte vertices (Tears of the Kingdom): dynamic stride, exact Maxwell fetch (v0.w = v1.x, v1.w = 0 via vbuf_prepare zero-pad)
    {
        _Float16 h[6] = {1, 2, 3, 4, 5, 6};
        uint8_t *vb = pool + 0;
        memcpy(vb, h, sizeof h);
        NvShader *vs = shader(lib, @"va", 1);
        state_reset(); S.nattr = 1; S.attr[0].fmt = 0x29; S.attr[0].offset = 0; S.attr[0].stream = 0;
        S.nstream = 1; S.stream[0].stride = 6;
        S.vbuf[0].address = (uint64_t)(uintptr_t)vb; S.vbuf[0].size = sizeof h;
        pso_key_fill(&key, vs, nil, formats, 0, 0, 1, 0);
        MTLRenderPipelineDescriptor *d = pso_desc(&key, vs, nil, nil, 0);
        CHECK(d.vertexDescriptor.attributes[0].format == MTLVertexFormatHalf4 && d.vertexDescriptor.layouts[VB_SLOT(0)].stride == MTLBufferLayoutStrideDynamic,
              "RGBA16F in 6 bytes: format %lu stride %lu", (unsigned long)d.vertexDescriptor.attributes[0].format, (unsigned long)d.vertexDescriptor.layouts[VB_SLOT(0)].stride);
        CHECK(fits(d.vertexDescriptor, &key, 1), "RGBA16F in 6 bytes: metal-tt fit");
        if (!fit_draw(d, vs, out, 2)) return 2;
        const float *o = out.contents; float w0[4] = {1, 2, 3, 4}, w1[4] = {4, 5, 6, 0};
        CHECK(near4(o, w0) && near4(o + 8, w1), "RGBA16F in 6 bytes: fetched (%g %g %g %g) (%g %g %g %g)", o[0], o[1], o[2], o[3], o[8], o[9], o[10], o[11]);

        // Stride change on the same buffer address via state_bind_vstream must dirty g_vbuf_dirty and update g_vt's dynamic stride
        p_bind_vstream bs = {0}; bs.n = 1; bs.st[0].stride = 4;
        state_bind_vstream(&bs);
        pso_key_fill(&key, vs, nil, formats, 0, 0, 1, 0);
        d = pso_desc(&key, vs, nil, nil, 0);
        if (!fit_draw(d, vs, out, 2)) return 2;
        float w1s4[4] = {3, 4, 5, 6};
        CHECK(near4(o, w0) && near4(o + 8, w1s4), "dynamic stride update 6->4 on same vbuf: fetched (%g %g %g %g) (%g %g %g %g)", o[0], o[1], o[2], o[3], o[8], o[9], o[10], o[11]);
    }

    // 2. RGBA8 unorm (0x25) at offset 9 of 12-byte vertices (Tears of the Kingdom): dynamic stride, exact bytes
    {
        uint8_t b[24] = {0}; b[9] = 255; b[10] = 0; b[11] = 51; b[12] = 102; b[21] = 0; b[22] = 255; b[23] = 153;
        uint8_t *vb = pool + 256;
        memcpy(vb, b, sizeof b);
        NvShader *vs = shader(lib, @"va", 1);
        state_reset(); S.nattr = 1; S.attr[0].fmt = 0x25; S.attr[0].offset = 9; S.attr[0].stream = 0;
        S.nstream = 1; S.stream[0].stride = 12;
        S.vbuf[0].address = (uint64_t)(uintptr_t)vb; S.vbuf[0].size = sizeof b;
        pso_key_fill(&key, vs, nil, formats, 0, 0, 1, 0);
        MTLRenderPipelineDescriptor *d = pso_desc(&key, vs, nil, nil, 0);
        CHECK(d.vertexDescriptor.attributes[0].format == MTLVertexFormatUChar4Normalized && d.vertexDescriptor.layouts[VB_SLOT(0)].stride == MTLBufferLayoutStrideDynamic,
              "RGBA8 at 9 of 12: format %lu stride %lu", (unsigned long)d.vertexDescriptor.attributes[0].format, (unsigned long)d.vertexDescriptor.layouts[VB_SLOT(0)].stride);
        CHECK(fits(d.vertexDescriptor, &key, 1), "RGBA8 at 9 of 12: metal-tt fit");
        if (!fit_draw(d, vs, out, 2)) return 2;
        const float *o = out.contents; float w0[4] = {1, 0, 51 / 255.0f, 102 / 255.0f}, w1[4] = {0, 1, 153 / 255.0f, 0};
        CHECK(near4(o, w0) && near4(o + 8, w1), "RGBA8 at 9 of 12: fetched (%g %g %g %g) (%g %g %g %g)", o[0], o[1], o[2], o[3], o[8], o[9], o[10], o[11]);
    }

    // 3. Offset >= stride (Persona 3/4, Fast Fusion, Xenoblade, Dark Souls): Float4 at offset 64 of 64-byte vertices
    {
        float f[48]; for (int i = 0; i < 48; i++) f[i] = (float)(i + 1);
        uint8_t *vb = pool + 512;
        memcpy(vb, f, sizeof f);
        NvShader *vs = shader(lib, @"va", 1);
        state_reset(); S.nattr = 1; S.attr[0].fmt = 0x2e; S.attr[0].offset = 64; S.attr[0].stream = 0;
        S.nstream = 1; S.stream[0].stride = 64;
        S.vbuf[0].address = (uint64_t)(uintptr_t)vb; S.vbuf[0].size = sizeof f;
        pso_key_fill(&key, vs, nil, formats, 0, 0, 1, 0);
        MTLRenderPipelineDescriptor *d = pso_desc(&key, vs, nil, nil, 0);
        CHECK(d.vertexDescriptor.layouts[VB_SLOT(0)].stride == MTLBufferLayoutStrideDynamic, "Float4 at off=64 stride=64: dynamic stride");
        CHECK(fits(d.vertexDescriptor, &key, 1), "Float4 at off=64 stride=64: metal-tt fit");
        if (!fit_draw(d, vs, out, 2)) return 2;
        const float *o = out.contents; float w0[4] = {17, 18, 19, 20}, w1[4] = {33, 34, 35, 36};
        CHECK(near4(o, w0) && near4(o + 8, w1), "Float4 at off=64 stride=64: fetched (%g %g %g %g) (%g %g %g %g)", o[0], o[1], o[2], o[3], o[8], o[9], o[10], o[11]);
    }

    // 4. Wide format with small stride (BioShock 2, Portal): Float4 at offset 48 of 4-byte vertices
    {
        float f[32]; for (int i = 0; i < 32; i++) f[i] = (float)(i + 1);
        uint8_t *vb = pool + 1024;
        memcpy(vb, f, sizeof f);
        NvShader *vs = shader(lib, @"va", 1);
        state_reset(); S.nattr = 1; S.attr[0].fmt = 0x2e; S.attr[0].offset = 48; S.attr[0].stream = 0;
        S.nstream = 1; S.stream[0].stride = 4;
        S.vbuf[0].address = (uint64_t)(uintptr_t)vb; S.vbuf[0].size = sizeof f;
        pso_key_fill(&key, vs, nil, formats, 0, 0, 1, 0);
        MTLRenderPipelineDescriptor *d = pso_desc(&key, vs, nil, nil, 0);
        CHECK(d.vertexDescriptor.layouts[VB_SLOT(0)].stride == MTLBufferLayoutStrideDynamic, "Float4 at off=48 stride=4: dynamic stride");
        CHECK(fits(d.vertexDescriptor, &key, 1), "Float4 at off=48 stride=4: metal-tt fit");
        if (!fit_draw(d, vs, out, 2)) return 2;
        const float *o = out.contents; float w0[4] = {13, 14, 15, 16}, w1[4] = {14, 15, 16, 17};
        CHECK(near4(o, w0) && near4(o + 8, w1), "Float4 at off=48 stride=4: fetched (%g %g %g %g) (%g %g %g %g)", o[0], o[1], o[2], o[3], o[8], o[9], o[10], o[11]);
    }

    // 5. Mixed stream: overflowing attr 0 followed by fitting attr 1 on the same stream keeps MTLBufferLayoutStrideDynamic
    {
        NvShader *vs = shader(lib, @"vb", 2);
        state_reset(); S.nattr = 2;
        S.attr[0].fmt = 0x29; S.attr[0].offset = 0; S.attr[0].stream = 0;   // Half4 (8B) > stride 6
        S.attr[1].fmt = 0x05; S.attr[1].offset = 0; S.attr[1].stream = 0;   // Half  (2B) <= stride 6
        S.nstream = 1; S.stream[0].stride = 6;
        pso_key_fill(&key, vs, nil, formats, 0, 0, 1, 0);
        MTLRenderPipelineDescriptor *d = pso_desc(&key, vs, nil, nil, 0);
        CHECK(d.vertexDescriptor.layouts[VB_SLOT(0)].stride == MTLBufferLayoutStrideDynamic, "mixed stream: later fitting attribute keeps dynamic stride");
        CHECK(fits(d.vertexDescriptor, &key, 2), "mixed stream: metal-tt fit");
    }

    // 6. Packed and BGRA overflowing formats also take MTLBufferLayoutStrideDynamic
    {
        NvShader *vs = shader(lib, @"vb", 2);
        state_reset(); S.nattr = 2;
        S.attr[0].fmt = 0x3d; S.attr[0].offset = 2; S.attr[0].stream = 0;   // 10:10:10:2 (4B) at off 2 of stride 4
        S.attr[1].fmt = 0x9a; S.attr[1].offset = 2; S.attr[1].stream = 1;   // BGRA8 (4B) at off 2 of stride 4
        S.nstream = 2; S.stream[0].stride = 4; S.stream[1].stride = 4;
        pso_key_fill(&key, vs, nil, formats, 0, 0, 1, 0);
        MTLRenderPipelineDescriptor *d = pso_desc(&key, vs, nil, nil, 0);
        CHECK(d.vertexDescriptor.layouts[VB_SLOT(0)].stride == MTLBufferLayoutStrideDynamic &&
              d.vertexDescriptor.layouts[VB_SLOT(1)].stride == MTLBufferLayoutStrideDynamic, "packed and BGRA overflow: dynamic stride");
        CHECK(fits(d.vertexDescriptor, &key, 2), "packed and BGRA overflow: metal-tt fit");
    }

    // 7. Constant stream (stride 0) with RGB32F (0x22) at 0 and RG32F (0x16) at 12: layout holds both (20 bytes), every vertex reads the same values
    {
        float f[5] = {1, 2, 3, 4, 5};
        uint8_t *vb = pool + 1536;
        memcpy(vb, f, sizeof f);
        NvShader *vs = shader(lib, @"vb", 2);
        state_reset(); S.nattr = 2;
        S.attr[0].fmt = 0x22; S.attr[0].offset = 0; S.attr[0].stream = 0;
        S.attr[1].fmt = 0x16; S.attr[1].offset = 12; S.attr[1].stream = 0;
        S.nstream = 1; S.stream[0].stride = 0;
        S.vbuf[0].address = (uint64_t)(uintptr_t)vb; S.vbuf[0].size = sizeof f;
        pso_key_fill(&key, vs, nil, formats, 0, 0, 1, 0);
        MTLRenderPipelineDescriptor *d = pso_desc(&key, vs, nil, nil, 0);
        CHECK(d.vertexDescriptor.layouts[VB_SLOT(0)].stepFunction == MTLVertexStepFunctionConstant && d.vertexDescriptor.layouts[VB_SLOT(0)].stride == 20,
              "constant stream: step %lu stride %lu", (unsigned long)d.vertexDescriptor.layouts[VB_SLOT(0)].stepFunction, (unsigned long)d.vertexDescriptor.layouts[VB_SLOT(0)].stride);
        CHECK(fits(d.vertexDescriptor, &key, 2), "constant stream: metal-tt fit");
        if (!fit_draw(d, vs, out, 2)) return 2;
        const float *o = out.contents; float wa[4] = {1, 2, 3, 1}, wb[4] = {4, 5, 0, 1};
        CHECK(near4(o, wa) && near4(o + 4, wb) && near4(o + 8, wa) && near4(o + 12, wb),
              "constant stream: fetched (%g %g %g %g) (%g %g %g %g), second vertex (%g %g %g %g)",
              o[0], o[1], o[2], o[3], o[4], o[5], o[6], o[7], o[8], o[9], o[10], o[11]);
    }

    // 8. Constant stream with unaligned attribute end: UChar3Normalized (0x19, 3 bytes) at offset 2 -> stride rounded up to 8
    {
        NvShader *vs = shader(lib, @"va", 1);
        state_reset(); S.nattr = 1; S.attr[0].fmt = 0x19; S.attr[0].offset = 2; S.attr[0].stream = 0;
        S.nstream = 1; S.stream[0].stride = 0;
        pso_key_fill(&key, vs, nil, formats, 0, 0, 1, 0);
        MTLRenderPipelineDescriptor *d = pso_desc(&key, vs, nil, nil, 0);
        CHECK(d.vertexDescriptor.layouts[VB_SLOT(0)].stride == 8, "constant stream rounded up to 4: stride %lu", (unsigned long)d.vertexDescriptor.layouts[VB_SLOT(0)].stride);
        CHECK(fits(d.vertexDescriptor, &key, 1), "constant stream rounded up to 4: metal-tt fit");
    }

    // 9. Fitting strided stream keeps its format and static stride (archive key unchanged) and draws cleanly on g_vt
    {
        _Float16 h[12] = {0, 0, 1, 2, 3, 4, 0, 0, 5, 6, 7, 8};
        uint8_t *vb = pool + 2048;
        memcpy(vb, h, sizeof h);
        NvShader *vs = shader(lib, @"va", 1);
        state_reset(); S.nattr = 1; S.attr[0].fmt = 0x29; S.attr[0].offset = 4; S.attr[0].stream = 0;
        S.nstream = 1; S.stream[0].stride = 12;
        S.vbuf[0].address = (uint64_t)(uintptr_t)vb; S.vbuf[0].size = sizeof h;
        pso_key_fill(&key, vs, nil, formats, 0, 0, 1, 0);
        MTLRenderPipelineDescriptor *d = pso_desc(&key, vs, nil, nil, 0);
        CHECK(d.vertexDescriptor.attributes[0].format == MTLVertexFormatHalf4 && d.vertexDescriptor.layouts[VB_SLOT(0)].stride == 12,
              "RGBA16F at 4 of 12: static stride kept");
        CHECK(fits(d.vertexDescriptor, &key, 1), "RGBA16F at 4 of 12: metal-tt fit");
        if (!fit_draw(d, vs, out, 2)) return 2;
        const float *o = out.contents; float w0[4] = {1, 2, 3, 4}, w1[4] = {5, 6, 7, 8};
        CHECK(near4(o, w0) && near4(o + 8, w1), "RGBA16F at 4 of 12: fetched (%g %g %g %g) (%g %g %g %g)", o[0], o[1], o[2], o[3], o[8], o[9], o[10], o[11]);
    }

    free(pool);
    printf("vertex attributes within their stride: %d checks, %d failures\n", checks, failed);
    return failed != 0;
} }
