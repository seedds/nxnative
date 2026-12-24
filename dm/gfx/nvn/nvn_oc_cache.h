#ifndef DM_NVN_OC_CACHE_H
#define DM_NVN_OC_CACHE_H

#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdlib.h>
#include <stdatomic.h>
#ifdef __APPLE__
#include <os/lock.h>
#else
#include <pthread.h>
#endif
#include "nvn_obj.h"

#define OC_TPL_CAP    65536u
#define OC_FLAT_SETS  4096u
#define OC_FLAT_SMASK (OC_FLAT_SETS - 1u)
#define OC_FLAT_WAYS  4u
#define OC_ARENA_SZ   (24u * 1024u * 1024u)
#define OC_MAX_OPS    64u

enum {
    OC_OP_UBO_SMALL = 1,
    OC_OP_UBO,
    OC_OP_SSBO,
    OC_OP_TEX1,
    OC_OP_VBUF1,
    OC_OP_VATTR,
    OC_OP_VSTREAM,
    OC_OP_STATE,
    OC_OP_DRAW_IDX,
    OC_OP_DRAW,
    OC_OP_MULTI_DRAW,
    OC_OP_RAW_STATE,
};

typedef struct {
    uint8_t  kind;
    uint8_t  u8a;   // stage / slot / raw op
    uint8_t  u8b;   // index / slot
    uint8_t  u8c;   // extra flags
    uint32_t u32a;  // size / arena_off
    uint64_t u64a;  // addr / handle / hash
    uint64_t u64b;  // size / extra
} oc_op_t;

typedef struct {
    uint64_t addr, size;
} oc_ubq_t;

typedef struct {
    uint32_t ops_off, ops_n;
    uint32_t ubq_off, ubq_n;
    uint32_t css_off, css_n;
    uint8_t  has_draw;
    uint8_t  _pad[3];
    _Atomic uint32_t ready;
} oc_tpl_t;

typedef struct {
    uint32_t tpl_id;
    uint32_t magic;
} oc_ref_t;

#define OC_REF_MAGIC 0x4F434331u

extern _Atomic int g_oc_active;
extern oc_tpl_t *g_oc_tpls;
extern uint8_t  *g_oc_arena;
extern _Atomic uint64_t g_oc_hits, g_oc_misses, g_oc_compiled, g_oc_execs, g_oc_vattr_skip, g_oc_vstream_skip;
extern _Atomic uint64_t g_oc_t2_hits, g_oc_t2_cap, g_oc_t2_mgen, g_oc_t2_mbind, g_oc_t2_munsup;
extern _Atomic uint64_t g_oc_t2_mg_reg, g_oc_t2_mg_ser, g_oc_t2_mg_pool, g_oc_t2_mg_vbuf, g_oc_t2_mg_psnap, g_oc_t2_mg_oth;
extern _Atomic uint64_t g_oc_t2_u_cbonly, g_oc_t2_u_hu, g_oc_t2_u_sblen, g_oc_t2_u_kind, g_oc_t2_u_oth;

static inline int oc_cache_allowed(void) {
    static int allowed = -1;
    if (__builtin_expect(allowed < 0, 0)) {
        const char *pd = getenv("DM_NVN_PASSDUMP");
        const char *cap = getenv("DM_NVN_CAPTURE");
        allowed = (!(pd && *pd) && !(cap && *cap)) ? 1 : 0;
    }
    return allowed;
}

static inline int oc_cache_on(void) {
    if (__builtin_expect(!atomic_load_explicit(&g_oc_active, memory_order_acquire), 1)) return 0;
    return oc_cache_allowed();
}

static inline const oc_tpl_t *oc_tpl_get(uint32_t id) {
    if (__builtin_expect(!g_oc_tpls || id >= OC_TPL_CAP, 0)) return NULL;
    const oc_tpl_t *t = &g_oc_tpls[id];
    if (__builtin_expect(atomic_load_explicit(&t->ready, memory_order_acquire) == 0, 0)) return NULL;
    return t;
}

static inline int oc_tpl_has_draw_ref(const void *a, uint32_t size) {
    if (size != 16) return 0;
    oc_ref_t r; memcpy(&r, a, sizeof r);
    if (r.magic != OC_REF_MAGIC) return 0;
    const oc_tpl_t *t = oc_tpl_get(r.tpl_id);
    return t ? t->has_draw : 0;
}

