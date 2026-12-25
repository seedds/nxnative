#import "nvn_purgeable.h"
#include <TargetConditionals.h>
#include <os/lock.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <sys/sysctl.h>

static int sw_flag(const char *name, int def) {
    const char *e = getenv(name);
    if (!e || !*e) return def;
    if (!strcmp(e, "0") || !strcmp(e, "off") || !strcmp(e, "false") || !strcmp(e, "no")) return 0;
    return 1;
}

int nvn_gmem_prune_on(void) {
    static _Atomic int mode = -1;
    int m = atomic_load_explicit(&mode, memory_order_relaxed);
    if (__builtin_expect(m < 0, 0)) {
        m = sw_flag("DM_NVN_GMEM_PRUNE", 1);
        atomic_store_explicit(&mode, m, memory_order_relaxed);
    }
    return m;
}

int nvn_purgeable_on(void) {
    static _Atomic int mode = -1;
    int m = atomic_load_explicit(&mode, memory_order_relaxed);
    if (__builtin_expect(m < 0, 0)) {
        m = sw_flag("DM_NVN_PURGEABLE", 1);
        atomic_store_explicit(&mode, m, memory_order_relaxed);
    }
    return m;
}

// ---------------------------------------------------------------------------
// Axis 4: Sorted interval table of deferred/pruned gmem_map candidate pools
// ---------------------------------------------------------------------------
typedef struct {
    uint64_t lo, hi;
    uint8_t kind;
} cand_seg_t;

static os_unfair_lock g_cand_lk = OS_UNFAIR_LOCK_INIT;
static cand_seg_t *g_cand;
static size_t g_cand_n, g_cand_cap;
static uint64_t g_cand_total_bytes;

static _Atomic int g_cand_any;
static _Atomic uint64_t g_cand_gen = 1;
static _Atomic uint64_t g_cand_bbox_lo = UINT64_MAX;
static _Atomic uint64_t g_cand_bbox_hi = 0;

static _Atomic uint64_t g_cand_promoted;
static _Atomic uint64_t g_cand_promoted_bytes;
static _Atomic uint64_t g_cold_pruned;
static _Atomic uint64_t g_cold_pruned_bytes;

static void cand_refresh_meta_locked(void) {
    uint64_t bytes = 0;
    for (size_t i = 0; i < g_cand_n; i++) bytes += g_cand[i].hi - g_cand[i].lo;
    g_cand_total_bytes = bytes;
    uint64_t lo = g_cand_n ? g_cand[0].lo : UINT64_MAX;
    uint64_t hi = g_cand_n ? g_cand[g_cand_n - 1].hi : 0;
    atomic_store_explicit(&g_cand_bbox_lo, lo, memory_order_release);
    atomic_store_explicit(&g_cand_bbox_hi, hi, memory_order_release);
    atomic_store_explicit(&g_cand_any, g_cand_n > 0 ? 1 : 0, memory_order_release);
    atomic_fetch_add_explicit(&g_cand_gen, 1, memory_order_release);
}

static size_t cand_lower_bound(uint64_t key_hi) {
    size_t l = 0, r = g_cand_n;
    while (l < r) {
        size_t m = l + (r - l) / 2;
        if (g_cand[m].hi <= key_hi) l = m + 1;
        else r = m;
    }
    return l;
}

static void cand_ensure_cap(size_t need) {
    if (need <= g_cand_cap) return;
    size_t nc = g_cand_cap ? g_cand_cap * 2 : 256;
    while (nc < need) nc *= 2;
    cand_seg_t *p = realloc(g_cand, nc * sizeof *p);
    if (!p) abort();
    g_cand = p;
    g_cand_cap = nc;
}

void nvn_gmem_cand_add(uint64_t lo, uint64_t hi, uint8_t kind) {
    if (hi <= lo) return;
    os_unfair_lock_lock(&g_cand_lk);
    size_t i = cand_lower_bound(lo);
    // Merge overlapping or adjacent entries of identical/combined kind when already spanning,
    // or insert cleanly keeping sorted disjoint invariants.
    uint64_t mlo = lo, mhi = hi;
    uint8_t mkind = kind;
    size_t start = i;
    while (i < g_cand_n && g_cand[i].lo <= mhi) {
        // Only merge contiguous/overlapping segments; if adjacent, merging preserves lookup coverage
        // cleanly without changing covered address space.
        if (g_cand[i].lo < mlo) mlo = g_cand[i].lo;
        if (g_cand[i].hi > mhi) mhi = g_cand[i].hi;
        mkind |= g_cand[i].kind;
        i++;
    }
    size_t del = i - start;
    if (del == 0) {
        cand_ensure_cap(g_cand_n + 1);
        memmove(&g_cand[start + 1], &g_cand[start], (g_cand_n - start) * sizeof *g_cand);
        g_cand[start] = (cand_seg_t){mlo, mhi, mkind};
        g_cand_n++;
    } else {
        g_cand[start] = (cand_seg_t){mlo, mhi, mkind};
        if (del > 1) {
            memmove(&g_cand[start + 1], &g_cand[i], (g_cand_n - i) * sizeof *g_cand);
            g_cand_n -= del - 1;
        }
    }
    cand_refresh_meta_locked();
    os_unfair_lock_unlock(&g_cand_lk);
}

