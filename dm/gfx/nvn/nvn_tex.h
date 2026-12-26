// NVN texture storage layout (Tegra X1 block-linear), see nvn_tex.c.
#pragma once
#include <stdint.h>

typedef struct {
    int target, format, flags, samples;   // NVNtextureTarget / NVNformat / NVNtextureFlags / sample count (0 or 1 = single-sampled)
    uint32_t width, height, depth, levels, stride;
    uint16_t pkg_layout;                  // Packaged layout byte 0 | byte 1's low nibble << 8, + 1 (0..0x1000); 0 = automatic
    uint16_t gob_order;                   // Captured from the owning device: 0 = Tegra X1, 1 = Switch 2; independent of texture usage flags
} nvn_texdesc;

typedef struct {
    uint64_t size, layer_size;            // Total storage bytes, bytes per layer
    uint32_t align, layers, bpb;          // Alignment, layer count, bytes per block
    unsigned tileH, tileD;                // Block height / block depth (log2 of the GOB count)
} nvn_texlayout;

void nvn_tex_layout(const nvn_texdesc *d, nvn_texlayout *o);
uint64_t nvn_tex_data_size(const nvn_texlayout *l);   // The storage bytes up to the end of the last layer: size without a compressible texture's padding to 64 KB
uint64_t nvn_tex_level_offset(const nvn_texdesc *d, unsigned level);
uint32_t nvn_tex_level_gobs(const nvn_texdesc *d, unsigned level);   // GOB columns level `level` is laid out with (its width in GOBs; padded to whole 64 KB tiles in a sparse texture's tiled levels, to the packaged width alignment in a packaged layout's)
typedef struct { uint8_t bpb, bw, bh; } nvn_fmt_info;
extern const nvn_fmt_info g_nvn_fmt_lut[256];
static inline int nvn_fmt_bpb(int format, int *bw, int *bh) {   // Bytes per block (0 = unknown format), block width and height
    nvn_fmt_info t = (unsigned)format < 256u ? g_nvn_fmt_lut[(unsigned)format] : (nvn_fmt_info){0, 1, 1};
    if (bw) *bw = t.bw;
    if (bh) *bh = t.bh;
    return t.bpb;
}
// Block height / block depth actually used by level `level` (log2 of the GOB count): the per-level block height shrinks with that level's row count (block rows), and deswizzling uses it level by level
void nvn_tex_level_tiles(const nvn_texdesc *d, unsigned level, unsigned *tileH, unsigned *tileD);
// A sparse texture's tiled levels (the levels before its mip tail) and one 64 KB tile in texels; 0 and no tile for a texture that is not sparse
int nvn_tex_sparse_tiles(const nvn_texdesc *d, uint32_t *tw, uint32_t *th, uint32_t *td);
// A texture buffer of n elements of bpb bytes read as 2D rows of NVN_TBUF_ROW texels (the translator's wrapped 1D fetch, x & 0x3FFF / x >> 14): width, height and bytes per row of the
// linear 2D texture over the same memory. One row is n texels, its byte length rounded up to align (the linear-texture row alignment); more rows are full 16384-texel rows. 0 when n or bpb is 0
#define NVN_TBUF_ROW 16384u
int nvn_tbuf_rows(uint64_t n, uint32_t bpb, uint32_t align, uint32_t *w, uint32_t *h, uint32_t *row);
// NVNstorageClass for a texture descriptor: 0x100 (NVN_STORAGE_CLASS_BUFFER) for linear/buffer textures and (on NVN2/Ampere, nvn2 != 0) all non-compressible textures;
// generic block-linear (0x1FE) for NVN1/Maxwell non-compressible block-linear; distinct classes for compressible
int nvn_tex_storage_class(const nvn_texdesc *d, int nvn2);
// nvnTextureBuilderGetStorageAlignment: the layout's alignment, but 512 bytes for a compressible texture on NVN1 (nvn2 == 0), whose 64 KiB alignment is NVN2's
uint64_t nvn_tex_storage_align(const nvn_texdesc *d, int nvn2);
