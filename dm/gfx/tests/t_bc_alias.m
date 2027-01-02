// Compressed-alias pairs (nvn_mtl.m, bc_alias_copy and bcp_*): an uncompressed texture that aliases a block-compressed one (the same guest storage, one 16-byte texel per BC3
// block, its size in blocks) and the compressed texture stay equal, as the shared storage keeps them on the console. A texture copy into an alias with no texture of its own lands
// in the compressed texture's blocks (Monster Jam Steel Titans 2's runtime virtual texture); an image store into the alias (Mortal Kombat 11's BC3CompressTexture, PR #2802) or a
// render pass into it goes into the compressed texture when the dispatch or the pass ends; a copy into the compressed texture goes into the alias; a side is filled from the other
// before its first write, so a write of a part of it keeps the rest; a read-only image binding writes nothing; a copy into a texture over other storage leaves both alone
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)
enum { BLOCKS = 8, W = BLOCKS * 4, BLOCK = 16 };   // a 32x32 BC3 texture: 8x8 blocks of 16 bytes, aliased by an 8x8 RGBA32UI texture

static id<MTLBuffer> buffer(NSUInteger n) {   // a shared buffer of n bytes; the test stops when Metal makes none
    id<MTLBuffer> b = [g_dev newBufferWithLength:n options:MTLResourceStorageModeShared];
    if (!b) { fprintf(stderr, "FAIL: no %lu-byte buffer\n", (unsigned long)n); exit(1); }
    return b;
}
static tex_t tex2d(NVNformat format, int w, void *mem) {
    tex_t t = {.magic = MAGIC('T','E','X',0), .serial = nvn_new_serial(), .mem = mem};
    t.off = (int64_t)t.serial << 20;   // no pool: a sharing key of its own
    t.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = format, .width = w, .height = w, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&t.d, &t.L);
    return t;
}
static void run(void (^encode)(id<MTLBlitCommandEncoder> b)) {
    id<MTLCommandBuffer> cb = [g_q commandBuffer]; id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
    encode(b); [b endEncoding]; [cb commit]; [cb waitUntilCompleted];
    CHECK(cb.status == MTLCommandBufferStatusCompleted && !cb.error, "blit completes");
}
static void fill(id<MTLTexture> t, uint8_t seed) {   // every byte of the 8x8 RGBA32UI texture its own value
    id<MTLBuffer> src = buffer(BLOCKS * BLOCKS * BLOCK);
    for (NSUInteger i = 0; i < src.length; i++) ((uint8_t *)src.contents)[i] = (uint8_t)(seed + i * 7);
    run(^(id<MTLBlitCommandEncoder> b) { [b copyFromBuffer:src sourceOffset:0 sourceBytesPerRow:BLOCKS * BLOCK sourceBytesPerImage:BLOCKS * BLOCKS * BLOCK
                                               sourceSize:MTLSizeMake(BLOCKS, BLOCKS, 1) toTexture:t destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)]; });
}
static id<MTLBuffer> blocks_of(id<MTLTexture> bc) {   // the compressed texture's blocks, row by row
    id<MTLBuffer> out = buffer(BLOCKS * BLOCKS * BLOCK);
    run(^(id<MTLBlitCommandEncoder> b) { [b copyFromTexture:bc sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(W, W, 1)
                                                  toBuffer:out destinationOffset:0 destinationBytesPerRow:BLOCKS * BLOCK destinationBytesPerImage:BLOCKS * BLOCKS * BLOCK]; });
    return out;
}
static void copy(const tex_t *src, const tex_t *dst) {
    p_copy_t2t c = {.src = src, .dst = dst, .sr = {0, 0, 0, BLOCKS, BLOCKS, 1}, .dr = {0, 0, 0, BLOCKS, BLOCKS, 1}};
    mtl_sub_begin(); copy_t2t(&c);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the copy's submission completes");
}

static id<MTLBuffer> pattern(uint8_t seed) {   // 8x8 blocks of 16 bytes, every byte its own value
    id<MTLBuffer> b = buffer(BLOCKS * BLOCKS * BLOCK);
    for (NSUInteger i = 0; i < b.length; i++) ((uint8_t *)b.contents)[i] = (uint8_t)(seed + i * 7);
    return b;
}
static id<MTLBuffer> texels_of(id<MTLTexture> t) {   // the 8x8 RGBA32UI texture's texels, row by row
    id<MTLBuffer> out = buffer(BLOCKS * BLOCKS * BLOCK);
    run(^(id<MTLBlitCommandEncoder> b) { [b copyFromTexture:t sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(BLOCKS, BLOCKS, 1)
                                                  toBuffer:out destinationOffset:0 destinationBytesPerRow:BLOCKS * BLOCK destinationBytesPerImage:BLOCKS * BLOCKS * BLOCK]; });
    return out;
}
// Whether block rows [y0, y1) x columns [x0, x1) of got equal want's
static int blocks_eq(id<MTLBuffer> got, id<MTLBuffer> want, int x0, int y0, int x1, int y1) {
    for (int y = y0; y < y1; y++) if (memcmp((uint8_t *)got.contents + (y * BLOCKS + x0) * BLOCK, (uint8_t *)want.contents + (y * BLOCKS + x0) * BLOCK, (size_t)(x1 - x0) * BLOCK)) return 0;
    return 1;
}
// What a shader's image store does, in command order: blocks [x0, x1) x [y0, y1) of the 8x8 RGBA32UI texture from src's
static void store(id<MTLTexture> t, id<MTLBuffer> src, int x0, int y0, int x1, int y1) {
    enc_b_copy_buffer_texture(blit(), src, (NSUInteger)(y0 * BLOCKS + x0) * BLOCK, BLOCKS * BLOCK, BLOCKS * BLOCKS * BLOCK, MTLSizeMake((NSUInteger)(x1 - x0), (NSUInteger)(y1 - y0), 1), t, 0, 0, MTLOriginMake((NSUInteger)x0, (NSUInteger)y0, 0));
}

static id<MTLBuffer> cube_blocks(id<MTLTexture> t, unsigned level, unsigned face) {
    NSUInteger w = W >> level, row = (w / 4) * BLOCK, size = (w / 4) * row;
    id<MTLBuffer> out = buffer(size);
    run(^(id<MTLBlitCommandEncoder> b) {
        [b copyFromTexture:t sourceSlice:face sourceLevel:level sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(w, w, 1)
                  toBuffer:out destinationOffset:0 destinationBytesPerRow:row destinationBytesPerImage:size];
    });
    return out;
}

