// The sync SVCs through real guest threads, driven the way the SDK's nn::os (and libnx) drive them from user mode:
// ArbitrateLock / ArbitrateUnlock (0x1A / 0x1B), WaitProcessWideKeyAtomic / SignalProcessWideKey (0x1C / 0x1D),
// WaitForAddress / SignalToAddress (0x34 / 0x35), and ExitThread (0x0A).
// Threads are made with CreateThread / StartThread; the real thread_main runs them, and dm_thread_enter below calls a C entry that ends in ExitThread.
// Expected values follow Mesosphere (KConditionVariable, KAddressArbiter): waiters woken in priority order, the earlier first at equal priority;
// wake-one and wake-all with condition key persistence; a signalled condition waiter that waits for its lock still timing out and unlinking cleanly;
// WaitForAddress / SignalToAddress comparison and waiter-count arithmetic; and a concurrent bounded queue + address semaphore check for lost wakeups.
// By default the concurrent check runs a fixed iteration count (fast and deterministic for CI); set T_SYNC_SECS=N (or `make sync [SYNC_SECONDS=N]`) for a timed soak.
#include "../hle_thread.c"
#include <stdatomic.h>
#include <unistd.h>

#define W_BIT WAITERS_BIT
static int g_fail, g_pass;
#define CHECK(c, ...) do { if (c) { g_pass++; printf("PASS: " __VA_ARGS__); } else { g_fail++; printf("[RED] FAIL: " __VA_ARGS__); } printf("\n"); } while (0)
static uint64_t ms_now(void) { return now_ns() / 1000000; }
static void msleep(unsigned ms) { usleep(ms * 1000); }
static uint64_t sv(int num, uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3) { uint64_t r[32] = {a0, a1, a2, a3}; svc_thread(num, r); return r[0]; }
// Poll until cond holds or ms pass; its value is whether it held
#define WAIT_FOR(cond, ms) ({ uint64_t _t = ms_now(); int _ok; while (!(_ok = (cond)) && ms_now() - _t < (ms)) usleep(200); _ok; })
// Threads waiting in kind (1 lock, 2 condition, 3 address, 4 handles) on addr (the condition key for kind 2; any for kind 4).
// Also checks that the bucketed wait list (wait_head, walked by pick()) agrees with g_wait; returns -1 on mismatch.
static int waiters(int kind, uint64_t addr) {
    int n = 0, nb = 0;
    g_lock();
    for (thr_t *t = g_wait; t; t = t->next) n += t->wkind == kind && (kind == 4 || (kind == 2 ? t->wkey : t->waddr) == addr);
    for (thr_t *t = *wait_head(kind, addr); t; t = t->wb_next) nb += t->wkind == kind && (kind == 4 || (kind == 2 ? t->wkey : t->waddr) == addr);
    g_unlock();
    return n == nb ? n : -1;
}

// ---- Guest threads ----
void dm_thread_enter(uint64_t entry, uint64_t arg, uint64_t sp) { (void)sp; ((void (*)(uint64_t))entry)(arg); abort(); }
typedef struct { void (*fn)(void *); void *arg; } start_t;
static void entry(uint64_t p) { start_t *s = (start_t *)p; void (*fn)(void *) = s->fn; void *arg = s->arg; free(s); fn(arg); sv(0x0A, 0, 0, 0, 0); }
static uint32_t spawn(void (*fn)(void *), void *arg, int prio, int core) {
    start_t *s = malloc(sizeof *s); s->fn = fn; s->arg = arg;
    uint64_t r[32] = {0, (uint64_t)entry, (uint64_t)s, 0, (uint64_t)prio, (uint64_t)core}; svc_thread(0x08, r);
    uint32_t h = (uint32_t)r[1]; sv(0x09, h, 0, 0, 0); return h;
}
static void join(uint32_t h) {
    uint32_t hs[1] = {h}; uint64_t r[32] = {0, (uint64_t)hs, 1, (uint64_t)-1};
    svc_thread(0x18, r);
    if (r[0]) printf("join %#x: %#llx\n", h, (unsigned long long)r[0]);
    sv(0x16, h, 0, 0, 0);
}

