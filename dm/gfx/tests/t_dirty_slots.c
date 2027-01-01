#include "../nvn/nvn_dirty.h"
#include "../../host/dm.h"
#include <sys/mman.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <stdatomic.h>

module_t *g_mod;
int g_nmod;
module_t *module_of(const void *p) { (void)p; return NULL; }
void crash_install(void);

static int g_fail;
#define EXPECT(name, want, got) do { \
    long long want_ = (long long)(want), got_ = (long long)(got); \
    printf("%-52s expected %-4lld → got %-4lld %s\n", name, want_, got_, want_ == got_ ? "✓" : "✗"); \
    if (want_ != got_) g_fail++; \
} while (0)

static void *page_map(void) {
    void *p = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (p == MAP_FAILED) { perror("mmap"); exit(2); }
    return p;
}

enum { GUEST_PAGE_SIZE = 0x1000, CACHE_PROBE_SIZE = 16 };
enum overlap_layout {
    EARLIER_RANGE_ENDS_SOONER,
    EARLIER_RANGE_STARTS_LATER,
};

// Adjacent pools can share a host page after rounding, but only a protected
// descriptor receives a generation on the write fault. Warming the other
// descriptor must not change which range a subsequent lookup selects.
static void *test_shared_page_cache(void *arg) {
    enum overlap_layout layout = (enum overlap_layout)(intptr_t)arg;
    size_t page_size = (size_t)getpagesize();
    size_t mapping_size = 4 * page_size;
    uint8_t *mapping = mmap(NULL, mapping_size, PROT_READ | PROT_WRITE,
                           MAP_PRIVATE | MAP_ANON, -1, 0);
    if (mapping == MAP_FAILED) {
        perror("mmap");
        exit(2);
    }

    uint8_t *first_pool;
    uint8_t *second_pool;
    const void *second_pool_only_span;
    size_t first_pool_size;
    size_t second_pool_size;
    const char *description;
    if (layout == EARLIER_RANGE_STARTS_LATER) {
        first_pool = mapping + 2 * page_size - GUEST_PAGE_SIZE;
        first_pool_size = GUEST_PAGE_SIZE;
        second_pool = mapping;
        second_pool_size = 2 * page_size - GUEST_PAGE_SIZE;
        second_pool_only_span = mapping;
        description = "earlier range starts later";
    } else {
        first_pool = mapping;
        first_pool_size = page_size - GUEST_PAGE_SIZE;
        second_pool = mapping + page_size - GUEST_PAGE_SIZE;
        second_pool_size = 2 * page_size;
        second_pool_only_span = mapping + page_size;
        description = "earlier range ends sooner";
    }

    nvn_dirty_add_range(first_pool, first_pool_size);
    // Establish the first descriptor before its overlapping neighbour exists,
    // so the fixture also works against a process-global last-range cache.
    const void *first_range = nvn_dirty_span(first_pool, CACHE_PROBE_SIZE);
    nvn_dirty_add_range(second_pool, second_pool_size);
    uint64_t stamp = nvn_dirty_now();
    nvn_dirty_protect(first_pool, CACHE_PROBE_SIZE);
    const void *other_range = nvn_dirty_span(second_pool_only_span, page_size);
    first_pool[0] = 7;

    printf("lookup cache, shared page (%s):\n", description);
    EXPECT("warmed a different containing descriptor", 1, first_range != other_range);
    EXPECT("cached lookup still detects the write", 1,
           nvn_dirty_since(first_pool, CACHE_PROBE_SIZE, stamp));
    EXPECT("cached lookup preserves the first containing range", 1,
           nvn_dirty_span(first_pool, CACHE_PROBE_SIZE) == first_range);

    nvn_dirty_remove_range(first_pool);
    nvn_dirty_remove_range(second_pool);
    munmap(mapping, mapping_size);
    return NULL;
}

enum cache_reuse_phase {
    CACHE_NOT_WARMED,
    CACHE_WARMED,
    REGISTRY_UPDATED,
};

typedef struct {
    const void *probe_address;
    const void *expected_range;
    _Atomic int phase;
    int matched;
} cache_reuse_test_t;

static void *cache_reuse_reader(void *arg) {
    cache_reuse_test_t *test = arg;
    // Warm this thread's cache while only the later slot contains the span.
    nvn_dirty_span(test->probe_address, CACHE_PROBE_SIZE);
    atomic_store(&test->phase, CACHE_WARMED);
    while (atomic_load(&test->phase) != REGISTRY_UPDATED) {
        usleep(100);
    }
    test->matched = nvn_dirty_span(test->probe_address, CACHE_PROBE_SIZE) == test->expected_range;
    return NULL;
}

