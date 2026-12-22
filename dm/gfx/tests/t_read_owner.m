// ReadTexels on a thread other than the submit thread (GitHub issue #1814): the upload batch is the submit thread's (up_owner_check aborts on any other), so a reader never uploads,
// syncs or makes a host texture; it takes the texture's storage whenever that holds the content. Tears of the Kingdom's bake::ModuleMgr reads textures on its own thread: the reader
// found a texture not taken from its storage, the submit thread marked it CPU-written meanwhile, and tex_mtl_ took the packaged path and uploaded on the reader's thread (abort).
// The race is made here by its outcome: each case gives tex_mtl_ the classification the submit thread left, on a thread that is not the submit thread.
//   a: CPU-written, never resolved (the first upload in the report's crash)
//   b: resolved as a GPU texture, then CPU-written (a rewrite the poll found): rebuilt as packaged on the submit thread only
//   c: never resolved, never classified: read from its storage, left unresolved, so its first use on the submit thread still takes it from its storage
// An abort in any case fails the test (the process exits on SIGABRT).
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
#define CHECK(c, label) do { checks++; int ok_ = !!(c); printf("%-80s %s\n", label, ok_ ? "PASS" : "FAIL"); failed += !ok_; } while (0)

enum { W = 64, H = 64, LEN = 1 << 20 };
static uint8_t *g_mem; static pool_t g_pool; static NVNtextureBuilder g_tb;
static uint8_t g_want[W * H * 4];

// The submit thread is a parked helper; the test's own thread plays the game's reader, and becomes the submit thread for a submission (mtl_sub_begin takes the calling thread)
static pthread_t g_helper; static dispatch_semaphore_t g_park;
static void *helper_main(void *a) { (void)a; dispatch_semaphore_wait(g_park, DISPATCH_TIME_FOREVER); return NULL; }
static void as_reader(void) { g_sub_thread = g_helper; atomic_store(&g_sub_thread_set, 1); }
static void submit(const tex_t *t) { mtl_sub_begin(); tex_mtl(t); CHECK(mtl_wait(mtl_sub_commit(), 5000000000ull), "  the submit thread's submission completes"); as_reader(); }

// Initializes a texture at off whose storage holds the pattern, written before the texture exists (a scratch object over the same storage gives the layout), so no tracking sees a write
static void make(NVNtexture *tex, size_t off, int fill) {
    h_nvnTextureBuilderSetStorage(&g_tb, (NVNmemoryPool *)&g_pool, (ptrdiff_t)off);
    if (fill) {
        NVNtexture scratch = {0}; CHECK(h_nvnTextureInitialize(&scratch, &g_tb), "  scratch texture initialized");
        tex_t *s = (tex_t *)&scratch;
        dm_guest_write_prepare(s->mem, s->L.size);
        CHECK(!nvn_swizzle(&s->d, 0, 0, g_want, W * 4, s->mem), "  pattern swizzled into the storage");
        h_nvnTextureFinalize(&scratch);
    }
    CHECK(h_nvnTextureInitialize(tex, &g_tb), "  texture initialized");
}
static int reads_pattern(const tex_t *t) {
    uint8_t got[W * H * 4]; memset(got, 0xEE, sizeof got);
    NVNcopyRegion r = {0, 0, 0, W, H, 1};
    mtl_read_texels(t, 0, 0, &r, got, W * 4, sizeof got);
    return !memcmp(got, g_want, sizeof got);
}
static id resolve_off(const tex_t *t, int *in_storage) { *in_storage = 0; return tex_mtl_(t, in_storage); }

