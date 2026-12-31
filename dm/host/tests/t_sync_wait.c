// Real synchronization SVCs and relative waits with the replay clock pinned.
// Hold G across notification and clear to make the lost-notification window deterministic.
#include "../hle_thread.c"
#include <assert.h>
#include <unistd.h>

// Unused host facilities referenced by the real clock and entropy code.
module_t *g_mod;
int g_nmod;
void *module_sym(module_t *m, const char *name) { (void)m; (void)name; return NULL; }
int dm_sdk_modules(module_t **out, int max) { (void)out; (void)max; return 0; }
int dm_sdk_ounce(void) { return 1; }
void crash_watch_frame(void) {}

typedef struct { uint32_t write, read; } ends_t;
typedef struct {
    thr_t *thread;
    pthread_t pt;
    uint32_t handles[3];
    int count;
    uint64_t result, index;
} waiter_t;

static ends_t event_new(void) {
    uint64_t r[32] = {0}; assert(svc_thread(0x45, r) && !r[0]);
    return (ends_t){r[1], r[2]};
}
static void close_handle(uint32_t h) {
    uint64_t r[32] = {h}; assert(svc_thread(0x16, r) && !r[0]);
}
static void event_close(ends_t e) { close_handle(e.write); close_handle(e.read); }
static uint64_t wait_now(uint32_t *handles, int n, int64_t timeout, uint64_t *index) {
    uint64_t r[32] = {0, (uint64_t)handles, (uint32_t)n, (uint64_t)timeout};
    assert(svc_thread(0x18, r)); if (index) *index = r[1]; return r[0];
}
static thr_t *new_thread(void) {
    thr_t *t = calloc(1, sizeof *t); assert(t);
    pthread_cond_init(&t->cv, NULL); pthread_cond_init(&t->pcv, NULL);
    t->started = 1; t->prio = 44; t->mask = 7;
    g_lock();
    t->handle = h_new(O_THREAD, t); t->all = g_all; g_all = t;
    g_unlock();
    return t;
}
static void *wait_body(void *arg) {
    waiter_t *w = arg;
    pthread_setspecific(g_keythr, w->thread);
    w->result = wait_now(w->handles, w->count, 500000000, &w->index);
    thread_exit(w->thread);
    return NULL;
}
static void wait_start(waiter_t *w) {
    w->thread = new_thread();
    assert(!pthread_create(&w->pt, NULL, wait_body, w));
    uint64_t deadline = now_ns() + 2000000000;
    for (;;) {
        g_lock(); int waiting = w->thread->wkind == 4; g_unlock();
        if (waiting) return;
        assert(now_ns() < deadline); sched_yield();
    }
}
static void wait_finish(waiter_t *w, uint64_t result, unsigned index) {
    assert(!pthread_join(w->pt, NULL));
    if (w->result != result || (!result && w->index != index))
        fprintf(stderr, "wait returned %#llx / %llu; expected %#llx / %u\n", w->result, w->index, result, index);
    assert(w->result == result && (result || w->index == index));
    close_handle(w->thread->handle);
}
// Caller holds G: this is the signal operation shared by SVC11 and host service
// producers. Keeping the lock lets the test clear/close before waiters resume.
static void signal_locked(uint32_t write) {
    event_t *e = h_peek(write, O_EVENT_W); assert(e);
    e->signaled = 1; wake_sync_waiters(e);
}
static void framing(void) {
    ends_t e = event_new();
    uint64_t r[32] = {e.write}; assert(svc_thread(0x11, r) && !r[0]);
    uint32_t handles[65] = {e.read, 0};
    assert(wait_now(handles, 2, 0, NULL) == R_BAD_HANDLE);
    handles[1] = e.write; assert(wait_now(handles, 2, 0, NULL) == R_BAD_HANDLE);
    handles[1] = H_CUR_THREAD; assert(wait_now(handles, 2, 0, NULL) == R_BAD_HANDLE);
    assert(wait_now(handles, -1, 0, NULL) == 0xee01);
    assert(wait_now(handles, 65, 0, NULL) == 0xee01);
    assert(wait_now(NULL, 0, 0, NULL) == R_TIMEOUT);
    handles[1] = e.read; uint64_t index;
    assert(!wait_now(handles, 2, 0, &index) && index == 0);
    for (int i = 0; i < 64; i++) handles[i] = e.read;
    assert(!wait_now(handles, 64, 0, &index) && index == 0);
    // An already signaled object and a poll both precede pending cancellation.
    r[0] = H_CUR_THREAD; assert(svc_thread(0x19, r) && !r[0]);
    assert(!wait_now(handles, 1, -1, NULL));
    r[0] = e.read; assert(svc_thread(0x12, r) && !r[0]);
    assert(wait_now(handles, 1, 0, NULL) == R_TIMEOUT);
    assert(wait_now(handles, 1, -1, NULL) == R_CANCELLED);
    assert(wait_now(handles, 1, 0, NULL) == R_TIMEOUT);
    assert(wait_now(handles, 1, 100000, NULL) == R_TIMEOUT);
    g_lock();
    assert(((event_t *)h_peek(e.read, O_EVENT_R))->refs == 2);
    g_unlock();
    event_close(e);
}
static uint64_t event_svc(int num, uint32_t handle) {
    uint64_t r[32] = {handle}; assert(svc_thread(num, r)); return r[0];
}
static void endpoints(void) {
    ends_t e = event_new();
    assert(wait_now(&e.read, 1, 0, NULL) == R_TIMEOUT);
    assert(event_svc(0x11, e.read) == R_BAD_HANDLE);
    assert(event_svc(0x17, e.write) == R_BAD_HANDLE);
    assert(event_svc(0x17, cur()->handle) == R_BAD_HANDLE);
    assert(event_svc(0x17, H_CUR_THREAD) == R_BAD_HANDLE);
    assert(event_svc(0x17, e.read) == R_BAD_STATE);
    assert(!event_svc(0x12, e.write));
    assert(!event_svc(0x11, e.write));
    assert(!wait_now(&e.read, 1, 0, NULL));
    assert(!wait_now(&e.read, 1, 0, NULL)); // Waiting does not clear a kernel event.
    assert(!event_svc(0x12, e.read));
    assert(wait_now(&e.read, 1, 0, NULL) == R_TIMEOUT);
    assert(!event_svc(0x11, e.write));
    assert(!event_svc(0x17, e.read));
    assert(event_svc(0x17, e.read) == R_BAD_STATE);
    // Allocator final release signals, then closes the producer's endpoint.
    assert(!event_svc(0x11, e.write)); close_handle(e.write);
    assert(!wait_now(&e.read, 1, 0, NULL)); close_handle(e.read);
}
static void signal_then_clear(void) {
    ends_t a = event_new(), b = event_new();
    waiter_t first = {.handles = {a.read, b.read, b.read}, .count = 3};
    waiter_t second = {.handles = {b.read}, .count = 1};
    wait_start(&first); wait_start(&second);
    g_lock();
    signal_locked(b.write);
    ((event_t *)h_peek(b.write, O_EVENT_W))->signaled = 0;
    g_unlock();
    wait_finish(&first, 0, 1); wait_finish(&second, 0, 0);
    assert(wait_now(&b.read, 1, 0, NULL) == R_TIMEOUT);
    event_close(a); event_close(b);
}
static void close_and_reuse(void) {
    ends_t old = event_new();
    waiter_t w = {.handles = {old.read}, .count = 1}; wait_start(&w);
    close_handle(old.read);
    ends_t replacement = event_new(); assert(replacement.write == old.read);
    g_lock();
    signal_locked(replacement.write); assert(w.thread->wkind == 4);
    signal_locked(old.write);
    g_unlock();
    close_handle(old.write);
    wait_finish(&w, 0, 0); event_close(replacement);
}
static void handle_array_snapshot(void) {
    ends_t old = event_new(), replacement = event_new();
    waiter_t w = {.handles = {old.read}, .count = 1}; wait_start(&w);
    g_lock();
    w.handles[0] = replacement.read;
    signal_locked(replacement.write); assert(w.thread->wkind == 4);
    signal_locked(old.write);
    g_unlock();
    wait_finish(&w, 0, 0); event_close(old); event_close(replacement);
}
static void cancellation_and_release(void) {
    ends_t e = event_new();
    waiter_t w = {.handles = {e.read, e.read}, .count = 2}; wait_start(&w);
    close_handle(e.write); close_handle(e.read);
    uint64_t r[32] = {w.thread->handle}; assert(svc_thread(0x19, r) && !r[0]);
    wait_finish(&w, R_CANCELLED, 0);
    w = (waiter_t){.count = 0}; wait_start(&w);
    r[0] = w.thread->handle; assert(svc_thread(0x19, r) && !r[0]);
    wait_finish(&w, R_CANCELLED, 0);
}
static pthread_mutex_t exit_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t exit_cv = PTHREAD_COND_INITIALIZER;
static int may_exit;
static void *exit_body(void *arg) {
    thr_t *t = arg; pthread_setspecific(g_keythr, t);
    pthread_mutex_lock(&exit_mu);
    while (!may_exit) pthread_cond_wait(&exit_cv, &exit_mu);
    pthread_mutex_unlock(&exit_mu); thread_exit(t); return NULL;
}
static void closed_thread_wait(void) {
    thr_t *target = new_thread(); pthread_t pt;
    assert(!pthread_create(&pt, NULL, exit_body, target));
    waiter_t w = {.handles = {target->handle, target->handle}, .count = 2}; wait_start(&w);
    uint32_t old_handle = target->handle; close_handle(old_handle);
    ends_t replacement = event_new(); assert(replacement.write == old_handle);
    pthread_mutex_lock(&exit_mu); may_exit = 1; pthread_cond_signal(&exit_cv); pthread_mutex_unlock(&exit_mu);
    assert(!pthread_join(pt, NULL));
    wait_finish(&w, 0, 0); event_close(replacement);
}
// GetThreadId / GetThreadCoreMask on a handle another thread closes: the close frees an exited
// thread at once, so a lookup outside G read freed memory (ASan: heap-use-after-free; TSan: race).
static _Atomic int query_stop;
static void *query_body(void *arg) {
    uint32_t h = (uint32_t)(uintptr_t)arg;
    for (;;) {
        uint64_t r[32] = {0, h}; assert(svc_thread(0x25, r));
        if (r[0] == R_BAD_HANDLE) break;
        assert(!r[0] && r[1] >= 0x51);
        uint64_t m[32] = {0, 0, h}; assert(svc_thread(0x0E, m));
        if (m[0] == R_BAD_HANDLE) break;
        assert(!m[0] && m[2] == 7);
    }
    return NULL;
}
static void query_close(void) {
    for (int round = 0; round < 200; round++) {
        thr_t *t = new_thread(); t->exited = 1; t->id = 0x51 + round;
        pthread_t pt; assert(!pthread_create(&pt, NULL, query_body, (void *)(uintptr_t)t->handle));
        // Let the query run even at lower priority. Darwin's sched_yield can cost a full 10 ms quantum on each of the 700 yields.
        for (int i = 0; i < round % 8; i++) thread_switch(MACH_PORT_NULL, SWITCH_OPTION_DEPRESS, 1);
        close_handle(t->handle);
        assert(!pthread_join(pt, NULL));
    }
}
// SetThreadCoreMask from another thread while the target reads its own core without G: each read is the
// core before or after, and the fields are stored and loaded atomically (TSan reports plain accesses).
static void *core_body(void *arg) {
    pthread_setspecific(g_keythr, arg);
    while (!query_stop) {
        uint64_t r[32] = {0}; assert(svc_thread(0x10, r));
        assert(r[0] == 0 || r[0] == 2);
    }
    return NULL;
}
static void core_mask(void) {
    thr_t *t = new_thread(); t->core = 0; t->mask = 1; pthread_t pt;
    query_stop = 0; assert(!pthread_create(&pt, NULL, core_body, t));
    for (int i = 0; i < 20000; i++) {
        uint64_t r[32] = {t->handle, (uint64_t)-3, i & 1 ? 1 : 4}; assert(svc_thread(0x0F, r) && !r[0]);
    }
    query_stop = 1; assert(!pthread_join(pt, NULL));
    g_lock(); t->exited = 1; g_unlock();
    close_handle(t->handle);
}
// CloseHandle before StartThread: the real CreateThread's pthread waits for the start, and must end
// without entering guest code (the stub dm_thread_enter aborts), freeing the object and its thread-limit slot.
static void closed_unstarted(void) {
    int base = thr_limit_used();
    for (int i = 0; i < 24; i++) {
        uint64_t r[32] = {0, 0x1000, 0, 0x2000, 44, 0}; assert(svc_thread(0x08, r) && !r[0]);
        if (i & 1) sched_yield();   // closes both before and after the pthread reaches its wait
        close_handle((uint32_t)r[1]);
    }
    uint64_t deadline = now_ns() + 2000000000;
    for (;;) {
        int handles, live, objects; thr_counts(&handles, &live, &objects);
        if (objects == 1 && thr_limit_used() == base) break;
        assert(now_ns() < deadline); usleep(1000);
    }
}
static const uint64_t replay_delays[] = {1000000, 33333334};   // a job poll and a two-vsync sleep
static void replay_sleep(void) {
    dm_guest_frame_tick();
    assert(dm_detclock_enabled());
    uint64_t tick = guest_ns();
    for (unsigned i = 0; i < sizeof replay_delays / sizeof *replay_delays; i++) {
        uint64_t ns = replay_delays[i], start = now_ns();
        uint64_t r[32] = {ns};
        assert(svc_thread(0x0B, r));
        assert(now_ns() - start >= ns - 20000);   // sleep_precise permits up to 20 us early
        assert(guest_ns() == tick);
    }
}
static void replay_timeout(void) {
    dm_guest_frame_tick();
    assert(dm_detclock_enabled());
    uint64_t tick = guest_ns();
    ends_t e = event_new();
    uint32_t word = 0;
    for (unsigned i = 0; i < sizeof replay_delays / sizeof *replay_delays; i++) {
        uint64_t ns = replay_delays[i], start = now_ns();
        assert(wait_now(&e.read, 1, (int64_t)ns, NULL) == R_TIMEOUT);
        assert(now_ns() - start >= ns);
        assert(guest_ns() == tick);

        start = now_ns();
        uint64_t r[32] = {(uint64_t)&word, 2, 0, ns};   // WaitForAddress while word == 0
        assert(svc_thread(0x34, r) && r[0] == R_TIMEOUT);
        assert(now_ns() - start >= ns);
        assert(guest_ns() == tick);
    }
    event_close(e);
}
typedef struct { _Atomic int entered, done; int applet; } cw_arg_t;
static void *cw_reader(void *p) {
    cw_arg_t *a = p;
    atomic_store(&a->entered, 1);
    if (a->applet) guest_applet_wait(); else guest_clock_read_wait();
    atomic_store(&a->done, 1);
    return NULL;
}
static void clock_freeze_wait(void) {
    // Reason 2 (system keyboard) freezes the clock without parking clock reads.
    guest_clock_freeze_for(2, 1);
    guest_clock_read_wait();
    guest_clock_freeze_for(2, 0);

    // Reasons 3 (NVN prepare) and 4 (NVN archive init) park non-host-work readers and compose with reason 1 (background).
    guest_clock_freeze_for(3, 1);
    guest_clock_freeze_for(4, 1);
    dm_host_work++;
    guest_clock_read_wait();   // host work never parks itself
    dm_host_work--;
    cw_arg_t a = {0};
    pthread_t th;
    assert(!pthread_create(&th, NULL, cw_reader, &a));
    while (!atomic_load(&a.entered)) sched_yield();
    usleep(15000);
    assert(!atomic_load(&a.done));
    guest_clock_freeze_for(4, 0);   // reason 3 still holds
    usleep(15000);
    assert(!atomic_load(&a.done));
    guest_clock_freeze_for(1, 1);   // background overlaps prepare
    guest_clock_freeze_for(3, 0);   // reason 1 still holds
    usleep(15000);
    assert(!atomic_load(&a.done));
    guest_clock_freeze_for(1, 0);   // all wait reasons lifted: reader wakes
    assert(!pthread_join(th, NULL));
    assert(atomic_load(&a.done));

    guest_clock_freeze_for(DM_CLOCK_APPLET, 1);
    guest_clock_freeze_for(1, 1);
    cw_arg_t applet = {.applet = 1};
    assert(!pthread_create(&th, NULL, cw_reader, &applet));
    while (!atomic_load(&applet.entered)) sched_yield();
    usleep(15000);
    assert(!atomic_load(&applet.done));
    guest_clock_freeze_for(DM_CLOCK_APPLET, 0);
    assert(!pthread_join(th, NULL));   // the applet gate reopens even while background keeps the clock frozen
    assert(atomic_load(&applet.done));
    guest_clock_freeze_for(1, 0);

    // DM_CLOCK_MAC_FOCUS parks non-host-work clock reads and SVC/spin-wait gates alike, while host work still drains.
    guest_clock_freeze_for(DM_CLOCK_MAC_FOCUS, 1);
    dm_host_work++;
    guest_clock_read_wait();
    guest_applet_wait();
    dm_host_work--;
    cw_arg_t focus_clock = {0}, focus_svc = {.applet = 1};
    pthread_t th_clock, th_svc;
    assert(!pthread_create(&th_clock, NULL, cw_reader, &focus_clock));
    assert(!pthread_create(&th_svc, NULL, cw_reader, &focus_svc));
    while (!atomic_load(&focus_clock.entered) || !atomic_load(&focus_svc.entered)) sched_yield();
    usleep(15000);
    assert(!atomic_load(&focus_clock.done) && !atomic_load(&focus_svc.done));
    guest_clock_freeze_for(DM_CLOCK_MAC_FOCUS, 0);
    assert(!pthread_join(th_clock, NULL) && !pthread_join(th_svc, NULL));
    assert(atomic_load(&focus_clock.done) && atomic_load(&focus_svc.done));
}
int main(int argc, char **argv) {
    alarm(10);
    assert(!setenv("DM_DETCLOCK", "16666667", 1));
    svc_thread_main_init();
    const char *names[] = {"framing", "endpoints", "signal-clear", "close-reuse", "snapshot", "cancel-release", "thread-close", "query-close", "core-mask", "closed-unstarted", "replay-sleep", "replay-timeout", "clock-freeze-wait"};
    void (*tests[])(void) = {framing, endpoints, signal_then_clear, close_and_reuse, handle_array_snapshot, cancellation_and_release, closed_thread_wait, query_close, core_mask, closed_unstarted, replay_sleep, replay_timeout, clock_freeze_wait};
    for (unsigned i = 0; i < sizeof tests / sizeof *tests; i++) {
        if (argc > 1 && strcmp(argv[1], names[i])) continue;
        tests[i](); printf("PASS: %s\n", names[i]);
        int handles, live, objects; thr_counts(&handles, &live, &objects);
        assert(handles == 1 && live == 1 && objects == 1);
    }
    return 0;
}
