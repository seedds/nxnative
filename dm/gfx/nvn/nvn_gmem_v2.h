// Unified 2-level (1 MiB L1 / 4 KiB L2) raw global memory table + Mode 1 m1_hook builder, embedded in the single g_gmem_buf (dmsh_abi.h DMSH_UMA_HDR_WORD).
// Pure C so both nvn_mtl.m (gmem_map_ex) and dm/host/tests/t_gmem_v2.c compile and test the exact same planner, layout, and invariants.
#pragma once

#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include "dmsh_abi.h"

#define NVN_GMEM_V2_L1_SHIFT 20u
#define NVN_GMEM_V2_L1_BYTES (1ull << NVN_GMEM_V2_L1_SHIFT)
#define NVN_GMEM_V2_L2_SHIFT 12u
#define NVN_GMEM_V2_L2_BYTES (1ull << NVN_GMEM_V2_L2_SHIFT)
#define NVN_GMEM_V2_L2_PER_BLK 256u
#define NVN_GMEM_V2_LEAF_WORDS 4u
#define NVN_GMEM_V2_BLK_WORDS (NVN_GMEM_V2_L2_PER_BLK * NVN_GMEM_V2_LEAF_WORDS)
#define NVN_GMEM_V2_MAX_SPAN (1ull << 40)        // 1 TiB max L1 span (1,048,576 L1 cells = 4 MiB)
#define NVN_GMEM_V2_MAX_VA   ((1ull << 48) - NVN_GMEM_V2_L2_BYTES) // max 48-bit hi so (hi >> 32) & 0xFFFF never wraps to 0
#define NVN_GMEM_V2_ZERO_BANK_BYTES 16384u       // 16 KiB shared zeroed MTLBuffer (>= 2 * 4 KiB window)

#define NVN_GMEM_V2_FLAG_L1L2 1u
#define NVN_GMEM_V2_FLAG_M1   2u

typedef struct {
    uint64_t lo;        // 4 KiB-aligned inclusive guest VA start
    uint64_t hi;        // exclusive guest VA end (<= 2^48)
    uint64_t delta;     // host_gpu_addr - guest_va
    uint32_t map_idx;   // 1..16383 gmem_map entry index (for gmem_log)
} nvn_gmem_v2_range_t;

typedef struct {
    uint64_t l1_base;
    uint64_t l1_span;
    uint32_t l1_ncells;
    uint32_t l2_blocks;
    uint32_t l1_word_off;    // 32-bit word offset inside g_gmem_buf
    uint32_t l2_word_off;    // 16-byte-aligned (multiple of 4) 32-bit word offset inside g_gmem_buf
    size_t   l1_words;       // >= 1 so l1[0] is always valid even when l1_ncells == 0
    size_t   l2_pad_words;   // 0..3 padding words between l1 and l2
    size_t   l2_words;       // (1 + l2_blocks) * 256 * 4
    size_t   total_words;    // l1_words + l2_pad_words + l2_words
    int      l1l2_valid;
    int      m1_valid;
    uint64_t m1_delta;
    uint64_t m1_lo;
    uint64_t m1_hi;
    uint32_t m1_map_idx;
    uint32_t active_flags;
} nvn_gmem_v2_plan_t;

// Coalesce sorted disjoint ranges sharing identical (delta, map_idx) and contiguous [prev.hi == cur.lo].
static inline size_t nvn_gmem_v2_coalesce(const nvn_gmem_v2_range_t *in, size_t n, nvn_gmem_v2_range_t *out) {
    size_t m = 0;
    for (size_t i = 0; i < n; i++) {
        nvn_gmem_v2_range_t r = in[i];
        if (r.hi <= r.lo || r.lo >= NVN_GMEM_V2_MAX_VA) continue;
        if (r.hi > NVN_GMEM_V2_MAX_VA) r.hi = NVN_GMEM_V2_MAX_VA;
        if (m > 0 && out[m - 1].hi == r.lo && out[m - 1].delta == r.delta && out[m - 1].map_idx == r.map_idx) {
            out[m - 1].hi = r.hi;
        } else {
            out[m++] = r;
        }
    }
    return m;
}

