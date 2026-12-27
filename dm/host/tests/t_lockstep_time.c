// Lockstep (DM_LOCKSTEP=1) and the steady clock read through the time HLE (hle_time.c): under lockstep the steady clock follows the guest clock (fixed_mono_ns), and the guest
// clock moves only through the run order, so a guest read of it must take part in the run order as a read of the system counter does (guest_clock_read_wait →
// hle_thread.c dm_thread_clock_read: 2 µs a read before the first present, and every 64th read of a busy wait polls for time and hands the turn on). Otherwise a game thread
// that waits for time by polling it (Ocarina of Time, SDK 22, through the C library's monotonic clock: GetStandardSteadyClockCurrentTimespec) holds the turn and reads the
// same time for good. Checked:
// - each of the four steady-clock entries (GetStandardSteadyClockCurrentTimespec, StandardSteadyClock::GetCurrentTimePoint, GetStandardSteadyClockCurrentTimePoint,
//   StandardSteadyClock::now) counts as a guest clock read under lockstep: dm_clock_reads advances (guest_clock_read_wait) or the guest clock moves (dm_thread_clock_read);
//   with lockstep off neither happens, as on main;
// - the main thread, on turn, polls the monotonic clock until it has moved 1 ms of guest time: it must come back (a watchdog fails the check after 3 s and ends the run with
//   its summary), and another game thread queued for its turn must have had turns meanwhile. With lockstep off the poll ends on host time.
// The thread layer is the real one with t_condvar_stub.c's lockstep guest clock; guest_clock_read_wait is the test's stand-in for hle_os.c's (it counts the read and calls the
// lockstep hook, as hle_os.c does; the suspension wait is left out). Each mode runs in its own process: lockstep off in a child, on in the parent
#include "../hle_thread.c"
#include "../hle.h"
#undef HLE_FORCE
#define HLE_FORCE(mangled, why, ret, cname, ...) static ret cname(__VA_ARGS__)
#include "../hle_time.c"
#include <assert.h>
#include <sys/wait.h>
#include <unistd.h>

extern _Atomic uint64_t t_guest_clock;   // t_condvar_stub.c
void guest_clock_read_wait(void) { dm_clock_reads++; if (dm_lockstep()) dm_thread_clock_read(); }   // hle_os.c's, without the suspension wait

static int checks, fails, ls;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s%s (line %d)\n", ls ? "" : "lockstep off: ", msg, __LINE__); } \
                           else fprintf(stderr, "ok: %s%s\n", ls ? "" : "lockstep off: ", msg); } while (0)
static const char *CHK_SPIN = "under lockstep a steady-clock read through the time HLE takes part in the run order";

static _Atomic int wd_armed; static _Atomic uint64_t wd_polls, peer_turns;
static void *watchdog(void *arg) {
    (void)arg;
    while (!atomic_load(&wd_armed)) usleep(10000);
    for (int i = 0; i < 300 && atomic_load(&wd_armed); i++) usleep(10000);
    if (!atomic_load(&wd_armed)) return NULL;
    CHECK(0, CHK_SPIN);
    fprintf(stderr, "  (the poll of the monotonic clock has not come back in 3 s: %llu reads, guest clock %llu ns, the other thread's turns %llu)\n",
            (unsigned long long)atomic_load(&wd_polls), (unsigned long long)atomic_load(&t_guest_clock), (unsigned long long)atomic_load(&peer_turns));
    printf("lockstep steady clock: %d checks, %d failed\n", checks, fails); fflush(stdout); fflush(stderr); _exit(1);
}
// Another game thread: queued for its turn, it counts each turn and hands the turn back (a yield) until told to stop, then leaves the run order
static _Atomic int peer_stop;
static void *peer_main(void *arg) {
    thr_t *t = arg; pthread_setspecific(g_keythr, t);
    g_lock(); ls_init(&t->turn, t, t->handle); ls_acquire(&t->turn);
    while (!atomic_load(&peer_stop)) { atomic_fetch_add(&peer_turns, 1); ls_yield(&t->turn); }
    ls_release(&t->turn); g_unlock();
    return NULL;
}
static thr_t *new_thread(void) {
    thr_t *t = calloc(1, sizeof *t); assert(t);
    pthread_cond_init(&t->cv, NULL); pthread_cond_init(&t->pcv, NULL);
    t->started = t->entered = 1; t->prio = 44; t->core = 1; t->mask = 2;
    g_lock(); t->handle = h_new(O_THREAD, t); t->all = g_all; g_all = t; g_unlock();
    return t;
}
static int64_t mono_ns(void) { int64_t ts[2]; h_time_MonoTimespec(ts); return ts[0] * 1000000000 + ts[1]; }

