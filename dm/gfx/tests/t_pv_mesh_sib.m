// Pre-Apple10 LDTRAM mesh fallback over a sparse indirect index buffer (nvn_pv_mesh.inc pv_mesh_draw / pv_mdx_next, nvn_mtl.m mdx_run_core):
// the real dm/gfx/msl/mdx.metal sib_plan / sib_plan_range / sib_copy kernels compact the indices of indirect multi-draws through a sparse page table
// (shuffled physical pages, unmapped holes, a page offset), and the real dmsh_pvm.py mesh shader draws every record from the compacted copy, as the host does:
// per-draw records 48 bytes apart, the draw block's ib the staging buffer, ind the masked record, the mesh grid at +32. Several submissions in flight on a
// ring of staging slots, two compaction runs per submission (the staging cursor runs on), and a later pass that draws the first run's records again.
// Each triangle covers one pixel center; every frame checks that each live triangle is drawn once with the right corners and no other pixel is touched.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

static int checks, failed;

typedef struct { uint64_t base; uint32_t stride, divisor; } dm_vstream_c;
typedef struct { dm_vstream_c s[16]; uint32_t attr[32]; } dm_vlayout_c;
typedef struct { uint64_t ib, ind; uint32_t itype, prim, first, count; int32_t base_vertex; uint32_t base_instance, restart, ri; } pvm_block;
typedef struct { uint64_t rec, cnt, out, pages, curs, disp, jobs; uint32_t i, words, isz, page_off, page_cnt; } sib_pjob;
typedef struct { uint64_t rec, cnt, out, pages, curs, disp, jobs; int64_t stride; uint32_t max_n, words, isz, page_off, page_cnt; } sib_prjob;
typedef struct { uint64_t jobs, out_ib; uint32_t jobs_cap, pad; } sib_cargs;
typedef struct { float pos[4]; uint32_t tag[4]; } Vert;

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
"    out.m_0 = float4(1.0);\n"
"    out.m_2 = as_type<float4>(uint4(gl_VertexIndex, in.m_1.x, gl_InstanceIndex, 0u));\n"
"    return out;\n"
"}\n";

// Reads the mesh shader's per-primitive outputs for location 2 (dmsh_rewrite.PER_VERTEX_BASE 64 + 3 * 2 + v)
static NSString *k_fs =
@"#include <metal_stdlib>\nusing namespace metal;\n"
"struct I { float4 fc [[position]]; float4 a0 [[user(locn70), flat]]; float4 a1 [[user(locn71), flat]]; float4 a2 [[user(locn72), flat]]; };\n"
"fragment float4 fs(I in [[stage_in]], device uint *got [[buffer(0)]], device atomic_uint *hits [[buffer(1)]])\n{\n"
"    uint p = uint(in.fc.y) * 256u + uint(in.fc.x);\n"
"    uint4 a = as_type<uint4>(in.a0), b = as_type<uint4>(in.a1), c = as_type<uint4>(in.a2);\n"
"    bool ok = a.x == a.y && b.x == b.y && c.x == c.y && b.x == a.x + 1u && c.x == a.x + 2u && a.x % 3u == 0u;\n"
"    got[p] = ok ? a.x + 1u : 0xFFFFFFFFu;\n"
"    atomic_fetch_add_explicit(&hits[p], 1u, memory_order_relaxed);\n"
"    return float4(1.0);\n"
"}\n";

enum { W = 256, NTRI = W * W, NV = 3 * NTRI, P = 32, MAXN = 64, SLOTS = 2, FRAMES = 300, PAGE = 4096 };
enum { POOL1 = 49152 };   // run 1 (32-bit indices) draws triangles [0, POOL1), run 2 (16-bit, base vertex) [POOL1, NTRI)
enum { VPAGES = 1024, PPAGES = 1024 };   // virtual pages of the sparse index buffer, physical pages backing them

typedef struct {
    id<MTLBuffer> phys, pages, rec1, rec2, cnt, out1, out2, jobs1, jobs2, prj, disp, cargs, curs, ib, sjobs, got[3], hits[3];
    id<MTLCommandBuffer> cb;
    // expectations
    uint32_t live1, live2, page_off;
    uint8_t want[3][NTRI];   // pass A: run 1, pass B: run 2, pass C: run 1 again
} slot;

