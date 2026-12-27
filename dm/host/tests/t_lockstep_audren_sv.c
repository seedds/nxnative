// Lockstep (DM_LOCKSTEP=1) and the 32-bit audio renderer's thread (hle_audren_sv.c sv_render_main, audren:u for SDKs whose renderer is only a client, e.g. Pikmin 3 Deluxe): on a
// 32-bit game dm_guest_thread_spawn starts it as a host pthread registered as a guest thread, which under lockstep holds the turn from its registration (hle_thread.c
// dm_thread_register_host). Its loop renders a frame whenever the output hands a buffer back and otherwise waits on the output, which knows nothing of the turn, so it must hand
// the turn on once per frame and render on guest time, as hle_audren.c's render_main does in lockstep (dm_lockstep_host_begin per 5 ms of guest time). Observed with the
// renderer at 48 kHz, 240 samples a frame (5 ms) and an output that never hands a buffer back: under lockstep the main thread's guest sleep of 100 ms comes back (a watchdog
// fails the check after 3 s, as a held turn would block it for good) with about 20 frames rendered in it (17 to 27: the first frame's place and the NBUF buffers' start are
// left open); closing the renderer ends the thread. With lockstep off the thread is paced by the output: NBUF frames, then it waits for a buffer that never comes back.
// The thread layer is the real one (hle_thread.c, the guest clock of t_condvar_stub.c's DM_TEST_LOCKSTEP_CLOCK); the output and the 32-bit runtime are the test's. Each mode
// runs in its own process: lockstep off in a child, on in the parent
#define DM_ARM32_IMPL   // arm32.h: declarations only here; the strong g_is_arm32, arm32_alloc_aux and arm32_thread_init are below (t_condvar_stub.c keeps the weak defaults)
#include "../hle_thread.c"
#include "../hle_guestthread.c"
#undef HLE_FORCE
#define HLE_FORCE(mangled, why, ret, cname, ...) static ret cname(__VA_ARGS__)
#include "../hle_sf.c"
#include "../hle_audren_sv.c"
#include <assert.h>
#include <sys/wait.h>
#include <unistd.h>

extern _Atomic uint64_t t_guest_clock;   // t_condvar_stub.c
int g_is_arm32; uint8_t *g_guest32_base;
uint32_t arm32_alloc_aux(size_t size, size_t align) { (void)size; (void)align; return 0x100000; }
void arm32_thread_init(uint32_t stack_top32) { (void)stack_top32; }
uint32_t arm32_call(uint32_t fn_addr32, uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3) { (void)fn_addr32; (void)r0; (void)r1; (void)r2; (void)r3; abort(); }
size_t dm_audren_work_size(const uint8_t *p, uint32_t revision) { (void)p; (void)revision; return 0; }
// The output: takes every buffer and never hands one back (the sound card's pace is not the test's subject)
static int out_dummy;
void *dm_pcmout_open(int ch) { (void)ch; return &out_dummy; }
void dm_pcmout_close(void *k) { (void)k; }
void dm_pcmout_start(void *k) { (void)k; }
int dm_pcmout_append(void *k, void *b) { (void)k; (void)b; return 1; }
void *dm_pcmout_released(void *k) { (void)k; return NULL; }
void dm_pcmout_wait(void *k, int ms) { (void)k; usleep((useconds_t)ms * 1000); }

static int checks, fails, ls;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s%s (line %d)\n", ls ? "" : "lockstep off: ", msg, __LINE__); } \
                           else fprintf(stderr, "ok: %s%s\n", ls ? "" : "lockstep off: ", msg); } while (0)
static const char *CHK = "under lockstep the 32-bit audio renderer hands the turn on each frame, paced by guest time";

// A blocking step under lockstep: if it has not come back within 3 s, the check fails and the run ends with its summary
static _Atomic int wd_armed; static const char *wd_what; static sv_rnd *wd_r;
static void *watchdog(void *arg) {
    (void)arg;
    for (;;) {
        while (!atomic_load(&wd_armed)) usleep(10000);
        int i = 0; for (; i < 300 && atomic_load(&wd_armed); i++) usleep(10000);
        if (!atomic_load(&wd_armed)) continue;
        CHECK(0, CHK);
        fprintf(stderr, "  (%s has not come back in 3 s; %llu frames rendered)\n", wd_what, (unsigned long long)(wd_r ? atomic_load(&wd_r->frames) : 0));
        printf("lockstep 32-bit audio renderer: %d checks, %d failed\n", checks, fails); fflush(stdout); fflush(stderr); _exit(1);
    }
    return NULL;
}
static void guest_sleep(int64_t ns, const char *what) {   // SleepThread on the main thread, under the watchdog
    wd_what = what; atomic_store(&wd_armed, 1);
    uint64_t r[31] = {(uint64_t)ns}; svc_thread(0x0B, r);
    atomic_store(&wd_armed, 0);
}

static void run_case(void) {
    setenv("DM_PREEMPT", "0", 1);
    svc_thread_main_init();
    thr_t *me = pthread_getspecific(g_keythr); assert(me && (ls ? g_ls_on && g_ls_holder == &me->turn : !g_ls_on));
    pthread_t wd; assert(!pthread_create(&wd, NULL, watchdog, NULL));
    sv_rnd *r = calloc(1, sizeof *r); assert(r);
    pthread_mutex_init(&r->mu, NULL); r->rate = 48000; r->samples = 240; r->nmixbuf = 1; atomic_store(&r->open, 1); wd_r = r;
    g_is_arm32 = 1;
    r->thread = dm_guest_thread_spawn(sv_render_main, r, 9, 0x10000);   // as sv_open does
    if (ls) {
        uint64_t g0 = atomic_load(&t_guest_clock), f0 = atomic_load(&r->frames);
        guest_sleep(100000000, "the main thread's guest sleep of 100 ms");
        uint64_t g1 = atomic_load(&t_guest_clock), f = atomic_load(&r->frames) - f0;
        g_lock(); int on_turn = g_ls_holder == &me->turn; g_unlock();
        fprintf(stderr, "  (%llu frames rendered in %llu ms of guest time)\n", (unsigned long long)f, (unsigned long long)((g1 - g0) / 1000000));
        atomic_store(&r->open, 0);
        guest_sleep(20000000, "the main thread's guest sleep after the renderer closed");
        CHECK(on_turn && g1 - g0 >= 100000000 && f >= 17 && f <= 27, CHK);
    } else {
        usleep(200000);
        uint64_t f = atomic_load(&r->frames);
        CHECK(f == NBUF, "the 32-bit audio renderer is paced by the output: NBUF frames, then it waits for a buffer back");
        fprintf(stderr, "  (%llu frames rendered in 200 ms of host time)\n", (unsigned long long)f);
        atomic_store(&r->open, 0);
    }
    dm_guest_thread_join(r->thread);   // the thread ends once it sees the renderer closed
    g_is_arm32 = 0;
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
    printf("lockstep 32-bit audio renderer: %d checks, %d failed\n", checks, fails);
    fflush(stdout); fflush(stderr);
    _exit(fails != 0);
}
