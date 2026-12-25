// Frame generation (DM_FRAMEGEN, nvn_fg.inc): verifies the unified host shell (snapshot ring >= 3, non-blocking snap_slot_free, counted-tick display link,
// dedicated owed-frame allocators, drop pause, crops, scaling, and GPU timing) with fgwarp.metal, plus the "stab" quality/sharpness/HUD and "bench" GPU benchmarks.
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#define g_ft g_ft_hle
#include "../nvn/hle_nvn.c"
#undef g_ft
static CAMetalLayer *g_test_layer;
static CAMetalDisplayLink *g_test_link;
void *front_metal_layer(void) { return (__bridge void *)g_test_layer; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(name, ok) do { int pass = !!(ok); checks++; failed += !pass; printf("%s: %s\n", name, pass ? "PASS" : "FAIL"); } while (0)
enum { W = 256, H = 128, SQ = 32, Y0 = 48, STILL = 200 };
static int square_x(int i) { return 20 + 16 * (i % 8); }
static tex_t frame_fmt(int i, MTLPixelFormat pf, uint8_t bg_r, uint8_t bg_g, uint8_t bg_b) {
    static uint32_t px[W * H];
    static uint16_t px16[W * H * 4];
    int bgra = pf == MTLPixelFormatBGRA8Unorm || pf == MTLPixelFormatBGRA8Unorm_sRGB;
    int p10 = pf == MTLPixelFormatRGB10A2Unorm || pf == MTLPixelFormatBGR10A2Unorm;
    int p16 = pf == MTLPixelFormatRGBA16Unorm;
    for (int y = 0; y < H; y++) for (int x = 0; x < W; x++) {
        int in = y >= Y0 && y < Y0 + SQ && ((x >= square_x(i) && x < square_x(i) + SQ) || (x >= STILL && x < STILL + SQ));
        uint8_t r = in ? 255 : bg_r, g = in ? 255 : bg_g, b = in ? 255 : bg_b;
        if (p16) {
            size_t o = 4 * ((size_t)y * W + x);
            px16[o] = (uint16_t)r * 257u; px16[o + 1] = (uint16_t)g * 257u; px16[o + 2] = (uint16_t)b * 257u; px16[o + 3] = 65535u;
        } else if (p10) {
            uint32_t r10 = ((uint32_t)r * 1023u + 127u) / 255u, g10 = ((uint32_t)g * 1023u + 127u) / 255u, b10 = ((uint32_t)b * 1023u + 127u) / 255u;
            px[y * W + x] = (3u << 30) | (b10 << 20) | (g10 << 10) | r10;
        } else {
            uint32_t c0 = bgra ? b : r, c2 = bgra ? r : b;
            px[y * W + x] = (255u << 24) | (c2 << 16) | ((uint32_t)g << 8) | c0;
        }
    }
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:pf width:W height:H mipmapped:NO];
    d.storageMode = MTLStorageModeShared; d.usage = MTLTextureUsageShaderRead;
    id<MTLTexture> mt = [g_dev newTextureWithDescriptor:d];
    [mt replaceRegion:MTLRegionMake2D(0, 0, W, H) mipmapLevel:0 withBytes:p16 ? (const void *)px16 : (const void *)px bytesPerRow:W * (p16 ? 8 : 4)];
    static uint64_t next_ser = 91001;
    tex_t t = {.magic=MAGIC('T','E','X',0), .serial=next_ser++};
    t.d.width = W; t.d.height = H; t.d.depth = t.d.levels = t.d.samples = 1;
    t.d.target = NVN_TEXTURE_TARGET_2D;
    t.d.format = pf == MTLPixelFormatRGBA8Unorm_sRGB ? NVN_FORMAT_RGBA8_SRGB : pf == MTLPixelFormatBGRA8Unorm_sRGB ? NVN_FORMAT_BGRA8_SRGB :
                 pf == MTLPixelFormatRGB10A2Unorm ? NVN_FORMAT_RGB10A2 : NVN_FORMAT_RGBA8;
    serial_put(t.serial, mt); res_add(mt); res_commit(); return t;
}
static tex_t frame(int i) { return frame_fmt(i, MTLPixelFormatRGBA8Unorm, 0x30, 0x30, 0x30); }
static id<MTLBuffer> readback_buffer(size_t size) {
    id<MTLBuffer> out = [g_dev newBufferWithLength:size options:MTLResourceStorageModeShared];
    if (!out) die("frame generation test: could not allocate %zu readback bytes", size);
    return out;
}
static void read_px_rgb(id<MTLTexture> t, NSUInteger x, NSUInteger y, uint8_t rgb[3]) {
    id<MTLBuffer> out = readback_buffer(4);
    id<MTLCommandBuffer> cb = [g_q commandBuffer]; id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
    [b copyFromTexture:t sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(x, y, 0) sourceSize:MTLSizeMake(1, 1, 1) toBuffer:out destinationOffset:0 destinationBytesPerRow:4 destinationBytesPerImage:4];
    [b endEncoding]; [cb commit]; [cb waitUntilCompleted];
    const uint8_t *p = out.contents;
    int bgra = t.pixelFormat == MTLPixelFormatBGRA8Unorm || t.pixelFormat == MTLPixelFormatBGRA8Unorm_sRGB;
    rgb[0] = bgra ? p[2] : p[0]; rgb[1] = p[1]; rgb[2] = bgra ? p[0] : p[2];
}
static int present_read_rgb(id<MTLTexture> src, MTLPixelFormat out_pf, NSUInteger ow, NSUInteger oh, NSUInteger x, NSUInteger y, double rgb[3]) {
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:out_pf width:ow height:oh mipmapped:NO];
    d.storageMode = MTLStorageModePrivate; d.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite;
    id<MTLTexture> out = [g_dev newTextureWithDescriptor:d];
    if (!out) die("frame generation test: could not allocate %zux%zu output texture", ow, oh);
    int bpp = out_pf == MTLPixelFormatRGBA16Float ? 8 : 4;
    int kind = present_offscreen_wait(src, NULL, out);
    id<MTLBuffer> rb = readback_buffer((size_t)bpp);
    id<MTLCommandBuffer> cb = [g_q commandBuffer]; id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
    [b copyFromTexture:out sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(x, y, 0) sourceSize:MTLSizeMake(1, 1, 1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:(NSUInteger)bpp destinationBytesPerImage:(NSUInteger)bpp];
    [b endEncoding]; [cb commit]; [cb waitUntilCompleted];
    const uint8_t *p = rb.contents;
    if (bpp == 8) { const __fp16 *h = (const __fp16 *)p; for (int c = 0; c < 3; c++) rgb[c] = h[c]; }
    else { int bgra = out_pf == MTLPixelFormatBGRA8Unorm; rgb[0] = bgra ? p[2] : p[0]; rgb[1] = p[1]; rgb[2] = bgra ? p[0] : p[2]; }
    return kind;
}
static void bright_d(id<MTLTexture> t, int d, int *lo, int *hi, int *still) {
    id<MTLBuffer> out = readback_buffer(W * 4);
    id<MTLCommandBuffer> cb = [g_q commandBuffer]; id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
    [b copyFromTexture:t sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, (Y0 + SQ / 2) / d, 0) sourceSize:MTLSizeMake(W / d, 1, 1) toBuffer:out destinationOffset:0 destinationBytesPerRow:W * 4 destinationBytesPerImage:W * 4];
    [b endEncoding]; [cb commit]; [cb waitUntilCompleted];
    const uint8_t *p = out.contents; *lo = *hi = -1; *still = 1;
    for (int x = 0; x < W / d; x++) {
        int on = p[4 * x + 1] > 128;
        if (x < (STILL - 4) / d && on) { if (*lo < 0) *lo = x; *hi = x; }
        if (x >= STILL / d + 1 && x < (STILL + SQ) / d - 1 && !on) *still = 0;
        if ((x == STILL / d - 2 || x == (STILL + SQ) / d + 1) && on) *still = 0;
    }
}
static void bright(id<MTLTexture> t, int *lo, int *hi, int *still) { bright_d(t, 1, lo, hi, still); }
static void copied(void) { snap_commit_wait(g_snap_v); [g_snap_ev waitUntilSignaledValue:g_snap_v timeoutMS:2000]; }
static int last_slot(void) { return (int)((g_snap_next + (uint64_t)g_snap_n - 1) % (uint64_t)g_snap_n); }
@interface TUpdate : NSObject
@property (nonatomic, strong) id<CAMetalDrawable> drawable;
@property (nonatomic) CFTimeInterval targetPresentationTimestamp;
@end
@implementation TUpdate
@end
static double g_t = 100, g_tick_ms;
static uint64_t tick(void) {
    TUpdate *u = [TUpdate new]; u.drawable = [g_test_layer nextDrawable]; u.targetPresentationTimestamp = g_t; g_t += 1 / 60.0;
    uint64_t n = g_present_n; g_present_ser = 0;
    uint64_t t0 = now_ns();
    [[NvMetalDisplayLinkDelegate new] metalDisplayLink:g_test_link needsUpdate:(CAMetalDisplayLinkUpdate *)u];
    g_tick_ms = (now_ns() - t0) / 1e6;
    return g_present_n != n ? g_present_ser : 0;
}
static void steady(int i0, int n) { for (int i = 0; i < n; i++) { tex_t t = frame(i0 + i); present_enqueue(&t, 1 / 30.0, NULL, 0, 0, NULL); copied(); tick(); tick(); } }

