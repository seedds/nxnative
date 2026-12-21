// Track 3A: Generalized placement MTLHeap allocator for CPU_NO_ACCESS private transient textures.
// Pure C11 core logic (no Metal/ObjC dependencies) so it can be unit-tested under ASan+UBSan.
//
// Key design invariants (Lazy Tight-Span Promotion on Overlap):
// 1. Singleton textures (first live texture in an NVN pool range) = ZERO heap overhead:
//    Each eligible CPU_NO_ACCESS private texture is checked against live singletons and existing
//    tight heaps in the same NVN pool. If it does not overlap any existing live range, it is
//    registered as a singleton (PH_ALLOC_SINGLETON) and the caller allocates a normal standalone
//    private MTLTexture (0 heap bytes wasted).
// 2. 2nd+ overlapping texture = tight-sized placement MTLHeap:
//    When a new texture overlaps an existing live singleton or tight heap in the same pool:
//    - If an existing tight heap covering that overlap can place it without conflicting with any
//      NVN-disjoint live texture, place it directly in that heap (PH_ALLOC_PLACED).
//    - Otherwise, plan a new tight-sized MTLHeap sized to
//      align_up(max(new_mtl_size, overlapped_max_mtl_size), max(PH_HEAP_ALIGN, mtl_align)),
//      anchored at min(nvn_lo, overlapped_lo) (or nvn_lo if relative offset would exceed cap),
//      without mutating or invalidating already-live singletons or heaps.
//    - When a tight heap's live entry count drops to 0, it is detached and released.
// 3. Conflict-graph placement (infl > 1.0 neighbor safety):
//    Two live textures A and B in the same NVN pool conflict iff their NVN guest ranges
//    [nvn_lo, nvn_hi) are DISJOINT (simultaneously live). Overlapping NVN ranges are mutually
//    exclusive (aliased in NVN) and are allowed to overlap in Metal heap bytes.
// 4. Lossless compression safety (DM_NVN_POOL_HEAP=2):
//    Each heap maintains a sorted list of non-overlapping valid Metal byte segments
//    (mtl_lo, mtl_hi, valid_key). A compressed texture is valid iff its entire [mtl_lo, mtl_hi)
//    is covered by valid segments matching its valid_key (format/geometry key). On an invalid
//    MTLLoadActionLoad, the host rewrites Load -> Clear(0) (fam_san_*) before drawing and marks
//    valid on write.
#ifndef DM_NVN_POOL_HEAP_H
#define DM_NVN_POOL_HEAP_H

#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>

enum {
    PH_MAX_TIGHT_HEAP  = 64u << 20,   // 64 MiB upper cap for a single tight placement heap
    PH_HEAP_ALIGN      = 64u << 10,   // 64 KiB heap capacity granularity
    PH_ALLOC_FALLBACK  = 0,
    PH_ALLOC_PLACED    = 1,
    PH_ALLOC_SINGLETON = 2,
    PH_ALLOC_NEED_HEAP = 3,
};

typedef struct {
    uint64_t tex_id;
    uint64_t valid_key;
    uint64_t nvn_lo;
    uint64_t nvn_hi;
    uint64_t mtl_lo;
    uint64_t mtl_hi;
} ph_entry_t;

typedef struct {
    uint64_t pool_id;
    uint64_t nvn_lo;
    uint64_t nvn_hi;
    uint64_t mtl_size;
    uint64_t tex_id;
} ph_range_t;

typedef struct {
    uint64_t mtl_lo;
    uint64_t mtl_hi;
    uint64_t valid_key;
} ph_valid_seg_t;

