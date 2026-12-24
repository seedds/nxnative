// Texture storage against shapes the original NVN driver gives (digitalhivehub ran Tears of the Kingdom's driver under emulation, nxnative PR #11; MacNativeGames 3c482a7):
// cube array depth counts layer-faces, packaged byte 0 = block height (low nibble) and block depth (high nibble), linear storage (LINEAR or LINEAR_RENDER_TARGET alone)
// counts pixel rows, also for BC. pkg is the first 12 layout bits + 1 (0 = automatic), as nvn_texdesc stores it. The MINIMAL_LAYOUT shapes (flag 0x200) are the driver's from PR #11's t_tex,
// the array and packaged ones from TotK 1.2.1's driver (sdk b9046c31, GitHub issue #183): automatic blocks only when they add no padding to the layer, else 1 GOB. The sparse (flag 0x20) shapes are block heights read off a game's guest bytes instead: a sparse texture at least one 64 KB tile wide and high
// takes its tile's block height (384x384 DXT5, 1350x270 BGRA8), a smaller one keeps the automatic one (192x160 DXT5 and 384x384 DXT1, Yoshi's Crafted World)
#include <stdio.h>
#include "../nvn/nvn_tex.h"

typedef struct { const char *what; int target, format, flags; unsigned w, h, depth, levels, stride; int pkg; uint64_t size, layer, off1; unsigned align, th, td; } shape_t;
static const shape_t driver[] = {
    // Original Bayonetta Origins SDK arithmetic oracle: H3/D0/W4, no SPARSE flag.
    {"packaged ASTC6x6 W4 paper", 1,0x7d,4,2052,1026,1,1,0,0x404,0x120000,0x120000,0,512,3,0},
    {"packaged ASTC6x6 W0 negative control", 1,0x7d,4,2052,1026,1,1,0,4,0x102000,0x102000,0,512,3,0},
    {"packaged ASTC6x6 W4 mip tail", 1,0x7d,4,2052,1026,1,8,0,0x404,0x19dc00,0x19dc00,0x120000,512,3,0},
    {"packaged ASTC6x6 W4 cube tail alignment", 8,0x7d,4,1024,1024,6,8,0,0x404,0x540000,0xe0000,0x90000,512,3,0},
    {"packaged ASTC6x6 W4 array tail alignment", 4,0x7d,4,2052,1026,3,8,0,0x404,0x4e0000,0x1a0000,0x120000,512,3,0},
    {"cube array RGBA8 4x4 depth 6",                9, 0x25, 0,    4, 4, 6, 1, 0, 0,         3072, 512, 0, 512, 0, 0},
    {"cube array RGBA8 64x64 depth 12, 7 levels",   9, 0x25, 0,    64, 64, 12, 7, 0, 0,      294912, 24576, 16384, 512, 3, 0},
    {"packaged 3D BC4 64^3, 7 levels, byte 0x40",   2, 0x49, 0,    64, 64, 64, 7, 0, 0x41,   163328, 163328, 131072, 512, 0, 4},
    {"packaged 3D RGBA8 32^3, byte 0x00",           2, 0x25, 0,    32, 32, 32, 1, 0, 0x01,   131072, 131072, 0, 512, 0, 0},
    {"packaged 3D RGBA8 32^3, byte 0x12",           2, 0x25, 0,    32, 32, 32, 1, 0, 0x13,   131072, 131072, 0, 512, 2, 1},
    {"packaged 2D RGBA8 64x64, byte 0x13",          1, 0x25, 0,    64, 64, 1, 1, 0, 0x14,    16384, 16384, 0, 512, 3, 0},
    {"linear RT RGBA8 260x260 stride 1152",         1, 0x25, 0x40, 260, 260, 1, 1, 1152, 0,  299520, 299520, 0, 128, 0, 0},
    {"linear RT RGBA8 1x1 stride 128",              1, 0x25, 0x40, 1, 1, 1, 1, 128, 0,       128, 128, 0, 128, 0, 0},
    {"linear BC1 64x64 stride 128",                 1, 0x42, 0x10, 64, 64, 1, 1, 128, 0,     8192, 8192, 0, 32, 0, 0},
    {"minimal RG8 260x260, 9 levels",               1, 0x0d, 0x200, 260, 260, 1, 9, 0, 0,   214528, 214528, 152064, 512, 0, 0},
    {"minimal RGB565 320x320 (Depths)",             1, 0x3c, 0x200, 320, 320, 1, 1, 0, 0,   204800, 204800, 0, 512, 0, 0},
    {"minimal RGB5A1 320x320 (Depths)",             1, 0x3b, 0x200, 320, 320, 1, 1, 0, 0,   204800, 204800, 0, 512, 0, 0},
    {"minimal RGBA8 64x128, no padding: automatic", 1, 0x25, 0x200, 64, 128, 1, 1, 0, 0,    32768, 32768, 0, 512, 4, 0},
    {"NVN2 one-GOB BC3 logo, same storage size",    1, 0x44, 0x2000, 2048, 1004, 1, 1, 0, 0, 0x200000, 0x200000, 0, 512, 0, 0},
    {"NVN2 one-GOB BC3 with minimal: automatic",    1, 0x44, 0x2200, 2048, 1004, 1, 1, 0, 0, 0x200000, 0x200000, 0, 512, 4, 0},
    {"minimal R8 8x1920, 11 levels",                1, 0x01, 0x200, 8, 1920, 1, 11, 0, 0,   246784, 246784, 122880, 512, 0, 0},
    {"minimal 3D RGBA8 64x64x8: automatic",         2, 0x25, 0x200, 64, 64, 8, 1, 0, 0,     131072, 131072, 0, 512, 0, 3},
    {"minimal 3D RGBA8 64x64x9",                    2, 0x25, 0x200, 64, 64, 9, 1, 0, 0,     147456, 147456, 0, 512, 0, 0},
    {"minimal 2D array RGBA8 64x64x3, 7 levels",    4, 0x25, 0x200, 64, 64, 3, 7, 0, 0,     70656, 23552, 16384, 512, 0, 0},
    {"minimal RGB565 320x320, packaged byte 0x04",  1, 0x3c, 0x200, 320, 320, 1, 1, 0, 5,   245760, 245760, 0, 512, 4, 0},
    {"sparse DXT5 192x160, under a tile",           1, 0x48, 0x20, 192, 160, 1, 1, 0, 0,     0x10000, 0x10000, 0, 0x10000, 2, 0},
    {"sparse DXT1 384x384, narrower than a tile",   1, 0x45, 0x20, 384, 384, 1, 1, 0, 0,     0x20000, 0x20000, 0, 0x10000, 4, 0},
    {"sparse DXT5 384x384, a tile wide",            1, 0x48, 0x20, 384, 384, 1, 1, 0, 0,     0x40000, 0x40000, 0, 0x10000, 3, 0},
    {"sparse BGRA8 1350x270",                       1, 0x9c, 0x20, 1350, 270, 1, 1, 0, 0,    0x210000, 0x210000, 0, 0x10000, 4, 0},
    // COMPRESSIBLE (0x8). The first is a game's own arithmetic (STEINS;GATE ELITE asserts it, GitHub issue #4406); the others follow deko3d's rule (dk_image.cpp, pickImageMemoryKind), not a driver run:
    // a compressible memory kind pads the whole storage, not each layer, to 64 KB; 8- and 16-bit colour has no such kind, linear storage none at all
    {"compressible RGBA8 960x540 (STEINS;GATE)",    1, 0x25, 0xc, 960, 540, 1, 1, 0, 0,      0x260000, 0x258000, 0, 0x10000, 4, 0},
    {"the same, not compressible",                  1, 0x25, 0x4, 960, 540, 1, 1, 0, 0,      0x258000, 0x258000, 0, 512, 4, 0},
    {"compressible RGBA8 4x4",                      1, 0x25, 0x8, 4, 4, 1, 1, 0, 0,          0x10000, 512, 0, 0x10000, 0, 0},
    {"compressible RGBA8 128x128, already whole",   1, 0x25, 0x8, 128, 128, 1, 1, 0, 0,      0x10000, 0x10000, 0, 0x10000, 4, 0},
    {"compressible RGBA8 64x64, 7 levels",          1, 0x25, 0x8, 64, 64, 1, 7, 0, 0,        0x10000, 0x5c00, 0x4000, 0x10000, 3, 0},
    {"compressible RGBA8 array 64x64x12, 7 levels", 4, 0x25, 0x8, 64, 64, 12, 7, 0, 0,       0x50000, 0x6000, 0x4000, 0x10000, 3, 0},
    {"compressible RGBA8 cube 64x64",               8, 0x25, 0x8, 64, 64, 1, 1, 0, 0,        0x20000, 0x4000, 0, 0x10000, 3, 0},
    {"compressible RGBA8 3D 32^3",                  2, 0x25, 0x8, 32, 32, 32, 1, 0, 0,       0x20000, 0x20000, 0, 0x10000, 0, 4},
    {"compressible R32F 1D 64",                     0, 0x0a, 0x8, 64, 1, 1, 1, 0, 0,         0x10000, 0x800, 0, 0x10000, 0, 0},
    {"compressible RGBA16F 64x64",                  1, 0x29, 0x8, 64, 64, 1, 1, 0, 0,    0x10000, 0x8000, 0, 0x10000, 3, 0},
    {"compressible BC3 64x64",                      1, 0x44, 0x8, 64, 64, 1, 1, 0, 0,        0x10000, 0x1000, 0, 0x10000, 1, 0},
    {"compressible R8 64x64",                       1, 0x01, 0x8, 64, 64, 1, 1, 0, 0,        0x1000, 0x1000, 0, 512, 3, 0},
    {"compressible RG8 64x64",                      1, 0x0d, 0x8, 64, 64, 1, 1, 0, 0,        0x2000, 0x2000, 0, 512, 3, 0},
    {"compressible stencil S8 64x64",               1, 0x31, 0x8, 64, 64, 1, 1, 0, 0,        0x10000, 0x1000, 0, 0x10000, 3, 0},
    {"compressible depth D16 64x64",                1, 0x32, 0x8, 64, 64, 1, 1, 0, 0,        0x10000, 0x2000, 0, 0x10000, 3, 0},
    {"compressible depth D32F 64x64",               1, 0x34, 0x8, 64, 64, 1, 1, 0, 0,        0x10000, 0x4000, 0, 0x10000, 3, 0},
    {"compressible depth D32FS8 64x64",             1, 0x36, 0x8, 64, 64, 1, 1, 0, 0,        0x10000, 0x8000, 0, 0x10000, 3, 0},
    {"compressible linear RT RGBA8 16x16",          1, 0x25, 0x48, 16, 16, 1, 1, 128, 0,     2048, 2048, 0, 128, 0, 0},
    {"compressible linear RGBA8 16x16",             1, 0x25, 0x18, 16, 16, 1, 1, 64, 0,      1024, 1024, 0, 32, 0, 0},
    {"compressible texture buffer RGBA8",           10, 0x25, 0x8, 1000, 1, 1, 1, 0, 0,      4000, 4000, 0, 4, 0, 0},
    {"compressible sparse RGBA8 512x512",           1, 0x25, 0x28, 512, 512, 1, 1, 0, 0,     0x100000, 0x100000, 0, 0x10000, 4, 0},
};

