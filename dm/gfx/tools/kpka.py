"""Read RE Engine PAK archives and extract their SDF and OCIO shaders."""
import collections
import functools
from pathlib import Path
import re
import struct
import sys
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))
from romfs import mmap, open
from shader_binary import CTL_MAGIC, NVN2_KEY_CTL, check, field, nvn2_ctl, nvn2_stage, red, span, sph_stage, zstd_mod


KPKA = b'KPKA'
KPKA_BLOCKS = 0x20         # header feature: a block table follows the entries
KPKA_HASH_TABLE = 0x40     # header feature: {u32 count, u32 pad} + count * 16-byte hash pairs between the entries and the block table (Resident Evil Requiem patch PAKs)
KPKA_KNOWN_FEATURES = KPKA_BLOCKS | KPKA_HASH_TABLE
KPKA_IN_BLOCKS = 0x1000000   # entry attribute: the entry's data is in the block table's blocks
SDF_STAGES = ['vs', 'hs', 'ds', 'gs', 'ps', 'cs']   # an SDF entry's stage offsets, in BNSH order
def read_entries(path):
    """Capcom's RE Engine PAK (Monster Hunter Rise: re_chunk_000.pak plus 16 .patch_NNN.pak, 19.6 GB): 'KPKA', u8 version 4, u8 minor version, u16 features, u32 count, u32 fingerprint,
    then count 0x30-byte entries {u64 path hash, u64 offset, u64 stored length, u64 length, u64 attributes, u64 checksum}. Monster Hunter Rise's PAKs are minor version 0 with no feature
    (its path hash is two u32 murmur hashes, lower- then upper-case path); PRAGMATA's (Switch 2) are minor version 2 with feature KPKA_BLOCKS (read_blocks); Resident Evil Requiem's patch
    PAKs also set KPKA_HASH_TABLE (0x40), placing a {u32 count, u32 pad, count * 16 bytes} table between the entries and the block table.
    Attribute bits 0-3: 0 stored, 1 raw deflate, 2 zstd. → [(path hash, offset, stored length, length, attributes)]"""
    with open(path, 'rb') as f:
        h = f.read(16)
        if h[:4] != KPKA: return None
        ver, feat, n = h[4], struct.unpack_from('<H', h, 6)[0], struct.unpack_from('<I', h, 8)[0]
        if ver != 4 or feat & ~KPKA_KNOWN_FEATURES: red(f'{path}: PAK version {ver}, features {feat:#x}: only version 4 with a plain entry table, a block table (0x20), or a 0x40 hash table is known')
        t = f.read(0x30 * n)
    return [e[:5] for e in struct.iter_unpack('<Qqqqqq', t)]

@functools.lru_cache(maxsize=8)
def read_blocks(path):
    """The block table of a PAK with feature KPKA_BLOCKS (PRAGMATA's re_chunk_000.pak: 51,006 blocks, 3,288 of its 88,582 entries, the Wwise packs and movies), right after the entries
    (and after the feature 0x40 table when KPKA_HASH_TABLE is set):
    u32 block length (0x80000), u32 block count, then one u64 per block, its stored length in bits 42-63 and its offset in the file in bits 0-41. A block whose stored length is the block length
    is stored, any other is one zstd frame of a whole block (the last block of an entry is padded). An entry with attribute KPKA_IN_BLOCKS starts at the block its offset field names, and its
    stored length is the sum of its blocks' stored lengths. → (block length, [(offset, stored length)]), or None"""
    with open(path, 'rb') as f:
        h = f.read(16)
        if h[:4] != KPKA: return None
        feat, n = struct.unpack_from('<HI', h, 6)
        if not feat & KPKA_BLOCKS: return None
        f.seek(16 + 0x30 * n)
        if feat & KPKA_HASH_TABLE:
            cnt, _ = struct.unpack('<II', f.read(8))
            f.seek(cnt * 16, 1)
        bl, nb = struct.unpack('<II', f.read(8))
        return bl, [(b & (1 << 42) - 1, b >> 42) for b in struct.unpack(f'<{nb}Q', f.read(8 * nb))]

