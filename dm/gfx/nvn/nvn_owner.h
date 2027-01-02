// The NVN resource owner and deferred-release queue (nvn_owner.m): what an NVN texture or program serial resolves to, which texture holds a storage's bytes (the sharing table),
// who holds each object, the change generation of all that, and GPU-fenced retirement / residency removal. Depends only on Layer 0 (nvn_device.h) and nvn_tex.h.
//
// Tables (all under g_smu but the program pins):
//   live    serial → object (MTLTexture, NvPkg, NvProg) of a live serial: serial_put / serial_del, and tex_put for a texture whose object is live or an external texture (2^62 and up)
//   ghost   serial → object of a finalized texture serial a replayed record or a retired registration still resolves (tex_put), with its last use (a lookup or a put: frame and
//           submission) in a list from least to most recently used. Past NGHOST entries, the least recently used goes once it is idle (unused for GHOST_IDLE frames or
//           GHOST_IDLE_SUBS submissions): on a put, and at each submission's commit (own_ghost_trim); an entry in use stays however many there are. A stale view's entry goes
//           with its place in the list (own_view_drop_stale)
//   tex live    serial → the texture object it was initialized in (mtl_tex_init until its finalize), which decides between live and ghost; and the live serials of each memory pool
//               (the pool recorded at initialization), whose entries the pool's Finalize ends (own_pool_finalize_locked)
//   tex pins    serial → a retained object a queued descriptor or saved binding still resolves after the serial's entries go (mtl_tex_pin / mtl_tex_unpin)
//   prog pins   serial → pins on a program a queued descriptor or saved binding holds: its release waits for the last unpin (under g_prog_pin_lk; release and unpin also hold
//               the submission lock, which serial_del needs). A streamed producer can pin without the submission lock.
//   sharing     alias_key (pool, offset, description) → the texture that holds those bytes (own_alias_*): NVN textures over the same storage with the same description are one
//               texture. Kept resident by the table; an entry goes when its pool is finalized (own_pool_finalize_locked), a new texture takes its bytes over (own_alias_publish)
//               or another texture drew over them and it has not been used since (own_alias_dead_locked). Pool finalize and dead-target eviction drop both live and
//               finalized (ghost) serial entries naming the texture; a takeover spares live entries and pins and drops finalized ghost entries naming the texture.
//               With it: an index by pool and 64 KB cell (the takeover's candidates, the image families' lookup), the frame and submission of each key's last lookup, and the set of its textures
//   waiting     retired objects an entry still holds (own_retire_locked), retained until the last entry lets them go
// Every live entry, texture pin, ghost entry, and sharing-table entry counts its object (and each parent of a view and any backing buffer) in one per-object ownership record
// (own_res_t in g_res_tbl), which also holds the object's pin count, sharing count, g_treg buffer-texture hold count, ghost-serial reverse index, and any pending retirement.
// own_check_locked verifies every field of every own_res_t against the tables, plus the ghost LRU list, the pool index, and the sharing table's spatial/pool/seen indexes.
//
// Lifetime of what a lookup returns: borrowed. The owner never releases an object it lets go: it hands it to the replay layer (own_hook_drop), which releases it once the submission in
// flight has completed (defer_obj_release / defer_obj_unref). So an object looked up while encoding stays valid at least until the submission it is encoded in completes. A caller that
// keeps one longer retains it (a strong reference).
//
// Retirement: GPU completion and eligibility are two conditions. Dropping one owner hold while another hold remains passes keep_resident=1 (defer_obj_unref); only the last hold
// reaching zero passes keep_resident=0 (defer_obj_release) once, avoiding spurious residency removals and duplicate drops. For external retirements (NvPkg, sparse run buffers, or
// parent textures outlived by child views), the replay layer's queue waits for the GPU fence, then asks own_retire_locked (no live, ghost, pin, sharing, or view hold remains). An
// object still held waits in its own_res_t record and is handed back once (own_hook_drop(o, 0)) when its last hold leaves. At quit nothing is drained.
//
// Generation: g_ser_gen counts every change of what a serial resolves to; own_note names the serial, own_epoch names none (every cache entry is checked again).
//
// Lock order: g_smu, then the replay layer's g_cpu_tex_mu; g_smu, then the notes' lock. nvn_mtl.m holds g_smu for its own tables beside these (the shared packaged textures
// g_pkg_share, the image descriptions), and calls the _locked functions under it.
#pragma once
#import <Foundation/Foundation.h>
#include <os/lock.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include "nvn_hmap.h"
#include "nvn_obj.h"
#import "nvn_device.h"
@protocol MTLTexture;

