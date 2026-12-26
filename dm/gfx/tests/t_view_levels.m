// Registered texture views use only the mip levels and array layers present in the texture; exercise the production Metal path.
// Texture fields Metal refuses (tex_desc): levels past what the size holds, layer counts of 0 or past 2048, sample counts the GPU lacks; copies at a missing level are skipped.
// A view that sets layers but no target reads as the texture's own target: a CUBEMAP through layers 0 + 1 is a cube (Yo-kai Watch 4++'s environment map).
// A view whose layer range runs past the texture is cut to the layers it has, keeping whole cubes for cube views (BRIGANDINE ABYSS: 6-face cubes viewed as layers 0 + 36).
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
    uint32_t want8 = [g_dev supportsTextureSampleCount:8] ? 8 : 4;
    CHECK(d && d.sampleCount == want8 && [g_dev newTextureWithDescriptor:d], "8 samples: made with 8 where the GPU has them, else with 4");
    d = desc_of(NVN_TEXTURE_TARGET_2D_MULTISAMPLE, 16, 16, 1, 1, 16);
    uint32_t want16 = [g_dev supportsTextureSampleCount:16] ? 16 : want8;
    CHECK(d && d.sampleCount == want16 && [g_dev newTextureWithDescriptor:d], "16 samples: clamped to the most samples the GPU has");
    CHECK(gpu_samples(1) == 1 && gpu_samples(2) == 2 && gpu_samples(4) == 4, "sample counts every GPU has are kept");
    CHECK(desc_of(NVN_TEXTURE_TARGET_2D_MULTISAMPLE, 16, 16, 1, 1, 3) == nil, "multisample of 3 samples: not made");
    // TXQ sample count matches the clamped Metal sample count.
    treg_t tr = {.ok = 1, .t = {.d = {.target = NVN_TEXTURE_TARGET_2D_MULTISAMPLE, .format = NVN_FORMAT_RGBA8, .width = 16, .height = 16, .depth = 1, .levels = 1, .samples = 16}}};
    uint32_t qrow[DMSH_TEX_QUERY_WORDS] = {0};
    tex_query_row(&tr, qrow);
    CHECK(qrow[4] == want16, "tex_query_row reports the clamped GPU sample count");
    // Prewarm parsing clamps sample counts for live runs and DM_PSO_PREBUILD=tool, and keeps raw counts only for DM_PSO_PREBUILD=export.
    NSMutableDictionary *saved_shmap = g_shmap;
    g_shmap = [@{@"aaaaaaaaaaaaaaaa": @"vertex", @"bbbbbbbbbbbbbbbb": @"pixel"} mutableCopy];
    pso_skey sk = {0};
    memcpy(sk.vs, "aaaaaaaaaaaaaaaa", 16); sk.vs_stage = 0;
    memcpy(sk.fs, "bbbbbbbbbbbbbbbb", 16); sk.fs_stage = 1;
    sk.k.cfmt[0] = (uint32_t)MTLPixelFormatRGBA8Unorm; sk.k.samples = 16;
    char hex[sizeof sk * 2 + 1]; pso_skey_hex(&sk, hex);
    NSData *row = [[NSString stringWithFormat:@"R\t%s\n", hex] dataUsingEncoding:NSUTF8StringEncoding];
    int saved_tool = g_pre_tool, saved_export = g_pre_export;
    const uint32_t want_modes[3] = {want16, want16, 16};
    const int tool_modes[3] = {0, 1, 1}, export_modes[3] = {0, 0, 1};
    for (int i = 0; i < 3; i++) {
        g_pre_tool = tool_modes[i]; g_pre_export = export_modes[i];
        NSArray<WarmTask *> *tasks = warm_parse_datas(@[row], nil, 0, NULL, NULL);
        pso_skey got = {0};
        if (tasks.count == 1 && tasks[0]->rs.count == 1) [tasks[0]->rs[0] getBytes:&got length:sizeof got];
        CHECK(got.k.samples == want_modes[i], i == 0 ? "live prewarm clamps unsupported samples" : i == 1 ? "prebuild tool clamps unsupported samples" : "prebuild export preserves raw samples");
    }
    g_pre_tool = saved_tool; g_pre_export = saved_export; g_shmap = saved_shmap;
    d = desc_of(NVN_TEXTURE_TARGET_2D_MULTISAMPLE, 16, 16, 1, 1, 4);
    CHECK(d && d.sampleCount == 4 && d.mipmapLevelCount == 1 && [g_dev newTextureWithDescriptor:d], "4 samples: made");
    CHECK(desc_of(NVN_TEXTURE_TARGET_2D_MULTISAMPLE, 16, 16, 1, 1, 1) == nil, "multisample of one sample: not made");
}
// Texture views whose layer range runs past the texture (or asks a single cube for more than 6 faces): cut to the layers the texture has, keeping whole cubes,
// and returning an empty slot when no usable layer remains (including nlayers == 0 past the end, which must not underflow).
static tex_t layer_tex(uint64_t serial, int target, uint32_t depth) {
    tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .serial = serial};
    t.d = (nvn_texdesc){.target = target, .format = NVN_FORMAT_RGBA8, .width = 16, .height = 16, .depth = depth, .levels = 1, .samples = 1};
    id<MTLTexture> base = [g_dev newTextureWithDescriptor:tex_desc(&t, 0)];
    CHECK(base != nil, "base texture for layer view test created");
    serial_put(t.serial, base);
    return t;
}
static void view_layers(void) {
    tex_t cube = layer_tex(99201, NVN_TEXTURE_TARGET_CUBEMAP, 6);
    tex_t arr = layer_tex(99202, NVN_TEXTURE_TARGET_2D_ARRAY, 4);
    tex_t arr14 = layer_tex(99203, NVN_TEXTURE_TARGET_2D_ARRAY, 14);
    tex_t cubes2 = layer_tex(99204, NVN_TEXTURE_TARGET_CUBEMAP_ARRAY, 12);
    view_t cube_over = {.set_layers = 1, .min_layer = 0, .nlayers = 36, .set_target = 1, .target = NVN_TEXTURE_TARGET_CUBEMAP};
    view_t arr_tail = {.set_layers = 1, .min_layer = 2, .nlayers = 8};
    view_t cubearr_over = {.set_layers = 1, .min_layer = 0, .nlayers = 18, .set_target = 1, .target = NVN_TEXTURE_TARGET_CUBEMAP_ARRAY};
    view_t single_cube_12 = {.set_layers = 1, .min_layer = 0, .nlayers = 12, .set_target = 1, .target = NVN_TEXTURE_TARGET_CUBEMAP};
    view_t single_cube_all = {.set_target = 1, .target = NVN_TEXTURE_TARGET_CUBEMAP};
    view_t second_cube = {.set_layers = 1, .min_layer = 1, .nlayers = 1, .set_target = 1, .target = NVN_TEXTURE_TARGET_CUBEMAP};
    view_t past_one = {.set_layers = 1, .min_layer = 4, .nlayers = 1};
    view_t past_rem_eq = {.set_layers = 1, .min_layer = 4, .nlayers = 0};
    view_t past_rem_gt = {.set_layers = 1, .min_layer = 5, .nlayers = 0};
    view_t partial_cube = {.set_layers = 1, .min_layer = 2, .nlayers = 6, .set_target = 1, .target = NVN_TEXTURE_TARGET_CUBEMAP};
    mtl_reg_tex(330, &cube, &cube_over);
    mtl_reg_tex(331, &arr, &arr_tail);
    mtl_reg_tex(332, &arr14, &cubearr_over);
    mtl_reg_tex(333, &cubes2, &single_cube_12);
    mtl_reg_tex(334, &cubes2, &single_cube_all);
    mtl_reg_tex(335, &cubes2, &second_cube);
    mtl_reg_tex(336, &arr, &past_one);
    mtl_reg_tex(337, &arr, &past_rem_eq);
    mtl_reg_tex(338, &arr, &past_rem_gt);
    mtl_reg_tex(339, &cube, &partial_cube);
    int red_before = atomic_load(&g_red_once[207]);
    os_unfair_lock_lock(&g_rmu);
    id<MTLTexture> c = tex_by_id(330), a = tex_by_id(331), ca = tex_by_id(332);
    id<MTLTexture> c12 = tex_by_id(333), call = tex_by_id(334), c2 = tex_by_id(335);
    int red_after_valid = atomic_load(&g_red_once[207]);
    id<MTLTexture> p1 = tex_by_id(336), p0 = tex_by_id(337), pgt = tex_by_id(338), pc = tex_by_id(339);
    int red_after_empty = atomic_load(&g_red_once[207]);
    os_unfair_lock_unlock(&g_rmu);
    CHECK(c && c.textureType == MTLTextureTypeCube && c.arrayLength == 1 && c.parentRelativeSlice == 0, "cube view of layers 0 + 36 over 6 faces is the one cube");
    CHECK(a && a.textureType == MTLTextureType2DArray && a.arrayLength == 2 && a.parentRelativeSlice == 2, "array view of layers 2 + 8 over 4 is layers 2 + 2");
    CHECK(ca && ca.textureType == MTLTextureTypeCubeArray && ca.arrayLength == 2 && ca.parentRelativeSlice == 0, "cube-array view of layers 0 + 18 over 14 faces keeps 2 whole cubes");
    CHECK(c12 && c12.textureType == MTLTextureTypeCube && c12.arrayLength == 1 && c12.parentRelativeSlice == 0, "single-cube view of 0 + 12 over 12 faces caps to one cube");
    CHECK(call && call.textureType == MTLTextureTypeCube && call.arrayLength == 1 && call.parentRelativeSlice == 0, "single-cube view without layer range over 12 faces caps to one cube");
    CHECK(c2 && c2.textureType == MTLTextureTypeCube && c2.arrayLength == 1 && c2.parentRelativeSlice == 6, "cube-counted view of 1 + 1 over 12 faces selects the second cube");
    CHECK(red_after_valid == red_before, "valid layer clamps emit no RED_ONCE(207)");
    CHECK(!p1, "view starting at layer 4 of 4 with count 1 is an empty slot");
    CHECK(!p0, "view starting at layer 4 of 4 with remaining count 0 is an empty slot");
    CHECK(!pgt, "view starting at layer 5 of 4 with remaining count 0 does not underflow");
    CHECK(!pc, "cube view with fewer than 6 faces left is an empty slot");
    CHECK(red_after_empty > red_before, "empty-slot layer views report RED_ONCE(207)");
}
int main(void) { @autoreleasepool {
    mtl_init();
    desc_caps();
    nested_registered_view();
    cube_view_without_target();
    view_layers();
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
