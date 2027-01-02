// Thin C ABI wrapper over dm/third_party/lzham/lzhamdecomp for dm/gfx/tools/lzham.py.
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include "lzham_decomp.h"

#ifdef _WIN32
#define DM_LZHAM_EXPORT __declspec(dllexport)
#else
#define DM_LZHAM_EXPORT
#endif

extern "C" DM_LZHAM_EXPORT int dm_lzham_decompress(
    const uint8_t *src, size_t src_len,
    uint8_t *dst, size_t *dst_len,
    uint32_t dict_size_log2, uint32_t flags)
{
    if (!dst_len || (src_len && !src) || (*dst_len && !dst))
        return LZHAM_DECOMP_STATUS_INVALID_PARAMETER;
    uint8_t dummy = 0;
    lzham_decompress_params params;
    memset(&params, 0, sizeof(params));
    params.m_struct_size = sizeof(params);
    params.m_dict_size_log2 = dict_size_log2;
    params.m_decompress_flags = flags;
    return (int)lzham::lzham_lib_decompress_memory(
        &params, *dst_len ? dst : &dummy, dst_len,
        src_len ? src : &dummy, src_len, NULL);
}
