// Layer 1: Guest memory pools, zero-copy Metal buffers, one-shot writeback temp buffers, cross-submission GPU write history,
// submit-time buffer/texture/storage snapshots, and per-frame scratch arenas (nvn_mem.m).
// Depends only on Layer 0 (nvn_device.h), Layer 1 (nvn_owner.h), nvn_hmap.h, nvn_mtl.h, nvn_obj.h, nvn_tex.h, and nvn_dirty.h.
// Higher-layer callbacks (init, wait, AS/registration hooks, and big-pool promotion) enter exclusively through nvn_mem_set_runtime_hooks.
#pragma once
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <os/lock.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include "nvn_hmap.h"
#include "nvn_mtl.h"
#include "nvn_obj.h"
#import "nvn_device.h"
#import "nvn_owner.h"

// ---- Sparse pool queries (defined in hle_nvn.c; stubbed in standalone tests) ----

extern _Atomic uint64_t g_nvn_vp_gen;
static inline __attribute__((always_inline)) uint64_t nvn_sparse_gen_fast(void) {
    return atomic_load_explicit(&g_nvn_vp_gen, memory_order_acquire);
}
int nvn_sparse_alias(uint64_t lo, uint64_t hi);

// ---- Runtime downward hooks registered by Layer 4 (nvn_mtl.m) ----

typedef struct {
    void (*init)(void);
    int (*wait)(uint64_t fence, uint64_t timeout_ns);
    void (*as_drop_pool)(const void *pool);
    void (*reg_pool_bump)(void);
    int (*big_can_drain)(void);
    void (*big_promote)(const void *mem, const char *why);
    void (*vspan_drain)(uintptr_t lo, uintptr_t hi);
} nvn_mem_hooks;

void nvn_mem_set_runtime_hooks(const nvn_mem_hooks *hooks);

// Test seams for gwi_put OOM handling and binary-search step counting (t_sbw.m, t_mem.m).
typedef void *(*nvn_mem_realloc_fn)(void *ptr, size_t size);
void nvn_mem_set_realloc(nvn_mem_realloc_fn fn);
extern _Atomic uint64_t *g_gwi_read_counter;

// ---- Guest memory pools and zero-copy mappings ----

extern os_unfair_lock g_mu;
extern void (*g_pool_gone_between)(void);   // test hook (t_pool_retire): runs between pool_gone_release's two reads; the host never sets it

// How far a pool entry's buffer reaches (BIG_MIN / sparse segmentation):
//   REACH_WHOLE  a large pool's whole-pool buffer
//   REACH_END    to its pool's end (an ordinary pool, or a chunk that reaches the end)
//   REACH_SHORT  a chunk or segmented sparse run that ends before its contiguous pool does (answers only lookups with a known length in pc_holds)
//   REACH_SPAN   a cross-segment zero-copy buffer over contiguous sparse segments
enum { REACH_WHOLE, REACH_END, REACH_SHORT, REACH_SPAN };
enum { GMEM_VTEX_HOLE_MIN = 128u << 10, GMEM_VTEX_RECARVE_MIN = 256u << 10, GMEM_MAX_SUBS = 16 };
enum { VSPAN_DRAIN_MIN = 16u << 20, VSPAN_COALESCE_MAX = 16u << 20, VSPAN_SUB_DRAIN_MIN = 64u << 20 };
typedef struct {
    uintptr_t lo, hi, base;
    __unsafe_unretained id<MTLBuffer> buf;
    uint64_t gpu, blen;
} pool_gsub;
typedef struct {
    uintptr_t lo, hi;
    uintptr_t base;
    __unsafe_unretained id<MTLBuffer> buf;
    uint64_t gpu;
    const void *key;
    int res;
    uint64_t born;
    uintptr_t end;
    int reach;
    uint32_t n_tex_reads, n_other;
    uint64_t blen;
    uint32_t flags;
    int gmem_skip;
    uint8_t shcode;
    uint8_t gsubs_dirty;
    uint8_t span_has_buf;
    int ngsubs;
    pool_gsub *gsubs;
    const char *span_why;
} pool_ent;