static void check_cube(NvProg *pr) {
    static uint8_t storage[6 * W * W * 2];
    tex_t bc = tex2d(NVN_FORMAT_BPTC_UFLOAT, W, storage), alias = tex2d(NVN_FORMAT_RGBA32UI, BLOCKS, storage);
    bc.d.target = NVN_TEXTURE_TARGET_CUBEMAP;
    alias.d.target = NVN_TEXTURE_TARGET_2D_ARRAY;
    bc.d.depth = alias.d.depth = 6;
    bc.d.levels = alias.d.levels = 2;
    nvn_tex_layout(&bc.d, &bc.L); nvn_tex_layout(&alias.d, &alias.L);
    mtl_tex_init(&bc); mtl_tex_init(&alias);
    mtl_reg_tex(4, &bc, NULL);
    view_t mip = {.set_levels = 1, .base_level = 1, .nlevels = 1};
    mtl_reg_tex(5, &alias, NULL); mtl_reg_tex(6, &alias, &mip);
    { tex_t pair; CHECK(bcp_find(&alias, &pair) && pair.serial == bc.serial, "a cubemap alias matches its BC6H storage"); }
    id<MTLTexture> mbc = tex_mtl(&bc);
    id<MTLBuffer> p0 = buffer((BLOCKS * BLOCKS + 5) * BLOCK), p1 = pattern(137);
    for (NSUInteger i = 0; i < p0.length; i++) ((uint8_t *)p0.contents)[i] = (uint8_t)(55 + i * 7);
    mtl_sub_begin();
    S.img[5][0] = 5; image_prepare(pr, 0x20);
    S.img[5][0] = 6; image_prepare(pr, 0x20);
    CHECK(g_nbcp == 1, "the two mip bindings share one pending cubemap alias");
    id<MTLTexture> ma = bcp_have(&alias);
    for (unsigned face = 0; face < 6; face++) {
        enc_b_copy_buffer_texture(blit(), p0, face * BLOCK, BLOCKS * BLOCK, 0, MTLSizeMake(BLOCKS, BLOCKS, 1), ma, face, 0, MTLOriginMake(0, 0, 0));
        enc_b_copy_buffer_texture(blit(), p1, face * BLOCK, (BLOCKS / 2) * BLOCK, 0, MTLSizeMake(BLOCKS / 2, BLOCKS / 2, 1), ma, face, 1, MTLOriginMake(0, 0, 0));
    }
    bcp_flush();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the cubemap writes complete");
    for (unsigned face = 0; face < 6; face++) {
        id<MTLBuffer> base = cube_blocks(mbc, 0, face);
        CHECK(!memcmp(base.contents, (uint8_t *)p0.contents + face * BLOCK, base.length), "base mip reaches its matching BC6H face");
        id<MTLBuffer> got = cube_blocks(mbc, 1, face);
        CHECK(!memcmp(got.contents, (uint8_t *)p1.contents + face * BLOCK, got.length), "nonzero mip reaches its matching BC6H face");
    }
    S.img[5][0] = 2;
}

static void check_array(NvProg *pr) {
    // A 2D array compressed texture (BC3, 4 layers, 2 mips) written through a 2D array RGBA32UI alias (Kunitsu-Gami's terrain clipmap arrays)
    static uint8_t storage[4 * W * W * 2];
    tex_t bc = tex2d(NVN_FORMAT_RGBA_DXT5, W, storage), alias = tex2d(NVN_FORMAT_RGBA32UI, BLOCKS, storage);
    bc.d.target = alias.d.target = NVN_TEXTURE_TARGET_2D_ARRAY;
    bc.d.depth = alias.d.depth = 4;
    bc.d.levels = alias.d.levels = 2;
    nvn_tex_layout(&bc.d, &bc.L); nvn_tex_layout(&alias.d, &alias.L);
    mtl_tex_init(&bc); mtl_tex_init(&alias);
    mtl_reg_tex(7, &bc, NULL);
    view_t mip = {.set_levels = 1, .base_level = 1, .nlevels = 1};
    mtl_reg_tex(8, &alias, NULL); mtl_reg_tex(9, &alias, &mip);
    { tex_t pair; CHECK(bcp_find(&alias, &pair) && pair.serial == bc.serial, "a 2D array alias matches its BC3 2D array storage"); }
    id<MTLTexture> mbc = tex_mtl(&bc);
    id<MTLBuffer> p0 = buffer((BLOCKS * BLOCKS + 4) * BLOCK), p1 = pattern(73);
    for (NSUInteger i = 0; i < p0.length; i++) ((uint8_t *)p0.contents)[i] = (uint8_t)(29 + i * 5);
    mtl_sub_begin();
    S.img[5][0] = 8; image_prepare(pr, 0x20);
    S.img[5][0] = 9; image_prepare(pr, 0x20);
    CHECK(g_nbcp == 1, "the two mip bindings share one pending 2D array alias");
    id<MTLTexture> ma = bcp_have(&alias);
    for (unsigned layer = 0; layer < 4; layer++) {
        enc_b_copy_buffer_texture(blit(), p0, layer * BLOCK, BLOCKS * BLOCK, 0, MTLSizeMake(BLOCKS, BLOCKS, 1), ma, layer, 0, MTLOriginMake(0, 0, 0));
        enc_b_copy_buffer_texture(blit(), p1, layer * BLOCK, (BLOCKS / 2) * BLOCK, 0, MTLSizeMake(BLOCKS / 2, BLOCKS / 2, 1), ma, layer, 1, MTLOriginMake(0, 0, 0));
    }
    bcp_flush();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the 2D array alias writes complete");
    for (unsigned layer = 0; layer < 4; layer++) {
        id<MTLBuffer> base = cube_blocks(mbc, 0, layer);
        CHECK(!memcmp(base.contents, (uint8_t *)p0.contents + layer * BLOCK, base.length), "base mip reaches its matching BC3 2D array layer");
        id<MTLBuffer> got = cube_blocks(mbc, 1, layer);
        CHECK(!memcmp(got.contents, (uint8_t *)p1.contents + layer * BLOCK, got.length), "nonzero mip reaches its matching BC3 2D array layer");
    }
    S.img[5][0] = 2;
}

