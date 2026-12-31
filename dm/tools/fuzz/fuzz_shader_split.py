#!/usr/bin/env python3
"""Fuzz the in-memory shader container readers of dm/gfx/tools/shader_split.py, dispatched as scan_file does for a loose file: scan_blob (BNSH, BAHS, MSHD, SARC and Yaz0
around them, and the others it recognizes by magic), then glslc_shaders when nothing was found, sdf_shaders for 'SDF\\0' (RE Engine) and arh_entries for 'arh1' (Monolith's
index), nxsd_shaders for 'NXSD', and uniq_keys / var_pairs over what they return.
Seeds: one synthetic shader pair (a 0x880-byte control section and a small code area per stage, vertex and pixel), wrapped as a BNSH, a BAHS with its binary and program arrays,
an MSHD, a SARC of the BNSH compressed with Yaz0, a single-stage and a two-stage GLSLC output, an SDF definition, an ARH1 index with one path, an NXSD with separate control and code regions, and a DrinkBox SHADERS container with the two stages.
Clean rejection: red() (SystemExit with a '[RED] ' message naming the problem), or a result (an empty one included). Any other exception is a finding: scan_file's net still
turns it into an 'unreadable' red line, but one that names no layout problem (test_split_unreadable.py: a reader names its layout, "not an IndexError"); a hang or an oversized
allocation gets past that net. Usage: see fuzzlib.py"""
import io
import struct
import sys
import zlib

import fuzzlib
import kpka

ss = fuzzlib.import_shader_split()

HARNESS = 'shader_split'
fuzzlib.guard(ss, kpka)
CTL, GFX, GLSLC = ss.CTL_MAGIC, ss.GFX_MAGIC, b'\x91\x68\x86\x19'


def stage(sph_type):
    """(control section, code area) of one stage: the control's +0x20 holds its length, +0x704 the code area's; the code area is a 0x30 header, the SPH (word 0: stage in bits 10..13),
    then a few instruction words"""
    code = bytearray(GFX + bytes(0x2c)); code += struct.pack('<I', sph_type) + bytes(0x4c); code += bytes.fromhex('0f00000000000000') * 8
    ctl = bytearray(0x880); ctl[:4] = CTL; struct.pack_into('<I', ctl, 0x20, 0x880); struct.pack_into('<I', ctl, 0x704, len(code))
    return bytes(ctl), bytes(code)


VS, PS = stage(0x0461), stage(0x1462)


def bnsh():
    d = bytearray(0x300); d[:8] = b'BNSH\0\0\0\0'; d[0x60:0x64] = b'grsc'
    struct.pack_into('<IQ', d, 0x7c, 1, 0x100)              # one variation, its table at 0x100
    struct.pack_into('<Q', d, 0x110, 0x140)                 # variation 0: the binary program at 0x140
    for si, desc, (ctl, code) in ((0, 0x200, VS), (4, 0x240, PS)):
        struct.pack_into('<Q', d, 0x148 + 8 * si, desc)     # stage slots from program +8: vertex 0, pixel 4
        at = len(d); d += ctl + code
        struct.pack_into('<QQII', d, desc + 8, at, at + len(ctl), len(code), len(ctl))
    struct.pack_into('<I', d, 0x1c, len(d))
    return bytes(d)


def bahs():
    d = bytearray(0x100); d[:4] = b'BAHS'
    struct.pack_into('<II', d, 0x40, 8 + 2 * 0x20, 2)       # the binary array: two records of 0x20 bytes, each holding the 16-byte entry at +0x10
    region = 0x100 + 2 * 0x880
    for i, (ctl, code) in enumerate((VS, PS)):
        rec = 0x48 + 0x20 * i; ent = rec + 0x10; c = 0x100 + 0x880 * i
        struct.pack_into('<II', d, rec, 0x20, i)            # record size, kind (0 vertex, 1 fragment)
        struct.pack_into('<IIIi', d, ent, 0x100 * i, 0, len(ctl), c - ent)
    struct.pack_into('<II', d, 0x88, 8 + 16, 1); struct.pack_into('<IIII', d, 0x90, 16, 0, 0x11, 0)   # the program array: one program from binary 0
    d += VS[0] + PS[0]
    code = bytearray(0x200); code[:len(VS[1])] = VS[1]; code[0x100:0x100 + len(PS[1])] = PS[1]
    struct.pack_into('<II', d, 0x18, len(code), region); d += code
    return bytes(d)


