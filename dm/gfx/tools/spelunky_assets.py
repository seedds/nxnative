"""Read the Switch shader members of Mossmouth's embedded Spelunky 2 archive."""

import re
import struct

from nso_code import eh_frame_hdr, fde_ranges
from shader_binary import zstd_mod


SHADER_PATH = re.compile(rb'(?<=\0)spel2:/Data/ShadersNX/[A-Za-z0-9_]+\.nvn(?=\0)')
MASK32 = (1 << 32) - 1
MASK64 = (1 << 64) - 1
SHADER_LIMIT = 16 << 20


def rotate(value, count, bits):
    return ((value << count) | (value >> (bits - count))) & ((1 << bits) - 1)


def mix_size(key, size):
    value = key ^ size
    value ^= rotate(value, 39, 64) ^ rotate(value, 17, 64)
    value = value * 0x9E6C63D0676A9A99 & MASK64
    value ^= (value >> 23) ^ (value >> 51)
    value = value * 0x9E6D62D06F6A9A9B & MASK64
    return key ^ value ^ (value >> 23) ^ (value >> 51)


def chacha(state, double_rounds):
    words = list(struct.unpack('<16I', state))
    for _ in range(double_rounds):
        for stride in (0, 1):
            for column in range(4):
                a, b, c, d = (4 * row + (column + row * stride) % 4 for row in range(4))
                words[a] = (words[a] + words[b]) & MASK32
                words[d] = rotate(words[d] ^ words[a], 16, 32)
                words[c] = (words[c] + words[d]) & MASK32
                words[b] = rotate(words[b] ^ words[c], 12, 32)
                words[a] = (words[a] + words[b]) & MASK32
                words[d] = rotate(words[d] ^ words[a], 8, 32)
                words[c] = (words[c] + words[d]) & MASK32
                words[b] = rotate(words[b] ^ words[c], 7, 32)
    return struct.pack('<16I', *words)


def subkey(key, path, tag):
    # The archive's ChaCha-derived construction was also documented for the PC port:
    # https://github.com/spelunky-fyi/modlunky2/blob/main/crates/ml2_chacha/src/lib.rs
    state = chacha(struct.pack('<QQ48x', key, len(path)), 2)
    for offset in range(0, len(path), 64):
        block = path[offset:offset + 64]
        mixed = bytes(a ^ b for a, b in zip(state, reversed(block))) + state[len(block):]
        state = chacha(mixed, 4)
    qwords = [(a + b) & MASK64 for a, b in zip(struct.unpack('<8Q', state), struct.unpack('<8Q', chacha(state, 4)))]
    qwords[0] ^= tag
    return chacha(struct.pack('<8Q', *qwords), 4)


def transform(data, key):
    result = bytearray()
    for offset in range(0, len(data), 64):
        block = data[offset:offset + 64]
        result.extend(a ^ b for a, b in zip(block, reversed(key[:len(block)])))
    return bytes(result)


def read_index(image, start, end):
    """A record holds two u32 lengths, a padded path hash, a flag and the payload."""
    key, entries = 0, {}
    while start + 8 <= end:
        stored, name_size = struct.unpack_from('<II', image, start)
        if (stored, name_size) == (0, 0):
            return key, entries
        name_at = start + 8
        flag_at = name_at + name_size
        if not stored or not 0 < name_size <= 256 or flag_at + stored > end or image[flag_at] > 1:
            break
        name = image[name_at:flag_at].rstrip(b'\0')
        if not name or name in entries:
            break
        entries[name] = (flag_at, stored)
        key = mix_size(key, stored)
        start = flag_at + stored
    return 0, {}


def shader_members(image):
    """Yield (path, decoded bytes) for every shader path found in the executable."""
    paths = sorted(set(SHADER_PATH.findall(image)))
    if not paths:
        return

    # The archive follows the PLT in the largest gap between unwind ranges.
    # Leave room for the PLT and alignment, then verify the index by its path hashes.
    _, unwind_end = eh_frame_hdr(image)
    previous_end, start, end = 0, 0, 0
    for left, right in fde_ranges(image):
        if left >= unwind_end:
            break
        if left - previous_end > end - start:
            start, end = previous_end, left
        previous_end = max(previous_end, right)
    for candidate in range((start + 15) & ~15, min(start + 0x10000, end), 16):
        key, entries = read_index(image, candidate, end)
        if len(entries) < len(paths):
            continue
        hashes = [transform(path, subkey(key, path, len(path))) for path in paths]
        if all(name in entries for name in hashes):
            break
    else:
        raise ValueError('embedded archive index does not resolve every shader path')

    zstd = zstd_mod()
    for path, name in zip(paths, hashes):
        flag_at, stored = entries[name]
        where = path.decode('ascii')
        if stored > SHADER_LIMIT:
            raise ValueError(f'{where}: shader member is too large')
        data = image[flag_at + 1:flag_at + stored]
        if image[flag_at]:
            data = transform(data, subkey(key, path, (key + len(data)) & MASK64))
            decoder = zstd.ZstdDecompressor()
            try:
                data = decoder.decompress(data, max_length=SHADER_LIMIT + 1)
            except zstd.ZstdError as error:
                raise ValueError(f'{where}: invalid shader zstd frame ({error})') from error
            if len(data) > SHADER_LIMIT or not decoder.eof or decoder.unused_data:
                raise ValueError(f'{where}: invalid shader zstd frame length')
        yield where, data
