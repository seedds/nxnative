// Present ticket texture lifetime across swapchain transitions (issue #1324):
// 1. Preserved lifetime: a splash swapchain texture is rendered, presented via nvnQueuePresentTexture, and immediately
//    destroyed (nvnWindowFinalize, nvnTextureFinalize, nvnMemoryPoolFinalize, and the guest NVNmemoryPool struct unmapped)
//    both while NQ_PRESENT is still queued in nq_worker and while the present sits in g_pq waiting for the display link.
//    Verifies that the presented drawable receives the real rendered pixels (never uninitialized memory), that the
//    MTLTexture stays pinned and resident while the present command buffer is held on the GPU (DM_PRESENT_SNAP=0),
//    and that it retires cleanly with zero leaks after GPU completion.
// 2. Missing retired serial rejection: an unmaterialized texture is finalized (with its pool either unmapped or still live)
//    before presentation. Verifies that no MTLTexture is fabricated off the submit thread, the stale ticket drops cleanly,
//    and a subsequent game swapchain presents its own rendered pixels without error.
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#define g_ft g_ft_hle
#include "../nvn/hle_nvn.c"
#undef g_ft
#include <sys/mman.h>

#define P(name) ((NVNT_##name)nvn_lookup(#name))

@interface FakeLinkUpdate : NSObject
@property id<CAMetalDrawable> drawable;
@property CFTimeInterval targetPresentationTimestamp;
@property CFTimeInterval targetTimestamp;
@end
@implementation FakeLinkUpdate
@end

