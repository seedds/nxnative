// A rectangle nvnTextureWriteTexels stages (nvn_mtl.m mtl_tex_write_subregion) reaches the Metal texture by a blit at the next submission. The game's storage must hold it
// too, as it does on Horizon: the texture is uploaded again from the storage whenever a later write of the game's own takes the storage path and at a batch the system
// dropped, and nvnTextureReadTexels reads the storage. The host writes each staged rectangle into the storage through a writable alias of it. With the staging off every
// write takes the storage's way, and the same steps must pass.
// The texture is read back against a model of what the writes leave: every rectangle where it was last written, the rest as it was.
// Three shapes: one image, where every re-upload reads the whole texture; an array of 4 layers; and an array whose layers share one host page. RGBA8, R8 and RGBA16F, and
// the block-compressed DXT1 and DXT3 (the last two shapes). The writes of the game's own lie in the host pages of the staged rectangles and over them; a rectangle of
// 520x520 texels of RGBA8 (1,081,600 bytes) is more than a patch holds (WT_PATCH_MAX) and takes the storage's way.
// Usage: t_wt_fallback [0|1]   (the value DM_NVN_WT_SUBREGION has in this run; without the argument it is read from it, else 1).
#include <err.h>
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#define g_ft g_ft_hle
#include "../nvn/hle_nvn.c"
#undef g_ft
uint64_t g_t0_ns;
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

typedef struct { uint8_t *map; size_t len; pool_t pool; NVNtexture tex; tex_t *t; uint8_t *model; size_t pitch, image; uint32_t w, h, bw, bh, bpt; unsigned layers; int owns; } fx;

