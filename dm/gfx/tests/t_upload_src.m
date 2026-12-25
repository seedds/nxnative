// Uploads from a large pool (BIG_MIN) read their storage through a zero-copy buffer of the upload batch (up_big_src), which the batch makes resident and retires. One texture
// needs one such buffer: a second is made only when taking its staging flushed the batch that held the first. Before, every staged upload made two, and a scene load of Switch
// Sports Resort (855 textures, 908 MB) added twice its storage to the residency set. Checks the count and every texel, for small textures in one batch and for 64 MB ones whose
// staging splits the batches (UP_BATCH_BYTES). A buffer copy over a texture's storage: after it completes, only that texture is uploaded again (its pages stamped at completion,
// post_run); in the same submission, a texture already uploaded and one not yet uploaded both show the copied texels. Only an upload that depends on the copy submits its
// prefix. A CPU upload waits for the copy before reading
// its storage; a queue event keeps the copy pending until after the lookup starts. A buffer clear over a texture's storage behaves as a copy does.
#include "../nvn/nvn_mtl.m"
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }
static int checks, failed;
#define CHECK(label, c) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

enum { POOL_SIZE = 768u << 20 };

typedef struct { tex_t t; uint8_t *ref; size_t bytes; } upl;

static void make(upl *u, uint8_t *pool_mem, pool_t *pool, size_t off, unsigned w, unsigned h, unsigned seed) {
    static uint64_t serial = 77000;
    memset(u, 0, sizeof *u);
    u->t = (tex_t){.magic = MAGIC('T', 'E', 'X', 0), .has_layout = 1, .serial = serial++};
    u->t.d = (nvn_texdesc){.target = 1, .format = NVN_FORMAT_RGBA8, .width = w, .height = h, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&u->t.d, &u->t.L);
    u->t.pool = pool; u->t.mem = pool_mem + off; u->t.off = off;
    u->bytes = (size_t)w * h * 4;
    u->ref = malloc(u->bytes);
    uint32_t *p = (uint32_t *)u->ref;
    for (size_t i = 0; i < u->bytes / 4; i++) p[i] = (uint32_t)(i * 2654435761u + seed * 40503u);
    dm_guest_write_prepare(u->t.mem, u->t.L.size);
    CHECK("reference swizzle succeeds", !nvn_swizzle(&u->t.d, 0, 0, u->ref, w * 4, u->t.mem));
}

static int same_texels(id<MTLTexture> tex, const upl *u) {
    unsigned w = u->t.d.width, h = u->t.d.height;
    id<MTLBuffer> rb = [g_dev newBufferWithLength:u->bytes options:MTLResourceStorageModeShared];
    if (!rb) abort();
    id<MTLCommandBuffer> cb = q_cb(); id<MTLBlitCommandEncoder> ce = [cb blitCommandEncoder];
    [ce copyFromTexture:tex sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(w, h, 1) toBuffer:rb destinationOffset:0 destinationBytesPerRow:w * 4 destinationBytesPerImage:u->bytes];
    [ce endEncoding]; [cb commit]; [cb waitUntilCompleted];
    return cb.status == MTLCommandBufferStatusCompleted && !memcmp(rb.contents, u->ref, u->bytes);
}

// Uploads n textures in one submission; returns the zero-copy source buffers made and the upload batches begun
static void upload_all(upl *u, int n, uint64_t *made, unsigned *batches) {
    uint64_t m0 = g_up_src_made; unsigned s0 = g_up_seq;
    mtl_sub_begin();
    id<MTLTexture> got[16];
    for (int i = 0; i < n; i++) { got[i] = tex_mtl(&u[i].t); CHECK("texture resolves", got[i] != nil); }
    CHECK("submission completes", mtl_wait(mtl_sub_commit(), 10000000000ull));
    CHECK("no GPU error", !mtl_last_commit_error());
    *made = g_up_src_made - m0; *batches = g_up_seq - s0;
    for (int i = 0; i < n; i++) CHECK("every texel matches the CPU reference", got[i] && same_texels(got[i], &u[i]));
}

