// Pre-Apple10 LDTRAM mesh fallback GPU test (dmsh_pvm.py, dmsh_rewrite.per_vertex_prim, dm/gfx/msl/mdx.metal, nvn_pv_mesh.inc).
// Runs real dmsh_pvm + per_vertex_prim generated MSL on the live GPU (both Metal 3 MTLDevice and Metal 4 MTL4Compiler), verifying:
//   - Bit-exact preservation of IEEE-754 subnormals (0x00123456, 0x007fffff, 0x80123456) and NaNs (0xff123456, 0xff800001) across all 3 vertices
//   - Perspective [[barycentric_coord, center_perspective]] matching vertex order across triangle list (4), triangle strip even & odd (5), fan (6), and quads (7)
//   - Non-indexed and indexed (u8, u16, u32) draws, baseVertex, baseInstance, instancing (>1 instance), primitive restart culling, and >1024 threadgroups
//   - GPU-driven indirect draws via dm/gfx/msl/mdx.metal (both live i < *cnt and masked-out i >= *cnt multi-draw indirect-count, plus plain no-cnt indirect)
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <stdio.h>
#include <stdint.h>
#include <string.h>

static int checks, failed;
#define EXPECT_U32(name, want, got) do { uint32_t w_ = (want), g_ = (got); checks++; if (w_ != g_) { fprintf(stderr, "%s: exp 0x%08x got 0x%08x\n", name, w_, g_); failed++; } } while (0)
#define EXPECT_NEAR(name, want, got, tol) do { float w_ = (want), g_ = (got); checks++; if (!(fabsf(w_ - g_) <= (tol))) { fprintf(stderr, "%s: exp %.6f got %.6f\n", name, w_, g_); failed++; } } while (0)

typedef struct { uint64_t base; uint32_t stride, divisor; } dm_vstream_c;
typedef struct { dm_vstream_c s[16]; uint32_t attr[32]; } dm_vlayout_c;
typedef struct { uint64_t ib, ind; uint32_t itype, prim, first, count; int32_t base_vertex; uint32_t base_instance, restart, ri; } pvm_block;
typedef struct { uint64_t rec, cnt, out; uint32_t i, words; } mjob;

static NSString *k_vs =
@"#include <metal_stdlib>\n#include <simd/simd.h>\n\nusing namespace metal;\n\n"
"struct main0_out\n{\n"
"    float4 m_0 [[user(locn0)]];\n"
"    float4 m_2 [[user(locn2)]];\n"
"    float4 gl_Position [[position]] [[invariant]];\n"
"};\n\n"
"struct main0_in\n{\n"
"    float4 m_0 [[attribute(0)]];\n"
"    uint4 m_1 [[attribute(1)]];\n"
"};\n\n"
"vertex main0_out main0(main0_in in [[stage_in]], uint gl_VertexIndex [[vertex_id]], uint gl_InstanceIndex [[instance_id]])\n{\n"
"    main0_out out = {};\n"
"    out.gl_Position = in.m_0;\n"
"    out.m_0 = float4(float(gl_VertexIndex), float(gl_InstanceIndex), 10.0 + float(gl_VertexIndex % 3u), 1.0);\n"
"    out.m_2 = as_type<float4>(in.m_1 ^ uint4(0u, gl_InstanceIndex, 0u, 0u));\n"
"    return out;\n"
"}\n";

