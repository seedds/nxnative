// Unit tests for Unified 2-level (1 MiB L1 / 4 KiB L2) gmem_map + wide-VA (>1 TiB) 4-level radix fallback (dm/gfx/nvn/nvn_gmem_map.h).
// Mirrors the exact shader math in GlobalToStorage.UnifiedGmem.cs (EmitUnifiedLookup, 5-reg zero_bank dmsh_raw_base + branchless LoadRawOff).
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include "nvn_gmem_map.h"

typedef struct {
    int      ok;
    uint64_t host;
    uint32_t map_idx;
    uint64_t hi;
    uint64_t zb;
} lookup_res_t;

// Exact CPU mirror of GlobalToStorage.cs GetRawFindFunction (wide-VA >1 TiB 4-level radix fallback).
static uint32_t sim_radix_find(const uint32_t *buf, uint64_t addr, uint32_t radix_off) {
    if ((addr >> 32) >= 65536ull) return 0u;
    uint32_t v = buf[radix_off + ((addr >> 39) & 511u)];
    if ((int32_t)v > 0) v = buf[v + ((addr >> 30) & 511u)];
    if ((int32_t)v > 0) v = buf[v + ((addr >> 21) & 511u)];
    if ((int32_t)v > 0) v = buf[v + ((addr >> 12) & 511u)];
    uint32_t sel = v & (uint32_t)(DMSH_GMEM_MAP_ENTRIES - 1);
    if (!sel) return 0u;
    const uint32_t *ent = buf + (size_t)sel * 8u;
    uint64_t lo = (uint64_t)ent[0] | ((uint64_t)ent[1] << 32);
    uint64_t hi = (uint64_t)ent[2] | ((uint64_t)ent[3] << 32);
    return (addr >= lo && addr < hi) ? sel : 0u;
}

// Exact CPU mirror of GlobalToStorage.UnifiedGmem.cs EmitUnifiedLookup.
static lookup_res_t sim_lookup(const uint32_t *buf, uint64_t addr, uint32_t access_bytes) {
    const uint32_t *hdr = buf + DMSH_GMEM_HDR_WORD;
    uint64_t zb = (uint64_t)hdr[0] | ((uint64_t)hdr[1] << 32);
    uint32_t radix_off = hdr[9];
    if (radix_off != 0u) {
        uint32_t sel = sim_radix_find(buf, addr, radix_off);
        if (!sel) return (lookup_res_t){ 0, addr, 0u, 0ull, zb };
        const uint32_t *ent = buf + (size_t)sel * 8u;
        uint64_t hi = (uint64_t)ent[2] | ((uint64_t)ent[3] << 32);
        uint64_t delta = (uint64_t)ent[4] | ((uint64_t)ent[5] << 32);
        int ok = (addr < hi) && (access_bytes <= 1u || (hi - addr) >= (uint64_t)access_bytes);
        return (lookup_res_t){ ok, addr + delta, sel, hi, zb };
    }

    uint64_t l1_base = (uint64_t)hdr[2] | ((uint64_t)hdr[3] << 32);
    uint64_t l1_span = (uint64_t)hdr[4] | ((uint64_t)hdr[5] << 32);
    uint32_t l1_off = hdr[6];
    uint64_t l2_gpu = (uint64_t)hdr[7] | ((uint64_t)hdr[8] << 32);

    uint64_t rel = addr - l1_base;
    int in_span = (rel < l1_span);
    uint32_t l1_idx = (uint32_t)(rel >> 20);
    uint32_t safe_l1 = in_span ? l1_idx : 0u;
    uint32_t l2_blk = in_span ? buf[l1_off + safe_l1] : 0u;

    uint32_t l2_idx = (uint32_t)((addr >> 12) & 255u);
    uint32_t leaf_idx = (l2_blk << 8) | l2_idx;
    const uint32_t *leaf = (const uint32_t *)(uintptr_t)(l2_gpu + ((uint64_t)leaf_idx << 4));
    uint64_t delta = (uint64_t)leaf[0] | ((uint64_t)leaf[1] << 32);
    uint32_t hi_lo = leaf[2];
    uint32_t hi_hi_k = leaf[3];
    uint64_t hi = (uint64_t)hi_lo | ((uint64_t)(hi_hi_k & 0xFFFFu) << 32);
    uint32_t map_idx = hi_hi_k >> 16;

    int ok = (addr < hi) && (access_bytes <= 1u || (hi - addr) >= (uint64_t)access_bytes);
    return (lookup_res_t){ ok, addr + delta, map_idx, hi, zb };
}

