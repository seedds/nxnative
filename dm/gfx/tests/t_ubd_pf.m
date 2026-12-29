// Deferred uniform-update page filter (ubd_pf_add / ubd_pf_hit / ubd_bm_clear / ubd_pf_reset):
// verifies bounded termination at capacity, decoupled in-window bitmap vs out-of-window hash table,
// window-edge straddling, g_ubd_wide early-exit, subsumed-update bitmap cleanup, randomized union
// equivalence (no false negatives), and Metal-backed flush + last-write-wins + reuse.
#include <stdint.h>
#include <unistd.h>
#include "../nvn/nvn_mtl.m"

void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

static const uint64_t UBD_BM_END = UBD_BM_BASE + ((uint64_t)1 << (12 + UBD_BM_SHIFT));

static int bm_all_zero(void) {
    for (size_t i = 0; i < sizeof(g_ubd_bm) / sizeof(g_ubd_bm[0]); i++) if (g_ubd_bm[i]) return 0;
    return 1;
}
static int pf_all_zero(void) {
    for (int i = 0; i < UBD_PF; i++) if (g_ubd_pf[i]) return 0;
    return 1;
}
static void cpu_reset(void) {
    ubd_pf_reset(); g_nubd = 0; g_ubd_ver++;
}
static void cpu_add(uint64_t lo, uint64_t hi) {
    int k = 0;
    for (int i = 0; i < g_nubd; i++) if (!(lo <= g_ubd[i].lo && g_ubd[i].hi <= hi)) g_ubd[k++] = g_ubd[i];
    g_nubd = k;
    g_ubd[g_nubd++] = (ubd_ent){.lo = lo, .hi = hi};
    ubd_pf_add(lo, hi);
    g_ubd_ver++;
}

static void test_out_of_window_saturation(void) {
    cpu_reset();
    // Anchor the 8 GiB bitmap window at UBD_BM_BASE so 0x180000000ull exercises out-of-window g_ubd_pf saturation.
    g_ubd_bm_anchored = 1; g_ubd_bm_base = UBD_BM_BASE;
    const uint64_t base = 0x180000000ull;
    // Fill g_ubd_pf to exact UBD_PF_MAX (512 distinct pages): 64 updates * 8 pages (32 KiB) spaced 64 KiB apart
    for (int i = 0; i < 64; i++) {
        uint64_t lo = base + (uint64_t)i * 65536ull;
        cpu_add(lo, lo + 32768ull);
    }
    CHECK(g_ubd_pf_n == UBD_PF_MAX && !g_ubd_pf_full && !g_ubd_wide, "exact UBD_PF_MAX fill stays active");
    CHECK(bm_all_zero(), "out-of-window updates do not touch bitmap");
    // Re-adding an already-present page must not trip g_ubd_pf_full
    cpu_add(base, base + 4096ull);
    CHECK(g_ubd_pf_n == UBD_PF_MAX && !g_ubd_pf_full, "duplicate page at UBD_PF_MAX does not trip overflow");
    CHECK(ubd_pf_hit(base, base + 4) && ubd_hits(base, base + 4), "out-of-window start hits at UBD_PF_MAX");
    CHECK(!ubd_pf_hit(base + 32768ull, base + 32772ull) && !ubd_hits(base + 32768ull, base + 32772ull),
          "out-of-window gap misses in filter at UBD_PF_MAX");

    // Continue to 128 * 32 KiB (1024 distinct pages — old infinite-loop trigger) plus a new-page insert
    for (int i = 64; i < 128; i++) {
        uint64_t lo = base + (uint64_t)i * 65536ull;
        cpu_add(lo, lo + 32768ull);
    }
    CHECK(g_ubd_pf_full && g_ubd_pf_n == UBD_PF_MAX && !g_ubd_wide, "past UBD_PF_MAX trips g_ubd_pf_full without growing table");
    CHECK(ubd_hits(base, base + 4), "saturated out-of-window first word hits");
    CHECK(ubd_hits(base + 127ull * 65536ull, base + 127ull * 65536ull + 4), "saturated out-of-window last word hits");
    CHECK(ubd_pf_hit(base + 32768ull, base + 32772ull), "saturated out-of-window filter is conservative on gaps");
    CHECK(!ubd_hits(base + 32768ull, base + 32772ull), "saturated out-of-window exact gap still misses");
    cpu_add(base + 32768ull, base + 32772ull);
    CHECK(ubd_hits(base + 32768ull, base + 32772ull), "saturated out-of-window new page insert hits");

    cpu_reset();
    CHECK(g_ubd_pf_n == 0 && !g_ubd_pf_full && !g_ubd_wide && pf_all_zero() && bm_all_zero(),
          "ubd_pf_reset clears saturated out-of-window state");
}