extern pool_ent *g_pools;
extern int g_npool, g_cap;
extern int *g_pidx;
extern uintptr_t *g_pidx_maxhi;
extern int g_pidx_ok;
extern NSMutableArray *g_keep;        // holds zero-copy buffer references (pool_ent has non-owning pointers)
extern NSHashTable *g_dead_pools;     // weak references to finalized pool buffers (for memory census)
extern uint64_t g_pool_adds;
extern int g_pool_res_n;              // registered pools already in the residency set (under g_mu)
extern __thread int t_tex_upload_lookup;

// Per-thread address -> pool cache (mtl_addr / mtl_gpu_addr), valid while g_pool_gen is unchanged.
enum { PC_BITS = 10, PC_RECENT = 8 };
extern _Atomic uint64_t g_pool_gen;
extern _Atomic uint64_t g_phys_pool_gen;   // bumped only when non-virtual (physical backing) pools change; ignores sparse virtual segment churn
extern _Atomic uint64_t g_vbuf_gen;   // bumped on g_vbuf/g_bbuf mutations; invalidates only virtual/big MTL_LEN_UNKNOWN lookups in pc_holds
typedef struct {
    uintptr_t lo, hi, base;
    __unsafe_unretained id<MTLBuffer> buf;
    uint64_t gpu, blen, vbuf_gen;
    uintptr_t end;
    int reach;
    uint32_t flags;
    uint8_t whole_ord;
} pc_ent;
typedef struct {
    uint64_t gen;
    unsigned next;
    pc_ent last, r[PC_RECENT], e[1u << PC_BITS], w[1u << PC_BITS];
} pc_tab;

extern pc_tab g_pc_rep;
extern uintptr_t g_pc_rep_tp;
extern uint64_t g_pool_gen_rep;

static inline uintptr_t pc_tp(void) {
#if defined(__aarch64__)
    uintptr_t v; __asm__("mrs %0, tpidrro_el0" : "=r"(v)); return v & ~(uintptr_t)7;   // the low bits may carry the CPU number
#else
    return (uintptr_t)pthread_self();
#endif
}
void mtl_pc_claim(void);
pc_tab *pc_tab_tl(void);
#define t_pc (*(pc_tp() == g_pc_rep_tp ? &g_pc_rep : pc_tab_tl()))

static inline __attribute__((always_inline)) uint64_t pool_gen_cur(void) {
    uint64_t g = atomic_load_explicit(&g_pool_gen, memory_order_relaxed);
    if (__builtin_expect(g != g_pool_gen_rep || pc_tp() != g_pc_rep_tp, 0)) {
        atomic_thread_fence(memory_order_acquire);
        if (pc_tp() == g_pc_rep_tp) g_pool_gen_rep = g;
    }
    return g;
}
static inline unsigned pc_slot(uint64_t addr) { return (unsigned)(((addr >> 12) * 0x9E3779B97F4A7C15ull) >> (64 - PC_BITS)); }
static inline unsigned pc_slot_w(uint64_t addr) { return (unsigned)(((addr >> 16) * 0x9E3779B97F4A7C15ull) >> (64 - PC_BITS)); }
static inline int pc_holds(const pc_ent *c, uint64_t addr, uint64_t len) {
    if (len == MTL_LEN_UNKNOWN) {
        if (c->reach == REACH_SHORT || c->reach == REACH_SPAN) return 0;
        return !c->vbuf_gen || c->vbuf_gen == atomic_load_explicit(&g_vbuf_gen, memory_order_acquire);
    }
    return len <= UINT64_MAX - addr && addr + len <= c->end;
}
static inline const pc_ent *pc_get(uint64_t addr, uint64_t len) {
    pc_tab *T = &t_pc;
    if (T->gen != pool_gen_cur()) return NULL;
    if (addr >= T->last.lo && addr < T->last.hi && pc_holds(&T->last, addr, len)) return &T->last;
    pc_ent *w = &T->w[pc_slot_w(addr)];
    if (addr >= w->lo && addr < w->hi && pc_holds(w, addr, len)) { T->last = *w; return w; }
    pc_ent *c = &T->e[pc_slot(addr)];
    if (addr >= c->lo && addr < c->hi && pc_holds(c, addr, len)) { T->last = *c; *w = *c; return c; }
    for (unsigned k = 0; k < PC_RECENT; k++) {
        const pc_ent *x = &T->r[k];
        if (addr >= x->lo && addr < x->hi && pc_holds(x, addr, len)) { *c = *x; *w = *x; T->last = *x; return c; }
    }
    return NULL;
}