int main(void) { @autoreleasepool {
    mtl_init();
    CHECK("GPU deswizzle is available", g_nvn_deswz_gpu);
    uint8_t *mem = mmap(NULL, POOL_SIZE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (mem == MAP_FAILED) abort();
    pool_t pool = {.magic = MAGIC('P', 'O', 'O', 'L'), .mem = mem, .size = POOL_SIZE, .flags = NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    mtl_pool_add(mem, POOL_SIZE); nvn_dirty_add_range(mem, POOL_SIZE);

    upl small[8]; uint64_t made; unsigned batches;
    for (int i = 0; i < 8; i++) make(&small[i], mem, &pool, (size_t)i << 20, 256, 128 + 16 * i, i);
    upload_all(small, 8, &made, &batches);
    printf("small: %llu source buffers for 8 textures, %u batches\n", (unsigned long long)made, batches);
    CHECK("one zero-copy source buffer per texture in one batch", made == 8 && batches == 1);

    upl incoming;
    make(&incoming, mem, &pool, 9u << 20, small[0].t.d.width, small[0].t.d.height, 99);
    mtl_sub_begin();
    mtl_sub_copy((uintptr_t)incoming.t.mem, (uintptr_t)small[0].t.mem, small[0].t.L.size);
    CHECK("buffer copy completes", mtl_wait(mtl_sub_commit(), 10000000000ull));
    free(small[0].ref); small[0].ref = incoming.ref;
    upload_all(small, 2, &made, &batches);
    CHECK("only the overwritten texture was uploaded", made == 1);
    mtl_tex_release(&incoming.t);

    // Pool compaction as Skywalker Saga does it: copies move texture storage, then a command, then the textures are read in the same submission
    upl moved[2], late;
    make(&late, mem, &pool, 11u << 20, small[1].t.d.width, small[1].t.d.height, 200);   // written by the CPU, not uploaded yet
    for (int i = 0; i < 2; i++) make(&moved[i], mem, &pool, (size_t)(12 + i) << 20, small[1].t.d.width, small[1].t.d.height, 300 + i);
    struct { op_hdr c0; uint64_t a0[3]; op_hdr c1; uint64_t a1[3]; op_hdr bc; p_blend_color col; op_hdr end; } ops = {
        .c0 = {OP_COPY_B2B, sizeof(op_hdr) + 24}, .a0 = {(uintptr_t)moved[0].t.mem, (uintptr_t)small[1].t.mem, small[1].t.L.size},
        .c1 = {OP_COPY_B2B, sizeof(op_hdr) + 24}, .a1 = {(uintptr_t)moved[1].t.mem, (uintptr_t)late.t.mem, late.t.L.size},
        .bc = {OP_BLEND_COLOR, sizeof(op_hdr) + sizeof(p_blend_color)}, .end = {OP_END, sizeof(op_hdr)}};
    mtl_sub_begin();
    CHECK("the destination is accessed before its copy in the same submission", tex_mtl(&small[1].t) != nil);
    uint64_t copy_gen = g_cbgen;
    mtl_exec((const uint8_t *)&ops);
    CHECK("a state command leaves the copies in the main command buffer", g_cbgen == copy_gen);
    upl unrelated;
    make(&unrelated, mem, &pool, 10u << 20, 256, 144, 400);   // between the two destinations
    id<MTLTexture> outside = tex_mtl(&unrelated.t);
    CHECK("an unrelated texture upload leaves the copies pending", outside && g_cbgen == copy_gen);
    id<MTLTexture> kept = tex_mtl(&small[1].t), fresh = tex_mtl(&late.t);
    uint64_t reups_after_copy = g_pkg_reuploads;
    CHECK("dependent GPU uploads submit one copy prefix", g_cbgen == copy_gen + 1);
    CHECK("same-submission copy completes", mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error());
    CHECK("the unrelated upload keeps its texels", outside && same_texels(outside, &unrelated));
    CHECK("an uploaded texture read after a copy over it in the same submission shows the copy", kept && same_texels(kept, &moved[0]));
    CHECK("a new texture read after a copy over it in the same submission shows the copy", fresh && same_texels(fresh, &moved[1]));
    mtl_sub_begin();
    CHECK("next submission keeps copy-updated textures without re-uploading", tex_mtl(&small[1].t) == kept && tex_mtl(&late.t) == fresh && g_pkg_reuploads == reups_after_copy);
    CHECK("clean follow-up submission completes", mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error());

    // A buffer clear writes the storage as a copy does: textures show it after it completes and later in its own submission. Copies and clears in a row are one run.
    upl clr[3];   // cleared, its neighbour, and one not uploaded yet
    for (int i = 0; i < 3; i++) make(&clr[i], mem, &pool, (size_t)(240 + i) << 20, small[1].t.d.width, small[1].t.d.height, 600 + i);
    upload_all(clr, 2, &made, &batches);
    const uint32_t v0 = 0xff302010u, v1 = 0xff605040u, v2 = 0x7f7f7f7fu;   // a pattern copy (v0, v1) and a fillBuffer (v2)
    struct { op_hdr f; p_clear_buf a; op_hdr end; } clear = {
        .f = {OP_CLEAR_BUF, sizeof(op_hdr) + sizeof(p_clear_buf)}, .a = {(uintptr_t)clr[0].t.mem, clr[0].t.L.size, v0, 0}, .end = {OP_END, sizeof(op_hdr)}};
    mtl_sub_begin(); mtl_exec((const uint8_t *)&clear);
    CHECK("buffer clear completes", mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error());
    memset_pattern4(clr[0].ref, &v0, clr[0].bytes);
    upload_all(clr, 2, &made, &batches);
    CHECK("only the cleared texture was uploaded", made == 1);
    struct { op_hdr c; uint64_t b[3]; op_hdr f0; p_clear_buf a0; op_hdr f1; p_clear_buf a1; op_hdr bc; p_blend_color col; op_hdr end; } run = {
        .c = {OP_COPY_B2B, sizeof(op_hdr) + 24}, .b = {(uintptr_t)moved[0].t.mem, (uintptr_t)clr[1].t.mem, clr[1].t.L.size},
        .f0 = {OP_CLEAR_BUF, sizeof(op_hdr) + sizeof(p_clear_buf)}, .a0 = {(uintptr_t)clr[0].t.mem, clr[0].t.L.size, v1, 0},
        .f1 = {OP_CLEAR_BUF, sizeof(op_hdr) + sizeof(p_clear_buf)}, .a1 = {(uintptr_t)clr[2].t.mem, clr[2].t.L.size, v2, 0},
        .bc = {OP_BLEND_COLOR, sizeof(op_hdr) + sizeof(p_blend_color)}, .end = {OP_END, sizeof(op_hdr)}};
    mtl_sub_begin();
    CHECK("the texture is accessed before its storage is cleared in the same submission", tex_mtl(&clr[0].t) != nil);
    uint64_t clear_gen = g_cbgen, clear_runs = g_b2b_runs;
    mtl_exec((const uint8_t *)&run);
    CHECK("a copy and two clears are one run in the main command buffer", g_b2b_runs == clear_runs + 1 && g_cbgen == clear_gen);
    kept = tex_mtl(&clr[0].t); fresh = tex_mtl(&clr[2].t);
    uint64_t reups_after_clear = g_pkg_reuploads;
    CHECK("uploads that depend on a clear submit one prefix", g_cbgen == clear_gen + 1);
    CHECK("same-submission clear completes", mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error());
    memset_pattern4(clr[0].ref, &v1, clr[0].bytes); memset_pattern4(clr[2].ref, &v2, clr[2].bytes);
    CHECK("an uploaded texture read after a clear over it in the same submission shows the clear", kept && same_texels(kept, &clr[0]));
    CHECK("a new texture read after a clear over it in the same submission shows the clear", fresh && same_texels(fresh, &clr[2]));
    mtl_sub_begin();
    CHECK("next submission keeps the cleared textures without re-uploading", tex_mtl(&clr[0].t) == kept && tex_mtl(&clr[2].t) == fresh && g_pkg_reuploads == reups_after_clear);
    CHECK("follow-up submission after the clear completes", mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error());
    upl beside;   // a clear of other data in the host page it shares: its bytes are compared, not uploaded
    make(&beside, mem, &pool, 243u << 20, 32, 32, 603);
    CHECK("the small texture shares its host page", beside.t.L.size + 256 <= (size_t)getpagesize());
    upload_all(&beside, 1, &made, &batches);
    clear.a = (p_clear_buf){(uintptr_t)beside.t.mem + beside.t.L.size, 256, v0, 0};
    mtl_sub_begin(); mtl_exec((const uint8_t *)&clear);
    CHECK("a clear beside a texture completes", mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error());
    upload_all(&beside, 1, &made, &batches);
    CHECK("a clear beside a texture in its host page uploads nothing", made == 0);
    mtl_tex_release(&beside.t); free(beside.ref);
    for (int i = 0; i < 3; i++) { mtl_tex_release(&clr[i].t); free(clr[i].ref); }

    // Force the CPU fallback while the GPU is held behind an event. Committing the copy alone is insufficient: the CPU must wait before snapshotting its destination.
    upl cpu;
    make(&cpu, mem, &pool, 14u << 20, moved[1].t.d.width, moved[1].t.d.height, 500);
    struct { op_hdr c; uint64_t a[3]; op_hdr bc; p_blend_color col; op_hdr end; } cpu_ops = {
        .c = {OP_COPY_B2B, sizeof(op_hdr) + 24}, .a = {(uintptr_t)moved[1].t.mem, (uintptr_t)cpu.t.mem, cpu.t.L.size},
        .bc = {OP_BLEND_COLOR, sizeof(op_hdr) + sizeof(p_blend_color)}, .end = {OP_END, sizeof(op_hdr)}};
    int gpu = g_nvn_deswz_gpu; g_nvn_deswz_gpu = 0;
    id<MTLSharedEvent> gate = [g_dev newSharedEvent];
    [g_q4 waitForEvent:gate value:1];
    mtl_sub_begin(); mtl_exec((const uint8_t *)&cpu_ops);
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 200000000), dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ gate.signaledValue = 1; });
    id<MTLTexture> from_cpu = tex_mtl(&cpu.t);
    CHECK("CPU upload waits for the buffer copy", gate.signaledValue == 1);
    CHECK("CPU upload submission completes", mtl_wait(mtl_sub_commit(), 10000000000ull) && !mtl_last_commit_error());
    CHECK("CPU upload reads copied texels", from_cpu && same_texels(from_cpu, &moved[1]));
    g_nvn_deswz_gpu = gpu;
    mtl_tex_release(&cpu.t); free(cpu.ref);
    for (int i = 0; i < 2; i++) { mtl_tex_release(&moved[i].t); free(moved[i].ref); }
    mtl_tex_release(&late.t); free(late.ref);
    mtl_tex_release(&unrelated.t); free(unrelated.ref);

    upl big[3];   // 64 MB each: the third's staging no longer fits the batch's 128 MB, so taking it flushes the batch
    for (int i = 0; i < 3; i++) make(&big[i], mem, &pool, (size_t)(16 + 72 * i) << 20, 4096, 4096, 100 + i);
    upload_all(big, 3, &made, &batches);
    printf("big: %llu source buffers for 3 textures, %u batches\n", (unsigned long long)made, batches);
    if (up_src_budget()) {
        CHECK("the source budget splits before each 64 MiB texture", batches == 3);
        CHECK("each texture needs only the source buffer in its own batch", made == 3);
    } else {
        CHECK("staging splits the batches", batches >= 2);
        CHECK("a second source buffer only for a texture whose staging flushed its batch", made == 3 + (batches - 1));
    }

    for (int i = 0; i < 8; i++) { mtl_tex_release(&small[i].t); free(small[i].ref); }
    for (int i = 0; i < 3; i++) { mtl_tex_release(&big[i].t); free(big[i].ref); }

    // Addressed pools below BIG_MIN (e.g. Unity's 16 MiB texture pools): until gmem_map is active (or on a gmem_skip segment), uploads must use temporary source buffers rather than wiring the whole pool.
    {
        const size_t SMALL_POOL = 16u << 20;
        uint8_t *m0 = mmap(NULL, SMALL_POOL, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
        uint8_t *m1 = mmap(NULL, SMALL_POOL, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
        uint8_t *m2 = mmap(NULL, SMALL_POOL, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
        if (m0 == MAP_FAILED || m1 == MAP_FAILED || m2 == MAP_FAILED) abort();
        pool_t p0 = {.magic = MAGIC('P', 'O', 'O', 'L'), .mem = m0, .size = SMALL_POOL, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
        pool_t p1 = {.magic = MAGIC('P', 'O', 'O', 'L'), .mem = m1, .size = SMALL_POOL, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
        pool_t p2 = {.magic = MAGIC('P', 'O', 'O', 'L'), .mem = m2, .size = SMALL_POOL, .flags = NVN_MEMORY_POOL_FLAGS_VIRTUAL | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
        mtl_pool_add_flags(m0, SMALL_POOL, p0.flags); nvn_dirty_add_range(m0, SMALL_POOL); mtl_pool_addressed(m0, SMALL_POOL);
        upl u0[2];
        for (int i = 0; i < 2; i++) make(&u0[i], m0, &p0, (size_t)i << 20, 256, 128, 600 + i);
        upload_all(u0, 2, &made, &batches);
        os_unfair_lock_lock(&g_mu);
        int i0 = pool_held((uintptr_t)m0, SMALL_POOL);
        int r0 = i0 >= 0 ? g_pools[i0].res : -1;
        os_unfair_lock_unlock(&g_mu);
        CHECK("addressed <BIG_MIN pool without gmem_map uses temporary upload sources", made == 2);
        CHECK("addressed <BIG_MIN pool without gmem_map stays non-resident after texture upload", r0 == 0);

        // Once gmem_map is active, an addressed non-skipped pool skips temporary source buffers and wires once.
        CHECK("gmem_map builds raw memory table", gmem_map() != nil);
        mtl_pool_add_flags(m1, SMALL_POOL, p1.flags); nvn_dirty_add_range(m1, SMALL_POOL); mtl_pool_addressed(m1, SMALL_POOL);
        upl u1;
        make(&u1, m1, &p1, 0, 256, 128, 610);
        upload_all(&u1, 1, &made, &batches);
        os_unfair_lock_lock(&g_mu);
        int i1 = pool_held((uintptr_t)m1, SMALL_POOL);
        int r1 = i1 >= 0 ? g_pools[i1].res : -1;
        os_unfair_lock_unlock(&g_mu);
        CHECK("addressed <BIG_MIN pool with active gmem_map skips temporary upload source", made == 0);
        CHECK("addressed <BIG_MIN pool with active gmem_map wires the pool", r1 == 1);

        // A texture-only sparse segment excluded by gmem_map (gmem_skip) still uses temporary upload sources and stays non-resident.
        mtl_pool_add_flags(m2, SMALL_POOL, p2.flags); nvn_dirty_add_range(m2, SMALL_POOL); mtl_pool_addressed(m2, SMALL_POOL);
        vtex_add(99001, &p2, (uintptr_t)m2, (uintptr_t)m2 + SMALL_POOL);
        CHECK("gmem_map rebuild skips texture-only virtual segment", gmem_map() != nil);
        upl u2;
        make(&u2, m2, &p2, 0, 256, 128, 620);
        upload_all(&u2, 1, &made, &batches);
        os_unfair_lock_lock(&g_mu);
        int i2 = pool_held((uintptr_t)m2, SMALL_POOL);
        int r2 = i2 >= 0 ? g_pools[i2].res : -1;
        int s2 = i2 >= 0 ? g_pools[i2].gmem_skip : -1;
        os_unfair_lock_unlock(&g_mu);
        CHECK("gmem_skip segment uses temporary upload source even with active gmem_map", made == 1);
        CHECK("gmem_skip segment stays non-resident after texture upload", r2 == 0 && s2 == 1);

        vtex_del(99001);
        for (int i = 0; i < 2; i++) { mtl_tex_release(&u0[i].t); free(u0[i].ref); }
        mtl_tex_release(&u1.t); free(u1.ref);
        mtl_tex_release(&u2.t); free(u2.ref);
        mtl_drain();
        mtl_alias_drop_pool(&p0); mtl_alias_drop_pool(&p1); mtl_alias_drop_pool(&p2);
        nvn_dirty_remove_range(m0); mtl_pool_del(m0);
        nvn_dirty_remove_range(m1); mtl_pool_del(m1);
        nvn_dirty_remove_range(m2); mtl_pool_del(m2);
        mtl_drain();
        munmap(m0, SMALL_POOL); munmap(m1, SMALL_POOL); munmap(m2, SMALL_POOL);
    }

    mtl_drain(); mtl_alias_drop_pool(&pool); nvn_dirty_remove_range(mem); mtl_pool_del(mem); mtl_drain(); munmap(mem, POOL_SIZE);
    printf("t_upload_src: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