#endif // DM_NVN_OC_CACHE_H

#if defined(OC_CACHE_IMPL) && !defined(DM_NVN_OC_CACHE_IMPL_DONE)
#define DM_NVN_OC_CACHE_IMPL_DONE

#ifndef DM_NVN_OC_CACHE_GLOBALS_DEFINED
#define DM_NVN_OC_CACHE_GLOBALS_DEFINED
_Atomic int g_oc_active = 0;
oc_tpl_t *g_oc_tpls = NULL;
uint8_t  *g_oc_arena = NULL;
_Atomic uint64_t g_oc_hits, g_oc_misses, g_oc_compiled, g_oc_execs, g_oc_vattr_skip, g_oc_vstream_skip;
_Atomic uint64_t g_oc_t2_hits, g_oc_t2_cap, g_oc_t2_mgen, g_oc_t2_mbind, g_oc_t2_munsup;
_Atomic uint64_t g_oc_t2_mg_reg, g_oc_t2_mg_ser, g_oc_t2_mg_pool, g_oc_t2_mg_vbuf, g_oc_t2_mg_psnap, g_oc_t2_mg_oth;
_Atomic uint64_t g_oc_t2_u_cbonly, g_oc_t2_u_hu, g_oc_t2_u_sblen, g_oc_t2_u_kind, g_oc_t2_u_oth;
#endif

#define OC_PG_CAP    65536u
#define OC_PG_MASK   (OC_PG_CAP - 1u)
#define OC_SEEN_CAP  16384u
#define OC_SEEN_MASK (OC_SEEN_CAP - 1u)

typedef struct {
    uint64_t  ptr_len;  // (uintptr_t)p | ((uint64_t)len << 48)
    uint32_t  tpl_id;
    uint32_t  pg_gen;
} oc_flat_slot_t;       // 16 bytes: 4 ways = 1 exact 64-byte cache line

typedef struct __attribute__((aligned(64))) {
    oc_flat_slot_t w[OC_FLAT_WAYS];
} oc_flat_set_t;

static oc_flat_set_t    *g_oc_flat = NULL;       // 4096 * 64B = 256 KB
static uint8_t          *g_oc_flat_rr = NULL;    // 4 KB round-robin victim cursor
static uint64_t         *g_oc_seen = NULL;       // 128 KB 2-stage admission filter
static _Atomic uint32_t *g_oc_pg_gen = NULL;     // 65536 * 4B = 256 KB (256 MB non-aliasing window)
static _Atomic uint32_t  g_oc_glob_gen = 1;
static uint32_t          g_oc_tpl_next = 0;
static uint32_t          g_oc_arena_next = 0;

#ifdef __APPLE__
static os_unfair_lock g_oc_mu = OS_UNFAIR_LOCK_INIT;
static inline void oc_lock(void)   { os_unfair_lock_lock(&g_oc_mu); }
static inline void oc_unlock(void) { os_unfair_lock_unlock(&g_oc_mu); }
#else
static pthread_mutex_t g_oc_mu = PTHREAD_MUTEX_INITIALIZER;
static inline void oc_lock(void)   { pthread_mutex_lock(&g_oc_mu); }
static inline void oc_unlock(void) { pthread_mutex_unlock(&g_oc_mu); }
#endif

static void oc_activate_slow(void) {
    if (!oc_cache_allowed()) return;
    oc_lock();
    if (!atomic_load_explicit(&g_oc_active, memory_order_relaxed)) {
        oc_tpl_t *tpls = calloc(OC_TPL_CAP, sizeof *tpls);
        uint8_t *arena = calloc(OC_ARENA_SZ, 1);
        oc_flat_set_t *flat = calloc(OC_FLAT_SETS, sizeof *flat);
        uint8_t *rr = calloc(OC_FLAT_SETS, 1);
        uint64_t *seen = calloc(OC_SEEN_CAP, sizeof *seen);
        _Atomic uint32_t *pg = calloc(OC_PG_CAP, sizeof *pg);
        if (tpls && arena && flat && rr && seen && pg) {
            g_oc_tpls = tpls;
            g_oc_arena = arena;
            g_oc_flat = flat;
            g_oc_flat_rr = rr;
            g_oc_seen = seen;
            g_oc_pg_gen = pg;
            atomic_store_explicit(&g_oc_active, 1, memory_order_release);
        } else {
            free(tpls); free(arena); free(flat); free(rr); free(seen); free(pg);
        }
    }
    oc_unlock();
}

