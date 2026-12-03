from functools import partial
from struct import unpack_from

from loader_census import adrp
from nso_match import MatchError


def check_frame_rates(module, start, mode_load):
    # The fingerprint normalizes ADRP and its low offset. Check the two rates
    # at the relocated table before selecting the second entry.
    table_page = start + mode_load - 8
    page, low = unpack_from('<II', module.image, table_page)
    table = adrp(page, table_page)[1] + ((low >> 10) & 0xfff)
    if table < module.text_end or module.image[table:table + 8] != bytes.fromhex('1e0000003c000000'):
        raise MatchError('the native frame-rate table does not contain 30 and 60')


MATCH_CUTS = {'main': [
    # Select mode 1 in the game initializer before it sets the KTGL task rate.
    # The same byte selects the game's timing tables. Set NVN's startup
    # interval with it so the task and renderer operate at the same cadence.
    {'name': 'native 60 fps timing', 'functions': [
        {'size': 0x6324,
         'fingerprints': ['83567dfff3fac87426b07bb1853a7cb3502c49e58e13882eb9b46eb10eb4500a'],
         'cuts': [(0x13ac, '4a00c0f2', '2a00c0f2', 'initialize NVN with a one-refresh interval')]},
        {'size': 0x5bb8,
         'fingerprints': ['889d1c0168b6058cfa75921d6118372113aee281f2c6e339991dbedcc82e0226'],
         'check': partial(check_frame_rates, mode_load=0x4c90),
         'cuts': [(0x4c90, '08014739', '2a008052', 'select timing mode 1'),
                  (0x4c9c, '1f09007108319f9a', '0a010739e8030a2a', 'publish the mode and pass its table index to the scheduler')]},
    ]},
    {'name': 'native 60 fps timing', 'functions': [
        {'size': 0x6200,
         'fingerprints': ['55b21fd0c0c99f0548b414899faeb374f2d7a1114f180186741a209f105891c3'],
         'cuts': [(0x114c, '4a00c0f2', '2a00c0f2', 'initialize NVN with a one-refresh interval')]},
        {'size': 0x5b14,
         'fingerprints': ['0a0bc25f689a43fd457f89670636eb7cfc85e2d3e3b94b8a0ee749dc053451e6'],
         'check': partial(check_frame_rates, mode_load=0x4ca0),
         'cuts': [(0x4ca0, '08815039', '2a008052', 'select timing mode 1'),
                  (0x4cac, '1f09007108319f9a', '0a811039e8030a2a', 'publish the mode and pass its table index to the scheduler')]},
    ]},
]}

BINDING = [
    {'what': 'native 60 fps timing', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': 'The title selects its own timing mode and NVN startup interval. Both functions must match before either changes.',
     'checked': 'the base 1.0.0 and update 1.1.3 startup functions and their 30/60 timing table'},
]
