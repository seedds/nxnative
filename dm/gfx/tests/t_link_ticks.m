// The acquire's waits on the display link, counted in its own ticks (mtl_link_wait_ticks) or in the game's 60 Hz vsyncs (mtl_link_wait_tick): a 120 Hz link takes two of its
// ticks per vsync, so present_interval display at DM_PRESENT_HZ=120 needs the first to reach one frame per tick. The real acquire also covers fractional rates and the game/step
// pacing branches. A controlled clock and timed wait deliver one tick per wake: a sleeping ticker can miss the acquire's real deadline on a busy CI runner
#import <Foundation/Foundation.h>
#import <QuartzCore/QuartzCore.h>
#include <mach/mach_time.h>
#include <pthread.h>
#include <time.h>
#include <errno.h>
#include <spawn.h>
#include <sys/wait.h>
static uint64_t test_now = 10000000000ull;
static unsigned test_waits, test_spurious;
static int test_silent;
static uint64_t test_tick_delay;   // a callback the system moved: its tick comes this long after the wait began (0: 2 ms, as the others)
static uint64_t test_back;         // a silent link resumes calling back at this time (0: it stays silent)
static uint64_t test_refresh;      // the screen's refresh period: ticks come on its multiples (0: 2 ms after the wait began, as above)
static int test_clock_gettime(clockid_t clock, struct timespec *t) {
    (void)clock;
    *t = (struct timespec){.tv_sec = test_now / 1000000000ull, .tv_nsec = test_now % 1000000000ull};
    return 0;
}
static int test_pthread_cond_timedwait(pthread_cond_t *, pthread_mutex_t *, const struct timespec *);
static int test_cond_timedwait_relative(pthread_cond_t *, pthread_mutex_t *, const struct timespec *);
static double test_media_time(void) { return test_now / 1e9; }
#define clock_gettime test_clock_gettime
#define CACurrentMediaTime test_media_time
#define pthread_cond_timedwait test_pthread_cond_timedwait
#define pthread_cond_timedwait_relative_np test_cond_timedwait_relative
#define nvn_game_fps nvn_game_fps_mtl_default
#include "../nvn/nvn_mtl.m"
#undef nvn_game_fps
#undef pthread_cond_timedwait_relative_np
#undef pthread_cond_timedwait
#undef CACurrentMediaTime
#undef clock_gettime
static uint64_t test_mach_time(void) { return 0; }
static kern_return_t test_mach_wait_until(uint64_t);
#define mach_absolute_time test_mach_time   // sleep_until_ns
#define mach_wait_until test_mach_wait_until
#define g_ft g_ft_hle
#undef DM_GAME_FPS_MAX
static int test_fps_max = 120;
#define DM_GAME_FPS_MAX test_fps_max
#include "../nvn/hle_nvn.c"
#undef mach_wait_until
#undef mach_absolute_time
#undef g_ft
int test_screen_hz, test_capable_hz, test_low_power;   // t_link_ticks_screen.c: the screen's current / native rate (0 = not known) and Low Power Mode
static void *test_layer;   // a window only while the 40 fps screen check runs (fps40_refused); the acquires below run without one
void *front_metal_layer(void) { return test_layer; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return test_now; }
static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)
@interface LinkUpdate : NSObject
@property CFTimeInterval targetTimestamp, targetPresentationTimestamp;
@end
@implementation LinkUpdate
@end
// While the link is silent a wait runs to its end, or to the link's late callback (test_back), which is the production one (and resumes at 60 Hz once it fires). Returns whether that came
static int silent_until(uint64_t end, pthread_mutex_t *held) {
    if (!test_back || test_back > end) { if (end > test_now) test_now = end; return 0; }
    if (test_back > test_now) test_now = test_back;
    test_back += 16666667ull;
    if (held) pthread_mutex_unlock(held);
    LinkUpdate *u = [LinkUpdate new]; u.targetTimestamp = u.targetPresentationTimestamp = test_media_time() + 1. / 60;
    [[NvMetalDisplayLinkDelegate new] metalDisplayLink:g_link needsUpdate:(id)u];
    if (held) pthread_mutex_lock(held);
    return 1;
}
static int test_cond_timedwait_relative(pthread_cond_t *cond, pthread_mutex_t *mutex, const struct timespec *left) {
    if (cond != &g_pq_cv || mutex != &g_pq_mu) { fprintf(stderr, "unexpected relative wait\n"); abort(); }
    return silent_until(test_now + (uint64_t)left->tv_sec * 1000000000ull + (uint64_t)left->tv_nsec, mutex) ? 0 : ETIMEDOUT;
}
static kern_return_t test_mach_wait_until(uint64_t ticks) {
    mach_timebase_info_data_t tb; mach_timebase_info(&tb);
    silent_until(test_now + (ticks + 1) * tb.numer / tb.denom, NULL);   // past the time asked for by up to a tick of the clock, as a real sleep is
    return KERN_SUCCESS;
}
// Only the OS wait is replaced: the production wait loop, timeout calculation,
// tick history and acquire conversion all run. No other thread advances time.
static int test_pthread_cond_timedwait(pthread_cond_t *cond, pthread_mutex_t *mutex, const struct timespec *deadline) {
    int present = test_silent && cond == &g_pq_cv && mutex == &g_pq_mu;   // a wait for a frame in the present queue
    if (!present && (cond != &g_link_cv || mutex != &g_link_mu)) { fprintf(stderr, "unexpected timed wait\n"); abort(); }
    test_waits++;
    if (test_spurious) { test_spurious--; return 0; }
    uint64_t end = (uint64_t)deadline->tv_sec * 1000000000ull + deadline->tv_nsec, delay = test_refresh ? test_refresh - test_now % test_refresh : test_tick_delay ? test_tick_delay : 2000000ull;
    if (test_silent) return silent_until(end, mutex) ? 0 : ETIMEDOUT;
    if (test_now + delay >= end) { test_now = end; return ETIMEDOUT; }
    test_now += delay; g_link_tick_n++;
    return 0;
}
// Ticks per wait over 50 waits of the given kind (frames that take no time: each wait is the whole frame)
static double per_wait(int own, int n) {
    uint64_t t0 = g_link_tick_n;
    for (int i = 0; i < 50; i++) own ? mtl_link_wait_ticks(n, 100000000ull) : mtl_link_wait_tick(n, 100000000ull);
    return (g_link_tick_n - t0) / 50.0;
}
// Exercise the real acquire so the conversion from the requested frame rate to link ticks is covered too.
static double per_acquire(int hz, int display, int interval) {
    nvn_present_config(hz, display);
    win_t win = {.interval = interval}; int idx;
    uint64_t t0 = g_link_tick_n;
    for (int i = 0; i < 60; i++) h_nvnWindowAcquireTexture((NVNwindow *)&win, NULL, &idx);
    return (g_link_tick_n - t0) / 60.0;
}
static void acquire_ticks(int hz, int display, int interval, double want, const char *label) {
    double got = per_acquire(hz, display, interval);
    printf("%s: %.2f ticks per acquire (expected %.2f)\n", label, got, want);
    CHECK(got == want, label);
}
static void acquire_lateness(void) {
    char *rows = NULL;
    size_t size = 0;
    FILE *tsv = open_memstream(&rows, &size);
    CHECK(tsv != NULL, "open a capture for the acquire timing rows");
    if (!tsv) return;
    g_tsv = tsv;
    g_link_mode = 1;
    nvn_present_config(60, 0);
    win_t win = {.interval = 1, .ntex = 1}; int idx;
    // The test wait delivers each link tick 2 ms after entering the acquire.
    win.avail[0] = test_now + 3000000ull;
    h_nvnWindowAcquireTexture((NVNwindow *)&win, NULL, &idx);
    win.avail[0] = test_now + 750000ull;
    h_nvnWindowAcquireTexture((NVNwindow *)&win, NULL, &idx);
    g_tsv = NULL;
    const char *line_end = fclose(tsv) == 0 && rows ? strchr(rows, '\n') : NULL;
    const char early[] = "0\t@late_ms\t0.000\n";
    CHECK(line_end && !strncmp(rows, early, sizeof early - 1), "a link wake 1 ms before the slot logs zero lateness");
    CHECK(line_end && !strcmp(line_end + 1, "0\t@late_ms\t1.250\n"), "a link wake 1.25 ms after the slot logs 1.250 ms");
    free(rows);
}
// Deferred acquire wait (NVN semantics): AcquireTexture with a non-null NVNsync returns without blocking and executes the display-link wait in nvnSyncWait (or on the next
// AcquireTexture if the game only uses nvnQueueWaitSync). Finite timeouts do not consume the pending wait; WindowFinalize cleanly detaches it
static void deferred_acquire_sync(void) {
    g_link_mode = 1;
    nvn_present_config(60, 0);
    NVNwindowBuilder wb = {0}; NVNtexture *tex[2] = {NULL, NULL};
    h_nvnWindowBuilderSetDefaults(&wb);
    h_nvnWindowBuilderSetTextures(&wb, 2, tex);
    h_nvnWindowBuilderSetPresentInterval(&wb, 2);
    win_t win;
    h_nvnWindowInitialize((NVNwindow *)&win, &wb);
    NVNsync s;
    h_nvnSyncInitialize(&s, NULL);
    int idx = -1;
    // Align g_link_started_tick with g_link_tick_n via a baseline synchronous wait
    mtl_link_wait_ticks(1, 100000000ull);
    uint64_t t0 = g_link_tick_n; unsigned w0 = test_waits;
    CHECK(h_nvnWindowAcquireTexture((NVNwindow *)&win, &s, &idx) == NVN_WINDOW_ACQUIRE_TEXTURE_RESULT_SUCCESS, "deferred acquire succeeds");
    CHECK(g_link_tick_n == t0 && test_waits == w0, "deferred acquire with NVNsync takes zero ticks and zero waits");
    CHECK(h_nvnSyncWait(&s, 0) == NVN_SYNC_WAIT_RESULT_TIMEOUT_EXPIRED, "zero-timeout SyncWait before ticks elapse returns TIMEOUT_EXPIRED");
    CHECK(g_link_tick_n == t0 && test_waits == w0, "zero-timeout SyncWait takes zero ticks and zero waits");
    CHECK(h_nvnSyncWait(&s, 1000000ull) == NVN_SYNC_WAIT_RESULT_TIMEOUT_EXPIRED, "short finite timeout before tick returns TIMEOUT_EXPIRED");
    CHECK(g_link_tick_n == t0, "short finite timeout consumes no ticks");
    CHECK(h_nvnSyncWait(&s, UINT64_MAX) == NVN_SYNC_WAIT_RESULT_CONDITION_SATISFIED, "blocking SyncWait finishes the deferred acquire wait");
    CHECK(g_link_tick_n - t0 == 2, "deferred acquire at interval 2 takes two 60 Hz ticks in SyncWait");
    t0 = g_link_tick_n; w0 = test_waits;
    CHECK(h_nvnSyncWait(&s, 0) == NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED, "second SyncWait returns ALREADY_SIGNALED");
    CHECK(g_link_tick_n == t0 && test_waits == w0, "second SyncWait takes zero ticks and zero waits");
    // Already elapsed ticks: zero-timeout SyncWait succeeds without blocking and advances the tick baseline
    t0 = g_link_tick_n; w0 = test_waits;
    h_nvnWindowAcquireTexture((NVNwindow *)&win, &s, &idx);
    g_link_tick_n += 2;
    CHECK(h_nvnSyncWait(&s, 0) == NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED && test_waits == w0, "elapsed ticks satisfy zero-timeout SyncWait without waiting");
    // Games that never call CPU nvnSyncWait (only nvnQueueWaitSync): the next AcquireTexture drains the prior pending acquire
    t0 = g_link_tick_n;
    h_nvnWindowAcquireTexture((NVNwindow *)&win, &s, &idx);
    CHECK(g_link_tick_n == t0, "first unwaited acquire takes zero ticks");
    h_nvnWindowAcquireTexture((NVNwindow *)&win, &s, &idx);
    CHECK(g_link_tick_n - t0 == 2, "second acquire drains the first unwaited acquire (two ticks)");
    t0 = g_link_tick_n;
    CHECK(h_nvnSyncWait(&s, UINT64_MAX) == NVN_SYNC_WAIT_RESULT_CONDITION_SATISFIED && g_link_tick_n - t0 == 2, "SyncWait then drains the second acquire (two ticks)");
    // WindowFinalize detaches a pending deferred acquire cleanly
    t0 = g_link_tick_n; w0 = test_waits;
    h_nvnWindowAcquireTexture((NVNwindow *)&win, &s, &idx);
    h_nvnWindowFinalize((NVNwindow *)&win);
    CHECK(h_nvnSyncWait(&s, 0) == NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED && g_link_tick_n == t0 && test_waits == w0, "SyncWait after WindowFinalize is signaled with zero waits");
    h_nvnSyncFinalize(&s);
}
// The display link goes silent (a covered window, a screen asleep) with the frames of both of the window's images still in the present queue, and the game waits for its next image
// with nvnSyncWait. The infinite wait gives the link STALL_NS and then drops the frame, so the game goes on; a finite one has to do the same within its own time. The real acquire,
// SyncWait, present queue and link callback run on the test's clock; the frames have no picture, and the link calls back only at test_back
static win_t silent_win;
static uint64_t silent_receipt(uint64_t ticket) {
    pthread_mutex_lock(&nq_mu); nq_receipt *r = nq_new(); r->published = 1; r->present = ticket; pthread_mutex_unlock(&nq_mu);
    return (uintptr_t)r;
}
static void silent_link(double back_ms, double ticked_ms, double queued_ms, int interval) {   // the link last ticked, and the frames were queued, that long ago; it calls back after back_ms (0: never)
    NVNwindowBuilder wb = {0}; NVNtexture *tex[2] = {NULL, NULL};
    h_nvnWindowBuilderSetDefaults(&wb); h_nvnWindowBuilderSetTextures(&wb, 2, tex);
    h_nvnWindowBuilderSetPresentInterval(&wb, interval);
    h_nvnWindowFinalize((NVNwindow *)&silent_win); h_nvnWindowInitialize((NVNwindow *)&silent_win, &wb);
    test_back = back_ms > 0 ? test_now + (uint64_t)(back_ms * 1e6) : 0;
    g_link_tick_ns = test_now - (uint64_t)(ticked_ms * 1e6); g_link_started_tick = g_link_tick_n; g_link_owns_layer = 1; g_link_dropped = 0; g_stall_t0 = 0; g_rescue_mode = 0;
    g_pq_in = g_pq_read = g_pq_done = 10; g_pq_inflight = 0;
    for (int i = 0; i < 2; i++) { g_pq[g_pq_in++ % PQ] = (pq_item){.period = interval / 60., .t_in = test_media_time() - queued_ms / 1e3}; silent_win.ticket[i] = silent_receipt(g_pq_in); }
}
// The game's next image, asked for with waits of `each` ns until one succeeds: the time that took in ms, or -1 when 6 s of them did not get it. *over: how far the longest one went past `each`
static double silent_image(uint64_t each, uint64_t *over) {
    NVNsync s; int idx; h_nvnSyncInitialize(&s, NULL);
    h_nvnWindowAcquireTexture((NVNwindow *)&silent_win, &s, &idx);
    uint64_t start = test_now; NVNsyncWaitResult r;
    do {
        uint64_t t = test_now; r = h_nvnSyncWait(&s, each); t = test_now - t;
        if (t > each && t - each > *over) *over = t - each;
    } while (r == NVN_SYNC_WAIT_RESULT_TIMEOUT_EXPIRED && test_now - start < 6000000000ull);
    h_nvnSyncFinalize(&s);
    return r == NVN_SYNC_WAIT_RESULT_CONDITION_SATISFIED || r == NVN_SYNC_WAIT_RESULT_ALREADY_SIGNALED ? (test_now - start) / 1e6 : -1;
}
static void silent_sync_wait(void) {
    static const struct { const char *name; uint64_t each; int interval; } waits[] = {
        {"one infinite wait", UINT64_MAX, 1}, {"5 s waits", 5000000000ull, 1}, {"1 s waits", 1000000000ull, 1},
        {"100 ms waits", 100000000ull, 1}, {"40 ms waits", 40000000ull, 1}, {"16 ms waits", 16000000ull, 1}, {"40 ms (30 fps)", 40000000ull, 2},
    };
    const int n = sizeof waits / sizeof waits[0];
    uint64_t over = 0;
    g_link_mode = 1; nvn_present_config(60, 0); test_silent = 1;
    printf("the display link goes silent: ms until the game has its next image (-1: not within 6 s)\n");
    for (int i = 0; i < n; i++) {
        silent_link(0, 0, 0, waits[i].interval); double silent = silent_image(waits[i].each, &over);
        CHECK(silent < 0 || (g_link_dropped == 1 && g_pq_in - g_pq_read == 1 && nvn_present_history_get(&g_present_history, 11) == -1), "a silent link: only the frame of the image that is waited for is dropped");
        CHECK(silent >= 100 && silent <= 200, "a silent link: the game has its next image within 200 ms, however long its waits are");
        silent_link(95, 0, 1000, waits[i].interval); double late = silent_image(waits[i].each, &over);   // frames that have stood for long do not make a late link a silent one
        double want_late = 95 + (waits[i].interval - 1) * (16666667. / 1e6);
        CHECK(fabs(late - want_late) < 0.01 && !g_link_dropped && !g_stall_t0, "a link that is only late: the game has its image at the callback, and nothing is dropped");
        silent_link(95, 1000, 0, waits[i].interval); double back = silent_image(waits[i].each, &over);   // nor does a long time without frames: a new one gets its STALL_NS
        CHECK(back == 95 && !g_link_dropped && !g_stall_t0, "a link that takes a new frame late: the game has its image at the callback, and nothing is dropped");
        printf("  %-18s silent for good: %6.1f   95 ms late: %5.1f   95 ms late with the first frame in 1 s: %5.1f\n", waits[i].name, silent, late, back);
    }
    CHECK(over <= 1000, "no wait takes longer than the game asked for");
    // The game goes on with waits of 1 s: after 500 ms of silence the present thread takes over from the link, as it does for a game that waits without a timeout
    silent_link(0, 0, 0, 1); silent_image(1000000000ull, &over); test_now = g_link_tick_ns + LINK_RESCUE_NS;
    CHECK(silent_image(1000000000ull, &over) >= 0 && g_rescue_mode, "a silent link: finite waits start the rescue too");
    // A poll only looks, and a wait still ends on time while a frame is on its way through the GPU
    silent_link(0, 0, 0, 1); NVNsync s; int idx; h_nvnSyncInitialize(&s, NULL);
    h_nvnWindowAcquireTexture((NVNwindow *)&silent_win, &s, &idx);
    g_pq_done = 9; g_pq_inflight = 1; uint64_t start = test_now;
    CHECK(h_nvnSyncWait(&s, 0) == NVN_SYNC_WAIT_RESULT_TIMEOUT_EXPIRED && test_now == start, "a silent link: a poll takes no time");
    CHECK(h_nvnSyncWait(&s, 250000000ull) == NVN_SYNC_WAIT_RESULT_TIMEOUT_EXPIRED && test_now - start >= 250000000ull && test_now - start <= 250001000ull && !g_link_dropped,
          "a silent link: with the frame before still on the GPU, a wait ends on time and drops nothing");
    h_nvnSyncFinalize(&s); h_nvnWindowFinalize((NVNwindow *)&silent_win);
    test_silent = 0; g_link_owns_layer = 0; g_link_dropped = 0; g_stall_t0 = 0; g_rescue_mode = 0; g_pq_in = g_pq_read = g_pq_done = 0; g_pq_inflight = 0;
}
// The frame step with present snapshots judges a frame by when the screen showed it, 8 presents later. Those times go by Metal's present number, which counts on when the game
// makes its window again, while the window's own count starts over. The real acquire, present and frame step run here against a 60 Hz screen: only the refreshes and the times
// the drawables were shown are the test's. A present of image -1 records the frame without giving the GPU a picture
#define REFRESH 16666667ull
static uint64_t screen_n, screen_at;   // Metal's number of the last present, and when the screen showed it
static int screen_long, screen_hold;   // frames that stayed on screen longer than their hold; the hold of the last present
static void screen_frame(win_t *win, double work, int dropped) {   // work: refreshes from the frame's start to its present
    int idx; h_nvnWindowAcquireTexture((NVNwindow *)win, NULL, &idx);
    uint64_t t = test_now; test_now += (uint64_t)(work * REFRESH); g_link_tick_n += test_now / REFRESH - t / REFRESH;
    h_nvnQueuePresentTexture(NULL, (NVNwindow *)win, -1);
    uint64_t at = (test_now / REFRESH + 1) * REFRESH, due = screen_at + (uint64_t)screen_hold * REFRESH;
    if (at < due) at = due;
    screen_long += screen_n && at > due; screen_at = at; screen_hold = present_itv(win);
    nvn_present_history_put(&g_present_history, ++screen_n, dropped ? -1 : at / 1e9);
}
static void screen_calm(win_t *win, int frames) { for (int i = 0; i < frames; i++) screen_frame(win, 0.6, 0); }
// Frames until the frame step holds two refreshes (0: not within most). late: 5 of every 16 frames take 1.9 refreshes; else the queue drops 4 of every 16, each made on time
static int screen_until_30(win_t *win, int late, int most) {
    for (int i = 0; i < most; i++) {
        screen_frame(win, late && i % 16 < 5 ? 1.9 : 0.6, !late && i % 16 < 4);
        if (atomic_load(&g_fs_k) == 2) return i + 1;
    }
    return 0;
}
static void snap_new_window(void) {
    _Alignas(8) float state[32] = {60}; dm_fps_state = (uint8_t *)state; g_present_cap = -1; test_screen_hz = 60; test_refresh = REFRESH; g_link_mode = 1;
    setenv("DM_FPS_HOLD", "on", 1); nvn_present_config(60, 0); g_fs_start = g_fs_wait = 0;
    NVNwindowBuilder wb = {0}; NVNtexture *tex[2] = {NULL, NULL}; win_t win; int late[2], dropped[2], shown_long = 0;
    h_nvnWindowBuilderSetDefaults(&wb); h_nvnWindowBuilderSetTextures(&wb, 2, tex);
    for (int w = 0; w < 2; w++) {
        h_nvnWindowInitialize((NVNwindow *)&win, &wb);
        screen_calm(&win, w ? 60 : 1500);
        CHECK(atomic_load(&g_fs_k) == 1, "snapshots: frames of 10 ms hold 60 fps");
        screen_long = 0; late[w] = screen_until_30(&win, 1, 4000); shown_long = screen_long;
        screen_calm(&win, 1000);
        CHECK(atomic_load(&g_fs_k) == 1, "  and do so again after late frames");
        dropped[w] = screen_until_30(&win, 0, 4000);
        screen_calm(&win, 1000);
        CHECK(atomic_load(&g_fs_k) == 1, "  and after frames the screen never showed");
        h_nvnWindowFinalize((NVNwindow *)&win);   // the game makes its window again
    }
    printf("snapshots: late frames hold 30 fps after %d frames in the first window, %d in the second (%d of them shown too long); dropped ones after %d and %d (0: never)\n",
           late[0], late[1], shown_long, dropped[0], dropped[1]);
    CHECK(late[0] && late[0] <= 16 && dropped[0] && dropped[0] <= 16, "snapshots: 16 frames with late or dropped ones among them step the hold up");
    CHECK(late[1] && late[1] <= 16, "snapshots, a window made again: late frames step the hold up as soon");
    CHECK(dropped[1] && dropped[1] <= 16, "snapshots, a window made again: dropped frames step the hold up as soon");
    test_refresh = 0; test_screen_hz = 0; dm_fps_state = NULL;
}
// Present snapshots (mtl_snap_on, fixed for the process: run as "t_link_ticks snap"): the acquire takes the display link's wait as without them, the ring slot wait only on top.
// It used to wait for a free slot alone, and the link frees slots by dropping frames, so a game ran ahead of its present interval (Donkey Kong Bananza at the 30 fps cap: 43-65 fps).
// While the link is stalled the slot time paces instead (no link wait)
static int snap_case(void) {
    setenv("DM_RT", "0", 1); setenv("DM_PRESENT_SNAP", "2", 1); setenv("DM_FPS_TARGET", "0", 1);
    g_dm_present_link = 1; g_link = (CAMetalDisplayLink *)[NSObject new]; g_link_mode = 1;
    CHECK(mtl_snap_on() && mtl_link_active() && !mtl_link_stalled(), "snapshots on, the link active and ticking");
    acquire_ticks(60, 0, 2, 2, "snapshots: game interval 2 waits two ticks of a 60 Hz link");
    acquire_ticks(60, 0, 1, 1, "snapshots: game interval 1 waits one tick");
    g_stall_t0 = 1;
    acquire_ticks(60, 0, 2, 0, "snapshots with the link stalled: no link wait");
    g_stall_t0 = 0;
    snap_new_window();
    printf("t_link_ticks snap: %d checks, %d failed\n", checks, failed); return failed != 0;
}
// DM_FPS_HOLD=off at 120 fps (fstep_hold caches the setting once per process: run as "t_link_ticks hold-off"):
// kmax stays at the cap's ticks (1 at 120, 2 when capped to 60 by a movie, a 60 Hz screen, or thermal state) instead of always returning 2.
static int hold_off_case(void) {
    setenv("DM_FPS_TARGET", "120", 1); setenv("DM_FPS_HOLD", "off", 1);
    g_present_cap = -1; g_fps_high = -1;
    CHECK(fps_high(), "hold-off: a game checked at 120 takes the 120 fps target");
    const char *kwhy = NULL;
    CHECK(fstep_kmax(120, &kwhy) == 1 && kwhy && strstr(kwhy, "fps_hold off"), "hold-off at 120 fps: kmax is 1 tick (frames are not held longer than the cap)");
    CHECK(fstep_kmax(60, &kwhy) == 2 && kwhy && strstr(kwhy, "fps_hold off"), "hold-off at 120 fps with a 60 cap: kmax stays 2 ticks");
    printf("t_link_ticks hold-off: %d checks, %d failed\n", checks, failed); return failed != 0;
}
int main(int argc, char **argv) { @autoreleasepool {
    if (argc > 1 && !strcmp(argv[1], "snap")) return snap_case();
    if (argc > 1 && !strcmp(argv[1], "hold-off")) return hold_off_case();
    setenv("DM_RT", "0", 1); setenv("DM_PRESENT_SNAP", "0", 1);
    // Test uncapped display pacing independently of the selected game's default.
    setenv("DM_FPS_TARGET", "0", 1);
    g_dm_present_link = 2; g_link = (CAMetalDisplayLink *)[NSObject new];   // a link is "on" while the object is set; nothing calls it here
    CHECK(mtl_link_active(), "the link counts as active");
    g_link_mode = 2;
    CHECK(mtl_link_rate() == 120, "a 120 Hz link reports 120");
    double a = per_wait(0, 1), b = per_wait(1, 1), c = per_wait(1, 2);
    printf("120 Hz link: interval 1 waits %.2f ticks, one own tick %.2f, two own ticks %.2f\n", a, b, c);
    CHECK(a == 2, "a 60 Hz vsync is two ticks of a 120 Hz link");
    CHECK(b == 1, "one own tick per frame: 120 frames a second");
    CHECK(c == 2, "two own ticks");
    {   // A display-link wait can block even when the fallback deadline is zero, or wake before a nonzero fallback deadline.
        nvn_present_config(120, 1); win_t win = {.interval = 2}; int idx;
        uint64_t start = test_now, wait0 = g_acq_wait_ns;
        h_nvnWindowAcquireTexture((NVNwindow *)&win, NULL, &idx);
        CHECK(test_now > start && g_acq_wait_ns - wait0 == test_now - start,
              "acquire telemetry records elapsed display-link waiting without a fallback deadline");
        start = test_now; wait0 = g_acq_wait_ns; win.avail[0] = start + 3000000ull;
        h_nvnWindowAcquireTexture((NVNwindow *)&win, NULL, &idx);
        CHECK(test_now > start && g_acq_wait_ns - wait0 == test_now - start && g_acq_wait_ns - wait0 != 3000000ull,
              "acquire telemetry records elapsed display-link waiting instead of a planned fallback deadline");
    }
    acquire_ticks(120, 1, 2, 1, "display 120 Hz ignores the game's interval");
    acquire_ticks(90, 1, 1, 4. / 3, "display 90 Hz preserves fractional ticks");
    acquire_ticks(75, 1, 1, 1.6, "display 75 Hz preserves fractional ticks");
    acquire_ticks(120, 0, 2, 4, "game mode keeps interval 2 in 60 Hz vsyncs");
    acquire_ticks(60, 0, 0, 0, "game interval 0 waits for no tick (no vsync on Horizon)");
    acquire_ticks(60, 1, 0, 2, "display mode paces interval 0 at 60 Hz: two ticks of a 120 Hz link");
    acquire_ticks(60, 1, 2, 2, "display 60 Hz ignores the game's interval");
    acquire_ticks(240, 1, 1, 1, "a rate above the link's waits one tick");
    setenv("DM_FPS_TARGET", "30", 1); g_present_cap = -1;
    acquire_ticks(120, 1, 1, 4, "native 30 fps cap waits four 120 Hz ticks");
    CHECK(nvn_game_fps() == 30, "native 30 fps cap configures the display link");
    setenv("DM_FPS_TARGET", "60", 1); g_present_cap = -1;
    acquire_ticks(120, 1, 1, 2, "native 60 fps cap waits two 120 Hz ticks");
    CHECK(nvn_game_fps() == 60, "native 60 fps cap configures the display link");
    setenv("DM_FPS_TARGET", "0", 1); g_present_cap = -1;
    _Alignas(8) float state[32] = {60}; dm_fps_state = (uint8_t *)state;   // include the fixed-step flag at +0x24 read by rt_period_ns, and the step's unit at +0x38 (0: vsyncs)
    acquire_ticks(120, 1, 1, 2, "the 60 fps frame step keeps 60 Hz vsyncs");
    acquire_ticks(60, 0, 0, 2, "the 60 fps frame step paces game interval 0: two 120 Hz ticks");
    state[0] = 30;
    acquire_ticks(120, 1, 1, 4, "the 30 fps frame step keeps two 60 Hz vsyncs");
    state[0] = 40;
    CHECK(fps_step_cap() == 30 && nvn_game_fps() == 30, "40 in a page in vsyncs (no FRAME_STEP_120 stub): the frame step holds 30");
    // 40 fps: a page whose step is in ticks of 1/120 s (+0x38 120, a FRAME_STEP_120 stub). Headless (no window) the pacer's clock holds 25 ms
    uint32_t unit = 120; memcpy((uint8_t *)state + FSTEP_UNIT_OFF, &unit, 4);
    CHECK(fstep_t120() && fstep_hz() == 120, "a page in ticks: the frame step counts 120 a second");
    CHECK(fps_step_cap() == 40 && nvn_game_fps() == 40, "40 fps without a window: cap 40, the target the display link reads");
    acquire_ticks(120, 0, 1, 3, "40 fps: each acquire waits 3 ticks of a 120 Hz link (25 ms), whatever interval the game asks for");
    acquire_ticks(120, 0, 2, 3, "  game interval 2 too");
    win_t w40 = {.interval = 1}; nvn_present_config(120, 0);
    CHECK(present_itv(&w40) == 3 && present_period(&w40) == 25000000ull && rt_period_ns(&w40, 25000000ull) == 25000000ull, "  present interval 3 ticks, period 25 ms, the scheduler's deadline 25 ms");
    atomic_store(&g_fs_k, 4);
    acquire_ticks(120, 0, 1, 4, "  40 falling back to 30 under load (hold 4): four ticks");
    CHECK(rt_period_ns(&w40, present_period(&w40)) == 25000000ull, "  the scheduler keeps the 40 fps deadline while the hold is longer");
    atomic_store(&g_fs_k, 3); g_link_mode = 1;
    acquire_ticks(120, 0, 1, 2, "  a 60 Hz link (while the link changes to 120): 3 ticks round up to 2 refreshes (33 ms), never 1 (16.7 ms)");
    g_link_mode = 2; atomic_store(&g_fs_k, 0);
    state[0] = 60; acquire_ticks(120, 0, 1, 2, "60 fps in ticks: two 120 Hz ticks");
    g_link_mode = 1; acquire_ticks(120, 0, 1, 1, "  one tick of a 60 Hz link");
    g_link_mode = 3; state[0] = 30; acquire_ticks(120, 0, 1, 1, "30 fps in ticks: one tick of the 30 Hz link");
    CHECK(nvn_game_fps() == 30, "  30 fps in ticks configures the 30 Hz link");
    g_link_mode = 2; acquire_ticks(120, 0, 1, 4, "  four ticks of a 120 Hz link");
    // The screen check with a window: a screen at a multiple of 120 Hz shows 40; 60 Hz, 144 Hz, Low Power Mode, and DM_PRESENT_LINK=1 hold 30;
    // a Mac ProMotion display temporarily matched to fixed 60 Hz (capable 120 Hz) still allows 40
    state[0] = 40; int dummy_layer; test_layer = &dummy_layer;
    test_screen_hz = 120; test_capable_hz = 0; CHECK(fps_step_cap() == 40, "a window on a 120 Hz screen: 40");
    test_screen_hz = 240; CHECK(fps_step_cap() == 40, "  on a 240 Hz screen: 40");
    test_screen_hz = 60; CHECK(fps_step_cap() == 30, "  on a 60 Hz screen: 30 (a line says why)");
    test_screen_hz = 60; test_capable_hz = 120; CHECK(fps_step_cap() == 40, "  ProMotion temporarily matched to 60 Hz (capable 120 Hz): 40");
    test_capable_hz = 0; test_screen_hz = 144; CHECK(fps_step_cap() == 30, "  on a 144 Hz screen: 30 (25 ms is not a whole number of its refreshes)");
    test_screen_hz = 120; test_low_power = 1; CHECK(fps_step_cap() == 30, "  in Low Power Mode: 30");
    test_low_power = 0; CHECK(fps_step_cap() == 40, "  out of it: 40 again");
    setenv("DM_PRESENT_LINK", "1", 1); CHECK(fps_step_cap() == 30, "  DM_PRESENT_LINK=1 (pinned 60 Hz link): 30");
    setenv("DM_PRESENT_LINK", "2", 1); CHECK(fps_step_cap() == 40, "  DM_PRESENT_LINK=2 (120 Hz link): 40");
    unsetenv("DM_PRESENT_LINK");
    test_layer = NULL; test_screen_hz = 0; test_capable_hz = 0;
    dm_fps_state = NULL;
    // 120 fps: the frame step's hold is in ticks of 1/120 s, whatever interval the game asks for, and the target the host writes follows it
    setenv("DM_FPS_TARGET", "120", 1); setenv("DM_FPS_HOLD", "on", 1); g_present_cap = -1; g_fps_high = -1;
    CHECK(fps_high(), "a game checked at 120 takes the 120 fps target");
    const char *kwhy = NULL;
    CHECK(fstep_kmax(120, &kwhy) == 2 && kwhy != NULL, "120 fps, fps_hold on: kmax is 2 ticks");
    CHECK(fstep_kmax(60, &kwhy) == 2 && kwhy != NULL, "120 fps, fps_hold on, cap 60: kmax is 2 ticks");
    atomic_store(&g_high_cap, 120); atomic_store(&g_fs_k, 1);
    acquire_ticks(120, 0, 2, 1, "120 fps: hold 1 is one tick, whatever interval the game asks for");
    CHECK(nvn_game_fps() == 120 && nvn_fps_high_now() == 120, "120 fps: hold 1 sets a target of 120");
    atomic_store(&g_fs_k, 2);
    acquire_ticks(120, 0, 1, 2, "120 fps: hold 2 is two ticks");
    CHECK(nvn_fps_high_now() == 60, "120 fps: hold 2 sets a target of 60, so the game's step doubles with the time on screen");
    // 120 fps in a window: the system moves callbacks (the next one 17-29 ms after the previous one; docs/reference/frame-rate.md, "A callback the system
    // moved was taken for a silent link at 120 fps"). The acquire waits for the moved callback: its fallback is for a link that has gone silent, two 60 Hz periods
    // at the least, where a wait that gave up after two present periods (16.7 ms) took one for that and left the next acquire a tick behind. The wait is the real one
    atomic_store(&g_fs_k, 1);
    {
        win_t w120 = {.interval = 2}; int idx; uint64_t tick, start; unsigned waits;
        test_tick_delay = 25000000ull; tick = g_link_tick_n; start = test_now;
        h_nvnWindowAcquireTexture((NVNwindow *)&w120, NULL, &idx);
        CHECK(g_link_tick_n == tick + 1 && test_now - start == 25000000ull, "120 fps: a callback moved 25 ms is waited for, not taken for a silent link");
        test_tick_delay = 0; tick = g_link_tick_n; waits = test_waits;
        h_nvnWindowAcquireTexture((NVNwindow *)&w120, NULL, &idx);
        CHECK(g_link_tick_n == tick + 1 && test_waits == waits + 1, "  the next acquire waits for the next tick as before");
        test_silent = 1; tick = g_link_tick_n; start = test_now;
        h_nvnWindowAcquireTexture((NVNwindow *)&w120, NULL, &idx);
        CHECK(g_link_tick_n == tick && test_now - start == 33333332ull, "  a link silent for two 60 Hz periods is still given up");
        test_silent = 0;
    }
    atomic_store(&g_fs_k, 2);
    atomic_store(&g_high_cap, 60); g_link_mode = 1;
    acquire_ticks(120, 0, 1, 1, "a screen below 120 Hz: hold 2 is one tick of a 60 Hz link");
    CHECK(nvn_game_fps() == 60, "a screen below 120 Hz configures a 60 Hz link");
    // 120 fps without a limiter the host writes: display mode declares that the game steps by the time that passed, its present interval being its only limit (TowerFall), so the
    // same holds pace it with no target to write; in game mode such a main keeps its own interval logic, which a frame-counted game would run at double speed
    g_engine_stub = 0; g_present_cap = -1; g_fps_high = -1;
    CHECK(!fps_high(), "no limiter, game mode: a target of 120 is not this game's");
    nvn_present_config(120, 1); g_fps_high = -1;
    CHECK(fps_high(), "no limiter, display mode: a game checked at 120 takes the 120 fps target");
    CHECK(fstep_on(), "no limiter, display mode: the frame step's holds pace the screen");
    atomic_store(&g_high_cap, 120); atomic_store(&g_fs_k, 1); g_link_mode = 2;
    acquire_ticks(120, 1, 2, 1, "no limiter, display mode: hold 1 is one tick, whatever interval the game asks for");
    CHECK(nvn_game_fps() == 120 && nvn_fps_high_now() == 120, "no limiter, display mode: hold 1 presents 120");
    atomic_store(&g_fs_k, 2);
    acquire_ticks(120, 1, 1, 2, "no limiter, display mode: hold 2 is two ticks");
    CHECK(nvn_fps_high_now() == 60, "no limiter, display mode: hold 2 presents 60");
    atomic_store(&g_high_cap, 60); g_link_mode = 1;
    acquire_ticks(120, 1, 1, 1, "no limiter, display mode: a screen below 120 Hz: hold 2 is one tick of a 60 Hz link");
    CHECK(nvn_game_fps() == 60, "no limiter, display mode: a screen below 120 Hz configures a 60 Hz link");
    g_link_mode = 1; g_engine_stub = 1; nvn_present_config(120, 0);
    g_link_mode = 2; test_fps_max = 60; g_present_cap = -1; g_fps_high = -1;
    CHECK(!fps_high(), "a game not checked at 120 does not take it");
    atomic_store(&g_fs_k, 0);
    acquire_ticks(60, 0, 1, 2, "a game not checked at 120 presents at 60");
    CHECK(nvn_game_fps() == 60, "a game not checked at 120 reports 60");
    test_fps_max = 120; setenv("DM_FPS_TARGET", "0", 1); g_present_cap = -1; g_fps_high = -1;
    g_link_mode = 1;
    CHECK(mtl_link_rate() == 60, "a 60 Hz link reports 60");
    a = per_wait(0, 1);
    CHECK(a == 1, "a 60 Hz link: one tick per vsync");
    acquire_ticks(120, 1, 1, 1, "a 60 Hz link limits display 120 Hz to one tick");
    g_link_mode = 3;
    CHECK(mtl_link_rate() == 30, "the 30 Hz power-saving link reports 30");
    acquire_ticks(120, 1, 1, 1, "a 30 Hz link limits display 120 Hz to one tick");
    acquire_ticks(60, 0, 2, 1, "a 30 Hz link keeps game interval 2 at one tick");
    acquire_ticks(60, 0, 3, 2, "a 30 Hz link rounds game interval 3 up to two ticks");
    unsigned waits = test_waits; g_link_tick_n += 4;
    CHECK(mtl_link_wait_ticks(2, 10000000ull) && test_waits == waits, "already elapsed ticks need no wait");
    uint64_t tick = g_link_tick_n; waits = test_waits; test_spurious = 1;
    CHECK(mtl_link_wait_ticks(2, 10000000ull) && g_link_tick_n - tick == 2 && test_waits - waits == 3, "a spurious wake cannot finish a tick wait");
    test_silent = 1; tick = g_link_tick_n; uint64_t start = test_now;
    CHECK(!mtl_link_wait_ticks(1, 5000000ull), "a silent link times out");
    CHECK(g_link_tick_n == tick && test_now - start == 5000000ull, "timeout reaches its deadline without inventing ticks");
    test_silent = 0;
    CHECK(mtl_link_wait_ticks(2, 10000000ull) && g_link_tick_n - tick == 2, "ticks resume from the last successful wait after timeout");
    // A drain of standing frames the display-link callback asked for (nvn_link_drain.h): one wait takes the extra ticks, once, and reports them as pacing
    atomic_store(&g_link_drain_req, 1); tick = g_link_tick_n;
    CHECK(mtl_link_wait_ticks(1, 100000000ull) && g_link_tick_n - tick == 2, "a drain request makes one wait a tick longer");
    CHECK(atomic_load(&g_link_drained) == 1 && !atomic_load(&g_link_drain_req), "the drain is counted and its request used up");
    (void)mtl_link_drain_take_ns();
    CHECK(mtl_link_drain_take_ns() == 0, "the drain's time is handed out once");
    tick = g_link_tick_n;
    CHECK(mtl_link_wait_ticks(1, 100000000ull) && g_link_tick_n - tick == 1, "the wait after a drain is one tick again");
    atomic_store(&g_link_drain_req, 2); tick = g_link_tick_n;
    CHECK(mtl_link_wait_ticks(1, 100000000ull) && g_link_tick_n - tick == 3 && atomic_load(&g_link_drained) == 2, "a drain of two ticks");
    atomic_store(&g_link_drain_req, 1); g_link_tick_n += 4; waits = test_waits;
    CHECK(mtl_link_wait_ticks(1, 100000000ull) && test_waits == waits, "a game that fell behind does not wait for a drain");
    CHECK(atomic_load(&g_link_drained) == 2 && !atomic_load(&g_link_drain_req) && atomic_load(&g_link_blocked_ns) == 0, "and the request is dropped, with no acquire wait reported");
    // A 1-tick drain on a 120 Hz link also uses the two 60 Hz periods floor so a moved 25 ms callback finishes the drain instead of timing out at 16.7 ms
    g_link_mode = 2; atomic_store(&g_link_drain_req, 1); test_tick_delay = 25000000ull; tick = g_link_tick_n; start = test_now;
    CHECK(mtl_link_wait_ticks(1, 33333332ull) && g_link_tick_n - tick == 2 && test_now - start == 50000000ull, "120 Hz link: a 1-tick drain waits out a 25 ms moved callback");
    test_tick_delay = 0; (void)mtl_link_drain_take_ns();
    // 30 Hz screen (e.g. AirPlay TV): a 60 fps game must not pace on the 30 Hz display link or 30 Hz vsync ticks, while 30 fps keeps 1:1 link pacing and 48 Hz stays 1:1
    {
        g_link_mode = 1; test_screen_hz = 30;
        CHECK(mtl_link_screen_slow(60) && !mtl_link_screen_slow(30), "30 Hz screen: slow for 60 fps, not for 30 fps");
        uint64_t t0 = g_link_tick_n;
        CHECK(!mtl_link_wait_tick(1, 100000000ull) && g_link_tick_n == t0, "30 Hz screen: 60 fps mtl_link_wait_tick(1) returns 0 without waiting");
        CHECK(mtl_link_ready_tick(1), "30 Hz screen: 60 fps mtl_link_ready_tick(1) is ready");
        CHECK(mtl_link_wait_tick(2, 100000000ull) && g_link_tick_n == t0 + 2, "30 Hz screen: 30 fps mtl_link_wait_tick(2) still paces on the link");
        uint64_t seen = g_link_tick_n;
        CHECK(!mtl_link_wait_vsync(&seen, 100000000ull) && g_link_tick_n == seen, "30 Hz screen: 60 Hz vi::GetDisplayVsyncEvent falls back to the host clock");
        acquire_ticks(60, 0, 1, 0, "30 Hz screen: 60 fps NVN acquire skips the 30 Hz display link");
        {
            nvn_present_config(60, 0); win_t w30 = {.interval = 1}; int idx = 0;
            h_nvnWindowAcquireTexture((NVNwindow *)&w30, NULL, &idx);
            CHECK(w30.follow == 0, "30 Hz screen: 60 fps NVN acquire uses the host pacer beat (follow == 0)");
        }
        acquire_ticks(60, 0, 2, 2, "30 Hz screen: 30 fps NVN acquire still paces on the display link");
        // Frame-step games with a state page cap to 30 fps at real speed on a <=30 Hz screen (returning to 60 when the TV disconnects)
        _Alignas(8) float st30[32] = {60}; dm_fps_state = (uint8_t *)st30;
        int dummy_layer30; test_layer = &dummy_layer30;
        CHECK(fps_step_cap() == 30, "30 Hz screen: 60 fps frame-step game holds 30 fps at real speed");
        test_screen_hz = 120;
        CHECK(fps_step_cap() == 60, "120 Hz screen (TV disconnected): frame-step game returns to 60 fps");
        seen = g_link_tick_n;
        CHECK(mtl_link_wait_vsync(&seen, 100000000ull) && g_link_tick_n == seen, "120 Hz screen: vsync event returns to the display link");
        test_layer = NULL; dm_fps_state = NULL;
        g_link_started_tick = g_link_tick_n;
        // 48 Hz display preserves 1:1 link pacing
        test_screen_hz = 48;
        CHECK(!mtl_link_screen_slow(60), "48 Hz screen is not treated as too slow");
        acquire_ticks(60, 0, 1, 1, "48 Hz screen: 60 fps NVN acquire keeps 1:1 display-link pacing");
        test_screen_hz = 0;
    }
    // DM_DETCLOCK_PACE scales wall-clock pacing by 60 / fps_step_cap() when capped below 60 fps
    {
        uint64_t saved_step = g_det_step;
        _Alignas(8) float st_det[32] = {0};
        g_det_step = 16666667ull;
        dm_fps_state = NULL;
        CHECK(det_pace_ns() == 16666667ull, "DM_DETCLOCK_PACE uncapped: 1 step");
        dm_fps_state = (uint8_t *)st_det;
        st_det[0] = 60; CHECK(det_pace_ns() == 16666667ull, "DM_DETCLOCK_PACE at 60 fps: 1 step");
        st_det[0] = 30; CHECK(det_pace_ns() == 16666667ull * 2, "DM_DETCLOCK_PACE at 30 fps: 2 steps");
        st_det[0] = 40;
        uint32_t unit40 = 120; memcpy((uint8_t *)st_det + FSTEP_UNIT_OFF, &unit40, 4);
        int dummy_layer40; test_layer = &dummy_layer40; test_screen_hz = 120; test_capable_hz = 0; test_low_power = 0;
        CHECK(det_pace_ns() == 16666667ull * 60 / 40, "DM_DETCLOCK_PACE at 40 fps: 1.5 steps");
        test_layer = NULL; test_screen_hz = 0;
        st_det[0] = 120; CHECK(det_pace_ns() == 16666667ull, "DM_DETCLOCK_PACE at 120 fps: 1 step");
        dm_fps_state = NULL; g_det_step = saved_step;
    }
    acquire_lateness();
    deferred_acquire_sync();
    silent_sync_wait();
    pid_t pid; int st = 1; extern char **environ;   // the snapshot and hold-off cases in processes of their own (mtl_snap_on and fstep_hold are decided once)
    CHECK(!posix_spawn(&pid, argv[0], NULL, NULL, (char *[]){argv[0], "snap", NULL}, environ) && waitpid(pid, &st, 0) == pid && WIFEXITED(st) && !WEXITSTATUS(st), "the snapshot cases pass");
    CHECK(!posix_spawn(&pid, argv[0], NULL, NULL, (char *[]){argv[0], "hold-off", NULL}, environ) && waitpid(pid, &st, 0) == pid && WIFEXITED(st) && !WEXITSTATUS(st), "the hold-off at 120 fps cases pass");
    printf("t_link_ticks: %d checks, %d failed\n", checks, failed); return failed != 0;
} }