// A 2D texture, or a 2D array of layers, of one level and blocks of bpt bytes, its storage the whole of a pool it maps itself, and the model of its content: an image of
// pitch * (h / bh) bytes a layer, rows of blocks
static void fx_open(fx *f, uint32_t w, uint32_t h, unsigned layers, int format) {
    memset(f, 0, sizeof *f);
    int bw, bh, bpb = nvn_fmt_bpb(format, &bw, &bh);
    CHECK(bpb > 0 && bw > 0 && bh > 0 && !(w % bw) && !(h % bh), "the format's blocks tile the image");
    nvn_texdesc d = {.target = layers > 1 ? NVN_TEXTURE_TARGET_2D_ARRAY : NVN_TEXTURE_TARGET_2D, .format = format, .width = w, .height = h, .depth = layers, .levels = 1, .samples = 1};
    nvn_texlayout L; nvn_tex_layout(&d, &L);
    f->len = ((size_t)L.size + 65535) & ~(size_t)65535;
    f->map = mmap(NULL, f->len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (f->map == MAP_FAILED) err(1, "mmap");
    pool_builder_t pb = {.mem = f->map, .size = f->len, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&f->pool, (const NVNmemoryPoolBuilder *)&pb), "the pool is initialized");
    f->owns = 1;
    NVNtextureBuilder tb; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetTarget(&tb, d.target); h_nvnTextureBuilderSetWidth(&tb, w); h_nvnTextureBuilderSetHeight(&tb, h); h_nvnTextureBuilderSetDepth(&tb, layers);
    h_nvnTextureBuilderSetFormat(&tb, format); h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&f->pool, 0);
    CHECK(h_nvnTextureInitialize(&f->tex, &tb), "the texture is initialized");
    f->t = (tex_t *)&f->tex;
    f->w = w; f->h = h; f->bw = (uint32_t)bw; f->bh = (uint32_t)bh; f->bpt = (uint32_t)bpb; f->layers = layers;
    f->pitch = (size_t)(w / f->bw) * f->bpt; f->image = f->pitch * (h / f->bh);
    if (!(f->model = calloc(layers, f->image))) errx(1, "out of memory");
}
static void fx_close(fx *f) {
    h_nvnTextureFinalize(&f->tex);
    if (f->owns) { h_nvnMemoryPoolFinalize((NVNmemoryPool *)&f->pool); munmap(f->map, f->len); }
    free(f->model);
}
static void fill(fx *f, unsigned layer, uint32_t x, uint32_t y, uint32_t w, uint32_t h, uint8_t gen) {   // a rectangle of a layer's model: its blocks' bytes counted from the generation
    for (uint32_t j = 0; j < h; j += f->bh) for (uint32_t i = 0; i < w; i += f->bw) {
        uint8_t *p = f->model + (size_t)layer * f->image + ((size_t)((y + j) / f->bh) * (f->pitch / f->bpt) + (x + i) / f->bw) * f->bpt;
        for (uint32_t k = 0; k < f->bpt; k++) p[k] = (uint8_t)(gen + k);
    }
}
static void fill_all(fx *f, uint8_t gen) { for (unsigned y = 0; y < f->layers; y++) fill(f, y, 0, 0, f->w, f->h, gen); }
static void store(fx *f) {   // the whole model into the storage, as a game filling the texture does
    dm_guest_write_prepare(f->t->mem, f->t->L.size);
    for (unsigned y = 0; y < f->layers; y++)
        CHECK(!nvn_swizzle(&f->t->d, 0, y, f->model + (size_t)y * f->image, f->pitch, f->t->mem), "the model is written into the storage");
}
static uint8_t *pixels_of(fx *f, unsigned layer, uint32_t x, uint32_t y, uint32_t w, uint32_t h) {   // a rectangle of a layer, row by row of blocks
    uint8_t *pixels = malloc((size_t)(w / f->bw) * (h / f->bh) * f->bpt);
    if (!pixels) errx(1, "out of memory");
    for (uint32_t j = 0; j < h; j += f->bh)
        memcpy(pixels + (size_t)(j / f->bh) * (w / f->bw) * f->bpt, f->model + (size_t)layer * f->image + ((size_t)((y + j) / f->bh) * (f->pitch / f->bpt) + x / f->bw) * f->bpt, (size_t)(w / f->bw) * f->bpt);
    return pixels;
}
static void write_rect(fx *f, unsigned layer, uint32_t x, uint32_t y, uint32_t w, uint32_t h) {   // nvnTextureWriteTexels of a rectangle of a layer, from the model
    NVNcopyRegion r = {(int)x, (int)y, (int)layer, (int)w, (int)h, 1};
    uint8_t *pixels = pixels_of(f, layer, x, y, w, h);
    h_nvnTextureWriteTexels(&f->tex, NULL, &r, pixels);
    free(pixels);
}
static void storage_write(fx *f, unsigned layer, uint32_t x, uint32_t y, uint32_t w, uint32_t h) {   // a write of the game's own into the storage: the host's storage
    NVNcopyRegion r = {(int)x, (int)y, 0, (int)w, (int)h, 1};   // path stores a rectangle (write_region_bl)
    uint8_t *pixels = pixels_of(f, layer, x, y, w, h);
    CHECK(!write_region_bl(f->t, 0, layer, 0, &r, pixels, (size_t)(w / f->bw) * f->bpt, (int)f->bw, (int)f->bh, (int)f->bpt), "a write of the game's own is written into the storage");
    mtl_tex_storage_cpu_written(f->t); mtl_tex_cpu_written(f->t);
    free(pixels);
}
static void readback(fx *f, unsigned layer, uint32_t x, uint32_t y, uint32_t w, uint32_t h, const char *label) {   // nvnTextureReadTexels of a rectangle, against the model
    NVNcopyRegion r = {(int)x, (int)y, (int)layer, (int)w, (int)h, 1};
    size_t n = (size_t)(w / f->bw) * (h / f->bh) * f->bpt;
    uint8_t *got = malloc(n), *want = pixels_of(f, layer, x, y, w, h);
    if (!got) errx(1, "out of memory");
    memset(got, 0xa5, n); h_nvnTextureReadTexels(&f->tex, NULL, &r, got);
    if (!memcmp(got, want, n)) checks++;
    else {
        size_t i = 0; while (i < n && got[i] == want[i]) i++;
        if (i < n) fprintf(stderr, "      byte %zu of %zu: read %02x, the model %02x\n", i, n, got[i], want[i]);
        CHECK(0, label);
    }
    free(got); free(want);
}
static id<MTLTexture> look(fx *f) {   // a submission that looks at the texture, as a draw reading it would
    mtl_sub_begin(); id<MTLTexture> image = tex_mtl(f->t);
    CHECK(image != nil, "the texture resolves");
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the submission completes");
    CHECK(!mtl_last_commit_error(), "the GPU has no error");
    return image;
}
static void holds(fx *f, id<MTLTexture> image, const char *label) {   // every layer, read back through a blit, against the model
    static id<MTLCommandQueue> queue; if (!queue) queue = [g_dev newCommandQueue];
    size_t total = f->image * f->layers;
    id<MTLBuffer> out = [g_dev newBufferWithLength:total options:MTLResourceStorageModeShared];
    id<MTLCommandBuffer> cb = [queue commandBuffer]; id<MTLBlitCommandEncoder> be = [cb blitCommandEncoder];
    if (!image || !out || !cb || !be) { CHECK(0, label); return; }
    for (unsigned y = 0; y < f->layers; y++)
        [be copyFromTexture:image sourceSlice:y sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(f->w, f->h, 1)
                 toBuffer:out destinationOffset:(size_t)y * f->image destinationBytesPerRow:f->pitch destinationBytesPerImage:f->image];
    [be endEncoding]; [cb commit]; [cb waitUntilCompleted];
    CHECK(cb.status == MTLCommandBufferStatusCompleted, "the readback completes");
    const uint8_t *a = out.contents; size_t n = 0, per = f->image / f->bpt, cols = f->pitch / f->bpt;
    for (size_t i = 0; i < total / f->bpt; i++) if (memcmp(a + i * f->bpt, f->model + i * f->bpt, f->bpt)) n++;
    if (!n) { checks++; return; }
    for (size_t i = 0; i < total / f->bpt; i++) if (memcmp(a + i * f->bpt, f->model + i * f->bpt, f->bpt)) {
        uint32_t k = MIN(f->bpt, 4u);
        fprintf(stderr, "      texel (%zu, %zu) of layer %zu: read %02x %02x %02x, the model %02x %02x %02x (%zu blocks differ in all)\n",
                (i % per) % cols * f->bw, (i % per) / cols * f->bh, i / per,
                a[i * f->bpt], k > 1 ? a[i * f->bpt + 1] : 0, k > 2 ? a[i * f->bpt + 2] : 0,
                f->model[i * f->bpt], k > 1 ? f->model[i * f->bpt + 1] : 0, k > 2 ? f->model[i * f->bpt + 2] : 0, n);
        break;
    }
    CHECK(0, label);
}
// A batch of uploads the system dropped, as the host's own record leaves it (nvn_mtl.m, an upload command buffer's feedback): the texture is one of the batch's, marked
// unwritten and uploaded again at its next use
static void dropped_batch(fx *f) {
    NvPkg *pk = pkg_shared(f->t);
    atomic_fetch_add(&g_up_lost_gen, 1);
    os_unfair_lock_lock(&g_up_lost_lk); if (!g_up_lost) g_up_lost = [NSHashTable weakObjectsHashTable]; [g_up_lost addObject:pk->tex];
    atomic_store(&g_up_lost_n, (int)g_up_lost.allObjects.count); os_unfair_lock_unlock(&g_up_lost_lk);
    own_epoch();
}
static void report(const char *label, const char *what, int c0, int f0) { printf("   %-8s %-8s %d checks, %d failed\n", label, what, checks - c0, failed - f0); }

