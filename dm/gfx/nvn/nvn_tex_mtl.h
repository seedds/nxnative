// Layer 2: Metal texture metadata, format/pixel helpers, packaged texture edge snapshots & spare recycling,
// GPU-written storage spans (gws), CPU-written texture tracking, placement sparse textures (NvSparse),
// movie staging (NvMovieSlot), and write-through subregion updates (NvWtSlab).
// Depends only on Layer 0 (nvn_device.h), Layer 1 (nvn_owner.h, nvn_mem.h), and pure texture/ABI helpers.
// Higher-layer callbacks (upload batch staging, descriptor view-cache teardown, replay hazards/aliases)
// are injected downward via nvn_tex_set_runtime_hooks().
#pragma once
#import <Metal/Metal.h>
#import <Foundation/Foundation.h>
#include <os/lock.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#import "nvn_device.h"
#import "nvn_owner.h"
#import "nvn_mem.h"
#include "nvn_mtl.h"
#include "nvn_obj.h"
#include "nvn_hmap.h"
#include "nvn_tex.h"

// Downward hooks from Layers 3-4 (registered at startup by nvn_mtl.m; optional for standalone tests).
typedef struct {
    uint64_t (*sub_serial)(void);
    int (*on_sub_thread)(void);
    int (*in_pool_walk)(void);
    uint32_t (*tu_now)(void);
    void (*vc_set_free)(void *p);
    MTLTextureDescriptor *(*tex_desc)(const tex_t *t, int packaged);
    int (*img_pool_writable_format)(MTLPixelFormat pf, int target);
    int (*tex_cpu_wait)(const tex_t *t);
    int (*gpu_write_pending_range)(uint64_t lo, uint64_t len);
    void (*gpu_write_wait_tex)(const tex_t *t);
    int (*pkg_edge_gpu_busy)(const tex_t *t, uint64_t lo, uint64_t hi);
    int (*alias_shared)(const tex_t *t);
    int (*linear_fit_exact)(const tex_t *t);
    void (*up_begin)(void);
    void (*up_flush_if_idle)(void);
    void (*up_blit_at)(id<MTLBuffer> src, size_t off, size_t row, size_t image, MTLSize size,
                       id<MTLTexture> dst, NSUInteger slice, NSUInteger level, MTLOrigin origin, int bar);
    void (*up_keep_obj)(id obj, int is_view);
    void (*up_track_tex)(id<MTLTexture> tex, uint64_t bytes, uint64_t ns);
    int (*up_lost_take)(id tex);
    uint64_t (*up_lost_gen)(void);
    id<MTLTexture> (*pkg_upload)(const tex_t *t, uint64_t *stamp, id<MTLTexture> reuse,
                                 MTLTextureUsage keep, id<MTLTexture> prev, const void *span,
                                 uint64_t since, unsigned *taken);
    void (*wt_post_upload)(const tex_t *t, id<MTLTexture> mt);
    void (*queue_block)(void (^blk)(void));
} nvn_tex_hooks;
void nvn_tex_set_runtime_hooks(const nvn_tex_hooks *hooks);

// External helpers from hle_nvn.c (linked in host and NVN tests; stubbed in standalone t_tex_mtl).
int nvn_flushed(const void *p, uint64_t n);
int nvn_sparse_pool(const void *pool);
uint64_t nvn_sparse_gen(void);
uint64_t nvn_sparse_shadow_gen(void);
int nvn_sparse_shadow_since(const void *pool, uint64_t a, uint64_t n, uint64_t stamp);
int nvn_sparse_pages(const void *pool, uint64_t a, uint64_t n, const uint8_t **out);
int nvn_sparse_dirty_info(const void *pool, uint64_t a, uint64_t n, uint64_t gen, uint64_t stamp, uint32_t out[5]);
int nvn_sparse_mapped(const void *pool, uint64_t a, uint64_t n);
uint64_t nvn_sparse_copy(const void *pool, void *dst, uint64_t a, uint64_t n);
int nvn_sparse_tile_state(const void *pool, uint64_t a, uint64_t n, uint64_t gen, uint64_t stamp);
const uint8_t *nvn_sparse_tile_phys(const void *pool, uint64_t a);
uint64_t nvn_sparse_log_seq(const void *pool);
int nvn_sparse_log_read(const void *pool, uint64_t *seq, uint64_t (*out)[2], int max);
void nvn_sparse_protect_tile(const void *pool, uint64_t a, uint64_t n);