def _block_data(d, e, blocks, head=None):
    """An entry with attribute KPKA_IN_BLOCKS: its (still compressed, attribute bits 0-3) bytes, joined from its blocks"""
    bl, bs = blocks; out = bytearray(); want = min(head or e[3], e[3]); i = e[1]
    while len(out) < want:
        if i >= len(bs): red(f'PAK entry {e[0]:016x}: block {i} is past the block table ({len(bs)} blocks)'); return bytes(out)
        off, n = bs[i]; raw = d[off:off + n]
        out += raw if n == bl else zstd_mod().decompress(raw); i += 1
    return bytes(out[:want])

def entry_data(d, e, head=None, blocks=None):
    """An entry's data (head: only its first bytes); blocks: read_blocks of its PAK, for an entry with attribute KPKA_IN_BLOCKS"""
    _, off, csz, usz, attr = e
    if attr & KPKA_IN_BLOCKS:
        if not blocks: return red(f'PAK entry {e[0]:016x}: its data is in blocks, but its PAK has no block table')
        if attr & 0xf: return red(f'PAK entry {e[0]:016x}: compression {attr & 0xf} inside blocks is not known')
        return _block_data(d, e, blocks, head)
    raw = d[off:off + csz]
    if attr & 0xf == 0: return raw[:head] if head else raw
    if attr & 0xf == 1: return zlib.decompressobj(-15).decompress(raw, head or 0)
    if attr & 0xf == 2:
        zstd = zstd_mod()
        if not head: return zstd.decompress(raw)
        return zstd.ZstdDecompressor().decompress(raw, max_length=head)
    red(f'PAK entry {e[0]:016x}: compression {attr & 0xf} is not known')

def jobs(files, parts=64):
    """The game reads its PAKs as one view: a path in a later patch PAK (re_chunk_000.pak.patch_NNN.pak, in name order after re_chunk_000.pak) replaces the same path hash in earlier ones.
    Only the newest copy of each path is scanned, so shaders of replaced files do not enter the tables. → ([(path, rel, entries), …] in about equal stored sizes, the PAK paths taken)"""
    paks = set()
    view = {}
    candidates = ((path, rel) for path, rel in files if path.endswith('.pak'))
    for path, rel in sorted(candidates, key=lambda item: item[1]):
        entries = read_entries(path)
        if entries is None: continue
        paks.add(path)
        for entry in entries: view[entry[0]] = (path, rel, entry)
    if not paks: return [], paks
    jobs, cur, size, step = [], collections.defaultdict(list), 0, sum(e[2] for _, _, e in view.values()) / parts
    for p, r, e in sorted(view.values(), key=lambda x: (x[1], x[2][1])):
        cur[(p, r)].append(e); size += e[2]
        if size >= step: jobs += [(p_, r_, tuple(es)) for (p_, r_), es in cur.items()]; cur, size = collections.defaultdict(list), 0
    jobs += [(p_, r_, tuple(es)) for (p_, r_), es in cur.items()]
    return jobs, paks

SDF_LAYOUTS = ((0x10, 0x108, 0, 8), (0x10, 0x110, 8, 0x58), (0x18, 0x110, 8, 0x58), (0x18, 0x110, 8, 0x60), (0x10, 0x108, 8, 0x58), (0x10, 0x110, 8, 0x90))   # (first entry, entry length, the stage record's lengths at, its control section at), sdf_shaders
def _stage_matches(st, ctl, code):
    if nvn2_ctl(ctl):
        got = nvn2_stage(ctl, code)
        return got == st or (st, got) in (('hs', 'ms'), ('ds', 'ts'))
    return st == 'cs' or sph_stage(code) == st