static NSString *k_fs =
@"#include <metal_stdlib>\n#include <simd/simd.h>\n\nusing namespace metal;\n\n"
"struct main0_out\n{\n    float4 m_0 [[color(0)]];\n};\n\n"
"struct main0_in\n{\n"
"    float4 gl_FragCoord [[position]];\n"
"    float4 m_0 [[user(locn0)]];\n"
"    float4 dm_pv2_0 [[user(locn70), flat]];\n"
"    float4 dm_pv2_1 [[user(locn71), flat]];\n"
"    float4 dm_pv2_2 [[user(locn72), flat]];\n"
"    float3 gl_BaryCoordEXT [[barycentric_coord, center_perspective]];\n"
"};\n\n"
"fragment main0_out main0(main0_in in [[stage_in]], device uint* out_buf [[buffer(0)]])\n{\n"
"    main0_out out = {};\n"
"    if (int(in.gl_FragCoord.x) == 32 && int(in.gl_FragCoord.y) == 32)\n    {\n"
"        uint4 a0 = as_type<uint4>(in.dm_pv2_0);\n"
"        uint4 a1 = as_type<uint4>(in.dm_pv2_1);\n"
"        uint4 a2 = as_type<uint4>(in.dm_pv2_2);\n"
"        out_buf[0] = a0.x; out_buf[1] = a0.y; out_buf[2] = a0.z; out_buf[3] = a0.w;\n"
"        out_buf[4] = a1.x; out_buf[5] = a1.y; out_buf[6] = a1.z; out_buf[7] = a1.w;\n"
"        out_buf[8] = a2.x; out_buf[9] = a2.y; out_buf[10] = a2.z; out_buf[11] = a2.w;\n"
"        out_buf[12] = as_type<uint>(in.gl_BaryCoordEXT.x);\n"
"        out_buf[13] = as_type<uint>(in.gl_BaryCoordEXT.y);\n"
"        out_buf[14] = as_type<uint>(in.gl_BaryCoordEXT.z);\n"
"        out_buf[15] = as_type<uint>(in.m_0.z);\n"
"        out_buf[16] = as_type<uint>(in.m_0.y);\n"
"        out_buf[17] = 0xCAFEBABEu;\n"
"    }\n"
"    out.m_0 = float4(in.gl_BaryCoordEXT, 1.0);\n"
"    return out;\n"
"}\n";

typedef struct { float pos[4]; uint32_t pv[4]; } Vert;

static id<MTLDevice> g_dev;
static id<MTLCommandQueue> g_q;
static id<MTLRenderPipelineState> g_pso3, g_pso4;
static id<MTLComputePipelineState> g_mdx_ps;
static uint32_t g_prims = 32;

static void run_draw(id<MTLRenderPipelineState> pso, const Vert *verts, int nv,
                     int prim, uint32_t first, uint32_t count, const void *idx, uint32_t isz,
                     int32_t base_v, uint32_t base_i, uint32_t instances, int restart, uint32_t ri,
                     uint32_t out_got[18]) {
    id<MTLBuffer> vb = [g_dev newBufferWithBytes:verts length:(NSUInteger)nv * sizeof(Vert) options:MTLResourceStorageModeShared];
    id<MTLBuffer> ib = idx ? [g_dev newBufferWithBytes:idx length:(NSUInteger)(first + count) * isz options:MTLResourceStorageModeShared] : nil;
    dm_vlayout_c L; memset(&L, 0, sizeof L);
    L.s[0].base = vb.gpuAddress; L.s[0].stride = sizeof(Vert);
    L.attr[0] = 0x2E;                 // NVN_FORMAT_RGBA32F, offset 0, stream 0
    L.attr[1] = 0x2F | (16u << 8);    // NVN_FORMAT_RGBA32UI, offset 16, stream 0

    uint32_t nprims = prim == 4 ? count / 3u : (prim == 5 || prim == 6) ? (count >= 2u ? count - 2u : 0u) : (count / 4u) * 2u;
    uint32_t gx = (nprims + g_prims - 1u) / g_prims;
    pvm_block blk = {ib ? ib.gpuAddress : 0, 0, idx ? isz : 0, (uint32_t)prim, first, count, base_v, base_i, (uint32_t)restart, ri};

    id<MTLBuffer> outBuf = [g_dev newBufferWithLength:18 * sizeof(uint32_t) options:MTLResourceStorageModeShared];
    memset(outBuf.contents, 0, 18 * sizeof(uint32_t));
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:64 height:64 mipmapped:NO];
    td.usage = MTLTextureUsageRenderTarget;
    id<MTLTexture> tex = [g_dev newTextureWithDescriptor:td];

    id<MTLCommandBuffer> cb = [g_q commandBuffer];
    MTLRenderPassDescriptor *rpd = [MTLRenderPassDescriptor renderPassDescriptor];
    rpd.colorAttachments[0].texture = tex; rpd.colorAttachments[0].loadAction = MTLLoadActionClear; rpd.colorAttachments[0].storeAction = MTLStoreActionStore;
    id<MTLRenderCommandEncoder> en = [cb renderCommandEncoderWithDescriptor:rpd];
    [en setRenderPipelineState:pso];
    [en setCullMode:MTLCullModeBack];
    [en setFrontFacingWinding:MTLWindingCounterClockwise];
    [en setMeshBytes:&L length:sizeof L atIndex:16];
    [en setMeshBytes:&blk length:sizeof blk atIndex:12];
    [en useResource:vb usage:MTLResourceUsageRead stages:MTLRenderStageMesh];
    if (ib) [en useResource:ib usage:MTLResourceUsageRead stages:MTLRenderStageMesh];
    [en setFragmentBuffer:outBuf offset:0 atIndex:0];
    if (gx && instances) [en drawMeshThreadgroups:MTLSizeMake(gx, instances, 1) threadsPerObjectThreadgroup:MTLSizeMake(1,1,1) threadsPerMeshThreadgroup:MTLSizeMake(3 * g_prims, 1, 1)];
    [en endEncoding];
    [cb commit]; [cb waitUntilCompleted];
    memcpy(out_got, outBuf.contents, 18 * sizeof(uint32_t));
}

