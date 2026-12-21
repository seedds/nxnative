// Unit tests for Track 3A lazy tight-span placement MTLHeap allocator (dm/gfx/nvn/nvn_pool_heap.h).
#include <assert.h>
#include <stdio.h>
#include <stdint.h>
#include "../../gfx/nvn/nvn_pool_heap.h"

#define MB(x) ((uint64_t)(x) << 20)
#define KB(x) ((uint64_t)(x) << 10)

// Helper simulating host's prepare + lazy tight heap creation flow.
static int sim_alloc(ph_mgr_t *m, uint64_t pool_id,
                     uint64_t nvn_off, uint64_t nvn_size,
                     uint64_t mtl_size, uint64_t mtl_align, uint8_t comp,
                     ph_heap_t **heap_out, uint64_t *mtl_off_out, uint64_t *tid_out) {
    ph_heap_plan_t plan = {0, 0, 0};
    ph_heap_t *h = NULL;
    int st = ph_mgr_prepare(m, pool_id, nvn_off, nvn_size, mtl_size, mtl_align, comp, 0,
                            &h, mtl_off_out, tid_out, &plan);
    if (st == PH_ALLOC_NEED_HEAP) {
        h = ph_mgr_create_heap(m, pool_id, plan.heap_base, plan.nvn_cap, plan.heap_cap, comp, NULL);
        assert(h != NULL);
        st = ph_heap_alloc(m, h, nvn_off, nvn_size, mtl_size, mtl_align, mtl_off_out, tid_out);
    }
    if (heap_out) *heap_out = h;
    return st;
}

static void test_singleton_zero_heaps(void) {
    ph_mgr_t m;
    ph_mgr_init(&m);

    // Three disjoint textures in the same pool -> all singletons, 0 heaps allocated!
    uint64_t off = 0, s1 = 0, s2 = 0, s3 = 0;
    ph_heap_t *h = NULL;
    assert(sim_alloc(&m, 0x1000, MB(0), MB(4), MB(4), KB(64), 0, &h, &off, &s1) == PH_ALLOC_SINGLETON);
    assert(h == NULL && s1 != 0);
    assert(sim_alloc(&m, 0x1000, MB(4), MB(8), MB(8), KB(64), 0, &h, &off, &s2) == PH_ALLOC_SINGLETON);
    assert(h == NULL && s2 != 0 && s2 != s1);
    assert(sim_alloc(&m, 0x1000, MB(16), MB(2), MB(2), KB(64), 0, &h, &off, &s3) == PH_ALLOC_SINGLETON);
    assert(h == NULL && s3 != 0);

    assert(m.stats.singletons_total == 3);
    assert(m.stats.live_singletons == 3);
    assert(m.stats.live_heaps == 0);
    assert(m.stats.live_heap_bytes == 0);
    assert(m.stats.placed_total == 0);

    // Unregistering a singleton decrements live_singletons.
    assert(ph_mgr_unregister_singleton(&m, s2) == 1);
    assert(m.stats.live_singletons == 2);
    assert(ph_mgr_unregister_singleton(&m, s2) == 0);

    // Re-allocating at freed [4 MiB, 12 MiB) is still a singleton (0 heaps).
    uint64_t s2b = 0;
    assert(sim_alloc(&m, 0x1000, MB(4), MB(8), MB(8), KB(64), 0, &h, &off, &s2b) == PH_ALLOC_SINGLETON);
    assert(m.stats.live_heaps == 0);
    assert(m.stats.live_singletons == 3);

    ph_mgr_destroy(&m);
}

