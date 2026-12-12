"""LDSM's brackets: the translator puts a subgroup barrier before a matrix load's per-lane reads, so the stores have landed, and one after, so that no lane's next store
reaches the rows before every lane has read them (InstEmitAmpereTensor.ALdsm); spirv-cross writes both as simdgroup_barrier(mem_flags::mem_threadgroup). On macOS 27 (an
M2 Pro) the second does not wait for the reads, and a lane's next store into the rows overtakes one in flight: Tears of the Kingdom - Switch 2 Edition's movie network wrote
channels 10 and 11 of whole threadgroups wrong, differently each run (dmsh_rewrite.py, the note above LDSM_BARRIER; shaders.md, Translated HMMA network shaders scatter
wrong values). dmsh_rewrite.ldsm_barriers has these barriers order device memory as well, at which the barrier waits; tested on its own here, on a kernel of the translator's
shape and beside the HMMA rewrite, which writes its helper with barriers of its own. That the translator's LDSM is bracketed at all is test_dmsh_ampere_mem.py's
(test_ldsm_reads_between_subgroup_barriers); when the Metal compiler is installed, the result is compiled as the build compiles it (dmsh_chain.py MAC_METAL)."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dmsh_chain, dmsh_rewrite   # noqa: E402
from dmsh_chain import MAC_METAL   # noqa: E402  (the build's Mac compile)
import test_dmsh_hmma as h   # noqa: E402  (the translator's HMMA helper as spirv-cross writes it; its module, so its own tests do not run here)
ldsm_barriers, hmma_msl = dmsh_rewrite.ldsm_barriers, dmsh_rewrite.hmma_msl
B, BD = dmsh_rewrite.LDSM_BARRIER, dmsh_rewrite.LDSM_BARRIER_DEVICE

# A matrix load's brackets as the translator's MSL has them, round a read of rows other lanes stored
LDSM = """#include <metal_stdlib>
using namespace metal;
kernel void main0(device uint *out [[buffer(0)]], uint lane [[thread_index_in_simdgroup]])
{
    threadgroup uint _70[64];
    _70[lane] = out[lane];
    simdgroup_barrier(mem_flags::mem_threadgroup);
    uint w = _70[(lane + 7u) & 31u];
    simdgroup_barrier(mem_flags::mem_threadgroup);
    _70[lane] = w + 1u;
    simdgroup_barrier(mem_flags::mem_threadgroup);
    out[lane] = _70[(lane + 3u) & 31u];
}
"""
PLAIN = """#include <metal_stdlib>
using namespace metal;
kernel void main0(device uint *out [[buffer(0)]], uint lane [[thread_index_in_simdgroup]])
{
    out[lane] = lane;
}
"""
OTHERS = ('simdgroup_barrier(mem_flags::mem_device);', 'simdgroup_barrier(mem_flags::mem_none);', 'threadgroup_barrier(mem_flags::mem_threadgroup);',
          'atomic_thread_fence(mem_flags::mem_threadgroup, memory_order_seq_cst, thread_scope_simdgroup);')


class Rewrite(unittest.TestCase):
    def test_each_barrier_of_the_text_orders_device_memory_as_well(self):
        out = ldsm_barriers(LDSM)
        self.assertEqual(out.count(BD), 3)
        self.assertNotIn(B, out)
        self.assertEqual(out, LDSM.replace(B, BD))   # nothing else moves

    def test_it_adds_the_device_memory_flag_in_spill_order(self):
        self.assertIn('mem_flags::mem_device | mem_flags::mem_threadgroup', BD)

    def test_tg_spill_does_not_duplicate_mem_device(self):
        spilled = LDSM.replace('threadgroup uint _70[64];', 'threadgroup uint _70[12288];')
        out, n = dmsh_rewrite.tg_spill(ldsm_barriers(spilled))
        self.assertGreater(n, 0)
        self.assertEqual(out.count(BD), 3)
        self.assertNotIn('mem_device | mem_flags::mem_device', out)
        self.assertNotIn('mem_threadgroup | mem_flags::mem_device', out)

    def test_the_scope_stays_the_simd_group(self):   # a threadgroup_barrier is every thread's to reach, and a warp may run an LDSM alone
        self.assertNotIn('threadgroup_barrier', ldsm_barriers(LDSM))
        self.assertIn('simdgroup_barrier', BD)

    def test_a_shader_without_them_is_the_same_object(self):
        for src in (PLAIN, PLAIN + '\n'.join(OTHERS) + '\n'):
            with self.subTest(src=src): self.assertIs(ldsm_barriers(src), src)

    def test_other_barrier_kinds_are_left_as_they_are(self):
        others = '\n'.join(OTHERS) + '\n'
        self.assertEqual(ldsm_barriers(LDSM + others), LDSM.replace(B, BD) + others)

    def test_it_is_idempotent(self):
        once = ldsm_barriers(LDSM)
        self.assertIs(ldsm_barriers(once), once)

    def test_hmma_s_helper_keeps_the_barriers_of_its_own(self):   # the pass runs before hmma_msl: the kernel's brackets change, and the helper it writes does not
        kernel = h.KERNEL.replace('    int d1;\n', '    simdgroup_barrier(mem_flags::mem_threadgroup);\n    int d1;\n')
        self.assertEqual(kernel.count(B), 1)
        out = hmma_msl(ldsm_barriers(h.HEAD + h.HELPER + kernel))
        body = out[out.index('kernel void check'):]
        self.assertEqual(body.count(BD), 1)
        self.assertNotIn(B, body)
        helper = out[out.index('dmsh_hmma16816_f16('):out.index('kernel void check')]
        self.assertEqual(helper.count(B), 5)
        self.assertNotIn('mem_device', helper)


@unittest.skipUnless(shutil.which('xcrun') and subprocess.run(['xcrun', '-sdk', 'macosx', '-f', 'metal'], capture_output=True).returncode == 0, 'no Metal compiler')
class Compiles(unittest.TestCase):
    def test_as_the_build_compiles_it(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'k.metal'
            p.write_text(ldsm_barriers(LDSM))
            r = subprocess.run(MAC_METAL + [str(p), '-o', str(Path(d) / 'k.air')], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])


if __name__ == '__main__':
    unittest.main()
