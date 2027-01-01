// Storage sizes of sparse (flag 0x20) 2D textures with the automatic block height, against the sizes of the pre-swizzled level data the games ship: Yoshi's Crafted World's
// streamed DXT and BGRA8 textures (one level each) and Monster Hunter Rise's 1024×1024 ASTC 6×6 (48 GOBs wide, level 1 at 0x90000). A non-sparse texture keeps the automatic block height
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../nvn/nvn_tex.h"
#include "../tex/nvn_deswizzle.h"

static int g_n, g_fail;

static void check_size(uint32_t w, uint32_t h, int format, int flags, uint64_t want) {
    nvn_texdesc d = { .target = 1, .format = format, .flags = flags, .width = w, .height = h, .depth = 1, .levels = 1 };
    nvn_texlayout L; nvn_tex_layout(&d, &L);
    g_n++; if (L.size != want) g_fail++;
    printf("%4ux%-4u format %#x flags %#x: size %#llx (want %#llx) %s\n", w, h, format, flags, (unsigned long long)L.size, (unsigned long long)want, L.size == want ? "✓" : "✗");
}

int main(void) {
    static const struct { uint32_t w, h; int format; uint64_t size; } yoshi[] = {
        {384, 384, 0x48, 0x40000}, {384, 384, 0x45, 0x20000}, {960, 384, 0x48, 0x80000}, {480, 480, 0x48, 0x40000}, {900, 420, 0x48, 0x80000},
        {1920, 912, 0x48, 0x200000}, {1920, 864, 0x48, 0x200000}, {1440, 480, 0x48, 0xc0000}, {840, 448, 0x48, 0x80000}, {840, 840, 0x48, 0x100000},
        {1350, 270, 0x9c, 0x210000}, {240, 270, 0x9c, 0x60000}, {720, 270, 0x9c, 0x120000}, {1080, 174, 0x9c, 0x120000}, {2010, 390, 0x9c, 0x400000},
    };
    for (unsigned i = 0; i < sizeof yoshi / sizeof *yoshi; i++) check_size(yoshi[i].w, yoshi[i].h, yoshi[i].format, 0x20, yoshi[i].size);
    check_size(384, 384, 0x48, 0, 0x30000);
    nvn_texdesc mh = { .target = 1, .format = 0x7d, .flags = 0x20, .width = 1024, .height = 1024, .depth = 1, .levels = 11 };
    uint64_t l1 = nvn_tex_level_offset(&mh, 1); uint32_t g0 = nvn_tex_level_gobs(&mh, 0);
    g_n++; if (l1 != 0x90000 || g0 != 48) g_fail++;
    printf("1024x1024 ASTC 6x6 sparse: level 0 %u GOBs wide, level 1 at %#llx (want 48, 0x90000) %s\n", g0, (unsigned long long)l1, l1 == 0x90000 && g0 == 48 ? "✓" : "✗");
    // Tiles decoded one by one (nvn_deswizzle_tile, the placement sparse textures of nvn_mtl.m sparse_sync) read what the whole level reads: a sparse BC6H 2D array (16-byte blocks,
    // 256x256 texels a tile, Mario Kart World's terrain format) and a sparse RGBA8 texture (128x128), each with level 0 one tile short of square, both GOB orders; the mip tail decoded
    // from its own bytes (nvn_deswizzle_from) reads what the whole texture reads
    // Odd-sized R8 also makes the last tile of a row end with a partial 16-byte segment.
    static const struct { int format; uint32_t w, h, layers, levels; } tc[] = {{0x50, 1024, 768, 2, 5}, {0x25, 512, 384, 1, 4}, {0x01, 517, 515, 1, 4}};
    for (int g2 = 0; g2 < 2; g2++) for (unsigned c = 0; c < sizeof tc / sizeof *tc; c++) {
        nvn_texdesc d = { .target = tc[c].layers > 1 ? 4 : 1, .format = tc[c].format, .flags = 0x20, .width = tc[c].w, .height = tc[c].h, .depth = tc[c].layers, .levels = tc[c].levels, .gob_order = (uint16_t)g2 };
        nvn_texlayout L; nvn_tex_layout(&d, &L);
        uint32_t tw, th, td; int nt = nvn_tex_sparse_tiles(&d, &tw, &th, &td);
        uint8_t *st = malloc(L.size); for (uint64_t i = 0; i < L.size; i++) st[i] = (uint8_t)(i * 2654435761u >> 13);
        int bw, bh, bpb = nvn_fmt_bpb(d.format, &bw, &bh), ok = nt > 0 && nt < (int)d.levels;
        for (uint32_t y = 0; ok && y < tc[c].layers; y++) for (int l = 0; ok && l < (int)d.levels; l++) {
            uint32_t w = d.width >> l ? d.width >> l : 1, h = d.height >> l ? d.height >> l : 1; size_t pitch = (size_t)((w + bw - 1) / bw) * bpb, rows = (h + bh - 1) / bh;
            uint8_t *whole = malloc(pitch * rows), *part = malloc(pitch * rows);
            ok = !nvn_deswizzle(&d, (unsigned)l, y, st, whole, pitch);
            if (l < nt) {   // each tile from its own 64 KB, into its place
                uint32_t tx_n = (w + tw - 1) / tw, ty_n = (h + th - 1) / th; size_t tp = (size_t)(tw / bw) * bpb; uint8_t tile[0x10000], lin[0x10000];
                for (uint32_t ty = 0; ok && ty < ty_n; ty++) for (uint32_t tx = 0; ok && tx < tx_n; tx++) {
                    memcpy(tile, st + y * L.layer_size + nvn_tex_level_offset(&d, (unsigned)l) + ((uint64_t)ty * tx_n + tx) * 0x10000, 0x10000);
                    memset(lin, 0xa5, sizeof lin);
                    uint32_t wb, nr; ok = !nvn_deswizzle_tile(&d, (unsigned)l, tx, ty, tile, lin, tp, &wb, &nr) && wb && nr;
                    for (uint32_t r = 0; ok && r < nr; r++) {
                        for (size_t x = wb; ok && x < tp; x++) ok = lin[(size_t)r * tp + x] == 0xa5;
                    }
                    for (uint32_t r = 0; ok && r < nr; r++) memcpy(part + (size_t)(ty * (th / bh) + r) * pitch + (size_t)tx * tp, lin + (size_t)r * tp, wb);
                }
            } else {   // the tail from its own bytes
                uint64_t at = y * L.layer_size + nvn_tex_level_offset(&d, (unsigned)nt);
                ok = ok && !nvn_deswizzle_from(&d, (unsigned)l, y, st + at, at, part, pitch);
            }
            ok = ok && !memcmp(whole, part, pitch * rows);
            free(whole); free(part);
        }
        free(st);
        g_n++; if (!ok) g_fail++;
        printf("%ux%ux%u format %#x %s GOB order: %d tiled levels of %ux%u, tiles and tail decode as the whole %s\n", d.width, d.height, tc[c].layers, d.format, g2 ? "Switch 2" : "X1", nt, tw, th, ok ? "✓" : "✗");
    }
    // Sparse 3D textures take the standard 3D tile (sparse_tile_h3, sparse_tile_d3). Metroid Prime Remastered's lighting volumes map fixed tile indices of each 16-slice slab, BC1 and BC6H alike: those tiles
    // must be one and the same box of texels in both formats, and exactly that box, in exactly that slab
    static const struct { int format; uint64_t size; uint32_t tw, per_slab, ntiles, tiles[12]; } vol[] = {
        {0x42, 0x1700000, 128, 16, 6, {5, 6, 7, 9, 10, 11}},   // BC1: 4x4 tiles a slab
        {0x50, 0x2e00000, 64, 32, 12, {10, 11, 12, 13, 14, 15, 18, 19, 20, 21, 22, 23}},   // BC6H: 8x4 tiles a slab
    };
    for (unsigned c = 0; c < 2; c++) {
        nvn_texdesc d = { .target = 2, .format = vol[c].format, .flags = 0x20, .width = 512, .height = 256, .depth = 368, .levels = 1 };
        nvn_texlayout L; nvn_tex_layout(&d, &L);
        uint32_t tw, th, td; int nt = nvn_tex_sparse_tiles(&d, &tw, &th, &td);
        int bw, bh, bpb = nvn_fmt_bpb(d.format, &bw, &bh), ok = L.size == vol[c].size && L.tileH == 1 && L.tileD == 4 && nt == 1 && tw == vol[c].tw && th == 64 && td == 16;
        uint32_t slab = 15; uint8_t *st = calloc(1, L.size);
        for (uint32_t i = 0; i < vol[c].ntiles; i++) memset(st + ((uint64_t)slab * vol[c].per_slab + vol[c].tiles[i]) * 0x10000, 0xff, 0x10000);
        size_t pitch = (size_t)(512 / bw) * bpb; uint32_t rows = 256 / bh; uint8_t *lin = calloc(1, pitch * rows * 368);
        ok = !nvn_deswizzle(&d, 0, 0, st, lin, pitch) && ok;
        uint64_t wrong = 0;
        for (uint32_t z = 0; z < 368; z++) for (uint32_t y = 0; y < rows; y++) for (uint32_t x = 0; x < 512u / bw; x++) {
            int want = z >= slab * 16 && z < (slab + 1) * 16 && y * bh >= 64 && y * bh < 192 && x * bw >= 128;
            wrong += lin[(size_t)z * pitch * rows + (size_t)y * pitch + (size_t)x * bpb] != (want ? 0xff : 0);
        }
        ok = ok && !wrong; free(st); free(lin);
        g_n++; if (!ok) g_fail++;
        printf("512x256x368 format %#x sparse: size %#llx, block %u/%u, tile %ux%ux%u, mapped tiles the box 128..512 x 64..192 (%llu blocks elsewhere) %s\n", d.format, (unsigned long long)L.size, L.tileH, L.tileD, tw, th, td, (unsigned long long)wrong, ok ? "\xe2\x9c\x93" : "\xe2\x9c\x97");
    }
    static const struct { int format; uint32_t tw, th, td; unsigned h, dp; } shape[] = {{0x01, 64, 32, 32, 2, 5}, {0x0d, 32, 32, 32, 2, 5}, {0x25, 32, 32, 16, 2, 4}, {0x29, 32, 16, 16, 1, 4}};
    for (unsigned c = 0; c < 4; c++) {
        nvn_texdesc d = { .target = 2, .format = shape[c].format, .flags = 0x20, .width = 256, .height = 128, .depth = 64, .levels = 1 };
        nvn_texlayout L; nvn_tex_layout(&d, &L); uint32_t tw, th, td; nvn_tex_sparse_tiles(&d, &tw, &th, &td);
        int ok = tw == shape[c].tw && th == shape[c].th && td == shape[c].td && L.tileH == shape[c].h && L.tileD == shape[c].dp;
        g_n++; if (!ok) g_fail++;
        printf("256x128x64 format %#x sparse: tile %ux%ux%u, block %u/%u %s\n", d.format, tw, th, td, L.tileH, L.tileD, ok ? "\xe2\x9c\x93" : "\xe2\x9c\x97");
    }
    {   // smaller than a tile: all mip tail, the automatic layout
        nvn_texdesc d = { .target = 2, .format = 0x25, .flags = 0x20, .width = 16, .height = 16, .depth = 16, .levels = 1 }, n = d; n.flags = 0;
        nvn_texlayout L, N; nvn_tex_layout(&d, &L); nvn_tex_layout(&n, &N);
        int ok = L.tileH == N.tileH && L.tileD == N.tileD;
        g_n++; if (!ok) g_fail++;
        printf("16x16x16 RGBA8 sparse keeps the automatic block %u/%u %s\n", L.tileH, L.tileD, ok ? "\xe2\x9c\x93" : "\xe2\x9c\x97");
    }
    // 3D tiles decoded one by one (nvn_deswizzle_tile_3d, 3D placement sparse textures) read what the whole level reads, including cut edges in X, Y and Z and td = 32 (R8), in both GOB orders
    static const struct { int format; uint32_t w, h, d; } tc3[] = {
        {0x42, 512, 256, 32}, {0x42, 500, 244, 20}, {0x50, 256, 128, 32}, {0x25, 128, 128, 32}, {0x01, 130, 66, 34},
    };
    for (int g2 = 0; g2 < 2; g2++) for (unsigned c = 0; c < sizeof tc3 / sizeof *tc3; c++) {
        nvn_texdesc d = { .target = 2, .format = tc3[c].format, .flags = 0x20, .width = tc3[c].w, .height = tc3[c].h, .depth = tc3[c].d, .levels = 1, .gob_order = (uint16_t)g2 };
        nvn_texlayout L; nvn_tex_layout(&d, &L);
        uint32_t tw, th, td; int nt = nvn_tex_sparse_tiles(&d, &tw, &th, &td);
        int bw, bh, bpb = nvn_fmt_bpb(d.format, &bw, &bh), ok = nt == 1;
        uint8_t *st = malloc(L.size); for (uint64_t i = 0; i < L.size; i++) st[i] = (uint8_t)(i * 2654435761u >> 13);
        size_t pitch = (size_t)((d.width + bw - 1) / bw) * bpb, rows = (d.height + bh - 1) / bh, img = pitch * rows;
        uint8_t *whole = malloc(img * d.depth), *part = calloc(1, img * d.depth);
        ok = ok && !nvn_deswizzle(&d, 0, 0, st, whole, pitch);
        uint32_t tx_n = (d.width + tw - 1) / tw, ty_n = (d.height + th - 1) / th, tz_n = (d.depth + td - 1) / td;
        size_t tp = (size_t)(tw / bw) * bpb, tr = th / bh, timg = tp * tr;
        uint8_t tile[0x10000], lin[0x10000];
        for (uint32_t tz = 0; ok && tz < tz_n; tz++) for (uint32_t ty = 0; ok && ty < ty_n; ty++) for (uint32_t tx = 0; ok && tx < tx_n; tx++) {
            uint64_t tidx = ((uint64_t)tz * ty_n + ty) * tx_n + tx;
            memcpy(tile, st + tidx * 0x10000, 0x10000);
            memset(lin, 0xa5, sizeof lin);
            uint32_t wb, nr, nz;
            ok = !nvn_deswizzle_tile_3d(&d, 0, tx, ty, tz, tile, lin, tp, timg, &wb, &nr, &nz) && wb && nr && nz;
            for (uint32_t z = 0; ok && z < nz; z++) for (uint32_t r = 0; ok && r < nr; r++) {
                for (size_t x = wb; ok && x < tp; x++) ok = lin[(size_t)z * timg + (size_t)r * tp + x] == 0xa5;
                memcpy(part + (size_t)(tz * td + z) * img + (size_t)(ty * tr + r) * pitch + (size_t)tx * tp, lin + (size_t)z * timg + (size_t)r * tp, wb);
            }
        }
        ok = ok && !memcmp(whole, part, img * d.depth);
        free(whole); free(part); free(st);
        g_n++; if (!ok) g_fail++;
        printf("3D %ux%ux%u format %#x %s GOB order: tile %ux%ux%u, tiles decode as whole %s\n", d.width, d.height, d.depth, d.format, g2 ? "Switch 2" : "X1", tw, th, td, ok ? "\xe2\x9c\x93" : "\xe2\x9c\x97");
    }
    // A rectangle decoded on its own (nvn_deswizzle_region, ReadTexels of part of a texture) reads what the whole level reads there: unaligned offsets and widths that cut 16-byte
    // pieces and GOBs, aligned runs with and without tails, a level past 0, an array layer and 3D slices, both GOB orders; rectangles past the level's edge or multi-row reads
    // with pitch < wb are refused, while a single-row read ignores pitch
    static const struct { int target, format, flags; uint32_t w, h, d, levels, level, layer, x0, y0, z0, wb, hb, nz; } rg[] = {
        {1, 0x01, 0, 2017, 2017, 1, 1, 0, 0, 1003, 977, 0, 1, 1, 1},     // one R8 texel (unaligned)
        {1, 0x01, 0, 2017, 2017, 1, 1, 0, 0, 37, 5, 0, 211, 83, 1},      // R8, cut on both sides (head + full + tail)
        {1, 0x01, 0, 2017, 2017, 1, 1, 0, 0, 16 * 3, 19, 0, 16 * 5 + 7, 11, 1}, // R8, 16-byte aligned + tail
        {1, 0x25, 0, 517, 263, 1, 3, 1, 0, 4 * 13, 7, 0, 4 * 71, 40, 1}, // RGBA8, level 1
        {4, 0x42, 0, 256, 256, 3, 1, 0, 2, 8 * 3, 5, 0, 8 * 17, 20, 1},  // BC1 array layer 2 (blocks: 8 bytes)
        {2, 0x25, 0, 64, 48, 20, 1, 0, 0, 4 * 9, 3, 6, 4 * 30, 33, 9},   // 3D RGBA8, slices 6 .. 15
        {1, 0x50, 0x20, 1024, 768, 1, 2, 0, 0, 16 * 70, 61, 0, 16 * 50, 70, 1},   // sparse BC6H (padded rows, aligned full)
    };
    for (int g2 = 0; g2 < 2; g2++) for (unsigned c = 0; c < sizeof rg / sizeof *rg; c++) {
        nvn_texdesc d = { .target = rg[c].target, .format = rg[c].format, .flags = rg[c].flags, .width = rg[c].w, .height = rg[c].h, .depth = rg[c].d, .levels = rg[c].levels, .gob_order = (uint16_t)g2 };
        nvn_texlayout L; nvn_tex_layout(&d, &L);
        int bw, bh, bpb = nvn_fmt_bpb(d.format, &bw, &bh);
        uint32_t w = d.width >> rg[c].level ? d.width >> rg[c].level : 1, h = d.height >> rg[c].level ? d.height >> rg[c].level : 1, nzl = d.target == 2 ? (d.depth >> rg[c].level ? d.depth >> rg[c].level : 1) : 1;
        size_t lp = (size_t)((w + bw - 1) / bw) * bpb, lr = (h + bh - 1) / bh, pitch = rg[c].wb + 5, image = pitch * (rg[c].hb + 2);
        uint8_t *st = malloc(L.size), *whole = malloc(lp * lr * nzl), *part = malloc(image * rg[c].nz);
        for (uint64_t i = 0; i < L.size; i++) st[i] = (uint8_t)(i * 2654435761u >> 13);
        memset(part, 0xa5, image * rg[c].nz);
        int ok = !nvn_deswizzle(&d, rg[c].level, rg[c].layer, st, whole, lp)
              && !nvn_deswizzle_region(&d, rg[c].level, rg[c].layer, st, rg[c].x0, rg[c].y0, rg[c].z0, rg[c].wb, rg[c].hb, rg[c].nz, part, pitch, image);
        for (uint32_t z = 0; ok && z < rg[c].nz; z++) for (uint32_t y = 0; ok && y < rg[c].hb; y++) {
            const uint8_t *got = part + z * image + y * pitch;
            ok = !memcmp(got, whole + ((size_t)(rg[c].z0 + z) * lr + rg[c].y0 + y) * lp + rg[c].x0, rg[c].wb);
            for (size_t x = rg[c].wb; ok && x < pitch; x++) ok = got[x] == 0xa5;
        }
        // Single-row read ignores pitch; multi-row read refuses pitch < wb
        if (ok && rg[c].wb > 1) {
            memset(part, 0xa5, pitch);
            ok = !nvn_deswizzle_region(&d, rg[c].level, rg[c].layer, st, rg[c].x0, rg[c].y0, rg[c].z0, rg[c].wb, 1, 1, part, 0, 0)
              && !memcmp(part, whole + ((size_t)rg[c].z0 * lr + rg[c].y0) * lp + rg[c].x0, rg[c].wb);
            if (rg[c].hb > 1)
                ok = ok && nvn_deswizzle_region(&d, rg[c].level, rg[c].layer, st, rg[c].x0, rg[c].y0, rg[c].z0, rg[c].wb, 2, 1, part, rg[c].wb - 1, image) == -1;
        }
        ok = ok && nvn_deswizzle_region(&d, rg[c].level, rg[c].layer, st, (uint32_t)lp - rg[c].wb + 1, 0, 0, rg[c].wb, 1, 1, part, pitch, image) == -1
                && nvn_deswizzle_region(&d, rg[c].level, rg[c].layer, st, 0, (uint32_t)lr - rg[c].hb + 1, 0, 1, rg[c].hb, 1, part, pitch, image) == -1
                && nvn_deswizzle_region(&d, rg[c].level, rg[c].layer, st, 0, 0, nzl - rg[c].nz + 1, 1, 1, rg[c].nz, part, pitch, image) == -1;
        free(st); free(whole); free(part);
        g_n++; if (!ok) g_fail++;
        printf("region %ux%u+%u+%u (bytes x block rows) of %ux%ux%u format %#x level %u layer %u %s GOB order: reads as the whole level %s\n", rg[c].wb, rg[c].hb, rg[c].x0, rg[c].y0,
               d.width, d.height, d.depth, d.format, rg[c].level, rg[c].layer, g2 ? "Switch 2" : "X1", ok ? "\xe2\x9c\x93" : "\xe2\x9c\x97");
    }
    printf("== %d checks, %d failed ==\n", g_n, g_fail);
    return g_fail != 0;
}