static void test_same_offset_tight_heap_and_savings(void) {
    ph_mgr_t m;
    ph_mgr_init(&m);

    // 1st texture at 4 MiB (8 MiB) -> singleton (0 heaps).
    ph_heap_t *h1 = NULL;
    uint64_t off1 = 0, tid1 = 0;
    assert(sim_alloc(&m, 0x1000, MB(4), MB(8), MB(8), KB(64), 0, &h1, &off1, &tid1) == PH_ALLOC_SINGLETON);
    assert(m.stats.live_heaps == 0);

    // 2nd texture at exact same offset 4 MiB (4 MiB) -> promotes to 1 tight heap of max(4, 8) = 8 MiB!
    ph_heap_t *h2 = NULL;
    uint64_t off2 = 0, tid2 = 0;
    assert(sim_alloc(&m, 0x1000, MB(4), MB(4), MB(4), KB(64), 0, &h2, &off2, &tid2) == PH_ALLOC_PLACED);
    assert(h2 != NULL);
    assert(h2->chunk_base == MB(4));
    assert(h2->heap_cap == MB(8));
    assert(off2 == 0);
    assert(m.stats.live_heaps == 1);
    assert(m.stats.live_heap_bytes == MB(8));
    assert(m.stats.live_tex_sum_bytes == MB(4));

    // 3rd and 4th aliases at same offset 4 MiB (8 MiB each) -> share the exact same 8 MiB tight heap!
    ph_heap_t *h3 = NULL, *h4 = NULL;
    uint64_t off3 = 0, tid3 = 0, off4 = 0, tid4 = 0;
    assert(sim_alloc(&m, 0x1000, MB(4), MB(8), MB(8), KB(64), 0, &h3, &off3, &tid3) == PH_ALLOC_PLACED);
    assert(h3 == h2 && off3 == 0);
    assert(sim_alloc(&m, 0x1000, MB(4), MB(8), MB(8), KB(64), 0, &h4, &off4, &tid4) == PH_ALLOC_PLACED);
    assert(h4 == h2 && off4 == 0);

    // 1 tight heap (8 MiB) holding 20 MiB of live textures -> saved_mb = 12 MiB > 0!
    assert(m.stats.live_heaps == 1);
    assert(m.stats.live_heap_bytes == MB(8));
    assert(m.stats.live_tex_sum_bytes == MB(20));
    assert(m.stats.live_tex_sum_bytes > m.stats.live_heap_bytes);

    // Non-overlapping texture at 20 MiB -> singleton (still 1 heap!).
    ph_heap_t *h5 = NULL;
    uint64_t off5 = 0, tid5 = 0;
    assert(sim_alloc(&m, 0x1000, MB(20), MB(4), MB(4), KB(64), 0, &h5, &off5, &tid5) == PH_ALLOC_SINGLETON);
    assert(m.stats.live_heaps == 1);

    ph_mgr_destroy(&m);
}

static void test_larger_alias_new_tight_heap_and_empty_release(void) {
    ph_mgr_t m;
    ph_mgr_init(&m);

    // Singleton 4 MiB at offset 0.
    uint64_t off = 0, s1 = 0, t2 = 0, t3 = 0, t4 = 0, t5 = 0;
    ph_heap_t *hs = NULL, *h1 = NULL, *h2 = NULL, *h3 = NULL;
    assert(sim_alloc(&m, 0x2000, 0, MB(4), MB(4), KB(64), 0, &hs, &off, &s1) == PH_ALLOC_SINGLETON);

    // 2nd alias 4 MiB -> tight heap h1 of 4 MiB.
    assert(sim_alloc(&m, 0x2000, 0, MB(4), MB(4), KB(64), 0, &h1, &off, &t2) == PH_ALLOC_PLACED);
    assert(h1->heap_cap == MB(4) && off == 0);

    // 3rd alias 12 MiB (LARGER than h1!) -> spawns new tight heap h2 of 12 MiB without corrupting h1/t2!
    assert(sim_alloc(&m, 0x2000, 0, MB(12), MB(12), KB(64), 0, &h2, &off, &t3) == PH_ALLOC_PLACED);
    assert(h2 != NULL && h2 != h1 && h2->heap_cap == MB(12) && off == 0);
    assert(m.stats.live_heaps == 2);
    assert(m.stats.live_heap_bytes == MB(16));
    assert(m.stats.live_placed == 2);
    assert(h1->nentries == 1);

    // 4th alias 12 MiB -> reuses h2!
    assert(sim_alloc(&m, 0x2000, 0, MB(12), MB(12), KB(64), 0, &h3, &off, &t4) == PH_ALLOC_PLACED);
    assert(h3 == h2 && off == 0);
    assert(m.stats.live_heaps == 2);

    // Free t2 (the only texture in h1) with empty-release -> h1 is detached and freed!
    void *dref = NULL;
    assert(ph_heap_free_ex(&m, h1, t2, &dref) == 1);
    assert(m.stats.live_heaps == 1);
    assert(m.stats.live_heap_bytes == MB(12));
    assert(m.stats.live_placed == 2);
    assert(m.stats.live_tex_sum_bytes == MB(24));

    // Free t3 (h2 still has t4) -> h2 stays alive.
    assert(ph_heap_free_ex(&m, h2, t3, &dref) == 1);
    assert(m.stats.live_heaps == 1);

    // Free t4 (last entry in h2) -> h2 is detached and freed!
    assert(ph_heap_free_ex(&m, h2, t4, &dref) == 1);
    assert(m.stats.live_heaps == 0);
    assert(m.stats.live_heap_bytes == 0);
    assert(m.stats.live_placed == 0);
    assert(m.stats.live_tex_sum_bytes == 0);

    // Singleton s1 is still live, so a new overlapping 4 MiB texture still promotes cleanly.
    ph_heap_t *h4 = NULL;
    assert(sim_alloc(&m, 0x2000, 0, MB(4), MB(4), KB(64), 0, &h4, &off, &t5) == PH_ALLOC_PLACED);
    assert(h4 != NULL && h4->heap_cap == MB(4) && m.stats.live_heaps == 1);

    ph_mgr_destroy(&m);
}