static inline void oc_activate(void) {
    if (__builtin_expect(!atomic_load_explicit(&g_oc_active, memory_order_acquire), 0)) {
        oc_activate_slow();
    }
}

static inline int oc_seen_before_locked(const uint8_t *p, size_t len) {
    uintptr_t key = (uintptr_t)p;
    uint64_t tag = (uint64_t)key | ((uint64_t)len << 48);
    uint32_t idx = (uint32_t)((key >> 3) * 2654435761u) & OC_SEEN_MASK;
    if (g_oc_seen[idx] == tag) return 1;
    g_oc_seen[idx] = tag;
    return 0;
}

static inline uint32_t oc_pg_stamp(uintptr_t key, size_t len) {
    uint32_t gg = atomic_load_explicit(&g_oc_glob_gen, memory_order_acquire);
    uintptr_t p0 = key >> 12;
    uintptr_t p1 = (key + len - 1u) >> 12;
    uint32_t g0 = atomic_load_explicit(&g_oc_pg_gen[p0 & OC_PG_MASK], memory_order_acquire);
    if (__builtin_expect(p0 == p1, 1)) return g0 ^ gg;
    uint32_t g1 = atomic_load_explicit(&g_oc_pg_gen[p1 & OC_PG_MASK], memory_order_acquire);
    return g0 ^ (g1 * 2654435761u) ^ gg;
}

static inline void oc_invalidate_range(const void *p, size_t len) {
    if (__builtin_expect(!atomic_load_explicit(&g_oc_active, memory_order_acquire), 1)) return;
    if (!p || !len) return;
    uintptr_t lo = (uintptr_t)p >> 12;
    uintptr_t hi = ((uintptr_t)p + len - 1u) >> 12;
    if (hi - lo > 4096u) {
        atomic_fetch_add_explicit(&g_oc_glob_gen, 1u, memory_order_release);
        return;
    }
    for (uintptr_t pg = lo; pg <= hi; pg++) {
        atomic_fetch_add_explicit(&g_oc_pg_gen[pg & OC_PG_MASK], 1u, memory_order_release);
    }
}

static inline uint32_t oc_arena_alloc_locked(size_t sz) {
    size_t a = (sz + 7u) & ~7u;
    if (g_oc_arena_next + a > OC_ARENA_SZ) return ~0u;
    uint32_t off = g_oc_arena_next;
    g_oc_arena_next += (uint32_t)a;
    return off;
}

static inline int oc_op_clean(uint32_t op) {
    switch (op) {
        case OP_BIND_UBO_SMALL: case OP_BIND_UBO: case OP_BIND_SSBO:
        case OP_BIND_TEX1: case OP_BIND_TEX: case OP_BIND_SAMP: case OP_BIND_IMG:
        case OP_BIND_VBUF1: case OP_BIND_VBUF: case OP_BIND_VATTR: case OP_BIND_VSTREAM:
        case OP_BIND_STATE: case OP_DRAW_IDX: case OP_DRAW: case OP_MULTI_DRAW:
        case OP_SCISSOR: case OP_VIEWPORTS: case OP_DEPTH_RANGE: case OP_STENCIL:
        case OP_POLY_OFFSET: case OP_DEPTH_CLAMP: case OP_DEPTH_BOUNDS:
        case OP_PATCH_SIZE: case OP_LINE_WIDTH: case OP_VP_SWIZZLE:
        case OP_BLEND_COLOR: case OP_ALPHA_REF: case OP_PUSH_CONST:
        case OP_COPY_STRIDE: case OP_PRIM_RESTART: case OP_RAST_DISCARD:
            return 1;
        default:
            return 0;
    }
}