static id<MTLDevice> g_dev;
static id<MTLCommandQueue> g_q;
static id<MTLComputePipelineState> g_plan, g_plan_r, g_copy;
static id<MTLRenderPipelineState> g_pso;
static id<MTLBuffer> g_vb;
static uint32_t g_vmap[VPAGES];   // virtual page → physical page + 1 (0: hole)

static uint32_t rnd(void) { static uint64_t s = 0x9E3779B97F4A7C15ull; s ^= s << 13; s ^= s >> 7; s ^= s << 17; return (uint32_t)s; }

static void put_index(slot *s, uint64_t vbyte, uint32_t v, uint32_t isz) {
    for (uint32_t b = 0; b < isz; b++) {
        uint64_t vb = vbyte + b, vp = vb / PAGE;
        if (vp >= VPAGES || !g_vmap[vp]) { fprintf(stderr, "index in a hole (test bug)\n"); exit(1); }
        ((uint8_t *)s->phys.contents)[(uint64_t)(g_vmap[vp] - 1) * PAGE + vb % PAGE] = (uint8_t)(v >> (8 * b));
    }
}

// A multi-draw of up to MAXN records: triangles from pool [lo, hi) in random order, laid out at random gaps in the virtual index buffer from vstart.
// Returns the live count; fills records and the expected pixels.
static uint32_t build_run(slot *s, uint32_t *rec, uint32_t lo, uint32_t hi, uint32_t isz, uint64_t vstart, uint32_t page_off, uint8_t *want, int32_t *bv_out) {
    static uint32_t perm[NTRI];
    uint32_t n = hi - lo;
    for (uint32_t i = 0; i < n; i++) perm[i] = lo + i;
    for (uint32_t i = n - 1; i > 0; i--) { uint32_t j = rnd() % (i + 1); uint32_t t = perm[i]; perm[i] = perm[j]; perm[j] = t; }
    uint32_t live = rnd() % (MAXN + 1), used = 0;
    int32_t bv = isz == 2 ? (int32_t)(3 * lo) : (int32_t)(rnd() % 7);
    if (isz == 4) { while (lo * 3 < (uint32_t)bv) bv--; }
    *bv_out = bv;
    uint64_t at = vstart;   // index position (in elements) in the virtual buffer, relative to the buffer's base (page_off into its first page)
    for (uint32_t d = 0; d < MAXN; d++) {
        uint32_t tris = (rnd() % 4 == 0) ? 0 : rnd() % 1500;
        if (used + tris > n) tris = n - used;
        uint32_t inst = 1;
        at += rnd() % 64;
        rec[5 * d + 0] = tris * 3; rec[5 * d + 1] = inst; rec[5 * d + 2] = (uint32_t)at; rec[5 * d + 3] = (uint32_t)bv; rec[5 * d + 4] = 0;
        for (uint32_t t = 0; t < tris; t++) {
            uint32_t k = perm[used + t];
            for (uint32_t c = 0; c < 3; c++) put_index(s, (uint64_t)page_off + (at + 3 * t + c) * isz, 3 * k + c - (uint32_t)bv, isz);
            if (d < live) want[k] = 1;
        }
        used += tris; at += 3ull * tris;
    }
    return live;
}

static void plan_jobs(id<MTLComputeCommandEncoder> ce, slot *s, id<MTLBuffer> jobs, id<MTLBuffer> rec, id<MTLBuffer> out, uint32_t cnt_off, uint32_t isz, uint32_t page_off, int range, uint32_t disp_off) {
    uint64_t disp = s->disp.gpuAddress + disp_off;
    uint32_t words = 5u | (4u << 4) | (P << 8);
    if (range) {
        sib_prjob j = {rec.gpuAddress, s->cnt.gpuAddress + cnt_off, out.gpuAddress, s->pages.gpuAddress, s->curs.gpuAddress, disp, s->sjobs.gpuAddress, 20, MAXN, words, isz, page_off, VPAGES};
        memcpy(s->prj.contents, &j, sizeof j);
        [ce setComputePipelineState:g_plan_r]; [ce setBuffer:s->prj offset:0 atIndex:0];
    } else {
        sib_pjob *j = jobs.contents;
        for (uint32_t i = 0; i < MAXN; i++)
            j[i] = (sib_pjob){rec.gpuAddress + 20ull * i, s->cnt.gpuAddress + cnt_off, out.gpuAddress + 48ull * i, s->pages.gpuAddress, s->curs.gpuAddress, disp, s->sjobs.gpuAddress, i, words, isz, page_off, VPAGES};
        [ce setComputePipelineState:g_plan]; [ce setBuffer:jobs offset:0 atIndex:0];
    }
    [ce dispatchThreadgroups:MTLSizeMake(1, 1, 1) threadsPerThreadgroup:MTLSizeMake(64, 1, 1)];
}

