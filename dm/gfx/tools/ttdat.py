"""TT Games' CC4 v2 DAT indices and shader members.

The DAT's little-endian pointer names a big-endian .CC40TAD index. Name
records form a folder tree. Layout -11 uses 32-bit path hashes. Layouts
-12 and -13 use 64-bit FNV-1a hashes. Layouts -11 and -12 use full 64-bit
offsets, while -13 stores packing flags in the high byte. Only shader
members are read.
https://github.com/linterniGamer/Tt-Games-quickbms-scripts/blob/main/files/ttgames_TSS.bms
https://github.com/seedds/nxnative/issues/3595
"""
import struct
import zlib
from romfs import open

MAGIC = b'.CC40TAD'
MAX_TABLE = 64 << 20
MAX_MEMBER = 64 << 20


def _range(offset, size, end, what):
    if offset < 0 or size < 0 or offset > end or size > end - offset:
        raise ValueError(f'{what}: range {offset:#x}+{size:#x} exceeds {end:#x} bytes')


def index_header(f):
    """(index offset, length, header), or None for a different DAT format."""
    f.seek(0, 2); size = f.tell(); f.seek(0); h = f.read(8)
    if len(h) < 8: return None
    offset, length = struct.unpack('<II', h)
    if offset & 0x80000000: offset = ((offset ^ 0xffffffff) + 1) << 8
    if offset < 8 or offset > size - 12: return None
    f.seek(offset); header = f.read(32)
    if header[4:12] != MAGIC: return None
    if len(header) < 32: raise ValueError('CC4 index: truncated header')
    _range(offset, length, size, 'CC4 index')
    if not 32 <= length <= MAX_TABLE: raise ValueError(f'CC4 index: invalid length {length}')
    return offset, length, header


def needs_oodle(path):
    """Probe shader members for OODL framing. The splitter reports damaged archives."""
    try:
        shaders = entries(path)
        if shaders:
            with open(path, 'rb') as f:
                for _, offset, stored, _ in shaders:
                    if stored >= 4:
                        f.seek(offset)
                        if f.read(4) == b'OODL': return True
    except (OSError, ValueError):
        pass
    return False


def name_hash(name, kind=-13):
    if kind == -11:
        value, prime, mask = 0x811c9dc5, 0x199933, 0xffffffff
    else:
        value, prime, mask = 0xcbf29ce484222325, 1099511628211, 0xffffffffffffffff
    for byte in name.replace('/', '\\').lstrip('\\').upper().encode('utf-8'):
        value = ((value ^ byte) * prime) & mask
    return value


def entries(path):
    """Shader members as (name, offset, stored length, decoded length).
    Unrecognized archives return None. Recognized invalid indices fail before
    any member is decoded. No archive path is materialized on the filesystem.
    """
    with open(path, 'rb') as f:
        header = index_header(f)
        if header is None: return None
        offset, length, h = header
        hlen, _, kind, version, count, names, strings = struct.unpack('>I8si4I', h)
        if version != 2 or kind not in (-11, -12, -13): raise ValueError(f'{path}: unsupported CC4 version {version}, layout {kind}')
        if hlen + 4 != length: raise ValueError(f'{path}: CC4 index length disagrees with its header')
        hash_record = struct.Struct('>I' if kind == -11 else '>Q')
        names_at = 32 + strings + 4
        files_at = names_at + 12 * names + 8
        hashes_at = files_at + 16 * count
        hashes_size = hash_record.size * count
        _range(32, strings, length, 'CC4 name strings')
        _range(names_at, 12 * names + 8, length, 'CC4 name records')
        _range(files_at, 16 * count + hashes_size, length, 'CC4 files and hashes')
        f.seek(offset); data = f.read(length)
    if len(data) != length: raise ValueError(f'{path}: truncated CC4 index')
    if struct.unpack_from('>iI', data, files_at - 8) != (kind, count): raise ValueError(f'{path}: CC4 file counts disagree')
    hashes, ambiguous = {}, set()
    for i in range(count):
        key = hash_record.unpack_from(data, hashes_at + hash_record.size * i)[0]
        # 2026-12-05 (LEGO CITY UNDERCOVER v196608 GAME0.DAT): two files can share a hash. That only matters if a shader member name hashes to it; every other duplicate is harmless
        if key in hashes: ambiguous.add(key)
        hashes[key] = i
    folders, out = {0: ''}, []
    for i in range(names):
        no, parent, _, _, file_id = struct.unpack_from('>I4H', data, names_at + 12 * i)
        if no == 0xffffffff: continue
        _range(no, 1, strings, 'CC4 name')
        end = data.find(b'\0', 32 + no, 32 + strings)
        if end < 0: raise ValueError(f'{path}: unterminated CC4 name')
        if parent not in folders: raise ValueError(f'{path}: CC4 name {i} has an unknown parent {parent}')
        name = data[32 + no:end].decode('utf-8')
        full = folders[parent] + name
        if len(full) > 4096: raise ValueError(f'{path}: CC4 path exceeds 4096 characters')
        if not file_id and i != names - 1:
            folders[i] = full + '/'; continue
        if not full.lower().endswith('.nnx_shaders'): continue
        key = name_hash(full, kind)
        if key not in hashes: raise ValueError(f'{path}/{full}: no matching CC4 file hash')
        if key in ambiguous: raise ValueError(f'{path}/{full}: its CC4 file hash is shared by several files')
        encoded, stored, raw = struct.unpack_from('>QII', data, files_at + 16 * hashes[key])
        at = encoded & 0x00ffffffffffffff if kind == -13 else encoded
        raw &= 0x7fffffff
        _range(at, stored, offset, f'{path}/{full}')
        if not 0 < raw <= MAX_MEMBER: raise ValueError(f'{path}/{full}: invalid shader member length {raw}')
        if not 0 < stored <= MAX_MEMBER * 2: raise ValueError(f'{path}/{full}: invalid stored shader length {stored}')
        out.append((full, at, stored, raw))
    return out


