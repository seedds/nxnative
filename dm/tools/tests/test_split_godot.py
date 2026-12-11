"""Exercise the PCK v3 reader with synthetic NVN specializations."""
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
with patch.dict(os.environ, {'DM_GAME': '010015100B514000'}):
    import shader_split as ss


def shader_record(specialization, sph):
    header = bytearray(0x50)
    header[:4] = ss.GLSLC_MAGIC
    ctl = bytearray(0x880)
    ctl[:4] = ss.CTL_MAGIC
    struct.pack_into('<I', ctl, 0x20, len(ctl))
    code = bytearray(0x100)
    code[:4] = ss.GFX_MAGIC
    struct.pack_into('<I', code, 0x30, sph)
    struct.pack_into('<I', code, 0x38, specialization)
    struct.pack_into('<I', ctl, 0x704, len(code))
    struct.pack_into('<I', header, 0x44, len(header) + len(ctl) + len(code))
    data = header + ctl + code
    stored = ss.zstd_mod().compress(data)
    record = struct.pack('<4I', specialization, len(stored), 1, len(data)) + stored
    return record + bytes(-len(record) % 4), ss.skey(ctl, code)


def shader_pack():
    vs1, v1 = shader_record(1, 0x461)
    vs2, v2 = shader_record(2, 0x461)
    ps1, p1 = shader_record(1, 0x1462)
    ps2, p2 = shader_record(2, 0x1462)
    variant = ss.GODOT_NVN_VARIANT + vs1 + vs2 + ps2 + ps1
    cache = struct.pack('<4s4I', b'GDSC', 4, 2, 0, len(variant)) + variant
    base = 112
    header = struct.pack('<4s5I2Q', b'GDPC', 3, 4, 6, 2, 2, base, base + len(cache))
    name = b'.godot/shader_cache/example.nvn.cache\0'
    index = struct.pack('<2I', 1, len(name)) + name + struct.pack('<QQ16xI', 0, len(cache), 0)
    return header.ljust(base, b'\0') + cache + index, {(v1, p1), (v2, p2)}


class GodotShaderPackTest(unittest.TestCase):
    def test_split_pairs_specializations_by_key(self):
        data, expected_pairs = shader_pack()
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'game.pck'
            path.write_bytes(data)
            _, shaders, pairs, _ = ss.scan_file_in((str(path), path.name))
        self.assertEqual(set(shaders), {key for pair in expected_pairs for key in pair})
        self.assertEqual(pairs, expected_pairs)

    def test_index_rejects_member_overlapping_directory(self):
        data, _ = shader_pack()
        broken = bytearray(data)
        struct.pack_into('<Q', broken, len(broken) - 28, len(broken))
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'game.pck'
            path.write_bytes(broken)
            with self.assertRaisesRegex(SystemExit, 'invalid Godot PCK shader cache member'):
                ss.godot_pck_shaders(str(path), path.name)
