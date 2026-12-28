// The memory hle_arm32.c hands out in a 32-bit game's 4 GiB window, through the real host code: the aux pool that movie input and the system fonts share, and what each thread takes.
// Also where its system calls and counter reads enter the host: they stop while the game is suspended, and its yields back off only in a loop that waits, as a 64-bit game's.
// The guest side is HLE slots: a guest thread's entry is the address of a take-over the test defines, so CreateThread, thread_main, arm32_thread_init, arm32_call and ExitThread are the host's own.
// Each case runs in a process of its own, because the host ends the game (FATAL, abort) when a pool runs out.
#define DM_ARM32_IMPL
#include "../hle.h"
#include "../arm32.h"
#include <assert.h>
#include <stdatomic.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>

pthread_key_t g_key18, g_keytls, g_keytlr, g_keygate;
_Alignas(4096) uint64_t dm_gate_top[1024];
const uint8_t dm_gate_stubs[16 * 1024];
uint32_t svc_thread_main_init(void), thr_cur_handle(void);
void guest_thread_init(void), arm32_svc_dispatch(uint32_t num, arm32_ctx_t *ctx);
void *dm_guest_thread_spawn(void (*fn)(void *), void *arg, int prio, size_t stack_size); void dm_guest_thread_join(void *tt);
int svc_thread(int num, uint64_t *regs);
uint64_t svc_dispatch(int num, uint64_t *regs) { return (uint64_t)svc_thread(num, regs); }   // hle_svc.c in the host: only thread SVCs are called here
uint64_t arm32_read_cntpct(void);
void dm_yield_top(char *out, size_t n);
Result sf_send_sync_request(uint32_t h, uint32_t *m, uint64_t size) { (void)h; (void)m; (void)size; return 0; }
uint32_t arm32_pop_notification(void) { abort(); }
// Host facilities hle_os.c (the guest clock) names and these cases do not use
module_t *g_mod; int g_nmod;
void *module_sym(module_t *m, const char *name) { (void)m; (void)name; return NULL; }
int dm_sdk_modules(module_t **out, int max) { (void)out; (void)max; return 0; }
int dm_sdk_ounce(void) { return 0; }
void crash_watch_frame(void) {}

static int g_fails, g_checks;
static _Atomic uint32_t *g_done;   // shared with the parent: how far a case got before the host ended it
#define CHECK(c, ...) do { g_checks++; int ok_ = (c); if (!ok_) g_fails++; printf("%s ", ok_ ? "✓" : "✗"); printf(__VA_ARGS__); printf("\n"); } while (0)

static void guest_start(void) {
    arm32_runtime_init(); g_is_arm32 = 1;
    guest_thread_init(); svc_thread_main_init();
    arm32_thread_init(ARM32_STACK_START + 0x00400000u);   // main.c guest_main
}

