"""VPAK and RFX records use unaligned NVN code followed by its control section."""
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
_had = os.environ.get('DM_GAME'); os.environ['DM_GAME'] = '0100199023B2E000'
import shader_split as ss
if _had is None: del os.environ['DM_GAME']
else: os.environ['DM_GAME'] = _had


def record(stage):
    code, ctl = bytearray(0x100), bytearray(0x880)
    code[:4], ctl[:4] = ss.CS_MAGIC if stage == 6 else ss.GFX_MAGIC, ss.CTL_MAGIC
    struct.pack_into('<I', code, 0x30, (stage << 10) | 0x61)
    struct.pack_into('<I', ctl, 0x20, len(ctl))
    struct.pack_into('<I', ctl, 0x704, len(code))
    return struct.pack('<II', len(code), len(ctl)) + code + ctl


class AdjacentPrograms(unittest.TestCase):
    def test_rfx_version_selects_graphics_and_compute_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'effect.shaderbin'
            for version, expected in [(9, ['cs', 'ps', 'vs']), (10, [])]:
                path.write_bytes(b'RFX ' + struct.pack('<I', version) + b'padding' + record(1) + record(5) + record(6))
                _, found, _, extra = ss.scan_file((str(path), path.name))
                self.assertEqual(sorted(r[1] for r in found.values()), expected)
                self.assertEqual(extra, {})

    def test_file_scanner_reaches_vpak_reader(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'shaders.pak'
            path.write_bytes(b'VPAK\x03\x00\x01\x00' + b'padding' + record(1) + record(5))
            rel, found, pairs, extra = ss.scan_file((str(path), path.name))
        self.assertEqual(rel, 'shaders.pak')
        self.assertEqual(sorted(r[1] for r in found.values()), ['ps', 'vs'])
        self.assertEqual(extra, {})

    def test_unaligned_vertex_and_pixel_records(self):
        out = []
        ss.scan_blob(b'VPAK\x03\x00\x01\x00' + b'padding' + record(1) + record(5), '/shaders.pak', out)
        self.assertEqual([stage for _, stage, _, _ in out], ['vs', 'ps'])
        self.assertTrue(all(ss.check(where, stage, ctl, code) is None for where, stage, ctl, code in out))

    def test_truncated_record_is_not_accepted(self):
        out = []
        ss.scan_blob(b'VPAK\x03\x00\x01\x00' + record(1)[:-1], '/truncated.pak', out)
        self.assertEqual(out, [])

    def test_unknown_version_is_not_assumed(self):
        out = []
        ss.scan_blob(b'VPAK\x04\x00\x01\x00' + record(1), '/future.pak', out)
        self.assertEqual(out, [])

    def test_unaligned_embedded_records_in_main_found_by_raw_shaders(self):
        hdr = bytearray(0x40)
        struct.pack_into('<I', hdr, 4, 0x20)
        hdr[0x20:0x24] = b'MOD0'
        struct.pack_into('<i', hdr, 0x24, 0x1c)
        blob = bytes(hdr) + b'unaligned' + record(1) + record(5)
        self.assertEqual([stage for _, stage, _, _ in ss.raw_shaders(blob, 'main')], ['vs', 'ps'])


if __name__ == '__main__':
    unittest.main()
