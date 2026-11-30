#!/usr/bin/env python3
# Ocarina of Time's button prompts for an Xbox pad: a RomFS overlay folder made from the player's own RomFS image (nothing of the game is kept in the repository).
# Usage: xbox_prompts.py <RomFS image> <out folder>
# The game draws its prompts from the Switch's face-button diamond (A right, B bottom, X top, Y left) and its shoulder buttons as L / R. Two files carry them, and an Xbox pad reads
# differently from both, so the overlay replaces both (the host puts the folder in front of the RomFS, DM_ROMFS_OVERLAY; docs/settings.md, Button prompts):
#   Font2/Scalable/External.Nin_Ounce_NVN2.bfotf.zs         the icon font: every prompt the game draws as text. L / R / ZL / ZR become LB / RB / LT / RT, + - and Home become Menu,
#                                                            View and the Xbox button. The face letters stay in their place: Switch A is still A, so what a prompt names is what the button does
#   UI/Layout2Archive/Common.Product.100.Nin_Ounce_NVN2.blarc.zs   the UI layouts: the action prompt's four-button ring (Y top, A bottom, X left, B right) and the System > Basic Controls diagram
# The font cannot move the ring (its three faint discs are layout panes, not font glyphs), and the layout cannot relabel the shoulder buttons, so neither file alone gives an Xbox pad's layout.
# The ring: the Xbox diamond is the reflection (x, y) -> (-y, -x) of the Switch's, which is scale X = -1 with a quarter turn. The group N_MainButton_00 parents every letter, plate, banner
# and label of the prompt, so it takes the reflection, and the panes that must stay upright (the letters N_Btn<L>_00 and the faint-badge markers P_<L>_NN) take the same transform again
# to undo it. Panes are found by name in every copy of the layout (one per language), never by offset.
# Needs fontTools and Python 3.14's compression.zstd (backports.zstd before it), as the build script does.
import math, re, struct, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))
import romfs_image

try: from compression import zstd
except ImportError: from backports import zstd

FONT = 'Font2/Scalable/External.Nin_Ounce_NVN2.bfotf.zs'
LAYOUT = 'UI/Layout2Archive/Common.Product.100.Nin_Ounce_NVN2.blarc.zs'
DICTS = 'Pack/ZsDic.pack.zs'


class Error(Exception): pass


# ---- the RomFS image and the game's zstd files ----

def sarc(buf):
    """[(name, start, end)] of a SARC archive's files"""
    if buf[:4] != b'SARC': raise Error('not a SARC archive')
    cnt, data_off = struct.unpack_from('<H', buf, 0x1a)[0], struct.unpack_from('<I', buf, 0xc)[0]
    names = 0x20 + cnt * 16 + 8
    out = []
    for i in range(cnt):
        _h, attr, s, e = struct.unpack_from('<IIII', buf, 0x20 + i * 16)
        at = names + (attr & 0xFFFFFF) * 4
        out.append((buf[at:buf.index(b'\0', at)].decode('latin1'), data_off + s, data_off + e))
    return out


class Rom:
    """A RomFS image's files, and the dictionaries the game's .zs files are compressed with (Pack/ZsDic.pack.zs)"""
    def __init__(self, image):
        self.image, self.index = image, romfs_image.read_index(image)
        self.dicts = {}
        z = zstd.decompress(self.read(DICTS))   # the dictionary archive itself is compressed without one
        for _name, s, e in sarc(z):
            if z[s:e][:4] == b'\x37\xa4\x30\xec': self.dicts[struct.unpack_from('<I', z, s + 4)[0]] = zstd.ZstdDict(z[s:e])

    def read(self, path):
        try: is_dir, off, size = self.index[path]
        except KeyError: raise Error(f'{self.image} has no {path}') from None
        if is_dir: raise Error(f'{path} is a folder')
        with open(self.image, 'rb') as f: f.seek(off); return f.read(size)

    def unzs(self, raw):
        """(the file's bytes, the id of the dictionary its frame names, 0 for none)"""
        did = zstd.get_frame_info(raw).dictionary_id
        if did and did not in self.dicts: raise Error(f'a frame names dictionary {did}, which Pack/ZsDic.pack.zs lacks')
        return zstd.decompress(raw, zstd_dict=self.dicts[did] if did else None), did

    def zs(self, data, did):
        """data as a .zs file with dictionary did, checked by reading it back"""
        d = self.dicts[did] if did else None
        out = zstd.compress(data, level=19, zstd_dict=d)
        if zstd.decompress(out, zstd_dict=d) != data: raise Error('the compressed file does not read back')
        return out