typedef struct {
    uint64_t pool_id;
    uint64_t chunk_base;     // NVN offset base of this tight heap
    uint64_t chunk_nvn_cap;  // NVN span covered by this tight heap
    uint64_t heap_cap;       // Metal heap byte capacity (aligned to PH_HEAP_ALIGN / mtl_align)
    uint8_t  compressed;     // 1 when allowGPUOptimizedContents=YES (DM_NVN_POOL_HEAP=2)
    uint8_t  detached;       // 1 after empty-release or pool destroy
    void    *user_ctx;       // opaque host handle (e.g. retained NvPoolHeap*)
    ph_entry_t *entries;
    uint32_t    nentries;
    uint32_t    capentries;
    ph_valid_seg_t *valid;
    uint32_t        nvalid;
    uint32_t        capvalid;
} ph_heap_t;

typedef struct {
    uint64_t singletons_total;
    uint64_t live_singletons;
    uint64_t placed_total;
    uint64_t fallback_total;
    uint64_t live_placed;
    uint64_t live_heaps;
    uint64_t live_heap_bytes;
    uint64_t live_tex_sum_bytes;
    uint64_t san_loads;
} ph_stats_t;

typedef struct {
    ph_heap_t  **heaps;
    uint32_t     nheaps;
    uint32_t     capheaps;
    ph_range_t  *ranges;
    uint32_t     nranges;
    uint32_t     capranges;
    uint64_t     next_tex_id;
    ph_stats_t   stats;
} ph_mgr_t;

typedef struct {
    uint64_t heap_base;
    uint64_t nvn_cap;
    uint64_t heap_cap;
} ph_heap_plan_t;

static inline uint64_t ph_align_up(uint64_t v, uint64_t align) {
    if (align <= 1) return v;
    uint64_t rem = v % align;
    return rem ? v + (align - rem) : v;
}

static inline int ph_ranges_overlap(uint64_t a_lo, uint64_t a_hi, uint64_t b_lo, uint64_t b_hi) {
    return a_lo < b_hi && b_lo < a_hi;
}

static inline uint64_t ph_next_id(ph_mgr_t *m) {
    uint64_t tid = m->next_tex_id++;
    if (tid == 0) tid = m->next_tex_id++;
    return tid;
}

static inline void ph_mgr_init(ph_mgr_t *m) {
    memset(m, 0, sizeof *m);
    m->next_tex_id = 1;
}

static inline void ph_heap_destroy_core(ph_heap_t *h) {
    if (!h) return;
    free(h->entries);
    free(h->valid);
    free(h);
}

static inline void ph_mgr_destroy(ph_mgr_t *m) {
    if (!m) return;
    for (uint32_t i = 0; i < m->nheaps; i++) ph_heap_destroy_core(m->heaps[i]);
    free(m->heaps);
    free(m->ranges);
    memset(m, 0, sizeof *m);
}

static inline ph_heap_t *ph_mgr_create_heap(ph_mgr_t *m, uint64_t pool_id, uint64_t chunk_base,
                                            uint64_t chunk_nvn_cap, uint64_t heap_cap,
                                            uint8_t compressed, void *user_ctx) {
    ph_heap_t *h = (ph_heap_t *)calloc(1, sizeof *h);
    if (!h) return NULL;
    h->pool_id = pool_id;
    h->chunk_base = chunk_base;
    h->chunk_nvn_cap = chunk_nvn_cap;
    h->heap_cap = heap_cap;
    h->compressed = compressed;
    h->user_ctx = user_ctx;
    if (m->nheaps == m->capheaps) {
        uint32_t nc = m->capheaps ? m->capheaps * 2 : 16;
        ph_heap_t **nh = (ph_heap_t **)realloc(m->heaps, nc * sizeof *nh);
        if (!nh) { free(h); return NULL; }
        m->heaps = nh;
        m->capheaps = nc;
    }
    m->heaps[m->nheaps++] = h;
    m->stats.live_heaps++;
    m->stats.live_heap_bytes += heap_cap;
    return h;
}

