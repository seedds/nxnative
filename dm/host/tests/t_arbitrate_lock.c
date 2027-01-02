// Lock words whose owner handle names no thread, against Horizon's KConditionVariable (issue #872):
// - ArbitrateLock (svc 0x1A, WaitForAddress): a tag that differs from the owner handle with the waiters bit returns success at once; an owner handle that names no thread
//   (0, an unused handle, a closed thread handle, an event's handle, the current-thread pseudo handle) answers InvalidHandle at once, with no wait and the word unchanged;
//   a handle that names a thread waits until ArbitrateUnlock (svc 0x1B) hands the lock over, also when that thread has exited with its handle still open or is the caller itself.
// - SignalProcessWideKey (svc 0x1D, SignalImpl): a condition waiter whose lock word names no thread gets the waiters bit set and its wait ended with InvalidState;
//   one whose word names a thread becomes a lock waiter behind it.
// - TLR[0x110] (CurrentThreadHandle, Horizon/SDK 22+): svc_thread_main_init and CreateThread/thread_main store the thread's handle (not its svcGetThreadId ID) at TLR+0x110,
//   so a mutex owner word taken from TLR+0x110 is accepted by ArbitrateLock.
// - CreateThread FPU status inheritance (Horizon's KThreadContext::CloneFpuStatus): a created thread inherits the creator's FPCR and FPSR from CreateThread time
//   (before StartThread), including Flush-to-Zero (FPCR.FZ, bit 24).
// The host used to wait on the word alone in both, so a word of 0x40000000 (owner 0 with the waiters bit) held its caller until some thread released that address.
// Each call runs on a guest thread of its own, so a call that blocks shows as a failed check rather than a hang.
#include "../hle_thread.c"
#include <assert.h>
#include <unistd.h>

pthread_key_t g_key18, g_keytls, g_keytlr, g_keygate;
_Alignas(4096) uint64_t dm_gate_top[1024];
const uint8_t dm_gate_stubs[16 * 1024];

static uint32_t tlr_current_handle(void) {
    uint8_t *tlr = pthread_getspecific(g_keytlr);
    assert(tlr);
    return *(uint32_t *)(tlr + 0x110);
}
void dm_thread_enter(uint64_t entry, uint64_t arg, uint64_t sp) {
    (void)sp;
    ((void (*)(uint64_t))entry)(arg);
    uint64_t r[31] = {0}; svc_thread(0x0A, r);
    abort();
}

static _Atomic uint32_t g_worker_tlr;
static _Atomic int g_worker_release;
static void tlr_worker(uint64_t unused) {
    (void)unused;
    atomic_store_explicit(&g_worker_tlr, tlr_current_handle(), memory_order_release);
    while (!atomic_load_explicit(&g_worker_release, memory_order_acquire)) usleep(1000);
}
#if defined(__aarch64__)
static uint64_t fpu_read_fpcr(void) { uint64_t v; __asm__ volatile("mrs %0, fpcr" : "=r"(v)); return v; }
static uint64_t fpu_read_fpsr(void) { uint64_t v; __asm__ volatile("mrs %0, fpsr" : "=r"(v)); return v; }
static void fpu_write_fpcr(uint64_t v) { __asm__ volatile("msr fpcr, %0" :: "r"(v) : "memory"); }
static void fpu_write_fpsr(uint64_t v) { __asm__ volatile("msr fpsr, %0" :: "r"(v) : "memory"); }
typedef struct { _Atomic uint32_t fpcr, fpsr, sq_bits; _Atomic int done; } fpu_obs_t;
static void fpu_worker(uint64_t arg) {
    fpu_obs_t *o = (fpu_obs_t *)(uintptr_t)arg;
    uint32_t fpcr = (uint32_t)fpu_read_fpcr(), fpsr = (uint32_t)fpu_read_fpsr();
    // Square -2.117e-22f (0x9b800000): under FZ=1 it flushes to +0.0f; under FZ=0 it is the nonzero subnormal 0x00000020.
    volatile uint32_t in_bits = 0x9b800000u;
    uint32_t b = in_bits;
    float f; memcpy(&f, &b, 4);
    float sq = f * f;
    uint32_t sq_bits; memcpy(&sq_bits, &sq, 4);
    atomic_store_explicit(&o->fpcr, fpcr, memory_order_relaxed);
    atomic_store_explicit(&o->fpsr, fpsr, memory_order_relaxed);
    atomic_store_explicit(&o->sq_bits, sq_bits, memory_order_relaxed);
    atomic_store_explicit(&o->done, 1, memory_order_release);
}
#endif

