# Select Bayonetta Origins' elapsed-time mode at the source.
MATCH_CUTS = {'main': [
    {
        'name': 'Bayonetta Origins 60 fps default timing',
        'size': 0x2d08,
        'fingerprints': ['ca410630cca63586aba7785cff1ada73d74c5b589f58beba6914a3b3f8415d9a'],
        # nnMain's frame loop sets bit 23 for request 0 and clears it for request 1.
        # The bit selects a fixed step and present interval 2, and duration setters halve their frame counts when it is set.
        # Clear it for the default request too. The loop then uses elapsed time and interval 1, with separate scene timing modes still available.
        'cuts': [(0xd4, '08010932', '08790812', 'select elapsed-time stepping and present interval 1 by default')],
    },
]}

BINDING = [
    {'what': 'Bayonetta Origins 60 fps default timing', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'Disassembly of the mode setter, clock, duration setters and NVN interval in 1.0.0. No matching frame loop in Bayonetta 3 1.2.0, ASTRAL CHAIN 1.0.1 or NieR:Automata 1.0.3',
     'why': "The game selects fixed simulation timing and a two-refresh present interval with the same flag. The host only receives the interval and cannot select the game's timing mode."},
]