// The steps on a 1024x1024 texture of the format, one image: every re-upload of it reads the whole texture. A host page (16 KB) is 4 rows of a 1024-wide RGBA8 image, 16 of
// an R8 one and 8 of an RGBA16F one, so a write into rows 16 to 31 lies in the pages of a rectangle written at (16, 16) 16x16
static void steps(int format, const char *label, int on) {
    int c0 = checks, f0 = failed;
    fx f; fx_open(&f, 1024, 1024, 1, format);
    fill_all(&f, 0x30); store(&f);
    holds(&f, look(&f), "the first upload holds the model");
    uint64_t b0 = 0, n0 = 0, b1 = 0, n1 = 0; mtl_wt_stats(&b0, &n0);

    // A rectangle of 16x16: in the storage as soon as it is written, and in the texture after the submission that follows
    fill(&f, 0, 16, 16, 16, 16, 0x50); write_rect(&f, 0, 16, 16, 16, 16);
    mtl_wt_stats(&b1, &n1); CHECK(on ? b1 == b0 + 1 : b1 == b0, "a small rectangle is staged, or with the staging off is not, as this run says");
    readback(&f, 0, 16, 16, 16, 16, "a rectangle written by WriteTexels is in the storage before any submission: ReadTexels gives it back");
    holds(&f, look(&f), "a small rectangle is in the texture, and the rest as it was");

    // A rectangle of 520x520 (1,081,600 bytes of RGBA8) elsewhere in the image: more than a patch holds, so the storage's way
    fill(&f, 0, 500, 500, 520, 520, 0x70); write_rect(&f, 0, 500, 500, 520, 520);
    mtl_wt_stats(&b1, &n1); printf("   %-8s one image: the rectangle of 520x520 raised the staged blits by %llu\n", label, (unsigned long long)(b1 - b0));
    readback(&f, 0, 500, 500, 520, 520, "a rectangle larger than a patch is in the storage: ReadTexels gives it back");
    holds(&f, look(&f), "a large rectangle is in the texture, and the rest as it was");

    // A write of the game's own elsewhere in the image: the texture is uploaded again whole from the storage at its next look
    fill(&f, 0, 200, 64, 64, 64, 0x90); storage_write(&f, 0, 200, 64, 64, 64);
    holds(&f, look(&f), "after a write of the game's own elsewhere the rectangles written before are where they were written, the new one where it was written, and the rest as it was");

    // A write of the game's own into the host pages of the small rectangle, beside it
    fill(&f, 0, 64, 16, 16, 16, 0xa0); storage_write(&f, 0, 64, 16, 16, 16);
    holds(&f, look(&f), "a write into the host pages of a rectangle written by WriteTexels, beside it, leaves the rectangle and the write where each was written");

    // The game writes over the small rectangle through the storage: what was written last is there
    fill(&f, 0, 16, 16, 16, 16, 0xa8); storage_write(&f, 0, 16, 16, 16, 16);
    holds(&f, look(&f), "a write through the storage over a rectangle written by WriteTexels leaves what was written last");

    // Another write elsewhere
    fill(&f, 0, 800, 64, 64, 64, 0xb0); storage_write(&f, 0, 800, 64, 64, 64);
    holds(&f, look(&f), "through a second re-upload the rectangle written before is where it was written");

    // A rectangle staged, then a write into the storage before the submission that flushes it
    fill(&f, 0, 300, 100, 64, 64, 0xc0); write_rect(&f, 0, 300, 100, 64, 64);
    fill(&f, 0, 64, 200, 32, 32, 0xd0); storage_write(&f, 0, 64, 200, 32, 32);
    holds(&f, look(&f), "a rectangle staged before a write into the storage is in the texture after the flush that read the texture again for that write");
    fill(&f, 0, 64, 300, 64, 64, 0xe0); storage_write(&f, 0, 64, 300, 64, 64);
    holds(&f, look(&f), "and both rectangles are kept by the re-upload after that one");

    // A rectangle staged, then a write of the game's own over part of it before the submission: the blit of the rectangle must not undo the write
    fill(&f, 0, 600, 100, 64, 64, 0xc8); write_rect(&f, 0, 600, 100, 64, 64);
    fill(&f, 0, 616, 116, 16, 16, 0xd8); storage_write(&f, 0, 616, 116, 16, 16);
    holds(&f, look(&f), "a write through the storage over part of a rectangle staged before its submission leaves what was written through the storage");

    // A write through the storage, then a rectangle staged over part of it before the submission
    fill(&f, 0, 700, 300, 32, 32, 0x88); storage_write(&f, 0, 700, 300, 32, 32);
    fill(&f, 0, 708, 308, 16, 16, 0x99); write_rect(&f, 0, 708, 308, 16, 16);
    holds(&f, look(&f), "a rectangle staged over a write through the storage, before the submission, is where it was written");

    // Two rectangles staged before one submission, the second over a corner of the first
    fill(&f, 0, 600, 600, 64, 64, 0xe8); write_rect(&f, 0, 600, 600, 64, 64);
    fill(&f, 0, 632, 632, 64, 64, 0xf0); write_rect(&f, 0, 632, 632, 64, 64);
    holds(&f, look(&f), "of two rectangles staged before one submission, where they overlap the later one is there");

    // A batch the system dropped: the texture is uploaded again from the storage, which holds what was staged
    dropped_batch(&f);
    holds(&f, look(&f), "after a batch the system dropped the texture holds what was written last everywhere");

    // A rectangle staged, and the batch of its upload dropped before the submission
    fill(&f, 0, 100, 500, 64, 64, 0x60); write_rect(&f, 0, 100, 500, 64, 64);
    dropped_batch(&f);
    holds(&f, look(&f), "a rectangle staged before its submission is in the texture after a batch the system dropped");
    readback(&f, 0, 100, 500, 64, 64, "and in the storage");
    fx_close(&f);
    report(label, "one image", c0, f0);
}

