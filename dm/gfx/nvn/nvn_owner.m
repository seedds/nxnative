// The NVN resource owner: nvn_owner.h says what it holds, what a lookup returns and the lock order. Moved from nvn_mtl.m (the serial tables, the sharing table, the change
// generation, retirement's eligibility).
#import <Metal/Metal.h>
#import <objc/runtime.h>
#include "nvn_owner.h"
#include "nvn_tex.h"
#include "../../host/dm.h"
#include <mach/mach.h>
#include <os/lock.h>
#include <sched.h>

#define OLOG(...) dm_log("[dm] [nvn-mtl] " __VA_ARGS__)
#define ODIE(...) do { OLOG("FATAL " __VA_ARGS__); abort(); } while (0)

os_unfair_lock g_smu = OS_UNFAIR_LOCK_INIT;

static inline uint64_t own_cur_sub(void) { return atomic_load_explicit(&g_fence, memory_order_relaxed) + 1; }
static inline uint64_t own_cur_frame(void) { return atomic_load_explicit(&g_cur_frame, memory_order_relaxed); }

static _Atomic(own_drop_fn_t) g_own_drop_fn;
static _Atomic(defer_fence_fn_t) g_defer_fence_fn;
static _Atomic(defer_post_drain_fn_t) g_defer_post_drain_fn;

void own_set_drop_hook(own_drop_fn_t fn) { atomic_store_explicit(&g_own_drop_fn, fn, memory_order_release); }
void defer_set_fence_fn(defer_fence_fn_t fn) { atomic_store_explicit(&g_defer_fence_fn, fn, memory_order_release); }
void defer_set_post_drain_fn(defer_post_drain_fn_t fn) { atomic_store_explicit(&g_defer_post_drain_fn, fn, memory_order_release); }

@implementation NvDeferredRelease @end
NSMutableArray<NvDeferredRelease *> *g_deferred;
pthread_mutex_t g_deferred_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_deferred_cv = PTHREAD_COND_INITIALIZER;
static unsigned g_deferred_draining;
static _Thread_local int t_defer_in;
static _Thread_local uint64_t t_defer_fence;

uint64_t defer_fence_now(void) {
    if (t_defer_in) return t_defer_fence;
    defer_fence_fn_t fn = atomic_load_explicit(&g_defer_fence_fn, memory_order_acquire);
    if (fn) return fn();
    return atomic_load_explicit(&g_fence, memory_order_acquire) + 1;
}

void defer_obj_at(id obj, int keep_resident, uint64_t fence) {
    if (!obj) return;
    NvDeferredRelease *d = [NvDeferredRelease new]; d->object = obj; d->fence = fence; d->keep_resident = keep_resident;
    pthread_mutex_lock(&g_deferred_mu);
    if (!g_deferred) g_deferred = [NSMutableArray array];
    [g_deferred addObject:d];
    pthread_mutex_unlock(&g_deferred_mu);
    if (fence <= atomic_load(&g_done)) defer_kick();
}

void defer_objs_at(void *const *objs, size_t n, int keep_resident, uint64_t fence) {
    if (!n) return;
    pthread_mutex_lock(&g_deferred_mu);
    if (!g_deferred) g_deferred = [NSMutableArray array];
    for (size_t i = 0; i < n; i++) {
        if (!objs[i]) continue;
        NvDeferredRelease *d = [NvDeferredRelease new];
        d->object = (__bridge id)objs[i];
        d->fence = fence;
        d->keep_resident = keep_resident;
        [g_deferred addObject:d];
    }
    pthread_mutex_unlock(&g_deferred_mu);
    if (fence <= atomic_load(&g_done)) defer_kick();
}

void defer_obj_release(id obj) { defer_obj_at(obj, 0, defer_fence_now()); }
void defer_obj_unref(id obj) { defer_obj_at(obj, 1, defer_fence_now()); }

static void own_drop_dispatch(id o, int keep_resident) {
    if (!o) return;
    if (!keep_resident && [o respondsToSelector:@selector(nvnOwnMarkRetired)])
        [(id<NvOwnComposite>)o nvnOwnMarkRetired];
    own_drop_fn_t hook = atomic_load_explicit(&g_own_drop_fn, memory_order_acquire);
    if (hook) { hook(o, keep_resident); return; }
    defer_obj_at(o, keep_resident, defer_fence_now());
}

static void defer_drain_end(void) {
    pthread_mutex_lock(&g_deferred_mu);
    if (!--g_deferred_draining) pthread_cond_broadcast(&g_deferred_cv);
    pthread_mutex_unlock(&g_deferred_mu);
}

int defer_drain(void) { int back = 0, draining = 0; @autoreleasepool {
    NSMutableArray<NvDeferredRelease *> *ready = [NSMutableArray array];
    pthread_mutex_lock(&g_deferred_mu);
    uint64_t done = atomic_load(&g_done); NSMutableArray<NvDeferredRelease *> *keep = nil;
    for (NvDeferredRelease *d in g_deferred) if (d->fence <= done) { [ready addObject:d]; }
    if (ready.count) {
        keep = [NSMutableArray arrayWithCapacity:g_deferred.count - ready.count];
        for (NvDeferredRelease *d in g_deferred) if (d->fence > done) [keep addObject:d];
        g_deferred = keep; g_deferred_draining++; draining = 1;
    }
    pthread_mutex_unlock(&g_deferred_mu);
    NSMutableArray<NvDeferredRelease *> *res_ready = nil, *rest = [NSMutableArray arrayWithCapacity:ready.count];
    for (NvDeferredRelease *d in ready) {
        if (!d->keep_resident && [d->object conformsToProtocol:@protocol(MTLResource)]) { if (!res_ready) res_ready = [NSMutableArray array]; [res_ready addObject:d]; }
        else [rest addObject:d];
    }
    if (res_ready && os_unfair_lock_trylock(&g_smu)) {
        for (NvDeferredRelease *d in res_ready) if (!own_retire_locked(d->object)) d->keep_resident = 1;
        os_unfair_lock_unlock(&g_smu);
    } else if (res_ready) {
        ready = rest; back = (int)res_ready.count;
        pthread_mutex_lock(&g_deferred_mu); [g_deferred addObjectsFromArray:res_ready]; pthread_mutex_unlock(&g_deferred_mu);
    }
    for (NvDeferredRelease *d in ready) {
        id obj = d->object;
        if (g_res_check_on) {
            os_unfair_lock_lock(&g_res_mu); NSArray *u = [g_res_last_use objectForKey:obj]; os_unfair_lock_unlock(&g_res_mu);
            CFIndex refs = CFGetRetainCount((__bridge CFTypeRef)obj);
            if (u && [u[0] unsignedLongLongValue] > d->fence && (!d->keep_resident || refs <= 3) && g_res_late++ < 40) {
                int is_tex = [obj conformsToProtocol:@protocol(MTLTexture)]; id<MTLTexture> t = is_tex ? obj : nil;
                OLOG("[RED] released too early #%llu: %s %p (%lux%lu format %lu) retired behind fence %llu, bound by shader %s in submission %llu; %s, references %ld",
                     (unsigned long long)g_res_late, is_tex ? "texture" : "object", (__bridge void *)obj,
                     (unsigned long)t.width, (unsigned long)t.height, (unsigned long)t.pixelFormat,
                     (unsigned long long)d->fence, [u[1] UTF8String], [u[0] unsignedLongLongValue],
                     d->keep_resident ? "reference dropped" : "out of the residency set", (long)refs);
            }
        }
        if (!d->keep_resident && [obj conformsToProtocol:@protocol(MTLResource)]) {
            os_unfair_lock_lock(&g_res_mu);
            int registered = res_has_locked(obj);
            os_unfair_lock_unlock(&g_res_mu);
            if (registered) res_remove((id<MTLResource>)obj);
        }
        int prev_in = t_defer_in; uint64_t prev_f = t_defer_fence;
        t_defer_in = 1; t_defer_fence = d->fence;
        d->object = nil;
        obj = nil;
        t_defer_in = prev_in; t_defer_fence = prev_f;
    }
} if (draining) defer_drain_end();
defer_post_drain_fn_t post = atomic_load_explicit(&g_defer_post_drain_fn, memory_order_acquire);
if (post) post();
return back; }

void defer_drain_wait(void) {
    for (;;) {
        int back = defer_drain();
        pthread_mutex_lock(&g_deferred_mu);
        while (g_deferred_draining) pthread_cond_wait(&g_deferred_cv, &g_deferred_mu);
        uint64_t done = atomic_load(&g_done); int more = 0;
        for (NvDeferredRelease *d in g_deferred) if (d->fence <= done) { more = 1; break; }
        pthread_mutex_unlock(&g_deferred_mu);
        if (!more) return;
        if (back) sched_yield();
    }
}

static char g_tb2_src_key;
@interface NvRowsAlias : NSObject { @public id<MTLBuffer> src; } @end
@implementation NvRowsAlias
- (void)dealloc { atomic_fetch_sub(&g_rows_alias_n, 1); }
@end

void rows_alias_attach(id<MTLBuffer> ab, id<MTLBuffer> src) {
    if (!ab) return;
    NvRowsAlias *tok = [NvRowsAlias new]; tok->src = src;
    atomic_fetch_add(&g_rows_alias_n, 1);
    objc_setAssociatedObject(ab, &g_tb2_src_key, tok, OBJC_ASSOCIATION_RETAIN);
}

id<MTLBuffer> rows_alias_src(id o) {
    if (!o) return nil;
    NvRowsAlias *a = objc_getAssociatedObject(o, &g_tb2_src_key);
    return a ? a->src : nil;
}

id<MTLBuffer> tex_root_buf(id o) {
    if (!o || ![o conformsToProtocol:@protocol(MTLTexture)]) return nil;
    id<MTLTexture> t = (id<MTLTexture>)o;
    while (t.parentTexture) t = t.parentTexture;
    return t.buffer;
}

void defer_drain_buffers(CFSetRef bufs) { @autoreleasepool {
    if (!bufs || !CFSetGetCount(bufs)) return;
    NSMutableArray<NvDeferredRelease *> *ready = [NSMutableArray array];
    pthread_mutex_lock(&g_deferred_mu);
    // Dropping the views can kick a worker even after the GPU wait. Let it
    // retire or requeue its batch before looking for the old chunks here.
    while (g_deferred_draining) pthread_cond_wait(&g_deferred_cv, &g_deferred_mu);
    if (g_deferred.count) {
        NSMutableArray<NvDeferredRelease *> *keep = [NSMutableArray arrayWithCapacity:g_deferred.count];
        for (NvDeferredRelease *d in g_deferred) {
            id obj = d->object;
            id<MTLBuffer> rb = tex_root_buf(obj);
            id<MTLBuffer> asrc = rows_alias_src(rb ? (id)rb : obj);
            if ((obj && CFSetContainsValue(bufs, (__bridge const void *)obj)) || (rb && CFSetContainsValue(bufs, (__bridge const void *)rb)) || (asrc && CFSetContainsValue(bufs, (__bridge const void *)asrc))) [ready addObject:d];
            else [keep addObject:d];
        }
        if (ready.count) { g_deferred = keep; g_deferred_draining++; }
    }
    pthread_mutex_unlock(&g_deferred_mu);
    if (!ready.count) return;
    os_unfair_lock_lock(&g_smu);
    for (NvDeferredRelease *d in ready) {
        id obj = d->object;
        if (obj && [obj conformsToProtocol:@protocol(MTLResource)] && !own_retire_locked(obj)) d->keep_resident = 1;
        else if (obj && [obj conformsToProtocol:@protocol(MTLTexture)]) d->keep_resident = 0;
    }
    os_unfair_lock_unlock(&g_smu);
    for (NvDeferredRelease *d in ready) {
        id obj = d->object;
        if (!d->keep_resident && [obj conformsToProtocol:@protocol(MTLResource)]) res_remove((id<MTLResource>)obj);
        int prev_in = t_defer_in; uint64_t prev_f = t_defer_fence;
        t_defer_in = 1; t_defer_fence = atomic_load(&g_done);
        d->object = nil;
        obj = nil;
        t_defer_in = prev_in; t_defer_fence = prev_f;
    }
} defer_drain_end(); }

void defer_kick(void) {
    static _Atomic int queued;
    if (atomic_exchange(&queued, 1)) return;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{ @autoreleasepool {
        atomic_store(&queued, 0);
        int back = defer_drain(); res_commit();
        if (back) dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 10 * NSEC_PER_MSEC), dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{ defer_kick(); });
    } });
}

void defer_idle_commit(void) {
    atomic_thread_fence(memory_order_seq_cst);
    if (atomic_load(&g_sub_open)) return;
    if (res_pending()) defer_kick();
}

