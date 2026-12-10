from loader_census import addimm, adrp
from nso_asm import B
from nso_match import MatchError


name = 'native Performance mode default'
default_stores = (0x6cc, 0x760)
setting = b'uVisualFidelity:Display\0'


def find_default_stores(fn):
    # The two initialization paths name the same saved preference. The
    # fingerprint masks relocated addresses, so confirm both setting names.
    for offset in default_stores:
        page_off = offset - 24
        _, page = adrp(fn.words[page_off // 4], fn.start + page_off)
        _, _, low = addimm(fn.words[page_off // 4 + 1])
        address = page + low
        if fn.module.image[address:address + len(setting)] != setting:
            raise MatchError('the initializer does not name uVisualFidelity:Display')
    return default_stores


def performance_default(ctx):
    # The constructor defaults to Visuals (0). The game's preference loader
    # and menu can still select either mode after initialization.
    for offset in ctx.found:
        site = ctx.base + offset
        ctx.site(site, '1f0900b9')  # str wzr, [x8, #8]
        start = ctx.here()
        ctx.emit(0x5280002a)  # mov w10, #1 (scratch in both initializer paths)
        ctx.emit(0xb900090a)  # str w10, [x8, #8]
        ctx.emit(B(ctx.here(), site + 4))
        ctx.put(site, [B(site, start)], 'uVisualFidelity: default to Performance')


MATCH_STUBS = {'main': [{
    'name': name,
    'size': 0x21b4,
    'fingerprints': ['ae985fb2730a72af86e21df4e6971b22da7a24c3ac3b234ad3b5bbe7eb888d40'],
    'find': find_default_stores,
    'stub': performance_default,
    'reviewed': [default_stores],
}]}

BINDING = [
    {'what': name, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'the 1.7.86.0 preference initializer and both references to uVisualFidelity:Display',
     'why': "The game's own Performance mode couples the native frame interval to the appropriate resolution and quality settings."},
]
