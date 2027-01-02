// Layer 1: Guest memory pools, zero-copy Metal buffers, one-shot writeback temp buffers, cross-submission GPU write history,
// submit-time buffer/texture/storage snapshots, and per-frame scratch arenas. See nvn_mem.h for the dependency boundary.
#import "nvn_mem.h"
#include "nvn_dirty.h"
#include "nvn_tex.h"
#include "../../host/dm.h"
#include <limits.h>
#include <mach/mach.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>

#define MLOG(...) dm_log("[dm] [nvn-mtl] " __VA_ARGS__)
#define MDIE(...) do { MLOG("FATAL " __VA_ARGS__); abort(); } while (0)

static void *realloc_or_die(void *p, size_t bytes, const char *what) {
    void *grown = realloc(p, bytes);
    if (!grown) MDIE("no memory for %s (%zu bytes)", what, bytes);
    return grown;
}

// ---- Runtime hooks and test seams ----

static nvn_mem_hooks g_mem_hooks;
void nvn_mem_set_runtime_hooks(const nvn_mem_hooks *hooks) {
    if (hooks) g_mem_hooks = *hooks;
    else memset(&g_mem_hooks, 0, sizeof g_mem_hooks);
}
static inline void mem_call_init(void) { if (g_mem_hooks.init) g_mem_hooks.init(); }
static inline int mem_call_wait(uint64_t fence, uint64_t timeout_ns) { return g_mem_hooks.wait ? g_mem_hooks.wait(fence, timeout_ns) : 0; }
static inline void mem_call_as_drop_pool(const void *pool) { if (g_mem_hooks.as_drop_pool) g_mem_hooks.as_drop_pool(pool); }
static inline void mem_call_reg_pool_bump(void) { if (g_mem_hooks.reg_pool_bump) g_mem_hooks.reg_pool_bump(); }
static inline int mem_call_big_can_drain(void) { return g_mem_hooks.big_can_drain ? g_mem_hooks.big_can_drain() : 0; }
static inline void mem_call_big_promote(const void *mem, const char *why) { if (g_mem_hooks.big_promote) g_mem_hooks.big_promote(mem, why); }
static inline void mem_call_vspan_drain(uintptr_t lo, uintptr_t hi) { if (g_mem_hooks.vspan_drain) g_mem_hooks.vspan_drain(lo, hi); }

static _Atomic(nvn_mem_realloc_fn) g_mem_realloc_fn;
void nvn_mem_set_realloc(nvn_mem_realloc_fn fn) { atomic_store_explicit(&g_mem_realloc_fn, fn, memory_order_release); }
static void *mem_realloc(void *p, size_t n) {
    nvn_mem_realloc_fn fn = atomic_load_explicit(&g_mem_realloc_fn, memory_order_acquire);
    return fn ? fn(p, n) : realloc(p, n);
}
_Atomic uint64_t *g_gwi_read_counter;

// ---- Guest memory pools and zero-copy mappings ----

os_unfair_lock g_mu = OS_UNFAIR_LOCK_INIT;
void (*g_pool_gone_between)(void);
pool_ent *g_pools;
int g_npool, g_cap;
int *g_pidx;
uintptr_t *g_pidx_maxhi;
static int g_pidx_cap;
int g_pidx_ok;
static int g_plast = -1, g_nspan;
NSMutableArray *g_keep;
NSHashTable *g_dead_pools;
uint64_t g_pool_adds;
int g_pool_res_n;
__thread int t_tex_upload_lookup;

@interface NvDeadSpan : NSObject { @public uintptr_t lo, hi; uint64_t blen; __weak id<MTLBuffer> buf; uint8_t gpu_drained; } @end
@implementation NvDeadSpan @end
static NSMutableArray<NvDeadSpan *> *g_dead_spans;
_Atomic unsigned g_dead_span_n;

static void vspan_dead_add_locked(uintptr_t lo, uintptr_t hi, id<MTLBuffer> buf) {
    if (!buf) return;
    if (!g_dead_spans) g_dead_spans = [NSMutableArray array];
    NvDeadSpan *s = [NvDeadSpan new];
    s->lo = lo; s->hi = hi; s->blen = buf.length; s->buf = buf; s->gpu_drained = 0;
    [g_dead_spans addObject:s];
    atomic_store_explicit(&g_dead_span_n, (unsigned)g_dead_spans.count, memory_order_release);
}
void vspan_dead_refresh_locked(void) { @autoreleasepool {
    if (!g_dead_spans.count) { atomic_store_explicit(&g_dead_span_n, 0, memory_order_release); return; }
    for (NSUInteger i = g_dead_spans.count; i-- > 0;) {
        if (!g_dead_spans[i]->buf) [g_dead_spans removeObjectAtIndex:i];
    }
    atomic_store_explicit(&g_dead_span_n, (unsigned)g_dead_spans.count, memory_order_release);
} }
int vspan_dead_query_locked(uintptr_t lo, uintptr_t hi, int *overlap_out, uint64_t *bytes_out, int *undrained_out) {
    int count = 0;
    @autoreleasepool {
        vspan_dead_refresh_locked();
        int ov = 0, und = 0; uint64_t bytes = 0;
        for (NvDeadSpan *s in g_dead_spans) {
            if (!s->buf) continue;
            bytes += s->blen;
            if (hi > lo && s->lo < hi && s->hi > lo) ov = 1;
            if (!s->gpu_drained) und = 1;
        }
        if (overlap_out) *overlap_out = ov;
        if (bytes_out) *bytes_out = bytes;
        if (undrained_out) *undrained_out = und;
        count = (int)g_dead_spans.count;
    }
    return count;
}
void vspan_dead_snapshot_locked(NSMutableArray<id<MTLBuffer>> *out) { @autoreleasepool {
    vspan_dead_refresh_locked();
    if (!out || !g_dead_spans.count) return;
    for (NvDeadSpan *s in g_dead_spans) {
        id<MTLBuffer> b = s->buf;
        if (b) [out addObject:b];
    }
} }
void vspan_dead_mark_drained_locked(void) { @autoreleasepool {
    for (NvDeadSpan *s in g_dead_spans) if (s->buf) s->gpu_drained = 1;
} }
static int vspan_dead_has_buf_locked(id<MTLBuffer> buf) {
    int found = 0;
    @autoreleasepool {
        if (buf && g_dead_spans.count) {
            for (NvDeadSpan *s in g_dead_spans) if (s->buf == buf) { found = 1; break; }
        }
    }
    return found;
}

static inline void mem_keep_add_locked(id<MTLBuffer> buf) {
    if (!g_keep) g_keep = [NSMutableArray array];
    [g_keep addObject:buf];
}

_Atomic uint64_t g_pool_gen = 1;
_Atomic uint64_t g_phys_pool_gen = 1;
_Atomic uint64_t g_vbuf_gen = 1;
static __thread pc_tab t_pc_tl;
pc_tab g_pc_rep;
uintptr_t g_pc_rep_tp;
uint64_t g_pool_gen_rep;

void mtl_pc_claim(void) { g_pc_rep_tp = pc_tp(); }   // nvn_queue.inc's nq_worker, once at its start
__attribute__((noinline)) pc_tab *pc_tab_tl(void) { return &t_pc_tl; }   // apart, so the replay thread's path does not compute the thread-local address the compiler would hoist

static void pc_put_ex(int i, uint64_t addr, uintptr_t lo, uintptr_t hi, uintptr_t end, int reach, int whole_ord) {   // caller holds g_mu, pool i is resident and holds addr
    uint64_t gen = atomic_load_explicit(&g_pool_gen, memory_order_relaxed); pc_tab *T = &t_pc;
    if (T->gen != gen) { T->last = (pc_ent){0}; memset(T->r, 0, sizeof T->r); memset(T->e, 0, sizeof T->e); memset(T->w, 0, sizeof T->w); T->gen = gen; }
    uint64_t vgen = ((g_pools[i].flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) || (g_pools[i].reach == REACH_SHORT && reach == REACH_END))
                    ? atomic_load_explicit(&g_vbuf_gen, memory_order_relaxed) : 0;
    pc_ent c = {lo, hi, g_pools[i].base, g_pools[i].buf, g_pools[i].gpu, g_pools[i].blen, vgen, end, reach, g_pools[i].flags, (uint8_t)(whole_ord != 0)};
    T->last = c; T->e[pc_slot(addr)] = c; T->w[pc_slot_w(addr)] = c; T->r[T->next++ % PC_RECENT] = c;
}
static void pc_put(int i, uint64_t addr) {
    int wo = !(g_pools[i].flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) && (g_pools[i].reach == REACH_END || g_pools[i].reach == REACH_WHOLE);
    pc_put_ex(i, addr, g_pools[i].lo, g_pools[i].hi, g_pools[i].end, g_pools[i].reach, wo);
}

// The raw table admits pools noted by address getters (hle_nvn.c pool_mark_addressed) or reached by fixed pointers read before binding (gmem_discover). Other pools stay out, avoiding residency
// for texture-only storage that Metal keeps in textures of its own.
addr_range *g_addr;
size_t g_naddr;
static size_t g_addr_cap;
int g_gmem_active;

static size_t addr_first(uintptr_t lo) { size_t a = 0, b = g_naddr; while (a < b) { size_t m = a + (b - a) / 2; if (g_addr[m].hi <= lo) a = m + 1; else b = m; } return a; }   // the first range that ends after lo
int addr_meets(uintptr_t lo, uintptr_t hi) { size_t i = addr_first(lo); return i < g_naddr && g_addr[i].lo < hi; }
int pool_in_gmem(const pool_ent *p) { return g_gmem_active && !p->gmem_skip && addr_meets(p->lo, p->hi); }
void mtl_pool_addressed(const void *mem, uint64_t size) {
    uintptr_t lo = (uintptr_t)mem, hi = lo + size;
    os_unfair_lock_lock(&g_mu);
    size_t i = addr_first(lo);
    if (i == g_naddr || g_addr[i].lo > lo || g_addr[i].hi < hi) {
        if (i > 0 && g_addr[i - 1].hi == lo) i--;   // touching on the left
        size_t j = i;
        while (j < g_naddr && g_addr[j].lo <= hi) { lo = MIN(lo, g_addr[j].lo); hi = MAX(hi, g_addr[j].hi); j++; }
        if (i == j && g_naddr == g_addr_cap) {
            if (g_addr_cap > SIZE_MAX / sizeof *g_addr / 2) MDIE("addressed range table capacity overflow");
            size_t cap = g_addr_cap ? g_addr_cap * 2 : 256;
            g_addr = realloc_or_die(g_addr, cap * sizeof *g_addr, "the addressed range table"); g_addr_cap = cap;
        }
        size_t tail = g_naddr - j;
        if (tail && j != i + 1) memmove(g_addr + i + 1, g_addr + j, tail * sizeof *g_addr);
        g_addr[i].lo = lo; g_addr[i].hi = hi; g_naddr = i + 1 + tail;
        atomic_fetch_add(&g_pool_gen, 1);   // the table rebuilds before the next draw that uses it
    }
    os_unfair_lock_unlock(&g_mu);
}
void mtl_pool_unaddress(const void *mem, uint64_t size) {
    if (!mem || !size) return;
    uintptr_t lo = (uintptr_t)mem, hi = lo + size;
    if (hi <= lo) return;
    os_unfair_lock_lock(&g_mu);
    size_t i = addr_first(lo);
    int ch = 0;
    while (i < g_naddr && g_addr[i].lo < hi) {
        uintptr_t a = g_addr[i].lo, b = g_addr[i].hi;
        ch = 1;
        if (a < lo && b > hi) {
            if (g_naddr == g_addr_cap) {
                size_t cap = g_addr_cap ? g_addr_cap * 2 : 256;
                g_addr = realloc_or_die(g_addr, cap * sizeof *g_addr, "the addressed range table"); g_addr_cap = cap;
            }
            memmove(g_addr + i + 2, g_addr + i + 1, (g_naddr - i - 1) * sizeof *g_addr);
            g_addr[i].hi = lo;
            g_addr[i + 1].lo = hi; g_addr[i + 1].hi = b;
            g_naddr++;
            break;
        }
        if (a < lo) { g_addr[i].hi = lo; i++; }
        else if (b > hi) { g_addr[i].lo = hi; break; }
        else { memmove(g_addr + i, g_addr + i + 1, (g_naddr - i - 1) * sizeof *g_addr); g_naddr--; }
    }
    if (ch) atomic_fetch_add(&g_pool_gen, 1);
    os_unfair_lock_unlock(&g_mu);
}

// Live virtual-pool / BIG_MIN ranges indexed by 4 MiB cell (matching VSEG_SIZE).
vrange_tab g_vbuf = {.map = {.klen = 8}, .cells = {.klen = 8}};
vrange_tab g_vtex = {.map = {.klen = 8}, .cells = {.klen = 8}};
_Atomic size_t g_vbuf_n;
static _Atomic size_t g_vtex_n;
static _Atomic uint64_t g_vtex_submit_seq;
static _Atomic uint64_t g_sub_vtex_seq;
static _Atomic uint64_t g_vtex_pend_min = UINT64_MAX;
static _Atomic uint64_t g_vtex_max_born;
static os_unfair_lock g_bbuf_lk = OS_UNFAIR_LOCK_INIT;
vrange_tab g_bbuf = {.map = {.klen = 8}, .cells = {.klen = 8}};
_Atomic size_t g_bbuf_n;
addr_range *g_vtouch;
static size_t g_nvtouch, g_vtouch_cap;

