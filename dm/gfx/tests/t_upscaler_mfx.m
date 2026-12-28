// A game's upscaler drawn by MetalFX (DM_UPSCALER=metalfx; nvn_mtl.m up_mfx_encode): one of the game's upscaler shaders reading a 960x540 texture and writing a
// 1920x1080 image is replaced by the spatial scaler, which fills the whole image with the texture's colour; equal sizes, another shader, and DM_UPSCALER unset
// (the last run) leave the dispatch to the shader. Runs under any profile: the named shader is the profile's first upscaler (DM_GAME_UPSCALER_KEYS), and a profile with
// none swaps no shader; the MetalFX draw itself (up_mfx_encode) does not look at the key. The colour (up_mfx_color) comes from synthetic code holding the curves' constants: a variant with sRGB input
// comes out decoded to linear, one whose code squares its result keeping the sign (square-rooted input) comes out squared, through the scaler's own input even where the game's texture could
// go straight, an HMMA network with no curve keeps its display encoding when input or output is UNORM (Star Fox RGBA16F→RGBA8_SRGB, Xenoblade DE RGBA8Unorm→RGBA8Unorm), and float→float,
// non-HMMA helpers, multi-texture shaders and other shapes are left to their shader. The scaler comes after the work before it and the next draw pass after the scaler
// (mfx_order): a slow pass that ends with no barrier writes the input just before each dispatch, and a draw pass copies the image just after it (the Makefile's
// DM_NVN_BARRIER=game run makes that pass skip its consumer barrier unless the scaler cleared the relaxed end)
#include "../nvn/nvn_mtl.m"
#include "t_mfx_passes.h"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)
static tex_t texture(uint64_t serial, unsigned w, unsigned h, int format) {
    tex_t t = {.magic = MAGIC('T','E','X',0), .serial = serial, .off = serial << 24};
    t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = format, .width = w, .height = h, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&t.d, &t.L); return t;
}
static void fill(id<MTLTexture> t, MTLClearColor c) {
    id<MTLCommandBuffer> cb = q_cb(); MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor renderPassDescriptor];
    rp.colorAttachments[0].texture = t; rp.colorAttachments[0].loadAction = MTLLoadActionClear; rp.colorAttachments[0].storeAction = MTLStoreActionStore; rp.colorAttachments[0].clearColor = c;
    [[cb renderCommandEncoderWithDescriptor:rp] endEncoding]; [cb commit]; [cb waitUntilCompleted];
}
static int matches(id<MTLTexture> t, const float inside[4], MTLRegion region, const float outside[4]) {   // allow HDR scaler rounding on each channel
    NSUInteger n = t.width * t.height; id<MTLBuffer> b = [g_dev newBufferWithLength:n * 8 options:MTLResourceStorageModeShared];
    if (!b) { fprintf(stderr, "readback buffer did not allocate\n"); return 0; }
    id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> e = [cb blitCommandEncoder];
    [e copyFromTexture:t sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(t.width, t.height, 1) toBuffer:b destinationOffset:0 destinationBytesPerRow:t.width * 8 destinationBytesPerImage:n * 8];
    [e endEncoding]; [cb commit]; [cb waitUntilCompleted];
    const __fp16 *p = b.contents;
    for (NSUInteger i = 0; i < n; i++) {
        NSUInteger x = i % t.width, y = i / t.width;
        const float *want = x >= region.origin.x && x < region.origin.x + region.size.width &&
                            y >= region.origin.y && y < region.origin.y + region.size.height ? inside : outside;
        for (int c = 0; c < 4; c++) if (!(fabsf((float)p[4*i+c] - want[c]) <= fmaxf(0.01f, 0.03f * fabsf(want[c])))) {
            fprintf(stderr, "texel %lu,%lu channel %d: %g, expected %g\n", (unsigned long)x, (unsigned long)y, c, (float)p[4*i+c], want[c]);
            return 0;
        }
    }
    return 1;
}
// Every texel of an R11G11B10F texture holds rgb (HDR scaler rounding on each channel), and their mean is within 1.5 % (or 0.005): MetalFX's own R11G11B10F writes come out about 3 % low
static float r11_unpack(uint32_t v, int mb) { uint32_t e = v >> mb, m = v & ((1u << mb) - 1); return e ? ldexpf(1 + m / (float)(1u << mb), (int)e - 15) : ldexpf(m / (float)(1u << mb), -14); }
static int matches_r11(id<MTLTexture> t, const float rgb[3]) {
    NSUInteger n = t.width * t.height; id<MTLBuffer> b = [g_dev newBufferWithLength:n * 4 options:MTLResourceStorageModeShared];
    if (!b) { fprintf(stderr, "readback buffer did not allocate\n"); return 0; }
    id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> e = [cb blitCommandEncoder];
    [e copyFromTexture:t sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(t.width, t.height, 1) toBuffer:b destinationOffset:0 destinationBytesPerRow:t.width * 4 destinationBytesPerImage:n * 4];
    [e endEncoding]; [cb commit]; [cb waitUntilCompleted];
    const uint32_t *p = b.contents; double sum[3] = {0};
    for (NSUInteger i = 0; i < n; i++) {
        float c[3] = {r11_unpack(p[i] & 0x7ff, 6), r11_unpack(p[i] >> 11 & 0x7ff, 6), r11_unpack(p[i] >> 22, 5)};
        for (int k = 0; k < 3; k++) sum[k] += c[k];
        for (int k = 0; k < 3; k++) if (!(fabsf(c[k] - rgb[k]) <= fmaxf(0.01f, 0.03f * fabsf(rgb[k])))) {
            fprintf(stderr, "texel %lu,%lu channel %d: %g, expected %g\n", (unsigned long)(i % t.width), (unsigned long)(i / t.width), k, c[k], rgb[k]);
            return 0;
        }
    }
    for (int k = 0; k < 3; k++) if (!(fabs(sum[k] / n - rgb[k]) <= fmax(0.005, 0.015 * fabs(rgb[k])))) { fprintf(stderr, "channel %d: mean %g, expected %g\n", k, sum[k] / n, rgb[k]); return 0; }
    return 1;
}
// Raw stored 8-bit RGBA bytes of an RGBA8Unorm or RGBA8Unorm_sRGB texture (blit reads raw bytes without sRGB conversion)
static int matches_u8(id<MTLTexture> t, const float inside[4], MTLRegion region, const float outside[4]) {
    NSUInteger n = t.width * t.height; id<MTLBuffer> b = [g_dev newBufferWithLength:n * 4 options:MTLResourceStorageModeShared];
    if (!b) { fprintf(stderr, "readback buffer did not allocate\n"); return 0; }
    id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> e = [cb blitCommandEncoder];
    [e copyFromTexture:t sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(t.width, t.height, 1) toBuffer:b destinationOffset:0 destinationBytesPerRow:t.width * 4 destinationBytesPerImage:n * 4];
    [e endEncoding]; [cb commit]; [cb waitUntilCompleted];
    const uint8_t *p = b.contents;
    for (NSUInteger i = 0; i < n; i++) {
        NSUInteger x = i % t.width, y = i / t.width;
        const float *want = x >= region.origin.x && x < region.origin.x + region.size.width &&
                            y >= region.origin.y && y < region.origin.y + region.size.height ? inside : outside;
        for (int c = 0; c < 4; c++) if (!(fabsf(p[4 * i + c] / 255.0f - want[c]) <= 0.02f)) {
            fprintf(stderr, "u8 texel %lu,%lu channel %d: %g (byte %u), expected %g\n", (unsigned long)x, (unsigned long)y, c, p[4 * i + c] / 255.0f, p[4 * i + c], want[c]);
            return 0;
        }
    }
    return 1;
}
// Compare MetalFX output against a Metal 3 spatial scaler made for exactly r[2]xr[3] on that rectangle alone (px holds a TW x TH RGBA16F pattern)
static int matches_mfx_ref(id<MTLTexture> actual, const __fp16 *px, int tw, const uint32_t r[4], NSUInteger ow, NSUInteger oh) {
    MTLFXSpatialScalerDescriptor *d = [MTLFXSpatialScalerDescriptor new];
    d.colorTextureFormat = d.outputTextureFormat = MTLPixelFormatRGBA16Float; d.colorProcessingMode = MTLFXSpatialScalerColorProcessingModeHDR;
    d.inputWidth = r[2]; d.inputHeight = r[3]; d.outputWidth = ow; d.outputHeight = oh;
    id<MTLFXSpatialScaler> ref = [d newSpatialScalerWithDevice:g_dev];
    if (!ref) return 0;
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA16Float width:r[2] height:r[3] mipmapped:NO];
    td.storageMode = MTLStorageModeShared; td.usage = ref.colorTextureUsage; id<MTLTexture> rin = [g_dev newTextureWithDescriptor:td];
    [rin replaceRegion:MTLRegionMake2D(0, 0, r[2], r[3]) mipmapLevel:0 withBytes:px + ((size_t)r[1] * tw + r[0]) * 4 bytesPerRow:(NSUInteger)tw * 8];
    td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA16Float width:ow height:oh mipmapped:NO];
    td.storageMode = MTLStorageModePrivate; td.usage = ref.outputTextureUsage; id<MTLTexture> rout = [g_dev newTextureWithDescriptor:td];
    NSUInteger n = ow * oh;
    id<MTLBuffer> got = [g_dev newBufferWithLength:n * 8 options:MTLResourceStorageModeShared], want = [g_dev newBufferWithLength:n * 8 options:MTLResourceStorageModeShared];
    id<MTLCommandBuffer> cb = q_cb();
    if (!actual || !rin || !rout || !got || !want || !cb) return 0;
    ref.colorTexture = rin; ref.outputTexture = rout; ref.inputContentWidth = r[2]; ref.inputContentHeight = r[3]; [ref encodeToCommandBuffer:cb];
    id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
    [b copyFromTexture:actual sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(ow, oh, 1) toBuffer:got destinationOffset:0 destinationBytesPerRow:ow * 8 destinationBytesPerImage:n * 8];
    [b copyFromTexture:rout sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(ow, oh, 1) toBuffer:want destinationOffset:0 destinationBytesPerRow:ow * 8 destinationBytesPerImage:n * 8];
    [b endEncoding]; [cb commit]; [cb waitUntilCompleted];
    const __fp16 *g = got.contents, *w = want.contents; long off = 0; float worst = 0;
    for (NSUInteger i = 0; i < n * 4; i++) { float dd = fabsf((float)g[i] - (float)w[i]); if (!(dd <= fmaxf(1.0f / 1024, fabsf((float)w[i]) / 1024))) off++; if (!(dd <= worst)) worst = dd; }
    if (off) { fprintf(stderr, "rectangle %ux%u at %u,%u → %lux%lu: %ld channels off, up to %g\n", r[2], r[3], r[0], r[1], (unsigned long)ow, (unsigned long)oh, off, worst); return 0; }
    return 1;
}
// Code holding each constant 12 times, among others: the shape of a real variant's curves
static int color_of(const float *f32, int n32, const float *f16, int n16) {
    uint8_t code[4096]; size_t o = 0;
    for (int i = 0; i < (int)sizeof code; i++) code[i] = (uint8_t)(i * 37 + 11);
    for (int r = 0; r < 12; r++) {
        for (int i = 0; i < n32; i++) { memcpy(code + o, &f32[i], 4); o += 16; }
        for (int i = 0; i < n16; i++) { __fp16 h = f16[i]; memcpy(code + o, &h, 2); o += 16; }
    }
    return up_mfx_color(code, sizeof code);
}
// Code whose 16-byte instructions are zero but for n FMUL (0x220) or HMUL2 (0x232) of a register by itself, |x| on the sides asked (abs_a: Ra, bit 73; abs_b: Rb, bit 62), at index 8 + 3 * i;
// reg 0xff is RZ; hswz: HMUL2's B lanes (bits 60..61), A's left at 0. Then the extra instructions, from index 1, and each f32 constant of f32[] 12 times from the end
static int color_of_squares(unsigned op, int abs_a, int abs_b, int n, unsigned reg, unsigned hswz, const uint64_t (*extra)[2], int nextra, const float *f32, int n32) {
    uint8_t code[8192] = {0};
    for (int i = 0; i < n; i++) {
        unsigned r = reg == 0xff ? 0xff : (unsigned)(reg + i);
        uint64_t lo = op | (uint64_t)r << 24 | (uint64_t)r << 32 | (uint64_t)abs_b << 62 | (uint64_t)hswz << 60, hi = (uint64_t)abs_a << 9;
        memcpy(code + 16 * (8 + 3 * i), &lo, 8); memcpy(code + 16 * (8 + 3 * i) + 8, &hi, 8);
    }
    for (int i = 0; i < nextra; i++) { memcpy(code + 16 * (1 + i), &extra[i][0], 8); memcpy(code + 16 * (1 + i) + 8, &extra[i][1], 8); }
    for (int r = 0, o = (int)sizeof code - 16; r < 12; r++) for (int i = 0; i < n32; i++, o -= 16) memcpy(code + o, &f32[i], 4);
    return up_mfx_color(code, sizeof code);
}
static NvShader *upscaler(const char *key) {
    NvShader *s = [NvShader new]; snprintf(s->key, sizeof s->key, "%s", key); s->up_color = UP_COLOR_LINEAR;
    s->rf.nb = 2; s->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT, .reg = 0};
    s->rf.b[1] = (nvn_rbind){.kind = NVN_RB_IMG, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT, .reg = 1, .rw = 1};
    return s;
}
// Exercise the production cache with stand-ins and a manually advanced fence.
static int check_eviction(void) {
    __weak id old_scaler, old_in, old_out, old_view;
    @autoreleasepool {
        g_fence = 41;
        for (int i = 0; i < UP_MFX_SCALERS; i++) {
            up_mfx_scaler *entry = &g_up_mfx[i];
            entry->key[0] = 100 + i;
            entry->used = ++g_up_mfx_use;
        }
        g_up_mfx[0].refused = 1;
        CHECK(!up_mfx_scaler_for(100, 0, 0, 0, 0, 0, 0), "cached refusal is respected");
        CHECK(g_up_mfx[0].used == g_up_mfx_use && g_up_mfx[0].used > g_up_mfx[UP_MFX_SCALERS - 1].used,
              "a cached refusal refreshes recency");
        up_mfx_scaler *victim = &g_up_mfx[1];
        victim->sc = (id<MTL4FXSpatialScaler>)[NSObject new];
        victim->in = (id<MTLTexture>)[NSObject new];
        victim->out = (id<MTLTexture>)[NSObject new];
        victim->read = (id<MTLTexture>)[NSObject new];
        old_scaler = (NSObject *)victim->sc;
        old_in = (NSObject *)victim->in;
        old_out = (NSObject *)victim->out;
        old_view = (NSObject *)victim->read;
        CHECK(!up_mfx_scaler_for(200, 0, 0, 0, 0, 0, 0), "a failed allocation is recorded");
        CHECK(victim->key[0] == 200 && g_up_mfx[0].key[0] == 100, "the least recently used entry is evicted");
        CHECK(!victim->sc && !victim->in && !victim->out && !victim->read, "the replaced cache entry drops its references");
        CHECK(g_deferred.count == 4, "the scaler, textures and distinct view are all deferred");
        for (NvDeferredRelease *item in g_deferred) {
            CHECK(item->fence == 42, "the object survives until the next submitted fence");
            CHECK(item->keep_resident == (item->object == old_view), "only the view drops without retiring residency");
        }
        g_done = 41;
        defer_drain();
        CHECK(old_scaler && old_in && old_out && old_view, "no release before the completion fence");
    }
    g_done = 42;
    @autoreleasepool { defer_drain(); }
    CHECK(!old_scaler && !old_in && !old_out && !old_view, "all retired references are released after completion");
    printf("MetalFX eviction: %d checks, %d failed\n", checks, failed);
    return !!failed;
}


