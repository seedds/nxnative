"""TT Games / Double Eleven .DATNX indexed archives (LEGO Harry Potter Collection).

Little-endian layout:
  header (16 B):       u64 index_offset, u64 index_size
  index header (8 B):  i32 version (-1), u32 resource_count
  records (24 B × N):  u64 offset, u32 marker (0x12345678), u32 stored_size,
                       u32 decoded_size, u32 flags
  hashes (4 B × N):    u32 hash per resource

Flags: 0x00000000 = raw (stored_size == decoded_size), 0x04040404 = zlib-wrapped
LZHAM stream (dict_size_log2=15, Adler-32 verified). Because the index stores
hashes rather than file names, shader_split.py decodes and probes every entry.
"""
import struct
from romfs import open
import lzham

HEADER_SIZE = 16
INDEX_HEADER_SIZE = 8
RECORD_SIZE = 24
HASH_SIZE = 4
ENTRY_STRIDE = RECORD_SIZE + HASH_SIZE
VERSION = -1
MARKER = 0x12345678
FLAG_RAW = 0x00000000
FLAG_LZHAM = 0x04040404
DICT_SIZE_LOG2 = 15
MAX_TABLE = 64 << 20
MAX_MEMBER = 256 << 20


def _range(offset, size, end, what):
    if offset < 0 or size < 0 or offset > end or size > end - offset:
        raise ValueError(f'{what}: range {offset:#x}+{size:#x} exceeds {end:#x} bytes')


def entries(path):
    """Archive members as [(index, offset, stored_size, decoded_size, flags)].
    Returns None for files that are not this .DATNX layout; raises ValueError
    on recognized archives with damaged headers, indices, markers, ranges, or flags.
    """
    with open(path, 'rb') as f:
        f.seek(0, 2)
        size = f.tell()
        if size < HEADER_SIZE + INDEX_HEADER_SIZE:
            return None
        f.seek(0)
        head = f.read(HEADER_SIZE)
        if len(head) != HEADER_SIZE:
            return None
        index_offset, index_size = struct.unpack('<QQ', head)
        if index_offset < HEADER_SIZE or index_size < INDEX_HEADER_SIZE or index_offset > size - INDEX_HEADER_SIZE:
            return None
        f.seek(index_offset)
        ih = f.read(INDEX_HEADER_SIZE)
        if len(ih) != INDEX_HEADER_SIZE:
            return None
        version, count = struct.unpack('<iI', ih)
        if version != VERSION:
            return None
        _range(index_offset, index_size, size, f'{path} DATNX index')
        if index_size > MAX_TABLE:
            raise ValueError(f'{path}: DATNX index length {index_size:#x} exceeds limit {MAX_TABLE:#x}')
        expected = INDEX_HEADER_SIZE + count * ENTRY_STRIDE
        if index_size != expected:
            raise ValueError(f'{path}: DATNX index length {index_size:#x} disagrees with {count} entries ({expected:#x})')
        table = f.read(index_size - INDEX_HEADER_SIZE)
        if len(table) != index_size - INDEX_HEADER_SIZE:
            raise ValueError(f'{path}: truncated DATNX index')
    index_end = index_offset + index_size
    out = []
    for i in range(count):
        off, marker, stored, decoded, flags = struct.unpack_from('<QIIII', table, i * RECORD_SIZE)
        if marker != MARKER:
            raise ValueError(f'{path}: DATNX entry {i} has marker {marker:#x}, expected {MARKER:#x}')
        if flags not in (FLAG_RAW, FLAG_LZHAM):
            raise ValueError(f'{path}: DATNX entry {i} has unsupported compression flags {flags:#010x}')
        if flags == FLAG_RAW and stored != decoded:
            raise ValueError(f'{path}: DATNX raw entry {i} has stored {stored:#x} != decoded {decoded:#x}')
        if decoded > MAX_MEMBER:
            raise ValueError(f'{path}: DATNX entry {i} decoded length {decoded:#x} exceeds limit {MAX_MEMBER:#x}')
        if stored > MAX_MEMBER * 2:
            raise ValueError(f'{path}: DATNX entry {i} stored length {stored:#x} exceeds limit {MAX_MEMBER * 2:#x}')
        if stored:
            if off < HEADER_SIZE:
                raise ValueError(f'{path}: DATNX entry {i} at {off:#x} overlaps archive header')
            _range(off, stored, size, f'{path} DATNX entry {i}')
            if off < index_end and off + stored > index_offset:
                raise ValueError(f'{path}: DATNX entry {i} ({off:#x}+{stored:#x}) overlaps DATNX index')
        else:
            _range(off, 0, size, f'{path} DATNX entry {i}')
        out.append((i, off, stored, decoded, flags))
    return out


def read(f, entry, decode=None):
    """Read and decode one DATNX entry from an open archive file object."""
    idx, off, stored, decoded, flags = entry
    f.seek(off)
    raw = f.read(stored) if stored else b''
    if len(raw) != stored:
        raise ValueError(f'entry {idx}: truncated data ({len(raw):#x} of {stored:#x} bytes)')
    if flags == FLAG_RAW:
        if stored != decoded:
            raise ValueError(f'entry {idx}: raw stored length {stored:#x} disagrees with decoded {decoded:#x}')
        return raw
    if flags == FLAG_LZHAM:
        data = (decode or lzham.decompress)(raw, decoded, dict_size_log2=DICT_SIZE_LOG2)
        if len(data) != decoded:
            raise ValueError(f'entry {idx}: LZHAM decoded {len(data):#x} bytes, expected {decoded:#x}')
        return data
    raise ValueError(f'entry {idx}: unsupported compression flags {flags:#010x}')
