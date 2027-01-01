"""Layer 1b Nintendo and middleware NVN shader containers (BNSH, BAHS, SHARC, SARC, NDSR, Sumo, Phyre, PG)."""
import collections
import lzma
import re
import struct

from decomp import ZSTD_MAGIC, lz4_block
from shader_binary import (CS_MAGIC, CTL_MAGIC, GFX_MAGIC, NVN2_KEY_CTL, check, ctl_len, field,
                           nvn2_ctl, nvn2_stage, red, span, sph_stage, zstd_mod)
from split import glslc as _glslc
from split.compression import ZLIB_HEAD
from split.glslc import GLSLC_MAGIC, adrp_targets, glslc_layout
from split.records import STAGES, skey

PGDAT = b'DAT\0'


def bnsh_shaders(d, base, label):
    where = f'{label} BNSH @{base:#x}'
    if d[base + 0x60:base + 0x64] != b'grsc': red(f'{where} has no grsc block')
    nvar, pvar = field(d, '<IQ', base + 0x7c, f'{where} grsc')
    out = []
    for v in range(nvar):
        prog = field(d, '<Q', base + pvar + 0x40 * v + 0x10, f'{where} variation {v}')[0]
        if not prog: continue
        for si, st in enumerate(STAGES):
            sc = field(d, '<Q', base + prog + 8 + 8 * si, f'{where} variation {v} program')[0]
            if not sc: continue
            pctl, pcode, ncode, nctl = field(d, '<QQII', base + sc + 8, f'{where} variation {v} {st}')
            ctl, code = span(d, base + pctl, nctl, f'{where} variation {v} {st} control section'), span(d, base + pcode, ncode, f'{where} variation {v} {st} code area')
            why = check(label, st, ctl, code)
            if why: red(f'{label} BNSH @{base:#x} variation {v} {st}: {why}')
            out.append((f'{label}#BNSH@{base:#x}#var{v}', st, ctl, code))
        # Older programs end at +0x38. Only a pointer whose control header
        # actually identifies NVN2 stage8 admits this optional RT descriptor;
        # after that identification, malformed lengths/metadata are errors.
        if base + prog + 0x40 <= len(d):
            sc = struct.unpack_from('<Q', d, base + prog + 0x38)[0]
            if sc and base + sc + 0x20 <= len(d):
                pctl, pcode, ncode, nctl = struct.unpack_from('<QQII', d, base + sc + 8)
                prefix = d[base + pctl:base + pctl + 0x57]
                if nvn2_ctl(prefix) and len(prefix) == 0x57 and prefix[0x56] == 8:
                    ctl = span(d, base + pctl, nctl, f'{where} variation {v} rt control section')
                    code = span(d, base + pcode, ncode, f'{where} variation {v} rt code area')
                    why = check(label, 'rt', ctl, code)
                    if why: red(f'{where} variation {v} rt: {why}')
                    out.append((f'{label}#BNSH@{base:#x}#var{v}', 'rt', ctl, code))
        # NVN2's task and mesh stages follow, at +0x40 and +0x48 of the program (Ocarina of Time's foliage and models: Shader/Foliage*.bfsha, Model*.bfsha, drawn by DrawMeshTasksIndirect). An older BNSH's
        # program ends before them, so only a pointer to a control section of that stage counts
        for off, st, stage in ((0x40, 'ts', 6), (0x48, 'ms', 7)):
            if base + prog + off + 8 > len(d): continue
            sc = struct.unpack_from('<Q', d, base + prog + off)[0]
            if not sc or base + sc + 0x20 > len(d): continue
            pctl, pcode, ncode, nctl = struct.unpack_from('<QQII', d, base + sc + 8)
            if not 0x48 <= nctl < 0x10000 or base + pctl + nctl > len(d) or base + pcode + ncode > len(d): continue
            ctl, code = d[base + pctl:base + pctl + nctl], d[base + pcode:base + pcode + ncode]
            if not nvn2_ctl(ctl) or len(ctl) <= 0x56 or ctl[0x56] != stage: continue
            why = check(label, st, ctl, code)
            if why: red(f'{label} BNSH @{base:#x} variation {v} {st}: {why}')
            out.append((f'{label}#BNSH@{base:#x}#var{v}', st, ctl, code))
    return out

def shn_shaders(d, label):
    """Shin'en's SHN! resources: three {offset, stored length, length} triples at +4, +0x18 and +0x24 name metadata, relocations and GPU data, raw or LZ4 blocks when lengths differ.
    SHDROUNC objects in the metadata (loose shaders and SCENOUNC models) have a variant count at +0xc and an absolute metadata offset at +0x30 to nine 0x50-byte stage records per
    variant: {u64 GPU offset, u64 control offset}, then code/control lengths at +0x40. Relocations are for the game's CPU pointers; these offsets are read before relocation.
    Verified against Fast Fusion's loose shaders, embedded scene programs and the control keys and GPU bytes captured at startup (see the game's note).
    Decode GPU data only after finding shader objects: texture resources use the same wrapper but their large pixel payloads hold no shaders."""
    span(d, 0, 0x44, f'{label} SHN! header')
    def block(at):
        off, stored, size = field(d, '<III', at, f'{label} SHN! block')
        if stored and off < 0x44: red(f'{label} SHN! block at {at:#x}: data overlaps the header')
        raw = span(d, off, stored, f'{label} SHN! block at {at:#x}')
        if stored == size: return raw
        try: return lz4_block(raw, size)
        except ValueError as e: red(f'{label} SHN! block at {at:#x}: {e}')
    meta = block(4)
    objects = [m.start() for m in re.finditer(b'SHDROUNC', meta)]
    if not objects: return []
    data, out = block(0x24), []
    for h in objects:
        count = field(meta, '<I', h + 0xc, f'{label} SHDROUNC header')[0]
        table = field(meta, '<Q', h + 0x30, f'{label} SHDROUNC header')[0]
        span(meta, table, count * 9 * 0x50, f'{label} SHDROUNC stage table')
        for v in range(count):
            for slot in range(9):
                r = table + (v * 9 + slot) * 0x50
                k, c = struct.unpack_from('<QQ', meta, r)
                if not c: continue
                nk, nc = struct.unpack_from('<II', meta, r + 0x40)
                ctl = span(meta, c, nc, f'{label} SHDROUNC control section')
                code = span(data, k, nk, f'{label} SHDROUNC code area')
                if not nvn2_ctl(ctl): red(f'{label} SHDROUNC: invalid NVN2 control section at {c:#x}')
                st = nvn2_stage(ctl, code)
                why = check(label, st, ctl, code) if st else 'unknown shader stage'
                if why: red(f'{label} SHDROUNC variant {v} slot {slot}: {why}')
                out.append((f'{label}#SHN@{h:#x}#var{v}', st, ctl, code))
    return out

