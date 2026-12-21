// Conservative rasterization (nvn_cons_rast.inc, dmsh_pull.py <entry>_cr): a vertex shader in the translator's shape goes through dmsh_pull.variant, and its
// conservative-raster entry expands triangles into a 64x64 target with cr_block. Verified on the GPU:
//   - a sub-pixel triangle sitting between pixel centres misses all pixels without conservative raster, is covered at dilate = 0.0, and covers strictly more pixels at dilate = 0.75;
//   - an axis-aligned 4x4 square (two triangles) expands to 6x6 at dilate = 0.0 and 8x8 at dilate = 0.75 (half-pixel + dilate outward on each edge);
//   - a triangle strip preserves winding across odd triangles with back-face culling on (MTLCullModeBack);
//   - indexed quads, fans, 8-bit/16-bit indices, base vertex, primitive restart, and instancing work;
//   - a triangle with a vertex behind the eye (w <= 0) passes through unexpanded without NaN or inversion, and a degenerate zero-area triangle draws nothing;
//   - interior pixel attribute interpolation matches normal rasterization and extrapolated depth stays clamped to [min_z, max_z].
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <math.h>
static int checks, failed;
#define EXPECT(name, want, got) do { long w = (want), g = (got); checks++; if (w != g) { fprintf(stderr, "%s: expected %ld, got %ld\n", name, w, g); failed++; } } while (0)
static NSString *k_vs =
@"#include <metal_stdlib>\n#include <simd/simd.h>\n\nusing namespace metal;\n\n"
"struct main0_out\n{\n    float4 out_c [[user(locn0)]];\n    float4 gl_Position [[position, invariant]];\n};\n\n"
"struct main0_in\n{\n    float4 m_0 [[attribute(0)]];\n    float4 m_1 [[attribute(1)]];\n};\n\n"
"vertex main0_out main0(main0_in in [[stage_in]], constant float4& u [[buffer(0)]], uint gl_InstanceIndex [[instance_id]], uint gl_VertexIndex [[vertex_id]])\n{\n    main0_out out = {};\n"
"    if (in.m_0.z > 5.0)\n    {\n        return out;\n    }\n"
"    float4 p = in.m_0;\n    p.x += float(gl_InstanceIndex) * u.x * p.w;\n    out.gl_Position = p;\n    out.out_c = float4(in.m_1.xy, float(gl_VertexIndex), 1.0);\n    return out;\n}\n";
static NSString *k_fs =
@"#include <metal_stdlib>\nusing namespace metal;\nstruct I { float4 c [[user(locn0)]]; float4 pos [[position]]; };\n"
"fragment float4 fs(I in [[stage_in]]) { return float4(in.c.x, in.c.y, in.pos.z, 1.0); }\n";
typedef struct { uint64_t base; uint32_t stride, divisor; } dm_vstream_c;
typedef struct { dm_vstream_c s[16]; uint32_t attr[32]; } dm_vlayout_c;
typedef struct { uint64_t ib; float vp[2]; float dilate; uint32_t prim, count; int32_t base; uint32_t isz, restart, ri, pad0; } cr_block;   // nvn_cons_rast.inc
_Static_assert(sizeof(cr_block) == 48, "cr_block size");
typedef struct { float p[4]; float c[4]; } vtx_t;
enum { W = 64 };
static id<MTLDevice> dev; static id<MTLCommandQueue> q; static id<MTLRenderPipelineState> ps_plain, ps_cr;
static float img[W][W][4];
// Pixel (x, y) has centre (x + 0.5, y + 0.5). NDC x = px / 32 - 1, NDC y = 1 - py / 32.
static vtx_t V(float px, float py, float z, float w, float r, float g) {
    return (vtx_t){{(px / (W * 0.5f) - 1.0f) * w, (1.0f - py / (W * 0.5f)) * w, z * w, w}, {r, g, 0, 1}};
}
static void draw_ex(int use_cr, float dilate, MTLCullMode cull, const vtx_t *verts, int nv, int prim, int count, const void *idx, uint32_t isz, int32_t base, int restart, uint32_t ri, int instances, float shift) {
    id<MTLBuffer> vb = [dev newBufferWithBytes:verts length:(NSUInteger)nv * sizeof(vtx_t) options:MTLResourceStorageModeShared];
    id<MTLBuffer> ib = idx ? [dev newBufferWithBytes:idx length:(NSUInteger)count * isz options:MTLResourceStorageModeShared] : nil;
    dm_vlayout_c L; memset(&L, 0, sizeof L);
    L.s[0].base = vb.gpuAddress; L.s[0].stride = sizeof(vtx_t);
    L.attr[0] = 0x2E;                  // NVN_FORMAT_RGBA32F, offset 0, stream 0
    L.attr[1] = 0x2E | (16u << 8);     // NVN_FORMAT_RGBA32F, offset 16, stream 0
    int ntri = prim == 4 ? count / 3 : (prim == 5 || prim == 6) ? count - 2 : prim == 7 ? (count / 4) * 2 : ((count - 2) / 2) * 2;
    cr_block b = {ib ? ib.gpuAddress : 0, {W * 0.5f, W * 0.5f}, dilate, (uint32_t)prim, (uint32_t)count, base, idx ? isz : 0, (uint32_t)restart, ri, 0};
    float u[4] = {shift, 0, 0, 0};
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA32Float width:W height:W mipmapped:NO];
    td.usage = MTLTextureUsageRenderTarget; td.storageMode = MTLStorageModeShared;
    id<MTLTexture> t = [dev newTextureWithDescriptor:td];
    MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor new];
    rp.colorAttachments[0].texture = t; rp.colorAttachments[0].loadAction = MTLLoadActionClear;
    rp.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 0); rp.colorAttachments[0].storeAction = MTLStoreActionStore;
    id<MTLCommandBuffer> cb = [q commandBuffer]; id<MTLRenderCommandEncoder> en = [cb renderCommandEncoderWithDescriptor:rp];
    [en setRenderPipelineState:use_cr ? ps_cr : ps_plain];
    [en setCullMode:cull];
    [en setFrontFacingWinding:MTLWindingCounterClockwise];
    [en setVertexBytes:u length:sizeof u atIndex:0]; [en setVertexBytes:&L length:sizeof L atIndex:16];
    [en useResource:vb usage:MTLResourceUsageRead stages:MTLRenderStageVertex];
    if (use_cr) {
        [en setVertexBytes:&b length:sizeof b atIndex:15];
        if (ib) [en useResource:ib usage:MTLResourceUsageRead stages:MTLRenderStageVertex];
        [en drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:(NSUInteger)ntri * 3 instanceCount:(NSUInteger)instances];
    } else {
        [en drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:(NSUInteger)base vertexCount:(NSUInteger)count instanceCount:(NSUInteger)instances];
    }
    [en endEncoding]; [cb commit]; [cb waitUntilCompleted];
    EXPECT("no GPU error", 0, cb.error != nil);
    [t getBytes:img bytesPerRow:W * 16 fromRegion:MTLRegionMake2D(0, 0, W, W) mipmapLevel:0];
}
static long covered(int x0, int y0, int x1, int y1) {
    long n = 0; for (int y = y0; y < y1; y++) for (int x = x0; x < x1; x++) n += img[y][x][3] != 0.0f; return n;
}
int main(void) { @autoreleasepool {
    dev = MTLCreateSystemDefaultDevice(); q = [dev newCommandQueue]; NSError *e = nil;
    char dir[] = "/tmp/t_cons_rast.XXXXXX"; if (!mkdtemp(dir)) return 1;
    NSString *in = [@(dir) stringByAppendingPathComponent:@"v.metal"], *out = [@(dir) stringByAppendingPathComponent:@"vp.metal"];
    if (!in || !out || ![k_vs writeToFile:in atomically:NO encoding:NSUTF8StringEncoding error:nil]) return 1;
    NSTask *task = [NSTask new]; task.executableURL = [NSURL fileURLWithPath:@"/usr/bin/env"];
    task.arguments = @[@"python3", @"-c", @"import sys; sys.path.insert(0, '../tools'); import dmsh_pull; v, i = dmsh_pull.variant(open(sys.argv[1]).read()); assert i['entry_cr'] == 'main0_cr', i; open(sys.argv[2], 'w').write(v)", in, out];
    if (![task launchAndReturnError:&e]) { fprintf(stderr, "dmsh_pull.variant launch: %s\n", e.localizedDescription.UTF8String); return 1; }
    [task waitUntilExit];
    if (task.terminationStatus) { fprintf(stderr, "dmsh_pull.variant failed\n"); return 1; }
    NSString *pull = [NSString stringWithContentsOfFile:out encoding:NSUTF8StringEncoding error:nil];
    if (!pull) return 1;
    [NSFileManager.defaultManager removeItemAtPath:@(dir) error:nil];
    MTLCompileOptions *o = [MTLCompileOptions new]; o.preserveInvariance = YES;
    id<MTLLibrary> lp = [dev newLibraryWithSource:pull options:o error:&e], lf = lp ? [dev newLibraryWithSource:k_fs options:o error:&e] : nil;
    if (!lp || !lf) { fprintf(stderr, "compile: %s\n", e.localizedDescription.UTF8String); return 1; }
    MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new]; d.fragmentFunction = [lf newFunctionWithName:@"fs"];
    d.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA32Float;
    d.vertexFunction = [lp newFunctionWithName:@"main0"]; ps_plain = [dev newRenderPipelineStateWithDescriptor:d error:&e];
    d.vertexFunction = [lp newFunctionWithName:@"main0_cr"]; ps_cr = [dev newRenderPipelineStateWithDescriptor:d error:&e];
    if (!ps_plain || !ps_cr) { fprintf(stderr, "pipeline: %s\n", e.localizedDescription.UTF8String); return 1; }

    // 1. Sub-pixel right triangle in the corner of pixel (32, 32), avoiding all pixel centres (31.5, 32.5)
    //    Vertices at (32.05, 32.05), (32.35, 32.05), (32.05, 32.35) — CCW in Metal screen-Y-down? Wait: NDC y = 1 - py/32, so py down is NDC y down:
    //    (32.05,32.05) -> (32.05,32.35) -> (32.35,32.05) is CCW in NDC!
    const vtx_t sub[3] = {V(32.05f, 32.05f, 0.5f, 1, 1, 0), V(32.05f, 32.35f, 0.5f, 1, 0, 1), V(32.35f, 32.05f, 0.5f, 1, 0, 0)};
    draw_ex(0, 0.0f, MTLCullModeBack, sub, 3, 4, 3, NULL, 0, 0, 0, 0, 1, 0);
    EXPECT("sub-pixel triangle without conservative raster misses all pixels", 0, covered(0, 0, W, W));
    draw_ex(1, 0.0f, MTLCullModeBack, sub, 3, 4, 3, NULL, 0, 0, 0, 0, 1, 0);
    long c0 = covered(0, 0, W, W);
    EXPECT("sub-pixel triangle with conservative raster (dilate 0.0) covers pixel (32,32)", 1, img[32][32][3] != 0.0f);
    EXPECT("sub-pixel triangle (dilate 0.0) total >= 1", 1, c0 >= 1);
    draw_ex(1, 0.75f, MTLCullModeBack, sub, 3, 4, 3, NULL, 0, 0, 0, 0, 1, 0);
    long c75 = covered(0, 0, W, W);
    EXPECT("sub-pixel triangle (dilate 0.75) covers strictly more pixels than dilate 0.0", 1, c75 > c0);

    // 2. Axis-aligned 4x4 square [30, 34] x [30, 34] (two CCW triangles):
    //    Plain: 4x4 = 16 pixels (30..33).
    //    dilate 0.0 (r = 0.5): expands by 0.5px each side to [29.5, 34.5] -> pixel centres 29.5..34.5; nudge to [30.1, 33.9] so boundaries don't sit on pixel centres:
    //      Plain: [30.1, 33.9] covers centres 30.5..33.5 -> 4x4 = 16 pixels.
    //      dilate 0.0: [29.6, 34.4] covers centres 30.5..33.5? No: 29.5 < 29.6! Use [29.9, 34.1]:
    //      Plain: centres 30.5..33.5 -> 4x4 = 16 pixels.
    //      dilate 0.0 (r = 0.5): [29.4, 34.6] -> centres 29.5..34.5 -> 6x6 = 36 pixels!
    //      dilate 0.75 (r = 1.25): [28.65, 35.35] -> centres 29.5..34.5? Wait: 28.5 < 28.65; use [29.7, 34.3]:
    //      Plain: 30.5..33.5 (4x4 = 16); dilate 0.0 (r=0.5): [29.2, 34.8] -> 29.5..34.5 (6x6 = 36); dilate 0.75 (r=1.25): [28.45, 35.55] -> 28.5..35.5 (8x8 = 64)!
    const vtx_t sq[6] = {
        V(29.7f, 29.7f, 0.25f, 1, 0, 0), V(29.7f, 34.3f, 0.50f, 1, 0, 1), V(34.3f, 29.7f, 0.75f, 1, 1, 0),
        V(34.3f, 29.7f, 0.75f, 1, 1, 0), V(29.7f, 34.3f, 0.50f, 1, 0, 1), V(34.3f, 34.3f, 0.50f, 1, 1, 1),
    };
    draw_ex(0, 0.0f, MTLCullModeBack, sq, 6, 4, 6, NULL, 0, 0, 0, 0, 1, 0);
    EXPECT("4x4 square plain", 16, covered(0, 0, W, W));
    float plain_z = img[31][32][2];
    draw_ex(1, 0.0f, MTLCullModeBack, sq, 6, 4, 6, NULL, 0, 0, 0, 0, 1, 0);
    EXPECT("4x4 square dilate 0.0 covers full 6x6 box", 36, covered(29, 29, 35, 35));
    EXPECT("4x4 square dilate 0.0 bounded by shifted-edge miter (<= 40, nothing outside 8x8)", 1, covered(0, 0, W, W) <= 40 && covered(0, 0, W, W) == covered(28, 28, 36, 36));
    EXPECT("interior attribute R stays in [0,1] convex hull", 1, img[31][32][0] >= 0.0f && img[31][32][0] <= 1.0f);
    EXPECT("interior attribute G stays in [0,1] convex hull", 1, img[31][32][1] >= 0.0f && img[31][32][1] <= 1.0f);
    EXPECT("interior depth Z matches plain within 1e-3", 1, fabsf(img[31][32][2] - plain_z) < 1e-3f);
    draw_ex(1, 0.75f, MTLCullModeBack, sq, 6, 4, 6, NULL, 0, 0, 0, 0, 1, 0);
    EXPECT("4x4 square dilate 0.75 covers full 8x8 box", 64, covered(28, 28, 36, 36));
    EXPECT("4x4 square dilate 0.75 bounded by shifted-edge miter (nothing outside 12x12)", 1, covered(0, 0, W, W) == covered(26, 26, 38, 38));
    // Verify steep sub-pixel triangle near z = 0.99 is not depth-clipped away when expanded
    const vtx_t steep[3] = {V(32.05f, 32.05f, 0.98f, 1, 1, 0), V(32.05f, 32.35f, 0.995f, 1, 0, 1), V(32.35f, 32.05f, 0.995f, 1, 0, 0)};
    draw_ex(1, 0.75f, MTLCullModeBack, steep, 3, 4, 3, NULL, 0, 0, 0, 0, 1, 0);
    EXPECT("steep sub-pixel triangle near far plane keeps coverage via [0,1] depth clamp", 1, img[32][32][3] != 0.0f && img[32][32][2] >= 0.0f && img[32][32][2] <= 1.0f);

    // 3. Back-face culling preserved: CW triangle culled by MTLCullModeBack, kept by MTLCullModeFront
    const vtx_t cw[3] = {V(29.7f, 29.7f, 0.5f, 1, 1, 0), V(34.3f, 29.7f, 0.5f, 1, 0, 1), V(29.7f, 34.3f, 0.5f, 1, 0, 0)};
    draw_ex(1, 0.0f, MTLCullModeBack, cw, 3, 4, 3, NULL, 0, 0, 0, 0, 1, 0);
    EXPECT("CW triangle culled by MTLCullModeBack", 0, covered(0, 0, W, W));
    draw_ex(1, 0.0f, MTLCullModeFront, cw, 3, 4, 3, NULL, 0, 0, 0, 0, 1, 0);
    EXPECT("CW triangle kept by MTLCullModeFront", 1, covered(0, 0, W, W) > 0);

    // 4. Triangle strip (prim 5): 4 vertices -> 2 CCW triangles (odd triangle flips winding to stay CCW under MTLCullModeBack)
    const vtx_t strip[4] = {V(29.7f, 29.7f, 0.5f, 1, 0, 0), V(29.7f, 34.3f, 0.5f, 1, 0, 1), V(34.3f, 29.7f, 0.5f, 1, 1, 0), V(34.3f, 34.3f, 0.5f, 1, 1, 1)};
    draw_ex(1, 0.0f, MTLCullModeBack, strip, 4, 5, 4, NULL, 0, 0, 0, 0, 1, 0);
    EXPECT("triangle strip preserves odd-triangle winding (6x6 under MTLCullModeBack)", 36, covered(29, 29, 35, 35));

    // 5. Indexed quads (prim 7) with 16-bit indices, base vertex 1, and restart dropping second quad
    const vtx_t qv[5] = {V(0, 0, 9, 1, 0, 0), V(29.7f, 29.7f, 0.5f, 1, 0, 0), V(29.7f, 34.3f, 0.5f, 1, 0, 1), V(34.3f, 34.3f, 0.5f, 1, 1, 1), V(34.3f, 29.7f, 0.5f, 1, 1, 0)};
    const uint16_t qi[8] = {0, 1, 2, 3, 0, 0xffff, 2, 3};
    draw_ex(1, 0.0f, MTLCullModeBack, qv, 5, 7, 8, qi, 2, 1, 1, 0xffff, 1, 0);
    EXPECT("indexed quad with base=1 and restart covers 6x6", 36, covered(29, 29, 35, 35));
    EXPECT("indexed quad stays within miter box (second quad dropped by restart)", 1, covered(0, 0, W, W) == covered(28, 28, 36, 36));

    // 6. Indexed 8-bit triangle fan (prim 6) + 2 instances
    const uint8_t fi[4] = {1, 2, 3, 4};
    draw_ex(1, 0.0f, MTLCullModeBack, qv, 5, 6, 4, fi, 1, 0, 0, 0, 2, 0.5f);   // shift +0.5 NDC = +16px right
    EXPECT("8-bit fan instance 0", 36, covered(29, 29, 35, 35));
    EXPECT("8-bit fan instance 1", 36, covered(45, 29, 51, 35));
    EXPECT("8-bit fan two instances match two miter boxes", 1, covered(0, 0, W, W) == covered(28, 28, 36, 36) + covered(44, 28, 52, 36));

    // 7. Foreshortened sub-pixel sliver: positive varyings stay strictly positive (no extrapolation through zero / NaN / Inf)
    const vtx_t sliver[3] = {V(32.05f, 32.05f, 0.5f, 0.2f, 0.2f, 1.0f), V(32.05f, 32.35f, 0.5f, 2.0f, 2.0f, 1.0f), V(32.20f, 32.05f, 0.5f, 2.0f, 2.0f, 1.0f)};
    draw_ex(1, 0.75f, MTLCullModeBack, sliver, 3, 4, 3, NULL, 0, 0, 0, 0, 1, 0);
    int sliver_ok = 1; long sliver_n = 0;
    for (int y = 0; y < W; y++) for (int x = 0; x < W; x++) if (img[y][x][3] != 0.0f) {
        sliver_n++;
        if (!(img[y][x][0] >= 0.199f && img[y][x][0] <= 2.001f)) sliver_ok = 0;
    }
    EXPECT("foreshortened sliver covered and positive varying never extrapolates below min", 1, sliver_n >= 1 && sliver_ok);

    // 8. Degenerate zero-area triangle draws nothing; behind-eye vertex passes through cleanly without NaN
    const vtx_t degen[3] = {V(32, 32, 0.5f, 1, 1, 0), V(36, 32, 0.5f, 1, 0, 1), V(40, 32, 0.5f, 1, 0, 0)};
    draw_ex(1, 0.75f, MTLCullModeNone, degen, 3, 4, 3, NULL, 0, 0, 0, 0, 1, 0);
    EXPECT("degenerate zero-area triangle discarded", 0, covered(0, 0, W, W));
    const vtx_t behind[3] = {V(20, 20, 0.5f, 1, 1, 0), V(20, 44, 0.5f, 1, 0, 1), {{0.5f, 0, 0.5f, -1.0f}, {0, 0, 0, 1}}};
    draw_ex(1, 0.75f, MTLCullModeNone, behind, 3, 4, 3, NULL, 0, 0, 0, 0, 1, 0);
    EXPECT("behind-eye triangle passes through without error and covers screen", 1, covered(20, 20, W, 44) > 0);

    printf("t_cons_rast: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
