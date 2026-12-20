// An acquire thread that holds its frame's time-constraint policy and then stops acquiring must not keep that policy for whatever it runs next (GitHub issue #1859). rt_retire acts
// only for another acquire thread and counts presented frames, which stand still when the game's only acquire thread goes off to one long piece of CPU work. As t_rt_comp: the real
// acquire path (hle_nvn.c rt_acquire), with only the thread's CPU clock and the policy calls replaced, so the test never gets a real-time policy. The host's timer is left out and the
// check it runs is called here at chosen times from another thread, so no result depends on how this machine schedules
#define RT_STALL_NO_TIMER
#include <time.h>
#include <pthread.h>
#include <unistd.h>
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <mach/thread_policy.h>
static _Thread_local uint64_t test_cpu;
static _Atomic unsigned test_policy_calls;        // time-constraint declarations, each made on the declaring thread itself
static _Atomic unsigned test_standard_other;      // standard policies set on a thread from another thread
static _Atomic unsigned test_standard_port_ok;    // of them, on the acquire thread's port
static _Atomic unsigned test_importance;          // a precedence policy set from another thread, with its importance
static _Thread_local double test_last_comp_ms;    // last time-constraint computation declared on this thread
static mach_port_t test_acquire_port;
static mach_port_t test_expected_std_port;
static uint64_t test_clock_gettime_nsec_np(clockid_t clock) { return clock == CLOCK_THREAD_CPUTIME_ID ? test_cpu : clock_gettime_nsec_np(clock); }
static kern_return_t test_thread_policy_set(thread_act_t thread, thread_policy_flavor_t flavor, thread_policy_t policy, mach_msg_type_number_t count) {
    if (flavor == THREAD_STANDARD_POLICY && thread != pthread_mach_thread_np(pthread_self())) { test_standard_other++; if (thread == test_expected_std_port) test_standard_port_ok++; return KERN_SUCCESS; }
    if (flavor == THREAD_PRECEDENCE_POLICY && thread != pthread_mach_thread_np(pthread_self())) { test_importance = (unsigned)((thread_precedence_policy_t)policy)->importance; return KERN_SUCCESS; }
    if (thread != pthread_mach_thread_np(pthread_self()) || flavor != THREAD_TIME_CONSTRAINT_POLICY || count != THREAD_TIME_CONSTRAINT_POLICY_COUNT) return KERN_INVALID_ARGUMENT;
    mach_timebase_info_data_t tb; mach_timebase_info(&tb);
    test_last_comp_ms = (double)((thread_time_constraint_policy_t)policy)->computation * tb.numer / tb.denom / 1e6;
    test_policy_calls++;
    return KERN_SUCCESS;
}
#define clock_gettime_nsec_np test_clock_gettime_nsec_np
#define thread_policy_set test_thread_policy_set
#include "../nvn/hle_nvn.c"
#undef thread_policy_set
#undef clock_gettime_nsec_np
module_t *g_mod; int g_nmod;
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)
static void acquire(win_t *w) { int idx; CHECK(h_nvnWindowAcquireTexture((NVNwindow *)w, NULL, &idx) == NVN_WINDOW_ACQUIRE_TEXTURE_RESULT_SUCCESS, "a synthetic window acquire succeeds"); }
static void *scan_main(void *at) { rt_stall_check(*(uint64_t *)at); return NULL; }
static void scan_at(uint64_t now) { pthread_t th; pthread_create(&th, NULL, scan_main, &now); pthread_join(th, NULL); }
static void frame(win_t *w, uint64_t cpu) { test_cpu += cpu; g_frame++; acquire(w); }