def mshd(): return b'MSHD' + bytes(12) + VS[0] + VS[1] + PS[0] + PS[1]


def yaz0(b):   # every byte a literal: a group header 0xff per 8 bytes
    out = bytearray(b'Yaz0' + len(b).to_bytes(4, 'big') + bytes(8))
    for i in range(0, len(b), 8): out += b'\xff' + b[i:i + 8]
    return bytes(out)


def sarc(members):
    names = b''.join(n + b'\0' + bytes(-(len(n) + 1) % 4) for n, _ in members)
    sfat = b'SFAT' + struct.pack('<HHI', 0xc, len(members), 0x65)
    data, at, offs = b'', 0, []
    for n, m in members:
        offs.append(at); data += m + bytes(-len(m) % 0x100); at = len(data)
    noff = 0
    for (n, m), o in zip(members, offs):
        sfat += struct.pack('<IIII', 0, 0x01000000 | noff // 4, o, o + len(m)); noff += len(n) + 1 + (-(len(n) + 1) % 4)
    head = 0x14 + len(sfat) + 8 + len(names); doff = (head + 0xff) & ~0xff
    d = b'SARC' + struct.pack('<HHII', 0x14, 0xfeff, doff + len(data), doff) + bytes(4) + sfat + b'SFNT' + struct.pack('<HH', 8, 0) + names
    return d + bytes(doff - len(d)) + data


def glslc(stages):
    """A GLSLC output: magic, +0x44 the whole length, +0x4c the section count, section headers at +0x90 + 0x90 i ({size, data offset, type 0 = GPU code}, +0x30 control offset,
    +0x34 code offset, +0x38 code length, +0x3c control length); each section's data is its control section with the code area right after it"""
    d = bytearray(0x90 * (len(stages) + 1)); d[:4] = GLSLC; struct.pack_into('<I', d, 0x4c, len(stages))
    for i, (ctl, code) in enumerate(stages):
        at = len(d); d += ctl + code
        h = 0x90 + 0x90 * i; struct.pack_into('<III', d, h, len(ctl) + len(code), at, 0); struct.pack_into('<4I', d, h + 0x30, 0, len(ctl), len(code), len(ctl))
    struct.pack_into('<I', d, 0x44, len(d))
    return bytes(d)


def sdf():
    d = bytearray(0x10 + 0x108); d[:4] = b'SDF\0'; struct.pack_into('<HH', d, 4, 1, 1)
    for slot, (ctl, code) in ((0, VS), (4, PS)):
        struct.pack_into('<Q', d, 0x10 + 0x10 + 8 * slot, len(d)); d += struct.pack('<II', len(ctl), len(code)) + ctl + code
    return bytes(d)


def arh1():
    """One path, 'arch.bin': node 0 the root (next 0), node 0x61 ('a' ^ root next) a leaf whose next is minus its suffix's offset in the strings ('rch.bin', then the file ID)"""
    strings = b'\0rch.bin\0' + struct.pack('<I', 7); strings += bytes(-len(strings) % 4)
    nodes = [(0, 0)] * 0x62; nodes[0x61] = (-1, 0)
    nodes_b = b''.join(struct.pack('<ii', *n) for n in nodes); files = struct.pack('<Q4I', 0x40, 0x20, 0x20, 0, 7)
    key = 0x12345678; word = (key ^ 0xf3f35353).to_bytes(4, 'little')
    enc = lambda b: bytes(v ^ word[i & 3] for i, v in enumerate(b))
    so = 0x30; no = so + len(strings); fo = no + len(nodes_b)
    return b'arh1' + struct.pack('<9I', 0, len(nodes), so, len(strings), no, len(nodes_b), fo, 1, key) + bytes(0x30 - 40) + enc(strings) + enc(nodes_b) + files


def rgxd():
    """A RAGE effect: 'rgxd', a parameter name, then one record per shader {u32 length, GLSLC's magic, u32 code length, u32 control length}, the code area, the control section; the second
    control section carries 12 bytes past its own length, as 919 of Red Dead Redemption's do"""
    d = bytearray(b'rgxd' + bytes(4) + b'\x07gWorld\0')
    for (ctl, code), extra in ((VS, b''), (PS, bytes(12))):
        c = ctl + extra; d += struct.pack('<I', 0x10 + len(code) + len(c)) + GLSLC + struct.pack('<II', len(code), len(c)) + code + c
    return bytes(d)


def nxsd():
    """NXSD v0x100: two descriptors followed by the controls and code areas they reference."""
    ctl_start = 0x40 + 2 * 0x18; code_start = ctl_start + len(VS[0]) + len(PS[0])
    d = bytearray(0x40); d[:4] = b'NXSD'
    struct.pack_into('<7I', d, 4, 0x100, code_start + len(VS[1]) + len(PS[1]), code_start, 0, 2, 2 * 0x880, len(VS[1]) + len(PS[1]))
    struct.pack_into('<3Q', d, 0x28, 0x40, ctl_start, code_start)
    d += struct.pack('<6I', 0, 0, 0, 0, 0, 0) + struct.pack('<6I', 0x880, 0, len(VS[1]), 0, 0, 0)
    return bytes(d) + VS[0] + PS[0] + VS[1] + PS[1]


def nxsh(magic, pair):
    """Media.Vision NXVS / NXFS container: 0x40-byte header with control and code spans."""
    ctl, code = pair
    d = bytearray(0x40); d[:4] = magic
    struct.pack_into('<6I', d, 4, 0x40 + len(ctl) + len(code), 0, 0x40, len(ctl), 0x40 + len(ctl), len(code))
    return bytes(d) + ctl + code


def vfs2():
    """Cornfox & Bros. VFS2 archive: 'VFS2', directory table, file table (mode 2 zlib + mode 0 raw), optional name table."""
    vs_raw, ps_raw = glslc([VS]), glslc([PS])
    vs_z = struct.pack('<I', len(vs_raw)) + zlib.compress(vs_raw)
    dirs = struct.pack('<IIiii', 0, 0, -1, 1, -1) + struct.pack('<IIiii', 1, 1, 0, -1, 0)
    entries = (struct.pack('<6I', 1, 0, 2, 1, 0, len(vs_z))
               + struct.pack('<6I', 2, 1, 0, 1, len(vs_z), len(ps_raw)))
    data_start = 8 + len(dirs) + 4 + len(entries) + 4
    payload = vs_z + ps_raw
    names_off = data_start + len(payload)
    def strtab(items): return struct.pack('<I', len(items)) + b''.join(struct.pack('<I', len(s)) + s for s in items)
    return (ss.VFS2 + struct.pack('<I', 2) + dirs + struct.pack('<I', 2) + entries
            + struct.pack('<I', names_off) + payload + strtab([b'a.vs', b'a.ps']) + strtab([b'', b'effects']))


def dbx():
    """DrinkBox's SHADERS container: header, string table, uniform descriptors, shader blobs ({20-byte header, uniforms, code, ctl}) and trailing 29-byte entries."""
    strtab = b'v.vsh\0main\0p.psh\0main\0'
    uniforms = b'WorldViewProj\0'.ljust(ss.DBX_UNIFORM, b'\0')
    data, entries = bytearray(), bytearray()
    for sid, (name_off, entry_off, n_uni, kind, (ctl, code)) in enumerate(((0, 6, 1, 0, VS), (11, 17, 0, 1, PS))):
        if len(data) % 16: data += bytes(16 - len(data) % 16)
        d_off = len(data)
        blob = struct.pack('<5I', len(code), len(ctl), n_uni, n_uni * 16, 0) + bytes(n_uni * ss.DBX_UNIFORM) + code + ctl
        data += blob
        entries += struct.pack('<6IBI', name_off, entry_off, 0, n_uni, d_off, len(blob), kind, sid)
    return (ss.DBX
            + struct.pack('<BI', 1, len(strtab)) + strtab
            + struct.pack('<I', 1) + uniforms
            + struct.pack('<I', len(data)) + bytes(data)
            + struct.pack('<I', 2) + bytes(entries))


def nsgz():
    """Fenrir's HSPK package with one gzip-compressed BNSH record."""
    import gzip
    packed = gzip.compress(bnsh(), mtime=0)
    return b'HSPK' + bytes(0x41c) + ss.NSGZ + struct.pack('<Q', len(packed)) + packed


def apf():
    """Vector Unit APF v7 package with one LZ4-compressed GLSLC shader asset."""
    import lz4.block
    body = glslc([VS, PS])
    raw = struct.pack('<6I', 1, len(body), 0, len(body), 0, len(body)) + body
    packed = lz4.block.compress(raw, store_size=False)
    directory = b'VuShaderAsset/Fx/A\0' + struct.pack('<4I2H', ss.APF_HEADER, len(raw), len(packed), ss.fnv1a32(raw), 32, 5)
    h = ss.VU_APF + struct.pack('<5I', 7, ss.APF_HEADER + len(packed), 1, len(directory), ss.fnv1a32(directory)) + b'Switch'.ljust(32, b'\0')
    return h + struct.pack('<I', ss.fnv1a32(h)) + packed + directory


def simp():
    """Thekla package (Order of the Sinking Star) with one LZ4-compressed GLSLC shader entry."""
    import lz4.block
    body = bytes(0x20) + glslc([VS, PS])
    entry = struct.pack('<HHHHI', 2, 0x40, 3, 0x18, 0x18 + len(body)) + bytes(0x0c) + lz4.block.compress(body, store_size=False)
    name = b'data-switch2/basic--43009.shader'
    toc = ss.SIMP_TOC + struct.pack('<II', 0, 1) + bytes(0x34) + struct.pack('<I', len(name)) + name + b'\0' + struct.pack('<QQ', len(entry), ss.SIMP_HEADER)
    return ss.SIMP_PACKAGE + struct.pack('<IQQ', 1, 0, ss.SIMP_HEADER + len(entry)) + bytes(0x28) + entry + toc


def seeds():
    b = bnsh()
    return {'bnsh': b, 'bahs': bahs(), 'mshd': mshd(), 'sarc-yaz0': yaz0(sarc([(b'shader.bnsh', b)])), 'glslc': glslc([VS]), 'glslc-program': glslc([VS, PS]),
            'sdf': sdf(), 'arh1': arh1(), 'rgxd': rgxd(), 'nxsd': nxsd(), 'nxvs': nxsh(b'NXVS', VS), 'nxfs': nxsh(b'NXFS', PS), 'vfs2': vfs2(), 'dbx': dbx(), 'nsgz': nsgz(), 'apf': apf(), 'simp': simp()}


def check(data):
    # Fuzz the pure-Python Yaz0 fallback independently: Atheris instruments Python bytecode, while yaz0.c is tested under ASan/UBSan in the C sanitizer job.
    state = vars(ss)
    prev = state['_YAZ0_NATIVE']
    state['_YAZ0_NATIVE'] = False
    try:
        if data[:4] == b'SDF\0': found = kpka.sdf_shaders(data, '/fuzz.sdf')
        elif data[:4] == b'NXSD':
            found = ss.nxsd_shaders(data, '/fuzz.nxsd'); ss.separable_pairs(ss.uniq_keys(found))
        elif data[:4] == b'arh1': ss.arh_entries(data); return
        elif data[:4] == ss.VU_APF:
            found = []; ss.apf_shaders_f(io.BytesIO(data), len(data), '/fuzz.apf', found)
        elif data[:4] == ss.SIMP_PACKAGE:
            found = []; ss.simp_shaders_f(io.BytesIO(data), len(data), '/fuzz.package', found)
        else:
            found = []; ss.scan_blob(data, '/fuzz', found)
            if not found and data[:4] != b'MSHD' and GLSLC in data: found += ss.glslc_shaders(data, '/fuzz', need=False)
        keys = ss.uniq_keys(found); ss.var_pairs(found)
        if data[:8] == ss.DBX: ss.separable_pairs(keys)
    except SystemExit as e:
        if not str(e).startswith('[RED] '): raise   # red(): the declared rejection
    finally:
        state['_YAZ0_NATIVE'] = prev
        ss.BAHS_VAR.clear()


if __name__ == '__main__':
    sys.exit(fuzzlib.main(HARNESS, check, seeds))
