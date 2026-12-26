"""Shader members of id Tech 6 and 7's IDCL version 12 and 13 resource archives.

Each 0x90-byte directory entry's +0x20 indexes a type/name pair of u64 string
indices. The pairs can be at odd indices (Wolfenstein II's base archive). The
string offsets are relative to the end of their table. The two layouts put
the archive counts and table pointers at different offsets in the header.
Only renderProgResource members hold the renderer's GLSLC outputs. Their
index gives file offset, stored size and decoded size at +0x38. Compressed
shader members are bare Oodle streams. Version 13 (Indiana Jones and the
Great Circle) is the extended layout four bytes further on, with a count at
+0x34 of 16-byte records before the reference table, and names the type in
lower case.
"""

import struct

from romfs import mmap, open


MAGIC = b'IDCL\x0c\0\0\0'
MAGIC_13 = b'IDCL\x0d\0\0\0'
MAGICS = (MAGIC, MAGIC_13)
SHADER_TYPE = b'renderProgResource\0'
SHADER_TYPE_13 = b'renderprogresource\0'
# Version 13's ray-tracing pipelines (Indiana Jones and the Great Circle: two dxrpipeline members of
# gamerenderprogs_kiwi.resources): a u32 length, then one GLSLC output of every ray module (ray_modules)
RAY_TYPE_13 = b'renderprogdxrpipeline\0'
RAY = b'IDCLdxr'   # shader_split job tag for ray pipeline members
HEADER_SIZE = 0x78
EXTENDED_HEADER_SIZE = 0x7C
HEADER_SIZE_13 = 0x88
ENTRY_SIZE = 0x90
MAX_MEMBER = 64 << 20   # bound each read and Oodle allocation; the largest measured program is 6 MiB


def shaders(path, ray=False):
    """Return (name, offset, stored size, decoded size) for each shader member, or with ray each ray pipeline member."""
    with open(path, 'rb') as f:
        magic = f.read(len(MAGIC))
        if magic not in MAGICS or ray and magic != MAGIC_13:
            return []
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as archive:
            return _shader_entries(archive, path, magic == MAGIC_13, ray)


def _shader_entries(archive, path, v13=False, ray=False):
    if len(archive) < (HEADER_SIZE_13 if v13 else HEADER_SIZE):
        raise ValueError(f'{path}: truncated IDCL header')
    shader_type = RAY_TYPE_13 if ray else SHADER_TYPE_13 if v13 else SHADER_TYPE
    # The extended layout places its directory start at +0x50. The earlier
    # layout puts the name table's end there, which is at least 0x80 even
    # when its directory is empty.
    extra = 0   # version 13: 16-byte records between the id and reference tables
    if v13:
        header_size = HEADER_SIZE_13
        count, _, id_count, ref_count, extra = struct.unpack_from('<5I', archive, 0x24)
        names, names_end, directory, _, ids, data = struct.unpack_from('<6Q', archive, 0x44)
    elif struct.unpack_from('<Q', archive, 0x50)[0] == EXTENDED_HEADER_SIZE:
        header_size = EXTENDED_HEADER_SIZE
        count, _, id_count, ref_count = struct.unpack_from('<4I', archive, 0x20)
        names, names_end, directory, _, ids, data = struct.unpack_from('<6Q', archive, 0x40)
    else:
        header_size = HEADER_SIZE
        count, _, id_count, ref_count = struct.unpack_from('<4I', archive, 0x28)
        names, names_end, directory, _, ids, data = struct.unpack_from('<6Q', archive, 0x48)
    refs = ids + 16 * extra + 4 * id_count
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
            type_end = type_start + len(shader_type)
            is_shader_type[type_index] = type_end <= names_end and archive[type_start:type_end] == shader_type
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
        return any(stored != size for ray in (False, True) for _, _, stored, size in shaders(path, ray))
    except (OSError, ValueError):
        return False


def ray_modules(data):
    """A decoded ray pipeline member: (offset of its GLSLC output, its length), or None when the length prefix does not hold one."""
    if len(data) < 8:
        return None
    size, = struct.unpack_from('<I', data, 0)
    return (4, size) if 0 < size <= len(data) - 4 else None