// Coordination for acq==0 frame-thread stall, slot-isolation, and resume tests
static pthread_mutex_t ft_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t ft_cv = PTHREAD_COND_INITIALIZER;
static int ft_phase;   // 0=init, 1=declared&parked, 2=resume, 3=resumed
static rt_thr *ft_slot;
static mach_port_t ft_port;
static uint64_t ft_tid;
static void *frame_thread_main(void *unused) {
    (void)unused;
    void *h = nvn_rt_join("test frame thread");
    CHECK(h != NULL, "a frame thread gets a slot");
    if (!h) return NULL;
    rt_thr *t = h;
    uint64_t tid = 0; pthread_threadid_np(NULL, &tid);
    CHECK(atomic_load(&t->seen_ns) != 0, "nvn_rt_join initializes seen_ns before returning");
    test_cpu = 0;
    nvn_rt_tick(h);
    for (int i = 0; i < RT_WIN; i++) { test_cpu += 4000000; g_frame++; nvn_rt_tick(h); }
    CHECK(fabs(test_last_comp_ms - 5.0) < 0.001, "frame thread declares 1.25 x 4 ms = 5 ms");
    CHECK(atomic_load(&t->period_ns) != 0, "frame thread has declared a non-zero period");

    pthread_mutex_lock(&ft_mu);
    ft_slot = t; ft_port = pthread_mach_thread_np(pthread_self()); ft_tid = tid;
    ft_phase = 1; pthread_cond_signal(&ft_cv);
    while (ft_phase < 2) pthread_cond_wait(&ft_cv, &ft_mu);
    pthread_mutex_unlock(&ft_mu);

    // Resume after a huge simulated CPU burst during the stall: must not inflate comp or add a sample
    unsigned calls_before = atomic_load(&test_policy_calls);
    uint64_t seen_before = atomic_load(&t->seen_ns);
    test_cpu += 500000000;   // 500 ms burst during stall
    g_frame += 10;
    uint64_t f_resume = atomic_load(&g_frame);
    nvn_rt_tick(h);
    CHECK(atomic_load(&t->retired) == 0, "frame thread resume clears retired");
    CHECK(t->r.frame == f_resume && t->r.n == 0, "frame thread resume resets r.frame baseline without folding stall into RT_WIN");
    CHECK(atomic_load(&test_policy_calls) == calls_before + 1, "frame thread resume re-declares RT policy immediately");
    CHECK(fabs(test_last_comp_ms - 5.0) < 0.001, "frame thread resume keeps prior 5 ms computation");
    CHECK(atomic_load(&t->seen_ns) >= seen_before, "frame thread resume updates seen_ns");

    pthread_mutex_lock(&ft_mu);
    ft_phase = 3; pthread_cond_signal(&ft_cv);
    pthread_mutex_unlock(&ft_mu);
    return NULL;
}
static void *new_acq_main(void *unused) {
    (void)unused;
    win_t w = {.interval = 1};
    uint64_t tid = 0; pthread_threadid_np(NULL, &tid);
    acquire(&w);
    rt_thr *mine = NULL;
    for (int i = 0; i < atomic_load(&g_rtt_n); i++) if (g_rtt[i].acq && g_rtt[i].tid == tid) mine = &g_rtt[i];
    CHECK(mine != NULL && mine != ft_slot, "rt_acquire does not reuse a retired acq==0 slot");
    CHECK(ft_slot->acq == 0 && ft_slot->tid == ft_tid && !strcmp(ft_slot->name, "test frame thread"), "retired acq==0 slot stays intact");
    return NULL;
}

