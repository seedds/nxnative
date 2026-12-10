"""Indexed shader resources in Diesel's Switch bundles."""

import struct
import zlib

from romfs import open, os

SHADERS = 0x845596B35DE97E61  # Diesel Idstring for the shader library resource type
DB_ENTRY = struct.Struct('<QQIIII')
PACK_ENTRY = struct.Struct('<III')
CHUNK_SIZE = 0x10000
SHADER_MAGIC = b'\xff\xff\xff\xff'


def table(data, at, count, stride):
    end = at + count * stride
    if not 0 < at <= end <= len(data):
        raise ValueError('Diesel table lies outside the index')
    return memoryview(data)[at:end]


def shader_ids(path):
    with open(path, 'rb') as f:
        data = f.read()
    if len(data) < 0x50:
        raise ValueError('truncated Diesel bundle database')
    count, capacity, at = struct.unpack_from('<IIQ', data, 0x30)
    if count > capacity or at < 0x50:
        raise ValueError('invalid Diesel bundle database table')
    return {asset for kind, _, _, _, asset, _ in DB_ENTRY.iter_unpack(table(data, at, count, DB_ENTRY.size)) if kind == SHADERS}


def index_data(path):
    """The logical size precedes the zlib records, each padded to 64 KiB after decoding."""
    with open(path, 'rb') as f:
        head = f.read(8)
        if len(head) != 8:
            raise ValueError('truncated Diesel bundle index')
        size, = struct.unpack_from('<I', head)
        data = bytearray()
        while raw_size := f.read(4):
            if len(raw_size) != 4 or len(data) >= size:
                raise ValueError('invalid Diesel bundle index chunk table')
            stored, = struct.unpack('<I', raw_size)
            if not 0 < stored <= CHUNK_SIZE + 0x100:
                raise ValueError('invalid Diesel bundle index chunk length')
            raw = f.read(stored)
            if len(raw) != stored:
                raise ValueError('truncated Diesel bundle index chunk')
            chunk = zlib.decompressobj()
            decoded = chunk.decompress(raw, CHUNK_SIZE + 1)
            if not chunk.eof or len(decoded) != CHUNK_SIZE:
                raise ValueError('invalid Diesel bundle index chunk')
            data += decoded
        if not max(0x18, len(data) - CHUNK_SIZE + 1) <= size <= len(data):
            raise ValueError('invalid Diesel bundle index length')
    return data[:size]


def packs(base, ids):
    """Yield the pack path and the indexed shader ranges, bounded by the next member."""
    data = index_data(base + '_h.bundle')
    pack_count, version, pack_table = struct.unpack_from('<III', data, 4)
    if version != 10 or pack_table != 0x18:
        raise ValueError('unsupported Diesel stream index')
    for descriptor in struct.iter_unpack('<12I', table(data, pack_table, pack_count, 0x30)):
        _, number, _, _, _, count, capacity, at, *_ = descriptor
        path = f'{base}_{number}.bundle'
        size = os.path.getsize(path)
        if count > capacity:
            raise ValueError('invalid Diesel stream member count')
        entries = sorted((offset, asset) for _, asset, offset in PACK_ENTRY.iter_unpack(table(data, at, count, PACK_ENTRY.size)))
        ranges = []
        for (start, asset), (end, _) in zip(entries, entries[1:] + [(size, 0)]):
            if asset not in ids:
                continue
            if not start < end <= size:
                raise ValueError(f'{path}: invalid range for Diesel shader resource {asset}')
            ranges.append((asset, start, end - start))
        yield path, ranges


def shader_members(path, ranges):
    with open(path, 'rb') as f:
        for asset, start, stored in ranges:
            f.seek(start)
            raw = f.read(stored)
            if len(raw) != stored:
                raise ValueError(f'{path}: truncated Diesel shader resource {asset}')
            stream = None if raw.startswith(SHADER_MAGIC) else zlib.decompressobj()
            header = stream.decompress(raw, 16) if stream is not None else raw[:16]
            if len(header) != 16 or header[:4] != SHADER_MAGIC or header[12:16] != b'\x1a\x2c\x81\x12':
                raise ValueError(f'{path}: invalid Diesel shader resource {asset}')
            size, = struct.unpack_from('<I', header, 4)
            if size < len(header):
                raise ValueError(f'{path}: invalid Diesel shader resource {asset} length')
            if stream is None:
                data = raw[:size]
            else:
                data = header + stream.decompress(stream.unconsumed_tail, size - len(header) + 1)
            if len(data) != size or (stream is not None and not stream.eof):
                raise ValueError(f'{path}: Diesel shader resource {asset} length mismatch')
            yield asset, data