// Plan the Unified 2-level L1/L2 tail appended after radix_end_word in g_gmem_buf, plus the Mode 1 m1_hook.
// ranges must be sorted, disjoint, with lo < hi <= 2^48 (e.g. output of nvn_gmem_v2_coalesce).
static inline void nvn_gmem_v2_plan(
    const nvn_gmem_v2_range_t *ranges,
    size_t nr,
    int has_sparse,
    int m1_outside,
    uint32_t radix_end_word,
    nvn_gmem_v2_plan_t *p)
{
    memset(p, 0, sizeof *p);
    p->l1_word_off = radix_end_word;

    if (nr > 0) {
        uint64_t min_lo = ranges[0].lo;
        uint64_t max_hi = ranges[nr - 1].hi;
        uint64_t l1_base = min_lo & ~(NVN_GMEM_V2_L1_BYTES - 1ull);
        uint64_t l1_end = (max_hi + (NVN_GMEM_V2_L1_BYTES - 1ull)) & ~(NVN_GMEM_V2_L1_BYTES - 1ull);
        uint64_t span = (l1_end > l1_base) ? (l1_end - l1_base) : 0;

        if (span > 0 && span <= NVN_GMEM_V2_MAX_SPAN) {
            uint32_t ncells = (uint32_t)(span >> NVN_GMEM_V2_L1_SHIFT);
            uint32_t blocks = 0;
            uint64_t last_partial_cell = UINT64_MAX;
            for (size_t i = 0; i < nr; i++) {
                uint64_t lo = ranges[i].lo;
                uint64_t hi = ranges[i].hi > NVN_GMEM_V2_MAX_VA ? NVN_GMEM_V2_MAX_VA : ranges[i].hi;
                if (hi <= lo) continue;
                uint64_t c0 = (lo - l1_base) >> NVN_GMEM_V2_L1_SHIFT;
                uint64_t c1 = ((hi - 1ull) - l1_base) >> NVN_GMEM_V2_L1_SHIFT;
                uint64_t first_full = (lo + (NVN_GMEM_V2_L1_BYTES - 1ull)) & ~(NVN_GMEM_V2_L1_BYTES - 1ull);
                uint64_t last_full_end = hi & ~(NVN_GMEM_V2_L1_BYTES - 1ull);
                if (first_full < last_full_end) {
                    uint64_t full_c0 = (first_full - l1_base) >> NVN_GMEM_V2_L1_SHIFT;
                    uint64_t full_c1 = ((last_full_end - 1ull) - l1_base) >> NVN_GMEM_V2_L1_SHIFT;
                    if (c0 < full_c0 && c0 != last_partial_cell) {
                        blocks++;
                        last_partial_cell = c0;
                    }
                    blocks++; // 1 shared L2 block for all full interior 1 MiB cells [full_c0..full_c1]
                    if (c1 > full_c1 && c1 != last_partial_cell) {
                        blocks++;
                        last_partial_cell = c1;
                    }
                } else {
                    for (uint64_t c = c0; c <= c1; c++) {
                        if (c != last_partial_cell) {
                            blocks++;
                            last_partial_cell = c;
                        }
                    }
                }
            }
            p->l1_base = l1_base;
            p->l1_span = span;
            p->l1_ncells = ncells;
            p->l2_blocks = blocks;
            p->l1l2_valid = 1;
            p->active_flags |= NVN_GMEM_V2_FLAG_L1L2;
        }

        // Mode 1 m1_hook: valid when no sparse pools, zero outside pools, and all ranges form
        // one contiguous single-delta span (zero unmapped holes). When a >2 GiB pool is split into
        // contiguous chunks with distinct map_idx, m1_map_idx stays 0 so gmem_log writers clamp to FC=1
        // while read-only shaders still get Mode 1.
        if (!has_sparse && m1_outside == 0) {
            int ok = 1, same_idx = 1;
            uint64_t d0 = ranges[0].delta;
            uint32_t k0 = ranges[0].map_idx;
            for (size_t i = 1; i < nr; i++) {
                if (ranges[i].delta != d0 || ranges[i].lo != ranges[i - 1].hi) {
                    ok = 0;
                    break;
                }
                if (ranges[i].map_idx != k0) same_idx = 0;
            }
            if (ok) {
                p->m1_valid = 1;
                p->m1_delta = d0;
                p->m1_lo = ranges[0].lo;
                p->m1_hi = ranges[nr - 1].hi;
                p->m1_map_idx = same_idx ? k0 : 0u;
                p->active_flags |= NVN_GMEM_V2_FLAG_M1;
            }
        }
    }

    p->l1_words = p->l1_ncells ? (size_t)p->l1_ncells : 1u;
    uint32_t after_l1 = (uint32_t)(p->l1_word_off + p->l1_words);
    p->l2_pad_words = (4u - (after_l1 & 3u)) & 3u;
    p->l2_word_off = after_l1 + (uint32_t)p->l2_pad_words;
    p->l2_words = (size_t)(1u + p->l2_blocks) * NVN_GMEM_V2_BLK_WORDS;
    p->total_words = p->l1_words + p->l2_pad_words + p->l2_words;
}

