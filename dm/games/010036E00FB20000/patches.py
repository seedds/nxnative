"""Select the game's 60 fps cap while retaining its 30 Hz time base."""


def check_elapsed_step(module, _start):
    # The cursor now reads the frame limiter's elapsed step at sMain +0x78.
    module.locate(0x494, ['c329ad55be9be1f6e9341da0e49079012394f2c0cf3297e3610b9940ea88ce57'])


MATCH_CUTS = {'main': [
    {
        'name': 'The Great Ace Attorney Chronicles 60 fps',
        'functions': [
            {
                # Startup stores the time base at +0x48 and the cap at +0x4c in one 64-bit store.
                'size': 0xcb8,
                'fingerprints': ['6ef148f5fb23e840fa444c58c08d8a59a5d38b23715eb4f3cacf56273b5232c4'],
                'cuts': [(0xba8, '083ee8f2', '084ee8f2', 'set the game frame cap to 60')],
            },
            {
                # Examine used 60 / base rate per update. Twice the elapsed step gives the
                # same gain at 30 fps and scales with the time between updates at 60 fps.
                'size': 0x34c,
                'fingerprints': ['b30b8f7a2bb11aaf03cbc03ee2d841c5870f14b672cbd431594f02820333206a'],
                'check': check_elapsed_step,
                'cuts': [
                    (0x74, '0f4940bd', '0f7940bd', 'read the elapsed game step for the Examine cursor'),
                    (0xe8, '00182f1e', 'e0292f1e', 'use twice the elapsed step as the Examine cursor gain'),
                ],
            },
        ],
    },
]}

BINDING = [
    {'what': 'The Great Ace Attorney Chronicles 60 fps', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': '1.0.0 startup, frame limiter and Examine cursor matches',
     'why': 'Title startup sets the cap behind a one-refresh NVN window. The game cursor needs elapsed time to keep its original speed.'},
]
