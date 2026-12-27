// Lockstep (DM_LOCKSTEP=1, hle_thread.c "Lockstep") against the host-timed paths of the thread layer: under lockstep a game thread on turn must not let host time decide what it
// does next, so a contended lock hands the turn on instead of polling the word on host time (lock_spin), a sleep under 100 µs waits on the guest clock (not the direct nanosleep),
// a tight clock poll never backs off into a host sleep (dm_clock_poll), a guest yield never reaches the host scheduler (yield_cpu), and a 32-bit guest thread runs its first
// instruction only on its turn (thread_main's guest32 entry), also one the host spawns (dm_guest_thread_spawn: the audio renderer's thread). Each case runs twice, in two processes, since lockstep is chosen once per process (svc_thread_main_init): with
// DM_LOCKSTEP=1 and without it, where main's behaviour is checked (the poll, the short nanosleep, the back-off, thread_switch, the thread running at once), so no check passes against
// code that takes the lockstep branch in both. Host sleeps and host yields are counted by wrappers around nanosleep, sched_yield and thread_switch, per thread, and the guest clock
// is the test's own (t_condvar_stub.c DM_TEST_LOCKSTEP_CLOCK: it moves only when lockstep's run order moves it). The 32-bit runtime is the test's (built with DM_ARM32_IMPL: strong
// g_is_arm32, arm32_thread_init and arm32_call here, the weak defaults of arm32.h elsewhere).
#define DM_ARM32_IMPL   // arm32.h: declarations only in this file; the strong g_is_arm32, arm32_thread_init and arm32_call are below (t_condvar_stub.c keeps the weak defaults)
#include <time.h>
#include <sched.h>
#include <pthread.h>
#include <mach/mach.h>
#include <mach/thread_switch.h>
static int t_nanosleep(const struct timespec *rq, struct timespec *rm);
static int t_sched_yield(void);
static kern_return_t t_thread_switch(mach_port_name_t port, int option, mach_msg_timeout_t ms);
#define nanosleep t_nanosleep
#define sched_yield t_sched_yield
#define thread_switch t_thread_switch
#include "../hle_thread.c"
#undef nanosleep
#undef sched_yield
#undef thread_switch
#include "../hle_guestthread.c"   // dm_guest_thread_spawn: on a 32-bit game a host-created pthread registered as a guest thread (case 8)
#include <assert.h>
#include <sys/wait.h>
#include <unistd.h>

// Host sleeps and yields of the calling thread
static __thread unsigned n_sleep, n_hostyield; static __thread int64_t last_sleep_ns;
static int t_nanosleep(const struct timespec *rq, struct timespec *rm) { n_sleep++; last_sleep_ns = (int64_t)rq->tv_sec * 1000000000 + rq->tv_nsec; return nanosleep(rq, rm); }
static int t_sched_yield(void) { n_hostyield++; return sched_yield(); }
static kern_return_t t_thread_switch(mach_port_name_t port, int option, mach_msg_timeout_t ms) { n_hostyield++; return thread_switch(port, option, ms); }

extern _Atomic uint64_t t_guest_clock;
static int checks, fails, ls;   // ls: this process runs with DM_LOCKSTEP=1
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s%s (line %d)\n", ls ? "" : "lockstep off: ", msg, __LINE__); } \
                           else fprintf(stderr, "ok: %s%s\n", ls ? "" : "lockstep off: ", msg); } while (0)

static thr_t *new_thread(void) {   // a guest thread object that never runs (an owner of a lock word)
    thr_t *t = calloc(1, sizeof *t); assert(t);
    pthread_cond_init(&t->cv, NULL); pthread_cond_init(&t->pcv, NULL);
    t->started = t->entered = 1; t->prio = 44; t->core = 1; t->mask = 7;
    g_lock(); t->handle = h_new(O_THREAD, t); t->all = g_all; g_all = t; g_unlock();
    return t;
}
static int wait_kind(thr_t *t) { g_lock(); int k = t->wkind; g_unlock(); return k; }

