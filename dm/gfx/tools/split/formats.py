"""Layer 2 non-recursive archive, cache, and asset shader readers plus FlatBuffers helpers."""
import base64
import collections
import re
import struct
import zlib

from decomp import LZ4_MAX_RATIO, ZSTD_MAGIC, lz4_block, zstd_block
import diesel_bundle
from romfs import open, os
from shader_binary import (CS_MAGIC, CTL_MAGIC, GFX_MAGIC, NVN2_KEY_CTL, check, ctl_len, field,
                           nvn2_ctl, nvn2_stage, red, span, sph_stage, zstd_mod)
from split import compression as _comp, glslc as _glslc, records as _rec
from split.compression import _zlib_header, cry_lzss, inflate_exact, nested_zstd
from split.glslc import CGSB, GLSLC_MAGIC, adjacent_shader, cgsb_shader, glslc_layout
from split.nvn import bnsh_shaders, contiguous_shaders, phyre_cluster_shaders, var_pairs
from split.records import SpoolRef, _spool_digest, same_shader, skey
import visual_concepts


def bl_shader_archive(data, image, label):
    """BL's Shader.dat wraps one ARC in a ZIP. Undo the three-bit circular shift and the two repeating XOR tables used by the game before it inflates the member.
    The ZIP magic identifies word 8 of the first table in main. The second table follows the first, and the recovered ZIP header and member CRC verify the candidate."""
    import io, zipfile

    if len(data) < 30:
        return []
    shifted = bytes(((a << 3) & 0xff) | (b >> 5) for a, b in zip(data, data[1:] + data[:1]))
    marker = (struct.unpack_from('<I', shifted)[0] ^ int.from_bytes(ZIP, 'little')).to_bytes(4, 'little')
    for match in re.finditer(re.escape(marker), image):
        start = match.start() - 8 * 4
        if start < 0 or start % 4 or start + 32 * 4 > len(image):
            continue
        masks = struct.unpack_from('<32I', image, start)
        _, version_flags, method_time, date_crc = (word ^ masks[i + 8] for i, word in enumerate(struct.unpack_from('<4I', shifted)))
        if not 10 <= (version_flags & 0xffff) <= 63 or method_time & 0xffff not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            continue
        second_start = (date_crc >> 24) & 0x7f
        decoded = bytearray(shifted)
        for i, (word,) in enumerate(struct.iter_unpack('<I', shifted[:len(shifted) & ~3])):
            mask = masks[(8 + i) % 15]
            if i >= 4:
                mask ^= masks[15 + (second_start + i - 4) % 17]
            struct.pack_into('<I', decoded, i * 4, word ^ mask)
        try:
            with zipfile.ZipFile(io.BytesIO(decoded)) as archive:
                entries = archive.infolist()
                if len(entries) != 1 or entries[0].header_offset != 0:
                    red(f'{label}: expected one ZIP member')
                member = entries[0]
                raw = archive.read(member)
        except (ValueError, RuntimeError, zipfile.BadZipFile, zlib.error) as e:
            red(f'{label}: cannot decode BL shader archive: {e}')
        if not raw.startswith(b'ARC\0\0\1'):
            red(f'{label}#{member.filename}: expected BL ARC version 0x100')
        return _glslc.glslc_shaders(raw, f'{label}#{member.filename}')
    return []

IDRK, PDRK = b'IDRK0000', b'PDRK0000'

def _idrk_header_valid(d, o):
    if o < 0 or o + 0x30 > len(d) or d[o:o + 8] != IDRK: return False
    esz, csz = struct.unpack_from('<QQ', d, o + 8)
    return 0x30 <= esz <= len(d) - o and csz <= esz

def _idrk_next_boundary(d, o):
    """Next validated IDRK entry header at or after offset o, or None."""
    n = len(d)
    while o < n:
        o = d.find(IDRK, o)
        if o < 0 or o + 0x30 > n: return None
        if _idrk_header_valid(d, o):
            esz = struct.unpack_from('<Q', d, o + 8)[0]
            nxt = o + esz
            if nxt == n or _idrk_header_valid(d, nxt): return o
            a16 = (nxt + 15) & ~15
            if a16 != nxt and _idrk_header_valid(d, a16): return o
            a64k = (nxt + 0xffff) & ~0xffff
            if a64k != nxt and _idrk_header_valid(d, a64k): return o
        o += 8
    return None

def idrk_entries(d, start=0, end=None):
    """Koei Tecmo RDB data files (Hyrule Warriors: Age of Calamity: asset/*.rdb.bin*, asset/data/*.file) are a run of IDRK entries: 'IDRK0000', u64 entry length, u64 stored length, u64 length,
    u32 0, u32 file KTID, u32 type KTID, u32 flags, a few parameter words, and the stored data at the end of the entry. Entries follow each other directly, some after padding (to 64 KB).
    ROMANCE OF THE THREE KINGDOMS 8 REMAKE's RDB (0002/root.rdb and system.rdb, indexed by .rdx) keeps the entries in .fdata files named by KTID, each starting with 'PDRK0000' and u64 0x10
    (its length), and in data/*.file as before; its entries have u32 1 or 0 where Age of Calamity's have 0, and pad to 16 bytes.
    → (start of the stored data, its end, flags) for each entry starting in [start, end)"""
    limit = len(d) if end is None else min(end, len(d))
    o = start
    while o + 0x30 <= limit:
        if d[o:o + 8] != IDRK:
            o = d.find(IDRK, o, limit)
            if o < 0 or o + 0x30 > limit: return
        esz, csz = struct.unpack_from('<QQ', d, o + 8)
        if esz < 0x30 or csz > esz or o + esz > len(d):
            o += 8
            continue
        yield o + esz - csz, o + esz, struct.unpack_from('<I', d, o + 0x2c)[0]
        o += esz