static int g_fails, g_checks;
#define CHECK(c, ...) do { g_checks++; int ok_ = (c); if (!ok_) g_fails++; printf("%s ", ok_ ? "✓" : "✗"); printf(__VA_ARGS__); printf("\n"); } while (0)

static thr_t *new_thread(void) {
    thr_t *t = calloc(1, sizeof *t); assert(t);
    pthread_cond_init(&t->cv, NULL); pthread_cond_init(&t->pcv, NULL);
    t->started = t->entered = 1; t->prio = 44; t->mask = 7;
    g_lock(); t->handle = h_new(O_THREAD, t); t->all = g_all; g_all = t; g_unlock();
    return t;
}
static _Atomic uint32_t *word_new(uint32_t v) {   // a lock word or condition key of its own for each case
    static _Atomic uint32_t words[128]; static int n;
    assert(n < (int)(sizeof words / sizeof *words));
    atomic_store(&words[n], v); return &words[n++];
}
typedef struct { thr_t *t; int num; uint64_t r[31]; _Atomic int done; pthread_t pt; } call_t;
static void *call_body(void *a) {
    call_t *c = a;
    pthread_setspecific(g_keythr, c->t);
    svc_thread(c->num, c->r);
    atomic_store(&c->done, 1);
    return NULL;
}
// Run svc num on guest thread t (x0..x3); the call_t stays allocated, as a call that never returns still uses it
static call_t *call_start(thr_t *t, int num, uint64_t x0, uint64_t x1, uint64_t x2, uint64_t x3) {
    call_t *c = calloc(1, sizeof *c); assert(c);
    c->t = t; c->num = num; c->r[0] = x0; c->r[1] = x1; c->r[2] = x2; c->r[3] = x3;
    assert(!pthread_create(&c->pt, NULL, call_body, c));
    return c;
}
static int wait_kind(thr_t *t) { g_lock(); int k = t->wkind; g_unlock(); return k; }
// 1 once the call has returned, 0 once its thread waits with wait kind `kind` (when non-zero), -1 if neither happened within 2 s
static int call_settle(call_t *c, int kind) {
    for (int i = 0; i < 2000; i++) {
        if (atomic_load(&c->done)) { pthread_join(c->pt, NULL); return 1; }
        if (kind && wait_kind(c->t) == kind) return 0;
        usleep(1000);
    }
    return -1;
}
static const char *settled(int s) { return s == 1 ? "returned" : s == 0 ? "waiting" : "neither returned nor waiting after 2 s"; }

// ArbitrateLock with an owner that names a thread: the caller waits, and ArbitrateUnlock hands it the lock
static void waits_for(const char *what, thr_t *caller, uint32_t owner) {
    _Atomic uint32_t *w = word_new(owner | WAITERS_BIT);
    call_t *c = call_start(caller, 0x1A, owner, (uint64_t)w, caller->handle, 0);
    int s = call_settle(c, 1);
    CHECK(s == 0, "%s: the caller waits on the lock (%s)", what, settled(s));
    uint64_t r[31] = {(uint64_t)w}; svc_thread(0x1B, r);
    s = call_settle(c, 0);
    CHECK(s == 1 && c->r[0] == 0 && atomic_load(w) == caller->handle, "%s: ArbitrateUnlock hands it the lock (%s, result %#llx, word %#x, its handle %#x)",
          what, settled(s), (unsigned long long)c->r[0], atomic_load(w), caller->handle);
}

// One contended ArbitrateLock of `caller` on a word that names `owner`, released by ArbitrateUnlock: 1 when the caller polled the word and got success with the lock left free
// for its own code (never a waiter: the release cleared the word), 0 when it waited and the release handed it the lock, -1 for anything else.
// expect_wait: the release comes once the wait is registered; otherwise after 20 ms, which a poll of 10 s is still inside
static int lock_round(thr_t *caller, uint32_t owner, int expect_wait) {
    _Atomic uint32_t *w = word_new(owner | WAITERS_BIT);
    uint64_t polled = atomic_load_explicit(&caller->nlspin, memory_order_relaxed);
    call_t *c = call_start(caller, 0x1A, owner, (uint64_t)w, caller->handle, 0);
    if (expect_wait) { if (call_settle(c, 1) != 0) return -1; }
    else usleep(20000);
    uint64_t r[31] = {(uint64_t)w}; svc_thread(0x1B, r);
    if (call_settle(c, 0) != 1 || c->r[0] != 0) return -1;
    uint32_t v = atomic_load(w);
    uint64_t now_polled = atomic_load_explicit(&caller->nlspin, memory_order_relaxed);
    if (now_polled == polled + 1 && v == 0 && !wait_kind(caller)) return 1;
    return now_polled == polled && v == caller->handle ? 0 : -1;
}

