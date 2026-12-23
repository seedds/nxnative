#pragma once
#include <stddef.h>
#include <stdint.h>
#import <Metal/Metal.h>
#include "nvn_deswizzle.h"

int nvn_deswz_gpu_init(id<MTLDevice> dev);
int nvn_deswz_gpu_sparse_supported(void);
int nvn_deswz_gpu_tile_supported(void);
int nvn_deswz_gpu_tile_sparse_supported(void);
// Small RGBA16F arrays: write raw component bits through an integer texture
// view, across all layers in one dispatch per mip (no per-face staging/copies).
int nvn_deswz_gpu_direct_supported(const nvn_texdesc *d);
int nvn_deswz_gpu_direct_m4(id<MTL4ComputeCommandEncoder> enc, id<MTL4ArgumentTable> table,
                            id<MTLBuffer> params, size_t params_off, id<MTLBuffer> src, uint64_t src_off,
                            const nvn_texdesc *d, unsigned level, id<MTLTexture> uint_view);
int nvn_deswz_gpu_encode(id<MTLComputeCommandEncoder> enc, id<MTLBuffer> src, uint64_t src_off,
                         const nvn_texdesc *d, unsigned level, unsigned layer,
                         id<MTLBuffer> dst, uint64_t dst_off, size_t dst_pitch);
int nvn_deswz_gpu_encode_m4(id<MTL4ComputeCommandEncoder> enc, id<MTL4ArgumentTable> table,
                            id<MTLBuffer> params, size_t params_off, id<MTLBuffer> src, size_t src_buf_off, uint64_t src_off, int sparse,
                            const nvn_texdesc *d, unsigned level, unsigned layer,
                            id<MTLBuffer> dst, uint64_t dst_off, size_t dst_pitch);
int nvn_deswz_gpu_encode_layers_m4(id<MTL4ComputeCommandEncoder> enc, id<MTL4ArgumentTable> table,
                                   id<MTLBuffer> params, size_t params_off, id<MTLBuffer> src, size_t src_buf_off, uint64_t src_off, int sparse,
                                   const nvn_texdesc *d, unsigned level, unsigned first_layer, unsigned layer_count,
                                   id<MTLBuffer> dst, uint64_t dst_off, size_t dst_pitch, size_t dst_img_stride);
int nvn_deswz_gpu_tile_m4(id<MTL4ComputeCommandEncoder> enc, id<MTL4ArgumentTable> table,
                          id<MTLBuffer> params, size_t params_off, id<MTLBuffer> src, size_t src_buf_off, uint64_t src_off, int sparse,
                          const nvn_texdesc *d, unsigned level, uint32_t tx, uint32_t ty, uint32_t tz,
                          id<MTLBuffer> dst, uint64_t dst_off, size_t dst_pitch, size_t dst_image,
                          uint32_t *wb, uint32_t *nrows, uint32_t *nslices);
