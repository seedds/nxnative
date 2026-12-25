#pragma once
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

// Default-ON runtime switches (registered in docs/env_switches.tsv):
//   DM_NVN_GMEM_PRUNE=1 : Lazy BufInitOrd / GetBufAddr gmem_map admission & cold pool pruning.
//   DM_NVN_PURGEABLE=1  : MTLPurgeableStateVolatile lifecycle on g_rh heaps, idle NvPkg textures, and RT trimming.
int nvn_gmem_prune_on(void);
int nvn_purgeable_on(void);

// ---------------------------------------------------------------------------
// Lazy gmem_map candidate pool tracking (DM_NVN_GMEM_PRUNE)
// ---------------------------------------------------------------------------
enum {
    NVN_GMEM_CAND_GETBUFADDR = 1u << 0,
    NVN_GMEM_CAND_BUFINITORD = 1u << 1,
    NVN_GMEM_CAND_MAPVIRT    = 1u << 2,
    NVN_GMEM_CAND_PRUNED     = 1u << 3,
};

void nvn_gmem_cand_add(uint64_t lo, uint64_t hi, uint8_t kind);
void nvn_gmem_cand_del(uint64_t lo, uint64_t hi);
int nvn_gmem_cand_any(void);
uint64_t nvn_gmem_cand_gen(void);
void nvn_gmem_cand_bbox(uint64_t *lo_out, uint64_t *hi_out);
int nvn_gmem_cand_hit(uint64_t addr, uint64_t *lo_out, uint64_t *hi_out, uint8_t *kind_out);
size_t nvn_gmem_cand_scan_words(const void *buf, size_t bytes, uint64_t *out_lo, uint64_t *out_hi, size_t max_out);
void nvn_gmem_cand_reset_for_test(void);

typedef struct nvn_gmem_prune_stats {
    uint64_t cand_count;
    uint64_t cand_bytes;
    uint64_t cand_promoted;
    uint64_t cand_promoted_bytes;
    uint64_t cold_pruned;
    uint64_t cold_pruned_bytes;
} nvn_gmem_prune_stats_t;

void nvn_gmem_prune_note_promoted(uint64_t bytes);
void nvn_gmem_prune_note_pruned(uint64_t bytes);
void nvn_gmem_prune_get_stats(nvn_gmem_prune_stats_t *out);

// ---------------------------------------------------------------------------
// Metal purgeable helpers & telemetry (DM_NVN_PURGEABLE)
// ---------------------------------------------------------------------------
#ifdef __OBJC__
#import <Metal/Metal.h>

MTLPurgeableState nvn_mtl_set_purgeable(id<MTLResource> res, MTLPurgeableState state);
int nvn_purgeable_rh_mark_volatile(id<MTLHeap> heap, id<MTLTexture> tex, uint64_t done_fence, uint64_t g_done);
int nvn_purgeable_rh_restore(id<MTLHeap> heap, id<MTLTexture> tex);
#endif

uint64_t nvn_purgeable_rh_idle_floor_bytes(void);
uint64_t nvn_purgeable_rh_warm_idle_ns(void);

typedef struct nvn_purgeable_stats {
    uint64_t rh_marked_volatile;
    uint64_t rh_restored;
    uint64_t rh_empty_discarded;
    uint64_t rh_idle_trimmed;
    uint64_t rh_idle_trimmed_bytes;
    uint64_t pkg_marked_volatile;
    uint64_t pkg_volatile_bytes;
    uint64_t pkg_restored;
    uint64_t pkg_empty_reloaded;
} nvn_purgeable_stats_t;

void nvn_purgeable_note_rh_empty(void);
void nvn_purgeable_note_rh_idle_trim(uint64_t bytes);
void nvn_purgeable_note_pkg_volatile(uint64_t bytes, int delta);
void nvn_purgeable_note_pkg_restore(int was_empty);
void nvn_purgeable_get_stats(nvn_purgeable_stats_t *out);

#ifdef __cplusplus
}
#endif
