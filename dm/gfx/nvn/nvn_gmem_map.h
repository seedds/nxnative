// Unified 2-level (1 MiB L1 / 4 KiB L2) raw global memory directory + wide-VA (>1 TiB) 4-level radix fallback builder,
// packed inside g_gmem_buf right after the entry array (dmsh_abi.h DMSH_GMEM_HDR_WORD).
// Pure C so both nvn_mtl.m (gmem_map_ex) and dm/host/tests/t_gmem_map.c compile and test the exact same planner and layout.
#pragma once

#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "dmsh_abi.h"

#define NVN_GMEM_L1_SHIFT 20u
#define NVN_GMEM_L1_BYTES (1ull << NVN_GMEM_L1_SHIFT)
#define NVN_GMEM_L2_SHIFT 12u
#define NVN_GMEM_L2_BYTES (1ull << NVN_GMEM_L2_SHIFT)
#define NVN_GMEM_L2_PER_BLK 256u
#define NVN_GMEM_LEAF_WORDS 4u
#define NVN_GMEM_BLK_WORDS (NVN_GMEM_L2_PER_BLK * NVN_GMEM_LEAF_WORDS)
#define NVN_GMEM_MAX_SPAN (1ull << 40)                             // 1 TiB max L1 span (1,048,576 L1 cells = 4 MiB); wider VA spans use the 4-level radix fallback
#define NVN_GMEM_MAX_VA ((1ull << 48) - NVN_GMEM_L2_BYTES)         // max 48-bit hi so (hi >> 32) & 0xFFFF never wraps to 0
#define NVN_GMEM_ZERO_BANK_BYTES 16384u                            // 16 KiB shared zeroed MTLBuffer (>= 2 * 4 KiB coalescing window)

typedef struct {
    uint64_t lo;        // 4 KiB-aligned inclusive guest VA start
    uint64_t hi;        // exclusive guest VA end (<= NVN_GMEM_MAX_VA)
    uint64_t delta;     // host_gpu_addr - guest_va
    uint32_t map_idx;   // 1..16383 gmem_map entry index (for gmem_log and loop-invariant poolLo lookup)
} nvn_gmem_range_t;

typedef struct {
    uint64_t l1_base;
    uint64_t l1_span;
    uint32_t l1_ncells;
    uint32_t l2_blocks;
    uint32_t l1_word_off;    // 32-bit word offset inside g_gmem_buf
    uint32_t l2_word_off;    // 16-byte-aligned (multiple of 4) 32-bit word offset inside g_gmem_buf
    size_t   l1_words;       // >= 1 so l1[0] is always in bounds even when l1_ncells == 0
    size_t   l2_pad_words;   // 0..3 padding words between l1 and l2
    size_t   l2_words;       // (1 + l2_blocks) * 256 * 4 (block 0 is the shared zero leaf block)
    size_t   total_words;    // l1_words + l2_pad_words + l2_words
    int      l1l2_valid;
    int      need_radix;     // 1 when nr > 0 and VA span exceeds NVN_GMEM_MAX_SPAN
} nvn_gmem_plan_t;

// Coalesce sorted disjoint ranges sharing identical (delta, map_idx) and contiguous [prev.hi == cur.lo].
static inline size_t nvn_gmem_coalesce(const nvn_gmem_range_t *in, size_t n, nvn_gmem_range_t *out) {
    size_t m = 0;
    for (size_t i = 0; i < n; i++) {
        nvn_gmem_range_t r = in[i];
        if (r.hi <= r.lo || r.lo >= NVN_GMEM_MAX_VA) continue;
        if (r.hi > NVN_GMEM_MAX_VA) r.hi = NVN_GMEM_MAX_VA;
        if (m > 0 && out[m - 1].hi == r.lo && out[m - 1].delta == r.delta && out[m - 1].map_idx == r.map_idx) {
            out[m - 1].hi = r.hi;
        } else {
            out[m++] = r;
        }
    }
    return m;
}

