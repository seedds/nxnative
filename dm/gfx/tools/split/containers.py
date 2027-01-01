"""Layer 4 outer container walkers and job planners that scan extracted members via split.blob."""
import collections
import glob
import re
import struct
import subprocess
import zlib

from decomp import ZSTD_MAGIC, lz4_block, zstd_block
from romfs import open, os
from shader_binary import CS_MAGIC, CTL_MAGIC, GFX_MAGIC, check, field, red, zstd_mod
from split import blob as _blob, compression as _comp, engines as _eng, glslc as _glslc
from split.compression import aplib_decompress, zstd_frame_len
from split.engines import ANVIL_CODE, ANVIL_NVN2, anvil_nvn2_shaders, anvil_shaders, unity_asset, unity_shaders
from split.formats import (OCTANE_SHADER_EXTS, OCTANE_ZIP, ONEPACK, VZIP, ZIP, fb_field, fb_refs, fb_root, fb_vec,
                           kt_gz, open_zip, saber_sdc_kind, saber_sdc_shaders, zip_member)
from split.glslc import GLSLC_MAGIC
from split.records import skey, unreadable_why


def kt_shaders(d, label, out):
    """Three Houses' KTGL keeps its shaders in SPKG packages (patch*/nx/shader/*.spkg, and 132 entries of DATA1.bin), each holding G2S containers ('_S2G3000', as in Age of Calamity) of GLSLC outputs,
    and in '_SPK4100' packages without G2S (DATA1.bin entry 549, the post effects: 27 outputs); map and model archives in DATA1.bin carry packages of their own. So every inflated file or entry is
    searched for GLSLC outputs, and its SARC archives (the Nintendo layouts, 2D UI) for BNSH, as everywhere else"""
    z = kt_gz(d)
    if z is not None: d = z
    if b'\x91\x68\x86\x19' in d: out.extend(_glslc.glslc_shaders(d, label, need=False))
    if d[:4] == b'SARC' or b'BNSH\0\0\0\0' in d: _blob.scan_blob(d, label, out)

def linkdata_index(path):
    """The index beside a LINKDATA archive, or None: Three Houses' DATA0.bin beside DATA1.bin, Pokemon Pokopia's LI_C0_R.IDX beside LD_C0_R.BIN (247 MB, 12,298 records, 700 GLSLC outputs: the same records and chunks), DRAGON QUEST BUILDERS 2's LINKDATA.IDX beside LINKDATA.BIN (1.1 GB, 59,193 records)"""
    name = os.path.basename(path)
    idx = 'DATA0.bin' if name == 'DATA1.bin' else 'LINKDATA.IDX' if name == 'LINKDATA.BIN' else 'LI_' + name[3:-4] + '.IDX' if name.startswith('LD_') and name.endswith('.BIN') else None
    idx = idx and os.path.join(os.path.dirname(path), idx)
    return idx if idx and os.path.exists(idx) else None

def linkdata_jobs(path, rel, parts=64):
    """A LINKDATA archive's index (linkdata_index; Three Houses' DATA1.bin is 6.9 GB) has 32-byte entries {u64 offset, u64 inflated length, u64 stored length, u64 compressed}. The entries are split into
    ranges of about equal stored size, one scan job each. → [(path, rel, (first entry, end entry)), …], or None when there is no index beside the file"""
    idx = linkdata_index(path)
    if not idx: return None
    n = os.path.getsize(idx) // 32; step = os.path.getsize(path) / parts; jobs, lo = [], 0
    with open(idx, 'rb') as f: ents = [struct.unpack('<QQQQ', f.read(32)) for _ in range(n)]
    for i in range(1, n + 1):
        if i == n or ents[i][0] >= (len(jobs) + 1) * step: jobs.append((path, rel, (lo, i))); lo = i
    return jobs

def linkdata_shaders(path, rel, rng, out):
    from romfs import mmap
    index = linkdata_index(path)
    if not index: return red(f'{path}: the LINKDATA index its scan jobs were planned from is gone')
    with open(index, 'rb') as f: idx = f.read()
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
        for i in range(*rng):
            off, n, stored, comp = struct.unpack_from('<QQQQ', idx, i * 32)
            if n: kt_shaders(d[off:off + (stored if comp else n)], f'/{rel}#{i}', out)

PKZL = b'pkzl'

def pkz_entries(path):
    """A PlatinumGames PKZ archive (Bayonetta 3: 72 in the RomFS root, 14 GB): 'pkzl', u32 version 0x20000, u64 archive length, u32 file count, u32 entry table offset (0x20), u32 name table length,
    u32 alignment (0x1000); then one 0x20-byte entry per file {u32 name offset, u32 compression name offset (both into the name table right after the entries), u64 length, u64 offset,
    u64 stored length}. ASTRAL CHAIN's version 0x10000 uses the same layout (82 archives, 8,556 ZStandard entries); its last header word is zero instead of the v2 alignment.
    The compression is named per entry: 'OodleKraken' (main+0xcbdf80 maps it to 0xc9 and reads it through Oodle's streaming decoder), 'ZStandard' (0x65) or 'None'.
    → [(name, compression, offset, stored length, length)], or None when path is no PKZ"""
    with open(path, 'rb') as f:
        h = f.read(0x20)
        if h[:4] != PKZL: return None
        ver, _, n, eo, nl = struct.unpack_from('<IQIII', h, 4)
        if ver not in (0x10000, 0x20000): red(f'{path}: PKZ version {ver:#x}: only 0x10000 and 0x20000 are known')
        f.seek(eo); t = f.read(0x20 * n + nl)
    nm = lambda o: t[0x20 * n + o:t.index(b'\0', 0x20 * n + o)].decode()
    return [(nm(a), nm(c), off, csz, usz) for a, c, usz, off, csz in struct.iter_unpack('<IIQQQ', t[:0x20 * n])]

def pkz_jobs(files, parts=64):
    """Every entry of every PKZ in ranges of about equal stored length (all of Bayonetta 3's shaders are in root_000.pkz, but no file name is relied on). → ([(path, rel, entries), …], the PKZ paths)"""
    pk = [(p, r, es) for p, r in files if p.endswith('.pkz') and (es := pkz_entries(p)) is not None]
    jobs, step = [], sum(e[3] for _, _, es in pk for e in es) / parts
    for p, r, es in pk:
        cur, size = [], 0
        for e in es:
            cur.append(e); size += e[3]
            if size >= step: jobs.append((p, r, tuple(cur))); cur, size = [], 0
        if cur: jobs.append((p, r, tuple(cur)))
    return jobs, {p for p, _, _ in pk}

def pkz_shaders(path, rel, ents, out):
    """A range of PKZ entries (pkz_jobs), each decoded and scanned like a loose file: Oodle Kraken through the game's own decoder in the Mac host (oodle)"""
    with open(path, 'rb') as f:
        for name, comp, off, csz, usz in ents:
            f.seek(off); c = f.read(csz)
            if comp == 'None': d = c
            elif comp == 'OodleKraken': d = _comp.oodle(c, usz)
            elif comp == 'ZStandard': d = zstd_mod().decompress(c)
            else: red(f'/{rel}/{name}: compression {comp!r} is not known')
            if len(d) != usz: red(f'/{rel}/{name}: {len(d)} bytes decoded, the entry says {usz}')
            _blob.scan_blob(d, f'/{rel}/{name}', out)

RPF6 = b'RPF6'

def rpf_jobs(files, mains, parts=64):
    """Every file of every Rockstar RPF6 archive in ranges of about equal stored length (Red Dead Redemption: 134 archives, 11 GB; its shaders are the .nvn effects in shaders.rpf, but no
    file name is relied on). The entry and name tables are AES encrypted with a key in main (rpf6.py find_key): the first main that opens the first archive gives it.
    → ([(path, rel, (RPF6, key, entries)), …], the RPF6 paths)"""
    import rpf6
    rp = [(p, r) for p, r in files if rpf6.header(p) is not None]
    if not rp: return [], set()
    key = next((k for m in mains if (k := rpf6.find_key(m, rp[0][0])) is not None), None)
    if key is None: red(f'/{rp[0][1]}: an encrypted RPF6 archive, and no 32-byte window of main decrypts its first entry to the root directory')
    arcs = [(p, r, rpf6.Rpf(p, key).files) for p, r in rp]
    jobs, step = [], max(1, sum(e[2] for _, _, es in arcs for e in es) / parts)
    for p, r, es in arcs:
        cur, size = [], 0
        for e in es:
            cur.append(e); size += e[2]
            if size >= step: jobs.append((p, r, (RPF6, key, tuple(cur)))); cur, size = [], 0
        if cur: jobs.append((p, r, (RPF6, key, tuple(cur))))
    return jobs, {p for p, _ in rp}

def rpf_shaders(path, rel, key, ents, out):
    """A range of RPF6 files (rpf_jobs), each zstd-decoded and scanned like a loose file"""
    import rpf6
    r = rpf6.Rpf.__new__(rpf6.Rpf); r.path, r.key = path, key   # the entries came with the job; only read() is needed
    z = zstd_mod()
    with open(path, 'rb') as f:
        for e in ents: _blob.scan_blob(r.read(f, e, z), f'/{rel}/{e[0]}', out)

EA_ARCHIVE = b'EAARCHIVE'

def version_archive_jobs(files, romfs, mains, kind):
    """Give each archive the main of its own version for key discovery. DLC uses the newest main."""
    roots = [(os.path.abspath(r).rstrip('/') + '/', m) for r, m in zip(romfs, mains)]
    jobs = []
    for path, rel in files:
        full = os.path.abspath(path)
        module = next((m for r, m in roots if full.startswith(r)), mains[-1])
        jobs.append((path, rel, (kind, module)))
    return jobs, {p for p, _, _ in jobs}

def ea_jobs(files, heads, romfs, mains):
    from easf.reader import recognizes
    return version_archive_jobs(((p, r) for p, r in files if recognizes(heads[p])), romfs, mains, EA_ARCHIVE)

def d11_pack_shaders(path, label, out):
    """Double Eleven's resource pack (Red Dead Redemption's d11extra/langselect.pkdswitch, LEGO Harry Potter Collection's launcher_dll/launcher.pkdswitch): the data file holds the members one
    after another, its index beside it (.pkiswitch) is u32 version 3, u32 0, u32 member count, then per member {u32 length, u32 stored length, u32 offset in the data file, u32 name hash}.
    Stored length 0 marks an uncompressed (raw) member of `length` bytes at `offset` (LEGO Harry Potter's member 90 of 158: length 8, stored 0, off 0x885b87, member 91 at 0x885b8f); a non-zero
    stored length differing from `length` is one zlib stream. Every member's decoded or raw bytes are scanned for shaders (whole GLSLC outputs in langselect members 4 and 5 and launcher
    members 68, 69, 77 and 78; the other members are textures ('DFvN'), fonts ('BMF') and metadata)"""
    stem, ext = os.path.splitext(path)
    with open(stem + ext.replace('.pkd', '.pki', 1), 'rb') as f: idx = f.read()
    with open(path, 'rb') as f: d = f.read()
    if len(idx) < 12: red(f'{label}: the pack index is cut short ({len(idx)} bytes)')
    ver, _, n = struct.unpack_from('<3I', idx)
    if ver != 3: red(f'{label}: pack index version {ver}: only 3 is known')
    if 12 + 16 * n > len(idx): red(f'{label}: the pack index lists {n} members but holds {(len(idx) - 12) // 16}')
    ents = [struct.unpack_from('<4I', idx, 12 + 16 * k) for k in range(n)]
    seen = {}
    for k, (size, stored, off, h) in enumerate(ents):
        if stored or size: seen.setdefault((off, size, stored), (k, h))
    spans = sorted((off, off + (stored or size), size, stored, k, h) for (off, size, stored), (k, h) in seen.items())
    end, end_k = -1, -1
    for i, (off, stop, size, stored, k, h) in enumerate(spans):
        if not stored:
            if off < end: red(f'{label}: member {k} ({h:08x}) at {off:#x} overlaps member {end_k} ending at {end:#x}')
            if i + 1 < len(spans) and stop > spans[i + 1][0]:
                red(f'{label}: member {k} ({h:08x}) has stored length 0 and length {size}, overlapping member {spans[i + 1][4]} at {spans[i + 1][0]:#x}')
        if stop > end: end, end_k = stop, k
    for k, (size, stored, off, h) in enumerate(ents):
        nbytes = stored or size
        if off + nbytes > len(d): red(f'{label}: member {k} runs past the end of the data file')
        m = d[off:off + nbytes]
        if stored and stored != size:
            try: m = zlib.decompress(m)
            except zlib.error as e: red(f'{label}: member {k} ({h:08x}) is no zlib stream: {e}')
            if len(m) != size: red(f'{label}: member {k} ({h:08x}) inflates to {len(m)} bytes, the index says {size}')
        lb = f'{label}#{h:08x}'
        found = []; _blob.scan_blob(m, lb, found)
        if not found: found = _glslc.glslc_shaders(m, lb, need=False)
        out.extend(found)

