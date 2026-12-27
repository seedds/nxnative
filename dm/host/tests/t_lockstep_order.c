// Lockstep's run order (DM_LOCKSTEP=1, hle_thread.c "Lockstep") against Horizon's scheduling and its own fixed points:
// - 19: a thread that wakes a higher-priority thread pinned to its own core hands the turn to it before it runs on (main's same-core handoff, docs/reference/threads.md); a woken
//   thread on another core waits for its turn while the waker runs on. With lockstep off main's handoff holds the waker until the woken thread blocks.
// - 20: the turn goes round six cores (Switch 2 titles use cores 4 and 5): threads on cores 0, 4 and 5 each get their core's slot in the rotation, not ordered by priority
//   against each other as cores 4 and 5 would be if they shared the slots of cores 0 and 1.
// - 23: a nested native wait (dm_thread_native_wait) hands the turn on at the outermost entry and takes it back only at the outermost exit.
// - 24: a host entry (dm_lockstep_host_begin on a host thread) joins the run order only when its deadline is expired at a fixed point of the order (ls_expire), not when the
//   guest clock passes the deadline by other means (dm_thread_clock_read before the first present) and its host thread happens to look.
// - 30: after that handoff the caller resumes ahead of equal-priority threads on its core, and there is no handoff when the woken thread already ran and blocked
//   within the SVC.
// The thread layer is the real one with t_condvar_stub.c's lockstep guest clock. A step that could block for good runs under a watchdog, which fails the check after 3 s and
// ends the run with its summary. Lockstep off runs in a child process (19's neighbour), DM_LOCKSTEP=1 in this one; 20 runs first there, while the rotation's last core is
// still the start value (0)
#include "../hle_thread.c"
#include <assert.h>
#include <sys/wait.h>
#include <unistd.h>

extern _Atomic uint64_t t_guest_clock;   // t_condvar_stub.c
static int checks, fails, ls;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s%s (line %d)\n", ls ? "" : "lockstep off: ", msg, __LINE__); } \
                           else fprintf(stderr, "ok: %s%s\n", ls ? "" : "lockstep off: ", msg); } while (0)

static _Atomic int wd_armed; static const char *wd_check, *wd_what;
static void *watchdog(void *arg) {
    (void)arg;
    for (;;) {
        while (!atomic_load(&wd_armed)) usleep(10000);
        for (int i = 0; i < 300 && atomic_load(&wd_armed); i++) usleep(10000);
        if (!atomic_load(&wd_armed)) continue;
        CHECK(0, wd_check); fprintf(stderr, "  (%s has not come back in 3 s)\n", wd_what);
        printf("lockstep run order: %d checks, %d failed\n", checks, fails); fflush(stdout); fflush(stderr); _exit(1);
    }
    return NULL;
}
static void arm(const char *check, const char *what) { wd_check = check; wd_what = what; atomic_store(&wd_armed, 1); }
static void disarm(void) { atomic_store(&wd_armed, 0); }

static thr_t *new_thread(int prio, int core) {   // a game thread object; its pthread is the test's
    thr_t *t = calloc(1, sizeof *t); assert(t);
    pthread_cond_init(&t->cv, NULL); pthread_cond_init(&t->pcv, NULL);
    t->started = t->entered = 1; t->prio = prio; t->core = core; t->mask = 1ull << core;
    g_lock(); t->handle = h_new(O_THREAD, t); t->all = g_all; g_all = t; g_unlock();
    return t;
}
static int is_queued(thr_t *t) { g_lock(); int q = t->turn.queued; g_unlock(); return q; }
static int holds_turn(thr_t *t) { g_lock(); int h = g_ls_holder == &t->turn; g_unlock(); return h; }
static int wait_kind(thr_t *t) { g_lock(); int k = t->wkind; g_unlock(); return k; }
static void take_turn(thr_t *t) { g_lock(); ls_init(&t->turn, t, t->handle); ls_acquire(&t->turn); g_unlock(); }   // a game thread's start: guest code only on its turn
static void svc_yield(void) { uint64_t r[31] = {0}; svc_thread(0x0B, r); }
static void svc_exit(void) { uint64_t r[31] = {0}; svc_thread(0x0A, r); }

