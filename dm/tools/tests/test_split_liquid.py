"""The shader splitter reads Liquid Engine archive members in loose and image RomFS inputs."""

import contextlib
import io
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools/fuzz'))
import fuzz_shader_split as fixture  # noqa: E402
import romfs_image  # noqa: E402

split = fixture.ss
zstd = split.zstd_mod()


def shader(ctl, code, version=4):
    return struct.pack('<IIQQIII', 0xcdbe5660, version, 1, 2, len(code) + len(ctl) + 8, len(code), len(ctl)) + code + ctl


def archive(root, name, entries):
    header = struct.pack('<3sII', b'\0\5\2', len(entries), 0)
    index, names, contents = bytearray(header), bytearray(header), bytearray()
    for key, (member, data, packed) in enumerate(entries):
        stored = zstd.compress(data) if packed else data
        path = member.encode()
        index += struct.pack('<IQQQB', key, len(stored), len(data), len(contents), packed)
        names += struct.pack('<II', key, len(path)) + path
        contents += stored
    for ext, data in (('.idx', index), ('.str', names), ('.dat', contents)):
        (root / (name + ext)).write_bytes(data)
    return root / (name + '.idx')


class LiquidArchives(unittest.TestCase):
    def test_split_includes_stored_and_compressed_members_of_a_romfs_image(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rom = root / 'RomFS'
            rom.mkdir()
            ps_ctl, ps_code = fixture.PS
            ps_code = bytearray(ps_code)
            ps_code[0x30 + 0x18] = 2  # the pixel stage reads one interpolated component
            vs_ctl, vs_code = fixture.VS
            loose_code = bytearray(vs_code)
            loose_code[8] = 1
            archive(rom, 'common', [
                ('renamed.bin', shader(*fixture.VS), True),
                ('shaders/compiled/x/0.ps_5_0', shader(ps_ctl, ps_code), False),
                ('loose-looking.bin', fixture.glslc([(vs_ctl, loose_code)]), True),
            ])
            archive(rom, 'voices', [])
            image = root / 'RomFS.img'
            romfs_image.pack(rom, image)
            main = root / 'main'
            main.write_bytes(b'NSO0' + bytes(0xfc))
            package, shader_map, facts, pairs, pso = (root / n for n in ('pkg', 'map.tsv', 'facts.tsv', 'pairs.tsv', 'pso.tsv'))
            proc = subprocess.run(
                [sys.executable, REPO / 'dm/gfx/tools/shader_split.py', image, main, package, shader_map, facts, pairs, pso],
                capture_output=True, text=True, env=dict(os.environ, DM_GAME='0100B1C0249B4000', J='2'),
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertNotIn('[RED]', proc.stdout + proc.stderr)
            self.assertIn('shaders: 2 (', proc.stdout)
            mapping = shader_map.read_text()
            self.assertIn('/common.dat/renamed.bin#LIQUID@0x24', mapping)
            self.assertIn('/common.dat/shaders/compiled/x/0.ps_5_0#LIQUID@0x24', mapping)
            self.assertNotIn('#GLSLC@', mapping)
            self.assertTrue(any(line and not line.startswith('#') for line in pairs.read_text().splitlines()))

    def test_index_needs_the_companion_files_and_exact_length(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = archive(root, 'common', [('shader', shader(*fixture.VS), True)])
            self.assertEqual(split.liquid_index(str(path)), 1)
            with path.open('ab') as index:
                index.write(b'\0')
            self.assertIsNone(split.liquid_index(str(path)))
            archive(root, 'common', [])
            (root / 'common.dat').unlink()
            self.assertIsNone(split.liquid_index(str(path)))

    def test_malformed_members_report_an_archive_error(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for case, expected in (('version', 'version 5'), ('range', 'archive member range'), ('name', 'lie outside')):
                with self.subTest(case=case), contextlib.redirect_stdout(io.StringIO()) as log:
                    path = archive(root, 'common', [('shader', shader(*fixture.VS, version=5), True)])
                    if case == 'range':
                        (root / 'common.dat').write_bytes(b'')
                    if case == 'name':
                        names = root / 'common.str'
                        names.write_bytes(names.read_bytes()[:-1])
                    _, keys, _, extra = split.scan_file((str(path), path.name, (split.LIQUID_ARC, 1)))
                    self.assertEqual(keys, {})
                    self.assertEqual(extra[0], 'unreadable')
                    self.assertIn(expected, log.getvalue())


if __name__ == '__main__':
    unittest.main()
