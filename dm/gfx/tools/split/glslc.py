"""Layer 1a GLSLC compiler output parsing, raw/loose/adjacent NVN scans, and standalone stage/material readers."""
import collections
import concurrent.futures as cf
import re
import struct
import subprocess

from romfs import os
from shader_binary import (CS_MAGIC, CTL_MAGIC, GFX_MAGIC, NVN2_KEY_CTL, check, field,
                           nvn2_ctl, nvn2_stage, red, span, sph_stage)
from split.compression import _oodle_close

RGXD = b'rgxd'
CGSB = b'CGSB'
SHAD = b'SHADSHAD'


def mshd_shaders(d, label):
    out, c = [], d.find(CTL_MAGIC)
    while c >= 0:
        nctl = field(d, '<I', c + 0x20, f'{label} MSHD control section @{c:#x}')[0]
        g = d.find(GFX_MAGIC, c + nctl)
        if nctl < 0x880 or g < 0 or g - c - nctl > 0x400: red(f'{label} MSHD control section @{c:#x}: length {nctl:#x}, no code area header after it')
        ncode = struct.unpack_from('<I', d, c + 0x704)[0]
        ctl, code = d[c:c + nctl], span(d, g, ncode, f'{label} MSHD @{c:#x} code area')
        if ncode < 0x34: red(f'{label} MSHD @{c:#x}: a code area of {ncode:#x} bytes, shorter than its header')
        st = sph_stage(code)
        if st != ('vs', 'ps')[len(out) % 2]: red(f'{label} MSHD @{c:#x}: stage {len(out)} is {st}, not alternating vertex / pixel')
        why = check(label, st, ctl, code)
        if why: red(f'{label} MSHD @{c:#x} {st}: {why}')
        out.append((f'{label}#MSHD#var{len(out) // 2}', st, ctl, code))
        c = d.find(CTL_MAGIC, g + ncode)
    if len(out) % 2: red(f'{label} MSHD: {len(out)} stages, not in pairs')
    return out

DBX = b'SHADERS\0'

DBX_UNIFORM = 127   # fixed-size uniform descriptor: char name[124] + 3 binding bytes (Guacamelee! 2 main +0x62e1c / +0x67518)

DBX_ENTRY = 29      # <6IBI: name_off, entry_off, u_start, u_cnt, data_off, data_len, kind (0 vs / 1 ps), shader_id (+0x62fe4)

DBX_BLOB_HEAD = 20  # <5I: code_len, ctl_len, n_uniforms, cbuf_size, flags (+0x67448 / +0x67500)

def dbx_shaders(d, label):
    """DrinkBox's SHADERS container (Guacamelee! STCE and Guacamelee! 2 shaders.dat.nx; verified against Guacamelee! 2 main +0x62ba0 and +0x673f0):
      'SHADERS\\0' + u8 endian (1 = little-endian)
      + u32 strtab_len + strtab (NUL-terminated UTF-8 shader source names and entry names)
      + u32 uniform_count + uniform_count * 127-byte uniform descriptors
      + u32 data_len + data (16-byte-aligned shader blobs)
      + u32 shader_count + shader_count * 29-byte entries ending at EOF.
    Each blob in data is a 20-byte header {u32 code_len, u32 ctl_len, u32 n_uniforms, u32 cbuf_size, u32 flags}, n_uniforms * 127-byte uniform descriptors,
    the GPU code area (code_len bytes), and the NVN control section (ctl_len bytes, 0x838 here).
    The engine caches pipelines in a vs_count * ps_count table (main +0x63300), so its shaders are single-stage programs paired through separable_pairs."""
    where = f'{label} SHADERS'
    if len(d) < 13 or d[:8] != DBX: red(f'{where}: truncated header')
    endian, strtab_len = struct.unpack_from('<BI', d, 8)
    if endian != 1: red(f'{where}: unsupported endian flag {endian}')
    strtab = span(d, 13, strtab_len, f'{where} string table')
    pos = 13 + strtab_len
    uniform_cnt, = field(d, '<I', pos, f'{where} uniform count'); pos += 4
    uniform_bytes = uniform_cnt * DBX_UNIFORM
    if uniform_bytes > len(d) - pos:
        red(f'{where}: {uniform_cnt} uniform records ({uniform_bytes:#x} bytes at {pos:#x}) lie outside the {len(d):#x} bytes there are')
    pos += uniform_bytes
    data_len, = field(d, '<I', pos, f'{where} data length'); pos += 4
    if data_len > len(d) - pos:
        red(f'{where}: {data_len:#x} bytes of shader data at {pos:#x} lie outside the {len(d):#x} bytes there are')
    data_start = pos; pos += data_len
    shader_cnt, = field(d, '<I', pos, f'{where} entry count'); pos += 4
    table_bytes = shader_cnt * DBX_ENTRY
    if pos + table_bytes != len(d):
        red(f'{where}: {shader_cnt} entries ({table_bytes:#x} bytes at {pos:#x}) do not end at file size {len(d):#x}')

    def cstr(off, what):
        if off >= len(strtab): red(f'{what}: string offset {off:#x} lies outside the {len(strtab):#x}-byte string table')
        end = strtab.find(0, off)
        if end < 0: red(f'{what}: unterminated string at {off:#x}')
        try: text = strtab[off:end].decode('utf-8')
        except UnicodeDecodeError: red(f'{what}: string at {off:#x} is not UTF-8')
        if any(ch in text for ch in '\t\r\n'): red(f'{what}: string {text!r} contains a control character that would break the shader map')
        return text

    entries = []
    for i in range(shader_cnt):
        item = f'{where} entry {i}'
        name_off, entry_off, u_start, u_cnt, d_off, d_sz, kind, _ = struct.unpack_from('<6IBI', d, pos + i * DBX_ENTRY)
        name, entry = cstr(name_off, f'{item} name'), cstr(entry_off, f'{item} entry')
        if u_start > uniform_cnt or u_cnt > uniform_cnt - u_start:
            red(f'{item} ({name}:{entry}): uniform range [{u_start}, {u_start + u_cnt}) lies outside {uniform_cnt} uniforms')
        if kind not in (0, 1):
            red(f'{item} ({name}:{entry}): unsupported shader kind {kind}')
        if d_sz < DBX_BLOB_HEAD or d_off > data_len or d_sz > data_len - d_off:
            red(f'{item} ({name}:{entry}): blob ({d_sz:#x} bytes at {d_off:#x}) lies outside the {data_len:#x}-byte data section')
        entries.append((i, name, entry, u_cnt, d_off, d_sz, kind))

    # Validate non-overlapping blobs before copying code or control sections.
    cursor = 0
    for _, name, entry, _, d_off, d_sz, _ in sorted(entries, key=lambda e: (e[4], e[5])):
        if d_off < cursor: red(f'{where} ({name}:{entry}): shader blob at {d_off:#x} overlaps preceding blob ending at {cursor:#x}')
        cursor = d_off + d_sz

    out = []
    for i, name, entry, u_cnt, d_off, d_sz, kind in entries:
        item = f'{where} entry {i} ({name}:{entry})'
        base = data_start + d_off
        code_len, nctl, n_uni, _, _ = struct.unpack_from('<5I', d, base)
        if n_uni != u_cnt:
            red(f'{item}: blob uniform count {n_uni} does not match entry count {u_cnt}')
        code_off = DBX_BLOB_HEAD + DBX_UNIFORM * n_uni
        ctl_off = code_off + code_len
        if ctl_off + nctl != d_sz:
            red(f'{item}: blob spans ({code_off:#x} + {code_len:#x} + {nctl:#x}) do not match entry size {d_sz:#x}')
        code = d[base + code_off:base + ctl_off]
        ctl = d[base + ctl_off:base + ctl_off + nctl]
        if nvn2_ctl(ctl): red(f'{item}: unsupported NVN2 control section')
        if code[:4] != GFX_MAGIC or len(code) < 0x80:
            red(f'{item}: graphics code area ({len(code):#x} bytes) missing header or truncated SPH')
        st = sph_stage(code)
        expected = ('vs', 'ps')[kind]
        if st != expected:
            red(f'{item}: code stage {st!r} does not match entry stage {expected!r}')
        why = check(item, st, ctl, code)
        if why: red(f'{item}: {why}')
        out.append((f'{label}#SHDR#{name}:{entry}', st, ctl, code))
    return out

