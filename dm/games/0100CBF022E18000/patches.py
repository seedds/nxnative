# FrameLock_InitModule initializes channel 0 to two vsyncs and every other channel to one.
# Its maximum feeds the engine clock and NVN presentation. Change only the default;
# FrameLock_Request still controls explicit locks. The same function matches 1.00 and 1.10.
default_frame_lock = 'Visual Concepts default frame lock 2 → 1 vsync'

MATCH_CUTS = {'main': [{
    'name': default_frame_lock,
    'size': 0x124,
    'fingerprints': ['388190153284e7479d2e54e88c415bd0610585a51b1a4c3750f2435aaa4cb62b'],
    'cuts': [(0x14, '4900c0d2', '2900c0d2', default_frame_lock)],
}]}

BINDING = [
    {'what': default_frame_lock, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'FrameLock_InitModule and its callers on 1.00 and 1.10',
     'why': 'the per-title default feeds both the engine clock and presentation, and the same function matches across builds'},
]