static CAMetalLayer *g_test_layer;
void *front_metal_layer(void) { return (__bridge void *)g_test_layer; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(name, ok) do { int pass = !!(ok); checks++; failed += !pass; printf("%s: %s\n", name, pass ? "PASS" : "FAIL"); } while (0)
static void require(int ok, const char *name) { CHECK(name, ok); if (!ok) exit(2); }

enum { W = 8, H = 8, POOL_BYTES = 1 << 20, TEX0_OFF = 0x80000, TEX1_OFF = 0x90000 };

static NVNdevice g_device_nvn;
static NVNqueue g_queue_nvn;
static NVNmemoryPool g_cmd_pool;
static NVNcommandBuffer g_cmd;
static NVNtexture g_scratch_tex;
static uint8_t *g_cmd_mem;
static NSMutableArray *g_layers;
static NvMetalDisplayLinkDelegate *g_delegate;

static CAMetalLayer *offscreen_layer(void) {
    CAMetalLayer *l = [CAMetalLayer layer];
    l.device = g_dev;
    l.pixelFormat = MTLPixelFormatBGRA8Unorm;
    l.framebufferOnly = NO;
    l.drawableSize = CGSizeMake(W, H);
    return l;
}
static id<CAMetalDrawable> next_drawable(void) {
    CAMetalLayer *l = offscreen_layer();
    [g_layers addObject:l];
    return [l nextDrawable];
}
static id<CAMetalDrawable> tick(void) {
    id<CAMetalDrawable> dr = next_drawable();
    FakeLinkUpdate *u = [FakeLinkUpdate new];
    u.drawable = dr;
    u.targetPresentationTimestamp = CACurrentMediaTime() + 0.016;
    u.targetTimestamp = CACurrentMediaTime() + 0.008;
    [g_delegate metalDisplayLink:(CAMetalDisplayLink *)(id)u needsUpdate:(CAMetalDisplayLinkUpdate *)u];
    return dr;
}
static int presents_done(void) {
    pthread_mutex_lock(&g_pq_mu);
    struct timespec ts; clock_gettime(CLOCK_REALTIME, &ts); ts.tv_sec += 5;
    while (g_pq_inflight && pthread_cond_timedwait(&g_pq_cv, &g_pq_mu, &ts) != ETIMEDOUT) {}
    int left = g_pq_inflight;
    pthread_mutex_unlock(&g_pq_mu);
    return left == 0;
}
static void queue_encoded(void) {
    NVNsync s;
    P(nvnSyncInitialize)(&s, &g_device_nvn);
    P(nvnQueueFenceSync)(&g_queue_nvn, &s, NVN_SYNC_CONDITION_ALL_GPU_COMMANDS_COMPLETE, 0);
    NVNsyncWaitResult r = P(nvnSyncWait)(&s, 5000000000ull);
    require(r == NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED || r == NVN_SYNC_WAIT_RESULT_CONDITION_SATISFIED, "queue fence completed");
    P(nvnSyncFinalize)(&s);
}
static void clear_texture(NVNtexture *tex, float r, float g, float b);
static void wait_done_fence(uint64_t f) {
    uint64_t t0 = now_ns();
    while (mtl_completed_fence() < f && now_ns() - t0 < 5000000000ull) usleep(1000);
}
static void submit_and_drain(void) {
    clear_texture(&g_scratch_tex, 0.0f, 0.0f, 0.0f);
    queue_encoded();
    wait_done_fence(mtl_last_fence());
    defer_drain_wait();
    res_commit();
}
static int owner_clean(const char *where) {
    char why[256] = "";
    os_unfair_lock_lock(&g_smu);
    int ok = own_check_locked(why, sizeof why);
    os_unfair_lock_unlock(&g_smu);
    if (!ok) printf("own_check_locked (%s): %s\n", where, why);
    return ok;
}
static int is_resident(id<MTLTexture> t) {
    if (!t) return 0;
    os_unfair_lock_lock(&g_res_mu);
    int in = [g_res_objects containsObject:t];
    os_unfair_lock_unlock(&g_res_mu);
    return in;
}
static int is_pinned(id<MTLTexture> t) {
    if (!t) return 0;
    os_unfair_lock_lock(&g_smu);
    int pin = tex_object_pinned(t);
    os_unfair_lock_unlock(&g_smu);
    return pin;
}
static int bad_bgra_pixels(id<MTLTexture> t, uint8_t r, uint8_t g, uint8_t b) {
    id<MTLBuffer> out = [g_dev newBufferWithLength:W * H * 4 options:MTLResourceStorageModeShared];
    if (!out) return W * H;
    id<MTLCommandBuffer> cb = [g_q commandBuffer];
    id<MTLBlitCommandEncoder> bl = [cb blitCommandEncoder];
    [bl copyFromTexture:t sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(W, H, 1)
        toBuffer:out destinationOffset:0 destinationBytesPerRow:W * 4 destinationBytesPerImage:W * H * 4];
    [bl endEncoding];
    [cb commit];
    [cb waitUntilCompleted];
    const uint8_t *p = out.contents;
    int bad = 0;
    for (int i = 0; i < W * H; i++) {
        // BGRA8Unorm drawable: [0]=B, [1]=G, [2]=R, [3]=A
        int db = abs((int)p[4 * i + 0] - (int)b);
        int dg = abs((int)p[4 * i + 1] - (int)g);
        int dr = abs((int)p[4 * i + 2] - (int)r);
        bad += db > 2 || dg > 2 || dr > 2;
    }
    if (bad) printf("pixel[0] BGRA=(%u,%u,%u,%u), want RGB=(%u,%u,%u)\n", p[0], p[1], p[2], p[3], r, g, b);
    return bad;
}

typedef struct {
    NVNmemoryPool *pool;
    size_t pool_pg;
    uint8_t *mem;
    NVNtexture tex[2];
    NVNwindow win;
} swapchain_t;

static void swapchain_init(swapchain_t *sc) {
    memset(sc, 0, sizeof *sc);
    sc->pool_pg = (size_t)getpagesize();
    sc->pool = mmap(NULL, sc->pool_pg, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    require(sc->pool != MAP_FAILED, "mapped page allocated for NVNmemoryPool");
    require(!posix_memalign((void **)&sc->mem, sc->pool_pg, POOL_BYTES), "swapchain pool storage allocated");
    memset(sc->mem, 0, POOL_BYTES);
    NVNmemoryPoolBuilder pb = {0};
    P(nvnMemoryPoolBuilderSetDefaults)(&pb);
    P(nvnMemoryPoolBuilderSetDevice)(&pb, &g_device_nvn);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, sc->mem, POOL_BYTES);
    P(nvnMemoryPoolBuilderSetFlags)(&pb, NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    require(P(nvnMemoryPoolInitialize)(sc->pool, &pb), "swapchain pool initialized");
    const ptrdiff_t offs[2] = {TEX0_OFF, TEX1_OFF};
    for (int i = 0; i < 2; i++) {
        NVNtextureBuilder tb = {0};
        P(nvnTextureBuilderSetDefaults)(&tb);
        P(nvnTextureBuilderSetDevice)(&tb, &g_device_nvn);
        P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_2D);
        P(nvnTextureBuilderSetSize2D)(&tb, W, H);
        P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_RGBA8);
        P(nvnTextureBuilderSetFlags)(&tb, NVN_TEXTURE_FLAGS_DISPLAY | NVN_TEXTURE_FLAGS_COMPRESSIBLE);
        P(nvnTextureBuilderSetStorage)(&tb, sc->pool, offs[i]);
        require(P(nvnTextureInitialize)(&sc->tex[i], &tb), "swapchain texture initialized");
    }
    NVNtexture *ptrs[2] = {&sc->tex[0], &sc->tex[1]};
    NVNwindowBuilder wb = {0};
    P(nvnWindowBuilderSetDefaults)(&wb);
    P(nvnWindowBuilderSetDevice)(&wb, &g_device_nvn);
    P(nvnWindowBuilderSetTextures)(&wb, 2, ptrs);
    require(P(nvnWindowInitialize)(&sc->win, &wb), "swapchain window initialized");
}

