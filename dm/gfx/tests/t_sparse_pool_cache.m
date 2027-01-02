// Sparse mappings as notes (treg_sparse_notes): a mapping request that changes a sparse texture's pages, with no registration, serial change or CPU write, reaches the texture
// ID views, the pool tables and the handle tables at the next submission, and the GPU reads the newly mapped page; a request outside the texture notes nothing; serial changes
// while a sparse pool exists keep the pool tables. Physical page contents are literal colours. After the fixture of PR #1721 (NicholasDominici)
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
_Static_assert(DMSH_POOL_HEAD == 16, "the reader below takes the table head as 16 bytes");
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)
static void next_sub(void) { uint64_t f = mtl_sub_commit(); mtl_drain(); mtl_wait(f, 5000000000ull); defer_drain_wait(); mtl_sub_begin(); }   // what the submission retired is released, also by a completion handler still at it
// The pixel at (0, 0) of element `slot` of a resource-ID table, read on the GPU; then the next submission
static uint32_t gpu_read_at(uint64_t table_gpu, unsigned slot) {
    static id<MTLComputePipelineState> ps;
    if (!ps) {
        NSError *error = nil;
        id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\nstruct Pool { uint n, pad; ulong seen; texture2d<float> t[2]; };\n"
                              "kernel void read_pool(constant Pool &p [[buffer(0)]], device uint *out [[buffer(1)]]) { uint4 c = uint4(round(p.t[out[1]].read(uint2(0)) * 255.0f)); out[0] = c.x | (c.y << 8) | (c.z << 16) | (c.w << 24); }\n"
                                                     options:nil error:&error];
        id<MTLFunction> fn = [lib newFunctionWithName:@"read_pool"];
        ps = fn ? [g_dev newComputePipelineStateWithFunction:fn error:&error] : nil;
        CHECK(ps != nil, "the table reader compiles"); if (!ps) return 0;
    }
    uint32_t initial[2] = {0, slot};
    id<MTLBuffer> out = [g_dev newBufferWithBytes:initial length:sizeof initial options:MTLResourceStorageModeShared]; res_add(out);
    MTL4ArgumentTableDescriptor *d = [MTL4ArgumentTableDescriptor new]; d.maxBufferBindCount = 2;
    id<MTL4ArgumentTable> args = rec_table([g_dev newArgumentTableWithDescriptor:d error:nil]);
    [args setAddress:table_gpu atIndex:0]; [args setAddress:out.gpuAddress atIndex:1];
    id<MTL4ComputeCommandEncoder> enc = enc_c_begin(); [enc setArgumentTable:args]; enc_c_pso(enc, ps);
    enc_c_dispatch(enc, MTLSizeMake(1, 1, 1), MTLSizeMake(1, 1, 1)); enc_c_end(enc);
    next_sub();
    CHECK(!mtl_last_commit_error(), "the reader's submission completes");
    return *(uint32_t *)out.contents;
}
static uint32_t gpu_read(id<MTLBuffer> table, unsigned slot) { return gpu_read_at(table.gpuAddress, slot); }
static int map(pool_t *virt, pool_t *phys, uint64_t voff, uint64_t poff, uint64_t size) {
    map_req req = {.phys = (NVNmemoryPool *)phys, .voff = (int64_t)voff, .poff = (int64_t)poff, .size = size};
    return h_nvnMemoryPoolMapVirtual((NVNmemoryPool *)virt, 1, (const NVNmappingRequest *)&req);
}
static uint32_t gpu_read_tex(id<MTLTexture> tex) {
    static id<MTLComputePipelineState> ps;
    static id<MTLCommandQueue> queue;
    if (!ps) {
        NSError *error = nil;
        id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
                              "kernel void read_one(texture2d<float> t [[texture(0)]], device uint *out [[buffer(0)]]) { uint4 c = uint4(round(t.read(uint2(0)) * 255.0f)); out[0] = c.x | (c.y << 8) | (c.z << 16) | (c.w << 24); }\n"
                                                     options:nil error:&error];
        id<MTLFunction> fn = [lib newFunctionWithName:@"read_one"];
        ps = fn ? [g_dev newComputePipelineStateWithFunction:fn error:&error] : nil;
        queue = [g_dev newCommandQueue];
        CHECK(ps != nil && queue != nil, "the texture reader compiles"); if (!ps || !queue) return 0;
    }
    if (!tex) return 0;
    id<MTLBuffer> out = [g_dev newBufferWithLength:4 options:MTLResourceStorageModeShared];
    id<MTLCommandBuffer> cb = [queue commandBuffer];
    id<MTLComputeCommandEncoder> ce = [cb computeCommandEncoder];
    [ce setComputePipelineState:ps]; [ce setTexture:tex atIndex:0]; [ce setBuffer:out offset:0 atIndex:0];
    [ce dispatchThreadgroups:MTLSizeMake(1, 1, 1) threadsPerThreadgroup:MTLSizeMake(1, 1, 1)];
    [ce endEncoding]; [cb commit]; [cb waitUntilCompleted];
    CHECK(cb.status == MTLCommandBufferStatusCompleted, "the texture readback completes");
    return *(uint32_t *)out.contents;
}
struct bg_fill { uint32_t *dst; uint32_t color; };
static void *bg_fill_fn(void *arg) {
    struct bg_fill *f = arg;
    dm_guest_write_prepare(f->dst, 0x1000);
    for (unsigned i = 0; i < 0x1000 / 4; i++) f->dst[i] = f->color;
    return NULL;
}
int main(void) { @autoreleasepool {
    mtl_init(); mtl_sub_begin();
    const uint32_t A = 0xff112233, B = 0xff445566, C = 0xff778899;
    uint8_t *mem = NULL; posix_memalign((void **)&mem, 16384, 1 << 20); memset(mem, 0, 1 << 20);
    for (unsigned i = 0; i < 0x1000 / 4; i++) { ((uint32_t *)mem)[i] = A; ((uint32_t *)(mem + 0x10000))[i] = B; ((uint32_t *)(mem + 0x20000))[i] = C; }
    pool_t phys = {0}, virt = {0}; pool_builder_t pb = {.mem = mem, .size = 1 << 20, .flags = 0x24};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&phys, (NVNmemoryPoolBuilder *)&pb), "physical pool");
    pb = (pool_builder_t){.size = DM_GAME_APP_POOL + (1ull << 32), .flags = NVN_MEMORY_POOL_FLAGS_VIRTUAL};   // larger than the application pool: sparse from the start
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&virt, (NVNmemoryPoolBuilder *)&pb), "sparse virtual pool");
    CHECK(map(&virt, &phys, 0, 0, 0x4000), "first mapping");
    CHECK(nvn_sparse_pool(&virt), "the pool reads through its page table");
    const uint64_t virtual_base = (uint64_t)(uintptr_t)virt.vp->base;
    CHECK(mtl_addr_known(virtual_base, 0x4000), "the new sparse run is immediately visible to a range lookup");
    os_unfair_lock_lock(&g_mu);
    int run_index = pool_peek(virtual_base);
    CHECK(run_index >= 0 && !g_pools[run_index].buf, "mapping and probing the sparse run leave its Metal buffer deferred");
    os_unfair_lock_unlock(&g_mu);
    void *run_buffer = NULL;
    uint64_t run_offset = UINT64_MAX, run_gpu = 0;
    CHECK(mtl_gpu_addr(virtual_base, 0x4000, &run_buffer, &run_offset, &run_gpu) &&
          run_buffer && !run_offset && run_gpu, "the first GPU lookup makes a buffer for the exact range");
    // A 32x32 RGBA8 texture: one 4 KB page at the pool's start
    NVNtextureBuilder tb; NVNtexture tx; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D); h_nvnTextureBuilderSetWidth(&tb, 32); h_nvnTextureBuilderSetHeight(&tb, 32);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8); h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, 0);
    CHECK(h_nvnTextureInitialize(&tx, &tb), "sparse texture");
    mtl_reg_tex(1, (const tex_t *)&tx, NULL);
    g_seen_done[0] |= 2; g_seen_typed[0][0] |= 2;   // a shader has read ID 1 through a 2D table: the walk makes its texture (no stand-in)
    __unsafe_unretained id<MTLBuffer> table = nil;
    pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table);
    CHECK(gpu_read(table, 1) == A, "the pool table reads the first mapping's page");

    // The texture uses physical pages [0, 0x4000), regardless of its guest virtual address.
    mtl_sub_copy((uintptr_t)mem + 0x20000, (uintptr_t)mem + 0x10000, sizeof A);
    CHECK(!b2b_texture_dep((const tex_t *)&tx), "a copy to unrelated physical pages leaves a sparse upload independent");
    mtl_sub_copy((uintptr_t)mem + 0x20000, (uintptr_t)mem, sizeof A);
    CHECK(b2b_texture_dep((const tex_t *)&tx), "a copy to the backing of a sparse upload is a dependency");
    next_sub();
    dm_guest_write_prepare(mem, sizeof A);
    dm_guest_write_prepare(mem + 0x10000, sizeof B);
    *(uint32_t *)mem = A;
    *(uint32_t *)(mem + 0x10000) = B;

    // Serial changes while a sparse pool exists keep the table: they note no sparse texture
    pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table); id<MTLBuffer> before = table; uint64_t builds = g_stat_pool_builds;
    for (int i = 0; i < 128; i++) { serial_put(98000 + i, [NvProg new]); pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table); }
    CHECK(table == before && g_stat_pool_builds == builds, "128 program changes keep the pool table and build none");

    // A request past the texture's storage (a sparse texture's size is whole 64 KB tiles): nothing noted at the next submission
    uint64_t tsize = ((const tex_t *)&tx)->L.size, past = (tsize + 0xFFFF) & ~0xFFFFull;
    CHECK(tsize >= 0x1000 && tsize <= past, "the texture's storage size");
    uint64_t sg = g_ser_gen;
    CHECK(map(&virt, &phys, past, 0x30000, 0x1000), "a mapping beside the texture");
    next_sub();
    CHECK(g_ser_gen == sg, "a mapping outside every texture notes nothing");

    // A 4 KB request over the texture's page: no registration, serial change or CPU write at the request, a note at the next submission
    uint64_t rg = atomic_load(&g_reg_gen), dg = nvn_dirty_now(); sg = g_ser_gen;
    args_sync_dirty(); for (int st = 0; st < 6; st++) g_args_wrote[st] = g_args_seq;   // as if every stage had just written its block
    CHECK(map(&virt, &phys, 0, 0x10000, 0x1000), "the texture's page mapped from elsewhere");
    CHECK(atomic_load(&g_reg_gen) == rg && g_ser_gen == sg && nvn_dirty_now() == dg, "the request itself changes no registration, serial or CPU-write generation");
    next_sub();
    CHECK(g_ser_gen == sg + 1, "the next submission notes the texture's serial once");
    args_sync_dirty(); int all = 1; for (int st = 0; st < 6; st++) all &= args_changed(st);
    CHECK(all, "the note sends cached argument blocks through their check");
    pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table);
    CHECK(g_stat_pool_builds == builds, "the pool table is patched, not built whole");
    CHECK(gpu_read(table, 1) == B, "the pool table reads the newly mapped page");

    // A table of handles in a uniform buffer, unchanged while the page behind its texture is mapped again
    uint32_t *handles = (uint32_t *)(mem + 0x40000); handles[0] = 1; handles[1] = 0;
    S.ubo[0][0] = (p_bind_buf){.addr = (uintptr_t)handles, .size = 8};
    nvn_rbind binding = {.kind = NVN_RB_TEXH, .reg = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
    uint64_t hgpu = htab_gpu(0, &binding, &table);
    CHECK(gpu_read_at(hgpu, 0) == B, "the handle table reads the current page");
    CHECK(map(&virt, &phys, 0, 0x20000, 0x1000), "the texture's page mapped again");
    next_sub();
    hgpu = htab_gpu(0, &binding, &table);
    CHECK(gpu_read_at(hgpu, 0) == C, "the handle table reads the newly mapped page");
    pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table);
    CHECK(gpu_read(table, 1) == C, "so does the pool table");

    // Views of a sparse texture whose finest level is not mapped. Its host texture is the view of levels [1, 3) (sparse_view), and a texture view's levels count from NVN's level 0:
    // Resident Evil 4 samples its streamed textures through views of levels 1 + 0 and 2 + 0. The level 2 view started past the host texture's two levels and was left out (the
    // dummy); the level 1 view read level 2
    const uint32_t D = 0xff0a0b0c, E = 0xff0d0e0f; const uint64_t VO = 0x100000, PO = 0x80000;
    NVNtexture tm; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D); h_nvnTextureBuilderSetWidth(&tb, 256); h_nvnTextureBuilderSetHeight(&tb, 256); h_nvnTextureBuilderSetLevels(&tb, 3);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8); h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, VO);
    CHECK(h_nvnTextureInitialize(&tm, &tb), "sparse texture of three levels");
    const tex_t *mt = (const tex_t *)&tm;
    uint64_t l1 = nvn_tex_level_offset(&mt->d, 1), l2 = nvn_tex_level_offset(&mt->d, 2), lend = (mt->L.size + 0xFFF) & ~0xFFFull;
    CHECK(l1 && !(l1 & 0xFFF) && l2 > l1 && PO + lend - l1 <= 0x100000, "level 1 starts on a page, and levels 1 and 2 fit the physical pool");
    for (uint64_t o = l1; o < lend; o += 4) *(uint32_t *)(mem + PO + o - l1) = o < l2 ? D : E;
    CHECK(map(&virt, &phys, VO + l1, PO, lend - l1), "levels 1 and 2 mapped, level 0 not");
    view_t v1 = {.set_levels = 1, .base_level = 1}, v2 = {.set_levels = 1, .base_level = 2}, v0 = {.set_levels = 1, .base_level = 0, .nlevels = 1};
    mtl_reg_tex(2, mt, &v1); mtl_reg_tex(3, mt, &v2); mtl_reg_tex(4, mt, &v0);
    g_seen_done[0] |= 0x1c; g_seen_typed[0][0] |= 0x1c;
    next_sub();
    pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table);
    CHECK(gpu_read(table, 2) == D, "a view from level 1 reads level 1");
    CHECK(gpu_read(table, 3) == E, "a view from level 2 reads level 2, not the dummy");
    CHECK(gpu_read(table, 4) == D, "a view of the unmapped level 0 reads the first mapped level, as the texture's own binding does");
    mtl_reg_tex(2, NULL, NULL); mtl_reg_tex(3, NULL, NULL); mtl_reg_tex(4, NULL, NULL);
    h_nvnTextureFinalize(&tm);

    // An identical registration revives an ID pruned from the sparse scan while it was gone.
    mtl_reg_tex_gone(1);
    CHECK(map(&virt, &phys, past, 0x50000, 0x1000), "a mapping beside the gone descriptor's texture");
    next_sub();
    CHECK(g_treg[1].gone && !g_treg[1].sp, "the scan removes the gone descriptor");
    mtl_reg_tex(1, (const tex_t *)&tx, NULL);
    CHECK(!g_treg[1].gone && g_treg[1].sp, "an identical registration restores sparse tracking");
    pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table);
    CHECK(gpu_read(table, 1) == C, "the revived descriptor reads the current page");
    sg = g_ser_gen;
    CHECK(map(&virt, &phys, 0, 0x10000, 0x1000), "remap the revived descriptor's page");
    next_sub();
    CHECK(g_ser_gen == sg + 1, "the next submission notes the revived descriptor's serial");
    pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table);
    CHECK(gpu_read(table, 1) == B, "the revived descriptor reads the newly mapped page");

    // In-place CPU writes to an already-mapped physical page (no MapVirtual, no registration change):
    // tex_fast must track nvn_dirty_now via view_pkg, and a write by another thread during a submission
    // that sparse_checked defers must set g_pkg_kept so the next submission still re-uploads it.
    {
        const uint32_t F = 0xff336699, G = 0xffaa5511;
        os_unfair_lock_lock(&g_rmu);
        id<MTLTexture> t0 = (__bridge id<MTLTexture>)tex_fast(1);
        int vp = g_treg[1].view_pkg;
        os_unfair_lock_unlock(&g_rmu);
        CHECK(vp && t0 != nil, "sparse texture ID sets view_pkg");
        next_sub();
        dm_guest_write_prepare(mem + 0x10000, 0x1000);
        for (unsigned i = 0; i < 0x1000 / 4; i++) ((uint32_t *)(mem + 0x10000))[i] = F;
        os_unfair_lock_lock(&g_rmu);
        id<MTLTexture> t1 = (__bridge id<MTLTexture>)tex_fast(1);
        os_unfair_lock_unlock(&g_rmu);
        CHECK(t1 != nil && t1 != t0, "in-place CPU write to mapped sparse page invalidates cached texture ID");
        next_sub();
        CHECK(gpu_read_tex(t1) == F, "tex_fast uploads the in-place CPU write to the mapped sparse page");

        // Unrelated non-sparse pool write during an open submission must NOT set g_pkg_kept when the sparse texture is looked up twice.
        void *other_mem = NULL; CHECK(!posix_memalign(&other_mem, 16384, 65536), "unrelated pool memory allocated");
        memset(other_mem, 0x11, 65536);
        pool_t other_pool = {0};
        pool_builder_t opb = {.mem = other_mem, .size = 65536, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
        CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&other_pool, (const NVNmemoryPoolBuilder *)&opb), "unrelated non-sparse pool initialized");
        NVNtexture other_tex = {0}; NVNtextureBuilder otb = {0};
        h_nvnTextureBuilderSetDefaults(&otb); h_nvnTextureBuilderSetTarget(&otb, NVN_TEXTURE_TARGET_2D);
        h_nvnTextureBuilderSetWidth(&otb, 16); h_nvnTextureBuilderSetHeight(&otb, 16);
        h_nvnTextureBuilderSetFormat(&otb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetStorage(&otb, (NVNmemoryPool *)&other_pool, 0);
        CHECK(h_nvnTextureInitialize(&other_tex, &otb), "unrelated non-sparse texture initialized");
        uint8_t opx[16 * 16 * 4]; memset(opx, 0x22, sizeof opx);
        NVNcopyRegion or16 = {0, 0, 0, 16, 16, 1};
        h_nvnTextureWriteTexels(&other_tex, NULL, &or16, opx);
        mtl_reg_tex(6, (const tex_t *)&other_tex, NULL);
        next_sub();
        os_unfair_lock_lock(&g_rmu);
        id<MTLTexture> t_sp_a = (__bridge id<MTLTexture>)tex_fast(1);
        id<MTLTexture> t_ot_a = (__bridge id<MTLTexture>)tex_fast(6);
        os_unfair_lock_unlock(&g_rmu);
        CHECK(t_sp_a != nil && t_ot_a != nil && g_treg[6].view_span != NULL, "sparse and unrelated non-sparse textures both resolved");
        // Write to an unrelated protected range (moves global nvn_dirty_now(), NOT nvn_dirty_sparse_writes())
        void *noise_mem = NULL; CHECK(!posix_memalign(&noise_mem, 16384, 65536), "noise pool allocated");
        memset(noise_mem, 0x33, 65536);
        nvn_dirty_add_range(noise_mem, 65536);
        nvn_dirty_protect(noise_mem, 65536);
        dm_guest_write_prepare(noise_mem, 16384);
        ((uint8_t *)noise_mem)[0] = 0x44;
        os_unfair_lock_lock(&g_rmu);
        id<MTLTexture> t_sp_b = (__bridge id<MTLTexture>)tex_fast(1);
        os_unfair_lock_unlock(&g_rmu);
        CHECK(t_sp_b == t_sp_a && !g_pkg_kept, "unrelated non-sparse write does not falsely trigger g_pkg_kept on sparse lookup");

        // Mid-submission write from another thread to the sparse texture's mapped page: kept during the open submission,
        // picked up on the next via targeted serial note WITHOUT invalidating unrelated non-sparse view_rgen.
        os_unfair_lock_lock(&g_rmu);
        id<MTLTexture> t2 = (__bridge id<MTLTexture>)tex_fast(1);
        os_unfair_lock_unlock(&g_rmu);
        struct bg_fill bf = {.dst = (uint32_t *)(mem + 0x10000), .color = G};
        pthread_t th; CHECK(!pthread_create(&th, NULL, bg_fill_fn, &bf), "background writer thread starts");
        pthread_join(th, NULL);
        os_unfair_lock_lock(&g_rmu);
        id<MTLTexture> t3 = (__bridge id<MTLTexture>)tex_fast(1);
        os_unfair_lock_unlock(&g_rmu);
        CHECK(t3 == t2 && g_pkg_kept, "mid-submission background write keeps the current texture and marks g_pkg_kept");
        next_sub();
        os_unfair_lock_lock(&g_rmu);
        int other_still_fresh = treg_view_fresh(&g_treg[6]);
        id<MTLTexture> t4 = (__bridge id<MTLTexture>)tex_fast(1);
        os_unfair_lock_unlock(&g_rmu);
        CHECK(other_still_fresh, "targeted pkg_kept flush preserves unrelated non-sparse view_rgen freshness");
        CHECK(t4 != nil && t4 != t3, "deferred mid-submission CPU write to sparse page invalidates on the next submission");
        next_sub();
        CHECK(gpu_read_tex(t4) == G, "next submission reads the deferred background CPU write");
        mtl_reg_tex(6, NULL, NULL);
        h_nvnTextureFinalize(&other_tex);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&other_pool);
        nvn_dirty_remove_range(noise_mem);
        free(other_mem); free(noise_mem);
    }

    // A scene change finalizes a pool while its descriptor stays registered.
    // Make the freed pool object's page inaccessible, then map the live pool:
    // the next submission must retire the old sparse-scan entry without reading it.
    const size_t page = (size_t)getpagesize();
    pool_t *dead = mmap(NULL, page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    CHECK(dead != MAP_FAILED, "pool object page allocated");
    pb = (pool_builder_t){.size = 0x20000, .flags = NVN_MEMORY_POOL_FLAGS_VIRTUAL};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)dead, (NVNmemoryPoolBuilder *)&pb), "temporary virtual pool");
    CHECK(map(dead, &phys, 0, 0x30000, 0x1000), "temporary pool mapped sparsely");
    h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D);
    h_nvnTextureBuilderSetWidth(&tb, 32); h_nvnTextureBuilderSetHeight(&tb, 32);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)dead, 0);
    NVNtexture td;
    CHECK(h_nvnTextureInitialize(&td, &tb), "temporary sparse texture");
    mtl_reg_tex(5, (const tex_t *)&td, NULL);
    CHECK(g_treg[5].sp, "temporary descriptor belongs to sparse scan");
    h_nvnTextureFinalize(&td);
    CHECK(!g_treg[5].gone, "texture finalization keeps the registered descriptor live until its pool ends");
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)dead);
    CHECK(g_treg[5].gone, "finalization marks the descriptor gone");
    CHECK(!mprotect(dead, page, PROT_NONE), "freed pool object is inaccessible");
    CHECK(map(&virt, &phys, past, 0x40000, 0x1000), "another pool's mapping triggers sparse notes");
    next_sub();
    CHECK(!g_treg[5].sp, "gone descriptor removed without reading freed pool object");
    CHECK(!munmap(dead, page), "temporary object page released");

    // Sparse buffer-backed textures (LINEAR and TARGET_BUFFER) across a sparse run merge (mtl_pool_replace):
    // mapping an adjacent range replaces the run's Metal buffer without touching the texture's own pages.
    // The old run buffer stays resident until the texture refreshes onto the new run buffer, block-linear
    // textures in the same merged run are not re-uploaded, and unmapping drops the texture so the run buffer retires.
    {
        const uint32_t L1 = 0xff22aa44, L2 = 0xff55cc88;
        for (unsigned i = 0; i < 0x10000 / 4; i++) { ((uint32_t *)(mem + 0x60000))[i] = L1; ((uint32_t *)(mem + 0x70000))[i] = L2; }
        const uint64_t lv = 0x200000;
        CHECK(map(&virt, &phys, lv, 0x60000, 0x10000), "linear sparse run mapped");
        NVNtexture ltx, bltx;
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D);
        h_nvnTextureBuilderSetWidth(&tb, 64); h_nvnTextureBuilderSetHeight(&tb, 64);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_LINEAR);
        h_nvnTextureBuilderSetStride(&tb, 256);
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, lv);
        CHECK(h_nvnTextureInitialize(&ltx, &tb), "linear texture in sparse pool");
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D);
        h_nvnTextureBuilderSetWidth(&tb, 32); h_nvnTextureBuilderSetHeight(&tb, 32);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE);
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, lv);   // one 64 KB sparse tile [lv, lv+0x10000), strictly inside the first run
        CHECK(h_nvnTextureInitialize(&bltx, &tb), "block-linear texture in same sparse run");
        const tex_t *lt = (const tex_t *)&ltx, *blt = (const tex_t *)&bltx;
        mtl_reg_tex(6, lt, NULL); mtl_reg_tex(7, blt, NULL);
        g_seen_done[0] |= (1u << 6) | (1u << 7); g_seen_typed[0][0] |= (1u << 6) | (1u << 7);
        next_sub();
        pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table);
        CHECK(gpu_read(table, 6) == L1, "sparse linear texture reads mapped run");
        CHECK(gpu_read(table, 7) == L1, "block-linear texture in same run reads mapped run");
        id<MTLTexture> lt_old = tex_get(lt->serial);
        id<MTLBuffer> b_old = lt_old ? lt_old.buffer : nil;
        CHECK(lt_old && b_old, "sparse linear texture is backed directly by the run buffer");
        os_unfair_lock_lock(&g_res_mu); int old_res = b_old && [g_res_objects containsObject:b_old]; os_unfair_lock_unlock(&g_res_mu);
        CHECK(old_res, "old run buffer is resident");
        // Verify DM_RES_CHECK=1 visits bindless registered views and their backing buffers.
        g_res_check_on = 1;
        treg_res_check();
        os_unfair_lock_lock(&g_res_mu);
        NSArray *u_tex = g_res_last_use ? [g_res_last_use objectForKey:lt_old] : nil;
        NSArray *u_buf = g_res_last_use ? [g_res_last_use objectForKey:b_old] : nil;
        os_unfair_lock_unlock(&g_res_mu);
        g_res_check_on = 0;
        CHECK(u_tex && u_buf && [u_buf[0] unsignedLongLongValue] == g_fence + 1, "DM_RES_CHECK tracks bindless linear texture and its backing run buffer");
        uint64_t reup_before = g_pkg_reuploads;
        // Map the adjacent 64 KB run: vrun_set merges [lv, lv+0x10000) and [lv+0x10000, lv+0x20000) into a new Metal buffer.
        CHECK(map(&virt, &phys, lv + 0x10000, 0x70000, 0x10000), "adjacent range mapped to trigger run merge");
        mtl_sub_commit(); mtl_drain();
        os_unfair_lock_lock(&g_res_mu); int kept_res = [g_res_objects containsObject:b_old]; os_unfair_lock_unlock(&g_res_mu);
        CHECK(kept_res, "replaced run buffer stays resident while the linear texture still references it");
        mtl_sub_begin();   // treg_sparse_notes notes the linear texture's serial, not the block-linear one
        os_unfair_lock_lock(&g_rmu);
        uint64_t ep = treg_ep();
        int lin_invalid = g_treg[6].view_ser != ep;
        int bl_valid = g_treg[7].view_ser == ep;
        os_unfair_lock_unlock(&g_rmu);
        CHECK(lin_invalid && bl_valid, "run merge invalidates only the buffer-backed linear texture, not the block-linear texture");
        pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table);
        CHECK(gpu_read(table, 6) == L1, "linear texture reads cleanly after run merge");
        CHECK(g_pkg_reuploads == reup_before, "block-linear texture in merged run is not re-uploaded");
        id<MTLTexture> lt_new = tex_get(lt->serial);
        id<MTLBuffer> b_new = lt_new ? lt_new.buffer : nil;
        CHECK(lt_new && b_new && b_new != b_old, "linear texture switched to the merged run's new Metal buffer");
        next_sub();   // drain retire_resume(b_old)
        os_unfair_lock_lock(&g_res_mu); int old_gone = ![g_res_objects containsObject:b_old]; os_unfair_lock_unlock(&g_res_mu);
        CHECK(old_gone, "old run buffer leaves residency once the linear texture switches to the new buffer");
        // Unmapping the linear texture's range drops the texture and releases the run buffer.
        CHECK(map(&virt, NULL, lv, 0, 0x10000), "linear texture's range unmapped");
        next_sub();
        pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table);
        CHECK(tex_get(lt->serial) == nil, "unmapping drops the sparse linear texture");
        next_sub();
        os_unfair_lock_lock(&g_res_mu); int new_gone = ![g_res_objects containsObject:b_new]; os_unfair_lock_unlock(&g_res_mu);
        CHECK(new_gone, "unmapped run buffer leaves residency instead of staying pinned");
        mtl_reg_tex(6, NULL, NULL); mtl_reg_tex(7, NULL, NULL);
        h_nvnTextureFinalize(&ltx); h_nvnTextureFinalize(&bltx);

        // Same run-merge lifetime check for TARGET_BUFFER (including clipped size extending past the first run).
        const uint64_t bv = 0x300000;
        CHECK(map(&virt, &phys, bv, 0x60000, 0x10000), "buffer texture sparse run mapped");
        NVNtexture btx;
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_BUFFER);
        h_nvnTextureBuilderSetWidth(&tb, 0x20000 / 4);   // 128 KB descriptor over a 64 KB run: exercises clipped mtl_addr(..., 1)
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_R32UI);
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, bv);
        CHECK(h_nvnTextureInitialize(&btx, &tb), "clipped buffer texture in sparse pool");
        const tex_t *bt = (const tex_t *)&btx;
        mtl_reg_tex(8, bt, NULL);
        next_sub();
        os_unfair_lock_lock(&g_rmu); void *bv_old = tex_fast(8); os_unfair_lock_unlock(&g_rmu);
        id<MTLTexture> bt_old = (__bridge id<MTLTexture>)bv_old;
        id<MTLBuffer> tb_old = bt_old ? bt_old.buffer : nil;
        CHECK(bt_old && tb_old, "clipped buffer texture resolves onto the first run buffer");
        CHECK(map(&virt, &phys, bv + 0x10000, 0x70000, 0x10000), "adjacent range mapped to merge buffer texture's run");
        mtl_sub_commit(); mtl_drain();
        os_unfair_lock_lock(&g_res_mu); int tb_kept = [g_res_objects containsObject:tb_old]; os_unfair_lock_unlock(&g_res_mu);
        CHECK(tb_kept, "replaced run buffer stays resident while buffer texture still references it");
        mtl_sub_begin();
        os_unfair_lock_lock(&g_rmu);
        uint64_t ep2 = treg_ep();
        int tb_invalid = g_treg[8].view_ser != ep2;
        void *bv_new = tex_fast(8);
        os_unfair_lock_unlock(&g_rmu);
        id<MTLTexture> bt_new = (__bridge id<MTLTexture>)bv_new;
        id<MTLBuffer> tb_new = bt_new ? bt_new.buffer : nil;
        CHECK(tb_invalid && bt_new && tb_new && tb_new != tb_old, "buffer texture invalidates on run merge and switches to the merged run buffer");
        next_sub();
        os_unfair_lock_lock(&g_res_mu); int tb_old_gone = ![g_res_objects containsObject:tb_old]; os_unfair_lock_unlock(&g_res_mu);
        CHECK(tb_old_gone, "buffer texture's old run buffer leaves residency after switch");
        CHECK(map(&virt, NULL, bv, 0, 0x20000), "buffer texture's range unmapped");
        next_sub();
        os_unfair_lock_lock(&g_rmu); void *bv_none = tex_fast(8); os_unfair_lock_unlock(&g_rmu);
        CHECK(bv_none == NULL && tex_get(bt->serial) == nil, "unmapping drops the sparse buffer texture");
        next_sub();
        os_unfair_lock_lock(&g_res_mu); int tb_new_gone = ![g_res_objects containsObject:tb_new]; os_unfair_lock_unlock(&g_res_mu);
        CHECK(tb_new_gone, "unmapped buffer texture's run buffer leaves residency");
        mtl_reg_tex(8, NULL, NULL);
        h_nvnTextureFinalize(&btx);
    }

    // Bindless pool_gpu coherence for sparse-pool writes without MapVirtual:
    // 1) In-place CPU write to an already-mapped aligned physical page
    // 2) CPU write synced through nvn_shadow_sync() on a misaligned sparse shadow mapping (and no spurious note on unrelated shadow write)
    // 3) Intra-submission OP_COPY_B2B into both aligned and shadowed sparse textures
    // 4) Placement-sparse (pk->ps) bindless rewrites on consecutive frames (< 60 frames apart)
    {
        const uint32_t H = 0xff224488, S1 = 0xff119933, S2 = 0xff8833aa, K1 = 0xffccaa11, K2 = 0xff33ddff, P1 = 0xff102030, P2 = 0xff405060, P3 = 0xff708090;
        // 1) Aligned physical CPU write -> pool_gpu (no tex_fast, no MapVirtual)
        pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table);
        uint64_t b0 = g_stat_pool_builds;
        dm_guest_write_prepare(mem + 0x10000, 0x1000);
        for (unsigned i = 0; i < 0x1000 / 4; i++) ((uint32_t *)(mem + 0x10000))[i] = H;
        next_sub();
        pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table);
        CHECK(g_stat_pool_builds == b0, "aligned sparse CPU write patches pool table without full rebuild");
        CHECK(gpu_read(table, 1) == H, "bindless pool_gpu reads in-place CPU write to aligned sparse page");

        // 2) Misaligned sparse shadow copy: nvn_shadow_sync() -> treg_sparse_notes() on the same submission
        const uint64_t sv = 0x400000, sv_other = 0x500000;
        const uint64_t sp_off = 0x91000, sp_other = 0x99000;   // 16 KB spans at 4 KB misaligned physical offsets (disjoint host pages) -> per-run shadow copies
        dm_guest_write_prepare(mem + sp_off, 0x4000);
        dm_guest_write_prepare(mem + sp_other, 0x4000);
        for (unsigned i = 0; i < 0x4000 / 4; i++) {
            ((uint32_t *)(mem + sp_off))[i] = S1;
            ((uint32_t *)(mem + sp_other))[i] = 0xdeadbeef;
        }
        CHECK(map(&virt, &phys, sv, sp_off, 0x4000), "misaligned shadow texture mapping");
        CHECK(map(&virt, &phys, sv_other, sp_other, 0x4000), "unrelated misaligned shadow mapping");
        CHECK(virt.vp && virt.vp->nsh >= 2, "misaligned 16 KB mappings created per-run shadow copies");
        NVNtexture stx;
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D);
        h_nvnTextureBuilderSetWidth(&tb, 32); h_nvnTextureBuilderSetHeight(&tb, 32);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE);
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, sv);
        CHECK(h_nvnTextureInitialize(&stx, &tb), "shadow-backed sparse texture initialized");
        mtl_reg_tex(9, (const tex_t *)&stx, NULL);
        g_seen_done[0] |= 1u << 9; g_seen_typed[0][0] |= 1u << 9;
        next_sub();
        pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table);
        CHECK(gpu_read(table, 9) == S1, "bindless pool_gpu reads initial shadowed sparse texture");
        // Unrelated shadow write must NOT spuriously note ID 9
        uint64_t sg_sh0 = atomic_load(&g_ser_gen);
        dm_guest_write_prepare(mem + sp_other, 0x4000);
        ((uint32_t *)(mem + sp_other))[0] = 0x12345678;
        next_sub();
        CHECK(atomic_load(&g_ser_gen) == sg_sh0, "unrelated shadow copy CPU write notes no sparse texture");
        // Now write ID 9's physical backing page (no MapVirtual): next submission must sync shadow AND note ID 9
        dm_guest_write_prepare(mem + sp_off, 0x4000);
        for (unsigned i = 0; i < 0x4000 / 4; i++) ((uint32_t *)(mem + sp_off))[i] = S2;
        next_sub();
        pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table);
        CHECK(gpu_read(table, 9) == S2, "bindless pool_gpu reads nvn_shadow_sync CPU write on first submission");

        // 3) Intra-submission OP_COPY_B2B into aligned (16 KB vm_remapped, ID 11) and shadowed (ID 9) sparse textures
        const uint64_t av = 0x600000, ap = 0xb0000;   // 16 KB aligned physical mapping -> true vm_remap alias
        const uint64_t src_k1 = 0xa0000, src_k2 = 0xa4000;
        dm_guest_write_prepare(mem + ap, 0x4000);
        dm_guest_write_prepare(mem + src_k1, 0x4000);
        dm_guest_write_prepare(mem + src_k2, 0x4000);
        for (unsigned i = 0; i < 0x4000 / 4; i++) ((uint32_t *)(mem + ap))[i] = H;
        for (unsigned i = 0; i < 0x1000 / 4; i++) {
            ((uint32_t *)(mem + src_k1))[i] = K1;
            ((uint32_t *)(mem + src_k2))[i] = K2;
        }
        CHECK(map(&virt, &phys, av, ap, 0x4000), "aligned 16 KB sparse texture mapping");
        NVNtexture atx;
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D);
        h_nvnTextureBuilderSetWidth(&tb, 32); h_nvnTextureBuilderSetHeight(&tb, 32);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE);
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, av);
        CHECK(h_nvnTextureInitialize(&atx, &tb), "aligned sparse texture initialized");
        mtl_reg_tex(11, (const tex_t *)&atx, NULL);
        g_seen_done[0] |= 1u << 11; g_seen_typed[0][0] |= 1u << 11;
        next_sub();
        pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table);
        CHECK(gpu_read(table, 11) == H, "bindless pool_gpu reads initial aligned 16 KB sparse texture");
        uint8_t cmd[72];
        op_hdr hc = {.op = OP_COPY_B2B, .size = 32}, he = {.op = OP_END, .size = 8};
        uint64_t s_a = (uint64_t)(uintptr_t)(mem + src_k1), d_a = virtual_base + av, len_a = 0x1000;
        uint64_t s_s = (uint64_t)(uintptr_t)(mem + src_k2), d_s = virtual_base + sv, len_s = 0x1000;
        memcpy(cmd, &hc, 8); memcpy(cmd + 8, &s_a, 8); memcpy(cmd + 16, &d_a, 8); memcpy(cmd + 24, &len_a, 8);
        memcpy(cmd + 32, &hc, 8); memcpy(cmd + 40, &s_s, 8); memcpy(cmd + 48, &d_s, 8); memcpy(cmd + 56, &len_s, 8);
        memcpy(cmd + 64, &he, 8);
        mtl_exec(cmd);
        pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table);
        CHECK(gpu_read(table, 11) == K1, "intra-submission OP_COPY_B2B updates aligned bindless sparse texture");
        pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table);
        CHECK(gpu_read(table, 9) == K2, "intra-submission OP_COPY_B2B updates shadowed bindless sparse texture");
        mtl_reg_tex(11, NULL, NULL);
        h_nvnTextureFinalize(&atx);

        // 4) Placement-sparse (pk->ps) bindless rewrites on consecutive frames (< 60 frames apart)
        const uint64_t pv = 0x1000000;   // 16 MB offset; 4096x4096 RGBA8 = 64 MB >= SP_MIN -> placement sparse
        const uint64_t pp = 0xc0000;     // 64 KB aligned physical tile inside 1 MB mem
        dm_guest_write_prepare(mem + pp, 0x10000);
        for (unsigned i = 0; i < 0x10000 / 4; i++) ((uint32_t *)(mem + pp))[i] = P1;
        CHECK(map(&virt, &phys, pv, pp, 0x10000), "placement-sparse tile 0 mapped");
        NVNtexture ptx;
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D);
        h_nvnTextureBuilderSetWidth(&tb, 4096); h_nvnTextureBuilderSetHeight(&tb, 4096);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE);
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, pv);
        CHECK(h_nvnTextureInitialize(&ptx, &tb), "placement-sparse 4096x4096 texture initialized");
        mtl_reg_tex(10, (const tex_t *)&ptx, NULL);
        g_seen_done[0] |= 1u << 10; g_seen_typed[0][0] |= 1u << 10;
        next_sub();
        pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table);
        id p_obj = tex_get(((const tex_t *)&ptx)->serial);
        CHECK([p_obj isKindOfClass:[NvPkg class]] && ((NvPkg *)p_obj)->ps != nil, "4096x4096 sparse texture uses placement sparse (pk->ps)");
        CHECK(gpu_read(table, 10) == P1, "bindless placement-sparse texture reads initial tile P1");
        atomic_fetch_add(&g_cur_frame, 1);
        dm_guest_write_prepare(mem + pp, 0x10000);
        for (unsigned i = 0; i < 0x10000 / 4; i++) ((uint32_t *)(mem + pp))[i] = P2;
        next_sub();
        pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table);
        CHECK(gpu_read(table, 10) == P2, "bindless placement-sparse texture reads rewrite P2 on next frame");
        atomic_fetch_add(&g_cur_frame, 1);
        dm_guest_write_prepare(mem + pp, 0x10000);
        for (unsigned i = 0; i < 0x10000 / 4; i++) ((uint32_t *)(mem + pp))[i] = P3;
        next_sub();
        pool_gpu(0, MTLTextureType2D, NVN_DPF_FLOAT, 0, &table);
        CHECK(gpu_read(table, 10) == P3, "bindless placement-sparse texture reads second consecutive rewrite P3 (< 60 frames)");

        mtl_reg_tex(9, NULL, NULL); mtl_reg_tex(10, NULL, NULL);
        h_nvnTextureFinalize(&stx); h_nvnTextureFinalize(&ptx);
    }

    // Selective sparse img_pool invalidation & clean nvn_sparse_since reuse (T-443):
    // 1) Unrelated sparse map / physical write skips blanket table->spkg sweep and reuses clean nvn_sparse_since proof.
    // 2) Overlapping sparse map / physical write invalidates via treg_sparse_notes -> own_note and updates GPU readback.
    // 3) Mid-submission remap (post-treg_sparse_notes) and note overflow trigger the broad table->spkg fallback.
    // 4) sp_untracked sparse package stays in table->spkg_fb and still takes the slow path.
    {
        const uint32_t C1 = 0xff123456, C2 = 0xff234567, C3 = 0xff345678, C4 = 0xff456789, C5 = 0xff56789a, C6 = 0xff6789ab, C7 = 0xff789abc, C8 = 0xff89abcd;
        const uint64_t iv1 = 0x700000, iv2 = 0x720000, iv_other = 0x740000;
        const uint64_t ip1 = 0xd0000, ip2 = 0xd4000, ip3 = 0xd8000, ip4 = 0xdc000, ip_other = 0xe0000;
        dm_guest_write_prepare(mem + ip1, 0x10000);
        for (unsigned i = 0; i < 0x1000 / 4; i++) {
            ((uint32_t *)(mem + ip1))[i] = C1;
            ((uint32_t *)(mem + ip2))[i] = C2;
            ((uint32_t *)(mem + ip3))[i] = C4;
            ((uint32_t *)(mem + ip4))[i] = C7;
            ((uint32_t *)(mem + ip_other))[i] = C1;
        }
        CHECK(map(&virt, &phys, iv1, ip1, 0x4000), "img_pool sparse tex 1 mapped");
        CHECK(map(&virt, &phys, iv2, ip2, 0x4000), "img_pool sparse tex 2 mapped");
        NVNtexture itx1, itx2;
        h_nvnTextureBuilderSetDefaults(&tb);
        h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D);
        h_nvnTextureBuilderSetWidth(&tb, 32); h_nvnTextureBuilderSetHeight(&tb, 32);
        h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
        h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_SPARSE);
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, iv1);
        CHECK(h_nvnTextureInitialize(&itx1, &tb), "img_pool sparse tex 1 initialized");
        h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&virt, iv2);
        CHECK(h_nvnTextureInitialize(&itx2, &tb), "img_pool sparse tex 2 initialized");
        mtl_tex_cpu_written((const tex_t *)&itx1);
        mtl_tex_cpu_written((const tex_t *)&itx2);
        mtl_reg_image(12, (const tex_t *)&itx1, NULL);
        mtl_reg_image(13, (const tex_t *)&itx2, NULL);
        next_sub();

        nvn_rbind ib = {.kind = NVN_RB_IMGP, .rw = 0, .dtt = MTLTextureType2D, .dpf = NVN_DPF_FLOAT};
        __unsafe_unretained id<MTLBuffer> itab = nil;
        os_unfair_lock_lock(&g_rmu);
        uint64_t igpu = img_pool_gpu(&ib, 0, &itab);
        os_unfair_lock_unlock(&g_rmu);
        CHECK(igpu != 0 && itab != nil, "sparse img_pool table built");
        CHECK(gpu_read_at(igpu, 12) == C1 && gpu_read_at(igpu, 13) == C2, "sparse img_pool reads initial textures");

        // 1a) Unrelated sparse map: selective skip fires (no fallback), table buffer and pixels unchanged.
        id<MTLBuffer> prev_buf = itab;
        uint64_t skip0 = g_stat_ipool_spkg_sel_skip, fb0 = g_stat_ipool_spkg_fallback;
        CHECK(map(&virt, &phys, iv_other, ip_other, 0x1000), "unrelated sparse map");
        next_sub();
        os_unfair_lock_lock(&g_rmu);
        igpu = img_pool_gpu(&ib, 0, &itab);
        os_unfair_lock_unlock(&g_rmu);
        CHECK(g_stat_ipool_spkg_sel_skip == skip0 + 1 && g_stat_ipool_spkg_fallback == fb0 && itab == prev_buf,
              "unrelated sparse map skips blanket table->spkg sweep");
        CHECK(gpu_read_at(igpu, 12) == C1, "live sparse image untouched after unrelated map");

        // 1b) Unrelated physical write (to itx2, not itx1): treg_sparse_notes reuses clean nvn_sparse_since on itx1,
        // updates itx1's vseen/wseen without advancing stamp, and patches only itx2 via own_note (no blanket spkg sweep).
        id h1 = tex_get(((const tex_t *)&itx1)->serial);
        NvPkg *pk1 = [h1 isKindOfClass:[NvPkg class]] ? (NvPkg *)h1 : nil;
        CHECK(pk1 != nil && pk1->sparse && !pk1->sp_untracked, "itx1 backed by tracked ordinary sparse NvPkg");
        uint64_t stamp0 = pk1 ? pk1->stamp : 0;
        uint64_t reuse0 = g_stat_sparse_clean_reuse;
        skip0 = g_stat_ipool_spkg_sel_skip; fb0 = g_stat_ipool_spkg_fallback;
        dm_guest_write_prepare(mem + ip2, 0x1000);
        for (unsigned i = 0; i < 0x1000 / 4; i++) ((uint32_t *)(mem + ip2))[i] = C3;
        next_sub();
        CHECK(g_stat_sparse_clean_reuse > reuse0, "treg_sparse_notes records clean nvn_sparse_since reuse");
        CHECK(pk1 && pk1->stamp == stamp0 && pk1->vseen == nvn_sparse_gen() && pk1->wseen == nvn_dirty_sparse_writes(),
              "clean reuse updates pk->vseen/wseen without advancing pk->stamp");
        os_unfair_lock_lock(&g_rmu);
        igpu = img_pool_gpu(&ib, 0, &itab);
        os_unfair_lock_unlock(&g_rmu);
        CHECK(g_stat_ipool_spkg_sel_skip == skip0 + 1 && g_stat_ipool_spkg_fallback == fb0,
              "unrelated sparse physical write avoids blanket table->spkg sweep");
        CHECK(gpu_read_at(igpu, 12) == C1 && gpu_read_at(igpu, 13) == C3,
              "selective patch keeps unaffected image C1 and updates written image to C3");

        // 2a) Overlapping sparse map on live img_pool texture: invalidates via own_note and reads updated pixels.
        skip0 = g_stat_ipool_spkg_sel_skip; fb0 = g_stat_ipool_spkg_fallback;
        CHECK(map(&virt, &phys, iv1, ip3, 0x1000), "overlapping remap on itx1");
        next_sub();
        os_unfair_lock_lock(&g_rmu);
        igpu = img_pool_gpu(&ib, 0, &itab);
        os_unfair_lock_unlock(&g_rmu);
        CHECK(g_stat_ipool_spkg_sel_skip == skip0 + 1 && g_stat_ipool_spkg_fallback == fb0,
              "overlapping sparse map patches selectively via own_note");
        CHECK(gpu_read_at(igpu, 12) == C4, "overlapping sparse map updates live img_pool pixel to C4");

        // 2b) Overlapping physical write on live img_pool texture: invalidates via own_note and reads updated pixels.
        skip0 = g_stat_ipool_spkg_sel_skip; fb0 = g_stat_ipool_spkg_fallback;
        dm_guest_write_prepare(mem + ip3, 0x1000);
        for (unsigned i = 0; i < 0x1000 / 4; i++) ((uint32_t *)(mem + ip3))[i] = C5;
        next_sub();
        os_unfair_lock_lock(&g_rmu);
        igpu = img_pool_gpu(&ib, 0, &itab);
        os_unfair_lock_unlock(&g_rmu);
        CHECK(g_stat_ipool_spkg_sel_skip == skip0 + 1 && g_stat_ipool_spkg_fallback == fb0,
              "overlapping sparse write patches selectively via own_note");
        CHECK(gpu_read_at(igpu, 12) == C5, "overlapping sparse physical write updates live img_pool pixel to C5");

        // 3a) Mid-submission physical write (after treg_sparse_notes ran): triggers broad table->spkg fallback and updates pixels in-submission.
        next_sub();   // fresh submission so pk1 is not already sparse_checked in this submission
        skip0 = g_stat_ipool_spkg_sel_skip; fb0 = g_stat_ipool_spkg_fallback;
        dm_guest_write_prepare(mem + ip3, 0x1000);
        for (unsigned i = 0; i < 0x1000 / 4; i++) ((uint32_t *)(mem + ip3))[i] = C6;
        os_unfair_lock_lock(&g_rmu);
        igpu = img_pool_gpu(&ib, 0, &itab);
        os_unfair_lock_unlock(&g_rmu);
        CHECK(g_stat_ipool_spkg_fallback == fb0 + 1 && g_stat_ipool_spkg_sel_skip == skip0,
              "mid-submission sparse write triggers broad table->spkg fallback");
        CHECK(gpu_read_at(igpu, 12) == C6, "mid-submission write fallback renders updated pixel C6");

        // 3b) Mid-submission remap (after treg_sparse_notes ran): triggers broad table->spkg fallback and renders updated pixel C7.
        next_sub();
        skip0 = g_stat_ipool_spkg_sel_skip; fb0 = g_stat_ipool_spkg_fallback;
        CHECK(map(&virt, &phys, iv1, ip4, 0x1000), "mid-submission remap after treg_sparse_notes");
        nvn_dirty_touch();   // ensure treg_view_fresh enters tex_by_id -> tex_mtl_resolve during fallback walk
        os_unfair_lock_lock(&g_rmu);
        igpu = img_pool_gpu(&ib, 0, &itab);
        os_unfair_lock_unlock(&g_rmu);
        CHECK(g_stat_ipool_spkg_fallback == fb0 + 1 && g_stat_ipool_spkg_sel_skip == skip0,
              "mid-submission remap triggers broad table->spkg fallback");
        CHECK(gpu_read_at(igpu, 12) == C7, "mid-submission remap fallback renders updated pixel C7");

        // 3c) P1 regression: physical dirty-page log entry drained while pk->wseen == chk_sw (simulating watch_signal
        // publishing sp_dlog before incrementing g_sparse_writes) must still run nvn_sparse_since and emit own_note.
        pk1 = (NvPkg *)tex_get(((const tex_t *)&itx1)->serial);
        CHECK(pk1 != nil, "itx1 NvPkg live before P1 concurrent-write regression");
        if (pk1) {
            uint64_t sg_before = atomic_load(&g_ser_gen);
            dm_guest_write_prepare(mem + ip4, 0x1000);
            for (unsigned i = 0; i < 0x1000 / 4; i++) ((uint32_t *)(mem + ip4))[i] = C8;
            pk1->wseen = nvn_dirty_sparse_writes();
            pk1->vseen = nvn_sparse_gen();
            next_sub();
            CHECK(atomic_load(&g_ser_gen) > sg_before, "treg_sparse_notes still emits own_note when dirty log arrives with pk->wseen == chk_sw");
            os_unfair_lock_lock(&g_rmu);
            igpu = img_pool_gpu(&ib, 0, &itab);
            os_unfair_lock_unlock(&g_rmu);
            CHECK(gpu_read_at(igpu, 12) == C8, "P1 concurrent-write regression renders updated pixel C8");
        }

        // 3d) Note overflow epoch bump triggers broad table->spkg fallback even when cursors match.
        CHECK(map(&virt, &phys, iv_other, ip_other, 0x1000), "map before simulated note overflow");
        next_sub();
        g_sp_notes_over++;
        skip0 = g_stat_ipool_spkg_sel_skip; fb0 = g_stat_ipool_spkg_fallback;
        os_unfair_lock_lock(&g_rmu);
        igpu = img_pool_gpu(&ib, 0, &itab);
        os_unfair_lock_unlock(&g_rmu);
        CHECK(g_stat_ipool_spkg_fallback == fb0 + 1 && g_stat_ipool_spkg_sel_skip == skip0,
              "sparse note overflow triggers broad table->spkg fallback");

        // 4) sp_untracked sparse package moves cleanly from table->spkg to table->spkg_fb (no obsolete membership)
        // and still takes the slow path while tracked itx2 stays skipped.
        pk1 = (NvPkg *)tex_get(((const tex_t *)&itx1)->serial);
        NvPkg *pk2 = (NvPkg *)tex_get(((const tex_t *)&itx2)->serial);
        CHECK(pk1 != nil && pk2 != nil, "itx1 and itx2 NvPkg live before sp_untracked check");
        if (pk1 && pk2) {
            pk1->sp_untracked = 1;
            own_note(((const tex_t *)&itx1)->serial);
            os_unfair_lock_lock(&g_rmu);
            igpu = img_pool_gpu(&ib, 0, &itab);
            int in_spkg = 0, in_spkg_fb = 0;
            for (int t = 0; t < IMG_POOLS; t++) if (g_ipool[t].buf == itab) {
                for (int k = 0; k < g_ipool[t].spkg.n; k++) if (g_ipool[t].spkg.v[k] == 12) in_spkg = 1;
                for (int k = 0; k < g_ipool[t].spkg_fb.n; k++) if (g_ipool[t].spkg_fb.v[k] == 12) in_spkg_fb = 1;
            }
            os_unfair_lock_unlock(&g_rmu);
            CHECK(!in_spkg && in_spkg_fb, "incremental reclassification removes ID 12 from table->spkg and moves it to table->spkg_fb");
            next_sub();   // fresh submission so neither pk1 nor pk2 is sparse_checked yet
            CHECK(pk1->sub != g_sub_serial && pk2->sub != g_sub_serial, "fresh submission before sp_untracked check");
            CHECK(map(&virt, &phys, iv_other, ip_other, 0x1000), "unrelated map while sp_untracked is present");
            nvn_dirty_touch();   // unrelated non-sparse write invalidates treg_view_fresh for sparse entries
            next_sub();
            skip0 = g_stat_ipool_spkg_sel_skip; fb0 = g_stat_ipool_spkg_fallback;
            os_unfair_lock_lock(&g_rmu);
            igpu = img_pool_gpu(&ib, 0, &itab);
            os_unfair_lock_unlock(&g_rmu);
            CHECK(pk1->sub == g_sub_serial, "sp_untracked sparse package still takes slow validation path via table->spkg_fb");
            CHECK(pk2->sub != g_sub_serial && g_stat_ipool_spkg_sel_skip == skip0 + 1 && g_stat_ipool_spkg_fallback == fb0,
                  "tracked sparse sibling stays skipped even while sp_untracked entry uses table->spkg_fb");
        }

        mtl_reg_tex(12, NULL, NULL); mtl_reg_tex(13, NULL, NULL);
        h_nvnTextureFinalize(&itx1); h_nvnTextureFinalize(&itx2);
    }

    // Pool-keyed sib_pages_for reuse + read-only ib_is_sparse + per-pool map_gen isolation:
    {
        pool_t virt_ib = {0}, virt_other = {0};
        pool_builder_t pb_ib = {.size = DM_GAME_APP_POOL + (1ull << 32), .flags = NVN_MEMORY_POOL_FLAGS_VIRTUAL};
        CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&virt_ib, (NVNmemoryPoolBuilder *)&pb_ib) == 1, "init sparse index virtual pool");
        CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&virt_other, (NVNmemoryPoolBuilder *)&pb_ib) == 1, "init second unrelated sparse virtual pool");
        uint64_t ib_base = (uint64_t)(uintptr_t)virt_ib.vp->base;
        // Map two disjoint runs separated by an unmapped hole so ib_is_sparse must return 1.
        CHECK(map(&virt_ib, &phys, 0x200000, 0x20000, 0x20000), "map first sparse index run (128 KB)");
        CHECK(map(&virt_ib, &phys, 0x260000, 0x40000, 0x20000), "map second sparse index run past unmapped hole");
        uint64_t pgen_before = pool_gen_cur();
        CHECK(ib_is_sparse(ib_base + 0x200000) == 1, "ib_is_sparse detects unmapped hole before page_top");
        CHECK(pool_gen_cur() == pgen_before, "ib_is_sparse stays read-only without creating a REACH_SPAN");

        uint64_t g0 = 0; uint32_t off0 = 0, cnt0 = 0;
        CHECK(sib_pages_for(ib_base + 0x200000, &g0, &off0, &cnt0) == 1 && g0 != 0 && off0 == 0,
              "sib_pages_for builds pool-covering sparse index page table");
        int reuse_ok = 1;
        for (uint32_t k = 1; k < 24; k++) {
            uint64_t gk = 0; uint32_t offk = 0, cntk = 0;
            uint64_t addr = ib_base + 0x200000 + (uint64_t)k * 0x1000 + 0x120;
            if (!sib_pages_for(addr, &gk, &offk, &cntk)
                    || gk != g0 + (uint64_t)k * sizeof(uint64_t)
                    || offk != 0x120
                    || cntk != cnt0 - k) {
                reuse_ok = 0;
                break;
            }
        }
        CHECK(reuse_ok, "sib_pages_for reuses one Metal page table across 24 distinct offsets (> SIB_MAPS) with exact GPU offsets and counts");

        // An unrelated second sparse virtual pool mapping bumps global nvn_sparse_gen(),
        // but must NOT rebuild virt_ib's page table (per-pool map_gen stays unchanged).
        uint64_t sg_before = nvn_sparse_gen();
        CHECK(map(&virt_other, &phys, 0x10000, 0x60000, 0x10000), "map page in unrelated sparse pool");
        CHECK(nvn_sparse_gen() > sg_before, "unrelated sparse map advances global sparse_gen");
        uint64_t g_after_other = 0; uint32_t off_after_other = 0, cnt_after_other = 0;
        CHECK(sib_pages_for(ib_base + 0x200000, &g_after_other, &off_after_other, &cnt_after_other) == 1
              && g_after_other == g0 && cnt_after_other == cnt0,
              "sib_pages_for reuses virt_ib page table across unrelated sparse pool streaming");

        // Extending virt_ib itself advances its own map_gen and rebuilds the table to cover the new page_top.
        CHECK(map(&virt_ib, &phys, 0x2a0000, 0x70000, 0x10000), "extend virt_ib page_top");
        uint64_t g_after_self = 0; uint32_t off_after_self = 0, cnt_after_self = 0;
        CHECK(sib_pages_for(ib_base + 0x200000, &g_after_self, &off_after_self, &cnt_after_self) == 1
              && cnt_after_self > cnt0,
              "sib_pages_for rebuilds page table when its own sparse pool extends");

        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt_other);
        h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt_ib);
    }

    h_nvnTextureFinalize(&tx);
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&virt); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&phys);
    mtl_sub_commit(); mtl_drain(); free(mem);
    printf("sparse pool cache: %d checks, %d failed\n", checks, failed); return failed != 0;
} }