// The change generation of what serials resolve to: +1 when an entry is added, replaced or removed, a shared texture goes or is renamed, or the replay layer changes what a serial's
// object stands for (a packaged texture's upload replaced, own_note / own_epoch). Downstream caches (texture views, programs, pool tables) record it at fetch time and use what they
// fetched while it is unchanged. Which serial each change was about is recorded by generation in g_ser_log[SER_LOG] (own_note_at) for both the texture ID cache (ser_sync) and the
// pool tables (pool_walk, img_pool_gpu): a change with no note (own_epoch: an upgrade, a pool's shared textures dropped, an upload lost) or one the ring has overwritten leaves its
// generation absent, sending every texture ID down the slow path or rebuilding the pool table whole. Under g_snote_lk (taken under g_smu or alone, never the other way)
_Atomic uint64_t g_ser_gen = 1;
_Atomic uint64_t g_ser_live_gen = 1;
_Atomic uint64_t g_prog_ser_gen = 1;
static os_unfair_lock g_snote_lk = OS_UNFAIR_LOCK_INIT;
typedef struct { uint64_t gen, serial; uint8_t flags; } ser_lnote;
static ser_lnote g_ser_log[SER_LOG];
static _Thread_local uint64_t t_own_notes;
uint64_t own_self_notes(void) { return t_own_notes; }
static void own_note_impl(uint64_t serial, uint8_t flags, int live) {
    os_unfair_lock_lock(&g_snote_lk);
    t_own_notes++;
    uint64_t g = atomic_fetch_add(&g_ser_gen, 1) + 1; g_ser_log[g % SER_LOG] = (ser_lnote){g, serial, flags};
    if (live) atomic_fetch_add(&g_ser_live_gen, 1);
    os_unfair_lock_unlock(&g_snote_lk);
}
static void own_note_flags(uint64_t serial, uint8_t flags) { own_note_impl(serial, flags, 1); }
void own_note(uint64_t serial) { own_note_impl(serial, 0, 1); }
void own_note_retire(uint64_t serial) { own_note_impl(serial, 0, 0); }
void own_epoch(void) { t_own_notes++; atomic_fetch_add(&g_ser_gen, 1); atomic_fetch_add(&g_ser_live_gen, 1); }
int own_note_info_at(uint64_t gen, uint64_t *serial, uint8_t *flags) {
    os_unfair_lock_lock(&g_snote_lk); const ser_lnote *sn = &g_ser_log[gen % SER_LOG]; int known = sn->gen == gen;
    if (known) { *serial = sn->serial; if (flags) *flags = sn->flags; }
    os_unfair_lock_unlock(&g_snote_lk);
    return known;
}
int own_note_at(uint64_t gen, uint64_t *serial) { return own_note_info_at(gen, serial, NULL); }
static nvn_hmap g_by_serial = {.klen = 8};     // Serial → MTLTexture / NvPkg / NvProg
// Unified per-object ownership record (key: object address, under g_smu). Replaces six separate pointer-keyed side-tables
// (g_by_serial_held, g_ghost_held, g_tex_pin_objects, g_alias_set, g_treg_held, g_retire_wait) plus g_ghost_names:
//   live / ghost / alias_held   counts of live serials+pins, ghost serials, and g_alias entries holding this object (directly, as a view parentTexture, or as a root backing buffer)
//   alias_direct / pins         direct g_alias and g_tex_pins refcounts on this object (alias_direct is refcounted so multi-key aliases stay shared until their last key leaves)
//   direct                      direct entries storing this object across g_by_serial, g_ghost, g_tex_pins, and g_alias
//   treg                        active g_treg buffer-texture root references (view_tbuf_root; updated via own_treg_hold under g_smu, matching the g_rmu → g_smu lock order)
//   retire_obj                  retained object waiting for its last owner hold (live + ghost + alias_held) to drop before residency retirement (NULL while alias_direct > 0)
//   ghost_serials               CFMutableSetRef of ghost serials naming this object or a view of it (O(1) eviction in drop_entries_naming_locked and ghost_recent_locked;
//                               values are non-zero serials cast to pointers)
// An entry holds its object (CFBridgingRetain), so a tracked address cannot be reused while any owner count is non-zero.
typedef struct own_res {
    uint32_t live;
    uint32_t ghost;
    uint32_t alias_held;
    uint32_t alias_direct;
    uint32_t pins;
    uint32_t direct;
    uint32_t treg;
    uint32_t treg_noser;
    uint32_t treg_ser1_n;
    uint64_t treg_ser1;
    void *retire_obj;
    CFMutableSetRef ghost_serials;
    CFMutableBagRef treg_serials;
} own_res_t;
enum { OWN_HOLD_LIVE = 0, OWN_HOLD_GHOST = 1, OWN_HOLD_ALIAS = 2 };
static nvn_hmap g_res_tbl = {.klen = sizeof(uintptr_t)};   // object address → own_res_t *
static uint32_t g_retire_wait_n;                           // entries in g_res_tbl with non-NULL retire_obj
static uint32_t g_ghost_names_n;                           // entries in g_res_tbl with non-NULL ghost_serials
static inline own_res_t *own_res_get(const void *o) {
    if (!o || !g_res_tbl.n) return NULL;
    uintptr_t k = (uintptr_t)o;
    return nvn_hm_get(&g_res_tbl, &k);
}
static own_res_t *own_res_get_or_new(const void *o) {
    uintptr_t k = (uintptr_t)o;
    own_res_t *r = nvn_hm_get(&g_res_tbl, &k);
    if (!r) {
        r = calloc(1, sizeof *r);
        if (!r) ODIE("resource ownership record allocation failed");
        nvn_hm_put(&g_res_tbl, &k, r);
    }
    return r;
}
static inline int own_res_held(const own_res_t *r) { return r && (r->live || r->ghost || r->alias_held); }
static inline void own_res_maybe_free(const void *o, own_res_t *r) {
    if (!r || r->live || r->ghost || r->alias_held || r->alias_direct || r->pins || r->direct || r->treg || r->treg_noser || r->treg_ser1_n || r->retire_obj || r->ghost_serials || r->treg_serials) return;
    uintptr_t k = (uintptr_t)o;
    nvn_hm_del(&g_res_tbl, &k);
    free(r);
}
static inline void own_res_clear_retire(own_res_t *r) {
    if (!r || !r->retire_obj) return;
    void *v = r->retire_obj; r->retire_obj = NULL; g_retire_wait_n--;
    CFRelease(v);
}
// Texture serials owned by a live NVN texture object (TextureInitialize until Finalize or re-initialization, hle_nvn.c). Command records and texture pool registrations snapshot the
// texture object (tex_snap in hle_nvn.c, mtl_reg_tex), so replay can resolve a texture the game has already finalized: Breath of the Wild records each frame's transient render targets
// (the HUD captures, the 640x360 half-resolution buffers) and finalizes their objects before it submits. Those serials went back into g_by_serial and stayed there for good, as no second
// Finalize comes: about 10 a frame, 200,000 after an hour in the first shrine. A dead serial resolves through g_ghost instead, so a record replayed again soon still finds its texture.
// So does a registered ID whose texture the game finalized (a retired registration): its view goes at the end of each submission (treg_finish_submission in nvn_mtl.m) and the next
// one resolves it again. The table was a ring of NGHOST (512) whose oldest entry went when a new one came, whatever its use: while Ocarina of Time streams an area in, or rides into
// Hyrule Field, its pools name thousands of finalized textures at once, so each resolution evicted one the next would need, whose note sent its ID to be resolved again, and the ring
// never settled (3.7 million puts in 300 frames at an area transition, frames of 100-490 ms on the submit thread; up to 43 million in a window and 10-25 fps for minutes in
// GitHub issue #2213). The table is now kept by use: each entry's last lookup or put (frame and submission) in a list from least to most recently used, and past NGHOST entries
// the least recently used goes only once it is idle (GHOST_IDLE frames or GHOST_IDLE_SUBS submissions without a use: ghost_trim), so a working set larger than NGHOST stays while
// it is used and the table is back at NGHOST once it idles. Frames, not submissions alone: that game makes about 25 submissions a frame, and a window of 16 submissions left
// 99.6 % of the evictions coming back within a frame (PR #2389)
static nvn_hmap g_tex_live = {.klen = 8};   // serial → the texture object it was initialized in (mtl_tex_release), under g_smu
// The live texture serials of each memory pool, from TextureInitialize to the Finalize that ends the texture (own_tex_live_put_locked, own_tex_end_locked): a pool's Finalize ends
// the entries of exactly the textures made on its storage (own_pool_finalize_locked). The pool is recorded at initialization, so nothing here reads the game's texture object later
// (the game may have freed it). Under g_smu
static nvn_hmap g_tex_pool = {.klen = 8};                   // serial → its pool
static nvn_hmap g_pool_tex = {.klen = sizeof(uintptr_t)};   // pool → CFMutableSetRef of its live serials (as pointer-sized values; a serial is never 0)
static void pool_tex_del(uint64_t serial) {
    void *p = nvn_hm_del(&g_tex_pool, &serial); if (!p) return;
    uintptr_t pk = (uintptr_t)p; CFMutableSetRef set = nvn_hm_get(&g_pool_tex, &pk); if (!set) return;
    CFSetRemoveValue(set, (const void *)(uintptr_t)serial);
    // Keep the empty set cached in g_pool_tex until own_pool_finalize_locked releases it, avoiding per-texture
    // CFSetCreateMutable / CFRelease churn when engines create and finalize transient buffer textures on a pool.
}
static nvn_hmap g_ghost = {.klen = 8}; static uint64_t g_ghost_puts; static _Atomic uint32_t g_ghost_n;
typedef struct ghost_use { struct ghost_use *prev, *next; uint64_t serial, frame, sub; uint8_t touched; } ghost_use;   // a ghost entry's last use (touched: re-resolved after put)
static nvn_hmap g_ghost_use = {.klen = 8};    // serial → its ghost_use: the same serials as g_ghost
static ghost_use *g_ghost_lru, *g_ghost_mru;  // the list, least recently used first
// Deferred command descriptors and persistent bindings retain a texture serial independently of the guest descriptor and the bounded recently-finalized cache
typedef struct { unsigned refs; void *object; } tex_pin;
static nvn_hmap g_tex_pins = {.klen = 8};

// Active g_treg buffer-texture roots (treg_t.view_tbuf_root): retired buffer textures stay in g_alias without g_ghost entries, so alias_take_over uses this refcount to spare
// still-registered buffer textures while reclaiming dead transient ones whose descriptor slots were overwritten, and own_upgrade / own_drop_object use treg_serials to emit
// targeted serial notes instead of own_epoch(). Updated under g_smu (safe under g_rmu per g_rmu → g_smu).
void own_treg_hold_serial(const void *o, int d, uint64_t serial) {
    if (!o || !d) return;
    os_unfair_lock_lock(&g_smu);
    if (d > 0) {
        own_res_t *r = own_res_get_or_new(o);
        r->treg++;
        if (serial) {
            if (!r->treg_serials) {
                if (!r->treg_ser1_n) {
                    r->treg_ser1 = serial;
                    r->treg_ser1_n = 1;
                } else if (r->treg_ser1 == serial) {
                    r->treg_ser1_n++;
                } else {
                    r->treg_serials = CFBagCreateMutable(NULL, 0, NULL);
                    if (!r->treg_serials) ODIE("the buffer-texture descriptor serial bag");
                    for (uint32_t i = 0; i < r->treg_ser1_n; i++)
                        CFBagAddValue(r->treg_serials, (const void *)(uintptr_t)r->treg_ser1);
                    r->treg_ser1 = 0;
                    r->treg_ser1_n = 0;
                    CFBagAddValue(r->treg_serials, (const void *)(uintptr_t)serial);
                }
            } else {
                CFBagAddValue(r->treg_serials, (const void *)(uintptr_t)serial);
            }
        } else {
            r->treg_noser++;
        }
    } else {
        own_res_t *r = own_res_get(o);
        if (r && r->treg) {
            r->treg--;
            if (serial) {
                if (r->treg_serials) {
                    CFBagRemoveValue(r->treg_serials, (const void *)(uintptr_t)serial);
                    if (!CFBagGetCount(r->treg_serials)) {
                        CFRelease(r->treg_serials);
                        r->treg_serials = NULL;
                    }
                } else if (r->treg_ser1_n && r->treg_ser1 == serial) {
                    if (!--r->treg_ser1_n) r->treg_ser1 = 0;
                }
            } else if (r->treg_noser) {
                r->treg_noser--;
            }
            own_res_maybe_free(o, r);
        }
    }
    os_unfair_lock_unlock(&g_smu);
}
void own_treg_hold(const void *o, int d) { own_treg_hold_serial(o, d, 0); }
static int treg_table_holds(const void *o) { const own_res_t *r = own_res_get(o); return r && r->treg > 0; }

int serial_table_holds(const void *o) { const own_res_t *r = own_res_get(o); return r && r->live > 0; }
int entry_holds(const void *o) { const own_res_t *r = own_res_get(o); return r && (r->live || r->ghost); }
int tex_object_pinned(id o) { const own_res_t *r = own_res_get((__bridge const void *)o); return r && r->pins > 0; }
int own_object_free(id o) { os_unfair_lock_lock(&g_smu); int r = !entry_holds((__bridge void *)o); os_unfair_lock_unlock(&g_smu); return r; }
// By address alone (no message to the object: gone_note may ask after the last reference went)
int own_holds_locked(const void *o) { return own_res_held(own_res_get(o)); }
// The objects that left their last holder, for the replay layer's view cache (own_gone_take_locked): noted where total owner holds reach zero. Past GONE_MAX the list stops and
// says so, and the taker checks everything it keeps. Under g_smu
enum { GONE_MAX = 65536 };
static const void **g_gone; static unsigned g_gone_n, g_gone_cap; static int g_gone_over;
static void gone_note(const void *o) {
    if (!o || g_gone_over || own_holds_locked(o)) return;
    if (g_gone_n == GONE_MAX) { g_gone_over = 1; return; }
    if (g_gone_n == g_gone_cap) {
        unsigned cap = g_gone_cap ? 2 * g_gone_cap : 256; const void **p = realloc(g_gone, cap * sizeof *p);
        if (!p) ODIE("the owner's released-object list");
        g_gone = p; g_gone_cap = cap;
    }
    g_gone[g_gone_n++] = o;
}
int own_gone_take_locked(const void *const **list, unsigned *n) {
    int over = g_gone_over; *list = g_gone; *n = g_gone_n; g_gone_n = 0; g_gone_over = 0;
    return over;
}

// Retirement eligibility and unified owner drop.
// - Owner table drops call own_drop_locked(o) after decrementing their hold (with defer_self_retire = 1):
//   while any live, ghost, pin, sharing, or view hold remains, own_hook_drop(o, 1) (defer_obj_unref) keeps o resident; only the ref → 0 transition calls own_hook_drop(o, 0)
//   (defer_obj_release) once (consuming any pending retire_obj so o is never dropped twice). If a direct owner drops o while only child views still hold it (direct == 0), o is
//   recorded in retire_obj so dropping the last view retires o automatically.
// - External retirements (defer_drain on NvPkg / sparse run buffers / parent textures) ask own_retire_locked(o): returns 1 if no owner hold remains, else keeps o resident (parking
//   retire_obj unless g_alias directly owns o's retirement) and returns 0. Under g_smu.
static void retire_resume(const void *o, own_res_t *r) {
    if (!r || !r->retire_obj || own_res_held(r)) return;
    void *v = r->retire_obj; r->retire_obj = NULL; g_retire_wait_n--;
    id obj = CFBridgingRelease(v);
    own_drop_dispatch(obj, 0);
}
int own_retire_locked(id o) {
    const void *p = (__bridge const void *)o;
    own_res_t *r = own_res_get(p);
    if (!own_res_held(r)) return 1;
    if (!r->alias_direct && !r->retire_obj) {
        r->retire_obj = (void *)CFBridgingRetain(o);
        g_retire_wait_n++;
    }
    return 0;
}
static void own_drop_locked(id o) {   // caller holds g_smu and already decremented its hold with defer_self_retire = 1
    if (!o) return;
    const void *p = (__bridge const void *)o;
    own_res_t *r = own_res_get(p);
    if (!own_res_held(r)) {
        own_res_clear_retire(r);
        own_drop_dispatch(o, 0);
        gone_note(p);
        own_res_maybe_free(p, r);
        return;
    }
    own_drop_dispatch(o, 1);
    if (!r->direct && !r->retire_obj) {
        r->retire_obj = (void *)CFBridgingRetain(o);
        g_retire_wait_n++;
    }
}
static void hold_one(const void *o, int kind, int d, int is_direct, int defer_self_retire) {
    if (!o || !d) return;
    if (d > 0) {
        own_res_t *r = own_res_get_or_new(o);
        if (is_direct) {
            r->direct++;
            if (kind == OWN_HOLD_ALIAS) {
                r->alias_direct++;
                own_res_clear_retire(r);   // g_alias now owns this object's retirement directly
            }
        }
        if (kind == OWN_HOLD_LIVE) r->live++;
        else if (kind == OWN_HOLD_GHOST) r->ghost++;
        else r->alias_held++;
        return;
    }
    own_res_t *r = own_res_get(o);
    if (!r) return;   // a slot written past these helpers (a test's table) was never counted
    if (is_direct) {
        if (r->direct) r->direct--;
        if (kind == OWN_HOLD_ALIAS && r->alias_direct) r->alias_direct--;
    }
    if (kind == OWN_HOLD_LIVE) { if (r->live) r->live--; }
    else if (kind == OWN_HOLD_GHOST) { if (r->ghost) r->ghost--; }
    else { if (r->alias_held) r->alias_held--; }
    if (!own_res_held(r)) {
        if (!defer_self_retire) {
            retire_resume(o, r);
            gone_note(o);
            own_res_maybe_free(o, r);
        }
    } else if (r->retire_obj && r->alias_direct && !r->live && !r->ghost) {
        own_res_clear_retire(r);
    }
}
// An entry holding a view holds the textures the view is of and any backing pool buffer as well, and they are counted with it: an sRGB / linear twin's serial holds a view of the
// shared texture (tex_mtl_), and a buffer or linear texture (in serials, ghosts, pins, or g_alias) holds its pool's buffer, so neither can leave the residency set while an entry
// still names it (GitHub issues #2125, #3229). A texture's parent chain and backing buffer never change, so what an entry adds it takes away.
static void own_res_hold(id o, int kind, int d, int defer_self_retire) {
    if (!o || !d) return;
    hold_one((__bridge const void *)o, kind, d, 1, defer_self_retire);
    if ([o respondsToSelector:@selector(parentTexture)]) {
        id<MTLTexture> root = (id<MTLTexture>)o;
        for (id<MTLTexture> p = root.parentTexture; p; p = p.parentTexture) {
            root = p;
            hold_one((__bridge const void *)p, kind, d, 0, 0);
        }
        if ([root respondsToSelector:@selector(buffer)] && root.buffer)
            hold_one((__bridge const void *)root.buffer, kind, d, 0, 0);
    }
}
static id view_parent(id o);
static void ghost_name_one(const void *o, uint64_t k, int add) {
    if (!o) return;
    if (add) {
        own_res_t *r = own_res_get_or_new(o);
        if (!r->ghost_serials) {
            r->ghost_serials = CFSetCreateMutable(NULL, 0, NULL);
            if (!r->ghost_serials) ODIE("the ghost table's index by object");
            g_ghost_names_n++;
        }
        CFSetAddValue(r->ghost_serials, (const void *)(uintptr_t)k);
    } else {
        own_res_t *r = own_res_get(o);
        if (!r || !r->ghost_serials) return;
        CFSetRemoveValue(r->ghost_serials, (const void *)(uintptr_t)k);
        if (!CFSetGetCount(r->ghost_serials)) {
            CFRelease(r->ghost_serials);
            r->ghost_serials = NULL;
            g_ghost_names_n--;
            own_res_maybe_free(o, r);
        }
    }
}
// Ghost serial k's entry names o (add) or no longer does: o and each texture it is a view of (own_res_t.ghost_serials). Called while o is still retained by the caller
static void ghost_name(uint64_t k, const void *o, int add) { for (id x = (__bridge id)o; x; x = view_parent(x)) ghost_name_one((__bridge const void *)x, k, add); }