// ---- The aux pool: movie input and system fonts ----
enum { FONTS = 6, INPUTS = 14, INPUT = 4 << 20, PACKET = 128 << 10 };   // INPUT: hle_movie.c MD_INCAP; PACKET: what the movie player writes at the start of each input buffer
static const uint32_t font_size[FONTS] = {2019452, 1717520, 4254288, 3782356, 1867492, 5904};   // the set dm/tools/make_shared_fonts.py makes
static uint8_t *font_host[FONTS];
HLE_FORCE("_ZN2nn2pl20GetSharedFontAddressENS0_14SharedFontTypeE", "the test's fonts", const void *, t_font_address, int type) { return font_host[type]; }
HLE_FORCE("_ZN2nn2pl17GetSharedFontSizeENS0_14SharedFontTypeE", "the test's fonts", size_t, t_font_size, int type) { return font_size[type]; }
static uint8_t *font_guest[FONTS], *input[INPUTS];
static void fonts_load(void) {   // the game asks for every system font, as its SDK call does: arm32_hle_dispatch copies each into the window
    uint32_t get = arm32_hle_register("_ZN2nn2pl20GetSharedFontAddressENS0_14SharedFontTypeE");
    for (int t = 0; t < FONTS; t++) font_guest[t] = arm32_ptr(arm32_call(get, (uint32_t)t, 0, 0, 0));
}
static void movie_open(void) {   // an H.264 decoder's 10 input buffers and its AAC decoder's 4, taken as hle_movie.c md_alloc_in takes them, with a packet in each
    for (int i = 0; i < INPUTS; i++) { input[i] = arm32_ptr(arm32_alloc_aux(INPUT, 4096)); assert(input[i]); memset(input[i], 0xC0 + i, PACKET); }
}
static void fonts_check(const char *when) {
    int bad = 0; size_t bytes = 0, all = 0;
    for (int t = 0; t < FONTS; t++) {
        size_t n = 0; for (uint32_t k = 0; k < font_size[t]; k++) n += font_guest[t][k] != font_host[t][k];
        bad += n != 0; bytes += n; all += font_size[t];
    }
    CHECK(!bad, "%s: %d of the %d system fonts damaged, %zu of their %zu bytes overwritten", when, bad, FONTS, bytes, all);
}
static void input_check(const char *when) {
    int bad = 0; size_t bytes = 0;
    for (int i = 0; i < INPUTS; i++) { size_t n = 0; for (int k = 0; k < PACKET; k++) n += input[i][k] != 0xC0 + i; bad += n != 0; bytes += n; }
    CHECK(!bad, "%s: %d of the movie's %d packets damaged, %zu bytes overwritten", when, bad, INPUTS, bytes);
}
static void fonts_make(void) {
    for (int t = 0; t < FONTS; t++) { font_host[t] = malloc(font_size[t]); assert(font_host[t]); for (uint32_t k = 0; k < font_size[t]; k++) font_host[t][k] = (uint8_t)(k * 7 + k / 251 + (uint32_t)t * 31); }
}
static void case_fonts_first(void) {
    fonts_make(); guest_start();
    fonts_load(); fonts_check("the fonts as loaded");
    movie_open(); fonts_check("a movie opened after the fonts"); input_check("the same movie");
}
static void case_movie_first(void) {
    fonts_make(); guest_start();
    movie_open(); fonts_load();
    input_check("fonts loaded while a movie is open"); fonts_check("the same fonts");
}

