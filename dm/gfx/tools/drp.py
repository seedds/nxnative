"""Shader members of Bandai Namco's version 4 DRP archives.

The on-disk layout and word stream are documented by TooTallNate's MIT-licensed
DRP reader: https://github.com/TooTallNate/switch-tools/blob/main/packages/drp/src/index.ts
"""

import struct
import zlib


HEADER_SIZE = 0x60
SHADER_TYPES = {(0x1000, 0x02), (0x1000, 0x18)}
MASK32 = 0xffffffff


def signed32(value):
    return ((value + 0x80000000) & MASK32) - 0x80000000


def decode(data):
    """Decode whole big-endian words, with the seed word left in place."""
    seed, = struct.unpack_from('>i', data, 0x1c)
    state = []
    for _ in range(4):
        seed = signed32(seed * 0x41c64e6d + 0x3039)
        state.append(seed)
    a, b, c, d = state
    carry = 0
    result = bytearray(data)
    for index, (word,) in enumerate(struct.iter_unpack('>I', data)):
        t = signed32(d ^ (d << 11))
        a, b, c, d = a ^ (a >> 19) ^ t ^ (t >> 8), a, b, c
        if index != 7:
            struct.pack_into('>I', result, index * 4, word ^ (a & 0x7fffffff) ^ carry)
        carry = (a << 13) & 0x80000000
    return result


def shader_members(file):
    """Yield (name, NSNX data) from DRP archives led by a shader entry."""
    prefix = file.read(2 * HEADER_SIZE)
    if len(prefix) != 2 * HEADER_SIZE:
        return
    seed, = struct.unpack_from('>I', prefix, 0x1c)
    if (seed >> 14) & 0xf != 4:
        return
    header = decode(prefix)
    count, = struct.unpack_from('>H', header, 0x16)
    first_type = struct.unpack_from('>HH', header, HEADER_SIZE + 0x40)
    if any(header[4:0x14]) or not count or first_type not in SHADER_TYPES:
        return

    file.seek(0)
    encoded = file.read()
    if len(encoded) % 4:
        raise ValueError('unaligned DRP archive')
    data = decode(encoded)
    offset = HEADER_SIZE
    for _ in range(count):
        if offset + HEADER_SIZE > len(data):
            raise ValueError('truncated DRP entry')
        name = bytes(data[offset:offset + 0x40]).split(b'\0', 1)[0].decode('latin-1')
        category, kind, size, flags, parts = struct.unpack_from('>HHIHH', data, offset + 0x40)
        end = offset + size
        if size < HEADER_SIZE or end > len(data):
            raise ValueError(f'{name}: invalid DRP entry size')
        if (category, kind) in SHADER_TYPES:
            payload = offset + HEADER_SIZE
            part_size, = struct.unpack_from('>I', data, offset + 0x50)
            if parts != 1 or not 4 < part_size <= end - payload:
                raise ValueError(f'{name}: invalid DRP shader part')
            raw_size, = struct.unpack_from('>I', data, payload)
            raw = data[payload + 4:payload + part_size]
            if flags == 1:
                inflater = zlib.decompressobj()
                raw = inflater.decompress(raw, raw_size + 1)
                if not inflater.eof or len(raw) != raw_size:
                    raise ValueError(f'{name}: invalid DRP shader inflated size')
            elif flags == 0 and raw_size <= len(raw):
                raw = raw[:raw_size]
            else:
                raise ValueError(f'{name}: invalid DRP shader storage')
            if raw[:4] != b'NSNX':
                raise ValueError(f'{name}: missing NSNX shader archive')
            yield name, raw
        offset = end