static inline int oc_flat_lookup(const uint8_t *p, size_t len, uint32_t *out_tpl_id) {
    uintptr_t key = (uintptr_t)p;
    uint64_t pl = (uint64_t)key | ((uint64_t)len << 48);
    uint32_t set_idx = (uint32_t)((key >> 3) * 2654435761u) & OC_FLAT_SMASK;
    int hit = 0;
    oc_lock();
    const oc_flat_slot_t *w = g_oc_flat[set_idx].w;
    for (uint32_t s = 0; s < OC_FLAT_WAYS; s++) {
        if (w[s].ptr_len == pl) {
            if (__builtin_expect(w[s].pg_gen == oc_pg_stamp(key, len), 1)) {
                *out_tpl_id = w[s].tpl_id;
                hit = 1;
            }
            break;
        }
    }
    oc_unlock();
    return hit;
}

static inline void oc_flat_insert_locked(const uint8_t *p, size_t len, uint32_t tpl_id, uint32_t stamp) {
    uintptr_t key = (uintptr_t)p;
    uint64_t pl = (uint64_t)key | ((uint64_t)len << 48);
    uint32_t set_idx = (uint32_t)((key >> 3) * 2654435761u) & OC_FLAT_SMASK;
    oc_flat_slot_t *w = g_oc_flat[set_idx].w;
    for (uint32_t s = 0; s < OC_FLAT_WAYS; s++) {
        if (!w[s].ptr_len || (w[s].ptr_len & 0xffffffffffffull) == (uint64_t)key) {
            w[s].ptr_len = pl; w[s].tpl_id = tpl_id; w[s].pg_gen = stamp;
            return;
        }
    }
    uint32_t vic = g_oc_flat_rr[set_idx]++ & (OC_FLAT_WAYS - 1u);
    w[vic].ptr_len = pl; w[vic].tpl_id = tpl_id; w[vic].pg_gen = stamp;
}