static void test_in_window_decoupled_bitmap(void) {
    cpu_reset();
    // 128 * 32 KiB (1024 distinct pages) inside the 8 GiB bitmap window must never touch g_ubd_pf
    const uint64_t bm_base = UBD_BM_BASE;
    for (int i = 0; i < 128; i++) {
        uint64_t lo = bm_base + (uint64_t)i * 65536ull;
        cpu_add(lo, lo + 32768ull);
    }
    CHECK(g_ubd_pf_n == 0 && !g_ubd_pf_full && !g_ubd_wide && pf_all_zero(),
          "1024 in-window pages bypass g_ubd_pf completely");
    CHECK(ubd_pf_hit(bm_base, bm_base + 4) && ubd_hits(bm_base, bm_base + 4), "in-window first word hits");
    CHECK(!ubd_pf_hit(bm_base + 32768ull, bm_base + 32772ull) && !ubd_hits(bm_base + 32768ull, bm_base + 32772ull),
          "in-window gap misses in bitmap at 1024 pages");

    // Also saturate g_ubd_pf with out-of-window pages in the same list: bitmap must stay exact for in-window queries
    const uint64_t ext_base = 0x180000000ull;
    for (int i = 0; i < 70; i++) {
        uint64_t lo = ext_base + (uint64_t)i * 65536ull;
        cpu_add(lo, lo + 32768ull);
    }
    CHECK(g_ubd_pf_full && !g_ubd_wide, "out-of-window overflow sets g_ubd_pf_full without g_ubd_wide");
    CHECK(!ubd_pf_hit(bm_base + 32768ull, bm_base + 32772ull),
          "in-window bitmap still rejects gaps after out-of-window overflow");
    CHECK(ubd_pf_hit(bm_base + 127ull * 65536ull, bm_base + 127ull * 65536ull + 4),
          "in-window bitmap still hits after out-of-window overflow");
    cpu_add(bm_base + 32768ull, bm_base + 32772ull);
    CHECK(ubd_hits(bm_base + 32768ull, bm_base + 32772ull), "in-window gap hits after insertion");

    cpu_reset();
    CHECK(bm_all_zero() && pf_all_zero() && g_ubd_bm_n == 0 && !g_ubd_bm_over,
          "ubd_pf_reset clears mixed in-window and out-of-window state");
}

static void test_window_boundaries(void) {
    cpu_reset();
    g_ubd_bm_anchored = 1; g_ubd_bm_base = UBD_BM_BASE;
    // Lower edge: straddles UBD_BM_BASE
    cpu_add(UBD_BM_BASE - 4096ull, UBD_BM_BASE + 4096ull);
    CHECK(ubd_pf_hit(UBD_BM_BASE - 4096ull, UBD_BM_BASE) && ubd_hits(UBD_BM_BASE - 4096ull, UBD_BM_BASE),
          "lower-edge update hits below window");
    CHECK(ubd_pf_hit(UBD_BM_BASE, UBD_BM_BASE + 4096ull) && ubd_hits(UBD_BM_BASE, UBD_BM_BASE + 4096ull),
          "lower-edge update hits inside window");
    CHECK(ubd_pf_hit(UBD_BM_BASE - 8192ull, UBD_BM_BASE + 4) && ubd_hits(UBD_BM_BASE - 8192ull, UBD_BM_BASE + 4),
          "lower-edge straddling query hits");
    CHECK(!ubd_pf_hit(UBD_BM_BASE + 4096ull, UBD_BM_BASE + 8192ull), "adjacent in-window page misses");
    CHECK(!ubd_pf_hit(UBD_BM_BASE - 8192ull, UBD_BM_BASE - 4096ull), "adjacent below-window page misses");

    // Upper edge: straddles UBD_BM_END
    cpu_add(UBD_BM_END - 4096ull, UBD_BM_END + 4096ull);
    CHECK(ubd_pf_hit(UBD_BM_END - 4096ull, UBD_BM_END) && ubd_hits(UBD_BM_END - 4096ull, UBD_BM_END),
          "upper-edge update hits inside window");
    CHECK(ubd_pf_hit(UBD_BM_END, UBD_BM_END + 4096ull) && ubd_hits(UBD_BM_END, UBD_BM_END + 4096ull),
          "upper-edge update hits above window");
    CHECK(ubd_pf_hit(UBD_BM_END - 8192ull, UBD_BM_END + 8192ull) && ubd_hits(UBD_BM_END - 8192ull, UBD_BM_END + 8192ull),
          "upper-edge straddling query hits");
    CHECK(!ubd_pf_hit(UBD_BM_END - 8192ull, UBD_BM_END - 4096ull), "adjacent below upper edge misses");
    CHECK(!ubd_pf_hit(UBD_BM_END + 4096ull, UBD_BM_END + 8192ull), "adjacent above upper edge misses");

    cpu_reset();
    CHECK(bm_all_zero() && pf_all_zero(), "boundary updates cleared completely");
}

