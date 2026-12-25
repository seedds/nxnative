// Texture views whose layer range runs past the texture (tex_by_id_ref): the range is cut to the layers the texture has, as the hardware clamps, and a cube view keeps whole
// cubes. BRIGANDINE ABYSS (Unreal Engine 5) views its 6-face cube maps as cubes of layers 0 + 36; Metal's validation aborted the process on such a view.
// Run with MTL_DEBUG_LAYER=1: a view past the texture's slices fails the run there.
#include "../nvn/nvn_mtl.m"
uint64_t g_t0_ns;
int dm_guest_as_contains(uintptr_t address) { (void)address; return 0; }
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, ...) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL (line %d): ", __LINE__); fprintf(stderr, __VA_ARGS__); fprintf(stderr, "\n"); } } while (0)

static tex_t texture(uint64_t serial, int target, uint32_t depth, uint64_t off) {
    tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .serial = serial, .off = off};
    t.d = (nvn_texdesc){.target = target, .format = NVN_FORMAT_RGBA8, .width = 16, .height = 16, .depth = depth, .levels = 1, .samples = 1};
    nvn_tex_layout(&t.d, &t.L);
    mtl_tex_init(&t);
    return t;
}

int main(void) { @autoreleasepool {
    mtl_init();
    tex_t cube = texture(99901, NVN_TEXTURE_TARGET_CUBEMAP, 6, 0), arr = texture(99902, NVN_TEXTURE_TARGET_2D_ARRAY, 4, 0x100000);
    view_t whole = {.set_layers = 1, .min_layer = 0, .nlayers = 36, .set_target = 1, .target = NVN_TEXTURE_TARGET_CUBEMAP};
    view_t tail = {.set_layers = 1, .min_layer = 2, .nlayers = 8};
    view_t past = {.set_layers = 1, .min_layer = 4, .nlayers = 1};
    mtl_reg_tex(201, &cube, &whole);
    mtl_reg_tex(202, &arr, &tail);
    mtl_reg_tex(203, &arr, &past);
    os_unfair_lock_lock(&g_rmu);
    id<MTLTexture> c = tex_by_id(201), a = tex_by_id(202), p = tex_by_id(203);
    os_unfair_lock_unlock(&g_rmu);
    CHECK(c && c.textureType == MTLTextureTypeCube && c.arrayLength == 1, "cube view of layers 0 + 36 over 6 faces is the one cube (%lu, %lu)", (unsigned long)c.textureType, (unsigned long)c.arrayLength);
    CHECK(a && a.textureType == MTLTextureType2DArray && a.arrayLength == 2 && a.parentRelativeSlice == 2, "array view of layers 2 + 8 over 4 is layers 2 + 2 (%lu at %lu)", (unsigned long)a.arrayLength, (unsigned long)a.parentRelativeSlice);
    CHECK(!p || p != a, "a view starting past the last layer makes no view of the texture");
    printf("t_view_layers: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