// Protocol adopted by composite wrapper objects (such as NvPkg) so Layer 1 ownership can enumerate owned sub-parts on pool finalization and mark retirement on last hold drop
// without reverse link hooks or knowledge of Layer 2 wrapper internals.
@protocol NvOwnComposite <NSObject>
@optional
- (void)nvnOwnAddParts:(void (^)(id part))add;
- (void)nvnOwnMarkRetired;
@end

// Tables from serial (or key) to a retained object
#ifdef __clang_analyzer__
void dm_analyzer_map_takes(CFTypeRef CF_CONSUMED ref);   // a declaration with no body: hands the reference to the map, which is what the map does (the analyzer cannot follow it into nvn_hmap)
#endif
static inline id hm_get_id(const nvn_hmap *m, const void *k) { return (__bridge id)nvn_hm_get(m, k); }
static inline void hm_put_id(nvn_hmap *m, const void *k, id o) {   // the map owns the reference CFBridgingRetain makes until the entry is replaced (released here) or removed (hm_del_id)
    CFTypeRef ref = CFBridgingRetain(o);
#ifdef __clang_analyzer__
    dm_analyzer_map_takes(ref);
#endif
    void *old = nvn_hm_put(m, k, (void *)ref); if (old) CFRelease(old);
}
static inline void hm_del_id(nvn_hmap *m, const void *k) { void *old = nvn_hm_del(m, k); if (old) CFRelease(old); }

extern os_unfair_lock g_smu;
enum { NGHOST = 512,             // ghost entries kept once idle
       GHOST_IDLE = 16,          // frames without a use that make a ghost entry idle (frames: a game makes many submissions a frame, Ocarina of Time about 25)
       GHOST_IDLE_SUBS = 1024,   // or submissions without one, so a stretch with no present (the frame stands still) does not keep every entry
       GHOST_TRIM = 32 };        // idle entries evicted at most per commit (each one a note: well under SER_LOG)

// ---- What the replay layer calls

// Lookups (borrowed, see above)
const void *own_live_ref(uint64_t k);       // the live entry
const void *own_resolve_ref(uint64_t k);    // live, then ghost (a use of the ghost entry), then a texture pin
const void *own_peek_ref(uint64_t k);       // live, then ghost (no use stamp), then a texture pin
const void *own_peek_ref_locked(uint64_t k);   // same; caller holds g_smu
const void *own_ghost_ref_locked(uint64_t k);   // the ghost entry alone (no use stamp); caller holds g_smu
void own_ghost_each_locked(void (^fn)(uint64_t serial, id o));   // every ghost entry; caller holds g_smu
static inline id serial_get(uint64_t k) { return (__bridge id)own_live_ref(k); }
static inline id tex_get(uint64_t k) { return (__bridge id)own_resolve_ref(k); }

// Changes (each takes g_smu)
void serial_put(uint64_t k, id o);        // a live serial's object; the one it replaces is dropped (notes g_ser_gen and g_prog_ser_gen)
void serial_del(uint64_t k);              // a live serial's entry goes (a finalize); a ghost entry of the serial stays, as a replayed record may still resolve it
void tex_serial_del(uint64_t k);          // a live texture serial's entry goes (mtl_tex_release): moves into g_ghost and emits own_note_retire without bumping g_prog_ser_gen or g_ser_live_gen
void prog_serial_put(uint64_t k, id o);   // a live program serial's object (NvProg): updates g_prog_ser_gen without disturbing texture caches (g_ser_gen)
void prog_serial_del(uint64_t k);         // a live program serial's entry goes: updates g_prog_ser_gen without disturbing texture caches (g_ser_gen)
id own_ext_take(uint64_t k);         // an external texture's live entry (2^62 and up) goes and its object comes back to the caller, unretired (nil: none)
void tex_put(uint64_t k, id o);      // a texture serial's object: live table for a live texture object or an external texture, else the ghost table (its use stamped)
void own_ghost_trim(void);           // a submission's commit: idle ghost entries past NGHOST go, GHOST_TRIM at most
int own_ghost_any(void);             // lock-free hint: whether g_ghost currently holds any entries
int own_ghost_over_cap(void);        // lock-free hint: whether g_ghost currently exceeds NGHOST
void own_ghost_touch_batch(const uint64_t *serials, size_t n);   // refresh ghost LRU use for any of serials[0..n) present in g_ghost (takes g_smu once)

