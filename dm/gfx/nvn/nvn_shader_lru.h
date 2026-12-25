// Hydrated MTLLibrary / MTLFunction LRU cache & scoped pin API for NvShader.
// Keeps NvShader identity & CPU metadata permanently resident while capping
// hydrated Metal libraries/functions to DM_NVN_SHLIB_LRU_MB (default 64 MiB;
// 0 disables eviction) and safely handling shared device-wide MTLFunction
// associated objects and side-library reloads.
#pragma once
#include <stdint.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct nvn_sh_lru_entry nvn_sh_lru_entry_t;

typedef struct {
    void (*rehydrate)(void *shader, void *ctx);
    void (*evict)(void *shader, void *ctx);
    void (*snapshot_fns)(void *shader,
                         void **fns_out, int *n_fns_out, int max_fns,
                         void **libs_out, int *n_libs_out, int max_libs);
} nvn_sh_lru_ops_t;

typedef struct {
    nvn_sh_lru_entry_t *entries[4];
    void *fns[32];
    void *libs[16];
    int n_entries;
    int n_fns;
    int n_libs;
} nvn_shader_pin_t;

typedef struct {
    uint64_t cap_bytes;
    uint64_t hydrated_bytes;
    uint32_t hydrated_count;
    uint32_t total_count;
    uint64_t evictions;
    uint64_t rehydrations;
    uint64_t fn_tags_detached;
} nvn_sh_lru_stats_t;

// Switch readers (env-var backed with diagnostic =0 kill switches).
uint64_t nvn_shlib_lru_cap_bytes(void);
int nvn_msl_img_dontneed_on(void);
int nvn_arch_trim_on(void);
int nvn_c1_lazy_on(void);

// Registration / lifecycle of an NvShader's LRU node (safe across threads).
nvn_sh_lru_entry_t *nvn_sh_lru_register(void *shader, uint32_t bytes, int hydrated);
void nvn_sh_lru_unregister(nvn_sh_lru_entry_t *entry);
void nvn_sh_lru_add_bytes(nvn_sh_lru_entry_t *entry, uint32_t extra_bytes);

// Scoped strong pin API: guarantees `shader` is hydrated and cannot be evicted
// while `pin` is active, and captures local strong refs to its MTLFunctions/MTLLibraries.
void nvn_shader_pin_init(nvn_shader_pin_t *pin);
void nvn_shader_pin_add(nvn_shader_pin_t *pin, nvn_sh_lru_entry_t *entry, void *shader,
                        const nvn_sh_lru_ops_t *ops, void *ctx);
void nvn_shader_pin_end(nvn_shader_pin_t *pin, const nvn_sh_lru_ops_t *ops, void *ctx);

// Manual / periodic trim down to `cap_bytes` (or current configured cap if UINT64_MAX).
uint32_t nvn_sh_lru_trim(uint64_t cap_bytes, const nvn_sh_lru_ops_t *ops, void *ctx);

// Shared device-wide id<MTLFunction> identity refcounting so g_fn4_tag / g_fn_dev_tag
// are detached ONLY when both resident NvShader refs and async compile pins drop to 0.
void nvn_fn_lru_retain(const void *fn_ptr);
void nvn_fn_lru_release(const void *fn_ptr, void (*on_zero)(const void *fn_ptr));
void nvn_fn_pin_async(const void *fn_ptr);
void nvn_fn_unpin_async(const void *fn_ptr, void (*on_zero)(const void *fn_ptr));

void nvn_sh_lru_stats(nvn_sh_lru_stats_t *out);
void nvn_sh_lru_reset_for_test(void);

#ifdef __cplusplus
}
#endif
