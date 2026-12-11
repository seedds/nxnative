"""The bounded storage-store rewrite retains the original byte address."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from dmsh_rewrite import storage_subword_msl


HELPER = """
using namespace metal;
void store_helper(thread const int& _1, thread const int& _2, constant Bounds& bounds, device Buffer& target)
{
    uint _3 = uint(int(uint(_1) >> uint(2)));
    int _4 = _1 & 3;
    int _5 = _4 << 3;
    bool _6;
    do
    {
        int _7 = int(_3);
        bool _8 = (uint(_7) + bounds.start) < bounds.end;
        float _9 = as_type<float>(dmsh_sparse_storage_load(_8, uint(_7), bounds.pages, _8 ? target._m0[_8 ? _7 : 0] : 0u));
        int _10 = int(insert_bits(as_type<uint>(_9), uint(_2), uint(_5), 16u));
        int _11 = int(_3);
        bool _12 = (uint(_11) + bounds.start) < bounds.end;
        uint _13 = as_type<uint>(_9);
        uint _14 = uint(_10);
        uint _15;
        if (_12)
        {
            uint _16;
            do
            {
                _16 = _13;
            } while (!atomic_compare_exchange_weak_explicit((device atomic_uint*)&target._m0[_12 ? _11 : 0], &_16, _14, memory_order_relaxed, memory_order_relaxed) && _16 == _13);
            _15 = _16;
        }
        else
        {
            ulong _17 = dmsh_sparse_storage_address(uint(_11), bounds.pages);
            uint _18;
            if (_17 != 0ul)
            {
                uint _19;
                do
                {
                    _19 = _13;
                } while (!atomic_compare_exchange_weak_explicit((device atomic_uint*)(reinterpret_cast<device uint*>(_17)), &_19, _14, memory_order_relaxed, memory_order_relaxed) && _19 == _13);
                _18 = _19;
            }
            else
            {
                _18 = 0u;
            }
            _15 = _18;
        }
        uint _20 = _15;
        _6 = int(_20) != as_type<int>(_9);
    } while (_6);
}
"""


class StorageSubword(unittest.TestCase):
    def test_preserves_byte_address_and_sparse_fallback(self):
        for bits, typ in [(8, 'uchar'), (16, 'dm_storage_ushort')]:
            with self.subTest(bits=bits):
                src = HELPER.replace('uint(_5), 16u', f'uint(_5), {bits}u')
                out = storage_subword_msl(src)
                self.assertIn('if (_3 + bounds.start < bounds.end)', out)
                self.assertIn('reinterpret_cast<ulong>(&target._m0[0]) + uint(_1)', out)
                self.assertIn('dmsh_sparse_storage_address(_3, bounds.pages)', out)
                self.assertIn('if (_17) _17 += uint(_1) & 3u;', out)
                self.assertIn(f'if (_17) *reinterpret_cast<device {typ}*>(_17) = {typ}(_2);', out)
                self.assertNotIn('atomic_compare_exchange', out)
                self.assertEqual(out.count('typedef ushort'), int(bits == 16))

    def test_distinct_load_and_swap_conditions_keep_the_loop(self):
        src = HELPER.replace('bool _12 = (uint(_11) + bounds.start)', 'bool _12 = (uint(_11) + bounds.other)')
        self.assertEqual(storage_subword_msl(src), src)