// Testable allocator hooks for packaged-texture edge snapshots (NULL restores malloc/free).
void nvn_tex_set_edge_alloc(void *(*alloc_fn)(size_t), void (*free_fn)(void *));

// ---------- Texture conformance, formats, pixel/row helpers ----------
BOOL obj_is_tex(id object);
int fmt_compressed(int f);
int fmt_depth(int f);
MTLPixelFormat pf_srgb_linear(MTLPixelFormat pf);
int pf_is_srgb_pair(MTLPixelFormat a, MTLPixelFormat b);
int tex_need_pfv(MTLPixelFormat base, MTLPixelFormat view);
size_t mtl_pf_bytes(MTLPixelFormat pf);
id<MTLBuffer> zero_buf(size_t need);

static inline int pf_r32i(MTLPixelFormat pf) { return pf == MTLPixelFormatR32Uint || pf == MTLPixelFormatR32Sint; }
int dev_atomic64(void);
static inline int pf_atomic(MTLPixelFormat pf) { return pf_r32i(pf) || (pf == MTLPixelFormatRG32Uint && dev_atomic64()); }

enum { IMAGE_NOT_SHARED = NVN_TEXTURE_FLAGS_DISPLAY | NVN_TEXTURE_FLAGS_VIDEO_DECODE | NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET | NVN_TEXTURE_FLAGS_SPARSE };
int image_shape(const tex_t *t);
int family_shape(const tex_t *t);
int pair_shape(const tex_t *t);
int pair_of(const nvn_texdesc *a, const nvn_texdesc *b);
MTLTextureUsage tbuf_usage(MTLPixelFormat pf);

typedef enum {
    TEX_META_GPU_ONLY = 0,      // GPU-only texture (render target, depth/stencil, shader-written; never filled from guest storage)
    TEX_META_INIT_FILL = 1,     // GPU texture initialized once from guest storage (tex_init_fill)
    TEX_META_PACKAGED = 2,      // Packaged / CPU-written / sparse-uploaded NvPkg texture (pkg_upload_ / movie_upload_slot)
    TEX_META_SPARSE_PLACED = 3, // Placement sparse texture (NvSparse; tile backing lives in g_sp_heaps)
    TEX_META_LINEAR = 4,        // Zero-copy linear view over a pool buffer (tex_linear)
    TEX_META_BUFFER = 5,        // Zero-copy buffer texture view over a pool buffer (tex_buffer)
} tex_meta_kind;
@interface NvTexMeta : NSObject { @public uintptr_t mem; uint64_t guest_bytes; uint32_t pool_flags, nvn_format; uint8_t kind, has_layout, sparse_pool, sparse_gpu; } @end
extern char g_tex_meta_key;
void tex_meta_set(id<MTLTexture> mt, const tex_t *t, tex_meta_kind kind, int sparse_gpu);
int tex_2d_size_exceeds_limit(const tex_t *t);
uint32_t gpu_samples(uint32_t n);

enum { PFV_LATCH_MAX = 32 };
extern _Atomic uint32_t g_pfv_latch_key[PFV_LATCH_MAX];
extern _Atomic uint32_t g_pfv_latch_n;
static inline uint32_t pfv_latch_pack(MTLPixelFormat pf, MTLTextureType tt) {
    return ((uint32_t)pf & 0xffffu) | (((uint32_t)tt & 0xffu) << 16) | (1u << 31);
}
static inline int pfv_latched(MTLPixelFormat pf, MTLTextureType tt) {
    uint32_t n = atomic_load_explicit(&g_pfv_latch_n, memory_order_acquire);
    if (__builtin_expect(!n, 1)) return 0;
    uint32_t k = pfv_latch_pack(pf, tt);
    for (uint32_t i = 0; i < n; i++) if (atomic_load_explicit(&g_pfv_latch_key[i], memory_order_relaxed) == k) return 1;
    return 0;
}
void pfv_latch_add(MTLPixelFormat pf, MTLTextureType tt);