// ---------- 19 ----------
typedef struct { thr_t *t; uint32_t rh; _Atomic int woke; } waiter_arg;
static void *waiter_main(void *p) {
    waiter_arg *a = p; pthread_setspecific(g_keythr, a->t);
    if (ls) take_turn(a->t);
    uint64_t r[31] = {0, (uint64_t)&a->rh, 1, (uint64_t)-1}; svc_thread(0x18, r);   // WaitSynchronization on the event
    atomic_store(&a->woke, 1);
    svc_exit();
    return NULL;
}
// The main thread (priority 44, core 0) signals an event a thread of priority 30 waits on, pinned to `core`: 1 when that thread had run when SignalEvent returned
static int wake_case(int core, const char *check) {
    uint64_t ev[31] = {0}; assert(svc_thread(0x45, ev) && !ev[0]);
    waiter_arg *a = calloc(1, sizeof *a); assert(a); a->t = new_thread(30, core); a->rh = (uint32_t)ev[2];
    pthread_t th; assert(!pthread_create(&th, NULL, waiter_main, a)); pthread_detach(th);
    arm(check, "the waiter's start");
    if (ls) { while (!is_queued(a->t)) usleep(1000); svc_yield(); }   // its turn: it runs into its wait and hands the turn back
    while (wait_kind(a->t) == 0) usleep(1000);
    disarm();
    uint64_t s[31] = {ev[1]}; svc_thread(0x11, s);   // SignalEvent
    int ran = atomic_load(&a->woke);
    arm(check, "the woken thread's turn after the signal");
    while (!atomic_load(&a->woke)) { if (ls) svc_yield(); else usleep(1000); }
    disarm();
    return ran;
}
static void t_same_core_wake(void) {
    int same = wake_case(0, "a thread that wakes a higher-priority thread pinned to its own core hands the turn to it before running on");
    if (ls) {
        CHECK(same, "under lockstep a thread that wakes a higher-priority thread pinned to its own core hands the turn to it before running on");
        int other = wake_case(1, "a woken thread on another core waits for its turn while the waker runs on");
        CHECK(!other, "under lockstep a woken higher-priority thread on another core waits for its turn while the waker runs on");
    } else CHECK(same, "a thread that wakes a higher-priority thread pinned to its own core waits until it has run (main's same-core handoff)");
}

// ---------- 20 ----------
static _Atomic int order[3], norder;
typedef struct { thr_t *t; int core; } rot_arg;
static void *rot_main(void *p) {
    rot_arg *a = p; pthread_setspecific(g_keythr, a->t);
    take_turn(a->t);
    order[atomic_fetch_add(&norder, 1)] = a->core;
    svc_exit();   // hands the turn on
    return NULL;
}
static void t_six_cores(void) {
    static const int cores[3] = {0, 4, 5}, prios[3] = {30, 50, 40};
    static rot_arg a[3];
    for (int i = 0; i < 3; i++) { a[i].t = new_thread(prios[i], cores[i]); a[i].core = cores[i]; pthread_t th; assert(!pthread_create(&th, NULL, rot_main, &a[i])); pthread_detach(th); }
    for (int i = 0; i < 3; i++) while (!is_queued(a[i].t)) usleep(1000);
    arm("under lockstep the turn goes round six cores", "the main thread's sleep while three threads take their turns");
    uint64_t r[31] = {1000000}; svc_thread(0x0B, r);   // a guest sleep of 1 ms: the turn goes round the queued threads, then the clock moves to the main thread's deadline
    disarm();
    // after the main thread (core 0) the rotation goes on from core 0's next: cores 1 to 3 have nobody, then 4, 5, 0
    CHECK(atomic_load(&norder) == 3 && order[0] == 4 && order[1] == 5 && order[2] == 0, "under lockstep the turn goes round six cores");
    fprintf(stderr, "  (turns by core: %d, %d, %d)\n", order[0], order[1], order[2]);
}

