# The frame clock uses the mode byte for both the present interval and the simulation step.
# Mode 0 is one 60 Hz tick per frame; mode 1 is two. Keep the engine's own timing paths.

MATCH_CUTS = {'main': [
    {
        'name': 'Legends Z-A native 60 fps mode',
        'size': 0x17c,
        'fingerprints': ['3318c40b3f6070a656a2fe7719559b16c3f67b6f65ec3b87a44b51d5d2b303b3'],
        'cuts': [(0x78, '3481c039', 'f4031f2a', 'select one vsync in the frame clock')],
    },
]}

BINDING = [
    {'what': 'Legends Z-A native 60 fps mode', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the same game clock input controls presentation and simulation. The host and SDK see the resulting present interval",
     'checked': "one complete frame-clock function match in Z-A 1.0.0 and 2.0.2. Scarlet 1.0.0 and 4.0.0 have no matching function body"},
]
