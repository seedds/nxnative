#include "curve_geom.h"
#include <math.h>

// The tight end of the slider. t = 1, about 115 degrees across a 1.6 m TV.
#define DM_CURVE_TIGHT_MM 800.f
// Just short of a full turn. A cinema-width screen at the tight radius stays under this; a wider one shrinks instead of passing through itself.
#define DM_CURVE_ARC_MAX (0.95f * 2.f * 3.14159265f)

float dm_curve_radius_mm(float t) {
    if (!(t > 0.f)) return 0.f;
    if (t > 1.f) t = 1.f;
    return DM_CURVE_TIGHT_MM / t;
}

float dm_curve_arc(float width_mm, float radius_mm) {
    if (!(width_mm > 0.f) || !(radius_mm > 0.f)) return 0.f;
    float arc = width_mm / radius_mm;
    if (arc > DM_CURVE_ARC_MAX) arc = DM_CURVE_ARC_MAX;
    return arc;
}

dm_curve_point dm_curve_map(float u, float v, float width_mm, float height_mm, float radius_mm) {
    float y = (0.5f - v) * height_mm;
    if (!(radius_mm > 0.f)) return (dm_curve_point){ (u - 0.5f) * width_mm, y, 0.f };
    float arc = dm_curve_arc(width_mm, radius_mm);
    float theta = (u - 0.5f) * arc;
    return (dm_curve_point){ radius_mm * sinf(theta), y, radius_mm * (1.f - cosf(theta)) };
}

dm_curve_uv dm_curve_hit(float x, float y, float z, float width_mm, float height_mm, float radius_mm) {
    dm_curve_uv o = {0, 0, 0};
    if (!(width_mm > 0.f) || !(height_mm > 0.f)) return o;
    float u, v = 0.5f - y / height_mm;
    if (!(radius_mm > 0.f)) u = x / width_mm + 0.5f;
    else {
        float arc = dm_curve_arc(width_mm, radius_mm);
        if (!(arc > 0.f)) return o;
        float theta = atan2f(x, radius_mm - z);
        u = theta / arc + 0.5f;
    }
    // [0, 1), with a hair of slack so the left and top edges survive float round-trip. The far edges stay outside, matching the touch screen's [0, 1).
    const float slack = 1e-4f;
    if (u < -slack || u >= 1.f || v < -slack || v >= 1.f) return o;
    if (u < 0.f) u = 0.f;
    if (v < 0.f) v = 0.f;
    o.u = u; o.v = v; o.hit = 1;
    return o;
}

int dm_vision_dim_default(void) { return 1; }
int dm_vision_curve_default(void) { return 0; }
float dm_vision_radius_default(void) { return DM_CURVE_TIGHT_MM / 1800.f; }
int dm_vision_ornament_shown(int controller_connected) { return !controller_connected; }

float dm_vision_preset_width_mm(int preset) {
    if (preset == 0) return 800.f;
    if (preset == 2) return 3200.f;
    return 1600.f;
}

void dm_vision_bar_mm(float *w, float *h) {
    if (w) *w = 720.f;
    if (h) *h = 160.f;
}
