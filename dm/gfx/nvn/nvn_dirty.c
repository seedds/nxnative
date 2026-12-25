// Write-protect dirty-page tracking for guest memory: pool pages of packaged textures (CPU writes, GPU reads) are set read-only after upload, and as soon as the game writes it faults -> mark dirty, unprotect;
// before use, check the write generation of the covered pages and re-upload if newer than at upload time. NVN semantics: a texture descriptor points to pool memory, and the GPU reads the current content every time
// (measured: the game writes streamed assets into texture storage that is still being sampled, without re-registering).
// Signal handler constraint: the page-fault path uses only atomic operations and mprotect, no allocation, no locks.
#include "nvn_dirty.h"
#include "../../host/dm.h"
#include <stdatomic.h>
#include <pthread.h>
#include <sys/mman.h>
#include <unistd.h>
#include <mach/mach_time.h>
#include <mach/mach.h>
#include <sched.h>

// Order of page state and mprotect: the side changing protection first sets the state to BUSY and sets the final state only after mprotect has landed; other threads wait when they see BUSY.
//   set read-only: NONE -> BUSY -> mprotect(read-only) -> PROT; unprotect: PROT -> BUSY -> mprotect(writable) -> NONE.
// Invariant: a page whose state is NONE is always writable, one whose state is PROT is always read-only. Setting read-only used to be "record PROT, then mprotect"; in between, another thread's unprotect-before-write
// (the movie decoder thread writing a frame into texture storage, a disk read into a guest buffer) could set the state back to NONE, then the mprotect landed => the page read-only with state NONE: a game thread writing it got only
// "re-execute" from the fault handler and spun forever; a host system call reading into it saw NONE in prep_write, skipped, and failed with EFAULT (reproduced by t_dirty_race).
// BUSY lasts at most one mprotect (plus a few atomic writes when setting read-only). The wait is capped at BUSY_WAIT_MS and reports red beyond it: in the fault handler it then returns "not our page" so the crash handler reports truthfully
// OPEN (nvn_dirty_open): protected, made writable for a moment without counting as written; a host write takes it as it takes a protected page.
enum { PG_NONE = 0, PG_PROT = 1, PG_BUSY = 2, PG_OPEN = 3 };
enum { BUSY_WAIT_MS = 2000 };
// Tracked ranges = the memory pools (registered by MemoryPoolInitialize). After a pool is destroyed its live=0 slot is reused; the signal handler scans without locks.
// The table grows in blocks of 1,024 slots, up to 262,144; a block is never moved or freed, so the signal handler reads it without locks. A pool past the end goes untracked: its textures count
// as dirty and are re-uploaded at every use. The table was a fixed 256 slots (Zelda has about 300 pools at the title), then a fixed 4,096, and Breath of the Wild reaches 4,006 pools in its first
// shrine. The scans only cover slots in use, so the capacity itself costs nothing
enum { BLK_SHIFT = 10, BLK = 1 << BLK_SHIFT, NBLK = 256, MAX_RANGE = BLK * NBLK };
// Ranges are rounded to host pages (16 KB) but guest memory pools are only 4 KB aligned: adjacent pools share their first / last pages, so one address can fall in several registered ranges.
// So: "is this texture tracked" looks for a range that holds its whole span; a fault / host pre-write unprotects and stamps every range covering that page; pool destruction identifies its range by the pool's exact start mem.
// (Previously the first range containing the address was always taken: two SMBW ASTC 6x5 textures whose pool's first page is shared with a small preceding pool were judged untracked and re-uploaded on every use, about 6 MB per frame)
// born: the clock when the range was registered. A page's generation starts at 0 then, so a stamp taken before that (content checked in a pool this memory held before, or while
// it was in no pool) could not see a write made in between: the old pool's pages were made writable when it was destroyed, and the game wrote the next pool's data into them
// without a fault. A stamp older than born therefore counts as written (nvn_dirty_since_cached, nvn_dirty_since_except).
// pins: the lock-free readers (the fault hook, the host pre-write hook, the dirty checks, describe) pin a slot before they read its fields past base and end, and add_range rewrites a
// retired slot for the next pool only once none holds it (pin). base and end are read before the pin, to pass over slots that cannot hold the address, so they are atomic
typedef struct { _Atomic uintptr_t base, end; uintptr_t mem; _Atomic uint8_t *state; _Atomic uint64_t *gen; _Atomic(_Atomic uint8_t *) sparse; size_t cap; _Atomic int live, pins; _Atomic uint64_t born; int shared_n, slot; } range_t;   // sparse: per page, protected for a placement sparse tile (nvn_dirty_protect_sparse); shared_n: live ranges overlapping [base, end), under g_slot_mu
static inline uintptr_t rb(range_t *r) { return atomic_load_explicit(&r->base, memory_order_relaxed); }
static inline uintptr_t re(range_t *r) { return atomic_load_explicit(&r->end, memory_order_relaxed); }
static _Atomic(range_t *) g_blk[NBLK];
static inline range_t *rg(int i) { return &atomic_load_explicit(&g_blk[i >> BLK_SHIFT], memory_order_acquire)[i & (BLK - 1)]; }
static _Atomic int g_nr;
static uint64_t g_live_bm[MAX_RANGE / 64];   // under g_slot_mu: 1 bit per live slot so add_range finds the lowest free slot in O(n/64)

// Lock-free spatial index over 8 MiB address chunks (4,096 buckets = 32 GiB direct 1:1 coverage, wrapping modulo 32 GiB for arbitrary 64-bit addresses).
// Each bucket tracks live range slots in a never-freed two-level bitmap (64 leaves x 64 words x 64 bits = 262,144 MAX_RANGE slots), so signal-handler
// faults, host pre-writes and lookups visit only ranges in the queried chunk(s) in ascending slot order, with no locks or dynamic reclamation.
enum { BKT_SHIFT = 23, BKT_N = 4096, BKT_MASK = BKT_N - 1 };
#define BKT_SIZE ((uintptr_t)1 << BKT_SHIFT)
_Static_assert(MAX_RANGE == 64 * 64 * 64, "spatial bucket bitmap matches MAX_RANGE");
typedef struct { _Atomic uint64_t summary; _Atomic uint64_t words[64]; } bkt_leaf_t;
typedef struct { _Atomic uint64_t leaf_mask; _Atomic(bkt_leaf_t *) leaves[64]; } bkt_t;
static bkt_t g_bkt[BKT_N];

