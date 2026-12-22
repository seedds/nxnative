// A plain copy of equal size between a format and its sRGB twin copies the stored bytes: drawn, it would decode or encode sRGB on the way
// (Fallout 4's face textures, composed in RGBA8 and copied into RGBA8_SRGB, came out pale).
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
    int to_srgb = argc > 1 ? atoi(argv[1]) : 1;   // 1: RGBA8 → RGBA8_SRGB (Fallout 4's copy), 0: the other way
    mtl_init();
    tex_t src = {.magic=MAGIC('T','E','X',0), .serial=987701};
    src.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D, .format=to_srgb ? NVN_FORMAT_RGBA8 : NVN_FORMAT_RGBA8_SRGB, .width=4, .height=4, .depth=1, .levels=1, .samples=1};
    tex_t dst = src; dst.serial++; dst.d.format = to_srgb ? NVN_FORMAT_RGBA8_SRGB : NVN_FORMAT_RGBA8;
    MTLTextureDescriptor *sd = tex_desc(&src, 0), *dd = tex_desc(&dst, 0);
    if (!sd || !dd) return 2;
    sd.storageMode = dd.storageMode = MTLStorageModeShared;
    id<MTLTexture> s = [g_dev newTextureWithDescriptor:sd], d = [g_dev newTextureWithDescriptor:dd];
    CHECK(s && d, "test textures allocate"); if (!s || !d) return 2;
    CHECK(s.pixelFormat != d.pixelFormat, "the two formats differ");
    uint8_t input[64], sentinel[64], got[64];
    for (unsigned i = 0; i < sizeof input; i++) input[i] = (uint8_t)(i * 3 + 7);   // mid-range values: an sRGB encode or decode would move every one of them
    memset(sentinel, 0x5a, sizeof sentinel);
    [s replaceRegion:MTLRegionMake2D(0,0,4,4) mipmapLevel:0 withBytes:input bytesPerRow:16];
    [d replaceRegion:MTLRegionMake2D(0,0,4,4) mipmapLevel:0 withBytes:sentinel bytesPerRow:16];
    res_add(s); res_add(d); mtl_tex_init(&src); mtl_tex_init(&dst); serial_put(src.serial, s); serial_put(dst.serial, d);
    p_copy_t2t copy = {.src=&src, .dst=&dst, .sr={0,0,0,4,4,1}, .dr={0,0,0,4,4,1}};
    mtl_sub_begin(); copy_t2t(&copy); finish();
    id<MTLTexture> now = serial_get(dst.serial);   // the copy may have replaced the host texture
    CHECK(now != nil, "the destination still has a host texture");
    [(now ? now : d) getBytes:got bytesPerRow:16 fromRegion:MTLRegionMake2D(0,0,4,4) mipmapLevel:0];
    CHECK(!memcmp(got, input, sizeof got), "the copy keeps every byte");
    mtl_tex_release(&src); mtl_tex_release(&dst); mtl_drain();
    printf("t_copy_srgb_twin to_srgb=%d: %d checks, %d failed\n", to_srgb, checks, failed);
    return failed != 0;
} }
