"""Select Trinity's native 60 fps default for Pokémon Violet."""
from engine_patches import trinity_refresh_rate

MATCH_CUTS = {'main': trinity_refresh_rate}
BINDING = [{
    'what': 'Trinity 60 fps refresh rate', 'now': 'engine', 'goal': 'engine', 'purpose': 'frame rate',
    'why': "Violet opts into Trinity's FPS60 default. The host already honors the interval the engine requests",
    'checked': 'the refreshRate parser matches Violet 1.0.0 and 4.0.0 and Scarlet 4.0.0. Violet 4.0.0 selects a one-refresh interval and a 16.67 ms engine step on Mac',
}]