static void check_tail_levels(void) {
    // GitHub issue #3593: an alias declares the compressed texture's levels, more than its own size holds (TIEBREAK's 64x32x2 RGBA32UI, 9 levels of a 256x128 BC texture).
    // Here a 32x32 BC3 texture and its 8x8 RGBA32UI alias both declare 6 levels; Metal makes the alias with the 4 its size holds.
    // 1. An unbacked 2D array alias takes copies at base and tail levels (including multi-layer copies) straight into the BC3 texture without allocating an alias texture.
    {
        static uint8_t storage[2][1 << 15];
        tex_t bc = tex2d(NVN_FORMAT_RGBA_DXT5, W, storage), alias = tex2d(NVN_FORMAT_RGBA32UI, BLOCKS, storage), src2 = tex2d(NVN_FORMAT_RGBA32UI, 1, NULL);
        bc.d.target = alias.d.target = src2.d.target = NVN_TEXTURE_TARGET_2D_ARRAY;
        bc.d.depth = alias.d.depth = src2.d.depth = 2;
        bc.d.levels = alias.d.levels = 6;
        nvn_tex_layout(&bc.d, &bc.L); nvn_tex_layout(&alias.d, &alias.L); nvn_tex_layout(&src2.d, &src2.L);
        mtl_tex_init(&bc); mtl_tex_init(&alias); mtl_tex_init(&src2);
        mtl_reg_tex(10, &bc, NULL); mtl_reg_tex(11, &alias, NULL);
        id<MTLTexture> mbc = tex_mtl(&bc), msrc2 = tex_mtl(&src2);
        while (mbc.parentTexture) mbc = mbc.parentTexture;
        while (msrc2.parentTexture) msrc2 = msrc2.parentTexture;
        mtl_sub_begin(); CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "unbacked 2D array initial fills land first");
        uint64_t bca0 = g_bc_alias_n;
        unsigned levels[2] = {0, 4};
        for (int li = 0; li < 2; li++) {
            unsigned lv = levels[li];
            id<MTLBuffer> pat = buffer(2 * BLOCK), got0 = buffer(BLOCK), got1 = buffer(BLOCK);
            for (int i = 0; i < 2 * BLOCK; i++) ((uint8_t *)pat.contents)[i] = (uint8_t)(lv * 31 + 19 + i);
            run(^(id<MTLBlitCommandEncoder> b) {
                for (unsigned layer = 0; layer < 2; layer++)
                    [b copyFromBuffer:pat sourceOffset:layer * BLOCK sourceBytesPerRow:BLOCK sourceBytesPerImage:BLOCK sourceSize:MTLSizeMake(1, 1, 1)
                            toTexture:msrc2 destinationSlice:layer destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)];
            });
            p_copy_t2t c = {.src = &src2, .dst = &alias, .sr = {0, 0, 0, 1, 1, 2}, .dr = {0, 0, 0, 1, 1, 2}, .has_dv = 1, .dv = {.set_levels = 1, .base_level = lv, .nlevels = 1}};
            mtl_sub_begin(); copy_t2t(&c);
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "unbacked 2D array multi-layer copy completes");
            NSUInteger px = MIN((NSUInteger)4, MAX((NSUInteger)W >> lv, (NSUInteger)1));
            run(^(id<MTLBlitCommandEncoder> b) {
                [b copyFromTexture:mbc sourceSlice:0 sourceLevel:lv sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(px, px, 1)
                          toBuffer:got0 destinationOffset:0 destinationBytesPerRow:BLOCK destinationBytesPerImage:BLOCK];
                [b copyFromTexture:mbc sourceSlice:1 sourceLevel:lv sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(px, px, 1)
                          toBuffer:got1 destinationOffset:0 destinationBytesPerRow:BLOCK destinationBytesPerImage:BLOCK];
            });
            CHECK(!memcmp(got0.contents, pat.contents, BLOCK) && !memcmp(got1.contents, (uint8_t *)pat.contents + BLOCK, BLOCK),
                  "unbacked 2D array copy lands in both BC3 layers at base and tail levels");
        }
        CHECK(!bcp_have(&alias), "unbacked 2D array alias gets no Metal texture of its own");
        CHECK(g_bc_alias_n == bca0 + 2, "unbacked 2D array copies are counted as direct alias copies");
    }

    // 2. Already-backed 2D array and 2D aliases: copies into tail levels 4 and 5 bypass the 4-level alias texture and land in the 6-level BC3 texture.
    for (int array = 1; array >= 0; array--) {
        static uint8_t storage[2][1 << 16];
        tex_t bc = tex2d(NVN_FORMAT_RGBA_DXT5, W, storage[array]), alias = tex2d(NVN_FORMAT_RGBA32UI, BLOCKS, storage[array]), one = tex2d(NVN_FORMAT_RGBA32UI, 1, NULL);
        if (array) { bc.d.target = alias.d.target = NVN_TEXTURE_TARGET_2D_ARRAY; bc.d.depth = alias.d.depth = 2; }
        bc.d.levels = alias.d.levels = 6;
        nvn_tex_layout(&bc.d, &bc.L); nvn_tex_layout(&alias.d, &alias.L);
        mtl_tex_init(&bc); mtl_tex_init(&alias); mtl_tex_init(&one);
        mtl_reg_tex(12 + 2 * array, &bc, NULL); mtl_reg_tex(13 + 2 * array, &alias, NULL);
        { tex_t pair; CHECK(bcp_find(&alias, &pair) && pair.serial == bc.serial, array ? "a 2D array alias declaring 6 levels matches its BC3 texture" : "a 2D alias declaring 6 levels matches its BC3 texture"); }
        id<MTLTexture> mbc = tex_mtl(&bc), malias = tex_mtl(&alias), mone = tex_mtl(&one);
        while (mbc.parentTexture) mbc = mbc.parentTexture;
        while (malias.parentTexture) malias = malias.parentTexture;
        CHECK(mbc.mipmapLevelCount == 6 && malias.mipmapLevelCount == 4, "Metal makes the BC3 texture with 6 levels and the alias with the 4 its 8x8 size holds");
        // the new textures' first fills land in the next submission: land them now, or the source's would overwrite the texel written below through the test's own queue
        mtl_sub_begin(); CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the new textures' fills land first");
        uint64_t tail0 = g_bc_alias_tail_n;
        unsigned expect_copies = array ? 4u : 2u;
        for (unsigned lv = 4; lv < 6; lv++) for (unsigned layer = 0; layer < (array ? 2u : 1u); layer++) {
            id<MTLBuffer> texel = buffer(BLOCK), got = buffer(BLOCK);
            for (int i = 0; i < BLOCK; i++) ((uint8_t *)texel.contents)[i] = (uint8_t)(lv * 40 + layer * 17 + array * 101 + i);
            run(^(id<MTLBlitCommandEncoder> b) { [b copyFromBuffer:texel sourceOffset:0 sourceBytesPerRow:BLOCK sourceBytesPerImage:BLOCK sourceSize:MTLSizeMake(1, 1, 1)
                                                         toTexture:mone destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)]; });
            p_copy_t2t c = {.src = &one, .dst = &alias, .sr = {0, 0, 0, 1, 1, 1}, .dr = {0, 0, (int)layer, 1, 1, 1}, .has_dv = 1, .dv = {.set_levels = 1, .base_level = lv, .nlevels = 1}};
            mtl_sub_begin(); copy_t2t(&c);
            CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the copy into the alias's tail level completes");
            NSUInteger px = MAX((NSUInteger)W >> lv, (NSUInteger)1);
            run(^(id<MTLBlitCommandEncoder> b) { [b copyFromTexture:mbc sourceSlice:layer sourceLevel:lv sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(px, px, 1)
                                                          toBuffer:got destinationOffset:0 destinationBytesPerRow:BLOCK destinationBytesPerImage:BLOCK]; });
            CHECK(!memcmp(got.contents, texel.contents, BLOCK), array ? "a copy into a level the 2D array alias lacks lands in the BC3 texture's block of that level and layer"
                                                                    : "a copy into a level the 2D alias lacks lands in the BC3 texture's block of that level");
        }
        CHECK(g_bc_alias_tail_n == tail0 + expect_copies, "backed alias tail-level copies are counted as tail copies");
    }

    // 3. Negative check: a 2D alias declaring only 4 levels must not accept a copy to level 4 even when its BC3 partner has 6 levels.
    {
        static uint8_t storage[1 << 15];
        tex_t bc = tex2d(NVN_FORMAT_RGBA_DXT5, W, storage), alias = tex2d(NVN_FORMAT_RGBA32UI, BLOCKS, storage), one = tex2d(NVN_FORMAT_RGBA32UI, 1, NULL);
        bc.d.levels = 6; alias.d.levels = 4;
        nvn_tex_layout(&bc.d, &bc.L); nvn_tex_layout(&alias.d, &alias.L);
        mtl_tex_init(&bc); mtl_tex_init(&alias); mtl_tex_init(&one);
        mtl_reg_tex(16, &bc, NULL); mtl_reg_tex(17, &alias, NULL);
        id<MTLTexture> mbc = tex_mtl(&bc), malias = tex_mtl(&alias), mone = tex_mtl(&one);
        while (mbc.parentTexture) mbc = mbc.parentTexture;
        while (malias.parentTexture) malias = malias.parentTexture;
        mtl_sub_begin(); CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "undeclared-level negative check fills land first");
        id<MTLBuffer> texel = buffer(BLOCK), before = buffer(BLOCK), after = buffer(BLOCK);
        for (int i = 0; i < BLOCK; i++) ((uint8_t *)texel.contents)[i] = (uint8_t)(0xa5 + i);
        run(^(id<MTLBlitCommandEncoder> b) {
            [b copyFromBuffer:texel sourceOffset:0 sourceBytesPerRow:BLOCK sourceBytesPerImage:BLOCK sourceSize:MTLSizeMake(1, 1, 1)
                    toTexture:mone destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)];
            [b copyFromTexture:mbc sourceSlice:0 sourceLevel:4 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(2, 2, 1)
                      toBuffer:before destinationOffset:0 destinationBytesPerRow:BLOCK destinationBytesPerImage:BLOCK];
        });
        uint64_t bca0 = g_bc_alias_n, tail0 = g_bc_alias_tail_n;
        p_copy_t2t c = {.src = &one, .dst = &alias, .sr = {0, 0, 0, 1, 1, 1}, .dr = {0, 0, 0, 1, 1, 1}, .has_dv = 1, .dv = {.set_levels = 1, .base_level = 4, .nlevels = 1}};
        mtl_sub_begin(); copy_t2t(&c);
        CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "undeclared-level copy submission completes");
        run(^(id<MTLBlitCommandEncoder> b) {
            [b copyFromTexture:mbc sourceSlice:0 sourceLevel:4 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(2, 2, 1)
                      toBuffer:after destinationOffset:0 destinationBytesPerRow:BLOCK destinationBytesPerImage:BLOCK];
        });
        CHECK(g_bc_alias_n == bca0 && g_bc_alias_tail_n == tail0 && !memcmp(before.contents, after.contents, BLOCK),
              "a copy beyond the alias's declared mip count is not forwarded to the BC3 partner");
    }
}

