// Host-thread capture in DM_HITCH_DUMP (hle_thread.c hitch_host_grab / hitch_host_format):
// verifies that a blocked named host thread is captured with its name and symbolized stack,
// active guest threads and the caller itself are excluded, and idle unnamed __workq_kernreturn
// pool threads are filtered out while named and non-idle unnamed host threads are kept.
#include "../hle_thread.c"
#include <assert.h>
#include <string.h>

static pthread_mutex_t g_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_cv = PTHREAD_COND_INITIALIZER;
static int g_host_parked, g_guest_parked, g_stop;
static mach_port_t g_host_port, g_guest_port;
static uint64_t g_host_tid;

__attribute__((noinline)) void t_hitch_blocked_helper(void) {
    pthread_mutex_lock(&g_mu);
    g_host_port = pthread_mach_thread_np(pthread_self());
    assert(pthread_threadid_np(NULL, &g_host_tid) == 0 && g_host_tid != 0);
    g_host_parked = 1;
    pthread_cond_broadcast(&g_cv);
    while (!g_stop) pthread_cond_wait(&g_cv, &g_mu);
    pthread_mutex_unlock(&g_mu);
}

static void *host_worker(void *unused) {
    (void)unused;
    pthread_setname_np("t-hitch-replay");
    t_hitch_blocked_helper();
    return NULL;
}

static void *guest_worker(void *unused) {
    (void)unused;
    pthread_setname_np("t-hitch-guest");
    thr_t t;
    memset(&t, 0, sizeof t);
    t.handle = 0x1099;
    t.started = 1;
    t.mport = pthread_mach_thread_np(pthread_self());
    g_lock();
    t.all = g_all;
    g_all = &t;
    g_unlock();

    pthread_mutex_lock(&g_mu);
    g_guest_port = t.mport;
    g_guest_parked = 1;
    pthread_cond_broadcast(&g_cv);
    while (!g_stop) pthread_cond_wait(&g_cv, &g_mu);
    pthread_mutex_unlock(&g_mu);

    g_lock();
    for (thr_t **p = &g_all; *p; p = &(*p)->all) {
        if (*p == &t) { *p = t.all; break; }
    }
    g_unlock();
    return NULL;
}

typedef struct {
    hitch_host_t hh[64];
    int n;
    mach_port_t self_port;
} grab_res;

static void *dumper_thread(void *arg) {
    grab_res *r = arg;
    pthread_setname_np("t-hitch-dumper");
    r->self_port = pthread_mach_thread_np(pthread_self());
    r->n = hitch_host_grab(r->hh, 64);
    return NULL;
}

int main(void) {
    uint32_t main_h = svc_thread_main_init();
    assert(main_h);
    mach_port_t main_port = pthread_mach_thread_np(pthread_self());

    pthread_t hth, gth, dth;
    assert(pthread_create(&hth, NULL, host_worker, NULL) == 0);
    assert(pthread_create(&gth, NULL, guest_worker, NULL) == 0);

    pthread_mutex_lock(&g_mu);
    while (!g_host_parked || !g_guest_parked) pthread_cond_wait(&g_cv, &g_mu);
    pthread_mutex_unlock(&g_mu);

    // Give both parked workers a brief moment to enter pthread_cond_wait.
    { struct timespec ts = {0, 5000000}; nanosleep(&ts, NULL); }

    grab_res r;
    memset(&r, 0, sizeof r);
    assert(pthread_create(&dth, NULL, dumper_thread, &r) == 0);
    assert(pthread_join(dth, NULL) == 0);

    pthread_mutex_lock(&g_mu);
    g_stop = 1;
    pthread_cond_broadcast(&g_cv);
    pthread_mutex_unlock(&g_mu);
    assert(pthread_join(hth, NULL) == 0);
    assert(pthread_join(gth, NULL) == 0);

    int found_host = 0;
    for (int i = 0; i < r.n; i++) {
        assert(r.hh[i].port != main_port);
        assert(r.hh[i].port != g_guest_port);
        assert(r.hh[i].port != r.self_port);
        if (r.hh[i].port == g_host_port) {
            found_host = 1;
            assert(strcmp(r.hh[i].name, "t-hitch-replay") == 0);
            assert(r.hh[i].tid == g_host_tid);
            assert(r.hh[i].np >= 2);
            char line[4096], want_tid[48];
            snprintf(want_tid, sizeof want_tid, " tid=%llu at:", (unsigned long long)g_host_tid);
            assert(hitch_host_format(&r.hh[i], line, sizeof line) == 1);
            assert(strstr(line, "  host 't-hitch-replay' state ") == line);
            assert(strstr(line, want_tid) != NULL);
            assert(strstr(line, "t_hitch_blocked_helper") != NULL);
        }
    }
    assert(found_host);

    // Format filtering: unnamed idle __workq_kernreturn thread is skipped; named thread or non-idle unnamed thread is kept.
    void *wq = dlsym(RTLD_DEFAULT, "__workq_kernreturn");
    if (wq) {
        Dl_info di = {0};
        if (dladdr(wq, &di) && di.dli_sname && strcmp(di.dli_sname, "__workq_kernreturn") == 0) {
            hitch_host_t idle = {.port = 0x1234, .rs = TH_STATE_WAITING, .np = 1, .pc = {(uint64_t)(uintptr_t)wq}};
            char line[512];
            assert(hitch_host_format(&idle, line, sizeof line) == 0);

            snprintf(idle.name, sizeof idle.name, "named-worker");
            assert(hitch_host_format(&idle, line, sizeof line) == 1);
            assert(strstr(line, "  host 'named-worker' state ") == line);
        }
    }

    hitch_host_t unnamed = {.port = 0x5678, .rs = TH_STATE_RUNNING, .np = 1, .pc = {(uint64_t)(uintptr_t)t_hitch_blocked_helper}};
    char line[512];
    assert(hitch_host_format(&unnamed, line, sizeof line) == 1);
    assert(strstr(line, "  host 0x5678 state ") == line);
    assert(strstr(line, " tid=") == NULL);
    assert(strstr(line, "t_hitch_blocked_helper") != NULL);

    unnamed.tid = 9876543210ull;
    assert(hitch_host_format(&unnamed, line, sizeof line) == 1);
    assert(strstr(line, "  host 0x5678 state ") == line);
    assert(strstr(line, " tid=9876543210 at:") != NULL);
    assert(strstr(line, "t_hitch_blocked_helper") != NULL);

    puts("t_hitch_dump: ok");
    return 0;
}
