"""Prompt packs: host key order, incomplete output and Longshot resource patch selection."""
import importlib.util
from pathlib import Path
import struct
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location('build_button_prompts', ROOT / 'scripts/build_button_prompts.py')
assert SPEC is not None and SPEC.loader is not None
packs = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(packs)


class Pack(unittest.TestCase):
    def test_key_order_matches_host(self):
        self.assertEqual(packs.mapping('', False), '0123456789abcdef')
        self.assertEqual(packs.mapping('', True), '1032456789abcdef')
        self.assertEqual(packs.mapping('a=l,L=A', True), '1632450789abcdef')
        self.assertEqual(packs.mapping('GL=B,GR=none', False), '0123456789abcdef')
        for bad in ('A=L', 'A=none', 'GL=wrong', 'left=right', 'X=Y,Y=X,,L=R'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                packs.mapping(bad, False)

    def test_marker_covers_all_files_and_disappears_on_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            packs.publish(root, [('UI/a', b'123'), ('Font/b', b'45')])
            self.assertEqual((root / 'files.tsv').read_text(), '3\tUI/a\n2\tFont/b\n')
            self.assertEqual((root / 'romfs/UI/a').read_bytes(), b'123')

            def interrupted():
                yield 'UI/a', b'other'
                raise ValueError('interrupted')

            with self.assertRaises(ValueError):
                packs.publish(root, interrupted())
            self.assertFalse((root / 'files.tsv').exists())

    def test_texture_runs(self):
        spec = importlib.util.spec_from_file_location('game_prompts', ROOT / 'dm/games/0400486024DEC000/prompts.py')
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(mod)
        except ModuleNotFoundError as exc:
            if exc.name in ('fontTools', 'zstandard'):
                self.skipTest(str(exc))
            raise
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'textures.bin'
            def record(button, pad, at, value):
                return struct.pack('<BBHIII', button, pad, 0, 1, at, len(value)) + value

            blob = struct.pack('<4sI', b'HPTX', 3) + record(255, 0, 0, b'...') + record(0, 0, 1, b'a') + record(0, 1, 1, b'b')
            path.write_bytes(blob)
            data = bytearray(3)
            mod.apply_runs(data, path, b'HPTX', lambda button, pad, _: button == 255 or pad == 0)
            self.assertEqual(data, b'.a.')
            path.write_bytes(blob[:-1])
            with self.assertRaises(ValueError):
                mod.apply_runs(data, path, b'HPTX', lambda *_: True)
            path.write_bytes(blob)
            with self.assertRaises(ValueError):
                mod.apply_runs(bytearray(2), path, b'HPTX', lambda *_: True)