def noire_wad_shaders(d, label):
    """RAGE's WAD v1 (L.A. Noire's out.wad.nx): u32 member count, then 12 bytes per member (u32 unknown, offset, size). After the last member is a length-prefixed name per entry
    (u16 length, then that many bytes). Only the VFP members contain the split GLSLC arrays this reader uses."""
    count, = field(d, '<I', 4, label)
    if not count: red(f'{label}: empty WAD table')
    directory = span(d, 8, 12 * count, f'{label} directory')
    _, last_offset, last_size = struct.unpack_from('<III', directory, len(directory) - 12)
    data_start = 8 + len(directory)
    names = data_end = last_offset + last_size
    if not data_start <= last_offset <= data_end <= len(d): red(f'{label}: WAD last member or names outside archive data')
    out = []
    shader_end = data_start
    for _, offset, size in struct.iter_unpack('<III', directory):
        n, = field(d, '<H', names, f'{label} member name length')
        name = span(d, names + 2, n, f'{label} member name')
        names += 2 + n
        if not name.endswith(b'.vfp.nx'): continue
        try: member = name.decode('utf-8')
        except UnicodeDecodeError: red(f'{label}: WAD shader member name is not UTF-8: {name!r}')
        if any(c in member for c in '\t\r\n'): red(f'{label}: WAD shader member name would break the shader map: {name!r}')
        where = f'{label}/{member}'
        if offset < data_start or offset + size > data_end: red(f'{where}: WAD member outside data region')
        if offset < shader_end: red(f'{where}: overlapping or unordered WAD shader members')
        shader_end = offset + size
        out.extend(noire_vfp_shaders(d[offset:shader_end], where))
    if not out: red(f'{label}: no VFP shader records')
    return out

def noire_vfp_shaders(d, label):
    """VFP stores GLSLC headers, control sections and code in three separate arrays at the end of the file."""
    _, headers_len, controls_len, code_len = field(d, '<4Q', 0, label)
    header_size = 0x120
    headers = len(d) - headers_len - controls_len - code_len
    if not headers_len or headers_len % header_size or headers < 32:
        red(f'{label}: invalid VFP array lengths')
    controls = headers + headers_len
    code = controls + controls_len
    out = []
    ctl_end = code_end = 0
    for h in range(headers, controls, header_size):
        where = f'{label}#VFP@{h:#x}'
        if d[h:h + 4] != b'\x91\x68\x86\x19': red(f'{where}: missing GLSLC header')
        ctl_offset, code_offset, code_size, ctl_size = struct.unpack_from('<4I', d, h + 0xc0)
        if ctl_offset != ctl_end or code_offset != code_end or ctl_offset + ctl_size > controls_len or not 0 < code_size <= code_len - code_offset:
            red(f'{where}: invalid VFP record spans')
        ctl_end, code_end = ctl_offset + ctl_size, code_offset + code_size
        ctl, instructions = d[controls + ctl_offset:controls + ctl_end], d[code + code_offset:code + code_end]
        stage = glslc_stage(ctl, instructions) if ctl_size >= 0x708 else None
        why = check(where, stage, ctl, instructions) if stage else 'invalid VFP shader header'
        if why: red(f'{where}: {why}')
        out.append((where, stage, ctl, instructions))
    if ctl_end != controls_len or code_end != code_len: red(f'{label}: unclaimed bytes in VFP arrays')
    return out

RENDERDRAGON_MATERIAL = struct.pack('<Q', 0x0A11DA1A)

RENDERDRAGON_GRAPHICS = re.compile(rb'[VF]SH\x05')

def renderdragon_nvn_material(d, label):
    """RenderDragon's size-prefixed bgfx v5 graphics entries with NVN payloads.

    The variable-length reflection data ends in two u32 sizes, then the NVN control and code
    sections. The stored control size includes padding that its internal size can omit.
    """
    rows = []
    end = len(RENDERDRAGON_MATERIAL)
    for match in RENDERDRAGON_GRAPHICS.finditer(d):
        start = match.start()
        if start - 4 < end:
            continue
        stop = start + struct.unpack_from('<I', d, start - 4)[0]
        section = d.find(CTL_MAGIC, start + 18, stop)
        if section < 0:
            continue
        where = f'{label} bgfx entry at {start:#x}'
        if section + 0x708 > stop or stop > len(d):
            red(f'{where}: NVN sections exceed the bgfx entry')
        nctl, ncode = struct.unpack_from('<II', d, section - 8)
        gpu = section + nctl
        if nctl < 0x708 or ncode < 0x80 or gpu + ncode != stop:
            red(f'{where}: bgfx entry size does not match the NVN sections')
        stage = 'vs' if d[start] == ord('V') else 'ps'
        ctl, code = d[section:gpu], d[gpu:stop]
        why = check(where, stage, ctl, code)
        if why or sph_stage(code) != stage:
            red(f'{where}: {why or "SPH stage does not match the bgfx tag"}')
        rows.append((where, stage, ctl, code, d[start + 4:start + 8]))
        end = stop

    # Each material variation stores its vertex and fragment entries together and shares an I/O hash.
    if len(rows) % 2:
        red(f'{label}: incomplete RenderDragon shader pair')
    found = []
    for index in range(0, len(rows), 2):
        vs, ps = rows[index:index + 2]
        if vs[1] != 'vs' or ps[1] != 'ps' or vs[4] != ps[4]:
            red(f'{vs[0]}: inconsistent RenderDragon shader pair')
        where = f'{label}#var{index // 2}'
        found.extend((where, *row[1:4]) for row in (vs, ps))
    return found

def glslc_stage(ctl, code):
    """A GLSLC output's stage, from its code area's header (graphics: the SPH's stage bits), or compute when the code has no header and the control's thread group (+0x748) is filled"""
    if nvn2_ctl(ctl): return nvn2_stage(ctl, code)
    headerless_cs = code[:4] not in (CS_MAGIC, GFX_MAGIC) and len(ctl) >= 0x754 and all(struct.unpack_from('<3I', ctl, 0x748))
    return 'cs' if code[:4] == CS_MAGIC or headerless_cs else sph_stage(code) if code[:4] == GFX_MAGIC and len(code) >= 0x34 else None

def ycd_shaders(data, label):
    """YCD v8 packs have two 16-byte descriptors per entry. Each offset is relative to its descriptor's second half."""
    index, payload, end = field(data, '<3Q', 0x28, label)
    table_size, words, stride, start = field(data, '<4I', index, label)
    table = index + 8 + start
    names = table + 2 * table_size
    if (index < 0xc0 or stride != 16 or start != 8 or table_size != words * 4 or table_size % 16
            or not names <= payload <= end == len(data)):
        red(f'{label}: invalid YCD directory')
    found = []
    for pos in range(table, names, 32):
        name_size, name_rel, size, offset = struct.unpack_from('<4xI4xII8xI', data, pos)
        name_at, at = pos + 8 + name_rel, pos + 24 + offset
        if not names <= name_at < name_at + name_size < payload or data[name_at + name_size] != 0:
            red(f'{label}: invalid YCD name at entry {pos:#x}')
        name = data[name_at:name_at + name_size]
        if not name.endswith((b'.vert.bin', b'.frag.bin')): continue
        where = f'{label}#{name.decode("utf-8")}#NVN@{at:#x}'
        if at < payload or size < 8 or at + size > end:
            red(f'{where}: invalid YCD shader range')
        cn, kn = struct.unpack_from('<2I', data, at)
        if 8 + cn + kn != size:
            red(f'{where}: inconsistent YCD shader lengths')
        ctl, code = data[at + 8:at + 8 + cn], data[at + 8 + cn:at + size]
        stage = 'vs' if name.endswith(b'.vert.bin') else 'ps'
        if glslc_stage(ctl, code) != stage:
            red(f'{where}: YCD shader stage disagrees with its name')
        if why := check(where, stage, ctl, code):
            red(f'{where}: {why}')
        found.append((where, stage, ctl, code))
    return found