int main(int argc, char **argv) { @autoreleasepool {
    if (argc == 2 && !strcmp(argv[1], "--check-eviction")) return check_eviction();
    mtl_init();
    const float enc[2] = {0.0031308f, 1 / 2.4f}, dec[2] = {0.04045f, 2.4f}, both[4] = {0.0031308f, 1 / 2.4f, 0.04045f, 2.4f}, dec16[3] = {0.040435791015625f, 2.3984375f, 0.07745361328125f}, enc16[1] = {0.41650390625f};
    float once[1] = {2.4f}; uint8_t rare[256] = {0}; memcpy(rare, once, 4);
    CHECK(color_of(both, 4, NULL, 0) == UP_COLOR_LINEAR, "an encode and a decode in floats: linear input and output (Bananza)");
    CHECK(color_of(NULL, 0, dec16, 3) == UP_COLOR_SRGB, "only a decode, in half floats: sRGB input, linear output (Splatoon Raiders)");
    CHECK(color_of(enc, 2, NULL, 0) == UP_COLOR_KEEP, "an encode with no decode: the output stays encoded, the shader runs");
    CHECK(color_of(NULL, 0, NULL, 0) == UP_COLOR_KEEP, "no curve: the output stays encoded, the shader runs");
    CHECK(color_of(dec, 2, NULL, 0) == UP_COLOR_KEEP, "a shape no pack has shown (a decode in floats, no encode): the shader runs");
    CHECK(color_of(NULL, 0, (const float[4]){0.040435791015625f, 2.3984375f, 0.07745361328125f, enc16[0]}, 4) == UP_COLOR_KEEP, "a half float encode must not read as encoded input: the shader runs");
    CHECK(up_mfx_color(rare, sizeof rare) == UP_COLOR_KEEP, "a constant used once is chance, not a curve");
    // Square-rooted input, linear output (Ocarina of Time's agl_ndsr_vr.pck FMUL, agl_ndsr_vr_light.pck HMUL2): x * |x| from 8 times, no power, no constant of a curve
    const uint64_t ex2[1][2] = {{0x308, 2ull << 10}}, lg2[1][2] = {{0x308, 3ull << 10}}, rsq[1][2] = {{0x308, 5ull << 10}}, sqrt_[1][2] = {{0x308, 8ull << 10}}, rcp[1][2] = {{0x308, 4ull << 10}};
    const uint64_t hmma[1][2] = {{0x23c, 0}}, hmma_rcp[2][2] = {{0x23c, 0}, {0x308, 4ull << 10}}, hmma_sqrt[2][2] = {{0x23c, 0}, {0x308, 8ull << 10}};
    const uint64_t hmma_rsq[2][2] = {{0x23c, 0}, {0x308, 5ull << 10}}, hmma_ex2[2][2] = {{0x23c, 0}, {0x308, 2ull << 10}}, hmma_lg2[2][2] = {{0x23c, 0}, {0x308, 3ull << 10}};
    const float k1292[1] = {12.92f};
    CHECK(color_of_squares(0x220, 0, 1, 8, 10, 0, NULL, 0, NULL, 0) == UP_COLOR_ROOT, "FMUL x, |x| 8 times: square-rooted input, linear output");
    CHECK(color_of_squares(0x232, 1, 0, 32, 10, 0, NULL, 0, NULL, 0) == UP_COLOR_ROOT, "HMUL2 |x|, x on the same lanes: square-rooted input, linear output");
    CHECK(color_of_squares(0x220, 0, 1, 8, 10, 0, rcp, 1, NULL, 0) == UP_COLOR_ROOT, "a MUFU that is no power (RCP) beside the squares does not count");
    CHECK(color_of_squares(0x220, 0, 0, 8, 10, 0, NULL, 0, NULL, 0) == UP_COLOR_KEEP, "x * x keeps no sign: not the square-rooted shape, the shader runs");
    CHECK(color_of_squares(0x220, 1, 1, 8, 10, 0, NULL, 0, NULL, 0) == UP_COLOR_KEEP, "|x| * |x| keeps no sign: the shader runs");
    CHECK(color_of_squares(0x220, 0, 1, 7, 10, 0, NULL, 0, NULL, 0) == UP_COLOR_KEEP, "7 squares are chance: the shader runs");
    CHECK(color_of_squares(0x220, 0, 1, 8, 0xff, 0, NULL, 0, NULL, 0) == UP_COLOR_KEEP, "RZ * |RZ| is no square: the shader runs");
    CHECK(color_of_squares(0x232, 0, 1, 8, 10, 1, NULL, 0, NULL, 0) == UP_COLOR_KEEP, "HMUL2 of a register's two different lanes is no square: the shader runs");
    CHECK(color_of_squares(0x220, 0, 1, 8, 10, 0, ex2, 1, NULL, 0) == UP_COLOR_KEEP && color_of_squares(0x220, 0, 1, 8, 10, 0, lg2, 1, NULL, 0) == UP_COLOR_KEEP,
          "squares beside a power (MUFU.EX2 / LG2): a curve may follow them, the shader runs");
    CHECK(color_of_squares(0x220, 0, 1, 8, 10, 0, NULL, 0, k1292, 1) == UP_COLOR_KEEP, "squares beside a curve's constant alone (12.92 in floats): the shader runs");
    CHECK(color_of_squares(0x220, 0, 1, 8, 10, 0, ex2, 1, enc, 2) == UP_COLOR_KEEP, "squares, then an encode (Ocarina of Time's 12 encoding variants): the output stays encoded, the shader runs");
    CHECK(color_of_squares(0x220, 0, 0, 0, 10, 0, sqrt_, 1, NULL, 0) == UP_COLOR_KEEP, "no curve and no square (a pre-pass that square-roots): nothing says its colour, the shader runs");
    // Same display encoding in and out (Star Fox's ddc729bcdb4c8df9, Xenoblade DE's f809de4b7aab2c96): HMMA network with no curve, no power/sqrt/rsq, no self-multiply
    CHECK(color_of_squares(0x220, 0, 0, 0, 10, 0, hmma, 1, NULL, 0) == UP_COLOR_SAME, "HMMA network with no curve, power, sqrt or square: same encoding in and out");
    CHECK(color_of_squares(0x220, 0, 0, 0, 10, 0, hmma_rcp, 2, NULL, 0) == UP_COLOR_SAME, "HMMA network with MUFU.RCP only: still same encoding in and out");
    CHECK(color_of_squares(0x220, 0, 0, 0, 10, 0, rcp, 1, NULL, 0) == UP_COLOR_KEEP, "no HMMA with MUFU.RCP only (Ocarina VR pre-pass d17eefaff4f0bc23): kept");
    CHECK(color_of_squares(0x220, 0, 0, 0, 10, 0, NULL, 0, NULL, 0) == UP_COLOR_KEEP, "no HMMA and no curve (NDVE movie helper c2fc2ddd604c25e7): kept");
    CHECK(color_of_squares(0x220, 0, 0, 0, 10, 0, hmma_sqrt, 2, NULL, 0) == UP_COLOR_KEEP && color_of_squares(0x220, 0, 0, 0, 10, 0, hmma_rsq, 2, NULL, 0) == UP_COLOR_KEEP &&
          color_of_squares(0x220, 0, 0, 0, 10, 0, hmma_ex2, 2, NULL, 0) == UP_COLOR_KEEP && color_of_squares(0x220, 0, 0, 0, 10, 0, hmma_lg2, 2, NULL, 0) == UP_COLOR_KEEP &&
          color_of_squares(0x220, 0, 0, 0, 10, 0, rsq, 1, NULL, 0) == UP_COLOR_KEEP, "HMMA network with MUFU SQRT/RSQ/EX2/LG2: not plain, kept");
    CHECK(color_of_squares(0x220, 0, 0, 1, 10, 0, hmma, 1, NULL, 0) == UP_COLOR_KEEP && color_of_squares(0x232, 0, 0, 1, 10, 0, hmma, 1, NULL, 0) == UP_COLOR_KEEP,
          "HMMA network with a single FMUL/HMUL2 self-multiply: not plain, kept");
    CHECK(color_of_squares(0x220, 0, 0, 0, 10, 0, hmma, 1, k1292, 1) == UP_COLOR_KEEP, "HMMA network with an f32 curve constant: not plain, kept");
    { uint8_t h1[256] = {0}; uint64_t hl = 0x23c; memcpy(h1, &hl, 8); float c1 = 2.4f; memcpy(h1 + 32, &c1, 4);
      CHECK(up_mfx_color(h1, sizeof h1) == UP_COLOR_KEEP, "HMMA network with a single f32 curve constant: kept");
      uint8_t h2[256] = {0}; memcpy(h2, &hl, 8); __fp16 ch = 0.040435791015625f; memcpy(h2 + 32, &ch, 2);
      CHECK(up_mfx_color(h2, sizeof h2) == UP_COLOR_SAME, "HMMA network with one chance f16 2-byte match (Fast Fusion / Xenoblade): still same encoding");
      uint8_t h3[512] = {0}; memcpy(h3, &hl, 8); __fp16 ch2 = 2.3984375f; for (int i = 0; i < 8; i++) memcpy(h3 + 32 + 16 * i, &ch2, 2);
      CHECK(up_mfx_color(h3, sizeof h3) == UP_COLOR_KEEP, "HMMA network with 8 hits of one f16 curve constant: partial curve, kept"); }
    { NvShader *two_tex = upscaler("4f41ccf24f163e0d_b"); two_tex->rf.nb = 3;
      two_tex->rf.b[2] = (nvn_rbind){.kind = NVN_RB_TEX, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT, .reg = 3};
      CHECK(!up_mfx_1tex_1img(two_tex, NULL, NULL), "a 2-texture shader (NDVE resampler 4f41ccf24f163e0d) fails the 1-texture 1-image check"); }
    { NSMutableSet<NSString *> *saved = g_up_keys;
      g_up_keys = nil;
      CHECK(up_mfx_key_count() == DM_GAME_UPSCALER_N, "up_mfx_key_count matches DM_GAME_UPSCALER_N without runtime shader map");
      g_up_keys = [NSMutableSet setWithObjects:@"aaaaaaaaaaaaaaaa", @"bbbbbbbbbbbbbbbb", nil];
      if (DM_GAME_UPSCALER_N) [g_up_keys addObject:[[NSString alloc] initWithBytes:DM_GAME_UPSCALER_KEYS length:16 encoding:NSUTF8StringEncoding]];
      CHECK(up_mfx_key_count() == DM_GAME_UPSCALER_N + 2, "up_mfx_key_count counts the union of compile-time and runtime shader-map keys");
      g_up_keys = saved; }
    const char *up = getenv("DM_UPSCALER"); int on = up && !strcmp(up, "metalfx");
    tex_t in = texture(77, 960, 540, NVN_FORMAT_RGBA16F), out = texture(78, 1920, 1080, NVN_FORMAT_RGBA16F), same = texture(79, 960, 540, NVN_FORMAT_RGBA16F);
    out.d.flags |= NVN_TEXTURE_FLAGS_IMAGE; same.d.flags |= NVN_TEXTURE_FLAGS_IMAGE;
    mtl_tex_init(&in); mtl_tex_init(&out); mtl_tex_init(&same);
    mtl_reg_tex(701, &in, NULL); mtl_reg_image(702, &out, NULL); mtl_reg_image(703, &same, NULL);
    const float colour[4] = {0.5f, 0.25f, 0.75f, 1.0f}, black[4] = {0, 0, 0, 1};
    fill(tex_mtl(&in), MTLClearColorMake(colour[0], colour[1], colour[2], colour[3])); fill(tex_mtl(&out), MTLClearColorMake(0, 0, 0, 1));
    char key[24] = "7629d857a0a93833_b"; if (DM_GAME_UPSCALER_N) snprintf(key, sizeof key, "%.16s_b", DM_GAME_UPSCALER_KEYS);   // the profile's first upscaler, else Bananza's (not named here)
    NvShader *named = upscaler(key), *other = upscaler("0123456789abcdef_b");
    CHECK(up_mfx_wanted(named) == (on && DM_GAME_UPSCALER_N), "a shader the profile names is swapped exactly when DM_UPSCALER=metalfx (none in a profile without upscalers)");
    CHECK(!up_mfx_wanted(other), "a shader the profile does not name is never swapped");
    memset(&S, 0, sizeof S); S.tex[5][0] = 701; S.img[5][1] = 702;
    { const uint32_t rects[8] = {0, 0, 959, 539, 0, 0, 1919, 1079}; memcpy(S.push[1], rects, sizeof rects); }   // c[24]: input and output rectangles (origin, inclusive last texel)
    mtl_sub_begin(); int drawn = on && up_mfx_encode(named);
    CHECK(drawn == on, "the named shader's dispatch is drawn by MetalFX");
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the submission completes");
    os_unfair_lock_lock(&g_rmu); id<MTLTexture> written = tex_by_id(702); os_unfair_lock_unlock(&g_rmu);
    CHECK(matches(written, on ? colour : black, MTLRegionMake2D(0, 0, 1920, 1080), black), on ? "MetalFX filled the whole 1920x1080 image with the texture's colour" : "without the switch the image is untouched");
    // COPY_T2T_EDGE with a partial render area (renderTargetWidth/Height < texture size, MTLLoadActionDontCare): runs under MTL_DEBUG_LAYER=1 too
    {
        tex_t esrc = texture(95, 64, 32, NVN_FORMAT_RGBA16F), edst = texture(96, 64, 32, NVN_FORMAT_RGBA16F);
        mtl_tex_init(&esrc); mtl_tex_init(&edst);
        id<MTLBuffer> pat = [g_dev newBufferWithLength:64 * 32 * 8 options:MTLResourceStorageModeShared];
        __fp16 *px = pat.contents;
        for (int y = 0; y < 32; y++) for (int x = 0; x < 64; x++) {
            px[(y * 64 + x) * 4 + 0] = (__fp16)(x / 64.0f); px[(y * 64 + x) * 4 + 1] = (__fp16)(y / 32.0f);
            px[(y * 64 + x) * 4 + 2] = (__fp16)0.5f; px[(y * 64 + x) * 4 + 3] = (__fp16)1.0f;
        }
        id<MTLTexture> st = tex_mtl(&esrc), dt = tex_mtl(&edst);
        { id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
          [b copyFromBuffer:pat sourceOffset:0 sourceBytesPerRow:64 * 8 sourceBytesPerImage:0 sourceSize:MTLSizeMake(64, 32, 1) toTexture:st destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)];
          [b endEncoding]; [cb commit]; [cb waitUntilCompleted]; }
        NVNcopyRegion sr = {3, 2, 0, 17, 11, 1}, dr = {0, 0, 0, 19, 13, 1};
        mtl_sub_begin();
        CHECK(copy_t2t_draw(st, dt, 0, 0, 0, 0, &sr, &dr, 0, COPY_T2T_EDGE), "COPY_T2T_EDGE copies a subrectangle with a 2-texel repeated edge band");
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "COPY_T2T_EDGE submission completes cleanly");
        id<MTLBuffer> rb = [g_dev newBufferWithLength:64 * 32 * 8 options:MTLResourceStorageModeShared];
        { id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
          [b copyFromTexture:dt sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(64, 32, 1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:64 * 8 destinationBytesPerImage:64 * 32 * 8];
          [b endEncoding]; [cb commit]; [cb waitUntilCompleted]; }
        const __fp16 *g = rb.contents; int edge_ok = 1;
        for (int y = 0; y < 13 && edge_ok; y++) for (int x = 0; x < 19 && edge_ok; x++) {
            int sx = 3 + (x < 17 ? x : 16), sy = 2 + (y < 11 ? y : 10);
            for (int c = 0; c < 4; c++) if (g[(y * 64 + x) * 4 + c] != px[(sy * 64 + sx) * 4 + c]) edge_ok = 0;
        }
        CHECK(edge_ok, "COPY_T2T_EDGE repeats the last column and row across the 2-texel band");
    }
    if (on) {
        // Passes around the scaler (see the top): each round a new colour, the last one the texture's colour again for the checks below
        tex_t cp = texture(82, 1920, 1080, NVN_FORMAT_RGBA16F); mtl_tex_init(&cp);
        const float rc[2][4] = {{0.125f, 0.625f, 0.25f, 1.0f}, {colour[0], colour[1], colour[2], colour[3]}}; int drawn = 0, stale_in = 0, stale_out = 0;
        // Keep a long producer (over 10 billion dependent FMAs per draw).
        // The extended load can cause GPU recovery on a cold device.
        // Preserve all eight rounds and both full-image comparisons.
        const uint32_t steps = getenv("DM_TEST_MFX_EXTENDED") ? 200000 : 20000;
        for (int round = 0; round < 8; round++) {
            mtl_sub_begin(); drawn += slow_draw(tex_mtl(&in), rc[round & 1], steps, 1); drawn += up_mfx_encode(named); drawn += copy_draw(written, tex_mtl(&cp));
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the submission with passes around the scaler completes");
            stale_in += !matches(written, rc[round & 1], MTLRegionMake2D(0, 0, 1920, 1080), black); stale_out += !matches(tex_mtl(&cp), rc[round & 1], MTLRegionMake2D(0, 0, 1920, 1080), black);
        }
        CHECK(drawn == 24, "the passes around the scaler are drawn and MetalFX draws each dispatch");
        CHECK(!stale_in, "the scaler reads the input the pass just before it wrote, in every round");
        CHECK(!stale_out, "the pass after the scaler reads its output, in every round");
        tex_t packed = texture(80, 976, 548, NVN_FORMAT_R11G11B10F);
        mtl_tex_init(&packed); mtl_reg_tex(704, &packed, NULL);
        const float hdr[4] = {2.0f, 0.5f, 0.25f, 1.0f};
        fill(tex_mtl(&packed), MTLClearColorMake(hdr[0], hdr[1], hdr[2], hdr[3]));
        fill(written, MTLClearColorMake(0, 0, 0, 1));
        const uint32_t crop[8] = {7, 3, 959, 539, 13, 9, 1899, 1059};
        memcpy(S.push[1], crop, sizeof crop);
        S.tex[5][0] = 704;
        mtl_sub_begin();
        CHECK(up_mfx_encode(named), "MetalFX takes the packed HDR subrectangle");
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the converted submission completes");
        CHECK(matches(written, hdr, MTLRegionMake2D(13, 9, 1900, 1060), black), "the HDR output fills only its destination rectangle");
        tex_t packed_out = texture(81, 1920, 1080, NVN_FORMAT_R11G11B10F);
        packed_out.d.flags |= NVN_TEXTURE_FLAGS_IMAGE; mtl_tex_init(&packed_out);
        view_t view = {.set_swizzle = 1, .swz = {MTLTextureSwizzleRed, MTLTextureSwizzleGreen, MTLTextureSwizzleBlue, MTLTextureSwizzleOne}};
        mtl_reg_image(705, &packed_out, &view);
        S.img[5][1] = 705;
        id<MTLTexture> backing = tex_mtl(&packed_out);
        uint64_t upgrades = g_pfv_upgrades;
        for (int frame = 0; frame < 32; frame++) {
            mtl_sub_begin();
            CHECK(up_mfx_encode(named), "MetalFX writes the image behind a swizzled sampled view");
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "packed output submission completes");
        }
        CHECK(tex_mtl(&packed_out) == backing && g_pfv_upgrades == upgrades, "repeated scales reuse the original image backing");
        // sRGB input and linear output (Splatoon Raiders): the same sizes as above, so a scaler of their own, and the image holds the colour decoded
        S.img[5][1] = 702; S.tex[5][0] = 701; { const uint32_t rects[8] = {0, 0, 959, 539, 0, 0, 1919, 1079}; memcpy(S.push[1], rects, sizeof rects); }
        named->up_color = UP_COLOR_SRGB;
        const float decoded[4] = {0.2140f, 0.0509f, 0.5225f, 1.0f};   // sRGB 0.5, 0.25, 0.75
        fill(written, MTLClearColorMake(0, 0, 0, 1)); mtl_sub_begin();
        CHECK(up_mfx_encode(named), "MetalFX takes sRGB-encoded input");
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the sRGB submission completes");
        CHECK(matches(written, decoded, MTLRegionMake2D(0, 0, 1920, 1080), black), "the sRGB input comes out decoded to linear");
        fill(tex_mtl(&packed), MTLClearColorMake(colour[0], colour[1], colour[2], colour[3])); fill(written, MTLClearColorMake(0, 0, 0, 1));
        { const uint32_t r[8] = {7, 3, 959, 539, 13, 9, 1899, 1059}; memcpy(S.push[1], r, sizeof r); } S.tex[5][0] = 704; mtl_sub_begin();
        CHECK(up_mfx_encode(named), "MetalFX takes a packed sRGB-encoded subrectangle");
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the packed sRGB submission completes");
        CHECK(matches(written, decoded, MTLRegionMake2D(13, 9, 1900, 1060), black), "the packed sRGB input comes out decoded, in its destination rectangle only");
        named->up_color = UP_COLOR_LINEAR;
        fill(tex_mtl(&in), MTLClearColorMake(colour[0], colour[1], colour[2], colour[3])); fill(written, MTLClearColorMake(0, 0, 0, 1));
        { const uint32_t rects[8] = {0, 0, 959, 539, 0, 0, 1919, 1079}; memcpy(S.push[1], rects, sizeof rects); } S.tex[5][0] = 701; mtl_sub_begin();
        CHECK(up_mfx_encode(named), "linear input after sRGB at the same sizes");
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the second linear submission completes");
        CHECK(matches(written, colour, MTLRegionMake2D(0, 0, 1920, 1080), black), "the same sizes in linear colour are not decoded: each colour has its own scaler");
        // The input the game's own texture in its own format when the rectangle is the whole texture, the output only in RGBA16F:
        // R11G11B10F into R11G11B10F, as Ocarina of Time's (the output drawn back, at full precision); into a whole RGBA16F image (both straight); into an offset rectangle (drawn back)
        tex_t r11 = texture(83, 960, 540, NVN_FORMAT_R11G11B10F), r11_out = texture(84, 1920, 1080, NVN_FORMAT_R11G11B10F);
        r11_out.d.flags |= NVN_TEXTURE_FLAGS_IMAGE; mtl_tex_init(&r11); mtl_tex_init(&r11_out);
        mtl_reg_tex(706, &r11, NULL); mtl_reg_image(707, &r11_out, NULL);
        fill(tex_mtl(&r11), MTLClearColorMake(hdr[0], hdr[1], hdr[2], 1)); fill(tex_mtl(&r11_out), MTLClearColorMake(0, 0, 0, 1));
        { const uint32_t r[8] = {0, 0, 959, 539, 0, 0, 1919, 1079}; memcpy(S.push[1], r, sizeof r); } S.tex[5][0] = 706; S.img[5][1] = 707;
        uint64_t s_in = g_up_mfx_straight[0], s_out = g_up_mfx_straight[1]; mtl_sub_begin();
        CHECK(up_mfx_encode(named), "MetalFX takes R11G11B10F into R11G11B10F");
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the R11G11B10F submission completes");
        CHECK(g_up_mfx_straight[0] == s_in + 1 && g_up_mfx_straight[1] == s_out, "R11G11B10F whole textures: the input the game's own, the output drawn back");
        CHECK(matches_r11(tex_mtl(&r11_out), hdr), "the R11G11B10F image holds the HDR colour everywhere, not darkened");
        fill(written, MTLClearColorMake(0, 0, 0, 1)); S.img[5][1] = 702; s_in = g_up_mfx_straight[0]; s_out = g_up_mfx_straight[1]; mtl_sub_begin();
        CHECK(up_mfx_encode(named), "MetalFX takes R11G11B10F into RGBA16F");
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the mixed-format submission completes");
        CHECK(g_up_mfx_straight[0] == s_in + 1 && g_up_mfx_straight[1] == s_out + 1, "R11G11B10F into RGBA16F: both input and output are the game's own");
        CHECK(matches(written, hdr, MTLRegionMake2D(0, 0, 1920, 1080), black), "the RGBA16F image holds the HDR colour everywhere");
        fill(written, MTLClearColorMake(0, 0, 0, 1)); { const uint32_t r[8] = {0, 0, 959, 539, 13, 9, 1899, 1059}; memcpy(S.push[1], r, sizeof r); }
        s_in = g_up_mfx_straight[0]; s_out = g_up_mfx_straight[1]; mtl_sub_begin();
        CHECK(up_mfx_encode(named), "MetalFX takes R11G11B10F into an offset rectangle");
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the offset submission completes");
        CHECK(g_up_mfx_straight[0] == s_in + 1 && g_up_mfx_straight[1] == s_out, "an offset output rectangle is drawn back, the whole input still the game's own");
        CHECK(matches(written, hdr, MTLRegionMake2D(13, 9, 1900, 1060), black), "the offset output fills only its destination rectangle");
        { const uint32_t r[8] = {0, 0, 959, 539, 0, 0, 1919, 1079}; memcpy(S.push[1], r, sizeof r); } S.tex[5][0] = 701;
        // Square-rooted input (Ocarina of Time's networks): the input squared on its copy into the scaler's RGBA16F texture, never straight, even a whole R11G11B10F or RGBA16F texture
        // that linear input sends straight; MetalFX in HDR mode, so the image holds the square as the game's shader writes it: 1, 0.5, 0.25 → 1, 0.25, 0.0625 in R11G11B10F (squares
        // a 5-bit mantissa holds exactly: MetalFX's result a hair low drawn into blue's 5 bits drops a whole step, 0.5625 to 0.546875; and at 4.0 its HDR mode's own curve gives 3.875),
        // 0.5, 0.25, 0.75 → 0.25, 0.0625, 0.5625 in RGBA16F
        named->up_color = UP_COLOR_ROOT;
        const float squared[4] = {0.25f, 0.0625f, 0.5625f, 1.0f}, hdr_squared[3] = {1.0f, 0.25f, 0.0625f};
        fill(tex_mtl(&r11), MTLClearColorMake(1.0, 0.5, 0.25, 1)); fill(tex_mtl(&r11_out), MTLClearColorMake(0, 0, 0, 1));
        S.tex[5][0] = 706; S.img[5][1] = 707; s_in = g_up_mfx_straight[0]; s_out = g_up_mfx_straight[1]; mtl_sub_begin();
        CHECK(up_mfx_encode(named), "MetalFX takes square-rooted R11G11B10F input");
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the square-rooted R11G11B10F submission completes");
        CHECK(g_up_mfx_straight[0] == s_in && g_up_mfx_straight[1] == s_out, "a square-rooted whole R11G11B10F input goes through the squaring copy, its output drawn back");
        CHECK(matches_r11(tex_mtl(&r11_out), hdr_squared), "the square-rooted R11G11B10F input comes out squared into linear colour");
        fill(written, MTLClearColorMake(0, 0, 0, 1)); S.tex[5][0] = 701; S.img[5][1] = 702; s_in = g_up_mfx_straight[0]; s_out = g_up_mfx_straight[1]; mtl_sub_begin();
        CHECK(up_mfx_encode(named), "MetalFX takes square-rooted RGBA16F input");
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the square-rooted RGBA16F submission completes");
        if (getenv("DM_ASC_TEST_STABLE")) {
            CHECK(g_up_mfx_straight[1] == s_out, "stabilized mode resolves before the HUD");
            // Two adjacent frames, a gap, then a fresh pair. A constant
            // field must survive both history rotation and invalidation.
            id<MTLTexture> dep = nil;
            if (getenv("DM_ASC_TEST_TEMPORAL")) {
                dep=fg_tex(MTLPixelFormatDepth32Float,960,540,MTLTextureUsageShaderRead|MTLTextureUsageRenderTarget,@"test depth");
                CHECK(dep != nil, "test depth allocated");
                res_commit();
            }
            for (int f = 1; f <= 5; ++f) {
                if (f == 3) continue;
                mtl_set_frame(f);
                mtl_sub_begin();
                if (dep) {
                    MTL4RenderPassDescriptor *rp=[MTL4RenderPassDescriptor new];
                    rp.depthAttachment.texture=dep;
                    rp.depthAttachment.loadAction=MTLLoadActionClear;
                    rp.depthAttachment.clearDepth=.5;
                    rp.depthAttachment.storeAction=MTLStoreActionStore;
                    enc_r_end(enc_r_begin(rp));
                    fg_depth_note(rp);
                    float cam[96]={0};
                    for (int j=0;j<16;j++) cam[12+j]=(j%5==0);
                    cam[56]=.1f; cam[57]=25000; cam[62]=16.0f/9; cam[70]=1;
                    fg_cam_note(cam);
                    CHECK(FG.cam_frame==f && FG.depth_frame[0]==f,"observed camera and depth agree");
                    taa.stamp=now_ns();
                }
                CHECK(up_mfx_encode(named), "scene submitted");
                if (dep) CHECK(taa.ready && taa.params[16]==(f==2 || f==5), "camera history resets across frame gaps");
                CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "history submission completes");
                CHECK(matches(written, squared, MTLRegionMake2D(0, 0, 1920, 1080), black), "history preserves constant scene");
            }
            if (dep) {
                // A fixed camera, two rectangles moving in opposite directions.
                // Inspect actual GPU vectors, including static background and a depth cut.
                MTLTextureDescriptor *td=[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA16Float width:128 height:64 mipmapped:NO];
                td.usage=MTLTextureUsageShaderRead|MTLTextureUsageRenderTarget;
                td.storageMode=MTLStorageModeShared;
                id<MTLTexture> current=[g_dev newTextureWithDescriptor:td], old=[g_dev newTextureWithDescriptor:td], output=[g_dev newTextureWithDescriptor:td], next=[g_dev newTextureWithDescriptor:td];
                td.width=32; td.height=16;
                id<MTLTexture> field=[g_dev newTextureWithDescriptor:td];
                for (id<MTLTexture> tex in @[current,old,output,next,field]) res_add(tex);
                res_commit();
                asc_taa_state test={0};
                test.history[0]=next; test.history[1]=old; test.depth=dep; test.motion=field;
                for (int k=0;k<16;k++) test.params[k]=(k%5==0);
                test.params[16]=1;
                NVNcopyRegion region={0,0,0,128,64,1};
                float resolvedEdge=0;
                for (int cut=0;cut<2;cut++) {
                    for (int prev=0;prev<2;prev++) {
                        _Float16 pix[64][128][4];
                        for (int y=0;y<64;y++) for (int x=0;x<128;x++) {
                            int a=34-8*prev,b=86+8*prev;
                            float v=(y>=16 && y<48 && ((x>=a && x<a+20)||(x>=b && x<b+20))) ? .8f : .03f;
                            for (int i=0;i<3;i++) pix[y][x][i]=v;
                            pix[y][x][3]=prev && cut ? 3 : 1;
                        }
                        [(prev ? old : current) replaceRegion:MTLRegionMake2D(0,0,128,64) mipmapLevel:0 withBytes:pix bytesPerRow:128*8];
                    }
                    mtl_sub_begin();
                    CHECK(copy_t2t_mix(current,output,0,0,0,0,&region,&region,1,0,current,.25f,nil,3,&test),"synthetic motion pass");
                    CHECK(mtl_wait(mtl_sub_commit(),5000000000ull) && !mtl_last_commit_error(),"motion submission completes");
                    // At x=86 the old camera sample is background. Only the
                    // +8 vector can pull in the matching bright foreground.
                    _Float16 row[128][4];
                    [output getBytes:row bytesPerRow:128*8 fromRegion:MTLRegionMake2D(0,32,128,1) mipmapLevel:0];
                    if (!cut) resolvedEdge=row[86][0];
                    else { fprintf(stderr,"motion: foreground %.6f, rejected %.6f\n",resolvedEdge,(float)row[86][0]); CHECK(resolvedEdge>row[86][0]+.001f && resolvedEdge<=.801f,"valid foreground affects resolved output, depth cut drops it"); }
                    _Float16 vec[16][32][4];
                    [field getBytes:vec bytesPerRow:32*8 fromRegion:MTLRegionMake2D(0,0,32,16) mipmapLevel:0];
                    CHECK(vec[8][2][2]==0,"stationary background needs no correction");
                    if (!cut) {
                        CHECK(vec[8][8][0]==-8 && vec[8][8][2]>.5,"right-moving edge points back left");
                        CHECK(vec[8][21][0]==8 && vec[8][21][2]>.5,"left-moving edge points back right");
                    } else CHECK(vec[8][8][2]==0 && vec[8][21][2]==0,"unrelated depth rejects old edges");
                }
                // Hold a stair-stepped line still, then remove camera history.
                // Both paths must give the same edge without washing out the flats.
                _Float16 line[64][128][4], reference[128][4];
                for (int y=0;y<64;y++) for (int x=0;x<128;x++) {
                    float value=x>=48+y/2 ? .8f : .03f;
                    for (int c=0;c<3;c++) line[y][x][c]=value;
                    line[y][x][3]=1;
                }
                [current replaceRegion:MTLRegionMake2D(0,0,128,64) mipmapLevel:0 withBytes:line bytesPerRow:128*8];
                test.params[16]=0;
                for (int pass=0;pass<2;pass++) {
                    mtl_sub_begin();
                    CHECK(copy_t2t_mix(current,output,0,0,0,0,&region,&region,1,0,current,.5f,nil,3,pass?NULL:&test),"diagonal resolve");
                    CHECK(mtl_wait(mtl_sub_commit(),5000000000ull) && !mtl_last_commit_error(),"diagonal completes");
                    _Float16 row[128][4];
                    [output getBytes:row bytesPerRow:128*8 fromRegion:MTLRegionMake2D(0,32,128,1) mipmapLevel:0];
                    CHECK(row[32][0]<.031f && row[96][0]>.798f,"flat regions retain contrast");
                    CHECK(row[63][0]>.04f && row[63][0]<.38f && row[64][0]>.42f,"stair step receives bounded coverage");
                    if (!pass) memcpy(reference,row,sizeof row);
                    else {
                        float peak=0;
                        for (int x=0;x<128;x++) peak=fmaxf(peak,fabsf(row[x][0]-reference[x][0]));
                        CHECK(peak<.001f,"no focus jump when resolved without depth");
                    }
                }
                for (id<MTLTexture> tex in @[current,old,output,next,field]) defer_obj_release(tex);
            }
        } else {
            CHECK(g_up_mfx_straight[0] == s_in && g_up_mfx_straight[1] == s_out + 1, "a square-rooted whole RGBA16F input still goes through the squaring copy; the output straight");
        }
        CHECK(matches(written, squared, MTLRegionMake2D(0, 0, 1920, 1080), black), "the square-rooted RGBA16F input comes out squared into linear colour");
        // Same display encoding in and out (UP_COLOR_SAME): Star Fox's RGBA16F → RGBA8_SRGB image (viewed as RGBA8Unorm by img_binding), Xenoblade DE's RGBA8Unorm → RGBA8Unorm,
        // a cropped subrectangle, and rejection of float → float and sRGB-sampled input
        named->up_color = UP_COLOR_SAME;
        tex_t u8_in = texture(85, 960, 540, NVN_FORMAT_RGBA8), u8_out = texture(86, 1920, 1080, NVN_FORMAT_RGBA8);
        tex_t srgb_in = texture(87, 960, 540, NVN_FORMAT_RGBA8_SRGB), srgb_out = texture(88, 1920, 1080, NVN_FORMAT_RGBA8_SRGB);
        u8_out.d.flags |= NVN_TEXTURE_FLAGS_IMAGE; srgb_out.d.flags |= NVN_TEXTURE_FLAGS_IMAGE;
        mtl_tex_init(&u8_in); mtl_tex_init(&u8_out); mtl_tex_init(&srgb_in); mtl_tex_init(&srgb_out);
        mtl_reg_tex(708, &u8_in, NULL); mtl_reg_image(709, &u8_out, NULL); mtl_reg_tex(710, &srgb_in, NULL); mtl_reg_image(711, &srgb_out, NULL);
        fill(tex_mtl(&in), MTLClearColorMake(colour[0], colour[1], colour[2], colour[3]));
        fill(tex_mtl(&u8_in), MTLClearColorMake(colour[0], colour[1], colour[2], colour[3]));
        fill(tex_mtl(&srgb_in), MTLClearColorMake(colour[0], colour[1], colour[2], colour[3]));
        // Star Fox: RGBA16F holding sRGB-encoded [0, 1] → RGBA8_SRGB image (raw bytes kept, neither decoded nor double-encoded)
        fill(tex_mtl(&srgb_out), MTLClearColorMake(0, 0, 0, 1));
        { const uint32_t r[8] = {0, 0, 959, 539, 0, 0, 1919, 1079}; memcpy(S.push[1], r, sizeof r); } S.tex[5][0] = 701; S.img[5][1] = 711;
        mtl_sub_begin();
        CHECK(up_mfx_encode(named), "UP_COLOR_SAME takes RGBA16F → RGBA8_SRGB image (Star Fox)");
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the Star Fox RGBA16F → RGBA8_SRGB submission completes");
        CHECK(matches_u8(tex_mtl(&srgb_out), colour, MTLRegionMake2D(0, 0, 1920, 1080), black), "Star Fox's RGBA8_SRGB image keeps raw encoded bytes, neither decoded nor double-encoded");
        // Star Fox cropped subrectangle through scratch (mode 2 must not attach an sRGB view to scratch)
        fill(tex_mtl(&srgb_out), MTLClearColorMake(0, 0, 0, 1));
        { const uint32_t r[8] = {7, 3, 959, 539, 13, 9, 1899, 1059}; memcpy(S.push[1], r, sizeof r); } S.tex[5][0] = 704; S.img[5][1] = 711;
        fill(tex_mtl(&packed), MTLClearColorMake(colour[0], colour[1], colour[2], colour[3]));
        mtl_sub_begin();
        CHECK(up_mfx_encode(named), "UP_COLOR_SAME takes a cropped subrectangle into RGBA8_SRGB image");
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the cropped UP_COLOR_SAME submission completes");
        CHECK(matches_u8(tex_mtl(&srgb_out), colour, MTLRegionMake2D(13, 9, 1900, 1060), black), "cropped UP_COLOR_SAME keeps raw encoded bytes in its destination rectangle only");
        // Xenoblade DE: RGBA8Unorm → RGBA8Unorm (same encoding, straight when usages allow)
        fill(tex_mtl(&u8_out), MTLClearColorMake(0, 0, 0, 1));
        { const uint32_t r[8] = {0, 0, 959, 539, 0, 0, 1919, 1079}; memcpy(S.push[1], r, sizeof r); } S.tex[5][0] = 708; S.img[5][1] = 709;
        mtl_sub_begin();
        CHECK(up_mfx_encode(named), "UP_COLOR_SAME takes RGBA8Unorm → RGBA8Unorm (Xenoblade DE)");
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the Xenoblade DE RGBA8Unorm submission completes");
        CHECK(matches_u8(tex_mtl(&u8_out), colour, MTLRegionMake2D(0, 0, 1920, 1080), black), "RGBA8Unorm → RGBA8Unorm keeps its encoding unchanged");
        // Same sizes as UP_COLOR_SRGB (mode 1) with RGBA8Unorm → RGBA16F: mode 2 keeps encoding where mode 1 decoded it
        fill(written, MTLClearColorMake(0, 0, 0, 1)); S.tex[5][0] = 708; S.img[5][1] = 702; mtl_sub_begin();
        CHECK(up_mfx_encode(named), "UP_COLOR_SAME takes RGBA8Unorm → RGBA16F");
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the RGBA8Unorm → RGBA16F submission completes");
        CHECK(matches(written, colour, MTLRegionMake2D(0, 0, 1920, 1080), black), "RGBA8Unorm → RGBA16F keeps its encoding (mode 2 does not share mode 1's sRGB view)");
        // Unverified float → float and hardware-decoded sRGB input stay on the game's shader
        { uint64_t kept_same = g_up_mfx_kept;
          S.tex[5][0] = 701; S.img[5][1] = 702; mtl_sub_begin();
          CHECK(!up_mfx_encode(named) && g_up_mfx_kept == kept_same + 1, "UP_COLOR_SAME rejects float → float (RGBA16F → RGBA16F)");
          S.tex[5][0] = 710; S.img[5][1] = 709;
          CHECK(!up_mfx_encode(named) && g_up_mfx_kept == kept_same + 2, "UP_COLOR_SAME rejects sRGB-sampled input (RGBA8_SRGB → RGBA8Unorm)");
          mtl_wait(mtl_sub_commit(), 5000000000ull); }
        named->up_color = UP_COLOR_LINEAR;
        // Dynamic resolution (GitHub issue #1290): the game moves its input rectangle inside one 1920x1080 texture, at the origin or not. The scaler is made once for the box
        // MIN(in, orr) (1920x1080 here, no +2 padding; 1280x720 for a 1280x720 output), and each rectangle — including box - 2 and box - 1 edge boundaries — matches a Metal 3
        // scaler made for exactly its size. The texture holds a pattern changing from texel to texel everywhere so an unrepeated band past the rectangle shows at the right/bottom.
        {
            enum { TW = 1920, TH = 1080 };
            tex_t dyn = texture(89, TW, TH, NVN_FORMAT_RGBA16F); dyn.d.flags |= NVN_TEXTURE_FLAGS_IMAGE; mtl_tex_init(&dyn); mtl_reg_tex(712, &dyn, NULL);
            id<MTLBuffer> pat = [g_dev newBufferWithLength:(NSUInteger)TW * TH * 8 options:MTLResourceStorageModeShared];
            __fp16 *px = pat.contents;
            for (int y = 0; y < TH; y++) for (int x = 0; x < TW; x++) for (int c = 0; c < 4; c++)
                px[((size_t)y * TW + x) * 4 + c] = (__fp16)(0.5 + 0.45 * sin(x * 0.13 + c) * cos(y * 0.09 + 0.3 * c));
            { id<MTLTexture> dt = tex_mtl(&dyn);   // first: it queues the texture's first upload, which q_cb then lands before this copy (taken after q_cb, that upload landed later, over the pattern)
              id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
              [b copyFromBuffer:pat sourceOffset:0 sourceBytesPerRow:TW * 8 sourceBytesPerImage:0 sourceSize:MTLSizeMake(TW, TH, 1) toTexture:dt destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)];
              [b endEncoding]; [cb commit]; [cb waitUntilCompleted]; }
            id before[UP_MFX_SCALERS]; for (int i = 0; i < UP_MFX_SCALERS; i++) before[i] = g_up_mfx[i].sc;
            const uint32_t rect[6][4] = {{0, 0, 960, 540}, {0, 0, 1344, 756}, {16, 8, 1333, 751}, {0, 0, 1600, 900}, {0, 0, 1918, 1078}, {0, 0, 1919, 1079}};   // x, y, width, height
            uint64_t s_in = g_up_mfx_straight[0]; int same_out = 1;
            for (int k = 0; k < 6; k++) {
                const uint32_t *r = rect[k];
                fill(written, MTLClearColorMake(0, 0, 0, 1)); S.tex[5][0] = 712; S.img[5][1] = 702;
                { const uint32_t pr[8] = {r[0], r[1], r[2] - 1, r[3] - 1, 0, 0, 1919, 1079}; memcpy(S.push[1], pr, sizeof pr); }
                mtl_sub_begin();
                CHECK(up_mfx_encode(named), "MetalFX takes each rectangle of a dynamic-resolution texture");
                CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the dynamic-resolution submission completes");
                if (!matches_mfx_ref(written, px, TW, r, 1920, 1080)) same_out = 0;
            }
            CHECK(same_out, "each rectangle (including box-2 and box-1 boundaries) matches a scaler made for exactly its size");
            CHECK(g_up_mfx_straight[0] == s_in, "a rectangle smaller than its texture is copied into the scaler's own input");
            int made = 0, boxed = 0;
            for (int i = 0; i < UP_MFX_SCALERS; i++) {
                int fresh = g_up_mfx[i].sc != nil; for (int j = 0; j < UP_MFX_SCALERS && fresh; j++) if ((id)before[j] == (id)g_up_mfx[i].sc) fresh = 0;
                made += fresh; boxed += fresh && g_up_mfx[i].key[0] == TW && g_up_mfx[i].key[1] == TH && g_up_mfx[i].key[2] == 1920 && g_up_mfx[i].key[3] == 1080;
            }
            CHECK(made == 1 && boxed == 1, "all six rectangles share one scaler sized to the 1920x1080 box, not one per rectangle");
            if (made != 1) fprintf(stderr, "scalers made for the six 1080p rectangles: %d\n", made);

            // Handheld output smaller than the input texture (1920x1080 texture → 1280x720 output): box clamps to MIN(in, orr) = 1280x720
            tex_t out720 = texture(90, 1280, 720, NVN_FORMAT_RGBA16F); out720.d.flags |= NVN_TEXTURE_FLAGS_IMAGE;
            mtl_tex_init(&out720); mtl_reg_image(713, &out720, NULL);
            id<MTLTexture> w720 = tex_mtl(&out720);
            for (int i = 0; i < UP_MFX_SCALERS; i++) before[i] = g_up_mfx[i].sc;
            const uint32_t hrect[3][4] = {{0, 0, 640, 360}, {16, 8, 960, 540}, {0, 0, 1279, 719}};
            int same_720 = 1;
            for (int k = 0; k < 3; k++) {
                const uint32_t *r = hrect[k];
                fill(w720, MTLClearColorMake(0, 0, 0, 1)); S.tex[5][0] = 712; S.img[5][1] = 713;
                { const uint32_t pr[8] = {r[0], r[1], r[2] - 1, r[3] - 1, 0, 0, 1279, 719}; memcpy(S.push[1], pr, sizeof pr); }
                mtl_sub_begin();
                CHECK(up_mfx_encode(named), "MetalFX takes subrectangles of a 1920x1080 texture into a 1280x720 output");
                CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the 720p handheld dynamic-resolution submission completes");
                if (!matches_mfx_ref(w720, px, TW, r, 1280, 720)) same_720 = 0;
            }
            CHECK(same_720, "handheld subrectangles in a larger texture match exact-size scalers");
            made = 0; boxed = 0;
            for (int i = 0; i < UP_MFX_SCALERS; i++) {
                int fresh = g_up_mfx[i].sc != nil; for (int j = 0; j < UP_MFX_SCALERS && fresh; j++) if ((id)before[j] == (id)g_up_mfx[i].sc) fresh = 0;
                made += fresh; boxed += fresh && g_up_mfx[i].key[0] == 1280 && g_up_mfx[i].key[1] == 720 && g_up_mfx[i].key[2] == 1280 && g_up_mfx[i].key[3] == 720;
            }
            CHECK(made == 1 && boxed == 1, "handheld subrectangles share one 1280x720 box scaler (clamped to MIN(in, orr))");

            // Whole-texture RGBA16F input and subrectangle of the same texture share one scaler (straight when whole, copied when subrectangle)
            tex_t t1600 = texture(91, 1600, 900, NVN_FORMAT_RGBA16F); mtl_tex_init(&t1600); mtl_reg_tex(714, &t1600, NULL);
            { id<MTLTexture> dt = tex_mtl(&t1600); id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
              [b copyFromBuffer:pat sourceOffset:0 sourceBytesPerRow:TW * 8 sourceBytesPerImage:0 sourceSize:MTLSizeMake(1600, 900, 1) toTexture:dt destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)];
              [b endEncoding]; [cb commit]; [cb waitUntilCompleted]; }
            for (int i = 0; i < UP_MFX_SCALERS; i++) before[i] = g_up_mfx[i].sc;
            s_in = g_up_mfx_straight[0];
            const uint32_t srect[2][4] = {{0, 0, 1600, 900}, {0, 0, 1280, 720}};
            int same_share = 1;
            for (int k = 0; k < 2; k++) {
                const uint32_t *r = srect[k];
                fill(written, MTLClearColorMake(0, 0, 0, 1)); S.tex[5][0] = 714; S.img[5][1] = 702;
                { const uint32_t pr[8] = {r[0], r[1], r[2] - 1, r[3] - 1, 0, 0, 1919, 1079}; memcpy(S.push[1], pr, sizeof pr); }
                mtl_sub_begin();
                CHECK(up_mfx_encode(named), "MetalFX takes whole and subrectangle frames of a 1600x900 RGBA16F texture");
                CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the shared-scaler submission completes");
                if (!matches_mfx_ref(written, px, TW, r, 1920, 1080)) same_share = 0;
            }
            CHECK(same_share, "whole and subrectangle dispatches of a 1600x900 texture match exact-size scalers");
            CHECK(g_up_mfx_straight[0] == s_in + 1, "the whole 1600x900 dispatch goes straight and the 1280x720 subrectangle copies");
            made = 0; boxed = 0;
            for (int i = 0; i < UP_MFX_SCALERS; i++) {
                int fresh = g_up_mfx[i].sc != nil; for (int j = 0; j < UP_MFX_SCALERS && fresh; j++) if ((id)before[j] == (id)g_up_mfx[i].sc) fresh = 0;
                made += fresh; boxed += fresh && g_up_mfx[i].key[0] == 1600 && g_up_mfx[i].key[1] == 900 && g_up_mfx[i].key[2] == 1920 && g_up_mfx[i].key[3] == 1080;
            }
            CHECK(made == 1 && boxed == 1, "whole-texture and subrectangle RGBA16F frames share one 1600x900 scaler");
            S.tex[5][0] = 701; S.img[5][1] = 702; { const uint32_t r[8] = {0, 0, 959, 539, 0, 0, 1919, 1079}; memcpy(S.push[1], r, sizeof r); }
        }
        NvShader *encoded_out = upscaler(key); encoded_out->up_color = UP_COLOR_KEEP;
        CHECK(!up_mfx_wanted(encoded_out), "a named shader whose output stays encoded is left to its shader");
        S.tex[5][0] = 701;
        S.img[5][1] = 703; { const uint32_t same_r[8] = {0, 0, 959, 539, 0, 0, 959, 539}; memcpy(S.push[1], same_r, sizeof same_r); } mtl_sub_begin(); uint64_t kept = g_up_mfx_kept;
        CHECK(!up_mfx_encode(named) && g_up_mfx_kept == kept + 1, "an image no larger than the texture leaves the dispatch to the shader");
        mtl_wait(mtl_sub_commit(), 5000000000ull);
    }
    printf("t_upscaler_mfx (%s): %d checks, %d failed\n", on ? "metalfx" : "game", checks, failed);
    return failed != 0;
}}
