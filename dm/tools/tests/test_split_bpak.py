"""Exercise Jade's compressed shader members through the normal scanner."""
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

import lz4.block

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'dm/gfx/tools'))
with patch.dict(os.environ, DM_GAME='010015100B514000'):
    import shader_split as ss


def shader(stage):
    stage_id, sph_type = {'vs': (0, 1), 'ps': (1, 5), 'cs': (5, 0)}[stage]
    control, code = bytearray(0x880), bytearray(0x100)
    control[:4] = ss.CTL_MAGIC
    struct.pack_into('<I', control, 0x20, len(control))
    struct.pack_into('<I', control, 0x704, len(code))
    code[:4] = ss.CS_MAGIC if stage == 'cs' else ss.GFX_MAGIC
    struct.pack_into('<I', code, 0x30, sph_type << 10 | 1)
    if stage == 'ps':
        code[0x48] = 2
    header = struct.pack('<4I', stage_id, len(control), len(code), 0)
    return header + code + control, ss.skey(control, code)


def bpak(members):
    payload, index = bytearray(), bytearray()
    for name, data in members:
        stored = lz4.block.compress(data, store_size=False)
        index += struct.pack('<BI', 0, len(name)) + name
        index += struct.pack('<2I8xQ', len(data), len(stored), len(payload))
        payload += stored
    return b'BPAK' + struct.pack('<5I', 1, 2, 1, len(members), len(index)) + payload + index


class BpakTests(unittest.TestCase):
    def scan(self, data):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / 'archive.pak'
            path.write_bytes(data)
            return ss.scan_file_in((str(path), path.name))[1]

    def test_preserves_shader_keys_and_stages(self):
        vertex, vs = shader('vs')
        pixel, ps = shader('ps')
        compute, cs = shader('cs')
        keys = self.scan(bpak([(b'vertex.sbc', vertex), (b'pixel.sbc', pixel), (b'compute.sbc', compute)]))
        self.assertEqual({key: record[1] for key, record in keys.items()}, {vs: 'vs', ps: 'ps', cs: 'cs'})
        self.assertTrue(keys[vs][0].endswith('#BPAK@vertex.sbc'))
        self.assertEqual(ss.separable_pairs(keys), ({(vs, ps)}, [ps]))

    def test_member_cannot_point_into_index(self):
        vertex, _ = shader('vs')
        data = bytearray(bpak([(b'vertex.sbc', vertex)]))
        struct.pack_into('<Q', data, len(data) - 8, len(data) - 24)
        with self.assertRaisesRegex(SystemExit, 'invalid BPAK shader member range'):
            self.scan(data)

    def test_sbc_sections_must_fit_member(self):
        vertex, _ = shader('vs')
        with self.assertRaisesRegex(SystemExit, 'invalid SBC member length'):
            self.scan(bpak([(b'vertex.sbc', vertex[:-1])]))