// Exact CPU mirror of GlobalToStorage.cs dmsh_raw_base + branchless LoadRawOff.
typedef struct { uint64_t b0, b1; uint32_t cut; } raw_base_t;

static raw_base_t sim_raw_base(const uint32_t *buf, uint64_t start, uint32_t max_need) {
    lookup_res_t r0 = sim_lookup(buf, start, 1);
    int ok0 = r0.ok && (max_need != 0u);
    uint64_t b0 = ok0 ? r0.host : r0.zb;
    uint64_t rem0_64 = r0.hi - start;
    uint32_t rem0 = (rem0_64 > UINT32_MAX) ? UINT32_MAX : (uint32_t)rem0_64;
    uint32_t page_split = 4096u - (uint32_t)(start & 4095u);
    uint32_t sp = ok0 ? rem0 : page_split;
    if (!max_need || sp >= max_need) {
        return (raw_base_t){ b0, b0, 4096u };
    }
    lookup_res_t r1 = sim_lookup(buf, start + sp, 1);
    uint64_t b1 = r1.ok ? (r1.host - sp) : r0.zb;
    uint32_t sp_out = (b0 == b1) ? 4096u : sp;
    return (raw_base_t){ b0, b1, sp_out };
}

static uint64_t sim_load_off(const uint32_t *buf, raw_base_t rb, uint32_t off, uint32_t access_bytes) {
    const uint32_t *hdr = buf + DMSH_GMEM_HDR_WORD;
    uint64_t zb = (uint64_t)hdr[0] | ((uint64_t)hdr[1] << 32);
    if (access_bytes > 1u) {
        int in0 = (off + access_bytes <= rb.cut);
        int in1 = (off >= rb.cut);
        uint64_t use = in0 ? rb.b0 : (in1 ? rb.b1 : zb);
        return use + off;
    }
    return ((off < rb.cut) ? rb.b0 : rb.b1) + off;
}

static uint32_t *build_buf(const nvn_gmem_range_t *raw, size_t n, uint64_t zb_gpu, nvn_gmem_plan_t *out_plan) {
    size_t ent_bytes = (size_t)DMSH_GMEM_MAP_ENTRIES * DMSH_GMEM_MAP_ENTRY;
    uint8_t *entries = calloc(1, ent_bytes);
    assert(entries != NULL);
    for (int k = 1; k < DMSH_GMEM_MAP_ENTRIES; k++) memset(entries + (size_t)k * DMSH_GMEM_MAP_ENTRY, 0xff, 8);
    int max_idx = 0;
    for (size_t i = 0; i < n; i++) {
        uint32_t k = raw[i].map_idx;
        assert(k >= 1 && k < DMSH_GMEM_MAP_ENTRIES);
        if ((int)k > max_idx) max_idx = (int)k;
        uint64_t e[3] = { raw[i].lo, raw[i].hi, raw[i].delta };
        memcpy(entries + (size_t)k * DMSH_GMEM_MAP_ENTRY, e, sizeof e);
    }

    nvn_gmem_range_t *coalesced = n ? malloc(n * sizeof *coalesced) : NULL;
    size_t nc = n ? nvn_gmem_coalesce(raw, n, coalesced) : 0;
    uint32_t tail_off = DMSH_GMEM_HDR_WORD + DMSH_GMEM_HDR_WORDS;
    nvn_gmem_plan(coalesced, nc, tail_off, out_plan);
    assert((out_plan->l2_word_off & 3u) == 0u); // 16-byte aligned

    uint32_t *rad = NULL;
    size_t rlen = 0;
    uint32_t radix_off = 0;
    if (out_plan->need_radix) {
        radix_off = tail_off + (uint32_t)out_plan->total_words;
        rad = nvn_gmem_radix_build(entries, max_idx + 1, radix_off, &rlen);
        assert(rad != NULL && rlen > 0);
    }

    uint32_t *buf = calloc((size_t)tail_off + out_plan->total_words + rlen, sizeof(uint32_t));
    assert(buf != NULL);
    memcpy(buf, entries, ent_bytes);
    nvn_gmem_fill(out_plan, coalesced, nc, zb_gpu,
                  (uint64_t)(uintptr_t)(buf + out_plan->l2_word_off),
                  radix_off, buf + DMSH_GMEM_HDR_WORD, buf + tail_off);
    if (rad && rlen) memcpy(buf + tail_off + out_plan->total_words, rad, rlen * sizeof(uint32_t));

    free(entries);
    free(coalesced);
    free(rad);
    return buf;
}

