"""Halley audio output readiness in Wargroove 2.1.7."""

CUTS = {
    '19a9436dc75ce18aa5f6c63d1c0fb165': [
        # The audio thread can poll while the main thread is in StartAudioOut.
        # Before the started byte at +0x11 is set, report no buffer available
        # through the existing false-return path. Start only sets this byte
        # on an open output. Once set, keep polling the queue as before.
        (0x870810, '08404039a8030034', '08444039e8020034',
         'Halley audio: wait for the output to start before asking for buffers'),
    ],
}

BINDING = [
    {'what': 'Halley audio output readiness', 'now': 'build', 'goal': 'engine', 'purpose': 'race',
     'why': 'the audio worker relies on its engine-owned started flag. A host audio API cannot publish that flag for the engine',
     'kept': 'the base game has a different implementation. This cut covers the verified update',
     'checked': 'Wargroove 2.1.7: failing and successful starts traced through both sides of StartAudioOut'},
]
