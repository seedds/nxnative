// An uncompressed 2D texture the CPU wrote, over storage the GPU has not written (nvn_mtl.m tex_cpu_content): its storage is its content at first use, flushed or not, and a later CPU
// write is uploaded. Once the GPU writes its storage it becomes a GPU texture with the content it has (cpu_unc_drop), and CPU writes are no longer uploaded. Over storage the GPU already
// writes it stays a GPU texture, unless the CPU has rewritten that storage since. Mario Kart World's terrain patches: R16, RG8, RGBA8, R11G11B10F and RGBA16 in a CPU_CACHED pool, never
// flushed, were zeros and every patch a flat plane. Ocarina of Time's terrain height and blend maps lie in the pool its normal maps are drawn into: zeros, and holes in the ground.
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(label, c) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)
static void finish(void) { CHECK("submission completes", mtl_wait(mtl_sub_commit(), 5000000000ull)); CHECK("GPU has no error", !mtl_last_commit_error()); }
enum { SIZE = 16, LARGE = 256, POOL = 1 << 20 };
static void fill(tex_t *t, void *mem, uint8_t v) {
    uint32_t w = t->d.width, h = t->d.height;
    uint8_t *linear = malloc((size_t)w * h * 4);
    for (uint32_t i = 0; i < w * h; i++) {
        linear[i * 4] = v;
        linear[i * 4 + 1] = v + 1;
        linear[i * 4 + 2] = v + 2;
        linear[i * 4 + 3] = 255;
    }

    CHECK("fixture swizzle succeeds", !nvn_swizzle(&t->d, 0, 0, linear, w * 4, mem));
    free(linear);
}
static void gpu_read_region(id<MTLTexture> image, unsigned level, unsigned slice, unsigned x, unsigned y, unsigned z, unsigned w, unsigned h, unsigned d, size_t row, size_t img, uint8_t *out_buf) {
    static id<MTLCommandQueue> queue; if (!queue) queue = [g_dev newCommandQueue];
    id<MTLTexture> src = image.parentTexture ?: image;
    id<MTLBuffer> buf = [g_dev newBufferWithLength:img * d options:MTLResourceStorageModeShared];
    if (!src || !buf) { fprintf(stderr, "gpu_read_region: no buffer\n"); return; }
    id<MTLCommandBuffer> cb = [queue commandBuffer]; id<MTLBlitCommandEncoder> be = [cb blitCommandEncoder];
    int is3d = src.textureType == MTLTextureType3D;
    for (unsigned i = 0; i < d; i++)
        [be copyFromTexture:src sourceSlice:is3d ? 0 : slice + i sourceLevel:level sourceOrigin:MTLOriginMake(x, y, is3d ? z + i : 0)
                 sourceSize:MTLSizeMake(w, h, 1) toBuffer:buf destinationOffset:(size_t)i * img destinationBytesPerRow:row destinationBytesPerImage:img];
    [be endEncoding]; [cb commit]; [cb waitUntilCompleted];
    CHECK("gpu region readback completes", cb.status == MTLCommandBufferStatusCompleted);
    memcpy(out_buf, buf.contents, img * d);
}
static void direct_write_rect(const tex_t *t, unsigned level, unsigned layer, const NVNcopyRegion *r, const uint8_t *src, size_t row, int bw, int bh, int bpb) {
    uint32_t row_bytes, rows, slices, gbpb; uint64_t base; unsigned th, td;
    CHECK("direct_write_rect geom ok", !nvn_deswizzle_geom(&t->d, level, layer, &row_bytes, &rows, &slices, &base, &th, &td, &gbpb) && (int)gbpb == bpb);
    uint32_t x0 = (uint32_t)(r->xoffset / bw) * (uint32_t)bpb, y0 = (uint32_t)(r->yoffset / bh);
    size_t wb = (size_t)((r->width + bw - 1) / bw) * (size_t)bpb, hb = (size_t)((r->height + bh - 1) / bh);
    uint32_t lb = nvn_tex_level_gobs(&t->d, level) * 64u; if (lb < row_bytes) lb = row_bytes;
    uint32_t x1 = x0 + (uint32_t)wb - 1, y1 = y0 + (uint32_t)hb - 1;
    uint32_t bh_g = 1u << th, bd_g = 1u << td;
    uint64_t gobs_x = (lb + 63u) / 64u;
    uint64_t block = 512ull * bh_g * bd_g;
    uint64_t min_off = base + (y0 / (8u * bh_g)) * gobs_x * block + (x0 / 64u) * block + ((y0 % (8u * bh_g)) / 8u) * 512ull;
    uint64_t max_off = base + (y1 / (8u * bh_g)) * gobs_x * block + (x1 / 64u) * block + ((y1 % (8u * bh_g)) / 8u + 1u) * 512ull;
    if (max_off > t->L.size) max_off = t->L.size;
    dm_guest_write_prepare(t->mem + min_off, (size_t)(max_off - min_off));
    for (size_t y = 0; y < hb; y++)
        for (size_t x = 0; x < wb;) {
            uint32_t bx = x0 + (uint32_t)x; size_t n = 16 - bx % 16; if (n > wb - x) n = wb - x;
            memcpy(t->mem + base + nvn_bl_offset(bx, y0 + (uint32_t)y, 0, lb, rows, th, td, nvn_gob_order(&t->d)), src + y * row + x, n);
            x += n;
        }
}
static uint8_t first_red(id<MTLTexture> image) {   // the red of texel (3, 5), read through a blit: the texture is private
    static id<MTLCommandQueue> queue; if (!queue) queue = [g_dev newCommandQueue];
    id<MTLBuffer> out = [g_dev newBufferWithLength:4 options:MTLResourceStorageModeShared];
    if (!image || !out) { fprintf(stderr, "nothing to read back\n"); return 0; }
    id<MTLCommandBuffer> cb = [queue commandBuffer]; id<MTLBlitCommandEncoder> be = [cb blitCommandEncoder];
    [be copyFromTexture:image.parentTexture ?: image sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(3, 5, 0) sourceSize:MTLSizeMake(1, 1, 1) toBuffer:out destinationOffset:0 destinationBytesPerRow:4 destinationBytesPerImage:4];
    [be endEncoding]; [cb commit]; [cb waitUntilCompleted];
    CHECK("readback completes", cb.status == MTLCommandBufferStatusCompleted);
    return *(uint8_t *)out.contents;
}
static uint8_t stored_red(const tex_t *t) {   // the red of texel (3, 5) of level 0, as the storage holds it
    uint8_t *linear = malloc((size_t)t->d.width * t->d.height * 4);
    CHECK("fixture deswizzle succeeds", !nvn_deswizzle(&t->d, 0, 0, t->mem, linear, t->d.width * 4));
    uint8_t red = linear[(5 * t->d.width + 3) * 4];
    free(linear);
    return red;
}
static void gpu_clear(tex_t *t, float red) {   // a texture clear: recorded (the storage's span is stamped), replayed, completed
    mtl_tex_gpu_written(t);
    p_clear_tex c = {.tex = t, .r = {0, 0, 0, (int)t->d.width, (int)t->d.height, 1}, .mask = 15, .c.f = {red, 0, 0, 1}};
    mtl_sub_begin(); clear_tex(&c); finish();
}
static id<MTLTexture> resolve(tex_t *t) { mtl_sub_begin(); id<MTLTexture> image = tex_mtl(t); CHECK("texture resolves", image != nil); finish(); return image; }
typedef struct { void *mem; pool_t pool; tex_t t; } fixture;
static tex_t texture_at(fixture *f, uint64_t serial, uint64_t off, uint32_t size, int format, uint32_t tex_flags) {
    tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .serial = serial, .pool = &f->pool, .off = off, .mem = (uint8_t *)f->mem + off};
    t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = format, .width = size, .height = size, .depth = 1, .levels = 1, .samples = 1, .flags = tex_flags};
    nvn_tex_layout(&t.d, &t.L);
    return t;
}
static void setup(fixture *f, uint64_t serial, uint32_t pool_flags, int format, uint32_t tex_flags) {
    if (posix_memalign(&f->mem, getpagesize(), POOL)) {
        abort();
    }

    memset(f->mem, 0, POOL);
    f->pool = (pool_t){.magic = MAGIC('P', 'O', 'O', 'L'), .mem = f->mem, .size = POOL, .flags = pool_flags};
    mtl_pool_add(f->mem, POOL);
    nvn_dirty_add_range(f->mem, POOL);
    f->t = texture_at(f, serial, 0, SIZE, format, tex_flags);
}
static void teardown(fixture *f) {
    mtl_tex_release(&f->t);
    mtl_alias_drop_pool(&f->pool);
    nvn_dirty_remove_range(f->mem);
    mtl_pool_del(f->mem);
    mtl_drain();
    free(f->mem);
}
static const uint32_t CACHED = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED;