// Fill the 16-word Unified Header (at DMSH_UMA_HDR_WORD) and the L1/L2 tail (at p->l1_word_off).
// hdr16 must point to 16 uint32_t words; tail must point to p->total_words zeroed (or uninitialized) uint32_t words.
// l2_gpu_addr is the 16-byte-aligned GPU address of the L2 table (g_gmem_buf.gpuAddress + p->l2_word_off * 4),
// stored across hdr16[7] (lo) and hdr16[15] (hi) for single 128-bit vector leaf loads.
static inline void nvn_gmem_v2_fill(
    const nvn_gmem_v2_plan_t *p,
    const nvn_gmem_v2_range_t *ranges,
    size_t nr,
    uint64_t zero_bank_gpu,
    uint64_t l2_gpu_addr,
    uint32_t hdr16[DMSH_UMA_HDR_WORDS],
    uint32_t *tail)
{
    memset(hdr16, 0, DMSH_UMA_HDR_WORDS * sizeof(uint32_t));
    memset(tail, 0, p->total_words * sizeof(uint32_t));

    hdr16[0] = (uint32_t)zero_bank_gpu;
    hdr16[1] = (uint32_t)(zero_bank_gpu >> 32);
    hdr16[2] = (uint32_t)p->l1_base;
    hdr16[3] = (uint32_t)(p->l1_base >> 32);
    hdr16[4] = (uint32_t)p->l1_span;
    hdr16[5] = (uint32_t)(p->l1_span >> 32);
    hdr16[6] = p->l1_word_off;
    hdr16[7] = (uint32_t)l2_gpu_addr;
    if (p->m1_valid) {
        hdr16[8]  = (uint32_t)p->m1_delta;
        hdr16[9]  = (uint32_t)(p->m1_delta >> 32);
        hdr16[10] = (uint32_t)p->m1_lo;
        hdr16[11] = (uint32_t)(p->m1_lo >> 32);
        hdr16[12] = (uint32_t)p->m1_hi;
        hdr16[13] = (uint32_t)(p->m1_hi >> 32);
    }
    hdr16[14] = (p->active_flags & 0xFFFFu) | ((p->m1_map_idx & 0x3FFFu) << 16);
    hdr16[15] = (uint32_t)(l2_gpu_addr >> 32);

    if (!p->l1l2_valid || nr == 0) return;

    uint32_t *l1 = tail;
    uint32_t *l2 = tail + p->l1_words + p->l2_pad_words;
    uint32_t next_blk = 0;

    for (size_t i = 0; i < nr; i++) {
        uint64_t lo = ranges[i].lo;
        uint64_t hi = ranges[i].hi > NVN_GMEM_V2_MAX_VA ? NVN_GMEM_V2_MAX_VA : ranges[i].hi;
        uint64_t delta = ranges[i].delta;
        uint32_t map_idx = ranges[i].map_idx;
        if (hi <= lo) continue;

        uint32_t d_lo = (uint32_t)delta;
        uint32_t d_hi = (uint32_t)(delta >> 32);
        uint32_t h_lo = (uint32_t)hi;
        uint32_t h_hi_k = (uint32_t)((hi >> 32) & 0xFFFFu) | ((map_idx & 0x3FFFu) << 16);

        uint64_t first_full = (lo + (NVN_GMEM_V2_L1_BYTES - 1ull)) & ~(NVN_GMEM_V2_L1_BYTES - 1ull);
        uint64_t last_full_end = hi & ~(NVN_GMEM_V2_L1_BYTES - 1ull);
        if (first_full < last_full_end) {
            // Leading partial 1 MiB cell
            if (lo < first_full) {
                uint32_t c0 = (uint32_t)((lo - p->l1_base) >> NVN_GMEM_V2_L1_SHIFT);
                uint32_t blk = l1[c0];
                if (!blk) { blk = ++next_blk; l1[c0] = blk; }
                uint64_t p0 = lo >> NVN_GMEM_V2_L2_SHIFT;
                uint64_t p1 = (first_full - 1ull) >> NVN_GMEM_V2_L2_SHIFT;
                for (uint64_t pg = p0; pg <= p1; pg++) {
                    uint32_t idx = (uint32_t)(pg & (NVN_GMEM_V2_L2_PER_BLK - 1u));
                    uint32_t *leaf = l2 + ((size_t)blk * NVN_GMEM_V2_L2_PER_BLK + idx) * NVN_GMEM_V2_LEAF_WORDS;
                    leaf[0] = d_lo; leaf[1] = d_hi; leaf[2] = h_lo; leaf[3] = h_hi_k;
                }
            }
            // All full interior 1 MiB cells share 1 byte-identical 4 KiB L2 block
            uint32_t shared_blk = ++next_blk;
            uint32_t *base_leaf = l2 + ((size_t)shared_blk * NVN_GMEM_V2_L2_PER_BLK) * NVN_GMEM_V2_LEAF_WORDS;
            for (uint32_t idx = 0; idx < NVN_GMEM_V2_L2_PER_BLK; idx++) {
                uint32_t *leaf = base_leaf + (size_t)idx * NVN_GMEM_V2_LEAF_WORDS;
                leaf[0] = d_lo; leaf[1] = d_hi; leaf[2] = h_lo; leaf[3] = h_hi_k;
            }
            uint64_t full_c0 = (first_full - p->l1_base) >> NVN_GMEM_V2_L1_SHIFT;
            uint64_t full_c1 = ((last_full_end - 1ull) - p->l1_base) >> NVN_GMEM_V2_L1_SHIFT;
            for (uint64_t c = full_c0; c <= full_c1; c++) {
                l1[c] = shared_blk;
            }
            // Trailing partial 1 MiB cell
            if (last_full_end < hi) {
                uint32_t c1 = (uint32_t)(((hi - 1ull) - p->l1_base) >> NVN_GMEM_V2_L1_SHIFT);
                uint32_t blk = l1[c1];
                if (!blk) { blk = ++next_blk; l1[c1] = blk; }
                uint64_t p0 = last_full_end >> NVN_GMEM_V2_L2_SHIFT;
                uint64_t p1 = (hi - 1ull) >> NVN_GMEM_V2_L2_SHIFT;
                for (uint64_t pg = p0; pg <= p1; pg++) {
                    uint32_t idx = (uint32_t)(pg & (NVN_GMEM_V2_L2_PER_BLK - 1u));
                    uint32_t *leaf = l2 + ((size_t)blk * NVN_GMEM_V2_L2_PER_BLK + idx) * NVN_GMEM_V2_LEAF_WORDS;
                    leaf[0] = d_lo; leaf[1] = d_hi; leaf[2] = h_lo; leaf[3] = h_hi_k;
                }
            }
        } else {
            uint64_t p0 = lo >> NVN_GMEM_V2_L2_SHIFT;
            uint64_t p1 = (hi - 1ull) >> NVN_GMEM_V2_L2_SHIFT;
            for (uint64_t pg = p0; pg <= p1; pg++) {
                uint32_t c = (uint32_t)(((pg << NVN_GMEM_V2_L2_SHIFT) - p->l1_base) >> NVN_GMEM_V2_L1_SHIFT);
                uint32_t blk = l1[c];
                if (!blk) {
                    blk = ++next_blk;
                    l1[c] = blk;
                }
                uint32_t idx = (uint32_t)(pg & (NVN_GMEM_V2_L2_PER_BLK - 1u));
                uint32_t *leaf = l2 + ((size_t)blk * NVN_GMEM_V2_L2_PER_BLK + idx) * NVN_GMEM_V2_LEAF_WORDS;
                leaf[0] = d_lo;
                leaf[1] = d_hi;
                leaf[2] = h_lo;
                leaf[3] = h_hi_k;
            }
        }
    }
}

