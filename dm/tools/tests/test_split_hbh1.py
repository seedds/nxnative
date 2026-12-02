"""Synthetic HBH1 stage files, including headerless NVN compute code."""
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

from dm.tools.tests.test_cpk_offsets import cpk, cpk_file

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
_previous = os.environ.get('DM_GAME')
os.environ['DM_GAME'] = '010015100B514000'
import shader_split as ss
if _previous is None:
    del os.environ['DM_GAME']
else:
    os.environ['DM_GAME'] = _previous


def stage_file(stage):
    code = bytearray(0x100)
    ctl = bytearray(0x850)
    ctl[:4] = ss.CTL_MAGIC
    struct.pack_into('<I', ctl, 0x20, len(ctl))
    struct.pack_into('<I', ctl, 0x704, len(code))
    if stage == 'cs':
        struct.pack_into('<3I', ctl, 0x748, 32, 1, 1)
    else:
        code[:4] = ss.GFX_MAGIC
        struct.pack_into('<I', code, 0x30, {'vs': 0x461, 'ps': 0x1462, 'gs': 0x1061}[stage])
        if stage == 'ps':
            code[0x48] = 1

    nxgl = 0xa0
    code_at = 0x20
    ctl_at = code_at + len(code)
    block_end = ctl_at + len(ctl) + 8
    data = bytearray(nxgl + block_end + 0x10)
    data[:4] = b'HBH1'
    struct.pack_into('<2I', data, 0x24, nxgl, block_end)
    struct.pack_into('<4s5I', data, nxgl, b'NXGL', 1, code_at, len(code), ctl_at, len(ctl))
    data[nxgl + code_at:nxgl + ctl_at] = code
    data[nxgl + ctl_at:nxgl + ctl_at + len(ctl)] = ctl
    return data, bytes(ctl), bytes(code)


class Hbh1(unittest.TestCase):
    def test_loose_and_nested_stages(self):
        keys = {}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, 'shader')
            archive = Path(tmp, 'data.cpk')
            for stage in ('vs', 'ps', 'gs', 'cs'):
                with self.subTest(stage=stage):
                    data, ctl, code = stage_file(stage)
                    path.write_bytes(data)
                    _, loose, pairs, _ = ss.scan_file_in((str(path), path.name))
                    archive.write_bytes(cpk_file({'shader': bytes(data)}, toc_at_end=False))
                    _, nested, _, _ = ss.scan_file_in((str(archive), archive.name, tuple(cpk.files(archive))))
                    key = ss.skey(ctl, code)
                    self.assertEqual(loose, {key: ('/shader#HBH1@0xa0', stage, ctl, code)})
                    self.assertEqual(nested, {key: ('/data.cpk/d/shader#HBH1@0xa0', stage, ctl, code)})
                    self.assertEqual(pairs, set())
                    keys.update(loose)
        vertex, pixel, _, _ = keys
        self.assertEqual(ss.separable_pairs(keys), ({(vertex, pixel)}, [pixel]))

    def test_rejects_invalid_ranges_and_headers(self):
        data, _, _ = stage_file('ps')
        for offset, value in ((0x24, 0x3f), (0x28, len(data)), (0xa0, 0), (0xa4, 2),
                              (0xa8, 0x18), (0xac, 0x110), (0xb0, 0x100), (0xb4, 0x750),
                              (0xc0, 0), (0x1c0, 0), (0x1c0 + 0x704, 0x108)):
            with self.subTest(offset=offset, value=value):
                bad = bytearray(data)
                struct.pack_into('<I', bad, offset, value)
                with self.assertRaisesRegex(SystemExit, r'\[RED\].*HBH1'):
                    ss.scan_blob(bytes(bad), '/shader', [])
        with self.assertRaisesRegex(SystemExit, r'\[RED\].*HBH1'):
            ss.scan_blob(bytes(data[:0xb0]), '/shader', [])

    def test_rejects_truncated_graphics_header_before_pairing(self):
        data, _, _ = stage_file('ps')
        struct.pack_into('<I', data, 0xac, 0x34)
        struct.pack_into('<I', data, 0x1c0 + 0x704, 0x34)
        with self.assertRaisesRegex(SystemExit, 'truncated graphics code header'):
            ss.scan_blob(bytes(data), '/shader', [])