// ---------- 23 ----------
static _Atomic int peer_stop;
static void *peer_main(void *p) {   // a game thread that, on turn, hands the turn back whenever anybody else is queued
    thr_t *t = p; pthread_setspecific(g_keythr, t);
    g_lock(); ls_init(&t->turn, t, t->handle); ls_acquire(&t->turn);
    while (!atomic_load(&peer_stop)) { ls_yield(&t->turn); g_unlock(); usleep(200); g_lock(); }
    ls_release(&t->turn); g_unlock();
    return NULL;
}
static void t_nested_native_wait(thr_t *me) {
    thr_t *peer = new_thread(44, 1); pthread_t th; assert(!pthread_create(&th, NULL, peer_main, peer));
    while (!is_queued(peer)) usleep(1000);
    const char *chk = "under lockstep a nested native wait hands the turn on only at the outermost exit";
    arm(chk, "a native wait's entry or exit");
    dm_thread_native_wait(1);   // the outer host wait: the turn goes to the other thread
    dm_thread_native_wait(1);   // a host wait inside it
    dm_thread_native_wait(0);   // its end: the outer wait goes on, so the turn stays where it is
    int inner = holds_turn(me);
    dm_thread_native_wait(0);   // the outer wait's end: back on turn
    int outer = holds_turn(me);
    disarm();
    CHECK(!inner && outer, chk);
    fprintf(stderr, "  (on turn after the inner exit %d, after the outer exit %d)\n", inner, outer);
    atomic_store(&peer_stop, 1);
    arm(chk, "the other thread's stop"); svc_yield(); pthread_join(th, NULL); disarm();
}

// ---------- 24 ----------
static int host_slot; static uint64_t host_gdl; static _Atomic int host_ran;
static void *host_entry(void *p) { (void)p; dm_lockstep_host_begin(host_slot, host_gdl); atomic_store(&host_ran, 1); dm_lockstep_host_end(host_slot); return NULL; }
static void t_host_entry_expiry(void) {
    uint64_t base = 0; host_slot = dm_lockstep_host_slot(&base); assert(host_slot >= 0);
    host_gdl = base + 10000;   // 10 µs of guest time on
    pthread_t th; assert(!pthread_create(&th, NULL, host_entry, NULL));
    for (int armed = 0; !armed; ) { g_lock(); armed = g_ls_host[host_slot].gtimer; g_unlock(); if (!armed) usleep(1000); }
    for (int i = 0; i < 10; i++) dm_thread_clock_read();   // 2 µs a read before the first present: the clock passes the deadline, and nothing expires it
    uint64_t g = atomic_load(&t_guest_clock);
    usleep(1500000);   // the host entry's own wait looks again within 1 s of host time
    g_lock(); int queued = g_ls_host[host_slot].queued, expired = g_ls_host[host_slot].gexp; g_unlock();
    CHECK(g > host_gdl && !expired && !queued && !atomic_load(&host_ran), "under lockstep a host entry joins the run order only when ls_expire marks its deadline");
    fprintf(stderr, "  (guest clock %llu ns past the deadline, expired %d, queued %d, ran %d)\n", (unsigned long long)(g - host_gdl), expired, queued, atomic_load(&host_ran));
    // neighbour: a fixed point of the order expires the deadline (as a present does), and the entry runs on its turn
    g_lock(); ls_expire(guest_ns()); g_unlock();
    arm("under lockstep a host entry runs once its deadline expired", "the host entry's turn");
    for (int i = 0; i < 2000 && !atomic_load(&host_ran); i++) { svc_yield(); usleep(1000); }
    pthread_join(th, NULL); disarm();
    CHECK(atomic_load(&host_ran), "under lockstep a host entry runs once its deadline expired");
}