// Addressed ranges, virtual-pool / big-pool range indices (under g_mu or g_bbuf_lk).
typedef struct { uintptr_t lo, hi; } addr_range;
extern addr_range *g_addr;
extern size_t g_naddr;
extern int g_gmem_active;

enum { VRANGE_SHIFT = 22, VRANGE_LARGE_CELLS = 64 };
enum { VRANGE_F_SPARSE = 1u << 0, VRANGE_F_RECLAIMED = 1u << 1 };
typedef struct { uint64_t key; uintptr_t lo, hi; uint64_t born; uint8_t flags; } vrange_item;
typedef struct { vrange_item *e; uint32_t n, cap; } vrange_cell;
typedef struct { uint64_t key; const void *pool; uintptr_t lo, hi; uint64_t born; uint8_t flags; } vrange_ent;
typedef struct {
    vrange_ent *ent; size_t n, cap;
    nvn_hmap map;
    nvn_hmap cells;
    vrange_item *large; size_t large_n, large_cap;
} vrange_tab;

extern vrange_tab g_vbuf, g_vtex, g_bbuf;
extern _Atomic size_t g_vbuf_n, g_bbuf_n;
extern addr_range *g_vtouch;

int addr_meets(uintptr_t lo, uintptr_t hi);
int pool_in_gmem(const pool_ent *p);
int pool_gmem_skippable_locked(const pool_ent *p);
int pool_gmem_whole_locked(const pool_ent *p);
void pool_drop_gsubs_locked(pool_ent *p, NSMutableArray<id<MTLBuffer>> *gone);
int pool_gmem_prepare_carve_locked(pool_ent *p, NSMutableArray<id<MTLBuffer>> *gone);
uint64_t pool_gsubs_bytes_locked(const pool_ent *p);
extern _Atomic unsigned g_dead_span_n;
void vspan_dead_refresh_locked(void);
int vspan_dead_query_locked(uintptr_t lo, uintptr_t hi, int *overlap_out, uint64_t *bytes_out, int *undrained_out);
void vspan_dead_snapshot_locked(NSMutableArray<id<MTLBuffer>> *out);
void vspan_dead_mark_drained_locked(void);
int vspan_needs_drain_addr(uint64_t addr, uintptr_t *lo_out, uintptr_t *hi_out);
int vspan_needs_drain_range(uint64_t addr, uint64_t len, uintptr_t *lo_out, uintptr_t *hi_out);
int vrange_put(vrange_tab *t, uint64_t key, const void *pool, uintptr_t lo, uintptr_t hi);
int vrange_del(vrange_tab *t, uint64_t key, uintptr_t *out_lo, uintptr_t *out_hi);
int vrange_drop_pool(vrange_tab *t, const void *pool);
int vrange_drop_range(vrange_tab *t, uintptr_t lo, uintptr_t hi);
int vrange_overlaps(vrange_tab *t, uintptr_t lo, uintptr_t hi);
int vrange_find_max(vrange_tab *t, uintptr_t addr, uintptr_t *out_lo, uintptr_t *out_hi);
int vtouch_overlaps(uintptr_t lo, uintptr_t hi);
uint64_t vtex_overlap_bytes_locked(uintptr_t lo, uintptr_t hi);
void vtex_add(uint64_t serial, const void *pool, uintptr_t lo, uintptr_t hi, int sparse);
void vtex_del(uint64_t serial);
static inline int pidx_less_ent(const pool_ent *a, const pool_ent *b) {
    return a->lo != b->lo ? a->lo < b->lo : a->hi > b->hi;
}
void pidx_sort(void);

// Chunked large pools (>= BIG_MIN).
enum { BIG_MIN = MTL_BIG_POOL_MIN, BIG_S = 16u << 20, BIG_MAX = 32 };
typedef struct {
    uintptr_t lo, hi, a, b;
    const void *mem;
    int *chunk, full, has_chunks;
    uint32_t flags;
} big_pool;

extern big_pool g_big[BIG_MAX];
extern int g_nbig;
extern _Atomic unsigned g_big_chunked_n;
extern os_unfair_lock g_big_retire_lk;
extern NSMutableArray<id<MTLBuffer>> *g_big_retire;
extern _Atomic unsigned g_big_retire_n;

