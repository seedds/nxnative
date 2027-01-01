"""Layer 3 recursive in-memory shader blob scanner and streaming generic-signature prefilter."""
import re
import struct

from decomp import ZSTD_MAGIC
from shader_binary import CTL_MAGIC, GFX_MAGIC, red
from split import compression as _comp, glslc as _glslc, nvn as _nvn
from split.compression import EMZ, NEST, emz_decode, nested_zstd
from split.engines import ANVIL_CODE, ANVIL_SBIN, SLCT_MAGIC, anvil_nvn2_shaders, anvil_shaders, monolith_shaders, slct_shaders
from split.formats import CIVBSF, CPCK, NSGZ, VFS2, civbsf_shaders, cpck_shaders, nsgz_shaders, octane_shader, vfs2_shaders, viper_shader
from split.glslc import (ADJACENT_NVN_HEADERS, DBX, GLSLC_MAGIC, HBH1, NEEDLE, NNDXDHSC, RGXD, SHAD,
                         dbx_shaders, hbh1_shader, length_prefixed_code, mshd_shaders, needle_shaders,
                         nndxdhsc_shader, nvn_loose, rgxd_shaders, shad_shaders)
from split.mgfx import MGFX, XNB_EXTENSIONS, mgfx_shaders
from split.nvn import (NVNSH, NXSH_RE, NXSH_STAGES, PACX4_ROOTS, PGDAT, PG_STAGES, SHARC, SUMO_MUX, SUMO_NX, TFXO,
                       bahs_shaders, bnsh_shaders, ndsr_shaders, ndve_shaders, nxsh_embedded, nxsh_shader,
                       pacx402_outer, pacx4_parts, pg_shader, pg_sized_shader, pgdat_members,
                       phyre_cluster_shaders, phyre_shaders, roul_shaders, roulibr_networks, sarc_members,
                       sead_prim_shaders, sharc_shaders, shn_shaders, sumo_members, sumo_shaders, tfxo_shaders)


