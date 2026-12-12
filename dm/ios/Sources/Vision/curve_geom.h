// The curved screen's shape, shared by the visionOS mesh (CurvedScreen.swift) and its touch hit test, and tested without a headset (tests/t_curve_geom.c).
// Millimetres. The screen centre is the origin, +x right, +y up, +z toward the person: the edges come forward, as on a curved monitor.
// The picture keeps its flat size along the arc, so the curved screen is as tall as the flat one and slightly narrower.
#pragma once

#ifdef __cplusplus
extern "C" {
#endif

typedef struct { float x, y, z; } dm_curve_point;
typedef struct { float u, v; int hit; } dm_curve_uv;

// The strongest wrap, in radians across the picture's width (amount 1). 100 degrees, about the wrap of a 1000R monitor seen from its centre.
#define DM_CURVE_ARC_MAX_RAD 1.7453293f

// Amount 0..1 (the Settings slider) to the arc across the picture. 0, negative or NaN is flat; above 1 is clamped.
float dm_curve_arc_for_amount(float amount);
// Radius in mm for a picture width_mm wide at that amount. 0 is a plane.
float dm_curve_radius_for(float width_mm, float amount);
// Arc in radians for width_mm at radius_mm. 0 when the screen is a plane.
float dm_curve_arc(float width_mm, float radius_mm);
// How far the edges come forward of the centre (z of u = 0 and u = 1). 0 for a plane.
float dm_curve_depth_mm(float width_mm, float radius_mm);
// The largest amount whose depth stays within depth_mm for this width. 1 when even the strongest wrap fits.
float dm_curve_amount_within(float width_mm, float depth_mm);
// Picture UV (u right, v down, both 0..1) to a point on the screen.
dm_curve_point dm_curve_map(float u, float v, float width_mm, float height_mm, float radius_mm);
// Inverse of dm_curve_map. hit is 0 when the point is off the picture (u or v outside [0, 1)).
dm_curve_uv dm_curve_hit(float x, float y, float z, float width_mm, float height_mm, float radius_mm);

#ifdef __cplusplus
}
#endif
