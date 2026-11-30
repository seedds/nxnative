// MetalFX frame generation for a 60 fps game on a 120 Hz display link. The only supported cadence is one generated
// picture followed by its real picture on the two 120 Hz ticks of each 60 Hz source interval. 30 fps is never eligible.
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#define g_ft g_ft_hle
#include "../nvn/hle_nvn.c"
#undef g_ft

static CAMetalLayer *g_test_layer;
static CAMetalDisplayLink *g_test_link;
void *front_metal_layer(void) { return (__bridge void *)g_test_layer; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(name, ok) do { int pass = !!(ok); checks++; failed += !pass; printf("%s: %s\n", name, pass ? "PASS" : "FAIL"); } while (0)

enum { W = 256, H = 128, SQ = 32, Y0 = 48, STILL = 200 };
static int square_x(int i) { return 20 + 16 * (i % 8); }

static void bright(id<MTLTexture> texture, int *lo, int *hi, int *still) {
    id<MTLBuffer> out = [g_dev newBufferWithLength:W * 4 options:MTLResourceStorageModeShared];
    assert(out);
    id<MTLCommandBuffer> cb = [g_q commandBuffer]; id<MTLBlitCommandEncoder> blit = [cb blitCommandEncoder];
    [blit copyFromTexture:texture sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, Y0 + SQ / 2, 0)
              sourceSize:MTLSizeMake(W, 1, 1) toBuffer:out destinationOffset:0 destinationBytesPerRow:W * 4 destinationBytesPerImage:W * 4];
    [blit endEncoding]; [cb commit]; [cb waitUntilCompleted];
    const uint8_t *p = out.contents; *lo = *hi = -1; *still = 1;
    for (int x = 0; x < W; x++) {
        int on = p[4 * x + 1] > 128;
        if (x < 180 && on) { if (*lo < 0) *lo = x; *hi = x; }
        if (x >= STILL + 1 && x < STILL + SQ - 1 && !on) *still = 0;
        if ((x == STILL - 2 || x == STILL + SQ + 1) && on) *still = 0;
    }
}

static tex_t frame_dims(int i, int width, int height) {
    static uint32_t px[W * H];
    for (int y = 0; y < height; y++) for (int x = 0; x < width; x++) {
        int in = y >= Y0 && y < Y0 + SQ && ((x >= square_x(i) && x < square_x(i) + SQ) || (x >= STILL && x < STILL + SQ));
        px[y * width + x] = in ? 0xffffffff : 0xff303030;
    }
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:width height:height mipmapped:NO];
    d.storageMode = MTLStorageModeShared; d.usage = MTLTextureUsageShaderRead;
    id<MTLTexture> mt = [g_dev newTextureWithDescriptor:d];
    [mt replaceRegion:MTLRegionMake2D(0, 0, width, height) mipmapLevel:0 withBytes:px bytesPerRow:width * 4];
    tex_t t = {.magic=MAGIC('T','E','X',0), .serial=91001+(uint64_t)i};
    t.d.width = width; t.d.height = height; t.d.depth = t.d.levels = t.d.samples = 1;
    t.d.target = NVN_TEXTURE_TARGET_2D; t.d.format = NVN_FORMAT_RGBA8;
    serial_put(t.serial, mt); res_add(mt); res_commit(); return t;
}
static tex_t frame(int i) { return frame_dims(i, W, H); }

static id<MTLTexture> color_texture(NSUInteger width, NSUInteger height) {
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm
                                                                                width:width height:height mipmapped:NO];
    d.storageMode = MTLStorageModePrivate;
    d.usage = MTLTextureUsageShaderRead;
    return [g_dev newTextureWithDescriptor:d];
}

static void copied(void) { snap_commit_wait(g_snap_v); [g_snap_ev waitUntilSignaledValue:g_snap_v timeoutMS:2000]; }
static int last_slot(void) { return (int)((g_snap_next + (uint64_t)g_snap_n - 1) % (uint64_t)g_snap_n); }

@interface TUpdate : NSObject
@property (nonatomic, strong) id<CAMetalDrawable> drawable;
@property (nonatomic) CFTimeInterval targetPresentationTimestamp;
@property (nonatomic) CFTimeInterval targetTimestamp;
@end
@implementation TUpdate
@end