def scan_blob(d, label, out, depth=0, left=None, hits=None):
    if depth > NEST: red(f'{label}: archives nested more than {NEST} deep')
    if d[:4] == HBH1: out.append(hbh1_shader(d, label)); return
    if d[:8] == NNDXDHSC: out.append(nndxdhsc_shader(d, label)); return
    if d[:4] == VFS2: out.extend(vfs2_shaders(d, label)); return
    if d[:4] == CPCK: out.extend(cpck_shaders(d, label)); return
    if d[:8] in ADJACENT_NVN_HEADERS:
        out.extend(phyre_shaders(d, label)); return
    if d[:4] == b'SHN!': out.extend(shn_shaders(d, label)); return
    if d[:12] == ANVIL_CODE: out.extend(anvil_shaders(d, label)); return   # Anvil's ShaderDataNVN.bin: shader records from its first byte
    if d[:4] == ANVIL_SBIN and len(d) >= 12 and d[4:8] == b'\x71\0\0\0': out.extend(anvil_nvn2_shaders(d, label, expected=struct.unpack_from('<I', d, 8)[0])); return   # Anvil Switch 2 ShaderData.bin ('SBIN' v0x71)
    if bytes(d[:4]) in NXSH_STAGES: out.append(nxsh_shader(d, 0, label, strict=True)); return
    if d[:8] == CIVBSF: out.extend(civbsf_shaders(d, label)); return
    if d[:8] == SUMO_MUX:
        members = list(sumo_members(d, label))
        if left is None: n = NEST * sum(len(member) for _, member in members); left = ([n], [n])   # as with Yaz0, count decoded bytes, not compressed bytes
        for nm, member in members: scan_blob(member, label + nm, out, depth + 1, left)
        return
    if d[:4] in (b'HCPS', b'xbc1', b'DRSM', b'DMPA', b'DMXM') or d[:8] == b'cmp\0zlib':
        monolith_shaders(d, label, out)
        return
    if bytes(d[:8]) in PACX4_ROOTS or pacx402_outer(d):   # LZ4 chunks: as with Yaz0, the budget counts decoded bytes
        parts = pacx4_parts(d, label)
        if left is None: n = NEST * max(len(d), sum(len(p) for _, p in parts)); left = ([n], [n])
        for nm, p in parts: scan_blob(p, f'{label}/{nm}', out, depth + 1, left)
        return
    for at in ((m.start() for m in re.finditer(SLCT_MAGIC, d)) if hits is None else hits.offsets[SLCT_MAGIC]): out.extend(slct_shaders(d, at, label))
    stored = len(d)   # what the member takes up in its archive
    compressed = d[:4] in (b'Yaz0', ZSTD_MAGIC, EMZ)
    if d[:4] == b'Yaz0':
        if left is not None:   # charged by its header before it is decoded
            left[1][0] -= int.from_bytes(d[4:8], 'big')
            if left[1][0] < 0: red(f'{label}: the Yaz0 archive members expand to more than {NEST} times the file')
        d = _comp.yaz0(d, label)
    elif d[:4] == ZSTD_MAGIC:
        d = nested_zstd(d, label, left[1][0] if left is not None else max(16 << 20, 256 * stored))
        if left is not None: left[1][0] -= len(d)
    elif d[:4] == EMZ:
        d = emz_decode(d, label, left[1][0] if left is not None else max(16 << 20, 256 * stored))
        if left is not None: left[1][0] -= len(d)
    if left is None: n = NEST * len(d); left = ([n], [n])   # the file itself: traversal bytes and compressed-member expansion
    else:
        left[0][0] -= stored
        if left[0][0] < 0: red(f'{label}: the archive members add up to more than {NEST} times the file (members that overlap)')
        # Children of a decoded archive traverse its decoded storage on their own
        # remaining-level budget; siblings do not receive this credit, and all
        # decompression across the file still spends the shared left[1] budget.
        if compressed: left = ([(NEST - depth) * len(d)], left[1])
    if d[:4] == b'SARC':
        for nm, m in sarc_members(d, label): scan_blob(m, f'{label}/{nm}', out, depth + 1, left)
        return
    if d[:4] == b'NARC' and b'\xfe\xff'.startswith(d[4:6]):   # Camelot's Nitro NARC containers (cra.py, little-endian BOM 0xFFFE; skips unrelated NARC headers such as Ikaruga's .arc archives): each member packed by its first byte, so its size says nothing about the budget above
        import cra
        try: members = cra.narc_members(d, label)
        except cra.Error as e: red(str(e))   # preserve the reader's layout diagnosis through the split's rejection contract
        for i, m in enumerate(members):
            where = f'{label}/{i}'
            try: unpacked = cra.undo(m)
            except cra.Error as e: red(f'{where}: {e}')
            scan_blob(unpacked, where, out, depth + 1)
        return
    if d[:4] == b'BAHS': out.extend(bahs_shaders(d, label)); return
    if d[:4] == RGXD: out.extend(rgxd_shaders(d, label)); return
    if d[:4] == b'NDSR': out.extend(ndsr_shaders(d, label)); return
    if d[:4] == b'NDVE': out.extend(ndve_shaders(d, label)); return
    if d[:4] == b'ROUL': out.extend(roul_shaders(d, label)); return
    if _nvn.roulibr_table(d): out.extend(roulibr_networks(d, 0, label, 'ROULIBR')); return
    if shaders := sead_prim_shaders(d, label): out.extend(shaders); return
    if d[:len(TFXO)] == TFXO: out.extend(tfxo_shaders(d, label)); return
    if d[:4] == SHARC: out.extend(sharc_shaders(d, label)); return
    if d[:8] == SHAD: out.extend(shad_shaders(d, label)); return
    if d[:4] == b'MSHD': out.extend(mshd_shaders(d, label)); return
    if d[:8] == DBX: out.extend(dbx_shaders(d, label)); return
    if d[:4] == PGDAT and len(d) >= 0x1c and (mem := pgdat_members(d, label)) is not None:   # PlatinumGames
        for nm, m in mem: scan_blob(m, f'{label}/{nm}', out, depth + 1, left)
        return
    if d[:4] in PG_STAGES and len(d) >= 0x18 and d[(o := struct.unpack_from('<I', d, 0xc)[0]):o + 4] == CTL_MAGIC: out.extend(pg_shader(d, label)); return
    if shaders := pg_sized_shader(d, label): out.extend(shaders); return
    if (shaders := viper_shader(d, label)) is not None: out.extend(shaders); return   # Star Fox's shader binaries
    if shaders := octane_shader(d, label): out.extend(shaders); return   # Avalanche Octane's shader binaries
    if shaders := nvn_loose(d, label): out.extend(shaders); return
    if d[:4] == b'RYHP':
        if shaders := phyre_cluster_shaders(d, label): out.extend(shaders); return
    if d[:4] == b'RYHP' or d[8:12] == GFX_MAGIC or length_prefixed_code(d):
        if shaders := phyre_shaders(d, label): out.extend(shaders); return
        if d[:4] == b'RYHP' and GLSLC_MAGIC in d:
            if shaders := _glslc.glslc_shaders(d, label, need=False): out.extend(shaders); return
    if d[:4] == b'VIPR':   # Star Fox's resource containers: two of them wrap the engine's NDSR upscaler networks (ounce-nvn2-upper_left_ndsr.bin), 40 shaders each, as a file inside
        for m in re.finditer(b'NDSR', d):
            if m.start() + 0x20 <= len(d) and d[m.start() + 4:m.start() + 6] == b'\x00\x01': out.extend(ndsr_shaders(d[m.start():], f'{label}#NDSR@{m.start():#x}'))
        return
    if hits is None:
        if NSGZ in d: out.extend(nsgz_shaders(d, label, left[1] if depth else None))
    elif hits.offsets[NSGZ]:
        out.extend(nsgz_shaders(d, label, left[1] if depth else None, offsets=hits.offsets[NSGZ]))
    for at in ((m.start() for m in re.finditer(b'BNSH\0\0\0\0', d)) if hits is None else hits.offsets[b'BNSH\0\0\0\0']):
        if at + 0x20 > len(d): continue   # too near the end for a BNSH header
        size = struct.unpack_from('<I', d, at + 0x1c)[0]
        if at + size <= len(d) and d[at + 0x60:at + 0x64] == b'grsc': out.extend(bnsh_shaders(d, at, label))
    if hits is None:
        if MGFX in d: out.extend(mgfx_shaders(d, label))
        if NEEDLE in d: out.extend(needle_shaders(d, label))
        if SUMO_NX in d or NVNSH in d: out.extend(sumo_shaders(d, label))
        if CTL_MAGIC in d and NXSH_RE.search(d): out.extend(nxsh_embedded(d, label))
    else:
        if hits.offsets[MGFX] or (hits.has_mgfx and label.lower().endswith(XNB_EXTENSIONS)):
            out.extend(mgfx_shaders(d, label, offsets=hits.offsets[MGFX]))
        if hits.offsets[NEEDLE]: out.extend(needle_shaders(d, label, offsets=hits.offsets[NEEDLE]))
        if hits.offsets[SUMO_NX] or hits.offsets[NVNSH]: out.extend(sumo_shaders(d, label, sumo_offsets=hits.offsets[SUMO_NX], nvnsh_offsets=hits.offsets[NVNSH]))
        if hits.has_ctl and hits.nxsh: out.extend(nxsh_embedded(d, label, offsets=hits.nxsh))

