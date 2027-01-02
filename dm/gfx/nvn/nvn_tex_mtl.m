// Layer 2: Metal texture metadata, format/pixel helpers, packaged texture edge snapshots & spare recycling,
// GPU-written storage spans (gws), CPU-written texture tracking, placement sparse textures (NvSparse),
// movie staging (NvMovieSlot), and write-through subregion updates (NvWtSlab). See nvn_tex_mtl.h.
#import "nvn_tex_mtl.h"
#include <TargetConditionals.h>
#include <errno.h>
#include <mach/mach.h>
#include <objc/runtime.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#include "../../host/dm.h"
#include "../../host/game_profile.h"
#include "../tex/nvn_fmt_mtl.h"
#include "../tex/nvn_deswizzle.h"
#include "nvn_dirty.h"

#define MLOG(...) dm_log("[dm] [nvn-mtl] " __VA_ARGS__)
#define MDIE(...) do { MLOG("FATAL " __VA_ARGS__); abort(); } while (0)
static void *realloc_or_die(void *p, size_t bytes, const char *what) {
    void *grown = realloc(p, bytes);
    if (!grown) MDIE("no memory for %s (%zu bytes)", what, bytes);
    return grown;
}
static uint64_t tex_now_ns(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }

static _Atomic int g_tex_red_once[16];
#define TEX_RED_ONCE(k, ...) do { _Static_assert((k) < 16, "TEX_RED_ONCE out of range"); if (!atomic_fetch_add_explicit(&g_tex_red_once[k], 1, memory_order_relaxed)) MLOG("[RED] " __VA_ARGS__); } while (0)

// ---------- Downward runtime hooks & testable edge allocator ----------
static nvn_tex_hooks g_tex_hooks;
void nvn_tex_set_runtime_hooks(const nvn_tex_hooks *hooks) {
    if (hooks) g_tex_hooks = *hooks;
    else memset(&g_tex_hooks, 0, sizeof g_tex_hooks);
}

static void *(*g_edge_alloc_fn)(size_t);
static void (*g_edge_free_fn)(void *);
void nvn_tex_set_edge_alloc(void *(*alloc_fn)(size_t), void (*free_fn)(void *)) {
    g_edge_alloc_fn = alloc_fn;
    g_edge_free_fn = free_fn;
}
static void *edge_malloc(size_t n) { return g_edge_alloc_fn ? g_edge_alloc_fn(n) : malloc(n); }
static void edge_free(void *p) { if (g_edge_free_fn) g_edge_free_fn(p); else free(p); }
static void *edge_realloc(void *p, size_t old_n, size_t new_n) {
    if (!g_edge_alloc_fn) return realloc(p, new_n);
    void *nv = g_edge_alloc_fn(new_n);
    if (!nv) return NULL;
    if (p && old_n) memcpy(nv, p, old_n < new_n ? old_n : new_n);
    if (p) edge_free(p);
    return nv;
}

static uint64_t tx_sub_serial(void) { return g_tex_hooks.sub_serial ? g_tex_hooks.sub_serial() : 0; }
static int tx_on_sub_thread(void) { return g_tex_hooks.on_sub_thread ? g_tex_hooks.on_sub_thread() : 1; }
static int tx_in_pool_walk(void) { return g_tex_hooks.in_pool_walk ? g_tex_hooks.in_pool_walk() : 0; }
static uint32_t tx_tu_now(void) { return g_tex_hooks.tu_now ? g_tex_hooks.tu_now() : 0; }
static void tx_vc_set_free(void *p) { if (p && g_tex_hooks.vc_set_free) g_tex_hooks.vc_set_free(p); }
static MTLTextureDescriptor *tx_tex_desc(const tex_t *t, int packaged) {
    return g_tex_hooks.tex_desc ? g_tex_hooks.tex_desc(t, packaged) : nil;
}
static int tx_img_pool_writable_format(MTLPixelFormat pf, int target) {
    return g_tex_hooks.img_pool_writable_format ? g_tex_hooks.img_pool_writable_format(pf, target) : 0;
}
static void tx_tex_cpu_wait(const tex_t *t) { if (g_tex_hooks.tex_cpu_wait) (void)g_tex_hooks.tex_cpu_wait(t); }
static int tx_gpu_write_pending_range(uint64_t lo, uint64_t len) {
    return g_tex_hooks.gpu_write_pending_range ? g_tex_hooks.gpu_write_pending_range(lo, len) : 0;
}
static void tx_gpu_write_wait_tex(const tex_t *t) { if (g_tex_hooks.gpu_write_wait_tex) g_tex_hooks.gpu_write_wait_tex(t); }
static int tx_pkg_edge_gpu_busy(const tex_t *t, uint64_t lo, uint64_t hi) {
    if (g_tex_hooks.pkg_edge_gpu_busy) return g_tex_hooks.pkg_edge_gpu_busy(t, lo, hi);
    return gw_live_exact(lo, hi);
}
static int tx_alias_shared(const tex_t *t) { return g_tex_hooks.alias_shared ? g_tex_hooks.alias_shared(t) : 0; }
static int tx_linear_fit_exact(const tex_t *t) { return g_tex_hooks.linear_fit_exact ? g_tex_hooks.linear_fit_exact(t) : 0; }
static void tx_up_begin(void) { if (g_tex_hooks.up_begin) g_tex_hooks.up_begin(); }
static void tx_up_flush_if_idle(void) { if (g_tex_hooks.up_flush_if_idle) g_tex_hooks.up_flush_if_idle(); }
static void tx_up_blit_at(id<MTLBuffer> src, size_t off, size_t row, size_t image, MTLSize size,
                          id<MTLTexture> dst, NSUInteger slice, NSUInteger level, MTLOrigin origin, int bar) {
    if (g_tex_hooks.up_blit_at) g_tex_hooks.up_blit_at(src, off, row, image, size, dst, slice, level, origin, bar);
}
static void tx_up_keep_obj(id obj, int is_view) { if (obj && g_tex_hooks.up_keep_obj) g_tex_hooks.up_keep_obj(obj, is_view); }
static void tx_up_track_tex(id<MTLTexture> tex, uint64_t bytes, uint64_t ns) {
    if (g_tex_hooks.up_track_tex) g_tex_hooks.up_track_tex(tex, bytes, ns);
}
static int tx_up_lost_take(id tex) { return g_tex_hooks.up_lost_take ? g_tex_hooks.up_lost_take(tex) : 0; }
static uint64_t tx_up_lost_gen(void) { return g_tex_hooks.up_lost_gen ? g_tex_hooks.up_lost_gen() : 0; }
static id<MTLTexture> tx_pkg_upload(const tex_t *t, uint64_t *stamp, id<MTLTexture> reuse,
                                    MTLTextureUsage keep, id<MTLTexture> prev, const void *span,
                                    uint64_t since, unsigned *taken) {
    return g_tex_hooks.pkg_upload ? g_tex_hooks.pkg_upload(t, stamp, reuse, keep, prev, span, since, taken) : nil;
}
static void tx_wt_post_upload(const tex_t *t, id<MTLTexture> mt) {
    if (g_tex_hooks.wt_post_upload) g_tex_hooks.wt_post_upload(t, mt);
}
static void tx_queue_block(void (^blk)(void)) {
    if (g_tex_hooks.queue_block) g_tex_hooks.queue_block(blk);
    else if (blk) blk();
}

_Atomic int g_wt_pending;

// Texture lookups run on the submit thread and other game threads. Cache conformance for the few Metal texture and wrapper classes they see.
// Only classes and answers are kept here. The caller's reference to the object must be valid for the check.
BOOL obj_is_tex(id object) {
    if (!object) return NO;
    enum { CACHE_SIZE = 8 };
    static _Thread_local struct {
        struct { __unsafe_unretained Class cls; BOOL is_texture; } entries[CACHE_SIZE];
        unsigned next;
    } cache;
    Class cls = object_getClass(object);
    for (unsigned i = 0; i < CACHE_SIZE; i++)
        if (cache.entries[i].cls == cls) return cache.entries[i].is_texture;

    BOOL is_texture = [object conformsToProtocol:@protocol(MTLTexture)];
    unsigned slot = cache.next++ % CACHE_SIZE;
    cache.entries[slot].cls = cls;
    cache.entries[slot].is_texture = is_texture;
    return is_texture;
}


// ---------- Texture → MTLTexture ----------
int fmt_compressed(int f) { return (f >= 0x41 && f <= 0x50) || (f >= 0x79 && f <= 0x94); }
int fmt_depth(int f) { return f >= 0x31 && f <= 0x36; }
typedef struct { MTLPixelFormat a, b; } pfv_pair;
static const pfv_pair g_pfv_srgb[] = {
    {MTLPixelFormatRGBA8Unorm, MTLPixelFormatRGBA8Unorm_sRGB},
    {MTLPixelFormatBGRA8Unorm, MTLPixelFormatBGRA8Unorm_sRGB},
    {MTLPixelFormatBC1_RGBA, MTLPixelFormatBC1_RGBA_sRGB},
    {MTLPixelFormatBC2_RGBA, MTLPixelFormatBC2_RGBA_sRGB},
    {MTLPixelFormatBC3_RGBA, MTLPixelFormatBC3_RGBA_sRGB},
    {MTLPixelFormatBC7_RGBAUnorm, MTLPixelFormatBC7_RGBAUnorm_sRGB},
    {MTLPixelFormatASTC_4x4_LDR, MTLPixelFormatASTC_4x4_sRGB},
    {MTLPixelFormatASTC_5x4_LDR, MTLPixelFormatASTC_5x4_sRGB},
    {MTLPixelFormatASTC_5x5_LDR, MTLPixelFormatASTC_5x5_sRGB},
    {MTLPixelFormatASTC_6x5_LDR, MTLPixelFormatASTC_6x5_sRGB},
    {MTLPixelFormatASTC_6x6_LDR, MTLPixelFormatASTC_6x6_sRGB},
    {MTLPixelFormatASTC_8x5_LDR, MTLPixelFormatASTC_8x5_sRGB},
    {MTLPixelFormatASTC_8x6_LDR, MTLPixelFormatASTC_8x6_sRGB},
    {MTLPixelFormatASTC_8x8_LDR, MTLPixelFormatASTC_8x8_sRGB},
    {MTLPixelFormatASTC_10x5_LDR, MTLPixelFormatASTC_10x5_sRGB},
    {MTLPixelFormatASTC_10x6_LDR, MTLPixelFormatASTC_10x6_sRGB},
    {MTLPixelFormatASTC_10x8_LDR, MTLPixelFormatASTC_10x8_sRGB},
    {MTLPixelFormatASTC_10x10_LDR, MTLPixelFormatASTC_10x10_sRGB},
    {MTLPixelFormatASTC_12x10_LDR, MTLPixelFormatASTC_12x10_sRGB},
    {MTLPixelFormatASTC_12x12_LDR, MTLPixelFormatASTC_12x12_sRGB},
};
// The linear format of an sRGB one (the other half of its g_pfv_srgb pair), or MTLPixelFormatInvalid for a format that is not sRGB
MTLPixelFormat pf_srgb_linear(MTLPixelFormat pf) {
    for (size_t i = 0; i < sizeof g_pfv_srgb / sizeof *g_pfv_srgb; i++) if (pf == g_pfv_srgb[i].b) return g_pfv_srgb[i].a;
    return MTLPixelFormatInvalid;
}
int pf_is_srgb_pair(MTLPixelFormat a, MTLPixelFormat b) {
    for (size_t i = 0; i < sizeof g_pfv_srgb / sizeof *g_pfv_srgb; i++)
        if ((a == g_pfv_srgb[i].a && b == g_pfv_srgb[i].b) || (a == g_pfv_srgb[i].b && b == g_pfv_srgb[i].a)) return 1;
    return 0;
}
int tex_need_pfv(MTLPixelFormat base, MTLPixelFormat view) {
    if (base == view) return 0;
    for (size_t i = 0; i < sizeof g_pfv_srgb / sizeof *g_pfv_srgb; i++)
        if ((base == g_pfv_srgb[i].a && view == g_pfv_srgb[i].b) || (base == g_pfv_srgb[i].b && view == g_pfv_srgb[i].a)) return 0;
    return 1;
}

nvn_hmap g_pkg_share = {.klen = 8};   // pool address → malloc'ed nvn_hmap (alias_key → NvPkgRef)

int image_shape(const tex_t *t) {
    return t && t->pool && !t->has_layout
        && ((t->d.flags & NVN_TEXTURE_FLAGS_COMPRESSIBLE) || ((t->d.flags & NVN_TEXTURE_FLAGS_IMAGE) && !fmt_compressed(t->d.format)))
        && !(t->d.flags & IMAGE_NOT_SHARED)
        && t->d.target == NVN_TEXTURE_TARGET_2D && t->d.depth == 1 && t->d.levels >= 1 && t->d.samples <= 1 && !t->d.stride;
}
// The descriptions a resolution family may gather (image_texture): image_shape's compressible targets plus uncompressed writable images without COMPRESSIBLE, in
// GPU-only or CPU-visible pools. Indiana Jones and the Great Circle registers each dynamic-resolution target at up to 64 sizes over one offset with IMAGE alone in
// CPU_UNCACHED pools (6,652 extra textures, 9.6 GB, where the console holds one allocation). Block-compressed formats cannot be render targets or storage images.
int family_shape(const tex_t *t) {
    return t && t->pool && !t->has_layout && (t->d.flags & (NVN_TEXTURE_FLAGS_COMPRESSIBLE | NVN_TEXTURE_FLAGS_IMAGE)) && !(t->d.flags & IMAGE_NOT_SHARED)
        && t->d.target == NVN_TEXTURE_TARGET_2D && t->d.depth == 1 && t->d.levels >= 1 && t->d.samples <= 1 && !t->d.stride
        && !fmt_compressed(t->d.format);
}

// Host record of a packaged texture: the current MTLTexture, the upload stamp, and the global write generation at the last check
// spare: the texture the last re-upload replaced, kept resident and written by the next re-upload once the GPU has passed spare_fence (a texture the CPU rewrites every frame, a movie frame,
// alternates between two textures instead of allocating one per frame: Link's Awakening's title movie made and freed an 8 MB texture a frame)
// used_tu: g_tu_now at its last resolution outside a pool walk (tex_mtl_); mem / size: its storage (pkg_evict_idle). spare_t: when the spare became one (spare_trim)
// sparse: in a sparse virtual pool, read through its page table (hle_nvn.c nvn_sparse_*), vgen the page table's generation at the upload and vseen at the last look; view: what it is bound as (sparse_view)
// ps: its placement sparse texture (NvSparse, sparse_make), which tex is: mapped and uploaded tile by tile (sparse_sync)
// edge: the uploaded bytes of the storage's first and last host pages where other data shares them (pkg_edges_take); in eb from the first GPU store into its storage on (pkg_edges_gpu),
// where the store writes them too
// Its release retires its textures (defer_obj_release, not res_remove at once): serials that took its texture over (cpu_unc_drop) keep it resident (defer_drain)
// stored: GPU writes stored into its storage since its upload (gsb_swz; the DM_NVN_REUPLOADS line), which DM_NVN_DIRTYCHECK does not count as missed CPU writes
// sub, own: the submission of its last look at its pages and nvn_dirty_own_writes then (including sparse storage: sparse_checked)
// ph, nph, up_frame, up_sub, missed: under DM_NVN_DIRTYCHECK, the hash of its bytes in each host page, the frame and submission of the upload, and whether a miss was reported (pkg_hash_take)
// part: tex holds images copied from the texture it replaced (pkg_written), so through it from every upload back to the last whole one, when g_up_lost_gen was lost_gen
static _Atomic uint64_t g_pkg_edge_allocs, g_pkg_edge_peak_bytes, g_pkg_edge_fails, g_pkg_edge_fail_bytes;
_Atomic uint64_t g_pkg_edge_bytes;
static void pkg_edge_heap_add(size_t n) {
    atomic_fetch_add_explicit(&g_pkg_edge_allocs, 1, memory_order_relaxed);
    uint64_t now = atomic_fetch_add_explicit(&g_pkg_edge_bytes, (uint64_t)n, memory_order_relaxed) + (uint64_t)n;
    uint64_t peak = atomic_load_explicit(&g_pkg_edge_peak_bytes, memory_order_relaxed);
    while (now > peak && !atomic_compare_exchange_weak_explicit(&g_pkg_edge_peak_bytes, &peak, now, memory_order_relaxed, memory_order_relaxed)) {}
}
static void pkg_edge_heap_sub(size_t n) {
    atomic_fetch_sub_explicit(&g_pkg_edge_allocs, 1, memory_order_relaxed);
    atomic_fetch_sub_explicit(&g_pkg_edge_bytes, (uint64_t)n, memory_order_relaxed);
}
static void pkg_hot_del(NvPkg *pk);
static int pkg_pool_put(id<MTLTexture> tex);
@implementation NvPkg
- (void)nvnOwnAddParts:(void (^)(id part))add { if (tex) add(tex); if (view) add(view); if (twin) add(twin); if (spare) add(spare); }
- (void)nvnOwnMarkRetired { pkg_hot_retire(self); }
- (void)dealloc { pkg_hot_del(self); tx_vc_set_free(tex_views); tx_vc_set_free(sample_views); if (no_pool || !pkg_pool_put(tex)) defer_obj_release(tex); if (view) defer_obj_unref(view); if (twin) defer_obj_unref(twin); defer_obj_release(spare); if (eb) defer_obj_release(eb); else { for (int i = 0; i < 2; i++) if (edge[i]) { pkg_edge_heap_sub(edge_n[i]); edge_free(edge[i]); } } free(ph); free(wt_t); }
@end
// Uploaded backing changes on the replay thread. Drop the old views before publishing a replacement.
void pkg_replace_texture(NvPkg *pk, id<MTLTexture> texture) {
    if (pk->tex == texture) return;
    tx_vc_set_free(pk->tex_views); pk->tex_views = NULL;
    tx_vc_set_free(pk->sample_views); pk->sample_views = NULL;
    if (pk->twin) { defer_obj_unref(pk->twin); pk->twin = nil; }
    pk->tex = texture;
}
// The host texture for a packaged texture's NVN format: pk->tex (or sparse pk->view) when its Metal format matches, or a zero-cost sRGB / linear pixel-format view of it
// (pk->twin, cached on the submit thread; one-shot off-thread so present / ReadTexels never races pkg_replace_texture).
id<MTLTexture> pkg_tex_for_fmt(NvPkg *pk, int format, int off, int owned_ok) {
    if (!pk) return nil;
    id<MTLTexture> base = pk->ps ? pk->tex : (pk->view ? pk->view : pk->tex);
    if (!base || pk->ps) return base;
    uint32_t want = 0;
    if (!nvn_fmt_to_mtl(format, &want, NULL) || !want || (MTLPixelFormat)want == base.pixelFormat || tex_need_pfv(base.pixelFormat, (MTLPixelFormat)want))
        return base;
    if (!off) {
        id<MTLTexture> tw = pk->twin;
        if (tw && tw.pixelFormat == (MTLPixelFormat)want && tw.parentTexture == base) return tw;
        id<MTLTexture> v = [base newTextureViewWithPixelFormat:(MTLPixelFormat)want];
        if (!v) return base;
        own_view_mark_direct(v);
        if (tw) defer_obj_unref(tw);
        pk->twin = v;
        return v;
    }
    if (!owned_ok) return base;
    id<MTLTexture> v = [base newTextureViewWithPixelFormat:(MTLPixelFormat)want];
    return v ? v : base;
}
// Spares that waited for good. A spare pays only for a texture the CPU rewrites again soon (a movie frame); one re-upload of a streamed texture left its old texture resident until the
// texture object was finalized, held by nothing but its NvPkg (on the iPhone 17 up to 168 spares, 123 MB in Ocarina of Time). The packages that have one are listed here (weak), and at a
// submission's start a spare older than g_spare_idle_ns (3 s) is retired through defer_obj_release (after the submissions that used it complete, and only once no serial entry holds it).
// At memory pressure (mem_trim) every spare goes. Submit thread only, as are re-uploads
uint64_t g_spare_idle_ns = 3000000000ull;
static NSHashTable *g_spare_pkgs; uint64_t g_spare_last; _Atomic uint64_t g_spare_trimmed; static _Atomic uint64_t g_spare_trimmed_bytes, g_spare_held;   // held: spares left after the last walk (the report)
// Small bounded pool of retired standalone packaged MTLTextures kept resident for reuse by newly initialized NVN textures of the same shape
// (engines like Unity that finalize and recreate a CPU-written texture every frame otherwise cause 2 residency-set commits + 1 alloc/dealloc per frame).
// Entries expire after g_spare_idle_ns or immediately on memory-pressure spare_trim(1), and evicted idle packages set no_pool = 1 to bypass it.
enum { PKG_POOL_MAX = 16 };
static const uint64_t PKG_POOL_MAX_BYTES = 16ull << 20;
static const uint64_t PKG_POOL_ITEM_MAX = 4ull << 20;
typedef struct { CFTypeRef tex; uint64_t fence, t, bytes; } pkg_pool_ent;
static os_unfair_lock g_pkg_pool_lk = OS_UNFAIR_LOCK_INIT;
static pkg_pool_ent g_pkg_pool[PKG_POOL_MAX];
static _Atomic unsigned g_pkg_pool_n;
static uint64_t g_pkg_pool_bytes;
_Atomic uint64_t g_pkg_pool_hits;

static int pkg_pool_put(id<MTLTexture> tex) {
    if (!tex || tex.parentTexture || tex.buffer || tex.heap || tex.isSparse ||
        tex.storageMode != MTLStorageModePrivate || tex.sampleCount > 1)
        return 0;
    uint64_t bytes = tex.allocatedSize;
    if (!bytes || bytes > PKG_POOL_ITEM_MAX) return 0;
    os_unfair_lock_lock(&g_res_mu);
    int resident = res_has_locked(tex);
    os_unfair_lock_unlock(&g_res_mu);
    if (!resident) return 0;
    uint64_t fence = defer_fence_now(), now = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    CFTypeRef ref = CFBridgingRetain(tex);
    CFTypeRef ev_ref[PKG_POOL_MAX];
    uint64_t ev_fence[PKG_POOL_MAX];
    unsigned nev = 0;
    os_unfair_lock_lock(&g_pkg_pool_lk);
    unsigned cnt = atomic_load_explicit(&g_pkg_pool_n, memory_order_relaxed);
    while (cnt > 0 && (cnt >= PKG_POOL_MAX || g_pkg_pool_bytes + bytes > PKG_POOL_MAX_BYTES)) {
        ev_ref[nev] = g_pkg_pool[0].tex;
        ev_fence[nev] = g_pkg_pool[0].fence;
        nev++;
        g_pkg_pool_bytes -= g_pkg_pool[0].bytes;
        cnt--;
        if (cnt) memmove(&g_pkg_pool[0], &g_pkg_pool[1], cnt * sizeof g_pkg_pool[0]);
    }
    g_pkg_pool[cnt++] = (pkg_pool_ent){.tex = ref, .fence = fence, .t = now, .bytes = bytes};
    g_pkg_pool_bytes += bytes;
    atomic_store_explicit(&g_pkg_pool_n, cnt, memory_order_relaxed);
    os_unfair_lock_unlock(&g_pkg_pool_lk);
    for (unsigned i = 0; i < nev; i++) {
        id<MTLTexture> old = CFBridgingRelease(ev_ref[i]);
        defer_obj_at(old, 0, ev_fence[i]);
    }
    return 1;
}

id<MTLTexture> pkg_pool_take(MTLTextureDescriptor *d) {
    if (!d || d.storageMode != MTLStorageModePrivate || d.sampleCount > 1 ||
        !atomic_load_explicit(&g_pkg_pool_n, memory_order_relaxed))
        return nil;
    uint64_t done = atomic_load_explicit(&g_done, memory_order_acquire);
    for (;;) {
        CFTypeRef ref = NULL;
        uint64_t fence = 0;
        os_unfair_lock_lock(&g_pkg_pool_lk);
        unsigned cnt = atomic_load_explicit(&g_pkg_pool_n, memory_order_relaxed);
        for (int i = (int)cnt - 1; i >= 0; i--) {
            if (g_pkg_pool[i].fence > done) continue;
            id<MTLTexture> t = (__bridge id<MTLTexture>)g_pkg_pool[i].tex;
            if (t.textureType == d.textureType && t.pixelFormat == d.pixelFormat &&
                t.width == d.width && t.height == d.height && t.depth == d.depth &&
                t.arrayLength == d.arrayLength && t.mipmapLevelCount == d.mipmapLevelCount &&
                t.sampleCount == d.sampleCount && t.storageMode == d.storageMode &&
                (t.usage & d.usage) == d.usage) {
                ref = g_pkg_pool[i].tex;
                fence = g_pkg_pool[i].fence;
                g_pkg_pool_bytes -= g_pkg_pool[i].bytes;
                cnt--;
                if ((unsigned)i < cnt) memmove(&g_pkg_pool[i], &g_pkg_pool[i + 1], (cnt - (unsigned)i) * sizeof g_pkg_pool[0]);
                atomic_store_explicit(&g_pkg_pool_n, cnt, memory_order_relaxed);
                break;
            }
        }
        os_unfair_lock_unlock(&g_pkg_pool_lk);
        if (!ref) return nil;
        id<MTLTexture> cand = CFBridgingRelease(ref);
        if (own_object_free(cand)) {
            atomic_fetch_add_explicit(&g_pkg_pool_hits, 1, memory_order_relaxed);
            return cand;
        }
        defer_obj_at(cand, 0, fence);
    }
}

void pkg_pool_each(void (^fn)(id<MTLTexture> t)) {
    if (!fn || !atomic_load_explicit(&g_pkg_pool_n, memory_order_relaxed)) return;
    NSMutableArray<id<MTLTexture>> *snap = nil;
    os_unfair_lock_lock(&g_pkg_pool_lk);
    unsigned cnt = atomic_load_explicit(&g_pkg_pool_n, memory_order_relaxed);
    if (cnt) {
        snap = [NSMutableArray arrayWithCapacity:cnt];
        for (unsigned i = 0; i < cnt; i++) [snap addObject:(__bridge id<MTLTexture>)g_pkg_pool[i].tex];
    }
    os_unfair_lock_unlock(&g_pkg_pool_lk);
    for (id<MTLTexture> t in snap) fn(t);
}

void spare_note(NvPkg *pk) { if (!g_spare_pkgs) g_spare_pkgs = [NSHashTable weakObjectsHashTable]; pk->spare_t = clock_gettime_nsec_np(CLOCK_MONOTONIC); [g_spare_pkgs addObject:pk]; }
uint64_t spare_trim(int all, unsigned *n_out) { @autoreleasepool {
    unsigned n = 0; uint64_t b = 0, now = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    unsigned pn0 = atomic_load_explicit(&g_pkg_pool_n, memory_order_relaxed);
    if ((!g_spare_pkgs.count && !pn0) || (!all && now - g_spare_last < 250000000ull)) { if (n_out) *n_out = 0; return 0; }
    g_spare_last = now;
    NSMutableArray *gone = nil;
    uint64_t held = 0;
    for (NvPkg *pk in g_spare_pkgs) {
        if (pk->spare && !all && now - pk->spare_t < g_spare_idle_ns) { held++; continue; }
        if (pk->spare) { n++; b += pk->spare.heap ? 0 : pk->spare.allocatedSize; defer_obj_release(pk->spare); pk->spare = nil; }
        if (!gone) gone = [NSMutableArray array];
        [gone addObject:pk];
    }
    for (NvPkg *pk in gone) [g_spare_pkgs removeObject:pk];
    CFTypeRef ev_ref[PKG_POOL_MAX];
    uint64_t ev_fence[PKG_POOL_MAX];
    unsigned nev = 0;
    os_unfair_lock_lock(&g_pkg_pool_lk);
    unsigned cnt = atomic_load_explicit(&g_pkg_pool_n, memory_order_relaxed);
    unsigned keep = 0;
    for (unsigned i = 0; i < cnt; i++) {
        if (all || now - g_pkg_pool[i].t >= g_spare_idle_ns) {
            ev_ref[nev] = g_pkg_pool[i].tex;
            ev_fence[nev] = g_pkg_pool[i].fence;
            nev++;
            n++;
            b += g_pkg_pool[i].bytes;
            g_pkg_pool_bytes -= g_pkg_pool[i].bytes;
        } else {
            if (keep != i) g_pkg_pool[keep] = g_pkg_pool[i];
            keep++;
        }
    }
    atomic_store_explicit(&g_pkg_pool_n, keep, memory_order_relaxed);
    os_unfair_lock_unlock(&g_pkg_pool_lk);
    for (unsigned i = 0; i < nev; i++) {
        id<MTLTexture> old = CFBridgingRelease(ev_ref[i]);
        defer_obj_at(old, 0, ev_fence[i]);
    }
    atomic_fetch_add(&g_spare_trimmed, n); atomic_fetch_add(&g_spare_trimmed_bytes, b); atomic_store(&g_spare_held, held);
    if (n_out) *n_out = n;
    return b;
} }
// Packaged textures by pool, storage and description. Engines make many texture objects over one texture's bytes, each with a serial of its own: Ocarina of Time's 32,768 registered IDs name 3,607 storages,
// 2.0 GB, and an upload per serial took 6 GB, past what a 16 GB Mac can keep wired once the pools are added. A new serial with the same storage and description takes the same NvPkg, so its
// dirty-page checks and re-uploads are one. Weak: the serials' entries own it, and a table entry never keeps one alive. Partitioned by pool so a pool's Finalize (mtl_alias_drop_pool) drops
// only that pool's table in O(1) for unrelated pools and frees its memory; dead entries are swept and capacity resized before a pool's table grows (pkg_share_compact), so permanent pools
// keep dead entries O(live) even when no pool is finalized. Under g_smu
@implementation NvPkgRef @end
void pkg_share_compact(nvn_hmap *pm) {   // caller holds g_smu: drop dead NvPkgRef entries and resize to fit the live ones
    nvn_hmap o = *pm;
    uint32_t live = 0;
    for (uint32_t i = 0; i < o.cap; i++) {
        if (!o.vals[i]) continue;
        NvPkg *pk = ((NvPkgRef *)(__bridge id)o.vals[i])->pkg;
        if (!pk) { CFRelease(o.vals[i]); o.vals[i] = NULL; }
        else live++;
    }
    uint64_t need = ((uint64_t)live + 1) * 2;
    uint32_t ncap = 64;
    while ((uint64_t)ncap < need && ncap < (1u << 30)) ncap *= 2;
    pm->keys = malloc((size_t)ncap * o.klen);
    pm->vals = calloc(ncap, sizeof *pm->vals);
    if (!pm->keys || !pm->vals) MDIE("packaged-texture sharing table compaction");
    pm->cap = ncap; pm->n = 0;
    for (uint32_t i = 0; i < o.cap; i++) if (o.vals[i]) nvn_hm_put(pm, o.keys + (size_t)i * o.klen, o.vals[i]);
    free(o.keys); free(o.vals);
}