static inline uint64_t vtex_vis_seq(void) {
    return atomic_load_explicit(&g_sub_vtex_seq, memory_order_seq_cst);
}
static void vrange_index_add(vrange_tab *t, uint64_t key, uintptr_t lo, uintptr_t hi, uint64_t born, uint8_t flags) {
    uint64_t c0 = (uint64_t)lo >> VRANGE_SHIFT, c1 = (uint64_t)(hi - 1) >> VRANGE_SHIFT;
    if (c1 - c0 + 1 > VRANGE_LARGE_CELLS) {
        if (t->large_n >= t->large_cap) {
            size_t cap = t->large_cap ? t->large_cap * 2 : 16;
            t->large = realloc_or_die(t->large, cap * sizeof *t->large, "the virtual pool large range list");
            t->large_cap = cap;
        }
        t->large[t->large_n++] = (vrange_item){key, lo, hi, born, flags};
        return;
    }
    for (uint64_t c = c0; c <= c1; c++) {
        vrange_cell *cell = nvn_hm_get(&t->cells, &c);
        if (!cell) {
            cell = calloc(1, sizeof *cell);
            if (!cell) MDIE("the virtual pool range cell");
            nvn_hm_put(&t->cells, &c, cell);
        }
        if (cell->n >= cell->cap) {
            uint32_t cap = cell->cap ? cell->cap * 2 : 4;
            cell->e = realloc_or_die(cell->e, (size_t)cap * sizeof *cell->e, "the virtual pool range cell entries");
            cell->cap = cap;
        }
        cell->e[cell->n++] = (vrange_item){key, lo, hi, born, flags};
    }
}
static void vrange_index_del(vrange_tab *t, uint64_t key, uintptr_t lo, uintptr_t hi) {
    uint64_t c0 = (uint64_t)lo >> VRANGE_SHIFT, c1 = (uint64_t)(hi - 1) >> VRANGE_SHIFT;
    if (c1 - c0 + 1 > VRANGE_LARGE_CELLS) {
        for (size_t i = 0; i < t->large_n; i++) {
            if (t->large[i].key == key) { t->large[i] = t->large[--t->large_n]; return; }
        }
        return;
    }
    for (uint64_t c = c0; c <= c1; c++) {
        vrange_cell *cell = nvn_hm_get(&t->cells, &c);
        if (!cell) continue;
        for (uint32_t i = 0; i < cell->n; i++) {
            if (cell->e[i].key == key) { cell->e[i] = cell->e[--cell->n]; break; }
        }
        if (!cell->n) { nvn_hm_del(&t->cells, &c); free(cell->e); free(cell); }
    }
}
static int vrange_put_ex(vrange_tab *t, uint64_t key, const void *pool, uintptr_t lo, uintptr_t hi, uint64_t born, uint8_t flags) {
    if (hi <= lo) return 0;
    void *cur = nvn_hm_get(&t->map, &key);
    if (cur && t->ent) {
        size_t i = (size_t)(uintptr_t)cur - 1;
        if (i < t->n) {
            if (t->ent[i].pool == pool && t->ent[i].lo == lo && t->ent[i].hi == hi &&
                t->ent[i].born == born && t->ent[i].flags == flags) return 0;
            vrange_index_del(t, key, t->ent[i].lo, t->ent[i].hi);
            t->ent[i] = (vrange_ent){key, pool, lo, hi, born, flags};
            vrange_index_add(t, key, lo, hi, born, flags);
            return 1;
        }
    }
    if (!t->ent || t->n >= t->cap) {
        size_t cap = t->cap ? t->cap * 2 : 64;
        while (cap <= t->n) cap *= 2;
        t->ent = realloc_or_die(t->ent, cap * sizeof *t->ent, "the virtual pool range table");
        t->cap = cap;
    }
    size_t i = t->n++;
    t->ent[i] = (vrange_ent){key, pool, lo, hi, born, flags};
    nvn_hm_put(&t->map, &key, (void *)(uintptr_t)(i + 1));
    vrange_index_add(t, key, lo, hi, born, flags);
    return 1;
}
int vrange_put(vrange_tab *t, uint64_t key, const void *pool, uintptr_t lo, uintptr_t hi) {
    return vrange_put_ex(t, key, pool, lo, hi, 0, 0);
}
static int vrange_del_at(vrange_tab *t, size_t i, uintptr_t *out_lo, uintptr_t *out_hi) {
    uintptr_t lo = t->ent[i].lo, hi = t->ent[i].hi;
    if (out_lo) *out_lo = lo;
    if (out_hi) *out_hi = hi;
    uint64_t k = t->ent[i].key;
    vrange_index_del(t, k, lo, hi);
    nvn_hm_del(&t->map, &k);
    size_t last = --t->n;
    if (i < last) {
        t->ent[i] = t->ent[last];
        nvn_hm_put(&t->map, &t->ent[i].key, (void *)(uintptr_t)(i + 1));
    }
    return 1;
}
int vrange_del(vrange_tab *t, uint64_t key, uintptr_t *out_lo, uintptr_t *out_hi) {
    void *cur = nvn_hm_get(&t->map, &key);
    if (!cur) return 0;
    return vrange_del_at(t, (size_t)(uintptr_t)cur - 1, out_lo, out_hi);
}
int vrange_drop_pool(vrange_tab *t, const void *pool) {
    int dropped = 0;
    for (size_t i = 0; i < t->n; ) {
        if (t->ent[i].pool == pool) { vrange_del_at(t, i, NULL, NULL); dropped = 1; }
        else i++;
    }
    return dropped;
}
static int vrange_drop_range_ex(vrange_tab *t, uintptr_t lo, uintptr_t hi, uint8_t skip_flags) {
    if (hi <= lo || !t->n) return 0;
    int dropped = 0;
    uint64_t c0 = (uint64_t)lo >> VRANGE_SHIFT, c1 = (uint64_t)(hi - 1) >> VRANGE_SHIFT;
    if (c1 - c0 + 1 > VRANGE_LARGE_CELLS) {
        for (size_t i = 0; i < t->n; ) {
            if (t->ent[i].lo < hi && t->ent[i].hi > lo && !(t->ent[i].flags & skip_flags)) { vrange_del_at(t, i, NULL, NULL); dropped = 1; }
            else i++;
        }
        return dropped;
    }
    for (uint64_t c = c0; c <= c1; c++) {
        vrange_cell *cell = nvn_hm_get(&t->cells, &c);
        uint32_t j = 0;
        while (cell && j < cell->n) {
            if (cell->e[j].lo < hi && cell->e[j].hi > lo && !(cell->e[j].flags & skip_flags)) {
                uint64_t key = cell->e[j].key;
                vrange_del(t, key, NULL, NULL);
                dropped = 1;
                cell = nvn_hm_get(&t->cells, &c);
            } else j++;
        }
    }
    for (size_t j = 0; j < t->large_n; ) {
        if (t->large[j].lo < hi && t->large[j].hi > lo && !(t->large[j].flags & skip_flags)) {
            uint64_t key = t->large[j].key;
            vrange_del(t, key, NULL, NULL);
            dropped = 1;
        } else j++;
    }
    return dropped;
}
int vrange_drop_range(vrange_tab *t, uintptr_t lo, uintptr_t hi) {
    return vrange_drop_range_ex(t, lo, hi, 0);
}
static int vrange_overlaps_born(vrange_tab *t, uintptr_t lo, uintptr_t hi, uint64_t max_born) {
    if (hi <= lo || !t->n) return 0;
    uint64_t c0 = (uint64_t)lo >> VRANGE_SHIFT, c1 = (uint64_t)(hi - 1) >> VRANGE_SHIFT;
    if (c1 - c0 + 1 > VRANGE_LARGE_CELLS) {
        for (size_t i = 0; i < t->n; i++) if (t->ent[i].born <= max_born && t->ent[i].lo < hi && t->ent[i].hi > lo) return 1;
        return 0;
    }
    for (size_t i = 0; i < t->large_n; i++) if (t->large[i].born <= max_born && t->large[i].lo < hi && t->large[i].hi > lo) return 1;
    for (uint64_t c = c0; c <= c1; c++) {
        const vrange_cell *cell = nvn_hm_get(&t->cells, &c);
        if (!cell) continue;
        for (uint32_t i = 0; i < cell->n; i++) if (cell->e[i].born <= max_born && cell->e[i].lo < hi && cell->e[i].hi > lo) return 1;
    }
    return 0;
}
int vrange_overlaps(vrange_tab *t, uintptr_t lo, uintptr_t hi) {
    return vrange_overlaps_born(t, lo, hi, UINT64_MAX);
}
static int vrange_find_max_ex_born(vrange_tab *t, uintptr_t addr, uint64_t max_born, uintptr_t *out_lo, uintptr_t *out_hi, uintptr_t *out_min_lo) {
    if (!t->n) return 0;
    uintptr_t best_lo = addr, best_hi = 0, min_lo = UINTPTR_MAX;
    uint64_t c = (uint64_t)addr >> VRANGE_SHIFT;
    const vrange_cell *cell = nvn_hm_get(&t->cells, &c);
    if (cell) {
        for (uint32_t i = 0; i < cell->n; i++) {
            if (cell->e[i].born <= max_born && cell->e[i].lo <= addr && cell->e[i].hi > addr) {
                if (cell->e[i].lo < min_lo) min_lo = cell->e[i].lo;
                if (cell->e[i].hi > best_hi || (cell->e[i].hi == best_hi && cell->e[i].lo < best_lo)) {
                    best_hi = cell->e[i].hi; best_lo = cell->e[i].lo;
                }
            }
        }
    }
    for (size_t i = 0; i < t->large_n; i++) {
        if (t->large[i].born <= max_born && t->large[i].lo <= addr && t->large[i].hi > addr) {
            if (t->large[i].lo < min_lo) min_lo = t->large[i].lo;
            if (t->large[i].hi > best_hi || (t->large[i].hi == best_hi && t->large[i].lo < best_lo)) {
                best_hi = t->large[i].hi; best_lo = t->large[i].lo;
            }
        }
    }
    if (best_hi <= addr) return 0;
    if (out_lo) *out_lo = best_lo;
    if (out_hi) *out_hi = best_hi;
    if (out_min_lo) *out_min_lo = min_lo;
    return 1;
}
static int vrange_find_max_ex(vrange_tab *t, uintptr_t addr, uintptr_t *out_lo, uintptr_t *out_hi, uintptr_t *out_min_lo) {
    return vrange_find_max_ex_born(t, addr, UINT64_MAX, out_lo, out_hi, out_min_lo);
}
int vrange_find_max(vrange_tab *t, uintptr_t addr, uintptr_t *out_lo, uintptr_t *out_hi) {
    return vrange_find_max_ex(t, addr, out_lo, out_hi, NULL);
}
static int vrange_covers_born(vrange_tab *t, uintptr_t lo, uintptr_t hi, uint64_t max_born) {
    if (hi <= lo || !t->n) return 0;
    uintptr_t cur = lo;
    while (cur < hi) {
        uintptr_t rhi = 0;
        if (!vrange_find_max_ex_born(t, cur, max_born, NULL, &rhi, NULL) || rhi <= cur) return 0;
        cur = rhi;
    }
    return 1;
}
static size_t vtouch_first(uintptr_t lo) {
    size_t a = 0, b = g_nvtouch;
    while (a < b) { size_t m = a + (b - a) / 2; if (g_vtouch[m].hi <= lo) a = m + 1; else b = m; }
    return a;
}
int vtouch_overlaps(uintptr_t lo, uintptr_t hi) {
    if (hi <= lo || !g_nvtouch) return 0;
    size_t i = vtouch_first(lo);
    return i < g_nvtouch && g_vtouch[i].lo < hi;
}
static int pool_vtex_covers_locked(const pool_ent *p) { return vrange_covers_born(&g_vtex, p->lo, p->hi, vtex_vis_seq()); }
static int pool_vtex_carve_eligible_locked(const pool_ent *p) {
    if (p->reach == REACH_SPAN) return 0;
    if (!(p->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) && (p->reach != REACH_END || big_of((uint64_t)p->lo) >= 0)) return 0;
    return !p->n_other;
}
static int pool_vtex_base_eligible_locked(const pool_ent *p) {
    return pool_vtex_carve_eligible_locked(p) && !vrange_overlaps(&g_vbuf, p->lo, p->hi) && !vtouch_overlaps(p->lo, p->hi);
}
static int pool_vtex_skippable_locked(const pool_ent *p) {
    return pool_vtex_base_eligible_locked(p) && pool_vtex_covers_locked(p);
}
static int addr_range_cmp_lo(const void *a, const void *b) {
    const addr_range *x = a, *y = b;
    if (x->lo != y->lo) return x->lo < y->lo ? -1 : 1;
    return x->hi > y->hi ? -1 : x->hi < y->hi ? 1 : 0;
}
static int addr_range_cmp_len_desc(const void *a, const void *b) {
    const addr_range *x = a, *y = b;
    uintptr_t lx = x->hi - x->lo, ly = y->hi - y->lo;
    if (lx != ly) return lx > ly ? -1 : 1;
    return x->lo < y->lo ? -1 : x->lo > y->lo ? 1 : 0;
}
// Compute the uncovered complement sub-ranges of [lo, hi) after punching out inward-page-aligned contiguous
// g_vtex intervals of at least min_hole bytes. Every byte NOT strictly inside a live block-linear texture
// (including any partially-occupied host VM page boundary) remains covered by an output sub-range.
static int vrange_uncovered_locked(vrange_tab *t, uintptr_t lo, uintptr_t hi, uintptr_t pg, uintptr_t min_hole,
                                   uint64_t max_born, addr_range *out, int max_out, uintptr_t *saved_out) {
    if (saved_out) *saved_out = 0;
    if (hi <= lo || !t->n || max_out <= 0) return 0;
    addr_range stack_buf[64];
    addr_range *tmp = stack_buf;
    size_t nt = 0, cap = 64;
    int skip_buf = (t == &g_vtex) && (g_vbuf.n > 0 || g_nvtouch > 0);
    #define PUSH_RNG(a_, b_) do { \
        uintptr_t cl_ = MAX((a_), lo), ch_ = MIN((b_), hi); \
        if (ch_ > cl_ && (!skip_buf || (!vrange_overlaps(&g_vbuf, (a_), (b_)) && !vtouch_overlaps((a_), (b_))))) { \
            if (nt == cap) { \
                size_t nc_ = cap * 2; \
                addr_range *nb_ = (tmp == stack_buf) ? malloc(nc_ * sizeof *nb_) : realloc(tmp, nc_ * sizeof *nb_); \
                if (!nb_) { if (tmp != stack_buf) free(tmp); return 0; } \
                if (tmp == stack_buf) memcpy(nb_, stack_buf, nt * sizeof *nb_); \
                tmp = nb_; cap = nc_; \
            } \
            tmp[nt++] = (addr_range){cl_, ch_}; \
        } \
    } while (0)
    uint64_t c0 = (uint64_t)lo >> VRANGE_SHIFT, c1 = (uint64_t)(hi - 1) >> VRANGE_SHIFT;
    if (c1 - c0 + 1 > VRANGE_LARGE_CELLS) {
        for (size_t i = 0; i < t->n; i++) if (t->ent[i].born <= max_born && t->ent[i].lo < hi && t->ent[i].hi > lo) PUSH_RNG(t->ent[i].lo, t->ent[i].hi);
    } else {
        for (size_t i = 0; i < t->large_n; i++) if (t->large[i].born <= max_born && t->large[i].lo < hi && t->large[i].hi > lo) PUSH_RNG(t->large[i].lo, t->large[i].hi);
        for (uint64_t c = c0; c <= c1; c++) {
            const vrange_cell *cell = nvn_hm_get(&t->cells, &c);
            if (!cell) continue;
            for (uint32_t i = 0; i < cell->n; i++) if (cell->e[i].born <= max_born && cell->e[i].lo < hi && cell->e[i].hi > lo) PUSH_RNG(cell->e[i].lo, cell->e[i].hi);
        }
    }
    #undef PUSH_RNG
    if (!nt) return 0;
    if (nt <= 32) {
        for (size_t i = 1; i < nt; i++) {
            addr_range k = tmp[i];
            size_t j = i;
            while (j > 0 && (tmp[j - 1].lo > k.lo || (tmp[j - 1].lo == k.lo && tmp[j - 1].hi < k.hi))) { tmp[j] = tmp[j - 1]; j--; }
            tmp[j] = k;
        }
    } else {
        qsort(tmp, nt, sizeof *tmp, addr_range_cmp_lo);
    }
    size_t nm = 0;
    for (size_t i = 0; i < nt; i++) {
        if (nm && tmp[i].lo <= tmp[nm - 1].hi) {
            if (tmp[i].hi > tmp[nm - 1].hi) tmp[nm - 1].hi = tmp[i].hi;
        } else {
            tmp[nm++] = tmp[i];
        }
    }
    size_t nh = 0;
    for (size_t i = 0; i < nm; i++) {
        uintptr_t hlo = (tmp[i].lo + pg - 1) & ~(pg - 1);
        uintptr_t hhi = tmp[i].hi & ~(pg - 1);
        if (hhi > hlo && (hhi - hlo) >= min_hole) tmp[nh++] = (addr_range){hlo, hhi};
    }
    if (!nh) { if (tmp != stack_buf) free(tmp); return 0; }
    if (nh > (size_t)(max_out - 1)) {
        qsort(tmp, nh, sizeof *tmp, addr_range_cmp_len_desc);
        nh = (size_t)(max_out - 1);
        qsort(tmp, nh, sizeof *tmp, addr_range_cmp_lo);
    }
    uintptr_t cur = lo, saved = 0;
    int nu = 0;
    for (size_t k = 0; k < nh; k++) {
        saved += tmp[k].hi - tmp[k].lo;
        if (tmp[k].lo > cur && nu < max_out) out[nu++] = (addr_range){cur, tmp[k].lo};
        cur = tmp[k].hi;
    }
    if (cur < hi && nu < max_out) out[nu++] = (addr_range){cur, hi};
    if (tmp != stack_buf) free(tmp);
    if (saved_out) *saved_out = saved;
    return nu;
}
uint64_t vtex_overlap_bytes_locked(uintptr_t lo, uintptr_t hi) {
    if (hi <= lo || !g_vtex.n) return 0;
    addr_range stack_buf[64];
    addr_range *tmp = stack_buf;
    size_t nt = 0, cap = 64;
    #define PUSH_OV(a_, b_) do { \
        uintptr_t cl_ = MAX((a_), lo), ch_ = MIN((b_), hi); \
        if (ch_ > cl_) { \
            if (nt == cap) { \
                size_t nc_ = cap * 2; \
                addr_range *nb_ = (tmp == stack_buf) ? malloc(nc_ * sizeof *nb_) : realloc(tmp, nc_ * sizeof *nb_); \
                if (!nb_) { if (tmp != stack_buf) free(tmp); return 0; } \
                if (tmp == stack_buf) memcpy(nb_, stack_buf, nt * sizeof *nb_); \
                tmp = nb_; cap = nc_; \
            } \
            tmp[nt++] = (addr_range){cl_, ch_}; \
        } \
    } while (0)
    uint64_t c0 = (uint64_t)lo >> VRANGE_SHIFT, c1 = (uint64_t)(hi - 1) >> VRANGE_SHIFT;
    if (c1 - c0 + 1 > VRANGE_LARGE_CELLS) {
        for (size_t i = 0; i < g_vtex.n; i++) if (g_vtex.ent[i].lo < hi && g_vtex.ent[i].hi > lo) PUSH_OV(g_vtex.ent[i].lo, g_vtex.ent[i].hi);
    } else {
        for (size_t i = 0; i < g_vtex.large_n; i++) if (g_vtex.large[i].lo < hi && g_vtex.large[i].hi > lo) PUSH_OV(g_vtex.large[i].lo, g_vtex.large[i].hi);
        for (uint64_t c = c0; c <= c1; c++) {
            const vrange_cell *cell = nvn_hm_get(&g_vtex.cells, &c);
            if (!cell) continue;
            for (uint32_t i = 0; i < cell->n; i++) if (cell->e[i].lo < hi && cell->e[i].hi > lo) PUSH_OV(cell->e[i].lo, cell->e[i].hi);
        }
    }
    #undef PUSH_OV
    if (!nt) return 0;
    qsort(tmp, nt, sizeof *tmp, addr_range_cmp_lo);
    uint64_t total = 0;
    uintptr_t cur_lo = tmp[0].lo, cur_hi = tmp[0].hi;
    for (size_t i = 1; i < nt; i++) {
        if (tmp[i].lo <= cur_hi) { if (tmp[i].hi > cur_hi) cur_hi = tmp[i].hi; }
        else { total += cur_hi - cur_lo; cur_lo = tmp[i].lo; cur_hi = tmp[i].hi; }
    }
    total += cur_hi - cur_lo;
    if (tmp != stack_buf) free(tmp);
    return total;
}
static int pool_vtex_will_carve_locked(const pool_ent *p) {
    if (!pool_vtex_carve_eligible_locked(p)) return 0;
    uint64_t vis = vtex_vis_seq();
    if (!vrange_overlaps_born(&g_vtex, p->lo, p->hi, vis)) return 0;
    uintptr_t pg = (uintptr_t)getpagesize(), saved = 0;
    addr_range uncov[GMEM_MAX_SUBS];
    int nu = vrange_uncovered_locked(&g_vtex, p->lo, p->hi, pg, GMEM_VTEX_HOLE_MIN, vis, uncov, GMEM_MAX_SUBS, &saved);
    return nu > 0 && saved >= GMEM_VTEX_HOLE_MIN;
}
uint64_t pool_gsubs_bytes_locked(const pool_ent *p) {
    uint64_t total = 0;
    for (int j = 0; j < p->ngsubs; j++) total += p->gsubs[j].blen;
    return total;
}
void pool_drop_gsubs_locked(pool_ent *p, NSMutableArray<id<MTLBuffer>> *gone) {
    if (!p->gsubs) { p->ngsubs = 0; p->gsubs_dirty = 0; return; }
    for (int j = 0; j < p->ngsubs; j++) {
        id<MTLBuffer> b = p->gsubs[j].buf;
        if (!b) continue;
        [g_keep removeObject:b];
        if (gone) [gone addObject:b];
        g_pool_res_n--;
        if (!g_dead_pools) g_dead_pools = [NSHashTable weakObjectsHashTable];
        [g_dead_pools addObject:b];
    }
    free(p->gsubs);
    p->gsubs = NULL;
    p->ngsubs = 0;
    p->gsubs_dirty = 0;
}
// Returns 1 if [qlo, qhi) overlaps a punched-out hole of p's carved sub-ranges that g_vtex no longer covers.
static int pool_gsubs_hole_exposed_locked(const pool_ent *p, uintptr_t qlo, uintptr_t qhi) {
    if (!p->ngsubs) return 0;
    uintptr_t cur = MAX(qlo, p->lo), lim = MIN(qhi, p->hi);
    if (cur >= lim) return 0;
    uint64_t vis = vtex_vis_seq();
    for (int j = 0; j < p->ngsubs && cur < lim; j++) {
        uintptr_t slo = p->gsubs[j].lo, shi = p->gsubs[j].hi;
        if (shi <= cur) continue;
        if (slo > cur) {
            uintptr_t hhi = MIN(slo, lim);
            if (!vrange_covers_born(&g_vtex, cur, hhi, vis)) return 1;
        }
        cur = MAX(cur, shi);
    }
    if (cur < lim && !vrange_covers_born(&g_vtex, cur, lim, vis)) return 1;
    return 0;
}
int pool_gmem_whole_locked(const pool_ent *p) {
    if (!pool_in_gmem(p)) return 0;
    if (p->ngsubs > 0) return 0;
    if (pool_gmem_skippable_locked(p)) return 0;
    if (!p->res && pool_vtex_will_carve_locked(p)) return 0;
    return 1;
}
static int pool_shcode_skippable_locked(const pool_ent *p) {
    if (!p->shcode || p->reach != REACH_END || (p->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL)) return 0;
    if (big_of((uint64_t)p->lo) >= 0) return 0;
    return !p->n_other && !vrange_overlaps(&g_vbuf, p->lo, p->hi) && !vtouch_overlaps(p->lo, p->hi);
}
int pool_gmem_skippable_locked(const pool_ent *p) {
    return pool_vtex_skippable_locked(p) || pool_shcode_skippable_locked(p);
}
static int vtouch_add_locked(uintptr_t lo, uintptr_t hi) {
    if (hi <= lo) return 0;
    size_t i = vtouch_first(lo);
    if (i < g_nvtouch && g_vtouch[i].lo <= lo && g_vtouch[i].hi >= hi) return 0;
    if (i > 0 && g_vtouch[i - 1].hi == lo) i--;
    size_t j = i;
    while (j < g_nvtouch && g_vtouch[j].lo <= hi) { lo = MIN(lo, g_vtouch[j].lo); hi = MAX(hi, g_vtouch[j].hi); j++; }
    if (i == j && g_nvtouch == g_vtouch_cap) {
        size_t cap = g_vtouch_cap ? g_vtouch_cap * 2 : 64;
        g_vtouch = realloc_or_die(g_vtouch, cap * sizeof *g_vtouch, "the virtual buffer-touch table");
        g_vtouch_cap = cap;
    }
    size_t tail = g_nvtouch - j;
    if (tail && j != i + 1) memmove(g_vtouch + i + 1, g_vtouch + j, tail * sizeof *g_vtouch);
    g_vtouch[i].lo = lo; g_vtouch[i].hi = hi; g_nvtouch = i + 1 + tail;
    return 1;
}
static void vtouch_drop_range_locked(uintptr_t lo, uintptr_t hi) {
    if (hi <= lo || !g_nvtouch) return;
    size_t i = vtouch_first(lo);
    while (i < g_nvtouch && g_vtouch[i].lo < hi) {
        uintptr_t a = g_vtouch[i].lo, b = g_vtouch[i].hi;
        if (a < lo && b > hi) {
            if (g_nvtouch == g_vtouch_cap) {
                size_t cap = g_vtouch_cap ? g_vtouch_cap * 2 : 64;
                g_vtouch = realloc_or_die(g_vtouch, cap * sizeof *g_vtouch, "the virtual buffer-touch table");
                g_vtouch_cap = cap;
            }
            memmove(g_vtouch + i + 2, g_vtouch + i + 1, (g_nvtouch - i - 1) * sizeof *g_vtouch);
            g_vtouch[i].hi = lo;
            g_vtouch[i + 1].lo = hi; g_vtouch[i + 1].hi = b;
            g_nvtouch++;
            break;
        }
        if (a < lo) { g_vtouch[i].hi = lo; i++; }
        else if (b > hi) { g_vtouch[i].lo = hi; break; }
        else { memmove(g_vtouch + i, g_vtouch + i + 1, (g_nvtouch - i - 1) * sizeof *g_vtouch); g_nvtouch--; }
    }
}

// Address -> pool index sorted by start address (wider entry first at the same start). Caller holds g_mu.
static int pidx_cmp(const void *a, const void *b) {
    const pool_ent *pa = &g_pools[*(const int *)a], *pb = &g_pools[*(const int *)b];
    if (pa->lo != pb->lo) return pa->lo < pb->lo ? -1 : 1;
    return pa->hi > pb->hi ? -1 : pa->hi < pb->hi ? 1 : 0;
}
void pidx_sort(void) {
    if (g_pidx_ok) return;
    if (g_pidx_cap < g_npool) {
        g_pidx_cap = g_npool * 2;
        g_pidx = realloc_or_die(g_pidx, (size_t)g_pidx_cap * sizeof *g_pidx, "the memory pool index");
        g_pidx_maxhi = realloc_or_die(g_pidx_maxhi, (size_t)g_pidx_cap * sizeof *g_pidx_maxhi, "the memory pool index max hi");
    }
    for (int i = 0; i < g_npool; i++) g_pidx[i] = i;
    if (g_npool > 1) qsort(g_pidx, (size_t)g_npool, sizeof *g_pidx, pidx_cmp);
    uintptr_t mx = 0;
    for (int i = 0; i < g_npool; i++) {
        uintptr_t h = g_pools[g_pidx[i]].hi;
        if (h > mx) mx = h;
        g_pidx_maxhi[i] = mx;
    }
    g_pidx_ok = 1;
}
static int pidx_lower_bound(const pool_ent *target, int n) {
    int l = 0, r = n;
    while (l < r) {
        int m = l + (r - l) / 2;
        if (pidx_less_ent(&g_pools[g_pidx[m]], target)) l = m + 1;
        else r = m;
    }
    return l;
}
static void pidx_insert_locked(int idx) {
    if (!g_pidx_ok) return;
    if (g_pidx_cap < g_npool) {
        g_pidx_cap = g_npool * 2;
        g_pidx = realloc_or_die(g_pidx, (size_t)g_pidx_cap * sizeof *g_pidx, "the memory pool index");
        g_pidx_maxhi = realloc_or_die(g_pidx_maxhi, (size_t)g_pidx_cap * sizeof *g_pidx_maxhi, "the memory pool index max hi");
    }
    int n = g_npool - 1;
    int pos = pidx_lower_bound(&g_pools[idx], n);
    if (pos < n) {
        memmove(g_pidx + pos + 1, g_pidx + pos, (size_t)(n - pos) * sizeof *g_pidx);
        memmove(g_pidx_maxhi + pos + 1, g_pidx_maxhi + pos, (size_t)(n - pos) * sizeof *g_pidx_maxhi);
    }
    g_pidx[pos] = idx;
    uintptr_t mx = pos > 0 ? g_pidx_maxhi[pos - 1] : 0;
    for (int k = pos; k < g_npool; k++) {
        uintptr_t h = g_pools[g_pidx[k]].hi;
        if (h > mx) mx = h;
        if (k > pos && g_pidx_maxhi[k] == mx) break;
        g_pidx_maxhi[k] = mx;
    }
}
static void pidx_before_swap_remove_locked(int rm, int last) {
    if (!g_pidx_ok) return;
    int pos_rm = -1, pos_last = -1;
    int lb = pidx_lower_bound(&g_pools[rm], g_npool);
    for (int k = lb; k < g_npool && g_pools[g_pidx[k]].lo == g_pools[rm].lo; k++) {
        if (g_pidx[k] == rm) { pos_rm = k; break; }
    }
    if (pos_rm < 0) { g_pidx_ok = 0; return; }
    if (rm != last) {
        int lb2 = pidx_lower_bound(&g_pools[last], g_npool);
        for (int k = lb2; k < g_npool && g_pools[g_pidx[k]].lo == g_pools[last].lo; k++) {
            if (g_pidx[k] == last) { pos_last = k; break; }
        }
        if (pos_last < 0) { g_pidx_ok = 0; return; }
        g_pidx[pos_last] = rm;
    }
    int n_after = g_npool - 1;
    if (pos_rm < n_after) {
        memmove(g_pidx + pos_rm, g_pidx + pos_rm + 1, (size_t)(n_after - pos_rm) * sizeof *g_pidx);
        memmove(g_pidx_maxhi + pos_rm, g_pidx_maxhi + pos_rm + 1, (size_t)(n_after - pos_rm) * sizeof *g_pidx_maxhi);
    }
    uintptr_t mx = pos_rm > 0 ? g_pidx_maxhi[pos_rm - 1] : 0;
    for (int k = pos_rm; k < n_after; k++) {
        int pid = g_pidx[k] == rm ? last : g_pidx[k];
        uintptr_t h = g_pools[pid].hi;
        if (h > mx) mx = h;
        if (g_pidx_maxhi[k] == mx) break;
        g_pidx_maxhi[k] = mx;
    }
}
static int pidx_first_base_overlap(uintptr_t lo) {
    int a = 0, b = g_npool - 1, hit = -1;
    while (a <= b) { int m = (a + b) / 2; if (g_pools[g_pidx[m]].lo <= lo) { hit = m; a = m + 1; } else b = m - 1; }
    for (int k = hit; k >= 0; k--) {
        const pool_ent *p = &g_pools[g_pidx[k]];
        if (p->reach == REACH_SPAN) continue;
        if (p->hi > lo) return k;
        return k + 1;
    }
    return 0;
}
static int vseg_clear_skip_locked(uintptr_t lo, uintptr_t hi, int only_if_no_vtex) {   // caller holds g_mu
    if (!g_npool || hi <= lo) return 0;
    pidx_sort();
    int woke = 0;
    for (int k = pidx_first_base_overlap(lo); k < g_npool; k++) {
        pool_ent *p = &g_pools[g_pidx[k]];
        if (p->lo >= hi) break;
        if (p->reach == REACH_SPAN || p->hi <= lo) continue;
        if (p->gmem_skip) {
            if (!only_if_no_vtex || !pool_gmem_skippable_locked(p)) {
                p->gmem_skip = 0;
                woke = 1;
            }
        } else if (p->ngsubs && !p->gsubs_dirty) {
            if (!only_if_no_vtex || pool_gsubs_hole_exposed_locked(p, lo, hi)) {
                p->gsubs_dirty = 1;
                woke = 1;
            }
        }
    }
    return woke;
}

