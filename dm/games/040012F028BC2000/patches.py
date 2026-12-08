_main_501 = 'e0df3f754b88def75996b4d3fa50303b'

# The supplied REDGalaxy64.nro uses this vtable slot for an integer telemetry
# parameter setter. This main calls the same slot as a no-argument predicate.
# Use the existing no-telemetry path at the game's import, leaving the rest of
# the Galaxy module available to the game.
CUTS = {
    _main_501: [
        (0x2964870, '707e0090110e44f9', '000080d2c0035fd6', 'REDGalaxy telemetry API mismatch: return the offline null interface'),
        # The shadow kernels read layer, bias and count at bytes 0x30, 0x34
        # and 0x38 of the upload at sp+0x10. The executable prepends the
        # width there. Move it to the fourth word, outside those reads.
        (0x3fab68, 'ee4f00b9', 'ee270929', 'store the shadow cascade count followed by the width'),
        (0x3fadc8, 'e9570829', 'f54300b9', 'store the shadow cascade layer at 0x30'),
        (0x3fae18, 'e04b00bd', 'e04700bd', 'store the shadow depth bias at 0x34'),
    ],
}


BINDING = [
    {'what': 'Use the offline path for the mismatched REDGalaxy telemetry API',
     'now': 'build', 'goal': 'build', 'purpose': 'runtime',
     'why': 'This executable calls Telemetry() slot +0x18 as a boolean getter. Its packaged REDGalaxy64.nro implements that slot as a named integer setter. The cut is specific to the incompatible build.',
     'checked': 'The original call reaches strcmp(0xa, "meta"). Returning a null telemetry interface advances boot through the menu.'},
    {'what': 'Put the shadow cascade inputs at the offsets used by the supplied NVN2 shaders',
     'now': 'build', 'goal': 'build', 'purpose': 'rendering',
     'why': 'The shipped executable uploads the shadow width before the layer, bias and count, while its shaders read the older layout. The producer and both shader interfaces must be checked for new builds.',
     'checked': 'The live upload has width 1024, layers 4 through 0 and 5 cascades. Correcting the two consumers in an A/B run restored the Kaer Morhen scene.'},
]
