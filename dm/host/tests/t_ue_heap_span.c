// Wwise finds its span header by masking an interior pointer returned from Unreal's heap (#996).
#include "../hle_uemalloc.c"
#include <assert.h>
#include <pthread.h>

module_t *g_mod;
int g_nmod;
int dm_guest_as_contains(uintptr_t address) { (void)address; return 0; }
int gate_obs_present(int id) { (void)id; return 0; }
void gate_obs_set(int id, void (*callback)(uint64_t *, int)) { (void)id; (void)callback; }

// A game can read a small block it has just freed: TMap::Add(Key, *Found) copies from its own storage after growing it (#2345). Unreal's binned allocator leaves such a block intact.
#if __has_feature(address_sanitizer) || __has_feature(thread_sanitizer)
#define COUNTS_ZONE_BLOCKS 0   // a sanitizer's zones report its whole heap
#else
#define COUNTS_ZONE_BLOCKS 1
#endif
static size_t blocks_in_zone(void) { malloc_statistics_t s; malloc_zone_statistics(g_zone, &s); return s.blocks_in_use; }
static void assert_filled(const uint8_t *p, size_t n, uint8_t v) { for (size_t i = 0; i < n; i++) assert(p[i] == v); }
static void *free_small_blocks(void *arg) {
    uintptr_t seed = (uintptr_t)arg;
    for (unsigned i = 0; i < 20000; i++) {
        size_t n = 16 + ((seed + i) * 37) % 2048;
        uint8_t *p = m_Malloc(NULL, n, 0);
        memset(p, (int)(seed + 1), n);
        p = m_Realloc(NULL, p, n + 64, 0);
        assert_filled(p, n, (uint8_t)(seed + 1));
        m_Free(NULL, p);
    }
    return NULL;
}
static void test_freed_small_blocks(void) {
    enum { kept = 64, grown = 4096, limit = FREED_MAX };
    // Size-class ring table covers [0, FREED_SLOTS) with contiguous power-of-two rings up to FREED_MAX
    assert((16u << (FREED_CLASSES - 1)) == FREED_MAX);
    unsigned off = 0;
    for (unsigned c = 0; c < FREED_CLASSES; c++) {
        unsigned len = (unsigned)k_freed_ring[c].mask + 1;
        assert(k_freed_ring[c].off == off && len > 0 && (len & (len - 1)) == 0);
        off += len;
    }
    assert(off == FREED_SLOTS);
    assert(freed_class(0) == 0 && freed_class(1) == 0 && freed_class(16) == 0);
    assert(freed_class(17) == 1 && freed_class(32) == 1 && freed_class(33) == 2 && freed_class(64) == 2);
    assert(freed_class(65) == 3 && freed_class(128) == 3 && freed_class(16384) == 10 && freed_class(16385) == 11 && freed_class(FREED_MAX) == 11);
    uint8_t *freed = m_Malloc(NULL, kept, 0);
    memset(freed, 0xa5, kept);
    m_Free(NULL, freed);
    assert_filled(freed, kept, 0xa5);
    // A growing Realloc moves the block and leaves the old one readable, as the map's copy expects
    uint8_t *old = m_Malloc(NULL, kept, 0);
    memset(old, 0x3c, kept);
    uint8_t *moved = m_Realloc(NULL, old, grown, 0);
    assert(moved != old);
    assert_filled(old, kept, 0x3c);
    assert_filled(moved, kept, 0x3c);
    // A size the block still holds stays put, and a shrink past half gives the larger block back while leaving it readable
    size_t usable = malloc_size(moved);
    assert(m_Realloc(NULL, moved, usable - 1, 0) == moved);
    uint8_t *less = m_Realloc(NULL, moved, kept, 0);
    assert(less != moved && malloc_size(less) < usable);
    assert_filled(moved, kept, 0x3c);
    assert_filled(less, kept, 0x3c);
    m_Free(NULL, less);
    // Shrinking a minimum-size block that cannot get smaller stays in place rather than copying into the same size class
    uint8_t *tiny = m_Malloc(NULL, 16, 0);
    size_t tiny_usable = malloc_size(tiny);
    if (malloc_good_size(8) >= tiny_usable) assert(m_Realloc(NULL, tiny, 8, 0) == tiny);
    // Realloc to 0 also keeps the small block intact briefly
    memset(tiny, 0x6d, 8);
    assert(m_Realloc(NULL, tiny, 0, 0) == NULL);
    assert_filled(tiny, 8, 0x6d);
    // Other size classes cannot evict a freed block in its own class (16 B across 32/64/128/4096 B, and 128 B across 16/256/4096 B)
    m_Trim(NULL);
    assert(!COUNTS_ZONE_BLOCKS || blocks_in_zone() == 0);
    uint8_t *tiny_pinned = m_Malloc(NULL, 16, 0);
    memset(tiny_pinned, 0x4d, 16);
    m_Free(NULL, tiny_pinned);
    uint8_t *mid_pinned = m_Malloc(NULL, 128, 0);
    memset(mid_pinned, 0x5e, 128);
    m_Free(NULL, mid_pinned);
    const size_t noise[] = { 32, 64, 256, 4096 };
    for (unsigned i = 0; i < 256; i++) {
        size_t sz = noise[i & 3];
        uint8_t *tmp = m_Malloc(NULL, sz, 0);
        memset(tmp, 0x11, sz);
        m_Free(NULL, tmp);
    }
    assert_filled(tiny_pinned, 16, 0x4d);
    assert_filled(mid_pinned, 128, 0x5e);
    // Each class ring holds a bounded number of blocks, keeps the newest half untouched, and reuses older blocks without growing the zone
    m_Trim(NULL);
    assert(!COUNTS_ZONE_BLOCKS || blocks_in_zone() == 0);
    unsigned cap16 = (unsigned)k_freed_ring[0].mask + 1, half16 = cap16 >> 1;
    uint8_t *recent = m_Malloc(NULL, 16, 0);
    memset(recent, 0x7a, 16);
    m_Free(NULL, recent);
    for (unsigned i = 0; i < half16 - 1; i++) {
        uint8_t *p = m_Malloc(NULL, 16, 0);
        memset(p, 0x22, 16);
        m_Free(NULL, p);
    }
    assert_filled(recent, 16, 0x7a);   // still inside the newest half16 frees
    // Filling past half16 reuses blocks from the oldest end without touching the newest half16
    uint8_t *fresh = m_Malloc(NULL, 16, 0);
    memset(fresh, 0x8b, 16);
    m_Free(NULL, fresh);
    size_t steady_blocks = blocks_in_zone();
    for (unsigned i = 0; i < cap16 * 2; i++) {
        uint8_t *p = m_Malloc(NULL, 16, 0);
        if (i < half16) assert(p != fresh);
        else if (i == half16) assert(p == fresh);
        memset(p, 0x33, 16);
        m_Free(NULL, p);
        if (i < half16) assert_filled(fresh, 16, 0x8b);
    }
    assert(!COUNTS_ZONE_BLOCKS || blocks_in_zone() == steady_blocks);
    assert(!COUNTS_ZONE_BLOCKS || blocks_in_zone() <= cap16);
    // Mixed sizes and >16B alignment inside one class never hand back an undersized or misaligned block
    for (unsigned i = 0; i < 128; i++) {
        uint8_t *p = m_Malloc(NULL, (i & 1) ? 40 : 64, (i & 3) == 0 ? 64 : 0);
        if ((i & 3) == 0) assert(((uintptr_t)p & 63) == 0);
        size_t sz = 0;
        assert(m_GetAllocationSize(NULL, p, &sz) && sz >= ((i & 1) ? 40 : 64));
        m_Free(NULL, p);
    }
    for (unsigned i = 0; i < 256; i++) m_Free(NULL, m_Malloc(NULL, 128, 0));
    assert(!COUNTS_ZONE_BLOCKS || blocks_in_zone() <= FREED_SLOTS);
    // A block over the limit is not kept
    size_t before = blocks_in_zone();
    m_Free(NULL, m_Malloc(NULL, limit + 4096, 0));
    assert(!COUNTS_ZONE_BLOCKS || blocks_in_zone() == before);
    // Frees from other threads neither evict this thread's just-freed block nor leak after those threads exit
    uint8_t *pinned = m_Malloc(NULL, kept, 0);
    memset(pinned, 0x9b, kept);
    m_Free(NULL, pinned);
    pthread_t threads[4];
    for (uintptr_t i = 0; i < 4; i++) assert(!pthread_create(&threads[i], NULL, free_small_blocks, (void *)i));
    for (unsigned i = 0; i < 4; i++) assert(!pthread_join(threads[i], NULL));
    assert_filled(pinned, kept, 0x9b);
    assert(!COUNTS_ZONE_BLOCKS || blocks_in_zone() <= FREED_SLOTS);
    // Trim drains the calling thread's rings back to the zone
    m_Trim(NULL);
    assert(!COUNTS_ZONE_BLOCKS || blocks_in_zone() == 0);
}