// ---------- 30 ----------
// After the same-core handoff of 19 the caller resumes ahead of the threads of its own priority on its core, as Horizon and main's handoff do (a preempted thread stays at
// the front of its priority level). And the handoff happens only while the woken thread is still queued: one the caller woke and that ran and blocked within the same SVC
// (WaitProcessWideKeyAtomic hands the lock to a waiter and blocks the caller) has had its turn, so at the SVC's return the caller goes on, ahead of an equal it would
// otherwise queue behind.
typedef struct { thr_t *t; _Atomic int go, ran; } equal_arg;
static void *equal_main(void *p) {   // an equal-priority thread on core 0: queued for its turn once told, then notes it ran and exits
    equal_arg *a = p; pthread_setspecific(g_keythr, a->t);
    while (!atomic_load(&a->go)) usleep(200);
    take_turn(a->t); atomic_store(&a->ran, 1); svc_exit();
    return NULL;
}
static equal_arg *equal_start(void) {
    equal_arg *a = calloc(1, sizeof *a); assert(a); a->t = new_thread(44, 0);
    pthread_t th; assert(!pthread_create(&th, NULL, equal_main, a)); pthread_detach(th);
    return a;
}
static void t_handoff_resume(thr_t *me) {
    const char *chk = "after a same-core handoff the caller resumes ahead of equal-priority threads on its core";
    // the waiter of 19 (priority 30, core 0) in its wait, then an equal of the caller queued, then the wake
    uint64_t ev[31] = {0}; assert(svc_thread(0x45, ev) && !ev[0]);
    waiter_arg *w = calloc(1, sizeof *w); assert(w); w->t = new_thread(30, 0); w->rh = (uint32_t)ev[2];
    pthread_t th; assert(!pthread_create(&th, NULL, waiter_main, w)); pthread_detach(th);
    arm(chk, "the waiter's start");
    while (!is_queued(w->t)) usleep(1000);
    svc_yield(); while (wait_kind(w->t) == 0) usleep(1000);
    equal_arg *e = equal_start(); atomic_store(&e->go, 1); while (!is_queued(e->t)) usleep(1000);
    disarm();
    arm(chk, "SignalEvent");
    uint64_t s[31] = {ev[1]}; svc_thread(0x11, s);   // the woken thread runs first (19), then the caller, then the equal
    int woke = atomic_load(&w->woke), equal_first = atomic_load(&e->ran), on_turn = holds_turn(me);
    while (!atomic_load(&e->ran)) svc_yield();
    disarm();
    CHECK(woke && !equal_first && on_turn, chk);
    fprintf(stderr, "  (at the caller's return: the woken thread ran %d, the equal-priority thread ran %d, the caller on turn %d)\n", woke, equal_first, on_turn);
}
// The guard: the caller (M) holds a lock a priority-30 thread on its core (L) waits for; WaitProcessWideKeyAtomic hands L the lock (a wake that would be a same-core
// handoff) and blocks M on a key. L runs, signals the key (M becomes a lock waiter), unlocks (M is woken and queued), starts an equal of M, which queues behind M, and exits.
// M's SVC returns with L gone: no handoff, M goes on, the equal is still queued
typedef struct { thr_t *t; _Atomic uint32_t *lock, *key; uint32_t owner; equal_arg *eq; _Atomic int done; } locker_arg;
static void *locker_main(void *p) {
    locker_arg *a = p; pthread_setspecific(g_keythr, a->t);
    take_turn(a->t);
    atomic_store(a->lock, a->owner | WAITERS_BIT);
    uint64_t r[31] = {a->owner, (uint64_t)a->lock, a->t->handle}; svc_thread(0x1A, r);   // ArbitrateLock: waits for M's lock
    uint64_t k[31] = {(uint64_t)a->key, 1}; svc_thread(0x1D, k);                       // SignalProcessWideKey: M becomes a lock waiter behind it
    uint64_t u[31] = {(uint64_t)a->lock}; svc_thread(0x1B, u);                           // ArbitrateUnlock: M has the lock and is queued
    atomic_store(&a->eq->go, 1); while (!is_queued(a->eq->t)) usleep(200);           // an equal of M, queued after M
    atomic_store(&a->done, 1);
    svc_exit();
    return NULL;
}
static void t_handoff_guard(thr_t *me) {
    const char *chk = "no same-core handoff at the SVC's return when the woken thread already ran and blocked";
    static _Atomic uint32_t lock, key;
    atomic_store(&lock, me->handle); atomic_store(&key, 0);
    equal_arg *e = equal_start();
    locker_arg *a = calloc(1, sizeof *a); assert(a); a->t = new_thread(30, 0); a->lock = &lock; a->key = &key; a->owner = me->handle; a->eq = e;
    pthread_t th; assert(!pthread_create(&th, NULL, locker_main, a)); pthread_detach(th);
    arm(chk, "the lock waiter's start");
    while (!is_queued(a->t)) usleep(1000);
    svc_yield(); while (wait_kind(a->t) != 1) usleep(1000);   // its turn: it runs into ArbitrateLock and waits there
    disarm();
    arm(chk, "WaitProcessWideKeyAtomic");
    uint64_t r[31] = {(uint64_t)&lock, (uint64_t)&key, me->handle, (uint64_t)-1}; svc_thread(0x1C, r);
    int done = atomic_load(&a->done), equal_first = atomic_load(&e->ran), on_turn = holds_turn(me);
    while (!atomic_load(&e->ran)) svc_yield();
    disarm();
    CHECK(r[0] == 0 && done && !equal_first && on_turn, chk);
    fprintf(stderr, "  (result %#llx; at the caller's return: the lock waiter done %d, the equal-priority thread ran %d, the caller on turn %d)\n", (unsigned long long)r[0], done, equal_first, on_turn);
}