// ---------- 1: a contended ArbitrateLock ----------
// The caller (the main thread, on turn under lockstep) waits behind an owner that never runs; a host thread releases the lock through ArbitrateUnlock once the caller is a waiter
// (wait kind 1), so a poll before the wait always runs out (20 µs, DM_LOCK_SPIN's default) and counts in nlspin_lost. Under lockstep the owner cannot run while the caller
// holds the turn, so polling is host time spent for nothing and its lost/skip counters then decide which later waits poll. The unlocker also notes whether the caller still
// held the turn while it waited.
typedef struct { thr_t *waiter; uint64_t addr; int held_while_waiting; } unlock_arg;
static void *unlocker(void *p) {
    unlock_arg *u = p;
    for (int i = 0; i < 20000 && wait_kind(u->waiter) != 1; i++) usleep(100);
    g_lock(); u->held_while_waiting = g_ls_holder == &u->waiter->turn; g_unlock();
    uint64_t r[31] = {u->addr}; svc_thread(0x1B, r);
    return NULL;
}
static uint64_t lock_polls(thr_t *t) { return atomic_load(&t->nlspin) + atomic_load(&t->nlspin_lost); }
// One ArbitrateLock of me behind owner: 1 when it got the lock (result 0, the word handed to it); *polls = the polls it made; *held = it held the turn while it waited
static int lock_round(thr_t *me, thr_t *owner, uint64_t *polls, int *held) {
    static _Atomic uint32_t words[4]; static int n; assert(n < 4);
    _Atomic uint32_t *w = &words[n++]; atomic_store(w, owner->handle | WAITERS_BIT);
    uint64_t p0 = lock_polls(me);
    unlock_arg u = {me, (uint64_t)w, -1}; pthread_t th; assert(!pthread_create(&th, NULL, unlocker, &u));
    uint64_t r[31] = {owner->handle, (uint64_t)w, me->handle}; svc_thread(0x1A, r);
    pthread_join(th, NULL);
    *polls = lock_polls(me) - p0; *held = u.held_while_waiting;
    return r[0] == 0 && atomic_load(w) == me->handle;
}
static void t_contended_lock(thr_t *me) {
    thr_t *owner = new_thread();   // before the rounds: a new handle changes g_thr_epoch, which voids what the caller noted
    uint64_t polls; int held;
    int got = lock_round(me, owner, &polls, &held);   // the first wait behind this owner notes it (lock_spin_note): the next may poll
    CHECK(got, "a contended ArbitrateLock gets the lock once ArbitrateUnlock hands it over");
    // The note the next wait polls by, made here if the first wait did not make it (at HEAD it does): so the next wait polls unless lockstep keeps it from polling
    g_lock(); struct lspin *e = lock_spin_find(me, owner->handle);
    if (!e || e->epoch != atomic_load(&g_thr_epoch)) lock_spin_note(me, owner, owner->handle);
    e = lock_spin_find(me, owner->handle); int noted = e && e->epoch == atomic_load(&g_thr_epoch) && !e->skip; g_unlock();
    if (!ls) assert(noted && g_lock_spin_ns == 20000);   // the neighbour's poll needs both; under lockstep a fix may drop either (no note, or no poll length), and the check below holds either way
    got = lock_round(me, owner, &polls, &held);
    if (ls) {
        CHECK(got && polls == 0 && held == 0, "a contended guest lock under lockstep hands the turn instead of polling");
        if (polls) fprintf(stderr, "  (%llu poll(s) of the lock word before the wait, nlspin_lost %llu)\n", (unsigned long long)polls, (unsigned long long)atomic_load(&me->nlspin_lost));
    } else CHECK(got && polls == 1, "the second contended wait behind the same owner polls the word first (DM_LOCK_SPIN default)");
}

// ---------- 2: sleeps under 100 µs ----------
// SleepThread(20,000 ns) (Switch 2 EPD's barrier sleep) and a host hook's dm_guest_sleep_ns(50,000): with lockstep off, one direct nanosleep of that length (main's short path);
// under lockstep the thread sleeps on the guest clock, which moves by exactly the sleep (nobody else is queued, so the clock moves to its deadline), with no host sleep
static void t_short_sleep(thr_t *me) {
    (void)me;
    uint64_t g0 = atomic_load(&t_guest_clock); unsigned s0 = n_sleep; last_sleep_ns = 0;
    uint64_t r[31] = {20000}; svc_thread(0x0B, r);
    uint64_t g1 = atomic_load(&t_guest_clock); unsigned s1 = n_sleep; int64_t l1 = last_sleep_ns;
    if (ls) CHECK(g1 == g0 + 20000 && s1 == s0, "a sleep under 100 µs waits on the guest clock under lockstep");
    else CHECK(g1 == g0 && s1 == s0 + 1 && l1 == 20000, "SleepThread(20000) is one direct nanosleep of 20000 ns, the guest clock untouched");
    if (ls && (g1 != g0 + 20000 || s1 != s0)) fprintf(stderr, "  (guest clock moved %llu ns, %u host sleep(s))\n", (unsigned long long)(g1 - g0), s1 - s0);
    g0 = atomic_load(&t_guest_clock); s0 = n_sleep; last_sleep_ns = 0;
    dm_guest_sleep_ns(50000);
    g1 = atomic_load(&t_guest_clock); s1 = n_sleep; l1 = last_sleep_ns;
    if (ls) CHECK(g1 == g0 + 50000 && s1 == s0, "a host hook's sleep under 100 µs waits on the guest clock under lockstep");
    else CHECK(g1 == g0 && s1 == s0 + 1 && l1 == 50000, "a host hook's dm_guest_sleep_ns(50000) is one direct nanosleep of 50000 ns");
}

