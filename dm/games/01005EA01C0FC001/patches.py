# The main loop measures elapsed time and waits until at least 1/31.5 s has
# passed, leaving headroom against missing a 30 Hz presentation deadline.
# Halve only that wait threshold for 60 Hz. The updates use the measured time.
frame_wait = 'Hedgehog Engine frame wait for 60 Hz'

MATCH_CUTS = {'main': [{
    'name': frame_wait,
    'size': 0x650,
    'fingerprints': ['0c2cc1af798fcca45089db6ab13d6e98a1439354d9fe1823e2eec09429d6fc03'],
    'cuts': [(0xec, '58a0a772', '5890a772', 'halve the minimum elapsed time before the next frame')],
}]}

BINDING = [
    {'what': frame_wait, 'now': 'game', 'goal': 'engine', 'purpose': 'frame rate',
     'why': 'the engine compares its measured time with an immediate wait threshold and updates using elapsed time',
     'blocked': 'no other supported Hedgehog Engine 1 game with this loop has been identified',
     'checked': 'frame wait loop and NVN present interval on Sonic Generations 1.01'},
]