// The sharing table. Textures shared by storage (non-packaged): key = memory pool + offset + texture description. An NVN texture object is only a descriptor; an object rebuilt over the
// same storage with the same description is the same texture; SMBW rebuilds its transient render targets on new objects every frame and never Finalizes them, so building one per serial
// leaked about 13 MB of GPU memory per frame. Textures here are kept resident by the sharing table, and when the serial table replaces / deletes them it only drops its reference
// (own_hook_drop keeping it resident), never removing them from the residency set. Entries go when their pool is finalized (own_pool_finalize_locked) or another texture takes over
// their storage (alias_take_over). Under g_smu
static nvn_hmap g_alias = {.klen = sizeof(alias_key)};
static _Atomic uint32_t g_alias_n;
static uint32_t g_alias_buf_n;
static _Atomic uint32_t g_alias_buf_atomic;
int own_alias_buf_any(void) { return atomic_load_explicit(&g_alias_buf_atomic, memory_order_relaxed) != 0; }
// The shared textures by where their storage lies, for alias_take_over and the image families' owner lookup (own_alias_at_locked): {pool, 64 KB cell of the pool} → the entries whose
// bytes reach into that cell, each with its end. It walked g_alias's whole capacity for every texture made instead: Mario Golf: Super Rush's All-Star Summit registers 134,400 textures
// and makes about 90,000 of them as the course loads, each walk 131,072 slots with a layout and a lookup per entry of the pool, and the load had not finished after 12 minutes on one
// core. An entry lies in every cell its bytes reach, so one of 8 MB is in 128 of them. Kept by alias_put and alias_del/alias_del_batch, the only writers of g_alias's keys (an upgrade replaces a value in place)
typedef struct { alias_key k; int64_t end; } alias_ent;
typedef struct { uint32_t n, cap; alias_ent e[]; } alias_cell;
static nvn_hmap g_alias_cells = {.klen = 16};
static void alias_cell_shrink(const uint64_t ck[2], alias_cell *v) {
    if (!v->n) { nvn_hm_del(&g_alias_cells, ck); free(v); return; }
    if (v->cap >= 64 && v->n <= v->cap / 4) {
        uint32_t cap = v->cap / 2;
        if (cap < 16) cap = 16;
        while (cap / 2 >= 16 && v->n <= cap / 4) cap /= 2;
        alias_cell *nv = realloc(v, sizeof *nv + cap * sizeof nv->e[0]);
        if (nv) { nv->cap = cap; nvn_hm_put(&g_alias_cells, ck, nv); }
    }
}
static void alias_index(const alias_key *k, int add) {
    nvn_texlayout L; nvn_tex_layout(&k->d, &L);
    int64_t end = k->off + (int64_t)L.size, c1 = (end > k->off ? end - 1 : k->off) >> ALIAS_CELL;
    for (int64_t c = k->off >> ALIAS_CELL; c <= c1; c++) {
        uint64_t ck[2] = {k->pool, (uint64_t)c}; alias_cell *v = nvn_hm_get(&g_alias_cells, ck);
        if (add) {   // alias_put removes any previous entry for k first, so k cannot already exist in this cell
            if (!v || v->n == v->cap) {
                uint32_t cap = v ? v->cap * 2 : 4; alias_cell *nv = realloc(v, sizeof *nv + cap * sizeof nv->e[0]); if (!nv) ODIE("no memory for the texture sharing cells (%zu bytes)", sizeof *nv + cap * sizeof nv->e[0]);
                if (!v) nv->n = 0; nv->cap = cap; v = nv; nvn_hm_put(&g_alias_cells, ck, v);
            }
            v->e[v->n].k = *k; v->e[v->n++].end = end;
        } else if (v) {
            uint32_t i = 0; for (; i < v->n; i++) if (!memcmp(&v->e[i].k, k, sizeof *k)) break;
            if (i < v->n) {
                v->e[i] = v->e[--v->n];
                alias_cell_shrink(ck, v);
            }
        }
    }
}
static nvn_hmap g_alias_seen = {.klen = sizeof(alias_key)};   // key → packed (frame, sub) of its last lookup or creation (alias_seen_pack; alias_take_over spares entries looked up lately)
_Static_assert(sizeof(uintptr_t) >= 8, "g_alias_seen packs (frame, sub) into a 64-bit value");
static inline void *alias_seen_pack(uint64_t frame, uint64_t sub) {
    return (void *)(uintptr_t)((1ull << 63) | ((frame & 0x7fffffffull) << 32) | (sub & 0xffffffffull));
}
static inline uint32_t alias_seen_sub(uintptr_t v) { return (uint32_t)v; }
static inline uint32_t alias_seen_frame(uintptr_t v) { return (uint32_t)((v >> 32) & 0x7fffffffull); }
static nvn_hmap g_alias_pool = {.klen = 8};                   // pool → malloc'ed nvn_hmap of that pool's alias_keys, so own_pool_finalize_locked avoids scanning g_alias
static uint64_t g_alias_evicted, g_alias_taken, g_alias_pool_entries, g_alias_looks;   // shared textures evicted on pool Finalize / when another texture took over their storage, serial entries that went with their pool, and entries takeovers looked at, in total (the memory report)
static void alias_pool_add(const alias_key *k) {
    uint64_t pk = k->pool;
    nvn_hmap *pm = nvn_hm_get(&g_alias_pool, &pk);
    if (!pm) {
        pm = calloc(1, sizeof *pm);
        if (!pm) ODIE("the sharing table's pool index");
        pm->klen = sizeof(alias_key);
        nvn_hm_put(&g_alias_pool, &pk, pm);
    }
    nvn_hm_put(pm, k, (void *)1);
}
static void alias_pool_del(const alias_key *k) {
    uint64_t pk = k->pool;
    nvn_hmap *pm = nvn_hm_get(&g_alias_pool, &pk);
    if (!pm) return;
    nvn_hm_del(pm, k);
    if (!pm->n) {
        nvn_hm_del(&g_alias_pool, &pk);
        free(pm->keys); free(pm->vals); free(pm);
    }
}
int own_shared_locked(id o) { const own_res_t *r = own_res_get((__bridge const void *)o); return r && r->alias_direct > 0; }
int own_keeps_locked(id o) { const own_res_t *r = own_res_get((__bridge const void *)o); return r && (r->pins > 0 || r->alias_direct > 0); }
static void alias_seen(const alias_key *k, uint64_t frame, uint64_t sub) {
    nvn_hm_put(&g_alias_seen, k, alias_seen_pack(frame, sub));
}
static int alias_recent_window_subs_locked(const alias_key *k, uint64_t frame, uint64_t sub, uint32_t idle_frames, uint32_t idle_subs) {
    if (!idle_frames || !idle_subs) return 0;
    uintptr_t packed = (uintptr_t)nvn_hm_get(&g_alias_seen, k);
    if (!packed) return 0;
    uint32_t df = ((uint32_t)frame - alias_seen_frame(packed)) & 0x7fffffffu;
    uint32_t ds = (uint32_t)sub - alias_seen_sub(packed);
    return df < idle_frames && ds < idle_subs;
}
static int alias_recent_window_locked(const alias_key *k, uint64_t frame, uint64_t sub, uint32_t idle_frames) {
    return alias_recent_window_subs_locked(k, frame, sub, idle_frames, ALIAS_IDLE_SUBS);
}
static int alias_recent_locked(const alias_key *k, uint64_t frame, uint64_t sub) {
    return alias_recent_window_locked(k, frame, sub, ALIAS_IDLE);
}
// An active finalized (ghost) texture stays in g_ghost and updates g_ghost_use via own_resolve_ref / own_ghost_touch_batch without touching g_alias_seen.
// Check own_res_t.ghost_serials / g_ghost_use so alias_take_over_span spares recently re-used ghosts (touched == 1) while still evicting idle ghosts. Caller holds g_smu.
typedef struct { uint64_t frame, sub; int hit; } ghost_rec_ctx;
static void ghost_recent_one(const void *v, void *c) {
    ghost_rec_ctx *x = c;
    if (x->hit) return;
    uint64_t ser = (uint64_t)(uintptr_t)v;
    const ghost_use *u = nvn_hm_get(&g_ghost_use, &ser);
    if (!u || !u->touched) return;
    if (x->frame - u->frame < ALIAS_IDLE && x->sub - u->sub < ALIAS_IDLE_SUBS) x->hit = 1;
}
static int ghost_recent_locked(const own_res_t *r, uint64_t frame, uint64_t sub) {
    if (!g_ghost_names_n || !r || !r->ghost_serials) return 0;
    ghost_rec_ctx c = {frame, sub, 0};
    CFSetApplyFunction(r->ghost_serials, ghost_recent_one, &c);
    return c.hit;
}
// The sharing table's two writers: an entry goes in and out with its cells (alias_index), its ownership record (own_res_hold) and its last lookup (g_alias_seen).
// A removed texture drops through own_drop_locked (retiring only when its last owner hold leaves). Caller holds g_smu
static int alias_del(const alias_key *k) {
    void *old = nvn_hm_del(&g_alias, k);
    if (!old) return 0;
    if (k->d.target == NVN_TEXTURE_TARGET_BUFFER && g_alias_buf_n) {
        g_alias_buf_n--;
        atomic_store_explicit(&g_alias_buf_atomic, g_alias_buf_n, memory_order_relaxed);
    }
    atomic_store_explicit(&g_alias_n, g_alias.n, memory_order_relaxed);
    alias_index(k, 0); alias_pool_del(k); nvn_hm_del(&g_alias_seen, k);
    id o = CFBridgingRelease(old);
    own_res_hold(o, OWN_HOLD_ALIAS, -1, 1);
    own_drop_locked(o);
    return 1;
}
// Batch removal from g_alias: for >4 entries, delete from g_alias first and compact each affected 64 KB cell in one pass
// instead of O(n * cell_size) per-key linear scans in alias_index. Caller holds g_smu.
static uint32_t alias_del_batch(const alias_key *ks, uint32_t n) {
    if (!n) return 0;
    if (n <= 4) {
        uint32_t removed = 0;
        for (uint32_t j = 0; j < n; j++) removed += (uint32_t)alias_del(&ks[j]);
        return removed;
    }
    void *stack_olds[64], **olds = n <= 64 ? stack_olds : malloc((size_t)n * sizeof *olds);
    if (!olds) ODIE("the batch-removed shared textures");
    uint32_t nold = 0;
    nvn_hmap dirty = {.klen = 16};
    for (uint32_t j = 0; j < n; j++) {
        void *old = nvn_hm_del(&g_alias, &ks[j]);
        if (!old) continue;
        olds[nold++] = old;
        if (ks[j].d.target == NVN_TEXTURE_TARGET_BUFFER && g_alias_buf_n) g_alias_buf_n--;
        alias_pool_del(&ks[j]);
        nvn_hm_del(&g_alias_seen, &ks[j]);
        nvn_texlayout L; nvn_tex_layout(&ks[j].d, &L);
        int64_t end = ks[j].off + (int64_t)L.size, c1 = (end > ks[j].off ? end - 1 : ks[j].off) >> ALIAS_CELL;
        for (int64_t c = ks[j].off >> ALIAS_CELL; c <= c1; c++) {
            uint64_t ck[2] = {ks[j].pool, (uint64_t)c};
            nvn_hm_put(&dirty, ck, (void *)1);
        }
    }
    if (nold) {
        atomic_store_explicit(&g_alias_n, g_alias.n, memory_order_relaxed);
        atomic_store_explicit(&g_alias_buf_atomic, g_alias_buf_n, memory_order_relaxed);
        for (uint32_t i = 0; i < dirty.cap; i++) {
            if (!dirty.vals[i]) continue;
            const uint64_t *ck = (const uint64_t *)(const void *)(dirty.keys + (size_t)i * dirty.klen);
            alias_cell *v = nvn_hm_get(&g_alias_cells, ck);
            if (!v) continue;
            uint32_t w = 0;
            for (uint32_t e = 0; e < v->n; e++) {
                if (nvn_hm_get(&g_alias, &v->e[e].k)) {
                    if (w != e) v->e[w] = v->e[e];
                    w++;
                }
            }
            v->n = w;
            alias_cell_shrink(ck, v);
        }
    }
    free(dirty.keys); free(dirty.vals);
    for (uint32_t j = 0; j < nold; j++) {
        id o = CFBridgingRelease(olds[j]);
        own_res_hold(o, OWN_HOLD_ALIAS, -1, 1);
        own_drop_locked(o);
    }
    if (olds != stack_olds) free(olds);
    return nold;
}
static void alias_put(const alias_key *k, id o, uint64_t frame, uint64_t seen) {
    id prev = hm_get_id(&g_alias, k);
    if (prev == o) { if (seen) alias_seen(k, frame, seen); return; }
    own_res_hold(o, OWN_HOLD_ALIAS, 1, 0);   // increment before removing prev so a shared backing buffer never transiently drops to 0
    if (prev) alias_del(k);
    hm_put_id(&g_alias, k, o);
    if (k->d.target == NVN_TEXTURE_TARGET_BUFFER) {
        g_alias_buf_n++;
        atomic_store_explicit(&g_alias_buf_atomic, g_alias_buf_n, memory_order_relaxed);
    }
    atomic_store_explicit(&g_alias_n, g_alias.n, memory_order_relaxed); alias_index(k, 1); alias_pool_add(k); if (seen) alias_seen(k, frame, seen);
}
id own_alias_get_locked(const alias_key *k) { return hm_get_id(&g_alias, k); }
id own_alias_peek(const alias_key *k) { os_unfair_lock_lock(&g_smu); id o = hm_get_id(&g_alias, k); os_unfair_lock_unlock(&g_smu); return o; }
int own_alias_has_any_locked(const alias_key *k, const uint8_t *twins) {
    if (!k || !k->pool) return 0;
    int ok = nvn_hm_get(&g_alias, k) != NULL;
    if (!ok && twins) {
        alias_key tk; memcpy(&tk, k, sizeof tk);
        for (int j = 0; j < 4 && twins[j] && !ok; j++) {
            tk.d.format = twins[j];
            ok = nvn_hm_get(&g_alias, &tk) != NULL;
        }
    }
    return ok;
}
int own_alias_has_any(const alias_key *k, const uint8_t *twins) {
    if (!k || !k->pool) return 0;
    os_unfair_lock_lock(&g_smu);
    int ok = own_alias_has_any_locked(k, twins);
    os_unfair_lock_unlock(&g_smu);
    return ok;
}
int own_alias_overlaps_locked(const alias_key *nk) {
    if (!nk || !nk->pool || nk->off < 0) return 0;
    nvn_texlayout L; nvn_tex_layout(&nk->d, &L);
    if (!L.size) return 0;
    int64_t lo = nk->off, hi = nk->off + (int64_t)L.size;
    if (hi <= lo) return 0;
    int hit = 0;
    for (int64_t c = lo >> ALIAS_CELL; c <= (hi - 1) >> ALIAS_CELL && !hit; c++) {
        uint64_t ck[2] = {nk->pool, (uint64_t)c};
        const alias_cell *v = nvn_hm_get(&g_alias_cells, ck);
        for (uint32_t i = 0; v && i < v->n; i++) {
            const alias_key *k = &v->e[i].k;
            if (k->off >= hi || v->e[i].end <= lo) continue;
            if (c != (k->off > lo ? k->off : lo) >> ALIAS_CELL) continue;
            if (!memcmp(k, nk, sizeof *k)) continue;
            if (nvn_hm_get(&g_alias, k)) { hit = 1; break; }
        }
    }
    return hit;
}
int own_alias_overlaps(const alias_key *nk) {
    if (!nk || !nk->pool || nk->off < 0) return 0;
    os_unfair_lock_lock(&g_smu);
    int hit = own_alias_overlaps_locked(nk);
    os_unfair_lock_unlock(&g_smu);
    return hit;
}
void own_alias_put_locked(const alias_key *k, id o, uint64_t seen) { alias_put(k, o, own_cur_frame(), seen); }
int own_alias_del_locked(const alias_key *k) { return alias_del(k); }
static void drop_entries_naming_locked(CFSetRef gone, int live, int ghost, uint64_t **serials, uint32_t *nserials);
// A new shared texture takes over storage: entries of the same pool whose storage overlaps the new texture's under another description go, unless a live texture object still resolves
// to them (an object rebuilt over the same storage with the same description must keep finding it: SMBW's transient render targets) or a lookup found them in the last ALIAS_IDLE frames
// (and ALIAS_IDLE_SUBS submissions; frames rather than 16 submissions alone because games like Ocarina of Time submit ~25 times per frame, so 16 submissions was less than one frame and
// transient targets sharing scratch storage evicted and re-allocated each other every frame). On NVN the memory now belongs to the new texture; the old private Metal texture only held a
// copy nothing can name again. Any finalized (ghost) serial entries naming the evicted textures (or views of them) go too (drop_entries_naming_locked, each emitting own_note(serial))
// so the evicted textures are retired once the in-flight submission completes instead of staying pinned in g_retire_wait, and ser_sync/pool_walk invalidate only those IDs without
// dropping unrelated retired views. Caller holds g_smu
static uint32_t alias_take_over_span(uint64_t pool, int64_t lo, int64_t hi, const alias_key *skip_key, int skip_buf_treg, id<MTLHeap> same_heap, uint64_t frame, uint64_t sub) {
    if (!g_alias.n || hi <= lo) return 0;
    uint32_t n = 0, cap = 16, same_heap_kept = 0; alias_key stack_ks[16], *ks = stack_ks;
    int has_ghost = 0, dropped_held_buf = 0;
    for (int64_t c = lo >> ALIAS_CELL; c <= (hi - 1) >> ALIAS_CELL; c++) {   // the entries whose storage reaches into this one's cells (alias_index)
        uint64_t ck[2] = {pool, (uint64_t)c}; const alias_cell *v = nvn_hm_get(&g_alias_cells, ck);
        for (uint32_t i = 0; v && i < v->n; i++) {
            const alias_key *k = &v->e[i].k;
            if (k->off >= hi || v->e[i].end <= lo) continue;
            // An entry is indexed in every cell its storage reaches, so it is met in each cell of the overlap: it is looked at in the first one alone. Looked at in each, an entry
            // spared (looked up lately, or held) cost a key compare and two hash lookups per 64 KB cell: a 16 MB render target made again over storage that others share
            // repeated that hundreds of times per new texture (Ocarina of Time, iPhone 17 and Mac: alias_take_over 6% of the submit thread's busy time)
            if (c != (k->off > lo ? k->off : lo) >> ALIAS_CELL) continue;
            if (skip_key && !memcmp(k, skip_key, sizeof *k)) continue;
            g_alias_looks++;
            void *val = nvn_hm_get(&g_alias, k); if (!val) continue;
            // Sibling textures placed in the same MTLHeap (image_texture resolution families, pair_texture MSAA pairs) share one backing allocation: evicting them frees 0 bytes.
            if (same_heap && same_heap_kept < 32 && [(__bridge id)val conformsToProtocol:@protocol(MTLTexture)] && ((__bridge id<MTLTexture>)val).heap == same_heap) {
                same_heap_kept++;
                continue;
            }
            // Buffer textures are zero-copy views over the pool's MTLBuffer with no private copy, so overlapping buffer textures still registered in g_treg legitimately coexist
            // while dead transient ones whose descriptor slots were overwritten remain reclaimable once idle.
            const own_res_t *vr = own_res_get(val);
            if ((vr && vr->live) || alias_recent_locked(k, frame, sub) || ghost_recent_locked(vr, frame, sub)) continue;
            int buf_treg = k->d.target == NVN_TEXTURE_TARGET_BUFFER && vr && vr->treg > 0;
            if (skip_buf_treg && buf_treg) continue;
            if (vr && vr->ghost_serials) has_ghost = 1;
            if (buf_treg) dropped_held_buf = 1;
            if (n == cap) {
                uint32_t ncap = cap * 2;
                alias_key *nk = ks == stack_ks ? malloc(ncap * sizeof *nk) : realloc(ks, ncap * sizeof *nk);
                if (!nk) ODIE("the taken-over shared textures");
                if (ks == stack_ks) memcpy(nk, stack_ks, n * sizeof *nk);
                ks = nk; cap = ncap;
            }
            ks[n++] = *k;
        }
    }
    if (!n) return 0;
    uint32_t nsers = 0;
    if (has_ghost) {
        CFMutableSetRef gone = CFSetCreateMutable(NULL, (CFIndex)n, NULL);
        if (!gone) ODIE("the taken-over shared textures");
        for (uint32_t j = 0; j < n; j++) {
            void *val = nvn_hm_get(&g_alias, &ks[j]);
            if (val) CFSetAddValue(gone, val);
        }
        if (CFSetGetCount(gone)) {
            uint64_t *sers = NULL;
            drop_entries_naming_locked(gone, 0, 1, &sers, &nsers);
            free(sers);
        }
        CFRelease(gone);
    }
    alias_del_batch(ks, n);
    if (ks != stack_ks) free(ks);
    if (dropped_held_buf) own_epoch();   // retired buffer-texture registrations live in g_alias without g_ghost entries
    else if (!nsers) own_note(0);
    g_alias_taken += n;
    return n;
}
static uint32_t alias_take_over(const alias_key *nk, id<MTLHeap> same_heap, uint64_t frame, uint64_t sub) {
    nvn_texlayout L; nvn_tex_layout(&nk->d, &L);
    if (!L.size) return 0;
    return alias_take_over_span(nk->pool, nk->off, nk->off + (int64_t)L.size, nk, nk->d.target == NVN_TEXTURE_TARGET_BUFFER, same_heap, frame, sub);
}
uint32_t own_alias_take_over_range(const void *pool, int64_t lo, int64_t hi) {
    if (!pool || hi <= lo || !atomic_load_explicit(&g_alias_n, memory_order_relaxed)) return 0;
    os_unfair_lock_lock(&g_smu);
    uint32_t n = alias_take_over_span((uint64_t)(uintptr_t)pool, lo, hi, NULL, 1, nil, own_cur_frame(), own_cur_sub());
    os_unfair_lock_unlock(&g_smu);
    return n;
}
int own_alias_touch_serial_locked(uint64_t serial, const alias_key *k, const uint8_t *twins) {
    if (!k) return 0;
    const void *o = nvn_hm_get(&g_by_serial, &serial);
    if (!o) return 0;
    id root = (__bridge id)o;
    for (id p = view_parent(root); p; p = view_parent(p)) root = p;
    const void *r = (__bridge const void *)root;
    if (nvn_hm_get(&g_alias, k) == r) { alias_seen(k, own_cur_frame(), own_cur_sub()); return 1; }
    if (twins) {
        alias_key tk; memcpy(&tk, k, sizeof tk);
        for (int j = 0; j < 4 && twins[j]; j++) {
            tk.d.format = twins[j];
            if (nvn_hm_get(&g_alias, &tk) == r) { alias_seen(&tk, own_cur_frame(), own_cur_sub()); return 1; }
        }
    }
    return 0;
}
uint32_t own_alias_take_over_locked(const alias_key *k) { return alias_take_over(k, nil, own_cur_frame(), own_cur_sub()); }
void own_alias_at_locked(const void *pool, int64_t off, void (^fn)(const alias_key *k, id o)) {
    uint64_t ck[2] = {(uint64_t)(uintptr_t)pool, (uint64_t)(off >> ALIAS_CELL)}; const alias_cell *cell = nvn_hm_get(&g_alias_cells, ck);   // every entry at this offset lies in its cell
    for (uint32_t i = 0; cell && i < cell->n; i++) {
        const alias_key *k = &cell->e[i].k; if (k->off != off) continue;
        id o = hm_get_id(&g_alias, k); if (o) fn(k, o);
    }
}
void own_alias_each_locked(void (^fn)(const alias_key *k, id o)) {
    for (uint32_t i = 0; i < g_alias.cap; i++) if (g_alias.vals[i]) fn((const alias_key *)(const void *)(g_alias.keys + (size_t)i * g_alias.klen), (__bridge id)g_alias.vals[i]);
}
own_alias_stats own_alias_stats_locked(void) { return (own_alias_stats){.n = g_alias.n, .cap = g_alias.cap, .cells = g_alias_cells.n, .evicted = g_alias_evicted, .taken = g_alias_taken, .pool_entries = g_alias_pool_entries, .looks = g_alias_looks}; }

