// The set of CPU-written textures (mtl_tex_cpu_written, tex_cpu_written, mtl_tex_release): membership, no duplicates, a released texture leaving it, and lookups of textures
// not in it staying cheap with thousands of consecutive serials in it (a CFSet that hashed serials as numbers probed a whole bucket run per miss: half of Batman: Arkham Knight's
// rendering thread with 6,442 CPU-written textures)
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

static int cpu_pool_live_has(const tex_t *t) {
    os_unfair_lock_lock(&g_cpu_tex_mu);
    const cpu_pool *cp = cpu_pool_get(t->pool, 0);
    int r = cp && nvn_hm_get(&cp->live, &t->serial) != NULL;
    os_unfair_lock_unlock(&g_cpu_tex_mu);
    return r;
}
static int cpu_pool_present(const void *pool) {
    os_unfair_lock_lock(&g_cpu_tex_mu);
    int r = cpu_pool_get(pool, 0) != NULL;
    os_unfair_lock_unlock(&g_cpu_tex_mu);
    return r;
}
static void retired_classification(void) {
    uint8_t mem[2]; pool_t pools[2] = {{.mem=&mem[0]}, {.mem=&mem[1]}};
    tex_t a = {.serial=nvn_new_serial(), .pool=&pools[0], .mem=&mem[0]};
    tex_t b = {.serial=nvn_new_serial(), .pool=&pools[1], .mem=&mem[1]};
    mtl_tex_init(&a); mtl_tex_init(&b);
    mtl_tex_cpu_written(&a); mtl_tex_cpu_written(&b);
    mtl_tex_release(&a);
    CHECK(mtl_cpu_tex_count() == 1 && !cpu_pool_live_has(&a), "release removes live membership");
    CHECK(tex_cpu_written(&a), "recorded snapshots retain CPU classification");
    uint64_t gen = g_ser_gen; mtl_tex_cpu_written(&a);
    CHECK(mtl_cpu_tex_count() == 1 && g_ser_gen == gen, "late repeated marking cannot resurrect a released texture");
    mtl_alias_drop_pool(&pools[0]);
    CHECK(!tex_cpu_written(&a) && tex_cpu_written(&b), "pool cleanup preserves the other pool's live membership");
    // A poll may first discover CPU writes after another thread finalized the texture.
    tex_t late = {.serial=nvn_new_serial(), .pool=&pools[1], .mem=&mem[1]};
    mtl_tex_init(&late); mtl_tex_release(&late); gen = g_ser_gen; mtl_tex_cpu_written(&late);
    CHECK(tex_cpu_written(&late) && mtl_cpu_tex_count() == 1 && g_ser_gen == gen+1, "first marking after release records only retired classification");
    mtl_tex_release(&b); mtl_tex_release(&b);
    CHECK(mtl_cpu_tex_count() == 0 && tex_cpu_written(&b), "repeated release keeps retired snapshots classified");
    mtl_alias_drop_pool(&pools[1]);
    CHECK(!tex_cpu_written(&b) && !tex_cpu_written(&late) && !cpu_pool_present(&pools[0]) && !cpu_pool_present(&pools[1]), "pool cleanup removes all retired classifications");
}
static void descriptor_replacement(void) {
    tex_t a = {.serial=nvn_new_serial()}, b = {.serial=nvn_new_serial()};
    mtl_tex_init(&a); mtl_tex_init(&b);
    mtl_reg_tex(1,&a,NULL); mtl_reg_tex(2,&a,NULL); mtl_reg_tex(3,&a,NULL);
    mtl_reg_tex(2,&b,NULL); mtl_reg_tex(3,NULL,NULL);
    mtl_tex_release(&a);
    CHECK(g_treg[1].retired && !g_treg[2].retired && !g_treg[3].ok, "replacing middle and head descriptors preserves serial ownership");
    mtl_reg_tex(1,&b,NULL); mtl_reg_tex(2,NULL,NULL);
    CHECK(!nvn_hm_get(&g_treg_serial,&a.serial), "replacing the last descriptor removes the old serial");
    mtl_tex_release(&b);
    CHECK(g_treg[1].retired, "the replacement texture retires its current descriptors");
    mtl_reg_tex(1,NULL,NULL);
    CHECK(!g_treg_serial.n, "clearing descriptors removes serial links");
}
static void finalized_upload(int write_after_record) {
    const size_t len = 262144;
    uint8_t *mem = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (mem == MAP_FAILED) abort();
    pool_t pool = {0}; pool_builder_t pb = {.mem=mem, .size=len, .flags=NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pool, (const NVNmemoryPoolBuilder *)&pb), "CPU-cached pool initialized");
    NVNtextureBuilder tb; NVNtexture tex = {0}; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetWidth(&tb, 4); h_nvnTextureBuilderSetHeight(&tb, 4); h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 65536);
    CHECK(h_nvnTextureInitialize(&tex, &tb), "texture without packaged layout initialized");
    tex_t snap = *(const tex_t *)&tex;
    uint8_t pixels[64]; for (int i=0;i<64;i++) pixels[i]=(uint8_t)(i+32);
    NVNcopyRegion region = {0,0,0,4,4,1};
    if (!write_after_record) h_nvnTextureWriteTexels(&tex, NULL, &region, pixels);
    mtl_reg_tex(1, (const tex_t *)&tex, NULL);
    NVNcommandBuffer cmd; CHECK(h_nvnCommandBufferInitialize(&cmd, NULL), "command buffer initialized");
    h_nvnCommandBufferAddCommandMemory(&cmd, (const NVNmemoryPool *)&pool, 0, 65536); h_nvnCommandBufferBeginRecording(&cmd);
    h_nvnCommandBufferCopyTextureToBuffer(&cmd, &tex, NULL, &region, (uint64_t)mem+131072, 0);
    NVNcommandHandle handle = h_nvnCommandBufferEndRecording(&cmd);
    if (write_after_record) h_nvnTextureWriteTexels(&tex, NULL, &region, pixels);
    // Cached descriptor views must not own every upload after its API object
    // is finalized. Two IDs and a compatible view exercise all lookup caches.
    mtl_reg_tex(2, (const tex_t *)&tex, NULL);
    mtl_sub_begin();
    id<MTLTexture> before = tex_by_id(1), second = tex_by_id(2); uint64_t compatible_id = 0;
    CHECK(before && second && g_treg[1].view && g_treg[2].view, "live descriptors cache their texture");
    CHECK(tex_fit(2, second, MTLTextureType2DArray, NVN_DPF_FLOAT, &compatible_id) && g_treg[2].alt, "live descriptor caches a compatible view");
    CHECK(mtl_wait(mtl_sub_commit(),5000000000ull), "initial descriptor uploads completed");
    h_nvnTextureFinalize(&tex);
    CHECK(mtl_cpu_tex_count() == 0, "finalized texture leaves the live CPU set");
    CHECK(!g_treg[1].view && !g_treg[2].view && !g_treg[2].alt, "finalization retires every descriptor's cached views");
    // Reuse the API object: commands and registered descriptors must use their snapshots.
    memset(&tex, 0xa5, sizeof tex);
    state_reset(); memset(&R,0,sizeof R); mtl_sub_begin(); mtl_exec(nvn_rec_linear(handle, NULL));
    CHECK(mtl_wait(mtl_sub_commit(),5000000000ull), "recorded texture readback completed");
    CHECK(!mtl_last_commit_error(), "recorded texture readback has no GPU error");
    CHECK(!memcmp(mem+131072, pixels, sizeof pixels), "finalized command snapshot uploads CPU-written pixels");
    mtl_sub_begin(); id<MTLTexture> registered = tex_by_id(1);
    CHECK(registered && registered.width == 4, "finalized registered descriptor resolves a Metal texture");
    CHECK(tex_fit(2, tex_by_id(2), MTLTextureType2DArray, NVN_DPF_FLOAT, &compatible_id), "late compatible view resolves");
    CHECK(mtl_wait(mtl_sub_commit(),5000000000ull), "registered descriptor upload completed");
    CHECK(g_treg[1].view && g_treg[2].view && g_treg[2].alt && !g_treg[1].transient_sub && !g_treg[2].transient_sub, "owner-held retired descriptor views stay cached across submissions");
    // Resolve again: a retired serial may already hold an NvPkg in the ghost cache.
    mtl_sub_begin(); mtl_exec(nvn_rec_linear(handle, NULL));
    CHECK(mtl_wait(mtl_sub_commit(),5000000000ull), "recorded snapshot can be replayed again");
    CHECK(!memcmp(mem+131072, pixels, sizeof pixels), "replayed retired snapshot keeps its CPU content");
    h_nvnCommandBufferFinalize(&cmd);
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pool);
    CHECK(!g_treg[1].view && !g_treg[2].view && !g_treg[2].alt, "pool finalization retires owner-held descriptor views");
    CHECK(!tex_cpu_written(&snap), "pool finalization drops retired CPU classification");
    mtl_reg_tex(1,NULL,NULL); mtl_reg_tex(2,NULL,NULL);
    defer_drain(); munmap(mem,len);
}
// nvnMemoryPoolFinalize on a game thread while the submit thread walks the texture IDs (pool_gpu, holding g_rmu): the finalize dropped the pool's CPU-written classification before it
// marked the pool's IDs gone, so a walk in between found a live ID, a pool still set and a texture no longer CPU-written, and tex_mtl_ handed out its packaged entry (an NvPkg) as the
// texture: "-[NvPkg buffer]: unrecognized selector" in tex_by_id (Ocarina of Time, reference/nvn-objects.md). Here the test holds g_rmu as the walk does while another thread finalizes
static void *finalize_pool(void *pool) { h_nvnMemoryPoolFinalize((NVNmemoryPool *)pool); return NULL; }
static void finalize_during_walk(void) {
    const size_t len = 262144;
    uint8_t *mem = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (mem == MAP_FAILED) abort();
    pool_t pool = {0}; pool_builder_t pb = {.mem=mem, .size=len, .flags=NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pool, (const NVNmemoryPoolBuilder *)&pb), "CPU-cached pool initialized");
    NVNtextureBuilder tb; NVNtexture tex = {0}; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetWidth(&tb, 4); h_nvnTextureBuilderSetHeight(&tb, 4); h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 65536);
    CHECK(h_nvnTextureInitialize(&tex, &tb), "texture initialized");
    uint64_t serial = ((tex_t *)&tex)->serial;
    uint8_t pixels[64]; for (int i=0;i<64;i++) pixels[i]=(uint8_t)(i+32);
    NVNcopyRegion region = {0,0,0,4,4,1};
    h_nvnTextureWriteTexels(&tex, NULL, &region, pixels);
    mtl_reg_tex(1, (const tex_t *)&tex, NULL);
    mtl_sub_begin();
    os_unfair_lock_lock(&g_rmu);
    id<MTLTexture> first = tex_by_id(1);
    CHECK(first && first.width == 4, "the packaged texture resolves");
    CHECK([tex_get(serial) isKindOfClass:[NvPkg class]], "its table entry is an NvPkg");
    pthread_t th; pthread_create(&th, NULL, finalize_pool, &pool);
    usleep(100000);   // the finalize runs as far as it can while the walk holds g_rmu
    CHECK(tex_cpu_written((const tex_t *)&tex), "the pool's classification stays while a walk can still find its IDs live");
    id again = tex_mtl((const tex_t *)&tex);
    CHECK(again && ![again isKindOfClass:[NvPkg class]], "tex_mtl does not hand out the NvPkg during the finalize");
    os_unfair_lock_unlock(&g_rmu);
    pthread_join(th, NULL);
    CHECK(!tex_cpu_written((const tex_t *)&tex) && g_treg[1].gone, "after the finalize the ID is gone and the classification dropped");
    os_unfair_lock_lock(&g_rmu); id after = tex_by_id(1); os_unfair_lock_unlock(&g_rmu);
    CHECK(![after isKindOfClass:[NvPkg class]], "the gone ID does not hand out the NvPkg either");
    CHECK(mtl_wait(mtl_sub_commit(),5000000000ull), "submission completed");
    mtl_reg_tex(1,NULL,NULL); h_nvnTextureFinalize(&tex);
    defer_drain(); munmap(mem,len);
}
// nvn_ft_poll: a registered texture whose storage the GPU wrote after the CPU's rewrite is left to the GPU and stays registered, so the CPU's next rewrite is still uploaded
static void poll_asks_again(void) {
    const size_t len = 1 << 20;
    uint8_t *mem = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (mem == MAP_FAILED) abort();
    pool_t pool = {0}; pool_builder_t pb = {.mem=mem, .size=len, .flags=NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pool, (const NVNmemoryPoolBuilder *)&pb), "CPU-cached pool initialized");
    NVNtextureBuilder tb; NVNtexture tex = {0}; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetWidth(&tb, 256); h_nvnTextureBuilderSetHeight(&tb, 256); h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 65536);
    CHECK(h_nvnTextureInitialize(&tex, &tb), "texture initialized");
    tex_t *t = (tex_t *)&tex;
    CHECK(nvn_ft_tracked(t->serial), "the texture is registered");
    dm_guest_write_prepare(t->mem, t->L.size); memset(t->mem, 0x40, t->L.size);
    mtl_tex_gpu_written(t);
    nvn_ft_poll();
    CHECK(!tex_cpu_written(t) && nvn_ft_tracked(t->serial), "a rewrite the GPU wrote over afterwards is left to the GPU, and the texture stays registered");
    dm_guest_write_prepare(t->mem, t->L.size); memset(t->mem, 0x80, t->L.size);
    nvn_ft_poll();
    CHECK(tex_cpu_written(t) && !nvn_ft_tracked(t->serial), "the CPU's next rewrite is uploaded");
    h_nvnTextureFinalize(&tex); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pool);
    defer_drain(); munmap(mem, len);
}
// A copy's Finalize ends only the copy (own_tex_end_locked): the texture the object it was initialized in still holds stays registered for the CPU's writes, and the CPU's next
// rewrite is still uploaded. A copy initialized again as another texture leaves it registered too. The texture's own Finalize, or its own object initialized again, ends the
// registration (GitHub issue #2975)
static void copy_finalize_keeps_registration(void) {
    const size_t len = 1 << 20;
    uint8_t *mem = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (mem == MAP_FAILED) abort();
    pool_t pool = {0}; pool_builder_t pb = {.mem=mem, .size=len, .flags=NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pool, (const NVNmemoryPoolBuilder *)&pb), "CPU-cached pool initialized");
    NVNtextureBuilder tb; NVNtexture tex = {0}; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetWidth(&tb, 256); h_nvnTextureBuilderSetHeight(&tb, 256); h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 65536);
    CHECK(h_nvnTextureInitialize(&tex, &tb), "texture initialized");
    tex_t *t = (tex_t *)&tex; uint64_t serial = t->serial;
    NVNtexture copy = tex; h_nvnTextureFinalize(&copy);
    CHECK(nvn_ft_tracked(serial), "a copy's Finalize leaves the texture registered");
    NVNtexture again = tex; h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 4 * 65536);
    CHECK(h_nvnTextureInitialize(&again, &tb), "a copy initialized again as another texture");
    uint64_t other = ((tex_t *)&again)->serial;
    CHECK(nvn_ft_tracked(serial) && nvn_ft_tracked(other), "the texture stays registered, beside the new one");
    h_nvnTextureFinalize(&again);
    CHECK(!nvn_ft_tracked(other), "the new one's own Finalize ends its registration");
    dm_guest_write_prepare(t->mem, t->L.size); memset(t->mem, 0x66, t->L.size);
    nvn_ft_poll();
    CHECK(tex_cpu_written(t), "the CPU's rewrite after the copies' Finalize is uploaded");
    NVNtexture own = {0}; h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 8 * 65536);
    CHECK(h_nvnTextureInitialize(&own, &tb), "a third texture initialized");
    uint64_t third = ((tex_t *)&own)->serial;
    CHECK(h_nvnTextureInitialize(&own, &tb) && nvn_ft_tracked(((tex_t *)&own)->serial) && !nvn_ft_tracked(third), "its own object initialized again ends its old registration");
    uint64_t fourth = ((tex_t *)&own)->serial;
    h_nvnTextureFinalize(&own);
    CHECK(!nvn_ft_tracked(fourth), "its own Finalize ends the registration");
    h_nvnTextureFinalize(&tex);
    CHECK(!nvn_ft_tracked(serial), "the uploaded texture stays unregistered after Finalize");
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pool);
    defer_drain(); munmap(mem, len);
}
// Finalizing a memory pool before its texture objects drops those textures from g_ft (ft_drop_pool), so a later nvn_ft_poll neither hashes unmapped edge pages (small texture,
// ie <= ia) nor dereferences a freed NVNmemoryPool / resurrects g_cpu_pools (large texture, ie > ia), while another pool's tracked textures keep working.
static void pool_finalize_drops_registration(void) {
    const size_t len = 1 << 20;
    uint8_t *mem = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    uint8_t *other_mem = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (mem == MAP_FAILED || other_mem == MAP_FAILED) abort();
    pool_t *pool = calloc(1, sizeof *pool), other = {0};
    pool_builder_t pb = {.mem=mem, .size=len, .flags=NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    pool_builder_t ob = {.mem=other_mem, .size=len, .flags=NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)pool, (const NVNmemoryPoolBuilder *)&pb), "pool to finalize initialized");
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&other, (const NVNmemoryPoolBuilder *)&ob), "surviving pool initialized");
    NVNtextureBuilder tb; NVNtexture small = {0}, large = {0}, keep = {0};
    h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetWidth(&tb, 16); h_nvnTextureBuilderSetHeight(&tb, 16);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)pool, 0x200);
    CHECK(h_nvnTextureInitialize(&small, &tb), "small texture on finalized pool initialized");
    h_nvnTextureBuilderSetWidth(&tb, 256); h_nvnTextureBuilderSetHeight(&tb, 256);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)pool, 65536);
    CHECK(h_nvnTextureInitialize(&large, &tb), "large texture on finalized pool initialized");
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&other, 65536);
    CHECK(h_nvnTextureInitialize(&keep, &tb), "texture on surviving pool initialized");
    uint64_t s_small = ((tex_t *)&small)->serial, s_large = ((tex_t *)&large)->serial, s_keep = ((tex_t *)&keep)->serial;
    CHECK(nvn_ft_tracked(s_small) && nvn_ft_tracked(s_large) && nvn_ft_tracked(s_keep), "all three textures registered before pool Finalize");
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)pool);
    CHECK(!nvn_ft_tracked(s_small) && !nvn_ft_tracked(s_large) && nvn_ft_tracked(s_keep), "pool Finalize drops its textures from g_ft and keeps the other pool's");
    // Unmap the backing memory and poison + free the pool object before polling, as a game may do before finalizing its texture objects.
    munmap(mem, len);
    void *dead_pool = pool;
    memset(pool, 0xa5, sizeof *pool);
    free(pool);
    tex_t *tk = (tex_t *)&keep;
    dm_guest_write_prepare(tk->mem, tk->L.size); memset(tk->mem, 0x77, tk->L.size);
    nvn_ft_poll();
    CHECK(tex_cpu_written(tk) && !nvn_ft_tracked(s_keep), "surviving pool's texture is still uploaded by nvn_ft_poll");
    CHECK(!cpu_pool_present(dead_pool), "poll does not resurrect cpu_pool for the finalized pool");
    h_nvnTextureFinalize(&small); h_nvnTextureFinalize(&large); h_nvnTextureFinalize(&keep);
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&other);
    defer_drain(); munmap(other_mem, len);
}
// Writes beside a registered texture (ft_written): storage 0x200 past a host page shares its first and last pages with other data. A write there leaves the texture registered and
// not CPU-written, at the poll and at first use (nvn_ft_written); a write of the texture's own bytes in those pages, or of a page wholly inside it, is still taken as written.
// The Great Ace Attorney Chronicles' window textures and render targets lie so beside textures it fills from the CPU, and were all made CPU-written
static void poll_beside(void) {
    const size_t len = 4 << 20, pg = (size_t)getpagesize(), off = 4 * pg + 0x200;
    uint8_t *mem = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (mem == MAP_FAILED) abort();
    pool_t pool = {0}; pool_builder_t pb = {.mem=mem, .size=len, .flags=NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pool, (const NVNmemoryPoolBuilder *)&pb), "CPU-cached pool initialized");
    NVNtextureBuilder tb; NVNtexture a = {0}, b = {0}; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetWidth(&tb, 256); h_nvnTextureBuilderSetHeight(&tb, 256); h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, (ptrdiff_t)off);
    CHECK(h_nvnTextureInitialize(&a, &tb), "texture a initialized");
    tex_t *ta = (tex_t *)&a;
    size_t boff = (off + ta->L.size + 2 * pg) & ~(pg - 1); boff += 0x200;   // b: two pages on, 0x200 past a page too
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, (ptrdiff_t)boff);
    CHECK(h_nvnTextureInitialize(&b, &tb), "texture b initialized");
    tex_t *tb_ = (tex_t *)&b;
    CHECK(ta->L.size > 2 * pg && nvn_ft_tracked(ta->serial) && nvn_ft_tracked(tb_->serial), "both registered, each with pages wholly inside");
    // beside a: the bytes before it in its first page, and after it in its last
    uint8_t *before = ta->mem - 0x100, *after = ta->mem + ta->L.size + 0x40;
    dm_guest_write_prepare(before, 0x100); memset(before, 0x5a, 0x100);
    dm_guest_write_prepare(after, 0x40); memset(after, 0x5a, 0x40);
    nvn_ft_poll();
    CHECK(!tex_cpu_written(ta) && nvn_ft_tracked(ta->serial), "a write beside it, in the pages it shares, does not make it CPU-written (poll)");
    dm_guest_write_prepare(after, 0x40); memset(after, 0x33, 0x40);   // again, after the restamp
    nvn_ft_poll();
    CHECK(!tex_cpu_written(ta) && nvn_ft_tracked(ta->serial), "nor a second write beside it");
    dm_guest_write_prepare(ta->mem + ta->L.size - 4, 4); ta->mem[ta->L.size - 1] ^= 0xff;
    nvn_ft_poll();
    CHECK(tex_cpu_written(ta) && !nvn_ft_tracked(ta->serial), "a write of its own bytes in its last page is uploaded");
    // b at first use: a write beside it, then one into a page wholly inside it
    uint8_t *bb = tb_->mem - 0x80;
    dm_guest_write_prepare(bb, 0x80); memset(bb, 0x11, 0x80);
    CHECK(!nvn_ft_written(tb_) && nvn_ft_tracked(tb_->serial) && !tex_cpu_written(tb_), "a write beside it does not make it CPU-written at first use");
    uint8_t *mid = (uint8_t *)(((uintptr_t)tb_->mem + 2 * pg) & ~(uintptr_t)(pg - 1));
    dm_guest_write_prepare(mid, 1); mid[0] = 1;
    CHECK(nvn_ft_written(tb_) && tex_cpu_written(tb_), "a write of a page wholly inside it does");
    // c: COMPRESSIBLE (out of the first-use rule, as GAAC's targets), resolved as a GPU texture that can be rendered into: a write beside it does not make it CPU-written
    size_t coff = (boff + tb_->L.size + 2 * pg) & ~(pg - 1); coff += 0x200;
    NVNtexture c = {0};
    h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_COMPRESSIBLE); h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, (ptrdiff_t)coff);
    CHECK(h_nvnTextureInitialize(&c, &tb), "texture c initialized");
    tex_t *tc = (tex_t *)&c;
    mtl_sub_begin(); id<MTLTexture> hc = tex_mtl(tc); CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "c resolved");
    CHECK(hc && mtl_tex_gpu_owned(tc->serial) && nvn_ft_tracked(tc->serial), "c is a GPU texture that can be rendered into, still registered");
    uint8_t *cb = tc->mem - 0x80;
    dm_guest_write_prepare(cb, 0x80); memset(cb, 0x22, 0x80);
    nvn_ft_poll();
    CHECK(!tex_cpu_written(tc) && mtl_tex_gpu_owned(tc->serial), "a write beside a GPU texture leaves it the GPU's, not CPU-written");
    h_nvnTextureFinalize(&a); h_nvnTextureFinalize(&b); h_nvnTextureFinalize(&c); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pool);
    defer_drain(); munmap(mem, len);
}
// Shared edge pages written repeatedly by neighboring CPU data without changing the texture's own bytes (FT_HOT_EDGE_THRESH = 2)
// are demoted to writable hash-checked slices (g_ft_hot): further neighbor writes take zero write-protection faults, while a real CPU
// write to the texture's own bytes on that demoted hot edge is still caught and uploaded by nvn_ft_poll.
static void hot_edge_demotion(void) {
    const size_t pg = (size_t)getpagesize(), len = 4 * pg;
    uint8_t *mem = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (mem == MAP_FAILED) abort();
    pool_t pool = {0}; pool_builder_t pb = {.mem = mem, .size = len, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pool, (const NVNmemoryPoolBuilder *)&pb), "hot_edge_demotion: pool initialized");
    // Tiny 4x4 RGBA8 texture (512 bytes) inside page 1, sharing that 16 KB host page with a neighboring buffer at offset 0.
    NVNtextureBuilder tb; NVNtexture tex = {0}; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetWidth(&tb, 4); h_nvnTextureBuilderSetHeight(&tb, 4); h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, (ptrdiff_t)(pg + 0x200));
    CHECK(h_nvnTextureInitialize(&tex, &tb), "hot_edge_demotion: tiny texture initialized");
    tex_t *t = (tex_t *)&tex;
    CHECK(nvn_ft_tracked(t->serial), "hot_edge_demotion: tiny texture registered");
    volatile uint8_t *neighbor = mem + pg;
    // First two neighbor writes fault and trigger edge demotion on the second poll.
    neighbor[0] = 0x11; nvn_ft_poll();
    CHECK(!tex_cpu_written(t) && nvn_ft_tracked(t->serial), "hot_edge_demotion: 1st neighbor write skipped");
    neighbor[0] = 0x22; nvn_ft_poll();
    CHECK(!tex_cpu_written(t) && nvn_ft_tracked(t->serial), "hot_edge_demotion: 2nd neighbor write demotes edge");
    uint64_t f0, p0, f1, p1;
    nvn_dirty_stats(&f0, &p0);
    for (int i = 0; i < 20; i++) {
        neighbor[0] = (uint8_t)(0x30 + i);
        nvn_ft_poll();
    }
    nvn_dirty_stats(&f1, &p1);
    CHECK(f1 == f0, "hot_edge_demotion: 20 subsequent neighbor writes cause zero write-protection faults");
    CHECK(!tex_cpu_written(t) && nvn_ft_tracked(t->serial), "hot_edge_demotion: texture stays untriggered by neighbor writes");
    // Now write the texture's own bytes on that writable hot page: hash polling must still catch and upload it.
    t->mem[0] = 0xaa;
    nvn_ft_poll();
    CHECK(tex_cpu_written(t) && !nvn_ft_tracked(t->serial), "hot_edge_demotion: real write on demoted hot edge is still caught and uploaded");
    h_nvnTextureFinalize(&tex); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pool);
    defer_drain(); munmap(mem, len);
}
// Unresolved all-zero CPU writes (e.g. engine zero-initializing a fresh render-target pool) must not falsely promote a texture
// to CPU-written; the texture stays registered so a later non-zero CPU write still uploads.
static void unresolved_zero_stays_gpu(void) {
    const size_t pg = (size_t)getpagesize(), len = 1 << 20;
    uint8_t *mem = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (mem == MAP_FAILED) abort();
    pool_t pool = {0}; pool_builder_t pb = {.mem = mem, .size = len, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pool, (const NVNmemoryPoolBuilder *)&pb), "unresolved_zero: pool initialized");
    NVNtextureBuilder tb; NVNtexture a = {0}, b = {0}; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetWidth(&tb, 128); h_nvnTextureBuilderSetHeight(&tb, 128); h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, (ptrdiff_t)pg);
    CHECK(h_nvnTextureInitialize(&a, &tb), "unresolved_zero: tex a initialized");
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, (ptrdiff_t)(pg + 0x40000));
    CHECK(h_nvnTextureInitialize(&b, &tb), "unresolved_zero: tex b initialized");
    tex_t *ta = (tex_t *)&a, *tb_ = (tex_t *)&b;
    // Write zeros via CPU fault into both a (checked by nvn_ft_poll) and b (checked by nvn_ft_written).
    dm_guest_write_prepare(ta->mem, ta->L.size); memset(ta->mem, 0, ta->L.size);
    nvn_ft_poll();
    CHECK(!tex_cpu_written(ta) && nvn_ft_tracked(ta->serial), "unresolved_zero: poll keeps zeroed unresolved texture out of CPU-written set");
    dm_guest_write_prepare(tb_->mem, tb_->L.size); memset(tb_->mem, 0, tb_->L.size);
    CHECK(!nvn_ft_written(tb_) && !tex_cpu_written(tb_) && nvn_ft_tracked(tb_->serial), "unresolved_zero: first-use check keeps zeroed unresolved texture out of CPU-written set");
    // Now write non-zero texels: both paths must detect and upload.
    dm_guest_write_prepare(ta->mem, ta->L.size); memset(ta->mem, 0x55, ta->L.size);
    nvn_ft_poll();
    CHECK(tex_cpu_written(ta) && !nvn_ft_tracked(ta->serial), "unresolved_zero: subsequent non-zero write uploads via poll");
    dm_guest_write_prepare(tb_->mem, tb_->L.size); memset(tb_->mem, 0x66, tb_->L.size);
    CHECK(nvn_ft_written(tb_) && tex_cpu_written(tb_) && !nvn_ft_tracked(tb_->serial), "unresolved_zero: subsequent non-zero write uploads via first-use check");
    h_nvnTextureFinalize(&a); h_nvnTextureFinalize(&b); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pool);
    defer_drain(); munmap(mem, len);
}
// Once a GPU-owned texture with interior whole pages returns MTL_REWRITE_GPU_NOW, it switches to interior_only tracking so
// neighbor writes on its shared edge pages stop faulting, while an interior CPU rewrite still triggers upload.
static void gpu_owned_interior_only(void) {
    const size_t pg = (size_t)getpagesize(), len = 1 << 20, off = 2 * pg + 0x200;
    uint8_t *mem = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (mem == MAP_FAILED) abort();
    pool_t pool = {0}; pool_builder_t pb = {.mem = mem, .size = len, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pool, (const NVNmemoryPoolBuilder *)&pb), "gpu_owned_interior: pool initialized");
    NVNtextureBuilder tb; NVNtexture tex = {0}; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetWidth(&tb, 256); h_nvnTextureBuilderSetHeight(&tb, 256); h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, (ptrdiff_t)off);
    CHECK(h_nvnTextureInitialize(&tex, &tb), "gpu_owned_interior: texture initialized");
    tex_t *t = (tex_t *)&tex;
    dm_guest_write_prepare(t->mem, t->L.size); memset(t->mem, 0x40, t->L.size);
    mtl_tex_gpu_written(t);
    nvn_ft_poll();
    CHECK(!tex_cpu_written(t) && nvn_ft_tracked(t->serial), "gpu_owned_interior: GPU-owned texture stays registered");
    volatile uint8_t *neighbor = mem + 2 * pg;
    neighbor[0] = 0x11; nvn_ft_poll();   // at most one fault to unprotect the edge page once interior_only is active
    uint64_t f0, p0, f1, p1;
    nvn_dirty_stats(&f0, &p0);
    for (int i = 0; i < 10; i++) {
        neighbor[0] = (uint8_t)(0x20 + i);
        nvn_ft_poll();
    }
    nvn_dirty_stats(&f1, &p1);
    CHECK(f1 == f0, "gpu_owned_interior: neighbor edge writes cause zero faults after interior_only transition");
    // Rewriting an interior whole page must clear gws_owned and upload.
    uint8_t *mid = (uint8_t *)(((uintptr_t)t->mem + 2 * pg) & ~(uintptr_t)(pg - 1));
    mid[0] = 0x99;
    nvn_ft_poll();
    CHECK(tex_cpu_written(t) && !nvn_ft_tracked(t->serial), "gpu_owned_interior: interior CPU rewrite still uploads");
    h_nvnTextureFinalize(&tex); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pool);
    defer_drain(); munmap(mem, len);
}
// Depth/stencil formats stay out of g_ft; IMAGE textures, block-compressed or not, are tracked.
// Large (>16 MB, g_ft_large) textures are picked up by nvn_ft_poll via the dirty-page log ring.
static void excluded_and_large_dlog(void) {
    const size_t len = 24u << 20;
    uint8_t *mem = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (mem == MAP_FAILED) abort();
    pool_t pool = {0}; pool_builder_t pb = {.mem = mem, .size = len, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pool, (const NVNmemoryPoolBuilder *)&pb), "excluded_and_large: pool initialized");
    NVNtextureBuilder tb; NVNtexture t_depth = {0}, t_img = {0}, t_bc_img = {0}, t_large = {0};
    h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetWidth(&tb, 64); h_nvnTextureBuilderSetHeight(&tb, 64);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_DEPTH32F);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 0);
    CHECK(h_nvnTextureInitialize(&t_depth, &tb) && !nvn_ft_tracked(((tex_t *)&t_depth)->serial), "excluded_and_large: depth texture not tracked");
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_IMAGE);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 0x10000);
    CHECK(h_nvnTextureInitialize(&t_img, &tb) && nvn_ft_tracked(((tex_t *)&t_img)->serial), "excluded_and_large: uncompressed IMAGE is tracked until its first use");
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA_DXT1);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 0x20000);
    CHECK(h_nvnTextureInitialize(&t_bc_img, &tb) && nvn_ft_tracked(((tex_t *)&t_bc_img)->serial), "excluded_and_large: compressed IMAGE is tracked");
    // 2048x2560 RGBA8 = 20 MB > FT_LARGE_BYTES (16 MB) -> routed through g_ft_large + dirty-page log ring.
    h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetWidth(&tb, 2048); h_nvnTextureBuilderSetHeight(&tb, 2560);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 0x100000);
    CHECK(h_nvnTextureInitialize(&t_large, &tb), "excluded_and_large: 20 MB texture initialized");
    tex_t *tl = (tex_t *)&t_large;
    CHECK(tl->L.size > (16u << 20) && nvn_ft_tracked(tl->serial), "excluded_and_large: >16 MB texture registered");
    tl->mem[10u << 20] = 0x77;
    nvn_ft_poll();
    CHECK(tex_cpu_written(tl) && !nvn_ft_tracked(tl->serial), "excluded_and_large: >16 MB texture caught via dirty-page log ring");
    h_nvnTextureFinalize(&t_depth); h_nvnTextureFinalize(&t_img); h_nvnTextureFinalize(&t_bc_img); h_nvnTextureFinalize(&t_large);
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pool);
    defer_drain(); munmap(mem, len);
}
static int resident(id o) { os_unfair_lock_lock(&g_res_mu); int r = [g_res_objects containsObject:o]; os_unfair_lock_unlock(&g_res_mu); return r; }
static void settle(void) { for (int i = 0; i < 2; i++) { g_fence++; pthread_mutex_lock(&g_done_mu); g_done = g_fence; pthread_mutex_unlock(&g_done_mu); defer_drain_wait(); } }   // the GPU passed every fence, and no completion handler's drain is still releasing
// The GPU's first write over a texture taken from its storage (cpu_unc_drop): every serial that held the package now holds its texture, the package goes, and the serials go one by
// one, the last through the ghost table. The texture stays resident while any serial entry, live or finalized, holds it, and leaves the residency set with the last. Ocarina of Time's
// 260x260 terrain tiles handed over this way left the set with the package, or with the first holder a ghost eviction dropped, while still drawn: GPU address faults (#1326)
static void handover_holders(void) {
    const size_t len = 262144;
    uint8_t *mem = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (mem == MAP_FAILED) abort();
    memset(mem + 65536, 0x5a, 4096);   // what the CPU wrote before the first use
    pool_t pool = {0}; pool_builder_t pb = {.mem=mem, .size=len, .flags=NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pool, (const NVNmemoryPoolBuilder *)&pb), "hand-over: pool initialized");
    NVNtextureBuilder tb; NVNtexture a = {0}, b = {0}; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetWidth(&tb, 4); h_nvnTextureBuilderSetHeight(&tb, 4); h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 65536);
    CHECK(h_nvnTextureInitialize(&a, &tb) && h_nvnTextureInitialize(&b, &tb), "hand-over: two texture objects over the same storage");
    uint64_t sa = ((tex_t *)&a)->serial, sb = ((tex_t *)&b)->serial;
    mtl_sub_begin();
    id<MTLTexture> ta = tex_mtl((const tex_t *)&a), tb2 = tex_mtl((const tex_t *)&b);
    CHECK(ta && ta == tb2 && [tex_get(sa) isKindOfClass:[NvPkg class]] && tex_get(sa) == tex_get(sb), "hand-over: both resolve to one package taken from the storage");
    mtl_tex_gpu_written((const tex_t *)&a);   // the GPU writes over the storage
    cpu_unc_drop();
    CHECK(tex_get(sa) == (id)ta && tex_get(sb) == (id)ta, "hand-over: both serials hold the package's texture");
    NVNtexture c = {0}; CHECK(h_nvnTextureInitialize(&c, &tb), "hand-over: a new texture object over the same storage");
    id<MTLTexture> tc = tex_mtl((const tex_t *)&c);
    CHECK(tc && tc != ta, "hand-over: the new object gets a texture of its own");
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "hand-over: submission completed");
    settle();
    CHECK(resident(ta), "hand-over: the package's release leaves the texture resident for its serials");
    h_nvnTextureFinalize(&a); settle();
    CHECK(resident(ta), "hand-over: one serial's release leaves it resident for the other");
    tex_put(sa, ta);   // a record of the finalized object replayed: its serial resolves through the ghost table
    h_nvnTextureFinalize(&b); settle();
    CHECK(resident(ta), "hand-over: a finalized serial in the ghost table keeps it resident");
    atomic_fetch_add(&g_cur_frame, GHOST_IDLE);   // not resolved for that long: the entries that come past NGHOST evict it
    for (uint64_t i = 0; i < NGHOST; i++) tex_put((1ull << 61) + i, [NSObject new]);
    settle();
    os_unfair_lock_lock(&g_smu); int left = own_stats_locked().retire_wait; os_unfair_lock_unlock(&g_smu);
    CHECK(!resident(ta) && !left, "hand-over: the last holder's release takes it out of the residency set");
    h_nvnTextureFinalize(&c); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pool); settle();
    CHECK(!resident(tc), "hand-over: the pool's own texture goes with the pool");
    munmap(mem, len);
}
// Retirement's two conditions, one after the other: the queue waits for the fence of the submission in flight at the retirement (completion), then asks the owner (eligibility,
// own_retire_locked). An object an entry holds waits in the owner; its last count going hands it back behind the submission then in flight, so the entry's last encodings complete
// before it leaves the residency set. The entry here holds a view of the texture (an sRGB / linear twin's): the entry's own drop retires the view, and only the owner's hand-back
// retires the texture. commit_one() puts a submission in flight (without one the retirement waits for nothing: defer_fence_now); one step of the GPU, fence(), completes all committed
static void commit_one(void) { g_fence++; }
static void fence(void) { g_fence++; pthread_mutex_lock(&g_done_mu); g_done = g_fence; pthread_mutex_unlock(&g_done_mu); defer_drain(); }
static void retire_after_completion(void) {
    id<MTLTexture> x = [g_dev newTextureWithDescriptor:[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:4 height:4 mipmapped:NO]];
    res_add(x); res_commit();
    uint64_t k = (1ull << 62) + 990001; tex_put(k, [x newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm]);   // a serial's entry holds a view of it
    os_unfair_lock_lock(&g_smu); uint32_t w0 = own_stats_locked().retire_wait; os_unfair_lock_unlock(&g_smu);
    commit_one();
    defer_obj_release(x);   // retired: behind the submission now in flight
    defer_drain();
    CHECK(resident(x), "retire: before its fence passes, a retired texture stays resident (the queue does not ask the owner yet)");
    fence();
    os_unfair_lock_lock(&g_smu); uint32_t w1 = own_stats_locked().retire_wait; os_unfair_lock_unlock(&g_smu);
    CHECK(resident(x) && w1 == w0 + 1, "retire: its fence passed, an entry still holds it: it stays resident and waits in the owner");
    commit_one();
    serial_del(k);   // the last entry goes: handed back behind the submission in flight
    os_unfair_lock_lock(&g_smu); uint32_t w2 = own_stats_locked().retire_wait; os_unfair_lock_unlock(&g_smu);
    defer_drain();
    CHECK(resident(x) && w2 == w0, "retire: handed back, it stays resident until the submission in flight when its last entry went completes");
    fence(); res_commit();
    CHECK(!resident(x), "retire: then it leaves the residency set");
}
// The same two conditions across threads, as the host runs them: a completion handler's drain (defer_drain, its try of g_smu) while the submit thread's entries come
// and go. One live entry holds a view of the texture throughout, so whatever the interleaving it must never leave the residency set; the other thread retires it again
// and again and passes fences. When that entry goes too, the owner hands the texture back and it leaves after the next fence. TSan: the shared state is the owner's
// (under g_smu), the queue's (g_deferred_mu) and the residency set's (g_res_mu)
enum { CHURN = 4000 };
static _Atomic int g_churn_done, g_lost_residency;
static id<MTLTexture> g_churn_x;
static void *retirer(void *arg) {
    (void)arg;
    for (int i = 0; !atomic_load(&g_churn_done); i++) { if (!(i % 8)) defer_obj_release(g_churn_x); fence(); }
    return NULL;
}
static void retire_across_threads(void) {
    @autoreleasepool {
    id<MTLTexture> x = g_churn_x = [g_dev newTextureWithDescriptor:[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:4 height:4 mipmapped:NO]];
    res_add(x); res_commit();
    uint64_t hold = (1ull << 62) + 990101, churn = (1ull << 62) + 990102, ghost = 990103;
    tex_put(hold, [x newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm]);
    pthread_t t; atomic_store(&g_churn_done, 0); atomic_store(&g_lost_residency, 0);
    pthread_create(&t, NULL, retirer, NULL);
    for (int i = 0; i < CHURN; i++) {   // the texture, a view of it, a finalized serial's ghost entry: put and taken away
        id o = i % 3 == 0 ? (id)x : (id)[x newTextureViewWithPixelFormat:MTLPixelFormatRGBA8Unorm];
        tex_put(i % 3 == 2 ? ghost : churn, o);
        serial_del(churn);
        if (!resident(x)) atomic_store(&g_lost_residency, 1);
    }
    atomic_store(&g_churn_done, 1); pthread_join(t, NULL);
    CHECK(!atomic_load(&g_lost_residency) && resident(x), "across threads: held by a live entry's view, the texture never left the residency set");
    atomic_fetch_add(&g_cur_frame, GHOST_IDLE);   // idle, the ghost entry goes as newer ones come
    for (uint64_t i = 0; i < NGHOST; i++) tex_put((1ull << 61) + 1000 + i, [NSObject new]);
    serial_del(hold); settle(); res_commit();
    os_unfair_lock_lock(&g_smu); uint32_t waiting = own_stats_locked().retire_wait; char why[256] = ""; int ok = own_check_locked(why, sizeof why); os_unfair_lock_unlock(&g_smu);
    CHECK(!resident(x) && !waiting, "across threads: its last entry gone, it is handed back and leaves the residency set");
    if (!ok) fprintf(stderr, "owner: %s\n", why);
    CHECK(ok, "across threads: the owner's counts and waiting objects agree with its tables");
    g_churn_x = nil;
    }
}
@interface TestDeferProbe : NSObject { @public dispatch_semaphore_t entered, gate; int *done; } @end
@implementation TestDeferProbe
- (void)dealloc { dispatch_semaphore_signal(entered); dispatch_semaphore_wait(gate, DISPATCH_TIME_FOREVER); *done = 1; }
@end
static void *defer_drain_worker(void *arg) { (void)arg; defer_drain(); return NULL; }
static void *defer_gate_release(void *arg) { usleep(5000); dispatch_semaphore_signal((__bridge dispatch_semaphore_t)arg); return NULL; }
static void defer_drain_wait_inflight(void) {
    uint64_t f0 = g_fence, d0 = g_done;
    dispatch_semaphore_t entered = dispatch_semaphore_create(0), gate = dispatch_semaphore_create(0);
    int done = 0;
    @autoreleasepool {
        TestDeferProbe *p = [TestDeferProbe new];
        p->entered = entered; p->gate = gate; p->done = &done;
        defer_obj_at(p, 1, g_fence + 1);
    }
    g_fence++; pthread_mutex_lock(&g_done_mu); g_done = g_fence; pthread_mutex_unlock(&g_done_mu);
    pthread_t drainer, releaser;
    pthread_create(&drainer, NULL, defer_drain_worker, NULL);
    dispatch_semaphore_wait(entered, DISPATCH_TIME_FOREVER);   // drainer has popped p from g_deferred and is mid-dealloc
    defer_drain();
    CHECK(!done, "a plain defer_drain returns while another thread still owns the popped object");
    pthread_create(&releaser, NULL, defer_gate_release, (__bridge void *)gate);
    defer_drain_wait();
    CHECK(done == 1, "defer_drain_wait blocks until an in-flight defer_drain finishes dealloc");
    pthread_join(releaser, NULL); pthread_join(drainer, NULL);
    g_fence = f0; pthread_mutex_lock(&g_done_mu); g_done = d0; pthread_mutex_unlock(&g_done_mu);
}
// A CPU write published through a buffer must be visible to a texture sharing its
// storage. Compare no flush, a direct pool flush, and a buffer-relative flush.
static void flushed_buffer_upload(int flush_kind) {
    const size_t len = 262144, buffer_off = 65536, flush_off = 4096, output_off = 131072;
    uint8_t *mem = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (mem == MAP_FAILED) abort();
    NVNmemoryPool pool = {0}; NVNmemoryPoolBuilder pb = {0};
    h_nvnMemoryPoolBuilderSetDefaults(&pb); h_nvnMemoryPoolBuilderSetStorage(&pb, mem, len);
    h_nvnMemoryPoolBuilderSetFlags(&pb, NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    CHECK(h_nvnMemoryPoolInitialize(&pool, &pb), "flush test pool initialized");
    NVNbufferBuilder bb = {0}; NVNbuffer buffer = {0};
    h_nvnBufferBuilderSetDefaults(&bb); h_nvnBufferBuilderSetStorage(&bb, &pool, buffer_off, 32768);
    CHECK(h_nvnBufferInitialize(&buffer, &bb), "flush test buffer initialized at nonzero pool offset");
    NVNtextureBuilder tb = {0}; NVNtexture tex = {0};
    h_nvnTextureBuilderSetDefaults(&tb); h_nvnTextureBuilderSetWidth(&tb, 4); h_nvnTextureBuilderSetHeight(&tb, 4);
    // Storage images may be GPU-written, so their contents are not inferred from
    // CPU storage at first use. Only an explicit flush publishes this upload.
    h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_IMAGE);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8); h_nvnTextureBuilderSetStorage(&tb, &pool, buffer_off + flush_off);
    uint8_t pixels[64], zeros[64] = {0}; for (int i=0;i<64;i++) pixels[i]=(uint8_t)(i+32);
    // Fill before registration so a dirty-upload profile cannot infer publication
    // from a later write. TextureWriteTexels would bypass the flush path as well.
    CHECK(nvn_swizzle(&((const tex_builder_t *)&tb)->d, 0, 0, pixels, 16, mem + buffer_off + flush_off) == 0, "CPU pixels swizzled into buffer storage");
    CHECK(h_nvnTextureInitialize(&tex, &tb), "flush test texture initialized without packaged layout");
    const tex_t *t = (const tex_t *)&tex;
    if (flush_kind == 1) h_nvnMemoryPoolFlushMappedRange(&pool, buffer_off + flush_off, t->L.size);
    if (flush_kind == 2) h_nvnBufferFlushMappedRange(&buffer, flush_off, t->L.size);
    NVNcommandBuffer cmd; CHECK(h_nvnCommandBufferInitialize(&cmd, NULL), "flush test command buffer initialized");
    h_nvnCommandBufferAddCommandMemory(&cmd, &pool, 0, buffer_off); h_nvnCommandBufferBeginRecording(&cmd);
    NVNcopyRegion region = {0,0,0,4,4,1};
    h_nvnCommandBufferCopyTextureToBuffer(&cmd, &tex, NULL, &region, (uint64_t)mem + output_off, 0);
    NVNcommandHandle handle = h_nvnCommandBufferEndRecording(&cmd);
    state_reset(); memset(&R,0,sizeof R); mtl_sub_begin();
    uint8_t *records = nvn_rec_linear(handle, NULL); mtl_exec(records); free(records);
    CHECK(mtl_wait(mtl_sub_commit(),5000000000ull), "flushed storage GPU readback completed");
    CHECK(!mtl_last_commit_error(), "flushed storage readback has no GPU error");
    CHECK(!memcmp(mem + output_off, flush_kind ? pixels : zeros, sizeof pixels),
          flush_kind == 2 ? "buffer flush publishes texture pixels to Metal" :
          flush_kind == 1 ? "pool flush publishes texture pixels to Metal" : "unflushed cached storage does not trigger first-use upload");
    h_nvnCommandBufferFinalize(&cmd); h_nvnTextureFinalize(&tex); h_nvnBufferFinalize(&buffer); h_nvnMemoryPoolFinalize(&pool);
    CHECK(!nvn_flushed(mem + buffer_off + flush_off, 1), "pool finalization retires buffer flush ranges");
    defer_drain(); munmap(mem,len);
}
// Per-pool CPU-written tables: a pool that lives on collects retired classifications, and a Finalize of another pool drops only its own table without walking other pools' entries
// (walking all three global tables under g_cpu_tex_mu grew Ocarina of Time pause-menu save loads from 80 to 640 ms over 200 loads)
static void pool_index(void) {
    enum { M = 200000, DROPS = 1000 };
    static uint8_t mem[3]; pool_t pools[3] = {{.mem=&mem[0]}, {.mem=&mem[1]}, {.mem=&mem[2]}};
    tex_t first = {0}, live0 = {.serial=nvn_new_serial(), .pool=&pools[0], .mem=&mem[0], .L={.size=4}};
    mtl_tex_init(&live0); mtl_tex_cpu_written(&live0); cpu_unc_take(&live0);
    for (int i = 0; i < M; i++) { tex_t a = {.serial=nvn_new_serial(), .pool=&pools[0], .mem=&mem[0]}; if (!i) first = a; mtl_tex_cpu_written(&a); }
    tex_t b = {.serial=nvn_new_serial(), .pool=&pools[1], .mem=&mem[1]}; mtl_tex_cpu_written(&b);
    os_unfair_lock_lock(&g_cpu_tex_mu);
    cpu_pool *cp0 = cpu_pool_get(&pools[0], 0), *cp1 = cpu_pool_get(&pools[1], 0);
    uint32_t ret0 = cp0 ? cp0->retired.n : 0, ret1 = cp1 ? cp1->retired.n : 0, unc0 = cp0 ? cp0->unc.n : 0;
    os_unfair_lock_unlock(&g_cpu_tex_mu);
    CHECK(ret0 == M && ret1 == 1 && unc0 == 1 && mtl_cpu_tex_count() == 1 && tex_cpu_written(&first) && tex_cpu_written(&b), "one pool collects retired classifications beside live and unc entries");
    tex_t dropped = {0};
    uint64_t t0 = clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID);   // this thread's own time: a busy CI runner is no reason to fail
    for (int i = 0; i < DROPS; i++) { tex_t c = {.serial=nvn_new_serial(), .pool=&pools[2], .mem=&mem[2]}; dropped = c; mtl_tex_cpu_written(&c); mtl_alias_drop_pool(&pools[2]); }
    double ms = (clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID) - t0) / 1e6;
    printf("%d Finalizes of a small pool beside %d entries of another: %.1f ms\n", DROPS, M, ms);
    CHECK(!tex_cpu_written(&dropped) && !cpu_pool_present(&pools[2]) && tex_cpu_written(&first) && tex_cpu_written(&b), "a Finalize takes out its own pool's entries and no other pool's");
    CHECK(ms < 40, "the Finalizes do not walk the other pool's entries");
    mtl_alias_drop_pool(&pools[0]);
    CHECK(!tex_cpu_written(&first) && !tex_cpu_written(&live0) && !cpu_pool_present(&pools[0]) && mtl_cpu_tex_count() == 0 && tex_cpu_written(&b), "the big pool's Finalize frees its live, retired and unc tables while the other pool's stay");
    mtl_tex_release(&live0);
    mtl_alias_drop_pool(&pools[1]);
    CHECK(!tex_cpu_written(&b) && !cpu_pool_present(&pools[1]), "the last pool's Finalize removes its table");
}
// WriteTexels validates mip level, sign and region bounds before touching texture storage, allocating a scratch buffer or marking the texture CPU-written.
static void write_texels_bounds(void) {
    const size_t len = 131072;
    uint8_t *mem = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (mem == MAP_FAILED) abort();
    pool_t pool = {0}; pool_builder_t pb = {.mem=mem, .size=len, .flags=NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pool, (const NVNmemoryPoolBuilder *)&pb), "bounds pool initialized");
    uint8_t src[512]; memset(src, 0xfe, sizeof src);
    // 2D 4x4 RGBA8: oversized width/height, negative origin/size, invalid mip level and zero-sized region
    NVNtextureBuilder tb; NVNtexture tex = {0}; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetWidth(&tb, 4); h_nvnTextureBuilderSetHeight(&tb, 4); h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 65536);
    CHECK(h_nvnTextureInitialize(&tex, &tb), "2D texture for bounds check initialized");
    const NVNcopyRegion bad_2d[] = {
        {0, 0, 0, 5, 4, 1}, {0, 0, 0, 4, 5, 1}, {-1, 0, 0, 1, 1, 1}, {0, 0, 0, -1, 1, 1}, {0, 0, 0, 4, 4, 2}, {0, 0, 0, 0, 4, 1},
    };
    for (unsigned i = 0; i < sizeof bad_2d / sizeof *bad_2d; i++) h_nvnTextureWriteTexels(&tex, NULL, &bad_2d[i], src);
    NVNtextureView bad_mip = {0}; h_nvnTextureViewSetDefaults(&bad_mip); h_nvnTextureViewSetLevels(&bad_mip, 1, 1);
    NVNcopyRegion ok_2d = {0, 0, 0, 4, 4, 1};
    h_nvnTextureWriteTexels(&tex, &bad_mip, &ok_2d, src);
    int dirty = 0; for (size_t i = 0; i < ((tex_t *)&tex)->L.size; i++) dirty |= mem[65536 + i];
    CHECK(!dirty && !tex_cpu_written((const tex_t *)&tex), "invalid 2D WriteTexels regions leave storage untouched and not CPU-written");
    h_nvnTextureFinalize(&tex);
    // 2D array (2 layers): a multi-layer write whose second slice overflows must leave layer 0 untouched too
    NVNtexture arr = {0}; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D_ARRAY);
    h_nvnTextureBuilderSetWidth(&tb, 4); h_nvnTextureBuilderSetHeight(&tb, 4); h_nvnTextureBuilderSetDepth(&tb, 2);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8); h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 65536);
    CHECK(h_nvnTextureInitialize(&arr, &tb), "2D array texture initialized");
    NVNcopyRegion over_arr = {0, 0, 1, 4, 4, 2};
    h_nvnTextureWriteTexels(&arr, NULL, &over_arr, src);
    dirty = 0; for (size_t i = 0; i < ((tex_t *)&arr)->L.size; i++) dirty |= mem[65536 + i];
    CHECK(!dirty && !tex_cpu_written((const tex_t *)&arr), "overflowing multi-layer WriteTexels leaves earlier layers untouched");
    h_nvnTextureFinalize(&arr);
    // 1D array: height holds the layer count, while each layer's mip height is 1
    NVNtexture a1d = {0}; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_1D_ARRAY);
    h_nvnTextureBuilderSetWidth(&tb, 4); h_nvnTextureBuilderSetHeight(&tb, 4);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8); h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 65536);
    CHECK(h_nvnTextureInitialize(&a1d, &tb), "1D array texture initialized");
    NVNcopyRegion over_1d = {0, 0, 0, 4, 2, 1};
    h_nvnTextureWriteTexels(&a1d, NULL, &over_1d, src);
    dirty = 0; for (size_t i = 0; i < ((tex_t *)&a1d)->L.size; i++) dirty |= mem[65536 + i];
    CHECK(!dirty && !tex_cpu_written((const tex_t *)&a1d), "1D array rejects y/height beyond 1");
    h_nvnTextureFinalize(&a1d);
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pool);
    defer_drain(); munmap(mem, len);
}
// Direct linear movie upload (issue #497): queued GPU upload keeps its complete frame after the next write,
// works for both block-linear and LINEAR | VIDEO_DECODE textures, updates registered descriptors, and serves ReadTexels
static id<MTLBuffer> new_readback_buffer(size_t bytes) {
    id<MTLBuffer> rb = [g_dev newBufferWithLength:bytes options:MTLResourceStorageModeShared];
    if (!rb) errx(EXIT_FAILURE, "could not allocate a %zu-byte movie readback buffer", bytes);
    return rb;
}
static void readback_tex(id<MTLTexture> tex, int w, int h, void *dst) {
    size_t row = (size_t)w * 4, bytes = row * (size_t)h;
    id<MTLBuffer> rb = new_readback_buffer(bytes);
    id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> e = [cb blitCommandEncoder];
    [e copyFromTexture:tex sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake((NSUInteger)w, (NSUInteger)h, 1)
              toBuffer:rb destinationOffset:0 destinationBytesPerRow:row destinationBytesPerImage:bytes];
    [e endEncoding]; [cb commit]; [cb waitUntilCompleted];
    CHECK(cb.status == MTLCommandBufferStatusCompleted, "movie readback completes");
    memcpy(dst, rb.contents, bytes);
}
static void queued_movie_snapshot(int linear) {
    const size_t len = 262144;
    uint8_t *mem = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (mem == MAP_FAILED) abort();
    pool_t pool = {0}; pool_builder_t pb = {.mem=mem, .size=len, .flags=NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pool, (const NVNmemoryPoolBuilder *)&pb), "movie snapshot pool initialized");
    NVNtextureBuilder tb; _Alignas(8) NVNtexture tex = {0}; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetWidth(&tb, 4); h_nvnTextureBuilderSetHeight(&tb, 4); h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    if (linear) { h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_VIDEO_DECODE); h_nvnTextureBuilderSetStride(&tb, 256); }
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 65536);
    CHECK(h_nvnTextureInitialize(&tex, &tb), "movie snapshot texture initialized");
    mtl_reg_tex(10, (const tex_t *)&tex, NULL);
    uint8_t first[64], next[64], third[64], got[64];
    for (int i = 0; i < 64; i++) { first[i] = (uint8_t)(i + 17); next[i] = (uint8_t)(255 - i); third[i] = (uint8_t)(i * 3 + 5); }
    nvn_host_write_texture(&tex, first, 4, 4, 16, NULL, NULL);
    id<MTLSharedEvent> gate = [g_dev newSharedEvent]; [g_q4 waitForEvent:gate value:1];
    mtl_sub_begin(); id<MTLTexture> im1 = tex_by_id(10);
    CHECK(im1 != nil, "movie queued upload resolves through descriptor");
    nvn_host_write_texture(&tex, next, 4, 4, 16, NULL, NULL);
    // ReadTexels sees the newest published complete frame before it is even uploaded to the GPU
    NVNcopyRegion r4 = {0, 0, 0, 4, 4, 1};
    memset(got, 0, sizeof got); h_nvnTextureReadTexels(&tex, NULL, &r4, got);
    CHECK(!memcmp(got, next, 64), "ReadTexels reads newest complete movie frame from linear staging");
    gate.signaledValue = 1;
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "movie queued upload completes");
    CHECK(!mtl_last_commit_error(), "movie queued upload has no GPU error");
    readback_tex(im1, 4, 4, got);
    CHECK(!memcmp(got, first, 64), "queued movie upload retains the first complete frame after next write");
    // Next submission picks up the second frame through the cached descriptor
    mtl_sub_begin(); id<MTLTexture> im2 = tex_by_id(10);
    CHECK(im2 != nil && mtl_wait(mtl_sub_commit(), 5000000000ull), "second movie frame upload completes");
    readback_tex(im2, 4, 4, got);
    CHECK(!memcmp(got, next, 64), "descriptor advances to second movie frame");
    // Steady-state movie frames reuse resident ring buffers with zero residency commits
    for (int i = 0; i < 4; i++) {
        nvn_host_write_texture(&tex, (i & 1) ? third : next, 4, 4, 16, NULL, NULL);
        mtl_sub_begin(); id<MTLTexture> im = tex_by_id(10);
        CHECK(im != nil && mtl_wait(mtl_sub_commit(), 5000000000ull), "ring warmup frame completes");
    }
    uint64_t rs0 = g_rs_commits;
    for (int i = 0; i < 8; i++) {
        nvn_host_write_texture(&tex, (i & 1) ? first : third, 4, 4, 16, NULL, NULL);
        mtl_sub_begin(); id<MTLTexture> im = tex_by_id(10);
        CHECK(im != nil && mtl_wait(mtl_sub_commit(), 5000000000ull), "steady-state movie frame completes");
    }
    CHECK(g_rs_commits == rs0, "steady-state movie frames perform zero residency commits");
    // Idle/pressure trim drops staging buffers while GPU texture and ReadTexels still keep the last frame
    movie_trim(1);
    memset(got, 0, sizeof got); h_nvnTextureReadTexels(&tex, NULL, &r4, got);
    CHECK(!memcmp(got, first, 64), "ReadTexels still returns last movie frame after staging trim");
    // Partial 1x1 WriteTexels preserves the other 15 decoded pixels on both block-linear and linear textures
    {
        uint8_t exp[64]; memcpy(exp, first, 64);
        NVNcopyRegion r1 = {2, 1, 0, 1, 1, 1};
        uint8_t px[4] = {0x11, 0x22, 0x33, 0x44};
        memcpy(exp + (1 * 4 + 2) * 4, px, 4);
        h_nvnTextureWriteTexels(&tex, NULL, &r1, px);
        mtl_sub_begin(); id<MTLTexture> im = tex_by_id(10);
        CHECK(im != nil && mtl_wait(mtl_sub_commit(), 5000000000ull), "partial WriteTexels after movie trim resolves");
        readback_tex(im, 4, 4, got);
        CHECK(!memcmp(got, exp, 64), linear ? "linear partial WriteTexels preserves 15 untouched movie pixels" : "block-linear partial WriteTexels preserves 15 untouched movie pixels");
    }
    mtl_reg_tex(10, NULL, NULL);
    h_nvnTextureFinalize(&tex); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pool); mtl_drain(); munmap(mem, len);
}
static void movie_alias_and_lifecycle(void) {
    const size_t len = 262144;
    uint8_t *mem = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (mem == MAP_FAILED) abort();
    pool_t pool = {0}; pool_builder_t pb = {.mem=mem, .size=len, .flags=NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pool, (const NVNmemoryPoolBuilder *)&pb), "alias pool initialized");
    NVNtextureBuilder tb; _Alignas(8) NVNtexture a = {0}, b = {0}, srgb = {0}, reused = {0};
    h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetWidth(&tb, 4); h_nvnTextureBuilderSetHeight(&tb, 4); h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 65536);
    CHECK(h_nvnTextureInitialize(&a, &tb) && h_nvnTextureInitialize(&b, &tb), "same-format movie aliases initialized");
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8_SRGB);
    CHECK(h_nvnTextureInitialize(&srgb, &tb), "sRGB twin alias initialized");
    mtl_reg_tex(11, (const tex_t *)&a, NULL); mtl_reg_tex(12, (const tex_t *)&b, NULL); mtl_reg_tex(13, (const tex_t *)&srgb, NULL);
    uint8_t f1[64], f2[64], got[64];
    for (int i = 0; i < 64; i++) { f1[i] = (uint8_t)(10 + i); f2[i] = (uint8_t)(200 - i); }
    nvn_host_write_texture(&a, f1, 4, 4, 16, NULL, NULL);
    mtl_sub_begin(); id<MTLTexture> ia = tex_by_id(11), ib = tex_by_id(12), is = tex_by_id(13);
    CHECK(ia && ib && is && ia == ib && mtl_wait(mtl_sub_commit(), 5000000000ull), "same-format alias shares NvPkg and sRGB twin uploads");
    readback_tex(is, 4, 4, got); CHECK(!memcmp(got, f1, 64), "sRGB twin gets first movie frame");
    // Second movie frame updates both aliases through their descriptors
    nvn_host_write_texture(&a, f2, 4, 4, 16, NULL, NULL);
    mtl_sub_begin(); ib = tex_by_id(12); is = tex_by_id(13);
    CHECK(ib && is && mtl_wait(mtl_sub_commit(), 5000000000ull), "second frame updates both aliases");
    readback_tex(ib, 4, 4, got); CHECK(!memcmp(got, f2, 64), "same-format alias receives second movie frame");
    readback_tex(is, 4, 4, got); CHECK(!memcmp(got, f2, 64), "sRGB twin receives second movie frame");
    // Partial dimensions smaller than texture leave outside border zeroed
    uint8_t p2x2[16]; memset(p2x2, 0x77, sizeof p2x2);
    nvn_host_write_texture(&a, p2x2, 2, 2, 8, NULL, NULL);
    mtl_sub_begin(); ia = tex_by_id(11); CHECK(ia && mtl_wait(mtl_sub_commit(), 5000000000ull), "partial movie upload completes");
    readback_tex(ia, 4, 4, got);
    int part_ok = 1;
    for (int y = 0; y < 4; y++) for (int x = 0; x < 4; x++) for (int c = 0; c < 4; c++)
        part_ok &= got[(y * 4 + x) * 4 + c] == ((x < 2 && y < 2) ? 0x77 : 0);
    CHECK(part_ok, "partial movie write keeps outside border zeroed after shrink");
    // Guest WriteTexels takes ownership back from direct movie staging
    NVNcopyRegion r4 = {0, 0, 0, 4, 4, 1};
    uint8_t wt[64]; for (int i = 0; i < 64; i++) wt[i] = (uint8_t)(0x40 + i);
    h_nvnTextureWriteTexels(&a, NULL, &r4, wt);
    mtl_sub_begin(); ia = tex_by_id(11); CHECK(ia && mtl_wait(mtl_sub_commit(), 5000000000ull), "WriteTexels takeover upload completes");
    readback_tex(ia, 4, 4, got); CHECK(!memcmp(got, wt, 64), "WriteTexels cleanly overrides prior direct movie staging");
    // Restarting a movie decoder after a full guest WriteTexels must upload frame 1 (no gen==1 collision)
    uint8_t g115[64], m143[64]; memset(g115, 115, sizeof g115); memset(m143, 143, sizeof m143);
    h_nvnTextureWriteTexels(&a, NULL, &r4, g115);
    mtl_sub_begin(); ia = tex_by_id(11); CHECK(ia && mtl_wait(mtl_sub_commit(), 5000000000ull), "full guest write 115 completes");
    readback_tex(ia, 4, 4, got); CHECK(!memcmp(got, g115, 64), "guest write 115 sampled before decoder restart");
    nvn_host_write_texture(&a, m143, 4, 4, 16, NULL, NULL);
    mtl_sub_begin(); ia = tex_by_id(11); CHECK(ia && mtl_wait(mtl_sub_commit(), 5000000000ull), "restarted movie frame 1 upload completes");
    readback_tex(ia, 4, 4, got); CHECK(!memcmp(got, m143, 64), "restarted decoder frame 1 displays 143 instead of stale guest 115");
    // Trimmed staging: owner advances from 77 to 99 while sRGB alias is behind; after movie_trim(1), sRGB alias must sample 99
    uint8_t m77[64], m99[64], m123[64]; memset(m77, 77, sizeof m77); memset(m99, 99, sizeof m99); memset(m123, 123, sizeof m123);
    nvn_host_write_texture(&a, m77, 4, 4, 16, NULL, NULL);
    mtl_sub_begin(); ia = tex_by_id(11); is = tex_by_id(13);
    CHECK(ia && is && mtl_wait(mtl_sub_commit(), 5000000000ull), "owner and sRGB alias sync on frame 77");
    nvn_host_write_texture(&a, m99, 4, 4, 16, NULL, NULL);
    mtl_sub_begin(); ia = tex_by_id(11); CHECK(ia && mtl_wait(mtl_sub_commit(), 5000000000ull), "owner advances to frame 99");
    movie_trim(1);
    mtl_sub_begin(); is = tex_by_id(13); CHECK(is && mtl_wait(mtl_sub_commit(), 5000000000ull), "stale sRGB alias resolves after staging trim");
    readback_tex(is, 4, 4, got); CHECK(!memcmp(got, m99, 64), "sRGB alias samples 99 (not stale 77) after staging trim");
    // Reverse direction: sRGB alias uploads 123, staging trims, then owner resolves and must sample 123
    nvn_host_write_texture(&a, m123, 4, 4, 16, NULL, NULL);
    mtl_sub_begin(); is = tex_by_id(13); CHECK(is && mtl_wait(mtl_sub_commit(), 5000000000ull), "sRGB alias advances to frame 123");
    movie_trim(1);
    mtl_sub_begin(); ia = tex_by_id(11); CHECK(ia && mtl_wait(mtl_sub_commit(), 5000000000ull), "stale owner resolves after staging trim");
    readback_tex(ia, 4, 4, got); CHECK(!memcmp(got, m123, 64), "owner samples 123 after alias uploaded and staging trimmed");
    // Partial 1x1 WriteTexels preserves the other 15 decoded movie pixels both before and after staging trim
    for (int trimmed = 0; trimmed < 2; trimmed++) {
        uint8_t base[64], exp[64]; for (int i = 0; i < 64; i++) base[i] = (uint8_t)(20 + i * 3);
        memcpy(exp, base, 64);
        nvn_host_write_texture(&a, base, 4, 4, 16, NULL, NULL);
        mtl_sub_begin(); ia = tex_by_id(11); CHECK(ia && mtl_wait(mtl_sub_commit(), 5000000000ull), "partial-edit movie frame uploaded");
        if (trimmed) movie_trim(1);
        NVNcopyRegion r1 = {1, 2, 0, 1, 1, 1};
        uint8_t px[4] = {0xAA, 0xBB, 0xCC, 0xDD};
        memcpy(exp + (2 * 4 + 1) * 4, px, 4);
        h_nvnTextureWriteTexels(&a, NULL, &r1, px);
        mtl_sub_begin(); ia = tex_by_id(11); CHECK(ia && mtl_wait(mtl_sub_commit(), 5000000000ull), "partial WriteTexels over movie completes");
        readback_tex(ia, 4, 4, got);
        CHECK(!memcmp(got, exp, 64), trimmed ? "partial WriteTexels after trim keeps all 15 untouched movie pixels" : "partial WriteTexels before trim keeps all 15 untouched movie pixels");
    }
    // Finalize + re-initialize over same storage does not inherit retired movie frames
    nvn_host_write_texture(&a, f1, 4, 4, 16, NULL, NULL);
    mtl_reg_tex(11, NULL, NULL); mtl_reg_tex(12, NULL, NULL); mtl_reg_tex(13, NULL, NULL);
    h_nvnTextureFinalize(&a); h_nvnTextureFinalize(&b); h_nvnTextureFinalize(&srgb);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    CHECK(h_nvnTextureInitialize(&reused, &tb), "reused texture over retired movie storage initialized");
    mtl_sub_begin(); id<MTLTexture> ir = tex_mtl((const tex_t *)&reused);
    CHECK(ir && mtl_wait(mtl_sub_commit(), 5000000000ull), "reused texture resolves cleanly");
    readback_tex(ir, 4, 4, got);
    CHECK(memcmp(got, f1, 64) != 0, "new texture over finalized movie storage does not inherit old movie frame");
    h_nvnTextureFinalize(&reused); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pool); mtl_drain(); munmap(mem, len);
}
// Issue #497 stress: a movie thread continuously writes 1080p frames through nvn_host_write_texture while the submit thread uploads and reads back
#include <pthread.h>
void crash_install(void);
static _Atomic int g_st_stop; static NVNtexture *g_st_tex; static _Atomic unsigned g_st_writes; static _Atomic uint64_t g_st_write_ns;
static void *st_writer(void *arg) {
    (void)arg; enum { W = 1920, H = 1080 }; uint32_t *f = malloc((size_t)W * H * 4); uint32_t k = 1;
    while (!atomic_load(&g_st_stop)) {
        uint32_t v = 0xff000000u | (k & 0xffu) * 0x010101u;
        for (size_t i = 0; i < (size_t)W * H; i++) f[i] = v;
        uint64_t t0 = bp_now();
        nvn_host_write_texture(g_st_tex, f, W, H, W * 4, NULL, NULL);
        atomic_fetch_add(&g_st_write_ns, bp_now() - t0);
        k = k % 250 + 1; atomic_fetch_add(&g_st_writes, 1);
    }
    free(f); return NULL;
}
static void upload_tear_stress(int rounds, int linear) {
    crash_install();
    enum { W = 1920, H = 1080 }; const size_t len = 64u << 20;
    uint8_t *mem = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0); if (mem == MAP_FAILED) abort();
    pool_t pool = {0}; pool_builder_t pb = {.mem=mem, .size=len, .flags=NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pool, (const NVNmemoryPoolBuilder *)&pb), "stress pool");
    NVNtextureBuilder tb; _Alignas(8) static NVNtexture tex; memset(&tex, 0, sizeof tex); h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetWidth(&tb, W); h_nvnTextureBuilderSetHeight(&tb, H); h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    if (linear) { h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_VIDEO_DECODE); h_nvnTextureBuilderSetStride(&tb, W * 4); }
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 65536);
    CHECK(h_nvnTextureInitialize(&tex, &tb), "stress texture");
    uint32_t *first = malloc((size_t)W * H * 4); for (size_t i = 0; i < (size_t)W * H; i++) first[i] = 0xff000000u;
    nvn_host_write_texture(&tex, first, W, H, W * 4, NULL, NULL); free(first);
    id<MTLBuffer> rb = new_readback_buffer((size_t)W * H * 4);
    atomic_store(&g_st_stop, 0); atomic_store(&g_st_writes, 0); atomic_store(&g_st_write_ns, 0);
    g_st_tex = &tex; pthread_t th; pthread_create(&th, NULL, st_writer, NULL);
    int torn = 0, done = 0, firstrow = -1, changed = 0; uint32_t last = 0; uint64_t bytes0 = mtl_upload_bytes(), rs0 = 0;
    mtl_upload_ns_take();
    for (int r = 0; r < rounds; r++) { @autoreleasepool {
        if (r == 8) rs0 = g_rs_commits;
        mtl_sub_begin(); id<MTLTexture> im = tex_mtl((const tex_t *)&tex);
        if (!im || !mtl_wait(mtl_sub_commit(), 5000000000ull)) { fprintf(stderr, "stress: upload failed\n"); break; }
        id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> e = [cb blitCommandEncoder];
        [e copyFromTexture:im sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(W, H, 1)
                  toBuffer:rb destinationOffset:0 destinationBytesPerRow:W * 4 destinationBytesPerImage:(NSUInteger)W * H * 4];
        [e endEncoding]; [cb commit]; [cb waitUntilCompleted];
        const uint32_t *p = rb.contents; int seam = -1;
        for (int y = 1; y < H && seam < 0; y++) if (p[(size_t)y * W] != p[0]) seam = y;
        if (p[0] != last) { changed++; last = p[0]; } done++;
        if (seam >= 0) { torn++; if (firstrow < 0) firstrow = seam; }
    } }
    atomic_store(&g_st_stop, 1); pthread_join(th, NULL);
    unsigned nw = atomic_load(&g_st_writes); uint64_t up_ns = mtl_upload_ns_take(); uint64_t w_ns = atomic_load(&g_st_write_ns);
    fprintf(stderr, "upload_tear_stress (%s): %d images (%d changed, %llu MB uploaded), %d torn (first seam %d), %u writes (avg %.2f ms/write), submit upload avg %.2f ms, steady-state res commits %llu\n",
            linear ? "linear" : "block-linear", done, changed, (unsigned long long)((mtl_upload_bytes() - bytes0) >> 20), torn, firstrow, nw,
            nw ? w_ns / 1e6 / nw : 0.0, done ? up_ns / 1e6 / done : 0.0, (unsigned long long)(rounds > 8 ? g_rs_commits - rs0 : 0));
    CHECK(!torn, "every uploaded movie image is one whole picture");
    if (rounds > 8) CHECK(g_rs_commits - rs0 <= MOVIE_SLOTS, "movie stress residency commits stay bounded by the slot ring");
    h_nvnTextureFinalize(&tex); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pool); mtl_drain(); munmap(mem, len);
}
// Reused misaligned 64x64 RGBA8 (16 KB, zero whole host pages) GPU-written storage overwritten via nvnTextureWriteTexels on a sibling texture object
// (FINAL FANTASY TACTICS - The Ivalice Chronicles, GitHub issue #3876): nvnTextureWriteTexels clears GPU ownership so nvn_ft_poll and tex_mtl upload the fresh pixels
// instead of leaving the sibling staging texture stuck on a stale GPU alias.
static void sibling_write_texels_clears_gws(void) {
    const size_t len = 262144;
    uint8_t *mem = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (mem == MAP_FAILED) abort();
    pool_t pool = {0}; pool_builder_t pb = {.mem = mem, .size = len, .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED | NVN_MEMORY_POOL_FLAGS_COMPRESSIBLE};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pool, (const NVNmemoryPoolBuilder *)&pb), "sibling WriteTexels: pool initialized");
    NVNtextureBuilder tb; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D);
    h_nvnTextureBuilderSetSize2D(&tb, 64, 64);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 0x10200);   // misaligned 16 KB: zero whole 16 KB host pages

    NVNtexture dst = {0}, stage = {0}, writer = {0};
    CHECK(h_nvnTextureInitialize(&dst, &tb), "sibling WriteTexels: GPU destination initialized");
    const tex_t *td = (const tex_t *)&dst;
    uintptr_t lo = (uintptr_t)td->mem, hi = lo + td->L.size, wa, we;
    whole_pages(lo, hi, &wa, &we);
    CHECK(td->L.size == 0x4000 && we <= wa, "sibling WriteTexels: misaligned 64x64 spans zero whole host pages");
    mtl_tex_gpu_written(td);
    p_clear_tex clr = {.tex = td, .r = {0, 0, 0, 64, 64, 1}, .mask = 15, .c.f = {0.2f, 0, 0, 1}};
    mtl_sub_begin(); clear_tex(&clr); CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "sibling WriteTexels: GPU clear completes");
    CHECK(gws_owned(lo, hi), "sibling WriteTexels: GPU-written misaligned storage is GPU-owned");
    h_nvnTextureFinalize(&dst);

    CHECK(h_nvnTextureInitialize(&stage, &tb) && h_nvnTextureInitialize(&writer, &tb), "sibling WriteTexels: staging and writer initialized over same storage");
    uint8_t *px = malloc(64 * 64 * 4);
    for (int i = 0; i < 64 * 64; i++) { px[i * 4] = 210; px[i * 4 + 1] = 40; px[i * 4 + 2] = 90; px[i * 4 + 3] = 255; }
    NVNcopyRegion reg = {0, 0, 0, 64, 64, 1};
    h_nvnTextureWriteTexels(&writer, NULL, &reg, px);
    h_nvnTextureFinalize(&writer);
    CHECK(!gws_owned(lo, hi), "sibling WriteTexels: nvnTextureWriteTexels clears zero-whole-page GPU ownership");

    mtl_sub_begin();
    nvn_ft_poll();
    id<MTLTexture> im = tex_mtl((const tex_t *)&stage);
    CHECK(im != nil && mtl_wait(mtl_sub_commit(), 5000000000ull), "sibling WriteTexels: staging texture uploads");
    id<MTLBuffer> rb = [g_dev newBufferWithLength:4 options:MTLResourceStorageModeShared];
    id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> e = [cb blitCommandEncoder];
    [e copyFromTexture:im sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(3, 5, 0) sourceSize:MTLSizeMake(1, 1, 1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:4 destinationBytesPerImage:4];
    [e endEncoding]; [cb commit]; [cb waitUntilCompleted];
    const uint8_t *got = rb.contents;
    CHECK(got[0] == 210 && got[1] == 40 && got[2] == 90 && got[3] == 255, "sibling WriteTexels: staging texture reads new WriteTexels pixels, not stale GPU alias");

    free(px);
    h_nvnTextureFinalize(&stage); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pool); mtl_drain(); munmap(mem, len);
}
// An uncompressed IMAGE texture (2D or 3D) the CPU fills after Initialize, with no flush, is uploaded at its first use (Tears of the Kingdom's rain streaks: 32x64 R8, flags IMAGE, only ever sampled).
// A later GPU write makes it a GPU texture again (cpu_unc_drop); once a zero-initialized IMAGE texture resolves as a GPU texture, a later CPU write leaves it to the GPU and drops it from g_ft.
static void image_first_use(void) {
    const size_t len = 524288;
    uint8_t *mem = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (mem == MAP_FAILED) abort();
    pool_t pool = {0}; pool_builder_t pb = {.mem = mem, .size = len, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pool, (const NVNmemoryPoolBuilder *)&pb), "image_first_use: pool initialized");
    NVNtextureBuilder tb; NVNtexture filled = {0}, zero = {0}, img3d = {0};
    h_nvnTextureBuilderSetDefaults(&tb); h_nvnTextureBuilderSetSize2D(&tb, 4, 4);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8); h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_IMAGE);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 0x20000); CHECK(h_nvnTextureInitialize(&zero, &tb), "image_first_use: zero texture initialized");
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 0x10000); CHECK(h_nvnTextureInitialize(&filled, &tb), "image_first_use: filled texture initialized");
    const tex_t *tf = (const tex_t *)&filled, *tz = (const tex_t *)&zero;
    uint8_t px[64]; for (int i = 0; i < 64; i++) px[i] = (uint8_t)(i + 10);
    CHECK(nvn_swizzle(&((const tex_builder_t *)&tb)->d, 0, 0, px, 16, mem + 0x10000) == 0, "image_first_use: pixels written into the storage, no flush");
    NVNtextureBuilder tb3; h_nvnTextureBuilderSetDefaults(&tb3);
    h_nvnTextureBuilderSetTarget(&tb3, NVN_TEXTURE_TARGET_3D); h_nvnTextureBuilderSetSize3D(&tb3, 4, 4, 2);
    h_nvnTextureBuilderSetFormat(&tb3, NVN_FORMAT_RGBA8); h_nvnTextureBuilderSetFlags(&tb3, NVN_TEXTURE_FLAGS_IMAGE);
    h_nvnTextureBuilderSetStorage(&tb3, (NVNmemoryPool *)&pool, 0x30000); CHECK(h_nvnTextureInitialize(&img3d, &tb3), "image_first_use: 3D IMAGE texture initialized");
    const tex_t *t3 = (const tex_t *)&img3d;
    memset(mem + 0x30000, 0x3c, t3->L.size < 64 ? t3->L.size : 64);
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    id<MTLTexture> im = tex_mtl(tf), iz = tex_mtl(tz), i3 = tex_mtl(t3);
    CHECK(im && iz && i3 && mtl_wait(mtl_sub_commit(), 5000000000ull), "image_first_use: textures resolve");
    CHECK(tex_cpu_written(tf), "image_first_use: the filled IMAGE texture is taken from its storage");
    CHECK(tex_cpu_written(t3), "image_first_use: the filled 3D IMAGE texture is taken from its storage");
    CHECK(!tex_cpu_written(tz), "image_first_use: an IMAGE texture over zeros stays a GPU texture");
    id<MTLBuffer> rb = [g_dev newBufferWithLength:64 options:MTLResourceStorageModeShared];
    { id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> e = [cb blitCommandEncoder];
      [e copyFromTexture:im sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(4, 4, 1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:16 destinationBytesPerImage:64];
      [e endEncoding]; [cb commit]; [cb waitUntilCompleted]; }
    CHECK(!memcmp(rb.contents, px, 64), "image_first_use: the GPU reads the pixels the CPU wrote");
    mtl_tex_gpu_written(tf); mtl_tex_gpu_written(t3); mtl_sub_begin(); id<MTLTexture> ig = tex_mtl(tf), ig3 = tex_mtl(t3);
    CHECK(ig && ig3 && mtl_wait(mtl_sub_commit(), 5000000000ull) && !tex_cpu_written(tf) && !tex_cpu_written(t3), "image_first_use: a GPU store makes filled 2D and 3D IMAGE textures GPU textures again");
    memset(mem + 0x20000, 0x55, tz->L.size); nvn_ft_poll();
    CHECK(!tex_cpu_written(tz) && !nvn_ft_tracked(tz->serial), "image_first_use: a resolved IMAGE texture keeps its GPU content and leaves g_ft when the CPU writes its storage");
    h_nvnTextureFinalize(&img3d); h_nvnTextureFinalize(&filled); h_nvnTextureFinalize(&zero); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pool);
    defer_drain(); munmap(mem, len);
}
// Host flush upload (DM_NVN_FLUSH_UPLOAD=1 default):
// 1. A non-IMAGE texture resolved as zeros first uploads later when written and flushed (any profile, no tex_flush_upload key needed).
// 2. A GPU-written uncompressed texture does not get overwritten when its pool offset is flushed.
// 3. A whole-pool flush of zeroed unresolved COMPRESSIBLE storage does not prematurely mark it CPU-written, while a later non-zero flush does upload.
// 4. A compressed COMPRESSIBLE | IMAGE texture written after init and flushed uploads cleanly.
static void flush_upload_checks(void) {
    const size_t len = 524288;
    uint8_t *mem = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (mem == MAP_FAILED) abort();
    memset(mem, 0, len);
    pool_t pool = {0}; pool_builder_t pb = {.mem = mem, .size = len, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&pool, (const NVNmemoryPoolBuilder *)&pb), "flush_upload_checks: pool initialized");

    NVNtextureBuilder tb; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D);
    h_nvnTextureBuilderSetSize2D(&tb, 4, 4);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);

    // Case 1: non-IMAGE RGBA8 resolved at zeros first, then written and flushed -> uploads on next resolve.
    NVNtexture t_live = {0};
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 0x10000);
    CHECK(h_nvnTextureInitialize(&t_live, &tb), "flush_upload_checks: live texture initialized");
    const tex_t *tl = (const tex_t *)&t_live;
    state_reset(); memset(&R, 0, sizeof R); mtl_sub_begin();
    id<MTLTexture> im_zero = tex_mtl(tl);
    CHECK(im_zero != nil && !tex_cpu_written(tl) && mtl_wait(mtl_sub_commit(), 5000000000ull), "flush_upload_checks: zero storage resolves as GPU texture first");
    uint8_t px[64]; for (int i = 0; i < 64; i++) px[i] = (uint8_t)(i + 10);
    CHECK(nvn_swizzle(&((const tex_builder_t *)&tb)->d, 0, 0, px, 16, mem + 0x10000) == 0, "flush_upload_checks: swizzle pixels into live texture storage");
    h_nvnMemoryPoolFlushMappedRange((NVNmemoryPool *)&pool, 0x10000, tl->L.size);
    CHECK(tex_cpu_written(tl), "flush_upload_checks: flushed non-IMAGE texture is marked CPU-written");
    mtl_sub_begin();
    id<MTLTexture> im_live = tex_mtl(tl);
    CHECK(im_live != nil && mtl_wait(mtl_sub_commit(), 5000000000ull), "flush_upload_checks: flushed non-IMAGE texture resolves");
    id<MTLBuffer> rb = [g_dev newBufferWithLength:64 options:MTLResourceStorageModeShared];
    { id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> e = [cb blitCommandEncoder];
      [e copyFromTexture:im_live sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(4, 4, 1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:16 destinationBytesPerImage:64];
      [e endEncoding]; [cb commit]; [cb waitUntilCompleted]; }
    CHECK(!memcmp(rb.contents, px, 64), "flush_upload_checks: readback sees flushed pixels after zero init");

    // Case 2: GPU-written uncompressed storage is not overwritten by a pool flush over its span.
    NVNtexture t_gpu = {0};
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 0x20000);
    CHECK(h_nvnTextureInitialize(&t_gpu, &tb), "flush_upload_checks: GPU texture initialized");
    const tex_t *tg = (const tex_t *)&t_gpu;
    mtl_tex_gpu_written(tg);
    p_clear_tex clr = {.tex = tg, .r = {0, 0, 0, 4, 4, 1}, .mask = 15, .c.f = {0.0f, 1.0f, 0.0f, 1.0f}};
    mtl_sub_begin(); clear_tex(&clr); CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "flush_upload_checks: GPU clear completes");
    memset(mem + 0x20000, 0xaa, tg->L.size);
    h_nvnMemoryPoolFlushMappedRange((NVNmemoryPool *)&pool, 0x20000, tg->L.size);
    CHECK(!tex_cpu_written(tg), "flush_upload_checks: flushing GPU-written storage leaves GPU ownership intact");

    // Case 3: unresolved zeroed COMPRESSIBLE texture survives whole-pool zero flush, then uploads when populated + flushed.
    NVNtexture t_comp = {0};
    h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_COMPRESSIBLE);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&pool, 0x30000);
    CHECK(h_nvnTextureInitialize(&t_comp, &tb), "flush_upload_checks: COMPRESSIBLE texture initialized");
    const tex_t *tc = (const tex_t *)&t_comp;
    h_nvnMemoryPoolFlushMappedRange((NVNmemoryPool *)&pool, 0x30000, tc->L.size);
    CHECK(!tex_cpu_written(tc), "flush_upload_checks: zeroed unresolved COMPRESSIBLE flush does not mark CPU-written");
    CHECK(nvn_swizzle(&((const tex_builder_t *)&tb)->d, 0, 0, px, 16, mem + 0x30000) == 0, "flush_upload_checks: swizzle pixels into COMPRESSIBLE storage");
    h_nvnMemoryPoolFlushMappedRange((NVNmemoryPool *)&pool, 0x30000, tc->L.size);
    CHECK(tex_cpu_written(tc), "flush_upload_checks: non-zero COMPRESSIBLE flush marks CPU-written");

    // Case 4: block-compressed COMPRESSIBLE | IMAGE texture written after init and flushed uploads cleanly.
    NVNtextureBuilder tbc; h_nvnTextureBuilderSetDefaults(&tbc);
    h_nvnTextureBuilderSetTarget(&tbc, NVN_TEXTURE_TARGET_2D);
    h_nvnTextureBuilderSetSize2D(&tbc, 8, 8);
    h_nvnTextureBuilderSetFormat(&tbc, NVN_FORMAT_RGBA_DXT1);
    h_nvnTextureBuilderSetFlags(&tbc, NVN_TEXTURE_FLAGS_COMPRESSIBLE | NVN_TEXTURE_FLAGS_IMAGE);
    h_nvnTextureBuilderSetStorage(&tbc, (NVNmemoryPool *)&pool, 0x40000);
    NVNtexture t_bc = {0};
    CHECK(h_nvnTextureInitialize(&t_bc, &tbc), "flush_upload_checks: COMPRESSIBLE|IMAGE BC1 texture initialized");
    const tex_t *tbc_p = (const tex_t *)&t_bc;
    memset(mem + 0x40000, 0xff, tbc_p->L.size < 64 ? tbc_p->L.size : 64);
    h_nvnMemoryPoolFlushMappedRange((NVNmemoryPool *)&pool, 0x40000, tbc_p->L.size);
    CHECK(tex_cpu_written(tbc_p), "flush_upload_checks: COMPRESSIBLE|IMAGE compressed flush marks CPU-written");

    h_nvnTextureFinalize(&t_live); h_nvnTextureFinalize(&t_gpu); h_nvnTextureFinalize(&t_comp); h_nvnTextureFinalize(&t_bc);
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&pool); mtl_drain(); munmap(mem, len);
}
// Cross-submission in-flight GPU CopyBufferToBuffer into texture storage:
// - nvn_ft_poll / ft_written must not swallow edge-only or zero-storage registered textures while the GPU copy is still in flight;
// - once the copy finishes, g_ft_pend re-checks and promotes them even though dlog_cur already moved past;
// - on-demand first use (nvn_ft_written / tex_cpu_content / tex_init_fill) waits for the overlapping in-flight copy before reading mem_any.
static void inflight_b2b_texture_coherence(void) {
    const size_t pool_len = 256u << 10, big_len = 16u << 20;
    uint8_t *dst_cpu = mmap(NULL, pool_len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    uint8_t *dst_nocpu = mmap(NULL, pool_len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    uint8_t *src_mem = mmap(NULL, pool_len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    uint8_t *dummy_src = mmap(NULL, big_len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    uint8_t *dummy_dst = mmap(NULL, big_len, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (dst_cpu == MAP_FAILED || dst_nocpu == MAP_FAILED || src_mem == MAP_FAILED || dummy_src == MAP_FAILED || dummy_dst == MAP_FAILED) abort();
    memset(dst_cpu, 0, pool_len);
    memset(dst_nocpu, 0, pool_len);
    memset(src_mem, 0x7E, pool_len);
    memset(dummy_src, 0x33, big_len);
    memset(dummy_dst, 0, big_len);
    pool_t p_cpu = {0}, p_nocpu = {0}, p_src = {0}, p_dsrc = {0}, p_ddst = {0};
    pool_builder_t b_cpu = {.mem = dst_cpu, .size = pool_len, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    pool_builder_t b_nocpu = {.mem = dst_nocpu, .size = pool_len, .flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    pool_builder_t b_src = {.mem = src_mem, .size = pool_len, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    pool_builder_t b_dsrc = {.mem = dummy_src, .size = big_len, .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    pool_builder_t b_ddst = {.mem = dummy_dst, .size = big_len, .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&p_cpu, (const NVNmemoryPoolBuilder *)&b_cpu), "inflight b2b: CPU pool initialized");
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&p_nocpu, (const NVNmemoryPoolBuilder *)&b_nocpu), "inflight b2b: CPU_NO_ACCESS pool initialized");
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&p_src, (const NVNmemoryPoolBuilder *)&b_src), "inflight b2b: src pool initialized");
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&p_dsrc, (const NVNmemoryPoolBuilder *)&b_dsrc), "inflight b2b: dummy src pool initialized");
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&p_ddst, (const NVNmemoryPoolBuilder *)&b_ddst), "inflight b2b: dummy dst pool initialized");

    // t_edge: 4x4 RGBA8 (64 bytes, 100% edge slice, no interior pages); t_demand: 4x4 RGBA8 resolved on-demand; t_nocpu: 16x16 RGBA8 in CPU_NO_ACCESS (tex_init_fill)
    NVNtextureBuilder tb; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetTarget(&tb, NVN_TEXTURE_TARGET_2D);
    h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetSize2D(&tb, 4, 4);
    NVNtexture t_edge = {0}, t_demand = {0}, t_nocpu = {0};
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&p_cpu, 0x10000);
    CHECK(h_nvnTextureInitialize(&t_edge, &tb), "inflight b2b: edge-only texture initialized");
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&p_cpu, 0x20000);
    CHECK(h_nvnTextureInitialize(&t_demand, &tb), "inflight b2b: on-demand edge-only texture initialized");
    h_nvnTextureBuilderSetSize2D(&tb, 16, 16);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&p_nocpu, 0x10000);
    CHECK(h_nvnTextureInitialize(&t_nocpu, &tb), "inflight b2b: CPU_NO_ACCESS texture initialized");
    const tex_t *te = (const tex_t *)&t_edge, *td = (const tex_t *)&t_demand, *tn = (const tex_t *)&t_nocpu;

    // Build Sub 1: several 16 MB dummy copies so Sub 1 stays in flight on GPU, followed by OP_COPY_B2B into t_edge, t_demand, t_nocpu.
    enum { N_DUMMY = 6 };
    uint8_t cmd[(N_DUMMY + 3) * 32 + 8];
    size_t pos = 0;
    op_hdr hc = {.op = OP_COPY_B2B, .size = 32}, he = {.op = OP_END, .size = 8};
    for (int i = 0; i < N_DUMMY; i++) {
        uint64_t s = (uint64_t)(uintptr_t)dummy_src, d = (uint64_t)(uintptr_t)dummy_dst, n = big_len;
        memcpy(cmd + pos, &hc, 8); memcpy(cmd + pos + 8, &s, 8); memcpy(cmd + pos + 16, &d, 8); memcpy(cmd + pos + 24, &n, 8); pos += 32;
    }
    struct { uint64_t s, d, n; } copies[3] = {
        {(uint64_t)(uintptr_t)src_mem, (uint64_t)(uintptr_t)te->mem, te->L.size},
        {(uint64_t)(uintptr_t)src_mem, (uint64_t)(uintptr_t)td->mem, td->L.size},
        {(uint64_t)(uintptr_t)src_mem, (uint64_t)(uintptr_t)tn->mem, tn->L.size},
    };
    for (int i = 0; i < 3; i++) {
        memcpy(cmd + pos, &hc, 8); memcpy(cmd + pos + 8, &copies[i].s, 8); memcpy(cmd + pos + 16, &copies[i].d, 8); memcpy(cmd + pos + 24, &copies[i].n, 8); pos += 32;
    }
    memcpy(cmd + pos, &he, 8);

    // Sub 1: commit WITHOUT waiting so the copies are in flight on Metal.
    mtl_sub_begin();
    mtl_exec(cmd);
    uint64_t f1 = mtl_sub_commit();

    // Sub 2 immediately after Sub 1: poll registered textures while Sub 1 is in flight, then resolve t_demand and t_nocpu on-demand.
    mtl_sub_begin();
    nvn_ft_poll();
    id<MTLTexture> mt_demand = tex_mtl(td);
    id<MTLTexture> mt_nocpu = tex_mtl(tn);
    CHECK(mt_demand != nil && tex_cpu_written(td), "inflight b2b: on-demand nvn_ft_written waits and promotes texture");
    CHECK(mt_nocpu != nil, "inflight b2b: CPU_NO_ACCESS texture resolved");
    // Read back t_nocpu and t_demand into src_mem+0x20000/0x30000 via GPU CopyTextureToBuffer to verify non-zero texels arrived.
    NVNcommandBuffer cb; CHECK(h_nvnCommandBufferInitialize(&cb, NULL), "inflight b2b: readback cmdbuf initialized");
    h_nvnCommandBufferAddCommandMemory(&cb, (const NVNmemoryPool *)&p_src, 0x30000, 0x10000);
    h_nvnCommandBufferBeginRecording(&cb);
    NVNcopyRegion r4 = {0, 0, 0, 4, 4, 1}, r16 = {0, 0, 0, 16, 16, 1};
    h_nvnCommandBufferCopyTextureToBuffer(&cb, &t_demand, NULL, &r4, (uint64_t)(uintptr_t)(src_mem + 0x20000), 0);
    h_nvnCommandBufferCopyTextureToBuffer(&cb, &t_nocpu, NULL, &r16, (uint64_t)(uintptr_t)(src_mem + 0x24000), 0);
    NVNcommandHandle ch = h_nvnCommandBufferEndRecording(&cb);
    memset(src_mem + 0x20000, 0, 0x8000);
    mtl_exec(nvn_rec_linear(ch, NULL));
    uint64_t f2 = mtl_sub_commit();
    CHECK(mtl_wait(f1, 5000000000ull) && mtl_wait(f2, 5000000000ull), "inflight b2b: Sub 1 and Sub 2 completed");
    CHECK(src_mem[0x20000] == 0x7E && src_mem[0x20000 + 63] == 0x7E, "inflight b2b: on-demand texture uploaded non-zero GPU-copied pixels");
    CHECK(src_mem[0x24000] == 0x7E && src_mem[0x24000 + 16 * 16 * 4 - 1] == 0x7E, "inflight b2b: tex_init_fill waited for cross-submission GPU copy");

    // Sub 3 after Sub 1 completed: nvn_ft_poll drains g_ft_pend and promotes t_edge even though dlog_cur already moved past in Sub 2.
    mtl_sub_begin();
    nvn_ft_poll();
    CHECK(tex_cpu_written(te) && !nvn_ft_tracked(te->serial), "inflight b2b: deferred edge-only texture promoted after GPU copy landed");
    CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "inflight b2b: Sub 3 completed");

    h_nvnCommandBufferFinalize(&cb);
    h_nvnTextureFinalize(&t_edge); h_nvnTextureFinalize(&t_demand); h_nvnTextureFinalize(&t_nocpu);
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p_cpu); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p_nocpu);
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p_src); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p_dsrc); h_nvnMemoryPoolFinalize((NVNmemoryPool *)&p_ddst);
    mtl_drain();
    munmap(dst_cpu, pool_len); munmap(dst_nocpu, pool_len); munmap(src_mem, pool_len); munmap(dummy_src, big_len); munmap(dummy_dst, big_len);
}
int main(int argc, const char **argv) { @autoreleasepool {
    enum { N = 6442, BASE = 1000 };
    static tex_t t[N];
    for (int i = 0; i < N; i++) { t[i].serial = BASE + i; t[i].d.width = t[i].d.height = 4; t[i].d.depth = 1; t[i].d.format = 0x25; mtl_tex_init(&t[i]); }
    tex_t q = {0};
    q.serial = BASE;
    CHECK(mtl_cpu_tex_count() == 0 && !tex_cpu_written(&q), "empty at start");
    for (int i = 0; i < N; i++) mtl_tex_cpu_written(&t[i]);
    mtl_tex_cpu_written(&t[7]);   // again: no duplicate
    CHECK(mtl_cpu_tex_count() == N, "every CPU-written texture counted once");
    int in = 0; for (int i = 0; i < N; i++) in += tex_cpu_written(&t[i]);
    CHECK(in == N, "every one found");
    tex_t qlo = {.serial = BASE - 1}, qhi = {.serial = BASE + N}, qz = {.serial = 0};
    CHECK(!tex_cpu_written(&qlo) && !tex_cpu_written(&qhi) && !tex_cpu_written(&qz), "serials outside the set are not in it");
    // Misses: a million lookups of serials past the set, as every resolve of a GPU-only texture asks. With the old set's probing this took seconds; with a mixed hash, far less
    uint64_t t0 = bp_now(); int hits = 0;
    for (int i = 0; i < 1000000; i++) { q.serial = BASE + N + 1 + (uint64_t)i; hits += tex_cpu_written(&q); }
    double ms = (bp_now() - t0) / 1e6;
    printf("1,000,000 lookups of serials not in a set of %d consecutive ones: %.1f ms\n", N, ms);
    CHECK(hits == 0, "no miss is reported as a hit");
    CHECK(ms < 1000, "a million misses take well under a second");
    mtl_tex_release(&t[100]); mtl_tex_release(&t[101]);
    CHECK(!tex_cpu_written(&t[100]) && !tex_cpu_written(&t[101]) && tex_cpu_written(&t[102]), "a released texture leaves the set, the others stay");
    CHECK(mtl_cpu_tex_count() == N - 2, "the count follows the releases");
    tex_t z = {0}; mtl_tex_cpu_written(&z);
    CHECK(mtl_cpu_tex_count() == N - 2, "a texture with no serial is not recorded");
    for (int i=0;i<N;i++) mtl_tex_release(&t[i]);
    // NVNtexture is plain data: finalizing a copy ends the copy. The texture stays live while the object it was initialized in holds it; if that object no longer does, the copy was the last one
    static tex_t own, cpy, moved;
    own.magic = MAGIC('T', 'E', 'X', 0); own.serial = 900001; own.d = t[0].d; mtl_tex_init(&own); mtl_tex_cpu_written(&own);
    cpy = own; mtl_tex_release(&cpy);
    CHECK(tex_cpu_written(&own) == 1, "finalizing a copy leaves the texture live");
    mtl_tex_release(&own);
    CHECK(!own_tex_live(own.serial), "finalizing the object itself ends it");
    own.serial = 900002; mtl_tex_init(&own); moved = own; own.magic = 0; mtl_tex_release(&moved);
    CHECK(!own_tex_live(moved.serial), "a copy outliving the object it was initialized in ends the texture");
    retired_classification(); pool_index(); descriptor_replacement(); defer_drain_wait_inflight();
    if (argc > 1 && !strcmp(argv[1], "--metal")) {
        int stress_n = argc > 2 ? atoi(argv[2]) : 40;
        mtl_init(); write_texels_bounds(); finalized_upload(0); finalized_upload(1);
        queued_movie_snapshot(0); queued_movie_snapshot(1); movie_alias_and_lifecycle();
        upload_tear_stress(stress_n, 0); upload_tear_stress(stress_n, 1);
        for (int i=0;i<3;i++) flushed_buffer_upload(i); finalize_during_walk(); poll_asks_again(); copy_finalize_keeps_registration(); pool_finalize_drops_registration(); poll_beside(); hot_edge_demotion(); unresolved_zero_stays_gpu(); gpu_owned_interior_only(); excluded_and_large_dlog(); image_first_use(); handover_holders(); retire_after_completion(); retire_across_threads(); sibling_write_texels_clears_gws(); flush_upload_checks(); inflight_b2b_texture_coherence();
    }
    printf("t_cpu_tex: %d checks, %d failed\n", checks, failed); return failed != 0;
} }