// ---- The SDK's user-mode lock and condition variable over the SVCs (libnx mutex.c / condvar.c; nn::os reads the key before SignalProcessWideKey) ----
typedef _Atomic uint32_t word_t;
static void mtx_lock(word_t *m) {
    uint32_t self = thr_cur_handle();
    for (;;) {
        uint32_t cur_v = 0;
        if (atomic_compare_exchange_strong(m, &cur_v, self)) return;
        if ((cur_v & ~W_BIT) == self) return;
        if (!(cur_v & W_BIT)) { uint32_t want = cur_v | W_BIT; if (!atomic_compare_exchange_strong(m, &cur_v, want)) continue; cur_v = want; }
        sv(0x1A, cur_v & ~W_BIT, (uint64_t)m, self, 0);
        if ((atomic_load(m) & ~W_BIT) == self) return;
    }
}
static void mtx_unlock(word_t *m) { uint32_t self = thr_cur_handle(), cur_v = self; if (!atomic_compare_exchange_strong(m, &cur_v, 0)) sv(0x1B, (uint64_t)m, 0, 0, 0); }
static uint64_t cv_wait(word_t *key, word_t *m, int64_t ns) {   // holding m; returns holding m
    uint64_t r = sv(0x1C, (uint64_t)m, (uint64_t)key, thr_cur_handle(), (uint64_t)ns);
    if (r == R_TIMEOUT) mtx_lock(m);
    return r;
}
static void cv_signal(word_t *key, int n) { if (atomic_load(key)) sv(0x1D, (uint64_t)key, (uint64_t)(int64_t)n, 0, 0); }

// ---- Who woke, in order ----
static pthread_mutex_t g_log_mu = PTHREAD_MUTEX_INITIALIZER; static int g_log[16], g_nlog;
static void log_woke(int id) { pthread_mutex_lock(&g_log_mu); g_log[g_nlog++] = id; pthread_mutex_unlock(&g_log_mu); }
static int nlog(void) { pthread_mutex_lock(&g_log_mu); int n = g_nlog; pthread_mutex_unlock(&g_log_mu); return n; }
static void log_reset(void) { pthread_mutex_lock(&g_log_mu); g_nlog = 0; pthread_mutex_unlock(&g_log_mu); }
static int log_is(const int *want, int n) { pthread_mutex_lock(&g_log_mu); int ok = g_nlog == n; for (int i = 0; ok && i < n; i++) ok = g_log[i] == want[i]; pthread_mutex_unlock(&g_log_mu); return ok; }
static const char *log_str(void) { static char b[128]; int o = 0; pthread_mutex_lock(&g_log_mu); for (int i = 0; i < g_nlog; i++) o += snprintf(b + o, sizeof b - (size_t)o, "%s%d", i ? "," : "", g_log[i]); pthread_mutex_unlock(&g_log_mu); b[o] = 0; return b; }

// Priorities in arrival order (id = index); expected wake order: by priority, the earlier first at equal priority
static const int PRIO[5] = {40, 30, 20, 30, 50}, ORDER[5] = {2, 1, 3, 0, 4};
static word_t g_a, g_m, g_key;
typedef struct { int id; } targ_t; static targ_t g_targ[8];

static void addr_waiter(void *p) { targ_t *a = p; uint64_t r = sv(0x34, (uint64_t)&g_a, 2, 0, (uint64_t)-1); if (r == 0) log_woke(a->id); else printf("addr waiter %d: %#llx\n", a->id, (unsigned long long)r); }
static void cv_waiter(void *p) { targ_t *a = p; mtx_lock(&g_m); uint64_t r = cv_wait(&g_key, &g_m, -1); if (r == 0) log_woke(a->id); else printf("cv waiter %d: %#llx\n", a->id, (unsigned long long)r); mtx_unlock(&g_m); }
static void lock_waiter(void *p) { targ_t *a = p; mtx_lock(&g_m); log_woke(a->id); mtx_unlock(&g_m); }

