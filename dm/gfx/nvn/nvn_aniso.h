// DM_NVN_ANISO=<2..16>: a floor on the anisotropy of the game's texture samplers (default off: the game's own value, as on the console).
// Only samplers that filter linearly in the texture and across mips take it, the ones that sample surface textures: not a nearest filter
// (lookup tables, pixel art), not a sampler without mips or clamped to one LOD (a screen-space read, where derivatives are isotropic anyway),
// not a depth comparison (shadow maps) or a min / max reduction (depth pyramids), whose results anisotropy would change. A game value above
// the floor stays.
// A sampler is separate from the textures it reads, so a raised sampler also has the game's own state, and a binding whose texture has a single mip level
// takes that (nvn_aniso_tex): with one level there is no finer level for anisotropy to choose, it can only spread the taps along the footprint's long axis,
// which a lookup table, an atlas or a screen-space read does not tolerate. Unreal Engine 4 builds its colour grading table from a 256x16 strip of 16 tiles
// (an unwrapped 16x16x16 table) through its bilinear clamp sampler: the tile follows the graded blue channel, so the coordinate jumps by a tile (16 texels)
// between neighbouring pixels, and at 8x or 16x the Apple GPU took taps across neighbouring tiles. The table came out wrong and the whole picture with it.
// Stray's shaded areas turned red (Apple M4, DM_NVN_ANISO=16: the final picture's red rose 13 / 255 on average; the 4x floor stayed clean)
#pragma once
#include <stdlib.h>

// minf: NVN minification filter (0 nearest, 1 linear, 2 / 3 nearest / linear with nearest mip, 4 / 5 with linear mips); magf: 0 nearest, 1 linear
static inline float nvn_aniso_floor(int minf, int magf, int cmp_mode, int reduction, float lod_min, float lod_max, float aniso, int floor_) {
    float lo = lod_min < 0.0f ? 0.0f : lod_min;
    if (floor_ <= 1 || magf == 0 || !(minf == 3 || minf == 5) || cmp_mode || reduction || lod_max <= lo) return aniso;
    return aniso > (float)floor_ ? aniso : (float)floor_;
}

// Whether a raised sampler keeps its floor for the texture view it reads: only with more than one mip level. levels 0 = unknown (no texture), the floor stays
static inline int nvn_aniso_tex(unsigned levels) { return levels != 1; }

// The switch's value: 0 (off) unless it is an exact integer in 2..16; read once
static inline int nvn_aniso_env(const char *e) {
    if (!e || !*e) return 0;
    char *end = NULL;
    long v = strtol(e, &end, 10);
    if (!end || *end != '\0' || v < 2 || v > 16) return 0;
    return (int)v;
}
