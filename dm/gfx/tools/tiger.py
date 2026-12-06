"""Foundation Engine's Switch Tiger archives and their NVN shader libraries."""

from contextlib import ExitStack
import re
import struct
import zlib

from romfs import open
from shader_binary import CTL_MAGIC, red


TAFS3 = b'TAFS\x03\0\0\0'
TIGER_PART = re.compile(r'(.+)\.(\d{3})(\.tiger)\Z', re.IGNORECASE)
RESOURCE_COLLECTION = b'\x16\0\0\0'
SHADER_LIBRARY = 9
MAX_LIBRARY = 16 << 20


def shader_sections(path, label):
    """Read shader libraries through the TAFS index and its version 22 resource collections.

    The index is at the start of part zero. Each packed location uses low bits for the part
    and archive ID, with the byte offset in bits 11 and up. Switch ports with local references
    use archive ID zero. Read each library once even when multiple collections refer to it.
    Return None for files outside this format and an empty list for continuation parts.
    """
    match = TIGER_PART.fullmatch(path)
    if not match:
        return None
    stem, current_part, suffix = match[1], int(match[2]), match[3]
    try:
        index = open(f'{stem}.000{suffix}' if current_part else path, 'rb')
    except FileNotFoundError:
        return None
    with index:
        header = index.read(52)
        if len(header) != 52 or header[:8] != TAFS3 or not header[20:].startswith(b'nx-'):
            return None
        parts, count = struct.unpack_from('<2I', header, 8)
        if not 0 < parts <= 16 or not 0 < count <= (index.seek(0, 2) - 52) // 16:
            red(f'{label}: invalid Tiger index size or part count')
        if current_part:
            return [] if current_part < parts else None
        index.seek(52)
        with ExitStack() as stack:
            files = [stack.enter_context(open(f'{stem}.{part:03}{suffix}', 'rb')) for part in range(parts)]
            sizes = [f.seek(0, 2) for f in files]
            libraries = library_locations(rows(index, count), files, sizes, label)
            found = []
            for (part, offset), size in sorted(libraries.items()):
                where = f'{label[:-len("000.tiger")]}{part:03}{suffix}#TIGER@{offset:#x}'
                f = files[part]
                f.seek(offset)
                found.extend(library_sections(cdrm(f.read(size), where), where))
            return found


def rows(f, count):
    """Read a table of four-word entries in bounded batches."""
    while count:
        batch = min(count, 4096)
        yield from struct.iter_unpack('<4I', f.read(16 * batch))
        count -= batch


def library_locations(entries, files, sizes, label):
    libraries = {}
    for _, _, size, packed in entries:
        if size < 32 or packed & 0x7f0:
            continue
        part, offset = packed & 15, packed & ~0x7ff
        if part >= len(files) or size > sizes[part] - offset:
            red(f'{label}: Tiger file entry at part {part} offset {offset:#x} exceeds its part')
        f = files[part]
        f.seek(offset)
        head = f.read(32)
        if head[:4] != RESOURCE_COLLECTION:
            continue
        includes, deps, count = struct.unpack_from('<2I12xI', head, 4)
        start = 32 + 20 * count + includes + deps
        # Other files can begin with the same version word. A full collection has both
        # counted tables and its dependency strings inside the indexed file range.
        if start + 16 * count != size:
            continue
        f.seek(offset + start)
        for key, location, stored, _ in rows(f, count):
            if key >> 24 != SHADER_LIBRARY:
                continue
            shader_part, shader_offset = location & 15, location & ~0x7ff
            if location & 0x7f0 or shader_part >= len(files) or not 0 < stored <= min(MAX_LIBRARY, sizes[shader_part] - shader_offset):
                red(f'{label}: invalid Tiger shader library {key & 0xffffff:#x} at {location:#x} ({stored:#x} bytes)')
            loc = shader_part, shader_offset
            if libraries.setdefault(loc, stored) != stored:
                red(f'{label}: conflicting sizes for the Tiger shader library at {location:#x}')
    return libraries


def cdrm(data, label):
    """Join stored and zlib CDRM blocks. The table and every payload are 16-byte aligned."""
    if len(data) < 16 or data[:8] != b'CDRM\0\0\0\0':
        red(f'{label}: invalid CDRM header')
    count, = struct.unpack_from('<I', data, 8)
    end_table = 16 + 8 * count
    if not count or end_table > len(data):
        red(f'{label}: invalid CDRM block table')
    out, at = bytearray(), (end_table + 15) & ~15
    for index, (attr, stored) in enumerate(struct.iter_unpack('<2I', data[16:end_table])):
        kind, size = attr & 0xff, attr >> 8
        if not 0 < stored <= len(data) - at or not 0 < size <= MAX_LIBRARY - len(out):
            red(f'{label}: invalid CDRM block {index} range or size')
        block = data[at:at + stored]
        if kind == 2:
            dec = zlib.decompressobj()
            try:
                block = dec.decompress(block, size + 1)
            except zlib.error as error:
                red(f'{label}: invalid CDRM zlib block {index}: {error}')
            if not dec.eof or dec.unused_data:
                red(f'{label}: incomplete or overlong CDRM zlib block {index}')
        elif kind != 1:
            red(f'{label}: unknown CDRM compression {kind} in block {index}')
        if len(block) != size:
            red(f'{label}: CDRM block {index} decodes to {len(block)} bytes, expected {size}')
        out.extend(block)
        at = (at + stored + 15) & ~15
    return out


def library_sections(data, label):
    """Library v1 has one offset per variant, v2 has four slots with absent entries set to -1.

    Offsets and the total size start four bytes into the library. A BAADF00D record has a
    size, a hash, packed code and control lengths and, in v2, variable vertex metadata.
    Code and control sections occupy the tail of the record, past that metadata.
    """
    if len(data) < 12:
        red(f'{label}: truncated Tiger shader library header')
    version, table_size, size = struct.unpack_from('<3I', data)
    table_end = 12 + table_size
    if version not in (1, 2) or size + 4 != len(data) or not 0 < table_size <= len(data) - 12 or table_size % (4 if version == 1 else 16):
        red(f'{label}: invalid Tiger shader library layout (version {version})')
    offsets = sorted({offset + 4 for offset, in struct.iter_unpack('<I', data[12:table_end]) if offset != 0xffffffff})
    ends = offsets[1:] + [len(data)]
    for at, limit in zip(offsets, ends):
        where = f'{label}+{at:#x}'
        if not table_end <= at <= limit - 24 or limit > len(data):
            red(f'{where}: Tiger shader record outside its data range')
        tag, length, _, _, code_size, ctl_size = struct.unpack_from('<6I', data, at)
        code_size, ctl_size = code_size >> 16, ctl_size & 0xffff
        end = at + length
        control_at = end - ctl_size
        code_at = control_at - code_size
        if tag != 0xbaadf00d or end > limit or code_at < at + 24 or not code_size or ctl_size < 0x760 or data[control_at:control_at + 4] != CTL_MAGIC:
            red(f'{where}: invalid Tiger shader record')
        yield where, bytes(data[control_at:end]), bytes(data[code_at:control_at])
