// Fixed texture capacity, variable 16:9 game viewport. Only the opt-in Mac
// window uses this policy. All sizes below are physical pixels, never points.
#pragma once
#include <stdint.h>

typedef struct {
    unsigned stock, scene, ratio;      // original width, scene at 100%, largest supported upscale
    unsigned capacity;                // width reserved at boot
    float scale;                      // player's existing Render Scale
} dm_canvas_policy;

static inline unsigned dm_canvas_fit(unsigned w, unsigned h) {
    unsigned n = w / 16 < h / 9 ? w / 16 : h / 9;
    return n * 16;
}

static inline uint64_t dm_canvas_extent(unsigned width) {
    return (uint64_t)width | ((uint64_t)(width / 16 * 9) << 32);
}

static inline unsigned dm_canvas_target(dm_canvas_policy p, int fullscreen, unsigned w, unsigned h) {
    unsigned wanted = dm_canvas_fit(w, h);
    // Do not force a scene above its requested size to meet the scaler's
    // minimum input. A larger screen connected later may exceed capacity.
    if (!fullscreen || !wanted || wanted > p.capacity || wanted > p.scene * p.scale * p.ratio)
        return p.stock;
    return wanted;
}