static void swapchain_destroy_and_unmap(swapchain_t *sc) {
    P(nvnWindowFinalize)(&sc->win);
    P(nvnTextureFinalize)(&sc->tex[0]);
    P(nvnTextureFinalize)(&sc->tex[1]);
    P(nvnMemoryPoolFinalize)(sc->pool);
    // Unmap the NVNmemoryPool struct page so any stale t->pool dereference during replay or presentation faults immediately.
    require(munmap(sc->pool, sc->pool_pg) == 0, "finalized NVNmemoryPool page unmapped");
    sc->pool = NULL;
    free(sc->mem);
    sc->mem = NULL;
}

static void clear_texture(NVNtexture *tex, float r, float g, float b) {
    const NVNtexture *colors[1] = {tex};
    const float color[4] = {r, g, b, 1.0f};
    P(nvnCommandBufferBeginRecording)(&g_cmd);
    P(nvnCommandBufferSetRenderTargets)(&g_cmd, 1, colors, NULL, NULL, NULL);
    P(nvnCommandBufferSetScissor)(&g_cmd, 0, 0, W, H);
    P(nvnCommandBufferClearColor)(&g_cmd, 0, color, 15);
    // Unbind the target so the queue's RT pin does not mask present-ticket pinning/retirement checks.
    P(nvnCommandBufferSetRenderTargets)(&g_cmd, 0, NULL, NULL, NULL, NULL);
    NVNcommandHandle h = P(nvnCommandBufferEndRecording)(&g_cmd);
    P(nvnQueueSubmitCommands)(&g_queue_nvn, 1, &h);
}

