"""Share TotK's structural ScreenPicker lifetime fix without importing the original edition's frame-step rules."""
from engine_patches import totk_screen_pick_finalization, totk_screen_pick_finalization_binding

MATCH_STUBS = {'main': [totk_screen_pick_finalization]}
BINDING = totk_screen_pick_finalization_binding