static void test_priority_order(void) {
    uint32_t h[5];
    log_reset(); atomic_store(&g_a, 0);
    for (int i = 0; i < 5; i++) { g_targ[i].id = i; h[i] = spawn(addr_waiter, &g_targ[i], PRIO[i], i % 3); WAIT_FOR(waiters(3, (uint64_t)&g_a) == i + 1, 2000); }
    for (int i = 0; i < 5; i++) { sv(0x35, (uint64_t)&g_a, 0, 0, 1); WAIT_FOR(nlog() == i + 1, 2000); }
    for (int i = 0; i < 5; i++) join(h[i]);
    CHECK(log_is(ORDER, 5) && waiters(3, (uint64_t)&g_a) == 0, "SignalToAddress wakes in priority order, the earlier first at equal priority: %s (expected 2,1,3,0,4)", log_str());

    // SignalProcessWideKey(count 1): each woken waiter waits for the lock the signaller holds, then gets it on unlock
    log_reset(); atomic_store(&g_m, 0); atomic_store(&g_key, 0);
    for (int i = 0; i < 5; i++) { h[i] = spawn(cv_waiter, &g_targ[i], PRIO[i], i % 3); WAIT_FOR(waiters(2, (uint64_t)&g_key) == i + 1, 2000); }
    for (int i = 0; i < 5; i++) { mtx_lock(&g_m); cv_signal(&g_key, 1); mtx_unlock(&g_m); WAIT_FOR(nlog() == i + 1, 2000); }
    for (int i = 0; i < 5; i++) join(h[i]);
    CHECK(log_is(ORDER, 5) && atomic_load(&g_key) == 0 && atomic_load(&g_m) == 0, "SignalProcessWideKey wakes in priority order: %s, condition key %u (expected 2,1,3,0,4 and 0)", log_str(), atomic_load(&g_key));

    // ArbitrateUnlock hands the lock to the best waiter
    log_reset(); atomic_store(&g_m, 0); mtx_lock(&g_m);
    for (int i = 0; i < 5; i++) { h[i] = spawn(lock_waiter, &g_targ[i], PRIO[i], i % 3); WAIT_FOR(waiters(1, (uint64_t)&g_m) == i + 1, 2000); }
    CHECK(atomic_load(&g_m) == (thr_cur_handle() | W_BIT), "lock word with five waiters = owner | waiters bit (%#x)", atomic_load(&g_m));
    mtx_unlock(&g_m);
    for (int i = 0; i < 5; i++) join(h[i]);
    CHECK(log_is(ORDER, 5) && atomic_load(&g_m) == 0 && waiters(1, (uint64_t)&g_m) == 0, "ArbitrateUnlock hands over in priority order: %s, lock word at the end %#x (expected 2,1,3,0,4 and 0)", log_str(), atomic_load(&g_m));
}

