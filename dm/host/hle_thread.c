//          0x10 GetCurrentProcessorNumber 0x25 GetThreadId 0x19 CancelSynchronization
// Thread and synchronization SVCs of the Horizon kernel, implemented natively: each guest thread = one host pthread, running on the guest stack given by the SDK.
// The SDK's nn::os runs as is; only the "kernel" underneath it is replaced by the host:
//   Threads    0x08 CreateThread 0x09 StartThread 0x0A ExitThread 0x0B SleepThread 0x0C/0x0D priority 0x0E/0x0F core mask
//              0x10 GetCurrentProcessorNumber 0x25 GetThreadId 0x19 CancelSynchronization
//   Locks      0x1A ArbitrateLock 0x1B ArbitrateUnlock (tag word = owner handle | 0x40000000 has waiters)
//   Condition  0x1C WaitProcessWideKeyAtomic 0x1D SignalProcessWideKey
//   Address    0x34 WaitForAddress 0x35 SignalToAddress
//   Events     0x45 CreateEvent 0x11 SignalEvent 0x12 ClearEvent 0x17 ResetSignal 0x18 WaitSynchronization 0x16 CloseHandle
// Semantics follow the public Horizon kernel behavior (KConditionVariable / KAddressArbiter / KSynchronization of Atmosphère mesosphère).
// All waits hang on one global lock G, with one condition variable per thread; correctness first, performance to be measured later.
#include <unistd.h>
#include "dm.h"
#define DM_THREAD_IMPL   // hle_guestthread.c: the lockstep hooks for host-spawned threads are defined here, not by its weak defaults
#include <errno.h>
#include <ctype.h>
#include <sched.h>
#include <signal.h>
#include <sys/mman.h>
#include <time.h>
#include <mach/mach.h>
#include <mach/mach_traps.h>
#include <mach/thread_switch.h>
#include <pthread/qos.h>
#include <dlfcn.h>
#include <stdatomic.h>

#define R_TIMEOUT     0xEA01u   // Kernel module 1, description 117
#define R_CANCELLED   0xEC01u   // 118
#define R_OUT_OF_RANGE 0xEE01u  // 119
#define R_BAD_ENUM    0xF001u   // 120
#define R_BUSY        0xF401u   // 122
#define R_BAD_HANDLE  0xE401u   // 114
#define R_BAD_STATE   0xFA01u   // 125
#define R_OUT_OF_RES  0xCE01u   // 103
#define WAITERS_BIT   0x40000000u
#define H_CUR_THREAD  0xFFFF8000u

enum { O_FREE, O_THREAD, O_EVENT_R, O_EVENT_W, O_READONLY_SHMEM, O_TRANSFER_MEMORY };
enum { MAX_SYNC_OBJECTS = 64 };
typedef struct { void *obj; int type; } sync_ref_t;
// Service-layer SystemEvent bindings (see hle_bind_system_event): guest SystemEventType address → the write-end handle of its kernel event.
// An entry lives as long as that handle: CloseHandle on it removes the entry (se_unbind), so a SystemEvent destroyed and created again at the same address gets a new kernel event.
// Entries used to stay forever: the second bind returned early, the new event was never created and signals went to the closed handle (or to whatever event reused its number).
// Lock order: G, then g_se_lock (nothing takes G while holding g_se_lock)
static struct { void *ev; uint32_t wh; uint64_t id; } g_se[512];
static int g_nse;
static uint64_t g_next_se_id = 1;   // g_se_lock: binding identity survives neither address nor handle reuse
static pthread_mutex_t g_se_lock = PTHREAD_MUTEX_INITIALIZER;
static uint32_t se_find(void *ev) {   // caller holds g_se_lock
    for (int i = 0; i < g_nse; i++) if (g_se[i].ev == ev) return g_se[i].wh;
    return 0;
}
static void se_unbind(uint32_t wh) {   // caller holds G
    pthread_mutex_lock(&g_se_lock);
    for (int i = 0; i < g_nse; ) if (g_se[i].wh == wh) g_se[i] = g_se[--g_nse]; else i++;
    pthread_mutex_unlock(&g_se_lock);
}
typedef struct event { int signaled; int refs; } event_t;
typedef struct thr {
    uint32_t handle; uint64_t id;
    uint64_t entry, arg, stack_top; int prio, core; uint64_t mask;
    uint32_t init_fpcr, init_fpsr;   // Creator's FPU status captured at CreateThread (Horizon's KThreadContext::CloneFpuStatus), restored before dm_thread_enter
    uint64_t born_ns, exit_ns; uint32_t born_tick, exit_tick;   // Time of creation / exit and the game tick at that time (for the state dump: did the job worker exit before the stall)
    int started, entered, exited, cancel;   // entered: its pthread has been dispatched and goes on to guest code
    pthread_t pt; pthread_cond_t cv;
    // Current wait: kind 0=none 1=lock 2=condition 3=address 4=synchronization object
    int wkind, woke; uint64_t waddr, wkey; uint32_t wtag; int64_t wres;
    _Atomic int sleeping;      // inside SleepThread's timed sleep (not runnable; used by dm_yield_to_core_peers)
    int yield_pending;         // this caller woke a higher-priority thread pinned to its core: hand off before returning to guest code
    int hand_dirty;            // this thread published its current hand_epoch (note_runnable / StartThread) during the active SVC
    _Atomic uint64_t hand_epoch;   // this thread's current handoff: threads it makes runnable belong to it until its next thread SVC returns (svc_thread)
    struct thr *start_by; uint64_t start_epoch;   // the lower-priority thread on this core whose StartThread holds for this thread, and that handoff (dm_thread_service_request)
    pthread_cond_t hcv; int hwait, hcv_init;   // this thread's handoff wait, initialized on first use (G held)
    struct { struct thr *by; uint64_t epoch; } hand[4]; int nhand;   // the handoffs this thread was made runnable for (its waker's, then those the waker belonged to), until it blocks (note_runnable / hand_leave)
    _Atomic int *host_work;    // points at the thread's dm_host_work (registered when the thread starts)
    int native_wait;          // nesting depth of a blocking native HLE wait (G held)
    int host_owned;            // a guest thread the host created itself (dm_guest_thread_spawn): it waits in host code and is not one of the game's threads
    uint64_t wseq;             // Sequence number of wait registration: at equal priority first come, first woken (same order as the Horizon kernel's KThread wait tree)
    struct thr *next, *wprev;  // Global wait chain (O(1) doubly-linked for tests / dumps)
    struct thr *wb_next, *wb_prev, **whead;   // Bucketed wait chain (g_wait_b[hash] for kinds 1/2/3, g_wait_sync for kind 4)
    struct thr *all;           // All-threads chain (for the state dump)
    int last_svc; uint64_t last_lr;
    int closed, refs;           // Reclaim only after handle close, thread exit and the last reference: synchronization waits and a pause in progress (thr_put)
    uint64_t nsvc;             // SVC count (for the state dump)
    struct lspin { uint32_t owner; uint8_t lost, skip; uint64_t epoch; } lspin[8][2];   // ArbitrateLock: owners this thread may wait out without sleeping (lock_spin), 2-way set-associative by owner handle
    uint8_t lspin_next[8];
    _Atomic uint64_t nlspin, nlspin_lost; uint64_t nlspin_seen, nlspin_lost_seen;   // lock waits that ended while the thread polled the word and those that went on to sleep, with both counts at the last power report (dm_yield_top)
    uint64_t nyield, nyield_seen, nbackoff, nbackoff_seen;   // Yields (SleepThread 0/-1/-2) and those the back-off turned into short sleeps, with both counts at the last power report (dm_yield_top)
    uint64_t nclkyield, nclkyield_seen;       // Yields of clock waits (thr_yield), and their count at the last power report
    uint64_t nspin, nspin_seen, spin_site; const char *spin_mod;   // Spin wait passes (dm_spin_wait; those that yield count in nyield too) and where the last one was
    uint64_t srun_svc, srun_t0, spin_ret;     // Current spin wait: nsvc at its passes, when it began, when the last pass returned
    uint64_t clk_site, clk_svc, clk_sig, clk_t0, clk_ret;   // Current tight clock poll (dm_clock_poll): site, nsvc, x19-x29 signature, run start, last return
    uint32_t clk_run;                         // Consecutive matching tight clock polls at clk_site
    uint64_t cpu_seen_us;                     // CPU time (µs) at the last power report (dm_thread_cpu)
    uint64_t yrun_svc, yrun_yield, yrun_t0, yrun_sigs[4], yrun_tsigs[4], poll_ret;   // Current run of yields: nsvc of the last step, (nsvc + 1) of the last yield (thr_yield; only consecutive yields enter clock_wait), when the run began, and MRU sets of up to 4 distinct step signatures (unmasked and with live clock-tick registers masked; no duplicate eviction); when the last yield or short timed-out wait returned (poll_wait_begin)
    uint8_t yrun_nsig, yrun_ntsig;
    uint64_t yrun_clk;                        // dm_clock_reads at the last yield: a pass that read the clock since makes the yield a clock wait (thr_yield)
    uint64_t cw_sig, cw_run, cw_last, cw_end, cw_per, cw_per2, cw_wake, ncwpred, ncwpred_seen;   // The clock wait followed (clock_wait): its x19–x28, the run it was last seen in, when its last yield returned,
    int cw_ok, cw_pred, cw_after, cw_trip;    // when its last wait ended, the last two periods between ends, when the predicted sleep ended, predicted sleeps (and at the last power report); periods in a row that matched, a predicted sleep in this run, yields after it, waits in a row that ended at the first poll after it
    mach_port_t mport;         // Host thread port (to get CPU time)
    _Atomic int qos_pending;   // SetThreadPriority from another thread changed prio: the thread applies the new class at its next SVC (only a thread can set its own QoS)
    uint32_t qos;
    // Pausing (SetThreadActivity, used by IL2CPP's garbage collector to stop the world): pause_req = requested, paused = stopped for the current request;
    // act_busy / act_waiters serialize SetThreadActivity and GetThreadContext3 on this thread (Horizon's KThread::m_activity_pause_lock) while a pause wait releases G;
    // when stopped inside an SVC the context comes from the gate frame svc_regs (registered on SVC entry),
    // when stopped in guest code the signal handler saves it into ctx_*; pcv lets the requester wait for "stopped", the paused thread wait for "resume",
    // and concurrent activity/context callers wait out an in-flight pause
    _Atomic int pause_req; int paused, act_busy, act_waiters;
    uint64_t *_Atomic svc_regs; uint64_t svc_pc, svc_x18;   // svc_x18: the guest's x18 at SVC entry (its thread slot; the gate frame holds the Apple platform register)
    // SVC exit without G: bit 0 = inside an SVC, bit 1 = a pause was requested. The exit clears bit 0 with one compare-and-swap when bit 1 is clear, and takes G only otherwise;
    // the requester sets bit 1 and treats the thread as stopped only if bit 0 was set, so a thread it counts as stopped in an SVC cannot leave the SVC without G (svc_regs stays valid for GetThreadContext3)
    _Atomic int svc_state;
    sync_ref_t wobjs[MAX_SYNC_OBJECTS]; int wn, widx;   // WaitSynchronization's retained objects (the first wn) and the index the completing signal recorded, independent of handle reuse and guest memory (Horizon: KThread's sync object buffer)
    int ctx_ok; uint64_t ctx_x[29], ctx_fp, ctx_lr, ctx_sp, ctx_pc; uint32_t ctx_pstate, ctx_fpcr, ctx_fpsr; __uint128_t ctx_v[32];
    pthread_cond_t pcv;
    _Atomic int sig_pend;   // wakes of this thread signalled after G is let go and not signalled yet (g_unlock): thr_free waits for them
    uint64_t ls_clk_svc, ls_clk_streak;   // lockstep: the SVC count at the last guest clock read and the reads since (dm_thread_clock_read)
    struct ls_turn { struct ls_turn *next; pthread_cond_t cv; int queued, init, gtimer, gexp, lone; uint64_t gdl; uint32_t key; void *thr; } turn;   // lockstep (below block())
} thr_t;
typedef struct ls_turn ls_turn;
static int g_ls_on;   // DM_LOCKSTEP is running (from the main thread's first instruction); relaxed atomics, GPU and encode threads read it (dm_lockstep_running)
static inline int ls_on(void) { return __atomic_load_n(&g_ls_on, __ATOMIC_RELAXED); }
static void ls_init(ls_turn *e, void *thr, uint32_t key); static void ls_release(ls_turn *e); static void ls_acquire(ls_turn *e); static void ls_enqueue(ls_turn *e);
static int ls_lock_turn(void); static void ls_yield_here(void); static void ls_poll_time(void); static void ls_gpu_settle(void); static void ls_note_wake(thr_t *t, void *ra);
static thr_t *g_all;
extern __thread _Atomic int dm_host_work;   // declared in hle.h too; defined in hle_nvn.c
static _Atomic uint64_t g_preempt_n, g_preempt_ns;   // same-core handoffs: count and total wait (svc_thread)
static int g_core_preempt;   // also check already-runnable peers after every thread SVC (profile / DM_PREEMPT)

static pthread_mutex_t G = PTHREAD_MUTEX_INITIALIZER;
// G is taken, let go and waited on only through g_lock, g_unlock and g_cond_wait. A wake is signalled with G let go: signalled while the waker held G, the woken thread woke
// into G still held and slept again on it (Breath of the Wild's main thread on the Mac: _pthread_mutex_firstfit_lock_slow under its cond_wait, 5-7% of its busy time).
// wake() queues the thread on its waker's short list (t_wdef; past WDEF it signals at once), g_unlock signals the list after the unlock, and g_cond_wait, which can only let
// G go inside the wait, first lets it go and returns as a spurious wakeup. thr_free waits out a signal still in flight to the thread it frees (sig_pend).
enum { WDEF = 8 };
static __thread struct thr *t_wdef[WDEF]; static __thread int t_nwdef;
static inline void wake_signal(struct thr *t) { pthread_cond_signal(&t->cv); atomic_fetch_sub_explicit(&t->sig_pend, 1, memory_order_release); }
static inline void g_lock(void) {
    pthread_mutex_lock(&G);
    if (t_nwdef) die("thread lock: %d wakes still queued from an earlier hold (G let go without g_unlock)", t_nwdef);
}
static inline void g_unlock(void) {
    int n = t_nwdef; struct thr *d[WDEF];
    for (int i = 0; i < n; i++) d[i] = t_wdef[i];
    t_nwdef = 0;
    pthread_mutex_unlock(&G);
    for (int i = 0; i < n; i++) wake_signal(d[i]);
}
// Wait on cv holding G (dl: CLOCK_REALTIME deadline, NULL none); as pthread_cond_wait, it may return early, and every caller rechecks its condition in a loop
static inline int g_cond_wait(pthread_cond_t *cv, const struct timespec *dl) {
    if (t_nwdef) { g_unlock(); g_lock(); return 0; }   // this hold's wakes first, with G let go: a spurious wakeup to the caller
    return dl ? pthread_cond_timedwait(cv, &G, dl) : pthread_cond_wait(cv, &G);
}
#define MAX_H 4096
static struct { int type; void *obj; } g_h[MAX_H];
static pthread_key_t g_keythr;
enum { YRUN_SIGS = 4 };
static uint64_t g_next_id = 0x51;
static thr_t *g_wait;          // All waiting threads (lock / condition / address / synchronization; doubly-linked)
enum { WAIT_BUCKETS = 64, WAIT_MASK = WAIT_BUCKETS - 1 };
static thr_t *g_wait_b[WAIT_BUCKETS];   // Bucketed by lock/address/condvar key (kinds 1/2/3)
static thr_t *g_wait_sync;              // Synchronization object waiters (kind 4)
static inline thr_t **wait_head(int kind, uint64_t a) {
    if (kind == 4) return &g_wait_sync;
    uint64_t x = a >> 2;
    return &g_wait_b[(x ^ (x >> 6) ^ (x >> 12)) & WAIT_MASK];
}