// ---- What a thread takes: its ThreadLocalRegion page, and a helper's guest stack ----
enum { STARTS = 5000, LIVE = 32 };   // STARTS: more than the 4,096 pages of the pool, and than the 4,095 handles
static _Atomic uint32_t g_wrong;                     // threads that did not find their region as arm32_thread_init sets it up
static _Atomic uint32_t g_live_tlr[LIVE]; static _Atomic int g_live_n, g_release; static _Atomic uint32_t g_shared_page;
static void region_check(void) {   // on the thread: a clean region with its own handle, then every byte dirtied, as the guest and its IPC messages do
    uint32_t t32 = arm32_thread_ctx()->tls32, want = thr_cur_handle(); uint8_t *t = arm32_ptr(t32);
    int ok = *(uint32_t *)(t + 0x1FC) == t32 + 0x200 && *(uint32_t *)(t + 0x110) == want && *(uint32_t *)(t + 0x200 + 0xf0) == want;
    for (int i = 0; i < 0x1000; i++) if ((i < 0x110 || i >= 0x114) && (i < 0x1F8 || i >= 0x200) && (i < 0x2f0 || i >= 0x2f4) && t[i]) ok = 0;
    if (!ok) atomic_fetch_add(&g_wrong, 1);
    memset(t, 0xA5, 0x1000);
}
static void exit_thread(void) { arm32_svc_dispatch(0x0A, arm32_thread_ctx()); abort(); }
// The guest threads' code. arg 0: a job thread that does its work and ends; arg k: one that stays, with a mark in its region, until the test lets it go
HLE_FORCE("_ZN2nn2oe28SetResumeNotificationEnabledEb", "the test's guest thread", void, t_guest_thread, uint32_t arg) {
    uint32_t t32 = arm32_thread_ctx()->tls32;
    region_check();
    if (!arg) { for (int i = 0; i < LIVE; i++) if (atomic_load(&g_live_tlr[i]) == t32) atomic_fetch_add(&g_shared_page, 1); exit_thread(); }
    _Atomic uint32_t *mark = arm32_ptr(t32); atomic_store(mark, arg);
    atomic_store(&g_live_tlr[arg - 1], t32); atomic_fetch_add(&g_live_n, 1);
    while (!atomic_load(&g_release)) usleep(1000);
    if (atomic_load(mark) != arg) atomic_fetch_add(&g_shared_page, 1);
    exit_thread();
}
static uint32_t svc32(uint32_t num, uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3, uint32_t *out1) {   // a guest SVC of the main thread, in the 32-bit register convention
    arm32_ctx_t *c = arm32_thread_ctx();
    c->r[0] = r0; c->r[1] = r1; c->r[2] = r2; c->r[3] = r3; c->r[4] = 0;
    arm32_svc_dispatch(num, c); if (out1) *out1 = c->r[1];
    return c->r[0];
}
static uint32_t thread_start(uint32_t arg, uint32_t stack_top) {
    uint32_t h = 0;
    assert(!svc32(0x08, 44, arm32_hle_register("_ZN2nn2oe28SetResumeNotificationEnabledEb"), arg, stack_top, &h));   // CreateThread
    assert(!svc32(0x09, h, 0, 0, 0, NULL));                                                                        // StartThread
    return h;
}
static void thread_join(uint32_t h, uint32_t word) {   // WaitSynchronization on its handle, then CloseHandle: nn::os::WaitThread and DestroyThread
    *(uint32_t *)arm32_ptr(word) = h;
    assert(!svc32(0x18, UINT32_MAX, word, 1, UINT32_MAX, NULL)); assert(!svc32(0x16, h, 0, 0, 0, NULL));
}
static void case_threads(void) {
    guest_start();
    enum { STACK = 16 << 10 };
    uint32_t stack = arm32_alloc_aux((LIVE + 1) * STACK, 16), word = arm32_alloc_aux(4, 4), live[LIVE];
    for (uint32_t i = 0; i < LIVE; i++) live[i] = thread_start(i + 1, stack + (i + 2) * STACK);
    while (atomic_load(&g_live_n) < LIVE) usleep(1000);
    for (int i = 0; i < STARTS; i++) { thread_join(thread_start(0, stack + STACK), word); atomic_fetch_add(g_done, 1); }
    atomic_store(&g_release, 1);
    for (int i = 0; i < LIVE; i++) thread_join(live[i], word);
    CHECK(!atomic_load(&g_wrong), "%d guest threads, one after the other: %u found something else in their region", STARTS, atomic_load(&g_wrong));
    CHECK(!atomic_load(&g_shared_page), "%d threads alive all the while: %u times another thread had the region of one of them", LIVE, atomic_load(&g_shared_page));
}
static void *ends(void *how) {   // the other ways a thread with a region ends
    guest_thread_init(); arm32_thread_init(ARM32_STACK_START + 0x1000u);
    if (how == (void *)1) pthread_exit(NULL);
    while (how) { pthread_testcancel(); usleep(100); }
    return NULL;
}
static void case_ends(void) {
    guest_start();
    for (int i = 0; i < STARTS; i++) {
        pthread_t t; assert(!pthread_create(&t, NULL, ends, (void *)(uintptr_t)(i % 3)));
        if (i % 3 == 2) pthread_cancel(t);
        pthread_join(t, NULL); atomic_fetch_add(g_done, 1);
    }
    CHECK(1, "%d host threads that return, call pthread_exit or are cancelled", STARTS);
}
static void helper(void *arg) { region_check(); *(_Atomic int *)arg += 1; }
static void case_helpers(void) {
    guest_start(); static _Atomic int ran;
    for (int i = 0; i < STARTS; i++) { dm_guest_thread_join(dm_guest_thread_spawn(helper, &ran, 9, 0x10000)); atomic_fetch_add(g_done, 1); }
    CHECK(ran == STARTS && !atomic_load(&g_wrong), "%d helper threads (an audio renderer opened and closed): %d ran, %u found something else in their region", STARTS, ran, atomic_load(&g_wrong));
}