alias_key tex_alias_key(const tex_t *t) {
    alias_key k; memset(&k, 0, sizeof k); k.pool = (uint64_t)(uintptr_t)t->pool; k.off = t->off; k.d = t->d;
    // IMAGE permits shader writes; it does not change storage. Xenoblade Chronicles 3's depth and stencil-sampling objects differ only by this flag. Separate Metal textures
    // made the stencil read zero and rejected every deferred-lighting pass. Actual image writes add Metal usage before opening their encoder (image_prepare).
    k.d.flags &= ~NVN_TEXTURE_FLAGS_IMAGE;
    // Cube faces and 2D array layers have the same guest layout and the same Metal backing. Keep the sampling type on the registered view.
    // WRC Generations writes the lower mips of its HDR environment through a 2D array and samples them through a cube to generate diffuse lighting.
    if (k.d.target == NVN_TEXTURE_TARGET_CUBEMAP) k.d.depth = 6;
    if (k.d.target == NVN_TEXTURE_TARGET_CUBEMAP || k.d.target == NVN_TEXTURE_TARGET_CUBEMAP_ARRAY) k.d.target = NVN_TEXTURE_TARGET_2D_ARRAY;
    return k;
}
// Canonical key for packaged-texture sharing: exact / no-alpha formats that share the same Metal format or an sRGB / linear pair (g_pfv_srgb) hold identical guest bytes and share one NvPkg
// (Kingdom Come: Deliverance's BC1 / BC1_sRGB terrain tiles, GitHub issue #4567; RGBA8 / RGBA8_SRGB aliases). Substitutes (kind == 2: RGB8, DEPTH24, RGB565, etc.) keep their own NVN format key.
alias_key pkg_share_key_from(const alias_key *ak) {
    alias_key k = *ak;
    uint32_t pf = 0;
    if (nvn_fmt_to_mtl(k.d.format, &pf, NULL) == 1 && pf) {
        MTLPixelFormat lin = pf_srgb_linear((MTLPixelFormat)pf);
        k.d.format = -(int)(lin ? lin : (MTLPixelFormat)pf);
    }
    return k;
}
NvPkg *pkg_shared_locked(const tex_t *t, const alias_key *ak) {
    uint64_t pkey = (uint64_t)(uintptr_t)t->pool; NvPkg *pk = nil;
    nvn_hmap *pm = nvn_hm_get(&g_pkg_share, &pkey);
    if (pm) {
        alias_key k = pkg_share_key_from(ak);
        NvPkgRef *r = hm_get_id(pm, &k);
        if (r) { pk = r->pkg; if (!pk || atomic_load_explicit(&pk->retired, memory_order_acquire)) { pk = nil; hm_del_id(pm, &k); } }   // a dead or retired entry reads as a missing one
    }
    return pk;
}
NvPkg *pkg_shared(const tex_t *t) {
    alias_key k = tex_alias_key(t);
    os_unfair_lock_lock(&g_smu);
    NvPkg *pk = pkg_shared_locked(t, &k);
    os_unfair_lock_unlock(&g_smu);
    return pk;
}
void pkg_share_put(const tex_t *t, NvPkg *pk) {
    alias_key ak = tex_alias_key(t), k = pkg_share_key_from(&ak); NvPkgRef *r = [NvPkgRef new]; r->pkg = pk;
    uint64_t pkey = (uint64_t)(uintptr_t)t->pool;
    os_unfair_lock_lock(&g_smu);
    nvn_hmap *pm = nvn_hm_get(&g_pkg_share, &pkey);
    if (!pm) {
        pm = calloc(1, sizeof *pm);
        if (!pm) MDIE("packaged-texture sharing table");
        pm->klen = sizeof(alias_key);
        nvn_hm_put(&g_pkg_share, &pkey, pm);
    } else if (pm->cap && (pm->n + 1) * 4 > pm->cap * 3) {
        pkg_share_compact(pm);
    }
    hm_put_id(pm, &k, r);
    os_unfair_lock_unlock(&g_smu);
}
// A sparse texture's CPU-write check walks its page table (nvn_sparse_since). A submission sees the CPU writes and the mappings made before it (as NVN's: a map is a CPU call,
// not a command), so the replay checks each one once a submission (sub: the submission, tx_sub_serial(), of its last check). Games remap streamed pages all the time, so the
// mapping generation alone rarely let the check be skipped: Mario Kart World's terrain targets walked theirs at nearly every lookup
int sparse_checked(const NvPkg *pk) { return pk->sub == tx_sub_serial() && pk->own == nvn_dirty_own_writes(); }
uint64_t g_pkg_uploads, g_pkg_reuploads, g_pkg_miss, g_pkg_edge_skips;
// DM_NVN_DIRTYCHECK=1 (diagnostic, compared against ground truth): fully hash the pool content on every use; changed but not detected by dirty-page tracking = a missed detection
int dirtycheck(void) { static int v = -1; if (v < 0) { const char *e = getenv("DM_NVN_DIRTYCHECK"); v = e && *e && strcmp(e, "0") && strcmp(e, "off"); } return v; }
uint64_t full_hash(const uint8_t *m, uint64_t n) { uint64_t h = 1469598103934665603ull; for (uint64_t i = 0; i < n; i++) h = (h ^ m[i]) * 1099511628211ull; return h; }
// Under DM_NVN_DIRTYCHECK, at an upload: the hash of the whole content, and of the texture's bytes in each host page, so a miss can name the pages that changed (pkg_miss_report)
void pkg_hash_take(NvPkg *pk, const tex_t *t) {
    if (!dirtycheck() || pk->sparse) return;
    pk->hash = full_hash(t->mem, t->L.size);
    uintptr_t pg = (uintptr_t)getpagesize(), a = (uintptr_t)t->mem, e = a + t->L.size, p0 = a & ~(pg - 1);
    uint32_t n = (uint32_t)((e - p0 + pg - 1) / pg);
    if (n != pk->nph) { free(pk->ph); pk->ph = malloc(n * sizeof *pk->ph); pk->nph = pk->ph ? n : 0; }
    for (uint32_t i = 0; i < pk->nph; i++) { uintptr_t lo = MAX(a, p0 + i * pg), hi = MIN(e, p0 + (i + 1) * pg); pk->ph[i] = full_hash((const uint8_t *)lo, hi - lo); }
    pk->up_frame = atomic_load(&g_cur_frame); pk->up_sub = tx_sub_serial(); pk->missed = 0;
}
// A texture whose content changed with no write the tracker saw (DM_NVN_DIRTYCHECK): the first 16, once each. Which of its host pages changed, where they lie in it, and for the first
// few what the tracker and the kernel hold for that page (nvn_dirty_describe), which tells a write that never faulted from a page whose protection was lost
static int g_pkg_miss_reports;
void pkg_miss_report(NvPkg *pk, const tex_t *t, uint64_t now) {
    if (pk->missed || g_pkg_miss_reports >= 16) return;
    pk->missed = 1; g_pkg_miss_reports++;
    uintptr_t pg = (uintptr_t)getpagesize(), a = (uintptr_t)t->mem, e = a + t->L.size, p0 = a & ~(pg - 1);
    uint32_t changed = 0, first = UINT32_MAX, last = 0;
    for (uint32_t i = 0; i < pk->nph; i++) { uintptr_t lo = MAX(a, p0 + i * pg), hi = MIN(e, p0 + (i + 1) * pg);
        if (full_hash((const uint8_t *)lo, hi - lo) != pk->ph[i]) { changed++; if (first == UINT32_MAX) first = i; last = i; } }
    const void *now_span = nvn_dirty_span(t->mem, t->L.size);
    MLOG("[RED] dirty-page miss: texture ser=%llu %ux%ux%u format %#x target %d levels %u, %llu bytes at %p: its content changed with no write seen; %u of its %u host pages changed (pages %d-%d), "
         "uploaded at frame %llu submission %llu (now %llu, %llu), stamp %llu, clock %llu, GPU stores into it %u, kept range %p, range now %p",
         (unsigned long long)t->serial, t->d.width, t->d.height, t->d.depth, t->d.format, t->d.target, t->d.levels, (unsigned long long)t->L.size, (void *)t->mem, changed, pk->nph,
         first == UINT32_MAX ? -1 : (int)first, first == UINT32_MAX ? -1 : (int)last, (unsigned long long)pk->up_frame, (unsigned long long)pk->up_sub,
         (unsigned long long)atomic_load(&g_cur_frame), (unsigned long long)tx_sub_serial(), (unsigned long long)pk->stamp, (unsigned long long)now, pk->stored, pk->span, now_span);
    int shown = 0;
    for (uint32_t i = 0; i < pk->nph && shown < 6; i++) {
        uintptr_t lo = MAX(a, p0 + i * pg), hi = MIN(e, p0 + (i + 1) * pg);
        if (full_hash((const uint8_t *)lo, hi - lo) == pk->ph[i]) continue;
        shown++;
        uint64_t o = lo - a; unsigned layer = t->L.layer_size ? (unsigned)(o / t->L.layer_size) : 0, lv = 0; uint64_t ol = t->L.layer_size ? o % t->L.layer_size : o;
        while (lv + 1 < t->d.levels && nvn_tex_level_offset(&t->d, lv + 1) <= ol) lv++;
        char d[512]; nvn_dirty_describe((const void *)lo, pk->span, d, sizeof d);
        MLOG("[RED] dirty-page miss ser=%llu page %u (%p, its bytes %#llx-%#llx, layer %u level %u): %s", (unsigned long long)t->serial, i, (void *)(p0 + i * pg), (unsigned long long)o,
             (unsigned long long)(hi - a), layer, lv, d);
    }
}
// Writes beside a texture. The tracker marks whole host pages (16 KB) dirty, and guest memory pools are only 4 KB aligned: the first and last pages of a texture's storage are shared with
// whatever lies beside it. Pokémon Sword keeps each texture of its GFPAK models in a pool of its own, with the pool's object 4 KB before the storage, in the same host page, and writes there
// every frame: 73,232 re-uploads in 70 s of play from a save, every one checked of unchanged content, 12 GB of upload staging in 8 minutes. So the bytes of the storage in those edge pages
// are kept at the upload (pkg_edges_take), and a texture whose only written pages are its edges, with those bytes unchanged, is protected again instead of re-uploaded (pkg_edges_clean).
// The edges are the whole storage when it lies within two pages (no page wholly inside)
static void pkg_edge_ranges_mem(uintptr_t a, size_t size, uintptr_t r[2][2], uintptr_t *ia, uintptr_t *ie) {
    uintptr_t pg = (uintptr_t)getpagesize(), e = a + size;
    *ia = (a + pg - 1) & ~(pg - 1); *ie = e & ~(pg - 1);
    if (*ie <= *ia) { r[0][0] = a; r[0][1] = e; r[1][0] = r[1][1] = 0; *ia = *ie = 0; return; }
    r[0][0] = a; r[0][1] = *ia; r[1][0] = *ie; r[1][1] = e;
}
static void pkg_edge_ranges(const tex_t *t, uintptr_t r[2][2], uintptr_t *ia, uintptr_t *ie) {
    pkg_edge_ranges_mem((uintptr_t)t->mem, t->L.size, r, ia, ie);
}
static os_unfair_lock g_pkg_hot_mu = OS_UNFAIR_LOCK_INIT;
static void **g_pkg_hot;
static size_t g_npkg_hot, g_cpkg_hot;
static _Atomic size_t g_pkg_hot_live;
static void pkg_hot_remove_locked(NvPkg *pk) {
    uint32_t pos = atomic_load_explicit(&pk->hot_pos, memory_order_relaxed);
    if (!pos) return;
    size_t idx = (size_t)pos - 1;
    void *last = g_pkg_hot[--g_npkg_hot];
    if (idx < g_npkg_hot) {
        g_pkg_hot[idx] = last;
        atomic_store_explicit(&((__bridge NvPkg *)last)->hot_pos, (uint32_t)(idx + 1), memory_order_release);
    }
    atomic_store_explicit(&pk->hot_pos, 0, memory_order_release);
    atomic_store_explicit(&g_pkg_hot_live, g_npkg_hot, memory_order_release);
}
static int pkg_hot_add(NvPkg *pk) {
    if (atomic_load_explicit(&pk->retired, memory_order_acquire)) return 0;
    os_unfair_lock_lock(&g_pkg_hot_mu);
    if (atomic_load_explicit(&pk->retired, memory_order_acquire)) {
        os_unfair_lock_unlock(&g_pkg_hot_mu);
        return 0;
    }
    if (!atomic_load_explicit(&pk->hot_pos, memory_order_relaxed)) {
        if (g_npkg_hot == g_cpkg_hot) {
            size_t nc = g_cpkg_hot ? g_cpkg_hot * 2 : 16;
            void **nv = nc > g_cpkg_hot && nc <= SIZE_MAX / sizeof *nv
                      ? edge_realloc(g_pkg_hot, g_cpkg_hot * sizeof *g_pkg_hot, nc * sizeof *nv) : NULL;
            if (!nv) { os_unfair_lock_unlock(&g_pkg_hot_mu); return 0; }
            g_pkg_hot = nv; g_cpkg_hot = nc;
        }
        g_pkg_hot[g_npkg_hot++] = (__bridge void *)pk;
        atomic_store_explicit(&pk->hot_pos, (uint32_t)g_npkg_hot, memory_order_release);
        atomic_store_explicit(&g_pkg_hot_live, g_npkg_hot, memory_order_release);
    }
    os_unfair_lock_unlock(&g_pkg_hot_mu);
    return 1;
}
static void pkg_hot_del(NvPkg *pk) {
    if (!atomic_load_explicit(&pk->hot_pos, memory_order_acquire)) return;
    os_unfair_lock_lock(&g_pkg_hot_mu);
    pkg_hot_remove_locked(pk);
    os_unfair_lock_unlock(&g_pkg_hot_mu);
}
void pkg_hot_retire(NvPkg *pk) {
    if (!pk) return;
    if (atomic_load_explicit(&pk->retired, memory_order_acquire) &&
        !atomic_load_explicit(&pk->hot_pos, memory_order_acquire)) return;
    os_unfair_lock_lock(&g_pkg_hot_mu);
    atomic_store_explicit(&pk->retired, 1, memory_order_release);
    pkg_hot_remove_locked(pk);
    os_unfair_lock_unlock(&g_pkg_hot_mu);
}
void pkg_hot_drop_pool(const void *pool) {
    if (!pool || !atomic_load_explicit(&g_pkg_hot_live, memory_order_acquire)) return;
    os_unfair_lock_lock(&g_pkg_hot_mu);
    for (size_t k = g_npkg_hot; k-- > 0; ) {
        __unsafe_unretained NvPkg *pk = (__bridge NvPkg *)g_pkg_hot[k];
        if (pk->pool != pool) continue;
        atomic_store_explicit(&pk->retired, 1, memory_order_release);
        pkg_hot_remove_locked(pk);
    }
    os_unfair_lock_unlock(&g_pkg_hot_mu);
}
void mtl_pkg_hot_drop_mem(const void *mem, uint64_t size) {
    if (!mem || !size || !atomic_load_explicit(&g_pkg_hot_live, memory_order_acquire)) return;
    uintptr_t lo = (uintptr_t)mem;
    uintptr_t hi = size > UINTPTR_MAX - lo ? UINTPTR_MAX : lo + (uintptr_t)size;
    os_unfair_lock_lock(&g_pkg_hot_mu);
    for (size_t k = g_npkg_hot; k-- > 0; ) {
        __unsafe_unretained NvPkg *pk = (__bridge NvPkg *)g_pkg_hot[k];
        if (!pk->mem || !pk->size) continue;
        uintptr_t plo = pk->mem;
        uintptr_t phi = pk->size > UINTPTR_MAX - plo ? UINTPTR_MAX : plo + (uintptr_t)pk->size;
        if (plo >= hi || phi <= lo) continue;
        atomic_store_explicit(&pk->retired, 1, memory_order_release);
        pkg_hot_remove_locked(pk);
    }
    os_unfair_lock_unlock(&g_pkg_hot_mu);
}
void pkg_edges_drop(NvPkg *pk) {
    pkg_hot_del(pk);
    for (int i = 0; i < 2; i++) {
        if (!pk->eb && pk->edge[i]) { pkg_edge_heap_sub(pk->edge_n[i]); edge_free(pk->edge[i]); }
        pk->edge[i] = NULL; pk->edge_n[i] = 0;
        pk->edge_skips[i] = 0;
    }
    pk->hot_edge = 0;
}
static void pkg_edge_failed(uint64_t bytes) {
    atomic_fetch_add_explicit(&g_pkg_edge_fails, 1, memory_order_relaxed);
    atomic_fetch_add_explicit(&g_pkg_edge_fail_bytes, bytes, memory_order_relaxed);
}
void pkg_edges_take(NvPkg *pk, const tex_t *t) {   // right after an upload, with its stamp in pk->stamp
    pkg_edges_drop(pk);
    if (pk->sparse || !pk->span || !t->mem) return;
    uintptr_t r[2][2], ia, ie; pkg_edge_ranges(t, r, &ia, &ie);
    size_t n0 = (size_t)(r[0][1] - r[0][0]), n1 = (size_t)(r[1][1] - r[1][0]);
    uint8_t *eb_base = NULL;
    if (pk->eb) {
        eb_base = (uint8_t *)pk->eb.contents;
        if (!eb_base || pk->eb.length < n0 + n1) {
            pkg_edge_failed(n0 + n1);
            TEX_RED_ONCE(0, "packaged-texture edge snapshot skipped (shared buffer %p len %lu < %zu, ser=%llu %ux%u format %#x): falling back to conservative re-upload",
                     eb_base, (unsigned long)pk->eb.length, n0 + n1, (unsigned long long)t->serial, t->d.width, t->d.height, t->d.format);
            return;
        }
    }
    for (int i = 0; i < 2; i++) if (r[i][1] > r[i][0]) {
        size_t n = (size_t)(r[i][1] - r[i][0]);
        uint8_t *dst = eb_base ? eb_base + (i ? n0 : 0) : edge_malloc(n);
        if (!dst) {
            pkg_edge_failed(n);
            TEX_RED_ONCE(0, "packaged-texture edge snapshot allocation failed (%zu bytes, edge %d of ser=%llu %ux%u format %#x, live edge snapshots %llu / %llu KB): falling back to conservative re-upload",
                     n, i, (unsigned long long)t->serial, t->d.width, t->d.height, t->d.format,
                     (unsigned long long)atomic_load_explicit(&g_pkg_edge_allocs, memory_order_relaxed),
                     (unsigned long long)(atomic_load_explicit(&g_pkg_edge_bytes, memory_order_relaxed) >> 10));
            pkg_edges_drop(pk);
            return;
        }
        if (!eb_base) pkg_edge_heap_add(n);
        pk->edge[i] = dst; pk->edge_n[i] = (uint32_t)n;
        memcpy(dst, (const void *)r[i][0], n);
    }
    // A write after the upload's stamp may have reached the copy but not the upload: then there is no copy to trust, and the next write re-uploads as before
    if (nvn_dirty_since_span(pk->span, t->mem, t->L.size, pk->stamp)) pkg_edges_drop(pk);
}
// A GPU store into the storage (gsb_swz) changes the texture's bytes in its edge pages too, which the host texture already holds, and no page fault tells the tracker. Against the bytes of
// the upload, the next write beside it then looked like a write into it and re-uploaded the texture: 17 small ones in two minutes of Minecraft Dungeons II, and a full-screen target
// beside a page the game writes each frame would be re-uploaded each frame. So from its first store on the edge bytes live in a buffer the GPU writes too (eb), and the swz kernel writes
// each byte it stores there as well, in the same order as into the storage. eb: [first edge][last edge]; *e1s: the last edge's offset in the storage, ~0 when none
id<MTLBuffer> pkg_edges_gpu(NvPkg *pk, const tex_t *t, uint64_t *e0n, uint64_t *e1s, uint64_t *e1n) {
    *e0n = *e1n = 0; *e1s = ~0ull;
    if (!pk || pk->sparse || !pk->span || !t->mem) return nil;
    uintptr_t r[2][2], ia, ie; pkg_edge_ranges(t, r, &ia, &ie);
    uint64_t n0 = r[0][1] - r[0][0], n1 = r[1][1] - r[1][0];
    if (!n0 && !n1) return nil;
    if (!pk->eb) {
        id<MTLBuffer> b = [g_dev newBufferWithLength:n0 + n1 options:MTLResourceStorageModeShared];
        if (!b || !b.contents || b.length < n0 + n1) {
            // The store still writes the texture and its storage. A CPU write restoring the old bytes would match the stale heap copy.
            pkg_edge_failed(n0 + n1);
            TEX_RED_ONCE(0, "packaged-texture edge snapshot buffer unavailable (%llu bytes, ser=%llu %ux%u format %#x): falling back to conservative re-upload",
                     (unsigned long long)(n0 + n1), (unsigned long long)t->serial, t->d.width, t->d.height, t->d.format);
            pkg_edges_drop(pk);
            return nil;
        }
        res_add(b);
        for (int i = 0; i < 2; i++) if (pk->edge_n[i]) {
            memcpy((uint8_t *)b.contents + (i ? n0 : 0), pk->edge[i], pk->edge_n[i]);
            if (pk->edge[i]) { pkg_edge_heap_sub(pk->edge_n[i]); edge_free(pk->edge[i]); }
            pk->edge[i] = (uint8_t *)b.contents + (i ? n0 : 0);
        }
        pk->eb = b;
    }
    *e0n = n0; if (n1) { *e1s = r[1][0] - (uintptr_t)t->mem; *e1n = n1; }
    return pk->eb;
}
int pkg_inner_written(const NvPkg *pk, const tex_t *t) {   // a page wholly inside the storage was written since the upload
    uintptr_t r[2][2], ia, ie; pkg_edge_ranges(t, r, &ia, &ie);
    return ie > ia && nvn_dirty_since_span(pk->span, (const void *)ia, ie - ia, pk->stamp);
}
enum { PKG_HOT_EDGE_THRESH = 4 };
// Sub-span of t->mem still covered by write-protection after demoting hot shared edge pages (matches ft_prot_span in hle_nvn.c).
void pkg_prot_span(const NvPkg *pk, const tex_t *t, uintptr_t *plo, uintptr_t *phi) {
    uintptr_t a = (uintptr_t)t->mem, e = a + t->L.size;
    if (!pk || !pk->hot_edge) { *plo = a; *phi = e; return; }
    uintptr_t r[2][2], ia, ie; pkg_edge_ranges(t, r, &ia, &ie);
    if (!ia) {
        if (pk->hot_edge & 1u) { *plo = e; *phi = e; return; }
        *plo = a; *phi = e; return;
    }
    uintptr_t lo = (pk->hot_edge & 1u) ? ia : a;
    uintptr_t hi = (pk->hot_edge & 2u) ? ie : e;
    if (hi <= lo) { *plo = e; *phi = e; return; }
    *plo = lo; *phi = hi;
}
// Byte ranges of demoted (unprotected) edge pages that changed since pk->stamp (or cannot be safely compared
// because a GPU write overlaps the texture or an edge snapshot is missing). Shared by dirty detection
// (pkg_hot_edges_changed) and partial-upload selection (pkg_written, called after nvn_dirty_protect).
int pkg_hot_dirty_ranges(const NvPkg *pk, const tex_t *t, uintptr_t out[2][2]) {
    if (!pk || !pk->hot_edge || !t || !t->mem) return 0;
    uint64_t lo = (uint64_t)(uintptr_t)t->mem, hi = lo + t->L.size;
    int busy = tx_pkg_edge_gpu_busy(t, lo, hi);
    uintptr_t r[2][2], ia, ie; pkg_edge_ranges(t, r, &ia, &ie);
    int n = 0;
    for (int i = 0; i < 2; i++) {
        if (!(pk->hot_edge & (1u << i)) || r[i][1] <= r[i][0]) continue;
        size_t len = (size_t)(r[i][1] - r[i][0]);
        if (busy || !pk->edge[i] || pk->edge_n[i] != (uint32_t)len ||
            memcmp(pk->edge[i], (const void *)r[i][0], len)) {
            out[n][0] = r[i][0];
            out[n][1] = r[i][1];
            n++;
        }
    }
    return n;
}
int pkg_hot_edges_changed(const NvPkg *pk, const tex_t *t) {
    uintptr_t r[2][2];
    return pkg_hot_dirty_ranges(pk, t, r) > 0;
}
void pkg_hot_edges_poll(void) {
    if (!atomic_load_explicit(&g_pkg_hot_live, memory_order_acquire)) return;
    uintptr_t stack_dirty[64][2];
    uintptr_t (*dirty)[2] = stack_dirty;
    size_t ndirty = 0, cap = sizeof stack_dirty / sizeof stack_dirty[0];
    os_unfair_lock_lock(&g_pkg_hot_mu);
    for (size_t k = 0; k < g_npkg_hot; k++) {
        __unsafe_unretained NvPkg *pk = (__bridge NvPkg *)g_pkg_hot[k];
        if (!pk->hot_edge || !pk->mem || !pk->size || !pk->span) continue;
        if (!nvn_dirty_span_valid(pk->span, (const void *)pk->mem, pk->size, pk->stamp)) continue;
        uintptr_t r[2][2], ia, ie; pkg_edge_ranges_mem(pk->mem, pk->size, r, &ia, &ie);
        for (int i = 0; i < 2; i++) {
            if (!(pk->hot_edge & (1u << i)) || !pk->edge_n[i] || !r[i][0]) continue;
            if (!pk->edge[i] || memcmp(pk->edge[i], (const void *)r[i][0], pk->edge_n[i])) {
                if (ndirty == cap) {
                    size_t nc = cap <= SIZE_MAX / 2 ? cap * 2 : 0;
                    uintptr_t (*nb)[2] = NULL;
                    if (nc && nc <= SIZE_MAX / sizeof *nb) {
                        if (dirty == stack_dirty) {
                            nb = edge_malloc(nc * sizeof *nb);
                            if (nb) memcpy(nb, stack_dirty, ndirty * sizeof *nb);
                        } else {
                            nb = edge_realloc(dirty, cap * sizeof *nb, nc * sizeof *nb);
                        }
                    }
                    if (nb) {
                        dirty = nb;
                        cap = nc;
                    } else {
                        // OOM growing the deferred list: flush the current batch under g_pkg_hot_mu
                        // (g_pkg_hot_mu -> g_slot_mu is acyclic; do not drop g_pkg_hot_mu mid-scan
                        // because pkg_hot_del swap-removes entries).
                        for (size_t j = 0; j < ndirty; j++) nvn_dirty_gpu_written(dirty[j][0], dirty[j][1]);
                        ndirty = 0;
                    }
                }
                dirty[ndirty][0] = r[i][0]; dirty[ndirty][1] = pk->edge_n[i]; ndirty++;
            }
        }
    }
    os_unfair_lock_unlock(&g_pkg_hot_mu);
    for (size_t i = 0; i < ndirty; i++) nvn_dirty_gpu_written(dirty[i][0], dirty[i][1]);
    if (dirty != stack_dirty) edge_free(dirty);
}
int pkg_edges_clean(NvPkg *pk, const tex_t *t) {   // the covered pages were written since the upload: 1 = only edge pages, and the texture's bytes there are as uploaded
    if (!pk->span || (!pk->edge_n[0] && !pk->edge_n[1])) return 0;
    // Never compare CPU memory while a GPU write (queued or in-flight) targets this texture's storage:
    // memcmp would read pre-copy bytes, advance pk->stamp, and permanently drop the GPU write.
    uint64_t lo = (uint64_t)(uintptr_t)t->mem, hi = lo + t->L.size;
    if (tx_pkg_edge_gpu_busy(t, lo, hi)) return 0;
    uintptr_t r[2][2], ia, ie; pkg_edge_ranges(t, r, &ia, &ie);
    if (ie > ia && nvn_dirty_since_span(pk->span, (const void *)ia, ie - ia, pk->stamp)) return 0;
    int d[2] = {0, 0};
    for (int i = 0; i < 2; i++)
        if (!(pk->hot_edge & (1u << i)) && r[i][1] > r[i][0] &&
            nvn_dirty_since_span(pk->span, (const void *)r[i][0], r[i][1] - r[i][0], pk->stamp)) d[i] = 1;
    for (int i = 0; i < 2; i++) if (pk->edge_n[i]) {
        if (!pk->edge[i] || !r[i][0] || memcmp(pk->edge[i], (const void *)r[i][0], pk->edge_n[i])) return 0;
    }
    // Demote shared edge pages that repeatedly take writes beside the texture without changing it (Clubhouse Games Switch 2: 2 faults/frame forever).
    uint8_t promote = 0;
    for (int i = 0; i < 2; i++) {
        if (d[i] && pk->edge_n[i]) {
            if (pk->edge_skips[i] < PKG_HOT_EDGE_THRESH) pk->edge_skips[i]++;
            if (pk->edge_skips[i] >= PKG_HOT_EDGE_THRESH) promote |= (uint8_t)(1u << i);
        }
    }
    if (promote) {
        if (!pk->mem) { pk->mem = (uintptr_t)t->mem; pk->size = t->L.size; }
        if (!pk->pool) pk->pool = t->pool;
        if (pkg_hot_add(pk)) pk->hot_edge |= promote;
    }
    uintptr_t plo, phi; pkg_prot_span(pk, t, &plo, &phi);
    uint64_t st = nvn_dirty_now();
    if (phi > plo) nvn_dirty_protect((const void *)plo, phi - plo);   // take the stamp, protect remaining span, then re-read: a later write is seen at the next check
    if (ie > ia && nvn_dirty_since_span(pk->span, (const void *)ia, ie - ia, pk->stamp)) return 0;
    for (int i = 0; i < 2; i++) if (pk->edge_n[i]) {
        if (!pk->edge[i] || !r[i][0] || memcmp(pk->edge[i], (const void *)r[i][0], pk->edge_n[i])) return 0;
    }
    pk->stamp = st; g_pkg_edge_skips++;
    return 1;
}
// Usage an NVN image takes: shader writes, and for R32Uint / R32Sint the shader-atomic usage too, since Metal runs texture atomics only on such textures (dummy_img_atomic) and NVN does
// not say which images a shader will use atomically
// 64-bit texture atomics (texture2d<ulong>::atomic_max / atomic_min, MSL 3.1; dmsh_atomic.wide_atomics): Metal runs them on an RG32Uint texture made with the shader-atomic usage,
// on Apple GPU family 9 (M3 / A17 Pro and later). PRAGMATA's visibility buffer (SURED.D.2D.MAX.U64, depth << 32 | ID) is an NVN RG32UI image. Older GPUs have no 64-bit texture
// atomic at all (the pipeline does not build there), so their RG32Uint textures keep the usage they had. After uncraftablexd's PRAGMATA bring-up (PR #1801)
int dev_atomic64(void) { static int v = -1; if (v < 0 && g_dev) v = [g_dev supportsFamily:MTLGPUFamilyApple9] ? 1 : 0; return v > 0; }

