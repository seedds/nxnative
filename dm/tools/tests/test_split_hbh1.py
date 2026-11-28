"""shader_split: Level-5's HBH1 shader containers (Yo-kai Watch 4++). One stage per file, its code area and control section in the file's NXGL section; read loose and as an
archive member, paired with the single-stage cover; a damaged file is named by its layout. Synthetic bytes only."""
import contextlib
import io
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'fuzz'))
import fuzz_shader_split as fz

ss = fz.ss

GS = fz.stage(0x1061)   # SPH word 0: stage 4 (geometry) in bits 10..13


def compute():
    """A compute stage as HBH1 holds it: code with no header (instructions from +0), and the thread group in the control section at +0x748"""
    code = bytes.fromhex('0f00000000000000') * 8
    ctl = bytearray(fz.VS[0]); struct.pack_into('<I', ctl, 0x704, len(code)); struct.pack_into('<3I', ctl, 0x748, 8, 8, 1)
    return bytes(ctl), code


def hbh1(stage, pad=0):
    """An HBH1 file: 'HBH1', six (offset, length) section pairs from +4, zeros to 0x40; four metadata sections, the NXGL section (the fifth pair), a string section.
    NXGL: magic, version 1, code offset 0x20, code length, control offset, control length, 8 zero bytes, the code area, the control section, pad bytes"""
    ctl, code = stage
    nxgl = b'NXGL' + struct.pack('<5I', 1, 0x20, len(code), 0x20 + len(code), len(ctl)) + bytes(8) + code + ctl + bytes(pad)
    parts = [b'attr' * 4, b'resource' * 3, b'member' * 2, b'misc', nxgl, b'vs_main\0']
    d = bytearray(0x40); d[:4] = ss.HBH1
    for i, part in enumerate(parts):
        struct.pack_into('<II', d, 4 + 8 * i, len(d), len(part)); d += part
    return bytes(d)


NXGL_AT = struct.unpack_from('<I', hbh1(fz.VS), 0x24)[0]   # where the fixtures' NXGL section starts


class Hbh1(unittest.TestCase):
    def scan(self, data, name='shader/x.vsb'):
        with tempfile.TemporaryDirectory() as t, contextlib.redirect_stdout(io.StringIO()) as log:
            path = Path(t) / Path(name).name; path.write_bytes(data)
            result = ss.scan_file((str(path), name))
        return result, log.getvalue()

    def test_each_stage_is_read(self):
        for st, stage in (('vs', fz.VS), ('ps', fz.PS), ('gs', GS), ('cs', compute())):
            for pad in (0, 0x18):   # the section may run past the control section
                with self.subTest(stage=st, pad=pad):
                    found = ss.hbh1_shaders(hbh1(stage, pad), '/shader/x')
                    self.assertEqual(found, [(f'/shader/x#HBH1@{NXGL_AT:#x}', st, *stage)])
                    self.assertIsNone(ss.check('/shader/x', st, *stage))

    def test_loose_file_passes_the_prefilter(self):
        (rel, keys, pairs, extra), log = self.scan(hbh1(compute()), 'shader/cs_blur.csb')
        self.assertEqual((log, rel, pairs, extra), ('', 'shader/cs_blur.csb', set(), {}))
        self.assertEqual([(v[0], v[1]) for v in keys.values()], [(f'/shader/cs_blur.csb#HBH1@{NXGL_AT:#x}', 'cs')])
        self.assertEqual(list(keys), [ss.skey(*compute())])

    def test_archive_member_is_read(self):
        found = []
        ss.scan_blob(hbh1(fz.PS), '/shader/shader.cpk/x.fsb', found)
        self.assertEqual([(w, st) for w, st, _, _ in found], [(f'/shader/shader.cpk/x.fsb#HBH1@{NXGL_AT:#x}', 'ps')])

    def test_stages_pair_through_the_cover(self):
        code = bytearray(fz.PS[1]); struct.pack_into('<I', code, 0x48, 1)   # SPH word 6: the pixel shader reads generic location 0
        ps = (fz.PS[0], bytes(code))
        found = ss.hbh1_shaders(hbh1(fz.VS), '/shader/x.vsb') + ss.hbh1_shaders(hbh1(ps), '/shader/y.fsb')
        keys = ss.uniq_keys(found)
        self.assertEqual(ss.var_pairs(found), set())   # a file is one stage: no pair inside it
        self.assertEqual(ss.separable_pairs(keys), ({(ss.skey(*fz.VS), ss.skey(*ps))}, [ss.skey(*ps)]))

    def test_file_without_an_nvn_section_holds_nothing(self):
        d = bytearray(hbh1(fz.VS)); struct.pack_into('<II', d, 0x24, 0, 0)
        self.assertEqual(ss.hbh1_shaders(bytes(d), '/shader/x.vsb'), [])
        (_, keys, pairs, extra), log = self.scan(bytes(d))
        self.assertEqual((keys, pairs, extra, log), ({}, set(), {}, ''))

    def test_damage_is_named(self):
        good = hbh1(fz.VS); n = NXGL_AT
        def patched(at, value):
            d = bytearray(good); struct.pack_into('<I', d, at, value); return bytes(d)
        cases = (('cut header', good[:0x30], 'section table'), ('section outside the file', patched(0x28, len(good)), 'NXGL section'),
                 ('section magic', patched(n, 0), 'does not start with NXGL'), ('version', patched(n + 4, 2), 'NXGL version 2'),
                 ('cut section header', patched(0x28, 0x10), 'NXGL header'), ('code in the header', patched(n + 8, 0x10), 'overlap'),
                 ('control inside the code', patched(n + 0x10, 0x20), 'overlap'), ('code length', patched(n + 0xc, 0x7fffffff), 'overlap'),
                 ('control length', patched(n + 0x14, 0x7fffffff), 'NXGL control section'), ('cut file', good[:n + 0x40], 'NXGL section'),
                 ('control magic', patched(n + 0x20 + len(fz.VS[1]), 0), 'bad control section'),
                 ('code length the control names', patched(n + 0x20 + len(fz.VS[1]) + 0x704, 1), 'code area length'),
                 ('code header', patched(n + 0x20, 0), 'unknown shader stage'))
        for label, data, why in cases:
            with self.subTest(damage=label):
                with self.assertRaisesRegex(SystemExit, r'^\[RED\] /shader/x\.vsb HBH1.*' + why): ss.hbh1_shaders(data, '/shader/x.vsb')
                (_, keys, pairs, extra), log = self.scan(data)
                self.assertEqual((keys, pairs), ({}, set()))
                self.assertEqual(extra[0], 'unreadable'); self.assertIn(why, extra[1])
                self.assertTrue(log.startswith('[RED] /shader/x.vsb HBH1'), log)


if __name__ == '__main__': unittest.main()
