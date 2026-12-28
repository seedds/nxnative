"""Select native 60 Hz scheduler, battle, text and input timing in Pokémon Shield."""
from engine_patches import (
    sword_shield_atlas,
    sword_shield_battle_timing,
    sword_shield_scheduler,
    sword_shield_timing_binding,
    sword_shield_ui_and_curves,
)

MATCH_CUTS = {'main': [sword_shield_scheduler, sword_shield_ui_and_curves]}
MATCH_STUBS = {'main': [sword_shield_battle_timing, sword_shield_atlas]}
BINDING = sword_shield_timing_binding