static void check_deferred_coalesce(NvProg *pr) {
    static uint8_t storage[8][W * W];
    tex_t bc = tex2d(NVN_FORMAT_RGBA_DXT5, W, storage), alias = tex2d(NVN_FORMAT_RGBA32UI, BLOCKS, storage);
    bc.d.target = alias.d.target = NVN_TEXTURE_TARGET_2D_ARRAY;
    bc.d.depth = alias.d.depth = 8;
    alias.d.flags |= NVN_TEXTURE_FLAGS_IMAGE;
    nvn_tex_layout(&bc.d, &bc.L); nvn_tex_layout(&alias.d, &alias.L);
    mtl_tex_init(&bc); mtl_tex_init(&alias);
    mtl_reg_tex(20, &bc, NULL); mtl_reg_tex(21, &alias, NULL);
    id<MTLTexture> mbc = tex_mtl(&bc), malias = tex_mtl(&alias);
    while (mbc.parentTexture) mbc = mbc.parentTexture;
    while (malias.parentTexture) malias = malias.parentTexture;
    mtl_sub_begin(); CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "deferred 8-layer pair initial fills land");

    // Five+ consecutive compute dispatches writing the same uncompressed side coalesce into 0 mid-batch copies and 1 batched flush.
    NvShader *writer = pr->sh[5];
    NvShader *reader = [NvShader new];
    reader->stage = 5; reader->rf.nb = 1;
    reader->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEX, .reg = 0, .dtt = MTLTextureType2DArray};
    NvShader *bindless = [NvShader new];
    bindless->stage = 5; bindless->rf.nb = 1;
    bindless->rf.b[0] = (nvn_rbind){.kind = NVN_RB_TEXP, .dtt = MTLTextureType2D};

    S.tex_base = 0; S.img[5][0] = 21; S.tex[5][0] = 20;
    uint64_t copies0 = g_bcp_copies;
    id<MTLBuffer> pat = buffer(8 * BLOCKS * BLOCKS * BLOCK);
    for (size_t i = 0; i < pat.length; i++) ((uint8_t *)pat.contents)[i] = (uint8_t)((i * 37u + 13u) & 0xffu);

    mtl_sub_begin();
    for (unsigned s = 0; s < 8; s++) {
        CHECK(!bcp_conflict_cs(writer, 0), "writer dispatch writing same alias does not conflict with pending bcp entry");
        CHECK(!bcp_conflict_cs(bindless, 0), "bindless shader without barrier does not conflict with pending bcp entry");
        image_prepare(pr, 0x20);
        enc_b_copy_buffer_texture(blit(), pat, (size_t)s * BLOCKS * BLOCKS * BLOCK, BLOCKS * BLOCK, BLOCKS * BLOCKS * BLOCK,
                                  MTLSizeMake(BLOCKS, BLOCKS, 1), malias, s, 0, MTLOriginMake(0, 0, 0));
    }
    CHECK(g_nbcp == 1, "8 consecutive writes coalesce into 1 pending bcp entry");
    CHECK(g_bcp_copies == copies0, "no eager bcp_after_to copies ran during consecutive writes");
    CHECK(bcp_conflict_cs(reader, 0), "direct reader of compressed side conflicts with pending bcp entry");
    g_fb_bar++;
    CHECK(bcp_conflict_cs(bindless, 0), "bindless shader after barrier conflicts with pending bcp entry");
    // Flush via submission commit (sub_quiesce_encoders -> bcp_flush_idle -> bcp_blocks_batch).
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "coalesced 8-layer flush submission completes");
    CHECK(g_nbcp == 0, "submission commit drained g_nbcp");
    CHECK(g_bcp_copies == copies0 + 1, "8 consecutive writes flushed in exactly 1 batched compressed-alias copy");

    int ok = 1;
    id<MTLBuffer> got = buffer(BLOCKS * BLOCKS * BLOCK);
    for (unsigned s = 0; s < 8; s++) {
        run(^(id<MTLBlitCommandEncoder> b) {
            [b copyFromTexture:mbc sourceSlice:s sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(W, W, 1)
                      toBuffer:got destinationOffset:0 destinationBytesPerRow:BLOCKS * BLOCK destinationBytesPerImage:BLOCKS * BLOCKS * BLOCK];
        });
        ok &= !memcmp(got.contents, (const uint8_t *)pat.contents + (size_t)s * BLOCKS * BLOCKS * BLOCK, BLOCKS * BLOCKS * BLOCK);
    }
    CHECK(ok, "coalesced 8-layer batched copy matches every layer byte for byte");
}

