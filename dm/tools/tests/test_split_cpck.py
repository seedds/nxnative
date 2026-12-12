"""shader_split: CryEngine's .pak archives (zip members whose local header spells the name with backslashes, local_zip_member) and its CPCK shader caches (.fxcb:
an entry directory at the end, LZSS-compressed entries, one bare GLSLC record each, cpck_shaders). No game files needed."""
import io
import os
import struct
import sys
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
_had = os.environ.get('DM_GAME'); os.environ['DM_GAME'] = '0100199023B2E000'   # shader_split loads a profile at import; other tests expect no default game
import shader_split as ss
if _had is None: del os.environ['DM_GAME']
else: os.environ['DM_GAME'] = _had


def backslash_zip(members, method=zipfile.ZIP_DEFLATED):
    """A zip whose central directory has slashes and whose local headers have backslashes, as CryEngine's resource compiler writes them"""
    b = io.BytesIO()
    with zipfile.ZipFile(b, 'w', method) as z:
        for name, data in members: z.writestr(name, data)
    d = bytearray(b.getvalue())
    with zipfile.ZipFile(io.BytesIO(bytes(d))) as z:
        for i in z.infolist():
            n = struct.unpack_from('<H', d, i.header_offset + 26)[0]
            at = i.header_offset + 30
            d[at:at + n] = d[at:at + n].replace(b'/', b'\\')
    return bytes(d)


def literals(data):
    """CryEngine's LZSS with every item a literal: a 0xff flag byte before each 8"""
    out = bytearray()
    for o in range(0, len(data), 8): out += b'\xff' + data[o:o + 8]
    return bytes(out)


def cpck(entries, packed=True):
    """'CPCK', version 10, the entry count, the directory offset; entries from +0x10 (a compressed one: u32 size, then LZSS), the directory of 12-byte entries at the end"""
    body, dirs = bytearray(), bytearray()
    for h, e in entries:
        off = 16 + len(body)
        blob = struct.pack('<I', len(e)) + literals(e) if packed else e
        body += blob
        dirs += struct.pack('<3I', h, len(blob) | (0x8c << 24 if packed else 0), off)
    return b'CPCK' + struct.pack('<3I', 10, len(entries), 16 + len(body)) + bytes(body) + bytes(dirs)


def record(ncode=0x100, nctl=0x780, lead=b'\x01\x01\0\0' + bytes(0x68)):
    """A bare GLSLC record as the caches hold it: a lead-in, the code area (magic 0x12345678 first), then the control section (0x98761234, its length at +0x20, the code length at +0x704)"""
    code = ss.GFX_MAGIC + bytes(ncode - 4)
    ctl = bytearray(nctl); ctl[:4] = ss.CTL_MAGIC
    struct.pack_into('<I', ctl, 0x20, nctl); struct.pack_into('<I', ctl, 0x704, ncode)
    return lead + code + bytes(ctl), code, bytes(ctl)


class CryLzss(unittest.TestCase):
    def test_literals_and_a_reference(self):
        # 8 literals land at ring 4078..4085; a reference to 4078 of length 3 repeats the first three
        src = b'\xff' + b'ABCDEFGH' + b'\x00' + bytes([4078 & 0xff, (4078 >> 8) << 4 | 0])
        self.assertEqual(ss.cry_lzss(src, 11, 'test'), b'ABCDEFGHABC')

    def test_reference_into_the_unwritten_ring(self):   # Okumura's ring starts filled with spaces: with zeros, Crysis 3 Remastered's colour chart shader had another key
        src = b'\xfd' + b'A' + bytes([0x00, 0x01]) + b'B'   # literal, 4 bytes from the ring's start (spaces), literal
        self.assertEqual(ss.cry_lzss(src, 6, 'test'), b'A    B')

    def test_short_input_is_red(self):
        with self.assertRaises(SystemExit): ss.cry_lzss(literals(b'ABCD'), 8, 'test')


class BackslashZip(unittest.TestCase):
    def test_members_read_from_the_local_header(self):
        for method in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED):
            with self.subTest(method=method):
                data = bytes(range(256)) * 40
                d = backslash_zip([('shadercache/nx/cgpshaders/a@b.fxcb', data), ('config/x.cfg', b'r_x=1')], method)
                with zipfile.ZipFile(io.BytesIO(d)) as z:
                    with self.assertRaises(zipfile.BadZipFile): z.read('config/x.cfg')   # what zipfile alone does
                    self.assertEqual(ss.zip_member(z, 'shadercache/nx/cgpshaders/a@b.fxcb', False), data)
                    self.assertEqual(ss.zip_member(z, 'config/x.cfg', False), b'r_x=1')

    def test_another_name_is_red(self):
        d = bytearray(backslash_zip([('a/b.txt', b'x')]))
        d[30:37] = b'a\\c.txt'
        with zipfile.ZipFile(io.BytesIO(bytes(d))) as z, self.assertRaises(SystemExit): ss.zip_member(z, 'a/b.txt', False)


class Cpck(unittest.TestCase):
    def test_records_are_read(self):
        r1, code1, ctl1 = record()
        r2, code2, ctl2 = record(ncode=0x200)
        for packed in (True, False):
            with self.subTest(packed=packed), patch.object(ss, 'glslc_stage', return_value='ps'), patch.object(ss, 'check', return_value=None):
                out = ss.cpck_shaders(cpck([(0x0a706f21, r1), (0x960e41c0, r2)], packed), 'x.fxcb')
                self.assertEqual([(k, st, bytes(c), bytes(co)) for k, st, c, co in out],
                                 [('x.fxcb#CPCK0a706f21', 'ps', ctl1, code1), ('x.fxcb#CPCK960e41c0', 'ps', ctl2, code2)])

    def test_scan_blob_reads_cpck(self):
        r, _, _ = record()
        out = []
        with patch.object(ss, 'glslc_stage', return_value='vs'), patch.object(ss, 'check', return_value=None):
            ss.scan_blob(cpck([(1, r)]), 'y.fxcb', out)
        self.assertEqual([k for k, *_ in out], ['y.fxcb#CPCK00000001'])

    def test_other_cpck_files_have_no_shaders(self):
        # the caches' lookupdata.bin also starts with 'CPCK' and version 10, with no directory at its end
        self.assertEqual(ss.cpck_shaders(b'CPCK' + struct.pack('<I', 10) + b'0.1 0.1 ' * 8, 'lookupdata.bin'), [])
        self.assertEqual(ss.cpck_shaders(b'CPCK' + struct.pack('<3I', 11, 0, 16), 'v11'), [])

    def test_entry_past_the_directory_is_red(self):
        d = bytearray(cpck([(1, record()[0])]))
        struct.pack_into('<I', d, len(d) - 4, len(d))   # the entry's offset past the directory
        with self.assertRaises(SystemExit): ss.cpck_shaders(bytes(d), 'bad.fxcb')


if __name__ == '__main__':
    unittest.main()