// ---------- 3: a tight clock poll ----------
// dm_clock_poll called at one site with identical registers (a guest loop reading the counter with no SVC): with lockstep and DM_DETCLOCK off it backs off after CLK_POLL_MIN
// polls into a host sleep (nclkyield, nbackoff, a nanosleep). The test's dm_detclock_enabled() answers 0 (t_condvar_stub.c), so the lockstep run reaches the back-off decision
// too (in the host lockstep turns DM_DETCLOCK on, which skips it): there it may yield the turn but never sleep on host time. Consecutive polls must come within CLK_POLL_GAP_NS
// of host time, so the driver polls until the first back-off or 100,000 polls
static void t_clock_poll(thr_t *me) {
    uint64_t regs[32] = {0}; for (int i = 19; i <= 28; i++) regs[i] = 0x1000 + (uint64_t)i; regs[29] = 0x7000;
    uint64_t y0 = me->nclkyield, b0 = me->nbackoff; unsigned s0 = n_sleep; int n = 0;
    for (; n < 100000 && me->nclkyield == y0; n++) dm_clock_poll(0x4242, regs);
    uint64_t dy = me->nclkyield - y0, db = me->nbackoff - b0; unsigned ds = n_sleep - s0;
    if (ls) {
        g_lock(); int on_turn = g_ls_holder == &me->turn; g_unlock();
        CHECK(db == 0 && ds == 0 && on_turn, "a clock-poll back-off under lockstep yields the turn, never sleeps on host time");
        fprintf(stderr, "  (%d polls, %llu clock yield(s), %llu back-off sleep(s), %u host sleep(s))\n", n, (unsigned long long)dy, (unsigned long long)db, ds);
    } else CHECK(dy > 0 && db > 0 && ds > 0, "a tight clock poll backs off into a host sleep after CLK_POLL_MIN polls");
}

// ---------- 4: guest yields ----------
// SleepThread(0 / -1 / -2) six times with the same registers: with lockstep off, a run of yields with no progress goes to the host scheduler (yield_cpu: thread_switch, or
// sched_yield with DM_YIELD_PRI=0); under lockstep every yield hands the turn on (nyield counts each) and none reaches the host scheduler
static void t_yield(thr_t *me) {
    uint64_t y0 = me->nyield; unsigned h0 = n_hostyield;
    static const int64_t kinds[6] = {0, -1, -2, 0, -1, -2};
    for (int k = 0; k < 6; k++) { uint64_t r[31] = {(uint64_t)kinds[k]}; for (int i = 19; i <= 28; i++) r[i] = 0x2000 + (uint64_t)i; svc_thread(0x0B, r); }
    uint64_t dy = me->nyield - y0; unsigned dh = n_hostyield - h0;
    if (ls) CHECK(dy == 6 && dh == 0, "a guest yield under lockstep never reaches yield_cpu");
    else CHECK(dy == 6 && dh > 0, "guest yields with no progress reach the host scheduler (yield_cpu)");
    if (ls && dh) fprintf(stderr, "  (%u host yield(s))\n", dh);
}

