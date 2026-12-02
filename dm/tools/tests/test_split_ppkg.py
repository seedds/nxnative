"""Read KT Engine effects through the normal shader scanner."""
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

import lz4.frame

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'dm/gfx/tools'))
with patch.dict(os.environ, DM_GAME='010015100B514000'):
    import shader_split as ss


def stage_record(stage):
    control, code = bytearray(0x880), bytearray(0x100)
    control[:4] = ss.CTL_MAGIC
    struct.pack_into('<I', control, 0x20, len(control))
    struct.pack_into('<I', control, 0x704, len(code))
    code[:4] = ss.CS_MAGIC if stage == 'cs' else ss.GFX_MAGIC
    if stage != 'cs':
        struct.pack_into('<I', code, 0x30, (ss.STAGES.index(stage) + 1) << 10 | 1)
    if stage == 'ps':
        code[0x48] = 2
    return bytes(control), bytes(code)


def archive(members):
    index_size = sum(84 + len(name) for name, _, _ in members)
    index, payload = bytearray(), bytearray()
    for name, data, codec in members:
        stored = lz4.frame.compress(data) if codec == 2 else data
        offset = 0x30 + index_size + len(payload)
        index += struct.pack('<I', len(name)) + name
        index += struct.pack('<IQQQQI40x', 0, offset, 0, len(stored), len(data), codec)
        payload += b'PKGB' + stored
    return ss.PPKG2 + struct.pack('<II', len(members), index_size) + bytes(0x20) + index + payload


class PpkgTests(unittest.TestCase):
    def scan(self, data):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / 'chunk.pkg'
            path.write_bytes(data)
            return ss.scan_file_in((str(path), path.name))[1]

    def test_extracts_stored_and_lz4_effects_as_separate_stages(self):
        vs, ps, cs = (stage_record(stage) for stage in ('vs', 'ps', 'cs'))
        data = archive([
            (b'IGNORED.PTX', b'non-effect member with an unsupported codec', 42),
            (b'ENGINE\\GRAPHICS.PFX', b'UNDEFINDENDI' + vs[1] + vs[0] + b'reflection' + ps[1] + ps[0], 2),
            (b'ENGINE\\COMPUTE.PFX', b'UNDEFINDENDI' + cs[1] + cs[0], 0),
            (b'EMPTY.PFX', b'UNDEFINDENDI', 0),
        ])
        keys = self.scan(data)
        vs_key, ps_key, cs_key = (ss.skey(*record) for record in (vs, ps, cs))
        self.assertEqual({k: v[1] for k, v in keys.items()}, {vs_key: 'vs', ps_key: 'ps', cs_key: 'cs'})
        self.assertIn('/ENGINE/GRAPHICS.PFX#PFX@', keys[vs_key][0])
        self.assertEqual(ss.separable_pairs(keys), ({(vs_key, ps_key)}, [ps_key]))

    def test_rejects_truncated_members_and_invalid_code_ranges(self):
        control, code = stage_record('vs')
        data = archive([(b'GRAPHICS.PFX', b'UNDEFINDENDI' + code + control, 2)])
        with self.assertRaisesRegex(SystemExit, 'PPKG member exceeds archive bounds'):
            self.scan(data[:-1])
        data = archive([(b'GRAPHICS.PFX', b'UNDEFINDENDI' + control, 0)])
        with self.assertRaisesRegex(SystemExit, 'lie outside'):
            self.scan(data)


if __name__ == '__main__':
    unittest.main()
