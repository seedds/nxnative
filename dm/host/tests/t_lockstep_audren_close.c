// Lockstep (DM_LOCKSTEP=1) and closing the 32-bit audio renderer (hle_audren_sv.c sv_close): the game thread that closes it, on turn, clears `open` and joins the render thread
// (dm_guest_thread_join, a pthread_join), while the render thread waits for its next frame's guest-clock deadline or for the turn. Neither can come while the closing thread
// holds the turn in a host join, so the close must not depend on a guest sleep before it: here the renderer is closed right after it rendered, with no sleep between. The close
// must come back (a watchdog fails the check after 3 s and ends the run with its summary, as a join that never returns would block it for good), the render thread must have
// ended (the join returned), and the main thread must get the turn again in a later guest sleep. The renderer is started with an event (r->started, ev_r / ev_w from
// hle_new_event), so its frames run sv_render and signal the event, checked through WaitSynchronization with no timeout. With lockstep off the close returns as main's does.
// Same harness as t_lockstep_audren_sv.c: the real thread layer and renderer, the test's output (takes every buffer, hands none back) and 32-bit runtime; each mode in its own
// process (lockstep off in a child, on in the parent). Also (25): 20 renderer opens under lockstep leave the 16 host slots free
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

int g_is_arm32; uint8_t *g_guest32_base;
uint32_t arm32_alloc_aux(size_t size, size_t align) { (void)size; (void)align; return 0x100000; }
void arm32_thread_init(uint32_t stack_top32) { (void)stack_top32; }
uint32_t arm32_call(uint32_t fn_addr32, uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3) { (void)fn_addr32; (void)r0; (void)r1; (void)r2; (void)r3; abort(); }
size_t dm_audren_work_size(const uint8_t *p, uint32_t revision) { (void)p; (void)revision; return 0; }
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
static const char *CHK_LS = "under lockstep closing the 32-bit audio renderer returns without a prior sleep";
static const char *CHK_OFF = "closing the 32-bit audio renderer returns";

// A blocking step: if it has not come back within 3 s, the check fails and the run ends with its summary
static _Atomic int wd_armed; static const char *wd_what; static _Atomic uint64_t wd_frames;
static void *watchdog(void *arg) {
    (void)arg;
    for (;;) {
        while (!atomic_load(&wd_armed)) usleep(10000);
        for (int i = 0; i < 300 && atomic_load(&wd_armed); i++) usleep(10000);
        if (!atomic_load(&wd_armed)) continue;
        CHECK(0, ls ? CHK_LS : CHK_OFF);
        fprintf(stderr, "  (%s has not come back in 3 s; %llu frames rendered before)\n", wd_what, (unsigned long long)atomic_load(&wd_frames));
        printf("lockstep 32-bit audio renderer close: %d checks, %d failed\n", checks, fails); fflush(stdout); fflush(stderr); _exit(1);
    }
    return NULL;
}
static void arm(const char *what) { wd_what = what; atomic_store(&wd_armed, 1); }
static void disarm(void) { atomic_store(&wd_armed, 0); }
static void guest_sleep(int64_t ns) { uint64_t r[31] = {(uint64_t)ns}; svc_thread(0x0B, r); }
static int event_signalled(uint32_t h) { uint64_t r[31] = {0, (uint64_t)&h, 1, 0}; svc_thread(0x18, r); return r[0] == 0; }   // WaitSynchronization, no timeout

// 25: the audio renderers' threads are game threads (registered), whose dm_lockstep_host_begin sleeps on the guest clock and never uses a host slot; they need only the guest
// clock as their first deadline's base. The 16 host slots are shared with true host threads (the vsync thread, which gets a new slot each time a vsync event is made), so 20
// renderer opens and closes must leave them free, and a host entry must still get a slot afterwards
static void renderer_slots(void) {
    const char *chk = "the audio renderers take their guest-clock base without a host slot";
    g_lock(); int before = g_ls_nhost; g_unlock();
    for (int i = 0; i < 20; i++) {
        sv_rnd *q = calloc(1, sizeof *q); assert(q);
        pthread_mutex_init(&q->mu, NULL); q->rate = 48000; q->samples = 240; q->nmixbuf = 1; atomic_store(&q->open, 1);
        q->thread = dm_guest_thread_spawn(sv_render_main, q, 9, 0x10000);
        arm("a renderer open's guest sleep"); guest_sleep(10000000); disarm();
        arm("a renderer close"); sv_close(q); disarm();
    }
    g_lock(); int used = g_ls_nhost - before; g_unlock();
    uint64_t base = 0; int slot = dm_lockstep_host_slot(&base);
    CHECK(used == 0 && slot >= 0, chk);
    fprintf(stderr, "  (20 renderer opens took %d host slot(s); a host entry afterwards got slot %d)\n", used, slot);
}
static void run_case(void) {
    setenv("DM_PREEMPT", "0", 1);
    svc_thread_main_init();
    thr_t *me = pthread_getspecific(g_keythr); assert(me && (ls ? g_ls_on && g_ls_holder == &me->turn : !g_ls_on));
    pthread_t wd; assert(!pthread_create(&wd, NULL, watchdog, NULL));
    sv_rnd *r = calloc(1, sizeof *r); assert(r);
    pthread_mutex_init(&r->mu, NULL); r->rate = 48000; r->samples = 240; r->nmixbuf = 1; r->started = 1; r->ev_r = hle_new_event(&r->ev_w); atomic_store(&r->open, 1);
    g_is_arm32 = 1;
    r->thread = dm_guest_thread_spawn(sv_render_main, r, 9, 0x10000);   // as sv_open does
    if (ls) { arm("the main thread's guest sleep of 30 ms"); guest_sleep(30000000); disarm(); }   // a few frames on guest time
    else usleep(200000);
    uint64_t frames = atomic_load(&r->frames); wd_frames = frames;
    int signalled = event_signalled(r->ev_r);
    arm("sv_close"); sv_close(r); disarm();   // straight after rendering: no guest sleep before the join (sv_close frees r)
    if (ls) {
        arm("the main thread's guest sleep after the close"); guest_sleep(10000000); disarm();
        g_lock(); int on_turn = g_ls_holder == &me->turn; g_unlock();
        CHECK(frames >= 4 && signalled && on_turn, CHK_LS);
    } else CHECK(frames == NBUF && signalled, CHK_OFF);
    fprintf(stderr, "  (%llu frames rendered before the close, the renderer's event %s)\n", (unsigned long long)frames, signalled ? "signalled" : "not signalled");
    if (ls) renderer_slots();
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
    printf("lockstep 32-bit audio renderer close: %d checks, %d failed\n", checks, fails);
    fflush(stdout); fflush(stderr);
    _exit(fails != 0);
}
