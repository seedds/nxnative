"""Let Course Practice run offline after the original online service ended."""

offline_practice = 'Run Course Practice without its network check'
open_practice_courses = 'Open the built-in courses in Course Practice'
practice = 'Offline Course Practice'

# The practice initializer loads local course data and selects state 1 at main+0xf254.
# State 1 checks nifm before server login. Offline, main+0xf2f0 starts the return to the main menu.
# Select the existing gameplay state 4 after loading. The same store sets step 0, and the next instruction clears the timer.
# Course Practice's picker is the only caller of the bit-1 test at main+0x9c2f0. That bit records an unlock from 35-Player Battle.
# Report the courses as open in the picker and preserve the save's flags. Nintendo ended the service in 2021.
CUTS = {'ef1e5ea4171b94b0f22a6c565bb30017': [
    (0xf254, 'e8030032', '88008052', offline_practice),
    (0x9c2f0, '00050153', '20008052', open_practice_courses),
]}

# Apply both changes together. The base game matches the picker query but has a different initializer.
MATCH_CUTS = {'main': [{'name': practice, 'functions': [
    {'size': 0x174,
     'fingerprints': ['36349c94c0ad3ad6777cf1998117694ca31995836d8a82ba7674ed538c72ef06'],
     'cuts': [(0x134, 'e8030032', '88008052', offline_practice)]},
    {'size': 0x18,
     'fingerprints': ['bffea6aa283e1bcb2d413e31b04894c3661b6092a9ad2cd7bff6b0ccabae345f'],
     'cuts': [(0x10, '00050153', '20008052', open_practice_courses)]},
]}]}

BINDING = [
    {'what': practice, 'now': 'game', 'goal': 'game', 'purpose': 'runtime',
     'why': "the game's practice manager checks for a network connection, and its picker reads unlock flags that require battle progress",
     'checked': 'Switch 1.0.2 practice initializer and picker on Mac, with both function matches required on other builds'},
]
