"""Select the native 60 Hz scheduler period in Pokémon Shield."""
from engine_patches import sword_shield_scheduler, sword_shield_scheduler_binding

MATCH_CUTS = {'main': [sword_shield_scheduler]}
BINDING = sword_shield_scheduler_binding
