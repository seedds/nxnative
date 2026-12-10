# The game requests one display tick per frame by default and can still push
# its own interval for a scene. Change the active value and its saved defaults together.
MATCH_CUTS = {'main': [
    {
        'name': 'Yakuza Kiwami 60 fps gameplay default',
        'size': 0x1310,
        'fingerprints': [
            '050c3d0e650152c31559583b3ff4e48bfa35f2b99306948874146e00a1e53f1c',  # 1.00
            'b7dae50ad6e5799634f1861cfcc01bedcd7a37975db92627083c77a224ec17db',  # 1.01
        ],
        'cuts': [
            (0x44, '480080f2', '280080f2', 'start with a one-tick interval'),
            (0xc44, '49008052', '29008052', 'seed the interval stack with the one-tick default'),
        ],
    },
]}

BINDING = [
    {'what': 'Yakuza Kiwami 60 fps gameplay default', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': '1.00 and 1.01 initializer, interval stack and callback traced',
     'why': 'The title owns the default. Its normal pacing and explicit scene requests reach the SDK and host through the same NVN call.'},
]