void mtl_vbuf_add(const void *buf_obj, const void *pool, const void *mem, uint64_t size) {
    if (!buf_obj || !mem || !size) return;
    uintptr_t lo = (uintptr_t)mem, hi = lo + size;
    if (hi <= lo) return;
    os_unfair_lock_lock(&g_mu);
    if (vrange_put(&g_vbuf, (uint64_t)(uintptr_t)buf_obj, pool, lo, hi)) {
        atomic_store_explicit(&g_vbuf_n, g_vbuf.n, memory_order_relaxed);
        atomic_fetch_add(&g_vbuf_gen, 1);
        if (vseg_clear_skip_locked(lo, hi, 0)) atomic_fetch_add(&g_pool_gen, 1);
    }
    os_unfair_lock_unlock(&g_mu);
}
void mtl_vbuf_del(const void *buf_obj) {
    if (!buf_obj || !atomic_load_explicit(&g_vbuf_n, memory_order_relaxed)) return;
    os_unfair_lock_lock(&g_mu);
    if (vrange_del(&g_vbuf, (uint64_t)(uintptr_t)buf_obj, NULL, NULL)) {
        atomic_store_explicit(&g_vbuf_n, g_vbuf.n, memory_order_relaxed);
        atomic_fetch_add(&g_vbuf_gen, 1);
    }
    os_unfair_lock_unlock(&g_mu);
}
void mtl_vbuf_drop_pool(const void *pool) {
    if (!pool || !atomic_load_explicit(&g_vbuf_n, memory_order_relaxed)) return;
    os_unfair_lock_lock(&g_mu);
    if (vrange_drop_pool(&g_vbuf, pool)) {
        atomic_store_explicit(&g_vbuf_n, g_vbuf.n, memory_order_relaxed);
        atomic_fetch_add(&g_vbuf_gen, 1);
    }
    os_unfair_lock_unlock(&g_mu);
}
void mtl_vbuf_drop_range(const void *mem, uint64_t size) {
    if (!mem || !size) return;
    uintptr_t lo = (uintptr_t)mem, hi = lo + size;
    if (hi <= lo) return;
    os_unfair_lock_lock(&g_mu);
    int ch = vrange_drop_range(&g_vbuf, lo, hi);
    atomic_store_explicit(&g_vbuf_n, g_vbuf.n, memory_order_relaxed);
    vtouch_drop_range_locked(lo, hi);
    if (ch) atomic_fetch_add(&g_vbuf_gen, 1);
    os_unfair_lock_unlock(&g_mu);
}
void mtl_bbuf_add(const void *buf_obj, const void *pool, const void *mem, uint64_t size) {
    if (!buf_obj || !mem || !size) return;
    uintptr_t lo = (uintptr_t)mem, hi = lo + size;
    if (hi <= lo) return;
    os_unfair_lock_lock(&g_bbuf_lk);
    if (vrange_put(&g_bbuf, (uint64_t)(uintptr_t)buf_obj, pool, lo, hi)) {
        atomic_store_explicit(&g_bbuf_n, g_bbuf.n, memory_order_relaxed);
        atomic_fetch_add(&g_vbuf_gen, 1);
    }
    os_unfair_lock_unlock(&g_bbuf_lk);
}
void mtl_bbuf_del(const void *buf_obj) {
    if (!buf_obj || !atomic_load_explicit(&g_bbuf_n, memory_order_relaxed)) return;
    os_unfair_lock_lock(&g_bbuf_lk);
    if (vrange_del(&g_bbuf, (uint64_t)(uintptr_t)buf_obj, NULL, NULL)) {
        atomic_store_explicit(&g_bbuf_n, g_bbuf.n, memory_order_relaxed);
        atomic_fetch_add(&g_vbuf_gen, 1);
    }
    os_unfair_lock_unlock(&g_bbuf_lk);
}
void mtl_bbuf_drop_pool(const void *pool) {
    if (!pool || !atomic_load_explicit(&g_bbuf_n, memory_order_relaxed)) return;
    os_unfair_lock_lock(&g_bbuf_lk);
    if (vrange_drop_pool(&g_bbuf, pool)) {
        atomic_store_explicit(&g_bbuf_n, g_bbuf.n, memory_order_relaxed);
        atomic_fetch_add(&g_vbuf_gen, 1);
    }
    os_unfair_lock_unlock(&g_bbuf_lk);
}
static void bbuf_drop_range(uintptr_t lo, uintptr_t hi) {
    if (hi <= lo || !atomic_load_explicit(&g_bbuf_n, memory_order_relaxed)) return;
    os_unfair_lock_lock(&g_bbuf_lk);
    if (vrange_drop_range(&g_bbuf, lo, hi)) {
        atomic_store_explicit(&g_bbuf_n, g_bbuf.n, memory_order_relaxed);
        atomic_fetch_add(&g_vbuf_gen, 1);
    }
    os_unfair_lock_unlock(&g_bbuf_lk);
}
int big_bbuf_bound(uint64_t addr, uintptr_t pool_lo, uintptr_t pool_hi, uintptr_t *out_lo, uintptr_t *out_hi) {
    if (!atomic_load_explicit(&g_bbuf_n, memory_order_relaxed)) return 0;
    uintptr_t blo = 0, bhi = 0;
    os_unfair_lock_lock(&g_bbuf_lk);
    int found = vrange_find_max(&g_bbuf, (uintptr_t)addr, &blo, &bhi);
    os_unfair_lock_unlock(&g_bbuf_lk);
    if (!found) return 0;
    if (blo < pool_lo) blo = pool_lo;
    if (bhi > pool_hi) bhi = pool_hi;
    if (bhi <= (uintptr_t)addr) return 0;
    if (blo <= pool_lo && bhi >= pool_hi) return 0;   // whole-pool NVNbuffer does not narrow below the full pool
    if (out_lo) *out_lo = blo;
    if (out_hi) *out_hi = bhi;
    return 1;
}
void mtl_vtex_drop_pool(const void *pool) {
    if (!pool || !atomic_load_explicit(&g_vtex_n, memory_order_relaxed)) return;
    os_unfair_lock_lock(&g_mu);
    if (vrange_drop_pool(&g_vtex, pool)) {
        atomic_store_explicit(&g_vtex_n, g_vtex.n, memory_order_relaxed);
        int woke = 0;
        for (int i = 0; i < g_npool; i++) {
            pool_ent *p = &g_pools[i];
            if (p->gmem_skip && !pool_gmem_skippable_locked(p)) { p->gmem_skip = 0; woke = 1; }
            else if (p->ngsubs && !p->gsubs_dirty && pool_gsubs_hole_exposed_locked(p, p->lo, p->hi)) { p->gsubs_dirty = 1; woke = 1; }
        }
        if (woke) atomic_fetch_add(&g_pool_gen, 1);
    }
    os_unfair_lock_unlock(&g_mu);
}
void mtl_vtex_drop_range(const void *mem, uint64_t size) {
    if (!mem || !size || !atomic_load_explicit(&g_vtex_n, memory_order_relaxed)) return;
    uintptr_t lo = (uintptr_t)mem, hi = lo + size;
    if (hi <= lo) return;
    os_unfair_lock_lock(&g_mu);
    // Drop non-sparse textures whose virtual backing was unmapped or overwritten (mirrors own_pool_unmap_range_locked),
    // so remapped virtual ranges reused as raw buffers are never carved out by stale g_vtex entries.
    if (vrange_drop_range_ex(&g_vtex, lo, hi, VRANGE_F_SPARSE)) {
        atomic_store_explicit(&g_vtex_n, g_vtex.n, memory_order_relaxed);
        if (vseg_clear_skip_locked(lo, hi, 1)) atomic_fetch_add(&g_pool_gen, 1);
    }
    os_unfair_lock_unlock(&g_mu);
}
static void vtex_reclaim_range_locked(uintptr_t lo, uintptr_t hi, uint64_t vis, NSMutableArray<id<MTLBuffer>> **gone_p, int *reclaimed_p) {
    if (!g_npool || hi <= lo) return;
    pidx_sort();
    uintptr_t pg = (uintptr_t)getpagesize();
    for (int k = pidx_first_base_overlap(lo); k < g_npool; k++) {
        pool_ent *p = &g_pools[g_pidx[k]];
        if (p->lo >= hi) break;
        if (p->hi <= lo) continue;
        if ((!p->res && !p->ngsubs) || p->n_other || p->n_tex_reads) continue;
        if (pool_vtex_skippable_locked(p)) {
            if (p->ngsubs) {
                if (!*gone_p) *gone_p = [NSMutableArray array];
                pool_drop_gsubs_locked(p, *gone_p);
            }
            if (p->res) {
                id<MTLBuffer> b = p->buf;
                p->buf = nil; p->gpu = 0; p->blen = 0; p->res = 0; g_pool_res_n--;
                if (b) {
                    [g_keep removeObject:b];
                    if (!*gone_p) *gone_p = [NSMutableArray array];
                    [*gone_p addObject:b];
                    if (!g_dead_pools) g_dead_pools = [NSHashTable weakObjectsHashTable];
                    [g_dead_pools addObject:b];
                }
            }
            p->gmem_skip = 1;
            *reclaimed_p = 1;
        } else if (!p->gsubs_dirty && pool_vtex_carve_eligible_locked(p)) {
            uint64_t wired_now = p->ngsubs ? pool_gsubs_bytes_locked(p) : p->blen;
            uintptr_t saved = 0;
            addr_range uncov[GMEM_MAX_SUBS];
            int nu = vrange_uncovered_locked(&g_vtex, p->lo, p->hi, pg, GMEM_VTEX_HOLE_MIN, vis, uncov, GMEM_MAX_SUBS, &saved);
            if (nu > 0 && saved >= GMEM_VTEX_HOLE_MIN) {
                uint64_t wired_new = 0;
                for (int j = 0; j < nu; j++) {
                    uintptr_t a = uncov[j].lo & ~(pg - 1), b = (uncov[j].hi + pg - 1) & ~(pg - 1);
                    wired_new += (uint64_t)(b - a);
                }
                if (wired_now > wired_new && (wired_now - wired_new) >= GMEM_VTEX_RECARVE_MIN) {
                    p->gsubs_dirty = 1;
                    *reclaimed_p = 1;
                }
            }
        }
    }
}
uint64_t mtl_vtex_publish_seq(void) {
    return atomic_fetch_add_explicit(&g_vtex_submit_seq, 1, memory_order_acq_rel);
}
void mtl_sub_set_vtex_seq(uint64_t seq) {
    uint64_t prev = atomic_exchange_explicit(&g_sub_vtex_seq, seq, memory_order_seq_cst);
    int need_wake = seq < prev && seq < atomic_load_explicit(&g_vtex_max_born, memory_order_seq_cst);
    int need_reclaim = seq >= atomic_load_explicit(&g_vtex_pend_min, memory_order_acquire);
    if (!need_wake && !need_reclaim) return;
    @autoreleasepool {
    NSMutableArray<id<MTLBuffer>> *gone = nil;
    os_unfair_lock_lock(&g_mu);
    int changed = 0;
    if (need_wake) {
        // Replaying an earlier-submitted queue: wake only pools overlapping newer textures
        // and re-arm deferred reclaim for those newer entries when the sequence advances again.
        uint64_t next_min = atomic_load_explicit(&g_vtex_pend_min, memory_order_relaxed);
        for (size_t i = 0; i < g_vtex.n; i++) {
            if (g_vtex.ent[i].born > seq) {
                if (g_vtex.ent[i].flags & VRANGE_F_RECLAIMED) {
                    g_vtex.ent[i].flags &= (uint8_t)~VRANGE_F_RECLAIMED;
                    if (g_vtex.ent[i].born < next_min) next_min = g_vtex.ent[i].born;
                }
                if (vseg_clear_skip_locked(g_vtex.ent[i].lo, g_vtex.ent[i].hi, 1)) changed = 1;
            }
        }
        atomic_store_explicit(&g_vtex_pend_min, next_min, memory_order_release);
    }
    if (seq >= atomic_load_explicit(&g_vtex_pend_min, memory_order_relaxed)) {
        uint64_t next_min = UINT64_MAX;
        for (size_t i = 0; i < g_vtex.n; i++) {
            if (g_vtex.ent[i].flags & VRANGE_F_RECLAIMED) continue;
            if (g_vtex.ent[i].born <= seq) {
                g_vtex.ent[i].flags |= VRANGE_F_RECLAIMED;
                vtex_reclaim_range_locked(g_vtex.ent[i].lo, g_vtex.ent[i].hi, seq, &gone, &changed);
            } else if (g_vtex.ent[i].born < next_min) {
                next_min = g_vtex.ent[i].born;
            }
        }
        atomic_store_explicit(&g_vtex_pend_min, next_min, memory_order_release);
    }
    if (changed) atomic_fetch_add(&g_pool_gen, 1);
    if (gone) pool_gone_release(gone);
    os_unfair_lock_unlock(&g_mu);
    }
}
void mtl_vtouch_add(const void *mem, uint64_t size) {
    if (!mem || !size) return;
    uintptr_t lo = (uintptr_t)mem, hi = lo + size;
    if (hi <= lo) return;
    os_unfair_lock_lock(&g_mu);
    if (vtouch_add_locked(lo, hi) && vseg_clear_skip_locked(lo, hi, 0))
        atomic_fetch_add(&g_pool_gen, 1);
    os_unfair_lock_unlock(&g_mu);
}
void vtex_add(uint64_t serial, const void *pool, uintptr_t lo, uintptr_t hi, int sparse) {
    if (!serial || hi <= lo) return;
    @autoreleasepool {
    NSMutableArray<id<MTLBuffer>> *gone = nil;
    os_unfair_lock_lock(&g_mu);
    uint64_t born = atomic_load_explicit(&g_vtex_submit_seq, memory_order_acquire);
    // Publish g_vtex_max_born before reading vtex_vis_seq() with seq_cst so a concurrent
    // mtl_sub_set_vtex_seq(seq) either observes max_born >= born (waking pools) or executes
    // before vis is read here (so born > vis and no pool is reclaimed/skipped for it).
    if (born > atomic_load_explicit(&g_vtex_max_born, memory_order_relaxed))
        atomic_store_explicit(&g_vtex_max_born, born, memory_order_seq_cst);
    uint64_t vis = vtex_vis_seq();
    uint8_t flags = (uint8_t)((sparse ? VRANGE_F_SPARSE : 0) | (born <= vis ? VRANGE_F_RECLAIMED : 0));
    if (vrange_put_ex(&g_vtex, serial, pool, lo, hi, born, flags)) {
        atomic_store_explicit(&g_vtex_n, g_vtex.n, memory_order_relaxed);
        if (born > vis) {
            uint64_t cur_min = atomic_load_explicit(&g_vtex_pend_min, memory_order_relaxed);
            if (born < cur_min) atomic_store_explicit(&g_vtex_pend_min, born, memory_order_release);
        } else {
            int reclaimed = 0;
            vtex_reclaim_range_locked(lo, hi, vis, &gone, &reclaimed);
            if (reclaimed) atomic_fetch_add(&g_pool_gen, 1);
            if (gone) pool_gone_release(gone);
        }
    }
    os_unfair_lock_unlock(&g_mu);
    }
}
void mtl_pool_shcode(uint64_t addr) {
    if (!addr) return;
    @autoreleasepool {
    NSMutableArray<id<MTLBuffer>> *gone = nil;
    os_unfair_lock_lock(&g_mu);
    if (big_of(addr) < 0) {
        int i = pool_held_base(addr, 1);
        if (i >= 0) {
            pool_ent *p = &g_pools[i];
            if ((p->flags & NVN_MEMORY_POOL_FLAGS_SHADER_CODE) && !(p->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) && p->reach == REACH_END && !p->shcode) {
                p->shcode = 1;
                if (p->res && !p->n_other && !p->n_tex_reads && pool_shcode_skippable_locked(p)) {
                    id<MTLBuffer> b = p->buf;
                    p->buf = nil; p->gpu = 0; p->blen = 0; p->res = 0; p->gmem_skip = 1; g_pool_res_n--;
                    if (b) {
                        [g_keep removeObject:b];
                        gone = [NSMutableArray arrayWithObject:b];
                        if (!g_dead_pools) g_dead_pools = [NSHashTable weakObjectsHashTable];
                        [g_dead_pools addObject:b];
                    }
                    atomic_fetch_add(&g_pool_gen, 1);
                }
            }
        }
    }
    if (gone) pool_gone_release(gone);
    os_unfair_lock_unlock(&g_mu);
    }
}
void vtex_del(uint64_t serial) {
    if (!serial || !atomic_load_explicit(&g_vtex_n, memory_order_relaxed)) return;
    os_unfair_lock_lock(&g_mu);
    uintptr_t lo = 0, hi = 0;
    if (vrange_del(&g_vtex, serial, &lo, &hi)) {
        atomic_store_explicit(&g_vtex_n, g_vtex.n, memory_order_relaxed);
        if (vseg_clear_skip_locked(lo, hi, 1)) atomic_fetch_add(&g_pool_gen, 1);
    }
    os_unfair_lock_unlock(&g_mu);
}

// ---- Chunked large pools and pool buffer lifecycle ----

big_pool g_big[BIG_MAX];
int g_nbig;
_Atomic unsigned g_big_chunked_n;
os_unfair_lock g_big_retire_lk = OS_UNFAIR_LOCK_INIT;
NSMutableArray<id<MTLBuffer>> *g_big_retire;
_Atomic unsigned g_big_retire_n;

void big_retire_chunks_note(NSArray<id<MTLBuffer>> *bufs) {
    if (!bufs.count) return;
    os_unfair_lock_lock(&g_big_retire_lk);
    if (!g_big_retire) g_big_retire = [NSMutableArray array];
    [g_big_retire addObjectsFromArray:bufs];
    atomic_store_explicit(&g_big_retire_n, (unsigned)g_big_retire.count, memory_order_release);
    os_unfair_lock_unlock(&g_big_retire_lk);
}
int big_of(uint64_t addr) { for (int i = 0; i < g_nbig; i++) if (addr >= g_big[i].lo && addr < g_big[i].hi) return i; return -1; }
int big_by_mem(const void *mem) { for (int i = 0; i < g_nbig; i++) if (g_big[i].mem == mem) return i; return -1; }

// A pool's zero-copy buffer, made over writable pages (nvn_dirty_open: writable without counting as written; issue #1591).
id<MTLBuffer> pool_buf(uintptr_t a, uintptr_t b) {
    nvn_dirty_open((void *)a, b - a);
    id<MTLBuffer> buf = [g_dev newBufferWithBytesNoCopy:(void *)a length:b - a options:MTLResourceStorageModeShared deallocator:nil];
    nvn_dirty_close();
    return buf;
}
int pool_res_note(id<MTLBuffer> buf, char *out, size_t n) {
    if (!buf || !out || !n) return 0;
    out[0] = 0;
    int found = 0;
    os_unfair_lock_lock(&g_mu);
    for (int i = 0; i < g_npool; i++) {
        const pool_ent *p = &g_pools[i];
        int sub = 0;
        if (p->buf != buf) {
            for (int j = 0; j < p->ngsubs; j++) if (p->gsubs[j].buf == buf) { sub = 1; break; }
            if (!sub) continue;
        }
        int gm = pool_in_gmem(p);
        const char *use = gm && p->n_other ? "gmem_map+direct" : gm ? "gmem_map-only" : p->n_other ? "direct" : p->n_tex_reads ? "tex-upload" : "unlooked";
        const char *span = sub ? ", sub" : p->reach == REACH_WHOLE ? ", whole-big" : p->reach == REACH_SPAN ? ", span" : (p->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) ? ", seg" : (p->reach == REACH_SHORT || big_of(p->lo) >= 0) ? ", chunk" : "";
        char sp_extra[64] = "";
        if (!sub && p->reach == REACH_SPAN) {
            snprintf(sp_extra, sizeof sp_extra, "(%s%s)", p->span_why ? p->span_why : "?", p->span_has_buf ? ", vbuf" : "");
        }
        snprintf(out, n, " [pool flags %#x, %s, other %u, tex %u%s%s]", p->flags, use, p->n_other, p->n_tex_reads, span, sp_extra);
        found = 1;
        break;
    }
    if (!found) {
        if (vspan_dead_has_buf_locked(buf)) { snprintf(out, n, " [retired span]"); found = 1; }
        else if (g_dead_pools && [g_dead_pools containsObject:buf]) { snprintf(out, n, " [retired pool]"); found = 1; }
    }
    os_unfair_lock_unlock(&g_mu);
    return found;
}
typedef struct { const void *mem; uint64_t size; uintptr_t lo, hi, a, b; int sparse_run; uint32_t flags; } pool_new;
static int pool_chunks(void) { static int c = -1; if (c < 0) { const char *e = getenv("DM_NVN_POOL_CHUNKS"); c = !e || atoi(e); } return c; }
static id<MTLBuffer> pool_buf_made(const void *mem, uint64_t size, uintptr_t a, uintptr_t b) {
    id<MTLBuffer> buf = pool_buf(a, b);
    for (int t = 0; !buf && t < 12; t++) {
        usleep(10000u << (t < 4 ? t : 4));
        buf = pool_buf(a, b);
        if (buf) MLOG("[RED] memory pool %p+%#llx: the zero-copy buffer was refused, created at retry %d", mem, (unsigned long long)size, t + 1);
    }
    if (!buf) {
        for (vm_address_t r = a; r < b; ) {
            vm_size_t rs = 0; vm_region_basic_info_data_64_t vi; mach_msg_type_number_t cnt = VM_REGION_BASIC_INFO_COUNT_64; mach_port_t obj = MACH_PORT_NULL;
            if (vm_region_64(mach_task_self(), &r, &rs, VM_REGION_BASIC_INFO_64, (vm_region_info_t)&vi, &cnt, &obj) != KERN_SUCCESS) { MLOG("[RED]   no VM region at or after %#llx", (unsigned long long)r); break; }
            MLOG("[RED]   VM region %#llx+%#llx protection %d (max %d)", (unsigned long long)r, (unsigned long long)rs, vi.protection, vi.max_protection);
            r += rs;
        }
        MDIE("memory pool %p+%#llx: failed to create the zero-copy buffer over %#lx..%#lx", mem, (unsigned long long)size, (unsigned long)a, (unsigned long)b);
    }
    return buf;
}
void pool_materialize(pool_ent *p) {   // caller holds g_mu
    if (p->buf) return;
    uintptr_t pg = (uintptr_t)getpagesize(), end = (p->hi + pg - 1) & ~(pg - 1);
    id<MTLBuffer> buf = pool_buf_made(p->key, p->hi - p->lo, p->base, end);
    mem_keep_add_locked(buf);
    p->buf = buf;
    p->gpu = buf.gpuAddress;
    p->blen = buf.length;
}
void pool_res(int i) {
    pool_ent *p = &g_pools[i];
    if (p->res) return;
    int dropped_subs = p->ngsubs > 0;
    if (dropped_subs) {
        @autoreleasepool {
            NSMutableArray<id<MTLBuffer>> *gone = [NSMutableArray array];
            pool_drop_gsubs_locked(p, gone);
            if (gone.count) pool_gone_release(gone);
        }
    }
    pool_materialize(p);
    res_add(p->buf); res_commit(); p->res = 1; g_pool_res_n++;
    if (dropped_subs) atomic_fetch_add(&g_pool_gen, 1);
}
int pool_gmem_prepare_carve_locked(pool_ent *p, NSMutableArray<id<MTLBuffer>> *gone) {
    int eligible = pool_vtex_carve_eligible_locked(p) && (!p->res || (!p->n_tex_reads && p->gsubs_dirty));
    if (!eligible) {
        if (p->ngsubs) pool_drop_gsubs_locked(p, gone);
        p->gsubs_dirty = 0;
        return 0;
    }
    if (p->ngsubs && !p->gsubs_dirty) return 1;
    uintptr_t pg = (uintptr_t)getpagesize(), saved = 0;
    addr_range uncov[GMEM_MAX_SUBS];
    int nu = vrange_uncovered_locked(&g_vtex, p->lo, p->hi, pg, GMEM_VTEX_HOLE_MIN, vtex_vis_seq(), uncov, GMEM_MAX_SUBS, &saved);
    if (nu <= 0 || saved < GMEM_VTEX_HOLE_MIN) {
        if (p->ngsubs) pool_drop_gsubs_locked(p, gone);
        p->gsubs_dirty = 0;
        return 0;
    }
    if (p->res) {
        id<MTLBuffer> b = p->buf;
        p->buf = nil; p->gpu = 0; p->blen = 0; p->res = 0; g_pool_res_n--;
        if (b) {
            [g_keep removeObject:b];
            if (gone) [gone addObject:b];
            if (!g_dead_pools) g_dead_pools = [NSHashTable weakObjectsHashTable];
            [g_dead_pools addObject:b];
        }
    }
    pool_gsub *ns = calloc((size_t)nu, sizeof *ns);
    if (!ns) MDIE("the carved pool sub-buffer table");
    uint8_t reused[GMEM_MAX_SUBS] = {0};
    for (int j = 0; j < nu; j++) {
        int hit = -1;
        for (int o = 0; o < p->ngsubs; o++) {
            if (!reused[o] && p->gsubs[o].lo == uncov[j].lo && p->gsubs[o].hi == uncov[j].hi) { hit = o; break; }
        }
        if (hit >= 0) {
            ns[j] = p->gsubs[hit];
            reused[hit] = 1;
        } else {
            uintptr_t a = uncov[j].lo & ~(pg - 1), b = (uncov[j].hi + pg - 1) & ~(pg - 1);
            id<MTLBuffer> buf = pool_buf_made(p->key, uncov[j].hi - uncov[j].lo, a, b);
            mem_keep_add_locked(buf);
            res_add(buf);
            g_pool_res_n++;
            ns[j] = (pool_gsub){uncov[j].lo, uncov[j].hi, a, buf, buf.gpuAddress, buf.length};
        }
    }
    for (int o = 0; o < p->ngsubs; o++) {
        if (reused[o] || !p->gsubs[o].buf) continue;
        id<MTLBuffer> ob = p->gsubs[o].buf;
        [g_keep removeObject:ob];
        if (gone) [gone addObject:ob];
        g_pool_res_n--;
        if (!g_dead_pools) g_dead_pools = [NSHashTable weakObjectsHashTable];
        [g_dead_pools addObject:ob];
    }
    free(p->gsubs);
    p->gsubs = ns;
    p->ngsubs = nu;
    p->gsubs_dirty = 0;
    return 1;
}
static void pool_new_prep(pool_new *n, const void *mem, uint64_t size, int sparse_run, uint32_t flags) {
    uintptr_t pg = (uintptr_t)getpagesize(), lo = (uintptr_t)mem, hi = lo + size;
    *n = (pool_new){mem, size, lo, hi, lo & ~(pg - 1), (hi + pg - 1) & ~(pg - 1), sparse_run, flags};
}
static void pool_new_put(pool_new *n) {   // caller holds g_mu
    if (!n->sparse_run && n->size >= BIG_MIN && pool_chunks() && g_nbig < BIG_MAX) {
        int *ch = calloc(((n->b - n->a) >> 24) + 1, sizeof *ch); if (!ch) MDIE("pool chunk table");
        g_big[g_nbig++] = (big_pool){n->lo, n->hi, n->a, n->b, n->mem, ch, 0, 0, n->flags};
        g_pidx_ok = 0; g_plast = -1; atomic_fetch_add(&g_pool_gen, 1); atomic_fetch_add(&g_phys_pool_gen, 1); g_pool_adds++; atomic_fetch_add(&g_big_n, 1);
        static int nl; if (nl++ < 8) MLOG("memory pool %p+%llu MB: in chunks, wired as far as lookups reach", n->mem, (unsigned long long)(n->size >> 20));
        return;
    }
    if (g_npool < 0) MDIE("memory pool table underflow");
    if (g_npool >= g_cap) { g_cap = g_cap ? g_cap * 2 : 64; g_pools = realloc_or_die(g_pools, (size_t)g_cap * sizeof *g_pools, "the memory pool table"); }
    g_plast = -1; atomic_fetch_add(&g_pool_gen, 1);
    if (!n->sparse_run && !(n->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL)) atomic_fetch_add(&g_phys_pool_gen, 1);
    g_pools[g_npool++] = (pool_ent){n->lo, n->hi, n->a, nil, 0, n->mem, 0, clock_gettime_nsec_np(CLOCK_MONOTONIC), n->hi, n->sparse_run ? REACH_SHORT : REACH_END, 0, 0, 0, n->flags, 0, 0};
    pidx_insert_locked(g_npool - 1);
    g_pool_adds++;
}
void mtl_pool_add_flags(const void *mem, uint64_t size, uint32_t flags) {
    mem_call_init();   // the change is recorded once the pool can be found (reg_pool_bump below)
    pool_new n; pool_new_prep(&n, mem, size, 0, flags);
    os_unfair_lock_lock(&g_mu); pool_new_put(&n); os_unfair_lock_unlock(&g_mu);
    mem_call_reg_pool_bump();
}
void mtl_pool_add(const void *mem, uint64_t size) { mtl_pool_add_flags(mem, size, 0); }

