#!/usr/bin/env python3
"""dmsh_rewrite.py trunc_conversion: a trunc() whose every use is int() / uint() (or max(t, 0.0) read only by uint()) is dropped, since Metal's float -> int conversion rounds
toward zero. Checks the rewrite, a model of the result over finite inputs (truncation then conversion equals conversion), and the shapes it must leave alone. dmsh_build.py
finish skips it for mesh and object shaders (an Apple compiler crash on the M2, see trunc_conversion)."""
from pathlib import Path
import math
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import dmsh_rewrite
tc = dmsh_rewrite.trunc_conversion


class TruncConversion(unittest.TestCase):
    def test_drops_trunc_read_by_conversions(self):
        src = '    float _5 = trunc(_4 * 3.0);\n    int _6 = int(_5);\n    uint _7 = uint(_5);'
        self.assertEqual(tc(src).split('\n')[0], '    float _5 = _4 * 3.0;')
        src = '    float2 _5 = trunc(_4.xy);\n    int _6 = int(_5.x) + int(_5.y);'
        self.assertEqual(tc(src).split('\n')[0], '    float2 _5 = _4.xy;')

    def test_max_zero_read_by_uint(self):
        src = '    float _5 = trunc(_4);\n    float _6 = max(_5, 0.0);\n    uint _7 = uint(_6);'
        self.assertEqual(tc(src).split('\n')[0], '    float _5 = _4;')
        kept = '    float _5 = trunc(_4);\n    float _6 = max(_5, 0.0);\n    float _7 = _6 * 2.0;'   # max read as a float
        self.assertEqual(tc(kept), kept)

    def test_leaves_float_uses(self):
        for src in ('    float _5 = trunc(_4);\n    int _6 = int(_5);\n    float _7 = _5 + 1.0;',   # also read as a float
                    '    float _5 = trunc(_4);',                                                  # no use
                    '    float _5 = trunc(_4);\n    float _6 = max(_5, 1.0);\n    uint _7 = uint(_6);'):   # max with another bound
            self.assertEqual(tc(src), src)

    def test_conversion_truncates(self):
        """Metal's float -> int conversion rounds toward zero, as Python's int() does: with or without the trunc, the same integer"""
        for x in (0.0, -0.0, 0.5, -0.5, 1.999, -1.999, 2.0, -2.0, 1e9, -1e9, 8388607.5, -8388607.5):
            self.assertEqual(int(math.trunc(x)), int(x))
            self.assertEqual(int(max(math.trunc(x), 0.0)), int(max(x, 0.0)))


if __name__ == '__main__':
    unittest.main()
