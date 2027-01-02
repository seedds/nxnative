// Edge-snapshot allocation failures in pkg_edges_take and pkg_edges_gpu must not copy into NULL or leave partial/stale edge snapshots behind;
// they must drop any heap snapshot, preserve the conservative re-upload fallback, and keep edge-snapshot accounting exact.
#import <Metal/Metal.h>
#include <pthread.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include "../nvn/nvn_mtl.m"

void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed;
#define EXPECT(name, want, got) do { checks++; uint64_t w_ = (uint64_t)(want), g_ = (uint64_t)(got); if (w_ != g_) { failed++; fprintf(stderr, "%s: expected %llu, got %llu\n", name, (unsigned long long)w_, (unsigned long long)g_); } } while (0)

static int g_arm, g_calls, g_fail_on;
static void *g_live[16];
static int g_live_n;

static void *edge_test_malloc(size_t n) {
    if (g_arm) {
        g_calls++;
        if (g_fail_on && g_calls == g_fail_on) return NULL;
        void *p = malloc(n);
        if (p && g_live_n < 16) g_live[g_live_n++] = p;
        return p;
    }
    return malloc(n);
}

static void edge_test_free(void *p) {
    if (p) {
        for (int i = 0; i < g_live_n; i++) {
            if (g_live[i] == p) { g_live[i] = g_live[--g_live_n]; break; }
        }
    }
    free(p);
}

@interface FakeEdgeBuf : NSObject { @public void *buf; NSUInteger len; } @end
@implementation FakeEdgeBuf
- (void *)contents { return buf; }
- (NSUInteger)length { return len; }
- (NSUInteger)allocatedSize { return len; }
- (id)heap { return nil; }
@end

@interface FakeEdgeDev : NSObject { @public FakeEdgeBuf *next; } @end
@implementation FakeEdgeDev
- (id)newBufferWithLength:(NSUInteger)length options:(MTLResourceOptions)options {
    (void)options;
    FakeEdgeBuf *b = next;
    next = nil;
    if (b && !b->len) b->len = length;
    return b;
}
@end

typedef struct {
    _Atomic int state;   // 0 = idle, 1 = run teardown, 2 = quit
    int mode;
    uint8_t *mem;
    size_t len;
    pool_t *po;
    void *pka, *pkb;     // CFBridgingRetain'd NvPkg refs handed to teardown thread
} hot_teardown_ctx;

static void *hot_teardown_worker(void *arg) {
    hot_teardown_ctx *c = (hot_teardown_ctx *)arg;
    for (;;) {
        int st = atomic_load_explicit(&c->state, memory_order_acquire);
        if (st == 2) break;
        if (st != 1) { sched_yield(); continue; }
        @autoreleasepool {
            NvPkg *a = CFBridgingRelease(c->pka);
            NvPkg *b = CFBridgingRelease(c->pkb);
            c->pka = c->pkb = NULL;
            if (c->mode == 0) {
                [a nvnOwnMarkRetired];
                [b nvnOwnMarkRetired];
            } else if (c->mode == 1) {
                mtl_alias_drop_pool(c->po);
            } else if (c->mode == 2) {
                mtl_pkg_hot_drop_mem(c->mem, c->len);
            } else {
                [a nvnOwnMarkRetired];
                mtl_pkg_hot_drop_mem(c->mem, c->len);
            }
            nvn_dirty_remove_range(c->mem);
            munmap(c->mem, c->len);
            a = nil;
            b = nil;
        }
        atomic_store_explicit(&c->state, 0, memory_order_release);
    }
    return NULL;
}

void crash_install(void);

