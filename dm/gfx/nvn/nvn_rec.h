// Deferred encoding (DM_NVN_ENC_THREAD=1; included by nvn_mtl.m only): the replay's Metal encoding runs on a worker thread while the submit thread goes on translating.
// About 40% of the submit thread's time was spent inside Metal itself: encoder creation, draw calls, state setters and argument table writes (Breath of the Wild: about 2.7 of 6.5 ms a frame).
// With this switch the replay talks to stand-ins for the main command buffer, its encoders and the argument tables it rewrites per draw. Each call becomes a fixed-size record (objects retained);
// records go to the encode thread in blocks, and the encode thread makes the same calls in the same order on the real objects. Commits of the main command buffer and of upload batches, and
// event signals, are records too, so the queue sees work in exactly the order it did before. The submit thread waits for the encode thread to finish (rec_drain) at the end of each submission
// and before anything that waits for the GPU or uses another queue, so nothing outside the submission can tell the difference.
// Everything else the replay creates (textures, views, pipelines, buffers, residency) stays on the submit thread: device calls, safe from any thread. Queue commits take the residency lock,
// since the submit thread may be adding to the set at the same time.
// A selector the stand-ins do not implement stops the host with its name (forwardingTargetForSelector), so a missing one cannot silently drop work.

// ---------- Copy queue: large uniform shadows (ubp_get) are filled by a worker thread ----------
// A shadow is the bytes of a uniform range as the GPU will read them at that point of the submission (nvn_mtl.m ubp_get): memory, or the previous shadow of the range, with the inline
// updates queued since laid over it. Breath of the Wild makes about 440 a frame, 14 MB of copies, a tenth of the submit thread's time. The submit thread queues the copies in order and
// goes on; one worker makes them in the same order (a shadow may start from the previous one). The GPU reads shadows only after its command buffer is committed, and every commit first
// waits for the copies queued before it (ubc_wait, from the encode thread when Metal encoding is deferred); a CPU read of a shadow waits for its own copies. DM_NVN_UB_COPY_THREAD=0
// copies on the submit thread as before
// Hand-off: the copy thread sleeps on g_ubc_head and a waiter on g_ubc_done (os_sync_wait_on_address: the kernel compares the word, so a change before the sleep is not lost),
// each woken only by the thread that advanced that word, after it did. A waker never clears the sleeper's flag; the sleeper does, once awake. A push whose wake call comes late
// can meet the flag the thread set for its next sleep, on a word that already includes that push: had the call taken the flag, the thread would sleep with it clear, the next
// push would not wake it and every later wait would hang (the waiting thread's commit never made, its fence never signalled). Waiters are counted for the same reason.
// No mutex: before, ubc_wait locked a mutex and signalled a condition on every spin while the thread slept, and the woken thread could not get that mutex back. Ocarina of
// Time on one build: the replay thread spent half its busy time there, the copy thread waited for the mutex 9 times as long as it copied, and translation took 170-330k
// instructions a draw against 32-48k
typedef struct { void *d; const void *s; size_t n; } ubc_op;
enum { UBC_N = 8192, UBC_SPIN = 4096 };   // UBC_SPIN: a waiter's spins before it sleeps (the copies it waits for are usually a few KB)
static ubc_op g_ubc[UBC_N];
static _Alignas(128) _Atomic uint64_t g_ubc_head;   // ops queued (monotonic; the copy thread sleeps on it)
static _Alignas(128) _Atomic uint64_t g_ubc_done;   // ops made (a waiter sleeps on it)
static _Alignas(128) _Atomic uint32_t g_ubc_sleeping, g_ubc_waiting;   // the copy thread is asleep or about to be (it clears this itself) / waiters asleep or about to be
static _Atomic uint64_t g_ubc_wakes;   // wake calls made, both ways (t_ubc_wait)
#ifndef UBC_T_SLEEPING   // t_ubc_wait: holds the copy thread on its way to sleep, so that a late wake call lands there
#define UBC_T_SLEEPING() ((void)0)
#endif
static int ubc_on(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_UB_COPY_THREAD"); v = !(e && !strcmp(e, "0")); } return v; }
// Wake the copy thread if it sleeps; only ubc_push, after its store to g_ubc_head (pushes between the wake and the thread clearing its flag make a call each, harmless)
static inline void ubc_kick(void) {
    if (atomic_load(&g_ubc_sleeping)) { atomic_fetch_add_explicit(&g_ubc_wakes, 1, memory_order_relaxed); os_sync_wake_by_address_any(&g_ubc_head, sizeof g_ubc_head, OS_SYNC_WAKE_BY_ADDRESS_NONE); }
}
static void *ubc_thread(void *arg) {
    (void)arg; pthread_setname_np("dm-ub-copy"); pthread_set_qos_class_self_np(QOS_CLASS_USER_INTERACTIVE, 0);
    for (uint64_t t = 0;;) {
        uint64_t h = atomic_load_explicit(&g_ubc_head, memory_order_acquire);
        for (int spin = 0; spin < 2000 && t == h; spin++) h = atomic_load_explicit(&g_ubc_head, memory_order_acquire);   // a submission queues copies in bursts: stay awake a moment
        while (t == h) {   // the flag first, then the word (both sequentially consistent, as the pusher's store and flag load): a push sees the flag or this sees the push
            atomic_store(&g_ubc_sleeping, 1);
            if ((h = atomic_load(&g_ubc_head)) != t) break;
            UBC_T_SLEEPING();
            os_sync_wait_on_address(&g_ubc_head, t, sizeof g_ubc_head, OS_SYNC_WAIT_ON_ADDRESS_NONE);   // returns at once if the word is no longer t; EINTR and spurious returns loop
            atomic_store(&g_ubc_sleeping, 0);   // awake: set again before the next sleep's look at the word
            h = atomic_load(&g_ubc_head);
        }
        atomic_store_explicit(&g_ubc_sleeping, 0, memory_order_relaxed);   // also when the look found a push
        for (; t < h; t++) { const ubc_op *o = &g_ubc[t % UBC_N]; memcpy(o->d, o->s, o->n); }
        atomic_store(&g_ubc_done, t);
        if (atomic_load(&g_ubc_waiting)) { atomic_fetch_add_explicit(&g_ubc_wakes, 1, memory_order_relaxed); os_sync_wake_by_address_all(&g_ubc_done, sizeof g_ubc_done, OS_SYNC_WAKE_BY_ADDRESS_NONE); }
    }
    return NULL;
}
// Wait until the first seq ops are made (the replay thread, or the encode thread at a commit): spin a moment, then sleep on g_ubc_done
static void ubc_wait(uint64_t seq) {
    if (atomic_load_explicit(&g_ubc_done, memory_order_acquire) >= seq) return;
    uint64_t w0 = ws_t0();
    for (int spin = 0;; spin++) {   // the copies are queued, so the copy thread is awake or woken by their push
        if (spin < UBC_SPIN) { __builtin_arm_yield(); if (atomic_load_explicit(&g_ubc_done, memory_order_acquire) >= seq) break; continue; }
        atomic_fetch_add(&g_ubc_waiting, 1);   // counted first, then the word (as the copy thread's store and count load): it sees this waiter or this sees its store
        uint64_t d = atomic_load(&g_ubc_done);
        if (d < seq) os_sync_wait_on_address(&g_ubc_done, d, sizeof g_ubc_done, OS_SYNC_WAIT_ON_ADDRESS_NONE);
        atomic_fetch_sub(&g_ubc_waiting, 1);
        if (atomic_load_explicit(&g_ubc_done, memory_order_acquire) >= seq) break;
    }
    if (ws_on()) ws_put(WS_UBC, w0, 1);
}
static inline uint64_t ubc_head(void) { return atomic_load_explicit(&g_ubc_head, memory_order_relaxed); }
// Queue a copy (submit thread only); returns the count of ops that must be made for it to be done
static uint64_t ubc_push(void *d, const void *s, size_t n) {
    static int started;
    if (!started) { pthread_t th; if (pthread_create(&th, NULL, ubc_thread, NULL)) MDIE("cannot start the uniform copy thread"); pthread_detach(th); started = 1; }
    uint64_t h = atomic_load_explicit(&g_ubc_head, memory_order_relaxed);
    if (h - atomic_load_explicit(&g_ubc_done, memory_order_acquire) >= UBC_N) ubc_wait(h - UBC_N + 1);
    g_ubc[h % UBC_N] = (ubc_op){d, s, n};
    atomic_store(&g_ubc_head, h + 1);
    ubc_kick();
    return h + 1;
}

enum {
    RO_CB_NEW, RO_CB_BEGIN, RO_CB_END, RO_COMMIT, RO_COMMIT_REAL, RO_Q2_COMMIT, RO_Q2_WAIT, RO_SIGNAL, RO_CB_BLOCK, RO_Q_BLOCK,
    RO_RE_BEGIN, RO_CE_BEGIN, RO_END,
    RO_BAR_QUEUE, RO_BAR_AFTER_STAGES, RO_BAR_ENCODER,
    RO_R_TABLE, RO_R_PSO, RO_R_DSS, RO_R_VIEWPORT, RO_R_SCISSOR, RO_R_CULL, RO_R_WINDING, RO_R_FILL, RO_R_BIAS, RO_R_CLIP, RO_R_DBND, RO_R_SREF, RO_R_BLEND, RO_R_VIS, RO_R_AMP, RO_R_CMAP,
    RO_R_DRAW, RO_R_DRAW_INST, RO_R_DRAW_IND, RO_R_DRAW_IDX, RO_R_DRAW_IDX_IND, RO_R_MESH, RO_R_MESH_IND, RO_R_STORE_C, RO_R_STORE_D, RO_R_STORE_S,
    RO_C_TABLE, RO_C_PSO, RO_C_DISPATCH, RO_C_DISPATCH_IND, RO_C_COPY_BB, RO_C_COPY_BT, RO_C_COPY_BT_OPT, RO_C_COPY_TB, RO_C_COPY_TB_OPT, RO_C_COPY_TT, RO_C_FILL, RO_C_GEN_MIPS, RO_C_TGMEM,
    RO_T_ADDR, RO_T_ADDR_STRIDE, RO_T_ADDR_STRIDE_N, RO_T_TEX, RO_T_SAMP, RO_T_RESOURCE,
    RO_C_AS_BUILD, RO_C_AS_REFIT, RO_C_AS_COPY, RO_C_AS_SIZE,
    RO_LABEL, RO_R_TS, RO_C_TS,   // diagnostics: DM_NVN_ENC_LABEL, DM_NVN_GPUPROF
    RO_NOTE,   // a[0] an _Atomic uint64_t, a[1] a value: the encode thread has made every call before this one (rec_note_wait)
};
// Variable-length 64-bit word record stream (1 header word + nargs payload words per record):
// hot records (RO_T_ADDR = 32 B, RO_R_PSO/RO_R_DSS = 16 B, RO_R_DRAW = 32 B, RO_END = 8 B) shrink 4x-16x vs fixed 128 B slots,
// keeping each 64 KiB block L1/L2-resident and cutting replay -> dm-encode memory traffic by ~5x.
// Header word layout: bits 0..15 = op, bits 16..31 = nobj (first nobj payload words are CF-retained objects), bits 32..63 = nargs.
enum { REC_BLK_WORDS = 8192 };
typedef struct rec_blk { struct rec_blk *next; uint32_t n; uint64_t w[REC_BLK_WORDS]; } rec_blk;
_Static_assert(sizeof(MTLViewport) == 48, "MTLViewport fits in 6 uint64_t words");
_Static_assert(sizeof(MTLScissorRect) == 32, "MTLScissorRect fits in 4 uint64_t words");

// On by default on iOS and macOS: Breath of the Wild on an iPhone 17 Pro Max (handheld, the Great Plateau) took about 8 ms of submit thread per frame without it and 3.3–4.5 ms with it;
// Need for Speed: Hot Pursuit Remastered on the Mac dropped from 18.1 to 16.7 ms, and Donkey Kong Bananza's heavy checkpoint save on M1 Max went from 49.85 to 56.75 fps
static int g_rec = -1;
static inline int rec_on(void) {
    if (__builtin_expect(g_rec >= 0, 1)) return g_rec;
    const char *e = getenv("DM_NVN_ENC_THREAD");
    g_rec = !e || atoi(e) > 0;
    if (g_rec) MLOG("Metal encoding runs on its own thread (DM_NVN_ENC_THREAD=0 turns it off)");
    return g_rec;
}
static pthread_mutex_t g_rb_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_rb_work = PTHREAD_COND_INITIALIZER, g_rb_idle = PTHREAD_COND_INITIALIZER;
static rec_blk *g_rb_cur, *g_rb_head, *g_rb_tail, *g_rb_free;   // the submit thread's open block; blocks waiting for the encode thread; empty blocks
static int g_rb_busy, g_rb_started, g_rb_sleeping;              // the encode thread is working through a block; the thread exists; it waits for work

static inline uint64_t rec_obj(__unsafe_unretained id o) { return o ? (uint64_t)(uintptr_t)CFBridgingRetain(o) : 0; }
#define rec_id(v) ((__bridge id)(void *)(uintptr_t)(v))
static inline uint64_t rec_f(float f) { uint32_t u; memcpy(&u, &f, 4); return u; }
static inline float rec_fv(uint64_t v) { uint32_t u = (uint32_t)v; float f; memcpy(&f, &u, 4); return f; }

static pthread_mutex_t g_note_mu = PTHREAD_MUTEX_INITIALIZER; static pthread_cond_t g_note_cv = PTHREAD_COND_INITIALIZER;
// Wait until the encode thread has passed a RO_NOTE of at least v on p (only the encode thread's progress through what is queued, never the GPU)
static void rec_note_wait(_Atomic uint64_t *p, uint64_t v) {
    if (atomic_load(p) >= v) return;
    pthread_mutex_lock(&g_note_mu); while (atomic_load(p) < v) pthread_cond_wait(&g_note_cv, &g_note_mu); pthread_mutex_unlock(&g_note_mu);
}

// ---------- The encode thread ----------
static id g_rx_cb, g_rx_enc;   // the encode thread's real command buffer and open encoder
// ---------- Submissions committed together ----------
// A submission's commit is held while the GPU still runs a main command buffer committed earlier: its command buffer is ended and kept, the next submissions' go into command buffers
// of their own, and the held ones reach the queue in one commit call, in order. A game that splits its frame at every event signal makes many small submissions (Ocarina of Time 22
// to 30 a frame, each cut again at its waits, signals and fences by the queue scheduler), and they all reach the queue within a few milliseconds, behind the frame's first one.
// Command buffers queued behind running work are the condition for the kernel's stall (docs/reference/frame-rate.md, "The GPU idles with the next command buffer already
// committed"): on the iPhone 17, with the GPU at a low clock, the second command buffer of a frame started 22 to 37 ms after the first had ended in three frames of four, the GPU then
// read 55 to 75 % busy and its governor never raised the clock again (5 to 12 fps where the same scene holds 30). The held ones are committed when the GPU runs out of work (read at the end
// of an encoder, and every 50 us while nothing is recorded, for half a millisecond at most), when the submit thread drains the encode thread, and before anything else goes to the queue (an
// upload batch, a snapshot copy, a queue operation, a signal of its own): each command buffer keeps its place among those exactly as when it was committed on its own. A first version
// put the next submissions into the held command buffer itself; an upload batch recorded inside a submission then went to the queue after the draws of that submission recorded
// before it, which sampled the textures before their upload (pink and dark flashes on the iPhone, and a GPU error and recovery). Each held submission's feedback gets its own part of
// the commit's GPU time, from the stamp its successor's first encoder writes (ts_sub_begin) where there is one, so a counter report that falls back to its command buffer's times
// (rep_ticks) reads what it read on its own. DM_NVN_SUB_MERGE=0 commits every submission on its own again (ab: alternates with the DM_AB phases, for measurement)
// Whether the GPU still has work is read from an event the encode thread signals after each of its commits (g_rx_ev: the GPU has run out of its work once that reads g_rx_seq):
// the GPU writes it as it gets there, about 0.04 ms after the work's end on an M6, where the commit feedback runs 0.08-1.2 ms after it, and nothing woke the encode thread for it
// (it looked at the end of its next encoder or after a 150 us wait), so each held batch sat that long in front of an idle GPU. An upload batch or a snapshot copy counts as
// work too. DM_NVN_SUB_IDLE_FB=1 reads the commit feedback's count instead, as the first version did (ab: alternates with the DM_AB phases, for measurement)
enum { RX_PEND_MAX = 48 };
enum { REC_CMT_NOW = 0, REC_CMT_END = 1, REC_CMT_SEG = 2 };   // RO_COMMIT a[5]: commit now (mdi_wait / copy cut / busy=0), submission end (DM_NVN_SUB_MERGE), or segment cut (held while rx_inflight >= cut_busy_limit)
static id g_rx_held_cb[RX_PEND_MAX]; static DmCommitFB *g_rx_fb[RX_PEND_MAX]; static id g_rx_stamp_heap[RX_PEND_MAX]; static int g_rx_stamp[RX_PEND_MAX], g_rx_npend;   // the held submissions, oldest first; stamp: the heap slot of the boundary after it (-1: none)
static int g_rx_after, g_rx_want_stamp;   // the last record was a held submission-end commit (or its signal or note); the next boundary stamp is the last held CB's end
static uint64_t g_rx_ubc;   // the newest uniform shadow the held submissions read (ubc_wait at the commit)
static struct { uint64_t v; _Atomic uint64_t *p; } g_rx_post[2 * RX_PEND_MAX + 4]; static id g_rx_post_ev[2 * RX_PEND_MAX + 4]; static int g_rx_npost;   // the signals (an event) and notes that followed held commits: made after the real one, in order
static _Atomic int g_rx_fly, g_rx_held, g_rx_drain, g_rx_busy_hold;   // main command buffers committed and not reported back (DM_NVN_SUB_IDLE_FB); commits are held (rec_drain waits for them); rec_drain callers waiting; tests: synthetic in-flight commits
static id<MTLSharedEvent> g_rx_ev; static _Atomic uint64_t g_rx_seq, g_rx_need_fence, g_rx_queued;   // signalled with ++g_rx_seq after every commit on g_q4 (rx_mark_locked); highest fence a blocking waiter needs committed (rec_wake_for_fence); RO_COMMIT buffers queued on the encode thread and not yet committed to g_q4
static uint64_t g_rx_merged, g_rx_cbs; static int g_rx_last_nb;   // submissions / segments held and committed with a later one; commit calls of main command buffers; command buffers in the last one
static int sw_mode(const char *name, int dflt); static inline int sw_on(int m);
static int rx_merge_on(void) {
    static int v = -1;
    if (v < 0) { const char *e = getenv("DM_NVN_SUB_MERGE"); v = e && !strncmp(e, "ab", 2) ? sw_mode("DM_NVN_SUB_MERGE", 0) : !(e && !strcmp(e, "0"));
        if (!v) MLOG("DM_NVN_SUB_MERGE=0: every submission is committed on its own"); }
    return sw_on(v);
}
static void rx_mark_locked(void) {   // after a commit on g_q4, under g_res_commit_mu
    id<MTLSharedEvent> ev = g_rx_ev;
    if (!ev) {
        ev = [g_dev newSharedEvent];
        if (!ev) MDIE("failed to create the Metal 4 queue progress event");
        g_rx_ev = ev;
    }
    uint64_t s = atomic_load_explicit(&g_rx_seq, memory_order_relaxed) + 1;
    atomic_store_explicit(&g_rx_seq, s, memory_order_release);
    [g_q4 signalEvent:ev value:s];
}
static uint64_t rx_inflight(void) {   // commits on g_q4 not yet completed by the GPU (plus any test hold)
    static int fbm = -1; if (fbm < 0) fbm = sw_mode("DM_NVN_SUB_IDLE_FB", 0);
    uint64_t hold = (uint64_t)atomic_load_explicit(&g_rx_busy_hold, memory_order_relaxed);
    if (fbm && sw_on(fbm)) {
        int fly = rec_on() ? atomic_load_explicit(&g_rx_fly, memory_order_relaxed) : atomic_load_explicit(&g_seg_inflight, memory_order_relaxed);
        return hold + (fly > 0 ? (uint64_t)fly : 0);
    }
    uint64_t seq = atomic_load_explicit(&g_rx_seq, memory_order_acquire);
    if (!seq) return hold;   // rx_mark_locked publishes the event with the first sequence number
    uint64_t done = g_rx_ev.signaledValue;
    return hold + (seq > done ? seq - done : 0);
}
static inline uint64_t rx_hold_limit(void) { int lim = cut_busy_limit(); return lim > 0 ? (uint64_t)lim : 1; }
static inline int rx_need_flush(void) {
    return atomic_load_explicit(&g_rx_drain, memory_order_acquire)
        || atomic_load_explicit(&g_rx_need_fence, memory_order_seq_cst) > atomic_load_explicit(&g_sub_cmt, memory_order_seq_cst);
}
// Main command buffers queued for the encode thread or still running on g_q4 (used by submit-thread pass splitting so it does not split again before the encode thread commits the first split)
static int rx_work_pending(void) { return atomic_load_explicit(&g_rx_queued, memory_order_acquire) > 0 || rx_inflight() > 0; }
static double rx_stamp_s(id heap, int slot) {   // a boundary stamp in seconds on the Mach clock, as a commit feedback's GPU times are; 0 when it was not written
    if (!heap || slot < 0) return 0;
    NSData *d = [(id<MTL4CounterHeap>)heap resolveCounterRange:NSMakeRange((NSUInteger)slot, 1)]; const MTL4TimestampHeapEntry *en = d.bytes;
    if (!en || d.length < sizeof *en || !en->timestamp) return 0;
    MTLTimestamp cpu = 0, gpu = 0; [g_dev sampleTimestamps:&cpu gpuTimestamp:&gpu];
    static double scale; if (!scale) { uint64_t hz = [g_dev queryTimestampFrequency]; scale = hz ? 1e9 / (double)hz : 1; }
    double ago = (double)gpu - (double)en->timestamp * scale;
    return cpu && ago >= 0 && ago < 2e9 ? ((double)cpu - ago) / 1e9 : 0;
}
// One commit call: the held command buffers, then (cur) the encode thread's own, ended by the caller, with its feedback own (nil: none). The held ones' feedback comes first
static void rx_commit(int cur, DmCommitFB *own, uint64_t ubc) {
    int n = g_rx_npend, nb = n + (cur != 0), cnt = nb; if (!nb) return;
    id<MTL4CommandBuffer> buffers[RX_PEND_MAX + 1];
    NSMutableArray *fbs = [NSMutableArray arrayWithCapacity:(NSUInteger)cnt], *heaps = [NSMutableArray arrayWithCapacity:(NSUInteger)(n ? n : 1)]; NSMutableData *st = [NSMutableData dataWithLength:(NSUInteger)(n ? n : 1) * sizeof(int)]; int *sl = st.mutableBytes;
    for (int i = 0; i < n; i++) { buffers[i] = g_rx_held_cb[i]; [fbs addObject:g_rx_fb[i]]; [heaps addObject:g_rx_stamp_heap[i] ?: (id)NSNull.null]; sl[i] = g_rx_stamp[i]; g_rx_held_cb[i] = nil; g_rx_fb[i] = nil; g_rx_stamp_heap[i] = nil; }
    if (cur) { buffers[n] = g_rx_cb; [fbs addObject:own ?: (id)NSNull.null]; }
    if (g_rx_ubc > ubc) ubc = g_rx_ubc;
    g_rx_ubc = 0; g_rx_npend = 0; g_rx_want_stamp = 0; atomic_store(&g_rx_held, 0);
    ubc_wait(ubc);   // the uniform shadows these command buffers read
    MTL4CommitOptions *o = [MTL4CommitOptions new];
    atomic_fetch_add(&g_rx_fly, 1);
    [o addFeedbackHandler:^(id<MTL4CommitFeedback> f) {
        atomic_fetch_sub(&g_rx_fly, 1);
        if (cnt == 1) { if (fbs[0] != NSNull.null) for (void (^b)(id<MTL4CommitFeedback>) in ((DmCommitFB *)fbs[0])->blocks) b(f); return; }
        double t[RX_PEND_MAX + 2]; const int *ss = st.bytes; t[0] = f.GPUStartTime; t[cnt] = f.GPUEndTime;
        for (int i = 1; i < cnt; i++) { double at = i - 1 < n && heaps[(NSUInteger)(i - 1)] != NSNull.null ? rx_stamp_s(heaps[(NSUInteger)(i - 1)], ss[i - 1]) : 0; t[i] = at > 0 && at >= t[0] && at <= t[cnt] ? at : -1; }
        for (int i = cnt - 1; i >= 1; i--) if (t[i] < 0 || t[i] > t[i + 1]) t[i] = t[i + 1];   // no stamp (an encoder with no work writes none): the submission ends where the next known boundary is
        for (int i = 0; i < cnt; i++) { if (fbs[(NSUInteger)i] == NSNull.null) continue; DmPartFB *part = [DmPartFB new]; part->t0 = t[i]; part->t1 = t[i + 1]; part->err = f.error;
            for (void (^b)(id<MTL4CommitFeedback>) in ((DmCommitFB *)fbs[(NSUInteger)i])->blocks) b((id<MTL4CommitFeedback>)part); }
    }];
    os_unfair_lock_lock(&g_res_commit_mu);
    uint64_t at = commit_now(); for (id fb in fbs) if (fb != NSNull.null) gpu_tag_commit(fb, at);
    uint64_t elapsed = q4_commit_elapsed(buffers, (NSUInteger)nb, o);
    rx_mark_locked();
    os_unfair_lock_unlock(&g_res_commit_mu);
    atomic_fetch_sub_explicit(&g_rx_queued, (uint64_t)nb, memory_order_release);   // after rx_mark_locked() so rx_work_pending() sees no 0 gap between queued and in-flight
    if (cur) g_rx_cb = nil;
    g_rx_cbs++; g_rx_merged += (uint64_t)n; g_rx_last_nb = nb;
    for (int i = 0; i < g_rx_npost; i++) {   // what followed the held commits
        if (g_rx_post_ev[i]) { [g_q4 signalEvent:g_rx_post_ev[i] value:g_rx_post[i].v]; g_rx_post_ev[i] = nil; }
        else { _Atomic uint64_t *np = g_rx_post[i].p; pthread_mutex_lock(&g_note_mu); if (g_rx_post[i].v > atomic_load(np)) atomic_store(np, g_rx_post[i].v); pthread_cond_broadcast(&g_note_cv); pthread_mutex_unlock(&g_note_mu); }
    }
    g_rx_npost = 0;
    q4_commit_slow(elapsed, "encode thread (main command buffers)");
    if (g_rx_cbs % 20000 == 0) MLOG("held submissions: %llu commits of main command buffers so far, %llu submissions committed with a later one (DM_NVN_SUB_MERGE)", (unsigned long long)g_rx_cbs, (unsigned long long)g_rx_merged);
}
static void rx_flush(void) { if (g_rx_npend) rx_commit(0, nil, 0); }   // the held command buffers go to the queue now
// Encode-thread-only IMP dispatch cache for the hottest Metal 4 selectors (keyed by concrete class so validation wrappers work unchanged).
static Class g_rx_at_cls, g_rx_re_cls;
static void (*g_rx_at_addr_fn)(__unsafe_unretained id, SEL, uint64_t, NSUInteger);
static void (*g_rx_at_stride_fn)(__unsafe_unretained id, SEL, uint64_t, NSUInteger, NSUInteger);
static void (*g_rx_re_pso_fn)(__unsafe_unretained id, SEL, __unsafe_unretained id);
static void (*g_rx_re_dss_fn)(__unsafe_unretained id, SEL, __unsafe_unretained id);
static void (*g_rx_re_draw_idx_fn)(__unsafe_unretained id, SEL, MTLPrimitiveType, NSUInteger, MTLIndexType, uint64_t, NSUInteger, NSUInteger, NSInteger, NSUInteger);
static void (*g_rx_re_draw_inst_fn)(__unsafe_unretained id, SEL, MTLPrimitiveType, NSUInteger, NSUInteger, NSUInteger, NSUInteger);
static void (*g_rx_re_draw_fn)(__unsafe_unretained id, SEL, MTLPrimitiveType, NSUInteger, NSUInteger);
static __attribute__((noinline, cold)) void rx_at_imp_init(__unsafe_unretained id tbl) {
    Class cls = object_getClass(tbl);
    g_rx_at_addr_fn = (void (*)(__unsafe_unretained id, SEL, uint64_t, NSUInteger))[tbl methodForSelector:@selector(setAddress:atIndex:)];
    g_rx_at_stride_fn = (void (*)(__unsafe_unretained id, SEL, uint64_t, NSUInteger, NSUInteger))[tbl methodForSelector:@selector(setAddress:attributeStride:atIndex:)];
    g_rx_at_cls = cls;
}
static __attribute__((noinline, cold)) void rx_re_imp_init(__unsafe_unretained id enc) {
    Class cls = object_getClass(enc);
    g_rx_re_pso_fn = (void (*)(__unsafe_unretained id, SEL, __unsafe_unretained id))[enc methodForSelector:@selector(setRenderPipelineState:)];
    g_rx_re_dss_fn = (void (*)(__unsafe_unretained id, SEL, __unsafe_unretained id))[enc methodForSelector:@selector(setDepthStencilState:)];
    g_rx_re_draw_idx_fn = (void (*)(__unsafe_unretained id, SEL, MTLPrimitiveType, NSUInteger, MTLIndexType, uint64_t, NSUInteger, NSUInteger, NSInteger, NSUInteger))[enc methodForSelector:@selector(drawIndexedPrimitives:indexCount:indexType:indexBuffer:indexBufferLength:instanceCount:baseVertex:baseInstance:)];
    g_rx_re_draw_inst_fn = (void (*)(__unsafe_unretained id, SEL, MTLPrimitiveType, NSUInteger, NSUInteger, NSUInteger, NSUInteger))[enc methodForSelector:@selector(drawPrimitives:vertexStart:vertexCount:instanceCount:baseInstance:)];
    g_rx_re_draw_fn = (void (*)(__unsafe_unretained id, SEL, MTLPrimitiveType, NSUInteger, NSUInteger))[enc methodForSelector:@selector(drawPrimitives:vertexStart:vertexCount:)];
    g_rx_re_cls = cls;
}
static void rec_exec(uint32_t op, uint32_t nobj, const uint64_t *a) {
    __unsafe_unretained id e = g_rx_enc;
    int after = g_rx_after; if (op != RO_SIGNAL && op != RO_NOTE) g_rx_after = 0;
    switch (op) {
    case RO_CB_NEW: g_rx_cb = [g_dev newCommandBuffer]; break;
    case RO_CB_BEGIN: [(id<MTL4CommandBuffer>)g_rx_cb beginCommandBufferWithAllocator:rec_id(a[0])]; break;
    case RO_CB_END: cb_end(g_rx_cb, nil); break;   // names the residency sets (nvn_mtl.m res_name)
    case RO_CB_BLOCK: ((void (^)(id<MTL4CommandBuffer>))rec_id(a[0]))(g_rx_cb); break;
    case RO_COMMIT: {   // a main command buffer (ended): a[0] its feedback, a[1] its uniform shadows, a[2] REC_CMT_NOW / REC_CMT_END / REC_CMT_SEG
        DmCommitFB *fb = rec_id(a[0]);
        int mode = (int)a[2], lim = cut_busy_limit();
        uint64_t cap = lim > 0 ? (uint64_t)lim : 1;
        int can_hold = (mode == REC_CMT_END && rx_inflight() >= cap) || (mode == REC_CMT_SEG && lim > 0 && rx_inflight() >= (uint64_t)lim);
        if (can_hold && fb && g_rx_npend < RX_PEND_MAX && !atomic_load(&g_rx_drain) && rx_merge_on()) {   // held: the GPU has work up to the in-flight limit
            g_rx_held_cb[g_rx_npend] = g_rx_cb; g_rx_fb[g_rx_npend] = fb; g_rx_stamp[g_rx_npend] = -1; g_rx_stamp_heap[g_rx_npend] = nil; g_rx_npend++; if (a[1] > g_rx_ubc) g_rx_ubc = a[1];
            g_rx_cb = nil; g_rx_after = mode == REC_CMT_END; g_rx_want_stamp = 1; atomic_store(&g_rx_held, 1);
            break; }
        rx_commit(1, fb, a[1]);
        break; }
    case RO_COMMIT_REAL: {   // a whole command buffer, after everything recorded before it; a[2] is the commit site
        rx_flush();
        id<MTL4CommandBuffer> buffers[] = {rec_id(a[1])}; MTL4CommitOptions *o = rec_id(a[0]);
        os_unfair_lock_lock(&g_res_commit_mu);   // apart from the residency set's commit, as the present snapshot's queue commit (nvn_mtl.m res_commit)
        uint64_t elapsed = q4_commit_elapsed(buffers, 1, o);
        rx_mark_locked(); os_unfair_lock_unlock(&g_res_commit_mu);
        q4_commit_slow(elapsed, (const char *)(uintptr_t)a[2]);
        break; }
    case RO_Q2_WAIT: {   // cross-queue wait on g_q4 (a[0]==0) or g_q4b (a[0]==1) for g_evq[a[1]] >= a[2]
        rx_flush();
        id<MTL4CommandQueue> tq = a[0] ? g_q4b : g_q4;
        os_unfair_lock_lock(&g_res_commit_mu);
        [tq waitForEvent:g_evq[a[1]] value:a[2]];
        os_unfair_lock_unlock(&g_res_commit_mu);
        break; }
    case RO_Q2_COMMIT: {   // DM_NVN_MTLQ2 Q1 command buffer: a[0] fb, a[1] fence, a[2] ubc, a[3] mq (1), a[4] wait_v (on 1-mq), a[5] lost_test
        DmCommitFB *fb = rec_id(a[0]);
        uint64_t fence = a[1], ubc = a[2], wait_v = a[4];
        int mq = (int)a[3], lost_test = (int)a[5];
        if (wait_v) rx_flush();   // flush held Q0 command buffers (and their deferred signals) before Q1 waits on Q0
        id<MTL4CommandQueue> tq = mq ? g_q4b : g_q4;
        ubc_wait(ubc);
        id<MTL4CommandBuffer> buffers[] = {g_rx_cb};
        MTL4CommitOptions *co = commit_opts(fb);
        os_unfair_lock_lock(&g_res_commit_mu);
        if (wait_v) [tq waitForEvent:g_evq[1 - mq] value:wait_v];
        if (fb) gpu_tag_commit(fb, commit_now());
        if (co) [tq commit:buffers count:1 options:co]; else [tq commit:buffers count:1];
        if (mq == 0) rx_mark_locked();
        if (!lost_test) [tq signalEvent:g_evq[mq] value:fence];
        os_unfair_lock_unlock(&g_res_commit_mu);
        atomic_fetch_sub_explicit(&g_rx_queued, 1, memory_order_release);
        g_rx_cb = nil;
        break; }
    case RO_SIGNAL:
        if (after && g_rx_npend && g_rx_npost < (int)(sizeof g_rx_post / sizeof *g_rx_post)) { g_rx_post_ev[g_rx_npost] = rec_id(a[0]); g_rx_post[g_rx_npost].v = a[1]; g_rx_post[g_rx_npost++].p = NULL; g_rx_after = 1; break; }   // its command buffer is not committed yet
        rx_flush(); [g_q4 signalEvent:rec_id(a[0]) value:a[1]]; break;
    case RO_Q_BLOCK: rx_flush(); ((void (^)(void))rec_id(a[0]))(); break;
    case RO_RE_BEGIN:
        g_rx_enc = [(id<MTL4CommandBuffer>)g_rx_cb renderCommandEncoderWithDescriptor:rec_id(a[0])];
        if (__builtin_expect(g_rx_enc && object_getClass(g_rx_enc) != g_rx_re_cls, 0)) rx_re_imp_init(g_rx_enc);
        break;
    case RO_CE_BEGIN: g_rx_enc = [(id<MTL4CommandBuffer>)g_rx_cb computeCommandEncoder]; break;
    case RO_END: [(id<MTL4CommandEncoder>)e endEncoding]; g_rx_enc = nil; g_rx_want_stamp = 0;
        if (g_rx_npend && (atomic_load(&g_rx_drain) || rx_inflight() < rx_hold_limit())) rx_flush();   // the GPU has room (or rec_drain waits): the held ones go to it
        break;
    case RO_BAR_QUEUE: [(id<MTL4CommandEncoder>)e barrierAfterQueueStages:a[0] beforeStages:a[1] visibilityOptions:a[2]]; break;
    case RO_BAR_AFTER_STAGES: [(id<MTL4CommandEncoder>)e barrierAfterStages:a[0] beforeQueueStages:a[1] visibilityOptions:a[2]]; break;
    case RO_BAR_ENCODER: [(id<MTL4CommandEncoder>)e barrierAfterEncoderStages:a[0] beforeEncoderStages:a[1] visibilityOptions:a[2]]; break;
    case RO_R_TABLE: [(id<MTL4RenderCommandEncoder>)e setArgumentTable:rec_id(a[0]) atStages:a[1]]; break;
    case RO_R_PSO: if (__builtin_expect(e != nil, 1)) g_rx_re_pso_fn(e, @selector(setRenderPipelineState:), rec_id(a[0])); break;
    case RO_R_DSS: if (__builtin_expect(e != nil, 1)) g_rx_re_dss_fn(e, @selector(setDepthStencilState:), rec_id(a[0])); break;
    case RO_R_VIEWPORT: { MTLViewport v; memcpy(&v, a, sizeof v); [(id<MTL4RenderCommandEncoder>)e setViewport:v]; break; }
    case RO_R_SCISSOR: { MTLScissorRect s; memcpy(&s, a, sizeof s); [(id<MTL4RenderCommandEncoder>)e setScissorRect:s]; break; }
    case RO_R_CULL: [(id<MTL4RenderCommandEncoder>)e setCullMode:a[0]]; break;
    case RO_R_WINDING: [(id<MTL4RenderCommandEncoder>)e setFrontFacingWinding:a[0]]; break;
    case RO_R_FILL: [(id<MTL4RenderCommandEncoder>)e setTriangleFillMode:a[0]]; break;
    case RO_R_BIAS: [(id<MTL4RenderCommandEncoder>)e setDepthBias:rec_fv(a[0]) slopeScale:rec_fv(a[1]) clamp:rec_fv(a[2])]; break;
    case RO_R_CLIP: [(id<MTL4RenderCommandEncoder>)e setDepthClipMode:a[0]]; break;
    case RO_R_DBND: [(id<MTL4RenderCommandEncoder>)e setDepthTestMinBound:rec_fv(a[0]) maxBound:rec_fv(a[1])]; break;
    case RO_R_SREF: [(id<MTL4RenderCommandEncoder>)e setStencilFrontReferenceValue:(uint32_t)a[0] backReferenceValue:(uint32_t)a[1]]; break;   // front, back
    case RO_R_BLEND: [(id<MTL4RenderCommandEncoder>)e setBlendColorRed:rec_fv(a[0]) green:rec_fv(a[1]) blue:rec_fv(a[2]) alpha:rec_fv(a[3])]; break;
    case RO_R_VIS: [(id<MTL4RenderCommandEncoder>)e setVisibilityResultMode:a[0] offset:a[1]]; break;
    case RO_R_AMP: { MTLVertexAmplificationViewMapping m = {(uint32_t)a[1], (uint32_t)a[2]}; [(id<MTL4RenderCommandEncoder>)e setVertexAmplificationCount:a[0] viewMappings:a[0] ? &m : NULL]; break; }   // count 0 or 1 (slice-merged passes)
    case RO_R_CMAP: [(id<MTL4RenderCommandEncoder>)e setColorAttachmentMap:(__bridge MTLLogicalToPhysicalColorAttachmentMap *)(void *)(uintptr_t)a[0]]; break;   // one of nvn_mtl.m's g_fsp_map, kept for the process (face-split draws)
    case RO_R_DRAW: if (__builtin_expect(e != nil, 1)) g_rx_re_draw_fn(e, @selector(drawPrimitives:vertexStart:vertexCount:), a[0], a[1], a[2]); break;
    case RO_R_DRAW_INST: if (__builtin_expect(e != nil, 1)) g_rx_re_draw_inst_fn(e, @selector(drawPrimitives:vertexStart:vertexCount:instanceCount:baseInstance:), a[0], a[1], a[2], a[3], a[4]); break;
    case RO_R_DRAW_IND: [(id<MTL4RenderCommandEncoder>)e drawPrimitives:a[0] indirectBuffer:a[1]]; break;
    case RO_R_DRAW_IDX: if (__builtin_expect(e != nil, 1)) g_rx_re_draw_idx_fn(e, @selector(drawIndexedPrimitives:indexCount:indexType:indexBuffer:indexBufferLength:instanceCount:baseVertex:baseInstance:), a[0], a[1], a[2], a[3], a[4], a[5], (NSInteger)a[6], a[7]); break;
    case RO_R_DRAW_IDX_IND: [(id<MTL4RenderCommandEncoder>)e drawIndexedPrimitives:a[0] indexType:a[1] indexBuffer:a[2] indexBufferLength:a[3] indirectBuffer:a[4]]; break;
    case RO_R_MESH: [(id<MTL4RenderCommandEncoder>)e drawMeshThreadgroups:MTLSizeMake(a[0], a[3] ? a[3] : 1, a[4] ? a[4] : 1) threadsPerObjectThreadgroup:MTLSizeMake(a[2] ? a[2] : 1, 1, 1) threadsPerMeshThreadgroup:MTLSizeMake(a[1], 1, 1)]; break;
    case RO_R_MESH_IND: [(id<MTL4RenderCommandEncoder>)e drawMeshThreadgroupsWithIndirectBuffer:a[0] threadsPerObjectThreadgroup:MTLSizeMake(a[2] ? a[2] : 1, 1, 1) threadsPerMeshThreadgroup:MTLSizeMake(a[1], 1, 1)]; break;   // PR #1312's indirect task / mesh draws: the encode thread (iOS) aborted on the selector
    case RO_R_STORE_C: [(id<MTL4RenderCommandEncoder>)e setColorStoreAction:a[0] atIndex:a[1]]; break;
    case RO_R_STORE_D: [(id<MTL4RenderCommandEncoder>)e setDepthStoreAction:a[0]]; break;
    case RO_R_STORE_S: [(id<MTL4RenderCommandEncoder>)e setStencilStoreAction:a[0]]; break;
    case RO_C_TABLE: [(id<MTL4ComputeCommandEncoder>)e setArgumentTable:rec_id(a[0])]; break;
    case RO_C_PSO: [(id<MTL4ComputeCommandEncoder>)e setComputePipelineState:rec_id(a[0])]; break;
    case RO_C_DISPATCH: [(id<MTL4ComputeCommandEncoder>)e dispatchThreadgroups:MTLSizeMake(a[0], a[1], a[2]) threadsPerThreadgroup:MTLSizeMake(a[3], a[4], a[5])]; break;
    case RO_C_DISPATCH_IND: [(id<MTL4ComputeCommandEncoder>)e dispatchThreadgroupsWithIndirectBuffer:a[0] threadsPerThreadgroup:MTLSizeMake(a[1], a[2], a[3])]; break;
    case RO_C_COPY_BB: [(id<MTL4ComputeCommandEncoder>)e copyFromBuffer:rec_id(a[0]) sourceOffset:a[2] toBuffer:rec_id(a[1]) destinationOffset:a[3] size:a[4]]; break;
    case RO_C_COPY_BT: [(id<MTL4ComputeCommandEncoder>)e copyFromBuffer:rec_id(a[0]) sourceOffset:a[2] sourceBytesPerRow:a[3] sourceBytesPerImage:a[4] sourceSize:MTLSizeMake(a[5], a[6], a[7])
                           toTexture:rec_id(a[1]) destinationSlice:a[8] destinationLevel:a[9] destinationOrigin:MTLOriginMake(a[10], a[11], a[12])]; break;
    case RO_C_COPY_BT_OPT: [(id<MTL4ComputeCommandEncoder>)e copyFromBuffer:rec_id(a[0]) sourceOffset:a[2] sourceBytesPerRow:a[3] sourceBytesPerImage:a[4] sourceSize:MTLSizeMake(a[5], a[6], a[7])
                           toTexture:rec_id(a[1]) destinationSlice:a[8] destinationLevel:a[9] destinationOrigin:MTLOriginMake(a[10], a[11], a[12]) options:(MTLBlitOption)a[13]]; break;
    case RO_C_COPY_TB: [(id<MTL4ComputeCommandEncoder>)e copyFromTexture:rec_id(a[0]) sourceSlice:a[2] sourceLevel:a[3] sourceOrigin:MTLOriginMake(a[4], a[5], a[6]) sourceSize:MTLSizeMake(a[7], a[8], a[9])
                           toBuffer:rec_id(a[1]) destinationOffset:a[10] destinationBytesPerRow:a[11] destinationBytesPerImage:a[12]]; break;
    case RO_C_COPY_TB_OPT: [(id<MTL4ComputeCommandEncoder>)e copyFromTexture:rec_id(a[0]) sourceSlice:a[2] sourceLevel:a[3] sourceOrigin:MTLOriginMake(a[4], a[5], a[6]) sourceSize:MTLSizeMake(a[7], a[8], a[9])
                           toBuffer:rec_id(a[1]) destinationOffset:a[10] destinationBytesPerRow:a[11] destinationBytesPerImage:a[12] options:(MTLBlitOption)a[13]]; break;
    case RO_C_COPY_TT: [(id<MTL4ComputeCommandEncoder>)e copyFromTexture:rec_id(a[0]) sourceSlice:a[2] sourceLevel:a[3] sourceOrigin:MTLOriginMake(a[4], a[5], a[6]) sourceSize:MTLSizeMake(a[7], a[8], a[9])
                           toTexture:rec_id(a[1]) destinationSlice:a[10] destinationLevel:a[11] destinationOrigin:MTLOriginMake(a[12], a[13], a[14])]; break;
    case RO_C_FILL: [(id<MTL4ComputeCommandEncoder>)e fillBuffer:rec_id(a[0]) range:NSMakeRange(a[1], a[2]) value:(uint8_t)a[3]]; break;
    case RO_C_GEN_MIPS: [(id<MTL4ComputeCommandEncoder>)e generateMipmapsForTexture:rec_id(a[0])]; break;
    case RO_C_TGMEM: [(id<MTL4ComputeCommandEncoder>)e setThreadgroupMemoryLength:a[0] atIndex:a[1]]; break;
    case RO_C_AS_BUILD: [(id<MTL4ComputeCommandEncoder>)e buildAccelerationStructure:rec_id(a[0]) descriptor:rec_id(a[1]) scratchBuffer:(MTL4BufferRange){a[2],a[3]}]; break;
    case RO_C_AS_REFIT: [(id<MTL4ComputeCommandEncoder>)e refitAccelerationStructure:rec_id(a[0]) descriptor:rec_id(a[1]) destination:rec_id(a[2]) scratchBuffer:(MTL4BufferRange){a[3],a[4]}]; break;
    case RO_C_AS_COPY: if(a[2])[(id<MTL4ComputeCommandEncoder>)e copyAndCompactAccelerationStructure:rec_id(a[0]) toAccelerationStructure:rec_id(a[1])];else[(id<MTL4ComputeCommandEncoder>)e copyAccelerationStructure:rec_id(a[0]) toAccelerationStructure:rec_id(a[1])]; break;
    case RO_C_AS_SIZE: [(id<MTL4ComputeCommandEncoder>)e writeCompactedAccelerationStructureSize:rec_id(a[0]) toBuffer:(MTL4BufferRange){a[1],a[2]}]; break;
    case RO_T_ADDR: {
        __unsafe_unretained id tbl = rec_id(a[0]);
        if (__builtin_expect(tbl != nil, 1)) {
            if (__builtin_expect(object_getClass(tbl) != g_rx_at_cls, 0)) rx_at_imp_init(tbl);
            g_rx_at_addr_fn(tbl, @selector(setAddress:atIndex:), a[1], a[2]);
        }
        break; }
    case RO_T_ADDR_STRIDE: {
        __unsafe_unretained id tbl = rec_id(a[0]);
        if (__builtin_expect(tbl != nil, 1)) {
            if (__builtin_expect(object_getClass(tbl) != g_rx_at_cls, 0)) rx_at_imp_init(tbl);
            g_rx_at_stride_fn(tbl, @selector(setAddress:attributeStride:atIndex:), a[1], a[2], a[3]);
        }
        break; }
    case RO_T_ADDR_STRIDE_N: {
        __unsafe_unretained id tbl = rec_id(a[0]);
        if (__builtin_expect(tbl != nil, 1)) {
            if (__builtin_expect(object_getClass(tbl) != g_rx_at_cls, 0)) rx_at_imp_init(tbl);
            uint32_t cnt = (uint32_t)a[1];
            for (uint32_t j = 0; j < cnt; j++) {
                uint64_t ss = a[3u + 2u * j];
                g_rx_at_stride_fn(tbl, @selector(setAddress:attributeStride:atIndex:), a[2u + 2u * j], (uint32_t)ss, (NSUInteger)(ss >> 32));
            }
        }
        break; }
    case RO_T_TEX: [(id<MTL4ArgumentTable>)rec_id(a[0]) setTexture:(MTLResourceID){a[1]} atIndex:a[2]]; break;
    case RO_T_SAMP: [(id<MTL4ArgumentTable>)rec_id(a[0]) setSamplerState:(MTLResourceID){a[1]} atIndex:a[2]]; break;
    case RO_T_RESOURCE: [(id<MTL4ArgumentTable>)rec_id(a[0]) setResource:(MTLResourceID){a[1]} atBufferIndex:a[2]]; break;
    case RO_LABEL: [(id<MTL4CommandEncoder>)e setLabel:rec_id(a[0])]; break;
    case RO_R_TS: [(id<MTL4RenderCommandEncoder>)e writeTimestampWithGranularity:a[1] afterStage:a[2] intoHeap:rec_id(a[0]) atIndex:a[3]];
        if (g_rx_want_stamp && g_rx_npend && rec_id(a[0]) == (id)g_ts_heap) { g_rx_stamp_heap[g_rx_npend - 1] = rec_id(a[0]); g_rx_stamp[g_rx_npend - 1] = (int)a[3]; g_rx_want_stamp = 0; }   // the submission's begin stamp: where the deferred one before it ends
        break;
    case RO_C_TS: [(id<MTL4ComputeCommandEncoder>)e writeTimestampWithGranularity:a[1] intoHeap:rec_id(a[0]) atIndex:a[2]];
        if (g_rx_want_stamp && g_rx_npend && rec_id(a[0]) == (id)g_ts_heap) { g_rx_stamp_heap[g_rx_npend - 1] = rec_id(a[0]); g_rx_stamp[g_rx_npend - 1] = (int)a[2]; g_rx_want_stamp = 0; }
        break;
    case RO_NOTE: { _Atomic uint64_t *p = (_Atomic uint64_t *)(uintptr_t)a[0];
        if (g_rx_npend) {
            if (g_rx_npost > 0 && !g_rx_post_ev[g_rx_npost - 1] && g_rx_post[g_rx_npost - 1].p == p) {
                if (a[1] > g_rx_post[g_rx_npost - 1].v) g_rx_post[g_rx_npost - 1].v = a[1];
                break;
            }
            if (g_rx_npost < (int)(sizeof g_rx_post / sizeof *g_rx_post)) {
                g_rx_post_ev[g_rx_npost] = nil; g_rx_post[g_rx_npost].v = a[1]; g_rx_post[g_rx_npost++].p = p;
                break;
            }
            rx_flush();
        }
        pthread_mutex_lock(&g_note_mu); if (a[1] > atomic_load(p)) atomic_store(p, a[1]); pthread_cond_broadcast(&g_note_cv); pthread_mutex_unlock(&g_note_mu); break; }
    default: MDIE("deferred encoding: unknown record %u", op);
    }
    if (__builtin_expect(nobj != 0, 0)) {
        for (uint32_t i = 0; i < nobj; i++) if (a[i]) CFRelease((CFTypeRef)(uintptr_t)a[i]);
    }
}
#include "nvn_rt.h"   // nvn_rt_join / nvn_rt_tick (hle_nvn.c): the encode thread declares the frame's deadline
static void *rec_thread(void *arg) {
    (void)arg; pthread_setname_np("dm-encode");
    pthread_set_qos_class_self_np(QOS_CLASS_USER_INTERACTIVE, 0);
    void *rt = nvn_rt_join("encode thread");   // it makes the frame's Metal calls: it declares the frame's deadline too (hle_nvn.c rt_tick)
    for (;;) {
        pthread_mutex_lock(&g_rb_mu);
        while (!g_rb_head) {
            if (g_rx_npend) {   // held commits and nothing more to encode: a short wait for the next submission while the GPU still has work (looked at every 50 us), then they go
                for (int k = 0; k < 9 && !g_rb_head && !rx_need_flush() && rx_inflight() >= rx_hold_limit(); k++) { struct timespec ts = {0, 50000}; g_rb_sleeping = 1; pthread_cond_timedwait_relative_np(&g_rb_work, &g_rb_mu, &ts); g_rb_sleeping = 0; }
                if (g_rb_head) break;
                g_rb_busy = 1; pthread_mutex_unlock(&g_rb_mu);
                @autoreleasepool { rx_flush(); }
                pthread_mutex_lock(&g_rb_mu); g_rb_busy = 0; if (!g_rb_head) pthread_cond_broadcast(&g_rb_idle);
                continue;
            }
            g_rb_sleeping = 1; pthread_cond_wait(&g_rb_work, &g_rb_mu); g_rb_sleeping = 0;
        }
        rec_blk *b = g_rb_head; g_rb_head = b->next; if (!g_rb_head) g_rb_tail = NULL; g_rb_busy = 1;
        pthread_mutex_unlock(&g_rb_mu);
        nvn_rt_tick(rt);
        @autoreleasepool {
            const uint64_t *p = b->w, *end = b->w + b->n;
            while (p < end) {
                uint64_t hdr = *p++;
                uint32_t op = (uint32_t)(hdr & 0xffffu), nobj = (uint32_t)((hdr >> 16) & 0xffffu), nargs = (uint32_t)(hdr >> 32);
                rec_exec(op, nobj, p);
                p += nargs;
            }
        }
        pthread_mutex_lock(&g_rb_mu);
        b->n = 0; b->next = g_rb_free; g_rb_free = b; g_rb_busy = 0;
        if (!g_rb_head) pthread_cond_broadcast(&g_rb_idle);
        pthread_mutex_unlock(&g_rb_mu);
    }
    return NULL;
}

// ---------- The submit thread's side ----------
static void rec_publish(void) {
    if (!g_rb_cur || !g_rb_cur->n) return;
    pthread_mutex_lock(&g_rb_mu);
    g_rb_cur->next = NULL; if (g_rb_tail) g_rb_tail->next = g_rb_cur; else g_rb_head = g_rb_cur; g_rb_tail = g_rb_cur; g_rb_cur = NULL;
    if (g_rb_sleeping) pthread_cond_signal(&g_rb_work);
    pthread_mutex_unlock(&g_rb_mu);
}
static __attribute__((noinline, cold)) uint64_t *rec_put_slow(uint32_t op, uint32_t nobj, uint32_t nargs) {
    uint32_t need = 1u + nargs;
    if (g_rb_cur && g_rb_cur->n + need > REC_BLK_WORDS) rec_publish();
    if (!g_rb_cur) {
        pthread_mutex_lock(&g_rb_mu);
        if (!g_rb_started) { pthread_t th; pthread_attr_t at; pthread_attr_init(&at); pthread_attr_setstacksize(&at, 1 << 20);
            if (pthread_create(&th, &at, rec_thread, NULL)) MDIE("deferred encoding: cannot start the encode thread"); pthread_attr_destroy(&at); g_rb_started = 1; }
        g_rb_cur = g_rb_free; if (g_rb_cur) g_rb_free = g_rb_cur->next;
        pthread_mutex_unlock(&g_rb_mu);
        if (!g_rb_cur) { g_rb_cur = malloc(sizeof *g_rb_cur); if (!g_rb_cur) MDIE("deferred encoding: out of memory"); }
        g_rb_cur->n = 0;
    }
    uint64_t *p = &g_rb_cur->w[g_rb_cur->n];
    g_rb_cur->n += need;
    *p = (uint64_t)op | ((uint64_t)nobj << 16) | ((uint64_t)nargs << 32);
    return p + 1;
}
static inline __attribute__((always_inline)) uint64_t *rec_putn(uint32_t op, uint32_t nobj, uint32_t nargs) {
    rec_blk *b = g_rb_cur;
    uint32_t need = 1u + nargs;
    if (__builtin_expect(b && b->n + need <= REC_BLK_WORDS, 1)) {
        uint64_t *p = &b->w[b->n];
        b->n += need;
        *p = (uint64_t)op | ((uint64_t)nobj << 16) | ((uint64_t)nargs << 32);
        return p + 1;
    }
    return rec_put_slow(op, nobj, nargs);
}
// Hand over what is recorded and wait until the encode thread has made every call
static void rec_drain(void) {
    if (!g_rb_started) return;
    rec_publish();
    uint64_t w0 = ws_t0(); int blocked = 0;
    pthread_mutex_lock(&g_rb_mu);
    atomic_fetch_add(&g_rx_drain, 1); if (g_rb_sleeping) pthread_cond_signal(&g_rb_work);   // held commits go now (DM_NVN_SUB_MERGE)
    while (g_rb_head || g_rb_busy || atomic_load(&g_rx_held)) { blocked = 1; struct timespec ts = {0, 2000000}; pthread_cond_timedwait_relative_np(&g_rb_idle, &g_rb_mu, &ts); if (g_rb_sleeping) pthread_cond_signal(&g_rb_work); }
    atomic_fetch_sub(&g_rx_drain, 1);
    pthread_mutex_unlock(&g_rb_mu);
    if (ws_on()) ws_put(WS_DRAIN, w0, blocked);
}
// A thread is about to block waiting for fence: if the encode thread has not committed it yet (for example, DM_NVN_SUB_MERGE held the frame's final submission behind a segment cut),
// wake it so the held command buffer and its fence signal go to the queue immediately instead of sitting in the 50 us idle loop
static void rec_wake_for_fence(uint64_t fence) {
    if (!rec_on() || !g_rb_started || atomic_load_explicit(&g_sub_cmt, memory_order_acquire) >= fence) return;
    uint64_t cur = atomic_load_explicit(&g_rx_need_fence, memory_order_relaxed);
    while (cur < fence && !atomic_compare_exchange_weak_explicit(&g_rx_need_fence, &cur, fence, memory_order_seq_cst, memory_order_relaxed)) {}
    if (atomic_load_explicit(&g_rx_held, memory_order_seq_cst)) {
        pthread_mutex_lock(&g_rb_mu);
        if (g_rb_sleeping) pthread_cond_signal(&g_rb_work);
        pthread_mutex_unlock(&g_rb_mu);
    }
}
// A block of records from another thread than the submit thread (the present snapshot's copy): it goes in one piece behind every block published so far. Everything the game
// submitted before it presents is published by then (a submission publishes its records before it returns), so the block runs after the frame's work, and the presenting thread
// does not wait for the encode thread
static rec_blk *rec_own_begin(void) {
    pthread_mutex_lock(&g_rb_mu); rec_blk *b = g_rb_free; if (b) g_rb_free = b->next; pthread_mutex_unlock(&g_rb_mu);
    if (!b) { b = malloc(sizeof *b); if (!b) MDIE("deferred encoding: out of memory"); }
    b->n = 0; return b;
}
static uint64_t *rec_own_putn(rec_blk *b, uint32_t op, uint32_t nobj, uint32_t nargs) {
    uint32_t need = 1u + nargs;
    if (b->n + need > REC_BLK_WORDS) MDIE("deferred encoding: an own block is full");
    uint64_t *p = &b->w[b->n]; b->n += need;
    *p = (uint64_t)op | ((uint64_t)nobj << 16) | ((uint64_t)nargs << 32);
    return p + 1;
}
static void rec_own_push(rec_blk *b) {
    pthread_mutex_lock(&g_rb_mu);
    b->next = NULL; if (g_rb_tail) g_rb_tail->next = b; else g_rb_head = b; g_rb_tail = b;
    if (g_rb_sleeping) pthread_cond_signal(&g_rb_work);
    pthread_mutex_unlock(&g_rb_mu);
}
static __attribute__((noreturn)) void rec_missing(id o, SEL s) { MDIE("deferred encoding: %s has no stand-in for -%s (DM_NVN_ENC_THREAD=0 runs without it)", object_getClassName(o), sel_getName(s)); }

// Argument tables: every stand-in is made once and kept for good (rec_table), so the real table is passed without a retain
@interface DmRecTable : NSObject { @public id real; } @end
static inline __attribute__((always_inline)) void rec_table_op(uint32_t op, __unsafe_unretained id t, uint64_t v, NSUInteger i) { uint64_t *a = rec_putn(op, 0, 3); a[0] = (uint64_t)(uintptr_t)(__bridge void *)((DmRecTable *)t)->real; a[1] = v; a[2] = i; }
static inline __attribute__((always_inline)) void rec_table_addr_stride(__unsafe_unretained id t, uint64_t gpu, NSUInteger stride, NSUInteger i) { uint64_t *a = rec_putn(RO_T_ADDR_STRIDE, 0, 4); a[0] = (uint64_t)(uintptr_t)(__bridge void *)((DmRecTable *)t)->real; a[1] = gpu; a[2] = stride; a[3] = i; }
static inline void rec_table_addr_stride_n(__unsafe_unretained id t, const uint64_t *gpus, const uint64_t *ss, uint32_t n) {
    uint64_t real = (uint64_t)(uintptr_t)(__bridge void *)((DmRecTable *)t)->real;
    for (uint32_t off = 0; off < n; ) {
        uint32_t chunk = n - off;
        if (chunk > 16u) chunk = 16u;   // covers all 16 NVN vertex streams in one record (2 + 2*16 = 34 words)
        uint64_t *q = rec_putn(RO_T_ADDR_STRIDE_N, 0, 2u + 2u * chunk);
        q[0] = real; q[1] = chunk;
        for (uint32_t j = 0; j < chunk; j++) { q[2u + 2u * j] = gpus[off + j]; q[3u + 2u * j] = ss[off + j]; }
        off += chunk;
    }
}
@implementation DmRecTable
- (void)setAddress:(uint64_t)gpu atIndex:(NSUInteger)i { rec_table_op(RO_T_ADDR, self, gpu, i); }
- (void)setAddress:(uint64_t)gpu attributeStride:(NSUInteger)stride atIndex:(NSUInteger)i { rec_table_addr_stride(self, gpu, stride, i); }
- (void)setTexture:(MTLResourceID)t atIndex:(NSUInteger)i { rec_table_op(RO_T_TEX, self, t._impl, i); }
- (void)setSamplerState:(MTLResourceID)t atIndex:(NSUInteger)i { rec_table_op(RO_T_SAMP, self, t._impl, i); }
- (void)setResource:(MTLResourceID)t atBufferIndex:(NSUInteger)i { rec_table_op(RO_T_RESOURCE,self,t._impl,i); }
- (id)forwardingTargetForSelector:(SEL)s { rec_missing(self, s); }
@end
static inline id rec_table_real(__unsafe_unretained id t) { return [t isKindOfClass:[DmRecTable class]] ? ((DmRecTable *)t)->real : t; }

@interface DmRecEnc : NSObject @end
@implementation DmRecEnc
- (BOOL)conformsToProtocol:(Protocol *)p { return p == @protocol(MTL4CommandEncoder) || p == @protocol(MTL4RenderCommandEncoder) || p == @protocol(MTL4ComputeCommandEncoder) || [super conformsToProtocol:p]; }
- (id)forwardingTargetForSelector:(SEL)s { rec_missing(self, s); }
- (void)endEncoding { rec_putn(RO_END, 0, 0); }
- (void)barrierAfterQueueStages:(MTLStages)a beforeStages:(MTLStages)b visibilityOptions:(MTL4VisibilityOptions)v { uint64_t *q = rec_putn(RO_BAR_QUEUE, 0, 3); q[0] = a; q[1] = b; q[2] = v; }
- (void)barrierAfterStages:(MTLStages)a beforeQueueStages:(MTLStages)b visibilityOptions:(MTL4VisibilityOptions)v { uint64_t *q = rec_putn(RO_BAR_AFTER_STAGES, 0, 3); q[0] = a; q[1] = b; q[2] = v; }
- (void)barrierAfterEncoderStages:(MTLStages)a beforeEncoderStages:(MTLStages)b visibilityOptions:(MTL4VisibilityOptions)v { uint64_t *q = rec_putn(RO_BAR_ENCODER, 0, 3); q[0] = a; q[1] = b; q[2] = v; }
// Render
- (void)setArgumentTable:(id)t atStages:(MTLRenderStages)s { id x = rec_table_real(t); int keep = x != t; uint64_t *q = rec_putn(RO_R_TABLE, !keep, 2); q[0] = keep ? (uint64_t)(uintptr_t)(__bridge void *)x : rec_obj(x); q[1] = s; }
- (void)setRenderPipelineState:(id)p { rec_putn(RO_R_PSO, 1, 1)[0] = rec_obj(p); }
- (void)setDepthStencilState:(id)s { rec_putn(RO_R_DSS, 1, 1)[0] = rec_obj(s); }
- (void)setViewport:(MTLViewport)v { memcpy(rec_putn(RO_R_VIEWPORT, 0, 6), &v, sizeof v); }
- (void)setScissorRect:(MTLScissorRect)s { memcpy(rec_putn(RO_R_SCISSOR, 0, 4), &s, sizeof s); }
- (void)setCullMode:(MTLCullMode)m { rec_putn(RO_R_CULL, 0, 1)[0] = m; }
- (void)setFrontFacingWinding:(MTLWinding)w { rec_putn(RO_R_WINDING, 0, 1)[0] = w; }
- (void)setTriangleFillMode:(MTLTriangleFillMode)m { rec_putn(RO_R_FILL, 0, 1)[0] = m; }
- (void)setDepthBias:(float)u slopeScale:(float)s clamp:(float)c { uint64_t *q = rec_putn(RO_R_BIAS, 0, 3); q[0] = rec_f(u); q[1] = rec_f(s); q[2] = rec_f(c); }
- (void)setDepthClipMode:(MTLDepthClipMode)m { rec_putn(RO_R_CLIP, 0, 1)[0] = m; }
- (void)setDepthTestMinBound:(float)lo maxBound:(float)hi { uint64_t *q = rec_putn(RO_R_DBND, 0, 2); q[0] = rec_f(lo); q[1] = rec_f(hi); }
- (void)setStencilReferenceValue:(uint32_t)v { uint64_t *q = rec_putn(RO_R_SREF, 0, 2); q[0] = q[1] = v; }
- (void)setStencilFrontReferenceValue:(uint32_t)f backReferenceValue:(uint32_t)b { uint64_t *q = rec_putn(RO_R_SREF, 0, 2); q[0] = f; q[1] = b; }
- (void)setBlendColorRed:(float)r_ green:(float)g blue:(float)b alpha:(float)a { uint64_t *q = rec_putn(RO_R_BLEND, 0, 4); q[0] = rec_f(r_); q[1] = rec_f(g); q[2] = rec_f(b); q[3] = rec_f(a); }
- (void)setVisibilityResultMode:(MTLVisibilityResultMode)m offset:(NSUInteger)o { uint64_t *q = rec_putn(RO_R_VIS, 0, 2); q[0] = m; q[1] = o; }
- (void)setVertexAmplificationCount:(NSUInteger)n viewMappings:(const MTLVertexAmplificationViewMapping *)m { uint64_t *q = rec_putn(RO_R_AMP, 0, 3); q[0] = n; q[1] = n && m ? m[0].viewportArrayIndexOffset : 0; q[2] = n && m ? m[0].renderTargetArrayIndexOffset : 0; }
- (void)setColorAttachmentMap:(MTLLogicalToPhysicalColorAttachmentMap *)m { rec_putn(RO_R_CMAP, 0, 1)[0] = (uint64_t)(uintptr_t)(__bridge void *)m; }
- (void)drawPrimitives:(MTLPrimitiveType)p vertexStart:(NSUInteger)v vertexCount:(NSUInteger)n { uint64_t *q = rec_putn(RO_R_DRAW, 0, 3); q[0] = p; q[1] = v; q[2] = n; }
- (void)drawPrimitives:(MTLPrimitiveType)p vertexStart:(NSUInteger)v vertexCount:(NSUInteger)n instanceCount:(NSUInteger)i baseInstance:(NSUInteger)b {
    uint64_t *q = rec_putn(RO_R_DRAW_INST, 0, 5); q[0] = p; q[1] = v; q[2] = n; q[3] = i; q[4] = b; }
- (void)drawPrimitives:(MTLPrimitiveType)p indirectBuffer:(uint64_t)g { uint64_t *q = rec_putn(RO_R_DRAW_IND, 0, 2); q[0] = p; q[1] = g; }
- (void)drawIndexedPrimitives:(MTLPrimitiveType)p indexCount:(NSUInteger)n indexType:(MTLIndexType)t indexBuffer:(uint64_t)g indexBufferLength:(NSUInteger)len instanceCount:(NSUInteger)i baseVertex:(NSInteger)bv baseInstance:(NSUInteger)bi {
    uint64_t *q = rec_putn(RO_R_DRAW_IDX, 0, 8); q[0] = p; q[1] = n; q[2] = t; q[3] = g; q[4] = len; q[5] = i; q[6] = (uint64_t)bv; q[7] = bi; }
- (void)drawIndexedPrimitives:(MTLPrimitiveType)p indexType:(MTLIndexType)t indexBuffer:(uint64_t)g indexBufferLength:(NSUInteger)len indirectBuffer:(uint64_t)ind {
    uint64_t *q = rec_putn(RO_R_DRAW_IDX_IND, 0, 5); q[0] = p; q[1] = t; q[2] = g; q[3] = len; q[4] = ind; }
- (void)drawMeshThreadgroups:(MTLSize)g threadsPerObjectThreadgroup:(MTLSize)o threadsPerMeshThreadgroup:(MTLSize)m { uint64_t *q = rec_putn(RO_R_MESH, 0, 5); q[0] = g.width; q[1] = m.width; q[2] = o.width; q[3] = g.height; q[4] = g.depth; }
- (void)drawMeshThreadgroupsWithIndirectBuffer:(MTLGPUAddress)ib threadsPerObjectThreadgroup:(MTLSize)o threadsPerMeshThreadgroup:(MTLSize)m { uint64_t *q = rec_putn(RO_R_MESH_IND, 0, 3); q[0] = ib; q[1] = m.width; q[2] = o.width; }
- (void)setColorStoreAction:(MTLStoreAction)a atIndex:(NSUInteger)i { uint64_t *q = rec_putn(RO_R_STORE_C, 0, 2); q[0] = a; q[1] = i; }
- (void)setDepthStoreAction:(MTLStoreAction)a { rec_putn(RO_R_STORE_D, 0, 1)[0] = a; }
- (void)setStencilStoreAction:(MTLStoreAction)a { rec_putn(RO_R_STORE_S, 0, 1)[0] = a; }
// Compute and copies (Metal 4 copies are on the compute encoder)
- (void)setArgumentTable:(id)t { id x = rec_table_real(t); int keep = x != t; rec_putn(RO_C_TABLE, !keep, 1)[0] = keep ? (uint64_t)(uintptr_t)(__bridge void *)x : rec_obj(x); }
- (void)setComputePipelineState:(id)p { rec_putn(RO_C_PSO, 1, 1)[0] = rec_obj(p); }
- (void)buildAccelerationStructure:(id)a descriptor:(id)d scratchBuffer:(MTL4BufferRange)s { uint64_t *q=rec_putn(RO_C_AS_BUILD,2,4);q[0]=rec_obj(a);q[1]=rec_obj(d);q[2]=s.bufferAddress;q[3]=s.length; }
- (void)refitAccelerationStructure:(id)a descriptor:(id)d destination:(id)b scratchBuffer:(MTL4BufferRange)s { uint64_t *q=rec_putn(RO_C_AS_REFIT,3,5);q[0]=rec_obj(a);q[1]=rec_obj(d);q[2]=rec_obj(b);q[3]=s.bufferAddress;q[4]=s.length; }
- (void)copyAccelerationStructure:(id)a toAccelerationStructure:(id)b { uint64_t *q=rec_putn(RO_C_AS_COPY,2,3);q[0]=rec_obj(a);q[1]=rec_obj(b);q[2]=0; }
- (void)copyAndCompactAccelerationStructure:(id)a toAccelerationStructure:(id)b { uint64_t *q=rec_putn(RO_C_AS_COPY,2,3);q[0]=rec_obj(a);q[1]=rec_obj(b);q[2]=1; }
- (void)writeCompactedAccelerationStructureSize:(id)a toBuffer:(MTL4BufferRange)b { uint64_t *q=rec_putn(RO_C_AS_SIZE,1,3);q[0]=rec_obj(a);q[1]=b.bufferAddress;q[2]=b.length; }
- (void)dispatchThreadgroups:(MTLSize)n threadsPerThreadgroup:(MTLSize)t { uint64_t *q = rec_putn(RO_C_DISPATCH, 0, 6); q[0] = n.width; q[1] = n.height; q[2] = n.depth; q[3] = t.width; q[4] = t.height; q[5] = t.depth; }
- (void)dispatchThreadgroupsWithIndirectBuffer:(uint64_t)g threadsPerThreadgroup:(MTLSize)t { uint64_t *q = rec_putn(RO_C_DISPATCH_IND, 0, 4); q[0] = g; q[1] = t.width; q[2] = t.height; q[3] = t.depth; }
- (void)copyFromBuffer:(id)s sourceOffset:(NSUInteger)so toBuffer:(id)d destinationOffset:(NSUInteger)doff size:(NSUInteger)n {
    uint64_t *q = rec_putn(RO_C_COPY_BB, 2, 5); q[0] = rec_obj(s); q[1] = rec_obj(d); q[2] = so; q[3] = doff; q[4] = n; }
- (void)copyFromBuffer:(id)s sourceOffset:(NSUInteger)so sourceBytesPerRow:(NSUInteger)row sourceBytesPerImage:(NSUInteger)img sourceSize:(MTLSize)z toTexture:(id)d destinationSlice:(NSUInteger)sl destinationLevel:(NSUInteger)lv destinationOrigin:(MTLOrigin)o {
    uint64_t *q = rec_putn(RO_C_COPY_BT, 2, 13); q[0] = rec_obj(s); q[1] = rec_obj(d); q[2] = so; q[3] = row; q[4] = img; q[5] = z.width; q[6] = z.height; q[7] = z.depth;
    q[8] = sl; q[9] = lv; q[10] = o.x; q[11] = o.y; q[12] = o.z; }
// The two copies with blit options move one plane of a combined depth / stencil texture through a buffer (the depth plane copy, nvn_mtl.m enc_b_copy_*_opt); without their stand-ins
// the encode thread stopped there (t_rt_range, t_unwritten_store with DM_NVN_ENC_THREAD=1, the iOS default)
- (void)copyFromBuffer:(id)s sourceOffset:(NSUInteger)so sourceBytesPerRow:(NSUInteger)row sourceBytesPerImage:(NSUInteger)img sourceSize:(MTLSize)z toTexture:(id)d destinationSlice:(NSUInteger)sl destinationLevel:(NSUInteger)lv destinationOrigin:(MTLOrigin)o options:(MTLBlitOption)opt {
    uint64_t *q = rec_putn(RO_C_COPY_BT_OPT, 2, 14); q[0] = rec_obj(s); q[1] = rec_obj(d); q[2] = so; q[3] = row; q[4] = img; q[5] = z.width; q[6] = z.height; q[7] = z.depth;
    q[8] = sl; q[9] = lv; q[10] = o.x; q[11] = o.y; q[12] = o.z; q[13] = opt; }
- (void)copyFromTexture:(id)s sourceSlice:(NSUInteger)sl sourceLevel:(NSUInteger)lv sourceOrigin:(MTLOrigin)o sourceSize:(MTLSize)z toBuffer:(id)d destinationOffset:(NSUInteger)doff destinationBytesPerRow:(NSUInteger)row destinationBytesPerImage:(NSUInteger)img {
    uint64_t *q = rec_putn(RO_C_COPY_TB, 2, 13); q[0] = rec_obj(s); q[1] = rec_obj(d); q[2] = sl; q[3] = lv; q[4] = o.x; q[5] = o.y; q[6] = o.z; q[7] = z.width; q[8] = z.height; q[9] = z.depth;
    q[10] = doff; q[11] = row; q[12] = img; }
- (void)copyFromTexture:(id)s sourceSlice:(NSUInteger)sl sourceLevel:(NSUInteger)lv sourceOrigin:(MTLOrigin)o sourceSize:(MTLSize)z toBuffer:(id)d destinationOffset:(NSUInteger)doff destinationBytesPerRow:(NSUInteger)row destinationBytesPerImage:(NSUInteger)img options:(MTLBlitOption)opt {
    uint64_t *q = rec_putn(RO_C_COPY_TB_OPT, 2, 14); q[0] = rec_obj(s); q[1] = rec_obj(d); q[2] = sl; q[3] = lv; q[4] = o.x; q[5] = o.y; q[6] = o.z; q[7] = z.width; q[8] = z.height; q[9] = z.depth;
    q[10] = doff; q[11] = row; q[12] = img; q[13] = opt; }
- (void)copyFromTexture:(id)s sourceSlice:(NSUInteger)sl sourceLevel:(NSUInteger)lv sourceOrigin:(MTLOrigin)o sourceSize:(MTLSize)z toTexture:(id)d destinationSlice:(NSUInteger)dsl destinationLevel:(NSUInteger)dlv destinationOrigin:(MTLOrigin)dorg {
    uint64_t *q = rec_putn(RO_C_COPY_TT, 2, 15); q[0] = rec_obj(s); q[1] = rec_obj(d); q[2] = sl; q[3] = lv; q[4] = o.x; q[5] = o.y; q[6] = o.z; q[7] = z.width; q[8] = z.height; q[9] = z.depth;
    q[10] = dsl; q[11] = dlv; q[12] = dorg.x; q[13] = dorg.y; q[14] = dorg.z; }
- (void)fillBuffer:(id)b range:(NSRange)rg value:(uint8_t)v { uint64_t *q = rec_putn(RO_C_FILL, 1, 4); q[0] = rec_obj(b); q[1] = rg.location; q[2] = rg.length; q[3] = v; }
- (void)generateMipmapsForTexture:(id)t { rec_putn(RO_C_GEN_MIPS, 1, 1)[0] = rec_obj(t); }
// Threadgroup memory for the next dispatches (the tessellation hull kernel, nvn_tess.inc: its patches' control points)
- (void)setThreadgroupMemoryLength:(NSUInteger)n atIndex:(NSUInteger)i { uint64_t *q = rec_putn(RO_C_TGMEM, 0, 2); q[0] = n; q[1] = i; }
// Diagnostics: encoder labels (DM_NVN_ENC_LABEL) and timestamps into a counter heap (DM_NVN_GPUPROF); the render form names a stage, the compute form none
- (void)setLabel:(NSString *)l { rec_putn(RO_LABEL, 1, 1)[0] = rec_obj(l); }
- (void)writeTimestampWithGranularity:(MTL4TimestampGranularity)g afterStage:(MTLRenderStages)st intoHeap:(id)h atIndex:(NSUInteger)i { uint64_t *q = rec_putn(RO_R_TS, 1, 4); q[0] = rec_obj(h); q[1] = g; q[2] = st; q[3] = i; }
- (void)writeTimestampWithGranularity:(MTL4TimestampGranularity)g intoHeap:(id)h atIndex:(NSUInteger)i { uint64_t *q = rec_putn(RO_C_TS, 1, 3); q[0] = rec_obj(h); q[1] = g; q[2] = i; }
@end

// DmRecEnc and DmRecCB carry no instance state: reuse immortal singletons instead of allocating/autoreleasing on every pass and command buffer.
static DmRecEnc *g_rec_enc_singleton;

@interface DmRecCB : NSObject @end
@implementation DmRecCB
- (id)forwardingTargetForSelector:(SEL)s { rec_missing(self, s); }
- (void)beginCommandBufferWithAllocator:(id)a { rec_putn(RO_CB_BEGIN, 1, 1)[0] = rec_obj(a); }
- (void)endCommandBuffer { rec_putn(RO_CB_END, 0, 0); }
- (id)renderCommandEncoderWithDescriptor:(MTL4RenderPassDescriptor *)d { rec_putn(RO_RE_BEGIN, 1, 1)[0] = rec_obj([d copy]); return g_rec_enc_singleton; }   // copied: the replay may reuse or change the descriptor afterwards
- (id)computeCommandEncoder { rec_putn(RO_CE_BEGIN, 0, 0); return g_rec_enc_singleton; }
@end

static DmRecCB *g_rec_cb_singleton;
static inline void rec_singletons_init(void) {
    if (__builtin_expect(!g_rec_enc_singleton, 0)) {
        g_rec_enc_singleton = [DmRecEnc new];
        g_rec_cb_singleton = [DmRecCB new];
    }
}

// The replay's entry points
static id rec_cb_new(void) { if (!rec_on()) return [g_dev newCommandBuffer]; rec_singletons_init(); rec_putn(RO_CB_NEW, 0, 0); return g_rec_cb_singleton; }
// Work a framework encodes itself (MetalFX's scalers) needs the real command buffer: on the encoding thread, in order with the recorded encoders
static void rec_cb_block(id cb, void (^block)(id<MTL4CommandBuffer>)) {
    if (g_rec_cb_singleton && cb == (id)g_rec_cb_singleton) rec_putn(RO_CB_BLOCK, 1, 1)[0] = rec_obj([block copy]);
    else block(cb);
}
static id rec_table(id t) { if (!rec_on() || !t) return t; DmRecTable *s = [DmRecTable new]; s->real = t; return s; }
// The replay's main command buffer: committed once the uniform shadows queued so far are made (ubc_wait)
static void rec_commit(id cb, DmCommitFB *fb, int end) {   // end: REC_CMT_NOW / REC_CMT_END / REC_CMT_SEG
    if (g_rec_cb_singleton && cb == (id)g_rec_cb_singleton) {
        atomic_fetch_add_explicit(&g_rx_queued, 1, memory_order_release);
        uint64_t *q = rec_putn(RO_COMMIT, 1, 3); q[0] = rec_obj(fb); q[1] = ubc_head(); q[2] = (uint64_t)end;
        return;
    }
    ubc_wait(ubc_head());
    id<MTL4CommandBuffer> buffers[] = {cb}; MTL4CommitOptions *o = commit_opts(fb);
    // Under g_res_commit_mu as the encode thread's commits: nothing lands between a present's copy and its signal (nvn_mtl.m present_copy), which the present would wait for too
    os_unfair_lock_lock(&g_res_commit_mu);
    gpu_tag_commit(fb, commit_now());
    uint64_t elapsed = q4_commit_elapsed(buffers, 1, o);
    rx_mark_locked();
    os_unfair_lock_unlock(&g_res_commit_mu);
    q4_commit_slow(elapsed, "rec_commit (main command buffer)");
}
// An upload batch: its place in the queue is after what is recorded so far (it reads no uniform shadow)
static void rec_commit_upload(id cb, MTL4CommitOptions *o) {
    if (rec_on() && g_rb_started) {
        uint64_t *q = rec_putn(RO_COMMIT_REAL, 2, 3);
        q[0] = rec_obj(o); q[1] = rec_obj(cb); q[2] = (uintptr_t)"encode thread (upload batch)";
        return;
    }
    id<MTL4CommandBuffer> buffers[] = {cb};
    os_unfair_lock_lock(&g_res_commit_mu);   // as rec_commit's
    uint64_t elapsed = q4_commit_elapsed(buffers, 1, o);
    rx_mark_locked();
    os_unfair_lock_unlock(&g_res_commit_mu);
    q4_commit_slow(elapsed, "rec_commit_upload (upload batch)");
}
// Deduplicate cross-queue waits per Metal queue on the submit stream (strictly FIFO with RO_Q2_WAIT / RO_Q2_COMMIT)
static uint64_t g_q2_waited[2];
static inline int q2_wait_claim(int mq, uint64_t v) {
    if (!v || v <= g_q2_waited[mq]) return 0;
    g_q2_waited[mq] = v;
    return 1;
}
// A cross-queue event wait on g_q4 (mq=0) or g_q4b (mq=1) for g_evq[k] >= v, ordered with recorded commits
static int rec_q2_wait(int mq, int k, uint64_t v) {
    if (!q2_wait_claim(mq, v)) return 0;
    if (rec_on() && g_rb_started) {
        uint64_t *q = rec_putn(RO_Q2_WAIT, 0, 3); q[0] = (uint64_t)mq; q[1] = (uint64_t)k; q[2] = v;
        return 1;
    }
    id<MTL4CommandQueue> tq = mq ? g_q4b : g_q4;
    os_unfair_lock_lock(&g_res_commit_mu);
    [tq waitForEvent:g_evq[k] value:v];
    os_unfair_lock_unlock(&g_res_commit_mu);
    return 1;
}
// A queue operation (a sparse texture's mapping update, nvn_mtl.m sparse_*): on the encoding thread in its place among the recorded commits, so it reaches the queue before the upload batch
// committed after it and after the command buffers committed before it
static void rec_queue_block(void (^block)(void)) { if (rec_on() && g_rb_started) rec_putn(RO_Q_BLOCK, 1, 1)[0] = rec_obj([block copy]); else block(); }
static void rec_signal(id ev, uint64_t v) { if (rec_on() && g_rb_started) { uint64_t *q = rec_putn(RO_SIGNAL, 1, 2); q[0] = rec_obj(ev); q[1] = v; } else [g_q4 signalEvent:ev value:v]; }
