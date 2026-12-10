#!/usr/bin/env python3
"""Switch 2 (NVN2) shaders: what the build reads of their control section. The code itself is Ampere machine code, which the translator decodes and emits
natively (dmsh_xlate job arch sm86: Ryujinx.Graphics.Shader's Decoders/DecoderAmpere.cs and Instructions/InstEmitAmpere*.cs).

An NVN2 control section has version 0xc9 (NVN's have version 1 and are 0x880 bytes); its length at +0x30 in BNSH files (0 elsewhere), the register count at +0x4c,
compute's thread group at +0x58. +0x38 is the length of the instructions (the 0x80-byte SPH version 4 of the graphics stages included), +0x40 that rounded up to
0x100, +0x44 the code area's: between the last two lies the shader's c1 constant segment (0x100 bytes in vertex shaders, none in pixel shaders), as NVN's
+0x700 / +0x704 delimit it."""
import struct

CTL_MAGIC, CTL_VERSION = 0x98761234, 0xc9


def is_nvn2(ctl):
    """An NVN2 control section: magic, version 0xc9"""
    return len(ctl) >= 0x48 and struct.unpack_from('<II', ctl) == (CTL_MAGIC, CTL_VERSION)


def code_len(ctl):   # the code area
    return struct.unpack_from('<I', ctl, 0x44)[0]


def inst_len(ctl):   # the instructions (SPH included)
    return struct.unpack_from('<I', ctl, 0x38)[0]


def c1_segment(ctl, code):   # the c1 constant segment at the end of the code area
    a, e = struct.unpack_from('<II', ctl, 0x40)
    return code[a:e] if a <= e <= len(code) else b''


EARLY_FRAGMENT_TESTS = 0x5b   # a pixel shader's early fragment tests byte (see early_fragment_tests)


def early_fragment_tests(ctl):
    """An NVN2 pixel shader's early fragment tests flag: control byte +0x5b (NVN1 keeps it at +0x718, which dmsh_build.early_fragment_tests reads). The NVN2 driver
    reads the pixel shader's flags as single bytes at +0x58..+0x62, a getter each (ldr x8, [x0, #8]; ldrb w0, [x8, #0x5b]; ret), at the same slot in the sdk's seven
    vtables, one per control section version, so the byte means the same in every version. Ampere's SPH has no such bit (NVK sends a fragment shader's
    early_fragment_tests as the 3D method SET_API_MANDATED_EARLY_Z). Measurements: docs/reference/shaders.md, Early fragment tests from the control section"""
    return len(ctl) > EARLY_FRAGMENT_TESTS and ctl[EARLY_FRAGMENT_TESTS] != 0


TF_BUFFERS = 0x54   # the number of feedback buffers (Pokémon Legends: Z-A – Nintendo Switch 2 Edition's skinning shaders: 2, 3 or 4)
TF_BY_LOCATION = 0x55   # 1: each varying entry names a location and a run of its components (Pokémon Scarlet's Switch 2 program); 0: a component address each (Z-A)


def transform_feedback(ctl):
    """Read the NVN2 feedback table: u32 1, a u16 stride per buffer, a u8 stream per buffer, a u8 scalar count per buffer, then for each buffer its scalars'
    varying entries in three arrays: a varying, a first component, a number of components. With control byte +0x55 0 (Pokémon Legends: Z-A) a varying is a component
    address (0x20 + 4 location + component) of one component; with it 1 (Pokémon Scarlet's Switch 2 program) it is 0x20 + location and a run of components from the first.
    The buffer count is control byte +0x54; 0 there reads as one buffer."""
    if len(ctl) < 0xcc:
        return None
    start, end = struct.unpack_from('<II', ctl, 0xc4)
    if not start or not end or start == end:
        return None
    if not 0xcc <= start <= end - 8 or end > len(ctl):
        raise ValueError('transform feedback table extends outside its control section')
    n = ctl[TF_BUFFERS] or 1
    head = start + 4 + 4 * n
    if n > 4 or head > end:
        raise ValueError(f'unsupported transform feedback layout ({n} buffers)')
    first = struct.unpack_from('<I', ctl, start)[0]
    strides = struct.unpack_from(f'<{n}H', ctl, start + 4)
    streams, counts = ctl[start + 4 + 2 * n:start + 4 + 3 * n], ctl[start + 4 + 3 * n:head]
    by_location = ctl[TF_BY_LOCATION]
    if by_location > 1:
        raise ValueError(f'unsupported transform feedback varying form {by_location}')
    out, table = [], head
    for b, (stride, stream, count) in enumerate(zip(strides, streams, counts)):
        # count entries in three arrays: the varying, then the first component, then the number of components
        codes, firsts, sizes = ctl[table:table + count], ctl[table + count:table + 2 * count], ctl[table + 2 * count:table + 3 * count]
        if first != 1 or stream != 0 or not count or table + count * 3 > end or stride != 4 * sum(sizes):
            raise ValueError(f'unsupported transform feedback layout ({n} buffers, buffer {b} stream {stream}, stride {stride}, {count} entries of {sum(sizes)} scalars)')
        outputs = []
        for code, c0, size in zip(codes, firsts, sizes):
            loc, comp = (code - 0x20, c0) if by_location else ((code - 0x20) // 4, code % 4)
            if not 0x20 <= code < 0xa0 or not 0 <= loc < 32 or not size or comp + size > 4 or (not by_location and (c0 or size != 1)):
                raise ValueError('unsupported transform feedback varying table')
            outputs += [[loc, comp + i, 1] for i in range(size)]
        out.append({'stride': stride, 'outputs': outputs})
        table += count * 3
    return out + [[]] * (4 - n)