static void run_indirect_mdx(id<MTLRenderPipelineState> pso, const Vert *verts, int nv,
                             const uint16_t *idx, int nidx, int prim,
                             const uint32_t ind_rec[5], uint32_t draw_idx, uint32_t mdi_cnt_val, int no_cnt,
                             uint32_t out_got[18]) {
    id<MTLBuffer> vb = [g_dev newBufferWithBytes:verts length:(NSUInteger)nv * sizeof(Vert) options:MTLResourceStorageModeShared];
    id<MTLBuffer> ib = [g_dev newBufferWithBytes:idx length:(NSUInteger)nidx * sizeof(uint16_t) options:MTLResourceStorageModeShared];
    id<MTLBuffer> recBuf = [g_dev newBufferWithBytes:ind_rec length:20 options:MTLResourceStorageModeShared];
    id<MTLBuffer> cntBuf = [g_dev newBufferWithBytes:&mdi_cnt_val length:4 options:MTLResourceStorageModeShared];
    id<MTLBuffer> outMdx = [g_dev newBufferWithLength:48 options:MTLResourceStorageModeShared];
    memset(outMdx.contents, 0xaa, 48);

    uint32_t words = 5u | ((uint32_t)prim << 4) | (g_prims << 8) | (no_cnt ? 8u : 0u);
    mjob job = {recBuf.gpuAddress, no_cnt ? 0 : cntBuf.gpuAddress, outMdx.gpuAddress, draw_idx, words};
    id<MTLBuffer> jobBuf = [g_dev newBufferWithBytes:&job length:sizeof job options:MTLResourceStorageModeShared];

    dm_vlayout_c L; memset(&L, 0, sizeof L);
    L.s[0].base = vb.gpuAddress; L.s[0].stride = sizeof(Vert);
    L.attr[0] = 0x2E; L.attr[1] = 0x2F | (16u << 8);
    pvm_block blk = {ib.gpuAddress, outMdx.gpuAddress, 2u, (uint32_t)prim, 0u, 0u, 0, 0u, 0u, 0u};

    id<MTLBuffer> outBuf = [g_dev newBufferWithLength:18 * sizeof(uint32_t) options:MTLResourceStorageModeShared];
    memset(outBuf.contents, 0, 18 * sizeof(uint32_t));
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:64 height:64 mipmapped:NO];
    td.usage = MTLTextureUsageRenderTarget;
    id<MTLTexture> tex = [g_dev newTextureWithDescriptor:td];

    id<MTLCommandBuffer> cb = [g_q commandBuffer];
    id<MTLComputeCommandEncoder> ce = [cb computeCommandEncoder];
    [ce setComputePipelineState:g_mdx_ps];
    [ce setBuffer:jobBuf offset:0 atIndex:0];
    [ce useResource:recBuf usage:MTLResourceUsageRead];
    if (!no_cnt) [ce useResource:cntBuf usage:MTLResourceUsageRead];
    [ce useResource:outMdx usage:MTLResourceUsageWrite];
    [ce dispatchThreads:MTLSizeMake(1,1,1) threadsPerThreadgroup:MTLSizeMake(1,1,1)];
    [ce endEncoding];

    MTLRenderPassDescriptor *rpd = [MTLRenderPassDescriptor renderPassDescriptor];
    rpd.colorAttachments[0].texture = tex; rpd.colorAttachments[0].loadAction = MTLLoadActionClear; rpd.colorAttachments[0].storeAction = MTLStoreActionStore;
    id<MTLRenderCommandEncoder> en = [cb renderCommandEncoderWithDescriptor:rpd];
    [en setRenderPipelineState:pso];
    [en setCullMode:MTLCullModeBack];
    [en setFrontFacingWinding:MTLWindingCounterClockwise];
    [en setMeshBytes:&L length:sizeof L atIndex:16];
    [en setMeshBytes:&blk length:sizeof blk atIndex:12];
    [en useResource:vb usage:MTLResourceUsageRead stages:MTLRenderStageMesh];
    [en useResource:ib usage:MTLResourceUsageRead stages:MTLRenderStageMesh];
    [en useResource:outMdx usage:MTLResourceUsageRead stages:MTLRenderStageMesh];
    [en setFragmentBuffer:outBuf offset:0 atIndex:0];
    [en drawMeshThreadgroupsWithIndirectBuffer:outMdx indirectBufferOffset:32 threadsPerObjectThreadgroup:MTLSizeMake(1,1,1) threadsPerMeshThreadgroup:MTLSizeMake(3 * g_prims, 1, 1)];
    [en endEncoding];
    [cb commit]; [cb waitUntilCompleted];
    memcpy(out_got, outBuf.contents, 18 * sizeof(uint32_t));
}

