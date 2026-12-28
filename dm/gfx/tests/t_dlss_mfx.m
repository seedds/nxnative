// NVN2's DLSS on MetalFX (nvn_mtl.m dlss_eval) with Metal encoding on its own thread and without: MetalFX's temporal scaler encodes into the replay's real command buffer
// (rec_cb_block), never the recording's stand-in, and fills a 1920x1080 output from a flat 960x540 colour; two evaluations through the same scaler before the submission ends
// keep each one's own output. A network that takes new textures after an evaluation in the same submission replaces its scaler, and the submission still completes: the
// replaced scaler lives until then (a Metal 4 command buffer retains nothing; released at once, the commit messages a freed object, which the Makefile's NSZombieEnabled
// turns into a crash every time: "-[_MTL4MachineLearningPipelineState executable]: message sent to deallocated instance").
// An input between the network's optimal size and its output (Xenoblade Chronicles 2's Switch 2 program: 1024x576 into its 1536x864 network, inside the range GetOptimalSettings
// reports) is scaled, and a smaller input in the same textures (a dynamic resolution) goes through the same scaler and fills the output too
// The scaler comes after the work before it and the next draw pass after the scaler (mfx_order): a slow pass that ends with no barrier writes the colour just before each
// evaluation, and a draw pass copies the output just after it; the Makefile's DM_NVN_BARRIER=game run makes that pass skip its consumer barrier unless the scaler cleared the
// relaxed end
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
    t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = format, .width = w, .height = h, .depth = 1, .levels = 1, .samples = 1, .flags = NVN_TEXTURE_FLAGS_IMAGE};
    nvn_tex_layout(&t.d, &t.L); return t;
}
static void fill(id<MTLTexture> t, MTLClearColor c, int depth) {
    id<MTLCommandBuffer> cb = q_cb(); MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor renderPassDescriptor];
    if (depth) { rp.depthAttachment.texture = t; rp.depthAttachment.loadAction = MTLLoadActionClear; rp.depthAttachment.storeAction = MTLStoreActionStore; rp.depthAttachment.clearDepth = 0; }
    else { rp.colorAttachments[0].texture = t; rp.colorAttachments[0].loadAction = MTLLoadActionClear; rp.colorAttachments[0].storeAction = MTLStoreActionStore; rp.colorAttachments[0].clearColor = c; }
    [[cb renderCommandEncoderWithDescriptor:rp] endEncoding]; [cb commit]; [cb waitUntilCompleted];
}
static int flat(id<MTLTexture> t, const float want[4]) {   // the middle half of the picture (the scaler's edges may differ), within HDR rounding
    NSUInteger n = t.width * t.height; id<MTLBuffer> b = [g_dev newBufferWithLength:n * 8 options:MTLResourceStorageModeShared];
    if (!b) { fprintf(stderr, "readback buffer did not allocate\n"); return 0; }
    id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> e = [cb blitCommandEncoder];
    [e copyFromTexture:t sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(t.width, t.height, 1) toBuffer:b destinationOffset:0 destinationBytesPerRow:t.width * 8 destinationBytesPerImage:n * 8];
    [e endEncoding]; [cb commit]; [cb waitUntilCompleted];
    const __fp16 *p = b.contents;
    for (NSUInteger y = t.height / 4; y < t.height * 3 / 4; y++) for (NSUInteger x = t.width / 4; x < t.width * 3 / 4; x++)
        for (int c = 0; c < 4; c++) if (!(fabsf((float)p[4 * (y * t.width + x) + c] - want[c]) <= 0.03f)) {
            fprintf(stderr, "texel %lu,%lu channel %d: %g, expected %g\n", (unsigned long)x, (unsigned long)y, c, (float)p[4 * (y * t.width + x) + c], want[c]); return 0; }
    return 1;
}
static void upload(id<MTLTexture> t, const void *px, NSUInteger bpp) {   // the textures are private: through a shared buffer and a blit
    id<MTLBuffer> b = [g_dev newBufferWithBytes:px length:t.width * t.height * bpp options:MTLResourceStorageModeShared];
    if (!b) { fprintf(stderr, "upload buffer did not allocate\n"); exit(1); }
    id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> e = [cb blitCommandEncoder];
    [e copyFromBuffer:b sourceOffset:0 sourceBytesPerRow:t.width * bpp sourceBytesPerImage:t.width * t.height * bpp sourceSize:MTLSizeMake(t.width, t.height, 1) toTexture:t destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)];
    [e endEncoding]; [cb commit]; [cb waitUntilCompleted];
}
static float *readback(id<MTLTexture> t) {   // RGBA16F as floats, the caller frees
    NSUInteger n = t.width * t.height; id<MTLBuffer> b = [g_dev newBufferWithLength:n * 8 options:MTLResourceStorageModeShared];
    if (!b) { fprintf(stderr, "readback buffer did not allocate\n"); exit(1); }
    id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> e = [cb blitCommandEncoder];
    [e copyFromTexture:t sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(t.width, t.height, 1) toBuffer:b destinationOffset:0 destinationBytesPerRow:t.width * 8 destinationBytesPerImage:n * 8];
    [e endEncoding]; [cb commit]; [cb waitUntilCompleted];
    float *f = malloc(n * 4 * sizeof *f); const __fp16 *p = b.contents; for (NSUInteger i = 0; i < n * 4; i++) f[i] = (float)p[i];
    return f;
}
// A dynamic input occupies only part of its texture. Give the padding a different alpha so a bilinear tap outside the content cannot pass unnoticed.
static void fill_alpha_rect(id<MTLTexture> t, const float c[4], unsigned sx, unsigned sy, unsigned w, unsigned h) {
    __fp16 *p = malloc(t.width * t.height * 8);
    for (NSUInteger y = 0; y < t.height; y++) for (NSUInteger x = 0; x < t.width; x++) {
        for (int ch = 0; ch < 3; ch++) p[4 * (y * t.width + x) + ch] = c[ch];
        p[4 * (y * t.width + x) + 3] = x >= sx && x < sx + w && y >= sy && y < sy + h ? c[3] : 1;
    }
    upload(t, p, 8); free(p);
}
static int alpha_flat(id<MTLTexture> t, float want) {   // every pixel, including the edges and corners the temporal RGB checks leave out
    float *p = readback(t); int ok = 1;
    // NOLINTNEXTLINE(clang-analyzer-core.UndefinedBinaryOperatorResult) -- Metal texture dimensions are immutable; readback fills every RGBA value before returning.
    for (NSUInteger y = 0; y < t.height && ok; y++) for (NSUInteger x = 0; x < t.width; x++) if (!(fabsf(p[4 * (y * t.width + x) + 3] - want) <= 0.001f)) {
        fprintf(stderr, "alpha at %lu,%lu: %g, expected %g\n", (unsigned long)x, (unsigned long)y, p[4 * (y * t.width + x) + 3], want); ok = 0; break;
    }
    free(p); return ok;
}
static float mean_diff_rect(const float *x, const float *y, NSUInteger w, NSUInteger x0, NSUInteger x1, NSUInteger y0, NSUInteger y1) {
    double d = 0; NSUInteger k = 0;
    for (NSUInteger j = y0; j < y1; j++) for (NSUInteger i = x0; i < x1; i++) for (int c = 0; c < 3; c++, k++) d += fabsf(x[4 * (j * w + i) + c] - y[4 * (j * w + i) + c]);
    return (float)(d / (double)k);
}
static float mean_diff(const float *x, const float *y, NSUInteger w, NSUInteger h) {   // over the middle half, RGB
    return mean_diff_rect(x, y, w, w / 4, w * 3 / 4, h / 4, h * 3 / 4);
}
// A 4-pixel checkerboard, then the same board moved one pixel with motion vectors of 0 (what DLSS's bias mask is for: content the vectors do not carry), not reset. With
// the reactive mask at 1 the scaler takes the current frame alone, as a reset does; at 0 it keeps some history. Returns the mean distance to the reset output
static float moved_board(int net, float mask_value) {
    enum { W = 480, H = 270 };
    tex_t c0 = texture(200 + 10 * net, W, H, NVN_FORMAT_RGBA16F), c1 = texture(201 + 10 * net, W, H, NVN_FORMAT_RGBA16F), d = texture(202 + 10 * net, W, H, NVN_FORMAT_DEPTH32F),
          m = texture(203 + 10 * net, W, H, NVN_FORMAT_RG16F), o = texture(204 + 10 * net, 2 * W, 2 * H, NVN_FORMAT_RGBA16F), o2 = texture(205 + 10 * net, 2 * W, 2 * H, NVN_FORMAT_RGBA16F),
          k = texture(206 + 10 * net, W, H, NVN_FORMAT_R8);
    tex_t *all[] = {&c0, &c1, &d, &m, &o, &o2, &k}; for (int i = 0; i < 7; i++) mtl_tex_init(all[i]);
    static __fp16 px[2][W * H * 4]; static uint8_t mk[W * H];
    for (int s = 0; s < 2; s++) for (int y = 0; y < H; y++) for (int x = 0; x < W; x++) {
        const int on = (((x + s) >> 2) ^ (y >> 2)) & 1;
        for (int ch = 0; ch < 4; ch++) px[s][4 * (y * W + x) + ch] = ch == 3 ? 1 : on ? 0.9f : 0.1f;
    }
    memset(mk, (int)(mask_value * 255.0f + 0.5f), sizeof mk);
    upload(tex_mtl(&c0), px[0], 8); upload(tex_mtl(&c1), px[1], 8); upload(tex_mtl(&k), mk, 1);
    fill(tex_mtl(&d), MTLClearColorMake(0, 0, 0, 0), 1); fill(tex_mtl(&m), MTLClearColorMake(0, 0, 0, 0), 0);
    p_dlss c = {.tex = {&c0, &d, &m, &o, &k}, .net = (uint64_t)net, .iw = W, .ih = H, .ow = 2 * W, .oh = 2 * H, .mv = {1, 1}, .pre_exposure = 1, .flags = DLSS_F_DEPTH_INVERTED, .reset = 1};
    for (int frame = 0; frame < 6; frame++) { mtl_sub_begin(); dlss_eval(&c); mtl_wait(mtl_sub_commit(), 5000000000ull); c.reset = 0; }
    c.tex[DLSS_COLOR] = &c1; mtl_sub_begin(); dlss_eval(&c); mtl_wait(mtl_sub_commit(), 5000000000ull);
    float *moved = readback(tex_mtl(&o));
    c.tex[DLSS_OUTPUT] = &o2; c.reset = 1; mtl_sub_begin(); dlss_eval(&c); mtl_wait(mtl_sub_commit(), 5000000000ull);
    float *fresh = readback(tex_mtl(&o2));
    const float r = mean_diff(moved, fresh, 2 * W, 2 * H); free(moved); free(fresh);
    return r;
}
// A spatially split checkerboard: left half shifts by +1 input pixel (c1(x) = c0(x + 1)), right half stays static. mv_out: the motion map is at the output's size (2W x 2H) in
// output pixels, as DLSS takes it without MVLowRes; cw, ch: active input content inside W x H; len_left / len_right: vector X in each half (in map pixels); rec_ow, rec_oh: builder
// output size recorded in p_dlss (may differ from texture size after NetworkResize). Returns the moved frame's output, the caller frees it.
static float *moved_with_motion(int net, int mv_out, unsigned cw, unsigned ch, float len_left, float len_right, uint32_t flags, int rec_ow, int rec_oh) {
    enum { W = 480, H = 270, OW = 2 * W, OH = 2 * H };
    const unsigned mw = mv_out ? OW : W, mh = mv_out ? OH : H;
    tex_t c0 = texture(400 + 10 * net, W, H, NVN_FORMAT_RGBA16F), c1 = texture(401 + 10 * net, W, H, NVN_FORMAT_RGBA16F), d = texture(402 + 10 * net, W, H, NVN_FORMAT_DEPTH32F),
          m = texture(403 + 10 * net, mw, mh, NVN_FORMAT_RG16F), o = texture(404 + 10 * net, OW, OH, NVN_FORMAT_RGBA16F);
    tex_t *all[] = {&c0, &c1, &d, &m, &o}; for (int i = 0; i < 5; i++) mtl_tex_init(all[i]);
    static __fp16 px[2][W * H * 4];
    memset(px, 0, sizeof px);
    for (unsigned y = 0; y < ch; y++) for (unsigned x = 0; x < cw; x++) {
        const int on0 = ((x >> 2) ^ (y >> 2)) & 1;
        const unsigned sx = x < cw / 2 ? x + 1 : x;
        const int on1 = ((sx >> 2) ^ (y >> 2)) & 1;
        for (int ch_i = 0; ch_i < 4; ch_i++) {
            px[0][4 * (y * W + x) + ch_i] = ch_i == 3 ? 1 : on0 ? 0.9f : 0.1f;
            px[1][4 * (y * W + x) + ch_i] = ch_i == 3 ? 1 : on1 ? 0.9f : 0.1f;
        }
    }
    upload(tex_mtl(&c0), px[0], 8); upload(tex_mtl(&c1), px[1], 8);
    fill(tex_mtl(&d), MTLClearColorMake(0, 0, 0, 0), 1); fill(tex_mtl(&m), MTLClearColorMake(0, 0, 0, 0), 0);
    p_dlss c = {.tex = {&c0, &d, &m, &o, NULL}, .net = (uint64_t)net, .iw = (int32_t)cw, .ih = (int32_t)ch, .ow = rec_ow, .oh = rec_oh, .mv = {1, 1}, .pre_exposure = 1, .flags = DLSS_F_DEPTH_INVERTED | flags, .reset = 1};
    for (int frame = 0; frame < 6; frame++) { mtl_sub_begin(); dlss_eval(&c); mtl_wait(mtl_sub_commit(), 5000000000ull); c.reset = 0; }
    __fp16 *mv = calloc((size_t)mw * mh * 2, sizeof *mv);
    const unsigned split = mv_out ? OW / 2 : cw / 2;
    for (unsigned y = 0; y < mh; y++) for (unsigned x = 0; x < mw; x++) mv[2 * ((size_t)y * mw + x)] = x < split ? len_left : len_right;
    upload(tex_mtl(&m), mv, 4); free(mv);
    c.tex[DLSS_COLOR] = &c1; mtl_sub_begin(); dlss_eval(&c); mtl_wait(mtl_sub_commit(), 5000000000ull);
    return readback(tex_mtl(&o));
}
int main(void) { @autoreleasepool {
    mtl_init();
    tex_t col = texture(90, 960, 540, NVN_FORMAT_RGBA16F), col2 = texture(91, 960, 540, NVN_FORMAT_RGBA16F), dep = texture(92, 960, 540, NVN_FORMAT_DEPTH32F),
          mot = texture(93, 960, 540, NVN_FORMAT_RG16F), out = texture(94, 1920, 1080, NVN_FORMAT_RGBA16F), out2 = texture(95, 1920, 1080, NVN_FORMAT_RGBA16F),
          bias = texture(89, 960, 540, NVN_FORMAT_R8);
    mtl_tex_init(&col); mtl_tex_init(&col2); mtl_tex_init(&dep); mtl_tex_init(&mot); mtl_tex_init(&out); mtl_tex_init(&out2); mtl_tex_init(&bias);
    const float a[4] = {0.5f, 0.25f, 0.75f, 0.25f}, b[4] = {0.125f, 0.625f, 0.25f, 0.75f};
    fill(tex_mtl(&col), MTLClearColorMake(a[0], a[1], a[2], a[3]), 0); fill(tex_mtl(&col2), MTLClearColorMake(b[0], b[1], b[2], b[3]), 0);
    fill(tex_mtl(&dep), MTLClearColorMake(0, 0, 0, 0), 1); fill(tex_mtl(&mot), MTLClearColorMake(0, 0, 0, 0), 0);
    fill(tex_mtl(&bias), MTLClearColorMake(0, 0, 0, 0), 0);
    p_dlss c = {.tex = {&col, &dep, &mot, &out, &bias}, .net = 1, .iw = 960, .ih = 540, .ow = 1920, .oh = 1080, .mv = {1, 1}, .pre_exposure = 1, .flags = DLSS_F_DEPTH_INVERTED, .reset = 1};
    p_dlss c2 = c; c2.tex[DLSS_COLOR] = &col2; c2.tex[DLSS_OUTPUT] = &out2;
    for (int frame = 0; frame < 4; frame++) {   // the temporal scaler settles over a few frames of the same input
        mtl_sub_begin(); dlss_eval(&c); dlss_eval(&c2);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the submission completes");
        c.reset = c2.reset = 0;
    }
    CHECK(g_dlss[0].sc != nil, "MetalFX made a temporal scaler for these formats");
    CHECK(g_dlss[0].mask && g_dlss[0].sc.reactiveMaskTextureFormat == MTLPixelFormatR8Unorm, "the scaler takes the DLSS bias mask as its reactive mask, in the mask's format");
    CHECK(g_dlss[0].sc.reactiveMaskTexture == tex_mtl(&bias), "the evaluation hands the bias mask's texture to the scaler");
    tex_t col3 = texture(96, 960, 486, NVN_FORMAT_RGBA16F), dep3 = texture(97, 960, 486, NVN_FORMAT_DEPTH32F), mot3 = texture(98, 960, 486, NVN_FORMAT_RG16F), out3 = texture(99, 1920, 972, NVN_FORMAT_RGBA16F);
    mtl_tex_init(&col3); mtl_tex_init(&dep3); mtl_tex_init(&mot3); mtl_tex_init(&out3);
    fill(tex_mtl(&col3), MTLClearColorMake(b[0], b[1], b[2], b[3]), 0); fill(tex_mtl(&dep3), MTLClearColorMake(0, 0, 0, 0), 1); fill(tex_mtl(&mot3), MTLClearColorMake(0, 0, 0, 0), 0);
    p_dlss c3 = c; c3.net = c.net = 2; c.reset = 1; c3.tex[DLSS_COLOR] = &col3; c3.tex[DLSS_DEPTH] = &dep3; c3.tex[DLSS_MOTION] = &mot3; c3.tex[DLSS_OUTPUT] = &out3; c3.iw = 960; c3.ih = 486; c3.ow = 1920; c3.oh = 972;
    // A new network evaluated at 1920x1080, then at 1920x972 (Fast Fusion's second size) in the same submission: the first scaler is kept beside the second, then finalizing the
    // network drops both from the cache before commit. The encoding thread has made the evaluations' calls by then (rec_drain, as a game's frame of records hands them over in pieces),
    // so only deferred release keeps the dropped scalers alive until the submission completes (NSZombieEnabled turns an early release into a crash every time)
    mtl_sub_begin(); dlss_eval(&c);
    const void *first = (__bridge void *)g_dlss[1].sc;   // its address only: a reference here would keep it alive
    rec_drain(); dlss_eval(&c3);
    CHECK(first && g_dlss[1].sc && (__bridge void *)g_dlss[1].sc == first && g_dlss[2].sc && (__bridge void *)g_dlss[2].sc != first, "new sizes keep the network's earlier scaler beside the new one");
    rec_drain(); mtl_dlss_forget(2); dlss_retire_drain();
    CHECK(!g_dlss[1].sc && !g_dlss[2].sc, "finalizing the network drops its scalers from the cache before commit");
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the submission that encoded the dropped scalers completes");
    CHECK(flat(tex_mtl(&out), a), "the first evaluation's output holds its own colour");
    CHECK(flat(tex_mtl(&out2), b), "the second evaluation through the same scaler holds its own");
    tex_t col4 = texture(100, 1024, 576, NVN_FORMAT_RGBA16F), dep4 = texture(101, 1024, 576, NVN_FORMAT_DEPTH32F), mot4 = texture(102, 1024, 576, NVN_FORMAT_RG16F), out4 = texture(103, 1536, 864, NVN_FORMAT_RGBA16F);
    mtl_tex_init(&col4); mtl_tex_init(&dep4); mtl_tex_init(&mot4); mtl_tex_init(&out4);
    fill(tex_mtl(&col4), MTLClearColorMake(a[0], a[1], a[2], a[3]), 0); fill(tex_mtl(&dep4), MTLClearColorMake(0, 0, 0, 0), 1); fill(tex_mtl(&mot4), MTLClearColorMake(0, 0, 0, 0), 0);
    p_dlss c4 = {.tex = {&col4, &dep4, &mot4, &out4}, .net = 3, .iw = 1024, .ih = 576, .ow = 1536, .oh = 864, .mv = {1, 1}, .pre_exposure = 1, .flags = DLSS_F_DEPTH_INVERTED, .reset = 1};
    for (int frame = 0; frame < 4; frame++) {
        mtl_sub_begin(); dlss_eval(&c4);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the 1.5x submission completes");
        c4.reset = 0;
    }
    dlss_scaler *s4 = NULL; for (int i = 0; i < DLSS_KEEP; i++) if (g_dlss[i].net == 3) s4 = &g_dlss[i];
    CHECK(s4 && s4->sc != nil, "MetalFX made a temporal scaler for 1024x576 into 1536x864");
    CHECK(flat(tex_mtl(&out4), a), "the 1.5x evaluation fills its output");
    // The same network at 768x432 in the same textures, as a dynamic resolution renders: no new scaler, and the output is whole (MetalFX scales the content, not the textures)
    const void *sc4 = s4 ? (__bridge void *)s4->sc : NULL;
    fill_alpha_rect(tex_mtl(&col4), b, 0, 0, 768, 432);
    c4.iw = 768; c4.ih = 432; c4.reset = 1;
    for (int frame = 0; frame < 4; frame++) {
        mtl_sub_begin(); dlss_eval(&c4);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the 2x submission in the same textures completes");
        c4.reset = 0;
    }
    CHECK(s4 && sc4 && (__bridge void *)s4->sc == sc4, "a smaller input in the same textures keeps the network's scaler");
    CHECK(flat(tex_mtl(&out4), b), "the 2x evaluation in the same textures fills its output");
    CHECK(alpha_flat(tex_mtl(&out4), b[3]), "dynamic input alpha clamps to its content at every output edge and corner");
    if (@available(macOS 27.0, iOS 27.0, *)) {
        fill_alpha_rect(tex_mtl(&col4), b, 17, 9, 768, 432);
        c4.base[DLSS_COLOR][0] = 17; c4.base[DLSS_COLOR][1] = 9; c4.reset = 1;
        mtl_sub_begin(); dlss_eval(&c4);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the offset input submission completes");
        CHECK(alpha_flat(tex_mtl(&out4), b[3]), "offset input alpha clamps to all four content edges");
    }
    // An out-of-bounds ow/oh (larger than the output texture) safely falls back to the texture's extent.
    c4.ow = 3072; c4.oh = 1728; c4.reset = 1;
    mtl_sub_begin(); dlss_eval(&c4);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the submission with out-of-bounds ow/oh completes");
    CHECK(alpha_flat(tex_mtl(&out4), b[3]), "alpha follows the scaler's output extent when ow/oh exceeds the output texture");
    tex_t col5 = texture(105, 640, 360, NVN_FORMAT_RGBA16F), dep5 = texture(106, 640, 360, NVN_FORMAT_DEPTH32F),
          mot5 = texture(107, 640, 360, NVN_FORMAT_RG16F);
    mtl_tex_init(&col5); mtl_tex_init(&dep5); mtl_tex_init(&mot5);
    fill_alpha_rect(tex_mtl(&col5), a, 11, 7, 512, 288);
    fill(tex_mtl(&dep5), MTLClearColorMake(0, 0, 0, 0), 1);
    fill(tex_mtl(&mot5), MTLClearColorMake(0, 0, 0, 0), 0);
    p_dlss c5 = c4;
    c5.tex[DLSS_COLOR] = &col5; c5.tex[DLSS_DEPTH] = &dep5; c5.tex[DLSS_MOTION] = &mot5;
    c5.iw = 512; c5.ih = 288; c5.base[DLSS_COLOR][0] = 11; c5.base[DLSS_COLOR][1] = 7;
    mtl_sub_begin(); dlss_eval(&c5);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the smaller backing textures scale after their content is copied");
    dlss_scaler *staged_entry = NULL;
    for (int i = 0; i < DLSS_KEEP; i++) if (g_dlss[i].net == c5.net && g_dlss[i].cur) staged_entry = &g_dlss[i];
    id<MTL4FXTemporalScaler> staged = staged_entry ? staged_entry->sc : nil;
    CHECK(staged && staged_entry->staged && staged.inputWidth == 1536 && staged.inputHeight == 864, "changing backing sizes gives the scaler fixed-size inputs");
    CHECK(flat(tex_mtl(&out4), a) && alpha_flat(tex_mtl(&out4), a[3]), "the copy preserves the offset content, including alpha at its edges");
    mtl_sub_begin(); dlss_eval(&c4);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the larger backing textures scale again");
    CHECK(staged && staged_entry->cur && staged_entry->sc == staged, "a second backing size change keeps the same temporal scaler");
    CHECK(flat(tex_mtl(&out4), b) && alpha_flat(tex_mtl(&out4), b[3]), "the larger input covers the output after switching back");
    // The Nomad loading screen uses full-size textures. When the scene uses smaller ones,
    // staging still presents exactly the same texture descriptors to MetalFX.
    tex_t full_col = texture(108, 1536, 864, NVN_FORMAT_RGBA16F), full_dep = texture(109, 1536, 864, NVN_FORMAT_DEPTH32F),
          full_mot = texture(110, 1536, 864, NVN_FORMAT_RG16F);
    mtl_tex_init(&full_col); mtl_tex_init(&full_dep); mtl_tex_init(&full_mot);
    fill(tex_mtl(&full_col), MTLClearColorMake(b[0], b[1], b[2], b[3]), 0);
    fill(tex_mtl(&full_dep), MTLClearColorMake(0, 0, 0, 0), 1);
    fill(tex_mtl(&full_mot), MTLClearColorMake(0, 0, 0, 0), 0);
    p_dlss full = {.tex = {&full_col, &full_dep, &full_mot, &out4}, .net = 4, .iw = 1536, .ih = 864,
                   .ow = 1536, .oh = 864, .mv = {1, 1}, .pre_exposure = 1, .flags = c5.flags, .reset = 1};
    mtl_sub_begin(); dlss_eval(&full);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the full-size loading screen scales");
    dlss_scaler *s_full = NULL;
    for (int i = 0; i < DLSS_KEEP; i++) if (g_dlss[i].net == full.net && g_dlss[i].cur) s_full = &g_dlss[i];
    id<MTL4FXTemporalScaler> full_scaler = s_full ? s_full->sc : nil;
    CHECK(full_scaler && !s_full->staged, "full-size inputs initially bind directly");
    full.tex[DLSS_COLOR] = &col5; full.tex[DLSS_DEPTH] = &dep5; full.tex[DLSS_MOTION] = &mot5;
    full.iw = c5.iw; full.ih = c5.ih;
    memcpy(full.base[DLSS_COLOR], c5.base[DLSS_COLOR], sizeof full.base[DLSS_COLOR]);
    mtl_sub_begin(); dlss_eval(&full);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the smaller inputs scale after the loading screen");
    CHECK(full_scaler && s_full->sc == full_scaler && s_full->staged, "staging reuses the scaler when its descriptor stays the same");
    CHECK(flat(tex_mtl(&out4), a) && alpha_flat(tex_mtl(&out4), a[3]), "the smaller input preserves color and cropped alpha with the same scaler");
    // The scaler after the work before it, and the next pass after the scaler (mfx_order). Before: a slow pass writes the colour just before each evaluation and ends with no
    // barrier, as a scaler's own encoders end (the passes the host ends carry barriers of their own); behind an encoder of barriers alone the scaler read the colour before it in
    // most rounds. After: a draw pass copies the output right after the evaluation; with DM_NVN_BARRIER=game (a run of the Makefile's) it skipped its consumer barrier and read the
    // output before the scaler wrote it, in every round
    tex_t cp = texture(104, 1920, 1080, NVN_FORMAT_RGBA16F); mtl_tex_init(&cp);
    float rc[2][4] = {{a[0], a[1], a[2], 1}, {b[0], b[1], b[2], 1}}; int drawn = 0, stale_in = 0, stale_out = 0;
    for (int round = 0; round < 8; round++) {
        mtl_sub_begin(); drawn += slow_draw(tex_mtl(&col), rc[round & 1], 200000, 1); c.reset = 1; dlss_eval(&c); drawn += copy_draw(tex_mtl(&out), tex_mtl(&cp));
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "the submission with passes around the evaluation completes");
        stale_in += !flat(tex_mtl(&out), rc[round & 1]); stale_out += !flat(tex_mtl(&cp), rc[round & 1]);
    }
    CHECK(drawn == 16, "the passes around the evaluation are drawn");
    CHECK(!stale_in, "the scaler reads the colour the pass just before it wrote, in every round");
    CHECK(!stale_out, "the pass after the scaler reads its output, in every round");
    const float kept = moved_board(10, 0), dropped = moved_board(11, 1);
    printf("moved board, mean distance to a reset: mask 0 %.4f, mask 1 %.4f\n", kept, dropped);
    CHECK(kept > 0.02f, "with the reactive mask at 0 the scaler keeps history the motion vectors do not carry");
    CHECK(dropped < kept * 0.25f, "with the reactive mask at 1 the scaler takes the current frame, as DLSS's bias mask asks");
    // Motion vectors at the output's size (no MVLowRes flag: NVIDIA's dilated high-resolution vectors, Unreal's DLSS plugin default). The left half moves by +1 input pixel (+2 output
    // pixels) and the right half stays static, so both magnitude scaling and spatial mapping are checked: reading the top-left quarter unscaled (as MetalFX did before) smears both halves.
    // On macOS / iOS 27+, MetalFX takes the output-size map natively (outputResolutionMotionVectorsEnabled); pre-27 (exercised via g_dlss_no_native_out_mv) draws it down into e->mv_in.
    float *ref = moved_with_motion(20, 0, 480, 270, 1.0f, 0.0f, DLSS_F_MV_LOWRES, 960, 540);
    float *bad = moved_with_motion(21, 0, 480, 270, 2.0f, 2.0f, DLSS_F_MV_LOWRES, 960, 540);
    float *nat = moved_with_motion(22, 1, 480, 270, 2.0f, 0.0f, 0, 960, 540);
    g_dlss_no_native_out_mv = 1;
    float *fb = moved_with_motion(23, 1, 480, 270, 2.0f, 0.0f, 0, 1920, 1080);   // stale builder ow/oh after NetworkResize: must still use sc.outputWidth/Height
    g_dlss_no_native_out_mv = 0;
    const float d_bad_l = mean_diff_rect(bad, ref, 960, 100, 380, 100, 440), d_bad_r = mean_diff_rect(bad, ref, 960, 580, 860, 100, 440);
    const float d_nat_l = mean_diff_rect(nat, ref, 960, 100, 380, 100, 440), d_nat_r = mean_diff_rect(nat, ref, 960, 580, 860, 100, 440);
    const float d_fb_l = mean_diff_rect(fb, ref, 960, 100, 380, 100, 440), d_fb_r = mean_diff_rect(fb, ref, 960, 580, 860, 100, 440);
    free(ref); free(bad); free(nat); free(fb);
    const dlss_scaler *sc22 = NULL, *sc23 = NULL;
    for (int i = 0; i < DLSS_KEEP; i++) { if (g_dlss[i].sc && g_dlss[i].net == 22) sc22 = &g_dlss[i]; if (g_dlss[i].sc && g_dlss[i].net == 23) sc23 = &g_dlss[i]; }
    printf("split board with output-size motion: native (L %.4f R %.4f), fallback (L %.4f R %.4f), wrong top-left 2x (L %.4f R %.4f)\n", d_nat_l, d_nat_r, d_fb_l, d_fb_r, d_bad_l, d_bad_r);
    if (@available(macOS 27.0, iOS 27.0, *)) {
        CHECK(sc22 && sc22->out_mv && !sc22->mv_in, "macOS / iOS 27+ uses MetalFX outputResolutionMotionVectorsEnabled with no downscale texture");
    }
    CHECK(sc23 && !sc23->out_mv && sc23->mv_in && sc23->mv_in.width == 480 && sc23->mv_in.height == 270, "the pre-27 fallback draws output-size motion vectors into an input-size texture");
    CHECK(d_bad_l > 0.01f && d_bad_r > 0.01f && d_nat_l < d_bad_l * 0.1f && d_nat_r < d_bad_r * 0.1f, "native output-size motion vectors match input-size vectors in both moving and static halves");
    CHECK(d_fb_l < d_bad_l * 0.1f && d_fb_r < d_bad_r * 0.1f, "fallback output-size motion vectors match input-size vectors even with stale builder ow/oh");
    // Dynamic resolution inside fixed 480x270 input textures (360x202 -> 960x540, 2.667x): output-size vectors carry 960/360 output pixels per input pixel
    float *dref = moved_with_motion(24, 0, 360, 202, 1.0f, 0.0f, DLSS_F_MV_LOWRES, 960, 540);
    float *dnat = moved_with_motion(25, 1, 360, 202, 960.0f / 360.0f, 0.0f, 0, 960, 540);
    const float dd_l = mean_diff_rect(dnat, dref, 960, 100, 380, 100, 440), dd_r = mean_diff_rect(dnat, dref, 960, 580, 860, 100, 440);
    free(dref); free(dnat);
    printf("dynamic-res split board (360x202 -> 960x540): native output-size motion vs input-size (L %.4f R %.4f)\n", dd_l, dd_r);
    CHECK(dd_l < 0.01f && dd_r < 0.01f, "output-size motion vectors match input-size vectors at dynamic resolution");
    // Output subrectangle smaller than the backing output texture (Elden Ring handheld: 1024x576 content in 1920x1080 inputs → 1536x864 network in 1920x1080 output).
    // Verify spatial mapping across the subrectangle, alpha preservation inside it, and untouched sentinel pixels outside it — for native macOS 27+, the pre-27 staged-output
    // fallback (g_dlss_no_native_subout), and the bilinear fallback (no depth).
    {
        enum { TW = 960, TH = 540, IW = 512, IH = 288, OW = 768, OH = 432 };
        tex_t scol = texture(800, TW, TH, NVN_FORMAT_RGBA16F), sdep = texture(801, TW, TH, NVN_FORMAT_DEPTH32F),
              smot = texture(802, TW, TH, NVN_FORMAT_RG16F), sout = texture(803, TW, TH, NVN_FORMAT_RGBA16F);
        mtl_tex_init(&scol); mtl_tex_init(&sdep); mtl_tex_init(&smot); mtl_tex_init(&sout);
        __fp16 *gpx = malloc((size_t)TW * TH * 8);
        for (unsigned y = 0; y < TH; y++) for (unsigned x = 0; x < TW; x++) {
            __fp16 *q = gpx + 4 * ((size_t)y * TW + x);
            if (x < IW && y < IH) { q[0] = (float)x / (float)IW; q[1] = (float)y / (float)IH; q[2] = 0.25f; q[3] = 0.5f; }
            else { q[0] = 0.0f; q[1] = 0.0f; q[2] = 1.0f; q[3] = 1.0f; }
        }
        upload(tex_mtl(&scol), gpx, 8); free(gpx);
        fill(tex_mtl(&sdep), MTLClearColorMake(0, 0, 0, 0), 1);
        fill(tex_mtl(&smot), MTLClearColorMake(0, 0, 0, 0), 0);
        const float sent[4] = {0.9f, 0.1f, 0.2f, 0.75f};
        for (int mode = 0; mode < 3; mode++) {
            // mode 0: native sub-output at (0,0); mode 1: pre-27 staged output at (64,32); mode 2: bilinear fallback at (0,0)
            const int dx = mode == 1 ? 64 : 0, dy = mode == 1 ? 32 : 0;
            fill(tex_mtl(&sout), MTLClearColorMake(sent[0], sent[1], sent[2], sent[3]), 0);
            p_dlss sc_sub = {.tex = {&scol, mode == 2 ? NULL : &sdep, mode == 2 ? NULL : &smot, &sout, NULL},
                             .net = (uint64_t)(30 + mode), .iw = IW, .ih = IH, .ow = OW, .oh = OH,
                             .mv = {1, 1}, .pre_exposure = 1, .flags = DLSS_F_MV_LOWRES | DLSS_F_DEPTH_INVERTED, .reset = 1};
            sc_sub.base[DLSS_OUTPUT][0] = dx; sc_sub.base[DLSS_OUTPUT][1] = dy;
            if (mode == 1) g_dlss_no_native_subout = 1;
            mtl_sub_begin(); dlss_eval(&sc_sub);
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(),
                  mode == 0 ? "native sub-output submission completes" : mode == 1 ? "staged sub-output submission completes" : "bilinear sub-output submission completes");
            if (mode == 1) g_dlss_no_native_subout = 0;
            float *outp = readback(tex_mtl(&sout));
            // Check 3 interior points in the output subrectangle (25%, 50%, 75%) and 1 outside point (past right/bottom edge)
            const unsigned mx = (unsigned)dx + OW / 2, my = (unsigned)dy + OH / 2;
            const unsigned qx = (unsigned)dx + OW * 3 / 4, qy = (unsigned)dy + OH * 3 / 4;
            const unsigned ox = (unsigned)dx + OW + 8, oy = (unsigned)dy + OH + 8;
            const float *pm = outp + 4 * ((size_t)my * TW + mx);
            const float *pq = outp + 4 * ((size_t)qy * TW + qx);
            const float *po = outp + 4 * ((size_t)oy * TW + ox);
            const int mid_ok = fabsf(pm[0] - 0.50f) < 0.03f && fabsf(pm[1] - 0.50f) < 0.03f && fabsf(pm[2] - 0.25f) < 0.03f && fabsf(pm[3] - 0.50f) < 0.01f;
            const int q3_ok = fabsf(pq[0] - 0.75f) < 0.03f && fabsf(pq[1] - 0.75f) < 0.03f && fabsf(pq[2] - 0.25f) < 0.03f && fabsf(pq[3] - 0.50f) < 0.01f;
            const int out_ok = fabsf(po[0] - sent[0]) < 0.01f && fabsf(po[1] - sent[1]) < 0.01f && fabsf(po[2] - sent[2]) < 0.01f && fabsf(po[3] - sent[3]) < 0.01f;
            int top_ok = 1;
            if (mode == 1) {
                const float *pt = outp + 4 * ((size_t)10 * TW + 10);
                top_ok = fabsf(pt[0] - sent[0]) < 0.01f && fabsf(pt[1] - sent[1]) < 0.01f && fabsf(pt[2] - sent[2]) < 0.01f && fabsf(pt[3] - sent[3]) < 0.01f;
            }
            if (!(mid_ok && q3_ok && out_ok && top_ok))
                fprintf(stderr, "sub-output mode %d: mid=(%.3f,%.3f,%.3f,%.3f) q3=(%.3f,%.3f,%.3f,%.3f) outside=(%.3f,%.3f,%.3f,%.3f)\n",
                        mode, pm[0], pm[1], pm[2], pm[3], pq[0], pq[1], pq[2], pq[3], po[0], po[1], po[2], po[3]);
            CHECK(mid_ok && q3_ok, mode == 0 ? "native sub-output maps gradient and alpha across ow x oh" : mode == 1 ? "staged sub-output maps gradient and alpha across offset ow x oh" : "bilinear fallback maps gradient and alpha across ow x oh");
            CHECK(out_ok && top_ok, mode == 0 ? "native sub-output leaves pixels outside ow x oh untouched" : mode == 1 ? "staged sub-output leaves pixels outside offset ow x oh untouched" : "bilinear fallback leaves pixels outside ow x oh untouched");
            if (mode == 2) {
                const unsigned ex = (unsigned)dx + OW - 1, ey = (unsigned)dy + OH - 1;
                const float *pr = outp + 4 * ((size_t)my * TW + ex);
                const float *pb = outp + 4 * ((size_t)ey * TW + mx);
                const float *pc = outp + 4 * ((size_t)ey * TW + ex);
                const int edge_ok = fabsf(pr[2] - 0.25f) < 0.01f && fabsf(pr[3] - 0.50f) < 0.01f &&
                                    fabsf(pb[2] - 0.25f) < 0.01f && fabsf(pb[3] - 0.50f) < 0.01f &&
                                    fabsf(pc[2] - 0.25f) < 0.01f && fabsf(pc[3] - 0.50f) < 0.01f;
                if (!edge_ok)
                    fprintf(stderr, "bilinear cropped edges: right=(%.3f,%.3f) bottom=(%.3f,%.3f) corner=(%.3f,%.3f)\n",
                            pr[2], pr[3], pb[2], pb[3], pc[2], pc[3]);
                CHECK(edge_ok, "bilinear fallback clamps right, bottom and corner samples to the input subrectangle");
            }
            if (mode == 1) {
                const dlss_scaler *s31 = NULL;
                for (int i = 0; i < DLSS_KEEP; i++) if (g_dlss[i].sc && g_dlss[i].net == 31) s31 = &g_dlss[i];
                CHECK(s31 && s31->staged && s31->out_stage && s31->out_stage.width == OW && s31->out_stage.height == OH, "pre-27 fallback stages oversized inputs and ow x oh output");
            }
            free(outp);
        }
        // Offset input and output subrectangle in the bilinear fallback: verify all four edges and corners clamp to the input content without blending surrounding padding.
        {
            enum { SX = 17, SY = 9, DX = 64, DY = 32 };
            __fp16 *opx = malloc((size_t)TW * TH * 8);
            for (unsigned y = 0; y < TH; y++) for (unsigned x = 0; x < TW; x++) {
                __fp16 *q = opx + 4 * ((size_t)y * TW + x);
                if (x >= SX && x < SX + IW && y >= SY && y < SY + IH) {
                    q[0] = (float)(x - SX) / (float)IW; q[1] = (float)(y - SY) / (float)IH; q[2] = 0.25f; q[3] = 0.5f;
                } else {
                    q[0] = 0.0f; q[1] = 0.0f; q[2] = 1.0f; q[3] = 1.0f;
                }
            }
            upload(tex_mtl(&scol), opx, 8); free(opx);
            fill(tex_mtl(&sout), MTLClearColorMake(sent[0], sent[1], sent[2], sent[3]), 0);
            p_dlss sc_off = {.tex = {&scol, NULL, NULL, &sout, NULL}, .net = 33, .iw = IW, .ih = IH, .ow = OW, .oh = OH,
                             .mv = {1, 1}, .pre_exposure = 1, .flags = DLSS_F_MV_LOWRES | DLSS_F_DEPTH_INVERTED, .reset = 1};
            sc_off.base[DLSS_COLOR][0] = SX; sc_off.base[DLSS_COLOR][1] = SY;
            sc_off.base[DLSS_OUTPUT][0] = DX; sc_off.base[DLSS_OUTPUT][1] = DY;
            mtl_sub_begin(); dlss_eval(&sc_off);
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull) && !mtl_last_commit_error(), "bilinear offset sub-output submission completes");
            float *outp = readback(tex_mtl(&sout));
            const unsigned xs[3] = {DX, DX + OW / 2, DX + OW - 1}, ys[3] = {DY, DY + OH / 2, DY + OH - 1};
            int all_ok = 1;
            for (int j = 0; j < 3 && all_ok; j++) for (int i = 0; i < 3; i++) {
                const float *q = outp + 4 * ((size_t)ys[j] * TW + xs[i]);
                if (!(fabsf(q[2] - 0.25f) < 0.01f && fabsf(q[3] - 0.50f) < 0.01f)) {
                    fprintf(stderr, "bilinear offset sample (%u,%u): b=%.3f a=%.3f (expected 0.250, 0.500)\n", xs[i], ys[j], q[2], q[3]);
                    all_ok = 0; break;
                }
            }
            const float *pt = outp + 4 * ((size_t)10 * TW + 10);
            const float *po = outp + 4 * ((size_t)(DY + OH + 8) * TW + (DX + OW + 8));
            const int ext_ok = fabsf(pt[0] - sent[0]) < 0.01f && fabsf(pt[3] - sent[3]) < 0.01f &&
                               fabsf(po[0] - sent[0]) < 0.01f && fabsf(po[3] - sent[3]) < 0.01f;
            CHECK(all_ok, "bilinear fallback clamps all four edges and corners of an offset input");
            CHECK(ext_ok, "bilinear fallback with offset output leaves surrounding pixels untouched");
            free(outp);
        }
    }
    printf("t_dlss_mfx (encoding thread %s): %d checks, %d failed\n", rec_on() ? "on" : "off", checks, failed);
    return failed != 0;
}}