void nvn_gmem_cand_del(uint64_t lo, uint64_t hi) {
    if (hi <= lo) return;
    if (!atomic_load_explicit(&g_cand_any, memory_order_acquire)) return;
    uint64_t blo = atomic_load_explicit(&g_cand_bbox_lo, memory_order_acquire);
    uint64_t bhi = atomic_load_explicit(&g_cand_bbox_hi, memory_order_acquire);
    if (hi <= blo || lo >= bhi) return;

    os_unfair_lock_lock(&g_cand_lk);
    size_t i = cand_lower_bound(lo);
    int changed = 0;
    while (i < g_cand_n && g_cand[i].lo < hi) {
        cand_seg_t s = g_cand[i];
        if (s.lo < lo && s.hi > hi) {
            cand_ensure_cap(g_cand_n + 1);
            memmove(&g_cand[i + 2], &g_cand[i + 1], (g_cand_n - (i + 1)) * sizeof *g_cand);
            g_cand[i] = (cand_seg_t){s.lo, lo, s.kind};
            g_cand[i + 1] = (cand_seg_t){hi, s.hi, s.kind};
            g_cand_n++;
            changed = 1;
            break;
        } else if (s.lo < lo) {
            g_cand[i].hi = lo;
            changed = 1;
            i++;
        } else if (s.hi > hi) {
            g_cand[i].lo = hi;
            changed = 1;
            break;
        } else {
            memmove(&g_cand[i], &g_cand[i + 1], (g_cand_n - (i + 1)) * sizeof *g_cand);
            g_cand_n--;
            changed = 1;
        }
    }
    if (changed) cand_refresh_meta_locked();
    os_unfair_lock_unlock(&g_cand_lk);
}

int nvn_gmem_cand_any(void) {
    return atomic_load_explicit(&g_cand_any, memory_order_acquire);
}

uint64_t nvn_gmem_cand_gen(void) {
    return atomic_load_explicit(&g_cand_gen, memory_order_acquire);
}

void nvn_gmem_cand_bbox(uint64_t *lo_out, uint64_t *hi_out) {
    uint64_t lo = atomic_load_explicit(&g_cand_bbox_lo, memory_order_acquire);
    uint64_t hi = atomic_load_explicit(&g_cand_bbox_hi, memory_order_acquire);
    if (lo_out) *lo_out = lo;
    if (hi_out) *hi_out = hi;
}

int nvn_gmem_cand_hit(uint64_t addr, uint64_t *lo_out, uint64_t *hi_out, uint8_t *kind_out) {
    if (!atomic_load_explicit(&g_cand_any, memory_order_acquire)) return 0;
    uint64_t blo = atomic_load_explicit(&g_cand_bbox_lo, memory_order_acquire);
    uint64_t bhi = atomic_load_explicit(&g_cand_bbox_hi, memory_order_acquire);
    if (addr < blo || addr >= bhi) return 0;

    int hit = 0;
    os_unfair_lock_lock(&g_cand_lk);
    size_t i = cand_lower_bound(addr);
    if (i < g_cand_n && g_cand[i].lo <= addr && addr < g_cand[i].hi) {
        if (lo_out) *lo_out = g_cand[i].lo;
        if (hi_out) *hi_out = g_cand[i].hi;
        if (kind_out) *kind_out = g_cand[i].kind;
        hit = 1;
    }
    os_unfair_lock_unlock(&g_cand_lk);
    return hit;
}

size_t nvn_gmem_cand_scan_words(const void *buf, size_t bytes, uint64_t *out_lo, uint64_t *out_hi, size_t max_out) {
    if (!buf || bytes < 8 || !max_out) return 0;
    if (!atomic_load_explicit(&g_cand_any, memory_order_acquire)) return 0;
    uint64_t blo = atomic_load_explicit(&g_cand_bbox_lo, memory_order_acquire);
    uint64_t bhi = atomic_load_explicit(&g_cand_bbox_hi, memory_order_acquire);
    if (bhi <= blo) return 0;
    uint64_t span = bhi - blo;

    const uint8_t *p = (const uint8_t *)buf;
    size_t nwords = bytes / 8;
    size_t found = 0;
    for (size_t wi = 0; wi < nwords && found < max_out; wi++) {
        uint64_t w = 0;
        memcpy(&w, p + wi * 8, 8);
        if ((w - blo) >= span) continue;
        uint64_t lo = 0, hi = 0;
        if (!nvn_gmem_cand_hit(w, &lo, &hi, NULL)) continue;
        int dup = 0;
        for (size_t j = 0; j < found; j++) {
            if (out_lo[j] == lo && out_hi[j] == hi) { dup = 1; break; }
        }
        if (!dup) {
            out_lo[found] = lo;
            out_hi[found] = hi;
            found++;
        }
    }
    return found;
}

