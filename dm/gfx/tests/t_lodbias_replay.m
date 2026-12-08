// DM_NVN_LODBIAS in the NVN Metal replay layer (nvn_lodbias.h, nvn_mtl.m samp_by_id): real GPU sampling on a 7-level mip chain whose level l
// holds l * 32, read through samplers samp_by_id creates. A raw Metal sampler with lodBias -1 is the positive control: Metal adds a sampler's
// bias to the LOD it computes from gradients and to an explicit level alike. Under DM_NVN_LODBIAS=-1 a trilinear surface sampler reads one level
// finer, explicit levels included, and keeps the game's own bias on top; with a nearest mip filter an explicit level moves a whole level at
// -0.5 already (4.5 picks level 4); a nearest-minification and a nearest-magnification sampler keep the game's levels.
// Without the switch every sampler reads the game's level. (Comparison, min / max reduction and single-LOD samplers are left to t_lodbias: the first
// needs a depth chain, Metal's validation layer refuses the second on this GPU, the third clamps to its level whatever the bias.)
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

static void run_sample(id<MTLComputePipelineState> pso, id<MTLTexture> tex, id<MTLSamplerState> samp, float out[3]) {
    id<MTLBuffer> buf = [g_dev newBufferWithLength:sizeof(float) * 3 options:MTLResourceStorageModeShared];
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
    memcpy(out, buf.contents, sizeof(float) * 3);
}

int main(void) { @autoreleasepool {
    mtl_init();
    float add = nvn_lodbias_env(getenv("DM_NVN_LODBIAS"));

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
        "    out[0] = t.sample(s, float2(0.5f), gradient2d(float2(0.25f, 0.0f), float2(0.0f, 0.25f))).r * (255.0f / 32.0f);\n"     // LOD 4
        "    out[1] = t.sample(s, float2(0.5f), gradient2d(float2(1.0f / 16.0f, 0.0f), float2(0.0f, 1.0f / 16.0f))).r * (255.0f / 32.0f);\n"   // LOD 2
        "    out[2] = t.sample(s, float2(0.5f), level(5.0f)).r * (255.0f / 32.0f);\n"
        "}\n"
        options:nil error:&err];
    CHECK(lib != nil, "test Metal library compiles: %s", err ? err.localizedDescription.UTF8String : "");
    id<MTLComputePipelineState> pso = [g_dev newComputePipelineStateWithFunction:[lib newFunctionWithName:@"k_lod"] error:&err];
    CHECK(pso != nil, "test compute pipeline compiles");
    if (!pso) return 1;

    // Positive control: a raw Metal sampler with lodBias -1 reads one level finer, from gradients and at the explicit level alike
    {
        MTLSamplerDescriptor *rd = [MTLSamplerDescriptor new];
        rd.minFilter = rd.magFilter = MTLSamplerMinMagFilterLinear;
        rd.mipFilter = MTLSamplerMipFilterLinear;
        rd.lodBias = -1.0f;
        float v[3] = { -1, -1, -1 };
        run_sample(pso, tex, [g_dev newSamplerStateWithDescriptor:rd], v);
        CHECK(fabsf(v[0] - 3.0f) < 0.06f && fabsf(v[1] - 1.0f) < 0.06f && fabsf(v[2] - 4.0f) < 0.06f,
              "positive control: raw Metal lodBias -1 reads levels 3 and 1 from gradients and 4 for the explicit 5 (got %.2f %.2f %.2f)", v[0], v[1], v[2]);
    }

    samp_par sp_tri = {.minf = 5, .magf = 1, .ws = 1, .wt = 1, .lod_min = 0.0f, .lod_max = 16.0f, .aniso = 1};
    samp_par sp_tri_b = {.minf = 5, .magf = 1, .ws = 1, .wt = 1, .lod_min = 0.0f, .lod_max = 16.0f, .lod_bias = 0.5f, .aniso = 1};
    samp_par sp_near = {.minf = 4, .magf = 1, .ws = 1, .wt = 1, .lod_min = 0.0f, .lod_max = 16.0f, .aniso = 1};
    samp_par sp_nmip = {.minf = 3, .magf = 1, .ws = 1, .wt = 1, .lod_min = 0.0f, .lod_max = 16.0f, .aniso = 1};
    samp_par sp_magn = {.minf = 5, .magf = 0, .ws = 1, .wt = 1, .lod_min = 0.0f, .lod_max = 16.0f, .aniso = 1};
    mtl_reg_samp(401, &sp_tri);
    mtl_reg_samp(402, &sp_tri_b);
    mtl_reg_samp(403, &sp_near);
    mtl_reg_samp(404, &sp_nmip);
    mtl_reg_samp(405, &sp_magn);
    os_unfair_lock_lock(&g_rmu);
    id<MTLSamplerState> s401 = samp_by_id(401), s402 = samp_by_id(402), s403 = samp_by_id(403), s404 = samp_by_id(404), s405 = samp_by_id(405);
    os_unfair_lock_unlock(&g_rmu);
    CHECK(s401 != nil && s402 != nil && s403 != nil && s404 != nil && s405 != nil, "samplers created");

    float v[3];
    run_sample(pso, tex, s401, v);
    CHECK(fabsf(v[0] - (4.0f + add)) < 0.06f && fabsf(v[1] - (2.0f + add)) < 0.06f && fabsf(v[2] - (5.0f + add)) < 0.06f,
          "trilinear surface sampler reads levels %.1f and %.1f, and %.1f for the explicit 5 (got %.2f %.2f %.2f)", 4.0f + add, 2.0f + add, 5.0f + add, v[0], v[1], v[2]);
    run_sample(pso, tex, s402, v);
    CHECK(fabsf(v[0] - (4.5f + add)) < 0.06f && fabsf(v[1] - (2.5f + add)) < 0.06f,
          "the game's own bias 0.5 stays under the offset: levels %.1f and %.1f (got %.2f %.2f)", 4.5f + add, 2.5f + add, v[0], v[1]);
    run_sample(pso, tex, s403, v);
    CHECK(fabsf(v[0] - 4.0f) < 0.06f && fabsf(v[1] - 2.0f) < 0.06f && fabsf(v[2] - 5.0f) < 0.06f,
          "nearest minification keeps the game's levels 4, 2 and 5 (got %.2f %.2f %.2f)", v[0], v[1], v[2]);
    run_sample(pso, tex, s404, v);
    float nmip = add == 0.0f ? 5.0f : 4.0f;   // the explicit 5 plus -0.5 or -1, to the nearest level: 4 either way
    CHECK(fabsf(v[2] - nmip) < 0.06f, "nearest mip filter: the explicit 5 reads level %.0f (got %.2f)", nmip, v[2]);
    run_sample(pso, tex, s405, v);
    CHECK(fabsf(v[0] - 4.0f) < 0.06f && fabsf(v[1] - 2.0f) < 0.06f && fabsf(v[2] - 5.0f) < 0.06f,
          "nearest magnification keeps the game's levels 4, 2 and 5 (got %.2f %.2f %.2f)", v[0], v[1], v[2]);

    printf("t_lodbias_replay (DM_NVN_LODBIAS=%s): %d checks, %d failed\n", getenv("DM_NVN_LODBIAS") ?: "unset", checks, failed);
    return failed != 0;
} }
