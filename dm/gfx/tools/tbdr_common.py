"""Shared DM_NVN_PASSDUMP parsing and attachment byte-size helpers for the tbdr_* analysis tools."""
import re

# Attachment bytes/pixel keyed by MTLPixelFormat. Colour widths match mtl_pf_bytes in nvn_mtl.m.
# Combined Depth32Float_Stencil8 (260) is 5 bytes total (4B depth + 1B stencil);
# older dumps have one d row for the combined attachment.
BPP = {
    10: 1, 11: 1, 12: 1, 13: 1, 14: 1,
    20: 2, 22: 2, 23: 2, 24: 2, 25: 2,
    30: 2, 31: 2, 32: 2, 33: 2, 34: 2, 40: 2, 41: 2, 42: 2, 43: 2,
    53: 4, 54: 4, 55: 4, 60: 4, 62: 4, 63: 4, 64: 4, 65: 4,
    70: 4, 71: 4, 72: 4, 73: 4, 74: 4, 80: 4, 81: 4,
    90: 4, 91: 4, 92: 4, 93: 4, 94: 4,
    103: 8, 104: 8, 105: 8, 110: 8, 112: 8, 113: 8, 114: 8, 115: 8,
    123: 16, 124: 16, 125: 16,
    250: 2, 252: 4, 253: 1, 255: 4, 260: 5, 261: 1,
}

# Sampled texture bytes/texel: shares BPP for uncompressed formats, adds BC1–BC7
# compressed formats (130–153), and overrides Depth32Float_Stencil8 (260) to 4
# because texture sampling reads only the 32-bit float depth plane, not stencil.
TBPP = {
    **BPP,
    130: 0.5, 131: 0.5, 132: 1, 133: 1, 134: 1, 135: 1,
    140: 0.5, 141: 0.5, 142: 1, 143: 1,
    150: 1, 151: 1, 152: 1, 153: 1,
    260: 4,
}

_P_BODY_RE = re.compile(r'(c\d+|d|s) ser=(\d+) fmt=(\d+) (\d+)x(\d+)(?: ms(\d+))?(?:.*? lv(\d+))?(?:.*? sl(\d+))?.*?\b(clear|load|dontcare)')
_P_LINE_RE = re.compile(r'\[pass\] F(\d+) P (\d+) (.+)$')
# An indexed binding is a possible dependency. Only scalar R rows enter the sampling estimate.
_R_LINE_RE = re.compile(r'\[pass\] F(\d+) R (\d+) st(\d+) (?:tex[adu] \[\d+\] )?ser=(\d+)\b')
_W_LINE_RE = re.compile(r'\[pass\] F(\d+) W (\d+) st(\d+) reg\d+ tid=\d+ real ser=([1-9]\d*)\b')
# Compressed alias fills name the source second. Uncompressed rows with ",z" copy from a zero buffer.
_TRANSFER_RE = re.compile(
    r'\[pass\] F(\d+) (?:X ser=|T src=|T mip_batch ser=|U cpu_read ser=|'
    r't compressed alias: ser=|t compressed alias fill: ser=\d+ from ser=|'
    r't uncompressed alias \(\d+\): ser=)(\d+)\b'
)
_BUFFER_RE = re.compile(r'\[pass\] F(\d+) A (\d+) alias: (c\d+|d0|s0) [^:]*: buffer-backed\b')
_D_LINE_RE = re.compile(
    r'\[pass\] F(\d+) D (\d+) prim=(\d+) vc=(\d+) inst=(\d+) blend=(\S+) wm=(\S+) '
    r'dt=(\d) dw=(\d) df=(\d+) st=(\d) sc=(\d+),(\d+),(\d+),(\d+) tgt=(\d+)x(\d+) '
    r'vp=([-\d.]+),([-\d.]+),([-\d.]+),([-\d.]+)'
)


def att_bytes(extent, fmt, samples, slot=None):
    """Load or store footprint of the active part of one attachment level."""
    w, h, layers = extent
    bpp = BPP.get(fmt, 4)
    if fmt == 260 and slot in ('d', 's'):
        bpp = 4 if slot == 'd' else 1
    return w * h * layers * samples * bpp


def parse_p_body(body):
    """Missing counts default to one sample and one layer, missing area to the full mip."""
    m = _P_BODY_RE.match(body)
    if not m:
        return None
    slot, ser, fmt, w, h, ms, lv, sl, act = m.groups()
    w, h, lv = int(w), int(h), int(lv or 0)
    extent = max(w >> lv, 1), max(h >> lv, 1)
    a = re.search(r' area=(\d+)x(\d+)', body)
    if a:
        extent = min(extent[0], int(a[1])), min(extent[1], int(a[2]))
    span = re.search(r' layers=(\d+)', body)
    extent = (*extent, int(span[1]) if span else 1)
    if slot == 'd' and fmt == '260' and ' plane=depth' not in body:
        slot = 'ds'   # Legacy d rows can cover both planes, with only the depth load action recorded.
    return slot, int(ser), int(fmt), w, h, lv, int(sl or 0), act, int(ms or 1), extent


def parse_p_line(line):
    """Return the frame, pass, slot, serial, format, base size, level, layer, action, samples and active (width, height, layers)."""
    m = _P_LINE_RE.search(line.strip())
    if not m:
        return None
    body = parse_p_body(m.group(3))
    if body is None:
        return None
    return (int(m.group(1)), int(m.group(2)), *body)


def parse_buffer_attachment(line):
    # Raw buffer accesses can consume this attachment without naming its texture serial.
    m = _BUFFER_RE.search(line)
    if m:
        slot = m[3] if m[3].startswith('c') else m[3][0]
        return int(m[1]), int(m[2]), slot
    return None


def parse_texture_read(line):
    """Return (frame, render pass or None, serial) for a possible read of the texture."""
    # W records a storage image binding without the shader's access mode. It can be read-only.
    m = _R_LINE_RE.search(line) or _W_LINE_RE.search(line)
    if m:
        frame, p, stage, ser = map(int, m.groups())
        # Compute and ray tracing log the last render pass number, even after that pass ended.
        return frame, p if stage < 5 else None, ser
    m = _TRANSFER_RE.search(line)
    return (int(m[1]), None, int(m[2])) if m else None


def parse_d_line(line):
    """Parse `[pass] F<frame> D <pass> ...` into `(frame, pass_id, draw_features)` or `None`."""
    m = _D_LINE_RE.search(line.strip())
    if not m:
        return None
    g = m.groups()
    return int(g[0]), int(g[1]), dict(
        prim=int(g[2]), vc=int(g[3]), inst=int(g[4]),
        blend=int(g[5], 16), wm=int(g[6], 16),
        dt=int(g[7]), df=int(g[9]), st=int(g[10]),
        sc=(int(g[11]), int(g[12]), int(g[13]), int(g[14])),
        tgt=(int(g[15]), int(g[16])),
        vp=(float(g[17]), float(g[18]), float(g[19]), float(g[20])),
    )
