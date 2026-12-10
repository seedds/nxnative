"""Select Undertale's GameMaker startup rate from the frame-rate setting."""

startup_rate = 'Undertale GameMaker startup rate'

# The GEN8 reader widens the incoming FPS to a double, caches it and passes it
# to the runner's clock setter. At the conversion, d1 and NZCV are dead before
# the setter call. Translate 30 to 60 and preserve other inputs from the data.
# fcvt d0, s0; fmov d1, #30.0; fcmp d0, d1; fadd d1, d1, d1; fcsel d0, d1, d0, eq
MATCH_CUTS = {'main': [{
    'name': startup_rate,
    'size': 0x480,
    'fingerprints': ['5e97b8e64c9d6e22af1fbd9eb9edd4b9f5f6a1126186b3cf44ee22e97d1a3d23'],
    'fps_60': True,
    'cuts': [(0x43c, '00c0221e', '00c0221e01d0671e0020611e2128611e200c601e', startup_rate)],
}]}

BINDING = [{
    'what': startup_rate,
    'now': 'game',
    'goal': 'game',
    'purpose': 'frame rate',
    'checked': 'one matching GEN8 reader and the same clock setter in 1.09 and 1.11',
    'why': ('Undertale opts in to a faster simulation, which also advances frame-counted game logic faster. '
            'The function fingerprint avoids a build ID, and the 30 fps selection runs the original reader.'),
}]
