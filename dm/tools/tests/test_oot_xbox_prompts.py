"""Ocarina of Time's Xbox button prompts (dm/games/0400486024DEC000/xbox_prompts.py): the font container, the icon font restyle on a synthetic font with the game's icon codepoints,
the layout archive's checks. The game's own files are not in the repository, so the real font and layouts are checked by the build and on a Mac. Needs fonttools, as the build does."""
import importlib.util
import io
import struct
import unittest
from pathlib import Path

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.ttLib import TTFont

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('xbox_prompts', ROOT / 'dm/games/0400486024DEC000/xbox_prompts.py')
assert spec and spec.loader
xp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(xp)

ICONS = (0xE041, 0xE044, 0xE045, 0xE046, 0xE047, 0xE04A, 0xE04B, 0xE04C)


def sarc(files):
    """A SARC archive of {name: bytes}, in the layout xbox_prompts.sarc reads"""
    names = b''.join(n.encode() + b'\0' + b'\0' * (-(len(n) + 1) % 4) for n in files)
    nodes, data, at, noff = b'', b'', 0, 0
    for n, body in files.items():
        data += body + b'\0' * (-len(body) % 4)
        nodes += struct.pack('<IIII', 0, 0x01000000 | (noff // 4), at, at + len(body)); at += len(body) + (-len(body) % 4)
        noff += len(n) + 1 + (-(len(n) + 1) % 4)
    head = 0x20 + len(files) * 16 + 8 + len(names)
    data_off = head + (-head % 4)
    out = b'SARC' + struct.pack('<HHIIHH', 0x14, 0xFEFF, data_off + len(data), data_off, 0x100, 0) + b'SFAT' + struct.pack('<HHI', 0xC, len(files), 0x65)
    return out + nodes + b'SFNT' + struct.pack('<HH', 8, 0) + names + b'\0' * (data_off - head) + data


def cff_font(glyphs, codepoints, padding=0):
    """A CFF font of {glyph name: [contours]} (each a list of points; 600 units wide) with these codepoints. The padding is a long copyright text, which the restyle drops to make room
    for its new outlines, as the game's font has (its name table)"""
    fb = FontBuilder(1000, isTTF=False)
    fb.setupGlyphOrder(list(glyphs)); fb.setupCharacterMap(codepoints)
    strings = {}
    for name, outlines in glyphs.items():
        pen = T2CharStringPen(600, None)
        for pts in outlines:
            pen.moveTo(pts[0])
            for p in pts[1:]: pen.lineTo(p)
            pen.closePath()
        strings[name] = pen.getCharString()
    fb.setupCFF('Test', {'FullName': 'Test'}, strings, {})
    fb.setupHorizontalMetrics({n: (600, 0) for n in glyphs}); fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({'familyName': 'Test', 'styleName': 'Regular', **({'copyright': 'c' * padding} if padding else {})}); fb.setupOS2(); fb.setupPost()
    out = io.BytesIO(); fb.save(out); return out.getvalue()


def icon_font(padding=0):
    """A font with the codepoints the restyle reads: a square (the plate) and a bar (the letter) each"""
    plate, letter, big = [(0, 0), (0, 600), (600, 600), (600, 0)], [(172, 172), (172, 422), (216, 422), (216, 172)], [(150, 150), (150, 450), (250, 450), (250, 150)]
    glyphs = {'.notdef': [plate]} | {'icon%04X' % cp: [plate, big if cp == 0xE041 else letter] for cp in ICONS}
    return cff_font(glyphs, {cp: 'icon%04X' % cp for cp in ICONS}, padding)


def contours(font, cp):
    """How many contours a font's glyph for a codepoint has"""
    cmap = font.getBestCmap() or {}
    pen = DecomposingRecordingPen(font.getGlyphSet()); font.getGlyphSet()[cmap[cp]].draw(pen)
    return sum(1 for op, _ in pen.value if op == 'moveTo')


class BfotfTests(unittest.TestCase):
    def test_the_container_round_trips(self):
        for body in (b'OTTO' + bytes(range(256)) * 3, b'OTTO', b'OTTO\x00\x01'):
            raw = xp.bfotf_encode(body)
            self.assertEqual(len(raw), len(body) + 8)
            self.assertEqual(xp.bfotf_decode(raw), body)
            self.assertNotIn(b'OTTO', raw[8:12])   # the font is not stored in the clear

    def test_a_file_that_is_not_a_bfotf_is_refused(self):
        with self.assertRaisesRegex(xp.Error, 'not a .bfotf'): xp.bfotf_decode(b'OTTO' + b'\0' * 40)
        raw = bytearray(xp.bfotf_encode(b'OTTO' + b'\0' * 40)); raw[7] ^= 1   # the stored length
        with self.assertRaisesRegex(xp.Error, 'length mismatch'): xp.bfotf_decode(bytes(raw))


class FontTests(unittest.TestCase):
    def test_the_shoulder_and_menu_icons_are_restyled_and_the_face_letters_stay(self):
        stock = icon_font(padding=1500)
        new = xp.restyle_font(stock)
        before, after = TTFont(io.BytesIO(stock)), TTFont(io.BytesIO(new))
        for cp in (0xE044, 0xE045, 0xE046, 0xE047): self.assertEqual((contours(before, cp), contours(after, cp)), (2, 3), 'L / R / ZL / ZR: the plate and two letters (LB RB LT RT; one contour each in this font)')
        self.assertEqual((contours(before, 0xE04B), contours(after, 0xE04B)), (2, 4))   # Menu: the disc and three bars
        self.assertEqual((contours(before, 0xE04C), contours(after, 0xE04C)), (2, 4))   # View: the disc and three outline pieces
        self.assertEqual((contours(before, 0xE04A), contours(after, 0xE04A)), (2, 2))   # the Xbox button: the disc and an X
        self.assertEqual(contours(before, 0xE041), contours(after, 0xE041), 'the face letters keep their place')
        self.assertLessEqual(len(new), len(stock), 'never larger than the game\'s font')
        self.assertEqual(after['hmtx'][(after.getBestCmap() or {})[0xE044]][0], 600, 'the advance is kept')

    def test_a_restyle_larger_than_the_games_font_is_refused(self):
        with self.assertRaisesRegex(xp.Error, 'larger than the game'): xp.restyle_font(icon_font())   # no room for the new outlines

    def test_a_font_without_the_icons_is_refused(self):
        font = cff_font({'.notdef': [[(0, 0), (0, 100), (100, 0)]], 'a': [[(0, 0), (0, 100), (100, 0)]]}, {0x61: 'a'})
        with self.assertRaisesRegex(xp.Error, 'External font'): xp.restyle_font(font)


class LayoutTests(unittest.TestCase):
    def test_the_sarc_reader_lists_files_with_their_bytes(self):
        arc = sarc({'A.buil': b'aaaa', 'B.buil': b'bb', 'A.buil ': b'c'})
        got = {(n, arc[s:e]) for n, s, e in xp.sarc(arc)}
        self.assertEqual(got, {('A.buil', b'aaaa'), ('B.buil', b'bb'), ('A.buil ', b'c')})
        with self.assertRaisesRegex(xp.Error, 'not a SARC'): xp.sarc(b'NOPE' + b'\0' * 40)

    def test_an_archive_without_the_layouts_is_refused(self):
        with self.assertRaisesRegex(xp.Error, 'no PaSystemController_00.buil'): xp.patch_layout(sarc({'Other.buil': b'x' * 8}))
        with self.assertRaisesRegex(xp.Error, 'no DoCommand_00.buil'): xp.patch_layout(sarc({'PaSystemController_00.buil': b'x' * 8}))


if __name__ == '__main__':
    unittest.main()
