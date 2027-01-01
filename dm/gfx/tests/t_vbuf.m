// Real Metal readback: cached stream bindings survive helper overwrites, encoder/submit changes and pool replacement.
// Byte-aligned streams preserve their bytes and GPU write ordering (Arkham Knight's Scaleform streams sit at addresses 2 mod 4).
// A draw that reads past a stream's bound size reads zeros there, not the pool's next bytes (Super Mario Odyssey's 9-vertex draw from a 3-vertex stream).
#include "../nvn/nvn_mtl.m"
uint64_t g_t0_ns;
int dm_guest_as_contains(uintptr_t address) { (void)address; return 0; }   // Tests use host-thread stacks.
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define EXPECT(name, want, got) do { uint64_t w = (want), g = (got); checks++; if (w != g) { fprintf(stderr, "%s: expected %llu, got %llu\n", name, (unsigned long long)w, (unsigned long long)g); failed++; } } while (0)

static id<MTLRenderPipelineState> pipeline(NSString *fn) {   // v: the first word of streams 0, 14, 15 and the zero buffer; w: words 0, 3, 6 and 8 of stream 0 (vertices 0-2 of 12 bytes)
    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "vertex void v(const device uint *a[[buffer(16)]], const device uint *b[[buffer(14)]],"
        "const device uint *c[[buffer(15)]], const device uint *z[[buffer(30)]], device uint4 *o[[buffer(8)]])"
        "{ *o=uint4(*a,*b,*c,*z); }\n"
        "vertex void w(const device uint *a[[buffer(16)]], device uint4 *o[[buffer(8)]]) { *o=uint4(a[0],a[3],a[6],a[8]); }" options:nil error:&err];
    if (!lib) { fprintf(stderr, "%s\n", err.localizedDescription.UTF8String); abort(); }
    MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new];
    d.vertexFunction = [lib newFunctionWithName:fn]; d.rasterizationEnabled = NO;
    id<MTLRenderPipelineState> ps = [g_dev newRenderPipelineStateWithDescriptor:d error:&err];
    if (!ps) { fprintf(stderr, "%s\n", err.localizedDescription.UTF8String); abort(); }
    return ps;
}
static id<MTL4RenderCommandEncoder> encoder_prepared(id<MTLRenderPipelineState> ps) {   // after the caller's vbuf_prepare
    ubd_land_compute();
    if (g_blit) { enc_b_end(g_blit); g_blit = nil; }
    MTL4RenderPassDescriptor *d = [MTL4RenderPassDescriptor new];
    d.renderTargetWidth = d.renderTargetHeight = d.defaultRasterSampleCount = 1;
    id<MTL4RenderCommandEncoder> en = enc_r_begin(d); enc_r_pso(en, ps); return en;
}
static id<MTL4RenderCommandEncoder> encoder(id<MTLRenderPipelineState> ps) { vbuf_prepare(NULL, NULL, NULL); return encoder_prepared(ps); }
static void capture(id<MTL4RenderCommandEncoder> en, id<MTLBuffer> out, unsigned row) {
    enc_r_vbuf(en, TF_SLOT, out.gpuAddress + row * 16); enc_r_draw(en, MTLPrimitiveTypePoint, 0, 1);
}
static void finish(void) {
    EXPECT("submission completed", 1, mtl_wait(mtl_sub_commit(), 5000000000ull));
    EXPECT("no GPU error", 0, mtl_last_commit_error());
}
static void native_half3(id<MTLBuffer> out, uint8_t *dst, uint8_t *src) {
    // Two six-byte vertices starting two bytes into the buffer. The copy
    // shares the submission with the draw so the native fetch must see it.
    const uint16_t data[] = {0xffff, 0x3c00, 0x4000, 0x4200, 0x4400, 0x4500, 0x4600, 0xffff};
    memcpy(src, data, sizeof data);
    nvn_refl rf = {.nv = 1};
    S.nattr = 1;
    S.attr[0] = (va_st){.fmt = 0x1d};
    S.stream[0].stride = 6;
    state_vbuf_range(0, (NVNbufferRange){(uint64_t)(dst + 2), 12});
    p_draw draw = {.first = 0, .count = 2, .instances = 1};
    mtl_sub_begin();
    mtl_sub_copy((uint64_t)src, (uint64_t)dst, sizeof data);
    uint64_t copies = g_vbuf_copies;
    uint32_t bias = vbuf_prepare_draw(&rf, &draw, NULL, 1);
    EXPECT("the half3 stream can fetch from an aligned base", 2, vbuf_bias_of(bias, 0));
    EXPECT("the native fetch needs no second copy", copies, g_vbuf_copies);
    pso_key key = {.attr = {{.fmt = 0x1d}}};
    pso_key_vbuf_bias(&key, bias);
    EXPECT("the attribute starts two bytes into the aligned base", 2, key.attr[0].offset);
    NSError *error = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct In { half3 p [[attribute(0)]]; };\n"
        "vertex void fetch(In in [[stage_in]], uint id [[vertex_id]], device uint4 *out [[buffer(8)]]) "
        "{ out[id] = uint4(uint3(in.p), 0); }" options:nil error:&error];
    if (!lib) { fprintf(stderr, "%s\n", error.localizedDescription.UTF8String); abort(); }
    MTLRenderPipelineDescriptor *desc = [MTLRenderPipelineDescriptor new];
    desc.vertexFunction = [lib newFunctionWithName:@"fetch"];
    desc.rasterizationEnabled = NO;
    MTLVertexDescriptor *layout = [MTLVertexDescriptor vertexDescriptor];
    layout.attributes[0].format = MTLVertexFormatHalf3;
    layout.attributes[0].bufferIndex = VB_SLOT(0);
    layout.attributes[0].offset = key.attr[0].offset;
    layout.layouts[VB_SLOT(0)].stride = MTLBufferLayoutStrideDynamic;
    desc.vertexDescriptor = layout;
    id<MTLRenderPipelineState> ps = pso_build(desc, 0, &error);
    if (!ps) { fprintf(stderr, "%s\n", error.localizedDescription.UTF8String); abort(); }
    id<MTL4RenderCommandEncoder> en = encoder_prepared(ps);
    EXPECT("aligned stream binds", (uint64_t)-1, (uint64_t)bind_vbufs_(en, &rf, &draw, NULL, bias));
    enc_r_vbuf(en, TF_SLOT, out.gpuAddress);
    enc_r_draw(en, MTLPrimitiveTypePoint, 0, 2);
    enc_r_end(en);
    finish();
    const uint32_t *values = out.contents;
    for (unsigned i = 0; i < 6; i++) EXPECT("native half3 fetch sees the queued bytes", i + 1, values[(i / 3) * 4 + i % 3]);
    mtl_sub_begin();
    draw.count = 3;
    EXPECT("a fetch past the bound size still uses a copy", 0, vbuf_prepare_draw(&rf, &draw, NULL, 1));
    EXPECT("the copy still pads the last vertex", 18, g_vbuf_need[0]);
    finish();
}
static void native_byte_streams(id<MTLBuffer> out, uint8_t *dst, uint8_t *src) {
    // Paired 3-byte streams (UChar3Normalized at +1 and +3) plus a 1-byte UChar stream
    // at +1/+2/+3 and a BGRA8 stream at +3, copied on the GPU in the same submission.
    for (unsigned i = 0; i < 64; i++) src[i] = (uint8_t)(10 + i);
    nvn_refl rf = {.nv = 4};
    rf.v[0].nvn = 0; rf.v[1].nvn = 1; rf.v[2].nvn = 2; rf.v[3].nvn = 3;
    S.nattr = 4;
    S.attr[0] = (va_st){.fmt = 0x19, .offset = 0, .stream = 2};   // UChar3Normalized, stride 3
    S.attr[1] = (va_st){.fmt = 0x19, .offset = 0, .stream = 3};   // UChar3Normalized, stride 3
    S.attr[2] = (va_st){.fmt = 0x03, .offset = 0, .stream = 4};   // UChar, stride 1
    S.attr[3] = (va_st){.fmt = 0x9A, .offset = 0, .stream = 5};   // UChar4Normalized_BGRA, stride 4
    S.stream[2].stride = 3; S.stream[3].stride = 3; S.stream[4].stride = 1; S.stream[5].stride = 4;
    state_vbuf_range(2, (NVNbufferRange){(uint64_t)(dst + 1), 6});
    state_vbuf_range(3, (NVNbufferRange){(uint64_t)(dst + 19), 6});   // +3 mod 4
    state_vbuf_range(4, (NVNbufferRange){(uint64_t)(dst + 33), 2});   // +1 mod 4
    state_vbuf_range(5, (NVNbufferRange){(uint64_t)(dst + 43), 8});   // +3 mod 4
    p_draw draw = {.first = 0, .count = 2, .instances = 1};
    mtl_sub_begin();
    mtl_sub_copy((uint64_t)src, (uint64_t)dst, 64);
    uint64_t copies = g_vbuf_copies;
    uint32_t bias = vbuf_prepare_draw(&rf, &draw, NULL, 1);
    EXPECT("stream 2 biases by 1 byte", 1, vbuf_bias_of(bias, 2));
    EXPECT("stream 3 biases by 3 bytes", 3, vbuf_bias_of(bias, 3));
    EXPECT("stream 4 biases by 1 byte", 1, vbuf_bias_of(bias, 4));
    EXPECT("stream 5 (BGRA8) biases by 3 bytes", 3, vbuf_bias_of(bias, 5));
    EXPECT("byte-aligned streams need no GPU copy", copies, g_vbuf_copies);
    pso_key key = {0};
    for (int i = 0; i < 4; i++) key.attr[i] = S.attr[i];
    pso_key_vbuf_bias(&key, bias);
    EXPECT("stream 2 offset shifted by 1", 1, key.attr[0].offset);
    EXPECT("stream 3 offset shifted by 3", 3, key.attr[1].offset);
    EXPECT("stream 4 offset shifted by 1", 1, key.attr[2].offset);
    EXPECT("stream 5 offset shifted by 3", 3, key.attr[3].offset);
    NSError *error = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct In { float3 a [[attribute(0)]]; float3 b [[attribute(1)]]; uint c [[attribute(2)]]; float4 d [[attribute(3)]]; };\n"
        "vertex void fetch(In in [[stage_in]], uint id [[vertex_id]], device uint4 *out [[buffer(8)]]) {\n"
        "    out[id * 2] = uint4(uint3(rint(in.a * 255.0f)), in.c);\n"
        "    out[id * 2 + 1] = uint4(uint3(rint(in.b * 255.0f)), uint(rint(in.d.r * 255.0f)));\n"
        "}" options:nil error:&error];
    if (!lib) { fprintf(stderr, "%s\n", error.localizedDescription.UTF8String); abort(); }
    MTLRenderPipelineDescriptor *desc = [MTLRenderPipelineDescriptor new];
    desc.vertexFunction = [lib newFunctionWithName:@"fetch"];
    desc.rasterizationEnabled = NO;
    MTLVertexDescriptor *layout = [MTLVertexDescriptor vertexDescriptor];
    const MTLVertexFormat fmts[4] = {MTLVertexFormatUChar3Normalized, MTLVertexFormatUChar3Normalized, MTLVertexFormatUChar, MTLVertexFormatUChar4Normalized_BGRA};
    const unsigned sts[4] = {2, 3, 4, 5};
    for (int i = 0; i < 4; i++) {
        layout.attributes[i].format = fmts[i];
        layout.attributes[i].bufferIndex = VB_SLOT(sts[i]);
        layout.attributes[i].offset = key.attr[i].offset;
        layout.layouts[VB_SLOT(sts[i])].stride = MTLBufferLayoutStrideDynamic;
    }
    desc.vertexDescriptor = layout;
    id<MTLRenderPipelineState> ps = pso_build(desc, 0, &error);
    if (!ps) { fprintf(stderr, "%s\n", error.localizedDescription.UTF8String); abort(); }
    id<MTL4RenderCommandEncoder> en = encoder_prepared(ps);
    EXPECT("byte-biased streams bind", (uint64_t)-1, (uint64_t)bind_vbufs_(en, &rf, &draw, NULL, bias));
    enc_r_vbuf(en, TF_SLOT, out.gpuAddress);
    enc_r_draw(en, MTLPrimitiveTypePoint, 0, 2);
    enc_r_end(en);
    finish();
    const uint32_t *values = out.contents;
    for (unsigned v = 0; v < 2; v++) {
        EXPECT("stream 2 (+1) byte 0", src[1 + v * 3 + 0], values[v * 8 + 0]);
        EXPECT("stream 2 (+1) byte 1", src[1 + v * 3 + 1], values[v * 8 + 1]);
        EXPECT("stream 2 (+1) byte 2", src[1 + v * 3 + 2], values[v * 8 + 2]);
        EXPECT("stream 4 (+1) uchar", src[33 + v], values[v * 8 + 3]);
        EXPECT("stream 3 (+3) byte 0", src[19 + v * 3 + 0], values[v * 8 + 4]);
        EXPECT("stream 3 (+3) byte 1", src[19 + v * 3 + 1], values[v * 8 + 5]);
        EXPECT("stream 3 (+3) byte 2", src[19 + v * 3 + 2], values[v * 8 + 6]);
        EXPECT("stream 5 (+3) bgra red channel", src[43 + v * 4 + 2], values[v * 8 + 7]);
    }
    // 16-bit components reject odd (+1/+3) offsets; 32-bit components reject +2 as well.
    mtl_sub_begin();
    nvn_refl one = {.nv = 1};
    S.nattr = 1;
    S.attr[0] = (va_st){.fmt = 0x1d, .offset = 0, .stream = 0};   // Half3
    S.stream[0].stride = 6;
    state_vbuf_range(0, (NVNbufferRange){(uint64_t)(dst + 1), 12});
    EXPECT("16-bit stream rejects +1 bias", 0, vbuf_prepare_draw(&one, &draw, NULL, 1));
    state_vbuf_range(0, (NVNbufferRange){(uint64_t)(dst + 3), 12});
    EXPECT("16-bit stream rejects +3 bias", 0, vbuf_prepare_draw(&one, &draw, NULL, 1));
    S.attr[0] = (va_st){.fmt = 0x22, .offset = 0, .stream = 0};   // Float3
    S.stream[0].stride = 12;
    state_vbuf_range(0, (NVNbufferRange){(uint64_t)(dst + 2), 24});
    EXPECT("32-bit stream rejects +2 bias", 0, vbuf_prepare_draw(&one, &draw, NULL, 1));
    finish();
}
static void padded_rebind_replay(id<MTLRenderPipelineState> tail, id<MTLBuffer> out, uint32_t *tri) {
    // On the replay thread, an aligned stream cleaned by an earlier in-range draw must be marked
    // dirty when a padded draw replaces its slot with a temporary copy, so a subsequent in-range
    // draw restores the guest buffer and observes later writes even when the guest binding is unchanged.
    uintptr_t prev_rep = g_pc_rep_tp;
    mtl_pc_claim();
    for (int i = 0; i < 9; i++) tri[i] = 0x1000u + (uint32_t)i;
    nvn_refl rf = {.nv = 1};
    S.nattr = 1;
    S.attr[0] = (va_st){.fmt = 0x22, .offset = 0, .stream = 0};
    S.stream[0] = (vs_st){.stride = 12, .divisor = 0};
    g_vattr_gen++; g_vstream_gen++;
    state_vbuf_range(0, (NVNbufferRange){(uint64_t)(uintptr_t)tri, 12});
    uint64_t tri_gpu = 0, off = 0; void *mb = NULL;
    mtl_gpu_addr((uint64_t)(uintptr_t)tri, 12, &mb, &off, &tri_gpu);

    p_draw dw = {.prim = 4, .first = 0, .count = 1, .instances = 1};
    mtl_sub_begin();
    vbuf_prepare(&rf, &dw, NULL);
    id<MTL4RenderCommandEncoder> en = encoder_prepared(tail);
    EXPECT("replay in-range draw binds stream", (uint64_t)-1, (uint64_t)bind_vbufs(en, &rf, &dw, NULL));
    EXPECT("replay stream 0 is tracked as aligned", 0, g_vbuf_unaligned_mask & (0x10000u | 1u));
    EXPECT("replay in-range draw clears dirty bit", 0, g_vbuf_dirty & 1u);
    EXPECT("replay in-range draw binds guest buffer", tri_gpu, g_vt_addr[VB_SLOT(0)]);
    capture(en, out, 0);
    enc_r_end(en);
    finish();
    EXPECT("initial replay in-range readback", 0x1000u, ((const uint32_t *)out.contents)[0]);

    dw.count = 3;
    mtl_sub_begin();
    vbuf_prepare(&rf, &dw, NULL);
    EXPECT("replay padded draw computes need past bound size", 36, g_vbuf_need[0]);
    en = encoder_prepared(tail);
    EXPECT("replay padded draw binds temporary copy", (uint64_t)-1, (uint64_t)bind_vbufs(en, &rf, &dw, NULL));
    EXPECT("replay padded draw marks stream dirty", 1, g_vbuf_dirty & 1u);
    EXPECT("replay padded draw replaces guest address with copy", 1, g_vt_addr[VB_SLOT(0)] != tri_gpu);
    capture(en, out, 1);
    enc_r_end(en);
    finish();
    EXPECT("replay padded draw vertex 0", 0x1000u, ((const uint32_t *)out.contents)[4]);
    EXPECT("replay padded draw vertex 1 reads zero", 0, ((const uint32_t *)out.contents)[5]);

    tri[0] = 0xabcdefffu;
    dw.count = 1;
    mtl_sub_begin();
    vbuf_prepare(&rf, &dw, NULL);
    EXPECT("subsequent replay in-range draw needs no padding", 0, g_vbuf_need[0]);
    en = encoder_prepared(tail);
    EXPECT("subsequent replay in-range draw rebinds stream", (uint64_t)-1, (uint64_t)bind_vbufs(en, &rf, &dw, NULL));
    EXPECT("subsequent replay in-range draw restores guest buffer", tri_gpu, g_vt_addr[VB_SLOT(0)]);
    EXPECT("subsequent replay in-range draw clears dirty bit", 0, g_vbuf_dirty & 1u);
    capture(en, out, 2);
    enc_r_end(en);
    finish();
    EXPECT("subsequent replay in-range draw sees updated guest word", 0xabcdefffu, ((const uint32_t *)out.contents)[8]);
    EXPECT("subsequent replay in-range draw reads guest pool tail", 0x1003u, ((const uint32_t *)out.contents)[9]);

    g_pc_rep_tp = prev_rep;
}
int main(void) { @autoreleasepool {
    mtl_init(); id<MTLRenderPipelineState> ps = pipeline(@"v"), tail = pipeline(@"w");
    size_t size = (size_t)getpagesize(); uint32_t *mem;
    if (posix_memalign((void **)&mem, size, size)) abort();
    memset(mem, 0, size); mem[0] = 11; mem[1] = 22; mem[2] = 33; mem[3] = 99;
    mtl_pool_add(mem, size);
    uint8_t *ub = (uint8_t *)mem + 64; uint32_t want = 0x87654321u; memcpy(ub + 2, &want, 4); ub[0] = 0x11; ub[1] = 0x22; ub[6] = 0x33; ub[7] = 0x44;
    uint8_t *producer = (uint8_t *)mem + 128; uint32_t changed = 0x12345678u; memcpy(producer, ub, 8); memcpy(producer + 2, &changed, 4);
    id<MTLBuffer> out = [g_dev newBufferWithLength:16 * 32 options:MTLResourceStorageModeShared]; res_add(out);
    state_reset();
    // Exercise the compact record through the production dispatcher before the
    // existing shader reads each stream. Its public state remains a full range.
    struct { op_hdr h; p_bind_vbuf1 b; } bindings[4] = {
        {{OP_BIND_VBUF1,24},{0,4,(uint64_t)mem}},
        {{OP_BIND_VBUF1,24},{14,4,(uint64_t)(mem+1)}},
        {{OP_BIND_VBUF1,24},{15,4,(uint64_t)(mem+2)}},
        {{OP_END,8},{0}}
    };
    uint64_t other, off; void *mb; mtl_gpu_addr((uint64_t)(mem + 3), 1, &mb, &off, &other);
    mtl_sub_begin(); mtl_exec((const uint8_t *)bindings);
    EXPECT("compact vertex replay restores first full range",1,S.vbuf[0].address==(uint64_t)mem&&S.vbuf[0].size==4);
    EXPECT("compact vertex replay restores high stream range",1,S.vbuf[15].address==(uint64_t)(mem+2)&&S.vbuf[15].size==4);
    id<MTL4RenderCommandEncoder> en = encoder(ps);
    bind_vbufs(en, NULL, NULL, NULL); capture(en, out, 0);
    uint64_t resolves = g_vbuf_resolve, sets = g_vbuf_set;
    for (int i = 0; i < 1000; i++) bind_vbufs(en, NULL, NULL, NULL);
    EXPECT("unchanged streams avoid lookups", 0, g_vbuf_resolve - resolves);
    EXPECT("unchanged table avoids writes", 0, g_vbuf_set - sets);
    capture(en, out, 1);
    // A converted stream changes the real table, even though the guest stream address is unchanged.
    enc_r_vbuf(en, VB_SLOT(0), other); capture(en, out, 2);
    bind_vbufs(en, NULL, NULL, NULL); capture(en, out, 3);
    // All vertex table writers must participate, including argument-buffer writes.
    enc_r_args(en, MTLRenderStageVertex, other, VB_SLOT(14)); bind_vbufs(en, NULL, NULL, NULL); capture(en, out, 4);
    enc_r_end(en);
    en = encoder(ps); bind_vbufs(en, NULL, NULL, NULL); capture(en, out, 5); enc_r_end(en); finish();
    mtl_sub_begin(); en = encoder(ps);
    S.vbuf[0].address = (uint64_t)(mem + 3); bind_vbufs(en, NULL, NULL, NULL); capture(en, out, 6); enc_r_end(en); finish();
    // The same guest address can acquire a new Metal GPU address. Hold the old buffer to prevent address recycling.
    id<MTLBuffer> old = (__bridge id<MTLBuffer>)mb;
    mtl_pool_del(mem); mtl_pool_add(mem, size);
    uint64_t newgpu; mtl_gpu_addr((uint64_t)(mem + 3), 1, &mb, &off, &newgpu);
    EXPECT("replacement buffer has a different GPU address", 1, old.gpuAddress + 12 != newgpu);
    mtl_sub_begin(); en = encoder(ps); resolves = g_vbuf_resolve;
    bind_vbufs(en, NULL, NULL, NULL); EXPECT("pool replacement resolves all streams", 3, g_vbuf_resolve - resolves);
    EXPECT("replacement address bound", newgpu, g_vt_addr[VB_SLOT(0)]);
    capture(en, out, 7); enc_r_end(en); finish();
    mtl_sub_begin(); S.vbuf[0].address = (uint64_t)(ub + 2); S.vbuf[0].size = 6;
    uint64_t copies = g_vbuf_copies, copy_bytes = g_vbuf_copy_bytes; en = encoder(ps);
    bind_vbufs(en, NULL, NULL, NULL); bind_vbufs(en, NULL, NULL, NULL); capture(en, out, 8); enc_r_end(en);
    EXPECT("unchanged unaligned binding reuses one copy", 1, g_vbuf_copies - copies);
    EXPECT("unaligned stream copy size", 6, g_vbuf_copy_bytes - copy_bytes);
    mtl_sub_copy((uint64_t)producer, (uint64_t)ub, 8);
    en = encoder(ps); bind_vbufs(en, NULL, NULL, NULL); capture(en, out, 9); enc_r_end(en); finish();
    EXPECT("unaligned stream readback", want, ((const uint32_t *)out.contents)[8 * 4]);
    EXPECT("unaligned stream refreshed after GPU write", changed, ((const uint32_t *)out.contents)[9 * 4]);
    memcpy(producer + 2, &want, 4);
    mtl_sub_begin(); mtl_sub_copy((uint64_t)producer, (uint64_t)ub, 8);
    en = encoder(ps); bind_vbufs(en, NULL, NULL, NULL); capture(en, out, 10); enc_r_end(en); finish();
    EXPECT("unaligned stream reads queued GPU write", want, ((const uint32_t *)out.contents)[10 * 4]);
    // A pool remap at the same guest address invalidates the snapshot even within one submission.
    mtl_sub_begin(); en = encoder(ps); bind_vbufs(en, NULL, NULL, NULL); capture(en, out, 11); enc_r_end(en);
    copies = g_vbuf_copies; mtl_pool_del(mem); mtl_pool_add(mem, size);
    en = encoder(ps); bind_vbufs(en, NULL, NULL, NULL); capture(en, out, 12); enc_r_end(en); finish();
    EXPECT("unaligned pool replacement makes a new copy", 1, g_vbuf_copies - copies);
    EXPECT("unaligned pool replacement readback", want, ((const uint32_t *)out.contents)[12 * 4]);
    // Every nonzero residue, a short odd-sized range, and a source write between two uses of the same binding.
    for (unsigned residue = 1; residue < 4; residue++) {
        uint32_t value = 0x76543210u + residue; memcpy(producer + residue, &value, 4);
        S.vbuf[0].address = (uint64_t)(ub + residue); S.vbuf[0].size = 5;
        mtl_sub_begin(); mtl_sub_copy((uint64_t)producer, (uint64_t)ub, 8);
        en = encoder(ps); bind_vbufs(en, NULL, NULL, NULL); capture(en, out, 12 + residue); enc_r_end(en); finish();
        EXPECT("byte-aligned GPU copy readback", value, ((const uint32_t *)out.contents)[(12 + residue) * 4]);
    }
    // Inline updates may still be deferred when the next draw needs their bytes as vertices.
    changed = 0xa1b2c3d4u; memcpy(producer + 3, &changed, 4);
    mtl_sub_begin(); mtl_sub_update(producer, (uint64_t)ub, 8);
    en = encoder(ps); bind_vbufs(en, NULL, NULL, NULL); capture(en, out, 16); enc_r_end(en); finish();
    EXPECT("unaligned stream reads deferred update", changed, ((const uint32_t *)out.contents)[16 * 4]);
    mtl_sub_begin(); mtl_sub_fill((uint64_t)ub, 8, 0x6d6d6d6du);
    en = encoder(ps); bind_vbufs(en, NULL, NULL, NULL); capture(en, out, 17); enc_r_end(en); finish();
    EXPECT("unaligned stream reads GPU fill", 0x6d6d6d6du, ((const uint32_t *)out.contents)[17 * 4]);
    // Begin the consumer without a CPU wait for the producer submission.
    mtl_sub_begin(); mtl_sub_copy((uint64_t)producer, (uint64_t)ub, 8); uint64_t prior = mtl_sub_commit();
    mtl_sub_begin(); en = encoder(ps); bind_vbufs(en, NULL, NULL, NULL); capture(en, out, 18); enc_r_end(en); finish();
    EXPECT("producer submission completed", 1, mtl_wait(prior, 5000000000ull));
    EXPECT("unaligned stream reads preceding submission", changed, ((const uint32_t *)out.contents)[18 * 4]);
    // A real vertex shader writes the source; storage writes are tracked separately from copy/update/fill ranges.
    S.vbuf[0].address = (uint64_t)(mem + 3); S.vbuf[0].size = 4;
    uint64_t ubgpu; mtl_gpu_addr((uint64_t)ub, 16, &mb, &off, &ubgpu);
    mtl_sub_begin(); en = encoder(ps); bind_vbufs(en, NULL, NULL, NULL); enc_r_vbuf(en, TF_SLOT, ubgpu); enc_r_draw(en, MTLPrimitiveTypePoint, 0, 1); enc_r_end(en);
    sbw_note((uint64_t)ub, 16, SBW_GPU);
    S.vbuf[0].address = (uint64_t)(ub + 2); S.vbuf[0].size = 6;
    en = encoder(ps); bind_vbufs(en, NULL, NULL, NULL); capture(en, out, 19); enc_r_end(en); finish();
    EXPECT("unaligned stream reads shader write", 22u << 16, ((const uint32_t *)out.contents)[19 * 4]);
    mtl_sub_begin(); en = encoder(ps); bind_vbufs(en, NULL, NULL, NULL); capture(en, out, 20); enc_r_end(en); copies = g_vbuf_copies;
    mtl_sub_update(producer, (uint64_t)mem + 256, 8);
    en = encoder(ps); bind_vbufs(en, NULL, NULL, NULL); capture(en, out, 21); enc_r_end(en); finish();
    EXPECT("unrelated uniform update reuses vertex copy", copies, g_vbuf_copies);
    EXPECT("reused unaligned stream readback", 22u << 16, ((const uint32_t *)out.contents)[21 * 4]);
    S.vbuf[0].address = (uint64_t)(mem + 3); S.vbuf[0].size = 4;
    const uint32_t *pixels = out.contents;
    for (int row = 0; row < 8; row++) {
        EXPECT("stream 0 readback", row == 2 || row >= 6 ? 99 : 11, pixels[row * 4]);
        EXPECT("stream 14 readback", 22, pixels[row * 4 + 1]);
        EXPECT("stream 15 readback", 33, pixels[row * 4 + 2]);
        EXPECT("zero buffer readback", 0, pixels[row * 4 + 3]);
    }
    // A 3-vertex draw of 12-byte RGB32F elements from a stream bound with 12 bytes: vertices 1 and 2 read zeros, though the pool holds other words there,
    // through the vertex table and the pulling layout alike; a draw inside the range binds the stream itself
    uint32_t *tri = mem + 128; for (int i = 0; i < 9; i++) tri[i] = 0x1000u + (uint32_t)i;
    nvn_refl rf; memset(&rf, 0, sizeof rf); rf.nv = 1; rf.v[0].nvn = 0;
    S.nattr = 1; S.attr[0] = (va_st){.fmt = 0x22, .offset = 0, .stream = 0}; S.stream[0].stride = 12; S.stream[0].divisor = 0;
    S.vbuf[0].address = (uint64_t)tri; S.vbuf[0].size = 12;
    p_draw dw = {.prim = 4, .first = 0, .count = 3, .instances = 1};
    uint64_t absent_last = 99;
    EXPECT("stream 16 has no known vertex range", 0, vstream_last(16, &dw, NULL, &absent_last));
    EXPECT("negative stream has no known vertex range", 0, vstream_last(-1, &dw, NULL, &absent_last));
    EXPECT("an absent stream leaves the range unknown", 99, absent_last);
    mtl_sub_begin(); copies = g_vbuf_copies; vbuf_prepare(&rf, &dw, NULL);
    EXPECT("bytes the draw reads past the bound size", 36, g_vbuf_need[0]);
    en = encoder_prepared(tail); bind_vbufs(en, NULL, NULL, NULL); capture(en, out, 22);
    pull_layout L; pull_layout_fill(&L, &rf, &dw, NULL);
    EXPECT("pulling layout reads the padded copy", g_vt_addr[VB_SLOT(0)] & ~3ull, L.s[0].base);
    enc_r_end(en); finish();
    EXPECT("padded stream copied once", 1, g_vbuf_copies - copies);
    EXPECT("vertex 0 inside the bound range", 0x1000u, ((const uint32_t *)out.contents)[22 * 4]);
    EXPECT("vertex 1 past the bound range reads zero", 0, ((const uint32_t *)out.contents)[22 * 4 + 1]);
    EXPECT("vertex 2 past the bound range reads zero", 0, ((const uint32_t *)out.contents)[22 * 4 + 2]);
    EXPECT("vertex 2's last word reads zero", 0, ((const uint32_t *)out.contents)[22 * 4 + 3]);
    dw.count = 1; mtl_sub_begin(); copies = g_vbuf_copies; vbuf_prepare(&rf, &dw, NULL);
    EXPECT("a draw inside the bound range needs no copy", 0, g_vbuf_need[0]);
    en = encoder_prepared(tail); bind_vbufs(en, NULL, NULL, NULL); capture(en, out, 23); enc_r_end(en); finish();
    EXPECT("in-range stream bound as it is", 0, g_vbuf_copies - copies);
    EXPECT("in-range stream reads the pool", 0x1003u, ((const uint32_t *)out.contents)[23 * 4 + 1]);
    S.stream[0].divisor = 1; p_draw inst = {.prim = 4, .first = 0, .count = 1, .instances = 2, .base_instance = 1};
    vbuf_prepare(&rf, &inst, NULL); EXPECT("per-instance stream: base instance + last instance", 36, g_vbuf_need[0]);
    p_draw_idx ix = {.prim = 4, .itype = 1, .count = 3, .instances = 2, .base_instance = 0, .ibuf = (uint64_t)mem};
    vbuf_prepare(&rf, NULL, &ix); EXPECT("indexed draw: per-instance stream bounded", 24, g_vbuf_need[0]);
    S.stream[0].divisor = 0; vbuf_prepare(&rf, NULL, &ix); EXPECT("indexed draw: per-vertex stream not scanned", 0, g_vbuf_need[0]);
    dw.count = 3; dw.ind = (uint64_t)mem; vbuf_prepare(&rf, &dw, NULL); EXPECT("indirect draw: not known on the CPU", 0, g_vbuf_need[0]);
    S.stream[0].stride = 0; dw.ind = 0; S.vbuf[0].size = 8; vbuf_prepare(&rf, &dw, NULL); EXPECT("stride 0: one element", 12, g_vbuf_need[0]);
    // A stream bound with size 0 at an unaligned address: no bytes to align, so no copy and no red line while nothing reads it; a draw that reads it gets zeros
    S.nattr = 0; S.vbuf[0] = (NVNbufferRange){1, 0}; unsigned reds = g_red_once[120];
    mtl_sub_begin(); copies = g_vbuf_copies; vbuf_prepare(NULL, NULL, NULL);
    en = encoder_prepared(tail); bind_vbufs(en, NULL, NULL, NULL); enc_r_end(en); finish();
    EXPECT("an unread empty stream is not copied", 0, g_vbuf_copies - copies);
    EXPECT("an unread empty stream logs no red line", reds, g_red_once[120]);
    S.nattr = 1; S.stream[0].stride = 12; S.vbuf[0] = (NVNbufferRange){(uint64_t)tri + 1, 0}; dw.count = 3;
    mtl_sub_begin(); copies = g_vbuf_copies; vbuf_prepare(&rf, &dw, NULL);
    EXPECT("a draw reads past an empty stream", 36, g_vbuf_need[0]);
    en = encoder_prepared(tail); bind_vbufs(en, NULL, NULL, NULL); capture(en, out, 24); enc_r_end(en); finish();
    EXPECT("the read empty stream is copied once", 1, g_vbuf_copies - copies);
    for (int i = 0; i < 4; i++) EXPECT("the read empty stream reads zero", 0, ((const uint32_t *)out.contents)[24 * 4 + i]);
    S.vbuf[0] = (NVNbufferRange){(uint64_t)tri, 8};
    S.nattr = 0; S.stream[0].stride = 0; vbuf_prepare(NULL, NULL, NULL);
    // Snowdrop and MGS4 bind the whole size of a buffer from an offset inside it. A direct draw within the mapped prefix uses its exact bound,
    // a draw with unknown CPU bounds (indirect or GPU-written indices) binds the contiguous mapped pool prefix, and a provably over-range draw fails.
    uint32_t *pool_tail = (uint32_t *)((uint8_t *)mem + size - 16);
    *pool_tail = 0x5a17c0deu;
    S.nattr = 1; S.attr[0] = (va_st){.fmt = 0x0a, .stream = 0}; S.stream[0].stride = 4;
    S.vbuf[0] = (NVNbufferRange){(uint64_t)pool_tail, 4};
    p_draw short_draw = {.first = 0, .count = 1, .instances = 1};
    mtl_sub_begin(); vbuf_prepare(&rf, &short_draw, NULL); en = encoder_prepared(ps);
    EXPECT("cache a fully mapped short binding", (uint64_t)-1, (uint64_t)bind_vbufs(en, &rf, &short_draw, NULL));
    S.vbuf[0].size = 32;
    p_draw_idx indexed = {.prim = 4, .itype = 1, .count = 3, .instances = 1, .base_vertex = 1, .ibuf = (uint64_t)(ub + 16)};
    uint16_t indices[] = {0, 2, 1};
    memcpy((void *)indexed.ibuf, indices, sizeof indices);
    indexed.ind = (uint64_t)mem;
    EXPECT("an indirect draw binds the mapped pool tail instead of reusing the 4-byte cache", (uint64_t)-1, (uint64_t)bind_vbufs(en, &rf, NULL, &indexed));
    EXPECT("indirect draw on physical pool records mapped tail length", 16, g_vbuf_prefix_bytes[0]);
    indexed.ind = 0;
    EXPECT("a direct draw can bind the mapped prefix", (uint64_t)-1, (uint64_t)bind_vbufs(en, &rf, &short_draw, NULL));
    EXPECT("format conversion uses the mapped prefix", 1, g_vbuf_prefix_mask);
    EXPECT("format conversion can read one vertex", 4, g_vbuf_prefix_bytes[0]);
    pull_layout_fill(&L, &rf, &short_draw, NULL);
    EXPECT("pulling can also bind the prefix", g_vt_addr[VB_SLOT(0)], L.s[0].base);
    capture(en, out, 25);
    short_draw.count = 5;
    EXPECT("a draw that reaches beyond the pool is rejected", 0, bind_vbufs(en, &rf, &short_draw, NULL));
    EXPECT("the next draw cannot reuse the mapped prefix", 0, g_vbuf_prefix_mask);
    pull_layout_fill(&L, &rf, &short_draw, NULL);
    EXPECT("pulling also rejects an out-of-pool fetch", 0, L.s[0].base);
    EXPECT("direct indexed draw can bind the mapped prefix", (uint64_t)-1, (uint64_t)bind_vbufs(en, &rf, NULL, &indexed));
    EXPECT("indexed prefix includes the largest index plus base vertex", 16, g_vbuf_prefix_bytes[0]);
    pull_layout_fill(&L, &rf, NULL, &indexed);
    EXPECT("indexed pulling can bind the same prefix", g_vt_addr[VB_SLOT(0)], L.s[0].base);
    // Primitive restart sentinels in CPU-readable index buffers do not count as vertex indices when restart is enabled.
    uint16_t rst_indices[] = {0, 0xffffu, 1};
    memcpy((void *)indexed.ibuf, rst_indices, sizeof rst_indices);
    S.restart = (p_prim_restart){.on = 0, .index = 0xffffu};
    EXPECT("0xffff index without restart enabled is rejected as out of pool", 0, bind_vbufs(en, &rf, NULL, &indexed));
    S.restart.on = 1;
    EXPECT("0xffff restart index with restart enabled binds real vertex prefix", (uint64_t)-1, (uint64_t)bind_vbufs(en, &rf, NULL, &indexed));
    EXPECT("restart-aware prefix excludes 0xffff sentinel", 12, g_vbuf_prefix_bytes[0]);
    S.restart.on = 0;
    memcpy((void *)indexed.ibuf, indices, sizeof indices);
    indexed.base_vertex = 2;
    EXPECT("indexed draw that reaches beyond the pool is rejected", 0, bind_vbufs(en, &rf, NULL, &indexed));
    indexed.base_vertex = -1;
    EXPECT("negative effective index is rejected", 0, bind_vbufs(en, &rf, NULL, &indexed));
    pull_layout_fill(&L, &rf, NULL, &indexed);
    EXPECT("pulling also rejects negative effective index", 0, L.s[0].base);
    indexed.base_vertex = 1;
    // Pending GPU copy into the index buffer (e.g. MGS4 dynamic VFX): CPU does not trust stale index bytes and binds the mapped pool tail.
    uint16_t stale_bad[] = {99, 99, 99};
    memcpy((void *)indexed.ibuf, stale_bad, sizeof stale_bad);
    pend_add(indexed.ibuf, sizeof indices, 2);
    EXPECT("pending index copy ignores stale CPU bytes and binds mapped pool tail", (uint64_t)-1, (uint64_t)bind_vbufs(en, &rf, NULL, &indexed));
    EXPECT("pending index copy uses pool tail length", 16, g_vbuf_prefix_bytes[0]);
    pull_layout_fill(&L, &rf, NULL, &indexed);
    EXPECT("indexed pulling with pending index copy also binds mapped pool tail", g_vt_addr[VB_SLOT(0)], L.s[0].base);
    enc_r_end(en); finish();
    EXPECT("mapped prefix reads its vertex", *pool_tail, ((const uint32_t *)out.contents)[25 * 4]);
    S.vbuf[0] = (NVNbufferRange){(uint64_t)tri, 8};
    S.nattr = 0; S.stream[0].stride = 0;
    // A stream at an address in no memory pool: reported when the vertex shader reads it (the draw is skipped), not when only a stale stream holds it; the other streams the
    // shader reads are still bound
    {
        static uint32_t outside[16];   // never added as a pool
        S.nattr = 2; S.attr[0] = (va_st){.fmt = 1, .offset = 0, .stream = 5}; S.vbuf[5] = (NVNbufferRange){(uint64_t)outside, sizeof outside};
        S.attr[1] = (va_st){.fmt = 0x0a, .offset = 0, .stream = 0}; rf.nv = 2; rf.v[1].nvn = 1;   // a second input, from stream 0
        mtl_sub_begin(); en = encoder_prepared(tail);
        g_vt_valid &= ~(1u << VB_SLOT(0));
        EXPECT("a read stream in no pool is reported", 5, bind_vbufs(en, &rf, NULL, NULL));
        EXPECT("the other streams the shader reads are still bound", 1, (g_vt_valid >> VB_SLOT(0) & 1) && g_vt_addr[VB_SLOT(0)] != 0);
        rf.nv = 1; S.nattr = 1;
        S.attr[0].stream = 0;
        EXPECT("an unread stream in no pool is not", (uint64_t)-1, (uint64_t)bind_vbufs(en, &rf, NULL, NULL));
        EXPECT("without the shader's inputs nothing is reported", (uint64_t)-1, (uint64_t)bind_vbufs(en, NULL, NULL, NULL));
        enc_r_end(en); finish();
        S.vbuf[5] = (NVNbufferRange){0, 0}; S.attr[0] = S.attr[1] = (va_st){0}; S.nattr = 0;
    }
    // Only the streams the vertex shader's inputs read are looked up, bound (bind_vbufs) and laid out (pull_layout_fill): a stream an earlier mesh left bound costs a draw
    // nothing and leaves its table slot alone (Donkey Kong Bananza kept 14 of 16 bound). With no shader given every bound stream is still bound and laid out
    {
        NVNbufferRange keep[16]; memcpy(keep, S.vbuf, sizeof keep); memset(S.vbuf, 0, sizeof S.vbuf);
        uint32_t *read = mem + 256, *stale = mem + 512;   // both in the pool, 4-byte aligned
        S.nattr = 2; S.attr[0] = (va_st){.fmt = 0x0a, .offset = 0, .stream = 0}; S.attr[1] = (va_st){.fmt = 0x0a, .offset = 0, .stream = 3};   // attribute 1 is no input of the shader
        S.stream[0].stride = 4; S.stream[3].stride = 4;
        S.vbuf[0] = (NVNbufferRange){(uint64_t)read, 16}; S.vbuf[3] = (NVNbufferRange){(uint64_t)stale, 16};
        p_draw one = {.prim = 4, .first = 0, .count = 3, .instances = 1};
        uint64_t read_gpu = 0, stale_gpu = 0, o_; void *b_; mtl_gpu_addr((uint64_t)read, 16, &b_, &o_, &read_gpu); mtl_gpu_addr((uint64_t)stale, 16, &b_, &o_, &stale_gpu);
        mtl_sub_begin(); vbuf_prepare(&rf, &one, NULL); en = encoder_prepared(tail);
        g_vt_valid &= ~((1u << VB_SLOT(0)) | (1u << VB_SLOT(3))); g_vt_addr[VB_SLOT(3)] = 0;
        uint64_t seen = g_vbuf_resolve + g_vbuf_reuse, red = g_red_once[159];
        EXPECT("the draw's streams are bound", (uint64_t)-1, (uint64_t)bind_vbufs(en, &rf, &one, NULL));
        EXPECT("the stream the shader reads is bound", 1, (g_vt_valid >> VB_SLOT(0) & 1) && g_vt_addr[VB_SLOT(0)] == read_gpu);
        EXPECT("a bound stream the shader does not read is not bound", 0, g_vt_valid >> VB_SLOT(3) & 1);
        EXPECT("its table slot is left alone", 0, g_vt_addr[VB_SLOT(3)]);
        EXPECT("only the read stream is looked up", 1, g_vbuf_resolve + g_vbuf_reuse - seen);
        pull_layout L2; pull_layout_fill(&L2, &rf, &one, NULL);
        EXPECT("the pulling layout holds the stream the shader reads", read_gpu, L2.s[0].base);
        EXPECT("and not the one it does not read", 0, L2.s[3].base);
        EXPECT("whose attribute has no state word (it is never fetched)", 0, L2.attr[1]);
        EXPECT("the attribute the shader reads keeps its state word", 1, L2.attr[0] != 0);
        EXPECT("an unread stream left out of the layout is not reported as in no pool", red, g_red_once[159]);
        seen = g_vbuf_resolve + g_vbuf_reuse;
        EXPECT("with no shader given nothing is reported", (uint64_t)-1, (uint64_t)bind_vbufs(en, NULL, NULL, NULL));
        EXPECT("and every bound stream is bound", 1, (g_vt_valid >> VB_SLOT(3) & 1) && g_vt_addr[VB_SLOT(3)] == stale_gpu && g_vt_addr[VB_SLOT(0)] == read_gpu);
        EXPECT("each of them looked up", 2, g_vbuf_resolve + g_vbuf_reuse - seen);
        pull_layout_fill(&L2, NULL, &one, NULL);
        EXPECT("with no shader given the layout holds every bound stream", 1, L2.s[0].base == read_gpu && L2.s[3].base == stale_gpu && L2.attr[1] != 0);
        enc_r_end(en); finish();
        memcpy(S.vbuf, keep, sizeof keep); S.attr[0] = S.attr[1] = (va_st){0}; S.nattr = 0; S.stream[0].stride = 0; S.stream[3].stride = 0; vbuf_prepare(NULL, NULL, NULL);
    }
    // Sparse virtual vertex buffer whose declared size spans unmapped tail pages (RE Engine indirect vertex streams on Monster Hunter Stories 3):
    // an indirect draw (unknown fetched range) binds the contiguous mapped prefix of a virtual pool, while a direct draw that demonstrably reads
    // past the mapped prefix or an indirect draw on a non-virtual pool still fails.
    {
        size_t pg = (size_t)getpagesize();
        uint8_t *vmem = NULL;
        if (posix_memalign((void **)&vmem, pg, pg)) abort();
        memset(vmem, 0, pg);
        mtl_pool_add_flags(vmem, pg, NVN_MEMORY_POOL_FLAGS_VIRTUAL);
        NVNbufferRange keep[16]; memcpy(keep, S.vbuf, sizeof keep); memset(S.vbuf, 0, sizeof S.vbuf);
        S.nattr = 1; S.attr[0] = (va_st){.fmt = 0x0a, .offset = 0, .stream = 0}; S.stream[0].stride = 4;
        rf.nv = 1; rf.v[0].nvn = 0;
        S.vbuf[0] = (NVNbufferRange){(uint64_t)(uintptr_t)vmem, pg * 4};
        p_draw ind = {.prim = 4, .ind = (uint64_t)(uintptr_t)mem};
        p_draw over = {.prim = 4, .first = 0, .count = (int)(pg / 4 + 4), .instances = 1};
        uint64_t vgpu = 0, o_ = 0; void *b_ = NULL; mtl_gpu_addr((uint64_t)(uintptr_t)vmem, pg, &b_, &o_, &vgpu);
        mtl_sub_begin(); en = encoder_prepared(tail);
        EXPECT("indirect draw binds sparse virtual prefix", (uint64_t)-1, (uint64_t)bind_vbufs(en, &rf, &ind, NULL));
        EXPECT("sparse prefix mask set", 1, (g_vbuf_prefix_mask >> 0) & 1);
        EXPECT("sparse prefix length matches mapped run", pg, g_vbuf_prefix_bytes[0]);
        EXPECT("sparse prefix bound GPU address matches pool base", vgpu, g_vt_addr[VB_SLOT(0)]);
        pull_layout Lp; pull_layout_fill(&Lp, &rf, &ind, NULL);
        EXPECT("pulling layout binds sparse virtual prefix", vgpu, Lp.s[0].base);
        EXPECT("direct draw past sparse mapped prefix still fails", 0, (uint64_t)bind_vbufs(en, &rf, &over, NULL));
        uint64_t p_gpu = 0; mtl_gpu_addr((uint64_t)(uintptr_t)mem, size, &b_, &o_, &p_gpu);
        S.vbuf[0] = (NVNbufferRange){(uint64_t)(uintptr_t)mem, 1024 * 1024};
        EXPECT("indirect draw on physical pool binds mapped pool prefix", (uint64_t)-1, (uint64_t)bind_vbufs(en, &rf, &ind, NULL));
        EXPECT("physical pool prefix length matches pool size", size, g_vbuf_prefix_bytes[0]);
        EXPECT("physical pool prefix GPU address matches pool base", p_gpu, g_vt_addr[VB_SLOT(0)]);
        pull_layout_fill(&Lp, &rf, &ind, NULL);
        EXPECT("pulling layout binds physical pool prefix", p_gpu, Lp.s[0].base);
        enc_r_end(en); finish();
        memcpy(S.vbuf, keep, sizeof keep); S.attr[0] = (va_st){0}; S.nattr = 0; S.stream[0].stride = 0;
        mtl_pool_del(vmem); mtl_drain(); free(vmem);
    }
    native_half3(out, (uint8_t *)mem + 512, (uint8_t *)mem + 576);
    native_byte_streams(out, (uint8_t *)mem + 640, (uint8_t *)mem + 768);
    padded_rebind_replay(tail, out, tri);
    // CPU-only binding microbenchmark, after GPU validation; reports overhead, not game frame time.
    {
        bind_vbufs(nil, NULL, NULL, NULL); uint64_t start = bp_now(), r = g_vbuf_resolve, w = g_vbuf_set;
        for (int i = 0; i < 200000; i++) bind_vbufs(nil, NULL, NULL, NULL);
        printf("bindings cached: %.2f ns/draw, lookups=%llu writes=%llu\n", (bp_now() - start) / 200000.0,
            (unsigned long long)(g_vbuf_resolve - r), (unsigned long long)(g_vbuf_set - w));
    }
    mtl_pool_del(mem); mtl_drain(); old = nil; free(mem);
    printf("t_vbuf: %d checks, %d failed\n", checks, failed); return failed != 0;
} }