def glslcobj_shaders(data, label):
    """Read the paired graphics stages from a loose .glslcobj (Monster Boy).

    The header holds a stage count, a name length including the terminator,
    and one absolute u64 offset per stage. A stage record holds four u32s
    (stage ID, code size, control size, absolute control offset), then code.
    """
    if len(data) < 24:
        red(f'{label}: truncated GLSLCOBJ header')
    count, name_size, first, second = struct.unpack_from('<IIQQ', data)
    if count != 2 or not name_size or 24 + name_size > first or not first < second < len(data):
        red(f'{label}: invalid GLSLCOBJ stage table')
    if data[24 + name_size - 1] != 0:
        red(f'{label}: unterminated GLSLCOBJ program name')

    found = []
    for start, end in ((first, second), (second, len(data))):
        code_start = start + 16
        if code_start > end:
            red(f'{label}: truncated GLSLCOBJ stage header at {start:#x}')
        stage_id, code_size, ctl_size, ctl_start = struct.unpack_from('<4I', data, start)
        code_end = code_start + code_size
        ctl_end = ctl_start + ctl_size
        if code_end > ctl_start or ctl_end > end:
            red(f'{label}: invalid GLSLCOBJ stage bounds at {start:#x}')
        code, ctl = data[code_start:code_end], data[ctl_start:ctl_end]
        stage = glslc_stage(ctl, code)
        if stage is None or {'vs': 0, 'ps': 1}.get(stage) != stage_id or any(row[1] == stage for row in found):
            red(f'{label}: invalid GLSLCOBJ stage at {start:#x}')
        if why := check(label, stage, ctl, code):
            red(f'{label}: GLSLCOBJ {stage}: {why}')
        found.append((f'{label}#var', stage, ctl, code))
    return found

HBH1 = b'HBH1'

NNDXDHSC = b'NNDXDHSC'

NNDXDHSC_STAGE = {1: 'vs', 2: 'ps', 3: 'gs', 6: 'cs'}

def nndxdhsc_shader(d, label):
    """A Level-5 stage in an NNDXDHSC file (e.g. .vsb/.fsb/.gsb/.esb/.csb): 0x80-byte header with version 1 at +0x08, stage ID at +0x0c, code {offset, size} at +0x48 and control {offset, size} at +0x50. Holds either Switch 1 NVN or Switch 2 NVN2 sections; single-stage programs paired at draw time (separable_pairs)."""
    where = f'{label} NNDXDHSC'
    if len(d) < 0x80:
        red(f'{where}: truncated header')
    version, stage_id = field(d, '<2I', 8, where)
    if version != 1:
        red(f'{where}: expected version 1, got {version}')
    code_at, code_size, ctl_at, ctl_size = field(d, '<4I', 0x48, where)
    if not (code_size and ctl_size and code_at >= 0x80 and ctl_at >= 0x80
            and code_at + code_size <= len(d) and ctl_at + ctl_size <= len(d)
            and (code_at + code_size <= ctl_at or ctl_at + ctl_size <= code_at)):
        red(f'{where}: invalid code or control range')
    code = d[code_at:code_at + code_size]
    ctl = d[ctl_at:ctl_at + ctl_size]
    stage = glslc_stage(ctl, code)
    if not stage:
        red(f'{where}: unknown shader stage')
    expected = NNDXDHSC_STAGE.get(stage_id)
    if expected is not None and expected != stage:
        red(f'{where}: header stage {stage_id} ({expected}) disagrees with {stage}')
    if stage != 'cs' and code_size < 0x80:
        red(f'{where}: truncated graphics code header')
    why = check(where, stage, ctl, code)
    if why:
        red(f'{where}: {why}')
    return f'{label}#NNDXDHSC', stage, ctl, code

def hbh1_shader(d, label):
    """A Level-5 stage in an HBH1 file. The NXGL block's offsets are relative to its own header."""
    where = f'{label} HBH1'
    start, size = field(d, '<2I', 0x24, where)
    if start < 0x40 or size < 0x20 or start + size > len(d):
        red(f'{where}: invalid NXGL block range')
    magic, version, code_at, code_size, ctl_at, ctl_size = field(d, '<4s5I', start, where)
    if magic != b'NXGL' or version != 1:
        red(f'{where}: expected NXGL version 1')
    if not (code_size and ctl_size >= 0x760 and code_at >= 0x20 and code_at + code_size <= ctl_at <= size - ctl_size):
        red(f'{where}: invalid NXGL code or control range')
    code = d[start + code_at:start + code_at + code_size]
    ctl = d[start + ctl_at:start + ctl_at + ctl_size]
    stage = glslc_stage(ctl, code)
    if not stage: red(f'{where}: unknown shader stage')
    if stage != 'cs' and code_size < 0x80: red(f'{where}: truncated graphics code header')
    why = check(where, stage, ctl, code)
    if why: red(f'{where}: {why}')
    return f'{label}#HBH1@{start:#x}', stage, ctl, code

def glslc_layout(d, h):
    """The header of the GLSLC output at h → (the whole output's length, section count, first section header, distance between section headers), all relative to the output.
    An NVN2 output (Pokemon Pokopia's G2S containers and main: GPU code version 0xc9 at +0x30, +0x44 zero) has the same section header fields as an NVN output, further along"""
    w = lambda o: struct.unpack_from('<I', d, h + o)[0]
    if h + 0x68 <= len(d) and w(0x30) == 0xc9 and not w(0x44): return w(0x5c), w(0x64), 0xa8, 0x98
    return (w(0x44), w(0x4c), 0x90, 0x90) if h + 0x50 <= len(d) else (0, 0, 0x90, 0x90)

def glslc_section(d, h, size):
    """The GPU code sections of the GLSLC output at h, from its section headers (glslc_layout): output +0x4c = section count, section i's header at +0x90 + 0x90 i = {u32 size, u32 data offset (from the
    output), u32 type (0 = GPU code)}; a GPU code header adds +0x30 control offset, +0x34 code offset (both from the section's data), +0x38 code length, +0x3c control length.
    → [(control, code)] of each GPU code section, or None"""
    _, n, first, stride = glslc_layout(d, h); secs = []
    if not 0 < n <= 1024 or h + first + stride * n > len(d): return None
    for i in range(n):
        s = h + first + stride * i
        ssz, soff, typ = struct.unpack_from('<3I', d, s)
        if typ: continue
        co, ko, kn, cn = struct.unpack_from('<4I', d, s + 0x30)
        if soff + ssz > size or co + cn > ssz or ko + kn > ssz: return None
        secs.append((d[h + soff + co:h + soff + co + cn], d[h + soff + ko:h + soff + ko + kn]))
    return secs