static void check_draw_image_sync(void) {
    // Real Metal render-pass image stores into an RGBA32UI texture aliasing a BC3 partner:
    // 1. Opening a new render pass (!g_enc): rp_begin_ex_() must not flush the upcoming draw's image write before the draw runs.
    // 2. Prior deferred compute write on pair A + render-pass draw writing pair B: rp_begin_ex_() flushes A while keeping B staged until draw commit -> rp_end().
    // 3. Pass split on an already-open pass (g_enc != nil -> rp_end() -> rp_begin_ex(0)): the split must not lose the upcoming draw's staged write.
    // 4. Skipped draw (both faces culled): staged writes are discarded without polluting g_bcp_pend or triggering copies.
    static uint8_t storage_a[W * W], storage_b[W * W], rt_mem[W * W * 4];
    tex_t bc_a = tex2d(NVN_FORMAT_RGBA_DXT5, W, storage_a), alias_a = tex2d(NVN_FORMAT_RGBA32UI, BLOCKS, storage_a);
    tex_t bc_b = tex2d(NVN_FORMAT_RGBA_DXT5, W, storage_b), alias_b = tex2d(NVN_FORMAT_RGBA32UI, BLOCKS, storage_b);
    tex_t rt_col = tex2d(NVN_FORMAT_RGBA8, BLOCKS, rt_mem);
    alias_a.d.flags |= NVN_TEXTURE_FLAGS_IMAGE;
    alias_b.d.flags |= NVN_TEXTURE_FLAGS_IMAGE;
    mtl_tex_init(&bc_a); mtl_tex_init(&alias_a);
    mtl_tex_init(&bc_b); mtl_tex_init(&alias_b);
    mtl_tex_init(&rt_col);
    mtl_reg_tex(30, &bc_a, NULL); mtl_reg_tex(31, &alias_a, NULL);
    mtl_reg_tex(32, &bc_b, NULL); mtl_reg_tex(33, &alias_b, NULL);

    id<MTLTexture> mbc_a = tex_mtl(&bc_a), malias_a = tex_mtl(&alias_a);
    id<MTLTexture> mbc_b = tex_mtl(&bc_b), malias_b = tex_mtl(&alias_b);
    id<MTLTexture> mrt = tex_mtl(&rt_col);
    while (mbc_a.parentTexture) mbc_a = mbc_a.parentTexture;
    while (malias_a.parentTexture) malias_a = malias_a.parentTexture;
    while (mbc_b.parentTexture) mbc_b = mbc_b.parentTexture;
    while (malias_b.parentTexture) malias_b = malias_b.parentTexture;
    CHECK(mbc_a && malias_a && mbc_b && malias_b && mrt, "draw-image sync textures created");
    mtl_sub_begin(); CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "draw-image initial fills land");

    NSError *err = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct VOut { float4 pos [[position]]; uint layer [[render_target_array_index]]; };\n"
        "vertex float4 vs_tri(uint n [[vertex_id]]) { return float4(n == 1 ? 3.0 : -1.0, n == 2 ? 3.0 : -1.0, 0.0, 1.0); }\n"
        "vertex VOut vs_tri_layered(uint n [[vertex_id]]) { VOut o; o.pos = float4(n == 1 ? 3.0 : -1.0, n == 2 ? 3.0 : -1.0, 0.0, 1.0); o.layer = 0; return o; }\n"
        "struct A { texture2d<uint, access::write> image [[id(0)]]; };\n"
        "fragment float4 fs_w41(float4 p [[position]], constant A &a [[buffer(0)]]) { a.image.write(uint4(41u, 42u, 43u, 44u), uint2(p.xy)); return float4(0, 1, 0, 1); }\n"
        "fragment float4 fs_w77(float4 p [[position]], constant A &a [[buffer(0)]]) { a.image.write(uint4(77u, 78u, 79u, 80u), uint2(p.xy)); return float4(1, 0, 0, 1); }\n"
        "fragment float4 fs_plain(float4 p [[position]]) { return float4(0, 0, 1, 1); }\n"
        "kernel void cs_w99(uint2 gid [[thread_position_in_grid]], constant A &a [[buffer(0)]]) { if (gid.x < 8u && gid.y < 8u) a.image.write(uint4(99u, 100u, 101u, 102u), gid); }\n"
        options:nil error:&err];
    CHECK(lib != nil, "draw-image sync shaders compile");
    if (!lib) { fprintf(stderr, "%s\n", err.localizedDescription.UTF8String); return; }

    prog_t p_w41 = {.serial = nvn_new_serial()}, p_w77 = {.serial = nvn_new_serial()}, p_plain = {.serial = nvn_new_serial()}, p_cs = {.serial = nvn_new_serial()};
    NvProg *pr41 = [NvProg new], *pr77 = [NvProg new], *pr_plain = [NvProg new], *pr_cs = [NvProg new];
    pr41->sh[0] = [NvShader new]; pr41->sh[0]->stage = 0; pr41->sh[0]->fn = [lib newFunctionWithName:@"vs_tri"];
    pr41->sh[1] = [NvShader new]; pr41->sh[1]->stage = 1; pr41->sh[1]->fn = [lib newFunctionWithName:@"fs_w41"];
    pr41->sh[1]->rf.color_known = 1; pr41->sh[1]->rf.color_mask = 1; pr41->sh[1]->rf.nb = 1;
    pr41->sh[1]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_IMG, .aid = 0, .reg = 0, .rw = 1, .dtt = MTLTextureType2D, .dpf = NVN_DPF_UINT};
    pr41->sh[1]->ae = [pr41->sh[1]->fn newArgumentEncoderWithBufferIndex:0]; pr41->sh[1]->arg_len = pr41->sh[1]->ae.encodedLength;
    serial_put(p_w41.serial, pr41);

    pr77->sh[0] = [NvShader new]; pr77->sh[0]->stage = 0; pr77->sh[0]->fn = [lib newFunctionWithName:@"vs_tri_layered"]; pr77->sh[0]->layer_out = 1;
    pr77->sh[1] = [NvShader new]; pr77->sh[1]->stage = 1; pr77->sh[1]->fn = [lib newFunctionWithName:@"fs_w77"];
    pr77->sh[1]->rf.color_known = 1; pr77->sh[1]->rf.color_mask = 1; pr77->sh[1]->rf.nb = 1;
    pr77->sh[1]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_IMG, .aid = 0, .reg = 0, .rw = 1, .dtt = MTLTextureType2D, .dpf = NVN_DPF_UINT};
    pr77->sh[1]->ae = [pr77->sh[1]->fn newArgumentEncoderWithBufferIndex:0]; pr77->sh[1]->arg_len = pr77->sh[1]->ae.encodedLength;
    serial_put(p_w77.serial, pr77);

    pr_plain->sh[0] = [NvShader new]; pr_plain->sh[0]->stage = 0; pr_plain->sh[0]->fn = [lib newFunctionWithName:@"vs_tri"];
    pr_plain->sh[1] = [NvShader new]; pr_plain->sh[1]->stage = 1; pr_plain->sh[1]->fn = [lib newFunctionWithName:@"fs_plain"];
    pr_plain->sh[1]->rf.color_known = 1; pr_plain->sh[1]->rf.color_mask = 1;
    serial_put(p_plain.serial, pr_plain);

    pr_cs->sh[5] = [NvShader new]; pr_cs->sh[5]->stage = 5; pr_cs->sh[5]->fn = [lib newFunctionWithName:@"cs_w99"];
    pr_cs->sh[5]->rf.tg[0] = 8; pr_cs->sh[5]->rf.tg[1] = 8; pr_cs->sh[5]->rf.tg[2] = 1;
    pr_cs->sh[5]->rf.nb = 1;
    pr_cs->sh[5]->rf.b[0] = (nvn_rbind){.kind = NVN_RB_IMG, .aid = 0, .reg = 0, .rw = 1, .dtt = MTLTextureType2D, .dpf = NVN_DPF_UINT};
    pr_cs->sh[5]->ae = [pr_cs->sh[5]->fn newArgumentEncoderWithBufferIndex:0]; pr_cs->sh[5]->arg_len = pr_cs->sh[5]->ae.encodedLength;
    serial_put(p_cs.serial, pr_cs);

    // Seed both pairs with a distinct stale sentinel (0x7069800b = 1,885,954,651) and mark synced.
    id<MTLBuffer> stale = buffer(BLOCKS * BLOCKS * BLOCK);
    for (int i = 0; i < BLOCKS * BLOCKS * 4; i++) ((uint32_t *)stale.contents)[i] = 1885954651u;
    run(^(id<MTLBlitCommandEncoder> b) {
        [b copyFromBuffer:stale sourceOffset:0 sourceBytesPerRow:BLOCKS * BLOCK sourceBytesPerImage:BLOCKS * BLOCKS * BLOCK sourceSize:MTLSizeMake(BLOCKS, BLOCKS, 1) toTexture:malias_a destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)];
        [b copyFromBuffer:stale sourceOffset:0 sourceBytesPerRow:BLOCKS * BLOCK sourceBytesPerImage:BLOCKS * BLOCKS * BLOCK sourceSize:MTLSizeMake(W, W, 1) toTexture:mbc_a destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)];
        [b copyFromBuffer:stale sourceOffset:0 sourceBytesPerRow:BLOCKS * BLOCK sourceBytesPerImage:BLOCKS * BLOCKS * BLOCK sourceSize:MTLSizeMake(BLOCKS, BLOCKS, 1) toTexture:malias_b destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)];
        [b copyFromBuffer:stale sourceOffset:0 sourceBytesPerRow:BLOCKS * BLOCK sourceBytesPerImage:BLOCKS * BLOCKS * BLOCK sourceSize:MTLSizeMake(W, W, 1) toTexture:mbc_b destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)];
    });
    bcp_mark(malias_a, mbc_a);
    bcp_mark(malias_b, mbc_b);

    // 1. Draw opening a new render pass (!g_enc) writes uint4(41, 42, 43, 44) to alias_a via fragment image store.
    state_reset(); memset(&R, 0, sizeof R);
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &rt_col;
    S.prog = &p_w41; S.img[1][0] = 31;
    p_draw tri = {.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .first = 0, .count = 3, .instances = 1};
    mtl_sub_begin();
    draw_(&tri, NULL);
    CHECK(g_nbcp == 1 && !g_nbcp_stage && !g_bcp_stage_depth, "pass-opening draw commits its staged bcp write after rp_begin_ex");
    rp_end();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "pass-opening draw submission completes");
    {
        id<MTLBuffer> ta = texels_of(malias_a), ba = blocks_of(mbc_a);
        const uint32_t *tv = (const uint32_t *)ta.contents, *bv = (const uint32_t *)ba.contents;
        int ok_t = 1, ok_b = 1;
        for (int i = 0; i < BLOCKS * BLOCKS; i++) {
            ok_t &= tv[i * 4 + 0] == 41u && tv[i * 4 + 1] == 42u && tv[i * 4 + 2] == 43u && tv[i * 4 + 3] == 44u;
            ok_b &= bv[i * 4 + 0] == 41u && bv[i * 4 + 1] == 42u && bv[i * 4 + 2] == 43u && bv[i * 4 + 3] == 44u;
        }
        CHECK(ok_t, "pass-opening draw writes 41..44 into the uncompressed image");
        CHECK(ok_b, "pass-opening draw propagates 41..44 to the BC3 partner after the pass ends");
    }

    // 2. Deferred compute write on pair A followed by pass-opening draw writing pair B:
    //    rp_begin_ex_() must flush A's completed compute write (99..102) while preserving B's staged draw write (41..44).
    state_reset(); memset(&R, 0, sizeof R);
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &rt_col;
    S.cprog = &p_cs; S.img[5][0] = 31;
    S.prog = &p_w41; S.img[1][0] = 33;
    p_dispatch dp = {.x = 1, .y = 1, .z = 1};
    mtl_sub_begin();
    dispatch(&dp);
    CHECK(g_nbcp == 1 && !g_nbcp_stage, "compute dispatch leaves pair A pending in g_bcp_pend");
    draw_(&tri, NULL);
    CHECK(g_nbcp == 1 && !g_nbcp_stage, "after rp_begin_ex flushed A, only pair B is pending for the open render pass");
    rp_end();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "compute-then-draw submission completes");
    {
        id<MTLBuffer> ba = blocks_of(mbc_a), bb = blocks_of(mbc_b);
        const uint32_t *va = (const uint32_t *)ba.contents, *vb = (const uint32_t *)bb.contents;
        int ok_a = 1, ok_b = 1;
        for (int i = 0; i < BLOCKS * BLOCKS; i++) {
            ok_a &= va[i * 4 + 0] == 99u && va[i * 4 + 1] == 100u && va[i * 4 + 2] == 101u && va[i * 4 + 3] == 102u;
            ok_b &= vb[i * 4 + 0] == 41u && vb[i * 4 + 1] == 42u && vb[i * 4 + 2] == 43u && vb[i * 4 + 3] == 44u;
        }
        CHECK(ok_a, "deferred compute write on pair A flushes to BC3 partner before the render pass");
        CHECK(ok_b, "pass-opening draw write on pair B still reaches its BC3 partner after the pass");
    }

    // 3. Pass split on an already-open pass: plain draw opens non-layered pass, then layered draw splits (rp_end -> rp_begin_ex(0)) and writes 77..80 to pair B.
    state_reset(); memset(&R, 0, sizeof R);
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &rt_col;
    mtl_sub_begin();
    S.prog = &p_plain;
    draw_(&tri, NULL);
    CHECK(g_enc != nil, "plain draw leaves a non-layered render pass open");
    S.prog = &p_w77; S.img[1][0] = 33;
    draw_(&tri, NULL);
    CHECK(g_enc != nil && g_nbcp == 1 && !g_nbcp_stage, "mid-pass split preserves and commits the layered draw's bcp write in the new pass");
    rp_end();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "mid-pass split submission completes");
    {
        id<MTLBuffer> bb = blocks_of(mbc_b);
        const uint32_t *vb = (const uint32_t *)bb.contents;
        int ok = 1;
        for (int i = 0; i < BLOCKS * BLOCKS; i++)
            ok &= vb[i * 4 + 0] == 77u && vb[i * 4 + 1] == 78u && vb[i * 4 + 2] == 79u && vb[i * 4 + 3] == 80u;
        CHECK(ok, "mid-pass split draw propagates 77..80 to the BC3 partner");
    }

    // 4. Skipped draw (both faces culled) must discard staged writes without polluting g_bcp_pend or copying.
    state_reset(); memset(&R, 0, sizeof R);
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &rt_col;
    S.prog = &p_w41; S.img[1][0] = 33; S.poly.cull = NVN_FACE_FRONT_AND_BACK;
    uint64_t copies0 = g_bcp_copies;
    mtl_sub_begin();
    draw_(&tri, NULL);
    CHECK(g_enc == nil && g_nbcp == 0 && g_nbcp_stage == 0 && g_bcp_stage_depth == 0, "culled draw discards staged bcp writes");
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "culled draw submission completes");
    CHECK(g_bcp_copies == copies0, "culled draw triggers no compressed-alias copy");

    state_reset(); memset(&R, 0, sizeof R);
}