// ---------- 7: a 32-bit guest thread's entry ----------
// CreateThread + StartThread of a guest thread in a 32-bit game (g_is_arm32): thread_main sets up the AArch32 context (arm32_thread_init) and calls the entry (arm32_call), which
// here notes whether its thread holds the turn and exits it (ExitThread). With lockstep off the thread runs at once; under lockstep it runs only when the main thread, on turn,
// hands the turn on (a yield), and holds the turn in both calls
int g_is_arm32; uint8_t *g_guest32_base;
static _Atomic int g32_ran, g32_init_turn = -1, g32_call_turn = -1;
static int on_turn_here(void) { thr_t *t = pthread_getspecific(g_keythr); g_lock(); int on = t && g_ls_holder == &t->turn; g_unlock(); return on; }
void arm32_thread_init(uint32_t stack_top32) { (void)stack_top32; atomic_store(&g32_init_turn, on_turn_here()); }
uint32_t arm32_call(uint32_t fn_addr32, uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3) {
    (void)fn_addr32; (void)r0; (void)r1; (void)r2; (void)r3;
    atomic_store(&g32_call_turn, on_turn_here()); atomic_store(&g32_ran, 1);
    uint64_t r[31] = {0}; svc_thread(0x0A, r);   // ExitThread: does not return
    abort();
}
static void t_guest32_entry(thr_t *me) {
    (void)me;
    g_is_arm32 = 1;
    uint64_t cr[31] = {0, 0x10000, 0, 0x200000, 44, 0}; assert(svc_thread(0x08, cr) && !cr[0]);
    uint64_t st[31] = {cr[1]}; assert(svc_thread(0x09, st) && !st[0]);
    if (ls) {
        usleep(200000);   // a thread that ignored the turn order would have run by now
        int early = atomic_load(&g32_ran);
        uint64_t y[31] = {0}; svc_thread(0x0B, y);   // a yield hands the turn on; it comes back once the guest32 thread has exited
        int ran = atomic_load(&g32_ran), init_turn = atomic_load(&g32_init_turn), call_turn = atomic_load(&g32_call_turn);
        CHECK(!early && ran && init_turn == 1 && call_turn == 1, "a guest32 thread runs only on its turn");
        if (early || !ran || init_turn != 1 || call_turn != 1) fprintf(stderr, "  (ran before the yield %d, ran %d, turn at arm32_thread_init %d, at arm32_call %d)\n", early, ran, init_turn, call_turn);
    } else {
        for (int i = 0; i < 2000 && !atomic_load(&g32_ran); i++) usleep(1000);
        CHECK(atomic_load(&g32_ran), "a guest32 thread runs at once after StartThread");
    }
    g_is_arm32 = 0;
}

// ---------- 8: a guest32 thread the host spawns ----------
// On a 32-bit game dm_guest_thread_spawn (the audio renderer's render_main, hle_audren_sv.c's sv_render_main) starts a plain pthread, which registers itself as a guest thread
// (dm_thread_register_host: a handle from h_new), takes guest memory for its stack (arm32_alloc_aux) and sets up its AArch32 context before it runs its function. Under lockstep
// it must do that on its turn, queued at the spawn point: otherwise its handle number and its aux allocation interleave with the spawning thread's own calls at host-chosen
// moments. Observed: whether it registered before the main thread (on turn) handed the turn on, the order of its handle against a handle the main thread takes after the spawn
// (handles are the lowest free slot: with none freed, in the order taken), and whether it held the turn in arm32_alloc_aux (the call right after h_new). Its function notes its
// handle and exits (ExitThread), which hands the turn back. With lockstep off it registers and runs at once
static _Atomic int sp_ran, sp_turn_at_aux = -1; static _Atomic uint32_t sp_handle;
uint32_t arm32_alloc_aux(size_t size, size_t align) { (void)size; (void)align; atomic_store(&sp_turn_at_aux, on_turn_here()); return 0x100000; }
static void spawned_fn(void *arg) {
    (void)arg; thr_t *t = pthread_getspecific(g_keythr);
    atomic_store(&sp_handle, t ? t->handle : 0); atomic_store(&sp_ran, 1);
    uint64_t r[31] = {0}; svc_thread(0x0A, r);   // ExitThread: does not return
}
static void t_spawn32(thr_t *me) {
    (void)me;
    g_is_arm32 = 1;
    dm_guest_thread_spawn(spawned_fn, NULL, 44, 0x10000);
    if (ls) {
        usleep(200000);   // a thread that ignored the turn order would have registered by now
        int early = atomic_load(&sp_ran);
        uint64_t ev[31] = {0}; assert(svc_thread(0x45, ev) && !ev[0]);   // CreateEvent: handles the main thread takes after the spawn, before it hands the turn on
        uint32_t evh = (uint32_t)(ev[1] > ev[2] ? ev[1] : ev[2]);
        uint64_t y[31] = {0}; svc_thread(0x0B, y);   // a yield hands the turn on
        for (int i = 0; i < 2000 && !atomic_load(&sp_ran); i++) usleep(1000);
        uint32_t sh = atomic_load(&sp_handle); int at_aux = atomic_load(&sp_turn_at_aux);
        CHECK(!early && atomic_load(&sp_ran) && sh > evh && at_aux == 1, "a guest32 thread the host spawns takes its turn before it gets a handle");
        if (early || sh <= evh || at_aux != 1) fprintf(stderr, "  (registered before the yield %d, its handle %#x, the main thread's later handles up to %#x, turn at arm32_alloc_aux %d)\n", early, sh, evh, at_aux);
    } else {
        for (int i = 0; i < 2000 && !atomic_load(&sp_ran); i++) usleep(1000);
        CHECK(atomic_load(&sp_ran) && atomic_load(&sp_handle) && atomic_load(&sp_turn_at_aux) == 0, "a guest32 thread the host spawns registers and runs at once");
    }
    g_is_arm32 = 0;
}

