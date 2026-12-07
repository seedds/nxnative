from nso_asm import ADDI, BL, LDP, LDP_POST, MOVX, STP, STP_PRE, SUBI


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
        (0x440c3c, '040a9c52', '040e9c52', 'copy the complete 0xe070-byte GPU lighting buffer'),
        (0x441094, '080a9c52', '080e9c52', 'allocate the shader-visible tiled cbuffer at 0xe070 bytes'),
        (0x4410e0, '88028752', '88038752', 'set the raw cbuffer to 0x381c words'),
        (0x4410f0, '080a9c52', '080e9c52', 'allocate the raw tiled cbuffer at 0xe070 bytes'),
    ],
}


def align_tiled_lighting(ctx):
    # REDengine uploads its CPU layout directly to the NVN2 tiled cbuffer.
    # The GPU layout inserts 32 bytes before the trailing lighting fields.
    # Use a separate upload source so the CPU light records at +0x440 still
    # serve the original raw-light upload. Both calls copy their input before
    # returning. Keep the 0xe050-byte CPU layout and grow both GPU buffers
    # by 32 bytes to retain all 192 secondary light records at full capacity.
    upload_sites = [(0x440ac8, '16ee0394'), (0x440c24, 'bfed0394')]
    for site, original in upload_sites:
        ctx.site(site, original)
    entry = ctx.here()
    memcpy = 0x29638a0
    upload = 0x53c320
    emit = ctx.emit
    emit(STP_PRE(29, 30, 31, -48))
    emit(ADDI(29, 31, 0))
    emit(STP(19, 20, 31, 16))
    emit(STP(1, 2, 31, 32))
    emit(MOVX(19, 0))
    emit(MOVX(20, 4))

    emit(SUBI(31, 31, 14, sh=1))
    emit(SUBI(31, 31, 0x70))
    emit(ADDI(0, 31, 0))
    emit(MOVX(1, 20))
    emit(0x52807602)  # mov w2, #0x3b0 (unchanged prefix)
    emit(BL(ctx.here(), memcpy))
    emit(ADDI(8, 31, 0x3b0))
    emit(STP(31, 31, 8, 0))
    emit(STP(31, 31, 8, 16))
    emit(ADDI(0, 31, 0x3d0))
    emit(ADDI(1, 20, 0x3b0))
    emit(0x529b9402)  # mov w2, #0xdca0 (complete CPU suffix)
    emit(BL(ctx.here(), memcpy))

    emit(MOVX(0, 19))
    emit(LDP(1, 2, 29, 32))
    emit(0x529c0e03)  # mov w3, #0xe070 (GPU upload size)
    emit(ADDI(4, 31, 0))
    emit(BL(ctx.here(), upload))
    emit(ADDI(31, 31, 0x70))
    emit(ADDI(31, 31, 14, sh=1))
    emit(LDP(19, 20, 31, 16))
    emit(LDP_POST(29, 30, 31, 48))
    emit(0xd65f03c0)  # ret
    for site, _ in upload_sites:
        ctx.put(site, [BL(site, entry)], 'upload the tiled lighting buffer with its NVN2 shader layout')


STUBS = {_main_501: align_tiled_lighting}

BINDING = [
    {'what': 'Use the offline path for the mismatched REDGalaxy telemetry API',
     'now': 'build', 'goal': 'build', 'purpose': 'runtime',
     'why': 'This executable calls Telemetry() slot +0x18 as a boolean getter. Its packaged REDGalaxy64.nro implements that slot as a named integer setter. The cut is specific to the incompatible build.',
     'checked': 'The original call reaches strcmp(0xa, "meta"). Returning a null telemetry interface advances boot through the menu.'},
    {'what': 'Repack the tiled lighting upload for the supplied NVN2 shaders',
     'now': 'build', 'goal': 'build', 'purpose': 'rendering',
     'why': 'This executable and its supplied shaders use different offsets within the tiled lighting buffer. The upload is specific to both layouts and must be checked again for new builds.',
     'checked': 'Both rewritten call sites were exercised in ARM64 emulation. In two live dispatches shader b390536f653db90f received the actual light count of 2 at 0x454.'},
    {'what': 'Put the shadow cascade inputs at the offsets used by the supplied NVN2 shaders',
     'now': 'build', 'goal': 'build', 'purpose': 'rendering',
     'why': 'The shipped executable uploads the shadow width before the layer, bias and count, while its shaders read the older layout. The producer and both shader interfaces must be checked for new builds.',
     'checked': 'The live upload has width 1024, layers 4 through 0 and 5 cascades. Correcting the two consumers in an A/B run restored the Kaer Morhen scene.'},
]
