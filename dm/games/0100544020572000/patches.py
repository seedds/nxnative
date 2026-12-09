"""Select Atelier Yumia's one-tick graphics and engine interval at 60 fps."""

from nso_match import MatchError


def check_refresh_reader(module, start):
    # Confirm the neighboring reader of the refresh rate in the same object.
    refresh_reader = bytes.fromhex('088042b9280000b9c0035fd6')
    if module.image[start - len(refresh_reader):start] != refresh_reader:
        raise MatchError('expected the native refresh-rate reader before the interval reader')


native_interval = 'Atelier Yumia native 60 Hz interval'

# At 60 fps, translate two ticks to one before the original select handles
# the disable flag. Keep explicit zero, one and three ticks as written.
# ldr w9, [x0, #0x284]; cmp w9, #2; csinc w9, w9, wzr, ne; cmp w8, #0
MATCH_CUTS = {'main': [{
    'name': native_interval,
    'fps_60': True,
    'size': 24,
    'fingerprints': [
        '32d22f706f7246d094e52d1fb210825de4cdb6afcd91c86ed0a4ba434b25ab15',  # 1.0.0, flag at +0x288
        '84a5d598d596ebdbcb339eee2e5ca15fec110d5491d4eb72dd61a03e4aed5501',  # 1.2.1, flag at +0x28c
    ],
    'check': check_refresh_reader,
    'cuts': [(4, '1f010071098442b9', '098442b93f09007129159f1a1f010071', native_interval)],
}]}

BINDING = [
    {'what': native_interval, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'unique interval-reader matches with the adjacent refresh-rate reader in 1.0.0 and 1.2.1',
     'why': 'the title uses this interval for NVN presentation and engine timing. Selecting one tick here also covers later settings writes and preserves the original mode.'},
]
