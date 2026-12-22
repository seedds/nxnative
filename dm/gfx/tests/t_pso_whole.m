// Direct-whole Metal 4 render pipelines (pso_whole_direct in nvn_mtl.m):
// Checks: non-pulling rasterizing render pipelines compile and archive whole (concrete colour state, 0 specializations) and draw bit-identical pixels
// to MTLDevice; depth/stencil format variants share one whole pipeline in g_pbase; 0-vertex-input whole pipelines write to NNNNN-M.mtl4a (never
// p*.mtl4a) and reload from the archive with 0 compiles; pulling stand-ins (PSO_PULL) keep unspecialized bases (sharing 1 base across colour states,
// writing to p*.mtl4a); PSO_WHOLE ([[primitive_id]]) archives and reloads with compile=0 while still refusing SRC1+MRT with NSError; non-PSO_WHOLE
// SRC1+MRT stays on unspecialized base + specialization; DM_PSO_WHOLE=0 reverts to base+specialization and changes warm_keys_env_hash;
// mtl4_export_colors exports concrete attachments for whole descriptors and Unspecialized for pulling bases.
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } else printf("ok: %s\n", label); } while (0)

static id<MTLCommandQueue> g_q;
static int same4(const float a[4], const float b[4]) {
    for (int i = 0; i < 4; i++) if (a[i] != b[i]) return 0;
    return 1;
}
static NSArray<NSString *> *mtl4a_files(NSString *dir) {
    NSArray<NSString *> *all = [NSFileManager.defaultManager contentsOfDirectoryAtPath:dir error:nil] ?: @[];
    return [all filteredArrayUsingPredicate:[NSPredicate predicateWithFormat:@"self ENDSWITH '.mtl4a'"]];
}
static MTLRenderPipelineDescriptor *mk_desc(id<MTLFunction> vf, id<MTLFunction> ff, int with_vd, MTLPixelFormat f0, int blend, MTLColorWriteMask m0, MTLPixelFormat dfmt) {
    MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new];
    d.vertexFunction = vf; d.fragmentFunction = ff;
    MTLVertexDescriptor *vd = [MTLVertexDescriptor vertexDescriptor];
    if (with_vd) {
        vd.attributes[0].format = MTLVertexFormatFloat4; vd.attributes[0].bufferIndex = 16;
        vd.layouts[16].stride = 16; vd.layouts[16].stepFunction = MTLVertexStepFunctionConstant; vd.layouts[16].stepRate = 0;
    }
    d.vertexDescriptor = vd;
    d.colorAttachments[0].pixelFormat = f0; d.colorAttachments[0].writeMask = m0;
    if (blend) {
        d.colorAttachments[0].blendingEnabled = YES;
        d.colorAttachments[0].sourceRGBBlendFactor = d.colorAttachments[0].sourceAlphaBlendFactor = MTLBlendFactorSourceAlpha;
        d.colorAttachments[0].destinationRGBBlendFactor = d.colorAttachments[0].destinationAlphaBlendFactor = MTLBlendFactorOneMinusSourceAlpha;
    }
    d.depthAttachmentPixelFormat = dfmt;
    return d;
}
static void draw_pixel(id<MTLRenderPipelineState> ps, MTLPixelFormat f0, float out[4]) {
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:f0 width:4 height:4 mipmapped:NO];
    td.usage = MTLTextureUsageRenderTarget; td.storageMode = MTLStorageModeShared;
    id<MTLTexture> t = [g_dev newTextureWithDescriptor:td];
    MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor new];
    rp.colorAttachments[0].texture = t; rp.colorAttachments[0].loadAction = MTLLoadActionClear;
    rp.colorAttachments[0].clearColor = MTLClearColorMake(1, 0, 0, 1); rp.colorAttachments[0].storeAction = MTLStoreActionStore;
    static id<MTLBuffer> one;
    if (!one) { float v[4] = {1, 1, 1, 1}; one = [g_dev newBufferWithBytes:v length:sizeof v options:MTLResourceStorageModeShared]; }
    id<MTLCommandBuffer> cb = [g_q commandBuffer];
    id<MTLRenderCommandEncoder> e = [cb renderCommandEncoderWithDescriptor:rp];
    [e setRenderPipelineState:ps]; [e setVertexBuffer:one offset:0 atIndex:16];
    [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3]; [e endEncoding];
    [cb commit]; [cb waitUntilCompleted];
    if (f0 == MTLPixelFormatRGBA8Unorm) {
        uint8_t p[4]; [t getBytes:p bytesPerRow:16 fromRegion:MTLRegionMake2D(1, 1, 1, 1) mipmapLevel:0];
        for (int i = 0; i < 4; i++) out[i] = p[i] / 255.0f;
    } else {
        __fp16 p[4]; [t getBytes:p bytesPerRow:32 fromRegion:MTLRegionMake2D(1, 1, 1, 1) mipmapLevel:0];
        for (int i = 0; i < 4; i++) out[i] = (float)p[i];
    }
}