static void test_inflation_neighbor_safety_and_fallback(void) {
    ph_mgr_t m;
    ph_mgr_init(&m);

    // Small 4 MiB heap to exercise conflict-graph relocation and fallback under infl > 1.0 (e.g. 1.5x).
    ph_heap_t *h = ph_mgr_create_heap(&m, 0x2000, 0, MB(4), MB(4), 0, NULL);
    assert(h != NULL);

    // Texture A: NVN [0, 1 MiB), Metal size 1.5 MiB (infl = 1.50). Lands at mtl [0, 1.5 MiB).
    uint64_t offA = 0, tidA = 0;
    assert(ph_heap_alloc(&m, h, 0, MB(1), KB(1536), KB(64), &offA, &tidA) == PH_ALLOC_PLACED);
    assert(offA == 0);

    // Texture B: NVN [1 MiB, 2 MiB) (DISJOINT from A -> simultaneously live!).
    // Preferred mtl_off = 1 MiB would collide with A's [0, 1.5 MiB)!
    // Conflict-graph must relocate B to >= 1.5 MiB (1536 KiB) so it NEVER corrupts A.
    uint64_t offB = 0, tidB = 0;
    assert(ph_heap_alloc(&m, h, MB(1), MB(1), MB(1), KB(64), &offB, &tidB) == PH_ALLOC_PLACED);
    assert(offB >= KB(1536));
    assert(!ph_ranges_overlap(offA, offA + KB(1536), offB, offB + MB(1)));

    // Texture C: NVN [2 MiB, 3 MiB) (DISJOINT from A and B), Metal size 1.5 MiB.
    // Remaining space in 4 MiB heap is [2.5 MiB, 4 MiB) = 1.5 MiB -> fits at 2.5 MiB!
    uint64_t offC = 0, tidC = 0;
    assert(ph_heap_alloc(&m, h, MB(2), MB(1), KB(1536), KB(64), &offC, &tidC) == PH_ALLOC_PLACED);
    assert(offC == KB(2560));
    assert(!ph_ranges_overlap(offA, offA + KB(1536), offC, offC + KB(1536)));
    assert(!ph_ranges_overlap(offB, offB + MB(1), offC, offC + KB(1536)));

    // Texture D: NVN [3 MiB, 4 MiB) (DISJOINT from A, B, C), Metal size 1 MiB.
    // Heap is completely covered by A+B+C (4 MiB) -> MUST return PH_ALLOC_FALLBACK!
    uint64_t offD = 999, tidD = 999;
    assert(ph_heap_alloc(&m, h, MB(3), MB(1), MB(1), KB(64), &offD, &tidD) == PH_ALLOC_FALLBACK);
    assert(m.stats.fallback_total == 1);

    // Texture E: NVN [0, 4 MiB) OVERLAPS A, B, and C (mutually exclusive transient alias!).
    // It has ZERO conflicts and can be placed at 0 with Metal size 4 MiB!
    uint64_t offE = 0, tidE = 0;
    assert(ph_heap_alloc(&m, h, 0, MB(4), MB(4), KB(64), &offE, &tidE) == PH_ALLOC_PLACED);
    assert(offE == 0);

    // Free B -> B's slot [1.5 MiB, 2.5 MiB) is now free, so D fits there!
    assert(ph_heap_free(&m, h, tidB) == 1);
    assert(ph_heap_alloc(&m, h, MB(3), MB(1), MB(1), KB(64), &offD, &tidD) == PH_ALLOC_PLACED);
    assert(offD == KB(1536));
    assert(!ph_ranges_overlap(offA, offA + KB(1536), offD, offD + MB(1)));
    assert(!ph_ranges_overlap(offC, offC + KB(1536), offD, offD + MB(1)));

    ph_mgr_destroy(&m);
}

