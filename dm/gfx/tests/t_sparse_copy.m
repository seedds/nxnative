// GPU copies into a texture of a sparse pool that the host uploads whole (tex_from_storage): the copy reaches the physical memory mapped behind the texture, as the hardware's does
// (gsb_swz through the page table); a copy into a level of a texture bound from that level (sparse_view) lands in that level (tex_mtl_all); and an upload after a mapping change keeps
// what earlier copies wrote, also when the copy's command buffer is still running (the upload batch's GPU gather, or on the CPU sp_store_wait). Densha de GO!! Hashiro Yamanote Line
// streams the finer levels of its sparse ASTC textures in by buffer-to-texture copies, and every upload after a mapping change put back zeros (GitHub #2350). A gather alone leaves the physical pool it reads out of the residency set (gather_only). Run twice: with the GPU
// deswizzle (the gather on the GPU) and without it (the gather on the CPU). Texel values are literal colours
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
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } else printf("PASS: %s\n", label); } while (0)
static void next_sub(void) { mtl_sub_commit(); mtl_drain(); mtl_sub_begin(); }
static int map(pool_t *virt, pool_t *phys, uint64_t voff, uint64_t poff, uint64_t size) {
    map_req req = {.phys = (NVNmemoryPool *)phys, .voff = (int64_t)voff, .poff = (int64_t)poff, .size = size};
    return h_nvnMemoryPoolMapVirtual((NVNmemoryPool *)virt, 1, (const NVNmappingRequest *)&req);
}
// A buffer-to-texture copy of the whole of level `level` (w x w) from src, through a view of that level, replayed in the open submission
static void copy_in(pool_t *cpool, NVNtexture *tx, unsigned level, unsigned w, const void *src) {
    NVNcommandBuffer cmd; h_nvnCommandBufferInitialize(&cmd, NULL);
    h_nvnCommandBufferAddCommandMemory(&cmd, (const NVNmemoryPool *)cpool, 0, 65536);
    h_nvnCommandBufferBeginRecording(&cmd);
    NVNtextureView v; h_nvnTextureViewSetDefaults(&v); h_nvnTextureViewSetLevels(&v, (int)level, 1);
    NVNcopyRegion r = {0, 0, 0, (int)w, (int)w, 1};
    h_nvnCommandBufferCopyBufferToTexture(&cmd, (NVNbufferAddress)src, tx, &v, &r, 0);
    NVNcommandHandle h = h_nvnCommandBufferEndRecording(&cmd);
    uint8_t *linear = nvn_rec_linear(h, NULL);
    state_reset(); memset(&R, 0, sizeof R); mtl_exec(linear);
    free(linear); h_nvnCommandBufferFinalize(&cmd);
}
static int words_not(const uint8_t *p, uint64_t n, uint32_t want) { int bad = 0; for (uint64_t i = 0; i < n; i += 4) bad += *(const uint32_t *)(p + i) != want; return bad; }
// Texels of level `level` (w x w) of the host texture other than want: the texture is looked up (and uploaded if its pages changed) in this submission, and read after it
static int texture_not(id<MTLTexture> mt, unsigned level, unsigned w, uint32_t want) {
    if (!mt || level >= mt.mipmapLevelCount) return -1;
    id<MTLBuffer> b = [g_dev newBufferWithLength:(NSUInteger)w * w * 4 options:MTLResourceStorageModeShared];
    if (!b) abort();
    id<MTLCommandBuffer> c = q_cb(); id<MTLBlitCommandEncoder> e = [c blitCommandEncoder];
    [e copyFromTexture:mt sourceSlice:0 sourceLevel:level sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(w, w, 1) toBuffer:b destinationOffset:0
        destinationBytesPerRow:w * 4 destinationBytesPerImage:(NSUInteger)w * w * 4];
    [e endEncoding]; [c commit]; [c waitUntilCompleted];
    return words_not(b.contents, (uint64_t)w * w * 4, want);
}
static int host_not(const tex_t *t, unsigned level, unsigned w, uint32_t want) {
    id<MTLTexture> mt = tex_mtl_all(t);
    next_sub();
    if (!mt || mt.width != t->d.width) return -1;
    return texture_not(mt, level, w, want);
}
static void run(int gpu, pool_t *virt, pool_t *phys, uint8_t *pmem, pool_t *cpool, uint8_t *cmem, uint64_t VO, uint64_t P0, uint64_t P1) {
    const uint32_t A = 0xff112233, B = 0xff445566, C = 0xff778899;
    const char *how = gpu ? "GPU gather" : "CPU gather";
    char n[200];
    g_nvn_deswz_gpu = gpu;
    NVNtextureBuilder tb; NVNtexture tx; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D); h_nvnTextureBuilderSetWidth(&tb, 256); h_nvnTextureBuilderSetHeight(&tb, 256); h_nvnTextureBuilderSetLevels(&tb, 2);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8); h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)virt, VO);
    CHECK(h_nvnTextureInitialize(&tx, &tb), "sparse texture of two levels");
    const tex_t *t = (const tex_t *)&tx;
    uint64_t l1 = nvn_tex_level_offset(&t->d, 1), lend = (t->L.size + 0xFFF) & ~0xFFFull;
    CHECK(l1 == 0x40000 && lend - l1 <= 0x10000, "level 0 is 256 KB of pages, level 1 at most 64 KB");
    CHECK(tex_storage_dst(t), "a texture of a sparse pool uploaded whole takes GPU writes into its storage");

    // Level 1 mapped over memory the CPU wrote (A), level 0 not: the texture is bound from level 1. A copy of B into level 1 lands there, and in the memory behind it
    for (uint64_t o = 0; o < lend - l1; o += 4) *(uint32_t *)(pmem + P1 + o) = A;
    CHECK(map(virt, phys, VO + l1, P1, lend - l1), "level 1 mapped, level 0 not");
    for (unsigned i = 0; i < 128 * 128; i++) ((uint32_t *)(cmem + 0x10000))[i] = B;
    copy_in(cpool, &tx, 1, 128, cmem + 0x10000);
    next_sub();
    NvPkg *pk = tex_get(t->serial);
    snprintf(n, sizeof n, "%s: the texture is bound from level 1 (sparse_view)", how); CHECK([pk isKindOfClass:[NvPkg class]] && pk->vbase == 1, n);
    snprintf(n, sizeof n, "%s: the copy into level 1 reaches the physical memory mapped behind it", how); CHECK(words_not(pmem + P1, 128 * 128 * 4, B) == 0, n);
    snprintf(n, sizeof n, "%s: the copy lands in level 1 of the host texture, not past its view", how); CHECK(host_not(t, 1, 128, B) == 0, n);

    // Level 0 mapped (zeros): an upload, and a copy of C into level 0. The copy's command buffer is committed and not waited for; a CPU write behind level 1 (B, what the copy
    // stored there) then uploads the texture again, which reads both copies from the physical memory. (A mapping request over pages mapped before waits for the GPU: not that)
    CHECK(map(virt, phys, VO, P0, l1), "level 0 mapped");
    for (unsigned i = 0; i < 256 * 256; i++) ((uint32_t *)(cmem + 0x20000))[i] = C;
    copy_in(cpool, &tx, 0, 256, cmem + 0x20000);
    mtl_sub_commit(); mtl_sub_begin();
    uint64_t reups = g_pkg_reuploads, done = g_done, sent = g_fence;
    *(volatile uint32_t *)(pmem + P1) = B;
    printf("%s: copy into level 0 committed as fence %llu, %llu completed when the CPU wrote\n", how, (unsigned long long)sent, (unsigned long long)done);
    snprintf(n, sizeof n, "%s: the upload after the CPU write keeps the copy into level 0", how); CHECK(host_not(t, 0, 256, C) == 0, n);
    snprintf(n, sizeof n, "%s: the CPU write uploaded the texture again", how); CHECK(g_pkg_reuploads > reups, n);
    snprintf(n, sizeof n, "%s: and the copy into level 1", how); CHECK(host_not(t, 1, 128, B) == 0, n);
    pk = tex_get(t->serial);
    snprintf(n, sizeof n, "%s: the texture is bound from level 0", how); CHECK([pk isKindOfClass:[NvPkg class]] && pk->vbase == 0, n);
    snprintf(n, sizeof n, "%s: the copy into level 0 reaches the physical memory mapped behind it", how); CHECK(words_not(pmem + P0, 256 * 256 * 4, C) == 0, n);
    uint32_t got[4] = {0}; NVNtextureView v; h_nvnTextureViewSetDefaults(&v); h_nvnTextureViewSetLevels(&v, 0, 1); NVNcopyRegion r = {0, 0, 0, 2, 2, 1};
    h_nvnTextureReadTexels(&tx, &v, &r, got);
    snprintf(n, sizeof n, "%s: ReadTexels of level 0, from the storage, reads the copy", how); CHECK(got[0] == C && got[3] == C, n);
    h_nvnTextureFinalize(&tx);
}
// A texture over a physical pool nothing on the GPU writes into, uploaded: its gather reads the pool through a buffer the upload batch holds, and leaves the pool out of the
// residency set. Through the pool's own buffer (mtl_gpu_addr) every pool behind a gathered texture was wired for good: Resident Evil 4 had 148 pools and 777 MB wired by the forest (#2350)
static void gather_only(int gpu, pool_t *virt, pool_t *gphys, uint8_t *gmem, uint64_t VO, uint64_t P) {
    const uint32_t D = 0xff99aabb;
    const char *how = gpu ? "GPU gather" : "CPU gather";
    char n[200];
    g_nvn_deswz_gpu = gpu;
    NVNtextureBuilder tb; NVNtexture tx; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D); h_nvnTextureBuilderSetWidth(&tb, 128); h_nvnTextureBuilderSetHeight(&tb, 128); h_nvnTextureBuilderSetLevels(&tb, 1);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8); h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)virt, VO);
    CHECK(h_nvnTextureInitialize(&tx, &tb), "sparse texture of one level");
    const tex_t *t = (const tex_t *)&tx;
    for (uint64_t o = 0; o < 0x10000; o += 4) *(uint32_t *)(gmem + P + o) = D;
    snprintf(n, sizeof n, "%s: the texture mapped over a pool only read", how); CHECK(map(virt, gphys, VO, P, 0x10000), n);
    int res = g_pool_res_n;
    snprintf(n, sizeof n, "%s: the upload reads the pool", how); CHECK(host_not(t, 0, 128, D) == 0, n);
    snprintf(n, sizeof n, "%s: and leaves it out of the residency set (pools resident %d, before %d)", how, g_pool_res_n, res); CHECK(g_pool_res_n == res, n);
    h_nvnTextureFinalize(&tx);
}
// An ordinary writable image can start with texels in a sparse pool's mapped physical pages.
static void initial_sparse_image(pool_t *phys, uint8_t *mem) {
    const uint32_t color = 0xffc18249;
    const uint64_t offset = 0x20000, bytes = 0x10000;
    for (uint64_t i = 0; i < bytes; i += 4) *(uint32_t *)(mem + offset + i) = color;
    pool_t virt = {0};
    pool_builder_t pb = {.size = DM_GAME_APP_POOL + (1ull << 32), .flags = NVN_MEMORY_POOL_FLAGS_VIRTUAL | NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&virt, (NVNmemoryPoolBuilder *)&pb), "sparse image pool initialized");
    CHECK(map(&virt, phys, 0, offset, bytes), "initial image bytes mapped from the physical pool");
    NVNtextureBuilder tb; NVNtexture tx; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D); h_nvnTextureBuilderSetWidth(&tb, 128); h_nvnTextureBuilderSetHeight(&tb, 128);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8); h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_IMAGE);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, 0);
    CHECK(h_nvnTextureInitialize(&tx, &tb), "ordinary writable image initialized");
    const tex_t *t = (const tex_t *)&tx;
    CHECK(!tex_from_storage(t), "the image keeps GPU storage after the initial fill");
    CHECK(host_not(t, 0, 128, color) == 0, "the first read sees the mapped texels");
    h_nvnTextureFinalize(&tx);
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt);
}
// Check the sparse kernel's page lookup and short row segments against the
// CPU deswizzle with nonuniform bytes and an unmapped page between two mappings.
static void sparse_pattern(pool_t *virt, pool_t *phys, uint8_t *pmem) {
    enum { Width = 127, Height = 33, Pitch = 512 };
    const uint64_t vo = 0x600000, po = 0x120000;
    for (uint64_t i = 0; i < 0x2000; i++) pmem[po + i] = (uint8_t)(i ^ (i >> 6) ^ (i >> 12));
    CHECK(map(virt, phys, vo, po, 0x1000) && map(virt, phys, vo + 0x2000, po + 0x1000, 0x1000),
          "two physical pages mapped on either side of a hole");
    for (int order = 0; order < 2; order++) {
        tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .serial = nvn_new_serial(), .pool = virt,
                   .mem = virt->mem + vo + 16, .off = vo + 16, .has_layout = 1,
                   .d = {.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = Width,
                         .height = Height, .depth = 1, .levels = 1, .samples = 1, .gob_order = order}};
        nvn_tex_layout(&t.d, &t.L);
        uint8_t *storage = malloc(t.L.size), want[Pitch * Height];
        if (!storage) abort();
        nvn_sparse_copy(virt, storage, (uint64_t)(uintptr_t)t.mem, t.L.size);
        CHECK(!nvn_deswizzle(&t.d, 0, 0, storage, want, Pitch), "CPU reference deswizzles the sparse bytes");
        free(storage);
        uint64_t stamp;
        id<MTLTexture> mt = pkg_upload(&t, &stamp, nil, 0, nil, NULL, 0, NULL);
        next_sub();
        id<MTLBuffer> out = [g_dev newBufferWithLength:sizeof want options:MTLResourceStorageModeShared];
        id<MTLCommandBuffer> cb = q_cb();
        id<MTLBlitCommandEncoder> enc = [cb blitCommandEncoder];
        [enc copyFromTexture:mt sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0)
                 sourceSize:MTLSizeMake(Width, Height, 1) toBuffer:out destinationOffset:0
        destinationBytesPerRow:Pitch destinationBytesPerImage:sizeof want];
        [enc endEncoding]; [cb commit]; [cb waitUntilCompleted];
        int equal = cb.status == MTLCommandBufferStatusCompleted;
        for (int y = 0; y < Height && equal; y++)
            equal = !memcmp((uint8_t *)out.contents + y * Pitch, want + y * Pitch, Width * 4);
        CHECK(equal, order ? "Switch 2 sparse texels equal the CPU reference" : "Switch sparse texels equal the CPU reference");
        defer_obj_release(mt);
    }
}
// A buffer copy through a sparse virtual address must invalidate uploads from its physical pages, including textures reached through the page table.
static void buffer_alias(pool_t *virt, pool_t *phys, uint8_t *pmem, uint8_t *cmem) {
    const uint64_t vo = 0x500000, po = 0x100000, n = 0x10000;
    const uint32_t old = 0xff123456, copied = 0xffabcdef;
    dm_guest_write_prepare(pmem + po, n);
    for (uint64_t i = 0; i < n; i += 4) { *(uint32_t *)(pmem + po + i) = old; *(uint32_t *)(cmem + 0x40000 + i) = copied; }
    CHECK(map(virt, phys, vo, po, n), "buffer-copy destination mapped to physical pages");
    tex_t physical = {.magic = MAGIC('T', 'E', 'X', 0), .serial = nvn_new_serial(), .pool = phys, .mem = pmem + po, .off = po, .has_layout = 1};
    physical.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 128, .height = 128, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&physical.d, &physical.L);
    NVNtextureBuilder tb; NVNtexture tx; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D); h_nvnTextureBuilderSetWidth(&tb, 128); h_nvnTextureBuilderSetHeight(&tb, 128);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8); h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)virt, vo);
    CHECK(h_nvnTextureInitialize(&tx, &tb), "texture over the sparse destination initialized");
    mtl_tex_cpu_written(&physical);
    CHECK(host_not(&physical, 0, 128, old) == 0 && host_not((const tex_t *)&tx, 0, 128, old) == 0, "physical and sparse textures uploaded before the copy");
    mtl_sub_copy((uint64_t)(uintptr_t)(cmem + 0x40000), (uint64_t)(uintptr_t)(virt->mem + vo), n);
    next_sub();
    CHECK(words_not(pmem + po, n, copied) == 0, "buffer copy writes the physical pages");
    CHECK(host_not(&physical, 0, 128, copied) == 0, "completed sparse buffer copy invalidates the physical texture");
    CHECK(host_not((const tex_t *)&tx, 0, 128, copied) == 0, "completed sparse buffer copy invalidates the sparse texture");
    CHECK(tex_mtl_all(&physical) && tex_mtl_all((const tex_t *)&tx), "both destination textures accessed in the copy's submission");
    for (uint64_t i = 0; i < n; i += 4) *(uint32_t *)(cmem + 0x40000 + i) = old;
    struct { op_hdr c; uint64_t a[3]; op_hdr bc; p_blend_color col; op_hdr end; } ops = {
        .c = {OP_COPY_B2B, sizeof(op_hdr) + 24}, .a = {(uintptr_t)(cmem + 0x40000), (uintptr_t)(virt->mem + vo), n},
        .bc = {OP_BLEND_COLOR, sizeof(op_hdr) + sizeof(p_blend_color)}, .end = {OP_END, sizeof(op_hdr)}};
    mtl_exec((const uint8_t *)&ops);
    id<MTLTexture> direct = tex_mtl_all(&physical), mapped = tex_mtl_all((const tex_t *)&tx);
    uint64_t reups_after_copy = g_pkg_reuploads;
    next_sub();
    CHECK(texture_not(direct, 0, 128, old) == 0, "same-submission sparse copy invalidates the physical texture");
    CHECK(texture_not(mapped, 0, 128, old) == 0, "same-submission sparse copy invalidates the sparse texture");
    CHECK(host_not(&physical, 0, 128, old) == 0, "physical upload includes the preceding copy's completion stamp");
    CHECK(host_not((const tex_t *)&tx, 0, 128, old) == 0, "sparse upload includes the preceding copy's completion stamp");
    CHECK(g_pkg_reuploads == reups_after_copy, "copy completion does not double-stamp and re-upload textures already uploaded after b2b_flush");
    uint32_t sp_info[5] = {0};
    NvPkg *tx_pk = (NvPkg *)tex_get(((const tex_t *)&tx)->serial);
    CHECK(tx_pk && nvn_sparse_dirty_info(virt, (uint64_t)(uintptr_t)((const tex_t *)&tx)->mem, n, tx_pk->vgen, tx_pk->stamp, sp_info)
          && sp_info[0] == (n >> 12) && !sp_info[1] && !sp_info[2] && !sp_info[3] && !sp_info[4],
          "sparse dirty diagnostic reports clean mapped pages after upload");
    for (uint64_t i = 0; i < n; i += 4) *(uint32_t *)(cmem + 0x40000 + i) = copied;
    mtl_sub_copy((uintptr_t)(cmem + 0x40000), (uintptr_t)(virt->mem + vo), n);
    CHECK(map(virt, NULL, vo, 0, n), "destination unmapped before the copy completes");
    next_sub();
    CHECK(words_not(pmem + po, n, copied) == 0, "copy still writes the physical pages retained by its Metal buffer");
    CHECK(host_not(&physical, 0, 128, copied) == 0, "completion invalidates the physical destination after unmapping");
    mtl_tex_release(&physical); h_nvnTextureFinalize(&tx);
}
// A sparse texture mapped contiguously across two adjacent physical memory pools (PRAGMATA ser=45459, #3311):
// vpt_walk_locked coalesces the physical addresses into one cross-pool run. Both pools must be tracked as clean
// after upload (no spurious re-uploads when global dirty/sparse clocks move) and both must be write-protected.
static void adjacent_pools(pool_t *virt) {
    uint8_t *pair = NULL; posix_memalign((void **)&pair, 16384, 0x20000);
    const uint32_t c_init = 0xff224466, c_hi = 0xff88aa22;
    for (uint64_t i = 0; i < 0x20000; i += 4) *(uint32_t *)(pair + i) = c_init;
    pool_t pa = {0}, pb = {0};
    pool_builder_t b = {.mem = pair, .size = 0x10000, .flags = 0x24};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pa, (NVNmemoryPoolBuilder *)&b), "adjacent physical pool A");
    b = (pool_builder_t){.mem = pair + 0x10000, .size = 0x10000, .flags = 0x24};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pb, (NVNmemoryPoolBuilder *)&b), "adjacent physical pool B");
    const uint64_t vo = 0x600000, half = 0x8000, n = 0x10000;
    CHECK(map(virt, &pa, vo, 0x8000, half) && map(virt, &pb, vo + half, 0, half), "sparse texture mapped contiguously across pools A and B");
    NVNtextureBuilder tb; NVNtexture tx; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D); h_nvnTextureBuilderSetWidth(&tb, 128); h_nvnTextureBuilderSetHeight(&tb, 128);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8); h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)virt, vo);
    CHECK(h_nvnTextureInitialize(&tx, &tb), "cross-pool sparse texture initialized");
    id<MTLTexture> first = tex_mtl_all((const tex_t *)&tx);
    next_sub();
    CHECK(first && texture_not(first, 0, 128, c_init) == 0, "cross-pool sparse texture uploads initial texels");
    uint64_t reups0 = g_pkg_reuploads;
    // Advance both global dirty and sparse mapping clocks on an unrelated range so tex_mtl must walk the page table.
    nvn_dirty_touch();
    CHECK(map(virt, &pa, vo + 0x100000, 0, 0x1000), "unrelated sparse mapping advances global sparse gen");
    next_sub();
    id<MTLTexture> again = tex_mtl_all((const tex_t *)&tx);
    CHECK(again == first && g_pkg_reuploads == reups0, "clean cross-pool sparse texture does not spuriously re-upload");
    // CPU write in pool B (second half of the coalesced run) must fault and trigger a re-upload.
    for (uint64_t i = 0; i < half; i += 4) *(uint32_t *)(pair + 0x10000 + i) = c_hi;
    next_sub();
    id<MTLTexture> after_hi = tex_mtl_all((const tex_t *)&tx);
    next_sub();
    CHECK(g_pkg_reuploads == reups0 + 1 && after_hi && texture_not(after_hi, 0, 128, c_init) == 8192 && texture_not(after_hi, 0, 128, c_hi) == 8192,
          "CPU write to second adjacent physical pool invalidates and updates cross-pool sparse texture");
    // CPU write in pool A (first half of the coalesced run) must also fault and trigger a re-upload.
    for (uint64_t i = 0; i < half; i += 4) *(uint32_t *)(pair + 0x8000 + i) = c_hi;
    next_sub();
    id<MTLTexture> after_lo = tex_mtl_all((const tex_t *)&tx);
    next_sub();
    CHECK(g_pkg_reuploads == reups0 + 2 && after_lo && texture_not(after_lo, 0, 128, c_hi) == 0,
          "CPU write to first adjacent physical pool invalidates and updates cross-pool sparse texture");
    CHECK(map(virt, NULL, vo, 0, n) && map(virt, NULL, vo + 0x100000, 0, 0x1000), "unmap cross-pool sparse test mappings");
    h_nvnTextureFinalize(&tx);
    next_sub();
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pb); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pa);
    free(pair);
}
// One copy over four 4 KB textures of one host page, whose uploads are compared by their edge bytes (pkg_edges_clean). The GPU is held until all four are looked up, so memory still has
// the old bytes: a lookup that does not find the copy under the texture's own address finds them as uploaded and keeps the old picture
static void shared_page(pool_t *virt, pool_t *phys, uint8_t *pmem, uint8_t *cmem) {
    const uint64_t vo = 0x700000, po = 0x140000, n = 0x4000;
    CHECK(map(virt, phys, vo, po, n), "one host page of small textures mapped");
    int uniforms = 0;
    for (int k = 0; k < 8; k++) {
        int by_virt = k & 1, later = k & 2, tex_virt = k & 4;
        const uint32_t old = 0xff102030 + (uint32_t)k, copied = 0xff405060 + (uint32_t)k;   // colours of each round's own: its textures can take over the last round's uploads
        dm_guest_write_prepare(pmem + po, n);
        for (uint64_t i = 0; i < n; i += 4) { *(uint32_t *)(pmem + po + i) = old; *(uint32_t *)(cmem + 0x40000 + i) = copied; }
        tex_t t[4]; id<MTLTexture> mt[4]; int before = 0, first = 0, after = 0;
        for (int i = 0; i < 4; i++) {
            t[i] = (tex_t){.magic = MAGIC('T', 'E', 'X', 0), .serial = nvn_new_serial(), .has_layout = 1, .pool = tex_virt ? virt : phys, .off = (int64_t)((tex_virt ? vo : po) + (uint64_t)i * 0x1000)};
            t[i].mem = (tex_virt ? virt->mem : pmem) + t[i].off;
            t[i].d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 32, .height = 32, .depth = 1, .levels = 1, .samples = 1};
            nvn_tex_layout(&t[i].d, &t[i].L); mtl_tex_cpu_written(&t[i]);
            before |= host_not(&t[i], 0, 32, old);
        }
        id<MTLSharedEvent> gate = [g_dev newSharedEvent]; if (!gate) abort();
        rec_drain(); [g_q4 waitForEvent:gate value:1];
        struct { op_hdr c; uint64_t a[3]; op_hdr end; } ops = {.c = {OP_COPY_B2B, sizeof(op_hdr) + 24},
            .a = {(uintptr_t)(cmem + 0x40000), by_virt ? (uintptr_t)(virt->mem + vo) : (uintptr_t)(pmem + po), n}, .end = {OP_END, sizeof(op_hdr)}};
        mtl_exec((const uint8_t *)&ops);
        if (later) { mtl_sub_commit(); mtl_sub_begin(); }
        for (int i = 0; i < 4; i++) mt[i] = tex_mtl_all(&t[i]);
        uint64_t gpu; const uint8_t *cpu; uniforms += ubp_get((uintptr_t)(pmem + po), (uintptr_t)(pmem + po) + 256, &gpu, &cpu);
        gate.signaledValue = 1;
        next_sub();
        for (int i = 0; i < 4; i++) { first |= texture_not(mt[i], 0, 32, copied); after |= host_not(&t[i], 0, 32, copied); }
        char label[200]; snprintf(label, sizeof label, "four %s textures in one host page show a copy through the %s address, looked up in %s submission", tex_virt ? "virtual" : "ordinary",
                                  by_virt ? "virtual" : "ordinary", later ? "the next" : "its");
        CHECK(!before && !first && !after, label);
        for (int i = 0; i < 4; i++) mtl_tex_release(&t[i]);
    }
    CHECK(!uniforms, "no uniform copy is made from memory a copy through either address has yet to write");
    // A copy of 64 bytes, through either address: the rest of its 4 KB page is not written, and an index range kept for those bytes is not trusted again
    for (int by_virt = 0; by_virt < 2; by_virt++) {
        const uint64_t at = (uint64_t)by_virt * 0x1000 + 0x100;
        uint16_t *ix = (uint16_t *)(pmem + po + at), *from = (uint16_t *)(cmem + 0x40000);
        dm_guest_write_prepare(ix, 64);
        for (int i = 0; i < 32; i++) { ix[i] = (uint16_t)i; from[i] = (uint16_t)(100 + i); }
        p_draw_idx di = {.itype = 1, .count = 32, .instances = 1, .ibuf = (uintptr_t)ix};
        uint32_t mn = 0, mx = 0; int kept = ix_range(&di, &mn, &mx) && mx == 31;
        id<MTLSharedEvent> gate = [g_dev newSharedEvent]; if (!gate) abort();
        rec_drain(); [g_q4 waitForEvent:gate value:1];
        struct { op_hdr c; uint64_t a[3]; op_hdr end; } ops = {.c = {OP_COPY_B2B, sizeof(op_hdr) + 24},
            .a = {(uintptr_t)from, (by_virt ? (uintptr_t)(virt->mem + vo) : (uintptr_t)(pmem + po)) + at, 64}, .end = {OP_END, sizeof(op_hdr)}};
        mtl_exec((const uint8_t *)&ops);
        uint64_t gpu; const uint8_t *cpu; int beside = ubp_get((uintptr_t)ix + 0x700, (uintptr_t)ix + 0x800, &gpu, &cpu);
        mtl_sub_commit(); mtl_sub_begin();
        int held = ix_range(&di, &mn, &mx);
        gate.signaledValue = 1;
        next_sub();
        CHECK(ix[0] == 100 && beside, by_virt ? "a uniform beside a short copy through the virtual address is copied" : "a uniform beside a short copy through the ordinary address is copied");
        CHECK(kept && !held && (!ix_range(&di, &mn, &mx) || mn == 100), by_virt ? "a kept index range ends with a copy through the virtual address" : "a kept index range ends with a copy through the ordinary address");
    }
    CHECK(map(virt, NULL, vo, 0, n), "the page of small textures unmapped");
}
void crash_install(void);
int main(void) { @autoreleasepool {
    alarm(120); if (setvbuf(stdout, NULL, _IONBF, 0)) abort();
    crash_install();   // the CPU's write into protected physical memory goes through the page-fault hook, as in production
    mtl_init(); mtl_sub_begin();
    int gpu = g_nvn_deswz_gpu;
    CHECK(gpu, "the GPU deswizzle is available");
    CHECK(nvn_deswz_gpu_sparse_supported(), "the sparse GPU deswizzle is available");
    uint8_t *pmem = NULL, *cmem = NULL; posix_memalign((void **)&pmem, 16384, 2 << 20); memset(pmem, 0, 2 << 20);
    posix_memalign((void **)&cmem, 16384, 1 << 20); memset(cmem, 0, 1 << 20);
    pool_t phys = {0}, virt = {0}, cpool = {0}; pool_builder_t pb = {.mem = pmem, .size = 2 << 20, .flags = 0x24};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&phys, (NVNmemoryPoolBuilder *)&pb), "physical pool");
    uint8_t *gmem = NULL; posix_memalign((void **)&gmem, 16384, 1 << 20); memset(gmem, 0, 1 << 20);
    pool_t gphys = {0}; pb = (pool_builder_t){.mem = gmem, .size = 1 << 20, .flags = 0x24};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&gphys, (NVNmemoryPoolBuilder *)&pb), "physical pool only read");
    pb = (pool_builder_t){.mem = cmem, .size = 1 << 20, .flags = 0x24};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&cpool, (NVNmemoryPoolBuilder *)&pb), "command and source pool");
    pb = (pool_builder_t){.size = DM_GAME_APP_POOL + (1ull << 32), .flags = NVN_MEMORY_POOL_FLAGS_VIRTUAL};   // larger than the application pool: sparse from the start
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&virt, (NVNmemoryPoolBuilder *)&pb), "sparse virtual pool");
    // A mapping nowhere near the textures makes the pool sparse; level 1's 4 KB-aligned offsets inside 16 KB pages keep the textures read through the page table
    const uint64_t alias_size = 0x4000;
    CHECK(map(&virt, &phys, 0x10000000, 0x1F0000, alias_size), "a first mapping");
    CHECK(nvn_sparse_pool(&virt), "the pool reads through its page table");
    p_draw_idx index = {.count = 6, .itype = 1, .ibuf = (uint64_t)(uintptr_t)pmem + 0x1F0000 + alias_size};
    CHECK(index_cpu_view(&index) == pmem + 0x1F0000 + alias_size, "unaliased indices beside sparse backing keep their CPU view");
    CHECK(vbuf_unaligned(index.ibuf + 2, 12, 0, 1) && !g_blit, "an unaligned range beside sparse backing needs no GPU copy");
    index.ibuf -= alias_size;
    CHECK(!index_cpu_view(&index), "indices in the physical backing retain GPU compaction");
    CHECK(vbuf_unaligned(index.ibuf + 2, 12, 0, 1) && g_blit, "an unaligned range inside sparse backing keeps the ordered GPU copy");
    next_sub();
    uint64_t virtual_index = (uint64_t)(uintptr_t)virt.mem + 0x10000000;
    CHECK(nvn_sparse_backing_span(virtual_index + 4094, 4) == index.ibuf + 4094, "the backing span retains byte offsets across pages");
    CHECK(!nvn_sparse_backing_span(virtual_index + alias_size - 4, 8), "a span with an unmapped tail has no comparable backing");
    CHECK(geo_index_wait(virtual_index, 12), "geometry's first CPU read drains a potentially aliased buffer");
    drw_drained();
    CHECK(!geo_index_wait(virtual_index, 12), "a drain covers aliases until another guest buffer write");
    p_draw_idx sparse_indices = {.count = 6, .itype = 1, .ibuf = virtual_index};
    CHECK(!index_cpu_view(&sparse_indices) && index_cpu_view_(&sparse_indices, 1), "only restart checks reuse a drained alias");
    CHECK(geo_mesh_restart_free(&sparse_indices, UINT32_MAX), "a drained sparse triangle list with no marker can use mesh replay");
    *(uint16_t *)(pmem + 0x1F0000) = UINT16_MAX;
    CHECK(!geo_mesh_restart_free(&sparse_indices, UINT32_MAX), "a restart marker retains the assembly path at the index width");
    *(uint16_t *)(pmem + 0x1F0000) = 0;
    mtl_sub_copy((uint64_t)(uintptr_t)cmem, index.ibuf + alias_size, 12);
    CHECK(drw_valid() && !geo_index_wait(virtual_index, 12), "a later copy beside the mapped backing needs no drain");
    mtl_sub_copy((uint64_t)(uintptr_t)cmem, index.ibuf, 12);
    CHECK(geo_index_wait(virtual_index, 12), "a later write to physical backing requires another drain");
    CHECK(!index_cpu_view_(&sparse_indices, 1), "a later backing write requires GPU restart compaction");
    CHECK(!geo_mesh_restart_free(&sparse_indices, UINT32_MAX), "a pending write through the backing invalidates the marker check");
    next_sub();
    mtl_sub_counter(index.ibuf, NVN_COUNTER_TYPE_TIMESTAMP);
    drw_drained();
    CHECK(!index_cpu_view_(&sparse_indices, 1) && !geo_mesh_restart_free(&sparse_indices, UINT32_MAX),
          "a counter report to the backing is pending even when the GPU has drained");
    next_sub();
    const uint32_t word = 0;
    sparse_indices.prim = 4;
    S.restart = (p_prim_restart){1, UINT16_MAX};
    trst_run(&sparse_indices);
    const trst_ent *compacted = trst_find(&sparse_indices, UINT16_MAX);
    CHECK(compacted && compacted->args, "the sparse indices compact on the GPU");
    enc_close_blit();   // A draw closes the compaction encoder before these updates can defer.
    mtl_sub_update(&word, index.ibuf + alias_size, sizeof word);
    CHECK(g_nubd && !ubd_sbuf_addr_hit(virtual_index), "a deferred update beside the backing can stay deferred");
    CHECK(trst_find(&sparse_indices, UINT16_MAX) == compacted, "an unrelated write retains sparse compaction");
    mtl_sub_update(&word, index.ibuf, sizeof word);
    CHECK(ubd_sbuf_addr_hit(virtual_index), "a deferred update to the backing conflicts with virtual storage");
    CHECK(!trst_find(&sparse_indices, UINT16_MAX), "a deferred physical write invalidates the aliased GPU compaction");
    next_sub();
    CHECK(map(&virt, NULL, 0x10000000, 0, alias_size), "the test index backing is unmapped");
    CHECK(!index_cpu_view(&index), "previously mapped backing can still have GPU work in flight");
    // More than 256 disjoint sparse backing spans must grow dynamically without overflowing into the all-addresses fallback.
    {
        size_t many_sz = 320 * 2 * 0x4000;
        uint8_t *many_mem = NULL; posix_memalign((void **)&many_mem, 16384, many_sz); memset(many_mem, 0, many_sz);
        pool_t many_phys = {0}; pool_builder_t mpb = {.mem = many_mem, .size = many_sz, .flags = 0x24};
        CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&many_phys, (NVNmemoryPoolBuilder *)&mpb), "many-span physical pool");
        int mapped_ok = 1;
        for (int i = 0; i < 300; i++) mapped_ok &= map(&virt, &many_phys, 0x20000000ull + (uint64_t)i * 0x8000ull, (uint64_t)i * 0x8000ull, 0x4000);
        CHECK(mapped_ok, "300 disjoint sparse backing spans map cleanly");
        uint64_t aliased_lo = (uint64_t)(uintptr_t)many_mem + 299ull * 0x8000ull;
        uint64_t unaliased_lo = (uint64_t)(uintptr_t)many_mem + 299ull * 0x8000ull + 0x4000ull;
        CHECK(nvn_sparse_read_alias(aliased_lo, aliased_lo + 16), "aliased page beyond 256 spans is still tracked");
        CHECK(!nvn_sparse_read_alias(unaliased_lo, unaliased_lo + 16), "unaliased gap beyond 256 spans does not overflow into all-addresses fallback");
        for (int i = 0; i < 300; i++) map(&virt, NULL, 0x20000000ull + (uint64_t)i * 0x8000ull, 0, 0x4000);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&many_phys);
        free(many_mem);
    }
    // Sorted g_vp binary-search lookups across many virtual pools and removals, plus backing-aware tex_storage_overlap.
    {
        enum { NVP = 16 };
        pool_t vps[NVP];
        uint64_t vaddrs[NVP];
        memset(vps, 0, sizeof vps);
        pool_builder_t vpb = {.mem = NULL, .size = 0x10000, .flags = 0x208};
        int init_ok = 1;
        for (int i = 0; i < NVP; i++) {
            init_ok &= h_nvnMemoryPoolInitialize((NVNmemoryPool *)&vps[i], (NVNmemoryPoolBuilder *)&vpb);
            vaddrs[i] = (uint64_t)(uintptr_t)vps[i].mem;
        }
        CHECK(init_ok, "16 small virtual pools initialize");
        int sorted_ok = 1, found_ok = 1;
        os_unfair_lock_lock(&g_vp_mu);
        for (int i = 1; i < g_nvp; i++) if (g_vp[i - 1]->base + g_vp[i - 1]->len > g_vp[i]->base) sorted_ok = 0;
        os_unfair_lock_unlock(&g_vp_mu);
        for (int i = 0; i < NVP; i++) {
            if (!nvn_sparse_alias(vaddrs[i], vaddrs[i] + 64) || nvn_host_readable(vaddrs[i], 64)) found_ok = 0;
        }
        CHECK(sorted_ok, "g_vp stays sorted and disjoint after inserting 16 virtual pools");
        CHECK(found_ok, "binary-search nvn_sparse_alias and nvn_host_readable match all 16 virtual pools");
        // Finalize odd-indexed pools (front/middle/back in address order) and verify remaining entries stay sorted and accurate.
        for (int i = 1; i < NVP; i += 2) h_nvnMemoryPoolFinalize((NVNmemoryPool *)&vps[i]);
        sorted_ok = 1; found_ok = 1;
        os_unfair_lock_lock(&g_vp_mu);
        for (int i = 1; i < g_nvp; i++) if (g_vp[i - 1]->base + g_vp[i - 1]->len > g_vp[i]->base) sorted_ok = 0;
        os_unfair_lock_unlock(&g_vp_mu);
        for (int i = 0; i < NVP; i += 2) {
            if (!nvn_sparse_alias(vaddrs[i], vaddrs[i] + 64) || nvn_host_readable(vaddrs[i], 64)) found_ok = 0;
        }
        CHECK(sorted_ok && found_ok, "g_vp remains sorted and accurate after removing half the virtual pools");
        // tex_storage_overlap: checks exact physical-backing overlap for virtual pools (disjoint or unmapped ranges do not alias; shared physical pages do).
        tex_t tv0 = {0}, tv1 = {0}, tp_unrelated = {0}, tp_backed = {0};
        tv0.serial = 90001; tv0.mem = vps[0].mem; tv0.L.size = 0x10000;
        tv1.serial = 90002; tv1.mem = vps[2].mem; tv1.L.size = 0x10000;
        tp_unrelated.serial = 90003; tp_unrelated.mem = cmem; tp_unrelated.L.size = 0x10000;
        tp_backed.serial = 90004; tp_backed.mem = pmem + 0x1F0000; tp_backed.L.size = alias_size;
        CHECK(!tex_storage_overlap(&tv0, &tp_unrelated) && !tex_storage_overlap(&tp_unrelated, &tv0),
              "sparse texture does not alias an unrelated non-backing physical render target");
        CHECK(!tex_storage_overlap(&tv0, &tp_backed) && !tex_storage_overlap(&tp_backed, &tv0),
              "unmapped sparse texture does not alias a physical target mapped only into another pool");
        CHECK(!tex_storage_overlap(&tv0, &tv1), "two unmapped sparse textures do not alias");
        map(&vps[0], &phys, 0, 0x1F0000, alias_size);
        map(&vps[2], &phys, 0, 0x1E0000, alias_size);
        CHECK(tex_storage_overlap(&tv0, &tp_backed) && tex_storage_overlap(&tp_backed, &tv0),
              "mapped sparse texture aliases the physical target backing its pages");
        CHECK(!tex_storage_overlap(&tv0, &tv1),
              "two sparse textures mapped to disjoint physical ranges do not alias");
        map(&vps[2], &phys, 0, 0x1F0000, alias_size);
        CHECK(tex_storage_overlap(&tv0, &tv1),
              "two sparse textures sharing physical backing pages alias");
        map(&vps[0], NULL, 0, 0, alias_size);
        map(&vps[2], NULL, 0, 0, alias_size);
        CHECK(!tex_storage_overlap(&tv0, &tv1) && !tex_storage_overlap(&tv0, &tp_backed),
              "unmapping sparse ranges invalidates the overlap cache");
        for (int i = 0; i < NVP; i += 2) h_nvnMemoryPoolFinalize((NVNmemoryPool *)&vps[i]);
    }
    run(1, &virt, &phys, pmem, &cpool, cmem, 0x100000, 0x000000, 0x040000);
    gather_only(1, &virt, &gphys, gmem, 0x300000, 0x00000);
    dispatch_sync(res_commit_q(), ^{});
    CHECK(g_up_pblock && [g_res containsAllocation:g_up_pblock], "shared upload block stays resident after sparse upload retirement");
    run(0, &virt, &phys, pmem, &cpool, cmem, 0x200000, 0x080000, 0x0C0000);
    gather_only(0, &virt, &gphys, gmem, 0x400000, 0x10000);
    g_nvn_deswz_gpu = gpu;
    buffer_alias(&virt, &phys, pmem, cmem);
    adjacent_pools(&virt);
    shared_page(&virt, &phys, pmem, cmem);
    sparse_pattern(&virt, &phys, pmem);
    initial_sparse_image(&gphys, gmem);
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&cpool); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&phys);
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&gphys);
    mtl_sub_commit(); mtl_drain(); free(pmem); free(cmem); free(gmem);
    printf("sparse copies: %d checks, %d failed\n", checks, failed); return failed != 0;
} }
