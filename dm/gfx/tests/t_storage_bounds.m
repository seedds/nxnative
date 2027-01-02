// Storage bounds (GitHub issue #2618): a storage buffer the shader takes by address from a game uniform slot or the push constants (SBUFU / SBUFQ) has no size, and on the console the
// shader reads the GPU's page table as far as it indexes, an unmapped page reading 0. The host binds the Metal buffer that holds the address (mtl_gpu_addr) and gives the shader the
// memory bound there in its length table (nvn_mtl.m sblen_put, dmsh_abi.h DMSH_SBLEN_BANK): the words readable before the address and in all. The kernels below do what a translated
// shader does with them (Instructions.cs TryGetBoundedStoragePointer: in = idx + before < total, unsigned; a load reads word 0 and gives 0 outside, as a select (dmsh_rewrite.select_guards), a store or an
// atomic is skipped).
// Cases: an address inside an ordinary pool (words before it readable too, nothing past the pool), PRAGMATA's hangar binding (a 1 MB sparse pool with one 0x30000-byte run mapped at its
// base, read 0x50000 bytes: the run, then zeros where its GI voxeliser ef4ad01151918469 read other memory), and a dummy binding (nothing readable). Runs under Metal validation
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

enum { SLOT = 3, POOL = 64u << 10, AT = 0x1000, VPOOL = 1u << 20, RUN = 0x30000, READ = 0x50000 };
static const char *kSource =
    "#include <metal_stdlib>\nusing namespace metal;\n"
    "struct L { uint4 m[48]; };\n"
    // the translator's comparison for storage slot 3: its words at u32 6 and 7 of the table
    "static bool inside(constant L &t, int idx) { return (uint(idx) + t.m[1].z) < t.m[1].w; }\n"
    "kernel void rd(device uint *buf [[buffer(0)]], constant L &t [[buffer(1)]], constant int &first [[buffer(2)]], device uint *out [[buffer(3)]], uint i [[thread_position_in_grid]]) {\n"
    "    int idx = first + int(i); bool in = inside(t, idx);\n"
    "    out[i] = select(0u, buf[in ? idx : 0], in);\n"   // as dmsh_rewrite.select_guards writes the translator's read
    "}\n"
    "kernel void wr(device uint *buf [[buffer(0)]], constant L &t [[buffer(1)]], constant int *idxs [[buffer(2)]], uint i [[thread_position_in_grid]]) {\n"
    "    int idx = idxs[i]; bool in = inside(t, idx);\n"
    "    if (in) buf[in ? idx : 0] = 0xC0DE0000u + i;\n"
    "}\n"
    "kernel void at(device uint *buf [[buffer(0)]], constant L &t [[buffer(1)]], constant int *idxs [[buffer(2)]], device uint *out [[buffer(3)]], uint i [[thread_position_in_grid]]) {\n"
    "    int idx = idxs[i]; bool in = inside(t, idx); uint r;\n"
    "    if (in) r = atomic_fetch_add_explicit((device atomic_uint *)&buf[in ? idx : 0], 1u, memory_order_relaxed); else r = 0u;\n"
    "    out[i] = r;\n"
    "}\n"
    "kernel void sparse(device uint *buf [[buffer(0)]], constant L &t [[buffer(1)]], constant uint *idxs [[buffer(2)]], device uint2 *out [[buffer(3)]], uint i [[thread_position_in_grid]]) {\n"
    "    uint idx = idxs[i]; bool in = inside(t, int(idx));\n"
    "    uint4 b = t.m[19];\n"
    "    device uint *word = in ? &buf[idx] : nullptr;\n"
    "    if (!in && idx < b.w) {\n"
    "        uint at = idx + b.z;\n"
    "        ulong page = reinterpret_cast<device ulong *>(as_type<ulong>(b.xy))[at >> 10];\n"
    "        if (page) word = reinterpret_cast<device uint *>(page) + (at & 1023);\n"
    "    }\n"
    "    if (!word) { out[i] = uint2(0); return; }\n"
    "    uint old = *word; *word = old + 1;\n"
    "    out[i] = uint2(old, atomic_fetch_add_explicit((device atomic_uint *)word, 2u, memory_order_relaxed));\n"
    "}\n";