// The sharing table. A key's padding is zero (it is hashed): build one with memset or a zeroed initializer, and change a copy's fields
typedef struct { uint64_t pool; int64_t off; nvn_texdesc d; } alias_key;
enum { ALIAS_CELL = 16,          // the index's cells: 64 KB of a pool
       ALIAS_IDLE = 8,           // frames without a lookup that make a shared entry idle to a takeover (frames: a game makes many submissions a frame, Ocarina of Time about 25)
       ALIAS_IDLE_SUBS = 512,    // or submissions without one, so a stretch with no present (the frame stands still) still lets a takeover reclaim scratch storage
       ALIAS_BUF_IDLE = 180,     // frames without a lookup before an unheld buffer texture is pruned (~3 s at 60 fps, ~6 s at 30 fps)
       ALIAS_BUF_IDLE_SUBS = 4096, // or submissions without one when the frame stands still
       ALIAS_BUF_TRIM = 4096 };  // unheld idle buffer textures pruned at most per periodic pass
// Resolution: each takes g_smu, and a texture it publishes under a serial is published in the same hold as the lookup or the check (borrowed, as a serial lookup)
id own_alias_take(uint64_t serial, const alias_key *k);                 // k's shared texture, marked looked up and published under serial (tex_put); nil (nothing changed) when k has none
id own_alias_publish(uint64_t serial, const alias_key *k, id o);        // registration: o takes k's bytes over (the entries of the pool it overlaps under another description go, unless a
                                                                        // live entry or a pin holds them or a lookup found them lately), goes in under k and is published under serial.
                                                                        // → what serial resolves to now: o, or the texture another thread registered under k first (o is then the caller's to retire)