// Check if [mtl_lo, mtl_hi) collides with any conflicting (NVN-disjoint) live entry in h.
static inline int ph_has_conflict(const ph_heap_t *h, uint64_t nvn_lo, uint64_t nvn_hi,
                                  uint64_t mtl_lo, uint64_t mtl_hi, uint64_t *blocker_hi_out) {
    uint64_t best_hi = 0;
    int hit = 0;
    for (uint32_t i = 0; i < h->nentries; i++) {
        const ph_entry_t *e = &h->entries[i];
        // Overlapping NVN ranges are mutually exclusive (aliased in NVN) -> no conflict.
        if (ph_ranges_overlap(nvn_lo, nvn_hi, e->nvn_lo, e->nvn_hi)) continue;
        // Disjoint NVN ranges may be simultaneously live -> Metal ranges must be disjoint.
        if (ph_ranges_overlap(mtl_lo, mtl_hi, e->mtl_lo, e->mtl_hi)) {
            if (!hit || e->mtl_hi > best_hi) best_hi = e->mtl_hi;
            hit = 1;
        }
    }
    if (hit && blocker_hi_out) *blocker_hi_out = best_hi;
    return hit;
}

// Try to find a conflict-free Metal offset in h without mutating fallback_total on miss.
static inline int ph_heap_try_alloc(ph_mgr_t *m, ph_heap_t *h,
                                    uint64_t nvn_off, uint64_t nvn_size,
                                    uint64_t mtl_size, uint64_t mtl_align,
                                    uint64_t *mtl_off_out, uint64_t *tex_id_out) {
    if (!m || !h || !nvn_size || !mtl_size || mtl_size > h->heap_cap) return PH_ALLOC_FALLBACK;
    if (nvn_off > UINT64_MAX - nvn_size) return PH_ALLOC_FALLBACK;
    if (mtl_align == 0) mtl_align = 1;
    uint64_t nvn_lo = nvn_off;
    uint64_t nvn_hi = nvn_off + nvn_size;
    uint64_t chosen = UINT64_MAX;

    // 1. Preferred offset: preserve relative offset within tight heap so same-offset aliases land identically.
    if (nvn_lo >= h->chunk_base) {
        uint64_t cand = ph_align_up(nvn_lo - h->chunk_base, mtl_align);
        if (cand <= h->heap_cap - mtl_size && !ph_has_conflict(h, nvn_lo, nvn_hi, cand, cand + mtl_size, NULL))
            chosen = cand;
    }

    // 2. Conflict-graph scan from 0 when preferred offset collided (e.g. infl > 1.0 bleed into a live neighbor).
    if (chosen == UINT64_MAX) {
        uint64_t pos = 0;
        while (pos <= h->heap_cap - mtl_size) {
            uint64_t blocker_hi = 0;
            if (!ph_has_conflict(h, nvn_lo, nvn_hi, pos, pos + mtl_size, &blocker_hi)) {
                chosen = pos;
                break;
            }
            uint64_t next = ph_align_up(blocker_hi, mtl_align);
            if (next <= pos) break;   // overflow / non-progress guard
            pos = next;
        }
    }

    if (chosen == UINT64_MAX) return PH_ALLOC_FALLBACK;

    if (h->nentries == h->capentries) {
        uint32_t nc = h->capentries ? h->capentries * 2 : 16;
        ph_entry_t *ne = (ph_entry_t *)realloc(h->entries, nc * sizeof *ne);
        if (!ne) return PH_ALLOC_FALLBACK;
        h->entries = ne;
        h->capentries = nc;
    }

    uint64_t tid = ph_next_id(m);
    h->entries[h->nentries++] = (ph_entry_t){
        .tex_id = tid,
        .valid_key = tid,
        .nvn_lo = nvn_lo,
        .nvn_hi = nvn_hi,
        .mtl_lo = chosen,
        .mtl_hi = chosen + mtl_size,
    };
    if (nvn_hi > h->chunk_base + h->chunk_nvn_cap) {
        h->chunk_nvn_cap = nvn_hi - h->chunk_base;
    }
    m->stats.placed_total++;
    m->stats.live_placed++;
    m->stats.live_tex_sum_bytes += mtl_size;
    if (mtl_off_out) *mtl_off_out = chosen;
    if (tex_id_out) *tex_id_out = tid;
    return PH_ALLOC_PLACED;
}

