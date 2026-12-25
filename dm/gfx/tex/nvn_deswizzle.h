// Tegra block-linear ↔ linear. Level / layer offsets and per-level block height and block depth always come from nvn/nvn_tex.c (nvn_tex_level_offset / nvn_tex_layout / nvn_tex_level_tiles).
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "../nvn/nvn_tex.h"

// Decode level number level, layer number layer (layer of an array / cube; 0 for non-layered textures) from the whole-texture storage src_storage into linear dst_linear.
// dst is laid out by block rows: dst_pitch bytes per row (≥ width in blocks of this level × bytes per block); for compressed formats one row = one row of blocks.
// 3D textures: all depth slices of this level are decoded at once; slice k is at dst_linear + k × dst_pitch × block row count of this level.
// Not supported: multisampling, the LINEAR flag (already linear), BUFFER; returns -1 on these, 0 on success.
int nvn_deswizzle(const nvn_texdesc *d, unsigned level, unsigned layer, const void *src_storage, void *dst_linear, size_t dst_pitch);
// A rectangle of a level and layer only: bytes x0 .. x0 + wb of block rows y0 .. y0 + hb, slices z0 .. z0 + nz (3D; 0 and 1 otherwise), into dst (rows pitch bytes apart, slices image
// bytes apart). Reads what nvn_deswizzle reads there without decoding the rest of the level (ReadTexels of a small part of a large texture). -1 for a rectangle outside the level and
// for what nvn_deswizzle does not support
int nvn_deswizzle_region(const nvn_texdesc *d, unsigned level, unsigned layer, const void *src_storage, uint32_t x0, uint32_t y0, uint32_t z0,
                         uint32_t wb, uint32_t hb, uint32_t nz, void *dst_linear, size_t dst_pitch, size_t dst_image);
// Reverse (for unit test round trips): linear src_linear → written into the corresponding level / layer of the whole-texture storage dst_storage
int nvn_swizzle(const nvn_texdesc *d, unsigned level, unsigned layer, const void *src_linear, size_t src_pitch, void *dst_storage);
// Every step-th block of every step-th block row of a level and layer, the block in the middle of each step x step cell: nx x ny blocks into dst, rows of nx blocks (a small picture of a
// level too large to read whole, for nvn_mtl.m's stand-ins). Block sizes of 1, 2, 4, 8 and 16 bytes; -1 for others and for what nvn_deswizzle does not support
int nvn_deswizzle_pick(const nvn_texdesc *d, unsigned level, unsigned layer, const void *src_storage, uint32_t step, void *dst_linear, uint32_t nx, uint32_t ny);
// One 64 KB tile (tx, ty) of a sparse texture's tiled level, given as its own 64 KB, into dst (block rows of dst_pitch bytes): *wb bytes of *rows block rows, the part inside the level
int nvn_deswizzle_tile(const nvn_texdesc *d, unsigned level, uint32_t tx, uint32_t ty, const void *tile, void *dst_linear, size_t dst_pitch, uint32_t *wb, uint32_t *rows);
// One 64 KB tile (tx, ty, tz) of a sparse 3D texture's tiled level, given as its own 64 KB, into dst (block rows of dst_pitch bytes, slices dst_image bytes apart): *wb bytes of *rows block rows and *slices slices
int nvn_deswizzle_tile_3d(const nvn_texdesc *d, unsigned level, uint32_t tx, uint32_t ty, uint32_t tz, const void *tile, void *dst_linear, size_t dst_pitch, size_t dst_image, uint32_t *wb, uint32_t *rows, uint32_t *slices);
// nvn_deswizzle from storage given from byte src_at of the whole texture's on (src points at that byte); the level and layer must lie at or after it
int nvn_deswizzle_from(const nvn_texdesc *d, unsigned level, unsigned layer, const void *src, uint64_t src_at, void *dst_linear, size_t dst_pitch);
// Single-point address: within this level and layer, linear (x byte, y block row, z slice) → block-linear byte offset relative to the start of this level and layer (unit tests verify against hand calculation).
// row_bytes: the row as laid out, which a sparse texture's tiled levels pad to whole tiles (nvn_tex_level_gobs × 64)
// The GOB's inner order: 0 the Tegra X1's (Switch), 1 the Switch 2's, whose 16-byte pieces go x5 y2 x4 y1 y0 from the GOB's start where the X1's go x5 y2 y1 x4 y0 (bits 5 and 6 of the
// offset exchanged). Measured on Donkey Kong Bananza's BNTX textures (BC4, BC7; level 0 decoded both ways): with the X1's order every 16-byte piece kept its GOB but not its place in it,
// which left the rocks' normal maps a weave of misplaced 4x4 blocks along every edge. NVN2's device flag bit 16 selects X1 order instead: the native driver's CPU copies and texture
// descriptor word 2 bit 24 use that flag, independently of IMAGE. TextureInitialize captures the owning device's choice in the descriptor; every texture reader and writer uses it.
static inline int nvn_gob_order(const nvn_texdesc *d) { return d->gob_order; }
uint64_t nvn_bl_offset(uint32_t x, uint32_t y, uint32_t z, uint32_t row_bytes, uint32_t rows, unsigned tileH, unsigned tileD, int switch2);

int nvn_deswizzle_geom(const nvn_texdesc *d, unsigned level, unsigned layer,
                       uint32_t *row_bytes, uint32_t *rows, uint32_t *slices,
                       uint64_t *base, unsigned *tileH, unsigned *tileD, uint32_t *bpb);
// Visit every addressable byte of level and layer as contiguous spans in storage (unpadded dense levels as one span; padded levels as 16-byte GOB segments plus clipped row tails).
// Each span preserves 2-, 4-, 8-, and 16-byte element alignment whenever row_bytes is a multiple of the element size. Stops early and returns 1 when fn returns non-zero; returns 0 if all spans return 0, or -1 on unsupported geometry.
int nvn_deswizzle_visit(const nvn_texdesc *d, unsigned level, unsigned layer, const void *src_storage,
                        int (*fn)(const uint8_t *p, size_t n, void *ctx), void *ctx);