static inline void tex_lsize(const tex_t *t, unsigned l, uint32_t *w, uint32_t *h, uint32_t *z) {
    uint32_t H = t->d.target == 0 || t->d.target == 3 ? 1u : t->d.height, Z = t->d.target == 2 ? t->d.depth : 1u;
    *w = l < 32 ? MAX(t->d.width >> l, 1u) : 1u; *h = l < 32 ? MAX(H >> l, 1u) : 1u;
    if (z) *z = l < 32 ? MAX(Z >> l, 1u) : 1u;
}

int rb_packed_shift(int f);
void rb_swap_rows(uint8_t *p, size_t wb, size_t rows, size_t nz, size_t row, size_t img, int shift);
int rgb3_comp_bytes(int f);
uint32_t rgb3_alpha_bits(int f);
void rgb3_expand_rows(uint8_t *p, size_t w, size_t rows, size_t nz, size_t row, size_t img, int comp, uint32_t alpha);
void rgb3_pack_rows(uint8_t *dst, size_t drow, size_t dimg, const uint8_t *src, size_t srow, size_t simg, size_t w, size_t rows, size_t nz, int comp);
void linear_copy_row(uint8_t *dst, const uint8_t *src, size_t size, size_t off, size_t bytes);
int mem_any(const uint8_t *p, uint64_t n);
int storage_has_nonfinite(const tex_t *t, id<MTLTexture> mt, const uint8_t *storage);

static inline void *tex_mtl_result(id<MTLTexture> texture, id<MTLTexture> __strong *owned) {
    if (owned) *owned = texture;
    return (__bridge void *)texture;
}

// ---------- Packaged textures (NvPkg), edge snapshots, dirtycheck, spares, sharing ----------
typedef struct vc_set vc_set;
@class NvWtAlias;
@interface NvPkg : NSObject <NvOwnComposite> { @public id<MTLTexture> tex, spare, view, twin; vc_set *tex_views, *sample_views; uint64_t stamp, seen, hash, spare_fence, spare_t, vgen, vseen, wseen, sub, own, lost_gen, size, movie_gen; uintptr_t mem; const void *pool; uint32_t used_tu; _Atomic uint32_t hot_pos; const void *span; int fmt, sparse, vbase, part; uint8_t sp_untracked, no_pool; _Atomic uint8_t retired; uint8_t hot_edge, edge_skips[2]; uint8_t *edge[2]; uint32_t edge_n[2], stored; id ps; id<MTLBuffer> eb; uint64_t *ph, up_frame, up_sub; uint32_t nph, missed; _Atomic int wt_ok; _Atomic uint64_t wt_gen, wt_own_gen, wt_stamp; uint64_t wt_flushed, wt_own_flushed; tex_t *wt_t; NvWtAlias *wt_alias; } @end
@interface NvPkgRef : NSObject { @public __weak NvPkg *pkg; } @end

extern nvn_hmap g_pkg_share;
extern uint64_t g_pkg_uploads, g_pkg_reuploads, g_pkg_miss, g_pkg_edge_skips;
extern _Atomic uint64_t g_pkg_edge_bytes;
extern uint64_t g_spare_idle_ns, g_spare_last;
extern _Atomic uint64_t g_spare_trimmed, g_pkg_pool_hits;