def glslc_program(d, h, size, label):
    """A GLSLC output of several stages, compiled together as one program (Baba Is You: each of the 120 outputs in Assets.dat holds a pixel and a vertex shader, then a reflection section): every
    GPU code section by the section headers. Its stages pair with each other (var_pairs), not as single-stage programs (separable_pairs). An NVN2 raytracing pipeline output (Indiana Jones and the
    Great Circle's renderprogdxrpipeline) packs many independent rt shader modules into one GLSLC output, each returned separately without a #var suffix. [] when a section fails the triple check or
    non-rt stages share a stage"""
    secs = glslc_section(d, h, size) or []
    sts = [glslc_stage(ctl, code) for ctl, code in secs]
    if len(secs) < 2 or any(not st or check(label, st, ctl, code) for st, (ctl, code) in zip(sts, secs)): return []
    if all(st == 'rt' for st in sts):
        return [(f'{label}#GLSLC@{h:#x}#rt{i}', 'rt', ctl, code) for i, (ctl, code) in enumerate(secs)]
    if len(set(sts)) < len(sts): return []
    return [(f'{label}#GLSLC@{h:#x}#var', st, ctl, code) for st, (ctl, code) in zip(sts, secs)]

GLSLC_MAGIC = b'\x91\x68\x86\x19'

def glslc_shaders(d, label, need=True, skip=(), ranges=None, offsets=None):
    """GLSLC compiler outputs (838 in 13 Sentinels' main read-only segment, one stage each): from the magic 0x19866891, +0x44 = the whole output's length; an output of one stage holds exactly one control section,
    read by its section header (glslc_section), else with the code area right after it (control +0x20 = control length); one of several stages is read by its section headers (glslc_program).
    The magic is only 4 bytes, so only outputs that pass the triple check are kept. Every game's main is searched: Unity's player has 11 of its own (Fire Emblem Engage, Ace Attorney Investigations
    Collection) beside the game's shaders in its bundles, KTGL and Vanillaware's engine compile theirs into main (13 Sentinels: 838), the others have none.
    need: stop when there is none (a capture file); a Koei Tecmo G2S container (idrk_shaders) or a main may hold none. ranges, when supplied, receives the byte ranges of accepted outputs.
    SDK 6's GLSLC (output version 0x1d.2, Fire Emblem: Three Houses) writes 0x848- and 0x850-byte control sections (ctl_len's lower range) and compute code with no 0x12345679 header: the instructions
    start at code +0 (the first word is a scheduling word), and the stage then comes from the control's thread group (+0x748), which only compute sections fill. Its few version-0x1d.0 outputs keep
    something else at control +0x20 (odd values such as 0x136b), so a length that is not a multiple of 4 is not a control length"""
    out = []
    def accept(h, size, programs):
        out.extend(programs)
        if programs and ranges is not None: ranges.append((h, h + size))

    if offsets is None: offsets = (m.start() for m in re.finditer(re.escape(GLSLC_MAGIC), d))
    for h in offsets:
        if any(a <= h < b for a, b in skip): continue
        if h + 0x48 > len(d): continue
        size, _, first, _ = glslc_layout(d, h)
        if first == 0xa8:   # NVN2: its section headers say everything; its control sections are too short for the rule below
            if not 0 < size <= len(d) - h: continue
            secs = glslc_section(d, h, size) or []
            if len(secs) > 1: accept(h, size, glslc_program(d, h, size, label))
            elif secs and (st := glslc_stage(*secs[0])) and not check(label, st, *secs[0]): accept(h, size, [(f'{label}#GLSLC@{h:#x}', st, *secs[0])])
            continue
        c = d.find(CTL_MAGIC, h, h + size) if 0x760 < size <= len(d) - h else -1
        if c < 0: continue
        # The output's own section header says where its control section and code area are (glslc_section), and is read first. A control section can be followed by more than
        # its +0x20 length says: SDK 21's GLSLC (Trails in the Sky 2nd Chapter's main, 1.0.4: the compute shader at main+0x7774a8) puts its NVcp5.0 assembly listing there, 0x1be48
        # bytes from control +0x878, and the code area 0x180 bytes past its +0x20 length (section header +0x34), so the rule below took 0x180 bytes before the code area. SDK 4's
        # GLSLC (output version 0x20.4, Dark Souls Remastered: 44 of main's 72 outputs and the pixel shaders in its archives) writes control sections whose +0x20 is 12 bytes short of
        # their length, the same mismatch the other way. Extra CTL magic in Team Ninja's GLSLC metadata does not add a GPU section.
        sec = glslc_section(d, h, size)
        if sec and len(sec) == 1 and (st := glslc_stage(*sec[0])) and not check(label, st, *sec[0]): accept(h, size, [(f'{label}#GLSLC@{h:#x}', st, *sec[0])]); continue
        if (sec and len(sec) > 1) or d.find(CTL_MAGIC, c + 4, h + size) >= 0:
            accept(h, size, glslc_program(d, h, size, label)); continue
        # Without a usable section header: the code area right after the control section's +0x20 length
        nctl, ncode = (struct.unpack_from('<I', d, c + 0x20)[0], struct.unpack_from('<I', d, c + 0x704)[0]) if c + 0x708 <= h + size else (0, 0)   # 0: a control section the output does not hold
        ctl, code = d[c:c + nctl], d[c + nctl:c + nctl + ncode]
        st = glslc_stage(ctl, code) if nctl >= 0x760 and not nctl & 3 and c + nctl + ncode <= h + size else None
        if not st or check(label, st, ctl, code): continue
        accept(h, size, [(f'{label}#GLSLC@{h:#x}', st, ctl, code)])
    if not out and need: red(f'{label}: no GLSLC output')
    return out

def parc_shaders(data, label):
    """GSFX4 and GSFX5 share the same four offset/size pairs for one program."""
    import parc
    if not data.startswith(parc.EFFECT_MAGICS):
        return glslc_shaders(data, label)
    magic = data[:5].decode('ascii')
    if len(data) < 0x50 or struct.unpack_from('<I', data, 0x0c)[0] != len(data):
        red(f'{label}: invalid {magic} size')
    stages = {}
    end = 0x50
    for start, size in struct.iter_unpack('<II', data[0x30:0x50]):
        if not size:
            continue
        if start < end or size > len(data) - start:
            red(f'{label}: invalid {magic} stage bounds')
        end = start + size
        entries = glslc_shaders(data[start:end], f'{label}@{start:#x}')
        if len(entries) != 1 or entries[0][1] in stages:
            red(f'{label}: invalid {magic} program stages')
        _, stage, ctl, code = entries[0]
        stages[stage] = (f'{label}#GLSLC@0x0#var', stage, ctl, code)
    if not stages:
        red(f'{label}: empty {magic} program')
    return list(stages.values())

NEEDLE = b'HNSHV002'

NEEDLE_RECORD = {False: (0x90, 0x760, 0x20), True: (0x98, NVN2_KEY_CTL, 0x30)}   # by nvn2_ctl: the descriptor's length (its control offset), the least control length, where the control holds its own