static void bkt_slot_add(uintptr_t b, int slot) {
    int li = slot >> 12, wi = (slot >> 6) & 63, bi = slot & 63;
    bkt_t *bk = &g_bkt[b];
    bkt_leaf_t *lf = atomic_load_explicit(&bk->leaves[li], memory_order_relaxed);
    if (!lf) {
        lf = calloc(1, sizeof *lf);
        if (!lf) die("dirty-page tracking bucket allocation failed");
        atomic_store_explicit(&bk->leaves[li], lf, memory_order_release);
    }
    uint64_t w = atomic_load_explicit(&lf->words[wi], memory_order_relaxed);
    atomic_store_explicit(&lf->words[wi], w | (1ull << bi), memory_order_release);
    uint64_t s = atomic_load_explicit(&lf->summary, memory_order_relaxed);
    if (!(s & (1ull << wi))) atomic_store_explicit(&lf->summary, s | (1ull << wi), memory_order_release);
    uint64_t m = atomic_load_explicit(&bk->leaf_mask, memory_order_relaxed);
    if (!(m & (1ull << li))) atomic_store_explicit(&bk->leaf_mask, m | (1ull << li), memory_order_release);
}
static void bkt_slot_del(uintptr_t b, int slot) {
    int li = slot >> 12, wi = (slot >> 6) & 63, bi = slot & 63;
    bkt_t *bk = &g_bkt[b];
    bkt_leaf_t *lf = atomic_load_explicit(&bk->leaves[li], memory_order_relaxed);
    if (!lf) return;
    uint64_t w = atomic_load_explicit(&lf->words[wi], memory_order_relaxed) & ~(1ull << bi);
    atomic_store_explicit(&lf->words[wi], w, memory_order_release);
    if (!w) {
        uint64_t s = atomic_load_explicit(&lf->summary, memory_order_relaxed) & ~(1ull << wi);
        atomic_store_explicit(&lf->summary, s, memory_order_release);
        if (!s) {
            uint64_t m = atomic_load_explicit(&bk->leaf_mask, memory_order_relaxed) & ~(1ull << li);
            atomic_store_explicit(&bk->leaf_mask, m, memory_order_release);
        }
    }
}
static void bkt_range_add(int slot, uintptr_t base, uintptr_t end) {
    if (end <= base) return;
    uintptr_t c0 = base >> BKT_SHIFT, c1 = (end - 1) >> BKT_SHIFT;
    uintptr_t span = c1 - c0 >= BKT_N ? BKT_N - 1 : c1 - c0;
    for (uintptr_t d = 0; d <= span; d++) bkt_slot_add((c0 + d) & BKT_MASK, slot);
}
static void bkt_range_del(int slot, uintptr_t base, uintptr_t end) {
    if (end <= base) return;
    uintptr_t c0 = base >> BKT_SHIFT, c1 = (end - 1) >> BKT_SHIFT;
    uintptr_t span = c1 - c0 >= BKT_N ? BKT_N - 1 : c1 - c0;
    for (uintptr_t d = 0; d <= span; d++) bkt_slot_del((c0 + d) & BKT_MASK, slot);
}
// Note: do not use bare `break` inside the body intending to exit all three bitmap levels.
#define BKT_FOR_EACH_SLOT(b_idx, slot_var, ...) do { \
    const bkt_t *bk_ = &g_bkt[(b_idx) & BKT_MASK]; \
    uint64_t lm_ = atomic_load_explicit(&bk_->leaf_mask, memory_order_acquire); \
    while (lm_) { \
        int li_ = __builtin_ctzll(lm_); lm_ &= lm_ - 1; \
        const bkt_leaf_t *lf_ = atomic_load_explicit(&bk_->leaves[li_], memory_order_acquire); \
        if (!lf_) continue; \
        uint64_t sm_ = atomic_load_explicit(&lf_->summary, memory_order_acquire); \
        while (sm_) { \
            int wi_ = __builtin_ctzll(sm_); sm_ &= sm_ - 1; \
            uint64_t wm_ = atomic_load_explicit(&lf_->words[wi_], memory_order_acquire); \
            while (wm_) { \
                int bi_ = __builtin_ctzll(wm_); wm_ &= wm_ - 1; \
                int slot_var = (li_ << 12) | (wi_ << 6) | bi_; \
                __VA_ARGS__ \
            } \
        } \
    } \
} while (0)
// Visit every live range overlapping [lo, hi) (lo < hi) exactly once while g_slot_mu is held.
#define BKT_FOR_EACH_OVERLAP_LOCKED(lo, hi, n_slots, slot_var, r_var, ...) do { \
    uintptr_t ov_lo_ = (lo), ov_hi_ = (hi); \
    if (ov_hi_ > ov_lo_) { \
        uintptr_t ov_c0_ = ov_lo_ >> BKT_SHIFT, ov_c1_ = (ov_hi_ - 1) >> BKT_SHIFT; \
        if (ov_c1_ - ov_c0_ < BKT_N) { \
            for (uintptr_t ov_c_ = ov_c0_; ov_c_ <= ov_c1_; ov_c_++) { \
                BKT_FOR_EACH_SLOT(ov_c_, slot_var, { \
                    if (slot_var >= (n_slots) || !live_at(slot_var)) continue; \
                    range_t *r_var = rg(slot_var); \
                    uintptr_t ov_b_ = rb(r_var), ov_e_ = re(r_var); \
                    if (ov_e_ <= ov_lo_ || ov_b_ >= ov_hi_) continue; \
                    if (((ov_lo_ > ov_b_ ? ov_lo_ : ov_b_) >> BKT_SHIFT) != ov_c_) continue; \
                    __VA_ARGS__ \
                }); \
            } \
        } else { \
            for (int slot_var = 0; slot_var < (n_slots); slot_var++) { \
                if (!live_at(slot_var)) continue; \
                range_t *r_var = rg(slot_var); \
                if (re(r_var) <= ov_lo_ || rb(r_var) >= ov_hi_) continue; \
                __VA_ARGS__ \
            } \
        } \
    } \
} while (0)
static uintptr_t g_pg, g_shift;
static _Atomic uint64_t g_now = 1;
static _Atomic uint64_t g_faults, g_preps;
static _Atomic uint64_t g_adds_total;
static _Atomic int g_live, g_live_peak;   // number of registered pools and peak (for the memory readout line)
void nvn_dirty_stat(int *live, int *peak, int *cap) { *live = atomic_load(&g_live); *peak = atomic_load(&g_live_peak); *cap = MAX_RANGE; }
static _Atomic int g_overflow_logged;
static pthread_mutex_t g_slot_mu = PTHREAD_MUTEX_INITIALIZER;   // Pool creation, retirement and protection serialize descriptor lifetime; the page-fault path does not touch this mutex
// Even epochs describe a stable registry. Registration and retirement make the
// epoch odd while changing descriptors, invalidating every thread's lookup cache.
// This only validates selections: lock-free users still pin the selected range.
static _Atomic uint64_t g_range_epoch;
static _Atomic uint64_t g_mp_calls, g_mp_pages, g_mp_ticks;   // This module's mprotect: call count, pages covered, time spent (mach timebase, safe in the page-fault path too)
static _Atomic uint64_t g_mp_begun, g_mp_done;   // this module's protection changes begun and finished: on_fault tells from them whether its scan saw the protection as it is
static _Atomic uint64_t g_prot_begun, g_prot_done;   // read-only protection operations begun and finished: on_fault / prep_write rescan if one ran while they released a shared page
static void mp(uintptr_t a, size_t len, int prot) {
    atomic_fetch_add(&g_mp_begun, 1);
    uint64_t t = mach_absolute_time(); mprotect((void *)a, len, prot); atomic_fetch_add(&g_mp_done, 1);
    atomic_fetch_add(&g_mp_ticks, mach_absolute_time() - t); atomic_fetch_add(&g_mp_calls, 1); atomic_fetch_add(&g_mp_pages, len >> g_shift);
}

static mach_timebase_info_data_t g_tb;   // obtained when the host loads (dirty_init; the fault path only multiplies and divides)
static _Atomic int g_busy_red;
// Wait for this page to leave BUSY. Returns 1 = it has left; 0 = waited past the limit (reported red once). Usable in a signal handler: only atomic reads, mach_absolute_time and sched_yield
static int busy_wait(range_t *r, uintptr_t p) {
    uint64_t t0 = 0;
    for (unsigned n = 1; atomic_load(&r->state[p]) == PG_BUSY; n++) {
        if (n & 0x3ff) continue;
        uint64_t now = mach_absolute_time(); if (!t0) t0 = now;
        if ((now - t0) * g_tb.numer / g_tb.denom > (uint64_t)BUSY_WAIT_MS * 1000000ull) {
            if (!atomic_exchange(&g_busy_red, 1)) LOG("[RED] dirty-page tracking: page %p stuck 'busy' for over %d ms (the thread changing its protection has not finished), no longer waiting", (void *)(rb(r) + (p << g_shift)), BUSY_WAIT_MS);
            return 0; }
        sched_yield();
    }
    return 1;
}
static int live_at(int i) { return atomic_load_explicit(&rg(i)->live, memory_order_acquire); }
// Pin a slot found live, so that it is not registered again for another pool while this reader uses its fields and arrays. A reader that found it live, then had it retired and
// registered again over other memory (add_range picks the first free slot, so the one just retired), read the new pool's end with the old start: the page index went past the
// arrays (the fault hook wrote there), or a dirty check read the old born with the new zeroed generations and called a written page clean (PR #2225 follow-up; t_dirty_reuse).
// Both sides are seq_cst: the pin is counted before live is read, and nvn_dirty_remove_range clears live before add_range reads the count, so either add_range sees the pin and
// waits, or this reader sees live clear (or set again, with the new pool's fields complete). Returns 0, unpinned, when the slot is not live. Usable in the signal handler
static int pin(range_t *r) {
    atomic_fetch_add(&r->pins, 1);
    if (atomic_load(&r->live)) return 1;
    atomic_fetch_sub_explicit(&r->pins, 1, memory_order_release); return 0;
}
static void unpin(range_t *r) { atomic_fetch_sub_explicit(&r->pins, 1, memory_order_release); }
// r pinned when it is live and holds all of [a, a+len); NULL otherwise
static range_t *pin_holding(range_t *r, uintptr_t a, size_t len) {
    if (!r || !pin(r)) return NULL;
    if (a >= rb(r) && a + len <= re(r)) return r;
    unpin(r); return NULL;
}
typedef struct {
    range_t *range;
    uintptr_t base;
    uintptr_t end;
    // Exclusive bounds that keep earlier registry entries from containing a hit.
    uintptr_t start_upper_bound;
    uintptr_t end_lower_bound;
    uint64_t epoch;
} cached_span_t;

