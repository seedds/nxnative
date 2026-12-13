"""Crysis 3 Remastered: shorten the renderer's independent frame limit."""

# Keep the low half (0x3958) and change the high half of 0.022f to
# 0x3c87 for 16.51 ms. The engine still sleeps for the time remaining.
period = 'CryEngine render period: 22 to 16.51 ms'
MATCH_CUTS = {'main': [
    {'name': period, 'size': 7832,
     'fingerprints': ['69dcbf451eeb2948a89d60c56a0b599fac7b321cd6cf02c70ed36955af24f4f8'],
     'cuts': [(84, '8896a772', 'e890a772', period)]},
]}

BINDING = [
    {'what': period, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'one constructor fingerprint shared by v0 and 1.3.0, timed Basic Training on 1.3.0',
     'why': 'the renderer limit works together with sys_maxfps in engine/config/nx.cfg. Other CryEngine titles use different settings files or frame periods'},
]