// Allocate directly into h, counting a miss as a fallback.
static inline int ph_heap_alloc(ph_mgr_t *m, ph_heap_t *h,
                                uint64_t nvn_off, uint64_t nvn_size,
                                uint64_t mtl_size, uint64_t mtl_align,
                                uint64_t *mtl_off_out, uint64_t *tex_id_out) {
    int r = ph_heap_try_alloc(m, h, nvn_off, nvn_size, mtl_size, mtl_align, mtl_off_out, tex_id_out);
    if (r != PH_ALLOC_PLACED && m) m->stats.fallback_total++;
    return r;
}

static inline int ph_heap_overlaps_nvn(const ph_heap_t *h, uint64_t nvn_lo, uint64_t nvn_hi) {
    if (h->chunk_nvn_cap > 0 && ph_ranges_overlap(nvn_lo, nvn_hi, h->chunk_base, h->chunk_base + h->chunk_nvn_cap))
        return 1;
    for (uint32_t i = 0; i < h->nentries; i++) {
        if (ph_ranges_overlap(nvn_lo, nvn_hi, h->entries[i].nvn_lo, h->entries[i].nvn_hi))
            return 1;
    }
    return 0;
}

// Register a live singleton texture range (returns tex_id, or 0 on OOM).
static inline uint64_t ph_mgr_register_singleton(ph_mgr_t *m, uint64_t pool_id,
                                                 uint64_t nvn_lo, uint64_t nvn_hi, uint64_t mtl_size) {
    if (!m || nvn_lo >= nvn_hi || !mtl_size) return 0;
    if (m->nranges == m->capranges) {
        uint32_t nc = m->capranges ? m->capranges * 2 : 32;
        ph_range_t *nr = (ph_range_t *)realloc(m->ranges, nc * sizeof *nr);
        if (!nr) return 0;
        m->ranges = nr;
        m->capranges = nc;
    }
    uint64_t tid = ph_next_id(m);
    m->ranges[m->nranges++] = (ph_range_t){
        .pool_id = pool_id,
        .nvn_lo = nvn_lo,
        .nvn_hi = nvn_hi,
        .mtl_size = mtl_size,
        .tex_id = tid,
    };
    m->stats.singletons_total++;
    m->stats.live_singletons++;
    return tid;
}

// Unregister a live singleton texture range by tex_id. Returns 1 if removed, 0 if not found.
static inline int ph_mgr_unregister_singleton(ph_mgr_t *m, uint64_t tex_id) {
    if (!m || !tex_id) return 0;
    for (uint32_t i = 0; i < m->nranges; i++) {
        if (m->ranges[i].tex_id == tex_id) {
            m->ranges[i] = m->ranges[--m->nranges];
            if (m->stats.live_singletons) m->stats.live_singletons--;
            return 1;
        }
    }
    return 0;
}