static void case_a(void) {
    printf("a: CPU-written, never resolved\n");
    NVNtexture tex = {0}; make(&tex, 0x10000, 1); tex_t *t = (tex_t *)&tex;
    mtl_tex_cpu_written(t);   // what the submit thread did between the reader's look and its resolve
    int st; id got = resolve_off(t, &st);
    CHECK(!got && st && !tex_get(t->serial), "  off the submit thread: in storage, nothing uploaded");
    CHECK(!tex_mtl(t), "  a present-thread resolve gets no texture rather than uploading");
    CHECK(reads_pattern(t), "  ReadTexels gives the storage");
    submit(t);
    __unsafe_unretained id have = tex_get(t->serial);
    CHECK([have isKindOfClass:[NvPkg class]], "  the submit thread uploads it");
    id<MTLTexture> up = ((NvPkg *)have)->tex;
    CHECK(tex_mtl(t) == up, "  a present-thread resolve then uses the upload as it is");
    got = resolve_off(t, &st);
    CHECK(!got && st && reads_pattern(t), "  a reader still takes the storage");
    h_nvnTextureFinalize(&tex);
}
static void case_b(void) {
    printf("b: GPU texture, then CPU-written\n");
    NVNtexture tex = {0}; make(&tex, 0x30000, 0); tex_t *t = (tex_t *)&tex;
    submit(t);   // zeros at first use: not the CPU's content, a GPU texture
    __unsafe_unretained id have = tex_get(t->serial);
    CHECK(have && ![have isKindOfClass:[NvPkg class]] && !tex_cpu_written(t), "  resolved as a GPU texture");
    dm_guest_write_prepare(t->mem, t->L.size);
    CHECK(!nvn_swizzle(&t->d, 0, 0, g_want, W * 4, t->mem), "  the CPU rewrites the storage");
    mtl_tex_cpu_written(t);   // as the poll marks a rewrite (mtl_tex_cpu_rewritten)
    int st; id got = resolve_off(t, &st);
    CHECK(!got && st, "  off the submit thread: in storage, not rebuilt");
    CHECK(![tex_get(t->serial) isKindOfClass:[NvPkg class]], "  the GPU texture is kept until the submit thread rebuilds it");
    CHECK(reads_pattern(t), "  ReadTexels gives the storage");
    submit(t);
    CHECK([tex_get(t->serial) isKindOfClass:[NvPkg class]], "  the submit thread rebuilds it as packaged");
    h_nvnTextureFinalize(&tex);
}
static void case_c(void) {
    printf("c: never resolved, never classified\n");
    NVNtexture tex = {0}; make(&tex, 0x50000, 1); tex_t *t = (tex_t *)&tex;
    CHECK(!tex_from_storage(t), "  not taken from its storage yet");
    CHECK(reads_pattern(t), "  ReadTexels off the submit thread gives the storage");
    CHECK(!tex_get(t->serial), "  and leaves it unresolved");
    submit(t);
    CHECK(tex_cpu_written(t) && [tex_get(t->serial) isKindOfClass:[NvPkg class]], "  its first use on the submit thread takes it from its storage");
    h_nvnTextureFinalize(&tex);
}