static void prog_retired_clear_unpinned(uint64_t serial);
const void *own_live_ref_locked(uint64_t k) { return nvn_hm_get(&g_by_serial, &k); }
const void *own_live_ref(uint64_t k) { os_unfair_lock_lock(&g_smu); const void *o = nvn_hm_get(&g_by_serial, &k); os_unfair_lock_unlock(&g_smu); return o; }
void serial_put(uint64_t k, id o) {
    os_unfair_lock_lock(&g_smu);
    id old = hm_get_id(&g_by_serial, &k);
    own_res_hold(o, OWN_HOLD_LIVE, 1, 0);
    hm_put_id(&g_by_serial, &k, o);
    if (old) { own_res_hold(old, OWN_HOLD_LIVE, -1, 1); own_drop_locked(old); }
    own_note(k); atomic_fetch_add(&g_prog_ser_gen, 1);
    os_unfair_lock_unlock(&g_smu);
    prog_retired_clear_unpinned(k);
}
static void live_del_locked(uint64_t k) {
    id old = hm_get_id(&g_by_serial, &k);
    if (old) { own_res_hold(old, OWN_HOLD_LIVE, -1, 1); own_drop_locked(old); hm_del_id(&g_by_serial, &k); own_note(k); atomic_fetch_add(&g_prog_ser_gen, 1); }
}
void serial_del(uint64_t k) { os_unfair_lock_lock(&g_smu); live_del_locked(k); os_unfair_lock_unlock(&g_smu); }
void tex_serial_del(uint64_t k) {
    os_unfair_lock_lock(&g_smu);
    id old = hm_get_id(&g_by_serial, &k);
    if (old) { own_res_hold(old, OWN_HOLD_LIVE, -1, 1); own_drop_locked(old); hm_del_id(&g_by_serial, &k); own_note_retire(k); }
    os_unfair_lock_unlock(&g_smu);
}
void prog_serial_put(uint64_t k, id o) {
    os_unfair_lock_lock(&g_smu);
    id old = hm_get_id(&g_by_serial, &k);
    own_res_hold(o, OWN_HOLD_LIVE, 1, 0);
    hm_put_id(&g_by_serial, &k, o);
    if (old) { own_res_hold(old, OWN_HOLD_LIVE, -1, 1); own_drop_locked(old); }
    atomic_fetch_add(&g_prog_ser_gen, 1);
    os_unfair_lock_unlock(&g_smu);
    prog_retired_clear_unpinned(k);
}
void prog_serial_del(uint64_t k) {
    os_unfair_lock_lock(&g_smu);
    id old = hm_get_id(&g_by_serial, &k);
    if (old) { own_res_hold(old, OWN_HOLD_LIVE, -1, 1); own_drop_locked(old); hm_del_id(&g_by_serial, &k); atomic_fetch_add(&g_prog_ser_gen, 1); }
    os_unfair_lock_unlock(&g_smu);
}
id own_ext_take(uint64_t k) {   // not retired through the deferred-release queue, which only NVN submissions drain: the present path retires it (mtl_ext_tex_release)
    os_unfair_lock_lock(&g_smu);
    void *v = nvn_hm_del(&g_by_serial, &k); id o = v ? CFBridgingRelease(v) : nil;
    if (o) {
        own_res_clear_retire(own_res_get((__bridge const void *)o));
        own_res_hold(o, OWN_HOLD_LIVE, -1, 0);
        own_note(k);
    }
    os_unfair_lock_unlock(&g_smu);
    return o;
}

void own_tex_live_put_locked(const tex_t *t) {
    nvn_hm_put(&g_tex_live, &t->serial, (void *)t);
    pool_tex_del(t->serial);
    if (!t->pool) return;
    uintptr_t pk = (uintptr_t)t->pool; CFMutableSetRef set = nvn_hm_get(&g_pool_tex, &pk);
    if (!set) { set = CFSetCreateMutable(NULL, 0, NULL); if (!set) ODIE("the pool's texture index"); nvn_hm_put(&g_pool_tex, &pk, (void *)set); }
    // NOLINTNEXTLINE(clang-analyzer-osx.cocoa.RetainCount): g_pool_tex owns set until pool_tex_del or own_pool_finalize_locked releases it.
    CFSetAddValue(set, (const void *)(uintptr_t)t->serial); nvn_hm_put(&g_tex_pool, &t->serial, (void *)t->pool);
}
int own_tex_live_locked(uint64_t serial) { return nvn_hm_get(&g_tex_live, &serial) != NULL; }
int own_tex_live(uint64_t serial) { os_unfair_lock_lock(&g_smu); int r = own_tex_live_locked(serial); os_unfair_lock_unlock(&g_smu); return r; }
int own_tex_end_locked(tex_t *t) {
    // NVNtexture is plain data, and engines finalize copies of it (Breath of the Wild about 100 a frame, Ocarina of Time every few frames, for textures whose own object lives on). A copy's Finalize ends
    // only the copy. Taken for the texture's end, it deleted the host texture, which the next read made and uploaded again: with a pool walk touching every ID (pool_gpu), 5,500 uploads and 500 MB to 1 GB
    // a frame in Ocarina of Time's Kokiri Forest, the batches' memory held until they retired. If the object the texture was initialized in no longer holds it (the game moved it), this was the last one
    const tex_t *own = nvn_hm_get(&g_tex_live, &t->serial);
    if (own && own != t) {   // read through the kernel: the game may have freed and unmapped that object
        tex_t seen; vm_size_t got = 0;
        if (vm_read_overwrite(mach_task_self(), (vm_address_t)(uintptr_t)own, sizeof seen, (vm_address_t)(uintptr_t)&seen, &got) == KERN_SUCCESS && got == sizeof seen && seen.magic == MAGIC('T', 'E', 'X', 0) && seen.serial == t->serial) return -1;
    }
    pool_tex_del(t->serial);
    return nvn_hm_del(&g_tex_live, &t->serial) != NULL;
}