// Keep a power-of-two capacity so the insertion counter can wrap naturally.
enum { SPAN_CACHE_SIZE = 8, SPAN_CACHE_MASK = SPAN_CACHE_SIZE - 1 };

// Find the first registered range containing [start, start + length).
// Cache descriptors, never page generations or dirty/clean results.
static range_t *find_span(uintptr_t start, size_t length) {
    static _Thread_local cached_span_t recent_spans[SPAN_CACHE_SIZE];
    static _Thread_local unsigned next_cache_slot;
    uintptr_t end = start + length;
    uint64_t epoch = atomic_load_explicit(&g_range_epoch, memory_order_acquire);

    if (!(epoch & 1)) {
        // Search newest entries first; recent sparse-texture runs often share a pool.
        for (unsigned offset = 0; offset < SPAN_CACHE_SIZE; offset++) {
            unsigned slot = (next_cache_slot - 1 - offset) & SPAN_CACHE_MASK;
            const cached_span_t *entry = &recent_spans[slot];
            if (!entry->range || entry->epoch != epoch) {
                continue;
            }
            if (start < entry->base || end > entry->end) {
                continue;
            }
            // A containing range is not enough: every earlier slot must still
            // fail to contain this span, or we could read the wrong generation.
            if (start >= entry->start_upper_bound || end <= entry->end_lower_bound) {
                continue;
            }
            if (atomic_load_explicit(&g_range_epoch, memory_order_acquire) == epoch) {
                return entry->range;
            }
        }
    }

    int range_count = atomic_load(&g_nr);
    if (!length) {
        uintptr_t start_upper_bound = UINTPTR_MAX, end_lower_bound = 0;
        for (int slot = 0; slot < range_count; slot++) {
            if (!live_at(slot)) continue;
            range_t *range = rg(slot);
            uintptr_t base = rb(range), limit = re(range);
            if (start < base) { if (base < start_upper_bound) start_upper_bound = base; continue; }
            if (end > limit) { if (limit > end_lower_bound) end_lower_bound = limit; continue; }
            return range;
        }
        return NULL;
    }
    // Scanningstart's 8 MiB bucket sees every range overlapping [b_lo, b_hi) in ascending slot order;
    // any earlier slot outside this bucket either starts >= b_hi or ends <= b_lo, so bounding the cached
    // selection to [b_lo, b_hi) preserves exact canonical earliest-slot semantics.
    uintptr_t b_lo = start & ~(BKT_SIZE - 1), b_hi = b_lo + BKT_SIZE;
    uintptr_t start_upper_bound = b_hi > start ? b_hi : UINTPTR_MAX;
    uintptr_t end_lower_bound = b_lo;
    BKT_FOR_EACH_SLOT(start >> BKT_SHIFT, slot, {
        if (slot >= range_count || !live_at(slot)) continue;
        range_t *range = rg(slot);
        uintptr_t base = rb(range);
        uintptr_t limit = re(range);
        if (start < base) {
            if (base < start_upper_bound) start_upper_bound = base;
            continue;
        }
        if (end > limit) {
            if (limit > end_lower_bound) end_lower_bound = limit;
            continue;
        }

        // Only cache a selection made against one unchanged, stable registry.
        if (!(epoch & 1) && atomic_load_explicit(&g_range_epoch, memory_order_acquire) == epoch) {
            recent_spans[next_cache_slot & SPAN_CACHE_MASK] = (cached_span_t){
                .range = range,
                .base = base,
                .end = limit,
                .start_upper_bound = start_upper_bound,
                .end_lower_bound = end_lower_bound,
                .epoch = epoch,
            };
            next_cache_slot++;
        }
        return range;
    });
    return NULL;
}
// find_span for a reader outside g_slot_mu: the range pinned (the caller unpins it), trying the caller's kept range first. NULL = untracked, or retired at every try
static range_t *pin_span(range_t *kept, uintptr_t a, size_t len) {
    range_t *r = pin_holding(kept, a, len);
    for (int tries = 0; !r && tries < 4; tries++) { range_t *f = find_span(a, len); if (!f) return NULL; r = pin_holding(f, a, len); }
    return r;
}
static void stamp_page(range_t *r, uintptr_t p) {
    atomic_store(&r->gen[p], atomic_fetch_add(&g_now, 1) + 1);
    // Publish completion after the generation: a checker may have cached "clean" using the incremented clock before the generation store. Both fault and host-write paths
    // must invalidate that cached clock, as the page stays writable until the next upload protects it again.
    atomic_fetch_add(&g_now, 1);
}
// Writes by the thread that replays submissions (nvn_dirty_own_thread), by fault or as host writes into a tracked range: they are in order with the commands it replays, where a write by any other thread
// races it (nvn_mtl.m looks at a texture's pages once a submission unless this moved). Not the pages nvn_dirty_close finds changed: another thread or the GPU wrote those
static _Atomic(pthread_t) g_own; static _Atomic uint64_t g_own_writes;
static void own_note(void) { pthread_t o = atomic_load_explicit(&g_own, memory_order_relaxed); if (o && pthread_equal(o, pthread_self())) atomic_fetch_add(&g_own_writes, 1); }
void nvn_dirty_own_thread(void) { atomic_store(&g_own, pthread_self()); }
uint64_t nvn_dirty_own_writes(void) { return atomic_load(&g_own_writes); }
static _Atomic uint64_t g_sparse_writes;   // writes to pages protected for a placement sparse tile (nvn_dirty_sparse_writes)
static void sparse_note(range_t *r, uintptr_t p) { _Atomic uint8_t *sp = atomic_load(&r->sparse); if (sp && atomic_exchange(&sp[p], 0)) atomic_fetch_add(&g_sparse_writes, 1); }
static void unprotect_page(range_t *r, uintptr_t p) {   // The caller has already changed the state from PROT to BUSY
    mp(rb(r) + (p << g_shift), g_pg, PROT_READ | PROT_WRITE);
    stamp_page(r, p); sparse_note(r, p); own_note();
    atomic_store(&r->state[p], PG_NONE);
}
// Take a protected or open page for unprotecting (-> BUSY): 1 = taken; 0 = not, with the state found in *st
static int take_page(range_t *r, uintptr_t p, uint8_t *st) {
    *st = PG_PROT;
    if (atomic_compare_exchange_strong(&r->state[p], st, PG_BUSY)) return 1;
    return *st == PG_OPEN && atomic_compare_exchange_strong(&r->state[p], st, PG_BUSY);
}
// Unprotect one page of a range: if protected, unprotect and stamp it; if another thread is changing its protection, wait for it to finish and look again -- if the other side was setting read-only, the page is PROT after the wait and still has to be unprotected
// (an unprotect-before-write never reaches the fault handler, so it must be done here). Returns 1 = this page was protected by this module and is writable now; 0 = it was already NONE or the wait on BUSY timed out
static int release_page(range_t *r, uintptr_t p, _Atomic uint64_t *count) {
    for (;;) {
        uint8_t st;
        if (take_page(r, p, &st)) { unprotect_page(r, p); if (count) atomic_fetch_add(count, 1); return 1; }
        if (st != PG_BUSY) return 0;   // already NONE: either another thread just unprotected it (on_fault checks page_writable), or a read-only protection is not this module's (claiming it would loop forever)
        if (!busy_wait(r, p)) return 0;
    }
}
// The kernel's protection of the host page at a now: writable (and not executable). One vm_region call, made only for a fault no range claimed
static int page_writable(uintptr_t a) {
    vm_address_t pg = a & ~(g_pg - 1), va = pg; vm_size_t vs = 0; vm_region_basic_info_data_64_t bi; mach_msg_type_number_t cnt = VM_REGION_BASIC_INFO_COUNT_64; mach_port_t obj = MACH_PORT_NULL;
    if (vm_region_64(mach_task_self(), &va, &vs, VM_REGION_BASIC_INFO_64, (vm_region_info_t)&bi, &cnt, &obj) != KERN_SUCCESS || va > pg) return 0;
    return (bi.protection & (VM_PROT_WRITE | VM_PROT_EXECUTE)) == VM_PROT_WRITE;
}
// A write that faulted on a protected page may be handled only after a pool over it was retired: nvn_dirty_remove_range makes the pages writable, then drops the range, and the
// scan then found no range to claim the fault, so the crash handler stopped the host on a write that was the tracker's (t_dirty_reuse). So a fault no range claims is re-executed
// when the page is writable by now; and when it is not, but a protection change of this module ran during the scan (a pool registered over the page and protected it, say),
// the scan runs again. Only a scan and look with no change of this module during them hands the fault on as not ours (the next hook, or the crash path)
static int on_fault(void *addr, int is_write, void *uc) {
    (void)uc;
    if (!is_write) return 0;
    uintptr_t a = (uintptr_t)addr;
    int claimed = 0;
    for (int tries = 0; tries < 1000; tries++) {
        uint64_t done = atomic_load(&g_mp_done), pdone = atomic_load(&g_prot_done);
        int ours = 0, n = atomic_load(&g_nr);
        // Every range sharing the page must be released: releasing only one leaves the other range's state at "protected", and later writes no longer fault and are missed
        BKT_FOR_EACH_SLOT(a >> BKT_SHIFT, i, {
            if (i >= n) continue;
            range_t *r = rg(i);
            if (live_at(i) && a >= rb(r) && a < re(r) && pin(r)) {
                if (a >= rb(r) && a < re(r)) ours |= release_page(r, (a - rb(r)) >> g_shift, &g_faults);
                unpin(r);
            }
        });
        if (ours) {
            claimed = 1;
            if (atomic_load(&g_prot_begun) == pdone) return 1;
            continue;   // a concurrent protect ran during the scan and may have marked an earlier overlapping range PROT before our mp(RW) landed
        }
        if (claimed || page_writable(a)) return 1;
        if (atomic_load(&g_mp_begun) == done) return 0;   // none begun since the scan began, none in flight then: the page's protection is not this module's
    }
    return claimed;
}
// Unprotect pages p..q of a range with one mprotect per run of protected pages (a host write over a whole texture, e.g. WriteTexels, used to make one system call per 16 KB page:
// Link's Awakening, about 275 a frame). Pages another thread is changing are handled one by one after the run so far is finished, so no BUSY page is held while waiting
static int release_pages(range_t *r, uintptr_t p, uintptr_t q, _Atomic uint64_t *count) {
    uintptr_t run = 0; int open = 0, any = 0;
    for (uintptr_t i = p; i <= q + 1; i++) {
        uint8_t st = PG_NONE; int took = i <= q && take_page(r, i, &st);
        if (took) { if (!open) { run = i; open = 1; } continue; }
        if (open) {
            mp(rb(r) + (run << g_shift), (i - run) << g_shift, PROT_READ | PROT_WRITE);
            for (uintptr_t k = run; k < i; k++) { stamp_page(r, k); sparse_note(r, k); atomic_store(&r->state[k], PG_NONE); }
            if (count) atomic_fetch_add(count, i - run);
            any = 1; open = 0;
        }
        if (i <= q && st == PG_BUSY) any |= release_page(r, i, count);   // another thread is changing it: wait, then unprotect it if it ended up protected
    }
    return any;
}
static void prep_write(void *addr, size_t len) {
    uintptr_t a = (uintptr_t)addr, e = a + len; int in = 0;
    if (!len || e < a) return;
    uintptr_t c0 = a >> BKT_SHIFT, c1 = (e - 1) >> BKT_SHIFT;
    for (int tries = 0; tries < 1000; tries++) {
        uint64_t pdone = atomic_load(&g_prot_done);
        int n = atomic_load(&g_nr), released = 0;
        if (c1 - c0 < BKT_N) {
            for (uintptr_t c = c0; c <= c1; c++) {
                BKT_FOR_EACH_SLOT(c, i, {
                    if (i >= n || !live_at(i)) continue;
                    range_t *r = rg(i);
                    if (e <= rb(r) || a >= re(r) || !pin(r)) continue;
                    uintptr_t base = rb(r), end = re(r);   // pinned: these hold until the unpin
                    if (e > base && a < end && ((a > base ? a : base) >> BKT_SHIFT) == c) {
                        uintptr_t lo = a > base ? a : base, hi = e < end ? e : end; in = 1;
                        released |= release_pages(r, (lo - base) >> g_shift, (hi - 1 - base) >> g_shift, &g_preps);
                    }
                    unpin(r);
                });
            }
        } else {
            for (int i = 0; i < n; i++) {
                range_t *r = rg(i);
                if (!live_at(i) || e <= rb(r) || a >= re(r) || !pin(r)) continue;
                uintptr_t base = rb(r), end = re(r);
                if (e > base && a < end) {
                    uintptr_t lo = a > base ? a : base, hi = e < end ? e : end; in = 1;
                    released |= release_pages(r, (lo - base) >> g_shift, (hi - 1 - base) >> g_shift, &g_preps);
                }
                unpin(r);
            }
        }
        if (!released || atomic_load(&g_prot_begun) == pdone) break;
    }
    if (in) own_note();   // whatever its pages' state: one another thread wrote first is writable already
}