id own_alias_take_retired(const alias_key *k);                          // k's shared texture, marked looked up without a g_ghost entry (retired buffer textures live in g_alias alone)
id own_alias_publish_retired(const alias_key *k, id o);                 // same as own_alias_publish without a g_ghost entry (retired buffer textures live in g_alias alone)
uint32_t own_alias_take_over_range(const void *pool, int64_t lo, int64_t hi);   // evict idle unheld shared textures in pool overlapping [lo, hi) (e.g. overwritten by an NvPkg CPU upload)
int own_alias_touch_serial_locked(uint64_t serial, const alias_key *k, const uint8_t *twins);   // refresh g_alias_seen for k (or a twin) when live serial names it or a view of it (caller holds g_smu)
void own_treg_hold(const void *obj, int delta);                         // refcount of active g_treg buffer-texture roots (updates own_res_t under g_smu; safe under g_rmu)
void own_treg_hold_serial(const void *obj, int delta, uint64_t serial); // same, also tracking the descriptor's serial so own_upgrade/own_drop_object emit targeted notes instead of own_epoch()
id own_alias_peek(const alias_key *k);                                  // k's shared texture (not marked looked up)
int own_alias_has_any(const alias_key *k, const uint8_t *twins);        // whether k or any of its sRGB/linear twin formats (up to 4, zero-terminated) has a shared texture
int own_alias_has_any_locked(const alias_key *k, const uint8_t *twins); // same; caller holds g_smu
int own_alias_overlaps(const alias_key *k);                             // whether another description in the sharing table overlaps k's byte range in k->pool (uses g_alias_cells)
int own_alias_overlaps_locked(const alias_key *k);                      // same; caller holds g_smu
// sRGB / linear views of a shared texture (tex_mtl_'s twins). A view is valid while its parent is in the sharing table or it or its parent is pinned; each decision is taken in the
// same hold of g_smu as the entry it changes (docs/reference/nvn-objects.md, A finalized twin view left in the ghost ring)
int own_view_put(uint64_t k, const alias_key *pk, id<MTLTexture> view);   // tex_put of the view only while its parent is pk's shared texture (pk marked looked up): 1 published, 0 nothing changed
int own_view_drop_stale(uint64_t k, id view);        // a view no longer valid: 1, and k's live entry, or with none its ghost entry (and its place in the list), goes if it still names the view; 0 valid
void own_view_mark_direct(id view);                  // mark a view owned outside g_alias (e.g. NvPkg twin handed over by cpu_unc_drop) so own_view_drop_stale leaves it alone
int own_view_is_direct(id view);
// An upgrade (a texture made again with more usage, or a sparse buffer-backed texture refreshed): every name of `from`, the serial tables, the pins and the sharing table, moves to `to`
// in place, emitting targeted serial notes for every affected live/ghost serial and registered buffer-texture serial (falling back to own_epoch() only if an untracked serial-0 buffer
// holds `from`); then `put` (when not nil) is published under serial unless the rename already named it there (an sRGB / linear twin passes its view made again on `to`). One hold of g_smu. → whether serial was one of from's names
int own_upgrade(id from, id to, uint64_t serial, id put);
void own_drop_object(id obj);   // drops every live/ghost serial entry naming obj (or views of it) and every sharing-table entry naming obj (unmapped sparse buffer-backed texture)
// Shared textures another one drew over (nvn_mtl.m's tu_pass, nvn_owner.m says why). The replay layer keeps two stamps of a texture it covers, in its own clock (0: none)
typedef struct {
    uint32_t use, wr;   // its last use (a read or a write) and its last write by the GPU
    const void *shared_storage;   // identity of a leased allocation shared by several texture descriptions, or NULL
    uint8_t unheld_only;          // 1: evict only when unheld by live serials or treg roots (non-COMPRESSIBLE / sparse_gpu_make / bindless ShaderWrite); 0: may evict held (COMPRESSIBLE)
} own_use;
typedef int (*own_use_fn)(id o, own_use *u);    // o's stamps: 1; 0 for a texture the release does not cover (it is never released, and its writes count for nothing)
typedef struct { uint32_t n, serials, pinned; uint64_t bytes, standalone_bytes; } own_dead_stats;   // released, serial entries (live and ghost) they took with them, candidates a pin kept; logical texture bytes and standalone (non-heap/non-buffer) backing bytes retired on last owner drop
// Each entry use_of covers whose last use is `idle` or more before `now`, that no lookup found in the last `alias_idle` frames (or ALIAS_IDLE_SUBS submissions) and no pin holds, and whose bytes another
// covered entry of its pool with independent backing wrote after that last use, goes, max of them at most: from every serial entry that names it or a view of it (each a note), then from the sharing table
// (retired). use_of is asked of every non-buffer entry. *serials (malloc'ed, the caller frees it; NULL when none) lists the serials whose entries went, *nserials of them. Caller holds g_smu
own_dead_stats own_alias_dead_locked(uint32_t now, uint32_t idle, uint32_t alias_idle, own_use_fn use_of, uint32_t max, uint64_t **serials, uint32_t *nserials);
int own_alias_buf_any(void);   // lock-free hint: whether g_alias currently holds any NVN_TEXTURE_TARGET_BUFFER entries
// Unheld buffer-texture views (not held by live/ghost serials, pins, or g_treg) idle for at least idle_frames frames or idle_subs submissions leave g_alias (up to max per call),
// bounding g_alias, g_alias_cells, and MTLResidencySet across long sessions without serial-epoch churn. Caller holds g_smu. → how many went
uint32_t own_alias_trim_buf_locked(uint32_t idle_frames, uint32_t idle_subs, uint32_t max);
// Caller holds g_smu
// A pool's Finalize: its sharing-table entries go (retired, own_hook_drop; callers mark the pool's g_treg descriptors gone via treg_finalize_pool), so do the entries of its live
// texture objects, whatever they hold, and every serial entry, live or ghost, that names one of those textures, one of `also` (may be NULL) or a part of one (own_hook_parts), or a
// view of one (each a note; own_note(0) when sharing entries went with no serial notes). → how many sharing-table entries
uint32_t own_pool_finalize_locked(const void *pool, CFSetRef also);
// A sparse virtual pool's unmap or overwrite of [lo, hi): overlapping sharing-table entries go (sparing live/pinned NVN_TEXTURE_FLAGS_SPARSE textures), along with every live or
// ghost serial entry naming them. *serials (malloc'ed, caller frees; NULL when none) lists dropped serials. When dropped_held_buf is non-NULL, reports whether any dropped
// TARGET_BUFFER had an active g_treg hold instead of emitting own_epoch(), so the caller can drop those views and emit targeted notes under g_rmu. Caller holds g_smu. → how many sharing-table entries
uint32_t own_pool_unmap_range_locked(const void *pool, int64_t lo, int64_t hi, uint64_t **serials, uint32_t *nserials, int *dropped_held_buf);
void own_alias_at_locked(const void *pool, int64_t off, void (^fn)(const alias_key *k, id o));   // the entries that start at off in the pool (its cell of the index)
void own_alias_each_locked(void (^fn)(const alias_key *k, id o));
typedef struct { uint32_t n, cap, cells; uint64_t evicted, taken, pool_entries, looks; } own_alias_stats;   // entries, capacity, index cells, evicted with pools / on takeover in total, serial entries that went with their pools, entries takeovers looked at
own_alias_stats own_alias_stats_locked(void);
// The entries only the sharing table keeps: no live or finalized serial, view or pin holds their texture (entry_holds, tex_object_pinned). Bytes count each backing once
// (buffer-backed views take 0 extra bytes, heap-placed textures count each unique MTLHeap once, standalone/sparse textures count allocatedSize once); writable_bytes is the part
// made to be drawn into or written by shaders, whose content the pool may not have; oldest_idle is the longest any of them has gone without a lookup, in submissions (issue #2629).
typedef struct {
    uint32_t entries, heaps, heap_entries, sparse_entries, plain_entries, buf_entries;
    uint64_t bytes, writable_bytes, heap_bytes, sparse_bytes, plain_bytes, oldest_idle;
} own_alias_unheld;
own_alias_unheld own_alias_unheld_locked(void);