static void tex_pin_set(tex_pin *pin, id object) {   // g_smu held
    id old = (__bridge id)pin->object; if (old == object) return;
    void *old_ref = pin->object;
    if (object) {
        pin->object = (void *)CFBridgingRetain(object);
        own_res_t *r = own_res_get_or_new(pin->object);
        r->pins++;
        own_res_hold(object, OWN_HOLD_LIVE, 1, 0);
    } else {
        pin->object = NULL;
    }
    if (old_ref) {
        own_res_t *r = own_res_get(old_ref);
        if (r && r->pins) r->pins--;
        own_res_hold(old, OWN_HOLD_LIVE, -1, 1);
        own_drop_locked(old);
        CFRelease(old_ref);
    }
}
void mtl_tex_pin(uint64_t serial) {
    if (!serial) return; os_unfair_lock_lock(&g_smu);
    tex_pin *pin = nvn_hm_get(&g_tex_pins, &serial);
    if (!pin) { pin = calloc(1, sizeof *pin); if (!pin) ODIE("texture retention allocation failed"); nvn_hm_put(&g_tex_pins, &serial, pin); }
    pin->refs++;
    if (!pin->object) { id o = hm_get_id(&g_by_serial, &serial); if (!o) o = hm_get_id(&g_ghost, &serial); tex_pin_set(pin, o); }
    os_unfair_lock_unlock(&g_smu);
}
void mtl_tex_unpin(uint64_t serial) {
    if (!serial) return; os_unfair_lock_lock(&g_smu); tex_pin *pin = nvn_hm_get(&g_tex_pins, &serial);
    if (pin && !--pin->refs) { nvn_hm_del(&g_tex_pins, &serial); tex_pin_set(pin, nil); free(pin); }
    os_unfair_lock_unlock(&g_smu);
}
// The ghost table's order of use. Caller holds g_smu
static void use_unlink(ghost_use *u) {
    if (u->prev) u->prev->next = u->next; else g_ghost_lru = u->next;
    if (u->next) u->next->prev = u->prev; else g_ghost_mru = u->prev;
    u->prev = u->next = NULL;
}
static void ghost_used(uint64_t k, int touch) {   // a lookup (touch=1) or a put (touch=0) of k's ghost entry: stamped, and the most recently used
    ghost_use *u = nvn_hm_get(&g_ghost_use, &k);
    if (!u) { u = calloc(1, sizeof *u); if (!u) ODIE("ghost table allocation failed"); u->serial = k; nvn_hm_put(&g_ghost_use, &k, u); }
    else if (u != g_ghost_mru) use_unlink(u);
    u->frame = own_cur_frame(); u->sub = own_cur_sub();
    u->touched = touch ? 1 : 0;
    if (u != g_ghost_mru) { u->prev = g_ghost_mru; if (g_ghost_mru) g_ghost_mru->next = u; else g_ghost_lru = u; g_ghost_mru = u; }
}
static void ghost_del_locked(uint64_t k, int evicted) {   // k's ghost entry goes with its place in the list; the serial resolves anew (a note)
    ghost_use *u = nvn_hm_del(&g_ghost_use, &k); if (u) { use_unlink(u); free(u); }
    id old = hm_get_id(&g_ghost, &k); if (!old) return;
    ghost_name(k, (__bridge void *)old, 0);
    own_res_hold(old, OWN_HOLD_GHOST, -1, 1);
    own_drop_locked(old);
    hm_del_id(&g_ghost, &k);
    atomic_store_explicit(&g_ghost_n, g_ghost.n, memory_order_relaxed);
    own_note_flags(k, evicted ? OWN_NOTE_GHOST_EVICT : 0);
}
// Idle entries past NGHOST go, least recently used first, at most `budget` of them; the first entry in use ends the walk (every one after it was used later)
static void ghost_trim(unsigned budget) {
    uint64_t frame = own_cur_frame(), sub = own_cur_sub();
    for (; budget && g_ghost.n > NGHOST && g_ghost_lru; budget--) {
        const ghost_use *u = g_ghost_lru;
        if (frame - u->frame < GHOST_IDLE && sub - u->sub < GHOST_IDLE_SUBS) break;
        ghost_del_locked(u->serial, 1);
    }
}
void own_ghost_trim(void) { os_unfair_lock_lock(&g_smu); ghost_trim(GHOST_TRIM); os_unfair_lock_unlock(&g_smu); }
int own_ghost_any(void) { return atomic_load_explicit(&g_ghost_n, memory_order_relaxed) != 0; }
int own_ghost_over_cap(void) { return atomic_load_explicit(&g_ghost_n, memory_order_relaxed) > NGHOST; }
void own_ghost_touch_batch(const uint64_t *serials, size_t n) {
    if (!n || !own_ghost_any()) return;
    os_unfair_lock_lock(&g_smu);
    if (g_ghost.n) {
        for (size_t i = 0; i < n; i++) {
            uint64_t k = serials[i];
            if (k && nvn_hm_get(&g_ghost, &k)) ghost_used(k, 1);
        }
    }
    os_unfair_lock_unlock(&g_smu);
}
const void *own_ghost_ref_locked(uint64_t k) { return g_ghost.n ? nvn_hm_get(&g_ghost, &k) : NULL; }
void own_ghost_each_locked(void (^fn)(uint64_t serial, id o)) {
    if (!g_ghost.n) return;
    for (uint32_t i = 0; i < g_ghost.cap; i++) {
        if (!g_ghost.vals[i]) continue;
        uint64_t k; memcpy(&k, g_ghost.keys + (size_t)i * 8, 8); fn(k, (__bridge id)g_ghost.vals[i]);
    }
}
const void *own_resolve_ref(uint64_t k) {
    os_unfair_lock_lock(&g_smu); const void *o = nvn_hm_get(&g_by_serial, &k);
    if (!o && g_ghost.n && (o = nvn_hm_get(&g_ghost, &k))) ghost_used(k, 1);
    if (!o) { tex_pin *pin = nvn_hm_get(&g_tex_pins, &k); if (pin) o = pin->object; }
    os_unfair_lock_unlock(&g_smu); return o;
}
const void *own_peek_ref_locked(uint64_t k) {
    const void *o = nvn_hm_get(&g_by_serial, &k);
    if (!o && g_ghost.n) o = nvn_hm_get(&g_ghost, &k);
    if (!o) { tex_pin *pin = nvn_hm_get(&g_tex_pins, &k); if (pin) o = pin->object; }
    return o;
}
const void *own_peek_ref(uint64_t k) {
    os_unfair_lock_lock(&g_smu); const void *o = own_peek_ref_locked(k);
    os_unfair_lock_unlock(&g_smu); return o;
}
static void tex_put_locked(uint64_t k, id o) {   // serials from 2^62 up are external textures (mtl_ext_tex), never initialized by the game
    nvn_hmap *m = k >= (1ull << 62) || nvn_hm_get(&g_tex_live, &k) ? &g_by_serial : &g_ghost;
    int kind = m == &g_by_serial ? OWN_HOLD_LIVE : OWN_HOLD_GHOST;
    id old = hm_get_id(m, &k);
    if (!old && m == &g_ghost) g_ghost_puts++;
    if (old && m == &g_ghost) ghost_name(k, (__bridge void *)old, 0);
    own_res_hold(o, kind, 1, 0);
    if (m == &g_ghost) ghost_name(k, (__bridge void *)o, 1);
    hm_put_id(m, &k, o);
    tex_pin *pin = nvn_hm_get(&g_tex_pins, &k); if (pin) tex_pin_set(pin, o);
    if (old) { own_res_hold(old, kind, -1, 1); own_drop_locked(old); }
    own_note(k);
    if (m == &g_ghost) { atomic_store_explicit(&g_ghost_n, g_ghost.n, memory_order_relaxed); ghost_used(k, 0); ghost_trim(2); }   // two per put: idle entries drain faster than new ones come
}
void tex_put(uint64_t k, id o) { os_unfair_lock_lock(&g_smu); tex_put_locked(k, o); os_unfair_lock_unlock(&g_smu); }

// A serial's shared texture is found and published in one hold: a pool's Finalize on the game's thread between the two (as when tex_mtl_ looked up, let g_smu go and then called
// tex_put) gave the serial a texture already evicted and retired
id own_alias_take(uint64_t serial, const alias_key *k) {
    os_unfair_lock_lock(&g_smu);
    id o = hm_get_id(&g_alias, k); if (o) { alias_seen(k, own_cur_frame(), own_cur_sub()); tex_put_locked(serial, o); }
    os_unfair_lock_unlock(&g_smu); return o;
}
// The takeover, the entry and the serial's publication in one hold. A texture another thread registered under the key since the caller's lookup missed is the one the storage's
// serials share: the serial takes it, and the caller retires its own (replacing it instead, as the table did, left the first serial a texture no longer shared)
id own_alias_publish(uint64_t serial, const alias_key *k, id o) {
    id<MTLHeap> same_heap = [o conformsToProtocol:@protocol(MTLTexture)] ? ((id<MTLTexture>)o).heap : nil;
    os_unfair_lock_lock(&g_smu);
    uint64_t frame = own_cur_frame(), now = own_cur_sub(); id cur = hm_get_id(&g_alias, k);
    if (cur) { alias_seen(k, frame, now); o = cur; }
    else { alias_take_over(k, same_heap, frame, now); alias_put(k, o, frame, now); }
    tex_put_locked(serial, o);
    os_unfair_lock_unlock(&g_smu); return o;
}
id own_alias_take_retired(const alias_key *k) {
    os_unfair_lock_lock(&g_smu);
    id o = hm_get_id(&g_alias, k); if (o) alias_seen(k, own_cur_frame(), own_cur_sub());
    os_unfair_lock_unlock(&g_smu); return o;
}
id own_alias_publish_retired(const alias_key *k, id o) {
    id<MTLHeap> same_heap = [o conformsToProtocol:@protocol(MTLTexture)] ? ((id<MTLTexture>)o).heap : nil;
    os_unfair_lock_lock(&g_smu);
    uint64_t frame = own_cur_frame(), now = own_cur_sub(); id cur = hm_get_id(&g_alias, k);
    if (cur) { alias_seen(k, frame, now); o = cur; }
    else { alias_take_over(k, same_heap, frame, now); alias_put(k, o, frame, now); }
    os_unfair_lock_unlock(&g_smu); return o;
}

// sRGB / linear views (tex_mtl_'s twin of a shared texture). A view shares its parent's bytes only while the parent is in the sharing table: a parent that left it (evicted with its
// pool, taken over, upgraded) no longer holds the storage's bytes, and neither does the view. The parent's place there is checked in the same hold of g_smu as the view's entry
// changes, so no entry names a view whose parent had already gone. Publishing first and taking the entry back with serial_del when the parent turned out gone (as tex_mtl_ did)
// let another thread resolve the view in between, and for a finalized serial left it in the ghost table for good: serial_del ends a live entry only, which is what a finalize wants.
static char g_direct_view_key;
void own_view_mark_direct(id view) { if (view) objc_setAssociatedObject(view, &g_direct_view_key, @YES, OBJC_ASSOCIATION_RETAIN_NONATOMIC); }
int own_view_is_direct(id view) { return view && objc_getAssociatedObject(view, &g_direct_view_key) != nil; }
static id view_parent(id o) { return [o respondsToSelector:@selector(parentTexture)] ? ((id<MTLTexture>)o).parentTexture : nil; }
static int view_kept(id o) { return own_keeps_locked(o); }   // a pinned or shared object keeps its view valid
int own_view_put(uint64_t k, const alias_key *pk, id<MTLTexture> view) {
    os_unfair_lock_lock(&g_smu);
    id p = view_parent(view); int ok = p && hm_get_id(&g_alias, pk) == p;
    if (ok) { alias_seen(pk, own_cur_frame(), own_cur_sub()); tex_put_locked(k, view); }
    os_unfair_lock_unlock(&g_smu); return ok;
}
int own_view_drop_stale(uint64_t k, id view) {
    if (own_view_is_direct(view)) return 0;
    os_unfair_lock_lock(&g_smu);
    id p = view_parent(view); int stale = p && !view_kept(view) && !view_kept(p);
    if (stale) {
        id live = hm_get_id(&g_by_serial, &k);
        if (live == view) live_del_locked(k);
        else if (!live && hm_get_id(&g_ghost, &k) == view) ghost_del_locked(k, 0);   // an entry another thread changed meanwhile is not this view's: it stays
    }
    os_unfair_lock_unlock(&g_smu); return stale;
}

typedef struct { uint32_t noted; CFMutableSetRef seen; } treg_note_ctx;
static void treg_note_one(const void *v, void *c) {
    treg_note_ctx *ctx = c;
    if (ctx->seen) {
        if (CFSetContainsValue(ctx->seen, v)) return;
        CFSetAddValue(ctx->seen, v);
    }
    own_note((uint64_t)(uintptr_t)v);
    ctx->noted++;
}
static uint32_t treg_note_held_locked(const void *o, int *need_epoch) {
    const own_res_t *r = own_res_get(o);
    if (!r || !r->treg) return 0;
    if (r->treg_noser) { if (need_epoch) *need_epoch = 1; return 0; }
    if (r->treg_ser1_n) { own_note(r->treg_ser1); return 1; }
    if (!r->treg_serials) return 0;
    CFIndex m = CFBagGetCount(r->treg_serials);
    treg_note_ctx ctx = {0, m > 1 ? CFSetCreateMutable(NULL, m, NULL) : NULL};
    CFBagApplyFunction(r->treg_serials, treg_note_one, &ctx);
    if (ctx.seen) CFRelease(ctx.seen);
    return ctx.noted;
}

static int own_rename_ex_locked(id from, id to, uint64_t serial, id put, int emit_notes, uint32_t *noted_out) {
    nvn_hmap *tables[] = {&g_by_serial, &g_ghost}; int named = 0; uint32_t noted = 0;
    for (unsigned j = 0; j < 2; j++) for (uint32_t i = 0; i < tables[j]->cap; i++) {
        void *old = tables[j]->vals[i]; if (!old) continue;
        id repl = nil;
        if (old == (__bridge void *)from) repl = to;
        else if ([(__bridge id)old conformsToProtocol:@protocol(MTLTexture)] && [to conformsToProtocol:@protocol(MTLTexture)]) {
            id<MTLTexture> v = (__bridge id<MTLTexture>)old;
            if (v.parentTexture == from) {
                id<MTLTexture> dt = (id<MTLTexture>)to;
                NSUInteger ns = v.textureType == MTLTextureType3D ? 1 : v.arrayLength * (v.textureType == MTLTextureTypeCube || v.textureType == MTLTextureTypeCubeArray ? 6 : 1);
                repl = [dt newTextureViewWithPixelFormat:v.pixelFormat textureType:v.textureType levels:NSMakeRange(v.parentRelativeLevel, v.mipmapLevelCount) slices:NSMakeRange(v.parentRelativeSlice, ns) swizzle:v.swizzle];
                if (repl && own_view_is_direct(v)) own_view_mark_direct(repl);
            }
        }
        if (!repl) continue;
        uint64_t k; memcpy(&k, tables[j]->keys + (size_t)i * tables[j]->klen, sizeof k);
        int kind = j == 0 ? OWN_HOLD_LIVE : OWN_HOLD_GHOST;
        tables[j]->vals[i] = (void *)CFBridgingRetain(repl);
        if (j == 1) ghost_name(k, old, 0);
        own_res_hold(repl, kind, 1, 0);
        if (j == 1) ghost_name(k, (__bridge void *)repl, 1);
        own_res_hold((__bridge id)old, kind, -1, 0);
        if (old != (__bridge void *)from) own_drop_dispatch((__bridge id)old, 1);   // keep replaced child views alive until the submission in flight completes
        CFRelease(old);
        int is_named = (k == serial && old == (__bridge void *)from);
        named |= is_named;
        if (emit_notes && !(k == serial && put && !(is_named && put == to))) { own_note(k); noted++; }
    }
    for (uint32_t i = 0; i < g_tex_pins.cap; i++) if (g_tex_pins.vals[i]) { tex_pin *pin = g_tex_pins.vals[i]; if (pin->object == (__bridge void *)from) tex_pin_set(pin, to); }
    for (uint32_t i = 0; i < g_alias.cap; i++) {   // the sharing table: values replaced in place (its keys, cells and last lookups stay)
        if (g_alias.vals[i] != (__bridge void *)from) continue;
        void *old = g_alias.vals[i];
        own_res_hold(to, OWN_HOLD_ALIAS, 1, 0);
        g_alias.vals[i] = (void *)CFBridgingRetain(to);
        own_res_hold(from, OWN_HOLD_ALIAS, -1, 0);
        CFRelease(old);
    }
    gone_note((__bridge const void *)from);
    if (noted_out) *noted_out = noted;
    return named;
}
int own_rename_locked(id from, id to, uint64_t serial) { return own_rename_ex_locked(from, to, serial, nil, 0, NULL); }
// The rename and the asking serial's new object in one hold: published after g_smu was let go (as the upgrade did), a reader in between found the serial's old view, of a parent no
// longer shared. Emits targeted serial notes for every renamed live/ghost serial and every registered buffer-texture serial holding `from`, avoiding own_epoch() pool-table rebuilds
// on sparse buffer-texture refreshes and format-view upgrades.
int own_upgrade(id from, id to, uint64_t serial, id put) {
    os_unfair_lock_lock(&g_smu);
    uint32_t noted = 0;
    int named = own_rename_ex_locked(from, to, serial, put, 1, &noted);
    int need_epoch = 0;
    noted += treg_note_held_locked((__bridge const void *)from, &need_epoch);
    int will_put = put && !(named && put == to);
    if (need_epoch) own_epoch();
    else if (!noted && !will_put) own_note(0);
    if (will_put) tex_put_locked(serial, put);
    os_unfair_lock_unlock(&g_smu); return named;
}