// Creation-time NVN origin metadata attached to each base MTLTexture for double-residency accounting (mem_census, #1281).
// Stored by value so mem_census never dereferences pool_t after a pool is finalized or freed.
@implementation NvTexMeta @end
char g_tex_meta_key;
void tex_meta_set(id<MTLTexture> mt, const tex_t *t, tex_meta_kind kind, int sparse_gpu) {
    if (!mt || !t) return;
    id<MTLTexture> parent = mt.parentTexture;
    id<MTLTexture> base = parent ? parent : mt;
    NvTexMeta *m = [NvTexMeta new];
    m->mem = (uintptr_t)t->mem;
    m->guest_bytes = t->L.size;
    m->pool_flags = t->pool ? t->pool->flags : 0;
    m->nvn_format = t->d.format;
    m->kind = (uint8_t)kind;
    m->has_layout = t->has_layout;
    m->sparse_pool = (uint8_t)(t->pool && nvn_sparse_pool(t->pool));
    m->sparse_gpu = (uint8_t)(sparse_gpu != 0);
    objc_setAssociatedObject(base, &g_tex_meta_key, m, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
}
int tex_2d_size_exceeds_limit(const tex_t *t) {
    unsigned size = MAX(t->d.width, t->d.height);
    if (size <= 16384) return 0;
    // Apple10 raised the 2D limit to 32768. Keep the existing bounds for other targets.
    return size > 32768 || t->d.target != NVN_TEXTURE_TARGET_2D || ![g_dev supportsFamily:MTLGPUFamilyApple10];
}
// The sample count a multisample texture of n samples is made with: n where the GPU has it, else the most it has below that (NVN has 2, 4, 8 and 16; Metal 8 from Apple10 on, 4 before)
uint32_t gpu_samples(uint32_t n) {
    static _Atomic uint8_t have[17];   // 0: not asked yet
    if (!g_dev || n < 3 || n > 16) return n;
    uint8_t h = atomic_load_explicit(&have[n], memory_order_relaxed);
    if (!h) {
        uint32_t m = n; while (m > 2 && ![g_dev supportsTextureSampleCount:m]) m >>= 1;
        atomic_store_explicit(&have[n], h = (uint8_t)m, memory_order_relaxed);
    }
    return h;
}
_Atomic uint32_t g_pfv_latch_key[PFV_LATCH_MAX];
_Atomic uint32_t g_pfv_latch_n;
void pfv_latch_add(MTLPixelFormat pf, MTLTextureType tt) {
    if (pfv_latched(pf, tt)) return;
    uint32_t k = pfv_latch_pack(pf, tt);
    uint32_t n = atomic_load_explicit(&g_pfv_latch_n, memory_order_relaxed);
    if (n >= PFV_LATCH_MAX) return;
    atomic_store_explicit(&g_pfv_latch_key[n], k, memory_order_relaxed);
    atomic_store_explicit(&g_pfv_latch_n, n + 1, memory_order_release);
}

// In-place upgrade: when the original texture was not created with PixelFormatView (off by default, to keep Apple GPU lossless compression) but a different-format view is needed, create a new one with the original spec + PixelFormatView, copy over every slice × level, and replace the registration.
// Count: across the 4 screens character select / camp / wilderness / combat, 17473 textures needed a different-format view 0 times, so this is a fallback and does not rely on predicting which textures need it
// The same upgrade adds render-target usage for a whole-level clear (clear_tex) of a texture made without it: Monster Hunter Rise clears a 32x80 packaged one

int rb_packed_shift(int f) {
    uint32_t pf = 0; uint8_t sw[4];
    if (!nvn_fmt_to_mtl(f, &pf, sw) || sw[0] == NVN_SWZ_R) return 0;
    return pf == MTLPixelFormatB5G6R5Unorm ? 11 : pf == MTLPixelFormatBGR5A1Unorm ? 10 : pf == MTLPixelFormatABGR4Unorm ? 4 : 0;
}
// Exchanges the 5-bit red and blue fields of a region's 16-bit texels in place (rows of wb bytes, row / img apart); green and alpha stay. Shift 4 (RGBA4) reverses the four nibbles. The same
// exchange both ways
void rb_swap_rows(uint8_t *p, size_t wb, size_t rows, size_t nz, size_t row, size_t img, int shift) {
    uint16_t m = (uint16_t)(31u | 31u << shift);
    for (size_t z = 0; z < nz; z++) for (size_t y = 0; y < rows; y++) {
        uint16_t *q = (uint16_t *)(p + z * img + y * row);
        if (shift == 4) for (size_t i = 0; i < wb / 2; i++) q[i] = (uint16_t)(q[i] << 12 | (q[i] & 0xf0u) << 4 | (q[i] >> 4 & 0xf0u) | q[i] >> 12);
        else for (size_t i = 0; i < wb / 2; i++) q[i] = (uint16_t)((q[i] & ~m) | (q[i] & 31u) << shift | (q[i] >> shift & 31u));
    }
}
// Three-component uncompressed formats (0x19–0x24: RGB8 / RGB16 / RGB32): Metal has no 3-component pixel formats, so the host holds them in the matching 4-component format
// (RGBA8 / RGBA16 / RGBA32, swizzled with alpha = 1 in nvn_fmt_to_mtl) and converts where bytes cross between guest memory and the host texture: uploads (pkg_upload_),
// buffer ↔ texture copies (rgb3_expand_gpu / rgb3_pack_gpu), and ReadTexels (rgb3_pack_rows). Returns the bytes per component (1, 2 or 4), or 0 for any other format.
int rgb3_comp_bytes(int f) {
    if (f >= NVN_FORMAT_RGB8 && f <= NVN_FORMAT_RGB8I) return 1;
    if (f >= NVN_FORMAT_RGB16F && f <= NVN_FORMAT_RGB16I) return 2;
    if (f >= NVN_FORMAT_RGB32F && f <= NVN_FORMAT_RGB32I) return 4;
    return 0;
}
// Encoded alpha = 1 bits for the 4th component when widening a 3-component format to its 4-component Metal equivalent.
uint32_t rgb3_alpha_bits(int f) {
    switch (f) {
        case NVN_FORMAT_RGB8: return 0xFFu;
        case NVN_FORMAT_RGB8SN: return 0x7Fu;
        case NVN_FORMAT_RGB16F: return 0x3C00u;
        case NVN_FORMAT_RGB16: return 0xFFFFu;
        case NVN_FORMAT_RGB16SN: return 0x7FFFu;
        case NVN_FORMAT_RGB32F: return 0x3F800000u;
        default: return 1u;   // RGB8UI/I, RGB16UI/I, RGB32UI/I: raw integer 1
    }
}
// Expands packed 3-component texels to 4-component in place within rows of `row` bytes (`row >= w * 4 * comp`, `row` aligned to `4 * comp`), setting alpha to `one`.
void rgb3_expand_rows(uint8_t *p, size_t w, size_t rows, size_t nz, size_t row, size_t img, int comp, uint32_t one) {
    for (size_t z = 0; z < nz; z++) for (size_t y = 0; y < rows; y++) {
        uint8_t *r = p + z * img + y * row;
        if (comp == 4) {
            uint32_t *q = (uint32_t *)r;
            for (size_t x = w; x-- > 0; ) {
                uint32_t c0 = q[3 * x], c1 = q[3 * x + 1], c2 = q[3 * x + 2];
                q[4 * x] = c0; q[4 * x + 1] = c1; q[4 * x + 2] = c2; q[4 * x + 3] = one;
            }
        } else if (comp == 2) {
            uint16_t *q = (uint16_t *)r;
            for (size_t x = w; x-- > 0; ) {
                uint16_t c0 = q[3 * x], c1 = q[3 * x + 1], c2 = q[3 * x + 2];
                q[4 * x] = c0; q[4 * x + 1] = c1; q[4 * x + 2] = c2; q[4 * x + 3] = (uint16_t)one;
            }
        } else {
            for (size_t x = w; x-- > 0; ) {
                uint8_t c0 = r[3 * x], c1 = r[3 * x + 1], c2 = r[3 * x + 2];
                r[4 * x] = c0; r[4 * x + 1] = c1; r[4 * x + 2] = c2; r[4 * x + 3] = (uint8_t)one;
            }
        }
    }
}
// Packs 4-component host texels back to 3-component guest rows.
void rgb3_pack_rows(uint8_t *dst, size_t drow, size_t dimg, const uint8_t *src, size_t srow, size_t simg, size_t w, size_t rows, size_t nz, int comp) {
    size_t sb = (size_t)comp * 4u, db = (size_t)comp * 3u;
    for (size_t z = 0; z < nz; z++) for (size_t y = 0; y < rows; y++) {
        const uint8_t *s = src + z * simg + y * srow;
        uint8_t *d = dst + z * dimg + y * drow;
        for (size_t x = 0; x < w; x++) memcpy(d + x * db, s + x * sb, db);
    }
}
void linear_copy_row(uint8_t *dst, const uint8_t *src, size_t size, size_t off, size_t bytes) {
    size_t n = off < size ? MIN(bytes, size - off) : 0;
    if (n) memcpy(dst, src + off, n);
    if (n < bytes) memset(dst + n, 0, bytes - n);
}

// ---------- Placement sparse textures ----------
// A sparse texture in a sparse virtual pool holds what the game mapped into it, tile by tile: Mario Kart World's terrain keeps six 8192x8192x68 arrays of 12 levels (two BC6H, 5,803 MB
// each made whole; four ASTC 8x8, 1,451 MB) in such pools and maps a small part of them. Made whole, the six took more than the 16 GB Mac had, and every command buffer failed with
// kIOGPUCommandBufferCallbackErrorOutOfMemory, so no frame was presented. NVN lays such a texture out in 64 KB tiles (nvn_tex.c level_walk; a tile is 64 KB of storage of its own,
// nvn_deswizzle_tile) of the same shape as Metal's 64 KB sparse tiles (256x256 texels of 16-byte blocks, 512x512 of ASTC 8x8, 128x128 of RGBA8, measured on an M6), and its mip tail starts at
// the same level (the first smaller than a tile). So it is made a Metal placement sparse texture: no memory until the replay maps a tile from a placement heap, which it does for each
// tile all of whose pages the game has mapped, uploading that tile's 64 KB; a tile the game unmaps is unmapped and its heap tile reused once the GPU is past it. Each layer's mip tail is
// one Metal tile, mapped and uploaded when the game has mapped all of its storage. Packaged and 3D textures go this way from SP_MIN up: smaller packaged ones keep the whole upload
// (pkg_upload_), which costs no mapping operations and keeps sparse_view's level clamp (Monster Hunter Rise's streamed clothes). GPU-written 2D / 2D-array sparse textures go this way at
// any size so GPU writes into a small staging texture (e.g., 512x512 SPARSE | COMPRESSIBLE) share physical heap tiles with any larger sparse texture that later maps the same pages.
pthread_mutex_t g_sp_mu = PTHREAD_MUTEX_INITIALIZER;
NSMutableArray *g_sp_heaps;     // id<MTLHeap>, SP_HEAP_TILES tiles each; a slot is heap × SP_HEAP_TILES + tile
static uint32_t *g_sp_free; static size_t g_sp_nfree, g_sp_freecap;
static struct sp_late *g_sp_late; static size_t g_sp_nlate, g_sp_latecap;
uint64_t g_sp_live; static uint64_t g_sp_peak;
static int sp_slot(uint32_t *out) {   // caller holds g_sp_mu
    uint64_t done = atomic_load(&g_done); size_t k = 0;
    for (size_t i = 0; i < g_sp_nlate; i++) {
        if (g_sp_late[i].fence > done) { g_sp_late[k++] = g_sp_late[i]; continue; }
        if (g_sp_nfree == g_sp_freecap) { g_sp_freecap = g_sp_freecap ? 2 * g_sp_freecap : 4096; g_sp_free = realloc_or_die(g_sp_free, g_sp_freecap * sizeof *g_sp_free, "the sparse tile list"); }
        g_sp_free[g_sp_nfree++] = g_sp_late[i].slot;
    }
    g_sp_nlate = k;
    if (!g_sp_nfree) {
        MTLHeapDescriptor *hd = [MTLHeapDescriptor new];
        hd.type = MTLHeapTypePlacement; hd.storageMode = MTLStorageModePrivate; hd.size = (NSUInteger)SP_HEAP_TILES * SP_TILE; hd.maxCompatiblePlacementSparsePageSize = MTLSparsePageSize64;
        id<MTLHeap> h = [g_dev newHeapWithDescriptor:hd];
        if (!h) { TEX_RED_ONCE(1, "cannot make a 64 MB placement heap for sparse tiles (%llu tiles mapped)", (unsigned long long)g_sp_live); return 0; }
        if (!g_sp_heaps) g_sp_heaps = [NSMutableArray array];
        uint32_t base = (uint32_t)g_sp_heaps.count * SP_HEAP_TILES; [g_sp_heaps addObject:h]; res_add(h);
        if (g_sp_freecap < g_sp_nfree + SP_HEAP_TILES) { g_sp_freecap = g_sp_nfree + SP_HEAP_TILES; g_sp_free = realloc_or_die(g_sp_free, g_sp_freecap * sizeof *g_sp_free, "the sparse tile list"); }
        for (uint32_t i = SP_HEAP_TILES; i-- > 0;) g_sp_free[g_sp_nfree++] = base + i;   // taken from the front of the heap first
        MLOG("sparse tiles: placement heap %lu (64 MB), %llu tiles mapped", (unsigned long)g_sp_heaps.count, (unsigned long long)g_sp_live);
    }
    *out = g_sp_free[--g_sp_nfree]; if (++g_sp_live > g_sp_peak) g_sp_peak = g_sp_live;
    *sp_tl_of(*out) = (sp_tl){.rc = 1};
    return 1;
}
static void sp_slot_free(uint32_t slot) {   // caller holds g_sp_mu; the GPU may still read the tile through work committed so far and the submission being built
    if (g_sp_nlate == g_sp_latecap) { g_sp_latecap = g_sp_latecap ? 2 * g_sp_latecap : 1024; g_sp_late = realloc_or_die(g_sp_late, g_sp_latecap * sizeof *g_sp_late, "the sparse tile list"); }
    g_sp_late[g_sp_nlate++] = (struct sp_late){slot, atomic_load(&g_fence) + 1}; g_sp_live--;
}
// 16 KB placement heaps for 3D placement sparse textures: Metal's 3D sparse tiles have depth 1, and at 16 KB their XY extent is an exact multiple of NVN's 64 KB 3D tile (2x2 for 4/8/16-byte
// blocks, 4x2 or 2x4 for 1/2-byte blocks), against 4x4 at 64 KB. Allocated in SP16_UNIT (16 x 16 KB = 256 KB) blocks so a 16-slice Z slab maps in one updateTextureMappings op.
NSMutableArray *g_sp16_heaps;   // id<MTLHeap>, SP16_HEAP_UNITS units each (MTLSparsePageSize16)
static uint32_t *g_sp16_free; static size_t g_sp16_nfree, g_sp16_freecap;
struct sp_late *g_sp16_late; size_t g_sp16_nlate; static size_t g_sp16_latecap;
uint64_t g_sp16_live; static uint64_t g_sp16_peak;   // live / peak 256 KB units
int sp16_slot(uint32_t *out) {   // caller holds g_sp_mu
    uint64_t done = atomic_load(&g_done); size_t k = 0;
    for (size_t i = 0; i < g_sp16_nlate; i++) {
        if (g_sp16_late[i].fence > done) { g_sp16_late[k++] = g_sp16_late[i]; continue; }
        if (g_sp16_nfree == g_sp16_freecap) { g_sp16_freecap = g_sp16_freecap ? 2 * g_sp16_freecap : 256; g_sp16_free = realloc_or_die(g_sp16_free, g_sp16_freecap * sizeof *g_sp16_free, "the 3D sparse tile list"); }
        g_sp16_free[g_sp16_nfree++] = g_sp16_late[i].slot;
    }
    g_sp16_nlate = k;
    if (!g_sp16_nfree) {
        MTLHeapDescriptor *hd = [MTLHeapDescriptor new];
        hd.type = MTLHeapTypePlacement; hd.storageMode = MTLStorageModePrivate; hd.size = (NSUInteger)SP16_HEAP_UNITS * SP16_UNIT * SP16_PAGE; hd.maxCompatiblePlacementSparsePageSize = MTLSparsePageSize16;
        id<MTLHeap> h = [g_dev newHeapWithDescriptor:hd];
        if (!h) { TEX_RED_ONCE(1, "cannot make a 64 MB 16 KB placement heap for 3D sparse tiles (%llu MB mapped)", (unsigned long long)(g_sp16_live * SP16_UNIT * SP16_PAGE >> 20)); return 0; }
        if (!g_sp16_heaps) g_sp16_heaps = [NSMutableArray array];
        uint32_t base = (uint32_t)g_sp16_heaps.count * SP16_HEAP_UNITS; [g_sp16_heaps addObject:h]; res_add(h);
        if (g_sp16_freecap < g_sp16_nfree + SP16_HEAP_UNITS) { g_sp16_freecap = g_sp16_nfree + SP16_HEAP_UNITS; g_sp16_free = realloc_or_die(g_sp16_free, g_sp16_freecap * sizeof *g_sp16_free, "the 3D sparse tile list"); }
        for (uint32_t i = SP16_HEAP_UNITS; i-- > 0;) g_sp16_free[g_sp16_nfree++] = base + i;
        MLOG("sparse tiles (3D): placement heap %lu (64 MB), %llu MB mapped", (unsigned long)g_sp16_heaps.count, (unsigned long long)(g_sp16_live * SP16_UNIT * SP16_PAGE >> 20));
    }
    *out = g_sp16_free[--g_sp16_nfree]; if (++g_sp16_live > g_sp16_peak) g_sp16_peak = g_sp16_live;
    return 1;
}
void sp16_slot_free(uint32_t unit) {   // caller holds g_sp_mu
    if (g_sp16_nlate == g_sp16_latecap) { g_sp16_latecap = g_sp16_latecap ? 2 * g_sp16_latecap : 256; g_sp16_late = realloc_or_die(g_sp16_late, g_sp16_latecap * sizeof *g_sp16_late, "the 3D sparse tile list"); }
    g_sp16_late[g_sp16_nlate++] = (struct sp_late){unit, atomic_load(&g_fence) + 1}; g_sp16_live--;
}
// Shared tiles. On hardware a sparse texture's content is the physical memory the game maps, and a game may map one physical page at several places at once: Mario Kart World maps each page of
// its sparse pools at about three (976 MB of memory behind 2,959 MB of mappings in a race), always in textures of one format: its RGBA8 SNORM 3072² and 6144² arrays (which the GPU draws into)
// with each other, its BC6H and ASTC 8x8 terrain arrays within themselves. A tile whose 16 pages are consecutive physical memory takes the heap tile of that memory and format, so every place
// that maps it maps the same heap tile, as the hardware's page table does: one copy where there were three, and a GPU write through one place shows at the others. Metal reads one heap tile
// through several textures only without lossless compression, which no placement sparse texture has (sparse_make). A slot counts the places mapping it. Until the GPU draws through a texture
// that maps it (sparse_gpu_wrote) a slot is a copy of the memory: each new place uploads it again, as the memory may have changed in ways no fault shows (the GPU writing it as a buffer), and it
// goes back when no place maps it. A drawn slot holds what the memory does not: no new place uploads it unless the CPU wrote the memory since, and it stays while its physical pool lives, as the
// memory would, going back at the pool's Finalize (mtl_sp_phys_gone). The tail, tiles of scattered pages and tiles cut by the level's edge (only part of the tile is uploaded) keep a slot of their own
// sp_tl, per slot: p the physical memory a shared slot stands for (0: one place's own); stamp its content's dirty-page stamp; drawn: the GPU wrote through a place that mapped it
sp_tl *g_sp_tl; size_t g_sp_ntl;
static uint32_t *g_sp_ph; static size_t g_sp_phcap, g_sp_phn;   // physical memory and format → slot + 1, linear probing
uint64_t g_sp_shared;   // shared slots
sp_tl *sp_tl_of(uint32_t slot) {   // caller holds g_sp_mu
    if (slot >= g_sp_ntl) { size_t n = ((size_t)slot / SP_HEAP_TILES + 1) * SP_HEAP_TILES; g_sp_tl = realloc_or_die(g_sp_tl, n * sizeof *g_sp_tl, "the sparse tile table"); memset(g_sp_tl + g_sp_ntl, 0, (n - g_sp_ntl) * sizeof *g_sp_tl); g_sp_ntl = n; }
    return &g_sp_tl[slot];
}
static size_t sp_ph_at(uintptr_t p, int fmt) { return (size_t)((((uint64_t)p >> 16) ^ (uint64_t)fmt * 0x9E3779B97F4A7C15ull) * 0x9E3779B97F4A7C15ull >> 20) & (g_sp_phcap - 1); }
static uint32_t sp_ph_find(uintptr_t p, int fmt) {   // caller holds g_sp_mu; → slot, or ~0u
    if (!g_sp_phcap) return ~0u;
    for (size_t i = sp_ph_at(p, fmt);; i = (i + 1) & (g_sp_phcap - 1)) { uint32_t e = g_sp_ph[i]; if (!e) return ~0u; if (g_sp_tl[e - 1].p == p && g_sp_tl[e - 1].fmt == fmt) return e - 1; }
}
static void sp_ph_put(uint32_t slot) {   // caller holds g_sp_mu
    if (2 * (g_sp_phn + 1) > g_sp_phcap) {
        uint32_t *old = g_sp_ph; size_t oc = g_sp_phcap; g_sp_phcap = oc ? 2 * oc : 4096;
        if (!(g_sp_ph = calloc(g_sp_phcap, sizeof *g_sp_ph))) MDIE("the shared sparse tile table");
        for (size_t i = 0; i < oc; i++) if (old[i]) { size_t j = sp_ph_at(g_sp_tl[old[i] - 1].p, g_sp_tl[old[i] - 1].fmt); while (g_sp_ph[j]) j = (j + 1) & (g_sp_phcap - 1); g_sp_ph[j] = old[i]; }
        free(old);
    }
    size_t j = sp_ph_at(g_sp_tl[slot].p, g_sp_tl[slot].fmt); while (g_sp_ph[j]) j = (j + 1) & (g_sp_phcap - 1);
    g_sp_ph[j] = slot + 1; g_sp_phn++; g_sp_shared++;
}
static void sp_ph_del(uint32_t slot) {   // caller holds g_sp_mu; backward-shift deletion
    size_t i = sp_ph_at(g_sp_tl[slot].p, g_sp_tl[slot].fmt); while (g_sp_ph[i] && g_sp_ph[i] != slot + 1) i = (i + 1) & (g_sp_phcap - 1);
    if (!g_sp_ph[i]) return;
    g_sp_ph[i] = 0; g_sp_phn--; g_sp_shared--;
    for (size_t j = (i + 1) & (g_sp_phcap - 1); g_sp_ph[j]; j = (j + 1) & (g_sp_phcap - 1)) {
        size_t h = sp_ph_at(g_sp_tl[g_sp_ph[j] - 1].p, g_sp_tl[g_sp_ph[j] - 1].fmt);
        if ((j > i && (h <= i || h > j)) || (j < i && h <= i && h > j)) { g_sp_ph[i] = g_sp_ph[j]; g_sp_ph[j] = 0; i = j; }
    }
}
static void sp_release(uint32_t slot) {   // caller holds g_sp_mu: one place stops mapping the slot
    sp_tl *e = sp_tl_of(slot);
    if (e->rc && --e->rc) return;
    if (e->p && e->drawn) return;   // the GPU's content, which only this slot holds: it stays for the next place that maps that memory
    if (e->p) sp_ph_del(slot);
    *e = (sp_tl){0}; sp_slot_free(slot);
}
void mtl_sp_phys_gone(const void *mem, uint64_t size) {
    uintptr_t lo = (uintptr_t)mem, hi = lo + size;
    pthread_mutex_lock(&g_sp_mu);
    for (size_t i = 0; g_sp_phn && i < g_sp_phcap; i++) {
        uint32_t e = g_sp_ph[i]; if (!e) continue;
        sp_tl *t = &g_sp_tl[e - 1]; if (t->p < lo || t->p >= hi) continue;
        sp_ph_del(e - 1); i--;   // the deletion may shift a later entry into slot i. No new pool over this memory finds it: a place still mapping it moves off at its next look
        if (t->rc) { t->p = 0; t->drawn = 0; } else { *t = (sp_tl){0}; sp_slot_free(e - 1); }
    }
    pthread_mutex_unlock(&g_sp_mu);
}

// Per-NvSparse 64 KB physical-block → mapped-tile index (CPU-uploaded placement sparse textures, !gpu).
// A host-page-aligned address pg from nvn_dirty_sparse_log_take has (pg >> 16) matching every 64 KB block overlapped by its tile
// (host page size 16 KB divides 64 KB), so sparse_look and treg_sparse_notes touch only tiles whose backing memory was written.
@implementation NvSparse
- (void)dealloc {
    pthread_mutex_lock(&g_sp_mu);
    if (is3d) { for (size_t i = 0, n = (size_t)ncols * col_units; col_slot && i < n; i++) if (col_slot[i]) sp16_slot_free(col_slot[i] - 1); }
    else { for (uint32_t i = 0; slot && i < layers * per_layer; i++) if (slot[i]) sp_release(slot[i] - 1); }
    pthread_mutex_unlock(&g_sp_mu);
    free(slot); free(mapped3d); free(col_slot); free(col_rc); free(nmap);
    free(tile_phead); free(pnodes); free(pbuckets);
}
@end

int sp_cmp(const void *a, const void *b) { uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b; return x < y ? -1 : x > y; }
static int sp_u32_cmp(const void *a, const void *b) { uint32_t x = *(const uint32_t *)a, y = *(const uint32_t *)b; return x < y ? -1 : x > y; }
static inline uint32_t sp_pidx_hash(uint64_t blk, uint32_t cap) { return (uint32_t)((blk * 0x9E3779B97F4A7C15ull) >> 32) & (cap - 1); }
static void sp_pidx_grow_buckets(NvSparse *s) {
    uint32_t ncap = s->pbucket_cap ? s->pbucket_cap * 2 : 256;
    int32_t *nb = malloc(ncap * sizeof *nb);
    if (!nb) MDIE("sparse tile physical buckets");
    for (uint32_t i = 0; i < ncap; i++) nb[i] = -1;
    for (uint32_t i = 0; i < s->pbucket_cap; i++) {
        for (int32_t cur = s->pbuckets[i]; cur >= 0;) {
            int32_t nxt = s->pnodes[cur].hnext;
            uint32_t b = sp_pidx_hash(s->pnodes[cur].blk, ncap);
            s->pnodes[cur].hnext = nb[b];
            nb[b] = cur;
            cur = nxt;
        }
    }
    free(s->pbuckets); s->pbuckets = nb; s->pbucket_cap = ncap;
}
static void sp_pidx_clear(NvSparse *s, uint32_t tidx) {
    if (!s->tile_phead) return;
    int32_t cur = s->tile_phead[tidx];
    if (cur < 0) return;
    s->tile_phead[tidx] = -1;
    while (cur >= 0) {
        int32_t tnext = s->pnodes[cur].tnext;
        uint32_t b = sp_pidx_hash(s->pnodes[cur].blk, s->pbucket_cap);
        int32_t *pp = &s->pbuckets[b];
        while (*pp >= 0 && *pp != cur) pp = &s->pnodes[*pp].hnext;
        if (*pp == cur) *pp = s->pnodes[cur].hnext;
        s->pnodes[cur].hnext = s->pfree;
        s->pnodes[cur].tnext = -1;
        s->pfree = cur;
        s->pnode_n--;
        cur = tnext;
    }
}
static void sp_pidx_add_blk(NvSparse *s, uint32_t tidx, uint64_t blk) {
    if (!s->tile_phead) return;
    for (int32_t cur = s->tile_phead[tidx]; cur >= 0; cur = s->pnodes[cur].tnext)
        if (s->pnodes[cur].blk == blk) return;
    if (!s->pbucket_cap || (s->pnode_n + 1) * 2 > s->pbucket_cap) sp_pidx_grow_buckets(s);
    int32_t idx = s->pfree;
    if (idx >= 0) {
        s->pfree = s->pnodes[idx].hnext;
    } else {
        if (s->pnode_used == s->pnode_cap) {
            uint32_t nc = s->pnode_cap ? s->pnode_cap * 2 : 256;
            s->pnodes = realloc_or_die(s->pnodes, nc * sizeof *s->pnodes, "sparse tile physical nodes");
            s->pnode_cap = nc;
        }
        idx = (int32_t)s->pnode_used++;
    }
    uint32_t b = sp_pidx_hash(blk, s->pbucket_cap);
    s->pnodes[idx] = (sp_blk_ent){ .blk = blk, .tidx = tidx, .hnext = s->pbuckets[b], .tnext = s->tile_phead[tidx] };
    s->pbuckets[b] = idx;
    s->tile_phead[tidx] = idx;
    s->pnode_n++;
}
static void sp_pidx_set_contig(NvSparse *s, uint32_t tidx, uintptr_t p) {
    sp_pidx_clear(s, tidx);
    uint64_t b0 = (uint64_t)p >> 16, b1 = ((uint64_t)p + SP_TILE - 1) >> 16;
    sp_pidx_add_blk(s, tidx, b0);
    if (b1 != b0) sp_pidx_add_blk(s, tidx, b1);
}
static void sp_pidx_set_vrange(NvSparse *s, uint32_t tidx, const void *pool, uint64_t a, uint64_t n) {
    sp_pidx_clear(s, tidx);
    if (!s->tile_phead || !n) return;
    uint64_t lo = a & ~0xFFFull, hi = (a + n + 0xFFFu) & ~0xFFFull;
    size_t np = (size_t)((hi - lo) >> 12);
    const uint8_t *stk[64];
    const uint8_t **ph = np <= 64 ? stk : malloc(np * sizeof *ph);
    if (!ph) MDIE("sparse tile physical pages");
    if (nvn_sparse_pages(pool, lo, hi - lo, ph)) {
        for (size_t k = 0; k < np; k++) if (ph[k]) sp_pidx_add_blk(s, tidx, (uint64_t)(uintptr_t)ph[k] >> 16);
    }
    if (ph != stk) free(ph);
}
int sp_dedup_blks(const uintptr_t *pgs, int npg, uint64_t *blks) {
    int nb = 0;
    for (int i = 0; i < npg; i++) {
        uint64_t b = (uint64_t)pgs[i] >> 16;
        if (nb && blks[nb - 1] == b) continue;
        blks[nb++] = b;
    }
    if (nb > 1) {
        qsort(blks, (size_t)nb, sizeof *blks, sp_cmp);
        int w = 1;
        for (int i = 1; i < nb; i++) if (blks[i] != blks[w - 1]) blks[w++] = blks[i];
        nb = w;
    }
    return nb;
}
int sp_pidx_has_any(const NvSparse *s, const uint64_t *blks, int nblks) {
    if (!s || !s->pbucket_cap || !s->pnode_n) return 0;
    for (int i = 0; i < nblks; i++) {
        uint64_t blk = blks[i];
        for (int32_t cur = s->pbuckets[sp_pidx_hash(blk, s->pbucket_cap)]; cur >= 0; cur = s->pnodes[cur].hnext)
            if (s->pnodes[cur].blk == blk) return 1;
    }
    return 0;
}
static size_t sp_pidx_collect(const NvSparse *s, const uint64_t *blks, int nblks, uint32_t *stk, size_t stk_cap, uint32_t **out) {
    *out = stk;
    if (!s || !s->pbucket_cap || !s->pnode_n) return 0;
    size_t n = 0, cap = stk_cap;
    uint32_t *buf = stk;
    for (int i = 0; i < nblks; i++) {
        uint64_t blk = blks[i];
        for (int32_t cur = s->pbuckets[sp_pidx_hash(blk, s->pbucket_cap)]; cur >= 0; cur = s->pnodes[cur].hnext) {
            if (s->pnodes[cur].blk != blk) continue;
            if (n == cap) {
                size_t ncap = cap * 2;
                uint32_t *nb = buf == stk ? malloc(ncap * sizeof *nb) : realloc(buf, ncap * sizeof *nb);
                if (!nb) MDIE("sparse dirty tile list");
                if (buf == stk) memcpy(nb, stk, n * sizeof *nb);
                buf = nb; cap = ncap;
            }
            buf[n++] = s->pnodes[cur].tidx;
        }
    }
    if (n > 1) {
        qsort(buf, n, sizeof *buf, sp_u32_cmp);
        size_t w = 1;
        for (size_t i = 1; i < n; i++) if (buf[i] != buf[w - 1]) buf[w++] = buf[i];
        n = w;
    }
    *out = buf;
    return n;
}

// A placement sparse texture for t, or nil when it does not qualify: a 2D texture, 2D array or 3D texture in a sparse pool, laid out in tiles compatible with Metal's, each tiled level
// whole tiles, its tail fitting Metal's tail, and at least SP_MIN made whole for packaged or 3D textures. gpu: one the GPU writes (tex_mtl_'s GPU texture path, tex_desc(t, 0)), whose tiles get no upload
NvSparse *sparse_make(const tex_t *t, int gpu, __strong id<MTLTexture> *made) {
    static int on = -1; if (on < 0) { const char *e = getenv("DM_NVN_SPARSE_TILES"); on = !e || atoi(e); }
    int is3d = t->d.target == NVN_TEXTURE_TARGET_3D;
    if (!on || !t->pool || !nvn_sparse_pool(t->pool) || !t->mem || (!is3d && t->d.target != NVN_TEXTURE_TARGET_2D && t->d.target != 4) || t->d.samples > 1 || rb_packed_shift(t->d.format) || rgb3_comp_bytes(t->d.format)) return nil;
    uint32_t tw, th, td; int n = nvn_tex_sparse_tiles(&t->d, &tw, &th, &td);
    if (n <= 0 || n > 15 || t->d.levels > 16 || (is3d ? (td != 16 && td != 32) : td != 1)) return nil;
    MTLTextureDescriptor *d = tx_tex_desc(t, !gpu); if (!d) return nil;
    MTLSparsePageSize psz = is3d ? MTLSparsePageSize16 : MTLSparsePageSize64;
    MTLSize ms = [g_dev sparseTileSizeWithTextureType:d.textureType pixelFormat:d.pixelFormat sampleCount:1 sparsePageSize:psz];
    if (is3d) {
        if (!ms.width || !ms.height || ms.depth != 1 || ms.width < tw || ms.height < th || (ms.width % tw) || (ms.height % th)) {
            static int nl; if (nl++ < 4) MLOG("sparse 3D texture ser=%llu format %#x: Metal's 16 KB tile %lux%lux%lu is incompatible with NVN's %ux%ux%u, made whole",
                                              (unsigned long long)t->serial, t->d.format, (unsigned long)ms.width, (unsigned long)ms.height, (unsigned long)ms.depth, tw, th, td);
            return nil;
        }
    } else if (ms.width != tw || ms.height != th || ms.depth != 1) {
        static int nl; if (nl++ < 4) MLOG("sparse texture ser=%llu format %#x: Metal's tile %lux%lu is not NVN's %ux%u, made whole", (unsigned long long)t->serial, t->d.format, (unsigned long)ms.width, (unsigned long)ms.height, tw, th);
        return nil;
    }
    MTLSizeAndAlign sa = [g_dev heapTextureSizeAndAlignWithDescriptor:d];
    if ((!gpu || is3d) && sa.size < SP_MIN) return nil;
    NvSparse *s = [NvSparse new];
    s->gpu = gpu; s->is3d = (uint8_t)is3d; s->tw = tw; s->th = th; s->td = td; s->ntiled = (uint32_t)n; s->levels = (uint32_t)d.mipmapLevelCount; s->layers = is3d ? 1u : (uint32_t)MAX(d.arrayLength, 1u); s->layer_size = t->L.layer_size;
    if (is3d) { s->mtw = (uint32_t)ms.width; s->mth = (uint32_t)ms.height; s->rx = s->mtw / tw; s->ry = s->mth / th; s->col_units = td / SP16_UNIT; }
    uint32_t k = 0, mk = 0;
    for (uint32_t l = 0; l < s->ntiled; l++) {
        uint32_t w, h, z; tex_lsize(t, l, &w, &h, &z);
        s->tiles_x[l] = (w + tw - 1) / tw; s->tiles_y[l] = (h + th - 1) / th; s->tiles_z[l] = is3d ? (z + td - 1) / td : 1u;
        s->loff_t[l] = k; uint64_t cnt = (uint64_t)s->tiles_x[l] * s->tiles_y[l] * s->tiles_z[l]; k += (uint32_t)cnt;
        s->loff[l] = nvn_tex_level_offset(&t->d, l);
        uint64_t next = l + 1 < s->levels ? nvn_tex_level_offset(&t->d, l + 1) : s->layer_size;
        if (next - s->loff[l] != cnt * SP_TILE) { static int nl; if (nl++ < 4) MLOG("sparse texture ser=%llu: level %u is not whole tiles (%#llx bytes), made whole", (unsigned long long)t->serial, l, (unsigned long long)(next - s->loff[l])); return nil; }
        if (is3d) {
            s->mtiles_x[l] = (w + s->mtw - 1) / s->mtw; s->mtiles_y[l] = (h + s->mth - 1) / s->mth;
            s->mloff[l] = mk; mk += s->mtiles_x[l] * s->mtiles_y[l] * s->tiles_z[l];
        }
    }
    s->tail_at = k; s->per_layer = k + (s->ntiled < s->levels);
    s->ncols = mk + (is3d && s->ntiled < s->levels);
    s->tail_off = s->ntiled < s->levels ? nvn_tex_level_offset(&t->d, s->ntiled) : s->layer_size;
    // Every usage a later view or clear would ask for from the start: an upgrade (tex_upgrade) would have to remake the texture whole. A sparse texture gets no lossless compression from them to lose,
    // and without optimized contents no metadata for the whole texture either (184 MB for an 8192x8192x68 RGBA8 array on an M6)
    d.placementSparsePageSize = psz; d.allowGPUOptimizedContents = NO;
    d.usage |= MTLTextureUsagePixelFormatView | (fmt_compressed(t->d.format) ? 0 : MTLTextureUsageRenderTarget);
    if (dm_sdk_ounce() && !fmt_compressed(t->d.format) && !fmt_depth(t->d.format) && !(t->d.flags & NVN_TEXTURE_FLAGS_VIDEO_DECODE) &&
        tx_img_pool_writable_format(d.pixelFormat, t->d.target))
        d.usage |= MTLTextureUsageShaderWrite | (pf_atomic(d.pixelFormat) ? MTLTextureUsageShaderAtomic : 0);
    id<MTLTexture> mt = [g_dev newTextureWithDescriptor:d];
    if (!mt) { TEX_RED_ONCE(2, "cannot make a placement sparse texture %ux%ux%u format %#x", t->d.width, t->d.height, t->d.depth, t->d.format); return nil; }
    if (s->ntiled < s->levels) {   // with no tail (every level tiled) Metal's tail lies past the last level
        int tail_ok = is3d ? (mt.firstMipmapInTail == s->ntiled && mt.tailSizeInBytes && (mt.tailSizeInBytes % SP16_PAGE) == 0 && mt.tailSizeInBytes <= (NSUInteger)SP16_UNIT * SP16_PAGE)
                           : (mt.firstMipmapInTail == s->ntiled && mt.tailSizeInBytes == SP_TILE);
        if (!tail_ok) {
            static int nl; if (nl++ < 4) MLOG("sparse texture ser=%llu: Metal's tail starts at level %lu (%lu bytes), NVN's at %u, made whole", (unsigned long long)t->serial, (unsigned long)mt.firstMipmapInTail, (unsigned long)mt.tailSizeInBytes, s->ntiled);
            return nil;
        }
    }
    s->tex = mt; *made = mt; tex_meta_set(mt, t, TEX_META_SPARSE_PLACED, gpu); res_add(mt);
    if (is3d) {
        s->mapped3d = calloc(s->per_layer, sizeof *s->mapped3d);
        s->col_slot = calloc((size_t)s->ncols * s->col_units, sizeof *s->col_slot);
        s->col_rc = calloc(s->ncols, sizeof *s->col_rc);
        s->nmap = calloc(s->ntiled + 1, sizeof *s->nmap);
        if (!s->mapped3d || !s->col_slot || !s->col_rc || !s->nmap) MDIE("3D sparse texture tile table");
    } else {
        s->slot = calloc((size_t)s->layers * s->per_layer, sizeof *s->slot); s->nmap = calloc(s->ntiled + 1, sizeof *s->nmap);
        if (!s->slot || !s->nmap) MDIE("sparse texture tile table");
    }
    s->pfree = -1;
    if (!gpu) {
        size_t ntiles = (size_t)s->layers * s->per_layer;
        s->tile_phead = malloc(ntiles * sizeof *s->tile_phead);
        if (!s->tile_phead) MDIE("sparse tile physical index");
        for (size_t ti = 0; ti < ntiles; ti++) s->tile_phead[ti] = -1;
    }
    s->gen = 0; s->stamp = 0;
    static int nl; if (nl++ < 20) MLOG("sparse texture ser=%llu %ux%ux%u format %#x levels %u: placement sparse%s%s, %u tiles%s (%llu MB made whole)", (unsigned long long)t->serial, t->d.width, t->d.height, is3d ? t->d.depth : s->layers,
                                        t->d.format, s->levels, is3d ? " 3D (16 KB)" : "", gpu ? " (GPU-written)" : "", s->per_layer, is3d ? "" : " a layer", (unsigned long long)(sa.size >> 20));
    return s;
}

typedef struct { id<MTLHeap> heap; MTL4UpdateSparseTextureMappingOperation *op; size_t n, cap; } sp_ops;
static void sp_op(sp_ops *o, MTL4UpdateSparseTextureMappingOperation x) {
    if (o->n == o->cap) { o->cap = o->cap ? 2 * o->cap : 64; o->op = realloc_or_die(o->op, o->cap * sizeof *o->op, "the sparse mapping operations"); }
    o->op[o->n++] = x;
}
// One look at a texture's tiles: the mapping operations by heap (unmaps, with no heap, last) and the staging of what is uploaded
typedef struct { NvSparse *s; const tex_t *t; id<MTLTexture> tex; sp_ops *ops; uint32_t nheaps; uint8_t *tile, *tail; id<MTLBuffer> stg, zb; size_t stg_off; uint64_t up, unmapped, stamp; int bw, bh, bpb, force, blitted, need_bar; } sp_look;
static void sp_stg(sp_look *c, size_t n) {
    if (c->stg && c->stg_off + n <= c->stg.length) return;
    c->stg = [g_dev newBufferWithLength:MAX((size_t)8 << 20, n) options:MTLResourceStorageModeShared]; if (!c->stg) MDIE("sparse upload staging");
    tx_up_begin(); res_add(c->stg); tx_up_keep_obj(c->stg, 0); c->stg_off = 0;
}
static void sp_zero_3d(sp_look *c, uint32_t l, uint32_t ox, uint32_t oy, uint32_t oz, uint32_t cw, uint32_t ch, uint32_t cz) {
    if (!cw || !ch || !cz || !c->zb) return;
    size_t pitch = (size_t)((cw + c->bw - 1) / c->bw) * c->bpb, rows = (ch + c->bh - 1) / c->bh, img = pitch * rows;
    if (img * cz > c->zb.length) return;
    tx_up_begin();
    tx_up_blit_at(c->zb, 0, pitch, img, MTLSizeMake(cw, ch, cz), c->tex, 0, l, MTLOriginMake(ox, oy, oz), 0);
    c->blitted = 1;
}
// Tile i of a 3D placement sparse texture (the tail at s->tail_at): up to rx x ry NVN tiles in one Z slab share a Metal 16 KB slab-column (col_rc), mapped in 16-slice units.
// Newly mapped columns and partially unmapped quadrants are zeroed from zero_buf so unmapped NVN tiles always read 0. Caller holds g_sp_mu.
static void sp_tile_3d(sp_look *c, uint32_t i) {
    NvSparse *s = c->s; const tex_t *t = c->t;
    int is_tail = i == s->tail_at;
    if (is_tail) {
        uint64_t a = (uint64_t)(uintptr_t)t->mem + s->tail_off, n = s->layer_size - s->tail_off;
        uint32_t col = s->ncols - 1; uint32_t *cs = &s->col_slot[(size_t)col * s->col_units];
        int st = nvn_sparse_tile_state(t->pool, a, n, s->gen, s->stamp); if (st < 0) st = 0;
        if (!(st & 1)) {
            if (s->mapped3d[i]) {
                sp_op(&c->ops[c->nheaps], (MTL4UpdateSparseTextureMappingOperation){MTLSparseTextureMappingModeUnmap, MTLRegionMake3D(0, 0, 0, 1, 1, 1), s->ntiled, 0, 0});
                sp16_slot_free(cs[0] - 1); cs[0] = 0; s->col_rc[col] = 0; s->mapped3d[i] = 0; s->nmap[s->ntiled]--; c->unmapped++;
                if (!s->gpu) sp_pidx_clear(s, i);
            }
            return;
        }
        if (s->mapped3d[i]) {
            if (s->gpu) return;
            if (!c->force && !(st & 2)) return;
        } else {
            uint32_t unit; if (!sp16_slot(&unit)) return;
            uint32_t hi = unit / SP16_HEAP_UNITS; if (hi >= c->nheaps) { TEX_RED_ONCE(3, "sparse tiles: more than 64 heaps made in one look"); sp16_slot_free(unit); return; }
            c->ops[hi].heap = g_sp16_heaps[hi];
            sp_op(&c->ops[hi], (MTL4UpdateSparseTextureMappingOperation){MTLSparseTextureMappingModeMap, MTLRegionMake3D(0, 0, 0, 1, 1, 1), s->ntiled, 0, (unit % SP16_HEAP_UNITS) * SP16_UNIT});
            cs[0] = unit + 1; s->col_rc[col] = 1; s->mapped3d[i] = 1; s->nmap[s->ntiled]++;
            if (s->gpu) { c->up++; return; }
        }
        sp_pidx_set_vrange(s, i, t->pool, a, n);
        nvn_sparse_protect_tile(t->pool, a, n);
        c->tail = realloc_or_die(c->tail, n, "the sparse tail copy");
        nvn_sparse_copy(t->pool, c->tail, a, n);
        for (uint32_t tl = s->ntiled; tl < s->levels; tl++) {
            uint32_t w, h, z; tex_lsize(t, tl, &w, &h, &z); size_t pitch = (size_t)((w + c->bw - 1) / c->bw) * c->bpb, rows = (h + c->bh - 1) / c->bh, img = pitch * rows;
            sp_stg(c, img * z);
            if (nvn_deswizzle_from(&t->d, tl, 0, c->tail, s->tail_off, (uint8_t *)c->stg.contents + c->stg_off, pitch)) { TEX_RED_ONCE(4, "sparse tail level %u of format %#x not decoded", tl, t->d.format); break; }
            tx_up_blit_at(c->stg, c->stg_off, pitch, img, MTLSizeMake(w, h, z), c->tex, 0, tl, MTLOriginMake(0, 0, 0), 0); c->stg_off += (img * z + 255) & ~(size_t)255; c->blitted = 1;
        }
        c->up++; return;
    }
    uint32_t l = 0; while (l + 1 < s->ntiled && i >= s->loff_t[l + 1]) l++;
    uint32_t j = i - s->loff_t[l], plane = s->tiles_x[l] * s->tiles_y[l], tz = j / plane, rem = j % plane, ty = rem / s->tiles_x[l], tx = rem % s->tiles_x[l];
    uint32_t mtx = tx / s->rx, mty = ty / s->ry, col = s->mloff[l] + (tz * s->mtiles_y[l] + mty) * s->mtiles_x[l] + mtx;
    uint32_t *cs = &s->col_slot[(size_t)col * s->col_units];
    uint32_t lw, lh, ld; tex_lsize(t, l, &lw, &lh, &ld);
    uint32_t x0 = tx * s->tw, y0 = ty * s->th, z0 = tz * s->td;
    uint32_t cw = MIN(s->tw, lw - x0), ch = MIN(s->th, lh - y0), cz = MIN(s->td, ld - z0);
    uint64_t a = (uint64_t)(uintptr_t)t->mem + s->loff[l] + (uint64_t)j * SP_TILE;
    int st = nvn_sparse_tile_state(t->pool, a, SP_TILE, s->gen, s->stamp); if (st < 0) st = 0;
    if (!(st & 1)) {
        if (!s->mapped3d[i]) return;
        s->mapped3d[i] = 0; s->nmap[l]--; c->unmapped++;
        if (!s->gpu) sp_pidx_clear(s, i);
        if (--s->col_rc[col] == 0) {
            for (uint32_t u = 0; u < s->col_units; u++) if (cs[u]) {
                uint32_t uz = z0 + u * SP16_UNIT, dz = MIN(SP16_UNIT, ld - uz);
                sp_op(&c->ops[c->nheaps], (MTL4UpdateSparseTextureMappingOperation){MTLSparseTextureMappingModeUnmap, MTLRegionMake3D(mtx, mty, uz, 1, 1, dz), l, 0, 0});
                sp16_slot_free(cs[u] - 1); cs[u] = 0;
            }
        } else if (!s->gpu) {
            sp_zero_3d(c, l, x0, y0, z0, cw, ch, cz);
        }
        return;
    }
    if (s->mapped3d[i]) {
        if (s->gpu) return;
        if (!c->force && !(st & 2)) return;
    } else {
        if (s->col_rc[col] == 0) {
            uint32_t got[2] = {0, 0}, ngot = 0;
            for (uint32_t u = 0; u < s->col_units && z0 + u * SP16_UNIT < ld; u++) {
                uint32_t unit; if (!sp16_slot(&unit)) { for (uint32_t q = 0; q < ngot; q++) sp16_slot_free(got[q]); return; }
                uint32_t hi = unit / SP16_HEAP_UNITS;
                if (hi >= c->nheaps) { TEX_RED_ONCE(3, "sparse tiles: more than 64 heaps made in one look"); sp16_slot_free(unit); for (uint32_t q = 0; q < ngot; q++) sp16_slot_free(got[q]); return; }
                got[ngot++] = unit;
            }
            for (uint32_t u = 0; u < ngot; u++) {
                uint32_t unit = got[u], hi = unit / SP16_HEAP_UNITS, uz = z0 + u * SP16_UNIT, dz = MIN(SP16_UNIT, ld - uz);
                c->ops[hi].heap = g_sp16_heaps[hi];
                sp_op(&c->ops[hi], (MTL4UpdateSparseTextureMappingOperation){MTLSparseTextureMappingModeMap, MTLRegionMake3D(mtx, mty, uz, 1, 1, dz), l, 0, (unit % SP16_HEAP_UNITS) * SP16_UNIT});
                cs[u] = unit + 1;
            }
            uint32_t mx0 = mtx * s->mtw, my0 = mty * s->mth;
            sp_zero_3d(c, l, mx0, my0, z0, MIN(s->mtw, lw - mx0), MIN(s->mth, lh - my0), cz);
            c->need_bar = 1;
        }
        s->col_rc[col]++; s->mapped3d[i] = 1; s->nmap[l]++;
        if (s->gpu) { c->up++; return; }
    }
    sp_pidx_set_vrange(s, i, t->pool, a, SP_TILE);
    nvn_sparse_protect_tile(t->pool, a, SP_TILE);
    nvn_sparse_copy(t->pool, c->tile, a, SP_TILE);
    sp_stg(c, SP_TILE);
    size_t tpitch = (size_t)(s->tw / c->bw) * c->bpb, trows = s->th / c->bh, timg = tpitch * trows;
    uint32_t wb, rows, nz;
    if (nvn_deswizzle_tile_3d(&t->d, l, tx, ty, tz, c->tile, (uint8_t *)c->stg.contents + c->stg_off, tpitch, timg, &wb, &rows, &nz)) { TEX_RED_ONCE(5, "sparse tile of format %#x not decoded", t->d.format); return; }
    if (wb && rows && nz) {
        int need_bar = c->need_bar; c->need_bar = 0;
        tx_up_blit_at(c->stg, c->stg_off, tpitch, timg, MTLSizeMake(cw, ch, cz), c->tex, 0, l, MTLOriginMake(x0, y0, z0), need_bar);
        c->blitted = 1;
    }
    c->stg_off += SP_TILE;
    c->up++;
}
// Tile i of layer y (the tail at s->tail_at): the game has mapped all its pages or not, and the Metal tile follows; its content is uploaded when it is newly mapped or its pages were written. Caller holds g_sp_mu
static void sp_tile(sp_look *c, uint32_t y, uint32_t i) {
    NvSparse *s = c->s; const tex_t *t = c->t;
    int is_tail = i == s->tail_at; uint32_t l = 0, tx = 0, ty = 0;
    if (!is_tail) { while (l + 1 < s->ntiled && i >= s->loff_t[l + 1]) l++; uint32_t j = i - s->loff_t[l]; tx = j % s->tiles_x[l]; ty = j / s->tiles_x[l]; }
    uint64_t a = (uint64_t)(uintptr_t)t->mem + y * s->layer_size + (is_tail ? s->tail_off : s->loff[l] + (uint64_t)(i - s->loff_t[l]) * SP_TILE), n = is_tail ? s->layer_size - s->tail_off : SP_TILE;
    uint32_t tidx = (uint32_t)((size_t)y * s->per_layer + i);
    uint32_t *sl = &s->slot[tidx], lev = is_tail ? s->ntiled : l; MTLRegion rg = is_tail ? MTLRegionMake3D(0, 0, 0, 1, 1, 1) : MTLRegionMake3D(tx, ty, 0, 1, 1, 1);
    int st = nvn_sparse_tile_state(t->pool, a, n, s->gen, s->stamp); if (st < 0) st = 0;
    if (!(st & 1)) {
        if (*sl) { sp_op(&c->ops[c->nheaps], (MTL4UpdateSparseTextureMappingOperation){MTLSparseTextureMappingModeUnmap, rg, lev, y, 0});
            sp_release(*sl - 1); *sl = 0; s->nmap[lev]--; c->unmapped++;
            if (!s->gpu) sp_pidx_clear(s, tidx); }
        return;
    }
    uint32_t lw, lh, x0 = tx * s->tw, y0 = ty * s->th; tex_lsize(t, l, &lw, &lh, NULL);
    const uint8_t *p = is_tail || x0 + s->tw > lw || y0 + s->th > lh ? NULL : nvn_sparse_tile_phys(t->pool, a);   // shared tiles (see above)
    if (*sl) {
        const sp_tl *e = sp_tl_of(*sl - 1);
        if (e->p != (uintptr_t)p || (p && e->fmt != t->d.format)) {   // other memory behind the tile now: give up this place's slot (the unmaps go first, sparse_sync)
            sp_op(&c->ops[c->nheaps], (MTL4UpdateSparseTextureMappingOperation){MTLSparseTextureMappingModeUnmap, rg, lev, y, 0});
            sp_release(*sl - 1); *sl = 0; s->nmap[lev]--;
            if (!s->gpu) sp_pidx_clear(s, tidx);
        } else if (s->gpu) return;   // the GPU's own writes are in the tile: a CPU write to its pages is not looked at
        else if (e->drawn ? !nvn_dirty_since(p, SP_TILE, e->stamp) : !c->force && !(p ? nvn_dirty_since(p, SP_TILE, e->stamp) : (st & 2))) return;   // a shared slot: the CPU wrote its memory since its content was taken, through any place
    }
    if (!*sl) {
        uint32_t slot = p ? sp_ph_find((uintptr_t)p, t->d.format) : ~0u; int fresh = slot == ~0u;
        if (fresh) { if (!sp_slot(&slot)) return; }
        else sp_tl_of(slot)->rc++;
        uint32_t hi = slot / SP_HEAP_TILES; if (hi >= c->nheaps) { TEX_RED_ONCE(3, "sparse tiles: more than 64 heaps made in one look"); sp_release(slot); return; }
        c->ops[hi].heap = g_sp_heaps[hi];
        sp_op(&c->ops[hi], (MTL4UpdateSparseTextureMappingOperation){MTLSparseTextureMappingModeMap, rg, lev, y, slot % SP_HEAP_TILES});
        *sl = slot + 1; s->nmap[lev]++; s->undrawn = 1;
        if (fresh && p) { sp_tl *e = sp_tl_of(slot); e->p = (uintptr_t)p; e->fmt = t->d.format; e->stamp = nvn_dirty_now(); sp_ph_put(slot); }
        if (s->gpu) { if (fresh && p) nvn_dirty_protect_sparse(p, SP_TILE); c->up++; return; }   // mapped, for the GPU to write (a later CPU write to the memory shows at a packaged place)
        if (p) sp_pidx_set_contig(s, tidx, (uintptr_t)p);
        if (!fresh && sp_tl_of(slot)->drawn && !nvn_dirty_since(p, SP_TILE, sp_tl_of(slot)->stamp)) return;   // the GPU's content, newer than the memory's
    }
    // the content: protected before it is read, as any packaged texture's, so a later CPU write shows (nvn_dirty_sparse_writes, sparse_look). A shared slot is the memory at p, which the
    // game may remap away from this place on its own thread at any moment: the content is read from p, not through the page table, so it is never kept under another memory's key
    if (p) nvn_dirty_protect_sparse(p, SP_TILE); else { sp_pidx_set_vrange(s, tidx, t->pool, a, n); nvn_sparse_protect_tile(t->pool, a, n); }
    int bw = c->bw, bh = c->bh, bpb = c->bpb;
    if (is_tail) {
        c->tail = realloc_or_die(c->tail, n, "the sparse tail copy");
        nvn_sparse_copy(t->pool, c->tail, a, n);
        for (uint32_t tl = s->ntiled; tl < s->levels; tl++) {
            uint32_t w, h; tex_lsize(t, tl, &w, &h, NULL); size_t pitch = (size_t)((w + bw - 1) / bw) * bpb, rows = (h + bh - 1) / bh;
            sp_stg(c, pitch * rows);
            if (nvn_deswizzle_from(&t->d, tl, y, c->tail, y * s->layer_size + s->tail_off, (uint8_t *)c->stg.contents + c->stg_off, pitch)) { TEX_RED_ONCE(4, "sparse tail level %u of format %#x not decoded", tl, t->d.format); break; }
            tx_up_blit_at(c->stg, c->stg_off, pitch, pitch * rows, MTLSizeMake(w, h, 1), c->tex, y, tl, MTLOriginMake(0, 0, 0), 0); c->stg_off += (pitch * rows + 255) & ~(size_t)255;
        }
    } else {
        if (p) memcpy(c->tile, p, SP_TILE); else nvn_sparse_copy(t->pool, c->tile, a, SP_TILE);
        sp_stg(c, SP_TILE);
        uint32_t wb, rows; size_t tpitch = (size_t)(s->tw / bw) * bpb;   // a tile's row of blocks: 64 KB / its block rows
        if (nvn_deswizzle_tile(&t->d, l, tx, ty, c->tile, (uint8_t *)c->stg.contents + c->stg_off, tpitch, &wb, &rows)) { TEX_RED_ONCE(5, "sparse tile of format %#x not decoded", t->d.format); return; }
        if (wb && rows) tx_up_blit_at(c->stg, c->stg_off, tpitch, tpitch * rows, MTLSizeMake(MIN(s->tw, lw - x0), MIN(s->th, lh - y0), 1), c->tex, y, l, MTLOriginMake(x0, y0, 0), 0);
        c->stg_off += SP_TILE;
        if (p) sp_tl_of(*sl - 1)->stamp = c->stamp;   // taken before the protection above
    }
    c->up++;
}
// The tiles of the guest range [lo, hi) of the texture
static void sp_range(sp_look *c, uint64_t lo, uint64_t hi) {
    NvSparse *s = c->s; uint64_t base = (uint64_t)(uintptr_t)c->t->mem, end = base + (uint64_t)s->layers * s->layer_size;
    if (lo < base) lo = base;
    if (hi > end) hi = end;
    for (uint64_t o = (lo - base) & ~(uint64_t)(SP_TILE - 1); lo < hi && base + o < hi;) {
        uint32_t y = (uint32_t)(o / s->layer_size); uint64_t in = o % s->layer_size;
        if (in >= s->tail_off) { if (s->is3d) sp_tile_3d(c, s->tail_at); else sp_tile(c, y, s->tail_at); o += s->layer_size - in; continue; }   // the tail once, whatever part of it the range touches
        uint32_t l = 0; while (l + 1 < s->ntiled && in >= s->loff[l + 1]) l++;
        uint32_t ti = s->loff_t[l] + (uint32_t)((in - s->loff[l]) / SP_TILE);
        if (s->is3d) sp_tile_3d(c, ti); else sp_tile(c, y, ti);
        o += SP_TILE;
    }
}
// The game's mappings into the texture since the last look: tiles mapped now get a heap tile and their content, tiles unmapped give theirs back. All the tiles at the first look or when the pool's
// log has moved on past it, else those of the requests since (sorted and joined: a tile is handled once). The mapping operations go to the queue ahead of the upload batch that writes the tiles (rec_queue_block).
// whole 2: only the tiles mapped now, for one a write to its pages has changed; 3: all of those again, an upload batch having been dropped (up_lost_take);
// tiles != NULL: only the mapped tile indices listed in tiles[0..ntiles) (targeted WATCH_SPARSE dirty-page sync).
void sparse_sync_ex(NvSparse *s, const tex_t *t, int whole, const uint32_t *tiles, size_t ntiles) {
    id<MTLTexture> stex = s->tex; if (!stex) return;
    if (tiles && !ntiles) return;
    if (!s->gpu) tx_tex_cpu_wait(t);   // before the CPU snapshots a tile, and before taking its stamp
    if (whole) s->wown = nvn_dirty_own_writes();   // a mapping-only scan has not checked writes into the tiles already mapped
    enum { RANGES = 4096 }; uint64_t (*ranges)[2] = NULL; int nr = -1;
    uint64_t gen = nvn_sparse_gen(), stamp = nvn_dirty_now();
    uint64_t sp_log0 = nvn_dirty_sparse_log_now(), sh_gen = nvn_sparse_shadow_gen(), sw = nvn_dirty_sparse_writes();
    if (whole == 1) s->seq = nvn_sparse_log_seq(t->pool);
    if (whole) { s->wseen = sw; s->sp_dlog_cur = sp_log0; s->wsh_seen = sh_gen; s->wframe = atomic_load(&g_cur_frame); }
    else if (!tiles) { if (!(ranges = malloc(RANGES * sizeof *ranges))) MDIE("sparse mapping ranges"); nr = nvn_sparse_log_read(t->pool, &s->seq, ranges, RANGES); if (!nr) { free(ranges); return; } }
    uint32_t nheaps = (uint32_t)(s->is3d ? g_sp16_heaps.count : g_sp_heaps.count) + 64;
    sp_look c = {.s = s, .t = t, .tex = stex, .nheaps = nheaps, .zb = s->is3d ? zero_buf((size_t)SP16_UNIT * SP16_PAGE * 2) : nil, .force = whole == 3, .stamp = stamp}; c.bpb = nvn_fmt_bpb(t->d.format, &c.bw, &c.bh);
    if (!(c.ops = calloc(c.nheaps + 1, sizeof *c.ops)) || !(c.tile = malloc(SP_TILE))) MDIE("sparse mapping operations");
    pthread_mutex_lock(&g_sp_mu);
    if (s->is3d && whole == 3) {   // dropped upload batch: re-zero every live 3D slab-column before re-uploading mapped tiles so unmapped sibling quadrants stay 0
        for (uint32_t l = 0; l < s->ntiled; l++) {
            uint32_t lw, lh, ld; tex_lsize(t, l, &lw, &lh, &ld);
            for (uint32_t tz = 0; tz < s->tiles_z[l]; tz++) for (uint32_t mty = 0; mty < s->mtiles_y[l]; mty++) for (uint32_t mtx = 0; mtx < s->mtiles_x[l]; mtx++) {
                uint32_t col = s->mloff[l] + (tz * s->mtiles_y[l] + mty) * s->mtiles_x[l] + mtx;
                if (!s->col_rc[col]) continue;
                uint32_t mx0 = mtx * s->mtw, my0 = mty * s->mth, z0 = tz * s->td;
                sp_zero_3d(&c, l, mx0, my0, z0, MIN(s->mtw, lw - mx0), MIN(s->mth, lh - my0), MIN(s->td, ld - z0));
                c.need_bar = 1;
            }
        }
    }
    if (tiles) {
        for (size_t k = 0; k < ntiles; k++) {
            uint32_t tidx = tiles[k];
            if (s->is3d) { if (tidx < s->per_layer && s->mapped3d[tidx]) sp_tile_3d(&c, tidx); }
            else { uint32_t y = tidx / s->per_layer, i = tidx % s->per_layer; if (y < s->layers && s->slot[tidx]) sp_tile(&c, y, i); }
        }
    } else if (nr < 0) {
        if (s->is3d) { for (uint32_t i = 0; i < s->per_layer; i++) { if (whole < 2 || s->mapped3d[i]) sp_tile_3d(&c, i); } }
        else { for (uint32_t y = 0; y < s->layers; y++) for (uint32_t i = 0; i < s->per_layer; i++) { if (whole < 2 || s->slot[(size_t)y * s->per_layer + i]) sp_tile(&c, y, i); } }
    } else {
        qsort(ranges, (size_t)nr, sizeof ranges[0], sp_cmp);
        uint64_t lo = ranges[0][0], hi = ranges[0][1];
        for (int k = 1; k < nr; k++) { if (ranges[k][0] <= hi) { if (ranges[k][1] > hi) hi = ranges[k][1]; continue; } sp_range(&c, lo, hi); lo = ranges[k][0]; hi = ranges[k][1]; }
        sp_range(&c, lo, hi);
    }
    pthread_mutex_unlock(&g_sp_mu);
    free(c.tile); free(c.tail); free(ranges);
    if (whole) { s->gen = gen; s->stamp = stamp; }   // partial mapping / targeted tile scans must preserve the write baseline of tails and scattered tiles they did not visit
    for (uint32_t k = 0; k <= c.nheaps; k++) {   // the unmaps first: a tile moving to another shared slot is unmapped, then mapped again
        uint32_t h = k ? k - 1 : c.nheaps;
        if (!c.ops[h].n) continue;
        id<MTLHeap> heap = c.ops[h].heap; MTL4UpdateSparseTextureMappingOperation *op = c.ops[h].op; size_t n = c.ops[h].n;
        tx_queue_block(^{ [g_q4 updateTextureMappings:stex heap:heap operations:op count:n]; free(op); });
    }
    free(c.ops);
    if (c.blitted || (c.up && !s->gpu)) { tx_up_track_tex(stex, 0, 0); tx_up_flush_if_idle(); }
    static uint64_t looks; if (c.up || c.unmapped) { looks++; if (looks <= 20 || looks % 500 == 0) {
        if (s->is3d) MLOG("sparse 3D texture ser=%llu: %llu tiles uploaded, %llu unmapped; 3D slab-columns live %llu (%llu MB), peak %llu (%llu MB)", (unsigned long long)t->serial,
                          (unsigned long long)c.up, (unsigned long long)c.unmapped, (unsigned long long)g_sp16_live, (unsigned long long)(g_sp16_live * SP16_UNIT * SP16_PAGE >> 20),
                          (unsigned long long)g_sp16_peak, (unsigned long long)(g_sp16_peak * SP16_UNIT * SP16_PAGE >> 20));
        else MLOG("sparse texture ser=%llu: %llu tiles uploaded, %llu unmapped; %llu tiles mapped in all (%llu of them shared by physical memory), peak %llu (%llu MB)", (unsigned long long)t->serial,
                  (unsigned long long)c.up, (unsigned long long)c.unmapped, (unsigned long long)g_sp_live, (unsigned long long)g_sp_shared, (unsigned long long)g_sp_peak, (unsigned long long)(g_sp_peak * SP_TILE >> 20));
    } }
}
// A look when the texture is resolved: only a new mapping request in its pool costs anything, or a write to a WATCH_SPARSE physical page backing one of its tiles, or an overlapping shadow copy.
void sparse_look(NvSparse *s, const tex_t *t) {
    if (nvn_sparse_log_seq(t->pool) != s->seq) sparse_sync(s, t, 0);
    if (!s->gpu && tx_up_lost_take(s->tex)) { sparse_sync(s, t, 3); return; }
    if (!s->gpu) {
        uint64_t sp_log = nvn_dirty_sparse_log_now(), sh_gen = nvn_sparse_shadow_gen();
        if (sp_log != s->sp_dlog_cur) {
            enum { SP_DLOG_MAX = 512 };
            uintptr_t pgs[SP_DLOG_MAX]; uint64_t blks[SP_DLOG_MAX];
            uint64_t cur = s->sp_dlog_cur;
            int npg = nvn_dirty_sparse_log_take(&cur, pgs, SP_DLOG_MAX);
            if (npg < 0) {
                sparse_sync(s, t, 2);
                return;
            }
            if (npg > 0) {
                int nb = sp_dedup_blks(pgs, npg, blks);
                uint32_t stk[256], *hits = stk;
                size_t nh = sp_pidx_collect(s, blks, nb, stk, 256, &hits);
                if (nh) sparse_sync_ex(s, t, 0, hits, nh);
                if (hits != stk) free(hits);
            }
            s->sp_dlog_cur = cur;
        }
        if (sh_gen != s->wsh_seen) {
            if (nvn_sparse_shadow_since(t->pool, (uint64_t)(uintptr_t)t->mem, t->L.size, s->stamp)) sparse_sync(s, t, 2);
            else { s->wsh_seen = sh_gen; s->wseen = nvn_dirty_sparse_writes(); }
        }
    }
}
char g_sp_key;   // a GPU texture's NvSparse, as its associated object
static _Atomic uint64_t g_sp_gpu_n;
static NvSparse *sparse_gpu_of(id have) {
    if (!have || !atomic_load_explicit(&g_sp_gpu_n, memory_order_relaxed)) return nil;
    id root = have;
    while (obj_is_tex(root)) {
        id<MTLTexture> parent = ((id<MTLTexture>)root).parentTexture;
        if (!parent) break;
        root = parent;
    }
    return objc_getAssociatedObject(root, &g_sp_key);
}
// A GPU-written placement sparse texture (or an sRGB/linear view over one) follows the game's mappings when resolved again (tex_mtl_)
void sparse_gpu_look(const tex_t *t, id have) {
    NvSparse *ps = sparse_gpu_of(have);
    if (ps) sparse_look(ps, t);
}
// The GPU writes t through an attachment, an image, a copy or a clear (t just resolved, so its tiles are current; a packaged texture can be drawn into too, so s->gpu does not say this): the slots
// it maps now hold what the memory does not. Only the first write after a mapping change walks the tiles
void sparse_gpu_wrote(const tex_t *t) {
    if (!t || !t->pool || !nvn_sparse_pool(t->pool)) return;
    id have = tex_get(t->serial); NvSparse *s = nil;
    if ([have isKindOfClass:[NvPkg class]]) s = ((NvPkg *)have)->ps;
    else s = sparse_gpu_of(have);
    if (!s || !s->undrawn || s->is3d) return;
    s->undrawn = 0;
    pthread_mutex_lock(&g_sp_mu);
    for (size_t i = 0, n = (size_t)s->layers * s->per_layer; i < n; i++) if (s->slot[i]) { sp_tl *e = sp_tl_of(s->slot[i] - 1); if (e->p) e->drawn = 1; }
    pthread_mutex_unlock(&g_sp_mu);
}
// A GPU texture in a sparse pool made placement sparse (sparse_make with gpu): nil when it does not qualify
id<MTLTexture> sparse_gpu_make(const tex_t *t) {
    id<MTLTexture> made = nil; NvSparse *ps = sparse_make(t, 1, &made); if (!ps) return nil;
    objc_setAssociatedObject(made, &g_sp_key, ps, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    atomic_fetch_add_explicit(&g_sp_gpu_n, 1, memory_order_relaxed);
    sparse_sync(ps, t, 1);
    return made;
}
// Zero newly created non-packaged textures: a new Metal texture's content is undefined, while a freshly mapped memory pool on the Switch reads as 0. Games depend on it: SMBW's fountain water surface uses a 512×1 RGBA16F wave texture
// that every frame is "read last frame → render into a render target → copy back" and is never cleared; the undefined initial value keeps swinging through the feedback and pushes the water vertices to the top of the screen (the tall panels above the fountain).
// Copied level by level / slice by slice from one shared all-zero buffer, executed with the upload batch (ordered before this replay). Depth textures are zeroed too: Pokemon Brilliant
// Diamond's movie quad tests GEQUAL against a newly allocated window depth buffer without clearing it, and Metal's undefined initial depth hid every movie even after VP8 decoding.
// A single-sample Depth16Unorm / Depth32Float texture is copied into like a colour one, in pieces of rows that fit the zero buffer, not cleared in a render pass: a clear-only pass on a large
// depth attachment fails with kIOGPUCommandBufferCallbackErrorOutOfMemory whatever memory is free, and every later command buffer of the queue fails the same way (M3 Pro, standalone Metal 4
// program: Depth32Float 4096x4096 and Depth16Unorm from about 5000x5000 up; copies into the same textures up to 16384x16384 never failed). Ocarina of Time makes a 12288x12288 Depth16Unorm
// (296 MB) and a 4096x4096 Depth32Float at each save load, and half its loads there ended at the 32-failures stop (res_top_once; PR #2306). Stencil formats keep the clear load actions
// (a plain buffer copy cannot write a combined depth-stencil texture), as do multisample ones.
// Multisample colour textures use a clear load action too, per layer (a buffer copy cannot write samples): Rune Factory 5 loads its new 1920×1080 two-sample RG11B10F scene target without
// clearing it and blends into it, and Metal's undefined content gave a green background that kept the silhouettes of moving characters. Block-compressed formats are not filled by this path.
size_t mtl_pf_bytes(MTLPixelFormat pf) {
    switch ((int)pf) {
        case 10: case 11: case 12: case 13: case 14: return 1;                                   // R8
        case 20: case 22: case 23: case 24: case 25: case 30: case 31: case 32: case 33: case 34: return 2;   // R16 / RG8
        case 40: case 41: case 42: case 43: return 2;                                            // packed 16-bit colour
        case 53: case 54: case 55: case 60: case 62: case 63: case 64: case 65:
        case 70: case 71: case 72: case 73: case 74: case 80: case 81:
        case 90: case 91: case 92: case 93: case 94: return 4;                                   // R32 / RG16 / RGBA8 / BGRA8 / 10-10-10-2 / 11-11-10 / 9-9-9-5
        case 103: case 104: case 105: case 110: case 112: case 113: case 114: case 115: return 8;   // RG32 / RGBA16
        case 123: case 124: case 125: return 16;                                                 // RGBA32
    }
    return 0;
}
// Shared all-zero buffer (for zeroing new textures and scissored zero clears): replaced by a bigger one when too small; the old one is released after in-flight submissions finish
id<MTLBuffer> zero_buf(size_t need) {
    static id<MTLBuffer> zb; static size_t zn;
    if (need > zn) {
        size_t n = MAX(need, (size_t)4 << 20);
        id<MTLBuffer> b = [g_dev newBufferWithLength:n options:MTLResourceStorageModeShared];
        if (!b) return nil;
        memset(b.contents, 0, n); res_add(b);
        if (zb) defer_obj_release(zb);
        zb = b; zn = n;
    }
    return zb;
}

int mem_any(const uint8_t *p, uint64_t n) {   // whether any byte is non-zero (stops at the first)
    uint64_t i = 0, v;
    if (!p) return 0;
    for (; i + 8 <= n; i += 8) { memcpy(&v, p + i, 8); if (v) return 1; }
    for (; i < n; i++) if (p[i]) return 1;
    return 0;
}
// Stale storage read as floating-point texels. A render target placed in CPU_NO_ACCESS memory that held other data (Splatoon 3 12.0.0's environment-probe arrays, RG11B10F, over
// reused storage) starts as that data on the Switch too; the game renders faces with SRC_ALPHA / ONE_MINUS_SRC_ALPHA blending and alpha 1, and Maxwell's float blender (SET_BLEND_FLOAT_OPTION:
// zero times anything is zero) drops the old value even where it decodes as NaN. Metal computes NaN x 0 = NaN, so any stale NaN stays and spreads through reflections. Workaround for Metal's
// fixed-function blender: if a non-COMPRESSIBLE float texture's first-use storage in a CPU_NO_ACCESS pool holds any NaN or infinite element, skip the fill and start from zeros instead.
// Only CPU_NO_ACCESS pools are checked: in CPU-visible pools the storage holds what the CPU wrote (t_direct_upload writes NaN and infinity on purpose).
static int storage_float_size(MTLPixelFormat pf) {   // element size in bytes, 0 for a format this does not check
    switch (pf) {
        case MTLPixelFormatRG11B10Float: return 4;
        case MTLPixelFormatRGBA16Float: case MTLPixelFormatRG16Float: case MTLPixelFormatR16Float: return 2;
        case MTLPixelFormatRGBA32Float: case MTLPixelFormatRG32Float: case MTLPixelFormatR32Float: return 4;
        default: return 0;
    }
}
static int span_has_nonfinite(const uint8_t *p, size_t n, void *ctx) {
    MTLPixelFormat pf = *(const MTLPixelFormat *)ctx;
    if (pf == MTLPixelFormatRG11B10Float) {
        for (size_t i = 0; i + 4 <= n; i += 4) {
            uint32_t v; memcpy(&v, p + i, 4);
            if (((v >> 6) & 31) == 31 || ((v >> 17) & 31) == 31 || ((v >> 27) & 31) == 31) return 1;
        }
        return 0;
    }
    if (storage_float_size(pf) == 2) {
        for (size_t i = 0; i + 2 <= n; i += 2) {
            uint16_t v; memcpy(&v, p + i, 2);
            if ((v & 0x7c00) == 0x7c00) return 1;
        }
        return 0;
    }
    for (size_t i = 0; i + 4 <= n; i += 4) {
        uint32_t v; memcpy(&v, p + i, 4);
        if ((v & 0x7f800000) == 0x7f800000) return 1;
    }
    return 0;
}
int storage_has_nonfinite(const tex_t *t, id<MTLTexture> mt, const uint8_t *storage) {
    MTLPixelFormat pf = mt.pixelFormat;
    if (!storage_float_size(pf)) return 0;
    if (t->d.flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET)) {
        int bw, bh, bpb = nvn_fmt_bpb(t->d.format, &bw, &bh);
        if (!bpb || bw != 1 || bh != 1) return 0;
        uint32_t w, h, z; tex_lsize(t, 0, &w, &h, &z);
        size_t pitch = (size_t)w * (size_t)bpb, srow = tex_linear_row(t);
        if (z != 1 || srow < pitch || (uint64_t)srow * h > t->L.size) return 0;
        for (uint32_t r = 0; r < h; r++)
            if (span_has_nonfinite(storage + (size_t)r * srow, pitch, &pf)) return 1;
        return 0;
    }
    unsigned levels = (unsigned)mt.mipmapLevelCount;
    unsigned max_levels = t->d.levels ? t->d.levels : 1;
    if (levels > max_levels) levels = max_levels;
    unsigned layers = t->L.layers ? t->L.layers : 1;
    for (unsigned l = 0; l < levels; l++) {
        for (unsigned y = 0; y < layers; y++) {
            int rc = nvn_deswizzle_visit(&t->d, l, y, storage, span_has_nonfinite, &pf);
            if (rc > 0) return 1;
            if (rc < 0) return 0;
        }
    }
    return 0;
}

int linear_storage_ok(const tex_t *t) {
    if (!(t->d.flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET)) || !t->mem) return 0;
    if (!linear_gpu_may_write(t)) return 1;
    return t->pool && !(t->pool->flags & (NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_VIRTUAL)) && !gws_owned((uintptr_t)t->mem, (uintptr_t)t->mem + t->L.size);
}

