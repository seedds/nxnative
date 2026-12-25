// Write-protect dirty-page tracking for guest memory: pool pages of packaged textures (CPU writes, GPU reads) are set read-only after upload, and as soon as the game writes it faults -> mark dirty, unprotect;
// before use, check the write generation of the covered pages and re-upload if newer than at upload time. NVN semantics: a texture descriptor points to pool memory, and the GPU reads the current content every time
// (measured: the game writes streamed assets into texture storage that is still being sampled, without re-registering).
// Signal handler constraint: the page-fault path uses only atomic operations and mprotect, no allocation, no locks.
#include "nvn_dirty.h"
#include "../../host/dm.h"
#include <stdatomic.h>
#include <pthread.h>
#include <sys/mman.h>
#include <sys/ucontext.h>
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
enum { PG_NONE = 0, PG_PROT = 1, PG_BUSY = 2, PG_OPEN = 3, PG_PUNCHED = 4 };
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
enum { WATCH_SPARSE = 1u << 0, WATCH_SHADOW = 1u << 1 };
typedef struct { _Atomic uintptr_t base, end; uintptr_t mem; _Atomic uint8_t *state; _Atomic uint64_t *gen; _Atomic(_Atomic uint8_t *) watch; size_t cap; _Atomic int live, pins; _Atomic uint64_t born, max_gen, rgen; int shared_n; int big_idx; size_t prot_lo, prot_hi; uint64_t visit_gen; } range_t;   // watch: per-page watch bitmask (WATCH_SPARSE / WATCH_SHADOW); max_gen: highest page generation stamped in this range; rgen: this range's own change/lifetime counter (nvn_dirty_span_gen); shared_n/big_idx/prot_lo/prot_hi/visit_gen: under g_slot_mu
static inline uintptr_t rb(range_t *r) { return atomic_load_explicit(&r->base, memory_order_relaxed); }
static inline uintptr_t re(range_t *r) { return atomic_load_explicit(&r->end, memory_order_relaxed); }
static _Atomic(range_t *) g_blk[NBLK];
static inline range_t *rg(int i) { return &atomic_load_explicit(&g_blk[i >> BLK_SHIFT], memory_order_acquire)[i & (BLK - 1)]; }
static _Atomic int g_nr;
// Lock-free 2-level VA directory over 48-bit user VA space in 2 MiB buckets (blocks/chunks are never freed so signal handlers can traverse without locks).
// Ranges >= BIG_RANGE_THRESH (64 MiB) or outside 48-bit VA go in g_big_slots so small pools stay O(1) to register/retire and every address lookup is O(1).
// Stored slot values are (slot + 1) so zero-initialized memory represents empty entries.
enum {
    VA_BITS = 48,
    VA_CHUNK_SHIFT = 21,
    VA_CHUNK = 1u << VA_CHUNK_SHIFT,
    VA_L1_SHIFT = 13,
    VA_L1_N = 1u << VA_L1_SHIFT,
    VA_L1_MASK = VA_L1_N - 1,
    VA_L0_SHIFT = VA_CHUNK_SHIFT + VA_L1_SHIFT,
    VA_L0_N = 1u << (VA_BITS - VA_L0_SHIFT),
    VA_CHUNK_CAP = 14,
    BIG_RANGE_THRESH = 64u << 20,
    MAX_BIG = 256,
};
typedef struct va_chunk {
    _Atomic(struct va_chunk *) next;
    _Atomic uint32_t slots[VA_CHUNK_CAP];
} va_chunk_t;
typedef struct {
    _Atomic(va_chunk_t *) b[VA_L1_N];
} va_l1_t;
static _Atomic(va_l1_t *) g_va_l0[VA_L0_N];
static _Atomic uint32_t g_big_slots[MAX_BIG];
static _Atomic int g_big_nr;
static _Atomic int g_va_fallback;
static uint64_t g_visit_gen;   // under g_slot_mu
static int g_free_hint;        // under g_slot_mu: lower bound on first non-live slot
static inline int va_in_range(uintptr_t a) { return (a >> VA_BITS) == 0; }
static inline va_chunk_t *va_bucket_head(uintptr_t chunk_idx) {
    uintptr_t l0 = chunk_idx >> VA_L1_SHIFT;
    if (l0 >= VA_L0_N) return NULL;
    va_l1_t *t1 = atomic_load_explicit(&g_va_l0[l0], memory_order_acquire);
    if (!t1) return NULL;
    return atomic_load_explicit(&t1->b[chunk_idx & VA_L1_MASK], memory_order_acquire);
}
static void va_bucket_add_locked(uintptr_t chunk_idx, int slot) {
    uintptr_t l0 = chunk_idx >> VA_L1_SHIFT, l1 = chunk_idx & VA_L1_MASK;
    va_l1_t *t1 = atomic_load_explicit(&g_va_l0[l0], memory_order_relaxed);
    if (!t1) {
        t1 = calloc(1, sizeof *t1);
        if (!t1) die("dirty-page tracking VA L1 allocation failed");
        atomic_store_explicit(&g_va_l0[l0], t1, memory_order_release);
    }
    uint32_t enc = (uint32_t)(slot + 1);
    va_chunk_t *head = atomic_load_explicit(&t1->b[l1], memory_order_relaxed);
    for (va_chunk_t *c = head; c; c = atomic_load_explicit(&c->next, memory_order_relaxed)) {
        for (int k = 0; k < VA_CHUNK_CAP; k++) {
            if (!atomic_load_explicit(&c->slots[k], memory_order_relaxed)) {
                atomic_store_explicit(&c->slots[k], enc, memory_order_release);
                return;
            }
        }
    }
    va_chunk_t *nc = calloc(1, sizeof *nc);
    if (!nc) die("dirty-page tracking VA chunk allocation failed");
    atomic_store_explicit(&nc->next, head, memory_order_relaxed);
    atomic_store_explicit(&nc->slots[0], enc, memory_order_relaxed);
    atomic_store_explicit(&t1->b[l1], nc, memory_order_release);
}
static void va_bucket_del_locked(uintptr_t chunk_idx, int slot) {
    uintptr_t l0 = chunk_idx >> VA_L1_SHIFT, l1 = chunk_idx & VA_L1_MASK;
    va_l1_t *t1 = atomic_load_explicit(&g_va_l0[l0], memory_order_relaxed);
    if (!t1) return;
    uint32_t enc = (uint32_t)(slot + 1);
    for (va_chunk_t *c = atomic_load_explicit(&t1->b[l1], memory_order_relaxed); c; c = atomic_load_explicit(&c->next, memory_order_relaxed)) {
        for (int k = 0; k < VA_CHUNK_CAP; k++) {
            if (atomic_load_explicit(&c->slots[k], memory_order_relaxed) == enc) {
                atomic_store_explicit(&c->slots[k], 0, memory_order_release);
                return;
            }
        }
    }
}
static void va_index_add_locked(int slot, range_t *r, uintptr_t base, uintptr_t end) {
    if (end > base && (end - base) < BIG_RANGE_THRESH && va_in_range(end - 1)) {
        r->big_idx = -1;
        uintptr_t b0 = base >> VA_CHUNK_SHIFT, b1 = (end - 1) >> VA_CHUNK_SHIFT;
        for (uintptr_t b = b0; b <= b1; b++) va_bucket_add_locked(b, slot);
        return;
    }
    int bn = atomic_load_explicit(&g_big_nr, memory_order_relaxed);
    int idx = -1;
    for (int k = 0; k < bn; k++) {
        if (!atomic_load_explicit(&g_big_slots[k], memory_order_relaxed)) { idx = k; break; }
    }
    if (idx < 0 && bn < MAX_BIG) idx = bn;
    if (idx >= 0) {
        r->big_idx = idx;
        atomic_store_explicit(&g_big_slots[idx], (uint32_t)(slot + 1), memory_order_release);
        if (idx == bn) atomic_store_explicit(&g_big_nr, bn + 1, memory_order_release);
    } else {
        r->big_idx = -2;
        atomic_fetch_add_explicit(&g_va_fallback, 1, memory_order_release);
    }
}
static void va_index_del_locked(int slot, range_t *r, uintptr_t base, uintptr_t end) {
    if (r->big_idx == -1) {
        if (end > base) {
            uintptr_t b0 = base >> VA_CHUNK_SHIFT, b1 = (end - 1) >> VA_CHUNK_SHIFT;
            for (uintptr_t b = b0; b <= b1; b++) va_bucket_del_locked(b, slot);
        }
    } else if (r->big_idx >= 0) {
        atomic_store_explicit(&g_big_slots[r->big_idx], 0, memory_order_release);
        r->big_idx = -1;
    } else if (r->big_idx == -2) {
        atomic_fetch_sub_explicit(&g_va_fallback, 1, memory_order_release);
        r->big_idx = -1;
    }
}
static uintptr_t g_pg, g_shift;
static _Atomic uint64_t g_now = 1;
static _Atomic uint64_t g_touches;   // nvn_dirty_touch calls, folded into every range's nvn_dirty_span_gen
static _Atomic uint64_t g_faults, g_preps;
static _Atomic uint64_t g_adds_total;
static _Atomic uint64_t g_punched_live, g_res_epoch;
static int (*g_resurrect_cb)(uintptr_t page_addr, int is_write);
static int (*g_resurrect_range_cb)(uintptr_t page_addr, size_t npages, int is_write);
static int (*g_resurrect_read_cb)(uintptr_t page_addr, size_t max_pages);
static int (*g_reclaim_punch_cb)(uintptr_t lo, size_t len);
void nvn_dirty_set_resurrect_hooks(int (*resurrect_page)(uintptr_t page_addr, int is_write),
                                   int (*reclaim_punch)(uintptr_t lo, size_t len)) {
    g_resurrect_cb = resurrect_page;
    g_reclaim_punch_cb = reclaim_punch;
}
void nvn_dirty_set_resurrect_range_hook(int (*resurrect_range)(uintptr_t page_addr, size_t npages, int is_write)) {
    g_resurrect_range_cb = resurrect_range;
}
void nvn_dirty_set_resurrect_read_hook(int (*read_fault)(uintptr_t page_addr, size_t max_pages)) {
    g_resurrect_read_cb = read_fault;
}
uint64_t nvn_dirty_punched_pages(void) { return atomic_load_explicit(&g_punched_live, memory_order_relaxed); }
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
// skips/waits on the slot, or this reader sees live clear (or set again, with the new pool's fields complete). A relaxed pre-check skips stale kept handles on retired slots without
// bouncing pins. Returns 0, unpinned, when the slot is not live. Usable in the signal handler
static int pin(range_t *r) {
    if (!atomic_load_explicit(&r->live, memory_order_relaxed)) return 0;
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

    if (length > 0 && !atomic_load_explicit(&g_va_fallback, memory_order_acquire) && va_in_range(start)) {
        uintptr_t chunk = start >> VA_CHUNK_SHIFT;
        va_chunk_t *head = va_bucket_head(chunk);
        int bn = atomic_load_explicit(&g_big_nr, memory_order_acquire);
        int best_slot = -1;
        range_t *best_range = NULL;
        uintptr_t best_base = 0, best_limit = 0;
        for (va_chunk_t *c = head; c; c = atomic_load_explicit(&c->next, memory_order_acquire)) {
            for (int k = 0; k < VA_CHUNK_CAP; k++) {
                uint32_t enc = atomic_load_explicit(&c->slots[k], memory_order_acquire);
                if (!enc) continue;
                int slot = (int)(enc - 1);
                if (best_slot >= 0 && slot >= best_slot) continue;
                if (!live_at(slot)) continue;
                range_t *range = rg(slot);
                uintptr_t base = rb(range), limit = re(range);
                if (start >= base && end <= limit) {
                    best_slot = slot; best_range = range; best_base = base; best_limit = limit;
                }
            }
        }
        for (int k = 0; k < bn; k++) {
            uint32_t enc = atomic_load_explicit(&g_big_slots[k], memory_order_acquire);
            if (!enc) continue;
            int slot = (int)(enc - 1);
            if (best_slot >= 0 && slot >= best_slot) continue;
            if (!live_at(slot)) continue;
            range_t *range = rg(slot);
            uintptr_t base = rb(range), limit = re(range);
            if (start >= base && end <= limit) {
                best_slot = slot; best_range = range; best_base = base; best_limit = limit;
            }
        }
        if (!best_range) return NULL;
        if (!(epoch & 1) && atomic_load_explicit(&g_range_epoch, memory_order_acquire) == epoch) {
            uintptr_t b_lo = chunk << VA_CHUNK_SHIFT;
            uintptr_t b_hi = b_lo + VA_CHUNK;
            uintptr_t start_upper_bound = b_hi;
            uintptr_t end_lower_bound = 0;
            int valid = 1;
            for (va_chunk_t *c = head; c && valid; c = atomic_load_explicit(&c->next, memory_order_acquire)) {
                for (int k = 0; k < VA_CHUNK_CAP; k++) {
                    uint32_t enc = atomic_load_explicit(&c->slots[k], memory_order_acquire);
                    if (!enc) continue;
                    int slot = (int)(enc - 1);
                    if (slot >= best_slot || !live_at(slot)) continue;
                    range_t *range = rg(slot);
                    uintptr_t base = rb(range), limit = re(range);
                    if (start < base) { if (base < start_upper_bound) start_upper_bound = base; }
                    else if (end > limit) { if (limit > end_lower_bound) end_lower_bound = limit; }
                    else { valid = 0; break; }
                }
            }
            for (int k = 0; k < bn && valid; k++) {
                uint32_t enc = atomic_load_explicit(&g_big_slots[k], memory_order_acquire);
                if (!enc) continue;
                int slot = (int)(enc - 1);
                if (slot >= best_slot || !live_at(slot)) continue;
                range_t *range = rg(slot);
                uintptr_t base = rb(range), limit = re(range);
                if (start < base) { if (base < start_upper_bound) start_upper_bound = base; }
                else if (end > limit) { if (limit > end_lower_bound) end_lower_bound = limit; }
                else { valid = 0; break; }
            }
            if (valid && atomic_load_explicit(&g_range_epoch, memory_order_acquire) == epoch) {
                recent_spans[next_cache_slot & SPAN_CACHE_MASK] = (cached_span_t){
                    .range = best_range,
                    .base = best_base > b_lo ? best_base : b_lo,
                    .end = best_limit,
                    .start_upper_bound = start_upper_bound,
                    .end_lower_bound = end_lower_bound,
                    .epoch = epoch,
                };
                next_cache_slot++;
            }
        }
        return best_range;
    }

    uintptr_t start_upper_bound = UINTPTR_MAX;
    uintptr_t end_lower_bound = 0;
    int range_count = atomic_load(&g_nr);
    for (int slot = 0; slot < range_count; slot++) {
        range_t *range = rg(slot);
        if (!live_at(slot)) {
            continue;
        }
        uintptr_t base = rb(range);
        uintptr_t limit = re(range);
        if (start < base) {
            // Future hits must keep starting before this excluded range.
            if (base < start_upper_bound) {
                start_upper_bound = base;
            }
            continue;
        }
        if (end > limit) {
            // Future hits must keep ending beyond this excluded range.
            if (limit > end_lower_bound) {
                end_lower_bound = limit;
            }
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
    }
    return NULL;
}
// find_span for a reader outside g_slot_mu: the range pinned (the caller unpins it), trying the caller's kept range first. NULL = untracked, or retired at every try
static range_t *pin_span(range_t *kept, uintptr_t a, size_t len) {
    range_t *r = pin_holding(kept, a, len);
    for (int tries = 0; !r && tries < 4; tries++) { range_t *f = find_span(a, len); if (!f) return NULL; r = pin_holding(f, a, len); }
    return r;
}
// Lock-free, signal-handler-safe ring of host-page-aligned addresses stamped by stamp_page.
// Readers pull exact dirtied pages since their cursor and fall back to a full scan on overflow or an in-flight slot.
enum { DLOG_N = 4096, DLOG_MASK = DLOG_N - 1 };
typedef struct { _Atomic uint64_t seq; _Atomic uintptr_t page; } dlog_ent;
static dlog_ent g_dlog[DLOG_N];
static _Atomic uint64_t g_dlog_head;
static dlog_ent g_sp_dlog[DLOG_N];
static _Atomic uint64_t g_sp_dlog_head;
static void dlog_record_into(dlog_ent *ring, _Atomic uint64_t *head, uintptr_t page) {
    // Release-fetch_add publishes prior r->gen[p] and r->max_gen stores before a reader can observe this ticket in head.
    uint64_t s = atomic_fetch_add_explicit(head, 1, memory_order_release);
    dlog_ent *e = &ring[s & DLOG_MASK];
    atomic_store_explicit(&e->seq, 0, memory_order_relaxed);
    atomic_thread_fence(memory_order_release);
    atomic_store_explicit(&e->page, page, memory_order_relaxed);
    atomic_store_explicit(&e->seq, s + 1, memory_order_release);
}
static void dlog_record(uintptr_t page) { dlog_record_into(g_dlog, &g_dlog_head, page); }
static void sp_dlog_record(uintptr_t page) { dlog_record_into(g_sp_dlog, &g_sp_dlog_head, page); }
uint64_t nvn_dirty_log_now(void) { return atomic_load_explicit(&g_dlog_head, memory_order_acquire); }
uint64_t nvn_dirty_sparse_log_now(void) { return atomic_load_explicit(&g_sp_dlog_head, memory_order_acquire); }
uint64_t nvn_dirty_adds(void) { return atomic_load_explicit(&g_adds_total, memory_order_acquire); }
enum { ADDLOG_N = 64, ADDLOG_MASK = ADDLOG_N - 1 };
static uintptr_t g_add_log[ADDLOG_N][2];   // under g_slot_mu: [base, end) of each nvn_dirty_add_range
static _Atomic uint64_t g_add_log_head;
int nvn_dirty_add_take(uint64_t *cursor, uintptr_t (*ranges)[2], size_t max_ranges) {
    uint64_t cur = *cursor;
    uint64_t head = atomic_load_explicit(&g_add_log_head, memory_order_acquire);
    if (head == cur) return 0;
    pthread_mutex_lock(&g_slot_mu);
    head = atomic_load_explicit(&g_add_log_head, memory_order_acquire);
    if (head == cur) { pthread_mutex_unlock(&g_slot_mu); return 0; }
    if (head - cur > ADDLOG_N || head - cur > max_ranges) {
        *cursor = head;
        pthread_mutex_unlock(&g_slot_mu);
        return -1;
    }
    size_t n = 0;
    for (uint64_t s = cur; s < head; s++) {
        ranges[n][0] = g_add_log[s & ADDLOG_MASK][0];
        ranges[n][1] = g_add_log[s & ADDLOG_MASK][1];
        n++;
    }
    *cursor = head;
    pthread_mutex_unlock(&g_slot_mu);
    return (int)n;
}
static int dlog_take_from(const dlog_ent *ring, _Atomic uint64_t *head_p, uint64_t *cursor, uintptr_t *pages, size_t max_pages) {
    uint64_t cur = *cursor;
    uint64_t head = atomic_load_explicit(head_p, memory_order_acquire);
    if (head == cur) return 0;
    if (head - cur > DLOG_N || head - cur > max_pages) {
        *cursor = head;
        return -1;
    }
    size_t n = 0;
    for (uint64_t s = cur; s < head; s++) {
        const dlog_ent *e = &ring[s & DLOG_MASK];
        uint64_t g1 = atomic_load_explicit(&e->seq, memory_order_acquire);
        if (g1 != s + 1) {
            *cursor = g1 > s + 1 ? atomic_load_explicit(head_p, memory_order_acquire) : s;
            return -1;
        }
        uintptr_t pg = atomic_load_explicit(&e->page, memory_order_relaxed);
        atomic_thread_fence(memory_order_acquire);
        uint64_t g2 = atomic_load_explicit(&e->seq, memory_order_relaxed);
        if (g2 != s + 1) {
            *cursor = g2 > s + 1 ? atomic_load_explicit(head_p, memory_order_acquire) : s;
            return -1;
        }
        pages[n++] = pg;
    }
    *cursor = head;
    return (int)n;
}
int nvn_dirty_log_take(uint64_t *cursor, uintptr_t *pages, size_t max_pages) {
    return dlog_take_from(g_dlog, &g_dlog_head, cursor, pages, max_pages);
}
int nvn_dirty_sparse_log_take(uint64_t *cursor, uintptr_t *pages, size_t max_pages) {
    return dlog_take_from(g_sp_dlog, &g_sp_dlog_head, cursor, pages, max_pages);
}
static void stamp_page(range_t *r, uintptr_t p) {
    uint64_t g = atomic_fetch_add(&g_now, 1) + 1;
    atomic_store(&r->gen[p], g);
    uint64_t mg = atomic_load_explicit(&r->max_gen, memory_order_relaxed);
    while (g > mg && !atomic_compare_exchange_weak_explicit(&r->max_gen, &mg, g, memory_order_release, memory_order_relaxed)) {}
    dlog_record(rb(r) + (p << g_shift));
    // Publish completion after the generation, max_gen and dirty-page log: a checker may have cached "clean" using the incremented clock before the generation store. Both fault and host-write paths
    // must invalidate that cached clock, as the page stays writable until the next upload protects it again.
    atomic_fetch_add(&g_now, 1);
    atomic_fetch_add(&r->rgen, 1);
}
// Writes by the thread that replays submissions (nvn_dirty_own_thread), by fault or as host writes into a tracked range: they are in order with the commands it replays, where a write by any other thread
// races it (nvn_mtl.m looks at a texture's pages once a submission unless this moved). Not the pages nvn_dirty_close finds changed: another thread or the GPU wrote those
static _Atomic(pthread_t) g_own; static _Atomic uint64_t g_own_writes;
static void own_note(void) { pthread_t o = atomic_load_explicit(&g_own, memory_order_relaxed); if (o && pthread_equal(o, pthread_self())) atomic_fetch_add(&g_own_writes, 1); }
void nvn_dirty_own_thread(void) { atomic_store(&g_own, pthread_self()); }
uint64_t nvn_dirty_own_writes(void) { return atomic_load(&g_own_writes); }
static _Atomic uint64_t g_sparse_writes, g_sparse_phys_writes, g_shadow_writes;   // writes to watched pages (WATCH_SPARSE / WATCH_SHADOW)
static void watch_signal(range_t *r, uintptr_t p, int clear) {
    _Atomic uint8_t *w = atomic_load_explicit(&r->watch, memory_order_acquire);
    if (!w) return;
    uint8_t prev = clear ? atomic_exchange_explicit(&w[p], 0, memory_order_acq_rel)
                         : atomic_load_explicit(&w[p], memory_order_acquire);
    if (prev & WATCH_SPARSE) {
        sp_dlog_record(rb(r) + (p << g_shift));
        atomic_fetch_add(&g_sparse_writes, 1);
        atomic_fetch_add(&g_sparse_phys_writes, 1);
    }
    if (prev & WATCH_SHADOW) atomic_fetch_add(&g_shadow_writes, 1);
}
static void watch_note(range_t *r, uintptr_t p) { watch_signal(r, p, 1); }
static void unprotect_page(range_t *r, uintptr_t p) {   // The caller has already changed the state from PROT to BUSY
    mp(rb(r) + (p << g_shift), g_pg, PROT_READ | PROT_WRITE);
    stamp_page(r, p); watch_note(r, p); own_note();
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
static int page_readable(uintptr_t a) {
    vm_address_t pg = a & ~(g_pg - 1), va = pg; vm_size_t vs = 0; vm_region_basic_info_data_64_t bi; mach_msg_type_number_t cnt = VM_REGION_BASIC_INFO_COUNT_64; mach_port_t obj = MACH_PORT_NULL;
    if (vm_region_64(mach_task_self(), &va, &vs, VM_REGION_BASIC_INFO_64, (vm_region_info_t)&bi, &cnt, &obj) != KERN_SUCCESS || va > pg) return 0;
    return (bi.protection & VM_PROT_READ) != 0;
}
static int read_fault_retryable(void *uc, uintptr_t a) {
    if (!page_readable(a)) return 0;
#if defined(__aarch64__)
    if (uc) {
        uint32_t esr = ((const ucontext_t *)uc)->uc_mcontext->__es.__esr;
        uint32_t ec = (esr >> 26) & 0x3fu;
        uint32_t dfsc = esr & 0x3fu;
        // Only retry a Data Abort (EC=0x24) translation/permission fault (DFSC=0x04..0x07 or 0x0c..0x0f);
        // never retry an Instruction Abort (EC=0x20, jumping to non-exec readable data) or alignment/bus fault.
        if (ec != 0x24u || ((dfsc & 0x3cu) != 0x04u && (dfsc & 0x3cu) != 0x0cu)) return 0;
    }
#else
    (void)uc;
#endif
    return 1;
}
static int resurrect_page_at(range_t *r, uintptr_t p, int is_write) {
    if (!g_resurrect_cb) return 0;
    uintptr_t pg_addr = rb(r) + (p << g_shift);
    for (;;) {
        uint8_t st = PG_PUNCHED;
        if (atomic_compare_exchange_strong(&r->state[p], &st, PG_BUSY)) {
            int rc = g_resurrect_cb(pg_addr, is_write);
            if (rc == 0) {
                atomic_fetch_add_explicit(&g_res_epoch, 1, memory_order_release);
                atomic_fetch_sub_explicit(&g_punched_live, 1, memory_order_release);
                if (is_write) {
                    stamp_page(r, p); watch_note(r, p); own_note();
                    atomic_store(&r->state[p], PG_NONE);
                } else {
                    atomic_store(&r->state[p], PG_PROT);
                }
                return 1;
            }
            atomic_store(&r->state[p], PG_PUNCHED);
            return 0;
        }
        if (st == PG_BUSY) {
            if (!busy_wait(r, p)) return 0;
            continue;
        }
        // A read may have restored this page after prep_write saw PG_PUNCHED.
        // The syscall that follows needs a writable, stamped page even if the read won.
        if (is_write && (st == PG_PROT || st == PG_OPEN)) {
            if (!take_page(r, p, &st)) continue;
            unprotect_page(r, p);
            return 1;
        }
        if (!is_write && (st == PG_PROT || st == PG_NONE || st == PG_OPEN)) return 1;
        return 0;
    }
}
static size_t resurrect_pages_run(range_t *r, uintptr_t p, uintptr_t q, int read_fault);
static int fault_handle_page(range_t *r, uintptr_t p, int is_write, int *saw_punched_or_busy) {
    if (!is_write) {
        uint8_t st = atomic_load(&r->state[p]);
        if (st == PG_PROT) return 0;   // keep if (!is_write) return 0 for PG_PROT
        while (st == PG_BUSY) {
            *saw_punched_or_busy = 1;
            if (!busy_wait(r, p)) return 0;
            st = atomic_load(&r->state[p]);
            if (st == PG_PROT || st == PG_NONE || st == PG_OPEN) return 1;
        }
        if (st == PG_PUNCHED) {
            *saw_punched_or_busy = 1;
            // A preceding readable page is only a hint. The worker checks for a sequential
            // read of this exact upload. Never wait for another page while holding this one.
            if (g_resurrect_read_cb && p && atomic_load_explicit(&r->state[p - 1], memory_order_relaxed) == PG_PROT) {
                uintptr_t last = (re(r) - rb(r) - 1) >> g_shift;
                if (resurrect_pages_run(r, p, last, 1)) return 1;
                // A concurrent fault may have claimed p first, or a larger remap failed.
            }
            return resurrect_page_at(r, p, 0);
        }
        return 0;
    }
    for (;;) {
        if (release_page(r, p, &g_faults)) return 1;
        uint8_t st = atomic_load(&r->state[p]);
        if (st == PG_PUNCHED) {
            *saw_punched_or_busy = 1;
            if (resurrect_page_at(r, p, 1)) { atomic_fetch_add(&g_faults, 1); return 1; }
            st = atomic_load(&r->state[p]);
            if (st == PG_PROT || st == PG_OPEN) continue;
            return 0;
        }
        if (st != PG_BUSY) return 0;
    }
}
// A write that faulted on a protected page may be handled only after a pool over it was retired: nvn_dirty_remove_range makes the pages writable, then drops the range, and the
// scan then found no range to claim the fault, so the crash handler stopped the host on a write that was the tracker's (t_dirty_reuse). So a fault no range claims is re-executed
// when the page is writable by now; and when it is not, but a protection change of this module ran during the scan (a pool registered over the page and protected it, say),
// the scan runs again. Only a scan and look with no change of this module during them hands the fault on as not ours (the next hook, or the crash path)
static int on_fault_slot(int slot, uintptr_t a, int is_write, int *saw_pb, int *in_range) {
    range_t *r = rg(slot);
    if (a < rb(r) || a >= re(r)) return 0;
    *in_range = 1;
    if (!live_at(slot) || !pin(r)) return 0;
    int ours = 0;
    if (a >= rb(r) && a < re(r)) ours = fault_handle_page(r, (a - rb(r)) >> g_shift, is_write, saw_pb);
    unpin(r);
    return ours;
}
static int on_fault(void *addr, int is_write, void *uc) {
    uintptr_t a = (uintptr_t)addr;
    if (!is_write && !atomic_load_explicit(&g_punched_live, memory_order_acquire) && !atomic_load_explicit(&g_res_epoch, memory_order_acquire))
        return 0;
    int claimed = 0;
    for (int tries = 0; tries < 1000; tries++) {
        uint64_t done = atomic_load(&g_mp_done), pdone = atomic_load(&g_prot_done);
        uint64_t rdone = atomic_load_explicit(&g_res_epoch, memory_order_acquire);
        int ours = 0, saw_pb = 0, in_range = 0;
        if (!atomic_load_explicit(&g_va_fallback, memory_order_acquire) && va_in_range(a)) {
            // Every range sharing the page must be released: a host page lies within one 2 MiB bucket, plus any >=64 MiB range in g_big_slots.
            for (va_chunk_t *c = va_bucket_head(a >> VA_CHUNK_SHIFT); c; c = atomic_load_explicit(&c->next, memory_order_acquire)) {
                for (int k = 0; k < VA_CHUNK_CAP; k++) {
                    uint32_t enc = atomic_load_explicit(&c->slots[k], memory_order_acquire);
                    if (enc) ours |= on_fault_slot((int)(enc - 1), a, is_write, &saw_pb, &in_range);
                }
            }
            int bn = atomic_load_explicit(&g_big_nr, memory_order_acquire);
            for (int k = 0; k < bn; k++) {
                uint32_t enc = atomic_load_explicit(&g_big_slots[k], memory_order_acquire);
                if (enc) ours |= on_fault_slot((int)(enc - 1), a, is_write, &saw_pb, &in_range);
            }
            if (!ours && !in_range && !is_write) {
                int n = atomic_load(&g_nr);
                for (int i = 0; i < n; i++) {
                    range_t *r = rg(i);
                    if (a >= rb(r) && a < re(r)) { in_range = 1; break; }
                }
            }
        } else {
            int n = atomic_load(&g_nr);
            for (int i = 0; i < n; i++) ours |= on_fault_slot(i, a, is_write, &saw_pb, &in_range);
        }
        if (ours) {
            claimed = 1;
            if (is_write && atomic_load(&g_prot_begun) != pdone) continue;   // a concurrent protect ran during the scan and may have marked an earlier overlapping range PROT before our mp(RW) landed
            return 1;
        }
        if (claimed) return 1;
        // Another thread may have already resurrected the punched page (or retired its pool) before this thread entered on_fault;
        // mirror the write path's page_writable(a) check for read Data Aborts inside a tracked range (or concurrent with resurrection).
        if (is_write ? page_writable(a) : ((in_range || saw_pb || atomic_load_explicit(&g_res_epoch, memory_order_acquire) != rdone) && read_fault_retryable(uc, a))) return 1;
        if (atomic_load(&g_mp_begun) == done && atomic_load_explicit(&g_res_epoch, memory_order_acquire) == rdone) return 0;   // none begun since the scan began, none in flight then: the page's protection is not this module's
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
            for (uintptr_t k = run; k < i; k++) { stamp_page(r, k); watch_note(r, k); atomic_store(&r->state[k], PG_NONE); }
            if (count) atomic_fetch_add(count, i - run);
            any = 1; open = 0;
        }
        if (i <= q && st == PG_BUSY) {
            if (!busy_wait(r, i)) continue;
            uint8_t nst = atomic_load(&r->state[i]);
            if (nst == PG_PUNCHED) {
                if (resurrect_page_at(r, i, 1)) { if (count) atomic_fetch_add(count, 1); any = 1; }
            } else {
                any |= release_page(r, i, count);
            }
        } else if (i <= q && st == PG_PUNCHED) {
            if (resurrect_page_at(r, i, 1)) { if (count) atomic_fetch_add(count, 1); any = 1; }
        }
    }
    return any;
}
static int prep_write_slot(int slot, uintptr_t a, uintptr_t e, int *in) {
    range_t *r = rg(slot);
    if (!live_at(slot) || e <= rb(r) || a >= re(r) || !pin(r)) return 0;
    uintptr_t base = rb(r), end = re(r);   // pinned: these hold until the unpin
    int released = 0;
    if (e > base && a < end) {
        uintptr_t lo = a > base ? a : base, hi = e < end ? e : end; *in = 1;
        released = release_pages(r, (lo - base) >> g_shift, (hi - 1 - base) >> g_shift, &g_preps);
    }
    unpin(r);
    return released;
}
static void prep_write(void *addr, size_t len) {
    uintptr_t a = (uintptr_t)addr, e = a + len; int in = 0;
    if (!len || e < a) return;
    for (int tries = 0; tries < 1000; tries++) {
        uint64_t pdone = atomic_load(&g_prot_done);
        int n = atomic_load(&g_nr), released = 0;
        uintptr_t b0 = a >> VA_CHUNK_SHIFT, b1 = (e - 1) >> VA_CHUNK_SHIFT;
        if (!atomic_load_explicit(&g_va_fallback, memory_order_acquire) && va_in_range(e - 1) && (b1 - b0) <= (uintptr_t)n) {
            for (uintptr_t b = b0; b <= b1; b++) {
                va_chunk_t *c = va_bucket_head(b);
                if (!c) continue;
                uintptr_t blo = b << VA_CHUNK_SHIFT, bhi = blo + VA_CHUNK;
                uintptr_t ca = a > blo ? a : blo, ce = e < bhi ? e : bhi;
                for (; c; c = atomic_load_explicit(&c->next, memory_order_acquire)) {
                    for (int k = 0; k < VA_CHUNK_CAP; k++) {
                        uint32_t enc = atomic_load_explicit(&c->slots[k], memory_order_acquire);
                        if (enc) released |= prep_write_slot((int)(enc - 1), ca, ce, &in);
                    }
                }
            }
            int bn = atomic_load_explicit(&g_big_nr, memory_order_acquire);
            for (int k = 0; k < bn; k++) {
                uint32_t enc = atomic_load_explicit(&g_big_slots[k], memory_order_acquire);
                if (enc) released |= prep_write_slot((int)(enc - 1), a, e, &in);
            }
        } else {
            for (int i = 0; i < n; i++) released |= prep_write_slot(i, a, e, &in);
        }
        if (!released || atomic_load(&g_prot_begun) == pdone) break;
    }
    if (in) own_note();   // whatever its pages' state: one another thread wrote first is writable already
}
static size_t resurrect_pages_run(range_t *r, uintptr_t p, uintptr_t q, int read_fault) {
    if (!read_fault && !g_resurrect_range_cb) return resurrect_page_at(r, p, 0) ? 1u : 0u;
    enum { RUN_MAX = 256 };
    uintptr_t limit = p + (read_fault ? NVN_DIRTY_READ_WINDOW : RUN_MAX) - 1;
    if (limit > q) limit = q;
    size_t n = 0;
    for (uintptr_t i = p; i <= limit; i++) {
        uint8_t st = PG_PUNCHED;
        if (!atomic_compare_exchange_strong(&r->state[i], &st, PG_BUSY)) break;
        n++;
    }
    // The first page may have joined another reader's speculative suffix since
    // prep_read saw it punched. Wait for that reader to map it or give it back.
    if (!n) return !read_fault && resurrect_page_at(r, p, 0) ? 1u : 0u;
    uintptr_t pg_addr = rb(r) + (p << g_shift);
    int done = read_fault ? g_resurrect_read_cb(pg_addr, n) : g_resurrect_range_cb(pg_addr, n, 0);
    if (done < 0) done = 0;
    if ((size_t)done > n) done = (int)n;
    if (done > 0) {
        // A second fault may be in flight on the last punched page. Publish the retry
        // epoch before the live count can reach zero, and PROT only after the remap.
        atomic_fetch_add_explicit(&g_res_epoch, 1, memory_order_release);
        atomic_fetch_sub_explicit(&g_punched_live, (uint64_t)done, memory_order_release);
        for (size_t i = 0; i < (size_t)done; i++) atomic_store(&r->state[p + i], PG_PROT);
    }
    for (size_t i = (size_t)done; i < n; i++) atomic_store(&r->state[p + i], PG_PUNCHED);
    return (size_t)done;
}
static void prep_read(const void *addr, size_t len) {
    if (!len || !g_resurrect_cb || !atomic_load_explicit(&g_punched_live, memory_order_acquire)) return;
    uintptr_t a = (uintptr_t)addr, e = len <= UINTPTR_MAX - a ? a + len : UINTPTR_MAX;
    for (int tries = 0; tries < 1000; tries++) {
        uint64_t rdone = atomic_load_explicit(&g_res_epoch, memory_order_acquire);
        int n = atomic_load(&g_nr), acted = 0;
        for (int i = 0; i < n; i++) {
            range_t *r = rg(i);
            if (!live_at(i) || e <= rb(r) || a >= re(r) || !pin(r)) continue;
            uintptr_t base = rb(r), end = re(r);
            if (e > base && a < end) {
                uintptr_t lo = a > base ? a : base, hi = e < end ? e : end;
                uintptr_t p = (lo - base) >> g_shift, q = (hi - 1 - base) >> g_shift;
                for (uintptr_t k = p; k <= q; ) {
                    uint8_t st = atomic_load(&r->state[k]);
                    if (st == PG_BUSY && busy_wait(r, k)) continue;
                    if (st == PG_PUNCHED) {
                        size_t done = resurrect_pages_run(r, k, q, 0);
                        if (done) { acted = 1; k += done; continue; }
                    }
                    k++;
                }
            }
            unpin(r);
        }
        if (!acted && atomic_load_explicit(&g_res_epoch, memory_order_acquire) == rdone) break;
    }
}

// Page geometry, the timebase and both hooks are set when the host loads, on one thread before main: every pool registration, fault and host pre-write sees them complete.
// They were set by the first nvn_dirty_add_range behind a plain flag, published before the geometry and the hooks and with no lock: a pool registered on another thread
// at that moment could get zero geometry or return before the hooks existed, and a host write into guest memory (hle_fs.c reading a file on a game thread) read crash.c's
// hook table while it grew (PR #2225). With no pool registered the hooks scan an empty table, so a game that never makes one pays nothing for them
__attribute__((constructor)) static void dirty_init(void) {
    g_pg = (uintptr_t)getpagesize(); g_shift = __builtin_ctzl(g_pg); mach_timebase_info(&g_tb);
    dm_fault_hook_register(on_fault); dm_guest_write_prep_register(prep_write); dm_guest_read_prep_register(prep_read);
}

// Visit every live range overlapping [lo, hi) once (caller holds g_slot_mu).
typedef void (*va_visit_fn)(int slot, range_t *r, void *ctx);
static void va_for_each_overlap_locked(uintptr_t lo, uintptr_t hi, va_visit_fn fn, void *ctx) {
    if (hi <= lo) return;
    int n = atomic_load(&g_nr);
    uintptr_t b0 = lo >> VA_CHUNK_SHIFT, b1 = (hi - 1) >> VA_CHUNK_SHIFT;
    if (!atomic_load_explicit(&g_va_fallback, memory_order_relaxed) && va_in_range(hi - 1) && (b1 - b0) <= (uintptr_t)n) {
        uint64_t vg = ++g_visit_gen;
        for (uintptr_t b = b0; b <= b1; b++) {
            for (va_chunk_t *c = va_bucket_head(b); c; c = atomic_load_explicit(&c->next, memory_order_relaxed)) {
                for (int k = 0; k < VA_CHUNK_CAP; k++) {
                    uint32_t enc = atomic_load_explicit(&c->slots[k], memory_order_relaxed);
                    if (!enc) continue;
                    int slot = (int)(enc - 1);
                    if (!live_at(slot)) continue;
                    range_t *r = rg(slot);
                    if (r->visit_gen == vg) continue;
                    r->visit_gen = vg;
                    if (rb(r) < hi && re(r) > lo) fn(slot, r, ctx);
                }
            }
        }
        int bn = atomic_load_explicit(&g_big_nr, memory_order_relaxed);
        for (int k = 0; k < bn; k++) {
            uint32_t enc = atomic_load_explicit(&g_big_slots[k], memory_order_relaxed);
            if (!enc) continue;
            int slot = (int)(enc - 1);
            if (!live_at(slot)) continue;
            range_t *r = rg(slot);
            if (r->visit_gen == vg) continue;
            r->visit_gen = vg;
            if (rb(r) < hi && re(r) > lo) fn(slot, r, ctx);
        }
        return;
    }
    for (int i = 0; i < n; i++) {
        if (!live_at(i)) continue;
        range_t *r = rg(i);
        if (rb(r) < hi && re(r) > lo) fn(i, r, ctx);
    }
}
static void add_shared_cb(int slot, range_t *c, void *ctx) {
    (void)slot;
    int *shared = ctx;
    c->shared_n++;
    (*shared)++;
}
static void rem_shared_cb(int slot, range_t *c, void *ctx) {
    (void)slot;
    if (c != ctx) c->shared_n--;
}

void nvn_dirty_add_range(const void *mem, size_t size) {
    atomic_fetch_add(&g_adds_total, 1);
    pthread_mutex_lock(&g_slot_mu);
    int n = atomic_load(&g_nr);
    int slot = -1, pinned_slot = -1;
    for (int i = g_free_hint; i < n; i++) {
        if (live_at(i)) continue;
        if (!atomic_load(&rg(i)->pins)) { slot = i; break; }
        if (pinned_slot < 0) pinned_slot = i;
    }
    if (slot < 0 && n >= MAX_RANGE) slot = pinned_slot;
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
    g_free_hint = (pinned_slot >= 0 && pinned_slot < slot) ? pinned_slot : slot + 1;
    atomic_fetch_add(&g_range_epoch, 1);
    { int lv = atomic_fetch_add(&g_live, 1) + 1, pk = atomic_load(&g_live_peak); while (lv > pk && !atomic_compare_exchange_weak(&g_live_peak, &pk, lv)) {} }
    range_t *r = rg(slot);
    while (atomic_load(&r->pins)) sched_yield();   // a reader that found the retired pool live still uses its fields (pin); one in the fault hook may wait out a BUSY page (BUSY_WAIT_MS at most)
    uintptr_t base = (uintptr_t)mem & ~(g_pg - 1), end = ((uintptr_t)mem + size + g_pg - 1) & ~(g_pg - 1);
    size_t np = (end - base) >> g_shift;
    _Atomic uint8_t *state = r->state;
    _Atomic uint64_t *gen = r->gen;
    if (r->cap < np) {
        free((void *)state); free((void *)gen); free((void *)atomic_load(&r->watch));   // no reader holds them: none is pinned, and a reader pins before it reads the pointers
        state = calloc(np, 1); gen = calloc(np, sizeof *gen);
        if (!state || !gen) die("dirty-page table allocation failed (%zu pages)", np);
        atomic_store(&r->watch, NULL);   // sized for the old cap
        r->cap = np;
    } else {
        memset((void *)state, 0, np); memset((void *)gen, 0, np * sizeof *gen);
        _Atomic uint8_t *w = atomic_load(&r->watch); if (w) memset((void *)w, 0, np);
    }
    atomic_store_explicit(&r->end, 0, memory_order_relaxed);
    atomic_store_explicit(&r->base, base, memory_order_relaxed); atomic_store_explicit(&r->end, end, memory_order_release); r->mem = (uintptr_t)mem; r->state = state; r->gen = gen;
    r->prot_lo = SIZE_MAX; r->prot_hi = 0; r->visit_gen = 0;
    atomic_store_explicit(&r->max_gen, 0, memory_order_relaxed);
    atomic_store_explicit(&r->born, atomic_fetch_add(&g_now, 1) + 1, memory_order_relaxed); atomic_fetch_add(&g_now, 1); atomic_fetch_add(&r->rgen, 1);   // published by the release store of live below; stamps taken from now on are past it
    int shared = 0;
    va_for_each_overlap_locked(base, end, add_shared_cb, &shared);
    r->shared_n = shared;
    va_index_add_locked(slot, r, base, end);
    if (slot == n) atomic_store(&g_nr, n + 1);
    atomic_store_explicit(&r->live, 1, memory_order_release);
    atomic_fetch_add(&g_range_epoch, 1);
    uint64_t as = atomic_load_explicit(&g_add_log_head, memory_order_relaxed);
    g_add_log[as & ADDLOG_MASK][0] = base;
    g_add_log[as & ADDLOG_MASK][1] = end;
    atomic_store_explicit(&g_add_log_head, as + 1, memory_order_release);
    pthread_mutex_unlock(&g_slot_mu);
}
// Pool destruction: first restore still-protected pages to writable (the pool memory may be reused for something else once returned to the game), then mark invalid
void nvn_dirty_remove_range(const void *mem) {
    pthread_mutex_lock(&g_slot_mu);
    range_t *r = NULL; int rslot = -1;
    uintptr_t m = (uintptr_t)mem;
    if (!atomic_load_explicit(&g_va_fallback, memory_order_relaxed) && va_in_range(m)) {
        for (va_chunk_t *c = va_bucket_head(m >> VA_CHUNK_SHIFT); c && !r; c = atomic_load_explicit(&c->next, memory_order_relaxed)) {
            for (int k = 0; k < VA_CHUNK_CAP; k++) {
                uint32_t enc = atomic_load_explicit(&c->slots[k], memory_order_relaxed);
                if (!enc) continue;
                int slot = (int)(enc - 1);
                if (live_at(slot) && rg(slot)->mem == m) { r = rg(slot); rslot = slot; break; }
            }
        }
        int bn = atomic_load_explicit(&g_big_nr, memory_order_relaxed);
        for (int k = 0; k < bn && !r; k++) {
            uint32_t enc = atomic_load_explicit(&g_big_slots[k], memory_order_relaxed);
            if (!enc) continue;
            int slot = (int)(enc - 1);
            if (live_at(slot) && rg(slot)->mem == m) { r = rg(slot); rslot = slot; break; }
        }
    }
    if (!r) {
        int n = atomic_load(&g_nr);
        for (int i = 0; i < n && !r; i++) if (live_at(i) && rg(i)->mem == m) { r = rg(i); rslot = i; }   // Match by the pool's exact start: an adjacent pool sharing a page may have the same rounded base
    }
    if (r) {
        uintptr_t base = rb(r), end = re(r);
        atomic_fetch_add(&g_range_epoch, 1);
        size_t np = (end - base) >> g_shift;
        for (size_t i = 0; i < np; ) {
            uint8_t st = atomic_load(&r->state[i]);
            if (st == PG_BUSY) { busy_wait(r, i); continue; }
            if (st != PG_PUNCHED) { i++; continue; }
            size_t run = i;
            while (i < np) {
                uint8_t expect = PG_PUNCHED;
                if (!atomic_compare_exchange_strong(&r->state[i], &expect, PG_BUSY)) break;
                i++;
            }
            if (i > run) {
                mp(base + (run << g_shift), (i - run) << g_shift, PROT_READ | PROT_WRITE);
                atomic_fetch_sub_explicit(&g_punched_live, i - run, memory_order_relaxed);
                atomic_fetch_add_explicit(&g_res_epoch, 1, memory_order_release);
                for (size_t k = run; k < i; k++) atomic_store(&r->state[k], PG_NONE);
            }
        }
        prep_write((void *)base, end - base);
        if (r->shared_n) {
            va_for_each_overlap_locked(base, end, rem_shared_cb, r);
            r->shared_n = 0;
        }
        atomic_store(&r->live, 0);   // seq_cst: against pin (the reuse in add_range reads the pin count)
        va_index_del_locked(rslot, r, base, end);
        if (rslot < g_free_hint) g_free_hint = rslot;
        atomic_fetch_add(&r->rgen, 1);   // invalidate cached per-range generations pointing at this slot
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
typedef struct { uintptr_t a, e; } span_ctx_t;
static void open_range_cb(int slot, range_t *r, void *ctx) {
    (void)slot;
    if (r->prot_lo >= r->prot_hi) return;
    const span_ctx_t *sc = ctx;
    uintptr_t base = rb(r), end = re(r);
    uintptr_t lo = sc->a > base ? sc->a : base, hi = sc->e < end ? sc->e : end;
    uintptr_t p = (lo - base) >> g_shift, q = (hi - 1 - base) >> g_shift;
    if (p < r->prot_lo) p = r->prot_lo;
    if (q >= r->prot_hi) q = r->prot_hi - 1;
    if (p > q) return;
    for (uintptr_t i = p; i <= q; i++) {
        uint8_t st = atomic_load_explicit(&r->state[i], memory_order_acquire);
        if (st == PG_NONE) continue;
        if (st == PG_PROT) {
            uint64_t h = page_hash((const void *)(base + (i << g_shift)));
            if (atomic_compare_exchange_strong(&r->state[i], &st, PG_BUSY)) open_add(r, i, h);
        }
        if (st == PG_BUSY) busy_wait(r, i);   // another thread's unprotect: it finishes without taking g_slot_mu or waiting for another page
    }
}
typedef struct { uintptr_t a, e, punched_pg; } open_punched_ctx_t;
static void open_punched_cb(int slot, range_t *r, void *ctx) {
    (void)slot;
    open_punched_ctx_t *pc = ctx;
    if (pc->punched_pg) return;
    uintptr_t base = rb(r), end = re(r);
    uintptr_t lo = pc->a > base ? pc->a : base, hi = pc->e < end ? pc->e : end;
    if (lo >= hi) return;
    uintptr_t p = (lo - base) >> g_shift, q = (hi - 1 - base) >> g_shift;
    for (uintptr_t i = p; i <= q; i++) {
        uint8_t st = atomic_load(&r->state[i]);
        if (st == PG_BUSY) { busy_wait(r, i); st = atomic_load(&r->state[i]); }
        if (st == PG_PUNCHED) { pc->punched_pg = base + (i << g_shift); return; }
    }
}
void nvn_dirty_open(const void *addr, size_t len) {
    prep_read(addr, len);
    uintptr_t a = (uintptr_t)addr, e = a + len;
    for (;;) {
        pthread_mutex_lock(&g_slot_mu);
        g_nopen = 0;
        if (len && e > a && atomic_load_explicit(&g_punched_live, memory_order_acquire)) {
            open_punched_ctx_t pc = {a, e, 0};
            va_for_each_overlap_locked(a, e, open_punched_cb, &pc);
            if (pc.punched_pg) {
                pthread_mutex_unlock(&g_slot_mu);
                prep_read((const void *)pc.punched_pg, e > pc.punched_pg ? (size_t)(e - pc.punched_pg) : g_pg);
                continue;
            }
        }
        // Every range's protected pages are hashed and taken before any page is opened, so each hash is of a read-only page: adjacent pools share their first / last host page, and opening one
        // range's pages before hashing the next let a write to the shared page into that range's first hash, which then matched at the close (the write missed; t_dirty_race open_shared_page).
        // The taken pages stay BUSY meanwhile: a fault or host write on one waits for the open below, and neither holds a BUSY page of its own while it waits
        if (len && e > a) {
            span_ctx_t sc = {a, e};
            va_for_each_overlap_locked(a, e, open_range_cb, &sc);
        }
        break;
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
            if (page_hash((const void *)(rb(r) + (g_open[k].p << g_shift))) != g_open[k].h) { stamp_page(r, g_open[k].p); watch_signal(r, g_open[k].p, 0); changed++; }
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
        if (!atomic_load_explicit(&g_va_fallback, memory_order_acquire) && va_in_range(cur)) {
            for (va_chunk_t *c = va_bucket_head(cur >> VA_CHUNK_SHIFT); c; c = atomic_load_explicit(&c->next, memory_order_acquire)) {
                for (int k = 0; k < VA_CHUNK_CAP; k++) {
                    uint32_t enc = atomic_load_explicit(&c->slots[k], memory_order_acquire);
                    if (!enc) continue;
                    int slot = (int)(enc - 1);
                    if (!live_at(slot)) continue;
                    range_t *r = rg(slot);
                    uintptr_t b = rb(r), e = re(r);
                    if (cur < b || cur >= e) continue;
                    if (e >= end) { best = r; best_end = e; break; }
                    if (e > best_end) { best = r; best_end = e; }
                }
                if (best && best_end >= end) break;
            }
            if (!(best && best_end >= end)) {
                int bn = atomic_load_explicit(&g_big_nr, memory_order_acquire);
                for (int k = 0; k < bn; k++) {
                    uint32_t enc = atomic_load_explicit(&g_big_slots[k], memory_order_acquire);
                    if (!enc) continue;
                    int slot = (int)(enc - 1);
                    if (!live_at(slot)) continue;
                    range_t *r = rg(slot);
                    uintptr_t b = rb(r), e = re(r);
                    if (cur < b || cur >= e) continue;
                    if (e >= end) { best = r; break; }
                    if (e > best_end) { best = r; best_end = e; }
                }
            }
        } else {
            int n = atomic_load(&g_nr);
            for (int i = 0; i < n; i++) {
                range_t *r = rg(i);
                if (!live_at(i)) continue;
                uintptr_t b = rb(r), e = re(r);
                if (cur < b || cur >= e) continue;
                if (e >= end) { best = r; break; }
                if (e > best_end) { best = r; best_end = e; }
            }
        }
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
static void mark_watch_locked(range_t *r, uintptr_t p, uintptr_t q, uint8_t bits) {
    _Atomic uint8_t *w = atomic_load(&r->watch);
    if (!w) { w = calloc(r->cap, 1); atomic_store_explicit(&r->watch, w, memory_order_release); }
    if (w) for (uintptr_t i = p; i <= q; i++) atomic_fetch_or_explicit(&w[i], bits, memory_order_release);
}
// Set read-only over [lo, hi) within r (caller holds g_slot_mu): mark the pages BUSY first and mark them PROT only after mprotect has landed (for the order and the invariant see the state notes at the top of the file)
static void protect_range_locked(range_t *r, uintptr_t lo, uintptr_t hi, uint8_t watch) {
    uintptr_t base = rb(r), p = (lo - base) >> g_shift, q = (hi - 1 - base) >> g_shift;
    if (p < r->prot_lo) r->prot_lo = p;
    if (q + 1 > r->prot_hi) r->prot_hi = q + 1;
    if (watch) mark_watch_locked(r, p, q, watch);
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
        if (!took && open) {
            mp(base + (run << g_shift), (i - run) << g_shift, PROT_READ);
            if (watch) mark_watch_locked(r, run, i - 1, watch);
            for (uintptr_t k = run; k < i; k++) atomic_store(&r->state[k], PG_PROT);
            open = 0;
        }
        if (!took && i <= q && st == PG_BUSY && busy_wait(r, i)) i--;   // this page again
    }
    atomic_fetch_add(&g_prot_done, 1);
}
typedef struct { range_t *r; uintptr_t p; } prot_pg;
static prot_pg *g_prot; static size_t g_nprot, g_cprot;   // under g_slot_mu: shared-page entries taken BUSY before a single mprotect
static range_t **g_ov; static size_t g_cov;               // under g_slot_mu: scratch list of ranges overlapping a span
static void prot_add(range_t *r, uintptr_t p) {
    if (p < r->prot_lo) r->prot_lo = p;
    if (p + 1 > r->prot_hi) r->prot_hi = p + 1;
    if (g_nprot == g_cprot) {
        size_t cap = g_cprot ? 2 * g_cprot : 1024;
        prot_pg *grown = realloc(g_prot, cap * sizeof *g_prot);
        if (!grown) die("dirty-page tracking: out of memory for %zu protected pages", cap);
        g_prot = grown; g_cprot = cap;
    }
    g_prot[g_nprot++] = (prot_pg){r, p};
}
static void collect_ov_cb(int slot, range_t *c, void *ctx) {
    (void)slot;
    size_t *nov = ctx;
    if (*nov == g_cov) {
        size_t cap = g_cov ? 2 * g_cov : 16;
        range_t **grown = realloc(g_ov, cap * sizeof *g_ov);
        if (!grown) die("dirty-page tracking: out of memory for %zu overlapping ranges", cap);
        g_ov = grown; g_cov = cap;
    }
    g_ov[(*nov)++] = c;
}
static void prot_flush(uintptr_t run_lo, uintptr_t run_len, uint8_t watch) {
    if (!g_nprot) return;
    if (run_len) mp(run_lo, run_len, PROT_READ);
    if (watch) for (size_t i = 0; i < g_nprot; i++) mark_watch_locked(g_prot[i].r, g_prot[i].p, g_prot[i].p, watch);
    for (size_t i = 0; i < g_nprot; i++) atomic_store(&g_prot[i].r->state[g_prot[i].p], PG_PROT);
    g_nprot = 0;
}
static void protect_span(const void *addr, size_t len, uint8_t watch) {
    if (!len) return;
    uintptr_t a = (uintptr_t)addr, end = a + len;
    if (end < a) return;
    // Keep each descriptor live through the last mprotect. Retirement restores
    // RW under this same mutex; it must not finish between lookup and PG_BUSY.
    pthread_mutex_lock(&g_slot_mu);
    range_t *r = find_span(a, len);
    if (r && !r->shared_n) {
        protect_range_locked(r, a, end, watch);
        pthread_mutex_unlock(&g_slot_mu);
        return;
    }
    // Every live range covering any host page of [a, end) must hold PROT so that
    // faults, pre-writes and pool retirements stamp every range and kept handles
    // never read an unstamped sibling range.
    uintptr_t a_pg = a & ~(g_pg - 1), last_pg = (end - 1) & ~(g_pg - 1);
    size_t nov = 0;
    va_for_each_overlap_locked(a_pg, last_pg + g_pg, collect_ov_cb, &nov);
    if (nov == 0) { pthread_mutex_unlock(&g_slot_mu); return; }
    if (nov == 1) {
        uintptr_t lo = a > rb(g_ov[0]) ? a : rb(g_ov[0]), hi = end < re(g_ov[0]) ? end : re(g_ov[0]);
        protect_range_locked(g_ov[0], lo, hi, watch);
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
            protect_range_locked(g_ov[i], lo, hi, watch);
        }
        pthread_mutex_unlock(&g_slot_mu);
        return;
    }
    // Two or more ranges share host pages within [a_pg, last_pg]: take every
    // overlapping range's page to BUSY before issuing PROT_READ so a fault on
    // one range never lands while a sibling range over the same page is NONE.
    if (watch) {
        for (size_t i = 0; i < nov; i++) {
            uintptr_t cb = rb(g_ov[i]), ce = re(g_ov[i]);
            uintptr_t lo = a_pg > cb ? a_pg : cb, hi = last_pg < ce - g_pg ? last_pg : ce - g_pg;
            mark_watch_locked(g_ov[i], (lo - cb) >> g_shift, (hi - cb) >> g_shift, watch);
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
            prot_flush(run_lo, run_len, watch);
            run_len = 0;
        }
        if (pg == last_pg) break;
    }
    if (run_len) prot_flush(run_lo, run_len, watch);
    atomic_fetch_add(&g_prot_done, 1);
    pthread_mutex_unlock(&g_slot_mu);
}
void nvn_dirty_protect(const void *addr, size_t len) { protect_span(addr, len, 0); }
int nvn_dirty_punch_pages(uintptr_t lo, uintptr_t hi) {
    if (!g_reclaim_punch_cb || hi <= lo || (lo & (g_pg - 1)) || (hi & (g_pg - 1))) return -1;
    pthread_mutex_lock(&g_slot_mu);
    range_t *r = find_span(lo, hi - lo);
    if (!r) { pthread_mutex_unlock(&g_slot_mu); return -1; }
    int n = atomic_load(&g_nr);
    for (int i = 0; i < n; i++) {
        range_t *c = rg(i);
        if (c != r && live_at(i) && rb(c) < hi && re(c) > lo) {
            pthread_mutex_unlock(&g_slot_mu);
            return -1;
        }
    }
    uintptr_t base = rb(r), p = (lo - base) >> g_shift, q = (hi - 1 - base) >> g_shift;
    _Atomic uint8_t *w = atomic_load_explicit(&r->watch, memory_order_acquire);
    if (w) {
        for (uintptr_t i = p; i <= q; i++) {
            if (atomic_load_explicit(&w[i], memory_order_acquire) != 0) {
                pthread_mutex_unlock(&g_slot_mu);
                return -1;
            }
        }
    }
    for (uintptr_t i = p; i <= q; i++) {
        uint8_t expect = PG_PROT;
        if (!atomic_compare_exchange_strong(&r->state[i], &expect, PG_BUSY)) {
            for (uintptr_t k = p; k < i; k++) atomic_store(&r->state[k], PG_PROT);
            pthread_mutex_unlock(&g_slot_mu);
            return -1;
        }
    }
    if (g_reclaim_punch_cb(lo, hi - lo) != 0) {
        mp(lo, hi - lo, PROT_READ);
        for (uintptr_t i = p; i <= q; i++) atomic_store(&r->state[i], PG_PROT);
        pthread_mutex_unlock(&g_slot_mu);
        return -1;
    }
    atomic_fetch_add_explicit(&g_punched_live, (uint64_t)(q - p + 1), memory_order_release);
    for (uintptr_t i = p; i <= q; i++) atomic_store(&r->state[i], PG_PUNCHED);
    pthread_mutex_unlock(&g_slot_mu);
    return 0;
}
// As nvn_dirty_protect, for the pages behind a placement sparse tile or whole-uploaded sparse texture: a write to one of them moves nvn_dirty_sparse_writes, which nothing else moves, so its textures need no look at their tiles
// until one is written (the page table's walk per look is what this replaces; nvn_mtl.m sparse_look)
void nvn_dirty_protect_sparse(const void *addr, size_t len) { protect_span(addr, len, WATCH_SPARSE); }
uint64_t nvn_dirty_sparse_writes(void) { return atomic_load(&g_sparse_writes); }
uint64_t nvn_dirty_sparse_phys_writes(void) { return atomic_load(&g_sparse_phys_writes); }
void nvn_dirty_note_sparse_write(void) { atomic_fetch_add(&g_sparse_writes, 1); }
// As nvn_dirty_protect_sparse, for physical pages behind a misaligned sparse shadow copy (hle_nvn.c nvn_shadow_sync): unrelated buffer copies or texture faults do not move nvn_dirty_shadow_writes
void nvn_dirty_protect_shadow(const void *addr, size_t len) { protect_span(addr, len, WATCH_SHADOW); }
uint64_t nvn_dirty_shadow_writes(void) { return atomic_load(&g_shadow_writes); }
uint64_t nvn_dirty_now(void) { return atomic_load(&g_now); }
uint64_t nvn_dirty_span_gen(const void *span) { return span ? atomic_load(&((const range_t *)span)->rgen) + atomic_load(&g_touches) : 0; }
// A GPU blit does not fault on CPU page protection. Keep the protection and watch bits in place for later writes.
static void gpu_written_cb(int slot, range_t *r, void *ctx) {
    (void)slot;
    const span_ctx_t *sc = ctx;
    uintptr_t base = rb(r), end = re(r);
    uintptr_t lo = sc->a > base ? sc->a : base, hi = sc->e < end ? sc->e : end;
    if (hi <= lo) return;
    for (uintptr_t p = (lo - base) >> g_shift; p <= (hi - 1 - base) >> g_shift; p++) {
        // Serialize with any in-flight unprotect (PG_BUSY) so the generation cannot move back.
        // Keep PG_PROT and its WATCH_SPARSE / WATCH_SHADOW bits intact for later CPU or GPU writes
        // on the same host page, and also stamp PG_NONE pages so readers stamped while writable see it.
        for (;;) {
            uint8_t state = PG_PROT;
            if (atomic_compare_exchange_strong(&r->state[p], &state, PG_BUSY)) {
                stamp_page(r, p);
                watch_signal(r, p, 0);
                atomic_store(&r->state[p], PG_PROT);
                break;
            }
            if (state == PG_BUSY) {
                if (busy_wait(r, p)) continue;
                break;
            }
            stamp_page(r, p);
            watch_signal(r, p, 0);
            break;
        }
    }
}
void nvn_dirty_gpu_written(uintptr_t addr, size_t len) {
    if (!len) return;
    uintptr_t end_a = len > UINTPTR_MAX - addr ? UINTPTR_MAX : addr + len;
    pthread_mutex_lock(&g_slot_mu);
    span_ctx_t sc = {addr, end_a};
    va_for_each_overlap_locked(addr, end_a, gpu_written_cb, &sc);
    pthread_mutex_unlock(&g_slot_mu);
    own_note();   // a copy replayed here is ordered with this submission's texture reads, unlike a concurrent CPU writer
}
void nvn_dirty_touch(void) { atomic_fetch_add(&g_now, 1); atomic_fetch_add(&g_touches, 1); }
// As nvn_dirty_since, with the caller's last range kept in *span (rechecked, scanned again only if it no longer holds the span; a slot reused by another pool over the same memory
// holds it too, and a stamp older than that pool's registration then counts as written: born): a packaged texture keeps its handle (the scan over every range ran twice per texture lookup), and a sparse texture's page-table walk (hle_nvn.c vpt_walk) asks once per run of
// physical pages, which mostly lie in one pool, where find_span scans every registered range (about 4,300 in a Mario Kart World race)
static int range_dirty(range_t *r, uintptr_t lo, uintptr_t hi, uint64_t stamp) {
    if (stamp < atomic_load_explicit(&r->born, memory_order_relaxed)) return 1;   // checked before this pool was registered over the memory: what was written there in between left no generation (born)
    if (stamp >= atomic_load_explicit(&r->max_gen, memory_order_acquire)) return 0;   // no page in this range has been stamped since stamp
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
    if (!before && stamp >= atomic_load_explicit(&r->max_gen, memory_order_acquire)) { unpin(r); return 0; }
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
    static const char *const st[] = {"none", "prot", "busy", "open", "punched"};
    uintptr_t a = (uintptr_t)addr; int k = atomic_load(&g_nr); size_t o = 0; int found = 0;
    if (!n) return;
    out[0] = 0;
    for (int i = 0; i < k && o < n; i++) {
        range_t *r = rg(i);
        if (!live_at(i) || a < rb(r) || a >= re(r) || !pin(r)) continue;
        if (a < rb(r) || a >= re(r)) { unpin(r); continue; }
        uintptr_t p = (a - rb(r)) >> g_shift; uint8_t s = atomic_load(&r->state[p]);
        int w = snprintf(out + o, n - o, "%sslot %d pool %#lx%s %s gen %llu born %llu", found++ ? "; " : "", i, (unsigned long)r->mem, (const void *)r == span ? " (kept)" : "",
                         s < 5 ? st[s] : "?", (unsigned long long)atomic_load(&r->gen[p]), (unsigned long long)atomic_load(&r->born));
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