static void test_l1l2_boundaries_and_coalesce(void) {
    const uint64_t ZB = 0x9900000000000000ull;
    nvn_gmem_range_t raw[] = {
        { 0x10000000ull, 0x10001000ull, 0x0000002000000000ull, 1 },
        { 0x10001000ull, 0x10002000ull, 0x0000002000000000ull, 1 }, // coalesces with [0]
        { 0x10002000ull, 0x10003000ull, 0x0000003000000000ull, 2 }, // adjacent 4 KiB pool, different delta
        { 0x100FF000ull, 0x10101000ull, 0x0000004000000000ull, 3 }, // straddles 1 MiB L1 boundary (0x10100000)
    };
    nvn_gmem_plan_t plan;
    uint32_t *buf = build_buf(raw, 4, ZB, &plan);
    assert(plan.l1l2_valid == 1 && plan.need_radix == 0);
    assert(buf[DMSH_GMEM_HDR_WORD + 9] == 0u);
    assert(plan.l1_base == 0x10000000ull);
    assert(plan.l1_ncells == 2u);
    assert(plan.l2_blocks == 2u);

    lookup_res_t r = sim_lookup(buf, 0x10000000ull, 4);
    assert(r.ok && r.host == 0x2010000000ull && r.map_idx == 1u && r.hi == 0x10002000ull);
    r = sim_lookup(buf, 0x10001FFCull, 4);
    assert(r.ok && r.host == 0x2010001FFCull && r.map_idx == 1u);
    assert(!sim_lookup(buf, 0x10001FFEull, 4).ok); // straddles end
    r = sim_lookup(buf, 0x10002000ull, 16);
    assert(r.ok && r.host == 0x3010002000ull && r.map_idx == 2u);
    assert(!sim_lookup(buf, 0x10003000ull, 4).ok);
    assert(!sim_lookup(buf, 0x100FEFFCull, 4).ok);
    r = sim_lookup(buf, 0x100FFFFCull, 4);
    assert(r.ok && r.host == 0x40100FFFFCull && r.map_idx == 3u && r.hi == 0x10101000ull);
    r = sim_lookup(buf, 0x10100000ull, 16);
    assert(r.ok && r.host == 0x4010100000ull && r.map_idx == 3u);
    assert(!sim_lookup(buf, 0x0FFFFFFCull, 4).ok);
    assert(!sim_lookup(buf, 0x10200000ull, 4).ok);
    free(buf);
}

