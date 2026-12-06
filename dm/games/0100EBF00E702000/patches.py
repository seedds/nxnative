# The game pairs its update rate with its NVN present interval. Its animation
# readers divide by the update rate, so both values must change together.
frame_rate = '60 Hz update and present modes'

MATCH_CUTS = {'main': [{
    'name': frame_rate,
    'functions': [{
        'size': 0x8b64,
        'fingerprints': ['3850ee32e187042257a3b010ff33f028ddd8ac896dba2d0db3f0ac60b93662d5'],
        'cuts': [
            (0x13e0, '0c3ea852', '0c4ea852', 'use a 60 Hz update step during the temporary rate change'),
            (0x1400, 'ed031f32', '2d008052', 'present every display tick during the temporary rate change'),
        ],
    }, {
        'size': 0x5e7c,
        'fingerprints': ['7c3fcd1eed535f48a759c5cd240e784303bd47cf0a8746b30c75dc89b48a8ab2'],
        'cuts': [(0x3c14, '69010034', '0b000014', 'select the existing 60 Hz update and present branch')],
    }],
}]}

BINDING = [
    {'what': frame_rate, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': 'the game selects a simulation rate and a matching present interval in its own mode code',
     'checked': 'paired rate writes and animation step readers in the 1.0.0 main'},
]
