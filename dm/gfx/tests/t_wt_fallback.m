// A rectangle nvnTextureWriteTexels stages (nvn_mtl.m mtl_tex_write_subregion) reaches the Metal texture by a blit at the next submission. The game's storage must hold it
// too, as it does on Horizon: the texture is uploaded again from the storage whenever a later write of the game's own takes the storage path and at a batch the system
// dropped, and nvnTextureReadTexels reads the storage. The host writes each staged rectangle into the storage through a writable alias of it. With the staging off every
// write takes the storage's way, and the same steps must pass.
// The texture is read back against a model of what the writes leave: every rectangle where it was last written, the rest as it was.
// Three shapes: one image, where every re-upload reads the whole texture; an array of 4 layers; and an array whose layers share one host page. RGBA8, R8 and RGBA16F, and
// the block-compressed DXT1 and DXT3 (the last two shapes). The writes of the game's own lie in the host pages of the staged rectangles and over them; a rectangle of
// 520x520 texels of RGBA8 (1,081,600 bytes) is more than a patch holds (WT_PATCH_MAX) and takes the storage's way.
// A second texture object over the same storage, with a description of its own (another format, level count, target or layer range), has a host texture of its own, which the blit does not
// reach: it must show the rectangle too, as it does on the console, where both read the same bytes (steps_pair and the steps after it).
// Usage: t_wt_fallback [0|1]   (the value DM_NVN_WT_SUBREGION has in this run; without the argument it is read from it, else 1).
#include <err.h>
#include <pthread.h>
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#define g_ft g_ft_hle
#include "../nvn/hle_nvn.c"
#undef g_ft
void crash_install(void);   // host crash.c: its fault handler takes the write faults on the pages the dirty tracker protects
uint64_t g_t0_ns;
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

typedef struct { uint8_t *map; size_t len; pool_t pool; NVNtexture tex; tex_t *t; uint8_t *model; size_t pitch, image; uint32_t w, h, bw, bh, bpt; unsigned layers; int owns; } fx;