static void run_cases(void) {
    setenv("DM_PREEMPT", "0", 1);
    svc_thread_main_init();
    thr_t *me = pthread_getspecific(g_keythr); assert(me && (ls ? g_ls_on && g_ls_holder == &me->turn : !g_ls_on));
    pthread_t wd; assert(!pthread_create(&wd, NULL, watchdog, NULL)); pthread_detach(wd);
    if (ls) t_six_cores();
    t_same_core_wake();
    if (ls) { t_nested_native_wait(me); t_host_entry_expiry(); t_handoff_resume(me); t_handoff_guard(me); }
}

int main(void) {
    alarm(60);
    int pfd[2]; assert(!pipe(pfd));
    fflush(stdout); fflush(stderr);
    pid_t pid = fork(); assert(pid >= 0);
    if (!pid) {
        alarm(60); close(pfd[0]); unsetenv("DM_LOCKSTEP"); ls = 0;
        run_cases();
        int v[2] = {checks, fails}; ssize_t w = write(pfd[1], v, sizeof v); (void)w;
        fflush(stderr); _exit(0);
    }
    close(pfd[1]);
    int v[2] = {0, 0}, st = 0; ssize_t rd = read(pfd[0], v, sizeof v); waitpid(pid, &st, 0);
    if (rd != (ssize_t)sizeof v || !WIFEXITED(st)) { checks++; fails++; fprintf(stderr, "FAIL: the lockstep-off run did not finish (status %#x)\n", st); }
    else { checks += v[0]; fails += v[1]; }
    setenv("DM_LOCKSTEP", "1", 1); ls = 1;
    run_cases();
    printf("lockstep run order: %d checks, %d failed\n", checks, fails);
    fflush(stdout); fflush(stderr);
    _exit(fails != 0);
}
