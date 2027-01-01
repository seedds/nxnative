"""Pixelbite CRAB v1 (.bar) archive reader with a trailing CAOE directory."""
import struct

MAGIC = b'CRAB'
HEADER = MAGIC + struct.pack('<I', 1)
FOOTER = b'CAOE'


def entries(f, exts=None):
    """Yield (name, data) for uncompressed (flags == 0) members of a CRAB v1 archive."""
    total = f.seek(0, 2)
    if total < 20: return
    f.seek(0)
    if f.read(8) != HEADER: return
    f.seek(total - 8)
    toc_off, footer = struct.unpack('<I4s', f.read(8))
    if footer != FOOTER or toc_off < 8 or toc_off + 4 > total - 8: return
    f.seek(toc_off)
    toc = f.read(total - 8 - toc_off)
    count = struct.unpack_from('<I', toc, 0)[0]
    pos = 4
    selected = []
    for _ in range(count):
        if pos + 11 > len(toc): return
        off, size, flags, name_len = struct.unpack_from('<IIBH', toc, pos); pos += 11
        if pos + name_len + 4 > len(toc): return
        name = toc[pos:pos + name_len].rstrip(b'\x00').decode('utf-8', 'replace')
        pos += name_len + 4
        if flags != 0 or off < 8 or off + size > toc_off: continue
        if exts is not None and not name.lower().endswith(exts): continue
        selected.append((name, off, size))
    for name, off, size in selected:
        f.seek(off)
        data = f.read(size)
        if len(data) == size: yield name, data