static void copy_jobs(id<MTLComputeCommandEncoder> ce, slot *s, uint32_t disp_off) {
    [ce memoryBarrierWithScope:MTLBarrierScopeBuffers];
    sib_cargs a = {s->sjobs.gpuAddress, s->ib.gpuAddress, (uint32_t)(s->sjobs.length / 32), 0};
    memcpy(s->cargs.contents, &a, sizeof a);
    [ce setComputePipelineState:g_copy]; [ce setBuffer:s->cargs offset:0 atIndex:0];
    [ce dispatchThreadgroupsWithIndirectBuffer:s->disp indirectBufferOffset:disp_off threadsPerThreadgroup:MTLSizeMake(64, 1, 1)];
}

static void draw_run(id<MTLCommandBuffer> cb, slot *s, id<MTLBuffer> out, uint32_t isz, int pass) {
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatR8Unorm width:W height:W mipmapped:NO];
    td.usage = MTLTextureUsageRenderTarget; td.storageMode = MTLStorageModePrivate;
    MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor renderPassDescriptor];
    rp.colorAttachments[0].texture = [g_dev newTextureWithDescriptor:td]; rp.colorAttachments[0].loadAction = MTLLoadActionClear; rp.colorAttachments[0].storeAction = MTLStoreActionDontCare;
    id<MTLRenderCommandEncoder> en = [cb renderCommandEncoderWithDescriptor:rp];
    [en setRenderPipelineState:g_pso];
    [en setCullMode:MTLCullModeNone];
    dm_vlayout_c L; memset(&L, 0, sizeof L);
    L.s[0].base = g_vb.gpuAddress; L.s[0].stride = sizeof(Vert);
    L.attr[0] = 0x2E; L.attr[1] = 0x2F | (16u << 8);
    [en setMeshBytes:&L length:sizeof L atIndex:16];
    [en useResource:g_vb usage:MTLResourceUsageRead stages:MTLRenderStageMesh];
    [en useResource:s->ib usage:MTLResourceUsageRead stages:MTLRenderStageMesh];
    [en useResource:out usage:MTLResourceUsageRead stages:MTLRenderStageMesh];
    [en setFragmentBuffer:s->got[pass] offset:0 atIndex:0];
    [en setFragmentBuffer:s->hits[pass] offset:0 atIndex:1];
    for (uint32_t i = 0; i < MAXN; i++) {   // as pv_mesh_encode, then pv_mdx_next for each later record: the template with ind moved to the record's copy
        pvm_block blk = {s->ib.gpuAddress, out.gpuAddress + 48ull * i, isz, 4u, 0u, 0u, 0, 0u, 0u, 0u};
        [en setMeshBytes:&blk length:sizeof blk atIndex:12];
        [en drawMeshThreadgroupsWithIndirectBuffer:out indirectBufferOffset:48ull * i + 32 threadsPerObjectThreadgroup:MTLSizeMake(1, 1, 1) threadsPerMeshThreadgroup:MTLSizeMake(3 * P, 1, 1)];
    }
    [en endEncoding];
}

