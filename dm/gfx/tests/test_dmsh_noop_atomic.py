#!/usr/bin/env python3
"""Tests for dmsh_rewrite.noop_rmw_atomics: identity 32-bit integer RMW atomics -> atomic_load_explicit."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import dmsh_rewrite


class NoopRmwAtomicsTests(unittest.TestCase):
    def test_or_add_xor_zero_and_all_ones(self):
        src = (
            'uint a = atomic_fetch_or_explicit((device atomic_uint*)&(*spvDescriptorSet0.cp_s1)._m0[_12055 ? 512 : 0], 0u, memory_order_relaxed);\n'
            'uint b = atomic_fetch_add_explicit((device atomic_uint*)&buf._m0[i], uint(0), memory_order_relaxed);\n'
            'int c = atomic_fetch_xor_explicit((threadgroup atomic_int*)&tg[0], 0, memory_order_relaxed);\n'
            'uint d = atomic_fetch_and_explicit((device atomic_uint*)&buf._m0[1], 4294967295u, memory_order_relaxed);\n'
            'int e = atomic_fetch_and_explicit((device atomic_int*)&buf._m0[2], -1, memory_order_relaxed);\n'
        )
        got = dmsh_rewrite.noop_rmw_atomics(src)
        self.assertEqual(got, (
            'uint a = atomic_load_explicit((device atomic_uint*)&(*spvDescriptorSet0.cp_s1)._m0[_12055 ? 512 : 0], memory_order_relaxed);\n'
            'uint b = atomic_load_explicit((device atomic_uint*)&buf._m0[i], memory_order_relaxed);\n'
            'int c = atomic_load_explicit((threadgroup atomic_int*)&tg[0], memory_order_relaxed);\n'
            'uint d = atomic_load_explicit((device atomic_uint*)&buf._m0[1], memory_order_relaxed);\n'
            'int e = atomic_load_explicit((device atomic_int*)&buf._m0[2], memory_order_relaxed);\n'
        ))

    def test_non_identity_and_non_32bit_untouched(self):
        src = (
            'uint a = atomic_fetch_or_explicit((device atomic_uint*)&buf._m0[0], 1u, memory_order_relaxed);\n'
            'uint b = atomic_fetch_add_explicit((device atomic_uint*)&buf._m0[0], _195, memory_order_relaxed);\n'
            'uint c = atomic_fetch_and_explicit((device atomic_uint*)&buf._m0[0], 0u, memory_order_relaxed);\n'
            'uint d = atomic_fetch_min_explicit((device atomic_uint*)&buf._m0[0], 0u, memory_order_relaxed);\n'
            'ulong e = atomic_fetch_or_explicit((device atomic_ulong*)&buf64._m0[0], 0ul, memory_order_relaxed);\n'
            'float f = atomic_fetch_add_explicit((device atomic_float*)&bf._m0[0], 0.0, memory_order_relaxed);\n'
            'uint g = atomic_fetch_or_explicit((device atomic_uint*)&buf._m0[0], 0u, memory_order_acq_rel);\n'
        )
        self.assertEqual(dmsh_rewrite.noop_rmw_atomics(src), src)


if __name__ == '__main__':
    unittest.main()