typedef struct { thr_t *c; uint32_t own; _Atomic uint32_t *w; _Atomic int phase; _Atomic uint64_t p_burst; uint64_t r_ok; } retry_arg_t;
static void *retry_body(void *p) {
    retry_arg_t *a = p;
    pthread_setspecific(g_keythr, a->c);
    a->r_ok = 1;
    // LSPIN_MAX_STREAK consecutive polls on the same lock address without another SVC all return free; the next immediate retry must sleep in g_wait
    for (int i = 0; i < LSPIN_MAX_STREAK; i++) {
        uint64_t r[31] = {a->own, (uint64_t)a->w, a->c->handle};
        svc_thread(0x1A, r);
        if (r[0]) a->r_ok = 0;
    }
    atomic_store_explicit(&a->p_burst, atomic_load_explicit(&a->c->nlspin, memory_order_relaxed), memory_order_relaxed);
    atomic_store(a->w, a->own | WAITERS_BIT);
    atomic_store_explicit(&a->phase, 1, memory_order_release);
    uint64_t r2[31] = {a->own, (uint64_t)a->w, a->c->handle};
    svc_thread(0x1A, r2);
    if (r2[0]) a->r_ok = 0;
    atomic_store_explicit(&a->phase, 2, memory_order_release);
    return NULL;
}