def nxsd_shaders(d, label):
    """NXSD v0x100, from ralph303's reader in issue #743: 24-byte descriptors reference 0x880-byte controls and variable-sized code areas in separate regions."""
    where = f'{label} NXSD'
    if len(d) < 0x40: red(f'{where}: truncated header')
    version, size, code32, _, count, ctl_bytes, code_bytes = field(d, '<7I', 4, where)
    table, ctl_start, code_start = field(d, '<3Q', 0x28, where)
    if version != 0x100: red(f'{where}: unsupported version {version:#x}')
    if size != len(d) or code32 != code_start: red(f'{where}: inconsistent file size or code offsets')
    if not count or ctl_bytes != count * 0x880: red(f'{where}: invalid control count or stride')
    if table < 0x40 or table + count * 0x18 != ctl_start: red(f'{where}: invalid descriptor table')
    if ctl_start + ctl_bytes != code_start or code_start + code_bytes != len(d): red(f'{where}: invalid control or code region')
    controls, ranges = set(), []
    for i in range(count):
        entry = f'{where} entry {i}'
        ctl_rel, _, code_rel, _, _, _ = field(d, '<6I', table + i * 0x18, entry)
        if ctl_rel % 0x880 or ctl_rel + 0x880 > ctl_bytes or ctl_rel in controls: red(f'{entry}: invalid or duplicate control offset')
        controls.add(ctl_rel)
        ctl_at = ctl_start + ctl_rel
        ncode = field(d, '<I', ctl_at + 0x704, entry)[0]
        code_end = code_rel + ncode
        if code_end > code_bytes: red(f'{entry}: code section lies outside the code region')
        ranges.append((code_rel, code_end, ctl_at))
    # Validate coverage before copying code: overlapping descriptors can reference the same bytes repeatedly.
    cursor = 0
    for start, end, _ in sorted(ranges):
        if start != cursor: red(f'{where}: code sections overlap or have gaps')
        cursor = end
    if cursor != code_bytes: red(f'{where}: code sections do not cover the code region')
    out = []
    for i, (start, end, ctl_at) in enumerate(ranges):
        entry = f'{where} entry {i}'
        ctl = span(d, ctl_at, 0x880, entry)
        code = span(d, code_start + start, end - start, entry)
        st = 'cs' if code[:4] == CS_MAGIC else sph_stage(code) if code[:4] == GFX_MAGIC else None
        if not st: red(f'{entry}: unknown shader stage')
        if len(code) < (0x30 if st == 'cs' else 0x80): red(f'{entry}: truncated code header or SPH')
        why = check(entry, st, ctl, code)
        if why: red(f'{entry}: {why}')
        out.append((f'{label}#NXSD@{i}', st, ctl, code))
    return out

NXSH_STAGES = {b'NXVS': 'vs', b'NXFS': 'ps', b'NXCS': 'cs', b'NXGS': 'gs', b'NXHS': 'hs', b'NXDS': 'ds'}

NXSH_RE = re.compile(rb'NX[VFCGHD]S')

def nxsh_shader(d, base, label, strict=True):
    """Media.Vision's NXVS / NXFS / NXCS shader container (Digimon Story Time Stranger .shad files and main):
    magic, u32 total size, u32 reserved (0), u32 control offset, u32 control length, u32 code offset, u32 code length."""
    where = f'{label} {d[base:base + 4].decode("latin1")}@{base:#x}'
    fail = (lambda msg: red(f'{where}: {msg}')) if strict else (lambda _: None)
    if base + 0x1c > len(d): return fail('truncated header')
    magic = bytes(d[base:base + 4])
    if magic not in NXSH_STAGES: return fail('unknown shader magic')
    total, reserved, coff, clen, koff, klen = struct.unpack_from('<6I', d, base + 4)
    if strict:
        if total != len(d) - base: return fail(f'size {total:#x} does not match {len(d) - base:#x} bytes')
    elif reserved or total < 0x1c or base + total > len(d):
        return None
    if coff < 0x1c or clen < 0x24 or coff + clen > total: return fail('control section lies outside container')
    if koff < 0x1c or not klen or koff + klen > total: return fail('code area lies outside container')
    if not (coff + clen <= koff or koff + klen <= coff): return fail('control section and code area overlap')
    ctl, code = d[base + coff:base + coff + clen], d[base + koff:base + koff + klen]
    if not strict and ctl[:4] != CTL_MAGIC: return None
    st = _glslc.glslc_stage(ctl, code)
    if st != NXSH_STAGES[magic]: return fail(f'stage {st!r} does not match {magic.decode()}')
    if len(code) < (0x30 if st == 'cs' else 0x80): return fail('truncated code header or SPH')
    why = check(where, st, ctl, code)
    if why: return fail(why)
    return (f'{label}#NXSH@{base:#x}', st, ctl, code)

def nxsh_embedded(d, label, offsets=None):
    """Embedded Media.Vision NXVS / NXFS / NXCS shader containers (Digimon Story Time Stranger's main holds its post-processing, present and compute shaders in this form)."""
    if offsets is None and CTL_MAGIC not in d: return []
    out, end = [], 0
    for at in ((m.start() for m in NXSH_RE.finditer(d)) if offsets is None else offsets):
        if at < end: continue
        hit = nxsh_shader(d, at, label, strict=False)
        if hit is not None:
            out.append(hit)
            end = at + struct.unpack_from('<I', d, at + 4)[0]
    return out

def bahs_shaders(d, label):
    # agl's .sharcfb shares the BAHS magic, but holds reflection and fallback data without NVN control sections.
    if label.endswith('.sharcfb') and len(d) >= 0x20 and struct.unpack_from('<I', d, 8)[0] == len(d) and CTL_MAGIC not in d:
        return []
    rsz, region = field(d, '<II', 0x18, f'{label} BAHS header')
    if region + rsz > len(d): red(f'{label} BAHS code region out of bounds')
    found = []
    for a in range(0, region - 16, 4):
        off, z, csz, rel = struct.unpack_from('<IIIi', d, a)
        nvn2 = 0x48 <= csz < 0x10000 and 0 <= a + rel and a + rel + csz <= region and nvn2_ctl(d[a + rel:a + rel + csz])
        # control length: Mario 0x880 / 0x88c, 3D World's BAHS version 9 0x848; NVN2 (Donkey Kong Bananza's agl resources) 0xd8
        if z or not (nvn2 or csz in (0x880, 0x88c) or 0x760 <= csz < 0x880) or off % 0x100: continue
        c = a + rel
        if c < 0 or c + csz > region or d[c:c + 4] != CTL_MAGIC: continue
        n = struct.unpack_from('<I', d, c + (0x44 if nvn2 else 0x704))[0]
        if off + n > rsz: continue
        code, ctl = d[region + off:region + off + n], d[c:c + csz]
        st = nvn2_stage(ctl, code) if nvn2 else 'cs' if code[:4] == CS_MAGIC else sph_stage(code) if code[:4] == GFX_MAGIC else None
        if not st or check(label, st, ctl, code): continue
        found.append((a, c, (f'{label}#BAHS@{a:#x}', st, ctl, code)))
    # A program entry never lies inside a control section. An NVN2 section's +0x38..+0x47 (instruction length, c1 start and end, code length: 0x1100, 0, 0x1100, 0x1100) reads as
    # an entry whose offset, control length and control distance are all that length: Ocarina of Time's agl_common.sharcb@0x357f0 paired compute shader 30's control with a vertex
    # shader's code, a shader the game never loads, and its SPH came to the translator as an instruction ("Ampere instruction 481 at 0x0"). Each section counts with its own
    # length (ctl_len), not the length an entry gives it, which for such a false entry covers real entries after it
    spans = {(c, c + ctl_len(s[2])) for _, c, s in found}
    candidates = [(a, s) for a, _, s in found if not any(lo <= a < hi for lo, hi in spans)]
    # A validated binary array is authoritative: descriptor-shaped words may also
    # occur after the control header, inside a record's other payload. Mario Kart
    # World 1.8.0's DrivePassShaderDefault has one at 0xa1de4, outside its 2,580
    # record entries, pairing compute control with unrelated vertex code.
    offsets = {a for a, _ in candidates}
    array = bahs_binary_records(d, region, offsets)
    if array is not None:
        records, end = array
        offsets.intersection_update(a for a, _ in records)
        bahs_variations(d, label, offsets, records, end)
    return [s for a, s in candidates if a in offsets]