void nvn_gmem_cand_reset_for_test(void) {
    os_unfair_lock_lock(&g_cand_lk);
    g_cand_n = 0;
    cand_refresh_meta_locked();
    os_unfair_lock_unlock(&g_cand_lk);
    atomic_store_explicit(&g_cand_promoted, 0, memory_order_relaxed);
    atomic_store_explicit(&g_cand_promoted_bytes, 0, memory_order_relaxed);
    atomic_store_explicit(&g_cold_pruned, 0, memory_order_relaxed);
    atomic_store_explicit(&g_cold_pruned_bytes, 0, memory_order_relaxed);
}

void nvn_gmem_prune_note_promoted(uint64_t bytes) {
    atomic_fetch_add_explicit(&g_cand_promoted, 1, memory_order_relaxed);
    atomic_fetch_add_explicit(&g_cand_promoted_bytes, bytes, memory_order_relaxed);
}

void nvn_gmem_prune_note_pruned(uint64_t bytes) {
    atomic_fetch_add_explicit(&g_cold_pruned, 1, memory_order_relaxed);
    atomic_fetch_add_explicit(&g_cold_pruned_bytes, bytes, memory_order_relaxed);
}

void nvn_gmem_prune_get_stats(nvn_gmem_prune_stats_t *out) {
    if (!out) return;
    os_unfair_lock_lock(&g_cand_lk);
    out->cand_count = g_cand_n;
    out->cand_bytes = g_cand_total_bytes;
    os_unfair_lock_unlock(&g_cand_lk);
    out->cand_promoted = atomic_load_explicit(&g_cand_promoted, memory_order_relaxed);
    out->cand_promoted_bytes = atomic_load_explicit(&g_cand_promoted_bytes, memory_order_relaxed);
    out->cold_pruned = atomic_load_explicit(&g_cold_pruned, memory_order_relaxed);
    out->cold_pruned_bytes = atomic_load_explicit(&g_cold_pruned_bytes, memory_order_relaxed);
}

// ---------------------------------------------------------------------------
// Axis 5: Metal purgeable lifecycle helpers
// ---------------------------------------------------------------------------
static _Atomic uint64_t g_rh_marked_volatile;
static _Atomic uint64_t g_rh_restored;
static _Atomic uint64_t g_rh_empty_discarded;
static _Atomic uint64_t g_rh_idle_trimmed;
static _Atomic uint64_t g_rh_idle_trimmed_bytes;
static _Atomic uint64_t g_pkg_marked_volatile;
static _Atomic uint64_t g_pkg_volatile_bytes;
static _Atomic uint64_t g_pkg_restored;
static _Atomic uint64_t g_pkg_empty_reloaded;

uint64_t nvn_purgeable_rh_idle_floor_bytes(void) {
    static _Atomic uint64_t floor_b = UINT64_MAX - 1;
    uint64_t v = atomic_load_explicit(&floor_b, memory_order_relaxed);
    if (__builtin_expect(v == UINT64_MAX - 1, 0)) {
        const char *e = getenv("DM_NVN_RH_IDLE_MB");
        if (e && *e) {
            char *end = NULL;
            long long mb = strtoll(e, &end, 10);
            v = (!*end && mb >= 0 && (unsigned long long)mb <= (UINT64_MAX >> 20)) ? ((uint64_t)mb << 20) : UINT64_MAX;
        } else if (nvn_purgeable_on()) {
            uint64_t mem = 0; size_t ml = sizeof mem;
            sysctlbyname("hw.memsize", &mem, &ml, NULL, 0);
            v = (!TARGET_OS_IPHONE && mem >= (16ull << 30)) ? (256ull << 20) : (48ull << 20);
        } else {
            v = UINT64_MAX;
        }
        atomic_store_explicit(&floor_b, v, memory_order_relaxed);
    }
    return v;
}

uint64_t nvn_purgeable_rh_warm_idle_ns(void) {
    return 5000000000ull;   // 5 s warm-floor idle trim cutoff
}

