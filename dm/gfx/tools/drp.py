"""Shader members of Bandai Namco's DRP archives.

The version 4 on-disk layout and word stream are documented by TooTallNate's MIT-licensed
DRP reader: https://github.com/TooTallNate/switch-tools/blob/main/packages/drp/src/index.ts
"""

import struct
import zlib


HEADER_SIZE = 0x60
SHADER_TYPES = {(0x1000, 0x02), (0x1000, 0x18)}
MASK32 = 0xffffffff


def signed32(value):
    return ((value + 0x80000000) & MASK32) - 0x80000000


def draws(seed):
    state = []
    for _ in range(4):
        seed = signed32(seed * 0x41c64e6d + 0x3039)
        state.append(seed)
    a, b, c, d = state
    while True:
        t = signed32(d ^ (d << 11))
        a, b, c, d = a ^ (a >> 19) ^ t ^ (t >> 8), a, b, c
        yield a & 0x7fffffff


def decode(data):
    """Decode whole big-endian words, with the seed word left in place."""
    seed, = struct.unpack_from('>i', data, 0x1c)
    stream = draws(seed)
    carry = 0
    result = bytearray(data)
    for index, (word,) in enumerate(struct.iter_unpack('>I', data)):
        a = next(stream)
        if index != 7:
            struct.pack_into('>I', result, index * 4, word ^ a ^ carry)
        carry = (a << 13) & 0x80000000
    return result


PACK_MAGIC = b'YS\x0e\x7f'
PACK_HEADER = 0x94


def unpack_words(data, table):
    """Little-endian DRP records. The checksum selects four seed bytes.
    Each word takes 31 bits from one xorshift draw and the high bit of the next 31."""
    seed = int.from_bytes(bytes(table[i & 127] for i in data[:4]), 'little')
    stream = draws(seed)
    result = bytearray(data)
    for i in range(4, len(data), 4):
        word, = struct.unpack_from('<I', data, i)
        mask = next(stream) | ((next(stream) >> 30) << 31)
        struct.pack_into('<I', result, i, word ^ mask)
    return result


def pack_shaders(file, header, oodle):
    if len(header) < PACK_HEADER:
        raise ValueError('truncated DRP pack header')
    table = header[20:PACK_HEADER]
    encoded = header[8:12] != b'\xe8SW\xc6'

    def read(data):
        return unpack_words(data, table) if encoded else data

    magic, length, count = struct.unpack_from('<III', read(header[4:20]), 4)
    if magic != 0xc65753e8 or length != PACK_HEADER - 4:
        raise ValueError('invalid DRP pack header')
    file.seek(0, 2)
    end = file.tell()
    if end % 4:
        raise ValueError('unaligned DRP pack')
    pos = PACK_HEADER
    for _ in range(count):
        file.seek(pos)
        # Read only the entry header and name for non-shader members.
        prefix = read(file.read(min(128, end - pos)))
        if len(prefix) < 24:
            raise ValueError('truncated DRP pack entry')
        tag, size, _, stored, raw = struct.unpack_from('<5I', prefix, 4)
        if tag != 0xe0a331b4 or size < 28 or size % 4 or pos + size > end:
            raise ValueError('invalid DRP pack entry')
        if size - stored < 28:
            raise ValueError('invalid DRP pack member size')
        if b'\0' not in prefix[24:size - stored]:
            file.seek(pos)
            prefix = read(file.read((size - stored) & ~3))
        name = prefix[24:size - stored].split(b'\0', 1)[0]
        if name.endswith(b'.nushdb'):
            file.seek(pos)
            data = read(file.read(size))
            start = (24 + len(name) + 4) & ~3
            if not 4 < stored <= size - start or data[start:start + 4] != b'\xba\x98-\xe4':
                raise ValueError('invalid DRP shader payload')
            yield name.decode('latin-1'), oodle(bytes(data[start + 4:start + stored]), raw)
        pos += size


def shader_members(file, oodle=None):
    """Yield shader databases from DRP packs or NSNX members from version 4."""
    prefix = file.read(2 * HEADER_SIZE)
    if prefix.startswith(PACK_MAGIC):
        yield from pack_shaders(file, prefix, oodle)
        return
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