def sead_prim_nvn1(d, label):
    """NVN1 primitive drawer and font programs share the four-offset header. Both controls precede the code areas."""
    if d[:4] != b'\x10\0\0\0' or d[0x10:0x14] != CTL_MAGIC or nvn2_ctl(d[0x10:0x58]): return []
    vc, pc, vk, pk = struct.unpack_from('<4I', d)
    if not (vc < pc < vk < pk < len(d)): return []
    out = []
    for stage, c, cend, k, kend in (('vs', vc, pc, vk, pk), ('ps', pc, vk, pk, len(d))):
        if cend - c < 0x760 or d[c:c + 4] != CTL_MAGIC or nvn2_ctl(d[c:c + 0x48]): return []
        nc = struct.unpack_from('<I', d, c + 0x20)[0]
        nk = struct.unpack_from('<I', d, c + 0x704)[0]
        if not (0x760 <= nc <= cend - c and 0x80 <= nk <= kend - k): return []
        ctl, code = d[c:c + nc], d[k:k + nk]
        if sph_stage(code) != stage or check(label, stage, ctl, code): return []
        out.append((f'{label}#SEADPRIM#var0', stage, ctl, code))
    return out

def sead_prim_shaders(d, label):
    """sead's primitive drawer (Ring Fit Adventure, Donkey Kong Bananza): four u32 offsets for vertex control, pixel control, vertex code and pixel code.
    NVN2 controls name their own length at +0x30 and the code length at +0x44."""
    if shaders := sead_prim_nvn1(d, label): return shaders
    if len(d) < 0x10: return []
    offs = struct.unpack_from('<4I', d)
    out = []
    for st, c, k in (('vs', offs[0], offs[2]), ('ps', offs[1], offs[3])):
        if not (0x10 <= c and c + 0x48 <= len(d) and nvn2_ctl(d[c:c + 0x48])): return []
        own = struct.unpack_from('<I', d, c + 0x30)[0]
        ctl = d[c:c + max(own, 0x48)]
        n = struct.unpack_from('<I', ctl, 0x44)[0]
        code = d[k:k + n]
        if len(code) != n or nvn2_stage(ctl, code) != st or check(label, st, ctl, code): return []
        out.append((f'{label}#SEADPRIM@{c:#x}', st, ctl, code))
    return out

