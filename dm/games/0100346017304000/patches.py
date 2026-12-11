# Taiko Risshiden V DX: the game's frame-end wait competes with NVN present pacing at N = 1.
# Take the first tick and keep storing it, but leave the wait to NVN in that mode. For N = 2
# the private-battle scenes count 30 updates per second and still need the game's wait.
# Using udiv for N * tick frequency / 60 leaves room for the cmp and csel.
limiter = 'frame limiter threshold: 0 when N = 1'
threshold_cut = (
    '087c149be9e301b2291191f2087dc99b14fd45d3',
    '087c149b890780520809c99a9f060071f403889a',
    limiter,
)

# The update adds a frame-skip branch. Match the complete frame end and its direct
# callees in either form, then verify the original threshold instructions.
MATCH_CUTS = {'main': [
    # 1.1.1: function at main+0x443e8c.
    {'name': limiter, 'size': 364, 'fingerprints': ['3191958fa93fa496f5b57c61cf4a08fd6154d947f0b16f481d119ba38c28c48d'],
     'cuts': [(288, *threshold_cut)]},
    # 1.0.0: function at main+0x43e140.
    {'name': limiter, 'size': 172, 'fingerprints': ['8fda590c2f6df29ae21230a600452979e26c0972dcb738cec24130239aef1346'],
     'cuts': [(104, *threshold_cut)]},
]}

BINDING = [
    {'what': 'KTGL frame limiter threshold: 0 at one vsync a frame', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'unique function matches on 1.0.0 and 1.1.1',
     'why': 'the frame end has two reviewed forms. The 42-main inventory found this limiter only in Taiko; the host already paces its interval-1 presents'},
]
