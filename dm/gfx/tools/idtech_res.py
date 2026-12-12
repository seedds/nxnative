"""Read Switch GLSLC programs from id Tech's version 5 RES archives.

The base .index and cumulative .pindex files describe ranges in the paired
.resources and numbered .patch files. The patch number is stored per entry,
so the latest index can still point into earlier data files. Directory field
layout also documented by emoose's DOOMExtract.
"""

import struct
import zlib

from romfs import open


MAGIC = b'\x05SER'
MAX_SIZE = 64 << 20
ENTRY_TAIL = struct.Struct('>QII4xB')  # file offset, decoded size, stored size, patch number


def shader_entries(index):
    """Yield (patch number, path, offset, stored size, decoded size)."""
    with open(index, 'rb') as f:
        header = f.read(0x20)
        if len(header) != 0x20 or not header.startswith(MAGIC):
            raise ValueError(f'{index}: invalid RES index header')
        length, = struct.unpack_from('>I', header, 4)
        if not 4 <= length <= MAX_SIZE:
            raise ValueError(f'{index}: invalid RES index length {length}')
        data = f.read(length)
        if len(data) != length or f.read(1):
            raise ValueError(f'{index}: RES index length does not match file')

    def string_at(pos):
        size, = struct.unpack_from('<I', data, pos)
        start = pos + 4
        if size > length - start:
            raise ValueError(f'{index}: RES string outside index')
        return data[start:start + size], start + size

    count, = struct.unpack_from('>I', data)
    cursor = 4
    for _ in range(count):
        kind, cursor = string_at(cursor + 4)  # skip the resource ID
        _, cursor = string_at(cursor)
        name, cursor = string_at(cursor)
        offset, size, stored, patch = ENTRY_TAIL.unpack_from(data, cursor)
        cursor += ENTRY_TAIL.size
        if kind != b'renderProg' or not (name.startswith(b'generated/nx/') and name.endswith(b'.sb')):
            continue
        if not (0 < size <= MAX_SIZE and 0 < stored <= MAX_SIZE and offset >= 4):
            raise ValueError(f'{index}: invalid RES shader range for {name!r}')
        yield patch, name.decode('utf-8', errors='replace'), offset, stored, size
    if cursor != length:
        raise ValueError(f'{index}: RES directory does not fill its index')


def read_shader(archive, offset, stored, size):
    archive.seek(offset)
    data = archive.read(stored)
    if len(data) != stored:
        raise ValueError('truncated RES shader')
    if stored != size:
        # The engine stores raw Deflate, typically ending with Z_SYNC_FLUSH.
        inflater = zlib.decompressobj(-15)
        decoded = inflater.decompress(data, size + 1)
        if (len(decoded) != size or inflater.unused_data or inflater.unconsumed_tail
                or (not inflater.eof and not data.endswith(b'\0\0\xff\xff'))):
            raise ValueError('invalid RES shader Deflate stream')
        data = decoded
    # A shader binary has a four-byte ID and a big-endian length before GLSLC.
    if len(data) < 8 or struct.unpack_from('>I', data, 4)[0] != len(data) - 8:
        raise ValueError('invalid RES shader binary length')
    return data[8:]
