#pragma once
// Runtime SPIR-V -> Metal Shading Language fallback for dm/gfx/vk/hle_vk.m.
// Used only when vkCreateShaderModule receives a SPIR-V module absent from the offline vk_shaders.metallib.
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

// Mirrors shres in hle_vk.m: resource kind u/b/t/s/c/p (discrete) or U/B/T/S/o/q (argument-buffer).
typedef struct {
    char kind;
    uint8_t set, slot;
    uint16_t count, binding, arg_id;
} vk_spirv_res;

typedef struct {
    char entry_key[17];     // sha256(entry_name)[:16] for multi-entry modules; empty for single-entry
    char metal_key[52];     // Metal function suffix after "vk_": "<key>" or "<key>_<model>_<entry_key>"
    int stage;              // 0=vert, 1=frag, 2=comp
    uint16_t wg[3];         // compute local workgroup size
    vk_spirv_res *res;
    int nres;
    char *msl;              // translated MSL source (malloc'd)
    char *msl_dual;         // optional dual-source variant vk_<metal_key>_d (malloc'd, or NULL)
} vk_spirv_entry;

typedef struct {
    vk_spirv_entry *entries;
    int count;
    char error[256];
} vk_spirv_result;

// Translate a SPIR-V module (code / code_size bytes, 16-hex-char sha256 key) to MSL and Metal resource bindings.
// Returns 1 on success (out->count >= 1), 0 on failure or unsupported stage (out->error populated).
// Caller frees out with vk_spirv_free().
int vk_spirv_translate(const void *code, size_t code_size, const char *key, vk_spirv_result *out);
void vk_spirv_free(vk_spirv_result *out);

#ifdef __cplusplus
}
#endif