static double g_t = 100;
static uint64_t tick(void) {
    atomic_store(&g_rescue_mode, 0); atomic_store(&g_covered, 0); g_stall_t0 = 0; g_dm_present_link = 2;
    TUpdate *u = [TUpdate new];
    u.drawable = [g_test_layer nextDrawable];
    u.targetPresentationTimestamp = g_t;
    u.targetTimestamp = g_t + 1.0 / 120.0;
    g_t += 1.0 / 120.0;
    uint64_t before = g_present_n; g_present_ser = 0;
    [[NvMetalDisplayLinkDelegate new] metalDisplayLink:g_test_link needsUpdate:(CAMetalDisplayLinkUpdate *)u];
    return g_present_n != before ? g_present_ser : 0;
}

static void enqueue(int i, double period) {
    tex_t t = frame(i);
    __atomic_store_n(&g_link_tick_ns, now_ns(), __ATOMIC_RELAXED);   // manual callbacks: do not let shader compilation look like a silent system link
    present_enqueue(&t, period, NULL, 0, 0, NULL);
    __atomic_store_n(&g_link_tick_ns, now_ns(), __ATOMIC_RELAXED);
    copied();
}

static void enqueue_dims(int i, int width, int height, double period) {
    tex_t t = frame_dims(i, width, height);
    __atomic_store_n(&g_link_tick_ns, now_ns(), __ATOMIC_RELAXED);
    present_enqueue(&t, period, NULL, 0, 0, NULL);
    __atomic_store_n(&g_link_tick_ns, now_ns(), __ATOMIC_RELAXED);
    copied();
}

static void rewarm(int base) {
    for (int i = 0; i < 5; i++) {
        enqueue(base + i, 1.0 / 60.0);
        tick(); tick(); tick();
        present_drain_inflight();
    }
}