def sdf_layout(d, n, label):
    """The one SDF_LAYOUTS entry under which every stage offset of every entry leads to a control section; every layout is SDF version 1"""
    def fits(lay, check_stage=False):
        base, size, lens, at = lay
        end = base + size * n
        if end > len(d): return False
        any_off = False
        for i in range(n):
            offs = struct.unpack_from('<6Q', d, base + size * i + 0x10)
            for st, o in zip(SDF_STAGES, offs):
                if not o: continue
                any_off = True
                if o < end or o + at + 4 > len(d) or d[o + at:o + at + 4] != CTL_MAGIC: return False
                if check_stage:
                    if o + lens + 8 > len(d): return False
                    nctl, ncode = struct.unpack_from('<II', d, o + lens)
                    if o + at + nctl + ncode > len(d): return False
                    ctl, code = d[o + at:o + at + nctl], d[o + at + nctl:o + at + nctl + ncode]
                    if not _stage_matches(st, ctl, code): return False
        return any_off
    lay = [x for x in SDF_LAYOUTS if fits(x)]
    if len(lay) > 1:
        narrowed = [x for x in lay if fits(x, check_stage=True)]
        if len(narrowed) == 1: return narrowed[0]
        if n == 1 and narrowed and len({(b, l, a) for b, _, l, a in narrowed}) == 1:
            return max(narrowed, key=lambda x: x[1])
    if len(lay) != 1: red(f'{label}: the SDF entries fit {len(lay)} of the {len(SDF_LAYOUTS)} known layouts')
    return lay[0]

def sdf_shaders(d, label):
    """RE Engine shader definition ('SDF\\0'): u16 version 1, u16 entry count, then one of six layouts (sdf_layout picks the one the file's offsets fit). Each entry has six u64 offsets at +0x10
    (vertex, hull, domain, geometry, pixel, compute; 0 = no stage), each to a stage record of {u32 control length, u32 code length} followed by the control section and the code area. Compute code has no header.
    · Monster Hunter Rise (2,685 SDF files in its PAKs, SDK 11) and Ghost Trick: a u64, then 0x108-byte entries from +0x10; the record is the two lengths, then the control section.
    · Street Fighter 6 (Switch 2, NVN2): a u64, then 0x108-byte entries from +0x10 with PRAGMATA's 0x58-byte stage record headers (lengths at +8).
    · Kunitsu-Gami: Path of the Goddess (1,022 non-empty of 1,067 files, Switch 2, NVN2): a u64, then PRAGMATA's 0x110-byte entries from +0x10 with 0x58-byte stage record headers.
    · PRAGMATA (759 files, Switch 2, NVN2): two u64s, then 0x110-byte entries from +0x18 (entry +0: the offset of its name); the record is a 0x58-byte header, the lengths at +8 after a u64 hash,
      then the control section.
    · Resident Evil 4 (Switch 2, NVN2; 23 of its 821 SDF files hold entries, 20,311 stage records): PRAGMATA's entries, with a 0x60-byte record header (the control section at +0x60).
    · Monster Hunter Wilds (Switch 2, NVN2): a u64, then 0x110-byte entries from +0x10 with a 0x90-byte stage record header (lengths at +8, control section at +0x90).
    The stages of one entry form a program, so its vertex / pixel stages are a pair"""
    ver, n = field(d, '<HH', 4, f'{label} SDF header'); out = []
    if not ver and not n: return out   # an empty definition: 16 bytes, version 0, no entries
    if ver != 1: red(f'{label}: SDF version {ver}')
    if not n: return out
    base, size, lens, at = sdf_layout(d, n, label)
    for i in range(n):
        offs = field(d, '<6Q', base + size * i + 0x10, f'{label} SDF entry {i}')
        for st, o in zip(SDF_STAGES, offs):
            if not o: continue
            nctl, ncode = field(d, '<II', o + lens, f'{label} SDF entry {i} {st}'); b = span(d, o + at, nctl + ncode, f'{label} SDF entry {i} {st}'); ctl, code = b[:nctl], b[nctl:]
            why = check(label, st, ctl, code)
            if not why and nvn2_ctl(ctl):   # NVN2: the stage from the control section or the SPH (nvn2_stage); PRAGMATA keeps mesh shaders in the hull slot, Monster Hunter Wilds keeps task shaders in the domain slot
                got = nvn2_stage(ctl, code)
                if got == st or (st, got) in (('hs', 'ms'), ('ds', 'ts')): st = got
                else: why = f'the stage ({got}) does not match the entry slot'
            elif not why and st != 'cs' and sph_stage(code) != st: why = 'the SPH stage does not match the entry slot'
            if why: red(f'{label} SDF entry {i} {st}: {why}')
            out.append((f'{label}#SDF#var{i}', st, ctl, code))
    return out