// Retirement eligibility (see above). Caller holds g_smu
int own_retire_locked(id o);    // a retired resource whose fence has passed: 1, it may leave the residency set; 0, an entry holds it: the owner keeps it (the caller drops only its reference)
int own_keeps_locked(id o);     // o stays resident whatever its entries do: pinned or shared
int own_object_free(id o);      // takes g_smu: no entry, pin or view's entry holds o (the replay layer may write it over: a package's spare texture)
int own_holds_locked(const void *o);   // an entry, a pin or the sharing table holds the object at o (or a view of it); by address alone. Caller holds g_smu
// The objects that left their last holder (entry, pin, view's entry or the sharing table) since the last take, for the replay layer's texture view cache, which keeps views of an
// object while the owner holds it (vc_commit). An object may be listed again or held again since: the caller checks own_holds_locked. → 1 when more went than the list holds (the
// caller checks all it keeps); *n the count, *list valid while g_smu stays held. Caller holds g_smu
int own_gone_take_locked(const void *const **list, unsigned *n);

// Live texture objects. Caller holds g_smu
void own_tex_live_put_locked(const tex_t *t);   // mtl_tex_init
int own_tex_live_locked(uint64_t serial);
int own_tex_live(uint64_t serial);
int own_tex_end_locked(tex_t *t);   // a finalize: -1 when t is a copy and the object the texture was initialized in still holds it (nothing ends), else whether it was live (it is not now)

// Program pins (takes its own lock); mtl_prog_release and mtl_prog_unpin (nvn_obj.h) also require the submission lock
void own_prog_pin(uint64_t serial);

// The change generations. g_ser_gen counts every texture-serial change (including concurrent texture finalizations via own_note_retire);
// g_ser_live_gen counts only live storage/object changes (creations, upgrades, re-uploads, evictions, pool finalizations) that an in-flight
// submission must observe immediately; g_prog_ser_gen counts program-serial changes (prog_serial_put/del and generic serial_put/del).
// All three are read directly (atomic loads on the hot paths); only the owner's functions change them
enum { SER_LOG = 32768, OWN_NOTE_GHOST_EVICT = 1u << 0 };   // notes kept by generation: a cache further behind rebuilds whole
extern _Atomic uint64_t g_ser_gen;
extern _Atomic uint64_t g_ser_live_gen;
extern _Atomic uint64_t g_prog_ser_gen;
void own_note(uint64_t serial);                                  // what serial stands for changed (the replay layer: a packaged texture's upload replaced); +1 (bumps g_ser_gen and g_ser_live_gen)
void own_note_retire(uint64_t serial);                           // a texture object retired (mtl_tex_release / treg_retire_serial): +1 g_ser_gen without bumping g_ser_live_gen
void own_epoch(void);                                            // a change no one serial names (an upload lost); +1 (bumps g_ser_gen and g_ser_live_gen)
uint64_t own_self_notes(void);                                   // how many g_ser_gen bumps (own_note / own_epoch) the calling thread has emitted
int own_note_at(uint64_t gen, uint64_t *serial);                 // the serial noted at generation gen (0 for a change that touches no one serial's texture, a takeover): 1; 0 when that
                                                                 // change made no note (own_epoch) or the log has been overwritten since: the reader rebuilds whole
