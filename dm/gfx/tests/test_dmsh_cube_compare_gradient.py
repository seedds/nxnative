#!/usr/bin/env python3
"""A Maxwell zero-gradient cubemap comparison must not read its result from an inactive quad lane."""
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_dmsh_maxwell_ftz import EXIT, PT, RZ, code, sts   # noqa: E402
import test_dmsh_storage_offset as storage   # noqa: E402

SAM = 0xe370000000000000
RAM = 0xe380000000000000
SHUFFLE_CALL = r'(?:\b_\d+\([^;\n]*gl_SubgroupInvocationID\)|\bspvQuadBroadcast\()'


def shuffle(dst, src, lane):
    return 0xef17700c30000000 | lane << 20 | PT << 16 | src << 8 | dst


def swizzle_add(dst, delta, coord, mask):
    return 0x50f8004000000000 | mask << 28 | coord << 20 | PT << 16 | delta << 8 | dst


def cube_compare(gradient):
    # Broadcast the three coordinates and compare reference of quad lane 1. The texture handle is uniform.
    return code(storage.mov_c(16, 2, 0x20), *(storage.mov_c(r + 1, 3, r * 4) for r in range(5)), SAM,
                *(shuffle(r + 8, r + 1, 1) for r in range(3)), shuffle(17, 4, 1),
                *(swizzle_add(r, gradient, r, mask) for r in range(8, 11) for mask in (0xcc, 0xf0)),
                0xdebc0008e0000000 | 16 << 20 | PT << 16 | 8 << 8 | 20,
                shuffle(21, 20, 0), RAM, sts(21, 8), EXIT)


@unittest.skipUnless(os.environ.get('DMSH_TEST_XLATE'), 'set DMSH_TEST_XLATE to the offline translator')
class CubeCompareGradient(unittest.TestCase):
    def test_zero_gradients_use_the_local_quad_sample(self):
        result, msl = storage.StorageOffset().translate(dict(stage='cs', shared=0x1000), cube_compare(RZ))
        self.assertIn('sample_compare(', msl)
        self.assertNotRegex(msl.split('sample_compare(', 1)[1], SHUFFLE_CALL)
        self.assertFalse(any('SAM/RAM' in msg or 'instruction Sam' in msg or 'instruction Ram' in msg for msg in result['notes']))

    def test_nonzero_gradients_keep_the_unhandled_mode_diagnostic(self):
        result, msl = storage.StorageOffset().translate(dict(stage='cs', shared=0x1000), cube_compare(5))
        self.assertRegex(msl.split('sample_compare(', 1)[1], SHUFFLE_CALL)
        self.assertTrue(any('SAM/RAM' in msg for msg in result['notes']))


if __name__ == '__main__':
    unittest.main()