// Shared textures another one drew over. On NVN a texture object only describes memory: once the GPU writes another texture over the same bytes, they belong to that one, and what the
// first held is gone on the console too, whether or not its object lives on. The takeover (alias_take_over) applies that only when a new texture is made, and spares an entry a live
// object still resolves to, as an object rebuilt over the same storage must keep finding it (SMBW's transient render targets). An entry a live object holds stayed for as long as the
// object lived, then: Ocarina of Time keeps about 900 texture objects over its 304 MB render-target pool and uses about 70 of them at a time, each of the rest a Metal copy of bytes
// newer targets have drawn over. They held 2.7 of the pool's 2.9 GB in Kakariko Village on the Mac (a census of the test host: unused for 20 s or more, overlapped by a texture used
// since), and iOS ended the game for memory at an area load (about 6.1 GB). So an entry the replay layer covers goes once it has been unused for `idle` while another covered entry of
// its pool wrote its bytes after that use: the content is dead on the console as well. The idle time keeps a texture whose bytes lie in a part of a larger one that the larger one's
// writes leave alone (a smaller resolution's target in a dynamic-resolution buffer, PR #1453): it is read every frame. Its serial entries go with it, live and ghost, and the next use
// makes it again (tex_mtl_), as after a finalize; a pin (a queued descriptor or a saved binding) keeps it. Caller holds g_smu
// The serial entries that name an object of `gone` or a view of one (an sRGB / linear twin) go, each a note: live ones when `live`, finalized ones (ghost) when `ghost`; collected
// first, as a removal shifts the table's entries. For the live table, the held counts say how many entries name them (count_add counts a view's parents too), so a live table none
// of them is held in is not walked, and a walk ends once it has found them all (a pin counts there too and is no entry: then the walk goes to the end). For the ghost table,
// g_ghost_names indexes entries by object directly. *serials (malloc'ed, the caller frees it; NULL when none) lists them, *nserials of them. A pin keeps its object. Caller holds g_smu
typedef struct { uintptr_t n; } held_sum_ctx;
static void held_sum_live_one(const void *v, void *c) { const own_res_t *r = own_res_get(v); if (r) ((held_sum_ctx *)c)->n += r->live; }
static uintptr_t held_sum_live(CFSetRef set) { held_sum_ctx c = {0}; if (g_res_tbl.n) CFSetApplyFunction(set, held_sum_live_one, &c); return c.n; }
// The ghost serials naming an object of `gone` (own_res_t.ghost_serials), each once, appended to *ks
typedef struct { CFMutableSetRef out; } ghost_named_ctx;
static void ghost_named_one(const void *v, void *c) { CFSetAddValue(((ghost_named_ctx *)c)->out, v); }
static void ghost_named_obj(const void *o, void *c) {
    const own_res_t *r = own_res_get(o);
    if (!r || !r->ghost_serials) return;
    ghost_named_ctx *ctx = c;
    if (!ctx->out) { ctx->out = CFSetCreateMutable(NULL, 0, NULL); if (!ctx->out) ODIE("the ghost serials naming released textures"); }
    CFSetApplyFunction(r->ghost_serials, ghost_named_one, ctx);
}
static void ghost_named_collect(CFSetRef gone, uint64_t **ks, uint32_t *nk, uint32_t *kcap) {
    ghost_named_ctx c = {NULL};
    CFSetApplyFunction(gone, ghost_named_obj, &c);
    if (!c.out) return;
    CFIndex m = CFSetGetCount(c.out);
    if (m) {
        const void **vs = malloc((size_t)m * sizeof *vs); if (!vs) ODIE("the ghost serials naming released textures");
        CFSetGetValues(c.out, vs);
        if (*nk + (uint32_t)m > *kcap) {
            uint32_t cap = *kcap ? *kcap : 64; while (cap < *nk + (uint32_t)m) cap *= 2;
            uint64_t *n = realloc(*ks, cap * sizeof **ks); if (!n) ODIE("the released textures' serials");
            *ks = n; *kcap = cap;
        }
        for (CFIndex i = 0; i < m; i++) (*ks)[(*nk)++] = (uint64_t)(uintptr_t)vs[i];
        free(vs);
    }
    CFRelease(c.out);
}
static void drop_entries_naming_locked(CFSetRef gone, int live, int ghost, uint64_t **serials, uint32_t *nserials) {
    uint64_t *ks = NULL; uint32_t nk = 0, kcap = 0;
    uintptr_t named = live && g_by_serial.n ? held_sum_live(gone) : 0, found = 0;
    for (uint32_t i = 0; named && found < named && i < g_by_serial.cap; i++) {
        void *o = g_by_serial.vals[i]; if (!o) continue;
        int hit = 0; for (id x = (__bridge id)o; x && !hit; x = view_parent(x)) hit = CFSetContainsValue(gone, (__bridge const void *)x);
        if (!hit) continue;
        for (id x = (__bridge id)o; x; x = view_parent(x)) found += CFSetContainsValue(gone, (__bridge const void *)x);   // as the held counts count it
        if (nk == kcap) { kcap = kcap ? kcap * 2 : 64; uint64_t *n = realloc(ks, kcap * sizeof *ks); if (!n) ODIE("the released textures' serials"); ks = n; }
        memcpy(&ks[nk++], g_by_serial.keys + (size_t)i * g_by_serial.klen, sizeof *ks);
    }
    uint32_t nlive = nk;
    if (ghost && g_ghost_names_n) ghost_named_collect(gone, &ks, &nk, &kcap);
    for (uint32_t i = 0; i < nk; i++) { if (i < nlive) live_del_locked(ks[i]); else ghost_del_locked(ks[i], 0); }   // each a note
    *serials = ks; *nserials = nk;
}
// A memory pool's Finalize. On NVN it ends the pool's memory, and with it every texture made on that storage, whether or not the game has finalized the texture objects yet.
// - The pool's textures leave the sharing table (the keys collected first, then deleted: deletion shifts entries back). The sharing table used not to evict: Mario's pools stay for
//   good, so entries are bounded; Engage frees pools on scene changes and rebuilds on new ones, so the old pools' render targets and other private textures stayed in the table
//   forever (about 0.8 GB more GPU memory over 850 s of the title demo), and linear textures built directly on a pool also kept the whole pool buffer alive. Also, when a pool
//   object's address is reused, old entries would hand a texture on the old storage to the new pool's texture at the same offset and description.
// - The entries of the pool's live texture objects go (g_pool_tex), whatever they hold: a shared texture, a view of one, a packaged texture, its texture taken over by the GPU. Kept
//   until the object's own Finalize, an entry held the Metal texture and its memory: Ocarina of Time finalizes its 12288x12288 Depth16 shadow target's 288 MB pool at the load into
//   Hyrule Field and the texture object only at the load back into Kakariko Village, after it has made the target again, so the old 300 MB heap stayed resident through the whole
//   field and beside the new one at the village load (docs/reference/memory.md, A texture object finalized after its pool kept the pool's memory). The objects keep their place in
//   g_tex_live: their own Finalize comes later and finds nothing to end.
// - The finalized serials' entries (ghost) that name one of those objects go too: a ghost entry is kept by use, and one under NGHOST is never trimmed. So does any other entry that
//   still names one (drop_entries_naming_locked, which the held counts usually let skip its walk).
// `also` (may be NULL): objects of the pool the replay layer knows of besides these (its packaged textures, which finalized serials may hold); own_hook_parts adds the textures each
// object stands for (a package's texture, which the GPU's first write over its storage hands to its serials). The work encoded before the Finalize still has them: the release waits
// for the submission in flight (own_hook_drop), and a pin (a queued descriptor, a saved binding) still holds them. A later lookup of such a serial finds no host texture (nvn_mtl.m's
// tex_mtl_: a texture of a pool that is gone makes nothing). → how many sharing-table entries went. Caller holds g_smu
static void gone_add(CFMutableSetRef gone, id o) {
    if (!o) return;
    CFSetAddValue(gone, (__bridge const void *)o);
    if ([o respondsToSelector:@selector(nvnOwnAddParts:)])
        [(id<NvOwnComposite>)o nvnOwnAddParts:^(id part) { if (part) CFSetAddValue(gone, (__bridge const void *)part); }];
}
uint32_t own_pool_finalize_locked(const void *pool, CFSetRef also) {
    uint32_t n = 0; alias_key *ks = NULL;
    uint64_t ap = (uint64_t)(uintptr_t)pool;
    const nvn_hmap *pm = nvn_hm_get(&g_alias_pool, &ap);
    if (pm && pm->n) {
        ks = malloc(pm->n * sizeof *ks); if (!ks) ODIE("the finalized pool's shared textures");
        for (uint32_t i = 0; i < pm->cap; i++) {
            if (!pm->vals[i]) continue;
            memcpy(&ks[n++], pm->keys + (size_t)i * pm->klen, sizeof *ks);
        }
    }
    CFMutableSetRef gone = CFSetCreateMutable(NULL, 0, NULL); if (!gone) ODIE("the finalized pool's textures");
    for (uint32_t j = 0; j < n; j++) gone_add(gone, hm_get_id(&g_alias, &ks[j]));
    if (also) { CFIndex na = CFSetGetCount(also); const void **vs = malloc((size_t)(na ? na : 1) * sizeof *vs); if (!vs) ODIE("the finalized pool's textures");
        CFSetGetValues(also, vs); for (CFIndex j = 0; j < na; j++) gone_add(gone, (__bridge id)vs[j]); free(vs); }
    uintptr_t pk = (uintptr_t)pool; CFMutableSetRef mine = nvn_hm_del(&g_pool_tex, &pk);   // the pool's live texture objects: their serials leave the index with it
    CFIndex nm = mine ? CFSetGetCount(mine) : 0; const void **ms = NULL;
    if (nm) { ms = malloc((size_t)nm * sizeof *ms); if (!ms) ODIE("the finalized pool's textures"); CFSetGetValues(mine, ms); }
    uint64_t dropped = 0;
    for (CFIndex j = 0; j < nm; j++) {
        uint64_t serial = (uint64_t)(uintptr_t)ms[j]; nvn_hm_del(&g_tex_pool, &serial);
        id o = hm_get_id(&g_by_serial, &serial); if (!o) continue;
        gone_add(gone, o); live_del_locked(serial); dropped++;
    }
    free(ms); if (mine) CFRelease(mine);
    if (CFSetGetCount(gone)) { uint64_t *sers = NULL; uint32_t nsers = 0; drop_entries_naming_locked(gone, 1, 1, &sers, &nsers); free(sers); dropped += nsers; }
    CFRelease(gone);
    alias_del_batch(ks, n);
    free(ks); g_alias_evicted += n; g_alias_pool_entries += dropped;
    // Callers (mtl_alias_drop_pool -> treg_finalize_pool) already marked every g_treg ID on this pool gone via reg_bump(id, 0),
    // and every live/ghost serial naming a texture of this pool already emitted own_note(serial) above. Avoid own_epoch() so
    // streaming pool finalizations patch only the affected IDs instead of dropping retired views and rebuilding all pool tables whole.
    if (n && !dropped) own_note(0);
    return n;
}
// Sparse virtual pool unmap/overwrite of [lo, hi) (nvnMemoryPoolMapVirtual): detaching or replacing the physical backing of a virtual range invalidates non-sparse shared textures
// overlapping [lo, hi) just as nvnMemoryPoolFinalize invalidates the whole pool. Walks only the affected 64 KB cells in g_alias_cells. Partially sparse textures (NVN_TEXTURE_FLAGS_SPARSE)
// that are still held by a live texture object or pin are spared because their other tiles may stay mapped; finalized ones go. Caller holds g_smu.
uint32_t own_pool_unmap_range_locked(const void *pool, int64_t lo, int64_t hi, uint64_t **serials, uint32_t *nserials, int *dropped_held_buf_out) {
    if (serials) *serials = NULL;
    if (nserials) *nserials = 0;
    if (dropped_held_buf_out) *dropped_held_buf_out = 0;
    if (!pool || !g_alias.n || hi <= lo) return 0;
    uint32_t n = 0, cap = 0; alias_key *ks = NULL;
    for (int64_t c = lo >> ALIAS_CELL; c <= (hi - 1) >> ALIAS_CELL; c++) {
        uint64_t ck[2] = {(uint64_t)(uintptr_t)pool, (uint64_t)c};
        const alias_cell *v = nvn_hm_get(&g_alias_cells, ck);
        for (uint32_t i = 0; v && i < v->n; i++) {
            const alias_key *k = &v->e[i].k;
            if (k->off >= hi || v->e[i].end <= lo) continue;
            if (c != ((k->off > lo ? k->off : lo) >> ALIAS_CELL)) continue;
            void *val = nvn_hm_get(&g_alias, k); if (!val) continue;
            if ((k->d.flags & NVN_TEXTURE_FLAGS_SPARSE) && serial_table_holds(val)) continue;
            if (n == cap) {
                cap = cap ? cap * 2 : 16;
                alias_key *nk = realloc(ks, cap * sizeof *ks);
                if (!nk) ODIE("the unmapped virtual range's shared textures");
                ks = nk;
            }
            ks[n++] = *k;
        }
    }
    if (!n) return 0;
    CFMutableSetRef gone = CFSetCreateMutable(NULL, (CFIndex)n, NULL);
    if (!gone) ODIE("the unmapped virtual range's shared textures");
    int dropped_held_buf = 0;
    for (uint32_t j = 0; j < n; j++) {
        id o = hm_get_id(&g_alias, &ks[j]);
        if (!o) continue;
        if (ks[j].d.target == NVN_TEXTURE_TARGET_BUFFER && treg_table_holds((__bridge const void *)o)) dropped_held_buf = 1;
        gone_add(gone, o);
    }
    uint64_t *sers = NULL; uint32_t nsers = 0;
    if (CFSetGetCount(gone)) drop_entries_naming_locked(gone, 1, 1, &sers, &nsers);
    CFRelease(gone);
    alias_del_batch(ks, n);
    free(ks);
    g_alias_evicted += n; g_alias_pool_entries += nsers;
    if (dropped_held_buf_out) *dropped_held_buf_out = dropped_held_buf;
    else if (dropped_held_buf) own_epoch();
    if (serials && nserials) { *serials = sers; *nserials = nsers; }
    else free(sers);
    return n;
}
own_dead_stats own_alias_dead_locked(uint32_t now, uint32_t idle, uint32_t alias_idle, own_use_fn use_of, uint32_t max, uint64_t **serials, uint32_t *nserials) {
    own_dead_stats st = {0}; *serials = NULL; *nserials = 0;
    if (!g_alias.n) return st;
    uint64_t frame = own_cur_frame(), sub = own_cur_sub();
    CFMutableSetRef pinned = CFSetCreateMutable(NULL, 0, NULL), dead = CFSetCreateMutable(NULL, 0, NULL);   // a pin holds a view's parents too (held_add)
    for (uint32_t i = 0; i < g_tex_pins.cap; i++) { tex_pin *pin = g_tex_pins.vals[i]; if (!pin || !pin->object) continue;
        for (id o = (__bridge id)pin->object; o; o = view_parent(o)) CFSetAddValue(pinned, (__bridge const void *)o); }
    alias_key *vk = NULL; uint32_t nv = 0, cap = 0;
    for (uint32_t i = 0; i < g_alias.cap; i++) {   // every non-buffer entry is asked (the replay layer keeps the stamps of those it is asked about)
        void *val = g_alias.vals[i]; if (!val) continue;
        const alias_key *k = (const alias_key *)(const void *)(g_alias.keys + (size_t)i * g_alias.klen);
        if (k->d.target == NVN_TEXTURE_TARGET_BUFFER) continue;
        own_use u; if (!use_of((__bridge id)val, &u) || nv >= max || !u.use || now < u.use || now - u.use < idle) continue;
        // Spare only live serials (and treg roots), not finalized g_ghost entries: finalized ShaderWrite / non-COMPRESSIBLE targets
        // overwritten by another texture are dead and their ghost entries are dropped below via drop_entries_naming_locked.
        if (u.unheld_only && (serial_table_holds(val) || treg_table_holds(val))) continue;
        if (alias_recent_window_locked(k, frame, sub, alias_idle)) continue;
        nvn_texlayout L; nvn_tex_layout(&k->d, &L); if (!L.size) continue;
        int64_t lo = k->off, hi = k->off + (int64_t)L.size; int over = 0;
        for (int64_t c = lo >> ALIAS_CELL; c <= (hi - 1) >> ALIAS_CELL && !over; c++) {   // the entries whose bytes reach into its cells (alias_index)
            uint64_t ck[2] = {k->pool, (uint64_t)c}; const alias_cell *v = nvn_hm_get(&g_alias_cells, ck);
            for (uint32_t j = 0; v && j < v->n && !over; j++) {
                if (v->e[j].k.d.target == NVN_TEXTURE_TARGET_BUFFER) continue;
                int64_t start = v->e[j].k.off;
                // Each entry is indexed in every cell it reaches. Check a pair once, in its first shared cell.
                if ((MAX(lo, start) >> ALIAS_CELL) != c || start >= hi || v->e[j].end <= lo) continue;
                void *x = nvn_hm_get(&g_alias, &v->e[j].k); own_use xu;
                // The writer already owns the same allocation. Releasing this descriptor would leave its backing resident.
                over = x && x != val && use_of((__bridge id)x, &xu) && xu.wr > u.use &&
                       (!u.shared_storage || u.shared_storage != xu.shared_storage);
            }
        }
        if (!over) continue;
        if (CFSetContainsValue(pinned, val)) { st.pinned++; continue; }
        if (nv == cap) { cap = cap ? cap * 2 : 64; alias_key *n = realloc(vk, cap * sizeof *vk); if (!n) ODIE("the released shared textures"); vk = n; }
        vk[nv++] = *k; CFSetAddValue(dead, val);
    }
    CFRelease(pinned);
    if (nv) {
        uint64_t *ks = NULL; uint32_t nk = 0; drop_entries_naming_locked(dead, 1, 1, &ks, &nk);
        for (uint32_t j = 0; j < nv; j++) {
            id o = hm_get_id(&g_alias, &vk[j]);
            if ([o respondsToSelector:@selector(allocatedSize)]) {
                id<MTLTexture> t = o;
                uint64_t b = t.allocatedSize;
                st.bytes += b;
                // Count standalone backing once (matching res_bytes); placed targets are accounted for when their heap is reclaimed (rh_trim_n).
                if (!view_parent(o) &&
                    !([o respondsToSelector:@selector(buffer)] && t.buffer) &&
                    (![o respondsToSelector:@selector(heap)] || !t.heap)) {
                    const own_res_t *r = own_res_get((__bridge const void *)o);
                    if (!r || (!r->live && !r->ghost && !r->pins && !r->treg && r->alias_held <= 1))
                        st.standalone_bytes += b;
                }
            }
        }
        alias_del_batch(vk, nv);
        st.n = nv; st.serials = nk; *serials = ks; *nserials = nk;
    }
    free(vk); CFRelease(dead);
    return st;
}
uint32_t own_alias_trim_buf_locked(uint32_t idle_frames, uint32_t idle_subs, uint32_t max) {
    if (!g_alias_buf_n || !max) return 0;
    uint64_t frame = own_cur_frame(), sub = own_cur_sub();
    alias_key stack_ks[64], *ks = stack_ks;
    uint32_t n = 0, cap = 64;
    for (uint32_t i = 0; i < g_alias.cap && n < max; i++) {
        void *val = g_alias.vals[i]; if (!val) continue;
        const alias_key *k = (const alias_key *)(const void *)(g_alias.keys + (size_t)i * g_alias.klen);
        if (k->d.target != NVN_TEXTURE_TARGET_BUFFER) continue;
        const own_res_t *vr = own_res_get(val);
        if (vr && (vr->live || vr->ghost || vr->pins || vr->treg)) continue;
        if (alias_recent_window_subs_locked(k, frame, sub, idle_frames, idle_subs)) continue;
        if (n == cap) {
            uint32_t ncap = cap * 2;
            alias_key *nk = ks == stack_ks ? malloc(ncap * sizeof *nk) : realloc(ks, ncap * sizeof *nk);
            if (!nk) ODIE("the idle buffer textures");
            if (ks == stack_ks) memcpy(nk, stack_ks, n * sizeof *nk);
            ks = nk; cap = ncap;
        }
        ks[n++] = *k;
    }
    if (n) alias_del_batch(ks, n);
    if (ks != stack_ks) free(ks);
    return n;
}