// CPU-written block-linear textures (WriteTexels): the game gave no packaged layout and changes the content from the CPU each frame (Engage's movie frames: a Y plane R8 + a UV plane RG8, WriteTexels every frame).
// Only packaged textures used to be uploaded from guest memory, so such a texture became a GPU-only texture whose content stayed 0. Their serials are recorded and they resolve through the packaged path (upload + re-upload on dirty pages)
// Every texture resolve asks about CPU writes. Mix serial keys: consecutive serials in a callback-free CFSet made misses probe long bucket runs (see reference/frame-rate.md).
// Finalize removes live membership, but command records and registered descriptors can still resolve the serial. Keep their classification until the storage pool is finalized;
// a copied flag would miss writes made after recording. Retired metadata can grow while a pool lives: expiring it earlier requires tracking ownership of all snapshots.
// Partitioned by pool so a memory pool Finalize (cpu_tex_drop_pool) drops only that pool's tables in O(1) for unrelated pools and frees their memory, instead of walking every pool's
// retired entries under g_cpu_tex_mu (Ocarina of Time: 2.3 million retired entries in permanent texture heaps after 160 loads from the pause menu). Under g_cpu_tex_mu
os_unfair_lock g_cpu_tex_mu = OS_UNFAIR_LOCK_INIT;
nvn_hmap g_cpu_pools = {.klen = 8};   // pool key (t->pool, or (void *)1 for a pool-less test texture) → malloc'ed cpu_pool
static _Atomic uint64_t g_cpu_pool_bits[64]; // 4096-bit bloom filter of keys ever inserted into g_cpu_pools (fast lock-free reject for GPU-only pools; never dereferences t->pool)
unsigned g_cpu_tex_n;                 // total live entries across all pools (mtl_cpu_tex_count)
static inline uint64_t cpu_pool_key(const void *pool) { return (uint64_t)(uintptr_t)(pool ? pool : (const void *)1); }
static inline uint32_t cpu_pool_bit_idx(uint64_t k) { return (uint32_t)(((k >> 3) * 11400714819323198485ull) >> 52); }
static inline int cpu_pool_bit_test(uint64_t k) { uint32_t h = cpu_pool_bit_idx(k); return (int)((atomic_load_explicit(&g_cpu_pool_bits[h >> 6], memory_order_acquire) >> (h & 63)) & 1); }
static inline void cpu_pool_bit_set(uint64_t k) { uint32_t h = cpu_pool_bit_idx(k); atomic_fetch_or_explicit(&g_cpu_pool_bits[h >> 6], 1ull << (h & 63), memory_order_release); }
cpu_pool *cpu_pool_get(const void *pool, int make) {   // g_cpu_tex_mu held
    uint64_t k = cpu_pool_key(pool);
    cpu_pool *cp = nvn_hm_get(&g_cpu_pools, &k);
    if (cp || !make) return cp;
    cp = calloc(1, sizeof *cp);
    if (!cp) MDIE("cpu_pool_get: out of memory");
    cp->live.klen = cp->retired.klen = cp->unc.klen = 8;
    nvn_hm_put(&g_cpu_pools, &k, cp);
    cpu_pool_bit_set(k);
    return cp;
}
void cpu_tex_drop_pool(const void *pool) {
    if (!pool) return;
    os_unfair_lock_lock(&g_cpu_tex_mu);
    uint64_t k = cpu_pool_key(pool);
    cpu_pool *cp = nvn_hm_del(&g_cpu_pools, &k);
    if (cp) {
        g_cpu_tex_n -= cp->live.n;
        for (uint32_t i = 0; i < cp->unc.cap; i++) free(cp->unc.vals[i]);
        free(cp->live.keys); free(cp->live.vals);
        free(cp->retired.keys); free(cp->retired.vals);
        free(cp->unc.keys); free(cp->unc.vals);
        free(cp);
    }
    os_unfair_lock_unlock(&g_cpu_tex_mu);
}
// Storage the GPU writes, by address range: a render target, a texture clear, a copy into a texture or a shader image recorded over it (mtl_tex_gpu_written). tex_cpu_content takes an
// uncompressed 2D texture from its storage unless the GPU wrote that storage and the CPU has not written it since. The rule was per pool: Ocarina of Time draws its terrain tiles' normal
// maps into the pool that also holds their height (260x260 R32F) and blend / hole (260x260 RGBA8, two layers) maps, which the CPU fills before nvnTextureInitialize with no flush, so
// every tile streamed in after the first normal map was drawn came out as zeros: holes in the ground, until a reload (aCidcOde found the pool rule's part in GitHub issue #1326). A span
// keeps the dirty-page generation of its last GPU write (stamp) and has its whole pages write-protected, so a CPU write into it afterwards (a tile's storage reused for another texture)
// is seen. Only whole pages count: a span's first and last pages are shared with whatever lies beside it, which the CPU may write at any time. Spans do not overlap: a GPU write over
// part of one cuts it, and the parts outside keep their own stamp, so a CPU write there since stays seen (merging them made the whole merged span the GPU's again). Storage the CPU
// cannot write (a CPU_NO_ACCESS or virtual pool) has no span: tex_cpu_content takes no texture there, and most render targets lie there. GPU writes are stamped when recorded, so a
// command buffer submitted again does not stamp its writes again (open: storage the CPU wrote since counts as the CPU's until the next recorded GPU write there)
                                                                                                 // (NULL: none, or untracked); taken: tex_cpu_content took a texture over it since its stamp
