"""Shader members of id Tech 6, 7 and Motor's IDCL version 12 and 13 resource archives.

Each 0x90-byte directory entry's +0x20 indexes a type/name pair of u64 string
indices. The pairs can be at odd indices (Wolfenstein II's base archive). The
string offsets are relative to the end of their table. The layouts put the
archive counts and table pointers at different offsets in the header (standard
0x78 used by v12 and Wolfenstein: Youngblood's v13, v12 extended 0x7c, and
Motor's v13 0x88 with 16-byte extra records before the 4-byte dependency
indices and 8-byte string references).
Only renderProgResource / renderprogresource / renderprogdxrpipeline members
hold the renderer's GLSLC outputs. Their index gives file offset, stored size
and decoded size at +0x38. Compressed shader members are bare Oodle streams.
"""

import struct

from romfs import mmap, open


MAGIC = b'IDCL\x0c\0\0\0'
MAGIC_V13 = b'IDCL\x0d\0\0\0'
MAGICS = (MAGIC, MAGIC_V13)
SHADER_TYPE = b'renderProgResource\0'
SHADER_TYPES = (SHADER_TYPE, b'renderprogresource\0', b'renderprogdxrpipeline\0')
HEADER_SIZE = 0x78
EXTENDED_HEADER_SIZE = 0x7C
V13_HEADER_SIZE = 0x88
ENTRY_SIZE = 0x90
MAX_MEMBER = 64 << 20   # bound each read and Oodle allocation; the largest measured program is ~18 MiB


def shaders(path):
    """Return (name, offset, stored size, decoded size) for each shader member."""
    with open(path, 'rb') as f:
        if f.read(len(MAGIC)) not in MAGICS:
            return []
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as archive:
            return _shader_entries(archive, path)


def _shader_entries(archive, path):
    if len(archive) < HEADER_SIZE:
        raise ValueError(f'{path}: truncated IDCL header')
    magic = bytes(archive[:len(MAGIC)])
    if magic == MAGIC_V13 and struct.unpack_from('<Q', archive, 0x58)[0] != HEADER_SIZE:
        if len(archive) < V13_HEADER_SIZE:
            raise ValueError(f'{path}: truncated IDCL header')
        header_size = V13_HEADER_SIZE
        count, _, dep_idx_count, ref_count, extra_count = struct.unpack_from('<5I', archive, 0x24)
        _, names, names_end, directory, _, ids, data = struct.unpack_from('<7Q', archive, 0x3c)
        refs_end, = struct.unpack_from('<Q', archive, 0x78)
        refs = ids + 16 * extra_count + 4 * dep_idx_count
        if not (header_size <= directory <= directory + ENTRY_SIZE * count <= names
                and names + 8 <= names_end <= ids <= refs <= refs + 8 * ref_count == refs_end <= min(data, len(archive))):
            raise ValueError(f'{path}: IDCL directory or name tables outside the archive')
    else:
        # The extended v12 layout places its directory start at +0x50. The
        # standard 0x78 layout (v12 and Wolfenstein: Youngblood's v13) puts the
        # name table's end there (at least 0x80 even when its directory is empty)
        # and its directory start at +0x58.
        if magic == MAGIC and struct.unpack_from('<Q', archive, 0x50)[0] == EXTENDED_HEADER_SIZE:
            header_size = EXTENDED_HEADER_SIZE
            count, _, id_count, ref_count = struct.unpack_from('<4I', archive, 0x20)
            names, names_end, directory, _, ids, data = struct.unpack_from('<6Q', archive, 0x40)
        else:
            header_size = HEADER_SIZE
            count, _, id_count, ref_count = struct.unpack_from('<4I', archive, 0x28)
            names, names_end, directory, _, ids, data = struct.unpack_from('<6Q', archive, 0x48)
        refs = ids + 4 * id_count
        # Empty archives end at the metadata footer before the aligned payload start.
        if not (header_size <= directory <= directory + ENTRY_SIZE * count <= names
                and names + 8 <= names_end <= ids <= refs <= refs + 8 * ref_count <= min(data, len(archive))):
            raise ValueError(f'{path}: IDCL directory or name tables outside the archive')
    string_count, = struct.unpack_from('<Q', archive, names)
    string_base = names + 8 * (string_count + 1)
    if string_base > names_end:
        raise ValueError(f'{path}: IDCL string offsets outside the name table')

    def string_at(index):
        if index >= string_count:
            raise ValueError(f'{path}: IDCL string index {index} outside the name table')
        offset, = struct.unpack_from('<Q', archive, names + 8 * (index + 1))
        if offset >= names_end - string_base:
            raise ValueError(f'{path}: IDCL string offset {offset:#x} outside the name table')
        return string_base + offset

    is_shader_type, members = {}, []
    for offset in range(directory, directory + count * ENTRY_SIZE, ENTRY_SIZE):
        reference, = struct.unpack_from('<Q', archive, offset + 0x20)
        if reference + 1 >= ref_count:
            raise ValueError(f'{path}: IDCL reference {reference} outside the type and name table')
        type_index, name_index = struct.unpack_from('<2Q', archive, refs + 8 * reference)
        if type_index not in is_shader_type:
            type_start = string_at(type_index)
            is_shader_type[type_index] = any(
                type_start + len(kind) <= names_end and archive[type_start:type_start + len(kind)] == kind
                for kind in SHADER_TYPES
            )
        if not is_shader_type[type_index]:
            continue
        start = string_at(name_index)
        end = archive.find(b'\0', start, names_end)
        if end < 0:
            raise ValueError(f'{path}: unterminated IDCL shader name')
        name = archive[start:end].decode('utf-8', errors='replace')
        begin, stored, size = struct.unpack_from('<3Q', archive, offset + 0x38)
        if not data <= begin <= len(archive) or not 0 < stored <= len(archive) - begin or not size:
            raise ValueError(f'{path}: IDCL shader {name}: invalid payload range or size')
        if max(stored, size) > MAX_MEMBER:
            raise ValueError(f'{path}: IDCL shader {name}: payload exceeds {MAX_MEMBER >> 20} MiB limit')
        members.append((name, begin, stored, size))
    return members


def needs_oodle(path):
    """Probe for compressed shader members. The splitter reports damaged archives."""
    try:
        return any(stored != size for _, _, stored, size in shaders(path))
    except (OSError, ValueError):
        return False
