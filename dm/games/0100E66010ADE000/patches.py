"""Crysis Remastered: allow a 60 Hz render thread alongside sys_maxfps."""

# Keep the low half of 0.022f (0x3958). Changing the high half from
# 0x3cb4 to 0x3c87 gives 16.51 ms, just under the 60 Hz interval.
period = 'CryEngine render period: 22 to 16.51 ms'
MATCH_CUTS = {'main': [
    # 1.8.0 and v0 initialize the same field at +0x8c8.
    {'name': period, 'size': 4600,
     'fingerprints': ['67a5f935393ccb2666b01db5e48d116a164bcf8b41d51ede4bfdcacb75477d55'],
     'cuts': [(76, '8896a772', 'e890a772', period)]},
    {'name': period, 'size': 5020,
     'fingerprints': ['91f40664856e00c5aef63b8bb229312becf7fa53fddb41cd0c040443513fff2f'],
     'cuts': [(112, '8896a772', 'e890a772', period)]},
]}

BINDING = [
    {'what': period, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'unique renderer constructors in 1.8.0 and v0, timed Contact skydive on 1.8.0',
     'why': 'requires the matching sys_maxfps change. A renderer match alone cannot establish correct simulation timing in other games'},
]
