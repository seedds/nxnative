# Avatar Legends: The Fighting Game 1.0.5 scans rom:/nro/ at startup. Main.nrr
# registers only EOS. The later load loop already skips Kitt, the other four
# NROs in this RomFS. Both EOS registration and loading must succeed on this
# path or the game aborts. Take its existing empty-list path on the offline
# host, preserving the game's later EOS_Initialize error handling.
CUTS = {
    '111d0adc8f904c29add1110587c9a0d6': [
        (0x1e5780, 'e0130054', '9f000014', 'take the empty NRO list branch during offline startup'),
    ],
}

BINDING = [
    {'what': 'skip EOS module loading during offline startup',
     'now': 'build', 'goal': 'build', 'purpose': 'runtime',
     'why': 'the cut relies on the game startup code and the NRO and NRR contents of this update',
     'checked': '1.0.5: Main.nrr registers only EOS; the startup load loop excludes all four Kitt modules'},
]
