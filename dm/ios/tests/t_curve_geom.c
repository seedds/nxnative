// The curve the visionOS mesh and its touch hit test share (dm/ios/Sources/Vision/curve_geom.c). Runs on the Mac, no headset.
#include "curve_geom.h"
#include <math.h>
#include <stdio.h>

static int fails;

static void check(int cond, const char *msg) {
    if (!cond) { fprintf(stderr, "FAIL %s\n", msg); fails++; }
}

static int near(float a, float b) { return fabsf(a - b) < 1e-3f * (1.f + fabsf(b)); }

int main(void) {
    const float w = 1280.f, h = 720.f;

    check(dm_curve_arc_for_amount(0.f) == 0.f, "amount 0 is flat");
    check(dm_curve_arc_for_amount(-1.f) == 0.f, "a negative amount is flat");
    check(dm_curve_arc_for_amount(NAN) == 0.f, "NaN is flat");
    check(near(dm_curve_arc_for_amount(1.f), DM_CURVE_ARC_MAX_RAD), "amount 1 is the strongest wrap");
    check(near(dm_curve_arc_for_amount(5.f), DM_CURVE_ARC_MAX_RAD), "amounts above 1 clamp");
    check(dm_curve_radius_for(w, 0.f) == 0.f, "flat has no radius");
    check(near(dm_curve_arc(w, dm_curve_radius_for(w, 0.5f)), 0.5f * DM_CURVE_ARC_MAX_RAD), "radius_for gives back the amount's arc");

    // Arc length stays the picture width: the curved picture is as wide along its surface as the flat one.
    float r = dm_curve_radius_for(w, 1.f);
    dm_curve_point left = dm_curve_map(0.f, 0.5f, w, h, r), right = dm_curve_map(1.f, 0.5f, w, h, r);
    check(near(r * dm_curve_arc(w, r), w), "arc length is the width");
    check(right.x - left.x < w && right.x - left.x > 0.8f * w, "the chord is a little narrower than the flat picture");
    check(near(left.z, right.z) && left.z > 0.f, "both edges come forward equally");
    check(near(left.z, dm_curve_depth_mm(w, r)), "depth is the edges' z");
    dm_curve_point centre = dm_curve_map(0.5f, 0.5f, w, h, r);
    check(near(centre.x, 0.f) && near(centre.y, 0.f) && near(centre.z, 0.f), "the centre stays at the origin");
    dm_curve_point top = dm_curve_map(0.5f, 0.f, w, h, r);
    check(near(top.y, h / 2), "height is unchanged by the curve");

    // Depth grows with the amount, and the fit search respects a depth budget.
    float last = -1.f;
    for (int i = 0; i <= 10; i++) {
        float d = dm_curve_depth_mm(w, dm_curve_radius_for(w, i / 10.f));
        check(d >= last, "depth grows with the amount");
        last = d;
    }
    float budget = 100.f;
    float fit = dm_curve_amount_within(w, budget);
    check(fit > 0.f && fit < 1.f, "a 100 mm budget limits a 1.28 m picture");
    check(dm_curve_depth_mm(w, dm_curve_radius_for(w, fit)) <= budget + 0.01f, "the fitted amount stays within the budget");
    check(dm_curve_depth_mm(w, dm_curve_radius_for(w, fit + 0.01f)) > budget, "and is the largest that does");
    check(dm_curve_amount_within(w, 10000.f) == 1.f, "a deep budget allows the strongest wrap");
    check(dm_curve_amount_within(w, 0.f) == 0.f, "no depth allows no curve");

    // Plane geometry and the hit test.
    dm_curve_point corner = dm_curve_map(0.f, 0.f, w, h, 0.f);
    check(near(corner.x, -w / 2) && near(corner.y, h / 2) && corner.z == 0.f, "plane top-left");
    float us[3] = {0.1f, 0.5f, 0.9f}, vs[3] = {0.1f, 0.5f, 0.8f};
    float radii[3] = {0.f, dm_curve_radius_for(w, 0.5f), dm_curve_radius_for(w, 1.f)};
    for (int k = 0; k < 3; k++) for (int i = 0; i < 3; i++) for (int j = 0; j < 3; j++) {
        dm_curve_point p = dm_curve_map(us[i], vs[j], w, h, radii[k]);
        dm_curve_uv hit = dm_curve_hit(p.x, p.y, p.z, w, h, radii[k]);
        if (!hit.hit || !near(hit.u, us[i]) || !near(hit.v, vs[j])) {
            fprintf(stderr, "FAIL round-trip r=%g u=%g v=%g hit=%d u'=%g v'=%g\n", radii[k], us[i], vs[j], hit.hit, hit.u, hit.v);
            fails++;
        }
    }
    check(!dm_curve_hit(w / 2, 0.f, 0.f, w, h, 0.f).hit, "u == 1 misses");
    check(!dm_curve_hit(0.f, h, 0.f, w, h, 0.f).hit, "above the picture misses");
    check(!dm_curve_hit(0.f, 0.f, 0.f, 0.f, h, 0.f).hit, "a zero-width screen never hits");
    if (!fails) printf("curve_geom: ok\n");
    return fails ? 1 : 0;
}
