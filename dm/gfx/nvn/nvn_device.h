// Layer 0: Metal device, queues, residency sets, commit feedback wrappers, and slow-commit diagnostics (nvn_device.m).
// Pure Metal infrastructure: depends only on Metal/Foundation/POSIX and dm.h (no nvn_owner, memory pools, shaders, pipelines, or replay state).
// Lock order: g_res_commit_mu -> g_res_mu (never take g_res_commit_mu while holding g_res_mu).
#pragma once
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <os/lock.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>

// Shared RED_ONCE deduplication counter table across all NVN Metal layers (one past the highest key).
extern _Atomic int g_red_once[210];

// ---- Device and queues ----

extern id<MTLDevice> g_dev;
extern id<MTLCommandQueue> g_q;
extern id<MTL4CommandQueue> g_q4;
extern dispatch_queue_t g_feedback_q;
extern char g_feedback_key;
extern _Atomic int g_classic_ok;   // mtl_device_classic permits classic fallback while initialization is in progress
extern int g_classic;              // device has no Metal 4 and only the classic part started

// Submission and frame timeline counters (Layer 0 primitives: updated by replay, read by Layers 1-4)
extern _Atomic uint64_t g_fence;       // highest committed fence value (incremented exclusively by the submit thread)
extern _Atomic uint64_t g_done;        // GPU complete and all CPU-visible effects through this fence published
extern _Atomic uint64_t g_sub_open;    // open submission's fence, 0 with none open
extern _Atomic uint64_t g_cur_frame;   // frame being replayed (presents so far)

// Test seam for overriding MTLCreateSystemDefaultDevice() during initialization (t_mtl_init.m, t_device.m).
typedef id<MTLDevice> (*nvn_device_factory_fn)(void);
void nvn_device_set_factory(nvn_device_factory_fn fn);

// Creates g_dev, g_q, and (when Metal 4 is supported) g_res, g_tmp_res, g_snap_res, g_feedback_q, and g_q4.
// Returns 1 when Metal 4 initialized, or 0 when classic fallback was permitted (g_classic = 1). Aborts on fatal mismatch.
int nvn_device_init_core(void);

// ---- Commit feedback wrappers and slow-commit diagnostics ----

// A main command buffer's commit feedback, kept as blocks so several merged submissions can share one commit (nvn_rec.h).
@interface DmCommitFB : NSObject { @public NSMutableArray *blocks; uint64_t gpu_tag; }
- (void)addFeedbackHandler:(void (^)(id<MTL4CommitFeedback>))b;
@end

// Per-submission slice of a merged commit's feedback (start/end GPU time and error).
@interface DmPartFB : NSObject { @public double t0, t1; NSError *err; }
@end

MTL4CommitOptions *commit_opts(DmCommitFB *fb);

extern uint64_t g_slow_commit_ns;
extern _Atomic uint64_t g_slow_res_commits, g_slow_queue_commits;

static inline int on_feedback_q(void) { return dispatch_get_specific(&g_feedback_key) != NULL; }
uint64_t commit_now(void);
uint64_t slow_commit_log_number(_Atomic uint64_t *count);
void commit_thread_name(char *th, size_t n);
void q4_commit_slow(uint64_t dt, const char *site);

static inline uint64_t q4_commit_elapsed(const id<MTL4CommandBuffer> *buffers, NSUInteger count, MTL4CommitOptions *options) {
    uint64_t t0 = commit_now();
    if (options) [g_q4 commit:buffers count:count options:options];
    else [g_q4 commit:buffers count:count];
    return commit_now() - t0;
}

// ---- Residency primitives and aliasing visibility ----

extern id<MTLResidencySet> g_res, g_tmp_res, g_snap_res;
extern os_unfair_lock g_res_mu;          // dedicated lock for residency queues/tables (never taken around commits)
extern os_unfair_lock g_res_commit_mu;   // taken before g_res_mu, never inside it
extern NSHashTable *g_res_objects, *g_tmp_res_objects;
extern _Atomic uint64_t g_res_alloc_bytes, g_tmp_res_alloc_bytes, g_snap_res_alloc_bytes;
extern uint64_t g_rs_commits, g_fwire_n;

extern _Atomic unsigned g_image_heap_n, g_image_heap_comp_n, g_big_n, g_pair_n, g_sparse_n, g_rows_alias_n;
static inline MTL4VisibilityOptions resource_vis(void) {
    return MTL4VisibilityOptionDevice | (g_image_heap_n || g_big_n || g_pair_n || g_sparse_n || g_rows_alias_n ? MTL4VisibilityOptionResourceAlias : 0);
}
void mtl_sparse_alias_delta(int delta);

static inline uint64_t res_alloc_bytes_without_snapshots(void) {
    return atomic_load_explicit(&g_res_alloc_bytes, memory_order_relaxed)
         + atomic_load_explicit(&g_tmp_res_alloc_bytes, memory_order_relaxed);
}
static inline uint64_t res_alloc_bytes_total(void) {
    return res_alloc_bytes_without_snapshots() + atomic_load_explicit(&g_snap_res_alloc_bytes, memory_order_relaxed);
}
void snap_res_note(char *buf, size_t n);

enum { RS_SITES = 16 };
uint64_t res_bytes(id<MTLAllocation> o);
int res_has_locked(id<MTLAllocation> r);
void res_name(id cb, id<MTLResidencySet> also);
void res_add_at(id<MTLAllocation> allocation, const char *file, int line);
void tmp_res_add_at(id<MTLAllocation> allocation, const char *file, int line);
#define res_add(r) res_add_at((r), __FILE__, __LINE__)
#define tmp_res_add(r) tmp_res_add_at((r), __FILE__, __LINE__)
void res_remove(id<MTLAllocation> r);
void res_commit_retiring(NSArray<id<MTLAllocation>> *staging);
void res_commit(void);
void snap_res_add_many(__unsafe_unretained id<MTLAllocation> const *objs, int n);
void snap_res_add(id<MTLAllocation> o);
void snap_res_remove_many(NSArray<id<MTLAllocation>> *objs);
int res_pending(void);
void mtl_res_stats(char *out, size_t n);

// Working-set and residency-budget thresholds
int small_working_set(uint64_t working_set);
int res_budget_pressure(uint64_t res_bytes_used, uint64_t working_set);

// DM_RES_CHECK=1 diagnostics (caller supplies the fence value to keep Layer 0 independent of replay timeline)
extern int g_res_check_on;
extern NSMapTable *g_res_last_use;
extern uint64_t g_res_late;
extern int g_res_missing;
void res_use_note_at(id o, uint64_t fence, const char *what);
void res_check_at(id r, uint64_t fence, const char *what, int reg);