def idrk_jobs(files, heads, parts=16, min_size=256 << 20):
    """Split large IDRK / PDRK archives (Wo Long's 6.13 GB 0x38f972af.fdata: 64,284 entries, 18.30 GB inflated) at validated IDRK entry boundaries so workers scan and deduplicate slices in parallel."""
    from romfs import mmap
    jobs, paths = [], set()
    for p, r in files:
        if heads[p] not in (IDRK, PDRK): continue
        n = os.path.getsize(p)
        if n < min_size: continue
        step = max(n // parts, 128 << 20)
        cuts = [0]
        with open(p, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
            pos = step
            while pos < n:
                c = _idrk_next_boundary(d, pos)
                if c is None: break
                if c > cuts[-1]: cuts.append(c)
                pos = max(pos + step, c + step)
        if len(cuts) <= 1: continue
        cuts.append(n)
        for a, b in zip(cuts, cuts[1:]):
            jobs.append((p, r, (IDRK, a, b)))
        paths.add(p)
    return jobs, paths

def idrk_data(d, a, b, flags, head=None):
    """An entry's data. Flag 0x100000 alone = zlib in chunks (Age of Calamity): u32 stored length + a zlib stream each, a zero length ends; the chunks inflate to at most 16 KB.
    Flag 0x400000 = chunks of another form (ROMANCE OF THE THREE KINGDOMS 8 REMAKE): u16 stored length, 8 bytes that the reader does not need, the stream; a zero length ends, and each chunk
    inflates to at most 16 KB (0x4000, which LZ4 is given as the most). The streams are LZ4 blocks when 0x100000 is set too, zlib otherwise: of that game's 51,655 entries, 49,620 have flags
    0x500000, 2,026 have 0x400000 and 9 are stored (0); all of them inflate to the length in their header. Anything else is stored. head: only the first bytes"""
    import zlib
    new, lz4b = flags & 0x400000, flags & 0x500000 == 0x500000
    if not flags & 0x500000: return d[a:min(b, a + head) if head else b]
    out = []
    while a + 4 <= b:
        if new: cs = struct.unpack_from('<H', d, a)[0]; a += 10
        else: cs = struct.unpack_from('<I', d, a)[0]; a += 4
        if not cs: break
        if lz4b:
            r = lz4_block(d[a:a + cs], min(0x4000, LZ4_MAX_RATIO * cs), check_size=False)
            if head: return r[:head]
        elif head: return zlib.decompressobj().decompress(d[a:a + min(cs, 1024)], head)
        else: r = zlib.decompress(d[a:a + cs])
        out.append(r); a += cs
    return b''.join(out)

def idrk_shaders(path, label, start=0, end=None):
    """Koei Tecmo's KTGL keeps its shaders in G2S containers ('_S2G3000', type KTID 0x7bcd279f in Age of Calamity: 23,108 entries in three RDB files, 2.3 GB inflated; Wo Long's 0x38f972af.fdata: 64,165 entries, 18.30 GB inflated),
    each a material's variations as GLSLC compiler outputs (glslc_shaders). One '_DOK0000' container (type KTID 0x20a6a0bb, the engine's system resources) holds bare GLSLC outputs without a G2S wrapper.
    Deduplicates per entry so large shader archives do not hold gigabytes of duplicate shader bytes in memory before uniq_keys runs."""
    from romfs import mmap
    uniq, pairs = {}, set()
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
        for a, b, flags in idrk_entries(d, start, end):
            if idrk_data(d, a, b, flags, 4) not in (b'_S2G', b'_DOK'): continue
            entry = _glslc.glslc_shaders(idrk_data(d, a, b, flags), f'{label}#IDRK@{a:#x}', need=False)
            for shader in entry:
                where, st, ctl, code = shader
                key = skey(ctl, code)
                first = uniq.get(key)
                if first is None:
                    uniq[key] = _rec._spool_put(where, st, ctl, code)
                elif not (isinstance(first[2], SpoolRef) and first[2].digest == _spool_digest(ctl, code)) and not same_shader(first[2:4], (ctl, code)):
                    red(f'key {key} is the same but the control section or code area differs ({where})')
            pairs.update(var_pairs(entry))
    return uniq, pairs

G2S, SPKG = b'_S2G3000', b'SPKG'

def kt_gz(d):
    """Koei Tecmo's older chunked zlib (Fire Emblem: Three Houses: the compressed entries of DATA1.bin and the patch*/…/*.gz files): u32 chunk size (0x10000; Pokemon Pokopia's LD_C0_R.BIN also 0x20000 and 0x80000), u32 chunk count, u32 inflated length,
    u32 stored length of each chunk, then the chunks at 0x80 alignment, each a u32 length + one zlib stream, or the plain bytes when the stored length equals the chunk's inflated length (a short last
    chunk, or one that does not compress). → the inflated data, or None when d is not in that form"""
    import zlib
    if len(d) < 16: return None
    cs, n, tot = struct.unpack_from('<III', d)
    if cs < 0x10000 or cs & (cs - 1) or not n or n != (tot + cs - 1) // cs or 12 + 4 * n > len(d): return None
    sizes = struct.unpack_from(f'<{n}I', d, 12); o = (12 + 4 * n + 0x7f) & ~0x7f; out = []
    for i, s in enumerate(sizes):
        if o + s > len(d): return None
        if s == min(cs, tot - i * cs): out.append(bytes(d[o:o + s]))
        else:
            ln = struct.unpack_from('<I', d, o)[0]
            try: out.append(zlib.decompress(d[o + 4:o + 4 + ln]))
            except zlib.error: return None
        o = (o + s + 0x7f) & ~0x7f
    return b''.join(out)

def gust_gz(d):
    """Gust's chunked zlib (Atelier Ryza DX: 156 of its 4,112 *.elixir.gz files, among them PostEffect/pe_pack.elixir.gz with the post effects' 162 GLSLC outputs; the other 3,956 are plain
    'CRAE' archives): chunks of a u32 stored length and one zlib stream (16 KB inflated, the last shorter) until a zero length, which ends the file. → the inflated data, or None when d is
    not in that form"""
    import zlib
    o, out = 0, []
    while o + 4 <= len(d):
        n = struct.unpack_from('<I', d, o)[0]; o += 4
        if not n: return b''.join(out) if out and o == len(d) else None
        if o + n > len(d) or d[o] != 0x78: return None
        z = zlib.decompressobj()
        try: out.append(z.decompress(d[o:o + n]))
        except zlib.error: return None
        if not z.eof or z.unused_data: return None
        o += n
    return None

def ktgl_zl(d):
    """Team Ninja's .ZL_ files (Marvel Ultimate Alliance 3: 5,470 of them; the stage packages STAGE/*/*.pktf.ZL_ hold 405 GLSLC outputs, the terrain's among them): a u32 inflated
    length, then gust_gz's chunks (a u32 stored length and one zlib stream each) up to a zero length. → the inflated data, or None when d is not in that form or its length disagrees"""
    if len(d) < 9 or d[8] != 0x78: return None
    z = gust_gz(memoryview(d)[4:])
    return z if z is not None and len(z) == struct.unpack_from('<I', d, 0)[0] else None

TTDAT = b'TTDAT'   # job tag: TT Games' indexed .nnx_shaders members (ttdat.py)

def ttdat_jobs(files, parts=64):
    import ttdat
    found, consumed, jobs = [], set(), []
    for path, rel in files:
        if not path.lower().endswith('.dat'): continue
        try: entries = ttdat.entries(path)
        except (ValueError, OSError, struct.error) as e:
            jobs.append((path, rel, (TTDAT, None, str(e)))); consumed.add(path); continue
        if entries is None: continue
        consumed.add(path); found.append((path, rel, entries))
    step = max(sum(e[2] for _, _, entries in found for e in entries) // parts, 1)
    for path, rel, entries in found:
        batch, size = [], 0
        for entry in entries:
            batch.append(entry); size += entry[2]
            if size >= step: jobs.append((path, rel, (TTDAT, tuple(batch)))); batch, size = [], 0
        if batch: jobs.append((path, rel, (TTDAT, tuple(batch))))
    return jobs, consumed

def ttdat_shaders(path, rel, entries, out):
    import ttdat
    with open(path, 'rb') as f:
        for entry in entries:
            label = f'/{rel}/{entry[0]}'
            data = ttdat.read(f, entry, _comp.oodle)
            out.extend(ttdat_programs(data, label))

def ttdat_programs(data, label, strict=True):
    """TT's serialized programs: newer code is adjacent; older programs put
    reflection data between the control section and headed code. Bound that
    search by the next program's control section and require one exact match.
    With strict=False (unnamed archive members such as .DATNX), skip accidental
    control-magic bytes in non-shader assets instead of failing.
    """
    if not strict and GLSLC_MAGIC not in data and CTL_MAGIC not in data:
        return []
    glslc_ranges = []
    found = _glslc.glslc_shaders(data, label, need=False, ranges=glslc_ranges)
    ranges = iter(glslc_ranges)
    start, stop = next(ranges, (len(data), len(data)))
    previous_stop = 0
    controls = [m.start() for m in re.finditer(re.escape(CTL_MAGIC), data)]
    for i, c in enumerate(controls):
        while c >= stop:
            previous_stop = max(previous_stop, stop)
            start, stop = next(ranges, (len(data), len(data)))
        if start <= c: continue   # already read as GLSLC, by location; another program can reuse its control bytes
        if c + 0x760 > len(data):
            if strict: red(f'{label}: truncated control section @{c:#x}')
            continue
        cn, kn = struct.unpack_from('<I', data, c + 0x20)[0], struct.unpack_from('<I', data, c + 0x704)[0]
        end = min(start, controls[i + 1] if i + 1 < len(controls) else len(data))
        candidate = adjacent_shader(data, c, previous_stop, end, require_compute_exit=not strict)
        if candidate is None and cn >= 0x760 and c + cn <= len(data) and kn >= 0x80:
            ctl = data[c:c + cn]
            candidates = []
            for m in re.finditer(b'[xy]\\x56\\x34\\x12', data[c + cn:end]):
                k = c + cn + m.start()
                if k + kn > end: continue
                code = data[k:k + kn]; st = _glslc.glslc_stage(ctl, code)
                if st and not check(label, st, ctl, code): candidates.append((k, st, ctl, code))
            if len(candidates) == 1: candidate = candidates[0]
        if candidate is None:
            if strict: red(f'{label} control section @{c:#x}: no unique code area in its program')
            continue
        _, st, ctl, code = candidate
        found.append((f'{label}#RAW@{c:#x}', st, ctl, code))
    return found

LIQUID_ARC = b'\0\5\2'

LIQUID_ENTRY = struct.Struct('<IQQQB')

LIQUID_SHADER = struct.Struct('<IIQQIII')

LIQUID_SHADER_MAGIC = b'\x60\x56\xbe\xcd'

def liquid_index(path):
    """Recognize a Liquid Engine index by its header, exact record count and companion files."""
    if not path.endswith('.idx'): return None
    stem = path[:-4]
    if not (os.path.isfile(stem + '.str') and os.path.isfile(stem + '.dat')): return None
    with open(path, 'rb') as f: header = f.read(11)
    if len(header) != 11 or header[:3] != LIQUID_ARC: return None
    count, reserved = struct.unpack_from('<II', header, 3)
    return count if not reserved and os.path.getsize(path) == 11 + LIQUID_ENTRY.size * count else None

def liquid_names(data, header, count, label):
    """Read the names keyed by the hashes in a companion .idx."""
    if data[:11] != header: red(f'{label}: header does not match the index')
    names, pos = {}, 11
    for _ in range(count):
        key, length = field(data, '<II', pos, label)
        pos += 8
        names[key] = span(data, pos, length, label).decode('utf-8', 'replace')
        pos += length
    if pos != len(data) or len(names) != count: red(f'{label}: invalid name table for {count} entries')
    return names

def liquid_shaders(path, rel, count):
    """Read Liquid Engine shader members, identified by their decoded header.

    The index gives each member's hash, stored and decoded sizes, offset and zstd flag.
    A shader member holds one NVN code area and control section, followed by its HLSL includes.
    """
    zstd = zstd_mod()
    stem, label = path[:-4], '/' + rel[:-4]
    with open(path, 'rb') as f: header, index = f.read(11), f.read()
    with open(stem + '.str', 'rb') as f: names = liquid_names(f.read(), header, count, label + '.str')
    size = os.path.getsize(stem + '.dat')
    found = []
    with open(stem + '.dat', 'rb') as f:
        for key, stored, length, offset, packed in LIQUID_ENTRY.iter_unpack(index):
            where = f'{label}.dat/{names.get(key, f"{key:08x}")}'
            if offset + stored > size or packed > 1 or (not packed and stored != length):
                red(f'{where}: invalid archive member range, length, or compression flag')
            if length < LIQUID_SHADER.size: continue
            f.seek(offset)
            head = f.read(min(stored, ZSTD_FIRST_BLOCK if packed else 4))
            if packed:
                try: head = zstd.ZstdDecompressor().decompress(head, max_length=4)
                except zstd.ZstdError as e: red(f'{where}: {e}')
            if len(head) != 4: red(f'{where}: truncated archive member')
            if head != LIQUID_SHADER_MAGIC: continue
            f.seek(offset)
            data = f.read(stored)
            if packed: data = nested_zstd(data, where, length)
            if len(data) != length: red(f'{where}: decoded {len(data)} bytes, expected {length}')
            _, version, _, _, total, code_len, ctl_len = LIQUID_SHADER.unpack_from(data)
            if version != 4 or total != code_len + ctl_len + 8:
                red(f'{where}: invalid Liquid shader header (version {version})')
            code = span(data, LIQUID_SHADER.size, code_len, where)
            ctl = span(data, LIQUID_SHADER.size + code_len, ctl_len, where)
            stage = _glslc.glslc_stage(ctl, code)
            reason = check(where, stage, ctl, code) if stage else 'no stage'
            if reason: red(f'{where}: not a shader: {reason}')
            found.append((f'{where}#LIQUID@{LIQUID_SHADER.size:#x}', stage, ctl, code))
    return found

DATNX = b'DATNX'   # job tag: TT Games / Double Eleven hash-indexed .DATNX archives (datnx.py, lzham.py)

def datnx_jobs(files, parts=64):
    import datnx, lzham
    found, consumed, jobs, need_lzham = [], set(), [], False
    for path, rel in files:
        if not path.lower().endswith('.datnx'): continue
        try: entries = datnx.entries(path)
        except (ValueError, OSError, struct.error) as e:
            jobs.append((path, rel, (DATNX, None, str(e)))); consumed.add(path); continue
        if entries is None: continue
        consumed.add(path); found.append((path, rel, entries))
        if not need_lzham and any(e[4] == datnx.FLAG_LZHAM for e in entries): need_lzham = True
    if need_lzham:
        try: lzham.load()
        except ValueError as e:
            return [(path, rel, (DATNX, None, str(e))) for path, rel, _ in found] + jobs, consumed
    step = max(sum(max(e[3], 1) for _, _, entries in found for e in entries) // parts, 1)
    for path, rel, entries in found:
        batch, size = [], 0
        for entry in entries:
            batch.append(entry); size += max(entry[3], 1)
            if size >= step: jobs.append((path, rel, (DATNX, tuple(batch)))); batch, size = [], 0
        if batch: jobs.append((path, rel, (DATNX, tuple(batch))))
    return jobs, consumed

def datnx_shaders(path, rel, entries, out):
    import datnx
    with open(path, 'rb') as f:
        for entry in entries:
            label = f'/{rel}#{entry[0]}'
            try: data = datnx.read(f, entry)
            except (ValueError, OSError) as e: red(f'{label}: {e}')
            out.extend(ttdat_programs(data, label, strict=False))

LSPK = b'LSPK'   # job tag: Larian's footer-indexed packages (lspk.py)

def lspk_jobs(files, parts=64):
    """Larian packages: read the indices, then only BSHD members. Other assets and numbered sound/video continuations need no whole-file scan."""
    import lspk
    found, consumed, errors = [], set(), []
    for p, r in files:
        if p in consumed or not p.lower().endswith('.pak'): continue
        try: package = lspk.package(p)
        except (ValueError, OSError, struct.error) as e:
            errors.append((p, r, (LSPK, None, str(e)))); consumed.add(p); continue
        if package is None: continue
        paths, entries = package; consumed.update(paths)
        found.append((p, r, [e for e in entries if e[0].lower().endswith('.bshd')]))
    jobs, step = errors, max(sum(e[3] for _, _, es in found for e in es) // parts, 1)
    for p, r, entries in found:
        cur, size = [], 0
        for e in entries:
            cur.append(e); size += e[3]
            if size >= step: jobs.append((p, r, (LSPK, tuple(cur)))); cur, size = [], 0
        if cur: jobs.append((p, r, (LSPK, tuple(cur))))
    return jobs, consumed

def bshd_shaders(data, label):
    """Larian's per-program BSHD records: NX stages are GLSLC outputs; the same archives also carry other platforms' compiled stages."""
    import lspk
    out = []
    for stage, program in lspk.bshd_sections(data, label):
        if program[:4] != b'\x91\x68\x86\x19': continue
        expected = {1: 'vs', 3: 'ps', 4: 'cs'}.get(stage)
        stages = _glslc.glslc_shaders(program, label, need=True)
        if len(stages) != 1 or stages[0][1] != expected: red(f'{label}: BSHD stage {stage} disagrees with its GLSLC program')
        _, st, ctl, code = stages[0]
        out.append((f'{label}#BSHD#var', st, ctl, code))
    return out

def lspk_shaders(entries, rel, out):
    import lspk
    for e in entries: out.extend(bshd_shaders(lspk.read(e), f'/{rel}/{e[0]}'))

D3CPK = b'D3CPK'   # job tag of a Diablo III package's sub-block range (d3cpk_jobs)

def d3cpk_jobs(files, parts=64):
    """Diablo III's console packages (d3cpk.py; .cpk like CRI's, another format) in sub-block ranges of about equal physical size: Diablo III: Eternal Collection 2.7.7 has 37, 16 GB.
    → ([(path, rel, (D3CPK, start_sub, end_sub)), …], the package paths)"""
    import d3cpk
    ds, taken = [], set()
    for p, r in files:
        if not p.lower().endswith('.cpk'): continue
        with open(p, 'rb') as f: h = f.read(d3cpk.HEAD_V7)
        if not d3cpk.is_d3cpk(h): continue
        taken.add(p)
        try: hdr = d3cpk.parse_header(h, os.path.getsize(p))
        except d3cpk.Error as e:
            print(f'[RED] /{r}: {e}; its shaders are left out', flush=True)
            continue
        if hdr.n_subblocks: ds.append((p, r, hdr.n_subblocks, hdr.subblock_size))
    byte_step = max(sum(n * sub for _, _, n, sub in ds) // parts, 1 << 24)
    jobs = []
    for p, r, n, sub in ds:
        step = max(1, byte_step // sub)
        jobs.extend((p, r, (D3CPK, a, min(a + step, n))) for a in range(0, n, step))
    return jobs, taken

def d3cpk_shaders(path, rel, k0, k1, out):
    """A sub-block range [k0, k1) of a Diablo III package (d3cpk_jobs): decodes each physical sub-block through its header and table-3 logical offsets (d3cpk.py, including cut
    sub-block streams and 0x8000 XOR-scrambled records), stitches decoded bytes across sub-block and job boundaries, and extracts every control section (0x760..0x880 bytes) directly
    followed by its code area (control +0x704 bytes). Each is a program of one stage (separable_pairs). A control section whose code area is missing or invalid is named in a red line."""
    import d3cpk
    try:
        size = os.path.getsize(path)
        with open(path, 'rb') as f:
            hdr = d3cpk.parse_header(f.read(d3cpk.HEAD_V7), size)
            offs = d3cpk.read_subblock_offsets(f, hdr)
            k1 = min(k1, hdr.n_subblocks)
            if k0 >= k1: return
            limit = offs[k1]
            buf = bytearray()
            buf_log = offs[k0]
            scan_pos = 0
            lost = []
            mlen = len(CTL_MAGIC)

            def drain(*, final=False):
                nonlocal buf_log, scan_pos
                while True:
                    max_start = min(len(buf), limit - buf_log)
                    if scan_pos >= max_start: break
                    c = buf.find(CTL_MAGIC, scan_pos, min(len(buf), max_start + mlen - 1))
                    if c < 0:
                        scan_pos = max_start if final else max(scan_pos, min(max_start, len(buf) - (mlen - 1)))
                        break
                    if c + 0x708 > len(buf):
                        if final: scan_pos = c + mlen; continue
                        scan_pos = c; break
                    n, k = struct.unpack_from('<I', buf, c + 0x20)[0], struct.unpack_from('<I', buf, c + 0x704)[0]
                    if not 0x760 <= n <= 0x880 or not 0 < k < (1 << 24):   # the magic in other data
                        scan_pos = c + mlen; continue
                    label = f'/{rel}#D3@{buf_log + c:#x}'
                    if c + n + 4 <= len(buf):
                        code4 = bytes(buf[c + n:c + n + 4])
                        maybe_cs = n >= 0x754 and all(struct.unpack_from('<3I', buf, c + 0x748))
                        if code4 not in (GFX_MAGIC, CS_MAGIC) and not maybe_cs:
                            lost.append(label); scan_pos = c + mlen; continue
                    if c + n + k > len(buf):
                        if not final and buf_log + c + n + k <= hdr.total_size:
                            scan_pos = c; break
                        lost.append(label); scan_pos = c + mlen; continue
                    ctl, code = bytes(buf[c:c + n]), bytes(buf[c + n:c + n + k])
                    st = _glslc.glslc_stage(ctl, code)
                    if st and not check(label, st, ctl, code):
                        out.append((label, st, ctl, code)); scan_pos = c + n + k
                    else:
                        lost.append(label); scan_pos = c + mlen
                if scan_pos > 0:
                    del buf[:scan_pos]; buf_log += scan_pos; scan_pos = 0

            for _, _, chunk in d3cpk.iter_subblocks(f, hdr, offs, k0, k1):
                buf += chunk
                drain(final=False)
            if buf_log < limit and k1 < hdr.n_subblocks:
                for _, _, chunk in d3cpk.iter_subblocks(f, hdr, offs, k1, hdr.n_subblocks):
                    buf += chunk
                    drain(final=False)
                    if buf_log >= limit: break
            drain(final=True)
    except d3cpk.Error as e:
        print(f'[RED] /{rel} sub-blocks {k0}..{k1}: {e}; its shaders are left out', flush=True)
        return
    if lost: print(f'[RED] /{rel} sub-blocks {k0}..{k1}: {len(lost)} control section(s) not followed by their code area, left out (first: {lost[0]})', flush=True)

PDAT, PDAT_PMAP = b'PDAT', b'PMAP'

PDAT_ZSTD, PDAT_CTL, PDAT_SPAN = b'\x28\xb5\x2f\xfd', CTL_MAGIC + b'\xc9\0\0\0', 1 << 20   # a PMAP frame never takes up 1 MB (the largest of Kirby Air Riders' 27,299: 186 KB inflated); pdat_shaders stops if one does

ZSTD_FIRST_BLOCK = 0x21000   # a frame's header and whole first block (128 KB at most): zstd gives no output before it has the block

def pdat_jobs(files, parts=64):
    """The .dat archives of Kirby Air Riders' engine (phx; magic PDAT) in byte ranges of about equal length: 16.6 GB of records, each a flatbuffer whose tag is at +4, most of them one zstd frame
    each. → ([(path, rel, (PDAT, start, end)), …], the PDAT paths)"""
    ds = []
    for p, r in files:
        with open(p, 'rb') as f: h = f.read(4)
        if h == PDAT: ds.append((p, r, os.path.getsize(p)))
    step = max(sum(n for *_, n in ds) // parts, 1 << 24)
    return [(p, r, (PDAT, a, min(a + step, n))) for p, r, n in ds for a in range(0, n, step)], {p for p, _, _ in ds}

def pdat_shaders(path, rel, start, end, out):
    """A byte range of a PDAT archive (pdat_jobs). The catalog that lists the records (assets.cat, a PARC file of ID hashes) is not read: a record is found by what it is. A PMAP record is one
    shader program: its control sections (NVN2, 0xe0 to 0x128 bytes, their own length at +0x30) lie 8-aligned in the flatbuffer, each directly followed by its code area (control +0x44 bytes), as
    vertex + pixel (19,143 records), vertex + pixel + geometry (85) or one compute shader (8,071). A record too small to shrink is stored as it is, so control sections are looked for outside the frames too (one, compute)"""
    zstd = zstd_mod()
    with open(path, 'rb') as f:
        f.seek(start); d = f.read(end - start + PDAT_SPAN)
    def program(x, at, label):
        for m in re.finditer(re.escape(PDAT_CTL), x):
            c = m.start()
            if c & 7 or c + NVN2_KEY_CTL > len(x): continue
            nctl, ncode = struct.unpack_from('<I', x, c + 0x30)[0], struct.unpack_from('<I', x, c + 0x44)[0]
            if nctl < NVN2_KEY_CTL or c + nctl + ncode > len(x): red(f'{label}: the control section at {c:#x} runs past its record')
            ctl, code = x[c:c + nctl], x[c + nctl:c + nctl + ncode]
            st = nvn2_stage(ctl, code)
            if st is None or (why := check(label, st, ctl, code)): red(f'{label}: the shader at {c:#x} is not one: {why if st else "no stage"}')
            out.append((f'{label}@{at:#x}#var0', st, ctl, code))
    frames = []   # the frames' extents here, so a control section inside a stored literal of one is not read as a stored record
    p = d.find(PDAT_ZSTD, 0, end - start)
    while p >= 0:
        try:
            z = zstd.ZstdDecompressor(); head = z.decompress(d[p:p + ZSTD_FIRST_BLOCK], max_length=8)
        except zstd.ZstdError: head = b''   # the magic inside another frame's data
        if head[4:8] == PDAT_PMAP:
            z = zstd.ZstdDecompressor(); x = z.decompress(d[p:p + PDAT_SPAN])
            if not z.eof: red(f'/{rel}: the PMAP frame at {start + p:#x} is longer than {PDAT_SPAN:#x} bytes')
            frames.append((p, p + PDAT_SPAN - len(z.unused_data)))
            program(x, start + p, f'/{rel}#PMAP')
        p = d.find(PDAT_ZSTD, p + 4, end - start)
    for m in re.finditer(re.escape(PDAT_CTL), d[:end - start]):
        c = m.start()
        if not any(a <= c < b for a, b in frames):
            n = struct.unpack_from('<I', d, c + 0x30)[0] + struct.unpack_from('<I', d, c + 0x44)[0]
            program(d[c:c + n], start + c, f'/{rel}#PMAP')

ZIP = b'PK\x03\x04'

VZIP = b'VZIP'   # Star Fox's data.zip: a zip archive behind the engine's own 18 MB index (its "vfs.zip.c"), which zipfile reads through its central directory as any other

OCTANE_ZIP = b'PK\xff\xff'   # Avalanche Octane's indexed zip (Cars 3: Driven to Win): {PK\xff\xff, u32 count, count * {u32 hash, u32 offset}} before a standard zip stream

OCTANE_SHADER_EXTS = ('.vp', '.fp', '.cp', '.gp', '.tp', '.ep')

VC_ZIP = b'VC_ZIP'

VIPER_GLSLC = b'\x91\x68\x86\x19'

VIPER_CHUNK = 0x10000

def viper_zip_member(z, info):
    """A member of Star Fox's data.zip (its engine's vfs.zip.c): the central directory calls it stored, but a member whose size on disk differs from its file size is a chain of 64 KB chunks,
    each a u32 length and an LZ4 block of that length, compressed against the previous chunk's output as its dictionary (a chunk whose length equals what is left is stored raw).
    The CRC the directory keeps is the decoded data's, so zipfile's own read stops on it; 114,154 members, 33 GB, all check"""
    z.fp.seek(info.header_offset); h = z.fp.read(30)
    if h[:4] != ZIP: red(f'{z.filename or "zip"}/{info.filename}: no local header at {info.header_offset:#x}')
    nlen, xlen = struct.unpack_from('<HH', h, 26)
    z.fp.seek(info.header_offset + 30 + nlen + xlen); d = z.fp.read(info.compress_size); u = info.file_size
    out, off = bytearray(), 0
    while off + 4 <= len(d) and len(out) < u:
        n = struct.unpack_from('<I', d, off)[0]; off += 4; want = min(VIPER_CHUNK, u - len(out))
        if not 0 < n <= len(d) - off: red(f'{info.filename}: LZ4 chunk of {n} bytes at {off - 4:#x} runs past the member ({len(d)} bytes)')
        if n == want: out += d[off:off + n]
        else:
            try: out += lz4_block(d[off:off + n], want, dictionary=bytes(out[-VIPER_CHUNK:]) if out else None)
            except ValueError as e: red(f'{info.filename}: LZ4 chunk at {off - 4:#x}: {e}')
        off += n
    if off != len(d) or len(out) != u: red(f'{info.filename}: the LZ4 chunks make {len(out)} of {u} bytes from {off} of {len(d)}')
    if zlib.crc32(out) & 0xFFFFFFFF != info.CRC: red(f'{info.filename}: CRC mismatch after the LZ4 chunks')
    return bytes(out)

def local_zip_member(z, info):
    """A member whose local header spells its name with backslashes or different case where the central directory has slashes (CryEngine's .pak files in Crysis 2 and 3 Remastered:
    'config\\CVarGroups\\sys_spec_Full.cfg' against 'config/CVarGroups/sys_spec_Full.cfg'), which zipfile refuses as a name mismatch, or an Oodle-compressed member
    (method 15, Kingdom Come: Deliverance): read from the local header with the same checks zipfile makes otherwise (the names equal once separators and case are normalized,
    stored, Deflate or Oodle, the size and the CRC)"""
    if info.flag_bits & 1: red(f'{info.filename}: encrypted member')
    z.fp.seek(info.header_offset); h = z.fp.read(30)
    if len(h) < 30 or h[:4] != ZIP: red(f'{z.filename or "zip"}/{info.filename}: no local header at {info.header_offset:#x}')
    flags, method = struct.unpack_from('<HH', h, 6)
    if method != info.compress_type: red(f'{info.filename}: local header compression method {method} differs from directory {info.compress_type}')
    nlen, xlen = struct.unpack_from('<HH', h, 26)
    local = z.fp.read(nlen)
    if len(local) != nlen: red(f'{info.filename}: truncated local header name')
    try: local_name = local.decode('utf-8' if flags & 0x800 else (getattr(z, 'metadata_encoding', None) or 'cp437'))
    except UnicodeDecodeError: red(f'{info.filename}: undecodable local header name {local!r}')
    if local_name.replace('\\', '/').lower() != info.orig_filename.replace('\\', '/').lower():
        red(f'{info.filename}: the local header names {local!r}')
    z.fp.seek(info.header_offset + 30 + nlen + xlen); d = z.fp.read(info.compress_size)
    # CryEngine also marks empty placeholders as Deflate or Oodle without storing a stream.
    if info.compress_type in (8, 15) and info.compress_size == info.file_size == 0: out = b''
    elif info.compress_type == 0: out = d[:info.file_size]
    elif info.compress_type == 8:
        dec = zlib.decompressobj(-15)
        try: out = dec.decompress(d, info.file_size + 1)
        except zlib.error as e: red(f'{info.filename}: invalid Deflate stream ({e})')
        if not dec.eof: red(f'{info.filename}: incomplete or oversized Deflate stream')
    elif info.compress_type == 15:
        out = _comp.oodle(d, info.file_size)
    else: red(f'{info.filename}: compression method {info.compress_type}, not stored, Deflate or Oodle')
    if len(out) != info.file_size or zlib.crc32(out) & 0xFFFFFFFF != info.CRC: red(f'{info.filename}: {len(out)} of {info.file_size} bytes, or a CRC mismatch, from the local header')
    return out

class _OodleZip:
    """Minimal central-directory reader for ZIP archives that Python's zipfile rejects for extract_version 6.4 (Saber's Oodle-compressed CryEngine .pak files, method 15)."""
    def __init__(self, fp, infos):
        self.fp = fp
        self.filename = getattr(fp, 'name', None)
        self.metadata_encoding = None
        self._infos = infos
        self._by_name = {i.filename: i for i in infos}
    def infolist(self): return self._infos
    def getinfo(self, name): return self._by_name[name]
    def read(self, name): return local_zip_member(self, self.getinfo(name) if isinstance(name, str) else name)
    def open(self, name):
        import io
        return io.BytesIO(self.read(name))
    def __enter__(self): return self
    def __exit__(self, *_): pass

def _parse_oodle_zip(source):
    import zipfile
    source.seek(0, 2); sz = source.tell()
    tail_sz = min(sz, 65557)
    source.seek(sz - tail_sz); tail = source.read(tail_sz)
    eocd = tail.rfind(b'PK\x05\x06')
    if eocd < 0 or eocd + 22 > len(tail): raise zipfile.BadZipFile('missing ZIP end-of-central-directory')
    _, _, _, n_tot, cd_sz, cd_off = struct.unpack_from('<HHHHII', tail, eocd + 4)
    if n_tot == 0xffff or cd_sz == 0xffffffff or cd_off == 0xffffffff:
        loc = eocd - 20
        if loc < 0 or tail[loc:loc + 4] != b'PK\x06\x07': raise zipfile.BadZipFile('missing ZIP64 locator')
        z64_off, = struct.unpack_from('<Q', tail, loc + 8)
        source.seek(z64_off); z64 = source.read(56)
        if len(z64) < 56 or z64[:4] != b'PK\x06\x06': raise zipfile.BadZipFile('missing ZIP64 end-of-central-directory')
        _, _, _, n_tot, cd_sz, cd_off = struct.unpack_from('<QQQQQQ', z64, 16)
    if cd_off + cd_sz > sz: raise zipfile.BadZipFile('central directory runs past end of file')
    source.seek(cd_off); cd = source.read(cd_sz)
    infos, off = [], 0
    for _ in range(n_tot):
        if off + 46 > len(cd) or cd[off:off + 4] != b'PK\x01\x02': raise zipfile.BadZipFile('truncated central directory entry')
        _, vext, flags, method, _, _, crc, csz, usz, nlen, xlen, clen, _, _, _, lhoff = struct.unpack_from('<HHHHHHIIIHHHHHII', cd, off + 4)
        if vext > 64: raise NotImplementedError(f'zip file version {vext / 10:.1f}')
        if off + 46 + nlen + xlen + clen > len(cd): raise zipfile.BadZipFile('truncated central directory entry')
        raw_name = cd[off + 46:off + 46 + nlen]
        extra = cd[off + 46 + nlen:off + 46 + nlen + xlen]
        off += 46 + nlen + xlen + clen
        if 0xffffffff in (csz, usz, lhoff):
            eo = 0
            while eo + 4 <= len(extra):
                eid, esz = struct.unpack_from('<HH', extra, eo); eo += 4
                if eid == 0x0001:
                    vals = extra[eo:eo + esz]; vo = 0
                    if usz == 0xffffffff and vo + 8 <= len(vals): usz, = struct.unpack_from('<Q', vals, vo); vo += 8
                    if csz == 0xffffffff and vo + 8 <= len(vals): csz, = struct.unpack_from('<Q', vals, vo); vo += 8
                    if lhoff == 0xffffffff and vo + 8 <= len(vals): lhoff, = struct.unpack_from('<Q', vals, vo); vo += 8
                    break
                eo += esz
        name = raw_name.decode('utf-8' if flags & 0x800 else 'cp437')
        info = zipfile.ZipInfo(name)
        info.orig_filename = name
        info.flag_bits = flags
        info.compress_type = method
        info.CRC = crc
        info.compress_size = csz
        info.file_size = usz
        info.header_offset = lhoff
        infos.append(info)
    return _OodleZip(source, infos)

def open_zip(source):
    import zipfile
    try: return zipfile.ZipFile(source)
    except NotImplementedError as e:
        if 'zip file version 6.4' not in str(e): raise
        return _parse_oodle_zip(source)

def zip_member(z, name, viper):
    """Standard ZIP reads use the member's original size and verify its CRC, including Saber's stored members with alignment padding and Oodle method-15 members."""
    import zipfile
    info = z.getinfo(name)
    if viper and info.compress_type == 0 and info.compress_size != info.file_size: return viper_zip_member(z, info)
    if isinstance(z, _OodleZip) or info.compress_type == 15: return local_zip_member(z, info)
    try: return z.read(info)
    except zipfile.BadZipFile as e:
        if 'File name in directory' not in str(e): raise
        return local_zip_member(z, info)

def saber_sdc_blocks(d, label, combined):
    """Saber's Switch caches use either a dated, single-stream header or an index followed by consecutive zlib streams."""
    first, second, third = field(d, '<3I', 0, label)
    if combined:
        if first != 20230112 or second != len(d) - 12 or not 0 < third <= 1 << 30:
            red(f'{label}: invalid combined shader cache header')
        streams = [(12, second, third)]
    else:
        data = len(d) - third
        if not 16 <= data <= len(d) or not 0 < first <= (data - 16) // 8:
            red(f'{label}: invalid indexed shader cache header')
        streams, at, index_count, offset = [], 16, 0, data
        for i in range(first):
            size, entries = field(d, '<2I', at, label)
            at += 8
            if at + entries * 12 > data or not 0 < size <= len(d) - offset:
                red(f'{label}: invalid shader cache block {i}')
            # Equal hashes can carry different suffixes. Each index entry is
            # hash, decoded size, suffix length, then that many bytes.
            for _ in range(entries):
                at += 12 + field(d, '<I', at + 8, label)[0]
                if at > data: red(f'{label}: invalid shader cache block {i}')
            streams.append((offset, size, None))
            index_count += entries
            offset += size
        if at != data or index_count != second or offset != len(d):
            red(f'{label}: shader cache block sizes do not fill the file')
    for offset, size, expected in streams:
        where = f'{label} block at {offset:#x}'
        budget = expected if expected is not None else min(1 << 30, max(1 << 20, 256 * size))
        decoder = zlib.decompressobj()
        try:
            body = decoder.decompress(d[offset:offset + size], budget + 1)
        except zlib.error as e:
            red(f'{where}: invalid zlib stream ({e})')
        if not decoder.eof or decoder.unused_data or len(body) > budget or (expected is not None and len(body) != expected):
            red(f'{where}: zlib stream does not match its declared or bounded size')
        yield offset, body

def saber_sdc_kind(name):
    """Return 'combined' or 'indexed' for Saber's Switch / Switch 2 shader caches, or None."""
    base = name.replace('\\', '/').rsplit('/', 1)[-1].lower()
    if base in ('shadercachenx.sdc', 'shadercacheounce.sdc'):
        return 'combined'
    if base.startswith(('common_nx64_', 'nx64_', 'common_ounce64_', 'ounce64_')) and base.endswith('.sdc'):
        return 'indexed'
    return None

def saber_sdc_shaders(d, label, combined):
    """Byte-packed stages. Four u64s before the NVN/NVN2 control give control offset (0x20), control length, code length and code offset."""
    out = []
    for block, body in saber_sdc_blocks(d, label, combined):
        end = 0
        for magic in re.finditer(re.escape(CTL_MAGIC), body):
            c = magic.start()
            if c < end + 0x20 or field(body, '<Q', c - 0x20, label)[0] != 0x20: continue
            where = f'{label}#SDC@{block:#x}:{c - 0x20:#x}'
            nctl, ncode, pcode = field(body, '<3Q', c - 0x18, where)
            is_nvn2 = c + NVN2_KEY_CTL <= len(body) and nvn2_ctl(body[c:c + NVN2_KEY_CTL])
            min_ctl = NVN2_KEY_CTL if is_nvn2 else 0x754
            if nctl < min_ctl or pcode != 0x20 + nctl or not ncode:
                red(f'{where}: invalid shader record lengths')
            ctl = span(body, c, nctl, where)
            code = span(body, c + nctl, ncode, where)
            st = nvn2_stage(ctl, code) if is_nvn2 else _glslc.glslc_stage(ctl, code)
            why = check(where, st, ctl, code) if st else 'unknown stage'
            if why: red(f'{where}: {why}')
            out.append((where, st, ctl, code))
            end = c + nctl + ncode
    if not out: red(f'{label}: no NVN shader records in the cache')
    return out

def viper_shader(d, label):
    """Star Fox's shader binaries (its engine's _vrender_shader_binary_t, one per data.zip member): the GLSLC output magic, u32 code length, u32 control length, u32 0, a 64-bit hash, then the
    code area and the NVN2 control section (version 0xc9), nothing else: 2,828 members, 1,480 vertex, 1,300 pixel, 48 compute. One stage each, paired at draw time (separable_pairs).
    → [(key, stage, control, code)], or None when d is not one (another file that starts with the magic is read as before)"""
    if len(d) < 0x18 + NVN2_KEY_CTL or d[:4] != VIPER_GLSLC: return None
    ncode, nctl = struct.unpack_from('<II', d, 4)
    if 0x18 + ncode + nctl != len(d) or not ncode or not nctl: return None
    code, ctl = d[0x18:0x18 + ncode], d[0x18 + ncode:]
    if not nvn2_ctl(ctl): return None
    st = nvn2_stage(ctl, code)
    if not st: red(f'{label}: a shader binary of no known stage (control +0x56 {ctl[0x56] if len(ctl) > 0x56 else None}, code {code[:4].hex()})')
    if why := check(label, st, ctl, code): red(f'{label} ({st}): {why}')
    return [(f'{label}#VIPER', st, ctl, code)]

CIVBSF = b'CIVBSF\0\0'

def civbsf_shaders(d, label):
    """Firaxis's shader library: +0x20 the shader table, +0x68 its count. Revision 0x1118 (Civilization VI 1.2.19) has 0x48-byte entries; +8 points to four
    {u64 offset, u32 size, u32 platform} descriptors, platform 3 holding NVBC: an 0x28-byte header, GLSLC output and reflection. Its header's +8 / +0x10 are their lengths;
    the two saved pointers are unrelated runtime addresses. All 539 records decode as one stage each (488 distinct keys). Revision 0x1218 has 0x50-byte entries;
    each entry's +8 points to {u64 data offset, u64 size}; +0 may instead point to platform metadata (Sony pragmas), not the shader.
    The data is {u32 0xff00ff00, code length, control length, flags}, then code and control. Civilization VII 1.5.0.1's
    ShaderAutoGen_Linux_NVN_FinalRelease.bs has 801 records (481 keys): 357 vertex, 343 pixel, 101 compute. Fifteen controls carry bytes beyond their own +0x20 length,
    so the enclosing record's lengths delimit them. Other sections describe effects and resources; their stage-pair relation is not established, so these remain single stages."""
    where = f'{label} CIVBSF'
    span(d, 0, 0x90, where)
    version, = field(d, '<I', 8, where)
    stride = {0x1118: 0x48, 0x1218: 0x50}.get(version)
    if stride is None: red(f'{where}: unknown revision {version:#x}')
    size, = field(d, '<I', 0xc, where)
    if size != len(d): red(f'{where}: file size {size:#x} does not match {len(d):#x} bytes')
    table, = field(d, '<Q', 0x20, where)
    count, = field(d, '<I', 0x68, where)
    if table < 0x90: red(f'{where}: shader table overlaps the header')
    span(d, table, count * stride, f'{where} shader table')
    out = []
    for i in range(count):
        entry = table + i * stride; source = f'{where} shader {i}'
        descriptor, = field(d, '<Q', entry + 8, source)
        if version == 0x1118:
            span(d, descriptor, 0x40, f'{source} platform descriptors')
            for platform in range(4):
                offset, length, kind = field(d, '<QII', descriptor + platform * 16, source)
                if kind != platform: red(f'{source}: platform descriptor {platform} has kind {kind}')
                payload = span(d, offset, length, f'{source} platform {platform} data')
                if platform != 3: continue
                span(payload, 0, 0x28, f'{source} NVBC')
                if payload[:8] != b'NVBC\0\0\0\0': red(f'{source}: unknown NVBC tag')
                nout, nrefl = field(payload, '<QQ', 8, source)
                if 0x28 + nout + nrefl != length: red(f'{source}: NVBC output and reflection lengths do not match the data size')
                output = payload[0x28:0x28 + nout]
                if output[:4] != b'\x91\x68\x86\x19' or glslc_layout(output, 0)[0] != nout: red(f'{source}: invalid NVBC GLSLC output length or tag')
                out.extend(_glslc.glslc_shaders(output, f'{label}#CIVBSF@{entry:#x}'))
            continue
        offset, length = field(d, '<QQ', descriptor, f'{source} descriptor')
        payload = span(d, offset, length, f'{source} data')
        tag, ncode, nctl, _ = field(payload, '<4I', 0, source)
        if tag != 0xff00ff00: red(f'{source}: unknown data tag {tag:#x}')
        if 16 + ncode + nctl != length: red(f'{source}: code and control lengths do not match the data size')
        code, ctl = payload[16:16 + ncode], payload[16 + ncode:]
        st = _glslc.glslc_stage(ctl, code)
        why = check(source, st, ctl, code) if st else 'unknown shader stage'
        if why: red(f'{source}: {why}')
        out.append((f'{label}#CIVBSF@{entry:#x}', st, ctl, code))
    return out

def octane_shader(d, label):
    """Avalanche Octane's shader binary (.vp/.fp/.cp in PK\\xff\\xff shaders.zip, Cars 3: Driven to Win): u64 control length, NVN control section (0x98761234, +0x20 == length),
    and GPU code area (0x12345678 for graphics, headerless Maxwell for compute). Single-stage programs paired at draw time (separable_pairs)."""
    if len(d) < 0x768: return []
    nctl = struct.unpack_from('<Q', d, 0)[0]
    if nctl < 0x760 or 8 + nctl >= len(d) or d[8:12] != CTL_MAGIC: return []
    if struct.unpack_from('<I', d, 8 + 0x20)[0] != nctl: return []
    ctl, code = d[8:8 + nctl], d[8 + nctl:]
    st = _glslc.glslc_stage(ctl, code)
    if st is None: red(f'{label}: Octane shader has an unknown stage')
    why = check(label, st, ctl, code)
    if why: red(f'{label} ({st}): {why}')
    return [(f'{label}#OCTANE', st, ctl, code)]

def vc_jobs(files, heads):
    roots = {os.path.dirname(p) for p, _ in files if os.path.basename(p) == '0A' and heads[p].startswith(visual_concepts.INDEX)}
    stores = [(p, r) for p, r in files if os.path.dirname(p) in roots and visual_concepts.STORE.fullmatch(os.path.basename(p))]
    step = 128 << 20
    jobs = []
    for p, r in stores:
        size = os.stat(p).st_size
        jobs.extend((p, r, (VC_ZIP, start, min(start + step, size))) for start in range(0, size, step))
    return jobs, {p for p, _ in stores}

def vc_oodle(comp, n):
    # The ZIP reader alone requests the game's legacy LZNA mode. Other Oodle blocks still use the default decoder contract.
    legacy_lzna = len(comp) >= 2 and comp[0] & 0x0f == 0x0c and comp[1] & 0x7f == 5
    return _comp.oodle(comp, n, legacy_lzna=legacy_lzna)

MTARC, MTSPK = b'ARC\0', b'SPK\0'

def mtarc_members(d, label):
    """Capcom's MT Framework archive: 'ARC\\0', u16 version, u16 entry count, then one entry per file. → (path, data) of each entry.
    Version 7: {char path[128 or 64] ('\\\\'-separated, no extension), u32 type hash, u32 stored length, u32 length in the low 29 bits (flags above), u32 offset}: 128 in The Great Ace
    Attorney Chronicles (447 '.arc' files under nativeNXx64), 64 in Ultra Street Fighter II.
    Version 9 (Resident Evil HD Remaster, 3,899 '.arc' files under nativeNXx64): {char path[64], u32 type hash, u32 stored length, u32 length, u32 flags (2 in every entry), u32 offset}:
    0x54 bytes, the first member at 0x8000. Every member is a zlib stream there, even when the stream is longer than or equal to the data (a 0x10-byte member stored in 0x18 bytes).
    The data is a zlib stream bounded to the declared length, or stored when the stored length equals the length and (for v9) it is not a complete zlib stream of that length"""
    import zlib
    ver, n = field(d, '<HH', 4, label)
    if ver not in (7, 9): red(f'{label}: ARC version {ver}: only versions 7 and 9 are known')
    if not n: return
    mask = 0x1fffffff if ver == 7 else 0xffffffff
    # Check every member against the end of its candidate directory and the archive;
    # the last member need not end at EOF. Version 7 does not name the width: prefer the established wide layout when both fit.
    def directory_rank(width, extra=0):
        step = width + 16 + extra
        table_end = 8 + n * step
        if table_end > len(d): return -1
        has_data = False
        for o in range(8, table_end, step):
            stored, size = struct.unpack_from('<2I', d, o + width + 4)
            offset, = struct.unpack_from('<I', d, o + width + 12 + extra)
            if not stored and not (size & mask) and not offset: continue  # an empty member needs no offset
            if offset < table_end or offset + stored > len(d): return -1
            has_data |= stored != 0
        return int(has_data)  # zero-filled padding can look like an all-empty directory
    if ver == 9:
        width, extra = 64, 4
        if directory_rank(width, extra) < 0: red(f'{label}: ARC v9 has no complete directory with in-bounds members')
    else:
        extra = 0
        wide = directory_rank(128)
        if wide == 1: width = 128
        else:
            short = directory_rank(64)
            if wide < 0 and short < 0: red(f'{label}: ARC v7 has no complete directory with in-bounds members')
            width = 128 if wide >= short else 64
    step = width + 16 + extra
    for i in range(n):
        o = 8 + i * step
        path = d[o:o + width].split(b'\0')[0].decode('latin-1')
        csz, usz = struct.unpack_from('<2I', d, o + width + 4); usz &= mask
        off, = struct.unpack_from('<I', d, o + width + 12 + extra)
        data = d[off:off + csz]
        if csz != usz:
            dec = zlib.decompressobj()
            try: data = dec.decompress(data, usz + 1)
            except zlib.error as e: red(f'{label}#{path}: invalid ARC zlib stream: {e}')
            if not dec.eof or len(data) != usz: red(f'{label}#{path}: incomplete ARC zlib stream or {len(data):#x} bytes, the entry says {usz:#x}')
        elif ver == 9 and _zlib_header(data):
            dec = zlib.decompressobj()
            try: inflated = dec.decompress(data, usz + 1)
            except zlib.error: inflated = None
            if inflated is not None and dec.eof and not dec.unused_data and len(inflated) == usz: data = inflated
        if len(data) != usz: red(f'{label}#{path}: {len(data):#x} bytes, the entry says {usz:#x}')
        yield path.replace('\\', '/'), data

def mtspk_headed(d, c):   # the 0x20-byte shader header of Resident Evil HD Remaster's packages, directly before the control section at c (mtspk_headed_shaders)
    if c < 0x28 or c + 0x708 > len(d): return False
    h, total, _, _, zero, nctl, ncode, nctl2 = struct.unpack_from('<4s7I', d, c - 0x20)
    return h == d[4:8] and zero == 0 and nctl >= 0x708 and nctl == nctl2 and total == nctl + ncode \
        and nctl == struct.unpack_from('<I', d, c + 0x20)[0] and ncode == struct.unpack_from('<I', d, c + 0x704)[0]

def mtspk_headed_shaders(d, label):
    """Resident Evil HD Remaster's shader packages (sc\\NX_64\\root, Title and Game, each the only member of sa/NX_64/<name>.arc, ARC version 9: 1,726, 56 and 17,322 shaders): every shader is a
    record of variable-length binding data, then a 0x20-byte header {u32 the package hash (SPK +4), u32 control + code length, u32, u32, u32 0, u32 control length, u32 code length, u32 control
    length}, then the control section (0x850 bytes on SDK 5) and directly after it the code area. The records are not back to back, so each control section is found by its magic and
    accepted only with that header in front of it; every control magic in the package must belong to one. Paired as single-stage programs (separable_pairs), as the other SPK forms"""
    out, c, end, n = [], d.find(CTL_MAGIC), 8, d.count(CTL_MAGIC)
    while c >= 0:
        if c < end + 0x20 or not mtspk_headed(d, c): red(f'{label} SPK: control section at {c:#x} without a shader header')
        nctl, ncode = struct.unpack_from('<2I', d, c - 0x0c)
        g = c + nctl
        if ncode < 0x34 or g + ncode > len(d) or d[g:g + 4] != GFX_MAGIC: red(f'{label} SPK: no graphics code area after the control at {c:#x}')
        ctl, code = d[c:g], d[g:g + ncode]
        st = sph_stage(code)
        why = check(label, st, ctl, code) if st else 'no stage in the SPH'
        if why: red(f'{label} SPK @{c:#x}: {why}')
        out.append((f'{label}#MTSPK@{c:#x}', st, ctl, code))
        end = g + ncode
        c = d.find(CTL_MAGIC, end)
    if len(out) != n: red(f'{label} SPK: {n} control magics, {len(out)} shaders read')
    return out

def mtspk_shaders(d, label):
    """MT Framework's shader package ('SPK\\0'; The Great Ace Attorney Chronicles keeps its only one, sc\\NX_64\\root, in sa/NX_64/root.arc): after the package's tables the shaders lie back to back to the
    end of the file (230 vertex shaders, then 230 pixel shaders), each a code area and a control section: code first there, control first in Ultra Street Fighter II. Each control section names its code
    length (+0x704), and every block must start where the previous one ended. The tables that say which vertex and pixel shaders the engine combines are not read, so the shaders are paired as
    single-stage programs (separable_pairs)"""
    out, end, c = [], None, d.find(CTL_MAGIC)
    if c < 0: red(f'{label} SPK: no shader control section')
    if mtspk_headed(d, c): return mtspk_headed_shaders(d, label)
    ncode, = field(d, '<I', c + 0x704, f'{label} SPK')
    # In a code-first package the next shader's code also follows this control. Its *own* code comes
    # before it at the declared distance. Once established, keep the order even if a later pair is damaged.
    control_first = c < ncode or d[c - ncode:c - ncode + 4] != GFX_MAGIC
    while c >= 0:
        if c + 0x708 > len(d) or d[c:c + 4] != CTL_MAGIC: red(f'{label} SPK: no complete control header at {c:#x}')
        nctl, ncode = struct.unpack_from('<I', d, c + 0x20)[0], struct.unpack_from('<I', d, c + 0x704)[0]
        g = c + nctl if control_first else c - ncode
        start = c if control_first else g
        if nctl < 0x708 or g < 0 or c + nctl > len(d) or g + ncode > len(d) or d[g:g + 4] != GFX_MAGIC:
            red(f'{label} SPK: no matching graphics code area for control at {c:#x}')
        if end is not None and start != end: red(f'{label} SPK: noncontiguous shader at {start:#x} after {end:#x}')
        ctl, code = d[c:c + nctl], d[g:g + ncode]
        st = sph_stage(code)
        why = check(label, st, ctl, code) if st else 'no stage in the SPH'
        if why: red(f'{label} SPK @{start:#x}: {why}')
        out.append((f'{label}#MTSPK@{start:#x}', st, ctl, code))
        end = g + ncode if control_first else c + nctl
        if end == len(d): return out
        c = end if control_first else d.find(CTL_MAGIC, end)
    red(f'{label} SPK: last shader ends at {end}, before the end of the package')

def mtarc_shaders(d, label, out):
    for path, m in mtarc_members(d, label):
        if m[:4] == MTSPK: out.extend(mtspk_shaders(m, f'{label}#{path}'))

GFPAK = b'GFLXPACK'

def gfpak_members(d, label):
    """Game Freak's GFPAK archive (Pokémon Sword: 7,699 '.gfpak' files under bin/archive, 7.9 GB): 'GFLXPACK', u32 version 0x1000, u32 0, u32 file count, u32 folder count,
    u64 offset of the file table, u64 offset of the file hashes (FNV-1a 64 of each path; no names are stored), u64 offset of the folder table pointers. The file table holds
    0x18 bytes per file {u16 level, u16 compression, u32 length, u32 stored length, u32 0, u64 data offset}: compression 0 stored, 1 zlib, 2 LZ4 (one block), 3 Oodle Kraken (pkNX).
    Every entry of Sword's is LZ4; Pokémon Legends: Arceus's are Oodle Kraken, decoded with the game's own decoder as Trinity's packs are (oodle; profile_guess.py build_sources
    has the NSP script set DM_OODLE_HOST for them). Inside: BNTX textures, BNSH shader archives (the models' and effects'), the models and animations. → (#index, data) of each entry"""
    if d[8:12] != b'\0\x10\0\0': red(f'{label}: GFPAK version {d[8:12].hex()}, not 0x1000')
    n, _, files = struct.unpack_from('<IIQ', d, 0x10)
    for i in range(n):
        ct, usz, csz, off = struct.unpack_from('<2xHII4xQ', d, files + 0x18 * i)
        raw = d[off:off + csz]
        if ct == 2: data = lz4_block(raw, usz, where=f'{label}#{i}')
        elif ct == 1: data = __import__('zlib').decompress(raw)
        elif ct == 0: data = raw
        elif ct == 3: data = _comp.oodle(raw, usz)
        else: red(f'{label}: entry {i} has compression {ct}, which this reader does not decode')
        if len(data) != usz: red(f'{label}#{i}: {len(data):#x} bytes, the entry says {usz:#x}')
        yield f'#{i}', data

BHD5, DCX, BND3, BND4 = b'BHD5', b'DCX\0', b'BND3', b'BND4'

def bhd5_entries(path):
    """FromSoftware's dvdbnd archive (Dark Souls Remastered: dvdbnd0.bdt and dvdbnd1.bdt, 3.6 GB, starting 'BDF3'), indexed by the .bhd5 file beside it: 'BHD5', 0xff (little-endian), u32 1, u32 file size,
    u32 bucket count, u32 0, u64 bucket table offset; each 16-byte bucket {u32 count, u32, u64 offset} points at count 16-byte entries {u32 path hash, u32 size, u64 offset in the .bdt}.
    The index holds only path hashes, no names. → [(hash, offset, size)], or None when there is no index beside the file"""
    idx = path[:-4] + '.bhd5'
    if not path.endswith('.bdt') or not os.path.exists(idx): return None
    with open(idx, 'rb') as f: d = f.read()
    if d[:5] != BHD5 + b'\xff': red(f'{idx}: not a little-endian BHD5 index')
    nb, tab = struct.unpack_from('<I4xQ', d, 0x10)
    out = []
    for i in range(nb):
        n, _, at = struct.unpack_from('<IIQ', d, tab + 16 * i)
        out += [(h, off, size) for h, size, off in struct.iter_unpack('<IIQ', d[at:at + 16 * n])]
    return out

def bdt_jobs(files, parts=64):
    """The entries of every dvdbnd archive, in ranges of about equal stored size, one scan job each. → ([(path, rel, entries), …], the .bdt paths taken)"""
    jobs, taken = [], set()
    for p, r in files:
        ents = bhd5_entries(p)
        if ents is None: continue
        taken.add(p); ents.sort(key=lambda e: e[1]); step, cur, size = sum(e[2] for e in ents) / parts, [], 0
        for e in ents:
            cur.append(e); size += e[2]
            if size >= step: jobs.append((p, r, tuple(cur))); cur, size = [], 0
        if cur: jobs.append((p, r, tuple(cur)))
    return jobs, taken

def undcx(d, label):
    """FromSoftware's DCX container (big-endian): 'DCX\\0', +0x18 'DCS\\0' u32 length, u32 stored length, +0x24 'DCP\\0' + the method, +0x44 'DCA\\0' u32 8, then the stream. Dark Souls Remastered
    uses DFLT (a zlib stream); ELDEN RING Tarnished Edition uses DFLT and KRAK (Oodle Kraken, decoded by the game's own OodleLZ_Decompress in DM_OODLE_SERVE)"""
    import zlib
    n, csz = struct.unpack_from('>II', d, 0x1c)
    method = d[0x28:0x2c]
    if d[0x44:0x48] != b'DCA\0' or method not in (b'DFLT', b'KRAK'): red(f'{label}: DCX method {method}: only DFLT and KRAK are known')
    body = d[0x4c:0x4c + csz]
    out = zlib.decompress(body) if method == b'DFLT' else _comp.oodle(body, n)
    if len(out) != n: red(f'{label}: DCX holds {len(out):#x} bytes, its header says {n:#x}')
    return out

def bnd4_members(d, label):
    """FromSoftware's BND4 archive (ELDEN RING Tarnished Edition): 'BND4', +0x0c u32 count, +0x10 u64 header size (0x40), +0x18 8-byte version, +0x20 u64 entry size (0x24), +0x28 u64 data offset,
    +0x30 u8 unicode names, +0x31 u8 format (0x54 / 0x74), then 0x24-byte entries {u32 flags, i32 -1, u64 stored size, u64 raw size, u32 offset, u32 ID, u32 name offset}. → (name, data)"""
    cnt, hdr_sz, _, ent_sz, _ = struct.unpack_from('<IQ8sQQ', d, 0x0c)
    uni, fmt = d[0x30], d[0x31]
    if fmt not in (0x54, 0x74) or ent_sz != 0x24: red(f'{label}: BND4 format {fmt:#x}, entry size {ent_sz:#x}: only formats 0x54 / 0x74 with 0x24-byte entries are known')
    if hdr_sz + cnt * ent_sz > len(d): red(f'{label}: BND4 entry table past end')
    for i in range(cnt):
        _, _, csz, usz, off, _, nm = struct.unpack_from('<IIQQIII', d, hdr_sz + ent_sz * i)
        if csz != usz: red(f'{label}: BND4 entry {i} is compressed ({csz:#x} of {usz:#x} bytes)')
        if off + csz > len(d): red(f'{label}: BND4 entry {i} past end ({off:#x}+{csz:#x} > {len(d):#x})')
        if uni:
            end = nm
            while end + 1 < len(d) and d[end:end + 2] != b'\0\0': end += 2
            name = d[nm:end].decode('utf-16-le', 'replace').replace('\\', '/')
        else:
            end = d.find(b'\0', nm)
            name = d[nm:len(d) if end < 0 else end].decode('shift-jis', 'replace').replace('\\', '/')
        yield name, d[off:off + csz]

def dcx_bnd4_shaders(d, label, out):
    """FromSoftware's Switch 2 shader bundles (.shaderbnd.dcx and .shaderbdlebnd.dcx): DCX (DFLT or KRAK) wrapping a BND4 of CGSB NVN2 shaders or nested BND4 (.shaderbdle) archives."""
    d = undcx(d, label)
    if d[:4] != BND4: return
    for nm, b in bnd4_members(d, label):
        if b[:4] == BND4:
            for snm, sb in bnd4_members(b, f'{label}/{nm}'):
                if sb[:4] == CGSB: out += cgsb_shader(sb, f'{label}/{nm}/{snm}')
                elif sb[:4] == GLSLC_MAGIC: out += _glslc.glslc_shaders(sb, f'{label}/{nm}/{snm}')
        elif b[:4] == CGSB:
            out += cgsb_shader(b, f'{label}/{nm}')
        elif b[:4] == GLSLC_MAGIC:
            out += _glslc.glslc_shaders(b, f'{label}/{nm}')

def bnd3_members(d, label):
    """FromSoftware's BND3 archive: 'BND3', 8 bytes of version, u8 format, u8 big-endian, u8 bit-big-endian, u8 0, i32 count, i32 header end, 8 bytes 0, then count 28-byte entries {u8 flags, 3 bytes 0,
    i32 length, u64 offset, i32 ID, u32 name offset, i32 unpacked length} (the formats Dark Souls Remastered uses, 0x5c and 0x7c: 64-bit offsets, IDs, names and the unpacked length). Names are
    Shift JIS paths ('N:\\FRPG\\Source\\Shader\\…') or base names. → (name, data) of each entry"""
    if d[12] not in (0x5c, 0x7c) or d[13]: red(f'{label}: BND3 format {d[12]:#x}, big-endian {d[13]}: only formats 0x5c and 0x7c, little-endian, are known')
    for i in range(struct.unpack_from('<i', d, 0x10)[0]):
        _, n, off, _, nm, usz = struct.unpack_from('<B3xiQiIi', d, 0x20 + 28 * i)
        if n != usz: red(f'{label}: BND3 entry {i} is compressed ({n:#x} of {usz:#x} bytes)')
        name = d[nm:d.index(b'\0', nm)].decode('shift-jis', 'replace').replace('\\', '/')
        yield name.split('/Source/', 1)[-1], d[off:off + n]

def bdt_shaders(path, rel, ents, out):
    """Dark Souls Remastered's shaders: GLSLC outputs, one per BND3 entry ('.vpo' vertex, '.fpo' pixel; 3,225 in six DCX-compressed BND3 archives in dvdbnd0.bdt, 3,088 of them the
    FLVER material shaders). The engine combines vertex and pixel shaders per draw, so they are paired as single-stage programs (separable_pairs)"""
    from romfs import mmap
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        for h, off, n in ents:
            label = f'/{rel}#{h:08x}'; d = m[off:off + n]
            if d[:4] == DCX: d = undcx(d, label)
            if d[:4] != BND3 or b'\x91\x68\x86\x19' not in d: continue   # the game's other BND3 archives use other formats (0x78) and hold no shaders
            for nm, b in bnd3_members(d, label):
                if b[:4] == b'\x91\x68\x86\x19': out.extend(_glslc.glslc_shaders(b, f'{label}/{nm}'))

TTCZ, TTCN = b'ZCTT', b'NCTT'

def ttcz_chunks(d, at=0):
    """A Telltale 'ZCTT' block (a .ttarch2, or an entry of an 'NCTT' one): 'ZCTT', u32 version 0x10000, u32 chunk count n, then n + 1 u64 chunk offsets from the block's start (the first is the
    header's own length, 12 + 8 (n + 1)); each chunk is a raw deflate stream of 64 KB (the last one less). → the offsets, or None when the bytes at `at` are not such a block"""
    if d[at:at + 4] != TTCZ or d[at + 4:at + 8] != b'\0\0\1\0' or at + 12 > len(d): return None
    n = struct.unpack_from('<I', d, at + 8)[0]
    if not 0 < n < 1 << 20 or at + 12 + 8 * (n + 1) > len(d): return None
    offs = struct.unpack_from(f'<{n + 1}Q', d, at + 12)
    if offs[0] != 12 + 8 * (n + 1) or any(a >= b for a, b in zip(offs, offs[1:])) or at + offs[-1] > len(d): return None
    return offs

def ttcz_inflate(d, at, offs, first=None):
    return b''.join(zlib.decompress(d[at + offs[i]:at + offs[i + 1]], -15) for i in range(len(offs) - 1 if first is None else min(first, len(offs) - 1)))

def ttarch2_shaders(d, label):
    """Telltale's .ttarch2 archives (Sam & Max: The Devil's Playhouse, Switch, SDK 17): 'NCTT' (entries stored one after the other, each a 'ZCTT' block) or 'ZCTT' (the whole archive one block), inside
    it the archive proper ('4ATT', an entry table with the names). The effect pack (`SM3_nx_Shaders_mem.t3fxpack`, 42 MB deflated, 155 MB inflated; `ShadersPatch` is another) holds GLSLC shaders as bare
    records, in no BNSH and not aligned: [code area (control +0x704 bytes, magic 0x12345678 first, or headerless for a compute shader)] [u32 = the control section's length] [control section].
    Only archives whose entry table names a .t3fxpack are inflated: the others (textures, meshes, scripts) are ~1.5 GB of data with no shader in it"""
    ZPK = b'.t3fxpack'
    blocks = []
    if d[:4] == TTCZ:
        offs = ttcz_chunks(d)
        if offs: blocks = [(0, offs)]
    elif d[:4] == TTCN:
        at = 0
        while (at := d.find(TTCZ + b'\0\0\1\0', at)) >= 0:
            offs = ttcz_chunks(d, at)
            if offs: blocks.append((at, offs)); at += offs[-1]
            else: at += 4
    out = []
    head = d[:0x400] if d[:4] == TTCN else (ttcz_inflate(d, *blocks[0], first=1) if blocks else b'')
    if ZPK not in head and not (d[:4] == TTCN and any(ZPK in ttcz_inflate(d, a, o, first=1) for a, o in blocks[:1])): return out
    for at, offs in blocks:
        data = ttcz_inflate(d, at, offs)
        if d[:4] == TTCN and CTL_MAGIC not in data: continue
        for m in re.finditer(re.escape(CTL_MAGIC), data):
            c = m.start()
            if c < 8 or c + 0x708 > len(data): continue
            nctl, n = struct.unpack_from('<I', data, c + 0x20)[0], struct.unpack_from('<I', data, c + 0x704)[0]
            if struct.unpack_from('<I', data, c - 4)[0] != nctl or c - 4 < n or c + nctl > len(data): continue
            ctl, code = data[c:c + nctl], data[c - 4 - n:c - 4]
            st = _glslc.glslc_stage(ctl, code)
            if st and not check(label, st, ctl, code): out.append((f'{label}#TTFX@{at:#x}+{c:#x}', st, ctl, code))
    return out

CPCK = b'CPCK'

def cpck_shaders(d, label):
    """CryEngine's shader cache files (.fxcb / .cfxb in Crysis 2 and 3 Remastered, Switch, Saber's port): 'CPCK', u32 version (10), u32 entry count, u32 directory offset; the directory has
    12 bytes an entry: u32 name hash, u32 size (low 24 bits; 0x80 in the top byte = compressed), u32 offset. A compressed entry is a u32 size and CryEngine's LZSS (cry_lzss). An entry holds one
    shader as a bare GLSLC record, no BNSH around it: the code area (magic 0x12345678 first, as long as the control section's +0x704) immediately before the control section (0x98761234)"""
    out = []
    if len(d) < 16: return out
    ver, n, diroff = struct.unpack_from('<3I', d, 4)
    if ver != 10 or not 16 <= diroff or diroff + 12 * n != len(d): return out   # another CPCK file with no such directory at its end (the caches' lookupdata.bin): no shaders
    for k in range(n):
        h, size, off = field(d, '<3I', diroff + 12 * k, label)
        size, packed = size & 0xffffff, size >> 31
        if off < 16 or off + size > diroff: red(f'{label}: CPCK entry {h:#010x} lies outside the data area')
        if packed and size < 4: red(f'{label}: compressed CPCK entry {h:#010x} is shorter than its 4-byte decoded size')
        e = cry_lzss(d[off + 4:off + size], field(d, '<I', off, label)[0], f'{label}#{h:08x}') if packed else d[off:off + size]
        for m in re.finditer(re.escape(CTL_MAGIC), e):
            c = m.start()
            if c + 0x708 > len(e): continue
            nctl, ncode = struct.unpack_from('<I', e, c + 0x20)[0], struct.unpack_from('<I', e, c + 0x704)[0]
            if not 0 < ncode <= c or c + nctl > len(e): continue
            ctl, code = e[c:c + nctl], e[c - ncode:c]
            st = _glslc.glslc_stage(ctl, code)
            if st and not check(label, st, ctl, code): out.append((f'{label}#CPCK{h:08x}', st, ctl, code))
    return out

ONEPACK = b'ONEPACK\0'

def fb_field(d, t, i):
    """FlatBuffers: absolute offset of field i of the table at t, None when the field is absent"""
    vt = t - struct.unpack_from('<i', d, t)[0]
    if 4 + 2 * i >= struct.unpack_from('<H', d, vt)[0]: return None
    off = struct.unpack_from('<H', d, vt + 4 + 2 * i)[0]
    return t + off if off else None

def fb_vec(d, t, i):
    """FlatBuffers: (start, count) of the vector in field i"""
    p = fb_field(d, t, i)
    if p is None: return 0, 0
    p += struct.unpack_from('<I', d, p)[0]
    return p + 4, struct.unpack_from('<I', d, p)[0]

def fb_refs(d, t, i):   # the tables / strings a vector of offsets points at
    st, n = fb_vec(d, t, i)
    return [st + 4 * k + struct.unpack_from('<I', d, st + 4 * k)[0] for k in range(n)]

def fb_root(d, at=0): return at + struct.unpack_from('<I', d, at)[0]

def idcl_jobs(files, parts=64):
    """Split IDCL shader members by decoded size. Unrelated resources are never read."""
    import idcl
    archives, jobs = [], []
    for path, rel in files:
        try:
            archives.append((path, rel, idcl.shaders(path)))
        except (OSError, ValueError) as error:
            jobs.append((path, rel, (idcl.MAGIC, None, str(error))))
    step = max(1, sum(size for _, _, entries in archives for _, _, _, size in entries) / parts)
    for path, rel, entries in archives:
        batch, size = [], 0
        for entry in entries:
            batch.append(entry)
            size += entry[3]
            if size >= step:
                jobs.append((path, rel, (idcl.MAGIC, batch)))
                batch, size = [], 0
        if batch:
            jobs.append((path, rel, (idcl.MAGIC, batch)))
    return jobs

def idcl_shaders(path, rel, entries):
    """Decode the renderer's resource members and read their GLSLC sections."""
    found = []
    with open(path, 'rb') as archive:
        for name, offset, stored, size in entries:
            label = f'/{rel}#{name}@{offset:#x}'
            archive.seek(offset)
            data = archive.read(stored)
            if len(data) != stored:
                red(f'{label}: truncated IDCL shader payload')
            if stored != size:
                data = _comp.oodle(data, size)
            if len(data) != size:
                red(f'{label}: IDCL shader payload length does not match its directory')
            if GLSLC_MAGIC in data:
                found.extend(_glslc.glslc_shaders(data, label))
    return found

def idtech_res_jobs(files, heads):
    import idtech_res

    labels = dict(files)
    indexes, archives = {}, {}
    taken = set()
    for path, _ in files:
        if heads[path][:4] != idtech_res.MAGIC:
            continue
        stem, ext = os.path.splitext(path)
        if ext == '.index' and stem + '.resources' in labels:
            indexes.setdefault(stem, {})[0] = path
            archives.setdefault(stem, {})[0] = stem + '.resources'
        elif ext in ('.pindex', '.patch'):
            numbered = re.fullmatch(r'(.*)_([0-9]{3})', stem)
            base, number = (numbered[1], int(numbered[2])) if numbered else (stem, 1)
            if not number:
                continue
            table = indexes if ext == '.pindex' else archives
            table.setdefault(base, {})[number] = path

    jobs = []
    for stem, versions in sorted(indexes.items()):
        if 0 not in versions:
            continue
        paths = archives[stem]
        taken.update(versions.values())
        taken.update(paths.values())
        index = versions[max(versions)]
        entries = collections.defaultdict(list)
        try:
            for patch, *entry in idtech_res.shader_entries(index):
                if patch not in paths or heads[paths[patch]][:4] != idtech_res.MAGIC:
                    raise ValueError(f'RES shader references missing or invalid archive {patch}')
                entries[patch].append(entry)
        except (OSError, ValueError, struct.error) as error:
            jobs.append((index, labels[index], (idtech_res.MAGIC, None, str(error))))
            continue
        for patch, members in sorted(entries.items()):
            path = paths[patch]
            members.sort(key=lambda entry: entry[1])  # read each patch in file order
            jobs.append((path, labels[path], (idtech_res.MAGIC, members)))
    return jobs, taken

def idtech_res_shaders(path, rel, entries):
    from idtech_res import read_shader

    found = []
    with open(path, 'rb') as archive:
        for name, offset, stored, size in entries:
            label = f'/{rel}#{name}@{offset:#x}'
            try:
                data = read_shader(archive, offset, stored, size)
            except (ValueError, zlib.error) as error:
                red(f'{label}: {error}')
            found.extend(_glslc.glslc_shaders(data, label))
    return found

NSGZ = b'NSGZ    '

def nsgz_shaders(d, label, budget=None, offsets=None):
    """Fenrir's HSPK packages and main embed NSGZ records: eight magic bytes, a u64 compressed length, then one gzip stream holding a BNSH.
    Inside an HSPK container every magic is a record and malformed headers fail loudly; in other blobs (such as main) a magic whose length does not fit or whose payload does
    not open with a gzip header is a literal string and is skipped, while matching gzip records are validated strictly. When nested inside an archive, budget is scan_blob's
    shared expansion budget left[1]; at top level, allow up to max(NSGZ_MAX, 256 * len(d)) decoded bytes."""
    strict = d[:4] == b'HSPK'
    out, pos, skip = [], 0, 0
    limit = max(_comp.NSGZ_MAX, 256 * len(d)) if budget is None else budget[0]
    it = iter(offsets) if offsets is not None else None
    while (pos := next(it, -1) if it is not None else d.find(NSGZ, pos)) >= 0:
        if pos < skip: continue
        where = f'{label}#NSGZ@{pos:#x}'
        if pos + 16 > len(d):
            if strict: field(d, '<Q', pos + 8, where)
            break
        size = struct.unpack_from('<Q', d, pos + 8)[0]
        start, end = pos + 16, pos + 16 + size
        if end > len(d):
            if strict: red(f'{where}: compressed data runs past the package')
            pos += len(NSGZ); continue
        if not strict and (size < 20 or d[start:start + 3] != b'\x1f\x8b\x08'):
            pos += len(NSGZ); continue
        stream = zlib.decompressobj(31)
        try: member = stream.decompress(d[start:end], limit + 1)
        except zlib.error as e: red(f'{where}: invalid gzip stream ({e})')
        limit -= len(member)
        if budget is not None: budget[0] = limit
        if limit < 0: red(f'{where}: decoded shaders exceed the expansion budget')
        if not stream.eof or stream.unused_data: red(f'{where}: gzip stream does not match its record length')
        if member[:8] != b'BNSH\0\0\0\0': red(f'{where}: decoded record is not BNSH')
        if field(member, '<I', 0x1c, where)[0] != len(member): red(f'{where}: BNSH length does not match the decoded record')
        out.extend(bnsh_shaders(member, 0, where))
        skip = pos = end
    return out

VFS2 = b'VFS2'

VFS2_MAX = 16 << 20   # single GLSLC output upper bound; keeps corrupt/fuzz length prefixes within fuzzlib's allocation cap

_VFS2_INV = bytes(range(255, -1, -1))

def vfs_pack(data, mode, label):
    """VFS3 PACK assets use a length prefix and a zstd 0.4 frame, predating the standard format."""
    if mode == 0: return bytes(data)
    if mode != 3 or data[4:8] != b'\x24\xb5\x2f\xfd':
        red(f'{label}: unsupported VFS pack encoding {mode}')
    size, = field(data, '<I', 0, label)
    if not 0 < size <= 128 << 20: red(f'{label}: invalid VFS pack length {size}')
    import ctypes
    import ctypes.util
    try:
        lib = ctypes.CDLL(ctypes.util.find_library('zstd') or 'libzstd.dylib')
        decode = lib.ZSTDv04_decompress
    except (OSError, AttributeError):
        red(f'{label}: requires libzstd with legacy v0.4 support (brew install zstd)')
    decode.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t)
    decode.restype = ctypes.c_size_t
    out = bytearray(size)
    if decode(ctypes.byref(ctypes.c_char.from_buffer(out)), size, bytes(data[4:]), len(data) - 4) != size:
        red(f'{label}: failed to decode {size} bytes of zstd v0.4')
    return out

def vfs2_shaders(d, label):
    """Cornfox & Bros. VFS2 archive (Oceanhorn: Monster of Uncharted Seas data.vfs): 'VFS2', u32 ndir, ndir × 20-byte directory records ({hash, idx, parent, first_sub, first_file}),
    u32 nfile, nfile × 24-byte file records ({hash, idx, flags, dir_idx, offset, stored_size}), u32 names_off (0 = omitted), then payload data from data_start (data_start + offset).
    Optional tail at names_off: u32 nfile + length-prefixed UTF-8 file names, u32 ndir + directory names. Per-file mode (flags & 7): 0 raw, 1 bitwise-NOT (^ 0xff),
    2 u32 inflated length + zlib stream. Every indexed entry's bounds and encoding are validated; entries whose payload opens with GLSLC_MAGIC are decoded and read by glslc_shaders."""
    # Early VFS3 adds a payload alignment before the VFS2 directory table.
    v3 = d[:4] == b'VFS3'
    start = 8 if v3 else 4
    if len(d) < start + 12 or (not v3 and d[:4] != VFS2): red(f'{label}: truncated VFS2 header ({len(d)} bytes)')
    with memoryview(d) as mv:
        align = field(mv, '<I', 4, label)[0] if v3 else 1
        if align not in (1, 16, 32): red(f'{label}: invalid VFS alignment {align}')
        ndir, = field(mv, '<I', start, f'{label} VFS2 header')
        if ndir > (len(mv) - start - 12) // 20: red(f'{label}: VFS2 directory table ({ndir} entries) lies outside the {len(mv):#x} bytes there are')
        file_count_at = start + 4 + ndir * 20
        nfile, = field(mv, '<I', file_count_at, f'{label} VFS2 file count')
        file_off = file_count_at + 4
        if nfile > (len(mv) - file_off - 4) // 24: red(f'{label}: VFS2 file table ({nfile} entries) lies outside the {len(mv):#x} bytes there are')
        # Both VFS3 layouts use 16-byte alignment. Identify 40-byte records by the
        # 64-bit pointer after them and the matching count at the name table.
        wide_at = file_off + nfile * 40
        wide = False
        if v3 and wide_at + 8 <= len(mv):
            ptr, = struct.unpack_from('<Q', mv, wide_at)
            wide = wide_at + 8 <= ptr <= len(mv) - 4 and struct.unpack_from('<I', mv, ptr)[0] == nfile
        names_off_at = wide_at if wide else file_off + nfile * 24
        names_off, = field(mv, '<Q' if wide else '<I', names_off_at, f'{label} VFS name table offset')
        data_start = (names_off_at + (8 if wide else 4) + align - 1) & -align
        data_end = names_off if names_off else len(mv)
        if names_off and not data_start <= names_off <= len(mv):
            red(f'{label}: VFS2 name table offset {names_off:#x} lies outside [{data_start:#x}, {len(mv):#x}]')
        parents = [struct.unpack_from('<i', mv, start + 4 + i * 20 + 8)[0] for i in range(ndir)]
        for i, p in enumerate(parents):
            if p < -1 or p >= ndir: red(f'{label}: VFS2 directory {i} has out-of-range parent {p}')
        fnames, dnames = None, None
        if names_off:
            tpos = names_off
            nf, = field(mv, '<I', tpos, f'{label} VFS2 file name count'); tpos += 4
            if nf != nfile: red(f'{label}: VFS2 file name count {nf} does not match file count {nfile}')
            fnames = []
            for i in range(nf):
                ln, = field(mv, '<I', tpos, f'{label} VFS2 file name #{i} length'); tpos += 4
                if ln > len(mv) - tpos: red(f'{label}: VFS2 file name #{i} ({ln:#x} bytes at {tpos:#x}) lies outside the {len(mv):#x} bytes there are')
                fnames.append(bytes(mv[tpos:tpos + ln]).decode('utf-8', 'replace')); tpos += ln
            nd, = field(mv, '<I', tpos, f'{label} VFS2 directory name count'); tpos += 4
            if nd != ndir: red(f'{label}: VFS2 directory name count {nd} does not match directory count {ndir}')
            dnames = []
            for i in range(nd):
                ln, = field(mv, '<I', tpos, f'{label} VFS2 directory name #{i} length'); tpos += 4
                if ln > len(mv) - tpos: red(f'{label}: VFS2 directory name #{i} ({ln:#x} bytes at {tpos:#x}) lies outside the {len(mv):#x} bytes there are')
                dnames.append(bytes(mv[tpos:tpos + ln]).decode('utf-8', 'replace')); tpos += ln
        dir_cache = {}
        def dir_path(idx, names):
            if idx in dir_cache: return dir_cache[idx]
            parts, cur, seen = [], idx, set()
            while cur >= 0:
                if cur in seen: red(f'{label}: VFS2 directory parent cycle at {cur}')
                seen.add(cur)
                if names[cur]: parts.append(names[cur])
                cur = parents[cur]
            res = '/'.join(reversed(parts))
            dir_cache[idx] = res
            return res
        found = []
        data_span = data_end - data_start
        for i, record in enumerate(struct.iter_unpack('<QQQ4I' if wide else '<6I', mv[file_off:names_off_at])):
            if wide: off, sz, raw, _, _, flg, dir_idx = record
            else: _, _, flg, dir_idx, off, sz = record
            if ndir and dir_idx >= ndir: red(f'{label}: VFS2 entry #{i} names directory {dir_idx} of {ndir}')
            if fnames is not None and dnames is not None:
                dn = dir_path(dir_idx, dnames) if ndir else ''
                where = f'{dn}/{fnames[i]}' if dn else fnames[i]
            else:
                where = f'#{i}'
            if off > data_span or sz > data_span - off:
                red(f'{label}: VFS2 entry {where} ({sz:#x} bytes at {off:#x}) lies outside the {data_span:#x}-byte data section')
            at, mode = data_start + off, flg & 7
            if wide:
                if not where.lower().endswith(('.vs', '.ps', '.gs', '.cs', '.cache')): continue
                if not 0 < raw <= 128 << 20: red(f'{label}/{where}: invalid VFS3 decoded length {raw}')
                if mode == 0 and sz == raw:
                    body = bytes(mv[at:at + sz])
                elif mode == 3:
                    with mv[at:at + sz] as frame:
                        try: body = zstd_block(frame, raw)
                        except zstd_mod().ZstdError as e: red(f'{label}/{where}: invalid VFS3 zstd frame ({e})')
                else: red(f'{label}/{where}: invalid VFS3 encoding {mode} or stored length {sz}')
                found.extend(_glslc.glslc_shaders(body, f'{label}/{where}'))
                continue
            if v3:
                if not where.endswith('.pac'): continue
                body = vfs_pack(mv[at:at + sz], mode, f'{label}/{where}')
                found.extend(_glslc.glslc_shaders(body, f'{label}/{where}', need=False))
                continue
            if mode == 0:
                if sz < 0x48 or mv[at:at + 4] != GLSLC_MAGIC: continue
                body = bytes(mv[at:at + sz])
            elif mode == 1:
                if sz < 0x48 or bytes(mv[at:at + 4]).translate(_VFS2_INV) != GLSLC_MAGIC: continue
                body = bytes(mv[at:at + sz]).translate(_VFS2_INV)
            elif mode == 2:
                if sz < 6: red(f'{label}: VFS2 compressed entry {where} is shorter than its 4-byte length and zlib header ({sz} bytes)')
                ulen, = struct.unpack_from('<I', mv, at)
                try: head = zlib.decompressobj().decompress(mv[at + 4:at + min(sz, 4 + 4096)], 4)
                except zlib.error as e: red(f'{label}: VFS2 entry {where} has an invalid zlib stream: {e}')
                if head != GLSLC_MAGIC: continue
                if not 0x760 < ulen <= VFS2_MAX:
                    red(f'{label}: VFS2 shader entry {where} declares {ulen:#x} inflated bytes (outside (0x760, {VFS2_MAX:#x}])')
                z = zlib.decompressobj()
                try: body = z.decompress(mv[at + 4:at + sz], ulen + 1)
                except zlib.error as e: red(f'{label}: VFS2 shader entry {where} failed to inflate: {e}')
                if not z.eof or z.unused_data or len(body) != ulen:
                    red(f'{label}: VFS2 shader entry {where} inflated to {len(body)} bytes (expected {ulen}, eof={z.eof}, trailing={len(z.unused_data)})')
            else:
                red(f'{label}: VFS2 entry {where} uses unsupported encoding mode {mode} (flags {flg:#x})')
            found.extend(_glslc.glslc_shaders(body, f'{label}/{where}', need=True))
    return found

PAK2 = b'PAK2\x01\0\x01\0'

PAK2_ENTRY = struct.Struct('<Q4IQ')

PAK2_SHADER_MAX = 16 << 20

def gdat_shaders(d, label):
    """GxArchivedFile: little-endian offset/size pairs. Shader packages (spk) and
    individual vertex/pixel binaries (vsb/psb) wrap NVN records in a big-endian
    ZLIB envelope. The same archive also stores whole GLSLC outputs."""
    count = struct.unpack_from('<I', d, 4)[0]
    end = 8 + count * 8
    if end > len(d): red(f'{label}: truncated GDAT index')
    found = []
    for i in range(count):
        off, size = struct.unpack_from('<II', d, 8 + 8 * i)
        where = f'{label}#GDAT@{off:#x}'
        if off < end or off + size > len(d): red(f'{where}: invalid GDAT entry range')
        end = off + size
        if size < 4: continue
        magic = d[off:off + 4]
        if magic == GLSLC_MAGIC:
            found.extend(_glslc.glslc_shaders(d[off:end], where))
        elif magic in (b'\0kps', b'\0bsv', b'\0bsp'):
            if size < 144 or d[off + 128:off + 132] != b'BILZ': red(f'{where}: missing shader compression header')
            decoded, stored = struct.unpack_from('>II', d, off + 132)
            if stored > size - 144 or decoded > 128 << 20: red(f'{where}: invalid shader package size')
            body = inflate_exact(d, off + 144, stored, decoded, where)
            found.extend(contiguous_shaders(body, where, 'RAW'))
    return found

def pak2_resource_head(d, offset, size, compressed, label):
    end = offset + size
    if not compressed: return d[offset:min(end, offset + 0x24)]
    stream, head = zlib.decompressobj(), b''
    try:
        for pos in range(offset, end, 256):
            head += stream.decompress(d[pos:min(pos + 256, end)], 0x24 - len(head))
            if len(head) == 0x24 or stream.eof: break
    except zlib.error as e: red(f'{label}: invalid zlib entry ({e})')
    return head

def pak2_shaders(d, label):
    """Super Evil Megacorp PAK2 v1.1: a tail index has 32-byte rows with a hash, offset, stored/aligned/decoded sizes and a compression tag (high byte).
    Shader entries are RSC0 resources: stored and decoded payload sizes at +4/+8, zlib flag at +0xc, payload at +0x20. Each decoded shader is one whole GLSLC output.
    Splintered Fate's overhead.pak2 compresses both the entry and its RSC0 payload. Read only the resource header for unrelated assets."""
    if len(d) < 0x28: red(f'{label}: truncated PAK2 header')
    major, minor, count, index = struct.unpack_from('<HHQQ', d, 4)
    if (major, minor) != (1, 1): red(f'{label}: unsupported PAK2 version {major}.{minor}')
    if not 0x28 <= index <= len(d) or len(d) - index != count * PAK2_ENTRY.size:
        red(f'{label}: PAK2 index does not fit the archive')
    found, previous_end = [], 0x28
    for row in range(count):
        _, off, stored, padded, decoded, mode = PAK2_ENTRY.unpack_from(d, index + row * PAK2_ENTRY.size)
        where = f'{label}#RSC0@{off:#x}'
        if off < previous_end or padded != ((stored + 15) & ~15) or off + padded > index:
            red(f'{where}: invalid PAK2 entry range')
        previous_end = off + padded
        if mode not in (0, 1 << 56) or (not mode and stored != decoded):
            red(f'{where}: invalid PAK2 entry encoding {mode:#x}')
        head = pak2_resource_head(d, off, stored, bool(mode), where)
        if head[:4] != b'RSC0': continue
        stored_body, decoded_body, flags = field(head, '<III', 4, where)
        compressed_body = bool(flags & 1)
        if not compressed_body and head[0x20:] != GLSLC_MAGIC: continue
        if decoded != 0x20 + stored_body or (not compressed_body and stored_body != decoded_body):
            red(f'{where}: RSC0 payload does not fit its entry')
        if max(stored, decoded, decoded_body) > PAK2_SHADER_MAX:
            red(f'{where}: shader resource exceeds {PAK2_SHADER_MAX:#x} bytes')
        resource = inflate_exact(d, off, stored, decoded, where) if mode else d[off:off + stored]
        body = inflate_exact(resource, 0x20, stored_body, decoded_body, where) if compressed_body else resource[0x20:]
        if body[:4] != GLSLC_MAGIC: continue
        if len(body) < 0x48 or glslc_layout(body, 0)[0] != len(body):
            red(f'{where}: GLSLC output does not fill the RSC0 payload')
        found.extend(_glslc.glslc_shaders(body, where, offsets=(0,)))
    return found

BND2 = b'bnd2'

BND2_LAYOUTS = {2: (3, 0x40), 3: (4, 0x50)}   # version → (blocks per resource, entry size): 2 in Burnout Paradise Remastered, 3 in Need for Speed: Hot Pursuit Remastered

def bnd2_resources(d, label):
    """The resources of a Criterion Bundle 2 ('bnd2'; version 2 in Burnout Paradise Remastered, 3 in Need for Speed: Hot Pursuit Remastered): → [(resource ID, type, block, data)].
    The version sets the number of blocks a resource has, B (BND2_LAYOUTS: 3 or 4), and every offset after the first array follows from it.
    Header: +0x04 version, +0x08 platform, +0x10 entry count, +0x14 entry table offset, +0x18 B block data offsets (u32), then the flags (bit 0: resources zlib-compressed).
    An entry (0x40 bytes in v2, 0x50 in v3): +0x00 resource ID u64, +0x08 import hash u64, +0x10 B uncompressed sizes, then B sizes on disk (each with the alignment in the top
    nibble), then B offsets (from that block's data offset), then import offset, type ID, import count u16, flags u8, stream index u8.
    Block 0 is main memory, block 1 graphics memory. Hot Pursuit Remastered's SHADERS.BNDL keeps one whole GLSLC output in block 1 of each type 0x8 resource (2,112)"""
    ver, _, _, cnt, eoff = field(d, '<5I', 4, f'{label}: bnd2 header')
    blocks, entry = BND2_LAYOUTS.get(ver, (0, 0))
    table_end = eoff + cnt * entry
    if not blocks or eoff < 0x30 or table_end > len(d): red(f'{label}: bnd2 version {ver} with {cnt} entries at {eoff:#x} is not a layout this reader knows')
    *datoff, flags = field(d, f'<{blocks + 1}I', 0x18, f'{label}: bnd2 header')
    out = []
    for i in range(cnt):
        e = eoff + i * entry
        rid, = struct.unpack_from('<Q', d, e); typ, = struct.unpack_from('<I', d, e + 0x14 + 12 * blocks)
        unpacked, sizes, offs = (struct.unpack_from(f'<{blocks}I', d, e + 0x10 + 4 * blocks * a) for a in range(3))
        for k in range(blocks):
            n = sizes[k] & 0x0FFFFFFF; expected = unpacked[k] & 0x0FFFFFFF
            where = f'{label}: bnd2 resource {rid:016x} block {k}'
            if not n:
                if expected: red(f'{where}: declares {expected} bytes and has none stored')
                continue
            start = datoff[k] + offs[k]
            if start < table_end: red(f'{where}: its data at {start:#x} starts inside the resource table')
            raw = span(d, start, n, where)
            if flags & 1:
                dec = zlib.decompressobj()
                try: raw = dec.decompress(raw, expected + 1)
                except zlib.error as e: red(f'{where}: damaged zlib stream ({e})')
                if not dec.eof or len(raw) != expected: red(f'{where}: incomplete zlib stream or decompressed size differs from declared size {expected}')
            elif len(raw) != expected: red(f'{where}: stored size differs from declared size {expected}')
            out.append((rid, typ, k, raw))
    return out

def bnd2_shaders(d, label):
    """GLSLC outputs in the resources of a Criterion Bundle 2 (bnd2_resources), each resource block scanned with glslc_shaders. Bundles without shaders (tracks, vehicles, UI) cost one
    inflate of each resource; the outputs' magic decides, not the resource type, whose numbering is per game"""
    found = []
    for rid, typ, k, r in bnd2_resources(d, label):
        if b'\x91\x68\x86\x19' in r: found += _glslc.glslc_shaders(r, f'{label}/{rid:016x}.{typ:x}.{k}', need=False)
    return found

HEAPS_CACHE = 'shaders.cache.nx'

def heaps_pak_files(f):
    """The files of a Heaps PAK archive, open at +0 → [(path, offset in the archive, size)], or None when it is not one (other engines' .pak files share the magic's first bytes).
    'PAK', a version byte, i32 header size (it counts these bytes, and the file data starts there), i32 data size; version 1 then holds a 64-character hash. The root entry follows, then 'DATA'.
    An entry: u8 name length, name, u8 flags; a folder (bit 0) has i32 child count and its children, a file has its position in the data (f64 with bit 1, else i32), i32 size, i32 checksum"""
    head = f.read(12)
    if len(head) < 12 or head[:3] != b'PAK' or head[3] > 1: return None
    size, dsize = struct.unpack_from('<ii', head, 4)
    if not 12 < size <= 1 << 28 or dsize < 0: return None
    h = f.read(size - 12); out = []
    def entry(p, path):
        n = h[p]; name = h[p + 1:p + 1 + n].decode('utf-8'); fl = h[p + 1 + n]; p += n + 2
        path = f'{path}/{name}' if name else path
        if fl & 1:
            cnt, = struct.unpack_from('<i', h, p); p += 4
            for _ in range(cnt): p = entry(p, path)
            return p
        pos = struct.unpack_from('<d', h, p)[0] if fl & 2 else struct.unpack_from('<i', h, p)[0]; p += 8 if fl & 2 else 4
        n, _ = struct.unpack_from('<iI', h, p)
        out.append((path, size + int(pos), n))
        return p + 8
    try: end = entry(64 if head[3] else 0, '')
    except (IndexError, struct.error, UnicodeDecodeError, RecursionError): return None
    return out if h[end:end + 4] == b'DATA' else None

def heaps_shaders(d, label):
    """Heaps' hxsl.CacheFile for the Switch (Dead Cells' shaders.cache.nx): a table of programs, then each stage's GLSL; a GLSL that was compiled ends with a comment holding the base64 of its
    GLSLC output, //BIN=<base64>#. Dead Cells: 1,222 of its 1,271 sources have one, the others are vertex shaders the outputs already hold, since an output is the whole program"""
    found = []
    for m in re.finditer(rb'//BIN=([A-Za-z0-9+/]+={0,2})#', d):
        found += _glslc.glslc_shaders(base64.b64decode(m[1]), f'{label}@{m.start():#x}', need=False)
    if not found: red(f'{label}: no GLSLC output in //BIN= comments')
    return found

HVP6 = b'\0\0\x06\0\0\0\0\0'

HVP_HEADER = struct.Struct('<8sIII')

HVP_ENTRY = struct.Struct('<7I')

def hvp_shaders(path, label):
    """Read the .zfx effects in a Godot HVP archive. Switch effects store the NVN code area immediately before its control section."""
    from forge import lzo1x

    found = []
    with open(path, 'rb') as f:
        end = f.seek(0, os.SEEK_END)
        f.seek(0)
        _, count, _, name_size = HVP_HEADER.unpack(f.read(HVP_HEADER.size))
        index_end = HVP_HEADER.size + name_size + count * HVP_ENTRY.size
        if index_end > end:
            red(f'{label}: HVP index runs past the archive')
        names = f.read(name_size)
        index = f.read(count * HVP_ENTRY.size)
        for _, flags, _, size, name_at, offset, stored in HVP_ENTRY.iter_unpack(index):
            if flags == 4:
                continue
            name_end = names.find(b'\0', name_at)
            if name_end < 0:
                red(f'{label}: invalid HVP name offset {name_at:#x}')
            name = names[name_at:name_end]
            if not name.endswith(b'.zfx'):
                continue
            where = f'{label}#HVP@{offset:#x}/{name.decode("utf-8")}'
            if not (index_end <= offset and 0 < stored <= end - offset and 0 < size < 1 << 28):
                red(f'{where}: invalid HVP effect size or location')
            f.seek(offset)
            body = f.read(stored)
            if flags == 1:
                body = lzo1x(body, size)
            if flags not in (0, 1) or len(body) != size or body[4:8] != b'SERZ':
                red(f'{where}: invalid HVP effect encoding')
            for match in re.finditer(re.escape(CTL_MAGIC), body):
                c = match.start()
                if c + 0x760 > len(body):
                    continue
                code_size, = struct.unpack_from('<I', body, c + 0x704)
                k = c - code_size
                if k < 8 or body[k:k + 4] != GFX_MAGIC:
                    continue
                lengths = struct.unpack_from('<II', body, k - 8)
                control_size, = struct.unpack_from('<I', body, c + 0x20)
                if lengths != (code_size, control_size) or not 0x760 <= control_size <= len(body) - c:
                    red(f'{where}: invalid NVN stage lengths at {k:#x}')
                ctl, code = body[c:c + lengths[1]], body[k:c]
                stage = _glslc.glslc_stage(ctl, code)
                why = check(where, stage, ctl, code) if stage else 'unknown NVN stage'
                if why:
                    red(f'{where}: {why}')
                found.append((f'{where}@{k:#x}', stage, ctl, code))
    return found

GODOT_PCK3 = b'GDPC\x03\0\0\0'

GODOT_NVN_VARIANT = b'GRSC\x02\0\0\0NVNC\x02\0\0\0'

def godot_cache_shaders(data, label):
    """Read GDSC v4 variants and pair NVN stages by their specialization key inside each variant."""
    if data[:8] != b'GDSC\x04\0\0\0':
        red(f'{label}: expected a GDSC v4 shader cache')
    count, = field(data, '<I', 8, label)
    at = 12
    for variant in range(count):
        size, = field(data, '<I', at, label)
        body = span(data, at + 4, size, label)
        at += 4 + size
        if not body:   # disabled variant
            continue
        if not body.startswith(GODOT_NVN_VARIANT):
            red(f'{label}: variant {variant} has an unsupported shader binary')
        end = len(GODOT_NVN_VARIANT)
        for match in re.finditer(re.escape(ZSTD_MAGIC), body):
            offset = match.start()
            if offset & 3 or offset < end + 16:
                continue
            key, stored, compression, raw = struct.unpack_from('<4I', body, offset - 16)
            if compression != 1 or not 0 < stored <= len(body) - offset or not 0 < raw <= 16 << 20:
                continue
            end = offset + stored
            shader = zstd_block(body[offset:end], raw)
            if shader.startswith(GLSLC_MAGIC):   # the cache also stores the intermediate SPIR-V
                where = f'{label}#GLSLC@{variant}.{key:08x}#var'
                for _, stage, ctl, code in _glslc.glslc_shaders(shader, where):
                    yield where, stage, ctl, code
    if at != len(data):
        red(f'{label}: unexpected data after the last shader variant')

def godot_pck_shaders(path, label):
    """Read only shader cache members from a standalone Godot PCK v3 with an unencrypted index."""
    found = []
    with open(path, 'rb') as f:
        end = f.seek(0, os.SEEK_END)
        f.seek(0)
        head = f.read(40)
        flags, base, index = field(head, '<IQQ', 20, label)
        if flags != 2:
            red(f'{label}: unsupported Godot PCK v3 flags {flags:#x}')
        if not len(head) <= base <= index <= end - 4:
            red(f'{label}: invalid Godot PCK index or data offset')
        f.seek(index)
        count, = field(f.read(4), '<I', 0, label)
        if count > (end - f.tell()) // 40:
            red(f'{label}: Godot PCK directory count exceeds file bounds')
        caches = []
        for _ in range(count):
            length, = field(f.read(4), '<I', 0, label)
            if not 0 < length <= end - f.tell() - 36:
                red(f'{label}: invalid Godot PCK path length')
            name = f.read(length).rstrip(b'\0')
            offset, size, entry_flags = field(f.read(36), '<QQ16xI', 0, label)
            if name.endswith(b'.nvn.cache') and name.startswith((b'.godot/shader_cache/', b'res://.godot/shader_cache/')):
                if entry_flags or not 0 < size <= index - base - offset:
                    red(f'{label}: invalid Godot PCK shader cache member {name!r}')
                caches.append((name.removeprefix(b'res://').decode('utf-8'), offset, size))
        for name, offset, size in caches:
            f.seek(base + offset)
            found.extend(godot_cache_shaders(f.read(size), f'{label}/{name}'))
    return found

def shadercache_nx_framing(d):
    """The block framing of a RomFS shadercache.nx / startupshadercache.nx, or None when the file is not one. Two exist: version 13's blocks are
    {u32 stored length, one zlib stream} (BioShock Remastered), version 28's are {u32 stored length, u32 raw length, one zlib stream} (BioShock 2 Remastered;
    its raw length varies: 32 KiB in shadercache.nx, 30,178 B in startupshadercache.nx). The table is walked without inflating it: every stored length in range
    (and raw length in range for v28), every block starting with a valid RFC 1950 zlib header, and the last block ending exactly at the file's end. Returns the
    bytes before each block's stream (4 or 8)"""
    if len(d) < 16: return None
    ver, count = struct.unpack_from('<II', d, 0)
    if not 1 <= ver <= 0x100 or not 1 <= count <= 1 << 20: return None
    for word in (4, 8):
        at, ok = 8, True
        for _ in range(count):
            if at + word > len(d): ok = False; break
            stored, = struct.unpack_from('<I', d, at)
            if word == 8:
                raw, = struct.unpack_from('<I', d, at + 4)
                if not 1 <= raw <= 1 << 24: ok = False; break
            body = at + word
            if stored < 8 or body + stored > len(d) or not _zlib_header(d, body): ok = False; break
            at = body + stored
        if ok and at == len(d): return word
    return None

def is_shadercache_nx(d): return shadercache_nx_framing(d) is not None

def shadercache_nx(d, label, need=True):
    """The NVN graphics programs of shadercache.nx / startupshadercache.nx (Blind Squirrel's Unreal Engine 3 Switch ports: BioShock Remastered v13, 5,557 zlib blocks
    joining to 182,079,141 bytes / 20,419 distinct keys; BioShock 2 Remastered v28, 20,376 keys across shadercache.nx and startupshadercache.nx). Records are
    {16-byte header: u32 control length, u32 code length, u32, u32}, code area, control section, and cross block boundaries (2,622 in BioShock Remastered), so blocks
    are joined before scanning. The header's control length is the record's own (0x880..0x970, including per-record descriptors past 0x880), while NVN's control section
    declares 0x880 at +0x20 and that is what the host hashes. A candidate control magic is accepted only when the header's code length matches, the code area starts with
    GFX_MAGIC, and check() passes. When need=False (generic dispatch in scan_file_in), a valid chunked-zlib file with no NVN records returns [] instead of failing red"""
    ver, count = field(d, '<II', 0, label)
    word = shadercache_nx_framing(d)
    if word is None: red(f'{label}: {ver} version, {count} blocks that do not fill the file')
    parts, at = [], 8
    for i in range(count):
        where = f'{label}: block {i} at {at:#x}'
        stored, = field(d, '<I', at, where)
        raw = field(d, '<I', at + 4, where)[0] if word == 8 else None
        body = span(d, at + word, stored, where)
        if not _zlib_header(body, 0): red(f'{where}: {stored} stored bytes that are not a zlib stream')
        try: part = zlib.decompress(body)
        except zlib.error as e: red(f'{where}: invalid zlib stream ({e})')
        if raw is not None and len(part) != raw: red(f'{where}: decompresses to {len(part)} bytes, its header says {raw}')
        parts.append(part); at += word + stored
    if at != len(d): red(f'{label}: {count} blocks end at {at:#x}, the file is {len(d):#x} bytes')
    s = b''.join(parts)
    out, off = [], 0
    while (c := s.find(CTL_MAGIC, off)) >= 0:
        off = c + 4
        if c + 0x708 > len(s): break
        n, = struct.unpack_from('<I', s, c + 0x704)
        start = c - n
        if n < 0x40 or start < 16: continue
        nctl, ncode = struct.unpack_from('<II', s, start - 16)
        if ncode != n or not 0x880 <= nctl <= 0x1000 or c + 0x880 > len(s): continue   # a control magic in code or descriptor bytes, not a record
        code, ctl = s[start:c], s[c:c + 0x880]
        if code[:4] != GFX_MAGIC: continue
        st = sph_stage(code)
        if st is None or st == 'cs': red(f'{label}#NXBLK@0x{c:x}: stage {st} with a graphics code area')
        why = check(label, st, ctl, code)
        if why: red(f'{label}#NXBLK@0x{c:x}: {why}')
        out.append((f'{label}#NXBLK@0x{c:x}', st, ctl, code))
    if not out and need: red(f'{label}: {ver} version, {count} blocks, no NVN record')
    return out

BSA105 = b'BSA\0i\0\0\0'

FXP_RECORD = 0x11223344

def fxp_shaders(d, label):
    """Creation Engine Switch shader packs. Groups have one compute count, or vertex and pixel counts followed by each stage's records in order.
    Each record starts with a marker, body length and permutation key, followed by stage-specific metadata and a body with control/code offsets and lengths.
    Switch 2 keeps the same record framing with an NVN2 control section instead of the longer NVN1 section."""
    out, at = [], 0
    while at < len(d):
        count, next_word = field(d, '<II', at, label)
        if next_word == FXP_RECORD:
            stages = (('cs', count, 0x30),)
            at += 4
        else:
            stages = (('vs', count, 0x28), ('ps', next_word, 0x50))
            at += 8
        for stage, count, header in stages:
            for _ in range(count):
                where = f'{label}#FXP@{at:#x}'
                magic, length = field(d, '<II', at, where)
                if magic != FXP_RECORD: red(f'{where}: invalid shader record marker')
                body = span(d, at + header, length, where)
                co, cn, ko, kn = field(body, '<4I', 0, where)
                if co != 16 or ko != co + cn or not kn or ko + kn != len(body):
                    red(f'{where}: inconsistent control and code ranges')
                ctl, code = body[co:ko], body[ko:]
                nvn2 = nvn2_ctl(ctl)
                if not nvn2 and cn < 0x760:
                    red(f'{where}: NVN1 control section is too short')
                length_at = 0x30 if nvn2 else 0x20
                if field(ctl, '<I', length_at, where)[0] != cn or _glslc.glslc_stage(ctl, code) != stage:
                    red(f'{where}: control length or stage disagrees with the record')
                if why := check(where, stage, ctl, code): red(f'{where}: {why}')
                out.append((where, stage, ctl, code))
                at += header + length
    if not out: red(f'{label}: no shader records')
    return out

def bsa_shaders(path, label):
    """BSA v105 stores directory offsets biased by the size of the filename table. Read metadata first so meshes, textures and audio need no scan."""
    with open(path, 'rb') as f:
        _, _, index, flags, ndirs, nfiles, dirs_size, names_size, _ = field(f.read(36), '<4s8I', 0, label)
        if flags & 3 != 3: return []   # no directory or file names to identify the shader members
        size = f.seek(0, 2)
        dirs_end = index + 24 * ndirs
        names_at = dirs_end + ndirs + dirs_size + 16 * nfiles
        if index < 36 or names_at + names_size > size: red(f'{label}: BSA index outside the archive')
        f.seek(index)
        index_data = f.read(names_at + names_size - index)
        # The declared filename table can include zero padding after its last name.
        *names, padding = index_data[names_at - index:].split(b'\0', nfiles)
        if len(names) != nfiles or not all(names) or padding.strip(b'\0'):
            red(f'{label}: invalid BSA filename table')
        files, out = 0, []
        for _, count, offset in struct.iter_unpack('<QI4xQ', index_data[:dirs_end - index]):
            folder = offset - names_size - index
            if folder < dirs_end - index or folder >= names_at - index:
                red(f'{label}: BSA directory outside the folder table')
            records = folder + 1 + index_data[folder]
            if records + 16 * count > names_at - index or files + count > nfiles:
                red(f'{label}: BSA file records outside the index')
            for i, name in enumerate(names[files:files + count]):
                if not name.lower().endswith(b'.fxp'): continue
                stored, at = field(index_data, '<II', records + 16 * i + 8, label)
                compressed = bool(stored & (1 << 30)) != bool(flags & 4)
                stored &= (1 << 30) - 1
                where = f'{label}/{name.decode("utf-8", "replace")}'
                if at < names_at + names_size or not 0 < stored <= size - at:
                    red(f'{where}: BSA member outside the archive')
                f.seek(at)
                body = f.read(stored)
                if flags & 0x100: body = span(body, 1 + body[0], len(body) - 1 - body[0], where)
                if compressed:
                    import lz4.frame
                    raw, = field(body, '<I', 0, where)
                    z = lz4.frame.LZ4FrameDecompressor()
                    body = z.decompress(body[4:], max_length=raw + 1)
                    if len(body) != raw or not z.eof or z.unused_data: red(f'{where}: invalid BSA LZ4 member')
                out.extend(fxp_shaders(body, where))
            files += count
        if files != nfiles: red(f'{label}: BSA folder counts do not match the filename table')
        return out

PPKG2 = b'PPKG\x02\0\0\0'

def pfx_shaders(data, label):
    """KT Engine effects store each NVN stage as code followed by its control section."""
    if not data.startswith(b'UNDEFINDENDI'):
        red(f'{label}: missing PFX header')
    found = []
    for match in re.finditer(re.escape(CTL_MAGIC), data):
        end = match.start()
        where = f'{label}#PFX@{end:#x}'
        control = span(data, end, 0x880, where)
        length, = field(control, '<I', 0x704, where)
        code = span(data, end - length, length, where)
        stage = _glslc.glslc_stage(control, code)
        if not stage or code[:4] not in (GFX_MAGIC, CS_MAGIC):
            red(f'{where}: invalid NVN code area')
        if why := check(where, stage, control, code):
            red(f'{where}: {why}')
        found.append((where, stage, control, code))
    return found

def ppkg_shaders(path, label):
    """Read PPKG version 2's variable-length index and decode only its effect members.

    The stored length excludes the PKGB prefix. Codec 0 stores raw bytes and
    codec 2 stores one LZ4 frame. Chunk patches use the same format as the base chunk.
    """
    import lz4.frame

    found = []
    with open(path, 'rb') as archive:
        size = archive.seek(0, 2)
        archive.seek(8)
        count, index_size = field(archive.read(8), '<II', 0, label)
        index_end = 0x30 + index_size
        if index_end > size or count > index_size // 84:
            red(f'{label}: invalid PPKG index bounds')
        archive.seek(0x30)
        index = archive.read(index_size)
        pos = 0
        for _ in range(count):
            name_size, = field(index, '<I', pos, label)
            name = span(index, pos + 4, name_size, label)
            pos += 4 + name_size
            entry = span(index, pos, 80, label)
            pos += len(entry)
            if not name.upper().endswith(b'.PFX'):
                continue
            member = name.decode('utf-8', errors='replace').replace('\\', '/')
            where = f'{label}/{member}'
            offset, stored, raw, codec = struct.unpack_from('<Q8xQQI', entry, 4)
            if offset < index_end or offset + 4 + stored > size:
                red(f'{where}: PPKG member exceeds archive bounds')
            archive.seek(offset)
            if archive.read(4) != b'PKGB':
                red(f'{where}: missing PPKG member marker')
            data = archive.read(stored)
            if codec == 2:
                decoder = lz4.frame.LZ4FrameDecompressor()
                try:
                    data = decoder.decompress(data, max_length=raw + 1)
                except (RuntimeError, OverflowError) as error:
                    red(f'{where}: invalid PPKG LZ4 frame: {error}')
                if not decoder.eof or decoder.unused_data:
                    red(f'{where}: PPKG member must contain exactly one LZ4 frame')
            elif codec != 0:
                red(f'{where}: unsupported PPKG codec {codec}')
            if len(data) != raw:
                red(f'{where}: PPKG member length does not match its index')
            found.extend(pfx_shaders(data, where))
        if pos != len(index):
            red(f'{label}: PPKG entry count does not match its index length')
    return found

BPAK_SHADER = struct.pack('<4s3I', b'BPAK', 1, 2, 1)

def bpak_shaders(path, label):
    """Read Jade's BPAK shader archive. Index offsets are relative to the 24-byte header.

    Each index row has a name kind byte (0 for a string), a length-prefixed name,
    then the unpacked and packed lengths, eight reserved bytes and a 64-bit offset.
    The 16-byte SBC header starts with the NVN stage, control length and code
    length. The code area and control section follow in that order.
    """
    found = []
    with open(path, 'rb') as archive:
        size = archive.seek(0, 2)
        archive.seek(0)
        header = archive.read(24)
        count, index_size = field(header, '<2I', 16, label)
        index_start = size - index_size
        if header[:16] != BPAK_SHADER or index_start < len(header) or not 0 < count <= index_size // 30:
            red(f'{label}: invalid BPAK shader archive header or index bounds')
        archive.seek(index_start)
        index = archive.read(index_size)
        pos = 0
        for _ in range(count):
            kind, name_size = field(index, '<BI', pos, label)
            if kind != 0 or not name_size:
                red(f'{label}: invalid BPAK shader member name at index offset {pos:#x}')
            pos += 5
            name = span(index, pos, name_size, label).decode('utf-8', errors='replace')
            pos += name_size
            where = f'{label}#BPAK@{name}'
            raw, stored, offset = field(index, '<2I8xQ', pos, where)
            pos += 24
            offset += len(header)
            if not 0 < stored <= index_start - offset or not 16 <= raw <= LZ4_MAX_RATIO * stored:
                red(f'{where}: invalid BPAK shader member range or length')
            archive.seek(offset)
            try:
                data = lz4_block(archive.read(stored), raw, check_size=False)
            except ValueError as error:
                red(f'{where}: invalid BPAK LZ4 block: {error}')
            stage_id, control_size, code_size = field(data, '<3I', 0, where)
            if len(data) != raw or 16 + code_size + control_size != raw:
                red(f'{where}: invalid SBC member length')
            code, control = data[16:16 + code_size], data[16 + code_size:]
            stage = ('vs', 'ps', 'gs', 'hs', 'ds', 'cs')[stage_id] if stage_id < 6 else None
            if stage is None or stage != _glslc.glslc_stage(control, code) or code[:4] not in (GFX_MAGIC, CS_MAGIC):
                red(f'{where}: invalid SBC shader stage {stage_id}')
            if why := check(where, stage, control, code):
                red(f'{where}: {why}')
            found.append((where, stage, control, code))
        if pos != len(index):
            red(f'{label}: BPAK entry count does not match its index length')
    return found

KTGL_DATABIN = struct.pack('<4I', 1, 0x18, 1, 0)

KTGL_TDPACK = b'tdpack\0\0'

KTGL_LNK_MAGICS = (KTGL_TDPACK, G2S)

def is_ktgl_lnk(head, ext):
    return ext.lower() == '.lnk' and len(head) >= 16 and head[0:1] == b'b' and head[1:4].isdigit() and head[4:8] == b'\0\0\0\0'

def ktgl_lnk_inflate(data, offset, stored_size, raw_size, where, limit=None):
    """Inflate Team Ninja's 16-byte-aligned chunked zlib stream inside a .lnk archive."""
    out = bytearray()
    rel = 0
    want = raw_size if limit is None else min(raw_size, limit)
    while rel + 4 <= stored_size and len(out) < want:
        hdr, = field(data, '<I', offset + rel, where)
        rel += 4
        if not hdr or hdr & 0xffff0000:
            red(f'{where}: invalid lnk chunk header {hdr:#x}')
        if hdr & 0x8000:
            csize = hdr & 0x7fff
            if not csize or rel + csize > stored_size:
                red(f'{where}: invalid lnk compressed chunk size {csize:#x}')
            z = zlib.decompressobj()
            try:
                chunk = z.decompress(data[offset + rel:offset + rel + csize], raw_size - len(out) + 1 if limit is None else want - len(out))
            except zlib.error as error:
                red(f'{where}: invalid lnk zlib chunk: {error}')
            if limit is None and (not z.eof or z.unused_data):
                red(f'{where}: incomplete or trailing data in lnk zlib chunk')
            out += chunk
            rel += csize
        else:
            if rel + hdr > stored_size:
                red(f'{where}: invalid lnk raw chunk size {hdr:#x}')
            out += data[offset + rel:offset + rel + hdr]
            rel += hdr
        rel = (rel + 15) & ~15
    if limit is None and len(out) != raw_size:
        red(f'{where}: invalid lnk inflated size ({len(out):#x} != {raw_size:#x})')
    return bytes(out[:want]) if limit is not None else bytes(out)

def ktgl_lnk_shaders(path, label):
    """Read Team Ninja .lnk archives (DEAD OR ALIVE Xtreme 3 Scarlet). Only tdpack and G2S members hold GLSLC outputs."""
    from romfs import mmap

    found = []
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        if len(data) < 0x20:
            red(f'{label}: truncated lnk header')
        _, count, archive_size, align = field(data, '<8s3Q', 0, label)
        if archive_size != len(data) or not align or 0x20 + count * 32 > len(data):
            red(f'{label}: invalid lnk header')
        seen = set()
        for i in range(count):
            where = f'{label}#{i}'
            offset, raw_size, stored_size, flags = field(data, '<4Q', 0x20 + i * 32, where)
            if not raw_size:
                continue
            if not stored_size or offset + stored_size > len(data) or flags not in (0, 1):
                red(f'{where}: invalid lnk member range or flags {flags}')
            member = (offset, raw_size, stored_size, flags)
            if member in seen:
                continue
            seen.add(member)
            if flags == 0:
                if data[offset:offset + min(stored_size, 8)] not in KTGL_LNK_MAGICS:
                    continue
                body = data[offset:offset + stored_size]
            else:
                if ktgl_lnk_inflate(data, offset, stored_size, raw_size, where, limit=8) not in KTGL_LNK_MAGICS:
                    continue
                body = ktgl_lnk_inflate(data, offset, stored_size, raw_size, where)
            if GLSLC_MAGIC in body:   # tdpack also holds texture-only packages
                found.extend(_glslc.glslc_shaders(body, where))
    return found

def ktgl_databin_shaders(path, label):
    """Read indexed Team Ninja streams. Only tdpack members contain GLSLC outputs."""
    from romfs import mmap

    found = []
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        start, length = field(data, '<2I', 0x10, label)
        end = start + length
        if start != 0x20 or end > len(data) or length < 16:
            red(f'{label}: invalid databin index range')
        count, map_offset, count_again = field(data, '<3I', start, label)
        if not count or count != count_again or map_offset != 16 + count * 4 or map_offset > length:
            red(f'{label}: invalid databin record table')
        table_end = start + map_offset
        # The index starts with an alias record and the first member. Their spacing identifies the compact 24-byte layout,
        # which stores two words before the offset. In the 32-byte layout the record pointer already names the offset.
        field_offset = 0
        if count > 1:
            first, second = field(data, '<2I', start + 16, label)
            if second - first == 24:
                field_offset = 8
        # The base puts the payload after the index. The update pads it to a 64 KiB boundary.
        aligned = (end + 0xffff) & ~0xffff
        payload = aligned if aligned <= len(data) and not any(data[end:aligned]) else end
        seen = set()
        for i in range(1, count):   # record zero is the alias table
            record, = field(data, '<I', start + 16 + i * 4, label)
            where = f'{label}#{i}'
            if not table_end <= record <= end - field_offset - 16:
                red(f'{where}: invalid databin record offset')
            # The wide layout's external path pointer sits 40 bytes past its sentinel offset and size.
            if not field_offset and record >= table_end + 40 and data[record - 40:record - 28] == b'\xff' * 12:
                continue
            offset, raw_size, stored_size = field(data, '<Q2I', record + field_offset, where)
            if not raw_size:
                continue
            at = payload + offset
            if not stored_size or at + stored_size > len(data):
                if field_offset:
                    # A compact external record can point into the name. The name starts after a descriptor with no payload offset.
                    name = data.rfind(b'rom:/', table_end + 24, record + 5)
                    if (name >= 0 and data[name - 24:name - 16] == b'\xff' * 8
                            and data.find(b'\0', name, record) < 0 <= data.find(b'\0', record, end)):
                        continue
                red(f'{where}: invalid databin member range')
            member = (at, raw_size, stored_size)
            if member in seen:
                continue
            seen.add(member)
            if raw_size == stored_size:
                if data[at:at + min(stored_size, 8)] != KTGL_TDPACK:
                    continue
                body = data[at:at + stored_size]
            else:
                probe = data[at:at + min(stored_size, 256)]
                if zlib.decompressobj().decompress(probe, 8) != KTGL_TDPACK:
                    continue
                z = zlib.decompressobj()
                body = z.decompress(data[at:at + stored_size], raw_size + 1)
                if not z.eof or z.unused_data or len(body) != raw_size:
                    red(f'{where}: invalid tdpack inflated size')
            if GLSLC_MAGIC in body:   # tdpack also holds texture-only packages
                found.extend(_glslc.glslc_shaders(body, where))
    return found

def spelunky_shaders(img, label):
    from spelunky_assets import shader_members
    found = []
    try:
        for path, data in shader_members(img):
            where = f'{label}#{path}'
            code_size, = field(data, '<I', 0, where)
            stored_ctl, = field(data, '<I', 4 + code_size, where)
            code = span(data, 4, code_size, where)
            ctl = span(data, 8 + code_size, stored_ctl, where)
            size, = field(ctl, '<I', 0x20, where)
            if len(data) != 8 + code_size + stored_ctl or size > stored_ctl:
                red(f'{where}: shader lengths do not fit the member')
            # Some pixel members append reflection after the control bytes the NVN key uses.
            ctl = ctl[:size]
            stage = _glslc.glslc_stage(ctl, code)
            if stage not in ('vs', 'ps'):
                red(f'{where}: invalid shader stage')
            if why := check(where, stage, ctl, code):
                red(f'{where}: {why}')
            found.append((where, stage, ctl, code))
    except ValueError as error:
        red(f'{label}: {error}')
    return found

HAXE_B64_DEC = {c: i for i, c in enumerate(b'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789%:')}

KHA_SHADER_MAGIC = b'ADQSdp'   # bytes 3..7 of {u32 ctl_len (< 16 MiB), CTL_MAGIC 34 12 76 98} in Haxe base64

KHA_SHADER_RE = re.compile(rb's(\d{3,7}):([A-Za-z0-9%:]{4}ADQSdp[A-Za-z0-9%:]+)')

def haxe_b64_decode(data):
    """Decode Haxe Unserializer's base64 byte alphabet (A-Za-z0-9%:, unpadded)."""
    out = bytearray()
    n = len(data)
    i = 0
    while i + 3 < n:
        a, b, c, d = HAXE_B64_DEC[data[i]], HAXE_B64_DEC[data[i + 1]], HAXE_B64_DEC[data[i + 2]], HAXE_B64_DEC[data[i + 3]]
        out.append((a << 2) | (b >> 4))
        out.append(((b & 15) << 4) | (c >> 2))
        out.append(((c & 3) << 6) | d)
        i += 4
    rem = n - i
    if rem == 2:
        out.append((HAXE_B64_DEC[data[i]] << 2) | (HAXE_B64_DEC[data[i + 1]] >> 4))
    elif rem == 3:
        a, b, c = HAXE_B64_DEC[data[i]], HAXE_B64_DEC[data[i + 1]], HAXE_B64_DEC[data[i + 2]]
        out.append((a << 2) | (b >> 4))
        out.append(((b & 15) << 4) | (c >> 2))
    elif rem == 1:
        raise ValueError('truncated Haxe base64 payload')
    return bytes(out)

def kha_shaders(img, label):
    """Kha / Kinc Switch NVN shaders embedded in main as Haxe Unserializer Bytes strings (s<len>:<haxe-base64>).
    Each decoded blob is {u32 control_len, control, u32 code_len, code, reflection table} (kinc_g4_shader_init)."""
    found = []
    for m in KHA_SHADER_RE.finditer(img):
        slen = int(m.group(1))
        body = m.group(2)
        if len(body) < slen:
            continue
        where = f'{label}#KHA@{m.start():#x}'
        try:
            raw = haxe_b64_decode(body[:slen])
        except ValueError as error:
            red(f'{where}: {error}')
        if len(raw) < 0x768 or raw[4:8] != CTL_MAGIC:
            continue
        ctl_size, = field(raw, '<I', 0, where)
        ctl = span(raw, 4, ctl_size, where)
        code_size, = field(raw, '<I', 4 + ctl_size, where)
        code = span(raw, 8 + ctl_size, code_size, where)
        stored_ctl, = field(ctl, '<I', 0x20, where)
        if stored_ctl > ctl_size:
            red(f'{where}: control length {stored_ctl:#x} exceeds {ctl_size:#x}')
        ctl = ctl[:stored_ctl]
        stage = _glslc.glslc_stage(ctl, code)
        if not stage:
            red(f'{where}: invalid shader stage')
        if why := check(where, stage, ctl, code):
            red(f'{where}: {why}')
        found.append((where, stage, ctl, code))
    return found

def diesel_jobs(files):
    labels = dict(files)
    jobs, packs = [], set()
    for db, rel in files:
        if os.path.basename(db) != 'bundle_db.blb': continue
        directory = os.path.dirname(db)
        streams = [p[:-4] for p in labels if p.endswith('.bfs') and os.path.dirname(p) == directory and p[:-4] + '_h.bundle' in labels]
        if not streams: continue
        try:
            ids = diesel_bundle.shader_ids(db)
            found = set()
            for base in streams:
                for pack, ranges in diesel_bundle.packs(base, ids):
                    packs.add(pack)
                    if ranges:
                        jobs.append((pack, labels[pack], ('diesel', ranges)))
                        found.update(asset for asset, _, _ in ranges)
            if missing := ids - found: red(f'{rel}: missing Diesel shader resource(s) {sorted(missing)}')
        except (OSError, ValueError, struct.error, zlib.error) as e:
            red(f'{rel}: {e}')
    return jobs, packs

BIGANT_BLOB = b'BLOB'

BIGANT_SHADERS_HASH = 0xe45e4095ee55f1e2   # lowercase FNV-1a 64-bit hash of "shaders.blob" (Cricket 24 main 0xb92c0)

def bigant_unchunk(buf, expect, where):
    """Big Ant blob stream: stored raw or a sequence of [u32 chunk_size (including the 4-byte prefix)][zstd frame] chunks."""
    if len(buf) == expect and not (len(buf) >= 8 and buf[4:8] == ZSTD_MAGIC):
        return bytes(buf)
    pos, out, zstd = 0, bytearray(), zstd_mod()
    while pos < len(buf):
        csz = field(buf, '<I', pos, where)[0]
        if csz < 8 or pos + csz > len(buf) or buf[pos + 4:pos + 8] != ZSTD_MAGIC:
            red(f'{where}: invalid chunked zstd frame at {pos:#x} (size {csz:#x})')
        try:
            out.extend(zstd.decompress(buf[pos + 4:pos + csz]))
        except Exception as e:
            red(f'{where}: chunked zstd decode failed at {pos:#x}: {e}')
        pos += csz
    if len(out) != expect:
        red(f'{where}: decompressed {len(out):#x} bytes, blobset expects {expect:#x}')
    return bytes(out)

def bigant_blob_shaders(path, label, main_comp, main_decomp, vram_comp, vram_decomp):
    """Big Ant Studios shaders.blob (Cricket 24): two chunked-zstd streams (CPU metadata + NVN control sections, then GPU code pool).
    Header +0x28 / +0x2c hold signed self-relative offsets to the graphics and compute program tables (u32 count, then 0x80-byte entries)."""
    with open(path, 'rb') as f:
        raw = f.read()
    if len(raw) != main_comp + vram_comp:
        red(f'{label}: size {len(raw):#x} does not match blobset main {main_comp:#x} + vram {vram_comp:#x}')
    main_d = bigant_unchunk(raw[:main_comp], main_decomp, f'{label} main')
    vram_d = bigant_unchunk(raw[main_comp:], vram_decomp, f'{label} vram')
    out = []

    def read_stage(where, code_off, ctl_at, expect_cs=False):
        ctl_head = span(main_d, ctl_at, 0x24, where)
        ctl = span(main_d, ctl_at, ctl_len(ctl_head), where)
        ncode = field(ctl, '<I', 0x704, where)[0]
        code = span(vram_d, code_off, ncode, where)
        st = 'cs' if expect_cs else sph_stage(code)
        if not st:
            red(f'{where}: unknown shader stage')
        why = check(where, st, ctl, code)
        if why:
            red(f'{where}: {why}')
        return st, bytes(ctl), bytes(code)

    g_rel = field(main_d, '<i', 0x28, label)[0]
    g_at = 0x28 + g_rel
    g_count = field(main_d, '<I', g_at, f'{label} gfx table')[0]
    for i in range(g_count):
        ent = g_at + 4 + i * 0x80
        nst = field(main_d, '<I', ent, f'{label} gfx[{i}]')[0]
        if nst > 5:
            red(f'{label} gfx[{i}]: invalid stage count {nst}')
        for s in range(nst):
            where = f'{label} gfx[{i}].{s}'
            code_off, ctl_rel = field(main_d, '<Ii', ent + 4 + s * 8, where)
            st, ctl, code = read_stage(where, code_off, ent + 8 + s * 8 + ctl_rel)
            out.append((f'{label}#var{i}', st, ctl, code))

    c_rel = field(main_d, '<i', 0x2c, label)[0]
    c_at = 0x2c + c_rel
    c_count = field(main_d, '<I', c_at, f'{label} cs table')[0]
    for i in range(c_count):
        ent = c_at + 4 + i * 0x80
        where = f'{label} cs[{i}]'
        code_off, ctl_rel = field(main_d, '<Ii', ent, where)
        st, ctl, code = read_stage(where, code_off, ent + 4 + ctl_rel, expect_cs=True)
        out.append((f'{label}#cs{i}', st, ctl, code))
    return out

def bigant_blobset_jobs(files, heads):
    """Big Ant Studios BLOB index (data-0.blobset.nx): claims its hashed data/<hh>/<14hex> members and schedules shaders.blob only."""
    jobs, claimed = [], set()
    by_path = dict(files)
    for p, rel in files:
        if heads[p][:4] != BIGANT_BLOB or len(heads[p]) < 8:
            continue
        count = struct.unpack_from('<I', heads[p], 4)[0]
        if not count or os.path.getsize(p) != 8 + 24 * count:
            continue
        with open(p, 'rb') as f:
            data = f.read()
        hashes = struct.unpack_from(f'<{count}Q', data, 8)
        hash_set = set(hashes)
        base_dir = os.path.dirname(p)
        prefix = base_dir + '/' if base_dir else ''
        claimed.add(p)
        for fp, _ in files:
            if not fp.startswith(prefix):
                continue
            sub = fp[len(prefix):]
            if len(sub) == 17 and sub[2] == '/':
                try:
                    h = int(sub[:2] + sub[3:], 16)
                except ValueError:
                    continue
                if h in hash_set:
                    claimed.add(fp)
        if BIGANT_SHADERS_HASH in hash_set:
            idx = hashes.index(BIGANT_SHADERS_HASH)
            sizes = struct.unpack_from('<4I', data, 8 + 8 * count + 16 * idx)
            sp = os.path.join(base_dir, f'{BIGANT_SHADERS_HASH >> 56:02x}', f'{BIGANT_SHADERS_HASH & ((1 << 56) - 1):014x}')
            if sp not in by_path:
                red(f'{rel}: blobset lists shaders.blob ({sp}) but file is missing')
            jobs.append((sp, by_path[sp], (BIGANT_BLOB, *sizes)))
    return jobs, claimed

METALTECH_MT = b'MT_IDX'

def metaltech_mt_index(data):
    """Parse a Metalhead .mt.index file: back-to-back u8 length + ASCII .mt chunk filename."""
    pos, n, names = 0, len(data), []
    if not n:
        return None
    while pos < n:
        ln = data[pos]
        pos += 1
        if not ln or pos + ln > n:
            return None
        try:
            name = data[pos:pos + ln].decode('ascii')
        except UnicodeDecodeError:
            return None
        if '/' in name or '\\' in name or not name.endswith('.mt'):
            return None
        names.append(name)
        pos += ln
    return names

def metaltech_mt_shaders(parts, label):
    """Join a Metalhead .mt.index's raw-deflate chunks (or a standalone .mt) and extract PhyreEngine NVN shaders."""
    chunks = []
    for part in parts:
        with open(part, 'rb') as f:
            chunks.append(f.read())
    raw = b''.join(chunks)
    if not raw:
        return []
    if raw[:4] == b'RYHP':
        data = raw
    else:
        try:
            data = zlib.decompress(raw, -15)
        except zlib.error as e:
            red(f'{label}: raw deflate failed: {e}')
    return phyre_cluster_shaders(data, label)

def metaltech_mt_jobs(files):
    """Metalhead PhyreEngine .mt / .mt.index archives (Super Mega Baseball 3): join chunked raw-deflate .mt streams listed by each .mt.index and decode standalone .mt files."""
    jobs, claimed = [], set()
    by_path = dict(files)
    for p, rel in files:
        if not rel.endswith('.mt.index'):
            continue
        with open(p, 'rb') as f:
            names = metaltech_mt_index(f.read())
        if not names:
            continue
        base_dir = os.path.dirname(p)
        parts = []
        for nm in names:
            cp = os.path.join(base_dir, nm)
            if cp not in by_path:
                red(f'{rel}: index lists missing chunk {nm}')
            parts.append(cp)
            claimed.add(cp)
        claimed.add(p)
        jobs.append((p, rel, (METALTECH_MT, tuple(parts))))
    if jobs:
        for p, rel in files:
            if rel.endswith('.mt') and p not in claimed:
                claimed.add(p)
                if os.path.getsize(p) > 0:
                    jobs.append((p, rel, (METALTECH_MT, (p,))))
    return jobs, claimed