static void big_moved(int i) {   // caller holds g_mu: entry i has a new index
    const pool_ent *e = &g_pools[i];
    if (!e->key) return;   // REACH_SPAN has no big_pool owner
    for (int k = 0; k < g_nbig; k++) {
        big_pool *b = &g_big[k]; if (b->mem != e->key) continue;
        if (e->reach == REACH_WHOLE) b->full = i + 1; else b->chunk[(e->lo - b->a) >> 24] = i + 1;
        return;
    }
}

// Replaced pool-run ranges (mtl_pool_replace): sparse buffer-backed textures over the untouched part of a merged/split run re-resolve onto the new Metal buffer.
static struct { uint64_t gen, lo, hi; const void *buf; } g_prun[PRUN_N];
_Atomic uint64_t g_prun_gen;
static void prun_note_locked(uint64_t lo, uint64_t hi, id<MTLBuffer> buf) {   // caller holds g_mu
    if (hi <= lo) return;
    uint64_t gen = atomic_load_explicit(&g_prun_gen, memory_order_relaxed) + 1;
    g_prun[gen % PRUN_N] = (typeof(g_prun[0])){gen, lo, hi, (__bridge const void *)buf};
    atomic_store_explicit(&g_prun_gen, gen, memory_order_release);
}
int prun_notes_take(uint64_t *seen, uint64_t (*out)[2], const void **bufs, int *nbufs, int max) {
    os_unfair_lock_lock(&g_mu);
    uint64_t now = atomic_load_explicit(&g_prun_gen, memory_order_relaxed), from = *seen;
    *seen = now;
    if (now == from) { os_unfair_lock_unlock(&g_mu); if (nbufs) *nbufs = 0; return 0; }
    int n = 0, nb = 0;
    if (now - from > (uint64_t)max || now - from > PRUN_N) { n = -1; nb = -1; }
    else for (uint64_t g = from + 1; g <= now; g++) {
        const typeof(g_prun[0]) *e = &g_prun[g % PRUN_N];
        if (e->gen != g) { n = -1; nb = -1; break; }
        out[n][0] = e->lo; out[n][1] = e->hi; n++;
        if (bufs && e->buf) bufs[nb++] = e->buf;
    }
    os_unfair_lock_unlock(&g_mu);
    if (nbufs) *nbufs = nb;
    return n;
}

// ---- One-shot writeback temp buffers (gsb_swz_one) ----

os_unfair_lock g_gsb_tmp_mu = OS_UNFAIR_LOCK_INIT;
gsb_tmp_ent *g_gsb_tmp;
int g_gsb_tmp_n;
static int g_gsb_tmp_cap;

void gsb_tmp_drain(void) {
    uint64_t done = atomic_load_explicit(&g_done, memory_order_acquire);
    for (;;) {
        void *drop[64]; int ndrop = 0;
        os_unfair_lock_lock(&g_gsb_tmp_mu);
        int keep = 0;
        for (int i = 0; i < g_gsb_tmp_n; i++) {
            if (g_gsb_tmp[i].fence <= done && ndrop < 64) drop[ndrop++] = g_gsb_tmp[i].buf;
            else g_gsb_tmp[keep++] = g_gsb_tmp[i];
        }
        g_gsb_tmp_n = keep;
        os_unfair_lock_unlock(&g_gsb_tmp_mu);
        if (!ndrop) break;
        @autoreleasepool {
            for (int i = 0; i < ndrop; i++) {
                id<MTLBuffer> b = CFBridgingRelease(drop[i]);
                res_remove(b);
            }
        }
        if (ndrop < 64) break;
    }
}
static void gsb_tmp_drop_range(uintptr_t lo, uintptr_t hi) {
    if (hi <= lo) return;
    os_unfair_lock_lock(&g_gsb_tmp_mu);
    for (int i = 0; i < g_gsb_tmp_n; i++) {
        if (g_gsb_tmp[i].a < hi && lo < g_gsb_tmp[i].b) g_gsb_tmp[i].dead = 1;
    }
    os_unfair_lock_unlock(&g_gsb_tmp_mu);
}
int gsb_is_temp(uint64_t tex_va, uint64_t span_lo, uint64_t span_hi) {
    if (span_hi <= span_lo) return 0;
    uint64_t addr = tex_va + span_lo, len = span_hi - span_lo;
    os_unfair_lock_lock(&g_mu);
    int k = big_of(addr);
    int use_temp = k >= 0 && !g_big[k].full && len <= UINT64_MAX - addr && addr + len <= g_big[k].hi;
    if (k < 0) {
        int i = pool_held(addr, len);
        use_temp = i >= 0 && !g_pools[i].res && !pool_gmem_whole_locked(&g_pools[i]);
    }
    os_unfair_lock_unlock(&g_mu);
    return use_temp;
}
int gsb_temp_dst(uint64_t tex_va, uint64_t span_lo, uint64_t span_hi, uint64_t *gpu_out, uint64_t *dst_off_out) {
    if (!gsb_is_temp(tex_va, span_lo, span_hi)) return 0;
    uint64_t addr = tex_va + span_lo, len = span_hi - span_lo;
    uintptr_t pg = (uintptr_t)getpagesize();
    uintptr_t a = (uintptr_t)addr & ~(pg - 1);
    uintptr_t b = ((uintptr_t)addr + len + pg - 1) & ~(pg - 1);
    if (b <= a) return 0;
    uint64_t f = defer_fence_now();
    os_unfair_lock_lock(&g_gsb_tmp_mu);
    for (int i = 0; i < g_gsb_tmp_n; i++) {
        if (!g_gsb_tmp[i].dead && g_gsb_tmp[i].a <= a && b <= g_gsb_tmp[i].b) {
            if (f > g_gsb_tmp[i].fence) g_gsb_tmp[i].fence = f;
            id<MTLBuffer> cached = (__bridge id<MTLBuffer>)g_gsb_tmp[i].buf;
            if ((uint64_t)g_gsb_tmp[i].a <= tex_va) { *gpu_out = cached.gpuAddress + (tex_va - (uint64_t)g_gsb_tmp[i].a); *dst_off_out = 0; }
            else { *gpu_out = cached.gpuAddress; *dst_off_out = 0ull - ((uint64_t)g_gsb_tmp[i].a - tex_va); }
            os_unfair_lock_unlock(&g_gsb_tmp_mu);
            return 1;
        }
    }
    os_unfair_lock_unlock(&g_gsb_tmp_mu);
    id<MTLBuffer> buf = pool_buf(a, b);
    if (!buf) return 0;
    tmp_res_add(buf);
    uint64_t gpu = (uint64_t)a <= tex_va ? buf.gpuAddress + (tex_va - (uint64_t)a) : buf.gpuAddress;
    uint64_t dst_off = (uint64_t)a <= tex_va ? 0ull : 0ull - ((uint64_t)a - tex_va);
    os_unfair_lock_lock(&g_gsb_tmp_mu);
    if (g_gsb_tmp_n == g_gsb_tmp_cap) {
        g_gsb_tmp_cap = g_gsb_tmp_cap ? g_gsb_tmp_cap * 2 : 32;
        g_gsb_tmp = realloc_or_die(g_gsb_tmp, (size_t)g_gsb_tmp_cap * sizeof *g_gsb_tmp, "gsb_tmp");
    }
    g_gsb_tmp[g_gsb_tmp_n++] = (gsb_tmp_ent){a, b, f, 0, (void *)CFBridgingRetain(buf)};
    os_unfair_lock_unlock(&g_gsb_tmp_mu);
    defer_set_post_drain_fn(gsb_tmp_drain);
    if (f <= atomic_load_explicit(&g_done, memory_order_acquire)) defer_kick();
    *gpu_out = gpu; *dst_off_out = dst_off;
    return 1;
}

static void pool_take_out(const void *mem, NSMutableArray<id<MTLBuffer>> *gone, int record_run) {   // caller holds g_mu
    mem_call_as_drop_pool(mem);
    int bg = -1, noted = 0, removed_virt = 0, removed_ord = 0; uintptr_t rlo = 0, rhi = 0, olo = 0, ohi = 0;
    NSMutableArray<id<MTLBuffer>> *retire_views = nil;
    for (int k = 0; k < g_nbig; k++) if (g_big[k].mem == mem) bg = k;
    for (int i = 0; i < g_npool; i++)
        if (g_pools[i].key == mem) {
            id<MTLBuffer> b = g_pools[i].buf;
            if (g_pools[i].flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) {
                if (!removed_virt || g_pools[i].lo < rlo) rlo = g_pools[i].lo;
                if (!removed_virt || g_pools[i].hi > rhi) rhi = g_pools[i].hi;
                removed_virt = 1;
            } else {
                if (!removed_ord || g_pools[i].lo < olo) olo = g_pools[i].lo;
                if (!removed_ord || g_pools[i].hi > ohi) ohi = g_pools[i].hi;
                removed_ord = 1;
            }
            if (record_run) { prun_note_locked(g_pools[i].lo, g_pools[i].hi, b); noted = 1; }
            if (g_pools[i].ngsubs) pool_drop_gsubs_locked(&g_pools[i], gone);
            if (b) {
                [g_keep removeObject:b]; [gone addObject:b]; if (g_pools[i].res) g_pool_res_n--;
                if (!g_dead_pools) g_dead_pools = [NSHashTable weakObjectsHashTable];
                [g_dead_pools addObject:b];
            }
            pidx_before_swap_remove_locked(i, g_npool - 1);
            g_pools[i] = g_pools[--g_npool]; g_plast = -1; atomic_fetch_add(&g_pool_gen, 1);
            if (i < g_npool) big_moved(i);
            if (bg < 0) break;
            i--;
        }
    if (removed_virt && rhi > rlo && g_nspan) {
        for (int i = 0; i < g_npool; i++) {
            if (g_pools[i].reach != REACH_SPAN || g_pools[i].hi <= rlo || g_pools[i].lo >= rhi) continue;
            id<MTLBuffer> b = g_pools[i].buf;
            if (record_run) prun_note_locked(g_pools[i].lo, g_pools[i].hi, b);
            if (b) {
                [g_keep removeObject:b]; [gone addObject:b]; if (g_pools[i].res) g_pool_res_n--;
                if (!g_dead_pools) g_dead_pools = [NSHashTable weakObjectsHashTable];
                [g_dead_pools addObject:b];
                vspan_dead_add_locked(g_pools[i].lo, g_pools[i].hi, b);
                if (!retire_views) retire_views = [NSMutableArray array];
                [retire_views addObject:b];
            }
            g_nspan--;
            pidx_before_swap_remove_locked(i, g_npool - 1);
            g_pools[i] = g_pools[--g_npool]; g_plast = -1; atomic_fetch_add(&g_pool_gen, 1);
            if (i < g_npool) big_moved(i);
            i--;
        }
    }
    if (retire_views.count) big_retire_chunks_note(retire_views);
    if (bg >= 0) {
        if (!removed_ord || g_big[bg].lo < olo) olo = g_big[bg].lo;
        if (!removed_ord || g_big[bg].hi > ohi) ohi = g_big[bg].hi;
        removed_ord = 1;
        if (record_run && !noted) prun_note_locked(g_big[bg].lo, g_big[bg].hi, nil);
        if (g_big[bg].has_chunks) atomic_fetch_sub_explicit(&g_big_chunked_n, 1, memory_order_relaxed);
        bbuf_drop_range(g_big[bg].lo, g_big[bg].hi);
        free(g_big[bg].chunk); g_big[bg] = g_big[--g_nbig]; g_pidx_ok = 0; g_plast = -1; atomic_fetch_add(&g_pool_gen, 1); atomic_fetch_add(&g_phys_pool_gen, 1); atomic_fetch_sub(&g_big_n, 1);
    }
    if (removed_virt && rhi > rlo) gsb_tmp_drop_range(rlo, rhi);
    if (removed_ord && ohi > olo) {
        atomic_fetch_add(&g_phys_pool_gen, 1);
        gsb_tmp_drop_range(olo, ohi);
        int still = 0;
        for (int i = 0; i < g_npool && !still; i++) if (g_pools[i].lo < ohi && g_pools[i].hi > olo) still = 1;
        for (int k = 0; k < g_nbig && !still; k++) if (g_big[k].lo < ohi && g_big[k].hi > olo) still = 1;
        if (!still) vtouch_drop_range_locked(olo, ohi);
    }
}
void pool_gone_release(NSMutableArray<id<MTLBuffer>> *gone) {   // caller holds g_mu
    atomic_thread_fence(memory_order_seq_cst);
    uint64_t open = atomic_load(&g_sub_open);
    if (g_pool_gone_between) g_pool_gone_between();
    uint64_t fence = open ? open : atomic_load(&g_fence);
    for (id<MTLBuffer> b in gone) defer_obj_at(b, 0, fence);
}
void mtl_pool_del(const void *mem) {
    mem_call_reg_pool_bump();
    @autoreleasepool {
    NSMutableArray<id<MTLBuffer>> *gone = [NSMutableArray array];
    os_unfair_lock_lock(&g_mu); pool_take_out(mem, gone, 0); pool_gone_release(gone); os_unfair_lock_unlock(&g_mu);
    gsb_tmp_drain();
    }
}
void mtl_pool_replace(const void *const *del, int ndel, const void *const *add, const uint64_t *size, int nadd) {
    mem_call_init();
    pool_new *n = nadd ? (pool_new *)calloc((size_t)nadd, sizeof *n) : NULL; if (nadd && !n) MDIE("pool replacement");
    for (int i = 0; i < nadd; i++) pool_new_prep(&n[i], add[i], size[i], 1, NVN_MEMORY_POOL_FLAGS_VIRTUAL);
    mem_call_reg_pool_bump();
    @autoreleasepool {
    NSMutableArray<id<MTLBuffer>> *gone = [NSMutableArray array];
    os_unfair_lock_lock(&g_mu);
    for (int i = 0; i < ndel; i++) pool_take_out(del[i], gone, 1);
    for (int i = 0; i < nadd; i++) pool_new_put(&n[i]);
    pool_gone_release(gone);
    os_unfair_lock_unlock(&g_mu);
    gsb_tmp_drain();
    }
    free(n);
    mem_call_reg_pool_bump();
}

int big_new(big_pool *b, uintptr_t lo, uintptr_t hi, uintptr_t end, int reach) {   // caller holds g_mu
    id<MTLBuffer> buf = pool_buf(lo, end);
    if (!buf) { MLOG("[RED] memory pool %p: the zero-copy buffer over %#lx..%#lx was refused", b->mem, (unsigned long)lo, (unsigned long)end); return -1; }
    if (g_npool < 0) MDIE("memory pool table underflow");
    if (g_npool >= g_cap) { g_cap = g_cap ? g_cap * 2 : 64; g_pools = realloc_or_die(g_pools, (size_t)g_cap * sizeof *g_pools, "the memory pool table"); }
    g_pidx_ok = 0; atomic_fetch_add(&g_pool_gen, 1); atomic_fetch_add(&g_phys_pool_gen, 1);
    g_pools[g_npool++] = (pool_ent){lo < b->lo ? b->lo : lo, hi > b->hi ? b->hi : hi, lo, buf, buf.gpuAddress, b->mem, 0, clock_gettime_nsec_np(CLOCK_MONOTONIC), end > b->hi ? b->hi : end, reach, 0, 0, buf.length, b->flags, 0, 0};
    mem_keep_add_locked(buf);
    return g_npool - 1;
}
void big_take_chunks_locked(big_pool *b, NSMutableArray<id<MTLBuffer>> *gone) {   // caller holds g_mu
    for (int i = 0; i < g_npool; i++) {
        if (g_pools[i].key != b->mem || g_pools[i].reach == REACH_WHOLE) continue;
        id<MTLBuffer> buf = g_pools[i].buf;
        if (buf) {
            [g_keep removeObject:buf];
            if (gone) [gone addObject:buf];
            if (g_pools[i].res) g_pool_res_n--;
            if (!g_dead_pools) g_dead_pools = [NSHashTable weakObjectsHashTable];
            [g_dead_pools addObject:buf];
        }
        g_pools[i] = g_pools[--g_npool];
        g_pidx_ok = 0; g_plast = -1;
        atomic_fetch_add(&g_pool_gen, 1); atomic_fetch_add(&g_phys_pool_gen, 1);
        if (i < g_npool) big_moved(i);
        i--;
    }
    memset(b->chunk, 0, (((b->b - b->a) >> 24) + 1) * sizeof *b->chunk);
    if (b->has_chunks) { b->has_chunks = 0; atomic_fetch_sub_explicit(&g_big_chunked_n, 1, memory_order_relaxed); }
}
int big_full_locked(big_pool *b, const char *why) {   // caller holds g_mu
    int n = big_new(b, b->a, b->b, b->b, REACH_WHOLE);
    if (n < 0) return -1;
    b->full = n + 1;
    NSMutableArray<id<MTLBuffer>> *gone = [NSMutableArray array];
    big_take_chunks_locked(b, gone);
    uint64_t mb = 0; for (id<MTLBuffer> o in gone) mb += o.length;
    if (gone.count) {
        big_retire_chunks_note(gone);
        pool_gone_release(gone);
    }
    static int nl; if (nl++ < 16)
        MLOG("memory pool %p+%llu MB: one buffer of the whole pool (%s); %s %lu prior chunks (%llu MB)", b->mem, (unsigned long long)((b->hi - b->lo) >> 20),
             why ? why : "unknown length", gone.count ? "defer-retiring" : "no", (unsigned long)gone.count, (unsigned long long)(mb >> 20));
    return b->full - 1;
}
int big_lookup(big_pool *b, uint64_t addr, uint64_t len, const char *why, const void **promote_mem,
               uintptr_t *pc_lo, uintptr_t *pc_hi, int *pc_reach, int *pc_whole_ord) {
    if (len == MTL_LEN_UNKNOWN) {
        if (addr >= b->hi) return -1;
        if (b->full) return b->full - 1;
        uintptr_t blo = 0, bhi = 0;
        if (big_bbuf_bound(addr, b->lo, b->hi, &blo, &bhi)) {
            uint64_t blen = (uint64_t)(bhi - (uintptr_t)addr);
            int n = big_lookup(b, addr, blen, why, NULL, NULL, NULL, NULL, NULL);
            if (n >= 0 && pc_lo && pc_hi && pc_reach) {
                *pc_lo = MAX(blo, g_pools[n].lo);
                *pc_hi = MIN(bhi, g_pools[n].hi);
                *pc_reach = REACH_END;
            }
            if (n >= 0 && pc_whole_ord) *pc_whole_ord = (blo >= g_pools[n].lo && bhi <= g_pools[n].end);
            return n;
        }
        if (promote_mem && b->has_chunks && mem_call_big_can_drain()) { *promote_mem = b->mem; return -2; }
        return big_full_locked(b, why);
    }
    uint64_t span = len ? len : 1;
    if (span > UINT64_MAX - addr || addr + span > b->hi) return -1;
    if (b->full) return b->full - 1;
    uintptr_t k = (addr - b->a) >> 24, lo = b->a + (k << 24);
    uintptr_t off = (uintptr_t)(addr + span) - b->a;
    uintptr_t end_off = ((off + BIG_S - 1) & ~(uintptr_t)(BIG_S - 1)) + BIG_S;
    uintptr_t end = (end_off < off || end_off > b->b - b->a) ? b->b : b->a + end_off;
    int i = b->chunk[k] - 1;
    uintptr_t have = i >= 0 ? g_pools[i].end : 0;
    if (i >= 0 && (have >= b->hi || have >= addr + span)) return i;
    int n = big_new(b, lo, lo + BIG_S, end, end >= b->b ? REACH_END : REACH_SHORT); if (n < 0) return -1;
    if (i >= 0) {
        id<MTLBuffer> old_buf = g_pools[i].buf;
        [g_keep removeObject:old_buf]; if (g_pools[i].res) g_pool_res_n--;
        if (old_buf) {
            if (!g_dead_pools) g_dead_pools = [NSHashTable weakObjectsHashTable];
            [g_dead_pools addObject:old_buf];
        }
        g_pools[n].res = 0;
        g_pools[i] = g_pools[n]; g_npool--; n = i;
        if (old_buf) {
            NSArray<id<MTLBuffer>> *one = @[old_buf];
            big_retire_chunks_note(one);
            pool_gone_release((NSMutableArray<id<MTLBuffer>> *)one);
        }
    }
    b->chunk[k] = n + 1;
    if (!b->has_chunks) { b->has_chunks = 1; atomic_fetch_add_explicit(&g_big_chunked_n, 1, memory_order_relaxed); }
    return n;
}
static int pool_held_impl(uint64_t addr, uint64_t len, int skip_span) {
    uint64_t span = (len == MTL_LEN_UNKNOWN || !len) ? 1 : len;
    if (span > UINT64_MAX - addr) return -1;
    uint64_t end = addr + span;
    if (g_plast >= 0 && g_plast < g_npool && (!skip_span || g_pools[g_plast].reach != REACH_SPAN) && addr >= g_pools[g_plast].lo && end <= g_pools[g_plast].hi) return g_plast;
    pidx_sort();
    int lo = 0, hi = g_npool - 1, hit = -1;
    while (lo <= hi) { int m = (lo + hi) / 2; if (g_pools[g_pidx[m]].lo <= addr) { hit = m; lo = m + 1; } else hi = m - 1; }
    for (int k = hit; k >= 0 && g_pidx_maxhi[k] >= end; k--) {
        int idx = g_pidx[k];
        if ((!skip_span || g_pools[idx].reach != REACH_SPAN) && g_pools[idx].hi >= end) return g_plast = idx;
    }
    return -1;
}
int pool_held(uint64_t addr, uint64_t len) { return pool_held_impl(addr, len, 0); }
int pool_held_base(uint64_t addr, uint64_t len) { return pool_held_impl(addr, len, 1); }