def needle_shaders(d, label, offsets=None):
    """Needle shader containers, embedded in main and in GFD's GSC files inside CRI CPKs (Persona 5 Royal). HNSHV002 +8 is the container's whole length, big-endian. Variant and reflection
    metadata varies; each NVN payload has a 0x90-byte little-endian section descriptor immediately before its control section: +0x30 control offset (0x90), +0x34 code offset, +0x38 code
    length, +0x3c stored control span. Both regions must fit this container, not merely the enclosing file. NVN1's control header gives its own length: SONIC FORCES has a record with
    0x80 bytes of trailing data in the stored span. Each payload is a separate program, including the 121 post-effect variants in one main container; vertex/pixel pairs exist only at draw time.
    An NVN2 payload (Switch 2: Sonic Frontiers Definitive Edition's main and raw/NeedleShader.pac) has the same descriptor fields, but the descriptor is 0x98 bytes (its control offset)
    and the control section 0xd8, its own length at its +0x30 (nvn2_ctl), with the code right after it; the payload's kind follows from its control section (NEEDLE_RECORD)."""
    out = []
    for h in ((m.start() for m in re.finditer(NEEDLE, d)) if offsets is None else offsets):
        if h + 12 > len(d): continue
        size = struct.unpack_from('>I', d, h + 8)[0]
        if size < min(a + b for a, b, _ in NEEDLE_RECORD.values()) or size > len(d) - h: continue   # a literal magic string in executable code is not a container
        end = h + size; c = d.find(CTL_MAGIC, h + 12, end)
        while c >= 0:
            nvn2 = nvn2_ctl(d[c:min(c + NVN2_KEY_CTL, end)])
            desc, cmin, own = NEEDLE_RECORD[nvn2]
            if size < desc + cmin: break   # too small for this kind of payload: not a container (as before NVN2 payloads were read)
            s = c - desc
            if s < h + 12 or c + cmin > end: red(f'{label} NEEDLE @{h:#x}: incomplete NVN section at {c:#x}')
            co, ko, kn, cn = struct.unpack_from('<4I', d, s + 0x30)
            control_size = struct.unpack_from('<I', d, c + own)[0]
            if co != desc or not cmin <= control_size <= cn or (nvn2 and control_size != cn):
                red(f'{label} NEEDLE @{h:#x}: invalid control offset or control length at {s:#x}')
            if ko < co + cn or not kn or max(co + cn, ko + kn) > end - s:
                red(f'{label} NEEDLE @{h:#x}: NVN section at {s:#x} is outside its HNSHV002 container')
            ctl, code = d[c:c + control_size], d[s + ko:s + ko + kn]
            st = glslc_stage(ctl, code)
            why = check(label, st, ctl, code) if st else 'unknown shader stage'
            if why: red(f'{label} NEEDLE @{h:#x}: NVN section at {s:#x}: {why}')
            out.append((f'{label}#NEEDLE@{s:#x}', st, ctl, code))
            c = d.find(CTL_MAGIC, s + ko + kn, end)
    return out

def rgxd_shaders(d, label):
    """A RAGE effect ('rgxd', Red Dead Redemption's .nvn files in shaders.rpf: 131 effects, 3,413 shaders, 2,089 vertex and 1,324 pixel): after the effect's parameter names, each shader is a
    record {u32 length, u32 0x19866891 (GLSLC's magic), u32 code length, u32 control length}, then the code area, then the control section. The records are packed (not 4-aligned).
    919 of the 3,413 control sections are 12·n bytes longer than their own length (control +0x20, n = 1…11); the extra bytes stay with the section (ctl_len keys on its own length).
    The first word is not the record's own length (0x2df8 for a 0x500 + 0x880 shader); it is not needed to find the shaders"""
    out, n = [], sum(1 for _ in re.finditer(re.escape(CTL_MAGIC), d))
    for m in re.finditer(b'\x91\x68\x86\x19', d):
        h = m.start() - 4
        if h < 0 or h + 16 > len(d): continue
        _, _, nk, nc = struct.unpack_from('<4I', d, h)
        if h + 16 + nk + nc > len(d): continue
        code, ctl = d[h + 16:h + 16 + nk], d[h + 16 + nk:h + 16 + nk + nc]
        st = glslc_stage(ctl, code) if nvn2_ctl(ctl) or (ctl[:4] == CTL_MAGIC and len(ctl) >= 0x760) else None
        if st and not check(label, st, ctl, code): out.append((f'{label}#RGXD@{h:#x}', st, ctl, code))
    if len(out) != n: print(f'[RED] {label}: {n} control sections, {len(out)} shader records read; the rest are left out', flush=True)
    return out

SHAD_CHUNK = struct.Struct('<4s4sIIIII')   # tag, second tag, count, -1 or 0, header length, data start, length (the whole chunk's, header included)

def shad_shaders(d, label):
    """Diablo II: Resurrected's shader containers (data/hd/shaders/*.bin in its CASC, one stage each: 'vs_', 'ps_', 'cs_', 'hs_', 'ds_'). A tree of chunks (SHAD_CHUNK): SHAD holds TXT[ (the
    permutation option names), SYM[ (their symbols) and SHMD (tag SHMD, second word 0x2f); SHMD holds PRM[, a table of count u32 offsets from its data start, each to one BTCD chunk; a BTCD's
    data (from its header length, 0x24) is the record raw_shaders also finds in main: {u32 5, control length, code length + 0xc, code length, u32 4}, the code area, the control section.
    1.0.34: 162 files, 10,847 BTCD, 6,923 distinct shaders; every record's lengths add up to its chunk and control +0x704 is its code length. A chunk that does not fit its parent stops the file"""
    out = []
    def walk(at, end, depth):
        while at < end:
            if at + SHAD_CHUNK.size > end: red(f'{label}: chunk header at {at:#x} runs past {end:#x}')
            tag, _, cnt, _, hl, ds, size = SHAD_CHUNK.unpack_from(d, at)
            if not SHAD_CHUNK.size <= hl <= ds <= size or at + size > end: red(f'{label}: chunk {tag!r} at {at:#x} (header {hl:#x}, data {ds:#x}, length {size:#x}) does not fit {end:#x}')
            if tag == b'BTCD':
                sh = shad_record(d, at + hl, at + size)
                if sh is None: red(f'{label}: BTCD at {at:#x} does not hold a record of its length')
                (ctl, code), where = sh, f'{label}#SHAD@{at:#x}'
                st = glslc_stage(ctl, code)
                why = check(where, st, ctl, code) if st else 'no stage in the code area header'
                if why: red(f'{where}: {why}')
                out.append((where, st, ctl, code))
            elif tag == b'PRM[':
                if hl + 4 * cnt > ds: red(f'{label}: PRM[ at {at:#x}: {cnt} offsets do not fit before its data at {ds:#x}')
                for o in struct.unpack_from(f'<{cnt}I', d, at + hl): walk(at + ds + o, at + size, depth + 1)
            elif tag in (b'SHAD', b'SHMD'): walk(at + ds, at + size, depth + 1)
            at += size
            if tag == b'BTCD' and depth: return   # a PRM[ offset names one chunk
    walk(0, len(d), 0)
    return out

def shad_record(d, at, end):
    """Diablo II: Resurrected's shader record at d[at:end]: {u32 5, control length, code length + 0xc, code length, u32 4}, the code area, the control section → (control, code), or None
    when its words or lengths are not that (a BTCD's data, and the 10 records in main)"""
    if at + 0x14 > end: return None
    w = struct.unpack_from('<5I', d, at)
    if w[0] != 5 or w[4] != 4 or w[2] != w[3] + 0xc or at + 0x14 + w[3] + w[1] != end: return None
    return d[at + 0x14 + w[3]:end], d[at + 0x14:at + 0x14 + w[3]]

def cgsb_shader(d, label):
    """FromSoftware's Switch 2 shader container (ELDEN RING Tarnished Edition): 'CGSB', u32 0x00112233, u16 version, u16 stage, u32 0, u64 offset to 'NVN ' block (+0x18);
    the 'NVN ' block holds {u32 'NVN ', u32 version, u64 0, u64 code_off, u64 code_sz, u64 ctl_off, u64 ctl_sz, ...} pointing to an NVN2 code section and control section."""
    if len(d) < 0x68 or d[:4] != CGSB: return []
    _, bom, _, _, _, nvn_off = struct.unpack_from('<4sIHHIQ', d, 0)
    if bom != 0x00112233 or nvn_off + 0x50 > len(d) or d[nvn_off:nvn_off + 4] != b'NVN ':
        red(f'{label}: unsupported CGSB header')
    code_off, code_sz, ctl_off, ctl_sz = struct.unpack_from('<4Q', d, nvn_off + 0x10)
    ctl = span(d, ctl_off, ctl_sz, label)
    code = span(d, code_off, code_sz, label)
    if not nvn2_ctl(ctl): red(f'{label}: CGSB control section is not NVN2')
    st = nvn2_stage(ctl, code)
    if not st: red(f'{label}: CGSB shader stage unknown')
    if why := check(label, st, ctl, code): red(f'{label}: {why}')
    return [(label, st, ctl, code)]