void big_retire_chunks_note(NSArray<id<MTLBuffer>> *bufs);
int big_of(uint64_t addr);
int big_by_mem(const void *mem);
int big_new(big_pool *b, uintptr_t lo, uintptr_t hi, uintptr_t end, int reach);
void big_take_chunks_locked(big_pool *b, NSMutableArray<id<MTLBuffer>> *gone);
int big_full_locked(big_pool *b, const char *why);
int big_bbuf_bound(uint64_t addr, uintptr_t pool_lo, uintptr_t pool_hi, uintptr_t *out_lo, uintptr_t *out_hi);
int big_lookup(big_pool *b, uint64_t addr, uint64_t len, const char *why, const void **promote_mem,
               uintptr_t *pc_lo, uintptr_t *pc_hi, int *pc_reach, int *pc_whole_ord);

// Pool buffer creation, residency, lookup, and replaced-run notes.
enum { PRUN_N = 1024 };
extern _Atomic uint64_t g_prun_gen;
int prun_notes_take(uint64_t *seen, uint64_t (*out)[2], const void **bufs, int *nbufs, int max);

id<MTLBuffer> pool_buf(uintptr_t a, uintptr_t b);
void pool_materialize(pool_ent *p);
void pool_res(int i);
int pool_res_note(id<MTLBuffer> buf, char *out, size_t n);
void pool_gone_release(NSMutableArray<id<MTLBuffer>> *gone);
int pool_held(uint64_t addr, uint64_t len);
int pool_held_base(uint64_t addr, uint64_t len);
int pool_find(uint64_t addr, uint64_t len);
int pool_peek(uint64_t addr);
uint64_t pool_wired_bytes_locked(uintptr_t lo, uintptr_t hi);
int mtl_pool_span_flags(uint64_t addr, uint64_t *lo, uint64_t *hi, uint32_t *flags);
int mtl_lookup_why_ex(uint64_t addr, uint64_t len, const char *why, void **buf, uint64_t *off, uint64_t *gpu, uint64_t *blen, int *whole_ord);
int mtl_gpu_addr(uint64_t addr, uint64_t len, void **buf, uint64_t *off, uint64_t *gpu);
int mtl_gpu_addr_why(uint64_t addr, uint64_t len, void **buf, uint64_t *off, uint64_t *gpu, const char *why);
int mtl_gpu_addr_len(uint64_t addr, uint64_t len, void **buf, uint64_t *off, uint64_t *gpu, uint64_t *blen);
int mtl_gpu_addr_len_why(uint64_t addr, uint64_t len, void **buf, uint64_t *off, uint64_t *gpu, uint64_t *blen, const char *why);

// ---- One-shot writeback temp buffers (gsb_swz_one) ----

typedef struct { uintptr_t a, b; uint64_t fence; int dead; void *buf; } gsb_tmp_ent;
extern os_unfair_lock g_gsb_tmp_mu;
extern gsb_tmp_ent *g_gsb_tmp;
extern int g_gsb_tmp_n;

void gsb_tmp_drain(void);
int gsb_is_temp(uint64_t tex_va, uint64_t span_lo, uint64_t span_hi);
int gsb_temp_dst(uint64_t tex_va, uint64_t span_lo, uint64_t span_hi, uint64_t *gpu_out, uint64_t *dst_off_out);

// ---- Wide GPU-write interval sets and cross-submission GPU write history ----

typedef struct { uint64_t lo, hi, fence; } gwi_ent;
typedef struct { gwi_ent *v; int n, cap; uint64_t max_fence; } gwi_set;

static inline void gwi_note_read(void) {
    if (__builtin_expect(g_gwi_read_counter != NULL, 0))
        atomic_fetch_add_explicit(g_gwi_read_counter, 1, memory_order_relaxed);
}
static inline void gwi_clear(gwi_set *w) { w->n = 0; w->max_fence = 0; }
static inline int gwi_first(const gwi_set *w, uint64_t lo) {   // the first range that ends past lo; w->n when none does
    int a = 0, b = w->n;
    while (a < b) { int m = a + (b - a) / 2; gwi_note_read(); if (w->v[m].hi <= lo) a = m + 1; else b = m; }
    return a;
}
static inline int gwi_live(const gwi_set *w, uint64_t lo, uint64_t hi, uint64_t done) {   // a write of [lo, hi) with a fence past done
    if (!w->n || w->max_fence <= done || hi <= w->v[0].lo || lo >= w->v[w->n - 1].hi) return 0;
    for (int i = gwi_first(w, lo); i < w->n && w->v[i].lo < hi; i++) { gwi_note_read(); if (w->v[i].fence > done) return 1; }
    return 0;
}
static inline uint64_t gwi_fence(const gwi_set *w, uint64_t lo, uint64_t hi, uint64_t since) {   // the newest fence past since that writes any of [lo, hi); 0: none
    if (!w->n || w->max_fence <= since || hi <= w->v[0].lo || lo >= w->v[w->n - 1].hi) return 0;
    uint64_t f = 0;
    for (int i = gwi_first(w, lo); i < w->n && w->v[i].lo < hi; i++) { gwi_note_read(); if (w->v[i].fence > since && w->v[i].fence > f) f = w->v[i].fence; }
    return f;
}
int gwi_put(gwi_set *w, const uint64_t *lo, const uint64_t *hi, size_t step, int n, uint64_t fence);