static void run_preserved_case(const char *label, int teardown_before_enqueue, uint8_t r, uint8_t g, uint8_t b) {
    printf("CASE %s\n", label);
    swapchain_t sc;
    swapchain_init(&sc);
    clear_texture(&sc.tex[0], r / 255.0f, g / 255.0f, b / 255.0f);
    queue_encoded();

    uint64_t ser = ((const tex_t *)&sc.tex[0])->serial;
    __weak id<MTLTexture> weak_mt = nil;
    id<MTLTexture> strong_mt = nil;
    @autoreleasepool {
        id<MTLTexture> mt = tex_get(ser);
        require(mt != nil, "splash texture materialized before present");
        weak_mt = mt;
        strong_mt = mt;
    }
    CHECK("splash texture is not pinned before present", !is_pinned(strong_mt));

    int idx = -1;
    require(P(nvnWindowAcquireTexture)(&sc.win, NULL, &idx) == NVN_WINDOW_ACQUIRE_TEXTURE_RESULT_SUCCESS && idx == 0, "acquired splash texture 0");
    if (teardown_before_enqueue) nvn_queue_test_hold(1);
    P(nvnQueuePresentTexture)(&g_queue_nvn, &sc.win, 0);
    if (!teardown_before_enqueue) queue_encoded();

    // Immediately destroy the splash swapchain and unmap its pool while the present is still queued.
    swapchain_destroy_and_unmap(&sc);

    if (teardown_before_enqueue) {
        nvn_queue_test_hold(0);
        queue_encoded();
    }

    // Hold the GPU present so we can verify that the finalized texture stays pinned and resident for the full GPU execution.
    id<MTLSharedEvent> hold = [g_dev newSharedEvent];
    mtl_present_test_hold(hold, 1);
    id<CAMetalDrawable> dr = tick();

    if (!mtl_snap_on()) {
        // Drain deferrals (and submit a real GPU pass when g_pq4 is separate from g_q4) while the present command buffer is held on the GPU.
        if (g_pq4 && sw_on(g_present_queue_mode)) submit_and_drain();
        else { defer_drain(); res_commit(); }
        CHECK("finalized splash texture stays pinned while present is in flight on GPU", is_pinned(strong_mt));
        CHECK("finalized splash texture stays resident while present is in flight on GPU", is_resident(strong_mt));
    }

    mtl_present_test_hold(nil, 0);
    hold.signaledValue = 1;
    CHECK("held splash present completed", presents_done());
    CHECK("presented drawable shows the real splash pixels (not uninitialized/magenta)", bad_bgra_pixels(dr.texture, r, g, b) == 0);
    CHECK("splash texture unpinned once present completed", !is_pinned(strong_mt));

    // Advance one real NVN submission so deferred retirement removes the finalized texture from the residency set.
    submit_and_drain();
    CHECK("finalized splash texture left residency set after GPU completion", !is_resident(strong_mt));
    strong_mt = nil;
    CHECK("no GPU commit errors after splash transition", !mtl_last_commit_error());
    CHECK("owner tables consistent after splash transition", owner_clean(label));
    (void)weak_mt;
}

