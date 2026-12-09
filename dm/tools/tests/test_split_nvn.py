"""Loose NVN files with single and paired stages. Synthetic bytes only."""
import contextlib
import io
import struct
import tempfile
import unittest
from pathlib import Path

from dm.tools.tests.test_split_gzip import ss
import dm.tools.fuzz.fuzz_shader_split as fz


def compute_stage():
    """Synthetic NVN compute stage with CS_MAGIC header."""
    code = bytearray(ss.CS_MAGIC + bytes(0xfc)) + bytes.fromhex('0f00000000000000') * 8
    ctl = bytearray(0x880)
    ctl[:4] = ss.CTL_MAGIC
    struct.pack_into('<I', ctl, 0x20, len(ctl))
    struct.pack_into('<I', ctl, 0x704, len(code))
    struct.pack_into('<3I', ctl, 0x748, 8, 8, 1)
    return bytes(ctl), bytes(code)


def pixel_with_input():
    """Pixel stage reading generic input 0 so separable_pairs builds a non-empty cover."""
    ctl, code = fz.PS
    ps_code = bytearray(code)
    ps_code[0x48] = 1
    return ctl, bytes(ps_code)


def nvn_file(ctl, code, co=0x10, pad=0, code_first=False):
    """A .nvn file holding one program: four-word header, control section and code area."""
    if code_first:
        ko = co
        ctl_off = ko + len(code) + pad
        return struct.pack('<4I', len(ctl), ctl_off, len(code), ko) + bytes(ko - 0x10) + code + bytes(pad) + ctl
    ko = co + len(ctl) + pad
    return struct.pack('<4I', len(ctl), co, len(code), ko) + bytes(co - 0x10) + ctl + bytes(pad) + code


def sead_file(vs, ps):
    vs_ctl, vs_code = vs
    ps_ctl, ps_code = ps
    sections = (vs_ctl, ps_ctl + bytes(0x20), vs_code, ps_code)
    data = bytearray(0x10)
    for i, section in enumerate(sections):
        struct.pack_into('<I', data, 4 * i, len(data))
        data.extend(section)
    return data


