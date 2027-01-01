// Large sparse textures as placement sparse textures (nvn_mtl.m sparse_make, sparse_sync, sparse_look) through the real NVN entry points: a tile the game maps holds what its physical pages hold, in
// level 0 and in the mip tail; nothing is uploaded or mapped without a request; an unmapped tile gives its heap tile back; a tile rewritten in place is uploaded again; more requests than the pool's
// log holds still end right; a GPU-written texture gets tiles and no uploads; a small sparse texture stays whole. Shared tiles: one physical page mapped at two places is one heap tile, a GPU
// write through one place shows at the other, a drawn tile keeps its content for the next place until the CPU writes its memory or its pool's Finalize gives it back, an undrawn one goes back with
// its last place and each new place reads the memory (the CPU's fill behind a GPU-written place, the GPU's write to the memory as a buffer), a tile cut by the level's edge shares nothing, and a
// new pool over the same memory never finds the old pool's tile.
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
#define CHECK(label, c) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)
static void finish(void) { CHECK("submission completes", mtl_wait(mtl_sub_commit(), 5000000000ull)); CHECK("GPU has no submission error", !mtl_last_commit_error()); }
int nvn_ft_tracked(uint64_t serial);
static id<MTLTexture> resolve(const NVNtexture *x) { mtl_sub_begin(); id<MTLTexture> m = tex_mtl((const tex_t *)x); finish(); return m; }
static pool_t g_phys, g_sparse;
static void map_at(uint64_t voff, uint64_t size, uint64_t poff, int mapped) {
    map_req r = {.phys = mapped ? (NVNmemoryPool *)&g_phys : NULL, .poff = (int64_t)poff, .voff = (int64_t)voff, .size = size};
    CHECK("mapping request", h_nvnMemoryPoolMapVirtual((NVNmemoryPool *)&g_sparse, 1, (const NVNmappingRequest *)&r));
}
// The texels of [x, y, w, h] of a level read back from the Metal texture equal the expected linear level
static int same(id<MTLTexture> m, unsigned level, unsigned x, unsigned y, unsigned w, unsigned h, const uint32_t *lin, unsigned stride) {
    id<MTLBuffer> rb = [g_dev newBufferWithLength:(size_t)w * h * 4 options:MTLResourceStorageModeShared];
    if (!rb) { fprintf(stderr, "readback buffer did not allocate\n"); return 0; }
    id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> ce = [cb blitCommandEncoder];
    [ce copyFromTexture:m sourceSlice:0 sourceLevel:level sourceOrigin:MTLOriginMake(x, y, 0) sourceSize:MTLSizeMake(w, h, 1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:w * 4 destinationBytesPerImage:(NSUInteger)w * h * 4];
    [ce endEncoding]; [cb commit]; [cb waitUntilCompleted];
    const uint32_t *got = rb.contents;
    for (unsigned r = 0; r < h; r++) if (memcmp(got + (size_t)r * w, lin + (size_t)(y + r) * stride + x, (size_t)w * 4)) return 0;
    return 1;
}
// The texels of [x, y, w, h] of level 0 equal w × h packed ones
static int same_tile(id<MTLTexture> m, unsigned x, unsigned y, unsigned w, unsigned h, const uint32_t *want) {
    uint32_t *full = calloc((size_t)(x + w) * (y + h), 4); if (!full) return 0;   // where same() reads them
    for (unsigned r = 0; r < h; r++) memcpy(full + (size_t)(y + r) * (x + w) + x, want + (size_t)r * w, (size_t)w * 4);
    int ok = same(m, 0, x, y, w, h, full, x + w); free(full); return ok;
}
// The texels of [x, y, w, h] of level 0 equal those at [lx, ly] of the expected level (a tile at another place)
static int same_at(id<MTLTexture> m, unsigned x, unsigned y, unsigned w, unsigned h, const uint32_t *lin, unsigned stride, unsigned lx, unsigned ly) {
    uint32_t *part = malloc((size_t)w * h * 4); if (!part) return 0;
    for (unsigned r = 0; r < h; r++) memcpy(part + (size_t)r * w, lin + (size_t)(ly + r) * stride + lx, (size_t)w * 4);
    int ok = same_tile(m, x, y, w, h, part); free(part); return ok;
}
static uint64_t kept_for(const uint8_t *lo, size_t n) {   // shared slots of [lo, lo+n) no place maps (their memory's content kept)
    uint64_t k = 0; pthread_mutex_lock(&g_sp_mu);
    for (size_t i = 0; i < g_sp_ntl; i++) if (g_sp_tl[i].p >= (uintptr_t)lo && g_sp_tl[i].p < (uintptr_t)lo + n && !g_sp_tl[i].rc) k++;
    pthread_mutex_unlock(&g_sp_mu); return k;
}
// Placement tiles use CPU snapshots too. A queued buffer copy must land before a first upload and immediately invalidate an existing tile, without waiting 60 frames.
static void buffer_upload(uint8_t *phys) {
    const uint64_t vo = 1ull << 30, po = 60u << 20, n = 0x10000;
    uint8_t *src = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0); if (src == MAP_FAILED) abort();
    mtl_pool_add(src, n);
    map_at(vo, n, po, 1); memset(phys + po, 0x11, n);
    NVNtextureBuilder tb; NVNtexture tx; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D); h_nvnTextureBuilderSetWidth(&tb, 4096); h_nvnTextureBuilderSetHeight(&tb, 4096);
    h_nvnTextureBuilderSetLevels(&tb, 13);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8); h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE);
    h_nvnTextureBuilderSetStorage(&tb, (const NVNmemoryPool *)&g_sparse, vo);
    CHECK("copy destination placement texture", h_nvnTextureInitialize(&tx, &tb));
    uint32_t want[128 * 128];
    for (unsigned run = 0; run < 2; run++) {
        uint32_t colour = run ? 0xffabcdef : 0xff123456;
        for (unsigned i = 0; i < 128 * 128; i++) { want[i] = colour; ((uint32_t *)src)[i] = colour; }
        struct { op_hdr c; uint64_t a[3]; op_hdr bc; p_blend_color col; op_hdr end; } ops = {
            .c = {OP_COPY_B2B, sizeof(op_hdr) + 24}, .a = {(uintptr_t)src, (uintptr_t)(g_sparse.mem + vo), n},
            .bc = {OP_BLEND_COLOR, sizeof(op_hdr) + sizeof(p_blend_color)}, .end = {OP_END, sizeof(op_hdr)}};
        mtl_sub_begin();
        if (run) { CHECK("placement texture accessed before its copy", tex_mtl((const tex_t *)&tx) != nil); map_at(vo + n, n, po + n, 1); }
        id<MTLSharedEvent> gate = [g_dev newSharedEvent]; [g_q4 waitForEvent:gate value:1];
        mtl_exec((const uint8_t *)&ops);
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 200000000), dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ gate.signaledValue = 1; });
        id<MTLTexture> m = tex_mtl((const tex_t *)&tx);
        CHECK("placement CPU upload waits for the buffer copy", gate.signaledValue == 1);
        finish();
        CHECK("large destination uses placement sparse tiles", m.isSparse);
        CHECK("placement tile immediately shows the copied texels", same_tile(m, 0, 0, 128, 128, want));
    }
    const tex_t *t = (const tex_t *)&tx;
    uint64_t tail = nvn_tex_level_offset(&t->d, 6), tail_n = t->L.layer_size - tail;
    map_at(vo + tail, tail_n, po + 2 * n, 1);
    dm_guest_write_prepare(phys + po + 2 * n, n); memset(phys + po + 2 * n, 0x22, n);
    (void)resolve(&tx);   // the tail has its own earlier content
    uint32_t tail_want[64 * 64];
    for (unsigned i = 0; i < n / 4; i++) ((uint32_t *)src)[i] = 0xff987654;
    for (unsigned i = 0; i < 64 * 64; i++) tail_want[i] = 0xff987654;
    struct { op_hdr c; uint64_t a[3]; op_hdr bc; p_blend_color col; op_hdr end; } ops = {
        .c = {OP_COPY_B2B, sizeof(op_hdr) + 24}, .a = {(uintptr_t)src, (uintptr_t)(g_sparse.mem + vo + tail), tail_n},
        .bc = {OP_BLEND_COLOR, sizeof(op_hdr) + sizeof(p_blend_color)}, .end = {OP_END, sizeof(op_hdr)}};
    mtl_sub_begin(); mtl_exec((const uint8_t *)&ops); finish();
    map_at(vo + 2 * n, n, po + 3 * n, 1);
    id<MTLTexture> m = resolve(&tx);
    CHECK("mapping another tile preserves the copied mip tail's dirty baseline", same(m, 6, 0, 0, 64, 64, tail_want, 64));
    h_nvnTextureFinalize(&tx); map_at(vo, 3 * n, 0, 0); map_at(vo + tail, tail_n, 0, 0); mtl_pool_del(src); mtl_drain(); munmap(src, n);
}
// Read back a 3D region [x,y,z, w,h,d] of a level from a 3D Metal texture and compare every byte with expected (or all zeros when want == NULL)
static int same_3d(id<MTLTexture> m, unsigned level, unsigned x, unsigned y, unsigned z, unsigned w, unsigned h, unsigned d, unsigned bw, unsigned bh, unsigned bpb, const void *want) {
    size_t row = (size_t)((w + bw - 1) / bw) * bpb, rows = (h + bh - 1) / bh, img = row * rows, bytes = img * d;
    id<MTLBuffer> rb = [g_dev newBufferWithLength:bytes options:MTLResourceStorageModeShared];
    if (!rb) { fprintf(stderr, "3D readback buffer did not allocate\n"); return 0; }
    id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> ce = [cb blitCommandEncoder];
    [ce copyFromTexture:m sourceSlice:0 sourceLevel:level sourceOrigin:MTLOriginMake(x, y, z) sourceSize:MTLSizeMake(w, h, d) toBuffer:rb destinationOffset:0 destinationBytesPerRow:row destinationBytesPerImage:img];
    [ce endEncoding]; [cb commit]; [cb waitUntilCompleted];
    const uint8_t *got = rb.contents;
    if (!want) { for (size_t i = 0; i < bytes; i++) if (got[i]) return 0; return 1; }
    return memcmp(got, want, bytes) == 0;
}
static uint64_t live_columns(void) {
    pthread_mutex_lock(&g_sp_mu);
    uint64_t n = g_sp16_live;
    pthread_mutex_unlock(&g_sp_mu);
    return n;
}
static void test_column_fence(void) {
    uint32_t retired = UINT32_MAX, other = UINT32_MAX;
    pthread_mutex_lock(&g_sp_mu);
    int allocated = sp16_slot(&retired);
    if (allocated) sp16_slot_free(retired);
    int got_other = allocated && sp16_slot(&other);
    int still_pending = 0;
    for (size_t i = 0; i < g_sp16_nlate; i++)
        if (g_sp16_late[i].slot == retired && g_sp16_late[i].fence > atomic_load(&g_done)) still_pending = 1;
    if (got_other) sp16_slot_free(other);
    pthread_mutex_unlock(&g_sp_mu);
    CHECK("a column is not reused before its retirement fence", got_other && retired != other && still_pending);
    mtl_sub_begin(); finish();
}
// 3D placement sparse textures (MTLSparsePageSize16, slab-column refcounting, sibling-quadrant zeroing, partial unmap zeroing, full unmap reclamation, in-place rewrite, and BC1/BC6H volumes)
static void test_sparse_3d(uint8_t *phys) {
    const uint64_t TILE = 0x10000;
    // 1. 256x256x256 RGBA8 (64 MB made whole): NVN tile 32x32x16, Metal 16 KB tile 64x64x1 (2x2 NVN tiles per Metal slab-column)
    const uint64_t vo0 = 4ull << 30;
    NVNtextureBuilder tb; NVNtexture tx3;
    h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_3D);
    h_nvnTextureBuilderSetWidth(&tb, 256); h_nvnTextureBuilderSetHeight(&tb, 256); h_nvnTextureBuilderSetDepth(&tb, 256);
    h_nvnTextureBuilderSetLevels(&tb, 1);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&g_sparse, vo0);
    CHECK("3D RGBA8 sparse texture", h_nvnTextureInitialize(&tx3, &tb));
    const tex_t *T3 = (const tex_t *)&tx3;
    id<MTLTexture> m3 = resolve(&tx3);
    CHECK("3D RGBA8 uses placement sparse", m3.isSparse);
    CHECK("3D RGBA8 page table is small", m3.allocatedSize < (16u << 20));
    CHECK("3D unmapped reads zero", same_3d(m3, 0, 0, 0, 16, 32, 32, 16, 1, 1, 4, NULL));
    // Build two distinct 32x32x16 RGBA8 NVN tiles by swizzling a 32x32x16 sparse descriptor
    uint32_t *linA = malloc(TILE), *linB = malloc(TILE), *linB2 = malloc(TILE);
    uint8_t *swzA = malloc(TILE), *swzB = malloc(TILE), *swzB2 = malloc(TILE);
    for (uint32_t i = 0; i < TILE / 4; i++) { linA[i] = (i + 1) * 2654435761u | 0xff000000u; linB[i] = (i + 777) * 2246822519u | 0xff000000u; linB2[i] = (i + 9999) * 3266489917u | 0xff000000u; }
    nvn_texdesc tile1 = { .target = 2, .format = NVN_FORMAT_RGBA8, .flags = NVN_TEXTURE_FLAGS_SPARSE, .width = 32, .height = 32, .depth = 16, .levels = 1 };
    CHECK("swizzle 3D tile A", !nvn_swizzle(&tile1, 0, 0, linA, 32 * 4, swzA));
    CHECK("swizzle 3D tile B", !nvn_swizzle(&tile1, 0, 0, linB, 32 * 4, swzB));
    CHECK("swizzle 3D tile B2", !nvn_swizzle(&tile1, 0, 0, linB2, 32 * 4, swzB2));
    uint64_t live3_0 = g_sp16_live;
    // Tile (tx=0, ty=0, tz=1) and sibling (tx=1, ty=0, tz=1) share Metal slab-column (mtx=0, mty=0, tz=1): plane = 8*8 = 64 tiles
    uint64_t idxA = 1 * 64 + 0, idxB = 1 * 64 + 1;
    dm_guest_write_prepare(phys + 40 * TILE, 2 * TILE);
    memcpy(phys + 40 * TILE, swzA, TILE); memcpy(phys + 41 * TILE, swzB, TILE);
    map_at(vo0 + idxA * TILE, TILE, 40 * TILE, 1);
    CHECK("3D same texture after map", resolve(&tx3) == m3);
    CHECK("3D mapping first tile allocates 1 slab-column", g_sp16_live == live3_0 + 1);
    CHECK("3D mapped tile A holds its texels", same_3d(m3, 0, 0, 0, 16, 32, 32, 16, 1, 1, 4, linA));
    CHECK("3D unmapped sibling quadrant B reads zero", same_3d(m3, 0, 32, 0, 16, 32, 32, 16, 1, 1, 4, NULL));
    CHECK("3D unmapped next slab reads zero", same_3d(m3, 0, 0, 0, 32, 32, 32, 16, 1, 1, 4, NULL));
    // Map sibling tile B into the same Metal slab-column
    map_at(vo0 + idxB * TILE, TILE, 41 * TILE, 1);
    (void)resolve(&tx3);
    CHECK("3D mapping sibling reuses the same slab-column", g_sp16_live == live3_0 + 1);
    CHECK("3D tile A intact after sibling map", same_3d(m3, 0, 0, 0, 16, 32, 32, 16, 1, 1, 4, linA));
    CHECK("3D sibling tile B holds its texels", same_3d(m3, 0, 32, 0, 16, 32, 32, 16, 1, 1, 4, linB));
    // Unmap tile A while sibling B stays mapped: quadrant A must be zeroed while B stays intact
    map_at(vo0 + idxA * TILE, TILE, 0, 0);
    (void)resolve(&tx3);
    CHECK("3D partial unmap keeps slab-column live", g_sp16_live == live3_0 + 1);
    CHECK("3D partially unmapped quadrant A reads zero", same_3d(m3, 0, 0, 0, 16, 32, 32, 16, 1, 1, 4, NULL));
    CHECK("3D remaining sibling B intact after partial unmap", same_3d(m3, 0, 32, 0, 16, 32, 32, 16, 1, 1, 4, linB));
    // Rewrite tile B in place while mapped
    dm_guest_write_prepare(phys + 41 * TILE, TILE); memcpy(phys + 41 * TILE, swzB2, TILE);
    atomic_fetch_add(&g_cur_frame, 60);
    (void)resolve(&tx3);
    CHECK("3D rewritten tile B updates on GPU", same_3d(m3, 0, 32, 0, 16, 32, 32, 16, 1, 1, 4, linB2));
    // Unmap sibling B: whole slab-column unmaps and returns its heap unit
    map_at(vo0 + idxB * TILE, TILE, 0, 0);
    (void)resolve(&tx3);
    CHECK("3D full unmap releases slab-column", g_sp16_live == live3_0);
    CHECK("3D fully unmapped tile B reads zero", same_3d(m3, 0, 32, 0, 16, 32, 32, 16, 1, 1, 4, NULL));
    h_nvnTextureFinalize(&tx3);
    free(linA); free(linB); free(linB2); free(swzA); free(swzB); free(swzB2);

    // 2. Metroid Prime 4 volume shapes: 1664x448x1344 BC1 (0x42, 588 MB whole) and BC6H_U (0x50, 1092 MB whole)
    static const struct { int fmt; uint32_t tw, th, td, bpb; uint64_t vo; } vols[2] = {
        {0x42, 128, 64, 16, 8,  5ull << 30},
        {0x50, 64,  64, 16, 16, 6ull << 30},
    };
    for (int v = 0; v < 2; v++) {
        uint8_t *lin = malloc(TILE), *swz = malloc(TILE);
        uint32_t tiles_x = 1664 / vols[v].tw, tiles_y = 448 / vols[v].th;
        uint64_t tidx = (uint64_t)(2 * tiles_y + 1) * tiles_x + 3;   // tx=3, ty=1, tz=2 (inside Metal tile mtx=1, mty=0, tz=2)
        @autoreleasepool {
            NVNtexture vx;
            h_nvnTextureBuilderSetDefaults(&tb);
            h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_3D);
            h_nvnTextureBuilderSetWidth(&tb, 1664); h_nvnTextureBuilderSetHeight(&tb, 448); h_nvnTextureBuilderSetDepth(&tb, 1344);
            h_nvnTextureBuilderSetLevels(&tb, 1);
            h_nvnTextureBuilderSetFormat(&tb, vols[v].fmt);
            h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE);
            h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&g_sparse, vols[v].vo);
            CHECK("3D BC volume initialize", h_nvnTextureInitialize(&vx, &tb));
            id<MTLTexture> mv = resolve(&vx);
            CHECK("3D BC volume uses placement sparse", mv.isSparse);
            CHECK("3D BC volume page table is small", mv.allocatedSize < (16u << 20));
            for (size_t i = 0; i < TILE; i++) lin[i] = (uint8_t)((i * 73 + 17 + v * 31) & 0xff);
            nvn_texdesc td1 = { .target = 2, .format = vols[v].fmt, .flags = NVN_TEXTURE_FLAGS_SPARSE, .width = vols[v].tw, .height = vols[v].th, .depth = vols[v].td, .levels = 1 };
            size_t pitch = (size_t)(vols[v].tw / 4) * vols[v].bpb;
            CHECK("swizzle 3D BC tile", !nvn_swizzle(&td1, 0, 0, lin, pitch, swz));
            dm_guest_write_prepare(phys + 44 * TILE, TILE); memcpy(phys + 44 * TILE, swz, TILE);
            map_at(vols[v].vo + tidx * TILE, TILE, 44 * TILE, 1);
            (void)resolve(&vx);
            CHECK("3D BC volume maps 1 slab-column", g_sp16_live == live3_0 + 1);
            CHECK("3D BC mapped tile holds exact blocks", same_3d(mv, 0, 3 * vols[v].tw, vols[v].th, 2 * vols[v].td, vols[v].tw, vols[v].th, vols[v].td, 4, 4, vols[v].bpb, lin));
            CHECK("3D BC unmapped sibling quadrant reads zero", same_3d(mv, 0, 2 * vols[v].tw, vols[v].th, 2 * vols[v].td, vols[v].tw, vols[v].th, vols[v].td, 4, 4, vols[v].bpb, NULL));
            if (v == 0) {   // unmap path
                map_at(vols[v].vo + tidx * TILE, TILE, 0, 0);
                (void)resolve(&vx);
                CHECK("3D BC unmap releases slab-column", g_sp16_live == live3_0);
            }
            h_nvnTextureFinalize(&vx);
        }
        if (v == 1) {   // Finalize path (deferred release drops NvPkg -> NvSparse dealloc once the next submission completes)
            mtl_sub_begin(); finish();
            defer_drain_wait();
            CHECK("3D BC Finalize releases slab-column", live_columns() == live3_0);
            map_at(vols[v].vo + tidx * TILE, TILE, 0, 0);
        }
        free(lin); free(swz);
    }
    (void)T3;
}
// Verify per-NvSparse physical-block index and WATCH_SPARSE dirty-page ring:
// unrelated sparse writes skip full scans, targeted rewrites hit only their tile (both shared contiguous and mip-tail/unshared),
// remapping removes old blocks and indexes new ones, and ring overflow falls back cleanly to a full scan.
static void test_sparse_dirty_index(uint8_t *phys) {
    const uint64_t TILE = 0x10000;
    const uint64_t voA = 7ull << 30, voB = (7ull << 30) + (256ull << 20);
    // Space tiles by 2 * TILE so each lives in disjoint 64 KiB physical-block buckets (>> 16)
    // even when mmap returns a 16 KiB-aligned phys that straddles 64 KiB boundaries.
    const uint64_t po0 = 46 * TILE, po1 = 48 * TILE, po2 = 50 * TILE, po3 = 52 * TILE, po_ovf = 54 * TILE;
    NVNtextureBuilder tb; NVNtexture txA, txB;
    h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D);
    h_nvnTextureBuilderSetWidth(&tb, 4096); h_nvnTextureBuilderSetHeight(&tb, 4096);
    h_nvnTextureBuilderSetLevels(&tb, 13);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE);
    h_nvnTextureBuilderSetStorage(&tb, (const NVNmemoryPool *)&g_sparse, voA);
    CHECK("dirty-index texture A", h_nvnTextureInitialize(&txA, &tb));
    h_nvnTextureBuilderSetLevels(&tb, 1);
    h_nvnTextureBuilderSetStorage(&tb, (const NVNmemoryPool *)&g_sparse, voB);
    CHECK("dirty-index texture B", h_nvnTextureInitialize(&txB, &tb));

    const tex_t *TA = (const tex_t *)&txA;
    uint64_t tail = nvn_tex_level_offset(&TA->d, 6), tail_n = TA->L.layer_size - tail;
    uint32_t *c1 = malloc(TILE), *c2 = malloc(TILE), *c3 = malloc(TILE), *c4 = malloc(TILE);
    for (unsigned i = 0; i < TILE / 4; i++) { c1[i] = 0xff112233u; c2[i] = 0xff445566u; c3[i] = 0xff778899u; c4[i] = 0xffaabbccu; }

    dm_guest_write_prepare(phys + po0, TILE); dm_guest_write_prepare(phys + po1, TILE);
    dm_guest_write_prepare(phys + po2, TILE); dm_guest_write_prepare(phys + po3, TILE);
    memcpy(phys + po0, c1, TILE); memcpy(phys + po1, c1, TILE); memcpy(phys + po2, c1, TILE); memcpy(phys + po3, c1, TILE);
    map_at(voA, TILE, po0, 1);
    map_at(voA + tail, tail_n, po1, 1);
    map_at(voB, TILE, po2, 1);
    id<MTLTexture> mA = resolve(&txA), mB = resolve(&txB);
    CHECK("dirty-index A/B are placement sparse", mA.isSparse && mB.isSparse);
    NvPkg *pkA = tex_get(TA->serial), *pkB = tex_get(((const tex_t *)&txB)->serial);
    NvSparse *psA = pkA->ps, *psB = pkB->ps;
    CHECK("dirty-index tracks mapped tiles", psA->pnode_n >= 2 && psB->pnode_n >= 1);

    // 1. Unrelated WATCH_SPARSE write (txB) must not trigger a full scan or upload on txA
    uint64_t cur0 = nvn_dirty_sparse_log_now(), stampA0 = psA->stamp, up0 = g_bp_up_bytes;
    dm_guest_write_prepare(phys + po2, TILE); memcpy(phys + po2, c2, TILE);
    CHECK("sparse dirty log advances on WATCH_SPARSE write", nvn_dirty_sparse_log_now() != cur0);
    uint64_t blkB[2] = {(uint64_t)(uintptr_t)(phys + po2) >> 16, (uint64_t)(uintptr_t)(phys + po2 + TILE - 1) >> 16};
    CHECK("unrelated block absent from A's index and present in B's",
          !sp_pidx_has_any(psA, blkB, 2) && sp_pidx_has_any(psB, &blkB[0], 1) && sp_pidx_has_any(psB, &blkB[1], 1));
    (void)resolve(&txA);
    CHECK("unrelated write skips full scan and upload on A", psA->stamp == stampA0 && g_bp_up_bytes == up0 && psA->sp_dlog_cur == nvn_dirty_sparse_log_now());
    (void)resolve(&txB);
    CHECK("targeted write updates B", same_tile(mB, 0, 0, 128, 128, c2));

    // 2. Targeted rewrite of A's shared contiguous tile and mip tail (neither triggers a full scan)
    dm_guest_write_prepare(phys + po0, TILE); memcpy(phys + po0, c2, TILE);
    (void)resolve(&txA);
    CHECK("shared tile rewrite uses targeted sync", psA->stamp == stampA0 && same_tile(mA, 0, 0, 128, 128, c2));
    dm_guest_write_prepare(phys + po1, TILE); memcpy(phys + po1, c3, TILE);
    (void)resolve(&txA);
    CHECK("tail tile rewrite uses targeted sync", psA->stamp == stampA0 && same(mA, 6, 0, 0, 64, 64, c3, 64));

    // 3. Remapping tile 0 from po0 to po3 updates the physical-block index
    map_at(voA, TILE, po3, 1);
    (void)resolve(&txA);
    uint64_t blk0[2] = {(uint64_t)(uintptr_t)(phys + po0) >> 16, (uint64_t)(uintptr_t)(phys + po0 + TILE - 1) >> 16};
    uint64_t blk3[2] = {(uint64_t)(uintptr_t)(phys + po3) >> 16, (uint64_t)(uintptr_t)(phys + po3 + TILE - 1) >> 16};
    CHECK("remap removes old block and indexes new block",
          !sp_pidx_has_any(psA, blk0, 2) && sp_pidx_has_any(psA, &blk3[0], 1) && sp_pidx_has_any(psA, &blk3[1], 1));
    dm_guest_write_prepare(phys + po3, TILE); memcpy(phys + po3, c3, TILE);
    (void)resolve(&txA);
    CHECK("write to remapped physical block updates tile", psA->stamp == stampA0 && same_tile(mA, 0, 0, 128, 128, c3));

    // 4. Ring overflow (> 512 WATCH_SPARSE page writes) falls back cleanly to full scan and still catches po3's write
    dm_guest_write_prepare(phys + po3, TILE); memcpy(phys + po3, c4, TILE);
    for (int i = 0; i < 600; i++) {
        nvn_dirty_protect_sparse(phys + po_ovf, 0x4000);
        dm_guest_write_prepare(phys + po_ovf, 0x4000);
        phys[po_ovf] = (uint8_t)i;
    }
    (void)resolve(&txA);
    CHECK("ring overflow falls back to full scan and updates tile", psA->stamp != stampA0 && psA->sp_dlog_cur == nvn_dirty_sparse_log_now() && same_tile(mA, 0, 0, 128, 128, c4));

    h_nvnTextureFinalize(&txA); h_nvnTextureFinalize(&txB);
    map_at(voA, TILE, 0, 0); map_at(voA + tail, tail_n, 0, 0); map_at(voB, TILE, 0, 0);
    free(c1); free(c2); free(c3); free(c4);
}
int main(void) { @autoreleasepool {
    mtl_init();
    enum { W = 4096, LEVELS = 13, TILE = 0x10000, TW = 128 };
    size_t plen = 64u << 20;
    uint8_t *phys = mmap(NULL, plen, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0); if (phys == MAP_FAILED) abort();
    pool_builder_t pb = {.mem = phys, .size = plen, .flags = 0x24};
    CHECK("physical pool", h_nvnMemoryPoolInitialize((NVNmemoryPool *)&g_phys, (const NVNmemoryPoolBuilder *)&pb));
    pb = (pool_builder_t){.size = DM_GAME_APP_POOL + (8ull << 30), .flags = NVN_MEMORY_POOL_FLAGS_VIRTUAL};
    CHECK("sparse pool", h_nvnMemoryPoolInitialize((NVNmemoryPool *)&g_sparse, (const NVNmemoryPoolBuilder *)&pb));
    buffer_upload(phys);
    test_column_fence();
    test_sparse_3d(phys);
    test_sparse_dirty_index(phys);
    NVNtextureBuilder tb; NVNtexture tx; h_nvnTextureBuilderSetDefaults(&tb); h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D); h_nvnTextureBuilderSetWidth(&tb, W); h_nvnTextureBuilderSetHeight(&tb, W);
    h_nvnTextureBuilderSetLevels(&tb, LEVELS); h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8); h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE); h_nvnTextureBuilderSetStorage(&tb, (const NVNmemoryPool *)&g_sparse, 0);
    CHECK("sparse texture", h_nvnTextureInitialize(&tx, &tb));
    const tex_t *T = (const tex_t *)&tx;
    uint32_t tw, th, td; int nt = nvn_tex_sparse_tiles(&T->d, &tw, &th, &td); CHECK("tiled levels", nt == 6 && tw == TW && th == TW);
    // What each level holds, and its block-linear storage
    uint32_t *lin[LEVELS]; uint8_t *store = malloc(T->L.size);
    for (unsigned l = 0; l < LEVELS; l++) { unsigned w = MAX((unsigned)W >> l, 1u); lin[l] = malloc((size_t)w * w * 4);
        for (size_t i = 0; i < (size_t)w * w; i++) lin[l][i] = (uint32_t)(i + 1 + (l << 24)) * 2654435761u;
        CHECK("swizzle", !nvn_swizzle(&T->d, l, 0, lin[l], (size_t)w * 4, store)); }
    uint64_t tail = nvn_tex_level_offset(&T->d, (unsigned)nt), tail_n = T->L.layer_size - tail;

    id<MTLTexture> m = resolve(&tx);
    CHECK("placement sparse", m.isSparse);
    CHECK("no upgrade will be needed for a view or a clear", (m.usage & MTLTextureUsagePixelFormatView) && (m.usage & MTLTextureUsageRenderTarget));
    CHECK("an upgrade keeps it", tex_upgrade(T, m, MTLTextureUsageShaderWrite, m.pixelFormat) == m);
    uint64_t live0 = g_sp_live;
    // Tiles (0, 0) and (2, 1) of level 0, and the tail, each from pages of its own
    uint64_t t1 = 32 + 2;
    memcpy(phys, store, TILE); memcpy(phys + 2 * TILE, store + t1 * TILE, TILE); memcpy(phys + 4 * TILE, store + tail, tail_n);
    map_at(0, TILE, 0, 1); map_at(t1 * TILE, TILE, 2 * TILE, 1); map_at(tail, tail_n, 4 * TILE, 1);
    CHECK("the same texture", resolve(&tx) == m);
    CHECK("three tiles mapped", g_sp_live == live0 + 3);
    CHECK("tile (0, 0) holds its pages", same(m, 0, 0, 0, TW, TW, lin[0], W));
    CHECK("tile (2, 1) holds its pages", same(m, 0, 2 * TW, TW, TW, TW, lin[0], W));
    for (unsigned l = nt; l < LEVELS; l++) { unsigned w = MAX((unsigned)W >> l, 1u); CHECK("a tail level holds its pages", same(m, l, 0, 0, w, w, lin[l], w)); }
    NvPkg *pk = tex_get(T->serial); NvSparse *ps = pk->ps; uint64_t seq = ps->seq;
    (void)resolve(&tx); CHECK("no request: nothing looked at", ps->seq == seq && g_sp_live == live0 + 3);
    // A mapping elsewhere in the pool leaves the texture's tiles alone
    map_at(T->L.size + (1u << 20), TILE, 8 * TILE, 1); (void)resolve(&tx); CHECK("a request past the texture", g_sp_live == live0 + 3 && ps->seq != seq);
    // Unmapped
    map_at(0, TILE, 0, 0); (void)resolve(&tx); CHECK("an unmapped tile gives its heap tile back", !ps->slot[0] && g_sp_live == live0 + 2 && !kept_for(phys, plen));
    // That memory at two other places: one heap tile
    map_at(1 * TILE, TILE, 0, 1); map_at(3 * TILE, TILE, 0, 1); (void)resolve(&tx);
    CHECK("one heap tile for one physical page", ps->slot[1] && ps->slot[1] == ps->slot[3] && g_sp_live == live0 + 3);
    CHECK("tile (1, 0) holds that page", same_at(m, TW, 0, TW, TW, lin[0], W, 0, 0));
    CHECK("tile (3, 0) holds that page", same_at(m, 3 * TW, 0, TW, TW, lin[0], W, 0, 0));
    {   // The GPU draws through one place: it shows at the other, and the slot holds what the memory does not
        uint32_t *wp = malloc((size_t)TW * TW * 4); for (size_t i = 0; i < (size_t)TW * TW; i++) wp[i] = 0xFF0000FFu;
        CHECK("not drawn yet", !sp_tl_of(ps->slot[1] - 1)->drawn);
        p_clear_tex pc = {.tex = T, .r = {TW, 0, 0, TW, TW, 1}, .mask = 0xF, .c.f = {1, 0, 0, 1}}; mtl_sub_begin(); clear_tex(&pc); finish();
        CHECK("a clear marks it drawn", sp_tl_of(ps->slot[1] - 1)->drawn);
        CHECK("a GPU write through tile (1, 0) shows in tile (3, 0)", same_tile(m, 3 * TW, 0, TW, TW, wp));
        map_at(1 * TILE, TILE, 0, 0); map_at(3 * TILE, TILE, 0, 0); (void)resolve(&tx);
        CHECK("a drawn tile is kept with no place", kept_for(phys, plen) == 1 && g_sp_live == live0 + 3);
        uint64_t nb0 = g_bp_up_bytes;
        map_at(6 * TILE, TILE, 0, 1); (void)resolve(&tx);
        CHECK("the GPU's content is there at a new place, nothing uploaded", ps->slot[6] && same_tile(m, 6 * TW, 0, TW, TW, wp) && g_bp_up_bytes == nb0);
        map_at(6 * TILE, TILE, 0, 0); (void)resolve(&tx);
        dm_guest_write_prepare(phys, TILE); memcpy(phys, store, TILE);   // the CPU writes that memory
        map_at(7 * TILE, TILE, 0, 1); (void)resolve(&tx);
        CHECK("the CPU's later write wins at a new place", same_at(m, 7 * TW, 0, TW, TW, lin[0], W, 0, 0));
        map_at(7 * TILE, TILE, 0, 0); (void)resolve(&tx);
        free(wp);
    }
    // Rewritten in place while mapped: uploaded again at the next look a second on
    uint64_t w0 = nvn_dirty_sparse_writes();
    uint32_t *fresh = malloc((size_t)W * W * 4); memcpy(fresh, lin[0], (size_t)W * W * 4);
    for (unsigned y = TW; y < 2 * TW; y++) for (unsigned x = 2 * TW; x < 3 * TW; x++) fresh[(size_t)y * W + x] = x ^ (y << 12);
    nvn_texdesc one = T->d; uint8_t *st2 = malloc(T->L.size); CHECK("swizzle", !nvn_swizzle(&one, 0, 0, fresh, (size_t)W * 4, st2));
    dm_guest_write_prepare(phys + 2 * TILE, TILE); memcpy(phys + 2 * TILE, st2 + t1 * TILE, TILE);   // as a host write; a game's write faults into the same path
    CHECK("the write shows", nvn_dirty_sparse_writes() != w0);
    atomic_fetch_add(&g_cur_frame, 60); (void)resolve(&tx);
    CHECK("the rewritten tile is uploaded again", same(m, 0, 2 * TW, TW, TW, TW, fresh, W));
    // More requests than the log holds: the texture is looked at whole
    for (int i = 0; i < VLOG_N + 8; i++) map_at(5 * TILE, TILE, 16 * TILE, i & 1);   // ends mapped when VLOG_N + 8 is odd, unmapped when even
    dm_guest_write_prepare(phys + 16 * TILE, TILE); memcpy(phys + 16 * TILE, store + 5 * TILE, TILE); map_at(5 * TILE, TILE, 16 * TILE, 1);
    (void)resolve(&tx); CHECK("after an overflow the tile is mapped", ps->slot[5]);
    CHECK("and holds its pages", same(m, 0, 5 * TW, 0, TW, TW, lin[0], W));
    // GPU-written: tiles and no uploads
    NVNtexture gx; h_nvnTextureBuilderSetLevels(&tb, 1); h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE | NVN_TEXTURE_FLAGS_COMPRESSIBLE); h_nvnTextureBuilderSetStorage(&tb, (const NVNmemoryPool *)&g_sparse, 1ull << 30);
    CHECK("GPU-written sparse texture", h_nvnTextureInitialize(&gx, &tb));
    CHECK("a virtual pool's addresses are not on the flush list, where they would read as written at once", !nvn_ft_tracked(((const tex_t *)&gx)->serial));
    id<MTLTexture> g = resolve(&gx);
    CHECK("placement sparse too", g.isSparse);
    uint64_t live1 = g_sp_live, nblit = g_bp_up_bytes;
    map_at((1ull << 30) + 3 * TILE, TILE, 20 * TILE, 1); (void)resolve(&gx);
    CHECK("its tile is mapped", g_sp_live == live1 + 1);
    CHECK("nothing uploaded", g_bp_up_bytes == nblit);
    map_at((1ull << 30) + 3 * TILE, TILE, 20 * TILE, 0); (void)resolve(&gx);
    NvSparse *gs = objc_getAssociatedObject(g, &g_sp_key);
    CHECK("and unmapped, not drawn: its heap tile goes back", gs && !gs->slot[3] && g_sp_live == live1);
    // The CPU filled a page; a GPU-written place of it is looked at first, then a packaged one, which reads the memory
    dm_guest_write_prepare(phys + 24 * TILE, TILE); memcpy(phys + 24 * TILE, store, TILE);
    map_at((1ull << 30) + 5 * TILE, TILE, 24 * TILE, 1); (void)resolve(&gx);
    map_at(8 * TILE, TILE, 24 * TILE, 1); (void)resolve(&tx);
    CHECK("one heap tile across the two", ps->slot[8] && ps->slot[8] == gs->slot[5]);
    CHECK("a packaged place behind a GPU-written one reads the CPU's fill", same_at(m, 8 * TW, 0, TW, TW, lin[0], W, 0, 0));
    // The GPU writes a page as a buffer, which no fault shows: a new place reads it, and so does the place already there, as they are one heap tile
    dm_guest_write_prepare(phys + 28 * TILE, TILE); memcpy(phys + 28 * TILE, store, TILE);
    map_at(9 * TILE, TILE, 28 * TILE, 1); (void)resolve(&tx);
    {   void *bu = NULL; uint64_t off = 0; CHECK("the pool's buffer", mtl_addr((uint64_t)(uintptr_t)(phys + 28 * TILE), TILE, &bu, &off));
        id<MTLBuffer> dst = (__bridge id<MTLBuffer>)bu, src = [g_dev newBufferWithBytes:store + TILE length:TILE options:MTLResourceStorageModeShared];
        id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> ce = [cb blitCommandEncoder]; [ce copyFromBuffer:src sourceOffset:0 toBuffer:dst destinationOffset:off size:TILE]; [ce endEncoding]; [cb commit]; [cb waitUntilCompleted]; }
    map_at(10 * TILE, TILE, 28 * TILE, 1); (void)resolve(&tx);
    CHECK("a new place reads what the GPU wrote to the memory", same_at(m, 10 * TW, 0, TW, TW, lin[0], W, TW, 0));
    CHECK("and the place already there", same_at(m, 9 * TW, 0, TW, TW, lin[0], W, TW, 0));
    // A tile cut by the level's edge (4032 wide: tile 31 holds 64 texels) is uploaded only in part, so it shares nothing: the whole tile of the same page gets all of it
    NVNtexture ex; h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE); h_nvnTextureBuilderSetWidth(&tb, W - TW / 2); h_nvnTextureBuilderSetHeight(&tb, 2 * W); h_nvnTextureBuilderSetStorage(&tb, (const NVNmemoryPool *)&g_sparse, 3ull << 30);
    CHECK("a texture of cut tiles", h_nvnTextureInitialize(&ex, &tb));
    const tex_t *EX = (const tex_t *)&ex; id<MTLTexture> em = resolve(&ex); CHECK("placement sparse too", em.isSparse);
    {   size_t ew = W - TW / 2, eh = 2 * W; uint32_t *el = malloc(ew * eh * 4); uint8_t *es = malloc(EX->L.size);
        for (size_t i = 0; i < ew * eh; i++) el[i] = (uint32_t)(i + 7) * 2654435761u;
        CHECK("swizzle", !nvn_swizzle(&EX->d, 0, 0, el, ew * 4, es));
        dm_guest_write_prepare(phys + 12 * TILE, TILE); memcpy(phys + 12 * TILE, es, TILE);
        uint64_t E = 3ull << 30;
        map_at(E + 31 * TILE, TILE, 12 * TILE, 1); (void)resolve(&ex);
        map_at(E, TILE, 12 * TILE, 1); (void)resolve(&ex);
        NvPkg *epk = tex_get(EX->serial); NvSparse *eps = epk->ps;
        CHECK("the cut tile has a slot of its own", eps->slot[31] && eps->slot[0] && eps->slot[31] != eps->slot[0]);
        CHECK("the whole tile holds all of the page", same(em, 0, 0, 0, TW, TW, el, (unsigned)ew));
        free(el); free(es); }
    // Small packaged: the whole upload, as before (keeps sparse_view's level clamp)
    NVNtexture sx; h_nvnTextureBuilderSetWidth(&tb, 512); h_nvnTextureBuilderSetHeight(&tb, 512); h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE); h_nvnTextureBuilderSetStorage(&tb, (const NVNmemoryPool *)&g_sparse, 2ull << 30);
    CHECK("small sparse texture", h_nvnTextureInitialize(&sx, &tb));
    CHECK("stays whole", !resolve(&sx).isSparse);
    // Small GPU-written sparse texture (staging work texture < 64 MB, e.g., 512x512 SPARSE | COMPRESSIBLE):
    // must still use placement sparse so GPU writes travel with its physical pages when remapped into a large sparse texture.
    {   const uint64_t sv = (2ull << 30) + (16ull << 20), po = 36 * TILE;
        uint32_t *wp = malloc((size_t)TW * TW * 4); for (size_t i = 0; i < (size_t)TW * TW; i++) wp[i] = 0xFF996633u;
        NVNtexture sgx; h_nvnTextureBuilderSetWidth(&tb, 512); h_nvnTextureBuilderSetHeight(&tb, 512); h_nvnTextureBuilderSetLevels(&tb, 1);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE | NVN_TEXTURE_FLAGS_COMPRESSIBLE);
        h_nvnTextureBuilderSetStorage(&tb, (const NVNmemoryPool *)&g_sparse, sv);
        CHECK("small GPU-written sparse staging texture", h_nvnTextureInitialize(&sgx, &tb));
        map_at(sv, TILE, po, 1);
        id<MTLTexture> sm = resolve(&sgx);
        CHECK("small GPU-written sparse texture uses placement sparse", sm.isSparse);
        p_clear_tex pc = {.tex = (const tex_t *)&sgx, .r = {0, 0, 0, TW, TW, 1}, .mask = 0xF, .c.f = {0x33 / 255.0f, 0x66 / 255.0f, 0x99 / 255.0f, 1.0f}};
        mtl_sub_begin(); clear_tex(&pc); finish();
        map_at(sv, TILE, 0, 0);
        h_nvnTextureFinalize(&sgx);
        mtl_sub_begin(); finish(); defer_drain_wait();
        map_at((1ull << 30) + 4 * TILE, TILE, po, 1);
        (void)resolve(&gx);
        CHECK("large sparse texture reads pixels written into small staging sparse texture", same_tile(g, 4 * TW, 0, TW, TW, wp));
        map_at((1ull << 30) + 4 * TILE, TILE, 0, 0); (void)resolve(&gx);
        // Same via an sRGB view over a placement sparse texture: drawing through the view marks the parent's shared tile drawn.
        const uint64_t sv2 = sv + (16ull << 20), po2 = 37 * TILE;
        NVNtexture base_tx, srgb_tx;
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8); h_nvnTextureBuilderSetStorage(&tb, (const NVNmemoryPool *)&g_sparse, sv2);
        CHECK("base sparse texture for sRGB view", h_nvnTextureInitialize(&base_tx, &tb));
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8_SRGB);
        CHECK("sRGB twin over sparse texture", h_nvnTextureInitialize(&srgb_tx, &tb));
        map_at(sv2, TILE, po2, 1);
        id<MTLTexture> bm = resolve(&base_tx), vm = resolve(&srgb_tx);
        CHECK("sRGB twin is a view of the placement sparse texture", bm.isSparse && vm.parentTexture == bm);
        p_clear_tex pc2 = {.tex = (const tex_t *)&srgb_tx, .r = {0, 0, 0, TW, TW, 1}, .mask = 0xF, .c.f = {1.0f, 0.0f, 0.0f, 1.0f}};
        for (size_t i = 0; i < (size_t)TW * TW; i++) wp[i] = 0xFF0000FFu;
        mtl_sub_begin(); clear_tex(&pc2); finish();
        map_at(sv2, TILE, 0, 0);
        h_nvnTextureFinalize(&srgb_tx); h_nvnTextureFinalize(&base_tx);
        mtl_sub_begin(); finish(); defer_drain_wait();
        map_at((1ull << 30) + 6 * TILE, TILE, po2, 1);
        (void)resolve(&gx);
        CHECK("large sparse texture reads pixels written through sRGB view of placement sparse texture", same_tile(g, 6 * TW, 0, TW, TW, wp));
        map_at((1ull << 30) + 6 * TILE, TILE, 0, 0); (void)resolve(&gx);
        free(wp);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    }
    // The physical pool's Finalize gives back the heap tiles kept for its memory
    uint64_t kept = kept_for(phys, plen), live2 = g_sp_live;
    CHECK("tiles kept for the pool's memory", kept >= 1);
    // ... and a new pool over the same memory never finds a tile of the old one, even one a texture not looked at since still holds
    dm_guest_write_prepare(phys + 32 * TILE, TILE); memcpy(phys + 32 * TILE, store, TILE);
    map_at((3ull << 30) + 2 * TILE, TILE, 32 * TILE, 1); (void)resolve(&ex);
    map_at((3ull << 30) + 2 * TILE, TILE, 32 * TILE, 0);   // unmapped, and that texture is not looked at again
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&g_phys);
    CHECK("its Finalize gives them back", !kept_for(phys, plen) && g_sp_live == live2 + 1 - kept);
    memcpy(phys + 32 * TILE, store + TILE, TILE);   // the game fills the memory, then makes a pool of it
    pool_builder_t again = {.mem = phys, .size = plen, .flags = 0x24};
    CHECK("the pool again", h_nvnMemoryPoolInitialize((NVNmemoryPool *)&g_phys, (const NVNmemoryPoolBuilder *)&again));
    map_at(11 * TILE, TILE, 32 * TILE, 1); (void)resolve(&tx);
    CHECK("the new pool's content, not the old one's", same_at(m, 11 * TW, 0, TW, TW, lin[0], W, TW, 0));
    printf("t_sparse_tiles: %d checks, %d failed\n", checks, failed); return failed != 0;
}}