static int size_case(void) {
    setenv("DM_FRAMEGEN", "1", 1); setenv("DM_PRESENT_SNAP", "1", 1); setenv("DM_PRESENT_HZ", "0", 1); setenv("DM_PRESENT_LINK", "0", 1); setenv("DM_FRAMEGEN_SCALE", "0.5", 1);
    mtl_init();
    g_test_layer = [CAMetalLayer layer]; g_test_layer.device = g_dev; g_test_layer.drawableSize = CGSizeMake(W, H); g_test_layer.pixelFormat = MTLPixelFormatBGRA8Unorm;
    mtl_present_layer(W, H);
    for (int i = 0; i < 5; i++) { tex_t t = frame(i); present_enqueue(&t, 1 / 30.0, NULL, 0, 0, NULL); mtl_present_flush(); copied(); }
    int k = last_slot(); id<MTLTexture> c = g_snap[k].tex;
    CHECK("size: snapshot at half shown size", c.width == W / 2 && c.height == H / 2);
    CHECK("size: present MetalFX upscaling enabled", fx_mode() == 1);
    int lo, hi, still; int want = (square_x(3) + square_x(4)) / 4;
    CHECK("size: generated frame at half size", g_snap[k].gen_ok && g_snap[k].gen.width == W / 2);
    if (g_snap[k].gen_ok) {
        bright_d(g_snap[k].gen, 2, &lo, &hi, &still);
        printf("size: generated square at %d..%d (halfway %d..%d), still %d\n", lo, hi, want, want + SQ / 2 - 1, still);
        CHECK("size: square is halfway and still square stays", abs(lo - want) <= 2 && abs(hi - (want + SQ / 2 - 1)) <= 2 && still);
    }
    mtl_drain();
    printf("frame generation size: %d checks, %d failed\n", checks, failed); return failed != 0;
}