GENERIC_READ_MAX = 16 << 20   # scan_file_in's generic path maps a larger raw file and scans its embedded signatures in one chunked pass

SCAN_CHUNK = 16 << 20

GENERIC_NEEDLES = (b'BNSH\0\0\0\0', b'BAHS', GLSLC_MAGIC, MGFX, NEEDLE, SUMO_NX, NVNSH, NSGZ)   # the signatures scan_file_in looks for anywhere in a file

GENERIC_EMBEDDED = (SLCT_MAGIC, NSGZ, b'BNSH\0\0\0\0', NEEDLE, SUMO_NX, NVNSH, GLSLC_MAGIC)

class GenericHits:
    __slots__ = ('offsets', 'nxsh', 'has_ctl', 'has_mgfx')
    def __init__(self, offsets: dict[bytes, list[int]], nxsh: list[int], has_ctl: bool, has_mgfx: bool):
        self.offsets, self.nxsh, self.has_ctl, self.has_mgfx = offsets, nxsh, has_ctl, has_mgfx

def scan_generic_hits(f) -> GenericHits | None:
    """One streaming pass over a large raw file for every embedded signature scan_file_in and scan_blob look for.
    Returns None when none of GENERIC_NEEDLES occurs, else the candidate offsets (and bools for CTL_MAGIC / any MGFX)."""
    overlap = max(*map(len, GENERIC_EMBEDDED), len(MGFX) + 1, 4) - 1
    offsets: dict[bytes, list[int]] = {m: [] for m in GENERIC_EMBEDDED}
    offsets[MGFX] = []
    nxsh: list[int] = []
    has_needle = has_mgfx = has_ctl = False
    tail, at = b'', 0
    while block := f.read(SCAN_CHUNK):
        chunk = tail + block; base = at - len(tail); cut = len(tail); ln = len(chunk)
        for m in GENERIC_EMBEDDED:
            out = offsets[m]; mlen = len(m); pos = chunk.find(m)
            while pos >= 0:
                if pos + mlen > cut: out.append(base + pos)
                pos = chunk.find(m, pos + mlen)
        pos = chunk.find(MGFX)
        if pos >= 0:
            has_needle = has_mgfx = True
            while pos >= 0:
                if pos + 5 <= ln and pos + 5 > cut and chunk[pos + 4] in (5, 8, 10): offsets[MGFX].append(base + pos)
                pos = chunk.find(MGFX, pos + 4)
        if not has_needle and b'BAHS' in chunk: has_needle = True
        if not has_ctl and CTL_MAGIC in chunk: has_ctl = True
        for m in NXSH_RE.finditer(chunk):
            if m.end() > cut: nxsh.append(base + m.start())
        tail = chunk[-overlap:] if overlap else b''
        at += len(block)
    if not has_needle and not any(offsets[m] for m in (b'BNSH\0\0\0\0', GLSLC_MAGIC, NEEDLE, SUMO_NX, NVNSH, NSGZ)):
        return None
    return GenericHits(offsets, nxsh, has_ctl, has_mgfx)