int main(void) { @autoreleasepool {
    char dir[] = "/tmp/t_pso_whole.XXXXXX";
    if (!mkdtemp(dir)) abort();
    NSString *dir_s = @(dir); if (!dir_s) abort();
    setenv("DM_PSO_ARCHIVE", dir, 1); setenv("DM_PSO_MANIFEST", "off", 1); setenv("DM_PSO_USER", "/dev/null", 1);
    setenv("DM_PSO_PREBUILD", "0", 1); setenv("DM_NVN_PREDICT", "0", 1); setenv("DM_PSO_MTL4", "1", 1); unsetenv("DM_PSO_WHOLE");
    mtl_init(); pso4_init();
    if (!g_comp4) { printf("no Metal 4 compiler on this system: nothing to check\n"); return 0; }
    g_q = [g_dev newCommandQueue];
    NSError *err = nil;
    NSString *src = @"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct V { float4 p [[position]]; }; struct I { float4 a [[attribute(0)]]; };\n"
        "vertex V vs(I in [[stage_in]], uint id [[vertex_id]]) { V o; float2 uv = float2((id<<1)&2, id&2); o.p = float4(uv*2-1, 0, in.a.w); return o; }\n"
        "vertex V vs0(uint id [[vertex_id]]) { V o; float2 uv = float2((id<<1)&2, id&2); o.p = float4(uv*2-1, 0, 1); return o; }\n"
        "fragment float4 fs() { return float4(0.5, 0.25, 1.0, 0.5); }\n"
        "fragment float4 fs_prim(uint pid [[primitive_id]]) { return float4(float(pid) * 0.25, 0.5, 0.25, 1.0); }\n"
        "struct Dual { float4 c0 [[color(0), index(0)]]; float4 c1 [[color(0), index(1)]]; };\n"
        "fragment Dual fs_dual() { return {float4(0.25, 0.5, 0.75, 1.0), float4(0.5, 0.5, 0.5, 0.5)}; }\n";
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:src options:nil error:&err];
    id<MTLLibrary> lib_dev = [g_dev newLibraryWithSource:[src stringByAppendingString:@"// dev\n"] options:nil error:&err];
    CHECK(lib != nil && lib_dev != nil, "synthetic libraries compile");
    if (!lib || !lib_dev) return 1;
    lib_tag(lib, @"whole_test.metallib");
    id<MTLFunction> vs = fn4_note([lib newFunctionWithName:@"vs"], lib, @"vs", nil);
    id<MTLFunction> vs0 = fn4_note([lib newFunctionWithName:@"vs0"], lib, @"vs0", nil);
    id<MTLFunction> fs = fn4_note([lib newFunctionWithName:@"fs"], lib, @"fs", nil);
    id<MTLFunction> fs_prim = fn4_note([lib newFunctionWithName:@"fs_prim"], lib, @"fs_prim", nil);
    id<MTLFunction> fs_dual = fn4_note([lib newFunctionWithName:@"fs_dual"], lib, @"fs_dual", nil);
    id<MTLFunction> vs_dev = [lib_dev newFunctionWithName:@"vs"], fs_dev = [lib_dev newFunctionWithName:@"fs"];

    // 1. Direct-whole: distinct colour states build distinct whole pipelines with 0 specializations and match MTLDevice pixels.
    {
        uint64_t built0 = g_pb_built, spec0 = g_pb_spec, reused0 = g_pb_reused;
        MTLRenderPipelineDescriptor *d1 = mk_desc(vs, fs, 1, MTLPixelFormatRGBA8Unorm, 1, MTLColorWriteMaskAll, MTLPixelFormatInvalid);
        MTLRenderPipelineDescriptor *d2 = mk_desc(vs, fs, 1, MTLPixelFormatRGBA16Float, 0, MTLColorWriteMaskRed | MTLColorWriteMaskGreen, MTLPixelFormatInvalid);
        MTLRenderPipelineDescriptor *d1_depth = mk_desc(vs, fs, 1, MTLPixelFormatRGBA8Unorm, 1, MTLColorWriteMaskAll, MTLPixelFormatDepth32Float);
        CHECK(pso_whole_direct(d1) == 1 && pso_whole_direct(d2) == 1, "normal render descriptors are direct-whole");
        id<MTLRenderPipelineState> p1 = pso_build(d1, 0, &err), p2 = pso_build(d2, 0, &err), p1d = pso_build(d1_depth, 0, &err);
        CHECK(p1 != nil && p2 != nil && p1d != nil, "direct-whole pipelines build");
        CHECK(g_pb_built == built0 + 2 && g_pb_spec == spec0, "two colour states compiled whole with 0 specializations");
        CHECK(g_pb_reused == reused0 + 1 && p1d == p1, "depth/stencil format variant shares the exact same whole pipeline object");
        id<MTLRenderPipelineState> r1 = [g_dev newRenderPipelineStateWithDescriptor:mk_desc(vs_dev, fs_dev, 1, MTLPixelFormatRGBA8Unorm, 1, MTLColorWriteMaskAll, MTLPixelFormatInvalid) error:&err];
        id<MTLRenderPipelineState> r2 = [g_dev newRenderPipelineStateWithDescriptor:mk_desc(vs_dev, fs_dev, 1, MTLPixelFormatRGBA16Float, 0, MTLColorWriteMaskRed | MTLColorWriteMaskGreen, MTLPixelFormatInvalid) error:&err];
        float a1[4], b1[4], a2[4], b2[4];
        draw_pixel(p1, MTLPixelFormatRGBA8Unorm, a1); draw_pixel(r1, MTLPixelFormatRGBA8Unorm, b1);
        draw_pixel(p2, MTLPixelFormatRGBA16Float, a2); draw_pixel(r2, MTLPixelFormatRGBA16Float, b2);
        CHECK(same4(a1, b1) && same4(a2, b2), "direct-whole pipelines render bit-identical pixels to MTLDevice");
    }

    // 2. 0-vertex-input direct-whole pipeline writes to NNNNN-M.mtl4a (never p*.mtl4a) and reloads from archive with compile=0.
    {
        arch_flush_wait();
        for (NSString *f in [NSFileManager.defaultManager contentsOfDirectoryAtPath:@(dir) error:nil])
            unlink([@(dir) stringByAppendingPathComponent:f].fileSystemRepresentation);
        nvn_hm_clear(&g_pbase, hm_rel); g_arch4 = @[]; g_arch4p = @[];
        MTLRenderPipelineDescriptor *d0 = mk_desc(vs0, fs, 0, MTLPixelFormatRGBA8Unorm, 0, MTLColorWriteMaskAll, MTLPixelFormatInvalid);
        CHECK(pso_whole_direct(d0) == 1, "0-vertex-input non-pull descriptor is direct-whole");
        CHECK(pso_build(d0, 0, &err) != nil, "0-vertex-input whole pipeline builds");
        arch_flush_wait();
        NSArray<NSString *> *files = mtl4a_files(dir_s);
        NSString *first = files.count == 1 ? files[0] : nil;
        CHECK(first != nil && ![first hasPrefix:@"p"], "0-vertex-input whole pipeline writes to NNNNN-M.mtl4a, not p*.mtl4a");
        NSString *apath = first ? [dir_s stringByAppendingPathComponent:first] : nil;
        id<MTL4Archive> a = apath ? [g_dev newArchiveWithURL:[NSURL fileURLWithPath:apath] error:&err] : nil;
        nvn_hm_clear(&g_pbase, hm_rel); g_arch4 = a ? @[a] : @[];
        uint64_t arch0 = g_pb_archived, built0 = g_pb_built, spec0 = g_pb_spec;
        int archived = 0;
        id<MTLRenderPipelineState> reloaded = pso_build_ex_a(d0, 0, &err, 0, &archived);
        CHECK(reloaded != nil && archived == 1, "0-vertex-input whole pipeline reloads from archive with compile=0 and archived=1");
        CHECK(g_pb_archived == arch0 + 1 && g_pb_built == built0 && g_pb_spec == spec0, "reloaded whole pipeline compiles and specializes nothing");
        g_arch4 = @[];
    }

    // 3. Pulling stand-in (PSO_PULL): stays unspecialized, shares 1 base across colour states, writes to p*.mtl4a.
    {
        for (NSString *f in [NSFileManager.defaultManager contentsOfDirectoryAtPath:@(dir) error:nil])
            unlink([@(dir) stringByAppendingPathComponent:f].fileSystemRepresentation);
        nvn_hm_clear(&g_pbase, hm_rel);
        uint64_t built0 = g_pb_built, reused0 = g_pb_reused, spec0 = g_pb_spec;
        MTLRenderPipelineDescriptor *p1 = mk_desc(vs0, fs, 0, MTLPixelFormatRGBA8Unorm, 0, MTLColorWriteMaskAll, MTLPixelFormatInvalid); p1.label = PSO_PULL;
        MTLRenderPipelineDescriptor *p2 = mk_desc(vs0, fs, 0, MTLPixelFormatRGBA16Float, 1, MTLColorWriteMaskRed, MTLPixelFormatInvalid); p2.label = PSO_PULL;
        CHECK(pso_whole_direct(p1) == 0 && pso_whole_direct(p2) == 0, "PSO_PULL descriptors stay on unspecialized bases");
        CHECK(pso_build(p1, 0, &err) != nil && pso_build(p2, 0, &err) != nil, "pulling stand-ins build via base + specialization");
        CHECK(g_pb_built == built0 + 1 && g_pb_reused == reused0 + 1 && g_pb_spec == spec0 + 2, "pulling stand-ins share 1 base and specialize twice");
        arch_flush_wait();
        NSArray<NSString *> *files = mtl4a_files(@(dir));
        CHECK(files.count == 1 && [files[0] hasPrefix:@"p"], "pulling base writes to p*.mtl4a");
    }

    // 4. PSO_WHOLE ([[primitive_id]]) archives into NNNNN-M.mtl4a, reloads with compile=0, and still refuses SRC1+MRT.
    {
        for (NSString *f in [NSFileManager.defaultManager contentsOfDirectoryAtPath:@(dir) error:nil])
            unlink([@(dir) stringByAppendingPathComponent:f].fileSystemRepresentation);
        nvn_hm_clear(&g_pbase, hm_rel);
        MTLRenderPipelineDescriptor *dp = mk_desc(vs0, fs_prim, 0, MTLPixelFormatRGBA8Unorm, 0, MTLColorWriteMaskAll, MTLPixelFormatInvalid);
        dp.label = PSO_WHOLE;
        CHECK(pso_whole_direct(dp) == 1, "PSO_WHOLE is direct-whole");
        CHECK(pso_build(dp, 0, &err) != nil, "PSO_WHOLE builds");
        arch_flush_wait();
        NSArray<NSString *> *files = mtl4a_files(dir_s);
        NSString *first = files.count == 1 ? files[0] : nil;
        CHECK(first != nil && ![first hasPrefix:@"p"], "PSO_WHOLE archives into NNNNN-M.mtl4a");
        NSString *apath = first ? [dir_s stringByAppendingPathComponent:first] : nil;
        id<MTL4Archive> a = apath ? [g_dev newArchiveWithURL:[NSURL fileURLWithPath:apath] error:&err] : nil;
        nvn_hm_clear(&g_pbase, hm_rel); g_arch4 = a ? @[a] : @[];
        CHECK(pso_build_ex(dp, 0, &err, 0) != nil, "PSO_WHOLE reloads from archive with compile=0");
        g_arch4 = @[];
        // SRC1+MRT on PSO_WHOLE still fails with NSError; non-PSO_WHOLE SRC1+MRT stays on base+specialization.
        MTLRenderPipelineDescriptor *dm = mk_desc(vs0, fs_dual, 0, MTLPixelFormatRGBA16Float, 1, MTLColorWriteMaskAll, MTLPixelFormatInvalid);
        dm.colorAttachments[0].destinationRGBBlendFactor = MTLBlendFactorSource1Color;
        dm.colorAttachments[1].pixelFormat = MTLPixelFormatRGBA16Float; dm.colorAttachments[1].writeMask = MTLColorWriteMaskNone;
        CHECK(pso_desc_has_src1_mrt(dm) == 1 && pso_whole_direct(dm) == 0, "non-PSO_WHOLE SRC1+MRT stays on unspecialized base");
        uint64_t spec0 = g_pb_spec;
        CHECK(pso_build(dm, 0, &err) != nil && g_pb_spec == spec0 + 1, "SRC1+MRT compiles through Metal 4 base specialization");
        MTLRenderPipelineDescriptor *dmw = [dm copy]; dmw.label = PSO_WHOLE; err = nil;
        CHECK(pso_build(dmw, 0, &err) == nil && err != nil, "PSO_WHOLE with SRC1+MRT returns NSError");
    }

    // 5. DM_PSO_WHOLE=0 reverts to base+specialization and changes warm_keys_env_hash; mtl4_export_colors emits concrete vs Unspecialized.
    {
        MTLRenderPipelineDescriptor *d = mk_desc(vs, fs, 1, MTLPixelFormatRGBA8Unorm, 1, MTLColorWriteMaskRed | MTLColorWriteMaskGreen, MTLPixelFormatInvalid);
        MTLRenderPipelineDescriptor *dp = [d copy]; dp.label = PSO_PULL;
        int ok1 = 1, ok2 = 1;
        NSArray<NSDictionary *> *cw = mtl4_export_colors(pso_desc4(d, !pso_whole_direct(d), 0).colorAttachments, &ok1);
        NSArray<NSDictionary *> *cp = mtl4_export_colors(pso_desc4(dp, !pso_whole_direct(dp), 0).colorAttachments, &ok2);
        CHECK(ok1 && cw.count == 1 && [cw[0][@"pixel_format"] isEqualToString:@"RGBA8Unorm"] && [cw[0][@"blending_state"] isEqualToString:@"Enabled"], "export emits concrete colour state for direct-whole");
        CHECK(ok2 && cp.count == 8 && [cp[0][@"pixel_format"] isEqualToString:@"Unspecialized"], "export emits Unspecialized colour state for PSO_PULL");

        char mdir[] = "/tmp/t_pso_whole_msl.XXXXXX";
        if (!mkdtemp(mdir)) abort();
        NSString *mdir_s = @(mdir); if (!mdir_s) abort();
        [[NSData dataWithBytes:"x" length:1] writeToFile:[mdir_s stringByAppendingPathComponent:@"dummy.metallib"] atomically:YES];
        NSString *saved_msl = g_msl_dir; NSMutableDictionary *saved_shmap = g_shmap;
        g_msl_dir = mdir_s; g_shmap = [NSMutableDictionary dictionaryWithObject:@"vertex" forKey:@"aaaa"];
        uint8_t h1[32], h0[32];
        int got1 = warm_keys_env_hash(h1);
        setenv("DM_PSO_WHOLE", "0", 1); g_pso_whole = -1;
        CHECK(pso_whole_on() == 0 && pso_whole_direct(d) == 0, "DM_PSO_WHOLE=0 disables direct-whole");
        int got0 = warm_keys_env_hash(h0);
        CHECK(got1 && got0 && memcmp(h1, h0, 32) != 0, "warm_keys_env_hash changes when DM_PSO_WHOLE toggles");
        nvn_hm_clear(&g_pbase, hm_rel);
        uint64_t spec0 = g_pb_spec;
        CHECK(pso_build(d, 0, &err) != nil && g_pb_spec == spec0 + 1, "DM_PSO_WHOLE=0 compiles via base + specialization");
        g_msl_dir = saved_msl; g_shmap = saved_shmap;
        [NSFileManager.defaultManager removeItemAtPath:@(mdir) error:nil];
    }

    [NSFileManager.defaultManager removeItemAtPath:@(dir) error:nil];
    printf("direct-whole pipelines: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