static void test_valid_segments_and_sanitize(void) {
    ph_mgr_t m;
    ph_mgr_init(&m);

    // Compressed heap (DM_NVN_POOL_HEAP=2)
    ph_heap_t *h = ph_mgr_create_heap(&m, 0x3000, 0, MB(16), MB(16), 1, NULL);
    assert(h != NULL);

    uint64_t off1 = 0, tid1 = 0;
    uint64_t off2 = 0, tid2 = 0;
    assert(ph_heap_alloc(&m, h, 0, MB(4), MB(4), KB(64), &off1, &tid1) == PH_ALLOC_PLACED);
    assert(ph_heap_alloc(&m, h, 0, MB(2), MB(2), KB(64), &off2, &tid2) == PH_ALLOC_PLACED);

    // Initially unwritten -> both need sanitize.
    assert(ph_heap_needs_sanitize(h, 0, MB(4), tid1) == 1);
    assert(ph_heap_needs_sanitize(h, 0, MB(2), tid2) == 1);

    // tid1 writes [0, 4 MiB) -> tid1 valid, tid2 invalid.
    ph_heap_mark_valid(h, 0, MB(4), tid1);
    assert(ph_heap_is_valid_range(h, 0, MB(4), tid1) == 1);
    assert(ph_heap_needs_sanitize(h, 0, MB(4), tid1) == 0);
    assert(ph_heap_needs_sanitize(h, 0, MB(2), tid2) == 1);

    // tid2 overwrites middle [1 MiB, 3 MiB) -> splits tid1 into [0,1) and [3,4).
    ph_heap_mark_valid(h, MB(1), MB(3), tid2);
    assert(h->nvalid == 3);
    assert(ph_heap_is_valid_range(h, 0, MB(4), tid1) == 0);
    assert(ph_heap_needs_sanitize(h, 0, MB(4), tid1) == 1);
    assert(ph_heap_is_valid_range(h, MB(1), MB(3), tid2) == 1);
    assert(ph_heap_is_valid_range(h, 0, MB(1), tid1) == 1);
    assert(ph_heap_is_valid_range(h, MB(3), MB(4), tid1) == 1);

    // tid1 rewrites [0, 4 MiB) -> coalesces back to 1 segment.
    ph_heap_mark_valid(h, 0, MB(4), tid1);
    assert(h->nvalid == 1);
    assert(ph_heap_is_valid_range(h, 0, MB(4), tid1) == 1);

    // Freeing tid1 drops its valid segments.
    assert(ph_heap_free(&m, h, tid1) == 1);
    assert(h->nvalid == 0);
    assert(ph_heap_is_valid_range(h, 0, MB(4), tid1) == 0);

    // Uncompressed heap never needs sanitize.
    ph_heap_t *hu = ph_mgr_create_heap(&m, 0x3000, 0, MB(16), MB(16), 0, NULL);
    assert(ph_heap_needs_sanitize(hu, 0, MB(4), 99) == 0);

    // Same (pf,w,h) alias sharing vs different (pf,w,h) invalidation:
    uint64_t offA = 0, tidA = 0, offB = 0, tidB = 0, offC = 0, tidC = 0;
    const uint64_t key_same = 0x1111222233334444ull;
    const uint64_t key_diff = 0x5555666677778888ull;
    assert(ph_heap_alloc(&m, h, 0, MB(4), MB(4), KB(64), &offA, &tidA) == PH_ALLOC_PLACED);
    assert(ph_heap_alloc(&m, h, 0, MB(4), MB(4), KB(64), &offB, &tidB) == PH_ALLOC_PLACED);
    assert(ph_heap_alloc(&m, h, 0, MB(4), MB(4), KB(64), &offC, &tidC) == PH_ALLOC_PLACED);
    assert(tidA != tidB && tidB != tidC);
    ph_heap_set_valid_key(h, tidA, key_same);
    ph_heap_set_valid_key(h, tidB, key_same);
    ph_heap_set_valid_key(h, tidC, key_diff);

    // A writes [0, 4 MiB) -> B (same valid_key) is ALSO valid without sanitize, C (different valid_key) is invalid!
    ph_heap_mark_valid(h, 0, MB(4), key_same);
    assert(ph_heap_is_valid_range(h, 0, MB(4), key_same) == 1);
    assert(ph_heap_needs_sanitize(h, 0, MB(4), key_same) == 0);
    assert(ph_heap_is_valid_range(h, 0, MB(4), key_diff) == 0);
    assert(ph_heap_needs_sanitize(h, 0, MB(4), key_diff) == 1);

    // Freeing A while B (same valid_key) is still live MUST keep key_same valid for B!
    assert(ph_heap_free(&m, h, tidA) == 1);
    assert(ph_heap_is_valid_range(h, 0, MB(4), key_same) == 1);

    // C (different valid_key) writes [0, 4 MiB) -> invalidates key_same (B) and makes key_diff (C) valid!
    ph_heap_mark_valid(h, 0, MB(4), key_diff);
    assert(ph_heap_is_valid_range(h, 0, MB(4), key_same) == 0);
    assert(ph_heap_needs_sanitize(h, 0, MB(4), key_same) == 1);
    assert(ph_heap_is_valid_range(h, 0, MB(4), key_diff) == 1);

    // Freeing C (last entry with key_diff) drops key_diff's valid segments.
    assert(ph_heap_free(&m, h, tidC) == 1);
    assert(ph_heap_is_valid_range(h, 0, MB(4), key_diff) == 0);
    assert(ph_heap_free(&m, h, tidB) == 1);

    ph_mgr_destroy(&m);
}