static void test_wide_and_bm_clear_leak(void) {
    cpu_reset();
    // 1. Subsumed small in-window update covered by a >16-page update must NOT leak bitmap bits across flush
    cpu_add(UBD_BM_BASE + 0x10000ull, UBD_BM_BASE + 0x11000ull);
    CHECK(!bm_all_zero(), "small in-window update set bitmap bit");
    cpu_add(UBD_BM_BASE, UBD_BM_BASE + 20ull * 4096ull);   // covers and removes the first entry from g_ubd[], sets g_ubd_wide = 1
    CHECK(g_ubd_wide && g_nubd == 1, "wide covering update subsumed small entry and set g_ubd_wide");

    // 2. Subsequent small out-of-window updates while g_ubd_wide == 1 must skip g_ubd_pf yet keep extending envelope
    const uint64_t ext_base = 0x180000000ull;
    for (int i = 0; i < 128; i++) {
        uint64_t lo = ext_base + (uint64_t)i * 65536ull;
        cpu_add(lo, lo + 32768ull);
    }
    CHECK(g_ubd_pf_n == 0 && pf_all_zero(), "g_ubd_wide skips hash insertions for later small updates");
    CHECK(g_ubd_env_lo == ext_base && g_ubd_env_hi == UBD_BM_BASE + 20ull * 4096ull,
          "envelope still tracks updates added while g_ubd_wide is set");
    CHECK(ubd_hits(ext_base + 127ull * 65536ull, ext_base + 127ull * 65536ull + 4),
          "late small update while wide hits");
    CHECK(!ubd_hits(ext_base + 32768ull, ext_base + 32772ull), "gap while wide misses in exact scan");

    cpu_reset();
    CHECK(bm_all_zero() && pf_all_zero(), "subsumed small update left zero leaked bitmap bits after reset");

    // 3. Dirty-word log overflow (> UBD_BM_DIRTY_MAX distinct 256 KiB-spaced words) clears cleanly via memset fallback
    for (int i = 0; i < UBD_BM_DIRTY_MAX + 64; i++) {
        uint64_t lo = UBD_BM_BASE + (uint64_t)i * (64ull * 4096ull);
        ubd_pf_add(lo, lo + 4096ull);
    }
    CHECK(g_ubd_bm_over == 1, "dirty-word log overflow sets fallback flag");
    CHECK(ubd_pf_hit(UBD_BM_BASE + (uint64_t)(UBD_BM_DIRTY_MAX + 63) * (64ull * 4096ull),
                     UBD_BM_BASE + (uint64_t)(UBD_BM_DIRTY_MAX + 63) * (64ull * 4096ull) + 4),
          "page past dirty-word log cap still hits in bitmap");
    cpu_reset();
    CHECK(bm_all_zero() && !g_ubd_bm_over && g_ubd_bm_n == 0, "dirty-word overflow resets entire bitmap to zero");
}

static uint64_t rng_next(uint64_t *s) {
    uint64_t x = *s; x ^= x << 13; x ^= x >> 7; x ^= x << 17; return *s = x;
}

