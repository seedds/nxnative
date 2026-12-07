# Hedgehog Engine 2 stores a page index in the virtual offset of two texture-mip
# unmap requests, even though the NVN API takes bytes. Scale the offset by the
# same page size the engine already uses for the unmap length. Match both callers
# before changing either one. The fingerprints cover Shadow v1.00 and v1.10.
texture_unmaps = 'Hedgehog Engine 2 texture mip unmap offsets'
scale_offset = 'Convert the virtual page index to a byte offset before unmapping'

MATCH_CUTS = {'main': [{
    'name': texture_unmaps,
    'functions': [
        {'size': 0x2e0,
         'fingerprints': [
             '04f795bad02f8dc81d12c333dd5ad5df16401910f8cf4245dcc4430db16859f8',
             'f6aba861d63a5a3eb6ad82788f7369d516f15597453352eed8b1328a6d0c2c78',
         ],
         'cuts': [(0xa8, 'e803082a', '087daa9b', scale_offset)]},
        {'size': 0xee4,
         'fingerprints': [
             '599ff7ba83321704b292ec1779d5a6039c9aab025c543275d9257eae09da7bc0',
             '3b05a2676281ea3465ac2c1773543f72c9db867bf2faf3dfaddf0782c2d1d016',
         ],
         'cuts': [(0x128, 'e803082a', '087daa9b', scale_offset)]},
    ],
}]}

BINDING = [
    {'what': texture_unmaps, 'now': 'game', 'goal': 'engine', 'purpose': 'rendering',
     'why': 'the two engine functions supply page indices where NVN requires byte offsets',
     'blocked': 'the tested Sonic Frontiers build lacks both instruction sequences',
     'checked': 'both NVN unmap callers disassembled on Shadow v1.00 and v1.10'},
]
