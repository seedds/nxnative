"""Keep Pokémon Sword's cutscenes in step at 60 Hz."""
import struct

from engine_patches import sword_shield_scheduler
from nso_asm import CMPR, LDRX

# The .bseq clock counts 60 ticks per second. Only change the running increment
# (add w8, w8, #2 → #1), leaving the pause checks and the initial reset intact.
cutscene_clock = {
    'size': 0x68,
    'fingerprints': ['e636c5237b31a97bb73c7fc856da00a2d605fdca7011ea2bc148fb96148d1f91'],
    'cuts': [(0x54, '08090011', '08050011', 'advance cutscenes by one tick per update at 60 fps')],
}


def _name_in_x11(name):
    # The material binder's FNV-1a variant has its own offset basis.
    value = 0xcbf29ce484222645
    for byte in name.encode('ascii'):
        value = ((value ^ byte) * 0x100000001b3) & 0xffffffffffffffff
    return [0xd280000b | ((value & 0xffff) << 5),  # movz x11, low halfword
            *(0xf280000b | (part << 21) | (((value >> (16 * part)) & 0xffff) << 5) for part in (1, 2, 3))]


def _stadium_sampling():
    # x9 is the float track. Its +0x50 byte selects the integer frame already
    # computed by the sampler. Keep w8 for every other track. x10, x11 and
    # NZCV are dead here, immediately after the interpolation setting lookup.
    words = [
        LDRX(10, 9, 0x10 // 8),  # material name
        *_name_in_x11('a_pl0110_audience00_a_pl0110'), CMPR(10, 11),
        *_name_in_x11('a_t0301_g0110_audience_poke01_a_pl0110'), 0xfa4b1144,  # ccmp x10, x11, #4, ne
        *_name_in_x11('a_pl0110_flag01'), 0xfa4b1144,  # keep Z set on any match
        LDRX(10, 9, 0x30 // 8),  # parameter name
        *_name_in_x11('TranslateV0'), 0xfa4b0140,  # ccmp x10, x11, #0, eq
        0x1a9f1508,  # csinc w8, w8, wzr, ne
        0x39014128,  # strb w8, [x9, #0x50]
    ]
    return struct.pack(f'<{len(words)}I', *words).hex()


stadium_sampling = {
    'size': 0x10c0,
    'fingerprints': ['874219f6e70346df82d560c73e54bb40a69758b94f2d830bef30ab8a1c2cdc3a'],
    'cuts': [(0xbe0, '28410139', _stadium_sampling(), 'sample stadium crowd and flag atlas rows at whole animation frames')],
}

# Require all five functions together. Shield keeps the shared rule unchanged.
sword_scheduler = {
    **sword_shield_scheduler,
    'name': 'Pokémon Sword 60 Hz scheduler and cutscenes',
    'functions': [*sword_shield_scheduler['functions'], cutscene_clock, stadium_sampling],
}
MATCH_CUTS = {'main': [sword_scheduler]}
BINDING = [{
    'what': sword_scheduler['name'], 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
    'checked': 'Sword 1.3.2 matches all five functions and both scheduler periods',
    'why': 'At 60 fps the sequence clock needs one tick per update and the stadium crowd and flags must select whole texture atlas rows.',
}]