def cgsb_scan(d, label):
    """Embedded CGSB NVN2 shaders in a code module (ELDEN RING Tarnished Edition: two fallback shaders near the end of main)."""
    out, pos = [], 0
    sig = b'CGSB\x33\x22\x11\x00'
    while (p := d.find(sig, pos)) >= 0:
        pos = p + 4
        if p + 0x68 > len(d): break
        nvn_off = struct.unpack_from('<Q', d, p + 0x10)[0]
        if nvn_off != 0x18 or d[p + nvn_off:p + nvn_off + 4] != b'NVN ': continue
        code_off, code_sz, ctl_off, ctl_sz = struct.unpack_from('<4Q', d, p + nvn_off + 0x10)
        end = max(code_off + code_sz, ctl_off + ctl_sz)
        if end <= len(d) - p:
            out += cgsb_shader(d[p:p + end], f'{label}#CGSB@{p:#x}')
    return out

def rel_targets(img):
    """A module image's relative relocations: {slot: target}, both module offsets. RELA's R_AARCH64_RELATIVE entries (type 0x403) carry the target as their addend; DT_RELR (SDK 20, tag 36,
    size tag 35) packs slots whose own 8 bytes are the target: an even entry is a slot (the next slot follows it), an odd one a bitmap of the 63 slots after the last (as loader.c relr_apply)"""
    m = struct.unpack_from('<I', img, 4)[0]; o = m + struct.unpack_from('<i', img, m + 4)[0]; t = {}
    while o + 16 <= len(img):
        tag, v = struct.unpack_from('<qQ', img, o); o += 16
        if tag == 0: break
        t.setdefault(tag, v)
    out = {}
    for i in range(0, t.get(8, 0) if 7 in t else 0, 24):
        off, info, add = struct.unpack_from('<QQq', img, t[7] + i)
        if info & 0xffffffff == 0x403: out[off] = add
    nxt = 0
    for i in range(0, t.get(35, 0) if 36 in t else 0, 8):
        e = struct.unpack_from('<Q', img, t[36] + i)[0]
        if not e & 1: out[e] = struct.unpack_from('<Q', img, e)[0]; nxt = e + 8; continue
        for b in range(63):
            if e >> (b + 1) & 1: s = nxt + 8 * b; out[s] = struct.unpack_from('<Q', img, s)[0]
        nxt += 8 * 63
    return out

def adrp_targets(d, lo, hi):
    """Addresses in [lo, hi) that the code builds with adrp + add on the same register (the add within the next 8 instructions) → the offsets of those adds, all module offsets. Every word of
    the image is tried (a data word that decodes so only adds a candidate)"""
    w, out = memoryview(d)[:len(d) & ~3].cast('I'), collections.defaultdict(list)
    for i, x in enumerate(w):
        if x & 0x9f000000 != 0x90000000: continue
        rd = x & 31; page = (i * 4 & ~0xfff) + ((((x >> 5 & 0x7ffff) << 2 | x >> 29 & 3) << 44 >> 44) << 12)
        if not lo - 0x1000 <= page < hi: continue
        for j, y in enumerate(w[i + 1:i + 9]):
            if y & 0xffc00000 == 0x91000000 and y >> 5 & 31 == rd:
                t = page + (y >> 10 & 0xfff)
                if lo <= t < hi: out[t].append((i + 1 + j) * 4)
                break
    return out

def nvn_loose_spans(d):
    """Header spans of a loose .nvn program file: 16-byte {control length, control offset, code length, code offset} naming non-overlapping NVN control and code areas."""
    if len(d) < 0x14: return None
    cn, co, kn, ko = struct.unpack_from('<4I', d)
    if (cn < 0x760 or kn < 4 or co < 0x10 or ko < 0x10 or co + cn > len(d) or ko + kn > len(d)
            or not (co + cn <= ko or ko + kn <= co)):
        return None
    if d[co:co + 4] != CTL_MAGIC or d[ko:ko + 4] not in (GFX_MAGIC, CS_MAGIC): return None
    return cn, co, kn, ko

def nvn_loose(d, label):
    """A loose .nvn program file (Vengeance Hunters' RomFS files: textured_colored_vs.nvn and the *_fs.nvn beside it): a 16-byte header {control length, control offset, code length, code offset} names the control section and the code area that follow it."""
    spans = nvn_loose_spans(d)
    if spans is None: return []
    cn, co, kn, ko = spans
    ctl, code = d[co:co + cn], d[ko:ko + kn]
    st = 'cs' if code[:4] == CS_MAGIC else sph_stage(code)
    if st is None or check(label, st, ctl, code): return []
    return [(f'{label}#NVN@{0:#x}', st, ctl, code)]

ADJACENT_NVN_HEADERS = (b'VPAK\x03\x00\x01\x00', b'RFX \x09\x00\x00\x00')

ADJACENT_NVN_MAGICS = {h[:4] for h in ADJACENT_NVN_HEADERS}

def length_prefixed_code(d):
    """NVN code whose two lengths, the code's and its control section's, come right before it, within a file's first 0x20 bytes, with the control section right after the code
    fitting within d and naming the same code length (+0x704): FFX/X-2's loose programs (the code at +8) and Thumper's cache/shaders.nx, a 16-byte prefix and then stage records,
    each code, its control section and the stage's variable bindings (the code at +16; GitHub issue #4209). phyre_shaders reads both. MGS4's VPAK and Remedy's RFX lay their
    records out the same way behind a versioned header: they are read only in the versions ADJACENT_NVN_HEADERS names, so another version of them is not taken here either"""
    k = d.find(GFX_MAGIC, 8, 0x24)
    if k < 8 or d[:4] in ADJACENT_NVN_MAGICS: return False
    kn, cn = struct.unpack_from('<II', d, k - 8)
    c = k + kn
    return kn >= 0x80 and cn >= 0x760 and c + cn <= len(d) and d[c:c + 4] == CTL_MAGIC and struct.unpack_from('<I', d, c + 0x704)[0] == kn

def adjacent_shader(d, c, start=0, end=None, require_compute_exit=False):
    """An unreferenced control section's unique adjacent code area (TT Games, The Ezio Collection).
    Headerless compute neighbours can both pass the size checks. Only an EXIT
    in an instruction slot, not a scheduling word, distinguishes them. Leave
    ambiguous pairs out instead of hashing unrelated bytes as a shader.
    """
    end = len(d) if end is None else end
    if c < start or c + 0x760 > end: return None
    cn, kn = struct.unpack_from('<I', d, c + 0x20)[0], struct.unpack_from('<I', d, c + 0x704)[0]
    if cn < 0x760 or c + cn > end or kn < 8: return None
    ctl, candidates = d[c:c + cn], []
    def has_exit(st, code):
        s = 0x100 if code[:4] == CS_MAGIC else 0   # as dmsh_build.py's compute header
        c1 = struct.unpack_from('<I', ctl, 0x700)[0]
        e = c1 if s < c1 <= len(code) else len(code)
        # Maxwell's control word has three 21-bit schedules and a zero
        # high bit (maxas, Control Codes). Misaligned metadata can contain
        # EXIT bytes too, but is not a stream of valid scheduling groups.
        return st == 'cs' and all(struct.unpack_from('<Q', code, i)[0] >> 63 == 0 for i in range(s, e - 7, 32)) and any(
            struct.unpack_from('<Q', code, i)[0] >> 52 == 0xe30 for i in range(s, e - 7, 8) if (i - s) % 32)
    aligned = (c + cn + 15) & ~15
    offs = [c + cn]
    if aligned != c + cn and not c & 3 and (not any(d[c + cn:aligned]) or d[aligned:aligned + 4] in (GFX_MAGIC, CS_MAGIC)):
        offs.append(aligned)
    offs.append(c - kn)
    for k in dict.fromkeys(offs):
        if k < start or k + kn > end: continue
        code = d[k:k + kn]
        if CTL_MAGIC in code: continue
        st = glslc_stage(ctl, code)
        if st == 'cs' and code[:4] != CS_MAGIC and (not any(code) or ((c & 3 or require_compute_exit) and not has_exit(st, code))): continue
        if st and not check('adjacent shader', st, ctl, code): candidates.append((k, st, ctl, code))
    if len(candidates) > 1:
        headed = [v for v in candidates if v[3][:4] in (GFX_MAGIC, CS_MAGIC)]
        if len(headed) == 1: return headed[0]
        candidates = [v for v in candidates if has_exit(v[1], v[3])]
    return candidates[0] if len(candidates) == 1 else None