int main(void) {
    enum { span = 65536, count = 16 };
    uint8_t *blocks[count];
    g_zone = malloc_create_zone(0, 0);
    assert(g_zone);
    for (unsigned i = 0; i < count; ++i) {
        blocks[i] = m_Malloc(NULL, span + (i % 2) * 4096, (i % 4 < 2) ? 4096 : 0);
        assert(((uintptr_t)(blocks[i] + 0x2a0) & ~(uintptr_t)(span - 1)) == (uintptr_t)blocks[i]);
        blocks[i][0x2a0] = (uint8_t)(i + 1);
    }
    for (unsigned i = 0; i < count; ++i) {
        uint8_t *grown = m_Realloc(NULL, blocks[i], 3 * span + 4096, 0);
        assert(((uintptr_t)grown & (span - 1)) == 0 && grown[0x2a0] == i + 1);
        uint8_t *shrunk = m_Realloc(NULL, grown, span, 2 * span);
        assert(((uintptr_t)shrunk & (2 * span - 1)) == 0 && shrunk[0x2a0] == i + 1);
        m_Free(NULL, shrunk);
    }
    uint8_t *small = m_Malloc(NULL, 48, 0);
    small[47] = 0x5a;
    uint8_t *span_block = m_Realloc(NULL, small, span + 4096, 0);
    assert(((uintptr_t)span_block & (span - 1)) == 0 && span_block[47] == 0x5a);
    m_Free(NULL, span_block);
    // A block just under the threshold can grow across it in place, off the boundary: it must be moved with its contents
    for (unsigned i = 0; i < count; ++i) {
        uint8_t *under = m_Malloc(NULL, span - 4096, 0);
        memset(under, (int)(i + 1), span - 4096);
        uint8_t *over = m_Realloc(NULL, under, span + 4096, 0);
        assert(((uintptr_t)over & (span - 1)) == 0 && over[0] == i + 1 && over[span - 4097] == i + 1);
        m_Free(NULL, over);
    }
    // A shrink gives the memory back, at either alignment (keeping the old block would hold its pages for the block's life)
    for (uint32_t alignment = 0; alignment <= 4096; alignment += 4096) {
        enum { big = 8 << 20, kept = 2 * span };
        uint8_t *large = m_Malloc(NULL, big, alignment);
        large[kept - 1] = 0x77;
        uint8_t *less = m_Realloc(NULL, large, kept, alignment);
        assert(((uintptr_t)less & (span - 1)) == 0 && less[kept - 1] == 0x77);
        assert(malloc_size(less) < big);
        m_Free(NULL, less);
    }
    test_freed_small_blocks();
    assert(atomic_load(&g_used) == 0);
    malloc_destroy_zone(g_zone);
    puts("Unreal virtual-span alignment and realloc contents passed");
    return 0;
}