gws_span *g_gws; size_t g_ngws; static size_t g_cgws; pthread_mutex_t g_gws_mu = PTHREAD_MUTEX_INITIALIZER;
static _Atomic int g_gws_new;   // the GPU wrote storage anew, or wrote storage a texture was taken from, since cpu_unc_drop last looked
void whole_pages(uintptr_t lo, uintptr_t hi, uintptr_t *a, uintptr_t *e) {
    uintptr_t pg = (uintptr_t)getpagesize();
    *a = (lo + pg - 1) & ~(pg - 1);
    *e = hi & ~(pg - 1);
}
size_t gws_find(uintptr_t a) {   // the first span that ends after a; g_gws_mu held
    size_t l = 0, h = g_ngws;
    while (l < h) {
        size_t m = (l + h) / 2;
        if (g_gws[m].hi <= a) {
            l = m + 1;
            continue;
        }
        h = m;
    }
    return l;
}
static void gws_stamp(gws_span *s) {   // the stamp first, then the protection (nvn_dirty_now); g_gws_mu held
    uintptr_t a, e;
    whole_pages(s->lo, s->hi, &a, &e);
    s->stamp = s->seen = nvn_dirty_now();
    s->rg = e > a ? nvn_dirty_span((const void *)a, e - a) : NULL;
    if (s->rg) {
        nvn_dirty_protect((const void *)a, e - a);
    }
}
// The CPU wrote a whole page of [lo, hi) within the span after its stamp; g_gws_mu held. Through the span's kept range: a scan of every registered pool per look would be on the
// recording thread, at every render target, clear and copy, whenever any page anywhere was written
static int gws_cpu_since(gws_span *s, uintptr_t lo, uintptr_t hi) {
    uintptr_t a, e;
    whole_pages(MAX(lo, s->lo), MIN(hi, s->hi), &a, &e);
    if (e <= a || !s->rg) {
        return 0;
    }
    return nvn_dirty_since_cached(&s->rg, (const void *)a, e - a, s->stamp);
}
static void gws_rewritten(gws_span *s) {   // the GPU writes a span again: a CPU write since its stamp is overwritten now; g_gws_mu held
    uint64_t now = nvn_dirty_now();
    if (now == s->seen) {
        return;
    }

    s->seen = now;
    if (!gws_cpu_since(s, s->lo, s->hi)) {
        return;
    }

    gws_stamp(s);
    if (s->taken) {
        s->taken = 0;
        atomic_store(&g_gws_new, 1);
    }
}
static void gws_room(size_t more) {   // g_gws_mu held
    if (g_ngws + more <= g_cgws) {
        return;
    }

    size_t cap = g_cgws ? 2 * g_cgws : 256;
    while (cap < g_ngws + more) {
        cap *= 2;
    }
    gws_span *grown = realloc(g_gws, cap * sizeof *g_gws);
    if (!grown) {
        MDIE("GPU-written storage spans: out of memory");
    }
    g_gws = grown;
    g_cgws = cap;
}
void gws_set(uintptr_t lo, uintptr_t hi) {   // [lo, hi) becomes one span, stamped now; the spans it overlaps keep their parts outside it, with their own stamps; g_gws_mu held
    size_t i = gws_find(lo), j = i;
    while (j < g_ngws && g_gws[j].lo < hi) {   // spans i .. j-1 overlap [lo, hi)
        j++;
    }

    int nl = i < j && g_gws[i].lo < lo, nr = i < j && g_gws[j - 1].hi > hi;
    gws_span left = nl ? g_gws[i] : (gws_span){0}, right = nr ? g_gws[j - 1] : (gws_span){0};
    left.hi = lo;
    right.lo = hi;
    size_t n = (size_t)nl + 1 + (size_t)nr;
    gws_room(n);
    memmove(g_gws + i + n, g_gws + j, (g_ngws - j) * sizeof *g_gws);
    g_ngws = g_ngws - (j - i) + n;
    if (nl) {
        g_gws[i++] = left;
    }
    g_gws[i] = (gws_span){.lo = lo, .hi = hi};
    gws_stamp(&g_gws[i]);
    if (nr) {
        g_gws[i + 1] = right;
    }
    atomic_store(&g_gws_new, 1);
}
void mtl_tex_gpu_written(const tex_t *t) {
    if (!t || !t->mem || !t->L.size || !t->pool || (t->pool->flags & (NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_VIRTUAL))) {
        return;
    }

    uintptr_t lo = (uintptr_t)t->mem, hi = lo + t->L.size;
    pthread_mutex_lock(&g_gws_mu);
    size_t i = gws_find(lo);
    if (i < g_ngws && g_gws[i].lo == lo && g_gws[i].hi == hi) {
        gws_rewritten(&g_gws[i]);
    } else {
        gws_set(lo, hi);
    }
    pthread_mutex_unlock(&g_gws_mu);
}
_Atomic uint64_t g_gws_clear_gen;   // incremented when gws_clear trims or removes a GPU-written span
static void gws_clear(uintptr_t lo, uintptr_t hi) {   // explicit CPU write over [lo, hi): remove or trim overlapping GPU-written spans; g_gws_mu held
    if (hi <= lo) {
        return;
    }
    size_t i = gws_find(lo), j = i;
    while (j < g_ngws && g_gws[j].lo < hi) {
        j++;
    }
    if (i == j) {
        return;
    }
    atomic_fetch_add_explicit(&g_gws_clear_gen, 1, memory_order_release);
    int nl = g_gws[i].lo < lo, nr = g_gws[j - 1].hi > hi;
    gws_span left = nl ? g_gws[i] : (gws_span){0}, right = nr ? g_gws[j - 1] : (gws_span){0};
    left.hi = lo;
    right.lo = hi;
    size_t n = (size_t)nl + (size_t)nr;
    if (n > j - i) {
        gws_room(n - (j - i));
    }
    memmove(g_gws + i + n, g_gws + j, (g_ngws - j) * sizeof *g_gws);
    g_ngws = g_ngws - (j - i) + n;
    if (nl) {
        g_gws[i++] = left;
    }
    if (nr) {
        g_gws[i] = right;
    }
}
void mtl_tex_storage_cpu_written(const tex_t *t) {
    if (!t || !t->mem || !t->L.size || !t->pool || (t->pool->flags & (NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_VIRTUAL))) {
        return;
    }
    uintptr_t lo = (uintptr_t)t->mem, hi = lo + t->L.size;
    pthread_mutex_lock(&g_gws_mu);
    gws_clear(lo, hi);
    pthread_mutex_unlock(&g_gws_mu);
}
// A span whose overlap with [lo, hi) holds no whole page of it, and which does not cover it, is a sliver of something beside it, and does not decide: textures are 512-byte aligned,
// so a GPU-drawn one may end in the page a CPU-filled one begins in; a span outlives the texture it was recorded for, so the game may hand part of that storage to a new texture; and
// a GPU write over part of a span leaves the parts outside, which can be smaller than a page (gws_set). gws_cpu_since cannot answer for a sliver (no whole page to ask the dirty
// tracker about), and taking its silence as the GPU's made the texture behind it a GPU texture: Ocarina of Time's CPU-filled 260x260 height (R32F) and hole (RGBA8) maps came up as
// zeros when the span of a 260x260 RG8 normal map (laid out at 214,528 bytes) reached 1,536 or 13,824 bytes into them, or a 2,560-byte remnant of an old span lay inside them, and
// whole terrain tiles vanished or showed another tile's surface (GitHub issue #1566). A span that covers the whole texture keeps the GPU's: a texture smaller than a page inside storage
// the GPU wrote, whose neighbours' CPU writes in the same page do not count for it either
int gws_sliver(const gws_span *s, uintptr_t lo, uintptr_t hi) {
    if (s->lo <= lo && s->hi >= hi) {
        return 0;
    }
    uintptr_t a, e;
    whole_pages(MAX(lo, s->lo), MIN(hi, s->hi), &a, &e);
    return e <= a;
}
int gws_owned(uintptr_t lo, uintptr_t hi) {   // the GPU wrote some of [lo, hi) and the CPU has not rewritten it since: the storage is not the content
    int owned = 0;
    pthread_mutex_lock(&g_gws_mu);
    for (size_t i = gws_find(lo); i < g_ngws && g_gws[i].lo < hi && !owned; i++) {
        owned = !gws_sliver(&g_gws[i], lo, hi) && !gws_cpu_since(&g_gws[i], lo, hi);
    }
    pthread_mutex_unlock(&g_gws_mu);
    return owned;
}
static void gws_take(uintptr_t lo, uintptr_t hi) {   // a texture over [lo, hi) is taken from its storage: the next GPU write there makes it a GPU texture (gws_rewritten, gws_set)
    pthread_mutex_lock(&g_gws_mu);
    for (size_t i = gws_find(lo); i < g_ngws && g_gws[i].lo < hi; i++) {
        g_gws[i].taken = 1;
    }
    pthread_mutex_unlock(&g_gws_mu);
}
void gws_drop_range(uintptr_t lo, uintptr_t hi) {
    if (hi <= lo) return;
    pthread_mutex_lock(&g_gws_mu);
    gws_clear(lo, hi);
    pthread_mutex_unlock(&g_gws_mu);
}
void gws_drop_pool(const pool_t *p) {   // the pool goes: its spans with it
    if (!p->mem || (p->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL)) {
        return;
    }

    uintptr_t lo = (uintptr_t)p->mem, hi = lo + p->size;
    pthread_mutex_lock(&g_gws_mu);
    size_t i = gws_find(lo), j = i;
    while (j < g_ngws && g_gws[j].lo < hi) {
        j++;
    }
    memmove(g_gws + i, g_gws + j, (g_ngws - j) * sizeof *g_gws);
    g_ngws -= j - i;
    pthread_mutex_unlock(&g_gws_mu);
}
// The GPU owns the texture's content: its host texture was made to be rendered into or written by shaders (nvn_ft_poll in hle_nvn.c never re-uploads such a texture from guest memory).
// Block-compressed textures rendered through a shadow (bcrt_attach) cannot carry MTLTextureUsageRenderTarget in Metal and carry g_bcrt_gpu_key instead.
char g_bcrt_gpu_key;
int mtl_tex_gpu_owned(uint64_t serial) {
    __unsafe_unretained id o = tex_get(serial);
    if (!obj_is_tex(o)) return 0;
    return (((id<MTLTexture>)o).usage & (MTLTextureUsageRenderTarget | MTLTextureUsageShaderWrite)) != 0 || objc_getAssociatedObject(o, &g_bcrt_gpu_key) != nil;
}
void mtl_tex_cpu_written(const tex_t *t) {
    uint64_t serial = t->serial;
    if (!serial) return;
    // nvn_ft_poll can mark a snapshot after Finalize. Serialize the live check with release (g_smu → g_cpu_tex_mu), so that mark goes straight to retired metadata.
    os_unfair_lock_lock(&g_smu);
    os_unfair_lock_lock(&g_cpu_tex_mu);
    int live = own_tex_live_locked(serial);
    if (live || (t->pool && t->mem)) {
        cpu_pool *cp = cpu_pool_get(t->pool, 1);
        if (!nvn_hm_get(&cp->live, &serial) && !nvn_hm_get(&cp->retired, &serial)) {
            nvn_hm_put(live ? &cp->live : &cp->retired, &serial, t->pool ? (void *)t->pool : (void *)1);
            if (live) g_cpu_tex_n++;
            own_note(serial);   // its texture IDs resolve again through the packaged path (tex_by_id view_pkg)
            static int n; if (n++ < 16) MLOG("CPU-written texture ser=%llu %ux%ux%u format %#x target %d levels %u: uploaded / re-uploaded like a swizzled texture", (unsigned long long)serial, t->d.width, t->d.height, t->d.depth, t->d.format, t->d.target, t->d.levels);
        }
    }
    os_unfair_lock_unlock(&g_cpu_tex_mu);
    os_unfair_lock_unlock(&g_smu);
}
unsigned mtl_cpu_tex_count(void) { os_unfair_lock_lock(&g_cpu_tex_mu); unsigned n = g_cpu_tex_n; os_unfair_lock_unlock(&g_cpu_tex_mu); return n; }
int tex_cpu_written(const tex_t *t) {
    if (!t || !t->serial) return 0;
    if (!cpu_pool_bit_test(cpu_pool_key(t->pool))) return 0;
    uint64_t serial = t->serial;
    os_unfair_lock_lock(&g_cpu_tex_mu);
    const cpu_pool *cp = cpu_pool_get(t->pool, 0);
    int r = cp && (nvn_hm_get(&cp->live, &serial) != NULL || nvn_hm_get(&cp->retired, &serial) != NULL);
    os_unfair_lock_unlock(&g_cpu_tex_mu);
    return r;
}
// Whether the host takes a texture's content from its storage (tex_mtl_'s packaged path): a packaged layout, CPU-written, or a sampled texture in a sparse virtual pool, which holds what
// the CPU wrote into the physical pages mapped there (Monster Hunter Rise: the hunter's innerwear, ASTC 6x6 with no packaged layout, came out magenta, and the face black) and is read
// through the page table. Render targets, images, linear and buffer textures stay GPU textures (as ft_add), except a linear texture whose storage holds its content that no view on
// its buffer can take (linear_storage_ok, made CPU-written by tex_mtl_). mtl_read_texels reads these from the storage too, on whatever thread asks
int tex_from_storage(const tex_t *t) {
    if (!t->mem) return 0;
    if (t->has_layout || tex_cpu_written(t)) return 1;
    // IMAGE only matters for an uncompressed texture, as in tex_storage_ok and tex_storage_dst: shaders cannot write a block-compressed one
    if (!t->pool || t->d.target == NVN_TEXTURE_TARGET_BUFFER || (t->d.flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET |
        NVN_TEXTURE_FLAGS_COMPRESSIBLE)) || ((t->d.flags & NVN_TEXTURE_FLAGS_IMAGE) && !fmt_compressed(t->d.format))) return 0;
    if (t->pool->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL)
        return nvn_sparse_pool(t->pool);
    // SPARSE selects the layout even in non-virtual memory. Bloodstained writes these compressed textures through a CPU-visible pool after creating them.
    // Track their storage from the start so that both the first CPU writes and later mip uploads reach the host texture.
    return (t->d.flags & NVN_TEXTURE_FLAGS_SPARSE) && !(t->pool->flags & NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS) &&
        t->d.samples <= 1 && t->d.target != NVN_TEXTURE_TARGET_1D_ARRAY && fmt_compressed(t->d.format);
}
// Storage the CPU wrote before the texture's first use (every game): until the GPU first uses a texture it has not written it, and a block-compressed one it can never render into
// (BC and ASTC formats are not colour-renderable; GPU copies into it are written into its storage too, tex_storage_dst). So a sampled block-compressed texture in a pool the CPU can
// write, with no packaged layout, whose storage holds data at its first use (tex_mtl_, submit thread) holds what the CPU wrote, flushed or not, before or after nvnTextureInitialize:
// it is made CPU-written, uploaded now and re-uploaded when its pages change. A one-time fill (tex_init_fill) is not enough: that GPU texture goes into the sharing table (own_alias_publish),
// and a new texture object over the same storage with the same description gets it back after the CPU has rewritten the storage. The Great Ace Attorney Chronicles (Japanese release
// 0100D7F00FB1A000, GitHub issue #568) decodes its court-record pictures (256x256 to 2048x2048 BC1, a CPU_CACHED pool, no flush) into storage it reuses, building a new texture over
// it for each item: they were black, and once filled once, showed the previous item's picture. An uncompressed 2D texture cannot be told from a render target by its flags (NVN has
// none for that, so tex_desc gives it render-target use), but storage the GPU has not written holds only what the CPU wrote: there it takes its storage the same way (Mario Kart World's
// terrain patches, 260x260 R16, RG8, RGBA8, R11G11B10F and RGBA16 in a CPU_CACHED pool, written with no flush: zeros, so every patch was a flat plane at its base height; see gws_span for
// Ocarina of Time's). Once the GPU writes that storage such a texture becomes a GPU texture (cpu_unc_drop), and over storage the GPU writes it keeps the flushed-range fill. An uncompressed
// 3D texture with none of the flags below is taken from its storage in any pool: Xenoblade
// Chronicles 3's particle steering fields (10x10x10 RGBA8 and RGBA16F, flags 0) were GPU textures of zeros, so every send-off particle moved along (-1, -1, -1) and sank into the ground;
// the 3D textures it renders into carry IMAGE | COMPRESSIBLE. That is what Xenoblade Chronicles 3, Breath of the Wild and Tears of the Kingdom do, not an NVN rule: a 3D render target
// with neither flag and data in its storage at first use would still be drawn into (attach gives it render-target use), but a ReadTexels of it, or a second texture object over the
// same storage, would read the storage rather than what the GPU drew.
int tex_unc(const tex_t *t) { return !fmt_compressed(t->d.format) && t->d.target != NVN_TEXTURE_TARGET_3D; }   // the uncompressed 2D kind, which the GPU can render into
// Whether the texture's storage can be what the host takes its content from, whatever it holds now (tex_cpu_content at first use, mtl_tex_cpu_rewritten after it); unc: tex_unc
int tex_storage_ok(const tex_t *t, int unc) {
    if (!t->mem || !t->pool || t->has_layout || t->d.samples > 1 || t->d.target == NVN_TEXTURE_TARGET_BUFFER) return 0;
    // not what only the GPU or the decoder fills (a display or video-decode texture, depth or stencil)
    if (unc && (fmt_depth(t->d.format) || (t->d.flags & (NVN_TEXTURE_FLAGS_DISPLAY | NVN_TEXTURE_FLAGS_VIDEO_DECODE)))) return 0;
    if (t->pool->flags & (NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS | NVN_MEMORY_POOL_FLAGS_VIRTUAL)) return 0;   // the CPU cannot write it (tex_init_fill fills it once) / sparse (tex_from_storage)
    // A sparse layout in an ordinary CPU-visible pool has its backing bytes in place. Borderlands 3 fills these heightmaps before Initialize,
    // so dirty tracking alone cannot distinguish them from an older GPU alias. Use the same ownership check as for other uncompressed textures.
    uint32_t excluded = NVN_TEXTURE_FLAGS_COMPRESSIBLE | NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET;
    if (!unc) excluded |= NVN_TEXTURE_FLAGS_SPARSE;
    // IMAGE only matters for an uncompressed texture: shaders cannot write a block-compressed one. Pokopia gives nearly every texture IMAGE (flags 0x4), its icons BC1 / BC7 in a
    // CPU_UNCACHED pool; left to the one-time fill, a new icon over reused storage got the previous icon's picture from the sharing table (xFractals/pokopia-native issue #1)
    return !((t->d.flags & excluded) || ((t->d.flags & NVN_TEXTURE_FLAGS_IMAGE) && !fmt_compressed(t->d.format)));
}
void cpu_unc_take(const tex_t *t) {   // an uncompressed texture is taken from its storage: the GPU's next write there makes it a GPU texture again (cpu_unc_drop)
    uintptr_t lo = (uintptr_t)t->mem, hi = lo + t->L.size;
    cpu_unc *u = malloc(sizeof *u);
    if (!u) {
        MDIE("cpu_unc_take: out of memory");
    }
    *u = (cpu_unc){lo, hi, t->d.format};

    uint64_t s = t->serial;
    os_unfair_lock_lock(&g_cpu_tex_mu);
    cpu_pool *cp = cpu_pool_get(t->pool, 1);
    free(nvn_hm_put(&cp->unc, &s, u));
    os_unfair_lock_unlock(&g_cpu_tex_mu);
    gws_take(lo, hi);
}
int tex_cpu_content(const tex_t *t) {
    int unc = tex_unc(t);
    const pool_t *pool = t->pool;
    if (!pool || !tex_storage_ok(t, unc)) return 0;
    // not over storage the GPU writes (gws_owned: it takes a lock); a compressed twin of a GPU texture already in g_alias whose storage was GPU-written joins that texture instead of splitting into an NvPkg
    if ((unc || tx_alias_shared(t)) && gws_owned((uintptr_t)t->mem, (uintptr_t)t->mem + t->L.size)) return 0;
    tx_gpu_write_wait_tex(t);
    if (!mem_any(t->mem, t->L.size)) return 0;
    if (unc) {
        cpu_unc_take(t);
    }
    static uint64_t n[2]; if (n[unc]++ < 4) MLOG("texture written by the CPU before its first use ser=%llu %ux%ux%u format %#x%s pool flags %#x: uploaded from its storage, re-uploaded when it changes (%llu so far)",
                                         (unsigned long long)t->serial, t->d.width, t->d.height, t->d.depth, t->d.format, unc ? " (uncompressed, in storage the GPU has not written)" : "", pool->flags, (unsigned long long)n[unc]);
    return 1;
}
// nvn_ft_poll (hle_nvn.c, tex_dirty_upload): the CPU wrote the pages of a registered texture after its first use. It is taken from its storage by the rule tex_cpu_content uses at first
// use: a texture whose storage can hold its content (tex_storage_ok); an uncompressed 2D one not while the GPU has written that storage and the CPU has not rewritten it since (gws_owned:
// MTL_REWRITE_GPU_NOW, which the poll asks again at the CPU's next write), and with the same way back (cpu_unc_take: the GPU's next write there makes it a GPU texture again). Its host
// texture's usage cannot tell: tex_desc gives every uncompressed texture made without a CPU fill render-target use, and with the usage as the test every such rewrite was dropped. Ocarina of
// Time rewrites its terrain tiles' height (260x260 R32F) and blend / hole (260x260 RGBA8, two layers) maps from the CPU as tile slots are reused while the player walks: the tiles kept
// what they held before, flat blue holes in the ground after an hour. Its normal maps, which the CPU zeroes and the GPU then draws, stay the GPU's. A block-compressed texture is uploaded
// whatever the GPU wrote: it cannot be rendered into, and GPU copies into it while registered are written into its storage too (tex_storage_dst), as are a compressed-alias pair's
// copies of what its alias was written with (bcp_after_to, an image store's too), so a GPU-written span over it does not make its storage stale (Tears of the Kingdom's BC4 atlas and
// ASTC arrays). Any other texture keeps the usage test (MTL_REWRITE_GPU: left to the GPU for good), as before
static int tex_cpu_rewrite_or_flush(const tex_t *t, int check_gpu) {
    int unc = tex_unc(t);
    if (tex_storage_ok(t, unc)) {
        if (unc && gws_owned((uintptr_t)t->mem, (uintptr_t)t->mem + t->L.size)) return MTL_REWRITE_GPU_NOW;
        if (!tex_get(t->serial) && !mem_any(t->mem, t->L.size))
            return (check_gpu && tx_gpu_write_pending_range((uint64_t)(uintptr_t)t->mem, t->L.size)) ? MTL_REWRITE_PENDING : MTL_REWRITE_ZERO;
        mtl_tex_cpu_written(t);
        if (unc) {
            cpu_unc_take(t);
        }
        return MTL_REWRITE_UPLOADED;
    }
    if (unc && (fmt_depth(t->d.format) || (t->d.flags & (NVN_TEXTURE_FLAGS_DISPLAY | NVN_TEXTURE_FLAGS_VIDEO_DECODE))))
        return MTL_REWRITE_GPU;
    int gpu_owned = mtl_tex_gpu_owned(t->serial);
    if (gpu_owned || gws_owned((uintptr_t)t->mem, (uintptr_t)t->mem + t->L.size))
        return gpu_owned ? MTL_REWRITE_GPU : MTL_REWRITE_GPU_NOW;
    if (!tex_get(t->serial) && !mem_any(t->mem, t->L.size))
        return (check_gpu && tx_gpu_write_pending_range((uint64_t)(uintptr_t)t->mem, t->L.size)) ? MTL_REWRITE_PENDING : MTL_REWRITE_ZERO;
    mtl_tex_cpu_written(t);
    // IMAGE says only that shaders may store into the texture: Tears of the Kingdom fills its rain streak texture (32x64 R8, IMAGE) from the CPU and only samples it. Any
    // uncompressed texture taken here (including 3D IMAGE and COMPRESSIBLE) becomes a GPU texture again at the GPU's next write there (cpu_unc_drop); one that already has a
    // shader-writable or render-target Metal texture was left to the GPU above (mtl_tex_gpu_owned)
    if (!fmt_compressed(t->d.format)) cpu_unc_take(t);
    return MTL_REWRITE_UPLOADED;
}
int mtl_tex_cpu_rewritten(const tex_t *t) { return tex_cpu_rewrite_or_flush(t, 1); }
int mtl_tex_cpu_flushed(const tex_t *t) { return tex_cpu_rewrite_or_flush(t, 0); }
// WriteTexels wrote a linear texture's storage (hle_nvn.c write_texels). One a view on its pool's buffer can take (linear_fit) is that view, which reads the storage itself: made
// CPU-written, it would become an upload of the whole texture at each write. Any other is taken from its storage, as tex_mtl_ takes one at its first use (linear_storage_ok), and one the
// GPU may render or store into becomes a GPU texture again at the GPU's next write there (cpu_unc_drop)
void mtl_tex_linear_cpu_written(const tex_t *t) {
    if (tx_linear_fit_exact(t)) return;
    if (linear_gpu_may_write(t)) cpu_unc_take(t);
    mtl_tex_cpu_written(t);
}
// The GPU writes storage an uncompressed texture was taken from: what the storage holds is no longer the whole truth, so the texture becomes a GPU texture with the content it has, and
// CPU writes to it are no longer uploaded. Submit thread, as tex_cpu_content is, so a texture it has just taken is seen here if its storage was written meanwhile
void cpu_unc_drop(void) {
    if (!atomic_load_explicit(&g_gws_new, memory_order_relaxed) || !atomic_exchange(&g_gws_new, 0)) return;
    struct { uint64_t ser; int fmt; } *items = NULL; uint32_t n = 0, cap = 0;
    os_unfair_lock_lock(&g_cpu_tex_mu);
    for (uint32_t p = 0; p < g_cpu_pools.cap; p++) {
        cpu_pool *cp = g_cpu_pools.vals[p];
        if (!cp || !cp->unc.n) continue;
        for (uint32_t i = 0; i < cp->unc.cap;) {
            cpu_unc *u = cp->unc.vals[i];
            if (!u || !gws_owned(u->lo, u->hi)) {
                i++;
                continue;
            }

            if (n == cap) { typeof(items) grown = realloc(items, (cap = cap ? cap * 2 : 64) * sizeof *items); if (!grown) MDIE("cpu_unc_drop: out of memory"); items = grown; }
            uint64_t s; memcpy(&s, cp->unc.keys + (size_t)i * 8, 8);
            items[n].ser = s; items[n].fmt = u->fmt; n++;
            nvn_hm_del(&cp->unc, &s);
            if (nvn_hm_del(&cp->live, &s)) g_cpu_tex_n--;
            nvn_hm_del(&cp->retired, &s);   // deletion shifts entries: examine this slot again
            free(u);
        }
    }
    os_unfair_lock_unlock(&g_cpu_tex_mu);
    for (uint32_t i = 0; i < n; i++) {
        __unsafe_unretained id o = tex_get(items[i].ser);
        if ([o isKindOfClass:[NvPkg class]]) {
            NvPkg *pk = o;
            if (atomic_load_explicit(&pk->wt_gen, memory_order_acquire) != pk->wt_flushed) wt_flush_one_pkg(pk);
            atomic_store_explicit(&pk->wt_ok, 0, memory_order_release);
            id<MTLTexture> mt = pkg_tex_for_fmt(pk, items[i].fmt, 0, 1); if (mt) tex_put(items[i].ser, mt);
        }
        own_note(items[i].ser);
    }
    if (n) { static int nl; if (nl++ < 8) MLOG("storage the GPU writes: %u uncompressed textures taken from it are GPU textures from now on", n); }
    free(items);
}
// Whether mtl_read_texels can read the texture from its storage: a block-linear layout nvn_deswizzle undoes (no linear, multisample or buffer texture)
int tex_storage_readable(const tex_t *t) {
    return t->mem && t->d.samples <= 1 && t->d.target != NVN_TEXTURE_TARGET_BUFFER && t->d.target != NVN_TEXTURE_TARGET_2D_MULTISAMPLE && t->d.target != NVN_TEXTURE_TARGET_2D_MULTISAMPLE_ARRAY
           && !(t->d.flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET));
}

