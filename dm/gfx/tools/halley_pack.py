"""Halley asset packs carrying Switch shaders (Wargroove)."""

import base64
import io
import re
import struct
import zlib

import nso
from aes import decrypt
from romfs import open

MAGIC = b'HALLEYPK'
HEADER = struct.Struct('<8s16sQQ')
U32 = struct.Struct('<I')
MAX_INDEX = 64 << 20


def shader_entries(index, data_size):
    # Both database layouts use the same pack header. Require a complete parse
    # before accepting either, since a legacy asset count can equal its type ID.
    try:
        return read_shader_entries(index, data_size, typed=False)
    except ValueError as legacy_error:
        try:
            return read_shader_entries(index, data_size, typed=True)
        except ValueError as typed_error:
            raise ValueError(f'invalid Halley asset database ({legacy_error}; {typed_error})') from typed_error


def read_shader_entries(index, data_size, *, typed):
    stream = io.BytesIO(index)

    def read(size):
        value = stream.read(size)
        if len(value) != size:
            raise ValueError('truncated asset database')
        return value

    def count():
        return U32.unpack(read(4))[0]

    def string():
        return read(count())

    entries = []
    shader_kind = 5 if typed else 4
    for _ in range(count()):
        kind = count()
        if typed and count() != kind:
            raise ValueError('asset database key and type differ')
        for _ in range(count()):
            name, location = string(), string()
            if typed and count() != 3:  # Halley ConfigNode map
                raise ValueError('asset metadata is not a map')
            for _ in range(count()):
                string()  # metadata key
                value_type = count() if typed else 1
                if value_type == 1:  # string
                    string()
                elif value_type == 4:  # int32
                    read(4)
                elif value_type == 16:  # bool
                    read(1)
                else:
                    raise ValueError(f'unsupported asset metadata type {value_type}')
            if kind == shader_kind and name.endswith(b':glsl'):
                off, size = map(int, location.split(b':'))
                if not 0 <= off <= data_size or not 20 <= size <= data_size - off:
                    raise ValueError('shader asset lies outside the pack')
                entries.append((name.decode(), off, size))
    if stream.read(1):
        raise ValueError('trailing bytes in asset database')
    return entries


def pack_key(seed):
    # Halley fills a 16-byte buffer with the first four MT19937 words, then
    # base64-encodes it. Its AES-128 routine uses the first 16 string bytes.
    state = [seed]
    for i in range(1, 401):
        previous = state[-1]
        state.append((1812433253 * (previous ^ (previous >> 30)) + i) & 0xffffffff)
    words = []
    for i in range(4):
        x = (state[i] & 0x80000000) | (state[i + 1] & 0x7fffffff)
        y = state[i + 397] ^ (x >> 1) ^ (0x9908b0df if x & 1 else 0)
        y ^= y >> 11
        y ^= (y << 7) & 0x9d2c5680
        y ^= (y << 15) & 0xefc60000
        words.append(y ^ (y >> 18))
    return base64.b64encode(struct.pack('<4I', *words))[:16]


def pack_seeds(main):
    with open(main, 'rb') as f:
        module = nso.load(f.read(), main)
    start, size = module.segments[0]
    code = module.image[start:start + size]
    # In this pack-key producer the constructor call is followed by the seed
    # in w1, the seeding call, and allocation of the 16-byte output buffer.
    # Ignore branch displacements and read the seed from the two immediates.
    tail = struct.pack('<3I', 0xa9017fff, 0xf90007ff, 0x321c03e0)
    for match in re.finditer(re.escape(tail), code):
        off = match.start() - 0x1c
        if off < 0 or off % 4:
            continue
        setup, dest, init, lo, hi, seed_arg, seed_call = struct.unpack_from('<7I', code, off)
        if (setup, dest, seed_arg) != (0xd10023a0, 0xaa0803f3, 0xd10023a0):
            continue
        if init >> 26 != 0x25 or seed_call >> 26 != 0x25:
            continue
        if (lo & 0xffe0001f, hi & 0xffe0001f) == (0x52800001, 0x72a00001):
            yield ((hi >> 5) & 0xffff) << 16 | ((lo >> 5) & 0xffff)


def is_shader_record(data, size):
    # Serialized ShaderFile: one record of type 3 (the Switch BNSH program).
    return (len(data) >= 20 and data[:12] == struct.pack('<3I', 1, 3, size - 12)
            and data[12:20] == b'BNSH\0\0\0\0')


def shader_members(path, main):
    with open(path, 'rb') as archive:
        archive.seek(0, io.SEEK_END)
        end = archive.tell()
        archive.seek(0)
        magic, iv, index_start, data_start = HEADER.unpack(archive.read(HEADER.size))
        if magic != MAGIC or index_start != HEADER.size or not index_start + 8 <= data_start <= end:
            raise ValueError('invalid Halley asset pack header')
        index_size, = struct.unpack('<Q', archive.read(8))
        if index_size > MAX_INDEX or data_start - archive.tell() > MAX_INDEX:
            raise ValueError('Halley asset database is too large')
        inflate = zlib.decompressobj()
        index = inflate.decompress(archive.read(data_start - archive.tell()), index_size + 1)
        if len(index) != index_size or not inflate.eof or inflate.unused_data:
            raise ValueError('Halley asset database length mismatch')
        entries = shader_entries(index, end - data_start)
        if not entries:
            return
        data = archive.read()

    if any(iv):
        if len(data) % 16:
            raise ValueError('encrypted Halley data is not block-aligned')
        # Validate the key against the indexed NVN record before decoding the pack.
        _, off, size = entries[0]
        block = off & ~15
        prev = data[block - 16:block] if block else iv
        sample = data[block:(off + 20 + 15) & ~15]
        for seed in pack_seeds(main):
            key = pack_key(seed)
            if is_shader_record(decrypt(key, sample, prev)[off - block:], size):
                data = decrypt(key, data, iv)
                break
        else:
            raise ValueError('no pack seed in main opens the Halley shader data')
        pad = data[-1]
        if not 1 <= pad <= 16 or not data.endswith(bytes([pad]) * pad):
            raise ValueError('invalid Halley asset pack padding')
        data = data[:-pad]

    for name, off, size in entries:
        record = data[off:off + size]
        if len(record) != size or not is_shader_record(record, size):
            raise ValueError(f'{name}: invalid Halley Switch shader record')
        yield name, record
