"""visionOS shader retarget: a library with no .metal source stops, and does not copy a Mac metallib."""
import importlib.util
import unittest
from pathlib import Path
import tempfile

TOOL = Path(__file__).resolve().parents[1] / 'tools/xros_shaders.py'


def load():
    spec = importlib.util.spec_from_file_location('xros_shaders', TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class XrosShaderTests(unittest.TestCase):
    def test_a_metallib_without_metal_source_stops(self):
        tool = load()
        with tempfile.TemporaryDirectory() as temporary:
            lib = Path(temporary) / 'vk'
            out = Path(temporary) / 'xros'
            lib.mkdir()
            (lib / 'vk_shaders.metallib').write_bytes(b'not a visionOS library')
            (lib / 'vk_shaders.tsv').write_text('keep\n')
            with self.assertRaises(SystemExit) as raised:
                tool.retarget(lib, out)
            self.assertIn('no .metal sources', str(raised.exception))
            self.assertFalse(out.exists())
            self.assertTrue((lib / 'vk_shaders.metallib').is_file())


if __name__ == '__main__':
    unittest.main()
