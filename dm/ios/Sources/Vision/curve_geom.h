// Curved-window geometry for the visionOS front (front_vision.m, the RealityKit mesh). One implementation, so the mesh, the pinch hit test and the unit test agree.
// Slider t is 0..1: 0 is a flat card (radius 0) and any other t is a partial cylinder of radius 800/t millimetres, so t = 1 is 800 mm and the gentle default 800/1800 is about 1800 mm.
// The width is the arc length. The arc is capped below a full turn so the sheet cannot meet itself; the radius stays put and the drawn width shrinks. Coordinates are millimetres, origin at the
// screen centre, +x right, +y up, +z toward the person (the edges come forward). RealityKit is metres; the caller divides by 1000.
#pragma once
#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct { float x, y, z; } dm_curve_point;
typedef struct { float u, v; int hit; } dm_curve_uv;

float dm_curve_radius_mm(float t);
// Arc in radians for a screen width_mm wide. 0 when the screen is a plane. Capped so the sheet cannot self-intersect.
float dm_curve_arc(float width_mm, float radius_mm);
// Picture UV (u right, v down, both 0..1) to a point. A plane when radius_mm is 0. Uses dm_curve_arc, so a clamped arc is the one the hit test inverts.
dm_curve_point dm_curve_map(float u, float v, float width_mm, float height_mm, float radius_mm);
// Inverse of dm_curve_map. hit is 0 when the point is off the screen (u or v outside [0, 1)).
dm_curve_uv dm_curve_hit(float x, float y, float z, float width_mm, float height_mm, float radius_mm);

// Shared with the Swift window so the two cannot drift. Dim is on and curvature is off until the person changes them.
int dm_vision_dim_default(void);
int dm_vision_curve_default(void);
float dm_vision_radius_default(void);   // the gentle wrap, as a slider t
// The bottom ornament stays out of the way once a physical controller is connected.
int dm_vision_ornament_shown(int controller_connected);
// Preset widths in millimetres: 0 desk, 2 cinema, anything else the TV.
float dm_vision_preset_width_mm(int preset);
void dm_vision_bar_mm(float *w, float *h);   // the glass control bar left once the picture moves onto the mesh

#ifdef __cplusplus
}
#endif