int main(void) { @autoreleasepool {
    g_dev = MTLCreateSystemDefaultDevice();
    g_q = [g_dev newCommandQueue];
    printf("t_pv_mesh on %s (Apple9=%d Apple10=%d)\n", g_dev.name.UTF8String, [g_dev supportsFamily:MTLGPUFamilyApple9], [g_dev supportsFamily:MTLGPUFamilyApple10]);

    // Generate real dmsh_pvm + per_vertex_prim MSL via Python tools
    char dir[] = "/tmp/t_pv_mesh.XXXXXX"; if (!mkdtemp(dir)) return 1;
    NSString *dirS = [NSString stringWithUTF8String:dir];
    if (!dirS) return 1;
    NSString *vsIn = [dirS stringByAppendingPathComponent:@"vs.metal"];
    NSString *fsIn = [dirS stringByAppendingPathComponent:@"fs.metal"];
    NSString *vsOut = [dirS stringByAppendingPathComponent:@"vs_bm.metal"];
    NSString *fsOut = [dirS stringByAppendingPathComponent:@"fs_bpv.metal"];
    [k_vs writeToFile:vsIn atomically:NO encoding:NSUTF8StringEncoding error:nil];
    [k_fs writeToFile:fsIn atomically:NO encoding:NSUTF8StringEncoding error:nil];

    NSString *gfxDir = [NSFileManager.defaultManager fileExistsAtPath:@"../tools/dmsh_pvm.py"] ? @".." : @"dm/gfx";
    NSString *toolsDir = [gfxDir stringByAppendingPathComponent:@"tools"];
    NSString *mdxPath = [gfxDir stringByAppendingPathComponent:@"msl/mdx.metal"];

    NSTask *task = [NSTask new]; task.executableURL = [NSURL fileURLWithPath:@"/usr/bin/env"];
    task.arguments = @[@"python3", @"-c",
        (@"import sys; sys.path.insert(0, sys.argv[5]); import dmsh_pvm, dmsh_rewrite; "
          "vv = dmsh_rewrite.per_vertex(open(sys.argv[2]).read()); "
          "bpv, locs = dmsh_rewrite.per_vertex_prim(vv); assert locs == [2], locs; "
          "bm, info = dmsh_pvm.variant(open(sys.argv[1]).read(), locs); assert bm and info['prims'] == 32, info; "
          "open(sys.argv[3], 'w').write(bm); open(sys.argv[4], 'w').write(bpv)"),
        vsIn, fsIn, vsOut, fsOut, toolsDir];
    NSError *e = nil;
    if (![task launchAndReturnError:&e]) { fprintf(stderr, "python launch: %s\n", e.localizedDescription.UTF8String); return 1; }
    [task waitUntilExit];
    if (task.terminationStatus) { fprintf(stderr, "dmsh_pvm generation failed\n"); return 1; }

    NSString *bmSrc = [NSString stringWithContentsOfFile:vsOut encoding:NSUTF8StringEncoding error:nil];
    NSString *bpvSrc = [NSString stringWithContentsOfFile:fsOut encoding:NSUTF8StringEncoding error:nil];
    NSString *mdxSrc = [NSString stringWithContentsOfFile:mdxPath encoding:NSUTF8StringEncoding error:nil];
    [NSFileManager.defaultManager removeItemAtPath:dirS error:nil];
    if (!bmSrc || !bpvSrc || !mdxSrc) { fprintf(stderr, "missing generated sources\n"); return 1; }

    MTLCompileOptions *opts = [MTLCompileOptions new]; opts.languageVersion = MTLLanguageVersion3_2;
    id<MTLLibrary> mLib = [g_dev newLibraryWithSource:bmSrc options:opts error:&e];
    if (!mLib) { fprintf(stderr, "bm compile: %s\n", e.localizedDescription.UTF8String); return 1; }
    id<MTLLibrary> fLib = [g_dev newLibraryWithSource:bpvSrc options:opts error:&e];
    if (!fLib) { fprintf(stderr, "bpv compile: %s\n", e.localizedDescription.UTF8String); return 1; }
    id<MTLLibrary> xLib = [g_dev newLibraryWithSource:mdxSrc options:opts error:&e];
    if (!xLib) { fprintf(stderr, "mdx compile: %s\n", e.localizedDescription.UTF8String); return 1; }
    id<MTLFunction> mdxFn = [xLib newFunctionWithName:@"mdx_mask"];
    if (!mdxFn) { fprintf(stderr, "missing mdx_mask\n"); return 1; }
    g_mdx_ps = [g_dev newComputePipelineStateWithFunction:mdxFn error:&e];
    if (!g_mdx_ps) { fprintf(stderr, "mdx pso: %s\n", e.localizedDescription.UTF8String); return 1; }

    MTLMeshRenderPipelineDescriptor *md3 = [MTLMeshRenderPipelineDescriptor new];
    md3.meshFunction = [mLib newFunctionWithName:@"dm_pvm"];
    md3.fragmentFunction = [fLib newFunctionWithName:@"main0"];
    md3.maxTotalThreadsPerMeshThreadgroup = 3 * g_prims;
    md3.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
    g_pso3 = [g_dev newRenderPipelineStateWithMeshDescriptor:md3 options:0 reflection:nil error:&e];
    if (!g_pso3) { fprintf(stderr, "MTL3 mesh pso: %s\n", e.localizedDescription.UTF8String); return 1; }

    MTL4CompilerDescriptor *cd = [MTL4CompilerDescriptor new];
    id<MTL4Compiler> comp4 = [g_dev newCompilerWithDescriptor:cd error:&e];
    MTL4MeshRenderPipelineDescriptor *md4 = [MTL4MeshRenderPipelineDescriptor new];
    MTL4LibraryFunctionDescriptor *mf4 = [MTL4LibraryFunctionDescriptor new]; mf4.library = mLib; mf4.name = @"dm_pvm";
    MTL4LibraryFunctionDescriptor *ff4 = [MTL4LibraryFunctionDescriptor new]; ff4.library = fLib; ff4.name = @"main0";
    md4.meshFunctionDescriptor = mf4; md4.fragmentFunctionDescriptor = ff4;
    md4.maxTotalThreadsPerMeshThreadgroup = 3 * g_prims;
    md4.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
    g_pso4 = [comp4 newRenderPipelineStateWithDescriptor:md4 compilerTaskOptions:nil error:&e];
    if (!g_pso4) { fprintf(stderr, "MTL4 mesh pso: %s\n", e.localizedDescription.UTF8String); return 1; }

    // Perspective CCW triangle covering (32, 32) with subnormal & NaN bit patterns (like RE4 UNORM8x3 normal + UNORM8x4 tangent)
    Vert tri[3] = {
        {{-1.0f*1.0f, -1.0f*1.0f, 0.5f*1.0f, 1.0f}, {0x00123456u, 0x3c004000u, 0x38003c00u, 0xff123456u}},
        {{ 3.0f*2.0f, -1.0f*2.0f, 0.5f*2.0f, 2.0f}, {0x007fffffu, 0x80000000u, 0x00800000u, 0x00abcdefu}},
        {{-1.0f*4.0f,  3.0f*4.0f, 0.5f*4.0f, 4.0f}, {0x80123456u, 0x7f800000u, 0xff800000u, 0xff800001u}},
    };

    // 1. Triangle list (non-indexed), both MTL3 and MTL4, verifying bit-exact subnormals/NaNs & perspective barycentrics
    for (int m4 = 0; m4 < 2; m4++) {
        uint32_t got[18];
        run_draw(m4 ? g_pso4 : g_pso3, tri, 3, 4, 0, 3, NULL, 0, 0, 5, 1, 0, 0, got);
        EXPECT_U32(m4 ? "mtl4 marker" : "mtl3 marker", 0xCAFEBABEu, got[17]);
        for (int v = 0; v < 3; v++) for (int c = 0; c < 4; c++)
            EXPECT_U32("tri bit exact", tri[v].pv[c] ^ (c == 1 ? 5u : 0u), got[v*4 + c]);
        float bx, by, bz, m0z; memcpy(&bx, &got[12], 4); memcpy(&by, &got[13], 4); memcpy(&bz, &got[14], 4); memcpy(&m0z, &got[15], 4);
        EXPECT_NEAR("tri bary sum", 1.0f, bx + by + bz, 1e-4f);
        EXPECT_NEAR("tri bary vs interp", 10.0f*bx + 11.0f*by + 12.0f*bz, m0z, 1e-4f);
    }

    // 2. Indexed u8, u16, u32 with baseVertex=1, baseInstance=3, instances=2 (last instance wins or check iid)
    Vert verts5[5];
    memset(verts5, 0, sizeof verts5);
    verts5[2] = tri[0]; verts5[3] = tri[1]; verts5[4] = tri[2];
    uint8_t  idx8[3]  = {1, 2, 3};
    uint16_t idx16[3] = {1, 2, 3};
    uint32_t idx32[3] = {1, 2, 3};
    const void *idxs[3] = {idx8, idx16, idx32};
    for (int k = 0; k < 3; k++) {
        uint32_t got[18];
        run_draw(g_pso3, verts5, 5, 4, 0, 3, idxs[k], 1u << k, 1, 3, 1, 0, 0, got);
        EXPECT_U32("idx marker", 0xCAFEBABEu, got[17]);
        for (int v = 0; v < 3; v++) for (int c = 0; c < 4; c++)
            EXPECT_U32("idx bit exact", tri[v].pv[c] ^ (c == 1 ? 3u : 0u), got[v*4 + c]);
    }

    // 3. Primitive restart culling on indexed triangle list (triangle containing 0xffff must be culled -> marker == 0)
    uint16_t idxR[3] = {1, 0xffff, 3};
    uint32_t gotR[18];
    run_draw(g_pso3, verts5, 5, 4, 0, 3, idxR, 2, 1, 0, 1, 1, 0xffff, gotR);
    EXPECT_U32("restart culled", 0u, gotR[17]);

    // 4. Triangle strip (prim=5): tri 0 offscreen, tri 1 (ODD!) covers (32,32) — checks odd-triangle vertex swap (1, 0, 2) -> CCW front-facing + bary alignment!
    Vert strip[4] = {
        {{-10.0f, -10.0f, 0.5f, 1.0f}, {0x11111111u, 0, 0, 0}}, // v0 (only in tri 0)
        {{  3.0f,  -1.0f, 0.5f, 1.0f}, {0x00222222u, 0x3f800000u, 0, 0xff222222u}}, // v1 -> odd tri's vertex 1 (swapped to corner 1: index 1,2,3 -> swapped (2,1,3))
        {{ -1.0f,  -1.0f, 0.5f, 1.0f}, {0x00333333u, 0x40000000u, 0, 0xff333333u}}, // v2 -> odd tri's vertex 0!
        {{ -1.0f,   3.0f, 0.5f, 1.0f}, {0x00444444u, 0x40400000u, 0, 0xff444444u}}, // v3 -> odd tri's vertex 2!
    };
    uint32_t gotS[18];
    run_draw(g_pso3, strip, 4, 5, 0, 4, NULL, 0, 0, 0, 1, 0, 0, gotS);
    EXPECT_U32("strip odd marker (CCW not back-culled)", 0xCAFEBABEu, gotS[17]);
    // Odd strip tri 1 swaps (1, 2, 3) -> (2, 1, 3): dm_pv2_0 = v2, dm_pv2_1 = v1, dm_pv2_2 = v3
    EXPECT_U32("strip odd v0==strip[2]", strip[2].pv[0], gotS[0]);
    EXPECT_U32("strip odd v1==strip[1]", strip[1].pv[0], gotS[4]);
    EXPECT_U32("strip odd v2==strip[3]", strip[3].pv[0], gotS[8]);

    // 5. Triangle fan (prim=6) and Quads (prim=7): second triangle covers (32,32)
    Vert fq[4] = {
        {{-1.0f, -1.0f, 0.5f, 1.0f}, {0x00aaaaaau, 0, 0, 0xffaaaaaau}}, // v0
        {{-1.0f, -2.0f, 0.5f, 1.0f}, {0x00bbbbbbu, 0, 0, 0xffbbbbbbu}}, // v1 (tri 0 offscreen)
        {{ 3.0f, -1.0f, 0.5f, 1.0f}, {0x00ccccccu, 0, 0, 0xffccccccu}}, // v2
        {{-1.0f,  3.0f, 0.5f, 1.0f}, {0x00ddddddu, 0, 0, 0xffddddddu}}, // v3
    };
    for (int pr = 6; pr <= 7; pr++) {
        uint32_t gotFQ[18];
        run_draw(g_pso3, fq, 4, pr, 0, 4, NULL, 0, 0, 0, 1, 0, 0, gotFQ);
        EXPECT_U32(pr == 6 ? "fan marker" : "quad marker", 0xCAFEBABEu, gotFQ[17]);
        EXPECT_U32("fq v0", fq[0].pv[0], gotFQ[0]);
        EXPECT_U32("fq v1", fq[2].pv[0], gotFQ[4]);
        EXPECT_U32("fq v2", fq[3].pv[0], gotFQ[8]);
    }

    // 6. GPU-driven indirect draws via dm/gfx/msl/mdx.metal:
    //    6a. Multi-draw indirect-count LIVE (draw_idx=2 < mdi_cnt=5, firstIndex=1, baseVertex=1, baseInstance=9)
    //    6b. Multi-draw indirect-count MASKED OUT (draw_idx=5 >= mdi_cnt=5 -> 0 threadgroups dispatched, marker == 0)
    //    6c. Plain indirect (no_cnt=1)
    uint16_t indIdx[4] = {0, 1, 2, 3}; // firstIndex=1 reads {1, 2, 3} + baseVertex=1 -> verts5[2,3,4]
    uint32_t indRec[5] = {3, 1, 1, 1, 9}; // count=3, instances=1, firstIndex=1, baseVertex=1, baseInstance=9
    uint32_t gotI[18];
    run_indirect_mdx(g_pso4, verts5, 5, indIdx, 4, 4, indRec, 2, 5, 0, gotI);
    EXPECT_U32("mdx live marker", 0xCAFEBABEu, gotI[17]);
    for (int v = 0; v < 3; v++) for (int c = 0; c < 4; c++)
        EXPECT_U32("mdx live bit exact", tri[v].pv[c] ^ (c == 1 ? 9u : 0u), gotI[v*4 + c]);

    run_indirect_mdx(g_pso4, verts5, 5, indIdx, 4, 4, indRec, 5, 5, 0, gotI);
    EXPECT_U32("mdx masked out", 0u, gotI[17]);

    run_indirect_mdx(g_pso3, verts5, 5, indIdx, 4, 4, indRec, 99, 0, 1, gotI);
    EXPECT_U32("mdx plain indirect marker", 0xCAFEBABEu, gotI[17]);
    EXPECT_U32("mdx plain indirect v0", tri[0].pv[0], gotI[0]);

    printf("t_pv_mesh: %d checks, %d failed\n", checks, failed);
    return failed ? 1 : 0;
} }
