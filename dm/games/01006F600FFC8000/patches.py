# MarvelFrontend::EventNotify (main+0x19980) can auto-load index 4 after
# writing language settings to slot5. Its gameplay load fails, and the late
# serialization callback clears the player's new selection. Use the existing
# no-save path for every index outside 0–3, including the −1 sentinel.
first_save = 'first-run auto-load selects gameplay slots only'
MATCH_CUTS = {'main': [
    {'name': first_save, 'size': 0x3f8,
     'fingerprints': [
         'e8fe0d5465693509c4b3858dec92c8da4f36202350a7712b42f407612d153a93',  # 1.0.1
         'cf6b5bb9ea10c8f05cf238b9db067f8b4eb9a65924c0b26b195d2dcd1c2649e0',  # 1.0.0
     ],
     # cmn w0, #1; b.eq -> cmp w0, #3; b.hi to the existing no-save path.
     'cuts': [(0xc0, '1f04003140020054', '1f0c007148020054', first_save)]},
]}

BINDING = [
    {'what': first_save, 'now': 'game', 'goal': 'game', 'purpose': 'race',
     'checked': 'the complete callback and its slot accessor in 1.0.0 and 1.0.1, with the failure traced on 1.0.1',
     'why': "the game's first-run callback treats its settings slot as a gameplay save, and that late load failure clears the slot the player chose"},
]
