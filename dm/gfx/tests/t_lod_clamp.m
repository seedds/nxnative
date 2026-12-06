// Sampler LOD clamp precedence in the NVN Metal replay layer (nvn_mtl.m samp_lod_clamp, samp_by_id, samp_rect, fb_reach):
// Maxwell / D3D11-12 clamps LOD as max(lod_min, min(lod_max, lod)) so lod_min takes precedence when lod_min > lod_max;
// Apple Metal evaluates min(max(lod, lodMinClamp), lodMaxClamp) where lodMaxClamp wins instead.
// Verifies samp_lod_clamp edge cases, real GPU sampling on a 7-level mip chain (including Super Mario Odyssey LavaHot's
// 2.3 / 0.0 clamp under DM_NVN_ANISO=0 and 16), raw Metal positive control, samp_rect, and fb_reach consistency.
#include "../nvn/nvn_mtl.m"
#include <math.h>
uint64_t g_t0_ns;
int dm_guest_as_contains(uintptr_t address) { (void)address; return 0; }
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, ...) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL (line %d): ", __LINE__); fprintf(stderr, __VA_ARGS__); fprintf(stderr, "\n"); } } while (0)

static void run_sample(id<MTLComputePipelineState> pso, id<MTLTexture> tex, id<MTLSamplerState> samp, float out[5]) {
    id<MTLBuffer> buf = [g_dev newBufferWithLength:sizeof(float) * 5 options:MTLResourceStorageModeShared];
    id<MTLCommandBuffer> cb = q_cb();
    id<MTLComputeCommandEncoder> ce = [cb computeCommandEncoder];
    [ce setComputePipelineState:pso];
    [ce setTexture:tex atIndex:0];
    [ce setSamplerState:samp atIndex:0];
    [ce setBuffer:buf offset:0 atIndex:0];
    [ce dispatchThreads:MTLSizeMake(1, 1, 1) threadsPerThreadgroup:MTLSizeMake(1, 1, 1)];
    [ce endEncoding];
    [cb commit];
    [cb waitUntilCompleted];
    memcpy(out, buf.contents, sizeof(float) * 5);
}