// Synthetic A/B quality, sharpness, HUD, and GPU-time benchmark ("t_framegen stab")
static int g_sw = 960, g_sh = 540;
static float sb_h(int x, int y) { unsigned h = (unsigned)x * 374761393u + (unsigned)y * 668265263u; h = (h ^ (h >> 13)) * 1274126177u; return (float)((h ^ (h >> 16)) & 0xffff) / 65535.f; }
static float sb_noise(float x, float y, float sc) {
    float fx = x / sc, fy = y / sc; int ix = (int)floorf(fx), iy = (int)floorf(fy); float tx = fx - ix, ty = fy - iy;
    float a = sb_h(ix, iy), b = sb_h(ix + 1, iy), c = sb_h(ix, iy + 1), d = sb_h(ix + 1, iy + 1);
    tx = tx * tx * (3 - 2 * tx); ty = ty * ty * (3 - 2 * ty);
    return (a + (b - a) * tx) * (1 - ty) + (c + (d - c) * tx) * ty;
}
static int sb_shear(void) { static int v = -1; if (v < 0) v = getenv("STAB_SHEAR") != NULL && atoi(getenv("STAB_SHEAR")) != 0; return v; }
static void sb_scene(float ox, float x, float y, float *r, float *g, float *b) {
    float u = x + ox * (sb_shear() ? 0.4f + 1.2f * y / g_sh : 1.0f);
    float n1 = sb_noise(u, y, 64), n2 = sb_noise(u + 1000, y, 12), n3 = sb_noise(u + 2000, y, 3);
    *r = 0.15f + 0.5f * n1 + 0.25f * n3; *g = 0.2f + 0.35f * n2 + 0.3f * n1; *b = 0.1f + 0.3f * n3 + 0.2f * n2;
}
static int sb_hud(int x, int y) { return x >= 40 && x < 300 && y >= 30 && y < 90; }
static int sb_panel(int x, int y) { return x >= g_sw - 300 && x < g_sw - 30 && y >= g_sh - 160 && y < g_sh - 20; }
static int sb_bar(int x, int y) { return ((x / 6) % 3 != 2) && ((y / 10) % 2 == 0) && ((x * 7 + y * 3) % 23 > 5); }
static float g_sb_obj;
static int sb_in_obj(float obj, int x, int y) { float dx = x - (300 + obj), dy = y - (g_sh * 0.55f); return dx * dx + dy * dy < 45 * 45; }
static void sb_pixel(float ox, int x, int y, uint8_t *px) {
    float r, g, b; sb_scene(ox, x, y, &r, &g, &b);
    if (sb_in_obj(g_sb_obj, x, y)) { int u = (int)(x - g_sb_obj); r = ((u / 5 + y / 5) & 1) ? 0.95f : 0.3f; g = 0.2f; b = ((u / 9) & 1) ? 0.9f : 0.1f; }
    if (sb_hud(x, y)) { float v = sb_bar(x, y) ? 0.95f : 0.08f; r = v; g = v * 0.9f; b = 0.2f; }
    else if (sb_panel(x, y)) { if (sb_bar(x, y) && (x % 40) < 30) { r = g = b = 0.9f; } else { r = 0.5f * r + 0.05f; g = 0.5f * g + 0.1f; b = 0.5f * b + 0.25f; } }
    px[0] = (uint8_t)fminf(255, r * 255 + 0.5f); px[1] = (uint8_t)fminf(255, g * 255 + 0.5f); px[2] = (uint8_t)fminf(255, b * 255 + 0.5f); px[3] = 255;
}
static uint8_t *sb_image(float ox) { uint8_t *p = malloc((size_t)g_sw * g_sh * 4); for (int y = 0; y < g_sh; y++) for (int x = 0; x < g_sw; x++) sb_pixel(ox, x, y, p + 4 * ((size_t)y * g_sw + x)); return p; }
static tex_t sb_upload(uint8_t *p, int i) {
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:(NSUInteger)g_sw height:(NSUInteger)g_sh mipmapped:NO];
    d.storageMode = MTLStorageModeShared; d.usage = MTLTextureUsageShaderRead; id<MTLTexture> mt = [g_dev newTextureWithDescriptor:d];
    [mt replaceRegion:MTLRegionMake2D(0, 0, (NSUInteger)g_sw, (NSUInteger)g_sh) mipmapLevel:0 withBytes:p bytesPerRow:(NSUInteger)g_sw * 4]; free(p);
    tex_t t = {.magic=MAGIC('T','E','X',0), .serial=95001+(uint64_t)i}; t.d.width = (uint32_t)g_sw; t.d.height = (uint32_t)g_sh; t.d.depth = t.d.levels = t.d.samples = 1;
    t.d.target = NVN_TEXTURE_TARGET_2D; t.d.format = NVN_FORMAT_RGBA8; serial_put(t.serial, mt); res_add(mt); res_commit(); return t;
}
static tex_t sb_tex(float ox, int i) { return sb_upload(sb_image(ox), i); }
static uint8_t *sb_read(id<MTLTexture> t) {
    size_t nb = (size_t)g_sw * g_sh * 4;
    id<MTLBuffer> out = readback_buffer(nb);
    id<MTLCommandBuffer> cb = [g_q commandBuffer]; id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
    [b copyFromTexture:t sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake((NSUInteger)g_sw, (NSUInteger)g_sh, 1) toBuffer:out destinationOffset:0 destinationBytesPerRow:(NSUInteger)g_sw * 4 destinationBytesPerImage:nb];
    [b endEncoding]; [cb commit]; [cb waitUntilCompleted];
    uint8_t *p = malloc(nb); memcpy(p, out.contents, nb); return p;
}
static double sb_luma(const uint8_t *p, int x, int y) {
    size_t o = 4 * ((size_t)y * g_sw + x);
    return (0.299 * p[o] + 0.587 * p[o + 1] + 0.114 * p[o + 2]) / 255.0;
}
static int stab_case(void) {
    const char *se = getenv("STAB_SIZE"); if (se) sscanf(se, "%dx%d", &g_sw, &g_sh);
    setenv("DM_FRAMEGEN", "1", 1); setenv("DM_PRESENT_SNAP", "1", 1); setenv("DM_PRESENT_HZ", "0", 1); setenv("DM_PRESENT_LINK", "0", 1);
    mtl_init();
    g_test_layer = [CAMetalLayer layer]; g_test_layer.device = g_dev; g_test_layer.drawableSize = CGSizeMake(g_sw, g_sh); g_test_layer.pixelFormat = MTLPixelFormatBGRA8Unorm;
    mtl_present_layer(g_sw, g_sh);
    const char *e = getenv("STAB_SPEEDS"); int sp[2] = {24, 96}; if (e) sscanf(e, "%d,%d", &sp[0], &sp[1]);
    for (int run = 0; run < 2; run++) {
        float off = 0, prev_off = 0, obj = 0, prev_obj = 0;
        double es = 0, eh = 0, ep = 0, fl = 0, eo = 0, ea = 0, eheld = 0, mse_sum = 0, sharp_g = 0, sharp_i = 0;
        double gpus[32]; int ngpu = 0, n = 0, nf = 0; uint8_t *last = NULL;
        for (int i = 0; i < 16; i++) {
            prev_off = off; off += sp[run]; prev_obj = obj; obj += 32;
            g_sb_obj = obj; tex_t t = sb_tex(off, run * 100 + i);
            present_enqueue(&t, 1 / 30.0, NULL, 0, 0, NULL); mtl_present_flush(); copied();
            int k = last_slot(); if (!g_snap[k].gen_ok || i < 5) continue;
            if (g_fg_gpu_last > 0 && ngpu < 32) gpus[ngpu++] = g_fg_gpu_last * 1e3;
            g_sb_obj = obj; uint8_t *cur = sb_image(off); g_sb_obj = prev_obj; uint8_t *prv = sb_image(prev_off);
            g_sb_obj = (obj + prev_obj) / 2; uint8_t *g = sb_read(g_snap[k].gen), *ideal = sb_image((off + prev_off) / 2);
            double s = 0, h = 0, pl = 0, ob = 0, oa = 0, mse = 0, sg = 0, si = 0;
            long ns = 0, nh = 0, np = 0, no = 0, held = 0;
            for (int y = 0; y < g_sh; y++) for (int x = 0; x < g_sw; x++) {
                size_t o = 4 * ((size_t)y * g_sw + x);
                double dr = (g[o] - ideal[o]) / 255.0, dg = (g[o + 1] - ideal[o + 1]) / 255.0, db = (g[o + 2] - ideal[o + 2]) / 255.0;
                double d = (fabs(dr) + fabs(dg) + fabs(db)) / 3.0;
                float dx = x - (300 + g_sb_obj), dy = y - (g_sh * 0.55f); int near = dx * dx + dy * dy < 80 * 80;
                double dc = (fabs(g[o] - cur[o]) + fabs(g[o + 1] - cur[o + 1]) + fabs(g[o + 2] - cur[o + 2])) / (3 * 255.0);
                double dp = (fabs(g[o] - prv[o]) + fabs(g[o + 1] - prv[o + 1]) + fabs(g[o + 2] - prv[o + 2])) / (3 * 255.0);
                double art = fmin(d, fmin(dc, dp));
                if (!near && !sb_hud(x, y) && !sb_panel(x, y) && dc < 1.5 / 255 && d > 3.0 / 255) held++;
                if (near && !sb_hud(x, y) && !sb_panel(x, y)) { ob += d; no++; oa += art; }
                if (sb_hud(x, y)) { h += d; nh++; }
                else if (sb_panel(x, y)) { pl += d; np++; }
                else if (!near && x > 8 && x < g_sw - 8 && y > 8 && y < g_sh - 8) {
                    s += d; mse += (dr * dr + dg * dg + db * db) / 3.0; ns++;
                    double lg = fabs(4 * sb_luma(g, x, y) - sb_luma(g, x - 1, y) - sb_luma(g, x + 1, y) - sb_luma(g, x, y - 1) - sb_luma(g, x, y + 1));
                    double li = fabs(4 * sb_luma(ideal, x, y) - sb_luma(ideal, x - 1, y) - sb_luma(ideal, x + 1, y) - sb_luma(ideal, x, y - 1) - sb_luma(ideal, x, y + 1));
                    sg += lg; si += li;
                }
            }
            eo += ob / no; ea += oa / no; eheld += (double)held / ns;
            es += s / ns; mse_sum += mse / ns; sharp_g += sg / ns; sharp_i += si / ns;
            eh += h / nh; ep += pl / np; n++;
            if (last) {
                double f = 0; long nn = 0;
                for (int y = 30; y < 90; y++) for (int x = 40; x < 300; x++) { size_t o = 4 * ((size_t)y * g_sw + x); f += fabs(g[o] - last[o]) / 255.0; nn++; }
                fl += f / nn; nf++;
            }
            free(cur); free(prv); free(last); last = g; free(ideal);
        }
        free(last);
        for (int a = 1; a < ngpu; a++) { double x = gpus[a]; int b = a - 1; while (b >= 0 && gpus[b] > x) { gpus[b + 1] = gpus[b]; b--; } gpus[b + 1] = x; }
        double gpu_p50 = ngpu ? gpus[ngpu / 2] : 0;
        double psnr = mse_sum > 0 ? 10.0 * log10(1.0 / (mse_sum / n)) : 99.0;
        double sharp = sharp_i > 0 ? sharp_g / sharp_i : 0;
        printf("stab[%dx%d%s] %3d px/f: PSNR %.2f dB, sharpness %.2f, scene_err %.4f, HUD_err %.4f (flicker %.4f), panel_err %.4f, obj_err %.4f (art %.4f), held30 %.1f%%, GPU_p50 %.2f ms\n",
               g_sw, g_sh, sb_shear() ? " shear" : "", sp[run], psnr, sharp, es / n, eh / n, nf ? fl / nf : 0, ep / n, eo / n, ea / n, 100 * eheld / n, gpu_p50);
        g_fg_warm = 0;
    }
    mtl_drain(); return 0;
}

static int bench_case(void) {
    g_sw = 1920; g_sh = 1080;
    const char *se = getenv("STAB_SIZE"); if (se) sscanf(se, "%dx%d", &g_sw, &g_sh);
    setenv("DM_FRAMEGEN", "1", 1); setenv("DM_PRESENT_SNAP", "1", 1); setenv("DM_PRESENT_HZ", "0", 1); setenv("DM_PRESENT_LINK", "0", 1);
    mtl_init();
    g_test_layer = [CAMetalLayer layer]; g_test_layer.device = g_dev; g_test_layer.drawableSize = CGSizeMake(g_sw, g_sh); g_test_layer.pixelFormat = MTLPixelFormatBGRA8Unorm;
    mtl_present_layer(g_sw, g_sh);
    tex_t fr[4];
    for (int i = 0; i < 4; i++) { g_sb_obj = i * 32.0f; fr[i] = sb_tex(i * 48.0f, i); }
    double gpus[120]; int ng = 0;
    for (int i = 0; i < 150; i++) {
        present_enqueue(&fr[i & 3], 1 / 30.0, NULL, 0, 0, NULL); mtl_present_flush(); copied();
        if (i >= 30 && g_fg_gpu_last > 0 && ng < 120) gpus[ng++] = g_fg_gpu_last * 1e3;
    }
    for (int a = 1; a < ng; a++) { double x = gpus[a]; int b = a - 1; while (b >= 0 && gpus[b] > x) { gpus[b + 1] = gpus[b]; b--; } gpus[b + 1] = x; }
    printf("bench[%dx%d] n=%d: GPU p50 %.3f ms, p95 %.3f ms, max %.3f ms\n",
           g_sw, g_sh, ng, ng ? gpus[ng / 2] : 0, ng ? gpus[(ng * 95) / 100] : 0, ng ? gpus[ng - 1] : 0);
    mtl_drain(); return 0;
}

