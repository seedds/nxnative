// Registered texture views use only the mip levels present in the texture; exercise the production Metal path.
// Texture fields Metal refuses (tex_desc): levels past what the size holds, layer counts of 0 or past 2048, sample counts the GPU lacks; copies at a missing level are skipped.
// A view that sets layers but no target reads as the texture's own target: a CUBEMAP through layers 0 + 1 is a cube (Yo-kai Watch 4++'s environment map).
#include "../nvn/nvn_mtl.m"
uint64_t g_t0_ns;
int dm_guest_as_contains(uintptr_t address) { (void)address; return 0; }
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s\n", msg); } } while (0)
static void view_case(int tid, unsigned level, unsigned count, unsigned expected, int layers) {
    tex_t t = {.magic=MAGIC('T','E','X',0), .serial=97000+(unsigned)tid};
    t.d = (nvn_texdesc){.target=layers > 1 ? NVN_TEXTURE_TARGET_2D_ARRAY : NVN_TEXTURE_TARGET_2D,
                       .format=NVN_FORMAT_RGBA8, .width=64, .height=64, .depth=layers, .levels=7, .samples=1};
    id<MTLTexture> base = [g_dev newTextureWithDescriptor:tex_desc(&t, 0)];
    CHECK(base && base.mipmapLevelCount == 7, "base has seven levels");
    serial_put(t.serial, base);
    view_t v = {.set_levels=1, .base_level=level, .nlevels=count};
    mtl_reg_tex(tid, &t, &v);
    os_unfair_lock_lock(&g_rmu);
    id<MTLTexture> view = tex_by_id(tid);
    CHECK((view != nil) == (expected != 0), "invalid start is empty; valid start creates view");
    if (expected) {
        CHECK(view.mipmapLevelCount == expected, "effective mip count");
        CHECK(view.width == (64u >> level), "view retains requested base level");
        CHECK(view.arrayLength == layers, "array layers preserved");
        CHECK(tex_by_id(tid) == view, "cached view preserves range");
    }
    os_unfair_lock_unlock(&g_rmu);
}
static void nested_registered_view(void) {
    tex_t t = {.magic=MAGIC('T','E','X',0), .serial=99001};
    t.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_2D, .format=NVN_FORMAT_RGBA8, .width=64, .height=64, .depth=1, .levels=3, .samples=1};
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:128 height:128 mipmapped:YES];
    d.textureType = MTLTextureType2DArray; d.arrayLength = 4;
    id<MTLTexture> root = [g_dev newTextureWithDescriptor:d]; res_add(root);
    id<MTLTexture> base = [root newTextureViewWithPixelFormat:root.pixelFormat textureType:MTLTextureType2D levels:NSMakeRange(1, 3) slices:NSMakeRange(2, 1)];
    // Production serial views refer to a parent in the storage-sharing table.
    // Use the current owner API, not the retired g_alias_set implementation.
    alias_key key = {.d=t.d}; key.d.target = NVN_TEXTURE_TARGET_2D_ARRAY; key.d.width = key.d.height = 128; key.d.depth = 4;
    own_alias_publish(99000, &key, root);
    serial_put(t.serial, base);
    view_t range = {.set_levels=1, .base_level=1, .nlevels=1};
    mtl_reg_tex(310, &t, &range);
    os_unfair_lock_lock(&g_rmu);
    id<MTLTexture> view = tex_by_id(310);
    CHECK(view.parentTexture == root, "registered range is made from the resident root");
    CHECK(view.parentRelativeLevel == 2 && view.parentRelativeSlice == 2 && view.width == 32, "base and registered range offsets are composed");
    CHECK(tex_by_id(310) == view, "root view is retained by the registration");
    os_unfair_lock_unlock(&g_rmu);
}
// A CUBEMAP texture (depth 1, as Yo-kai Watch 4++ builds its 128x128 environment map) registered with a view of levels 0 + 7 and layers 0 + 1 and no target:
// the host holds the cube as a 6-layer 2D array, and the view must still be a cube of all six faces, which a cube slot takes as it is (no zero-cube fallback in tex_fit)
static void cube_view_without_target(void) {
    tex_t t = {.magic=MAGIC('T','E','X',0), .serial=99101};
    t.d = (nvn_texdesc){.target=NVN_TEXTURE_TARGET_CUBEMAP, .format=NVN_FORMAT_RGBA8, .width=128, .height=128, .depth=1, .levels=7, .samples=1};
    id<MTLTexture> base = [g_dev newTextureWithDescriptor:tex_desc(&t, 0)];
    CHECK(base && base.textureType == MTLTextureType2DArray && base.arrayLength == 6, "the cube is held as a 6-layer 2D array");
    serial_put(t.serial, base);
    view_t v = {.set_levels=1, .base_level=0, .nlevels=7, .set_layers=1, .min_layer=0, .nlayers=1};
    mtl_reg_tex(320, &t, &v);
    os_unfair_lock_lock(&g_rmu);
    id<MTLTexture> view = tex_by_id(320);
    CHECK(view && view.textureType == MTLTextureTypeCube, "a view with no target takes the texture's CUBEMAP target");
    CHECK(view && view.arrayLength == 1 && view.mipmapLevelCount == 7, "its one layer counts as one cube of six faces, all levels");
    os_unfair_lock_unlock(&g_rmu);
}
static MTLTextureDescriptor *desc_of(int target, unsigned w, unsigned h, unsigned depth, unsigned levels, unsigned samples) {
    tex_t t = {.magic=MAGIC('T','E','X',0), .serial=98000};
    t.d = (nvn_texdesc){.target=target, .format=NVN_FORMAT_RGBA8, .width=w, .height=h, .depth=depth, .levels=levels, .samples=samples};
    return tex_desc(&t, 0);
}
static void desc_caps(void) {
    MTLTextureDescriptor *d = desc_of(NVN_TEXTURE_TARGET_2D, 1, 1, 1, 9, 1);   // a mod's 1x1 texture declaring 9 levels: Metal aborted the process
    CHECK(d && d.mipmapLevelCount == 1, "1x1 with 9 levels: one level");
    id<MTLTexture> one = d ? [g_dev newTextureWithDescriptor:d] : nil;
    CHECK(one != nil, "1x1 with 9 levels: made");
    CHECK(one && tex_level_ok(one, 0, "test") && !tex_level_ok(one, 3, "test"), "a copy at a missing level is skipped");
    d = desc_of(NVN_TEXTURE_TARGET_2D, 64, 16, 1, 12, 1);
    CHECK(d && d.mipmapLevelCount == 7, "64x16 with 12 levels: seven");
    d = desc_of(NVN_TEXTURE_TARGET_3D, 4, 4, 16, 9, 1);
    CHECK(d && d.mipmapLevelCount == 5 && [g_dev newTextureWithDescriptor:d], "4x4x16 3D with 9 levels: five (the depth counts)");
    d = desc_of(NVN_TEXTURE_TARGET_2D, 64, 64, 1, 7, 1);
    CHECK(d && d.mipmapLevelCount == 7, "a full chain is kept");
    d = desc_of(NVN_TEXTURE_TARGET_2D_ARRAY, 8, 8, 0, 1, 1);
    CHECK(d && d.arrayLength == 1 && [g_dev newTextureWithDescriptor:d], "array of no layers: one");
    CHECK(desc_of(NVN_TEXTURE_TARGET_1D_ARRAY, 8, 4096, 1, 1, 1) == nil, "1D array of 4096 layers: not made");
    d = desc_of(NVN_TEXTURE_TARGET_2D_MULTISAMPLE, 16, 16, 1, 1, 8);
    CHECK(d && d.sampleCount == ([g_dev supportsTextureSampleCount:8] ? 8 : 4) && [g_dev newTextureWithDescriptor:d], "8 samples: made with 8 where the GPU has them, else with 4");
    CHECK(gpu_samples(1) == 1 && gpu_samples(2) == 2 && gpu_samples(4) == 4, "sample counts every GPU has are kept");
    d = desc_of(NVN_TEXTURE_TARGET_2D_MULTISAMPLE, 16, 16, 1, 1, 4);
    CHECK(d && d.sampleCount == 4 && d.mipmapLevelCount == 1 && [g_dev newTextureWithDescriptor:d], "4 samples: made");
    CHECK(desc_of(NVN_TEXTURE_TARGET_2D_MULTISAMPLE, 16, 16, 1, 1, 1) == nil, "multisample of one sample: not made");
}
int main(void) { @autoreleasepool {
    mtl_init();
    desc_caps();
    nested_registered_view();
    cube_view_without_target();
    view_case(300, 0, 7, 7, 1);
    view_case(301, 1, 7, 6, 6);
    view_case(302, 1, 2, 2, 1);
    view_case(303, 3, 0, 4, 1);
    view_case(304, 6, 7, 1, 1);
    view_case(305, 7, 1, 0, 1);
    view_case(306, 255, 0, 0, 1);
    printf("texture view levels: %d checks, %d failed\n", checks, fails);
    return fails != 0;
} }