static void run_case(void) {
    unsetenv("DM_FIXED_TIME"); setenv("DM_PREEMPT", "0", 1);
    svc_thread_main_init();
    thr_t *me = pthread_getspecific(g_keythr); assert(me && (ls ? g_ls_on && g_ls_holder == &me->turn : !g_ls_on));
    // each entry once: does it count as a guest clock read?
    static const char *names[4] = {"GetStandardSteadyClockCurrentTimespec", "StandardSteadyClock::GetCurrentTimePoint", "GetStandardSteadyClockCurrentTimePoint", "StandardSteadyClock::now"};
    int counted[4];
    for (int k = 0; k < 4; k++) {
        uint64_t r0 = dm_clock_reads, g0 = atomic_load(&t_guest_clock); int64_t ts[2]; uint8_t tp[24];
        if (k == 0) h_time_MonoTimespec(ts); else if (k == 1) h_time_SteadyNow(tp); else if (k == 2) h_time_SteadyNowFn(tp); else (void)h_time_SteadyClockNow();
        counted[k] = dm_clock_reads > r0 || atomic_load(&t_guest_clock) > g0;
        if (counted[k] != ls) fprintf(stderr, "  (%s: dm_clock_reads +%llu, guest clock +%llu ns)\n", names[k], (unsigned long long)(dm_clock_reads - r0), (unsigned long long)(atomic_load(&t_guest_clock) - g0));
    }
    if (ls) CHECK(counted[0] && counted[1] && counted[2] && counted[3], "under lockstep each steady-clock entry of the time HLE counts as a guest clock read");
    else CHECK(!counted[0] && !counted[1] && !counted[2] && !counted[3], "a steady-clock read through the time HLE is not counted as a guest clock read (main)");
    // a game thread polls the monotonic clock until 1 ms has gone by, while another game thread waits for its turn
    pthread_t pt = 0; thr_t *peer = NULL;
    if (ls) {
        peer = new_thread(); assert(!pthread_create(&pt, NULL, peer_main, peer));
        for (int queued = 0, i = 0; !queued && i < 2000; i++) { g_lock(); queued = peer->turn.queued; g_unlock(); if (!queued) usleep(1000); }
    }
    pthread_t wd; assert(!pthread_create(&wd, NULL, watchdog, NULL)); atomic_store(&wd_armed, 1);
    int64_t t0 = mono_ns(), t; uint64_t n = 0;
    do { t = mono_ns(); atomic_store(&wd_polls, ++n); } while (t - t0 < 1000000);
    atomic_store(&wd_armed, 0);
    if (ls) {
        uint64_t turns = atomic_load(&peer_turns);
        atomic_store(&peer_stop, 1); uint64_t y[31] = {0}; svc_thread(0x0B, y);   // a yield: the other thread sees the stop and leaves the run order
        pthread_join(pt, NULL);
        CHECK(turns > 0, CHK_SPIN);
        fprintf(stderr, "  (%llu reads for 1 ms of guest time; the other thread had %llu turns meanwhile)\n", (unsigned long long)n, (unsigned long long)turns);
    } else CHECK(1, "a poll of the monotonic clock through the time HLE ends on host time");
}

int main(void) {
    alarm(30);
    int pfd[2]; assert(!pipe(pfd));
    fflush(stdout); fflush(stderr);
    pid_t pid = fork(); assert(pid >= 0);
    if (!pid) {
        alarm(30); close(pfd[0]); unsetenv("DM_LOCKSTEP"); ls = 0;
        run_case();
        int v[2] = {checks, fails}; ssize_t w = write(pfd[1], v, sizeof v); (void)w;
        fflush(stderr); _exit(0);
    }
    close(pfd[1]);
    int v[2] = {0, 0}, st = 0; ssize_t rd = read(pfd[0], v, sizeof v); waitpid(pid, &st, 0);
    if (rd != (ssize_t)sizeof v || !WIFEXITED(st)) { checks++; fails++; fprintf(stderr, "FAIL: the lockstep-off run did not finish (status %#x)\n", st); }
    else { checks += v[0]; fails += v[1]; }
    setenv("DM_LOCKSTEP", "1", 1); ls = 1;
    run_case();
    printf("lockstep steady clock: %d checks, %d failed\n", checks, fails);
    fflush(stdout); fflush(stderr);
    _exit(fails != 0);
}