UBIART_IPK = bytes.fromhex('50ec12ba')

def ipk_shaders(path, rel, out):
    """A UbiArt IPK archive (Rayman Legends: Definitive Edition, version 7, 0x38-byte header, directory then name; Just Dance 2022, version 5, 0x30-byte header, name then directory or directory then name).
    Big-endian: magic 0x50EC12BA, version, platform, +0xc base offset (the data start), +0x10 file count; entries from the header end: u32 offset count, u32 size, u32 compressed size
    (0: stored), u64 time, u64 offset × count (from the base), two u32+string fields, u32 CRC/path_id, u32 flags/0. Compressed entries are zlib. The shaders are whole GLSLC outputs in the
    engine's .fxb effect files (enginedata/shaders/compiled/nx: renderpct, afterfx, font, movie, …); shaders_dev/ holds a development build of the same effects with other keys, which
    the game does not ask for. Only the .fxb entries are read: the .ckd cooked assets hold none"""
    label = f'/{rel}'
    with open(path, 'rb') as f:
        h = f.read(0x30)
        if len(h) < 0x30: red(f'{label}: {len(h)} bytes, shorter than a UbiArt IPK header (0x30)')
        ver, plat, base, n = struct.unpack_from('>IIII', h, 4)
        if ver not in (5, 7): red(f'{label}: UbiArt IPK version {ver} (only versions 5 and 7 are read)')
        hdr_len = 0x30 if ver == 5 else 0x38
        if hdr_len > 0x30:
            h += f.read(hdr_len - 0x30)
            if len(h) < hdr_len: red(f'{label}: {len(h)} bytes, shorter than a UbiArt IPK header ({hdr_len:#x})')
        t = f.read(max(base - hdr_len, 0))
        if base < hdr_len or len(t) != base - hdr_len: red(f'{label}: the IPK header puts its data at {base:#x}, outside the file')
        # Version 7 on platform 12 (Valiant Hearts) repeats the file count at +0x38
        # instead of +0x34. Check the platform too: a single entry's offset count can also be 1.
        p = 4 if ver == 7 and plat == 12 and h[0x34:] == bytes(4) and t[:4] == h[0x10:0x14] else 0
        for i in range(n):
            try:
                noff, size, csize = struct.unpack_from('>III', t, p); p += 20
                if p + 8 * noff > len(t): raise struct.error('offset list truncated')
                off = struct.unpack_from('>Q', t, p)[0] if noff else 0; p += 8 * noff
                l1 = struct.unpack_from('>I', t, p)[0]
                if p + 4 + l1 > len(t): raise struct.error('entry string 1 truncated')
                s1 = t[p + 4:p + 4 + l1].decode('latin1'); p += 4 + l1
                l2 = struct.unpack_from('>I', t, p)[0]
                if p + 4 + l2 + 8 > len(t): raise struct.error('entry string 2 or trailer truncated')
                s2 = t[p + 4:p + 4 + l2].decode('latin1'); p += 4 + l2 + 8
                # Version 5 archives can store either (name, directory) or (directory, name).
                # Only .fxb entries are read, so check the suffix (works even for empty or slashless directories).
                d, fname = (s2, s1) if ver == 5 and not s2.endswith('.fxb') else (s1, s2)
                name = f'{d}/{fname}' if d and not d.endswith('/') else d + fname
            except struct.error: red(f'{label}: entry {i} of {n} runs past the IPK table ({len(t) + hdr_len:#x} bytes): not the layout of a version {ver} archive')
            if not name.endswith('.fxb') or '/shaders_dev/' in '/' + name: continue
            f.seek(base + off); b = f.read(csize or size)
            if len(b) != (csize or size): red(f'{label}/{name}: the entry at {base + off:#x} runs past the end of the archive')
            if csize:
                try: b = zlib.decompress(b)
                except zlib.error as e: red(f'{label}/{name}: invalid zlib stream ({e})')
            if len(b) != size: red(f'{label}/{name}: {len(b)} bytes decoded, the entry says {size}')
            found = []
            _blob.scan_blob(b, f'{label}/{name}', found)
            if not found: found = _glslc.glslc_shaders(b, f'{label}/{name}', need=False)
            out += found

VU_APF = b'FPUV'   # Vector Unit's asset package ('.apf')

APF_HEADER = 0x3c

def fnv1a32(d):
    """FNV-1a, 32 bits: what Vector Unit's APF packages check their header, directory and entries with"""
    h = 0x811c9dc5
    for c in d: h = (h ^ c) * 0x01000193 & 0xffffffff
    return h

def apf_decompress(raw, usz, comp, where):
    """One APF entry's data: compression 0 = stored, 1 = zlib, 5 = one LZ4 block. None for another compression (the caller counts them in one [WARN] per package)"""
    if comp == 0:
        if len(raw) != usz: red(f'{where}: {len(raw):#x} stored bytes, the entry says {usz:#x}')
        return raw
    if comp == 1:
        # RFC 1951 deflate max expansion is 1032:1 (258 bytes per 2-bit match); reject an inflated-size bomb before decoding.
        if usz > 1032 * len(raw): red(f'{where}: {usz:#x} bytes from {len(raw):#x} stored is more than a zlib stream can hold (1032 to 1)')
        dec = zlib.decompressobj()
        try: m = dec.decompress(raw, usz + 1)
        except zlib.error as e: red(f'{where}: invalid zlib stream ({e})')
        if not dec.eof or dec.unused_data or len(m) != usz:
            red(f'{where}: {len(m):#x} bytes decoded, the entry says {usz:#x}')
        return m
    if comp == 5:
        try: return lz4_block(raw, usz)
        except ValueError as e: red(f'{where}: {e}')
    return None

def apf_entries(f, size, label):
    """The directory of a Vector Unit APF package (Beach Buggy Racing 2: Island Adventure, 0100C43012344000: one 343 MB Assets.apf of 7,749 entries). Little-endian header of 0x3c bytes:
    'FPUV', u32 version (7), u32 directory offset, u32 entry count, u32 directory length, u32 FNV-1a of the directory, the platform's name ('Switch', 32 bytes NUL-padded), u32 FNV-1a of
    the 0x38 bytes before it. Per entry: its name ('<asset type>/<asset path>', NUL-terminated), u32 offset, u32 length, u32 stored length, u32 FNV-1a of the decoded data, u16 the asset
    type's version, u16 compression (apf_decompress). 'Assets/AssetData' (zlib) lists every asset by type, without offsets.
    → [(name, offset, length, stored length, compression)], every non-empty entry checked to lie in [APF_HEADER, size] without overlapping the directory [at, at + dlen)"""
    h = f.read(APF_HEADER)
    if len(h) < APF_HEADER: red(f'{label}: {len(h)} bytes, shorter than a Vector Unit APF header ({APF_HEADER:#x})')
    if h[:4] != VU_APF: red(f'{label}: magic {h[:4]!r}, not a Vector Unit APF package ({VU_APF!r})')
    ver, at, n, dlen, dsum = struct.unpack_from('<5I', h, 4)
    if ver != 7: red(f'{label}: Vector Unit APF version {ver} (only version 7 is read)')
    if fnv1a32(h[:0x38]) != struct.unpack_from('<I', h, 0x38)[0]: red(f'{label}: the APF header does not match its FNV-1a sum')
    if at < APF_HEADER or at > size or dlen > size - at: red(f'{label}: the APF directory ({dlen:#x} bytes at {at:#x}) lies outside the file ({size:#x} bytes)')
    if n > dlen // 21: red(f'{label}: the APF directory lists {n} entries, more than fit in its {dlen:#x} bytes')
    f.seek(at); t = f.read(dlen)
    if len(t) != dlen or fnv1a32(t) != dsum: red(f'{label}: the APF directory does not match its FNV-1a sum')
    dend = at + dlen
    p, es = 0, []
    for i in range(n):
        e = t.find(b'\0', p)
        if e < 0 or e + 21 > len(t): red(f'{label}: entry {i} of {n} runs past the APF directory ({dlen:#x} bytes)')
        name = t[p:e].decode('utf-8', 'replace')
        off, usz, csz, _sum, _ver, comp = struct.unpack_from('<4I2H', t, e + 1)
        if csz and (off < APF_HEADER or off > size or csz > size - off or (off < dend and at < off + csz)):
            red(f'{label}/{name}: its {csz:#x} stored bytes at {off:#x} lie outside the APF data ({APF_HEADER:#x}..{size:#x}, directory {at:#x}..{dend:#x})')
        es.append((name, off, usz, csz, comp)); p = e + 21
    if p != len(t): red(f'{label}: {len(t) - p} bytes after the {n} entries of the APF directory')
    return es

def apf_shaders_f(f, size, label, out):
    """Read and scan one Vector Unit APF package from an open binary stream f of length size, entry by entry without reading the package whole."""
    other = collections.Counter()
    seen = set()
    for name, off, usz, csz, comp in apf_entries(f, size, label):
        if not usz and not csz: continue
        if comp not in (0, 1, 5): other[comp] += 1; continue
        span_key = (off, usz, csz, comp)
        if span_key in seen: continue
        seen.add(span_key)
        where = f'{label}/{name}'
        if csz:
            f.seek(off); raw = f.read(csz)
        else:
            raw = b''
        if len(raw) != csz: red(f'{where}: short read ({len(raw):#x} of {csz:#x} bytes)')
        m = apf_decompress(raw, usz, comp, where)
        if m is None: continue
        found = []
        _blob.scan_blob(m, where, found)
        if not found and GLSLC_MAGIC in m: found = _glslc.glslc_shaders(m, where, need=False)
        out += found
    if other:
        print(f'[WARN] {label}: {sum(other.values())} entries not read, their compression (' + ', '.join(f'{c} × {k}' for c, k in sorted(other.items())) +
              ') is not one this reader knows (0 = stored, 1 = zlib, 5 = LZ4)', flush=True)