int own_note_info_at(uint64_t gen, uint64_t *serial, uint8_t *flags);   // own_note_at plus note flags (OWN_NOTE_GHOST_EVICT when ghost_trim evicted an idle ghost entry)

// The tables' sizes, and every object they hold (live entries first, then ghost ones). Caller holds g_smu
typedef struct { uint32_t live, live_cap, ghost, retire_wait; uint64_t ghost_puts; } own_stats;
own_stats own_stats_locked(void);
void own_each_locked(void (^fn)(uint64_t serial, id o, int ghost));
// Every entry, live or ghost, whose object gone() names goes (each serial noted, its ring slot freed, its object dropped as serial_del drops it); each(serial) is told of
// each. The replay layer's eviction of idle uploaded textures (nvn_mtl.m pkg_evict_idle). → how many went
uint32_t own_drop_where_locked(int (^gone)(id o), void (^each)(uint64_t serial));

// ---- Deferred release and retirement policy seams (Layer 1 -> Layer 0)
@interface NvDeferredRelease : NSObject { @public id object; uint64_t fence; int keep_resident; } @end
extern NSMutableArray<NvDeferredRelease *> *g_deferred;
extern pthread_mutex_t g_deferred_mu;

typedef void (*own_drop_fn_t)(id o, int keep_resident);
typedef uint64_t (*defer_fence_fn_t)(void);
typedef void (*defer_post_drain_fn_t)(void);
void own_set_drop_hook(own_drop_fn_t fn);             // test seam (t_serial_owner): NULL uses defer_obj_at(..., defer_fence_now())
void defer_set_fence_fn(defer_fence_fn_t fn);         // replay policy hook: default returns g_fence + 1 (nested dealloc always inherits t_defer_fence)
void defer_set_post_drain_fn(defer_post_drain_fn_t fn); // post-drain hook (gsb_tmp_drain)

uint64_t defer_fence_now(void);
void defer_obj_at(id obj, int keep_resident, uint64_t fence);
void defer_objs_at(void *const *objs, size_t n, int keep_resident, uint64_t fence);
void defer_obj_release(id obj);
void defer_obj_unref(id obj);
int defer_drain(void);
void defer_drain_wait(void);
void defer_drain_buffers(CFSetRef bufs);
void defer_kick(void);
void defer_idle_commit(void);

// Second mapping of a texture buffer's 2D rows (nvn_rows_alias): tracks its source pool buffer for defer_drain_buffers and keeps MTL4VisibilityOptionResourceAlias active.
void rows_alias_attach(id<MTLBuffer> ab, id<MTLBuffer> src);
id<MTLBuffer> rows_alias_src(id o);
id<MTLBuffer> tex_root_buf(id o);

// ---- Queries and seams for the tests (t_serial_owner links the owner alone; the replay layer does not call these). Caller holds g_smu
const void *own_live_ref_locked(uint64_t k);
int serial_table_holds(const void *o);   // a live entry or a texture pin holds o (or a view of it)
int entry_holds(const void *o);          // that, or a ghost entry
int tex_object_pinned(id o);
int own_shared_locked(id o);             // the sharing table holds o
id own_alias_get_locked(const alias_key *k);
int own_rename_locked(id from, id to, uint64_t serial);                // own_upgrade's rename alone (no epoch). → whether `serial` was one of from's names
void own_alias_put_locked(const alias_key *k, id o, uint64_t seen);   // o under k, retiring an entry it replaces; seen: the submission of its last lookup (0: none)
int own_alias_del_locked(const alias_key *k);                          // 1 when k had an entry (retired), 0
uint32_t own_alias_take_over_locked(const alias_key *k);               // the takeover alone. → how many went
int own_check_locked(char *why, size_t n);   // the invariants: 1, or 0 with the first difference in why