static int count_span_entries(void) {
    int c = 0;
    os_unfair_lock_lock(&g_mu);
    for (int i = 0; i < g_npool; i++) if (g_pools[i].reach == REACH_SPAN) c++;
    os_unfair_lock_unlock(&g_mu);
    return c;
}
static id<MTLLibrary> g_lib;
static id<MTLComputePipelineState> kernel_named(NSString *name) {
    NSError *error = nil; id<MTLFunction> fn = [g_lib newFunctionWithName:name];
    id<MTLComputePipelineState> pso = fn ? [g_dev newComputePipelineStateWithFunction:fn error:&error] : nil;
    if (!pso) fprintf(stderr, "%s: %s\n", name.UTF8String, error.localizedDescription.UTF8String);
    return pso;
}
// As in encode_args, an address alone asks for unknown length. A sized binding across a hole binds the contiguous prefix directly.
typedef struct { id<MTLBuffer> buf; uint64_t off; id<MTLBuffer> table, pages, later, later2; uint32_t before, total; } binding;
static binding bind_span(uint64_t addr, uint64_t size, uint64_t later) {
    binding b = {0}; void *mb; uint64_t mo, gpu;
    uint32_t t[DMSH_SBLEN_BYTES / sizeof(uint32_t)] = {0};
    nvn_rbind rb = {.kind = size ? NVN_RB_SBUFP : NVN_RB_SBUFQ, .sbx = SLOT + 1};
    uint64_t len = size ? size : MTL_LEN_UNKNOWN, lo, hi;
    if (size && mtl_pool_span(addr, &lo, &hi)) len = MIN(size, hi - addr);
    if (addr && mtl_gpu_addr(addr, len, &mb, &mo, &gpu)) { b.buf = (__bridge id<MTLBuffer>)mb; b.off = mo; sblen_put(t, &rb, b.buf, mo); }
    else { b.buf = dummy_buf(); b.off = 0; sblen_put(t, &rb, nil, 0); }
    b.before = t[2 * SLOT]; b.total = t[2 * SLOT + 1];
    if (sbuf_sparse(t, &rb, addr, size, (b.total - b.before) * 4ull)) {
        uint32_t *words = t + 2 * DMSH_SBLEN_SLOTS + 4 * SLOT;
        uint64_t address = words[0] | (uint64_t)words[1] << 32;
        for (int i = 0; i < SBUF_MAPS; i++) if (g_sbuf_maps[i].pages.gpuAddress == address) b.pages = g_sbuf_maps[i].pages;
    }
    if (later && mtl_addr(later, 4, &mb, &mo)) b.later = (__bridge id<MTLBuffer>)mb;
    b.table = [g_dev newBufferWithBytes:t length:sizeof t options:MTLResourceStorageModeShared];
    return b;
}
static binding bind_addr(uint64_t addr) { return bind_span(addr, 0, 0); }
static id<MTLBuffer> run_kernel(NSString *name, const binding *b, const void *arg, size_t arg_len, uint32_t n, size_t out_len) {
    id<MTLComputePipelineState> k = kernel_named(name); if (!k) return nil;
    id<MTLBuffer> out = out_len ? [g_dev newBufferWithLength:out_len options:MTLResourceStorageModeShared] : nil;
    id<MTLCommandBuffer> cmd = [g_q commandBuffer]; id<MTLComputeCommandEncoder> enc = [cmd computeCommandEncoder];
    [enc setComputePipelineState:k]; [enc setBuffer:b->buf offset:b->off atIndex:0]; [enc setBuffer:b->table offset:0 atIndex:1]; [enc setBytes:arg length:arg_len atIndex:2];
    if (out) [enc setBuffer:out offset:0 atIndex:3];
    if (b->pages) [enc useResource:b->pages usage:MTLResourceUsageRead];
    if (b->later) [enc useResource:b->later usage:MTLResourceUsageRead | MTLResourceUsageWrite];
    if (b->later2) [enc useResource:b->later2 usage:MTLResourceUsageRead | MTLResourceUsageWrite];
    [enc dispatchThreads:MTLSizeMake(n, 1, 1) threadsPerThreadgroup:MTLSizeMake(64, 1, 1)];
    [enc endEncoding]; [cmd commit]; [cmd waitUntilCompleted];
    CHECK("kernel completed", cmd.status == MTLCommandBufferStatusCompleted);
    return out;
}