def referenced_shader_copy(d, ctl, uses):
    """Source-bearing NVN control sections can be stored separately from the code copied into the program pool.
    Look near a reference to the control for ADRP/ADD of a headed shader of the assembly's stage.
    The build must pass that address as x1 and the exact code length as w2 to a direct call in the same straight-line sequence.
    Leave multiple possible sources unresolved.
    """
    if len(ctl) < 0x760: return None
    source = struct.unpack_from('<I', ctl, 0x14)[0]
    stage = {b'!!NVvp5.0': 'vs', b'!!NVfp5.0': 'ps'}.get(ctl[source:source + 9])
    if not stage: return None
    size = struct.unpack_from('<I', ctl, 0x704)[0]
    if not 0 < size <= 0xffff: return None

    def branches(ins):
        return (ins & 0x7c000000 == 0x14000000                       # B / BL
                or ins & 0xfe000000 == 0xd6000000                   # BR / BLR / RET and authenticated forms
                or ins & 0xff000010 == 0x54000000                   # B.cond
                or ins & 0x7e000000 in (0x34000000, 0x36000000))    # CBZ / CBNZ / TBZ / TBNZ

    candidates = set()
    for use in uses:
        for pc in range(max(0, use - 0x34), min(len(d) - 8, use + 0x34), 4):
            page, add = struct.unpack_from('<II', d, pc)
            # ADRP x1 followed by ADD x1, x1, #offset (the copy source).
            if page & 0x9f00001f != 0x90000001 or add & 0xffc003ff != 0x91000021: continue
            delta = (page >> 5 & 0x7ffff) << 2 | page >> 29 & 3
            if delta & 0x100000: delta -= 0x200000
            addr = (pc & ~0xfff) + (delta << 12) + (add >> 10 & 0xfff)
            if addr < 0 or d[addr:addr + 4] != GFX_MAGIC: continue
            code = d[addr:addr + size]
            if sph_stage(code) != stage or check('referenced shader', stage, ctl, code): continue
            length = False
            for at in range(pc + 8, min(len(d) - 3, pc + 0x20), 4):
                ins = struct.unpack_from('<I', d, at)[0]
                if ins >> 26 == 0x25:  # BL with source and length still in the argument registers
                    lo, hi = sorted((use, at))
                    if length and not any(branches(word) for word, in struct.iter_unpack('<I', d[lo + 4:hi])): candidates.add(addr)
                    break
                if ins == (0x52800002 | size << 5): length = True   # MOV w2, #size
                elif ins & 0xffe0ffe0 == 0xaa0003e0 and (ins & 31) not in (1, 2): continue   # MOV Xd, Xn leaves the source and length intact
                elif ins & 0xffc003e0 == 0xf90003e0: continue   # STR Xt, [sp, #offset]
                elif ins & 31 > 2 and ins & 0xff000000 in (0x91000000, 0x8b000000): continue   # unrelated ADD
                else: break
    if len(candidates) != 1: return None
    k, = candidates
    return stage, ctl, d[k:k + size]