// Immutable host program descriptors: NVN reads an NVNprogram at BindProgram, so the game may finalize, reuse or unmap its guest storage before submitting the command buffer
// (Xenoblade Chronicles 2 Switch 2 Edition, Torna). Keeping one never-freed host prog_t per initialization serial lets OP_BIND_PROGRAM carry immutable program identity in its
// existing 24-byte record: submit never rereads guest memory and address reuse never aliases a newer program onto an older recording.
// The read cache holds only pointers to initialized, never-freed slab entries, so a single acquire load on the recording hot path is lock-free and race-free.
enum { PROG_SLAB_N = 256, PROG_CACHE_N = 4096 };
typedef struct prog_slab { prog_t items[PROG_SLAB_N]; struct prog_slab *next; } prog_slab;
static prog_slab *g_prog_slabs;
static unsigned g_prog_slab_used = PROG_SLAB_N;
static nvn_hmap g_prog_desc = {.klen = 8};
static _Atomic uintptr_t g_prog_desc_cache[PROG_CACHE_N];
static os_unfair_lock g_prog_desc_lk = OS_UNFAIR_LOCK_INIT;
static const prog_t k_prog_empty = {.magic = MAGIC('P', 'R', 'O', 'G')};
static const prog_t k_prog_zero;
static inline unsigned prog_desc_slot(uint64_t serial) { return (unsigned)((serial * 0x9E3779B97F4A7C15ull) >> 52); }
static int prog_desc_equal(const prog_t *a, const prog_t *b) {
    if (a->magic != b->magic || a->nstage != b->nstage || a->depth != b->depth || a->serial != b->serial) return 0;
    for (size_t i = 0; i < sizeof a->sd / sizeof a->sd[0]; i++) {
        if (a->sd[i].data != b->sd[i].data || a->sd[i].control != b->sd[i].control) return 0;
    }
    return 1;
}
static prog_t *prog_slab_alloc_locked(const prog_t *src) {
    if (g_prog_slab_used >= PROG_SLAB_N) {
        prog_slab *s = calloc(1, sizeof *s);
        if (!s) ODIE("program descriptor slab allocation failed");
        s->next = g_prog_slabs; g_prog_slabs = s; g_prog_slab_used = 0;
    }
    prog_t *dst = &g_prog_slabs->items[g_prog_slab_used++];
    *dst = *src;
    return dst;
}
const prog_t *own_prog_record(const prog_t *p) {
    if (!p) return NULL;
    uint64_t ser = p->serial;
    if (!ser) {
        if (prog_desc_equal(p, &k_prog_empty)) return &k_prog_empty;
        if (prog_desc_equal(p, &k_prog_zero)) return &k_prog_zero;
        os_unfair_lock_lock(&g_prog_desc_lk);
        const prog_t *copy = prog_slab_alloc_locked(p);
        os_unfair_lock_unlock(&g_prog_desc_lk);
        return copy;
    }
    unsigned slot = prog_desc_slot(ser);
    const prog_t *cached = (const prog_t *)atomic_load_explicit(&g_prog_desc_cache[slot], memory_order_acquire);
    if (__builtin_expect(cached && cached->serial == ser && cached->nstage == p->nstage && cached->magic == p->magic, 1)) return cached;
    os_unfair_lock_lock(&g_prog_desc_lk);
    const prog_t *have = nvn_hm_get(&g_prog_desc, &ser);
    if (have) {
        if (prog_desc_equal(have, p)) {
            atomic_store_explicit(&g_prog_desc_cache[slot], (uintptr_t)have, memory_order_release);
            os_unfair_lock_unlock(&g_prog_desc_lk);
            return have;
        }
        // A caller mutated fields of a copied descriptor without minting a new serial (unit tests): keep its own immutable snapshot without displacing the canonical entry.
        const prog_t *copy = prog_slab_alloc_locked(p);
        os_unfair_lock_unlock(&g_prog_desc_lk);
        return copy;
    }
    prog_t *copy = prog_slab_alloc_locked(p);
    nvn_hm_put(&g_prog_desc, &ser, copy);
    atomic_store_explicit(&g_prog_desc_cache[slot], (uintptr_t)copy, memory_order_release);
    os_unfair_lock_unlock(&g_prog_desc_lk);
    return copy;
}
const prog_t *own_prog_find(uint64_t serial) {
    if (!serial) return NULL;
    unsigned slot = prog_desc_slot(serial);
    const prog_t *cached = (const prog_t *)atomic_load_explicit(&g_prog_desc_cache[slot], memory_order_acquire);
    if (cached && cached->serial == serial) return cached;
    os_unfair_lock_lock(&g_prog_desc_lk);
    const prog_t *have = nvn_hm_get(&g_prog_desc, &serial);
    os_unfair_lock_unlock(&g_prog_desc_lk);
    return have;
}

// A submitted descriptor and a queue binding hold the compiled program by its immutable initialization serial. Retaining it must not mint serial aliases:
// alias churn invalidates texture tables and changes composite-program keys
typedef struct { unsigned refs, retired; } prog_pin;
// The pins have a lock of their own: a streamed submission pins on the game's thread without the submission lock (nvn_queue.inc). Release and unpin still run under the
// submission lock, which serial_del needs; they decide under the pin lock and drop the serial after it. g_prog_retired remembers finalized serials so a command buffer
// submitted after nvnProgramFinalize still reconstructs the program on demand and drops its rebuilt g_by_serial entry once its last pin goes (with no timer or leak)
static nvn_hmap g_prog_pins = {.klen = 8};
static nvn_hmap g_prog_retired = {.klen = 8};
static _Atomic unsigned g_prog_retired_n;
static os_unfair_lock g_prog_pin_lk = OS_UNFAIR_LOCK_INIT;
static void prog_retired_clear_unpinned(uint64_t serial) {
    if (!atomic_load_explicit(&g_prog_retired_n, memory_order_relaxed)) return;
    os_unfair_lock_lock(&g_prog_pin_lk);
    if (!nvn_hm_get(&g_prog_pins, &serial) && nvn_hm_del(&g_prog_retired, &serial))
        atomic_fetch_sub_explicit(&g_prog_retired_n, 1, memory_order_relaxed);
    os_unfair_lock_unlock(&g_prog_pin_lk);
}
void mtl_prog_release(prog_t *p) {
    if (!p->serial) return;
    os_unfair_lock_lock(&g_prog_pin_lk);
    if (!nvn_hm_get(&g_prog_retired, &p->serial)) {
        nvn_hm_put(&g_prog_retired, &p->serial, (void *)1);
        atomic_fetch_add_explicit(&g_prog_retired_n, 1, memory_order_relaxed);
    }
    prog_pin *pin = nvn_hm_get(&g_prog_pins, &p->serial);
    if (pin) pin->retired = 1;
    os_unfair_lock_unlock(&g_prog_pin_lk);
    if (!pin) prog_serial_del(p->serial);
}
void mtl_prog_unpin(prog_t *p) {
    os_unfair_lock_lock(&g_prog_pin_lk);
    prog_pin *pin = nvn_hm_get(&g_prog_pins, &p->serial);
    if (!pin || --pin->refs) { os_unfair_lock_unlock(&g_prog_pin_lk); return; }
    nvn_hm_del(&g_prog_pins, &p->serial);
    os_unfair_lock_unlock(&g_prog_pin_lk);
    if (pin->retired) prog_serial_del(p->serial);
    free(pin);
}
void own_prog_pin(uint64_t serial) {
    os_unfair_lock_lock(&g_prog_pin_lk);
    prog_pin *pin = nvn_hm_get(&g_prog_pins, &serial);
    if (!pin) {
        pin = calloc(1, sizeof *pin); if (!pin) ODIE("program retention allocation failed");
        pin->retired = nvn_hm_get(&g_prog_retired, &serial) != NULL;
        nvn_hm_put(&g_prog_pins, &serial, pin);
    }
    pin->refs++;
    os_unfair_lock_unlock(&g_prog_pin_lk);
}

