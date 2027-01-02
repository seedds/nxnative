"""Shader members of Thekla's 'simp' package archives (Order of the Sinking Star)."""

import struct

from decomp import lz4_block
from shader_binary import CTL_MAGIC, check, nvn2_ctl, nvn2_stage

MAGIC = b'simp'
TOC_MAGIC = b'toc!'
HEADER_SIZE = 0x40
TOC_HEADER_SIZE = 0x40
SHADER_HEADER = struct.Struct('<HHHHQQ')
SHADER_CODEC_LZ4 = 3
SHADER_MAGIC = 0x60babdfd0edc6a49
NVN2_CTL_NEEDLE = CTL_MAGIC + b'\xc9\0\0\0'


def _read_toc(file, label):
    """Parse the trailing 'toc!' directory without reading non-shader payloads."""
    file.seek(0, 2)
    file_size = file.tell()
    if file_size < HEADER_SIZE + TOC_HEADER_SIZE:
        raise ValueError(f'{label}: truncated simp archive')
    file.seek(0)
    header = file.read(HEADER_SIZE)
    magic, version, reserved, toc_off = struct.unpack_from('<4sIQQ', header, 0)
    if magic != MAGIC or version != 1 or reserved != 0:
        raise ValueError(f'{label}: unsupported simp header')
    if toc_off < HEADER_SIZE or toc_off > file_size - TOC_HEADER_SIZE:
        raise ValueError(f'{label}: simp TOC offset {toc_off:#x} lies outside file')
    file.seek(toc_off)
    toc = file.read(file_size - toc_off)
    if len(toc) < TOC_HEADER_SIZE or toc[:4] != TOC_MAGIC or struct.unpack_from('<I', toc, 4)[0] != 0:
        raise ValueError(f'{label}: invalid simp TOC header')
    count = struct.unpack_from('<Q', toc, 8)[0]
    pos = TOC_HEADER_SIZE
    entries = []
    for i in range(count):
        if pos + 4 > len(toc):
            raise ValueError(f'{label}: truncated simp TOC entry {i}')
        nlen = struct.unpack_from('<I', toc, pos)[0]
        pos += 4
        if pos + nlen + 1 + 16 > len(toc):
            raise ValueError(f'{label}: truncated simp TOC entry {i}')
        raw_name = toc[pos:pos + nlen]
        if toc[pos + nlen] != 0:
            raise ValueError(f'{label}: unterminated simp TOC name at entry {i}')
        pos += nlen + 1
        size, offset = struct.unpack_from('<QQ', toc, pos)
        pos += 16
        if offset < HEADER_SIZE or offset > toc_off or size > toc_off - offset:
            raise ValueError(f'{label}: simp entry {i} range {offset:#x}+{size:#x} lies outside payload')
        entries.append((raw_name.decode('utf-8', errors='replace'), offset, size))
    if pos != len(toc):
        raise ValueError(f'{label}: trailing bytes in simp TOC')
    return entries


def _decompress_shader(blob, where):
    """Decompress one LZ4-packed .shader entry."""
    if len(blob) < SHADER_HEADER.size:
        raise ValueError(f'{where}: truncated shader header')
    _, _, codec, hdr_size, total_size, magic = SHADER_HEADER.unpack_from(blob, 0)
    if hdr_size != SHADER_HEADER.size or codec != SHADER_CODEC_LZ4 or magic != SHADER_MAGIC:
        raise ValueError(f'{where}: unsupported shader wrapper (codec={codec}, hdr={hdr_size}, magic={magic:#x})')
    if total_size < hdr_size:
        raise ValueError(f'{where}: invalid uncompressed size {total_size}')
    return lz4_block(blob[hdr_size:], total_size - hdr_size, check_size=True, where=where)


def _nvn2_stages(data, where):
    """Extract the contiguous NVN2 (control, code) stages from one decompressed .shader."""
    first = data.find(NVN2_CTL_NEEDLE)
    if first < 0:
        return []
    stages = []
    pos = first
    while pos < len(data):
        if not nvn2_ctl(data[pos:pos + 0x48]):
            raise ValueError(f'{where}: expected NVN2 control section at {pos:#x}')
        ctl_size = struct.unpack_from('<I', data, pos + 0x30)[0]
        code_size = struct.unpack_from('<I', data, pos + 0x44)[0]
        if ctl_size < 0x48 or ctl_size > len(data) - pos or code_size > len(data) - pos - ctl_size:
            raise ValueError(f'{where}: NVN2 stage at {pos:#x} ({ctl_size:#x}+{code_size:#x}) exceeds payload')
        ctl = data[pos:pos + ctl_size]
        code = data[pos + ctl_size:pos + ctl_size + code_size]
        stage = nvn2_stage(ctl, code)
        why = check(where, stage, ctl, code) if stage else 'unknown NVN2 stage'
        if why:
            raise ValueError(f'{where}@{pos:#x}: {why}')
        stages.append((where, stage, ctl, code))
        pos += ctl_size + code_size
    if pos != len(data):
        raise ValueError(f'{where}: trailing bytes after NVN2 stages ({pos:#x} != {len(data):#x})')
    return stages


def shader_stages(file, label):
    """Extract (where, stage, ctl, code) records from every .shader member in a simp package."""
    out = []
    for name, offset, size in _read_toc(file, label):
        if not name.endswith('.shader'):
            continue
        file.seek(offset)
        blob = file.read(size)
        if len(blob) != size:
            raise ValueError(f'{label}#{name}: truncated shader member')
        where = f'{label}#{name}#var0'
        dec = _decompress_shader(blob, where)
        out.extend(_nvn2_stages(dec, where))
    return out