static void test_randomized_equivalence(void) {
    uint64_t seed = 0x9e3779b97f4a7c15ull;
    struct { uint64_t lo, hi; } ref[512];
    int ok_hits = 1, ok_covers = 1, ok_no_fn = 1;
    for (int round = 0; round < 40; round++) {
        cpu_reset();
        int nref = 0;
        int mode = round % 4;   // 0: out-of-window, 1: in-window, 2: mixed + straddling, 3: includes wide updates
        if (mode == 2) { g_ubd_bm_anchored = 1; g_ubd_bm_base = UBD_BM_BASE; }
        int nupd = 60 + (int)(rng_next(&seed) % 140);
        for (int i = 0; i < nupd && g_nubd < UBD_MAX - 1; i++) {
            uint64_t r = rng_next(&seed);
            uint64_t lo;
            if (mode == 0) lo = 0x180000000ull + (r % 2048) * 4096ull + ((r >> 16) & 0xfe0);
            else if (mode == 1) lo = UBD_BM_BASE + (r % 2048) * 4096ull + ((r >> 16) & 0xfe0);
            else {
                int sel = (int)(r % 4);
                if (sel == 0) lo = 0x180000000ull + ((r >> 4) % 1024) * 4096ull;
                else if (sel == 1) lo = UBD_BM_BASE + ((r >> 4) % 1024) * 4096ull;
                else if (sel == 2) lo = UBD_BM_BASE - 8192ull + ((r >> 4) % 8) * 4096ull;
                else lo = UBD_BM_END - 8192ull + ((r >> 4) % 8) * 4096ull;
            }
            uint64_t sz = (mode == 3 && (r % 29 == 0)) ? (17 + (r % 12)) * 4096ull : 16ull + (r % 36864ull);
            uint64_t hi = lo + sz;
            cpu_add(lo, hi);
            ref[nref++] = (typeof(ref[0])){lo, hi};
        }
        for (int q = 0; q < 200; q++) {
            uint64_t r = rng_next(&seed);
            uint64_t lo;
            if (q < 100 && nref) {
                int idx = (int)(r % (uint64_t)nref);
                lo = ref[idx].lo + ((r >> 16) % 3) * 4096ull - 4096ull;
            } else if (mode == 0) {
                lo = 0x180000000ull + (r % 2200) * 4096ull;
            } else if (mode == 1) {
                lo = UBD_BM_BASE + (r % 2200) * 4096ull;
            } else {
                int sel = (int)(r % 4);
                if (sel == 0) lo = 0x180000000ull + ((r >> 4) % 1100) * 4096ull;
                else if (sel == 1) lo = UBD_BM_BASE + ((r >> 4) % 1100) * 4096ull;
                else if (sel == 2) lo = UBD_BM_BASE - 12288ull + ((r >> 4) % 10) * 4096ull;
                else lo = UBD_BM_END - 12288ull + ((r >> 4) % 10) * 4096ull;
            }
            uint64_t hi = lo + 4ull + (r % 20480ull);
            int want = 0;
            for (int i = 0; i < nref; i++) if (lo < ref[i].hi && ref[i].lo < hi) { want = 1; break; }
            int want_cov = 1;
            for (uint64_t at = lo; at < hi;) {
                uint64_t next = at;
                for (int i = 0; i < nref; i++) if (ref[i].lo <= at && ref[i].hi > next) next = ref[i].hi;
                if (next == at) { want_cov = 0; break; }
                at = next;
            }
            int pf = ubd_pf_hit(lo, hi);
            int got = ubd_hits(lo, hi);
            int got_cov = ubd_covers(lo, hi);
            if (want && !pf) ok_no_fn = 0;
            if (got != want) ok_hits = 0;
            if (got_cov != want_cov) ok_covers = 0;
        }
    }
    cpu_reset();
    CHECK(ok_no_fn, "randomized union: zero false negatives in ubd_pf_hit");
    CHECK(ok_hits, "randomized union: ubd_hits matches reference 100%");
    CHECK(ok_covers, "randomized union: ubd_covers matches reference 100%");
    CHECK(bm_all_zero() && pf_all_zero(), "randomized union: clean after reset");
}