static int vseg_contig_locked(uint64_t addr, uintptr_t *out_lo, uintptr_t *out_hi, int *out_base) {
    pidx_sort();
    int lo = 0, hi = g_npool - 1, hit = -1;
    while (lo <= hi) { int m = (lo + hi) / 2; if (g_pools[g_pidx[m]].lo <= addr) { hit = m; lo = m + 1; } else hi = m - 1; }
    int pos = -1;
    for (int k = hit; k >= 0; k--) {
        const pool_ent *p = &g_pools[g_pidx[k]];
        if (p->reach == REACH_SPAN) continue;
        if (addr >= p->lo && addr < p->hi) { pos = k; break; }
        if (p->hi <= addr) break;
    }
    if (pos < 0) return 0;
    int bi = g_pidx[pos];
    if (!(g_pools[bi].flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL)) return 0;
    uintptr_t clo = g_pools[bi].lo, chi = g_pools[bi].hi;
    for (int k = pos - 1; k >= 0; k--) {
        const pool_ent *p = &g_pools[g_pidx[k]];
        if (p->reach == REACH_SPAN) continue;
        if (!(p->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) || p->hi != clo) break;
        clo = p->lo;
    }
    for (int k = pos + 1; k < g_npool; k++) {
        const pool_ent *p = &g_pools[g_pidx[k]];
        if (p->reach == REACH_SPAN) continue;
        if (!(p->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) || p->lo != chi) break;
        chi = p->hi;
    }
    if (out_lo) *out_lo = clo;
    if (out_hi) *out_hi = chi;
    if (out_base) *out_base = bi;
    return 1;
}
static int vspan_find_existing_locked(uintptr_t lo, uintptr_t hi) {
    if (!g_nspan) return -1;
    for (int i = 0; i < g_npool; i++)
        if (g_pools[i].reach == REACH_SPAN && g_pools[i].lo <= lo && g_pools[i].hi >= hi) return i;
    return -1;
}
static int vspan_get_locked(uintptr_t lo, uintptr_t hi, const char *why, int has_buf) {
    int ex = vspan_find_existing_locked(lo, hi);
    if (ex >= 0) return ex;
    uintptr_t pg = (uintptr_t)getpagesize();
    uintptr_t a = lo & ~(pg - 1), b = (hi + pg - 1) & ~(pg - 1);
    id<MTLBuffer> buf = pool_buf_made((const void *)lo, hi - lo, a, b);
    @autoreleasepool {
    NSMutableArray<id<MTLBuffer>> *gone = nil;
    if (g_nspan) for (int i = 0; i < g_npool; i++) {
        if (g_pools[i].reach != REACH_SPAN || g_pools[i].lo < lo || g_pools[i].hi > hi) continue;
        id<MTLBuffer> ob = g_pools[i].buf;
        prun_note_locked(g_pools[i].lo, g_pools[i].hi, ob);
        if (ob) {
            [g_keep removeObject:ob];
            if (!gone) gone = [NSMutableArray array];
            [gone addObject:ob];
            if (g_pools[i].res) g_pool_res_n--;
            if (!g_dead_pools) g_dead_pools = [NSHashTable weakObjectsHashTable];
            [g_dead_pools addObject:ob];
            vspan_dead_add_locked(g_pools[i].lo, g_pools[i].hi, ob);
        }
        g_nspan--;
        g_pools[i] = g_pools[--g_npool]; g_pidx_ok = 0; g_plast = -1;
        if (i < g_npool) big_moved(i);
        i--;
    }
    if (gone) {
        big_retire_chunks_note(gone);
        pool_gone_release(gone);
    }
    }
    if (g_npool < 0) MDIE("memory pool table underflow");
    if (g_npool >= g_cap) { g_cap = g_cap ? g_cap * 2 : 64; g_pools = realloc_or_die(g_pools, (size_t)g_cap * sizeof *g_pools, "the memory pool table"); }
    g_pidx_ok = 0; atomic_fetch_add(&g_pool_gen, 1);
    g_nspan++;
    g_pools[g_npool++] = (pool_ent){
        .lo = lo, .hi = hi, .base = a, .buf = buf, .gpu = buf.gpuAddress, .key = NULL, .res = 0,
        .born = clock_gettime_nsec_np(CLOCK_MONOTONIC), .end = hi, .reach = REACH_SPAN,
        .n_tex_reads = 0, .n_other = 0, .blen = buf.length, .flags = NVN_MEMORY_POOL_FLAGS_VIRTUAL,
        .gmem_skip = 0, .shcode = 0, .gsubs_dirty = 0, .span_has_buf = (uint8_t)(has_buf != 0),
        .ngsubs = 0, .gsubs = NULL, .span_why = why
    };
    mem_keep_add_locked(buf);
    return g_npool - 1;
}
static int vspan_find_res_locked(uintptr_t lo, uintptr_t hi) {
    if (!g_nspan) return -1;
    for (int i = 0; i < g_npool; i++)
        if (g_pools[i].reach == REACH_SPAN && g_pools[i].res && g_pools[i].lo <= lo && g_pools[i].hi >= hi) return i;
    return -1;
}
static void vspan_reclaim_covered_locked(uintptr_t slo, uintptr_t shi) {
    @autoreleasepool {
    NSMutableArray<id<MTLBuffer>> *gone = nil;
    for (int i = 0; i < g_npool; i++) {
        pool_ent *p = &g_pools[i];
        if (!(p->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) || p->reach == REACH_SPAN) continue;
        if (p->lo < slo || p->hi > shi) continue;
        if ((!p->res && !p->ngsubs) || p->n_other || p->n_tex_reads) continue;
        if (p->ngsubs) {
            if (!gone) gone = [NSMutableArray array];
            pool_drop_gsubs_locked(p, gone);
        }
        if (p->res) {
            id<MTLBuffer> b = p->buf;
            p->buf = nil; p->gpu = 0; p->blen = 0; p->res = 0; g_pool_res_n--;
            if (b) {
                [g_keep removeObject:b];
                if (!gone) gone = [NSMutableArray array];
                [gone addObject:b];
                if (!g_dead_pools) g_dead_pools = [NSHashTable weakObjectsHashTable];
                [g_dead_pools addObject:b];
            }
        }
        atomic_fetch_add(&g_pool_gen, 1);
    }
    if (gone) pool_gone_release(gone);
    }
}
static int vspan_should_drain_locked(uintptr_t lo, uintptr_t hi) {
    if (hi <= lo || (hi - lo) < VSPAN_DRAIN_MIN) return 0;
    if (!atomic_load_explicit(&g_dead_span_n, memory_order_relaxed)) return 0;
    if (vspan_find_existing_locked(lo, hi) >= 0) return 0;
    int ov = 0, und = 0; uint64_t bytes = 0;
    return vspan_dead_query_locked(lo, hi, &ov, &bytes, &und) > 0 && und;
}
// Coalesce a virtual-pool lookup backward/outward to its enclosing NVNbuffer [MAX(blo, clo), MIN(bhi, chi))
// only when that coalesced span is compact (<= VSPAN_COALESCE_MAX) and does not swallow live block-linear textures.
// Giant pool-wide NVNbuffers (> 16 MiB) must not expand a small cross-segment or tail lookup into a 500+ MB span.
static inline int vspan_buf_coalesce_ok_locked(uintptr_t blo_c, uintptr_t bhi_c) {
    return bhi_c > blo_c && (bhi_c - blo_c) <= VSPAN_COALESCE_MAX &&
           !vrange_overlaps_born(&g_vtex, blo_c, bhi_c, vtex_vis_seq());
}
int vspan_needs_drain_addr(uint64_t addr, uintptr_t *lo_out, uintptr_t *hi_out) {
    if (!addr || !atomic_load_explicit(&g_dead_span_n, memory_order_relaxed)) return 0;
    int need = 0; uintptr_t wlo = 0, whi = 0;
    os_unfair_lock_lock(&g_mu);
    uintptr_t clo = 0, chi = 0; int bi = -1;
    if (vseg_contig_locked(addr, &clo, &chi, &bi)) {
        uintptr_t blo = 0, bhi = 0;
        int has_buf = vrange_find_max(&g_vbuf, (uintptr_t)addr, &blo, &bhi);
        uintptr_t blo_c = has_buf ? MAX(blo, clo) : (uintptr_t)addr;
        uintptr_t want_hi = (has_buf && bhi < chi) ? bhi : chi;
        uintptr_t want_lo = (has_buf && vspan_buf_coalesce_ok_locked(blo_c, want_hi)) ? blo_c : (uintptr_t)addr;
        if (!(want_lo >= g_pools[bi].lo && want_hi <= g_pools[bi].hi) && vspan_should_drain_locked(want_lo, want_hi)) {
            need = 1; wlo = want_lo; whi = want_hi;
        }
    }
    os_unfair_lock_unlock(&g_mu);
    if (need) { if (lo_out) *lo_out = wlo; if (hi_out) *hi_out = whi; }
    return need;
}
int vspan_needs_drain_range(uint64_t addr, uint64_t len, uintptr_t *lo_out, uintptr_t *hi_out) {
    if (!addr || len < VSPAN_DRAIN_MIN || !atomic_load_explicit(&g_dead_span_n, memory_order_relaxed)) return 0;
    int need = 0; uintptr_t wlo = 0, whi = 0;
    os_unfair_lock_lock(&g_mu);
    uintptr_t clo = 0, chi = 0; int bi = -1;
    if (vseg_contig_locked(addr, &clo, &chi, &bi) && len <= UINT64_MAX - addr && addr + len <= chi && addr + len > g_pools[bi].hi) {
        uintptr_t slo = (uintptr_t)addr, shi = (uintptr_t)(addr + len);
        uintptr_t blo = 0, bhi = 0;
        if (vrange_find_max(&g_vbuf, (uintptr_t)addr, &blo, &bhi) && blo <= slo && bhi >= shi) {
            uintptr_t blo_c = MAX(blo, clo), bhi_c = MIN(bhi, chi);
            if (vspan_buf_coalesce_ok_locked(blo_c, bhi_c)) { slo = blo_c; shi = bhi_c; }
        }
        if (vspan_should_drain_locked(slo, shi)) { need = 1; wlo = slo; whi = shi; }
    }
    os_unfair_lock_unlock(&g_mu);
    if (need) { if (lo_out) *lo_out = wlo; if (hi_out) *hi_out = whi; }
    return need;
}
static int pool_find_ex_pc(uint64_t addr, uint64_t len, const char *why, const void **promote_mem,
                           uintptr_t *drain_lo, uintptr_t *drain_hi,
                           uintptr_t *pc_lo, uintptr_t *pc_hi, int *pc_reach, int *pc_whole_ord) {
    if (g_nbig) { int b = big_of(addr); if (b >= 0) return big_lookup(&g_big[b], addr, len, why, promote_mem, pc_lo, pc_hi, pc_reach, pc_whole_ord); }
    int bi = pool_held_base(addr, 1);
    if (bi >= 0 && !(g_pools[bi].flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL)) {
        uint64_t span = (len == MTL_LEN_UNKNOWN || !len) ? 1 : len;
        if (span <= UINT64_MAX - addr && addr + span <= g_pools[bi].hi) return bi;
        return pool_held_base(addr, len);
    }
    uintptr_t clo = 0, chi = 0;
    if (vseg_contig_locked(addr, &clo, &chi, &bi)) {
        if (len == MTL_LEN_UNKNOWN) {
            uintptr_t blo = 0, bhi = 0, min_lo = 0;
            int has_buf = vrange_find_max_ex(&g_vbuf, (uintptr_t)addr, &blo, &bhi, &min_lo);
            uintptr_t blo_c = has_buf ? MAX(blo, clo) : (uintptr_t)addr;
            uintptr_t want_hi = (has_buf && bhi < chi) ? bhi : chi;
            int coalesce_buf = has_buf && vspan_buf_coalesce_ok_locked(blo_c, want_hi);
            uintptr_t want_lo = coalesce_buf ? blo_c : (uintptr_t)addr;
            int buf_backed = has_buf && min_lo >= clo && bhi <= chi;
            if (want_lo >= g_pools[bi].lo && want_hi <= g_pools[bi].hi) {
                if (!g_pools[bi].res) {
                    int si = vspan_find_res_locked(want_lo, want_hi);
                    if (si >= 0) {
                        if (pc_lo && pc_hi && pc_reach) {
                            *pc_lo = coalesce_buf ? want_lo : g_pools[si].lo;
                            *pc_hi = coalesce_buf ? want_hi : g_pools[si].hi;
                            *pc_reach = (coalesce_buf || chi == g_pools[si].hi) ? REACH_END : REACH_SHORT;
                        }
                        if (pc_whole_ord) *pc_whole_ord = (buf_backed && min_lo >= g_pools[si].lo && bhi <= g_pools[si].hi);
                        return si;
                    }
                }
                if (pc_lo && pc_hi && pc_reach) {
                    if (has_buf) { *pc_lo = want_lo; *pc_hi = want_hi; *pc_reach = REACH_END; }
                    else if (chi == g_pools[bi].hi) { *pc_lo = g_pools[bi].lo; *pc_hi = g_pools[bi].hi; *pc_reach = REACH_END; }
                }
                if (pc_whole_ord) *pc_whole_ord = (buf_backed && min_lo >= g_pools[bi].lo && bhi <= g_pools[bi].hi);
                return bi;
            }
            if (drain_lo && drain_hi && vspan_should_drain_locked(want_lo, want_hi)) {
                *drain_lo = want_lo; *drain_hi = want_hi;
                return -3;
            }
            int si = vspan_get_locked(want_lo, want_hi, why ? why : "unknown", has_buf);
            if (si >= 0) {
                if (pc_lo && pc_hi && pc_reach) {
                    *pc_lo = coalesce_buf ? want_lo : g_pools[si].lo;
                    *pc_hi = coalesce_buf ? want_hi : g_pools[si].hi;
                    *pc_reach = (coalesce_buf || chi == g_pools[si].hi) ? REACH_END : REACH_SHORT;
                }
                if (pc_whole_ord) *pc_whole_ord = (buf_backed && min_lo >= g_pools[si].lo && bhi <= g_pools[si].hi);
            }
            return si;
        }
        uint64_t span = len ? len : 1;
        if (span > UINT64_MAX - addr || addr + span > chi) return -1;
        if (addr + span <= g_pools[bi].hi) {
            if (!g_pools[bi].res) {
                int si = vspan_find_res_locked((uintptr_t)addr, (uintptr_t)(addr + span));
                if (si >= 0) {
                    if (pc_lo && pc_hi && pc_reach) { *pc_lo = g_pools[si].lo; *pc_hi = g_pools[si].hi; *pc_reach = REACH_SHORT; }
                    return si;
                }
            }
            return bi;
        }
        uintptr_t slo = (uintptr_t)addr, shi = (uintptr_t)(addr + span);
        uintptr_t blo = 0, bhi = 0;
        int has_buf = 0;
        if (vrange_find_max(&g_vbuf, (uintptr_t)addr, &blo, &bhi) && blo <= slo && bhi >= shi) {
            uintptr_t blo_c = MAX(blo, clo), bhi_c = MIN(bhi, chi);
            if (vspan_buf_coalesce_ok_locked(blo_c, bhi_c)) { slo = blo_c; shi = bhi_c; has_buf = 1; }
        }
        if (drain_lo && drain_hi && vspan_should_drain_locked(slo, shi)) {
            *drain_lo = slo; *drain_hi = shi;
            return -3;
        }
        int si = vspan_get_locked(slo, shi, why ? why : "explicit", has_buf);
        if (si >= 0 && pc_lo && pc_hi && pc_reach) {
            *pc_lo = g_pools[si].lo; *pc_hi = g_pools[si].hi; *pc_reach = REACH_SHORT;
        }
        return si;
    }
    return pool_held(addr, len);
}
static int pool_find_ex(uint64_t addr, uint64_t len, const char *why, const void **promote_mem) {
    return pool_find_ex_pc(addr, len, why, promote_mem, NULL, NULL, NULL, NULL, NULL, NULL);
}
int pool_find(uint64_t addr, uint64_t len) { return pool_find_ex(addr, len, NULL, NULL); }
int pool_peek(uint64_t addr) {
    if (g_nbig) { int b = big_of(addr); if (b >= 0) { const big_pool *bp = &g_big[b]; return bp->full ? bp->full - 1 : bp->chunk[(addr - bp->a) >> 24] - 1; } }
    return pool_held_base(addr, 1);
}
uint64_t pool_wired_bytes_locked(uintptr_t lo, uintptr_t hi) {
    uint64_t wired = 0; uintptr_t cur = lo;
    while (cur < hi) {
        int b = g_nbig ? big_of(cur) : -1;
        if (b >= 0) {
            const big_pool *bp = &g_big[b];
            int q = bp->full ? bp->full - 1 : bp->chunk[(cur - bp->a) >> 24] - 1;
            uintptr_t step_end = bp->full ? bp->hi : MIN(bp->hi, bp->a + ((((cur - bp->a) >> 24) + 1) << 24));
            uintptr_t seg_hi = MIN(hi, step_end);
            if (q >= 0 && g_pools[q].res) wired += seg_hi - cur;
            cur = seg_hi > cur ? seg_hi : hi;
            continue;
        }
        int q = pool_held_base(cur, 1);
        if (q < 0) break;
        uintptr_t seg_hi = MIN(hi, g_pools[q].hi);
        int is_res = g_pools[q].res;
        if (!is_res && (g_pools[q].flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL)) {
            for (int i = 0; i < g_npool; i++)
                if (g_pools[i].reach == REACH_SPAN && g_pools[i].res && g_pools[i].lo <= cur && g_pools[i].hi > cur) {
                    seg_hi = MIN(seg_hi, g_pools[i].hi); is_res = 1; break;
                }
        }
        if (is_res) wired += seg_hi - cur;
        else if (g_pools[q].ngsubs) {
            for (int j = 0; j < g_pools[q].ngsubs; j++) {
                uintptr_t slo = MAX(cur, g_pools[q].gsubs[j].lo), shi = MIN(seg_hi, g_pools[q].gsubs[j].hi);
                if (shi > slo) wired += shi - slo;
            }
        }
        cur = seg_hi > cur ? seg_hi : hi;
    }
    return wired;
}
int mtl_addr_known(uint64_t addr, uint64_t len) {
    os_unfair_lock_lock(&g_mu);
    int b = big_of(addr);
    int ok = 0;
    if (b >= 0) ok = len == MTL_LEN_UNKNOWN ? addr < g_big[b].hi : (len <= UINT64_MAX - addr && addr + len <= g_big[b].hi);
    else if (pool_held_base(addr, len) >= 0) ok = 1;
    else {
        uintptr_t clo = 0, chi = 0;
        if (vseg_contig_locked(addr, &clo, &chi, NULL))
            ok = len == MTL_LEN_UNKNOWN ? addr < chi : (len <= UINT64_MAX - addr && addr + len <= chi);
    }
    os_unfair_lock_unlock(&g_mu);
    return ok;
}
int mtl_pool_span_flags(uint64_t addr, uint64_t *lo, uint64_t *hi, uint32_t *flags) {
    os_unfair_lock_lock(&g_mu);
    int ok = 0;
    if (g_nbig) { int b = big_of(addr); if (b >= 0) { *lo = g_big[b].lo; *hi = g_big[b].hi; if (flags) *flags = g_big[b].flags; ok = 1; } }
    if (!ok) {
        uintptr_t clo = 0, chi = 0; int bi = -1;
        if (vseg_contig_locked(addr, &clo, &chi, &bi)) { *lo = clo; *hi = chi; if (flags) *flags = g_pools[bi].flags; ok = 1; }
        else { int i = pool_held_base(addr, 1); if (i >= 0) { *lo = g_pools[i].lo; *hi = g_pools[i].hi; if (flags) *flags = g_pools[i].flags; ok = 1; } }
    }
    os_unfair_lock_unlock(&g_mu);
    return ok;
}
int mtl_pool_span(uint64_t addr, uint64_t *lo, uint64_t *hi) { return mtl_pool_span_flags(addr, lo, hi, NULL); }
int mtl_lookup_why_ex(uint64_t addr, uint64_t len, const char *why, void **buf, uint64_t *off, uint64_t *gpu, uint64_t *blen, int *whole_ord) {
    const pc_ent *c = pc_get(addr, len);
    if (c) {
        *buf = (__bridge void *)c->buf; *off = addr - c->base; if (gpu) *gpu = c->gpu + *off; if (blen) *blen = c->blen;
        if (whole_ord) *whole_ord = c->whole_ord;
        return 1;
    }
    for (int pass = 0; pass < 2; pass++) {
        const void *promote_mem = NULL;
        uintptr_t drain_lo = 0, drain_hi = 0;
        uintptr_t pc_lo = 0, pc_hi = 0; int pc_reach = -1, pc_whole_ord = -1;
        os_unfair_lock_lock(&g_mu);
        int i = pool_find_ex_pc(addr, len, why, pass == 0 ? &promote_mem : NULL,
                                pass == 0 ? &drain_lo : NULL, pass == 0 ? &drain_hi : NULL,
                                &pc_lo, &pc_hi, &pc_reach, &pc_whole_ord);
        if (i == -2 && promote_mem) {
            os_unfair_lock_unlock(&g_mu);
            mem_call_big_promote(promote_mem, why);
            continue;
        }
        if (i == -3) {
            os_unfair_lock_unlock(&g_mu);
            mem_call_vspan_drain(drain_lo, drain_hi);
            continue;
        }
        int ok = 0;
        if (i >= 0) {
            if (t_tex_upload_lookup) g_pools[i].n_tex_reads++;
            else {
                g_pools[i].n_other++;
                if (g_pools[i].gmem_skip) { g_pools[i].gmem_skip = 0; atomic_fetch_add(&g_pool_gen, 1); }
                if (g_pools[i].reach == REACH_SPAN) {
                    // Mark only the accessed range in g_vtouch—not the entire REACH_SPAN (which can stretch hundreds of MB across unrelated texture segments).
                    if (len != MTL_LEN_UNKNOWN) {
                        uint64_t tlen = len ? len : 1;
                        uintptr_t tlo = (uintptr_t)addr;
                        uintptr_t thi = tlen <= UINT64_MAX - addr ? (uintptr_t)(addr + tlen) : g_pools[i].hi;
                        if (thi > g_pools[i].hi) thi = g_pools[i].hi;
                        if (thi > tlo) {
                            vtouch_add_locked(tlo, thi);
                            if (vseg_clear_skip_locked(tlo, thi, 0)) atomic_fetch_add(&g_pool_gen, 1);
                        }
                    } else if (!vrange_overlaps(&g_vbuf, (uintptr_t)addr, (uintptr_t)addr + 1)) {
                        vtouch_add_locked((uintptr_t)addr, (uintptr_t)addr + 1);
                        if (vseg_clear_skip_locked((uintptr_t)addr, (uintptr_t)addr + 1, 0)) atomic_fetch_add(&g_pool_gen, 1);
                    }
                }
            }
            int was_res = g_pools[i].res;
            pool_res(i);
            if (!was_res && g_pools[i].reach == REACH_SPAN) vspan_reclaim_covered_locked(g_pools[i].lo, g_pools[i].hi);
            int wo = pc_whole_ord >= 0 ? pc_whole_ord : (!(g_pools[i].flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) && (g_pools[i].reach == REACH_END || g_pools[i].reach == REACH_WHOLE));
            if (pc_reach >= 0 && pc_hi > pc_lo) pc_put_ex(i, addr, pc_lo, pc_hi, pc_hi, pc_reach, wo);
            else pc_put(i, addr);
            *buf = (__bridge void *)g_pools[i].buf; *off = addr - g_pools[i].base;
            if (gpu) *gpu = g_pools[i].gpu + *off;
            if (blen) *blen = g_pools[i].blen;
            if (whole_ord) *whole_ord = wo;
            ok = 1;
        }
        os_unfair_lock_unlock(&g_mu);
        return ok;
    }
    return 0;
}
static int mtl_lookup_why(uint64_t addr, uint64_t len, const char *why, void **buf, uint64_t *off, uint64_t *gpu, uint64_t *blen) {
    return mtl_lookup_why_ex(addr, len, why, buf, off, gpu, blen, NULL);
}
int mtl_addr(uint64_t addr, uint64_t len, void **buf, uint64_t *off) {
    return mtl_lookup_why(addr, len, NULL, buf, off, NULL, NULL);
}
int mtl_gpu_addr(uint64_t addr, uint64_t len, void **buf, uint64_t *off, uint64_t *gpu) {
    return mtl_lookup_why(addr, len, NULL, buf, off, gpu, NULL);
}
int mtl_gpu_addr_why(uint64_t addr, uint64_t len, void **buf, uint64_t *off, uint64_t *gpu, const char *why) {
    return mtl_lookup_why(addr, len, why, buf, off, gpu, NULL);
}
int mtl_gpu_addr_len(uint64_t addr, uint64_t len, void **buf, uint64_t *off, uint64_t *gpu, uint64_t *blen) {
    return mtl_lookup_why(addr, len, NULL, buf, off, gpu, blen);
}
int mtl_gpu_addr_len_why(uint64_t addr, uint64_t len, void **buf, uint64_t *off, uint64_t *gpu, uint64_t *blen, const char *why) {
    return mtl_lookup_why(addr, len, why, buf, off, gpu, blen);
}