typedef struct {
    uint64_t wrap_lo;               // page-aligned inclusive start inside g_heap
    uint64_t wrap_hi;               // page-aligned exclusive end inside g_heap
    uint64_t wrap_size;             // wrap_hi - wrap_lo
    int      covered;               // count of ranges inside [heap_base, heap_base + heap_size)
    int      outside;               // count of ranges outside [heap_base, heap_base + heap_size)
    const char *fail_reason;        // non-NULL diagnostic reason on failure
} nvn_gmem_v2_heap_span_t;

// Compute the tight page-aligned GPU-mapped span [wrap_lo, wrap_hi) across all g_heap ranges,
// unioned with an optional prior wrap [prev_lo, prev_hi) for monotonic dynamic expansion,
// clamped within [heap_base, heap_base + heap_size), and checked against max_buf_len.
// Returns 1 on success, or 0 with out->fail_reason set.
static inline int nvn_gmem_v2_compute_heap_span(const nvn_gmem_v2_range_t *ranges, size_t n,
                                                uint64_t heap_base, uint64_t heap_size,
                                                uint64_t prev_lo, uint64_t prev_hi,
                                                uint64_t page_bytes, uint64_t max_buf_len,
                                                nvn_gmem_v2_heap_span_t *out) {
    if (!out) return 0;
    memset(out, 0, sizeof *out);
    if (!ranges || n == 0) { out->fail_reason = "no_ranges"; return 0; }
    if (!heap_base || !heap_size || heap_size > UINT64_MAX - heap_base) {
        out->fail_reason = "heap_bounds";
        return 0;
    }
    if (page_bytes < NVN_GMEM_V2_L2_BYTES || (page_bytes & (page_bytes - 1ull)) != 0) {
        out->fail_reason = "bad_page";
        return 0;
    }
    const uint64_t pg_mask = page_bytes - 1ull;
    if (((heap_base | heap_size) & pg_mask) != 0) {
        out->fail_reason = "heap_unaligned";
        return 0;
    }
    const uint64_t heap_end = heap_base + heap_size;
    uint64_t min_lo = UINT64_MAX, max_hi = 0;
    int covered = 0, outside = 0;
    for (size_t i = 0; i < n; i++) {
        uint64_t lo = ranges[i].lo, hi = ranges[i].hi;
        if (hi <= lo) continue;
        if (lo >= heap_base && hi <= heap_end) {
            covered++;
            if (lo < min_lo) min_lo = lo;
            if (hi > max_hi) max_hi = hi;
        } else {
            outside++;
        }
    }
    out->covered = covered;
    out->outside = outside;
    if (covered == 0) {
        out->fail_reason = "no_heap_pools";
        return 0;
    }
    if (prev_hi > prev_lo && prev_lo >= heap_base && prev_hi <= heap_end) {
        if (prev_lo < min_lo) min_lo = prev_lo;
        if (prev_hi > max_hi) max_hi = prev_hi;
    }
    uint64_t wrap_lo = min_lo & ~pg_mask;
    uint64_t wrap_hi = (max_hi <= UINT64_MAX - pg_mask) ? ((max_hi + pg_mask) & ~pg_mask) : heap_end;
    if (wrap_lo < heap_base) wrap_lo = heap_base;
    if (wrap_hi > heap_end) wrap_hi = heap_end;
    if (wrap_hi <= wrap_lo) {
        out->fail_reason = "empty_span";
        return 0;
    }
    if (wrap_hi > NVN_GMEM_V2_MAX_VA) {
        out->fail_reason = "exceeds_max_va";
        return 0;
    }
    uint64_t wrap_size = wrap_hi - wrap_lo;
    out->wrap_lo = wrap_lo;
    out->wrap_hi = wrap_hi;
    out->wrap_size = wrap_size;
    if (wrap_size > max_buf_len) {
        out->fail_reason = "exceeds_max_buf";
        return 0;
    }
    return 1;
}