// The steps on an array of 4 layers, 256x256, of the format. A host page (16 KB) is 16 rows of a 256-wide RGBA8 layer, 64 of an R8 one and 32 of an RGBA16F one, so a
// write into rows 128 to 159 lies in the pages of a rectangle written at (128, 128) 64x64
static void steps_array(int format, const char *label, int on) {
    int c0 = checks, f0 = failed;
    fx f; fx_open(&f, 256, 256, 4, format);
    fill_all(&f, 0x30); store(&f);
    holds(&f, look(&f), "the first upload holds the model");
    uint64_t b0 = 0, n0 = 0, b1 = 0, n1 = 0; mtl_wt_stats(&b0, &n0);

    // Rectangles into two layers
    fill(&f, 0, 0, 0, 64, 64, 0x50); write_rect(&f, 0, 0, 0, 64, 64);
    fill(&f, 1, 128, 128, 64, 64, 0x70); write_rect(&f, 1, 128, 128, 64, 64);
    mtl_wt_stats(&b1, &n1); CHECK(on ? b1 == b0 + 2 : b1 == b0, "rectangles into two layers of an array are staged, or with the staging off are not, as this run says");
    readback(&f, 0, 0, 0, 64, 64, "a rectangle written into the first layer of an array is in the storage");
    readback(&f, 1, 128, 128, 64, 64, "a rectangle written into the second layer of an array is in the storage");
    holds(&f, look(&f), "rectangles written into two layers of an array are in the texture, and the rest as it was");

    // A write of the game's own into the second layer, in the rows of its rectangle and beside it
    fill(&f, 1, 0, 128, 32, 32, 0x90); storage_write(&f, 1, 0, 128, 32, 32);
    holds(&f, look(&f), "a re-upload that reads one layer again keeps the rectangle written into it, beside the new write");

    // Over part of that rectangle
    fill(&f, 1, 128, 128, 32, 32, 0x98); storage_write(&f, 1, 128, 128, 32, 32);
    holds(&f, look(&f), "a write through the storage over part of a rectangle written by WriteTexels leaves what was written last");

    // A write into a layer that holds nothing staged
    fill(&f, 3, 0, 0, 16, 16, 0xb0); storage_write(&f, 3, 0, 0, 16, 16);
    holds(&f, look(&f), "through a re-upload of another layer the rectangles stay where they were written");

    // A rectangle into the layer just written through the storage, and one more write into that layer, before the submission
    fill(&f, 3, 64, 64, 32, 32, 0xc0); write_rect(&f, 3, 64, 64, 32, 32);
    fill(&f, 3, 128, 0, 16, 16, 0xd0); storage_write(&f, 3, 128, 0, 16, 16);
    holds(&f, look(&f), "a rectangle written into a layer after a write through the storage, before the submission, is where it was written");

    // A batch the system dropped
    dropped_batch(&f);
    holds(&f, look(&f), "after a batch the system dropped the array holds what was written last in every layer");
    readback(&f, 1, 160, 160, 32, 32, "and the second layer in the storage");
    fx_close(&f);
    report(label, "array", c0, f0);
}