int main(void) { @autoreleasepool {
    mtl_init();
    static uint8_t storage[W * W], other[BLOCKS * BLOCKS * BLOCK];   // the compressed texture's guest storage (BC3: one byte per texel), and storage nothing else shares
    tex_t bc = tex2d(NVN_FORMAT_RGBA_DXT5, W, storage), alias = tex2d(NVN_FORMAT_RGBA32UI, BLOCKS, storage);
    tex_t src = tex2d(NVN_FORMAT_RGBA32UI, BLOCKS, NULL), apart = tex2d(NVN_FORMAT_RGBA32UI, BLOCKS, other);
    mtl_tex_init(&bc); mtl_tex_init(&alias); mtl_tex_init(&src); mtl_tex_init(&apart);
    mtl_reg_tex(1, &bc, NULL); mtl_reg_tex(2, &alias, NULL);
    id<MTLTexture> mbc = tex_mtl(&bc), msrc = tex_mtl(&src);
    while (mbc.parentTexture) mbc = mbc.parentTexture;
    CHECK(mbc && bc_block_bytes(mbc.pixelFormat) == BLOCK, "the compressed texture is BC3 in Metal");
    CHECK(msrc && msrc.pixelFormat == MTLPixelFormatRGBA32Uint, "the source is RGBA32UI");

    fill(msrc, 3);
    copy(&src, &alias);
    id<MTLBuffer> got = blocks_of(mbc), want = buffer(BLOCKS * BLOCKS * BLOCK);
    run(^(id<MTLBlitCommandEncoder> b) { [b copyFromTexture:msrc sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(BLOCKS, BLOCKS, 1)
                                                  toBuffer:want destinationOffset:0 destinationBytesPerRow:BLOCKS * BLOCK destinationBytesPerImage:BLOCKS * BLOCKS * BLOCK]; });
    CHECK(!memcmp(got.contents, want.contents, got.length), "the copy into the alias lands in the compressed texture's blocks");
    CHECK(g_bc_alias_n == 1, "and is counted as an alias copy");
    CHECK(!tex_get(alias.serial), "the alias gets no Metal texture of its own");

    fill(msrc, 101);
    copy(&src, &apart);
    id<MTLBuffer> again = blocks_of(mbc);
    CHECK(!memcmp(again.contents, got.contents, got.length), "a copy into a texture over other storage leaves the compressed texture as it was");
    CHECK(g_bc_alias_n == 1, "and is not an alias copy");

    copy(&src, &alias);   // a second alias copy reuses the staging buffer
    id<MTLBuffer> third = blocks_of(mbc), want2 = buffer(BLOCKS * BLOCKS * BLOCK);
    run(^(id<MTLBlitCommandEncoder> b) { [b copyFromTexture:msrc sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(BLOCKS, BLOCKS, 1)
                                                  toBuffer:want2 destinationOffset:0 destinationBytesPerRow:BLOCKS * BLOCK destinationBytesPerImage:BLOCKS * BLOCKS * BLOCK]; });
    CHECK(!memcmp(third.contents, want2.contents, third.length), "a second copy into the alias lands too");
    CHECK(g_bc_alias_n == 2, "and is counted");

    // An image store into the alias, as image_prepare sees it before a dispatch: the alias, made now, is filled from the compressed texture first; the store goes into the
    // compressed texture when the dispatch ends (Mortal Kombat 11's BC3CompressTexture writes its RGBA32UI image this way)
    NvShader *cs = [NvShader new]; NvProg *pr = [NvProg new]; pr->sh[5] = cs;
    cs->rf.nb = 1; cs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_IMG, .reg = 0, .rw = 1};
    S.img[5][0] = 2;
    uint64_t fills = g_bcp_fills, copies = g_bcp_copies;
    id<MTLBuffer> p1 = pattern(37);
    mtl_sub_begin(); image_prepare(pr, 0x20);
    id<MTLTexture> malias = bcp_have(&alias);
    CHECK(malias && malias.pixelFormat == MTLPixelFormatRGBA32Uint, "the image store makes the alias's texture");
    CHECK(g_nbcp == 1, "and notes the alias as written");
    store(malias, p1, 0, 0, BLOCKS, BLOCKS); bcp_flush();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the image store's submission completes");
    CHECK(g_bcp_fills == fills + 1, "the alias was filled from the compressed texture before its first write");
    CHECK(g_bcp_copies == copies + 1, "the store was copied into the compressed texture");
    CHECK(!memcmp(blocks_of(mbc).contents, p1.contents, p1.length), "the image store reaches the compressed texture's blocks byte for byte");

    // A copy into the compressed texture (blocks 0-3 x 0-3, 16x16 pixels) goes into the alias's texels there; the rest of the alias stays
    static uint8_t bsrc_storage[W * W];
    tex_t bsrc = tex2d(NVN_FORMAT_RGBA_DXT5, W, bsrc_storage); mtl_tex_init(&bsrc);
    id<MTLTexture> mbsrc = tex_mtl(&bsrc); id<MTLBuffer> p2 = pattern(91);
    run(^(id<MTLBlitCommandEncoder> b) { [b copyFromBuffer:p2 sourceOffset:0 sourceBytesPerRow:BLOCKS * BLOCK sourceBytesPerImage:BLOCKS * BLOCKS * BLOCK
                                               sourceSize:MTLSizeMake(W, W, 1) toTexture:mbsrc destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)]; });
    { tex_t pair; CHECK(bcp_find(&bc, &pair) && pair.serial == alias.serial, "the compressed texture's pair is the alias"); }
    p_copy_t2t cc = {.src = &bsrc, .dst = &bc, .sr = {0, 0, 0, 16, 16, 1}, .dr = {0, 0, 0, 16, 16, 1}};
    mtl_sub_begin(); copy_t2t(&cc);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the compressed copy's submission completes");
    // p2's first 4x4 blocks, as the source texture's blocks 0-3 x 0-3 (its rows are 8 blocks long, as the alias's are)
    id<MTLBuffer> a2 = texels_of(malias), want_a2 = buffer(BLOCKS * BLOCKS * BLOCK);
    memcpy(want_a2.contents, p1.contents, p1.length);
    for (int y = 0; y < 4; y++) memcpy((uint8_t *)want_a2.contents + y * BLOCKS * BLOCK, (uint8_t *)p2.contents + y * BLOCKS * BLOCK, 4 * BLOCK);
    CHECK(!memcmp(a2.contents, want_a2.contents, a2.length), "a copy into the compressed texture reaches the alias's texels there, and only there");

    // A store into another part of the alias, then the whole alias into the compressed texture: the compressed copy's blocks stay, as the alias carried them
    id<MTLBuffer> p3 = pattern(201);
    mtl_sub_begin(); image_prepare(pr, 0x20);
    CHECK(g_nbcp == 1, "the second store is noted");
    store(malias, p3, 4, 4, BLOCKS, BLOCKS); bcp_flush();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the second store's submission completes");
    CHECK(g_bcp_fills == fills + 1, "an alias equal to the compressed texture is not filled again");
    id<MTLBuffer> b3 = blocks_of(mbc);
    CHECK(blocks_eq(b3, want_a2, 0, 0, 4, 4), "the compressed copy's blocks survive the alias's later store");
    CHECK(blocks_eq(b3, p3, 4, 4, BLOCKS, BLOCKS), "the second store's blocks are in the compressed texture");
    CHECK(blocks_eq(b3, p1, 4, 0, BLOCKS, 4) && blocks_eq(b3, p1, 0, 4, 4, BLOCKS), "and the blocks neither wrote are the first store's");

    // A read-only image binding writes nothing: no note, no copy
    cs->rf.b[0].rw = 0; copies = g_bcp_copies;
    mtl_sub_begin(); image_prepare(pr, 0x20); bcp_flush();
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the read-only submission completes");
    CHECK(g_bcp_copies == copies, "a read-only image binding copies nothing");

    // Image handles are relative to the execution pool's base (bound_img): raw slot 1 with base 1 is registration 2, the alias
    cs->rf.b[0].rw = 1; S.tex_base = 1; S.img[5][0] = 1;
    mtl_sub_begin(); image_prepare(pr, 0x20);
    CHECK(g_nbcp == 1, "a handle relative to the pool's base finds the alias");
    bcp_flush(); CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the pool-base submission completes");
    S.tex_base = 0; S.img[5][0] = 2;

    // A render pass into the alias (a clear to 5, 6, 7, 8 in every texel) goes into the compressed texture when the pass ends
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &alias; R.clear_c[0] = 1; R.cc[0] = MTLClearColorMake(5, 6, 7, 8);
    mtl_sub_begin(); CHECK(rp_begin() != nil, "the pass into the alias opens");
    CHECK(g_nbcp == 1, "the attachment is noted as written");
    rp_end(); CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the pass's submission completes");
    id<MTLBuffer> b4 = blocks_of(mbc); int cleared = 1;
    for (int i = 0; i < BLOCKS * BLOCKS; i++) { const uint32_t *v = (const uint32_t *)((const uint8_t *)b4.contents + i * BLOCK); cleared &= v[0] == 5 && v[1] == 6 && v[2] == 7 && v[3] == 8; }
    CHECK(cleared, "the pass's texels are the compressed texture's blocks");
    R.has_rt = 0; R.rt.n = 0; R.rt.color[0] = NULL; R.clear_c[0] = 0;

    // The ID registers another texture: the pair is gone, and a copy into the compressed texture no longer reaches the old alias
    mtl_reg_tex(2, &apart, NULL);
    { tex_t pair; CHECK(!bcp_find(&bc, &pair), "a registration that changes texture leaves the pair"); }

    // A second alias over the same storage, made after the compressed texture was written, takes its blocks at once (bcp_up_fill, in the upload batch): a shader may read the
    // alias before writing it, and a texture binding resolved inside a render pass cannot copy in the replay's order
    tex_t alias2 = tex2d(NVN_FORMAT_RGBA32UI, BLOCKS, storage); mtl_tex_init(&alias2); mtl_reg_tex(3, &alias2, NULL);
    id<MTLBuffer> bc_now = blocks_of(mbc);
    mtl_sub_begin(); id<MTLTexture> ma2 = tex_mtl(&alias2);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the second alias's submission completes");
    CHECK(ma2 && !memcmp(texels_of(ma2).contents, bc_now.contents, bc_now.length), "an alias made after the compressed texture's write holds its blocks");

    // The CPU's bytes uploaded into the compressed texture (a packaged texture taken from its storage) reach the alias too (bcp_up_follow)
    id<MTLBuffer> p4 = pattern(17);
    run(^(id<MTLBlitCommandEncoder> b) { [b copyFromBuffer:p4 sourceOffset:0 sourceBytesPerRow:BLOCKS * BLOCK sourceBytesPerImage:BLOCKS * BLOCKS * BLOCK
                                               sourceSize:MTLSizeMake(W, W, 1) toTexture:mbc destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)]; });
    mtl_sub_begin(); bcp_up_follow(&bc, mbc);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the upload's submission completes");
    CHECK(!memcmp(texels_of(ma2).contents, p4.contents, p4.length), "an upload into the compressed texture reaches the alias");

    // A texture clear of the alias (clear_tex, unsigned 9, 10, 11, 12 over blocks 2-5 x 1-3) goes into the compressed texture's blocks there, and only there
    p_clear_tex ct = {.tex = &alias2, .is_uint = 1, .r = {2, 1, 0, 4, 3, 1}, .mask = 0xf, .c.u = {9, 10, 11, 12}};
    mtl_sub_begin(); clear_tex(&ct);
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the texture clear's submission completes");
    id<MTLBuffer> b5 = blocks_of(mbc); int in = 1, out = 1;
    for (int y = 0; y < BLOCKS; y++) for (int x = 0; x < BLOCKS; x++) { const uint32_t *v = (const uint32_t *)((const uint8_t *)b5.contents + (y * BLOCKS + x) * BLOCK);
        if (x >= 2 && x < 6 && y >= 1 && y < 4) in &= v[0] == 9 && v[1] == 10 && v[2] == 11 && v[3] == 12;
        else out &= !memcmp(v, (const uint8_t *)p4.contents + (y * BLOCKS + x) * BLOCK, BLOCK); }
    CHECK(in, "the cleared texels are the compressed texture's blocks");
    CHECK(out, "and the blocks outside the clear stay");

    // A scissored zero clear of the alias as a render target (clear_rect_zero: blocks 0-2 x 5-7) goes into the compressed texture too
    R.has_rt = 1; R.rt.n = 1; R.rt.color[0] = &alias2; R.has_sc = 1; R.sc = (p_scissor){0, 5, 3, 3};
    mtl_sub_begin(); CHECK(clear_rect_zero(0), "the scissored clear is taken");
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "the scissored clear's submission completes");
    id<MTLBuffer> b6 = blocks_of(mbc); int zero = 1;
    for (int y = 5; y < 8; y++) for (int i = 0; i < 3 * BLOCK; i++) zero &= ((const uint8_t *)b6.contents)[(y * BLOCKS) * BLOCK + i] == 0;
    CHECK(zero, "the scissored zero clear reaches the compressed texture's blocks");
    CHECK(blocks_eq(b6, b5, 3, 5, BLOCKS, BLOCKS) && blocks_eq(b6, b5, 0, 0, BLOCKS, 5), "and the rest stays");
    R.has_rt = 0; R.rt.n = 0; R.rt.color[0] = NULL; R.has_sc = 0;

    check_cube(pr);
    check_array(pr);
    check_tail_levels();
    check_deferred_coalesce(pr);
    check_draw_image_sync();

    printf("t_bc_alias: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