static void test_wake_one_all(void) {
    uint32_t h[4];
    log_reset(); atomic_store(&g_a, 0);
    for (int i = 0; i < 4; i++) { g_targ[i].id = i; h[i] = spawn(addr_waiter, &g_targ[i], 44, i % 3); }
    WAIT_FOR(waiters(3, (uint64_t)&g_a) == 4, 2000);
    sv(0x35, (uint64_t)&g_a, 0, 0, 1); WAIT_FOR(nlog() == 1, 2000); msleep(15);
    CHECK(nlog() == 1 && waiters(3, (uint64_t)&g_a) == 3, "SignalToAddress count 1 wakes exactly one of four (%d woken, %d still waiting)", nlog(), waiters(3, (uint64_t)&g_a));
    sv(0x35, (uint64_t)&g_a, 0, 0, (uint64_t)-1);
    for (int i = 0; i < 4; i++) join(h[i]);
    CHECK(nlog() == 4 && waiters(3, (uint64_t)&g_a) == 0, "SignalToAddress count -1 wakes all the others (%d woken)", nlog());

    log_reset(); atomic_store(&g_m, 0); atomic_store(&g_key, 0);
    for (int i = 0; i < 4; i++) h[i] = spawn(cv_waiter, &g_targ[i], 44, i % 3);
    WAIT_FOR(waiters(2, (uint64_t)&g_key) == 4, 2000);
    cv_signal(&g_key, 1); WAIT_FOR(nlog() == 1, 2000); msleep(15);
    CHECK(nlog() == 1 && waiters(2, (uint64_t)&g_key) == 3 && atomic_load(&g_key) == 1, "SignalProcessWideKey count 1 wakes exactly one of four, the key stays 1 (%d woken, key %u)", nlog(), atomic_load(&g_key));
    cv_signal(&g_key, -1);
    for (int i = 0; i < 4; i++) join(h[i]);
    CHECK(nlog() == 4 && atomic_load(&g_key) == 0 && atomic_load(&g_m) == 0 && waiters(2, (uint64_t)&g_key) == 0 && waiters(1, (uint64_t)&g_m) == 0,
          "SignalProcessWideKey count -1 wakes the rest through the lock one by one, key 0, lock free (%d woken, key %u, lock %#x)", nlog(), atomic_load(&g_key), atomic_load(&g_m));
}

// A signalled condition waiter that has to wait for its lock still times out (Mesosphere: the lock wait keeps the timeout and is taken off the owner's waiter list)
static _Atomic uint64_t g_cvl_res; static _Atomic int g_cvl_done, g_cvl_left;
static void cvl_waiter(void *p) {
    int64_t ns = *(int64_t *)p; mtx_lock(&g_m);
    uint64_t r = sv(0x1C, (uint64_t)&g_m, (uint64_t)&g_key, thr_cur_handle(), (uint64_t)ns);
    atomic_store(&g_cvl_left, waiters(1, (uint64_t)&g_m)); atomic_store(&g_cvl_res, r); atomic_store(&g_cvl_done, 1);
    if (r == R_TIMEOUT) mtx_lock(&g_m);
    mtx_unlock(&g_m);
}
static void test_cv_to_lock(void) {
    atomic_store(&g_m, 0); atomic_store(&g_key, 0);
    for (int timed = 0; timed < 2; timed++) {
        int64_t ns = timed ? 100000000 : -1; atomic_store(&g_cvl_done, 0);
        uint32_t h = spawn(cvl_waiter, &ns, 44, 1);
        WAIT_FOR(waiters(2, (uint64_t)&g_key) == 1, 2000);
        mtx_lock(&g_m); cv_signal(&g_key, 1);
        int moved = WAIT_FOR(waiters(1, (uint64_t)&g_m) == 1, 2000); uint32_t mw = atomic_load(&g_m);
        CHECK(moved && mw == (thr_cur_handle() | W_BIT), "%s: SignalProcessWideKey with the lock held turns the waiter into a lock waiter (lock word %#x)", timed ? "timed" : "untimed", mw);
        if (timed) WAIT_FOR(atomic_load(&g_cvl_done), 2000); else msleep(20);   // the timed wait ends 100 ms in; the untimed one must still be waiting
        if (timed) CHECK(atomic_load(&g_cvl_done) && atomic_load(&g_cvl_res) == R_TIMEOUT && atomic_load(&g_cvl_left) == 0,
                         "timed: the lock wait times out (%#llx) and leaves the lock's waiter list (%d left)", (unsigned long long)atomic_load(&g_cvl_res), atomic_load(&g_cvl_left));
        else CHECK(!atomic_load(&g_cvl_done), "untimed: still waiting for the lock while it is held");
        mtx_unlock(&g_m);
        join(h);
        if (!timed) CHECK(atomic_load(&g_cvl_done) && atomic_load(&g_cvl_res) == 0, "untimed: woken with the lock on unlock (%#llx)", (unsigned long long)atomic_load(&g_cvl_res));
        CHECK(atomic_load(&g_m) == 0 && waiters(1, (uint64_t)&g_m) == 0 && waiters(2, (uint64_t)&g_key) == 0, "lock free at the end (%#x)", atomic_load(&g_m));
    }
}