int main(void) { @autoreleasepool {
    mtl_init();

    // 1. samp_lod_clamp unit contract
    struct { float rmin, rmax, wmin, wmax; const char *label; } uc[] = {
        { 0.0f, 1000.0f, 0.0f, 1000.0f, "normal range" },
        { -1000.0f, 1000.0f, 0.0f, 1000.0f, "negative min clamped to 0" },
        { 2.3f, 0.0f, 2.3f, 2.3f, "inverted 2.3..0.0 pins to min 2.3" },
        { 2.5f, -1.0f, 2.5f, 2.5f, "inverted 2.5..-1.0 pins to min 2.5" },
        { -5.0f, -2.0f, 0.0f, 0.0f, "both negative clamp to 0..0" },
        { 3.6f, 13.0f, 3.6f, 13.0f, "raised min with higher max" },
        { NAN, 5.0f, 0.0f, 5.0f, "NaN min becomes 0" },
        { 2.3f, NAN, 2.3f, 2.3f, "NaN max pins to min" },
        { NAN, NAN, 0.0f, 0.0f, "both NaN become 0..0" },
    };
    for (unsigned i = 0; i < sizeof uc / sizeof *uc; i++) {
        float lo = -1.f, hi = -1.f;
        samp_lod_clamp(uc[i].rmin, uc[i].rmax, &lo, &hi);
        CHECK(lo == uc[i].wmin && hi == uc[i].wmax, "%s: got (%g, %g) want (%g, %g)", uc[i].label, lo, hi, uc[i].wmin, uc[i].wmax);
    }

    // 2. Build a 64x64 7-level R8Unorm texture where level l is filled with l * 32
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatR8Unorm width:64 height:64 mipmapped:YES];
    td.usage = MTLTextureUsageShaderRead;
    id<MTLTexture> tex = [g_dev newTextureWithDescriptor:td];
    CHECK(tex != nil && tex.mipmapLevelCount == 7, "7-level test texture created");
    for (int l = 0; l < 7; l++) {
        NSUInteger sz = 64u >> l;
        uint8_t *px = malloc(sz * sz);
        memset(px, (uint8_t)(l * 32), sz * sz);
        [tex replaceRegion:MTLRegionMake2D(0, 0, sz, sz) mipmapLevel:(NSUInteger)l withBytes:px bytesPerRow:sz];
        free(px);
    }

    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:
        @"#include <metal_stdlib>\nusing namespace metal;\n"
        "kernel void k_lod(texture2d<float> t [[texture(0)]], sampler s [[sampler(0)]], device float *out [[buffer(0)]]) {\n"
        "    out[0] = t.sample(s, float2(0.5f), gradient2d(float2(0.0f, 0.0f), float2(0.0f, 0.0f))).r * (255.0f / 32.0f);\n"
        "    out[1] = t.sample(s, float2(0.5f), gradient2d(float2(1.0f / 64.0f, 0.0f), float2(0.0f, 1.0f / 64.0f))).r * (255.0f / 32.0f);\n"
        "    out[2] = t.sample(s, float2(0.5f), gradient2d(float2(0.25f, 0.0f), float2(0.0f, 0.25f))).r * (255.0f / 32.0f);\n"
        "    out[3] = t.sample(s, float2(0.5f), level(0.0f)).r * (255.0f / 32.0f);\n"
        "    out[4] = t.sample(s, float2(0.5f), level(5.0f)).r * (255.0f / 32.0f);\n"
        "}\n"
        options:nil error:&err];
    CHECK(lib != nil, "test Metal library compiles: %s", err ? err.localizedDescription.UTF8String : "");
    id<MTLComputePipelineState> pso = [g_dev newComputePipelineStateWithFunction:[lib newFunctionWithName:@"k_lod"] error:&err];
    CHECK(pso != nil, "test compute pipeline compiles");
    if (!pso) return 1;

    // 3. Positive control: raw Metal descriptor with lodMinClamp=2.3, lodMaxClamp=0.0 samples mip 0.0
    {
        MTLSamplerDescriptor *rd = [MTLSamplerDescriptor new];
        rd.minFilter = rd.magFilter = MTLSamplerMinMagFilterLinear;
        rd.mipFilter = MTLSamplerMipFilterLinear;
        rd.sAddressMode = rd.tAddressMode = MTLSamplerAddressModeRepeat;
        rd.lodMinClamp = 2.3f; rd.lodMaxClamp = 0.0f;
        id<MTLSamplerState> rs = [g_dev newSamplerStateWithDescriptor:rd];
        float v[5] = { -1 };
        run_sample(pso, tex, rs, v);
        CHECK(fabsf(v[0]) < 0.05f && fabsf(v[2]) < 0.05f && fabsf(v[4]) < 0.05f,
              "positive control: raw Metal lodMinClamp=2.3 lodMaxClamp=0.0 samples mip 0 (got %.2f %.2f %.2f)", v[0], v[2], v[4]);
    }

    // 4. NVN samplers through samp_by_id
    samp_par sp_inv = {.minf = 5, .magf = 1, .ws = 1, .wt = 1, .wr = 0, .lod_min = 2.3f, .lod_max = 0.0f, .aniso = 1};
    samp_par sp_inv2 = {.minf = 5, .magf = 1, .ws = 1, .wt = 1, .wr = 0, .lod_min = 2.5f, .lod_max = -1.0f, .aniso = 1};
    samp_par sp_neg = {.minf = 5, .magf = 1, .ws = 1, .wt = 1, .wr = 0, .lod_min = -5.0f, .lod_max = -2.0f, .aniso = 1};
    samp_par sp_norm = {.minf = 5, .magf = 1, .ws = 1, .wt = 1, .wr = 0, .lod_min = 1.0f, .lod_max = 4.0f, .aniso = 1};
    samp_par sp_nan = {.minf = 5, .magf = 1, .ws = 1, .wt = 1, .wr = 0, .lod_min = NAN, .lod_max = 0.0f, .aniso = 1};
    mtl_reg_samp(301, &sp_inv);
    mtl_reg_samp(302, &sp_inv2);
    mtl_reg_samp(303, &sp_neg);
    mtl_reg_samp(304, &sp_norm);
    mtl_reg_samp(305, &sp_nan);

    os_unfair_lock_lock(&g_rmu);
    id<MTLSamplerState> s301 = samp_by_id(301), s302 = samp_by_id(302), s303 = samp_by_id(303), s304 = samp_by_id(304);
    uint64_t r301_u = 0;
    id<MTLSamplerState> s301_u = samp_rect(301, 0, &r301_u);
    CHECK(s301 != nil && s302 != nil && s303 != nil && s304 != nil && s301_u != nil && r301_u != 0, "all samplers created");
    // Raw guest parameters are preserved in g_sreg; inverted clamp stays at game anisotropy even with DM_NVN_ANISO=16
    CHECK(g_sreg[301].lod_min == 2.3f && g_sreg[301].lod_max == 0.0f, "raw lod_min/lod_max preserved in g_sreg");
    CHECK(g_sview_g[301] == NULL, "inverted single-LOD clamp does not create raised-anisotropy twin");
    os_unfair_lock_unlock(&g_rmu);

    float v[5];
    run_sample(pso, tex, s301, v);
    for (int i = 0; i < 5; i++)
        CHECK(fabsf(v[i] - 2.3f) < 0.06f, "inverted 2.3..0.0 case %d samples mip 2.3 (got %.2f)", i, v[i]);

    run_sample(pso, tex, s302, v);
    for (int i = 0; i < 5; i++)
        CHECK(fabsf(v[i] - 2.5f) < 0.06f, "inverted 2.5..-1.0 case %d samples mip 2.5 (got %.2f)", i, v[i]);

    run_sample(pso, tex, s303, v);
    for (int i = 0; i < 5; i++)
        CHECK(fabsf(v[i] - 0.0f) < 0.06f, "negative -5.0..-2.0 case %d samples mip 0.0 (got %.2f)", i, v[i]);

    run_sample(pso, tex, s304, v);
    CHECK(fabsf(v[0] - 1.0f) < 0.06f && fabsf(v[1] - 1.0f) < 0.06f && fabsf(v[2] - 4.0f) < 0.06f &&
          fabsf(v[3] - 1.0f) < 0.06f && fabsf(v[4] - 4.0f) < 0.06f,
          "normal 1.0..4.0 clamp preserved (got %.2f %.2f %.2f %.2f %.2f)", v[0], v[1], v[2], v[3], v[4]);

    // 5. fb_reach matches clamped range for inverted clamps and rejects NaN
    NvShader *fs = [NvShader new];
    fs->rf.nb = 1; fs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SAMPT, .reg = 0};
    int lo = -1, hs = -1, hi = -1;
    CHECK(fb_reach(fs, 0, 301, 7, &lo, &hs, &hi) == 1 && lo == 2 && hs == 3 && hi == 3,
          "fb_reach(2.3..0.0) pins to levels 2..3 (got %d..%d/%d)", lo, hs, hi);
    CHECK(fb_reach(fs, 0, 305, 7, &lo, &hs, &hi) == 0, "fb_reach returns 0 on NaN LOD clamp");

    printf("t_lod_clamp (DM_NVN_ANISO=%s): %d checks, %d failed\n", getenv("DM_NVN_ANISO") ?: "unset", checks, failed);
    return failed != 0;
} }
