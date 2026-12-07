single_player_rate = 'Select the native 60 fps timing mode for one-player races'

CUTS = {
    '6455a932b210658fff0eaccc1d143a22': [
        # The original selection requests mode 2 (30 Hz) for one player
        # and mode 1 (25 Hz) for more players. The race startup applies
        # the request to both Unreal and the game's simulation clock.
        (0x4bce820, '2a0080524ac58a1a', '8a0080524ad59f1a', single_player_rate),
    ],
}

BINDING = [{
    'what': single_player_rate, 'now': 'build', 'goal': 'game', 'purpose': 'frame rate',
    'why': 'Sonic chooses its simulation and Unreal rates together. The shared Unreal override alone leaves the 30 Hz race step and speeds up the countdown.',
    'blocked': 'the selector is an inline site outside the unwind ranges in 1.41; the base has the equivalent selection in a separate leaf without an unwind range',
    'checked': 'the selector and native timing table in base and 1.41; the race startup reads the requested row to set Unreal, the race interval and the race scale',
}]
