// The late latch through the display-link callback (nvn_link_latch.h, NvMetalDisplayLinkDelegate) on a timeline: a game thread waits in mtl_link_wait_ticks and presents with
// present_enqueue, and the test calls the callback by hand, as t_present_alloc.m does (real Metal 4 queue, offscreen drawables, a display-link object that never fires).
// The test paces its callbacks a 60 Hz period apart, as the drain counts ticks from a frame's wake to its take (nvn_link_latch_spare).
// Cases: a woken present is latched; a standing frame goes out first and nothing is dropped; a drain into the latch empties the queue after 2 s of early frames; a plain
// drain does not enter the latch, and the frame that stood again backs the drain into the latch off; the latch gives up after LINK_LATCH_GIVE_UP timeouts and probes again,
// counted in woken callbacks, with an acquire of two ticks. Queued frames also exercise the callback's hold at different link and present rates.
#import <QuartzCore/QuartzCore.h>
#include <pthread.h>
#include <stdatomic.h>
// Controlled clock for the two 2 s early-frame sequences (Cases 3 and 6): a real 500 us sleep can outlast ROOM/2 and reset the drain,
// and Case 6 needs simulated GPU completion timestamps to have elapsed on the same clock before gpu_time_valid() checks them.
static _Atomic uint64_t early_ns;
static uint64_t early_tick_ns, pending_gpu_frame;
static int completed_gpu_frames;
static double test_media_time(void) { uint64_t t = atomic_load(&early_ns); return t ? t / 1e9 : CACurrentMediaTime(); }
// Keep nvn_mtl.m's gpu_time_valid() on the same clock as nvn_present.m's pres_media_time() (which uses nvn_present_set_sys_ops below).
#define CACurrentMediaTime test_media_time
#include "../nvn/nvn_mtl.m"
#undef CACurrentMediaTime
// A drain leaves g_link_waiter clear on ticks that take standing frames. Observe the actual wait under g_link_mu via nvn_present_set_sys_ops,
// tagged with the next tick so a waking thread cannot satisfy the next wait check before re-entering pres_cond_timedwait.
static uint64_t drain_wait_tick;
static int test_timedwait(pthread_cond_t *cv, pthread_mutex_t *mu, const struct timespec *ts) {
    if (cv != &g_link_cv || mu != &g_link_mu || g_link_waiter) return pthread_cond_timedwait(cv, mu, ts);
    drain_wait_tick = g_link_tick_n + 1;
    int rc = pthread_cond_timedwait(cv, mu, ts);
    drain_wait_tick = 0;
    return rc;
}
static void early_begin(void) {
    early_tick_ns = bp_now();
    atomic_store(&early_ns, early_tick_ns);
}
static void early_end(void) {
    uint64_t t = early_tick_ns;
    while (t > bp_now()) usleep(200);   // keep now_ns() and CACurrentMediaTime() monotonic when returning to wall time
    early_tick_ns = 0;
    atomic_store(&early_ns, 0);
}
@interface FakeLinkUpdate : NSObject
@property id<CAMetalDrawable> drawable;
@property CFTimeInterval targetPresentationTimestamp;
@property CFTimeInterval targetTimestamp;
@end
@implementation FakeLinkUpdate
@end
static CAMetalLayer *g_test_layer;
int test_screen_hz, test_capable_hz, test_low_power;   // t_link_ticks_screen.c: screen refresh rate override (0 = unknown)
void *front_metal_layer(void) { return (__bridge void *)g_test_layer; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { uint64_t t = atomic_load(&early_ns); return t ? t : bp_now(); }
static int checks, failed;
#define CHECK(name, ok) do { int pass = !!(ok); checks++; failed += !pass; printf("%s: %s\n", name, pass ? "PASS" : "FAIL"); } while (0)
static tex_t g_tex;
static CAMetalLayer *offscreen_layer(void) {
    CAMetalLayer *l = [CAMetalLayer layer]; l.device = g_dev; l.pixelFormat = MTLPixelFormatBGRA8Unorm; l.framebufferOnly = NO; l.drawableSize = CGSizeMake(8, 8); return l;
}
static NSMutableArray *g_layers;
static NvMetalDisplayLinkDelegate *g_delegate;
static const double ROOM = 0.0165;   // a built-in ProMotion screen in its fixed 60 Hz mode: 16.5 ms from the callback to targetTimestamp
static double g_gap = 1. / 60;   // seconds between the test's callbacks
static double tick_at(double target) {   // one display-link callback, g_gap after the previous one; returns how long it took (seconds)
    static double last; while (CACurrentMediaTime() < last + g_gap) usleep(200);
    last = CACurrentMediaTime();
    static unsigned n; if (g_layers.count < 8) { CAMetalLayer *nl = offscreen_layer(); [g_q4 addResidencySet:nl.residencySet]; [g_layers addObject:nl]; }   // the queue takes at most 32 residency sets
    CAMetalLayer *l = g_layers[n++ % g_layers.count];
    FakeLinkUpdate *u = [FakeLinkUpdate new];
    u.drawable = [l nextDrawable]; double t0 = CACurrentMediaTime();
    if (early_tick_ns) {
        double wake = early_tick_ns / 1e9;
        early_tick_ns += (uint64_t)(g_gap * 1e9 + 0.5);
        atomic_store(&early_ns, early_tick_ns);
        // Case 6: frame f's GPU finishes 15.5 ms after its wake; record it here once that time has elapsed (gpu_time_valid).
        if (pending_gpu_frame) {
            double end = wake + 0.0155;
            gpu_tag_done(pending_gpu_frame, wake + 0.005, end);
            uint64_t recorded = 0;
            if (mtl_gpu_done(pending_gpu_frame, &recorded) == 1 && recorded == (uint64_t)(end * 1e9)) completed_gpu_frames++;
            pending_gpu_frame = 0;
        }
    }
    double cb = early_tick_ns ? early_tick_ns / 1e9 : t0;
    u.targetTimestamp = cb + ROOM; u.targetPresentationTimestamp = target > 0 ? target : cb + 0.050;
    [g_delegate metalDisplayLink:(CAMetalDisplayLink *)(id)u needsUpdate:(CAMetalDisplayLinkUpdate *)u];
    return CACurrentMediaTime() - t0;
}
static double tick(void) { return tick_at(0); }
// The game thread: each frame waits `ticks` link ticks, then presents `delay_us` later
static int g_ticks, g_delay_us; static dispatch_semaphore_t t_go, t_done;
static void *game(void *arg) {
    (void)arg;
    for (;;) {
        dispatch_semaphore_wait(t_go, DISPATCH_TIME_FOREVER);
        @autoreleasepool {
            mtl_link_wait_ticks(g_ticks, 2000000000ull);
            if (atomic_load(&early_ns)) atomic_fetch_add(&early_ns, (uint64_t)g_delay_us * 1000);
            else if (g_delay_us) usleep(g_delay_us);
            present_enqueue(&g_tex, 1. / 60, NULL, 0, 0, NULL);
        }
        dispatch_semaphore_signal(t_done);
    }
    return NULL;
}
enum wait_stage { WAIT_ACQUIRE, WAIT_DRAIN, WAIT_DRAIN_END };
static int waiting(enum wait_stage stage) {   // the game's acquire blocks for a tick; 0 after a second without
    for (int i = 0; i < 1000; i++) {
        pthread_mutex_lock(&g_link_mu);
        int w = stage == WAIT_DRAIN ? drain_wait_tick > g_link_tick_n : stage == WAIT_DRAIN_END ? g_link_waiter_end : g_link_waiter != 0;
        pthread_mutex_unlock(&g_link_mu);
        if (w) return 1;
        usleep(1000);
    }
    return 0;
}
static int next_wakes(void) { pthread_mutex_lock(&g_link_mu); int r = g_link_waiter && g_link_tick_n + 1 >= g_link_waiter; pthread_mutex_unlock(&g_link_mu); return r; }   // the next callback wakes the acquire
static void frame_start(int ticks, int delay_us) { g_ticks = ticks; g_delay_us = delay_us; dispatch_semaphore_signal(t_go); }
static int before_wake(int delay_us) {
    frame_start(2, delay_us);
    if (waiting(WAIT_ACQUIRE)) {
        if (!next_wakes()) tick();   // at most one intervening tick for a two-tick acquire
        if (next_wakes()) return 1;
    }
    // Once the acquire returns, only another frame_start can arm a waiter. More ticks cannot wake it.
    fprintf(stderr, "FAIL: no waiter for the two-tick acquire (present delay %d us)\n", delay_us);
    return 0;
}
static int frame_done(void) { return dispatch_semaphore_wait(t_done, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC)) == 0; }
static uint64_t queued(void) { pthread_mutex_lock(&g_pq_mu); uint64_t n = g_pq_in - g_pq_read; pthread_mutex_unlock(&g_pq_mu); return n; }
static void hold_case_step(int mode, int screen_hz, int fps, double step, int callbacks, const char *name) {
    g_link_mode = mode;
    g_link_hold_until = 0; g_link_hold_tick = 0;
    double target = CACurrentMediaTime() + 0.050;
    const int rate = mtl_link_rate();
    g_link_vperiod = screen_hz == rate ? 0 : 1. / rate;
    g_link_vhalf = g_link_vperiod > 0 ? step / 2 : 0;
    if (g_link_vperiod > 0) {
        // On a 144 Hz screen, the virtual 120 Hz slot at 16.67 ms comes at 13.89 ms and the next at 27.78 ms.
        tick_at(target);
        tick_at(target + step);
        target += 2 * step;
    }
    double period = (1000000000ull / (uint64_t)fps) / 1e9;   // the same whole-nanosecond period as the guest presents
    uint64_t first = present_enqueue(&g_tex, period, NULL, 0, 0, NULL);
    uint64_t second = present_enqueue(&g_tex, period, NULL, 0, 0, NULL);
    tick_at(target);
    int waited = first && second == first + 1 && g_pq_read == first && queued() == 1;
    for (int i = 1; i < callbacks; i++) {
        tick_at(target + i * step);
        waited &= g_pq_read == first && queued() == 1;
    }
    tick_at(target + callbacks * step);
    CHECK(name, waited && g_pq_read == second && queued() == 0 && g_link_dropped == 0);
}
static void hold_case(int mode, int screen_hz, int fps, int callbacks, const char *name) {
    hold_case_step(mode, screen_hz, fps, 1. / screen_hz, callbacks, name);
}
// One frame of a 1-tick acquire: the game blocks, the callback wakes it, the game presents delay_us later. Returns 0 when the game never blocked
static int frame1(int delay_us) { frame_start(1, delay_us); int w = waiting(WAIT_ACQUIRE); tick(); return frame_done() && w; }
int main(void) { @autoreleasepool {
    alarm(120); if (setvbuf(stdout, NULL, _IONBF, 0)) return 2;
    setenv("DM_PRESENT_HZ", "0", 1); setenv("DM_PRESENT_LATCH", "1", 1); setenv("DM_PRESENT_DRAIN", "1", 1); setenv("DM_RT", "0", 1);
    setenv("DM_PRESENT_SNAP", "0", 1);   // a profile with present_snap on (Breath of the Wild) would turn the latch and the drain off (mtl_snap_on)
    mtl_init();
    nvn_present_set_sys_ops(&(nvn_present_sys_ops){
        .media_time_fn = test_media_time,
        .cond_timedwait_fn = test_timedwait,
    });
    g_test_layer = offscreen_layer(); g_layers = [NSMutableArray new];
    mtl_present_layer(8, 8);
    {   // the source texture every present shows
        MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:8 height:8 mipmapped:NO];
        d.storageMode = MTLStorageModeShared; d.usage = MTLTextureUsageShaderRead;
        id<MTLTexture> mt = [g_dev newTextureWithDescriptor:d];
        g_tex = (tex_t){.magic=MAGIC('T','E','X',0), .serial=92001}; g_tex.d.width = g_tex.d.height = 8; g_tex.d.depth = g_tex.d.levels = g_tex.d.samples = 1;
        g_tex.d.target = NVN_TEXTURE_TARGET_2D; g_tex.d.format = NVN_FORMAT_RGBA8; serial_put(g_tex.serial, mt); res_add(mt); res_commit();
    }
    // A 60 Hz display link that never fires (the test calls the callback): mtl_link_wait_ticks waits on it, and present_enqueue leaves the queue to the callback
    g_link = [[CAMetalDisplayLink alloc] initWithMetalLayer:g_test_layer];
    g_dm_present_link = 1; g_link_started = 1; g_link_owns_layer = 1; g_link_mode = 1; g_delegate = [NvMetalDisplayLinkDelegate new];
    t_go = dispatch_semaphore_create(0); t_done = dispatch_semaphore_create(0);
    pthread_t th; pthread_create(&th, NULL, game, NULL);
    char name[200];

    // 1. A woken present is latched: the callback waits for it and shows it on the tick that woke its acquire
    CHECK("the game blocks in its acquire", frame1(1000));
    CHECK("woken present latched on its own tick", g_link_latched == 1 && queued() == 0 && g_link_dropped == 0);

    // 2. A standing frame goes out first: a frame queued before the woken callback is shown, the woken present stands, nothing is dropped
    frame_start(1, 0); int w = waiting(WAIT_ACQUIRE);
    present_enqueue(&g_tex, 1. / 60, NULL, 0, 0, NULL);   // a frame that missed the previous tick
    tick(); int done = frame_done();
    CHECK("standing frame: the callback did not latch over it", w && done && g_link_latched == 1 && g_link_dropped == 0 && queued() == 1);
    CHECK("the next woken callback takes the standing frame in order", frame1(500) && g_link_latched == 1 && g_link_dropped == 0 && queued() == 1);
    CHECK("a latched present then a standing frame with no drain into the latch: no backoff", !g_link_drain.back && !g_link_drain.in);

    // 3. The drain into the latch: early presents in order for 2 s, then one tick more for the acquire, then each woken callback latches its own present
    int frames = 0; uint64_t entered0 = g_link_drain.entries; const int need = (int)(LINK_DRAIN_SECS * 60);
    early_begin();
    while (g_link_drain.entries == entered0 && frames < need + 10 && frame1(500)) frames++;
    snprintf(name, sizeof name, "the drain into the latch comes after %d early frames in order (2 s: %d)", frames, need);
    CHECK(name, g_link_drain.entries == entered0 + 1 && frames >= need - 6 && frames <= need + 2 && g_link_dropped == 0 && (atomic_load(&g_link_drain_req) & LINK_DRAIN_LATCH));   // case 2's last frame counts too
    // Its drain: the acquire passes its own tick (the standing frame goes out, nothing latched) and blocks for one more, which ends the drain.
    // Keep the controlled clock through this first drain tick so the final standing frame from the loop is judged on its own clock, then return to wall time with the queue empty before latching.
    uint64_t latched0 = g_link_latched;
    frame_start(1, 500); w = waiting(WAIT_DRAIN); tick();
    int w_end = waiting(WAIT_DRAIN_END);
    early_end();
    CHECK("the drain's first tick shows the standing frame", w && w_end && g_link_latched == latched0 && queued() == 0);
    tick(); done = frame_done();
    CHECK("the drain's end tick latches the woken present", done && g_link_latched == latched0 + 1 && queued() == 0 && g_link_dropped == 0);
    int ok = 1; for (int i = 0; i < 5; i++) ok &= frame1(500) && queued() == 0;
    CHECK("from then on every woken present is latched", ok && g_link_latched == latched0 + 6 && g_link_dropped == 0);

    // 4. A plain drain (no LINK_DRAIN_LATCH) does not enter the latch: it sets no waiter. The drain must have run (g_link_drained): a game thread that entered its acquire
    // after the tick would return at once and drop the request, and there would be no waiter with or without one
    frame_start(1, 0); waiting(WAIT_ACQUIRE); present_enqueue(&g_tex, 1. / 60, NULL, 0, 0, NULL); tick(); frame_done();   // a late frame: one stands again
    latched0 = g_link_latched; uint64_t drained0 = atomic_load(&g_link_drained);
    atomic_store(&g_link_drain_req, 1);
    frame_start(1, 500); w = waiting(WAIT_DRAIN); tick(); w &= waiting(WAIT_DRAIN);
    pthread_mutex_lock(&g_link_mu); int gw = g_link_waiter_end, wt = g_link_waiter; pthread_mutex_unlock(&g_link_mu);
    tick(); done = frame_done();
    CHECK("a plain drain sets no latch waiter", w && done && atomic_load(&g_link_drained) == drained0 + 1 && !gw && !wt && g_link_latched == latched0 && g_link_dropped == 0);
    CHECK("the late frame 6 latched frames after the drain into the latch backed it off", g_link_drain.back == 1 && !g_link_drain.in);

    // 5. Give-up and probe with a 2-tick acquire: the tick in between takes the standing frame, the woken one finds the queue empty and its present comes after the wait
    uint64_t out0 = g_link_latch_out; int to = 0;
    // Callbacks 30 ms apart here, so a present 22 ms after its wake lies well past the wait (14.4 ms) and well before the next callback; frames stand longer than a tick
    // then, and the drain would ask for ticks of its own: keep it out
    g_gap = 0.030;
    #define NO_DRAIN() do { atomic_store(&g_link_drain_req, 0); g_link_drain.run = g_link_drain.erun = 0; } while (0)
    for (int i = 0; g_link_latch_misses < LINK_LATCH_GIVE_UP && i < 3 * LINK_LATCH_GIVE_UP; i++) {
        NO_DRAIN(); if (!before_wake(22000)) return 1;
        tick(); to += frame_done();     // the woken one: its present comes 22 ms after the wake, past the wait (14.4 ms), and stands
    }
    snprintf(name, sizeof name, "%d presents 22 ms after their wake: %llu timeouts (%u in a row), %llu dropped", to, (unsigned long long)(g_link_latch_out - out0), g_link_latch_misses, (unsigned long long)g_link_dropped);
    CHECK(name, g_link_latch_out - out0 >= LINK_LATCH_GIVE_UP && g_link_dropped == 0 && g_link_latch_misses >= LINK_LATCH_GIVE_UP);
    // Given up: woken callbacks with an empty queue do not wait, until the LINK_LATCH_PROBE-th one; a prompt present there is latched and ends the give-up
    int waited_early = 0, n = 0; latched0 = g_link_latched;
    while (g_link_latched == latched0 && n < LINK_LATCH_PROBE + 2) {
        NO_DRAIN(); if (!before_wake(1000)) return 1;
        out0 = g_link_latch_out; tick(); n++; frame_done();
        waited_early += g_link_latch_out != out0;
    }
    snprintf(name, sizeof name, "a 2-tick acquire probes within %d woken callbacks (took %d), no waits in between (%d)", LINK_LATCH_PROBE, n, waited_early);
    CHECK(name, g_link_latched == latched0 + 1 && n <= LINK_LATCH_PROBE && waited_early == 0 && g_link_latch_misses == 0 && g_link_dropped == 0);

    // 6. Entry gate with GPU timing (issue #3251): early CPU presents whose GPU work finishes past room - tick / 8 never drain into the latch
    g_gap = 1. / 60; g_link_drain = (nvn_link_drain){0}; g_link_latch_health = (nvn_link_latch_health){0}; atomic_store(&g_link_drain_req, 0); g_link_latch_misses = 0;
    completed_gpu_frames = 0;
    early_begin();
    present_enqueue(&g_tex, 1. / 60, NULL, 0, 0, NULL);   // put one standing frame in the queue
    uint64_t entries_gpu0 = g_link_drain.entries;
    for (int i = 0; i < need + 20; i++) {
        uint64_t f = 500 + (uint64_t)i;
        atomic_store(&g_cur_frame, f);
        if (!frame1(500)) break;
        gpu_tag_begin(f);
        pending_gpu_frame = f;
    }
    atomic_store(&g_cur_frame, 0);
    int standing = queued() == 1;
    while (queued()) tick();   // finish the last tagged frame and empty the queue before returning to wall time
    early_end();
    CHECK("early CPU presents whose GPU runs past room - tick/8 do not drain into the latch",
          standing && completed_gpu_frames == need + 20 && g_link_drain.entries == entries_gpu0 && !atomic_load(&g_link_drain_req));

    // 7. Runtime exit on real Metal 4 late GPU completion (f.GPUEndTime > update.targetTimestamp): immediately exits the latch, restores a standing frame, and backs off
    g_link_drain = (nvn_link_drain){0}; g_link_drain.in = 1; g_link_drain.held = 0; g_link_drain.stand = 0;
    g_link_latch_health = (nvn_link_latch_health){0}; g_link_latch_misses = 0;
    pthread_mutex_lock(&g_link_mu); g_link_started_tick = g_link_tick_n; pthread_mutex_unlock(&g_link_mu);
    id<MTLSharedEvent> gate = [g_dev newSharedEvent];
    [g_q4 waitForEvent:gate value:1];   // hold the latched present on the Metal 4 queue past ROOM (16.5 ms)
    uint64_t late_gpu0 = atomic_load(&g_link_latch_late_gpu), exits0 = g_link_latch_exits, latched_lg0 = g_link_latched;
    frame_start(1, 500); waiting(WAIT_ACQUIRE); tick(); frame_done();
    CHECK("latched present queued while GPU is held", g_link_latched == latched_lg0 + 1 && queued() == 0);
    usleep(22000);   // past update.targetTimestamp (16.5 ms)
    gate.signaledValue = 1;
    for (int i = 0; i < 200 && atomic_load(&g_link_latch_late_gpu) == late_gpu0; i++) usleep(1000);   // wait for feedback handler
    CHECK("Metal 4 feedback detects GPUEndTime > update.targetTimestamp", atomic_load(&g_link_latch_late_gpu) == late_gpu0 + 1);
    // Next callback exits the latch without waiting, leaving the woken present standing in the queue
    frame_start(1, 500); waiting(WAIT_ACQUIRE); tick(); frame_done();
    CHECK("late GPU forces immediate latch exit and restores a standing frame", g_link_latch_exits == exits0 + 1 && g_link_latch_misses == LINK_LATCH_GIVE_UP && queued() == 1);
    // Following callback takes the standing frame (age >= 0) and backs off the drain
    frame_start(1, 500); waiting(WAIT_ACQUIRE); tick(); frame_done();
    CHECK("standing frame after late-GPU exit backs off the drain into the latch", g_link_drain.back == 1 && !g_link_drain.in && queued() == 1);

    // 8. Runtime exit on a skipped display-link callback right after entering a drain (even when late_gpu == 0)
    while (queued()) tick();   // empty the queue before arming the drain watch
    g_link_drain = (nvn_link_drain){0}; g_link_drain.in = 1; g_link_drain.held = 0; g_link_drain.stand = 0;
    g_link_latch_health = (nvn_link_latch_health){0}; g_link_latch_misses = 0;
    pthread_mutex_lock(&g_link_mu); g_link_started_tick = g_link_tick_n; pthread_mutex_unlock(&g_link_mu);
    exits0 = g_link_latch_exits;
    frame_start(1, 500); waiting(WAIT_ACQUIRE); tick(); frame_done();   // frame 1 latched cleanly (g_link_drain.held == 1 < LINK_LATCH_GIVE_UP)
    usleep(35000);   // simulate CAMetalDisplayLink skipping a 60 Hz tick (cb_gap > 1.35 * 16.67 ms)
    frame_start(1, 500); waiting(WAIT_ACQUIRE); tick(); frame_done();
    CHECK("skipped tick right after a drain into the latch forces immediate exit", g_link_latch_exits == exits0 + 1 && g_link_latch_misses == LINK_LATCH_GIVE_UP && queued() == 1);
    frame_start(1, 500); waiting(WAIT_ACQUIRE); tick(); frame_done();
    CHECK("standing frame after skipped-tick exit backs off the drain", g_link_drain.back == 1 && !g_link_drain.in && queued() == 1);
    while (queued()) tick();   // leave queue empty for hold_case

    hold_case(2, 120, 60, 2, "60 fps on a 120 Hz link takes the queued frame on the second tick");
    hold_case(2, 144, 60, 3, "60 fps on a virtual 120 Hz link holds through an uneven first tick");
    hold_case(2, 120, 120, 1, "120 fps on a 120 Hz link can take a frame on the next tick");
    hold_case(2, 120, 75, 1, "75 fps on a 120 Hz link can take a frame on the next tick");
    hold_case(1, 60, 30, 2, "30 fps on a 60 Hz link takes the queued frame on the second tick");
    hold_case_step(1, 60, 30, 0.015, 2, "30 fps on a 60 Hz link releases on tick 2 even when two ticks span 30 ms");
    hold_case_step(2, 120, 30, 0.0075, 4, "30 fps on a 120 Hz link releases on tick 4 even when four ticks span 30 ms");
    hold_case_step(1, 60, 30, 1. / 30, 1, "30 fps on a 60 Hz link still releases after a skipped callback (33.3 ms)");
    hold_case(3, 30, 30, 1, "30 fps on a 30 Hz link can take a frame on the next tick");
    // 9. mtl_gpu_done: frame 0 is distinct from an untouched zero-initialized slot, stays 0 while any CB is pending, and reports the latest GPUEndTime once all finish
    { uint64_t end = 123;
      CHECK("untouched frame 0 has no GPU record", mtl_gpu_done(0, &end) == -1 && mtl_gpu_ms(0) < 0);
      gpu_tag_begin(0); gpu_tag_begin(0);
      CHECK("frame 0 with pending CBs reports running", mtl_gpu_done(0, &end) == 0);
      gpu_tag_done(0, 10.0, 10.004);
      CHECK("frame 0 with one CB left still reports running", mtl_gpu_done(0, &end) == 0);
      gpu_tag_done(0, 10.002, 10.009);
      CHECK("frame 0 reports done with the latest GPUEndTime", mtl_gpu_done(0, &end) == 1 && end == (uint64_t)(10.009 * 1e9)); }

    // 10. 48 Hz display under a 60 Hz link: normal single-tick frames (~19.8 ms queue age) must not trigger false plain drains when the latch is off/backed off
    { g_link_mode = 1; g_link_vperiod = 0; g_link_vhalf = 0; g_link_hold_until = 0;
      test_screen_hz = 48; g_gap = 1. / 48;
      g_link_drain = (nvn_link_drain){0}; g_link_drain.back = 2;   // latch re-entry needs 8 s; a buggy 1/60 tick would fire a false plain drain at 2 s
      g_link_latch_health = (nvn_link_latch_health){0}; atomic_store(&g_link_drain_req, 0);
      g_link_latch_misses = LINK_LATCH_GIVE_UP;   // latch in give-up so frames stand one normal 48 Hz tick in the queue
      while (queued()) tick();
      pthread_mutex_lock(&g_link_mu); g_link_started_tick = g_link_tick_n; pthread_mutex_unlock(&g_link_mu);
      present_enqueue(&g_tex, 1. / 60, NULL, 0, 0, NULL);   // seed one normal single-tick frame
      uint64_t drains0 = g_link_drain.drains, empty0 = g_link_empty;
      const int frames48 = (int)(LINK_DRAIN_SECS * 48) + 20;   // > 2.4 s at 48 Hz
      int ok48 = 1;
      for (int i = 0; i < frames48; i++) ok48 &= frame1(500);
      CHECK("48 Hz display under 60 Hz link: >2 s of normal single-tick frames trigger no false plain drain",
            ok48 && g_link_drain.drains == drains0 && !atomic_load(&g_link_drain_req) && g_link_empty == empty0 && queued() == 1);
      while (queued()) tick();
      test_screen_hz = 0; g_gap = 1. / 60; }

    // 11. 30 Hz display (e.g. AirPlay TV) with 60 fps presents under default DM_PRESENT_FIFO=1:
    //     present_enqueue drops superseded untaken frames so 2-slot rings/swapchains never stall,
    //     the callback shows the newest frame without latching or draining, and g_pq_done never jumps past an in-flight present
    { g_link_mode = 1; g_link_vperiod = 0; g_link_vhalf = 0; g_link_hold_until = 0;
      test_screen_hz = 30; g_gap = 1. / 30;
      g_link_drain = (nvn_link_drain){0}; g_link_latch_health = (nvn_link_latch_health){0};
      atomic_store(&g_link_drain_req, 0); g_link_latch_misses = 0;
      while (queued()) tick();
      pthread_mutex_lock(&g_pq_mu); while (g_pq_inflight) pthread_cond_wait(&g_pq_cv, &g_pq_mu); pthread_mutex_unlock(&g_pq_mu);
      uint64_t drop0 = g_link_dropped, latch0 = g_link_latched, drain0 = g_link_drain.drains;
      uint64_t tk1 = present_enqueue(&g_tex, 1. / 60, NULL, 0, 0, NULL);
      uint64_t tk2 = present_enqueue(&g_tex, 1. / 60, NULL, 0, 0, NULL);
      pthread_mutex_lock(&g_pq_mu);
      uint64_t rd1 = g_pq_read, dn1 = g_pq_done, in1 = g_pq_in;
      pthread_mutex_unlock(&g_pq_mu);
      CHECK("30 Hz screen: second 60 fps enqueue immediately drops the untaken first frame and advances g_pq_done",
            tk2 == tk1 + 1 && rd1 == tk1 && dn1 == tk1 && in1 == tk2 && g_link_dropped == drop0 + 1 && mtl_presented_time(tk1) == -1);
      tick();
      CHECK("30 Hz screen: callback takes the newest frame with no latch or drain",
            queued() == 0 && g_link_latched == latch0 && g_link_drain.drains == drain0 && !atomic_load(&g_link_drain_req));
      // In-flight guard: while an earlier present is still in flight, dropping untaken newer frames must not advance g_pq_done past it until it finishes
      pthread_mutex_lock(&g_pq_mu);
      while (g_pq_inflight) pthread_cond_wait(&g_pq_cv, &g_pq_mu);
      uint64_t done_before = g_pq_done;
      g_pq_inflight++;
      pthread_mutex_unlock(&g_pq_mu);
      uint64_t tk3 = present_enqueue(&g_tex, 1. / 60, NULL, 0, 0, NULL);
      uint64_t tk4 = present_enqueue(&g_tex, 1. / 60, NULL, 0, 0, NULL);
      pthread_mutex_lock(&g_pq_mu);
      uint64_t rd_mid = g_pq_read, dn_mid = g_pq_done;
      g_pq_inflight--;
      pq_done_catchup_locked();
      uint64_t dn_after = g_pq_done;
      pthread_mutex_unlock(&g_pq_mu);
      CHECK("30 Hz screen: dropping untaken frames holds g_pq_done behind an in-flight present, then catches up once it finishes",
            tk4 == tk3 + 1 && rd_mid == tk3 && dn_mid == done_before && dn_after == tk3);
      while (queued()) tick();
      test_screen_hz = 0; g_gap = 1. / 60; }

    nvn_present_set_sys_ops(NULL);
    printf("t_link_latch_cb: %d checks, %d failed\n", checks, failed); return failed != 0;
} }
