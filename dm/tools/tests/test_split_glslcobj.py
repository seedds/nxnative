"""Exercise the loose GLSLCOBJ reader with a synthetic paired program."""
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


def program():
    name = b'Example\0'
    data = bytearray(struct.pack('<IIQQ', 2, len(name), 0, 0) + name)
    sections = {}
    for stage_id, stage, sph in ((1, 'ps', 0x1462), (0, 'vs', 0x461)):
        code = bytearray(0x100)
        code[:4] = ss.GFX_MAGIC
        struct.pack_into('<I', code, 0x30, sph)
        if stage == 'ps':
            code[0x48] = 1
        ctl = bytearray(0x850)
        ctl[:4] = ss.CTL_MAGIC
        struct.pack_into('<I', ctl, 0x20, len(ctl))
        struct.pack_into('<I', ctl, 0x704, len(code))
        start = len(data)
        struct.pack_into('<Q', data, 8 + (1 - stage_id) * 8, start)
        data.extend(struct.pack('<4I', stage_id, len(code), len(ctl), start + 16 + len(code)))
        data.extend(code + ctl)
        sections[stage] = (bytes(ctl), bytes(code))
    return data, sections


class GlslcobjTest(unittest.TestCase):
    def test_loose_file_keeps_the_pair_and_shader_bytes(self):
        data, sections = program()
        keys = {stage: ss.skey(*parts) for stage, parts in sections.items()}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'Example.glslcobj'
            path.write_bytes(data)
            _, shaders, pairs, _ = ss.scan_file_in((str(path), path.name))
        self.assertEqual(shaders, {keys[stage]: ('/Example.glslcobj#var', stage, *parts)
                                   for stage, parts in sections.items()})
        self.assertEqual(pairs, {(keys['vs'], keys['ps'])})

    def test_rejects_stage_bounds_and_stage_id_mismatch(self):
        data, _ = program()
        first, second = struct.unpack_from('<QQ', data, 8)
        for offset, value, error in ((first + 12, second, 'stage bounds'),
                                     (first, 0, 'invalid GLSLCOBJ stage at')):
            with self.subTest(error=error):
                bad = bytearray(data)
                struct.pack_into('<I', bad, offset, value)
                with self.assertRaisesRegex(SystemExit, error):
                    ss.glslcobj_shaders(bytes(bad), '/Example.glslcobj')