static void oc_tpl_compile(const uint8_t *raw_p, size_t raw_len, const uint8_t *canon, size_t canon_len) {
    if (canon_len < 8) return;
    oc_lock();
    if (g_oc_tpl_next >= OC_TPL_CAP || !oc_seen_before_locked(raw_p, raw_len)) {
        oc_unlock();
        return;
    }
    uint32_t stamp_pre = oc_pg_stamp((uintptr_t)raw_p, raw_len);
    oc_op_t ops[OC_MAX_OPS];
    oc_ubq_t ubqs[OC_MAX_OPS];
    p_bind_buf css[OC_MAX_OPS];
    uint32_t n_ops = 0, n_ubq = 0, n_css = 0;
    uint8_t has_draw = 0;
    uint32_t arena_mark = g_oc_arena_next;

    for (size_t off = 0; off + 8 <= canon_len; ) {
        op_hdr h; memcpy(&h, canon + off, 8);
        if (h.size < 8 || off + h.size > canon_len || !oc_op_clean(h.op) || n_ops >= OC_MAX_OPS) {
            g_oc_arena_next = arena_mark;
            oc_unlock();
            return;
        }
        const uint8_t *a = canon + off + 8;
        oc_op_t *op = &ops[n_ops++];
        memset(op, 0, sizeof *op);
        switch (h.op) {
            case OP_BIND_UBO_SMALL: {
                p_bind_ubo_small b; memcpy(&b, a, sizeof b);
                if (b.stage >= NVN_RESOURCE_STAGES || b.index >= 16) { g_oc_arena_next = arena_mark; oc_unlock(); return; }
                op->kind = OC_OP_UBO_SMALL; op->u8a = (uint8_t)b.stage; op->u8b = (uint8_t)b.index;
                op->u32a = b.size; op->u64a = b.addr;
                if (b.addr && b.size && b.size <= 4096) ubqs[n_ubq++] = (oc_ubq_t){b.addr, (uint64_t)b.size};
                break;
            }
            case OP_BIND_UBO: {
                p_bind_buf b; memcpy(&b, a, sizeof b);
                if ((unsigned)b.stage >= NVN_RESOURCE_STAGES || (unsigned)b.index >= 16) { g_oc_arena_next = arena_mark; oc_unlock(); return; }
                op->kind = OC_OP_UBO; op->u8a = (uint8_t)b.stage; op->u8b = (uint8_t)b.index;
                op->u64a = b.addr; op->u64b = b.size;
                if (b.addr && b.size && b.size <= 4096) ubqs[n_ubq++] = (oc_ubq_t){b.addr, b.size};
                break;
            }
            case OP_BIND_SSBO: {
                p_bind_buf b; memcpy(&b, a, sizeof b);
                if ((unsigned)b.stage >= NVN_RESOURCE_STAGES || (unsigned)b.index >= 16) { g_oc_arena_next = arena_mark; oc_unlock(); return; }
                op->kind = OC_OP_SSBO; op->u8a = (uint8_t)b.stage; op->u8b = (uint8_t)b.index;
                op->u64a = b.addr; op->u64b = b.size;
                if (b.stage == 5) css[n_css++] = b;
                break;
            }
            case OP_BIND_TEX1: {
                p_bind_tex1 b; memcpy(&b, a, sizeof b);
                if ((unsigned)b.stage >= NVN_RESOURCE_STAGES || (unsigned)b.slot >= 256) { g_oc_arena_next = arena_mark; oc_unlock(); return; }
                op->kind = OC_OP_TEX1; op->u8a = (uint8_t)b.stage; op->u8b = (uint8_t)b.slot;
                op->u64a = (uint32_t)b.h;
                break;
            }
            case OP_BIND_VBUF1: {
                p_bind_vbuf1 b; memcpy(&b, a, sizeof b);
                if (b.index >= 16) { g_oc_arena_next = arena_mark; oc_unlock(); return; }
                op->kind = OC_OP_VBUF1; op->u8a = (uint8_t)b.index; op->u32a = b.size; op->u64a = b.addr;
                break;
            }
            case OP_BIND_VATTR: {
                uint32_t ao = oc_arena_alloc_locked(h.size - 8);
                if (ao == ~0u) { g_oc_arena_next = arena_mark; oc_unlock(); return; }
                memcpy(g_oc_arena + ao, a, h.size - 8);
                const p_bind_vattr *b = (const p_bind_vattr *)(g_oc_arena + ao);
                uint64_t vh = 14695981039346656037ull ^ (uint64_t)b->n;
                for (int i = 0; i < b->n && i < 32; i++) { vh ^= b->st[i]; vh *= 1099511628211ull; }
                op->kind = OC_OP_VATTR; op->u32a = ao; op->u64a = vh;
                break;
            }
            case OP_BIND_VSTREAM: {
                uint32_t ao = oc_arena_alloc_locked(h.size - 8);
                if (ao == ~0u) { g_oc_arena_next = arena_mark; oc_unlock(); return; }
                memcpy(g_oc_arena + ao, a, h.size - 8);
                const p_bind_vstream *b = (const p_bind_vstream *)(g_oc_arena + ao);
                uint64_t vh = 14695981039346656037ull ^ (uint64_t)b->n;
                for (int i = 0; i < b->n && i < 16; i++) {
                    vh ^= ((uint64_t)b->st[i].stride | ((uint64_t)b->st[i].divisor << 32));
                    vh *= 1099511628211ull;
                }
                op->kind = OC_OP_VSTREAM; op->u32a = ao; op->u64a = vh;
                break;
            }
            case OP_BIND_STATE: {
                uint32_t ao = oc_arena_alloc_locked(h.size - 8);
                if (ao == ~0u) { g_oc_arena_next = arena_mark; oc_unlock(); return; }
                memcpy(g_oc_arena + ao, a, h.size - 8);
                op->kind = OC_OP_STATE; op->u32a = ao;
                break;
            }
            case OP_DRAW_IDX: {
                uint32_t ao = oc_arena_alloc_locked(h.size - 8);
                if (ao == ~0u) { g_oc_arena_next = arena_mark; oc_unlock(); return; }
                memcpy(g_oc_arena + ao, a, h.size - 8);
                op->kind = OC_OP_DRAW_IDX; op->u32a = ao; op->u64a = h.size;
                has_draw = 1;
                break;
            }
            case OP_DRAW: {
                uint32_t ao = oc_arena_alloc_locked(h.size - 8);
                if (ao == ~0u) { g_oc_arena_next = arena_mark; oc_unlock(); return; }
                memcpy(g_oc_arena + ao, a, h.size - 8);
                op->kind = OC_OP_DRAW; op->u32a = ao; op->u64a = h.size;
                has_draw = 1;
                break;
            }
            case OP_MULTI_DRAW: {
                uint32_t ao = oc_arena_alloc_locked(h.size - 8);
                if (ao == ~0u) { g_oc_arena_next = arena_mark; oc_unlock(); return; }
                memcpy(g_oc_arena + ao, a, h.size - 8);
                op->kind = OC_OP_MULTI_DRAW; op->u32a = ao;
                has_draw = 1;
                break;
            }
            default: {
                // Reject deferred texture/sampler/image binds so we never cache stale deferred handles
                if ((h.op == OP_BIND_TEX || h.op == OP_BIND_SAMP || h.op == OP_BIND_IMG) && h.size >= 8 + 16) {
                    int32_t defer = 0; memcpy(&defer, a + 12, 4);
                    if (defer) { g_oc_arena_next = arena_mark; oc_unlock(); return; }
                }
                uint32_t ao = oc_arena_alloc_locked(h.size - 8);
                if (ao == ~0u) { g_oc_arena_next = arena_mark; oc_unlock(); return; }
                memcpy(g_oc_arena + ao, a, h.size - 8);
                op->kind = OC_OP_RAW_STATE; op->u8a = (uint8_t)h.op; op->u32a = ao;
                break;
            }
        }
        off += h.size;
    }

    uint32_t ops_off = oc_arena_alloc_locked(n_ops * sizeof(oc_op_t));
    uint32_t ubq_off = n_ubq ? oc_arena_alloc_locked(n_ubq * sizeof(oc_ubq_t)) : 0;
    uint32_t css_off = n_css ? oc_arena_alloc_locked(n_css * sizeof(p_bind_buf)) : 0;
    if (ops_off == ~0u || (n_ubq && ubq_off == ~0u) || (n_css && css_off == ~0u)) {
        g_oc_arena_next = arena_mark;
        oc_unlock();
        return;
    }
    memcpy(g_oc_arena + ops_off, ops, n_ops * sizeof(oc_op_t));
    if (n_ubq) memcpy(g_oc_arena + ubq_off, ubqs, n_ubq * sizeof(oc_ubq_t));
    if (n_css) memcpy(g_oc_arena + css_off, css, n_css * sizeof(p_bind_buf));

    uint32_t id = g_oc_tpl_next++;
    oc_tpl_t *t = &g_oc_tpls[id];
    t->ops_off = ops_off; t->ops_n = n_ops;
    t->ubq_off = ubq_off; t->ubq_n = n_ubq;
    t->css_off = css_off; t->css_n = n_css;
    t->has_draw = has_draw;
    atomic_store_explicit(&t->ready, 1u, memory_order_release);
    oc_flat_insert_locked(raw_p, raw_len, id, stamp_pre);
    oc_unlock();
    atomic_fetch_add_explicit(&g_oc_compiled, 1, memory_order_relaxed);
}