// The texture of f: blocks of bpt bytes, its storage in the pool from off on. The model is of its first level
static void fx_init(fx *f, NVNmemoryPool *pool, ptrdiff_t off, int target, uint32_t w, uint32_t h, unsigned layers, unsigned levels, int format) {
    int bw, bh, bpb = nvn_fmt_bpb(format, &bw, &bh);
    CHECK(bpb > 0 && bw > 0 && bh > 0 && !(w % bw) && !(h % bh), "the format's blocks tile the image");
    NVNtextureBuilder tb; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetTarget(&tb, target); h_nvnTextureBuilderSetWidth(&tb, w); h_nvnTextureBuilderSetHeight(&tb, h); h_nvnTextureBuilderSetDepth(&tb, layers);
    h_nvnTextureBuilderSetLevels(&tb, levels); h_nvnTextureBuilderSetFormat(&tb, format); h_nvnTextureBuilderSetStorage(&tb, pool, off);
    CHECK(h_nvnTextureInitialize(&f->tex, &tb), "the texture is initialized");
    f->t = (tex_t *)&f->tex;
    f->w = w; f->h = h; f->bw = (uint32_t)bw; f->bh = (uint32_t)bh; f->bpt = (uint32_t)bpb; f->layers = layers;
    f->pitch = (size_t)(w / f->bw) * f->bpt; f->image = f->pitch * (h / f->bh);
}
static int target_of(unsigned layers) { return layers > 1 ? NVN_TEXTURE_TARGET_2D_ARRAY : NVN_TEXTURE_TARGET_2D; }
// A 2D texture, or a 2D array of layers, its storage the whole of a pool it maps itself, and the model of its content: an image of pitch * (h / bh) bytes a layer, rows of blocks
static void fx_open_levels(fx *f, uint32_t w, uint32_t h, unsigned layers, unsigned levels, int format) {
    memset(f, 0, sizeof *f);
    nvn_texdesc d = {.target = target_of(layers), .format = format, .width = w, .height = h, .depth = layers, .levels = levels, .samples = 1};
    nvn_texlayout L; nvn_tex_layout(&d, &L);
    f->len = ((size_t)L.size + 65535) & ~(size_t)65535;
    f->map = mmap(NULL, f->len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (f->map == MAP_FAILED) err(1, "mmap");
    pool_builder_t pb = {.mem = f->map, .size = f->len, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&f->pool, (const NVNmemoryPoolBuilder *)&pb), "the pool is initialized");
    f->owns = 1;
    fx_init(f, (NVNmemoryPool *)&f->pool, 0, d.target, w, h, layers, levels, format);
    if (!(f->model = calloc(layers, f->image))) errx(1, "out of memory");
}
static void fx_open(fx *f, uint32_t w, uint32_t h, unsigned layers, int format) { fx_open_levels(f, w, h, layers, 1, format); }
// Another texture object over the storage of f from its layer `layer` on, with a description of its own; its model is f's. Closed before f
static void fx_over(fx *g, fx *f, int target, unsigned layer, unsigned layers, unsigned levels, int format) {
    memset(g, 0, sizeof *g);
    int bw, bh; nvn_fmt_bpb(format, &bw, &bh);   // a texel of an uncompressed format for each block of a compressed one
    fx_init(g, (NVNmemoryPool *)&f->pool, (ptrdiff_t)(layer * f->t->L.layer_size), target, f->w / f->bw * (uint32_t)bw, f->h / f->bh * (uint32_t)bh, layers, levels, format);
    CHECK(g->bpt == f->bpt && g->image == f->image, "the second texture has blocks of the same size");
    CHECK((uint8_t *)g->t->mem + g->t->L.size <= f->map + f->len, "the second texture lies in the pool");
    g->model = f->model + (size_t)layer * f->image;
}
static void fx_close(fx *f) {
    h_nvnTextureFinalize(&f->tex);
    if (f->owns) { h_nvnMemoryPoolFinalize((NVNmemoryPool *)&f->pool); munmap(f->map, f->len); free(f->model); }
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
static void matches(fx *f, const uint8_t *a, const char *label) {   // every layer's bytes, tightly packed, against the model
    size_t n = 0, per = f->image / f->bpt, cols = f->pitch / f->bpt, all = per * f->layers;
    for (size_t i = 0; i < all; i++) if (memcmp(a + i * f->bpt, f->model + i * f->bpt, f->bpt)) n++;
    if (!n) { checks++; return; }
    for (size_t i = 0; i < all; i++) if (memcmp(a + i * f->bpt, f->model + i * f->bpt, f->bpt)) {
        uint32_t k = MIN(f->bpt, 4u);
        fprintf(stderr, "      texel (%zu, %zu) of layer %zu: read %02x %02x %02x, the model %02x %02x %02x (%zu blocks differ in all)\n",
                (i % per) % cols * f->bw, (i % per) / cols * f->bh, i / per,
                a[i * f->bpt], k > 1 ? a[i * f->bpt + 1] : 0, k > 2 ? a[i * f->bpt + 2] : 0,
                f->model[i * f->bpt], k > 1 ? f->model[i * f->bpt + 1] : 0, k > 2 ? f->model[i * f->bpt + 2] : 0, n);
        break;
    }
    CHECK(0, label);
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
    matches(f, out.contents, label);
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

// Two texture objects over one storage, with descriptions of their own (another format, level count or target), so with a host texture each. On the console both read the bytes
// WriteTexels wrote, whichever of them it was called on. They are read by the game's own command, a copy to a buffer, one submission for each list of copies
static struct { uint8_t *map; size_t len; NVNmemoryPool pool; NVNcommandBuffer cmd; NVNtexturePool ids; } io;
static void io_open(void) {
    enum { CMD = 65536 };
    io.len = CMD + 4 * (4u << 20);
    io.map = mmap(NULL, io.len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (io.map == MAP_FAILED) err(1, "mmap");
    pool_builder_t pb = {.mem = io.map, .size = io.len, .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize(&io.pool, (const NVNmemoryPoolBuilder *)&pb), "the pool of the commands is initialized");
    CHECK(h_nvnCommandBufferInitialize(&io.cmd, NULL), "the command buffer is initialized");
    h_nvnCommandBufferAddCommandMemory(&io.cmd, &io.pool, 0, CMD);
    CHECK(h_nvnTexturePoolInitialize(&io.ids, NULL, 0, 300), "the texture pool is initialized");
}
static uint8_t *io_slot(int i) { return io.map + 65536 + (size_t)i * (4u << 20); }
static void copy_out(fx *f, int slot) {   // CopyTextureToBuffer of every layer
    NVNcopyRegion r = {0, 0, 0, (int)f->w, (int)f->h, (int)f->layers};
    memset(io_slot(slot), 0xEE, f->image * f->layers);
    h_nvnCommandBufferCopyTextureToBuffer(&io.cmd, &f->tex, NULL, &r, (NVNbufferAddress)io_slot(slot), 0);
}
static void submit_begin(void) { h_nvnCommandBufferBeginRecording(&io.cmd); }
static void submit_end(void) {
    uint8_t *records = nvn_rec_linear(h_nvnCommandBufferEndRecording(&io.cmd), NULL);
    state_reset(); memset(&R, 0, sizeof R);
    mtl_sub_begin(); mtl_exec(records); mtl_sub_commit(); mtl_finish_gpu();
    free(records);
    CHECK(!mtl_last_commit_error(), "the GPU has no error");
}
static void both_read(fx *f, fx *g, const char *label, const char *label2) {   // one submission that reads f, then g
    submit_begin(); copy_out(f, 0); copy_out(g, 1); submit_end();
    matches(f, io_slot(0), label); matches(g, io_slot(1), label2);
}
static void one_read(fx *f, const char *label) { submit_begin(); copy_out(f, 0); submit_end(); matches(f, io_slot(0), label); }

static void one_nothing(void) { submit_begin(); submit_end(); }   // a submission that reads neither

typedef struct { const char *label; int target_a, target_b, format_a, format_b; unsigned layers, layer_b, layers_b, levels_a, levels_b; } pair;
static void steps_pair(const pair *p) {
    int c0 = checks, f0 = failed;
    fx f, g; fx_open_levels(&f, 256, 256, p->layers, p->levels_a, p->format_a);
    fx_over(&g, &f, p->target_b, p->layer_b, p->layers_b, p->levels_b, p->format_b);
    h_nvnTexturePoolRegisterTexture(&io.ids, 256, &f.tex, NULL); h_nvnTexturePoolRegisterTexture(&io.ids, 257, &g.tex, NULL);
    unsigned l = p->layer_b;
    fill_all(&f, 0x30); store(&f);
    both_read(&f, &g, "the first upload holds the model", "and so does the second texture's");

    // Into the first, then into the second: each reads what was written through the other
    fill(&f, l, 0, 0, 64, 64, 0x50); write_rect(&f, l, 0, 0, 64, 64);
    both_read(&f, &g, "a rectangle is in the texture it was written into", "a rectangle written into one texture is in the other over the same storage");
    fill(&g, 0, 32 * g.bw, 32 * g.bh, 16 * g.bw, 16 * g.bh, 0x70); write_rect(&g, 0, 32 * g.bw, 32 * g.bh, 16 * g.bw, 16 * g.bh);
    both_read(&g, &f, "a rectangle written into the second texture is in it", "and in the first");

    // Both written, the second before anything read what went into the first: in two submissions, then in one
    fill(&f, l, 64, 0, 32, 32, 0x81); write_rect(&f, l, 64, 0, 32, 32); one_nothing();
    fill(&g, 0, 0, 32 * g.bh, 8 * g.bw, 8 * g.bh, 0x82); write_rect(&g, 0, 0, 32 * g.bh, 8 * g.bw, 8 * g.bh);
    both_read(&f, &g, "both written in two submissions: the first texture holds both rectangles", "both written in two submissions: the second texture holds both rectangles");
    fill(&f, l, 128, 0, 32, 32, 0x91); write_rect(&f, l, 128, 0, 32, 32);
    fill(&g, 0, 0, 48 * g.bh, 8 * g.bw, 8 * g.bh, 0x92); write_rect(&g, 0, 0, 48 * g.bh, 8 * g.bw, 8 * g.bh);
    both_read(&f, &g, "both written before one submission: the first texture holds both rectangles", "both written before one submission: the second texture holds both rectangles");
    fill(&g, 0, 8 * g.bw, 40 * g.bh, 8 * g.bw, 8 * g.bh, 0x98); storage_write(&g, 0, 8 * g.bw, 40 * g.bh, 8 * g.bw, 8 * g.bh);
    fill(&f, l, 128, 64, 32, 32, 0x99); write_rect(&f, l, 128, 64, 32, 32);
    both_read(&g, &f, "a write of the game's own, then a rectangle through the first: the second texture holds both", "a write of the game's own, then a rectangle through the first: the first holds both");
    fill(&f, l, 192, 0, 32, 32, 0xa1); write_rect(&f, l, 192, 0, 32, 32);
    fill(&g, 0, 16 * g.bw, 48 * g.bh, 8 * g.bw, 8 * g.bh, 0xa2); write_rect(&g, 0, 16 * g.bw, 48 * g.bh, 8 * g.bw, 8 * g.bh);
    fill(&f, l, 192, 64, 32, 32, 0xa3); write_rect(&f, l, 192, 64, 32, 32);
    both_read(&g, &f, "written in turn before one submission: the second texture holds every rectangle", "written in turn before one submission: the first texture holds every rectangle");

    h_nvnTexturePoolRegisterTexture(&io.ids, 256, NULL, NULL); h_nvnTexturePoolRegisterTexture(&io.ids, 257, NULL, NULL);
    fx_close(&g); fx_close(&f);
    report(p->label, "pair", c0, f0);
}

// A texture whose storage lies inside one host page is its page's edge whole: its bytes as uploaded are kept, and a write that leaves them as they were is no change to it
// (pkg_edges_clean). After a rectangle was staged, the game writing the uploaded bytes back is one
static void steps_small(const char *label, int format_a, int format_b, uint32_t w) {   // format_b 0: one texture alone
    int c0 = checks, f0 = failed;
    fx f, g; fx_open(&f, w, w, 1, format_a);
    CHECK(f.t->L.size < 16384, "the texture lies inside one host page");
    if (format_b) { fx_over(&g, &f, NVN_TEXTURE_TARGET_2D, 0, 1, 1, format_b); h_nvnTexturePoolRegisterTexture(&io.ids, 256, &f.tex, NULL); h_nvnTexturePoolRegisterTexture(&io.ids, 257, &g.tex, NULL); }
    for (int i = 0; i < (format_b ? 4 : 1); i++) {   // written through the one or the other, read by both or by the one it was not written through
        fx *a = i & 1 ? &g : &f, *b = !format_b ? NULL : i & 1 ? &f : &g;
        fill_all(&f, 0x30); store(&f);
        one_read(a, "small texture: the upload"); if (b) one_read(b, "small texture: the other's upload");
        fill(a, 0, 4 * a->bw, 4 * a->bh, 4 * a->bw, 4 * a->bh, 0x50); write_rect(a, 0, 4 * a->bw, 4 * a->bh, 4 * a->bw, 4 * a->bh);
        if (i < 2) one_read(a, "small texture: a rectangle"); else one_nothing();
        if (b) one_read(b, "small texture: a rectangle written through the other");
        fill_all(&f, 0x30); store(&f);
        if (i < 2) one_read(a, "small texture: the game wrote the bytes of the upload back over the rectangle");
        if (b) one_read(b, "small texture: the game wrote the bytes of the upload back over the other's rectangle");
    }
    if (format_b) { h_nvnTexturePoolRegisterTexture(&io.ids, 256, NULL, NULL); h_nvnTexturePoolRegisterTexture(&io.ids, 257, NULL, NULL); fx_close(&g); }
    fx_close(&f);
    report(label, "small", c0, f0);
}

// A rectangle in the second level, which a copy of the first level alone does not bring to the other texture
static void level_io(fx *f, const uint8_t *write, uint8_t *read) {
    NVNtextureView v; h_nvnTextureViewSetDefaults(&v); h_nvnTextureViewSetLevels(&v, 1, 1);
    NVNcopyRegion r = {0, 0, 0, (int)(f->w / 2), (int)(f->h / 2), 1}, part = {0, 0, 0, (int)(f->w / 4), (int)(f->h / 4), 1};
    if (write) h_nvnTextureWriteTexels(&f->tex, &v, &part, write);
    if (read) { submit_begin(); h_nvnCommandBufferCopyTextureToBuffer(&io.cmd, &f->tex, &v, &r, (NVNbufferAddress)io_slot(0), 0); submit_end(); memcpy(read, io_slot(0), f->image / 4); }
}
static void steps_level(const char *label, int format_a, int format_b) {
    int c0 = checks, f0 = failed;
    fx f, g; fx_open_levels(&f, 256, 256, 1, 3, format_a); fx_over(&g, &f, NVN_TEXTURE_TARGET_2D, 0, 1, 3, format_b);
    fill_all(&f, 0x30); store(&f); both_read(&f, &g, "the first upload holds the model", "and so does the second texture's");
    size_t n = f.image / 4, row = f.pitch / 2; uint8_t *px = malloc(n), *got = malloc(n), *want = calloc(1, n);   // the level's storage is zero
    if (!px || !got || !want) errx(1, "out of memory");
    for (int i = 0; i < 2; i++) {
        memset(px, 0x61 + i, n); level_io(i ? &g : &f, px, NULL);
        for (size_t y = 0; y < n / row / 2; y++) memset(want + y * row, 0x61 + i, row / 2);
        level_io(i ? &g : &f, NULL, got); CHECK(!memcmp(got, want, n), "a rectangle in the second level is in the texture it was written into");
        level_io(i ? &f : &g, NULL, got); CHECK(!memcmp(got, want, n), "a rectangle in the second level is in the other texture");
    }
    both_read(&f, &g, "the first level is as it was", "and the second texture's");
    free(px); free(got); free(want); fx_close(&g); fx_close(&f);
    report(label, "level", c0, f0);
}

// What a stream of tiles costs: 16 submissions of 8 tiles each into the first texture, which is read in each. The second was read once before and is not read while they stream,
// then is read in each too. Uploads of a whole texture again (g_pkg_reuploads): none of the written one, one of the other at its next read, not one per tile
static uint64_t stream(fx *f, fx *g, uint8_t gen) {
    uint64_t r0 = g_pkg_reuploads;
    for (uint32_t i = 0; i < 16; i++) {
        for (uint32_t k = 0; k < 8; k++) { uint32_t x = k * 8 * f->bw, y = i * f->bh; fill(f, 0, x, y, f->bw, f->bh, (uint8_t)(gen + i + k)); write_rect(f, 0, x, y, f->bw, f->bh); }
        if (g) both_read(f, g, "a streamed tile is in the texture", "a streamed tile is in the second texture"); else one_read(f, "a streamed tile is in the texture");
    }
    return g_pkg_reuploads - r0;
}
static void steps_cost(const char *label, int format_a, int format_b, int copied, int on) {   // copied: a pair the host brings up to date by a copy
    int c0 = checks, f0 = failed;
    fx f, g; fx_open(&f, 256, 256, 1, format_a); fx_over(&g, &f, NVN_TEXTURE_TARGET_2D, 0, 1, 1, format_b);
    h_nvnTexturePoolRegisterTexture(&io.ids, 256, &f.tex, NULL); h_nvnTexturePoolRegisterTexture(&io.ids, 257, &g.tex, NULL);
    fill_all(&f, 0x30); store(&f);
    one_read(&f, "the first upload holds the model");
    uint64_t alone = stream(&f, NULL, 0x40);
    one_read(&g, "the second texture is uploaded with the tiles");
    uint64_t unused = stream(&f, NULL, 0x60), r0 = g_pkg_reuploads;
    one_read(&g, "the second texture, read again after the tiles were streamed, holds them");
    uint64_t next = g_pkg_reuploads - r0, used = stream(&f, &g, 0x80);
    printf("   %-8s cost     re-uploads: 128 tiles in 16 submissions, no second texture %llu; one not read meanwhile %llu, at its next read %llu; one read in each %llu\n", label,
           (unsigned long long)alone, (unsigned long long)unused, (unsigned long long)next, (unsigned long long)used);
    if (on) {
        CHECK(!alone && !unused, "streaming tiles uploads nothing whole again, with or without a second texture that nothing reads");
        CHECK(next == !copied, "the second texture is brought up to date once, at its next read");
        CHECK(used == (copied ? 0 : 16), "and once a submission while it is read, the written one never");
    }
    h_nvnTexturePoolRegisterTexture(&io.ids, 256, NULL, NULL); h_nvnTexturePoolRegisterTexture(&io.ids, 257, NULL, NULL);
    fx_close(&g); fx_close(&f);
    report(label, "cost", c0, f0);
}

// The second texture found by its texture ID, bound or through the pool's table, in the submission that takes the rectangle; the first given up as idle with a rectangle waiting;
// and the second written by the GPU in the submission that takes one, and in one that was running when it was written
static id<MTLTexture> by_id(int id_, int table) {
    __unsafe_unretained id<MTLBuffer> t = nil; id<MTLTexture> v;
    os_unfair_lock_lock(&g_rmu);
    if (table) pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &t);
    v = table ? (__bridge id<MTLTexture>)g_treg[id_].view : tex_by_id(id_);
    if (table && v) CHECK(((const uint64_t *)((const uint8_t *)t.contents + DMSH_POOL_HEAD))[id_] == v.gpuResourceID._impl, "the pool's table names the ID's texture");
    os_unfair_lock_unlock(&g_rmu);
    return v;
}
static void steps_look(void) {
    int c0 = checks, f0 = failed;
    fx f, g; fx_open(&f, 256, 256, 1, NVN_FORMAT_RGBA_DXT1); fx_over(&g, &f, NVN_TEXTURE_TARGET_2D, 0, 1, 1, NVN_FORMAT_RGBA_DXT1_SRGB);
    h_nvnTexturePoolRegisterTexture(&io.ids, 256, &f.tex, NULL); h_nvnTexturePoolRegisterTexture(&io.ids, 257, &g.tex, NULL);
    fill_all(&f, 0x30); store(&f); both_read(&f, &g, "the first upload holds the model", "and so does the second texture's");
    for (int i = 0; i < 6; i++) {
        uint32_t x = 32 * (uint32_t)i; int table = i & 1;
        if (table) { mtl_sub_begin(); by_id(257, 1); mtl_sub_commit(); mtl_finish_gpu(); }   // the table as it stands: the look above left a note to take the ID again, which would find the write too
        fill(&f, 0, x, 0, 32, 32, (uint8_t)(0x50 + i)); write_rect(&f, 0, x, 0, 32, 32);
        mtl_sub_begin(); id<MTLTexture> a = by_id(256, table), b = by_id(257, table);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the submission completes");
        holds(&f, a, table ? "through the pool's table the texture holds the rectangle" : "bound by its ID the texture holds the rectangle");
        holds(&g, b, table ? "through the pool's table the second texture holds it in the same submission" : "bound by its ID the second texture holds it in the same submission");
    }
    // Everything but the second texture counts as idle: the first has a rectangle waiting
    fill(&f, 0, 0, 64, 32, 32, 0x71); write_rect(&f, 0, 0, 64, 32, 32);
    pkg_shared(g.t)->used_tu = g_tu_now + 1; h_nvnTexturePoolRegisterTexture(&io.ids, 256, NULL, NULL); h_nvnTexturePoolRegisterTexture(&io.ids, 257, NULL, NULL);
    pkg_evict_idle(0, NULL);
    both_read(&g, &f, "a rectangle that waited while idle textures were given up is in the second texture", "and in the first");
    // The GPU writes the second texture after the CPU wrote the first
    for (int i = 0; i < 2; i++) {
        NVNcopyRegion r = {128, 128 + 32 * i, 0, 32, 32, 1}; uint32_t y = 128 + 32 * (uint32_t)i;
        fill(&g, 0, 128, y, 32, 32, (uint8_t)(0x81 + i)); uint8_t *px = pixels_of(&g, 0, 128, y, 32, 32); memcpy(io_slot(2), px, 8 * 8 * 8); free(px);
        fill(&f, 0, 0, y, 32, 32, (uint8_t)(0x91 + i));
        if (!i) write_rect(&f, 0, 0, y, 32, 32);
        submit_begin(); h_nvnCommandBufferCopyBufferToTexture(&io.cmd, (NVNbufferAddress)io_slot(2), &g.tex, NULL, &r, 0); if (!i) copy_out(&g, 0);
        uint8_t *records = nvn_rec_linear(h_nvnCommandBufferEndRecording(&io.cmd), NULL);
        state_reset(); memset(&R, 0, sizeof R);
        mtl_sub_begin(); if (i) write_rect(&f, 0, 0, y, 32, 32);   // as the game's thread writes while this one replays
        mtl_exec(records); mtl_sub_commit(); mtl_finish_gpu();
        free(records);
        if (!i) matches(&g, io_slot(0), "the second texture holds the rectangle and what the GPU wrote after it");
        submit_begin(); copy_out(&g, 0); submit_end();
        size_t at = (size_t)(y / 4) * g.pitch + 32 * 8; int kept = 1;
        for (size_t k = 0; k < 8; k++) kept &= !memcmp(io_slot(0) + at + k * g.pitch, g.model + at + k * g.pitch, 64);
        CHECK(kept, "what the GPU wrote into the second texture stays in it");
    }
    fx_close(&g); fx_close(&f);
    report("BC1/sRGB", "look", c0, f0);
}

// The GPU clears the second texture after a rectangle was written through the first, and another rectangle follows: the storage does not hold the clear, so the second texture must not be
// taken from it whole
static void steps_clear(void) {
    int c0 = checks, f0 = failed;
    fx f, g; fx_open(&f, 256, 256, 2, NVN_FORMAT_RGBA8); fx_over(&g, &f, NVN_TEXTURE_TARGET_2D, 0, 1, 1, NVN_FORMAT_RGBA8);
    fill_all(&f, 0x30); store(&f); both_read(&f, &g, "the first upload holds the model", "and so does the second texture's");
    NVNcopyRegion r = {128, 128, 0, 64, 64, 1}; const float color[4] = {1, 0, 0, 1};
    for (uint32_t i = 0; i < 3; i++) {
        fill(&f, 0, 32 * i, 0, 32, 32, (uint8_t)(0x50 + i)); write_rect(&f, 0, 32 * i, 0, 32, 32);
        submit_begin(); if (!i) h_nvnCommandBufferClearTexture(&io.cmd, &g.tex, NULL, &r, color, 15); copy_out(&g, 0); submit_end();
        const uint8_t *a = io_slot(0); int kept = 1; static const uint8_t red[4] = {255, 0, 0, 255};
        for (uint32_t y = 0; y < 64; y++) for (uint32_t x = 0; x < 64; x++) kept &= !memcmp(a + (128 + y) * g.pitch + (128 + x) * 4, red, 4);
        CHECK(kept, "what the GPU cleared in the second texture stays cleared");
        if (!i) CHECK(gws_owned((uintptr_t)g.t->mem, (uintptr_t)g.t->mem + g.t->L.size), "the storage counts as the GPU's after the clear, though a rectangle written before it was taken later");
    }
    fx_close(&g); fx_close(&f);
    report("array/layer", "clear", c0, f0);
}

// 40 textures with a second one each, all written before one submission
static void steps_many(void) {
    int c0 = checks, f0 = failed; enum { N = 40 };
    static fx f[N], g[N];
    for (int i = 0; i < N; i++) {
        fx_open(&f[i], 64, 64, 1, NVN_FORMAT_RGBA8); fx_over(&g[i], &f[i], NVN_TEXTURE_TARGET_2D, 0, 1, 1, i & 1 ? NVN_FORMAT_R32UI : NVN_FORMAT_RGBA8_SRGB);
        fill_all(&f[i], 0x30); store(&f[i]);
    }
    for (int i = 0; i < N; i++) both_read(&f[i], &g[i], "the first upload holds the model", "and so does the second texture's");
    for (int i = 0; i < N; i++) { fill(&f[i], 0, 8, 8, 16, 16, (uint8_t)(0x50 + i)); write_rect(&f[i], 0, 8, 8, 16, 16); }
    for (int i = 0; i < N; i++) one_read(&g[i], "of 40 textures written before one submission, each one's second texture holds the rectangle");
    for (int i = 0; i < N; i++) { fx_close(&g[i]); fx_close(&f[i]); }
    report("RGBA8", "many", c0, f0);
}

// A thread that writes through both textures while this one submits: when it is done, both hold everything. Not run on an uncompressed pair: the copy that brings its other texture up to
// date stores the whole image back into the storage (ua_sync_tex, gsb_store), over what the CPU wrote there meanwhile
typedef struct { fx *f, *g; _Atomic int done; } writer;
static void *writes(void *a) {
    writer *w = a;
    for (uint32_t i = 0; i < 408; i++) {
        fx *t = i % 3 ? w->f : w->g; uint32_t x = (i * 7 % 64) * t->bw, y = (i * 11 % 64) * t->bh;
        fill(t, 0, x, y, t->bw, t->bh, (uint8_t)i);
        if (i % 16 == 15) storage_write(t, 0, x, y, t->bw, t->bh); else write_rect(t, 0, x, y, t->bw, t->bh);
        if (i % 8 == 7) usleep(i == 399 ? 50000 : 200);   // the last write into the storage is taken by a submission, so that the rectangles after it are not brought by the upload for it
    }
    atomic_store(&w->done, 1);
    return NULL;
}
static void steps_thread(const char *label, int format_a, int format_b) {
    int c0 = checks, f0 = failed;
    for (int i = 0; i < 5; i++) {
        fx f, g; fx_open(&f, 256, 256, 1, format_a); fx_over(&g, &f, NVN_TEXTURE_TARGET_2D, 0, 1, 1, format_b);
        fill_all(&f, 0x30); store(&f); both_read(&f, &g, "the first upload holds the model", "and so does the second texture's");
        writer w = {.f = &f, .g = &g}; pthread_t th; if (pthread_create(&th, NULL, writes, &w)) err(1, "pthread_create");
        int c1 = checks; while (!atomic_load(&w.done)) { submit_begin(); copy_out(&f, 0); copy_out(&g, 1); submit_end(); }
        checks = c1 + 1;   // however many submissions it took
        pthread_join(th, NULL);
        readback(&f, 0, 0, 0, f.w, f.h, "written by another thread during the submissions: the storage holds every rectangle");
        both_read(&f, &g, "written by another thread during the submissions: the first texture holds every rectangle", "written by another thread during the submissions: the second texture holds every rectangle");
        fx_close(&g); fx_close(&f);
    }
    report(label, "thread", c0, f0);
}

int main(int argc, char **argv) {
    const char *e;
    int on = argc > 1 ? atoi(argv[1]) : (e = getenv("DM_NVN_WT_SUBREGION")) ? atoi(e) : 1;
    static const struct { int format; const char *label; } c[] = {
        {NVN_FORMAT_RGBA8, "RGBA8"}, {NVN_FORMAT_R8, "R8"}, {NVN_FORMAT_RGBA16F, "RGBA16F"}, {NVN_FORMAT_RGB_DXT1, "DXT1"}, {NVN_FORMAT_RGBA_DXT3, "DXT3"},
    };
    mtl_init();
    crash_install();   // a write that meets a page protected meanwhile faults, as the game's do (steps_thread)
    for (unsigned i = 0; i < sizeof c / sizeof *c; i++) {
        if (i < 3) steps(c[i].format, c[i].label, on);
        steps_array(c[i].format, c[i].label, on);
        steps_shared(c[i].format, c[i].label, on);
    }
    enum { D2 = NVN_TEXTURE_TARGET_2D, DA = NVN_TEXTURE_TARGET_2D_ARRAY };
    static const pair pairs[] = {
        {"BC1/sRGB", D2, D2, NVN_FORMAT_RGBA_DXT1, NVN_FORMAT_RGBA_DXT1_SRGB, 1, 0, 1, 1, 1},
        {"BC1 7/1", D2, D2, NVN_FORMAT_RGBA_DXT1, NVN_FORMAT_RGBA_DXT1, 1, 0, 1, 7, 1},
        {"RGBA8 9/1", D2, D2, NVN_FORMAT_RGBA8, NVN_FORMAT_RGBA8, 1, 0, 1, 9, 1},
        {"RGBA8/sRGB", D2, D2, NVN_FORMAT_RGBA8, NVN_FORMAT_RGBA8_SRGB, 1, 0, 1, 1, 1},
        {"RGBA8/R32UI", D2, D2, NVN_FORMAT_RGBA8, NVN_FORMAT_R32UI, 1, 0, 1, 1, 1},
        {"array/sRGB", DA, DA, NVN_FORMAT_RGBA8, NVN_FORMAT_RGBA8_SRGB, 2, 0, 2, 1, 1},
        {"array/R32UI", DA, DA, NVN_FORMAT_RGBA8, NVN_FORMAT_R32UI, 2, 0, 2, 1, 1},
        {"array/layer", DA, D2, NVN_FORMAT_RGBA8, NVN_FORMAT_RGBA8, 4, 2, 1, 1, 1},
        {"array/part", DA, DA, NVN_FORMAT_RGBA8, NVN_FORMAT_RGBA8_SRGB, 4, 1, 2, 1, 1},
        {"2D/array 1", D2, DA, NVN_FORMAT_RGBA8, NVN_FORMAT_RGBA8, 1, 0, 1, 1, 1},
        {"BC1/RG32UI", D2, D2, NVN_FORMAT_RGBA_DXT1, NVN_FORMAT_RG32UI, 1, 0, 1, 1, 1},
    };
    io_open();
    for (unsigned i = 0; i < sizeof pairs / sizeof *pairs; i++) steps_pair(&pairs[i]);
    steps_small("RGBA8", NVN_FORMAT_RGBA8, 0, 32); steps_small("RGBA8/R32UI", NVN_FORMAT_RGBA8, NVN_FORMAT_R32UI, 32);
    steps_small("BC1/sRGB", NVN_FORMAT_RGBA_DXT1, NVN_FORMAT_RGBA_DXT1_SRGB, 128); steps_small("BC1/RG32UI", NVN_FORMAT_RGBA_DXT1, NVN_FORMAT_RG32UI, 128);
    steps_level("RGBA8/R32UI", NVN_FORMAT_RGBA8, NVN_FORMAT_R32UI); steps_level("RGBA8/sRGB", NVN_FORMAT_RGBA8, NVN_FORMAT_RGBA8_SRGB);
    steps_cost("BC1/sRGB", NVN_FORMAT_RGBA_DXT1, NVN_FORMAT_RGBA_DXT1_SRGB, 0, on); steps_cost("RGBA8/R32UI", NVN_FORMAT_RGBA8, NVN_FORMAT_R32UI, 1, on);
    steps_cost("BC1/RG32UI", NVN_FORMAT_RGBA_DXT1, NVN_FORMAT_RG32UI, 1, on);
    steps_look(); steps_clear(); steps_many();
    steps_thread("BC1/sRGB", NVN_FORMAT_RGBA_DXT1, NVN_FORMAT_RGBA_DXT1_SRGB);
    printf("t_wt_fallback %d: %d checks, %d failed\n", on, checks, failed);
    return failed ? 1 : 0;
}
