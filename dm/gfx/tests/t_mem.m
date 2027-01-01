// Standalone CPU-only unit test for Layer 1 nvn_mem.m (linked with Layer 0 nvn_device.m, Layer 1 nvn_owner.m, and nvn_tex.c — no nvn_mtl.m, no hle_nvn.c, no Metal GPU).
// Verifies zero reverse link-time dependencies on Layers 2-4, runtime hook dispatch, guest pool ranges, addressed ranges, vrange/bbuf tables,
// gwi_set interval merging + OOM realloc hook + read counter, cross-submission write history (gw/um/hw/ubwp), and compute RO/WR storage masks.
#import "../nvn/nvn_mem.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

// Minimal host/dirty/sparse stubs for standalone linking without hle_nvn.c or crash.c.
int dm_guest_file_active(void) { return 0; }
void nvn_dirty_open(const void *addr, size_t len) { (void)addr; (void)len; }
void nvn_dirty_close(void) {}
_Atomic uint64_t g_nvn_vp_gen;
int nvn_sparse_alias(uint64_t lo, uint64_t hi) { (void)lo; (void)hi; return 0; }
int nvn_sparse_read_alias(uint64_t lo, uint64_t hi) { (void)lo; (void)hi; return 0; }

static int checks, failed;
#define CHECK(label, cond) do { checks++; if (!(cond)) { failed++; fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); } } while (0)

static int g_hook_init_n, g_hook_reg_bump_n, g_hook_as_drop_n;
static const void *g_hook_last_drop;
static void stub_init(void) { g_hook_init_n++; }
static void stub_reg_bump(void) { g_hook_reg_bump_n++; }
static void stub_as_drop(const void *pool) { g_hook_as_drop_n++; g_hook_last_drop = pool; }

static int g_fail_realloc;
static void *hook_realloc(void *p, size_t n) { return g_fail_realloc ? NULL : realloc(p, n); }
static _Atomic uint64_t g_gwi_reads;