// Direct linear staging for DecoderMode_NativeTexture (nvn_host_write_texture, issue #497).
// On the console, NnCodecConsumer writes each decoded frame into the client NVNtexture on the GPU.
// Routing those frames through CPU block-linear WriteTexels + live-storage GPU deswizzle let the next frame's
// CPU write overtake the GPU's deswizzle (mixing rows of two pictures) and paid CPU swizzle + mprotect + GPU deswizzle per frame.
// Instead, nvn_host_write_texture copies each linear frame into a reusable resident shared MTLBuffer ring (no lock held
// during memcpy, no per-frame buffer allocations or residency commits in steady state), and the submit thread uploads the
// latest complete slot with one GPU buffer-to-texture blit. Covers block-linear and linear movie textures, ReadTexels,
// and same-storage / sRGB-twin aliases. g_movie_mu is a strict leaf lock: no allocation, residency op, own_note or memcpy inside it.
// Movie staging constants (MOVIE_SLOTS, MOVIE_ALIAS_MAX) live in nvn_tex_mtl.h.
@interface NvMovieSlot : NSObject {
@public
    id<MTLBuffer> buf;
    size_t cap, row;
    uint32_t tw, th, w, h, bpb;
    _Atomic int in_flight;
    uint8_t writing;
}
@end
@implementation NvMovieSlot
- (void)dealloc { if (buf) res_remove(buf); }
@end
@interface NvMovieLease : NSObject { @public NvMovieSlot *slot; } @end
@implementation NvMovieLease
- (void)dealloc { if (slot) atomic_fetch_sub_explicit(&slot->in_flight, 1, memory_order_release); }
@end
typedef struct {
    uintptr_t mem;
    uint64_t size, owner_serial, gen, uploaded_gen, uploaded_serial, last_write_ns;
    uint32_t tw, th, fmt, bpb;
    int retired, many_aliases, nalias;
    uint64_t aliases[MOVIE_ALIAS_MAX];
    void *slots[MOVIE_SLOTS];   // CFBridgingRetain'ed NvMovieSlot*
    int nslots;
    void *latest;               // CFBridgingRetain'ed NvMovieSlot*
} movie_tex_t;
static pthread_mutex_t g_movie_mu = PTHREAD_MUTEX_INITIALIZER;
static nvn_hmap g_movie_pools = {.klen = 8};   // cpu_pool_key(pool) -> malloc'ed nvn_hmap (uintptr_t mem -> movie_tex_t *)
static _Atomic unsigned g_movie_live_n;
static _Atomic uint64_t g_movie_gen;   // monotonic across all movie_tex_t lifetimes so restarted decoders never collide with cached NvPkg->movie_gen
static uint64_t g_movie_trim_last;
static uint64_t g_movie_kept[8]; int g_nmovie_kept;   // submit thread only: movie serials written mid-submission, noted at next mtl_sub_begin
static void movie_kept_add(uint64_t serial) {
    if (g_nmovie_kept < 0 || !serial) return;
    for (int i = 0; i < g_nmovie_kept; i++) if (g_movie_kept[i] == serial) return;
    if (g_nmovie_kept < 8) g_movie_kept[g_nmovie_kept++] = serial;
    else g_nmovie_kept = -1;
}
void movie_kept_flush(void) {
    if (!g_nmovie_kept) return;
    if (g_nmovie_kept < 0) own_epoch();
    else for (int i = 0; i < g_nmovie_kept; i++) own_note(g_movie_kept[i]);
    g_nmovie_kept = 0;
}
static int movie_fmt_compat(uint32_t a, uint32_t b) {
    if (a == b) return 1;
    if (rgb3_comp_bytes((int)a) || rgb3_comp_bytes((int)b)) return 0;
    uint32_t pa = 0, pb = 0; uint8_t sw[4];
    if (!nvn_fmt_to_mtl((int)a, &pa, sw) || !pa || !nvn_fmt_to_mtl((int)b, &pb, sw) || !pb) return 0;
    return pa == pb || !tex_need_pfv((MTLPixelFormat)pa, (MTLPixelFormat)pb);
}
static nvn_hmap *movie_pool_get(const void *pool, int make) {   // g_movie_mu held
    uint64_t k = cpu_pool_key(pool);
    nvn_hmap *pm = nvn_hm_get(&g_movie_pools, &k);
    if (pm || !make) return pm;
    pm = calloc(1, sizeof *pm);
    if (!pm) MDIE("movie_pool_get: out of memory");
    pm->klen = sizeof(uintptr_t);
    nvn_hm_put(&g_movie_pools, &k, pm);
    return pm;
}
static movie_tex_t *movie_lookup_locked(const tex_t *t) {   // g_movie_mu held
    if (!t || !t->mem) return NULL;
    nvn_hmap *pm = movie_pool_get(t->pool, 0);
    if (!pm) return NULL;
    uintptr_t mk = (uintptr_t)t->mem;
    return nvn_hm_get(pm, &mk);
}
static int movie_match_locked(const movie_tex_t *mv, const tex_t *t) {   // g_movie_mu held
    return mv && mv->gen > 0 && mv->size == t->L.size && mv->tw == t->d.width && mv->th == t->d.height
           && t->d.target == NVN_TEXTURE_TARGET_2D && t->d.samples <= 1
           && (t->serial == mv->owner_serial || (!mv->retired && movie_fmt_compat(t->d.format, mv->fmt)));
}
typedef struct { uint64_t s[1 + MOVIE_ALIAS_MAX]; int n, epoch; } movie_notes_t;
static movie_notes_t movie_notes_take_locked(const movie_tex_t *mv) {   // g_movie_mu held
    movie_notes_t out = {0};
    if (!mv) return out;
    out.epoch = mv->many_aliases;
    if (mv->owner_serial) out.s[out.n++] = mv->owner_serial;
    for (int i = 0; i < mv->nalias; i++) out.s[out.n++] = mv->aliases[i];
    return out;
}
static void movie_notes_emit(const movie_notes_t *notes) {
    if (notes->epoch) { own_epoch(); return; }
    for (int i = 0; i < notes->n; i++) own_note(notes->s[i]);
}
static void movie_free_detached(movie_tex_t *mv) {   // outside g_movie_mu: releases retained slots (res_remove) and frees mv
    if (!mv) return;
    @autoreleasepool {
        if (mv->latest) CFRelease(mv->latest);
        for (int i = 0; i < mv->nslots; i++) if (mv->slots[i]) CFRelease(mv->slots[i]);
    }
    free(mv);
}
void movie_tex_reinit(const tex_t *t) {
    if (!atomic_load_explicit(&g_movie_live_n, memory_order_relaxed) || !t || !t->mem) return;
    movie_tex_t *drop = NULL;
    pthread_mutex_lock(&g_movie_mu);
    nvn_hmap *pm = movie_pool_get(t->pool, 0);
    if (pm) {
        uintptr_t mk = (uintptr_t)t->mem;
        movie_tex_t *mv = nvn_hm_get(pm, &mk);
        if (mv && mv->retired) { drop = nvn_hm_del(pm, &mk); atomic_fetch_sub_explicit(&g_movie_live_n, 1, memory_order_relaxed); }
    }
    pthread_mutex_unlock(&g_movie_mu);
    movie_free_detached(drop);
}
void movie_tex_retire(const tex_t *t) {
    if (!atomic_load_explicit(&g_movie_live_n, memory_order_relaxed) || !t || !t->mem) return;
    pthread_mutex_lock(&g_movie_mu);
    movie_tex_t *mv = movie_lookup_locked(t);
    if (mv && mv->owner_serial == t->serial) mv->retired = 1;
    pthread_mutex_unlock(&g_movie_mu);
}
int mtl_tex_movie_active(const tex_t *t) {
    if (!atomic_load_explicit(&g_movie_live_n, memory_order_relaxed) || !t || !t->mem) return 0;
    pthread_mutex_lock(&g_movie_mu);
    int ok = movie_match_locked(movie_lookup_locked(t), t);
    pthread_mutex_unlock(&g_movie_mu);
    return ok;
}
void mtl_tex_movie_drop(const tex_t *t) {
    if (!atomic_load_explicit(&g_movie_live_n, memory_order_relaxed) || !t || !t->mem) return;
    movie_tex_t *drop = NULL; movie_notes_t notes = {0};
    pthread_mutex_lock(&g_movie_mu);
    nvn_hmap *pm = movie_pool_get(t->pool, 0);
    if (pm) {
        uintptr_t mk = (uintptr_t)t->mem;
        movie_tex_t *mv = nvn_hm_get(pm, &mk);
        if (mv) {
            notes = movie_notes_take_locked(mv);
            drop = nvn_hm_del(pm, &mk);
            atomic_fetch_sub_explicit(&g_movie_live_n, 1, memory_order_relaxed);
        }
    }
    pthread_mutex_unlock(&g_movie_mu);
    if (drop) { movie_free_detached(drop); movie_notes_emit(&notes); }
}
void movie_tex_drop_pool(const void *pool) {
    if (!pool || !atomic_load_explicit(&g_movie_live_n, memory_order_relaxed)) return;
    nvn_hmap *pm = NULL;
    pthread_mutex_lock(&g_movie_mu);
    uint64_t k = cpu_pool_key(pool);
    pm = nvn_hm_del(&g_movie_pools, &k);
    if (pm) atomic_fetch_sub_explicit(&g_movie_live_n, pm->n, memory_order_relaxed);
    pthread_mutex_unlock(&g_movie_mu);
    if (!pm) return;
    for (uint32_t i = 0; i < pm->cap; i++) if (pm->vals[i]) movie_free_detached(pm->vals[i]);
    free(pm->keys); free(pm->vals); free(pm);
}
void movie_trim(int all) {
    if (!atomic_load_explicit(&g_movie_live_n, memory_order_relaxed)) return;
    uint64_t now = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    if (!all && now - g_movie_trim_last < 250000000ull) return;
    g_movie_trim_last = now;
    void *drops[64]; int nd = 0;
    pthread_mutex_lock(&g_movie_mu);
    for (uint32_t p = 0; p < g_movie_pools.cap && nd < 64; p++) {
        nvn_hmap *pm = g_movie_pools.vals[p];
        if (!pm) continue;
        for (uint32_t i = 0; i < pm->cap && nd < 64; i++) {
            movie_tex_t *mv = pm->vals[i];
            if (!mv || (!all && now - mv->last_write_ns < g_spare_idle_ns)) continue;
            if (mv->latest && mv->uploaded_gen >= mv->gen && nd < 64) {
                NvMovieSlot *ls = (__bridge NvMovieSlot *)mv->latest;
                if (!ls->writing && atomic_load_explicit(&ls->in_flight, memory_order_acquire) == 0) {
                    drops[nd++] = mv->latest; mv->latest = NULL;
                }
            }
            int w = 0;
            for (int k = 0; k < mv->nslots; k++) {
                void *sp = mv->slots[k];
                NvMovieSlot *s = (__bridge NvMovieSlot *)sp;
                if (sp != mv->latest && !s->writing && atomic_load_explicit(&s->in_flight, memory_order_acquire) == 0 && nd < 64) {
                    drops[nd++] = sp;
                } else {
                    mv->slots[w++] = sp;
                }
            }
            mv->nslots = w;
        }
    }
    pthread_mutex_unlock(&g_movie_mu);
    if (nd) @autoreleasepool { for (int i = 0; i < nd; i++) CFRelease(drops[i]); }
}
int mtl_tex_movie_write(const tex_t *t, const void *src, int w, int h, size_t row) {
    if (!g_dev || !t || !src || !t->mem || !t->serial || t->d.target != NVN_TEXTURE_TARGET_2D || t->d.samples > 1) return 0;
    if (w <= 0 || h <= 0 || !t->d.width || !t->d.height || (uint32_t)w > t->d.width || (uint32_t)h > t->d.height) return 0;
    if (t->d.width > 16384 || t->d.height > 16384) return 0;
    int bw = 0, bh = 0, bpb = nvn_fmt_bpb(t->d.format, &bw, &bh);
    uint32_t pf = 0; uint8_t swz[4];
    if (bw != 1 || bh != 1 || bpb <= 0 || rb_packed_shift(t->d.format) || rgb3_comp_bytes(t->d.format) || !nvn_fmt_to_mtl(t->d.format, &pf, swz) || !pf) return 0;
    size_t tw = t->d.width, th = t->d.height, dst_row = tw * (size_t)bpb, cap = dst_row * th;
    size_t wb = (size_t)w * (size_t)bpb, src_row = row ? row : wb;
    @autoreleasepool {
    NvMovieSlot *picked = nil; int from_ring = 0; movie_tex_t *old_mv = NULL;
    pthread_mutex_lock(&g_movie_mu);
    nvn_hmap *pm = movie_pool_get(t->pool, 1);
    uintptr_t mk = (uintptr_t)t->mem;
    movie_tex_t *mv = nvn_hm_get(pm, &mk);
    if (mv && (mv->tw != tw || mv->th != th || mv->fmt != t->d.format || mv->size != t->L.size)) {
        old_mv = nvn_hm_del(pm, &mk); mv = NULL;
        atomic_fetch_sub_explicit(&g_movie_live_n, 1, memory_order_relaxed);
    }
    if (!mv) {
        mv = calloc(1, sizeof *mv);
        if (!mv) MDIE("mtl_tex_movie_write: out of memory");
        mv->mem = mk; mv->size = t->L.size; mv->owner_serial = t->serial;
        mv->tw = (uint32_t)tw; mv->th = (uint32_t)th; mv->fmt = t->d.format; mv->bpb = (uint32_t)bpb;
        nvn_hm_put(pm, &mk, mv);
        atomic_fetch_add_explicit(&g_movie_live_n, 1, memory_order_relaxed);
    } else if (mv->retired || mv->owner_serial != t->serial) {
        mv->owner_serial = t->serial; mv->retired = 0; mv->nalias = 0; mv->many_aliases = 0;
    }
    for (int i = 0; i < mv->nslots; i++) {
        NvMovieSlot *s = (__bridge NvMovieSlot *)mv->slots[i];
        if (mv->slots[i] != mv->latest && !s->writing && atomic_load_explicit(&s->in_flight, memory_order_acquire) == 0 && s->cap == cap) {
            s->writing = 1; picked = s; from_ring = 1; break;
        }
    }
    pthread_mutex_unlock(&g_movie_mu);
    movie_free_detached(old_mv);
    if (!picked) {
        id<MTLBuffer> buf = [g_dev newBufferWithLength:cap options:MTLResourceStorageModeShared];
        if (!buf) return 0;
        res_add(buf);
        picked = [NvMovieSlot new];
        picked->buf = buf; picked->cap = cap; picked->row = dst_row;
        picked->tw = (uint32_t)tw; picked->th = (uint32_t)th; picked->bpb = (uint32_t)bpb;
        picked->writing = 1;
    }
    uint8_t *dst = picked->buf.contents;
    if ((size_t)w == tw && (size_t)h == th) {
        if (src_row == dst_row) memcpy(dst, src, cap);
        else for (int y = 0; y < h; y++) memcpy(dst + (size_t)y * dst_row, (const uint8_t *)src + (size_t)y * src_row, dst_row);
    } else {
        if (picked->w > (uint32_t)w || picked->h > (uint32_t)h) memset(dst, 0, cap);
        for (int y = 0; y < h; y++) memcpy(dst + (size_t)y * dst_row, (const uint8_t *)src + (size_t)y * src_row, wb);
    }
    picked->w = (uint32_t)w; picked->h = (uint32_t)h;
    void *old_latest = NULL; movie_notes_t notes = {0}; int published = 0;
    uint64_t now = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    pthread_mutex_lock(&g_movie_mu);
    mv = movie_lookup_locked(t);
    picked->writing = 0;
    if (mv && mv->owner_serial == t->serial && mv->tw == tw && mv->th == th && mv->fmt == t->d.format && mv->size == t->L.size) {
        if (!from_ring && mv->nslots < MOVIE_SLOTS) mv->slots[mv->nslots++] = (void *)CFBridgingRetain(picked);
        old_latest = mv->latest;
        mv->latest = (void *)CFBridgingRetain(picked);
        mv->gen = atomic_fetch_add_explicit(&g_movie_gen, 1, memory_order_relaxed) + 1; mv->last_write_ns = now;
        notes = movie_notes_take_locked(mv);
        published = 1;
    }
    pthread_mutex_unlock(&g_movie_mu);
    if (old_latest) CFRelease(old_latest);
    if (published) movie_notes_emit(&notes);
    return 1;
    }
}
static id<MTLTexture> movie_upload_slot(const tex_t *t, NvMovieLease *lease, id<MTLTexture> reuse, MTLTextureUsage keep) {
    NvMovieSlot *slot = lease->slot;
    struct timespec a, b; clock_gettime(CLOCK_MONOTONIC, &a);
    MTLTextureDescriptor *d = tx_tex_desc(t, 1);
    if (!d) return nil;
    d.usage |= keep & (MTLTextureUsageRenderTarget | MTLTextureUsagePixelFormatView);
    id<MTLTexture> mt = reuse && reuse.pixelFormat == d.pixelFormat && reuse.width == d.width && reuse.height == d.height && reuse.mipmapLevelCount == d.mipmapLevelCount && reuse.textureType == d.textureType
                        && (reuse.usage & d.usage) == d.usage
                        ? reuse : [g_dev newTextureWithDescriptor:d];
    if (!mt) { TEX_RED_ONCE(6, "failed to create MTLTexture %ux%u format %#x target %d", t->d.width, t->d.height, t->d.format, t->d.target); return nil; }
    tex_meta_set(mt, t, TEX_META_PACKAGED, 0);
    res_add(mt);
    tx_up_begin();
    if (mt != reuse && d.mipmapLevelCount > 1) {
        id<MTLBuffer> zb = zero_buf((size_t)MAX(d.width >> 1, (NSUInteger)1) * (size_t)slot->bpb);
        if (zb) for (NSUInteger l = 1; l < d.mipmapLevelCount; l++) {
            NSUInteger lw = MAX(d.width >> l, (NSUInteger)1), lh = MAX(d.height >> l, (NSUInteger)1), lrow = lw * (NSUInteger)slot->bpb;
            NSUInteger step = MAX((NSUInteger)1, MIN(lh, zb.length / lrow));
            for (NSUInteger y0 = 0; y0 < lh; y0 += step) {
                NSUInteger n = MIN(step, lh - y0);
                tx_up_blit_at(zb, 0, lrow, lrow * n, MTLSizeMake(lw, n, 1), mt, 0, l, MTLOriginMake(0, y0, 0), 0);
            }
        }
    }
    tx_up_keep_obj(lease, 1);
    tx_up_blit_at(slot->buf, 0, slot->row, slot->row * slot->th, MTLSizeMake(slot->tw, slot->th, 1), mt, 0, 0, MTLOriginMake(0, 0, 0), 0);
    tx_up_flush_if_idle();
    clock_gettime(CLOCK_MONOTONIC, &b); uint64_t d_ = (uint64_t)((b.tv_sec - a.tv_sec) * 1000000000ll + b.tv_nsec - a.tv_nsec);
    tx_up_track_tex(mt, slot->row * slot->th, d_);
    return mt;
}
// Build a pixel-format view on a live movie texture that already holds cur_gen (after staging was trimmed)
static id<MTLTexture> movie_fresh_view(const tex_t *t, uint64_t cur_gen, uint64_t up_ser, uint64_t owner_ser) {
    uint64_t srcs[2] = {up_ser, owner_ser};
    for (int i = 0; i < 2; i++) {
        uint64_t src_ser = srcs[i];
        if (!src_ser || src_ser == t->serial || (i == 1 && src_ser == srcs[0])) continue;
        id oh = tex_get(src_ser);
        if (![oh isKindOfClass:[NvPkg class]]) continue;
        NvPkg *opk = oh;
        if (!opk->tex || opk->movie_gen != cur_gen) continue;
        MTLTextureDescriptor *d = tx_tex_desc(t, 1);
        if (!d) continue;
        id<MTLTexture> base = opk->tex.parentTexture ?: opk->tex;
        id<MTLTexture> v = [base newTextureViewWithPixelFormat:d.pixelFormat textureType:base.textureType levels:NSMakeRange(0, base.mipmapLevelCount) slices:NSMakeRange(0, base.arrayLength) swizzle:base.swizzle];
        if (v) return v;
    }
    return nil;
}
// Returns 1 if t is a direct-uploaded movie texture (writing result to *out), 0 otherwise
int movie_tex_resolve(const tex_t *t, int off, id<MTLTexture> __strong *owned, void **out) {
    if (!atomic_load_explicit(&g_movie_live_n, memory_order_relaxed) || !t->mem) return 0;
    uint64_t cur_gen = 0, owner_ser = 0, up_ser = 0; int matched = 0;
    pthread_mutex_lock(&g_movie_mu);
    movie_tex_t *mv = movie_lookup_locked(t);
    if (movie_match_locked(mv, t)) {
        matched = 1; cur_gen = mv->gen; owner_ser = mv->owner_serial;
        up_ser = mv->uploaded_gen == mv->gen ? mv->uploaded_serial : 0;
        if (t->serial != mv->owner_serial && !mv->many_aliases) {
            int seen = 0; for (int i = 0; i < mv->nalias; i++) if (mv->aliases[i] == t->serial) { seen = 1; break; }
            if (!seen) { if (mv->nalias < MOVIE_ALIAS_MAX) mv->aliases[mv->nalias++] = t->serial; else mv->many_aliases = 1; }
        }
    }
    pthread_mutex_unlock(&g_movie_mu);
    if (!matched) return 0;
    id have = tex_get(t->serial);
    NvPkg *pk = [have isKindOfClass:[NvPkg class]] ? have : nil;
    if (!pk && !have && !(t->pool && nvn_sparse_pool(t->pool)) && (pk = pkg_shared(t))) tex_put(t->serial, pk);
    if (off) {
        if (pk && pk->tex && pk->movie_gen == cur_gen) { *out = tex_mtl_result(pkg_tex_for(pk, t, 1, owned != NULL), owned); return 1; }
        id<MTLTexture> fresh = movie_fresh_view(t, cur_gen, up_ser, owner_ser);
        if (fresh && (owned || !fresh.parentTexture)) { *out = tex_mtl_result(fresh, owned); return 1; }
        if (pk && pk->tex) { *out = tex_mtl_result(pkg_tex_for(pk, t, 1, owned != NULL), owned); return 1; }
        TEX_RED_ONCE(7, "movie texture ser=%llu resolved first off the submit thread: no host texture until the submit thread uploads it", (unsigned long long)t->serial);
        *out = NULL; return 1;
    }
    if (pk) {
        if (!tx_in_pool_walk()) pk->used_tu = tx_tu_now();
        int lost = tx_up_lost_take(pk->tex);
        int need_up = pk->movie_gen != cur_gen || lost;
        if (need_up && !lost && pk->movie_gen && atomic_load_explicit(&g_sub_open, memory_order_relaxed) && pk->sub == tx_sub_serial()) {
            movie_kept_add(t->serial);
            *out = tex_mtl_result(pkg_tex_for(pk, t, 0, owned != NULL), owned); return 1;
        }
        if (!need_up) { pk->sub = tx_sub_serial(); *out = tex_mtl_result(pkg_tex_for(pk, t, 0, owned != NULL), owned); return 1; }
    }
    NvMovieSlot *slot = nil; uint64_t up_gen = 0; movie_notes_t notes = {0};
    pthread_mutex_lock(&g_movie_mu);
    mv = movie_lookup_locked(t);
    if (movie_match_locked(mv, t) && mv->latest) {
        slot = (__bridge NvMovieSlot *)mv->latest;
        atomic_fetch_add_explicit(&slot->in_flight, 1, memory_order_acq_rel);
        up_gen = mv->gen;
        notes = movie_notes_take_locked(mv);
    } else if (movie_match_locked(mv, t)) {
        cur_gen = mv->gen; owner_ser = mv->owner_serial;
        up_ser = mv->uploaded_gen == mv->gen ? mv->uploaded_serial : 0;
    }
    pthread_mutex_unlock(&g_movie_mu);
    NvMovieLease *lease = nil;
    if (slot) { lease = [NvMovieLease new]; lease->slot = slot; }
    if (!lease) {
        id<MTLTexture> v = movie_fresh_view(t, cur_gen, up_ser, owner_ser);
        if (v) {
            if (pk) {
                id<MTLTexture> old = pk->tex;
                pkg_replace_texture(pk, v); pk->fmt = t->d.format; pk->stored = 0; pk->part = 0; pk->span = NULL; pkg_edges_drop(pk); pk->movie_gen = cur_gen; pk->sub = tx_sub_serial(); atomic_store_explicit(&pk->wt_ok, 0, memory_order_release);
                if (old && old != v) {
                    if (old.parentTexture) defer_obj_unref(old);
                    else {
                        if (pk->spare && pk->spare != v) defer_obj_release(pk->spare);
                        pk->spare = old; pk->spare_fence = g_fence + 1; spare_note(pk);
                    }
                }
                own_note(t->serial);
            } else {
                pk = [NvPkg new]; pk->mem = (uintptr_t)t->mem; pk->pool = t->pool; pk->size = t->L.size; pk->fmt = t->d.format; pk->used_tu = tx_tu_now();
                pk->lost_gen = tx_up_lost_gen(); pk->sub = tx_sub_serial(); pk->tex = v; pk->movie_gen = cur_gen;
                tex_put(t->serial, pk);
                if (!(t->pool && nvn_sparse_pool(t->pool))) pkg_share_put(t, pk);
            }
            *out = tex_mtl_result(v, owned); return 1;
        }
        if (pk && pk->tex) { *out = tex_mtl_result(pkg_tex_for(pk, t, 0, owned != NULL), owned); return 1; }
        *out = NULL; return 1;
    }
    id<MTLTexture> reuse = nil; MTLTextureUsage keep = 0;
    if (pk) {
        keep = pk->tex.usage;
        if (pk->spare) {
            uint64_t done = atomic_load(&g_done);
            if (pk->spare_fence <= done && pk->spare.usage == pk->tex.usage && own_object_free(pk->spare)) reuse = pk->spare;
        }
    }
    tex_t up = *t; if (pk && pk->fmt) up.d.format = pk->fmt;
    id<MTLTexture> nt = movie_upload_slot(&up, lease, reuse, keep);
    if (!nt) { *out = pk ? tex_mtl_result(pkg_tex_for(pk, t, 0, owned != NULL), owned) : NULL; return 1; }
    if (pk) {
        id<MTLTexture> old = pk->tex;
        pkg_replace_texture(pk, nt); pk->stored = 0; pk->part = 0; pk->span = NULL; pkg_edges_drop(pk); pk->movie_gen = up_gen; pk->sub = tx_sub_serial(); atomic_store_explicit(&pk->wt_ok, 0, memory_order_release);
        if (old.parentTexture) {
            defer_obj_unref(old);
        } else {
            if (pk->spare && pk->spare != nt) defer_obj_release(pk->spare);
            pk->spare = old; pk->spare_fence = g_fence + 1; spare_note(pk);
        }
        g_pkg_reuploads++;
    } else {
        pk = [NvPkg new];
        pk->mem = (uintptr_t)t->mem; pk->pool = t->pool; pk->size = t->L.size; pk->fmt = t->d.format; pk->used_tu = tx_tu_now();
        pk->lost_gen = tx_up_lost_gen(); pk->sub = tx_sub_serial();
        pk->tex = nt; pk->movie_gen = up_gen;
        g_pkg_uploads++;
        tex_put(t->serial, pk);
        if (!(t->pool && nvn_sparse_pool(t->pool))) pkg_share_put(t, pk);
    }
    pthread_mutex_lock(&g_movie_mu);
    mv = movie_lookup_locked(t);
    if (mv && mv->gen >= up_gen && up_gen >= mv->uploaded_gen) { mv->uploaded_gen = up_gen; mv->uploaded_serial = t->serial; }
    pthread_mutex_unlock(&g_movie_mu);
    movie_notes_emit(&notes);
    *out = tex_mtl_result(pkg_tex_for(pk, t, 0, owned != NULL), owned); return 1;
}
// ReadTexels on a direct-uploaded movie texture: 1 = read from immutable staging slot, -1 = movie texture without live staging (read back from GPU pk->tex), 0 = not a movie texture
int movie_read_texels(const tex_t *t, unsigned level, unsigned layer0, const NVNcopyRegion *r, uint8_t *dst, size_t row) {
    if (!atomic_load_explicit(&g_movie_live_n, memory_order_relaxed) || !t || !t->mem) return 0;
    NvMovieSlot *slot = nil; int matched = 0;
    pthread_mutex_lock(&g_movie_mu);
    movie_tex_t *mv = movie_lookup_locked(t);
    if (movie_match_locked(mv, t)) {
        matched = 1;
        if (!level && !layer0 && !r->zoffset && (r->depth == 0 || r->depth == 1) && mv->latest) {
            slot = (__bridge NvMovieSlot *)mv->latest;
            atomic_fetch_add_explicit(&slot->in_flight, 1, memory_order_acq_rel);
        }
    }
    pthread_mutex_unlock(&g_movie_mu);
    if (!matched) return 0;
    if (!slot) return -1;
    NvMovieLease *lease = [NvMovieLease new]; lease->slot = slot;
    NvMovieSlot *s = lease->slot;
    size_t x0 = (size_t)r->xoffset * (size_t)s->bpb, y0 = (size_t)r->yoffset;
    size_t wb = (size_t)r->width * (size_t)s->bpb, hb = (size_t)r->height, drow = row ? row : wb;
    if (x0 + wb > s->row || (y0 + hb) * s->row > s->cap) return -1;
    const uint8_t *src = s->buf.contents;
    for (size_t y = 0; y < hb; y++) memcpy(dst + y * drow, src + (y0 + y) * s->row + x0, wb);
    return 1;
}
// Direct linear sub-region staging for WriteTexels onto already-uploaded packaged textures.
// Virtual-texturing / MegaTexture engines (id Tech 6) update huge 10-48 MB page caches and page tables via hundreds of tiny WriteTexels calls per frame
// (16x16 BC7 = 256 bytes, 8x1 RG8 = 16 bytes). Writing those into write-protected pool memory forced full 10-48 MB GPU deswizzle re-uploads, 48 MB temporary
// staging allocations, repeated residency commits, and thousands of mprotect calls per frame. Instead, write the swizzled sub-region synchronously into guest
// storage through a lazy zero-copy RW vm_remap alias (leaving guest PROT_READ intact so nvn_dirty does not trigger full re-uploads, while keeping guest storage
// byte-for-byte coherent for ReadTexels, eviction, dropped batches, and any later direct CPU writes even in the same 16 KB host page), and stage the linear
// sub-region in a reusable shared MTLBuffer slab ring to blit only the updated rectangles into pk->tex on g_q4 at submission start (before g_cb runs, after all
// prior submissions).
// DM_NVN_WT_SUBREGION=0 disables this path for A/B testing.
enum { WT_SLAB_SIZE = 4u << 20, WT_SLAB_MAX = 8, WT_PATCH_MAX = 1u << 20, WT_WAVE_MAX = 256, WT_ALIAS_VA_MAX = 256u << 20 };
_Atomic size_t g_wt_alias_va;
@implementation NvWtAlias
- (void)dealloc {
    if (base) {
        munmap(base, len);
        atomic_fetch_sub_explicit(&g_wt_alias_va, len, memory_order_relaxed);
    }
}
@end
@interface NvWtSlab : NSObject {
@public
    id<MTLBuffer> buf;
    size_t cap, used;
    uint64_t last_ns;
    _Atomic int in_flight;
}
@end
@implementation NvWtSlab
- (void)dealloc { if (buf) res_remove(buf); }
@end
@interface NvWtLease : NSObject { @public NvWtSlab *slab; } @end
@implementation NvWtLease
- (void)dealloc { if (slab) atomic_fetch_sub_explicit(&slab->in_flight, 1, memory_order_release); }
@end
typedef struct {
    void *slab;     // CFBridgingRetain'ed NvWtSlab*
    void *pkg;      // CFBridgingRetain'ed NvPkg*
    size_t off, row, img;
    uint64_t gen, own_gen;
    uint32_t x, y, z, w, h, d;
    uint16_t level, slice;
    uint8_t flight; // 1 on the patch that owns the reservation's in_flight increment
} wt_patch_t;
static pthread_mutex_t g_wt_mu = PTHREAD_MUTEX_INITIALIZER;
static void *g_wt_slabs[WT_SLAB_MAX]; static int g_nwt_slabs;
static void *g_wt_cur;   // non-owning pointer into g_wt_slabs (currently open slab)
static NSHashTable *g_wt_alias_pkgs;   // weak NvPkg* set holding an active NvWtAlias; guarded by g_wt_mu
static wt_patch_t *g_wt_patches; static size_t g_nwt_patches, g_cwt_patches;
static uint64_t g_wt_trim_last;
static _Atomic uint64_t g_wt_blits_total, g_wt_bytes_total;
void mtl_wt_stats(uint64_t *blits, uint64_t *bytes) {
    if (blits) *blits = atomic_load_explicit(&g_wt_blits_total, memory_order_relaxed);
    if (bytes) *bytes = atomic_load_explicit(&g_wt_bytes_total, memory_order_relaxed);
}
static int wt_subregion_on(void) { static int on = -1; if (on < 0) { const char *e = getenv("DM_NVN_WT_SUBREGION"); on = !e || atoi(e) != 0; } return on; }
int wt_pkg_eligible(const NvPkg *pk, const tex_t *t) {
    return pk && pk->tex && !pk->tex.parentTexture && !pk->sparse && !pk->ps && !pk->view && !pk->movie_gen
        && !(t->d.flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET))
        && t->d.samples <= 1 && !rb_packed_shift(t->d.format) && !rgb3_comp_bytes(t->d.format) && !fmt_depth(t->d.format)
        && (t->d.target == NVN_TEXTURE_TARGET_2D || t->d.target == NVN_TEXTURE_TARGET_2D_ARRAY ||
            t->d.target == NVN_TEXTURE_TARGET_3D || t->d.target == NVN_TEXTURE_TARGET_CUBEMAP ||
            t->d.target == NVN_TEXTURE_TARGET_CUBEMAP_ARRAY);
}
static void wt_patch_release(wt_patch_t *p) {
    if (p->flight && p->slab) atomic_fetch_sub_explicit(&((__bridge NvWtSlab *)p->slab)->in_flight, 1, memory_order_release);
    if (p->slab) CFRelease(p->slab);
    if (p->pkg) CFRelease(p->pkg);
}
void wt_drop_pool(const void *pool) {
    if (!pool) return;
    wt_patch_t *drop = NULL; size_t nd = 0, cd = 0;
    @autoreleasepool {
    NSMutableArray *drop_al = nil;
    pthread_mutex_lock(&g_wt_mu);
    size_t w = 0;
    for (size_t i = 0; i < g_nwt_patches; i++) {
        NvPkg *pk = (__bridge NvPkg *)g_wt_patches[i].pkg;
        if (pk && pk->pool == pool) {
            atomic_store_explicit(&pk->wt_ok, 0, memory_order_release);
            if (nd == cd) { cd = cd ? cd * 2 : 32; drop = realloc_or_die(drop, cd * sizeof *drop, "wt_drop_pool"); }
            drop[nd++] = g_wt_patches[i];
        } else {
            g_wt_patches[w++] = g_wt_patches[i];
        }
    }
    g_nwt_patches = w;
    if (!w) atomic_store_explicit(&g_wt_pending, 0, memory_order_release);
    if (g_wt_alias_pkgs.count) {
        NSMutableArray *rm = nil;
        for (NvPkg *pk in g_wt_alias_pkgs) {
            if (pk->pool == pool) {
                atomic_store_explicit(&pk->wt_ok, 0, memory_order_release);
                if (pk->wt_alias) {
                    if (!drop_al) drop_al = [NSMutableArray array];
                    [drop_al addObject:pk->wt_alias];
                    pk->wt_alias = nil;
                }
                if (!rm) rm = [NSMutableArray array];
                [rm addObject:pk];
            }
        }
        for (NvPkg *pk in rm) [g_wt_alias_pkgs removeObject:pk];
    }
    pthread_mutex_unlock(&g_wt_mu);
    for (size_t i = 0; i < nd; i++) wt_patch_release(&drop[i]);
    [drop_al removeAllObjects];
    }
    free(drop);
}
void wt_trim(int all) {
    uint64_t now = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    if (!all && now - g_wt_trim_last < 250000000ull) return;
    g_wt_trim_last = now;
    void *drops[WT_SLAB_MAX]; int nd = 0;
    @autoreleasepool {
    NSMutableArray *drop_al = nil;
    pthread_mutex_lock(&g_wt_mu);
    int w = 0;
    for (int i = 0; i < g_nwt_slabs; i++) {
        NvWtSlab *s = (__bridge NvWtSlab *)g_wt_slabs[i];
        if (atomic_load_explicit(&s->in_flight, memory_order_acquire) == 0 &&
            (all || (g_wt_slabs[i] != g_wt_cur && now - s->last_ns >= g_spare_idle_ns))) {
            if (g_wt_slabs[i] == g_wt_cur) g_wt_cur = NULL;
            drops[nd++] = g_wt_slabs[i];
        } else {
            g_wt_slabs[w++] = g_wt_slabs[i];
        }
    }
    g_nwt_slabs = w;
    if (g_wt_alias_pkgs.count) {
        NSMutableArray *rm = nil;
        for (NvPkg *pk in g_wt_alias_pkgs) {
            if (!pk->wt_alias || all || now - pk->wt_alias->last_ns >= g_spare_idle_ns) {
                if (pk->wt_alias) {
                    if (!drop_al) drop_al = [NSMutableArray array];
                    [drop_al addObject:pk->wt_alias];
                    pk->wt_alias = nil;
                }
                if (!rm) rm = [NSMutableArray array];
                [rm addObject:pk];
            }
        }
        for (NvPkg *pk in rm) [g_wt_alias_pkgs removeObject:pk];
    }
    pthread_mutex_unlock(&g_wt_mu);
    for (int i = 0; i < nd; i++) if (drops[i]) CFRelease(drops[i]);
    [drop_al removeAllObjects];
    }
}
static NvWtAlias *wt_alias_get(NvPkg *pk, uint64_t now) {
    pthread_mutex_lock(&g_wt_mu);
    NvWtAlias *al = pk->wt_alias;
    if (al) {
        al->last_ns = now;
        pthread_mutex_unlock(&g_wt_mu);
        return al;
    }
    pthread_mutex_unlock(&g_wt_mu);
    uintptr_t pg = (uintptr_t)getpagesize();
    uintptr_t lo = pk->mem & ~(pg - 1);
    uintptr_t hi = (pk->mem + pk->size + pg - 1) & ~(pg - 1);
    if (hi <= lo) return nil;
    size_t len = (size_t)(hi - lo);
    if (len > WT_ALIAS_VA_MAX) return nil;
    if (atomic_load_explicit(&g_wt_alias_va, memory_order_relaxed) + len > WT_ALIAS_VA_MAX) {
        NSMutableArray *evict = nil;
        pthread_mutex_lock(&g_wt_mu);
        if (g_wt_alias_pkgs.count) {
            NSMutableArray *rm = nil;
            for (NvPkg *other in g_wt_alias_pkgs) {
                if (other == pk) continue;
                if (other->wt_alias) {
                    if (!evict) evict = [NSMutableArray array];
                    [evict addObject:other->wt_alias];
                    other->wt_alias = nil;
                }
                if (!rm) rm = [NSMutableArray array];
                [rm addObject:other];
            }
            for (NvPkg *other in rm) [g_wt_alias_pkgs removeObject:other];
        }
        pthread_mutex_unlock(&g_wt_mu);
        [evict removeAllObjects];
        if (atomic_load_explicit(&g_wt_alias_va, memory_order_relaxed) + len > WT_ALIAS_VA_MAX) return nil;
    }
    vm_address_t to = 0; vm_prot_t cur = 0, max = 0;
    if (vm_remap(mach_task_self(), &to, (vm_size_t)len, 0, VM_FLAGS_ANYWHERE,
                 mach_task_self(), (vm_address_t)lo, FALSE, &cur, &max, VM_INHERIT_NONE) != KERN_SUCCESS)
        return nil;
    if (mprotect((void *)to, len, PROT_READ | PROT_WRITE) != 0) {
        munmap((void *)to, len);
        return nil;
    }
    NvWtAlias *fresh = [NvWtAlias new];
    fresh->base = (uint8_t *)to;
    fresh->mem = (uint8_t *)to + (pk->mem - lo);
    fresh->len = len;
    fresh->last_ns = now;
    atomic_fetch_add_explicit(&g_wt_alias_va, len, memory_order_relaxed);
    NvWtAlias *ret = nil;
    pthread_mutex_lock(&g_wt_mu);
    if (atomic_load_explicit(&pk->wt_ok, memory_order_acquire)) {
        if (pk->wt_alias) {
            pk->wt_alias->last_ns = now;
            ret = pk->wt_alias;
        } else {
            pk->wt_alias = fresh;
            if (!g_wt_alias_pkgs) g_wt_alias_pkgs = [NSHashTable weakObjectsHashTable];
            [g_wt_alias_pkgs addObject:pk];
            ret = fresh;
        }
    }
    pthread_mutex_unlock(&g_wt_mu);
    return ret;
}
// Validate that every slice of region r fits in t's block-linear layout and within storage_size, then optionally swizzle src into dst_mem (when non-NULL).
static int wt_bl_check_or_write(uint8_t *dst_mem, size_t storage_size, const tex_t *t, unsigned level, unsigned layer0, const NVNcopyRegion *r, const uint8_t *src, size_t row, size_t img, int bw, int bh, int bpb) {
    int nz = r->depth ? r->depth : 1;
    int is3d = t->d.target == NVN_TEXTURE_TARGET_3D;
    uint32_t x0 = (uint32_t)(r->xoffset / bw) * (uint32_t)bpb, y0 = (uint32_t)(r->yoffset / bh);
    size_t wb = (size_t)((r->width + bw - 1) / bw) * (size_t)bpb, hb = (size_t)((r->height + bh - 1) / bh);
    uint32_t x1 = x0 + (uint32_t)wb - 1, y1 = y0 + (uint32_t)hb - 1;
    int gob_ord = nvn_gob_order(&t->d);
    uint32_t lgobs = nvn_tex_level_gobs(&t->d, level) * 64u;
    for (int z = 0; z < nz; z++) {
        unsigned layer = is3d ? 0 : layer0 + (unsigned)(r->zoffset + z);
        unsigned slice = is3d ? (unsigned)(r->zoffset + z) : 0;
        uint32_t row_bytes, rows, slices, gbpb; uint64_t base; unsigned th, td;
        if (nvn_deswizzle_geom(&t->d, level, layer, &row_bytes, &rows, &slices, &base, &th, &td, &gbpb) ||
            (int)gbpb != bpb || r->xoffset < 0 || r->yoffset < 0 || slice >= slices || x0 + wb > row_bytes || y0 + hb > rows)
            return -1;
        uint32_t lb = lgobs < row_bytes ? row_bytes : lgobs;
        uint32_t block_h = 1u << th, block_d = 1u << td;
        uint64_t gobs_x = (lb + 63u) / 64u, blocks_y = (rows + 8u * block_h - 1u) / (8u * block_h);
        uint64_t block = 512ull * block_h * block_d;
        uint64_t z_off = (slice / block_d) * gobs_x * blocks_y * block;
        uint64_t max_off = base + z_off + (y1 / (8u * block_h)) * gobs_x * block + (x1 / 64u) * block + ((slice % block_d) * block_h + (y1 % (8u * block_h)) / 8u + 1u) * 512ull;
        if (max_off > storage_size) return -1;
        if (dst_mem) {
            const uint8_t *sz = src + (size_t)z * img;
            for (size_t y = 0; y < hb; y++)
                for (size_t x = 0; x < wb;) {
                    uint32_t bx = x0 + (uint32_t)x; size_t n = 16 - bx % 16; if (n > wb - x) n = wb - x;
                    memcpy(dst_mem + base + nvn_bl_offset(bx, y0 + (uint32_t)y, slice, lb, rows, th, td, gob_ord), sz + y * row + x, n);
                    x += n;
                }
        }
    }
    return 0;
}
int mtl_tex_write_subregion(const tex_t *t, unsigned level, unsigned layer0, const NVNcopyRegion *r, const uint8_t *src, size_t row, size_t img, int bw, int bh, int bpb) {
    if (!wt_subregion_on() || !g_dev || !t || !src || !t->mem || !t->serial || !bpb || dirtycheck()) return 0;
    if (t->pool && nvn_sparse_pool(t->pool)) return 0;
    if ((t->d.flags & (NVN_TEXTURE_FLAGS_LINEAR | NVN_TEXTURE_FLAGS_LINEAR_RENDER_TARGET)) || t->d.samples > 1 || rb_packed_shift(t->d.format) || rgb3_comp_bytes(t->d.format) || fmt_depth(t->d.format)) return 0;
    if (t->d.target != NVN_TEXTURE_TARGET_2D && t->d.target != NVN_TEXTURE_TARGET_2D_ARRAY &&
        t->d.target != NVN_TEXTURE_TARGET_3D && t->d.target != NVN_TEXTURE_TARGET_CUBEMAP &&
        t->d.target != NVN_TEXTURE_TARGET_CUBEMAP_ARRAY) return 0;
    if (r->xoffset % bw != 0 || r->yoffset % bh != 0) return 0;
    uint32_t lw = MAX(t->d.width >> level, 1u), lh = MAX(t->d.height >> level, 1u);
    if ((bw > 1 && (r->width % bw != 0) && (uint32_t)(r->xoffset + r->width) != lw) ||
        (bh > 1 && (r->height % bh != 0) && (uint32_t)(r->yoffset + r->height) != lh)) return 0;
    int nz = r->depth ? r->depth : 1;
    size_t wb = (size_t)((r->width + bw - 1) / bw) * (size_t)bpb;
    size_t hb = (size_t)((r->height + bh - 1) / bh);
    if (!wb || !hb || nz <= 0) return 0;
    size_t align = (bpb & (bpb - 1)) == 0 ? MAX((size_t)bpb, (size_t)16u) : (size_t)bpb;
    size_t dst_row = (bpb & (bpb - 1)) == 0 ? ((wb + 15u) & ~(size_t)15u) : wb;
    size_t dst_img = dst_row * hb;
    size_t total = dst_img * (size_t)nz;
    if (!total || total > WT_PATCH_MAX) return 0;
    @autoreleasepool {
    NvPkg *pk = pkg_shared(t);
    if (!pk || !atomic_load_explicit(&pk->wt_ok, memory_order_acquire)) return 0;
    if (pk->mem != (uintptr_t)t->mem || pk->size != t->L.size) return 0;
    if (gws_owned(pk->mem, pk->mem + pk->size)) return 0;
    if (atomic_load_explicit(&pk->wt_gen, memory_order_acquire) == 0) {
        if (pk->hot_edge) return 0;
        uint64_t st = atomic_load_explicit(&pk->wt_stamp, memory_order_acquire);
        if (!pk->span || (nvn_dirty_now() != st && nvn_dirty_since_span(pk->span, t->mem, t->L.size, st))) return 0;
    }
    if (wt_bl_check_or_write(NULL, pk->size, t, level, layer0, r, src, row, img, bw, bh, bpb)) return 0;
    uint64_t now = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    NvWtAlias *al = wt_alias_get(pk, now);
    if (!al) return 0;
    size_t need = (total + align - 1) / align * align;
    NvWtSlab *slab = nil; size_t off = 0;
    pthread_mutex_lock(&g_wt_mu);
    if (g_wt_cur) {
        NvWtSlab *cur = (__bridge NvWtSlab *)g_wt_cur;
        size_t aoff = (cur->used + align - 1) / align * align;
        if (aoff <= cur->cap && need <= cur->cap - aoff) {
            slab = cur; off = aoff; cur->used = aoff + need; cur->last_ns = now;
            atomic_fetch_add_explicit(&cur->in_flight, 1, memory_order_acq_rel);
        }
    }
    if (!slab) {
        for (int i = 0; i < g_nwt_slabs; i++) {
            NvWtSlab *cand = (__bridge NvWtSlab *)g_wt_slabs[i];
            if (cand->cap >= need && atomic_load_explicit(&cand->in_flight, memory_order_acquire) == 0) {
                slab = cand; off = 0; cand->used = need; cand->last_ns = now;
                g_wt_cur = g_wt_slabs[i];
                atomic_fetch_add_explicit(&cand->in_flight, 1, memory_order_acq_rel);
                break;
            }
        }
    }
    pthread_mutex_unlock(&g_wt_mu);
    if (!slab) {
        size_t cap = MAX((size_t)WT_SLAB_SIZE, need);
        id<MTLBuffer> buf = [g_dev newBufferWithLength:cap options:MTLResourceStorageModeShared];
        if (!buf) return 0;
        res_add(buf);
        slab = [NvWtSlab new];
        slab->buf = buf; slab->cap = cap; slab->used = need; slab->last_ns = now;
        atomic_store_explicit(&slab->in_flight, 1, memory_order_release);
        if (cap == WT_SLAB_SIZE) {
            pthread_mutex_lock(&g_wt_mu);
            if (g_nwt_slabs < WT_SLAB_MAX) {
                void *ret = (void *)CFBridgingRetain(slab);
                g_wt_slabs[g_nwt_slabs++] = ret;
                g_wt_cur = ret;
            }
            pthread_mutex_unlock(&g_wt_mu);
        }
    }
    uint8_t *dst = (uint8_t *)slab->buf.contents + off;
    for (int z = 0; z < nz; z++) {
        const uint8_t *sz = src + (size_t)z * img;
        uint8_t *dz = dst + (size_t)z * dst_img;
        if (row == dst_row && wb == dst_row) memcpy(dz, sz, dst_img);
        else for (size_t y = 0; y < hb; y++) memcpy(dz + y * dst_row, sz + y * row, wb);
    }
    // Synchronously update guest storage through the zero-copy RW alias before publishing the patch,
    // so t->mem stays byte-for-byte coherent without faulting PROT_READ or dirtying nvn_dirty pages.
    wt_bl_check_or_write(al->mem, pk->size, t, level, layer0, r, src, row, img, bw, bh, bpb);
    int is3d = t->d.target == NVN_TEXTURE_TARGET_3D;
    size_t add = is3d ? 1 : (size_t)nz;
    pthread_mutex_lock(&g_wt_mu);
    if (!atomic_load_explicit(&pk->wt_ok, memory_order_acquire)) {
        pthread_mutex_unlock(&g_wt_mu);
        atomic_fetch_sub_explicit(&slab->in_flight, 1, memory_order_release);
        return 0;
    }
    if (!pk->wt_t) { pk->wt_t = malloc(sizeof(tex_t)); if (pk->wt_t) { *pk->wt_t = *t; if (pk->fmt) pk->wt_t->d.format = pk->fmt; } }
    if (g_nwt_patches + add > g_cwt_patches) {
        size_t nc = g_cwt_patches ? g_cwt_patches * 2 : 256;
        while (nc < g_nwt_patches + add) nc *= 2;
        wt_patch_t *grown = realloc(g_wt_patches, nc * sizeof *grown);
        if (!grown) MDIE("WriteTexels patch queue: out of memory");
        g_wt_patches = grown; g_cwt_patches = nc;
    }
    uint64_t gen = atomic_fetch_add_explicit(&pk->wt_gen, 1, memory_order_acq_rel) + 1;
    uint64_t own_gen = tx_on_sub_thread() ? atomic_fetch_add_explicit(&pk->wt_own_gen, 1, memory_order_acq_rel) + 1 : 0;
    if (is3d) {
        g_wt_patches[g_nwt_patches++] = (wt_patch_t){
            .slab = (void *)CFBridgingRetain(slab), .pkg = (void *)CFBridgingRetain(pk),
            .off = off, .row = dst_row, .img = dst_img, .gen = gen, .own_gen = own_gen,
            .x = (uint32_t)r->xoffset, .y = (uint32_t)r->yoffset, .z = (uint32_t)r->zoffset,
            .w = (uint32_t)r->width, .h = (uint32_t)r->height, .d = (uint32_t)nz,
            .level = (uint16_t)level, .slice = 0, .flight = 1,
        };
    } else {
        for (int z = 0; z < nz; z++) {
            g_wt_patches[g_nwt_patches++] = (wt_patch_t){
                .slab = (void *)CFBridgingRetain(slab), .pkg = (void *)CFBridgingRetain(pk),
                .off = off + (size_t)z * dst_img, .row = dst_row, .img = dst_img, .gen = gen, .own_gen = own_gen,
                .x = (uint32_t)r->xoffset, .y = (uint32_t)r->yoffset, .z = 0,
                .w = (uint32_t)r->width, .h = (uint32_t)r->height, .d = 1,
                .level = (uint16_t)level, .slice = (uint16_t)(layer0 + (unsigned)(r->zoffset + z)),
                .flight = (uint8_t)(z == 0),
            };
        }
    }
    atomic_store_explicit(&g_wt_pending, 1, memory_order_release);
    pthread_mutex_unlock(&g_wt_mu);
    atomic_fetch_add_explicit(&g_wt_blits_total, add, memory_order_relaxed);
    atomic_fetch_add_explicit(&g_wt_bytes_total, total, memory_order_relaxed);
    return 1;
    }
}
static void wt_flush_list(wt_patch_t *list, size_t n) {
    if (!n) { free(list); return; }
    typedef struct { const void *tex; uint16_t lv, sl, tx0, ty0, tx1, ty1, z0, z1; } wt_box;
    typedef struct { __unsafe_unretained NvPkg *pk; int reup; } wt_chk;
    wt_box wave[WT_WAVE_MAX]; int nwave = 0;
    const void *leased[32]; int nleased = 0;
    wt_chk checked_s[64]; wt_chk *checked = checked_s; int nchecked = 0, cchecked = 64;
    NvPkg *flushed[32]; int nflushed = 0;
    int did_up = 0;
    for (size_t i = 0; i < n; i++) {
        wt_patch_t *p = &list[i];
        NvPkg *pk = (__bridge NvPkg *)p->pkg;
        NvWtSlab *slab = (__bridge NvWtSlab *)p->slab;
        if (!pk || !slab || !atomic_load_explicit(&pk->wt_ok, memory_order_acquire) || !pk->tex) continue;
        // Check once per package in this batch whether external direct CPU writes or a dropped batch require refreshing pk->tex from guest memory.
        // Because every patch in `list` was already written synchronously into t->mem through pk->wt_alias before being queued, a whole re-upload
        // from t->mem already contains every patch in `list` and any direct CPU stores in exact program order, so queued blits for pk are skipped.
        int already_checked = 0, reup = 0;
        for (int k = 0; k < nchecked; k++) if (checked[k].pk == pk) { already_checked = 1; reup = checked[k].reup; break; }
        if (!already_checked) {
            if (nchecked == cchecked) {
                int nc = cchecked * 2;
                wt_chk *grown = checked == checked_s ? malloc((size_t)nc * sizeof *grown) : realloc(checked, (size_t)nc * sizeof *grown);
                if (!grown) MDIE("WriteTexels flush check table: out of memory");
                if (checked == checked_s) memcpy(grown, checked_s, (size_t)nchecked * sizeof *grown);
                checked = grown; cchecked = nc;
            }
            int dropped = tx_up_lost_take(pk->tex);
            uint64_t now = nvn_dirty_now();
            uintptr_t plo = pk->mem, phi = pk->mem + pk->size;
            if (pk->wt_t && pk->hot_edge) pkg_prot_span(pk, pk->wt_t, &plo, &phi);
            int ext = !pk->span || (now != pk->seen && phi > plo && nvn_dirty_since_span(pk->span, (const void *)plo, phi - plo, pk->stamp))
                      || (pk->wt_t && pk->hot_edge && pkg_hot_edges_changed(pk, pk->wt_t));
            if (ext && !dropped && pk->wt_t && pkg_edges_clean(pk, pk->wt_t)) ext = 0;
            if ((dropped || ext) && pk->wt_t) {
                id<MTLTexture> reuse = nil;
                if (pk->spare) { uint64_t done = atomic_load(&g_done); if (pk->spare_fence <= done && pk->spare.usage == pk->tex.usage && own_object_free(pk->spare)) reuse = pk->spare; }
                uint64_t st, lg = tx_up_lost_gen(); unsigned taken = 0;
                id<MTLTexture> nt = tx_pkg_upload(pk->wt_t, &st, reuse, pk->tex.usage, nil, pk->span, pk->stamp, &taken);
                if (nt) {
                    id<MTLTexture> old = pk->tex; pkg_replace_texture(pk, nt); pk->stored = 0; pk->movie_gen = 0; pk->part = 0; pk->lost_gen = lg;
                    if (old.parentTexture) defer_obj_unref(old);
                    else { if (pk->spare && pk->spare != nt) defer_obj_release(pk->spare); pk->spare = old; pk->spare_fence = g_fence + 1; spare_note(pk); }
                    if (dropped && !ext) own_epoch(); else own_note(pk->wt_t->serial);
                    pk->stamp = st; atomic_store_explicit(&pk->wt_stamp, st, memory_order_release); pk->span = nvn_dirty_span((const void *)pk->mem, pk->size); pk->seen = st; g_pkg_reuploads++; pkg_edges_take(pk, pk->wt_t);
                    tx_wt_post_upload(pk->wt_t, pk->tex);
                    did_up = 1; reup = 1;
                }
            } else if (!ext) {
                pk->seen = now;
            }
            checked[nchecked++] = (wt_chk){pk, reup};
        }
        if (reup) {
            pk->wt_flushed = p->gen;
            if (p->own_gen > pk->wt_own_flushed) pk->wt_own_flushed = p->own_gen;
            pk->used_tu = tx_tu_now();
            continue;
        }
        id<MTLTexture> mt = pk->tex;
        if (!mt || p->level >= mt.mipmapLevelCount) continue;
        NSUInteger max_sl = (mt.textureType == MTLTextureTypeCube || mt.textureType == MTLTextureTypeCubeArray) ? mt.arrayLength * 6 : mt.arrayLength;
        if (p->slice >= max_sl) continue;
        tx_up_begin(); did_up = 1;
        // Retain one lease per unique slab used in this upload batch so the slab is not recycled before GPU completion.
        const void *sp = (__bridge const void *)slab;
        int sl_seen = 0;
        for (int k = 0; k < nleased; k++) if (leased[k] == sp) { sl_seen = 1; break; }
        if (!sl_seen) {
            if (nleased < 32) leased[nleased++] = sp;
            atomic_fetch_add_explicit(&slab->in_flight, 1, memory_order_acq_rel);
            NvWtLease *lease = [NvWtLease new]; lease->slab = slab;
            tx_up_keep_obj(lease, 1);
        }
        // Serialize concurrent Metal 4 blits that touch the same 64x64 pixel tile on the same subresource.
        wt_box bx = {(__bridge const void *)mt, p->level, p->slice,
                     (uint16_t)(p->x >> 6), (uint16_t)(p->y >> 6),
                     (uint16_t)((p->x + p->w - 1) >> 6), (uint16_t)((p->y + p->h - 1) >> 6),
                     (uint16_t)p->z, (uint16_t)(p->z + p->d - 1)};
        int hit = 0;
        for (int k = 0; k < nwave; k++) {
            if (wave[k].tex == bx.tex && wave[k].lv == bx.lv && wave[k].sl == bx.sl &&
                wave[k].tx0 <= bx.tx1 && bx.tx0 <= wave[k].tx1 &&
                wave[k].ty0 <= bx.ty1 && bx.ty0 <= wave[k].ty1 &&
                wave[k].z0 <= bx.z1 && bx.z0 <= wave[k].z1) { hit = 1; break; }
        }
        int bar = (hit || nwave == WT_WAVE_MAX); if (bar) nwave = 0;
        tx_up_blit_at(slab->buf, p->off, p->row, p->img, MTLSizeMake(p->w, p->h, p->d), mt, p->slice, p->level, MTLOriginMake(p->x, p->y, p->z), bar);
        wave[nwave++] = bx;
        pk->wt_flushed = p->gen;
        if (p->own_gen > pk->wt_own_flushed) pk->wt_own_flushed = p->own_gen;
        pk->used_tu = tx_tu_now();
        int fseen = 0;
        for (int k = 0; k < nflushed; k++) if (flushed[k] == pk) { fseen = 1; break; }
        if (!fseen && nflushed < 32) flushed[nflushed++] = pk;
    }
    for (int k = 0; k < nflushed; k++) {
        NvPkg *pk = flushed[k];
        if (pk->wt_t && pk->tex) { tx_wt_post_upload(pk->wt_t, pk->tex); }
    }
    if (did_up) tx_up_flush_if_idle();
    for (size_t i = 0; i < n; i++) wt_patch_release(&list[i]);
    if (checked != checked_s) free(checked);
    free(list);
}
void wt_flush_pending(void) {
    wt_patch_t *list = NULL; size_t n = 0;
    pthread_mutex_lock(&g_wt_mu);
    list = g_wt_patches; n = g_nwt_patches;
    g_wt_patches = NULL; g_nwt_patches = g_cwt_patches = 0;
    g_wt_cur = NULL;   // rotate away from the slab just handed to the GPU
    atomic_store_explicit(&g_wt_pending, 0, memory_order_release);
    pthread_mutex_unlock(&g_wt_mu);
    wt_flush_list(list, n);
}
void wt_flush_one_pkg(NvPkg *target) {
    wt_patch_t *list = NULL; size_t n = 0, cap = 0;
    pthread_mutex_lock(&g_wt_mu);
    size_t w = 0;
    for (size_t i = 0; i < g_nwt_patches; i++) {
        if ((__bridge NvPkg *)g_wt_patches[i].pkg == target) {
            if (n == cap) { cap = cap ? cap * 2 : 32; list = realloc_or_die(list, cap * sizeof *list, "wt_flush_one_pkg"); }
            list[n++] = g_wt_patches[i];
        } else {
            g_wt_patches[w++] = g_wt_patches[i];
        }
    }
    g_nwt_patches = w;
    uint64_t g_now = atomic_load_explicit(&target->wt_gen, memory_order_acquire);
    uint64_t og_now = atomic_load_explicit(&target->wt_own_gen, memory_order_acquire);
    if (n) g_wt_cur = NULL;
    if (!w) atomic_store_explicit(&g_wt_pending, 0, memory_order_release);
    pthread_mutex_unlock(&g_wt_mu);
    if (!n) { target->wt_flushed = g_now; target->wt_own_flushed = og_now; return; }
    wt_flush_list(list, n);
}
// Diagnostic DM_NVN_REUPLOADS=1: a line for each re-upload of a texture taken from its storage (the first 400): its shape and size, how much of it was read from guest memory
// (pkg_written), the time it took on the submit thread, the frame and the submission (a frame's replay is many, and each looks at the pages once), the pages written since its upload and where the first of them lies,
// and the GPU writes stored into its storage since then (gsb_swz)
void reup_note(const NvPkg *pk, const tex_t *t, unsigned taken, uint64_t bytes, uint64_t ns, int used_cpu) {
    static int on = -1, nl; if (on < 0) on = getenv("DM_NVN_REUPLOADS") != NULL;
    if (!on || nl >= 400) return;
    nl++;
    uintptr_t first = 0; size_t pg = (size_t)getpagesize(), n = pk->sparse ? 0 : nvn_dirty_since_except(pk->span, t->mem, t->L.size, pk->stamp, NULL, 0, &first);
    unsigned layer = 0, lv = 0;
    if (n && n != SIZE_MAX && t->L.layer_size) { uint64_t o = first - (uintptr_t)t->mem; layer = (unsigned)(o / t->L.layer_size); o %= t->L.layer_size;
        while (lv + 1 < t->d.levels && nvn_tex_level_offset(&t->d, lv + 1) <= o) lv++; }
    char w[192];
    if (pk->sparse) {
        uint32_t info[5] = {0};
        if (nvn_sparse_dirty_info(t->pool, (uint64_t)(uintptr_t)t->mem, t->L.size, pk->vgen, pk->stamp, info))
            snprintf(w, sizeof w, "a sparse pool's (mapped %u/%llu 4KB: remapped %u, shadow %u, phys-dirty %u, untracked %u; %s)",
                     info[0], (unsigned long long)((t->L.size + 0xFFFull) >> 12), info[1], info[2], info[3], info[4], used_cpu ? "CPU" : "GPU");
        else snprintf(w, sizeof w, "a sparse pool's (vpool missing; %s)", used_cpu ? "CPU" : "GPU");
    } else if (n == SIZE_MAX) snprintf(w, sizeof w, "untracked");
    else snprintf(w, sizeof w, "%zu of %zu, the first in layer %u level %u", n, (size_t)((t->L.size + pg - 1) / pg), layer, lv);
    char u[64]; if (taken) snprintf(u, sizeof u, "%.1f MB read, %u images copied from the texture it replaces", bytes / 1048576.0, taken); else snprintf(u, sizeof u, "read whole");
    MLOG("re-upload ser=%llu %ux%ux%u format %#x target %d levels %u: %.1f MB, %s, %.2f ms, frame %llu submission %llu; pages written since its upload: %s; GPU writes stored into its storage since then: %u",
         (unsigned long long)t->serial, t->d.width, t->d.height, t->d.depth, t->d.format, t->d.target, t->d.levels, t->L.size / 1048576.0, u, ns / 1e6, (unsigned long long)atomic_load(&g_cur_frame),
         (unsigned long long)tx_sub_serial(), w, pk->stored);
}
// A sparse texture is bound from its first level whose pages, and those of every smaller level, are all mapped: a view of levels [r, n) samples as with a minimum LOD of r.
// The translator drops TEX's LOD clamp and residency predicate, so Monster Hunter Rise's streamed textures were sampled at levels it had not mapped yet; those read 0, which ASTC
// decodes as its error colour (magenta clothes on the title screen). Single-layer 2D textures only; the view follows each upload, as the mappings change only with one
void sparse_view(NvPkg *pk, const tex_t *t) {
    unsigned n = (unsigned)pk->tex.mipmapLevelCount, r = n;
    if (t->d.target == NVN_TEXTURE_TARGET_2D && n > 1)
        while (r > 0) { uint64_t lo = nvn_tex_level_offset(&t->d, r - 1), hi = r < n ? nvn_tex_level_offset(&t->d, r) : t->L.size;
            if (!nvn_sparse_mapped(t->pool, (uint64_t)(uintptr_t)t->mem + lo, hi - lo)) break;
            r--; }
    else r = 0;
    if (r == n) r = n - 1;   // nothing mapped: the smallest level (reads 0)
    if (pk->view) defer_obj_unref(pk->view);   // a view shares its texture's allocation: drop only the reference, the residency set keeps the texture
    tx_vc_set_free(pk->sample_views); pk->sample_views = NULL;
    pk->view = r ? [pk->tex newTextureViewWithPixelFormat:pk->tex.pixelFormat textureType:pk->tex.textureType levels:NSMakeRange(r, n - r) slices:NSMakeRange(0, 1)] : nil;
    if (r != (unsigned)pk->vbase) { static int nl; if (nl++ < 6) MLOG("sparse texture ser=%llu %ux%u: sampled from level %u of %u (finer levels not mapped)", (unsigned long long)t->serial, t->d.width, t->d.height, r, n); }
    pk->vbase = (int)r;
}