static void test_signal_arith(void) {
    word_t a = 5;
    CHECK(sv(0x35, (uint64_t)&a, 1, 4, 1) == R_BAD_STATE && atomic_load(&a) == 5, "SignalToAddress increment-if-equal, value differs: invalid state, value kept");
    CHECK(sv(0x35, (uint64_t)&a, 1, 5, 1) == 0 && atomic_load(&a) == 6, "increment-if-equal: 5 -> %u", atomic_load(&a));
    CHECK(sv(0x35, (uint64_t)&a, 2, 6, 1) == 0 && atomic_load(&a) == 7, "modify-by-waiting-count, no waiters: 6 -> %u (+1)", atomic_load(&a));
    uint32_t h[2]; atomic_store(&g_a, 0); log_reset();
    for (int i = 0; i < 2; i++) g_targ[i].id = i;
    for (int i = 0; i < 2; i++) h[i] = spawn(addr_waiter, &g_targ[i], 44, i);
    WAIT_FOR(waiters(3, (uint64_t)&g_a) == 2, 2000);
    CHECK(sv(0x35, (uint64_t)&g_a, 2, 0, 1) == 0 && atomic_load(&g_a) == 0 && WAIT_FOR(nlog() == 1, 2000), "modify-by-waiting-count, 2 waiters, count 1: value kept (%u), one woken", atomic_load(&g_a));
    CHECK(sv(0x35, (uint64_t)&g_a, 2, 0, 1) == 0 && atomic_load(&g_a) == (uint32_t)-1 && WAIT_FOR(nlog() == 2, 2000), "modify-by-waiting-count, 1 waiter, count 1: value - 1 (%d)", (int)atomic_load(&g_a));
    for (int i = 0; i < 2; i++) join(h[i]);
    atomic_store(&g_a, 0); log_reset();
    for (int i = 0; i < 2; i++) h[i] = spawn(addr_waiter, &g_targ[i], 44, i);
    WAIT_FOR(waiters(3, (uint64_t)&g_a) == 2, 2000);
    CHECK(sv(0x35, (uint64_t)&g_a, 2, 0, (uint64_t)-1) == 0 && (int)atomic_load(&g_a) == -2 && WAIT_FOR(nlog() == 2, 2000), "modify-by-waiting-count, waiters, all: value - 2 (%d), all woken", (int)atomic_load(&g_a));
    for (int i = 0; i < 2; i++) join(h[i]);
    word_t b = 3; _Atomic uint64_t q = 0x123456789ull;
    CHECK(sv(0x34, (uint64_t)&b, 0, 3, 0) == R_BAD_STATE && sv(0x34, (uint64_t)&b, 0, 4, 0) == R_TIMEOUT, "WaitForAddress less-than: not less -> invalid state, less -> waits (timeout 0)");
    CHECK(sv(0x34, (uint64_t)&b, 1, 3, 0) == R_BAD_STATE && atomic_load(&b) == 3, "WaitForAddress decrement-if-less-than, not less: invalid state, value kept (%u)", atomic_load(&b));
    CHECK(sv(0x34, (uint64_t)&b, 1, 4, 0) == R_TIMEOUT && atomic_load(&b) == 2, "WaitForAddress decrement-if-less-than: 3 -> %u, then waits (timeout 0)", atomic_load(&b));
    CHECK(sv(0x34, (uint64_t)&b, 2, 9, 0) == R_BAD_STATE, "WaitForAddress equal, differs: invalid state");
    CHECK(sv(0x34, (uint64_t)&q, 3, 0x123456789ull, 0) == R_TIMEOUT && sv(0x34, (uint64_t)&q, 3, 0x23456789ull, 0) == R_BAD_STATE, "WaitForAddress 64-bit equal compares all 64 bits");
}

