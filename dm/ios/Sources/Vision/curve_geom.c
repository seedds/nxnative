#include "curve_geom.h"
#include <math.h>

float dm_curve_arc_for_amount(float amount) {
    if (!(amount > 0.f)) return 0.f;
    if (amount > 1.f) amount = 1.f;
    return amount * DM_CURVE_ARC_MAX_RAD;
}

float dm_curve_radius_for(float width_mm, float amount) {
    float arc = dm_curve_arc_for_amount(amount);
    if (!(width_mm > 0.f) || !(arc > 0.f)) return 0.f;
    return width_mm / arc;
}

float dm_curve_arc(float width_mm, float radius_mm) {
    if (!(width_mm > 0.f) || !(radius_mm > 0.f)) return 0.f;
    float arc = width_mm / radius_mm;
    return arc > DM_CURVE_ARC_MAX_RAD ? DM_CURVE_ARC_MAX_RAD : arc;
}

float dm_curve_depth_mm(float width_mm, float radius_mm) {
    float arc = dm_curve_arc(width_mm, radius_mm);
    if (!(arc > 0.f)) return 0.f;
    return radius_mm * (1.f - cosf(arc * 0.5f));
}

float dm_curve_amount_within(float width_mm, float depth_mm) {
    if (!(width_mm > 0.f) || !(depth_mm > 0.f)) return 0.f;
    if (dm_curve_depth_mm(width_mm, dm_curve_radius_for(width_mm, 1.f)) <= depth_mm) return 1.f;
    float lo = 0.f, hi = 1.f;   // depth grows with the amount, so bisect
    for (int i = 0; i < 32; i++) {
        float mid = 0.5f * (lo + hi);
        if (dm_curve_depth_mm(width_mm, dm_curve_radius_for(width_mm, mid)) <= depth_mm) lo = mid; else hi = mid;
    }
    return lo;
}

dm_curve_point dm_curve_map(float u, float v, float width_mm, float height_mm, float radius_mm) {
    float y = (0.5f - v) * height_mm;
    float arc = dm_curve_arc(width_mm, radius_mm);
    if (!(arc > 0.f)) return (dm_curve_point){ (u - 0.5f) * width_mm, y, 0.f };
    float theta = (u - 0.5f) * arc;
    return (dm_curve_point){ radius_mm * sinf(theta), y, radius_mm * (1.f - cosf(theta)) };
}

dm_curve_uv dm_curve_hit(float x, float y, float z, float width_mm, float height_mm, float radius_mm) {
    dm_curve_uv o = {0, 0, 0};
    if (!(width_mm > 0.f) || !(height_mm > 0.f)) return o;
    float u, v = 0.5f - y / height_mm;
    float arc = dm_curve_arc(width_mm, radius_mm);
    if (!(arc > 0.f)) u = x / width_mm + 0.5f;
    else u = atan2f(x, radius_mm - z) / arc + 0.5f;
    // [0, 1), with a hair of slack so the left and top edges survive a float round-trip. The far edges stay outside, matching the touch screen's [0, 1).
    const float slack = 1e-4f;
    if (u < -slack || u >= 1.f || v < -slack || v >= 1.f) return o;
    o.u = u < 0.f ? 0.f : u;
    o.v = v < 0.f ? 0.f : v;
    o.hit = 1;
    return o;
}