// One level of a 2D colour image, single-sample or 4-sample, in a GPU-only pool, laid out by NVN
int pair_shape(const tex_t *t) {
    if (!t->pool || !t->pool->mem || !(t->pool->flags & NVN_MEMORY_POOL_FLAGS_CPU_NO_ACCESS) || nvn_sparse_pool(t->pool) || t->has_layout) return 0;
    if ((t->d.flags & IMAGE_NOT_SHARED) || t->d.depth != 1 || t->d.levels != 1 || t->d.stride || fmt_depth(t->d.format) || fmt_compressed(t->d.format)) return 0;
    return (t->d.target == NVN_TEXTURE_TARGET_2D && t->d.samples <= 1) || (t->d.target == NVN_TEXTURE_TARGET_2D_MULTISAMPLE && t->d.samples == 4);
}
// b is the other half of a's storage: the same format and NVN storage size, one of them 4-sample and half the other's width and height
int pair_of(const nvn_texdesc *a, const nvn_texdesc *b) {
    if (a->format != b->format || (a->samples > 1) == (b->samples > 1) || (b->flags & IMAGE_NOT_SHARED) || b->depth != 1 || b->levels != 1 || b->stride) return 0;
    const nvn_texdesc *m = a->samples > 1 ? a : b, *s = a->samples > 1 ? b : a;
    if (m->target != NVN_TEXTURE_TARGET_2D_MULTISAMPLE || m->samples != 4 || s->target != NVN_TEXTURE_TARGET_2D || s->width != 2 * m->width || s->height != 2 * m->height) return 0;
    nvn_texlayout la, lb; nvn_tex_layout(a, &la); nvn_tex_layout(b, &lb);
    return la.size && la.size == lb.size;
}
// Whether this GPU lays the pair out as NVN does, checked once for each kind (format, size, both compressions) before the first such pair is made, since only Apple GPUs that
// were tried are known to (t_storage_pair): a scratch heap holds the two at offset 0, a pattern is copied into the single-sample one, and a kernel (dm/gfx/msl/pair.metal)
// compares every sample of the 4-sample one with its texel. About a millisecond, waited for on the classic queue; it touches none of the game's textures. *bad: the samples that
// differ (UINT32_MAX: not checked)

