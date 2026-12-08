"""Use the shared BF2 player camera timing correction for Xenoblade Chronicles 2."""
from engine_patches import bf2_camera_binding, bf2_camera_step

MATCH_STUBS = {'main': [bf2_camera_step]}
BINDING = bf2_camera_binding