// Lazy tight-span promotion entry point:
// 1. If an existing tight heap in pool_id (matching compressed) overlaps [nvn_off, nvn_off + nvn_size)
//    and can place the texture without conflict, places it and returns PH_ALLOC_PLACED with
//    *heap_out, *mtl_off_out, *tex_id_out set.
// 2. Otherwise, if any live singleton or existing tight heap in pool_id overlaps [nvn_off, nvn_off + nvn_size),
//    computes a tight-sized heap plan in *plan_out and returns PH_ALLOC_NEED_HEAP.
// 3. Otherwise (no overlap), registers the texture as a singleton (unless try_existing_only != 0)
//    and returns PH_ALLOC_SINGLETON with *tex_id_out set (0 heap bytes wasted).
// Returns PH_ALLOC_FALLBACK if inputs are invalid or exceed PH_MAX_TIGHT_HEAP.
static inline int ph_mgr_prepare(ph_mgr_t *m, uint64_t pool_id,
                                 uint64_t nvn_off, uint64_t nvn_size,
                                 uint64_t mtl_size, uint64_t mtl_align, uint8_t compressed,
                                 int try_existing_only,
                                 ph_heap_t **heap_out, uint64_t *mtl_off_out,
                                 uint64_t *tex_id_out, ph_heap_plan_t *plan_out) {
    if (!m || !nvn_size || !mtl_size || mtl_size > PH_MAX_TIGHT_HEAP || nvn_off > UINT64_MAX - nvn_size) {
        if (m && !try_existing_only) m->stats.fallback_total++;
        return PH_ALLOC_FALLBACK;
    }
    if (mtl_align == 0) mtl_align = 1;
    uint64_t nvn_lo = nvn_off;
    uint64_t nvn_hi = nvn_off + nvn_size;

    int ov_found = 0;
    uint64_t ov_min_lo = nvn_lo;
    uint64_t ov_max_hi = nvn_hi;
    uint64_t ov_max_mtl = mtl_size;

    // 1. Check existing tight heaps in this pool.
    for (uint32_t i = 0; i < m->nheaps; i++) {
        ph_heap_t *h = m->heaps[i];
        if (h->detached || h->pool_id != pool_id || h->compressed != compressed) continue;
        if (!ph_heap_overlaps_nvn(h, nvn_lo, nvn_hi)) continue;
        ov_found = 1;
        if (h->chunk_base < ov_min_lo) ov_min_lo = h->chunk_base;
        if (h->chunk_base + h->chunk_nvn_cap > ov_max_hi) ov_max_hi = h->chunk_base + h->chunk_nvn_cap;
        if (h->heap_cap > ov_max_mtl) ov_max_mtl = h->heap_cap;
        if (ph_heap_try_alloc(m, h, nvn_off, nvn_size, mtl_size, mtl_align, mtl_off_out, tex_id_out) == PH_ALLOC_PLACED) {
            if (heap_out) *heap_out = h;
            return PH_ALLOC_PLACED;
        }
    }

    if (try_existing_only) return PH_ALLOC_NEED_HEAP;

    // 2. Check live singleton ranges in this pool.
    for (uint32_t i = 0; i < m->nranges; i++) {
        const ph_range_t *r = &m->ranges[i];
        if (r->pool_id != pool_id) continue;
        if (!ph_ranges_overlap(nvn_lo, nvn_hi, r->nvn_lo, r->nvn_hi)) continue;
        ov_found = 1;
        if (r->nvn_lo < ov_min_lo) ov_min_lo = r->nvn_lo;
        if (r->nvn_hi > ov_max_hi) ov_max_hi = r->nvn_hi;
        if (r->mtl_size > ov_max_mtl) ov_max_mtl = r->mtl_size;
    }

    // 3. No overlap -> register as singleton (0 heap overhead).
    if (!ov_found) {
        uint64_t sid = ph_mgr_register_singleton(m, pool_id, nvn_lo, nvn_hi, mtl_size);
        if (!sid) {
            m->stats.fallback_total++;
            return PH_ALLOC_FALLBACK;
        }
        if (tex_id_out) *tex_id_out = sid;
        return PH_ALLOC_SINGLETON;
    }

    // 4. Overlap found but no existing tight heap could fit -> plan a tight-sized heap.
    uint64_t gran = mtl_align > PH_HEAP_ALIGN ? mtl_align : PH_HEAP_ALIGN;
    uint64_t hbase = ov_min_lo;
    uint64_t rel_off = ph_align_up(nvn_lo - hbase, mtl_align);
    uint64_t need_bytes = ov_max_mtl;
    if (rel_off <= UINT64_MAX - mtl_size && rel_off + mtl_size > need_bytes) {
        need_bytes = rel_off + mtl_size;
    }
    uint64_t hcap = ph_align_up(need_bytes, gran);
    if (hcap > PH_MAX_TIGHT_HEAP || hcap < need_bytes) {
        // Re-anchor at nvn_lo if anchoring at ov_min_lo would exceed cap.
        hbase = nvn_lo;
        hcap = ph_align_up(mtl_size, gran);
        if (hcap > PH_MAX_TIGHT_HEAP || hcap < mtl_size) {
            m->stats.fallback_total++;
            return PH_ALLOC_FALLBACK;
        }
        ov_max_hi = nvn_hi;
    }
    if (plan_out) {
        plan_out->heap_base = hbase;
        plan_out->nvn_cap = ov_max_hi > hbase ? (ov_max_hi - hbase) : nvn_size;
        plan_out->heap_cap = hcap;
    }
    return PH_ALLOC_NEED_HEAP;
}