// A 32-pixel grating moves right 40 pixels. Its quarter-size luma aliases to an
// 8-pixel move (opposite phase at halfway). A fine marker alternates from bar to
// bar and cancels over four rows, so the full-resolution match can disambiguate.
static uint8_t grating(int x, int y, int dx) {
    if (y < 64) return (x & 8) ? 235 : 20;   // still overlay
    unsigned u = (unsigned)(x - dx);
    int marker = ((u >> 5) ^ (y >> 1)) & 1 ? 8 : -8;
    return (uint8_t)(128 + lround(92 * sin((u & 31) * M_PI / 16)) + marker);
}

static int motion_case(void) {
    setenv("DM_FRAMEGEN", "1", 1); setenv("DM_FRAMEGEN_MOTION", "1", 1);
    setenv("DM_PRESENT_SNAP", "1", 1); setenv("DM_PRESENT_HZ", "0", 1); setenv("DM_PRESENT_LINK", "0", 1);
    mtl_init();
    g_test_layer = [CAMetalLayer layer]; g_test_layer.device = g_dev; g_test_layer.drawableSize = CGSizeMake(g_sw, g_sh); g_test_layer.pixelFormat = MTLPixelFormatBGRA8Unorm;
    mtl_present_layer(g_sw, g_sh);
    tex_t frames[8];   // 8 * 40 is a multiple of the marked grating's 64-pixel period
    for (int i = 0; i < 8; i++) {
        uint8_t *p = malloc((size_t)g_sw * g_sh * 4);
        for (int y = 0; y < g_sh; y++) for (int x = 0; x < g_sw; x++) {
            uint8_t *q = p + 4 * (y * g_sw + x);
            q[0] = q[1] = q[2] = grating(x, y, 40 * i); q[3] = 255;
        }
        frames[i] = sb_upload(p, i);
    }
    // Half-size current-to-previous motion in a padded allocation. Supply motion
    // behind the HUD as well: the generator must preserve the overlay itself.
    int w = g_sw / 2, h = g_sh / 2;
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRG16Float width:w + 32 height:h + 16 mipmapped:NO];
    d.storageMode = MTLStorageModeShared; d.usage = MTLTextureUsageShaderRead;
    id<MTLTexture> mv = [g_dev newTextureWithDescriptor:d];
    __fp16 *v = calloc(d.width * d.height * 2, sizeof *v);
    for (int y = 0; y < h; y++) for (int x = 0; x < w; x++) v[2 * ((y + 8) * d.width + x + 16)] = -20;
    [mv replaceRegion:MTLRegionMake2D(0, 0, d.width, d.height) mipmapLevel:0 withBytes:v bytesPerRow:4 * d.width];
    free(v); res_add(mv); res_commit();
    enum { BASE, GAME, MISSING, RESET, REVERSED, STALE, RESIZED, CASES };
    double copy_ms = 0;
    int copies = 0;
    double error[CASES] = {0}; uint64_t seq = 0;
    for (int run = 0; run < CASES; run++) {
        int n = run <= GAME ? 20 : 4;
        double gpu[16]; int ng = 0;
        for (int i = 0; i < n; i++) { @autoreleasepool {
            __attribute__((objc_precise_lifetime)) id<MTL4CommandAllocator> alloc = nil;
            __block double copy_time = 0;
            dispatch_semaphore_t done = dispatch_semaphore_create(0);
            mtl_set_frame(++seq);
            if (run != BASE && !(run == MISSING && i == n - 1)) {
                alloc = [g_dev newCommandAllocator];
                id<MTL4CommandBuffer> cb = [g_dev newCommandBuffer];
                [cb beginCommandBufferWithAllocator:alloc];
                fg_motion_capture(cb, mv, 16, 8, w, h, run == REVERSED ? -1 : 1, 1, g_sw + (run == RESIZED && i == n - 1), g_sh, run == RESET && i == n - 1);
                cb_end(cb, nil);
                MTL4CommitOptions *opts = [MTL4CommitOptions new];
                [opts addFeedbackHandler:^(id<MTL4CommitFeedback> f) {
                    copy_time = f.error ? -1 : (f.GPUEndTime - f.GPUStartTime) * 1e3;
                    dispatch_semaphore_signal(done);
                }];
                os_unfair_lock_lock(&g_res_commit_mu); [g_q4 commit:&cb count:1 options:opts]; os_unfair_lock_unlock(&g_res_commit_mu);
                if (run == STALE && i == n - 1) mtl_set_frame(++seq);
            }
            present_enqueue(&frames[i & 7], 1 / 30.0, NULL, 0, 0, NULL); mtl_present_flush(); copied();
            int k = last_slot();
            if (alloc) {
                if (dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC)) || copy_time < 0)
                    die("motion copy timed out or failed");
                if (i >= 4) { copy_ms += copy_time; copies++; }
            }
            if (i >= 4 && g_snap[k].gen_ok && g_fg_heap) {
                NSData *r = [g_fg_heap resolveCounterRange:NSMakeRange(2 * k, 2)]; const uint64_t *ts = r.bytes;
                if (ts && ts[1] > ts[0]) gpu[ng++] = (ts[1] - ts[0]) * 1e3 / [g_dev queryTimestampFrequency];
            }
        } }
        if (ng) {
            for (int i = 1; i < ng; i++) { double x = gpu[i]; int j = i; while (j && gpu[j - 1] > x) { gpu[j] = gpu[j - 1]; j--; } gpu[j] = x; }
            printf("motion %s %dx%d synthesis only (excludes capture), n=%d GPU p50 %.3f ms\n", run == BASE ? "image" : "game", g_sw, g_sh, ng, gpu[ng / 2]);
        }
        int k = last_slot();
        CHECK("grating: halfway frame produced", g_snap[k].gen_ok);
        if (!g_snap[k].gen_ok) continue;
        uint8_t *got = sb_read(g_snap[k].gen); int hud = 0, count = 0;
        for (int y = 0; y < g_sh; y++) for (int x = 64; x < g_sw - 64; x++) {
            int delta = abs(got[4 * (y * g_sw + x)] - grating(x, y, 40 * (n - 1) - 20));
            if (y < 64) hud += delta;
            if (y >= 96) { error[run] += delta; count++; }
        }
        free(got); error[run] /= 255.0 * count;
        CHECK("grating: still overlay stays exact", !hud);
    }
    if (copies) printf("motion copy command buffer mean %.3f ms (%d samples)\n", copy_ms / copies, copies);
    CHECK("stale motion or output size mismatch uses image motion", fabs(error[BASE] - error[STALE]) < 0.001 && fabs(error[BASE] - error[RESIZED]) < 0.001);
    printf("grating midpoint MAE: image %.5f, game %.5f, missing %.5f, reset %.5f, reversed %.5f\n",
           error[BASE], error[GAME], error[MISSING], error[RESET], error[REVERSED]);
    CHECK("game motion resolves the ambiguous pan", error[GAME] < 0.03 && error[GAME] < error[BASE] * 0.25);
    CHECK("missing or reset motion does not reuse a previous map", fabs(error[BASE] - error[MISSING]) < 0.001 && fabs(error[BASE] - error[RESET]) < 0.001);
    CHECK("motion contradicted by the image is rejected", fabs(error[BASE] - error[REVERSED]) < 0.01);
    mtl_drain();
    printf("frame generation motion: %d checks, %d failed\n", checks, failed); return failed != 0;
}