int main(void) { @autoreleasepool {
    mtl_init();
    NSError *error = nil; g_lib = [g_dev newLibraryWithSource:@(kSource) options:nil error:&error];
    if (!g_lib) { fprintf(stderr, "%s\n", error.localizedDescription.UTF8String); return 1; }
    g_q = [g_dev newCommandQueue];

    // 1. An address 0x1000 into an ordinary 64 KB pool: 1,024 words before it and 15,360 from it are the pool's; one word further either way reads 0
    uint32_t *mem; if (posix_memalign((void **)&mem, (size_t)getpagesize(), POOL)) abort();
    for (uint32_t i = 0; i < POOL / 4; i++) mem[i] = 0x9e3779b9u * (i + 1);
    mtl_pool_add(mem, POOL);
    uint64_t a = (uint64_t)(uintptr_t)mem + AT;
    binding b = bind_addr(a);
    CHECK("the pool's buffer, at the address's offset", b.buf && b.off == AT && b.buf.length >= POOL);
    CHECK("words before the address: its offset in the buffer", b.before == AT / 4);
    CHECK("words in all: the buffer's", b.total == b.before + (uint32_t)((b.buf.length - AT) / 4));
    {   int first = -(int)(AT / 4) - 4; uint32_t n = POOL / 4 + 8;
        id<MTLBuffer> out = run_kernel(@"rd", &b, &first, sizeof first, n, n * 4);
        const uint32_t *o = out.contents; int in_ok = 1, out_ok = 1;
        for (uint32_t i = 0; i < n; i++) { int64_t w = (int64_t)first + i + AT / 4;   // the pool word this index reads
            if (w >= 0 && w < POOL / 4) in_ok &= o[i] == mem[w]; else out_ok &= o[i] == 0; }
        CHECK("every word of the pool, before the address and after it, reads as it is", in_ok);
        CHECK("a word before the pool or past its end reads 0", out_ok); }
    {   const int32_t idxs[] = {0, 5, -1, -(int)(AT / 4), -(int)(AT / 4) - 1, (int)((POOL - AT) / 4) - 1, (int)((POOL - AT) / 4), 0x7fffffff, (int)0x80000000};
        uint32_t keep[POOL / 4]; memcpy(keep, mem, POOL);
        run_kernel(@"wr", &b, idxs, sizeof idxs, sizeof idxs / 4, 0);
        int ok = 1;
        for (uint32_t i = 0; i < sizeof idxs / 4; i++) { int64_t w = (int64_t)idxs[i] + AT / 4;
            if (w >= 0 && w < POOL / 4) { ok &= mem[w] == 0xC0DE0000u + i; keep[w] = mem[w]; } }
        CHECK("a store inside lands on its word", ok);
        CHECK("nothing else in the pool is written: the stores outside it are skipped", !memcmp(keep, mem, POOL));
        memcpy(keep, mem, POOL);
        id<MTLBuffer> out = run_kernel(@"at", &b, idxs, sizeof idxs, sizeof idxs / 4, sizeof idxs);
        const uint32_t *o = out.contents; ok = 1; int zero = 1;
        for (uint32_t i = 0; i < sizeof idxs / 4; i++) { int64_t w = (int64_t)idxs[i] + AT / 4;
            if (w >= 0 && w < POOL / 4) { ok &= o[i] == keep[w] && mem[w] == keep[w] + 1; keep[w]++; } else zero &= o[i] == 0; }
        CHECK("an atomic inside gives the old word and adds to it", ok);
        CHECK("an atomic outside gives 0", zero);
        CHECK("and changes nothing", !memcmp(keep, mem, POOL)); }
    {   // Ordinary whole pool: mtl_lookup_why_ex reports whole_ord == 1 and sb_note_addr keeps dm_sb_fits fast.
        void *mb = NULL; uint64_t mo = 0, gpu = 0, blen = 0; int whole_ord = 0;
        int hit = mtl_lookup_why_ex((uint64_t)(uintptr_t)mem + AT, MTL_LEN_UNKNOWN, "t_storage_bounds ord", &mb, &mo, &gpu, &blen, &whole_ord);
        NvShader *sh = [NvShader new]; sh->rf.sblen = 1; sh->rf.sblen_fits = 1;
        nvn_rbind rbq = {.kind = NVN_RB_SBUFQ, .reg = 0, .sbx = 1};
        g_sb_flip = 0; sb_note_addr(sh, &rbq, (uint64_t)(uintptr_t)mem + AT, hit, whole_ord);
        CHECK("ordinary whole pool sets whole_ord and keeps sb_live == 0", hit && whole_ord == 1 && !sh->sb_live && !g_sb_flip);
        sb_note_addr(sh, &rbq, (uint64_t)(uintptr_t)mem + AT + 2, hit, whole_ord);
        CHECK("unaligned SBUFQ in ordinary pool latches sb_live", sh->sb_live && g_sb_flip);
    }
    mtl_pool_del(mem); free(mem);

    // 2. PRAGMATA's R53 hangar: a storage buffer at the base of a sparse pool with one run mapped there, read further than the run
    uint8_t *phys = mmap(NULL, VPOOL, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    CHECK("physical storage", phys != MAP_FAILED);
    for (uint32_t i = 0; i < VPOOL / 4; i++) ((uint32_t *)(void *)phys)[i] = 0x85ebca6bu * (i + 7);
    pool_t pp; pool_builder_t pb = {.mem = phys, .size = VPOOL, .flags = 0x18c};   // PHYSICAL | COMPRESSIBLE | GPU_NO_ACCESS | CPU_CACHED
    CHECK("physical pool initialize", h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pp, (const NVNmemoryPoolBuilder *)&pb));
    pool_t vp; pool_builder_t vb = {.size = VPOOL, .flags = 0x2a1};   // VIRTUAL | COMPRESSIBLE | GPU_CACHED | CPU_NO_ACCESS
    CHECK("virtual pool initialize", h_nvnMemoryPoolInitialize((NVNmemoryPool *)&vp, (const NVNmemoryPoolBuilder *)&vb));
    NVNbufferAddress base = h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&vp);   // an address taken first: the pool stays sparse
    map_req r = {.phys = (NVNmemoryPool *)&pp, .poff = 0, .voff = 0, .size = RUN};
    CHECK("map the run", h_nvnMemoryPoolMapVirtual((NVNmemoryPool *)&vp, 1, (const NVNmappingRequest *)&r));
    // This 1 MiB reservation can straddle a 4 MiB segment boundary. Both pieces still form one mapped range.
    int segments = 1 + (int)(vrun_seg_of(base, RUN - 1) - vrun_seg_of(base, 0));
    uint64_t lo, hi;
    CHECK("sparse, one contiguous run", vp.vmode == 2 && vp.vp && vp.vp->nrun == segments && mtl_pool_span(base, &lo, &hi) && lo == base && hi == base + RUN);
    binding s = bind_addr(base);
    CHECK("the run's buffer, from its start", s.buf && s.off == 0 && s.buf.length == RUN);
    CHECK("nothing before; the run's words in all", s.before == 0 && s.total == RUN / 4);
    {   // Sparse virtual pool with no NVNbuffer (raw pool address, issue #2618): whole_ord == 0 and sb_note_addr latches sb_live.
        void *mb = NULL; uint64_t mo = 0, gpu = 0, blen = 0; int whole_ord = 1;
        int hit = mtl_lookup_why_ex(base, MTL_LEN_UNKNOWN, "t_storage_bounds sparse", &mb, &mo, &gpu, &blen, &whole_ord);
        NvShader *sh = [NvShader new]; sh->rf.sblen = 1; sh->rf.sblen_fits = 1;
        nvn_rbind rbq = {.kind = NVN_RB_SBUFQ, .reg = 0, .sbx = 1};
        g_sb_flip = 0; sb_note_addr(sh, &rbq, base, hit, whole_ord);
        CHECK("sparse virtual pool clears whole_ord and latches sb_live", hit && whole_ord == 0 && sh->sb_live && g_sb_flip);
    }
    {   // Fully-backed NVNbuffer inside a virtual pool: whole_ord == 1 (including pc_get cache hit) and sb_live stays 0.
        buf_t bfull = {0}; buf_builder_t bb = {.pool = &vp, .off = 0x4000, .size = 0x8000};
        CHECK("init fully-backed virtual NVNbuffer", h_nvnBufferInitialize((NVNbuffer *)&bfull, (const NVNbufferBuilder *)&bb));
        uint64_t baddr = (uint64_t)h_nvnBufferGetAddress((const NVNbuffer *)&bfull);
        void *mb = NULL; uint64_t mo = 0, gpu = 0, blen = 0; int wo1 = 0, wo2 = 0;
        int hit1 = mtl_lookup_why_ex(baddr, MTL_LEN_UNKNOWN, "t_storage_bounds vbuf backed", &mb, &mo, &gpu, &blen, &wo1);
        int hit2 = mtl_lookup_why_ex(baddr + 0x100, MTL_LEN_UNKNOWN, "t_storage_bounds vbuf backed cached", &mb, &mo, &gpu, &blen, &wo2);
        NvShader *sh = [NvShader new]; sh->rf.sblen = 1; sh->rf.sblen_fits = 1;
        nvn_rbind rbq = {.kind = NVN_RB_SBUFQ, .reg = 0, .sbx = 1};
        g_sb_flip = 0; sb_note_addr(sh, &rbq, baddr, hit1, wo1);
        CHECK("fully-backed virtual NVNbuffer sets whole_ord on miss and cache hit and keeps sb_live == 0",
              hit1 && hit2 && wo1 == 1 && wo2 == 1 && !sh->sb_live && !g_sb_flip);

        // Overlapping partially-mapped sparse NVNbuffer (extends past mapped RUN into unmapped tail): fails closed to whole_ord == 0.
        buf_t bsparse = {0}; buf_builder_t bs = {.pool = &vp, .off = 0, .size = VPOOL};
        CHECK("init partially-mapped sparse NVNbuffer", h_nvnBufferInitialize((NVNbuffer *)&bsparse, (const NVNbufferBuilder *)&bs));
        int wo3 = 1;
        int hit3 = mtl_lookup_why_ex(baddr, MTL_LEN_UNKNOWN, "t_storage_bounds vbuf sparse tail", &mb, &mo, &gpu, &blen, &wo3);
        nvn_rbind rbq2 = {.kind = NVN_RB_SBUFQ, .reg = 0, .sbx = 2};
        g_sb_flip = 0; sb_note_addr(sh, &rbq2, baddr, hit3, wo3);
        CHECK("partially-mapped sparse NVNbuffer clears whole_ord and latches only its sbx bit",
              hit3 && wo3 == 0 && sh->sb_live == 2u && g_sb_flip && sb_checked_need(NULL, sh) == 1 && sb_mask_for(sh, 1) == 0xFFFFFFFDu);
        h_nvnBufferFinalize((NVNbuffer *)&bsparse);

        // After removing the sparse buffer, fully-backed buffer restores whole_ord == 1; after finalizing it, raw pool returns whole_ord == 0.
        int wo4 = 0, wo5 = 1;
        int hit4 = mtl_lookup_why_ex(baddr, MTL_LEN_UNKNOWN, "t_storage_bounds vbuf restored", &mb, &mo, &gpu, &blen, &wo4);
        h_nvnBufferFinalize((NVNbuffer *)&bfull);
        int hit5 = mtl_lookup_why_ex(baddr, MTL_LEN_UNKNOWN, "t_storage_bounds vbuf gone", &mb, &mo, &gpu, &blen, &wo5);
        CHECK("g_vbuf_gen invalidates whole_ord on buffer add and finalize", hit4 && wo4 == 1 && hit5 && wo5 == 0);
    }
    {   int first = -4; uint32_t n = READ / 4 + 4;
        id<MTLBuffer> out = run_kernel(@"rd", &s, &first, sizeof first, n, n * 4);
        const uint32_t *o = out.contents; int run_ok = 1, zeros = 1;
        for (uint32_t i = 0; i < n; i++) { int64_t w = (int64_t)first + i;
            if (w >= 0 && w < RUN / 4) run_ok &= o[i] == ((const uint32_t *)(const void *)phys)[w]; else zeros &= o[i] == 0; }
        CHECK("the mapped run reads the physical pages", run_ok);
        CHECK("past the run, where nothing is mapped, every word reads 0, as on the console", zeros); }
    // Fenyx's case: a storage buffer spans a gap and a later mapping.
    enum { LATER = 0x80000 };
    r.voff = LATER; r.poff = LATER;
    CHECK("map a later run", h_nvnMemoryPoolMapVirtual((NVNmemoryPool *)&vp, 1, (const NVNmappingRequest *)&r));
    uint32_t *backing = (uint32_t *)(void *)phys;
    binding span = bind_span(base, VPOOL, base + LATER);
    CHECK("the page table covers the later run", span.pages && span.later);
    CHECK("unchanged mappings reuse the page table", bind_span(base, VPOOL, base + LATER).pages == span.pages);
    const uint32_t indices[] = {0, RUN / 4, LATER / 4, VPOOL / 4, UINT32_MAX};
    uint32_t first = backing[0], later = backing[LATER / 4], gap = backing[RUN / 4];
    id<MTLBuffer> result = run_kernel(@"sparse", &span, indices, sizeof indices, 5, 10 * 4);
    const uint32_t *values = result.contents;
    CHECK("loads, stores and atomics reach both runs", values && values[0] == first && values[1] == first + 1 && backing[0] == first + 3 &&
          values[4] == later && values[5] == later + 1 && backing[LATER / 4] == later + 3);
    CHECK("the hole and out-of-range words read zero and drop writes", values && values[2] == 0 && values[3] == 0 && values[6] == 0 && values[7] == 0 &&
          values[8] == 0 && values[9] == 0 && backing[RUN / 4] == gap);
    binding hole = bind_span(base + RUN, VPOOL - RUN, base + LATER);
    CHECK("a binding can start in an unmapped page", !hole.total && hole.pages);
    uint32_t from_hole = (LATER - RUN) / 4;
    result = run_kernel(@"sparse", &hole, &from_hole, sizeof from_hole, 1, 8);
    CHECK("a binding starting in a hole can reach a later mapping", result && ((uint32_t *)result.contents)[0] == later + 3);
    r.phys = NULL;
    CHECK("unmap the later run", h_nvnMemoryPoolMapVirtual((NVNmemoryPool *)&vp, 1, (const NVNmappingRequest *)&r));
    CHECK("the latest table excludes unmapped pages", !bind_span(base, VPOOL, base + LATER).pages);

    if (getpagesize() > 0x1000) {
        enum { PAGE_VIRTUAL = RUN + 0x1000, PAGE_PHYSICAL = RUN + 0x8000 };
        map_req page = {.phys = (NVNmemoryPool *)&pp, .poff = PAGE_PHYSICAL, .voff = PAGE_VIRTUAL, .size = 0x1000};
        CHECK("map a 4 KiB page without a native alias", h_nvnMemoryPoolMapVirtual((NVNmemoryPool *)&vp, 1, (const NVNmappingRequest *)&page) &&
              !mtl_addr_known(base + PAGE_VIRTUAL, 4));
        const p_bind_buf words = {.addr = base, .size = VPOOL};
        mtl_sub_begin();
        storage_initial_store(&words, (PAGE_VIRTUAL + 4) / 4, 0x12345678u);
        storage_initial_store(&words, RUN / 4, 0xffffffffu);
        mtl_sub_commit(); mtl_finish();
        CHECK("the dispatch's initial store reaches the page-table mapping", backing[PAGE_PHYSICAL / 4 + 1] == 0x12345678u);
        CHECK("the initial store to a hole changes nothing", backing[RUN / 4] == gap);
    }
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&vp); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pp);

    // 2b. Deterministic cross-4 MiB-boundary case: sbuf_sparse must resolve each 4 MiB segment directly without
    //     creating a REACH_SPAN or advancing g_pool_gen, so unchanged mappings immediately reuse the page table.
    {   enum { SEG = VRUN_SEG, VPOOL8 = 2 * SEG, CROSS_OFF = SEG - 0x10000, CROSS_LEN = 0x20000 };
        uint8_t *phys8 = mmap(NULL, VPOOL8, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
        CHECK("cross-segment physical storage", phys8 != MAP_FAILED);
        uint32_t *backing8 = (uint32_t *)(void *)phys8;
        for (uint32_t i = 0; i < VPOOL8 / 4; i++) backing8[i] = 0x27d4eb2du * (i + 3);
        pool_t pp8, vp8;
        pool_builder_t pb8 = {.mem = phys8, .size = VPOOL8, .flags = 0x18c};
        pool_builder_t vb8 = {.size = VPOOL8, .flags = 0x2a1};
        CHECK("cross-segment pools initialize", h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pp8, (const NVNmemoryPoolBuilder *)&pb8) &&
              h_nvnMemoryPoolInitialize((NVNmemoryPool *)&vp8, (const NVNmemoryPoolBuilder *)&vb8));
        NVNbufferAddress base8 = h_nvnMemoryPoolGetBufferAddress((const NVNmemoryPool *)&vp8);
        CHECK("8 MiB virtual reservation aligns to 4 MiB segment", base8 && !(base8 & (SEG - 1)));
        map_req m0 = {.phys = (NVNmemoryPool *)&pp8, .poff = 0, .voff = 0, .size = RUN};
        map_req m1 = {.phys = (NVNmemoryPool *)&pp8, .poff = CROSS_OFF, .voff = CROSS_OFF, .size = CROSS_LEN};
        CHECK("map initial and cross-segment later runs", h_nvnMemoryPoolMapVirtual((NVNmemoryPool *)&vp8, 1, (const NVNmappingRequest *)&m0) &&
              h_nvnMemoryPoolMapVirtual((NVNmemoryPool *)&vp8, 1, (const NVNmappingRequest *)&m1));
        uint64_t clo = 0, chi = 0;
        CHECK("cross-segment later run splits into two segments with one contiguous span",
              vp8.vp && vp8.vp->nrun == 3 && mtl_pool_span(base8 + CROSS_OFF, &clo, &chi) &&
              clo == base8 + CROSS_OFF && chi == base8 + CROSS_OFF + CROSS_LEN);
        uint64_t pg0 = pool_gen_cur();
        int spans0 = count_span_entries();
        binding cross = bind_span(base8, VPOOL8, base8 + CROSS_OFF);
        void *mb2 = NULL; uint64_t mo2 = 0;
        if (mtl_addr(base8 + SEG, 4, &mb2, &mo2)) cross.later2 = (__bridge id<MTLBuffer>)mb2;
        CHECK("cross-segment page table keeps pool_gen and avoids REACH_SPAN",
              cross.pages && cross.later && cross.later2 && cross.later != cross.later2 &&
              pool_gen_cur() == pg0 && count_span_entries() == spans0);
        CHECK("cross-segment page table reuses immediately on next bind",
              bind_span(base8, VPOOL8, base8 + CROSS_OFF).pages == cross.pages);
        const uint32_t cidxs[] = {CROSS_OFF / 4, (SEG + 0x1000) / 4};
        uint32_t pre = backing8[CROSS_OFF / 4], post = backing8[(SEG + 0x1000) / 4];
        id<MTLBuffer> cres = run_kernel(@"sparse", &cross, cidxs, sizeof cidxs, 2, 4 * 4);
        const uint32_t *cv = cres.contents;
        CHECK("cross-segment page table reaches words on both sides of 4 MiB boundary",
              cv && cv[0] == pre && cv[1] == pre + 1 && backing8[CROSS_OFF / 4] == pre + 3 &&
              cv[2] == post && cv[3] == post + 1 && backing8[(SEG + 0x1000) / 4] == post + 3);
        binding dir = bind_addr(base8 + CROSS_OFF);
        CHECK("raw address at cross-segment run spans both segments",
              dir.buf && dir.off == 0 && dir.buf.length == CROSS_LEN && dir.before == 0 && dir.total == CROSS_LEN / 4);
        int first = 0;
        id<MTLBuffer> drd = run_kernel(@"rd", &dir, &first, sizeof first, CROSS_LEN / 4, CROSS_LEN);
        const uint32_t *do_w = drd.contents; int cross_rd_ok = 1;
        for (uint32_t i = 0; i < CROSS_LEN / 4; i++) cross_rd_ok &= do_w[i] == backing8[CROSS_OFF / 4 + i];
        CHECK("direct read across 4 MiB boundary matches physical pages", cross_rd_ok);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&vp8); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pp8);
        munmap(phys8, VPOOL8);
    }

    // 3. An address in no pool: the dummy, nothing readable
    binding d = bind_addr(0x7000000000ull);
    CHECK("an address in no pool: nothing readable", d.before == 0 && d.total == 0);
    {   int first = 0; id<MTLBuffer> out = run_kernel(@"rd", &d, &first, sizeof first, 64, 64 * 4);
        const uint32_t *o = out.contents; int zeros = 1; for (int i = 0; i < 64; i++) zeros &= o[i] == 0;
        CHECK("every word reads 0", zeros); }

    // 4. shader_load_z must clear rf.sblen_fits when the compiled MTLFunction lacks DMSH_SB_FITS_FC (so encode_args never skips
    //    sblen and binds zero_bank_gpu() against unconditional length-table checks, #4533), and keep it when DMSH_SB_FITS_FC is present.
    {   char tmpl[] = "/tmp/t_storage_bounds.XXXXXX";
        char *td = mkdtemp(tmpl);
        CHECK("mkdtemp for shader_load_z sblen_fits check", td != NULL);
        if (td) {
            NSString *dir = @(td);
            NSString *src = [NSString stringWithFormat:
                @"#include <metal_stdlib>\nusing namespace metal;\n"
                "constant uint dm_sb_fits [[function_constant(%u)]];\n"
                "constant uint dm_sb_fits_mask = is_function_constant_defined(dm_sb_fits) ? dm_sb_fits : 0u;\n"
                "struct _dm_sblen { uint4 _m0[1]; };\n"
                "struct spvDescriptorSetBuffer0 { device uint* s0 [[id(0)]]; constant _dm_sblen* c27 [[id(1)]]; };\n"
                "kernel void main_nofc(constant spvDescriptorSetBuffer0& a [[buffer(0)]]) {\n"
                "    if ((uint(0) + (*a.c27)._m0[0].x) < (*a.c27)._m0[0].y)\n"
                "        atomic_fetch_add_explicit((device atomic_uint*)a.s0, 1u, memory_order_relaxed);\n"
                "}\n"
                "kernel void main_withfc(constant spvDescriptorSetBuffer0& a [[buffer(0)]]) {\n"
                "    if ((((dm_sb_fits_mask & 1u) != 0u) || (uint(0) + (*a.c27)._m0[0].x) < (*a.c27)._m0[0].y))\n"
                "        atomic_fetch_add_explicit((device atomic_uint*)a.s0, 1u, memory_order_relaxed);\n"
                "}\n", (unsigned)DMSH_SB_FITS_FC];
            NSString *metal_path = [dir stringByAppendingPathComponent:@"sb.metal"];
            NSString *nofc_lib = [dir stringByAppendingPathComponent:@"sb_nofc.metallib"];
            NSString *withfc_lib = [dir stringByAppendingPathComponent:@"sb_withfc.metallib"];
            [src writeToFile:metal_path atomically:YES encoding:NSUTF8StringEncoding error:nil];
            NSTask *cc = [NSTask new];
            cc.executableURL = [NSURL fileURLWithPath:@"/usr/bin/xcrun"];
            cc.arguments = @[@"-sdk", @"macosx", @"metal", metal_path, @"-o", nofc_lib];
            NSError *ce = nil; int ok_cc = [cc launchAndReturnError:&ce];
            if (ok_cc) [cc waitUntilExit];
            CHECK("compile sblen_fits fixture metallib", ok_cc && cc.terminationStatus == 0);
            if (ok_cc && cc.terminationStatus == 0) {
                [NSFileManager.defaultManager copyItemAtPath:nofc_lib toPath:withfc_lib error:nil];
                NSArray *binds = @[
                    @{@"kind": @DMSH_KIND_SBUF, @"reg": @0, @"arg_id": @0, @"rw": @YES, @"sbx": @0, @"msl_name": @"s0"},
                    @{@"kind": @DMSH_KIND_SBLEN, @"arg_id": @1, @"msl_name": @"c27"},
                ];
                for (NSArray *pair in @[@[@"sb_nofc", @"main_nofc"], @[@"sb_withfc", @"main_withfc"]]) {
                    NSDictionary *meta = @{@"chain": @(DMSH_CHAIN), @"route": @"B", @"entry": pair[1], @"bindings": binds, @"vertex_inputs": @[]};
                    NSData *jd = [NSJSONSerialization dataWithJSONObject:meta options:0 error:nil];
                    [jd writeToFile:[dir stringByAppendingPathComponent:[pair[0] stringByAppendingString:@".json"]] atomically:YES];
                }
                NSString *saved_dir = g_msl_dir;
                g_msl_dir = dir;
                NvShader *sh_no = shader_load_z(@"sb_nofc", 2, 0, 0, 0);
                NvShader *sh_yes = shader_load_z(@"sb_withfc", 2, 0, 0, 0);
                g_msl_dir = saved_dir;
                CHECK("shader without dm_sb_fits clears rf.sblen_fits while keeping rf.sblen", sh_no && sh_no->rf.sblen == 1 && sh_no->rf.sblen_fits == 0);
                CHECK("shader with dm_sb_fits keeps rf.sblen_fits == 1", sh_yes && sh_yes->rf.sblen == 1 && sh_yes->rf.sblen_fits == 1);
                if (sh_no && sh_yes) {
                    uint32_t *pm; if (posix_memalign((void **)&pm, (size_t)getpagesize(), POOL)) abort();
                    memset(pm, 0, POOL); mtl_pool_add(pm, POOL);
                    uint32_t *c_no = pm + 16, *c_yes = pm + 32;
                    mtl_sub_begin();
                    id<MTL4ComputeCommandEncoder> enc = enc_c_begin();
                    S.ssbo[2][0] = (p_bind_buf){.stage = 2, .index = 0, .addr = (uint64_t)(uintptr_t)c_no, .size = 64};
                    args_dirty_all(); encode_args((id)enc, sh_no, 2, 0);
                    id<MTLComputePipelineState> p_no = geo_pso_for(sh_no, "t_storage_bounds nofc", 1, 0);
                    CHECK("nofc shader populates sblen instead of skipping", p_no && sh_no->ab_sblen_skipped == 0);
                    if (p_no) { enc_c_pso(enc, p_no); enc_c_dispatch(enc, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1)); }
                    S.ssbo[2][0] = (p_bind_buf){.stage = 2, .index = 0, .addr = (uint64_t)(uintptr_t)c_yes, .size = 64};
                    args_dirty_all(); encode_args((id)enc, sh_yes, 2, 0);
                    id<MTLComputePipelineState> p_yes = geo_pso_for(sh_yes, "t_storage_bounds withfc", 1, 0);
                    CHECK("withfc shader skips sblen and specializes dm_sb_fits", p_yes && sh_yes->ab_sblen_skipped == 1);
                    if (p_yes) { enc_c_pso(enc, p_yes); enc_c_dispatch(enc, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1)); }
                    enc_c_end(enc); mtl_sub_commit(); mtl_finish();
                    CHECK("nofc shader bounded atomic writes with populated sblen", *c_no == 1u);
                    CHECK("withfc shader bounded atomic writes with dm_sb_fits=0xFFFFFFFFu", *c_yes == 1u);
                    mtl_pool_del(pm); free(pm);
                }
            }
            [NSFileManager.defaultManager removeItemAtPath:dir error:nil];
        }
    }

    printf("t_storage_bounds: %d checks, %d failed\n", checks, failed);
    return failed != 0;
}}
