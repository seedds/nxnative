// Shared atomic residency & anti-double-eviction state for uploaded textures (NvPkg & TEX_META_INIT_FILL).
// Enforces the invariant that at every quiescent state (!(state & PKG_RES_BUSY)), at least one of
// PKG_RES_GUEST_RESIDENT or PKG_RES_GPU_RESIDENT is set, and PKG_RES_GUEST_PUNCHED vs PKG_RES_GPU_VOLATILE
// are strictly mutually exclusive.
#pragma once
#include <CoreFoundation/CoreFoundation.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "nvn_tex.h"

#ifdef __cplusplus
extern "C" {
#endif

enum {
    PKG_RES_GUEST_RESIDENT = 1u << 0, // Guest pages hold valid swizzled texture bytes
    PKG_RES_GPU_RESIDENT   = 1u << 1, // Retained MTLTexture holds valid GPU pixels
    PKG_RES_GUEST_PUNCHED  = 1u << 2, // Interior exclusive guest pages PROT_NONE + reclaimed
    PKG_RES_GPU_VOLATILE   = 1u << 3, // MTLTexture marked MTLPurgeableStateVolatile
    PKG_RES_BUSY           = 1u << 4, // Transition lock (punch / resurrect / purgeable swap)
    PKG_RES_PERMANENT      = 1u << 5, // Non-evictable (sparse, shared-page overlap, movie, dshare, pool_buf, lossy swizzle)
};

typedef struct nvn_pkg_res {
    _Atomic uint32_t state;     // Bitmask of PKG_RES_*
    uint64_t  uid;              // Monotonic registration ID (prevents ABA in swz_cache without retaining MTLTexture)
    uintptr_t punch_lo;         // 16 KiB-aligned interior exclusive start
    uintptr_t punch_hi;         // 16 KiB-aligned interior exclusive end
    uintptr_t pkg_base;         // Full texture guest mem start
    size_t    pkg_size;         // Full texture guest size
    uint64_t  up_gen;           // Upload batch generation (must drain g_up_pending / up_wait_zero & check up_lost_take before punch or GPU readback!)
    uint64_t  last_use_fence;   // GPU submit fence where tex was last bound (Volatile requires last_use_fence <= g_done)
    void     *tex_meta;         // Heap-allocated nvn_texdesc + layout snapshot for nvn_swizzle
    const void *tex_cf;         // CFRetained CFTypeRef to id<MTLTexture> (NEVER a raw NvPkg* cookie — prevents -[NvPkg dealloc] UAF!)
} nvn_pkg_res_t;

typedef struct nvn_pkg_res_meta {
    nvn_texdesc d;
    nvn_texlayout L;
} nvn_pkg_res_meta_t;

// Registry lifecycle under leaf mutex g_pkg_res_mu (never nested inside g_slot_mu, g_rmu, g_smu, g_res_mu, or g_res_commit_mu).
nvn_pkg_res_t *nvn_pkg_res_register(uintptr_t pkg_base, size_t pkg_size, uint64_t up_gen,
                                    CFTypeRef tex_cf, const nvn_pkg_res_meta_t *meta, uint32_t extra_flags);
void nvn_pkg_res_unregister(nvn_pkg_res_t *res);
void nvn_pkg_res_detach_range(uintptr_t lo, uintptr_t hi);

// Lookup & refcounting for fault resurrection worker (retains slot; caller must call nvn_pkg_res_release).
nvn_pkg_res_t *nvn_pkg_res_find_and_retain(uintptr_t page_addr);
void nvn_pkg_res_retain(nvn_pkg_res_t *res);
void nvn_pkg_res_release(nvn_pkg_res_t *res);

// Metadata & permanent marking.
void nvn_pkg_res_mark_permanent(nvn_pkg_res_t *res);
void nvn_pkg_res_mark_permanent_range(uintptr_t lo, uintptr_t hi);
void nvn_pkg_res_update_tex(nvn_pkg_res_t *res, CFTypeRef new_tex_cf, uint64_t up_gen, const nvn_pkg_res_meta_t *meta);
void nvn_pkg_res_note_use(nvn_pkg_res_t *res, uint64_t fence);

// Lock-free CAS state transitions.
bool nvn_pkg_res_try_begin_punch(nvn_pkg_res_t *res);
void nvn_pkg_res_commit_punch(nvn_pkg_res_t *res, uint32_t punched_pages);
void nvn_pkg_res_abort_punch(nvn_pkg_res_t *res);

bool nvn_pkg_res_try_begin_resurrect(nvn_pkg_res_t *res);
void nvn_pkg_res_commit_resurrect_page(nvn_pkg_res_t *res);
int  nvn_pkg_res_commit_resurrect_pages(nvn_pkg_res_t *res, uint32_t npages);
void nvn_pkg_res_abort_resurrect(nvn_pkg_res_t *res);

bool nvn_pkg_res_try_begin_volatile(nvn_pkg_res_t *res);
void nvn_pkg_res_commit_volatile(nvn_pkg_res_t *res);
void nvn_pkg_res_abort_volatile(nvn_pkg_res_t *res);

bool nvn_pkg_res_try_restore_gpu(nvn_pkg_res_t *res);
void nvn_pkg_res_commit_restore_gpu(nvn_pkg_res_t *res, int was_purged);
void nvn_pkg_res_mark_gpu_fresh(nvn_pkg_res_t *res);

void nvn_pkg_res_wait_idle(nvn_pkg_res_t *res);

// Snapshot live entries for sweeps/census (each returned pointer is retained; release via nvn_pkg_res_snapshot_release).
size_t nvn_pkg_res_snapshot(nvn_pkg_res_t **out, size_t max_out);
nvn_pkg_res_t **nvn_pkg_res_snapshot_all(size_t *count_out);
void nvn_pkg_res_snapshot_release(nvn_pkg_res_t **arr, size_t n);
bool nvn_pkg_res_has_volatile_candidates(void);
void nvn_pkg_res_stats(uint64_t *live_count, uint64_t *punched_bytes, uint64_t *volatile_count);

#ifdef __cplusplus
}
#endif
