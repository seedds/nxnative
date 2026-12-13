"""Crysis 2 Remastered: halve the renderer's minimum frame duration."""

# The constructor stores 0.033f at +0xa78. Change just the exponent to
# 0.0165f, keeping the elapsed-time check and the interval-one NVN pacing.
period = 'CryEngine render period: 33 to 16.5 ms'
cut = (88, 'e8a0a772', 'e890a772', period)
MATCH_CUTS = {'main': [
    # 1.3.0 and the base game have different constructor bodies.
    {'name': period, 'size': 7476,
     'fingerprints': ['275596c999f7c245db9d4d5f5ca150125a76427c8fdf6e25ffaea6546acfa2a6'],
     'cuts': [cut]},
    {'name': period, 'size': 7452,
     'fingerprints': ['0a4f45b511f237269940bd766e3cd154c5e2176a953c10e467c4d366fcb2ea69'],
     'cuts': [cut]},
]}

BINDING = [
    {'what': period, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'unique constructor matches on v0 and 1.3.0, timed gameplay on 1.3.0',
     'why': 'the renderer sleeps independently of sys_MaxFPS and NVN already presents at interval one. Time-based gameplay was verified only for this title'},
]