static void test_pool_detach_clears_heaps_and_singletons(void) {
    ph_mgr_t m;
    ph_mgr_init(&m);

    uint64_t off = 0, s1 = 0, s2 = 0;
    ph_heap_t *h = NULL;
    assert(sim_alloc(&m, 0x4000, 0, MB(4), MB(4), KB(64), 0, &h, &off, &s1) == PH_ALLOC_SINGLETON);
    assert(sim_alloc(&m, 0x5000, 0, MB(4), MB(4), KB(64), 0, &h, &off, &s2) == PH_ALLOC_SINGLETON);
    ph_heap_t *h1 = ph_mgr_create_heap(&m, 0x4000, 0, MB(4), MB(4), 0, NULL);
    ph_heap_t *h2 = ph_mgr_create_heap(&m, 0x5000, 0, MB(4), MB(4), 0, NULL);
    (void)h1; (void)h2;
    assert(m.stats.live_singletons == 2);
    assert(m.stats.live_heaps == 2);

    // Detach pool 0x4000 -> clears both its singleton range and its empty heap; pool 0x5000 intact.
    assert(ph_mgr_detach_pool(&m, 0x4000, NULL, NULL) == 1);
    assert(m.stats.live_singletons == 1);
    assert(m.stats.live_heaps == 1);

    ph_mgr_destroy(&m);
}

int main(void) {
    test_singleton_zero_heaps();
    test_same_offset_tight_heap_and_savings();
    test_larger_alias_new_tight_heap_and_empty_release();
    test_inflation_neighbor_safety_and_fallback();
    test_valid_segments_and_sanitize();
    test_pool_detach_clears_heaps_and_singletons();
    printf("t_pool_heap: all tests passed\n");
    return 0;
}
