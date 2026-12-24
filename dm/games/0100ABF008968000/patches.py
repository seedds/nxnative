"""Keep Pokémon Sword's scheduler and cutscene clock in step."""
from engine_patches import sword_shield_scheduler

# The .bseq clock counts 60 ticks per second. Only change the running increment
# (add w8, w8, #2 → #1), leaving the pause checks and the initial reset intact.
cutscene_clock = {
    'size': 0x68,
    'fingerprints': ['e636c5237b31a97bb73c7fc856da00a2d605fdca7011ea2bc148fb96148d1f91'],
    'cuts': [(0x54, '08090011', '08050011', 'advance cutscenes by one tick per update at 60 fps')],
}

# Require all four functions together. Shield keeps the shared rule unchanged.
sword_scheduler = {
    **sword_shield_scheduler,
    'name': 'Pokémon Sword 60 Hz scheduler and cutscene clock',
    'functions': [*sword_shield_scheduler['functions'], cutscene_clock],
}
MATCH_CUTS = {'main': [sword_scheduler]}
BINDING = [{
    'what': sword_scheduler['name'], 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
    'checked': 'Sword 1.3.2 matches all four functions and both scheduler periods',
    'why': 'The cutscene clock adds two ticks per update independently of the scheduler period. At 60 fps it needs one tick per update.',
}]
