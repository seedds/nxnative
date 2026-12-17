"""Maxwell pixel inputs through the production translator and SPIRV-Cross."""
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_dmsh_maxwell_ftz import code, EXIT, PT, RZ, TOOLS, dmsh_chain


@unittest.skipUnless(os.environ.get('DMSH_TEST_XLATE'), 'set DMSH_TEST_XLATE to the offline translator')
class PixelLoad(unittest.TestCase):
    def test_sample_inputs(self):
        # Pixel header, R0 to the first color component. PIXLD R0, PT, [RZ].
        header = struct.pack('<20I', 5 << 10 | 2, *([0] * 17), 1, 0)
        for mode, builtin in [(1, 'sample_mask'), (5, 'sample_id')]:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder:
                work = Path(folder)
                shader = work / 'p.bin'
                pixld = 0xefe8000000000000 | PT << 45 | mode << 31 | PT << 16 | RZ << 8
                shader.write_bytes(header + code(pixld, EXIT))
                jobs = work / 'jobs.json'
                jobs.write_text(json.dumps([dict(key='p', stage='ps', code=str(shader), tex={}, img={}, attr={}, fout={'0': 'float'})]))
                r = subprocess.run([os.environ['DMSH_TEST_XLATE'], jobs, work], capture_output=True, text=True)
                self.assertTrue((work / 'p.spv').is_file(), r.stdout + r.stderr)
                msl = subprocess.check_output([TOOLS / 'spirv_cross_bin/spirv-cross', '--msl', '--msl-version',
                                               dmsh_chain.MSL_VERSION, work / 'p.spv'], text=True)
                self.assertIn('[[' + builtin + ']]', msl)


if __name__ == '__main__': unittest.main()
