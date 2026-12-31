"""DxLib Nintendo Switch embedded LZ-compressed GLSL shader extractor.

DxLib embeds its built-in NVN GLSL shader collections in main's data segment as
NS_Decode LZ-compressed blobs (9-byte header: u32 dest_size, u32 src_size, u8 keycode).
Each decompressed blob holds either a uint16 length table followed by NUL-terminated
GLSL sources or a DXA archive of NUL-terminated GLSL filter sources. Because DxLib
compiles shaders lazily on demand via the game's GLSLC module (subsdk*), extracting
all embedded sources and compiling them offline through DM_GLSLC_SERVE gives complete
shader coverage without missing late-game effects or filters.
"""
import re
import struct

GLSL_VERSION_RE = re.compile(rb'#version ')
GLSL_SOURCE_RE = re.compile(rb'#version [^\0]+')
GLSL_ENTRY_RE = re.compile(rb'\bvoid\s+main\s*\(')

MAX_DECODED_SIZE = 64 << 20
MAX_LOOKBACK = 64 << 10
MIN_DECODED_SIZE = 64
MIN_COMPRESSED_SIZE = 16


def dxlib_lz_decode(buf, off):
    """Decompress a DxLib NS_Decode stream at buf[off:].

    Header: little-endian u32 dest_size, u32 src_size (including the 9-byte header),
    u8 keycode. Returns (decoded_bytes, src_size) on an exact length and end-of-stream
    match, or None if the header or stream is invalid.
    """
    n = len(buf)
    if off < 0 or off + 9 > n:
        return None
    dest_sz, src_sz, key = struct.unpack_from('<IIB', buf, off)
    if not (MIN_DECODED_SIZE <= dest_sz <= MAX_DECODED_SIZE
            and MIN_COMPRESSED_SIZE <= src_sz < dest_sz
            and off + src_sz <= n):
        return None
    out = bytearray()
    i = off + 9
    end = off + src_sz
    while i < end and len(out) < dest_sz:
        b = buf[i]
        i += 1
        if b != key:
            out.append(b)
            continue
        if i >= end:
            return None
        code = buf[i]
        i += 1
        if code == key:
            out.append(key)
            continue
        if code > key:
            code -= 1
        con_size = code >> 3
        if code & 4:
            if i >= end:
                return None
            con_size |= buf[i] << 5
            i += 1
        con_size += 4
        idx_sz = code & 3
        if idx_sz == 0:
            if i >= end:
                return None
            idx = buf[i]
            i += 1
        elif idx_sz == 1:
            if i + 2 > end:
                return None
            idx = buf[i] | (buf[i + 1] << 8)
            i += 2
        elif idx_sz == 2:
            if i + 3 > end:
                return None
            idx = buf[i] | (buf[i + 1] << 8) | (buf[i + 2] << 16)
            i += 3
        else:
            return None
        idx += 1
        if idx > len(out) or len(out) + con_size > dest_sz:
            return None
        for _ in range(con_size):
            out.append(out[-idx])
    if i != end or len(out) != dest_sz:
        return None
    return bytes(out), src_sz


def classify_stage(src):
    """Return NVNshaderStage enum (0=vertex, 1=fragment, 2=geometry) for a GLSL source."""
    if b'EmitVertex' in src:
        return 2
    if b'gl_Position' in src:
        return 0
    return 1


def dxlib_glsl_sources(img, *, spans=None):
    """Locate and decompress all DxLib LZ-compressed GLSL shader blobs in an executable image.

    Returns a list of (label, stage_enum, src_bytes) tuples deduplicated by (stage_enum, src_bytes).
    When supplied, spans collects the half-open byte ranges of the blobs that contain shaders.
    """
    if b'#version ' not in img:
        return []
    n = len(img)
    seen_blobs = set()
    covered = []
    seen_shaders = set()
    out_list = []
    for m in GLSL_VERSION_RE.finditer(img):
        voff = m.start()
        if any(lo <= voff < hi for lo, hi in covered):
            continue
        lo = max(0, voff - MAX_LOOKBACK)
        for cand in range(voff - 9, lo - 1, -1):
            if cand in seen_blobs:
                break
            dest_sz, src_sz = struct.unpack_from('<II', img, cand)
            if not (MIN_DECODED_SIZE <= dest_sz <= MAX_DECODED_SIZE
                    and MIN_COMPRESSED_SIZE <= src_sz < dest_sz
                    and cand + src_sz > voff
                    and cand + src_sz <= n):
                continue
            decoded = dxlib_lz_decode(img, cand)
            if decoded is None:
                continue
            raw, ssz = decoded
            seen_blobs.add(cand)
            covered.append((cand, cand + ssz))
            for sm in GLSL_SOURCE_RE.finditer(raw):
                src = sm.group(0)
                if not GLSL_ENTRY_RE.search(src):
                    continue
                if spans is not None:
                    spans.add((cand, cand + ssz))
                stage = classify_stage(src)
                key = (stage, src)
                if key in seen_shaders:
                    continue
                seen_shaders.add(key)
                out_list.append((f'dxlib@{cand:#x}+{sm.start():#x}', stage, src))
            break
    return out_list


def dxlib_glsl_count(img, *, spans=None):
    """Count unique embedded DxLib LZ-compressed GLSL shader sources in an executable image."""
    return len(dxlib_glsl_sources(img, spans=spans))