// Set the format/geometry validity key for a placed entry (defaults to tex_id).
static inline void ph_heap_set_valid_key(ph_heap_t *h, uint64_t tex_id, uint64_t valid_key) {
    if (!h || !tex_id || !valid_key) return;
    for (uint32_t i = 0; i < h->nentries; i++) {
        if (h->entries[i].tex_id == tex_id) {
            h->entries[i].valid_key = valid_key;
            return;
        }
    }
}

// Check if any live tight heap in pool_id with the given compressed flag overlaps [nvn_lo, nvn_hi).
static inline int ph_mgr_has_overlapping_heap(const ph_mgr_t *m, uint64_t pool_id,
                                              uint64_t nvn_lo, uint64_t nvn_hi, uint8_t compressed) {
    if (!m || nvn_lo >= nvn_hi) return 0;
    for (uint32_t i = 0; i < m->nheaps; i++) {
        const ph_heap_t *h = m->heaps[i];
        if (h->detached || h->pool_id != pool_id || h->compressed != compressed) continue;
        if (ph_heap_overlaps_nvn(h, nvn_lo, nvn_hi)) return 1;
    }
    return 0;
}

// Drop all valid segments matching valid_key.
static inline void ph_heap_drop_valid_for(ph_heap_t *h, uint64_t valid_key) {
    uint32_t w = 0;
    for (uint32_t i = 0; i < h->nvalid; i++) {
        if (h->valid[i].valid_key != valid_key) h->valid[w++] = h->valid[i];
    }
    h->nvalid = w;
}

// Detach a single heap from m->heaps (e.g. when its live entry count drops to 0).
// Returns its previous user_ctx (clearing h->user_ctx) so the host can release its table ref
// outside the lock. If user_ctx was NULL and free_if_no_ctx != 0, frees h immediately.
static inline void *ph_mgr_detach_heap(ph_mgr_t *m, ph_heap_t *target, int free_if_no_ctx) {
    if (!m || !target || target->detached) return NULL;
    for (uint32_t i = 0; i < m->nheaps; i++) {
        if (m->heaps[i] == target) {
            m->heaps[i] = m->heaps[--m->nheaps];
            target->detached = 1;
            void *uctx = target->user_ctx;
            target->user_ctx = NULL;
            if (!uctx && free_if_no_ctx && target->nentries == 0) {
                if (m->stats.live_heaps) m->stats.live_heaps--;
                if (m->stats.live_heap_bytes >= target->heap_cap) m->stats.live_heap_bytes -= target->heap_cap;
                else m->stats.live_heap_bytes = 0;
                ph_heap_destroy_core(target);
            }
            return uctx;
        }
    }
    return NULL;
}