def apf_shaders(path, rel, out):
    """The entries of a Vector Unit APF package (apf_entries), each decoded and scanned like a file. Beach Buggy Racing 2's shaders are its 233 VuShaderAsset entries (LZ4): a small header,
    then whole GLSLC outputs of a vertex and a pixel program each. No asset type is relied on; the package is read entry by entry, never whole"""
    with open(path, 'rb') as f:
        size = f.seek(0, 2); f.seek(0)
        apf_shaders_f(f, size, f'/{rel}', out)

CPK = b'CPK '

def cpk_jobs(files, parts=64):
    """Every entry of every CRI CPK archive in ranges of about equal length (Bayonetta 2: six in the RomFS root, 9.5 GB, 6,091 files, 12 GB of them CRILAYLA-compressed; its shaders are BNSH
    files in shader.dat, shader2.dat and shadereff.dat, but no file name is relied on). → ([(path, rel, entries), …], the CPK paths)"""
    import cpk
    with_head = []
    for p, r in files:
        if p.lower().endswith('.cpk'):
            with open(p, 'rb') as f: h = f.read(4)
            if h != CPK: continue
            try: with_head.append((p, r, cpk.files(p)))
            except (ValueError, struct.error, KeyError, UnicodeDecodeError) as e:   # a layout cpk.py does not read: scanned as a loose file, as before CPKs were read (13 Sentinels and Catherine: Full Body were not checked)
                print(f'[RED] /{r}: the CPK cannot be read ({e}); scanned as one file', flush=True)
    jobs, step = [], sum(e[3] for _, _, es in with_head for e in es) / parts
    for p, r, es in with_head:
        cur, size = [], 0
        for e in es:
            cur.append(e); size += e[3]
            if size >= step: jobs.append((p, r, tuple(cur))); cur, size = [], 0
        if cur: jobs.append((p, r, tuple(cur)))
    return jobs, {p for p, _, _ in with_head}

def cpk_shaders(path, rel, ents, out, trees):
    """Scan CPK entries, including Unity asset bundles, and return their pass pairs and entries needing borrowed trees."""
    import cpk, unityfs
    pairs, deferred = set(), []
    for e in ents:
        try: d = cpk.read(path, e)
        except (ValueError, IndexError) as x:   # a compression cpk.py does not decode: the entry is left out, and the split goes on
            print(f'[RED] /{rel}/{e[0]}: {x}; not scanned', flush=True); continue
        where = f'/{rel}/{e[0]}'
        asset = unity_asset(d) if _eng.COMMON is not None else None
        if asset is None:
            _blob.scan_blob(d, where, out)
            continue
        member = []
        try: pairs |= unity_shaders(asset, where, member, trees)
        except unityfs.NoTree:
            deferred.append(e)
            continue
        out.extend(member)
    return pairs, deferred

MDB1 = b'MDB1'   # job tag: Media.Vision's MVGL archives (mvgl.py)

def mvgl_stem(name):
    """Media.Vision MVGL paired shader stem: '<stem>_vp.shad' → (stem, 'vs'), '<stem>_fp.shad' → (stem, 'ps'), else None."""
    low = name.lower()
    if low.endswith(('_vp.shad', '_fp.shad')):
        stem = name[:-8]
        if stem and not stem.endswith(('\\', '/')):
            return stem, 'vs' if low.endswith('_vp.shad') else 'ps'
    return None

