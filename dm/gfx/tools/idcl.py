"""Shader members of id Tech's IDCL version 12 resource archives.

Two header placements share the magic and version. id Tech 6 (Wolfenstein II)
has its counts at +0x28 and its table offsets at +0x48, directory after a
0x78-byte header; id Tech 7 (DOOM Eternal) has the same fields 8 bytes earlier
(counts at +0x20, offsets at +0x40, directory at 0x7c). The table bounds pick
the placement. Each 0x90-byte directory entry's +0x20 indexes a type/name pair
of u64 string indices. The pairs can be at odd indices (Wolfenstein II's base archive). The
offset table at +0x48 names strings relative to the end of that table. Only
renderProgResource members hold the renderer's GLSLC outputs. Their index
gives file offset, stored size and decoded size at +0x38. Compressed shader
members are bare Oodle streams (Kraken in Wolfenstein II and DOOM Eternal).

id Tech 7 entries carry a u16 variation at +0x72. DOOM Eternal's base archive
keeps each render program as RES_VAR_RENDERPROG_SWITCH (48), with other code,
and as RES_VAR_RENDERPROG_SWITCH_RETAIL (311), the copy the game loads
('renderprogdatabase$variation=renderprog_switch_retail'; values from main's
enum table, main+0x63fe200 in 1.15). Its patches carry only the retail copy.
"""

import os
import re
import struct

from romfs import mmap, open


MAGIC = b'IDCL\x0c\0\0\0'
SHADER_TYPE = b'renderProgResource\0'
HEADER_SIZE = 0x78   # id Tech 6; id Tech 7 has 0x7c
ENTRY_SIZE = 0x90
# (generation, header size, counts at, table offsets at)
LAYOUTS = ((6, HEADER_SIZE, 0x28, 0x48), (7, 0x7c, 0x20, 0x40))
RETAIL = 311   # id Tech 7's RES_VAR_RENDERPROG_SWITCH_RETAIL
MAX_MEMBER = 64 << 20   # bound each read and Oodle allocation; the largest measured program is 6 MiB


def shaders(path):
    """Return (name, offset, stored size, decoded size) for each shader member."""
    return [member[:4] for member in archive_shaders(path)[1]]


def archive_shaders(path):
    """Return (generation, [(name, offset, stored size, decoded size, variation)]); generation is 6 or 7, None
    without the magic. The variation is None for id Tech 6, whose entries are not known to carry one."""
    with open(path, 'rb') as f:
        if f.read(len(MAGIC)) != MAGIC:
            return None, []
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as archive:
            return _shader_entries(archive, path)


def _tables(archive, header, counts_at, offsets_at):
    if len(archive) < header:
        return None
    count, _, id_count, ref_count = struct.unpack_from('<4I', archive, counts_at)
    names, names_end, directory, _, ids, data = struct.unpack_from('<6Q', archive, offsets_at)
    refs = ids + 4 * id_count
    # Empty archives end at the metadata footer before the aligned payload start.
    if not (header <= directory <= directory + ENTRY_SIZE * count <= names
            and names + 8 <= names_end <= ids <= refs <= refs + 8 * ref_count <= min(data, len(archive))):
        return None
    return count, ref_count, names, names_end, directory, refs, data


def _shader_entries(archive, path):
    if len(archive) < min(header for _, header, _, _ in LAYOUTS):
        raise ValueError(f'{path}: truncated IDCL header')
    fits = [(generation, tables) for generation, *at in LAYOUTS if (tables := _tables(archive, *at))]
    if len(fits) != 1:
        raise ValueError(f'{path}: IDCL directory or name tables outside the archive' if not fits else
                         f'{path}: IDCL header fits both the id Tech 6 and id Tech 7 placement')
    generation, (count, ref_count, names, names_end, directory, refs, data) = fits[0]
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
            type_end = type_start + len(SHADER_TYPE)
            is_shader_type[type_index] = type_end <= names_end and archive[type_start:type_end] == SHADER_TYPE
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
        variation = struct.unpack_from('<H', archive, offset + 0x72)[0] if generation == 7 else None
        members.append((name, begin, stored, size, variation))
    return generation, members


_PATCH = re.compile(r'_patch(\d+)(\.resources)$')


def select(archives):
    """The members the game loads, from [(path, generation, members)] (archive_shaders) → ({path: [(name, offset,
    stored size, decoded size)]}, names left out). id Tech 6 archives keep every member. id Tech 7 mounts
    <stem>_patch<N>.resources over <stem>.resources and lower N, so of each name only the newest archive's
    RETAIL copy is taken; a name without one is left out and returned."""
    chosen, newest, seen = {}, {}, set()
    order = lambda path: (_PATCH.sub(r'\2', os.fspath(path)), int(m.group(1)) if (m := _PATCH.search(os.fspath(path))) else 0)
    for path, generation, members in sorted(archives, key=lambda a: (a[1] == 7, order(a[0]) if a[1] == 7 else ())):
        chosen.setdefault(path, [])
        if generation != 7:
            chosen[path] += [member[:4] for member in members]
            continue
        stem = order(path)[0]
        for member in members:
            seen.add((stem, member[0]))
            if member[4] == RETAIL:
                newest[(stem, member[0])] = path, member[:4]
    for path, member in newest.values():
        chosen[path].append(member)
    return chosen, sorted(name for _, name in seen - set(newest))


def needs_oodle(path):
    """Probe for compressed shader members. The splitter reports damaged archives."""
    try:
        return any(stored != size for _, _, stored, size in shaders(path))
    except (OSError, ValueError):
        return False