# ---- the icon font ----

BFOTF_KEY, BFOTF_MARK = bytes((0xA6, 0x01, 0x85, 0x02)), 0x18029A7F   # an OTF XORed with a repeating 4-byte key behind an 8-byte header (the same in every font the game ships)


def bfotf_xor(b): return bytes(c ^ BFOTF_KEY[i % 4] for i, c in enumerate(b))


def bfotf_decode(raw):
    if struct.unpack_from('<I', raw)[0] != BFOTF_MARK ^ struct.unpack('<I', BFOTF_KEY)[0]: raise Error('not a .bfotf font')
    font = bfotf_xor(raw[8:])
    if struct.unpack('>I', bfotf_xor(raw[4:8]))[0] != len(font): raise Error('.bfotf length mismatch')
    return font


def bfotf_encode(font): return struct.pack('<I', BFOTF_MARK ^ struct.unpack('<I', BFOTF_KEY)[0]) + bfotf_xor(struct.pack('>I', len(font))) + bfotf_xor(font)


# Outlines of the icons that are drawn new, in the font's own convention (the knocked-out shapes run clockwise, their islands counter-clockwise; units of the 600-unit button).
MENU = [[(176, 173), (176, 227), (424, 227), (424, 173)], [(176, 327), (424, 327), (424, 273), (176, 273)], [(176, 427), (424, 427), (424, 373), (176, 373)]]   # three bars
VIEW = [[(260, 350), (260, 420), (430, 420), (430, 250), (340, 250), (340, 180), (170, 180), (170, 350)],
        [(206, 314), (206, 216), (304, 216), (304, 250), (260, 250), (260, 314)], [(296, 384), (296, 286), (394, 286), (394, 384)]]   # two overlapping outline squares
GUIDE = [[(443, 429), (489, 383), (407, 300), (489, 217), (443, 171), (360, 253), (277, 171), (231, 217), (313, 300), (231, 383), (277, 429), (360, 347)]]   # an X