enum { GW_BITS = 15, GW_SETS = 1 << GW_BITS, GW_WAYS = 7, GW_PAGES = 64, GWR_BITS = 10, GWR_SETS = 1 << GWR_BITS };
typedef struct { _Alignas(128) uint64_t page[GW_WAYS]; uint64_t fence[GW_WAYS], over_fence, pad; } gw_set;
_Static_assert(sizeof(gw_set) == 128 && _Alignof(gw_set) == 128, "gw_set fits one 128-byte cache line");

extern gw_set g_gwx[GW_SETS];
extern gwi_set g_gww;
extern os_unfair_lock g_gww_lk;
extern uint64_t g_gw_all;
extern uint64_t g_gw_evict_fence;

static inline void gw_note_evict(uint64_t f) { if (f > g_gw_evict_fence) g_gw_evict_fence = f; }
static inline unsigned gw_slot_b(uint64_t pg, unsigned bits) { return (unsigned)((pg * 0x9E3779B97F4A7C15ull) >> (64 - bits)) & ((1u << bits) - 1); }
static inline unsigned gw_slot(uint64_t pg) { return gw_slot_b(pg, GW_BITS); }

void gww_prune(uint64_t done);
void gw_put_in(gw_set *t, unsigned bits, uint64_t lo, uint64_t hi, uint64_t fence, uint64_t done);
void gw_put(uint64_t lo, uint64_t hi, uint64_t fence, uint64_t done);
void gw_put_whole(const void *v, size_t size, int n, uint64_t fence);
int gw_live_in(const gw_set *t, unsigned bits, uint64_t lo, uint64_t hi);
int gw_live(uint64_t lo, uint64_t hi);
int gw_live_exact(uint64_t lo, uint64_t hi);
uint64_t gw_set_fence(const gw_set *t, unsigned bits, uint64_t lo, uint64_t hi, uint64_t since);
uint64_t gw_fence_since(uint64_t lo, uint64_t hi, uint64_t since);

// Host-written completion records (counter reports / samples-passed).
enum { HW_N = 4096 };
typedef struct { uint64_t lo, fence; } hwr_ent;
extern hwr_ent g_hwr[HW_N];
extern uint64_t g_nhwr;
extern uint64_t g_hw_virtual_fence, g_hw_overflow_fence;
extern gw_set g_gwr[GWR_SETS];

int hw_live(uint64_t lo, uint64_t hi);

// Remembered inline updates of running submissions.
enum { UM_N = 256 };
typedef struct { uint64_t page, fence, f_base; uint16_t f_off[4096]; uint8_t val[4096]; } um_ent;
extern um_ent *g_um;

static inline unsigned um_slot(uint64_t pg) { return (unsigned)((pg * 0x9E3779B97F4A7C15ull) >> 40) & (UM_N - 1); }
int um_range_live(uint64_t lo, uint64_t hi, uint64_t done);
void um_put(uint64_t lo, uint64_t hi, const uint8_t *src, uint64_t fence, uint64_t done);
int um_hits(uint64_t lo, uint64_t hi, uint64_t done);
void um_overlay(uint64_t lo, uint64_t hi, uint8_t *d, uint64_t done);

// Watermark-bounded page/sub-page write history for submit-time snapshots (ubq / b2tq / sbq).
typedef struct { uint64_t page, fence, mask; uint16_t lo, hi; } ubwp_ent;
extern ubwp_ent *g_ubwp;
extern uint64_t g_ubwp_cap, g_ubwp_all;
extern gwi_set g_ubwp_wide;

