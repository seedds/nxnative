"""Synthetic Level-5 NNDXDHSC stage files (NVN and NVN2) and CPK nesting."""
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


def stage_file(stage, *, nvn2=False):
    stage_id = {'vs': 1, 'ps': 2, 'gs': 3, 'cs': 6}[stage]
    code = bytearray(0x100)
    if nvn2:
        ctl = bytearray(0xe0)
        ctl[:4] = ss.CTL_MAGIC
        struct.pack_into('<I', ctl, 4, 0xc9)
        struct.pack_into('<I', ctl, 0x30, len(ctl))
        struct.pack_into('<I', ctl, 0x44, len(code))
        if stage == 'cs':
            ctl[0x56] = 5
        else:
            struct.pack_into('<I', code, 0, {'vs': 0x461, 'ps': 0x1462, 'gs': 0x1061}[stage])
            if stage == 'ps':
                code[0x18] = 1
    else:
        ctl = bytearray(0x880)
        ctl[:4] = ss.CTL_MAGIC
        struct.pack_into('<I', ctl, 4, 1)
        struct.pack_into('<I', ctl, 0x20, len(ctl))
        struct.pack_into('<I', ctl, 0x704, len(code))
        if stage == 'cs':
            code[:4] = ss.CS_MAGIC
            struct.pack_into('<3I', ctl, 0x748, 32, 1, 1)
        else:
            code[:4] = ss.GFX_MAGIC
            struct.pack_into('<I', code, 0x30, {'vs': 0x461, 'ps': 0x1462, 'gs': 0x1061}[stage])
            if stage == 'ps':
                code[0x48] = 1

    code_at = 0x90
    ctl_at = code_at + len(code)
    str_at = ctl_at + len(ctl)
    strings = b'in.var.POSITION\0'
    data = bytearray(str_at + len(strings))
    data[:8] = b'NNDXDHSC'
    struct.pack_into('<2I', data, 8, 1, stage_id)
    struct.pack_into('<6I', data, 0x48, code_at, len(code), ctl_at, len(ctl), str_at, len(strings))
    data[code_at:ctl_at] = code
    data[ctl_at:str_at] = ctl
    data[str_at:] = strings
    return data, bytes(ctl), bytes(code)


class Nndxdhsc(unittest.TestCase):
    def test_loose_and_cpk_stages_nvn_and_nvn2(self):
        for nvn2 in (False, True):
            keys = {}
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp, 'shader.vsb')
                archive = Path(tmp, 'data.cpk')
                for stage in ('vs', 'ps', 'gs', 'cs'):
                    with self.subTest(nvn2=nvn2, stage=stage):
                        data, ctl, code = stage_file(stage, nvn2=nvn2)
                        path.write_bytes(data)
                        _, loose, pairs, _ = ss.scan_file_in((str(path), path.name))
                        archive.write_bytes(cpk_file({'shader.bin': bytes(data)}, toc_at_end=False))
                        _, nested, _, _ = ss.scan_file_in((str(archive), archive.name, tuple(cpk.files(archive))))
                        key = ss.skey(ctl, code)
                        self.assertEqual(loose, {key: ('/shader.vsb#NNDXDHSC', stage, ctl, code)})
                        self.assertEqual(nested, {key: ('/data.cpk/d/shader.bin#NNDXDHSC', stage, ctl, code)})
                        self.assertEqual(pairs, set())
                        keys.update(loose)
            vertex, pixel, _, _ = keys
            self.assertEqual(ss.separable_pairs(keys), ({(vertex, pixel)}, [pixel]))

    def test_rejects_invalid_headers_and_ranges(self):
        data, _, _ = stage_file('ps')
        for offset, value in ((8, 2), (0x0c, 1), (0x48, 0x70), (0x4c, 0), (0x50, 0x90),
                              (0x54, 0), (0x50, len(data)), (0x90, 0), (0x190, 0)):
            with self.subTest(offset=offset, value=value):
                bad = bytearray(data)
                struct.pack_into('<I', bad, offset, value)
                with self.assertRaisesRegex(SystemExit, r'\[RED\].*NNDXDHSC'):
                    ss.scan_blob(bytes(bad), '/shader.fsb', [])
        with self.assertRaisesRegex(SystemExit, r'\[RED\].*NNDXDHSC'):
            ss.scan_blob(bytes(data[:0x60]), '/shader.fsb', [])

    def test_rejects_truncated_graphics_code(self):
        data, _, _ = stage_file('ps')
        struct.pack_into('<I', data, 0x4c, 0x40)
        struct.pack_into('<I', data, 0x190 + 0x704, 0x40)
        with self.assertRaisesRegex(SystemExit, 'truncated graphics code header'):
            ss.scan_blob(bytes(data), '/shader.fsb', [])