MTLPurgeableState nvn_mtl_set_purgeable(id<MTLResource> res, MTLPurgeableState state) {
    if (!res) return MTLPurgeableStateKeepCurrent;
    // Metal forbids calling setPurgeableState: on resources placed inside an MTLHeap; callers must target the heap itself.
    if ([res conformsToProtocol:@protocol(MTLTexture)]) {
        id<MTLTexture> t = (id<MTLTexture>)res;
        if (t.heap != nil || t.buffer != nil) return MTLPurgeableStateKeepCurrent;
    } else if ([res conformsToProtocol:@protocol(MTLBuffer)]) {
        id<MTLBuffer> b = (id<MTLBuffer>)res;
        if (b.heap != nil) return MTLPurgeableStateKeepCurrent;
    }
    return [res setPurgeableState:state];
}

int nvn_purgeable_rh_mark_volatile(id<MTLHeap> heap, id<MTLTexture> tex, uint64_t done_fence, uint64_t g_done) {
    if (!nvn_purgeable_on()) return 0;
    if (done_fence > g_done) return 0;
    id<MTLResource> target = heap ? (id<MTLResource>)heap : (tex && !tex.heap && !tex.buffer ? (id<MTLResource>)tex : nil);
    if (!target) return 0;
    if (heap) [heap setPurgeableState:MTLPurgeableStateVolatile];
    else [tex setPurgeableState:MTLPurgeableStateVolatile];
    atomic_fetch_add_explicit(&g_rh_marked_volatile, 1, memory_order_relaxed);
    return 1;
}

int nvn_purgeable_rh_restore(id<MTLHeap> heap, id<MTLTexture> tex) {
    if (heap) {
        MTLPurgeableState prev = [heap setPurgeableState:MTLPurgeableStateNonVolatile];
        if (prev == MTLPurgeableStateEmpty) {
            atomic_fetch_add_explicit(&g_rh_empty_discarded, 1, memory_order_relaxed);
            return 0;
        }
        atomic_fetch_add_explicit(&g_rh_restored, 1, memory_order_relaxed);
        return 1;
    }
    if (tex && !tex.heap && !tex.buffer) {
        MTLPurgeableState prev = [tex setPurgeableState:MTLPurgeableStateNonVolatile];
        if (prev == MTLPurgeableStateEmpty) {
            atomic_fetch_add_explicit(&g_rh_empty_discarded, 1, memory_order_relaxed);
            return 0;
        }
        atomic_fetch_add_explicit(&g_rh_restored, 1, memory_order_relaxed);
        return 1;
    }
    return 1;
}

void nvn_purgeable_note_rh_empty(void) {
    atomic_fetch_add_explicit(&g_rh_empty_discarded, 1, memory_order_relaxed);
}

void nvn_purgeable_note_rh_idle_trim(uint64_t bytes) {
    atomic_fetch_add_explicit(&g_rh_idle_trimmed, 1, memory_order_relaxed);
    atomic_fetch_add_explicit(&g_rh_idle_trimmed_bytes, bytes, memory_order_relaxed);
}

void nvn_purgeable_note_pkg_volatile(uint64_t bytes, int delta) {
    if (delta > 0) {
        atomic_fetch_add_explicit(&g_pkg_marked_volatile, 1, memory_order_relaxed);
        atomic_fetch_add_explicit(&g_pkg_volatile_bytes, bytes, memory_order_relaxed);
    } else if (delta < 0) {
        uint64_t cur = atomic_load_explicit(&g_pkg_volatile_bytes, memory_order_relaxed);
        uint64_t sub = bytes < cur ? bytes : cur;
        atomic_fetch_sub_explicit(&g_pkg_volatile_bytes, sub, memory_order_relaxed);
    }
}

void nvn_purgeable_note_pkg_restore(int was_empty) {
    atomic_fetch_add_explicit(&g_pkg_restored, 1, memory_order_relaxed);
    if (was_empty) atomic_fetch_add_explicit(&g_pkg_empty_reloaded, 1, memory_order_relaxed);
}

void nvn_purgeable_get_stats(nvn_purgeable_stats_t *out) {
    if (!out) return;
    out->rh_marked_volatile = atomic_load_explicit(&g_rh_marked_volatile, memory_order_relaxed);
    out->rh_restored = atomic_load_explicit(&g_rh_restored, memory_order_relaxed);
    out->rh_empty_discarded = atomic_load_explicit(&g_rh_empty_discarded, memory_order_relaxed);
    out->rh_idle_trimmed = atomic_load_explicit(&g_rh_idle_trimmed, memory_order_relaxed);
    out->rh_idle_trimmed_bytes = atomic_load_explicit(&g_rh_idle_trimmed_bytes, memory_order_relaxed);
    out->pkg_marked_volatile = atomic_load_explicit(&g_pkg_marked_volatile, memory_order_relaxed);
    out->pkg_volatile_bytes = atomic_load_explicit(&g_pkg_volatile_bytes, memory_order_relaxed);
    out->pkg_restored = atomic_load_explicit(&g_pkg_restored, memory_order_relaxed);
    out->pkg_empty_reloaded = atomic_load_explicit(&g_pkg_empty_reloaded, memory_order_relaxed);
}
