"""Native 60 Hz timing and file path lifetime in Pokémon Shield."""
from engine_patches import (
    sword_shield_battle_timing,
    sword_shield_path_binding,
    sword_shield_path_lifetime,
    sword_shield_scheduler,
    sword_shield_timing_binding,
    sword_shield_ui_and_curves,
)

MATCH_CUTS = {'main': [sword_shield_scheduler, sword_shield_ui_and_curves]}
MATCH_STUBS = {'main': [sword_shield_battle_timing, sword_shield_path_lifetime]}
BINDING = [*sword_shield_timing_binding, sword_shield_path_binding]