// Free a live placed texture from h. Returns 1 if found and removed, 0 otherwise.
// If h->nentries becomes 0 and detached_ctx_out is non-NULL, detaches h from m and stores its
// previous user_ctx in *detached_ctx_out (or frees h immediately if user_ctx == NULL).
static inline int ph_heap_free_ex(ph_mgr_t *m, ph_heap_t *h, uint64_t tex_id, void **detached_ctx_out) {
    if (detached_ctx_out) *detached_ctx_out = NULL;
    if (!h || !tex_id) return 0;
    for (uint32_t i = 0; i < h->nentries; i++) {
        if (h->entries[i].tex_id == tex_id) {
            uint64_t sz = h->entries[i].mtl_hi - h->entries[i].mtl_lo;
            uint64_t fkey = h->entries[i].valid_key;
            h->entries[i] = h->entries[--h->nentries];
            int key_still_live = 0;
            for (uint32_t j = 0; j < h->nentries; j++) {
                if (h->entries[j].valid_key == fkey) { key_still_live = 1; break; }
            }
            if (!key_still_live) ph_heap_drop_valid_for(h, fkey);
            if (m) {
                if (m->stats.live_placed) m->stats.live_placed--;
                if (m->stats.live_tex_sum_bytes >= sz) m->stats.live_tex_sum_bytes -= sz;
                else m->stats.live_tex_sum_bytes = 0;
                if (h->nentries == 0 && !h->detached && detached_ctx_out) {
                    *detached_ctx_out = ph_mgr_detach_heap(m, h, 1);
                }
            }
            return 1;
        }
    }
    return 0;
}

static inline int ph_heap_free(ph_mgr_t *m, ph_heap_t *h, uint64_t tex_id) {
    return ph_heap_free_ex(m, h, tex_id, NULL);
}

// Mark [mtl_lo, mtl_hi) as last written with valid_key, splitting/trimming any overlapping segments
// and coalescing adjacent segments with the same valid_key.
static inline void ph_heap_mark_valid(ph_heap_t *h, uint64_t mtl_lo, uint64_t mtl_hi, uint64_t valid_key) {
    if (!h || mtl_lo >= mtl_hi || !valid_key) return;
    // Worst case: one existing segment splits into two, plus the new segment -> nvalid + 2.
    uint32_t need_cap = h->nvalid + 2;
    if (need_cap > h->capvalid) {
        uint32_t nc = h->capvalid ? h->capvalid * 2 : 16;
        while (nc < need_cap) nc *= 2;
        ph_valid_seg_t *nv = (ph_valid_seg_t *)realloc(h->valid, nc * sizeof *nv);
        if (!nv) return;
        h->valid = nv;
        h->capvalid = nc;
    }

    ph_valid_seg_t *tmp = (ph_valid_seg_t *)malloc((size_t)(h->nvalid + 2) * sizeof *tmp);
    if (!tmp) return;
    uint32_t nt = 0;
    int inserted = 0;

    for (uint32_t i = 0; i < h->nvalid; i++) {
        ph_valid_seg_t s = h->valid[i];
        if (s.mtl_hi <= mtl_lo) {
            tmp[nt++] = s;
        } else if (s.mtl_lo >= mtl_hi) {
            if (!inserted) {
                tmp[nt++] = (ph_valid_seg_t){ mtl_lo, mtl_hi, valid_key };
                inserted = 1;
            }
            tmp[nt++] = s;
        } else {
            // Overlaps [mtl_lo, mtl_hi)
            if (s.mtl_lo < mtl_lo) {
                tmp[nt++] = (ph_valid_seg_t){ s.mtl_lo, mtl_lo, s.valid_key };
            }
            if (!inserted) {
                tmp[nt++] = (ph_valid_seg_t){ mtl_lo, mtl_hi, valid_key };
                inserted = 1;
            }
            if (s.mtl_hi > mtl_hi) {
                tmp[nt++] = (ph_valid_seg_t){ mtl_hi, s.mtl_hi, s.valid_key };
            }
        }
    }
    if (!inserted) {
        tmp[nt++] = (ph_valid_seg_t){ mtl_lo, mtl_hi, valid_key };
    }

    // Coalesce adjacent segments with identical valid_key.
    uint32_t out = 0;
    for (uint32_t i = 0; i < nt; i++) {
        if (out > 0 && tmp[out - 1].valid_key == tmp[i].valid_key && tmp[out - 1].mtl_hi == tmp[i].mtl_lo) {
            tmp[out - 1].mtl_hi = tmp[i].mtl_hi;
        } else {
            tmp[out++] = tmp[i];
        }
    }
    memcpy(h->valid, tmp, out * sizeof *tmp);
    h->nvalid = out;
    free(tmp);
}

