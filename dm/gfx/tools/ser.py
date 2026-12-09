"""Shader members of id Tech 6's SER version 5 resource containers (DOOM, 2016).

An index file is the magic, a u32 at +4 whose meaning is not established (the file's length minus 0x20 in DOOM's four), zeros to +0x20, a u32 entry count and the entries up to the end of the file:
a u32 resource id, three strings (a u32 little-endian length and its bytes: type, name and file path), a u64 offset, u32 size, stored size and flags, and a u8 container number, the numbers big-endian.
master.index is a second form, an index list: a u32 count at +4 and that many pairs of strings naming other index files; it lists no resources.
The indexes of a family are generations beside its containers: <family>.index, <family>.pindex and <family>_NNN.pindex; <family>.resources is container 0, <family>.patch container 1 and
<family>_NNN.patch container NNN. A later generation lists every resource with the container holding its current copy. A member is stored size bytes at offset, a raw Deflate stream when the
stored size differs from the size. Only the renderProg members generated/nx/*.sb hold GLSLC outputs, each behind an 8-byte header (a u32 checksum and the payload length minus 8).
"""

import struct

from romfs import os, open


MAGIC = b'\x05SER'
INDEX_EXTENSIONS = ('.index', '.pindex')
HEADER_SIZE = 0x24
PROGRAM_SIZE = 8
MAX_MEMBER = 64 << 20   # bound each read and inflation; the largest measured program is 103 KiB


def entries(path):
    """The resources one index lists, in its order: (type, name, file, offset, size, stored size, container number) each. [] for an index list (it names other index files) and for an index without entries"""
    with open(path, 'rb') as f: d = f.read()
    if len(d) >= 8 and _index_list(d): return []
    if len(d) < HEADER_SIZE: raise ValueError(f'{path}: truncated index header')
    out, at = [], HEADER_SIZE
    for i in range(struct.unpack_from('>I', d, 0x20)[0]):
        if at + 4 > len(d): raise ValueError(f'{path}: entry {i} runs past the end of the index')
        at += 4   # the resource id
        strings = []
        for _ in range(3):
            if at + 4 > len(d): raise ValueError(f'{path}: a string of entry {i} runs past the end of the index')
            n, = struct.unpack_from('<I', d, at); at += 4
            if at + n > len(d): raise ValueError(f'{path}: a string of entry {i} runs past the end of the index')
            strings.append(d[at:at + n].decode('utf-8', errors='replace')); at += n
        if at + 21 > len(d): raise ValueError(f'{path}: entry {i} runs past the end of the index')
        offset, size, stored, _, number = struct.unpack_from('>QIIIB', d, at); at += 21
        out.append((*strings, offset, size, stored, number))
    if at != len(d): raise ValueError(f'{path}: the entries end at {at:#x}, the index at {len(d):#x}')
    return out


def _index_list(d):
    """Whether d is an index list (master.index): a u32 count at +4 and twice as many strings (a u32 length and its bytes each) ending at the end of the file"""
    count = 2 * struct.unpack_from('>I', d, 4)[0]
    if 8 + 4 * count > len(d): return False
    at = 8
    for _ in range(count):
        at += 4 + struct.unpack_from('<I', d, at)[0]
        if at > len(d): return False
    return at == len(d)


def family(path):
    """(family, generation) an index file's name gives: <family>.index is generation 0, <family>.pindex generation 1 and <family>_NNN.pindex generation NNN"""
    name, ext = os.path.splitext(os.path.basename(path))
    if name[-4:-3] == '_' and name[-3:].isdecimal(): return name[:-4], int(name[-3:])
    return name, 1 if ext.lower() == '.pindex' else 0


def shader_members(indexes, files):
    """The shader members the indexes of one family list (shader_split.py ser_jobs groups the files by family), as its newest index lists them: a later generation lists every
    resource with the container holding its current copy, and one that only an earlier generation lists is gone (DOOM's base index keeps 812 programs of its first version that its
    newest index does not have). A resource the index lists twice, at two offsets, holds the same bytes twice (263 of DOOM's shader members are) and is read once.
    → [(container path, rel, [(file, offset, stored size, size), …]), …], the containers in the order of their rel and the members in the index's order"""
    rel_of = {p: r for p, r in files}
    newest = {}
    for path, _ in indexes:
        stem, generation = family(path)
        if generation > newest.get(stem, (-1, None))[0]: newest[stem] = (generation, path)
    members, sizes, seen = {}, {}, set()
    for _, path in newest.values():
        stem = family(path)[0]
        for kind, resource, file, offset, size, stored, number in entries(path):
            if (kind, resource, file) in seen: continue   # listed twice: one copy is enough
            seen.add((kind, resource, file))
            if kind != 'renderProg' or not file.startswith('generated/nx/') or not file.endswith('.sb') or not stored or not size: continue
            base = f'{stem}.resources' if number == 0 else f'{stem}.patch' if number == 1 else f'{stem}_{number:03d}.patch'
            container = os.path.join(os.path.dirname(path), base)
            if container not in rel_of: raise ValueError(f'{path}: shader {file} names container {base}, which is not among the files')
            if container not in sizes: sizes[container] = os.path.getsize(container)
            if offset + stored > sizes[container]: raise ValueError(f'{path}: shader {file}: payload lies outside {base}')
            if max(stored, size) > MAX_MEMBER: raise ValueError(f'{path}: shader {file}: payload exceeds {MAX_MEMBER >> 20} MiB limit')
            members.setdefault(container, []).append((file, offset, stored, size))
    return sorted(((p, rel_of[p], m) for p, m in members.items()), key=lambda container: container[1])