def restyle_font(otf):
    """The game's External icon font (decoded) with the controller icons of an Xbox pad. Every shape is built from the game's own outlines (the same circle, plates and letters), so the style
    matches; only the labels change. The result is no larger than the stock font: the game sizes its font engine for the stock file."""
    import io
    from fontTools.ttLib import TTFont
    from fontTools.pens.recordingPen import DecomposingRecordingPen, RecordingPen
    from fontTools.pens.t2CharStringPen import T2CharStringPen
    f = TTFont(io.BytesIO(otf)); gs = f.getGlyphSet(); cm = f.getBestCmap()
    top = f['CFF '].cff.topDictIndex[0]; chars = top.CharStrings
    ICONS = {0xE041: 'B', 0xE044: 'L', 0xE045: 'R', 0xE046: 'ZL', 0xE047: 'ZR', 0xE04A: 'Home', 0xE04B: 'Plus', 0xE04C: 'Minus'}
    for cp in ICONS:
        if cp not in cm: raise Error('the font has no icon U+%04X: not the game\'s External font' % cp)

    def contours(name):
        rec = DecomposingRecordingPen(gs); gs[name].draw(rec); cs = []
        for op, args in rec.value:
            if op == 'moveTo': cs.append([(op, args)])
            else: cs[-1].append((op, args))
        return cs
    pts = lambda c: [p for _, a in c for p in a if p is not None]
    def area(c): p = pts(c); return sum(p[i][0] * p[i - 1][1] - p[i - 1][0] * p[i][1] for i in range(len(p))) / 2
    def bbox(cs): p = [q for c in cs for q in pts(c)]; return min(x for x, y in p), min(y for x, y in p), max(x for x, y in p), max(y for x, y in p)
    move = lambda c, dx: [(op, tuple(None if p is None else (p[0] + dx, p[1]) for p in a)) for op, a in c]
    def split(cs): big = max(cs, key=lambda c: abs(area(c))); return big, [c for c in cs if c is not big]   # (the disc or plate, the letter)
    def shape(points): return [('moveTo', (points[0],))] + [('lineTo', (p,)) for p in points[1:]] + [('closePath', ())]

    orig = {cp: contours(cm[cp]) for cp in ICONS}
    width = {cp: gs[cm[cp]].width for cp in ICONS}
    _, Lc = split(orig[0xE044]); _, Rc = split(orig[0xE045]); _, Bc = split(orig[0xE041])
    Lb = bbox(Lc)
    stem, tw, top_y, bot_y = 44, 170, Lb[3], Lb[1]   # a T the width of the game's L stem and the height of its letters
    t = [(0, top_y), (0, top_y - stem), (tw / 2 - stem / 2, top_y - stem), (tw / 2 - stem / 2, bot_y), (tw / 2 + stem / 2, bot_y), (tw / 2 + stem / 2, top_y - stem), (tw, top_y - stem), (tw, top_y)]
    t = [(round(x), round(y)) for x, y in [t[0]] + t[:0:-1]]   # clockwise
    T = [shape(t)]
    letters = {'L': (Lc, Lb), 'R': (Rc, bbox(Rc)), 'B': (Bc, bbox(Bc)), 'T': (T, bbox(T))}
    new = {}

    def label(cp, text):   # the plate, then the letters side by side where the old letter stood
        plate, old = split(orig[cp]); ob = bbox(old); parts = [letters[ch] for ch in text]
        x = (ob[0] + ob[2]) / 2 - (sum(b[2] - b[0] for _, b in parts) + 32 * (len(parts) - 1)) / 2; out = [plate]
        for c, b in parts:
            out += [move(k, x - b[0]) for k in c]; x += (b[2] - b[0]) + 32
        new[cp] = out
    label(0xE044, 'LB'); label(0xE045, 'RB'); label(0xE046, 'LT'); label(0xE047, 'RT')
    for cp, shapes in ((0xE04B, MENU), (0xE04C, VIEW), (0xE04A, GUIDE)): new[cp] = [split(orig[cp])[0]] + [shape(s) for s in shapes]

    private = top.Private
    for cp, cs in new.items():
        pen = T2CharStringPen(None, gs)
        for c in cs:
            rec = RecordingPen(); rec.value = list(c) if c[-1][0] in ('closePath', 'endPath') else list(c) + [('closePath', ())]; rec.replay(pen)
        t2 = pen.getCharString(private=private, globalSubrs=f['CFF '].cff.GlobalSubrs)
        # the charstrings keep the advance as a delta from nominalWidthX (left out at defaultWidthX); the font engine reads it from there, so a bare absolute width makes every icon ~1300 units wide
        if width[cp] != private.defaultWidthX: t2.program.insert(0, width[cp] - private.nominalWidthX)
        chars.charStringsIndex.items[chars.charStrings[cm[cp]]] = t2
    if 'DSIG' in f: del f['DSIG']
    f['name'].names = [r for r in f['name'].names if r.nameID in (1, 2, 4, 6)]   # the strings make room for the new outlines
    out = io.BytesIO(); f.save(out)
    if len(out.getvalue()) > len(otf): raise Error(f'the restyled font is {len(out.getvalue())} bytes, larger than the game\'s ({len(otf)}): its font engine crashes on a bigger one')
    return out.getvalue()


# ---- the UI layouts ----

# PaSystemController_00 (System > Basic Controls): the A / B and X / Y placement floats (record + 0x20) are swapped
DIAGRAM_FIELD = 0x20
SCALE_X, ROTATION = 0x10, 0x18   # a pane record's fields: scale X, rotation (radians); +0x14 scale Y, +0x1c / +0x20 the translation
GROUP = 'N_MainButton_00'
LETTER = re.compile(r'N_Btn[ABXYL]_\d\d')   # the letter panes of the prompt, one per state and the L button's
MARKER = re.compile(r'P_[ABXY]_\d\d')       # the faint badges' letters, three under each state