static inline uint64_t ubwp_slot(uint64_t pg, uint64_t cap) { return ((pg * 0x9E3779B97F4A7C15ull) >> 20) & (cap - 1); }
static inline uint64_t ubwp_mask64(unsigned lo, unsigned hi) {
    unsigned b0 = lo >> 6, b1 = (hi - 1) >> 6;
    return (~0ull << b0) & (~0ull >> (63 - b1));
}
void ubwp_page(uint64_t pg, uint64_t fence);
void ubwp_wide_prune(void);
void ubwp_mark(uint64_t lo, uint64_t hi, uint64_t fence);
int ubwp_since(uint64_t lo, uint64_t hi, uint64_t done);
int ubwp_since_exact(uint64_t lo, uint64_t hi, uint64_t done);

// ---- Submit-time snapshot storage (ubq, b2tq, sbq, cs_ro) ----

static inline uint32_t ubq_hash(uint64_t a, uint32_t mask) { return (uint32_t)(((a >> 4) * 0x9E3779B97F4A7C15ull) >> 32) & mask; }

enum { UBQ_SLAB_BYTES = 2u << 20, UBQ_SLAB_KEEP = 4, UBQ_TAB_INIT = 512, UBQ_TAB_POOL = 8, UBQ_MAX = 4096, UBQ_SPAN_N = 8, UBQ_RECENT_N = 8 };
typedef struct ubq_slab {
    struct ubq_slab *pool_next;
    uint8_t *cpu;
    uint64_t gpu, fence;
    void *buf;     // (__bridge_retained void *)id<MTLBuffer>
    size_t len, used;
    unsigned refs;
} ubq_slab;
typedef struct {
    uint64_t addr, gpu;
    uint8_t *cpu;
    void *buf;     // unretained (__bridge void *)id<MTLBuffer>
    uint32_t len, copy_len, gen;
    uint8_t state; // replay thread only: 0 unchecked, 1 clean, 2 gpu-written since done
} ubq_slot;
struct mtl_ubq {
    struct mtl_ubq *active_next, *free_next;
    uint64_t done, plo[UBQ_SPAN_N], phi[UBQ_SPAN_N], span_pgen, span_sgen;
    uint64_t recent_addr[UBQ_RECENT_N];
    uint32_t recent_len[UBQ_RECENT_N];
    uint32_t gen, cap, n;
    uint8_t plo_sparse[UBQ_SPAN_N], span_n, span_next;
    ubq_slot *slot;
    ubq_slab *cur_slab;
    ubq_slab **slabs;
    uint32_t nslabs, cap_slabs;
};
extern unsigned g_ubq_slabs_live;
extern mtl_ubq *g_ubq_cur_tab;   // replay thread only: node being encoded
uint64_t ubq_trim(uint64_t idle, unsigned *n_out);

enum { B2TQ_SLAB_BYTES = 4u << 20, B2TQ_SLAB_KEEP = 2, B2TQ_TAB_POOL = 8, B2TQ_ALIGN = 256 };
typedef struct b2tq_slab {
    struct b2tq_slab *pool_next;
    uint8_t *cpu;
    uint64_t fence;
    void *buf;     // (__bridge_retained void *)id<MTLBuffer>
    size_t len, used;
    unsigned refs;
} b2tq_slab;
typedef struct {
    uint64_t addr, len, off;
    void *buf;     // unretained (__bridge void *)id<MTLBuffer>
    uint32_t rec_off;
} b2tq_ent;
struct mtl_b2tq {
    struct mtl_b2tq *active_next, *free_next;
    uint64_t done, plo, phi;
    uint32_t pflags;
    uint8_t plo_sparse;
    b2tq_ent *ent;
    uint32_t n, cap, cur;
    b2tq_slab *cur_slab;
    b2tq_slab **slabs;
    uint32_t nslabs, cap_slabs;
};
extern unsigned g_b2tq_slabs_live;
extern uint64_t g_b2tq_live_bytes, g_b2ts_used, g_b2ts_gpu;
extern mtl_b2tq *g_b2tq_cur_tab;
extern const uint8_t *g_b2tq_cur_base;
uint64_t b2tq_trim(uint64_t idle, unsigned *n_out);

