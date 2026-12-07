"""Select Trinity's native 60 fps default for Pokémon Violet."""
from engine_patches import trinity_refresh_rate

MATCH_CUTS = {'main': trinity_refresh_rate}
BINDING = [{
    'what': 'Trinity 60 fps refresh rate', 'now': 'engine', 'goal': 'engine', 'purpose': 'frame rate',
    'why': "Violet opts into Trinity's FPS60 default. The host already honors the interval the engine requests",
    'checked': 'the refreshRate parser matches Violet 1.0.0 and 4.0.0 and Scarlet 4.0.0. Violet 4.0.0 selects a one-refresh interval and a 16.67 ms engine step on Mac',
}, {
    'what': 'Scarlet and Violet indoor movement accumulators', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
    'why': 'Two game-owned Lua loops use a fixed 30 Hz step during indoor motion. The packer matches their typed constants and aligns them with the 60 Hz engine cadence.',
    'checked': 'both loops match on Scarlet and Violet 1.0.0 and 4.0.0. Scarlet 4.0.0 no longer flickers in the Mac bedroom while the player moves and the camera follows',
}]