def _inflate_dflt(data, size, name):
    # The DLC's DFLT chunks each contain one final DEFLATE block. Its
    # dynamic Huffman type is 0 instead of 2. Fixed Huffman keeps type 1.
    header = data[0] & 7
    if header == 1:
        data = bytes([data[0] | 4]) + data[1:]
    elif header != 3:
        raise ValueError(f'{name}: unsupported DFLT block header {header:#x}')
    decoder = zlib.decompressobj(-15)
    try:
        out = decoder.decompress(data, size + 1)
    except zlib.error as exc:
        raise ValueError(f'{name}: invalid DFLT stream') from exc
    if not decoder.eof or decoder.unused_data or len(out) != size:
        raise ValueError(f'{name}: DFLT stream disagrees with its chunk length')
    return out


def _inflate_rfpk(data, size, name):
    """Decode TT's headerless RFPK bytecode within the enclosing chunk lengths."""
    out = bytearray()
    pos = 0
    while pos < len(data):
        op = data[pos]
        pos += 1
        distance = match = 0
        if op < 0x80:
            if pos >= len(data): raise ValueError(f'{name}: truncated RFPK command')
            literal = (op >> 2) & 3
            match = (op >> 4) + 3
            distance = ((op & 3) << 8) + data[pos] + 1
            pos += 1
        elif op < 0xc0:
            if pos + 2 > len(data): raise ValueError(f'{name}: truncated RFPK command')
            hi, lo = data[pos:pos + 2]
            literal = hi >> 6
            match = (op & 63) + 4
            distance = ((hi & 63) << 8) + lo + 1
            pos += 2
        elif op < 0xe0:
            if pos + 3 > len(data): raise ValueError(f'{name}: truncated RFPK command')
            hi, lo, extra = data[pos:pos + 3]
            literal = (op >> 3) & 3
            match = ((op & 7) << 7) + extra + 5
            distance = (hi << 8) + lo + 1
            pos += 3
        elif op < 0xfc:
            literal = 4 * (op - 0xdf)
        else:
            literal = op & 3

        if pos + literal > len(data): raise ValueError(f'{name}: truncated RFPK literals')
        if len(out) + literal + match > size: raise ValueError(f'{name}: RFPK output exceeds chunk length')
        out.extend(data[pos:pos + literal])
        pos += literal
        if match:
            start = len(out) - distance
            if start < 0: raise ValueError(f'{name}: invalid RFPK backreference')
            # An overlapping copy repeats the bytes leading up to the write position.
            seed = out[start:start + min(distance, match)]
            repeats, tail = divmod(match, len(seed))
            out.extend(seed * repeats)
            out.extend(seed[:tail])
    if len(out) != size: raise ValueError(f'{name}: RFPK output disagrees with chunk length')
    return bytes(out)


def read(f, entry, decode):
    """Decode a bounded member, using the game's own Oodle for OODL chunks."""
    name, offset, stored, size = entry
    f.seek(offset); tag = f.read(4); f.seek(offset)
    if tag not in (b'OODL', b'DFLT', b'RFPK'):
        if stored != size: raise ValueError(f'{name}: unsupported TT Games compression {tag!r}')
        data = f.read(size)
        if len(data) != size: raise ValueError(f'{name}: truncated stored member')
        return data
    codec = tag.decode('ascii')
    remaining, out = stored, bytearray()
    while remaining:
        if remaining < 12: raise ValueError(f'{name}: truncated {codec} header')
        header = f.read(12)
        if len(header) != 12: raise ValueError(f'{name}: truncated {codec} header')
        magic, packed, raw = struct.unpack('<4sII', header)
        if magic != tag or not packed or not raw or packed > min(remaining - 12, MAX_MEMBER) or raw > size - len(out):
            raise ValueError(f'{name}: invalid {codec} chunk header')
        data = f.read(packed)
        if len(data) != packed: raise ValueError(f'{name}: truncated {codec} chunk')
        if packed == raw:
            chunk = data
        elif tag == b'DFLT':
            chunk = _inflate_dflt(data, raw, name)
        elif tag == b'RFPK':
            chunk = _inflate_rfpk(data, raw, name)
        else:
            chunk = decode(data, raw)
        if len(chunk) != raw: raise ValueError(f'{name}: Oodle returned the wrong length')
        out += chunk; remaining -= 12 + packed
    if len(out) != size: raise ValueError(f'{name}: {codec} decoded length disagrees with the index')
    return bytes(out)