// ---- Lost-wakeup stress: a bounded queue over lock + condition (random timeouts) and a counting semaphore over WaitForAddress / SignalToAddress ----
enum { QN = 4, DEFAULT_ITEMS = 500 };
static word_t s_m, s_ne, s_nf; static int s_q[QN], s_qh, s_qn, s_items;
static _Atomic uint64_t s_prod, s_cons, s_sum_in, s_sum_out, s_progress;
static _Atomic int s_stop; static word_t s_sem = 2; static _Atomic int s_inside, s_inside_max;
static int64_t rnd_timeout(unsigned *seed) { unsigned r = rand_r(seed) % 4; return r == 0 ? 0 : r == 1 ? 1000000 : r == 2 ? 50000 : -1; }
static void s_producer(void *p) {
    unsigned seed = (unsigned)(uintptr_t)p;
    for (int v = 1;; v++) {
        int stop = s_items ? v > s_items : atomic_load(&s_stop);
        int item = stop ? -1 : v;
        mtx_lock(&s_m);
        while (s_qn == QN) cv_wait(&s_nf, &s_m, rnd_timeout(&seed));
        s_q[(s_qh + s_qn++) % QN] = item; cv_signal(&s_ne, 1);
        mtx_unlock(&s_m);
        if (stop) return;
        atomic_fetch_add(&s_prod, 1); atomic_fetch_add(&s_sum_in, (uint64_t)v); atomic_fetch_add(&s_progress, 1);
    }
}
static void s_consumer(void *p) {
    unsigned seed = (unsigned)(uintptr_t)p;
    for (;;) {
        mtx_lock(&s_m);
        while (s_qn == 0) cv_wait(&s_ne, &s_m, rnd_timeout(&seed));
        int item = s_q[s_qh]; s_qh = (s_qh + 1) % QN; s_qn--; cv_signal(&s_nf, 1);
        mtx_unlock(&s_m);
        if (item < 0) return;
        atomic_fetch_add(&s_cons, 1); atomic_fetch_add(&s_sum_out, (uint64_t)item); atomic_fetch_add(&s_progress, 1);
    }
}
static void sem_acquire(unsigned *seed) {
    for (;;) {
        uint32_t v = atomic_load(&s_sem);
        if ((int32_t)v > 0) { if (atomic_compare_exchange_strong(&s_sem, &v, v - 1)) return; continue; }
        sv(0x34, (uint64_t)&s_sem, 0, 1, (uint64_t)rnd_timeout(seed));   // wait while the count is below 1
    }
}
static void sem_release(void) { atomic_fetch_add(&s_sem, 1); sv(0x35, (uint64_t)&s_sem, 0, 0, 1); }
static void s_sem_user(void *p) {
    unsigned seed = (unsigned)(uintptr_t)p;
    for (int k = 0; s_items ? k < s_items : !atomic_load(&s_stop); k++) {
        sem_acquire(&seed);
        int in = atomic_fetch_add(&s_inside, 1) + 1, mx = atomic_load(&s_inside_max);
        while (in > mx && !atomic_compare_exchange_weak(&s_inside_max, &mx, in)) {}
        for (volatile int i = 0; i < 50; i++) {}
        atomic_fetch_sub(&s_inside, 1); sem_release(); atomic_fetch_add(&s_progress, 1);
    }
}
static void test_stress(int secs) {
    s_items = secs > 0 ? 0 : DEFAULT_ITEMS;
    uint32_t h[10]; int n = 0;
    // Below the main thread's priority (44): a thread of higher priority on its core that never blocks (a semaphore user while permits are free) would hold its StartThread
    // for good, as Horizon's scheduler would (svc_thread's same-core handoff), and the watchdog would never run
    for (int i = 0; i < 3; i++) h[n++] = spawn(s_producer, (void *)(uintptr_t)(i + 1), 45 + i, i % 3);
    for (int i = 0; i < 3; i++) h[n++] = spawn(s_consumer, (void *)(uintptr_t)(i + 11), 46 + i, (i + 1) % 3);
    for (int i = 0; i < 4; i++) h[n++] = spawn(s_sem_user, (void *)(uintptr_t)(i + 21), 47 + i, i % 3);
    if (secs > 0) {
        uint64_t t0 = ms_now(), last = 0, last_t = t0;
        while (ms_now() - t0 < (uint64_t)secs * 1000) {
            msleep(100); uint64_t p = atomic_load(&s_progress);
            if (p != last) { last = p; last_t = ms_now(); }
            else if (ms_now() - last_t > 5000) { printf("[RED] FAIL: no progress for 5 s (a lost wakeup); thread dump on stderr\n"); svc_thread_dump(); _exit(1); }
        }
        atomic_store(&s_stop, 1);   // each producer sends one -1, which stops one consumer; the semaphore users stop on s_stop
    }
    for (int i = 0; i < n; i++) join(h[i]);
    uint64_t prod = atomic_load(&s_prod), cons = atomic_load(&s_cons), sum_in = atomic_load(&s_sum_in), sum_out = atomic_load(&s_sum_out);
    int items_ok = s_items ? prod == (uint64_t)3 * (uint64_t)s_items : prod > 0;
    CHECK(items_ok && prod == cons && sum_in == sum_out && s_qn == 0 && waiters(1, (uint64_t)&s_m) == 0 && waiters(2, (uint64_t)&s_ne) == 0 && waiters(2, (uint64_t)&s_nf) == 0,
          "concurrent queue (%s): %llu produced = %llu consumed, the sums equal, no lost wakeup", secs > 0 ? "timed" : "fixed", (unsigned long long)prod, (unsigned long long)cons);
    CHECK(atomic_load(&s_inside_max) <= 2 && atomic_load(&s_sem) == 2 && waiters(3, (uint64_t)&s_sem) == 0,
          "concurrent address semaphore: max %d inside (<= 2), count back to %u, no stale waiter", atomic_load(&s_inside_max), atomic_load(&s_sem));
    // After concurrent random-timeout waits racing SignalToAddress, modify-by-waiting-count must still see 0 waiters (+1)
    CHECK(sv(0x35, (uint64_t)&s_sem, 2, 2, (uint64_t)-1) == 0 && atomic_load(&s_sem) == 3,
          "modify-by-waiting-count after timeout/wake races sees no stale waiter (value %u)", atomic_load(&s_sem));
}