static void submit(slot *s, int frame) {
    memset(s->want, 0, sizeof s->want);
    memset(s->phys.contents, 0xEE, s->phys.length);
    uint32_t *c = s->curs.contents; c[0] = 0; c[1] = 0; c[2] = 0; c[3] = (uint32_t)s->ib.length;   // sib_acquire
    uint32_t *dp = s->disp.contents; dp[0] = 0; dp[1] = 1; dp[2] = 1; dp[3] = (uint32_t)(s->sjobs.length / 32);
    for (int p = 0; p < 3; p++) { memset(s->got[p].contents, 0, s->got[p].length); memset(s->hits[p].contents, 0, s->hits[p].length); }
    memset(s->out1.contents, 0xAB, s->out1.length); memset(s->out2.contents, 0xAB, s->out2.length);
    uint32_t page_off = 0x40 + 4 * (rnd() % 900);   // the index buffer's address within its first page
    int32_t bv1, bv2; s->page_off = page_off;
    s->live1 = build_run(s, s->rec1.contents, 0, POOL1, 4, 0, page_off, s->want[0], &bv1);
    uint64_t v2 = (uint64_t)(VPAGES / 2) * PAGE / 2;   // run 2's indices: the upper half of the virtual buffer (16-bit elements)
    s->live2 = build_run(s, s->rec2.contents, POOL1, NTRI, 2, v2, page_off, s->want[1], &bv2);
    memcpy(s->want[2], s->want[0], NTRI);
    uint32_t *cn = s->cnt.contents; cn[0] = s->live1; cn[1] = s->live2;
    int range = frame & 1;   // odd frames: run 1 through sib_plan_range (OP_MULTI_DRAW ranges), even frames: per-draw sib_plan (pv_mesh's chained draws)
    id<MTLCommandBuffer> cb = [g_q commandBuffer];
    id<MTLComputeCommandEncoder> ce = [cb computeCommandEncoder];
    for (id<MTLBuffer> b in @[s->phys, s->pages, s->rec1, s->rec2, s->cnt, s->out1, s->out2, s->jobs1, s->jobs2, s->prj, s->disp, s->cargs, s->curs, s->ib, s->sjobs]) [ce useResource:b usage:MTLResourceUsageRead | MTLResourceUsageWrite];
    plan_jobs(ce, s, s->jobs1, s->rec1, s->out1, 0, 4, page_off, range, 0);
    copy_jobs(ce, s, 0);
    [ce endEncoding];
    draw_run(cb, s, s->out1, 4, 0);
    // a second compaction run in the same submission: new jobs from 0 (a fresh dispatch record), the staging cursor goes on
    ce = [cb computeCommandEncoder];
    for (id<MTLBuffer> b in @[s->phys, s->pages, s->rec2, s->cnt, s->out2, s->jobs2, s->disp, s->cargs, s->curs, s->ib, s->sjobs]) [ce useResource:b usage:MTLResourceUsageRead | MTLResourceUsageWrite];
    uint32_t *dp2 = dp + 4; dp2[0] = 0; dp2[1] = 1; dp2[2] = 1; dp2[3] = dp[3];
    plan_jobs(ce, s, s->jobs2, s->rec2, s->out2, 4, 2, page_off, 0, 16);
    copy_jobs(ce, s, 16);
    [ce endEncoding];
    draw_run(cb, s, s->out2, 2, 1);
    draw_run(cb, s, s->out1, 4, 2);   // a later pass (the G-buffer after the depth prepass) draws run 1's records and compacted indices again
    s->cb = cb;
    [cb commit];
}

static void check(slot *s, int frame) {
    [s->cb waitUntilCompleted];
    if (s->cb.error) { fprintf(stderr, "frame %d: command buffer error %s\n", frame, s->cb.error.localizedDescription.UTF8String); failed++; return; }
    const uint32_t *cc = s->curs.contents;
    if (cc[1] || cc[2]) { fprintf(stderr, "frame %d: staging overflow (bytes %u jobs %u)\n", frame, cc[1], cc[2]); failed++; }
    static const char *names[3] = {"run 1 (32-bit)", "run 2 (16-bit, base vertex)", "run 1 again"};
    for (int p = 0; p < 3; p++) {
        const uint32_t *got = s->got[p].contents, *hits = s->hits[p].contents;
        int missing = 0, extra = 0, wrong = 0, dup = 0, first = -1;
        for (uint32_t k = 0; k < NTRI; k++) {
            if (s->want[p][k]) {
                if (!hits[k]) missing++;
                else if (hits[k] > 1) dup++;
                else if (got[k] != 3 * k + 1) wrong++;
                else continue;
            } else if (hits[k]) extra++;
            else continue;
            if (first < 0) first = (int)k;
        }
        checks++;
        if (missing || extra || wrong || dup) {
            failed++;
            if (failed <= 12) fprintf(stderr, "frame %d %s (live %u / %u): missing %d extra %d wrong %d twice %d (first triangle %d: hits %u got %#x)\n",
                                      frame, names[p], p == 1 ? s->live2 : s->live1, MAXN, missing, extra, wrong, dup, first, first >= 0 ? hits[first] : 0, first >= 0 ? got[first] : 0);
        }
    }
}