// The steps on an array of 4 layers, 16x16, of the format: its layers lie in one host page (16 KB)
static void steps_shared(int format, const char *label, int on) {
    int c0 = checks, f0 = failed;
    fx f; fx_open(&f, 16, 16, 4, format);
    CHECK(f.t->L.size <= 16384, "the layers fit one host page");
    fill_all(&f, 0x30); store(&f);
    holds(&f, look(&f), "the first upload holds the model");
    uint64_t b0 = 0, n0 = 0, b1 = 0, n1 = 0; mtl_wt_stats(&b0, &n0);

    // Rectangles into the first layer and the last
    fill(&f, 0, 0, 0, 8, 8, 0x50); write_rect(&f, 0, 0, 0, 8, 8);
    fill(&f, 3, 8, 8, 8, 8, 0x70); write_rect(&f, 3, 8, 8, 8, 8);
    mtl_wt_stats(&b1, &n1); CHECK(on ? b1 == b0 + 2 : b1 == b0, "two small rectangles into layers that share a page are staged, or with the staging off are not, as this run says");
    readback(&f, 0, 0, 0, 8, 8, "a rectangle written into a layer that shares its host page with others is in the storage");
    holds(&f, look(&f), "two rectangles written into layers that share a host page are in the texture");

    // A write of the game's own into a third layer of that page
    fill(&f, 1, 4, 4, 4, 4, 0x90); storage_write(&f, 1, 4, 4, 4, 4);
    holds(&f, look(&f), "a write into a host page that holds rectangles written by WriteTexels leaves them, and the write, where each was written");
    fx_close(&f);
    report(label, "shared", c0, f0);
}

int main(int argc, char **argv) {
    const char *e;
    int on = argc > 1 ? atoi(argv[1]) : (e = getenv("DM_NVN_WT_SUBREGION")) ? atoi(e) : 1;
    static const struct { int format; const char *label; } c[] = {
        {NVN_FORMAT_RGBA8, "RGBA8"}, {NVN_FORMAT_R8, "R8"}, {NVN_FORMAT_RGBA16F, "RGBA16F"}, {NVN_FORMAT_RGB_DXT1, "DXT1"}, {NVN_FORMAT_RGBA_DXT3, "DXT3"},
    };
    mtl_init();
    for (unsigned i = 0; i < sizeof c / sizeof *c; i++) {
        if (i < 3) steps(c[i].format, c[i].label, on);
        steps_array(c[i].format, c[i].label, on);
        steps_shared(c[i].format, c[i].label, on);
    }
    printf("t_wt_fallback %d: %d checks, %d failed\n", on, checks, failed);
    return failed ? 1 : 0;
}