def read_shaders(path, rel, ents, out):
    blocks = read_blocks(path)
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
        for e in ents:
            if e[3] < 0x10: continue
            head = entry_data(d, e, 4, blocks)
            if head == b'SDF\0': out.extend(sdf_shaders(entry_data(d, e, blocks=blocks), f'/{rel}#{e[0]:016x}'))
            elif head == OCIO: out.extend(ocio_shaders(entry_data(d, e, blocks=blocks), f'/{rel}#{e[0]:016x}'))

OCIO = b'OCIO'
def ocio_shaders(d, label):
    """RE Engine's OpenColorIO pipelines ('OCIO'): the colour transforms the frame's last passes draw with (PRAGMATA: its tonemap and display transform; the frame's final composite had no shaders
    without them, so the picture came out cyan-saturated with each new subtitle drawn over the old ones). Their shaders are stage records as in the game's SDF files (SDF_LAYOUTS): a header with the
    control section's and the code area's lengths at +8 (0x58 bytes in PRAGMATA, 0x60 in Resident Evil 4, 0x90 in Monster Hunter Wilds), the control section, the code area. Found by scanning for NVN2 control sections whose
    record header names their length and whose +0x44 names the code area's after them, since the file's own tables are not known. The records are packed: to 4 bytes in PRAGMATA's larger files
    (8ae6c7ee83bc0563: 63 of its 65 records; compute 2ceb3ec288321a37 at 0x3a9f3c), to 1 in Resident Evil 4's (3472b3eda9a8c309: control sections at 0x3712f3, 0x37173b, ...), so any offset is
    tried. Single stages: the program a pipeline pairs them into is in those tables"""
    out, other = [], 0
    for m in re.finditer(re.escape(CTL_MAGIC), d):
        c = m.start()
        is_nvn2 = nvn2_ctl(d[c:c + NVN2_KEY_CTL])
        for hl in (0x58, 0x60, 0x90):   # the record header's length: its lengths are at c - hl + 8
            if c < hl: continue
            nctl, ncode = struct.unpack_from('<II', d, c - hl + 8)
            if not nctl or not ncode or c + nctl + ncode > len(d): continue
            ctl, code = d[c:c + nctl], d[c + nctl:c + nctl + ncode]
            if is_nvn2:
                if nvn2_ctl(ctl) and struct.unpack_from('<I', ctl, 0x44)[0] == ncode: break
            elif nctl >= 0x760 and struct.unpack_from('<I', ctl, 0x704)[0] == ncode:
                break
        else: continue
        if not is_nvn2: other += 1; continue
        st = nvn2_stage(ctl, code)
        if (why := check(label, st, ctl, code)): red(f'{label} OCIO record @{c - hl:#x} {st}: {why}'); continue
        out.append((f'{label}#OCIO@{c - hl:x}', st, ctl, code))
    if other: print(f'[RED] {label}: {other} control sections of a GPU other than NVN2 in an OCIO file are left out (no such file has been read yet)', file=sys.stderr)
    return out
