// DM_NVN_LODBIAS=<-2..2>: an offset added to the LOD bias of the game's surface texture samplers (default 0: the game's own bias, as on the console).
// Negative picks finer mip levels, so textures stay sharp further away (and shimmer more where a texture has fine detail); positive picks coarser
// ones. It takes the samplers DM_NVN_ANISO raises (nvn_aniso.h): those that filter linearly in the texture and across mips, the ones that sample
// surface textures; not a nearest filter (lookup tables, pixel art), not a sampler without mips or clamped to one LOD, not a depth comparison or a
// min / max reduction. Metal adds a sampler's bias to an explicit level as well as to the LOD it computes from derivatives (t_lodbias_replay,
// Apple M4 Max: level(5) read level 4 at bias -1), as OpenGL's sampler bias does, so a pass that reads a mip chain at explicit levels through such a
// sampler reads finer levels too (reflections from prefiltered environment maps, bloom and depth-of-field chains); with a nearest mip filter the
// explicit level is rounded, so -0.5 already moves it a whole level (level(5) reads 4). A pass that reads level n + 1 of a view while writing level
// n could then read the level it writes. A texture view with a single mip level has no other level to pick. Avoiding all this would take a bias on
// the shader's implicit samples only, not the sampler's.
#pragma once
#include <stdlib.h>

// minf: NVN minification filter (0 nearest, 1 linear, 2 / 3 nearest / linear with nearest mip, 4 / 5 with linear mips); magf: 0 nearest, 1 linear.
// Returns the bias the sampler gets, clamped to Metal's range [-16, 15.99]
static inline float nvn_lodbias(int minf, int magf, int cmp_mode, int reduction, float lod_min, float lod_max, float bias, float add) {
    float lo = lod_min < 0.0f ? 0.0f : lod_min;
    if (add != 0.0f && magf != 0 && (minf == 3 || minf == 5) && !cmp_mode && !reduction && lod_max > lo) bias += add;
    return bias < -16.0f ? -16.0f : bias > 15.99f ? 15.99f : bias;
}

// The switch's value: 0 (off) unless it is a number in -2..2; read once
static inline float nvn_lodbias_env(const char *e) {
    if (!e || !*e) return 0.0f;
    char *end = NULL;
    float v = strtof(e, &end);
    if (!end || *end != '\0' || !(v >= -2.0f && v <= 2.0f)) return 0.0f;
    return v;
}