class LooseNvn(unittest.TestCase):
    def scan(self, data, rel='textured_colored_vs.nvn'):
        with tempfile.TemporaryDirectory() as t, contextlib.redirect_stdout(io.StringIO()) as log:
            path = Path(t) / rel
            path.write_bytes(data)
            result = ss.scan_file((str(path), rel))
        return result, log.getvalue()

    def test_vs_ps_and_cs(self):
        for st, (ctl, code) in (('vs', fz.VS), ('ps', fz.PS), ('cs', compute_stage())):
            with self.subTest(stage=st):
                (rel, keys, pairs, extra), log = self.scan(nvn_file(ctl, code))
                self.assertEqual(log, '')
                self.assertEqual(len(keys), 1)
                (key, (src, stage, got_ctl, got_code)), = keys.items()
                self.assertEqual(key, ss.skey(ctl, code))
                self.assertEqual(src, f'/{rel}#NVN@0x0')
                self.assertEqual(stage, st)
                self.assertEqual(got_ctl, ctl)
                self.assertEqual(got_code, code)
                self.assertEqual(pairs, set())
                self.assertEqual(extra, {})

    def test_offsets_and_code_first(self):
        ctl, code = fz.VS
        for name, blob in (
            ('non_minimal_offsets', nvn_file(ctl, code, co=0x40, pad=0x30)),
            ('code_before_control', nvn_file(ctl, code, co=0x20, pad=0x10, code_first=True)),
        ):
            with self.subTest(layout=name):
                (_, keys, pairs, extra), log = self.scan(blob)
                self.assertEqual(log, '')
                self.assertEqual(len(keys), 1)
                self.assertEqual(pairs, set())
                self.assertEqual(extra, {})

    def test_archive_member_via_scan_blob(self):
        vs = nvn_file(*fz.VS)
        ps = nvn_file(*fz.PS)
        sarc = fz.sarc([(b'textured_vs.nvn', vs), (b'textured_fs.nvn', ps)])
        (_, keys, pairs, extra), log = self.scan(sarc, rel='shaders.sarc')
        self.assertEqual(log, '')
        self.assertEqual(sorted(v[1] for v in keys.values()), ['ps', 'vs'])
        self.assertEqual(pairs, set())
        self.assertEqual(extra, {})

    def test_separable_pairs_cover(self):
        vs_ctl, vs_code = fz.VS
        ps_ctl, ps_code = pixel_with_input()
        (_, vs_keys, _, _), log1 = self.scan(nvn_file(vs_ctl, vs_code), rel='quad_vs.nvn')
        (_, ps_keys, _, _), log2 = self.scan(nvn_file(ps_ctl, ps_code), rel='quad_fs.nvn')
        self.assertEqual(log1, '')
        self.assertEqual(log2, '')
        keys = {**vs_keys, **ps_keys}
        vs_key, ps_key = ss.skey(vs_ctl, vs_code), ss.skey(ps_ctl, ps_code)
        self.assertEqual(ss.separable_pairs(keys), ({(vs_key, ps_key)}, [ps_key]))

    def test_sead_program_keeps_both_stages_and_their_pair(self):
        vs, ps = fz.VS, fz.PS
        data = sead_file(vs, ps)
        expected = {ss.skey(*vs): ('vs', *vs), ss.skey(*ps): ('ps', *ps)}
        pair = {(ss.skey(*vs), ss.skey(*ps))}
        for name, blob in (('primitive.bin', data), ('shaders.sarc', fz.sarc([(b'primitive.bin', data)]))):
            with self.subTest(name=name):
                (_, keys, pairs, _), log = self.scan(blob, rel=name)
                self.assertEqual(log, '')
                self.assertEqual({key: value[1:] for key, value in keys.items()}, expected)
                self.assertEqual(pairs, pair)

    def test_sead_program_rejects_overlaps_truncation_and_wrong_stage(self):
        data = sead_file(fz.VS, fz.PS)
        vc, pc, _, pk = struct.unpack_from('<4I', data)
        for offset, value in ((vc + 0x20, pc - vc + 1), (vc + 0x704, len(data)), (pk + 0x30, 0x461)):
            with self.subTest(offset=offset):
                bad = bytearray(data)
                struct.pack_into('<I', bad, offset, value)
                self.assertEqual(ss.sead_prim_nvn1(bad, 'primitive.bin'), [])
        self.assertEqual(ss.sead_prim_nvn1(data[:-1], 'primitive.bin'), [])

    def test_rejects(self):
        ctl, code = fz.VS
        good = nvn_file(ctl, code)
        code_off = 0x10 + len(ctl)
        # no control magic at the control offset
        bad_ctl_magic = bytearray(good)
        bad_ctl_magic[0x10:0x14] = b'NONE'
        # no code magic at the code offset
        bad_code_magic = bytearray(good)
        bad_code_magic[code_off:code_off + 4] = b'NONE'
        # code offset past EOF
        bad_code_eof = bytearray(good)
        struct.pack_into('<I', bad_code_eof, 0xc, len(good) + 0x10)
        # control offset inside header
        bad_ctl_hdr = bytearray(good)
        struct.pack_into('<I', bad_ctl_hdr, 0x4, 0x8)
        # overlapping control and code spans (control length extends across code)
        bad_overlap = bytearray(good)
        struct.pack_into('<I', bad_overlap, 0x0, len(ctl) + len(code))
        # control +0x704 code length mismatch
        bad_code_len = bytearray(good)
        struct.pack_into('<I', bad_code_len, 0x10 + 0x704, len(code) + 4)
        # shorter than header + magic
        short = b'\x88\x08\0\0'

        cases = (
            ('ctl_magic', bytes(bad_ctl_magic)),
            ('code_magic', bytes(bad_code_magic)),
            ('code_eof', bytes(bad_code_eof)),
            ('ctl_in_header', bytes(bad_ctl_hdr)),
            ('overlap', bytes(bad_overlap)),
            ('ctl_code_len', bytes(bad_code_len)),
            ('short', short),
        )
        for name, data in cases:
            with self.subTest(case=name):
                (_, keys, pairs, _), log = self.scan(data)
                self.assertEqual(log, '')
                self.assertEqual(keys, {})
                self.assertEqual(pairs, set())


if __name__ == '__main__':
    unittest.main()
