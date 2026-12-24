// Verifies DM_NVN_UPLOAD_SRC_COPY / up_src_ring_copy: staging file-backed packaged texture uploads into a
// pre-resident anonymous shared ring per upload slot (zero temporary newBufferWithBytesNoCopy / mlock churn),
// ring growth & batch splitting, oversized texture fallback, same-submission GPU write-hazard fallback,
// DM_NVN_UPLOAD_SRC_COPY=0 opt-out, and small_working_set cap bounds.
#include "../nvn/nvn_mtl.m"
#include <fcntl.h>
#include <unistd.h>
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int g_test_guest_file_on = 1;
int dm_guest_file_active(void) { return g_test_guest_file_on; }

static int checks, failed;
#define CHECK(label, c) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

typedef struct { tex_t t; uint8_t *ref; size_t bytes; } upl;

static void make_tex(upl *u, uint8_t *pool_mem, pool_t *pool, size_t off, unsigned w, unsigned h, unsigned seed) {
    static uint64_t serial = 91000;
    memset(u, 0, sizeof *u);
    u->t = (tex_t){.magic = MAGIC('T', 'E', 'X', 0), .has_layout = 1, .serial = serial++};
    u->t.d = (nvn_texdesc){.target = 1, .format = NVN_FORMAT_RGBA8, .width = w, .height = h, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&u->t.d, &u->t.L);
    u->t.pool = pool; u->t.mem = pool_mem + off; u->t.off = off;
    u->bytes = (size_t)w * h * 4;
    u->ref = malloc(u->bytes);
    uint32_t *p = (uint32_t *)u->ref;
    for (size_t i = 0; i < u->bytes / 4; i++) p[i] = (uint32_t)(i * 2654435761u + seed * 40503u + 0x9e3779b9u);
    dm_guest_write_prepare(u->t.mem, u->t.L.size);
    CHECK("swizzle succeeds", !nvn_swizzle(&u->t.d, 0, 0, u->ref, w * 4, u->t.mem));
}

static int same_texels(id<MTLTexture> tex, const upl *u) {
    unsigned w = u->t.d.width, h = u->t.d.height;
    id<MTLBuffer> rb = [g_dev newBufferWithLength:u->bytes options:MTLResourceStorageModeShared];
    if (!rb) abort();
    id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> ce = [cb blitCommandEncoder];
    [ce copyFromTexture:tex sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(w, h, 1)
               toBuffer:rb destinationOffset:0 destinationBytesPerRow:w * 4 destinationBytesPerImage:u->bytes];
    [ce endEncoding]; [cb commit]; [cb waitUntilCompleted];
    return cb.status == MTLCommandBufferStatusCompleted && !memcmp(rb.contents, u->ref, u->bytes);
}