static void test_unmapped_start_straddle_and_raw_base(void) {
    const uint64_t ZB = 0x8800000000000000ull;
    nvn_gmem_range_t raw[] = {
        { 0x20001000ull, 0x20002000ull, 0x0000005000000000ull, 7 },
        { 0x20002000ull, 0x20003000ull, 0x0000006000000000ull, 8 },
    };
    nvn_gmem_plan_t plan;
    uint32_t *buf = build_buf(raw, 2, ZB, &plan);

    // Case 1: unmapped start at 0x20000F00 (split = 256), maxNeed = 512
    raw_base_t rb = sim_raw_base(buf, 0x20000F00ull, 512u);
    assert(rb.b0 == ZB && rb.cut == 256u);
    assert(rb.b1 == 0x20000F00ull + 0x0000005000000000ull);
    assert(sim_load_off(buf, rb, 0u, 4u) == ZB + 0u);
    assert(sim_load_off(buf, rb, 254u, 4u) == ZB + 254u); // cross-boundary straddle -> zero_bank
    assert(sim_load_off(buf, rb, 256u, 16u) == 0x5020001000ull);
    assert(sim_load_off(buf, rb, 508u, 4u) == 0x50200010FCull);

    // Case 2: mapped start straddling into adjacent different-delta pool
    rb = sim_raw_base(buf, 0x20001F00ull, 512u);
    assert(rb.cut == 256u);
    assert(sim_load_off(buf, rb, 0u, 4u) == 0x5020001F00ull);
    assert(sim_load_off(buf, rb, 254u, 4u) == ZB + 254u);
    assert(sim_load_off(buf, rb, 256u, 4u) == 0x6020002000ull);

    // Case 3: mapped start straddling into unmapped tail
    rb = sim_raw_base(buf, 0x20002F00ull, 512u);
    assert(rb.cut == 256u);
    assert(sim_load_off(buf, rb, 0u, 4u) == 0x6020002F00ull);
    assert(sim_load_off(buf, rb, 256u, 4u) == ZB + 256u);

    // Case 4: maxNeed == 0 (32-bit wrap guard) -> always zero_bank
    rb = sim_raw_base(buf, 0x20001000ull, 0u);
    assert(rb.b0 == ZB && rb.b1 == ZB && rb.cut == 4096u);
    assert(sim_load_off(buf, rb, 0u, 4u) == ZB);

    free(buf);
}

static void test_interior_l2_block_dedup_and_48bit_clamp(void) {
    const uint64_t ZB = 0x7700000000000000ull;
    const uint64_t MiB = 1ull << 20;
    const uint64_t KiB = 1ull << 10;

    // 1. 64 MiB aligned range -> exactly 1 shared interior L2 block
    nvn_gmem_range_t r_aligned[] = {
        { 0x100000000ull, 0x100000000ull + 64ull * MiB, 0x0000005000000000ull, 7 },
    };
    nvn_gmem_plan_t p1;
    uint32_t *buf1 = build_buf(r_aligned, 1, ZB, &p1);
    assert(p1.l1_ncells == 64u && p1.l2_blocks == 1u);
    for (uint32_t c = 0; c < 64u; c++) assert(buf1[p1.l1_word_off + c] == 1u);
    lookup_res_t a0 = sim_lookup(buf1, 0x100000000ull, 16);
    lookup_res_t a1 = sim_lookup(buf1, 0x100000000ull + 33ull * MiB + 1234ull, 16);
    lookup_res_t a2 = sim_lookup(buf1, 0x100000000ull + 64ull * MiB - 16ull, 16);
    assert(a0.ok && a0.host == 0x100000000ull + 0x0000005000000000ull && a0.map_idx == 7u);
    assert(a1.ok && a1.host == 0x100000000ull + 33ull * MiB + 1234ull + 0x0000005000000000ull && a1.map_idx == 7u);
    assert(a2.ok && a2.host == 0x100000000ull + 64ull * MiB - 16ull + 0x0000005000000000ull && a2.map_idx == 7u);
    assert(!sim_lookup(buf1, 0x100000000ull + 64ull * MiB - 8ull, 16).ok);
    assert(!sim_lookup(buf1, 0x100000000ull + 64ull * MiB, 4).ok);
    free(buf1);

    // 2. Unaligned range + adjacent range sharing the trailing partial cell -> 4 blocks total
    nvn_gmem_range_t r_unaligned[] = {
        { 0x200000000ull + 8ull * KiB, 0x200000000ull + 64ull * MiB + 16ull * KiB, 0x0000006000000000ull, 11 },
        { 0x200000000ull + 64ull * MiB + 32ull * KiB, 0x200000000ull + 69ull * MiB, 0x0000007000000000ull, 12 },
    };
    nvn_gmem_plan_t p2;
    uint32_t *buf2 = build_buf(r_unaligned, 2, ZB, &p2);
    assert(p2.l2_blocks == 4u);
    assert(!sim_lookup(buf2, 0x200000000ull + 4ull * KiB, 4).ok);
    lookup_res_t b0 = sim_lookup(buf2, 0x200000000ull + 8ull * KiB, 4);
    assert(b0.ok && b0.host == 0x200000000ull + 8ull * KiB + 0x0000006000000000ull && b0.map_idx == 11u);
    assert(!sim_lookup(buf2, 0x200000000ull + 64ull * MiB + 20ull * KiB, 4).ok);
    lookup_res_t b3 = sim_lookup(buf2, 0x200000000ull + 64ull * MiB + 32ull * KiB, 4);
    assert(b3.ok && b3.host == 0x200000000ull + 64ull * MiB + 32ull * KiB + 0x0000007000000000ull && b3.map_idx == 12u);
    free(buf2);

    // 3. 48-bit hi == (1ull << 48) clamps to NVN_GMEM_MAX_VA so (hi >> 32) & 0xFFFF never wraps to 0
    nvn_gmem_range_t top_va[] = {
        { 0x0000FFFFFFFFE000ull, 1ull << 48, 0x0000000100000000ull, 9 },
    };
    nvn_gmem_plan_t p3;
    uint32_t *buf3 = build_buf(top_va, 1, ZB, &p3);
    assert(p3.l1l2_valid == 1);
    lookup_res_t t0 = sim_lookup(buf3, 0x0000FFFFFFFFE000ull, 4);
    assert(t0.ok && t0.hi == NVN_GMEM_MAX_VA && t0.map_idx == 9u);
    assert(!sim_lookup(buf3, NVN_GMEM_MAX_VA, 4).ok);
    free(buf3);

    // 4. Empty table -> safe zero block, clean misses
    nvn_gmem_plan_t p4;
    uint32_t *buf4 = build_buf(NULL, 0, ZB, &p4);
    assert(p4.l1l2_valid == 0 && p4.need_radix == 0);
    assert(!sim_lookup(buf4, 0ull, 4).ok);
    free(buf4);
}