// ---- Wide GPU-write interval sets ----

static gwi_ent *g_gwi_tmp;
static int g_gwi_tcap;

static int gwi_room(gwi_ent **v, int *cap, size_t need) {
    if (need <= (size_t)*cap) return 1;
    if (need > INT_MAX / 2) return 0;
    size_t c = *cap ? (size_t)*cap : 512; while (c < need) c *= 2;
    gwi_ent *p = mem_realloc(*v, c * sizeof *p); if (!p) return 0;
    *v = p; *cap = (int)c; return 1;
}
int gwi_put(gwi_set *w, const uint64_t *lo, const uint64_t *hi, size_t step, int n, uint64_t fence) {
    if (n <= 0) return 1;
    uint64_t end = hi[(size_t)(n - 1) * step];
    int a = gwi_first(w, lo[0]), b = gwi_first(w, end), k = 0;
    if (a) a--;
    if (b < w->n && w->v[b].lo <= end) b++;
    size_t most = 2 * ((size_t)(b - a) + (size_t)n);
    if (!gwi_room(&g_gwi_tmp, &g_gwi_tcap, most) || !gwi_room(&w->v, &w->cap, (size_t)(w->n - (b - a)) + most)) return 0;
    gwi_ent *t = g_gwi_tmp; uint64_t at = 0;
    for (int i = a, j = 0; i < b || j < n;) {
        const gwi_ent *o = i < b ? &w->v[i] : NULL;
        uint64_t nlo = j < n ? lo[(size_t)j * step] : UINT64_MAX, nhi = j < n ? hi[(size_t)j * step] : UINT64_MAX;
        uint64_t olo = o ? MAX(o->lo, at) : UINT64_MAX; nlo = MAX(nlo, at); at = MIN(olo, nlo);
        int in_o = o && olo == at, in_n = j < n && nlo == at;
        uint64_t to = MIN(in_o ? o->hi : olo, in_n ? nhi : nlo), f = MAX(in_o ? o->fence : 0, in_n ? fence : 0);
        if (k && t[k - 1].hi == at && t[k - 1].fence == f) t[k - 1].hi = to; else t[k++] = (gwi_ent){at, to, f};
        i += in_o && o->hi == to; j += in_n && nhi == to; at = to;
    }
    if (k != b - a && b < w->n) memmove(&w->v[a + k], &w->v[b], (size_t)(w->n - b) * sizeof *w->v);
    memcpy(&w->v[a], t, (size_t)k * sizeof *t); w->n += k - (b - a);
    if (fence > w->max_fence) w->max_fence = fence;
    return 1;
}

// ---- Cross-submission GPU write history ----

gw_set g_gwx[GW_SETS];
gwi_set g_gww;
os_unfair_lock g_gww_lk = OS_UNFAIR_LOCK_INIT;
uint64_t g_gw_all;
uint64_t g_gw_evict_fence;
static uint64_t g_gw_max_fence, g_gw_over_fence, g_gw_min_lo, g_gw_max_hi;

static int gww_put_ranges(const uint64_t *lo, const uint64_t *hi, size_t step, int n, uint64_t fence) {
    os_unfair_lock_lock(&g_gww_lk);
    int ok = gwi_put(&g_gww, lo, hi, step, n, fence);
    os_unfair_lock_unlock(&g_gww_lk);
    return ok;
}
void gww_prune(uint64_t done) {
    if (!g_gww.n) return;
    os_unfair_lock_lock(&g_gww_lk);
    int k = 0; uint64_t mf = 0;
    for (int i = 0; i < g_gww.n; i++) {
        if (g_gww.v[i].fence > done) { g_gww.v[k++] = g_gww.v[i]; if (g_gww.v[i].fence > mf) mf = g_gww.v[i].fence; }
        else gw_note_evict(g_gww.v[i].fence);
    }
    g_gww.n = k; g_gww.max_fence = mf;
    os_unfair_lock_unlock(&g_gww_lk);
}

// ---- Submit-time uniform snapshots (DM_NVN_UB_SNAP) ----

int mtl_ub_snap_mode(void) {
    static int v = -1;
    if (__builtin_expect(v < 0, 0)) {
        const char *e = getenv("DM_NVN_UB_SNAP");
        v = e ? atoi(e) : 2;
        if (v < 0) v = 0; else if (v > 2) v = 2;
        if (v != 2) MLOG("DM_NVN_UB_SNAP=%d: %s", v, v ? "uniform ranges the CPU wrote are copied from memory when their draw is encoded, not when the game submitted" : "uniform ranges are read from memory when the GPU runs the draw");
    }
    return v;
}

static pthread_mutex_t g_ubq_mu = PTHREAD_MUTEX_INITIALIZER;
static ubq_slab *g_ubq_pool, *g_ubq_cur;
unsigned g_ubq_slabs_live;
static mtl_ubq *g_ubq_active, *g_ubq_free;
static unsigned g_ubq_nfree;
mtl_ubq *g_ubq_cur_tab;
static uint64_t g_ubq_slabs_made;
static mtl_b2tq *g_b2tq_active;
static uint64_t b2tq_watermark_min_locked(uint64_t wm);
static mtl_sbq *g_sbq_active;
static uint64_t sbq_watermark_min_locked(uint64_t wm);

static uint64_t ubwp_watermark(void) {
    pthread_mutex_lock(&g_ubq_mu);
    uint64_t wm = atomic_load_explicit(&g_done, memory_order_acquire);
    for (mtl_ubq *t = g_ubq_active; t; t = t->active_next) if (t->done < wm) wm = t->done;
    wm = b2tq_watermark_min_locked(wm);
    wm = sbq_watermark_min_locked(wm);
    pthread_mutex_unlock(&g_ubq_mu);
    return wm;
}
mtl_ubq *mtl_ubq_begin(void) {
    pthread_mutex_lock(&g_ubq_mu);
    mtl_ubq *t = g_ubq_free;
    if (t) { g_ubq_free = t->free_next; t->free_next = NULL; g_ubq_nfree--; }
    else {
        t = calloc(1, sizeof *t);
        if (t) {
            t->slot = calloc(UBQ_TAB_INIT, sizeof *t->slot);
            if (!t->slot) { free(t); t = NULL; }
            else t->cap = UBQ_TAB_INIT;
        }
    }
    if (t) {
        t->done = atomic_load_explicit(&g_done, memory_order_acquire);
        t->span_n = 0; t->span_next = 0; t->span_pgen = 0; t->span_sgen = 0; t->n = 0; t->cur_slab = NULL; t->nslabs = 0;
        memset(t->recent_addr, 0, sizeof t->recent_addr);
        if (!++t->gen) { memset(t->slot, 0, (size_t)t->cap * sizeof *t->slot); t->gen = 1; }
        t->active_next = g_ubq_active; g_ubq_active = t;
    }
    pthread_mutex_unlock(&g_ubq_mu);
    return t;
}
static int ubq_attach_slab(mtl_ubq *t, ubq_slab *s) {
    if (t->nslabs == t->cap_slabs) {
        uint32_t nc = t->cap_slabs ? t->cap_slabs * 2 : 4;
        ubq_slab **ns = realloc(t->slabs, (size_t)nc * sizeof *ns);
        if (!ns) return 0;
        t->slabs = ns; t->cap_slabs = nc;
    }
    t->slabs[t->nslabs++] = s;
    t->cur_slab = s;
    return 1;
}
static ubq_slab *ubq_slab_take(mtl_ubq *t, size_t need) {
    pthread_mutex_lock(&g_ubq_mu);
    uint64_t done = atomic_load_explicit(&g_done, memory_order_acquire);
    ubq_slab *pick = NULL;
    if (g_ubq_cur) {
        if (g_ubq_cur->refs == 0 && g_ubq_cur->fence <= done) { g_ubq_cur->used = 0; g_ubq_cur->fence = 0; }
        if (g_ubq_cur->used + need <= g_ubq_cur->len) { pick = g_ubq_cur; g_ubq_cur = NULL; pick->refs++; }
        else g_ubq_cur = NULL;
    }
    if (!pick) {
        for (ubq_slab *s = g_ubq_pool; s; s = s->pool_next)
            if (s->refs == 0 && s->fence <= done && s->len >= need && (!pick || s->fence > pick->fence)) pick = s;
        if (pick) { pick->used = 0; pick->fence = 0; pick->refs = 1; }
    }
    pthread_mutex_unlock(&g_ubq_mu);
    if (!pick) {
        @autoreleasepool {
            if (!g_dev) mem_call_init();
            size_t len = MAX(need, (size_t)UBQ_SLAB_BYTES);
            id<MTLBuffer> b = [g_dev newBufferWithLength:len options:MTLResourceStorageModeShared];
            if (!b) return NULL;
            pick = calloc(1, sizeof *pick);
            if (!pick) return NULL;
            res_add(b);
            pick->cpu = b.contents; pick->gpu = b.gpuAddress; pick->len = b.length;
            pick->buf = (__bridge_retained void *)b; pick->refs = 1;
        }
        pthread_mutex_lock(&g_ubq_mu);
        pick->pool_next = g_ubq_pool; g_ubq_pool = pick; g_ubq_slabs_live++; g_ubq_slabs_made++;
        pthread_mutex_unlock(&g_ubq_mu);
    }
    if (!ubq_attach_slab(t, pick)) {
        pthread_mutex_lock(&g_ubq_mu); pick->refs--; pthread_mutex_unlock(&g_ubq_mu);
        return NULL;
    }
    return pick;
}
static int ubq_grow(mtl_ubq *t) {
    uint32_t nc = t->cap * 2;
    ubq_slot *ns = calloc(nc, sizeof *ns);
    if (!ns) return 0;
    uint32_t nmask = nc - 1;
    for (uint32_t i = 0; i < t->cap; i++) {
        if (t->slot[i].gen != t->gen) continue;
        uint32_t h = ubq_hash(t->slot[i].addr, nmask);
        while (ns[h].gen == t->gen) h = (h + 1) & nmask;
        ns[h] = t->slot[i];
    }
    free(t->slot); t->slot = ns; t->cap = nc;
    return 1;
}
void mtl_ubq_take(mtl_ubq *t, uint64_t addr, uint64_t size) {
    if (!t || !addr || !size || size > UBQ_MAX) return;
    uint64_t len = (size + 255ull) & ~UINT64_C(255);
    if (len > UBQ_MAX) return;
    unsigned ri = (unsigned)((addr >> 8) & (UBQ_RECENT_N - 1));
    if (__builtin_expect(t->recent_addr[ri] == addr && len <= t->recent_len[ri], 1)) return;
    if (t->n * 2 >= t->cap && !ubq_grow(t)) return;
    uint32_t mask = t->cap - 1, h = ubq_hash(addr, mask);
    for (;; h = (h + 1) & mask) {
        if (t->slot[h].gen != t->gen) break;
        if (t->slot[h].addr == addr) {
            if (len <= t->slot[h].len) {
                t->recent_addr[ri] = addr;
                t->recent_len[ri] = t->slot[h].len;
                return;
            }
            break;
        }
    }
    uint64_t pgen = pool_gen_cur(), sgen = nvn_sparse_gen_fast();
    if (__builtin_expect(t->span_pgen != pgen || t->span_sgen != sgen, 0)) { t->span_n = 0; t->span_next = 0; t->span_pgen = pgen; t->span_sgen = sgen; }
    uint64_t phi = 0; uint8_t sp = 0; int found = 0;
    for (unsigned k = 0; k < t->span_n; k++) {
        if (addr >= t->plo[k] && addr + size <= t->phi[k]) { phi = t->phi[k]; sp = t->plo_sparse[k]; found = 1; break; }
    }
    if (!found) {
        uint64_t nlo = 0, nhi = 0;
        if (!mtl_pool_span(addr, &nlo, &nhi) || addr + size > nhi) return;
        sp = (uint8_t)(nvn_sparse_read_alias(nlo, nhi) != 0);
        unsigned sl = t->span_n < UBQ_SPAN_N ? t->span_n++ : (t->span_next++ & (UBQ_SPAN_N - 1));
        t->plo[sl] = nlo; t->phi[sl] = nhi; t->plo_sparse[sl] = sp;
        phi = nhi;
    }
    if (sp) return;
    uint64_t copy_len = addr + len <= phi ? len : phi - addr;
    ubq_slab *s = t->cur_slab;
    if (!s || s->used + len > s->len) { s = ubq_slab_take(t, (size_t)len); if (!s) return; }
    size_t off = s->used; s->used += (size_t)len;
    uint8_t *dst = s->cpu + off;
    memcpy(dst, (const void *)(uintptr_t)addr, (size_t)copy_len);
    if (copy_len < len) memset(dst + copy_len, 0, (size_t)(len - copy_len));
    if (t->slot[h].gen != t->gen) t->n++;
    t->slot[h] = (ubq_slot){ addr, s->gpu + off, dst, s->buf, (uint32_t)len, (uint32_t)copy_len, t->gen, 0 };
    t->recent_addr[ri] = addr;
    t->recent_len[ri] = (uint32_t)len;
}
void mtl_ubq_seal(mtl_ubq *t) {
    if (!t || !t->cur_slab) return;
    pthread_mutex_lock(&g_ubq_mu);
    if (!g_ubq_cur && t->cur_slab->len - t->cur_slab->used >= UBQ_MAX) g_ubq_cur = t->cur_slab;
    t->cur_slab = NULL;
    pthread_mutex_unlock(&g_ubq_mu);
}
void mtl_ubq_release(mtl_ubq *t, uint64_t fence) {
    if (!t) return;
    int free_it = 0;
    pthread_mutex_lock(&g_ubq_mu);
    for (mtl_ubq **pp = &g_ubq_active; *pp; pp = &(*pp)->active_next) if (*pp == t) { *pp = t->active_next; break; }
    t->active_next = NULL;
    for (uint32_t i = 0; i < t->nslabs; i++) {
        ubq_slab *s = t->slabs[i];
        if (fence > s->fence) s->fence = fence;
        if (s->refs) s->refs--;
    }
    t->nslabs = 0; t->cur_slab = NULL;
    if (g_ubq_nfree < UBQ_TAB_POOL && t->cap <= 16384) { t->free_next = g_ubq_free; g_ubq_free = t; g_ubq_nfree++; }
    else free_it = 1;
    pthread_mutex_unlock(&g_ubq_mu);
    if (free_it) { free(t->slot); free(t->slabs); free(t); }
}
uint64_t ubq_trim(uint64_t idle, unsigned *n_out) {
    ubq_slab *drop = NULL;
    pthread_mutex_lock(&g_ubq_mu);
    uint64_t done = atomic_load_explicit(&g_done, memory_order_acquire);
    uint64_t cur_fence = atomic_load_explicit(&g_fence, memory_order_relaxed);
    unsigned keep = idle ? UBQ_SLAB_KEEP : 0;
    for (ubq_slab **pp = &g_ubq_pool; *pp && g_ubq_slabs_live > keep; ) {
        ubq_slab *s = *pp;
        if (s->refs == 0 && s->fence <= done && (!idle || (s->fence && cur_fence >= s->fence + idle))) {
            if (s == g_ubq_cur) g_ubq_cur = NULL;
            *pp = s->pool_next; g_ubq_slabs_live--;
            s->pool_next = drop; drop = s;
        } else pp = &s->pool_next;
    }
    pthread_mutex_unlock(&g_ubq_mu);
    uint64_t freed = 0; unsigned n = 0;
    @autoreleasepool {
        for (ubq_slab *s = drop, *nx; s; s = nx) {
            nx = s->pool_next;
            id<MTLBuffer> b = (__bridge_transfer id<MTLBuffer>)s->buf;
            res_remove(b);
            freed += s->len; n++;
            free(s);
        }
    }
    if (n_out) *n_out = n;
    return freed;
}

// ---- Submit-time buffer-to-texture snapshots (DM_NVN_B2T_SNAP) ----

int mtl_b2t_snap_on(void) {
    static int v = -1;
    if (__builtin_expect(v < 0, 0)) {
        const char *e = getenv("DM_NVN_B2T_SNAP");
        v = !(e && !strcmp(e, "0"));
        if (!v) MLOG("DM_NVN_B2T_SNAP=0: buffer-to-texture copies read live pool memory at replay time");
    }
    return v;
}
static uint64_t b2tq_soft_cap(void) {
    uint64_t ws = g_dev ? g_dev.recommendedMaxWorkingSetSize : 0;
    return small_working_set(ws) ? (32ull << 20) : (64ull << 20);
}
static b2tq_slab *g_b2tq_pool, *g_b2tq_cur;
unsigned g_b2tq_slabs_live;
static unsigned g_b2tq_nfree;
uint64_t g_b2tq_live_bytes, g_b2ts_used, g_b2ts_gpu;
static uint64_t g_b2tq_slabs_made;
static mtl_b2tq *g_b2tq_free;
mtl_b2tq *g_b2tq_cur_tab;
const uint8_t *g_b2tq_cur_base;