int main(void) {
    alarm(60);
    assert(!pthread_key_create(&g_key18, NULL) && !pthread_key_create(&g_keytls, NULL) && !pthread_key_create(&g_keytlr, NULL) && !pthread_key_create(&g_keygate, NULL));
    guest_thread_init();
    uint32_t self = svc_thread_main_init();
    uint64_t ev[31] = {0}; assert(svc_thread(0x45, ev) && !ev[0]);   // CreateEvent: handles of another object
    uint32_t ev_w = (uint32_t)ev[1];

    // ArbitrateLock, owner handles that name no thread. Each caller exists before the closed handle is closed, so no caller takes over its slot
    thr_t *callers[5]; for (int i = 0; i < 5; i++) callers[i] = new_thread();
    thr_t *gone = new_thread(); uint32_t closed = gone->handle;
    { uint64_t r[31] = {closed}; assert(svc_thread(0x16, r) && !r[0]); }   // CloseHandle: the slot is free, the object is not exited
    struct { const char *what; uint32_t owner; } none[] = {
        {"owner 0 (the #872 word 0x40000000)", 0},
        {"an unused handle", 0x1000 + MAX_H - 1},
        {"a closed thread handle", closed},
        {"an event's handle", ev_w},
        {"the current-thread pseudo handle", H_CUR_THREAD},
    };
    for (int i = 0; i < 5; i++) {
        uint32_t v = none[i].owner | WAITERS_BIT; _Atomic uint32_t *w = word_new(v);
        call_t *c = call_start(callers[i], 0x1A, none[i].owner, (uint64_t)w, callers[i]->handle, 0);
        int s = call_settle(c, 1);
        CHECK(s == 1 && c->r[0] == R_BAD_HANDLE && atomic_load(w) == v && !wait_kind(callers[i]),
              "ArbitrateLock, %s: %s, result %#llx (InvalidHandle %#x), word %#x (unchanged %#x)", none[i].what, settled(s), (unsigned long long)c->r[0], R_BAD_HANDLE, atomic_load(w), v);
    }
    {   // A tag that differs from owner | waiters bit: success at once, the caller reads the word again
        _Atomic uint32_t *w = word_new(self | WAITERS_BIT);
        thr_t *t = new_thread(); call_t *c = call_start(t, 0x1A, 0, (uint64_t)w, t->handle, 0);
        int s = call_settle(c, 1);
        CHECK(s == 1 && c->r[0] == 0 && atomic_load(w) == (self | WAITERS_BIT), "ArbitrateLock, a stale tag: %s, result %#llx (0), word unchanged", settled(s), (unsigned long long)c->r[0]);
    }

    // ArbitrateLock, owner handles that name a thread: Horizon waits behind it, whatever its state
    { thr_t *owner = new_thread(); waits_for("ArbitrateLock, a live owner", new_thread(), owner->handle); }
    { thr_t *owner = new_thread(); g_lock(); owner->exited = 1; g_unlock(); waits_for("ArbitrateLock, an exited owner whose handle is open", new_thread(), owner->handle); }
    { thr_t *t = new_thread(); waits_for("ArbitrateLock, the caller's own handle", t, t->handle); }

    // TLR[0x110] (CurrentThreadHandle, Horizon/SDK 22+): must carry the thread handle, not the svcGetThreadId ID (0x51+), so SDK 22 mutex words work with ArbitrateLock
    {
        uint32_t main_tlr = tlr_current_handle();
        uint64_t r[31] = {0, self}; assert(svc_thread(0x25, r) && !r[0]);
        CHECK(main_tlr == self && main_tlr != (uint32_t)r[1], "TLR[0x110] main thread: %#x (handle %#x, tid %#llx)", main_tlr, self, (unsigned long long)r[1]);
        waits_for("ArbitrateLock, main thread TLR[0x110] owner", new_thread(), main_tlr);
    }
    {
        static uint8_t stack[4096] __attribute__((aligned(16)));
        uint64_t cr[31] = {0, (uint64_t)tlr_worker, 0, (uint64_t)(stack + sizeof stack), 44, 0};
        assert(svc_thread(0x08, cr) && !cr[0]);
        uint32_t wh = (uint32_t)cr[1];
        uint64_t st[31] = {wh}; assert(svc_thread(0x09, st) && !st[0]);
        uint32_t w_tlr = 0;
        for (int i = 0; i < 2000 && !(w_tlr = atomic_load_explicit(&g_worker_tlr, memory_order_acquire)); i++) usleep(1000);
        uint64_t idr[31] = {0, wh}; assert(svc_thread(0x25, idr) && !idr[0]);
        CHECK(w_tlr == wh && w_tlr != (uint32_t)idr[1], "TLR[0x110] created thread: %#x (handle %#x, tid %#llx)", w_tlr, wh, (unsigned long long)idr[1]);
        waits_for("ArbitrateLock, created thread TLR[0x110] owner", new_thread(), w_tlr);
        atomic_store_explicit(&g_worker_release, 1, memory_order_release);
        uint64_t wr[31] = {0, (uint64_t)&wh, 1, (uint64_t)-1}; assert(svc_thread(0x18, wr) && !wr[0]);
        uint64_t cl[31] = {wh}; assert(svc_thread(0x16, cl) && !cl[0]);
    }

#if defined(__aarch64__)
    // CreateThread FPU status inheritance (Horizon's KThreadContext::CloneFpuStatus):
    // capture FPCR (including FZ bit 24) and FPSR at CreateThread time, not StartThread time.
    {
        static uint8_t fpu_stack[2][4096] __attribute__((aligned(16)));
        uint64_t saved_fpcr = fpu_read_fpcr(), saved_fpsr = fpu_read_fpsr();
        const uint32_t fz_bit = 1u << 24, ixc_bit = 1u << 4;

        // Case 1: creator has FZ=1 and IXC=1 at CreateThread, then clears both before StartThread.
        fpu_obs_t obs_fz = {0};
        fpu_write_fpcr(saved_fpcr | fz_bit);
        fpu_write_fpsr(saved_fpsr | ixc_bit);
        uint64_t cr1[31] = {0, (uint64_t)fpu_worker, (uint64_t)(uintptr_t)&obs_fz, (uint64_t)(fpu_stack[0] + sizeof fpu_stack[0]), 44, 0};
        assert(svc_thread(0x08, cr1) && !cr1[0]);
        uint32_t h1 = (uint32_t)cr1[1];
        fpu_write_fpcr(saved_fpcr & ~(uint64_t)fz_bit);
        fpu_write_fpsr(saved_fpsr & ~(uint64_t)ixc_bit);
        uint64_t st1[31] = {h1}; assert(svc_thread(0x09, st1) && !st1[0]);
        uint64_t w1[31] = {0, (uint64_t)&h1, 1, (uint64_t)-1}; assert(svc_thread(0x18, w1) && !w1[0]);
        uint64_t cl1[31] = {h1}; assert(svc_thread(0x16, cl1) && !cl1[0]);
        uint32_t got_fpcr1 = atomic_load_explicit(&obs_fz.fpcr, memory_order_acquire);
        uint32_t got_fpsr1 = atomic_load_explicit(&obs_fz.fpsr, memory_order_acquire);
        uint32_t got_sq1 = atomic_load_explicit(&obs_fz.sq_bits, memory_order_acquire);
        CHECK(atomic_load_explicit(&obs_fz.done, memory_order_acquire) && (got_fpcr1 & fz_bit) && (got_fpsr1 & ixc_bit) && got_sq1 == 0,
              "CreateThread inherits FPCR.FZ and FPSR from CreateThread time: fpcr=%#x fpsr=%#x sq=%#x", got_fpcr1, got_fpsr1, got_sq1);

        // Case 2: creator has FZ=0 at CreateThread -> worker keeps FZ=0 and produces subnormal square.
        fpu_obs_t obs_nofz = {0};
        fpu_write_fpcr(saved_fpcr & ~(uint64_t)fz_bit);
        fpu_write_fpsr(saved_fpsr & ~(uint64_t)ixc_bit);
        uint64_t cr2[31] = {0, (uint64_t)fpu_worker, (uint64_t)(uintptr_t)&obs_nofz, (uint64_t)(fpu_stack[1] + sizeof fpu_stack[1]), 44, 0};
        assert(svc_thread(0x08, cr2) && !cr2[0]);
        uint32_t h2 = (uint32_t)cr2[1];
        uint64_t st2[31] = {h2}; assert(svc_thread(0x09, st2) && !st2[0]);
        uint64_t w2[31] = {0, (uint64_t)&h2, 1, (uint64_t)-1}; assert(svc_thread(0x18, w2) && !w2[0]);
        uint64_t cl2[31] = {h2}; assert(svc_thread(0x16, cl2) && !cl2[0]);
        uint32_t got_fpcr2 = atomic_load_explicit(&obs_nofz.fpcr, memory_order_acquire);
        uint32_t got_sq2 = atomic_load_explicit(&obs_nofz.sq_bits, memory_order_acquire);
        CHECK(atomic_load_explicit(&obs_nofz.done, memory_order_acquire) && !(got_fpcr2 & fz_bit) && got_sq2 == 0x20u,
              "CreateThread with FZ=0 preserves FZ=0: fpcr=%#x sq=%#x", got_fpcr2, got_sq2);

        fpu_write_fpcr(saved_fpcr);
        fpu_write_fpsr(saved_fpsr);
    }
#endif

    // SignalProcessWideKey: a condition waiter W holds its lock and waits on the key (svc 0x1C lets the lock go); then the lock word is set to name `owner` and the key is signalled
    for (int named = 0; named < 2; named++) {
        thr_t *w = new_thread(), *owner = named ? new_thread() : NULL;
        _Atomic uint32_t *lock = word_new(w->handle), *key = word_new(0);
        call_t *c = call_start(w, 0x1C, (uint64_t)lock, (uint64_t)key, w->handle, (uint64_t)-1);
        int s = call_settle(c, 2);
        assert(s == 0 && atomic_load(lock) == 0 && atomic_load(key) == 1);
        uint32_t word = named ? owner->handle : 0x1000 + MAX_H - 1;
        atomic_store(lock, word);
        uint64_t r[31] = {(uint64_t)key, 1}; svc_thread(0x1D, r);
        if (!named) {
            s = call_settle(c, 1);
            CHECK(s == 1 && c->r[0] == R_BAD_STATE && atomic_load(lock) == (word | WAITERS_BIT) && atomic_load(key) == 0,
                  "SignalProcessWideKey, lock word naming no thread: the waiter %s, result %#llx (InvalidState %#x), word %#x (%#x with the waiters bit), key %u (0)",
                  settled(s), (unsigned long long)c->r[0], R_BAD_STATE, atomic_load(lock), word, atomic_load(key));
        } else {
            s = call_settle(c, 1);
            CHECK(s == 0 && atomic_load(lock) == (word | WAITERS_BIT), "SignalProcessWideKey, lock word naming a thread: the waiter waits on the lock (%s), word %#x", settled(s), atomic_load(lock));
            uint64_t u[31] = {(uint64_t)lock}; svc_thread(0x1B, u);
            s = call_settle(c, 0);
            CHECK(s == 1 && c->r[0] == 0 && atomic_load(lock) == w->handle, "SignalProcessWideKey, lock word naming a thread: ArbitrateUnlock hands it the lock (%s, result %#llx, word %#x)",
                  settled(s), (unsigned long long)c->r[0], atomic_load(lock));
        }
    }

    // A contended lock is polled before the wait (lock_spin): only behind an owner the caller has waited for before, with no thread change since, and never by a caller
    // whose wake would be a same-core handoff or QoS inversion. The poll is 10 s here, so that a release 20 ms into it is inside it on any machine
    {
        uint64_t spin = g_lock_spin_ns; int ab = g_lock_spin_ab;
        // DM_LOCK_SPIN parsing: 0 disables, numeric sets µs, invalid keeps default 20 µs, ab without DM_AB disables
        setenv("DM_LOCK_SPIN", "0", 1); lock_spin_init();
        uint64_t p0 = g_lock_spin_ns;
        setenv("DM_LOCK_SPIN", "35", 1); lock_spin_init();
        uint64_t p35 = g_lock_spin_ns;
        setenv("DM_LOCK_SPIN", "bogus", 1); lock_spin_init();
        uint64_t pbad = g_lock_spin_ns;
        setenv("DM_LOCK_SPIN", "-5", 1); lock_spin_init();
        uint64_t pneg = g_lock_spin_ns;
        setenv("DM_LOCK_SPIN", "ab", 1); lock_spin_init();
        uint64_t pab = g_lock_spin_ns;
        unsetenv("DM_LOCK_SPIN"); lock_spin_init();
        CHECK(p0 == 0 && p35 == 35000 && pbad == 20000 && pneg == 20000 && pab == 0 && g_lock_spin_ns == 20000,
              "lock poll: DM_LOCK_SPIN parsing (0=%llu, 35=%llu, bad=%llu, neg=%llu, ab=%llu, default=%llu)",
              (unsigned long long)p0, (unsigned long long)p35, (unsigned long long)pbad, (unsigned long long)pneg, (unsigned long long)pab, (unsigned long long)g_lock_spin_ns);

        g_lock_spin_ns = 10000000000ull; g_lock_spin_ab = 0;
        thr_t *a = new_thread(), *o = new_thread();
        int first = lock_round(a, o->handle, 1), second = lock_round(a, o->handle, 0), third = lock_round(a, o->handle, 0);
        CHECK(first == 0, "lock poll: the first wait behind an owner sleeps and is handed the lock (%d)", first);
        CHECK(second == 1 && third == 1, "lock poll: the next ones poll, get success when the owner lets go, and the word is left free (%d, %d)", second, third);
        // a thread's priority changes: what the caller noted no longer stands, and the next wait decides again
        { uint64_t r[31] = {o->handle, 43}; assert(svc_thread(0x0D, r) && !r[0]); }
        int after = lock_round(a, o->handle, 1), again = lock_round(a, o->handle, 0);
        CHECK(after == 0 && again == 1, "lock poll: after SetThreadPriority the caller waits once (%d), then polls again (%d)", after, again);
        // DM_AB phase gating via mtl_sw_on (weak mtl_sw_on returns mode == 1: mode 2 is off, mode 1 is on)
        g_lock_spin_ab = 2; int off = lock_round(a, o->handle, 1); g_lock_spin_ab = 1; int on = lock_round(a, o->handle, 0); g_lock_spin_ab = 0;
        CHECK(off == 0 && on == 1, "lock poll: off in a DM_AB phase without it (%d), on in the next (%d)", off, on);
        // two owners that share the same low bits (2-way set-associative cache must not thrash on a mod-8/mod-16 collision)
        thr_t *o_same = NULL;
        for (int i = 0; i < 32; i++) { thr_t *cand = new_thread(); if ((cand->handle & 15) == (o->handle & 15)) { o_same = cand; break; } }
        assert(o_same);
        int col_a1 = lock_round(a, o->handle, 1), col_b1 = lock_round(a, o_same->handle, 1);
        int col_a2 = lock_round(a, o->handle, 0), col_b2 = lock_round(a, o_same->handle, 0);
        CHECK(col_a1 == 0 && col_b1 == 0 && col_a2 == 1 && col_b2 == 1,
              "lock poll: two owners with the same low handle bits (%#x, %#x) both stay cached (%d, %d, %d, %d)", o->handle, o_same->handle, col_a1, col_b1, col_a2, col_b2);
        // a caller of higher priority pinned to the owner's core: its wake is a same-core handoff, so it always waits
        thr_t *hi = new_thread(), *lo = new_thread();
        g_lock(); hi->prio = 30; hi->core = 1; hi->mask = 2; lo->prio = 44; lo->core = 1; lo->mask = 2; thr_epoch_bump(); g_unlock();   // core 1: the releases below come from this thread, on core 0
        int h1 = lock_round(hi, lo->handle, 1), h2 = lock_round(hi, lo->handle, 1), l1 = lock_round(lo, hi->handle, 1), l2 = lock_round(lo, hi->handle, 0);
        CHECK(h1 == 0 && h2 == 0, "lock poll: a higher-priority caller pinned to the owner's core waits every time (%d, %d)", h1, h2);
        CHECK(l1 == 0 && l2 == 1, "lock poll: the lower-priority one of that pair polls behind the other (%d, %d)", l1, l2);
        // under DM_QOS_MAP, a waiter of higher QoS class than the owner sleeps so block() lends its QoS class immediately
        thr_t *qhi = new_thread(), *qlo = new_thread();
        g_lock(); qhi->prio = 44; qlo->prio = 60; g_qos_map = 1; thr_epoch_bump(); g_unlock();
        int q1 = lock_round(qhi, qlo->handle, 1), q2 = lock_round(qhi, qlo->handle, 1);
        int ql1 = lock_round(qlo, qhi->handle, 1), ql2 = lock_round(qlo, qhi->handle, 0);
        g_lock(); g_qos_map = 0; thr_epoch_bump(); g_unlock();
        CHECK(q1 == 0 && q2 == 0 && ql1 == 0 && ql2 == 1, "lock poll: DM_QOS_MAP higher-QoS waiter waits (%d, %d), lower-QoS polls (%d, %d)", q1, q2, ql1, ql2);
        // core_preempt: no polls
        thr_t *p = new_thread(), *q = new_thread();
        g_core_preempt = 1; int c1 = lock_round(p, q->handle, 1), c2 = lock_round(p, q->handle, 1); g_core_preempt = 0;
        CHECK(c1 == 0 && c2 == 0, "lock poll: none with core_preempt (%d, %d)", c1, c2);
        // an owner handle closed since the caller noted it: InvalidHandle at once, not after a poll
        { uint64_t r[31] = {o->handle}; assert(svc_thread(0x16, r) && !r[0]); }
        { uint32_t v = o->handle | WAITERS_BIT; _Atomic uint32_t *w = word_new(v);
          call_t *c = call_start(a, 0x1A, o->handle, (uint64_t)w, a->handle, 0); int s = call_settle(c, 1);
          CHECK(s == 1 && c->r[0] == R_BAD_HANDLE && atomic_load(w) == v, "lock poll: a closed owner handle answers InvalidHandle at once (%s, result %#llx)", settled(s), (unsigned long long)c->r[0]); }
        // polls that run out (the owner keeps the lock longer than the poll): after two in a row the next eight waits sleep at once
        thr_t *b = new_thread(), *k = new_thread();
        int n0 = lock_round(b, k->handle, 1);
        g_lock_spin_ns = 2000000;
        int r1 = lock_round(b, k->handle, 1), r2 = lock_round(b, k->handle, 1); uint64_t lost = atomic_load_explicit(&b->nlspin_lost, memory_order_relaxed);
        g_lock_spin_ns = 10000000000ull;
        int skipped = 1; for (int i = 0; i < 8; i++) if (lock_round(b, k->handle, 1) != 0) skipped = 0;
        int back = lock_round(b, k->handle, 0);
        uint64_t lost_after = atomic_load_explicit(&b->nlspin_lost, memory_order_relaxed);
        CHECK(n0 == 0 && r1 == 0 && r2 == 0 && lost == 2, "lock poll: two polls of 2 ms run out and the caller sleeps (%d, %d, %d; %llu ran out)", n0, r1, r2, (unsigned long long)lost);
        CHECK(skipped && lost_after == 2 && back == 1, "lock poll: the next eight waits sleep without a poll, the ninth polls again (%d, %llu, %d)", skipped, (unsigned long long)lost_after, back);

        // a lock whose wait bucket already has a queued waiter: a warmed-up caller sleeps in g_wait instead of spinning, so lock_handoff preserves priority/FIFO order
        {
            thr_t *own = new_thread(), *w1 = new_thread(), *w2 = new_thread();
            assert(lock_round(w2, own->handle, 1) == 0 && lock_round(w2, own->handle, 0) == 1);   // w2 is warmed up behind own
            _Atomic uint32_t *w = word_new(own->handle | WAITERS_BIT);
            uint64_t p_before = atomic_load_explicit(&w2->nlspin, memory_order_relaxed);
            call_t *c1 = call_start(w1, 0x1A, own->handle, (uint64_t)w, w1->handle, 0);
            assert(call_settle(c1, 1) == 0);   // w1 is now queued in g_wait for w
            call_t *c2 = call_start(w2, 0x1A, own->handle, (uint64_t)w, w2->handle, 0);
            int s2 = call_settle(c2, 1);
            uint64_t p_after = atomic_load_explicit(&w2->nlspin, memory_order_relaxed);
            uint64_t u1[31] = {(uint64_t)w};
            svc_thread(0x1B, u1);
            int r_c1 = call_settle(c1, 0);
            uint32_t after_u1 = atomic_load(w);
            uint64_t u2[31] = {(uint64_t)w};
            svc_thread(0x1B, u2);
            int r_c2 = call_settle(c2, 0);
            uint32_t after_u2 = atomic_load(w);
            CHECK(s2 == 0 && p_after == p_before && r_c1 == 1 && after_u1 == (w1->handle | WAITERS_BIT) && r_c2 == 1 && after_u2 == w2->handle,
                  "lock poll: queued waiter makes second caller sleep without polling (wait=%d, polled=%llu->%llu, u1=%#x, u2=%#x)",
                  s2, (unsigned long long)p_before, (unsigned long long)p_after, after_u1, after_u2);
        }

        // immediate retry on the same lock address after a successful poll (lost user-space CAS to a barging owner): sleeps in g_wait instead of spinning again
        {
            thr_t *own = new_thread(), *c = new_thread();
            assert(lock_round(c, own->handle, 1) == 0);   // warm up c behind own
            _Atomic uint32_t *w = word_new(0);
            uint64_t p0 = atomic_load_explicit(&c->nlspin, memory_order_relaxed);
            retry_arg_t ra = {.c = c, .own = own->handle, .w = w};
            pthread_t pt; assert(!pthread_create(&pt, NULL, retry_body, &ra));
            int s_retry = -1;
            for (int i = 0; i < 2000; i++) {
                if (atomic_load_explicit(&ra.phase, memory_order_acquire) >= 1 && wait_kind(c) == 1) { s_retry = 0; break; }
                if (atomic_load_explicit(&ra.phase, memory_order_acquire) == 2) { s_retry = 1; break; }
                usleep(1000);
            }
            uint64_t p1 = atomic_load_explicit(&ra.p_burst, memory_order_relaxed);
            uint64_t p2 = atomic_load_explicit(&c->nlspin, memory_order_relaxed);
            uint64_t u1[31] = {(uint64_t)w}; svc_thread(0x1B, u1);
            pthread_join(pt, NULL);
            uint32_t handed = atomic_load(w);
            // After a sleep (lspin_addr / lspin_streak cleared), polling on w works again on the next fresh wait
            usleep(1000);
            atomic_store(w, own->handle | WAITERS_BIT);
            call_t *fresh_c = call_start(c, 0x1A, own->handle, (uint64_t)w, c->handle, 0);
            usleep(20000);
            uint64_t u2[31] = {(uint64_t)w}; svc_thread(0x1B, u2);
            int r_fresh = call_settle(fresh_c, 0);
            uint64_t p3 = atomic_load_explicit(&c->nlspin, memory_order_relaxed);
            CHECK(ra.r_ok && p1 == p0 + LSPIN_MAX_STREAK && s_retry == 0 && p2 == p1 && handed == c->handle && r_fresh == 1 && p3 == p2 + 1,
                  "lock poll: burst of %d polls on same address makes next retry sleep and get handoff, then resumes polling (p=%llu->%llu->%llu->%llu, retry_wait=%d, handed=%#x)",
                  LSPIN_MAX_STREAK, (unsigned long long)p0, (unsigned long long)p1, (unsigned long long)p2, (unsigned long long)p3, s_retry, handed);
        }
        g_lock_spin_ns = spin; g_lock_spin_ab = ab;
    }

    if (g_fails) printf("FAILED: %d/%d\n", g_fails, g_checks); else printf("all passed: %d/%d\n", g_checks, g_checks);
    fflush(stdout); _exit(g_fails ? 1 : 0);
}