static void test_wide_va_radix_fallback(void) {
    const uint64_t ZB = 0x5500000000000000ull;
    // Two pools separated by > 1 TiB (e.g. g_heap at 4 GiB and a sparse mmap at 2 TiB) plus L3-split pair in the high cluster.
    nvn_gmem_range_t wide[] = {
        { 0x0000000100000000ull, 0x0000000100010000ull, 0x0000001000000000ull, 1 },
        { 0x0000020000000000ull, 0x0000020000001000ull, 0x0000002000000000ull, 2 },
        { 0x0000020000001000ull, 0x0000020000002000ull, 0x0000003000000000ull, 3 },
    };
    nvn_gmem_plan_t plan;
    uint32_t *buf = build_buf(wide, 3, ZB, &plan);
    assert(plan.l1l2_valid == 0 && plan.need_radix == 1);
    assert(buf[DMSH_GMEM_HDR_WORD + 9] != 0u);

    lookup_res_t r0 = sim_lookup(buf, 0x0000000100000000ull, 16);
    assert(r0.ok && r0.host == 0x0000001100000000ull && r0.map_idx == 1u);
    lookup_res_t r1 = sim_lookup(buf, 0x0000020000000FFCull, 4);
    assert(r1.ok && r1.host == 0x0000022000000FFCull && r1.map_idx == 2u);
    assert(!sim_lookup(buf, 0x0000020000000FFEull, 4).ok); // straddles end of entry 2
    lookup_res_t r2 = sim_lookup(buf, 0x0000020000001000ull, 16);
    assert(r2.ok && r2.host == 0x0000023000001000ull && r2.map_idx == 3u);
    assert(!sim_lookup(buf, 0x0000010000000000ull, 4).ok); // gap between clusters
    assert(!sim_lookup(buf, 0x0001000000000000ull, 4).ok); // >= 2^48

    // Coalesced raw_base straddle across adjacent wide-VA L3-split pools works identically
    raw_base_t rb = sim_raw_base(buf, 0x0000020000000F00ull, 512u);
    assert(rb.cut == 256u);
    assert(sim_load_off(buf, rb, 0u, 4u) == 0x0000022000000F00ull);
    assert(sim_load_off(buf, rb, 254u, 4u) == ZB + 254u);
    assert(sim_load_off(buf, rb, 256u, 4u) == 0x0000023000001000ull);
    free(buf);
}

int main(void) {
    test_l1l2_boundaries_and_coalesce();
    test_unmapped_start_straddle_and_raw_base();
    test_interior_l2_block_dedup_and_48bit_clamp();
    test_wide_va_radix_fallback();
    printf("t_gmem_map: all passed\n");
    return 0;
}
