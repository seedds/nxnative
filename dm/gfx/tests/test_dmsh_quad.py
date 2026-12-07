"""dmsh_rewrite.quad_shuffles: SHFL with a constant lane as quad_broadcast / quad_shuffle_xor (R1 / R2, c = 0x1C03) and SHFL.UP with c = 0 through simd_shuffle_up (R3).
The helpers are spirv-cross's form of the translator's SHFL (IDX from Ocarina of Time's 0a98d7f50f337192, BFLY from 093e19fbf372df15, UP from compute c109d8aafce9a7f3), with
the call sites cut down; the expected forms are those the T-204 / T-247 prototypes measured bit-exact. With DMSH_TEST_METAL=1 the rewritten source compiles for macOS and iOS."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
import dmsh_rewrite  # noqa: E402

SIG = 'static inline __attribute__((always_inline))\nint {n}(thread const int& _1, thread const int& _2, thread const int& _3, thread int& _4, thread uint& gl_SubgroupInvocationID)\n{{\n'
HEAD = ('    int _10 = _3 & 31;\n    uint _11 = uint(int(uint(_3) >> uint(8)));\n    int _12 = int(_11) & 31;\n    float _13 = as_type<float>(gl_SubgroupInvocationID);\n'
        '    int _14 = as_type<int>(_13) & _12;\n    int _15 = ~_12;\n    int _16 = _10 & _15;\n    int _17 = _16 | _14;\n')
TAIL = ('    _4 = _20 ? (-1) : 0;\n    float _21 = spvSubgroupShuffle(as_type<float>(_1), uint(_19));\n    uint _22 = uint(_20 ? as_type<int>(_21) : _1);\n    return int(_22);\n}\n')
IDX = SIG.format(n='_50') + HEAD + '    int _23 = ~_12;\n    int _24 = _2 & _23;\n    int _19 = _24 | _14;\n    bool _20 = uint(_19) <= uint(_17);\n' + TAIL
BFLY = SIG.format(n='_51') + HEAD + '    int _19 = as_type<int>(_13) ^ _2;\n    bool _20 = uint(_19) <= uint(_17);\n' + TAIL
UP = SIG.format(n='_52') + HEAD.split('\n', 1)[1].split('    int _15')[0] + '    int _19 = as_type<int>(_13) - _2;\n    bool _20 = _19 >= _14;\n' + TAIL
PRE = '#include <metal_stdlib>\nusing namespace metal;\n\n' + ('template<typename T> inline T spvSubgroupShuffle(T value, ushort lane) { return simd_shuffle(value, lane); }\n'
                                                                 'template<typename T> inline T spvSubgroupShuffle(T value, uint lane) { return simd_shuffle(value, ushort(lane)); }\n\n')


def call(h, r, v, k, c, p, kv, cv, ind='    '):
    return f'{ind}int {k} = {kv};\n{ind}int {c} = {cv};\n{ind}int {p};\n{ind}int {r} = {h}({v}, {k}, {c}, {p}, gl_SubgroupInvocationID);\n'


def kernel(body, kind='kernel void main0(device int* o [[buffer(0)]], uint gl_SubgroupInvocationID [[thread_index_in_simdgroup]])'):
    return f'{kind}\n{{\n    int _100 = int(gl_SubgroupInvocationID);\n{body}    o[gl_SubgroupInvocationID] = _100;\n}}\n'


def shader(helpers, body): return PRE + '\n'.join(helpers) + '\n' + kernel(body)


class QuadShuffles(unittest.TestCase):
    def rw(self, src, stage='cs'): return dmsh_rewrite.quad_shuffles(src, stage)

    def test_r1_quad_broadcast(self):
        src = shader([IDX], call('_50', '_200', '_100', '_101', '_102', '_103', 0, 7171) + call('_50', '_201', '_100', '_104', '_105', '_106', 3, 7171))
        out, n = self.rw(src, 'ps')
        self.assertEqual(n, {'R1': 2, 'R2': 0, 'R3': 0})
        self.assertIn('    _103 = -1; int _200 = as_type<int>(quad_broadcast(as_type<float>(_100), ushort(0)));\n', out)
        self.assertIn('    _106 = -1; int _201 = as_type<int>(quad_broadcast(as_type<float>(_100), ushort(3)));\n', out)

    def test_r2_quad_shuffle_xor(self):
        src = shader([BFLY], call('_51', '_200', '_100', '_101', '_102', '_103', 1, 7171) + call('_51', '_201', '_100', '_104', '_105', '_106', 2, 7171))
        out, n = self.rw(src)
        self.assertEqual(n, {'R1': 0, 'R2': 2, 'R3': 0})
        self.assertIn('    _103 = -1; int _200 = as_type<int>(quad_shuffle_xor(as_type<float>(_100), ushort(1)));\n', out)

    def test_r3_shuffle_up_per_delta(self):
        sites = ''.join(call('_52', f'_2{i:02}', '_100', f'_3{i:02}', f'_4{i:02}', f'_5{i:02}', d, 0) for i, d in enumerate((1, 2, 4, 8, 16, 1)))
        out, n = self.rw(shader([UP], sites))
        self.assertEqual(n, {'R1': 0, 'R2': 0, 'R3': 6})
        for d in (1, 2, 4, 8, 16):
            self.assertIn(f'int _52_up{d}(', out)
            self.assertIn(f'float _21 = simd_shuffle_up(as_type<float>(_1), ushort({d}));', out)
        self.assertEqual(out.count('bool _20 = _19 >= _14;'), 6)   # the original helper and its five copies keep the bounds test and the predicate
        self.assertEqual(out.count('_4 = _20 ? (-1) : 0;'), 6)
        self.assertIn('int _200 = _52_up1(_100, _300, _400, _500, gl_SubgroupInvocationID);', out)
        self.assertIn('int _205 = _52_up1(_100, _305, _405, _505, gl_SubgroupInvocationID);', out)

    def test_refused_sites_keep_the_helper(self):
        for what, helper, h, kv, cv in (('IDX lane 4', IDX, '_50', 4, 7171), ('IDX lane -1', IDX, '_50', -1, 7171), ('BFLY lane 0', BFLY, '_51', 0, 7171),
                                        ('full warp', BFLY, '_51', 1, 0x1F), ('mask 0x0C03', IDX, '_50', 1, 0x0C03), ('segment 0x1807', IDX, '_50', 1, 0x1807),
                                        ('UP c != 0', UP, '_52', 1, 0x1C03), ('UP delta 0', UP, '_52', 0, 0), ('UP delta 17', UP, '_52', 17, 0)):
            with self.subTest(what):
                src = shader([helper], call(h, '_200', '_100', '_101', '_102', '_103', kv, cv))
                self.assertEqual(self.rw(src), (src, {'R1': 0, 'R2': 0, 'R3': 0}))

    def test_non_constant_lane(self):
        for what, body in (
                ('lane from a value', '    int _101 = _100 & 3;\n    int _102 = 7171;\n    int _103;\n    int _200 = _50(_100, _101, _102, _103, gl_SubgroupInvocationID);\n'),
                ('lane assigned twice', call('_50', '_200', '_100', '_101', '_102', '_103', 1, 7171) + '    _101 = _100;\n'),
                ('c assigned twice', '    if (_100 > 2)\n    {\n        _102 = 0;\n    }\n' + call('_50', '_200', '_100', '_101', '_102', '_103', 1, 7171))):
            with self.subTest(what):
                src = shader([IDX], body)
                self.assertEqual(self.rw(src)[0], src)

    def test_up_mixed_sites(self):   # one constant site rewritten through a copy, the non-constant one keeps the helper
        body = call('_52', '_200', '_100', '_101', '_102', '_103', 2, 0) + '    int _104 = _100 & 7;\n    int _105 = 0;\n    int _106;\n    int _201 = _52(_100, _104, _105, _106, gl_SubgroupInvocationID);\n'
        out, n = self.rw(shader([UP], body))
        self.assertEqual(n['R3'], 1)
        self.assertIn('int _201 = _52(_100, _104, _105, _106, gl_SubgroupInvocationID);', out)
        self.assertIn('spvSubgroupShuffle(as_type<float>(_1), uint(_19))', out)

    def test_decode_must_be_amperes(self):   # a helper whose clamp / segment decode differs is not matched by shape alone
        for what, helper in (('segment shift', IDX.replace('>> uint(8)', '>> uint(9)')), ('no bounds select', BFLY.replace('_20 ? as_type<int>(_21) : _1', 'as_type<int>(_21)')),
                             ('UP bound', UP.replace('_19 >= _14', '_19 > _14'))):
            with self.subTest(what):
                h = '_52' if 'UP' in what else '_50' if 'segment' in what else '_51'
                src = shader([helper], call(h, '_200', '_100', '_101', '_102', '_103', 1, 0 if h == '_52' else 7171))
                self.assertEqual(self.rw(src)[0], src)

    def test_stages_and_switch(self):
        src = shader([IDX, UP], call('_50', '_200', '_100', '_101', '_102', '_103', 1, 7171) + call('_52', '_201', '_100', '_104', '_105', '_106', 1, 0))
        for stage in ('vs', 'ds'): self.assertEqual(self.rw(src, stage)[0], src)
        self.assertEqual(self.rw(src, 'mesh')[1], {'R1': 0, 'R2': 0, 'R3': 1})   # no quad functions in a mesh or object function
        old = dmsh_rewrite.QUAD_SHFL
        try:
            dmsh_rewrite.QUAD_SHFL = False
            self.assertEqual(self.rw(src, 'ps')[0], src)
        finally: dmsh_rewrite.QUAD_SHFL = old

    def test_switch_enters_the_key(self):
        code = (REPO / 'dm/gfx/tools/dmsh_build.py').read_text()
        self.assertIn("b'\\0quad_shfl\\0' + str(int(dmsh_rewrite.QUAD_SHFL)).encode()", code)

    @unittest.skipUnless(os.environ.get('DMSH_TEST_METAL') and shutil.which('xcrun'), 'set DMSH_TEST_METAL=1 to compile with the Metal compiler')
    def test_compiles(self):
        body = (call('_50', '_200', '_100', '_101', '_102', '_103', 2, 7171) + call('_51', '_201', '_200', '_104', '_105', '_106', 1, 7171)
                + ''.join(call('_52', f'_2{i}2', '_201', f'_3{i}', f'_4{i}', f'_5{i}', d, 0) for i, d in enumerate((1, 16)))
                + '    _100 = _202 + _212 + _103 + _106;\n')
        out, n = self.rw(shader([IDX, BFLY, UP], body))
        self.assertEqual(n, {'R1': 1, 'R2': 1, 'R3': 2})
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'q.metal'; p.write_text(out)
            for sdk in ('macosx', 'iphoneos'):
                r = subprocess.run(['xcrun', '-sdk', sdk, 'metal', '-c', str(p), '-o', str(Path(d) / f'{sdk}.air')], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr[-2000:])


if __name__ == '__main__':
    unittest.main()
