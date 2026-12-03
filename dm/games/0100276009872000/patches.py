# The engine uses one byte to select the frame limiter and animation step together.
# Select its one-vsync, half-step mode at startup and when setting up a scene.
MATCH_CUTS = {'main': [
    {
        'name': 'Ōkami HD native 60 Hz timing',
        'functions': [
            {
                'size': 0xac4,
                'fingerprints': ['17033fc96217adac813ffd2d9ac0b123dd1155a2d68c2974536ffd0f0bda09ee'],
                'cuts': [(0x60c, 'e8031f32', 'e8030032', 'select 60 Hz when setting up a scene')],
            },
            {
                'size': 0x164,
                'fingerprints': ['2b9b6d39c03e279e84a5534a92a057a3ff3a181dbc0d3be32bf0546e3105548f'],
                'cuts': [(0x140, 'e8031f32', 'e8030032', 'select 60 Hz at startup and reset')],
            },
        ],
    },
]}

BINDING = [
    {'what': 'Ōkami HD native 60 Hz timing', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': '1.0.0 startup and scene setup, limiter, animation and frame-counted timing consumers verified by disassembly',
     'why': 'Ōkami sets a game-owned clock and animation step behind its one-refresh NVN window. Both mode selectors must match to carry the default across updates.'},
]
