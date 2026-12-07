"""Use the shared SONIC FORCES render divisor rule."""
from engine_patches import sonic_forces_render_binding, sonic_forces_render_divisor

MATCH_CUTS = {'main': [sonic_forces_render_divisor]}
BINDING = sonic_forces_render_binding