void pkg_replace_texture(NvPkg *pk, id<MTLTexture> texture);
id<MTLTexture> pkg_tex_for_fmt(NvPkg *pk, int format, int off, int owned_ok);
static inline id<MTLTexture> pkg_tex_for(NvPkg *pk, const tex_t *t, int off, int owned_ok) {
    return pkg_tex_for_fmt(pk, t ? t->d.format : 0, off, owned_ok);
}
void spare_note(NvPkg *pk);
uint64_t spare_trim(int all, unsigned *n_out);
id<MTLTexture> pkg_pool_take(MTLTextureDescriptor *d);
void pkg_pool_each(void (^fn)(id<MTLTexture> t));
void pkg_share_compact(nvn_hmap *pm);
alias_key tex_alias_key(const tex_t *t);
alias_key pkg_share_key_from(const alias_key *ak);
NvPkg *pkg_shared_locked(const tex_t *t, const alias_key *ak);
NvPkg *pkg_shared(const tex_t *t);
void pkg_share_put(const tex_t *t, NvPkg *pk);
int sparse_checked(const NvPkg *pk);
int dirtycheck(void);
uint64_t full_hash(const uint8_t *m, uint64_t n);
void pkg_hash_take(NvPkg *pk, const tex_t *t);
void pkg_miss_report(NvPkg *pk, const tex_t *t, uint64_t now);
void pkg_edges_drop(NvPkg *pk);
void pkg_edges_take(NvPkg *pk, const tex_t *t);
id<MTLBuffer> pkg_edges_gpu(NvPkg *pk, const tex_t *t, uint64_t *e0n, uint64_t *e1s, uint64_t *e1n);
int pkg_inner_written(const NvPkg *pk, const tex_t *t);
int pkg_edges_clean(NvPkg *pk, const tex_t *t);
void pkg_prot_span(const NvPkg *pk, const tex_t *t, uintptr_t *plo, uintptr_t *phi);
int pkg_hot_dirty_ranges(const NvPkg *pk, const tex_t *t, uintptr_t out[2][2]);
int pkg_hot_edges_changed(const NvPkg *pk, const tex_t *t);
void pkg_hot_edges_poll(void);
void pkg_hot_retire(NvPkg *pk);
void pkg_hot_drop_pool(const void *pool);
void reup_note(const NvPkg *pk, const tex_t *t, unsigned taken, uint64_t bytes, uint64_t ns, int used_cpu);
void sparse_view(NvPkg *pk, const tex_t *t);

// ---------- Placement sparse textures (NvSparse) ----------
#define SP_TILE 0x10000u
#define SP_HEAP_TILES 1024u
#define SP_MIN (64ull << 20)
#define SP16_PAGE 0x4000u
#define SP16_UNIT 16u
#define SP16_HEAP_UNITS 256u

struct sp_late { uint32_t slot; uint64_t fence; };
typedef struct sp_tl { uintptr_t p; uint64_t stamp; uint32_t rc; int fmt; uint8_t drawn; } sp_tl;

extern pthread_mutex_t g_sp_mu;
extern NSMutableArray *g_sp_heaps, *g_sp16_heaps;
extern uint64_t g_sp_live, g_sp_shared, g_sp16_live;
extern sp_tl *g_sp_tl;
extern size_t g_sp_ntl;
extern struct sp_late *g_sp16_late;
extern size_t g_sp16_nlate;
extern char g_sp_key;

typedef struct { uint64_t blk; uint32_t tidx; int32_t hnext; int32_t tnext; } sp_blk_ent;
@interface NvSparse : NSObject { @public
    __weak id<MTLTexture> tex; uint32_t tw, th, td, ntiled, levels, layers, per_layer, tail_at;
    uint32_t tiles_x[16], tiles_y[16], tiles_z[16], loff_t[16]; uint64_t loff[16], tail_off, layer_size;
    uint32_t *slot;
    uint32_t mtw, mth, rx, ry, mtiles_x[16], mtiles_y[16], mloff[16], ncols, col_units;
    uint8_t *mapped3d;
    uint32_t *col_slot;
    uint16_t *col_rc;
    uint64_t *nmap;
    int32_t *tile_phead;
    sp_blk_ent *pnodes;
    int32_t *pbuckets;
    uint32_t pnode_n, pnode_used, pnode_cap, pbucket_cap;
    int32_t pfree;
    uint64_t gen, stamp;
    int gpu;
    uint64_t seq;
    uint64_t sp_dlog_cur;
    uint64_t wseen, wsh_seen, wframe, wown;
    uint8_t undrawn, is3d;
} @end