MTLTextureUsage tbuf_usage(MTLPixelFormat pf) {
    MTLTextureUsage u = MTLTextureUsageShaderRead | MTLTextureUsagePixelFormatView;
    if (pf != MTLPixelFormatBGRA8Unorm) u |= MTLTextureUsageShaderWrite | (pf_atomic(pf) ? MTLTextureUsageShaderAtomic : 0);
    return u;
}

void mtl_pkg_stats(uint64_t *uploads, uint64_t *reuploads) { *uploads = g_pkg_uploads; *reuploads = g_pkg_reuploads; }
void mtl_spare_stats(uint64_t *held, uint64_t *trimmed, uint64_t *trimmed_mb) { *held = atomic_load(&g_spare_held) + atomic_load_explicit(&g_pkg_pool_n, memory_order_relaxed); *trimmed = atomic_load(&g_spare_trimmed); *trimmed_mb = atomic_load(&g_spare_trimmed_bytes) >> 20; }
uint64_t mtl_pkg_edge_skips(void) { return g_pkg_edge_skips; }
void mtl_pkg_edge_stats(uint64_t *allocs, uint64_t *bytes, uint64_t *peak_bytes, uint64_t *fails, uint64_t *fail_bytes) {
    if (allocs) *allocs = atomic_load_explicit(&g_pkg_edge_allocs, memory_order_relaxed);
    if (bytes) *bytes = atomic_load_explicit(&g_pkg_edge_bytes, memory_order_relaxed);
    if (peak_bytes) *peak_bytes = atomic_load_explicit(&g_pkg_edge_peak_bytes, memory_order_relaxed);
    if (fails) *fails = atomic_load_explicit(&g_pkg_edge_fails, memory_order_relaxed);
    if (fail_bytes) *fail_bytes = atomic_load_explicit(&g_pkg_edge_fail_bytes, memory_order_relaxed);
}
int mtl_pkg_miss(uint64_t *missed) { if (missed) *missed = g_pkg_miss; return dirtycheck(); }
