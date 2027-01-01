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


def compute_local_memory(ctl):   # NVN2 compute per-thread local memory in bytes (control +0x68; +0x50 is 32x)
    return struct.unpack_from('<I', ctl, 0x68)[0] if len(ctl) >= 0x6c else 0


def sph_local_memory(code):   # NVN2 task/mesh per-thread local memory in bytes from the 0x80-byte SPH (words 1..3)
    if len(code) < 0x10:
        return 0
    w1, w2, w3 = struct.unpack_from('<3I', code, 4)
    return (w1 & 0xffffff) + (w2 & 0xffffff) + (w3 & 0xffffff) // 32


EARLY_FRAGMENT_TESTS = 0x5b   # a pixel shader's early fragment tests byte (see early_fragment_tests)
STREAM_OUT_RAW = 0xa7         # nonzero: raw scalar varying bytes (Z-A, XC3); zero: vec4 attribute + start component + width (Scarlet S2; SDK 19.3.9 sdk+0x5c1e1c / sdk+0x5f7964)


def early_fragment_tests(ctl):
    """An NVN2 pixel shader's early fragment tests flag: control byte +0x5b (NVN1 keeps it at +0x718, which dmsh_build.early_fragment_tests reads). The NVN2 driver
    reads the pixel shader's flags as single bytes at +0x58..+0x62, a getter each (ldr x8, [x0, #8]; ldrb w0, [x8, #0x5b]; ret), at the same slot in the sdk's seven
    vtables, one per control section version, so the byte means the same in every version. Ampere's SPH has no such bit (NVK sends a fragment shader's
    early_fragment_tests as the 3D method SET_API_MANDATED_EARLY_Z). Measurements: docs/reference/shaders.md, Early fragment tests from the control section"""
    return len(ctl) > EARLY_FRAGMENT_TESTS and ctl[EARLY_FRAGMENT_TESTS] != 0


def transform_feedback(ctl):
    """Read an NVN2 layout 1 transform feedback table (raw scalar varyings or packed vec4 attribute slices)."""
    if len(ctl) < 0xcc:
        return None
    start, end = struct.unpack_from('<II', ctl, 0xc4)
    if not start or not end or start == end:
        return None
    if not 0xcc <= start <= end - 4 or end > len(ctl):
        raise ValueError('transform feedback table extends outside its control section')
    # SDK 19.3.9 / 19.3.11 Ounce reads the buffer count at +0x54 and raw-scalar flag at +0xa7.
    # Layout 1 stores parallel arrays of strides, stream indices and entry counts, then per-buffer
    # attributes, start components and component counts.
    buffers = ctl[0x54]
    raw_scalar = ctl[STREAM_OUT_RAW] != 0
    table = start + 4 + 4 * buffers
    if struct.unpack_from('<I', ctl, start)[0] != 1 or not 1 <= buffers <= 4 or table > end:
        raise ValueError(f'unsupported transform feedback layout ({buffers} buffers)')
    strides = struct.unpack_from(f'<{buffers}H', ctl, start + 4)
    streams = ctl[start + 4 + 2 * buffers:start + 4 + 3 * buffers]
    counts = ctl[start + 4 + 3 * buffers:table]
    feedback = [[] for _ in range(4)]  # type: list[dict | list]
    for index, (stride, stream, count) in enumerate(zip(strides, streams, counts)):
        if stream != 0 or not 1 <= count <= 128 or table + 3 * count > end:
            raise ValueError(f'unsupported transform feedback layout (buffer {index}, stream {stream}, stride {stride}, {count} outputs)')
        attributes = ctl[table:table + count]
        starts = ctl[table + count:table + 2 * count]
        widths = ctl[table + 2 * count:table + 3 * count]
        if raw_scalar:
            if stride != count * 4:
                raise ValueError(f'unsupported transform feedback layout (buffer {index}, stream {stream}, stride {stride}, {count} scalar outputs)')
            if any(not 0x20 <= a < 0xa0 for a in attributes) or any(starts) or widths != b'\x01' * count:
                raise ValueError('unsupported transform feedback varying table')
            outputs = [[(a - 0x20) // 4, a % 4, 1] for a in attributes]
        else:
            if any(not 0x20 <= a < 0x40 for a in attributes) or any(w < 1 or w > 4 or s + w > 4 for s, w in zip(starts, widths)):
                raise ValueError('unsupported transform feedback varying table')
            if sum(widths) * 4 != stride:
                raise ValueError(f'unsupported transform feedback layout (buffer {index}, stream {stream}, stride {stride}, {sum(widths)} scalar outputs)')
            outputs = [[a - 0x20, s, w] for a, s, w in zip(attributes, starts, widths)]
        feedback[index] = {'stride': stride, 'outputs': outputs}
        table += 3 * count
    return feedback