static void run_missing_retired_cases(void) {
    puts("CASE unmaterialized splash texture finalized before queue replay");
    swapchain_t sc;
    swapchain_init(&sc);
    uint64_t dead_ser = ((const tex_t *)&sc.tex[0])->serial;
    CHECK("unmaterialized splash texture has no host texture initially", tex_get(dead_ser) == nil);

    pthread_mutex_lock(&g_pq_mu); uint64_t pq_before = g_pq_in; pthread_mutex_unlock(&g_pq_mu);
    nvn_queue_test_hold(1);
    P(nvnQueuePresentTexture)(&g_queue_nvn, &sc.win, 0);
    swapchain_destroy_and_unmap(&sc);
    nvn_queue_test_hold(0);
    queue_encoded();
    pthread_mutex_lock(&g_pq_mu); uint64_t pq_after = g_pq_in; pthread_mutex_unlock(&g_pq_mu);

    CHECK("unmaterialized retired present was dropped instead of enqueued", pq_after == pq_before);
    CHECK("no MTLTexture fabricated for unmaterialized retired serial", tex_get(dead_ser) == nil);
    CHECK("owner tables consistent after unmaterialized queue drop", owner_clean("unmaterialized queue"));

    puts("CASE direct present_enqueue on finalized serial with live pool (reporter A/B shape)");
    NVNmemoryPool live_pool;
    uint8_t *live_mem = NULL;
    require(!posix_memalign((void **)&live_mem, (size_t)getpagesize(), POOL_BYTES), "live pool storage allocated");
    memset(live_mem, 0, POOL_BYTES);
    NVNmemoryPoolBuilder pb = {0};
    P(nvnMemoryPoolBuilderSetDefaults)(&pb);
    P(nvnMemoryPoolBuilderSetDevice)(&pb, &g_device_nvn);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, live_mem, POOL_BYTES);
    P(nvnMemoryPoolBuilderSetFlags)(&pb, NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    require(P(nvnMemoryPoolInitialize)(&live_pool, &pb), "live pool initialized");

    NVNtexture live_tex;
    NVNtextureBuilder tb = {0};
    P(nvnTextureBuilderSetDefaults)(&tb);
    P(nvnTextureBuilderSetDevice)(&tb, &g_device_nvn);
    P(nvnTextureBuilderSetTarget)(&tb, NVN_TEXTURE_TARGET_2D);
    P(nvnTextureBuilderSetSize2D)(&tb, W, H);
    P(nvnTextureBuilderSetFormat)(&tb, NVN_FORMAT_RGBA8);
    P(nvnTextureBuilderSetFlags)(&tb, NVN_TEXTURE_FLAGS_DISPLAY | NVN_TEXTURE_FLAGS_COMPRESSIBLE);
    P(nvnTextureBuilderSetStorage)(&tb, &live_pool, TEX0_OFF);
    require(P(nvnTextureInitialize)(&live_tex, &tb), "unmaterialized texture initialized on live pool");

    // Snapshot the descriptor before finalizing, then finalize without ever drawing or uploading.
    tex_t retired_copy = *(const tex_t *)&live_tex;
    P(nvnTextureFinalize)(&live_tex);
    pthread_mutex_lock(&g_pq_mu); pq_before = g_pq_in; pthread_mutex_unlock(&g_pq_mu);
    uint64_t tk = present_enqueue(&retired_copy, 1. / 60, NULL, 0, 0, NULL);
    pthread_mutex_lock(&g_pq_mu); pq_after = g_pq_in; pthread_mutex_unlock(&g_pq_mu);
    CHECK("direct present_enqueue rejects missing retired serial even with live pool", tk == 0 && pq_after == pq_before);
    CHECK("no MTLTexture allocated off submit thread for missing retired serial", tex_get(retired_copy.serial) == nil);
    P(nvnMemoryPoolFinalize)(&live_pool);
    free(live_mem);
    CHECK("owner tables consistent after direct retired rejection", owner_clean("direct retired"));
}

static void run_followup_game_swapchain(void) {
    puts("CASE new game swapchain presents cleanly after splash teardown");
    swapchain_t game;
    swapchain_init(&game);
    clear_texture(&game.tex[0], 210 / 255.0f, 160 / 255.0f, 40 / 255.0f);
    int idx = -1;
    require(P(nvnWindowAcquireTexture)(&game.win, NULL, &idx) == NVN_WINDOW_ACQUIRE_TEXTURE_RESULT_SUCCESS && idx == 0, "acquired game swapchain texture 0");
    P(nvnQueuePresentTexture)(&g_queue_nvn, &game.win, 0);
    queue_encoded();
    id<CAMetalDrawable> dr = tick();
    CHECK("new game swapchain present completed", presents_done());
    CHECK("new game swapchain drawable shows exact game pixels", bad_bgra_pixels(dr.texture, 210, 160, 40) == 0);
    swapchain_destroy_and_unmap(&game);
    submit_and_drain();
    CHECK("no GPU commit errors after game swapchain", !mtl_last_commit_error());
    CHECK("owner tables consistent at end", owner_clean("final"));
}