int main(int argc, char **argv) { @autoreleasepool {
    if (argc > 1 && !strcmp(argv[1], "motion")) return motion_case();
    if (argc > 1 && !strcmp(argv[1], "size")) return size_case();
    if (argc > 1 && !strcmp(argv[1], "stab")) return stab_case();
    if (argc > 1 && !strcmp(argv[1], "bench")) return bench_case();
    alarm(90); if (setvbuf(stdout, NULL, _IONBF, 0)) return 2;
    setenv("DM_FRAMEGEN", "1", 1); setenv("DM_PRESENT_SNAP", "1", 1); setenv("DM_PRESENT_HZ", "0", 1); setenv("DM_PRESENT_LINK", "0", 1);
    mtl_init();
    g_test_layer = [CAMetalLayer layer]; g_test_layer.device = g_dev; g_test_layer.drawableSize = CGSizeMake(W, H); g_test_layer.pixelFormat = MTLPixelFormatBGRA8Unorm;
    mtl_present_layer(W, H);
    CHECK("frame generation on", fg_on());
    CHECK("snapshots on with a ring of 3", mtl_snap_on() && g_snap_n == 3);
    int ok[6];
    for (int i = 0; i < 6; i++) {
        tex_t t = frame(i); present_enqueue(&t, 1 / 30.0, NULL, 0, 0, NULL); mtl_present_flush(); copied();
        int k = last_slot(); ok[i] = g_snap[k].gen_ok;
        if (i == 5) CHECK("queued present carries its generated frame", g_pq[(g_pq_in - 1) % PQ].gen == g_snap[k].gen_serial && g_snap[k].gen_serial);
        if (!ok[i]) continue;
        int lo, hi, still; bright(g_snap[k].gen, &lo, &hi, &still); int want = (square_x(i - 1) + square_x(i)) / 2;
        printf("present %d: generated square at %d..%d (halfway %d..%d), still square %s\n", i, lo, hi, want, want + SQ - 1, still ? "in place" : "moved");
        CHECK("moving square is halfway", abs(lo - want) <= 2 && abs(hi - (want + SQ - 1)) <= 2);
        CHECK("still square stays", still);
    }
    CHECK("generates from the second present on", !ok[0] && ok[1] && ok[2] && ok[3] && ok[4] && ok[5]);
    { tex_t t = frame(6); present_enqueue(&t, 1 / 60.0, NULL, 0, 0, NULL); mtl_present_flush(); copied(); }
    CHECK("none for a present of one tick", !g_snap[last_slot()].gen_ok && !g_pq[(g_pq_in - 1) % PQ].gen);
    for (int i = 7; i < 10; i++) { tex_t t = frame(i); present_enqueue(&t, 1 / 30.0, NULL, 0, 0, NULL); mtl_present_flush(); copied(); ok[i - 7] = g_snap[last_slot()].gen_ok; }
    CHECK("after one-tick present, generation resumes cleanly", ok[0] && ok[1] && ok[2]);

    pthread_mutex_lock(&g_pq_mu); g_link_owns_layer = 1; pthread_mutex_unlock(&g_pq_mu);
    // A display link takes over its layer's drawables. Keep tick() in control of g_test_layer.
    CAMetalLayer *link_layer = [CAMetalLayer layer]; link_layer.device = g_dev;
    g_test_link = [[CAMetalDisplayLink alloc] initWithMetalLayer:link_layer];
    g_dm_present_link = 1; g_link_started = 1;
    for (int i = 0; i < 4; i++) tick();
    CHECK("link runs at 60 Hz", mtl_link_rate() == 60 && g_link_vperiod == 0);
    int order = 1, paused = 1;
    for (int i = 10; i < 16; i++) {
        tex_t t = frame(i); present_enqueue(&t, 1 / 30.0, NULL, 0, 0, NULL); copied();
        int k = last_slot(); uint64_t gen = g_snap[k].gen_ok ? g_snap[k].gen_serial : 0, own = g_snap[k].serial;
        uint64_t a = tick(), b = tick();
        printf("present %d: ticks showed %llx %llx (generated %llx, own %llx)\n", i, (unsigned long long)a, (unsigned long long)b, (unsigned long long)gen, (unsigned long long)own);
        if (i < 13) paused &= a == own && !b;
        else order &= gen && a == gen && b == own;
    }
    CHECK("after wait, own pictures until three come in time", paused);
    CHECK("each present in time: generated frame then own picture", order);
    CHECK("then held", !tick());

    steady(40, 3);
    tex_t t1 = frame(14); present_enqueue(&t1, 1 / 30.0, NULL, 0, 0, NULL); copied();
    uint64_t g1 = g_snap[last_slot()].gen_serial, a = tick(); g_t += 1 / 60.0;
    tex_t t2 = frame(15); present_enqueue(&t2, 1 / 30.0, NULL, 0, 0, NULL); copied();
    uint64_t g2 = g_snap[last_slot()].gen_serial, late = g_fg_late, b = tick();
    CHECK("missed tick skips stale owed picture for next present", a == g1 && b == g2 && g_fg_late == late + 1);
    tick(); tick();

    tex_t t3 = frame(16); present_enqueue(&t3, 1 / 60.0, NULL, 0, 0, NULL); copied();
    uint64_t own = g_snap[last_slot()].serial;
    CHECK("one-tick present shows its own picture", tick() == own && !tick());

    steady(30, 4); tick();
    uint64_t late_show[4], late_own[4], late_gen[4];
    for (int i = 0; i < 4; i++) {
        tex_t t = frame(34 + i); present_enqueue(&t, 1 / 30.0, NULL, 0, 0, NULL); copied();
        late_own[i] = g_snap[last_slot()].serial; late_gen[i] = g_snap[last_slot()].gen_ok ? g_snap[last_slot()].gen_serial : 0;
        late_show[i] = tick(); tick();
    }
    CHECK("late present pauses generated frames until three come in time", late_show[0] == late_own[0] && late_show[1] == late_own[1] && late_show[2] == late_own[2] && late_gen[3] && late_show[3] == late_gen[3]);

    tex_t b1 = frame(36), b2 = frame(37);
    present_enqueue(&b1, 1 / 30.0, NULL, 0, 0, NULL); copied(); uint64_t gen_b1 = g_snap[last_slot()].gen_ok ? g_snap[last_slot()].gen_serial : 0, own_b1 = g_snap[last_slot()].serial;
    present_enqueue(&b2, 1 / 30.0, NULL, 0, 0, NULL); copied(); uint64_t gen_b2 = g_snap[last_slot()].gen_ok ? g_snap[last_slot()].gen_serial : 0;
    uint64_t sb1 = tick(), ob1 = tick(), sb2 = tick(); tick();
    CHECK("one newer present waiting: generated frames go on", gen_b1 && sb1 == gen_b1 && ob1 == own_b1 && gen_b2 && sb2 == gen_b2);

    tex_t c1 = frame(38), c2 = frame(39), c3 = frame(40);
    present_enqueue(&c1, 1 / 30.0, NULL, 0, 0, NULL); copied();
    present_enqueue(&c2, 1 / 30.0, NULL, 0, 0, NULL); copied(); uint64_t own_c2 = g_snap[last_slot()].serial;
    present_enqueue(&c3, 1 / 30.0, NULL, 0, 0, NULL); copied(); uint64_t own_c3 = g_snap[last_slot()].serial;
    uint64_t behind0 = g_fg_paused_behind, sc2 = tick(); tick(); uint64_t sc3 = tick(); tick();
    CHECK("older present dropped: taken and next show own pictures", sc2 == own_c2 && (sc3 == own_c3 || sc3 == c3.serial) && g_fg_paused_behind == behind0 + 1);

    steady(17, 3);
    tex_t t4 = frame(20); present_enqueue(&t4, 1 / 30.0, NULL, 0, 0, NULL); copied();
    uint64_t g4 = g_snap[last_slot()].gen_ok ? g_snap[last_slot()].gen_serial : 0, own4 = g_snap[last_slot()].serial;
    id<MTLSharedEvent> gate = [g_dev newSharedEvent]; [g_q4 waitForEvent:gate value:1];
    uint64_t ga = tick(), gb = tick(); double ms = g_tick_ms;
    CHECK("picture after generated frame does not wait for GPU", g4 && ga == g4 && gb == own4 && ms < 50);
    gate.signaledValue = 1;
    CHECK("synthesis GPU time is measured", g_fg_gpu_last > 2e-5 && g_fg_gpu_last < 1);
    printf("last synthesis GPU time: %.3f ms\n", g_fg_gpu_last * 1e3);

    // Non-blocking snapshot ring slot release (#2582): slot freed once present tk+1 is taken, before GPU finishes it
    for (int i = 0; i < 4; i++) tick();
    steady(40, 3);
    tex_t p1 = frame(43); present_enqueue(&p1, 1 / 30.0, NULL, 0, 0, NULL); copied(); tick(); tick();
    tex_t p2 = frame(44); present_enqueue(&p2, 1 / 30.0, NULL, 0, 0, NULL); copied();
    id<MTLSharedEvent> gate2 = [g_dev newSharedEvent]; [g_q4 waitForEvent:gate2 value:1];
    uint64_t q2 = tick(); tick();
    tex_t p3 = frame(45); present_enqueue(&p3, 1 / 30.0, NULL, 0, 0, NULL);
    uint64_t n4 = g_snap_next;
    dispatch_semaphore_t acq = dispatch_semaphore_create(0);
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ mtl_snap_acquire_wait(); dispatch_semaphore_signal(acq); });
    int acquired = !dispatch_semaphore_wait(acq, dispatch_time(DISPATCH_TIME_NOW, 200 * NSEC_PER_MSEC));
    tex_t p4 = frame(46); present_enqueue(&p4, 1 / 30.0, NULL, 0, 0, NULL);
    int snapped = g_snap_next == n4 + 1;
    CHECK("ring slot free once next present is taken, before GPU completes it", q2 && acquired && snapped);
    gate2.signaledValue = 1; if (!acquired) dispatch_semaphore_wait(acq, DISPATCH_TIME_FOREVER);
    copied();

    // Scratch-texture retirement across resizes & g_snap_res telemetry: old fgw_* textures stay resident while in flight on g_q4, then leave g_snap_res once g_snap_ev advances.
    {
        for (int i = 0; i < 4; i++) tick();
        g_test_layer.drawableSize = CGSizeMake(W, H);
        for (int i = 0; i < 4; i++) { tex_t t = frame(50 + i); present_enqueue(&t, 1 / 30.0, NULL, 0, 0, NULL); copied(); tick(); tick(); }
        id<MTLTexture> old_msel = g_fgw_msel, old_mv0 = g_fgw_mv[0];
        id<MTLSharedEvent> gate_r = [g_dev newSharedEvent];
        [g_q4 waitForEvent:gate_r value:1];
        tex_t tr0 = frame(54); present_enqueue(&tr0, 1 / 30.0, NULL, 0, 0, NULL); tick(); tick();
        g_test_layer.drawableSize = CGSizeMake(W / 2, H / 2);
        tex_t tr1 = frame(55); present_enqueue(&tr1, 1 / 30.0, NULL, 0, 0, NULL); tick(); tick();
        int held_in_flight = old_msel && old_mv0 && g_fgw_msel != old_msel &&
                             [g_snap_res containsAllocation:old_msel] && [g_snap_res containsAllocation:old_mv0] &&
                             g_fgw_retire_n >= 1;
        CHECK("resize: old fgw scratch textures stay resident in g_snap_res while previous snapshot is in flight", held_in_flight);
        gate_r.signaledValue = 1;
        copied();
        tex_t tr2 = frame(56); present_enqueue(&tr2, 1 / 30.0, NULL, 0, 0, NULL); copied(); tick(); tick();
        CHECK("resize: old fgw scratch textures leave g_snap_res after g_snap_ev completes",
              ![g_snap_res containsAllocation:old_msel] && ![g_snap_res containsAllocation:old_mv0] &&
              g_fgw_retire_n == 0 && [g_snap_res containsAllocation:g_fgw_msel]);
        g_test_layer.drawableSize = CGSizeMake(W, H);
        for (int i = 0; i < 6; i++) { tex_t t = frame(57 + i); present_enqueue(&t, 1 / 30.0, NULL, 0, 0, NULL); copied(); tick(); tick(); }
        NSUInteger steady_count = g_snap_res.allocationCount;
        g_test_layer.drawableSize = CGSizeMake(W / 2, H / 2);
        for (int i = 0; i < 6; i++) { tex_t t = frame(63 + i); present_enqueue(&t, 1 / 30.0, NULL, 0, 0, NULL); copied(); tick(); tick(); }
        g_test_layer.drawableSize = CGSizeMake(W, H);
        for (int i = 0; i < 6; i++) { tex_t t = frame(69 + i); present_enqueue(&t, 1 / 30.0, NULL, 0, 0, NULL); copied(); tick(); tick(); }
        uint64_t snap_alloc = atomic_load_explicit(&g_snap_res_alloc_bytes, memory_order_relaxed);
        char rbuf[512]; mtl_res_stats(rbuf, sizeof rbuf);
        CHECK("resize: g_snap_res allocation count stays exact across resizes and telemetry tracks g_snap_res.allocatedSize",
              g_snap_res.allocationCount <= steady_count + SNAP_MAX && g_fgw_retire_n == 0 &&
              snap_alloc > 0 && snap_alloc == (uint64_t)g_snap_res.allocatedSize && strstr(rbuf, "snapshots)") != NULL);
    }

    // Smaller screen and crops
    for (int i = 0; i < 4; i++) tick();
    g_test_layer.drawableSize = CGSizeMake(W / 2, H / 2);
    const int whole_crop[4] = {0, 0, W, H};
    for (int i = 21; i < 26; i++) { tex_t t = frame(i); present_enqueue(&t, 1 / 30.0, whole_crop, 0, 0, NULL); copied(); tick(); tick(); }
    CHECK("snapshot holding crop is shown whole", !g_pq[(g_pq_in - 1) % PQ].crop[2] && !g_pq[(g_pq_in - 1) % PQ].crop[3]);
    int k5 = last_slot(); id<MTLTexture> half = g_snap[k5].tex;
    CHECK("snapshot is at shown size", half.width == W / 2 && half.height == H / 2 && g_snap[k5].gen_ok && g_snap[k5].gen.width == W / 2);
    {
        int lo, hi, still; bright_d(g_snap[k5].tex, 2, &lo, &hi, &still);
        CHECK("half-size own picture is scaled cleanly", abs(lo - square_x(25) / 2) <= 1 && abs(hi - ((square_x(25) + SQ) / 2 - 1)) <= 1 && still);
        bright_d(g_snap[k5].gen, 2, &lo, &hi, &still); int want = (square_x(24) + square_x(25)) / 4;
        CHECK("half-size generated frame has square halfway", abs(lo - want) <= 2 && abs(hi - (want + SQ / 2 - 1)) <= 2 && still);
    }

    const int right[4] = {W / 2, 0, W / 2, H};
    for (int i = 26; i < 28; i++) { tex_t t = frame(i); present_enqueue(&t, 1 / 30.0, right, 0, 0, NULL); copied(); tick(); tick(); }
    {
        int k6 = last_slot(); id<MTLTexture> c = g_snap[k6].tex;
        id<MTLBuffer> out = [g_dev newBufferWithLength:c.width * 4 options:MTLResourceStorageModeShared];
        id<MTLCommandBuffer> cb = [g_q commandBuffer]; id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
        [b copyFromTexture:c sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, (Y0 + SQ / 2) * c.height / H, 0) sourceSize:MTLSizeMake(c.width, 1, 1) toBuffer:out destinationOffset:0 destinationBytesPerRow:c.width * 4 destinationBytesPerImage:c.width * 4];
        [b endEncoding]; [cb commit]; [cb waitUntilCompleted];
        const uint8_t *p = out.contents; int a0 = -1, z0 = -1; for (int x = 0; x < (int)c.width; x++) if (p[4 * x + 1] > 128) { if (a0 < 0) a0 = x; z0 = x; }
        double sc = (double)c.width / (W / 2); int wa = (int)lround((STILL - W / 2) * sc), wz = (int)lround((STILL + SQ - W / 2) * sc) - 1;
        CHECK("cropped picture copied alone at shown size", c.width == (NSUInteger)lround(H / 2.0 * (W / 2) / H) && c.height == H / 2 && abs(a0 - wa) <= 1 && abs(z0 - wz) <= 1);
    }

    g_test_layer.drawableSize = CGSizeMake(W, H);
    for (int i = 28; i < 32; i++) { tex_t t = frame(i); present_enqueue(&t, 1 / 30.0, right, 0, 0, NULL); copied(); tick(); tick(); }
    {
        int k7 = last_slot(); id<MTLTexture> c = g_snap[k7].tex;
        id<MTLBuffer> out = [g_dev newBufferWithLength:c.width * 4 options:MTLResourceStorageModeShared];
        id<MTLCommandBuffer> cb = [g_q commandBuffer]; id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
        [b copyFromTexture:c sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, Y0 + SQ / 2, 0) sourceSize:MTLSizeMake(c.width, 1, 1) toBuffer:out destinationOffset:0 destinationBytesPerRow:c.width * 4 destinationBytesPerImage:c.width * 4];
        [b endEncoding]; [cb commit]; [cb waitUntilCompleted];
        const uint8_t *p = out.contents; int a0 = -1, z0 = -1; for (int x = 0; x < (int)c.width; x++) if (p[4 * x + 1] > 128) { if (a0 < 0) a0 = x; z0 = x; }
        CHECK("crop shown at its size is copied 1:1 and shown whole", c.width == W / 2 && c.height == H && a0 == square_x(31) - W / 2 && z0 == STILL + SQ - W / 2 - 1 && g_snap[k7].gen_ok && !g_pq[(g_pq_in - 1) % PQ].crop[2]);
    }
    // sRGB swapchains (#3622): 1:1 copy, downscaled fg_scale, SDR/MetalFX/HDR presentation transfer function, format transition, and unsupported-format RED_ONCE
    g_test_layer.drawableSize = CGSizeMake(W, H);
    {
        const uint8_t bg[3] = {128, 96, 64};   // non-trivial sRGB codes: hardware decode without re-encode would drop them to ~(55, 30, 13)
        for (int i = 0; i < 4; i++) tick();
        // Warm-up transition matching #3622: RGB10A2Unorm (90) -> RGBA8Unorm_sRGB (71)
        {
            tex_t t90 = frame_fmt(0, MTLPixelFormatRGB10A2Unorm, bg[0], bg[1], bg[2]);
            present_enqueue(&t90, 1 / 30.0, NULL, 0, 0, NULL); copied(); tick(); tick();
            tex_t t71a = frame_fmt(1, MTLPixelFormatRGBA8Unorm_sRGB, bg[0], bg[1], bg[2]);
            present_enqueue(&t71a, 1 / 30.0, NULL, 0, 0, NULL); copied();
            int ok_first = g_snap[last_slot()].gen_ok;
            tick(); tick();
            tex_t t71b = frame_fmt(2, MTLPixelFormatRGBA8Unorm_sRGB, bg[0], bg[1], bg[2]);
            present_enqueue(&t71b, 1 / 30.0, NULL, 0, 0, NULL); copied();
            int k = last_slot();
            CHECK("sRGB: format 90 -> 71 skips mismatch frame then synthesizes on next sRGB frame",
                  !ok_first && g_snap[k].tex.pixelFormat == MTLPixelFormatRGBA8Unorm && g_snap[k].gen_ok && g_snap[k].gen.pixelFormat == MTLPixelFormatRGBA8Unorm);
            tick(); tick();
        }
        // Steady RGBA8Unorm_sRGB 1:1 synthesis + transfer-function preservation across snapshot, generated frame, SDR, MetalFX, and HDR BT.2446
        for (int i = 3; i < 6; i++) {
            tex_t t = frame_fmt(i, MTLPixelFormatRGBA8Unorm_sRGB, bg[0], bg[1], bg[2]);
            present_enqueue(&t, 1 / 30.0, NULL, 0, 0, NULL); copied(); tick(); tick();
        }
        int ks = last_slot();
        CHECK("sRGB RGBA8: normalized to RGBA8Unorm and generates halfway frame",
              g_snap[ks].tex.pixelFormat == MTLPixelFormatRGBA8Unorm && g_snap[ks].gen_ok && g_snap[ks].gen.pixelFormat == MTLPixelFormatRGBA8Unorm);
        if (g_snap[ks].gen_ok) {
            int lo, hi, still; bright(g_snap[ks].gen, &lo, &hi, &still); int want = (square_x(4) + square_x(5)) / 2;
            CHECK("sRGB RGBA8: moving square is halfway and still square stays", abs(lo - want) <= 2 && abs(hi - (want + SQ - 1)) <= 2 && still);
            uint8_t st[3], sg[3]; read_px_rgb(g_snap[ks].tex, 8, 8, st); read_px_rgb(g_snap[ks].gen, 8, 8, sg);
            CHECK("sRGB RGBA8: 1:1 snapshot and generated frame preserve sRGB codes",
                  abs(st[0] - bg[0]) <= 1 && abs(st[1] - bg[1]) <= 1 && abs(st[2] - bg[2]) <= 1 &&
                  abs(sg[0] - bg[0]) <= 1 && abs(sg[1] - bg[1]) <= 1 && abs(sg[2] - bg[2]) <= 1);
            double sdr_t[3], sdr_g[3];
            int kt = present_read_rgb(g_snap[ks].tex, MTLPixelFormatBGRA8Unorm, W, H, 8, 8, sdr_t);
            int kg = present_read_rgb(g_snap[ks].gen, MTLPixelFormatBGRA8Unorm, W, H, 8, 8, sdr_g);
            CHECK("sRGB RGBA8: SDR presentation matches sRGB codes for snapshot and generated frame",
                  kt && kg &&
                  fabs(sdr_t[0] - bg[0]) <= 2 && fabs(sdr_t[1] - bg[1]) <= 2 && fabs(sdr_t[2] - bg[2]) <= 2 &&
                  fabs(sdr_g[0] - bg[0]) <= 2 && fabs(sdr_g[1] - bg[1]) <= 2 && fabs(sdr_g[2] - bg[2]) <= 2);
            if ([MTLFXSpatialScalerDescriptor supportsMetal4FX:g_dev]) {
                int old_fx = g_fx_mode; g_fx_mode = 1;
                double fx_g[3]; int kfx = present_read_rgb(g_snap[ks].gen, MTLPixelFormatBGRA8Unorm, W * 2, H * 2, 16, 16, fx_g);
                g_fx_mode = old_fx;
                CHECK("sRGB RGBA8: MetalFX upscaled presentation of generated frame preserves sRGB codes",
                      kfx == PRESENT_METALFX && fabs(fx_g[0] - bg[0]) <= 2 && fabs(fx_g[1] - bg[1]) <= 2 && fabs(fx_g[2] - bg[2]) <= 2);
            }
            // HDR BT.2446 at headroom 1.0 reduces to srgb_eotf: (128, 96, 64)/255 -> linear (0.21586, 0.11697, 0.05127)
            double old_peak = g_hdr_test_peak; g_hdr_test_peak = 1.0;
            double hdr_t[3], hdr_g[3];
            int ht = present_read_rgb(g_snap[ks].tex, MTLPixelFormatRGBA16Float, W, H, 8, 8, hdr_t);
            int hg = present_read_rgb(g_snap[ks].gen, MTLPixelFormatRGBA16Float, W, H, 8, 8, hdr_g);
            g_hdr_test_peak = old_peak;
            CHECK("sRGB RGBA8: HDR ROUTE_ITM decodes snapshot and generated frame identically",
                  ht && hg &&
                  fabs(hdr_t[0] - 0.21586) <= 0.004 && fabs(hdr_t[1] - 0.11697) <= 0.004 && fabs(hdr_t[2] - 0.05127) <= 0.004 &&
                  fabs(hdr_g[0] - hdr_t[0]) <= 0.004 && fabs(hdr_g[1] - hdr_t[1]) <= 0.004 && fabs(hdr_g[2] - hdr_t[2]) <= 0.004);
        }
        // BGRA8Unorm_sRGB: normalized to BGRA8Unorm with channel order and transfer function preserved
        for (int i = 0; i < 4; i++) {
            tex_t t = frame_fmt(i, MTLPixelFormatBGRA8Unorm_sRGB, bg[0], bg[1], bg[2]);
            present_enqueue(&t, 1 / 30.0, NULL, 0, 0, NULL); copied(); tick(); tick();
        }
        int kb = last_slot();
        CHECK("sRGB BGRA8: normalized to BGRA8Unorm and generates halfway frame",
              g_snap[kb].tex.pixelFormat == MTLPixelFormatBGRA8Unorm && g_snap[kb].gen_ok && g_snap[kb].gen.pixelFormat == MTLPixelFormatBGRA8Unorm);
        if (g_snap[kb].gen_ok) {
            int lo, hi, still; bright(g_snap[kb].gen, &lo, &hi, &still); int want = (square_x(2) + square_x(3)) / 2;
            double sdr_b[3]; int kbs = present_read_rgb(g_snap[kb].gen, MTLPixelFormatBGRA8Unorm, W, H, 8, 8, sdr_b);
            CHECK("sRGB BGRA8: moving square halfway and SDR channels match (no R/B swap or gamma shift)",
                  abs(lo - want) <= 2 && abs(hi - (want + SQ - 1)) <= 2 && still && kbs &&
                  fabs(sdr_b[0] - bg[0]) <= 2 && fabs(sdr_b[1] - bg[1]) <= 2 && fabs(sdr_b[2] - bg[2]) <= 2);
        }
        // Downscaled RGBA8Unorm_sRGB through fg_scale: must sample raw sRGB bytes, not hardware-decoded linear
        g_test_layer.drawableSize = CGSizeMake(W / 2, H / 2);
        for (int i = 0; i < 4; i++) {
            tex_t t = frame_fmt(i, MTLPixelFormatRGBA8Unorm_sRGB, bg[0], bg[1], bg[2]);
            present_enqueue(&t, 1 / 30.0, NULL, 0, 0, NULL); copied(); tick(); tick();
        }
        int kd = last_slot();
        CHECK("sRGB downscaled: fg_scale produces half-size RGBA8Unorm snapshot and generated frame",
              g_snap[kd].tex.width == W / 2 && g_snap[kd].tex.pixelFormat == MTLPixelFormatRGBA8Unorm && g_snap[kd].gen_ok && g_snap[kd].gen.width == W / 2);
        if (g_snap[kd].gen_ok) {
            int lo, hi, still; bright_d(g_snap[kd].gen, 2, &lo, &hi, &still); int want = (square_x(2) + square_x(3)) / 4;
            uint8_t st[3], sg[3]; read_px_rgb(g_snap[kd].tex, 4, 4, st); read_px_rgb(g_snap[kd].gen, 4, 4, sg);
            CHECK("sRGB downscaled: halfway square and sRGB codes preserved without double-gamma darkening",
                  abs(lo - want) <= 2 && abs(hi - (want + SQ / 2 - 1)) <= 2 && still &&
                  abs(st[0] - bg[0]) <= 1 && abs(st[1] - bg[1]) <= 1 && abs(st[2] - bg[2]) <= 1 &&
                  abs(sg[0] - bg[0]) <= 1 && abs(sg[1] - bg[1]) <= 1 && abs(sg[2] - bg[2]) <= 1);
        }
        // Unsupported non-sRGB format (RGBA16Unorm): logs RED_ONCE(188) instead of failing silently
        g_test_layer.drawableSize = CGSizeMake(W, H);
        int red_before = g_red_once[188];
        for (int i = 0; i < 2; i++) {
            tex_t t = frame_fmt(i, MTLPixelFormatRGBA16Unorm, bg[0], bg[1], bg[2]);
            present_enqueue(&t, 1 / 30.0, NULL, 0, 0, NULL); copied(); tick(); tick();
        }
        CHECK("unsupported format: skips synthesis and logs RED_ONCE(188)", !g_snap[last_slot()].gen_ok && g_red_once[188] > red_before);
    }
    // Periodic tilted stairs under camera rotation (#3904): 5-level pyramid (1024x576, 64 px/texel at top=4)
    // with 84 px step period (< 128 px Nyquist of level 4) rotating ~30 px/frame near the sides.
    // Box downsampling + integer-only coarsest search aliases the steps into multi-texel slides and stamps
    // dark riser blocks onto bright treads (and vice versa); anti-aliased pyramid + half-texel top search stays clean.
    {
        enum { SW = 1024, SH = 576 };
        g_test_layer.drawableSize = CGSizeMake(SW, SH);
        mtl_present_layer(SW, SH);
        for (int i = 0; i < 4; i++) tick();
        uint8_t *buf = malloc((size_t)SW * SH * 4);
        double (^stair_luma)(int, int, double) = ^double(int x, int y, double ang) {
            double cx = x - SW * 0.5, cy = y - SH * 0.5;
            double ca = cos(ang), sa = sin(ang);
            double u = cx * ca - cy * sa, v = cx * sa + cy * ca;
            double phase = fmod(v + 8400.0, 84.0) / 84.0;
            // Anti-aliased dark riser (0..0.32) and bright textured tread (0.32..1.0), plus fine stone texture
            double base = (phase < 0.04) ? 0.78 - phase / 0.04 * 0.54
                        : (phase < 0.30) ? 0.24
                        : (phase < 0.34) ? 0.24 + (phase - 0.30) / 0.04 * 0.54 : 0.78;
            double tex = 0.04 * sin(u * 0.09) * cos(v * 0.13) + 0.02 * sin(u * 0.31 + v * 0.27);
            return fmin(fmax(base + tex, 0.0), 1.0);
        };
        double angs[3] = {0.10, 0.17, 0.24};
        tex_t stex[3];
        for (int i = 0; i < 3; i++) {
            for (int y = 0; y < SH; y++) for (int x = 0; x < SW; x++) {
                uint8_t v = (uint8_t)(stair_luma(x, y, angs[i]) * 255.0 + 0.5);
                size_t o = 4 * ((size_t)y * SW + x);
                buf[o] = v; buf[o + 1] = v; buf[o + 2] = v; buf[o + 3] = 255;
            }
            MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:SW height:SH mipmapped:NO];
            d.storageMode = MTLStorageModeShared; d.usage = MTLTextureUsageShaderRead;
            id<MTLTexture> mt = [g_dev newTextureWithDescriptor:d];
            [mt replaceRegion:MTLRegionMake2D(0, 0, SW, SH) mipmapLevel:0 withBytes:buf bytesPerRow:SW * 4];
            tex_t t = {.magic=MAGIC('T','E','X',0), .serial=98001 + (uint64_t)i};
            t.d.width = SW; t.d.height = SH; t.d.depth = t.d.levels = t.d.samples = 1;
            t.d.target = NVN_TEXTURE_TARGET_2D; t.d.format = NVN_FORMAT_RGBA8;
            serial_put(t.serial, mt); res_add(mt); res_commit();
            stex[i] = t;
        }
        for (int i = 0; i < 3; i++) { present_enqueue(&stex[i], 1 / 30.0, NULL, 0, 0, NULL); copied(); tick(); tick(); }
        int ks = last_slot();
        CHECK("periodic stairs: generates 5-level frame", g_snap[ks].gen_ok && g_snap[ks].gen.width == SW);
        if (g_snap[ks].gen_ok) {
            size_t nb = (size_t)SW * SH * 4;
            id<MTLBuffer> rb = readback_buffer(nb);
            id<MTLCommandBuffer> cb = [g_q commandBuffer]; id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
            [b copyFromTexture:g_snap[ks].gen sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(SW, SH, 1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:SW * 4 destinationBytesPerImage:nb];
            [b endEncoding]; [cb commit]; [cb waitUntilCompleted];
            const uint8_t *got = rb.contents;
            double mid_ang = 0.5 * (angs[1] + angs[2]);
            long bad = 0, tot = 0; double sum_err = 0;
            // Interior ROI away from screen borders (where rotation exposes out-of-frame pixels)
            for (int y = 96; y < SH - 96; y++) for (int x = 128; x < SW - 128; x++) {
                double want = stair_luma(x, y, mid_ang);
                double gval = got[4 * ((size_t)y * SW + x)] / 255.0;
                double err = fabs(gval - want);
                sum_err += err;
                if (err > 0.25) bad++;   // riser/tread inversion block (>64/255 luma jump)
                tot++;
            }
            double mean_err = sum_err / tot, bad_pct = 100.0 * bad / tot;
            printf("periodic stairs: mean_err=%.4f, inverted_blocks(>0.25)=%.2f%%\n", mean_err, bad_pct);
            CHECK("periodic stairs: no riser/tread aliasing blocks", mean_err < 0.05 && bad_pct < 3.0);
        }
        free(buf);
    }
    present_drop_for_suspend(); mtl_drain();
    printf("frame generation: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
