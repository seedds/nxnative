// A large memory pool in chunks (nvn_mtl.m BIG_MIN): a lookup gets a zero-copy buffer that holds what it asked and starts at its stride, so only what lookups reach is wired. The buffers must
// say the same memory as the guest address, a chunk asked for more is lengthened, a read of unknown extent takes one buffer of the whole pool (no short chunk answers it), a texture's upload wires no chunk (up_big_src),
// raw global memory's pool table covers the whole pool (big_full), the pool's removal takes every entry, a smaller pool stays one buffer, and each kind of pool buffer made over a
// write-protected page still takes the GPU's writes without counting the page as written (pool_buf).
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(label, c) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)
static void finish(void) { CHECK("submission completes", mtl_wait(mtl_sub_commit(), 5000000000ull)); CHECK("GPU has no submission error", !mtl_last_commit_error()); }
// The lookup holds [a, a + n) in one buffer whose contents are the guest's memory there, and the GPU address agrees
static id<MTLBuffer> look(uint64_t a, uint64_t n) {
    void *mb = NULL; uint64_t mo = 0, gpu = 0;
    if (!mtl_gpu_addr(a, n, &mb, &mo, &gpu)) { CHECK("lookup found", 0); return nil; }
    id<MTLBuffer> b = (__bridge id<MTLBuffer>)mb;
    CHECK("buffer holds the range", mo + (n ? n : 1) <= b.length);
    CHECK("contents are the guest's memory", (uint64_t)(uintptr_t)b.contents + mo == a);
    CHECK("GPU address is the buffer's", gpu == b.gpuAddress + mo);
    void *cb = NULL; uint64_t co = 0; CHECK("the CPU lookup agrees", mtl_addr(a, n, &cb, &co) && (uint64_t)(uintptr_t)((__bridge id<MTLBuffer>)cb).contents + co == a);
    return b;
}
// A GPU fill of [a, a + n) through the buffer a lookup gives, then whether the guest's memory holds it
static int gpu_fill_ok(uint64_t a, uint64_t n, uint8_t v) {
    id<MTLBuffer> b = look(a, n); if (!b) return 0;
    uint64_t off = a - (uint64_t)(uintptr_t)b.contents;
    id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> ce = [cb blitCommandEncoder];
    [ce fillBuffer:b range:NSMakeRange(off, n) value:v]; [ce endEncoding]; [cb commit]; [cb waitUntilCompleted];
    const uint8_t *p = (const uint8_t *)(uintptr_t)a; for (uint64_t i = 0; i < n; i++) if (p[i] != v) return 0;
    return 1;
}
int main(void) { @autoreleasepool {
    mtl_init();
    const uint64_t GB = 1ull << 30, MB = 1ull << 20;
    uint8_t *mem = mmap(NULL, GB, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0); if (mem == MAP_FAILED) abort();
    uint64_t base = (uint64_t)(uintptr_t)mem;
    int pools0 = g_npool;
    mtl_pool_add(mem, GB);
    CHECK("no buffer until a lookup", g_npool == pools0 && g_nbig == 1);
    CHECK("overlapping buffers: barriers carry alias visibility", resource_vis() & MTL4VisibilityOptionResourceAlias);
    os_unfair_lock_lock(&g_mu); int peeked = pool_peek(base + 100), peek_chunks = g_npool; os_unfair_lock_unlock(&g_mu);
    CHECK("asking where an address is (the pool walk's statistics) makes no chunk", peeked == -1 && peek_chunks == pools0);
    id<MTLBuffer> a = look(base + 100, 4096);
    CHECK("one chunk", g_npool == pools0 + 1);
    os_unfair_lock_lock(&g_mu); int in_stride = pool_peek(base + 9 * MB), other = pool_peek(base + 300 * MB), n_after = g_npool; os_unfair_lock_unlock(&g_mu);
    CHECK("peek finds the chunk of a stride that has one", in_stride >= 0 && g_pools[in_stride].buf == a);
    CHECK("peek of a stride with none: -1, and still no new chunk", other == -1 && n_after == pools0 + 1);
    CHECK("a chunk is far smaller than the pool", a.length <= 3 * BIG_S);
    CHECK("the same stride: the same buffer", look(base + 200, 4096) == a);
    CHECK("no more chunks", g_npool == pools0 + 1);
    id<MTLBuffer> far = look(base + 512 * MB + 5, 64);
    CHECK("another stride: another buffer", far != a && g_npool == pools0 + 2);
    id<MTLBuffer> cross = look(base + 48 * MB - 8, 64);   // across a stride's end: one buffer holds it
    CHECK("across strides: its stride's chunk", cross && cross != a);
    void *mb = NULL; uint64_t mo = 0, gpu = 0;   // CHECK goes on after a failed lookup, which writes none of them
    int n1 = g_npool;
    id<MTLBuffer> big = look(base + 300 * MB, 100 * MB);
    CHECK("a long range in one buffer", big.length >= 100 * MB && g_npool == n1 + 1);
    id<MTLBuffer> again = look(base + 300 * MB + 4096, 4096);
    CHECK("its stride keeps the long chunk", again == big);
    // The pool's end
    CHECK("past the end: not found", !mtl_gpu_addr(base + GB - 8, 64, &mb, &mo, &gpu));
    CHECK("at the end: found", mtl_gpu_addr(base + GB - 8, 8, &mb, &mo, &gpu));
    CHECK("the end's buffer stops at the pool", (uint64_t)(uintptr_t)((__bridge id<MTLBuffer>)mb).contents + ((__bridge id<MTLBuffer>)mb).length == base + GB);
    // A texture's upload: right bytes, through a buffer of its own, no chunk made and no chunk's memory left resident
    tex_t t = {.magic = MAGIC('T', 'E', 'X', 0), .has_layout = 1, .serial = 99700};
    t.d = (nvn_texdesc){.target = 1, .format = NVN_FORMAT_RGBA8, .width = 256, .height = 256, .depth = 1, .levels = 1, .samples = 1}; nvn_tex_layout(&t.d, &t.L);
    pool_t pool = {.magic = MAGIC('P', 'O', 'O', 'L'), .mem = mem, .size = GB, .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    t.pool = &pool; t.mem = mem + 700 * MB;
    uint32_t *lin = malloc(256 * 256 * 4); for (uint32_t i = 0; i < 256 * 256; i++) lin[i] = i * 2654435761u;
    CHECK("swizzle", !nvn_swizzle(&t.d, 0, 0, lin, 256 * 4, t.mem));
    int n2 = g_npool; mtl_sub_begin(); id<MTLTexture> image = tex_mtl(&t); CHECK("texture resolves", image != nil); finish();
    CHECK("the upload made no chunk", g_npool == n2);
    id<MTLBuffer> rb = [g_dev newBufferWithLength:256 * 256 * 4 options:MTLResourceStorageModeShared];
    id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> ce = [cb blitCommandEncoder];
    [ce copyFromTexture:image sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(256, 256, 1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:256 * 4 destinationBytesPerImage:256 * 256 * 4];
    [ce endEncoding]; [cb commit]; [cb waitUntilCompleted];
    CHECK("the texture holds what the pool holds", !memcmp(rb.contents, lin, 256 * 256 * 4));
    free(lin);
    mtl_tex_release(&t);
    // Raw global memory: the driver has given out no address in the pool, so the table leaves it out and it stays in chunks
    mtl_sub_begin(); CHECK("pool table made", gmem_map_gpu() != 0); finish();
    CHECK("a pool with no address given out stays out", g_big[0].full == 0);
    // The address ranges merge and stay sorted
    mtl_pool_addressed((void *)0x1000, 0x1000); mtl_pool_addressed((void *)0x3000, 0x1000); mtl_pool_addressed((void *)0x2000, 0x1000); CHECK("touching ranges merge", g_naddr == 1 && g_addr[0].lo == 0x1000 && g_addr[0].hi == 0x4000);
    mtl_pool_addressed((void *)0x2000, 0x100); CHECK("a covered range adds nothing", g_naddr == 1);
    mtl_pool_addressed((void *)0x8000, 0x1000); CHECK("a separate range", g_naddr == 2 && addr_meets(0x8800, 0x8900) && !addr_meets(0x5000, 0x6000) && addr_meets(0x3fff, 0x5000) && !addr_meets(0x4000, 0x5000));
    // Once one is given out, the table reaches all of it, and lookups then have the whole pool
    mtl_pool_addressed((void *)(uintptr_t)(base + 900 * MB), 4096);
    mtl_sub_begin(); CHECK("pool table made again", gmem_map_gpu() != 0); finish();
    CHECK("the whole pool has an entry", g_big[0].full > 0 && g_pools[g_big[0].full - 1].end == base + GB);
    CHECK("lookups take it", look(base + 900 * MB, 4096).length == GB);
    // Unified 2-level (1 MiB L1 / 4 KiB L2) directory: a 1 MiB interior cell inside the big pool resolves directly in L1/L2 (zero radix fallback)
    {
        id<MTLBuffer> gm = gmem_map();
        const uint8_t *map = (const uint8_t *)gm.contents;
        const uint32_t *w = (const uint32_t *)map;
        const uint32_t *hdr = w + DMSH_GMEM_HDR_WORD;
        uint64_t l1_base = (uint64_t)hdr[2] | ((uint64_t)hdr[3] << 32);
        uint64_t l1_span = (uint64_t)hdr[4] | ((uint64_t)hdr[5] << 32);
        uint32_t l1_off = hdr[6];
        uint64_t l2_gpu = (uint64_t)hdr[7] | ((uint64_t)hdr[8] << 32);
        uint64_t l2_off = (l2_gpu - gm.gpuAddress) / sizeof(uint32_t);
        uint64_t a = base + 900 * MB;
        CHECK("big pool uses unified L1/L2 with no wide-VA radix fallback", hdr[9] == 0u && (a - l1_base) < l1_span);
        uint32_t blk = w[l1_off + ((a - l1_base) >> 20)];
        const uint32_t *leaf = w + l2_off + (((size_t)blk << 8) | ((a >> 12) & 255u)) * 4u;
        unsigned entry = leaf[3] >> 16;
        CHECK("big pool chunk resolves at L2 leaf", blk != 0 && entry != 0);
        uint64_t r[2]; memcpy(r, map + (size_t)entry * DMSH_GMEM_MAP_ENTRY, sizeof r);
        uint64_t c2 = a & ~((1ull << 21) - 1);
        CHECK("the L2 leaf entry holds the whole 2 MiB chunk", r[0] <= c2 && r[1] >= c2 + (1ull << 21));
    }
    // Unified L1/L2 handles lone <1 MiB pools, multiple pools sharing a 1 MiB cell (with unmapped gaps), and 4 GiB-straddling pools
    {
        size_t pg = (size_t)getpagesize();
        const size_t chunk = (size_t)1 << 21;
        // Allocate a 3-chunk region aligned to 2 MiB so we can place a lone 64 KiB pool in chunk 0 and two 64 KiB pools in chunk 1
        uint8_t *reg = mmap(NULL, 3 * chunk, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
        if (reg == MAP_FAILED) abort();
        uintptr_t a2 = ((uintptr_t)reg + (chunk - 1)) & ~(uintptr_t)(chunk - 1);
        uint8_t *lone = (uint8_t *)(a2 + 64 * 1024);            // alone in 2 MiB chunk a2 (not 2 MiB-aligned!)
        uint8_t *sh0 = (uint8_t *)(a2 + chunk);                  // two pools sharing 2 MiB chunk a2 + chunk
        uint8_t *sh1 = (uint8_t *)(a2 + chunk + 256 * 1024);
        mtl_pool_add(lone, 64 * 1024); mtl_pool_add(sh0, 64 * 1024); mtl_pool_add(sh1, 64 * 1024);
        mtl_pool_addressed(lone, 64 * 1024); mtl_pool_addressed(sh0, 64 * 1024); mtl_pool_addressed(sh1, 64 * 1024);
        // Synthetic 4 GiB-straddling pool_ent reusing lone's Metal buffer to test gmem_map's 4 GiB boundary split
        uint64_t s_lo = 0x3fffff0000ull, s_hi = 0x4000010000ull;   // 64 KiB below 4 GiB + 64 KiB above 4 GiB
        mtl_pool_addressed((void *)(uintptr_t)s_lo, s_hi - s_lo);
        int s_idx = -1;
        os_unfair_lock_lock(&g_mu);
        if (g_npool == g_cap) { g_cap = g_cap ? g_cap * 2 : 64; g_pools = realloc_or_die(g_pools, g_cap * sizeof *g_pools, "test"); }
        int li = pool_peek((uint64_t)(uintptr_t)lone);
        pool_materialize(&g_pools[li]);
        g_pools[g_npool] = g_pools[li]; g_pools[g_npool].lo = (uintptr_t)s_lo; g_pools[g_npool].hi = (uintptr_t)s_hi; g_pools[g_npool].base = (uintptr_t)s_lo; g_pools[g_npool].key = (void *)(uintptr_t)s_lo;
        s_idx = g_npool++; g_pidx_ok = 0; atomic_fetch_add(&g_pool_gen, 1);
        os_unfair_lock_unlock(&g_mu);
        mtl_sub_begin();
        id<MTLBuffer> gm = gmem_map();
        const uint8_t *map = (const uint8_t *)gm.contents;
        const uint32_t *w = (const uint32_t *)map;
        const uint32_t *hdr = w + DMSH_GMEM_HDR_WORD;
        uint64_t l1_base = (uint64_t)hdr[2] | ((uint64_t)hdr[3] << 32);
        uint64_t l1_span = (uint64_t)hdr[4] | ((uint64_t)hdr[5] << 32);
        uint32_t l1_off = hdr[6];
        uint64_t l2_gpu = (uint64_t)hdr[7] | ((uint64_t)hdr[8] << 32);
        uint64_t l2_off = (l2_gpu - gm.gpuAddress) / sizeof(uint32_t);
        uint32_t radix_off = hdr[9];
        unsigned (^walk_raw)(uint64_t) = ^unsigned(uint64_t addr) {
            if (radix_off) {
                uint32_t v = w[radix_off + ((addr >> 39) & 511u)];
                if (v > 0 && !(v & 0x80000000u)) v = w[v + ((addr >> 30) & 511u)];
                if (v > 0 && !(v & 0x80000000u)) v = w[v + ((addr >> 21) & 511u)];
                if (v > 0 && !(v & 0x80000000u)) v = w[v + ((addr >> 12) & 511u)];
                return (v & 0x80000000u) ? (v & (uint32_t)(DMSH_GMEM_MAP_ENTRIES - 1)) : 0u;
            }
            uint64_t rel = addr - l1_base;
            if (rel >= l1_span) return 0u;
            uint32_t blk = w[l1_off + (rel >> 20)];
            const uint32_t *leaf = w + l2_off + (((size_t)blk << 8) | ((addr >> 12) & 255u)) * 4u;
            uint64_t hi = (uint64_t)leaf[2] | ((uint64_t)(leaf[3] & 0xFFFFu) << 32);
            return addr < hi ? (leaf[3] >> 16) : 0u;
        };
        unsigned e_lone = walk_raw((uint64_t)(uintptr_t)lone);
        uint64_t r_lone[2]; memcpy(r_lone, map + (size_t)e_lone * DMSH_GMEM_MAP_ENTRY, sizeof r_lone);
        CHECK("lone <2 MiB pool resolves via unified L1/L2", e_lone && r_lone[0] == (uintptr_t)lone && r_lone[1] == (uintptr_t)lone + 64 * 1024);
        unsigned e_sh0 = walk_raw((uint64_t)(uintptr_t)sh0);
        unsigned e_sh1 = walk_raw((uint64_t)(uintptr_t)sh1);
        unsigned e_gap = walk_raw((uint64_t)(uintptr_t)sh0 + 128 * 1024);
        uint64_t r_sh0[2], r_sh1[2];
        memcpy(r_sh0, map + (size_t)e_sh0 * DMSH_GMEM_MAP_ENTRY, sizeof r_sh0);
        memcpy(r_sh1, map + (size_t)e_sh1 * DMSH_GMEM_MAP_ENTRY, sizeof r_sh1);
        CHECK("multi-pool 1 MiB cell resolves distinct pools and leaves gaps unmapped",
              e_sh0 && e_sh1 && e_sh0 != e_sh1 && !e_gap &&
              r_sh0[0] == (uintptr_t)sh0 && r_sh1[0] == (uintptr_t)sh1);
        int split_lo_ok = 0, split_hi_ok = 0;
        for (int k = 1; k < DMSH_GMEM_MAP_ENTRIES; k++) {
            uint64_t r[2]; uint32_t sp;
            memcpy(r, map + (size_t)k * DMSH_GMEM_MAP_ENTRY, sizeof r);
            memcpy(&sp, map + (size_t)k * DMSH_GMEM_MAP_ENTRY + 28, sizeof sp);
            if (r[0] == s_lo && r[1] == 0x4000000000ull && sp == 0x10000u) split_lo_ok = 1;
            if (r[0] == 0x4000000000ull && r[1] == s_hi && sp == 0x10000u) split_hi_ok = 1;
        }
        unsigned e_slo = walk_raw(s_lo), e_shi = walk_raw(0x4000000000ull);
        CHECK("4 GiB-straddling pool splits into two non-zero-span entries reachable via unified directory",
              split_lo_ok && split_hi_ok && e_slo && e_shi && e_slo != e_shi);
        finish();
        os_unfair_lock_lock(&g_mu); g_pools[s_idx] = g_pools[--g_npool]; g_pidx_ok = 0; atomic_fetch_add(&g_pool_gen, 1); os_unfair_lock_unlock(&g_mu);
        mtl_pool_del(lone); mtl_pool_del(sh0); mtl_pool_del(sh1); mtl_drain();
        munmap(reg, 3 * chunk); (void)pg;
    }
    // A texture a shader read is made, and goes into a copy-on-write forked table (pool_snap_set) without rebuilding the whole table or applying the budget, leaving the previous
    // table buffer untouched. One nobody read is not made: its entry is its stand-in (pool_stand; the dummy with DM_NVN_POOL_STANDIN=0). A render target no pass has written stays the dummy
    {
        tex_t rd = {.magic = MAGIC('T', 'E', 'X', 0), .has_layout = 1, .serial = 99801}, un = rd, rt = rd;
        rd.d = (nvn_texdesc){.target = 1, .format = NVN_FORMAT_RGBA8, .width = 2048, .height = 2048, .depth = 1, .levels = 1, .samples = 1}; nvn_tex_layout(&rd.d, &rd.L);
        rd.pool = &pool; rd.mem = mem + 100 * MB; rd.off = 100 * MB;
        un = rd; un.serial = 99802; un.mem = mem + 110 * MB; un.off = 110 * MB;
        rt = rd; rt.has_layout = 0; rt.serial = 99803; rt.mem = mem + 120 * MB; rt.off = 120 * MB; rt.d.flags = NVN_TEXTURE_FLAGS_COMPRESSIBLE;
        mtl_reg_tex(301, &rd, NULL); mtl_reg_tex(302, &un, NULL); mtl_reg_tex(303, &rt, NULL);
        // Past the budget, so the walk makes none of them
        id<MTLBuffer> hog = [g_dev newBufferWithLength:pool_budget() + (1u << 20) options:MTLResourceStorageModePrivate]; CHECK("over the budget", hog && pool_budget_full());
        __unsafe_unretained id<MTLBuffer> tb = nil, tb2 = nil;
        mtl_sub_begin(); os_unfair_lock_lock(&g_rmu);
        pool_gpu(0, MTLTextureType2D, 0, 0, &tb);
        const uint64_t *e = (const uint64_t *)((const uint8_t *)tb.contents + DMSH_POOL_HEAD); uint64_t dummy = e[*(const uint32_t *)tb.contents];   // the entry past the table's IDs
        #define UNREAD(x, i) (!g_treg[i].view && (stand_on() ? g_treg[i].stand && (x)[i] == g_treg[i].stand_rid : (x)[i] == dummy))
        CHECK("the table's head holds the bitmap's address", *(const uint64_t *)((const uint8_t *)tb.contents + 8) == g_seen_buf.gpuAddress);
        CHECK("unread textures are not made: a stand-in, and the dummy for a render target no pass has written", UNREAD(e, 301) && UNREAD(e, 302) && e[303] == dummy && !g_treg[303].stand);
        uint64_t was = e[301];   // its stand-in, or the dummy
        os_unfair_lock_unlock(&g_rmu); finish();
        ((uint32_t *)g_seen_buf.contents)[301 / 32] |= 1u << (301 % 32) | 1u << (303 % 32);
        mtl_sub_begin(); os_unfair_lock_lock(&g_rmu);
        pool_gpu(0, MTLTextureType2D, 0, 0, &tb2);
        const uint64_t *e2 = (const uint64_t *)((const uint8_t *)tb2.contents + DMSH_POOL_HEAD);
        CHECK("a read texture goes in, past the budget", g_treg[301].view && e2[301] == g_treg[301].view_rid && e2[301] != dummy);
        CHECK("the previous table buffer stays untouched (copy-on-write) and the stand-in is dropped", tb2 != tb && e[301] == was && !g_treg[301].stand);
        CHECK("an unread one is still not made", UNREAD(e2, 302));
        CHECK("a read render target no pass wrote stays the dummy", e2[303] == dummy);
        os_unfair_lock_unlock(&g_rmu); finish();
        // Another texture in a read ID keeps the ID's mark, so the next walk makes the replacement; an emptied ID is cleared, and an ID given its first texture has not been read
        tex_t t4 = rd; t4.serial = 99804; t4.mem = mem + 130 * MB; t4.off = 130 * MB;
        mtl_reg_tex(301, &un, NULL);
        CHECK("an ID given another texture keeps its read mark", pool_seen(301));
        mtl_reg_tex(301, NULL, NULL); CHECK("an emptied ID has not been read", !pool_seen(301));
        mtl_reg_tex(304, &t4, NULL); CHECK("an ID given its first texture has not been read", !pool_seen(304));
        mtl_reg_tex(302, NULL, NULL); mtl_reg_tex(303, NULL, NULL); mtl_reg_tex(304, NULL, NULL); mtl_tex_release(&rd); mtl_tex_release(&un); mtl_drain(); hog = nil;
    }
    // The write log: one bit an entry, and the host learns the range of the entry the bit names, from the table the shader used
    {
        id<MTLBuffer> map = gmem_map();
        mtl_sub_begin(); uint64_t log = gml_take(map); CHECK("a log", log != 0);
        id<MTLBuffer> lb = g_gml_free.lastObject; (void)lb;
        const uint8_t *t = (const uint8_t *)map.contents; int n0 = g_gml_n, want = -1;
        for (int k = 1; k < DMSH_GMEM_MAP_ENTRIES && want < 0; k++) { uint64_t r[2]; memcpy(r, t + (size_t)k * DMSH_GMEM_MAP_ENTRY, sizeof r); if (r[0] <= base + 900 * MB && base + 900 * MB < r[1]) want = k; }
        CHECK("the pool has an entry to log", want > 0);
        id<MTLBuffer> w = [g_dev newBufferWithLength:GML_BYTES options:MTLResourceStorageModeShared];
        ((uint32_t *)w.contents)[want / 32] = 1u << (want % 32);
        gml_read(w, map, 0, 0, nil);
        CHECK("the bit teaches its range", g_gml_n == n0 + 1 && g_gml_lo[n0] <= base + 900 * MB && base + 900 * MB < g_gml_hi[n0]);
        gml_read(w, map, 0, 0, nil);
        CHECK("a known range adds nothing", g_gml_n == n0 + 1);
        finish();
    }
    // A smaller pool is one buffer, and the removal of the large one takes all its entries
    uint8_t *small = mmap(NULL, 64 * MB, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0); if (small == MAP_FAILED) abort();
    int n3 = g_npool; mtl_pool_add(small, 64 * MB); CHECK("one entry", g_npool == n3 + 1 && g_nbig == 1);
    CHECK("its buffer is the whole pool", look((uint64_t)(uintptr_t)small + 10, 16).length == 64 * MB);
    mtl_pool_del(mem); mtl_drain();
    CHECK("no large pool left", g_nbig == 0);
    CHECK("only the small pool's entry is left of those added", g_npool == pools0 + 1);
    CHECK("the small pool still answers, its entry moved", look((uint64_t)(uintptr_t)small + 20, 16).length == 64 * MB);
    CHECK("the large pool's addresses do not", !mtl_gpu_addr(base + 100, 4, &mb, &mo, &gpu));
    mtl_pool_del(small); mtl_drain();
    // MTL_LEN_UNKNOWN: the read's extent is not known (an indirect draw's index buffer, a storage buffer whose address the game keeps). It may read on to the pool's end, so it takes one buffer of the
    // whole pool, which every such lookup shares (replacing and retiring prior chunks): a guess of 64 MB made a chunk of 80 MB and more at each stride, overlapping, 4,243 MB over a 1,507 MB pool in Trails in the Sky 1st Chapter (issue #877)
    {
        uint8_t *um = mmap(NULL, GB, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0); if (um == MAP_FAILED) abort();
        uint64_t ub = (uint64_t)(uintptr_t)um, at = ub + 100 * MB + 16;
        mtl_pool_add(um, GB);
        // Empty direct draws and zero-byte copies do no GPU work and must neither open a pass nor pass len=0 into pool lookup (which big_lookup treats as unknown extent)
        {
            tex_t rt = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 99900};
            rt.d = (nvn_texdesc){.target = 1, .format = NVN_FORMAT_RGBA8, .width = 8, .height = 8, .depth = 1, .levels = 1, .samples = 1};
            nvn_tex_layout(&rt.d, &rt.L);
            NSError *derr = nil;
            id<MTLLibrary> dlib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal; vertex float4 v(uint i [[vertex_id]]) { return float4(0, 0, 0, 1); } fragment float4 f() { return float4(1); }" options:nil error:&derr];
            prog_t pg = {.serial = 99901};
            NvProg *pr = [NvProg new]; pr->sh[0] = [NvShader new]; pr->sh[1] = [NvShader new];
            pr->sh[0]->fn = [dlib newFunctionWithName:@"v"]; pr->sh[0]->stage = 0;
            pr->sh[1]->fn = [dlib newFunctionWithName:@"f"]; pr->sh[1]->stage = 1;
            pr->sh[1]->rf.color_known = 1; pr->sh[1]->rf.color_mask = 1;
            serial_put(pg.serial, pr);
            state_reset(); memset(&R, 0, sizeof R);
            S.prog = &pg; R.rt.n = 1; R.rt.color[0] = &rt; R.has_rt = 1; R.clear_c[0] = 1;
            S.vbuf[0].address = at; S.vbuf[0].size = 0;
            mtl_sub_begin();
            int empty_before = g_npool;
            uint64_t draws0 = g_stat_draw, mdraws0 = g_cm_mdraws;
            p_draw_idx di = {.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .itype = 1, .count = 0, .base_vertex = 7, .instances = 1, .ibuf = at};
            draw(NULL, &di);
            CHECK("empty direct indexed draw opens no pass, resolves no buffer, and emits nothing",
                  g_npool == empty_before && !g_big[big_of(at)].full && !g_enc && R.clear_c[0] && g_stat_draw == draws0 && g_cm_mdraws == mdraws0);
            di.count = -1; di.itype = 2;
            draw(NULL, &di);
            CHECK("negative-count direct indexed draw resolves no buffer and emits nothing",
                  g_npool == empty_before && !g_big[big_of(at)].full && !g_enc && g_stat_draw == draws0 && g_cm_mdraws == mdraws0);
            p_draw dw = {.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .count = 0, .instances = 1};
            draw(&dw, NULL);
            CHECK("empty direct array draw opens no pass and emits nothing",
                  g_npool == empty_before && !g_big[big_of(at)].full && !g_enc && R.clear_c[0] && g_stat_draw == draws0 && g_cm_mdraws == mdraws0);
            mtl_sub_copy(at, at + 4096, 0);
            CHECK("zero-byte buffer copy resolves no buffer and opens no blit encoder",
                  g_npool == empty_before && !g_big[big_of(at)].full && !g_blit);
            uint16_t *ix = (uint16_t *)(uintptr_t)at; ix[0] = 0; ix[1] = 1; ix[2] = 2;
            di = (p_draw_idx){.prim = NVN_DRAW_PRIMITIVE_TRIANGLES, .itype = 1, .count = 3, .instances = 1, .ibuf = at};
            draw(NULL, &di);
            CHECK("following positive-count indexed draw opens a pass, resolves a bounded chunk, and emits",
                  g_enc != nil && g_cm_mdraws == mdraws0 + 1 && g_npool == empty_before + 1 && !g_big[big_of(at)].full);
            finish();
            state_reset(); memset(&R, 0, sizeof R); mtl_tex_release(&rt);
        }
        // Bounded 1-byte lookups and deferred-update address probes must NOT promote a chunked pool.
        CHECK("ubd_sbuf_addr_hit on an untouched stride makes no chunk and does not promote",
              !ubd_sbuf_addr_hit(ub + 400 * MB) && !g_big[big_of(at)].full);
        {
            uint64_t a_chk = ub + 64 * MB;
            id<MTLBuffer> c1 = look(a_chk, 64);
            void *mb1 = NULL; uint64_t mo1 = 0, g1 = 0;
            CHECK("bounded len=1 stays on the cached chunk and does not promote",
                  mtl_gpu_addr(a_chk, 1, &mb1, &mo1, &g1) && (__bridge id<MTLBuffer>)mb1 == c1 && !g_big[big_of(at)].full);
            // Empty size=0 UBO bindings with a non-zero address inside the chunked pool must bind zero/dummy without promoting,
            // while size=0 SSBO (NVN_RB_SBUFP) conflict probes must check the pool span without promoting.
            NvShader *sh_empty = [NvShader new];
            sh_empty->stage = 5;
            sh_empty->rf.nb = 3;
            sh_empty->rf.b[0] = (nvn_rbind){.kind = NVN_RB_CBUF, .reg = 0, .aid = 0, .fixw = 4};
            sh_empty->rf.b[1] = (nvn_rbind){.kind = NVN_RB_UBOP, .reg = 1, .aid = 1};
            sh_empty->rf.b[2] = (nvn_rbind){.kind = NVN_RB_SBUFP, .reg = 0, .aid = 2, .rw = 0};
            S.ubo[5][0] = (p_bind_buf){.addr = ub + 300 * MB, .size = 0}; S.ubo_set[5] = 1;
            S.ubo[5][1] = (p_bind_buf){.addr = ub + 310 * MB, .size = 0};
            S.ssbo[5][0] = (p_bind_buf){.addr = ub + 320 * MB, .size = 0};
            __unsafe_unretained id<MTLBuffer> ubuf = nil;
            uint64_t ug = cbuf_slot(sh_empty, 5, &sh_empty->rf.b[0], &ubuf);
            CHECK("size=0 UBO binds zero bank without promoting", ug == zero_bank_gpu() && !g_big[big_of(at)].full);
            // Deferred update / rt_mirror writes past a size=0 SBUFP address within the chunked pool must report a conflict without promoting.
            {
                g_ubd[0] = (ubd_ent){.lo = ub + 400 * MB, .hi = ub + 400 * MB + 64}; g_nubd = 1;
                ubd_pf_add(g_ubd[0].lo, g_ubd[0].hi); g_ubd_ver++;
                CHECK("ubd_conflict_b detects write past size=0 SBUFP without promoting",
                      ubd_conflict_b(sh_empty, 5, &sh_empty->rf.b[2]) && !g_big[big_of(at)].full);
                CHECK("ubd_conflict_b ignores size=0 UBOP without promoting",
                      !ubd_conflict_b(sh_empty, 5, &sh_empty->rf.b[1]) && !g_big[big_of(at)].full);
                ubd_pf_reset(); g_nubd = 0; g_ubd_ver++;
                g_rtmd[0] = (rtmd_ent){.lo = ub + 400 * MB, .hi = ub + 400 * MB + 64}; g_nrtmd = 1;
                g_rtmd_env_lo = g_rtmd[0].lo; g_rtmd_env_hi = g_rtmd[0].hi;
                CHECK("rtmd_conflict_sh detects write past size=0 SBUFP without promoting",
                      rtmd_conflict_sh(sh_empty, 5) && !g_big[big_of(at)].full);
                g_nrtmd = 0; g_rtmd_env_lo = UINT64_MAX; g_rtmd_env_hi = 0;
            }
            state_reset();
            // Chunk lengthening retires the superseded shorter chunk once in-flight work finishes.
            __weak id<MTLBuffer> weak_short_len = nil;
            uint64_t a_len = ub + 128 * MB;
            @autoreleasepool {
                id<MTLBuffer> sh_chunk = look(a_len, 64);
                weak_short_len = sh_chunk;
                id<MTLBuffer> lg_chunk = look(a_len, 48 * MB);
                CHECK("lengthened chunk replaces shorter chunk", lg_chunk != nil && lg_chunk != sh_chunk && lg_chunk.length >= 48 * MB);
                sh_chunk = nil; lg_chunk = nil;
            }
            mtl_sub_begin(); finish(); mtl_drain(); defer_drain_wait(); res_commit();
            CHECK("lengthened chunk's superseded buffer is retired and freed", weak_short_len == nil);
        }
        // Promote a pool that already holds multiple chunks and a buffer-backed texture viewing one of them, while an open submission has GPU work on the old chunk.
        // Promotion must drain prior GPU work, drop the buffer-backed texture, retire and release all old chunks before allocating the whole-pool buffer, and let the texture rebuild onto it.
        int base_pools = g_npool;
        {
            os_unfair_lock_lock(&g_mu);
            int cur_chunks = 0;
            for (int i = 0; i < g_npool; i++) if (g_pools[i].key == um) cur_chunks++;
            base_pools = g_npool - cur_chunks;
            os_unfair_lock_unlock(&g_mu);
        }
        pool_t upool = {.magic = MAGIC('P', 'O', 'O', 'L'), .mem = um, .size = GB, .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
        tex_t bt = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 99750, .pool = &upool, .mem = um + 100 * MB, .off = 100 * MB};
        bt.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_BUFFER, .format = NVN_FORMAT_RGBA32F, .width = 64, .height = 1, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&bt.d, &bt.L);
        __weak id<MTLBuffer> weak_short = nil, weak_c2 = nil;
        __weak id<MTLTexture> weak_bt = nil;
        uint64_t alloc_before_promote = 0;
        @autoreleasepool {
            id<MTLBuffer> short_view = look(at, 64);   // a chunk short of the pool's end, now in this thread's lookup cache
            weak_short = short_view;
            id<MTLBuffer> c2 = look(ub + 256 * MB, 64);
            weak_c2 = c2;
            for (unsigned k = 10; k < 16; k++) (void)look(ub + k * 32 * MB, 64);
            mtl_reg_tex(310, &bt, NULL);
            id<MTLTexture> bt_tex = tex_mtl(&bt);
            CHECK("buffer texture resolves onto the old chunk", bt_tex != nil && bt_tex.buffer == short_view);
            weak_bt = bt_tex;
            alloc_before_promote = g_dev.currentAllocatedSize;
            short_view = nil; c2 = nil; bt_tex = nil;
        }
        // Encode a GPU fill on the old chunk inside an open submission, then trigger MTL_LEN_UNKNOWN promotion mid-submission.
        mtl_sub_begin();
        mtl_sub_fill(at, 256, 0x3a3a3a3au);
        CHECK("unknown extent: not the short chunk the cache holds",
              mtl_gpu_addr(at, MTL_LEN_UNKNOWN, &mb, &mo, &gpu) && (__bridge id<MTLBuffer>)mb != weak_short);
        id<MTLBuffer> whole = (__bridge id<MTLBuffer>)mb;
        CHECK("unknown extent: one buffer of the whole pool replacing all prior chunks",
              (uint64_t)(uintptr_t)whole.contents <= ub && (uint64_t)(uintptr_t)whole.contents + whole.length == ub + GB && g_npool == base_pools + 1);
        CHECK("its GPU address is the buffer's", gpu == whole.gpuAddress + mo);
        CHECK("prior GPU work on the old chunk completed before retirement", um[at - ub] == 0x3a && um[at - ub + 255] == 0x3a);
        CHECK("superseded chunks and buffer-backed texture are retired and freed on promotion",
              weak_short == nil && weak_c2 == nil && weak_bt == nil);
        // After freeing ~250+ MB of prior chunks and adding the 1 GB whole buffer, allocated size should not keep old chunks double-counted.
        CHECK("GPU allocation reflects whole buffer without keeping old chunks",
              g_dev.currentAllocatedSize < alloc_before_promote + GB);
        for (unsigned k = 1; k < 20; k++) CHECK("unknown extent at other strides: the same buffer", mtl_gpu_addr(ub + k * 32 * MB + 4, MTL_LEN_UNKNOWN, &mb, &mo, &gpu) && (__bridge id<MTLBuffer>)mb == whole);
        CHECK("at the end, unknown: the same buffer", mtl_gpu_addr(ub + GB - 8, MTL_LEN_UNKNOWN, &mb, &mo, &gpu) && (__bridge id<MTLBuffer>)mb == whole);
        CHECK("and lookups of known length take it too", look(ub + 700 * MB, 4096) == whole && g_npool == base_pools + 1);
        id<MTLTexture> bt_rebuilt = tex_mtl(&bt);
        CHECK("buffer texture cleanly rebuilds onto the whole-pool buffer", bt_rebuilt != nil && bt_rebuilt.buffer == whole);
        bt_rebuilt = nil;
        finish();
        mtl_tex_release(&bt);
        // The GPU reaches 96 MB past the address through it, past what the 64 MB guess held
        NSError *err = nil;
        id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal; kernel void beyond(device uchar *p [[buffer(0)]]) { p[96u * 1024u * 1024u] = 0x7b; }" options:nil error:&err];
        id<MTLComputePipelineState> ps = lib ? [g_dev newComputePipelineStateWithFunction:[lib newFunctionWithName:@"beyond"] error:&err] : nil;
        CHECK("the fixture compiles", ps != nil);
        uint64_t off = at - (uint64_t)(uintptr_t)whole.contents;
        if (ps) {
            id<MTLCommandBuffer> cb = q_cb(); id<MTLComputeCommandEncoder> enc = [cb computeCommandEncoder];
            [enc setComputePipelineState:ps]; [enc setBuffer:whole offset:off atIndex:0];
            [enc dispatchThreadgroups:MTLSizeMake(1, 1, 1) threadsPerThreadgroup:MTLSizeMake(1, 1, 1)]; [enc endEncoding];
            [cb commit]; [cb waitUntilCompleted];
            CHECK("the GPU writes 96 MB past an address of unknown extent", cb.status == MTLCommandBufferStatusCompleted && um[at - ub + 96 * MB] == 0x7b);
        }
        mtl_pool_del(um); mtl_drain();
        CHECK("its removal takes every entry", g_nbig == 0 && g_npool == base_pools);
        munmap(um, GB);
    }
    // Issue #4250: DrawElementsIndirect on a BIG_MIN chunked pool must stay chunked without promoting the whole multi-GB pool:
    // (1) Tier 1: a live NVNbuffer in g_bbuf bounds MTL_LEN_UNKNOWN on all devices with zero GPU waits;
    // (2) Tier 2: on small_working_set (< 6 GiB) devices, raw-address or giant mega-buffer indirect indexed draws resolve their exact
    //     extent from the 20-byte indirect argument record (draining at most once per GPU write epoch) and draw via a bounded chunk.
    {
        uint8_t *im = mmap(NULL, GB, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0); if (im == MAP_FAILED) abort();
        uint64_t ib = (uint64_t)(uintptr_t)im;
        mtl_pool_add(im, GB);
        int bpool_token = 0, bobj_small = 0, bobj_mega = 0, bobj_whole = 0;

        // Render target + shader that writes vertex_id and base_instance into the single-pixel RGBA32Uint attachment so we can verify
        // GPU-written indirect arguments (count, instances, firstIndex, baseVertex, baseInstance) rendered the exact expected vertex.
        tex_t rt = {.magic = MAGIC('T', 'E', 'X', 0), .serial = 99920};
        rt.d = (nvn_texdesc){.target = 1, .format = NVN_FORMAT_RGBA32UI, .width = 1, .height = 1, .depth = 1, .levels = 1, .samples = 1};
        nvn_tex_layout(&rt.d, &rt.L);
        NSError *ierr = nil;
        id<MTLLibrary> ilib = [g_dev newLibraryWithSource:
            @"#include <metal_stdlib>\nusing namespace metal;\n"
            "struct VOut { float4 pos [[position]]; uint4 val [[flat]]; float ps [[point_size]]; };\n"
            "vertex VOut v(uint vid [[vertex_id]], uint iid [[instance_id]]) {\n"
            "    VOut o; o.pos = float4(0.0, 0.0, 0.0, 1.0); o.ps = 1.0; o.val = uint4(vid, iid, 0x4250u, 1u); return o;\n"
            "}\n"
            "fragment uint4 f(VOut in [[stage_in]]) { return in.val; }\n"
            options:nil error:&ierr];
        prog_t ipg = {.serial = 99921};
        NvProg *ipr = [NvProg new]; ipr->sh[0] = [NvShader new]; ipr->sh[1] = [NvShader new];
        ipr->sh[0]->fn = [ilib newFunctionWithName:@"v"]; ipr->sh[0]->stage = 0;
        ipr->sh[1]->fn = [ilib newFunctionWithName:@"f"]; ipr->sh[1]->stage = 1;
        ipr->sh[1]->rf.color_known = 1; ipr->sh[1]->rf.color_mask = 1;
        serial_put(ipg.serial, ipr);
        CHECK("indirect test shaders compile", ipr->sh[0]->fn != nil && ipr->sh[1]->fn != nil);

        // Seed an earlier chunk so big_pool has has_chunks == 1 (realistic mid-gameplay state).
        (void)look(ib + 32 * MB, 4096);
        uint64_t idx_addr = ib + 100 * MB;
        uint64_t ind_addr = ib + 120 * MB;
        uint64_t src_addr = ib + 124 * MB;
        uint16_t *ix = (uint16_t *)(uintptr_t)idx_addr;
        for (int k = 0; k < 16; k++) ix[k] = (uint16_t)(10 + k);   // ix[4] == 14

        // --- Tier 1: live bounded NVNbuffer in g_bbuf bounds MTL_LEN_UNKNOWN on all devices without GPU waits ---
        g_big_ind_resolve_force = 0;
        mtl_bbuf_add(&bobj_small, &bpool_token, im + 100 * MB, 64 * 1024);
        big_prepare_addr(idx_addr, "indirect index buffer");
        CHECK("Tier 1: big_prepare_addr skips promotion when g_bbuf bounds addr", !g_big[big_of(idx_addr)].full);
        void *mb1 = NULL; uint64_t mo1 = 0, g1 = 0;
        CHECK("Tier 1: MTL_LEN_UNKNOWN resolves a bounded chunk instead of whole pool",
              mtl_gpu_addr(idx_addr, MTL_LEN_UNKNOWN, &mb1, &mo1, &g1) &&
              ((__bridge id<MTLBuffer>)mb1).length < GB && !g_big[big_of(idx_addr)].full);
        CHECK("Tier 1: bounded MTL_LEN_UNKNOWN hits pc_get inside NVNbuffer and misses outside it",
              pc_get(idx_addr + 16, MTL_LEN_UNKNOWN) != NULL && pc_get(idx_addr + 128 * 1024, MTL_LEN_UNKNOWN) == NULL);

        // DrawElementsIndirect on the g_bbuf-bounded index buffer must emit with zero promotion and zero mdi_wait().
        uint32_t rec1[5] = {1, 1, 4, 3, 2};   // 1 point at ix[4]=14 + base_vertex 3 = vid 17, instance 2
        memcpy((void *)(uintptr_t)ind_addr, rec1, sizeof rec1);
        state_reset(); memset(&R, 0, sizeof R);
        S.prog = &ipg; R.rt.n = 1; R.rt.color[0] = &rt; R.has_rt = 1; R.clear_c[0] = 1;
        mtl_sub_begin();
        uint64_t waits0 = g_mdi_waits, mdraws0 = g_cm_mdraws;
        p_draw_idx di1 = {.prim = NVN_DRAW_PRIMITIVE_POINTS, .itype = 1, .ibuf = idx_addr, .ind = ind_addr};
        draw(NULL, &di1);
        CHECK("Tier 1: DrawElementsIndirect stays chunked with zero GPU waits",
              g_cm_mdraws == mdraws0 + 1 && g_mdi_waits == waits0 && !g_big[big_of(idx_addr)].full);
        finish();
        {
            id<MTLTexture> rtex = tex_mtl(&rt);
            uint32_t px[4] = {0};
            id<MTLBuffer> rbuf = [g_dev newBufferWithLength:16 options:MTLResourceStorageModeShared];
            id<MTLCommandBuffer> rcb = q_cb(); id<MTLBlitCommandEncoder> rce = [rcb blitCommandEncoder];
            [rce copyFromTexture:rtex sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(1, 1, 1) toBuffer:rbuf destinationOffset:0 destinationBytesPerRow:16 destinationBytesPerImage:16];
            [rce endEncoding]; [rcb commit]; [rcb waitUntilCompleted];
            memcpy(px, rbuf.contents, sizeof px);
            CHECK("Tier 1: DrawElementsIndirect rendered expected vertex_id and base_instance", px[0] == 17 && px[1] == 2 && px[2] == 0x4250u);
        }
        // Finalizing bobj_small invalidates its cached MTL_LEN_UNKNOWN entry.
        mtl_bbuf_del(&bobj_small);
        CHECK("Tier 1: mtl_bbuf_del invalidates cached MTL_LEN_UNKNOWN entry", pc_get(idx_addr + 16, MTL_LEN_UNKNOWN) == NULL);

        // Whole-pool NVNbuffer must not pretend to bound below the whole pool.
        mtl_bbuf_add(&bobj_whole, &bpool_token, im, GB);
        uintptr_t tlo = 0, thi = 0;
        CHECK("Tier 1: whole-pool NVNbuffer does not narrow big_bbuf_bound", !big_bbuf_bound(idx_addr, ib, ib + GB, &tlo, &thi));
        mtl_bbuf_drop_pool(&bpool_token);
        CHECK("Tier 1: mtl_bbuf_drop_pool removes pool entries", atomic_load(&g_bbuf_n) == 0);

        // --- Tier 2: small_working_set (< 6 GiB) resolves raw-address & giant-NVNbuffer DrawElementsIndirect from di->ind ---
        g_big_ind_resolve_force = 1;
        // Also test with a giant > BIG_IND_BBUF_MAX (128 MB) mega-buffer: Tier 2 must still resolve from di->ind instead of wiring 128+ MB.
        mtl_bbuf_add(&bobj_mega, &bpool_token, im + 100 * MB, 128 * MB);
        CHECK("Tier 2: giant mega-buffer (> 64 MB) triggers indirect-record resolution", big_ind_should_resolve(idx_addr));

        // 2a: GPU-written empty indirect record (count=0) skips draw and makes no new chunk or promotion.
        state_reset(); memset(&R, 0, sizeof R);
        S.prog = &ipg; R.rt.n = 1; R.rt.color[0] = &rt; R.has_rt = 1; R.clear_c[0] = 1;
        mtl_sub_begin();
        uint64_t idx_far = ib + 500 * MB;
        uint16_t *ix_far = (uint16_t *)(uintptr_t)idx_far;
        for (int k = 0; k < 16; k++) ix_far[k] = (uint16_t)(30 + k);
        mtl_sub_fill(ind_addr, 20, 0);   // GPU clears indirect record to zeros
        int np_before_empty = g_npool;
        uint64_t mdraws_e = g_cm_mdraws;
        p_draw_idx di_empty = {.prim = NVN_DRAW_PRIMITIVE_POINTS, .itype = 1, .ibuf = idx_far, .ind = ind_addr};
        draw(NULL, &di_empty);
        CHECK("Tier 2: GPU-written count=0 indirect draw skips without creating chunk or promoting",
              g_cm_mdraws == mdraws_e && g_npool == np_before_empty && !g_big[big_of(idx_far)].full);

        // 2b: GPU copy writes non-empty indirect record {1, 1, 5, 2, 7} -> ix_far[5]=35 + bv 2 = vid 37, bi 7;
        //     second indirect draw in the same GPU write epoch reuses the drain with zero extra mdi_wait().
        uint32_t rec2[5] = {1, 1, 5, 2, 7};
        memcpy((void *)(uintptr_t)src_addr, rec2, sizeof rec2);
        memset((void *)(uintptr_t)ind_addr, 0, 20);   // stale zeros on CPU before GPU copy runs
        mtl_sub_copy(src_addr, ind_addr, 20);
        uint64_t waits_before = g_mdi_waits, mdraws_b = g_cm_mdraws;
        draw(NULL, &di_empty);
        uint64_t waits_after1 = g_mdi_waits;
        CHECK("Tier 2: GPU-written non-empty indirect draw emits via bounded chunk without promoting",
              g_cm_mdraws == mdraws_b + 1 && waits_after1 == waits_before + 1 && !g_big[big_of(idx_far)].full);
        draw(NULL, &di_empty);
        CHECK("Tier 2: second indirect draw in same GPU write epoch performs zero extra GPU waits",
              g_cm_mdraws == mdraws_b + 2 && g_mdi_waits == waits_after1 && !g_big[big_of(idx_far)].full);
        finish();
        {
            id<MTLTexture> rtex = tex_mtl(&rt);
            uint32_t px[4] = {0};
            id<MTLBuffer> rbuf = [g_dev newBufferWithLength:16 options:MTLResourceStorageModeShared];
            id<MTLCommandBuffer> rcb = q_cb(); id<MTLBlitCommandEncoder> rce = [rcb blitCommandEncoder];
            [rce copyFromTexture:rtex sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(1, 1, 1) toBuffer:rbuf destinationOffset:0 destinationBytesPerRow:16 destinationBytesPerImage:16];
            [rce endEncoding]; [rcb commit]; [rcb waitUntilCompleted];
            memcpy(px, rbuf.contents, sizeof px);
            CHECK("Tier 2: GPU-written indirect draw rendered expected vertex_id and base_instance", px[0] == 37 && px[1] == 7 && px[2] == 0x4250u);
        }

        // Cleanup + verify pool teardown drops remaining g_bbuf entries cleanly.
        g_big_ind_resolve_force = -1;
        state_reset(); memset(&R, 0, sizeof R); mtl_tex_release(&rt);
        mtl_pool_del(im); mtl_drain();
        CHECK("Tier 1/2 cleanup: pool removal drops g_bbuf entries", atomic_load(&g_bbuf_n) == 0 && g_nbig == 0);
        munmap(im, GB);
    }
    // NVN size=0 storage buffers (NVN_RB_SBUFP) bind as live unbounded storage buffers across both encode_args_slow and encode_args_full,
    // while size=0 uniform buffers (NVN_RB_UBOP) bind dummy_buf() without promoting chunked pools (issue #4003).
    {
        NSError *err = nil;
        id<MTLLibrary> slib = [g_dev newLibraryWithSource:
            @"#include <metal_stdlib>\nusing namespace metal;\n"
            "struct S0Args { device uint *out [[id(0)]]; constant uint *ubo [[id(1)]]; };\n"
            "kernel void wr_s0(constant S0Args &a [[buffer(0)]]) { a.out[0] = 0x40030001u ^ a.ubo[0]; a.out[1024] = 0x40030002u; }\n"
            "kernel void wr_far(constant S0Args &a [[buffer(0)]]) { a.out[0] = 0x40030003u ^ a.ubo[0]; a.out[(96u * 1024u * 1024u) / 4u] = 0x40030004u; }\n"
            options:nil error:&err];
        id<MTLFunction> fn_s0 = slib ? [slib newFunctionWithName:@"wr_s0"] : nil;
        id<MTLFunction> fn_far = slib ? [slib newFunctionWithName:@"wr_far"] : nil;
        CHECK("size=0 SBUFP test kernels compile", fn_s0 != nil && fn_far != nil);
        if (fn_s0 && fn_far) {
            size_t page = (size_t)getpagesize();
            uint32_t *smem = NULL;
            if (posix_memalign((void **)&smem, page, 64 * 1024)) abort();
            memset(smem, 0, 64 * 1024);
            smem[0] = 0xdeadbeefu;   // UBO address points here with size=0; shader must read 0 from dummy_buf
            mtl_pool_add(smem, 64 * 1024);
            uint64_t sb_addr = (uint64_t)(uintptr_t)(smem + 64);

            NvShader *cs = [NvShader new];
            snprintf(cs->key, sizeof cs->key, "4003000000000001");
            cs->stage = 5; cs->fn = fn_s0; cs->ae = [fn_s0 newArgumentEncoderWithBufferIndex:0];
            cs->rf.tg[0] = cs->rf.tg[1] = cs->rf.tg[2] = 1;
            cs->rf.nb = 2;
            cs->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 0};
            cs->rf.b[1] = (nvn_rbind){.kind = NVN_RB_UBOP, .reg = 1, .aid = 1};
            NvProg *prog = [NvProg new]; prog->sh[5] = cs;
            prog_t pg = {.serial = 99751}; serial_put(pg.serial, prog);
            p_dispatch one = {.x = 1, .y = 1, .z = 1};

            mtl_sub_begin(); state_reset(); memset(&R, 0, sizeof R);
            S.cprog = &pg;
            S.ssbo[5][0] = (p_bind_buf){.addr = sb_addr, .size = 0};
            S.ubo[5][1] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)smem, .size = 0};
            dispatch(&one);
            CHECK("size=0 SBUFP write recorded in sbw", sbw_hits_exact(sb_addr, sb_addr + 4096));
            uint64_t patch0 = g_stat_args_patch;
            S.ssbo[5][0] = (p_bind_buf){.addr = sb_addr + 16, .size = 0};
            g_args_gen[5]++; g_ssbo_sgen[5][0]++;
            g_args_geo_only = 1;
            dispatch(&one);
            g_args_geo_only = 0;
            CHECK("second size=0 SBUFP dispatch uses encode_args_full", g_stat_args_patch > patch0);
            finish(); mtl_drain();
            CHECK("encode_args_slow: size=0 SBUFP writes guest memory while size=0 UBOP reads zero",
                  smem[64] == 0x40030001u && smem[64 + 1024] == 0x40030002u);
            CHECK("encode_args_full: shifted size=0 SBUFP writes guest memory",
                  smem[68] == 0x40030001u && smem[68 + 1024] == 0x40030002u);

            // Chunked 1 GB pool: size=0 UBOP must not promote; size=0 SBUFP must pre-promote cleanly via big_prepare_shader and reach 96 MB past addr.
            uint8_t *cm = mmap(NULL, GB, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
            if (cm == MAP_FAILED) abort();
            uint64_t cb = (uint64_t)(uintptr_t)cm;
            mtl_pool_add(cm, GB);
            __weak id<MTLBuffer> weak_prev = nil;
            @autoreleasepool {
                id<MTLBuffer> prev = look(cb + 64 * MB, 64);
                weak_prev = prev;
                prev = nil;
            }
            mtl_sub_begin(); state_reset(); memset(&R, 0, sizeof R);
            S.cprog = &pg;
            S.ssbo[5][0] = (p_bind_buf){.addr = sb_addr, .size = 64};
            S.ubo[5][1] = (p_bind_buf){.addr = cb + 300 * MB, .size = 0};
            dispatch(&one);
            finish(); mtl_drain();
            CHECK("size=0 UBOP dispatch into chunked pool does not promote", !g_big[big_of(cb + 64 * MB)].full);

            NvShader *cs_far = [NvShader new];
            snprintf(cs_far->key, sizeof cs_far->key, "4003000000000002");
            cs_far->stage = 5; cs_far->fn = fn_far; cs_far->ae = [fn_far newArgumentEncoderWithBufferIndex:0];
            cs_far->rf.tg[0] = cs_far->rf.tg[1] = cs_far->rf.tg[2] = 1;
            cs_far->rf.nb = 2;
            cs_far->rf.b[0] = (nvn_rbind){.kind = NVN_RB_SBUFP, .rw = 1, .reg = 0, .aid = 0};
            cs_far->rf.b[1] = (nvn_rbind){.kind = NVN_RB_UBOP, .reg = 1, .aid = 1};
            prog->sh[5] = cs_far;
            mtl_sub_begin(); state_reset(); memset(&R, 0, sizeof R);
            S.cprog = &pg;
            S.ssbo[5][0] = (p_bind_buf){.addr = cb + 100 * MB, .size = 0};
            S.ubo[5][1] = (p_bind_buf){.addr = (uint64_t)(uintptr_t)smem, .size = 0};
            dispatch(&one);
            CHECK("size=0 SBUFP dispatch pre-promotes chunked pool and retires old chunk",
                  g_big[big_of(cb + 100 * MB)].full > 0 && weak_prev == nil);
            finish(); mtl_drain();
            uint32_t w0 = 0, wfar = 0;
            memcpy(&w0, cm + 100 * MB, 4);
            memcpy(&wfar, cm + 196 * MB, 4);
            CHECK("size=0 SBUFP dispatch writes 96 MB past addr on promoted pool",
                  w0 == 0x40030003u && wfar == 0x40030004u);

            mtl_pool_del(cm); mtl_pool_del(smem); mtl_drain();
            munmap(cm, GB); free(smem);
        }
    }
    // A buffer made while any of its pages is write-protected (nvn_dirty_protect: a packaged texture's upload, an index range) drops every GPU write through it, with no error, even to pages
    // never protected (issue #1591). Each kind of zero-copy buffer over pool memory, made over a protected page, must still take the GPU's writes
    {
        uint8_t *wp = mmap(NULL, GB, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0); if (wp == MAP_FAILED) abort();
        uint64_t wb = (uint64_t)(uintptr_t)wp;
        mtl_pool_add(wp, GB); nvn_dirty_add_range(wp, GB);
        uint64_t tst = nvn_dirty_now(); nvn_dirty_protect(wp + 40 * MB, 4096);   // a texture's page in the stride the lookup below makes a chunk for
        CHECK("a new chunk over a protected page takes GPU writes", gpu_fill_ok(wb + 41 * MB, 4096, 0x5a));
        CHECK("the chunk does not make the texture's page written: it is not read again", !nvn_dirty_since(wp + 40 * MB, 4096, tst));
        (void)look(wb + 200 * MB, 64);   // a short chunk, made over writable pages
        nvn_dirty_protect(wp + 220 * MB, 4096);   // then a page past its end is protected, and a longer lookup lengthens it over that page
        CHECK("a lengthened chunk over a protected page takes GPU writes", gpu_fill_ok(wb + 200 * MB, 32 * MB, 0x6b));
        // Storage the GPU wrote (render targets in a CPU-visible pool, mtl_tex_gpu_written) is protected too. A chunk made over it must not make it the CPU's, which would take its textures
        // from guest memory the GPU never wrote (PR #1604); storage the CPU wrote since stays the CPU's
        {
            pool_t wpool = {.magic = MAGIC('P', 'O', 'O', 'L'), .mem = wp, .size = GB, .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
            tex_t gt = {.magic = MAGIC('T', 'E', 'X', 0), .has_layout = 1, .pool = &wpool, .mem = wp + 400 * MB}, ct = gt;
            gt.L.size = ct.L.size = 4 * MB; ct.mem = wp + 440 * MB;
            uintptr_t g0 = (uintptr_t)gt.mem, c0 = (uintptr_t)ct.mem;
            mtl_tex_gpu_written(&gt); mtl_tex_gpu_written(&ct);
            dm_guest_write_prepare(ct.mem + MB, 4096); ct.mem[MB] = 1;   // the CPU writes the second after the GPU did
            CHECK("GPU-written storage: the GPU's", gws_owned(g0, g0 + 4 * MB));
            CHECK("written by the CPU since: the CPU's", !gws_owned(c0, c0 + 4 * MB));
            CHECK("a chunk over both takes GPU writes", gpu_fill_ok(wb + 400 * MB, 60 * MB, 0x4e));
            CHECK("GPU-written storage stays the GPU's once the chunk is made", gws_owned(g0, g0 + 4 * MB));
            CHECK("storage the CPU wrote stays the CPU's", !gws_owned(c0, c0 + 4 * MB));
            dm_guest_write_prepare(gt.mem + MB, 4096); gt.mem[MB] = 1;
            CHECK("protected again: a CPU write makes it the CPU's", !gws_owned(g0, g0 + 4 * MB));
        }
        nvn_dirty_protect(wp + 600 * MB, 4096);
        mtl_pool_addressed(wp + 700 * MB, 4096);
        mtl_sub_begin(); CHECK("pool table over the protected pool", gmem_map_gpu() != 0); finish();
        CHECK("the whole-pool buffer over a protected page takes GPU writes", look(wb + 700 * MB, 4096).length == GB && gpu_fill_ok(wb + 700 * MB, 4096, 0x7c));
        // Pools are 4 KB aligned and buffers whole host pages: a pool made after its neighbour's texture protected the page they share
        uint8_t *two = mmap(NULL, 4 * MB, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0); if (two == MAP_FAILED) abort();
        size_t pg = (size_t)getpagesize(), half = pg + 4096;
        mtl_pool_add(two, half); nvn_dirty_add_range(two, half);
        uint64_t st = nvn_dirty_now(); nvn_dirty_protect(two + pg, 4096);   // the first pool's last page, which the second pool starts in
        mtl_pool_add(two + half, 2 * MB); nvn_dirty_add_range(two + half, 2 * MB);
        CHECK("a pool made over its neighbour's protected page takes GPU writes", gpu_fill_ok((uint64_t)(uintptr_t)(two + half + MB), 4096, 0x8d));
        CHECK("the page opened for the buffer does not count as written", !nvn_dirty_since(two + pg, 4096, st));
        dm_guest_write_prepare(two + pg, 4096); two[pg] = 1;   // protected again: tracked as before (a host write; the test has no fault handler for a CPU one)
        CHECK("protected again: a write is seen", nvn_dirty_since(two + pg, 4096, st));
        nvn_dirty_remove_range(two + half); mtl_pool_del(two + half); nvn_dirty_remove_range(two); mtl_pool_del(two);
        nvn_dirty_remove_range(wp); mtl_pool_del(wp); mtl_drain();
    }
    printf("t_pool_chunks: %d checks, %d failed\n", checks, failed); return failed != 0;
}}