// A watchdog thread rather than an alarm signal: the thread dump is not async-signal-safe
static void *watchdog(void *p) { sleep((unsigned)(uintptr_t)p); printf("[RED] FAIL: t_sync timed out; thread dump on stderr\n"); svc_thread_dump(); _exit(1); }
int main(void) {
    const char *e = getenv("T_SYNC_SECS"); int secs = e ? atoi(e) : 0;
    if (secs < 0) secs = 0;
    pthread_t wd; pthread_create(&wd, NULL, watchdog, (void *)(uintptr_t)(30 + secs));
    setenv("DM_PREEMPT", "0", 1); setvbuf(stdout, NULL, _IOLBF, 0);
    svc_thread_main_init();
    test_priority_order();
    test_wake_one_all();
    test_cv_to_lock();
    test_signal_arith();
    test_stress(secs);
    int handles = 0, live = 0, objects = 0; thr_counts(&handles, &live, &objects);
    CHECK(handles == 1 && live == 1 && objects == 1, "all worker threads and handles reclaimed (handles=%d live=%d objects=%d)", handles, live, objects);
    printf(g_fail ? "[RED] t_sync: %d of %d checks failed\n" : "t_sync: all %d checks passed\n", g_fail ? g_fail : g_pass, g_pass + g_fail);
    fflush(stdout); _exit(g_fail != 0);
}
