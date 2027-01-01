"""Use the shared BF2 frame-rate timing corrections for Xenoblade Chronicles 2."""
from engine_patches import (
    bf2_camera_binding,
    bf2_camera_step,
    bf2_simulation_binding,
    bf2_simulation_step,
)

MATCH_STUBS = {'main': [bf2_camera_step, bf2_simulation_step]}
BINDING = bf2_camera_binding + bf2_simulation_binding