int main(void) { @autoreleasepool {
    mtl_init();
    CHECK("GPU deswizzle is available", g_nvn_deswz_gpu);

    // 1. Cap bounds on small_working_set (< 6 GiB) vs large working set (>= 6 GiB).
    CHECK("small working set uses 1 MiB min, 4 MiB slot cap and 2 MiB max copy",
          up_src_slot_min_for(4ull << 30) == UP_SRC_SLOT_MIN_SMALL && up_src_slot_cap_for(4ull << 30) == UP_SRC_SLOT_CAP_SMALL && up_src_copy_max_for(4ull << 30) == UP_SRC_COPY_MAX_SMALL);
    CHECK("large working set uses 4 MiB min, 16 MiB slot cap and 8 MiB max copy",
          up_src_slot_min_for(16ull << 30) == UP_SRC_SLOT_MIN && up_src_slot_cap_for(16ull << 30) == UP_SRC_SLOT_CAP && up_src_copy_max_for(16ull << 30) == UP_SRC_COPY_MAX);

    // 2. Real unlinked MAP_SHARED file-backed pool (range_file_backed == 1) and an anonymous pool (range_file_backed == 0).
    const size_t FILE_POOL_SZ = 64u << 20;
    const size_t ANON_POOL_SZ = 16u << 20;
    char tmpl[] = "/tmp/t_upload_src_copy.XXXXXX";
    int fd = mkstemp(tmpl);
    CHECK("create unlinked backing file", fd >= 0 && !unlink(tmpl) && !ftruncate(fd, (off_t)FILE_POOL_SZ));
    uint8_t *fmem = mmap(NULL, FILE_POOL_SZ, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    uint8_t *amem = mmap(NULL, ANON_POOL_SZ, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (fmem == MAP_FAILED || amem == MAP_FAILED) abort();
    CHECK("range_file_backed identifies MAP_SHARED file and rejects anonymous memory",
          range_file_backed(fmem, FILE_POOL_SZ) == 1 && range_file_backed(amem, ANON_POOL_SZ) == 0);

    pool_t fpool = {.magic = MAGIC('P', 'O', 'O', 'L'), .mem = fmem, .size = FILE_POOL_SZ, .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    pool_t apool = {.magic = MAGIC('P', 'O', 'O', 'L'), .mem = amem, .size = ANON_POOL_SZ, .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    g_test_guest_file_on = 1;
    mtl_pool_add_flags(fmem, FILE_POOL_SZ, fpool.flags); nvn_dirty_add_range(fmem, FILE_POOL_SZ);
    mtl_pool_add_flags(amem, ANON_POOL_SZ, apool.flags); nvn_dirty_add_range(amem, ANON_POOL_SZ);

    // 3. Auto mode (DM_NVN_UPLOAD_SRC_COPY unset): anonymous pool stays on up_big_src; file-backed pool stages in g_up_slot_src[].
    g_up_src_copy_env = -1;
    {
        upl ua;
        make_tex(&ua, amem, &apool, 0, 256, 256, 11);
        uint64_t m0 = g_up_src_made, c0 = atomic_load(&g_up_src_copy_n);
        mtl_sub_begin();
        id<MTLTexture> ta = tex_mtl(&ua.t);
        CHECK("anon pool auto upload completes", ta && mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error());
        CHECK("anon pool in auto mode uses up_big_src and skips ring copy", g_up_src_made - m0 == 1 && atomic_load(&g_up_src_copy_n) == c0);
        CHECK("anon pool texels match", same_texels(ta, &ua));
        mtl_tex_release(&ua.t); free(ua.ref);
    }
    {
        // Upload 6 textures from the file-backed pool (~4.5 MiB total > 4 MiB initial slot -> grows slot in place without splitting batches).
        upl uf[6];
        for (int i = 0; i < 6; i++) make_tex(&uf[i], fmem, &fpool, (size_t)i * (2u << 20), 512, 256 + 64 * (i % 3), 20 + i);
        uint64_t m0 = g_up_src_made, c0 = atomic_load(&g_up_src_copy_n);
        unsigned s0 = g_up_seq;
        mtl_sub_begin();
        id<MTLTexture> got[6];
        for (int i = 0; i < 6; i++) got[i] = tex_mtl(&uf[i].t);
        CHECK("file-backed ring upload completes", mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error());
        CHECK("in-place ring growth keeps a single upload batch with 0 no-copy buffers and 6 ring copies",
              g_up_seq - s0 == 1 && g_up_src_made == m0 && atomic_load(&g_up_src_copy_n) - c0 == 6);
        for (int i = 0; i < 6; i++) CHECK("file-backed ring texels match CPU reference", got[i] && same_texels(got[i], &uf[i]));
        for (int i = 0; i < 6; i++) { mtl_tex_release(&uf[i].t); free(uf[i].ref); }
    }

    // 4. High-water pre-sizing (g_up_src_want[]) + cap overflow split onto an idle next slot (20 MiB of 4 MiB textures > 16 MiB slot cap).
    {
        for (unsigned s = 0; s < 3; s++) g_up_src_want[s] = UP_SRC_SLOT_CAP;
        upl wrap[5];
        for (int i = 0; i < 5; i++) make_tex(&wrap[i], fmem, &fpool, (size_t)(16 + i * 5) << 20, 1024, 1024, 50 + i);
        uint64_t m0 = g_up_src_made, c0 = atomic_load(&g_up_src_copy_n);
        unsigned s0 = g_up_seq;
        mtl_sub_begin();
        id<MTLTexture> got[5];
        for (int i = 0; i < 5; i++) got[i] = tex_mtl(&wrap[i].t);
        CHECK("ring-wrap submission completes", mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error());
        CHECK("ring-wrap splits into 2 batches when next slot is idle with 0 no-copy buffers and 5 ring copies",
              g_up_seq - s0 == 2 && g_up_src_made == m0 && atomic_load(&g_up_src_copy_n) - c0 == 5);
        for (int i = 0; i < 5; i++) CHECK("ring-wrap texels match", got[i] && same_texels(got[i], &wrap[i]));
        for (int i = 0; i < 5; i++) { mtl_tex_release(&wrap[i].t); free(wrap[i].ref); }
    }

    // 4b. When the open slot is at cap (16 MiB) and the next slot is busy, fall back to up_big_src instead of stalling on up_wait_zero.
    {
        upl burst[5];
        for (int i = 0; i < 5; i++) make_tex(&burst[i], fmem, &fpool, (size_t)(16 + i * 5) << 20, 1024, 1024, 70 + i);
        uint64_t m0 = g_up_src_made, c0 = atomic_load(&g_up_src_copy_n);
        unsigned s0 = g_up_seq;
        mtl_sub_begin();
        id<MTLTexture> got[5];
        for (int i = 0; i < 4; i++) got[i] = tex_mtl(&burst[i].t);
        unsigned next_slot = g_up_seq % 3;
        atomic_store(&g_up_alloc_busy[next_slot], 1);
        got[4] = tex_mtl(&burst[4].t);
        atomic_store(&g_up_alloc_busy[next_slot], 0);
        CHECK("busy-slot overflow submission completes without waiting", mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error());
        CHECK("busy-slot overflow avoids batch split and falls back to up_big_src for the 5th texture",
              g_up_seq - s0 == 1 && atomic_load(&g_up_src_copy_n) - c0 == 4 && g_up_src_made - m0 == 1);
        for (int i = 0; i < 5; i++) CHECK("busy-slot overflow texels match", got[i] && same_texels(got[i], &burst[i]));
        for (int i = 0; i < 5; i++) { mtl_tex_release(&burst[i].t); free(burst[i].ref); }
    }

    // 5. Oversized texture (> UP_SRC_COPY_MAX = 8 MiB, e.g. 2048x2048 RGBA8 = 16 MiB) falls back cleanly to up_big_src.
    {
        upl huge;
        make_tex(&huge, fmem, &fpool, 46u << 20, 2048, 2048, 88);
        CHECK("huge texture exceeds up_src_copy_max", huge.t.L.size > up_src_copy_max());
        uint64_t m0 = g_up_src_made, c0 = atomic_load(&g_up_src_copy_n);
        mtl_sub_begin();
        id<MTLTexture> th = tex_mtl(&huge.t);
        CHECK("oversized fallback completes", th && mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error());
        CHECK("oversized texture bypasses ring copy and uses up_big_src", g_up_src_made - m0 == 1 && atomic_load(&g_up_src_copy_n) == c0);
        CHECK("oversized texture texels match", same_texels(th, &huge));
        mtl_tex_release(&huge.t); free(huge.ref);
    }

    // 6. DM_NVN_UPLOAD_SRC_COPY=0 disables ring copy even on file-backed pools; =1 forces it on anonymous pools (before OP_COPY_B2B materializes fpool).
    {
        g_up_src_copy_env = 0;
        upl uoff;
        make_tex(&uoff, fmem, &fpool, 4u << 20, 256, 256, 303);
        uint64_t m0 = g_up_src_made, c0 = atomic_load(&g_up_src_copy_n);
        mtl_sub_begin();
        id<MTLTexture> toff = tex_mtl(&uoff.t);
        CHECK("opt-out upload completes", toff && mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error());
        CHECK("opt-out uses up_big_src instead of ring copy", g_up_src_made - m0 == 1 && atomic_load(&g_up_src_copy_n) == c0);
        CHECK("opt-out texels match", same_texels(toff, &uoff));
        mtl_tex_release(&uoff.t); free(uoff.ref);

        g_up_src_copy_env = 2;
        upl uforce;
        make_tex(&uforce, amem, &apool, 2u << 20, 256, 256, 404);
        uint64_t m1 = g_up_src_made, c1 = atomic_load(&g_up_src_copy_n);
        mtl_sub_begin();
        id<MTLTexture> tf = tex_mtl(&uforce.t);
        CHECK("forced ring upload on anon pool completes", tf && mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error());
        CHECK("forced ring upload stages anon pool without no-copy buffer", g_up_src_made == m1 && atomic_load(&g_up_src_copy_n) - c1 == 1);
        CHECK("forced ring upload texels match", same_texels(tf, &uforce));
        mtl_tex_release(&uforce.t); free(uforce.ref);
        g_up_src_copy_env = -1;
    }

    // 7. Same-submission GPU copy write-hazard: tex_gpu_write_pending() MUST bypass up_src_ring_copy so GPU reads the copied bytes, not stale CPU bytes.
    {
        upl src, dst;
        make_tex(&src, fmem, &fpool, 0, 256, 256, 101);
        make_tex(&dst, fmem, &fpool, 2u << 20, 256, 256, 202);
        struct { op_hdr c0; uint64_t a0[3]; op_hdr bc; p_blend_color col; op_hdr end; } ops = {
            .c0 = {OP_COPY_B2B, sizeof(op_hdr) + 24}, .a0 = {(uintptr_t)src.t.mem, (uintptr_t)dst.t.mem, dst.t.L.size},
            .bc = {OP_BLEND_COLOR, sizeof(op_hdr) + sizeof(p_blend_color)}, .end = {OP_END, sizeof(op_hdr)}};
        uint64_t m0 = g_up_src_made, c0 = atomic_load(&g_up_src_copy_n);
        mtl_sub_begin();
        mtl_exec((const uint8_t *)&ops);
        id<MTLTexture> td = tex_mtl(&dst.t);
        CHECK("GPU-written texture submission completes", td && mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error());
        CHECK("GPU-written texture bypassed ring copy to preserve queue order",
              atomic_load(&g_up_src_copy_n) == c0 && g_up_src_made >= m0);
        CHECK("GPU-written texture shows copied texels, not stale CPU contents", same_texels(td, &src));
        mtl_tex_release(&src.t); free(src.ref);
        mtl_tex_release(&dst.t); free(dst.ref);
    }

    mtl_drain();
    mtl_alias_drop_pool(&fpool); mtl_alias_drop_pool(&apool);
    nvn_dirty_remove_range(fmem); mtl_pool_del(fmem);
    nvn_dirty_remove_range(amem); mtl_pool_del(amem);
    mtl_drain();
    munmap(fmem, FILE_POOL_SZ); munmap(amem, ANON_POOL_SZ); close(fd);
    printf("t_upload_src_copy: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