static void test_cache_slot_reuse(void) {
    size_t page_size = (size_t)getpagesize();
    size_t mapping_size = 4 * page_size;
    uint8_t *mapping = mmap(NULL, mapping_size, PROT_READ | PROT_WRITE,
                           MAP_PRIVATE | MAP_ANON, -1, 0);
    if (mapping == MAP_FAILED) {
        perror("mmap");
        exit(2);
    }

    uint8_t *later_pool = mapping + 2 * page_size;
    nvn_dirty_add_range(mapping, page_size);
    nvn_dirty_add_range(later_pool, 2 * page_size);
    const void *first_slot = nvn_dirty_span(mapping, CACHE_PROBE_SIZE);
    const void *later_slot = nvn_dirty_span(later_pool, 2 * page_size);
    nvn_dirty_remove_range(mapping);

    uint8_t *replacement_pool = later_pool + GUEST_PAGE_SIZE;
    cache_reuse_test_t test = {
        .probe_address = replacement_pool,
        .expected_range = first_slot,
        .phase = CACHE_NOT_WARMED,
    };
    pthread_t reader;
    if (pthread_create(&reader, NULL, cache_reuse_reader, &test)) {
        exit(2);
    }
    while (atomic_load(&test.phase) != CACHE_WARMED) {
        usleep(100);
    }

    // Reuse the earlier slot with a pool overlapping the reader's cached range.
    nvn_dirty_add_range(replacement_pool, page_size - GUEST_PAGE_SIZE);
    atomic_store(&test.phase, REGISTRY_UPDATED);
    pthread_join(reader, NULL);
    EXPECT("slot reuse invalidates another thread's cached selection", 1, test.matched);
    EXPECT("reused earlier slot is the canonical match", 1,
           nvn_dirty_span(replacement_pool, CACHE_PROBE_SIZE) == first_slot);

    nvn_dirty_remove_range(replacement_pool);
    EXPECT("retiring a cached match falls back to the remaining range", 1,
           nvn_dirty_span(replacement_pool, CACHE_PROBE_SIZE) == later_slot);
    nvn_dirty_remove_range(later_pool);
    munmap(mapping, mapping_size);
}