int main(void) { @autoreleasepool {
    // 1. Runtime hooks: pool add/del/replace invoke downward hooks cleanly with no Metal device.
    nvn_mem_hooks h = {
        .init = stub_init,
        .reg_pool_bump = stub_reg_bump,
        .as_drop_pool = stub_as_drop,
    };
    nvn_mem_set_runtime_hooks(&h);

    const uintptr_t p0 = 0x100000000ull, p1 = 0x100100000ull, p2 = 0x100200000ull;
    const uint64_t psz = 0x100000ull;
    mtl_pool_add_flags((const void *)p0, psz, 0);
    CHECK("mtl_pool_add invokes init and reg_pool_bump hooks", g_hook_init_n == 1 && g_hook_reg_bump_n == 1);
    CHECK("mtl_addr_known finds added pool and rejects outside",
          mtl_addr_known(p0, 64) && mtl_addr_known(p0 + psz - 16, 16) && !mtl_addr_known(p0 + psz - 8, 16) && !mtl_addr_known(p1, 16));
    uint64_t slo = 0, shi = 0; uint32_t sflags = 0;
    CHECK("mtl_pool_span_flags reports exact span",
          mtl_pool_span_flags(p0 + 0x1234, &slo, &shi, &sflags) && slo == p0 && shi == p0 + psz && sflags == 0);

    // Replace sparse runs and verify prun_notes_take records replaced range.
    uint64_t prun_seen = atomic_load(&g_prun_gen);
    const void *adds[2] = { (const void *)p1, (const void *)p2 };
    uint64_t add_sz[2] = { psz, psz };
    mtl_pool_replace(NULL, 0, adds, add_sz, 2);
    CHECK("mtl_pool_replace adds contiguous virtual runs",
          mtl_addr_known(p1, 2 * psz) && mtl_pool_span_flags(p1 + 0x100, &slo, &shi, &sflags) && slo == p1 && shi == p1 + 2 * psz && (sflags & NVN_MEMORY_POOL_FLAGS_VIRTUAL));
    const void *dels[1] = { (const void *)p1 };
    mtl_pool_replace(dels, 1, NULL, NULL, 0);
    uint64_t notes[4][2]; int nbufs = 0;
    int nn = prun_notes_take(&prun_seen, notes, NULL, &nbufs, 4);
    CHECK("mtl_pool_replace records replaced run in prun_notes_take", nn == 1 && notes[0][0] == p1 && notes[0][1] == p1 + psz && g_hook_last_drop == (const void *)p1);
    mtl_pool_del((const void *)p0);
    mtl_pool_del((const void *)p2);
    CHECK("mtl_pool_del removes pool and invokes as_drop_pool", !mtl_addr_known(p0, 16) && g_hook_as_drop_n == 3 && g_hook_last_drop == (const void *)p2);

    // 2. Addressed range coalescing and unaddress splitting.
    mtl_pool_addressed((const void *)0x200000000ull, 0x10000);
    mtl_pool_addressed((const void *)0x200010000ull, 0x10000);
    os_unfair_lock_lock(&g_mu);
    CHECK("adjacent addressed ranges coalesce into one", g_naddr == 1 && addr_meets(0x200005000ull, 0x200015000ull));
    os_unfair_lock_unlock(&g_mu);
    mtl_pool_unaddress((const void *)0x200008000ull, 0x4000);
    os_unfair_lock_lock(&g_mu);
    CHECK("mtl_pool_unaddress splits interior range cleanly",
          g_naddr == 2 && addr_meets(0x200000000ull, 0x200008000ull) && !addr_meets(0x200008000ull, 0x20000c000ull) && addr_meets(0x20000c000ull, 0x200020000ull));
    os_unfair_lock_unlock(&g_mu);
    mtl_pool_unaddress((const void *)0x200000000ull, 0x20000);
    os_unfair_lock_lock(&g_mu);
    CHECK("full unaddress clears addressed table", g_naddr == 0);
    os_unfair_lock_unlock(&g_mu);

    // 3. Virtual-pool NVNbuffer (g_vbuf) and BIG_MIN NVNbuffer (g_bbuf) range tables.
    uint64_t vg0 = atomic_load(&g_vbuf_gen);
    int b1 = 0, b2 = 0, pool_id = 0;
    mtl_vbuf_add(&b1, &pool_id, (const void *)0x300000000ull, 0x4000);
    mtl_vbuf_add(&b2, &pool_id, (const void *)0x300002000ull, 0x8000);
    CHECK("mtl_vbuf_add bumps g_vbuf_gen", atomic_load(&g_vbuf_gen) == vg0 + 2);
    uintptr_t rlo = 0, rhi = 0;
    os_unfair_lock_lock(&g_mu);
    CHECK("vrange_find_max picks furthest hi covering addr",
          vrange_find_max(&g_vbuf, 0x300003000ull, &rlo, &rhi) && rlo == 0x300002000ull && rhi == 0x30000a000ull);
    CHECK("vrange_overlaps detects overlap and gap",
          vrange_overlaps(&g_vbuf, 0x300009000ull, 0x30000b000ull) && !vrange_overlaps(&g_vbuf, 0x30000a000ull, 0x30000c000ull));
    os_unfair_lock_unlock(&g_mu);
    mtl_vbuf_drop_pool(&pool_id);
    CHECK("mtl_vbuf_drop_pool empties tracked entries", atomic_load(&g_vbuf_n) == 0);

    mtl_bbuf_add(&b1, &pool_id, (const void *)0x400010000ull, 0x20000);
    uintptr_t blo = 0, bhi = 0;
    CHECK("big_bbuf_bound narrows sub-pool NVNbuffer",
          big_bbuf_bound(0x400015000ull, 0x400000000ull, 0x410000000ull, &blo, &bhi) && blo == 0x400010000ull && bhi == 0x400030000ull);
    CHECK("big_bbuf_bound rejects whole-pool NVNbuffer",
          !big_bbuf_bound(0x400015000ull, 0x400010000ull, 0x400030000ull, &blo, &bhi));
    mtl_bbuf_del(&b1);
    CHECK("mtl_bbuf_del clears entry", atomic_load(&g_bbuf_n) == 0);

    // 4. gwi_set interval merging, read counter, and realloc OOM hook.
    nvn_mem_set_realloc(hook_realloc);
    g_gwi_read_counter = &g_gwi_reads;
    gwi_set ws = {0};
    uint64_t lo1 = 0x500000000ull, hi1 = 0x500100000ull;
    uint64_t lo2 = 0x500080000ull, hi2 = 0x500180000ull;
    CHECK("gwi_put inserts first range", gwi_put(&ws, &lo1, &hi1, 1, 1, 10) && ws.n == 1 && ws.max_fence == 10);
    CHECK("gwi_put splits overlap keeping newest fence per byte",
          gwi_put(&ws, &lo2, &hi2, 1, 1, 20) && ws.n == 2 && ws.v[0].lo == lo1 && ws.v[0].hi == lo2 && ws.v[0].fence == 10 && ws.v[1].lo == lo2 && ws.v[1].hi == hi2 && ws.v[1].fence == 20);
    atomic_store(&g_gwi_reads, 0);
    CHECK("gwi_live envelope reject performs 0 binary-search reads", !gwi_live(&ws, lo1 - 0x1000, lo1, 5) && atomic_load(&g_gwi_reads) == 0);
    atomic_store(&g_gwi_reads, 0);
    CHECK("gwi_fence returns per-byte newest fence and counts reads", gwi_fence(&ws, lo1, lo2, 5) == 10 && gwi_fence(&ws, lo1, hi2, 5) == 20 && atomic_load(&g_gwi_reads) > 0);
    ws.cap = ws.n;
    g_fail_realloc = 1;
    uint64_t lo3 = 0x500300000ull, hi3 = 0x500400000ull;
    CHECK("gwi_put OOM via nvn_mem_set_realloc returns 0 leaving existing ranges intact",
          !gwi_put(&ws, &lo3, &hi3, 1, 1, 30) && ws.n == 2 && gwi_live(&ws, lo1, lo1 + 16, 5));
    g_fail_realloc = 0;
    free(ws.v);
    nvn_mem_set_realloc(NULL);
    g_gwi_read_counter = NULL;

    // 5. Cross-submission GPU write history (gw_put / um_put / ubwp / gw_fence_since).
    atomic_store(&g_done, 100);
    atomic_store(&g_fence, 120);
    const uint64_t ga = 0x600000000ull;
    gw_put(ga + 0x100, ga + 0x200, 110, 100);
    CHECK("gw_put marks page live and sub-page exact in ubwp",
          gw_live(ga + 0x100, ga + 0x110) && gw_live_exact(ga + 0x100, ga + 0x110) && !gw_live_exact(ga + 0x400, ga + 0x440) && gw_fence_since(ga, ga + 0x1000, 100) == 110);
    uint8_t src[16] = {1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16};
    uint8_t dst[32] = {0};
    um_put(ga + 0x2000 + 8, ga + 0x2000 + 24, src, 115, 100);
    CHECK("um_put tracks byte-exact inline updates and overlays them",
          um_hits(ga + 0x2000 + 8, ga + 0x2000 + 24, 100) && !um_hits(ga + 0x2000, ga + 0x2000 + 8, 100));
    um_overlay(ga + 0x2000, ga + 0x2000 + 32, dst, 100);
    CHECK("um_overlay writes exact remembered bytes", dst[7] == 0 && dst[8] == 1 && dst[23] == 16 && dst[24] == 0);
    atomic_store(&g_done, 120);
    CHECK("advancing g_done retires gw and um writes", !gw_live(ga + 0x100, ga + 0x110) && !um_hits(ga + 0x2000 + 8, ga + 0x2000 + 24, 120));

    // 6. Compute storage RO/WR masks.
    uint32_t ro = 0, wr = 0;
    mtl_cs_sb_masks(0xdeadbeefull, &ro, &wr);
    CHECK("unknown compute program defaults to ro=0 wr=0xffff", ro == 0 && wr == 0xffffu);
    mtl_cs_sb_learn(0xdeadbeefull, 0x0005u, 0x000au);
    mtl_cs_sb_masks(0xdeadbeefull, &ro, &wr);
    CHECK("mtl_cs_sb_learn stores exact ro and wr masks", ro == 0x0005u && wr == 0x000au && mtl_cs_ro_mask(0xdeadbeefull) == 0x0005u);
    mtl_cs_ro_learn(0xcafebabeull, 0x0003u);
    mtl_cs_sb_masks(0xcafebabeull, &ro, &wr);
    CHECK("mtl_cs_ro_learn derives complementary wr mask", ro == 0x0003u && wr == 0xfffcu);

    nvn_mem_set_runtime_hooks(NULL);
    printf("t_mem: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