// The GPU writer must preserve bytes outside an unaligned region in either GOB
// order. Odd widths exercise both scalar edges of swz's 16-byte stores.
static void gpu_storage_edges(void) {
    int saved = nvn_gob_switch2;
    for (int gob = 0; gob <= 1; gob++) {
        nvn_gob_switch2 = gob;
        for (int minimal = 0; minimal <= 1; minimal++) {
            fixture f; setup(&f, 8100 + 10 * gob + minimal, CACHED, NVN_FORMAT_RG8, 0);
            tex_t t = texture_at(&f, 8200 + 10 * gob + minimal, 0x40000, 131, NVN_FORMAT_RG8,
                                  minimal ? NVN_TEXTURE_FLAGS_MINIMAL_LAYOUT : 0);
            gpu_clear(&t, 0.2f);
            p_clear_tex part = {.tex = &t, .r = {3, 5, 0, 27, 19, 1}, .mask = 15, .c.f = {0.8f, 0.4f, 0, 1}};
            mtl_tex_gpu_written(&t); mtl_sub_begin(); clear_tex(&part); finish();
            uint8_t *lin = malloc(131 * 131 * 2);
            int bad = nvn_deswizzle(&t.d, 0, 0, t.mem, lin, 131 * 2);
            for (int y = 0; y < 131 && !bad; y++) for (int x = 0; x < 131; x++) {
                int inside = x >= 3 && x < 30 && y >= 5 && y < 24;
                bad += lin[(y * 131 + x) * 2] != (inside ? 204 : 51);
                bad += lin[(y * 131 + x) * 2 + 1] != (inside ? 102 : 0);
            }
            CHECK("unaligned GPU storage region preserves all surrounding pixels in either layout/order", !bad);
            free(lin); mtl_tex_release(&t); teardown(&f);
        }
        fixture f; setup(&f, 8300 + gob, CACHED, NVN_FORMAT_RG8, 0);
        tex_t t = texture_at(&f, 8400 + gob, 0x40000, 129, NVN_FORMAT_RG8, 0);
        t.d.target = NVN_TEXTURE_TARGET_2D_ARRAY; t.d.depth = 3; nvn_tex_layout(&t.d, &t.L);
        CHECK("array storage fits its pool", t.off + t.L.size <= POOL);
        p_clear_tex all = {.tex = &t, .r = {0, 0, 0, 129, 129, 3}, .mask = 15, .c.f = {0.2f, 0.4f, 0, 1}};
        mtl_tex_gpu_written(&t); mtl_sub_begin(); clear_tex(&all); finish();
        p_clear_tex one = {.tex = &t, .r = {3, 5, 1, 27, 19, 1}, .mask = 15, .c.f = {0.8f, 0.6f, 0, 1}};
        mtl_tex_gpu_written(&t); mtl_sub_begin(); clear_tex(&one); finish();
        uint8_t *lin = malloc(129 * 129 * 2); int bad = 0;
        for (unsigned z = 0; z < 3; z++) {
            bad += nvn_deswizzle(&t.d, 0, z, t.mem, lin, 129 * 2);
            for (int y = 0; y < 129 && !bad; y++) for (int x = 0; x < 129; x++) {
                int inside = z == 1 && x >= 3 && x < 30 && y >= 5 && y < 24;
                bad += lin[(y * 129 + x) * 2] != (inside ? 204 : 51);
                bad += lin[(y * 129 + x) * 2 + 1] != (inside ? 153 : 102);
            }
        }
        CHECK("GPU storage writes the selected array slice without touching neighboring slices", !bad);
        free(lin); mtl_tex_release(&t); teardown(&f);
    }
    nvn_gob_switch2 = saved;
}