own_alias_unheld own_alias_unheld_locked(void) {
    own_alias_unheld s = {0}; uint64_t now = own_cur_sub();
    CFMutableSetRef sized = CFSetCreateMutable(NULL, 0, NULL);      // standalone/sparse textures counted
    CFMutableSetRef heaps = CFSetCreateMutable(NULL, 0, NULL);      // unique placement MTLHeaps counted
    CFMutableSetRef wr_heaps = CFSetCreateMutable(NULL, 0, NULL);   // unique placement MTLHeaps with >= 1 writable texture
    for (uint32_t i = 0; i < g_alias.cap; i++) {
        void *v = g_alias.vals[i]; id o = (__bridge id)v;
        if (!v || entry_holds(v) || tex_object_pinned(o) || treg_table_holds(v)) continue;
        s.entries++;
        alias_key k; memcpy(&k, g_alias.keys + (size_t)i * g_alias.klen, sizeof k);
        uintptr_t packed = (uintptr_t)nvn_hm_get(&g_alias_seen, &k);
        if (packed) {
            uint32_t idle = (uint32_t)now - alias_seen_sub(packed);
            if (idle < 0x80000000u && idle > s.oldest_idle) s.oldest_idle = idle;
        }
        if ([o respondsToSelector:@selector(buffer)] && ((id<MTLTexture>)o).buffer != nil) { s.buf_entries++; continue; }
        int is_sparse = [o respondsToSelector:@selector(isSparse)] && ((id<MTLTexture>)o).isSparse;
        id<MTLHeap> h = !is_sparse && [o respondsToSelector:@selector(heap)] ? ((id<MTLTexture>)o).heap : nil;
        int writable = [o respondsToSelector:@selector(usage)] && (((id<MTLTexture>)o).usage & (MTLTextureUsageRenderTarget | MTLTextureUsageShaderWrite));
        if (h) {
            s.heap_entries++;
            const void *hk = (__bridge const void *)h;
            uint64_t hb = h.allocatedSize ? h.allocatedSize : h.size;
            if (!CFSetContainsValue(heaps, hk)) {
                CFSetAddValue(heaps, hk);
                s.heaps++;
                s.bytes += hb;
                s.heap_bytes += hb;
            }
            if (writable && !CFSetContainsValue(wr_heaps, hk)) {
                CFSetAddValue(wr_heaps, hk);
                s.writable_bytes += hb;
            }
            continue;
        }
        if (is_sparse) s.sparse_entries++;
        else s.plain_entries++;
        if (CFSetContainsValue(sized, v) || ![o respondsToSelector:@selector(allocatedSize)]) continue;
        CFSetAddValue(sized, v);
        uint64_t b = ((id<MTLResource>)o).allocatedSize;
        s.bytes += b;
        if (is_sparse) s.sparse_bytes += b;
        else s.plain_bytes += b;
        if (writable) s.writable_bytes += b;
    }
    CFRelease(sized); CFRelease(heaps); CFRelease(wr_heaps);
    return s;
}
own_stats own_stats_locked(void) { return (own_stats){.live = g_by_serial.n, .live_cap = g_by_serial.cap, .ghost = g_ghost.n, .retire_wait = g_retire_wait_n, .ghost_puts = g_ghost_puts}; }
void own_each_locked(void (^fn)(uint64_t serial, id o, int ghost)) {
    const nvn_hmap *tables[] = {&g_by_serial, &g_ghost};
    for (int j = 0; j < 2; j++) for (uint32_t i = 0; i < tables[j]->cap; i++) {
        if (!tables[j]->vals[i]) continue;
        uint64_t k; memcpy(&k, tables[j]->keys + (size_t)i * 8, 8); fn(k, (__bridge id)tables[j]->vals[i], j);
    }
}
uint32_t own_drop_where_locked(int (^gone)(id o), void (^each)(uint64_t serial)) {
    uint32_t n = 0;
    for (int j = 0; j < 2; j++) {   // the keys first, then the deletes (a delete moves entries)
        nvn_hmap *t = j ? &g_ghost : &g_by_serial; uint64_t *ks = NULL; uint32_t nk = 0;
        for (uint32_t i = 0; i < t->cap; i++) {
            if (!t->vals[i] || !gone((__bridge id)t->vals[i])) continue;
            uint64_t *nks = realloc(ks, (nk + 1) * sizeof *ks); if (!nks) ODIE("the dropped serials"); ks = nks; memcpy(&ks[nk++], t->keys + (size_t)i * 8, 8);
        }
        for (uint32_t i = 0; i < nk; i++) { if (j) ghost_del_locked(ks[i], 0); else live_del_locked(ks[i]); if (each) each(ks[i]); }
        n += nk; free(ks);
    }
    return n;
}
void own_drop_object(id obj) {
    if (!obj) return;
    os_unfair_lock_lock(&g_smu);
    CFMutableSetRef gone = CFSetCreateMutable(NULL, 0, NULL);
    if (!gone) ODIE("the dropped texture set");
    CFSetAddValue(gone, (__bridge const void *)obj);
    uint64_t *sers = NULL; uint32_t nsers = 0;
    drop_entries_naming_locked(gone, 1, 1, &sers, &nsers);
    free(sers);
    CFRelease(gone);
    uint32_t n = 0; alias_key *ks = NULL;
    for (uint32_t i = 0; i < g_alias.cap; i++) {
        if (g_alias.vals[i] != (__bridge void *)obj) continue;
        alias_key *nk = realloc(ks, (n + 1) * sizeof *nk); if (!nk) ODIE("the dropped shared keys");
        ks = nk; memcpy(&ks[n++], g_alias.keys + (size_t)i * g_alias.klen, sizeof *ks);
    }
    int dropped_held_buf = 0;
    for (uint32_t j = 0; j < n; j++) {
        if (ks[j].d.target == NVN_TEXTURE_TARGET_BUFFER && treg_table_holds((__bridge const void *)obj)) dropped_held_buf = 1;
    }
    alias_del_batch(ks, n);
    if (dropped_held_buf) {
        int need_epoch = 0;
        uint32_t noted = treg_note_held_locked((__bridge const void *)obj, &need_epoch);
        if (need_epoch || !noted) own_epoch();
    }
    free(ks);
    os_unfair_lock_unlock(&g_smu);
}
static void expect_inc(CFMutableDictionaryRef want, const void *o) {
    CFDictionarySetValue(want, o, (const void *)((uintptr_t)CFDictionaryGetValue(want, o) + 1));
}
static void expect_one(CFMutableDictionaryRef want, id o) {   // o, each texture it is a view of, and any backing buffer, once more
    id last = nil;
    for (; o; o = [o respondsToSelector:@selector(parentTexture)] ? ((id<MTLTexture>)o).parentTexture : nil) {
        last = o;
        expect_inc(want, (__bridge const void *)o);
    }
    if (last && [last respondsToSelector:@selector(buffer)]) {
        id buf = ((id<MTLTexture>)last).buffer;
        if (buf) expect_inc(want, (__bridge const void *)buf);
    }
}
typedef struct { int field; const char *what; int ok; char *why; size_t n; } check_field_ctx;
static uint32_t res_field(const own_res_t *r, int field) {
    if (!r) return 0;
    switch (field) {
        case 0: return r->live;
        case 1: return r->ghost;
        case 2: return r->alias_held;
        case 3: return r->alias_direct;
        case 4: return r->pins;
        default: return r->direct;
    }
}
static void check_want_one(const void *k, const void *v, void *c) {
    check_field_ctx *x = c;
    if (!x->ok) return;
    const own_res_t *r = own_res_get(k);
    uint32_t have = res_field(r, x->field);
    uintptr_t want = (uintptr_t)v;
    if ((uintptr_t)have != want) {
        snprintf(x->why, x->n, "%s count of %#lx: %u, the tables say %lu", x->what, (unsigned long)(uintptr_t)k, have, (unsigned long)want);
        x->ok = 0;
    }
}
static int check_want_dict(const char *what, int field, CFMutableDictionaryRef want, char *why, size_t n) {
    check_field_ctx c = {field, what, 1, why, n};
    CFDictionaryApplyFunction(want, check_want_one, &c);
    return c.ok;
}
int own_check_locked(char *why, size_t n) {
    CFMutableDictionaryRef live = CFDictionaryCreateMutable(NULL, 0, NULL, NULL),
                           ghost = CFDictionaryCreateMutable(NULL, 0, NULL, NULL),
                           alias_held = CFDictionaryCreateMutable(NULL, 0, NULL, NULL),
                           alias_direct = CFDictionaryCreateMutable(NULL, 0, NULL, NULL),
                           pins = CFDictionaryCreateMutable(NULL, 0, NULL, NULL),
                           direct = CFDictionaryCreateMutable(NULL, 0, NULL, NULL);
    for (uint32_t i = 0; i < g_by_serial.cap; i++) if (g_by_serial.vals[i]) { expect_one(live, (__bridge id)g_by_serial.vals[i]); expect_inc(direct, g_by_serial.vals[i]); }
    for (uint32_t i = 0; i < g_tex_pins.cap; i++) { tex_pin *pin = g_tex_pins.vals[i]; if (pin && pin->object) { expect_one(live, (__bridge id)pin->object); expect_inc(pins, pin->object); expect_inc(direct, pin->object); } }
    for (uint32_t i = 0; i < g_ghost.cap; i++) if (g_ghost.vals[i]) { expect_one(ghost, (__bridge id)g_ghost.vals[i]); expect_inc(direct, g_ghost.vals[i]); }
    for (uint32_t i = 0; i < g_alias.cap; i++) if (g_alias.vals[i]) { expect_one(alias_held, (__bridge id)g_alias.vals[i]); expect_inc(alias_direct, g_alias.vals[i]); expect_inc(direct, g_alias.vals[i]); }
    int ok = check_want_dict("live", 0, live, why, n) && check_want_dict("ghost", 1, ghost, why, n) &&
             check_want_dict("alias_held", 2, alias_held, why, n) && check_want_dict("alias_direct", 3, alias_direct, why, n) &&
             check_want_dict("pins", 4, pins, why, n) && check_want_dict("direct", 5, direct, why, n);
    // Verify every entry in g_res_tbl matches the ground-truth counts, has no empty zombie record, and satisfies retire_obj / ghost_serials invariants
    uint64_t want_names = 0, have_names = 0;
    uint32_t have_retire = 0, have_ghost_sets = 0;
    for (uint32_t i = 0; ok && i < g_res_tbl.cap; i++) {
        const own_res_t *r = g_res_tbl.vals[i]; if (!r) continue;
        uintptr_t k; memcpy(&k, g_res_tbl.keys + (size_t)i * g_res_tbl.klen, sizeof k);
        const void *p = (const void *)k;
        if (!r->live && !r->ghost && !r->alias_held && !r->alias_direct && !r->pins && !r->direct && !r->treg && !r->treg_noser && !r->treg_ser1_n && !r->retire_obj && !r->ghost_serials && !r->treg_serials) {
            snprintf(why, n, "empty own_res_t zombie for %#lx", (unsigned long)k); ok = 0; break;
        }
        if ((r->treg_ser1_n != 0) != (r->treg_ser1 != 0) || (r->treg_ser1_n && r->treg_serials)) {
            snprintf(why, n, "treg inline serial state of %#lx inconsistent (ser1=%llu n=%u bag=%p)", (unsigned long)k, (unsigned long long)r->treg_ser1, r->treg_ser1_n, (void *)r->treg_serials); ok = 0; break;
        }
        uint32_t bag_n = r->treg_ser1_n + (r->treg_serials ? (uint32_t)CFBagGetCount(r->treg_serials) : 0);
        if (r->treg != r->treg_noser + bag_n) {
            snprintf(why, n, "treg count of %#lx: %u != noser %u + serials %u", (unsigned long)k, r->treg, r->treg_noser, bag_n); ok = 0; break;
        }
        if ((uintptr_t)r->live != (uintptr_t)CFDictionaryGetValue(live, p)) { snprintf(why, n, "live count of %#lx: %u, the tables say %lu", (unsigned long)k, r->live, (unsigned long)(uintptr_t)CFDictionaryGetValue(live, p)); ok = 0; break; }
        if ((uintptr_t)r->ghost != (uintptr_t)CFDictionaryGetValue(ghost, p)) { snprintf(why, n, "ghost count of %#lx: %u, the tables say %lu", (unsigned long)k, r->ghost, (unsigned long)(uintptr_t)CFDictionaryGetValue(ghost, p)); ok = 0; break; }
        if ((uintptr_t)r->alias_held != (uintptr_t)CFDictionaryGetValue(alias_held, p)) { snprintf(why, n, "alias_held count of %#lx: %u, the tables say %lu", (unsigned long)k, r->alias_held, (unsigned long)(uintptr_t)CFDictionaryGetValue(alias_held, p)); ok = 0; break; }
        if ((uintptr_t)r->alias_direct != (uintptr_t)CFDictionaryGetValue(alias_direct, p)) { snprintf(why, n, "alias_direct count of %#lx: %u, the tables say %lu", (unsigned long)k, r->alias_direct, (unsigned long)(uintptr_t)CFDictionaryGetValue(alias_direct, p)); ok = 0; break; }
        if ((uintptr_t)r->pins != (uintptr_t)CFDictionaryGetValue(pins, p)) { snprintf(why, n, "pins count of %#lx: %u, the tables say %lu", (unsigned long)k, r->pins, (unsigned long)(uintptr_t)CFDictionaryGetValue(pins, p)); ok = 0; break; }
        if ((uintptr_t)r->direct != (uintptr_t)CFDictionaryGetValue(direct, p)) { snprintf(why, n, "direct count of %#lx: %u, the tables say %lu", (unsigned long)k, r->direct, (unsigned long)(uintptr_t)CFDictionaryGetValue(direct, p)); ok = 0; break; }
        if (r->retire_obj) {
            have_retire++;
            if (!own_res_held(r)) { snprintf(why, n, "retired object %#lx waits with no owner hold", (unsigned long)k); ok = 0; break; }
            if (r->alias_direct) { snprintf(why, n, "retired object %#lx waits while directly in g_alias", (unsigned long)k); ok = 0; break; }
        }
        if (r->ghost_serials) {
            have_ghost_sets++;
            CFIndex m = CFSetGetCount(r->ghost_serials);
            if (!m) { snprintf(why, n, "ghost index: %#lx has an empty set of serials", (unsigned long)k); ok = 0; break; }
            have_names += (uint64_t)m;
        }
    }
    if (ok && have_retire != g_retire_wait_n) { snprintf(why, n, "retire_wait count %u, found %u", g_retire_wait_n, have_retire); ok = 0; }
    if (ok && have_ghost_sets != g_ghost_names_n) { snprintf(why, n, "ghost_names count %u, found %u", g_ghost_names_n, have_ghost_sets); ok = 0; }
    // The ghost table's index by object (own_res_t.ghost_serials): each entry is listed under its object and each texture that is a view of, and under nothing else
    for (uint32_t i = 0; ok && i < g_ghost.cap; i++) {
        if (!g_ghost.vals[i]) continue;
        uint64_t k; memcpy(&k, g_ghost.keys + (size_t)i * 8, 8);
        for (id x = (__bridge id)g_ghost.vals[i]; ok && x; x = view_parent(x)) {
            const own_res_t *r = own_res_get((__bridge const void *)x); want_names++;
            if (!r || !r->ghost_serials || !CFSetContainsValue(r->ghost_serials, (const void *)(uintptr_t)k)) { snprintf(why, n, "ghost index: serial %llu is not listed under %p", (unsigned long long)k, (__bridge const void *)x); ok = 0; }
        }
    }
    if (ok && have_names != want_names) { snprintf(why, n, "ghost index: %llu listings, the ghost table names %llu", (unsigned long long)have_names, (unsigned long long)want_names); ok = 0; }
    // Each ghost serial has one place in the list of use and each place a ghost serial (a place left behind would evict a later entry of the serial, one missing would keep its
    // entry for good), the list's links agree both ways, and its uses go from oldest to newest (ghost_trim stops at the first entry in use)
    uint32_t places = 0; const ghost_use *prev = NULL;
    for (const ghost_use *u = g_ghost_lru; ok && u; prev = u, u = u->next) {
        if (++places > g_ghost_use.n) { snprintf(why, n, "the ghost list is longer than its %u records (a cycle)", g_ghost_use.n); ok = 0; break; }
        if (u->prev != prev) { snprintf(why, n, "ghost list: serial %llu's back link is wrong", (unsigned long long)u->serial); ok = 0; }
        else if (nvn_hm_get(&g_ghost_use, &u->serial) != u) { snprintf(why, n, "ghost list: serial %llu's record is not the one its table names", (unsigned long long)u->serial); ok = 0; }
        else if (!nvn_hm_get(&g_ghost, &u->serial)) { snprintf(why, n, "ghost list: serial %llu has no ghost entry", (unsigned long long)u->serial); ok = 0; }
        else if (prev && (u->frame < prev->frame || u->sub < prev->sub)) { snprintf(why, n, "ghost list: serial %llu (frame %llu, submission %llu) used before the one ahead of it", (unsigned long long)u->serial, (unsigned long long)u->frame, (unsigned long long)u->sub); ok = 0; }
    }
    if (ok && prev != g_ghost_mru) { snprintf(why, n, "the ghost list does not end at its most recently used entry"); ok = 0; }
    if (ok && (places != g_ghost.n || g_ghost_use.n != g_ghost.n)) { snprintf(why, n, "%u places in the ghost list, %u records, %u ghost serials", places, g_ghost_use.n, g_ghost.n); ok = 0; }
    // The pool index: each indexed serial is a live texture object's and lies in its pool's set, and each set holds only serials indexed under that pool
    uint64_t in_sets = 0;
    for (uint32_t i = 0; ok && i < g_pool_tex.cap; i++) {
        CFSetRef set = g_pool_tex.vals[i]; if (!set) continue;
        uintptr_t pool; memcpy(&pool, g_pool_tex.keys + (size_t)i * g_pool_tex.klen, sizeof pool);
        CFIndex m = CFSetGetCount(set); in_sets += (uint64_t)m;
        if (!m) { snprintf(why, n, "pool %#lx has an empty set of live textures", (unsigned long)pool); ok = 0; break; }
        const void **vs = malloc((size_t)m * sizeof *vs); if (!vs) ODIE("the check's pool index"); CFSetGetValues(set, vs);
        for (CFIndex j = 0; ok && j < m; j++) {
            uint64_t serial = (uint64_t)(uintptr_t)vs[j];
            if ((uintptr_t)nvn_hm_get(&g_tex_pool, &serial) != pool) { snprintf(why, n, "serial %llu is in pool %#lx's set but indexed under another", (unsigned long long)serial, (unsigned long)pool); ok = 0; }
            else if (!nvn_hm_get(&g_tex_live, &serial)) { snprintf(why, n, "serial %llu is in pool %#lx's set but not live", (unsigned long long)serial, (unsigned long)pool); ok = 0; }
        }
        free(vs);
    }
    if (ok && in_sets != g_tex_pool.n) { snprintf(why, n, "%llu serials in the pools' sets, %u indexed", (unsigned long long)in_sets, g_tex_pool.n); ok = 0; }
    // The sharing table: each key lies in every cell its bytes reach and in no other, and a last lookup is kept for entries only
    uint64_t want_ents = 0;
    uint32_t want_bufs = 0;
    for (uint32_t i = 0; ok && i < g_alias.cap; i++) {
        if (!g_alias.vals[i]) continue;
        const alias_key *k = (const alias_key *)(const void *)(g_alias.keys + (size_t)i * g_alias.klen);
        if (k->d.target == NVN_TEXTURE_TARGET_BUFFER) want_bufs++;
        if (!own_shared_locked((__bridge id)g_alias.vals[i])) { snprintf(why, n, "shared texture %p (pool %#llx offset %#llx) has alias_direct == 0", g_alias.vals[i], (unsigned long long)k->pool, (unsigned long long)k->off); ok = 0; break; }
        { const nvn_hmap *pm = nvn_hm_get(&g_alias_pool, &k->pool);
          if (!pm || !nvn_hm_get(pm, k)) { snprintf(why, n, "shared entry (pool %#llx offset %#llx) is missing from the pool index", (unsigned long long)k->pool, (unsigned long long)k->off); ok = 0; break; } }
        nvn_texlayout L; nvn_tex_layout(&k->d, &L);
        int64_t end = k->off + (int64_t)L.size, c1 = (end > k->off ? end - 1 : k->off) >> ALIAS_CELL;
        for (int64_t c = k->off >> ALIAS_CELL; ok && c <= c1; c++) {
            uint64_t ck[2] = {k->pool, (uint64_t)c}; const alias_cell *v = nvn_hm_get(&g_alias_cells, ck); uint32_t j = 0;
            if (v) for (; j < v->n; j++) if (!memcmp(&v->e[j].k, k, sizeof *k)) break;
            if (!v || j == v->n) { snprintf(why, n, "shared entry (pool %#llx offset %#llx) is missing from cell %lld of the index", (unsigned long long)k->pool, (unsigned long long)k->off, (long long)c); ok = 0; }
            want_ents++;
        }
    }
    uint64_t ents = 0;
    for (uint32_t i = 0; ok && i < g_alias_cells.cap; i++) if (g_alias_cells.vals[i]) ents += ((const alias_cell *)g_alias_cells.vals[i])->n;
    if (ok && ents != want_ents) { snprintf(why, n, "%llu index entries for the %llu cells the shared entries reach", (unsigned long long)ents, (unsigned long long)want_ents); ok = 0; }
    if (ok && (want_bufs != g_alias_buf_n || want_bufs != atomic_load_explicit(&g_alias_buf_atomic, memory_order_relaxed))) {
        snprintf(why, n, "buffer-texture count %u (atomic %u), sharing table has %u", g_alias_buf_n, atomic_load_explicit(&g_alias_buf_atomic, memory_order_relaxed), want_bufs); ok = 0;
    }
    uint64_t pool_ents = 0;
    for (uint32_t i = 0; ok && i < g_alias_pool.cap; i++) {
        const nvn_hmap *pm = g_alias_pool.vals[i]; if (!pm) continue;
        if (!pm->n) { snprintf(why, n, "shared pool index has an empty pool map"); ok = 0; break; }
        pool_ents += pm->n;
    }
    if (ok && pool_ents != g_alias.n) { snprintf(why, n, "%llu entries in the shared pool index, %u in the sharing table", (unsigned long long)pool_ents, g_alias.n); ok = 0; }
    for (uint32_t i = 0; ok && i < g_alias_seen.cap; i++)
        if (g_alias_seen.vals[i] && !nvn_hm_get(&g_alias, g_alias_seen.keys + (size_t)i * g_alias_seen.klen)) { snprintf(why, n, "a last lookup kept for a key with no shared entry"); ok = 0; }
    CFRelease(live); CFRelease(ghost); CFRelease(alias_held); CFRelease(alias_direct); CFRelease(pins); CFRelease(direct);
    return ok;
}