def raw_shaders(d, label, known=()):
    """Control sections in main that are in no GLSLC output and no BNSH file: a shader compiled offline whose control section and code area the code hands to nvnShaderData itself (Advance Wars 1+2:
    Re-Boot Camp, Unity 2020.2 with Bink 2: the movie player's 32: 2 vertex, 22 pixel and 8 compute shaders; without them its movies drew white). Most are 0x20-byte records in data {code area
    pointer, control section pointer, u32 code length, u32 control length} (two tables, main+0x49eae50 and +0x49fb5c0), found as two relocated slots, the second pointing at the control section and
    the first at a code area of the length its control +0x704 gives. Tomodachi Life's 0x28-byte records put the control pointer first, then the headed code pointer, a zero word, and the two
    lengths as u64s. The rest the code uses by address (main+0x1546b4c, +0x1547efc): adrp + add to the control section and to a code area it copies
    from, which lies right after the control section's own length (control +0x20, at 16-byte alignment) or right before it. Only a code area the code builds the address of is taken: both neighbours
    can look right, so the one whose address the code builds nearest to the control section's (within 1 KB) is taken: main+0x4a2c670 is a compute shader whose code is the 0x100 bytes before it (adds 0x20 apart,
    main+0x1548014 / +0x1548034); after it lies another vertex shader's code area, whose first 0x100 bytes pass the header and length checks, and that area is the vertex shader main+0x4a2d290 takes from
    before itself (main+0x1548358 / +0x1548374, 0x324 bytes from the first). Compute code areas have no header (SDK 10), so the stage is glslc_stage's, and a headerless one is checked by its length only, never
    across a control section. known: the control sections the other readers took from this main (Celeste's MonoGame effect in main holds some outside any GLSLC output or BNSH file), left out.
    TT Games and Assassin's Creed: The Ezio Collection also leave such pairs unreferenced (in The Ezio Collection's main, 232 shaders packed byte by byte, 164 starting off a 4-byte boundary and
    8 headerless compute): after the reference-based rules, adjacent_shader takes a unique neighbour, using an instruction-slot EXIT to distinguish headerless compute candidates (and requiring one for
    unaligned headerless compute).
    Diablo II: Resurrected's main holds 10 (3 vertex, 3 pixel, 4 compute; 9 distinct) in the record its SHAD containers hold (shad_record: a 0x14-byte header, the code area, the control section): the code points at
    the record's start, not at either section (main+0x88d270 builds the first with adrp + add; four are relocated pointers at main+0x20ff410 + 0x28 i), so a record whose header gives
    exactly this control section and the code area before it, referenced either way, gives that code area.
    A control section nothing references takes the code area that ends right at it, when that area has a header and exactly the length the control section gives (+0x704): the form Phyre's
    effects use (phyre_shaders), labelled as theirs. FINAL FANTASY XII THE ZODIAC AGE's main holds 23 PhyreEngine built-in programs so (main+0xfc3e13 to +0xfd5d88, among them the UI's and the
    cutscenes' composite passes), outside any RYHP container, 16 of them at unaligned addresses, and nothing in its code or data points at either part; without them its menus, dialogue icons and
    cutscene backgrounds drew nothing. An unaligned control section is taken only when adjacent or adjacent_shader finds its code area. References still decide first, so a neighbour that only looks right (Advance Wars above) is not taken"""
    def adjacent(c, start=0):   # the start of the headed code area of the control section's length that ends right at it, else None
        nctl, n = struct.unpack_from('<I', d, c + 0x20)[0], struct.unpack_from('<I', d, c + 0x704)[0]
        k = c - n
        return k if n >= 0x80 and nctl >= 0x760 and c + nctl <= len(d) and k >= start and d[k:k + 4] in (GFX_MAGIC, CS_MAGIC) and CTL_MAGIC not in d[k:c] else None
    skip = []
    for m in re.finditer(b'\x91\x68\x86\x19', d):
        size, _, first, _ = glslc_layout(d, m.start())
        if (0 if first == 0xa8 else 0x760) < size <= len(d) - m.start(): skip.append((m.start(), m.start() + size))
    for m in re.finditer(b'BNSH\0\0\0\0', d): skip.append((m.start(), m.start() + struct.unpack_from('<I', d, m.start() + 0x1c)[0]))
    out, ctls = [], []
    for m in re.finditer(re.escape(CTL_MAGIC), d):
        c = m.start()
        if any(a <= c < b for a, b in skip): continue
        if nvn2_ctl(d[c:c + NVN2_KEY_CTL]):
            # Creation Engine also embeds individual NVN2 payloads in main. The
            # four FXP range words immediately precede the control, at any alignment.
            if c < 16: continue
            cn, kn = struct.unpack_from('<I16xI', d, c + 0x30)
            if cn < NVN2_KEY_CTL or not kn or c + cn + kn > len(d): continue
            if struct.unpack_from('<4I', d, c - 16) != (16, cn, 16 + cn, kn): continue
            ctl, code = d[c:c + cn], d[c + cn:c + cn + kn]
            st = glslc_stage(ctl, code)
            if st and ctl not in known and not check(label, st, ctl, code):
                out.append((f'{label}#RAW@{c:#x}', st, ctl, code))
            continue
        if (c + 0x708 <= len(d) and (not c & 3 or adjacent(c) is not None or adjacent_shader(d, c, start=c) is not None)
                and d[c:c + struct.unpack_from('<I', d, c + 0x20)[0]] not in known):
            ctls.append(c)
    if not ctls: return out
    rel, code_of, cset = rel_targets(d), {}, set(ctls)
    for s, c in rel.items():
        if c not in cset or c in code_of: continue
        n = struct.unpack_from('<I', d, c + 0x704)[0]
        if s - 8 in rel and s + 0xc <= len(d) and struct.unpack_from('<I', d, s + 8)[0] == n:
            code_of[c] = rel[s - 8]
        elif s + 0x28 <= len(d) and (k := rel.get(s + 8)) is not None and k >= 0 and d[k:k + 4] in (GFX_MAGIC, CS_MAGIC):
            nctl = struct.unpack_from('<I', d, c + 0x20)[0]
            if struct.unpack_from('<3Q', d, s + 0x10) == (0, nctl, n):
                code_of[c] = k
    built = adrp_targets(d, min(ctls) - 0x100000, max(ctls) + 0x100000) if any(c not in code_of for c in ctls) else {}
    targets = set(rel.values())
    prev_end = 0
    for c in ctls:
        nctl, n = struct.unpack_from('<I', d, c + 0x20)[0], struct.unpack_from('<I', d, c + 0x704)[0]
        r = c - n - 0x14   # a SHAD record's start (shad_record), when this control section ends one
        if c not in code_of and r >= 0 and (r in targets or r in built) and shad_record(d, r, r + 0x14 + n + struct.unpack_from('<I', d, r + 4)[0]): code_of[c] = c - n
        ctl, why = d[c:c + nctl], 'no code area: no data record points at one, the code builds the address of none right after or right before it, and none of its length ends at it'
        near = lambda k, c=c: min(abs(a - b) for a in built[k] for b in built[c])   # how close the code builds this code area's address to the control section's
        for k in ([code_of[c]] if c in code_of else sorted((k for k in ((c + nctl + 15) & ~15, c - n) if k in built and c in built and near(k) < 0x400), key=near)):
            code = d[k:k + n]; st = glslc_stage(ctl, code) if k >= 0 and CTL_MAGIC not in code else None
            if st and not check(label, st, ctl, code):
                out.append((f'{label}#RAW@{c:#x}', st, ctl, code)); why = None
                prev_end = max(prev_end, k + len(code) if c <= k <= c + nctl + 16 else c + nctl)
                break
        if why and c not in code_of and (copied := referenced_shader_copy(d, ctl, built.get(c, ()))):
            out.append((f'{label}#RAW@{c:#x}', *copied)); why = None
            prev_end = max(prev_end, c + nctl)
        if why and c not in code_of and (k := adjacent(c, prev_end)) is not None:   # nothing references it: the code area that ends right at it (Phyre's form)
            code = d[k:c]; st = glslc_stage(ctl, code)
            if st and not check(label, st, ctl, code):
                out.append((f'{label}#PHYRE@{k:#x}', st, ctl, code)); why = None
                prev_end = max(prev_end, c + nctl)
        if why and c not in code_of and (v := adjacent_shader(d, c, prev_end)) is not None:
            k, st, ctl, code = v
            out.append((f'{label}#RAW@{c:#x}', st, ctl, code)); why = None
            prev_end = max(prev_end, k + len(code), c + nctl)
        if why: print(f'[RED] {label} control section @{c:#x}: {why}; left out', flush=True)
    return out

def _read_exact_pipe(stream, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk: return None
        buf.extend(chunk)
    return bytes(buf)

def dxlib_glsl_shaders(img, label):
    """Extract DxLib LZ-compressed GLSL sources from main and compile them offline through the game's own GLSLC module (DM_GLSLC_SERVE)."""
    import dxlib_shaders
    sources = dxlib_shaders.dxlib_glsl_sources(img)
    if not sources:
        return []
    host, mods = os.environ.get('DM_OODLE_HOST'), os.environ.get('DM_OODLE_MODULES')
    if not host or not mods:
        red(f'{label}: main holds {len(sources)} DxLib compressed GLSL shaders: set DM_OODLE_HOST and DM_OODLE_MODULES to compile them with DM_GLSLC_SERVE')
    workers = max(1, min(int(os.environ.get('J', '8')), 8, len(sources)))
    slices = [sources[i::workers] for i in range(workers)]
    env = dict(os.environ, DM_GLSLC_SERVE='1')
    def run_slice(batch):
        import tempfile
        err = tempfile.TemporaryFile()
        p = subprocess.Popen([host, mods], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, env=env)
        assert p.stdin is not None and p.stdout is not None
        out = []
        failed = None
        try:
            for src_label, stage, src in batch:
                p.stdin.write(struct.pack('<II', stage, len(src)))
                p.stdin.write(src)
                p.stdin.flush()
                hdr = _read_exact_pipe(p.stdout, 4)
                if hdr is None:
                    failed = f'DM_GLSLC_SERVE exited while compiling {label}#{src_label}'
                    break
                olen, = struct.unpack('<I', hdr)
                if not olen:
                    failed = f'DM_GLSLC_SERVE failed to compile {label}#{src_label} (stage {stage})'
                    break
                data = _read_exact_pipe(p.stdout, olen)
                if data is None:
                    failed = f'DM_GLSLC_SERVE truncated output for {label}#{src_label}'
                    break
                out.extend(glslc_shaders(data, f'{label}#{src_label}', need=True, offsets=(0,)))
        finally:
            _oodle_close(p)
            err.seek(0)
            err_text = err.read().decode('utf-8', 'replace')
            err.close()
        if failed:
            tail = '\n'.join(err_text.splitlines()[-12:])
            red(f'{failed}\n{tail}' if tail else failed)
        return out
    found = []
    if workers == 1:
        found.extend(run_slice(slices[0]))
    else:
        with cf.ThreadPoolExecutor(max_workers=workers) as ex:
            for chunk in ex.map(run_slice, slices):
                found.extend(chunk)
    return found
