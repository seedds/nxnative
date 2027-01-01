"""Layer 2 major engine shader readers (Unity, Unreal, Snowdrop, Monolith, Retro, Frostbite, REDengine, Anvil)."""
import collections
import json
import posixpath
import re
import struct
import zlib

from decomp import ZSTD_MAGIC, lz4_block
from romfs import open, os
from shader_binary import (CS_MAGIC, CTL_MAGIC, GFX_MAGIC, NVN2_KEY_CTL, UE3_TAG, check, field,
                           nvn2_ctl, nvn2_stage, red, span, sph_stage, ue3_chunk_start, ue3_package, zstd_mod)
from split import compression as _comp, glslc as _glslc
from split.compression import ZLIB_HEAD, retro_lzss8
from split.glslc import GLSLC_MAGIC, glslc_layout
from split.nvn import ndsr_shaders
from split.records import pixel_input_cover, skey, unreadable_why
import uepak


def configure_unity(common, trees):
    """Set process-local Unity common strings and borrowed type trees for a worker."""
    global COMMON, TREES
    COMMON = common
    TREES = trees


SNOWDROP_RECORD = rb'(?:[\xc5\xc6]\x00\xcd\xab|\xef\x02\xbc\xda)'

SNOWDROP_NVN2 = b'\xef\x02\xbc\xda'

SNOWDROP_TOC = b'WEST'

def snowdrop_wrapped(d, label):
    """Shader cache records can themselves be SDF zstd chunks. Peek at the decoded header of each frame, and finish only frames starting with a cache record, not other assets.
    Incremental input keeps false frame magics and a large enclosing slice from causing an unbounded copy of all trailing bytes."""
    zstd = zstd_mod()
    for m in re.finditer(re.escape(ZSTD_MAGIC), d):
        h = pos = m.start(); dec = zstd.ZstdDecompressor(); head = b''
        try:
            while len(head) < 20 and not dec.eof:
                chunk = d[pos:pos + 0x20000] if dec.needs_input else b''
                if dec.needs_input and not chunk: break
                pos += len(chunk); head += dec.decompress(chunk, 20 - len(head))
        except zstd.ZstdError: continue   # a magic inside another compressed asset
        if len(head) != 20 or not re.match(SNOWDROP_RECORD, head): continue
        parts = [head]
        try:
            while not dec.eof:
                chunk = d[pos:pos + 0x20000] if dec.needs_input else b''
                if dec.needs_input and not chunk: red(f'{label} Snowdrop chunk @{h:#x}: truncated frame')
                pos += len(chunk); parts.append(dec.decompress(chunk))
        except zstd.ZstdError as e: red(f'{label} Snowdrop chunk @{h:#x}: {e}')
        yield h, pos - len(dec.unused_data), b''.join(parts)

def snowdrop_objects(raw, where):
    """The shader objects of one decoded Snowdrop cache record: each GLSLC / NVN2 control section sits immediately before its code area."""
    out = []
    for cm in re.finditer(re.escape(CTL_MAGIC), raw):
        c = cm.start()
        if c + NVN2_KEY_CTL <= len(raw) and nvn2_ctl(raw[c:c + NVN2_KEY_CTL]):
            nc, nk = struct.unpack_from('<I', raw, c + 0x30)[0], struct.unpack_from('<I', raw, c + 0x44)[0]
            if nc < NVN2_KEY_CTL or nc & 3 or not nk or c + nc + nk > len(raw): continue
            ctl, code = raw[c:c + nc], raw[c + nc:c + nc + nk]
            st = nvn2_stage(ctl, code)
            if st and not check(where, st, ctl, code): out.append((f'{where}:{c:#x}', st, ctl, code))
            continue
        if c + 0x708 > len(raw): continue
        nc, nk = struct.unpack_from('<I', raw, c + 0x20)[0], struct.unpack_from('<I', raw, c + 0x704)[0]
        if nc < 0x760 or nc & 3 or nk < 0x34 or c + nc + nk > len(raw): continue
        ctl, code = raw[c:c + nc], raw[c + nc:c + nc + nk]
        st = _glslc.glslc_stage(ctl, code)
        if st and not check(where, st, ctl, code): out.append((f'{where}:{c:#x}', st, ctl, code))
    return out

def snowdrop_sdf_toc(path, label):
    """Parse a Snowdrop v43+ WEST .sdftoc radix tree and return the .mcache entries grouped by package ID."""
    with open(path, 'rb') as f: toc = f.read()
    if len(toc) < 0x60 or toc[:4] != SNOWDROP_TOC: return {}
    ver, raw_sz, comp_sz = struct.unpack_from('<3I', toc, 4)
    if ver < 0x2b: return {}
    start = len(toc) - comp_sz - 0x30
    if start < 0x60 or toc[-0x30:-0x28] != b'massive\0' or toc[-8:] != b'ubisoft\0':
        red(f'{label}: unexpected Snowdrop WEST v{ver} TOC layout')
    try: data = zlib.decompress(toc[start:start + comp_sz])
    except zlib.error as e: red(f'{label}: corrupt Snowdrop WEST TOC stream: {e}')
    if len(data) != raw_sz: red(f'{label}: Snowdrop WEST TOC length {len(data)} != {raw_sz}')
    by_pkg = {}
    stack = [(0, '')]
    while stack:
        pos, prefix = stack.pop()
        if pos >= len(data): continue
        b = data[pos]
        if b == 0: continue
        if 1 <= b <= 0x1f:
            stack.append((pos + 1 + b, prefix + data[pos + 1:pos + 1 + b].decode('latin1')))
        elif 0x41 <= b <= 0x5a:
            v = b - 0x41; has_sfx = v > 10; nparts = (v - 11) if has_sfx else v; p = pos + 1; parts = []
            if nparts > 0:
                p += 4; dlen = data[p] & 3; p += 1
                if dlen: p += dlen + 8
                for _ in range(nparts):
                    fl = data[p]; p += 1
                    rlen = (fl & 3) + 1
                    rsize = int.from_bytes(data[p:p + rlen], 'little'); p += rlen
                    if fl & 0x20:
                        ctype = data[p]; sb_ = data[p + 1]; p += 2
                        cl1, cl2 = sb_ & 0xf, sb_ >> 4
                        csize = int.from_bytes(data[p:p + cl1], 'little') if cl1 else 0; p += cl1 + cl2
                    else:
                        ctype, csize = 0, rsize
                    streamed = (fl >> 6) & 1; olen = (fl >> 2) & 7
                    off = int.from_bytes(data[p:p + olen], 'little') if olen else 0; p += olen
                    pkg = struct.unpack_from('<H', data, p)[0]; p += 2
                    blks = ()
                    if ctype != 0 and not streamed and rsize > 0x10000:
                        nb = (rsize + 0xffff) >> 16
                        if nb > 1: blks = struct.unpack_from(f'<{nb}H', data, p); p += nb * 2
                    parts.append((pkg, off, rsize, csize, ctype, blks))
            name = prefix
            if has_sfx:
                sn = data[p]; p += 1
                name = prefix + data[p:p + sn].decode('latin1'); p += sn
            if name.endswith('.mcache'):
                for pkg, off, rsize, csize, ctype, blks in parts:
                    by_pkg.setdefault(pkg, []).append((off, rsize, csize, ctype, blks, name))
        else:
            right = struct.unpack_from('<I', data, pos + 1)[0]
            stack.append((right, prefix))
            stack.append((pos + 5, prefix))
    return by_pkg

def snowdrop_sdf_jobs(files, heads):
    """Snowdrop v43+ WEST .sdftoc archives (Star Wars Outlaws): read only indexed .mcache shader entries from sibling BERG .sdfdata slices."""
    jobs, taken = [], set()
    by_dir = {}
    for p, r in files: by_dir.setdefault(os.path.dirname(p), []).append((p, r))
    for p, r in files:
        h = heads[p]
        if not p.endswith('.sdftoc') or len(h) < 8 or h[:4] != SNOWDROP_TOC or struct.unpack_from('<I', h, 4)[0] < 0x2b:
            continue
        by_pkg = snowdrop_sdf_toc(p, '/' + r)
        if not by_pkg: continue
        taken.add(p)
        pkg_files = {}
        for sp, sr in by_dir.get(os.path.dirname(p), ()):
            if sp.endswith('.sdfdata') and heads[sp][:4] == b'BERG':
                taken.add(sp)
                m = re.match(r'^sdf-[^-]+-(\d+)', os.path.basename(sp))
                if m: pkg_files[int(m.group(1))] = (sp, sr)
        for pkg, items in sorted(by_pkg.items()):
            if pkg not in pkg_files: red(f'/{r}: missing Snowdrop SDF package {pkg} for .mcache shaders')
            sp, sr = pkg_files[pkg]
            items.sort()
            jobs.append((sp, sr, (SNOWDROP_TOC, items)))
    return jobs, taken

def snowdrop_sdf_shaders(path, rel, items, found):
    """Extract NVN2 shader objects from indexed Snowdrop v43 .mcache entries (stored or Oodle-compressed)."""
    with open(path, 'rb') as f:
        for off, rsize, csize, ctype, blks, name in items:
            where = f'/{rel}#SNOWDROP@{name}'
            f.seek(off)
            if ctype == 0:
                raw = f.read(rsize)
            elif ctype == 2:
                if blks:
                    parts, done = [], 0
                    for bsz in blks:
                        want = min(0x10000, rsize - done)
                        parts.append(f.read(want) if bsz == 0 else _comp.oodle(f.read(bsz), want))
                        done += want
                    raw = b''.join(parts)
                else:
                    raw = _comp.oodle(f.read(csize), rsize)
            else:
                red(f'{where}: unsupported Snowdrop SDF compression type {ctype}')
            if len(raw) != rsize: red(f'{where}: decoded {len(raw)} bytes, expected {rsize}')
            if raw[:4] == SNOWDROP_NVN2:
                if len(raw) < 20: red(f'{where}: truncated Snowdrop cache header')
                nraw, nstored = struct.unpack_from('<II', raw, 12)
                if not nstored or 20 + nstored > len(raw): red(f'{where}: stored bytes out of bounds')
                body = zlib.decompress(raw[20:20 + nstored])
                if len(body) != nraw: red(f'{where}: expected {nraw} raw bytes, got {len(body)}')
                found.extend(snowdrop_objects(body, where))
            else:
                found.extend(snowdrop_shaders(raw, where, wrapped=False))

SNOWDROP_CACHE = b'\xd4\x00\xcd\xab'   # 0xabcd00d4: the decoded head of a bare cache record (.mcache), then its kind, 0 and twice the length of what follows its 20-byte header

ZLIB_HEADERS = re.compile(b'|'.join(re.escape(bytes((cmf, flg))) for cmf in range(8, 0x79, 16)
                                   for flg in range(256) if not flg & 32 and (cmf * 256 + flg) % 31 == 0))

def snowdrop_zlib(d, label):
    """Older SDF data slices (South Park: The Fractured But Whole, SDF version 22) store each shader cache file (camel/shadercache/nx/*.mcache) as a bare zlib stream,
    without the 20-byte c5 / c6 record header: the data slice holds only the stream, at the offset its table of contents gives. Its decoded head is a 0xabcd00d4 record, and the shader objects
    inside have the same layout as in the c5 / c6 records. Find each stream by its zlib header (CMF / FLG check) and a peek at the first decoded bytes, then decode it in full: the
    base game's slice sdf-A-0200 holds 1,994 of them, matching the game's own _DataPartList.txt. A file over 64 KB is a run of 64 KB streams, decoded one after another up to the length in its head. A cheap peek rejects the other assets; bytes inside a decoded record are skipped by position"""
    out, mv, end = [], memoryview(d), 0
    for m in ZLIB_HEADERS.finditer(d):
        h = m.start()
        if h < end or h + 26 > len(d): continue
        dec = zlib.decompressobj()
        try: head = dec.decompress(mv[h:h + 256], 20)
        except zlib.error: continue
        if len(head) < 20 or head[:4] != SNOWDROP_CACHE or head[8:12] != bytes(4) or head[12:16] != head[16:20]: continue   # +4: the record's kind (0x13c, 0x65, ...)
        nraw = struct.unpack_from('<I', head, 12)[0] + 20   # the length after the 20-byte header
        parts, got, pos = [], 0, h
        while got < nraw:   # a file over 64 KB is stored as consecutive zlib streams of 64 KB each (the list's Block column)
            size = min(nraw - got, 0x10000)
            dec, lim = zlib.decompressobj(), min(pos + size + 0x500, len(d))
            try: part = dec.decompress(mv[pos:lim], size + 1)
            except zlib.error as e: red(f'{label} Snowdrop zlib record @{h:#x}, block @{pos:#x}: {e}')
            if len(part) != size or not dec.eof: red(f'{label} Snowdrop zlib record @{h:#x}: block @{pos:#x} did not finish at {size} raw bytes')
            parts.append(part); got += size; pos = lim - len(dec.unused_data)
        end = pos
        out += snowdrop_objects(b''.join(parts), f'{label}#SDFZLIB@{h:#x}')
    return out

SNOWDROP_LZ4_MAGIC = b'\x91\xd9\xcd\xbb'

SNOWDROP_LZ4_HEADER = struct.Struct('<4s4I')