// ---------- 10: a host-started 32-bit function that returns ----------
// Under lockstep the host-spawned 32-bit thread holds the turn from its registration into its function (case 8). The audio renderer's thread returns from its function when the
// renderer closes, without ExitThread: host_pt_tramp then hands the turn on (dm_thread_host_done). Without that, the turn stays with a pthread that has ended and every game
// thread waits for it for good. The main thread hands the turn on (a yield); the spawned function returns at once; the main thread must get the turn back. A missing release
// would block the yield forever, so a watchdog thread fails the check (and ends the run with its summary) if the yield has not returned within 3 s
static _Atomic int rt_ran, rt_back; static int rt_watch_ls;
static void *rt_watchdog(void *arg) {
    (void)arg;
    for (int i = 0; i < 300 && !atomic_load(&rt_back); i++) usleep(10000);
    if (atomic_load(&rt_back)) return NULL;
    ls = rt_watch_ls; CHECK(0, "a 32-bit host-started function's return hands the turn back");
    fprintf(stderr, "  (the function returned %d; the main thread's yield has not come back in 3 s)\n", atomic_load(&rt_ran));
    printf("lockstep timing paths: %d checks, %d failed\n", checks, fails); fflush(stdout); fflush(stderr); _exit(1);
}
static void returning_fn(void *arg) { (void)arg; atomic_store(&rt_ran, 1); }   // returns: host_pt_tramp goes on with dm_thread_host_done
static void t_spawn32_return(thr_t *me) {
    (void)me;
    g_is_arm32 = 1;
    void *h = dm_guest_thread_spawn(returning_fn, NULL, 44, 0x10000);
    if (ls) {
        rt_watch_ls = ls; pthread_t wd; assert(!pthread_create(&wd, NULL, rt_watchdog, NULL));
        uint64_t y[31] = {0}; svc_thread(0x0B, y);   // a yield hands the turn on: the spawned thread registers, runs, returns
        for (int i = 0; i < 2000 && !atomic_load(&rt_ran); i++) { uint64_t z[31] = {0}; svc_thread(0x0B, z); usleep(1000); }
        atomic_store(&rt_back, 1); pthread_join(wd, NULL);
        g_lock(); int on_turn = g_ls_holder == &me->turn; g_unlock();
        CHECK(atomic_load(&rt_ran) && on_turn, "a 32-bit host-started function's return hands the turn back");
    } else {
        for (int i = 0; i < 2000 && !atomic_load(&rt_ran); i++) usleep(1000);
        CHECK(atomic_load(&rt_ran), "a 32-bit host-started function runs and returns at once");
    }
    dm_guest_thread_join(h);   // the pthread has ended (its function returned)
    g_is_arm32 = 0;
}

static void run_cases(void) {
    unsetenv("DM_LOCK_SPIN"); unsetenv("DM_YIELD_BACKOFF"); unsetenv("DM_YIELD_CLOCK"); unsetenv("DM_YIELD_PRI"); setenv("DM_PREEMPT", "0", 1);
    svc_thread_main_init();
    thr_t *me = pthread_getspecific(g_keythr); assert(me);
    assert(ls ? (g_ls_on && g_ls_holder == &me->turn) : !g_ls_on);
    t_contended_lock(me);
    t_short_sleep(me);
    t_clock_poll(me);
    t_yield(me);
    t_guest32_entry(me);
    t_spawn32(me);
    t_spawn32_return(me);
}

int main(void) {
    alarm(30);
    // Lockstep off in a child process (main's behaviour), on in this one; the child's counts come back through a pipe
    int pfd[2]; assert(!pipe(pfd));
    fflush(stdout); fflush(stderr);
    pid_t pid = fork(); assert(pid >= 0);
    if (!pid) {
        alarm(30); close(pfd[0]); unsetenv("DM_LOCKSTEP"); ls = 0;   // (an alarm is not inherited across fork)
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
    printf("lockstep timing paths: %d checks, %d failed\n", checks, fails);
    fflush(stdout); fflush(stderr);
    _exit(fails != 0);   // the guest32 thread's pthread may still be in its exit; nothing here needs atexit
}