#elif defined(OC_CACHE_MTL_WEAK) && !defined(DM_NVN_OC_CACHE_GLOBALS_DEFINED)
#define DM_NVN_OC_CACHE_GLOBALS_DEFINED

__attribute__((weak)) _Atomic int g_oc_active = 0;
__attribute__((weak)) oc_tpl_t *g_oc_tpls = NULL;
__attribute__((weak)) uint8_t  *g_oc_arena = NULL;
__attribute__((weak)) _Atomic uint64_t g_oc_hits, g_oc_misses, g_oc_compiled, g_oc_execs, g_oc_vattr_skip, g_oc_vstream_skip;
__attribute__((weak)) _Atomic uint64_t g_oc_t2_hits, g_oc_t2_cap, g_oc_t2_mgen, g_oc_t2_mbind, g_oc_t2_munsup;
__attribute__((weak)) _Atomic uint64_t g_oc_t2_mg_reg, g_oc_t2_mg_ser, g_oc_t2_mg_pool, g_oc_t2_mg_vbuf, g_oc_t2_mg_psnap, g_oc_t2_mg_oth;
__attribute__((weak)) _Atomic uint64_t g_oc_t2_u_cbonly, g_oc_t2_u_hu, g_oc_t2_u_sblen, g_oc_t2_u_kind, g_oc_t2_u_oth;

#endif // OC_CACHE_IMPL