enum { SBQ_SLAB_BYTES = 2u << 20, SBQ_SLAB_KEEP = 2, SBQ_TAB_INIT = 64, SBQ_TAB_POOL = 8, SBQ_MAX = 128u << 10, SBQ_NODE_MAX = 2u << 20, SBQ_ALIGN = 256 };
typedef struct { uint64_t serial; uint32_t mask, wr; } cs_ro_ent;
extern cs_ro_ent *g_cs_ro;
extern uint32_t g_cs_ro_cap;
void mtl_cs_sb_learn(uint64_t serial, uint32_t mask, uint32_t wr);
void mtl_cs_ro_learn(uint64_t serial, uint32_t mask);

typedef struct sbq_slab {
    struct sbq_slab *pool_next;
    uint8_t *cpu;
    uint64_t gpu, fence;
    void *buf;     // (__bridge_retained void *)id<MTLBuffer>
    size_t len, used;
    unsigned refs;
} sbq_slab;
typedef struct {
    uint64_t addr, gpu;
    uint8_t *cpu;
    void *buf;     // unretained (__bridge void *)id<MTLBuffer>
    uint32_t len, copy_len, gen;
} sbq_slot;
struct mtl_sbq {
    struct mtl_sbq *active_next, *free_next;
    uint64_t done, plo, phi;
    uint32_t pflags, gen, cap, n;
    size_t sb_bytes;
    uint8_t plo_sparse;
    sbq_slot *slot;
    sbq_slab *cur_slab;
    sbq_slab **slabs;
    uint32_t nslabs, cap_slabs;
};
extern unsigned g_sbq_slabs_live;
extern uint64_t g_sbq_live_bytes, g_sbq_slabs_made, g_sbq_used, g_sbq_gpu;
extern mtl_sbq *g_sbq_cur_tab;
uint64_t sbq_trim(uint64_t idle, unsigned *n_out);

// ---- Per-frame scratch arenas and geometry private scratch ----

typedef struct { size_t off; uint8_t *cpu; uint64_t gpu; } arena_at;

@interface NvArena : NSObject { @public id<MTLBuffer> buf; uint8_t *cpu; uint64_t gpu, fence; size_t used, len; } @end

enum { ARENA_KEEP = 32 << 20, ARENA_IDLE = 600, ARENA_KEEP_BLOCKS = 4 };
extern NSMutableArray<NvArena *> *g_arenas;
extern NvArena *g_cur_arena;
extern NSMutableArray<NvArena *> *g_sub_arenas;
extern NvArena *g_arena_next;
extern uint64_t g_arena_epoch;
extern _Atomic uint64_t g_arena_made, g_arena_live, g_arena_live_bytes, g_arena_freed, g_arena_freed_bytes;
extern uint64_t g_gb_made;
extern _Atomic uint64_t g_gb_live_bytes;

int arena_share_on(void);
int arena_trim_on(void);
NvArena *arena_new(size_t minimum);
unsigned arena_trim(uint64_t idle);
arena_at arena_take_slow(size_t n, __unsafe_unretained id<MTLBuffer> *buf);

static inline __attribute__((always_inline)) arena_at arena_take_u(size_t n, __unsafe_unretained id<MTLBuffer> *buf) {
    n = (n + 255) & ~(size_t)255;
    __unsafe_unretained NvArena *a = g_cur_arena;
    if (__builtin_expect(!a || a->used + n > a->len, 0)) return arena_take_slow(n, buf);
    size_t off = a->used; a->used += n; *buf = a->buf;   // g_cur_arena holds it: no retain and release on every allocation
    return (arena_at){off, a->cpu + off, a->gpu + off};
}
static inline arena_at arena_sub_take(size_t n, __unsafe_unretained id<MTLBuffer> *buf) { return arena_take_u(n, buf); }
static inline arena_at arena_take(size_t n, __strong id<MTLBuffer> *buf) {
    __unsafe_unretained id<MTLBuffer> b;
    arena_at r = arena_take_u(n, &b);
    *buf = b;
    return r;
}
static inline size_t arena_alloc(size_t n, __strong id<MTLBuffer> *buf) { return arena_take(n, buf).off; }

void geo_big_reset(void);
int geo_big_fits(uint64_t n);
uint64_t geo_big_take(uint64_t n);
uint64_t geo_big_trim(uint64_t idle, unsigned *n_out);
void geo_big_commit(uint64_t fence);