static void test_dynamic_switch2_window_and_cov(void) {
    cpu_reset();
    // Switch 2 128 GiB alias region address (e.g., 0x7e_0a00_0000): bitmap must anchor dynamically to 0x7e_0000_0000.
    const uint64_t s2_base = 0x7e0a000000ull;
    for (int i = 0; i < 128; i++) {
        uint64_t lo = s2_base + (uint64_t)i * 65536ull;
        cpu_add(lo, lo + 32768ull);
    }
    CHECK(g_ubd_bm_anchored && g_ubd_bm_base == 0x7e00000000ull, "Switch 2 address anchors bitmap window to 8 GiB block");
    CHECK(g_ubd_pf_n == 0 && !g_ubd_pf_full && pf_all_zero(), "1024 Switch 2 pages stay in O(1) bitmap without touching hash table");
    CHECK(ubd_pf_hit(s2_base, s2_base + 4) && ubd_hits(s2_base, s2_base + 4), "Switch 2 bitmap hits updated page");
    CHECK(!ubd_pf_hit(s2_base + 32768ull, s2_base + 32772ull), "Switch 2 bitmap rejects gap page in O(1)");
    CHECK(ubd_covers(s2_base, s2_base + 32768ull) && !ubd_covers(s2_base, s2_base + 32772ull), "g_ubd_cov exact boundary cover");

    // Adjacent & overlapping out-of-order interval merging in g_ubd_cov
    cpu_reset();
    cpu_add(s2_base + 256, s2_base + 512);
    cpu_add(s2_base + 0, s2_base + 128);
    CHECK(g_nubd_cov == 2 && !ubd_covers(s2_base, s2_base + 512), "disjoint intervals stay separate");
    cpu_add(s2_base + 128, s2_base + 256);   // bridges both adjacent endpoints
    CHECK(g_nubd_cov == 1 && ubd_covers(s2_base, s2_base + 512), "adjacent bridge merges into one covering interval");
    cpu_add(s2_base + 64, s2_base + 192);    // strictly interior update
    CHECK(g_nubd_cov == 1 && ubd_covers(s2_base, s2_base + 512), "interior update preserves merged interval");
    cpu_reset();
    CHECK(g_nubd_cov == 0 && !g_ubd_bm_anchored && bm_all_zero() && pf_all_zero(), "reset clears dynamic anchor and g_ubd_cov");
}

