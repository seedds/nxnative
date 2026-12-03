"""Select the native 60 Hz scheduler period in Pokémon Sword."""

MATCH_CUTS = {'main': [
    {
        'name': 'Pokémon Sword 60 Hz scheduler',
        'functions': [
            {
                # The scheduler constructor seeds both slots before the app can update them.
                'size': 0x3d8,
                'fingerprints': ['bba2a1a33bbf5132b3399a5af36ff789bae05dc21b802bb57fb4320c06235460'],
                'cuts': [(0x104, 'c90a9452893fa072', '69058a52c91fa072', 'initialize both scheduler periods to 16,666,667 ns')],
            },
            {
                # Slot 0 determines the requested NVN present interval. Duration index 0 is 60 Hz.
                'size': 0x18,
                'fingerprints': ['17049856cc31953040a4ccaa7b9b1748f10c1bc2ad398056b5e876c873b7a23d'],
                'cuts': [(0xc, 'e2030032', '02008052', 'select the 60 Hz period for presentation')],
            },
            {
                # Slot 1 supplies the update period. Keep the existing 30 Hz animation units.
                'size': 0x18,
                'fingerprints': ['d7d4852003ea66eec39133cff3488bc94c596299dea9741185c9ad59d9b57515'],
                'cuts': [(0x10, 'e2030032', '02008052', 'select the 60 Hz period for updates')],
            },
        ],
    },
]}

BINDING = [
    {'what': 'Pokémon Sword 60 Hz scheduler', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'Unique matches in Sword 1.0.0 and 1.3.2 and Shield 1.3.2. Let’s Go, Pikachu! 1.0.2 has different app setters and a different presentation routine',
     'why': 'The game’s app selects both periods before the engine paces presentation and scales updates. The three changes apply together and the engine keeps its duration table.'},
]