// Overlay a host-wrapped single-buffer g_heap Mode 1 span onto an existing plan (explicit opt-in DM_NVN_GMEM_V2=2|ab1).
// Fails closed if sparse pools exist or the span is invalid; non-heap pools (outside > 0) are allowed to match prod-phase2-v2.
static inline int nvn_gmem_v2_apply_m1_wrap(nvn_gmem_v2_plan_t *p, int has_sparse,
                                            uint64_t wrap_lo, uint64_t wrap_hi,
                                            uint64_t wrap_delta, uint32_t m1_map_idx) {
    if (!p || has_sparse || wrap_hi <= wrap_lo || wrap_hi > NVN_GMEM_V2_MAX_VA) return 0;
    p->m1_valid = 1;
    p->m1_delta = wrap_delta;
    p->m1_lo = wrap_lo;
    p->m1_hi = wrap_hi;
    p->m1_map_idx = m1_map_idx;
    p->active_flags |= NVN_GMEM_V2_FLAG_M1;
    return 1;
}

// Compute the dynamic runtime Mode 1 g_heap wrap budget in bytes from the platform working set.
// macOS: min(working_set * 65 / 100, working_set - 3 GiB), clamped to 0 if under 3 GiB headroom.
// iOS/iPadOS: working_set * 50 / 100 (where caller passes min(os_proc_available_memory, recommendedMaxWorkingSetSize)).
// override_mb >= 0 overrides the computed budget (DM_NVN_GMEM_M1_BUDGET_MB; 0 disables Mode 1 wrap).
static inline uint64_t nvn_gmem_v2_m1_budget_bytes(uint64_t working_set_bytes, int is_ios, int64_t override_mb) {
    if (override_mb >= 0) {
        uint64_t mb = (uint64_t)override_mb;
        return (mb > (UINT64_MAX >> 20)) ? UINT64_MAX : (mb << 20);
    }
    if (working_set_bytes == 0) return 0;
    if (is_ios) {
        return (working_set_bytes / 100ull) * 50ull;
    }
    const uint64_t headroom = 3ull << 30;
    if (working_set_bytes <= headroom) return 0;
    uint64_t by_pct = (working_set_bytes / 100ull) * 65ull;
    uint64_t by_headroom = working_set_bytes - headroom;
    return by_pct < by_headroom ? by_pct : by_headroom;
}

