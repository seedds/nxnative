#!/usr/bin/env python3
"""NVN2 compute / task / mesh local memory sizing (ctl +0x68 and SPH words 1..3 -> dmsh_xlate job lmem)."""
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))
import dmsh_ampere  # noqa: E402
import dmsh_geometry  # noqa: E402

XLATE = os.environ.get('DMSH_TEST_XLATE') or str(TOOLS / 'dmsh_xlate_bin/dmsh_xlate')

EXIT = (0x000fea0003800000, 0x000000000000794d)
MOV_R3_C4 = (0x000fe20000000f00, 0x0100000000037a02)   # R3 = c4[0]
STL_R3 = (0x000fe2000000083f, 0x00000003ff007387)      # STL.U32 [RZ + URZ + 0], R3
LDL_R4 = (0x000fe20000000800, 0x0000003fff047983)      # LDL.U32 R4, [RZ + URZ + 0]
SUATOM_R4 = (0x002ea200001ee000, 0x00000c04030c7593)   # SUATOM.ADD.U32 R12, [R3], R4


def inst(hi, lo):
    return struct.pack('<QQ', lo, hi)


class LocalMemoryHelpers(unittest.TestCase):
    def test_compute_local_memory(self):
        ctl = bytearray(0xe0)
        struct.pack_into('<I', ctl, 0x68, 4752)
        self.assertEqual(dmsh_ampere.compute_local_memory(bytes(ctl)), 4752)
        struct.pack_into('<I', ctl, 0x68, 0)
        self.assertEqual(dmsh_ampere.compute_local_memory(bytes(ctl)), 0)
        self.assertEqual(dmsh_ampere.compute_local_memory(bytes(0x68)), 0)

    def test_sph_local_memory(self):
        sph = bytearray(0x80)
        # w1 low 24 = 9200, w2 low 24 = 32, w3 low 24 = 1024 (// 32 = 32) -> 9264; high byte masked out
        struct.pack_into('<3I', sph, 4, 0xaa000000 | 9200, 0xbb000000 | 32, 0xcc000000 | 1024)
        self.assertEqual(dmsh_ampere.sph_local_memory(bytes(sph)), 9264)
        self.assertEqual(dmsh_ampere.sph_local_memory(bytes(0x80)), 0)
        self.assertEqual(dmsh_ampere.sph_local_memory(bytes(0x0c)), 0)


@unittest.skipUnless(Path(XLATE).exists(), 'dmsh_xlate binary not found')
class LocalMemoryTranslate(unittest.TestCase):
    CODE = inst(*MOV_R3_C4) + inst(*STL_R3) + inst(*LDL_R4) + inst(*SUATOM_R4) + inst(*EXIT)

    def translate_lmem_words(self, lmem):
        with tempfile.TemporaryDirectory(prefix='cs_lmem_') as d:
            work = Path(d)
            (work / 'k.bin').write_bytes(self.CODE)
            job = dict(
                key='k', stage='cs', arch='sm86', code=str(work / 'k.bin'),
                tex={}, img={}, attr={}, fout={}, local=[32, 1, 1],
                debug=True, nvn2_cs=[0, 0, 3, 0x40, 0],
            )
            if lmem is not None:
                job['lmem'] = lmem
            (work / 'jobs.json').write_text(json.dumps([job]))
            r = subprocess.run([XLATE, str(work / 'jobs.json'), d], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((work / 'k.spv').exists(), r.stdout + r.stderr)
            dmsh_geometry.flatten_sets(work / 'k.spv')
            r = subprocess.run(
                [str(TOOLS / 'spirv_cross_bin/spirv-cross'), '--msl', '--msl-version', '20300',
                 '--msl-argument-buffers', '--msl-texture-buffer-native', str(work / 'k.spv')],
                capture_output=True, text=True,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            m = re.search(r'spvUnsafeArray<uint,\s*(\d+)>\s+\w+;', r.stdout)
            self.assertIsNotNone(m, f'spvUnsafeArray<uint, N> not found in MSL:\n{r.stdout[:1000]}')
            return int(m.group(1))

    def test_lmem_80(self):
        self.assertEqual(self.translate_lmem_words(80), 20)

    def test_lmem_4752(self):
        self.assertEqual(self.translate_lmem_words(4752), 1188)

    def test_lmem_zero_uses_default_4096(self):
        self.assertEqual(self.translate_lmem_words(0), 1024)

    def test_lmem_omitted_uses_default_4096(self):
        self.assertEqual(self.translate_lmem_words(None), 1024)


if __name__ == '__main__':
    unittest.main()