int main(void) {
    int fail = 0, n = (int)(sizeof driver / sizeof *driver);
    for (int i = 0; i < n; i++) {
        const shape_t *c = &driver[i];
        nvn_texdesc d = {.target = c->target, .format = c->format, .flags = c->flags, .width = c->w, .height = c->h, .depth = c->depth, .levels = c->levels, .stride = c->stride, .pkg_layout = c->pkg};
        nvn_texlayout l; nvn_tex_layout(&d, &l);
        uint64_t off1 = c->levels > 1 ? nvn_tex_level_offset(&d, 1) : 0;
        if (l.size != c->size || l.layer_size != c->layer || off1 != c->off1 || l.align != c->align || l.tileH != c->th || l.tileD != c->td) {
            fail++;
            printf("FAIL %s: size %llu layer %llu level 1 at %llu align %u block %u/%u; driver %llu %llu %llu %u %u/%u\n", c->what, (unsigned long long)l.size, (unsigned long long)l.layer_size,
                   (unsigned long long)off1, l.align, l.tileH, l.tileD, (unsigned long long)c->size, (unsigned long long)c->layer, (unsigned long long)c->off1, c->align, c->th, c->td);
        }
    }
    {   // the samples count: 480x270 4-sample RGBA8 is stored as 960x540, and pads as it does
        nvn_texdesc ms = {.target = 5, .format = 0x25, .flags = 0x8, .samples = 4, .width = 480, .height = 270, .depth = 1, .levels = 1};
        nvn_texlayout l; nvn_tex_layout(&ms, &l);
        if (l.size != 0x260000 || l.layer_size != 0x258000 || l.align != 0x10000) { fail++; printf("FAIL compressible 4-sample RGBA8 480x270: size %#llx layer %#llx align %#x\n", (unsigned long long)l.size, (unsigned long long)l.layer_size, l.align); }
    }
    nvn_texdesc icon = {.target = 1, .format = 0x48, .flags = 0x20, .width = 192, .height = 160, .depth = 1, .levels = 1};
    uint32_t tw, th, td; int tiled = nvn_tex_sparse_tiles(&icon, &tw, &th, &td);
    if (tw != 256 || th != 256 || tiled) { fail++; printf("FAIL sparse DXT5 192x160: tile %ux%u texels, %d tiled levels; want 256x256, 0\n", tw, th, tiled); }
    // Storage classes: buffer/linear -> NVN_STORAGE_CLASS_BUFFER (0x100); NVN1 non-compressible block-linear -> one generic class != 0x100;
    // NVN2 (Ampere) unifies non-compressible block-linear with 0x100; compressible -> distinct from both, separated by depth/stencil vs color and bpp/samples.
    nvn_texdesc sc_buf = {.target = 0xA, .format = 0x25}, sc_lin = {.target = 1, .format = 0x25, .flags = 0x10}, sc_lrt = {.target = 1, .format = 0x25, .flags = 0x40};
    nvn_texdesc sc_rgba = {.target = 1, .format = 0x25}, sc_bc7 = {.target = 1, .format = 0x4d}, sc_crt = {.target = 1, .format = 0x25, .flags = 0x8};
    nvn_texdesc sc_crt_srgb = {.target = 1, .format = 0x38, .flags = 0x8}, sc_drt = {.target = 1, .format = 0x34, .flags = 0x8};
    nvn_texdesc sc_ms4 = {.target = 5, .format = 0x25, .flags = 0x8, .samples = 4};
    int c_buf = nvn_tex_storage_class(&sc_buf, 0), c_lin = nvn_tex_storage_class(&sc_lin, 0), c_lrt = nvn_tex_storage_class(&sc_lrt, 0);
    int c_rgba = nvn_tex_storage_class(&sc_rgba, 0), c_bc7 = nvn_tex_storage_class(&sc_bc7, 0);
    int c_rgba2 = nvn_tex_storage_class(&sc_rgba, 1), c_bc7_2 = nvn_tex_storage_class(&sc_bc7, 1);
    int c_crt = nvn_tex_storage_class(&sc_crt, 1), c_crt_srgb = nvn_tex_storage_class(&sc_crt_srgb, 1), c_drt = nvn_tex_storage_class(&sc_drt, 1), c_ms4 = nvn_tex_storage_class(&sc_ms4, 1);
    int sc_ok = c_buf == 0x100 && c_lin == 0x100 && c_lrt == 0x100 && c_rgba != 0x100 && c_rgba == c_bc7 &&
                c_rgba2 == 0x100 && c_bc7_2 == 0x100 &&
                c_crt != 0x100 && c_crt != c_rgba && c_crt == c_crt_srgb && c_drt != 0x100 && c_drt != c_rgba && c_drt != c_crt && c_ms4 != c_crt;
    if (!sc_ok) { fail++; printf("FAIL storage classes: buf=%#x lin=%#x lrt=%#x rgba=%#x bc7=%#x rgba2=%#x bc7_2=%#x crt=%#x srgb=%#x drt=%#x ms4=%#x\n", c_buf, c_lin, c_lrt, c_rgba, c_bc7, c_rgba2, c_bc7_2, c_crt, c_crt_srgb, c_drt, c_ms4); }
    printf("t_tex_layout: %d of %d shapes match\n", n + 3 - fail, n + 3);
    return fail != 0;
}
