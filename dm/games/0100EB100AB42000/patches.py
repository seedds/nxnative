# The Switch update loop chooses one or two 60 Hz ticks per frame. It uses that
# interval for its own clock and passes it to the render thread for NVN pacing.
# Drop the two default 30 fps conditions before the scene and movie checks.
# The earlier branch that explicitly requests one tick also stays in place.
frame_interval = 'one tick per frame when the scene allows it'

MATCH_CUTS = {'main': [
    {
        'name': frame_interval,
        'size': 0x4560,
        'fingerprints': ['51f34ce969173f6ffe1e5d18551771a1fc1cdc41c3b13a3664836bc03de4b263'],
        'cuts': [(0x2744, '8801082a', 'e8031f2a', frame_interval)],  # 1.0.0
    },
    {
        'name': frame_interval,
        'size': 0x4564,
        'fingerprints': ['32018e1fe142e2b7f78dbdc09e9c724f94dcf336eb776237c4eab22c2f320135'],
        'cuts': [(0x2748, '8801082a', 'e8031f2a', frame_interval)],  # 1.1.0
    },
]}

BINDING = [
    {'what': frame_interval, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'the rewriter found one match in each supplied build, and the 1.1.0 clock and present readers use the selected interval',
     'why': "the game's update loop owns the interval for its clock and for NVN. Trails into Reverie has a different PhyreEngine scheduler"},
]
