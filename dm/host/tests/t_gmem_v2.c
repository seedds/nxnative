// Unit tests for Unified 2-level (1 MiB L1 / 4 KiB L2) gmem_map + Mode 1 m1_hook (dm/gfx/nvn/nvn_gmem_v2.h).
// Mirrors the exact shader math in GlobalToStorage.cs (FC=1 unified lookup, 5-reg zero_bank dmsh_raw_base + branchless LoadRawOff, FC=2 m1_hook).
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include "nvn_gmem_v2.h"

typedef struct {
    int      ok;
    uint64_t host;
    uint32_t map_idx;
    uint64_t hi;
    uint64_t zb;
} lookup_res_t;

// Exact CPU mirror of GlobalToStorage.cs EmitUnifiedLookup (FC=1).
static lookup_res_t sim_fc1_lookup(const uint32_t *buf, uint64_t addr, uint32_t access_bytes) {
    const uint32_t *hdr = buf + DMSH_UMA_HDR_WORD;
    uint64_t zb = (uint64_t)hdr[0] | ((uint64_t)hdr[1] << 32);
    uint64_t l1_base = (uint64_t)hdr[2] | ((uint64_t)hdr[3] << 32);
    uint64_t l1_span = (uint64_t)hdr[4] | ((uint64_t)hdr[5] << 32);
    uint32_t l1_off = hdr[6];
    uint64_t l2_gpu = (uint64_t)hdr[7] | ((uint64_t)hdr[15] << 32);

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

// Exact CPU mirror of GlobalToStorage.cs EmitMode1Lookup (FC=2).
static lookup_res_t sim_fc2_lookup(const uint32_t *buf, uint64_t addr, uint32_t access_bytes) {
    const uint32_t *hdr = buf + DMSH_UMA_HDR_WORD;
    uint64_t zb = (uint64_t)hdr[0] | ((uint64_t)hdr[1] << 32);
    uint64_t delta = (uint64_t)hdr[8] | ((uint64_t)hdr[9] << 32);
    uint64_t lo = (uint64_t)hdr[10] | ((uint64_t)hdr[11] << 32);
    uint64_t hi = (uint64_t)hdr[12] | ((uint64_t)hdr[13] << 32);
    uint32_t map_idx = hdr[14] >> 16;

    int ok = (addr >= lo) && (addr < hi) && (access_bytes <= 1u || (hi - addr) >= (uint64_t)access_bytes);
    return (lookup_res_t){ ok, addr + delta, map_idx, hi, zb };
}

// Exact CPU mirror of GlobalToStorage.cs FC=1 dmsh_raw_base + branchless LoadRawOff.
typedef struct { uint64_t b0, b1; uint32_t cut; } raw_base_t;

static raw_base_t sim_fc1_raw_base(const uint32_t *buf, uint64_t start, uint32_t max_need) {
    lookup_res_t r0 = sim_fc1_lookup(buf, start, 1);
    int ok0 = r0.ok && (max_need != 0u);
    uint64_t b0 = ok0 ? r0.host : r0.zb;
    uint64_t rem0_64 = r0.hi - start;
    uint32_t rem0 = (rem0_64 > UINT32_MAX) ? UINT32_MAX : (uint32_t)rem0_64;
    uint32_t page_split = 4096u - (uint32_t)(start & 4095u);
    uint32_t sp = ok0 ? rem0 : page_split;
    if (!max_need || sp >= max_need) {
        return (raw_base_t){ b0, b0, 4096u };
    }
    lookup_res_t r1 = sim_fc1_lookup(buf, start + sp, 1);
    uint64_t b1 = r1.ok ? (r1.host - sp) : r0.zb;
    return (raw_base_t){ b0, b1, sp };
}

static uint64_t sim_fc1_load_off(const uint32_t *buf, raw_base_t rb, uint32_t off, uint32_t access_bytes) {
    const uint32_t *hdr = buf + DMSH_UMA_HDR_WORD;
    uint64_t zb = (uint64_t)hdr[0] | ((uint64_t)hdr[1] << 32);
    int in0 = (off < rb.cut);
    uint64_t use = in0 ? rb.b0 : rb.b1;
    if (access_bytes > 1u) {
        int bad = in0 && (off + access_bytes > rb.cut) && (rb.b0 != rb.b1);
        if (bad) use = zb;
    }
    return use + off;
}

static uint32_t *build_buf(const nvn_gmem_v2_range_t *raw, size_t n, int has_sparse, int m1_outside, uint64_t zb_gpu, nvn_gmem_v2_plan_t *out_plan) {
    nvn_gmem_v2_range_t *coalesced = n ? malloc(n * sizeof *coalesced) : NULL;
    size_t nc = n ? nvn_gmem_v2_coalesce(raw, n, coalesced) : 0;
    uint32_t rad_end = DMSH_UMA_HDR_WORD + DMSH_UMA_HDR_WORDS + 512u; // simulate 1 dynamic radix node
    nvn_gmem_v2_plan(coalesced, nc, has_sparse, m1_outside, rad_end, out_plan);
    assert((out_plan->l2_word_off & 3u) == 0u); // 16-byte aligned
    uint32_t *buf = calloc((size_t)rad_end + out_plan->total_words, sizeof(uint32_t));
    assert(buf != NULL);
    nvn_gmem_v2_fill(out_plan, coalesced, nc, zb_gpu, (uint64_t)(uintptr_t)(buf + out_plan->l2_word_off), buf + DMSH_UMA_HDR_WORD, buf + rad_end);
    free(coalesced);
    return buf;
}

static void test_l1l2_boundaries_and_coalesce(void) {
    const uint64_t ZB = 0x9900000000000000ull;
    // Two adjacent ranges with same delta/map_idx (coalesce), then a different pool at a 4 KiB boundary, then a pool across a 1 MiB boundary.
    nvn_gmem_v2_range_t raw[] = {
        { 0x10000000ull, 0x10001000ull, 0x0000002000000000ull, 1 },
        { 0x10001000ull, 0x10002000ull, 0x0000002000000000ull, 1 }, // coalesces with [0]
        { 0x10002000ull, 0x10003000ull, 0x0000003000000000ull, 2 }, // adjacent 4 KiB pool, different delta
        { 0x100FF000ull, 0x10101000ull, 0x0000004000000000ull, 3 }, // straddles 1 MiB L1 boundary (0x10100000)
    };
    nvn_gmem_v2_plan_t plan;
    uint32_t *buf = build_buf(raw, 4, 0, 0, ZB, &plan);
    assert(plan.l1l2_valid == 1);
    assert(plan.l1_base == 0x10000000ull);
    assert(plan.l1_ncells == 2u);
    assert(plan.l2_blocks == 2u);
    assert(plan.m1_valid == 0); // multiple deltas + gap -> Mode 1 fails closed

    // Exact hits + map_idx extraction
    lookup_res_t r = sim_fc1_lookup(buf, 0x10000000ull, 4);
    assert(r.ok && r.host == 0x2010000000ull && r.map_idx == 1u && r.hi == 0x10002000ull);
    r = sim_fc1_lookup(buf, 0x10001FFCull, 4);
    assert(r.ok && r.host == 0x2010001FFCull && r.map_idx == 1u);
    // Straddling 4-byte access at 0x10001FFE (only 2 bytes left before 0x10002000) -> OOB!
    r = sim_fc1_lookup(buf, 0x10001FFEull, 4);
    assert(!r.ok);
    // Adjacent pool at 0x10002000
    r = sim_fc1_lookup(buf, 0x10002000ull, 16);
    assert(r.ok && r.host == 0x3010002000ull && r.map_idx == 2u);
    // Unmapped gap between 0x10003000 and 0x100FF000
    r = sim_fc1_lookup(buf, 0x10003000ull, 4);
    assert(!r.ok);
    r = sim_fc1_lookup(buf, 0x100FEFFCull, 4);
    assert(!r.ok);
    // 1 MiB boundary straddle (0x100FF000..0x10101000)
    r = sim_fc1_lookup(buf, 0x100FFFFCull, 4);
    assert(r.ok && r.host == 0x40100FFFFCull && r.map_idx == 3u && r.hi == 0x10101000ull);
    r = sim_fc1_lookup(buf, 0x10100000ull, 16);
    assert(r.ok && r.host == 0x4010100000ull && r.map_idx == 3u);
    // Before l1_base & past l1_end -> branchless miss
    assert(!sim_fc1_lookup(buf, 0x0FFFFFFCull, 4).ok);
    assert(!sim_fc1_lookup(buf, 0x10200000ull, 4).ok);

    // Mode 1 must fail closed (m1_hi == 0)
    assert(!sim_fc2_lookup(buf, 0x10000000ull, 4).ok);
    free(buf);
}

static void test_unmapped_start_lcd_straddle_and_raw_base(void) {
    const uint64_t ZB = 0x8800000000000000ull;
    // Pool starts at 0x20001000; page 0x20000000 is UNMAPPED (sparse hole / before pool start).
    // Adjacent pool at 0x20002000 has a different delta.
    nvn_gmem_v2_range_t raw[] = {
        { 0x20001000ull, 0x20002000ull, 0x0000005000000000ull, 7 },
        { 0x20002000ull, 0x20003000ull, 0x0000006000000000ull, 8 },
    };
    nvn_gmem_v2_plan_t plan;
    uint32_t *buf = build_buf(raw, 2, 1, 0, ZB, &plan);

    // Case 1: LCD-hoisted anchor at 0x20000F00 (unmapped start, split = 256 bytes), maxNeed = 512.
    raw_base_t rb = sim_fc1_raw_base(buf, 0x20000F00ull, 512u);
    assert(rb.b0 == ZB);
    assert(rb.cut == 256u);
    assert(rb.b1 == 0x20000F00ull + 0x0000005000000000ull);
    // Offset 0 (in unmapped start page) -> ZB + 0
    assert(sim_fc1_load_off(buf, rb, 0u, 4u) == ZB + 0u);
    // Offset 254 with 4-byte access (straddles 256 into mapped page) -> ZB + 254 (branchless zero)
    assert(sim_fc1_load_off(buf, rb, 254u, 4u) == ZB + 254u);
    // Offset 256 (in mapped page 0x20001000) -> exact host address!
    assert(sim_fc1_load_off(buf, rb, 256u, 16u) == 0x5020001000ull);
    // Offset 508 -> exact host address 0x50200010FC!
    assert(sim_fc1_load_off(buf, rb, 508u, 4u) == 0x50200010FCull);

    // Case 2: Mapped start at 0x20001F00 straddling into different-delta pool at 0x20002000.
    rb = sim_fc1_raw_base(buf, 0x20001F00ull, 512u);
    assert(rb.cut == 256u);
    assert(sim_fc1_load_off(buf, rb, 0u, 4u) == 0x5020001F00ull);
    assert(sim_fc1_load_off(buf, rb, 254u, 4u) == ZB + 254u); // cross-pool straddle -> zero_bank
    assert(sim_fc1_load_off(buf, rb, 256u, 4u) == 0x6020002000ull);

    // Case 3: Mapped start at 0x20002F00 straddling into unmapped tail at 0x20003000.
    rb = sim_fc1_raw_base(buf, 0x20002F00ull, 512u);
    assert(rb.cut == 256u);
    assert(sim_fc1_load_off(buf, rb, 0u, 4u) == 0x6020002F00ull);
    assert(sim_fc1_load_off(buf, rb, 256u, 4u) == ZB + 256u);

    // Case 4: maxNeed == 0 (32-bit d0 wrap signal) -> always zero_bank!
    rb = sim_fc1_raw_base(buf, 0x20001000ull, 0u);
    assert(rb.b0 == ZB && rb.b1 == ZB);
    assert(sim_fc1_load_off(buf, rb, 0u, 4u) == ZB);

    free(buf);
}

static void test_mode1_m1_hook_gating(void) {
    const uint64_t ZB = 0x7700000000000000ull;
    nvn_gmem_v2_range_t single[] = {
        { 0x40000000ull, 0x40200000ull, 0x0000001000000000ull, 5 },
    };
    nvn_gmem_v2_plan_t plan;

    // Clean single pool, no sparse, outside == 0 -> Mode 1 enabled!
    uint32_t *buf = build_buf(single, 1, 0, 0, ZB, &plan);
    assert(plan.m1_valid == 1);
    assert((plan.active_flags & NVN_GMEM_V2_FLAG_M1) != 0);
    lookup_res_t r = sim_fc2_lookup(buf, 0x40001000ull, 16);
    assert(r.ok && r.host == 0x1040001000ull && r.map_idx == 5u);
    assert(!sim_fc2_lookup(buf, 0x3FFFFFFCull, 4).ok);
    assert(!sim_fc2_lookup(buf, 0x401FFFFEull, 4).ok);
    assert(!sim_fc2_lookup(buf, 0x40200000ull, 4).ok);
    free(buf);

    // Sparse pool -> Mode 1 MUST fail closed!
    buf = build_buf(single, 1, 1, 0, ZB, &plan);
    assert(plan.m1_valid == 0);
    assert((plan.active_flags & NVN_GMEM_V2_FLAG_M1) == 0);
    assert(!sim_fc2_lookup(buf, 0x40001000ull, 4).ok);
    free(buf);

    // outside > 0 -> Mode 1 MUST fail closed!
    buf = build_buf(single, 1, 0, 1, ZB, &plan);
    assert(plan.m1_valid == 0);
    assert(!sim_fc2_lookup(buf, 0x40001000ull, 4).ok);
    free(buf);

    // Contiguous same-delta split chunks (>2 GiB pool) with distinct map_idx -> Mode 1 enabled with m1_map_idx == 0
    // so read-only shaders get FC=2 while gmem_log writers clamp to FC=1 (exact per-chunk gmem_log).
    nvn_gmem_v2_range_t same_delta_diff_idx[] = {
        { 0x40000000ull, 0x40100000ull, 0x0000001000000000ull, 1 },
        { 0x40100000ull, 0x40200000ull, 0x0000001000000000ull, 2 },
    };
    buf = build_buf(same_delta_diff_idx, 2, 0, 0, ZB, &plan);
    assert(plan.m1_valid == 1 && plan.m1_map_idx == 0u);
    assert(nvn_gmem_v2_clamp_fc(2, plan.m1_valid, plan.m1_map_idx == 0u, 0) == 2);
    assert(nvn_gmem_v2_clamp_fc(2, plan.m1_valid, plan.m1_map_idx == 0u, 1) == 1);
    r = sim_fc2_lookup(buf, 0x40101000ull, 16);
    assert(r.ok && r.host == 0x1040101000ull && r.map_idx == 0u);
    free(buf);

    // 48-bit hi == (1ull << 48) MUST clamp to NVN_GMEM_V2_MAX_VA so (hi >> 32) & 0xFFFF never wraps to 0!
    nvn_gmem_v2_range_t top_va[] = {
        { 0x0000FFFFFFFFE000ull, 1ull << 48, 0x0000000100000000ull, 9 },
    };
    buf = build_buf(top_va, 1, 0, 0, ZB, &plan);
    assert(plan.l1l2_valid == 1);
    r = sim_fc1_lookup(buf, 0x0000FFFFFFFFE000ull, 4);
    assert(r.ok && r.hi == NVN_GMEM_V2_MAX_VA && r.map_idx == 9u);
    assert(!sim_fc1_lookup(buf, NVN_GMEM_V2_MAX_VA, 4).ok);
    free(buf);

    // Empty table -> safe zero block, both FC=1 and FC=2 miss cleanly
    buf = build_buf(NULL, 0, 0, 0, ZB, &plan);
    assert(plan.l1l2_valid == 0 && plan.m1_valid == 0);
    assert(!sim_fc1_lookup(buf, 0x0ull, 4).ok);
    assert(!sim_fc2_lookup(buf, 0x0ull, 4).ok);
    free(buf);
}

static void test_m1_heap_wrap_and_clamp(void) {
    const uint64_t ZB = 0x6600000000000000ull;
    const uint64_t HEAP_BASE = 0x100000000ull;
    const uint64_t HEAP_SIZE = 0x40000000ull; // 1 GiB
    const uint64_t PAGE = 16384ull;
    const uint64_t MAX_BUF = 0x20000000ull; // 512 MiB

    // Multi-pool ranges inside g_heap (plus a non-heap pool outside g_heap) -> default plan fails Mode 1,
    // then bounded g_heap wrap enables Mode 1 over the g_heap span with single wrap_delta and m1_map_idx == 0.
    nvn_gmem_v2_range_t multi[] = {
        { HEAP_BASE + 0x00100000ull, HEAP_BASE + 0x00200000ull, 0x0000001000000000ull, 1 },
        { HEAP_BASE + 0x01000000ull, HEAP_BASE + 0x01200000ull, 0x0000002000000000ull, 2 },
        { 0x200000000ull,            0x200100000ull,            0x0000003000000000ull, 3 }, // outside g_heap
    };
    nvn_gmem_v2_heap_span_t span;
    assert(nvn_gmem_v2_compute_heap_span(multi, 3, HEAP_BASE, HEAP_SIZE, 0, 0, PAGE, MAX_BUF, &span) == 1);
    assert(span.covered == 2 && span.outside == 1);
    assert(span.wrap_lo == HEAP_BASE + 0x00100000ull);
    assert(span.wrap_hi == HEAP_BASE + 0x01200000ull);
    assert(span.wrap_size == 0x01100000ull);

    // Monotonic expansion when a later pool appears below prev_lo or above prev_hi
    nvn_gmem_v2_range_t later[] = {
        { HEAP_BASE + 0x02000000ull, HEAP_BASE + 0x02100000ull, 0x0000003000000000ull, 4 },
    };
    nvn_gmem_v2_heap_span_t span2;
    assert(nvn_gmem_v2_compute_heap_span(later, 1, HEAP_BASE, HEAP_SIZE, span.wrap_lo, span.wrap_hi, PAGE, MAX_BUF, &span2) == 1);
    assert(span2.wrap_lo == span.wrap_lo && span2.wrap_hi == HEAP_BASE + 0x02100000ull);

    // Exceeds max_buf_len -> fails cleanly
    nvn_gmem_v2_heap_span_t span_big;
    assert(nvn_gmem_v2_compute_heap_span(multi, 3, HEAP_BASE, HEAP_SIZE, 0, 0, PAGE, 0x00800000ull, &span_big) == 0);

    // Overlay wrap onto plan and verify FC=2 lookup works across the wrapped span (even with outside > 0)
    uint32_t rad_end = DMSH_UMA_HDR_WORD + DMSH_UMA_HDR_WORDS + 512u;
    nvn_gmem_v2_plan_t plan;
    nvn_gmem_v2_plan(multi, 3, 0, 0, rad_end, &plan);
    assert(plan.m1_valid == 0);
    // Sparse MUST still refuse wrap
    assert(nvn_gmem_v2_apply_m1_wrap(&plan, 1, span.wrap_lo, span.wrap_hi, 0x0000005000000000ull, 0u) == 0);
    assert(plan.m1_valid == 0);
    // Clean non-sparse wrap succeeds even when outside > 0
    uint64_t wrap_delta = 0x0000005000000000ull;
    assert(nvn_gmem_v2_apply_m1_wrap(&plan, 0, span.wrap_lo, span.wrap_hi, wrap_delta, 0u) == 1);
    assert(plan.m1_valid == 1 && (plan.active_flags & NVN_GMEM_V2_FLAG_M1));
    uint32_t *buf = calloc((size_t)rad_end + plan.total_words, sizeof(uint32_t));
    assert(buf != NULL);
    nvn_gmem_v2_fill(&plan, multi, 3, ZB, (uint64_t)(uintptr_t)(buf + plan.l2_word_off), buf + DMSH_UMA_HDR_WORD, buf + rad_end);
    lookup_res_t r = sim_fc2_lookup(buf, HEAP_BASE + 0x01000000ull, 16);
    assert(r.ok && r.host == HEAP_BASE + 0x01000000ull + wrap_delta && r.map_idx == 0u);
    assert(!sim_fc2_lookup(buf, span.wrap_lo - 4ull, 4).ok);
    assert(!sim_fc2_lookup(buf, span.wrap_hi, 4).ok);
    assert(!sim_fc2_lookup(buf, 0x200000000ull, 4).ok); // outside g_heap misses Mode 1 cleanly
    free(buf);

    // Fail-closed FC clamp invariants
    assert(nvn_gmem_v2_clamp_fc(0, 0, 0, 0) == 0);
    assert(nvn_gmem_v2_clamp_fc(1, 0, 0, 0) == 1);
    assert(nvn_gmem_v2_clamp_fc(2, 0, 0, 0) == 1); // m1_valid==0 -> MUST clamp FC=2 to FC=1!
    assert(nvn_gmem_v2_clamp_fc(2, 1, 0, 1) == 2); // single-pool m1 -> gmem_log stays exact at FC=2
    assert(nvn_gmem_v2_clamp_fc(2, 1, 1, 0) == 2); // g_heap m1, read-only -> FC=2
    assert(nvn_gmem_v2_clamp_fc(2, 1, 1, 1) == 1); // g_heap m1 + gmem_log -> MUST clamp to FC=1!
}

static void test_m1_runtime_budget_gate(void) {
    const uint64_t GiB = 1ull << 30;
    const uint64_t MiB = 1ull << 20;
    const uint64_t HEAP_BASE = 0x100000000ull;
    const uint64_t HEAP_SIZE = 8ull * GiB;
    const uint64_t PAGE = 16384ull;
    const uint64_t MAX_BUF = 8ull * GiB;

    // macOS budget: min(ws * 65%, ws - 3 GiB), clamped to 0 when ws <= 3 GiB
    assert(nvn_gmem_v2_m1_budget_bytes(0, 0, -1) == 0);
    assert(nvn_gmem_v2_m1_budget_bytes(3ull * GiB, 0, -1) == 0);
    // 10 GiB working set: 65% = 6.5 GiB < 7 GiB -> 6.5 GiB
    uint64_t b10 = nvn_gmem_v2_m1_budget_bytes(10ull * GiB, 0, -1);
    assert(b10 == (10ull * GiB / 100ull) * 65ull);
    // 5 GiB working set: 65% = 3.25 GiB > 5 - 3 = 2 GiB -> 2 GiB
    uint64_t b5 = nvn_gmem_v2_m1_budget_bytes(5ull * GiB, 0, -1);
    assert(b5 == 2ull * GiB);
    // iOS budget: 50% of available
    uint64_t bios = nvn_gmem_v2_m1_budget_bytes(4ull * GiB, 1, -1);
    assert(bios == (4ull * GiB / 100ull) * 50ull);
    // Explicit env override (DM_NVN_GMEM_M1_BUDGET_MB)
    assert(nvn_gmem_v2_m1_budget_bytes(10ull * GiB, 0, 0) == 0);
    assert(nvn_gmem_v2_m1_budget_bytes(10ull * GiB, 0, 512) == 512ull * MiB);

    // 1. Budget pass (m1=1): 256 MiB wrap <= 512 MiB budget
    uint64_t budget = nvn_gmem_v2_m1_budget_bytes(10ull * GiB, 0, 512);
    nvn_gmem_v2_range_t init_rng[] = {
        { HEAP_BASE + 0x00000000ull, HEAP_BASE + 0x08000000ull, 0x0000001000000000ull, 1 },
        { HEAP_BASE + 0x08000000ull, HEAP_BASE + 0x10000000ull, 0x0000002000000000ull, 2 },
    };
    nvn_gmem_v2_heap_span_t sp1;
    assert(nvn_gmem_v2_compute_heap_span(init_rng, 2, HEAP_BASE, HEAP_SIZE, 0, 0, PAGE, MAX_BUF, &sp1) == 1);
    assert(sp1.wrap_size == 256ull * MiB);
    assert(nvn_gmem_v2_m1_within_budget(sp1.wrap_size, budget) == 1);
    uint32_t rad_end = DMSH_UMA_HDR_WORD + DMSH_UMA_HDR_WORDS + 512u;
    nvn_gmem_v2_plan_t plan;
    nvn_gmem_v2_plan(init_rng, 2, 0, 0, rad_end, &plan);
    assert(nvn_gmem_v2_apply_m1_wrap(&plan, 0, sp1.wrap_lo, sp1.wrap_hi, 0x0000005000000000ull, 0u) == 1);
    assert(plan.m1_valid == 1);
    assert(nvn_gmem_v2_clamp_fc(2, plan.m1_valid, 1, 0) == 2);

    // 2. Budget exceed (m1=0 fail-closed): 256 MiB wrap > 128 MiB budget -> FC=2 clamps to FC=1
    uint64_t tight_budget = nvn_gmem_v2_m1_budget_bytes(10ull * GiB, 0, 128);
    assert(nvn_gmem_v2_m1_within_budget(sp1.wrap_size, tight_budget) == 0);
    nvn_gmem_v2_plan_t plan_refused;
    nvn_gmem_v2_plan(init_rng, 2, 0, 0, rad_end, &plan_refused);
    assert(plan_refused.m1_valid == 0);
    assert(nvn_gmem_v2_clamp_fc(2, plan_refused.m1_valid, 0, 0) == 1);

    // 3. Dynamic heap growth crossing budget (m1: 1 -> 0 atomic fallback):
    //    prior wrap [0, 256 MiB) was within 512 MiB budget; new pool at [640 MiB, 704 MiB) expands span to 704 MiB > 512 MiB -> m1_valid=0 -> FC=1!
    nvn_gmem_v2_range_t grown_rng[] = {
        { HEAP_BASE + 0x00000000ull, HEAP_BASE + 0x08000000ull, 0x0000001000000000ull, 1 },
        { HEAP_BASE + 0x08000000ull, HEAP_BASE + 0x10000000ull, 0x0000002000000000ull, 2 },
        { HEAP_BASE + 0x28000000ull, HEAP_BASE + 0x2C000000ull, 0x0000003000000000ull, 3 },
    };
    nvn_gmem_v2_heap_span_t sp2;
    assert(nvn_gmem_v2_compute_heap_span(grown_rng, 3, HEAP_BASE, HEAP_SIZE, sp1.wrap_lo, sp1.wrap_hi, PAGE, MAX_BUF, &sp2) == 1);
    assert(sp2.wrap_size == 704ull * MiB);
    assert(nvn_gmem_v2_m1_within_budget(sp2.wrap_size, budget) == 0);
    nvn_gmem_v2_plan_t plan_grown;
    nvn_gmem_v2_plan(grown_rng, 3, 0, 0, rad_end, &plan_grown);
    assert(plan_grown.m1_valid == 0);
    assert(nvn_gmem_v2_clamp_fc(2, plan_grown.m1_valid, 0, 0) == 1);

    // 4. Mode 1 2x-wrap expansion guard (cur_wrap_size + new_wrap_size > budget_bytes):
    //    holding both old (deferred-released) and new wraps in g_res simultaneously must not exceed budget.
    //    Example: 512 MiB budget, existing 256 MiB wrap, expanding to 320 MiB -> 256 + 320 = 576 > 512 -> refuse expand, keep existing wrap!
    assert(nvn_gmem_v2_m1_within_budget(320ull * MiB, budget) == 1);
    assert(nvn_gmem_v2_m1_expand_within_budget(256ull * MiB, 320ull * MiB, budget) == 0);
    //    Expanding 200 MiB -> 312 MiB: 200 + 312 = 512 <= 512 -> allowed
    assert(nvn_gmem_v2_m1_expand_within_budget(200ull * MiB, 312ull * MiB, budget) == 1);
    //    Zero new wrap or uint64_t overflow -> refused
    assert(nvn_gmem_v2_m1_expand_within_budget(256ull * MiB, 0, budget) == 0);
    assert(nvn_gmem_v2_m1_expand_within_budget(UINT64_MAX - 10ull, 20ull, UINT64_MAX) == 0);
    //    Keeping existing wrap active after skipping expand still yields m1_valid=1 with existing [sp1.wrap_lo, sp1.wrap_hi)
    nvn_gmem_v2_plan_t plan_kept;
    nvn_gmem_v2_plan(grown_rng, 3, 0, 0, rad_end, &plan_kept);
    assert(nvn_gmem_v2_apply_m1_wrap(&plan_kept, 0, sp1.wrap_lo, sp1.wrap_hi, 0x0000005000000000ull, 0u) == 1);
    assert(plan_kept.m1_valid == 1 && plan_kept.m1_lo == sp1.wrap_lo && plan_kept.m1_hi == sp1.wrap_hi);
    assert(nvn_gmem_v2_clamp_fc(2, plan_kept.m1_valid, 1, 0) == 2);
}

static void test_interior_l2_block_dedup(void) {
    const uint64_t ZB = 0x7700000000000000ull;
    const uint64_t MiB = 1ull << 20;
    const uint64_t KiB = 1ull << 10;
    uint32_t rad_end = DMSH_UMA_HDR_WORD + DMSH_UMA_HDR_WORDS + 512u;

    // 1. 64 MiB aligned range -> exactly 1 shared interior L2 block!
    nvn_gmem_v2_range_t r_aligned[] = {
        { 0x100000000ull, 0x100000000ull + 64ull * MiB, 0x0000005000000000ull, 7 },
    };
    nvn_gmem_v2_plan_t p1;
    nvn_gmem_v2_plan(r_aligned, 1, 0, 0, rad_end, &p1);
    assert(p1.l1_ncells == 64u);
    assert(p1.l2_blocks == 1u);
    uint32_t *buf1 = calloc((size_t)rad_end + p1.total_words, sizeof(uint32_t));
    assert(buf1 != NULL);
    nvn_gmem_v2_fill(&p1, r_aligned, 1, ZB, (uint64_t)(uintptr_t)(buf1 + p1.l2_word_off), buf1 + DMSH_UMA_HDR_WORD, buf1 + rad_end);
    // All 64 L1 entries point to block 1
    for (uint32_t c = 0; c < 64u; c++) assert(buf1[p1.l1_word_off + c] == 1u);
    lookup_res_t a0 = sim_fc1_lookup(buf1, 0x100000000ull, 16);
    lookup_res_t a1 = sim_fc1_lookup(buf1, 0x100000000ull + 33ull * MiB + 1234ull, 16);
    lookup_res_t a2 = sim_fc1_lookup(buf1, 0x100000000ull + 64ull * MiB - 16ull, 16);
    assert(a0.ok && a0.host == 0x100000000ull + 0x0000005000000000ull && a0.map_idx == 7u);
    assert(a1.ok && a1.host == 0x100000000ull + 33ull * MiB + 1234ull + 0x0000005000000000ull && a1.map_idx == 7u);
    assert(a2.ok && a2.host == 0x100000000ull + 64ull * MiB - 16ull + 0x0000005000000000ull && a2.map_idx == 7u);
    assert(!sim_fc1_lookup(buf1, 0x100000000ull + 64ull * MiB - 8ull, 16).ok);
    assert(!sim_fc1_lookup(buf1, 0x100000000ull + 64ull * MiB, 4).ok);
    free(buf1);

    // 2. Unaligned 64 MiB range (leading partial + 63 full interior + trailing partial) + adjacent range sharing the trailing partial cell:
    //    blocks = 1 (leading partial) + 1 (shared interior for 63 MiB) + 1 (shared trailing/leading partial cell) + 1 (shared interior for 4 MiB) = 4!
    nvn_gmem_v2_range_t r_unaligned[] = {
        { 0x200000000ull + 8ull * KiB, 0x200000000ull + 64ull * MiB + 16ull * KiB, 0x0000006000000000ull, 11 },
        { 0x200000000ull + 64ull * MiB + 32ull * KiB, 0x200000000ull + 69ull * MiB, 0x0000007000000000ull, 12 },
    };
    nvn_gmem_v2_plan_t p2;
    nvn_gmem_v2_plan(r_unaligned, 2, 0, 0, rad_end, &p2);
    assert(p2.l2_blocks == 4u);
    uint32_t *buf2 = calloc((size_t)rad_end + p2.total_words, sizeof(uint32_t));
    assert(buf2 != NULL);
    nvn_gmem_v2_fill(&p2, r_unaligned, 2, ZB, (uint64_t)(uintptr_t)(buf2 + p2.l2_word_off), buf2 + DMSH_UMA_HDR_WORD, buf2 + rad_end);
    // Leading partial cell
    assert(!sim_fc1_lookup(buf2, 0x200000000ull + 4ull * KiB, 4).ok);
    lookup_res_t b0 = sim_fc1_lookup(buf2, 0x200000000ull + 8ull * KiB, 4);
    assert(b0.ok && b0.host == 0x200000000ull + 8ull * KiB + 0x0000006000000000ull && b0.map_idx == 11u);
    // Interior of range 0
    lookup_res_t b1 = sim_fc1_lookup(buf2, 0x200000000ull + 30ull * MiB, 16);
    assert(b1.ok && b1.host == 0x200000000ull + 30ull * MiB + 0x0000006000000000ull && b1.map_idx == 11u);
    // Shared boundary cell: range 0 end, unmapped 16 KiB hole, range 1 start
    lookup_res_t b2 = sim_fc1_lookup(buf2, 0x200000000ull + 64ull * MiB + 12ull * KiB, 4);
    assert(b2.ok && b2.map_idx == 11u);
    assert(!sim_fc1_lookup(buf2, 0x200000000ull + 64ull * MiB + 20ull * KiB, 4).ok);
    lookup_res_t b3 = sim_fc1_lookup(buf2, 0x200000000ull + 64ull * MiB + 32ull * KiB, 4);
    assert(b3.ok && b3.host == 0x200000000ull + 64ull * MiB + 32ull * KiB + 0x0000007000000000ull && b3.map_idx == 12u);
    // Interior of range 1
    lookup_res_t b4 = sim_fc1_lookup(buf2, 0x200000000ull + 67ull * MiB, 16);
    assert(b4.ok && b4.host == 0x200000000ull + 67ull * MiB + 0x0000007000000000ull && b4.map_idx == 12u);
    assert(!sim_fc1_lookup(buf2, 0x200000000ull + 69ull * MiB, 4).ok);
    free(buf2);
}

int main(void) {
    test_l1l2_boundaries_and_coalesce();
    test_unmapped_start_lcd_straddle_and_raw_base();
    test_mode1_m1_hook_gating();
    test_m1_heap_wrap_and_clamp();
    test_m1_runtime_budget_gate();
    test_interior_l2_block_dedup();
    printf("t_gmem_v2: all passed\n");
    return 0;
}
