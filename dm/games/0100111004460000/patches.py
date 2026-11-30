rate = 'SONIC FORCES 60 fps render cadence'

# The game runs two 1/60 s updates per render at its default divisor of 2.
# Render after each update by selecting 1 both at startup and when the loading
# event sets the divisor. Keep the engine's clock and its scene rate setter.
MATCH_CUTS = {'main': [
    {'name': rate, 'functions': [
        {'size': 0x190,
         'fingerprints': ['2d5627557df471674b783c04ea9a975b80ec0d5b1d608ed554044243ff3d0805',
                          'd07fad55c21b4af52ce8a564de98abb8b7e00ed55668a2b37b84d5123ef5ae8c'],
         'cuts': [(0xe4, 'e8031f32', 'e8030032', 'Start with one update per render')]},
        {'size': 0xb4,
         'fingerprints': ['d698a698b2dd9e8f066e5019a2d22f410c5ff98639876d870425a000ffa7854e'],
         'cuts': [(0x48, 'e1031f32', 'e1030032', 'Keep one update per render at load')]},
    ]},
]}

BINDING = [
    {'what': rate, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'Both functions, their call sites and the divisor stores verified in 1.0.0 and 1.1.0; the update and render cadence probed on 1.1.0',
     'why': 'The title selects the render divisor in its own startup and loading event. The host already honors its one-refresh present interval.'},
]