static void test_metal_saturation_flush_and_reuse(void) {
    setenv("DM_NVN_UB_DEFER", "1", 1);
    setenv("DM_NVN_UB_LAZY", "160", 1);
    mtl_init();

    enum { LEN = 8 << 20, STRIDE = 65536, SIZE = 32768 };
    uint8_t *mem = mmap(NULL, LEN, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    CHECK(mem != MAP_FAILED, "Metal test pool allocated");
    if (mem == MAP_FAILED) return;
    memset(mem, 0xA5, LEN);
    mtl_pool_add(mem, LEN);
    state_reset(); memset(&R, 0, sizeof R);

    uint8_t *buf = malloc(SIZE);
    CHECK(buf != NULL, "staging buffer allocated");
    if (!buf) { mtl_pool_del(mem); munmap(mem, LEN); return; }

    // Pass 1: 128 * 32 KiB updates (1024 distinct pages), plus overlapping last-write-wins patch, plus gap insert
    mtl_sub_begin();
    const uint64_t base = (uintptr_t)mem;
    for (int i = 0; i < 128; i++) {
        memset(buf, (uint8_t)(0x10 + (i & 0x7f)), SIZE);
        mtl_sub_update(buf, base + (uint64_t)i * STRIDE, SIZE);
    }
    CHECK(g_nubd == 128, "Metal pass 1 deferred 128 updates");
    CHECK(ubd_hits(base, base + 4), "Metal pass 1 first word hits");
    CHECK(ubd_hits(base + 127ull * STRIDE, base + 127ull * STRIDE + 4), "Metal pass 1 last word hits");
    CHECK(!ubd_hits(base + SIZE, base + SIZE + 4), "Metal pass 1 gap misses before insert");

    // Insert into the gap, overwrite exact-range in place, and overwrite 64 bytes inside update 0 (last-write-wins check)
    uint8_t gap_val[4] = {0xDE, 0xAD, 0xBE, 0xEF};
    mtl_sub_update(gap_val, base + SIZE, 4);
    CHECK(ubd_hits(base + SIZE, base + SIZE + 4), "Metal pass 1 gap hits after insert");
    int nubd_before = g_nubd;
    uint8_t gap_val2[4] = {0xCA, 0xFE, 0xBA, 0xBE};
    mtl_sub_update(gap_val2, base + SIZE, 4);
    CHECK(g_nubd == nubd_before, "exact-range repeat update overwrites in place without shifting/growing g_nubd");
    memcpy(gap_val, gap_val2, 4);

    uint8_t patch_val[64];
    memset(patch_val, 0x5C, sizeof patch_val);
    mtl_sub_update(patch_val, base + 128, sizeof patch_val);

    // Check ubd_read sees the layered last-write-wins bytes before GPU flush
    uint8_t readback[256];
    CHECK(ubd_covers(base, base + sizeof readback), "Metal pass 1 ubd_covers holds across overlap");
    ubd_read(base, sizeof readback, readback);
    int read_ok = 1;
    for (int i = 0; i < 256; i++) {
        uint8_t expect = (i >= 128 && i < 192) ? 0x5C : 0x10;
        if (readback[i] != expect) { read_ok = 0; break; }
    }
    CHECK(read_ok, "Metal pass 1 ubd_read preserves last-write-wins ordering");

    uint64_t f1 = mtl_sub_commit();
    CHECK(mtl_wait(f1, 5000000000ull), "Metal pass 1 submission completed");
    mtl_drain();

    // Verify landed bytes in pool memory
    int bytes_ok = 1;
    for (int i = 0; i < 128 && bytes_ok; i++) {
        uint8_t expect = (uint8_t)(0x10 + (i & 0x7f));
        const uint8_t *p = mem + (size_t)i * STRIDE;
        if (i == 0) {
            for (int j = 0; j < 256; j++) {
                uint8_t e = (j >= 128 && j < 192) ? 0x5C : expect;
                if (p[j] != e) { bytes_ok = 0; break; }
            }
            if (memcmp(p + SIZE, gap_val, 4) != 0) bytes_ok = 0;
            if (p[SIZE + 4] != 0xA5) bytes_ok = 0;
        } else {
            if (p[0] != expect || p[SIZE - 1] != expect || p[SIZE] != 0xA5) bytes_ok = 0;
        }
    }
    CHECK(bytes_ok, "Metal pass 1 landed exact bytes including overlap and untouched gaps");
    CHECK(g_nubd == 0 && g_ubd_pf_n == 0 && !g_ubd_pf_full && !g_ubd_wide && pf_all_zero() && bm_all_zero(),
          "Metal pass 1 flush cleanly reset filter state");

    // Pass 2: immediate reuse of the same pool with fresh values
    mtl_sub_begin();
    uint8_t reuse_val[16];
    memset(reuse_val, 0x77, sizeof reuse_val);
    mtl_sub_update(reuse_val, base + STRIDE + SIZE, sizeof reuse_val);
    CHECK(!ubd_hits(base, base + 4), "Metal pass 2 stale address from pass 1 misses");
    CHECK(ubd_hits(base + STRIDE + SIZE, base + STRIDE + SIZE + 16), "Metal pass 2 new update hits");
    uint64_t f2 = mtl_sub_commit();
    CHECK(mtl_wait(f2, 5000000000ull), "Metal pass 2 reuse submission completed");
    mtl_drain();

    int reuse_ok = 1;
    for (int j = 0; j < 16; j++) if (mem[STRIDE + SIZE + j] != 0x77) reuse_ok = 0;
    if (mem[STRIDE + SIZE + 16] != 0xA5) reuse_ok = 0;
    CHECK(reuse_ok, "Metal pass 2 landed exact bytes on reused pool");

    free(buf);
    mtl_pool_del(mem);
    munmap(mem, LEN);
}

int main(void) { @autoreleasepool {
    alarm(10);   // fail fast if any probe regresses into an infinite loop
    test_out_of_window_saturation();
    test_in_window_decoupled_bitmap();
    test_window_boundaries();
    test_wide_and_bm_clear_leak();
    test_dynamic_switch2_window_and_cov();
    test_randomized_equivalence();
    test_metal_saturation_flush_and_reuse();
    printf("t_ubd_pf: %d checks, %d failed\n", checks, failed); fflush(stdout);
    _exit(failed != 0);
}}