// ---- The game suspended (guest_clock_freeze_for): its threads stop at a counter read, and for an applet or the Mac's focus pause also as a system call returns (hle.c gate_dispatch) ----
enum { COUNTER, SLEEP, IPC, DOORS };
typedef struct { int kind; _Atomic int entered, done; } door_t;
static void *door_thread(void *p) {
    door_t *d = p; guest_thread_init(); arm32_thread_init(ARM32_STACK_START + 0x1000u);
    atomic_store(&d->entered, 1);
    if (d->kind == COUNTER) arm32_read_cntpct(); else svc32(d->kind == SLEEP ? 0x0B : 0x21, 1000, 0, 0, 0, NULL);
    atomic_store(&d->done, 1); return NULL;
}
static int door_held(int reason, int kind, int want) {   // 1: a thread that comes in while the game is suspended for this reason stays until the game goes on
    door_t d = {.kind = kind}; pthread_t t;
    guest_clock_freeze_for(reason, 1);
    assert(!pthread_create(&t, NULL, door_thread, &d));
    while (!atomic_load(&d.entered)) usleep(100);
    if (want) usleep(100000); else while (!atomic_load(&d.done)) usleep(100);   // one that must not be held is waited for: main's alarm ends the case if it is
    int held = !atomic_load(&d.done);
    guest_clock_freeze_for(reason, 0); pthread_join(t, NULL); assert(atomic_load(&d.done));
    return held;
}
static _Atomic int g_frames_stop; static int g_frames, g_frames_zero;
static void *frame_thread(void *p) {   // a game's frame pacing: the time since the last frame, by the counter
    (void)p; guest_thread_init(); arm32_thread_init(ARM32_STACK_START + 0x1000u);
    for (uint64_t last = arm32_read_cntpct(); !atomic_load(&g_frames_stop); g_frames++) {
        usleep(2000); uint64_t now = arm32_read_cntpct(); g_frames_zero += now == last; last = now;
    }
    return NULL;
}
static void case_suspended(void) {
    guest_start();
    static const struct { int reason, svc; const char *name; } why[] = {
        {1, 0, "in the background"}, {3, 0, "NVN preparation"}, {4, 0, "opening the pipeline archive"}, {DM_CLOCK_APPLET, 1, "an applet that suspends the game"}, {DM_CLOCK_MAC_FOCUS, 1, "the Mac's focus pause"}};
    static const char *const word[] = {"ran on", "held"};
    for (unsigned i = 0; i < sizeof why / sizeof *why; i++) {
        int h[DOORS]; for (int k = 0; k < DOORS; k++) h[k] = door_held(why[i].reason, k, k == COUNTER || why[i].svc);
        CHECK(h[COUNTER] && h[SLEEP] == why[i].svc && h[IPC] == why[i].svc, "%s: a counter read %s, SleepThread %s, an IPC request %s (system calls: %s expected)",
              why[i].name, word[h[COUNTER]], word[h[SLEEP]], word[h[IPC]], word[why[i].svc]);
    }
    // The thread that prepares, or draws, while the game is suspended is in host work: guest code it calls back must not wait for itself
    guest_clock_freeze_for(3, 1); guest_clock_freeze_for(DM_CLOCK_MAC_FOCUS, 1); dm_host_work++;
    arm32_read_cntpct(); svc32(0x0B, 1000, 0, 0, 0, NULL);
    dm_host_work--; guest_clock_freeze_for(DM_CLOCK_MAC_FOCUS, 0); guest_clock_freeze_for(3, 0);
    CHECK(1, "a thread in host work is not held");
    pthread_t t; assert(!pthread_create(&t, NULL, frame_thread, NULL));
    usleep(50000); guest_clock_freeze_for(1, 1); usleep(200000); guest_clock_freeze_for(1, 0); usleep(50000);
    atomic_store(&g_frames_stop, 1); pthread_join(t, NULL);
    CHECK(!g_frames_zero, "0.2 s in the background: %d of a thread's %d frames measured a frame time of 0", g_frames_zero, g_frames);
}