// Returns 1 iff the ENTIRE range [mtl_lo, mtl_hi) is covered by valid segments matching valid_key.
static inline int ph_heap_is_valid_range(const ph_heap_t *h, uint64_t mtl_lo, uint64_t mtl_hi, uint64_t valid_key) {
    if (!h || mtl_lo >= mtl_hi || !valid_key) return 0;
    uint64_t cur = mtl_lo;
    for (uint32_t i = 0; i < h->nvalid; i++) {
        const ph_valid_seg_t *s = &h->valid[i];
        if (s->mtl_hi <= cur) continue;
        if (s->mtl_lo > cur) return 0;   // uncovered gap
        if (s->valid_key != valid_key) return 0;   // written by another format/geometry
        cur = s->mtl_hi;
        if (cur >= mtl_hi) return 1;
    }
    return 0;
}

// Returns 1 iff a compressed heap texture needs Load -> Clear(0) sanitization before a Load pass.
static inline int ph_heap_needs_sanitize(const ph_heap_t *h, uint64_t mtl_lo, uint64_t mtl_hi, uint64_t valid_key) {
    if (!h || !h->compressed) return 0;
    return !ph_heap_is_valid_range(h, mtl_lo, mtl_hi, valid_key);
}

// Detach all heaps and remove all live singleton ranges belonging to pool_id (e.g. on mtl_alias_drop_pool).
// If on_detach is non-NULL, it is called for each detached heap so the host can release its table ref
// (the heap core itself is freed by the host's NvPoolHeap -dealloc once all textures finish).
// If on_detach is NULL, heaps with nentries == 0 are freed immediately; others stay detached.
static inline uint32_t ph_mgr_detach_pool(ph_mgr_t *m, uint64_t pool_id,
                                          void (*on_detach)(ph_heap_t *h, void *ctx), void *ctx) {
    if (!m) return 0;
    // Remove all live singleton ranges belonging to pool_id.
    uint32_t rw = 0;
    for (uint32_t i = 0; i < m->nranges; i++) {
        if (m->ranges[i].pool_id == pool_id) {
            if (m->stats.live_singletons) m->stats.live_singletons--;
        } else {
            m->ranges[rw++] = m->ranges[i];
        }
    }
    m->nranges = rw;

    uint32_t removed = 0;
    uint32_t w = 0;
    for (uint32_t i = 0; i < m->nheaps; i++) {
        ph_heap_t *h = m->heaps[i];
        if (h->pool_id == pool_id) {
            h->detached = 1;
            removed++;
            if (on_detach) {
                on_detach(h, ctx);
            } else if (h->nentries == 0) {
                if (m->stats.live_heaps) m->stats.live_heaps--;
                if (m->stats.live_heap_bytes >= h->heap_cap) m->stats.live_heap_bytes -= h->heap_cap;
                else m->stats.live_heap_bytes = 0;
                ph_heap_destroy_core(h);
            } else {
                // Caller didn't provide callback; keep in table as detached until ph_mgr_destroy
                m->heaps[w++] = h;
            }
        } else {
            m->heaps[w++] = h;
        }
    }
    m->nheaps = w;
    return removed;
}

static inline void ph_mgr_note_heap_dealloc(ph_mgr_t *m, ph_heap_t *h) {
    if (!m || !h) return;
    if (m->stats.live_heaps) m->stats.live_heaps--;
    if (m->stats.live_heap_bytes >= h->heap_cap) m->stats.live_heap_bytes -= h->heap_cap;
    else m->stats.live_heap_bytes = 0;
}

#endif // DM_NVN_POOL_HEAP_H
