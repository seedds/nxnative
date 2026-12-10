// Conservative rasterization (nvn_conserv.inc, dmsh_pull.py <entry>_cr): a vertex shader in the translator's shape goes through dmsh_pull.variant, and its conservative entry draws
// triangles into a 64x64 target, 3 vertices a triangle, with the block the host fills (cr_block). Checked against the triangle itself on the CPU: every pixel it touches is written
// (a triangle inside one pixel that misses every centre, a thin sliver, both windings), every pixel within the dilation (0.75) of it too, none far from it; where the plain draw
// writes a pixel, the conservative draw writes the same output there (the outputs interpolated as before); a strip, a fan, an indexed list with 16-bit indices, a base vertex and a
// restart index (its triangle dropped), two instances, and a triangle with a corner behind the eye (drawn as it is)
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
static int checks, failed;
#define EXPECT(name, want, got) do { long w = (want), g = (got); checks++; if (w != g) { fprintf(stderr, "%s: expected %ld, got %ld\n", name, w, g); failed++; } } while (0)
static NSString *k_vs =
@"#include <metal_stdlib>\n#include <simd/simd.h>\n\nusing namespace metal;\n\n"
"struct main0_out\n{\n    float4 out_c [[user(locn0)]];\n    float4 gl_Position [[position, invariant]];\n};\n\n"
"struct main0_in\n{\n    float4 m_0 [[attribute(0)]];\n};\n\n"
"vertex main0_out main0(main0_in in [[stage_in]], constant float4& u [[buffer(0)]], uint gl_InstanceIndex [[instance_id]], uint gl_VertexIndex [[vertex_id]])\n{\n    main0_out out = {};\n"
"    if (in.m_0.z > 5.0)\n    {\n        return out;\n    }\n"   // an early return, never taken: the body runs as a function with all its returns
"    float4 p = in.m_0;\n    p.x += float(gl_InstanceIndex) * u.x * p.w;\n    out.gl_Position = p;\n    out.out_c = float4(p.x / p.w * 3.0 + p.y / p.w + 5.0);\n    return out;\n}\n";
static NSString *k_fs = @"#include <metal_stdlib>\nusing namespace metal;\nstruct I { float4 c [[user(locn0)]]; };\nfragment float4 fs(I in [[stage_in]]) { return float4(in.c.x); }\n";
typedef struct { uint64_t base; uint32_t stride, divisor; } dm_vstream_c;
typedef struct { dm_vstream_c s[16]; uint32_t attr[32]; } dm_vlayout_c;
typedef struct { uint64_t ib; float vp[2]; float dilate; uint32_t prim, count; int32_t base; uint32_t isz, restart, ri, pad; } cr_block;   // nvn_conserv.inc
enum { W = 64 };
static id<MTLDevice> dev; static id<MTLCommandQueue> q; static id<MTLRenderPipelineState> ps_cr, ps_plain;
static float cov[W][W];   // [row][column], row 0 at the top
// Draws verts (clip positions) as primitive prim (4 triangles, 5 strip, 6 fan), count elements, indexed when isz (indices idx), base: first vertex / base vertex;
// conservative: with the conservative entry and dilation dil, else the pulling entry as a plain draw
static void draw(const float (*verts)[4], int nv, int prim, int count, const void *idx, uint32_t isz, int32_t base, int restart, uint32_t ri, int instances, float shift,
                 int conservative, float dil) {
    id<MTLBuffer> vb = [dev newBufferWithBytes:verts length:(NSUInteger)nv * 16 options:MTLResourceStorageModeShared];
    id<MTLBuffer> ib = idx ? [dev newBufferWithBytes:idx length:(NSUInteger)count * isz options:MTLResourceStorageModeShared] : nil;
    dm_vlayout_c L; memset(&L, 0, sizeof L); L.s[0].base = vb.gpuAddress; L.s[0].stride = 16; L.attr[0] = 0x2E;   // NVN_FORMAT_RGBA32F, offset 0, stream 0
    int ntri = prim == 4 ? count / 3 : count - 2;
    cr_block b = {ib ? ib.gpuAddress : 0, {W / 2.0f, W / 2.0f}, dil, (uint32_t)prim, (uint32_t)count, base, idx ? isz : 0, (uint32_t)restart, ri, 0};
    float u[4] = {shift, 0, 0, 0};
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatR32Float width:W height:W mipmapped:NO];
    td.usage = MTLTextureUsageRenderTarget; td.storageMode = MTLStorageModeShared;
    id<MTLTexture> t = [dev newTextureWithDescriptor:td];
    MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor new]; rp.colorAttachments[0].texture = t; rp.colorAttachments[0].loadAction = MTLLoadActionClear;
    rp.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 0); rp.colorAttachments[0].storeAction = MTLStoreActionStore;
    id<MTLCommandBuffer> cb = [q commandBuffer]; id<MTLRenderCommandEncoder> en = [cb renderCommandEncoderWithDescriptor:rp];
    [en setRenderPipelineState:conservative ? ps_cr : ps_plain]; [en setCullMode:MTLCullModeNone];
    [en setVertexBytes:u length:sizeof u atIndex:0]; [en setVertexBytes:&L length:sizeof L atIndex:16]; [en setVertexBytes:&b length:sizeof b atIndex:15];
    [en useResource:vb usage:MTLResourceUsageRead stages:MTLRenderStageVertex]; if (ib) [en useResource:ib usage:MTLResourceUsageRead stages:MTLRenderStageVertex];
    MTLPrimitiveType mp = prim == 5 ? MTLPrimitiveTypeTriangleStrip : MTLPrimitiveTypeTriangle;
    if (conservative) [en drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:(NSUInteger)ntri * 3 instanceCount:(NSUInteger)instances];
    else if (idx) [en drawIndexedPrimitives:mp indexCount:(NSUInteger)count indexType:isz == 2 ? MTLIndexTypeUInt16 : MTLIndexTypeUInt32 indexBuffer:ib indexBufferOffset:0
                              instanceCount:(NSUInteger)instances baseVertex:base baseInstance:0];
    else [en drawPrimitives:mp vertexStart:(NSUInteger)base vertexCount:(NSUInteger)count instanceCount:(NSUInteger)instances];
    [en endEncoding]; [cb commit]; [cb waitUntilCompleted];
    [t getBytes:cov bytesPerRow:W * 4 fromRegion:MTLRegionMake2D(0, 0, W, W) mipmapLevel:0];
}
static long covered(int x0, int y0, int x1, int y1) { long n = 0; for (int y = y0; y < y1; y++) for (int x = x0; x < x1; x++) n += cov[y][x] != 0; return n; }
// A triangle in pixel space (x right, y down) from clip positions with w = 1: pixel x = (ndc x + 1) * 32, row = (1 - ndc y) * 32
typedef struct { double x, y; } pt;
static pt px(const float *v) { return (pt){(v[0] / v[3] + 1) * W / 2, (1 - v[1] / v[3]) * W / 2}; }
static double seg_pt(pt a, pt b, pt p) {   // distance from p to the segment ab
    double dx = b.x - a.x, dy = b.y - a.y, l = dx * dx + dy * dy, t = l > 0 ? ((p.x - a.x) * dx + (p.y - a.y) * dy) / l : 0;
    t = t < 0 ? 0 : t > 1 ? 1 : t; double ex = a.x + t * dx - p.x, ey = a.y + t * dy - p.y; return sqrt(ex * ex + ey * ey);
}
static int inside(pt a, pt b, pt c, pt p) {
    double d1 = (b.x - a.x) * (p.y - a.y) - (b.y - a.y) * (p.x - a.x), d2 = (c.x - b.x) * (p.y - b.y) - (c.y - b.y) * (p.x - b.x), d3 = (a.x - c.x) * (p.y - c.y) - (a.y - c.y) * (p.x - c.x);
    return (d1 >= 0 && d2 >= 0 && d3 >= 0) || (d1 <= 0 && d2 <= 0 && d3 <= 0);
}
static int seg_cross(pt a, pt b, pt c, pt d) {
    double o1 = (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x), o2 = (b.x - a.x) * (d.y - a.y) - (b.y - a.y) * (d.x - a.x);
    double o3 = (d.x - c.x) * (a.y - c.y) - (d.y - c.y) * (a.x - c.x), o4 = (d.x - c.x) * (b.y - c.y) - (d.y - c.y) * (b.x - c.x);
    return o1 * o2 < 0 && o3 * o4 < 0;
}
// Distance from pixel (x, y)'s square to the triangle: 0 when they overlap
static double dist(const pt t[3], int x, int y) {
    pt s[4] = {{x, y}, {x + 1, y}, {x + 1, y + 1}, {x, y + 1}};
    for (int i = 0; i < 4; i++) if (inside(t[0], t[1], t[2], s[i])) return 0;
    for (int k = 0; k < 3; k++) if (t[k].x >= x && t[k].x <= x + 1 && t[k].y >= y && t[k].y <= y + 1) return 0;
    for (int k = 0; k < 3; k++) for (int i = 0; i < 4; i++) if (seg_cross(t[k], t[(k + 1) % 3], s[i], s[(i + 1) % 4])) return 0;
    double d = 1e30;
    for (int k = 0; k < 3; k++) for (int i = 0; i < 4; i++) {
        double e = fmin(seg_pt(t[k], t[(k + 1) % 3], s[i]), seg_pt(s[i], s[(i + 1) % 4], t[k])); if (e < d) d = e; }
    return d;
}
// Pixels the triangle touches (an overlap more than an edge's width: a square that only meets an edge or a corner is not counted) left unwritten, and pixels written further than
// far from it
static void check_tri(const char *name, const float v[3][4], float dil, double far) {
    pt t[3] = {px(v[0]), px(v[1]), px(v[2])};
    long missed = 0, beyond = 0, missed_dil = 0;
    for (int y = 0; y < W; y++) for (int x = 0; x < W; x++) {
        pt c = {x + 0.5, y + 0.5}; (void)c;
        double d = dist(t, x, y), e = 1e-3;
        // touched with area: the square shrunk by e still overlaps
        pt shr[3] = {t[0], t[1], t[2]};
        int touched = d == 0;
        if (touched) {   // shrink the square: a square that only meets the triangle along a line is not touched
            int any = 0; double xs[2] = {x + e, x + 1 - e}, ys[2] = {y + e, y + 1 - e};
            for (int i = 0; i < 2 && !any; i++) for (int j = 0; j < 2 && !any; j++) any = inside(shr[0], shr[1], shr[2], (pt){xs[i], ys[j]});
            for (int k = 0; k < 3 && !any; k++) any = shr[k].x > xs[0] && shr[k].x < xs[1] && shr[k].y > ys[0] && shr[k].y < ys[1];
            pt sq[4] = {{xs[0], ys[0]}, {xs[1], ys[0]}, {xs[1], ys[1]}, {xs[0], ys[1]}};
            for (int k = 0; k < 3 && !any; k++) for (int i = 0; i < 4 && !any; i++) any = seg_cross(shr[k], shr[(k + 1) % 3], sq[i], sq[(i + 1) % 4]);
            touched = any;
        }
        missed += touched && cov[y][x] == 0;
        missed_dil += d > 0 && d < dil - 0.05 && cov[y][x] == 0;
        beyond += cov[y][x] != 0 && d > far;
    }
    char m[200];
    snprintf(m, sizeof m, "%s: touched pixels left unwritten", name); EXPECT(m, 0, missed);
    if (dil > 0) { snprintf(m, sizeof m, "%s: pixels within the dilation left unwritten", name); EXPECT(m, 0, missed_dil); }
    snprintf(m, sizeof m, "%s: pixels written further than %.1f from it", name, far); EXPECT(m, 0, beyond);
}
int main(void) { @autoreleasepool {
    dev = MTLCreateSystemDefaultDevice(); q = [dev newCommandQueue]; NSError *e = nil;
    char dir[] = "/tmp/t_conserv.XXXXXX"; if (!mkdtemp(dir)) return 1;
    NSString *in = [@(dir) stringByAppendingPathComponent:@"v.metal"], *out = [@(dir) stringByAppendingPathComponent:@"vp.metal"];
    if (!in || !out || ![k_vs writeToFile:in atomically:NO encoding:NSUTF8StringEncoding error:nil]) return 1;
    NSTask *task = [NSTask new]; task.executableURL = [NSURL fileURLWithPath:@"/usr/bin/env"];
    task.arguments = @[@"python3", @"-c", @"import sys; sys.path.insert(0, '../tools'); import dmsh_pull; v, i = dmsh_pull.variant(open(sys.argv[1]).read()); assert i['entry_cr'] == 'main0_cr', i; open(sys.argv[2], 'w').write(v)",
                       in, out];
    if (![task launchAndReturnError:&e]) { fprintf(stderr, "dmsh_pull.variant launch: %s\n", e.localizedDescription.UTF8String); return 1; }
    [task waitUntilExit];
    if (task.terminationStatus) { fprintf(stderr, "dmsh_pull.variant failed\n"); return 1; }
    NSString *pull = [NSString stringWithContentsOfFile:out encoding:NSUTF8StringEncoding error:nil];
    if (!pull) return 1;
    [NSFileManager.defaultManager removeItemAtPath:@(dir) error:nil];
    MTLCompileOptions *o = [MTLCompileOptions new]; o.preserveInvariance = YES;
    id<MTLLibrary> lp = [dev newLibraryWithSource:pull options:o error:&e], lf = lp ? [dev newLibraryWithSource:k_fs options:o error:&e] : nil;
    if (!lp || !lf) { fprintf(stderr, "compile: %s\n", e.localizedDescription.UTF8String); return 1; }
    MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new]; d.fragmentFunction = [lf newFunctionWithName:@"fs"]; d.colorAttachments[0].pixelFormat = MTLPixelFormatR32Float;
    d.vertexFunction = [lp newFunctionWithName:@"main0_cr"]; ps_cr = [dev newRenderPipelineStateWithDescriptor:d error:&e];
    d.vertexFunction = [lp newFunctionWithName:@"main0"]; ps_plain = ps_cr ? [dev newRenderPipelineStateWithDescriptor:d error:&e] : nil;
    if (!ps_cr || !ps_plain) { fprintf(stderr, "pipeline: %s\n", e.localizedDescription.UTF8String); return 1; }

    // a triangle inside pixel (20, 20) that misses its centre (20.5, 20.5): drawn plain it writes nothing, conservative it writes that pixel
    const float tiny[3][4] = {{20.1f / 32 - 1, 1 - 20.1f / 32, 0, 1}, {20.4f / 32 - 1, 1 - 20.1f / 32, 0, 1}, {20.1f / 32 - 1, 1 - 20.4f / 32, 0, 1}};
    draw(tiny, 3, 4, 3, NULL, 0, 0, 0, 0, 1, 0, 0, 0);
    EXPECT("a triangle inside a pixel, missing its centre: plain, nothing", 0, covered(0, 0, W, W));
    draw(tiny, 3, 4, 3, NULL, 0, 0, 0, 0, 1, 0, 1, 0);
    EXPECT("a triangle inside a pixel, missing its centre: conservative, that pixel", 1, cov[20][20] != 0);
    check_tri("a triangle inside a pixel", tiny, 0, 1.5);
    // a thin sliver, both windings
    const float sliver[3][4] = {{-0.8f, -0.7f, 0, 1}, {0.75f, 0.6f, 0, 1}, {0.76f, 0.62f, 0, 1}}, sliver_r[3][4] = {{-0.8f, -0.7f, 0, 1}, {0.76f, 0.62f, 0, 1}, {0.75f, 0.6f, 0, 1}};
    draw(sliver, 3, 4, 3, NULL, 0, 0, 0, 0, 1, 0, 1, 0); check_tri("a sliver", sliver, 0, 12);
    draw(sliver_r, 3, 4, 3, NULL, 0, 0, 0, 0, 1, 0, 1, 0); check_tri("a sliver, the other winding", sliver_r, 0, 12);
    // a broad triangle: covered and bounded, with and without dilation, and its outputs where the plain draw writes
    const float tri[3][4] = {{-0.61f, -0.53f, 0, 1}, {0.57f, -0.41f, 0, 1}, {-0.07f, 0.66f, 0, 1}};
    draw(tri, 3, 4, 3, NULL, 0, 0, 0, 0, 1, 0, 1, 0); check_tri("a triangle", tri, 0, 2.0);
    static float cr[W][W]; memcpy(cr, cov, sizeof cr);
    draw(tri, 3, 4, 3, NULL, 0, 0, 0, 0, 1, 0, 1, 0.75f); check_tri("a triangle, dilation 0.75", tri, 0.75f, 2.8);
    draw(tri, 3, 4, 3, NULL, 0, 0, 0, 0, 1, 0, 0, 0);
    { long plain = 0, differ = 0, extra = 0;
      for (int y = 0; y < W; y++) for (int x = 0; x < W; x++) { if (cov[y][x] != 0) { plain++; differ += fabsf(cov[y][x] - cr[y][x]) > 1e-3f; } else extra += cr[y][x] != 0; }
      { int shown = 0; for (int y = 0; y < W && shown < 6; y++) for (int x = 0; x < W && shown < 6; x++) if (cov[y][x] != 0 && fabsf(cov[y][x] - cr[y][x]) > 1e-3f) { fprintf(stderr, "  (%d,%d) plain %.6f conservative %.6f\n", x, y, cov[y][x], cr[y][x]); shown++; } }
      EXPECT("a triangle: pixels the plain draw writes whose output differs", 0, differ);
      EXPECT("a triangle: more pixels written than the plain draw", 1, extra > 0 && plain > 300); }
    // a strip and a fan of two triangles: a quad, each triangle covered
    const float quad[4][4] = {{-0.5f, -0.5f, 0, 1}, {0.5f, -0.5f, 0, 1}, {-0.5f, 0.5f, 0, 1}, {0.5f, 0.5f, 0, 1}}, fan[4][4] = {{-0.5f, -0.5f, 0, 1}, {0.5f, -0.5f, 0, 1}, {0.5f, 0.5f, 0, 1}, {-0.5f, 0.5f, 0, 1}};
    draw(quad, 4, 5, 4, NULL, 0, 0, 0, 0, 1, 0, 1, 0);
    EXPECT("a strip: the quad's 32x32 pixels", 32 * 32, covered(16, 16, 48, 48));
    EXPECT("a strip: nothing past a pixel's ring around the quad", 0, covered(0, 0, W, W) - covered(15, 15, 49, 49));
    draw(fan, 4, 6, 4, NULL, 0, 0, 0, 0, 1, 0, 1, 0);
    EXPECT("a fan: the quad's 32x32 pixels", 32 * 32, covered(16, 16, 48, 48));
    EXPECT("a fan: nothing past a pixel's ring around the quad", 0, covered(0, 0, W, W) - covered(15, 15, 49, 49));
    // an indexed list with 16-bit indices, a base vertex and a restart index: the triangle with it dropped
    const float pts[7][4] = {{0, 0, 9, 1}, {-0.75f, 0.75f, 0, 1}, {-0.25f, 0.75f, 0, 1}, {-0.75f, 0.25f, 0, 1}, {0.25f, -0.25f, 0, 1}, {0.75f, -0.25f, 0, 1}, {0.25f, -0.75f, 0, 1}};
    const uint16_t ix[6] = {0, 1, 2, 3, 0xffff, 5};
    draw(pts, 7, 4, 6, ix, 2, 1, 1, 0xffff, 1, 0, 1, 0);
    EXPECT("an indexed list: its first triangle (top left)", 1, covered(8, 8, 24, 24) > 100);
    EXPECT("an indexed list: the triangle with the restart index dropped", 0, covered(32, 32, W, W));
    // two instances, the second one shifted right by 1 (half the target)
    const float small[3][4] = {{-0.9f, 0.1f, 0, 1}, {-0.5f, 0.1f, 0, 1}, {-0.9f, 0.5f, 0, 1}};
    draw(small, 3, 4, 3, NULL, 0, 0, 0, 0, 2, 1.0f, 1, 0);
    EXPECT("two instances: both drawn", 1, covered(0, 0, 32, 32) > 50 && covered(32, 0, W, 32) > 50);
    // a corner behind the eye: drawn as it is, as the plain draw draws it
    const float behind[3][4] = {{-0.5f, -0.5f, 0, 1}, {0.5f, -0.5f, 0, 1}, {0, 0.5f, 0, -1}};
    draw(behind, 3, 4, 3, NULL, 0, 0, 0, 0, 1, 0, 0, 0); long plain = covered(0, 0, W, W); memcpy(cr, cov, sizeof cr);
    draw(behind, 3, 4, 3, NULL, 0, 0, 0, 0, 1, 0, 1, 0);
    { long same = 0; for (int y = 0; y < W; y++) for (int x = 0; x < W; x++) same += (cov[y][x] != 0) == (cr[y][x] != 0);
      EXPECT("a corner behind the eye: the same pixels as the plain draw", W * W, same); (void)plain; }
    printf("t_conserv: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