// Counted up, G held, when a thread handle is made or closed or a thread's priority, core, affinity or exit state changes: what a thread noted about another without G holds while it stands (lock_spin_note)
static _Atomic uint64_t g_thr_epoch = 1;
static inline void thr_epoch_bump(void) { atomic_store_explicit(&g_thr_epoch, atomic_load_explicit(&g_thr_epoch, memory_order_relaxed) + 1, memory_order_release); }
static uint32_t h_try_new(int type, void *obj) {     // Caller holds G
    for (int i = 1; i < MAX_H; i++) if (!g_h[i].type) { g_h[i].type = type; g_h[i].obj = obj; if (type == O_THREAD) thr_epoch_bump(); return 0x1000 + i; }
    return 0;
}
static uint32_t h_new(int type, void *obj) {     // Caller holds G
    uint32_t h = h_try_new(type, obj);
    if (!h) die("handle table full");
    return h;
}
static void *h_peek(uint32_t h, int type) {      // Lookup only, no report
    if (h == H_CUR_THREAD && type == O_THREAD) return pthread_getspecific(g_keythr);
    unsigned i = h - 0x1000;
    if (i == 0 || i >= MAX_H || g_h[i].type != type) return NULL;
    return g_h[i].obj;
}
static void *h_get(uint32_t h, int type) {       // Reports if not found (a wrong handle is a real error)
    void *o = h_peek(h, type);
    if (!o) LOG("invalid handle %#x (wanted type %d)", h, type);
    return o;
}
static thr_t *cur(void) {
    thr_t *t = pthread_getspecific(g_keythr);
    if (!t) die("thread SVC called from a non-guest thread");
    return t;
}
// Horizon's per-core priority ordering: a woken higher-priority thread pinned to
// the caller's core runs until it blocks before the signalling thread continues.
// See docs/reference/threads.md, "Same-core wake handoffs", for the movie lifetime failure this prevents.
// svc_thread calls it after waking such a thread. Wait for guest blocking, not a host dispatch snapshot or a wall-clock deadline: neither establishes that the work has finished.
// DM_LOCKSTEP: host memory whose address can reach guest memory comes from fixed regions in allocation order, so it is the same in every run. Host code leaves frame addresses
// in stack slots the game later copies (uninitialised fields, padding), so the host stacks of game threads (pthread, gate and big stacks) are among it: with the kernel's
// placement they differed per run even without ASLR, as host threads come up in a different order, and one such value decided a race in Tears of the Kingdom's job system.
// guest_visible: a range whose address the guest is given as a GPU address (a virtual memory pool), kept below 40 bits from 0x4000000000 in 1 GB steps; else host stacks from
// 2 TB. mmap with the address as a hint places a free range exactly there and never overwrites a taken one (then it is unmapped and the next spot tried), the same way in
// every run while the host's own layout is the same.
// NULL when lockstep is off or no room was found
void *dm_lockstep_vm(size_t len, int guest_visible) {
    if (!dm_lockstep()) return NULL;
    static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER; static uint64_t next_low = 0x4000000000ull, next_high = 0x20000000000ull;
    uint64_t sz = (len + 0x3fff) & ~0x3fffull; void *r = NULL; int tries = 0;
    pthread_mutex_lock(&mu);
    for (; tries < 512 && !r; tries++) {
        uint64_t *next = guest_visible ? &next_low : &next_high; uint64_t at = *next;
        if (guest_visible && at + sz > (1ull << 40)) break;   // a GPU address the guest keeps in 40 bits
        *next = guest_visible ? (at + sz + (1ull << 30) - 1) & ~((1ull << 30) - 1) : at + sz + 0x100000;   // 1 GB aligned; stacks with a 1 MB gap
        void *p = mmap((void *)(uintptr_t)at, (size_t)sz, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
        if (p == (void *)(uintptr_t)at) r = p; else if (p != MAP_FAILED) munmap(p, (size_t)sz);
    }
    pthread_mutex_unlock(&mu);
    if (!r) LOG("[RED] DM_LOCKSTEP: no fixed room for %#zx bytes of host memory: the kernel places them, at a different address in every run", len);
    return r;
}
void dm_thread_mark_host(void) { thr_t *t = pthread_getspecific(g_keythr); if (t) t->host_owned = 1; }
// Holding G. wake() clears wkind before the pthread resumes; it must already count as runnable in that window, even if Mach still reports WAITING / STOPPED.
// Explicit host GPU work and contended native codec locks do not occupy a guest core. Ordinary host dispatch delays and HLE calls do, until a guest wait / sleep / exit or a service request (dm_thread_service_request) says otherwise.
static int thr_runnable(const thr_t *t) {
    return !t->wkind && !t->sleeping && !t->native_wait && !t->pause_req && !(t->host_work && *t->host_work);
}
// Holding G. Whether t was made runnable for self's current handoff (by self, or by a thread that was) and has not blocked since
static int thr_in_handoff(const thr_t *t, const thr_t *self) {
    uint64_t ep = atomic_load_explicit(&self->hand_epoch, memory_order_acquire);
    for (int i = 0; i < t->nhand; i++) if (t->hand[i].by == self && t->hand[i].epoch == ep) return 1;
    return 0;
}
// Holding G. t stopped running guest code on its core (it blocked, exited or was paused): the threads waiting in a handoff it held look again (dm_yield_to_core_peers).
// g_hand_cv is for the waiters of the core_preempt mode (DM_PREEMPT), which wait for every runnable higher-priority peer of their core, not only for those they woke
static pthread_cond_t g_hand_cv = PTHREAD_COND_INITIALIZER;
static int g_hand_waiters;
static _Atomic uint64_t g_hand_timeouts;   // timed rechecks, read by the unlocked thread dump
static void hand_signal(thr_t *t) {
    for (int i = 0; i < t->nhand; i++) {
        thr_t *by = t->hand[i].by;
        if (by->hwait && atomic_load_explicit(&by->hand_epoch, memory_order_acquire) == t->hand[i].epoch) pthread_cond_signal(&by->hcv);
    }
    if (g_hand_waiters) pthread_cond_broadcast(&g_hand_cv);
}
// Holding G. t blocked (a guest wait, a timed sleep, YieldToAnyThread): it gave its core back, so it no longer holds the threads whose handoff made it runnable
static void hand_leave(thr_t *t) { hand_signal(t); t->nhand = 0; t->start_by = NULL; }
// A file system call is a request to fsp-srv on Horizon: svcSendSyncRequest blocks the caller until the service replies, and a lower-priority thread of its core runs meanwhile.
// The host answers in the caller's own thread, so without this the caller never gives up its core and its waker stays held until it blocks or exits. Digimon Story Cyber Sleuth's
// save manager (main+0x16cdf0 and its neighbours) sets its busy flag after StartThread returns, and its priority-38 worker clears it last thing: on Horizon the worker's first request lets
// the priority-44 main thread set the flag long before the worker ends. Held until the worker exited, main set the flag afterwards, for good, and every later slot read was refused.
// The first request of a started thread also waits until its starter is back in guest code, then for about a service round trip; only that time gives this order on Horizon
// too. The wait is bounded: the starter may itself wait for a peer that needs this thread, and it is no error for this thread to go first
// Connecting to a service takes the caller a few round trips, and threads it started on other cores run meanwhile. Mario Tennis Fever's boot stub builds its last decoder thread's arguments on its stack
// (main+0x97c), starts that thread and calls nn::ro::Initialize, then reuses the same stack slots for a string (main+0xa04): on Horizon the thread has read them long before. The host's Initialize
// returns at once, and the pthread started too late and read null (main+0x1dc0, once in a dozen boots). So this waits until the threads started so far have been dispatched
// into guest code, then for a round trip. As in dm_thread_service_request, it models a time; the bound is for a thread the host cannot run
#define SERVICE_CONNECT_WAIT_NS 50000000
void dm_thread_service_connect(void) {
    uint64_t end = now_ns() + SERVICE_CONNECT_WAIT_NS;
    for (;;) {
        int waiting = 0;
        g_lock();
        for (thr_t *t = g_all; t; t = t->all) if (t->started && !t->entered && !t->exited && !t->host_owned) waiting = 1;
        g_unlock();
        if (!waiting || now_ns() >= end) break;
        usleep(50);
    }
    usleep(200);
}
#define SERVICE_START_WAIT_NS 5000000
#define SERVICE_ROUND_TRIP_NS 200000
void dm_thread_service_request(void) {
    thr_t *me = pthread_getspecific(g_keythr);
    if (!me) return;
    g_lock();
    if (!me->nhand) { g_unlock(); return; }
    thr_t *by = me->start_by; uint64_t epoch = me->start_epoch;
    hand_leave(me);
    me->start_by = by;   // thr_free clears it if the starter goes away during the wait
    me->native_wait++;   // not runnable meanwhile: with core_preempt the starter waits for every runnable peer of its core, not only for this handoff
    uint64_t t0 = by ? now_ns() : 0; int back = 0;
    while (me->start_by && now_ns() - t0 < SERVICE_START_WAIT_NS) {
        if (atomic_load_explicit(&me->start_by->hand_epoch, memory_order_acquire) != epoch) { back = 1; break; }
        g_unlock();
        { struct timespec ts = {0, 50000}; nanosleep(&ts, 0); }
        g_lock();
    }
    me->start_by = NULL; me->native_wait--;
    g_unlock();
    if (back) { struct timespec ts = {0, SERVICE_ROUND_TRIP_NS}; nanosleep(&ts, 0); }
}
// A native HLE condition wait is a guest blocking boundary, like a kernel wait.
// Called with the HLE's condition mutex held: the waiter cannot miss a signal
// between publishing its blocked state and pthread_cond_wait releasing that
// mutex. On return it is runnable before it goes back to guest code.
void dm_thread_native_wait(int entering) {
    thr_t *t = pthread_getspecific(g_keythr);
    if (!t) return;
    g_lock();
    if (entering) { t->native_wait++; hand_leave(t); }
    else { if (!t->native_wait) die("unbalanced native HLE wait"); t->native_wait--; }
    if (ls_on() && t->native_wait == !!entering) { ls_turn *e = &t->turn; ls_init(e, t, t->handle); if (entering) ls_release(e); else ls_acquire(e); }   // lockstep: a host wait hands the turn on, at the outermost entry and back at the outermost exit
    g_unlock();
}

// The peers a handoff waits for are the ones it made runnable, not every runnable higher-priority thread of the core. The host runs a
// lower-priority thread beside busy higher-priority threads of its core all the time (it has no per-core scheduler; core_preempt aside),
// and waiting for those threads at a wake had no bound: Tears of the Kingdom's BootupBackgroundWorkThread (priority 58) waited at each
// wake for its core's busy loaders and workers (issue #247: black screen, no texture loaded), and Donkey Kong Country: Tropical Freeze's
// priority-58 job thread for threads that poll with short sleeps (issue #259). all = 1 (core_preempt): every runnable higher-priority peer
// A caller whose affinity mask allows another core does not wait: Horizon's scheduler moves a preempted thread to another core of its mask that runs nothing of higher
// priority (Mesosphere's KScheduler migrates suggested threads), and the host never counts peers the wake did not make runnable as busy. Batman: Arkham Knight's job workers
// (priority 43, mask 0x5) finish a job and signal the main thread (priority 29, core 0), which then spin-waits for the next two jobs it hands them; waiting for it to block
// left both workers in this loop for good, and the game stopped presenting as New Story loaded
// A block, exit or pause signals the waiter. The 50 µs timeout keeps the recheck for changes that don't signal:
// host sleeps, GPU work, and changes to priority or affinity. Only the runnable-state scan can end the handoff.
#define HANDOFF_BACKSTOP_NS 50000
int dm_yield_to_core_peers(int all) {
    thr_t *self = pthread_getspecific(g_keythr); if (!self) return 0;
    if (ls_on()) return 0;   // lockstep decides who runs
    uint64_t bit = 1ull << (__atomic_load_n(&self->core, __ATOMIC_RELAXED) & 63); int waited = 0;   // read without G, as GetCurrentProcessorNumber does
    if (__atomic_load_n(&self->mask, __ATOMIC_RELAXED) & ~bit) return 0;
    g_lock();
    for (;;) {
        int busy = 0;
        for (thr_t *t = g_all; t && !busy; t = t->all)
            if (t != self && t->started && !t->exited && !t->host_owned && t->mask == bit && t->prio < self->prio && thr_runnable(t) && (all || thr_in_handoff(t, self))) busy = 1;
        if (!busy) break;
        waited = 1;
        struct timespec dl;
        clock_gettime(CLOCK_REALTIME, &dl);
        dl.tv_nsec += HANDOFF_BACKSTOP_NS;
        if (dl.tv_nsec >= 1000000000) { dl.tv_sec++; dl.tv_nsec -= 1000000000; }
        int rc;
        if (all) {
            g_hand_waiters++;
            rc = g_cond_wait(&g_hand_cv, &dl);
            g_hand_waiters--;
        } else {
            if (!self->hcv_init) {
                rc = pthread_cond_init(&self->hcv, NULL);
                if (rc) die("handoff condition variable: %s", strerror(rc));
                self->hcv_init = 1;
            }
            self->hwait = 1;
            rc = g_cond_wait(&self->hcv, &dl);
            self->hwait = 0;
        }
        if (rc == ETIMEDOUT) atomic_fetch_add_explicit(&g_hand_timeouts, 1, memory_order_relaxed);
    }
    g_unlock();
    return waited;
}
// Take a host lock that an HLE call holds while it runs guest code. A guest thread waiting for it is in a native HLE wait (dm_thread_native_wait), blocked as it would be
// on the guest-visible lock the SDK's own code uses there, so it does not hold a same-core handoff: Kirby and the Forgotten Land's guide movies froze the game when the movie decoder's decode lock was held across the
// "input available" SignalEvent, the signal woke the priority-44 movie threads of core 0, and the signaller (a priority-46 job worker) waited for its woken input thread,
// which was itself waiting for that lock (hle_movie.c md_pump)
void dm_host_lock(pthread_mutex_t *m) {
    if (!pthread_mutex_trylock(m)) return;
    // Lockstep: a game thread on turn waits for the holder in turn (the holder needs a turn to get on), not in a host wait whose wake-up decided where it rejoined the queue
    // (Tears of the Kingdom's audio render thread against an update holding the renderer lock)
    if (ls_on()) while (ls_lock_turn()) if (!pthread_mutex_trylock(m)) return;
    dm_thread_native_wait(1);
    pthread_mutex_lock(m);
    dm_thread_native_wait(0);
}

// ---------- Wait primitives (called holding G) ----------
static inline void wait_link(thr_t *t) {
    t->wprev = NULL; t->next = g_wait;
    if (g_wait) g_wait->wprev = t;
    g_wait = t;
    thr_t **h = wait_head(t->wkind, t->wkind == 2 ? t->wkey : t->waddr);
    t->whead = h; t->wb_prev = NULL; t->wb_next = *h;
    if (*h) (*h)->wb_prev = t;
    *h = t;
}
static inline void wait_unlink(thr_t *t) {
    if (t->whead) {
        if (t->wb_prev) t->wb_prev->wb_next = t->wb_next; else *t->whead = t->wb_next;
        if (t->wb_next) t->wb_next->wb_prev = t->wb_prev;
        t->whead = NULL; t->wb_prev = t->wb_next = NULL;
    }
    if (t->wprev) t->wprev->next = t->next;
    else if (g_wait == t) g_wait = t->next;
    if (t->next) t->next->wprev = t->wprev;
    t->wprev = t->next = NULL;
}
// Pick a waiter in kernel order: numerically lower priority first, at equal priority the earlier registered first (holding G). kind 1 matches by lock address, 2 by condition key, 3 by address
static uint64_t g_wseq;
static thr_t *pick(int kind, uint64_t a) {
    thr_t *b = NULL;
    for (thr_t *t = *wait_head(kind, a); t; t = t->wb_next) {
        if (t->wkind != kind || (kind == 2 ? t->wkey : t->waddr) != a) continue;
        if (!b || t->prio < b->prio || (t->prio == b->prio && t->wseq < b->wseq)) b = t;
    }
    return b;
}
// Holding G. Starting a thread makes it runnable just as waking a waiter does;
// neither operation promises that an equal-priority or other-core peer has run.
// t joins the waker's current handoff and those the waker is part of: Metroid Dread's main thread (priority 44) waits for its movie dispatcher (30),
// and for the worker (30) the dispatcher wakes in turn, though the dispatcher's wake of an equal-priority thread is no handoff of its own
static void note_runnable(thr_t *t) {
    thr_t *self = pthread_getspecific(g_keythr);
    t->nhand = 0;
    if (!self || self == t || t->host_owned) return;
    t->hand[t->nhand].by = self; t->hand[t->nhand++].epoch = atomic_load_explicit(&self->hand_epoch, memory_order_relaxed);
    self->hand_dirty = 1;
    for (int i = 0; i < self->nhand && t->nhand < 4; i++)
        if (self->hand[i].by != t && atomic_load_explicit(&self->hand[i].by->hand_epoch, memory_order_acquire) == self->hand[i].epoch) t->hand[t->nhand++] = self->hand[i];   // only handoffs still in progress
    if (t->prio < self->prio && t->mask == 1ull << (self->core & 63) && !(self->mask & ~t->mask)) self->yield_pending = 1;   // a waker that can run on another core is not held (dm_yield_to_core_peers)
}
// Holding G: signal t's condition once this hold of G ends (g_unlock / g_cond_wait), or now when the list is full
static void wake_queue(thr_t *t) {
    if (t_nwdef < WDEF) { atomic_fetch_add_explicit(&t->sig_pend, 1, memory_order_relaxed); t_wdef[t_nwdef++] = t; }
    else pthread_cond_signal(&t->cv);
}
// ---------- Lockstep (DM_LOCKSTEP=1): one game thread at a time, in an order the game's own actions decide ----------
// From the main thread's first instruction, a game thread runs guest code only on its turn. It hands the turn on only at fixed points: a wait, a sleep, a yield, a spin-wait pass,
// every 64th clock read of a busy wait, a host wait, its exit, an SVC that woke a higher-priority thread pinned to its core (ls_core_handoff). A thread joins the queue when another wakes or starts it (at that point of the order), when its timeout or sleep
// expires, or when it yields (at the back). The turn goes round six cores: after the core that had it last, the next core with a thread queued, and on that core the first one
// in Horizon priority order. A thread alone on its core gets its turns while higher-priority threads on other cores keep working, as on the console (with one queue for all,
// Tears of the Kingdom's main thread loaded a table only after its boot worker had sized an array from it, and the world load crashed on the empty array). Timeouts and sleeps run
// on the guest clock: when nobody is queued, the GPU's work is waited out and the clock moves to the earliest deadline. Before a thread on turn does anything that can hand the
// turn on, the GPU comes to rest (dm_nvn_gpu_settle), so what the GPU writes into guest memory lands at a fixed point of the order. A run in lockstep is the same in every run
// given the same input; it is also slower (one core, the GPU waited for), so it is for exact replays (DM_REC / DM_KEYS) and comparisons, not for play or benchmarks
static const char *thr_name(thr_t *t, char *buf, size_t n);
// Lockstep's other parts (hle_os.c: the clock and the entropy count; nvn_queue.inc and hle_nvn.c: the GPU's rest and drain; nvn_mtl.m: the publish hash). A test that links
// this file without them runs without lockstep (DM_LOCKSTEP is not set there), and these defaults are never called
__attribute__((weak)) void dm_det_advance_to(uint64_t g) { (void)g; }
__attribute__((weak)) int dm_ctl_paused(void) { return 0; }   // hle_hid.c: DM_CTL stands the game at a read (no turn moves meanwhile, by design)
__attribute__((weak)) void dm_lockstep_clock_start(void) {}
__attribute__((weak)) uint64_t dm_entropy_count(void) { return 0; }
__attribute__((weak)) void dm_nvn_drain_all(void) {}
__attribute__((weak)) void dm_nvn_gpu_settle(void) {}
__attribute__((weak)) _Atomic uint64_t dm_pub_fnv;
__attribute__((weak)) uint64_t dm_gpu_settles, dm_gpu_settle_ns;
__attribute__((weak)) uint64_t dm_guest_frame(void) { return 0; }
static ls_turn *g_ls_holder, *g_ls_head, *g_ls_tail; static int g_ls_lastcore;
static uint64_t g_ls_handoffs, g_ls_adv, g_ls_yields, g_ls_hostwakes, g_ls_seq = 0xcbf29ce484222325ull;   // g_ls_seq: FNV-1a over the order of turns (thread handles)
#define LS_HOST_MAX 16
static ls_turn g_ls_host[LS_HOST_MAX]; static int g_ls_nhost;
int dm_lockstep_running(void) { return ls_on(); }
static void ls_init(ls_turn *e, void *thr, uint32_t key) { if (!e->init) { pthread_cond_init(&e->cv, NULL); e->init = 1; } e->thr = thr; if (key) e->key = key; }
static int ls_prio(const ls_turn *e) { return e->thr ? ((const thr_t *)e->thr)->prio : -1; }   // a host entry before every game thread
#define LS_CORES 6   // Switch 2 titles use cores 4 and 5 (core mask 0x3f, threads.md); a Switch 1 game leaves them empty, and the rotation skips empty cores
static int ls_core(const ls_turn *e) { const thr_t *t = e->thr; return t ? (int)((unsigned)t->core % LS_CORES) : -1; }
static void ls_enqueue_back(ls_turn *e) {   // holding G: behind everybody, whatever its priority (a yield, a poll)
    if (e->queued || g_ls_holder == e) return;
    e->next = NULL; e->queued = 1; if (g_ls_tail) g_ls_tail->next = e; else g_ls_head = e; g_ls_tail = e;
}
static void ls_enqueue_at(ls_turn *e, int front) {   // holding G: by Horizon priority (lower value first); within one, after its equals or (front) before them
    if (e->queued || g_ls_holder == e) return;
    e->next = NULL; e->queued = 1;
    ls_turn **pp = &g_ls_head; int p = ls_prio(e);
    while (*pp && (front ? ls_prio(*pp) < p : ls_prio(*pp) <= p)) pp = &(*pp)->next;
    e->next = *pp; *pp = e; if (!e->next) g_ls_tail = e;
}
static void ls_enqueue(ls_turn *e) { ls_enqueue_at(e, 0); }
static void ls_unlink(ls_turn **pp, ls_turn *prev) { ls_turn *e = *pp; *pp = e->next; if (g_ls_tail == e) g_ls_tail = prev; e->queued = 0; e->next = NULL; }
static ls_turn *ls_pop_head(void) { ls_turn *e = g_ls_head; if (e) ls_unlink(&g_ls_head, NULL); return e; }
static ls_turn *ls_pop_next(void) {   // holding G: host entries first, then round the cores
    if (!g_ls_head || ls_core(g_ls_head) < 0) return ls_pop_head();
    for (int k = 1; k <= LS_CORES; k++) {
        int c = (g_ls_lastcore + k) % LS_CORES; ls_turn **pp = &g_ls_head, *prev = NULL;
        for (; *pp; prev = *pp, pp = &(*pp)->next) if (ls_core(*pp) == c) { ls_turn *e = *pp; ls_unlink(pp, prev); g_ls_lastcore = c; return e; }
    }
    return ls_pop_head();
}
static int ls_earlier(const ls_turn *a, const ls_turn *b) { return a->gdl < b->gdl || (a->gdl == b->gdl && a->key < b->key); }
static ls_turn *ls_next_deadline(void) {   // holding G: the earliest pending deadline (ties by key: thread handle, host entries after)
    ls_turn *m = NULL;
    for (thr_t *t = g_all; t; t = t->all) if (t->turn.gtimer && !t->turn.gexp && (!m || ls_earlier(&t->turn, m))) m = &t->turn;
    for (int i = 0; i < g_ls_nhost; i++) if (g_ls_host[i].gtimer && !g_ls_host[i].gexp && (!m || ls_earlier(&g_ls_host[i], m))) m = &g_ls_host[i];
    return m;
}
static void ls_expire(uint64_t g) {   // holding G: every deadline at or before g expires and joins the queue, earliest first
    for (ls_turn *m; (m = ls_next_deadline()) && m->gdl <= g; ) {
        m->gexp = 1; ls_enqueue(m);
        if (m->thr) pthread_cond_signal(&((thr_t *)m->thr)->cv); else pthread_cond_signal(&m->cv);
    }
}
// DM_LOCKSTEP_TRACE=<file>[:<first frame>]: 60000 handoffs from that frame (previous holder, next, the code that handed the turn on, guest ns, what the previous holder waits on),
// written at the first present after it is full; diff two runs for the first handoff that differs (host addresses in the wait column differ per process)
typedef struct { uint32_t from, to; uintptr_t why; uint64_t g, waddr; int wkind; } ls_trace_ent;
static ls_trace_ent *g_ls_tr; static uint32_t g_ls_trn, g_ls_from; static uint64_t g_ls_waddr, g_ls_tr_from; static int g_ls_wkind; static char g_ls_tr_path[512];
static void ls_trace(ls_turn *n, void *why) {
    static int on = -1; static uint64_t from; static char path[512];
    if (on < 0) { const char *v = getenv("DM_LOCKSTEP_TRACE"); on = v && *v; if (on) { strlcpy(path, v, sizeof path); char *c = strrchr(path, ':'); if (c && c[1] >= '0' && c[1] <= '9') { from = strtoull(c + 1, NULL, 10); *c = 0; } } }
    if (on && dm_guest_frame() >= from && g_ls_trn < 60000) {
        if (!g_ls_tr && !(g_ls_tr = calloc(60000, sizeof *g_ls_tr))) on = 0;
        else { g_ls_tr[g_ls_trn++] = (ls_trace_ent){g_ls_from, n->key, (uintptr_t)why, guest_ns(), g_ls_waddr, g_ls_wkind};
            if (g_ls_trn == 60000) { g_ls_tr_from = from; strlcpy(g_ls_tr_path, path, sizeof g_ls_tr_path); } }   // full: written at the next present (ls_trace_write)
    }
    g_ls_from = n->key; g_ls_waddr = 0; g_ls_wkind = 0;
}
static void ls_trace_write(void) {   // holding G, from a present: not on a thread's exit stack, which may be small
    if (g_ls_trn < 60000 || !*g_ls_tr_path) return;
    FILE *f = fopen(g_ls_tr_path, "w");
    if (!f) LOG("[RED] DM_LOCKSTEP_TRACE: cannot write %s", g_ls_tr_path);
    for (uint32_t i = 0; f && i < g_ls_trn; i++) { Dl_info a = {0}; dladdr((void *)g_ls_tr[i].why, &a);
        fprintf(f, "%u %#x>%#x %s+%#lx %llu w%d:%llx\n", i, g_ls_tr[i].from, g_ls_tr[i].to, a.dli_sname ? a.dli_sname : "?", a.dli_saddr ? (unsigned long)(g_ls_tr[i].why - (uintptr_t)a.dli_saddr) : 0,
                (unsigned long long)g_ls_tr[i].g, g_ls_tr[i].wkind, (unsigned long long)g_ls_tr[i].waddr); }
    if (f) { fclose(f); LOG("DM_LOCKSTEP_TRACE: 60000 handoffs from frame %llu written to %s", (unsigned long long)g_ls_tr_from, g_ls_tr_path); }
    *g_ls_tr_path = 0;
}
static void ls_pass(void) {   // holding G: the turn is free; give it to the next queued thread, or move the clock to the next deadline when nobody is queued
    if (g_ls_holder) return;
    ls_turn *n = ls_pop_next();
    if (!n) {   // nobody queued: first wait out all GPU work (a thread waiting on it with a timeout must not see the clock jump past it), with the turn reserved meanwhile
        static ls_turn drain;
        g_ls_holder = &drain; g_unlock(); dm_nvn_drain_all(); g_lock(); g_ls_holder = NULL;
        n = ls_pop_head();
    }
    if (!n) for (thr_t *t = g_all; t; t = t->all) if (t->started && !t->exited && t->native_wait) return;   // a game thread in a host wait comes back by itself: no clock jump meanwhile
    if (!n) { ls_turn *m = ls_next_deadline();
        if (m) { uint64_t g = guest_ns(); if (m->gdl > g) { g_ls_adv++; dm_det_advance_to(m->gdl); } ls_expire(guest_ns()); n = ls_pop_head(); } }
    if (n) { ls_trace(n, __builtin_return_address(0)); g_ls_holder = n; g_ls_handoffs++; g_ls_seq = (g_ls_seq ^ n->key) * 0x100000001b3ull; pthread_cond_signal(&n->cv); }
}
static void ls_release(ls_turn *e) {   // holding G: hand the turn on; a thread that blocks while queued gives up its place
    e->lone = 0; if (e->thr) { g_ls_waddr = ((thr_t *)e->thr)->waddr; g_ls_wkind = ((thr_t *)e->thr)->wkind; }
    if (g_ls_holder == e) { g_ls_holder = NULL; ls_pass(); return; }
    if (e->queued) { ls_turn **pp = &g_ls_head, *prev = NULL; while (*pp && *pp != e) { prev = *pp; pp = &(*pp)->next; } if (*pp) ls_unlink(pp, prev); }
}
// Where the thread on turn is now (a guest loop that never hands the turn on names itself: module+offset); its pc is read while it runs, as the hitch dump does
static void ls_holder_pc(const thr_t *o, char *b, size_t n) {
    arm_thread_state64_t st; mach_msg_type_number_t c = ARM_THREAD_STATE64_COUNT; Dl_info di = {0}; *b = 0;
    if (!o->mport || thread_get_state(o->mport, ARM_THREAD_STATE64, (thread_state_t)&st, &c) != KERN_SUCCESS) return;
    uint64_t pc = __darwin_arm_thread_state64_get_pc(st); module_t *m = module_of((void *)pc);
    if (m) snprintf(b, n, " at %s+%#llx", m->name, (unsigned long long)(pc - (uint64_t)m->base));
    else if (dladdr((void *)pc, &di) && di.dli_sname) snprintf(b, n, " at %s (host)", di.dli_sname);
    else snprintf(b, n, " at %#llx", (unsigned long long)pc);
}
static void ls_wait_turn(ls_turn *e) {   // holding G: until e has the turn
    int warned = 0;
    while (g_ls_holder != e) {
        struct timespec dl; clock_gettime(CLOCK_REALTIME, &dl); dl.tv_sec += 2;
        if (g_cond_wait(&e->cv, &dl) == ETIMEDOUT && !warned && g_ls_holder != e && !dm_ctl_paused()) { warned = 1; thr_t *o = g_ls_holder && g_ls_holder->thr ? g_ls_holder->thr : NULL;
            char pc[160] = ""; if (o) ls_holder_pc(o, pc, sizeof pc);
            LOG("[RED] DM_LOCKSTEP: %#x has waited 2 s for its turn, held by %s%#x%s", e->key, o ? "" : "a host entry or nobody, ", o ? o->handle : (g_ls_holder ? g_ls_holder->key : 0), pc); }
    }
}
static void ls_acquire(ls_turn *e) {   // holding G
    if (g_ls_holder == e) return;
    if (!g_ls_holder && !g_ls_head) { g_ls_holder = e; return; }
    ls_enqueue(e); if (!g_ls_holder) ls_pass();
    ls_wait_turn(e);
}
// Holding G, nobody else queued: a thread that waits alone moves the clock 100 µs, at most to the next deadline, which then expires. Without it a thread that spins alone
// on something a guest-clock sleeper does would spin forever, as nothing else moves the clock between presents. Only while a deadline is pending and no game thread is in a
// host wait: a spin on something host-timed (a host wait's return) leaves the clock alone, as ls_pass does, so its length never reaches the clock
static void ls_lone_time(void) {
    ls_turn *m = ls_next_deadline(); if (!m) return;
    for (thr_t *t = g_all; t; t = t->all) if (t->started && !t->exited && t->native_wait) return;
    uint64_t g = guest_ns() + 100000; if (m->gdl < g) g = m->gdl;
    g_ls_adv++; dm_det_advance_to(g); ls_expire(guest_ns());
}
static void ls_yield(ls_turn *e) {   // holding G: to the back of the queue, when anybody else is queued; 64 yields alone with no handoff between move the clock (ls_lone_time)
    if (g_ls_holder != e) { ls_acquire(e); return; }
    if (!g_ls_head) { if (++e->lone < 64) return; ls_lone_time(); if (!g_ls_head) { e->lone = 0; return; } }
    e->lone = 0; g_ls_yields++; g_ls_holder = NULL; ls_enqueue_back(e); ls_pass(); ls_wait_turn(e);
}
// Holding G, at an SVC's return: the caller woke or started a higher-priority thread pinned to its own core (yield_pending, note_runnable). Horizon runs that thread first
// (dm_yield_to_core_peers, the same-core handoff) and resumes the caller before the other threads of its priority (a preempted thread stays at the front of its level): the turn
// goes on with the caller's core next, where the woken thread is the first in priority order, and the caller queues at the front of its priority, so on its core it runs next
// once the higher-priority threads there have handed the turn on. Only while such a thread is still queued: one the caller woke before it blocked in the same SVC has had its turn
static void ls_core_handoff(thr_t *me) {
    ls_turn *e = &me->turn, *q = g_ls_head; uint64_t bit = 1ull << (me->core & 63);
    if (g_ls_holder != e) return;
    for (; q; q = q->next) { const thr_t *t = q->thr; if (t && t->mask == bit && t->prio < me->prio) break; }
    if (!q) return;
    g_ls_lastcore = (ls_core(e) + LS_CORES - 1) % LS_CORES; e->lone = 0; g_ls_holder = NULL; ls_enqueue_at(e, 1); ls_pass(); ls_wait_turn(e);
}
static ls_turn *ls_me(void) { thr_t *me = pthread_getspecific(g_keythr); if (!me) return NULL; ls_init(&me->turn, me, me->handle); return &me->turn; }
static void ls_yield_here(void) { ls_turn *e = ls_me(); if (!e) return; g_lock(); ls_yield(e); g_unlock(); }
// A thread that waits for time by polling (a yield whose pass read the clock, a busy clock read): before the first present the clock moves 100 µs on each such poll; after
// it the presents move it, and a poll with nobody else queued moves it as a lone wait does (ls_lone_time)
static void ls_poll_time(void) {
    ls_turn *e = ls_me(); if (!e) return;
    g_lock();
    if (!dm_guest_frame()) dm_det_advance_to(guest_ns() + 100000);
    else if (g_ls_holder == e && !g_ls_head) ls_lone_time();
    ls_yield(e); g_unlock();
}
// dm_host_lock's turn: to the back of the queue; when nobody else is queued, the clock first moves to the next deadline (the lock's holder may sleep). 0: not a game thread on
// turn, or nobody queued and no deadline. A lock held by a host thread outside the run order makes the number of passes host timing: such locks are not lockstep-safe
static int ls_lock_turn(void) {
    ls_turn *e = ls_me(); if (!e) return 0;
    g_lock();
    if (g_ls_holder != e) { g_unlock(); return 0; }
    if (!g_ls_head) { ls_turn *m = ls_next_deadline(); if (!m) { g_unlock(); return 0; }   // no sleeper to wait for: the caller blocks on the lock (a host wait)
        if (m->gdl > guest_ns()) { g_ls_adv++; dm_det_advance_to(m->gdl); } ls_expire(guest_ns()); }
    if (g_ls_head) { g_ls_yields++; g_ls_holder = NULL; ls_enqueue_back(e); ls_pass(); ls_wait_turn(e); }
    g_unlock(); return 1;
}
// The GPU comes to rest before the thread on turn does anything that can hand the turn on (an SVC, a clock read): not under G, Metal's completion path can take it
static void ls_gpu_settle(void) {
    thr_t *g = pthread_getspecific(g_keythr); if (!g || g_ls_holder != &g->turn) return;
    dm_nvn_gpu_settle();
}
// An NVN call the game reads GPU results after (nvn_queue_wait_range): 1 when the caller is the thread on turn and the GPU is now at rest
int dm_lockstep_gpu_settle(void) { thr_t *g = pthread_getspecific(g_keythr); if (!ls_on() || !g || g_ls_holder != &g->turn) return 0; dm_nvn_gpu_settle(); return 1; }
static __thread ls_turn *t_ls_host;   // the host entry this host thread runs as (dm_lockstep_host_begin to _end)
static void ls_note_wake(thr_t *t, void *ra) {   // a wake by anybody but the thread or host entry on turn (a host thread, at a host-chosen moment): counted, the first 20 named
    thr_t *self = pthread_getspecific(g_keythr);
    if ((self && g_ls_holder == &self->turn) || (t_ls_host && g_ls_holder == t_ls_host)) return;
    if (++g_ls_hostwakes <= 20) { Dl_info di = {0}; dladdr(ra, &di); char nm[64] = ""; pthread_getname_np(pthread_self(), nm, sizeof nm);
        LOG("[RED] DM_LOCKSTEP: wake of %#x not by the thread on turn: from %s+%#lx on host thread '%s'", t->handle, di.dli_sname ? di.dli_sname : "?", di.dli_saddr ? (unsigned long)((uintptr_t)ra - (uintptr_t)di.dli_saddr) : 0, nm); }
}
// Each present (dm_guest_frame_tick, after the clock's step): expire the deadlines it passed. DM_LOCKSTEP_FINGERPRINT=<frames> (default 30, 0 off): a line every that many frames
// with the handoff count, the order's hash, the guest clock, the entropy calls, the hash of what the GPU wrote into guest memory, the yields and the clock moves, identical in
// two runs up to the first that differs; the GPU waits and their milliseconds after them are host timing
void dm_lockstep_frame(void) {
    if (!ls_on()) return;
    g_lock();
    ls_expire(guest_ns()); ls_trace_write();
    static long fp = -1; if (fp < 0) { const char *v = getenv("DM_LOCKSTEP_FINGERPRINT"); fp = v ? atol(v) : 30; }
    uint64_t f = dm_guest_frame();
    if (fp > 0 && f % (uint64_t)fp == 0) LOG("[lockstep] frame %llu handoffs %llu seq %016llx guest %llu entropy %llu pub %016llx yields %llu adv %llu gpu-waits %llu %.0fms",
        (unsigned long long)f, (unsigned long long)g_ls_handoffs, (unsigned long long)g_ls_seq, (unsigned long long)guest_ns(), (unsigned long long)dm_entropy_count(),
        (unsigned long long)atomic_load(&dm_pub_fnv), (unsigned long long)g_ls_yields, (unsigned long long)g_ls_adv, (unsigned long long)dm_gpu_settles, dm_gpu_settle_ns / 1e6);
    g_unlock();
}
// Host entries (the audio renderer on a host thread): wait for a guest-clock deadline and the turn, run, hand it on. On a game thread it sleeps on the guest clock instead
int dm_lockstep_host_slot(uint64_t *now) {   // a host entry, and the guest clock now (its first deadline's base)
    g_lock(); int i = g_ls_nhost < LS_HOST_MAX ? g_ls_nhost++ : -1; if (i >= 0) ls_init(&g_ls_host[i], NULL, 0x10000u + (uint32_t)i); *now = guest_ns(); g_unlock();
    if (i < 0) LOG("[RED] DM_LOCKSTEP: more than %d host entries; this one runs outside the run order, at host-chosen moments", LS_HOST_MAX); return i; }
uint64_t dm_lockstep_guest_base(void) { g_lock(); uint64_t g = guest_ns(); g_unlock(); return g; }   // a game thread's first deadline's base (the audio renderers): no host slot, as its host_begin sleeps on the guest clock
void dm_lockstep_host_begin(int slot, uint64_t gdl) {
    thr_t *me = pthread_getspecific(g_keythr);
    if (me) {
        g_lock(); ls_turn *t = &me->turn; ls_init(t, me, me->handle);
        if (guest_ns() < gdl) { t->gdl = gdl; t->gexp = 0; t->gtimer = 1; me->sleeping = 1; ls_release(t); while (!t->gexp) g_cond_wait(&me->cv, NULL); t->gtimer = 0; me->sleeping = 0; }
        ls_acquire(t); g_unlock(); return;
    }
    if (slot < 0) return;
    ls_turn *e = &g_ls_host[slot];
    g_lock(); e->gdl = gdl; e->gexp = 0; e->gtimer = 1;
    while (!e->gexp) g_cond_wait(&e->cv, NULL);   // expired only at a fixed point of the order (ls_expire), never when its host thread happens to see the clock past gdl
    e->gtimer = 0; ls_acquire(e); t_ls_host = e; g_unlock();
}
void dm_lockstep_host_end(int slot) { if (slot < 0 || pthread_getspecific(g_keythr)) return; g_lock(); t_ls_host = NULL; ls_release(&g_ls_host[slot]); g_unlock(); }
// A guest clock read (hle_os.c guest_clock_read_wait): before the first present each read moves the clock 2 µs, so spans the game measures in start-up are not zero; a run of
// 64 reads with no SVC between is a busy wait on the clock, which polls for time (ls_poll_time)
void dm_thread_clock_read(void) {
    thr_t *me = pthread_getspecific(g_keythr); if (!me || !ls_on()) return;
    ls_gpu_settle();
    if (!dm_guest_frame()) dm_det_advance_to(guest_ns() + 2000);
    if (me->ls_clk_svc != me->nsvc) { me->ls_clk_svc = me->nsvc; me->ls_clk_streak = 0; }
    if (++me->ls_clk_streak % 64 == 0) ls_poll_time();
}
static void wake(thr_t *t, int64_t res) {
    wait_unlink(t); t->wkind = 0; t->woke = 1; t->wres = res; wake_queue(t);
    if (ls_on()) { ls_init(&t->turn, t, t->handle); ls_enqueue(&t->turn); ls_note_wake(t, __builtin_return_address(0)); }   // lockstep: queued in the order of the wakes
    note_runnable(t);
}
// Suspend until woken or timed out (ns<0 infinite, 0 immediate timeout); returns wres or R_TIMEOUT.
// Relative timeouts use host time even in replay: this wait may hold up the next present that advances the guest clock.
static int64_t block(thr_t *t, int kind, int64_t ns) {
    t->wkind = kind; t->woke = 0; t->wseq = ++g_wseq; wait_link(t);
    if (ns == 0) { wait_unlink(t); t->wkind = 0; return R_TIMEOUT; }
    hand_leave(t);
    if (ls_on()) {   // lockstep: hand the turn on; a timeout runs on the guest clock
        ls_turn *e = &t->turn; ls_init(e, t, t->handle);
        if (ns > 0) { e->gdl = guest_ns() + (uint64_t)ns; e->gexp = 0; e->gtimer = 1; }
        ls_release(e);
        while (!t->woke && !(ns > 0 && e->gexp)) g_cond_wait(&t->cv, NULL);
        e->gtimer = 0; int to = !t->woke;
        if (to) { wait_unlink(t); t->wkind = 0; }
        ls_acquire(e);
        return to ? R_TIMEOUT : t->wres;
    }
    struct timespec dl;
    if (ns > 0) { clock_gettime(CLOCK_REALTIME, &dl); dl.tv_sec += ns / 1000000000; dl.tv_nsec += ns % 1000000000;
                  if (dl.tv_nsec >= 1000000000) { dl.tv_sec++; dl.tv_nsec -= 1000000000; } }
    while (!t->woke) {
        int rc = g_cond_wait(&t->cv, ns > 0 ? &dl : NULL);
        if (rc == ETIMEDOUT && !t->woke) { wait_unlink(t); t->wkind = 0; return R_TIMEOUT; }
    }
    return t->wres;
}

// ---------- Locks ----------
static inline uint32_t ld32(uint64_t a) { return __atomic_load_n((uint32_t *)a, __ATOMIC_SEQ_CST); }
static inline uint64_t ld64(uint64_t a) { return __atomic_load_n((uint64_t *)a, __ATOMIC_SEQ_CST); }
static inline void st32(uint64_t a, uint32_t v) { __atomic_store_n((uint32_t *)a, v, __ATOMIC_SEQ_CST); }
static inline int cas32(uint64_t a, uint32_t *exp, uint32_t v) { return __atomic_compare_exchange_n((uint32_t *)a, exp, v, 0, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST); }

// Release the lock at addr: hand it to the first thread waiting on it, or clear it to zero (holding G)
static void lock_handoff(uint64_t addr) {
    thr_t *w = pick(1, addr); int more = 0;
    if (!w) { st32(addr, 0); return; }
    for (thr_t *t = *wait_head(1, addr); t; t = t->wb_next) if (t != w && t->wkind == 1 && t->waddr == addr) { more = 1; break; }
    st32(addr, w->wtag | (more ? WAITERS_BIT : 0));
    wake(w, 0);
}
// Make t take the lock at addr: if free, it gets it directly and is woken, otherwise set the waiters bit and turn into a lock wait (holding G).
// Returns 0, or the word before the bit was set when its owner handle names no thread: Horizon (KConditionVariable::SignalImpl) sets the bit, then waits only behind
// the thread the old word names, and ends the wait with InvalidState when there is none. The host used to make t a lock waiter behind no thread
static uint32_t lock_acquire_for(thr_t *t, uint64_t addr, uint32_t tag) {
    uint32_t v = ld32(addr);
    for (;;) {
        if (v == 0) { if (cas32(addr, &v, tag)) { wake(t, 0); return 0; } continue; }
        if (cas32(addr, &v, v | WAITERS_BIT)) break;
    }
    if (!h_peek(v & ~WAITERS_BIT, O_THREAD)) { wake(t, R_BAD_STATE); return v; }   // v & ~WAITERS_BIT is never the pseudo handle, which has that bit
    wait_unlink(t);
    t->wkind = 1; t->waddr = addr; t->wtag = tag;      // Re-bucketed from condition wait to lock wait
    t->wseq = ++g_wseq;                                // The kernel inserts it anew into the lock owner's wait queue: at equal priority it goes after the existing lock waiters
    wait_link(t);
    return 0;
}

// ---------- Threads ----------
extern void dm_thread_enter(uint64_t entry, uint64_t arg, uint64_t sp);   // entry.S
uint32_t (*dm_thread_tick_fn)(void);   // Gets the current game tick; registered when diag.c initializes (unit tests do not register it, the tick number is recorded as 0)
void crash_thread_init(void);
void guest_thread_init(void);   // thread.c: the single place that sets the per-thread TSD slots (x18, TLS, TLR)
void guest_thread_set_handle(uint32_t handle);   // thread.c: CurrentThreadHandle at TLR[0x110] (Horizon/SDK 22+)
void guest_gate_stack(int own_stack);   // thread.c: the thread's gate slot and the stack its SVCs run on
// Switch priority → QoS class (DM_QOS_MAP=1; off by default until a phone A/B shows it saves power without dropping frames). Otherwise every guest thread runs at user-interactive
// whatever its priority, and the performance controller keeps all of them on fast cores at high clocks. Bands: priority <= e1 (the main thread is 44) user-interactive, <= e2 user-initiated,
// above that utility; DM_QOS_EDGES=e1,e2 moves them (default 44,59). Read once in svc_thread_main_init, before any other guest thread exists
static int g_qos_map, g_qos_e1 = 44, g_qos_e2 = 59;
static void qos_map_init(void) {
    const char *e = getenv("DM_QOS_MAP"), *d = getenv("DM_QOS_EDGES"); g_qos_map = e && atoi(e);
    if (d) sscanf(d, "%d,%d", &g_qos_e1, &g_qos_e2);
    if (g_qos_map) LOG("DM_QOS_MAP=1: guest threads get QoS by priority (≤%d interactive, ≤%d user-initiated, the rest utility)", g_qos_e1, g_qos_e2);
}
int dm_qos_map_on(void) { return g_qos_map; }
static qos_class_t prio_qos(int prio) {
    if (!g_qos_map) return QOS_CLASS_USER_INTERACTIVE;
    return prio <= g_qos_e1 ? QOS_CLASS_USER_INTERACTIVE : prio <= g_qos_e2 ? QOS_CLASS_USER_INITIATED : QOS_CLASS_UTILITY;
}
static void qos_apply(thr_t *t) {   // on the thread itself, holding G (prio and qos are shared with scheduler readers)
    qos_class_t q = prio_qos(t->prio);
    if ((uint32_t)q != t->qos && !pthread_set_qos_class_self_np(q, 0)) t->qos = (uint32_t)q;
}
// A host helper thread (audio notify / silent sink, vsync, movie decode) created from a guest thread inherits that thread's class; under DM_QOS_MAP it sets its own instead
void dm_host_helper_qos(qos_class_t q) { if (g_qos_map) pthread_set_qos_class_self_np(q, 0); }
static const char *thr_name(thr_t *t, char *buf, size_t n);
static void thread_exit(thr_t *t);
static void *thread_main(void *p) {
    thr_t *t = p;
    pthread_setspecific(g_keythr, t);
    // CreateThread may already have linked t into g_all: readers and SetThreadPriority hold G.
    g_lock();
    pthread_set_qos_class_self_np(prio_qos(t->prio), 0);
    qos_class_t qc = QOS_CLASS_UNSPECIFIED; int rp = 0;
    pthread_get_qos_class_np(pthread_self(), &qc, &rp); t->qos = (uint32_t)qc;
    t->mport = pthread_mach_thread_np(pthread_self()); t->host_work = &dm_host_work;
    g_unlock();
    crash_thread_init();
    guest_thread_init(); guest_thread_set_handle(t->handle);
    guest_gate_stack(1);   // the guest runs on its own stack from dm_thread_enter on: this pthread's stack below this frame is where its SVCs run
    // CloseHandle before StartThread ends the thread here (closed_unstarted): as on Horizon, closing the last handle of a thread that never ran destroys it.
    // Without this the pthread and its 1 MB stack waited for ever, and the object kept a slot of the thread limit (thr_limit_used counts it as not exited)
    g_lock(); while (!t->started && !t->closed) g_cond_wait(&t->cv, NULL);
    int run = t->started; if (run) t->entered = 1; g_unlock();
    if (!run) thread_exit(t);   // never reaches guest code; StartThread before the close still runs it
    { char nb[48], hn[64]; snprintf(hn, sizeof hn, "%#x %s", t->handle, thr_name(t, nb, sizeof nb)); pthread_setname_np(hn); }   // the guest's name (set before StartThread) for sample / Instruments
#if defined(__aarch64__)
    __asm__ volatile("msr fpcr, %0\n\tmsr fpsr, %1" :: "r"((uint64_t)t->init_fpcr), "r"((uint64_t)t->init_fpsr) : "memory");
#endif
    if (ls_on()) { g_lock(); ls_init(&t->turn, t, t->handle); ls_acquire(&t->turn); g_unlock(); }   // lockstep: guest code only on its turn
    if (g_is_arm32) {
        arm32_thread_init((uint32_t)(t->stack_top - (uintptr_t)g_guest32_base));
        arm32_call((uint32_t)(t->entry - (uintptr_t)g_guest32_base), (uint32_t)t->arg, 0, 0, 0);
        die("guest32 thread entry returned");
    }
    dm_thread_enter(t->entry, t->arg, t->stack_top);   // Does not return: the guest must exit through ExitThread
    die("guest thread entry returned");
}
static void thr_free(thr_t *t) {   // Holding G; unlink from the all-threads chain and free
    for (int i = 0; i < t_nwdef; ) if (t_wdef[i] == t) { atomic_fetch_sub_explicit(&t->sig_pend, 1, memory_order_relaxed); t_wdef[i] = t_wdef[--t_nwdef]; } else i++;   // its own list: nothing left to wake
    while (atomic_load_explicit(&t->sig_pend, memory_order_acquire)) sched_yield();   // another waker's signal after its unlock (it needs no G)
    for (thr_t **p = &g_all; *p; p = &(*p)->all) if (*p == t) { *p = t->all; break; }
    for (thr_t *u = g_all; u; u = u->all)   // no handoff entry may point at the freed object (note_runnable reads the waker's epoch)
    {
        for (int i = 0; i < u->nhand; ) if (u->hand[i].by == t) u->hand[i] = u->hand[--u->nhand]; else i++;
        if (u->start_by == t) u->start_by = NULL;
    }
    pthread_cond_destroy(&t->cv); pthread_cond_destroy(&t->pcv); if (t->hcv_init) pthread_cond_destroy(&t->hcv); free(t);
}
static void thr_put(thr_t *t) {   // Holding G; drop a reference taken with t->refs++ (a wait, a pause): the last holder of a closed, exited thread frees it
    if (!--t->refs && t->closed && t->exited) thr_free(t);
}
static void act_wait(thr_t *t) {   // Holding G, caller holds a reference on t: wait out an in-flight SetThreadActivity pause on t (Horizon's KThread::m_activity_pause_lock)
    if (!t->act_busy) return;
    t->act_waiters++;
    while (t->act_busy) g_cond_wait(&t->pcv, NULL);
    t->act_waiters--;
}
static void wake_sync_waiters(const void *obj);
static void thread_exit(thr_t *t) {
    t->exit_ns = now_ns(); t->exit_tick = dm_thread_tick_fn ? dm_thread_tick_fn() : 0;
    // No logging here: the exit happens on the guest thread's own stack (some are only a dozen or so KiB), and a printf with floating point would blow the stack (real-device smoke test: SIGBUS when LibcurlResolver exits, backtrace fprintf → __dtoa). Only the time is recorded, and it is printed later in the state dump
    g_lock();
    t->exited = 1;
    thr_epoch_bump();
    atomic_store(&t->svc_regs, NULL); t->ctx_ok = 0;   // dead thread's pthread stack is about to be reclaimed
    if (atomic_load(&t->pause_req)) pthread_cond_broadcast(&t->pcv);   // wake an in-flight SetThreadActivity wait at once
    hand_signal(t);         // a handoff it held ends here
    wake_sync_waiters(t);   // Complete synchronization waits on this thread
    if (ls_on()) ls_release(&t->turn);   // lockstep: after its waiters joined the queue, as the thread on turn
    pthread_setspecific(g_keythr, NULL);
    if (t->closed && !t->refs) thr_free(t);
    g_unlock();
    pthread_exit(NULL);
}
void dm_thread_returned(void) { die("guest thread entry function returned (Horizon requires ExitThread)"); }

// IL2CPP's Boehm garbage collector stops the world: SetThreadActivity(handle, paused) on each thread, GetThreadContext3 to read registers for roots, scan the stack, then resume. Both used to be placeholders that reported success:
// threads kept running and the context was empty, so the collector missed pointers held only in registers and freed objects still in use (finalizers releasing native resources with them). They now really stop, as on Horizon:
//   · inside an SVC (the gate frame holds every register): stopped at once, context = the gate frame; if still paused when the SVC returns, the thread waits at the exit for the resume;
//   · running guest code: send SIGUSR2; the handler saves the ucontext and waits there for the resume (guest code holds no host locks, so the handler may take G);
//   · inside host code (HLE functions etc.): the handler does not stop it; the requester resends every 100 µs until the thread is back in guest code or enters an SVC.
//   · `paused` acknowledges the current request only: the resume clears it, and whoever waits for the resume (the signal handler, the SVC exit) sets it again on every wakeup, because a new pause can arrive before that thread has retaken G.
//     A thread stopped inside an SVC leaves by the lock-free exit once resumed; with the flag left set, the next pause returned at once while the thread ran guest code, with an empty context
//     (Aokana: FMOD's stream thread decoded while IL2CPP's liveness pass had set bit 0 of the class words of the objects it used, and jumped through one).
module_t *module_of(const void *p);
static void on_pause_sig(int sig, siginfo_t *si, void *uc_) {
    (void)sig; (void)si;
    thr_t *t = pthread_getspecific(g_keythr);
    if (!t || !atomic_load(&t->pause_req) || atomic_load(&t->svc_regs)) return;
    ucontext_t *uc = uc_; const struct __darwin_arm_thread_state64 *ss = &uc->uc_mcontext->__ss;
    if (!module_of((void *)__darwin_arm_thread_state64_get_pc(*ss))) return;   // in host code: do not stop; the requester resends
    g_lock();
    if (t->pause_req) {
        for (int i = 0; i < 29; i++) t->ctx_x[i] = ss->__x[i];
        // x18 is the Apple platform register: the rewriter keeps the guest's x18 in its thread slot (patch_nso.py K18), and compiled game code may hold an object pointer there,
        // which a collector scanning this context (IL2CPP's, through GetThreadContext3) would otherwise not see. The rewriter's x18 sequences also park two registers up to 24 bytes
        // below sp for a few instructions, so the reported sp is 32 bytes lower: the collector scans the stack upward from it, and a few extra words cost a conservative scan nothing
        t->ctx_x[18] = (uint64_t)(uintptr_t)pthread_getspecific(g_key18);
        t->ctx_fp = __darwin_arm_thread_state64_get_fp(*ss); t->ctx_lr = __darwin_arm_thread_state64_get_lr(*ss);
        t->ctx_sp = __darwin_arm_thread_state64_get_sp(*ss) - 32; t->ctx_pc = __darwin_arm_thread_state64_get_pc(*ss); t->ctx_pstate = ss->__cpsr;
        memcpy(t->ctx_v, uc->uc_mcontext->__ns.__v, sizeof t->ctx_v); t->ctx_fpcr = uc->uc_mcontext->__ns.__fpcr; t->ctx_fpsr = uc->uc_mcontext->__ns.__fpsr;
        t->ctx_ok = 1;
        while (t->pause_req) { t->paused = 1; pthread_cond_broadcast(&t->pcv); g_cond_wait(&t->pcv, NULL); }
        t->paused = 0; t->ctx_ok = 0;
    }
    g_unlock();
}
// called by the gate on SVC entry / exit (gate_dispatch in hle.c)
void thr_svc_enter(uint64_t *regs, uint64_t pc) {
    thr_t *t = pthread_getspecific(g_keythr); if (!t) return;
    t->svc_pc = pc; t->svc_x18 = (uint64_t)(uintptr_t)pthread_getspecific(g_key18); atomic_store(&t->svc_regs, regs); atomic_fetch_or(&t->svc_state, 1);
    if (atomic_load_explicit(&t->qos_pending, memory_order_relaxed) && atomic_exchange(&t->qos_pending, 0)) {
        g_lock(); qos_apply(t); g_unlock();
    }
    if (atomic_load(&t->pause_req)) { g_lock(); if (t->pause_req && !t->paused) { t->paused = 1; pthread_cond_broadcast(&t->pcv); } g_unlock(); }
}
void thr_svc_leave(void) {
    thr_t *t = pthread_getspecific(g_keythr); if (!t) return;
    int in = 1; if (atomic_compare_exchange_strong(&t->svc_state, &in, 0)) { atomic_store(&t->svc_regs, NULL); return; }   // no pause requested: G is not needed (every other thread's SVC takes it)
    g_lock();
    while (t->pause_req) { t->paused = 1; pthread_cond_broadcast(&t->pcv); g_cond_wait(&t->pcv, NULL); }
    t->paused = 0; atomic_fetch_and(&t->svc_state, ~1); atomic_store(&t->svc_regs, NULL);
    g_unlock();
}
static void pause_install(void) {
    struct sigaction sa = {.sa_sigaction = on_pause_sig, .sa_flags = SA_SIGINFO | SA_ONSTACK | SA_RESTART};
    sigemptyset(&sa.sa_mask);
    sigaction(SIGUSR2, &sa, NULL);
}
// Horizon svc::ThreadContext (arm64, 0x320 bytes)
typedef struct { uint64_t r[29], fp, lr, sp, pc; uint32_t pstate, pad; __uint128_t v[32]; uint32_t fpcr, fpsr; uint64_t tpidr; } hz_ctx_t;
_Static_assert(sizeof(hz_ctx_t) == 0x320, "ThreadContext");
static void ctx_fill(const thr_t *t, hz_ctx_t *o) {   // holding G, t is stopped
    memset(o, 0, sizeof *o);
    const uint64_t *r = atomic_load(&t->svc_regs);
    if (r) {   // gate frame: x0..x30 at +0, q0..q31 at +256, nzcv / fpsr / fpcr at +768 / +776 / +784, the gate block's sp at +792 (the guest's sp before the gate block's push less 16)
        for (int i = 0; i < 29; i++) o->r[i] = r[i];
        o->r[18] = t->svc_x18;   // the gate frame's x18 is the host's (see on_pause_sig)
        o->fp = r[29]; o->lr = r[30]; o->sp = r[99]; o->pc = t->svc_pc; o->pstate = (uint32_t)r[96];
        memcpy(o->v, r + 32, sizeof o->v); o->fpsr = (uint32_t)r[97]; o->fpcr = (uint32_t)r[98];
    } else if (t->ctx_ok) {
        memcpy(o->r, t->ctx_x, sizeof o->r); o->fp = t->ctx_fp; o->lr = t->ctx_lr; o->sp = t->ctx_sp; o->pc = t->ctx_pc; o->pstate = t->ctx_pstate;
        memcpy(o->v, t->ctx_v, sizeof o->v); o->fpcr = t->ctx_fpcr; o->fpsr = t->ctx_fpsr;
    }
}

// DM_HITCH_DUMP=<ms>[:<s>] (diagnostic): when no frame has been presented for <ms>, from <s> seconds after the start on, log every non-idle host thread (state and frame-pointer
// chain, symbolized by dladdr) and every guest thread once per stall: priority, core and mask, what it waits on, its last SVC and call site, and where it is (pc, lr and the
// frame-pointer chain: up to 8 guest frames, the host frames above them; x0-x2 and x19-x25 when it runs guest code), read with each thread suspended for a moment. At most 24
// stalls per run. It found Breath of the Wild's job queue poll (patch_nso.py "Spin waits")
_Atomic uint64_t dm_present_ns;   // nvn_mtl.m present_enqueue (every graphics API): when the last present was made (host monotonic ns)
typedef struct {   // what one dump line needs, copied under G so that a thread that exits meanwhile is not read
    uint32_t handle, svc; int prio, core, rs, sleeping, host_work, wkind;
    uint64_t mask, waddr, wkey, lr;
    char name[48];
    int have, npc, guest;   // have: the registers were read; guest: pc is in a guest module
    uint64_t x[10], pc[24];   // x0-x2, x19-x25; the pc, the lr and the frame-pointer chain
} hitch_t;
// Holding G (thr_free and the exit flag need it, so no thread in the list is freed or leaves meanwhile). Between the suspend and the resume only mach calls and memory reads
// run: no malloc, no stdio, no dladdr (the suspended thread may hold their locks). The symbols are looked up after every thread runs again
static void hitch_grab(thr_t *t, hitch_t *h) {
    memset(h, 0, sizeof *h);
    h->handle = t->handle; h->svc = t->last_svc; h->prio = t->prio; h->core = t->core; h->mask = t->mask; h->wkind = t->wkind & 7; h->waddr = t->waddr; h->wkey = t->wkey;
    h->lr = t->last_lr; h->sleeping = t->sleeping; h->host_work = t->host_work && *t->host_work; h->rs = -1;
    char nb[48]; snprintf(h->name, sizeof h->name, "%s", thr_name(t, nb, sizeof nb));
    if (!t->mport) return;
    thread_basic_info_data_t bi; mach_msg_type_number_t c = THREAD_BASIC_INFO_COUNT;
    if (thread_info(t->mport, THREAD_BASIC_INFO, (thread_info_t)&bi, &c) == KERN_SUCCESS) h->rs = bi.run_state;
    if (thread_suspend(t->mport) != KERN_SUCCESS) return;
    arm_thread_state64_t st; c = ARM_THREAD_STATE64_COUNT;
    if (thread_get_state(t->mport, ARM_THREAD_STATE64, (thread_state_t)&st, &c) == KERN_SUCCESS) {
        uint64_t pc = __darwin_arm_thread_state64_get_pc(st), fp = __darwin_arm_thread_state64_get_fp(st);
        h->have = 1; h->guest = module_of((void *)pc) != NULL;
        h->x[0] = st.__x[0]; h->x[1] = st.__x[1]; h->x[2] = st.__x[2]; for (int i = 19; i <= 25; i++) h->x[3 + i - 19] = st.__x[i];
        h->pc[h->npc++] = pc; h->pc[h->npc++] = __darwin_arm_thread_state64_get_lr(st);
        while (h->npc < 24) {
            uint64_t fr[2]; vm_size_t got = 0; if (!fp || vm_read_overwrite(mach_task_self(), fp, 16, (vm_address_t)fr, &got) || got != 16) break;
            h->pc[h->npc++] = fr[1]; fp = fr[0];
        }
    }
    thread_resume(t->mport);
}
static void hitch_log(const hitch_t *h) {
    static const char *kinds[] = {"run", "mutex", "condvar", "address", "sync"};
    char w[900]; size_t q = 0, n = sizeof w; w[0] = 0;
    if (h->have) {
        if (h->guest) { q += (size_t)snprintf(w + q, n - q, " [x0=%#llx x1=%#llx x2=%#llx", (unsigned long long)h->x[0], (unsigned long long)h->x[1], (unsigned long long)h->x[2]);
            for (int i = 0; i < 7; i++) q += (size_t)snprintf(w + q, n - q, " x%d=%#llx", 19 + i, (unsigned long long)h->x[3 + i]);
            q += (size_t)snprintf(w + q, n - q, "]"); }
        for (int k = 0, g = 0; k < h->npc && g < 8 && q < n - 80; k++) {
            uint64_t a = h->pc[k]; module_t *m = module_of((void *)a); Dl_info di;
            if (m) { q += (size_t)snprintf(w + q, n - q, " %s+%#llx", m->name, (unsigned long long)(a - (uint64_t)m->base)); g++; }
            else if (k > 5) continue;
            else if (dladdr((void *)(k && a ? a - 1 : a), &di) && di.dli_sname) q += (size_t)snprintf(w + q, n - q, " %s", di.dli_sname);
            else q += (size_t)snprintf(w + q, n - q, " %#llx", (unsigned long long)a);
        }
    }
    module_t *m = module_of((void *)h->lr);
    LOG("  %#x '%s' prio %d core %d mask %#llx %s %#llx/%#llx%s%s state %d svc %#x lr=%s+%#llx at:%s", h->handle, h->name, h->prio, h->core, (unsigned long long)h->mask,
        kinds[h->wkind], (unsigned long long)h->waddr, (unsigned long long)h->wkey, h->sleeping ? " sleeping" : "", h->host_work ? " host-work" : "", h->rs, h->svc, m ? m->name : "?",
        (unsigned long long)(m ? h->lr - (uint64_t)m->base : h->lr), w);
}
// Host threads (queue replay, encode, present, display link, movie, audio, active GCD/UI threads): enumerated with task_threads outside G (so we never hold G across a host
// thread's suspension) and excluding active guest ports and this thread. Between thread_suspend and thread_resume only Mach calls and vm_read_overwrite run, as in hitch_grab
typedef struct { char name[MAXTHREADNAMESIZE]; mach_port_t port; int rs, np; uint64_t pc[56]; } hitch_host_t;
static int hitch_host_grab(hitch_host_t *hh, int max) {
    mach_port_t gp[256]; int ng = 0;
    g_lock(); for (thr_t *t = g_all; t && ng < 256; t = t->all) if (t->mport && !t->exited) gp[ng++] = t->mport; g_unlock();
    thread_act_array_t ths = NULL; mach_msg_type_number_t nth = 0;
    if (task_threads(mach_task_self(), &ths, &nth) != KERN_SUCCESS) return 0;
    mach_port_t self = mach_thread_self(); int k = 0;
    for (mach_msg_type_number_t i = 0; i < nth; i++) {
        mach_port_t p = ths[i]; int skip = p == self;
        for (int j = 0; !skip && j < ng; j++) if (gp[j] == p) skip = 1;
        if (!skip && k < max) {
            thread_extended_info_data_t ei; mach_msg_type_number_t c = THREAD_EXTENDED_INFO_COUNT;
            int have_ei = thread_info(p, THREAD_EXTENDED_INFO, (thread_info_t)&ei, &c) == KERN_SUCCESS;
            hitch_host_t *h = &hh[k]; memset(h, 0, sizeof *h); h->port = p; h->rs = have_ei ? ei.pth_run_state : -1;
            if (have_ei && ei.pth_name[0]) {
                size_t nl = strnlen(ei.pth_name, sizeof ei.pth_name);
                if (nl >= sizeof h->name) nl = sizeof h->name - 1;
                memcpy(h->name, ei.pth_name, nl); h->name[nl] = 0;
            }
            if (thread_suspend(p) == KERN_SUCCESS) {
                arm_thread_state64_t st; c = ARM_THREAD_STATE64_COUNT;
                if (thread_get_state(p, ARM_THREAD_STATE64, (thread_state_t)&st, &c) == KERN_SUCCESS) {
                    uint64_t pc = __darwin_arm_thread_state64_get_pc(st), lr = __darwin_arm_thread_state64_get_lr(st), fp = __darwin_arm_thread_state64_get_fp(st);
                    h->pc[h->np++] = pc;
                    int dedup = 0;
                    if (lr) { h->pc[h->np++] = lr; dedup = 1; }
                    while (h->np < 56) {
                        uint64_t fr[2]; vm_size_t got = 0;
                        if (!fp || vm_read_overwrite(mach_task_self(), fp, 16, (vm_address_t)fr, &got) || got != 16 || fr[0] <= fp) break;
                        if (fr[1] && !(dedup && fr[1] == lr)) h->pc[h->np++] = fr[1];
                        dedup = 0;
                        fp = fr[0];
                    }
                }
                thread_resume(p); k++;
            }
        }
        mach_port_deallocate(mach_task_self(), p);
    }
    mach_port_deallocate(mach_task_self(), self);
    vm_deallocate(mach_task_self(), (vm_address_t)ths, nth * sizeof *ths);
    return k;
}
static int hitch_host_format(const hitch_host_t *h, char *out, size_t out_n) {
    if (!out_n) return 0;
    size_t q = 0;
    int hdr = h->name[0] ? snprintf(out, out_n, "  host '%s' state %d at:", h->name, h->rs)
                         : snprintf(out, out_n, "  host %#x state %d at:", h->port, h->rs);
    if (hdr > 0) q = (size_t)hdr < out_n ? (size_t)hdr : out_n - 1;
    for (int k = 0; k < h->np && q + 100 < out_n; k++) {
        uint64_t a = h->pc[k]; module_t *m = module_of((void *)a); Dl_info di = {0}; int n = 0;
        if (m) n = snprintf(out + q, out_n - q, " %.32s+%#llx", m->name, (unsigned long long)(a - (uint64_t)m->base));
        else if (dladdr((void *)(k && a ? a - 1 : a), &di) && di.dli_sname && strcmp(di.dli_sname, "<redacted>") != 0) {
            if (k == 0 && !h->name[0] && !strcmp(di.dli_sname, "__workq_kernreturn")) return 0;   // idle unnamed GCD pool worker
            n = snprintf(out + q, out_n - q, " %.44s", di.dli_sname);
        } else if (di.dli_fname && *di.dli_fname) {
            const char *sl = strrchr(di.dli_fname, '/'), *im = sl && sl[1] ? sl + 1 : di.dli_fname;
            n = snprintf(out + q, out_n - q, " %.44s+%#lx", im, (unsigned long)(a - (uint64_t)di.dli_fbase));
        } else n = snprintf(out + q, out_n - q, " %#llx", (unsigned long long)a);
        if (n > 0) q += (size_t)n < out_n - q ? (size_t)n : out_n - q - 1;
    }
    return 1;
}
static void hitch_host_log(const hitch_host_t *h) {
    char line[4096];
    if (hitch_host_format(h, line, sizeof line)) LOG("%s", line);
}
static void *hitch_main(void *arg) {
    pthread_setname_np("dm hitch dump");
    const char *e = arg; uint64_t lim = (uint64_t)atoi(e) * 1000000ull, seen = 0, skip = 0; int n = 0;
    if (strchr(e, ':')) skip = (uint64_t)atoi(strchr(e, ':') + 1) * 1000000000ull;
    extern uint64_t g_t0_ns;
    static hitch_t hs[256];
    static hitch_host_t hh[64];
    while (n < 24) {
        { struct timespec ts = {0, 2000000}; nanosleep(&ts, 0); }
        uint64_t p = atomic_load(&dm_present_ns), now = now_ns();
        if (!p || p == seen || now - p < lim || now - g_t0_ns < skip) continue;
        seen = p; n++;
        int nh = hitch_host_grab(hh, 64), nt = 0;
        g_lock(); for (thr_t *t = g_all; t && nt < 256; t = t->all) if (t->started && !t->exited) hitch_grab(t, &hs[nt++]); g_unlock();
        LOG("hitch dump %d: no present for %.1f ms", n, (now - p) / 1e6);
        for (int k = 0; k < nh; k++) hitch_host_log(&hh[k]);
        for (int k = 0; k < nt; k++) hitch_log(&hs[k]);
    }
    return NULL;
}
static void hitch_init(void) {
    const char *e = getenv("DM_HITCH_DUMP"); if (!e || atoi(e) <= 0) return;
    pthread_t th; pthread_create(&th, NULL, hitch_main, (void *)e); pthread_detach(th);
    LOG("DM_HITCH_DUMP=%s: host and guest threads are logged when no frame is presented for that many ms", e);
}
static void yield_spin_init(void);
static void lock_spin_init(void);
// Register the main thread and return its handle (passed to nnosInitialize as the main thread handle)
uint32_t svc_thread_main_init(void) {
    pthread_key_create(&g_keythr, NULL);
    qos_map_init();
    yield_spin_init();
    lock_spin_init();
    { const char *e = getenv("DM_PREEMPT"); g_core_preempt = e ? atoi(e) != 0 : DM_GAME_CORE_PREEMPT; }
    pause_install();
    hitch_init();
    thr_t *t = calloc(1, sizeof *t);
    pthread_cond_init(&t->cv, NULL); pthread_cond_init(&t->pcv, NULL);
    // Its affinity is its ideal core alone, as Horizon creates every thread (Mesosphere KThread::Initialize); it was 7, which a same-core handoff now takes for a thread that can run elsewhere (dm_yield_to_core_peers)
    t->started = t->entered = 1; t->prio = 44; t->core = 0; t->mask = 1; t->pt = pthread_self(); t->mport = pthread_mach_thread_np(t->pt); t->host_work = &dm_host_work;
    // The iOS boot pthread inherits default QoS. Apply the guest policy before
    // publishing the main thread, just as workers do before running guest code.
    qos_apply(t);
    qos_class_t qc = QOS_CLASS_UNSPECIFIED; int rp = 0;
    pthread_get_qos_class_np(pthread_self(), &qc, &rp); t->qos = (uint32_t)qc;
    g_lock(); t->handle = h_new(O_THREAD, t); t->id = g_next_id++; t->all = g_all; g_all = t; g_unlock();
    pthread_setspecific(g_keythr, t);
    guest_thread_set_handle(t->handle);   // main.c ran guest_thread_init before this, and no guest code has run yet
    pthread_setname_np("0x1001 main thread");
    LOG("main guest thread QoS %#x (priority %d)", t->qos, t->prio);
    if (dm_lockstep()) { dm_lockstep_clock_start(); g_lock(); ls_init(&t->turn, t, t->handle); g_ls_holder = &t->turn; __atomic_store_n(&g_ls_on, 1, __ATOMIC_RELAXED); g_unlock();
        LOG("DM_LOCKSTEP: one game thread at a time from the main thread's first instruction"); }
    return t->handle;
}
// DM_LOCKSTEP and a guest thread the host spawns on a 32-bit game (hle_guestthread.c dm_guest_thread_spawn: the audio renderers' threads, the movie's deferred events): a plain
// pthread that registers itself (dm_thread_register_host) at a moment the host chooses. So the spawning thread, on its turn, queues it where it was started, as StartThread queues
// a game thread, and gives it a host stack at a fixed address, as CreateThread does; the pthread takes its handle, its guest stack and its AArch32 context on that turn and keeps
// the turn into its function, as a thread the SDK starts does (thread_main). NULL: lockstep is off, and the caller starts the pthread itself; else the thread's object, for
// dm_thread_host_join
static __thread thr_t *t_host_queued;   // lockstep: the thread object dm_thread_spawn_host queued for this pthread
typedef struct { void *(*fn)(void *); void *arg; thr_t *t; } host_spawn;
static void *host_spawn_main(void *p) { host_spawn s = *(host_spawn *)p; free(p); t_host_queued = s.t; return s.fn(s.arg); }
void *dm_thread_spawn_host(void *(*fn)(void *), void *arg, int prio, pthread_t *pt) {
    if (!ls_on()) return NULL;
    thr_t *t = calloc(1, sizeof *t); host_spawn *s = malloc(sizeof *s); if (!t || !s) die("host thread calloc");
    pthread_cond_init(&t->cv, NULL); pthread_cond_init(&t->pcv, NULL);
    t->prio = prio; t->core = 0; t->mask = 1;
    g_lock(); ls_init(&t->turn, t, 0); ls_enqueue(&t->turn); g_unlock();
    *s = (host_spawn){fn, arg, t};
    pthread_attr_t a; pthread_attr_init(&a);
    { void *st = dm_lockstep_vm(1 << 20, 0); if (st) { mprotect(st, 16384, PROT_NONE); pthread_attr_setstack(&a, st, 1 << 20); } }
    int rc = pthread_create(pt, &a, host_spawn_main, s); if (rc) die("pthread_create for a host guest thread: %s", strerror(rc));
    pthread_attr_destroy(&a);
    return t;
}
// Register a host-spawned pthread (e.g. dm_guest_thread_spawn on 32-bit ARM) as a host-owned guest thread
// so re-entrant SDK calls (nn::os::SignalEvent, locks, etc.) can invoke Horizon SVCs on it cleanly.
void dm_thread_register_host(int prio) {
    thr_t *t = t_host_queued;   // lockstep: made, with its priority and core, and queued at the spawn (dm_thread_spawn_host)
    if (!t) { t = calloc(1, sizeof *t); if (!t) die("host thread calloc");
        pthread_cond_init(&t->cv, NULL); pthread_cond_init(&t->pcv, NULL);
        t->prio = prio; t->core = 0; t->mask = 1; }
    t->started = t->entered = t->host_owned = 1;
    t->pt = pthread_self(); t->mport = pthread_mach_thread_np(t->pt); t->host_work = &dm_host_work;
    t->born_ns = now_ns();
    g_lock();
    if (t_host_queued) ls_acquire(&t->turn);   // lockstep: its handle on its turn
    t->handle = h_new(O_THREAD, t); t->id = g_next_id++; t->all = g_all; g_all = t;
    if (t_host_queued) t->turn.key = t->handle;
    g_unlock();
    pthread_setspecific(g_keythr, t);
    guest_thread_init(); guest_thread_set_handle(t->handle);
}
// Lockstep: the end of a pthread dm_thread_spawn_host started marks it exited and hands the turn on, as ExitThread does for a game thread
void dm_thread_host_done(void) {
    thr_t *t = t_host_queued; if (!t) return;
    g_lock(); t->exited = 1; thr_epoch_bump(); ls_release(&t->turn); g_unlock();
}
// Lockstep: joining a pthread dm_thread_spawn_host started (its object). A host join on the thread on turn would keep the turn while the joined thread waits for it, or for a
// guest-clock deadline only a handoff reaches, so the joiner sleeps 1 ms of guest time at a time (handing the turn on) until the thread has ended; the host join that follows
// then waits only for the pthread's return
void dm_guest_sleep_ns(int64_t ns);
void dm_thread_host_join(void *p) {
    thr_t *t = p;
    for (;;) { g_lock(); int done = t->exited; g_unlock(); if (done) return; dm_guest_sleep_ns(1000000); }
}

static uint64_t g_main_yield_n, g_main_yield_ns;   // Written only by the guest main thread; the diagnostic line reads it on the same thread
void dm_main_yield_stats(uint64_t *n, uint64_t *ns) { *n = g_main_yield_n; *ns = g_main_yield_ns; }
uint32_t dm_guest_work_qos(unsigned *count) {
    uint32_t qos = QOS_CLASS_UNSPECIFIED; unsigned n = 0;
    g_lock();
    for (thr_t *t = g_all; t; t = t->all) {
        if (t->handle == 0x1001) continue;
        if (!n) qos = t->qos; else if (qos != t->qos) qos = UINT32_MAX;
        n++;
    }
    g_unlock();
    if (count) *count = n;
    return qos;
}

// ---------- Synchronization objects ----------
// Resolve and retain the whole list before checking readiness. A handle close
// cannot destroy an object or redirect an existing wait to a reused slot.
static int sync_open(uint32_t h, sync_ref_t *ref) {   // holding G; no pseudo-handles
    unsigned i = h - 0x1000;
    if (i == 0 || i >= MAX_H) return 0;
    if (g_h[i].type == O_THREAD) ((thr_t *)g_h[i].obj)->refs++;
    else if (g_h[i].type == O_EVENT_R) ((event_t *)g_h[i].obj)->refs++;
    else return 0;
    *ref = (sync_ref_t){g_h[i].obj, g_h[i].type};
    return 1;
}
static void sync_close(sync_ref_t ref) {   // holding G
    if (ref.type == O_THREAD) thr_put(ref.obj);
    else {
        event_t *e = ref.obj;
        if (!--e->refs) free(e);
    }
}
static int sync_signaled(sync_ref_t ref) {   // holding G
    return ref.type == O_THREAD ? ((thr_t *)ref.obj)->exited : ((event_t *)ref.obj)->signaled;
}
// Complete each registered wait under G: a clear before the waiter resumes
// must not erase the notification that already made it runnable.
static void wake_sync_waiters(const void *obj) {
    for (thr_t *w = g_wait_sync; w; ) { thr_t *n = w->wb_next;
        for (int i = 0; i < w->wn; i++) if (w->wobjs[i].obj == obj) {
            w->widx = i; wake(w, 0); break;
        }
        w = n; }
}
// Handle thread / synchronization SVCs; returns 1 = handled
static const char *thr_name(thr_t *t, char *nb, size_t n) {   // SDK ThreadType+0x1a0 = name pointer
    if (!t->arg) return t->handle == 0x1001 ? "main thread" : "?";
    uint64_t np = 0; vm_size_t got = 0;
    if (vm_read_overwrite(mach_task_self(), t->arg + 0x1a0, 8, (vm_address_t)&np, &got) || !np ||
        vm_read_overwrite(mach_task_self(), np, n - 1, (vm_address_t)nb, &got)) return "?";
    nb[got] = 0; return nb;
}
// All live guest threads (used by the sampler DM_SAMPLE=ms:*): fill the pthreads into out, return the count
int thr_list(pthread_t *out, int max) {
    int n = 0;
    g_lock();
    for (thr_t *t = g_all; t && n < max; t = t->all) if (!t->exited && t->started) out[n++] = t->pt;
    g_unlock();
    return n;
}
// Soak readings (DM_SOAK): handle table usage, live guest threads, total thread objects (including exited but not yet freed)
void thr_counts(int *handles, int *live, int *objs) {
    int nh = 0, nl = 0, no = 0;
    g_lock();
    for (int i = 1; i < MAX_H; i++) nh += g_h[i].type != O_FREE;
    for (thr_t *t = g_all; t; t = t->all) { no++; nl += t->started && !t->exited; }
    g_unlock();
    *handles = nh; *live = nl; *objs = no;
}
// The game's threads that hold a slot of the process's thread resource limit, as Horizon counts them: created (started or not) and not yet exited (GetInfo FreeThreadCount, hle_svc.c).
// Guest threads the host spawns for itself are not the game's
int thr_limit_used(void) {
    int n = 0;
    g_lock();
    for (thr_t *t = g_all; t; t = t->all) n += !t->exited && !t->host_owned;
    g_unlock();
    return n;
}
// Get the guest thread name by pthread (used by per-thread CPU sampling DM_THRCPU, memstat.m): returns 0 if not a guest thread
int thr_name_of(pthread_t pt, char *out, size_t n) {
    int ok = 0; char nb[64];
    g_lock();
    for (thr_t *t = g_all; t; t = t->all) if (t->pt == pt && !t->exited) { snprintf(out, n, "%#x %s", t->handle, thr_name(t, nb, sizeof nb)); ok = 1; break; }
    g_unlock();
    return ok;
}
uint32_t thr_cur_handle(void) { thr_t *t = pthread_getspecific(g_keythr); return t ? t->handle : 0; }   // Only reads TSD, usable in a signal handler
// Find a live guest thread by thread name (used by the sampler); returns 0 if not found
int thr_find_by_name(const char *name, pthread_t *out) {
    char nb[32]; int ok = 0;
    g_lock();
    for (thr_t *t = g_all; t; t = t->all) if (!t->exited && !strcmp(thr_name(t, nb, sizeof nb), name)) { *out = t->pt; ok = 1; break; }
    g_unlock();
    return ok;
}
// State dump (called from crash.c on watchdog / crash; read-only, takes no lock): what each guest thread is waiting on and where its most recent SVC was issued from
// During a state dump, take the backtrace of other guest threads: suspend → read registers and raw stack/frame words → resume → format and log (never call fprintf or dladdr while a thread is suspended)
static void thr_bt(thr_t *t) {
    if (!t->mport || t->exited || t->mport == mach_thread_self()) return;
    if (thread_suspend(t->mport) != KERN_SUCCESS) return;
    arm_thread_state64_t st; mach_msg_type_number_t n = ARM_THREAD_STATE64_COUNT;
    int got_st = thread_get_state(t->mport, ARM_THREAD_STATE64, (thread_state_t)&st, &n) == KERN_SUCCESS;
    int wkind = t->wkind, have_raw[2] = {0, 0}, have_stk = 0, nlr = 0;
    uint8_t raw[2][128]; uint64_t stk[128], lrs[64];
    if (got_st) {
        uint64_t pc = __darwin_arm_thread_state64_get_pc(st);
        if (wkind == 0) {
            for (int i = 0; i < 2; i++) {
                uint64_t a = st.__x[19 + i]; vm_size_t g = 0;
                if (a >= 0x100000000ull && !vm_read_overwrite(mach_task_self(), a, sizeof raw[i], (vm_address_t)raw[i], &g) && g == sizeof raw[i]) have_raw[i] = 1;
            }
            if (module_of((void *)pc)) {
                uint64_t sp = __darwin_arm_thread_state64_get_sp(st); vm_size_t g = 0;
                if (sp > 0x100000000ull && !vm_read_overwrite(mach_task_self(), sp, sizeof stk, (vm_address_t)stk, &g) && g == sizeof stk) have_stk = 1;
            }
        }
        uint64_t fp = __darwin_arm_thread_state64_get_fp(st), lr = __darwin_arm_thread_state64_get_lr(st);
        for (int k = 0; k < 64 && fp; k++) {
            lrs[nlr++] = lr;
            uint64_t fr[2]; vm_size_t g2 = 0;
            if (vm_read_overwrite(mach_task_self(), fp, 16, (vm_address_t)fr, &g2) || g2 != 16 || fr[0] <= fp) break;
            fp = fr[0]; lr = fr[1];
        }
    }
    thread_resume(t->mport);
    if (!got_st) return;
    // Threads not waiting in a system call (running guest code, possibly spinning on a condition): print the callee-saved registers x19–x28, plus 128 bytes of the memory pointed to by each of x19 / x20.
    // A thread spinning on a condition is told apart by its callee-saved registers (often the object it waits on) and the memory they point to
    if (wkind == 0) {
        char rl[400]; int q = snprintf(rl, sizeof rl, "[dm]   %#x registers pc=", t->handle); uint64_t pc = __darwin_arm_thread_state64_get_pc(st); module_t *pm = module_of((void *)pc);
        q += pm ? snprintf(rl + q, sizeof rl - q, "%s+%#llx", pm->name, pc - (uint64_t)pm->base) : snprintf(rl + q, sizeof rl - q, "%#llx", pc);
        for (int i = 19; i <= 28; i++) q += snprintf(rl + q, sizeof rl - q, " x%d=%#llx", i, st.__x[i]);
        fprintf(stderr, "%s\n", rl);
        for (int i = 0; i < 2; i++) {
            if (!have_raw[i]) continue;
            char hx[420]; int h = 0; for (int k = 0; k < 128; k += 4) h += snprintf(hx + h, sizeof hx - h, "%08x ", *(uint32_t *)(raw[i] + k));
            uint64_t vt = *(uint64_t *)raw[i]; module_t *vm_ = module_of((void *)vt); char vs[64] = ""; if (vm_) snprintf(vs, sizeof vs, " (first 8 bytes = %s+%#llx)", vm_->name, vt - (uint64_t)vm_->base);
            fprintf(stderr, "[dm]   %#x x%d → 128 bytes from %#llx%s: %s\n", t->handle, 19 + i, st.__x[19 + i], vs, hx);
        }
    }
    // Threads running guest code: print the 1 KiB above the stack top as is (the registers saved by the outer frames are in there, so the wait object and resource address can be recovered afterwards)
    if (have_stk) {
        for (int r = 0; r < 128; r += 8) fprintf(stderr, "[dm]   %#x stack sp+%#05x: %016llx %016llx %016llx %016llx %016llx %016llx %016llx %016llx\n", t->handle, r * 8,
                stk[r], stk[r + 1], stk[r + 2], stk[r + 3], stk[r + 4], stk[r + 5], stk[r + 6], stk[r + 7]);
    }
    char line[1024]; int p = snprintf(line, sizeof line, "[dm]   %#x backtrace:", t->handle), nf = 0;
    for (int k = 0; k < nlr && nf < 20 && p < (int)sizeof line - 40; k++) {
        module_t *m = module_of((void *)lrs[k]);
        if (m) { p += snprintf(line + p, sizeof line - p, " %s+%#llx", m->name, lrs[k] - (uint64_t)m->base); nf++; }
    }
    fprintf(stderr, "%s\n", line);
}
void svc_thread_dump(void) {
    static const char *kinds[] = {"running/not waiting", "mutex", "condvar", "address", "sync object"};
    int nh = 0; for (int i = 1; i < MAX_H; i++) nh += g_h[i].type != O_FREE;
    fprintf(stderr, "[dm] handle table use %d / %d, threads created so far %llu\n", nh, MAX_H, g_next_id - 0x51);
    fprintf(stderr, "[dm] same-core handoffs %llu, total %.1f ms, timed rechecks %llu\n",
            (unsigned long long)g_preempt_n, g_preempt_ns / 1e6, (unsigned long long)atomic_load_explicit(&g_hand_timeouts, memory_order_relaxed));
    for (thr_t *t = g_all; t; t = t->all) {
        module_t *m = module_of((void *)t->last_lr);
        // Thread name: SDK ThreadType+0x1a0 is the name pointer (ThreadManager::SetInitialThreadNameUnsafe 0x34a2a4); x2 of CreateThread = ThreadType*
        char nb[32]; const char *nm = thr_name(t, nb, sizeof nb);
        double cpu = -1;
        if (t->mport && !t->exited) { thread_basic_info_data_t bi; mach_msg_type_number_t n = THREAD_BASIC_INFO_COUNT;
            if (thread_info(t->mport, THREAD_BASIC_INFO, (thread_info_t)&bi, &n) == KERN_SUCCESS)
                cpu = bi.user_time.seconds + bi.user_time.microseconds / 1e6 + bi.system_time.seconds + bi.system_time.microseconds / 1e6; }
        char own[96] = ""; if (t->wkind == 1 && t->waddr) { uint32_t w = 0; vm_size_t g2 = 0;   // 0x40000000 | Lock wait: lock word = owner handle | 0x40000000
            if (!vm_read_overwrite(mach_task_self(), t->waddr, 4, (vm_address_t)&w, &g2)) snprintf(own, sizeof own, " owner %#x", w & ~WAITERS_BIT); }
        if (t->wkind == 2 && t->waddr) { uint32_t w = 0, k = 0; vm_size_t g2 = 0;              // Condition wait: current values of the associated lock word and the condition key (the deadlock dump lacked this item)
            vm_read_overwrite(mach_task_self(), t->waddr, 4, (vm_address_t)&w, &g2); vm_read_overwrite(mach_task_self(), t->wkey, 4, (vm_address_t)&k, &g2);
            snprintf(own, sizeof own, " lock word %#x condvar key %#llx=%#x wait #%llu", w, t->wkey, k, (unsigned long long)t->wseq); }   // wait #: the order the waiters arrived in, which SignalProcessWideKey wakes them in at equal priority
        uint8_t raw[64]; vm_size_t g3 = 0;                                                   // Raw 64 bytes of the object being waited on (the structure holding the read-write lock / condition variable): to see the counts and the owner
        int have_raw = (t->wkind == 1 || t->wkind == 2 || t->wkind == 3) && t->waddr && !vm_read_overwrite(mach_task_self(), t->waddr & ~0xfull, 64, (vm_address_t)raw, &g3) && g3 == 64;
        char life[96]; uint64_t nowns = now_ns();
        if (t->exited) snprintf(life, sizeof life, " created at tick %u, exited at tick %u (%.1f s ago)", t->born_tick, t->exit_tick, (nowns - t->exit_ns) / 1e9); else if (!t->born_ns) snprintf(life, sizeof life, " present since process start"); else snprintf(life, sizeof life, " created at tick %u (%.1f s ago)", t->born_tick, (nowns - t->born_ns) / 1e9);
        fprintf(stderr, "[dm] thread %#x '%s' priority %d core %d mask %#llx CPU %.2fs svc %llu %s%s%s waits:%s addr=%#llx%s last svc %#x lr=%s+%#llx\n", t->handle, nm, t->prio, t->core, (unsigned long long)t->mask,
                cpu, t->nsvc, t->exited ? "exited" : "", t->started ? "" : "not started", life, kinds[t->wkind & 7], t->waddr, own, t->last_svc,
                m ? m->name : "?", m ? t->last_lr - (uint64_t)m->base : t->last_lr);
        if (have_raw) { char hx[200]; int q = 0; for (int i = 0; i < 64; i += 4) q += snprintf(hx + q, sizeof hx - q, "%08x ", *(uint32_t *)(raw + i));
                        fprintf(stderr, "[dm]   %#x waited-for object, 64 bytes from %#llx: %s\n", t->handle, t->waddr & ~0xfull, hx); }
        // A thread in an SVC: the guest code that called it, from its stack. Engines built without frame pointers (Batman: Arkham Knight's Unreal Engine 3) leave the frame-pointer backtrace
        // at the SVC wrapper, so the words of its stack that point into a module are listed, nearest first, with x19-x28. The gate block's sp (regs[99]) holds the x29 / x30 the block
        // pushed (x30 = the return address into the wrapper's caller, which the backtrace skips: the wrappers are leaf functions), the guest stack at the SVC follows at +16.
        // Read page by page up to the first unreadable one: a thread waiting near its stack top (a shallow worker) has PROT_NONE stack region above it, and one read would fail whole
        uint64_t *sr = atomic_load(&t->svc_regs);
        if (sr && t->wkind) { uint64_t stk[160]; size_t got = 0; vm_address_t sa = (vm_address_t)sr[99];
            while (got < sizeof stk) { vm_size_t n = sizeof stk - got, g4 = 0, room = vm_page_size - ((sa + got) & (vm_page_size - 1)); if (n > room) n = room;
                if (vm_read_overwrite(mach_task_self(), sa + got, n, (vm_address_t)((uint8_t *)stk + got), &g4) || g4 != n) break;
                got += n; }
            if (got >= 16 && atomic_load(&t->svc_regs) == sr) {   // still in that SVC: the words are its stack, not a later frame's
                char sl[1100]; int q = snprintf(sl, sizeof sl, "[dm]   %#x guest stack:", t->handle), nfr = 0;
                for (int i = 0; i < (int)(got / 8) && nfr < 16 && q < (int)sizeof sl - 40; i++) { module_t *m2 = module_of((void *)stk[i]);
                    if (m2 && stk[i] - (uint64_t)m2->base < m2->text_end) { q += snprintf(sl + q, sizeof sl - q, " [%d]%s+%#llx", i * 8, m2->name, stk[i] - (uint64_t)m2->base); nfr++; } }
                q += snprintf(sl + q, sizeof sl - q, " | x19=%#llx x20=%#llx x21=%#llx x22=%#llx x23=%#llx x24=%#llx x25=%#llx x26=%#llx x27=%#llx x28=%#llx", sr[19], sr[20], sr[21], sr[22], sr[23], sr[24], sr[25], sr[26], sr[27], sr[28]);
                fprintf(stderr, "%s\n", sl); } }
        thr_bt(t);
    }
    // Threads created by the host itself (graphics present, audio, movie decoding, etc.): not in the guest thread table, enumerated as mach threads, the first 12 frames symbolized with dladdr
    thread_act_array_t ths; mach_msg_type_number_t nth = 0;
    if (task_threads(mach_task_self(), &ths, &nth) == KERN_SUCCESS) {
        for (mach_msg_type_number_t i = 0; i < nth; i++) {
            int guest = 0; for (thr_t *t = g_all; t; t = t->all) if (t->mport == ths[i]) { guest = 1; break; }
            if (!guest && ths[i] != mach_thread_self() && thread_suspend(ths[i]) == KERN_SUCCESS) {
                arm_thread_state64_t st; mach_msg_type_number_t n = ARM_THREAD_STATE64_COUNT;
                uint64_t pcs[12]; int npc = 0;
                if (thread_get_state(ths[i], ARM_THREAD_STATE64, (thread_state_t)&st, &n) == KERN_SUCCESS) {
                    uint64_t fp = __darwin_arm_thread_state64_get_fp(st), pc = __darwin_arm_thread_state64_get_pc(st);
                    for (int k = 0; k < 12; k++) {
                        pcs[npc++] = pc;
                        uint64_t fr[2]; vm_size_t g2 = 0;
                        if (!fp || vm_read_overwrite(mach_task_self(), fp, 16, (vm_address_t)fr, &g2) || g2 != 16 || fr[0] <= fp) break;
                        fp = fr[0]; pc = fr[1];
                    }
                }
                thread_resume(ths[i]);
                if (npc) {
                    char line[1200]; int p = snprintf(line, sizeof line, "[dm] host thread %#x:", ths[i]);
                    for (int k = 0; k < npc && p < (int)sizeof line - 80; k++) {
                        uint64_t pc = pcs[k];
                        Dl_info di = {0}; module_t *m = module_of((void *)pc);
                        int have = !m && dladdr((void *)(k && pc ? pc - 1 : pc), &di);
                        if (m) p += snprintf(line + p, sizeof line - p, " %s+%#llx", m->name, pc - (uint64_t)m->base);
                        else if (have && di.dli_sname && strcmp(di.dli_sname, "<redacted>") != 0) p += snprintf(line + p, sizeof line - p, " %s+%#lx", di.dli_sname, (unsigned long)(pc - (uint64_t)di.dli_saddr));
                        else if (have && di.dli_fname && *di.dli_fname) { const char *sl = strrchr(di.dli_fname, '/'); const char *im = (sl && sl[1]) ? sl + 1 : di.dli_fname; p += snprintf(line + p, sizeof line - p, " %s+%#lx(%#llx)", im, (unsigned long)(pc - (uint64_t)di.dli_fbase), (unsigned long long)pc); }
                        else p += snprintf(line + p, sizeof line - p, " %#llx", pc);
                    }
                    fprintf(stderr, "%s\n", line);
                }
            }
            mach_port_deallocate(mach_task_self(), ths[i]);
        }
        vm_deallocate(mach_task_self(), (vm_address_t)ths, nth * sizeof *ths);
    }
}

// Same-core wake handoffs apply to every game. core_preempt additionally checks
// already-runnable peers after every thread SVC; DM_PREEMPT overrides that option.
// These are cooperative boundaries, not an asynchronous guest-core scheduler.
static int svc_thread_impl(int num, uint64_t *regs, thr_t *me);
// Yield back-off: on the Switch a yield with nothing else runnable costs nothing, but a guest loop that polls the tick and yields (Three Houses' frame limiter main+0x5be430 waited out each 33 ms frame this way:
// 228,105 yields per frame on an iPhone, a P-core at full clock) becomes a host busy spin. A run of yields with no other SVC between them (and no progress, thr_yield) is let through as plain sched_yield for its first 2 ms
// (a run that reads the clock between its yields sleeps from its start, thr_yield);
// after that each yield sleeps an eighth of the run so far, between 10 and 250 µs (a 23 ms limiter wait: about 90 sleeps instead of 200k yields, ending at most 250 µs late; idle workers polling for jobs the same).
// The back-off used to start after 200 µs: that also caught Tears of the Kingdom's main thread waiting for its ModuleSystem workers (about 350 yields a frame, runs of a few hundred µs on the
// frame's critical path). A sleep that overran the moment the workers finished pushed frames past 33 ms, and the game then drops itself to present interval 3 (20 fps) for a while:
// Mac frame p95 34.5 → 41 ms with 7 drops per 300 frames; on the iPhone the threads also looked idle to the performance controller, which kept them on efficiency cores at 1.5 GHz.
// Waits under 2 ms are handoffs between threads that do work; waits beyond it are limiters and idle polls. Returns the sleep for a yield whose run started `run_ns` ago (0 = plain yield);
// a clock wait (`clock`, thr_yield) has no start: it waits for a time, not for another thread, and sleeps from its first yield on.
// DM_YIELD_BACKOFF=0 turns it off; DM_YIELD_BACKOFF=<cap µs>[:<start µs>] sets the cap and the run length after which it starts (default 250:2000)
// Read once in svc_thread_main_init, before any other guest thread exists (defaults hold if never called).
static int64_t g_bo_cap = 250000, g_bo_start = 2000000;
__attribute__((weak)) int mtl_sw_mode(const char *name, int dflt) { (void)name; return dflt; }   // nvn_mtl.m: the DM_AB phases; none without that graphics layer (the host's unit tests), where ab is off
__attribute__((weak)) int mtl_sw_on(int mode) { return mode == 1; }
static int g_yield_pri = 1, g_yield_pri_ab;   // DM_YIELD_PRI: a yield keeps the thread's priority (yield_cpu); the mode when it alternates with the DM_AB phases
static int g_yield_clock = 2;   // DM_YIELD_CLOCK: 0 = clock waits are yields as any other, 1 = they back off from their start but sleep to no predicted end, 2 (the default) = both
static int g_spin_on = 1;
static uint64_t g_spin_poll_ns = 2000000;
// Parse nonnegative microseconds without overflowing the nanosecond fields.
// Surrounding whitespace is allowed; the caller checks the separator and end.
static int backoff_us(const char *text, const char **end, int64_t *ns) {
    const char *p = text;
    while (isspace((unsigned char)*p)) p++;
    if (*p == '-') return 0;
    char *tail; int saved_errno = errno; errno = 0;
    long long us = strtoll(p, &tail, 10); int err = errno; errno = saved_errno;
    if (tail == p || err || us < 0 || us > INT64_MAX / 1000) return 0;
    while (isspace((unsigned char)*tail)) tail++;
    *end = tail; *ns = (int64_t)us * 1000; return 1;
}
static void yield_spin_init(void) {
    const char *e = getenv("DM_YIELD_BACKOFF"); g_bo_cap = 250000; g_bo_start = 2000000; int bo_custom = 0;
    if (e && *e) {
        int64_t cap, start = 2000000; const char *end;
        int valid = backoff_us(e, &end, &cap);
        if (valid && *end == ':') valid = backoff_us(end + 1, &end, &start);
        if (valid && !*end) { g_bo_cap = cap; g_bo_start = start; bo_custom = 1; }
        else LOG("DM_YIELD_BACKOFF: invalid value; using default 250:2000 microseconds");
    }
    if (!g_bo_cap) LOG("DM_YIELD_BACKOFF=0: no back-off on repeated yields (plain sched_yield spin)");
    else if (bo_custom) LOG("DM_YIELD_BACKOFF: back off after %lld µs of repeated yields, sleeping at most %lld µs at a time", (long long)(g_bo_start / 1000), (long long)(g_bo_cap / 1000));
    e = getenv("DM_YIELD_PRI"); g_yield_pri = 1; g_yield_pri_ab = 0;
    if (e && !strncmp(e, "ab", 2)) { g_yield_pri_ab = mtl_sw_mode("DM_YIELD_PRI", 0); if (g_yield_pri_ab < 2) { g_yield_pri = g_yield_pri_ab; g_yield_pri_ab = 0; } }
    else if (e && *e) g_yield_pri = atoi(e) != 0;
    if (g_yield_pri_ab) LOG("DM_YIELD_PRI=%s: guest yields alternate with the DM_AB phases", e);
    else if (!g_yield_pri) LOG("DM_YIELD_PRI=0: guest yields are sched_yield, which lowers the thread's priority for up to a scheduler quantum when the core is wanted");
    e = getenv("DM_YIELD_CLOCK"); g_yield_clock = e && *e ? atoi(e) : 2;
    if (g_yield_clock != 2) LOG("DM_YIELD_CLOCK=%d: yield loops that read the clock %s", g_yield_clock, g_yield_clock ? "back off from their start, with no sleep to a predicted end" : "back off after the start, as other yields");
    e = getenv("DM_SPIN"); const char *p = getenv("DM_SPIN_POLL");
    g_spin_poll_ns = (p && *p ? strtoull(p, 0, 10) : 2000) * 1000; g_spin_on = !(e && *e && atoi(e) == 0);
    if (!g_spin_on) LOG("DM_SPIN=0: spin waits do not yield or sleep");
    else if (p && *p) LOG("DM_SPIN_POLL: spin waits poll for %llu µs, then yield", (unsigned long long)(g_spin_poll_ns / 1000));
}
// A contended lock that is free again within microseconds. nn::os's mutex is a word the owner's handle is stored in; a thread that finds it taken sets the waiters bit and calls
// ArbitrateLock, and the owner, seeing the bit, releases through ArbitrateUnlock, which hands the lock to the first waiter. The host's waiter sleeps on its condition variable,
// and waking it takes about 20 µs on a Mac (the signal, the scheduler, the way back through G), during which the lock belongs to a thread that is not running and every other
// thread that wants it queues behind: a convoy that moves one lock per wake. A game's job system takes its queue lock for well under a microsecond at a time.
// Ocarina of Time in Hyrule Field: about 300 contended locks a frame among the main thread and five workers, 1.0 ms of the main thread's 3 ms before the frame's first submit
// spent asleep in 52 of them; polled instead, 99.9% of the locks are free within 25 µs, after 0.8 µs on average.
// So ArbitrateLock first polls the word for up to g_lock_spin_ns: Horizon answers success at once when the word is not (owner | waiters bit), which is what the caller gets the
// moment the owner lets go. The owner's ArbitrateUnlock finds no waiter and clears the word (lock_handoff), and the caller's own code takes the lock as after any success.
// That is the order of events of a caller that reached the kernel a moment later; nothing else changes, for the cases below are left to the wait as it was:
// - A caller of higher priority pinned to the owner's core. Its wake is a same-core handoff, the owner waits until it blocks again (note_runnable), and a poll would let both run on.
//   Whether a pair is one needs the owner's thread, and that needs G: the wait decides it once (lock_spin_note) and the thread keeps the answer by owner handle for as long
//   as no thread handle, priority, core, affinity or exit state changes (g_thr_epoch). A caller polls only an owner it has such an answer for.
// - Under DM_QOS_MAP, a waiter of higher QoS class than the owner: waiting lets block() lend the waiter's QoS class to the owner right away.
// - core_preempt games: every thread SVC there is a scheduling point for all the threads of a core.
// - An owner that keeps the lock for longer than the poll (it sleeps holding it, or lost its core): after two polls in a row that ran out, the next eight waits on that owner sleep at once.
// DM_LOCK_SPIN=<µs> sets the poll's length (default 20), 0 turns it off; ab alternates it with the DM_AB phases (mtl_sw_mode / mtl_sw_on)
static uint64_t g_lock_spin_ns = 20000;
static int g_lock_spin_ab;
static void lock_spin_init(void) {
    const char *e = getenv("DM_LOCK_SPIN");
    g_lock_spin_ns = 20000; g_lock_spin_ab = 0; int custom = 0;
    if (dm_lockstep()) {   // lockstep: the owner cannot run while the caller holds the turn, so a poll only runs out on host time; the wait hands the turn on
        g_lock_spin_ns = 0; if (e && *e) LOG("DM_LOCK_SPIN=%s is ignored in lockstep: a contended lock is waited for asleep from the start", e); return; }
    if (e && !strncmp(e, "ab", 2)) {
        g_lock_spin_ab = mtl_sw_mode("DM_LOCK_SPIN", 0);
        if (g_lock_spin_ab < 2) { if (!g_lock_spin_ab) g_lock_spin_ns = 0; g_lock_spin_ab = 0; }
    } else if (e && *e) {
        int64_t ns; const char *end;
        if (backoff_us(e, &end, &ns) && !*end) { g_lock_spin_ns = (uint64_t)ns; custom = 1; }
        else LOG("DM_LOCK_SPIN: invalid value; using default 20 microseconds");
    }
    if (g_lock_spin_ab) LOG("DM_LOCK_SPIN=%s: contended lock polling alternates with the DM_AB phases (%llu µs)", e, (unsigned long long)(g_lock_spin_ns / 1000));
    else if (!g_lock_spin_ns) LOG("DM_LOCK_SPIN=0: a contended lock is waited for asleep from the start");
    else if (custom) LOG("DM_LOCK_SPIN: a contended lock is polled for up to %llu µs before the wait", (unsigned long long)(g_lock_spin_ns / 1000));
}
#if defined(__aarch64__)
#define CPU_RELAX() __asm__ volatile("isb")
#else
#define CPU_RELAX() __asm__ volatile("pause")
#endif
// Poll the lock word at addr while it is `want`: 1 once it is not, 0 when the poll's time ran out. The clock is read every 16 passes, and not at all in the first 16
static int lock_spin(uint64_t addr, uint32_t want) {
    uint64_t t0 = 0;
    for (unsigned i = 1;; i++) {
        if (ld32(addr) != want) return 1;
        CPU_RELAX();
        if (!(i & 15)) { uint64_t now = now_ns(); if (!t0) t0 = now; else if (now - t0 >= g_lock_spin_ns) return 0; }
    }
}
static inline struct lspin *lock_spin_find(thr_t *t, uint32_t owner) {
    struct lspin *s = t->lspin[owner & 7];
    if (s[0].owner == owner) return &s[0];
    if (s[1].owner == owner) return &s[1];
    return NULL;
}
// Holding G, as t is about to wait for the lock behind owner thread o (handle `owner`): note whether t may poll the next time it finds o holding a lock
static void lock_spin_note(thr_t *t, thr_t *o, uint32_t owner) {
    struct lspin *s = t->lspin[owner & 7], *e = lock_spin_find(t, owner);
    uint64_t ep = atomic_load_explicit(&g_thr_epoch, memory_order_relaxed);
    int handoff = t->prio < o->prio && t->mask == 1ull << (o->core & 63) && !(o->mask & ~t->mask);   // o's release would be a same-core handoff to t (note_runnable)
    int qos_inv = g_qos_map && prio_qos(t->prio) > prio_qos(o->prio);
    if (handoff || qos_inv || g_core_preempt || o == t || o->exited) { if (e) e->owner = 0; return; }
    if (!e) {
        if (!s[0].owner || s[0].epoch != ep) e = &s[0];
        else if (!s[1].owner || s[1].epoch != ep) e = &s[1];
        else { e = &s[t->lspin_next[owner & 7] & 1]; t->lspin_next[owner & 7] ^= 1; }
    }
    if (e->owner != owner || e->epoch != ep) *e = (struct lspin){.owner = owner, .epoch = ep};
}
// The back-off's longest sleep (0: off)
static uint64_t yield_backoff_cap(void) { return (uint64_t)g_bo_cap; }
static uint64_t yield_backoff_ns(uint64_t run_ns, int clock) {
    if (!g_bo_cap || (!clock && run_ns < (uint64_t)g_bo_start)) return 0;
    uint64_t s = run_ns / 8; if (s < 10000) s = 10000;
    return s < (uint64_t)g_bo_cap ? s : (uint64_t)g_bo_cap;
}
static void sleep_precise(uint64_t dl);
// One back-off sleep of bo ns, counted for the power line
static void backoff_sleep(thr_t *me, uint64_t bo) { if (ls_on()) { ls_yield_here(); return; } me->nbackoff++; me->sleeping = 1; struct timespec ts = {(time_t)(bo / 1000000000ull), (long)(bo % 1000000000ull)}; nanosleep(&ts, 0); me->sleeping = 0; }
// A guest yield gives up the core without giving up the thread's priority. Darwin's sched_yield is swtch_pri(0): when anything else waits for the core it lowers the caller to
// the lowest priority there is until it next runs, for a scheduler quantum (10 ms) at most. With the Mac's cores busy with other programs' threads, even ones of lower priority,
// the yielding thread then ran again only when that time was up: Ocarina of Time's job threads and main thread wait for each other in yield loops (about 180 yields a frame), and
// in a run with a load average of 80 to 125 from other programs 3.3 yields a frame took 8 ms or more, 10.0 ms most of them, the main thread's own in 25 of 1,425 frames. Horizon's
// yields do not do that: YieldWithoutCoreMigration (0) and YieldWithCoreMigration (-1) pass the core to threads of the caller's priority or higher, and only YieldToAnyThread (-2)
// lets lower ones run. thread_switch with no depression is the first two (the kernel runs a waiting thread of the same or a higher priority and comes back otherwise); for the
// third (any) the depression is kept, bounded to 1 ms. DM_YIELD_PRI=0 yields with sched_yield, as before; ab alternates with the DM_AB phases
static void yield_cpu(int any) {
    if (!(g_yield_pri_ab ? mtl_sw_on(g_yield_pri_ab) : g_yield_pri)) { sched_yield(); return; }
    thread_switch(MACH_PORT_NULL, any ? SWITCH_OPTION_DEPRESS : SWITCH_OPTION_NONE, any ? 1 : 0);
}
// A yield of the core (any: one that lets threads of lower priority run too), or a short sleep once the wait has lasted run_ns past the back-off's start
static void yield_for_(thr_t *me, uint64_t run_ns, int clock, int any) {
    uint64_t bo = yield_backoff_ns(run_ns, clock);
    if (ls_on()) { ls_yield_here(); return; }   // lockstep: every yield hands the turn on
    if (bo) backoff_sleep(me, bo); else yield_cpu(any);
}
static void yield_for(thr_t *me, uint64_t run_ns, int clock) { yield_for_(me, run_ns, clock, 0); }
// One yield SVC of the calling thread (me may be NULL); regs = the guest registers at the SVC.
// A run of yields is a wait only while the loop makes no progress: it also starts again when the caller's callee-saved registers x19–x28 differ from the last yield's. The SDK's
// YieldThread reaches the SVC through tail branches only (SDK 20: nn::os::YieldThread → ThreadManagerImplByHorizon::YieldThread, mov x0,#-1 → the svc stub), so they are the loop's own:
// a poll keeps its pointers and deadline there (Three Houses' limiter: x19 points at the last frame end, x23 is the target, the time passed is in x8; Galaxy 2's Hagi sleep poll keeps
// its state behind x19), while a loop that yields between steps of work moves its counters, and such a yield returns at once, with no host call, as one with no other thread of its
// priority to run does on the Switch. Animal Crossing: New Horizons' SaveProc builds a new island in grid walks that yield once per cell (main+0x157d020, cell x and y in w21 / w20):
// with the back-off each yield slept 250 µs, about 2,600 cells a second, and the screen stayed black with the loading icon for 77 s after the opening movie (now about 10 s).
// Breath of the Wild's PlacementMgr and RadarMgr yield once per item of their batches too (a list pointer and a count move; RadarMgr's batch is 94,263 items, which the back-off
// stretched to about 30 s): standing outdoors on the Mac, CPU energy 0.35–0.74 → 0.21–0.34 W at 60 fps, CPU 76–83% → 96–106% of a core, frame interval p99 19 → 20–21 ms.
// With sched_yield on each such yield (about 200,000 a second) it was 108–121% of a core and 0.38–0.70 W.
// A loop that waits at two yields comes back to the registers of the yield before last: Hades' NetworkPollThread (main+0x27aaa0) yields between its passes (w23 = 0) and once
// in each pass's wait for the nifm request (w23 = 2,000, its retry count), and spun a host core as one that moved on at every yield.
// A wait whose pass reads the system clock (dm_clock_reads moved since the last yield of the run) waits for a time, not for another thread's handoff: a clock wait (clock_wait).
static inline uint64_t fnv_mix(uint64_t sig, uint64_t v) { return (sig ^ v) * 0x100000001b3ull; }
static uint64_t yield_sig(const uint64_t *regs) {
    uint64_t sig = 0xcbf29ce484222325ull;
    for (int i = 19; i <= 28; i++) sig = fnv_mix(sig, regs[i]);
    return sig;
}
// Same signature with callee-saved registers holding recent guest_ticks() values replaced by a fixed sentinel. A poll loop that times its own yields
// (UE4 FNvnGPUProfiler: t0 = GetSystemTick(); SleepThread(0); stat += GetSystemTick() - t0) keeps those ticks live in x19–x28 across the SVC, which
// otherwise looks like progress on every iteration and defeats the yield back-off (FFVII Remake RHIThread: 21M yields / 300 frames, +3.2 W CPU).
static uint64_t yield_sig_ticks(const uint64_t *regs, int *masked) {
    uint64_t sig = 0xcbf29ce484222325ull;
    int m = 0;
    for (int i = 19; i <= 28; i++) {
        uint64_t v = regs[i];
        if (v && (v == dm_clock_ticks[0] || v == dm_clock_ticks[1] || v == dm_clock_ticks[2] || v == dm_clock_ticks[3])) {
            v = 0x5449434b5449434bull;
            m = 1;
        }
        sig = fnv_mix(sig, v);
    }
    if (masked) *masked = m;
    return sig;
}
// Track up to cap (<= YRUN_SIGS) distinct signatures in MRU order without duplicate eviction:
// a wait loop cycling through multiple yield sites (DKB S1,S1,S2; Ocarina S1,S2,S3; Hades S1,S2) stays matched without resetting yrun_t0,
// while moving work loops (ACNH SaveProc, BotW PlacementMgr/RadarMgr, EPD ldadd task loops) produce fresh signatures and never match.
static inline int yrun_sig_match(uint64_t *arr, uint8_t *cnt, int cap, int same, uint64_t sig) {
    if (!same) { arr[0] = sig; *cnt = 1; return 0; }
    int n = *cnt < cap ? *cnt : cap;
    for (int i = 0; i < n; i++) {
        if (arr[i] == sig) {
            for (int j = i; j > 0; j--) arr[j] = arr[j - 1];
            arr[0] = sig;
            return 1;
        }
    }
    if (n < cap) n++;
    *cnt = (uint8_t)n;
    for (int j = n - 1; j > 0; j--) arr[j] = arr[j - 1];
    arr[0] = sig;
    return 0;
}
static void clock_wait(thr_t *me, uint64_t sig, uint64_t now, int predict);
static void thr_yield(thr_t *me, const uint64_t *regs) {
    int any = (int64_t)regs[0] == -2;   // YieldToAnyThread
    if (!me) { yield_cpu(any); return; }
    if (ls_on()) { me->nyield++;   // lockstep: a yield hands the turn on; one whose pass read the clock polls for time
        if (dm_clock_reads != me->yrun_clk) { me->yrun_clk = dm_clock_reads; ls_poll_time(); return; }
        ls_yield_here(); return; }
    uint64_t y0 = now_ns(), sig = yield_sig(regs);
    int clk_read = dm_clock_reads != me->yrun_clk;
    int masked = 0;
    uint64_t tsig = clk_read ? yield_sig_ticks(regs, &masked) : sig;
    int same = me->yrun_svc + 1 == me->nsvc;   // no other SVC since the thread's last step
    int sig_hit = yrun_sig_match(me->yrun_sigs, &me->yrun_nsig, YRUN_SIGS, same, sig);
    int tsig_hit = yrun_sig_match(me->yrun_tsigs, &me->yrun_ntsig, YRUN_SIGS, same, tsig);
    int moved = same && !sig_hit;   // the loop moved on since its last YRUN_SIGS distinct steps
    int tick_poll = 0;
    if (moved && clk_read && masked && tsig_hit) { moved = 0; tick_poll = 1; }
    int clock = g_yield_clock && me->yrun_yield && me->yrun_yield == me->nsvc && !moved && clk_read && !tick_poll;   // consecutive yields whose pass read the clock
    me->nyield++; if (!same || moved) me->yrun_t0 = y0; me->yrun_svc = me->nsvc; me->yrun_yield = me->nsvc + 1;
    me->yrun_clk = dm_clock_reads;
    if (clock) { me->nclkyield++; clock_wait(me, sig, y0, g_yield_clock == 2 && !dm_detclock_enabled()); }
    else if (!moved) yield_for_(me, y0 - me->yrun_t0, tick_poll && g_yield_clock != 0, any);
    me->poll_ret = moved ? y0 : now_ns();
    if (clock && sig == me->cw_sig) me->cw_last = me->poll_ret;
    if (me->handle == 0x1001) { g_main_yield_ns += me->poll_ret - y0; g_main_yield_n++; }
}
// Clock waits: a run of yields whose passes read the system clock waits for a time, not for another thread's handoff, so it has no 2 ms start of plain yields (yield_backoff_ns).
// Three Houses' frame limiter (main+0x5be430: yield, read the tick, until 60/fps ticks of 1/59.94 s have passed since the last frame end) made about 9,700 plain yields a frame on a
// performance core with the start. Backing off from the first yield alone took its CPU energy on the Mac from 0.3-0.8 to 0.2-0.35 W, but its frames still took 16.8 ms instead of 16.68
// (59.5 fps): the back-off cannot know the deadline, so each wait ended up to 250 µs late (nanosleep's slack adds a quarter); a 100 µs cap made it 16.73 ms at 0.6-1.0 W.
// A wait that ends at a steady period knows its deadline, though: its last end plus the period. The loop followed (one per thread, by its x19–x28) learns the period from the times its
// waits end (after their last yield); after three periods in a row within CW_TOL of each other, a wait sleeps on time (sleep_precise) from its first clock yield to CW_MARGIN before the
// predicted end, polls with plain yields from there for 2 CW_MARGIN, and then backs off from that point. A wait that ends at the first poll after such a sleep may have ended late.
// The first time, the period is taken 2 CW_MARGIN shorter: one learned from waits the back-off ended carries their lateness, which is more than CW_MARGIN; the second time in a row
// the period changed (a game going from 30 to 60) and is learned again, so such a change costs two late waits. A prediction that comes too early (the period got longer) only costs
// the polls and back-off sleeps until the end, and that wait's end teaches the new period. The loop followed changes once it has not ended a wait for a second while another clock
// wait runs; until then the other wait backs off from its own start and leaves what is known of the followed one as it is. Three Houses without its old per-build cut (its limiter
// made to sleep) on the Mac: 59.8-60.0 fps, frame p50 16.67-16.81 ms, 0.09-0.16 W of CPU (with the cut 16.68 ms, 0.11-0.49 W). make -C dm/host/tests build/t_clockwait
// checks the cases on a test clock
#define CW_MARGIN 150000   // ns before the predicted end where the sleep stops (sleep_precise ends within 20 µs)
#define CW_TOL 250000      // two periods within this are the same
static void clock_wait(thr_t *me, uint64_t sig, uint64_t now, int predict) {
    if (me->cw_run != me->yrun_t0) {   // the run's first clock yield (its second yield: the first follows another SVC)
        if (sig != me->cw_sig) {
            if (me->cw_sig && now - me->cw_last < 1000000000ull) { yield_for(me, now - me->yrun_t0, 1); return; }   // another clock wait: the followed loop is still in use
            me->cw_sig = sig; me->cw_end = me->cw_per = me->cw_per2 = 0; me->cw_ok = me->cw_pred = me->cw_trip = 0;
        } else {
            if (me->cw_pred && !me->cw_after) {   // the last wait ended at the first poll after its predicted sleep: maybe late
                // once: the period learned from waits the back-off ended carries their lateness (up to 250 µs, and nanosleep's quarter): predict it shorter;
                // twice in a row: the period changed, learn it again
                if (me->cw_trip++ || me->cw_per < 4 * CW_MARGIN) { me->cw_ok = 0; me->cw_trip = 0; }
                else { me->cw_per -= 2 * CW_MARGIN; me->cw_per2 = 0; }
            } else if (me->cw_end) {
                me->cw_trip = 0;
                uint64_t per = me->cw_last - me->cw_end;
                me->cw_ok = me->cw_per && per + CW_TOL > me->cw_per && per < me->cw_per + CW_TOL ? me->cw_ok + (me->cw_ok < 3) : 0;
                me->cw_per2 = me->cw_per; me->cw_per = per;
            }
            me->cw_end = me->cw_last;
        }
        me->cw_run = me->yrun_t0;
        me->cw_pred = me->cw_after = 0;
        if (predict && me->cw_ok >= 3) {
            uint64_t per = me->cw_per2 && me->cw_per2 < me->cw_per ? me->cw_per2 : me->cw_per, dl = me->cw_end + per;   // the shorter of the last two periods
            if (dl > now + 2 * CW_MARGIN) {
                me->nbackoff++; me->ncwpred++; me->sleeping = 1; sleep_precise(dl - CW_MARGIN); me->sleeping = 0;
                me->cw_pred = 1; me->cw_wake = now_ns(); return;
            }
        }
    } else if (me->cw_pred) {   // polling after the predicted sleep
        me->cw_after++;
        uint64_t past = now > me->cw_wake ? now - me->cw_wake : 0;
        if (past < 2 * CW_MARGIN) yield_cpu(0); else yield_for(me, past - 2 * CW_MARGIN, 1);
        return;
    }
    yield_for(me, now - me->yrun_t0, 1);
}
// Spin waits (patch_nso.py "Spin waits"): a guest loop that polls memory with no SVC, which the rewriter has made go through a spin gate on every pass after the first. On the Switch
// such a poll costs nothing while another thread of its core has work (a higher-priority one preempts it); here it takes a host core from the threads doing the work: Paper Mario:
// The Thousand-Year Door's three job workers (main+0xa8e680) spun at 94% of a core each in Rogueport on an iPhone, which ran at 24 fps. The gate alone slows the poll down, and on the
// Mac that was the whole gain (the workers' CPU fell about tenfold, see docs/development.md): most waits are short handoffs between workers. A wait (passes with no SVC between them
// and at most SPIN_GAP_NS of guest work between two) therefore polls on for its first DM_SPIN_POLL µs (2000, the yield back-off's start), and then sleeps as a run of yields does
// (yield_backoff_ns, DM_YIELD_BACKOFF), which leaves the core to the threads doing the work. A sched_yield on every pass instead (DM_SPIN_POLL=0) raised the Mac's frame p95 by 2-5 ms,
// as a yield there hands the core to other processes. DM_SPIN=0: no sleeps either. gate = the gate's address, site = the loop head (module offset)
#define SPIN_GAP_NS 20000
void dm_spin_wait(uint64_t gate, uint64_t site) {
    thr_t *me = pthread_getspecific(g_keythr);
    if (!me) return;
    if (ls_on()) { me->nspin++; ls_yield_here(); return; }   // lockstep: every spin pass hands the turn on
    uint64_t now = now_ns();
    if (me->srun_svc != me->nsvc || now - me->spin_ret > SPIN_GAP_NS) me->srun_t0 = now;   // a new wait
    me->srun_svc = me->nsvc; me->nspin++;
    if (site != me->spin_site || !me->spin_mod) { const module_t *m = module_of((void *)gate); me->spin_mod = m ? m->name : "?"; me->spin_site = site; }
    if (g_spin_on && now - me->srun_t0 >= g_spin_poll_ns) { me->nyield++; yield_for(me, now - me->srun_t0, 0); }
    me->spin_ret = now_ns();
}
// Pure clock-polling spin loops (cntpct_el0 / svc GetSystemTick with no YieldThread or spin-wait gate):
// a guest loop that polls the system counter without yielding burns a host core and, on fast Apple Silicon, can read
// delta_ticks == 0 or 1 (~52 ns at 19.2 MHz) so integer conversions to coarser units (e.g. Transistor's MonoGame Game.Tick
// at main+0x3cf138 converting delta_ticks to 10 MHz C# TimeSpan ticks via trunc(dt * 10 / 19.2) and unconditionally advancing
// prev_ticks) discard almost every tick and stretch a 16.67 ms wait to ~833 ms.
// Fast path: checking site, nsvc and gap <= CLK_POLL_GAP_NS keeps ordinary clock reads off any register hashing or sleep.
// Once CLK_POLL_MIN consecutive polls at the same site keep identical x19-x29 (with live dm_clock_ticks masked), the thread
// backs off with yield_for(..., clock=1), respecting DM_YIELD_CLOCK and DM_YIELD_BACKOFF, eliminating tick truncation and idle CPU burn.
#define CLK_POLL_GAP_NS 10000
#define CLK_POLL_MIN 16
void dm_clock_poll(uint64_t site, const uint64_t *regs) {
    if (!g_yield_clock || !g_bo_cap) return;
    thr_t *me = pthread_getspecific(g_keythr);
    if (!me) return;
    uint64_t now = now_ns();
    if (site != me->clk_site || me->clk_svc != me->nsvc || now < me->clk_ret || now - me->clk_ret > CLK_POLL_GAP_NS) {
        me->clk_site = site; me->clk_svc = me->nsvc; me->clk_run = 0; me->clk_ret = now;
        return;
    }
    uint64_t sig = fnv_mix(yield_sig_ticks(regs, NULL), regs[29]);
    if (!me->clk_run || sig != me->clk_sig) {
        me->clk_sig = sig; me->clk_t0 = now; me->clk_run = 1; me->clk_ret = now;
        return;
    }
    if (me->clk_run < CLK_POLL_MIN) me->clk_run++;
    if (me->clk_run >= CLK_POLL_MIN && !dm_detclock_enabled()) {
        me->nyield++; me->nclkyield++;
        yield_for(me, now - me->clk_t0, 1);
        me->clk_ret = now_ns();
    } else {
        me->clk_ret = now;
    }
}
// Short timed waits as polls. A wait with a timeout under 20 µs (a condition variable, WaitSynchronization or WaitForAddress) that times out is a poll, as a SleepThread that short is
// (case 0x0B): Hyrule Warriors: Definitive Edition (KTGL, SDK 3.5.1) waits out its frames in two such loops, its main thread with TimedWaitEvent(30 ns) and SleepThread(1 µs) in turn
// (main+0x2acdc0; 3,400 passes a frame at 60 fps), its update thread with TimedWaitEvent(500 ns) alone (main+0x2ad224). The waits were SVCs between the yields, so every yield began a new run
// and the back-off never started: 4.6 W of CPU on the Mac in its first battle. Such a wait is now a step of the run of yields: it continues the run when the SVC before it was one of the
// run's steps and under SPIN_GAP_NS of guest work came after it (as for spin waits; a loop that works between its waits starts a new run each time), and once the run has lasted the
// back-off's start its timeout becomes the back-off's sleep (yield_backoff_ns), which, unlike the sleep, ends at once when the wait is signalled. The yields' register test does not
// apply: at the SVC the SDK's own frames hold the time left (SDK 3.5.1 InternalConditionVariableImplByHorizon::TimedWait, x21). → the timeout to wait with
static int64_t poll_wait_begin(thr_t *me, int64_t ns) {
    if (ns <= 0 || ns >= 20000 || !me || ls_on()) return ns;
    uint64_t now = now_ns();
    if (me->yrun_svc + 1 != me->nsvc || now - me->poll_ret > SPIN_GAP_NS) { me->yrun_t0 = now; me->yrun_nsig = 0; me->yrun_ntsig = 0; }   // a new run
    me->yrun_svc = me->nsvc;
    uint64_t bo = yield_backoff_ns(now - me->yrun_t0, 0);
    if (bo <= (uint64_t)ns) return ns;
    me->nyield++; me->nbackoff++;   // counted as a yield that backed off (the power line)
    return (int64_t)bo;
}
// After the wait (ns: the guest's timeout; regs: the guest registers at the SVC; target_sig: the wait's target and caller lr): a signalled wait ends the run, the loop moves on.
// Zero-timeout waits as polls too. Horizon answers a wait with a timeout of 0 at once, TimedOut while the condition holds (mesosphere's WaitIfEqual / WaitIfLessThan,
// WaitSynchronization and the condition variable's wait, which still releases the lock), and so does the host. A loop of them that makes no progress waits for another thread:
// an audio thread of 01007ED02424E000 made 4.7 million WaitForAddress(wait if equal, timeout 0) calls a second, a whole host core at 4 W of CPU (issue #1768), and LucaSystem's
// PreLoad thread calls TimedWaitLightEvent(ev, 0) → WaitForAddress(wait if equal, timeout 0) ~6.5 million times a second (PR #3336). A zero-timeout poll that times out is a
// step of the run of yields, by the yields' rules (thr_yield): it continues the run when the SVC before it was one of the run's steps, under SPIN_GAP_NS of guest work came
// after it, and the caller's signature matches one of the last two steps'. Unlike tail-branch YieldThread, non-tail-call SDK wrappers (TryWaitSystemEvent, TryWaitInterProcessEvent,
// TryWaitThread, TimedWaitLightEvent) save and overwrite x19–x21+ with constants (0xea01, 1, 0xec01), hiding moving caller indices and targets; mixing target_sig (SVC,
// address/type/value or handle list, and lr) distinguishes polling distinct objects even when x19–x28 look identical. poll_wait_end does not set yrun_yield so a zero-timeout wait
// cannot leak a stale yrun_clk into clock_wait on a subsequent yield. Once the run has lasted the back-off's start (2 ms), the thread sleeps the back-off after the poll
// (backoff_sleep), then answers TimedOut. A sleep, not a longer wait as poll_wait_begin makes: the thread is never a waiter, so it takes no wake that a signal with a count means
// for a real waiter, never inflates SignalToAddress type 2's waiter count, never consumes CancelSynchronization, and the answer stays Horizon's. A poll that does not time out ends the run
static void poll_wait_end(thr_t *me, int64_t ns, int64_t r, const uint64_t *regs, uint64_t target_sig) {
    if (ns < 0 || ns >= 20000 || !me) return;
    if (ls_on()) { if (r == R_TIMEOUT) ls_yield_here(); return; }   // lockstep: a poll that timed out hands the turn on
    if (r != R_TIMEOUT) { me->yrun_svc = 0; return; }
    if (ns) { me->poll_ret = now_ns(); return; }
    uint64_t now = now_ns(), sig = fnv_mix(yield_sig(regs), target_sig);
    int same = me->yrun_svc && me->yrun_svc + 1 == me->nsvc && now >= me->poll_ret && now - me->poll_ret <= SPIN_GAP_NS;
    int hit = yrun_sig_match(me->yrun_sigs, &me->yrun_nsig, 2, same, sig);
    if (!same || !hit) me->yrun_t0 = now;   // a new run: another SVC or guest work came between, or the loop moved on
    me->yrun_svc = me->nsvc;
    uint64_t bo = yield_backoff_ns(now - me->yrun_t0, 0);
    if (bo) { me->nyield++; backoff_sleep(me, bo); }   // counted as a yield that backed off (the power line)
    me->poll_ret = now_ns();
}
// Short sleeps as polls. A loop that sleeps a few tens of microseconds between checks of a flag polls: on the Switch such a sleep costs little, here each one wakes a host
// core. Unity 6's job workers do it while idle (Hollow Knight: Silksong, main+0xbd99e0: SleepThread of a global 25 µs between looks at the job queue, or a yield, by another global),
// about 25,000 times a second from one worker, which kept a performance core awake (CPU 22% of a core, 29,000 wakeups a second on the Mac). A sleep shorter than the back-off's
// longest sleep (yield_backoff_cap, 250 µs; DM_YIELD_BACKOFF sets both) is a step of the run of yields, as a short timed wait is (poll_wait_begin): it continues the run when the SVC
// before it was one of the run's steps and under SPIN_GAP_NS of guest work came after it, and once the run has lasted the back-off's start (2 ms) it sleeps the back-off's length
// when that is longer (one nanosleep). A loop that does work between its sleeps starts a new run each time, and the first 2 ms of a wait (a handoff between threads) keep the
// guest's own sleep. Not a clock wait (clock_wait): a loop that sleeps until a time it reads is lengthened the same way, up to the cap late (no such game is known)
void dm_guest_sleep_ns(int64_t ns);
static void poll_sleep(thr_t *me, int64_t ns) {
    if (ls_on()) { dm_guest_sleep_ns(ns); return; }
    uint64_t now = now_ns();
    if (me->yrun_svc + 1 != me->nsvc || now - me->poll_ret > SPIN_GAP_NS) { me->yrun_t0 = now; me->yrun_nsig = 0; me->yrun_ntsig = 0; }   // a new run
    me->yrun_svc = me->nsvc;
    uint64_t bo = yield_backoff_ns(now - me->yrun_t0, 0);
    if (bo > (uint64_t)ns) { me->nyield++; backoff_sleep(me, bo); }
    else dm_guest_sleep_ns(ns);
    me->poll_ret = now_ns();
}
// The threads that yielded or passed through spin waits most since the last call (the power line every 300 frames, hle_nvn.c): "handle name N (back-off sleeps M)", at most two,
// N the yields (spin wait passes that yielded among them), with the clock waits' yields among them ("; clock waits C"), the spin wait passes and the last one's site ("; spin passes K, last at main+0x…")
void dm_yield_top(char *out, size_t n) {
    thr_t *top[2] = {0}; uint64_t d[2] = {0}, b[2] = {0}, c[2] = {0}, cp[2] = {0}, s[2] = {0}, r[2] = {0}, lsw = 0, lsl = 0;
    g_lock();
    for (thr_t *t = g_all; t; t = t->all) {
        uint64_t cur_lsw = atomic_load_explicit(&t->nlspin, memory_order_relaxed), cur_lsl = atomic_load_explicit(&t->nlspin_lost, memory_order_relaxed);
        lsw += cur_lsw - t->nlspin_seen; lsl += cur_lsl - t->nlspin_lost_seen; t->nlspin_seen = cur_lsw; t->nlspin_lost_seen = cur_lsl;
        uint64_t y = t->nyield - t->nyield_seen, bo = t->nbackoff - t->nbackoff_seen, ck = t->nclkyield - t->nclkyield_seen, pr = t->ncwpred - t->ncwpred_seen, sp = t->nspin - t->nspin_seen, k = y + sp;
        t->nyield_seen = t->nyield; t->nbackoff_seen = t->nbackoff; t->nclkyield_seen = t->nclkyield; t->ncwpred_seen = t->ncwpred; t->nspin_seen = t->nspin;
        if (k > r[0]) { top[1] = top[0]; d[1] = d[0]; b[1] = b[0]; c[1] = c[0]; cp[1] = cp[0]; s[1] = s[0]; r[1] = r[0]; top[0] = t; d[0] = y; b[0] = bo; c[0] = ck; cp[0] = pr; s[0] = sp; r[0] = k; }
        else if (k > r[1]) { top[1] = t; d[1] = y; b[1] = bo; c[1] = ck; cp[1] = pr; s[1] = sp; r[1] = k; }
    }
    size_t o = 0; char nb[32];
    for (int i = 0; i < 2 && top[i] && o < n; i++) {
        o += snprintf(out + o, n - o, "%s%#x '%s' %llu times (back-off sleeps %llu", i ? ", " : "", top[i]->handle, thr_name(top[i], nb, sizeof nb), (unsigned long long)d[i], (unsigned long long)b[i]);
        if (o < n && c[i]) o += snprintf(out + o, n - o, "; clock waits %llu, %llu of them slept to a predicted end", (unsigned long long)c[i], (unsigned long long)cp[i]);
        if (o < n && s[i]) o += snprintf(out + o, n - o, "; spin passes %llu, last at %s+%#llx", (unsigned long long)s[i], top[i]->spin_mod, (unsigned long long)top[i]->spin_site);
        if (o < n) o += snprintf(out + o, n - o, ")");
    }
    g_unlock();
    if (!o && n) o = (size_t)snprintf(out, n, "none");
    if ((lsw || lsl) && o < n) snprintf(out + o, n - o, "; contended locks polled free %llu, slept after the poll %llu", (unsigned long long)lsw, (unsigned long long)lsl);
}
// CPU time of the guest threads since the last call, by Switch priority band (<= 44: the main thread's level and above; 45-59; >= 60) and the three busiest threads with their priority.
// For the power line (hle_nvn.c power_line): it shows which threads a priority-to-QoS mapping would move and how much CPU they use. secs = the window length
void dm_thread_cpu(char *out, size_t n, double secs) {
    thr_t *top[3] = {0}; double d[3] = {0}, band[3] = {0};
    g_lock();
    for (thr_t *t = g_all; t; t = t->all) {
        if (!t->mport || t->exited) continue;
        thread_basic_info_data_t bi; mach_msg_type_number_t c = THREAD_BASIC_INFO_COUNT;
        if (thread_info(t->mport, THREAD_BASIC_INFO, (thread_info_t)&bi, &c) != KERN_SUCCESS) continue;
        uint64_t us = (uint64_t)(bi.user_time.seconds + bi.system_time.seconds) * 1000000u + (uint64_t)(bi.user_time.microseconds + bi.system_time.microseconds);
        double ms = t->cpu_seen_us && us > t->cpu_seen_us ? (us - t->cpu_seen_us) / 1e3 / secs : 0; t->cpu_seen_us = us;   // ms per second; a thread's first report only takes its baseline
        band[t->prio <= 44 ? 0 : t->prio < 60 ? 1 : 2] += ms;
        for (int i = 0; i < 3; i++) if (ms > d[i]) { for (int j = 2; j > i; j--) { top[j] = top[j - 1]; d[j] = d[j - 1]; } top[i] = t; d[i] = ms; break; }
    }
    size_t o = (size_t)snprintf(out, n, "by guest priority ≤44 %.0f / 45–59 %.0f / ≥60 %.0f ms/s; top: ", band[0], band[1], band[2]); char nb[32];
    for (int i = 0; i < 3 && top[i] && o < n; i++)
        o += (size_t)snprintf(out + o, n - o, "%s%#x '%s' priority %d %.0f ms/s%s", i ? ", " : "", top[i]->handle, thr_name(top[i], nb, sizeof nb), top[i]->prio, d[i], top[i]->host_owned ? " (host-created)" : "");
    if (!top[0] && o < n) snprintf(out + o, n - o, "none");
    g_unlock();
}
// Sleep until dl (host monotonic ns) on time: macOS nanosleep / mach_wait_until carry timer slack; measured, 33 ms sleeps take about 36.4 ms, 5 ms take 6.1 ms, 1 ms take 1.26 ms (the same at any QoS).
// Metroid Dread's sound thread sleeps "33 ms minus this round's work" (main+0xf95b0), and on the host its period became 36.9 ms; cutscenes render a frame whenever the audio play position that thread updates moves, so they ran at about 27 fps (30 on the Switch).
// Each step sleeps only 3/4 of the remaining time (the slack is at most about 25%, so it never oversleeps), looping until within 20 µs: a 33 ms sleep takes about 4 system calls with an error of tens of microseconds, and nothing spins
static void sleep_precise(uint64_t dl) {
    for (int i = 0; i < 16; i++) {
        uint64_t now = now_ns(); if (now + 20000 >= dl) return;
        uint64_t rem = dl - now, s = rem < 100000 ? rem : rem - rem / 4;
        struct timespec ts = {(time_t)(s / 1000000000u), (long)(s % 1000000000u)}; nanosleep(&ts, 0);
    }
}
// SleepThread takes a relative duration. Host time lets the thread resume even if its work is needed to present the next frame.
// Short sleeps (< 100 µs, including Switch 2 EPD's exact 20,000 ns = freq / 50000 barrier sleep) issue a single direct nanosleep
// instead of passing through sleep_precise's 20 µs residual cutoff, which otherwise returned immediately in 0 ns.
// Also used by host hooks that block on hardware (hle_net.c: Poll / Select with nothing to wait on).
void dm_guest_sleep_ns(int64_t ns) {
    if (ns <= 0) return;
    thr_t *me = pthread_getspecific(g_keythr);
    if (me && ls_on()) {   // lockstep: a sleep on the guest clock, the turn handed on meanwhile
        g_lock(); ls_turn *e = &me->turn; ls_init(e, me, me->handle); me->sleeping = 1; e->gdl = guest_ns() + (uint64_t)ns; e->gexp = 0; e->gtimer = 1;
        ls_release(e); while (!e->gexp) g_cond_wait(&me->cv, NULL); e->gtimer = 0; me->sleeping = 0; ls_acquire(e); g_unlock(); return; }
    if (me) me->sleeping = 1;
    if (ns < 100000) {
        struct timespec ts = {0, (long)ns};
        nanosleep(&ts, 0);
    } else {
        sleep_precise(now_ns() + (uint64_t)ns);
    }
    if (me) me->sleeping = 0;
}
// A host hook's bounded wait on a host condition variable (m held), a sleep to a garbage collector's pause like dm_guest_sleep_ns; the caller checks its condition and the clock
void dm_guest_cond_wait_ns(pthread_cond_t *c, pthread_mutex_t *m, int64_t ns) {
    thr_t *me = pthread_getspecific(g_keythr);
    if (me && ls_on() && ns > 0) { pthread_mutex_unlock(m); dm_guest_sleep_ns(ns); pthread_mutex_lock(m); return; }   // lockstep: a guest-clock sleep (the caller checks its condition again)
    if (me) me->sleeping = 1;
    struct timespec ts = {ns / 1000000000, ns % 1000000000};
    pthread_cond_timedwait_relative_np(c, m, &ts);
    if (me) me->sleeping = 0;
}
int svc_thread(int num, uint64_t *regs) {
    if (ls_on()) {   // lockstep: the GPU at rest first; a game thread in an SVC off its turn would run beside the thread on turn
        ls_gpu_settle();
        thr_t *g = pthread_getspecific(g_keythr); static _Atomic uint64_t off;
        if (g && g_ls_holder != &g->turn && atomic_fetch_add(&off, 1) < 20) { char nb[32]; LOG("[RED] DM_LOCKSTEP: thread %#x '%s' entered SVC %#x off its turn", g->handle, thr_name(g, nb, sizeof nb), num); }
    }
    thr_t *me = pthread_getspecific(g_keythr);
    int r = svc_thread_impl(num, regs, me);
    int ls_hand = me && me->yield_pending && ls_on();   // lockstep: the same-core handoff below, as a fixed point of the order, once the handoff's epoch has moved
    // The default path hands off only after a wake. The optional broader mode
    // also checks peers that were already runnable, without serializing every
    // game's SVCs behind unrelated busy workers by default.
    if (me && (g_core_preempt || me->yield_pending)) {
        uint64_t t0 = now_ns(); int w = dm_yield_to_core_peers(g_core_preempt);
        if (w) { g_preempt_n++; g_preempt_ns += now_ns() - t0; }
    }
    if (me) {
        me->yield_pending = 0;
        if (me->hand_dirty) {
            me->hand_dirty = 0;
            uint64_t ep = atomic_load_explicit(&me->hand_epoch, memory_order_relaxed);
            atomic_store_explicit(&me->hand_epoch, ep + 1, memory_order_release);
        }
    }   // the handoff is complete: threads this one made runnable no longer hold it
    if (ls_hand) { g_lock(); ls_core_handoff(me); g_unlock(); }
    return r;
}
// A lock word whose owner handle names no thread, seen by ArbitrateLock or SignalProcessWideKey: log the first eight
// with the address, the word, the thread that waited and the return address of the SVC that met it (called without G)
static void lock_owner_red(const char *svc, uint64_t addr, uint32_t word, uint32_t owner, const char *role, uint32_t thread, const char *from, uint64_t lr, const char *answer) {
    static _Atomic int n;
    if (atomic_load_explicit(&n, memory_order_relaxed) >= 8) return;   // checked first, so a caller that keeps hitting it does not count on until the counter wraps
    int k = atomic_fetch_add_explicit(&n, 1, memory_order_relaxed);
    if (k >= 8) return;
    module_t *m = module_of((void *)lr); char at[48];
    if (m) snprintf(at, sizeof at, "%s+%#llx", m->name, (unsigned long long)(lr - (uint64_t)m->base)); else snprintf(at, sizeof at, "%#llx", (unsigned long long)lr);
    LOG("[RED] %s: the lock word %#x at %#llx names no thread (owner handle %#x, %s %#x): answered %s, as Horizon does; %s %s%s",
        svc, word, (unsigned long long)addr, owner, role, thread, answer, from, at, k == 7 ? " (no more of these lines are logged)" : "");
}
static int svc_thread_impl(int num, uint64_t *regs, thr_t *me) {
    if (me) { me->last_svc = num; me->last_lr = regs[30]; me->nsvc++; }
    if (g_flag.thr && num != 0x0B) LOG("[%#x] svc %#x x0=%#llx x1=%#llx x2=%#llx x3=%#llx", me ? me->handle : 0, num, regs[0], regs[1], regs[2], regs[3]);
    switch (num) {
    case 0x08: {  // CreateThread(→w1 handle; x1 entry, x2 argument, x3 stack top, w4 priority, w5 core)
#if defined(__aarch64__)
        // Horizon's svcCreateThread clones the creator's FPCR and FPSR onto the new thread (KThreadContext::CloneFpuStatus);
        // Darwin's pthread_create starts every thread with FPCR = 0, dropping flush-to-zero (FZ) on worker threads spawned after main sets it.
        uint64_t init_fpcr = 0, init_fpsr = 0;
        __asm__ volatile("mrs %0, fpcr\n\tmrs %1, fpsr" : "=r"(init_fpcr), "=r"(init_fpsr));
#endif
        thr_t *t = calloc(1, sizeof *t);
        pthread_cond_init(&t->cv, NULL); pthread_cond_init(&t->pcv, NULL);
        t->entry = regs[1]; t->arg = regs[2]; t->stack_top = regs[3] & ~0xFull;
#if defined(__aarch64__)
        t->init_fpcr = (uint32_t)init_fpcr; t->init_fpsr = (uint32_t)init_fpsr;
#endif
        // Core -2 (IdealCoreUseProcessValue) = the process's default ideal core (0 for this game), with an affinity mask of just that core - as in the Horizon kernel. It used to be recorded as -2 and GetCurrentProcessorNumber answered -2;
        //   SMBW's font engine picks its per-core engine slot by the current core number and crashed indexing with -2 (main +0x107dbc0, SequenceBackgroundWorker thread)
        t->prio = (int)regs[4]; t->core = (int)regs[5] >= 0 ? (int)regs[5] : 0; t->mask = 1ull << t->core;
        t->born_ns = now_ns(); t->born_tick = dm_thread_tick_fn ? dm_thread_tick_fn() : 0;
        g_lock(); t->handle = h_new(O_THREAD, t); t->id = g_next_id++; g_unlock();
        pthread_attr_t a; pthread_attr_init(&a); pthread_attr_setstacksize(&a, 1 << 20);
        { void *st = dm_lockstep_vm(1 << 20, 0); if (st) { mprotect(st, 16384, PROT_NONE); pthread_attr_setstack(&a, st, 1 << 20); } }   // lockstep: its host stack at a fixed address
        pthread_attr_setdetachstate(&a, PTHREAD_CREATE_DETACHED);   // Host resources are reclaimed on exit (the guest waits through the handle, no join)
        pthread_t pt; int rc = pthread_create(&pt, &a, thread_main, t); if (rc) die("pthread_create for guest thread %#x: %s", t->handle, strerror(rc));   // EAGAIN: no room for its 1 MB stack or a thread limit (the crash's address space line)
        pthread_attr_destroy(&a);
        // pthread_create writes its output without G; publish that value and the registry link together.
        g_lock(); t->pt = pt; t->all = g_all; g_all = t; g_unlock();
        if (g_flag.thr) LOG("CreateThread h=%#x entry=%#llx arg=%#llx sp=%#llx prio=%d core=%d", t->handle, t->entry, t->arg, t->stack_top, t->prio, t->core);
        regs[0] = 0; regs[1] = t->handle; return 1;
    }
    case 0x09: {  // StartThread(w0)
        g_lock();
        thr_t *t = h_get((uint32_t)regs[0], O_THREAD);
        if (t) {
            t->started = 1; wake_queue(t); note_runnable(t);
            if (ls_on()) { ls_init(&t->turn, t, t->handle); ls_enqueue(&t->turn); }   // lockstep: queued where it was started
            if (me && me->yield_pending) { t->start_by = me; t->start_epoch = atomic_load_explicit(&me->hand_epoch, memory_order_relaxed); me->hand_dirty = 1; }   // this start holds its caller: dm_thread_service_request
        }
        g_unlock();
        regs[0] = t ? 0 : R_BAD_HANDLE; return 1;
    }
    case 0x0A: thread_exit(me ? me : cur()); return 1;
    case 0x0B: {  // SleepThread(x0 ns); 0/-1/-2 = the various kinds of yield
        int64_t ns = (int64_t)regs[0];
        // A sleep, and YieldToAnyThread (-2), which takes the thread off its core so that lower-priority threads run there, end its part in a handoff;
        // the other yields (0, -1) pass the core only to threads of its own priority or higher
        if ((ns > 0 || ns == -2) && me && me->nhand) { g_lock(); hand_leave(me); g_unlock(); }
        if (me && ns >= 20000 && (uint64_t)ns < yield_backoff_cap()) poll_sleep(me, ns);   // a short sleep: a poll
        else if (ns >= 20000) dm_guest_sleep_ns(ns);
        // Yield (0 / -1 / -2), and sleeps shorter than 20 µs, which sleep_precise would return from at once: Super Mario Galaxy's Hagi polls with SleepThread(100 ns) (main+0x517c),
        // which kept a core at 100% (1.4 billion calls in 200 s); as yields they get the back-off below.
        // Count and time of the main thread's yields are recorded: a render task graph's "wait for everything to finish" is often pure polling + yield; measure how much of a frame it takes
        else thr_yield(me, regs);
        return 1;
    }
    case 0x0C: { g_lock(); thr_t *t = h_get((uint32_t)regs[1], O_THREAD);
        regs[0] = t ? 0 : R_BAD_HANDLE; regs[1] = t ? (uint64_t)t->prio : 0; g_unlock(); return 1; }
    case 0x0D: { g_lock(); thr_t *t = h_get((uint32_t)regs[0], O_THREAD);   // SetThreadPriority; under DM_QOS_MAP the class follows (now on the calling thread, else at the target's next SVC)
        if (t) { if (t->prio != (int)regs[1]) thr_epoch_bump(); t->prio = (int)regs[1]; if (g_qos_map) { if (t == (me ? me : cur())) qos_apply(t); else atomic_store(&t->qos_pending, 1); } }
        regs[0] = t ? 0 : R_BAD_HANDLE; g_unlock(); return 1; }
    // The handle queries below hold G across lookup and read, as every other thread SVC does: CloseHandle frees an exited thread under G, and a lookup without it could read a freed object
    case 0x0E: { g_lock(); thr_t *t = h_get((uint32_t)regs[2], O_THREAD);
                 regs[0] = t ? 0 : R_BAD_HANDLE; regs[1] = t ? (uint64_t)(uint32_t)t->core : 0; regs[2] = t ? t->mask : 0; g_unlock(); return 1; }
    case 0x0F: {  // SetThreadCoreMask(w0, w1 ideal core, x2 mask): -2 = use the process default (ideal core 0, mask of just that core), -1 = don't care, -3 = leave the ideal core unchanged (as in the Horizon kernel); the host only keeps the bookkeeping
        g_lock();
        thr_t *t = h_get((uint32_t)regs[0], O_THREAD);
        if (t) { int c = (int)regs[1], core = t->core; uint64_t mask = t->mask;
            if (c >= 0) core = c; if (c == -2) { core = 0; mask = 1; } else if (regs[2]) mask = regs[2];
            // The ideal core is not in the new mask (-2/-3 keep the ideal core but pin the thread to other cores): as in Horizon, move the ideal core to the lowest core in the mask.
            // Otherwise GetCurrentProcessorNumber reports core 0 even for threads pinned to cores 1 / 2, and a job system with per-core queues (SMBW's BaseProcExecutor) takes core 0's work while nobody drains the queues of cores 1 / 2
            if (mask && (core < 0 || !(mask >> core & 1))) core = __builtin_ctzll(mask);
            // The final values only, each in one store: GetCurrentProcessorNumber on the target reads them without G
            if (mask != t->mask || core != t->core) thr_epoch_bump();
            __atomic_store_n(&t->mask, mask, __ATOMIC_RELAXED); __atomic_store_n(&t->core, core, __ATOMIC_RELAXED); }
        g_unlock();
        regs[0] = t ? 0 : R_BAD_HANDLE; return 1;
    }
    case 0x10: { thr_t *t = me ? me : cur(); int c = __atomic_load_n(&t->core, __ATOMIC_RELAXED); uint64_t m = __atomic_load_n(&t->mask, __ATOMIC_RELAXED);   // A thread with no ideal core reports the lowest core its mask allows.
                 // Without G: games ask often (Pokémon Scarlet ~7,400 times a second), and SetThreadCoreMask from another thread stores each field once (relaxed atomics, no torn or intermediate value)
                 regs[0] = (uint64_t)(uint32_t)(c >= 0 ? c : m ? __builtin_ctzll(m) : 0); return 1; }
    case 0x32: {  // SetThreadActivity(w0 thread, w1 0 runnable / 1 paused): see "Pausing threads" above
        thr_t *self = me ? me : cur(); int act = (int)regs[1];
        if (act != 0 && act != 1) { regs[0] = R_BAD_ENUM; return 1; }
        g_lock();
        thr_t *t = h_get((uint32_t)regs[0], O_THREAD); int64_t r = 0;
        if (!t) r = R_BAD_HANDLE;
        else if (t == self) r = R_BUSY;
        else {
            // Hold a reference across any wait (act_wait or the pause loop below) so an exit and a CloseHandle meanwhile cannot free t.
            // Horizon's KThread::SetActivity serializes on m_activity_pause_lock, takes a thread that is Waiting or Runnable with no request of the same kind pending, and answers InvalidState
            // otherwise: a thread not yet started or already exited, a second pause, a resume of a thread that is not paused. The host used to answer success to all of them and, for a pause
            // before StartThread, set `paused` at once: the thread then ran guest code once started (thread_main waits only for `started`) while the requester believed it stopped (issue #1855)
            t->refs++;
            act_wait(t);
            if (!t->started || t->exited) r = R_BAD_STATE;
            else if (act == 1) {
                if (atomic_load(&t->pause_req)) r = R_BAD_STATE;
                else {
                    atomic_store(&t->pause_req, 1); hand_signal(t);   // a paused thread holds no handoff
                    int st = atomic_fetch_or(&t->svc_state, 2);
                    if (st & 1) t->paused = 1;
                    t->act_busy = 1;
                    uint64_t t0 = now_ns(); int warned = 0;
                    while (!t->paused && !t->exited) {
                        g_unlock(); pthread_kill(t->pt, SIGUSR2); g_lock();
                        if (t->paused || t->exited) break;
                        struct timespec dl; clock_gettime(CLOCK_REALTIME, &dl); dl.tv_nsec += 100000; if (dl.tv_nsec >= 1000000000) { dl.tv_sec++; dl.tv_nsec -= 1000000000; }
                        g_cond_wait(&t->pcv, &dl);
                        if (!warned && now_ns() - t0 > 1000000000ull) { warned = 1; LOG("[RED] thread %#x still not suspended after more than 1 second (stuck in host code?)", t->handle); }
                    }
                    t->act_busy = 0;
                    if (t->act_waiters) pthread_cond_broadcast(&t->pcv);
                }
            } else if (!atomic_load(&t->pause_req)) r = R_BAD_STATE;
            else { atomic_store(&t->pause_req, 0); atomic_fetch_and(&t->svc_state, ~2); t->paused = 0; pthread_cond_broadcast(&t->pcv); }
            thr_put(t);
        }
        g_unlock();
        { static _Atomic int n; if (atomic_fetch_add_explicit(&n, 1, memory_order_relaxed) < 4) LOG("SetThreadActivity %#x → %s (%s)", (uint32_t)regs[0], act ? "pause" : "resume", r ? "failed" : "ok"); }
        regs[0] = (uint64_t)r; return 1;
    }
    case 0x33: {  // GetThreadContext3(x0 out ThreadContext*, w1 thread): only for stopped threads
        thr_t *self = me ? me : cur();
        g_lock();
        thr_t *t = h_get((uint32_t)regs[1], O_THREAD); int64_t r = 0;
        if (!t) r = R_BAD_HANDLE;
        else if (t == self) r = R_BUSY;
        else {
            t->refs++;
            act_wait(t);
            // Horizon's KThread::GetThreadContext3 serializes on m_activity_pause_lock, requires SuspendType_Thread, and zeroes out without failing if the thread has since exited
            if (!atomic_load(&t->pause_req)) r = R_BAD_STATE;
            else if (t->exited) memset((hz_ctx_t *)regs[0], 0, sizeof(hz_ctx_t));
            else if (!t->paused) r = R_BAD_STATE;
            else ctx_fill(t, (hz_ctx_t *)regs[0]);
            thr_put(t);
        }
        g_unlock();
        regs[0] = (uint64_t)r; return 1;
    }
    case 0x25: { g_lock(); thr_t *t = h_get((uint32_t)regs[1], O_THREAD); regs[0] = t ? 0 : R_BAD_HANDLE; regs[1] = t ? t->id : 0; g_unlock(); return 1; }   // under G: see 0x0E

    case 0x1A: {  // ArbitrateLock(w0 owner handle, x1 address, w2 this thread's tag)
        thr_t *t = me ? me : cur(); uint64_t addr = regs[1]; uint32_t owner = (uint32_t)regs[0];
        struct lspin *ls = owner ? lock_spin_find(t, owner) : NULL;
        if (g_lock_spin_ns && ls && ls->epoch == atomic_load_explicit(&g_thr_epoch, memory_order_acquire) && (!g_lock_spin_ab || mtl_sw_on(g_lock_spin_ab))) {
            if (ls->skip) ls->skip--;
            else if (lock_spin(addr, owner | WAITERS_BIT)) {
                ls->lost = 0;
                atomic_store_explicit(&t->nlspin, atomic_load_explicit(&t->nlspin, memory_order_relaxed) + 1, memory_order_relaxed);
                regs[0] = 0; return 1;   // the word changed: success, as Horizon answers a tag that does not match
            } else {
                atomic_store_explicit(&t->nlspin_lost, atomic_load_explicit(&t->nlspin_lost, memory_order_relaxed) + 1, memory_order_relaxed);
                if (++ls->lost >= 2) { ls->lost = 0; ls->skip = 8; }
            }
        }
        g_lock();
        int64_t r = 0; int no_owner = 0;
        if (ld32(addr) == (owner | WAITERS_BIT)) {
            // Horizon (KConditionVariable::WaitForAddress) waits only behind the thread the owner handle names, looked up without the current-thread pseudo handle: a handle that names
            // no thread (0, a closed handle, another object's) answers InvalidHandle at once, with no wait; what the caller does next is its own code's choice. The host used to block
            // on the tag match alone, so a lock word whose owner handle named no thread held its caller until some thread released that address
            thr_t *o = owner == H_CUR_THREAD ? NULL : h_peek(owner, O_THREAD);
            if (!o) { r = R_BAD_HANDLE; no_owner = 1; }
            else { t->waddr = addr; t->wtag = (uint32_t)regs[2];
                lock_spin_note(t, o, owner);
                // Under DM_QOS_MAP the owner runs at least at this thread's class until the lock is handed over (the Horizon kernel lends the waiter's priority the same way): a user-interactive
                // waiter is never held up by a utility-class owner on a slow core
                pthread_override_t ov = g_qos_map && o->pt && !o->exited && t->qos > o->qos ? pthread_override_qos_class_start_np(o->pt, (qos_class_t)t->qos, 0) : NULL;
                r = block(t, 1, -1);
                if (ov) pthread_override_qos_class_end_np(ov); }
        }
        g_unlock();
        if (no_owner) lock_owner_red("ArbitrateLock", addr, owner | WAITERS_BIT, owner, "thread", t->handle, "called from", regs[30], "InvalidHandle");
        regs[0] = (uint64_t)r; return 1;
    }
    case 0x1B: g_lock(); lock_handoff(regs[0]); g_unlock(); regs[0] = 0; return 1;
    case 0x1C: {  // WaitProcessWideKeyAtomic(x0 lock address, x1 condition key, w2 tag, x3 timeout)
        thr_t *t = me ? me : cur(); uint64_t addr = regs[0], key = regs[1];
        g_lock();
        // The order matters: first set the condition key = 1, then release the mutex. The SDK's InternalConditionVariable::Signal first reads the condition key in user mode, and does not issue svc 0x1D if it is 0;
        // grabbing the mutex in user mode does not go through G either. It used to do lock_handoff first and set the key after: after the release and before the key was set, another thread could grab the lock in user mode, change the condition, read key 0 and not wake anyone,
        // and this thread would then link itself in and wait forever (under parallel load the resource table read-write lock main+0x320e5e0 deadlocked: reader count 0, lock free, writer condition key 1, writer still waiting).
        // Linking into the wait chain happens inside block, still holding G: svc 0x1D has to take G, so it cannot land before this
#ifdef DM_TEST_HOOKS
#define CV_TEST_HOOK() { extern void (*dm_test_cv_after_release)(void); if (dm_test_cv_after_release) dm_test_cv_after_release(); }   // Unit test: right after releasing the lock, before linking into the wait chain
#else
#define CV_TEST_HOOK()
#endif
#ifndef DM_TEST_CV_OLD_ORDER
        st32(key, 1);
        t->wkey = key; t->waddr = addr; t->wtag = (uint32_t)regs[2];
        lock_handoff(addr); CV_TEST_HOOK();
#else   // Negative control for the unit test t_condvar only: restores the pre-fix order "release the lock first, set the key after"
        lock_handoff(addr); CV_TEST_HOOK();
        st32(key, 1);
        t->wkey = key; t->waddr = addr; t->wtag = (uint32_t)regs[2];
#endif
        int64_t r = block(t, 2, poll_wait_begin(t, (int64_t)regs[3]));   // Timeout: the lock is not re-acquired (user mode takes it itself)
        g_unlock();
        uint64_t wsig = !regs[3] && r == R_TIMEOUT ? fnv_mix(fnv_mix(fnv_mix(0x1c, addr), key), regs[30]) : 0;
        poll_wait_end(t, (int64_t)regs[3], r, regs, wsig);
        regs[0] = (uint64_t)r; return 1;
    }
    case 0x1D: {  // SignalProcessWideKey(x0 condition key, w1 count, <=0 all)
        uint64_t key = regs[0]; int cnt = (int)regs[1], n = 0;
        uint32_t bad = 0, bad_thread = 0; uint64_t bad_addr = 0;   // the first waiter whose lock word named no thread, for the red line after G is let go
        g_lock();
        for (thr_t *w; (cnt <= 0 || n < cnt) && (w = pick(2, key)); n++) {   // In kernel order; once turned into a lock wait or woken it is no longer kind 2
            uint64_t a = w->waddr; uint32_t v = lock_acquire_for(w, a, w->wtag);
            if (v && !bad) { bad = v; bad_thread = w->handle; bad_addr = a; }
        }
        int left = 0; for (thr_t *w = *wait_head(2, key); w; w = w->wb_next) if (w->wkind == 2 && w->wkey == key) { left = 1; break; }
        if (!left) st32(key, 0);
        g_unlock();
        if (bad) lock_owner_red("SignalProcessWideKey", bad_addr, bad, bad & ~WAITERS_BIT, "waiter", bad_thread, "signalled from", regs[30], "InvalidState to the waiter");
        regs[0] = 0; return 1;
    }

    case 0x34: {  // WaitForAddress(x0 address, w1 type, x2 value, x3 timeout): 0 wait if less than, 1 decrement if less than then wait, 2 wait if equal, 3 wait if the 64-bit value is equal
        // (Horizon 18; SDK 19's nn::os::WaitForAddress(const long*, long) uses it, which before fell into the 32-bit less-than test)
        thr_t *t = me ? me : cur(); uint64_t addr = regs[0]; int type = (int)regs[1]; int32_t val = (int32_t)regs[2];
        g_lock();
        int64_t r; uint32_t v = ld32(addr);
        int ok = type == 3 ? ld64(addr) == regs[2] : type == 2 ? (int32_t)v == val : (int32_t)v < val;
        if (ok && type == 1) { while (!cas32(addr, &v, v - 1)) if (!((int32_t)v < val)) { ok = 0; break; } }
        if (!ok) r = R_BAD_STATE;
        else { t->waddr = addr; r = block(t, 3, poll_wait_begin(t, (int64_t)regs[3])); }
        g_unlock();
        if (ok) {
            uint64_t wsig = !regs[3] && r == R_TIMEOUT ? fnv_mix(fnv_mix(fnv_mix(fnv_mix(0x34, addr), (uint64_t)type), regs[2]), regs[30]) : 0;
            poll_wait_end(t, (int64_t)regs[3], r, regs, wsig);
        }
        regs[0] = (uint64_t)r; return 1;
    }
    case 0x35: {  // SignalToAddress(x0 address, w1 type, w2 value, w3 count): 0 wake, 1 increment if equal and wake, 2 if equal modify the value by waiter count and wake
        uint64_t addr = regs[0]; int type = (int)regs[1]; int32_t val = (int32_t)regs[2]; int cnt = (int)regs[3];
        g_lock();
        int nw = 0; for (thr_t *w = *wait_head(3, addr); w; w = w->wb_next) if (w->wkind == 3 && w->waddr == addr) nw++;
        int64_t r = 0;
        if (type != 0) {
            int32_t nv = val + 1;
            if (type == 2) {
                // Waking all (count <= 0) with waiters subtracts 2, not 1 (mesosphere KAddressArbiter::SignalAndModifyByWaitingCountIfEqual; Ryujinx and yuzu agree).
                // It used to subtract 1: Unity's (Engage) job fences decide from this value whether jobs are done, waiters were let through early, and the particle geometry job disagreed with the main thread's counts and wrote out of bounds (indices into texture objects, writes to a null pointer).
                if (cnt <= 0) nv = nw > 0 ? val - 2 : val + 1;
                else nv = nw == 0 ? val + 1 : nw <= cnt ? val - 1 : val;
            }
            uint32_t e = (uint32_t)val;
            if (!cas32(addr, &e, (uint32_t)nv)) r = R_BAD_STATE;
        }
        if (!r) { int n = 0;
            for (thr_t *w; (cnt <= 0 || n < cnt) && (w = pick(3, addr)); n++) wake(w, 0); }
        g_unlock();
        regs[0] = (uint64_t)r; return 1;
    }

    case 0x45: {  // CreateEvent(→w1 write end, w2 read end)
        event_t *e = calloc(1, sizeof *e); e->refs = 2;
        g_lock(); uint32_t hw = h_new(O_EVENT_W, e), hr = h_new(O_EVENT_R, e); g_unlock();
        regs[0] = 0; regs[1] = hw; regs[2] = hr; return 1;
    }
    case 0x11: case 0x12: case 0x17: {  // SignalEvent(write end) / ClearEvent(either end) / ResetSignal(read end, error if not signaled)
        g_lock();
        // SignalEvent accepts only the write end; ClearEvent accepts both ends; ResetSignal accepts only the read end
        uint32_t h = (uint32_t)regs[0];
        event_t *e = num == 0x11 ? h_peek(h, O_EVENT_W) : num == 0x17 ? h_peek(h, O_EVENT_R)
                   : (h_peek(h, O_EVENT_W) ? h_peek(h, O_EVENT_W) : h_peek(h, O_EVENT_R));
        int64_t r = 0;
        if (!e) { r = R_BAD_HANDLE; LOG("event SVC %#x invalid handle %#x", num, h); }
        else if (num == 0x11) { e->signaled = 1; wake_sync_waiters(e); }
        else if (num == 0x17 && !e->signaled) r = R_BAD_STATE;
        else e->signaled = 0;
        g_unlock();
        regs[0] = (uint64_t)r; return 1;
    }
    case 0x18: {  // WaitSynchronization(→w1 index; x1 handle array, w2 count, x3 timeout)
        thr_t *t = me ? me : cur(); int n = (int)regs[2]; int64_t ns = (int64_t)regs[3];
        if (n < 0 || n > MAX_SYNC_OBJECTS) { regs[0] = R_OUT_OF_RANGE; regs[1] = 0; return 1; }
        int64_t wait_ns = poll_wait_begin(t, ns);
        uint32_t hs[MAX_SYNC_OBJECTS]; sync_ref_t *objects = t->wobjs;
        if (n) memcpy(hs, (const void *)regs[1], n * sizeof *hs);
        g_lock();
        int held = 0, idx = -1; int64_t r = R_BAD_HANDLE;
        while (held < n && sync_open(hs[held], &objects[held])) held++;
        if (held == n) {
            for (int i = 0; i < n; i++) if (sync_signaled(objects[i])) { idx = i; break; }
            // Ready objects, then a zero-time poll, precede pending cancellation.
            if (idx >= 0) r = 0;
            else if (!ns) r = R_TIMEOUT;
            else if (t->cancel) { t->cancel = 0; r = R_CANCELLED; }
            else {
                t->wn = n; t->widx = -1;
                r = block(t, 4, wait_ns); idx = t->widx;
                t->wn = 0;
            }
        }
        for (int i = 0; i < held; i++) sync_close(objects[i]);
        g_unlock();
        uint64_t wsig = 0;
        if (!ns && r == R_TIMEOUT) {
            wsig = fnv_mix(fnv_mix(0x18, (uint64_t)n), regs[30]);
            for (int i = 0; i < n; i++) wsig = fnv_mix(wsig, hs[i]);
        }
        poll_wait_end(t, ns, r, regs, wsig);
        regs[0] = (uint64_t)r; regs[1] = idx >= 0 ? (uint64_t)idx : 0; return 1;
    }
    case 0x19: {  // CancelSynchronization(w0 thread)
        g_lock();
        thr_t *t = h_get((uint32_t)regs[0], O_THREAD);
        if (t) { if (t->wkind == 4) wake(t, R_CANCELLED); else t->cancel = 1; }
        g_unlock();
        regs[0] = t ? 0 : R_BAD_HANDLE; return 1;
    }
    case 0x16: {  // CloseHandle(w0): recycle the slot; synchronization waits retain their original objects
        g_lock();
        unsigned i = (uint32_t)regs[0] - 0x1000;
        if (i > 0 && i < MAX_H && (g_h[i].type == O_EVENT_R || g_h[i].type == O_EVENT_W)) {
            if (g_h[i].type == O_EVENT_W) se_unbind((uint32_t)regs[0]);
            event_t *e = g_h[i].obj; if (--e->refs == 0) free(e);
            g_h[i].type = O_FREE; g_h[i].obj = NULL;
        } else if (i > 0 && i < MAX_H && g_h[i].type == O_THREAD) {
            thr_t *t = g_h[i].obj;
            g_h[i].type = O_FREE; g_h[i].obj = NULL; thr_epoch_bump();
            t->closed = 1;
            if (!t->started) pthread_cond_broadcast(&t->cv);   // a thread that never started ends now (thread_main)
            if (t->exited && !t->refs) thr_free(t);
        } else if (i > 0 && i < MAX_H && g_h[i].type == O_READONLY_SHMEM) {
            g_h[i].type = O_FREE; g_h[i].obj = NULL;
        } else if (i > 0 && i < MAX_H && g_h[i].type == O_TRANSFER_MEMORY) {
            free(g_h[i].obj);
            g_h[i].type = O_FREE; g_h[i].obj = NULL;
        }
        g_unlock();
        regs[0] = 0; return 1;
    }
    }
    return 0;
}

uint32_t hle_new_readonly_shmem(const hle_readonly_shmem *memory) {
    g_lock(); uint32_t h = h_new(O_READONLY_SHMEM, (void *)memory); g_unlock();
    return h;
}
const hle_readonly_shmem *hle_get_readonly_shmem(uint32_t handle) {
    g_lock(); const hle_readonly_shmem *memory = h_peek(handle, O_READONLY_SHMEM); g_unlock();
    return memory;
}

uint32_t hle_new_transfer_memory(hle_transfer_memory memory) {
    hle_transfer_memory *object = malloc(sizeof *object);
    if (!object) return 0;
    *object = memory;
    g_lock(); uint32_t h = h_try_new(O_TRANSFER_MEMORY, object); g_unlock();
    if (!h) free(object);
    return h;
}

int hle_get_transfer_memory(uint32_t handle, hle_transfer_memory *memory) {
    g_lock();
    const hle_transfer_memory *object = h_peek(handle, O_TRANSFER_MEMORY);
    int found = object != NULL;
    if (found) *memory = *object;
    g_unlock();
    return found;
}

// ---------- SystemEvent of the service layer ----------
// Real device: the service hands the read end of a kernel event to the client, and the guest waits on it through SDK nn::os. Host: on a guest thread, call the SDK's own
// CreateSystemEvent(inter-process=true), and the SDK creates the kernel event through SVC 0x45; the write-end handle is recorded, after which any thread (including the host audio thread) can signal it.
// The binding table (g_se) sits with the handle table at the top: CloseHandle unbinds through it
void hle_bind_system_event(void *ev, int autoclear) {      // Must be called on a guest thread (it has to execute SDK code)
    pthread_mutex_lock(&g_se_lock); uint32_t wh = se_find(ev); pthread_mutex_unlock(&g_se_lock);
    if (wh) return;
    if (!pthread_getspecific(g_keythr)) die("hle_bind_system_event must be called on a guest thread");
    if (g_is_arm32) {
        void *c_p = guest_sym("_ZN2nn2os17CreateSystemEventEPNS0_15SystemEventTypeENS0_14EventClearModeEb");
        void *g_p = guest_sym("_ZN2nn2os30GetWritableHandleOfSystemEventEPKNS0_15SystemEventTypeE");
        if (!c_p || !g_p) die("CreateSystemEvent/GetWritableHandleOfSystemEvent missing (arm32)");
        uint32_t ev32 = (uint32_t)((uintptr_t)ev - (uintptr_t)g_guest32_base);
        uint32_t r = arm32_call((uint32_t)((uintptr_t)c_p - (uintptr_t)g_guest32_base), ev32, (uint32_t)autoclear, 1, 0);
        if (r) die("CreateSystemEvent failed %#x", r);
        wh = arm32_call((uint32_t)((uintptr_t)g_p - (uintptr_t)g_guest32_base), ev32, 0, 0, 0);
    } else {
        uint32_t (*create)(void *, int, int) = guest_sym("_ZN2nn2os17CreateSystemEventEPNS0_15SystemEventTypeENS0_14EventClearModeEb");
        uint32_t (*getw)(const void *) = guest_sym("_ZN2nn2os30GetWritableHandleOfSystemEventEPKNS0_15SystemEventTypeE");
        uint32_t r = create(ev, autoclear, 1);
        if (r) die("CreateSystemEvent failed %#x", r);
        wh = getw(ev);
    }
    pthread_mutex_lock(&g_se_lock);
    if (g_nse >= (int)(sizeof g_se / sizeof g_se[0])) die("SystemEvent binding table full");
    g_se[g_nse].ev = ev; g_se[g_nse].wh = wh; g_se[g_nse++].id = g_next_se_id++;
    pthread_mutex_unlock(&g_se_lock);
}
void hle_destroy_system_event(void *ev) {   // Must be called on a guest thread (it executes SDK nn::os::DestroySystemEvent, which closes/unbinds the handle)
    if (!ev) return;
    if (!pthread_getspecific(g_keythr)) die("hle_destroy_system_event must be called on a guest thread");
    void (*destroy)(void *) = guest_sym("_ZN2nn2os18DestroySystemEventEPNS0_15SystemEventTypeE");
    if (!destroy) die("nn::os::DestroySystemEvent missing");
    if (g_is_arm32) arm32_call((uint32_t)((uintptr_t)destroy - (uintptr_t)g_guest32_base), (uint32_t)((uintptr_t)ev - (uintptr_t)g_guest32_base), 0, 0, 0);
    else destroy(ev);
}
uint32_t hle_dup_readable_handle(uint32_t h) {   // A second read end of the same kernel event, as a service's handle copied to its client: each end closes on its own (refs); 0 if h is no read end
    g_lock();
    event_t *e = h_get(h, O_EVENT_R); uint32_t r = 0;
    if (e) { e->refs++; r = h_new(O_EVENT_R, e); }
    g_unlock();
    return r;
}
uint32_t hle_new_event(uint32_t *write_end) {   // A new kernel event, as svcCreateEvent makes it, for a host service to copy to its client: its read end; its write end in *write_end, or none when NULL
    event_t *e = calloc(1, sizeof *e); if (!e) die("event calloc");
    e->refs = write_end ? 2 : 1;
    g_lock(); uint32_t r = h_new(O_EVENT_R, e); if (write_end) *write_end = h_new(O_EVENT_W, e); g_unlock();
    return r;
}
int hle_signal_event_handle(uint32_t write_end) {   // Signal a host-made kernel event (hle_new_event) by its write end, from any thread; 0 once that end is closed
    g_lock();
    event_t *e = h_get(write_end, O_EVENT_W);
    if (e) { e->signaled = 1; wake_sync_waiters(e); }
    g_unlock();
    return e != NULL;
}
uint64_t hle_system_event_binding(void *ev) {
    uint64_t id = 0;
    pthread_mutex_lock(&g_se_lock);
    for (int i = 0; i < g_nse; i++) if (g_se[i].ev == ev) { id = g_se[i].id; break; }
    pthread_mutex_unlock(&g_se_lock);
    return id;
}
int hle_signal_system_event_binding(uint64_t binding) {
    // Match the lifetime and signal under G, just as CloseHandle removes it under
    // G: a stale producer cannot signal a new event that reuses either number.
    g_lock();
    uint32_t wh = 0;
    pthread_mutex_lock(&g_se_lock);
    for (int i = 0; i < g_nse; i++) if (g_se[i].id == binding) { wh = g_se[i].wh; break; }
    pthread_mutex_unlock(&g_se_lock);
    event_t *e = wh ? h_get(wh, O_EVENT_W) : NULL;
    if (e) { e->signaled = 1; wake_sync_waiters(e); }
    g_unlock();
    return e != NULL;
}
void hle_signal_system_event(void *ev) {   // An unbound one is bound on the spot as manual-clear (only on a guest thread: off one it is skipped)
    // Lookup and signal under one hold of G: CloseHandle (which unbinds) also runs under G, so the handle cannot be closed and its number reused in between
    for (int bound = 0; ; bound = 1) {
        g_lock();
        pthread_mutex_lock(&g_se_lock); uint32_t wh = se_find(ev); pthread_mutex_unlock(&g_se_lock);
        if (wh) {
            event_t *e = h_get(wh, O_EVENT_W);
            if (!e) die("SystemEvent write-end handle invalid %#x", wh);
            e->signaled = 1; wake_sync_waiters(e);
            g_unlock();
            return;
        }
        g_unlock();
        if (bound) die("SystemEvent %p still not found after binding", ev);
        // A host thread (audio, vsync) signalling an event the game has destroyed: binding needs SDK code, which only a guest thread can run, and the event is gone anyway
        // (MacNativeGames dab728a: skipped, not fatal)
        if (!pthread_getspecific(g_keythr)) { static _Atomic int once; if (!atomic_exchange(&once, 1)) LOG("[RED] SystemEvent %p signalled off a guest thread after the game destroyed it: skipped", ev); return; }
        hle_bind_system_event(ev, 0);   // guest code (SVCs take G): outside the lock
    }
}
// Signal only a bound one, from any thread; 0 when it is not bound (never bound, or the game destroyed it). For state changes the front end reports (hle_hid.c: a controller
// connected or removed), where binding on the spot is impossible off a guest thread and a destroyed event must not be bound again
int hle_signal_bound_system_event(void *ev) {
    g_lock();
    pthread_mutex_lock(&g_se_lock); uint32_t wh = se_find(ev); pthread_mutex_unlock(&g_se_lock);
    event_t *e = wh ? h_get(wh, O_EVENT_W) : NULL;
    if (e) { e->signaled = 1; wake_sync_waiters(e); }
    g_unlock();
    return e != NULL;
}
void hle_clear_system_event(void *ev) {   // Clear a bound service-layer SystemEvent (any thread), as the service does when its condition ends; an unbound one has nothing to clear
    g_lock();
    pthread_mutex_lock(&g_se_lock); uint32_t wh = se_find(ev); pthread_mutex_unlock(&g_se_lock);
    if (wh) {
        event_t *e = h_get(wh, O_EVENT_W);
        if (!e) die("SystemEvent write-end handle invalid %#x", wh);
        e->signaled = 0;
    }
    g_unlock();
}
