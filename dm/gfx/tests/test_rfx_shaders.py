"""Alan Wake Remastered's RFX v9 shader containers read by the split, with hand-built containers and no game data."""
import hashlib
import os
import struct
import tempfile
import unittest

from dm.gfx.tests.test_d11_pack import split


CTL, GFX, CS = split.CTL_MAGIC, split.GFX_MAGIC, split.CS_MAGIC


def pair(stage, salt=0, ncode=0x100):
    """a (control section, code area) pair as one RFX record stores it: 0x880 control bytes with the code length at +0x704, the code with its header magic
    (0x12345678 graphics, its stage in the SPH word at +0x30; 0x12345679 compute)"""
    ctl, code = bytearray(0x880), bytearray(ncode)
    ctl[:4] = CTL
    struct.pack_into('<I', ctl, 0x20, len(ctl))
    struct.pack_into('<I', ctl, 0x704, len(code))
    code[:4] = CS if stage == 'cs' else GFX
    if stage != 'cs': struct.pack_into('<I', code, 0x30, (split.STAGES.index(stage) + 1) << 10 | 1)
    struct.pack_into('<Q', code, len(code) - 16, 0xf00 + salt)
    return bytes(ctl), bytes(code)


def container(pairs, name=b'Salt.rfx'):
    """an RFX v9 file: 'RFX ', u32 version 9, u32, u32 name length, the name, then each record's metadata, code area and control section.
    → (the bytes, [(the code area's offset, stage, ctl, code)])"""
    d = bytearray(b'RFX ' + struct.pack('<3I', 9, len(pairs), len(name)) + name)
    rows = []
    for ctl, code in pairs:
        d += struct.pack('<I', 4) + b'meta'   # the record's own metadata, which no reader reads
        at = len(d)
        d += code + ctl
        rows.append((at, 'cs' if code[:4] == CS else split.sph_stage(code), ctl, code))
    return bytes(d), rows


def coincidence(d, at):
    """a 0x98761234 in metadata at d[at:] that links to no code: a 0x880 control length and a 0x100 code length whose start is not a code magic"""
    d = bytearray(d)
    d[at:at + 4] = CTL
    d[at + 4:at + 0x880] = bytes(0x87c)
    d[at - 0x100:at] = bytes(0x100)
    struct.pack_into('<I', d, at + 0x20, 0x880)
    struct.pack_into('<I', d, at + 0x704, 0x100)
    return bytes(d)


def stub(name=b'CopyVideoMemory.rfx'):
    """the 43-byte .shaderbin with no program (CopyVideoMemory.shaderbin): header, name, eight bytes"""
    return b'RFX ' + struct.pack('<3I', 9, 1, len(name)) + name + bytes(8)