static uint64_t b2tq_watermark_min_locked(uint64_t wm) {
    for (mtl_b2tq *t = g_b2tq_active; t; t = t->active_next) if (t->done < wm) wm = t->done;
    return wm;
}
mtl_b2tq *mtl_b2tq_begin(void) {
    pthread_mutex_lock(&g_ubq_mu);
    mtl_b2tq *t = g_b2tq_free;
    if (t) { g_b2tq_free = t->free_next; t->free_next = NULL; g_b2tq_nfree--; }
    else t = calloc(1, sizeof *t);
    if (t) {
        t->done = atomic_load_explicit(&g_done, memory_order_acquire);
        t->plo = t->phi = 0; t->pflags = 0; t->plo_sparse = 0; t->n = 0; t->cur = 0; t->cur_slab = NULL; t->nslabs = 0;
        t->active_next = g_b2tq_active; g_b2tq_active = t;
    }
    pthread_mutex_unlock(&g_ubq_mu);
    return t;
}
static int b2tq_attach_slab(mtl_b2tq *t, b2tq_slab *s) {
    if (t->nslabs == t->cap_slabs) {
        uint32_t nc = t->cap_slabs ? t->cap_slabs * 2 : 4;
        b2tq_slab **ns = realloc(t->slabs, (size_t)nc * sizeof *ns);
        if (!ns) return 0;
        t->slabs = ns; t->cap_slabs = nc;
    }
    t->slabs[t->nslabs++] = s;
    t->cur_slab = s;
    return 1;
}
static void b2tq_drop_list(b2tq_slab *drop) {
    if (!drop) return;
    @autoreleasepool {
        for (b2tq_slab *s = drop, *nx; s; s = nx) {
            nx = s->pool_next;
            id<MTLBuffer> b = (__bridge_transfer id<MTLBuffer>)s->buf;
            res_remove(b);
            free(s);
        }
    }
}
static b2tq_slab *b2tq_slab_take(mtl_b2tq *t, size_t need) {
    b2tq_slab *pick = NULL, *drop = NULL;
    size_t want = MAX((need + 4095u) & ~(size_t)4095, (size_t)B2TQ_SLAB_BYTES);
    uint64_t cap = b2tq_soft_cap();
    for (int attempt = 0; attempt < 2 && !pick; attempt++) {
        uint64_t wait_fence = 0;
        pthread_mutex_lock(&g_ubq_mu);
        uint64_t done = atomic_load_explicit(&g_done, memory_order_acquire);
        if (g_b2tq_cur) {
            if (g_b2tq_cur->refs == 0 && g_b2tq_cur->fence <= done) { g_b2tq_cur->used = 0; g_b2tq_cur->fence = 0; }
            if (g_b2tq_cur->used + need <= g_b2tq_cur->len) { pick = g_b2tq_cur; g_b2tq_cur = NULL; pick->refs++; }
            else g_b2tq_cur = NULL;
        }
        if (!pick) {
            for (b2tq_slab *s = g_b2tq_pool; s; s = s->pool_next)
                if (s->refs == 0 && s->fence <= done && s->len >= need && (!pick || s->len < pick->len || (s->len == pick->len && s->fence > pick->fence))) pick = s;
            if (pick) { pick->used = 0; pick->fence = 0; pick->refs = 1; }
        }
        if (!pick && g_b2tq_live_bytes + want > cap) {
            for (b2tq_slab **pp = &g_b2tq_pool; *pp; ) {
                b2tq_slab *s = *pp;
                if (s->refs == 0 && s->fence <= done) {
                    if (s == g_b2tq_cur) g_b2tq_cur = NULL;
                    *pp = s->pool_next; g_b2tq_slabs_live--; g_b2tq_live_bytes -= s->len;
                    s->pool_next = drop; drop = s;
                } else pp = &s->pool_next;
            }
            if (attempt == 0 && g_b2tq_live_bytes + want > cap) {
                for (b2tq_slab *s = g_b2tq_pool; s; s = s->pool_next)
                    if (s->refs == 0 && s->fence > done && (!wait_fence || s->fence < wait_fence)) wait_fence = s->fence;
            }
        }
        pthread_mutex_unlock(&g_ubq_mu);
        if (drop) { b2tq_drop_list(drop); drop = NULL; }
        if (wait_fence) mem_call_wait(wait_fence, 5000000000ull);
        else break;
    }
    if (!pick) {
        @autoreleasepool {
            if (!g_dev) mem_call_init();
            id<MTLBuffer> b = [g_dev newBufferWithLength:want options:MTLResourceStorageModeShared];
            if (!b) return NULL;
            pick = calloc(1, sizeof *pick);
            if (!pick) return NULL;
            res_add(b);
            pick->cpu = b.contents; pick->len = b.length;
            pick->buf = (__bridge_retained void *)b; pick->refs = 1;
        }
        pthread_mutex_lock(&g_ubq_mu);
        pick->pool_next = g_b2tq_pool; g_b2tq_pool = pick; g_b2tq_slabs_live++; g_b2tq_live_bytes += pick->len; g_b2tq_slabs_made++;
        pthread_mutex_unlock(&g_ubq_mu);
    }
    if (!b2tq_attach_slab(t, pick)) {
        pthread_mutex_lock(&g_ubq_mu); pick->refs--; pthread_mutex_unlock(&g_ubq_mu);
        return NULL;
    }
    return pick;
}
void mtl_b2tq_take(mtl_b2tq *t, const void *copy_rec, uint32_t rec_size, uint32_t rec_off) {
    if (!t || !copy_rec) return;
    const p_copy_b2t *c = copy_rec;
    if (!c->tex || !c->src) return;
    int bw, bh, bpb = nvn_fmt_bpb(c->tex->d.format, &bw, &bh);
    if (!bpb || c->r.width <= 0 || c->r.height <= 0 || c->r.depth < 0) return;
    const p_copy_strides *cs = copy_strides(c, rec_size);
    int64_t rs = cs ? cs->row : 0, is = cs ? cs->image : 0;
    if (rs < 0 || is < 0) return;
    size_t wb = (size_t)((c->r.width + bw - 1) / bw) * (size_t)bpb;
    size_t row = rs ? (size_t)rs : wb;
    size_t rows = (size_t)((c->r.height + bh - 1) / bh);
    size_t img;
    if (is) img = (size_t)is;
    else if (__builtin_mul_overflow(row, rows, &img)) return;
    size_t nz = c->r.depth ? (size_t)c->r.depth : 1;
    size_t bytes;
    if (__builtin_mul_overflow(img, nz, &bytes) || !bytes || bytes > SIZE_MAX - B2TQ_ALIGN) return;
    uint64_t addr = c->src;
    if (addr < t->plo || addr >= t->phi) {
        if (!mtl_pool_span_flags(addr, &t->plo, &t->phi, &t->pflags)) { t->plo = t->phi = 0; t->pflags = 0; t->plo_sparse = 0; return; }
        t->plo_sparse = (uint8_t)(nvn_sparse_alias(t->plo, t->phi) != 0);
    }
    if ((t->pflags & NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS) || bytes > t->phi - addr || t->plo_sparse) return;
    if (t->n == t->cap) {
        uint32_t nc = t->cap ? t->cap * 2 : 64;
        b2tq_ent *ne = realloc(t->ent, (size_t)nc * sizeof *ne);
        if (!ne) return;
        t->ent = ne; t->cap = nc;
    }
    size_t alloc_len = (bytes + B2TQ_ALIGN - 1u) & ~(size_t)(B2TQ_ALIGN - 1u);
    b2tq_slab *s = t->cur_slab;
    if (!s || s->used + alloc_len > s->len) { s = b2tq_slab_take(t, alloc_len); if (!s) return; }
    size_t off = s->used; s->used += alloc_len;
    memcpy(s->cpu + off, (const void *)(uintptr_t)addr, bytes);
    t->ent[t->n++] = (b2tq_ent){ addr, (uint64_t)bytes, (uint64_t)off, s->buf, rec_off };
}
void mtl_b2tq_seal(mtl_b2tq *t) {
    if (!t || !t->cur_slab) return;
    pthread_mutex_lock(&g_ubq_mu);
    if (!g_b2tq_cur && t->cur_slab->len <= B2TQ_SLAB_BYTES && t->cur_slab->len - t->cur_slab->used >= (64u << 10)) g_b2tq_cur = t->cur_slab;
    t->cur_slab = NULL;
    pthread_mutex_unlock(&g_ubq_mu);
}
void mtl_b2tq_set(mtl_b2tq *t, const uint8_t *cmd_base) {
    g_b2tq_cur_tab = t;
    g_b2tq_cur_base = cmd_base;
    if (t) t->cur = 0;
}
void mtl_b2tq_release(mtl_b2tq *t, uint64_t fence) {
    if (!t) return;
    int free_it = 0;
    pthread_mutex_lock(&g_ubq_mu);
    for (mtl_b2tq **pp = &g_b2tq_active; *pp; pp = &(*pp)->active_next) if (*pp == t) { *pp = t->active_next; break; }
    t->active_next = NULL;
    for (uint32_t i = 0; i < t->nslabs; i++) {
        b2tq_slab *s = t->slabs[i];
        if (fence > s->fence) s->fence = fence;
        if (s->refs) s->refs--;
    }
    t->nslabs = 0; t->cur_slab = NULL;
    if (g_b2tq_nfree < B2TQ_TAB_POOL && t->cap <= 4096) { t->free_next = g_b2tq_free; g_b2tq_free = t; g_b2tq_nfree++; }
    else free_it = 1;
    pthread_mutex_unlock(&g_ubq_mu);
    if (free_it) { free(t->ent); free(t->slabs); free(t); }
}
uint64_t b2tq_trim(uint64_t idle, unsigned *n_out) {
    b2tq_slab *drop = NULL;
    uint64_t freed = 0; unsigned n = 0;
    pthread_mutex_lock(&g_ubq_mu);
    uint64_t done = atomic_load_explicit(&g_done, memory_order_acquire);
    uint64_t cur_fence = atomic_load_explicit(&g_fence, memory_order_relaxed);
    unsigned keep = idle && !small_working_set(g_dev ? g_dev.recommendedMaxWorkingSetSize : 0) ? B2TQ_SLAB_KEEP : 0;
    for (b2tq_slab **pp = &g_b2tq_pool; *pp; ) {
        b2tq_slab *s = *pp;
        int over = s->len > B2TQ_SLAB_BYTES;
        if (s->refs == 0 && s->fence <= done && (!idle || (s->fence && cur_fence >= s->fence + idle)) && (over || g_b2tq_slabs_live > keep)) {
            if (s == g_b2tq_cur) g_b2tq_cur = NULL;
            *pp = s->pool_next; g_b2tq_slabs_live--; g_b2tq_live_bytes -= s->len;
            freed += s->len; n++;
            s->pool_next = drop; drop = s;
        } else pp = &s->pool_next;
    }
    pthread_mutex_unlock(&g_ubq_mu);
    b2tq_drop_list(drop);
    if (n_out) *n_out = n;
    return freed;
}

// ---- Submit-time compute storage-buffer snapshots (DM_NVN_SB_SNAP) ----

int mtl_sb_snap_on(void) {
    static int v = -1;
    if (__builtin_expect(v < 0, 0)) {
        const char *e = getenv("DM_NVN_SB_SNAP");
        v = !(e && !strcmp(e, "0"));
        if (!v) MLOG("DM_NVN_SB_SNAP=0: compute storage buffers are read from live pool memory at replay time");
    }
    return v;
}
static uint64_t sbq_soft_cap(void) {
    uint64_t ws = g_dev ? g_dev.recommendedMaxWorkingSetSize : 0;
    return small_working_set(ws) ? (16ull << 20) : (32ull << 20);
}
static os_unfair_lock g_cs_ro_lk = OS_UNFAIR_LOCK_INIT;
cs_ro_ent *g_cs_ro;
uint32_t g_cs_ro_cap;
static _Atomic uint32_t g_cs_ro_n;

void mtl_cs_sb_learn(uint64_t serial, uint32_t mask, uint32_t wr) {
    if (!serial) return;
    os_unfair_lock_lock(&g_cs_ro_lk);
    uint32_t n = atomic_load_explicit(&g_cs_ro_n, memory_order_relaxed);
    if (n * 2 >= g_cs_ro_cap) {
        uint32_t nc = g_cs_ro_cap ? g_cs_ro_cap * 2 : 256;
        cs_ro_ent *nt = calloc(nc, sizeof *nt);
        if (!nt) { os_unfair_lock_unlock(&g_cs_ro_lk); return; }
        for (uint32_t i = 0; i < g_cs_ro_cap; i++) {
            if (!g_cs_ro[i].serial) continue;
            uint32_t h = (uint32_t)((g_cs_ro[i].serial * 0x9E3779B97F4A7C15ull) >> 32) & (nc - 1);
            while (nt[h].serial) h = (h + 1) & (nc - 1);
            nt[h] = g_cs_ro[i];
        }
        free(g_cs_ro); g_cs_ro = nt; g_cs_ro_cap = nc;
    }
    uint32_t h = (uint32_t)((serial * 0x9E3779B97F4A7C15ull) >> 32) & (g_cs_ro_cap - 1);
    while (g_cs_ro[h].serial && g_cs_ro[h].serial != serial) h = (h + 1) & (g_cs_ro_cap - 1);
    if (!g_cs_ro[h].serial) atomic_store_explicit(&g_cs_ro_n, n + 1, memory_order_release);
    g_cs_ro[h].serial = serial;
    g_cs_ro[h].mask = mask & 0xffffu;
    g_cs_ro[h].wr = wr & 0xffffu;
    os_unfair_lock_unlock(&g_cs_ro_lk);
}
void mtl_cs_ro_learn(uint64_t serial, uint32_t mask) {
    if (!serial || !(mask & 0xffffu)) return;
    mtl_cs_sb_learn(serial, mask, ~mask & 0xffffu);
}
void mtl_cs_sb_masks(uint64_t serial, uint32_t *ro, uint32_t *wr) {
    uint32_t r = 0, w = 0xffffu;
    if (serial && atomic_load_explicit(&g_cs_ro_n, memory_order_acquire)) {
        os_unfair_lock_lock(&g_cs_ro_lk);
        if (g_cs_ro_cap) {
            uint32_t h = (uint32_t)((serial * 0x9E3779B97F4A7C15ull) >> 32) & (g_cs_ro_cap - 1);
            while (g_cs_ro[h].serial) {
                if (g_cs_ro[h].serial == serial) { r = g_cs_ro[h].mask; w = g_cs_ro[h].wr; break; }
                h = (h + 1) & (g_cs_ro_cap - 1);
            }
        }
        os_unfair_lock_unlock(&g_cs_ro_lk);
    }
    if (ro) *ro = r;
    if (wr) *wr = w;
}
uint32_t mtl_cs_ro_mask(uint64_t serial) {
    uint32_t ro = 0;
    mtl_cs_sb_masks(serial, &ro, NULL);
    return ro;
}

static sbq_slab *g_sbq_pool, *g_sbq_cur;
unsigned g_sbq_slabs_live;
static unsigned g_sbq_nfree;
uint64_t g_sbq_live_bytes, g_sbq_slabs_made, g_sbq_used, g_sbq_gpu;
static mtl_sbq *g_sbq_free;
mtl_sbq *g_sbq_cur_tab;

static uint64_t sbq_watermark_min_locked(uint64_t wm) {
    for (mtl_sbq *t = g_sbq_active; t; t = t->active_next) if (t->done < wm) wm = t->done;
    return wm;
}
mtl_sbq *mtl_sbq_begin(void) {
    pthread_mutex_lock(&g_ubq_mu);
    mtl_sbq *t = g_sbq_free;
    if (t) { g_sbq_free = t->free_next; t->free_next = NULL; g_sbq_nfree--; }
    else {
        t = calloc(1, sizeof *t);
        if (t) {
            t->slot = calloc(SBQ_TAB_INIT, sizeof *t->slot);
            if (!t->slot) { free(t); t = NULL; }
            else t->cap = SBQ_TAB_INIT;
        }
    }
    if (t) {
        t->done = atomic_load_explicit(&g_done, memory_order_acquire);
        t->plo = t->phi = 0; t->pflags = 0; t->plo_sparse = 0; t->n = 0; t->sb_bytes = 0; t->cur_slab = NULL; t->nslabs = 0;
        if (!++t->gen) { memset(t->slot, 0, (size_t)t->cap * sizeof *t->slot); t->gen = 1; }
        t->active_next = g_sbq_active; g_sbq_active = t;
    }
    pthread_mutex_unlock(&g_ubq_mu);
    return t;
}
static int sbq_attach_slab(mtl_sbq *t, sbq_slab *s) {
    if (t->nslabs == t->cap_slabs) {
        uint32_t nc = t->cap_slabs ? t->cap_slabs * 2 : 4;
        sbq_slab **ns = realloc(t->slabs, (size_t)nc * sizeof *ns);
        if (!ns) return 0;
        t->slabs = ns; t->cap_slabs = nc;
    }
    t->slabs[t->nslabs++] = s;
    t->cur_slab = s;
    return 1;
}
static void sbq_drop_list(sbq_slab *drop) {
    if (!drop) return;
    @autoreleasepool {
        for (sbq_slab *s = drop, *nx; s; s = nx) {
            nx = s->pool_next;
            id<MTLBuffer> b = (__bridge_transfer id<MTLBuffer>)s->buf;
            res_remove(b);
            free(s);
        }
    }
}
static sbq_slab *sbq_slab_take(mtl_sbq *t, size_t need) {
    sbq_slab *pick = NULL, *drop = NULL;
    size_t want = MAX((need + 4095u) & ~(size_t)4095, (size_t)SBQ_SLAB_BYTES);
    uint64_t cap = sbq_soft_cap();
    int over_cap = 0;
    for (int attempt = 0; attempt < 2 && !pick; attempt++) {
        uint64_t wait_fence = 0;
        over_cap = 0;
        pthread_mutex_lock(&g_ubq_mu);
        uint64_t done = atomic_load_explicit(&g_done, memory_order_acquire);
        if (g_sbq_cur) {
            if (g_sbq_cur->refs == 0 && g_sbq_cur->fence <= done) { g_sbq_cur->used = 0; g_sbq_cur->fence = 0; }
            if (g_sbq_cur->used + need <= g_sbq_cur->len) { pick = g_sbq_cur; g_sbq_cur = NULL; pick->refs++; }
            else g_sbq_cur = NULL;
        }
        if (!pick) {
            for (sbq_slab *s = g_sbq_pool; s; s = s->pool_next)
                if (s->refs == 0 && s->fence <= done && s->len >= need && (!pick || s->fence > pick->fence)) pick = s;
            if (pick) { pick->used = 0; pick->fence = 0; pick->refs = 1; }
        }
        if (!pick && g_sbq_live_bytes + want > cap) {
            for (sbq_slab **pp = &g_sbq_pool; *pp; ) {
                sbq_slab *s = *pp;
                if (s->refs == 0 && s->fence <= done) {
                    if (s == g_sbq_cur) g_sbq_cur = NULL;
                    *pp = s->pool_next; g_sbq_slabs_live--; g_sbq_live_bytes -= s->len;
                    s->pool_next = drop; drop = s;
                } else pp = &s->pool_next;
            }
            if (g_sbq_live_bytes + want > cap) {
                over_cap = 1;
                if (attempt == 0) {
                    for (sbq_slab *s = g_sbq_pool; s; s = s->pool_next)
                        if (s->refs == 0 && s->fence > done && (!wait_fence || s->fence < wait_fence)) wait_fence = s->fence;
                }
            }
        }
        pthread_mutex_unlock(&g_ubq_mu);
        if (drop) { sbq_drop_list(drop); drop = NULL; }
        if (wait_fence) mem_call_wait(wait_fence, 5000000000ull);
        else break;
    }
    if (!pick) {
        if (over_cap) return NULL;
        @autoreleasepool {
            if (!g_dev) mem_call_init();
            id<MTLBuffer> b = [g_dev newBufferWithLength:want options:MTLResourceStorageModeShared];
            if (!b) return NULL;
            pick = calloc(1, sizeof *pick);
            if (!pick) return NULL;
            res_add(b);
            pick->cpu = b.contents; pick->gpu = b.gpuAddress; pick->len = b.length;
            pick->buf = (__bridge_retained void *)b; pick->refs = 1;
        }
        pthread_mutex_lock(&g_ubq_mu);
        pick->pool_next = g_sbq_pool; g_sbq_pool = pick; g_sbq_slabs_live++; g_sbq_live_bytes += pick->len; g_sbq_slabs_made++;
        pthread_mutex_unlock(&g_ubq_mu);
    }
    if (!sbq_attach_slab(t, pick)) {
        pthread_mutex_lock(&g_ubq_mu); pick->refs--; pthread_mutex_unlock(&g_ubq_mu);
        return NULL;
    }
    return pick;
}
static int sbq_grow(mtl_sbq *t) {
    uint32_t nc = t->cap * 2;
    sbq_slot *ns = calloc(nc, sizeof *ns);
    if (!ns) return 0;
    uint32_t nmask = nc - 1;
    for (uint32_t i = 0; i < t->cap; i++) {
        if (t->slot[i].gen != t->gen) continue;
        uint32_t h = ubq_hash(t->slot[i].addr, nmask);
        while (ns[h].gen == t->gen) h = (h + 1) & nmask;
        ns[h] = t->slot[i];
    }
    free(t->slot); t->slot = ns; t->cap = nc;
    return 1;
}
void mtl_sbq_take(mtl_sbq *t, uint64_t addr, uint64_t size) {
    if (!t || !addr || !size || size > SBQ_MAX) return;
    uint64_t len = (size + SBQ_ALIGN - 1ull) & ~(uint64_t)(SBQ_ALIGN - 1ull);
    if (len > SBQ_MAX || t->sb_bytes + len > SBQ_NODE_MAX) return;
    if (t->n * 2 >= t->cap && !sbq_grow(t)) return;
    uint32_t mask = t->cap - 1, h = ubq_hash(addr, mask);
    for (;; h = (h + 1) & mask) {
        if (t->slot[h].gen != t->gen) break;
        if (t->slot[h].addr == addr) { if (len <= t->slot[h].len) return; break; }
    }
    if (addr < t->plo || addr + size > t->phi) {
        if (!mtl_pool_span_flags(addr, &t->plo, &t->phi, &t->pflags) || addr + size > t->phi) { t->plo = t->phi = 0; t->pflags = 0; t->plo_sparse = 0; return; }
        t->plo_sparse = (uint8_t)(nvn_sparse_alias(t->plo, t->phi) != 0);
    }
    if ((t->pflags & NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS) || t->plo_sparse) return;
    uint64_t copy_len = addr + len <= t->phi ? len : t->phi - addr;
    sbq_slab *s = t->cur_slab;
    if (!s || s->used + len > s->len) { s = sbq_slab_take(t, (size_t)len); if (!s) return; }
    size_t off = s->used; s->used += (size_t)len;
    uint8_t *dst = s->cpu + off;
    memcpy(dst, (const void *)(uintptr_t)addr, (size_t)copy_len);
    if (copy_len < len) memset(dst + copy_len, 0, (size_t)(len - copy_len));
    if (t->slot[h].gen != t->gen) t->n++;
    t->sb_bytes += (size_t)len;
    t->slot[h] = (sbq_slot){ addr, s->gpu + off, dst, s->buf, (uint32_t)len, (uint32_t)copy_len, t->gen };
}
void mtl_sbq_seal(mtl_sbq *t) {
    if (!t || !t->cur_slab) return;
    pthread_mutex_lock(&g_ubq_mu);
    if (!g_sbq_cur && t->cur_slab->len <= SBQ_SLAB_BYTES && t->cur_slab->len - t->cur_slab->used >= (64u << 10)) g_sbq_cur = t->cur_slab;
    t->cur_slab = NULL;
    pthread_mutex_unlock(&g_ubq_mu);
}
void mtl_sbq_set(mtl_sbq *t) { g_sbq_cur_tab = t; }
void mtl_sbq_release(mtl_sbq *t, uint64_t fence) {
    if (!t) return;
    int free_it = 0;
    pthread_mutex_lock(&g_ubq_mu);
    for (mtl_sbq **pp = &g_sbq_active; *pp; pp = &(*pp)->active_next) if (*pp == t) { *pp = t->active_next; break; }
    t->active_next = NULL;
    for (uint32_t i = 0; i < t->nslabs; i++) {
        sbq_slab *s = t->slabs[i];
        if (fence > s->fence) s->fence = fence;
        if (s->refs) s->refs--;
    }
    t->nslabs = 0; t->cur_slab = NULL;
    if (g_sbq_nfree < SBQ_TAB_POOL && t->cap <= 4096) { t->free_next = g_sbq_free; g_sbq_free = t; g_sbq_nfree++; }
    else free_it = 1;
    pthread_mutex_unlock(&g_ubq_mu);
    if (free_it) { free(t->slot); free(t->slabs); free(t); }
}
uint64_t sbq_trim(uint64_t idle, unsigned *n_out) {
    sbq_slab *drop = NULL;
    uint64_t freed = 0; unsigned n = 0;
    pthread_mutex_lock(&g_ubq_mu);
    uint64_t done = atomic_load_explicit(&g_done, memory_order_acquire);
    uint64_t cur_fence = atomic_load_explicit(&g_fence, memory_order_relaxed);
    unsigned keep = idle && !small_working_set(g_dev ? g_dev.recommendedMaxWorkingSetSize : 0) ? SBQ_SLAB_KEEP : 0;
    for (sbq_slab **pp = &g_sbq_pool; *pp; ) {
        sbq_slab *s = *pp;
        int over = s->len > SBQ_SLAB_BYTES;
        if (s->refs == 0 && s->fence <= done && (!idle || (s->fence && cur_fence >= s->fence + idle)) && (over || g_sbq_slabs_live > keep)) {
            if (s == g_sbq_cur) g_sbq_cur = NULL;
            *pp = s->pool_next; g_sbq_slabs_live--; g_sbq_live_bytes -= s->len;
            freed += s->len; n++;
            s->pool_next = drop; drop = s;
        } else pp = &s->pool_next;
    }
    pthread_mutex_unlock(&g_ubq_mu);
    sbq_drop_list(drop);
    if (n_out) *n_out = n;
    return freed;
}

// ---- Watermark-bounded page/sub-page write history (ubwp) + gw / hw / um ----

ubwp_ent *g_ubwp;
uint64_t g_ubwp_cap, g_ubwp_all;
static uint64_t g_ubwp_n, g_ubwp_max_fence, g_ubwp_min_lo = UINT64_MAX, g_ubwp_max_hi;
static uint64_t g_ubwp_bloom[512];   // 4 KiB L1-resident 2-bit/word page filter rebuilt on compaction
gwi_set g_ubwp_wide;