int main(void) { @autoreleasepool {
    nvn_tex_set_edge_alloc(edge_test_malloc, edge_test_free);
    crash_install();
    size_t pg = (size_t)getpagesize();
    size_t pool_len = pg * 6;
    uint8_t *pool = mmap(NULL, pool_len, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    EXPECT("pool mapped", 1, pool != MAP_FAILED);
    nvn_dirty_add_range(pool, pool_len);

    // Match #3240 Run 2's geometry on 16 KB pages: start 12 KB into page 0 (edge0 = 4 KB), span 64 KB (edge1 = 12 KB).
    size_t edge0_want = pg / 4;
    size_t edge1_want = pg - edge0_want;
    size_t tex_off = pg - edge0_want;
    size_t tex_size = pg * 4;
    for (size_t i = 0; i < pool_len; i++) pool[i] = (uint8_t)((i * 37 + 11) & 0xff);

    tex_t t;
    memset(&t, 0, sizeof t);
    t.serial = 1916923;
    t.mem = pool + tex_off;
    t.L.size = tex_size;
    t.d.width = 256; t.d.height = 256; t.d.depth = 1; t.d.levels = 1; t.d.format = 0x87;

    uint64_t a0, b0, p0, f0, fb0;
    mtl_pkg_edge_stats(&a0, &b0, &p0, &f0, &fb0);
    EXPECT("initial live edge allocs", 0, a0);
    EXPECT("initial live edge bytes", 0, b0);
    EXPECT("initial edge fail count", 0, f0);

    // 1. Happy path: both edges snapshot, writes beside stay clean, writes inside trigger re-upload.
    {
        NvPkg *pk = [NvPkg new];
        pk->span = nvn_dirty_span(t.mem, t.L.size);
        EXPECT("tracked span", 1, pk->span != NULL);
        pk->stamp = nvn_dirty_now();
        nvn_dirty_protect(t.mem, t.L.size);
        g_arm = 1; g_calls = 0; g_fail_on = 0;
        pkg_edges_take(pk, &t);
        g_arm = 0;
        EXPECT("happy: two mallocs", 2, g_calls);
        EXPECT("happy: two tracked live heap buffers", 2, g_live_n);
        EXPECT("happy: edge0 length", edge0_want, pk->edge_n[0]);
        EXPECT("happy: edge1 length", edge1_want, pk->edge_n[1]);
        EXPECT("happy: edge0 non-null", 1, pk->edge[0] != NULL);
        EXPECT("happy: edge1 non-null", 1, pk->edge[1] != NULL);
        mtl_pkg_edge_stats(&a0, &b0, &p0, &f0, &fb0);
        EXPECT("happy: live allocs", 2, a0);
        EXPECT("happy: live bytes", edge0_want + edge1_want, b0);
        EXPECT("happy: peak bytes", edge0_want + edge1_want, p0);
        EXPECT("happy: zero failures", 0, f0);

        pool[tex_off - 16] ^= 0x55;   // neighbor write in page 0
        EXPECT("happy: write beside edge0 is clean", 1, pkg_edges_clean(pk, &t));
        pool[tex_off + tex_size + 16] ^= 0x55;   // neighbor write in last page
        EXPECT("happy: write beside edge1 is clean", 1, pkg_edges_clean(pk, &t));
        pool[tex_off + tex_size - 16] ^= 0xAA;   // write inside edge1's own bytes
        EXPECT("happy: write inside edge1 is dirty", 0, pkg_edges_clean(pk, &t));

        // 1b. Sub-page in-flight GPU writes (g_um and g_gwx/g_ubwp) on the same 4 KB page as a small packaged texture:
        //     disjoint neighbor writes on the same 4 KB page must keep pkg_edges_clean() clean, while overlapping writes must bail out.
        {
            tex_t sm;
            memset(&sm, 0, sizeof sm);
            sm.serial = 1916924;
            sm.mem = pool + 512;   // [512, 1024) inside page 0
            sm.L.size = 512;
            sm.d.width = 4; sm.d.height = 4; sm.d.depth = 1; sm.d.levels = 1; sm.d.format = 0x87;
            NvPkg *spk = [NvPkg new];
            spk->span = nvn_dirty_span(sm.mem, sm.L.size);
            spk->stamp = nvn_dirty_now();
            nvn_dirty_protect(sm.mem, sm.L.size);
            pkg_edges_take(spk, &sm);
            uint64_t base = (uint64_t)(uintptr_t)pool;
            uint64_t live_fence = atomic_load(&g_done) + 5;
            uint8_t dummy[256] = {0};
            // In-flight g_um write at [0, 256) on the same 4 KB page (disjoint from [512, 1024))
            um_put(base, base + 256, dummy, live_fence, atomic_load(&g_done));
            pool[0] ^= 0x33;
            EXPECT("sub-page g_um neighbor write keeps pkg_edges_clean clean", 1, pkg_edges_clean(spk, &sm));
            // In-flight g_gwx + g_ubwp write at [2048, 2304) on the same 4 KB page (disjoint from [512, 1024))
            gw_put(base + 2048, base + 2304, live_fence, atomic_load(&g_done));
            pool[2048] ^= 0x33;
            EXPECT("sub-page g_gwx neighbor write keeps pkg_edges_clean clean", 1, pkg_edges_clean(spk, &sm));
            // In-flight g_um write overlapping [512, 576) inside the texture must bail out
            um_put(base + 512, base + 576, dummy, live_fence, atomic_load(&g_done));
            EXPECT("overlapping in-flight g_um write forces pkg_edges_clean bailout", 0, pkg_edges_clean(spk, &sm));
            // Advance g_done past live_fence, then test overlapping g_gwx write
            atomic_store(&g_done, live_fence);
            uint64_t live_fence2 = live_fence + 5;
            gw_put(base + 768, base + 832, live_fence2, live_fence);
            EXPECT("overlapping in-flight g_gwx write forces pkg_edges_clean bailout", 0, pkg_edges_clean(spk, &sm));
            atomic_store(&g_done, live_fence2);
            spk = nil;
        }

        // 1c. More than 256 GPU writes of 256 KB or more elsewhere, in the submission and then running (Cyberpunk 2077's learned raw global memory ranges, issue #4382):
        //     a write beside the texture still uploads nothing, and one of them over the texture still does.
        {
            tex_t sm;
            memset(&sm, 0, sizeof sm);
            sm.serial = 1916925;
            sm.mem = pool + 512;
            sm.L.size = 512;
            sm.d.width = 4; sm.d.height = 4; sm.d.depth = 1; sm.d.levels = 1; sm.d.format = 0x87;
            NvPkg *spk = [NvPkg new];
            spk->span = nvn_dirty_span(sm.mem, sm.L.size);
            spk->stamp = nvn_dirty_now();
            nvn_dirty_protect(sm.mem, sm.L.size);
            pkg_edges_take(spk, &sm);
            uint64_t base = (uint64_t)(uintptr_t)pool, far = 0xa000000000ull, step = 0x100000, wide = 0x80000, f = atomic_load(&g_done) + 5;
            pend_reset();
            for (int i = 0; i < 300; i++) sbw_note(far + (uint64_t)i * step, wide, SBW_GPU);
            pool[0] ^= 0x33;
            EXPECT("300 wide writes elsewhere in the submission: a write beside the texture is clean", 1, pkg_edges_clean(spk, &sm));
            gw_commit(f); atomic_store(&g_fence, f); pend_reset();
            pool[2048] ^= 0x33;
            EXPECT("300 running wide writes elsewhere: a write beside the texture is clean", 1, pkg_edges_clean(spk, &sm));
            EXPECT("no fence to wait for at the texture", 0, mtl_gpu_write_fence_since(base + 512, 512, f - 5));
            EXPECT("a running one's own fence", f, mtl_gpu_write_fence_since(far + 299 * step, 16, f - 5));
            // One of 301 ends 64 bytes into the texture
            for (int i = 0; i < 300; i++) sbw_note(far + (uint64_t)i * step, wide, SBW_GPU);
            sbw_note(base + 576 - wide, wide, SBW_GPU);
            pool[0] ^= 0x33;
            EXPECT("one of 301 in the submission covers the texture: not clean", 0, pkg_edges_clean(spk, &sm));
            gw_commit(f + 1); atomic_store(&g_fence, f + 1); pend_reset();
            EXPECT("one of 301 running covers the texture: not clean", 0, pkg_edges_clean(spk, &sm));
            EXPECT("the fence to wait for is that write's", f + 1, mtl_gpu_write_fence_since(base + 512, 512, f - 5));
            atomic_store(&g_done, f + 1);
            EXPECT("once it has run, the texture's bytes are compared again: clean", 1, pkg_edges_clean(spk, &sm));
            pool[520] ^= 0x33;
            EXPECT("a write into the texture is not clean", 0, pkg_edges_clean(spk, &sm));
            sbw_note(far, 0, SBW_GPU);
            pool[520] ^= 0x33;
            EXPECT("a write of no known size in the submission: not clean", 0, pkg_edges_clean(spk, &sm));
            gw_commit(f + 2); atomic_store(&g_fence, f + 2); pend_reset();
            EXPECT("a running write of no known size: not clean", 0, pkg_edges_clean(spk, &sm));
            atomic_store(&g_done, f + 2);
            EXPECT("once it has run: clean", 1, pkg_edges_clean(spk, &sm));
            spk = nil;
        }

        // 2. Exact #3240 crash shape: edge0 succeeds, edge1 malloc returns NULL.
        pk->stamp = nvn_dirty_now();
        nvn_dirty_protect(t.mem, t.L.size);
        g_arm = 1; g_calls = 0; g_fail_on = 2;
        pkg_edges_take(pk, &t);
        g_arm = 0;
        EXPECT("edge1 OOM: attempted both allocations", 2, g_calls);
        EXPECT("edge1 OOM: partial edge0 freed", 0, g_live_n);
        EXPECT("edge1 OOM: edge0 cleared", 1, pk->edge[0] == NULL && pk->edge_n[0] == 0);
        EXPECT("edge1 OOM: edge1 cleared", 1, pk->edge[1] == NULL && pk->edge_n[1] == 0);
        mtl_pkg_edge_stats(&a0, &b0, &p0, &f0, &fb0);
        EXPECT("edge1 OOM: live allocs 0", 0, a0);
        EXPECT("edge1 OOM: live bytes 0", 0, b0);
        EXPECT("edge1 OOM: fail count 1", 1, f0);
        EXPECT("edge1 OOM: failed bytes recorded", edge1_want, fb0);
        pool[tex_off - 16] ^= 0x11;
        EXPECT("edge1 OOM: conservative fallback (not clean)", 0, pkg_edges_clean(pk, &t));

        // 3. Edge0 malloc returns NULL immediately.
        pk->stamp = nvn_dirty_now();
        nvn_dirty_protect(t.mem, t.L.size);
        g_arm = 1; g_calls = 0; g_fail_on = 1;
        pkg_edges_take(pk, &t);
        g_arm = 0;
        EXPECT("edge0 OOM: stopped after first failure", 1, g_calls);
        EXPECT("edge0 OOM: no live heap buffers", 0, g_live_n);
        EXPECT("edge0 OOM: edges cleared", 1, pk->edge[0] == NULL && pk->edge[1] == NULL && pk->edge_n[0] == 0 && pk->edge_n[1] == 0);
        mtl_pkg_edge_stats(&a0, &b0, &p0, &f0, &fb0);
        EXPECT("edge0 OOM: fail count 2", 2, f0);
        EXPECT("edge0 OOM: failed bytes accumulated", edge0_want + edge1_want, fb0);
        EXPECT("edge0 OOM: conservative fallback", 0, pkg_edges_clean(pk, &t));

        // 4. Undersized / null-contents pk->eb falls back conservatively without copying.
        FakeEdgeBuf *bad_eb = [FakeEdgeBuf new];
        bad_eb->buf = NULL; bad_eb->len = edge0_want + edge1_want;
        pk->eb = (id)bad_eb;
        pk->stamp = nvn_dirty_now();
        nvn_dirty_protect(t.mem, t.L.size);
        pkg_edges_take(pk, &t);
        EXPECT("null eb contents: edges cleared", 1, pk->edge[0] == NULL && pk->edge[1] == NULL && pk->edge_n[0] == 0 && pk->edge_n[1] == 0);
        EXPECT("null eb contents: conservative fallback", 0, pkg_edges_clean(pk, &t));
        uint8_t tiny[16];
        bad_eb->buf = tiny; bad_eb->len = sizeof tiny;
        pkg_edges_take(pk, &t);
        EXPECT("undersized eb: edges cleared", 1, pk->edge[0] == NULL && pk->edge[1] == NULL && pk->edge_n[0] == 0 && pk->edge_n[1] == 0);
        mtl_pkg_edge_stats(&a0, &b0, &p0, &f0, &fb0);
        EXPECT("eb failures counted", 4, f0);
        pk->eb = nil;

        // 5. Migration to GPU shared buffer (pkg_edges_gpu) transfers ownership out of heap accounting.
        pk->stamp = nvn_dirty_now();
        nvn_dirty_protect(t.mem, t.L.size);
        g_arm = 1; g_calls = 0; g_fail_on = 0;
        pkg_edges_take(pk, &t);
        g_arm = 0;
        EXPECT("pre-gpu: two live heap edges", 2, g_live_n);
        uint8_t *eb_mem = calloc(1, edge0_want + edge1_want);
        FakeEdgeBuf *good_eb = [FakeEdgeBuf new];
        good_eb->buf = eb_mem; good_eb->len = edge0_want + edge1_want;
        FakeEdgeDev *fdev = [FakeEdgeDev new];
        fdev->next = good_eb;
        id old_dev = g_dev;
        g_dev = (id)fdev;
        uint64_t e0n = 0, e1s = 0, e1n = 0;
        id<MTLBuffer> got_eb = pkg_edges_gpu(pk, &t, &e0n, &e1s, &e1n);
        g_dev = old_dev;
        EXPECT("pkg_edges_gpu returned shared buffer", 1, got_eb == (id)good_eb);
        EXPECT("pkg_edges_gpu freed heap edges", 0, g_live_n);
        mtl_pkg_edge_stats(&a0, &b0, &p0, &f0, &fb0);
        EXPECT("pkg_edges_gpu heap allocs 0", 0, a0);
        EXPECT("pkg_edges_gpu heap bytes 0", 0, b0);
        EXPECT("pkg_edges_gpu copied edge0", 0, memcmp(eb_mem, pool + tex_off, edge0_want));
        EXPECT("pkg_edges_gpu copied edge1", 0, memcmp(eb_mem + edge0_want, pool + tex_off + tex_size - edge1_want, edge1_want));
        pool[tex_off - 16] ^= 0x22;
        EXPECT("pkg_edges_gpu neighbor write still clean", 1, pkg_edges_clean(pk, &t));
        pk->eb = nil;
        pk->edge[0] = pk->edge[1] = NULL;
        pk->edge_n[0] = pk->edge_n[1] = 0;
        free(eb_mem);

        // 5b. Failed GPU shared-buffer allocation in pkg_edges_gpu (nil, null contents, undersized) must drop the stale heap
        //     snapshots, record the failure, and fall back conservatively so restoring pre-store bytes cannot skip re-upload.
        uint64_t fails_before = f0, fail_bytes_before = fb0;
        FakeEdgeBuf *null_eb = [FakeEdgeBuf new];
        null_eb->buf = NULL; null_eb->len = edge0_want + edge1_want;
        FakeEdgeBuf *short_eb = [FakeEdgeBuf new];
        short_eb->buf = tiny; short_eb->len = sizeof tiny;
        FakeEdgeBuf *gpu_fail_bufs[3] = { nil, null_eb, short_eb };
        const char *gpu_fail_names[3] = { "pkg_edges_gpu nil", "pkg_edges_gpu null contents", "pkg_edges_gpu undersized" };
        for (int c = 0; c < 3; c++) {
            pk->stamp = nvn_dirty_now();
            nvn_dirty_protect(t.mem, t.L.size);
            g_arm = 1; g_calls = 0; g_fail_on = 0;
            pkg_edges_take(pk, &t);
            g_arm = 0;
            EXPECT(gpu_fail_names[c], 2, g_live_n);
            fdev->next = gpu_fail_bufs[c];
            g_dev = (id)fdev;
            e0n = 1; e1s = 0; e1n = 1;
            got_eb = pkg_edges_gpu(pk, &t, &e0n, &e1s, &e1n);
            g_dev = old_dev;
            EXPECT(gpu_fail_names[c], 1, got_eb == nil && pk->eb == nil);
            EXPECT(gpu_fail_names[c], 1, e0n == 0 && e1n == 0 && e1s == ~0ull);
            EXPECT(gpu_fail_names[c], 0, g_live_n);
            EXPECT(gpu_fail_names[c], 1, pk->edge[0] == NULL && pk->edge[1] == NULL && pk->edge_n[0] == 0 && pk->edge_n[1] == 0);
            mtl_pkg_edge_stats(&a0, &b0, &p0, &f0, &fb0);
            EXPECT(gpu_fail_names[c], 0, a0);
            EXPECT(gpu_fail_names[c], 0, b0);
            EXPECT(gpu_fail_names[c], fails_before + (uint64_t)(c + 1), f0);
            EXPECT(gpu_fail_names[c], fail_bytes_before + (uint64_t)(c + 1) * (edge0_want + edge1_want), fb0);
            // Neighbor write while texture edge bytes match pre-store values must still force conservative re-upload.
            pool[tex_off - 16] ^= 0x44;
            EXPECT(gpu_fail_names[c], 0, pkg_edges_clean(pk, &t));
        }
    }

    // 6. NvPkg dealloc subtracts heap-owned edge snapshots back to zero.
    @autoreleasepool {
        NvPkg *pk2 = [NvPkg new];
        pk2->span = nvn_dirty_span(t.mem, t.L.size);
        pk2->stamp = nvn_dirty_now();
        nvn_dirty_protect(t.mem, t.L.size);
        g_arm = 1; g_calls = 0; g_fail_on = 0;
        pkg_edges_take(pk2, &t);
        g_arm = 0;
        mtl_pkg_edge_stats(&a0, &b0, &p0, &f0, &fb0);
        EXPECT("dealloc pre: live allocs 2", 2, a0);
        EXPECT("dealloc pre: live bytes", edge0_want + edge1_want, b0);
        pk2 = nil;
    }
    mtl_pkg_edge_stats(&a0, &b0, &p0, &f0, &fb0);
    EXPECT("dealloc post: live allocs 0", 0, a0);
    EXPECT("dealloc post: live bytes 0", 0, b0);
    EXPECT("dealloc post: shim live buffers 0", 0, g_live_n);

    // 7. pkg_hot_add allocation failure must NOT demote hot_edge or drop write protection on the shared edge page.
    //    Fill the initial 16-slot g_pkg_hot array first (section 1c already warmed capacity to 16), then fail the 16 -> 32 growth.
    @autoreleasepool {
        NSMutableArray *fill = [NSMutableArray arrayWithCapacity:16];
        for (int f = 0; f < 16; f++) {
            NvPkg *fpk = [NvPkg new];
            fpk->span = nvn_dirty_span(t.mem, t.L.size);
            fpk->stamp = nvn_dirty_now();
            nvn_dirty_protect(t.mem, t.L.size);
            pkg_edges_take(fpk, &t);
            for (int w = 0; w < 4; w++) {
                pool[tex_off - 16] ^= 0x11;
                EXPECT("hot edge OOM fill warmup", 1, pkg_edges_clean(fpk, &t));
            }
            EXPECT("hot edge OOM fill registered", 1, (fpk->hot_edge & 1) != 0 && fpk->hot_pos != 0);
            [fill addObject:fpk];
        }
        NvPkg *pk_oom = [NvPkg new];
        pk_oom->span = nvn_dirty_span(t.mem, t.L.size);
        pk_oom->stamp = nvn_dirty_now();
        nvn_dirty_protect(t.mem, t.L.size);
        pkg_edges_take(pk_oom, &t);
        for (int i = 0; i < 3; i++) {
            pool[tex_off - 16] ^= 0x11;
            EXPECT("hot edge OOM warmup clean", 1, pkg_edges_clean(pk_oom, &t));
        }
        pool[tex_off - 16] ^= 0x11;
        g_arm = 1; g_calls = 0; g_fail_on = 1;
        int clean_oom = pkg_edges_clean(pk_oom, &t);
        g_arm = 0;
        EXPECT("hot edge OOM: skip still clean", 1, clean_oom);
        EXPECT("hot edge OOM: hot_add alloc attempted", 1, g_calls);
        EXPECT("hot edge OOM: hot_edge stays clear", 0, pk_oom->hot_edge);
        EXPECT("hot edge OOM: hot_pos stays clear", 0, pk_oom->hot_pos);
        uintptr_t plo = 0, phi = 0;
        pkg_prot_span(pk_oom, &t, &plo, &phi);
        EXPECT("hot edge OOM: pkg_prot_span keeps page 0 lo", (uintptr_t)(pool + tex_off), plo);
        EXPECT("hot edge OOM: pkg_prot_span keeps full hi", (uintptr_t)(pool + tex_off + tex_size), phi);
        uint64_t flt0, unp0, flt1, unp1;
        nvn_dirty_stats(&flt0, &unp0);
        pool[tex_off - 16] ^= 0x22;
        nvn_dirty_stats(&flt1, &unp1);
        EXPECT("hot edge OOM: neighbor write still faults because page 0 stayed protected", 1, flt1 > flt0);
        // Once allocation succeeds, the saturated skip count promotes on the next clean skip.
        EXPECT("hot edge OOM recovery: next skip promotes", 1, pkg_edges_clean(pk_oom, &t));
        EXPECT("hot edge OOM recovery: edge0 demoted", 1, (pk_oom->hot_edge & 1) != 0 && pk_oom->hot_pos != 0);
        pk_oom = nil;
        [fill removeAllObjects];
    }

    // 8. Hot shared edge demotion: repeated neighbor writes beside edge0 demote page 0 out of write-protection
    //    after PKG_HOT_EDGE_THRESH clean skips, stop further SIGSEGV faults on page 0, and still detect writes inside edge0.
    @autoreleasepool {
        NvPkg *pk3 = [NvPkg new];
        pk3->span = nvn_dirty_span(t.mem, t.L.size);
        pk3->stamp = nvn_dirty_now();
        nvn_dirty_protect(t.mem, t.L.size);
        pkg_edges_take(pk3, &t);
        for (int i = 0; i < 4; i++) {
            pool[tex_off - 16] ^= 0x11;
            EXPECT("hot edge warmup clean", 1, pkg_edges_clean(pk3, &t));
        }
        EXPECT("hot edge0 demoted after threshold skips", 1, (pk3->hot_edge & 1) != 0 && (pk3->hot_edge & 2) == 0);
        uintptr_t plo = 0, phi = 0;
        pkg_prot_span(pk3, &t, &plo, &phi);
        EXPECT("pkg_prot_span skips demoted page 0", (uintptr_t)(pool + pg), plo);
        EXPECT("pkg_prot_span still covers interior + edge1", (uintptr_t)(pool + tex_off + tex_size), phi);
        nvn_dirty_protect((const void *)plo, (size_t)(phi - plo));
        uint64_t flt0, unp0;
        nvn_dirty_stats(&flt0, &unp0);
        pool[tex_off - 16] ^= 0x22;
        uint64_t flt1, unp1;
        nvn_dirty_stats(&flt1, &unp1);
        EXPECT("neighbor write on demoted edge0 causes zero faults", flt0, flt1);
        EXPECT("unchanged demoted edge0 reports clean", 0, pkg_hot_edges_changed(pk3, &t));
        uint64_t rgen0 = nvn_dirty_span_gen(pk3->span);
        pkg_hot_edges_poll();
        EXPECT("pkg_hot_edges_poll keeps span gen stable when edge0 unchanged", rgen0, nvn_dirty_span_gen(pk3->span));
        pool[tex_off + 8] ^= 0x33;
        EXPECT("write inside demoted edge0 is detected", 1, pkg_hot_edges_changed(pk3, &t));
        pkg_hot_edges_poll();
        EXPECT("pkg_hot_edges_poll stamps dirty span when edge0 bytes change", 1, nvn_dirty_span_gen(pk3->span) != rgen0);
        pool[tex_off + 8] ^= 0x33;
        pk3 = nil;
    }

    // 9. >64 simultaneously modified demoted hot edges on separate pages/pools must ALL get their own page and span stamped
    //    (both via heap spill and under OOM fallback), so tex_by_id_ref's nvn_dirty_since_span check never reuses a stale view.
    @autoreleasepool {
        enum { N_HOT = 66 };
        size_t stride = pg * 3;
        size_t pool2_len = stride * N_HOT;
        uint8_t *pool2 = mmap(NULL, pool2_len, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
        EXPECT("pool2 mapped", 1, pool2 != MAP_FAILED);

        tex_t ts[N_HOT];
        const void *spans[N_HOT];
        NSMutableArray *pks = [NSMutableArray arrayWithCapacity:N_HOT];
        for (int i = 0; i < N_HOT; i++) {
            uint8_t *base = pool2 + (size_t)i * stride;
            memset(base, (uint8_t)(i + 1), stride);
            nvn_dirty_add_range(base, stride);
            spans[i] = nvn_dirty_span(base, stride);
            EXPECT("pool2 slice tracked", 1, spans[i] != NULL);
            memset(&ts[i], 0, sizeof ts[i]);
            ts[i].serial = 2000000 + (uint64_t)i;
            ts[i].mem = base + tex_off;
            ts[i].L.size = pg * 2;
            ts[i].d.width = 64; ts[i].d.height = 64; ts[i].d.depth = 1; ts[i].d.levels = 1; ts[i].d.format = 0x87;

            NvPkg *pk = [NvPkg new];
            pk->span = spans[i];
            pk->stamp = nvn_dirty_now();
            nvn_dirty_protect(ts[i].mem, ts[i].L.size);
            pkg_edges_take(pk, &ts[i]);
            for (int w = 0; w < 4; w++) {
                base[tex_off - 16] ^= 0x11;
                EXPECT("hot66 warmup clean", 1, pkg_edges_clean(pk, &ts[i]));
            }
            EXPECT("hot66 edge0 demoted", 1, (pk->hot_edge & 1) != 0 && pk->hot_pos != 0);
            [pks addObject:pk];
        }

        // Modify edge0 texture bytes on all 66 textures on separate pages and pools.
        for (int i = 0; i < N_HOT; i++) ((uint8_t *)ts[i].mem)[8] ^= 0x5A;

        // Poll 1 & 2: heap-spill path stamps all 66 textures every time (including #65 and #66) and frees the spill buffer.
        for (int pass = 0; pass < 2; pass++) {
            uint64_t stamp_before = nvn_dirty_now();
            uint64_t rgens[N_HOT];
            for (int i = 0; i < N_HOT; i++) rgens[i] = nvn_dirty_span_gen(spans[i]);
            g_arm = 1; g_calls = 0; g_fail_on = 0;
            pkg_hot_edges_poll();
            g_arm = 0;
            EXPECT("hot66 spill alloc occurred", 1, g_calls);
            EXPECT("hot66 spill buffer freed", 0, g_live_n);
            int marked = 0, rgen_moved = 0;
            for (int i = 0; i < N_HOT; i++) {
                if (nvn_dirty_since_span(spans[i], ts[i].mem, ts[i].L.size, stamp_before)) marked++;
                if (nvn_dirty_span_gen(spans[i]) != rgens[i]) rgen_moved++;
            }
            EXPECT("hot66 all 66 pages stamped on spill poll", N_HOT, marked);
            EXPECT("hot66 all 66 span gens moved on spill poll", N_HOT, rgen_moved);
        }

        // Poll 3: OOM when spilling >64 falls back to in-lock batch flush and still stamps all 66 pages.
        {
            uint64_t stamp_before = nvn_dirty_now();
            uint64_t rgens[N_HOT];
            for (int i = 0; i < N_HOT; i++) rgens[i] = nvn_dirty_span_gen(spans[i]);
            g_arm = 1; g_calls = 0; g_fail_on = 1;
            pkg_hot_edges_poll();
            g_arm = 0;
            EXPECT("hot66 OOM spill alloc attempted", 1, g_calls);
            EXPECT("hot66 OOM no leaked buffer", 0, g_live_n);
            int marked = 0, rgen_moved = 0;
            for (int i = 0; i < N_HOT; i++) {
                if (nvn_dirty_since_span(spans[i], ts[i].mem, ts[i].L.size, stamp_before)) marked++;
                if (nvn_dirty_span_gen(spans[i]) != rgens[i]) rgen_moved++;
            }
            EXPECT("hot66 all 66 pages stamped on OOM fallback poll", N_HOT, marked);
            EXPECT("hot66 all 66 span gens moved on OOM fallback poll", N_HOT, rgen_moved);
        }

        [pks removeAllObjects];
        for (int i = 0; i < N_HOT; i++) nvn_dirty_remove_range(pool2 + (size_t)i * stride);
        munmap(pool2, pool2_len);
    }

    // 10. Retired NvPkg must leave g_pkg_hot immediately on nvnOwnMarkRetired (before dealloc) and must never
    //     re-enter g_pkg_hot or dirty either a reused sub-range in the same pool or a replacement pool reusing
    //     the exact same memory and dirty-range slot.
    @autoreleasepool {
        size_t pool3_len = pg * 3;
        uint8_t *pool3 = mmap(NULL, pool3_len, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
        EXPECT("sec10 pool3 mapped", 1, pool3 != MAP_FAILED);
        memset(pool3, 0x22, pool3_len);
        nvn_dirty_add_range(pool3, pool3_len);
        const void *span0 = nvn_dirty_span(pool3, pool3_len);
        EXPECT("sec10 span0 tracked", 1, span0 != NULL);

        pool_t p_old; memset(&p_old, 0, sizeof p_old);
        p_old.magic = MAGIC('P', 'O', 'O', 'L'); p_old.mem = pool3; p_old.size = pool3_len;
        tex_t t3; memset(&t3, 0, sizeof t3);
        t3.serial = 3000001; t3.pool = &p_old; t3.mem = pool3 + tex_off; t3.L.size = pg * 2;
        t3.d.width = 64; t3.d.height = 64; t3.d.depth = 1; t3.d.levels = 1; t3.d.format = 0x87;

        NvPkg *pk_ret = [NvPkg new];
        pk_ret->pool = &p_old;
        pk_ret->span = span0;
        pk_ret->stamp = nvn_dirty_now();
        nvn_dirty_protect(t3.mem, t3.L.size);
        pkg_edges_take(pk_ret, &t3);
        for (int w = 0; w < 4; w++) {
            pool3[tex_off - 16] ^= 0x11;
            EXPECT("sec10 warmup clean", 1, pkg_edges_clean(pk_ret, &t3));
        }
        EXPECT("sec10 promoted to hot", 1, (pk_ret->hot_edge & 1) != 0 && pk_ret->hot_pos != 0);

        // Retire while keeping pk_ret strongly retained (as g_deferred does until GPU completion).
        [pk_ret nvnOwnMarkRetired];
        EXPECT("sec10 retired flag set", 1, pk_ret->retired);
        EXPECT("sec10 removed from g_pkg_hot on retire", 0, pk_ret->hot_pos);

        // Overwrite the old texture's edge bytes in the still-live pool (persistent-pool reuse) and poll.
        pool3[tex_off + 8] ^= 0x55;
        uint64_t rgen_same = nvn_dirty_span_gen(span0);
        uint64_t st_same = nvn_dirty_now();
        pkg_hot_edges_poll();
        EXPECT("sec10 retired pkg does not dirty same pool rgen", rgen_same, nvn_dirty_span_gen(span0));
        EXPECT("sec10 retired pkg does not dirty same pool pages", 0, nvn_dirty_since_span(span0, t3.mem, t3.L.size, st_same));

        // Retired pkg must refuse re-registration into g_pkg_hot.
        pool3[tex_off + 8] ^= 0x55;
        pk_ret->hot_edge = 0;
        pk_ret->edge_skips[0] = 4;
        nvn_dirty_protect(t3.mem, t3.L.size);
        pool3[tex_off - 16] ^= 0x11;
        (void)pkg_edges_clean(pk_ret, &t3);
        EXPECT("sec10 retired pkg cannot re-enter g_pkg_hot", 0, pk_ret->hot_pos);

        // Finalize old pool's dirty range and register a replacement pool at the exact same address.
        nvn_dirty_remove_range(pool3);
        memset(pool3, 0x99, pool3_len);
        nvn_dirty_add_range(pool3, pool3_len);
        const void *span1 = nvn_dirty_span(pool3, pool3_len);
        EXPECT("sec10 replacement pool reused exact range_t slot", (uintptr_t)span0, (uintptr_t)span1);
        uint64_t rgen_rep = nvn_dirty_span_gen(span1);
        uint64_t st_rep = nvn_dirty_now();
        pkg_hot_edges_poll();
        EXPECT("sec10 retired pkg does not dirty replacement pool rgen", rgen_rep, nvn_dirty_span_gen(span1));
        EXPECT("sec10 retired pkg does not dirty replacement pool pages", 0, nvn_dirty_since_span(span1, pool3 + tex_off, pg * 2, st_rep));

        pk_ret = nil;
        nvn_dirty_remove_range(pool3);
        munmap(pool3, pool3_len);
    }

    // 11. Pool teardown (mtl_alias_drop_pool and mtl_pkg_hot_drop_mem) must drop pinned/aliased NvPkg entries,
    //     and nvn_dirty_span_valid must reject a recycled range_t slot even without mtl_alias_drop_pool.
    @autoreleasepool {
        size_t pool4_len = pg * 3;
        uint8_t *pool4 = mmap(NULL, pool4_len, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
        EXPECT("sec11 pool4 mapped", 1, pool4 != MAP_FAILED);
        memset(pool4, 0x33, pool4_len);
        nvn_dirty_add_range(pool4, pool4_len);
        const void *span_a = nvn_dirty_span(pool4, pool4_len);
        EXPECT("sec11 span_a tracked", 1, span_a != NULL);

        // 11a: Unretired (e.g. pinned) NvPkg dropped by mtl_alias_drop_pool.
        pool_t p_pin; memset(&p_pin, 0, sizeof p_pin);
        p_pin.magic = MAGIC('P', 'O', 'O', 'L'); p_pin.mem = pool4; p_pin.size = pool4_len;
        tex_t t4; memset(&t4, 0, sizeof t4);
        t4.serial = 3000010; t4.pool = &p_pin; t4.mem = pool4 + tex_off; t4.L.size = pg * 2;
        t4.d.width = 64; t4.d.height = 64; t4.d.depth = 1; t4.d.levels = 1; t4.d.format = 0x87;

        NvPkg *pk_pin = [NvPkg new];
        pk_pin->span = span_a;
        pk_pin->stamp = nvn_dirty_now();
        nvn_dirty_protect(t4.mem, t4.L.size);
        pkg_edges_take(pk_pin, &t4);
        for (int w = 0; w < 4; w++) {
            pool4[tex_off - 16] ^= 0x11;
            EXPECT("sec11a warmup clean", 1, pkg_edges_clean(pk_pin, &t4));
        }
        EXPECT("sec11a promoted and pool recorded", 1, pk_pin->hot_pos != 0 && pk_pin->pool == &p_pin);
        mtl_alias_drop_pool(&p_pin);
        EXPECT("sec11a mtl_alias_drop_pool removed pinned pkg", 0, pk_pin->hot_pos);
        EXPECT("sec11a mtl_alias_drop_pool marked retired", 1, pk_pin->retired);
        pk_pin = nil;

        // 11b: Aliased virtual pool texture dropped by physical pool's mtl_pkg_hot_drop_mem.
        pool_t p_virt; memset(&p_virt, 0, sizeof p_virt);
        p_virt.magic = MAGIC('P', 'O', 'O', 'L'); p_virt.mem = pool4; p_virt.size = pool4_len;
        t4.serial = 3000011; t4.pool = &p_virt;
        NvPkg *pk_virt = [NvPkg new];
        pk_virt->pool = &p_virt;
        pk_virt->span = span_a;
        pk_virt->stamp = nvn_dirty_now();
        nvn_dirty_protect(t4.mem, t4.L.size);
        pkg_edges_take(pk_virt, &t4);
        for (int w = 0; w < 4; w++) {
            pool4[tex_off - 16] ^= 0x11;
            EXPECT("sec11b warmup clean", 1, pkg_edges_clean(pk_virt, &t4));
        }
        EXPECT("sec11b promoted", 1, pk_virt->hot_pos != 0);
        mtl_pkg_hot_drop_mem(pool4, pool4_len);
        EXPECT("sec11b mtl_pkg_hot_drop_mem removed aliased pkg", 0, pk_virt->hot_pos);
        EXPECT("sec11b mtl_pkg_hot_drop_mem marked retired", 1, pk_virt->retired);
        pk_virt = nil;

        // 11c: Even if a stale NvPkg remains in g_pkg_hot without mtl_alias_drop_pool / mtl_pkg_hot_drop_mem,
        //      nvn_dirty_span_valid rejects the recycled range_t slot so polling never dirties the replacement pool.
        t4.serial = 3000012; t4.pool = NULL;
        NvPkg *pk_raw = [NvPkg new];
        pk_raw->span = span_a;
        pk_raw->stamp = nvn_dirty_now();
        nvn_dirty_protect(t4.mem, t4.L.size);
        pkg_edges_take(pk_raw, &t4);
        for (int w = 0; w < 4; w++) {
            pool4[tex_off - 16] ^= 0x11;
            EXPECT("sec11c warmup clean", 1, pkg_edges_clean(pk_raw, &t4));
        }
        EXPECT("sec11c promoted", 1, pk_raw->hot_pos != 0);
        EXPECT("sec11c span valid while original pool live", 1, nvn_dirty_span_valid(pk_raw->span, (const void *)pk_raw->mem, pk_raw->size, pk_raw->stamp));

        nvn_dirty_remove_range(pool4);
        EXPECT("sec11c span invalid after remove", 0, nvn_dirty_span_valid(pk_raw->span, (const void *)pk_raw->mem, pk_raw->size, pk_raw->stamp));
        memset(pool4, 0xCC, pool4_len);
        nvn_dirty_add_range(pool4, pool4_len);
        const void *span_b = nvn_dirty_span(pool4, pool4_len);
        EXPECT("sec11c replacement reused exact range_t slot", (uintptr_t)span_a, (uintptr_t)span_b);
        EXPECT("sec11c span_valid rejects recycled slot", 0, nvn_dirty_span_valid(pk_raw->span, (const void *)pk_raw->mem, pk_raw->size, pk_raw->stamp));

        uint64_t rgen_b = nvn_dirty_span_gen(span_b);
        uint64_t st_b = nvn_dirty_now();
        pkg_hot_edges_poll();
        EXPECT("sec11c replacement pool rgen untouched", rgen_b, nvn_dirty_span_gen(span_b));
        EXPECT("sec11c replacement pool pages untouched", 0, nvn_dirty_since_span(span_b, pool4 + tex_off, pg * 2, st_b));

        pk_raw = nil;
        nvn_dirty_remove_range(pool4);
        munmap(pool4, pool4_len);
    }

    // 12. Concurrent pkg_hot_edges_poll() (submit thread) vs pool teardown + munmap + dealloc (game thread).
    //     Must neither dereference unmapped pool memory nor race on hot_pos / retired.
    @autoreleasepool {
        hot_teardown_ctx ctx;
        memset(&ctx, 0, sizeof ctx);
        pthread_t th;
        EXPECT("sec12 teardown thread started", 0, pthread_create(&th, NULL, hot_teardown_worker, &ctx));
        for (int iter = 0; iter < 200; iter++) {
            @autoreleasepool {
                size_t len = pg * 3;
                uint8_t *m = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
                if (m == MAP_FAILED) { failed++; break; }
                memset(m, (uint8_t)(iter + 1), len);
                nvn_dirty_add_range(m, len);
                const void *sp = nvn_dirty_span(m, len);

                pool_t po; memset(&po, 0, sizeof po);
                po.magic = MAGIC('P', 'O', 'O', 'L'); po.mem = m; po.size = len;
                tex_t tx; memset(&tx, 0, sizeof tx);
                tx.serial = 4000000 + (uint64_t)iter; tx.pool = &po; tx.mem = m + tex_off; tx.L.size = pg * 2;
                tx.d.width = 64; tx.d.height = 64; tx.d.depth = 1; tx.d.levels = 1; tx.d.format = 0x87;

                NvPkg *pka = [NvPkg new];
                NvPkg *pkb = [NvPkg new];
                pka->pool = &po; pka->span = sp; pka->stamp = nvn_dirty_now();
                pkb->pool = &po; pkb->span = sp; pkb->stamp = nvn_dirty_now();
                nvn_dirty_protect(tx.mem, tx.L.size);
                pkg_edges_take(pka, &tx);
                pkg_edges_take(pkb, &tx);
                for (int w = 0; w < 4; w++) {
                    m[tex_off - 16] ^= 0x11;
                    (void)pkg_edges_clean(pka, &tx);
                    m[tex_off - 16] ^= 0x22;
                    (void)pkg_edges_clean(pkb, &tx);
                }

                ctx.mode = iter & 3;
                ctx.mem = m;
                ctx.len = len;
                ctx.po = &po;
                ctx.pka = (void *)CFBridgingRetain(pka);
                ctx.pkb = (void *)CFBridgingRetain(pkb);
                pka = nil;
                pkb = nil;
                atomic_store_explicit(&ctx.state, 1, memory_order_release);
                while (atomic_load_explicit(&ctx.state, memory_order_acquire) == 1) pkg_hot_edges_poll();
            }
        }
        atomic_store_explicit(&ctx.state, 2, memory_order_release);
        pthread_join(th, NULL);
        EXPECT("sec12 concurrent teardown iterations completed", 1, 1);
    }

    nvn_dirty_remove_range(pool);
    munmap(pool, pool_len);
    printf("t_pkg_edges_oom: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