// Page geometry, the timebase and both hooks are set when the host loads, on one thread before main: every pool registration, fault and host pre-write sees them complete.
// They were set by the first nvn_dirty_add_range behind a plain flag, published before the geometry and the hooks and with no lock: a pool registered on another thread
// at that moment could get zero geometry or return before the hooks existed, and a host write into guest memory (hle_fs.c reading a file on a game thread) read crash.c's
// hook table while it grew (PR #2225). With no pool registered the hooks scan an empty table, so a game that never makes one pays nothing for them
__attribute__((constructor)) static void dirty_init(void) {
    g_pg = (uintptr_t)getpagesize(); g_shift = __builtin_ctzl(g_pg); mach_timebase_info(&g_tb);
    dm_fault_hook_register(on_fault); dm_guest_write_prep_register(prep_write);
}

void nvn_dirty_add_range(const void *mem, size_t size) {
    atomic_fetch_add(&g_adds_total, 1);
    pthread_mutex_lock(&g_slot_mu);
    int n = atomic_load(&g_nr);
    int slot = -1, full_words = n >> 6;
    for (int w = 0; w < full_words; w++) {
        if (~g_live_bm[w]) { slot = (w << 6) | __builtin_ctzll(~g_live_bm[w]); break; }
    }
    if (slot < 0 && (n & 63)) {
        uint64_t tail_free = ~g_live_bm[full_words] & ((1ull << (n & 63)) - 1);
        if (tail_free) slot = (full_words << 6) | __builtin_ctzll(tail_free);
    }
    if (slot < 0) {
        if (n >= MAX_RANGE) {
            int expected = 0;
            if (atomic_compare_exchange_strong(&g_overflow_logged, &expected, 1)) LOG("[RED] dirty-page tracking ranges are full (%d), pool %p not tracked", MAX_RANGE, mem);
            pthread_mutex_unlock(&g_slot_mu); return;
        }
        slot = n;
        if (!atomic_load_explicit(&g_blk[n >> BLK_SHIFT], memory_order_acquire)) {   // published before g_nr counts the slot (the scans read g_nr first)
            range_t *b = calloc(BLK, sizeof *b); if (!b) die("dirty-page tracking range table allocation failed (block %d)", n >> BLK_SHIFT);
            atomic_store_explicit(&g_blk[n >> BLK_SHIFT], b, memory_order_release);
        }
    }
    atomic_fetch_add(&g_range_epoch, 1);
    { int lv = atomic_fetch_add(&g_live, 1) + 1, pk = atomic_load(&g_live_peak); while (lv > pk && !atomic_compare_exchange_weak(&g_live_peak, &pk, lv)) {} }
    range_t *r = rg(slot);
    while (atomic_load(&r->pins)) sched_yield();   // a reader that found the retired pool live still uses its fields (pin); one in the fault hook may wait out a BUSY page (BUSY_WAIT_MS at most)
    uintptr_t base = (uintptr_t)mem & ~(g_pg - 1), end = ((uintptr_t)mem + size + g_pg - 1) & ~(g_pg - 1);
    size_t np = (end - base) >> g_shift;
    _Atomic uint8_t *state = r->state;
    _Atomic uint64_t *gen = r->gen;
    if (r->cap < np) {
        free((void *)state); free((void *)gen); free((void *)atomic_load(&r->sparse));   // no reader holds them: none is pinned, and a reader pins before it reads the pointers
        state = calloc(np, 1); gen = calloc(np, sizeof *gen);
        if (!state || !gen) die("dirty-page table allocation failed (%zu pages)", np);
        atomic_store(&r->sparse, NULL);   // sized for the old cap
        r->cap = np;
    } else {
        memset((void *)state, 0, np); memset((void *)gen, 0, np * sizeof *gen);
        _Atomic uint8_t *sp = atomic_load(&r->sparse); if (sp) memset((void *)sp, 0, np);
    }
    atomic_store_explicit(&r->base, base, memory_order_relaxed); atomic_store_explicit(&r->end, end, memory_order_relaxed); r->mem = (uintptr_t)mem; r->state = state; r->gen = gen; r->slot = slot;
    atomic_store_explicit(&r->born, atomic_fetch_add(&g_now, 1) + 1, memory_order_relaxed); atomic_fetch_add(&g_now, 1);   // published by the release store of live below; stamps taken from now on are past it
    int shared = 0;
    BKT_FOR_EACH_OVERLAP_LOCKED(base, end, n, i, c, {
        if (i == slot) continue;
        c->shared_n++; shared++;
    });
    r->shared_n = shared;
    g_live_bm[slot >> 6] |= 1ull << (slot & 63);
    bkt_range_add(slot, base, end);
    if (slot == n) atomic_store(&g_nr, n + 1);
    atomic_store_explicit(&r->live, 1, memory_order_release);
    atomic_fetch_add(&g_range_epoch, 1);
    pthread_mutex_unlock(&g_slot_mu);
}
// Pool destruction: first restore still-protected pages to writable (the pool memory may be reused for something else once returned to the game), then mark invalid
void nvn_dirty_remove_range(const void *mem) {
    pthread_mutex_lock(&g_slot_mu);
    range_t *r = NULL; int n = atomic_load(&g_nr);
    uintptr_t maddr = (uintptr_t)mem, b_probe = (maddr & ~(g_pg - 1)) >> BKT_SHIFT;
    BKT_FOR_EACH_SLOT(b_probe, i, {
        if (!r && i < n && live_at(i) && rg(i)->mem == maddr) r = rg(i);   // Match by the pool's exact start: an adjacent pool sharing a page may have the same rounded base
    });
    if (!r) for (int i = 0; i < n && !r; i++) if (live_at(i) && rg(i)->mem == maddr) r = rg(i);
    if (r) {
        uintptr_t base = rb(r), end = re(r); int rslot = r->slot;
        atomic_fetch_add(&g_range_epoch, 1);
        prep_write((void *)base, end - base);
        if (r->shared_n) {
            BKT_FOR_EACH_OVERLAP_LOCKED(base, end, n, i, c, {
                if (c != r) c->shared_n--;
            });
            r->shared_n = 0;
        }
        atomic_store(&r->live, 0);   // seq_cst: against pin (the reuse in add_range reads the pin count)
        bkt_range_del(rslot, base, end);
        g_live_bm[rslot >> 6] &= ~(1ull << (rslot & 63));
        atomic_fetch_sub(&g_live, 1);
        atomic_fetch_add(&g_range_epoch, 1);
    }
    pthread_mutex_unlock(&g_slot_mu);
}
// A zero-copy Metal buffer made while any of its pages is read-only drops every GPU write through it, with no error, even to pages never protected and even once its pages are writable again;
// one made over writable pages keeps working when they are protected later (M4 Pro probe; LEGO Star Wars: The Skywalker Saga's font copies inside its 1.4 GB pool, issue #1591). So the protected
// pages of [addr, addr + len) are opened for the buffer: nvn_dirty_open makes them writable without counting them as written, the buffer is made, and nvn_dirty_close protects them again and
// counts as written only the pages whose bytes changed meanwhile (a write to an open page does not fault, so their hash before and after is what sees it). Counting every opened page as written
// (2d544e0d) read every packaged texture there again, though nothing wrote it: 34 on Ocarina of Time's village walk, 4,038 in its first load on a contributor's build that makes chunks there,
// and storage the GPU drew into lost its content (LEGO's 3D picture went black). A host write to an open page takes it as a protected one (stamped, left writable, not protected again). No protection starts between open and close:
// protection and pool retirement wait meanwhile (g_slot_mu, under which a page cannot become protected); the page-fault path takes no lock and is not held up
typedef struct { range_t *r; uintptr_t p; uint64_t h; } open_pg;
static open_pg *g_open; static size_t g_nopen, g_copen;   // the pages nvn_dirty_open opened, by range and then page; g_slot_mu held
static _Atomic uint64_t g_opened, g_open_changed;
static uint64_t page_hash(const void *page) {   // xxHash64's rounds over a page's four lanes: a change to any word changes it, and changes to several cancel only by chance (2^-64)
    const uint64_t P1 = 0x9E3779B185EBCA87ull, P2 = 0xC2B2AE3D27D4EB4Full, *w = page;
    uint64_t a = P1 + P2, b = P2, c = 0, d = -P1;
    for (size_t i = 0, n = g_pg / 8; i < n; i += 4) {
        a = __builtin_rotateleft64(a + w[i] * P2, 31) * P1; b = __builtin_rotateleft64(b + w[i + 1] * P2, 31) * P1;
        c = __builtin_rotateleft64(c + w[i + 2] * P2, 31) * P1; d = __builtin_rotateleft64(d + w[i + 3] * P2, 31) * P1;
    }
    uint64_t h = __builtin_rotateleft64(a, 1) + __builtin_rotateleft64(b, 7) + __builtin_rotateleft64(c, 12) + __builtin_rotateleft64(d, 18);
    h ^= h >> 33; h *= P2; h ^= h >> 29; h *= P1; return h ^ (h >> 32);
}
static void open_add(range_t *r, uintptr_t p, uint64_t h) {
    if (g_nopen == g_copen) {
        size_t cap = g_copen ? 2 * g_copen : 1024; open_pg *grown = realloc(g_open, cap * sizeof *g_open);
        if (!grown) die("dirty-page tracking: out of memory for %zu open pages", cap);
        g_open = grown; g_copen = cap;
    }
    g_open[g_nopen++] = (open_pg){r, p, h};
}
void nvn_dirty_open(const void *addr, size_t len) {
    pthread_mutex_lock(&g_slot_mu);
    g_nopen = 0;
    uintptr_t a = (uintptr_t)addr, e = a + len; int n = atomic_load(&g_nr);
    // Every range's protected pages are hashed and taken before any page is opened, so each hash is of a read-only page: adjacent pools share their first / last host page, and opening one
    // range's pages before hashing the next let a write to the shared page into that range's first hash, which then matched at the close (the write missed; t_dirty_race open_shared_page).
    // The taken pages stay BUSY meanwhile: a fault or host write on one waits for the open below, and neither holds a BUSY page of its own while it waits
    if (len && e > a) {
        BKT_FOR_EACH_OVERLAP_LOCKED(a, e, n, k, r, {
            uintptr_t lo = a > rb(r) ? a : rb(r), hi = e < re(r) ? e : re(r), p = (lo - rb(r)) >> g_shift, q = (hi - 1 - rb(r)) >> g_shift;
            for (uintptr_t i = p; i <= q; i++) {
                uint8_t st = atomic_load(&r->state[i]);
                if (st == PG_PROT) {
                    uint64_t h = page_hash((const void *)(rb(r) + (i << g_shift)));
                    if (atomic_compare_exchange_strong(&r->state[i], &st, PG_BUSY)) open_add(r, i, h);
                }
                if (st == PG_BUSY) busy_wait(r, i);   // another thread's unprotect: it finishes without taking g_slot_mu or waiting for another page
            }
        });
    }
    for (size_t j = 0; j < g_nopen; ) {
        range_t *r = g_open[j].r; size_t s = j++;
        while (j < g_nopen && g_open[j].r == r && g_open[j].p == g_open[s].p + (j - s)) j++;
        mp(rb(r) + (g_open[s].p << g_shift), (j - s) << g_shift, PROT_READ | PROT_WRITE);
        for (size_t k = s; k < j; k++) atomic_store(&r->state[g_open[k].p], PG_OPEN);
    }
    atomic_fetch_add(&g_opened, g_nopen);
}
void nvn_dirty_close(void) {
    size_t changed = 0;
    if (g_nopen) atomic_fetch_add(&g_prot_begun, 1);
    for (size_t j = 0; j < g_nopen; ) {
        // A run: one range's consecutive pages still open. A page a host write took meanwhile (stamped, left writable) ends the run and is left as it is
        range_t *r = g_open[j].r; size_t s = j;
        for (uint8_t st = PG_OPEN; j < g_nopen && g_open[j].r == r && g_open[j].p == g_open[s].p + (j - s) && atomic_compare_exchange_strong(&r->state[g_open[j].p], &st, PG_BUSY); st = PG_OPEN) j++;
        if (j == s) { j++; continue; }
        mp(rb(r) + (g_open[s].p << g_shift), (j - s) << g_shift, PROT_READ);   // protected again first: a write from here on faults as usual, and the bytes stay as hashed below
        for (size_t k = s; k < j; k++) atomic_store(&r->state[g_open[k].p], PG_PROT);
        for (size_t k = s; k < j; k++)
            if (page_hash((const void *)(rb(r) + (g_open[k].p << g_shift))) != g_open[k].h) { stamp_page(r, g_open[k].p); sparse_note(r, g_open[k].p); changed++; }
    }
    if (g_nopen) atomic_fetch_add(&g_prot_done, 1);
    atomic_fetch_add(&g_open_changed, changed);
    g_nopen = 0;
    pthread_mutex_unlock(&g_slot_mu);
}
void nvn_dirty_open_stats(uint64_t *opened, uint64_t *changed) { *opened = atomic_load(&g_opened); *changed = atomic_load(&g_open_changed); }
// Lock-free: pin the live range containing cur that extends furthest toward end
// (or immediately covers all of [cur, end)).
static range_t *pin_prefix(uintptr_t cur, uintptr_t end) {
    for (int tries = 0; tries < 4; tries++) {
        range_t *best = NULL;
        uintptr_t best_end = 0;
        int n = atomic_load(&g_nr);
        BKT_FOR_EACH_SLOT(cur >> BKT_SHIFT, i, {
            if (i >= n || !live_at(i)) continue;
            range_t *r = rg(i);
            uintptr_t b = rb(r), e = re(r);
            if (cur < b || cur >= e) continue;
            if (e >= end) { best = r; goto prefix_found; }
            if (e > best_end) { best = r; best_end = e; }
        });
prefix_found:
        if (!best) return NULL;
        if (pin(best)) {
            if (cur >= rb(best) && cur < re(best)) return best;
            unpin(best);
        }
    }
    return NULL;
}
int nvn_dirty_tracked(const void *addr, size_t len) {
    uintptr_t a = (uintptr_t)addr;
    if (find_span(a, len)) return 1;
    if (!len) return 0;
    uintptr_t end = a + len;
    if (end < a) return 0;
    for (uintptr_t cur = a; cur < end; ) {
        range_t *r = pin_prefix(cur, end);
        if (!r) return 0;
        uintptr_t next = re(r);
        unpin(r);
        cur = next < end ? next : end;
    }
    return 1;
}
// The tracked range holding [addr, addr+len), as a handle a caller keeps (packaged textures: the scan over every range ran twice per texture lookup). NULL = untracked
const void *nvn_dirty_span(const void *addr, size_t len) { return len ? find_span((uintptr_t)addr, len) : NULL; }
static void mark_sparse_locked(range_t *r, uintptr_t p, uintptr_t q) {
    _Atomic uint8_t *sp = atomic_load(&r->sparse);
    if (!sp) { sp = calloc(r->cap, 1); atomic_store(&r->sparse, sp); }
    if (sp) for (uintptr_t i = p; i <= q; i++) atomic_store(&sp[i], 1);
}
// Set read-only over [lo, hi) within r (caller holds g_slot_mu): mark the pages BUSY first and mark them PROT only after mprotect has landed (for the order and the invariant see the state notes at the top of the file)
static void protect_range_locked(range_t *r, uintptr_t lo, uintptr_t hi, int sparse) {
    uintptr_t base = rb(r), p = (lo - base) >> g_shift, q = (hi - 1 - base) >> g_shift;
    if (sparse) mark_sparse_locked(r, p, q);
    // Consecutive pages are merged into one mprotect (per-page calls reach thousands per frame on the first upload of large textures; character select page startup frame 5: 4888 calls).
    // Pages already PROT / BUSY break the consecutive run: do not protect again, and do not touch pages another thread is changing.
    // A BUSY page is waited out (the run so far is protected first, so none of ours is BUSY meanwhile) and looked at again: an unprotect in progress leaves the page writable
    // with a generation the caller's stamp may cover, so skipped, its later writes never faulted and the texture stayed stale (MacNativeGames a166602)
    atomic_fetch_add(&g_prot_begun, 1);
    uintptr_t run = 0; int open = 0;
    for (uintptr_t i = p; i <= q + 1; i++) {
        uint8_t st = PG_NONE;
        int took = i <= q && atomic_compare_exchange_strong(&r->state[i], &st, PG_BUSY);
        if (took && !open) { run = i; open = 1; }
        if (!took && open) { mp(base + (run << g_shift), (i - run) << g_shift, PROT_READ); for (uintptr_t k = run; k < i; k++) atomic_store(&r->state[k], PG_PROT); open = 0; }
        if (!took && i <= q && st == PG_BUSY && busy_wait(r, i)) i--;   // this page again
    }
    atomic_fetch_add(&g_prot_done, 1);
}
typedef struct { range_t *r; uintptr_t p; } prot_pg;
static prot_pg *g_prot; static size_t g_nprot, g_cprot;   // under g_slot_mu: shared-page entries taken BUSY before a single mprotect
static range_t **g_ov; static size_t g_cov;               // under g_slot_mu: scratch list of ranges overlapping a span
static void prot_add(range_t *r, uintptr_t p) {
    if (g_nprot == g_cprot) {
        size_t cap = g_cprot ? 2 * g_cprot : 1024;
        prot_pg *grown = realloc(g_prot, cap * sizeof *g_prot);
        if (!grown) die("dirty-page tracking: out of memory for %zu protected pages", cap);
        g_prot = grown; g_cprot = cap;
    }
    g_prot[g_nprot++] = (prot_pg){r, p};
}
static void prot_flush(uintptr_t run_lo, uintptr_t run_len) {
    if (!g_nprot) return;
    if (run_len) mp(run_lo, run_len, PROT_READ);
    for (size_t i = 0; i < g_nprot; i++) atomic_store(&g_prot[i].r->state[g_prot[i].p], PG_PROT);
    g_nprot = 0;
}
static void protect_span(const void *addr, size_t len, int sparse) {
    if (!len) return;
    uintptr_t a = (uintptr_t)addr, end = a + len;
    if (end < a) return;
    // Keep each descriptor live through the last mprotect. Retirement restores
    // RW under this same mutex; it must not finish between lookup and PG_BUSY.
    pthread_mutex_lock(&g_slot_mu);
    range_t *r = find_span(a, len);
    if (r && !r->shared_n) {
        protect_range_locked(r, a, end, sparse);
        pthread_mutex_unlock(&g_slot_mu);
        return;
    }
    // Every live range covering any host page of [a, end) must hold PROT so that
    // faults, pre-writes and pool retirements stamp every range and kept handles
    // never read an unstamped sibling range.
    uintptr_t a_pg = a & ~(g_pg - 1), last_pg = (end - 1) & ~(g_pg - 1), hi_pg = last_pg + g_pg;
    size_t nov = 0;
    int n = atomic_load(&g_nr);
    if (hi_pg > a_pg) {
        BKT_FOR_EACH_OVERLAP_LOCKED(a_pg, hi_pg, n, i, c, {
            if (rb(c) >= re(c)) continue;
            if (nov == g_cov) {
                size_t cap = g_cov ? 2 * g_cov : 16;
                range_t **grown = realloc(g_ov, cap * sizeof *g_ov);
                if (!grown) die("dirty-page tracking: out of memory for %zu overlapping ranges", cap);
                g_ov = grown; g_cov = cap;
            }
            g_ov[nov++] = c;
        });
    } else {
        for (int i = 0; i < n; i++) {
            range_t *c = rg(i);
            if (!live_at(i) || rb(c) >= re(c) || rb(c) > last_pg || re(c) <= a_pg) continue;
            if (nov == g_cov) {
                size_t cap = g_cov ? 2 * g_cov : 16;
                range_t **grown = realloc(g_ov, cap * sizeof *g_ov);
                if (!grown) die("dirty-page tracking: out of memory for %zu overlapping ranges", cap);
                g_ov = grown; g_cov = cap;
            }
            g_ov[nov++] = c;
        }
    }
    if (nov == 0) { pthread_mutex_unlock(&g_slot_mu); return; }
    if (nov == 1) {
        uintptr_t lo = a > rb(g_ov[0]) ? a : rb(g_ov[0]), hi = end < re(g_ov[0]) ? end : re(g_ov[0]);
        protect_range_locked(g_ov[0], lo, hi, sparse);
        pthread_mutex_unlock(&g_slot_mu);
        return;
    }
    int has_overlap = 0;
    for (size_t i = 0; i < nov && !has_overlap; i++) {
        uintptr_t lo_i = a_pg > rb(g_ov[i]) ? a_pg : rb(g_ov[i]);
        uintptr_t hi_i = last_pg < re(g_ov[i]) - g_pg ? last_pg : re(g_ov[i]) - g_pg;
        for (size_t j = i + 1; j < nov; j++) {
            uintptr_t lo_j = a_pg > rb(g_ov[j]) ? a_pg : rb(g_ov[j]);
            uintptr_t hi_j = last_pg < re(g_ov[j]) - g_pg ? last_pg : re(g_ov[j]) - g_pg;
            if (lo_i <= hi_j && lo_j <= hi_i) { has_overlap = 1; break; }
        }
    }
    if (!has_overlap) {
        // Contiguous non-overlapping pools (e.g. coalesced sparse physical runs): protect each segment directly.
        for (size_t i = 0; i < nov; i++) {
            uintptr_t lo = a > rb(g_ov[i]) ? a : rb(g_ov[i]), hi = end < re(g_ov[i]) ? end : re(g_ov[i]);
            protect_range_locked(g_ov[i], lo, hi, sparse);
        }
        pthread_mutex_unlock(&g_slot_mu);
        return;
    }
    // Two or more ranges share host pages within [a_pg, last_pg]: take every
    // overlapping range's page to BUSY before issuing PROT_READ so a fault on
    // one range never lands while a sibling range over the same page is NONE.
    if (sparse) {
        for (size_t i = 0; i < nov; i++) {
            uintptr_t cb = rb(g_ov[i]), ce = re(g_ov[i]);
            uintptr_t lo = a_pg > cb ? a_pg : cb, hi = last_pg < ce - g_pg ? last_pg : ce - g_pg;
            mark_sparse_locked(g_ov[i], (lo - cb) >> g_shift, (hi - cb) >> g_shift);
        }
    }
    atomic_fetch_add(&g_prot_begun, 1);
    g_nprot = 0;
    uintptr_t run_lo = 0, run_len = 0;
    for (uintptr_t pg = a_pg; ; pg += g_pg) {
        int took_any = 0;
        for (size_t i = 0; i < nov; i++) {
            range_t *c = g_ov[i];
            uintptr_t cb = rb(c), ce = re(c);
            if (pg < cb || pg >= ce) continue;
            uintptr_t idx = (pg - cb) >> g_shift;
            for (;;) {
                uint8_t st = PG_NONE;
                if (atomic_compare_exchange_strong(&c->state[idx], &st, PG_BUSY)) {
                    prot_add(c, idx);
                    took_any = 1;
                    break;
                }
                if (st != PG_BUSY || !busy_wait(c, idx)) break;
            }
        }
        if (took_any) {
            if (!run_len) { run_lo = pg; run_len = g_pg; }
            else run_len += g_pg;
        } else if (run_len) {
            prot_flush(run_lo, run_len);
            run_len = 0;
        }
        if (pg == last_pg) break;
    }
    if (run_len) prot_flush(run_lo, run_len);
    atomic_fetch_add(&g_prot_done, 1);
    pthread_mutex_unlock(&g_slot_mu);
}
void nvn_dirty_protect(const void *addr, size_t len) { protect_span(addr, len, 0); }
// As nvn_dirty_protect, for the pages behind a placement sparse tile: a write to one of them moves nvn_dirty_sparse_writes, which nothing else moves, so its textures need no look at their tiles
// until one is written (the page table's walk per look is what this replaces; nvn_mtl.m sparse_look)
void nvn_dirty_protect_sparse(const void *addr, size_t len) { protect_span(addr, len, 1); }
uint64_t nvn_dirty_sparse_writes(void) { return atomic_load_explicit(&g_sparse_writes, memory_order_acquire); }
uint64_t nvn_dirty_now(void) { return atomic_load_explicit(&g_now, memory_order_acquire); }
// A GPU blit does not fault on CPU page protection. Keep the protection in place for the next CPU write.
void nvn_dirty_gpu_written(uintptr_t addr, size_t len) {
    if (!len || addr + len < addr) return;
    uintptr_t end_addr = addr + len;
    pthread_mutex_lock(&g_slot_mu);
    int n = atomic_load(&g_nr);
    BKT_FOR_EACH_OVERLAP_LOCKED(addr, end_addr, n, i, r, {
        uintptr_t base = rb(r), end = re(r);
        uintptr_t lo = addr > base ? addr : base, hi = end_addr < end ? end_addr : end;
        if (hi <= lo) continue;
        for (uintptr_t p = (lo - base) >> g_shift; p <= (hi - 1 - base) >> g_shift; p++) {
            // A writable page has no clean reader. A CPU writer that has taken a protected page
            // already publishes its stamp. Serialize with it so the generation cannot move back.
            uint8_t state = PG_PROT;
            if (atomic_compare_exchange_strong(&r->state[p], &state, PG_BUSY)) {
                stamp_page(r, p);
                sparse_note(r, p);
                atomic_store(&r->state[p], PG_PROT);
            }
        }
    });
    pthread_mutex_unlock(&g_slot_mu);
    own_note();   // a copy replayed here is ordered with this submission's texture reads, unlike a concurrent CPU writer
}
void nvn_dirty_touch(void) { atomic_fetch_add(&g_now, 1); }
// As nvn_dirty_since, with the caller's last range kept in *span (rechecked, scanned again only if it no longer holds the span; a slot reused by another pool over the same memory
// holds it too, and a stamp older than that pool's registration then counts as written: born): a packaged texture keeps its handle (the scan over every range ran twice per texture lookup), and a sparse texture's page-table walk (hle_nvn.c vpt_walk) asks once per run of
// physical pages, which mostly lie in one pool, where find_span scans every registered range (about 4,300 in a Mario Kart World race)
static int range_dirty(range_t *r, uintptr_t lo, uintptr_t hi, uint64_t stamp) {
    if (stamp < atomic_load_explicit(&r->born, memory_order_relaxed)) return 1;   // checked before this pool was registered over the memory: what was written there in between left no generation (born)
    uintptr_t base = rb(r), p = (lo - base) >> g_shift, q = (hi - 1 - base) >> g_shift;
    for (uintptr_t i = p; i <= q; i++)
        if (atomic_load(&r->gen[i]) > stamp) return 1;   // The generation of the last write before upload is <= the stamp; any later write must be > the stamp
    return 0;
}
int nvn_dirty_since_cached(const void **span, const void *addr, size_t len, uint64_t stamp) {
    if (!len) return 0;
    uintptr_t a = (uintptr_t)addr, end = a + len;
    if (end < a) return 1;
    range_t *r = pin_span((range_t *)*span, a, len);
    if (r) {
        *span = r;
        int w = range_dirty(r, a, end, stamp);
        unpin(r);
        return w;
    }
    // No single range covers [a, end): step across adjacent registered ranges (e.g. a sparse texture mapped contiguously across physical pools).
    for (uintptr_t cur = a; cur < end; ) {
        r = pin_prefix(cur, end);
        if (!r) { *span = NULL; return 1; }   // When untracked, conservatively treat as dirty: better to upload more than to show stale content
        uintptr_t next = re(r);
        if (next > end) next = end;
        int w = range_dirty(r, cur, next, stamp);
        *span = r;
        unpin(r);
        if (w) return 1;
        cur = next;
    }
    return 0;
}
int nvn_dirty_since_span(const void *span, const void *addr, size_t len, uint64_t stamp) { return nvn_dirty_since_cached(&span, addr, len, stamp); }
int nvn_dirty_since(const void *addr, size_t len, uint64_t stamp) { return nvn_dirty_since_span(NULL, addr, len, stamp); }
// A page counts unless it holds a byte of an excepted range: a write the caller accounts for itself and judges any other write into those pages (none can be told from it by
// the page's generation). nvn_mtl.m's DM_NVN_REUPLOADS line counts with no exception
size_t nvn_dirty_since_except(const void *span, const void *addr, size_t len, uint64_t stamp, const uintptr_t (*ex)[2], int nex, uintptr_t *first) {
    if (!len) return 0;
    uintptr_t a = (uintptr_t)addr; range_t *r = pin_span((range_t *)span, a, len);
    if (!r) return SIZE_MAX;
    uintptr_t p = (a - rb(r)) >> g_shift, q = (a + len - 1 - rb(r)) >> g_shift; size_t n = 0; int before = stamp < atomic_load_explicit(&r->born, memory_order_relaxed);   // every page counts (born)
    for (uintptr_t i = p; i <= q; i++) {
        if (!before && atomic_load(&r->gen[i]) <= stamp) continue;
        uintptr_t lo = rb(r) + (i << g_shift), hi = lo + g_pg; int mine = 0;
        for (int k = 0; k < nex && !mine; k++) mine = ex[k][0] < hi && ex[k][1] > lo;
        if (mine) continue;
        if (!n++ && first) *first = lo < a ? a : lo;
    }
    unpin(r);
    return n;
}
// Diagnostic (DM_NVN_DIRTYCHECK, a write the tracker missed): what it holds for the host page at addr. Each live range over it: its slot, its pool's start, the page's state and
// generation, the clock at the range's registration (born), and whether it is the range the caller kept (span). Then the page's protection as the kernel has it: a page held as
// protected that the kernel has writable lost its protection behind the tracker (a map or protection call over a neighbour's 4 KB page in the same 16 KB host page); one the
// kernel has read-only with a generation no newer than the stamp was changed by a writer that does not fault (the GPU, or another mapping of the same memory)
void nvn_dirty_describe(const void *addr, const void *span, char *out, size_t n) {
    static const char *const st[] = {"none", "prot", "busy", "open"};
    uintptr_t a = (uintptr_t)addr; int k = atomic_load(&g_nr); size_t o = 0; int found = 0;
    if (!n) return;
    out[0] = 0;
    for (int i = 0; i < k && o < n; i++) {
        range_t *r = rg(i);
        if (!live_at(i) || a < rb(r) || a >= re(r) || !pin(r)) continue;
        if (a < rb(r) || a >= re(r)) { unpin(r); continue; }
        uintptr_t p = (a - rb(r)) >> g_shift; uint8_t s = atomic_load(&r->state[p]);
        int w = snprintf(out + o, n - o, "%sslot %d pool %#lx%s %s gen %llu born %llu", found++ ? "; " : "", i, (unsigned long)r->mem, (const void *)r == span ? " (kept)" : "",
                         s < 4 ? st[s] : "?", (unsigned long long)atomic_load(&r->gen[p]), (unsigned long long)atomic_load(&r->born));
        unpin(r);
        if (w > 0) o += (size_t)w;
    }
    if (!found && o < n) { int w = snprintf(out + o, n - o, "no live range"); if (w > 0) o += (size_t)w; }
    vm_address_t va = a & ~(g_pg - 1); vm_size_t vs = 0; vm_region_basic_info_data_64_t bi; mach_msg_type_number_t cnt = VM_REGION_BASIC_INFO_COUNT_64; mach_port_t obj = MACH_PORT_NULL;
    kern_return_t kr = vm_region_64(mach_task_self(), &va, &vs, VM_REGION_BASIC_INFO_64, (vm_region_info_t)&bi, &cnt, &obj);
    if (o < n) {
        if (kr != KERN_SUCCESS || va > (a & ~(g_pg - 1))) snprintf(out + o, n - o, "; kernel: not mapped");
        else snprintf(out + o, n - o, "; kernel: %s%s%s%s", bi.protection & VM_PROT_READ ? "r" : "-", bi.protection & VM_PROT_WRITE ? "w" : "-", bi.shared ? " shared" : "",
                      bi.reserved ? " reserved" : "");
    }
}
void nvn_dirty_slot_stats(int *live, int *used_slots, uint64_t *adds_total) {
    int n = atomic_load(&g_nr), active = 0;
    for (int i = 0; i < n; i++) active += live_at(i) != 0;
    *live = active; *used_slots = n; *adds_total = atomic_load(&g_adds_total);
}
void nvn_dirty_stats(uint64_t *faults, uint64_t *preps) { *faults = atomic_load(&g_faults); *preps = atomic_load(&g_preps); }
void nvn_dirty_mp_stats(uint64_t *calls, uint64_t *pages, uint64_t *ns) {
    static mach_timebase_info_data_t tb; if (!tb.denom) mach_timebase_info(&tb);
    *calls = atomic_load(&g_mp_calls); *pages = atomic_load(&g_mp_pages); *ns = atomic_load(&g_mp_ticks) * tb.numer / tb.denom;
}