int main(void) { @autoreleasepool {
    alarm(30);
    setvbuf(stdout, NULL, _IONBF, 0);
    setenv("DM_PRESENT_HZ", "0", 1);
    mtl_init();
    printf("t_present_lifetime: snap=%d pq=%d enc=%d\n", mtl_snap_on(), g_pq4 != nil, rec_on());

    NVNdeviceBuilder db = {0}; P(nvnDeviceBuilderSetDefaults)(&db);
    require(P(nvnDeviceInitialize)(&g_device_nvn, &db), "device initialized");
    NVNqueueBuilder qb = {0}; P(nvnQueueBuilderSetDefaults)(&qb); P(nvnQueueBuilderSetDevice)(&qb, &g_device_nvn);
    require(P(nvnQueueInitialize)(&g_queue_nvn, &qb), "queue initialized");
    require(!posix_memalign((void **)&g_cmd_mem, (size_t)getpagesize(), POOL_BYTES), "command pool storage allocated");
    memset(g_cmd_mem, 0, POOL_BYTES);
    NVNmemoryPoolBuilder pb = {0}; P(nvnMemoryPoolBuilderSetDefaults)(&pb); P(nvnMemoryPoolBuilderSetDevice)(&pb, &g_device_nvn);
    P(nvnMemoryPoolBuilderSetStorage)(&pb, g_cmd_mem, POOL_BYTES);
    P(nvnMemoryPoolBuilderSetFlags)(&pb, NVN_MEMORY_POOL_FLAGS_CPU_UNCACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED);
    require(P(nvnMemoryPoolInitialize)(&g_cmd_pool, &pb), "command pool initialized");
    require(P(nvnCommandBufferInitialize)(&g_cmd, &g_device_nvn), "command buffer initialized");
    P(nvnCommandBufferAddCommandMemory)(&g_cmd, &g_cmd_pool, 0, 64 << 10);
    NVNtextureBuilder sb = {0}; P(nvnTextureBuilderSetDefaults)(&sb); P(nvnTextureBuilderSetDevice)(&sb, &g_device_nvn);
    P(nvnTextureBuilderSetTarget)(&sb, NVN_TEXTURE_TARGET_2D); P(nvnTextureBuilderSetSize2D)(&sb, W, H);
    P(nvnTextureBuilderSetFormat)(&sb, NVN_FORMAT_RGBA8); P(nvnTextureBuilderSetFlags)(&sb, NVN_TEXTURE_FLAGS_COMPRESSIBLE);
    P(nvnTextureBuilderSetStorage)(&sb, &g_cmd_pool, TEX0_OFF);
    require(P(nvnTextureInitialize)(&g_scratch_tex, &sb), "scratch texture initialized");

    // Prime the submit thread before attaching the offscreen presentation layer.
    submit_and_drain();

    g_test_layer = offscreen_layer();
    g_layers = [NSMutableArray new];
    mtl_present_layer(W, H);
    g_dm_present_link = 1; g_link_started = 1; g_link_owns_layer = 1;
    g_delegate = [NvMetalDisplayLinkDelegate new];

    run_preserved_case("teardown before nq_worker replays NQ_PRESENT", 1, 40, 200, 90);
    run_preserved_case("teardown while queued in g_pq before display-link tick", 0, 30, 120, 220);
    run_missing_retired_cases();
    run_followup_game_swapchain();

    P(nvnQueueFinish)(&g_queue_nvn);
    P(nvnTextureFinalize)(&g_scratch_tex);
    P(nvnCommandBufferFinalize)(&g_cmd);
    P(nvnMemoryPoolFinalize)(&g_cmd_pool);
    P(nvnQueueFinalize)(&g_queue_nvn);
    P(nvnDeviceFinalize)(&g_device_nvn);
    free(g_cmd_mem);

    printf("t_present_lifetime (snap=%d pq=%d enc=%d): %d checks, %d failed\n", mtl_snap_on(), g_pq4 != nil, rec_on(), checks, failed);
    return failed != 0;
} }
