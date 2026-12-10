// The curve the visionOS mesh and the pinch test share (dm/ios/Sources/Vision/curve_geom.c). One run, no headset.
#include "curve_geom.h"
#include <math.h>
#include <stdio.h>

static int fails;

static void check(int cond, const char *msg) {
    if (!cond) { fprintf(stderr, "FAIL %s\n", msg); fails++; }
}

static int near(float a, float b) { return fabsf(a - b) < 1e-3f; }

int main(void) {
    check(dm_curve_radius_mm(0.f) == 0.f, "t=0 is a plane");
    check(dm_curve_radius_mm(-1.f) == 0.f, "a negative t is a plane");
    check(near(dm_curve_radius_mm(1.f), 800.f), "t=1 is 800 mm");
    check(near(dm_curve_radius_mm(800.f / 1800.f), 1800.f), "the gentle default t is 1800 mm");
    check(dm_vision_dim_default() == 1, "dimming defaults on");
    check(dm_vision_curve_default() == 0, "curvature defaults off");
    check(near(dm_vision_radius_default(), 800.f / 1800.f), "radius default is the gentle t");
    check(dm_vision_ornament_shown(0) == 1, "the bar shows with no controller");
    check(dm_vision_ornament_shown(1) == 0, "the bar hides when a controller is connected");
    check(near(dm_vision_preset_width_mm(0), 800.f), "desk");
    check(near(dm_vision_preset_width_mm(1), 1600.f), "tv");
    check(near(dm_vision_preset_width_mm(2), 3200.f), "cinema");
    check(near(dm_vision_preset_width_mm(9), 1600.f), "any other preset is the TV");
    float bw = 0.f, bh = 0.f;
    dm_vision_bar_mm(&bw, &bh);
    check(near(bw, 720.f) && near(bh, 160.f), "control bar is 720 by 160");

    dm_curve_point center = dm_curve_map(0.5f, 0.5f, 1600.f, 900.f, 0.f);
    check(near(center.x, 0.f) && near(center.y, 0.f) && near(center.z, 0.f), "plane center");
    dm_curve_point corner = dm_curve_map(0.f, 0.f, 1600.f, 900.f, 0.f);
    check(near(corner.x, -800.f) && near(corner.y, 450.f) && near(corner.z, 0.f), "plane top-left");

    float us[3] = {0.1f, 0.5f, 0.9f}, vs[3] = {0.1f, 0.5f, 0.8f};
    float radius = dm_curve_radius_mm(dm_vision_radius_default());
    for (int i = 0; i < 3; i++) for (int j = 0; j < 3; j++) {
        dm_curve_point p = dm_curve_map(us[i], vs[j], 1600.f, 900.f, radius);
        dm_curve_uv h = dm_curve_hit(p.x, p.y, p.z, 1600.f, 900.f, radius);
        if (!h.hit || !near(h.u, us[i]) || !near(h.v, vs[j])) {
            fprintf(stderr, "FAIL round-trip u=%g v=%g hit=%d u'=%g v'=%g\n", us[i], vs[j], h.hit, h.u, h.v);
            fails++;
        }
    }
    dm_curve_point flat = dm_curve_map(0.25f, 0.75f, 1600.f, 900.f, 0.f);
    dm_curve_uv back = dm_curve_hit(flat.x, flat.y, flat.z, 1600.f, 900.f, 0.f);
    check(back.hit && near(back.u, 0.25f) && near(back.v, 0.75f), "plane round-trip");
    dm_curve_uv edge = dm_curve_hit(800.f, 0.f, 0.f, 1600.f, 900.f, 0.f);   // u == 1 stays outside [0, 1)
    check(!edge.hit, "u == 1 misses");

    float cap = 0.95f * 2.f * 3.14159265f;
    check(near(dm_curve_arc(20000.f, 800.f), cap), "a very wide screen clamps the arc");
    float cinema = dm_curve_arc(3200.f, 800.f);
    check(cinema < cap && near(cinema, 4.f), "cinema at the tight radius stays under the cap");
    return fails ? 1 : 0;
}