int main(int argc, char **argv) { @autoreleasepool {
    alarm(60); assert(!setvbuf(stdout, NULL, _IONBF, 0));
    int off = argc > 1 && !strcmp(argv[1], "off");
    setenv("DM_FRAMEGEN", off ? "0" : "1", 1);
    setenv("DM_FPS_TARGET", "60", 1);
    setenv("DM_PRESENT_SNAP", "1", 1);
    setenv("DM_PRESENT_LINK", "2", 1);
    setenv("DM_PRESENT_HZ", "120", 1);
    setenv("DM_TEST_MANUAL_LINK", "1", 1);
    mtl_init();
    g_test_layer = [CAMetalLayer layer]; g_test_layer.device = g_dev;
    g_test_link = (CAMetalDisplayLink *)[NSObject new];
    g_test_layer.drawableSize = CGSizeMake(W, H); g_test_layer.pixelFormat = MTLPixelFormatBGRA8Unorm;
    mtl_present_screen(W, H); mtl_present_layer(W, H);
    // This test calls the display-link delegate itself. Mark the link as owned without creating a CAMetalDisplayLink object.
    g_link_started = 1; g_dm_present_link = 2;
    pthread_mutex_lock(&g_pq_mu); g_link_owns_layer = 1; pthread_mutex_unlock(&g_pq_mu);

    if (off) {
        enqueue(0, 1.0 / 60.0);
        int k = last_slot();
        CHECK("frame generation off does not initialize image motion", g_fgmv_ok == -1);
        CHECK("frame generation off creates no interpolator", g_fg_fi == nil);
        CHECK("frame generation off creates no generated picture", !g_snap[k].gen_ok && g_snap[k].gen == nil);
        present_drop_for_suspend(); mtl_drain();
        printf("frame generation off: %d checks, %d failed\n", checks, failed);
        return failed != 0;
    }

    CHECK("60 to 120 frame generation enabled", fg_on());
    CHECK("snapshots use at least three slots", mtl_snap_on() && g_snap_n >= 3);
    CHECK("30 fps is never eligible", !fg_period_eligible(1.0 / 30.0, 1.0 / 120.0));
    CHECK("60 Hz output is never eligible", !fg_period_eligible(1.0 / 60.0, 1.0 / 60.0));
    CHECK("60 fps on 120 Hz is eligible", fg_period_eligible(1.0 / 60.0, 1.0 / 120.0));

    int ready[6] = {0};
    for (int i = 0; i < 6; i++) {
        enqueue(i, 1.0 / 60.0);
        int k = last_slot(); ready[i] = g_snap[k].gen_ok;
        tick(); tick();
    }
    CHECK("history warms before generated frames", !ready[0] && !ready[1] && !ready[2] && ready[3] && ready[4] && ready[5]);
    mtl_finish_gpu(); usleep(10000);
    CHECK("frame generation records its own GPU time", atomic_load(&g_fg_gpu_samples) > 0);
    { int lo, hi, still, want = (square_x(4) + square_x(5)) / 2; bright(g_snap[last_slot()].gen, &lo, &hi, &still);
      printf("generated square %d..%d, expected near %d..%d\n", lo, hi, want, want + SQ - 1);
      CHECK("motion places the generated square halfway", abs(lo - want) <= 3 && abs(hi - (want + SQ - 1)) <= 3);
      CHECK("the still HUD square stays whole", still); }

    int ordered = 1;
    for (int i = 6; i < 12; i++) {
        enqueue(i, 1.0 / 60.0);
        int k = last_slot(); uint64_t generated = g_snap[k].gen_serial, real = g_snap[k].serial;
        uint64_t first = tick(), second = tick();
        ordered &= generated && first == generated && second == real;
    }
    CHECK("every source frame is shown generated then real", ordered);

    uint64_t merge_real[3];
    for (int i = 0; i < 3; i++) { enqueue(20 + i, 1.0 / 60.0); merge_real[i] = g_snap[last_slot()].serial; }
    CHECK("a merged queue discards interpolation with undisplayed history", tick() == merge_real[1]);
    tick(); tick(); tick();   // held tick, then newest source generated and real
    present_drain_inflight();

    enqueue(13, 1.0 / 60.0);
    uint64_t canceled_ticket = g_pq_in;
    CHECK("a generated tick owes its matching real frame", tick() && g_fg_owed);
    g_rescue_mode = 2; g_rescue_back_at = UINT64_MAX;
    link_sync();
    CHECK("display-link rescue cancels an owed real frame", !g_fg_owed);
    present_drain_inflight();
    CHECK("a canceled owed frame completes after generated GPU work", mtl_present_wait_timeout(canceled_ticket, 1000000000ull));
    g_rescue_mode = 0;
    rewarm(100);

    enqueue(14, 1.0 / 60.0);
    int dropped_slot = last_slot(); id<MTLTexture> dropped_real = g_snap[dropped_slot].tex;
    CHECK("the failed-present fixture has a generated picture", g_snap[dropped_slot].gen_ok);
    CHECK("a generated present holds its matching real snapshot", tex_object_pinned(dropped_real));
    CAMetalLayer *saved_layer = g_test_layer; g_test_layer = nil;
    tick();
    g_test_layer = saved_layer;
    CHECK("a failed generated present releases its real snapshot", !g_fg_owed && !tex_object_pinned(dropped_real));
    rewarm(110);

    enqueue(15, 1.0 / 60.0);
    uint64_t paired_ticket = g_pq_in;
    tick(); present_drain_inflight();
    CHECK("the generated half does not complete the source ticket", g_pq_done < paired_ticket && !mtl_present_wait_timeout(paired_ticket, 1000000));
    tick();
    CHECK("the matching real frame completes the source ticket", mtl_present_wait_timeout(paired_ticket, 1000000000ull));

    enqueue(16, 1.0 / 60.0); tick();
    CHECK("the suspend fixture has an owed real frame", g_fg_owed);
    mtl_present_test_stall(100000000ull);
    TUpdate *suspend_update = [TUpdate new];
    suspend_update.drawable = [g_test_layer nextDrawable];
    suspend_update.targetPresentationTimestamp = g_t;
    suspend_update.targetTimestamp = g_t + 1.0 / 120.0;
    g_t += 1.0 / 120.0;
    dispatch_semaphore_t real_done = dispatch_semaphore_create(0);
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        [[NvMetalDisplayLinkDelegate new] metalDisplayLink:g_test_link needsUpdate:(CAMetalDisplayLinkUpdate *)suspend_update];
        dispatch_semaphore_signal(real_done);
    });
    uint64_t spin0 = now_ns(); while (!atomic_load(&g_link_presenting) && now_ns() - spin0 < 1000000000ull) usleep(1000);
    CHECK("an owed real callback counts as link presentation work", atomic_load(&g_link_presenting) != 0);
    mtl_set_present_suspended(1); uint64_t drain0 = now_ns(); present_suspend_wait(); uint64_t drain_ns = now_ns() - drain0;
    CHECK("suspend waits for an owed real callback", drain_ns >= 50000000ull && dispatch_semaphore_wait(real_done, DISPATCH_TIME_NOW) == 0);
    mtl_set_present_suspended(0); mtl_present_test_stall(0);

    int resized_ready[4] = {0};
    for (int i = 0; i < 4; i++) {
        enqueue_dims(30 + i, W / 2, H / 2, 1.0 / 60.0);
        resized_ready[i] = g_snap[last_slot()].gen_ok;
        tick(); tick();
    }
    CHECK("a resize rebuilds three frames of interpolation history", !resized_ready[0] && !resized_ready[1] && !resized_ready[2] && resized_ready[3]);

    int restored_ready[4] = {0};
    for (int i = 0; i < 4; i++) {
        enqueue(40 + i, 1.0 / 60.0);
        restored_ready[i] = g_snap[last_slot()].gen_ok;
        tick(); tick();
    }
    CHECK("returning to a cached size still resets interpolation history", !restored_ready[0] && !restored_ready[1] && !restored_ready[2] && restored_ready[3]);

    enqueue(50, 1.0 / 60.0);
    int slow_slot = last_slot(); uint64_t slow_real = g_snap[slow_slot].serial;
    g_t += 1.0 / 100.0 - 1.0 / 120.0;
    CHECK("a 100 Hz callback is not treated as 120 Hz", tick() == slow_real && !g_fg_owed);
    tick(); present_drain_inflight();

    id<MTLTexture> config_a = color_texture(W, H), config_b = color_texture(W / 2, H / 2);
    id<MTL4FXFrameInterpolator> fi_a = fg_for(config_a);
    id<MTL4FXFrameInterpolator> fi_b = fg_for(config_b);
    id<MTL4FXFrameInterpolator> fi_a_again = fg_for(config_a);
    CHECK("two frame-generation configurations are available", fi_a && fi_b);
    CHECK("returning to a recent configuration reuses its interpolator", fi_a_again == fi_a);

    uint64_t done = g_snap_ev.signaledValue;
    for (int i = 0; i < FG_CACHE_N; i++) if (g_fg_cache[i].valid) g_fg_cache[i].gpu_v = done + 100;
    id<MTLTexture> config_c = color_texture(112, 56);
    uint64_t blocked_attempts = atomic_load(&g_fg_create_attempts);
    CHECK("an in-flight cache cannot be evicted", fg_for(config_c) == nil && atomic_load(&g_fg_create_attempts) == blocked_attempts);
    int oldest = g_fg_cache[0].used <= g_fg_cache[1].used ? 0 : 1;
    g_fg_cache[oldest].gpu_v = done;
    CHECK("a completed cache entry can be evicted", fg_for(config_c) != nil && atomic_load(&g_fg_create_attempts) == blocked_attempts + 1);

    id<MTLTexture> config_fail = color_texture(96, 48);
    g_fg_test_fail = 1;
    uint64_t attempts0 = atomic_load(&g_fg_create_attempts);
    CHECK("a failed frame-generation configuration returns no interpolator", fg_for(config_fail) == nil);
    uint64_t attempts1 = atomic_load(&g_fg_create_attempts);
    CHECK("a failed configuration is not retried immediately", fg_for(config_fail) == nil && atomic_load(&g_fg_create_attempts) == attempts1 && attempts1 == attempts0 + 1);
    for (int i = 0; i < FG_CACHE_N; i++) if (g_fg_cache[i].valid && !memcmp(g_fg_cache[i].key, (NSUInteger[]){config_fail.pixelFormat, config_fail.width, config_fail.height}, sizeof g_fg_cache[i].key)) g_fg_cache[i].retry_after = 0;
    CHECK("a failed configuration retries after backoff", fg_for(config_fail) != nil && atomic_load(&g_fg_create_attempts) == attempts1 + 1);

    enqueue(12, 1.0 / 30.0);
    CHECK("a 30 fps present has no generated picture", !g_snap[last_slot()].gen_ok);
    CHECK("a 30 fps source does not force the 120 Hz link", !atomic_load(&g_fg_source_60) && fg_link_want(1) == 1);
    atomic_store(&g_fg_source_60, 1);
    CHECK("explicit display-link off is not overridden", fg_link_want(0) == 0);

    present_drop_for_suspend(); mtl_drain();
    printf("frame generation 60 to 120: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