sp_tl *sp_tl_of(uint32_t slot);
int sp16_slot(uint32_t *out);
void sp16_slot_free(uint32_t unit);
int sp_cmp(const void *a, const void *b);
int sp_dedup_blks(const uintptr_t *pgs, int npg, uint64_t *blks);
int sp_pidx_has_any(const NvSparse *s, const uint64_t *blks, int nblks);
NvSparse *sparse_make(const tex_t *t, int gpu, __strong id<MTLTexture> *made);
void sparse_sync_ex(NvSparse *s, const tex_t *t, int whole, const uint32_t *tiles, size_t ntiles);
static inline void sparse_sync(NvSparse *s, const tex_t *t, int whole) { sparse_sync_ex(s, t, whole, NULL, 0); }
void sparse_look(NvSparse *s, const tex_t *t);
void sparse_gpu_look(const tex_t *t, id have);
void sparse_gpu_wrote(const tex_t *t);
id<MTLTexture> sparse_gpu_make(const tex_t *t);

// ---------- GPU-written storage spans (gws) & CPU-written texture tracking ----------
static inline int linear_gpu_may_write(const tex_t *t) {
    return (t->d.flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET)) &&
           (t->d.flags & (NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET | NVN_TEXTURE_FLAGS_IMAGE));
}
int linear_storage_ok(const tex_t *t);

typedef struct { uintptr_t lo, hi; int fmt; } cpu_unc;
typedef struct { nvn_hmap live, retired, unc; } cpu_pool;
extern char g_bcrt_gpu_key;
extern os_unfair_lock g_cpu_tex_mu;
extern nvn_hmap g_cpu_pools;
extern unsigned g_cpu_tex_n;
cpu_pool *cpu_pool_get(const void *pool, int make);
void cpu_tex_drop_pool(const void *pool);
unsigned mtl_cpu_tex_count(void);

typedef struct { uintptr_t lo, hi; uint64_t stamp, seen; const void *rg; int taken; } gws_span;
extern gws_span *g_gws;
extern size_t g_ngws;
extern pthread_mutex_t g_gws_mu;
extern _Atomic uint64_t g_gws_clear_gen;
void whole_pages(uintptr_t lo, uintptr_t hi, uintptr_t *a, uintptr_t *e);
size_t gws_find(uintptr_t a);
void gws_set(uintptr_t lo, uintptr_t hi);
int gws_sliver(const gws_span *s, uintptr_t lo, uintptr_t hi);
int gws_owned(uintptr_t lo, uintptr_t hi);
void gws_drop_range(uintptr_t lo, uintptr_t hi);
void gws_drop_pool(const pool_t *p);
int tex_cpu_written(const tex_t *t);
int tex_from_storage(const tex_t *t);
int tex_unc(const tex_t *t);
int tex_storage_ok(const tex_t *t, int unc);
void cpu_unc_take(const tex_t *t);
int tex_cpu_content(const tex_t *t);
void cpu_unc_drop(void);
int tex_storage_readable(const tex_t *t);

// ---------- Movie staging (NvMovieSlot / NvMovieLease) ----------
enum { MOVIE_SLOTS = 6, MOVIE_ALIAS_MAX = 8 };
extern int g_nmovie_kept;
void movie_kept_flush(void);
void movie_tex_reinit(const tex_t *t);
void movie_tex_retire(const tex_t *t);
void movie_tex_drop_pool(const void *pool);
void movie_trim(int all);
int movie_tex_resolve(const tex_t *t, int off, id<MTLTexture> __strong *owned, void **out);
int movie_read_texels(const tex_t *t, unsigned level, unsigned layer0, const NVNcopyRegion *r, uint8_t *dst, size_t row);

// ---------- Write-through subregion updates (NvWtAlias / NvWtSlab / NvWtLease) ----------
extern _Atomic int g_wt_pending;
extern _Atomic size_t g_wt_alias_va;
@interface NvWtAlias : NSObject {
@public
    uint8_t *base, *mem;
    size_t len;
    uint64_t last_ns;
}
@end
int wt_pkg_eligible(const NvPkg *pk, const tex_t *t);
void wt_drop_pool(const void *pool);
void wt_trim(int all);
void wt_flush_pending(void);
void wt_flush_one_pkg(NvPkg *target);