static inline int nvn_gmem_v2_m1_within_budget(uint64_t wrap_bytes, uint64_t budget_bytes) {
    return wrap_bytes > 0 && wrap_bytes <= budget_bytes;
}

// Expansion guard: replacing an existing Mode 1 wrap of cur_wrap_bytes with new_wrap_bytes
// temporarily holds BOTH wraps in g_res simultaneously until defer_obj_release completes.
// Refuse to re-wrap whenever cur_wrap_bytes + new_wrap_bytes > budget_bytes (keeping the
// existing wrap active; GPU Option B falls back to L1/L2 for pools outside [cur_lo, cur_hi)).
static inline int nvn_gmem_v2_m1_expand_within_budget(uint64_t cur_wrap_bytes, uint64_t new_wrap_bytes, uint64_t budget_bytes) {
    if (new_wrap_bytes == 0) return 0;
    if (cur_wrap_bytes > UINT64_MAX - new_wrap_bytes) return 0;
    return (cur_wrap_bytes + new_wrap_bytes) <= budget_bytes;
}

// Fail-closed FC clamp: never dispatch FC=2 (Mode 1) when m1_valid==0 (would read all-0s from zeroed m1_hi),
// and clamp gmem_log writers to FC=1 when Mode 1 wraps multi-pool g_heap (no per-pool map_idx).
static inline int nvn_gmem_v2_clamp_fc(int req_fc, int m1_valid, int m1_is_heap, int has_gmem_log) {
    if (req_fc == 2) {
        if (!m1_valid) return 1;
        if (m1_is_heap && has_gmem_log) return 1;
    }
    return req_fc;
}