def pane_table(d, base, end):
    """[(pane name, absolute record offset)] of one compiled .buil layout (BFFH): the pane names are pool strings, listed by a table that RootPane starts and a table of the records' offsets before it"""
    root = d.find(b'RootPane', base, end)
    if root < 0: return []
    tab = d.find(struct.pack('<Q', root - base), base, end)
    starts_a_name = lambda p: p < len(d) and (65 <= d[p] <= 90 or d[p] == 95)   # pane names begin with a capital or an underscore
    while tab - 8 >= base and starts_a_name(base + struct.unpack_from('<Q', d, tab - 8)[0]): tab -= 8
    n = 0
    while True:
        v = struct.unpack_from('<Q', d, tab + n * 8)[0]
        if 0 < v < (1 << 24) and starts_a_name(base + v) and d[base + v + 1] != 0: n += 1
        else: break
    names = []
    for i in range(n):
        p = base + struct.unpack_from('<Q', d, tab + i * 8)[0]; names.append(d[p:d.index(b'\0', p)].decode('utf-8', 'replace'))
    records = [base + struct.unpack_from('<Q', d, tab - n * 8 + i * 8)[0] for i in range(n)]
    return list(zip(names, records))


def patch_layout(blarc):
    """The UI layout archive with the Xbox diamond: the controller diagram's buttons swapped, and the action prompt's ring reflected. Every copy of both layouts (one per language) is patched"""
    d = bytearray(blarc); copies = {}
    for name, s, e in sarc(d): copies.setdefault(name, []).append((s, e))
    for need in ('PaSystemController_00.buil', 'DoCommand_00.buil'):
        if not copies.get(need): raise Error(f'the layout archive has no {need}')
    for base, end in copies['PaSystemController_00.buil']:
        rec = {n: r for n, r in pane_table(d, base, end) if re.fullmatch(r'N_Btn[ABXY]_00', n)}
        if sorted(rec) != ['N_BtnA_00', 'N_BtnB_00', 'N_BtnX_00', 'N_BtnY_00']: raise Error(f'PaSystemController_00.buil at {base:#x}: the four button panes are {sorted(rec)}')
        cur = {n: struct.unpack_from('<f', d, r + DIAGRAM_FIELD)[0] for n, r in rec.items()}
        if len({round(v, 1) for v in cur.values()}) != 4: raise Error(f'the four diagram fields are not distinct at {base:#x}: {cur}')
        for a, b in (('N_BtnA_00', 'N_BtnB_00'), ('N_BtnX_00', 'N_BtnY_00')):
            struct.pack_into('<f', d, rec[a] + DIAGRAM_FIELD, cur[b]); struct.pack_into('<f', d, rec[b] + DIAGRAM_FIELD, cur[a])
    for base, end in copies['DoCommand_00.buil']:
        panes = pane_table(d, base, end)
        groups = [r for n, r in panes if n == GROUP]; letters = [r for n, r in panes if LETTER.fullmatch(n)]; markers = [r for n, r in panes if MARKER.fullmatch(n)]
        if (len(groups), len(letters), len(markers)) != (1, 5, 12): raise Error(f'DoCommand_00.buil at {base:#x}: {len(groups)} group, {len(letters)} letter and {len(markers)} marker panes, not 1, 5 and 12')
        for rec in groups + letters + markers:
            if struct.unpack_from('<f', d, rec + SCALE_X)[0] != 1.0 or struct.unpack_from('<f', d, rec + ROTATION)[0] != 0.0: raise Error(f'a prompt pane at {rec:#x} is not stock: already patched?')
            struct.pack_into('<f', d, rec + SCALE_X, -1.0); struct.pack_into('<f', d, rec + ROTATION, math.pi / 2)
    return bytes(d)


# ---- the overlay ----

def build(image, out):
    """Write the overlay folder out for the RomFS image. Returns {RomFS path: size written}"""
    rom, out, sizes = Rom(image), Path(out), {}
    for path, make in ((FONT, lambda raw: bfotf_encode(restyle_font(bfotf_decode(raw)))), (LAYOUT, patch_layout)):
        data, did = rom.unzs(rom.read(path))
        dst = out / path; dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(rom.zs(make(data), did)); sizes[path] = dst.stat().st_size
    return sizes


if __name__ == '__main__':
    if len(sys.argv) != 3: sys.exit(__doc__ if __doc__ else 'usage: xbox_prompts.py <RomFS image> <out folder>')
    try: sizes = build(*sys.argv[1:3])
    except Error as e: sys.exit(f'xbox_prompts: {e}')
    for p, n in sizes.items(): print(f'{p}: {n:,} bytes')