// Plan the unified 2-level L1/L2 tail appended at tail_word_off inside g_gmem_buf.
// ranges must be sorted, disjoint, with lo < hi <= NVN_GMEM_MAX_VA (output of nvn_gmem_coalesce).
static inline void nvn_gmem_plan(
    const nvn_gmem_range_t *ranges,
    size_t nr,
    uint32_t tail_word_off,
    nvn_gmem_plan_t *p)
{
    memset(p, 0, sizeof *p);
    p->l1_word_off = tail_word_off;

    if (nr > 0) {
        uint64_t min_lo = ranges[0].lo;
        uint64_t max_hi = ranges[nr - 1].hi;
        uint64_t l1_base = min_lo & ~(NVN_GMEM_L1_BYTES - 1ull);
        uint64_t l1_end = (max_hi + (NVN_GMEM_L1_BYTES - 1ull)) & ~(NVN_GMEM_L1_BYTES - 1ull);
        uint64_t span = (l1_end > l1_base) ? (l1_end - l1_base) : 0;

        if (span > 0 && span <= NVN_GMEM_MAX_SPAN) {
            uint32_t ncells = (uint32_t)(span >> NVN_GMEM_L1_SHIFT);
            uint32_t blocks = 0;
            uint64_t last_partial_cell = UINT64_MAX;
            for (size_t i = 0; i < nr; i++) {
                uint64_t lo = ranges[i].lo;
                uint64_t hi = ranges[i].hi > NVN_GMEM_MAX_VA ? NVN_GMEM_MAX_VA : ranges[i].hi;
                if (hi <= lo) continue;
                uint64_t c0 = (lo - l1_base) >> NVN_GMEM_L1_SHIFT;
                uint64_t c1 = ((hi - 1ull) - l1_base) >> NVN_GMEM_L1_SHIFT;
                uint64_t first_full = (lo + (NVN_GMEM_L1_BYTES - 1ull)) & ~(NVN_GMEM_L1_BYTES - 1ull);
                uint64_t last_full_end = hi & ~(NVN_GMEM_L1_BYTES - 1ull);
                if (first_full < last_full_end) {
                    uint64_t full_c0 = (first_full - l1_base) >> NVN_GMEM_L1_SHIFT;
                    uint64_t full_c1 = ((last_full_end - 1ull) - l1_base) >> NVN_GMEM_L1_SHIFT;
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
        } else {
            // Wide VA span (> 1 TiB): fall back to the 4-level (9+9+9+9) radix directory covering 0..256 TiB.
            p->need_radix = 1;
        }
    }

    p->l1_words = p->l1_ncells ? (size_t)p->l1_ncells : 1u;
    uint32_t after_l1 = (uint32_t)(p->l1_word_off + p->l1_words);
    p->l2_pad_words = (4u - (after_l1 & 3u)) & 3u;
    p->l2_word_off = after_l1 + (uint32_t)p->l2_pad_words;
    p->l2_words = (size_t)(1u + p->l2_blocks) * NVN_GMEM_BLK_WORDS;
    p->total_words = p->l1_words + p->l2_pad_words + p->l2_words;
}

// Fill the 12-word Unified Header (at DMSH_GMEM_HDR_WORD) and the L1/L2 tail (at p->l1_word_off).
// l2_gpu_addr is the 16-byte-aligned GPU address of the L2 table (g_gmem_buf.gpuAddress + p->l2_word_off * 4).
// radix_word_off is 0 on the normal <=1 TiB L1/L2 path, or the L0 root word offset of the appended 4-level radix directory.
static inline void nvn_gmem_fill(
    const nvn_gmem_plan_t *p,
    const nvn_gmem_range_t *ranges,
    size_t nr,
    uint64_t zero_bank_gpu,
    uint64_t l2_gpu_addr,
    uint32_t radix_word_off,
    uint32_t hdr12[DMSH_GMEM_HDR_WORDS],
    uint32_t *tail)
{
    memset(hdr12, 0, DMSH_GMEM_HDR_WORDS * sizeof(uint32_t));
    memset(tail, 0, p->total_words * sizeof(uint32_t));

    hdr12[0] = (uint32_t)zero_bank_gpu;
    hdr12[1] = (uint32_t)(zero_bank_gpu >> 32);
    hdr12[2] = (uint32_t)p->l1_base;
    hdr12[3] = (uint32_t)(p->l1_base >> 32);
    hdr12[4] = (uint32_t)p->l1_span;
    hdr12[5] = (uint32_t)(p->l1_span >> 32);
    hdr12[6] = p->l1_word_off;
    hdr12[7] = (uint32_t)l2_gpu_addr;
    hdr12[8] = (uint32_t)(l2_gpu_addr >> 32);
    hdr12[9] = radix_word_off;

    if (!p->l1l2_valid || nr == 0) return;

    uint32_t *l1 = tail;
    uint32_t *l2 = tail + p->l1_words + p->l2_pad_words;
    uint32_t next_blk = 0;

    for (size_t i = 0; i < nr; i++) {
        uint64_t lo = ranges[i].lo;
        uint64_t hi = ranges[i].hi > NVN_GMEM_MAX_VA ? NVN_GMEM_MAX_VA : ranges[i].hi;
        uint64_t delta = ranges[i].delta;
        uint32_t map_idx = ranges[i].map_idx;
        if (hi <= lo) continue;

        uint32_t d_lo = (uint32_t)delta;
        uint32_t d_hi = (uint32_t)(delta >> 32);
        uint32_t h_lo = (uint32_t)hi;
        uint32_t h_hi_k = (uint32_t)((hi >> 32) & 0xFFFFu) | ((map_idx & 0x3FFFu) << 16);

        uint64_t first_full = (lo + (NVN_GMEM_L1_BYTES - 1ull)) & ~(NVN_GMEM_L1_BYTES - 1ull);
        uint64_t last_full_end = hi & ~(NVN_GMEM_L1_BYTES - 1ull);
        if (first_full < last_full_end) {
            // Leading partial 1 MiB cell
            if (lo < first_full) {
                uint32_t c0 = (uint32_t)((lo - p->l1_base) >> NVN_GMEM_L1_SHIFT);
                uint32_t blk = l1[c0];
                if (!blk) { blk = ++next_blk; l1[c0] = blk; }
                uint64_t p0 = lo >> NVN_GMEM_L2_SHIFT;
                uint64_t p1 = (first_full - 1ull) >> NVN_GMEM_L2_SHIFT;
                for (uint64_t pg = p0; pg <= p1; pg++) {
                    uint32_t idx = (uint32_t)(pg & (NVN_GMEM_L2_PER_BLK - 1u));
                    uint32_t *leaf = l2 + ((size_t)blk * NVN_GMEM_L2_PER_BLK + idx) * NVN_GMEM_LEAF_WORDS;
                    leaf[0] = d_lo; leaf[1] = d_hi; leaf[2] = h_lo; leaf[3] = h_hi_k;
                }
            }
            // All full interior 1 MiB cells share 1 byte-identical 4 KiB L2 block
            uint32_t shared_blk = ++next_blk;
            uint32_t *base_leaf = l2 + ((size_t)shared_blk * NVN_GMEM_L2_PER_BLK) * NVN_GMEM_LEAF_WORDS;
            for (uint32_t idx = 0; idx < NVN_GMEM_L2_PER_BLK; idx++) {
                uint32_t *leaf = base_leaf + (size_t)idx * NVN_GMEM_LEAF_WORDS;
                leaf[0] = d_lo; leaf[1] = d_hi; leaf[2] = h_lo; leaf[3] = h_hi_k;
            }
            uint64_t full_c0 = (first_full - p->l1_base) >> NVN_GMEM_L1_SHIFT;
            uint64_t full_c1 = ((last_full_end - 1ull) - p->l1_base) >> NVN_GMEM_L1_SHIFT;
            for (uint64_t c = full_c0; c <= full_c1; c++) {
                l1[c] = shared_blk;
            }
            // Trailing partial 1 MiB cell
            if (last_full_end < hi) {
                uint32_t c1 = (uint32_t)(((hi - 1ull) - p->l1_base) >> NVN_GMEM_L1_SHIFT);
                uint32_t blk = l1[c1];
                if (!blk) { blk = ++next_blk; l1[c1] = blk; }
                uint64_t p0 = last_full_end >> NVN_GMEM_L2_SHIFT;
                uint64_t p1 = (hi - 1ull) >> NVN_GMEM_L2_SHIFT;
                for (uint64_t pg = p0; pg <= p1; pg++) {
                    uint32_t idx = (uint32_t)(pg & (NVN_GMEM_L2_PER_BLK - 1u));
                    uint32_t *leaf = l2 + ((size_t)blk * NVN_GMEM_L2_PER_BLK + idx) * NVN_GMEM_LEAF_WORDS;
                    leaf[0] = d_lo; leaf[1] = d_hi; leaf[2] = h_lo; leaf[3] = h_hi_k;
                }
            }
        } else {
            uint64_t p0 = lo >> NVN_GMEM_L2_SHIFT;
            uint64_t p1 = (hi - 1ull) >> NVN_GMEM_L2_SHIFT;
            for (uint64_t pg = p0; pg <= p1; pg++) {
                uint32_t c = (uint32_t)(((pg << NVN_GMEM_L2_SHIFT) - p->l1_base) >> NVN_GMEM_L1_SHIFT);
                uint32_t blk = l1[c];
                if (!blk) {
                    blk = ++next_blk;
                    l1[c] = blk;
                }
                uint32_t idx = (uint32_t)(pg & (NVN_GMEM_L2_PER_BLK - 1u));
                uint32_t *leaf = l2 + ((size_t)blk * NVN_GMEM_L2_PER_BLK + idx) * NVN_GMEM_LEAF_WORDS;
                leaf[0] = d_lo;
                leaf[1] = d_hi;
                leaf[2] = h_lo;
                leaf[3] = h_hi_k;
            }
        }
    }
}

static inline uint32_t nvn_gmem_radix_alloc(uint32_t **rad, size_t *len, size_t *cap, uint32_t radix_base_word) {
    if (*len + 512 > *cap) {
        size_t ncap = *cap ? *cap * 2 : 4096;
        while (*len + 512 > ncap) ncap *= 2;
        uint32_t *nb = (uint32_t *)realloc(*rad, ncap * sizeof(uint32_t));
        if (!nb) return 0;
        *rad = nb;
        *cap = ncap;
    }
    uint32_t off = (uint32_t)*len;
    memset(*rad + off, 0, 512 * sizeof(uint32_t));
    *len += 512;
    return radix_base_word + off;
}

static inline void nvn_gmem_radix_fill_l3(
    uint32_t *rad, uint32_t radix_base_word, uint32_t l3_word,
    uint64_t lo, uint64_t hi, uint64_t c2_lo, uint32_t entry_k)
{
    uint64_t c2_hi = c2_lo + (1ull << 21);
    uint64_t a = lo > c2_lo ? lo : c2_lo;
    uint64_t b = hi < c2_hi ? hi : c2_hi;
    if (a >= b) return;
    uint32_t p0 = (uint32_t)((a - c2_lo) >> 12);
    uint32_t p1 = (uint32_t)((b - 1ull - c2_lo) >> 12);
    uint32_t *l3 = rad + (l3_word - radix_base_word);
    uint32_t val = 0x80000000u | entry_k;
    for (uint32_t p = p0; p <= p1; p++) l3[p] = val;
}

// Build the 4-level (9+9+9+9) 512-way radix directory rooted at radix_base_word for wide-VA (>1 TiB) tables.
// Covers 0..256 TiB at 4 KiB page granularity. Returns a malloc'd word buffer (caller frees) and sets *out_words,
// or NULL on allocation failure.
static inline uint32_t *nvn_gmem_radix_build(
    const uint8_t *entries_buf,
    int n_entries,
    uint32_t radix_base_word,
    size_t *out_words)
{
    *out_words = 0;
    if (!radix_base_word) return NULL;
    uint32_t *rad = NULL;
    size_t rlen = 0, rcap = 0;
    if (!nvn_gmem_radix_alloc(&rad, &rlen, &rcap, radix_base_word)) { free(rad); return NULL; }

    for (int k = 1; k < n_entries; k++) {
        uint64_t lo = 0, hi = 0;
        memcpy(&lo, entries_buf + (size_t)k * DMSH_GMEM_MAP_ENTRY, sizeof lo);
        memcpy(&hi, entries_buf + (size_t)k * DMSH_GMEM_MAP_ENTRY + 8, sizeof hi);
        if (hi <= lo || lo >= (1ull << 48)) continue;
        if (hi > (1ull << 48)) hi = 1ull << 48;
        uint64_t c2_0 = lo >> 21;
        uint64_t c2_1 = (hi - 1ull) >> 21;
        for (uint64_t c2 = c2_0; c2 <= c2_1; c2++) {
            uint32_t l0i = (uint32_t)((c2 >> 18) & 511u);
            uint32_t l1_w = rad[l0i];
            if (!l1_w) {
                l1_w = nvn_gmem_radix_alloc(&rad, &rlen, &rcap, radix_base_word);
                if (!l1_w) { free(rad); return NULL; }
                rad[l0i] = l1_w;
            }
            uint32_t l1i = (uint32_t)((c2 >> 9) & 511u);
            uint32_t l2_w = rad[(l1_w - radix_base_word) + l1i];
            if (!l2_w) {
                l2_w = nvn_gmem_radix_alloc(&rad, &rlen, &rcap, radix_base_word);
                if (!l2_w) { free(rad); return NULL; }
                rad[(l1_w - radix_base_word) + l1i] = l2_w;
            }
            uint32_t l2i = (uint32_t)(c2 & 511u);
            uint32_t l2_pos = (l2_w - radix_base_word) + l2i;
            uint32_t slot = rad[l2_pos];
            if (!slot) {
                rad[l2_pos] = 0x80000000u | (uint32_t)k;
            } else if (slot & 0x80000000u) {
                uint32_t prev_k = slot & (uint32_t)(DMSH_GMEM_MAP_ENTRIES - 1);
                uint32_t l3_w = nvn_gmem_radix_alloc(&rad, &rlen, &rcap, radix_base_word);
                if (!l3_w) { free(rad); return NULL; }
                rad[l2_pos] = l3_w;
                uint64_t plo = 0, phi = 0;
                memcpy(&plo, entries_buf + (size_t)prev_k * DMSH_GMEM_MAP_ENTRY, sizeof plo);
                memcpy(&phi, entries_buf + (size_t)prev_k * DMSH_GMEM_MAP_ENTRY + 8, sizeof phi);
                nvn_gmem_radix_fill_l3(rad, radix_base_word, l3_w, plo, phi, c2 << 21, prev_k);
                nvn_gmem_radix_fill_l3(rad, radix_base_word, l3_w, lo, hi, c2 << 21, (uint32_t)k);
            } else {
                nvn_gmem_radix_fill_l3(rad, radix_base_word, slot, lo, hi, c2 << 21, (uint32_t)k);
            }
        }
    }
    *out_words = rlen;
    return rad;
}
