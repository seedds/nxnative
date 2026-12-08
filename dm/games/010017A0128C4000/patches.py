rate = 'JoJo All-Star Battle R native 60 fps'

# The title's startup passes this getter's result to the engine's rate setter.
# The setter updates the UI rate and derives both the frame wait and the game
# step as 60 / rate. Match the caller too: mov w0, #30; ret is a common getter.
MATCH_CUTS = {'main': [
    {'name': rate, 'size': 8,
     'fingerprints': ['d8270115839ce26f8559dc569b6dc8e3bfb18c5974ca369ebb50b42c89c00422'],
     'called_by': {'size': size, 'fingerprints': [fingerprint], 'call': 0xfc},
     'cuts': [(0, 'c0038052', '80078052', 'Select 60 fps at startup')]}
    for size, fingerprint in (
        (0x1e8, '3dddf089b3ecdd83579414e63ea7bf0f48d28d20531c591897a753fbb511990f'),  # 1.0.0
        (0x1c8, '5d3bf32b2bdde1078e60217084c45db96730f78b22aec4fa264c2a24fecf0982'),  # 2.3.3
    )
]}

BINDING = [
    {'what': rate, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'Startup caller, getter and native rate setter checked in 1.0.0 and 2.3.3',
     'why': 'The game chooses its own startup rate. The host already presents every refresh, and the engine setter supports 60.'},
]