int main(void) { @autoreleasepool {
    g_dev = MTLCreateSystemDefaultDevice(); g_q = [g_dev newCommandQueue];
    printf("t_pv_mesh_sib on %s\n", g_dev.name.UTF8String);
    char dir[] = "/tmp/t_pv_mesh_sib.XXXXXX"; if (!mkdtemp(dir)) return 1;
    NSString *dirS = @(dir), *vsIn = [dirS stringByAppendingPathComponent:@"vs.metal"], *vsOut = [dirS stringByAppendingPathComponent:@"vs_bm.metal"];
    [k_vs writeToFile:vsIn atomically:NO encoding:NSUTF8StringEncoding error:nil];
    NSString *gfx = [NSFileManager.defaultManager fileExistsAtPath:@"../tools/dmsh_pvm.py"] ? @".." : @"dm/gfx";
    const char *py = getenv("PYTHON") ?: "python3";
    NSTask *t = [NSTask new]; t.executableURL = [NSURL fileURLWithPath:@"/usr/bin/env"];
    t.arguments = @[@(py), @"-c", @"import sys; sys.path.insert(0, sys.argv[3]); import dmsh_pvm; bm, info = dmsh_pvm.variant(open(sys.argv[1]).read(), [2]); assert bm and info['prims'] == 32, info; open(sys.argv[2], 'w').write(bm)",
                    vsIn, vsOut, [gfx stringByAppendingPathComponent:@"tools"]];
    NSError *e = nil;
    if (![t launchAndReturnError:&e]) { fprintf(stderr, "python: %s\n", e.localizedDescription.UTF8String); return 1; }
    [t waitUntilExit]; if (t.terminationStatus) { fprintf(stderr, "dmsh_pvm generation failed\n"); return 1; }
    NSString *bm = [NSString stringWithContentsOfFile:vsOut encoding:NSUTF8StringEncoding error:nil];
    NSString *mdx = [NSString stringWithContentsOfFile:[gfx stringByAppendingPathComponent:@"msl/mdx.metal"] encoding:NSUTF8StringEncoding error:nil];
    [NSFileManager.defaultManager removeItemAtPath:dirS error:nil];
    if (!bm || !mdx) { fprintf(stderr, "read shaders failed\n"); return 1; }
    MTLCompileOptions *o = [MTLCompileOptions new]; o.languageVersion = MTLLanguageVersion3_2;
    id<MTLLibrary> ml = [g_dev newLibraryWithSource:bm options:o error:&e]; if (!ml) { fprintf(stderr, "bm: %s\n", e.localizedDescription.UTF8String); return 1; }
    id<MTLLibrary> fl = [g_dev newLibraryWithSource:k_fs options:o error:&e]; if (!fl) { fprintf(stderr, "fs: %s\n", e.localizedDescription.UTF8String); return 1; }
    MTLCompileOptions *o4 = [MTLCompileOptions new]; o4.languageVersion = MTLLanguageVersion4_0;
    id<MTLLibrary> xl = [g_dev newLibraryWithSource:mdx options:o4 error:&e]; if (!xl) { fprintf(stderr, "mdx: %s\n", e.localizedDescription.UTF8String); return 1; }
    id<MTLFunction> fp = [xl newFunctionWithName:@"sib_plan"], fpr = [xl newFunctionWithName:@"sib_plan_range"], fc = [xl newFunctionWithName:@"sib_copy"];
    if (!fp || !fpr || !fc) { fprintf(stderr, "missing sib kernels\n"); return 1; }
    g_plan = [g_dev newComputePipelineStateWithFunction:fp error:&e];
    g_plan_r = [g_dev newComputePipelineStateWithFunction:fpr error:&e];
    g_copy = [g_dev newComputePipelineStateWithFunction:fc error:&e];
    if (!g_plan || !g_plan_r || !g_copy) { fprintf(stderr, "kernels: %s\n", e.localizedDescription.UTF8String); return 1; }
    MTLMeshRenderPipelineDescriptor *md = [MTLMeshRenderPipelineDescriptor new];
    md.meshFunction = [ml newFunctionWithName:@"dm_pvm"]; md.fragmentFunction = [fl newFunctionWithName:@"fs"];
    md.maxTotalThreadsPerMeshThreadgroup = 3 * P; md.colorAttachments[0].pixelFormat = MTLPixelFormatR8Unorm;
    g_pso = [g_dev newRenderPipelineStateWithMeshDescriptor:md options:0 reflection:nil error:&e];
    if (!g_pso) { fprintf(stderr, "pso: %s\n", e.localizedDescription.UTF8String); return 1; }

    // Triangle k covers the center of pixel (k % W, k / W)
    g_vb = [g_dev newBufferWithLength:NV * sizeof(Vert) options:MTLResourceStorageModeShared];
    Vert *v = g_vb.contents;
    for (uint32_t k = 0; k < NTRI; k++) {
        float x = (float)(k % W), y = (float)(k / W), cx[3] = {0.15f, 0.85f, 0.5f}, cy[3] = {0.2f, 0.2f, 0.85f};
        for (int c = 0; c < 3; c++) {
            Vert *p = &v[3 * k + c];
            p->pos[0] = (x + cx[c]) / W * 2 - 1; p->pos[1] = 1 - (y + cy[c]) / W * 2; p->pos[2] = 0.5f; p->pos[3] = 1;
            p->tag[0] = 3 * k + c; p->tag[1] = p->tag[2] = p->tag[3] = 0;
        }
    }
    // Sparse layout: virtual pages mapped to shuffled physical pages; the pages between and after the two runs' indices are holes (put_index checks it never writes one)
    uint32_t pp[PPAGES]; for (uint32_t i = 0; i < PPAGES; i++) pp[i] = i;
    for (uint32_t i = PPAGES - 1; i > 0; i--) { uint32_t j = rnd() % (i + 1); uint32_t x = pp[i]; pp[i] = pp[j]; pp[j] = x; }
    for (uint32_t i = 0; i < VPAGES; i++) g_vmap[i] = (i >= 200 && i < 500) || i >= 600 ? 0 : pp[i] + 1;

    slot S[SLOTS];
    for (int i = 0; i < SLOTS; i++) {
        slot *s = &S[i];
        s->phys = [g_dev newBufferWithLength:(NSUInteger)PPAGES * PAGE options:MTLResourceStorageModeShared];
        s->pages = [g_dev newBufferWithLength:VPAGES * 8 options:MTLResourceStorageModeShared];
        uint64_t *pg = s->pages.contents; for (uint32_t k = 0; k < VPAGES; k++) pg[k] = g_vmap[k] ? s->phys.gpuAddress + (uint64_t)(g_vmap[k] - 1) * PAGE : 0;
        s->rec1 = [g_dev newBufferWithLength:20 * MAXN options:MTLResourceStorageModeShared];
        s->rec2 = [g_dev newBufferWithLength:20 * MAXN options:MTLResourceStorageModeShared];
        s->cnt = [g_dev newBufferWithLength:16 options:MTLResourceStorageModeShared];
        s->out1 = [g_dev newBufferWithLength:48 * MAXN options:MTLResourceStorageModeShared];
        s->out2 = [g_dev newBufferWithLength:48 * MAXN options:MTLResourceStorageModeShared];
        s->jobs1 = [g_dev newBufferWithLength:sizeof(sib_pjob) * 64 options:MTLResourceStorageModeShared];
        s->jobs2 = [g_dev newBufferWithLength:sizeof(sib_pjob) * 64 options:MTLResourceStorageModeShared];
        s->prj = [g_dev newBufferWithLength:sizeof(sib_prjob) options:MTLResourceStorageModeShared];
        s->disp = [g_dev newBufferWithLength:32 options:MTLResourceStorageModeShared];
        s->cargs = [g_dev newBufferWithLength:sizeof(sib_cargs) options:MTLResourceStorageModeShared];
        s->curs = [g_dev newBufferWithLength:16 options:MTLResourceStorageModeShared];
        s->ib = [g_dev newBufferWithLength:4u << 20 options:MTLResourceStorageModePrivate];
        s->sjobs = [g_dev newBufferWithLength:32 * 4096 options:MTLResourceStorageModePrivate];
        for (int p = 0; p < 3; p++) { s->got[p] = [g_dev newBufferWithLength:NTRI * 4 options:MTLResourceStorageModeShared]; s->hits[p] = [g_dev newBufferWithLength:NTRI * 4 options:MTLResourceStorageModeShared]; }
        s->cb = nil;
    }
    for (int f = 0; f < FRAMES + SLOTS; f++) {
        slot *s = &S[f % SLOTS];
        if (s->cb) { check(s, f - SLOTS); s->cb = nil; }
        if (f < FRAMES) submit(s, f);
    }
    printf("t_pv_mesh_sib: %d checks, %d failed\n", checks, failed);
    return failed ? 1 : 0;
}}
