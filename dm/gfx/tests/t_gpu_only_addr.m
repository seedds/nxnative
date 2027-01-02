// The raw pool table (gmem_map) and storage the CPU cannot reach: a block-linear texture there keeps its content in a Metal texture of its own, so its address
// (nvnTextureGetTextureAddress) and a virtual pool's mapping over a physical pool put nothing into the table, and nothing wires that pool for the table's sake. A buffer, the pool's own
// address (before or after the mapping), a linear or buffer texture's address, and a texture address in CPU-visible storage still put the pool in. Pools of 256 MB or more wire in chunks
// (BIG_MIN) so a small binding in a 305 MB GPU-only physical pool does not wire all of it (docs/reference/memory.md).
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
static int pool_resident(uint64_t a) { os_unfair_lock_lock(&g_mu); int i = pool_find(a, 1), r = i >= 0 && g_pools[i].res; os_unfair_lock_unlock(&g_mu); return r; }
static int in_table(uint64_t b) {
    id<MTLBuffer> t = gmem_map(); const uint8_t *e = (const uint8_t *)t.contents;
    for (int k = 1; k < DMSH_GMEM_MAP_ENTRIES; k++) { uint64_t r[2]; memcpy(r, e + (size_t)k * DMSH_GMEM_MAP_ENTRY, sizeof r); if (r[0] <= b && b < r[1]) return 1; }
    return 0;
}
enum { LEN = 4u << 20, PHYS = 0x18c, VIRT_GPU = 0x2a1, CPU_POOL = 0x24, CPU_NONE = 0xa1 };
static uint8_t *pages(size_t sz) { uint8_t *m = mmap(NULL, sz, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0); if (m == MAP_FAILED) abort(); return m; }
static void pool_init_sz(pool_t *p, uint8_t *mem, size_t sz, uint32_t flags) { pool_builder_t pb = {.mem = mem, .size = sz, .flags = flags}; if (!h_nvnMemoryPoolInitialize((NVNmemoryPool *)p, (const NVNmemoryPoolBuilder *)&pb)) abort(); }
static void pool_init(pool_t *p, uint8_t *mem, uint32_t flags) { pool_init_sz(p, mem, LEN, flags); }
static void map_whole(pool_t *v, pool_t *phys) { map_req m = {.phys = (NVNmemoryPool *)phys, .size = LEN}; if (!h_nvnMemoryPoolMapVirtual((NVNmemoryPool *)v, 1, (const NVNmappingRequest *)&m)) abort(); }
static uint64_t tex_addr_target(pool_t *pool, int64_t off, int target, uint32_t tflags) {
    tex_t t; memset(&t, 0, sizeof t); t.magic = MAGIC('T', 'E', 'X', 0); t.pool = pool; t.off = off; t.mem = pool->mem + off;
    t.d.target = target; t.d.width = t.d.height = 256; t.d.flags = tflags; t.L.size = 256 * 256 * 4;
    return (uint64_t)h_nvnTextureGetTextureAddress((const NVNtexture *)&t);
}
static uint64_t tex_addr(pool_t *pool, int64_t off, uint32_t tflags) { return tex_addr_target(pool, off, NVN_TEXTURE_TARGET_2D, tflags); }
int main(void) { @autoreleasepool {
    mtl_init();
    {   // render targets in a GPU-only virtual pool over a physical pool, as Ocarina of Time keeps them
        uint8_t *m = pages(LEN); pool_t phys, virt; pool_init(&phys, m, PHYS); pool_init(&virt, NULL, VIRT_GPU); map_whole(&virt, &phys);
        CHECK("the virtual pool aliases the physical pool's pages", virt.mem == m);
        uint64_t a = tex_addr(&virt, 65536, 0);
        CHECK("the texture address is pool address + offset", a == (uint64_t)(uintptr_t)m + 65536);
        CHECK("neither the mapping nor a block-linear target's address puts the physical pool in the raw pool table", !in_table((uint64_t)(uintptr_t)m + 65536));
        CHECK("so nothing makes it resident", !pool_resident((uint64_t)(uintptr_t)m));
        tex_addr(&virt, 131072, NVN_TEXTURE_FLAGS_LINEAR);
        CHECK("a linear texture's address does: its bytes are its content", in_table((uint64_t)(uintptr_t)m + 65536) && pool_resident((uint64_t)(uintptr_t)m));
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&phys);
    }
    {   // a buffer texture in a GPU-only virtual pool reads guest buffer bytes, so its address admits the pool
        uint8_t *m = pages(LEN); pool_t phys, virt; pool_init(&phys, m, PHYS); pool_init(&virt, NULL, VIRT_GPU); map_whole(&virt, &phys);
        tex_addr_target(&virt, 65536, NVN_TEXTURE_TARGET_BUFFER, 0);
        CHECK("a buffer texture's address puts the physical pool in the raw pool table", in_table((uint64_t)(uintptr_t)m + 65536) && pool_resident((uint64_t)(uintptr_t)m));
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&phys);
    }
    {   // a buffer in the GPU-only virtual pool
        uint8_t *m = pages(LEN); pool_t phys, virt; pool_init(&phys, m, PHYS); pool_init(&virt, NULL, VIRT_GPU); map_whole(&virt, &phys);
        CHECK("mapped alone, the pool stays out", !in_table((uint64_t)(uintptr_t)m + 4096));
        buf_builder_t bb = {.pool = &virt, .off = 8192, .size = 4096}; NVNbuffer buf;
        CHECK("a buffer initializes in it", h_nvnBufferInitialize(&buf, (const NVNbufferBuilder *)&bb));
        CHECK("a buffer puts the pool in the table", in_table((uint64_t)(uintptr_t)m + 4096) && pool_resident((uint64_t)(uintptr_t)m));
        h_nvnBufferFinalize(&buf); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&phys);
    }
    {   // the virtual pool's own address asked before its first mapping: main makes such a pool sparse (vmode 2), remapping physical pages into the reserved range
        uint8_t *m = pages(LEN); pool_t phys, virt; pool_init(&phys, m, PHYS); pool_init(&virt, NULL, VIRT_GPU);
        uint64_t va = h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&virt);
        map_whole(&virt, &phys);
        CHECK("an address given out before the mapping stays in the raw pool table", va && in_table(va + 4096));
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&phys);
    }
    {   // plain pools
        uint8_t *a = pages(LEN), *b = pages(LEN), *c = pages(LEN);
        pool_t cpu, none, uc;
        pool_init(&cpu, a, CPU_POOL);
        pool_init(&none, b, CPU_NONE);
        pool_init(&uc, c, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
        tex_addr(&cpu, 4096, 0);
        CHECK("a plain texture address in CPU_CACHED storage puts its pool in", in_table((uint64_t)(uintptr_t)a + 4096));
        tex_addr(&none, 4096, 0);
        CHECK("a block-linear texture's address in a CPU_NO_ACCESS pool does not", !in_table((uint64_t)(uintptr_t)b + 4096) && !pool_resident((uint64_t)(uintptr_t)b));
        h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&none);
        CHECK("the pool's own address does", in_table((uint64_t)(uintptr_t)b + 4096));
        tex_addr(&uc, 4096, 0);
        CHECK("a block-linear texture's address in a CPU_UNCACHED pool does not wire the pool", !in_table((uint64_t)(uintptr_t)c + 4096) && !pool_resident((uint64_t)(uintptr_t)c));
        tex_addr(&uc, 131072, NVN_TEXTURE_FLAGS_LINEAR);
        CHECK("a linear texture in CPU_UNCACHED still puts its pool in", in_table((uint64_t)(uintptr_t)c + 131072) && pool_resident((uint64_t)(uintptr_t)c));
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&cpu); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&none); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&uc);
    }
    {   // CPU_CACHED pool with COMPRESSIBLE or uncompressed IMAGE textures stays out of gmem_map
        uint8_t *a = pages(LEN), *b = pages(LEN);
        pool_t p1, p2; pool_init(&p1, a, CPU_POOL); pool_init(&p2, b, CPU_POOL);
        tex_addr(&p1, 4096, NVN_TEXTURE_FLAGS_COMPRESSIBLE);
        CHECK("a COMPRESSIBLE texture in CPU_CACHED does not put its pool in gmem_map", !in_table((uint64_t)(uintptr_t)a + 4096));
        tex_addr(&p2, 4096, NVN_TEXTURE_FLAGS_IMAGE);
        CHECK("an uncompressed IMAGE texture in CPU_CACHED does not put its pool in gmem_map", !in_table((uint64_t)(uintptr_t)b + 4096));
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p1); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p2);
    }
    {   // 305 MB GPU-only physical pool (as Ocarina of Time's render-target pool): >= BIG_MIN (256 MB), so a 200 KB lookup wires only its chunk, not the whole pool.
        // Place the pool 64 KB before an absolute 16 MB boundary so a 200 KB lookup at a pool-relative stride crosses it.
        const size_t sz = 305u << 20, pre = 64u << 10;
        uint8_t *raw = pages(sz + BIG_S);
        uintptr_t aligned = ((uintptr_t)raw + pre + BIG_S - 1) & ~(uintptr_t)(BIG_S - 1);
        uint8_t *m = (uint8_t *)(aligned - pre);
        pool_t phys; pool_init_sz(&phys, m, sz, PHYS);
        uint64_t base = (uint64_t)(uintptr_t)m, addr = base + (64u << 20), len = 200u << 10;
        CHECK("a 305 MB pool is tracked in chunks (BIG_MIN <= 256 MB)", big_of(base) >= 0);
        void *mb = NULL; uint64_t mo = 0;
        CHECK("a 200 KB lookup resolves in one chunk", mtl_addr(addr, len, &mb, &mo));
        id<MTLBuffer> chunk = (__bridge id<MTLBuffer>)mb;
        CHECK("that chunk covers the lookup and stays within two strides despite crossing an absolute 16 MB boundary",
              chunk && mo == 0 && (uintptr_t)chunk.contents == addr && chunk.length >= len && chunk.length <= 2u * BIG_S);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&phys);
        munmap(raw, sz + BIG_S);
    }
    {   // gsb_temp_dst deduplicates interleaved textures and sub-range swz writes exact bytes at non-zero dst_off
        const size_t sz = 4u << 20;
        uint8_t *m0 = pages(sz), *m1 = pages(sz), *m2 = pages(sz), *srcm = pages(LEN);
        pool_t p0, p1, p2, srcp;
        pool_init_sz(&p0, m0, sz, CPU_POOL); pool_init_sz(&p1, m1, sz, CPU_POOL); pool_init_sz(&p2, m2, sz, CPU_POOL);
        pool_init(&srcp, srcm, CPU_POOL);
        // Simulate an open submission fence and interleave three large non-resident pools
        uint64_t saved_fence = g_fence;
        g_fence = 100;
        atomic_store_explicit(&g_done, 99, memory_order_release);
        atomic_store_explicit(&g_sub_open, 101, memory_order_release);
        uint64_t g0a = 0, g0b = 0, g1 = 0, g2 = 0, d0a = 1, d0b = 1, d1 = 1, d2 = 1;
        for (int round = 0; round < 3; round++) {
            uint64_t ga = 0, da = 0, gb = 0, db = 0, gc = 0, dc = 0;
            CHECK("gsb_temp_dst succeeds on pool 0", gsb_temp_dst((uint64_t)(uintptr_t)m0, 0, sz, &ga, &da));
            CHECK("gsb_temp_dst succeeds on pool 1", gsb_temp_dst((uint64_t)(uintptr_t)m1, 0, sz, &gb, &db));
            CHECK("gsb_temp_dst succeeds on pool 2", gsb_temp_dst((uint64_t)(uintptr_t)m2, 0, sz, &gc, &dc));
            if (round == 0) { g0a = ga; d0a = da; g1 = gb; d1 = db; g2 = gc; d2 = dc; }
            else { g0b = ga; d0b = da; CHECK("interleaved pool 1 reuses same GPU address", gb == g1 && db == d1); CHECK("interleaved pool 2 reuses same GPU address", gc == g2 && dc == d2); }
        }
        CHECK("interleaved pool 0 reuses same GPU address", g0a && g0a == g0b && d0a == 0 && d0b == 0);
        CHECK("9 interleaved calls over 3 pools keep exactly 3 temp buffers", g_gsb_tmp_n == 3);
        // Pool deletion marks overlapping entry dead so future lookups do not reuse it
        mtl_pool_del(m1);
        int dead_count = 0;
        os_unfair_lock_lock(&g_gsb_tmp_mu);
        for (int i = 0; i < g_gsb_tmp_n; i++) if (g_gsb_tmp[i].dead) dead_count++;
        os_unfair_lock_unlock(&g_gsb_tmp_mu);
        CHECK("mtl_pool_del marks overlapping gsb_tmp entry dead", dead_count == 1);
        // Advancing g_done and draining releases all 3 temp buffers
        atomic_store_explicit(&g_sub_open, 0, memory_order_release);
        atomic_store_explicit(&g_done, 101, memory_order_release);
        gsb_tmp_drain();
        CHECK("gsb_tmp_drain retires all completed temp buffers", g_gsb_tmp_n == 0);
        g_fence = saved_fence;
        atomic_store_explicit(&g_done, saved_fence, memory_order_release);
        // End-to-end GPU swz sub-region write into a large (1024x1024 RGBA8 = 4 MB) non-resident 2D block-linear texture at non-zero yoffset (non-zero dst_off)
        tex_t tex; memset(&tex, 0, sizeof tex);
        tex.magic = MAGIC('T', 'E', 'X', 0); tex.serial = 99001; tex.pool = &p0; tex.mem = m0;
        tex.d.target = NVN_TEXTURE_TARGET_2D; tex.d.width = 1024; tex.d.height = 1024; tex.d.depth = 1;
        tex.d.levels = 1; tex.d.samples = 1; tex.d.format = NVN_FORMAT_RGBA8;
        nvn_tex_layout(&tex.d, &tex.L);
        CHECK("1024x1024 RGBA8 texture is > 256 KB", tex.L.size == (4u << 20));
        NVNcopyRegion reg = {.xoffset = 128, .yoffset = 640, .zoffset = 0, .width = 64, .height = 32, .depth = 1};
        gsb_geo g;
        CHECK("gsb_geom succeeds for sub-region", gsb_geom(&tex, 0, 0, 1, &reg, &g) == 0);
        uint64_t slo = 0, shi = 0;
        gsb_written_span(&tex, &g, 1, &slo, &shi);
        CHECK("gsb_written_span starts past 0 and is strictly smaller than full 4 MB texture", slo > 0 && shi <= tex.L.size && (shi - slo) < (256u << 10));
        // Fill linear source with a distinct pattern and run real GPU swz writeback
        const size_t row_bytes = 64 * 4;
        for (size_t y = 0; y < 32; y++) for (size_t x = 0; x < 64; x++) {
            uint8_t *px = srcm + y * row_bytes + x * 4;
            px[0] = (uint8_t)(0x40 + x); px[1] = (uint8_t)(0x80 + y); px[2] = 0xA5; px[3] = 0xFF;
        }
        uint64_t src_gpu = 0; void *sb = NULL; uint64_t so = 0;
        CHECK("source buffer resolves to GPU address", mtl_gpu_addr((uint64_t)(uintptr_t)srcm, row_bytes * 32, &sb, &so, &src_gpu));
        mtl_sub_begin();
        gsb_store_buf(&tex, 0, 0, 1, &reg, src_gpu, row_bytes, row_bytes * 32);
        CHECK("sub-region swz created 1 small temp buffer (< 256 KB)", g_gsb_tmp_n == 1 && (g_gsb_tmp[0].b - g_gsb_tmp[0].a) <= (256u << 10));
        uint64_t fence = mtl_sub_commit();
        CHECK("GPU submission finished cleanly", mtl_wait(fence, 5000000000ull));
        defer_drain_wait();
        CHECK("temp buffer retired after GPU completion", g_gsb_tmp_n == 0);
        CHECK("destination pool remained non-resident", !pool_resident((uint64_t)(uintptr_t)m0));
        // Deswizzle the written region back from guest RAM and verify exact pixel bytes, plus untouched region before slo
        uint8_t out[64 * 32 * 4]; memset(out, 0, sizeof out);
        read_texels_storage(&tex, 0, 0, &reg, out, row_bytes, row_bytes * 32);
        int bad = 0, leaked = 0;
        for (size_t i = 0; i < sizeof out; i++) if (out[i] != srcm[i]) bad++;
        for (uint64_t i = 0; i < slo; i += 64) if (m0[i] != 0) { leaked++; break; }
        CHECK("sub-region swz wrote exact pixels at non-zero dst_off", bad == 0);
        CHECK("bytes before written span stayed zero", leaked == 0);
        // Sub-region crossing a GOB block-row boundary in a wide (2048x1024 RGBA8 = 8 MB) non-resident texture:
        // gsb_swz_one splits into 2 tight per-block-row bands in g_tmp_res instead of wiring the ~1 MB gap across the whole row width.
        const size_t wsz = 8u << 20;
        uint8_t *wm = pages(wsz); pool_t wp; pool_init_sz(&wp, wm, wsz, CPU_POOL);
        tex_t wtex; memset(&wtex, 0, sizeof wtex);
        wtex.magic = MAGIC('T', 'E', 'X', 0); wtex.serial = 99002; wtex.pool = &wp; wtex.mem = wm;
        wtex.d.target = NVN_TEXTURE_TARGET_2D; wtex.d.width = 2048; wtex.d.height = 1024; wtex.d.depth = 1;
        wtex.d.levels = 1; wtex.d.samples = 1; wtex.d.format = NVN_FORMAT_RGBA8;
        nvn_tex_layout(&wtex.d, &wtex.L);
        uint32_t bh_px = 128u;   // 8 << th = 128 px per GOB block row for 2048x1024 RGBA8 (th=4)
        NVNcopyRegion wreg = {.xoffset = 128, .yoffset = bh_px - 16, .zoffset = 0, .width = 64, .height = 32, .depth = 1};
        gsb_geo wg;
        CHECK("gsb_geom succeeds for block-row-crossing sub-region", gsb_geom(&wtex, 0, 0, 1, &wreg, &wg) == 0);
        uint64_t wlo = 0, whi = 0;
        gsb_written_span(&wtex, &wg, 1, &wlo, &whi);
        CHECK("unsplit span across block-row boundary exceeds 1 MB", (whi - wlo) > (1u << 20));
        mtl_sub_begin();
        gsb_store_buf(&wtex, 0, 0, 1, &wreg, src_gpu, row_bytes, row_bytes * 32);
        uint64_t total_tmp = 0;
        int all_in_tmp = (g_gsb_tmp_n == 2);
        res_commit();
        for (int i = 0; i < g_gsb_tmp_n; i++) {
            total_tmp += g_gsb_tmp[i].b - g_gsb_tmp[i].a;
            id<MTLAllocation> tb = (__bridge id<MTLAllocation>)g_gsb_tmp[i].buf;
            if ([g_res containsAllocation:tb] || ![g_tmp_res containsAllocation:tb]) all_in_tmp = 0;
        }
        CHECK("block-row-crossing swz splits into 2 tight bands (< 256 KB total) in g_tmp_res only", g_gsb_tmp_n == 2 && total_tmp < (256u << 10) && all_in_tmp);
        uint64_t wfence = mtl_sub_commit();
        CHECK("block-row-crossing GPU submission finished cleanly", mtl_wait(wfence, 5000000000ull));
        defer_drain_wait();
        CHECK("split temp buffers retired after completion", g_gsb_tmp_n == 0);
        uint8_t wout[64 * 32 * 4]; memset(wout, 0, sizeof wout);
        read_texels_storage(&wtex, 0, 0, &wreg, wout, row_bytes, row_bytes * 32);
        int wbad = 0, wgap = 0;
        for (size_t i = 0; i < sizeof wout; i++) if (wout[i] != srcm[i]) wbad++;
        for (uint64_t i = wlo + (128u << 10); i + (128u << 10) < whi; i += 4096) if (wm[i] != 0) { wgap++; break; }
        CHECK("block-row-crossing swz wrote exact pixels across both bands", wbad == 0);
        CHECK("gap pages between bands stayed untouched", wgap == 0);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&wp); munmap(wm, wsz);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p0); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p2); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&srcp);
        munmap(m0, sz); munmap(m1, sz); munmap(m2, sz); munmap(srcm, LEN);
    }
    printf("t_gpu_only_addr: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