int main(void) {
    setenv("DM_RT", "1", 1); setenv("DM_RT_COMP", "auto", 1); setenv("DM_FPS_TARGET", "0", 1); setenv("DM_PRESENT_SNAP", "0", 1);
    nvn_present_config(60, 1);
    win_t w = {.interval = 1};
    test_acquire_port = pthread_mach_thread_np(pthread_self());
    test_expected_std_port = test_acquire_port;
    test_cpu = 1000000000;
    acquire(&w);
    CHECK(test_policy_calls == 1, "the first acquire declares the frame's time-constraint policy");
    for (int i = 0; i < 30; i++) { frame(&w, 1000000); usleep(2000); }   // frames at their pace keep it: 2 ms between acquires
    CHECK(test_standard_other == 0, "an acquire thread that keeps acquiring keeps its policy");
    uint64_t tid = 0; pthread_threadid_np(NULL, &tid); rt_thr *self = NULL;
    for (int i = 0; i < atomic_load(&g_rtt_n); i++) if (g_rtt[i].acq && g_rtt[i].tid == tid) self = &g_rtt[i];
    CHECK(self != NULL, "the acquire thread has its slot");
    if (!self) return 1;
    uint64_t seen = atomic_load(&self->seen_ns), period = atomic_load(&self->period_ns);
    // A slow game: 8 periods of 15 fps are longer than the stall time, so it keeps its policy between frames
    atomic_store(&self->period_ns, 66666667ull);
    scan_at(seen + RT_STALL_NS);
    CHECK(test_standard_other == 0, "a game at 15 fps keeps its policy through 250 ms without an acquire");
    atomic_store(&self->period_ns, period);
    scan_at(seen + RT_STALL_NS - 1);
    CHECK(test_standard_other == 0, "not before it has been away for the stall time");
    scan_at(seen + RT_STALL_NS);
    CHECK(test_standard_other == 1, "a lone acquire thread that stops acquiring is put back on the standard policy while it is still stalled, by a thread other than itself");
    CHECK(test_importance == 15, "with the priority its lost QoS gave it");
    scan_at(seen + 2 * RT_STALL_NS);
    CHECK(test_standard_other == 1, "once");
    CHECK(test_standard_port_ok == test_standard_other, "the standard policy is set on the acquire thread's own port");
    unsigned before = test_policy_calls, stalled = test_standard_other;
    acquire(&w);
    CHECK(test_policy_calls == before + 1, "its next acquire declares the policy again at once");
    for (int i = 0; i < 30; i++) { frame(&w, 1000000); usleep(2000); }
    CHECK(test_standard_other == stalled, "and it keeps the policy while it acquires again");

    // (a) acq==0 frame-thread stall retirement
    pthread_t fth;
    CHECK(!pthread_create(&fth, NULL, frame_thread_main, NULL), "start frame thread");
    pthread_mutex_lock(&ft_mu);
    while (ft_phase < 1) pthread_cond_wait(&ft_cv, &ft_mu);
    pthread_mutex_unlock(&ft_mu);
    // Keep the acquire thread fresh through both scans
    uint64_t ft_seen = atomic_load(&ft_slot->seen_ns);
    atomic_store(&self->seen_ns, ft_seen + 2 * RT_STALL_NS);
    test_expected_std_port = ft_port;
    test_importance = 0;
    unsigned std_before_ft = atomic_load(&test_standard_other);
    unsigned ok_before_ft = atomic_load(&test_standard_port_ok);
    scan_at(ft_seen + RT_STALL_NS - 1);
    CHECK(atomic_load(&test_standard_other) == std_before_ft && atomic_load(&ft_slot->retired) == 0, "acq==0 frame thread not retired before stall time");
    scan_at(ft_seen + RT_STALL_NS);
    CHECK(atomic_load(&test_standard_other) == std_before_ft + 1, "acq==0 frame thread retired to standard policy at stall time");
    CHECK(atomic_load(&test_standard_port_ok) == ok_before_ft + 1, "standard policy set on the frame thread's own port");
    CHECK(atomic_load(&test_importance) == 15, "frame thread gets importance 15 on retirement");
    CHECK(atomic_load(&ft_slot->retired) == 1 && atomic_load(&ft_slot->period_ns) == 0 && atomic_load(&ft_slot->comp_us) == 0, "frame thread retired flag set and period/comp zeroed");
    scan_at(ft_seen + 2 * RT_STALL_NS);
    CHECK(atomic_load(&test_standard_other) == std_before_ft + 1, "acq==0 frame thread retired once");

    // (c) rt_acquire must not reuse a retired acq==0 slot
    pthread_t ath;
    CHECK(!pthread_create(&ath, NULL, new_acq_main, NULL), "start second acquire thread while frame thread is retired");
    pthread_join(ath, NULL);

    // (b) acq==0 resume clears retired, resets r.frame=0, and re-declares RT policy
    pthread_mutex_lock(&ft_mu);
    ft_phase = 2; pthread_cond_signal(&ft_cv);
    while (ft_phase < 3) pthread_cond_wait(&ft_cv, &ft_mu);
    pthread_mutex_unlock(&ft_mu);
    pthread_join(fth, NULL);

    printf("t_rt_stall: %d checks, %d failed\n", checks, failed);
    return failed != 0;
}
