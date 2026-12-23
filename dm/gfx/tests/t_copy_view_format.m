// CopyTextureToTexture honors srcView / dstView format overrides before comparing formats:
// mode 0: RGBA8 → RGBA8_SRGB through an RGBA8 destination view (Fallout 4's face copy) copies raw bytes with zero PixelFormatView upgrades.
// mode 1: RGBA8_SRGB → RGBA8 through an RGBA8 source view copies raw bytes with zero PixelFormatView upgrades.
// mode 2: RGBA8 → RGBA8_SRGB with no view format override converts through copy_t2t_draw (sRGB-encodes linear values, matching NVN2's 2D engine).
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)
static void finish(void) {
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "submission completes");
    CHECK(!mtl_last_commit_error(), "GPU has no error");
}
int main(int argc, char **argv) { @autoreleasepool {
    int mode = argc > 1 ? atoi(argv[1]) : 0;
    if (mode < 0 || mode > 2) return 2;
    mtl_init();
    tex_t src = {.magic=MAGIC('T','E','X',0), .serial=987701};
    src.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D, .format=(mode == 1) ? NVN_FORMAT_RGBA8_SRGB : NVN_FORMAT_RGBA8, .width=4, .height=4, .depth=1, .levels=1, .samples=1};
    tex_t dst = src; dst.serial++; dst.d.format = (mode == 1) ? NVN_FORMAT_RGBA8 : NVN_FORMAT_RGBA8_SRGB;
    MTLTextureDescriptor *sd = tex_desc(&src, 0), *dd = tex_desc(&dst, 0);
    if (!sd || !dd) return 2;
    sd.storageMode = dd.storageMode = MTLStorageModeShared;
    if (mode == 2) dd.usage |= MTLTextureUsageRenderTarget;
    id<MTLTexture> s = [g_dev newTextureWithDescriptor:sd], d = [g_dev newTextureWithDescriptor:dd];
    CHECK(s && d, "test textures allocate"); if (!s || !d) return 2;
    CHECK(s.pixelFormat != d.pixelFormat, "the two base formats differ");
    uint8_t input[64], sentinel[64], got[64];
    for (unsigned i = 0; i < sizeof input; i++) input[i] = (uint8_t)(i * 3 + 7);
    memset(sentinel, 0x5a, sizeof sentinel);
    [s replaceRegion:MTLRegionMake2D(0,0,4,4) mipmapLevel:0 withBytes:input bytesPerRow:16];
    [d replaceRegion:MTLRegionMake2D(0,0,4,4) mipmapLevel:0 withBytes:sentinel bytesPerRow:16];
    res_add(s); res_add(d); mtl_tex_init(&src); mtl_tex_init(&dst); serial_put(src.serial, s); serial_put(dst.serial, d);
    uint64_t up_before = g_pfv_upgrades;
    p_copy_t2t copy = {.src=&src, .dst=&dst, .sr={0,0,0,4,4,1}, .dr={0,0,0,4,4,1}};
    if (mode == 0) { copy.has_sv = 1; copy.sv.set_format = 1; copy.sv.format = NVN_FORMAT_RGBA8; copy.has_dv = 1; copy.dv.set_format = 1; copy.dv.format = NVN_FORMAT_RGBA8; }
    else if (mode == 1) { copy.has_sv = 1; copy.sv.set_format = 1; copy.sv.format = NVN_FORMAT_RGBA8; }
    mtl_sub_begin(); copy_t2t(&copy); finish();
    id<MTLTexture> now = serial_get(dst.serial);
    CHECK(now != nil, "destination still has a host texture");
    [(now ? now : d) getBytes:got bytesPerRow:16 fromRegion:MTLRegionMake2D(0,0,4,4) mipmapLevel:0];
    if (mode < 2) {
        CHECK(!memcmp(got, input, sizeof got), "view format override preserves every byte");
        CHECK(g_pfv_upgrades == up_before, "sRGB twin view needs no PixelFormatView upgrade");
    } else {
        CHECK(memcmp(got, input, sizeof got) != 0, "un-overridden RGBA8 -> RGBA8_SRGB converts through draw");
        CHECK(got[0] > input[0] && got[3] == input[3], "sRGB encode brightens RGB and keeps linear alpha");
    }
    mtl_tex_release(&src); mtl_tex_release(&dst); mtl_drain();
    printf("t_copy_view_format mode=%d: %d checks, %d failed\n", mode, checks, failed);
    return failed != 0;
} }