def ndsr_shaders(d, label):
    """agl's NDSR pack (Lib/agl/agl_resource.*.sarc.zs agl_ndsr.pck, Donkey Kong Bananza: the dynamic super-resolution upscaler that writes the frame's output): 'NDSR', then from +0x10
    16-byte records up to a zero one: u32 control section offset, u32 (control length << 4 | type), u32 code area offset, u32 (code length / 16 << 8 | type). Records whose first word
    is an NVN2 control section are shaders (types 0 / 3 graphics, 6 compute; a vertex record is followed by its pixel record); the others (type 0xb, 0x50c) hold constant data.
    The control section's stage byte (+0x56) and its code length (+0x44) decide the stage and the code area, as for BNSH.
    The records start at +0x14 in Splatoon Raiders' pack, whose header has another word and other values (+4 0x40100, against 0x300 in Bananza's), so the start is the one whose first
    records point at control sections. Read from +0x10 the same pack gave no shader, the upscaler's draws were skipped and every 3D frame reached the window black"""
    if d[:4] != b'NDSR' or len(d) < 0x20: return []
    def records_from(o):   # how many of the first records point at an NVN2 control section
        count = min(16, (len(d) - o) // 16)
        records = struct.iter_unpack('<4I', d[o:o + 16 * count])
        return sum(1 for c, _, _, _ in records if c + 0x48 <= len(d) and nvn2_ctl(d[c:c + 0x48]))
    out = []; o = max((0x10, 0x14), key=records_from); prog = None
    while o + 16 <= len(d):
        c, cl, k, _ = struct.unpack_from('<4I', d, o)
        if not (c or cl or k or _): break
        # Entries are 8 bytes, a shader's control and code areas two of them, so data entries can shift the next shader by 8 (the second network of Ocarina of Time's NDVE file: u32 offset, u32 length << 4 | type)
        if not (c + 0x48 <= len(d) and nvn2_ctl(d[c:c + 0x48])): o += 8; continue
        o += 16
        ctl = d[c:c + max(cl >> 4, 0x48)]
        code = d[k:k + struct.unpack_from('<I', ctl, 0x44)[0]]
        st = nvn2_stage(ctl, code)
        if st is None or check(label, st, ctl, code): continue
        where = f'{label}#NDSR@{c:#x}'
        out.append((where, st, ctl, code))
        if st == 'vs': prog = where
        elif st == 'ps' and prog: BAHS_VAR[prog] = BAHS_VAR[where] = f'{label}#NDSR#{prog.rsplit("@", 1)[1]}'; prog = None
    return out

def ndve_shaders(d, label):
    """nn::ndve's movie enhancement file (Ocarina of Time's Movie/Ndve/Ndve-Nvn2-vid_seq5.dat.zs; Mario Kart 8 Deluxe Switch 2's UI/cmn/rouleau/Ndve-Nvn2-Legacy-vid_seq4.dat:
    the roulibr compute networks that upscale its movies). 'NDVE', +0x04 version (0x0ff00005), +0x08 u32 length of the first NDSR pack (0 when absent), +0x0c u32 length of the
    second NDSR pack, +0x10 u32 length of the roulibr networks, +0x14 u32 count, count 8-byte model records (a kind, a float scale), then pack 0, pack 1 (each NDSR pack's offsets
    count from its own start), then the networks: their tables (u32 count, 1, u32 table length, u32, then per shader u32 control offset, control length, code length, 0) give the
    same shaders as the control sections themselves, each naming its own length (+0x30) and its code area's (+0x44), the code area right behind it. Without both NDSR packs the
    movies' dispatches had no compute shader"""
    if len(d) < 0x18: return []
    sz0, sz1, _, cnt = struct.unpack_from('<4I', d, 8)
    p0 = 0x18 + 8 * cnt; p1 = p0 + sz0; nets = p1 + sz1
    if p0 > len(d): return []
    out = []
    if sz0: out.extend(ndsr_shaders(d[p0:p1], label))
    if sz1: out.extend(ndsr_shaders(d[p1:nets], label))
    return out + roulibr_networks(d, nets, label, 'NDVE')

def roul_shaders(d, label):
    """Rouleau movie enhancement file without the NDVE wrapper (Metroid Prime 4: Beyond Switch 2 Edition's RouleauForCinematics-Nvn2-*.dat): 'ROUL', u32 version (0x0ff00001),
    u32 NDSR pack length sz, then the NDSR pack at +0x0c..+0x0c+sz followed by roulibr compute networks."""
    if len(d) < 0x10 or d[:4] != b'ROUL': return []
    sz = struct.unpack_from('<I', d, 8)[0]
    nets = 0xc + sz
    if nets > len(d): return []
    out = ndsr_shaders(d[0xc:nets], label) if sz >= 0x20 else []
    return out + roulibr_networks(d, nets, label, 'ROUL')

def roulibr_networks(d, start, label, tag):
    """roulibr's compute networks from start on: each NVN2 control section names its own length (+0x30) and its code area's (+0x44), the code area right behind it"""
    out = []
    c = d.find(CTL_MAGIC, start)
    while c >= 0:
        if not c & 3 and c + 0x48 <= len(d) and nvn2_ctl(d[c:c + 0x48]):
            own, n = struct.unpack_from('<I', d, c + 0x30)[0], struct.unpack_from('<I', d, c + 0x44)[0]
            ctl, code = d[c:c + own], d[c + own:c + own + n]
            st = nvn2_stage(ctl, code)
            if st and len(code) == n and not check(label, st, ctl, code): out.append((f'{label}#{tag}@{c:#x}', st, ctl, code))
        c = d.find(CTL_MAGIC, c + 4)
    return out

def roulibr_table(d):
    """Whether d starts as roulibr's network file does without the NDVE wrapper (Tears of the Kingdom Switch 2 Edition's Lib/Rouleau/rouleau_resource-legacy.Nin_Ounce_NVN2.sarc.zs,
    member roulibr_nvn.dat: 7 networks of 9 or 10 shaders, then 12 more in another form): u32 count, 1, the table's length (16 + 16 count), a u32, then per shader the control section's
    offset from the table, its length and the code area's length, and 0. Every entry is checked against the control section it points at"""
    if len(d) < 0x20: return False
    cnt, one, tl, _ = struct.unpack_from('<4I', d)
    if one != 1 or not 0 < cnt <= 64 or tl != 16 + 16 * cnt or tl > len(d): return False
    for i in range(cnt):
        c, cl, kl, z = struct.unpack_from('<4I', d, 16 + 16 * i)
        if z or c & 3 or c < tl or c + 0x48 > len(d) or c + cl + kl > len(d) or not nvn2_ctl(d[c:c + 0x48]) or struct.unpack_from('<I', d, c + 0x30)[0] != cl or struct.unpack_from('<I', d, c + 0x44)[0] != kl:
            return False
    return True

BAHS_VAR = {}   # BAHS entry label → the program variation it belongs to (bahs_variations; var_pairs pairs by it)

def bahs_binary_records(d, region, taken):
    """Validated binary array: (entry-offset/kind records, array end), or None for
    an unrecognized layout. Used both to identify shaders and pair variations."""
    if not taken: return
    arr = min(taken) - 0x18
    if arr < 0x20: return
    asz, acnt = struct.unpack_from('<II', d, arr)
    end = arr + asz
    strays = max(1, len(taken) // 100)
    if not acnt or end > region or acnt < len(taken) - strays: return
    o, recs = arr + 8, []
    for _ in range(acnt):
        if o + 0x20 > end: return
        rs, kind = struct.unpack_from('<II', d, o)
        if rs < 0x20: return
        recs.append((o + 0x10, kind)); o += rs
    # Every candidate is a record's entry, apart from stray scan matches (Donkey
    # Kong Bananza's agl_common: 1,556 candidates, 1,555 records). Allow one
    # stray or up to 1 % in larger arrays. A larger disagreement leaves the layout unrecognized.
    if o != end or len(taken - {a for a, _ in recs}) > strays: return
    return recs, end

def bahs_variations(d, label, taken, recs, o):
    """The variations of an agl BAHS file's programs, for var_pairs. The table area holds a binary array (u32 byte size, u32 count, then per binary a record: u32 record size, u32 kind
    (0 vertex, 1 fragment, 3 compute), two u32, the 16-byte entry bahs_shaders reads) and right after it a program array (u32 byte size, u32 count, then per program: u32 record size,
    u32 name length, u32 stage mask, u32 index of its first binary, its name, its macros). A program's binaries run from its first index to the next program's; the n-th vertex binary
    and the n-th fragment binary in that range are one variation. Breath of the Wild: 109 of the 543 pairs drawn on a cold start in Zora's Domain came from these files, and none was in
    shader_pairs.tsv, which paired only BNSH variations. A file whose arrays do not read back gives no pairs"""
    acnt = len(recs)
    if o + 8 > len(d): return
    psz, pcnt = struct.unpack_from('<II', d, o)
    if o + psz > len(d) or not pcnt: return
    q, bases = o + 8, []
    for _ in range(pcnt):
        if q + 16 > o + psz: return
        rs, _nl, _mask, base = struct.unpack_from('<IIII', d, q)
        if rs < 16 or base > acnt or (bases and base < bases[-1]): return
        bases.append(base); q += rs
    if q != o + psz: return
    bases.append(acnt)
    for p in range(pcnt):
        seen = [0, 0]
        for i in range(bases[p], bases[p + 1]):
            a, k = recs[i]
            if k > 1: continue   # compute and the other kinds pair with nothing
            if a in taken: BAHS_VAR[f'{label}#BAHS@{a:#x}'] = f'{label}#BAHS#prog{p}#var{seen[k]}'
            seen[k] += 1

PACX4_ROOTS = {b'PACx403L': b'PACx402L', b'PACx405L': b'\0\0\0\x00405L'}

def pacx4_unchunk(d, at, chunks, n, where):
    """The bytes of a PACx 4 part: its chunks, (stored length, length) each, back to back in d from at; a chunk whose two lengths are equal is stored as it is, the others are LZ4 blocks"""
    out = bytearray()
    for c, u in chunks:
        raw = span(d, at, c, where)
        if c != u:
            try: raw = lz4_block(raw, u)
            except ValueError as e: red(f'{where}: invalid LZ4 chunk at {at:#x}: {e}')
        out += raw
        at += c
    if len(out) != n: red(f'{where}: its chunks give {len(out):#x} bytes, its length is {n:#x}')
    return bytes(out)

PACX402 = b'PACx402L'

def pacx402_outer(d):
    """OLYMPIC GAMES TOKYO 2020's NeedleShader.pac (in its musashi CPKs): a PACx 402 file whose root is itself LZ4-chunked at the end of the file, as in PACx 403 but with no dependency
    table: +0x0c the file's length, +0x10 the root's offset, stored length and length, +0x20 a u32 chunk count, then (stored length, length) u32 pairs; the root is a plain PACx 402
    archive whose blocks lie in this file (pacx4_parts). A plain 402 root (+0x10 holds its tree length, not an offset) fails these checks.
    → (root offset, stored length, length, chunks), or None"""
    if len(d) < 0x2c or bytes(d[:8]) != PACX402: return None
    size, roff, rstored, rlen = struct.unpack_from('<IIII', d, 0x0c)
    n, = struct.unpack_from('<I', d, 0x20)
    if size != len(d) or not 0 < n <= 0x10000 or 0x24 + 8 * n > roff or roff + rstored > len(d) or not rstored or rlen < 0x30: return None
    chunks = list(struct.iter_unpack('<II', d[0x24:0x24 + 8 * n]))
    if sum(c for c, _ in chunks) != rstored or sum(u for _, u in chunks) != rlen or any(c > u for c, u in chunks): return None
    return roff, rstored, rlen, chunks

def pacx4_parts(d, label):
    """Hedgehog Engine 2's PACx 403 and 405 archives. Header: +0x10 the root's offset, stored length and length, +0x20 the
    length of the dependency table at +0x30 (archives this one needs; 1,068 of the game's have one), +0x24 that of the root's chunk table after it: a u32 count, then (stored length,
    length) u32 pairs. The root has a PACx 402 header in 403, or a 405 header with a zero signature in 405. Both give the length of the type and file trees (from +0x30) at +0x10 and
    that of the block table after them at +0x14 (0 when the root holds the
    resources itself): a u64 count and a pointer to 0x20-byte entries (name pointer; stored length, length, offset in this file, chunk count, all u32; pointer to the chunk pairs).
    Each block has its resources as they are. A zero name pointer denotes an unnamed block. Only archives whose root names a shader type have their blocks decoded.
    → (name, bytes) of the root and of each block"""
    magic = bytes(d[:8]); outer = pacx402_outer(d) if magic == PACX402 else None
    root_magic = PACX402 if outer else PACX4_ROOTS[magic]
    where = f'{label}: PACx {magic[4:7].decode()}'
    root_version = root_magic[4:7].decode()
    if outer: roff, rstored, rlen, chunks = outer
    else:
        roff, rstored, rlen, deps, ctab = field(d, '<III4xII', 0x10, f'{where} header')
        table = f'{where} root chunk table'
        n, = field(d, '<I', 0x30 + deps, table)
        if not n or 4 + 8 * n > ctab: red(f'{where} root chunk count {n} in a table of {ctab:#x} bytes')
        chunks = list(struct.iter_unpack('<II', span(d, 0x34 + deps, 8 * n, table)))
        if sum(c for c, _ in chunks) != rstored: red(f'{where} root chunks do not add up to its stored length {rstored:#x}')
    root = pacx4_unchunk(d, roff, chunks, rlen, f'{where} root')
    if root[:8] != root_magic: red(f'{where} root is not a PACx {root_version} archive')
    if b'Shader' not in root: return []   # the type tree names no shader type (VertexShader, PixelShader, ComputeShader in NeedleShader.pac)
    trees, info = field(root, '<II', 0x10, f'{label}: PACx {root_version} root header')
    out = [('root', root)]
    if not info: return out
    nb, tab = field(root, '<QQ', 0x30 + trees, f'{where} block table')
    blocks = list(struct.iter_unpack('<QIIIIQ', span(root, tab, 0x20 * nb, f'{where} block entries')))
    if 0x10 + sum(0x20 + 8 * b[4] for b in blocks) != info: red(f'{where} block table is not {info:#x} bytes')
    for i, (name, stored, ln, off, nch, cptr) in enumerate(blocks):
        nm = root[name:root.find(b'\0', name)].decode('utf-8', 'replace') if 0 < name < len(root) else str(i)
        cks = [struct.unpack_from('<II', span(root, cptr + 8 * k, 8, f'{label}/{nm}: chunk {k}')) for k in range(nch)]
        if sum(c for c, _ in cks) != stored: red(f'{label}/{nm}: the chunks do not add up to the block\'s stored length {stored:#x}')
        out.append((nm, pacx4_unchunk(d, off, cks, ln, f'{label}/{nm}')))
    return out

PG_STAGES = {b'VSO\0': 'vs', b'HSO\0': 'hs', b'DSO\0': 'ds', b'GSO\0': 'gs', b'PSO\0': 'ps', b'CSO\0': 'cs'}

def pgdat_members(d, label):
    """A PlatinumGames DAT archive: 'DAT\\0', u32 file count, then the offsets of five tables: file offsets (u32 each), extensions (4 bytes each), names (u32 name length, then one name of that
    length each), file lengths (u32 each), a name hash map. Members may be DAT archives again. → [(name, data)], or None when the tables do not fit the data (another game's file that only starts
    with the same four bytes is then scanned as before)"""
    n, ot, et, nt, st = struct.unpack_from('<5I', d, 4)
    if not n: return []
    if max(ot + 4 * n, st + 4 * n, nt + 4) > len(d): return None
    offs, sizes, w = struct.unpack_from(f'<{n}I', d, ot), struct.unpack_from(f'<{n}I', d, st), struct.unpack_from('<I', d, nt)[0]
    if nt + 4 + w * n > len(d) or any(o + s > len(d) for o, s in zip(offs, sizes)): return None
    names = [d[nt + 4 + w * i:nt + 4 + w * (i + 1)].split(b'\0')[0].decode(errors='replace') for i in range(n)]
    return [(nm, d[o:o + s]) for nm, o, s in zip(names, offs, sizes)]

def pg_shader(d, label):
    """A PlatinumGames shader object (Bayonetta 3: 8,024 in root_000.pkz's shader*.dat and autoshadereff.dat): 'VSO\\0' / 'PSO\\0' / 'CSO\\0' / 'HSO\\0' / 'DSO\\0' (the stage), 4 version bytes
    (bytes 6 and 7: the GPU code version, 1.9 to 1.16, which the engine checks against the driver's, main+0xd0da20), u32 control length, u32 control offset (0x18), u32 code length, u32 code offset; nothing else. One stage each: the engine binds its programs per stage,
    so they are paired as single-stage programs (separable_pairs)"""
    st = PG_STAGES[d[:4]]
    nctl, octl, ncode, ocode = struct.unpack_from('<4I', d, 8)
    if octl + nctl > len(d) or ocode + ncode > len(d): red(f'{label}: shader object sections out of bounds')
    ctl, code = d[octl:octl + nctl], d[ocode:ocode + ncode]
    why = check(label, st, ctl, code)
    if not why and st != 'cs' and sph_stage(code) != st: why = f'the SPH stage {sph_stage(code)} does not match the object\'s magic'
    if why: red(f'{label} ({st}): {why}')
    return [(f'{label}#PGSO', st, ctl, code)]

def pg_sized_shader(d, label):
    """PlatinumGames' binding-table form: u32 prefix length (including itself), bindings, u32 code length, code, u32 control length, control. NieR:Automata's 1,371 objects in five DATs
    all have a 0x88-byte prefix and 0x880 control bytes; keys match the objects passed to NVN at boot. Recognize the section boundaries and NVN magics, without relying on a title or filename."""
    if len(d) < 12: return []
    prefix = struct.unpack_from('<I', d)[0]
    if prefix < 4 or prefix & 3 or prefix + 8 > len(d): return []
    ncode = struct.unpack_from('<I', d, prefix)[0]
    codeoff, ctlsize = prefix + 4, prefix + 4 + ncode
    if ncode < 0x80 or ctlsize + 4 > len(d) or d[codeoff:codeoff + 4] not in (GFX_MAGIC, CS_MAGIC): return []
    nctl = struct.unpack_from('<I', d, ctlsize)[0]
    ctloff = ctlsize + 4
    if nctl < 0x760 or ctloff + nctl != len(d) or d[ctloff:ctloff + 4] != CTL_MAGIC: return []
    ctl, code = d[ctloff:], d[codeoff:ctlsize]
    st = 'cs' if code[:4] == CS_MAGIC else sph_stage(code)
    if st is None: red(f'{label}: binding-table shader has an unknown SPH stage')
    why = check(label, st, ctl, code)
    if why: red(f'{label} ({st}): {why}')
    return [(f'{label}#PGSO', st, ctl, code)]

SCNE = b'SCNE'

def bea_members(d, label):
    """NintendoWare Bezel Engine archive ('.bea', magic 'SCNE', a NintendoWare binary file of version 0x10100; Big Brain Academy: Brain vs. Brain keeps nearly all of RomFS in 603 of them):
    +0x20 u64 entry count, +0x28 u64 offset of the entry pointer array (u64 each), each pointing at a 0x30-byte 'ASST' entry {+0x10 u16 kind, u16 alignment shift, u32 stored length,
    u32 length, +0x20 u64 data offset, +0x28 u64 name offset (u16 length + the path)}. Every entry of the game's 7,665 is one zstd frame (kind 2, and 258 for the one sound project),
    even the two whose stored length equals their length, so the frame magic decides.
    Bezel Engine 2.9 (version 0x60000; Super Mario Party Jamboree's 949 archives, 127,203 entries) keeps the entries themselves at +0x28, back to back, each 0x48 bytes (its size is the u32 at
    'ASST' +4): an 8-byte type tag ('_G3DSHA', '_TEXDATA', …) at +0x1c and a 16-byte hash come before the data and name offsets, which are the last two u64 of the entry in both forms.
    → (path, data) of each entry"""
    n, arr = struct.unpack_from('<QQ', d, 0x20)
    inline = d[arr:arr + 4] == b'ASST'
    zstd, o = None, arr
    for i in range(n):
        if not inline: o = struct.unpack_from('<Q', d, arr + 8 * i)[0]
        if d[o:o + 4] != b'ASST': red(f'{label}: entry {i} @{o:#x} is not an ASST entry')
        size = struct.unpack_from('<I', d, o + 4)[0] if inline else 0x30
        csz, usz = struct.unpack_from('<II', d, o + 0x14)
        off, nm = struct.unpack_from('<QQ', d, o + size - 0x10)
        if inline: o += size
        path = d[nm + 2:nm + 2 + struct.unpack_from('<H', d, nm)[0]].decode('utf-8', 'replace')
        data = d[off:off + csz]
        if data[:4] == ZSTD_MAGIC:
            zstd = zstd or zstd_mod(); data = zstd.decompress(data)
        if len(data) != usz: red(f'{label}/{path}: {len(data):#x} bytes, the entry says {usz:#x}')
        yield path, data

TFXO = b'.tfxo file\0'

def tfxo_shaders(d, label):
    """YEBIS (Silicon Studio's post-effect library: bloom, glare, depth of field, SSAO …) keeps its compiled effects in one '.tfxo file' (Pokémon Sword 1.3.2: a 39.5 MB zlib stream in main,
    3,155 shaders, see tfxo_streams): a text header (the file length, the shader count, 'hlsl', 'TexUtil_NVN_NX', the technique list 'tech_…,vs_…,ps_…'), then the shaders, each a control section
    (its own length at +0x20: 0x850 on SDK 7) directly followed by its code area (control +0x704 bytes). The effect sets each stage as a program of its own (separable_pairs)"""
    return contiguous_shaders(d, label, 'TFXO')

def contiguous_shaders(d, label, tag):
    """NVN control sections immediately followed by their code areas."""
    out = []
    for m in re.finditer(re.escape(CTL_MAGIC), d):
        a = m.start()
        if a + 0x24 > len(d): continue   # the magic too near the end to start a control section
        n = struct.unpack_from('<I', d, a + 0x20)[0]
        if not 0x760 <= n <= 0x880: continue
        ctl = span(d, a, n, f'{label}: the control section at {a:#x}'); ncode = struct.unpack_from('<I', ctl, 0x704)[0]; code = d[a + n:a + n + ncode]
        st = 'cs' if code[:4] == CS_MAGIC else sph_stage(code) if code[:4] == GFX_MAGIC else None
        if not st: red(f'{label}: the control section at {a:#x} is not followed by a code area')
        why = check(label, st, ctl, code)
        if why: red(f'{label}: shader at {a:#x}: {why}')
        out.append((f'{label}#{tag}@{a:#x}', st, ctl, code))
    return out

def tfxo_streams(d, label):
    """YEBIS effect files linked into a module as zlib streams (Pokémon Sword: one, at main+0x1c98ed9 in 1.3.2, read through the engine's own inflate): a stream is taken when its first bytes
    inflate to the '.tfxo file' header"""
    import zlib
    out = []
    for m in ZLIB_HEAD.finditer(d):
        try: head = zlib.decompressobj().decompress(d[m.start():m.start() + 4096], len(TFXO))   # a dynamic block's code tables come first
        except zlib.error: continue
        if head != TFXO: continue
        z = zlib.decompressobj(); x = z.decompress(d[m.start():])
        out += tfxo_shaders(x, f'{label}@{m.start():#x}')
    return out

SUMO_NX, NVNSH, SUMO_MUX = b'Ninty_NX' + bytes(8), b'NVNsh\0', b'MuxFDMR\x02'

def sumo_members(d, label):
    """Sumo's MuxFDMR v2: two buffer lengths at +24/+32, one or two zlib streams whose stored lengths start at +40."""
    if len(d) < 44: red(f'{label}: truncated MuxFDMR header')
    head, n = struct.unpack_from('<I', d, 8)[0], d[18]
    if d[17] != 2 or n not in (1, 2) or head != 44 + 4 * n or head > len(d): red(f'{label}: unsupported MuxFDMR layout')
    sizes = struct.unpack_from('<' + 'I' * n, d, 40)
    if head + sum(sizes) != len(d): red(f'{label}: MuxFDMR streams do not fit the file')
    import zlib
    for i, size in enumerate(sizes):
        expected = struct.unpack_from('<I', d, 24 + 8 * i)[0]
        z = zlib.decompressobj()
        raw = z.decompress(d[head:head + size], expected + 1)
        if not z.eof or z.unused_data or len(raw) != expected: red(f'{label}: MuxFDMR stream {i} length does not match its header')
        yield f'#MUX{i}', raw
        head += size

def sumo_program(d, base, size, co, ko, cn, kn, label, stage=None):
    if base < 0 or size < 0x34 or base + size > len(d) or cn < 0x760 or kn < 0x40 or min(co, ko) < 0x34 or max(co + cn, ko + kn) > size or not (co + cn <= ko or ko + kn <= co):
        red(f'{label}: shader ranges do not fit the container')
    ctl, code = d[base + co:base + co + cn], d[base + ko:base + ko + kn]
    st = _glslc.glslc_stage(ctl, code)
    if not st or stage is not None and st != stage: red(f'{label}: invalid shader stage')
    why = check(label, st, ctl, code)
    if why: red(f'{label}: {why}')
    return label, st, ctl, code

def sumo_shaders(d, label, sumo_offsets=None, nvnsh_offsets=None):
    """Sumo's Ninty_NX descriptors use container-relative ranges and their own relative offset; NVNsh v1 stores one stage per record. As with Needle's, a magic whose container
    does not fit the data is a literal in executable code, not a container (the split reads main whole, where a stop would end it); a container that fits must be valid."""
    out = []
    for at in ((m.start() for m in re.finditer(re.escape(SUMO_NX), d)) if sumo_offsets is None else sumo_offsets):
        r = at - 0x30
        if r < 0: continue
        base = r - struct.unpack_from('<Q', d, r + 0x28)[0]
        if base < 0 or r < base + 0x38: continue
        size = struct.unpack_from('<Q', d, base + 8)[0]
        if r + 0x40 > base + size or base + size > len(d): continue
        if struct.unpack_from('<I', d, base + 4)[0] != 1: red(f'{label}: unsupported Ninty_NX container version')
        co, ko, cn, kn = struct.unpack_from('<QQII', d, r)
        out.append(sumo_program(d, base, size, co, ko, cn, kn, f'{label}#SUMO@{r:#x}'))
    for h in ((m.start() for m in re.finditer(re.escape(NVNSH), d)) if nvnsh_offsets is None else nvnsh_offsets):
        if h + 0x34 > len(d) or not 0x34 <= struct.unpack_from('<I', d, h + 8)[0] <= len(d) - h: continue
        if struct.unpack_from('<H', d, h + 6)[0] != 1: red(f'{label}: unsupported NVNsh version')
        size, stage = struct.unpack_from('<I', d, h + 8)[0], struct.unpack_from('<I', d, h + 28)[0]
        if stage >= len(STAGES): red(f'{label}: invalid NVNsh stage {stage}')
        co, ko, kn, cn = struct.unpack_from('<4I', d, h + 32)
        out.append(sumo_program(d, h, size, co, ko, cn, kn, f'{label}#NVNSH@{h:#x}', STAGES[stage]))
    return out

PHYRE_STAGE_CLS = {
    'PShaderVertexProgram': 'vs',
    'PShaderFragmentProgram': 'ps',
    'PShaderGeometryProgram': 'gs',
    'PShaderHullProgram': 'hs',
    'PShaderDomainProgram': 'ds',
    'PShaderComputeProgram': 'cs',
}

def phyre_cluster_shaders(d, label):
    """PhyreEngine NVN RYHP clusters (Metalhead's Super Mega Baseball 3 .mt archives): concatenated RYHP (' NVN') clusters whose PShader*Program instance lists store each
    stage's control blob (u32 size at +0, 16-byte aligned) followed by its code area (u32 size at +5; headerless for compute)."""
    out, pos, n = [], 0, len(d)
    while True:
        base = d.find(b'RYHP', pos)
        if base < 0 or base + 0x5c > n:
            break
        _, hdr_sz, ns_sz, plat, ilist_cnt = struct.unpack_from('<5I', d, base)
        if plat != 0x4e564e20 or hdr_sz < 0x5c or base + hdr_sz + ns_sz > n:
            pos = base + 4
            continue
        ns_off = base + hdr_sz
        if ns_sz < 32:
            pos = base + 4
            continue
        ns_magic, _, n_types, n_classes, n_members, str_sz, _, _ = struct.unpack_from('<8I', d, ns_off)
        if ns_magic != 0x01020304:
            pos = base + 4
            continue
        cls_off = ns_off + 32 + n_types * 4
        str_off = cls_off + n_classes * 36 + n_members * 24
        ilist_off = ns_off + ns_sz
        if str_off + str_sz > ilist_off or ilist_off + ilist_cnt * 36 > n:
            pos = base + 4
            continue
        cur = ilist_off + ilist_cnt * 36
        for i in range(ilist_cnt):
            cid, cnt, tot_sz, obj_sz, arr_sz = struct.unpack_from('<5I', d, ilist_off + i * 36)
            if cur + tot_sz > n:
                break
            if 1 <= cid <= n_classes and cnt > 0 and obj_sz <= tot_sz and arr_sz >= 0x760:
                _, cf1, cf2 = struct.unpack_from('<3I', d, cls_off + (cid - 1) * 36)
                if cf2 < str_sz and (name_end := d.find(b'\0', str_off + cf2, str_off + str_sz)) >= 0:
                    cname = d[str_off + cf2:name_end].decode('ascii', 'replace')
                    st = PHYRE_STAGE_CLS.get(cname)
                    if st and d[cur + obj_sz:cur + obj_sz + 4] == CTL_MAGIC:
                        obj_stride = cf1 & 0x0fffffff
                        if obj_stride < 9 or cnt * obj_stride > obj_sz:
                            red(f'{label}: {cname} stride {obj_stride} does not fit {obj_sz} bytes for {cnt} instances')
                        apos = cur + obj_sz
                        for j in range(cnt):
                            o = cur + j * obj_stride
                            ctl_blob_sz, = struct.unpack_from('<I', d, o)
                            code_sz, = struct.unpack_from('<I', d, o + 5)
                            ctl_aligned = (ctl_blob_sz + 15) & ~15
                            code_aligned = (code_sz + 15) & ~15
                            where = f'{label} {cname}[{j}]'
                            if ctl_blob_sz < 0x760 or code_sz < 8 or apos + ctl_aligned + code_sz > cur + tot_sz:
                                red(f'{where}: shader spans ({ctl_blob_sz:#x}, {code_sz:#x}) exceed instance array')
                            ctl_raw = d[apos:apos + ctl_blob_sz]
                            code = d[apos + ctl_aligned:apos + ctl_aligned + code_sz]
                            if ctl_raw[:4] != CTL_MAGIC:
                                red(f'{where}: missing NVN control magic at {apos:#x}')
                            cn, = struct.unpack_from('<I', ctl_raw, 0x20)
                            if cn < 0x760 or cn > ctl_blob_sz:
                                red(f'{where}: control length {cn:#x} exceeds blob {ctl_blob_sz:#x}')
                            ctl = ctl_raw[:cn]
                            if why := check(where, st, ctl, code):
                                red(f'{where}: {why}')
                            out.append((f'{label}#PHYRE@{apos:#x}', st, ctl, code))
                            apos += ctl_aligned + code_aligned
            cur += tot_sz
        pos = max(base + 4, cur)
    return out

def phyre_shaders(d, label):
    """Phyre's NVN code immediately precedes its control section, unaligned in RYHP effects; loose blobs also prefix their two lengths (FFX/X-2). Unravel TWO also has headerless compute code."""
    out = []
    for m in re.finditer(re.escape(CTL_MAGIC), d):
        c = m.start()
        if c + 0x708 > len(d): continue
        cn = struct.unpack_from('<I', d, c + 0x20)[0]
        kn = struct.unpack_from('<I', d, c + 0x704)[0]
        k = c - kn
        if k < 0 or kn < 0x80 or cn < 0x760 or c + cn > len(d): continue
        ctl, code = d[c:c + cn], d[k:c]
        st = _glslc.glslc_stage(ctl, code)
        if st == 'cs' and code[:4] != CS_MAGIC and (d[:4] != b'RYHP' or CTL_MAGIC in code): continue
        if st and not check(label, st, ctl, code): out.append((f'{label}#PHYRE@{k:#x}', st, ctl, code))
    return out

def glacier_embedded(d, label):
    """Glacier's quad vertex programs in main. The two code areas precede their
    controls in reverse order. Verify each pairing at the loader call, which
    takes code in x1, control in x2 and the control length in w3."""
    built = None
    for match in re.finditer(CTL_MAGIC + b'\xc9\0\0\0', d):
        c = k = match.start()
        pair = []
        for _ in range(2):
            if not nvn2_ctl(d[c:c + NVN2_KEY_CTL]): break
            nc, nk = struct.unpack_from('<I16xI', d, c + 0x30)
            if not NVN2_KEY_CTL <= nc <= 0xffff or c + nc > len(d) or not 0x80 <= nk <= k: break
            k -= nk
            ctl, code = d[c:c + nc], d[k:k + nk]
            if nvn2_stage(ctl, code) != 'vs': break
            if built is None: built = adrp_targets(d, 0, len(d))
            size_arg = 0x52800003 | nc << 5  # mov w3, #nc
            if not any(0 < q - p <= 16 and d[p] & 31 == 1 and d[q] & 31 == 2
                       and q + 24 <= len(d) and size_arg in struct.unpack_from('<5I', d, q + 4)
                       for p in built.get(k, ()) for q in built.get(c, ())): break
            pair.append((f'{label}#RAW@{c:#x}', 'vs', ctl, code))
            c += nc
        if len(pair) == 2: return pair
    return []

def sarc_members(d, label='SARC'):
    """(name, bytes) of each member of a SARC: the header, SFAT (its entries), SFNT (the names), then the data, where every member lies. A member range outside the data
    (one spanning the whole archive would be scanned as the archive again, without end) is a damaged archive"""
    bom = d[6:8]
    if bom == b'\xff\xfe': order = '<'
    elif bom == b'\xfe\xff': order = '>'
    else: red(f'{label}: invalid SARC byte-order mark {bom.hex()}')
    hl, _, _, doff = field(d, order + 'HHII', 4, f'{label} SARC header')
    n = field(d, order + 'H', hl + 6, f'{label} SFAT header')[0]
    names = hl + 12 + 16 * n + 8
    if not names <= doff <= len(d): red(f'{label}: SARC data at {doff:#x}, its {n} entries and the names end at {names:#x}, the archive at {len(d):#x}')
    entry = struct.Struct(order + 'IIII')
    for i in range(n):
        _, attr, s, e = entry.unpack_from(d, hl + 12 + entry.size * i)
        if s == e and s <= len(d) - doff + 0x100: continue   # empty trailing member whose aligned start sits just past unpadded EOF (Pikmin 3 Deluxe: 0-byte exist.bin in 135 .szs archives)
        if not s <= e <= len(d) - doff: red(f'{label}: SARC member {i} at {s:#x}..{e:#x} of the data lies outside its {len(d) - doff:#x} bytes')
        if attr >> 24:   # up to the name's own NUL: splitting the rest of the archive per member was quadratic (Fire Emblem Fortune's Weave's Layout/Common.arc.zst: 6 minutes)
            o = names + (attr & 0xffffff) * 4; z = d.find(b'\0', o)
            nm = d[o:z if z >= 0 else len(d)].decode('utf-8', 'replace')
        else: nm = f'#{i}'
        yield nm, d[doff + s:doff + e]

SHARC = b'RAHS'

def sharc_shaders(d, label):
    """GIANTS Engine SHARC v11 (Farming Simulator 26's shared/shader_switch.sharc).
    A 0x2c-byte header gives the sizes of three entry tables (24, 32 and 20 bytes per entry). The data follows the tables:
    metadata blocks, then the shader members with their property records, side records and length-prefixed names.
    Each shader member starts with five LZMA1 property bytes and decodes to one GLSLC output. The game omits LZMA end markers,
    so the GLSLC header's output length and the section checks establish whether the shader is complete."""
    if len(d) < 0x2c: red(f'{label}: truncated SHARC header')
    version, _, _, header_size, metadata_count, shader_count, hierarchy_count = struct.unpack_from('<7I', d, 4)
    if version != 11 or header_size < 0x2c:
        red(f'{label}: SHARC version {version}, header size {header_size:#x}: layout this reader does not know')
    shader_table = header_size + 24 * metadata_count
    pos = shader_table + 32 * shader_count + 20 * hierarchy_count
    if pos > len(d): red(f'{label}: SHARC entry tables end at {pos:#x}, past the file size {len(d):#x}')

    for i in range(metadata_count):
        size, properties = struct.unpack_from('<IH', d, header_size + 24 * i)
        pos += size + 5 * properties
        if pos > len(d): red(f'{label}: SHARC metadata {i} runs past the file')

    found = []
    output_limit = 10_000_000
    for i in range(shader_count):
        size, properties, side_records, _, _, _, _, names = struct.unpack_from('<8I', d, shader_table + 32 * i)
        where = f'{label}#{i}'
        chunk = span(d, pos, size, f'{where}: SHARC compressed member')
        if len(chunk) <= 5: red(f'{where}: short SHARC LZMA member')
        pos += size + 5 * properties + 16 * side_records
        if pos > len(d): red(f'{where}: SHARC property or side records run past the file')
        for _ in range(names):
            _, length = field(d, '<BB', pos, f'{where}: SHARC name header')
            pos += 2 + length
            if pos > len(d): red(f'{where}: SHARC name runs past the file')

        props = chunk[0]
        dict_size = int.from_bytes(chunk[1:5], 'little')
        try:
            dec = lzma.LZMADecompressor(format=lzma.FORMAT_RAW, filters=[{
                'id': lzma.FILTER_LZMA1,
                'dict_size': min(dict_size, output_limit),   # a member cannot refer back further than the bytes it has decoded
                'lc': props % 9, 'lp': props // 9 % 5, 'pb': props // 45,
            }])
            raw = dec.decompress(chunk[5:], max_length=output_limit + 1)
        except (lzma.LZMAError, ValueError) as e:
            red(f'{where}: damaged SHARC LZMA stream ({e})')
        if len(raw) > output_limit: red(f'{where}: SHARC member exceeds the {output_limit:,}-byte decode limit')
        expected, _, _, _ = glslc_layout(raw, 0)
        if raw[:4] != GLSLC_MAGIC or not 0 < expected <= len(raw):
            red(f'{where}: incomplete SHARC GLSLC output ({len(raw)} bytes decoded, {expected} declared)')
        found.extend(_glslc.glslc_shaders(raw[:expected], where, offsets=(0,)))
    return found

def var_pairs(found):
    """(vertex or mesh key, pixel key) within the same BNSH variation; (vertex key, pixel key, 'prog') within the same BAHS program variation (bahs_variations).
    The tables stay separate; dmsh_build.py pads against both, as the pipeline prebuild uses both. A mesh shader is the stage before the pixel shader as a vertex shader is
    (NVN2: Ocarina of Time's foliage meshes leave locations unwritten that their pixel shaders read, which dmsh_meshstage.to_stage pads).
    (vertex key, geometry key, 'geo') within the same variation: geo_pairs.tsv (BNSH variations and other archives that hold whole programs; bahs_variations maps only
    vertex and pixel binaries, so a BAHS geometry shader still waits for a G row), the pairs dmsh_build.py builds a mesh library for when the geometry shader is a lean
    passthrough (dmsh_chain.mesh_pairs). Before, only the pairs a recording had drawn got one, so each new variation a game reached was drawn through the slow compute path first
    (Donkey Kong Bananza's SilverStarMaterial var18 and var28 with kernel 5d537f7630ec3671, Sublayer 1200).
    (task key or '-', mesh key, pixel key or '-', 'mesh') within the same variation: mesh_pairs.tsv, for the offline and device prebuild of Metal 4 mesh pipeline bases."""
    var = collections.defaultdict(dict)
    for where, st, ctl, code in found:
        g = where if '#var' in where else BAHS_VAR.get(where)
        if g: var[g][st] = skey(ctl, code)
    return ({(v[st], v['ps']) + (('prog',) if '#BAHS#prog' in g else ()) for g, v in var.items() for st in ('vs', 'ms') if st in v and 'ps' in v}
            | {(v['vs'], v['gs'], 'geo') for v in var.values() if 'vs' in v and 'gs' in v}
            | {(v.get('ts', '-'), v['ms'], v.get('ps', '-'), 'mesh') for v in var.values() if 'ms' in v})