// Sparse page-table walks coalesce consecutive physical pages even across
// adjacent memory pools; tracking, protection, sparse-write accounting, and
// dirty checks must cover every range in the run and still treat real gaps as
// untracked.
static void test_adjacent_multi_range_span(void) {
    size_t pg = (size_t)getpagesize();
    size_t map_sz = 6 * pg;
    uint8_t *blk = mmap(NULL, map_sz, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (blk == MAP_FAILED) { perror("mmap"); exit(2); }
    uint8_t *p1 = blk, *p2 = blk + 2 * pg, *p3 = blk + 5 * pg;
    nvn_dirty_add_range(p1, 2 * pg);
    nvn_dirty_add_range(p2, 2 * pg);
    nvn_dirty_add_range(p3, pg);

    EXPECT("contiguous multi-pool span is tracked", 1, nvn_dirty_tracked(blk, 4 * pg));
    EXPECT("span with an untracked gap is not tracked", 0, nvn_dirty_tracked(blk, 6 * pg));

    nvn_dirty_protect(blk, 4 * pg);
    uint64_t stamp = nvn_dirty_now();
    const void *span = NULL;
    EXPECT("clean contiguous multi-pool span reports clean", 0, nvn_dirty_since_cached(&span, blk, 4 * pg, stamp));
    EXPECT("span with an untracked gap stays conservatively dirty", 1, nvn_dirty_since_cached(&span, blk, 6 * pg, stamp));

    p2[8] = 0x42;
    EXPECT("CPU write in second pool of coalesced span faults and marks dirty", 1, nvn_dirty_since_cached(&span, blk, 4 * pg, stamp));

    nvn_dirty_protect(blk, 4 * pg);
    stamp = nvn_dirty_now();
    EXPECT("re-protected multi-pool span is clean again", 0, nvn_dirty_since_cached(&span, blk, 4 * pg, stamp));
    p1[8] = 0x24;
    EXPECT("CPU write in first pool of coalesced span faults and marks dirty", 1, nvn_dirty_since_cached(&span, blk, 4 * pg, stamp));

    uint64_t sw0 = nvn_dirty_sparse_writes();
    nvn_dirty_protect_sparse(blk, 4 * pg);
    stamp = nvn_dirty_now();
    p2[pg + 4] = 0x77;
    EXPECT("protect_sparse tracks writes in second pool of coalesced span", 1, nvn_dirty_sparse_writes() > sw0 && nvn_dirty_since(blk, 4 * pg, stamp));

    // Also cover a gap in protect_span: p3 after the gap still gets protected.
    nvn_dirty_protect(blk, 6 * pg);
    stamp = nvn_dirty_now();
    p3[4] = 0x99;
    EXPECT("protect across an untracked gap still protects trailing pool", 1, nvn_dirty_since(p3, pg, stamp));

    nvn_dirty_remove_range(p2);
    EXPECT("destroying second pool leaves multi-pool span untracked", 0, nvn_dirty_tracked(blk, 4 * pg));
    EXPECT("destroying second pool makes multi-pool span conservatively dirty", 1, nvn_dirty_since(blk, 4 * pg, nvn_dirty_now()));
    nvn_dirty_remove_range(p1);
    nvn_dirty_remove_range(p3);

    // Adjacent 4 KB-aligned pools sharing a host page in the middle of a multi-pool span.
    uint8_t *s1 = blk, *s2 = blk + pg + GUEST_PAGE_SIZE;
    nvn_dirty_add_range(s1, pg + GUEST_PAGE_SIZE);
    nvn_dirty_add_range(s2, 2 * pg - GUEST_PAGE_SIZE);
    EXPECT("page-sharing multi-pool span is tracked", 1, nvn_dirty_tracked(blk, 3 * pg));
    nvn_dirty_protect(blk, 3 * pg);
    stamp = nvn_dirty_now();
    EXPECT("page-sharing multi-pool span starts clean", 0, nvn_dirty_since(blk, 3 * pg, stamp));
    s2[0] = 0x55;
    EXPECT("write at shared host-page boundary marks multi-pool span dirty", 1, nvn_dirty_since(blk, 3 * pg, stamp));
    nvn_dirty_remove_range(s1);
    nvn_dirty_remove_range(s2);
    munmap(blk, map_sz);
}

// Re-protecting a texture whose kept span is in a higher slot after an adjacent or
// overlapping pool reuses a lower slot must protect every live range covering those
// host pages, and retiring an overlapping lower-slot pool must stamp the surviving
// range before restoring kernel writability.
static void test_overlapping_and_shared_page_protect(void) {
    size_t pg = (size_t)getpagesize();
    size_t map_sz = 4 * pg;
    uint8_t *blk = mmap(NULL, map_sz, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (blk == MAP_FAILED) { perror("mmap"); exit(2); }

    // 1. Adjacent 4 KB pools sharing a 16 KB host page + reused lower slot + kept span
    //    (mirrors pkg_edges_clean / ft_written re-protecting without refreshing span).
    void *hole = page_map();
    nvn_dirty_add_range(hole, pg);                             // occupies slot 0
    uint8_t *pool_b = blk + 2 * GUEST_PAGE_SIZE;
    nvn_dirty_add_range(pool_b, 2 * pg - 2 * GUEST_PAGE_SIZE); // occupies slot 1
    nvn_dirty_remove_range(hole);                              // frees slot 0
    munmap(hole, pg);

    uint8_t *tex = pool_b;                                     // lies inside host page 0
    uint64_t stamp = nvn_dirty_now();
    nvn_dirty_protect(tex, GUEST_PAGE_SIZE);
    const void *kept_b = nvn_dirty_span(tex, GUEST_PAGE_SIZE);
    blk[0] = 0x11;                                             // neighbour write faults & unprotects pool_b[0]
    EXPECT("neighbour write marks kept pool_b dirty", 1,
           nvn_dirty_since_span(kept_b, tex, GUEST_PAGE_SIZE, stamp));

    // Register disjoint adjacent pool_a in the freed lower slot (shares host page 0).
    uint8_t *pool_a = blk;
    nvn_dirty_add_range(pool_a, 2 * GUEST_PAGE_SIZE);
    uint64_t stamp2 = nvn_dirty_now();
    nvn_dirty_protect(tex, GUEST_PAGE_SIZE);                   // must protect pool_b too, not just slot 0 (pool_a)
    EXPECT("re-protected shared-page texture starts clean on kept span", 0,
           nvn_dirty_since_span(kept_b, tex, GUEST_PAGE_SIZE, stamp2));
    tex[0] = 0x22;
    EXPECT("write after lower-slot reuse is seen on kept span", 1,
           nvn_dirty_since_span(kept_b, tex, GUEST_PAGE_SIZE, stamp2));
    nvn_dirty_remove_range(pool_a);
    nvn_dirty_remove_range(pool_b);

    // 2. Overlapping live pools: retiring the lower-slot pool must not leave the
    //    surviving higher-slot pool unstamped while making the kernel pages RW.
    uint8_t *ov_a = blk, *ov_b = blk + GUEST_PAGE_SIZE;
    nvn_dirty_add_range(ov_a, 3 * pg);                         // lower slot
    nvn_dirty_add_range(ov_b, 4 * pg - GUEST_PAGE_SIZE);       // higher slot
    uint8_t *big_tex = blk + pg;
    uint64_t ov_stamp = nvn_dirty_now();
    nvn_dirty_protect(big_tex, 2 * pg);
    const void *kept_ov = nvn_dirty_span(big_tex, 2 * pg);
    EXPECT("overlapping pools start clean after protect", 0,
           nvn_dirty_since_span(kept_ov, big_tex, 2 * pg, ov_stamp));
    nvn_dirty_remove_range(ov_a);                              // restores RW on [blk, blk+3*pg)
    big_tex[16] = 0x33;                                        // writes without faulting
    EXPECT("write after retiring overlapping lower-slot pool is seen via kept span", 1,
           nvn_dirty_since_span(kept_ov, big_tex, 2 * pg, ov_stamp));
    EXPECT("write after retiring overlapping lower-slot pool is seen via lookup", 1,
           nvn_dirty_since(big_tex, 2 * pg, ov_stamp));
    nvn_dirty_remove_range(ov_b);
    munmap(blk, map_sz);
}

// Verify per-range max_gen fast-skip, WATCH_SHADOW isolation/coexistence with WATCH_SPARSE,
// and the lock-free dirty-page ring (exact pages + overflow recovery).
static void test_watch_shadow_and_dlog(void) {
    size_t pg = (size_t)getpagesize();
    uint8_t *p1 = mmap(NULL, 4 * pg, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    uint8_t *p2 = mmap(NULL, 4 * pg, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (p1 == MAP_FAILED || p2 == MAP_FAILED) { perror("mmap"); exit(2); }
    nvn_dirty_add_range(p1, 4 * pg);
    nvn_dirty_add_range(p2, 4 * pg);
    const void *s1 = nvn_dirty_span(p1, 4 * pg), *s2 = nvn_dirty_span(p2, 4 * pg);

    // 1. WATCH_SHADOW isolation vs plain protect and WATCH_SPARSE
    nvn_dirty_protect(p1, pg);
    nvn_dirty_protect_sparse(p1 + pg, pg);
    nvn_dirty_protect_shadow(p2, pg);
    uint64_t stamp = nvn_dirty_now();
    uint64_t sp0 = nvn_dirty_sparse_writes(), spp0 = nvn_dirty_sparse_phys_writes(), sh0 = nvn_dirty_shadow_writes();
    uint64_t cur = nvn_dirty_log_now();

    p1[0] = 1;
    EXPECT("plain protected write leaves shadow_writes unchanged", 0, (long long)(nvn_dirty_shadow_writes() - sh0));
    EXPECT("plain protected write leaves sparse_writes unchanged", 0, (long long)(nvn_dirty_sparse_writes() - sp0));
    EXPECT("plain protected write leaves sparse_phys_writes unchanged", 0, (long long)(nvn_dirty_sparse_phys_writes() - spp0));
    EXPECT("max_gen fast-skip keeps untouched pool p2 clean", 0, nvn_dirty_since_span(s2, p2, 4 * pg, stamp));

    p1[pg] = 2;
    EXPECT("sparse-protected write bumps sparse_writes only", 1, (long long)(nvn_dirty_sparse_writes() - sp0));
    EXPECT("sparse-protected write bumps sparse_phys_writes", 1, (long long)(nvn_dirty_sparse_phys_writes() - spp0));
    EXPECT("sparse-protected write leaves shadow_writes unchanged", 0, (long long)(nvn_dirty_shadow_writes() - sh0));

    p2[0] = 3;
    EXPECT("shadow-protected write bumps shadow_writes", 1, (long long)(nvn_dirty_shadow_writes() - sh0));
    EXPECT("shadow-protected write leaves sparse_writes unchanged", 1, (long long)(nvn_dirty_sparse_writes() - sp0));
    EXPECT("shadow-protected write leaves sparse_phys_writes unchanged", 1, (long long)(nvn_dirty_sparse_phys_writes() - spp0));
    EXPECT("shadow-protected write marks p2 dirty via span", 1, nvn_dirty_since_span(s2, p2, 4 * pg, stamp));

    nvn_dirty_note_sparse_write();
    EXPECT("nvn_dirty_note_sparse_write bumps sparse_writes without bumping sparse_phys_writes", 1,
           nvn_dirty_sparse_writes() - sp0 == 2 && nvn_dirty_sparse_phys_writes() - spp0 == 1);

    uintptr_t pgs[16];
    int n = nvn_dirty_log_take(&cur, pgs, 16);
    EXPECT("dlog captured exact 3 dirtied host pages", 3, n);
    EXPECT("dlog page 0 matches p1[0]", 1, n == 3 && pgs[0] == (uintptr_t)p1);
    EXPECT("dlog page 1 matches p1[pg]", 1, n == 3 && pgs[1] == (uintptr_t)(p1 + pg));
    EXPECT("dlog page 2 matches p2[0]", 1, n == 3 && pgs[2] == (uintptr_t)p2);
    EXPECT("dlog returns 0 when nothing new was stamped", 0, nvn_dirty_log_take(&cur, pgs, 16));

    // 2. Dual WATCH_SPARSE | WATCH_SHADOW on the same host page notifies both counters
    nvn_dirty_protect_sparse(p2 + pg, pg);
    nvn_dirty_protect_shadow(p2 + pg, pg);
    sp0 = nvn_dirty_sparse_writes(); sh0 = nvn_dirty_shadow_writes();
    p2[pg] = 4;
    EXPECT("dual-watched page bumps sparse_writes", 1, (long long)(nvn_dirty_sparse_writes() - sp0));
    EXPECT("dual-watched page bumps shadow_writes", 1, (long long)(nvn_dirty_shadow_writes() - sh0));

    // 3. GPU write on shadow-protected page bumps shadow_writes and records in dlog
    nvn_dirty_protect_shadow(p2 + 2 * pg, pg);
    sh0 = nvn_dirty_shadow_writes();
    cur = nvn_dirty_log_now();
    nvn_dirty_gpu_written((uintptr_t)(p2 + 2 * pg), pg);
    EXPECT("GPU write on shadow-protected page bumps shadow_writes", 1, (long long)(nvn_dirty_shadow_writes() - sh0));
    n = nvn_dirty_log_take(&cur, pgs, 16);
    EXPECT("GPU write recorded in dlog", 1, n == 1 && pgs[0] == (uintptr_t)(p2 + 2 * pg));

    // 4. dlog overflow (> max_pages) returns -1, advances cursor, and recovers cleanly
    nvn_dirty_protect(p1, 4 * pg);
    cur = nvn_dirty_log_now();
    for (int i = 0; i < 4; i++) p1[(size_t)i * pg] = (uint8_t)(10 + i);
    EXPECT("dlog returns -1 when batch exceeds max_pages", -1, nvn_dirty_log_take(&cur, pgs, 2));
    EXPECT("dlog is caught up after overflow", 0, nvn_dirty_log_take(&cur, pgs, 16));
    nvn_dirty_protect(p1, pg);
    p1[0] = 99;
    n = nvn_dirty_log_take(&cur, pgs, 16);
    EXPECT("dlog recovers cleanly after overflow", 1, n == 1 && pgs[0] == (uintptr_t)p1);

    // 5. Slot reuse with max_gen == 0 still reports old stamp (< born) as dirty
    uint64_t old_stamp = nvn_dirty_now();
    nvn_dirty_remove_range(p1);
    nvn_dirty_add_range(p1, 4 * pg);
    EXPECT("re-added pool with max_gen==0 still reports pre-born stamp dirty", 1, nvn_dirty_since_span(s1, p1, pg, old_stamp));

    nvn_dirty_remove_range(p1);
    nvn_dirty_remove_range(p2);
    munmap(p1, 4 * pg);
    munmap(p2, 4 * pg);
}

int main(void) {
    crash_install();

    for (int i = 0; i < 65; i++) {
        void *p = page_map();
        nvn_dirty_add_range(p, 4096);
        nvn_dirty_remove_range(p);
        munmap(p, 4096);
    }

    void *reused = page_map();
    nvn_dirty_add_range(reused, 4096);
    nvn_dirty_protect(reused, 4096);
    uint64_t stamp = nvn_dirty_now();
    ((volatile uint8_t *)reused)[0] = 1;
    EXPECT("after 65 pool destroys in total, a write to a new pool is dirty", 1, nvn_dirty_since(reused, 4096, stamp));
    nvn_dirty_remove_range(reused);
    munmap(reused, 4096);

    // A pool destroyed and another registered over the same memory (the same slot): the new pool's data was written while the memory was in no pool, so no page fault and no
    // generation saw it, and the generations start again at 0. A stamp from the old pool's time must count as written (born): a kept index range of the vertex conversion
    // (nvn_mtl.m ix_range) is keyed by address and outlives its pool
    void *again = page_map();
    nvn_dirty_add_range(again, 4096);
    nvn_dirty_protect(again, 4096);
    stamp = nvn_dirty_now();
    const void *kept = nvn_dirty_span(again, 4096);
    EXPECT("a protected pool not written: clean", 0, nvn_dirty_since_span(kept, again, 4096, stamp));
    nvn_dirty_remove_range(again);
    ((volatile uint8_t *)again)[0] = 3;   // the next pool's data, written with no pool registered: no fault
    nvn_dirty_add_range(again, 4096);
    EXPECT("same memory, a new pool: an older stamp is dirty", 1, nvn_dirty_since(again, 4096, stamp));
    EXPECT("the same, through the handle kept from the old pool", 1, nvn_dirty_since_span(kept, again, 4096, stamp));
    EXPECT("the same, counted by nvn_dirty_since_except", 1, (long long)nvn_dirty_since_except(kept, again, 4096, stamp, NULL, 0, NULL));
    uint64_t stamp2 = nvn_dirty_now();
    EXPECT("a stamp taken after the new pool's registration: clean", 0, nvn_dirty_since(again, 4096, stamp2));
    nvn_dirty_remove_range(again);
    munmap(again, 4096);

    void *live[300];
    for (int i = 0; i < 300; i++) {
        live[i] = page_map();
        nvn_dirty_add_range(live[i], 4096);
    }
    void *overflow = live[299];
    nvn_dirty_protect(overflow, 4096);
    stamp = nvn_dirty_now();
    ((volatile uint8_t *)overflow)[0] = 2;
    EXPECT("pools beyond the live limit are conservatively dirty", 1, nvn_dirty_since(overflow, 4096, stamp));
    for (int i = 0; i < 300; i++) {
        nvn_dirty_remove_range(live[i]);
        munmap(live[i], 4096);
    }

    // More pools alive at once than the table's fixed 4,096 slots used to hold (Breath of the Wild reaches 4,006 in its first shrine): the table grows, and the last pool is still tracked
    enum { NMANY = 5000 };
    void **many = malloc(NMANY * sizeof *many);
    for (int i = 0; i < NMANY; i++) { many[i] = page_map(); nvn_dirty_add_range(many[i], 4096); }
    void *last = many[NMANY - 1];
    EXPECT("5000 live pools: the last one is tracked", 1, nvn_dirty_tracked(last, 4096));
    nvn_dirty_protect(last, 4096);
    stamp = nvn_dirty_now();
    EXPECT("pool 5000 not written after protect: clean", 0, nvn_dirty_since(last, 4096, stamp));
    ((volatile uint8_t *)last)[0] = 5;
    EXPECT("pool 5000 written by the game: dirty", 1, nvn_dirty_since(last, 4096, stamp));
    for (int i = 0; i < NMANY; i++) { nvn_dirty_remove_range(many[i]); munmap(many[i], 4096); }
    free(many);

    // Adjacent pools sharing a host page (pools are 4 KB aligned, host pages 16 KB): the first page of SMBW's ASTC texture pool is shared with a small preceding pool, and was judged untracked and re-uploaded on every use
    size_t pg = (size_t)getpagesize();
    uint8_t *blk = mmap(NULL, 4 * pg, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (blk == MAP_FAILED) { perror("mmap"); exit(2); }
    uint8_t *pa = blk, *pb = blk + pg - 0x1000;           // pool A covers the start of page 0, pool B starts in the last 4 KB of page 0
    size_t na = pg - 0x1000, nb = 2 * pg, tex = pg + 0x800;   // the texture in B spans the shared page and the next one
    nvn_dirty_add_range(pa, na);
    nvn_dirty_add_range(pb, nb);
    EXPECT("texture in the later of two page-sharing pools is tracked", 1, nvn_dirty_tracked(pb, tex));
    nvn_dirty_protect(pb, tex);
    stamp = nvn_dirty_now();
    EXPECT("page-sharing texture not written after protect: clean", 0, nvn_dirty_since(pb, tex, stamp));
    pb[0x10] = 3;
    EXPECT("game writes B's part of the shared page: B's texture dirty", 1, nvn_dirty_since(pb, tex, stamp));
    nvn_dirty_protect(pb, tex);
    stamp = nvn_dirty_now();
    pa[0x10] = 4;   // same physical page, A's part: the page is read-only, the fault must be claimed through B's range or it is treated as a crash
    EXPECT("game writes A's part of the shared page: B's texture conservatively dirty", 1, nvn_dirty_since(pb, tex, stamp));
    nvn_dirty_protect(pb, tex);
    stamp = nvn_dirty_now();
    dm_guest_write_prepare(pa, 0x20); pa[0x20] = 5;   // the host writes A on behalf of the GPU: the shared page must also release B's protection
    EXPECT("host unprotects the shared page before writing: B's texture dirty", 1, nvn_dirty_since(pb, tex, stamp));
    nvn_dirty_remove_range(pb);
    EXPECT("A still tracked after destroying B (ranges keyed by pool start)", 1, nvn_dirty_tracked(pa, na));
    EXPECT("B no longer tracked after destroying B", 0, nvn_dirty_tracked(pb, tex));
    nvn_dirty_remove_range(pa);
    munmap(blk, 4 * pg);

    // Written pages but those holding a byte of the host's own write (nvn_dirty_since_except: a GPU copy's bytes the host wrote into a texture's storage, nvn_mtl.m pkg_copy_absorb)
    uint8_t *st8 = mmap(NULL, 8 * pg, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (st8 == MAP_FAILED) { perror("mmap"); exit(2); }
    nvn_dirty_add_range(st8, 8 * pg);
    const void *span = nvn_dirty_span(st8, 8 * pg);
    nvn_dirty_protect(st8, 8 * pg);
    stamp = nvn_dirty_now();
    uintptr_t ex[2][2] = {{(uintptr_t)st8 + pg + 0x100, (uintptr_t)st8 + 3 * pg - 0x100}, {(uintptr_t)st8 + 6 * pg + 0x800, (uintptr_t)st8 + 6 * pg + 0x900}}, first = 0;
    EXPECT("nothing written: no page but the host's", 0, (long long)nvn_dirty_since_except(span, st8, 8 * pg, stamp, (const uintptr_t (*)[2])ex, 2, &first));
    dm_guest_write_prepare(st8 + pg + 0x100, 2 * pg - 0x200); memset(st8 + pg + 0x100, 6, 2 * pg - 0x200);
    dm_guest_write_prepare(st8 + 6 * pg + 0x800, 0x100); memset(st8 + 6 * pg + 0x800, 7, 0x100);
    EXPECT("only the host's own writes: none counted", 0, (long long)nvn_dirty_since_except(span, st8, 8 * pg, stamp, (const uintptr_t (*)[2])ex, 2, &first));
    EXPECT("the same writes without the exception: 3 pages", 3, (long long)nvn_dirty_since_except(span, st8, 8 * pg, stamp, NULL, 0, &first));
    EXPECT("... the first of them is page 1", 1, (long long)((first - (uintptr_t)st8) / pg));
    st8[4 * pg + 8] = 8;   // a game write beside them
    first = 0;
    EXPECT("a game write on another page is counted", 1, (long long)nvn_dirty_since_except(span, st8, 8 * pg, stamp, (const uintptr_t (*)[2])ex, 2, &first));
    EXPECT("... and found there", 4, (long long)((first - (uintptr_t)st8) / pg));
    EXPECT("a span the write is not in: none", 0, (long long)nvn_dirty_since_except(span, st8 + 5 * pg, 3 * pg, stamp, (const uintptr_t (*)[2])ex, 2, NULL));
    EXPECT("an untracked span: SIZE_MAX", 1, nvn_dirty_since_except(NULL, &stamp, sizeof stamp, 0, NULL, 0, NULL) == SIZE_MAX);
    nvn_dirty_remove_range(st8);
    munmap(st8, 8 * pg);

    // nvn_dirty_describe (DM_NVN_DIRTYCHECK's miss report): a protected page as the tracker and the kernel hold it, and one whose protection a call outside the tracker took away
    uint8_t *dp = mmap(NULL, 2 * pg, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (dp == MAP_FAILED) { perror("mmap"); exit(2); }
    nvn_dirty_add_range(dp, 2 * pg);
    const void *dspan = nvn_dirty_span(dp, 2 * pg);
    nvn_dirty_protect(dp, 2 * pg);
    char d[512];
    nvn_dirty_describe(dp, dspan, d, sizeof d); printf("  %s\n", d);
    EXPECT("describe: protected, kept range, kernel read-only", 1, strstr(d, "(kept) prot gen 0") && strstr(d, "kernel: r-") != NULL);
    mprotect(dp + pg, pg, PROT_READ | PROT_WRITE);   // behind the tracker's back
    nvn_dirty_describe(dp + pg, NULL, d, sizeof d); printf("  %s\n", d);
    EXPECT("describe: held protected, kernel has it writable", 1, strstr(d, " prot gen 0") && strstr(d, "kernel: rw") && !strstr(d, "(kept)"));
    nvn_dirty_remove_range(dp);
    nvn_dirty_describe(dp, NULL, d, sizeof d);
    EXPECT("describe: no live range once the pool goes", 1, strstr(d, "no live range") != NULL);
    munmap(dp, 2 * pg);
    for (int layout = EARLIER_RANGE_ENDS_SOONER; layout <= EARLIER_RANGE_STARTS_LATER; layout++) {
        // Each case starts on a new thread with an empty lookup cache.
        pthread_t reader;
        if (pthread_create(&reader, NULL, test_shared_page_cache, (void *)(intptr_t)layout)) {
            exit(2);
        }
        pthread_join(reader, NULL);
    }
    test_cache_slot_reuse();
    test_adjacent_multi_range_span();
    test_overlapping_and_shared_page_protect();
    test_watch_shadow_and_dlog();

    // nvn_dirty_gpu_written() must keep WATCH_SPARSE / WATCH_SHADOW armed while the page stays PG_PROT,
    // and must also stamp PG_NONE pages. nvn_dirty_close() must similarly keep watch bits armed on PG_PROT.
    {
        uint8_t *gp = mmap(NULL, 2 * pg, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
        if (gp == MAP_FAILED) { perror("mmap"); exit(2); }
        nvn_dirty_add_range(gp, 2 * pg);
        nvn_dirty_protect_sparse(gp, pg);
        nvn_dirty_protect_shadow(gp, pg);
        uint64_t sp0 = nvn_dirty_sparse_writes(), spp0 = nvn_dirty_sparse_phys_writes(), sh0 = nvn_dirty_shadow_writes();
        nvn_dirty_gpu_written((uintptr_t)gp, 64);
        EXPECT("first gpu_written bumps sparse/phys/shadow watch counters", 1,
               nvn_dirty_sparse_writes() == sp0 + 1 && nvn_dirty_sparse_phys_writes() == spp0 + 1 && nvn_dirty_shadow_writes() == sh0 + 1);
        // Second GPU write on the same PG_PROT host page without re-protecting must still fire all watch counters.
        nvn_dirty_gpu_written((uintptr_t)gp + 4096, 64);
        EXPECT("second gpu_written on same PG_PROT page still bumps watch counters", 1,
               nvn_dirty_sparse_writes() == sp0 + 2 && nvn_dirty_sparse_phys_writes() == spp0 + 2 && nvn_dirty_shadow_writes() == sh0 + 2);
        // Subsequent CPU fault on the same page must also observe the preserved watch bits.
        gp[128] = 0x5A;
        EXPECT("CPU fault after gpu_written still observes preserved watch bits", 1,
               nvn_dirty_sparse_writes() == sp0 + 3 && nvn_dirty_sparse_phys_writes() == spp0 + 3 && nvn_dirty_shadow_writes() == sh0 + 3);
        // Now page 0 is PG_NONE (writable): gpu_written must still advance its generation past a stamp taken while PG_NONE.
        uint64_t st_none = nvn_dirty_now();
        EXPECT("PG_NONE page starts clean relative to stamp taken after fault", 0, nvn_dirty_since(gp, pg, st_none));
        nvn_dirty_gpu_written((uintptr_t)gp, 64);
        EXPECT("gpu_written stamps PG_NONE page", 1, nvn_dirty_since(gp, pg, st_none));
        // nvn_dirty_open -> modify -> nvn_dirty_close re-protects the page and must keep watch bits armed for a later fault.
        nvn_dirty_protect_sparse(gp + pg, pg);
        nvn_dirty_protect_shadow(gp + pg, pg);
        sp0 = nvn_dirty_sparse_writes(); sh0 = nvn_dirty_shadow_writes();
        nvn_dirty_open(gp + pg, pg);
        gp[pg + 16] = 0x3C;
        nvn_dirty_close();
        EXPECT("dirty_close on changed page bumps watch counters", 1,
               nvn_dirty_sparse_writes() == sp0 + 1 && nvn_dirty_shadow_writes() == sh0 + 1);
        gp[pg + 32] = 0x4D;
        EXPECT("CPU fault after dirty_close still observes preserved watch bits", 1,
               nvn_dirty_sparse_writes() == sp0 + 2 && nvn_dirty_shadow_writes() == sh0 + 2);
        nvn_dirty_remove_range(gp);
        munmap(gp, 2 * pg);
    }
    return g_fail != 0;
}