static void clear_rgba8(tex_t *t, float r, float g, float b, float a) {
    id<MTLTexture> mt = tex_mtl(t);
    tu_wrote(mt);
    MTL4RenderPassDescriptor *rp = [MTL4RenderPassDescriptor new];
    rp.colorAttachments[0].texture = mt;
    rp.colorAttachments[0].loadAction = MTLLoadActionClear;
    rp.colorAttachments[0].storeAction = MTLStoreActionStore;
    rp.colorAttachments[0].clearColor = MTLClearColorMake(r, g, b, a);
    enc_r_end(enc_r_begin(rp));
}
static void case_d_readback_fence(void) {
    printf("d: per-texture ReadTexels write-fence wait\n");
    uint8_t *gmem = mmap(NULL, LEN, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0); if (gmem == MAP_FAILED) abort();
    pool_t gpool = {0};
    pool_builder_t gpb = {.mem = gmem, .size = LEN, .flags = NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&gpool, (const NVNmemoryPoolBuilder *)&gpb), "  GPU-only pool initialized");

    NVNtextureBuilder tb; h_nvnTextureBuilderSetDefaults(&tb);
    h_nvnTextureBuilderSetWidth(&tb, 4); h_nvnTextureBuilderSetHeight(&tb, 4); h_nvnTextureBuilderSetFormat(&tb, NVN_FORMAT_RGBA8);
    h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_COMPRESSIBLE);
    NVNtexture ta = {0}, tbx = {0}, tc = {0};
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&gpool, 0x00000); CHECK(h_nvnTextureInitialize(&ta, &tb), "  plain RT A initialized");
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&gpool, 0x10000); CHECK(h_nvnTextureInitialize(&tbx, &tb), "  plain RT B initialized");
    h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_COMPRESSIBLE | NVN_TEXTURE_FLAGS_IMAGE);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&gpool, 0x20000); CHECK(h_nvnTextureInitialize(&tc, &tb), "  IMAGE RT C initialized");
    tex_t *a = (tex_t *)&ta, *b = (tex_t *)&tbx, *c = (tex_t *)&tc;

    // 1. Write A and C in submission F1 and wait for F1 to complete.
    mtl_sub_begin();
    clear_rgba8(a, 1.0f, 0.0f, 0.0f, 1.0f);
    clear_rgba8(c, 0.0f, 0.0f, 1.0f, 1.0f);
    uint64_t f1 = mtl_sub_commit();
    CHECK(mtl_wait(f1, 5000000000ull), "  submission F1 completes");
    id<MTLTexture> mtA = tex_mtl(a);
    uint64_t f_a = atomic_load_explicit(&g_tex_wfence[tex_wf_slot((__bridge const void *)mtA)], memory_order_acquire);
    CHECK(f_a == f1, "  A write fence recorded as F1");

    // 2. Calling tex_wf_note_id outside an active submission (!g_cb) must NOT store an uncommitted fence.
    tex_wf_note_id(mtA);
    CHECK(atomic_load_explicit(&g_tex_wfence[tex_wf_slot((__bridge const void *)mtA)], memory_order_acquire) == f1, "  out-of-submission note leaves A fence at F1");

    // 3. Begin submission F2 that writes B and notes a writable bindless image pool, WITHOUT committing yet.
    //    Reading A off the submit thread must NOT block on uncommitted F2 (nor on rw_img, since A is non-IMAGE, non-ShaderWrite, non-heap).
    mtl_sub_begin();
    clear_rgba8(b, 0.0f, 1.0f, 0.0f, 1.0f);
    tex_wf_note_rw_img();
    id<MTLTexture> mtB = tex_mtl(b);
    uint64_t f2_pending = atomic_load_explicit(&g_fence, memory_order_relaxed) + 1;
    CHECK(atomic_load_explicit(&g_tex_wfence[tex_wf_slot((__bridge const void *)mtB)], memory_order_acquire) == f2_pending, "  B write fence recorded as pending F2");
    CHECK(atomic_load_explicit(&g_tex_wfence_rw_img, memory_order_acquire) == f2_pending, "  rw_img fence recorded as pending F2");

    // Temporarily pose as a non-submit reader thread while F2 is still open/uncommitted.
    // Even if mtA lives in a single-texture recycled heap, it has no ShaderWrite/IMAGE/family/pair sharing,
    // so reading A must complete immediately without waiting for F2 or rw_img.
    uint8_t px[4 * 4 * 4]; NVNcopyRegion reg = {0, 0, 0, 4, 4, 1};
    as_reader();
    uint64_t blk0 = g_ws_blk[WS_READTEX];
    memset(px, 0, sizeof px);
    mtl_read_texels(a, 0, 0, &reg, px, 16, sizeof px);
    CHECK(g_ws_blk[WS_READTEX] == blk0, "  reading A does not block on unrelated in-flight F2 or rw_img");
    CHECK(px[0] == 255 && px[1] == 0 && px[2] == 0 && px[3] == 255, "  reading A returns exact F1 pixels");
    g_sub_thread = pthread_self();

    // 4. Commit F2 and read B and C off the submit thread: both wait for F2 and return exact pixels.
    uint64_t f2 = mtl_sub_commit();
    CHECK(f2 == f2_pending, "  F2 committed with expected fence");
    as_reader();
    memset(px, 0, sizeof px);
    mtl_read_texels(b, 0, 0, &reg, px, 16, sizeof px);
    CHECK(atomic_load_explicit(&g_done, memory_order_acquire) >= f2, "  reading B waited until GPU reached F2");
    CHECK(px[0] == 0 && px[1] == 255 && px[2] == 0 && px[3] == 255, "  reading B returns exact F2 pixels");
    memset(px, 0, sizeof px);
    mtl_read_texels(c, 0, 0, &reg, px, 16, sizeof px);
    CHECK(px[0] == 0 && px[1] == 0 && px[2] == 255 && px[3] == 255, "  reading IMAGE C returns exact pixels after F2");

    // 5. Heap-aliased textures share the heap's fence slot: writing one bumps the heap slot seen by the other.
    NVNtexture h1 = {0}, h2 = {0};
    h_nvnTextureBuilderSetFlags(&tb, NVN_TEXTURE_FLAGS_COMPRESSIBLE);
    h_nvnTextureBuilderSetStorage(&tb, (NVNmemoryPool *)&gpool, 0x30000);
    h_nvnTextureBuilderSetWidth(&tb, 16); h_nvnTextureBuilderSetHeight(&tb, 16); CHECK(h_nvnTextureInitialize(&h1, &tb), "  family tex 1 initialized");
    h_nvnTextureBuilderSetWidth(&tb, 8);  h_nvnTextureBuilderSetHeight(&tb, 8);  CHECK(h_nvnTextureInitialize(&h2, &tb), "  family tex 2 initialized");
    mtl_sub_begin();
    id<MTLTexture> mh1 = tex_mtl((tex_t *)&h1), mh2 = tex_mtl((tex_t *)&h2);
    tu_wrote(mh1);
    uint64_t f3 = mtl_sub_commit();
    CHECK(mtl_wait(f3, 5000000000ull), "  F3 completes");
    if (mh1.heap && mh1.heap == mh2.heap) {
        uint64_t fh = atomic_load_explicit(&g_tex_wfence[tex_wf_slot((__bridge const void *)mh2.heap)], memory_order_acquire);
        CHECK(fh == f3, "  heap-aliased texture inherits partner write fence via heap slot");
    } else {
        CHECK(1, "  heap-aliased check skipped (no shared heap)");
    }
    as_reader();

    h_nvnTextureFinalize(&h2); h_nvnTextureFinalize(&h1);
    h_nvnTextureFinalize(&tc); h_nvnTextureFinalize(&tbx); h_nvnTextureFinalize(&ta);
    h_nvnMemoryPoolFinalize((NVNmemoryPool *)&gpool);
    munmap(gmem, LEN);
}

int main(void) { @autoreleasepool {
    mtl_init();
    for (int i = 0; i < W * H * 4; i++) g_want[i] = (uint8_t)(i * 7 + 3);
    g_mem = mmap(NULL, LEN, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0); if (g_mem == MAP_FAILED) abort();
    pool_builder_t pb = {.mem = g_mem, .size = LEN, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED};
    CHECK(h_nvnMemoryPoolInitialize((NVNmemoryPool *)&g_pool, (const NVNmemoryPoolBuilder *)&pb), "pool initialized");
    h_nvnTextureBuilderSetDefaults(&g_tb); h_nvnTextureBuilderSetWidth(&g_tb, W); h_nvnTextureBuilderSetHeight(&g_tb, H); h_nvnTextureBuilderSetFormat(&g_tb, NVN_FORMAT_RGBA8);
    g_park = dispatch_semaphore_create(0); pthread_create(&g_helper, NULL, helper_main, NULL);
    as_reader();
    case_a(); case_b(); case_c(); case_d_readback_fence();
    dispatch_semaphore_signal(g_park); pthread_join(g_helper, NULL);
    printf("t_read_owner: %d checks, %d failed\n", checks, failed); return failed != 0;
} }