class RFXShaderTests(unittest.TestCase):
    def test_reads_stored_graphics_and_compute_pairs(self):
        data, rows = container([pair('ps', 1), pair('cs', 2, 0x80)])
        label = '/shaders/build/switch/Salt.shaderbin'
        expected = [(f'{label}#RFX@{at:#x}', stage, ctl, code) for at, stage, ctl, code in rows]
        found, pairs = split.rfx_shaders(data, label)
        self.assertEqual(found, expected)
        self.assertEqual(pairs, set())               # a pixel record with no vertex before it makes none
        self.assertEqual([row[1] for row in expected], ['ps', 'cs'])
        self.assertEqual(set(split.uniq_keys(expected)), {hashlib.sha256(ctl + code).hexdigest()[:16] for _, _, ctl, code in rows})

    def test_skips_a_marker_coincidence_in_metadata(self):
        data, rows = container([pair('vs', 3), pair('cs', 4, 0x80)])
        at = len(data) + 0x100                      # the coincidence's control section sits after both records, in the file's metadata
        data = coincidence(data, at)
        label = '/shaders/build/switch/Coincidence.shaderbin'
        found, _ = split.rfx_shaders(data, label)
        self.assertEqual([(where, stage) for where, stage, _, _ in found],
                         [(f'{label}#RFX@{at_:#x}', stage) for at_, stage, _, _ in rows])

    def test_each_pass_pairs_its_vertex_with_the_pixel_after_it(self):
        data, rows = container([pair('vs', 8), pair('ps', 9), pair('vs', 10), pair('ps', 11)])
        label = '/shaders/build/switch/Pass.shaderbin'
        _, pairs = split.rfx_shaders(data, label)
        self.assertEqual(pairs, {(split.skey(rows[0][2], rows[0][3]), split.skey(rows[1][2], rows[1][3])),
                                  (split.skey(rows[2][2], rows[2][3]), split.skey(rows[3][2], rows[3][3]))})

    def test_a_lone_vertex_has_no_pair(self):
        data, _ = container([pair('vs', 12)])
        self.assertEqual(split.rfx_shaders(data, '/shaders/build/switch/Lone.shaderbin')[1], set())

    def test_a_compute_record_breaks_the_chain(self):
        label = '/shaders/build/switch/Compute.shaderbin'
        # vs, cs, ps: the compute record clears the pending vertex, so the pixel makes no pair
        data, rows = container([pair('vs', 13), pair('cs', 14, 0x80), pair('ps', 15)])
        self.assertEqual(split.rfx_shaders(data, label)[1], set())
        # vs, ps, cs, vs, ps: the cs between the two passes pairs no vertex with a pixel; each pass keeps its own pair
        data, rows = container([pair('vs', 16), pair('ps', 17), pair('cs', 18, 0x80), pair('vs', 19), pair('ps', 20)])
        _, pairs = split.rfx_shaders(data, label)
        self.assertNotIn(split.skey(rows[2][2], rows[2][3]), {a for a, _ in pairs})
        self.assertEqual(pairs, {(split.skey(rows[i][2], rows[i][3]), split.skey(rows[i + 1][2], rows[i + 1][3])) for i in (0, 3)})

    def test_reports_a_linked_control_section_with_no_stage(self):
        data, rows = container([pair('ps', 5), pair('cs', 6, 0x80)])
        data = bytearray(data)
        struct.pack_into('<I', data, rows[0][0] + 0x30, 0xf << 10 | 1)   # an SPH stage no NVN stage has
        with self.assertRaisesRegex(SystemExit, 'no stage in its code area'):
            split.rfx_shaders(bytes(data), '/shaders/build/switch/Stage.shaderbin')

    def test_a_file_with_no_program_is_empty(self):
        data = stub()
        self.assertEqual(len(data), 43)
        self.assertEqual(split.rfx_shaders(data, '/shaders/build/switch/CopyVideoMemory.shaderbin'), ([], set()))

    def test_scan_file_in_dispatches_on_the_magic(self):
        data, rows = container([pair('ps', 7)])
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'Salt.shaderbin')
            with open(path, 'wb') as f: f.write(data)
            rel, keys, pairs, trees = split.scan_file_in((path, 'shaders/build/switch/Salt.shaderbin'))
        at, stage, ctl, code = rows[0]
        self.assertEqual(keys, {hashlib.sha256(ctl + code).hexdigest()[:16]: (f'/shaders/build/switch/Salt.shaderbin#RFX@{at:#x}', stage, ctl, code)})
        self.assertEqual((pairs, trees), (set(), {}))

    def test_scan_file_in_returns_the_pass_pairs(self):
        data, rows = container([pair('vs', 21), pair('ps', 22)])
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'Pair.shaderbin')
            with open(path, 'wb') as f: f.write(data)
            rel, keys, pairs, trees = split.scan_file_in((path, 'shaders/build/switch/Pair.shaderbin'))
        self.assertEqual(pairs, {(split.skey(rows[0][2], rows[0][3]), split.skey(rows[1][2], rows[1][3]))})
        self.assertEqual(trees, {})


if __name__ == '__main__':
    unittest.main()