// ---- Yields: a loop whose registers move is working and is not slowed down, one that waits sleeps at each once it has yielded for 2 ms (hle_thread.c thr_yield, poll_wait_end) ----
static uint32_t g_event_word;   // where the handle of an event that nobody signals lies
static unsigned long long backoff_sleeps(void) {   // since the last call, as the power line counts them
    char s[512]; dm_yield_top(s, sizeof s); const char *p = strstr(s, "back-off sleeps ");
    return p ? strtoull(p + 16, NULL, 10) : 0;
}
enum { YIELD = 1, POLL = 2, MOVES = 4, TICK = 8, PASSED = 16 };
// 50 ms of a guest loop whose passes yield, poll with a WaitSynchronization that times out at once, or do both. MOVES: a counter in r4; TICK: the counter value it has just read in
// r6:r7; PASSED: the time since its start in r5. → the steps that slept
static int loop_run(int kind, int *steps) {
    arm32_ctx_t *c = arm32_thread_ctx(); uint64_t t0 = now_ns(), t, v0 = kind & PASSED ? arm32_read_cntpct() : 0; int started = 0; *steps = 0;
    for (int i = 4; i <= 11; i++) c->r[i] = 7;
    for (uint32_t i = 0; (t = now_ns() - t0) < 55000000 || !*steps; i++) {
        if (!started && t >= 5000000 && i >= 8) { backoff_sleeps(); started = 1; }   // no loop sleeps in its first 2 ms, and its first steps may follow another loop's counter reads: neither counts
        if (kind & TICK) { uint64_t v = arm32_read_cntpct(); c->r[6] = (uint32_t)v; c->r[7] = (uint32_t)(v >> 32); }
        if (kind & PASSED) c->r[5] = (uint32_t)(arm32_read_cntpct() - v0);
        if (kind & MOVES) c->r[4] = i;
        if (kind & YIELD) { c->r[0] = c->r[1] = 0; arm32_svc_dispatch(0x0B, c); *steps += started; }
        if (kind & POLL) { c->r[0] = c->r[3] = 0; c->r[1] = g_event_word; c->r[2] = 1; arm32_svc_dispatch(0x18, c); *steps += started; }
    }
    return (int)backoff_sleeps();
}
static void loop_check(int kind, const char *name) {
    int steps, slept, ok, tries = 0;
    // A gap of 20 us before a poll starts the wait again, for 2 ms of polls that do not sleep, and a busy machine makes such gaps: a loop that waits is tried until it sleeps, one that works must never
    do { slept = loop_run(kind, &steps); ok = kind & MOVES ? !slept : kind & POLL ? slept > steps / 2 : slept == steps; } while (!ok && !(kind & MOVES) && ++tries < 200);
    CHECK(ok, "a loop that %s: %d in 50 ms, %d put to sleep", name, steps, slept);
}
static void case_yields(void) {
    guest_start();
    arm32_svc_dispatch(0x45, arm32_thread_ctx());   // CreateEvent
    g_event_word = arm32_alloc_aux(4, 4); *(uint32_t *)arm32_ptr(g_event_word) = arm32_thread_ctx()->r[2];
    loop_check(YIELD, "waits with yields");
    loop_check(YIELD | TICK, "waits with yields and keeps the counter value it read");
    loop_check(YIELD | PASSED, "waits with yields and keeps the time passed");
    loop_check(POLL, "waits by polling an event");
    loop_check(POLL | PASSED, "waits by polling an event and keeps the time passed");
    loop_check(YIELD | POLL | PASSED, "waits with both and keeps the time passed");
    loop_check(YIELD | MOVES, "counts on and yields");   // after the loops that read the counter: only a loop's own reads count
    loop_check(POLL | MOVES, "counts on and polls an event");
}

int main(void) {
    static const struct { const char *name; void (*fn)(void); } cases[] = {
        {"system fonts, then a movie", case_fonts_first},
        {"a movie, then system fonts", case_movie_first},
        {"guest threads", case_threads},
        {"the other ways a thread ends", case_ends},
        {"host helper threads", case_helpers},
        {"the game suspended", case_suspended},
        {"loops that yield", case_yields},
    };
    setvbuf(stdout, NULL, _IOLBF, 0);
    if (pthread_key_create(&g_key18, NULL) || pthread_key_create(&g_keytls, NULL) || pthread_key_create(&g_keytlr, NULL) || pthread_key_create(&g_keygate, NULL)) return 2;
    g_done = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_ANON, -1, 0); assert(g_done != MAP_FAILED);
    int bad = 0, n = (int)(sizeof cases / sizeof *cases);
    for (int i = 0; i < n; i++) {
        atomic_store(g_done, 0); fflush(stdout);
        pid_t pid = fork(); assert(pid >= 0);
        if (!pid) { alarm(300); cases[i].fn(); fflush(stdout); _exit(g_fails || !g_checks); }
        int st = 0; while (waitpid(pid, &st, 0) != pid) {}
        int ok = WIFEXITED(st) && !WEXITSTATUS(st); bad += !ok;
        if (WIFSIGNALED(st)) printf("✗ the host ended the game (signal %d) after %u threads\n", WTERMSIG(st), atomic_load(g_done));
        printf("%s %s\n", ok ? "passed:" : "FAILED:", cases[i].name);
    }
    printf("t_arm32_memory: %d cases, %d failed\n", n, bad); return bad != 0;
}