def mvgl_jobs(files, parts=64):
    """The .shad entries of every Media.Vision MVGL archive (MDB1, wide LZ4 or legacy doboz, mvgl.py), in balanced batches. Non-shader entries are skipped so multi-GB geometry/texture archives are not decompressed; matched <stem>_vp.shad / <stem>_fp.shad entries stay in the same batch for pairing."""
    import mvgl
    found, consumed, errors = [], set(), []
    for path, rel in files:
        try:
            with mvgl.Archive(path) as a:
                entries = [(nm, off, n, cn) for nm, (off, n, cn) in sorted(a.files.items()) if nm.lower().endswith('.shad')]
                wide = a.wide
        except (ValueError, OSError, struct.error, UnicodeDecodeError) as e:
            errors.append((path, rel, (MDB1, None, f'/{rel}: the MVGL cannot be read ({e})'))); consumed.add(path); continue
        consumed.add(path)
        if entries: found.append((path, rel, wide, entries))
    jobs, step = errors, max(sum(e[2] for _, _, _, es in found for e in es) // parts, 1)
    for path, rel, wide, entries in found:
        groups = collections.defaultdict(list)
        for e in entries:
            key = mvgl_stem(e[0])
            groups[(key[0], 0) if key is not None else (e[0], 1)].append(e)
        batch, size = [], 0
        for _, group_entries in sorted(groups.items()):
            batch.extend(group_entries); size += sum(e[2] for e in group_entries)
            if size >= step: jobs.append((path, rel, (MDB1, wide, tuple(batch)))); batch, size = [], 0
        if batch: jobs.append((path, rel, (MDB1, wide, tuple(batch))))
    return jobs, consumed

def mvgl_shaders(path, rel, wide, entries, out):
    """A batch of MVGL .shad entries (mvgl_jobs), each decoded and scanned as a shader container; returns same-archive (<stem>_vp.shad, <stem>_fp.shad) pairs whose decoded stages match."""
    import mvgl
    stems = collections.defaultdict(lambda: {'vs': set(), 'ps': set()})
    with open(path, 'rb') as f:
        for nm, off, n, cn in entries:
            try: d = mvgl.read_entry(f, off, n, cn, wide)
            except (ValueError, OSError) as e: red(f'/{rel}/{nm}: {e}')
            before = len(out)
            _blob.scan_blob(d, f'/{rel}/{nm}', out)
            key = mvgl_stem(nm)
            added = out[before:]
            if key is not None and len(added) == 1 and added[0][1] == key[1] and '#NXSH@' in added[0][0]:
                stems[key[0]][key[1]].add(skey(added[0][2], added[0][3]))
    return {(v, p) for stg in stems.values() for v in stg['vs'] for p in stg['ps']}

CASC = 'CASC'   # job tag of a range of one CASC archive's files (casc_jobs)

def casc_jobs(files, parts=64):
    """Blizzard's CASC as Diablo II: Resurrected ships it (casc.py: archives <chunk>-<archive>.data listed by text manifests, 8.4 GB in 1.0.34): the current build's files, by archive, in
    ranges of about equal stored length. → ([(archive path, rel, (CASC, ((file ID, archive, offset, stored, decoded, encoding), …))), …], the archives taken: they hold nothing a loose scan reads)"""
    import casc
    jobs, taken = [], set()
    for d in sorted({os.path.dirname(p) for p, _ in files if os.path.basename(p) == 'build_key.txt'}):
        if not casc.is_casc(d): continue
        rel_of = {p: r for p, r in files if os.path.dirname(p) == d}
        try: es = casc.files(d)
        except casc.Error as e: print(f'[RED] {d}: {e}; its archives are scanned as loose files', flush=True); continue
        by = collections.defaultdict(list)
        for e in es: by[os.path.join(d, e[1])].append(e)
        if lost := [a for a in by if a not in rel_of]: red(f'{d}: the manifest names archive {os.path.basename(lost[0])}, which the RomFS lacks')
        step = sum(e[3] for e in es) / parts
        for a in sorted(by):
            cur, size = [], 0
            for e in sorted(by[a], key=lambda e: e[2]):
                cur.append(e); size += e[3]
                if size >= step: jobs.append((a, rel_of[a], (CASC, tuple(cur)))); cur, size = [], 0
            if cur: jobs.append((a, rel_of[a], (CASC, tuple(cur))))
        taken |= {p for p in rel_of if p.endswith('.data')}
    return jobs, taken

def casc_shaders(path, rel, ents, out):
    """A range of one CASC archive's files (casc_jobs), each decoded and scanned like a loose file (Diablo II: Resurrected's shaders are SHAD containers, shad_shaders). Labels: /<folder>/<file ID>"""
    import casc
    with open(path, 'rb') as f:
        for e in ents:
            label = f'/{os.path.dirname(rel)}/{e[0]}'
            try: d = casc.read(f, e)
            except (casc.Error, zlib.error) as x: print(f'[RED] {label}: {x}; not scanned', flush=True); continue
            _blob.scan_blob(d, label, out)

CRA = b'CRA.'

def boot_nros():
    """The NROs captured from a boot (DM_NRO_DIR, which the NSP script sets), sorted; none without it. The folder is escaped: it lies in the NSP folder, whose name often has
    brackets (`Game [id][v0]`), and glob would read them as a character class and find nothing"""
    d = os.environ.get('DM_NRO_DIR')
    return sorted(glob.glob(os.path.join(glob.escape(d), '*.nro'))) if d else []

def cra_jobs(files, parts=64):
    """Every file of Camelot's archive in ranges of about equal length (Mario Tennis Fever: the whole game in rom:/42, 8,671 files, 7.6 GB; cra.py). Its index is in the NRO the game decodes at run time,
    which DM_NRO_DIR holds (the NSP script's capture). → ([(path, rel, entries), …], the archive paths)"""
    jobs, arcs = [], set()
    for p, r in files:
        with open(p, 'rb') as f: h = f.read(4)
        if h != CRA: continue
        import cra
        idx = None
        for n in boot_nros():
            try: idx = cra.index(open(n, 'rb').read()); break
            except cra.Error: continue
        if idx is None: red(f'/{r}: a CRA archive, and no NRO in DM_NRO_DIR ({os.environ.get("DM_NRO_DIR")}) holds its file table')
        es = idx.files()
        step = sum(e[2] for e in es) / parts
        cur, size = [], 0
        for e in es:
            cur.append(e); size += e[2]
            if size >= step: jobs.append((p, r, tuple(cur))); cur, size = [], 0
        if cur: jobs.append((p, r, tuple(cur)))
        arcs.add(p)
    return jobs, arcs

def cra_shaders(path, rel, ents, out):
    """A range of a CRA archive's files, unscrambled and scanned like loose files; sound and movies (their magics: FSTM, EBML) are left out by their first block, as unscrambling is the slow part"""
    import cra
    with open(path, 'rb') as f:
        for e in ents:
            where = f'/{rel}/{e[1]}'
            try:
                if cra.head(f, e)[:4] in (b'FSTM', b'\x1aE\xdf\xa3'): continue
                d = cra.undo(cra.read(f, e))
            except cra.Error as x: red(f'{where}: {x}')
            _blob.scan_blob(d, where, out)

def zip_jobs(files, parts=64):
    """Every member of every zip archive in ranges of about equal length (Portal: the whole game in game.zip, 41,416 members, 4.6 GB inflated, Deflate or stored; its GLSLC outputs are the
    221 nxcontent/nvsb/*.nvsb files, but no name is relied on). → ([(path, rel, (ZIP, members)), …], the zip paths). An archive zipfile cannot read is scanned as one file, as before"""
    import zipfile
    zs, claimed = [], set()
    for p, r in files:
        with open(p, 'rb') as f: h = f.read(4)
        if h not in (ZIP, VZIP, OCTANE_ZIP): continue   # VZIP: Star Fox's data.zip; OCTANE_ZIP: Avalanche Octane's indexed zips
        try:
            with open(p, 'rb') as source, open_zip(source) as z:
                infos = [i for i in z.infolist() if not i.is_dir()]
                if h == OCTANE_ZIP:
                    claimed.add(p)
                    names = {i.filename for i in infos}
                    listed = set()
                    if 'shaderPrograms.list' in names:
                        listed = {s for s in z.read('shaderPrograms.list').decode('utf-8', 'replace').split('\0') if s}
                        missing = listed - names
                        if missing: red(f'/{r}/shaderPrograms.list: lists missing member(s) {sorted(missing)[:3]}')
                    entries = [(i.filename, i.file_size) for i in infos if i.filename in listed or i.filename.lower().endswith(OCTANE_SHADER_EXTS)]
                    if not entries: continue
                else:
                    entries = [(i.filename, i.file_size) for i in infos]
                zs.append((p, r, entries))
        except (zipfile.BadZipFile, OSError, ValueError) as e: print(f'[RED] /{r}: the zip cannot be read ({e}); scanned as one file', flush=True)
    # Saber's Switch / Switch 2 titles pack all shaders in .sdc caches inside .pak ZIPs while other
    # .pak ZIPs hold tens of gigabytes of textures (.pct) and geometry (.stg). When any ZIP holds a
    # Saber .sdc cache, claim all those ZIPs and schedule only their .sdc members.
    if any(saber_sdc_kind(nm) for _, _, es in zs for nm, _ in es):
        claimed |= {p for p, _, _ in zs}
        zs = [(p, r, [(nm, n) for nm, n in es if nm.lower().endswith('.sdc')]) for p, r, es in zs]
        zs = [(p, r, es) for p, r, es in zs if es]
    jobs, step = [], sum(n for _, _, es in zs for _, n in es) / parts
    for p, r, es in zs:
        cur, size = [], 0
        for nm, n in es:
            cur.append(nm); size += n
            if size >= step: jobs.append((p, r, (ZIP, tuple(cur)))); cur, size = [], 0
        if cur: jobs.append((p, r, (ZIP, tuple(cur))))
    return jobs, claimed | {p for p, _, _ in zs}

def zip_shaders(path, rel, names, out):
    """A range of zip members (zip_jobs), each inflated and scanned like a loose file: scan_blob, then whole GLSLC outputs (Portal's .nvsb files: a 0x60-byte 'NVSB' header, then one
    GLSLC output of a vertex and a pixel shader)"""
    with open(path, 'rb') as source, open_zip(source) as z:
        source.seek(0)
        viper = source.read(4) == VZIP
        for nm in names:
            # CryEngine terrain tiles contain two dimensions and RGB pixels. Identify
            # them before inflating the body (Crysis 3 ships a short Canyon tile).
            if os.path.basename(rel).lower() == 'terraintexture.pak' and re.fullmatch(r'tile\d+_\d+\.raw', nm):
                info = z.getinfo(nm)
                if info.file_size > 8:
                    with z.open(info) as tile: width, height = struct.unpack('<II', tile.read(8))
                    if info.file_size == 8 + 3 * width * height: continue
            d = zip_member(z, nm, viper)
            label = f'/{rel}/{nm}'
            sdc = saber_sdc_kind(nm)
            if sdc is not None:
                out.extend(saber_sdc_shaders(d, label, combined=sdc == 'combined'))
                continue
            n = len(out)
            _blob.scan_blob(d, label, out)
            if len(out) == n and d[:4] != b'MSHD' and GLSLC_MAGIC in d: out.extend(_glslc.glslc_shaders(d, label, need=False))

FALCOM_PKA = bytes.fromhex('0dcff77f')   # PH3/Falcom deduplicated package archive ('.pka', magic 0x7ff7cf0d)

FALCOM_SKIP_EXT = ('.dds.phyre', '.dae.phyre', '.xml')   # textures, Collada meshes and asset manifests inside Falcom .pkg / .pka archives

def falcom_decompress(raw, usz, flags, where):
    """Decompress one Falcom .pkg / .pka entry: flags 0 = stored, 1 = raw LZ4 block, 0x10 = zstd frame.
    Returns bytes on success, None for an unknown storage flag (caller logs one [WARN] per archive), or red() on corrupt/oversized data."""
    if flags == 0:
        if len(raw) != usz: red(f'{where}: {len(raw):#x} stored bytes, the entry says {usz:#x}')
        return bytes(raw)
    if flags == 1:
        try: return lz4_block(raw, usz)
        except ValueError as e: red(f'{where}: {e}')
    if flags == 0x10:
        if raw[:4] != ZSTD_MAGIC: red(f'{where}: flags 0x10 entry does not start with a zstd frame')
        try: return zstd_block(raw, usz)
        except zstd_mod().ZstdError as e: red(f'{where}: invalid zstd frame ({e})')
    return None

def falcom_pkg(d):
    """Nihon Falcom's package ('.pkg', no magic). Layout: u32 0, u32 entry count n, n × 0x50-byte entries {+0 name (64 bytes NUL-padded), +0x40 u32 length, u32 stored length,
    u32 offset from file start, u32 flags}, then the data with the first entry starting right after the table (8 + 0x50 * n). Seen with flags 1 (LZ4 block, CLE Switch ports
    holding BNSH) and 0x10 (zstd, PH3/NISA Trails into Reverie 01008CB0156BC000: 213 loose .pkg files holding RYHP GLSLC shaders); flags 9 with stored length 0 = external data.
    → [(name, length, stored length, offset, flags)] when d matches the table invariants, else None."""
    if len(d) < 8 + 0x50: return None
    zero, n = struct.unpack_from('<II', d, 0)
    if zero or not n or n > (len(d) - 8) // 0x50: return None
    table_end = 8 + 0x50 * n
    if struct.unpack_from('<I', d, 8 + 0x48)[0] != table_end: return None   # checked before reading the table: plain files starting with u32 0 exit here
    es = []
    for o in range(8, table_end, 0x50):
        usz, csz, off, fl = struct.unpack_from('<4I', d, o + 0x40)
        if off > len(d) or csz > len(d) - off or (csz and off < table_end): return None
        es.append((bytes(d[o:o + 0x40]).split(b'\0', 1)[0].decode('utf-8', 'replace'), usz, csz, off, fl))
    return es

def falcom_pkg_shaders(d, entries, label, out):
    """Scan each non-skipped entry of a Falcom .pkg archive through scan_blob. Unknown flags with data are skipped with one [WARN] per package."""
    other = collections.Counter()
    for name, usz, csz, off, fl in entries:
        if not csz or name.lower().endswith(FALCOM_SKIP_EXT): continue
        entry_label = f'{label}/{name}'
        m = falcom_decompress(d[off:off + csz], usz, fl, entry_label)
        if m is None: other[fl] += 1; continue
        before = len(out)
        _blob.scan_blob(m, entry_label, out)
        if len(out) == before and m[:4] == GLSLC_MAGIC: out.extend(_glslc.glslc_shaders(m, entry_label, need=False))
    if other:
        print(f'[WARN] {label}: {sum(other.values())} entries not read, their storage flags (' +
              ', '.join(f'{f:#x} × {n}' for f, n in sorted(other.items())) +
              ') are not ones this reader knows (0 = stored, 1 = LZ4, 0x10 = zstd)', flush=True)

def falcom_pka_index(path, label):
    """PH3/Falcom deduplicated package archive ('.pka', magic 0x7ff7cf0d; Trails into Reverie 01008CB0156BC000's 8.09 GB data/asset/nx/assets.pka holds 14,915 virtual .pkg
    files / 83,768 unique zstd blobs, 5,710 of them .fx*.phyre shader archives). Layout: magic u32, pkg_count u32, pkg_count × {char[32] pkg_name, u32 entry_count,
    entry_count × {char[64] name, u8[32] sha256}}, file_count u32, file_count × {u8[32] sha256, u64 offset, u32 csz, u32 usz, u32 flags}, then data blobs.
    Returns deduplicated non-skipped [(pkg_name, entry_name, offset, csz, usz, flags)] after validating all archive bounds."""
    with open(path, 'rb') as f:
        size = f.seek(0, 2); f.seek(0)
        if size < 12: red(f'{label}: PKA archive is shorter than its header ({size} bytes)')
        magic, pkg_count = struct.unpack('<4sI', f.read(8))
        if magic != FALCOM_PKA: red(f'{label}: PKA header magic {magic.hex()}, expected {FALCOM_PKA.hex()}')
        if pkg_count > (size - 12) // 36: red(f'{label}: PKA header lists {pkg_count} packages, more than fit in the archive')
        names = {}
        for i in range(pkg_count):
            hdr = f.read(36)
            if len(hdr) != 36: red(f'{label}: PKA package {i} header runs past the end of the archive')
            pnm = hdr[:32].split(b'\0', 1)[0].decode('utf-8', 'replace')
            ecnt = struct.unpack_from('<I', hdr, 32)[0]
            if ecnt > (size - f.tell()) // 96: red(f'{label}: PKA package {pnm} lists {ecnt} entries, more than fit in the archive')
            raw = f.read(ecnt * 96)
            if len(raw) != ecnt * 96: red(f'{label}: PKA package {pnm} entries run past the end of the archive')
            for o in range(0, len(raw), 96):
                enm = raw[o:o + 64].split(b'\0', 1)[0].decode('utf-8', 'replace')
                if enm.lower().endswith(FALCOM_SKIP_EXT): continue
                names.setdefault(raw[o + 64:o + 96], (pnm, enm))
        cnt_raw = f.read(4)
        if len(cnt_raw) != 4: red(f'{label}: PKA file table count runs past the end of the archive')
        file_count = struct.unpack('<I', cnt_raw)[0]
        if file_count > (size - f.tell()) // 52: red(f'{label}: PKA file table lists {file_count} files, more than fit in the archive')
        ft_raw = f.read(file_count * 52)
        if len(ft_raw) != file_count * 52: red(f'{label}: PKA file table runs past the end of the archive')
        ft_end = f.tell()
        entries = []
        for o in range(0, len(ft_raw), 52):
            off, csz, usz, fl = struct.unpack_from('<QIII', ft_raw, o + 32)
            if csz and (off < ft_end or off > size or csz > size - off):
                red(f'{label}: PKA file entry {o // 52} ({csz:#x} bytes at {off:#x}) lies outside archive data ({ft_end:#x}..{size:#x})')
            if not csz: continue
            who = names.get(ft_raw[o:o + 32])
            if who is not None: entries.append((who[0], who[1], off, csz, usz, fl))
    return entries

def falcom_pka_jobs(files, parts=64):
    """Shard deduplicated Falcom .pka entries across pool workers by compressed size, without loading multi-GB archives into memory."""
    found, consumed, errors = [], set(), []
    for p, r in files:
        consumed.add(p)
        try: entries = falcom_pka_index(p, '/' + r)
        except (SystemExit, ValueError, OSError, struct.error) as e:
            errors.append((p, r, (FALCOM_PKA, None, unreadable_why(e, r)))); continue
        found.append((p, r, entries))
    jobs, step = errors, max(sum(e[3] for _, _, es in found for e in es) // parts, 1)
    for p, r, entries in found:
        cur, size = [], 0
        for e in entries:
            cur.append(e); size += e[3]
            if size >= step: jobs.append((p, r, (FALCOM_PKA, tuple(cur)))); cur, size = [], 0
        if cur: jobs.append((p, r, (FALCOM_PKA, tuple(cur))))
    return jobs, consumed

def falcom_pka_shaders(path, rel, entries, out):
    """Read and scan one shard of deduplicated Falcom .pka entries."""
    other = collections.Counter()
    with open(path, 'rb') as f:
        for pnm, enm, off, csz, usz, fl in entries:
            entry_label = f'/{rel}/{pnm}/{enm}'
            f.seek(off); raw = f.read(csz)
            if len(raw) != csz: red(f'{entry_label}: short read ({len(raw):#x} of {csz:#x} bytes)')
            m = falcom_decompress(raw, usz, fl, entry_label)
            if m is None: other[fl] += 1; continue
            before = len(out)
            _blob.scan_blob(m, entry_label, out)
            if len(out) == before and m[:4] == GLSLC_MAGIC: out.extend(_glslc.glslc_shaders(m, entry_label, need=False))
    if other:
        print(f'[WARN] /{rel}: {sum(other.values())} entries not read, their storage flags (' +
              ', '.join(f'{f:#x} × {n}' for f, n in sorted(other.items())) +
              ') are not ones this reader knows (0 = stored, 1 = LZ4, 0x10 = zstd)', flush=True)

SHIFT_PKH = b'PKH\0'   # Shift / Marvelous big-endian pack index ('.pkh' paired with '.pk'; GOD EATER 3)

SHIFT_PKH_SKIP = (b'BNTX', b'@UTF', b'AFS2', b'@EFF', b'<?xm', b'\xff\xfeT\x00', b'80AE', b'BLP\0', b'TTBI')

def shift_pkh_index(pkh_path, pk_path, label):
    """Shift / Marvelous '.pkh' + '.pk' archive (GOD EATER 3: archive00.pk / archive_patch10.pk hold 503 KPKy .csp shader containers with 3,018 BNSH blocks).
    Layout of .pkh: big-endian magic 'PKH\\0', u32 entry_count, then entry_count × 24-byte {u32 hash, u32 flags, u64 offset, u32 usize, u32 csize}.
    csize > 0 entries are zlib-compressed; csize == 0 entries are stored verbatim of length usize."""
    with open(pkh_path, 'rb') as f:
        pkh = f.read()
    if len(pkh) < 8: red(f'{label}: PKH index is shorter than its header ({len(pkh)} bytes)')
    magic, count = struct.unpack_from('>4sI', pkh, 0)
    if magic != SHIFT_PKH: red(f'{label}: PKH header magic {magic.hex()}, expected {SHIFT_PKH.hex()}')
    need = 8 + count * 24
    if len(pkh) != need: red(f'{label}: PKH index is {len(pkh)} bytes, expected {need} for {count} entries')
    pk_size = os.path.getsize(pk_path)
    entries = []
    for i in range(count):
        h, flg, off, usize, csize = struct.unpack_from('>IIQII', pkh, 8 + i * 24)
        if flg: red(f'{label}: PKH entry {i} has unexpected flags {flg:#x}')
        stored = csize if csize else usize
        if stored and (off > pk_size or stored > pk_size - off):
            red(f'{label}: PKH entry {i} ({stored:#x} bytes at {off:#x}) lies outside .pk ({pk_size:#x} bytes)')
        if usize: entries.append((i, h, off, usize, csize))
    return entries

def shift_pkh_jobs(files, heads, parts=64):
    """Shard Shift / Marvelous .pkh / .pk entries across pool workers without linearly scanning multi-GB compressed .pk blobs."""
    by_path = dict(files)
    found, consumed, errors = [], set(), []
    for p, r in files:
        if heads.get(p, b'')[:4] != SHIFT_PKH or not p.lower().endswith('.pkh'): continue
        pk_path = p[:-1]
        if pk_path not in by_path: continue
        pk_rel = by_path[pk_path]
        consumed.add(p); consumed.add(pk_path)
        pfs_path = p[:-4] + ('.PFS' if p[-4:] == '.PKH' else '.pfs')
        if pfs_path in by_path: consumed.add(pfs_path)
        try: entries = shift_pkh_index(p, pk_path, '/' + r)
        except (SystemExit, ValueError, OSError, struct.error) as e:
            errors.append((pk_path, pk_rel, (SHIFT_PKH, None, unreadable_why(e, r)))); continue
        found.append((pk_path, pk_rel, entries))
    total = sum(len(es) for _, _, es in found)
    jobs, step = errors, max(total // parts, 1)
    for pk_path, pk_rel, entries in found:
        for i in range(0, len(entries), step):
            jobs.append((pk_path, pk_rel, (SHIFT_PKH, tuple(entries[i:i + step]))))
    return jobs, consumed

def shift_pkh_shaders(path, rel, entries, out):
    """Read and scan one shard of Shift / Marvelous .pk entries, peeking compressed headers to skip textures, audio and text."""
    with open(path, 'rb') as f:
        for idx, h, off, usize, csize in entries:
            entry_label = f'/{rel}#{idx}:{h:08x}'
            f.seek(off)
            if csize:
                head_raw = f.read(min(csize, 512))
                try: head = zlib.decompressobj().decompress(head_raw, 16)
                except zlib.error: head = b''
                if head[:4] in SHIFT_PKH_SKIP: continue
                if len(head_raw) < csize:
                    f.seek(off); raw = f.read(csize)
                else:
                    raw = head_raw
                if len(raw) != csize: red(f'{entry_label}: short read ({len(raw):#x} of {csize:#x} bytes)')
                try: m = zlib.decompress(raw)
                except zlib.error as e: red(f'{entry_label}: zlib error: {e}')
                if len(m) != usize: red(f'{entry_label}: inflated to {len(m):#x} bytes, expected {usize:#x}')
            else:
                head = f.read(min(usize, 16))
                if head[:4] in SHIFT_PKH_SKIP: continue
                if len(head) < usize:
                    f.seek(off); m = f.read(usize)
                else:
                    m = head
                if len(m) != usize: red(f'{entry_label}: short read ({len(m):#x} of {usize:#x} bytes)')
            _blob.scan_blob(m, entry_label, out)

NLG_DICT = bytes.fromhex('5824f3a9')

def nlg_dict(d, label):
    """Next Level Games' archive index (Luigi's Mansion 3: '<name>.dict' beside '<name>.data', every RomFS file but the Wwise banks): u32 magic 0xa9f32458, u8 4, u8 1, u8 compressed,
    u8 0, u32 the largest stored chunk, u8 chunk count, u8 record count, u8 name count, u8 0; then one 0x18-byte record per variant {u32 hash, u16 top-level entry count of its
    table, u16, u8 chunk of each of its 16 sections (0 = none)}, one 0x10-byte chunk per piece of data {u32 offset, u32 length, u32 stored length (one zlib stream), u16 alignment
    (log2 in the low 5 bits), u8 file, u8 GPU memory}, and the file names ('.data', '.debug', '.nxpc'). Record v's own entry table is chunk v: 12 bytes per entry {u32 kind (bit 31: a
    list of w1 entries from entry w2; bits 27..30 section; bits 22..26 log2 alignment), u32 length, u32 offset in the section}. The game reads the archive in main+0x1ba00 (Luigi's
    Mansion 3 1.4.0). → (compressed, records [(top, chunks)], chunks [(offset, length, stored, file)], file names)"""
    nchunk, nrec = (d[0xc], d[0xd]) if len(d) >= 0x10 else (0, 0)
    co = 0x10 + 0x18 * nrec
    # The layout above, checked before it is read: Mario Strikers: Battle League's (another revision, PR #282) stopped the split with an IndexError that named no file
    if len(d) < co + 0x10 * nchunk or nrec > nchunk or any(c >= nchunk for i in range(nrec) for c in d[0x18 + 0x18 * i:0x28 + 0x18 * i]):
        red(f'{label}: the index ({len(d):#x} bytes, header {d[4:0x10].hex(" ")}) is not in the layout of Luigi\'s Mansion 3\'s archives, the only one nlg_dict reads')
    comp, nname = d[6], d[0xe]
    recs = [(struct.unpack_from('<H', d, 0x14 + 0x18 * i)[0], list(d[0x18 + 0x18 * i:0x28 + 0x18 * i])) for i in range(nrec)]
    chunks = [struct.unpack_from('<3I2xB', d, co + 0x10 * i) for i in range(nchunk)]
    names = d[co + 0x10 * nchunk:].split(b'\0')[:nname]
    return comp, recs, chunks, [n.decode('latin-1') for n in names]

def nlg_walk(tab, start, count, out):
    """The plain entries of a variant's table in the game's order (lists inline, depth first; main+0x1cbd0)"""
    for i in range(start, start + count):
        w0, w1, w2 = struct.unpack_from('<3I', tab, 12 * i)
        if w0 >> 31: nlg_walk(tab, w2, w1, out)
        else: out.append(i)

def nlg_patch_section(tab, order, s, old, body, cut, end, size):
    """An update's section s, rebuilt as the game does after loading the old one (main+0x1c8d0 and main+0x1cbd0, Luigi's Mansion 3 1.4.0): the entries of section s in table order are packed
    from the start of the section at their alignment, each taking its data from the old section (offsets below its length) or from the update's body (the rest, counted from the old length),
    and the entry's offset becomes the new one. The game does it in place and keeps a copy of old[cut:end] for the data the packing overwrites before it is read; this does the same"""
    buf = bytearray(max(len(old), size)); buf[:len(old)] = old
    keep, cur = bytes(old[cut:end]) if end else b'', 0
    for i in order:
        w0, n, src = struct.unpack_from('<3I', tab, 12 * i)
        if (w0 >> 27) & 0xf != s: continue
        al = 1 << ((w0 >> 22) & 0x1f) if w0 & 0x7c00000 else 1
        cur = (cur + al - 1) & -al
        if src >= len(old): buf[cur:cur + n] = body[src - len(old):src - len(old) + n]
        elif end and cut <= src < end: buf[cur:cur + n] = keep[src - cut:src - cut + n]
        elif src != cur: buf[cur:cur + n] = bytes(buf[src:src + n])
        struct.pack_into('<I', tab, 12 * i + 8, cur); cur += n
    return bytes(buf[:size])

def nlg1_shaders(d, stem, label, out):
    """Revision 1 (Luigi's Mansion 2 HD). Each bundle/variant names its entry table
    by chunk. Material records give offsets relative to the program chunk, identified
    by its HSOG header at the first record. Skip the unshipped debug file."""
    bundles, variants, files = field(d, '<HBB', 16, label)
    tables = 20 + 12 * variants
    start = tables + 4 * bundles * variants
    count = field(d, '<I', 8, label)[0]
    end = start + 16 * count
    if end > len(d): red(f'{label}: truncated NLG chunk table')
    if not files or not d.startswith(b'.data\0', end) or not os.path.exists(stem + '.data'): return
    chunks = list(struct.iter_unpack('<3I2xBx', d[start:end]))
    with open(stem + '.data', 'rb') as f:
        for i, (top, ci) in enumerate(struct.iter_unpack('<HH', d[tables:start])):
            if ci >= count: red(f'{label}: invalid NLG table chunk {ci}')
            pos, length, stored, file = chunks[ci]
            if file or stored: continue
            if top * 12 > length: red(f'{label}: truncated NLG entry table')
            f.seek(pos)
            table = f.read(top * 12)
            if len(table) != top * 12: red(f'{label}: short NLG table read')
            programs = [(size, off) for kind, size, off in struct.iter_unpack('<III', table) if kind & 0x803fffff == 0x1b400]
            if not programs: continue
            extent = max(off + size for size, off in programs)
            for base, limit, stored, file in chunks:
                if file or stored or limit < extent: continue
                f.seek(base + programs[0][1])
                if f.read(4) != b'HSOG': continue
                for size, off in programs:
                    f.seek(base + off)
                    nlg_hsog(f.read(size), f'{label}#HSOG{i}@{off:#x}', out)
                break
            else: red(f'{label}: missing HSOG program chunk')

def nlg_hsog(data, label, out):
    """One HSOG program: a 128-byte header, all code areas, then their controls in matching order."""
    if len(data) < 128 or data[:4] != b'HSOG': red(f'{label}: missing HSOG header')
    codes, controls = struct.unpack_from('<II', data, 8)
    p, c = 128, 128 + codes
    if not controls or c + controls != len(data): red(f'{label}: invalid HSOG lengths')
    while c < len(data):
        if c + 0x708 > len(data) or data[c:c + 4] != CTL_MAGIC: red(f'{label}: invalid HSOG control at {c:#x}')
        n = struct.unpack_from('<I', data, c + 0x20)[0]
        size = struct.unpack_from('<I', data, c + 0x704)[0]
        if n < 0x708 or c + n > len(data) or not size or p + size > 128 + codes: red(f'{label}: invalid HSOG stage lengths')
        ctl, code = data[c:c + n], data[p:p + size]
        st = _glslc.glslc_stage(ctl, code)
        if not st or check(label, st, ctl, code): red(f'{label}: invalid HSOG stage at {c:#x}')
        out.append((f'{label}#var', st, ctl, code))
        p += size
        c += n
    if p != 128 + codes: red(f'{label}: unused HSOG code')

def nlg_shaders(path, label, out):
    """Shaders of a Next Level Games archive (nlg_dict). Luigi's Mansion 3 keeps all 5,149 of the base game (5,317 in update 1.4.0) in init: section 8 of each variant starts with the control
    sections back to back (0x850 bytes each), section 7 with their code areas in the same order (a compute code area without a header), and the engine makes one program per stage. An update
    ships '<name>.patch' beside the unchanged archive: u64 the variants it patches (bit = record), u32 offset, stored and inflated length of its body (one zlib stream: 16 u32 section
    offsets, 16 u16 alignments, then each section's new data), then per patched variant (in record order) 0xd0 bytes {u32 offset, stored length and entry count of its new table (one zlib
    stream), u16 top-level entry count, u16, u32 new length of each of 16 sections, 16 u32 end and 16 u32 start of the old data the packing overwrites before reading it} (main+0x1bb60).
    Every variant whose files are in RomFS is read (the 13 even records; the odd ones point into '.nxpc', which is not shipped), and the shaders found pair by order (checked one by one)"""
    import zlib
    with open(path, 'rb') as f: d = f.read()
    stem = path[:-len('.dict')]
    if d[4:6] == b'\x01\x01': return nlg1_shaders(d, stem, label, out)
    if d[4:6] == NLG4_DICT: return nlg4_shaders(d, stem, label, out)
    comp, recs, chunks, names = nlg_dict(d, label)
    files = {i: open(stem + nm, 'rb').read() for i, nm in enumerate(names) if os.path.exists(stem + nm)}
    patch = open(stem + '.patch', 'rb').read() if os.path.exists(stem + '.patch') else None
    cache = {}
    def chunk(ci):
        if ci not in cache:
            off, n, stored, f = chunks[ci]
            raw = files[f][off:off + (stored if comp else n)]   # an archive stored as is keeps 0 there (Movies, flow)
            cache[ci] = zlib.decompressobj().decompress(raw) if comp else raw[:n]
            if len(cache[ci]) != n: red(f'{label}: chunk {ci} inflates to {len(cache[ci]):#x} bytes, the index says {n:#x}')
        return cache[ci]
    mask, body = 0, b''
    if patch:
        mask, (boff, bstored, bn) = struct.unpack_from('<Q', patch)[0], struct.unpack_from('<3I', patch, 8)
        body = zlib.decompress(patch[boff:boff + bstored])
        if len(body) != bn: red(f'{label}: the patch body inflates to {len(body):#x} bytes, its header says {bn:#x}')
        bsec = struct.unpack_from('<16I', body)
    def make_patched_section(sec, secs, tab, order, r):
        def _get(idx):
            if idx not in sec:
                old = chunk(secs[idx]) if secs[idx] else b''
                sec[idx] = nlg_patch_section(tab, order, idx, old, body[bsec[idx]:bsec[idx + 1] if idx < 15 else len(body)], r[36 + idx], r[20 + idx], r[4 + idx])
            return sec[idx]
        return _get

    def make_raw_section(secs):
        def _get(idx):
            return chunk(secs[idx])
        return _get

    for v, (top, secs) in enumerate(recs):
        if any(chunks[ci][3] not in files for ci in [v] + [c for c in secs if c]): continue   # a variant of a file the game does not ship
        if mask >> v & 1:
            assert patch is not None
            r = struct.unpack_from('<4I48I', patch, 0x18 + 0xd0 * bin(mask & ((1 << v) - 1)).count('1'))
            tab = bytearray(zlib.decompress(patch[r[0]:r[0] + r[1]]))
            if len(tab) != 12 * r[2]: red(f'{label}: variant {v} patch table has {len(tab)} bytes for {r[2]} entries')
            order = []; nlg_walk(tab, 0, r[3] & 0xffff, order)
            section = make_patched_section({}, secs, tab, order, r)
            live = [s for s in range(16) if r[4 + s]]
        else:
            section = make_raw_section(secs)
            live = [s for s in range(16) if secs[s]]
        for c in [s for s in live if section(s)[:4] == CTL_MAGIC]:
            ctls = section(c); n = struct.unpack_from('<I', ctls, 0x20)[0]
            for k in live:   # the section whose data pairs with every control section in turn: code areas back to back from its start
                if k == c: continue
                code, found, p, i = section(k), [], 0, 0
                while ctls[i * n:i * n + 4] == CTL_MAGIC:
                    ctl = ctls[i * n:(i + 1) * n]; ln = struct.unpack_from('<I', ctl, 0x704)[0]; cd = code[p:p + ln]
                    st = _glslc.glslc_stage(ctl, cd)
                    if not st or check(label, st, ctl, cd): found = None; break
                    found.append((f'{label}#NLG{v}:{c}@{i * n:#x}', st, ctl, cd)); p += ln; i += 1
                if found: out.extend(found); break
            else: red(f'{label}: variant {v} section {c} holds control sections, but no section of the variant holds their code areas in order')

NLG4_DICT, NLG4_PATCH = b'\x04\x04', b'\x04\x05'

NLG4_GROUP = [(1, 1), (2, 2), (1, 3), (2, 4)]   # (kind, number) of a shader's four entries

def nlg4_unzs(d):
    """zstd frames, decompressed as one stream (the zstd command is fed bytes so this also works inside a RomFS image). A '.data' pads some
    frames to 8 bytes (init.data: the third at 0x26688 after one ending at 0x26683) and the command stops at the padding, so each frame is measured and the zero gaps are left out"""
    frames, p = [], 0
    while p < len(d):
        if d[p:p + 4] == ZSTD_MAGIC: n = zstd_frame_len(d, p); frames.append(d[p:p + n]); p += n
        elif not d[p]: p += 1
        else: red(f'not a zstd frame at {p:#x} ({d[p:p + 8].hex(" ")})')
    return subprocess.run(['zstd', '-d', '-c', '-q'], input=b''.join(frames), capture_output=True, check=True).stdout

def nlg4_programs(idx):
    """The shader table of a revision-4 index: 12-byte entries {u8 kind (1 code area, 2 control section), u16 type, u8 number, u32 length, u32 offset in its section}, four per shader
    numbered 1 to 4 (1 its code area, 2 its control section; 3 and 4 the same kinds in the '.debug' / '.nxpc' files, which are not shipped: offset 0xffffffff in a patch), all of one type
    (0x0db4 in Mario Strikers: Battle League), found by its first group.
    → [(code length, code offset, control length, control offset)]"""
    for p in range(0, len(idx) - 48, 4):
        e = [struct.unpack_from('<3I', idx, p + 12 * k) for k in range(4)]
        if [(w0 & 0xff, w0 >> 24) for w0, _, _ in e] == NLG4_GROUP and len({w0 >> 8 & 0xffff for w0, _, _ in e}) == 1 and 0x760 <= e[1][1] <= 0x880: break
    else: return []
    kind, out = e[0][0] >> 8 & 0xffff, []
    while p + 48 <= len(idx):
        e = [struct.unpack_from('<3I', idx, p + 12 * k) for k in range(4)]
        if [(w0 & 0xff, w0 >> 24) for w0, _, _ in e] != NLG4_GROUP or any(w0 >> 8 & 0xffff != kind for w0, _, _ in e): break
        out.append((e[0][1], e[0][2], e[1][1], e[1][2])); p += 48
    return out

def nlg4_place(buf, offs, magics):
    """Where a section starts in buf: the first start s for which every offset lands on one of magics (a control section, or a code area's header). → s, or None"""
    first = min(offs)
    for q in sorted(q for m in magics for q in range(buf.find(m), len(buf), 4) if q >= 0 and buf[q:q + 4] == m):
        s = q - first
        if s >= 0 and all(buf[s + o:s + o + 4] in magics for o in offs): return s
    return None

def nlg4_shaders(d, stem, label, out):
    """Shaders of a revision-4 Next Level Games archive (Mario Strikers: Battle League; header u8 4, u8 4, u8 3 (zstd) after the magic, then 0x20 bytes, u32 stored length of the index and
    six more words; the index is one zstd frame at +0x40). Unlike Luigi's Mansion 3's, the '.data' beside it is one stream of zstd frames (2 MB each, back to back) whose concatenation is the
    archive's sections, and the index's shader table (nlg4_programs) gives each program's code area and control section as an offset in its section. Strikers keeps them all in init (2,648 in
    1.0.0: 879 indices read, no other holds the table): the control sections back to back (0x880 bytes each), the code areas back to back in the same order.
    An update ships '<name>.patch' (u8 4, u8 5, u8 3, u8 0, u32 inflated body length, u32 entry count of its new table, two more words, then the body: one zstd frame at +0x18) whose body
    starts with the new table and the new shader table (3,149 programs in 1.3.2, the same count the game passes to nvnProgramSetShaders at boot); an offset below the old section's length
    reads the old data, the rest the body's new data counted from that length (as Luigi's Mansion 3's patch_section).
    Not read from the index yet: where each section starts in the stream (and in the body). Each is the one start for which every offset of its kind lands on a control section / a code area
    that check() accepts, so a wrong start cannot pass; the layout of the rest of the index (sections, chunks, names) is not decoded. BNSH containers in any archive's data are read as everywhere else (scan_blob)"""
    progs = nlg4_programs(nlg4_unzs(d[0x40:]))
    data = nlg4_unzs(open(stem + '.data', 'rb').read())
    patch = open(stem + '.patch', 'rb').read() if os.path.exists(stem + '.patch') else None
    if patch and patch[4:6] != NLG4_PATCH: red(f'{label}: the patch header {patch[4:8].hex(" ")} is not a revision-4 patch')
    body = nlg4_unzs(patch[0x18:]) if patch else b''
    # NintendoWare Ui2d / Font keep BNSH containers in the data of other archives (Strikers' FrontEnd/Persistent: 19 of them, global, the tutorials): the menu text and the
    # tutorial overlays draw with them (41 shaders; without them the run reported eight programs not in the shader map and the quick-match menu showed no text). Unchanged
    # containers are in the base data, those an update replaced whole in the patch body
    for name, buf in (('', data), ('.patch', body)):
        if b'BNSH\0\0\0\0' in buf: _blob.scan_blob(buf, label + name, out)
    if not progs: return   # no shader table: models, textures, sounds
    def at(buf, s, o, n): return buf[s + o:s + o + n]
    CTL, CODE = (CTL_MAGIC,), (GFX_MAGIC, CS_MAGIC)
    old = progs
    cs0, ks0 = nlg4_place(data, [p[3] for p in old], CTL), nlg4_place(data, [p[1] for p in old], CODE)
    if cs0 is None or ks0 is None: red(f'{label}: no start of the control / code section fits all {len(old)} programs of the shader table')
    ctl_old, code_old = max(p[2] + p[3] for p in old), max(p[0] + p[1] for p in old)
    cs1, ks1 = None, None
    if patch:
        if len(body) != struct.unpack_from('<I', patch, 8)[0]: red(f'{label}: the patch body inflates to {len(body):#x} bytes, its header says {struct.unpack_from("<I", patch, 8)[0]:#x}')
        progs = nlg4_programs(body)
        if not progs: red(f'{label}: the patch body has no shader table')
        nc, nk = [p[3] - ctl_old for p in progs if p[3] >= ctl_old], [p[1] - code_old for p in progs if p[1] >= code_old]
        cs1, ks1 = nlg4_place(body, nc, CTL) if nc else 0, nlg4_place(body, nk, CODE) if nk else 0
        if cs1 is None or ks1 is None: red(f'{label}: no start of the patch body\'s new control / code data fits its programs')
    for i, (kn, ko, cn, co) in enumerate(progs):
        ctl = at(data, cs0, co, cn) if co < ctl_old else at(body, cs1, co - ctl_old, cn)
        code = at(data, ks0, ko, kn) if ko < code_old else at(body, ks1, ko - code_old, kn)
        st = _glslc.glslc_stage(ctl, code); why = 'no stage' if not st else check(label, st, ctl, code)
        if why: red(f'{label}: program {i} of the shader table{" (patched)" if patch else ""}: {why}')
        out.append((f'{label}#NLG4{"p" if patch else ""}:{i}', st, ctl, code))

KIT = b'kit!'   # kit.MAGIC: KIT index files, and the tag of their jobs

def kit_jobs(files, parts=64):
    """Unravel TWO's KIT archives (kit.py): read only through their index, in ranges of members, the parts left out of the loose-file scan. Members are named only by hash, so every
    one is decoded and scanned (scan_blob: Phyre effects)"""
    import kit
    kits = []
    for p, r in files:
        if not p.lower().endswith('.kit'): continue
        with open(p, 'rb') as f: head = f.read(4)
        if head != KIT: continue
        try: kits.append((p, r, kit.entries(p)))
        except ValueError as e: red(str(e))
    jobs, paths = [], set()
    step = sum(e[3] for _, _, es in kits for e in es) / parts
    for p, r, es in kits:
        paths.add(p); paths.update(f'{p}.{e[1]}' for e in es)
        cur, size = [], 0
        for e in es:
            cur.append(e); size += e[3]
            if size >= step: jobs.append((p, r, (KIT, tuple(cur)))); cur, size = [], 0
        if cur: jobs.append((p, r, (KIT, tuple(cur))))
    return jobs, paths

def trpfs_jobs(files, parts=64):
    """Game Freak's Trinity engine (Pokémon Legends: Z-A): almost everything is in arc/data.trpfs, packs of files, with arc/data.trpfd as their index, both FlatBuffers. The descriptor's root table:
    0 file hashes [u64], 1 pack names [string], 2 file infos [{0 pack index u64}] (in file hash order), 3 pack infos [{0 pack size u64, 1 file count u64}]. The file system: 'ONEPACK\\0', u64 offset of its
    root table {0 pack name hashes [u64], 1 pack offsets [u64]}, each pack a table of its own at its offset. A pack is named through the first of its files listed in the descriptor (its own name hash is
    not a plain FNV-1a of the descriptor's name); packs with no file listed (e.g. files moved out to loose RomFS by a mod descriptor or trinity_steps.py) are skipped because the game cannot read them
    through this descriptor. → ([(path, rel, ((pack offset, pack name), …)), …] in about equal sizes, the paths taken)"""
    from romfs import mmap
    jobs, taken = [], set()
    for p, r in files:
        if not p.endswith('.trpfs') or not os.path.exists(p[:-1] + 'd'): continue
        with open(p, 'rb') as f:
            if f.read(8) != ONEPACK: continue
        with open(p[:-1] + 'd', 'rb') as f: fd = f.read()
        fr = fb_root(fd)
        hashes = struct.unpack_from(f'<{fb_vec(fd, fr, 0)[1]}Q', fd, fb_vec(fd, fr, 0)[0])
        names = [fd[s + 4:s + 4 + struct.unpack_from('<I', fd, s)[0]].decode() for s in fb_refs(fd, fr, 1)]
        pack_of = {h: struct.unpack_from('<Q', fd, pf)[0] if (pf := fb_field(fd, t, 0)) is not None else 0 for h, t in zip(hashes, fb_refs(fd, fr, 2))}
        sizes = [struct.unpack_from('<Q', fd, sf)[0] if (sf := fb_field(fd, t, 0)) is not None else 0 for t in fb_refs(fd, fr, 3)]
        with open(p, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
            sr = fb_root(d, struct.unpack_from('<Q', d, 8)[0]); st, n = fb_vec(d, sr, 1)
            packs, skipped = [], 0
            for off in struct.unpack_from(f'<{n}Q', d, st):
                pr = fb_root(d, off); h0 = fb_vec(d, pr, 0)
                known = next((h for h in struct.unpack_from(f'<{h0[1]}Q', d, h0[0]) if h in pack_of), None) if h0[1] else None
                if known is None: skipped += 1; continue
                i = pack_of[known]; packs.append((off, names[i], sizes[i]))
            if n and not packs: red(f'{r}: no pack has any file the descriptor lists')
            if skipped: print(f'{r}: skipped {skipped} pack(s) with no file listed in the descriptor', flush=True)
        cur, size, step = [], 0, sum(s for _, _, s in packs) / parts
        for off, name, s in sorted(packs):
            cur.append((off, name)); size += s
            if size >= step: jobs.append((p, r, tuple(cur))); cur, size = [], 0
        if cur: jobs.append((p, r, tuple(cur)))
        taken |= {p, p[:-1] + 'd'}
    return jobs, taken

FORGE, FORGE_DATA = b'scimitar\0', bytes.fromhex('33aafb5799fa0410')

ANVIL_FORGE = 'Anvil forge'

def forge_entries(f, label):
    """The entries of a Ubisoft Anvil / Scimitar forge (forge.py)."""
    import forge
    f.seek(0)
    try: return forge.entries(f.read(), label)
    except ValueError as e: red(str(e))

def forge_jobs(files, parts=64):
    """Ubisoft Anvil / Scimitar forges (forge.py), split into jobs in index order (offset order for v28).
    → ([(forge path, rel, (ANVIL_FORGE, version, entries)), …] in about equal stored sizes, plus error jobs for unknown-version / damaged forges; the forges taken)"""
    import forge
    from romfs import mmap
    jobs, taken, ents = [], set(), []
    for p, r in files:
        if not p.endswith('.forge'): continue
        with open(p, 'rb') as f:
            h = f.read(13)
            if not forge.is_forge(h): continue
            taken.add(p)
            try:
                ver = forge.version(h, '/' + r)
                with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
                    es = forge.entries(d, '/' + r)
            except ValueError as e:
                jobs.append((p, r, (ANVIL_FORGE, None, str(e))))
                continue
            if ver == forge.ANVIL_V42_VERSION:
                es = sorted((off, size, fid) for off, size, fid, tid in es if tid == forge.ANVIL_V42_SHADER_TYPE)
                if not es: continue
            elif ver in forge.ANVIL_VERSIONS: es = sorted(es)
            ents.append((p, r, ver, es))
    if not ents: return jobs, taken
    step = sum(s for _, _, _, e in ents for _, s, _ in e) / parts
    for p, r, ver, e in ents:
        cur, size = [], 0
        for x in e:
            cur.append(x); size += x[1]
            if size >= step: jobs.append((p, r, (ANVIL_FORGE, ver, tuple(cur)))); cur, size = [], 0
        if cur: jobs.append((p, r, (ANVIL_FORGE, ver, tuple(cur))))
    return jobs, taken

def forge_shaders(path, rel, ver, ents, out):
    """Decode a range of Anvil / Scimitar forge entries. V27 stores BNSH in LZO1X blocks. V28 stores GPUCODEONLY records, v42 stores NVN2 records, and v25/v31 store adjacent control / code pairs, using Oodle."""
    import forge
    from romfs import mmap
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
        if ver == forge.ANVIL_V42_VERSION:
            for off, size, fid in ents:
                label = f'/{rel}#{fid:x}'
                try: blobs = forge.read(d, off, size, _comp.oodle, label, version=ver)
                except ValueError as e: red(str(e))
                for b in blobs:
                    if ANVIL_NVN2 in b: out += anvil_nvn2_shaders(b, label)
        elif ver in forge.ANVIL_VERSIONS:
            for off, size, fid in ents:
                label = f'/{rel}#{fid:x}'
                try: blobs = forge.read(d, off, size, _comp.oodle, label, version=ver)
                except ValueError as e: red(str(e))
                for b in blobs:
                    if ANVIL_CODE in b: out += anvil_shaders(b, label)
        elif ver == forge.SCIMITAR_LZO_VERSION:
            for off, size, name in ents:
                label = f'/{rel}#SCIMITAR:{off:x}:{name}'
                try: blobs = forge.read(d, off, size, None, label, version=ver)
                except ValueError as e: red(str(e))
                for i, blob in enumerate(blobs):
                    if b'BNSH\0\0\0\0' not in blob: continue
                    found = []
                    _blob.scan_blob(blob, f'{label}/block{i}', found)
                    counts = collections.Counter(where for where, _, _, _ in found)
                    for where, stage, ctl, code in found:
                        # AC III and Liberation store one stage per BNSH. Only genuine multi-stage variations supply their own pairs.
                        if '#BNSH@' in where and counts[where] == 1:
                            source, variation = where.rsplit('#var', 1)
                            where = f'{source}#stage{variation}'
                        out.append((where, stage, ctl, code))
        else:
            for off, size, name in ents:
                label = f'/{rel}#SCIMITAR:{name}'
                try: blobs = forge.read(d, off, size, _comp.oodle, label, version=ver)
                except ValueError as e: red(str(e))
                for b in blobs:
                    found, bad = forge.nvn_shaders(b)
                    for c, why in bad: print(f'[RED] {label}@{c:#x}: {why}; left out', flush=True)
                    for c, ctl, code in found:
                        st = _glslc.glslc_stage(ctl, code)
                        why = check(label, st, ctl, code) if st else 'no stage in the code area header'
                        if why: print(f'[RED] {label}@{c:#x}: {why}; left out', flush=True); continue
                        out.append((f'{label}@{c:#x}', st, ctl, code))

def smash_arc_jobs(files, parts=128):
    """Super Smash Bros. Ultimate's data.arc (17.6 GB, smash_arc.py): the game's current files, in ranges of about equal stored size. → ([(path, rel, entries), …], the paths taken)"""
    import smash_arc
    jobs, taken = [], set()
    for p, r in files:
        if not p.endswith('.arc'): continue   # only .arc files are opened (MT Framework's ARC archives share the extension, not the magic)
        with open(p, 'rb') as f:
            if f.read(8) != smash_arc.MAGIC: continue
        ents = smash_arc.files(p, regions=True); assert ents is not None; taken.add(p)   # every region's files: some effects exist only in other regions'
        cur, size, step = [], 0, sum(e[2] for e in ents) / parts
        for e in ents:
            cur.append(e); size += e[2]
            if size >= step: jobs.append((p, r, tuple(cur))); cur, size = [], 0
        if cur: jobs.append((p, r, tuple(cur)))
    return jobs, taken

def smash_arc_shaders(path, rel, ents, out):
    """Each file of a range scanned as a file of its own: GLSLC outputs in the SSBH shader databases ('HBSS' … 'RDHS', the .nushdb files: 41 in 13.0.5), BNSH in the effects ('EFFN') and the UI
    layout archives (SARC). Labels name the file by its format (an SSBH resource by its type, 'SHDR') and its path's hash40: /data.arc/SHDR#<hash40>"""
    from romfs import mmap
    import smash_arc
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
        for e in ents:
            if not e[3]: continue
            b = smash_arc.read(d, e)
            kind = b[0x13:0x0f:-1] if b[:4] == b'HBSS' else b[:4]
            label = f'/{rel}/{kind.decode("latin1") if kind.isalnum() else "data"}#{e[0]:010x}'
            n = len(out); _blob.scan_blob(b, label, out)
            if len(out) == n and b'\x91\x68\x86\x19' in b: out.extend(_glslc.glslc_shaders(b, label, need=False))

def trinity_shaders(path, rel, packs, out):
    """A range of Trinity packs (trpfs_jobs). Pack table: 0 file hashes [u64], 1 files [{1 compression i8 (3 = Oodle; stored otherwise), 2 level u8, 3 length u64, 4 data [u8]}]; each file is scanned like a loose one"""
    from romfs import mmap
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
        for off, name in packs:
            pr = fb_root(d, off); hs = fb_vec(d, pr, 0)
            for k, t in enumerate(fb_refs(d, pr, 1)):
                c, ln = fb_field(d, t, 1), fb_field(d, t, 3)
                comp, n = (struct.unpack_from('<b', d, c)[0] if c is not None else 0), (struct.unpack_from('<Q', d, ln)[0] if ln is not None else 0)
                st, sz = fb_vec(d, t, 4)
                if comp == 3: data = _comp.oodle(d[st:st + sz], n)
                elif sz == n: data = d[st:st + sz]
                else: red(f'/{rel}#{name}: file {k} has compression {comp} ({sz} → {n} bytes), which is not known')
                _blob.scan_blob(data, f'/{rel}#{name}#{struct.unpack_from("<Q", d, hs[0] + 8 * k)[0]:016x}', out)

SMASH_ARC = struct.pack('<Q', 0xABCDEF9876543210)   # smash_arc.MAGIC (scan_file reads only the first bytes, without importing the reader)

def keen_pak_shaders(d, label):
    """Kaiko / Keen PakFileDevice compressed archives ('KPKl' little-endian or 'bKPK' big-endian) embedded in main or RomFS.
    Header: {4s magic, u32 flags, u32 align, u32 chunk_size, u64 dir_off, u64 reserved}; directory at dir_off: {u32 count,
    count * {u32 hash, u32 off_units}}; each entry at off_units * align: {u32 uncomp_size, u32 nblk, u32 comp_size[nblk],
    aPLib blocks (or raw bytes when nblk == 0)}. Darksiders Warmastered Edition embeds its 77 built-in engine BNSH shaders
    (Scaleform, FXAA, bloom, video, post-processing) in main's /linkedresourcespakfile KPKl archive."""
    found = []
    n = len(d)
    for magic, order in ((b'KPKl', '<'), (b'bKPK', '>')):
        pos = 0
        while True:
            base = d.find(magic, pos)
            if base < 0:
                break
            pos = base + 4
            if base + 0x20 > n:
                continue
            flags, align, chunk_sz, dir_off = struct.unpack_from(order + 'IIIQ', d, base + 4)
            if flags != 0 or align == 0 or align > 0x10000 or (align & (align - 1)) != 0:
                continue
            if not (0x100 <= chunk_sz <= 0x1000000) or not (0x20 <= dir_off <= n - base - 4):
                continue
            count, = struct.unpack_from(order + 'I', d, base + dir_off)
            if count == 0 or count > 0x100000 or dir_off + 4 + count * 8 > n - base:
                continue
            entries = [struct.unpack_from(order + 'II', d, base + dir_off + 4 + i * 8)[1] * align for i in range(count)]
            if any(not (0x20 <= off <= dir_off - 8) for off in entries):
                continue
            for i, rel_off in enumerate(entries):
                off = base + rel_off
                uncomp_sz, nblk = struct.unpack_from(order + 'II', d, off)
                where = f'{label}#KPK@{base:#x}#{i}'
                if nblk == 0:
                    if rel_off + 8 + uncomp_sz <= dir_off:
                        raw = d[off + 8:off + 8 + uncomp_sz]
                    elif uncomp_sz >= 8 and rel_off + uncomp_sz == dir_off:
                        # Keen KPKl's trailing filename table stores its own 8-byte header inside its size word
                        raw = d[off + 8:base + dir_off]
                    else:
                        red(f'{where}: raw entry exceeds KPK directory')
                else:
                    hdr_end = rel_off + 8 + nblk * 4
                    if hdr_end > dir_off or uncomp_sz > nblk * chunk_sz:
                        red(f'{where}: invalid KPK block table ({nblk} blocks for {uncomp_sz} bytes)')
                    blk_sizes = struct.unpack_from(order + f'{nblk}I', d, off + 8)
                    p = base + hdr_end
                    if hdr_end + sum(blk_sizes) > dir_off:
                        red(f'{where}: KPK block payloads exceed directory')
                    chunks = []
                    rem = uncomp_sz
                    for bsz in blk_sizes:
                        want = min(chunk_sz, rem)
                        try:
                            dec = aplib_decompress(d[p:p + bsz], want)
                        except ValueError as e:
                            red(f'{where}: {e}')
                        chunks.append(dec)
                        rem -= len(dec)
                        p += bsz
                    raw = b''.join(chunks)
                    if len(raw) != uncomp_sz:
                        red(f'{where}: decoded {len(raw)} bytes, expected {uncomp_sz}')
                _blob.scan_blob(raw, where, found)
            pos = base + dir_off + 4 + count * 8
    return found

BNS_DAT = b'BNS_DAT'

def bns_dat_shaders(path, rel, ents, out):
    """Bandai Namco sector-aligned .DAT archive (GO VACATION's DISC.DAT, RIZ/RIZ.DAT, SHD/SHD.DAT):
    each entry is either raw sectors (ctype 0) or a zlib stream right-aligned to its 2048-byte sector span (ctype 2)."""
    with open(path, 'rb') as f:
        for name, byte_off, read_len, ctype, usz in ents:
            where = f'/{rel}#{name}' if name else f'/{rel}@0x{byte_off:x}'
            f.seek(byte_off)
            raw = f.read(read_len)
            if len(raw) != read_len:
                red(f'{where}: truncated archive entry ({len(raw)} of {read_len} bytes)')
            if ctype == 2:
                try:
                    data = zlib.decompress(raw)
                except zlib.error as e:
                    red(f'{where}: zlib decompression failed: {e}')
                if usz and len(data) != usz:
                    red(f'{where}: decompressed size {len(data):#x} does not match table {usz:#x}')
            else:
                data = raw
            if any(m in data for m in (b'BNSH\0\0\0\0', b'SARC', b'FSHA', GLSLC_MAGIC)):
                _blob.scan_blob(data, where, out)

def _bns_dat_name(img, nptr):
    if nptr == 0:
        return ''
    if not (0x1000 <= nptr < len(img)):
        return None
    end = img.find(b'\0', nptr, min(len(img), nptr + 128))
    if end <= nptr:
        return None
    raw = img[nptr:end]
    if any(b < 0x20 or b > 0x7e for b in raw):
        return None
    return raw.decode('ascii')

def _bns_dat_ent(img, o, max_sec):
    if o < 0 or o + 0x28 > len(img):
        return None
    sec, nsec, _flg, ctype, csz, usz, z, nptr = struct.unpack_from('<IIIIIIQQ', img, o)
    if z != 0 or ctype not in (0, 2) or sec + nsec > max_sec:
        return None
    if ctype == 2:
        if not (0 < csz <= nsec * 0x800 and usz >= csz):
            return None
    elif csz != 0 or usz != 0:
        return None
    name = _bns_dat_name(img, nptr)
    if name is None:
        return None
    return (sec, nsec, ctype, csz, usz, name)

def bns_dat_jobs(files, mains, parts=32):
    """Discover 40-byte Bandai Namco sector tables in main matching 2048-byte-aligned RomFS .DAT archives:
    {u32 sector, u32 sectors, u32 flags, u32 ctype (0 raw / 2 right-aligned zlib), u32 comp_size, u32 uncomp_size, u64 zero, u64 name_ptr}."""
    cands = []
    for p, r in files:
        if not r.upper().endswith('.DAT'):
            continue
        sz = os.path.getsize(p)
        if sz >= 0x10000 and (sz & 0x7ff) == 0:
            cands.append((p, r, sz, r.rsplit('/', 1)[-1].encode('ascii', 'ignore')))
    if not cands or not mains:
        return [], set()

    matched = {}
    for main_path in mains:
        img = _comp.nso_image(main_path)
        active = [(p, r, sz) for p, r, sz, base in cands if p not in matched and base and base in img]
        if not active:
            continue
        max_sec_all = max(sz for _, _, sz in active) // 0x800

        seen_ranges = []
        for match in re.finditer(b'\x02\x00\x00\x00', img):
            o = match.start() - 0x0c
            if o < 0 or (o & 3) or any(lo <= o < hi for lo, hi in seen_ranges):
                continue
            e = _bns_dat_ent(img, o, max_sec_all)
            if e is None or not e[5]:
                continue
            before = []
            lo = o
            while (pe := _bns_dat_ent(img, lo - 0x28, max_sec_all)) is not None and pe[5]:
                before.append(pe)
                lo -= 0x28
            ents = list(reversed(before))
            ents.append(e)
            hi = o + 0x28
            while (ne := _bns_dat_ent(img, hi, max_sec_all)) is not None:
                ents.append(ne)
                hi += 0x28
                if not ne[5]:
                    break
            seen_ranges.append((lo, hi))
            if len(ents) < 2:
                continue
            end_bytes = max((x[0] + x[1]) * 0x800 for x in ents)
            z0 = next((x for x in ents if x[2] == 2), None)
            if z0 is None:
                continue
            for p, r, sz in active:
                if p in matched or end_bytes != sz:
                    continue
                boff = z0[0] * 0x800 + (z0[1] * 0x800 - z0[3])
                with open(p, 'rb') as f:
                    f.seek(boff)
                    hdr = f.read(2)
                if len(hdr) == 2 and hdr[0] == 0x78 and ((hdr[0] << 8) | hdr[1]) % 31 == 0:
                    rows = []
                    for sec, nsec, ctype, csz, usz, name in ents:
                        if ctype == 2:
                            rows.append((name, sec * 0x800 + (nsec * 0x800 - csz), csz, 2, usz))
                        elif nsec > 0:
                            rows.append((name, sec * 0x800, nsec * 0x800, 0, nsec * 0x800))
                    matched[p] = (r, rows)
                    break

    if not matched:
        return [], set()
    jobs = []
    step = max(1, sum(e[2] for _, rows in matched.values() for e in rows) / parts)
    for p, (r, rows) in matched.items():
        cur, size = [], 0
        for e in rows:
            cur.append(e)
            size += e[2]
            if size >= step:
                jobs.append((p, r, (BNS_DAT, tuple(cur))))
                cur, size = [], 0
        if cur:
            jobs.append((p, r, (BNS_DAT, tuple(cur))))
    return jobs, set(matched)