static inline void ubwp_bloom_set(uint64_t pg) {
    uint64_t h = pg * 0x9E3779B97F4A7C15ull;
    g_ubwp_bloom[(h >> 55) & 511] |= (1ull << ((h >> 49) & 63)) | (1ull << ((h >> 43) & 63));
}
static inline int ubwp_bloom_may_have(uint64_t pg) {
    uint64_t h = pg * 0x9E3779B97F4A7C15ull;
    uint64_t m = (1ull << ((h >> 49) & 63)) | (1ull << ((h >> 43) & 63));
    return (g_ubwp_bloom[(h >> 55) & 511] & m) == m;
}
static void ubwp_page_range(uint64_t pg, uint64_t fence, unsigned lo, unsigned hi) {
    if (g_ubwp_n * 2 >= g_ubwp_cap) {
        uint64_t wm = g_ubwp_cap ? ubwp_watermark() : 0, live = 0;
        for (uint64_t i = 0; i < g_ubwp_cap; i++) if (g_ubwp[i].fence > wm) live++;
        uint64_t nc = !g_ubwp_cap ? (1ull << 14) : (live * 2 >= g_ubwp_cap ? g_ubwp_cap * 2 : g_ubwp_cap);
        ubwp_ent *t = calloc(nc, sizeof *t);
        if (!t) { if (fence > g_ubwp_all) g_ubwp_all = fence; return; }
        uint64_t nn = 0, mf = 0, mlo = UINT64_MAX, mhi = 0;
        memset(g_ubwp_bloom, 0, sizeof g_ubwp_bloom);
        for (uint64_t i = 0; i < g_ubwp_cap; i++) if (g_ubwp[i].fence > wm) {
            uint64_t s = ubwp_slot(g_ubwp[i].page, nc);
            while (t[s].fence) s = (s + 1) & (nc - 1);
            t[s] = g_ubwp[i]; nn++;
            ubwp_bloom_set(g_ubwp[i].page);
            if (g_ubwp[i].fence > mf) mf = g_ubwp[i].fence;
            uint64_t blo = g_ubwp[i].page << 12;
            uint64_t bhi = g_ubwp[i].page < (UINT64_MAX >> 12) ? (g_ubwp[i].page + 1) << 12 : UINT64_MAX;
            if (blo < mlo) mlo = blo;
            if (bhi > mhi) mhi = bhi;
        }
        free(g_ubwp); g_ubwp = t; g_ubwp_cap = nc; g_ubwp_n = nn;
        g_ubwp_max_fence = mf; g_ubwp_min_lo = mlo; g_ubwp_max_hi = mhi;
    }
    uint64_t m = ubwp_mask64(lo, hi);
    uint64_t s = ubwp_slot(pg, g_ubwp_cap);
    while (g_ubwp[s].fence && g_ubwp[s].page != pg) s = (s + 1) & (g_ubwp_cap - 1);
    if (!g_ubwp[s].fence) { g_ubwp[s].page = pg; g_ubwp[s].lo = (uint16_t)lo; g_ubwp[s].hi = (uint16_t)hi; g_ubwp[s].mask = m; g_ubwp_n++; ubwp_bloom_set(pg); }
    else { if (lo < g_ubwp[s].lo) g_ubwp[s].lo = (uint16_t)lo; if (hi > g_ubwp[s].hi) g_ubwp[s].hi = (uint16_t)hi; g_ubwp[s].mask |= m; }
    if (fence > g_ubwp[s].fence) g_ubwp[s].fence = fence;
    if (fence > g_ubwp_max_fence) g_ubwp_max_fence = fence;
    uint64_t blo = pg << 12, bhi = pg < (UINT64_MAX >> 12) ? (pg + 1) << 12 : UINT64_MAX;
    if (blo < g_ubwp_min_lo) g_ubwp_min_lo = blo;
    if (bhi > g_ubwp_max_hi) g_ubwp_max_hi = bhi;
}
void ubwp_page(uint64_t pg, uint64_t fence) { ubwp_page_range(pg, fence, 0, 4096); }
void ubwp_wide_prune(void) {
    if (!g_ubwp_wide.n) return;
    uint64_t wm = ubwp_watermark(); int k = 0; uint64_t mf = 0;
    for (int i = 0; i < g_ubwp_wide.n; i++) if (g_ubwp_wide.v[i].fence > wm) {
        g_ubwp_wide.v[k++] = g_ubwp_wide.v[i];
        if (g_ubwp_wide.v[i].fence > mf) mf = g_ubwp_wide.v[i].fence;
    }
    g_ubwp_wide.n = k; g_ubwp_wide.max_fence = mf;
}
static int ubwp_on(void) { return mtl_ub_snap_mode() >= 2 || mtl_b2t_snap_on() || mtl_sb_snap_on(); }
void ubwp_mark(uint64_t lo, uint64_t hi, uint64_t fence) {
    if (hi <= lo || !ubwp_on()) return;
    uint64_t p0 = lo >> 12, p1 = (hi - 1) >> 12;
    if (p1 - p0 >= GW_PAGES) {
        if (!gwi_put(&g_ubwp_wide, &lo, &hi, 1, 1, fence) && fence > g_ubwp_all) g_ubwp_all = fence;
        return;
    }
    for (uint64_t pg = p0; pg <= p1; pg++)
        ubwp_page_range(pg, fence, pg == p0 ? (unsigned)(lo & 4095) : 0, pg == p1 ? (unsigned)((hi - 1) & 4095) + 1 : 4096);
}
int ubwp_since(uint64_t lo, uint64_t hi, uint64_t done) {
    if (hi <= lo) return 0;
    if (g_gw_all > done || g_ubwp_all > done) return 1;
    if (gwi_live(&g_ubwp_wide, lo, hi, done)) return 1;
    if (!g_ubwp_n || g_ubwp_max_fence <= done || hi <= g_ubwp_min_lo || g_ubwp_max_hi <= lo) return 0;
    for (uint64_t pg = lo >> 12; pg <= (hi - 1) >> 12; pg++) {
        if (!ubwp_bloom_may_have(pg)) continue;
        uint64_t s = ubwp_slot(pg, g_ubwp_cap);
        while (g_ubwp[s].fence) {
            if (g_ubwp[s].page == pg) { if (g_ubwp[s].fence > done) return 1; break; }
            s = (s + 1) & (g_ubwp_cap - 1);
        }
    }
    return 0;
}
int ubwp_since_exact(uint64_t lo, uint64_t hi, uint64_t done) {
    if (hi <= lo) return 0;
    if (g_gw_all > done || g_ubwp_all > done) return 1;
    if (gwi_live(&g_ubwp_wide, lo, hi, done)) return 1;
    if (!g_ubwp_n || g_ubwp_max_fence <= done || hi <= g_ubwp_min_lo || g_ubwp_max_hi <= lo) return 0;
    uint64_t p0 = lo >> 12, p1 = (hi - 1) >> 12;
    for (uint64_t pg = p0; pg <= p1; pg++) {
        if (!ubwp_bloom_may_have(pg)) continue;
        unsigned a = pg == p0 ? (unsigned)(lo & 4095) : 0;
        unsigned b = pg == p1 ? (unsigned)((hi - 1) & 4095) + 1 : 4096;
        uint64_t s = ubwp_slot(pg, g_ubwp_cap);
        while (g_ubwp[s].fence) {
            if (g_ubwp[s].page == pg) { if (g_ubwp[s].fence > done && a < g_ubwp[s].hi && g_ubwp[s].lo < b && (g_ubwp[s].mask & ubwp_mask64(a, b))) return 1; break; }
            s = (s + 1) & (g_ubwp_cap - 1);
        }
    }
    return 0;
}

static void gw_put_pages(gw_set *t, unsigned bits, uint64_t lo, uint64_t hi, uint64_t fence, uint64_t done) {
    uint64_t p0 = lo >> 12, p1 = (hi - 1) >> 12;
    if (p1 - p0 >= GW_PAGES) { if (!gww_put_ranges(&lo, &hi, 1, 1, fence) && fence > g_gw_all) g_gw_all = fence; return; }
    if (t == g_gwx) {
        uint64_t blo = p0 << 12, bhi = p1 < (UINT64_MAX >> 12) ? (p1 + 1) << 12 : UINT64_MAX;
        if (g_gw_max_fence <= done || !g_gw_max_hi) { g_gw_min_lo = blo; g_gw_max_hi = bhi; }
        else { if (blo < g_gw_min_lo) g_gw_min_lo = blo; if (bhi > g_gw_max_hi) g_gw_max_hi = bhi; }
        if (fence > g_gw_max_fence) g_gw_max_fence = fence;
    }
    for (uint64_t pg = p0; pg <= p1; pg++) {
        gw_set *s = &t[gw_slot_b(pg, bits)]; int free_i = -1, hit = 0;
        for (int w = 0; w < GW_WAYS; w++) {
            if (s->page[w] == pg) { if (fence > s->fence[w]) s->fence[w] = fence; hit = 1; break; }
            if (free_i < 0 && s->fence[w] <= done) free_i = w;
        }
        if (hit) continue;
        if (free_i >= 0) { gw_note_evict(s->fence[free_i]); s->page[free_i] = pg; s->fence[free_i] = fence; }
        else if (fence > s->over_fence) { s->over_fence = fence; if (t == g_gwx && fence > g_gw_over_fence) g_gw_over_fence = fence; }
    }
}
void gw_put_in(gw_set *t, unsigned bits, uint64_t lo, uint64_t hi, uint64_t fence, uint64_t done) {
    if (hi <= lo) return;
    ubwp_mark(lo, hi, fence);
    gw_put_pages(t, bits, lo, hi, fence, done);
}
void gw_put(uint64_t lo, uint64_t hi, uint64_t fence, uint64_t done) { gw_put_in(g_gwx, GW_BITS, lo, hi, fence, done); }
void gw_put_whole(const void *v, size_t size, int n, uint64_t fence) {
    const uint64_t *w = v; size_t step = size / sizeof *w;
    if (!gww_put_ranges(w, w + 1, step, n, fence) && fence > g_gw_all) g_gw_all = fence;
    if (ubwp_on() && !gwi_put(&g_ubwp_wide, w, w + 1, step, n, fence) && fence > g_ubwp_all) g_ubwp_all = fence;
}
static int gw_set_live(const gw_set *t, unsigned bits, uint64_t lo, uint64_t hi, uint64_t done) {
    if (hi <= lo) return 0;
    for (uint64_t pg = lo >> 12; pg <= (hi - 1) >> 12; pg++) {
        const gw_set *s = &t[gw_slot_b(pg, bits)];
        if (s->over_fence > done) return 1;
        for (int w = 0; w < GW_WAYS; w++) if (s->page[w] == pg && s->fence[w] > done) return 1;
    }
    return 0;
}
int gw_live_in(const gw_set *t, unsigned bits, uint64_t lo, uint64_t hi) {
    if (hi <= lo) return 0;
    uint64_t done = g_done;
    if (g_gw_all > done) return 1;
    if (gwi_live(&g_gww, lo, hi, done)) return 1;
    if (t == g_gwx && (g_gw_max_fence <= done || (g_gw_over_fence <= done && (hi <= g_gw_min_lo || g_gw_max_hi <= lo)))) return 0;
    return gw_set_live(t, bits, lo, hi, done);
}

hwr_ent g_hwr[HW_N];
uint64_t g_nhwr;
uint64_t g_hw_virtual_fence, g_hw_overflow_fence;
gw_set g_gwr[GWR_SETS];

int hw_live(uint64_t lo, uint64_t hi) {
    uint64_t done = g_done;
    if (!g_nhwr || g_hwr[(g_nhwr - 1) % HW_N].fence <= done) return 0;
    if (!gw_set_live(g_gwr, GWR_BITS, lo, hi, done)) return 0;
    uint64_t n0 = g_nhwr > HW_N ? g_nhwr - HW_N : 0;
    for (uint64_t j = g_nhwr; j-- > n0;) {
        unsigned q = (unsigned)(j % HW_N);
        if (g_hwr[q].fence <= done) break;
        if (lo < g_hwr[q].lo + 16 && g_hwr[q].lo < hi) return 1;
    }
    return 0;
}

um_ent *g_um;
static int um_page_live(uint64_t lo, uint64_t hi, uint64_t done) {
    if (!g_um || hi <= lo) return 0;
    for (uint64_t pg = lo >> 12; pg <= (hi - 1) >> 12; pg++) {
        const um_ent *m = &g_um[um_slot(pg)];
        if (m->page == pg && m->fence > done) return 1;
    }
    return 0;
}
int um_range_live(uint64_t lo, uint64_t hi, uint64_t done) {
    if (!g_um || hi <= lo) return 0;
    for (uint64_t at = lo, end; at < hi; at = end) {
        uint64_t pg = at >> 12; end = MIN((pg + 1) << 12, hi);
        const um_ent *m = &g_um[um_slot(pg)];
        if (m->page == pg && m->fence > done) {
            uint16_t thresh = done > m->f_base ? (uint16_t)(done - m->f_base) : 0;
            unsigned o = (unsigned)(at & 4095), n = (unsigned)(end - at);
            for (unsigned i = 0; i < n; i++) if (m->f_off[o + i] > thresh) return 1;
        }
    }
    return 0;
}
int gw_live(uint64_t lo, uint64_t hi) {
    uint64_t done = g_done;
    return gw_live_in(g_gwx, GW_BITS, lo, hi) || um_page_live(lo, hi, done) || hw_live(lo, hi);
}
int gw_live_exact(uint64_t lo, uint64_t hi) {
    uint64_t done = g_done;
    if (hw_live(lo, hi) || um_range_live(lo, hi, done)) return 1;
    if (!gw_live_in(g_gwx, GW_BITS, lo, hi)) return 0;
    if (ubwp_on()) return ubwp_since_exact(lo, hi, done);
    return 1;
}
void um_put(uint64_t lo, uint64_t hi, const uint8_t *src, uint64_t fence, uint64_t done) {
    ubwp_mark(lo, hi, fence);
    if (fence <= done) return;
    if (!g_um) g_um = calloc(UM_N, sizeof *g_um);
    if (!g_um) { gw_put_in(g_gwx, GW_BITS, lo, hi, fence, done); return; }
    for (uint64_t at = lo, end; at < hi; at = end) {
        uint64_t pg = at >> 12; end = MIN((pg + 1) << 12, hi); um_ent *m = &g_um[um_slot(pg)];
        if (m->page != pg && m->fence > done) { gw_put_in(g_gwx, GW_BITS, at, end, fence, done); continue; }
        int fits = fence > m->f_base && fence - m->f_base <= 65535ull;
        if (m->page != pg) {
            gw_note_evict(m->fence);
            if (!fits) {
                if (fence - done > 65535ull) { gw_put_in(g_gwx, GW_BITS, at, end, fence, done); continue; }
                m->f_base = done; memset(m->f_off, 0, sizeof m->f_off);
            }
            m->page = pg; m->fence = fence;
        } else {
            if (!fits) {
                uint64_t top = fence > m->fence ? fence : m->fence;
                if (top - done > 65535ull) { gw_put_in(g_gwx, GW_BITS, at, end, fence, done); continue; }
                if (m->fence <= done) { m->f_base = done; memset(m->f_off, 0, sizeof m->f_off); }
                else {
                    uint64_t old_base = m->f_base;
                    for (unsigned i = 0; i < 4096; i++) {
                        uint16_t v = m->f_off[i];
                        uint64_t f = old_base + v;
                        m->f_off[i] = (v && f > done) ? (uint16_t)(f - done) : 0;
                    }
                    m->f_base = done;
                }
            }
            if (fence > m->fence) m->fence = fence;
        }
        unsigned o = (unsigned)(at & 4095), n = (unsigned)(end - at);
        uint16_t d = (uint16_t)(fence - m->f_base);
        uint32_t pat = (uint32_t)d | ((uint32_t)d << 16);
        memcpy(&m->val[o], src + (at - lo), n);
        memset_pattern4(&m->f_off[o], &pat, (size_t)n * sizeof(uint16_t));
    }
}
uint64_t gw_set_fence(const gw_set *t, unsigned bits, uint64_t lo, uint64_t hi, uint64_t since) {
    uint64_t f = 0;
    if (hi <= lo) return 0;
    for (uint64_t pg = lo >> 12; pg <= (hi - 1) >> 12; pg++) {
        const gw_set *s = &t[gw_slot_b(pg, bits)];
        if (s->over_fence > since && s->over_fence > f) f = s->over_fence;
        for (int w = 0; w < GW_WAYS; w++)
            if (s->page[w] == pg && s->fence[w] > since && s->fence[w] > f) f = s->fence[w];
    }
    return f;
}
uint64_t gw_fence_since(uint64_t lo, uint64_t hi, uint64_t since) {
    if (hi <= lo || atomic_load_explicit(&g_fence, memory_order_relaxed) <= since) return 0;
    uint64_t f = 0;
    if (g_gw_evict_fence > since) f = g_gw_evict_fence;
    if (g_gw_all > since && g_gw_all > f) f = g_gw_all;
    uint64_t wf = gwi_fence(&g_gww, lo, hi, since), sf = gw_set_fence(g_gwx, GW_BITS, lo, hi, since);
    if (wf > f) f = wf;
    if (sf > f) f = sf;
    if (g_um) {
        for (uint64_t pg = lo >> 12; pg <= (hi - 1) >> 12; pg++) {
            const um_ent *m = &g_um[um_slot(pg)];
            if (m->page == pg && m->fence > since && m->fence > f) f = m->fence;
        }
    }
    if (g_nhwr && g_hwr[(g_nhwr - 1) % HW_N].fence > since && gw_set_fence(g_gwr, GWR_BITS, lo, hi, since) > since) {
        uint64_t n0 = g_nhwr > HW_N ? g_nhwr - HW_N : 0;
        for (uint64_t j = g_nhwr; j-- > n0;) {
            unsigned q = (unsigned)(j % HW_N);
            if (g_hwr[q].fence <= since) break;
            if (lo < g_hwr[q].lo + 16 && g_hwr[q].lo < hi && g_hwr[q].fence > f) { f = g_hwr[q].fence; break; }
        }
    }
    return f;
}
int um_hits(uint64_t lo, uint64_t hi, uint64_t done) { return um_range_live(lo, hi, done); }
void um_overlay(uint64_t lo, uint64_t hi, uint8_t *d, uint64_t done) {
    if (!g_um) return;
    for (uint64_t at = lo, end; at < hi; at = end) {
        uint64_t pg = at >> 12; end = MIN((pg + 1) << 12, hi);
        const um_ent *m = &g_um[um_slot(pg)];
        if (m->page != pg || m->fence <= done) continue;
        uint16_t thresh = done > m->f_base ? (uint16_t)(done - m->f_base) : 0;
        unsigned o = (unsigned)(at & 4095), n = (unsigned)(end - at);
        uint8_t *dst = d + (at - lo);
        for (unsigned i = 0; i < n; i++) if (m->f_off[o + i] > thresh) dst[i] = m->val[o + i];
    }
}

// ---- Per-frame scratch arenas and geometry private scratch ----

@implementation NvArena @end
NSMutableArray<NvArena *> *g_arenas;
NvArena *g_cur_arena;
NSMutableArray<NvArena *> *g_sub_arenas;
NvArena *g_arena_next;
uint64_t g_arena_epoch = 1;
_Atomic uint64_t g_arena_made, g_arena_live, g_arena_live_bytes, g_arena_freed, g_arena_freed_bytes;

static NSMutableArray<NvArena *> *g_gb_pool, *g_gb_sub;
static NvArena *g_gb_cur;
uint64_t g_gb_made;
_Atomic uint64_t g_gb_live_bytes;

int arena_share_on(void) { static int on = -1; if (on < 0) { const char *e = getenv("DM_NVN_ARENA_SHARE"); on = !e || atoi(e); } return on; }
int arena_trim_on(void) { static int on = -1; if (on < 0) { const char *e = getenv("DM_NVN_ARENA_TRIM"); on = !e || atoi(e); } return on; }

NvArena *arena_new(size_t minimum) {
    NvArena *r = nil;
    for (NvArena *it in g_arenas) if (it->fence && it->fence <= g_done && it->len >= minimum && (!r || it->len < r->len || (it->len == r->len && it->fence > r->fence))) r = it;
    if (r) { if (r == g_arena_next) g_arena_next = nil; [g_arenas removeObjectIdenticalTo:r]; r->fence = 0; r->used = 0; return r; }
    NvArena *a = [NvArena new]; a->buf = [g_dev newBufferWithLength:MAX(minimum, 4u << 20) options:MTLResourceStorageModeShared];
    if (!a->buf) MDIE("cannot allocate %zu bytes of frame scratch", minimum);
    a->gpu = a->buf.gpuAddress; a->len = a->buf.length; a->cpu = a->buf.contents; res_add(a->buf); g_arena_made++; g_arena_live++; g_arena_live_bytes += a->len; return a;
}
unsigned arena_trim(uint64_t idle) {
    uint64_t done = g_done; int trim = arena_trim_on(); unsigned n = 0, usual = 0;
    for (NvArena *a in g_arenas) usual += a->len <= ARENA_KEEP;
    for (NvArena *a in g_sub_arenas) usual += a->len <= ARENA_KEEP;
    for (NSUInteger i = g_arenas.count; i-- > 0;) {
        NvArena *a = g_arenas[i];
        if (!a->fence || a->fence > done || g_fence < a->fence + idle) continue;
        int big = a->len > ARENA_KEEP;
        if (!big && (!trim || usual <= ARENA_KEEP_BLOCKS)) continue;
        if (a == g_arena_next) g_arena_next = nil;
        res_remove(a->buf); g_arena_live--; g_arena_live_bytes -= a->len; n++;
        g_arena_freed++; g_arena_freed_bytes += a->len; if (!big) usual--;
        [g_arenas removeObjectAtIndex:i];
    }
    return n;
}
void geo_big_reset(void) {
    g_gb_cur = nil;
    for (NvArena *a in g_gb_sub) { a->used = 0; if (!g_gb_cur || a->len > g_gb_cur->len) g_gb_cur = a; }
}
int geo_big_fits(uint64_t n) {
    n = (n + 255) & ~255ull;
    if (g_gb_cur && g_gb_cur->used + n <= g_gb_cur->len) return 1;
    for (NvArena *it in g_gb_sub) if (it->used + n <= it->len) return 1;
    return 0;
}
uint64_t geo_big_take(uint64_t n) {
    n = (n + 255) & ~255ull;
    if (!g_gb_pool) { g_gb_pool = [NSMutableArray array]; g_gb_sub = [NSMutableArray array]; }
    if (!g_gb_cur || g_gb_cur->used + n > g_gb_cur->len) {
        NvArena *r = nil;
        for (NvArena *it in g_gb_sub) if (it->used + n <= it->len && (!r || it->len - it->used < r->len - r->used)) r = it;
        if (r) { g_gb_cur = r; }
        else {
            for (NvArena *it in g_gb_pool) if (it->fence && it->fence <= g_done && it->len >= n && (!r || it->len < r->len || (it->len == r->len && it->fence > r->fence))) r = it;
            if (r) [g_gb_pool removeObjectIdenticalTo:r];
            else {
                uint64_t alloc_len = MAX((n + (16ull << 20) - 1) & ~((16ull << 20) - 1), 64ull << 20);
                uint64_t done = g_done;
                for (NSUInteger i = g_gb_pool.count; i-- > 0;) {
                    NvArena *old = g_gb_pool[i];
                    if (old->fence && old->fence <= done && old->len < alloc_len) {
                        res_remove(old->buf); atomic_fetch_sub_explicit(&g_gb_live_bytes, old->len, memory_order_relaxed);
                        [g_gb_pool removeObjectAtIndex:i];
                    }
                }
                r = [NvArena new]; r->buf = [g_dev newBufferWithLength:alloc_len options:MTLResourceStorageModePrivate];
                if (!r->buf) MDIE("cannot allocate %llu bytes of geometry scratch", (unsigned long long)n);
                r->gpu = r->buf.gpuAddress; r->len = r->buf.length; res_add(r->buf); g_gb_made++; uint64_t gb_now = atomic_fetch_add_explicit(&g_gb_live_bytes, r->len, memory_order_relaxed) + r->len;
                static uint64_t nlog; if (nlog++ < 8) MLOG("geometry scratch block %llu: %zu MB (%llu MB in all)", (unsigned long long)g_gb_made, r->len >> 20, (unsigned long long)(gb_now >> 20));
            }
            r->fence = 0; r->used = 0; g_gb_cur = r; [g_gb_sub addObject:r];
        }
    }
    uint64_t g = g_gb_cur->gpu + g_gb_cur->used; g_gb_cur->used += n; return g;
}
uint64_t geo_big_trim(uint64_t idle, unsigned *n_out) {
    uint64_t done = g_done, freed = 0; unsigned n = 0;
    for (NSUInteger i = g_gb_pool.count; i-- > 0;) {
        NvArena *a = g_gb_pool[i];
        if (a->fence && a->fence <= done && g_fence >= a->fence + idle) {
            res_remove(a->buf); atomic_fetch_sub_explicit(&g_gb_live_bytes, a->len, memory_order_relaxed); freed += a->len; n++; [g_gb_pool removeObjectAtIndex:i];
        }
    }
    if (n_out) *n_out = n;
    return freed;
}
void geo_big_commit(uint64_t fence) {
    for (NvArena *a in g_gb_sub) { a->fence = fence; [g_gb_pool addObject:a]; }
    [g_gb_sub removeAllObjects]; g_gb_cur = nil;
    geo_big_trim(ARENA_IDLE, NULL);
}
__attribute__((noinline, cold)) arena_at arena_take_slow(size_t n, __unsafe_unretained id<MTLBuffer> *buf) {
    if (!g_arenas) { g_arenas = [NSMutableArray array]; g_sub_arenas = [NSMutableArray array]; }
    os_unfair_lock_lock(&g_mu); g_cur_arena = arena_new(n); os_unfair_lock_unlock(&g_mu);
    [g_sub_arenas addObject:g_cur_arena];
    __unsafe_unretained NvArena *a = g_cur_arena; size_t off = a->used; a->used += n; *buf = a->buf;
    return (arena_at){off, a->cpu + off, a->gpu + off};
}
