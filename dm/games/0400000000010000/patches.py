"""Serialize fresh-save InitSystem before the opening scene's InitializeThread."""
from engine_patches import smo_opening_init_order, smo_opening_init_order_binding

MATCH_STUBS = {'main': [smo_opening_init_order]}
BINDING = smo_opening_init_order_binding