int main(void) {
    @autoreleasepool {
        mtl_init();
        gpu_storage_edges();
        fixture f;
        setup(&f, 7001, CACHED, NVN_FORMAT_RGBA8, 0);
        fill(&f.t, f.mem, 40);
        mtl_tex_init(&f.t);
        CHECK("at first use the storage is the content", first_red(resolve(&f.t)) == 40);
        dm_guest_write_prepare(f.mem, f.t.L.size); fill(&f.t, f.mem, 80);
        CHECK("a later CPU write is uploaded", first_red(resolve(&f.t)) == 80);
        mtl_tex_gpu_written(&f.t);
        CHECK("once the GPU writes its storage it keeps the content it has", first_red(resolve(&f.t)) == 80);
        CHECK("and is no longer CPU-written", !tex_cpu_written(&f.t));
        dm_guest_write_prepare(f.mem, f.t.L.size); fill(&f.t, f.mem, 120);
        CHECK("and a CPU write is no longer uploaded", first_red(resolve(&f.t)) == 80);
        teardown(&f);

        setup(&f, 7002, CACHED, NVN_FORMAT_RGBA8, 0);
        mtl_tex_gpu_written(&f.t);
        fill(&f.t, f.mem, 40);
        CHECK("over storage the GPU writes it is not taken from storage", !tex_cpu_content(&f.t));
        teardown(&f);

        setup(&f, 7004, CACHED, NVN_FORMAT_RGBA8, 0);
        tex_t target = texture_at(&f, 7005, 0x40000, SIZE, NVN_FORMAT_RGBA8, 0);
        mtl_tex_gpu_written(&target);
        fill(&f.t, f.mem, 40);
        CHECK("beside storage the GPU writes, in the same pool, it is taken from storage", tex_cpu_content(&f.t));
        teardown(&f);

        setup(&f, 7006, CACHED, NVN_FORMAT_RGBA8, 0);
        tex_t large = texture_at(&f, 7007, 0x40000, LARGE, NVN_FORMAT_RGBA8, 0);
        mtl_tex_gpu_written(&large);
        dm_guest_write_prepare(large.mem, large.L.size); fill(&large, large.mem, 40);
        CHECK("over storage the GPU wrote, then the CPU rewrote, it is taken from storage", tex_cpu_content(&large));
        mtl_tex_gpu_written(&large);
        mtl_sub_begin(); cpu_unc_drop(); finish();
        CHECK("and the GPU's next write there makes it a GPU texture", !tex_cpu_written(&large));
        CHECK("which then is not taken from storage again", !tex_cpu_content(&large));
        mtl_tex_release(&large);
        teardown(&f);

        setup(&f, 7008, CACHED, NVN_FORMAT_RGBA8, 0);
        large = texture_at(&f, 7009, 0x40000, LARGE, NVN_FORMAT_RGBA8, 0);
        tex_t upper = texture_at(&f, 7020, 0x40000 + large.L.size / 2, LARGE / 2, NVN_FORMAT_RGBA8, 0);
        tex_t lower = texture_at(&f, 7021, 0x40000, LARGE / 2, NVN_FORMAT_RGBA8, 0);
        mtl_tex_gpu_written(&large);
        dm_guest_write_prepare(upper.mem, upper.L.size); fill(&upper, upper.mem, 40);
        mtl_tex_gpu_written(&lower);
        CHECK("a GPU write over another part of the storage leaves the CPU's rewrite seen", tex_cpu_content(&upper));
        CHECK("and the part it wrote is the GPU's", gws_owned((uintptr_t)lower.mem, (uintptr_t)lower.mem + lower.L.size));
        mtl_tex_release(&upper);
        teardown(&f);

        // A span's sliver inside a texture (gws_sliver): less than a page of it, not covering it. Ocarina of Time's terrain tiles, GitHub issue #1566
        setup(&f, 7040, CACHED, NVN_FORMAT_RGBA8, 0);
        tex_t drawn = texture_at(&f, 7041, 0x40000, 68, NVN_FORMAT_RGBA8, 0);   // 40,960 bytes: it ends 8 KB into its third page
        uintptr_t pg = (uintptr_t)getpagesize(), drawn_end = (uintptr_t)drawn.mem + drawn.L.size, shared = drawn_end & ~(pg - 1);
        CHECK("fixture: the drawn texture ends inside a page", drawn_end != shared && drawn_end - shared < pg);
        tex_t filled = texture_at(&f, 7042, shared - (uintptr_t)f.mem, 68, NVN_FORMAT_RGBA8, 0);   // begins in that page: the drawn texture's span reaches 8 KB into it
        mtl_tex_gpu_written(&drawn);
        dm_guest_write_prepare(filled.mem, filled.L.size); fill(&filled, filled.mem, 40);
        CHECK("a neighbour's span reaching less than a page into a texture does not make it the GPU's", !gws_owned((uintptr_t)filled.mem, (uintptr_t)filled.mem + filled.L.size));
        CHECK("and the texture is taken from its storage", tex_cpu_content(&filled));
        CHECK("while the drawn texture stays the GPU's", gws_owned((uintptr_t)drawn.mem, drawn_end));
        mtl_tex_release(&filled); mtl_tex_release(&drawn);
        teardown(&f);

        setup(&f, 7043, CACHED, NVN_FORMAT_RGBA8, 0);   // a remnant of an old span between two newer ones (gws_set keeps the parts outside a new span), inside a texture the CPU then filled
        large = texture_at(&f, 7044, 0x40000, LARGE, NVN_FORMAT_RGBA8, 0);
        uintptr_t lo = (uintptr_t)large.mem, hi = lo + large.L.size, cut = lo + large.L.size / 2;
        mtl_tex_gpu_written(&large);
        pthread_mutex_lock(&g_gws_mu); gws_set(lo, cut); gws_set(cut + 2560, hi); pthread_mutex_unlock(&g_gws_mu);
        CHECK("fixture: three spans, the middle one 2,560 bytes", g_ngws >= 3 && g_gws[gws_find(cut)].lo == cut && g_gws[gws_find(cut)].hi == cut + 2560);
        dm_guest_write_prepare(large.mem, large.L.size); fill(&large, large.mem, 40);
        CHECK("a sub-page remnant of an old span inside a texture the CPU rewrote does not keep it the GPU's", !gws_owned(lo, hi));
        CHECK("and the texture is taken from its storage", tex_cpu_content(&large));
        mtl_tex_release(&large);
        teardown(&f);

        setup(&f, 7045, CACHED, NVN_FORMAT_RGBA8, 0);   // a texture smaller than a page over storage the GPU wrote stays the GPU's: the span covers it, and a neighbour's CPU write in its page is not its
        tex_t beside = texture_at(&f, 7046, f.t.L.size, SIZE, NVN_FORMAT_RGBA8, 0);
        mtl_tex_gpu_written(&f.t);
        dm_guest_write_prepare(beside.mem, beside.L.size); fill(&beside, beside.mem, 40);
        CHECK("a texture smaller than a page over storage the GPU wrote stays the GPU's", gws_owned((uintptr_t)f.t.mem, (uintptr_t)f.t.mem + f.t.L.size));
        CHECK("though a neighbour in its page is CPU-written", !tex_cpu_content(&f.t) && tex_cpu_content(&beside));
        mtl_tex_release(&beside);
        teardown(&f);

        // nvn_ft_poll's question of a registered texture the CPU wrote after its first use (mtl_tex_cpu_rewritten)
        setup(&f, 7030, CACHED, NVN_FORMAT_RGBA8, 0);
        large = texture_at(&f, 7031, 0x40000, LARGE, NVN_FORMAT_RGBA8, 0);
        dm_guest_write_prepare(large.mem, large.L.size); fill(&large, large.mem, 40);
        CHECK("a rewrite of storage the GPU never wrote is uploaded", mtl_tex_cpu_rewritten(&large) == MTL_REWRITE_UPLOADED && tex_cpu_written(&large));
        mtl_tex_gpu_written(&large);
        mtl_sub_begin(); cpu_unc_drop(); finish();
        CHECK("and the GPU's next write there makes it a GPU texture again", !tex_cpu_written(&large));
        dm_guest_write_prepare(large.mem, large.L.size); fill(&large, large.mem, 80);
        mtl_tex_gpu_written(&large);
        CHECK("a rewrite the GPU wrote over afterwards is the GPU's until the CPU rewrites it", mtl_tex_cpu_rewritten(&large) == MTL_REWRITE_GPU_NOW && !tex_cpu_written(&large));
        dm_guest_write_prepare(large.mem, large.L.size); fill(&large, large.mem, 120);
        CHECK("and the CPU's next rewrite is uploaded", mtl_tex_cpu_rewritten(&large) == MTL_REWRITE_UPLOADED && tex_cpu_written(&large));
        mtl_tex_release(&large);
        teardown(&f);

        setup(&f, 7032, CACHED, NVN_FORMAT_RGBA8, 0);   // a block-compressed texture: a GPU copy into it while registered lands in its storage too (tex_storage_dst)
        tex_t bc = texture_at(&f, 7033, 0x40000, LARGE, NVN_FORMAT_RGBA_DXT1, 0);
        dm_guest_write_prepare(bc.mem, bc.L.size); memset(bc.mem, 0x5a, bc.L.size);
        mtl_tex_gpu_written(&bc);
        CHECK("a block-compressed rewrite is uploaded though a GPU copy into it followed", mtl_tex_cpu_rewritten(&bc) == MTL_REWRITE_UPLOADED && tex_cpu_written(&bc));
        mtl_tex_release(&bc);
        teardown(&f);

        setup(&f, 7034, CACHED, NVN_FORMAT_RGBA8, 0);   // a second texture object over storage the GPU wrote through the first (the spans are by address)
        large = texture_at(&f, 7035, 0x40000, LARGE, NVN_FORMAT_RGBA8, 0);
        tex_t again = texture_at(&f, 7036, 0x40000, LARGE, NVN_FORMAT_RGBA8, 0);
        dm_guest_write_prepare(large.mem, large.L.size); fill(&large, large.mem, 40);
        mtl_tex_gpu_written(&large);
        CHECK("another texture over storage the GPU wrote after the CPU is the GPU's too", mtl_tex_cpu_rewritten(&again) == MTL_REWRITE_GPU_NOW);
        mtl_tex_release(&again); mtl_tex_release(&large);
        teardown(&f);

        setup(&f, 7022, NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED, NVN_FORMAT_RGBA8, 0);
        size_t spans = g_ngws;
        mtl_tex_gpu_written(&f.t);
        CHECK("storage the CPU cannot write gets no span", g_ngws == spans);
        teardown(&f);

        setup(&f, 7003, CACHED, NVN_FORMAT_RGBA8, 0);
        CHECK("storage of zeros is not taken", !tex_cpu_content(&f.t));
        teardown(&f);

        static const struct { const char *label; int format; uint32_t flags; } left_out[] = {
            {"a display texture stays a GPU texture", NVN_FORMAT_RGBA8, NVN_TEXTURE_FLAGS_DISPLAY},
            {"a video-decode texture stays a GPU texture", NVN_FORMAT_RGBA8, NVN_TEXTURE_FLAGS_VIDEO_DECODE},
            {"a shader image stays a GPU texture", NVN_FORMAT_RGBA8, NVN_TEXTURE_FLAGS_IMAGE},
            {"a compressible texture stays a GPU texture", NVN_FORMAT_RGBA8, NVN_TEXTURE_FLAGS_COMPRESSIBLE},
            {"a depth texture stays a GPU texture", NVN_FORMAT_DEPTH32F, 0},
        };
        for (unsigned i = 0; i < sizeof left_out / sizeof *left_out; i++) {
            setup(&f, 7010 + i, CACHED, left_out[i].format, left_out[i].flags);
            memset(f.mem, 0x55, f.t.L.size);
            CHECK(left_out[i].label, !tex_cpu_content(&f.t));
            teardown(&f);
        }

        // What the GPU writes into a GPU texture in storage the CPU can read reaches that storage, written there on the GPU in the same submission (gsb_store): Ocarina of Time moves
        // the terrain normal maps the GPU drew with memcpy and re-creates them at the new address
        atomic_store(&g_cur_frame, 100);
        setup(&f, 7060, CACHED, NVN_FORMAT_RGBA8, 0);
        large = texture_at(&f, 7061, 0x40000, 128, NVN_FORMAT_RGBA8, 0);
        uintptr_t llo = (uintptr_t)large.mem, lhi = llo + large.L.size;
        uint64_t stores = g_gsb_stores;
        gpu_clear(&large, 0.2f);
        CHECK("a clear of a GPU texture reaches its storage", stored_red(&large) == 51 && g_gsb_stores == stores + 1);
        CHECK("which stays the GPU's: the GPU's write is not the CPU's", gws_owned(llo, lhi) && !tex_cpu_written(&large) && mtl_tex_cpu_rewritten(&large) == MTL_REWRITE_GPU_NOW);
        tex_t moved = texture_at(&f, 7062, 0x60000, 128, NVN_FORMAT_RGBA8, 0);
        dm_guest_write_prepare(moved.mem, moved.L.size); memcpy(moved.mem, large.mem, large.L.size);
        CHECK("its storage moved with memcpy: a texture made there holds the clear", first_red(resolve(&moved)) == 51 && tex_cpu_written(&moved));
        // written in consecutive frames: every write is in the storage once its submission completes, and a copy right after the second finds the second (no quiet period)
        atomic_store(&g_cur_frame, 101); gpu_clear(&large, 0.4f);
        CHECK("a write the frame after another is in the storage at once", stored_red(&large) == 102);
        atomic_store(&g_cur_frame, 102); gpu_clear(&large, 0.6f);
        CHECK("and so is the next one", stored_red(&large) == 153 && g_gsb_stores == stores + 3 && gws_owned(llo, lhi));
        tex_t moved2 = texture_at(&f, 7068, 0x80000, 128, NVN_FORMAT_RGBA8, 0);
        dm_guest_write_prepare(moved2.mem, moved2.L.size); memcpy(moved2.mem, large.mem, large.L.size);
        CHECK("a memcpy right after the second write gives a texture with the second write", first_red(resolve(&moved2)) == 153);
        // a region: only its texels are written
        p_clear_tex part = {.tex = &large, .r = {8, 8, 0, 40, 24, 1}, .mask = 15, .c.f = {0.8f, 0, 0, 1}};
        mtl_tex_gpu_written(&large); mtl_sub_begin(); clear_tex(&part); finish();
        { uint8_t *lin = malloc(128 * 128 * 4); int bad = nvn_deswizzle(&large.d, 0, 0, large.mem, lin, 128 * 4);
          for (int y = 0; y < 128 && !bad; y++) for (int x = 0; x < 128; x++) bad += lin[(y * 128 + x) * 4] != ((x >= 8 && x < 48 && y >= 8 && y < 32) ? 204 : 153);
          CHECK("a cleared region reaches the storage, and only its texels", !bad); free(lin); }
        // another writer over the storage after the GPU texture's write: nothing of the GPU texture lands later over it, however many frames pass
        tex_t first = texture_at(&f, 7064, 0xa0000, 128, NVN_FORMAT_RGBA8, 0), image = texture_at(&f, 7065, 0xa0000, 128, NVN_FORMAT_RGBA8, NVN_TEXTURE_FLAGS_IMAGE);
        atomic_store(&g_cur_frame, 110); gpu_clear(&first, 0.2f);
        atomic_store(&g_cur_frame, 111); gpu_clear(&first, 0.4f);
        CHECK("a GPU texture drawn in two frames in a row holds the second in its storage", stored_red(&first) == 102);
        mtl_tex_release(&first);
        dm_guest_write_prepare(first.mem, first.L.size); fill(&first, first.mem, 77);   // the game reuses the storage
        for (int k = 112; k < 120; k++) { atomic_store(&g_cur_frame, (uint64_t)k); mtl_sub_begin(); finish(); }
        tex_t after = texture_at(&f, 7066, 0xa0000, 128, NVN_FORMAT_RGBA8, 0);
        CHECK("nothing of the older texture lands over the CPU's bytes, however many frames pass: a texture made there holds them", stored_red(&first) == 77 && first_red(resolve(&after)) == 77);
        mtl_tex_release(&after);
        uint64_t before = g_gsb_stores;
        gpu_clear(&image, 0.6f);   // a texture the rule leaves out (an image) drawn over it: its draw stays in its host texture
        CHECK("an image's clear is not stored", g_gsb_stores == before && stored_red(&first) == 77);
        mtl_tex_release(&image);
        // a texture smaller than a page
        mtl_tex_init(&f.t);
        gpu_clear(&f.t, 0.2f);
        CHECK("a texture smaller than a page is written into its storage", stored_red(&f.t) == 51);
        // Ocarina of Time's normal tiles: 260x260 RG8, 9 levels, each drawn on its own; its rows (520 bytes) are no multiple of 16, its small levels have lower block heights
        fixture g; setup(&g, 7069, CACHED, NVN_FORMAT_RGBA8, 0);
        tex_t tile = texture_at(&g, 7067, 0x40000, 260, NVN_FORMAT_RG8, 0); tile.d.levels = 9; nvn_tex_layout(&tile.d, &tile.L);
        CHECK("the tile fits in the pool", tile.off + tile.L.size <= POOL);
        mtl_tex_gpu_written(&tile); mtl_sub_begin();
        for (unsigned lv = 0; lv < 9; lv++) {
            p_clear_tex tc = {.tex = &tile, .has_view = 1, .r = {0, 0, 0, (int)MAX(260u >> lv, 1u), (int)MAX(260u >> lv, 1u), 1}, .mask = 15, .c.f = {(float)(lv + 1) / 51.f, 0.2f, 0, 1}};
            tc.view.set_levels = 1; tc.view.base_level = lv; clear_tex(&tc);
        }
        finish();
        { uint8_t *lin = malloc(260 * 260 * 2); int bad = 0;
          for (unsigned lv = 0; lv < 9; lv++) { unsigned w = MAX(260u >> lv, 1u);
              memset(lin, 0xEE, 260 * 260 * 2); bad += nvn_deswizzle(&tile.d, lv, 0, tile.mem, lin, w * 2) ? 1000 : 0;
              for (unsigned i = 0; i < w * w; i++) bad += lin[i * 2] != (lv + 1) * 5 || lin[i * 2 + 1] != 51; }
          CHECK("every level of a 260x260 RG8 tile reaches its storage, every texel", !bad); free(lin); }
        mtl_tex_release(&tile); teardown(&g); mtl_tex_release(&moved2); mtl_tex_release(&moved); mtl_tex_release(&large);
        teardown(&f);

        // A patterned GPU writeback distinguishes GOB orders where a uniform clear cannot. Exercise both captured texture orders through the real GPU storage kernel.
        for (int order = 0; order < 2; order++) {
            setup(&f, 7080 + order, CACHED, NVN_FORMAT_RGBA8, 0);
            f.t.d.gob_order = (uint16_t)order;
            uint8_t linear[SIZE * SIZE * 4], decoded[sizeof linear];
            for (size_t i = 0; i < sizeof linear; i++) linear[i] = (uint8_t)(i * 37u + (i >> 7));
            gsb_geo geo;
            CHECK("patterned GPU writeback geometry", !gsb_geom(&f.t, 0, 0, 1, NULL, &geo));
            uint64_t before_store = g_gsb_stores;
            mtl_sub_begin();
            id<MTLBuffer> src; size_t off = arena_alloc(sizeof linear, &src);
            memcpy((uint8_t *)src.contents + off, linear, sizeof linear);
            gsb_swz(&f.t, &geo, 1, src.gpuAddress + off, SIZE * 4, sizeof linear);
            finish();
            CHECK("patterned GPU writeback uses the texture's GOB order", g_gsb_stores == before_store + 1
                  && !nvn_deswizzle(&f.t.d, 0, 0, f.mem, decoded, SIZE * 4) && !memcmp(linear, decoded, sizeof linear));
            teardown(&f);
        }

        // Block-compressed render target (bcrt_attach): blocks cleared/rendered through an uncompressed same-block-size view into a CPU-visible BC4 array slice
        // must be mirrored back to guest storage at the target's real slice after bcrt_flush, without overwriting other layers.
        {
            setup(&f, 7090, CACHED, NVN_FORMAT_RGTC1_UNORM, 0);
            tex_t bc = texture_at(&f, 7091, 0x40000, SIZE, NVN_FORMAT_RGTC1_UNORM, 0);
            bc.d.target = NVN_TEXTURE_TARGET_2D_ARRAY; bc.d.depth = 2; nvn_tex_layout(&bc.d, &bc.L);
            mtl_tex_init(&bc);
            view_t bv = {.format = NVN_FORMAT_RGBA16UI, .set_format = 1, .min_layer = 1, .nlayers = 1, .set_layers = 1};
            uint64_t before_store = g_gsb_stores;
            mtl_sub_begin();
            state_reset(); memset(&R, 0, sizeof R);
            R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &bc; R.rt.cview[0] = bv; R.rt.has_cview[0] = 1;
            R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake((double)0x1234, (double)0x5678, (double)0x9abc, (double)0xdef0);
            CHECK("bcrt render pass opens", rp_begin() != nil);
            rp_end();
            finish();
            const uint8_t want_blk[8] = {0x34, 0x12, 0x78, 0x56, 0xbc, 0x9a, 0xf0, 0xde};
            uint8_t l0[4 * 4 * 8], l1[4 * 4 * 8];
            int ok_l0 = !nvn_deswizzle(&bc.d, 0, 0, bc.mem, l0, 4 * 8);
            int ok_l1 = !nvn_deswizzle(&bc.d, 0, 1, bc.mem, l1, 4 * 8);
            int zero_l0 = 1, match_l1 = 1;
            for (size_t i = 0; i < sizeof l0; i++) zero_l0 &= l0[i] == 0;
            for (size_t b = 0; b < 16; b++) match_l1 &= !memcmp(l1 + b * 8, want_blk, 8);
            CHECK("bcrt writeback mirrors rendered BC4 blocks to the target's real slice and leaves layer 0 untouched",
                  g_gsb_stores == before_store + 1 && ok_l0 && ok_l1 && zero_l0 && match_l1);
            mtl_tex_release(&bc);

            // A COMPRESSIBLE BC4 texture in a CPU-visible pool rendered via bcrt_attach is marked GPU-owned so nvn_ft_poll does not overwrite it from guest memory.
            tex_t bcc = texture_at(&f, 7092, 0x80000, SIZE, NVN_FORMAT_RGTC1_UNORM, NVN_TEXTURE_FLAGS_COMPRESSIBLE);
            mtl_tex_init(&bcc);
            view_t bcv = {.format = NVN_FORMAT_RGBA16UI, .set_format = 1};
            before_store = g_gsb_stores;
            mtl_sub_begin();
            state_reset(); memset(&R, 0, sizeof R);
            R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &bcc; R.rt.cview[0] = bcv; R.rt.has_cview[0] = 1;
            R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake((double)0x1111, (double)0x2222, (double)0x3333, (double)0x4444);
            CHECK("compressible bcrt render pass opens", rp_begin() != nil);
            rp_end();
            finish();
            CHECK("compressible bcrt target is GPU-owned and resists CPU-rewrite upload",
                  g_gsb_stores == before_store && mtl_tex_gpu_owned(bcc.serial) && mtl_tex_cpu_rewritten(&bcc) == MTL_REWRITE_GPU);
            mtl_tex_release(&bcc);
            teardown(&f);
        }

        // Misaligned 64x64 RGBA8 (16 KB, zero whole 16 KB host pages) previously written by the GPU, then explicitly written by the CPU (WriteTexels / packaged data)
        // on a sibling texture over the same offset (FINAL FANTASY TACTICS - The Ivalice Chronicles, GitHub issue #3876): explicit CPU storage writes clear g_gws so
        // reused storage uploads fresh CPU pixels instead of falling through to a stale GPU alias.
        {
            setup(&f, 7100, CACHED, NVN_FORMAT_RGBA8, 0);
            tex_t dst = texture_at(&f, 7101, 0x40200, 64, NVN_FORMAT_RGBA8, 0);
            uintptr_t slo = (uintptr_t)dst.mem, shi = slo + dst.L.size, wa, we;
            whole_pages(slo, shi, &wa, &we);
            CHECK("fixture: misaligned 64x64 RGBA8 spans zero whole host pages", dst.L.size == 0x4000 && we <= wa);
            mtl_tex_init(&dst);
            gpu_clear(&dst, 0.2f);
            CHECK("misaligned 64x64 GPU target is GPU-owned", first_red(resolve(&dst)) == 51 && gws_owned(slo, shi));
            mtl_tex_release(&dst);

            tex_t stage = texture_at(&f, 7102, 0x40200, 64, NVN_FORMAT_RGBA8, 0);
            tex_t writer = texture_at(&f, 7103, 0x40200, 64, NVN_FORMAT_RGBA8, 0);
            mtl_tex_init(&stage); mtl_tex_init(&writer);
            dm_guest_write_prepare(writer.mem, writer.L.size);
            fill(&writer, writer.mem, 200);
            mtl_tex_storage_cpu_written(&writer);
            mtl_tex_cpu_written(&writer);
            mtl_tex_release(&writer);
            CHECK("explicit CPU write on a sibling texture clears zero-whole-page GPU ownership", !gws_owned(slo, shi));
            CHECK("tex_cpu_content takes the sibling staging texture from storage", tex_cpu_content(&stage));
            CHECK("and mtl_tex_cpu_rewritten uploads it instead of leaving it to the GPU", mtl_tex_cpu_rewritten(&stage) == MTL_REWRITE_UPLOADED);
            CHECK("resolving the sibling staging texture sees the new CPU pixels", first_red(resolve(&stage)) == 200);
            mtl_tex_release(&stage);

            // Cutting the middle out of a larger GPU-written span clears only the written sub-range and keeps both outer remnants GPU-owned.
            large = texture_at(&f, 7104, 0x80000, LARGE, NVN_FORMAT_RGBA8, 0);
            tex_t mid = texture_at(&f, 7105, 0x80000 + 0x10200, 64, NVN_FORMAT_RGBA8, 0);
            uintptr_t llo = (uintptr_t)large.mem, lhi = llo + large.L.size, mlo = (uintptr_t)mid.mem, mhi = mlo + mid.L.size;
            mtl_tex_gpu_written(&large);
            mtl_tex_storage_cpu_written(&mid);
            CHECK("middle cut clears the written sub-range while keeping both outer GPU remnants",
                  !gws_owned(mlo, mhi) && gws_owned(llo, mlo) && gws_owned(mhi, lhi));
            mtl_tex_release(&mid); mtl_tex_release(&large);
            teardown(&f);
        }

        // Deferred rt_mirror batching, deduplication, and buffer-copy hazard ordering:
        // consecutive render passes into CPU-visible targets share one batched compute encoder on drain,
        // repeated writes to the same (serial, level, slice) deduplicate to one gsb_store,
        // unrelated buffer copies do not drain early, and an overlapping buffer copy drains first in order.
        {
            setup(&f, 7095, CACHED, NVN_FORMAT_RGBA8, 0);
            tex_t cube = texture_at(&f, 7096, 0x40000, 64, NVN_FORMAT_RGBA8, 0);
            cube.d.target = NVN_TEXTURE_TARGET_CUBEMAP; cube.d.depth = 6; cube.d.levels = 5;
            nvn_tex_layout(&cube.d, &cube.L);
            mtl_tex_init(&cube);
            uint64_t stores0 = g_gsb_stores;
            mtl_sub_begin();
            state_reset(); memset(&R, 0, sizeof R);
            uint64_t enc0 = g_cm_enc;
            for (int round = 0; round < 2; round++) {
                for (unsigned m = 0; m < 5; m++) {
                    view_t v = {.set_levels = 1, .base_level = m, .nlevels = 1, .set_layers = 1, .min_layer = 0, .nlayers = 1};
                    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &cube; R.rt.cview[0] = v; R.rt.has_cview[0] = 1;
                    R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(round == 0 ? 0.2 : (m + 1) / 8.0, 0.5, 0.25, 1.0);
                    CHECK("batched rt_mirror render pass opens", rp_begin() != nil);
                    rp_end();
                }
            }
            CHECK("10 consecutive passes open 0 intermediate compute encoders and deduplicate to 5 deferred mirrors",
                  g_cm_enc == enc0 + 10 && g_nrtmd == 5 && g_gsb_stores == stores0);
            finish();
            CHECK("commit drains all 5 deferred mirrors in 1 compute encoder with 5 deduplicated gsb_stores",
                  g_nrtmd == 0 && g_gsb_stores == stores0 + 5 && g_cm_enc == enc0 + 11);
            int mips_ok = 1;
            for (unsigned m = 0; m < 5; m++) {
                uint32_t side = 64u >> m;
                uint8_t *lin = malloc(side * side * 4);
                mips_ok &= !nvn_deswizzle(&cube.d, m, 0, cube.mem, lin, side * 4);
                uint8_t wr = (uint8_t)lrintf(((m + 1) / 8.0f) * 255.f);
                mips_ok &= abs(lin[0] - wr) <= 1 && abs(lin[1] - 128) <= 1 && abs(lin[2] - 64) <= 1 && lin[3] == 255;
                free(lin);
            }
            CHECK("every mip level in guest storage holds the second pass's exact colour", mips_ok);

            // Hazard ordering: an unrelated copy keeps g_rtmd deferred, while a copy reading the texture's storage drains first.
            tex_t tA = texture_at(&f, 7097, 0x80000, SIZE, NVN_FORMAT_RGBA8, 0);
            mtl_tex_init(&tA);
            uint64_t src_unrel = (uint64_t)(uintptr_t)((uint8_t *)f.mem + 0xa0000);
            uint64_t dst_unrel = (uint64_t)(uintptr_t)((uint8_t *)f.mem + 0xb0000);
            uint64_t dst_snap  = (uint64_t)(uintptr_t)((uint8_t *)f.mem + 0xc0000);
            mtl_sub_begin();
            state_reset(); memset(&R, 0, sizeof R);
            R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &tA; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0.2, 0.4, 0.6, 1.0);
            CHECK("hazard pass 1 opens", rp_begin() != nil); rp_end();
            CHECK("pass 1 mirrors lazily into g_rtmd", g_nrtmd == 1);
            sub_copy(src_unrel, dst_unrel, 256, 0);
            CHECK("unrelated buffer copy leaves g_rtmd deferred", g_nrtmd == 1);
            sub_copy((uint64_t)(uintptr_t)tA.mem, dst_snap, tA.L.size, 0);
            CHECK("buffer copy reading texture storage drains g_rtmd first", g_nrtmd == 0);
            R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &tA; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0.8, 0.6, 0.4, 1.0);
            CHECK("hazard pass 2 opens", rp_begin() != nil); rp_end();
            finish();
            uint8_t snap_lin[SIZE * SIZE * 4], final_lin[SIZE * SIZE * 4];
            int ok_snap = !nvn_deswizzle(&tA.d, 0, 0, (const uint8_t *)f.mem + 0xc0000, snap_lin, SIZE * 4);
            int ok_final = !nvn_deswizzle(&tA.d, 0, 0, tA.mem, final_lin, SIZE * 4);
            CHECK("overlapping copy captured pass 1 pixels while storage holds pass 2 pixels",
                  ok_snap && ok_final && abs(snap_lin[0] - 51) <= 1 && abs(snap_lin[1] - 102) <= 1
                  && abs(final_lin[0] - 204) <= 1 && abs(final_lin[1] - 153) <= 1);
            mtl_tex_release(&cube); mtl_tex_release(&tA);
            teardown(&f);
        }

        // Contiguous-slice coalescing and single-barrier batched drain (rt_mirror_defer / rt_mirror_drain):
        // six faces of two 2-mip cubemaps attached out of order coalesce to 4 deferred runs (1 per cubemap mip)
        // and drain in 1 compute encoder with 1 intra-encoder barrier instead of 47.
        {
            setup(&f, 7100, CACHED, NVN_FORMAT_RGBA8, 0);
            tex_t cubeA = texture_at(&f, 7101, 0x40000, 32, NVN_FORMAT_RGBA8, 0);
            cubeA.d.target = NVN_TEXTURE_TARGET_CUBEMAP; cubeA.d.depth = 6; cubeA.d.levels = 2;
            nvn_tex_layout(&cubeA.d, &cubeA.L); mtl_tex_init(&cubeA);
            tex_t cubeB = texture_at(&f, 7102, 0x60000, 32, NVN_FORMAT_RGBA8, 0);
            cubeB.d.target = NVN_TEXTURE_TARGET_CUBEMAP; cubeB.d.depth = 6; cubeB.d.levels = 2;
            nvn_tex_layout(&cubeB.d, &cubeB.L); mtl_tex_init(&cubeB);
            CHECK("coalesced cubemaps fit in the pool", cubeA.off + cubeA.L.size <= cubeB.off && cubeB.off + cubeB.L.size <= POOL);

            static const unsigned face_order[6] = {5, 2, 0, 4, 1, 3};
            uint64_t stores0 = g_gsb_stores, bar0 = g_blit_barriers, enc0 = g_cm_enc;
            mtl_sub_begin();
            tex_t *cubes[2] = {&cubeA, &cubeB};
            for (int ci = 0; ci < 2; ci++) {
                for (unsigned lv = 0; lv < 2; lv++) {
                    state_reset(); memset(&R, 0, sizeof R);
                    R.has_rt = 1; R.rt.n = 6;
                    for (int a = 0; a < 6; a++) {
                        unsigned face = face_order[a];
                        R.rt.color[a] = cubes[ci];
                        R.rt.has_cview[a] = 1;
                        R.rt.cview[a] = (view_t){.base_level = lv, .nlevels = 1, .set_levels = 1, .min_layer = face, .nlayers = 1, .set_layers = 1};
                        R.clear_c[a] = 1;
                        R.cc[a] = MTLClearColorMake((double)(ci * 64 + lv * 16 + face * 2 + 10) / 255.0,
                                                    (double)(face * 30 + 20) / 255.0,
                                                    (double)(lv * 80 + ci * 40 + 30) / 255.0, 1.0);
                    }
                    CHECK("cubemap 6-face pass opens", rp_begin() != nil);
                    rp_end();
                }
            }
            CHECK("4 six-face passes coalesce to 4 deferred runs (n=6 each)", g_nrtmd == 4 && g_rtmd[0].n == 6 && g_rtmd[3].n == 6);
            CHECK("no copy encoder opened before commit", g_blit == nil && g_cm_enc == enc0 + 4);
            finish();
            CHECK("commit drains 4 coalesced runs with 1 compute encoder and 1 barrier",
                  g_nrtmd == 0 && g_gsb_stores == stores0 + 4 && g_cm_enc == enc0 + 5 && g_blit_barriers == bar0 + 1);
            int all_ok = 1;
            for (int ci = 0; ci < 2; ci++) {
                for (unsigned lv = 0; lv < 2; lv++) {
                    uint32_t side = 32u >> lv;
                    uint8_t *lin = malloc((size_t)side * side * 4);
                    for (unsigned face = 0; face < 6; face++) {
                        all_ok &= !nvn_deswizzle(&cubes[ci]->d, lv, face, cubes[ci]->mem, lin, side * 4);
                        uint8_t wr = (uint8_t)(ci * 64 + lv * 16 + face * 2 + 10);
                        uint8_t wg = (uint8_t)(face * 30 + 20);
                        uint8_t wb = (uint8_t)(lv * 80 + ci * 40 + 30);
                        for (uint32_t px = 0; px < side * side; px++) {
                            if (abs(lin[px * 4 + 0] - wr) > 1 || abs(lin[px * 4 + 1] - wg) > 1
                                || abs(lin[px * 4 + 2] - wb) > 1 || lin[px * 4 + 3] != 255) { all_ok = 0; break; }
                        }
                    }
                    free(lin);
                }
            }
            CHECK("all 24 coalesced cubemap faces match byte-for-byte in guest storage", all_ok);

            // Inline update overlapping deferred rt_mirror drains first so the newer inline write wins.
            mtl_sub_begin();
            state_reset(); memset(&R, 0, sizeof R);
            R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &cubeA;
            R.rt.has_cview[0] = 1; R.rt.cview[0] = (view_t){.base_level = 0, .nlevels = 1, .set_levels = 1, .min_layer = 0, .nlayers = 1, .set_layers = 1};
            R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0.1, 0.2, 0.3, 1.0);
            CHECK("inline-update hazard pass opens", rp_begin() != nil); rp_end();
            uint8_t pat[16]; memset(pat, 0xA5, sizeof pat);
            mtl_sub_update(pat, (uint64_t)(uintptr_t)cubeA.mem, sizeof pat);
            CHECK("overlapping inline update drained g_rtmd first", g_nrtmd == 0);
            finish();
            CHECK("inline update bytes survive after commit", memcmp(cubeA.mem, pat, sizeof pat) == 0);

            mtl_tex_release(&cubeA); mtl_tex_release(&cubeB);
            teardown(&f);
        }

        // WriteTexels direct sub-region staging (mtl_tex_write_subregion): 2D uncompressed + multi-mip, overlapping tile ordering,
        // 2DArray compressed BC7, 3D sub-slices, un-submitted and submitted ReadTexels, mid-submission own-thread write,
        // direct CPU store fallback, and pool drop with pending patches.
        {
            setup(&f, 7090, CACHED, NVN_FORMAT_RG8, 0);
            tex_t t2d = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 7091, .pool = &f.pool, .off = 0, .mem = f.mem};
            t2d.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RG8, .width = 128, .height = 128, .depth = 1, .levels = 2, .samples = 1};
            nvn_tex_layout(&t2d.d, &t2d.L);
            uint8_t *lin0 = malloc(128 * 128 * 2), *lin1 = malloc(64 * 64 * 2);
            memset(lin0, 0x33, 128 * 128 * 2); memset(lin1, 0x44, 64 * 64 * 2);
            CHECK("wt 2D mip0 swizzle", !nvn_swizzle(&t2d.d, 0, 0, lin0, 128 * 2, t2d.mem));
            CHECK("wt 2D mip1 swizzle", !nvn_swizzle(&t2d.d, 1, 0, lin1, 64 * 2, t2d.mem));
            mtl_tex_init(&t2d); mtl_tex_cpu_written(&t2d);
            id<MTLTexture> mt = resolve(&t2d);
            CHECK("wt 2D initial upload succeeds", mt != nil);
            uint64_t reup0 = g_pkg_reuploads, wtb0 = 0, wtn0 = 0; mtl_wt_stats(&wtb0, &wtn0);

            // Overlapping patches inside the same 64x64 tile: first writes 0x11, second overwrites sub-rect with 0x22.
            uint8_t p1[8 * 4 * 2], p2[4 * 2 * 2], pm1[4 * 4 * 2];
            memset(p1, 0x11, sizeof p1); memset(p2, 0x22, sizeof p2); memset(pm1, 0x77, sizeof pm1);
            NVNcopyRegion r1 = {8, 8, 0, 8, 4, 1}, r2 = {10, 9, 0, 4, 2, 1}, rm1 = {4, 4, 0, 4, 4, 1};
            CHECK("wt 2D first patch staged", mtl_tex_write_subregion(&t2d, 0, 0, &r1, p1, 16, sizeof p1, 1, 1, 2) == 1);
            CHECK("wt 2D overlapping second patch staged", mtl_tex_write_subregion(&t2d, 0, 0, &r2, p2, 8, sizeof p2, 1, 1, 2) == 1);
            CHECK("wt 2D mip1 patch staged", mtl_tex_write_subregion(&t2d, 1, 0, &rm1, pm1, 8, sizeof pm1, 1, 1, 2) == 1);

            // ReadTexels BEFORE any submission must flush pending patches and return the exact patched pixels.
            uint8_t rb0[16 * 8 * 2] = {0}, rb1[8 * 8 * 2] = {0};
            NVNcopyRegion rr0 = {6, 6, 0, 16, 8, 1}, rr1 = {2, 2, 0, 8, 8, 1};
            mtl_read_texels(&t2d, 0, 0, &rr0, rb0, 32, sizeof rb0);
            mtl_read_texels(&t2d, 1, 0, &rr1, rb1, 16, sizeof rb1);
            int ok2d = 1;
            for (int y = 0; y < 8; y++) for (int x = 0; x < 16; x++) {
                int gx = 6 + x, gy = 6 + y;
                uint8_t want = (gx >= 10 && gx < 14 && gy >= 9 && gy < 11) ? 0x22 : (gx >= 8 && gx < 16 && gy >= 8 && gy < 12) ? 0x11 : 0x33;
                if (rb0[(y * 16 + x) * 2] != want || rb0[(y * 16 + x) * 2 + 1] != want) ok2d = 0;
            }
            for (int y = 0; y < 8; y++) for (int x = 0; x < 8; x++) {
                int gx = 2 + x, gy = 2 + y;
                uint8_t want = (gx >= 4 && gx < 8 && gy >= 4 && gy < 8) ? 0x77 : 0x44;
                if (rb1[(y * 8 + x) * 2] != want || rb1[(y * 8 + x) * 2 + 1] != want) ok2d = 0;
            }
            CHECK("wt 2D un-submitted ReadTexels sees overlapping mip0 and mip1 patches in order", ok2d);

            // Stage another patch, resolve through normal submission (mtl_sub_begin flush), and verify zero full re-uploads.
            uint8_t p3[2] = {0x99, 0xAA}; NVNcopyRegion r3 = {1, 1, 0, 1, 1, 1};
            CHECK("wt 2D 1x1 patch staged", mtl_tex_write_subregion(&t2d, 0, 0, &r3, p3, 2, 2, 1, 1, 2) == 1);
            mt = resolve(&t2d);
            uint64_t wtb1 = 0, wtn1 = 0; mtl_wt_stats(&wtb1, &wtn1);
            CHECK("wt 2D caused zero full re-uploads", g_pkg_reuploads == reup0);
            CHECK("wt 2D recorded sub-region blits", wtb1 == wtb0 + 4 && wtn1 > wtn0);
            uint8_t px1[2] = {0}, gpx[2] = {0}, grb0[16 * 8 * 2] = {0}, grb1[8 * 8 * 2] = {0};
            mtl_read_texels(&t2d, 0, 0, &r3, px1, 2, 2);
            gpu_read_region(mt, 0, 0, 1, 1, 0, 1, 1, 1, 2, 2, gpx);
            gpu_read_region(mt, 0, 0, 6, 6, 0, 16, 8, 1, 32, sizeof grb0, grb0);
            gpu_read_region(mt, 1, 0, 2, 2, 0, 8, 8, 1, 16, sizeof grb1, grb1);
            CHECK("wt 2D submitted 1x1 patch matches in storage and GPU texture", px1[0] == 0x99 && px1[1] == 0xAA && gpx[0] == 0x99 && gpx[1] == 0xAA);
            CHECK("wt 2D submitted overlapping mip0 and mip1 patches match GPU texture", memcmp(grb0, rb0, sizeof grb0) == 0 && memcmp(grb1, rb1, sizeof grb1) == 0);

            // Same-thread mid-submission write flushes when resolved within the open submission.
            mtl_sub_begin();
            CHECK("wt 2D resolves before mid-submission write", tex_mtl(&t2d) != nil);
            uint8_t p4[2] = {0xBC, 0xDE};
            CHECK("wt 2D mid-submission write staged", mtl_tex_write_subregion(&t2d, 0, 0, &r3, p4, 2, 2, 1, 1, 2) == 1);
            mt = tex_mtl(&t2d);
            CHECK("wt 2D re-resolves after mid-submission write", mt != nil);
            finish();
            memset(px1, 0, sizeof px1); mtl_read_texels(&t2d, 0, 0, &r3, px1, 2, 2);
            memset(gpx, 0, sizeof gpx); gpu_read_region(mt, 0, 0, 1, 1, 0, 1, 1, 1, 2, 2, gpx);
            CHECK("wt 2D mid-submission own-thread patch landed in storage and GPU texture", px1[0] == 0xBC && px1[1] == 0xDE && gpx[0] == 0xBC && gpx[1] == 0xDE);

            // Queued staged patch on mip0 + direct CPU write on mip1 before submission: whole re-upload in wt_flush_list picks up both.
            uint8_t pm0_q[4 * 4 * 2], pm1_d[4 * 4 * 2];
            memset(pm0_q, 0x61, sizeof pm0_q); memset(pm1_d, 0x82, sizeof pm1_d);
            NVNcopyRegion rm0_q = {20, 20, 0, 4, 4, 1}, rm1_d = {12, 12, 0, 4, 4, 1};
            CHECK("wt 2D queued mip0 patch staged", mtl_tex_write_subregion(&t2d, 0, 0, &rm0_q, pm0_q, 8, sizeof pm0_q, 1, 1, 2) == 1);
            direct_write_rect(&t2d, 1, 0, &rm1_d, pm1_d, 8, 1, 1, 2);
            mt = resolve(&t2d);
            uint8_t gm0_q[4 * 4 * 2] = {0}, gm1_d[4 * 4 * 2] = {0};
            gpu_read_region(mt, 0, 0, 20, 20, 0, 4, 4, 1, 8, sizeof gm0_q, gm0_q);
            gpu_read_region(mt, 1, 0, 12, 12, 0, 4, 4, 1, 8, sizeof gm1_d, gm1_d);
            CHECK("wt 2D queued mip0 + direct mip1 before submit both land on GPU texture", memcmp(gm0_q, pm0_q, sizeof gm0_q) == 0 && memcmp(gm1_d, pm1_d, sizeof gm1_d) == 0);

            // Queued staged patch followed by overlapping direct CPU write before submission: newer direct write wins (not clobbered by older queued blit).
            uint8_t po[4 * 4 * 2], pn[4 * 4 * 2], pa[2 * 2 * 2];
            memset(po, 0x3A, sizeof po); memset(pn, 0x9C, sizeof pn); memset(pa, 0xE5, sizeof pa);
            NVNcopyRegion ro = {32, 32, 0, 4, 4, 1}, ra = {33, 33, 0, 2, 2, 1};
            CHECK("wt 2D older queued patch staged", mtl_tex_write_subregion(&t2d, 0, 0, &ro, po, 8, sizeof po, 1, 1, 2) == 1);
            direct_write_rect(&t2d, 0, 0, &ro, pn, 8, 1, 1, 2);
            CHECK("wt 2D post-direct staged patch staged", mtl_tex_write_subregion(&t2d, 0, 0, &ra, pa, 4, sizeof pa, 1, 1, 2) == 1);
            mt = resolve(&t2d);
            uint8_t go[4 * 4 * 2] = {0};
            gpu_read_region(mt, 0, 0, 32, 32, 0, 4, 4, 1, 8, sizeof go, go);
            int ord_ok = 1;
            for (int y = 0; y < 4; y++) for (int x = 0; x < 4; x++) {
                uint8_t want = (x >= 1 && x < 3 && y >= 1 && y < 3) ? 0xE5 : 0x9C;
                if (go[(y * 4 + x) * 2] != want || go[(y * 4 + x) * 2 + 1] != want) ord_ok = 0;
            }
            CHECK("wt 2D queued + overlapping direct + queued preserves exact write order on GPU", ord_ok);

            // Direct CPU store into guest storage triggers a full re-upload and replaces prior content.
            memset(lin0, 0x55, 128 * 128 * 2);
            dm_guest_write_prepare(t2d.mem, t2d.L.size);
            CHECK("wt 2D direct CPU overwrite swizzle", !nvn_swizzle(&t2d.d, 0, 0, lin0, 128 * 2, t2d.mem));
            uint64_t reup_ov = g_pkg_reuploads;
            mt = resolve(&t2d);
            CHECK("wt 2D direct CPU write triggered full re-upload", g_pkg_reuploads == reup_ov + 1);
            memset(px1, 0, sizeof px1); mtl_read_texels(&t2d, 0, 0, &r3, px1, 2, 2);
            memset(gpx, 0, sizeof gpx); gpu_read_region(mt, 0, 0, 1, 1, 0, 1, 1, 1, 2, 2, gpx);
            CHECK("wt 2D direct CPU write value visible in storage and GPU texture after re-upload", px1[0] == 0x55 && px1[1] == 0x55 && gpx[0] == 0x55 && gpx[1] == 0x55);

            // 2DArray BC7 compressed 16x16 sub-region on slice 1 (like id Tech 6 MegaTexture cache).
            tex_t tbc = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 7092, .pool = &f.pool, .off = 0x40000, .mem = (uint8_t *)f.mem + 0x40000};
            tbc.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D_ARRAY, .format = NVN_FORMAT_BPTC_UNORM, .width = 32, .height = 32, .depth = 3, .levels = 1, .samples = 1};
            nvn_tex_layout(&tbc.d, &tbc.L);
            mtl_tex_init(&tbc); mtl_tex_cpu_written(&tbc);
            CHECK("wt BC7 2DArray initial upload succeeds", resolve(&tbc) != nil);
            uint64_t reup_bc = g_pkg_reuploads;
            uint8_t bc_pat[4 * 4 * 16];
            for (size_t i = 0; i < sizeof bc_pat; i++) bc_pat[i] = (uint8_t)((i * 37 + 13) & 0xFF);
            NVNcopyRegion rbc = {16, 0, 1, 16, 16, 1};
            CHECK("wt BC7 2DArray 16x16 slice-1 patch staged", mtl_tex_write_subregion(&tbc, 0, 0, &rbc, bc_pat, 64, sizeof bc_pat, 4, 4, 16) == 1);
            id<MTLTexture> mt_bc = resolve(&tbc);
            CHECK("wt BC7 2DArray caused zero full re-uploads", g_pkg_reuploads == reup_bc);
            uint8_t bc_out[4 * 4 * 16] = {0}, bc_gpu[4 * 4 * 16] = {0}, bc_z0[4 * 4 * 16]; memset(bc_z0, 0xFF, sizeof bc_z0);
            NVNcopyRegion rbc0 = {16, 0, 0, 16, 16, 1};
            mtl_read_texels(&tbc, 0, 0, &rbc, bc_out, 64, sizeof bc_out);
            gpu_read_region(mt_bc, 0, 1, 16, 0, 0, 16, 16, 1, 64, sizeof bc_gpu, bc_gpu);
            mtl_read_texels(&tbc, 0, 0, &rbc0, bc_z0, 64, sizeof bc_z0);
            int bc_zero = 1; for (size_t i = 0; i < sizeof bc_z0; i++) if (bc_z0[i]) bc_zero = 0;
            CHECK("wt BC7 2DArray slice-1 blocks match byte-for-byte in storage and GPU", memcmp(bc_out, bc_pat, sizeof bc_pat) == 0 && memcmp(bc_gpu, bc_pat, sizeof bc_pat) == 0);
            CHECK("wt BC7 2DArray untouched slice-0 remains zero", bc_zero);

            // 3D RGBA8 sub-slices.
            tex_t t3d = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 7093, .pool = &f.pool, .off = 0x80000, .mem = (uint8_t *)f.mem + 0x80000};
            t3d.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_3D, .format = NVN_FORMAT_RGBA8, .width = 16, .height = 16, .depth = 8, .levels = 1, .samples = 1};
            nvn_tex_layout(&t3d.d, &t3d.L);
            mtl_tex_init(&t3d); mtl_tex_cpu_written(&t3d);
            CHECK("wt 3D initial upload succeeds", resolve(&t3d) != nil);
            uint8_t p3d[4 * 4 * 4 * 2]; memset(p3d, 0x6A, sizeof p3d);
            NVNcopyRegion r3d = {4, 4, 2, 4, 4, 2};
            CHECK("wt 3D 2-slice patch staged", mtl_tex_write_subregion(&t3d, 0, 0, &r3d, p3d, 16, 64, 1, 1, 4) == 1);
            id<MTLTexture> mt_3d = resolve(&t3d);
            uint8_t o3d[4 * 4 * 4 * 2] = {0}, g3d[4 * 4 * 4 * 2] = {0};
            mtl_read_texels(&t3d, 0, 0, &r3d, o3d, 16, 64);
            gpu_read_region(mt_3d, 0, 0, 4, 4, 2, 4, 4, 2, 16, 64, g3d);
            CHECK("wt 3D 2-slice patch readback matches in storage and GPU", memcmp(o3d, p3d, sizeof p3d) == 0 && memcmp(g3d, p3d, sizeof p3d) == 0);

            // Pending patches dropped cleanly on pool finalization (wt_drop_pool).
            CHECK("wt pending patch staged before pool drop", mtl_tex_write_subregion(&t3d, 0, 0, &r3d, p3d, 16, 64, 1, 1, 4) == 1);
            mtl_tex_release(&t2d); mtl_tex_release(&tbc); mtl_tex_release(&t3d);
            free(lin0); free(lin1);
            teardown(&f);
            mtl_sub_begin(); finish();
            CHECK("wt pool drop left queue clean", !atomic_load_explicit(&g_wt_pending, memory_order_acquire));
            CHECK("wt pool drop released all RW aliases", atomic_load_explicit(&g_wt_alias_va, memory_order_acquire) == 0);
        }

        // GitHub issue #3971: 1024x1024 RGBA8 texture with small + large staged WriteTexels, followed by direct CPU stores
        // (disjoint page, same 16 KB host page with partial overlap, post-reupload alias reuse, >WT_PATCH_MAX fallback,
        // and 4 KB-misaligned edge-page neighbor writes).
        {
            const size_t BIG_POOL = 8u << 20;
            void *bmem = NULL;
            if (posix_memalign(&bmem, getpagesize(), BIG_POOL)) abort();
            memset(bmem, 0, BIG_POOL);
            pool_t bpool = {.magic = MAGIC('P', 'O', 'O', 'L'), .mem = bmem, .size = BIG_POOL, .flags = CACHED};
            mtl_pool_add(bmem, BIG_POOL);
            nvn_dirty_add_range(bmem, BIG_POOL);

            tex_t big = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 7094, .pool = &bpool, .off = 0, .mem = bmem};
            big.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 1024, .height = 1024, .depth = 1, .levels = 1, .samples = 1};
            nvn_tex_layout(&big.d, &big.L);
            const size_t NPIX = 1024u * 1024u;
            uint8_t *model = malloc(NPIX * 4), *gpu_fb = malloc(NPIX * 4), *cpu_fb = malloc(NPIX * 4);
            for (size_t i = 0; i < NPIX; i++) { model[i * 4] = 0x10; model[i * 4 + 1] = 0x20; model[i * 4 + 2] = 0x30; model[i * 4 + 3] = 0xFF; }
            CHECK("wt 1024 initial swizzle", !nvn_swizzle(&big.d, 0, 0, model, 1024 * 4, big.mem));
            mtl_tex_init(&big); mtl_tex_cpu_written(&big);
            id<MTLTexture> mt = resolve(&big);
            CHECK("wt 1024 initial upload succeeds", mt != nil);
            uint64_t reup0 = g_pkg_reuploads;

            // Small (16x16) and large (512x512 = 1 MiB = WT_PATCH_MAX) staged WriteTexels.
            uint8_t *sm = malloc(16 * 16 * 4), *lg = malloc(512 * 512 * 4);
            for (size_t i = 0; i < 16 * 16; i++) { sm[i * 4] = 0xA1; sm[i * 4 + 1] = 0xA2; sm[i * 4 + 2] = 0xA3; sm[i * 4 + 3] = 0xFF; }
            for (size_t i = 0; i < 512 * 512; i++) { lg[i * 4] = 0xB1; lg[i * 4 + 1] = 0xB2; lg[i * 4 + 2] = 0xB3; lg[i * 4 + 3] = 0xFF; }
            NVNcopyRegion rsm = {8, 8, 0, 16, 16, 1}, rlg = {256, 256, 0, 512, 512, 1};
            CHECK("wt 1024 small rect staged", mtl_tex_write_subregion(&big, 0, 0, &rsm, sm, 16 * 4, 16 * 16 * 4, 1, 1, 4) == 1);
            CHECK("wt 1024 1 MiB large rect staged", mtl_tex_write_subregion(&big, 0, 0, &rlg, lg, 512 * 4, 512 * 512 * 4, 1, 1, 4) == 1);
            for (int y = 0; y < 16; y++) memcpy(model + ((size_t)(8 + y) * 1024 + 8) * 4, sm + (size_t)y * 16 * 4, 16 * 4);
            for (int y = 0; y < 512; y++) memcpy(model + ((size_t)(256 + y) * 1024 + 256) * 4, lg + (size_t)y * 512 * 4, 512 * 4);
            mt = resolve(&big);
            CHECK("wt 1024 staged rects caused zero full re-uploads", g_pkg_reuploads == reup0);

            // (a) Direct CPU write on a disjoint 16 KB page -> triggers re-upload; both staged rects must survive.
            uint8_t *dr1 = malloc(64 * 64 * 4);
            for (size_t i = 0; i < 64 * 64; i++) { dr1[i * 4] = 0xC1; dr1[i * 4 + 1] = 0xC2; dr1[i * 4 + 2] = 0xC3; dr1[i * 4 + 3] = 0xFF; }
            NVNcopyRegion rdr1 = {768, 832, 0, 64, 64, 1};
            direct_write_rect(&big, 0, 0, &rdr1, dr1, 64 * 4, 1, 1, 4);
            for (int y = 0; y < 64; y++) memcpy(model + ((size_t)(832 + y) * 1024 + 768) * 4, dr1 + (size_t)y * 64 * 4, 64 * 4);
            mt = resolve(&big);
            CHECK("wt 1024 disjoint direct write triggered re-upload", g_pkg_reuploads == reup0 + 1);
            gpu_read_region(mt, 0, 0, 0, 0, 0, 1024, 1024, 1, 1024 * 4, NPIX * 4, gpu_fb);
            NVNcopyRegion rfull = {0, 0, 0, 1024, 1024, 1};
            mtl_read_texels(&big, 0, 0, &rfull, cpu_fb, 1024 * 4, NPIX * 4);
            CHECK("wt 1024 after disjoint direct write: GPU texture matches full model (staged rects preserved)", memcmp(gpu_fb, model, NPIX * 4) == 0);
            CHECK("wt 1024 after disjoint direct write: ReadTexels matches full model", memcmp(cpu_fb, model, NPIX * 4) == 0);

            // (b) Direct CPU write in the EXACT SAME 16 KB host page as rsm (partially overlapping rsm at x=[16,32), y=[8,24)).
            uint8_t *dr2 = malloc(16 * 16 * 4);
            for (size_t i = 0; i < 16 * 16; i++) { dr2[i * 4] = 0xD1; dr2[i * 4 + 1] = 0xD2; dr2[i * 4 + 2] = 0xD3; dr2[i * 4 + 3] = 0xFF; }
            NVNcopyRegion rdr2 = {16, 8, 0, 16, 16, 1};
            direct_write_rect(&big, 0, 0, &rdr2, dr2, 16 * 4, 1, 1, 4);
            for (int y = 0; y < 16; y++) memcpy(model + ((size_t)(8 + y) * 1024 + 16) * 4, dr2 + (size_t)y * 16 * 4, 16 * 4);
            mt = resolve(&big);
            CHECK("wt 1024 same-host-page direct write triggered re-upload", g_pkg_reuploads == reup0 + 2);
            gpu_read_region(mt, 0, 0, 0, 0, 0, 1024, 1024, 1, 1024 * 4, NPIX * 4, gpu_fb);
            CHECK("wt 1024 after same-host-page direct write: non-overlapping half of rsm + dr2 + rlg all match", memcmp(gpu_fb, model, NPIX * 4) == 0);

            // (c) Reuse cached RW alias after pkg_upload re-protected t->mem PROT_READ, then trim and re-create alias.
            uint8_t *post = malloc(8 * 8 * 4);
            for (size_t i = 0; i < 8 * 8; i++) { post[i * 4] = 0xE1; post[i * 4 + 1] = 0xE2; post[i * 4 + 2] = 0xE3; post[i * 4 + 3] = 0xFF; }
            NVNcopyRegion rpost = {0, 0, 0, 8, 8, 1};
            CHECK("wt 1024 post-reupload staged write succeeds with cached alias", mtl_tex_write_subregion(&big, 0, 0, &rpost, post, 8 * 4, 8 * 8 * 4, 1, 1, 4) == 1);
            for (int y = 0; y < 8; y++) memcpy(model + (size_t)y * 1024 * 4, post + (size_t)y * 8 * 4, 8 * 4);
            mt = resolve(&big);
            CHECK("wt 1024 post-reupload staged write caused zero full re-uploads", g_pkg_reuploads == reup0 + 2);
            gpu_read_region(mt, 0, 0, 0, 0, 0, 8, 8, 1, 8 * 4, 8 * 8 * 4, gpu_fb);
            CHECK("wt 1024 post-reupload staged write landed on GPU", memcmp(gpu_fb, post, 8 * 8 * 4) == 0);

            wt_trim(1);
            CHECK("wt_trim(1) unmapped idle RW aliases", atomic_load_explicit(&g_wt_alias_va, memory_order_acquire) == 0);
            NVNcopyRegion rpost2 = {0, 8, 0, 8, 8, 1};
            CHECK("wt 1024 staged write after wt_trim(1) remaps alias", mtl_tex_write_subregion(&big, 0, 0, &rpost2, post, 8 * 4, 8 * 8 * 4, 1, 1, 4) == 1);
            for (int y = 0; y < 8; y++) memcpy(model + (size_t)(8 + y) * 1024 * 4, post + (size_t)y * 8 * 4, 8 * 4);
            // Queued rpost2 followed by >WT_PATCH_MAX fallback overlapping it: fallback returns 0, direct write wins in exact order.
            uint8_t *over = malloc(512 * 520 * 4);
            for (size_t i = 0; i < 512 * 520; i++) { over[i * 4] = 0x71; over[i * 4 + 1] = 0x72; over[i * 4 + 2] = 0x73; over[i * 4 + 3] = 0xFF; }
            NVNcopyRegion rover = {0, 0, 0, 512, 520, 1};
            CHECK("wt 1024 >WT_PATCH_MAX falls back cleanly", mtl_tex_write_subregion(&big, 0, 0, &rover, over, 512 * 4, 512 * 520 * 4, 1, 1, 4) == 0);
            direct_write_rect(&big, 0, 0, &rover, over, 512 * 4, 1, 1, 4);
            for (int y = 0; y < 520; y++) memcpy(model + (size_t)y * 1024 * 4, over + (size_t)y * 512 * 4, 512 * 4);
            mt = resolve(&big);
            gpu_read_region(mt, 0, 0, 0, 0, 0, 1024, 1024, 1, 1024 * 4, NPIX * 4, gpu_fb);
            CHECK("wt 1024 >WT_PATCH_MAX fallback after queued patch preserves exact order + untouched rects", memcmp(gpu_fb, model, NPIX * 4) == 0);

            // (d) 4 KB-misaligned texture sharing its first 16 KB host page with a neighbor.
            tex_t mis = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 7095, .pool = &bpool, .off = 0x501000, .mem = (uint8_t *)bmem + 0x501000};
            mis.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 128, .height = 128, .depth = 1, .levels = 1, .samples = 1};
            nvn_tex_layout(&mis.d, &mis.L);
            fill(&mis, mis.mem, 0x22);
            mtl_tex_init(&mis); mtl_tex_cpu_written(&mis);
            id<MTLTexture> mt_mis = resolve(&mis);
            CHECK("wt misaligned initial upload succeeds", mt_mis != nil);
            uint64_t reup_mis = g_pkg_reuploads;
            uint8_t mis_p[4 * 4 * 4]; memset(mis_p, 0xCC, sizeof mis_p);
            NVNcopyRegion rmis = {0, 0, 0, 4, 4, 1};
            CHECK("wt misaligned edge-page patch staged", mtl_tex_write_subregion(&mis, 0, 0, &rmis, mis_p, 16, sizeof mis_p, 1, 1, 4) == 1);
            mt_mis = resolve(&mis);
            CHECK("wt misaligned staged patch caused zero re-uploads", g_pkg_reuploads == reup_mis);
            // Neighbor writes into [0x500000, 0x501000) in the same 16 KB host page -> safe re-upload preserves mis_p and refreshes edge snapshot.
            dm_guest_write_prepare((uint8_t *)bmem + 0x500000, 64);
            memset((uint8_t *)bmem + 0x500000, 0x42, 64);
            mt_mis = resolve(&mis);
            uint8_t mis_g[4 * 4 * 4] = {0};
            gpu_read_region(mt_mis, 0, 0, 0, 0, 0, 4, 4, 1, 16, sizeof mis_g, mis_g);
            CHECK("wt misaligned neighbor write preserves staged edge patch", memcmp(mis_g, mis_p, sizeof mis_p) == 0);
            uint64_t reup_mis2 = g_pkg_reuploads;
            dm_guest_write_prepare((uint8_t *)bmem + 0x500000, 64);
            memset((uint8_t *)bmem + 0x500000, 0x43, 64);
            resolve(&mis);
            CHECK("wt misaligned subsequent neighbor write skipped by refreshed edge snapshot", g_pkg_reuploads == reup_mis2);

            free(model); free(gpu_fb); free(cpu_fb); free(sm); free(lg); free(dr1); free(dr2); free(post); free(over);
            mtl_tex_release(&big); mtl_tex_release(&mis);
            mtl_alias_drop_pool(&bpool);
            nvn_dirty_remove_range(bmem);
            mtl_pool_del(bmem);
            mtl_drain();
            free(bmem);
            CHECK("wt 1024 teardown released all RW aliases", atomic_load_explicit(&g_wt_alias_va, memory_order_acquire) == 0);
        }

        // Standalone multi-layer colour clear in a non-layered pass mirrors every cleared layer/plane to guest storage:
        // covers 2D arrays (clear-only without an extra Load+Store pass, normal pass, and duplicate colour slots) and 3D depth planes.
        {
            setup(&f, 7110, CACHED, NVN_FORMAT_RGBA8, 0);
            tex_t arr = texture_at(&f, 7111, 0x40000, 16, NVN_FORMAT_RGBA8, 0);
            arr.d.target = NVN_TEXTURE_TARGET_2D_ARRAY; arr.d.depth = 4;
            nvn_tex_layout(&arr.d, &arr.L); mtl_tex_init(&arr);

            // 1. 2D array clear-only (rp_flush) over layers 1..3: mirrors all 3 layers without opening a redundant empty pass.
            mtl_sub_begin();
            state_reset(); memset(&R, 0, sizeof R);
            uint64_t enc0 = g_cm_enc;
            R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &arr; R.rt.has_cview[0] = 1;
            R.rt.cview[0] = (view_t){.set_layers = 1, .min_layer = 1, .nlayers = 3};
            R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(1.0, 0.0, 0.0, 1.0);
            rp_flush();
            CHECK("standalone multi-layer clear_only skips redundant Load+Store pass and queues 3-layer mirror",
                  g_cm_enc == enc0 + 1 && g_nrtmd == 1 && g_rtmd[0].slice == 1 && g_rtmd[0].n == 3);
            finish();
            uint8_t lin[16 * 16 * 4];
            const uint8_t zero[4] = {0, 0, 0, 0}, red[4] = {255, 0, 0, 255}, green[4] = {0, 255, 0, 255}, blue[4] = {0, 0, 255, 255};
            int ok_arr = !nvn_deswizzle(&arr.d, 0, 0, arr.mem, lin, 16 * 4) && !memcmp(lin, zero, 4);
            for (unsigned l = 1; l < 4; l++)
                ok_arr &= !nvn_deswizzle(&arr.d, 0, l, arr.mem, lin, 16 * 4) && !memcmp(lin, red, 4);
            CHECK("2D array standalone clear_only mirrors layers 1..3 and leaves layer 0 untouched", ok_arr);

            // 2. Duplicate colour slots (c0 = c1) on a normal non-layered pass: mirrors all 3 cleared layers.
            mtl_sub_begin();
            state_reset(); memset(&R, 0, sizeof R);
            R.has_rt = 1; R.rt.n = 2; R.rt.color[0] = &arr; R.rt.color[1] = &arr;
            R.rt.has_cview[0] = 1; R.rt.cview[0] = (view_t){.set_layers = 1, .min_layer = 1, .nlayers = 3};
            R.rt.has_cview[1] = 1; R.rt.cview[1] = R.rt.cview[0];
            R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0.0, 1.0, 0.0, 1.0);
            CHECK("duplicate-slot multi-layer pass opens", rp_begin() != nil);
            rp_end();
            finish();
            int ok_dup = !nvn_deswizzle(&arr.d, 0, 0, arr.mem, lin, 16 * 4) && !memcmp(lin, zero, 4);
            for (unsigned l = 1; l < 4; l++)
                ok_dup &= !nvn_deswizzle(&arr.d, 0, l, arr.mem, lin, 16 * 4) && !memcmp(lin, green, 4);
            CHECK("duplicate-slot standalone multi-layer clear mirrors layers 1..3 to guest storage", ok_dup);

            // 3. 3D texture standalone multi-plane clear (planes 1..3 of depth 4).
            tex_t t3d = texture_at(&f, 7112, 0x80000, 16, NVN_FORMAT_RGBA8, 0);
            t3d.d.target = NVN_TEXTURE_TARGET_3D; t3d.d.depth = 4;
            nvn_tex_layout(&t3d.d, &t3d.L); mtl_tex_init(&t3d);
            mtl_sub_begin();
            state_reset(); memset(&R, 0, sizeof R);
            R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &t3d; R.rt.has_cview[0] = 1;
            R.rt.cview[0] = (view_t){.set_layers = 1, .min_layer = 1, .nlayers = 3};
            R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(0.0, 0.0, 1.0, 1.0);
            CHECK("3D multi-plane pass opens", rp_begin() != nil);
            rp_end();
            finish();
            uint8_t *lin3 = malloc(16 * 16 * 4 * 4);
            int ok_3d = !nvn_deswizzle(&t3d.d, 0, 0, t3d.mem, lin3, 16 * 4);
            ok_3d &= !memcmp(lin3, zero, 4);
            for (unsigned z = 1; z < 4; z++)
                ok_3d &= !memcmp(lin3 + (size_t)z * 16 * 16 * 4, blue, 4);
            free(lin3);
            CHECK("3D standalone multi-plane clear mirrors depth planes 1..3 and leaves plane 0 untouched", ok_3d);

            mtl_tex_release(&t3d); mtl_tex_release(&arr);
            teardown(&f);
        }
    }
    printf("t_cpu_storage: %d checks, %d failed\n", checks, failed);
    return failed != 0;
}