SNOWDROP_BLOCK = 0x10000

def lz4_sequence_length(d, pos, n):
    if n == 15:
        while True:
            extra = d[pos]; pos += 1; n += extra
            if extra != 255: break
    return n, pos

def snowdrop_lz4_block(d, pos, size, *, prefix=False):
    """Decode one raw LZ4 block and return its end, or decode just enough to check a cache header."""
    out = bytearray()
    while True:
        token = d[pos]; pos += 1
        literals, pos = lz4_sequence_length(d, pos, token >> 4)
        remaining = size - len(out)
        if pos + literals > len(d) or (literals > remaining and not prefix):
            raise ValueError('literal run exceeds the block')
        out.extend(d[pos:pos + min(literals, remaining)])
        pos += literals
        if len(out) == size: return pos, bytes(out)

        distance = d[pos] | d[pos + 1] << 8; pos += 2
        if not 0 < distance <= len(out): raise ValueError('invalid match distance')
        length, pos = lz4_sequence_length(d, pos, token & 15)
        length += 4
        remaining = size - len(out)
        if length >= remaining and not prefix: raise ValueError('block ends in a match')
        length = min(length, remaining)
        start = len(out) - distance
        match = out[start:start + min(distance, length)]
        out.extend(match * (length // len(match)))
        out.extend(match[:length % len(match)])
        if len(out) == size: return pos, bytes(out)

def snowdrop_lz4_shaders(d, label):
    """SDF v23 cache files are raw LZ4 blocks of at most 64 KiB decoded, with no lengths between blocks.
    The first block puts the cache magic in its initial literal run. The decoded 20-byte header gives the full record length.
    Decode the header before trusting its size, then continue one block at a time and skip candidates inside the stored record.
    """
    out, end = [], 8
    for m in re.finditer(re.escape(SNOWDROP_LZ4_MAGIC), d):
        start = m.start() - 1
        if start < end or not 4 <= d[start] >> 4 < 15: continue
        try: _, header = snowdrop_lz4_block(d, start, SNOWDROP_LZ4_HEADER.size, prefix=True)
        except (IndexError, ValueError): continue   # a literal magic inside an unrelated asset
        magic, _, zero, body, reserved = SNOWDROP_LZ4_HEADER.unpack(header)
        if magic != SNOWDROP_LZ4_MAGIC or zero or reserved or body < 0x760: continue
        where = f'{label}#SNOWDROP@{start:#x}'
        size = body + SNOWDROP_LZ4_HEADER.size
        if size > min(16 << 20, (len(d) - start) * 255): red(f'{where}: invalid LZ4 cache length {size}')
        parts, end = [], start
        try:
            for offset in range(0, size, SNOWDROP_BLOCK):
                end, block = snowdrop_lz4_block(d, end, min(SNOWDROP_BLOCK, size - offset))
                parts.append(block)
        except (IndexError, ValueError) as e: red(f'{where}: incomplete LZ4 cache block at {end:#x}: {e}')
        out.extend(snowdrop_objects(b''.join(parts), where))
    return out

def snowdrop_shaders(d, label, wrapped=True):
    """Snowdrop's BERG data slices: compressed shader records have a 20-byte header {0xabcd00c5 / 0xabcd00c6, flags, 0, raw length, stored length}, then zlib / zstd data.
    Kingdom Battle uses c5 with zlib (0x838-byte controls, including headerless compute), sometimes inside another zstd chunk; Sparks of Hope uses c6 with zstd. Their shader section layout is the same.
    The shader object inside keeps each control section immediately before its code area; its own +0x20 and +0x704 give their lengths. Both sections are byte-packed, without alignment.
    Sparks of Hope's base shader slice has 17,931 records with 18,016 stages (85 hold a second stage), and its update slice adds 443 records. Other assets use bare zstd frames or
    uncompressed data without this header. Some cache records are wrapped in zstd chunks; only decoded frames starting with the cache header are shader assets. Shader programs hold one stage; pairs are selected at draw time.
    Scan by the record header and peek at decoded chunk headers, not by slice names: compressed bytes can contain a coincidental frame header, which is not another asset."""
    chunks = list(snowdrop_wrapped(d, label)) if wrapped else []
    out = [] if not wrapped else snowdrop_zlib(d, label); ci = 0
    if wrapped and d[:8] == b'BERG\x17\0\0\0': out.extend(snowdrop_lz4_shaders(d, label))
    for m in re.finditer(SNOWDROP_RECORD, d):
        h = m.start()
        while ci < len(chunks) and h >= chunks[ci][1]: ci += 1
        if ci < len(chunks) and h >= chunks[ci][0]: continue   # literal bytes inside a zstd block are not a separately stored record
        if h + 24 > len(d): continue
        zstd = d[h] == 0xc6
        if zstd:
            if d[h + 20:h + 24] != ZSTD_MAGIC: continue
        elif d[h + 20] & 0xf != 8 or int.from_bytes(d[h + 20:h + 22], 'big') % 31: continue
        nraw, nstored = struct.unpack_from('<II', d, h + 12)
        if not nstored or h + 20 + nstored > len(d): red(f'{label} Snowdrop record @{h:#x}: stored bytes out of bounds')
        stored = d[h + 20:h + 20 + nstored]
        raw = zstd_mod().decompress(stored) if zstd else zlib.decompress(stored)
        if len(raw) != nraw: red(f'{label} Snowdrop record @{h:#x}: expected {nraw} raw bytes, got {len(raw)}')
        out += snowdrop_objects(raw, f'{label}#SNOWDROP@{h:#x}')
    for h, _, raw in chunks:
        out += snowdrop_shaders(raw, f'{label}#SDFZSTD@{h:#x}', wrapped=False)
    return out

RFRM, SNVN, NVN2 = b'RFRM', b'SNVN', b'NVN2'

SNVN_STREAM = re.compile(b'x|' + re.escape(bytes.fromhex('28b52ffd')))   # where a program record's stream may start: a zlib header, or a zstd frame (snvn_records)

def rfrm_order(d, o):   # the byte order of the RFRM form or chunk at o, from its u64 length at +4: big-endian in Tropical Freeze (the Wii U engine), little-endian in Metroid Prime
    # Remastered; the reading that is a length is the small one (the other has the length's low bytes at the top)
    return '<' if struct.unpack_from('<Q', d, o + 4)[0] < struct.unpack_from('>Q', d, o + 4)[0] else '>'

def rfrm_chunk(d, o):   # a Retro Studios RFRM chunk at o: fourcc, u64 data length, u32 version, u32 version; its data follows at +0x18. → (fourcc, data start, data end, byte order)
    e = rfrm_order(d, o)
    return d[o:o + 4], o + 0x18, o + 0x18 + struct.unpack_from(e + 'Q', d, o + 4)[0], e

def rfrm_chunks(d, a, b, e=None):
    """Walk Retro Studios RFRM chunks structurally over d[a:b], recursing into RFRM forms (0x20-byte header) and yielding leaf chunks (0x18-byte header).
    Structural walking avoids matching a fourcc that occurs by chance inside compressed shader data."""
    cur = a
    while cur + 0x18 <= b:
        tag = d[cur:cur + 4]
        eo = rfrm_order(d, cur) if e is None else e
        sz = struct.unpack_from(eo + 'Q', d, cur + 4)[0]
        if tag == RFRM:
            cend = cur + 0x20 + sz
            if cend > b: cend = min(b, cur + 0x18 + sz)
            if cur + 0x20 <= cend: yield from rfrm_chunks(d, cur + 0x20, cend, eo)
        else:
            cend = cur + 0x18 + sz
            if cend > b or cend <= cur: break
            yield tag, cur + 0x18, cend, eo
        cur = cend

def snvn_records(d, a, b, label, e='>', *, nvn2=False):
    """The program records of an SNVN or NVN2 chunk's data d[a:b]: each a u32 code length, u32 control length, a byte (0), u32 stream length (in the chunk's byte order e), then a zlib or zstd stream that inflates to
    exactly the two lengths: every stage's code area back to back, then their control sections in the same order (0x840 bytes each on SDK 4, 0x880 on SDK 12; control +0x704 = its code length;
    NVN2 chunks use NVN2 control sections with own length at +0x30 and code length at +0x44).
    The tables before the records differ between files (MaterialArchive.arc's SNVN/NVN2 has one of 1,374/1,740 (offset, length) pairs, a material's has none), so the records are found by their
    own lengths: a stream header whose preceding 13 bytes give a stream that ends at exactly that length and inflates to exactly code + control bytes. Metroid Prime 4: Beyond (SDK 19)
    has the same 13 bytes before a zstd stream instead (the program's frame, then an empty one, both inside the stream length), and control sections of 0x880 bytes still, most with the
    12-byte entries of +0x7e8 after them (nctl 0x1118 for two stages, one with two entries; so nctl is only a multiple of 4); 44 bytes the lengths do not count follow each stream. → [(offset, [(ctl, code), …])]"""
    import zlib
    kind = 'NVN2' if nvn2 else 'SNVN'
    out, i = [], a + 12
    while m := SNVN_STREAM.search(d, i + 1, b):
        i = m.start()
        ncode, nctl, _, nz = struct.unpack_from(e + 'IIBI', d, i - 13)
        if not (nctl and not nctl % 4 and nctl < 1 << 20 and ncode < 1 << 24 and 0 < nz <= b - i): continue
        if d[i] == 0x78:
            z = zlib.decompressobj()
            try: y = z.decompress(d[i:i + nz])
            except zlib.error: continue
            if not z.eof or z.unused_data: continue
        else:
            try: y = zstd_mod().decompress(d[i:i + nz])
            except Exception: continue   # not a stream of whole frames: the magic's four bytes inside other data
        if len(y) != ncode + nctl: continue
        stages, k, c = [], 0, ncode
        while c < len(y):
            if y[c:c + 4] != CTL_MAGIC: red(f'{label} {kind} record @{i:#x}: no control section at {c:#x}')
            if nvn2:
                if c + NVN2_KEY_CTL > len(y) or not nvn2_ctl(y[c:c + NVN2_KEY_CTL]): red(f'{label} NVN2 record @{i:#x}: bad NVN2 control section at {c:#x}')
                n, nk = struct.unpack_from('<I', y, c + 0x30)[0], struct.unpack_from('<I', y, c + 0x44)[0]
                if n < NVN2_KEY_CTL or c + n > len(y) or k + nk > ncode: red(f'{label} NVN2 record @{i:#x}: bad NVN2 stage lengths at {c:#x}')
            else:
                n, nk = struct.unpack_from('<I', y, c + 0x20)[0], struct.unpack_from('<I', y, c + 0x704)[0]
                x, xn = struct.unpack_from('<II', y, c + 0x7e8)   # data GLSLC put after the section, not in its own length: 4 vertex stages of Metroid Prime Remastered's
                if xn and x >= n: n = x + xn                       # MaterialArchive.arc have 16 12-byte entries at +0x880 (+0x7e8 0x880, +0x7ec 0xc0, +0x7f0 16)
            stages.append((y[c:c + n], y[k:k + nk])); k += nk; c += n
            if c < len(y) and y[c:c + 4] != CTL_MAGIC: c = ncode + (c - ncode + 15 & ~15)   # Metroid Prime 4: the next section starts on 16 bytes (one entry after a first stage: 0x890)
        if k != ncode: red(f'{label} {kind} record @{i:#x}: the code areas end at {k:#x}, the control sections start at {ncode:#x}')
        out.append((i, stages)); i += nz - 1
    return out

def snvn_shaders(d, label, *, nvn2=None):
    """Retro Studios' engine (Donkey Kong Country: Tropical Freeze, Metroid Prime Remastered, Metroid Prime 4: Beyond): NVN programs in SNVN chunks (Switch 1) or NVN2 chunks (Switch 2),
    beside the D3D bytecode (DXBC) of the same materials in an SDX chunk. MaterialArchive.arc is one RFRM 'MTRL' form holding them; the .pak archives hold more in their MTRL resources
    (rfrm_shaders). Each record is one program, so its stages pair with each other (var_pairs)"""
    use_nvn2 = bool(nvn2)
    want = NVN2 if use_nvn2 else SNVN
    kind = 'NVN2' if use_nvn2 else 'SNVN'
    out = []
    for tag, a, b, e in rfrm_chunks(d, 0, len(d)):
        if tag != want: continue
        for i, stages in snvn_records(d, a, b, label, e, nvn2=use_nvn2):
            for ctl, code in stages:
                st = nvn2_stage(ctl, code) if use_nvn2 else _glslc.glslc_stage(ctl, code)
                why = check(label, st, ctl, code) if st else 'no stage in the code area'
                if why: red(f'{label} {kind} record @{i:#x}: {why}')
                out.append((f'{label}#{kind}@{i:#x}#var', st, ctl, code))
    return out

def retro_main_forms(d, label, *, nvn2=None):
    """RFRM forms compressed into main with CBufferedCompression: a type byte and three zero bytes, then the data. Tropical Freeze's startup material archive
    (NMaterialStartup::get_startup_archive_compressed_buffer, main+0x1510cf8, 5,870 bytes; ImportStartupArchive inflates it at boot) is type 1, LZSS on 8-bit units (retro_lzss8),
    an RFRM 'MTRL' form like MaterialArchive.arc: four programs, among them the CGraphicsUtilCache quads that draw the title logo. Its SNVN copies of shared code areas carry
    other control sections (+0x7d0 differs) than MaterialArchive.arc's, so they are keys of their own. Found by the stream's first literals 'RFRM'; the form's own length (+4) gives the size"""
    out = []
    for m in re.finditer(b'RFRM', d):
        p = m.start()
        if p < 5 or d[p - 5] != 1 or d[p - 4:p - 1] != b'\0\0\0': continue
        head = retro_lzss8(d[p - 1:], 0x20)
        if not head or head[:4] != RFRM or head[0x14:0x18] != b'MTRL': continue
        x = retro_lzss8(d[p - 1:], 0x20 + struct.unpack_from(rfrm_order(head, 0) + 'Q', head, 4)[0])
        if x: out += snvn_shaders(x, f'{label}@{p - 5:#x}', nvn2=nvn2)
    return out

def rfrm_shaders(d, label, *, nvn2=None):
    """A Retro Studios RFRM file: a 'PACK' archive (the .pak files) or a single form (MaterialArchive.arc, an 'MTRL' form). A pack's 'ADIR' chunk lists its resources: u32 count, then
    the entries, in the chunk's byte order. Tropical Freeze's (big-endian, the chunk right in the pack) are 36 bytes {fourcc type, 16-byte GUID, u64 offset, u64 length}; Metroid Prime
    Remastered's (little-endian, the chunk in a 'TOCC' form, the pack's first) are 52 bytes {fourcc type, 16-byte GUID, u32 version, u32 version, u64 offset, u64 length, u64 stored length},
    the stored length shorter for a compressed resource (none of its 778 MTRL resources is). Only 'MTRL' resources hold shaders (795 in Tropical Freeze's packs): an RFRM form whose data
    after its 0x20-byte header is a zlib stream, holding an RFRM 'MTRL' form with an SNVN chunk (in Metroid Prime Remastered after an 'EXPT' chunk). Metroid Prime 4: Beyond's entries
    are 60 bytes, the 52 and a u64 0, and the data of its MTRL forms is a zstd stream; its other resource types may be stored compressed (CBufferedCompression, as in retro_main_forms)"""
    if d[0x14:0x18] != b'PACK': return snvn_shaders(d, label, nvn2=nvn2)
    out, a = [], d.find(b'ADIR', 0x20)
    if a < 0: red(f'{label}: RFRM PACK without an ADIR chunk')
    _, _, end, o = rfrm_chunk(d, a)
    n = struct.unpack_from(o + 'I', d, a + 0x18)[0]
    size = (end - a - 0x1c) // n if n else 36
    if size not in (36, 52, 60) or a + 0x1c + n * size != end: red(f'{label}: ADIR of {n} entries in {end - a - 0x1c:#x} bytes, neither 36, 52 nor 60 bytes each')
    for i in range(n):
        e = a + 0x1c + size * i
        if d[e:e + 4] != b'MTRL': continue
        off, ln = struct.unpack_from(o + 'QQ', d, e + (20 if size == 36 else 28))
        stored = ln if size == 36 else struct.unpack_from(o + 'Q', d, e + 44)[0]
        if stored != ln: red(f'{label}: MTRL resource {d[e + 4:e + 20].hex()} is stored compressed ({stored:#x} of {ln:#x} bytes), which this reader does not decode')
        r = d[off:off + ln]
        if r[:4] != RFRM: red(f'{label}: MTRL resource {d[e + 4:e + 20].hex()} is not an RFRM form')
        if r[0x20:0x21] == b'\x78': r = zlib.decompress(r[0x20:])
        elif r[0x20:0x24] == ZSTD_MAGIC: r = zstd_mod().decompress(r[0x20:])
        out += snvn_shaders(r, f'{label}/{d[e + 4:e + 20].hex()}', nvn2=nvn2)
    return out

FB_CAS = 'Frostbite cas'

def frostbite_jobs(files, parts=64):
    """Frostbite (EA SPORTS FC 27): its shaders are the CompiledBytecode resources of the bundles (frostbite.resources), stored in the cas files. → ([(cas path, rel, (FB_CAS, ((offset,
    stored size, size, name), …))), …] in about equal stored sizes, the paths taken: every .toc and .cas file, which hold nothing a loose scan reads (31.8 GB in FC 27)"""
    import frostbite
    roots = {p[:-len('Data/layout.toc')] for p, _ in files if p.endswith(os.sep + os.path.join('Data', 'layout.toc'))}
    jobs, taken = [], set()
    for root in sorted(roots):
        if not frostbite.is_frostbite(root): continue
        res = frostbite.resources(root, frostbite.COMPILED_BYTECODE)
        rel_of = {p: r for p, r in files if p.startswith(root)}
        taken |= {p for p in rel_of if p.endswith(('.toc', '.cas'))}
        by_cas = collections.defaultdict(list)
        for (cas, off, stored), (size, name) in res.items(): by_cas[cas].append((off, stored, size, name))
        step = sum(stored for (_, _, stored) in res) / parts
        for cas in sorted(by_cas):
            cur, size_ = [], 0
            for e in sorted(by_cas[cas]):
                cur.append(e); size_ += e[1]
                if size_ >= step: jobs.append((cas, rel_of[cas], (FB_CAS, tuple(cur)))); cur, size_ = [], 0
            if cur: jobs.append((cas, rel_of[cas], (FB_CAS, tuple(cur))))
    return jobs, taken

def frostbite_shaders(path, rel, ents, out):
    """A range of one cas file's CompiledBytecode resources (frostbite_jobs), each decoded with the game's Oodle and read as one shader (frostbite.nvn_shader). Labels: /<cas>#<resource name>"""
    import frostbite
    from romfs import mmap
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
        for off, stored, size, name in ents:
            label = f'/{rel}#{name}'
            sh = frostbite.nvn_shader(frostbite.read(d, off, stored, size, _comp.oodle))
            if sh is None: print(f'[RED] {label}: a CompiledBytecode resource without a VNVN or 2NVN record; left out', flush=True); continue
            code, ctl = sh; st = _glslc.glslc_stage(ctl, code)
            why = check(label, st, ctl, code) if st else 'no stage in the code area header'
            if why: print(f'[RED] {label}: {why}; left out', flush=True); continue
            out.append((label, st, ctl, code))

ANVIL_CODE = b'GPUCODEONLY\0'

ANVIL_SBIN, ANVIL_NVN2 = b'SBIN', b'NVN2'

def anvil_shaders(d, label):
    """Anvil's shader records (Immortals Fenyx Rising), in its material, UI and entity resources and in the loose ShaderDataNVN.bin: 'GPUCODEONLY\\0', u32 code area length, the code area,
    u32 control section length, the control section. Labels: <label>#GPUCODEONLY@<offset>"""
    out = []
    for m in re.finditer(re.escape(ANVIL_CODE), d):
        o = m.start(); where = f'{label}#GPUCODEONLY@{o:x}'
        n = field(d, '<I', o + 12, where)[0]; code = span(d, o + 16, n, where)
        k = field(d, '<I', o + 16 + n, where)[0]; ctl = span(d, o + 20 + n, k, where)
        if ctl[:4] != CTL_MAGIC: red(f'{where}: no control section after the {n:#x}-byte code area')
        st = _glslc.glslc_stage(ctl, code)
        why = check(where, st, ctl, code) if st else 'no stage in the code area header'
        if why: red(f'{where}: {why}')
        out.append((where, st, ctl, code))
    return out

def anvil_nvn2_shaders(d, label, expected=None):
    """Anvil Switch 2 shader records (Assassin's Creed Shadows), in loose ShaderData.bin ('SBIN' v0x71) and in *_nvn.forge type 0x7af98a66 entries:
    'NVN2', u32 control length, u32 code length, u32 scratch size, the code area, then the NVN2 control section. Labels: <label>#ANVIL_NVN2@<offset>"""
    out, pos = [], 0
    while (o := d.find(ANVIL_NVN2, pos)) >= 0:
        if o + 16 > len(d): break
        clen, klen = struct.unpack_from('<II', d, o + 4)
        end = o + 16 + klen + clen
        if klen > 0 and clen >= NVN2_KEY_CTL and end <= len(d) and nvn2_ctl(d[o + 16 + klen:end]):
            where = f'{label}#ANVIL_NVN2@{o:x}'
            code = bytes(d[o + 16:o + 16 + klen])
            ctl = bytes(d[o + 16 + klen:end])
            st = nvn2_stage(ctl, code)
            why = check(where, st, ctl, code) if st else 'no stage in the NVN2 control or code header'
            if why: red(f'{where}: {why}')
            out.append((where, st, ctl, code))
            pos = end
        else:
            pos = o + 4
    if expected is not None and len(out) != expected:
        red(f'{label}: SBIN header counts {expected} NVN2 shaders, found {len(out)}')
    return out

UE3_LZ4_VERSION = (727, 78)

UE3_LZ4_PACKAGE = UE3_TAG + struct.pack('<HH', *UE3_LZ4_VERSION)

UE3_DNBC_CACHE = b'BMSG' + struct.pack('<II', *UE3_LZ4_VERSION)

def ue3_body(d, label):
    """An Unreal Engine 3 package with its compressed chunks decoded: the summary, then chunks, each {tag, u32 block size, u32 compressed and raw size of the chunk, then per block a u32
    compressed and raw size} and the blocks (Batman: Arkham Knight: blocks of 0x20000 bytes, Oodle Mermaid, 8C 0A; a block stored whole has its two sizes equal). Zlib blocks are inflated here,
    the others go to the game's own decoder (oodle). Mortal Kombat 11 serializes the tag, sizes and block table as u64 instead of u32 (the tag's high word is zero).
    Whole-file-compressed packages (Arkham City BmGame.xxx) start with the first chunk and decode to a complete package. A package without chunks is returned as it is.
    Package revision 727/78 (BioShock Infinite) stores its compressed blocks as raw LZ4. A whole-file wrapper hides that revision inside its first block."""
    i = ue3_chunk_start(d)
    if i < 0: return d
    use_lz4 = d.startswith(UE3_LZ4_PACKAGE)
    out = [d[:i]]
    while i < len(d):
        if d[i:i + 4] != UE3_TAG or i + 16 > len(d):
            # Borderlands: Game of the Year Edition pads cooked packages to a 32 KiB boundary after the last chunk.
            if d.count(0, i) == len(d) - i: break
            red(f'{label}: no compressed chunk at {i:#x} (the chunks do not run to the end of the package)')
        wide = d[i:i + 8] == UE3_TAG + bytes(4)
        word, fmt = (8, '<QQ') if wide else (4, '<II')
        bs, cs, us = field(d, '<QQQ' if wide else '<III', i + word, f'{label} chunk at {i:#x}')
        if not bs: red(f'{label}: chunk at {i:#x} has block size 0')
        nb = (us + bs - 1) // bs; table = i + 4 * word; o = table + 2 * word * nb
        span(d, table, 2 * word * nb, f'{label} chunk at {i:#x} block table')
        start, raw = o, 0
        for k in range(nb):
            c, u = struct.unpack_from(fmt, d, table + 2 * word * k)
            if not c or u != min(bs, us - raw): red(f'{label}: chunk at {i:#x} block {k} has inconsistent sizes')
            blk = span(d, o, c, f'{label} chunk at {i:#x} block {k}')
            # RFC 1950: DEFLATE, a window no larger than 32 KiB, and the
            # CMF/FLG check bits. Smaller windows need not start with 0x78
            # (MK11's Tweakvars.xxx uses 0x28 0x15).
            is_zlib = len(blk) >= 2 and blk[0] & 0x0f == 8 and blk[0] >> 4 <= 7 and int.from_bytes(blk[:2], 'big') % 31 == 0
            if c == u:
                decoded = blk
            elif use_lz4:
                decoded = lz4_block(blk, u, where=label)
            elif is_zlib:
                decoded = zlib.decompress(blk)
            elif i == 0 and k == 0 and u <= 0x20000:
                # Only accept the wrapped format when LZ4 reconstructs its package signature.
                try: candidate = lz4_block(blk, u)
                except ValueError: candidate = b''
                decoded = candidate if candidate.startswith(UE3_LZ4_PACKAGE) else _comp.oodle(blk, u)
            else:
                decoded = _comp.oodle(blk, u)
            if len(decoded) != u: red(f'{label}: chunk at {i:#x} block {k} decoded to {len(decoded)} bytes, expected {u}')
            if i == 0 and k == 0:
                use_lz4 = decoded.startswith(UE3_LZ4_PACKAGE)
            out.append(decoded); o += c; raw += u
        if o - start != cs or raw != us: red(f'{label}: chunk at {i:#x} totals differ from its header')
        i = o
    return b''.join(out)

UE3_COMPACT_CTL_LEN = 0x880

UE3_COMPACT_HDR_LEN = 0x30

UE3_COMPACT_RE = re.compile(rb'\x00{6}[\x41-\x65]')

def _ue3_compact_template():
    """Fixed NVN control-section template built by UE3's compact shader loader (Batman: Arkham Asylum 1.0.1 main+0xcc6194) before per-shader metadata fields are written."""
    ctl = bytearray(UE3_COMPACT_CTL_LEN)
    ctl[:4] = CTL_MAGIC
    struct.pack_into('<5I', ctl, 0x04, 1, 0x10, 0x120, 0xb, 0x878)
    struct.pack_into('<I', ctl, 0x20, UE3_COMPACT_CTL_LEN)
    struct.pack_into('<Q', ctl, 0x6f0, UE3_COMPACT_CTL_LEN)
    struct.pack_into('<I', ctl, 0x708, UE3_COMPACT_HDR_LEN)
    struct.pack_into('<I', ctl, 0x790, 0x2a0035)
    struct.pack_into('<Q', ctl, 0x7c8, UE3_COMPACT_CTL_LEN)
    struct.pack_into('<I', ctl, 0x7e8, UE3_COMPACT_CTL_LEN)
    struct.pack_into('<I', ctl, 0x7f4, 0x0c)
    return bytes(ctl)

UE3_COMPACT_CTL = _ue3_compact_template()

def ue3_compact_build(region, meta):
    """Expand a versioned UE3 record into the NVN control section and code area. Arkham Asylum 1.0.1 (main+0xcc6194) uses metadata v1.
    Arkham City 1.0.2 (main+0xd88e58) also reads v2, which moves the stage and second-module fields and adds control fields at +0x71c, +0x72c and +0x828."""
    a256 = lambda n: (n + 0xff) & ~0xff
    version, csz, ksz, x0 = struct.unpack_from('<4I', meta)
    if version not in (1, 2): return None
    m = bytes(meta[:0x50]).ljust(0x50, b'\0')
    ctl = bytearray(UE3_COMPACT_CTL)
    ctl[0x70c:0x714] = m[0x0c:0x14]
    if version == 1:
        f724, gsz, x1, f794 = struct.unpack_from('<4I', m, 0x18)
        mod_header = UE3_COMPACT_HDR_LEN
        ctl[0x7d0:0x7e8] = m[0x28:0x40]
        flags = 0x14
    else:
        f724, = struct.unpack_from('<I', m, 0x1c)
        mod_header, gsz, x1, f794 = struct.unpack_from('<4I', m, 0x28)
        if gsz and not UE3_COMPACT_HDR_LEN <= mod_header < 0x100: return None
        ctl[0x71c:0x720] = m[0x14:0x18]
        ctl[0x72c:0x734] = m[0x20:0x28]
        ctl[0x7d0:0x7e8] = m[0x38:0x50]
        ctl[0x828] = m[0x1b]
        flags = 0x18
    if csz < 0x50 or (gsz and gsz < 0x50) or csz + ksz + gsz != len(region): return None
    c1_off = a256(csz)
    if c1_off != a256(UE3_COMPACT_HDR_LEN + csz): return None
    data_end = c1_off + a256(ksz)
    if gsz:
        mod1_off = data_end + mod_header
        code_total = a256(mod1_off + gsz)
        struct.pack_into('<6I', ctl, 0x748, mod_header, csz, x0, mod1_off, gsz, x1)
    else:
        code_total = data_end
    struct.pack_into('<4I', ctl, 0x6f8, csz, ksz, c1_off, code_total)
    struct.pack_into('<2I', ctl, 0x714, m[flags], 0x10000 if m[flags + 1] else 0)
    struct.pack_into('<I', ctl, 0x724, f724)
    struct.pack_into('<I', ctl, 0x734, m[flags + 2])
    struct.pack_into('<I', ctl, 0x794, f794)
    code = bytearray(code_total)
    code[:4] = GFX_MAGIC
    code[UE3_COMPACT_HDR_LEN:UE3_COMPACT_HDR_LEN + csz] = region[:csz]
    code[c1_off:c1_off + ksz] = region[csz:csz + ksz]
    if gsz:
        code[mod1_off:mod1_off + gsz] = region[csz + ksz:]
    return bytes(ctl), bytes(code)

def ue3_compact_shaders(d, label):
    """Compact Unreal Engine 3 shader records with no stored NVN control section: {u32 region_len, u32 meta_len (< 0x880), u32 0}, region (ins0 || c1 || ins1), meta.
    Reconstructs each record through ue3_compact_build and skips lookalike non-shader data that lacks a valid graphics SPH or fails GLSLC's 256-byte code-end alignment."""
    out, end, n = [], 0, len(d)
    view = memoryview(d)
    for m in UE3_COMPACT_RE.finditer(d):
        p = m.start() - 6
        if p < end: continue
        cl, ml = struct.unpack_from('<II', d, p)
        mo = p + 12 + cl
        if not (0x50 <= cl <= 0x100000 and 0x20 <= ml < UE3_COMPACT_CTL_LEN) or mo + ml > n: continue
        built = ue3_compact_build(view[p + 12:mo], view[mo:mo + ml])
        if built is None: continue
        ctl, code = built
        st = sph_stage(code)
        if not st or check(label, st, ctl, code): continue
        mod1_off, = struct.unpack_from('<I', ctl, 0x754)
        if mod1_off:
            if st != 'vs' or sph_stage(code[mod1_off - UE3_COMPACT_HDR_LEN:mod1_off + 4]) != 'vs': continue
        out.append((f'{label}#UE3@{p:x}', st, ctl, code))
        end = mo + ml
    return out

def ue3_dnbc_shaders(d, label):
    """UE3 727/78 stores one or more NVN programs in a size-prefixed LZ4 block.

    The block starts with the DNBC literal. Each decoded v1 record holds code, control and reflection.
    The end of reflection is the next record's start or the end of the block.
    """
    out = []
    end = 0
    for match in re.finditer(b'[\x40-\xef]DNBC', d):
        at = match.start()
        if at < max(8, end): continue
        raw, stored = struct.unpack_from('<II', d, at - 8)
        if not (0 < stored <= raw <= 0x100000 and at + stored <= len(d)): continue
        try: body = lz4_block(d[at:at + stored], raw)
        except ValueError: continue
        if not body.startswith(b'DNBC\x01\0\0\0'): continue
        pos = 0
        while pos < len(body):
            where = f'{label}#UE3@{at:x}+{pos:x}'
            if body[pos:pos + 8] != b'DNBC\x01\0\0\0': red(f'{where}: expected a DNBC v1 header')
            nk, code_off, nc, ctl_off, nr, ref_off = field(body, '<6I', pos + 8, where)
            if code_off != 0 or ctl_off != nk or ref_off != ctl_off + nc:
                red(f'{where}: inconsistent DNBC shader ranges')
            start = pos + 32
            code = span(body, start + code_off, nk, where)
            ctl = span(body, start + ctl_off, nc, where)
            span(body, start + ref_off, nr, where)
            stage = _glslc.glslc_stage(ctl, code)
            why = check(where, stage, ctl, code) if stage else 'unknown NVN stage'
            if why: red(f'{where}: {why}')
            out.append((where, stage, ctl, code))
            pos = start + ref_off + nr
        end = at + stored
    return out

def ue3_shaders(d, label):
    """Shader records of an Unreal Engine 3 game's shader caches (Batman: Arkham Knight: GlobalShaderCache-Switch.bin, 'BMSG', 1,847 shaders; CombinedShaderCache-Switch.xxx, a package holding
    22,874 once its chunks are decoded, ue3_body; none of 68 other packages sampled holds any): u32 record length, u32 code area length, u32 control length (0x880), on the global cache one more u32,
    then the code area, right followed by its control section. Found by the control section's magic, its code area length (+0x704) back to the code area's magic, and the two lengths in front.
    Mortal Kombat 11 stores control-first records: {u32 control size, u32 code size, u32 0, u32 control size}, then the control (with trailing compiler text/reflection) and the code area.
    Compact UE3 caches (Batman: Arkham Asylum) store no control section at all, only {u32 region_len, u32 meta_len (< 0x880), u32 0, region, meta}, reconstructed via ue3_compact_shaders when the body holds no CTL_MAGIC.
    The engine combines vertex and pixel shaders per draw, so they are paired as single-stage programs (separable_pairs)"""
    if d.startswith((UE3_DNBC_CACHE, UE3_LZ4_PACKAGE)):
        return ue3_dnbc_shaders(d, label)
    out = []
    for m in re.finditer(re.escape(CTL_MAGIC), d):
        c = m.start()
        if c + 0x708 > len(d): continue
        # MK11 stores {u32 control size, u32 code size, u32 0, u32 control size},
        # then the control (including compiler text) and finally the code area.
        if c >= 16:
            nc, nk, zero, repeat = struct.unpack_from('<IIII', d, c - 16)
            own, ncode = struct.unpack_from('<I', d, c + 0x20)[0], struct.unpack_from('<I', d, c + 0x704)[0]
            a = c + nc
            if not zero and nc == repeat and 0x760 <= own <= nc and nk == ncode and nk > 0 and a + nk <= len(d):
                ctl, code = d[c:a], d[a:a + nk]
                st = _glslc.glslc_stage(ctl, code)
                why = check(label, st, ctl, code) if st else 'no stage in the code area header'
                if why: red(f'{label}: shader record at {c:#x} ({st}): {why}')
                out.append((f'{label}#UE3@{c:x}', st, ctl, code))
                continue
        n = struct.unpack_from('<I', d, c + 0x704)[0]; a = c - n
        if a < 12 or d[a:a + 4] not in (GFX_MAGIC, CS_MAGIC): continue
        nctl = next((lc for k in (4, 8) if a - k - 4 >= 0 for ln, lc in [struct.unpack_from('<II', d, a - k - 4)] if ln == n and 0x760 <= lc <= 0x1000), None)
        if nctl is None or c + nctl > len(d): continue
        ctl, code = d[c:c + nctl], d[a:c]
        st = 'cs' if code[:4] == CS_MAGIC else sph_stage(code)
        why = check(label, st, ctl, code) if st else 'no stage in the code area header'
        if why: red(f'{label}: shader record at {c:#x} ({st}): {why}')
        out.append((f'{label}#UE3@{c:x}', st, ctl, code))
    if CTL_MAGIC not in d:
        out.extend(ue3_compact_shaders(d, label))
    return out

def ue3_shared_buffers(d, label):
    """UE3's UniShaderBuffer export (XCOM 2, main+0xcdf770): after the UObject fields and one word come three byte arrays, each length-prefixed, holding control, code and reflection."""
    export, = field(d, '<I', 8, label)
    if export < 12 or b'\x10\0\0\0UniShaderBuffer\0' not in d[:export]: red(f'{label}: no UniShaderBuffer export')
    at, arrays = export + 0x30, []
    data = memoryview(d)
    for name in ('control', 'code', 'reflection'):
        size, = field(data, '<I', at, f'{label}: {name} array size')
        at += 4
        arrays.append(span(data, at, size, f'{label}: {name} array'))
        at += size
    if at != len(d): red(f'{label}: UniShaderBuffer arrays do not fill the export')
    return arrays[0], arrays[1]

def ue3_shared_shaders(d, label, controls, codes):
    """UNIS v1 cache records refer to the shared NVN buffers by offset (main+0xcca610). The reflection bytes and their offset are local to the record."""
    out, seen = [], set()
    for m in re.finditer(b'UNIS\x01\0\0\0', d):
        off = m.start()
        if off < 4 or off + 0x20 > len(d): continue
        size, _, _, nk, k, nc, c, nr, r = struct.unpack_from('<9I', d, off - 4)
        if size != 0x20 + r + nr or off + size > len(d) or k & 0xff or c & 7 or nk < 0x34 or nc < 0x760: continue
        ref = (k, nk, c, nc)
        if ref in seen: continue
        seen.add(ref)
        where = f'{label}#UE3@{off:x}'
        ctl, code = bytes(span(controls, c, nc, where)), bytes(span(codes, k, nk, where))
        st = _glslc.glslc_stage(ctl, code)
        why = check(where, st, ctl, code) if st else 'no shader stage in the referenced sections'
        if why: red(f'{where}: {why}')
        out.append((where, st, ctl, code))
    return out

def ue3_shared_cache(d, path, rel):
    controls, codes = ue3_shared_buffers(d, '/' + rel)
    platform = os.path.basename(path).removeprefix('UniShaderBuffer-').removesuffix('.upk')
    out = []
    for name in (f'GlobalShaderCache-{platform}.bin', f'RefShaderCache-{platform}.upk'):
        cache = os.path.join(os.path.dirname(path), name)
        if not os.path.isfile(cache): continue
        label = '/' + os.path.join(os.path.dirname(rel), name).replace(os.sep, '/')
        with open(cache, 'rb') as f: data = f.read()
        body = ue3_body(data, label) if ue3_package(data, os.path.splitext(name)[1]) else data
        out.extend(ue3_shared_shaders(body, label, controls, codes))
    if not out: red(f'/{rel}: no UNIS references in the sibling shader caches')
    return out

UE_LEGACY, UE_IO = 'UE legacy pak', 'UE IoStore'

def ue_legacy_jobs(files, parts=64, mains=()):
    """Unreal paks whose shaders are inline in the cooked packages (uepak.inline_shaders): legacy paks (version 4, DRAGON QUEST XI S: pakchunk0-Switch.pak and pakchunk1-Switch.pak, 13.8 GB,
    and the update's *_0_P.pak) and version 11 paks without shader code archives (OCTOPATH TRAVELER II: Majesty-Switch.pak, 3.3 GB). The engine mounts them all as one view, and a patch pak
    (name ending in _P.pak) wins over the others for the same path. Only the newest copy of each path is scanned. With IoStore on (Mario & Luigi: Brothership) the cooked packages are the export bundles
    of the containers beside such a pak, the pak holding only the global shader cache of the shaders: those chunks are scanned too, the newest copy of each chunk ID (uepak.mount_order).
    A v8 or v9 pak can supply a global shader cache and shared shader archives together. Only the inline files go to this scan, and either can lead to inline IoStore bundles with an empty index.
    A pak whose index is encrypted (Little Nightmares II: Helios-Switch.pak, version 8, every entry encrypted too) is opened with the AES key from mains, the ExeFS main of every version
    (uepak.Keys), and its jobs carry the key: (UE_LEGACY, names, key). An encrypted container (DRAGON BALL Sparking! ZERO: every pakchunk*-Switch.utoc, the index of the pak beside each
    encrypted too) is read with the key that opens that pak, else the first key found, and its jobs carry it: (UE_IO, chunks, key).
    → ([(pak path, rel, (UE_LEGACY, names[, key])) or (TOC path, rel, (UE_IO, chunk indices[, key])), …] in about equal raw sizes, the pak and container paths taken)"""
    key_of = uepak.Keys(mains)
    def key(p):
        try: return key_of(p)
        except (OSError, ValueError, struct.error): return None
    paks = []
    for p, r in files:
        if not p.endswith('.pak'): continue
        try: inline, archives = uepak.pak_shader_sources(p, key(p))
        except (OSError, ValueError, struct.error): continue
        if inline: paks.append((p, r, archives))
    if not paks: return [], set()
    view, keys = {}, {}
    for p, r, archives in sorted(paks, key=lambda x: (x[1].endswith('_P.pak'), x[1])):   # patch paks last, so they replace; one view per pak folder (one per version given)
        try:   # all of a pak's names or none: a patch pak read halfway would still replace the base pak's files
            keys[p] = key_of(p); pk = uepak.Pak(p, keys[p])
            # Unreal config files hold no GPU code. Some paks encrypt those entries even when the index and shaders are in the clear.
            entries = [(name, pk.entry(name)) for name in pk.files
                       if not name.lower().endswith('.ini') and not (archives and name.endswith('.ushaderbytecode'))]
            folder = os.path.dirname(p)
            for name, entry in entries:
                identity = (folder, posixpath.normpath(pk.mount + name))   # pak names use / on every host
                if entry.get('deleted'): view.pop(identity, None)
                else: view[identity] = (p, r, name, entry['raw'])   # shared archives routed through uepak.job
        except (OSError, ValueError) as e: print(f'[RED] /{r}: the pak cannot be read ({e}); its shaders are left out', flush=True)
    chunks, taken, folders = {}, {p for p, _, _ in paks}, {os.path.dirname(p) for p, _, _ in paks}
    for p, r in sorted(((p, r) for p, r in files if p.endswith('.utoc') and os.path.dirname(p) in folders), key=lambda x: uepak.mount_order(x[0])):
        try: t = uepak.Toc(p)
        except (OSError, ValueError, struct.error) as e: print(f'[RED] /{r}: the container cannot be read ({e}); its shaders are left out', flush=True); continue
        bundles = t.export_bundles()
        if not bundles: continue
        if t.encrypted:
            beside = p[:-len('.utoc')] + '.pak'
            keys[p] = (key(beside) if os.path.exists(beside) else None) or next(iter(key_of.found), None)
            if not keys[p]: print(f'[RED] /{r}: the container is encrypted and no key of the game opens the pak beside it; its shaders are left out', flush=True); continue
        taken.update([p, *t.ucas_paths()])
        chunks.update({(os.path.dirname(p), t.ids[i]): (p, r, i, t.ranges[i][1]) for i in bundles})
    jobs = []
    def job(p, r, tag, ns): return (p, r, (tag, tuple(ns), keys[p]) if keys.get(p) else (tag, tuple(ns)))
    for tag, items in ((UE_LEGACY, view.values()), (UE_IO, chunks.values())):
        cur, size, step = collections.defaultdict(list), 0, sum(v[3] for v in items) / parts
        for p, r, name, raw in sorted(items, key=lambda x: (x[1], x[2])):
            cur[(p, r)].append(name); size += raw
            if size >= step: jobs += [job(p_, r_, tag, ns) for (p_, r_), ns in cur.items()]; cur, size = collections.defaultdict(list), 0
        jobs += [job(p_, r_, tag, ns) for (p_, r_), ns in cur.items()]
    return jobs, taken

_PAKS = {}

def ue_packages(items, out, shown=8):
    """Cooked packages [(label, read() → bytes)] of one job, each scanned on its own: one that does not read costs that package, not the rest of its job (a job is about 1/64 of a pak's bytes, up to
    thousands of files), and only the first few of a job get a line, as a host that is gone fails every package after it, each with its output.
    → extra for scan_file's result: ('unreadable', the first reason, how many), or None"""
    first, lost = '', 0
    for label, read in items:
        try: ue_inline_shaders(read(), label, out)
        except (Exception, SystemExit) as e:   # red() is a SystemExit
            why = unreadable_why(e, label); first = first or why; lost += 1
            if lost <= shown: print(f'[RED] {why} (its shaders are left out)', flush=True)
    return ('unreadable', first, lost) if lost else None

def ue_legacy_shaders(path, rel, names, out, key=None):
    """Files of an Unreal pak with inline shaders (ue_legacy_jobs), each decoded block by block (Zlib and LZ4 in uepak.py; others with the game's own decoder, DRAGON QUEST XI S: LZ5) and scanned
    for the shader records the engine keeps inline; key: the AES key of a pak whose index and entries are encrypted (ue_legacy_jobs) → ue_packages's extra"""
    pk = _PAKS.get(path) or _PAKS.setdefault(path, uepak.Pak(path, key))
    label = lambda name: re.sub(r"^(\.\./)+", "", posixpath.normpath(pk.mount + name))   # / on every host so ../ strips and labels match profile shader_groups
    return ue_packages(((f'/{rel}#{label(name)}', lambda name=name: pk.read(name, decode=_comp.oodle)) for name in names), out)

def ue_io_shaders(path, rel, chunks, out, key=None):
    """Export bundles of an IoStore container (ue_legacy_jobs), decoded with the game's own decoder as far as its blocks need it, and scanned as a pak's cooked packages are; labelled by the package's
    path where the container has a directory index, so that shader_groups and the shader map read as for a pak; key: an encrypted container's AES key (ue_legacy_jobs) → ue_packages's extra"""
    t, names = _PAKS.get(path) or _PAKS.setdefault(path, (lambda k: (k, k.names()))(uepak.Toc(path, key)))
    return ue_packages(((f'/{rel}#{names.get(i) or t.ids[i].hex()}', lambda i=i: t.read(i, decode=_comp.oodle)) for i in chunks), out)

def ue_inline_shaders(d, label, out):
    """Shaders kept inline in cooked Unreal packages (UE 4.18, DRAGON QUEST XI S: each material's shader map in its .uexp, 38 to 87 shaders in the ones looked at, and the engine's global shaders in
    Engine/GlobalShaderCache-GLSL_SWITCH.bin, 945): each shader's code is a byte array (i32 length, then the bytes) holding one zlib stream, which inflates to an LSLG record as in the shader code
    archives (uepak.lslg). Found by the zlib header and the length in front of it: a stream that inflates whole from exactly that many bytes and starts with LSLG (every such stream in the files
    looked at). A record stored without compression (LSLG right after its length) is taken too.
    Unreal Engine 4.27 (OCTOPATH TRAVELER II: no shader code archives, each material's shaders in its .uexp, the global ones in Engine/GlobalShaderCache-SF_GLSL_SWITCH.bin) keeps them as the
    entries of FShaderMapResourceCode: the code (i32 length, then an LZ4 block, the engine's shader compression since 4.26), the raw size (i32) and the frequency (u8). Found by the LZ4 block's
    first literals, which are the record's LSLG: the token (and its literal length bytes) right in front, the length before them, and a block that decodes to exactly the raw size after it.
    Unreal paks can also contain standalone GLSLC outputs (ACE COMBAT 7's trueSKY plugin).
    The engine combines vertex and pixel shaders per draw (separable_pairs)"""
    import zlib
    if d.startswith(GLSLC_MAGIC) and glslc_layout(d, 0)[0] == len(d):
        out.extend(_glslc.glslc_shaders(d, label, need=False, offsets=(0,)))
    def take(s, at, *, probe=False):
        if s.startswith(b'LSLG') and s[4:6] in UE_RT_TAG:
            modules = uepak.lslg_rt_records(s)
            if modules is None:
                if probe: return False
                red(f'{label}: the shader record at {at:#x} has invalid LSLG ray module ranges')
            items = []
            for j, (ctl, code) in enumerate(modules):
                where = f'{label}#UE{at:x}#RT{j}'
                why = check(where, 'rt', ctl, code) if code else 'empty code area'
                if why:
                    if probe: return False
                    red(f'{where}: {why}')
                items.append((where, 'rt', bytes(ctl), bytes(code)))
            out.extend(items)
            return True
        rec = uepak.lslg(s)
        if rec:
            tag, ctl, code = rec; st = UE_TAG.get(tag)
            if not st:
                if probe: return False
                red(f'{label}: the shader record at {at:#x} has stage tag {tag}')
        else:
            sage = uepak.sage_record(s) if s.startswith(b'LSLG') else None
            if not sage:
                if probe: return False
                red(f'{label}: the shader record at {at:#x} is not an LSLG record of the known layout')
            _, ctl, code = sage; st = nvn2_stage(ctl, code)
            tag = s[4:6].decode('latin1')
            if not st or UE_TAG.get(tag) != st:
                if probe: return False
                red(f'{label}: the shader record at {at:#x} has stage tag {tag} (control says {st})')
        why = check(label, st, ctl, code) if code else 'empty code area'
        if why:
            if probe: return False
            red(f'{label}: shader at {at:#x} ({st}): {why}')
        out.append((f'{label}#UE{at:x}', st, bytes(ctl), bytes(code)))
        return True
    view = memoryview(d)
    for m in ZLIB_HEAD.finditer(d):
        i = m.start(); n = int.from_bytes(d[i - 4:i], 'little') if i >= 4 else 0
        if not 2 <= n <= len(d) - i: continue
        # Other package data can look like a zlib header with a length in front of it.
        # Probe in small chunks so each false match does not copy or inflate that whole span.
        end = i + n
        probe, head = zlib.decompressobj(), b''
        try:
            for pos in range(i, end, 256):
                head += probe.decompress(view[pos:min(pos + 256, end)], 4 - len(head))
                if len(head) == 4 or probe.eof: break
            if head != b'LSLG': continue
            z = zlib.decompressobj()
            s = z.decompress(view[i:end])
        except zlib.error: continue
        if z.eof and not z.unused_data: take(s, i)
    for m in re.finditer(b'LSLG', d):
        i = m.start(); n = int.from_bytes(d[i - 4:i], 'little') if i >= 4 else 0
        # A literal LSLG can be part of a compressed stream. Require a valid shader before taking it as stored data.
        if 2 <= n <= len(d) - i and take(d[i:i + n], i, probe=True): continue
        for j in range(i - 1, max(i - 6, 4) - 1, -1):   # an LZ4 block whose first literals start here: token at j, then (literal length 15 and up) its length bytes
            t, ext = d[j] >> 4, d[j + 1:i]
            if (t < 15 and ext) or (t == 15 and not (ext and ext[-1] < 0xff and all(x == 0xff for x in ext[:-1]))): continue
            n = int.from_bytes(d[j - 4:j], 'little')
            if not 8 <= n <= len(d) - j - 5: continue
            raw = int.from_bytes(d[j + n:j + n + 4], 'little')
            try: s = lz4_block(d[j:j + n], raw)
            except ValueError: continue
            if s[:4] == b'LSLG': take(s, j); break
    # The same tables of the shader map with the code in Oodle: Unreal Engine 5.4 for the Switch 2 (Yoshi and the Mysterious Book) with an NVN2 record that has no LSLG (uepak.sage_record), and
    # Unreal Engine 5.1 for the Switch (DRAGON BALL Sparking! ZERO: SP_GLSL_SWITCH, its global shader cache's 2,125 entries all LSLG records, taken as above).
    # A table is proved by its first entry, as the streams above are by their decode: a stream the decoder refuses, or a stored one that is no record, makes it no table. A stream that decodes to exactly
    # its raw size is one, so a record of another layout stays red below, as does any later entry that fails
    first = {}
    def proved(row):
        at, n, raw, _ = row
        s = d[at:at + n] if n == raw else _comp.oodle_supposed(bytes(d[at:at + n]), raw)
        if s is None or (n == raw and not (uepak.lslg(s) or uepak.sage_record(s))): return False
        first[at] = s
        return True
    for at, n, raw, f in uepak.shader_map_entries(d, proved):
        s = first.pop(at, None)
        if s is None: s = d[at:at + n] if n == raw else _comp.oodle(bytes(d[at:at + n]), raw)
        if s[:4] == b'LSLG':
            if n != raw: take(s, at)   # one stored as it is, its length in front, the scan for LSLG above took already
            continue
        rec = uepak.sage_record(s)
        if not rec: red(f'{label}: the shader record at {at:#x} (frequency {f}) is not a record of the known layout')
        _, ctl, code = rec; st = nvn2_stage(ctl, code)
        why = check(label, st, ctl, code) if st else 'no stage'
        if why: red(f'{label}: shader at {at:#x} ({st}): {why}')
        out.append((f'{label}#UE{at:x}', st, bytes(ctl), bytes(code)))
    # UE4 also stores Oodle records in {u64 raw size, u32 stored size, code} frames (Borderlands 3).
    # Its framing only nominates a candidate. Require room for an LSLG record before calling
    # the decoder: ordinary asset data in Dispatch resembles a frame that claims 217 raw bytes.
    if _comp._OODLE is not None or (os.environ.get('DM_OODLE_HOST') and os.environ.get('DM_OODLE_MODULES')):
        for m in uepak.OODLE_BLOCK.finditer(d):
            at = m.start()
            if at < 12: continue
            raw, n = struct.unpack_from('<QI', d, at - 12)
            if raw < uepak.LSLG_MIN_SIZE or not 8 <= n < raw <= 1 << 26 or n > len(d) - at: continue
            s = _comp.oodle_supposed(d[at:at + n], raw)
            if s: take(s, at, probe=True)

def arh_entries(d):
    """Monolith ARH1/ARH2 index → (path, ARD offset, stored size). The ARH1 XOR trie
    reconstructs full paths; the metadata table supplies the actual file bounds.
    Format: https://github.com/roccodev/ard-tools/blob/master/docs/arh1.md
    Xenoblade 3 2.2.1: 76,445 entries in bf3.arh, 9.05 GB in bf3.ard."""
    if d[:4] == b'arh2':
        # ARH2 (Xenoblade X DE) replaces paths with hashes. Entries are
        # (u64 hash, u32 disk size, u32 expanded size); offsets accumulate
        # aligned disk sizes, which already include any XBC1 wrapper.
        # Layout: Nenkai/XbxDeTool, ArchiveHeaderFile.cs; checked against sts.arh.
        if len(d) < 16: red('ARH2: truncated header')
        count, align = struct.unpack_from('<2I', d, 4)
        if not align or align & (align - 1): red('ARH2: invalid file alignment')
        if count > (len(d) - 16) // 16: red('ARH2: index table out of bounds')
        out, off = [], 0
        for i in range(count):
            key, size, _ = struct.unpack_from('<Q2I', d, 16 + i * 16)
            if size: out.append((f'/#{key:016x}', off, size))
            off += (size + align - 1) & -align
        return out
    if len(d) < 48 or d[:4] != b'arh1': return []
    _, count, so, sn, no, nn, fo, fn, key = struct.unpack_from('<9I', d, 4)
    if nn != count * 8 or any(o > len(d) or n > len(d) - o for o, n in ((so, sn), (no, nn), (fo, fn * 24))): red('ARH1: index table out of bounds')
    key = (key ^ 0xf3f35353).to_bytes(4, 'little')
    # The format encrypts whole u32 words; a final partial word stays plain.
    dec = lambda o, n: bytes(v ^ key[i & 3] for i, v in enumerate(d[o:o + (n & ~3)])) + d[o + (n & ~3):o + n]
    strings = dec(so, sn); nodes = list(struct.iter_unpack('<ii', dec(no, nn)))
    names = {}
    for i, (nxt, prev) in enumerate(nodes):
        if nxt >= 0 or prev < 0: continue
        off = -nxt
        if off >= len(strings) or (end := strings.find(b'\0', off)) < 0 or end + 5 > len(strings) or not strings[off:end].isascii(): red('ARH1: invalid path suffix')
        fid = struct.unpack_from('<I', strings, end + 1)[0]; prefix = []; cur = i; seen = set()
        while cur:
            if cur in seen or not 0 <= cur < len(nodes): red('ARH1: invalid path trie')
            seen.add(cur); parent = nodes[cur][1]
            if not 0 <= parent < len(nodes): red('ARH1: invalid path parent')
            ch = cur ^ nodes[parent][0]
            if not 0 <= ch < 128: red('ARH1: invalid path character')
            prefix.append(ch); cur = parent
        names[fid] = (bytes(reversed(prefix)) + strings[off:end]).decode('ascii')
    out = []
    for i in range(fn):
        off, size, raw, flags, fid = struct.unpack_from('<Q4I', d, fo + i * 24)
        # HasXbc1Header (bit 1): stored size excludes the 48-byte wrapper.
        if size: out.append((names.get(fid, f'#{fid}'), off, size + (48 if flags & 2 else 0)))
    return out

def arh_jobs(files, parts=64):
    jobs, used = [], set()
    for path, rel in files:
        if not path.endswith('.arh'): continue
        with open(path, 'rb') as f: d = f.read()
        if d[:4] not in (b'arh1', b'arh2'): continue
        ard = path[:-4] + '.ard'
        if not os.path.isfile(ard): red(f'{rel}: ARH index has no ARD data file')
        entries = arh_entries(d); length = os.path.getsize(ard)
        if any(o > length or n > length - o for _, o, n in entries): red(f'{rel}: ARD entry out of bounds')
        step = max(1, (len(entries) + parts - 1) // parts)
        jobs += [(ard, rel[:-4] + '.ard', (b'ARH', entries[i:i + step])) for i in range(0, len(entries), step)]
        used.update((path, ard))
    return jobs, used

def xbc_data(d, off):
    """An XBC1 stream: 48-byte header, stored / zlib / zstd payload. Return
    (decoded bytes, end), or None for bytes that merely resemble a header."""
    if off + 48 > len(d) or d[off:off + 4] != b'xbc1': return None
    kind, raw, size = struct.unpack_from('<3I', d, off + 4)
    if kind not in (0, 1, 3) or not size or off + 48 + size > len(d): return None
    data = d[off + 48:off + 48 + size]
    if kind == 1: data = zlib.decompress(data)
    elif kind == 3: data = zstd_mod().decompress(data)
    if len(data) != raw: red(f'XBC1 @{off:#x}: expected {raw} bytes, decoded {len(data)}')
    return data, off + 48 + size

def monolith_cmp_data(d, off):
    """Firehawk effect archives: cmp\\0zlib, stored/raw sizes, zlib payload.
    These independently compressed shader resources sit inside XBC1 entries."""
    if off + 16 > len(d) or d[off:off + 8] != b'cmp\0zlib': return None
    size, raw = struct.unpack_from('<2I', d, off + 8)
    if not size or size > len(d) - off - 16: return None
    z = zlib.decompressobj()
    try: data = z.decompress(d[off + 16:off + 16 + size]) + z.flush()
    except zlib.error as e: red(f'cmp zlib @{off:#x}: damaged payload ({e})')
    if not z.eof or z.unused_data or len(data) != raw: red(f'cmp zlib @{off:#x}: payload does not match stored/raw sizes')
    return data, off + 16 + size

def hcps_shaders(d, base, label):
    """HCPS shader programs (Monolith's wishp, also embedded in models/map
    streams). SLCT gives the control/code ranges and variant descriptors; each
    NVSD's final stage record gives their sizes. Pair stages within each variant.
    Layout cross-checked against xc3_lib/src/spch.rs and the game's own bytes."""
    def span(off, n):
        if off < base or off > len(d) or n > len(d) - off: red(f'{label} HCPS @{base:#x}: section out of bounds')
        return d[off:off + n]
    span(base, 72)
    table, count = struct.unpack_from('<2I', d, base + 8)
    slct_off, slct_size, code_off, code_size, ctl_off, ctl_size = struct.unpack_from('<6I', d, base + 24)
    span(base + table, count * 8)
    slcts, codes, ctls = (span(base + o, n) for o, n in ((slct_off, slct_size), (code_off, code_size), (ctl_off, ctl_size)))
    if not code_size and not ctl_size: return []   # source-only GLSL programs (DLC model streams), no NVN binaries to extract
    out = []
    for i in range(count):
        s = struct.unpack_from('<I', d, base + table + 8 * i)[0]
        if s + 72 > len(slcts) or slcts[s:s + 4] != b'SLCT': red(f'{label} HCPS: invalid SLCT {i}')
        num, ptr = struct.unpack_from('<2I', slcts, s + 16)
        c, cn, k, kn = struct.unpack_from('<4I', slcts, s + 40)
        ce, ke = c + cn, k + kn
        if s + ptr + num * 8 > len(slcts) or ce > len(ctls) or ke > len(codes): red(f'{label} HCPS SLCT {i}: variant range out of bounds')
        for j in range(num):
            po, pn = struct.unpack_from('<2I', slcts, s + ptr + j * 8); p = s + po
            if pn < 32 or p + pn > len(slcts): red(f'{label} HCPS: invalid NVSD')
            vo, vn = struct.unpack_from('<2I', slcts, p + 24)
            if not vn or vo + vn * 20 > pn: red(f'{label} HCPS: invalid NVSD stage records')
            _, vs, ps, vc, pc = struct.unpack_from('<5I', slcts, p + vo + (vn - 1) * 20)
            pend, kend = c + vc + pc, k + vs + ps
            if pend > ce or kend > ke: red(f'{label} HCPS: program exceeds SLCT range')
            # A vertex bundle can include a geometry stage (shd_lgt.wishp:
            # 768-byte vertex + 256-byte geometry, two 0x880 controls). NVSD's
            # vertex size covers both; each NVN control gives its own code size.
            while c < pend:
                # One asset can contain both Maxwell and NVN2 HCPS programs
                # (Xenoblade X DE). Read each control's own version and lengths.
                if c + NVN2_KEY_CTL > pend: red(f'{label} HCPS: truncated control')
                nvn2 = nvn2_ctl(ctls[c:c + NVN2_KEY_CTL])
                if not nvn2 and c + 0x708 > pend: red(f'{label} HCPS: truncated control')
                nc = struct.unpack_from('<I', ctls, c + (0x30 if nvn2 else 0x20))[0]
                nk = struct.unpack_from('<I', ctls, c + (0x44 if nvn2 else 0x704))[0]
                if nc < (NVN2_KEY_CTL if nvn2 else 0x760) or c + nc > pend or not nk or k + nk > kend: red(f'{label} HCPS: shader exceeds program range')
                ctl, code = ctls[c:c + nc], codes[k:k + nk]; c += (nc + 7) & ~7; k += nk
                st = nvn2_stage(ctl, code) if nvn2 else _glslc.glslc_stage(ctl, code)
                why = check(label, st, ctl, code) if st else 'unknown stage'
                if why: red(f'{label} HCPS SLCT {i} variant {j}: {why}')
                out.append((f'{label}#HCPS@{base:#x}#var{i}.{j}', st, ctl, code))
            if k != kend: red(f'{label} HCPS: unused program code bytes')
        if c != ce or k != ke: red(f'{label} HCPS SLCT {i}: unused control/code bytes')
    return out

def slct_shaders(d, base, label):
    """A standalone SLCT has its control/code offsets relative to itself.
    Monolith embeds this form in main, without an HCPS header. Present those
    same relative sections to the HCPS reader; no code or control bytes change.
    Its text-bearing control sections are individually aligned to eight bytes."""
    if base + 72 > len(d): return []
    c, cn, k, kn = struct.unpack_from('<4I', d, base + 40)
    size = max(c + cn, k + kn)
    if min(c, k) < 72 or size > len(d) - base: return []
    header = bytearray(80); header[:4] = b'HCPS'
    struct.pack_into('<2I', header, 8, 72, 1)
    struct.pack_into('<6I', header, 24, 80, size, 80, size, 80, size)
    return hcps_shaders(bytes(header) + d[base:base + size], 0, f'{label}#SLCT@{base:#x}')

def monolith_shaders(d, label, out):
    """Scan decoded archive entries and their XBC1 streams without relying on
    extensions: model streams and map data embed HCPS alongside other assets."""
    # An NDSR pack (the upscaler's networks): Xenoblade Chronicles 2's Switch 2 Edition keeps /monolib/shader/ndsr.pck as an XBC1 member of bf2.ard, whose decoded
    # payload comes back here; without this its 9 shaders the title screen draws with were left out (Xenoblade DE's Switch 2 Edition ships the same pack loose)
    if d[:4] == b'NDSR': out.extend(ndsr_shaders(d, label)); return
    pos = 0; compressed = []
    # Separate literal scans use Python's fast substring search. Alternation's
    # character-set search is costly across the archive's decoded texture data.
    markers = sorted((m.start(), magic == b'xbc1', len(magic)) for magic in (b'xbc1', b'cmp\0zlib') for m in re.finditer(magic, d))
    for off, xbc, size in markers:
        if off < pos: continue
        result = xbc_data(d, off) if xbc else monolith_cmp_data(d, off)
        pos = off + size if result is None else result[1]
        if result is not None:
            compressed.append((off, pos))
            monolith_shaders(result[0], f'{label}#{"XBC1" if xbc else "cmp-zlib"}@{off:#x}', out)
    ci = 0
    for m in re.finditer(b'HCPS', d):
        base = m.start()
        while ci < len(compressed) and compressed[ci][1] <= base: ci += 1
        if ci < len(compressed) and compressed[ci][0] <= base: continue   # a zstd literal is not a decoded container
        if base + 8 <= len(d) and struct.unpack_from('<I', d, base + 4)[0] in (1000, 1010): out.extend(hcps_shaders(d, base, label))
    # Effect asset packs keep complete GLSLC outputs alongside HCPS programs.
    # As above, compressed literals are visited only after decoding their stream.
    out.extend(_glslc.glslc_shaders(d, label, need=False, skip=compressed))

def arh_shaders(path, rel, entries, out):
    with open(path, 'rb') as f:
        for name, off, size in entries:
            f.seek(off); data = f.read(size)
            monolith_shaders(data, f'/{rel}{name}', out)

NV_STAGES = ['vs', 'ps', 'gs', 'hs', 'ds', 'cs']   # NVN stage order

UNITY_NVN2_HEADER = '<37i'

COMMON, TREES = None, {}   # Unity common strings and borrowed type trees (given when the pool starts)

def unity_program(code, where, stage=None, *, nvn2=False):
    """Unity's Switch program code → [(stage, control, code)]; stage = the subprogram's stage from m_ParsedForm, which only the pre-2019.3 layout needs"""
    if not nvn2 and len(code) >= 0x14 and code[0x10:0x14] == CTL_MAGIC:   # before 2019.3: 0x10 header + control section + code area, one stage
        if stage is None: red(f'{where}: pre-2019.3 subprogram whose stage is not in m_ParsedForm')
        nctl, ncode = struct.unpack_from('<2i', code, 8); a = 0x10; end = a + nctl + ncode
        ctl, cd = code[a:a + nctl], code[a + nctl:end]
        why = check(where, stage, ctl, cd) if end <= len(code) else 'block out of bounds'
        if why: red(f'{where} {stage}: {why}')
        if end != len(code): red(f'{where}: program code is {len(code):#x} bytes, but control section + code area end at {end:#x}')
        return [(stage, ctl, cd)]
    # Unity's Switch 2 records have nine slots in each array and a trailing header word. The offsets are relative to the end of that header.
    count, header = (9, UNITY_NVN2_HEADER) if nvn2 else (6, '<24i')
    h = field(code, header, 0, where)
    start = end = struct.calcsize(header)
    out = []
    for i in range(count):
        off, nctl, ncode = h[count + i], h[2 * count + i], h[3 * count + i]
        if off == -1: continue
        a = start + off
        if off < 0 or nctl < 0 or ncode < 0 or a + nctl + ncode > len(code):
            red(f'{where}: stage {i} block out of bounds')
        ctl, cd = code[a:a + nctl], code[a + nctl:a + nctl + ncode]
        if nvn2:
            st = nvn2_stage(ctl, cd) if nvn2_ctl(ctl) else None
            if st is None: red(f'{where}: stage {i} has no valid NVN2 stage header')
        else:
            st = NV_STAGES[i]
        why = check(where, st, ctl, cd)
        if why: red(f'{where} {st}: {why}')
        out.append((st, ctl, cd)); end = max(end, a + nctl + ncode)
    if end != len(code): red(f'{where}: program code is {len(code):#x} bytes, but the stage blocks end at {end:#x}')
    return out

def unity_stages(o):
    """Shader object → {subprogram index: stage}, from the passes of m_ParsedForm (progVertex / progFragment / ... m_SubPrograms[].m_BlobIndex)"""
    m = {}
    for sub in (o.get('m_ParsedForm') or {}).get('m_SubShaders', []):
        for p in sub.get('m_Passes', []):
            for program_field, st in (('progVertex', 'vs'), ('progFragment', 'ps'), ('progGeometry', 'gs'), ('progHull', 'hs'), ('progDomain', 'ds')):
                for sp in (p.get(program_field) or {}).get('m_SubPrograms', []): m.setdefault(sp.get('m_BlobIndex'), st)
    return m

def unity_code_blobs(o):
    """Shader object → the subprogram indices that hold program code, or None when every entry does (before Unity 2022). Unity 2022 also keeps the parameters of each program in the blob
    as entries of their own (m_ParameterBlobIndices of each program), and the player's programs are m_PlayerSubPrograms[tier][].m_BlobIndex (Ace Attorney Investigations Collection, Unity 2022.3).
    Both fields came together: UnityPy's type trees for 2020.3.18 (Engage) and 2021.3 have neither, so older games read every entry as before"""
    progs = [p.get(f) or {} for sub in (o.get('m_ParsedForm') or {}).get('m_SubShaders', []) for p in sub.get('m_Passes', [])
             for f in ('progVertex', 'progFragment', 'progGeometry', 'progHull', 'progDomain')]
    if not any('m_ParameterBlobIndices' in p for p in progs): return None
    return {sp['m_BlobIndex'] for p in progs for tier in p.get('m_PlayerSubPrograms', []) for sp in tier}

def unity_compute(x, base, trees):
    """ComputeShader objects (class 72) of a serialized file → [(where, 'cs', control, code)]: each kernel variant's code is a program code with one stage, compute (Monster Train 2,
    Unity 2022.3: the post-processing stack's 12 compute shaders, its colour grading LUT baker among them, in Data/sharedassets2.assets). Raises NoTree in the first pass, so the file is scanned
    again with the borrowed trees and unityfs.py's layouts; in the second pass a class still without a tree is reported and its kernels left out, as before compute shaders were read.
    Unity 2022.3 lists a kernel's variants in uniqueVariants; Unity 2020.3 keys them by keyword set in variantMap (AI: THE SOMNIUM FILES - nirvanA Initiative's bundles, whose type trees say so).
    Unity 2019.4 has no variant wrapper: each named kernel holds its code directly (Pokemon Brilliant Diamond's GPU skinning).
    A kernel may have no code at all, so nothing to translate: 11 of the 142 in DAVE THE DIVER's Data/resources.assets (Unity 6000.0.52f1; ParticleGrid's BuildContactList, ClothRendering's UpdateClothMesh)
    have an empty code, no buffers and no constants. Reading one as a program would lose every shader of the file."""
    import unityfs
    out = []
    try:
        for cid, pid, o in unityfs.serialized_objects(x, COMMON, {unityfs.CLASS_COMPUTE_SHADER}, trees):
            assert isinstance(o, dict)
            for v in o['variants']:
                # Unity's GraphicsDeviceType: Switch = 22, Switch2 = 29. An asset can also carry another renderer's code.
                if v['targetRenderer'] not in (22, 29): continue
                for k in v['kernels']:
                    name = k['name']
                    if isinstance(name, dict): name = name['name']   # Unity 5.5 FastPropertyName
                    variants = k['uniqueVariants'] if 'uniqueVariants' in k else [p['second'] for p in k['variantMap']] if 'variantMap' in k else [k]
                    for i, u in enumerate(variants):
                        if not u['code']: continue
                        where = f'{base}#{o["m_Name"]}#{name}.{i}'
                        code = u['code']
                        start = struct.calcsize(UNITY_NVN2_HEADER)
                        nvn2 = v['targetRenderer'] == 29 and nvn2_ctl(code[start:start + NVN2_KEY_CTL])
                        out.extend((where, st, ctl, cd) for st, ctl, cd in unity_program(code, where, 'cs', nvn2=nvn2))
    except unityfs.NoTree as e:
        if not TREES: raise
        print(f'[RED] {base}: ComputeShader objects that no bundle lends a type tree to and unityfs.py has no layout for, their kernels are left out ({e})', flush=True)
        return []
    # The NSP script may derive shader-only tables when a new reader adds compute kernels to a registered build.
    # Emit the actual reader's key/source evidence; guessing from asset names could admit unrelated table changes.
    for where, _, ctl, code in out:
        print('unity compute source: ' + json.dumps([skey(ctl, code), where]), flush=True)
    return out

def unity_pass_pairs(o, programs):
    """Legacy one-stage programs → vertex / pixel-input-cover pairs within each parsed pass and platform.
    Unity selects the stages separately; their blob indices differ even with the same keywords (Obra Dinn's OneBit/Rope: vertex 0, pixel 8).
    Cover every pixel input of the pass, including variants with stage-specific keywords and stripped-variant fallbacks, without assuming equal keyword lists
    or forming the full Cartesian product. These supplemental pairs feed output padding through pso_pairs.tsv, leaving existing evidence-pair tables unchanged."""
    pairs = set()
    for sub in (o.get('m_ParsedForm') or {}).get('m_SubShaders', []):
        for p in sub.get('m_Passes', []):
            for plat in {plat for plat, _ in programs}:
                stages = {}
                for program_field, stage in (('progVertex', 'vs'), ('progFragment', 'ps')):
                    stages[stage] = {}
                    for sp in (p.get(program_field) or {}).get('m_SubPrograms', []):
                        program = programs.get((plat, sp.get('m_BlobIndex')))
                        if program and program[0] == stage:
                            _, ctl, code = program
                            stages[stage][skey(ctl, code)] = (ctl, code)
                cover = pixel_input_cover(stages['ps'])
                pairs.update((v, f) for v in stages['vs'] for f in cover)
    return pairs

def unity_asset(d):
    import unityfs
    bundle = unityfs.bundle_payload(d)
    if bundle is not None: return bundle
    if d[8:11] == b'\0\0\0' and unityfs.is_serialized(d): return d
    return None

def unity_shaders(d, label, out, trees):
    """Shaders and compute shaders in a UnityFS bundle or serialized file → out and legacy pass pairs; raises NoTree when no type tree is available"""
    import unityfs
    if COMMON is None: red(f'{label}: a Unity asset, but main has no Unity common string table')
    pairs = set()
    sers = unityfs.bundle_files(d) if d[:8] == unityfs.UNITYFS else [('', d)]
    for node, x in sers:
        if not unityfs.is_serialized(x): continue
        for cid, pid, o in unityfs.serialized_objects(x, COMMON, {unityfs.CLASS_SHADER}, trees):
            assert isinstance(o, dict)
            name = o['m_ParsedForm']['m_Name'] if 'm_ParsedForm' in o else o.get('m_Name', '?')
            stages = unity_stages(o)
            legacy = {}
            for plat, k, sp in unityfs.shader_programs(o, unity_code_blobs(o)):
                where = f'{label}{":" + node if node else ""}#{name}#var{plat}.{k}'
                code = unityfs.subprogram(sp)[4]
                programs = unity_program(code, where, stages.get(k), nvn2=plat == 27)
                out.extend((where, st, ctl, cd) for st, ctl, cd in programs)
                if len(code) >= 0x14 and code[0x10:0x14] == CTL_MAGIC: legacy[plat, k] = programs[0]
            pairs |= unity_pass_pairs(o, legacy)
        out.extend(unity_compute(x, f'{label}{":" + node if node else ""}', trees))
        out.extend(unity_text_glslc(x, f'{label}{":" + node if node else ""}'))
    return pairs

def unity_text_glslc(x, base):
    """Whole GLSLC outputs that a game keeps in a TextAsset of a serialized file → [(where, stage, control, code)]. FINAL FANTASY CRYSTAL CHRONICLES Remastered Edition (Unity 2018.4.2f1)
    draws its maps and effects with programs of its own, outside Unity's Shader objects: the TextAsset shader.switch.vfxsb in Data/resources.assets (11 MB, header word 0x20160817) holds
    1,160 GLSLC outputs of a vertex and a pixel stage each (1,207 distinct keys), which the game hands to NVN itself; without them its ground tiles and effects were not drawn.
    The bytes are only decoded when the file holds the GLSLC magic, and glslc_shaders keeps only outputs that pass its checks, so files without such TextAssets give what they gave before"""
    import unityfs
    if b'\x91\x68\x86\x19' not in x: return []
    out = []
    for pid, name, b in unityfs.text_assets(x, COMMON):
        if b'\x91\x68\x86\x19' in b: out += _glslc.glslc_shaders(b, f'{base}#{name}', need=False)
    return out

UE_TAG ={'SV': 'vs', 'SH': 'hs', 'SD': 'ds', 'SG': 'gs', 'SP': 'ps', 'SC': 'cs'}

UE_RT_TAG = {b'S3': 6, b'S2': 7, b'S1': 8}   # ray generation, miss, and hit group

UE_SAGE_FREQ_UE5 = {0: 'vs', 1: 'ms', 2: 'ts', 3: 'ps', 4: 'gs', 5: 'cs'}

UE_SAGE_FREQ_UE4_MESH = {0: 'vs', 1: 'ms', 2: 'ts', 3: 'hs', 4: 'ds', 5: 'ps', 6: 'gs', 7: 'cs'}   # UE4 with Mesh/Amplification before Hull/Domain (FINAL FANTASY VII REBIRTH, UE 4.26.1)

def ue_shaders(d, label):
    """An Unreal Engine shader code archive with every shader decoded (Octopath Traveler 0: the two .ushaderbytecode files of its pak, whose shaders are Oodle-compressed; the NSP script decodes them
    on the Mac with the game's own Oodle, uepak.py): each shader is an LSLG record holding one stage's code area and control section (uepak.lslg); the stage is the record's tag (SV vertex,
    SP pixel, SC compute), checked against the archive entry's frequency. The engine combines vertex and pixel shaders per draw, so they are paired as single-stage programs (separable_pairs).
    Unreal Engine 5.6 for the Switch 2 (Orbitals: SF_GLSL_SWITCH2 / SP_GLSL_SWITCH2) keeps NVN2 records with no LSLG in the archives, as 5.4's cooked packages do (uepak.sage_record): the stage is
    then the record's own (nvn2_stage), checked against a single consistent EShaderFrequency table for the archive — either UE5's (1/2 mesh/amplification, 3 pixel, 4 geometry, 5 compute) or UE4 with
    mesh/amplification before hull/domain (FINAL FANTASY VII REBIRTH, UE 4.26.1: 1/2 mesh/amplification, 3/4 hull/domain, 5 pixel, 6 geometry, 7 compute).
    LSLG ray shaders for NVN2 can pack multiple modules into one archive entry. Each module is keyed and validated independently.
    Untagged Switch records (uepak.raw_record) take their stage directly from the archive's frequency using the Unreal 4 numbering."""
    a, out = uepak.archive(d), []
    sage_freq = UE_SAGE_FREQ_UE4_MESH if any(
        fr in (6, 7) and not (d[a['code'] + off:a['code'] + off + 4] == b'LSLG' and d[a['code'] + off + 4:a['code'] + off + 6] in UE_RT_TAG)
        for off, _, _, fr in a['shaders']
    ) else UE_SAGE_FREQ_UE5
    for i, (off, size, raw, fr) in enumerate(a['shaders']):
        if size != raw: red(f'{label}: shader {i} is still compressed (an archive the NSP script has not decoded)')
        s = d[a['code'] + off:a['code'] + off + size]
        rt_frequency = UE_RT_TAG.get(s[4:6]) if s.startswith(b'LSLG') else None
        if rt_frequency is not None:
            if rt_frequency != fr: red(f'{label}: shader {i} has ray tag {s[4:6]!r} but frequency {fr}')
            modules = uepak.lslg_rt_records(s)
            if modules is None: red(f'{label}: shader {i} has invalid LSLG ray module ranges')
            for j, (ctl, code) in enumerate(modules):
                where = f'{label}#UE{i}#RT{j}'
                if why := check(where, 'rt', ctl, code): red(f'{where}: {why}')
                out.append((where, 'rt', ctl, code))
            continue
        rec = uepak.lslg(s)
        if rec:
            tag, ctl, code = rec; st = UE_TAG.get(tag)
            if not st or uepak.FREQ.get(fr) != st: red(f'{label}: shader {i} has tag {tag} but frequency {fr}')
        else:
            sage = uepak.sage_record(s)
            if sage:
                _, ctl, code = sage; st = nvn2_stage(ctl, code)
                if sage_freq.get(fr) != st: red(f'{label}: shader {i} is a {st} shader but has frequency {fr}')
            else:
                sections = uepak.raw_record(s)
                if sections is None: red(f'{label}: shader {i} has no recognized Unreal shader record layout')
                ctl, code = sections; st = uepak.FREQ.get(fr)
                if not st: red(f'{label}: shader {i} has frequency {fr}')
        why = check(label, st, ctl, code)
        if why: red(f'{label}: shader {i} ({st}): {why}')
        out.append((f'{label}#UE{i}', st, bytes(ctl), bytes(code)))
    return out

class DeferredUnity:
    """Unity scan inputs to retry after collecting type trees from other files."""

    def __init__(self, args, trees):
        self.args = args
        self.trees = trees

RDHS, FZLC = b'RDHS', b'FZLC'

RDHS_SWITCH2 = RDHS + struct.pack('<I', 5)

RDHS_MATERIAL = RDHS + struct.pack('<I', 10)

RDHS_STATIC = RDHS + struct.pack('<I', 8)

def rdhs_nvn2_payload(d, payload, end, where):
    code_at = payload + 0x30
    if code_at > end: red(f'{where}: truncated shader descriptor')
    nk, nc = struct.unpack_from('<II', d, payload + 8)
    entries, = struct.unpack_from('<I', d, payload + 0x2c)
    if nc < NVN2_KEY_CTL or nk < 4 or end - code_at != nk + nc + 3 * entries:
        red(f'{where}: inconsistent payload, code, control or metadata lengths')
    c = code_at + nk
    code, ctl = d[code_at:c], d[c:c + nc]
    if not nvn2_ctl(ctl) or struct.unpack_from('<I', ctl, 0x30)[0] != nc:
        red(f'{where}: invalid NVN2 control section')
    st = nvn2_stage(ctl, code)
    if not st: red(f'{where}: unrecognized NVN2 shader stage')
    if st in ('vs', 'hs', 'ds', 'gs', 'ps') and nk < 0x80: red(f'{where}: truncated NVN2 graphics header')
    if why := check(where, st, ctl, code): red(f'{where}: {why}')
    return c, st, ctl, code

def rdhs_switch2_shaders(d, label):
    """Version 5 keeps the same NVN2 descriptor in two different record streams. The material cache repeats its index offset in its footer and zlib-compresses each payload.
    The static cache stores payloads as they are and gives the record count in its 28-byte footer."""
    index, = field(d, '<Q', len(d) - 16, label)
    material = len(d) >= 32 and index == struct.unpack_from('<Q', d, len(d) - 32)[0]
    if material:
        if not 0 < index <= len(d) - 32: red(f'{label}: invalid material index offset {index:#x}')
        end = index
    else:
        end = len(d) - 28
        count, = field(d, '<I', end, label)
        if count > end // 20: red(f'{label}: invalid static shader count {count}')
    out, at = [], 0
    while at < end:
        where = f'{label} RDHS record at {at:#x}'
        if material:
            pos = at + 17
            if pos > end: red(f'{where}: truncated material record header')
            flag, raw, size = struct.unpack_from('<BII', d, at + 8)
            if flag != 1 or not 0 < size <= end - pos: red(f'{where}: invalid compressed record flag {flag} or length {size}')
            decoder = zlib.decompressobj()
            try: body = decoder.decompress(d[pos:pos + size], raw + 1)
            except zlib.error as e: red(f'{where}: invalid zlib stream ({e})')
            if not decoder.eof or decoder.unused_data or len(body) != raw:
                red(f'{where}: zlib stream does not match the declared lengths')
            _, st, ctl, code = rdhs_nvn2_payload(body, 0, raw, where)
        else:
            pos = at + 20
            if pos > end: red(f'{where}: truncated static record header')
            size, = struct.unpack_from('<I', d, at + 16)
            if size > end - pos: red(f'{where}: payload runs past the static footer')
            _, st, ctl, code = rdhs_nvn2_payload(d, pos, pos + size, where)
        out.append((f'{label}#RDHS5@{at:#x}', st, ctl, code))
        at = pos + size
    if not material and len(out) != count: red(f'{label}: read {len(out)} static shaders, expected {count}')
    return out

def rdhs_nvn2_shaders(d, label, static):
    """REDengine 4's Switch 2 shader caches. Each record has a key (8 bytes for static, 16 for material), a u32 payload length, then a 0x30-byte descriptor,
    the NVN2 code and control bytes, and three-byte metadata entries. The descriptor has the two GPU lengths at +8 and the entry count at +0x2c.
    The version 10 material footer points at the index after the shaders. Version 8 static caches put metadata before the shaders and give their count in the footer."""
    if static:
        end = len(d) - 32
        count, = field(d, '<I', end + 4, label)
        if not 0 < count <= end // (0x3c + NVN2_KEY_CTL + 4): red(f'{label}: invalid static shader count {count}')
        # The static footer gives no shader start. Find the first control section with a matching record header, then walk every record to the footer.
        at = 0
        magic = CTL_MAGIC + b'\xc9\0\0\0'
        while (c := d.find(magic, at, end - NVN2_KEY_CTL + len(magic))) >= 0:
            at = c + len(magic)
            nc, nk = struct.unpack('<I16xI', d[c + 0x30:c + 0x48])
            start = c - nk - 0x3c
            if start < 0 or nc < NVN2_KEY_CTL or nk < 4: continue
            size, _, code_len, ctl_size = struct.unpack('<IQII', d[start + 8:start + 28])
            if (nk, nc) == (code_len, ctl_size) and c + nc <= start + 12 + size <= end:
                at = start
                break
        else:
            red(f'{label}: cannot find the first static shader record')
        key_size = 8
    else:
        footer = len(d) - 48
        end, = field(d, '<Q', footer + 8, label)
        if not 0 < end <= footer: red(f'{label}: invalid material index offset {end:#x}')
        at, key_size = 0, 16
    out = []
    while at < end:
        where = f'{label} RDHS record at {at:#x}'
        payload = at + key_size + 4
        if payload + 0x30 > end: red(f'{where}: truncated shader descriptor')
        size, = struct.unpack('<I', d[payload - 4:payload])
        nxt = payload + size
        if nxt > end or size < 0x30:
            red(f'{where}: inconsistent payload, code, control or metadata lengths')
        c, st, ctl, code = rdhs_nvn2_payload(d, payload, nxt, where)
        out.append((f'{label}#RDHS4@{c:#x}', st, ctl, code))
        at = nxt
    if static and len(out) != count: red(f'{label}: read {len(out)} static shaders, expected {count}')
    return out

def rdhs_shaders(path, label):
    """REDengine 3's shader caches (The Witcher 3: Wild Hunt — Complete Edition, shadernx.cache in content/content0, content/patch0 and each DLC's content/: 28,491 material shaders).
    From +0, records {u64 hash, u8 1, u32 raw length, u32 stored length, then one zstd frame of the stored length}; each frame is one whole GLSLC output. The records end where the index
    (material and technique names with their record hashes) begins: the 16-byte footer is {u64 index offset, 'RDHS', u32 version 3}. The records must end exactly at the index"""
    zstd = zstd_mod(); out = []
    with open(path, 'rb') as f:
        size = f.seek(0, 2); f.seek(size - 16); idx, magic, ver = struct.unpack('<Q4sI', f.read(16))
        if magic != RDHS or ver != 3 or not 0 <= idx <= size - 16: red(f'{label}: footer {magic!r} version {ver}, index {idx:#x}: not a version 3 RDHS shader cache')
        f.seek(0); d = f.read(idx)
    pos = n = 0
    while pos < idx:
        where = f'{label}: record {n} at {pos:#x}'
        if pos + 17 > idx: red(f'{where}: header runs past the index at {idx:#x}')
        flag, raw, stored = struct.unpack_from('<BII', d, pos + 8)
        start, end = pos + 17, pos + 17 + stored
        if flag != 1 or stored < 4 or end > idx or d[start:start + 4] != ZSTD_MAGIC:
            red(f'{where}: flag {flag}, stored {stored}, not a zstd frame inside the records')
        try: blob = zstd.decompress(d[start:end])
        except zstd.ZstdError as e: red(f'{where}: invalid zstd frame ({e})')
        if len(blob) != raw: red(f'{where} decompresses to {len(blob)} bytes, its header says {raw}')
        got = _glslc.glslc_shaders(blob, f'{label}@{pos:#x}', need=False)
        if not got: red(f'{where} holds no whole GLSLC output')
        out += got; pos = end; n += 1
    return out

def fzlc_shaders(path, label):
    """REDengine 3's static shader cache (staticshadernx.cache in content/content0: the 619 engine shaders, lighting, post-processing and all 46 compute shaders; the DLC copies are empty 804-byte
    stubs). Header {'FZLC', u32 chunk count, u32 first chunk's offset}, then per chunk {u32 stored length, u32 raw length, u32 next chunk's offset}; each chunk is one zstd frame of at most 1 MiB.
    The GLSLC outputs run across chunk boundaries, so the chunks are joined before the outputs are read"""
    zstd = zstd_mod()
    with open(path, 'rb') as f: d = f.read()
    count, at = field(d, '<II', 4, label)
    if 12 + 12 * count > at or at > len(d): red(f'{label}: {count} chunks with data at {at:#x} in {len(d)} bytes')
    parts = []
    for i in range(count):
        stored, raw, nxt = struct.unpack_from('<3I', d, 12 + 12 * i)
        where = f'{label}: chunk {i} at {at:#x}'
        if not stored:
            if raw: red(f'{where}: {raw} decoded bytes but no stored data')
            continue
        # a chunk whose stored length equals its raw length is kept uncompressed (the DLC stubs: one 28-byte chunk, next offset 0)
        end = at + stored
        if end > len(d) or i + 1 < count and nxt != end: red(f'{where}: stored {stored}, next {nxt:#x}: inconsistent')
        p = d[at:end]
        if stored != raw:
            if not p.startswith(ZSTD_MAGIC): red(f'{where}: compressed data has no zstd frame header')
            try: p = zstd.decompress(p)
            except zstd.ZstdError as e: red(f'{where}: invalid zstd frame ({e})')
        if len(p) != raw: red(f'{where} decompresses to {len(p)} bytes, its entry says {raw}')
        parts.append(p); at = end
    return _glslc.glslc_shaders(b''.join(parts), label, need=False)

SLCT_MAGIC = b'SLCT\x03\x10\0\0'

def unity_common_strings(img):
    import unityfs
    try: return unityfs.common_strings(img)
    except ValueError: return None   # not a Unity game
