"""Storage words the translator split, read whole again (dmsh_wide.py wide_loads): which words become one read, which are left alone, and the compile."""
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from dmsh_wide import wide_loads, wide_stores, constant_reads   # noqa: E402
import dmsh_abi as abi   # noqa: E402
import dmsh_rewrite   # noqa: E402

# Splatoon Raiders' Hoian_UBER (3e5a302ac52b73bf) as spirv-cross writes it, cut down: one light's words from fp_s3 at 80 * index + 16 .. 44, a written buffer,
# and words in two blocks
LIGHT = '''#include <metal_stdlib>
#include <simd/simd.h>

using namespace metal;

struct _29
{
    uint _m0[1];
};

struct spvDescriptorSetBuffer0
{
    const device _29* fp_s2 [[id(0)]];
    const device _29* fp_s3 [[id(1)]];
    device _29* fp_s4 [[id(2)]];
};

struct main0_out
{
    float4 m_0 [[color(0)]];
};

struct main0_in
{
    float4 m_1 [[user(locn0)]];
};

fragment main0_out main0(main0_in in [[stage_in]], constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]])
{
    main0_out out = {};
    int _3483 = int(in.m_1.x) * 80;
    int _3485 = _3483 + 16;
    int _3487 = _3483 + 32;
    uint _3493 = uint(int(uint(_3485) >> uint(2)));
    float _3495 = as_type<float>((*spvDescriptorSet0.fp_s3)._m0[int(_3493)]);
    uint _3499 = uint(int(uint(_3487) >> uint(2)));
    float _3501 = as_type<float>((*spvDescriptorSet0.fp_s3)._m0[int(_3499)]);
    int _3503 = _3487 + 4;
    uint _3505 = uint(int(uint(_3503) >> uint(2)));
    float _3507 = as_type<float>((*spvDescriptorSet0.fp_s3)._m0[int(_3505)]);
    int _3509 = _3487 + 8;
    uint _3511 = uint(int(uint(_3509) >> uint(2)));
    float _3513 = as_type<float>((*spvDescriptorSet0.fp_s3)._m0[int(_3511)]);
    int _3515 = _3487 + 12;
    uint _3517 = uint(int(uint(_3515) >> uint(2)));
    uint _3519 = (*spvDescriptorSet0.fp_s3)._m0[int(_3517)];
    uint _20 = uint(int(uint(_3483) >> uint(2)));
    uint _21 = (*spvDescriptorSet0.fp_s4)._m0[int(_20)];
    int _22 = _3483 + 4;
    uint _23 = uint(int(uint(_22) >> uint(2)));
    uint _24 = (*spvDescriptorSet0.fp_s4)._m0[int(_23)];
    int _30 = _3483 + 64;
    int _31 = _3483 + 68;
    uint _32 = uint(int(uint(_30) >> uint(2)));
    uint _33 = uint(int(uint(_31) >> uint(2)));
    uint _34 = (*spvDescriptorSet0.fp_s2)._m0[int(_33)];
    uint _35 = (*spvDescriptorSet0.fp_s2)._m0[int(_32)];
    int _40 = _3483 + 48;
    uint _41 = uint(int(uint(_40) >> uint(2)));
    uint _42 = (*spvDescriptorSet0.fp_s2)._m0[int(_41)];
    if (_3495 > 0.0)
    {
        int _43 = _40 + 4;
        uint _44 = uint(int(uint(_43) >> uint(2)));
        _42 += (*spvDescriptorSet0.fp_s2)._m0[int(_44)];
    }
    out.m_0 = float4(_3495 + _3501, _3507 + _3513, as_type<float>(_3519 + _21 + _24), as_type<float>(_34 + _35 + _42));
    return out;
}
'''


# The same shader with fp_s3 bounded (TranslationFlags.MetalStorageBounds, GitHub issue #2618), as the translator writes a bounded read and dmsh_rewrite.select_guards makes it a
# select: its signed index, the comparison with the length table (fp_c27, slot 3's words before the address and in all), and a read that gives 0 outside
TABLE = '(*spvDescriptorSet0.fp_c%d)._m0[1]' % abi.SBLEN_BANK


def bounded(src):
    src = src.replace('    device _29* fp_s4 [[id(2)]];\n', '    device _29* fp_s4 [[id(2)]];\n    constant _30* fp_c27 [[id(3)]];\n')
    src = src.replace('struct spvDescriptorSetBuffer0', 'struct _30\n{\n    uint4 _m0[16];\n};\n\nstruct spvDescriptorSetBuffer0')
    def one(m):
        indent, decl, pre, idx, post = m.groups()
        return (f'{indent}int {idx}_i = int({idx});\n{indent}bool {idx}_b = (uint({idx}_i) + {TABLE}.z) < {TABLE}.w;\n'
                f'{indent}{decl}{pre}select(0u, (*spvDescriptorSet0.fp_s3)._m0[{idx}_b ? {idx}_i : 0], {idx}_b){post}')
    return re.sub(r'^( *)(\w+ _\d+ = )(.*?)\(\*spvDescriptorSet0\.fp_s3\)\._m0\[int\((_\d+)\)\](.*)$', one, src, flags=re.M)


BOUNDED = bounded(LIGHT)


class WideLoads(unittest.TestCase):
    def test_sparse_reads_keep_the_packed_load(self):
        src = BOUNDED
        for index in (3499, 3505, 3511, 3517):
            read = f'select(0u, (*spvDescriptorSet0.fp_s3)._m0[_{index}_b ? _{index}_i : 0], _{index}_b)'
            wrapped = f'dmsh_sparse_storage_load(_{index}_b, uint(_{index}_i), (*spvDescriptorSet0.fp_c27)._m0[19], {read})'
            src = src.replace(read, wrapped, 1)
        out = wide_loads(src)
        self.assertIn('packed_uint4 _dmw0 = _dmw0_in ?', out)
        for index, elem in zip((3499, 3505, 3511, 3517), 'xyzw'):
            self.assertIn(f'dmsh_sparse_storage_load(_{index}_b, uint(_{index}_i), (*spvDescriptorSet0.fp_c27)._m0[19], _dmw0.{elem})', out)

    def test_bounded_words(self):
        out = wide_loads(BOUNDED)
        # read whole when the run's first and last words are inside the bound memory, else each word bounded as the translator bounds it
        inside = lambda k: f'(uint(_3499_i + {k}) + {TABLE}.z) < {TABLE}.w'
        self.assertIn(f'bool _dmw0_in = {inside(0)} && {inside(3)};', out)
        lanes = ', '.join(f'select(0u, (*spvDescriptorSet0.fp_s3)._m0[{inside(k)} ? _3499_i + {k} : 0], {inside(k)})' for k in range(4))
        self.assertIn(f'packed_uint4 _dmw0 = _dmw0_in ? *(const device packed_uint4*)&(*spvDescriptorSet0.fp_s3)._m0[_3499_i] : packed_uint4({lanes});', out)
        for lane, var in zip('xyz', ('_3501', '_3507', '_3513')): self.assertIn(f'float {var} = as_type<float>(_dmw0.{lane});', out)
        self.assertIn('uint _3519 = _dmw0.w;', out)
        self.assertIn('float _3495 = as_type<float>(select(0u, (*spvDescriptorSet0.fp_s3)._m0[_3493_b ? _3493_i : 0], _3493_b));', out)   # alone on its step: as it was
        self.assertIn('packed_uint2 _dmw1 = *(device packed_uint2*)&(*spvDescriptorSet0.fp_s4)._m0[int(_20)];', out)   # straight-line RW reads widen too

    def test_bounded_and_plain_words_stay_apart(self):
        # a run is all bounded reads or all plain ones (never mixed): byte 32 bounded and 36 plain stay apart, while 40..44 (both bounded) form packed_uint2
        mixed = BOUNDED.replace('    float _3507 = as_type<float>(select(0u, (*spvDescriptorSet0.fp_s3)._m0[_3505_b ? _3505_i : 0], _3505_b));',
                                '    float _3507 = as_type<float>((*spvDescriptorSet0.fp_s3)._m0[int(_3505)]);')
        out = wide_loads(mixed)
        self.assertIn('(*spvDescriptorSet0.fp_s3)._m0[int(_3505)]', out)
        self.assertIn('float _3501 = as_type<float>(select(0u, (*spvDescriptorSet0.fp_s3)._m0[_3499_b ? _3499_i : 0], _3499_b));', out)
        self.assertIn('packed_uint2 _dmw0 = _dmw0_in ? *(const device packed_uint2*)&(*spvDescriptorSet0.fp_s3)._m0[_3511_i]', out)

    def test_words_of_one_light(self):
        out = wide_loads(LIGHT)
        # bytes 32..44 from one value: one packed_uint4 at the first word, each word its lane (float or uint alike)
        self.assertIn('packed_uint4 _dmw0 = *(const device packed_uint4*)&(*spvDescriptorSet0.fp_s3)._m0[int(_3499)];', out)
        for lane, var in zip('xyz', ('_3501', '_3507', '_3513')): self.assertIn(f'float {var} = as_type<float>(_dmw0.{lane});', out)
        self.assertIn('uint _3519 = _dmw0.w;', out)
        # byte 16 is alone: as it was
        self.assertIn('float _3495 = as_type<float>((*spvDescriptorSet0.fp_s3)._m0[int(_3493)]);', out)
        # fp_s4 (device, no intervening write) widens to *(device packed_uint2*)
        self.assertIn('packed_uint2 _dmw1 = *(device packed_uint2*)&(*spvDescriptorSet0.fp_s4)._m0[int(_20)];', out)
        self.assertEqual(out.count('_dmw0'), 5)   # one declaration, four lanes
        self.assertEqual(out.count('_dmw1'), 3)   # one declaration, two lanes

    def test_left_alone(self):
        out = wide_loads(LIGHT)
        self.assertIn('(*spvDescriptorSet0.fp_s2)._m0[int(_33)]', out)   # the higher word read first
        self.assertIn('(*spvDescriptorSet0.fp_s2)._m0[int(_32)]', out)
        self.assertIn('(*spvDescriptorSet0.fp_s2)._m0[int(_41)]', out)   # its neighbour is in another block
        self.assertIn('(*spvDescriptorSet0.fp_s2)._m0[int(_44)]', out)

    def test_writes_end_a_run(self):
        # a store through another binding (which may be the same memory), an atomic, a barrier or a new common value between the words splits the run:
        # word 0 (_3501) stays scalar before the write, and words 1..3 (_3507.._3519) after the write form a separate packed_uint3
        first = '    float _3501 = as_type<float>((*spvDescriptorSet0.fp_s3)._m0[int(_3499)]);\n'
        for between in ('    (*spvDescriptorSet0.fp_s4)._m0[int(_20)] = 1u;', '    (*spvDescriptorSet0.fp_s4)._m0[int(_20)] += 1u;',
                        '    uint _90 = atomic_fetch_add_explicit((device atomic_uint*)&(*spvDescriptorSet0.fp_s4)._m0[int(_20)], 1u, memory_order_relaxed);',
                        '    threadgroup_barrier(mem_flags::mem_device);', '    _3487 = _3483 + 48;'):
            out = wide_loads(LIGHT.replace(first, first + between + '\n'))
            self.assertIn('float _3501 = as_type<float>((*spvDescriptorSet0.fp_s3)._m0[int(_3499)]);', out, between)
            self.assertIn('packed_uint3 _dmw0 = *(const device packed_uint3*)&(*spvDescriptorSet0.fp_s3)._m0[int(_3505)];', out, between)

    def test_cast_and_const_wide_loads(self):
        # int(_115)+4/8/12 cast pattern + constant ternary bounded word offsets (e.g. words 28..31)
        src = (
            '#include <metal_stdlib>\nusing namespace metal;\n'
            'struct _29 { uint _m0[1]; };\nstruct _30 { uint4 _m0[16]; };\n'
            'struct spvDescriptorSetBuffer0\n{\n    const device _29* vp_s0 [[id(0)]];\n    constant _30* vp_c27 [[id(1)]];\n};\n'
            'kernel void main0(constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]], device uint* o [[buffer(1)]], uint _115 [[thread_position_in_grid]]) {\n'
            '    uint _121 = uint(int(uint(int(_115)) >> uint(2)));\n'
            '    int _475 = int(_121);\n'
            '    bool _478 = (uint(_475) + (*spvDescriptorSet0.vp_c27)._m0[0].x) < (*spvDescriptorSet0.vp_c27)._m0[0].y;\n'
            '    uint _123 = select(0u, (*spvDescriptorSet0.vp_s0)._m0[_478 ? _475 : 0], _478);\n'
            '    int _125 = int(_115) + 4;\n'
            '    uint _127 = uint(int(uint(_125) >> uint(2)));\n'
            '    int _505 = int(_127);\n'
            '    bool _508 = (uint(_505) + (*spvDescriptorSet0.vp_c27)._m0[0].x) < (*spvDescriptorSet0.vp_c27)._m0[0].y;\n'
            '    uint _129 = select(0u, (*spvDescriptorSet0.vp_s0)._m0[_508 ? _505 : 0], _508);\n'
            '    bool _600 = (uint(28) + (*spvDescriptorSet0.vp_c27)._m0[0].x) < (*spvDescriptorSet0.vp_c27)._m0[0].y;\n'
            '    uint _601 = _600 ? (*spvDescriptorSet0.vp_s0)._m0[_600 ? 28 : 0] : 0u;\n'
            '    bool _602 = (uint(29) + (*spvDescriptorSet0.vp_c27)._m0[0].x) < (*spvDescriptorSet0.vp_c27)._m0[0].y;\n'
            '    uint _603 = _602 ? (*spvDescriptorSet0.vp_s0)._m0[_602 ? 29 : 0] : 0u;\n'
            '    o[0] = _123 + _129 + _601 + _603;\n'
            '}\n'
        )
        out = wide_loads(src)
        self.assertIn('packed_uint2 _dmw0 = _dmw0_in ? *(const device packed_uint2*)&(*spvDescriptorSet0.vp_s0)._m0[_475]', out)
        self.assertIn('packed_uint2 _dmw1 = _dmw1_in ? *(const device packed_uint2*)&(*spvDescriptorSet0.vp_s0)._m0[28]', out)
        self.assertEqual(wide_loads(out), out)
        fits = dmsh_rewrite.sb_fits(out)
        self.assertIn('(dm_sb_fits_on || (uint(28) +', fits)

    def test_nothing_to_do(self):
        plain = 'kernel void main0(device uint* o [[buffer(0)]]) { o[0] = 1u; }\n'
        self.assertEqual(wide_loads(plain), plain)

    def test_wide_stores_bounded_and_sparse(self):
        src = (
            '#include <metal_stdlib>\nusing namespace metal;\n'
            'struct _29 { uint _m0[1]; };\nstruct _30 { uint4 _m0[32]; };\n'
            'struct spvDescriptorSetBuffer0\n{\n    device _29* cp_s0 [[id(0)]];\n    constant _30* cp_c27 [[id(1)]];\n};\n'
            'static void dmsh_sparse_storage_store(uint a, uint4 b, uint v) {}\n'
            'kernel void main0(constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]], uint _10 [[thread_position_in_grid]]) {\n'
            '    bool _100 = (uint(0) + (*spvDescriptorSet0.cp_c27)._m0[0].x) < (*spvDescriptorSet0.cp_c27)._m0[0].y;\n'
            '    uint _101 = _10 + 1u;\n'
            '    if (_100)\n    {\n        (*spvDescriptorSet0.cp_s0)._m0[_100 ? 0 : 0] = _101;\n    }\n'
            '    else\n    {\n        dmsh_sparse_storage_store(uint(0), (*spvDescriptorSet0.cp_c27)._m0[16], _101);\n    }\n'
            '    bool _102 = (uint(1) + (*spvDescriptorSet0.cp_c27)._m0[0].x) < (*spvDescriptorSet0.cp_c27)._m0[0].y;\n'
            '    uint _103 = _10 + 2u;\n'
            '    if (_102)\n    {\n        (*spvDescriptorSet0.cp_s0)._m0[int(_102)] = _103;\n    }\n'
            '    else\n    {\n        dmsh_sparse_storage_store(uint(1), (*spvDescriptorSet0.cp_c27)._m0[16], _103);\n    }\n'
            '}\n'
        )
        out = wide_stores(src)
        self.assertIn('bool _dmws0_in = (uint(0) + (*spvDescriptorSet0.cp_c27)._m0[0].x) < (*spvDescriptorSet0.cp_c27)._m0[0].y && (uint(1) + (*spvDescriptorSet0.cp_c27)._m0[0].x) < (*spvDescriptorSet0.cp_c27)._m0[0].y;', out)
        self.assertIn('*(device packed_uint2*)&(*spvDescriptorSet0.cp_s0)._m0[0] = packed_uint2(_101, _103);', out)
        self.assertEqual(wide_stores(out), out)
        fits = dmsh_rewrite.sb_fits(out)
        self.assertIn('bool _dmws0_in = (dm_sb_fits_on || (uint(0) +', fits)
        if shutil.which('xcrun') and sys.platform == 'darwin':
            with tempfile.TemporaryDirectory() as d:
                m = os.path.join(d, 'ws.metal'); Path(m).write_text(fits)
                r = subprocess.run(['xcrun', '-sdk', 'macosx', 'metal', '-c', '-O1', '-fpreserve-invariance', f'-fmodules-cache-path={d}',
                                    m, '-o', os.path.join(d, 'ws.air')], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)

    def test_wide_stores_respects_intervening_sbuf_load(self):
        src = (
            'struct _29 { uint _m0[1]; };\n'
            'struct spvDescriptorSetBuffer0 { device _29* cp_s0 [[id(0)]]; };\n'
            'kernel void main0(constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]]) {\n'
            '    (*spvDescriptorSet0.cp_s0)._m0[0] = 1u;\n'
            '    uint _x = (*spvDescriptorSet0.cp_s0)._m0[0];\n'
            '    (*spvDescriptorSet0.cp_s0)._m0[1] = _x;\n'
            '}\n'
        )
        self.assertEqual(wide_stores(src), src)

    @unittest.skipUnless(shutil.which('xcrun') and sys.platform == 'darwin', 'Metal compiler')
    def test_compiles(self):
        with tempfile.TemporaryDirectory() as d:
            plain, bounded = wide_loads(LIGHT), wide_loads(BOUNDED)
            promoted, bounded_promoted = constant_reads(plain, {2, 3}), constant_reads(bounded, {2, 3})
            self.assertIn('*(constant packed_uint4*)', promoted)
            self.assertIn('*(constant packed_uint4*)', bounded_promoted)
            for name, src in (('before', LIGHT), ('after', plain), ('promoted', promoted),
                              ('bounded', BOUNDED), ('bounded_after', bounded), ('bounded_promoted', bounded_promoted)):
                m = os.path.join(d, name + '.metal'); Path(m).write_text(src)
                r = subprocess.run(['xcrun', '-sdk', 'macosx', 'metal', '-c', '-O1', '-fpreserve-invariance', f'-fmodules-cache-path={d}',
                                    m, '-o', os.path.join(d, name + '.air')],
                                   capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)


class ConstantReads(unittest.TestCase):
    """Only known read-only buffers with direct loads or verified RO helpers can change address space."""
    SRC = """struct spvDescriptorSetBuffer0
{
    const device _40* fp_s0 [[id(3)]];
    device _40* fp_s1 [[id(4)]];
    const device _40* vp_s0 [[id(5)]];
    const device _40* fp_s2 [[id(6)]];
    const device _40* fp_s3 [[id(7)]];
};
    packed_uint3 _dmw0 = *(const device packed_uint3*)&(*spvDescriptorSet0.fp_s0)._m0[int(_9)];
    float _5 = as_type<float>((*spvDescriptorSet0.fp_s0)._m0[int(_7)]);
    (*spvDescriptorSet0.fp_s1)._m0[0] = 1u;
    float _6 = as_type<float>((*spvDescriptorSet0.vp_s0)._m0[0]);
    float _8 = f(spvDescriptorSet0.fp_s2);
    uint _10 = (*spvDescriptorSet0.fp_s3)._m0[0];
"""

    def test_fragment_default(self):
        out = constant_reads(self.SRC, {0, 2})
        self.assertIn('constant _40* fp_s0 [[id(3)]];', out)
        self.assertIn('*(constant packed_uint3*)&(*spvDescriptorSet0.fp_s0)._m0[int(_9)]', out)
        self.assertIn('device _40* fp_s1 [[id(4)]];', out)            # written: device
        self.assertIn('const device _40* vp_s0 [[id(5)]];', out)      # another stage
        self.assertIn('const device _40* fp_s2 [[id(6)]];', out)      # its pointer handed to a function
        self.assertIn('const device _40* fp_s3 [[id(7)]];', out)      # no read-only metadata for the slot
        self.assertNotIn('const device packed_uint3', out)

    def test_all_and_off(self):
        self.assertIn('constant _40* vp_s0 [[id(5)]];', constant_reads(self.SRC, {0}, 'all'))
        self.assertIn('constant _40* vp_s0 [[id(5)]];', constant_reads(self.SRC, {0}, 'fp,vp,cp'))
        self.assertEqual(constant_reads(self.SRC, {0}, '0'), self.SRC)

    def test_helper_passed_ro_sbuf_promoted(self):
        src = (
            '#include <metal_stdlib>\nusing namespace metal;\n'
            'struct _46 { uint _m0[1]; };\n'
            'struct spvDescriptorSetBuffer0\n{\n    const device _46* fp_s0 [[id(0)]];\n};\n'
            'static inline __attribute__((always_inline))\n'
            'int _124(thread const int& _i, const device _46& fp_s0)\n'
            '{\n    return int(fp_s0._m0[_i]);\n}\n'
            'kernel void main0(constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]], device int* o [[buffer(1)]]) {\n'
            '    o[0] = _124(0, (*spvDescriptorSet0.fp_s0));\n'
            '}\n'
        )
        out = constant_reads(src, {0}, 'fp,vp,cp')
        self.assertIn('constant _46* fp_s0 [[id(0)]];', out)
        self.assertIn('int _124(thread const int& _i, constant _46& fp_s0)', out)
        self.assertEqual(constant_reads(out, {0}, 'fp,vp,cp'), out)

    def test_helper_mixed_ro_and_rw_stays_device(self):
        src = (
            'struct _46 { uint _m0[1]; };\n'
            'struct spvDescriptorSetBuffer0 { const device _46* fp_s0 [[id(0)]]; device _46* fp_s1 [[id(1)]]; };\n'
            'static inline int _124(int i, const device _46& b)\n{\n    return int(b._m0[i]);\n}\n'
            'void main0() { int a = _124(0, (*spvDescriptorSet0.fp_s0)) + _124(0, (*spvDescriptorSet0.fp_s1)); }\n'
        )
        self.assertEqual(constant_reads(src, {0}, 'fp,vp,cp'), src)

    def test_element_pointer_escapes(self):
        for use in ('f(&(*spvDescriptorSet0.fp_s0)._m0[0])', 'f(&((*spvDescriptorSet0.fp_s0)._m0[0]))',
                    '*(const device float*)&(*spvDescriptorSet0.fp_s0)._m0[0]'):
            with self.subTest(use=use):
                src = self.SRC + f'    float _11 = {use};\n'
                self.assertEqual(constant_reads(src, {0}), src)

    def test_element_reference_escapes(self):
        src = 'uint ref(const device uint& word) { return word; }\n' + self.SRC
        src += '    uint _11 = ref((*spvDescriptorSet0.fp_s0)._m0[0]);\n'
        self.assertEqual(constant_reads(src, {0}), src)

    def test_non_element_device_refs_do_not_block_unrelated_buffers(self):
        src = ('struct dm_loop_state { uint c; };\n'
               'template<typename T, size_t N> struct spvUnsafeArray { device T& operator [] (size_t pos) device { return elements[pos]; } T elements[N]; };\n'
               'static inline void raw(const device _40& fp_s2) {}\n'
               'kernel void main0(device dm_loop_state& dm_loop [[buffer(28)]]) {}\n' + self.SRC)
        out = constant_reads(src, {0, 2})
        self.assertIn('constant _40* fp_s0 [[id(3)]];', out)
        self.assertIn('const device _40* fp_s2 [[id(6)]];', out)

    @unittest.skipUnless(sys.platform == 'darwin' and shutil.which('xcrun'), 'needs macOS Metal')
    def test_wide_loads_stores_and_helper_constant_reads_gpu_oracle(self):
        """Bit-exact GPU oracle comparing scalar vs wide_loads + wide_stores + helper constant_reads across
        aligned, 4B-unaligned (int(_X)+1), boundary-crossing partial end, and sparse fallback paths."""
        src = (
            '#include <metal_stdlib>\nusing namespace metal;\n'
            'struct _18 { uint4 _m0[48]; };\n'
            'struct _24 { uint _m0[1]; };\n'
            'struct spvDescriptorSetBuffer0 {\n'
            '    constant _18* cp_c27 [[id(0)]];\n'
            '    const device _24* cp_s0 [[id(1)]];\n'
            '    device _24* cp_s1 [[id(2)]];\n'
            '};\n'
            'static inline __attribute__((always_inline))\n'
            'uint dmsh_sparse_storage_load(bool ok, uint i, uint4 p, uint v) { return ok ? v : (0x90000000u | (i & 0xffu)); }\n'
            'static inline __attribute__((always_inline))\n'
            'void dmsh_sparse_storage_store(uint i, uint4 p, uint v) {}\n'
            'static inline __attribute__((always_inline))\n'
            'uint _124(int i, const device _24& cp_s0)\n{\n    return cp_s0._m0[i];\n}\n'
            'kernel void main0(constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]], uint gid [[thread_position_in_grid]])\n{\n'
            '    int _20 = int(gid) * 12 + 4;\n'
            '    uint _21 = uint(int(uint(_20) >> uint(2)));\n'
            '    int _30 = int(_21);\n'
            '    bool _40 = (uint(_30) + (*spvDescriptorSet0.cp_c27)._m0[0].x) < (*spvDescriptorSet0.cp_c27)._m0[0].y;\n'
            '    uint _41 = dmsh_sparse_storage_load(_40, uint(_30), (*spvDescriptorSet0.cp_c27)._m0[16], select(0u, (*spvDescriptorSet0.cp_s0)._m0[_40 ? _30 : 0], _40));\n'
            '    int _22 = _20 + 4;\n'
            '    uint _23 = uint(int(uint(_22) >> uint(2)));\n'
            '    int _42 = int(_23);\n'
            '    bool _43 = (uint(_42) + (*spvDescriptorSet0.cp_c27)._m0[0].x) < (*spvDescriptorSet0.cp_c27)._m0[0].y;\n'
            '    uint _44 = dmsh_sparse_storage_load(_43, uint(_42), (*spvDescriptorSet0.cp_c27)._m0[16], select(0u, (*spvDescriptorSet0.cp_s0)._m0[_43 ? _42 : 0], _43));\n'
            '    int _24 = _20 + 8;\n'
            '    uint _25 = uint(int(uint(_24) >> uint(2)));\n'
            '    int _45 = int(_25);\n'
            '    bool _46 = (uint(_45) + (*spvDescriptorSet0.cp_c27)._m0[0].x) < (*spvDescriptorSet0.cp_c27)._m0[0].y;\n'
            '    uint _47 = dmsh_sparse_storage_load(_46, uint(_45), (*spvDescriptorSet0.cp_c27)._m0[16], select(0u, (*spvDescriptorSet0.cp_s0)._m0[_46 ? _45 : 0], _46));\n'
            '    uint _48 = _124(0, (*spvDescriptorSet0.cp_s0));\n'
            '    uint _50 = _41 ^ _48;\n'
            '    uint _51 = _44 + _48;\n'
            '    uint _52 = _47 ^ (_48 >> 1u);\n'
            '    bool _60 = (uint(_30) + (*spvDescriptorSet0.cp_c27)._m0[0].z) < (*spvDescriptorSet0.cp_c27)._m0[0].w;\n'
            '    if (_60)\n    {\n        (*spvDescriptorSet0.cp_s1)._m0[_60 ? _30 : 0] = _50;\n    }\n'
            '    else\n    {\n        dmsh_sparse_storage_store(uint(_30), (*spvDescriptorSet0.cp_c27)._m0[17], _50);\n    }\n'
            '    bool _61 = (uint(_42) + (*spvDescriptorSet0.cp_c27)._m0[0].z) < (*spvDescriptorSet0.cp_c27)._m0[0].w;\n'
            '    if (_61)\n    {\n        (*spvDescriptorSet0.cp_s1)._m0[_61 ? _42 : 0] = _51;\n    }\n'
            '    else\n    {\n        dmsh_sparse_storage_store(uint(_42), (*spvDescriptorSet0.cp_c27)._m0[17], _51);\n    }\n'
            '    bool _62 = (uint(_45) + (*spvDescriptorSet0.cp_c27)._m0[0].z) < (*spvDescriptorSet0.cp_c27)._m0[0].w;\n'
            '    if (_62)\n    {\n        (*spvDescriptorSet0.cp_s1)._m0[_62 ? _45 : 0] = _52;\n    }\n'
            '    else\n    {\n        dmsh_sparse_storage_store(uint(_45), (*spvDescriptorSet0.cp_c27)._m0[17], _52);\n    }\n'
            '}\n'
        )
        opt = constant_reads(wide_stores(wide_loads(src)), {0}, 'fp,vp,cp')
        self.assertIn('packed_uint3', opt)
        self.assertIn('_dmws0_in', opt)
        self.assertIn('constant _24* cp_s0 [[id(1)]];', opt)
        self.assertIn('uint _124(int i, constant _24& cp_s0)', opt)
        runner = '''#import <Metal/Metal.h>
#include <stdio.h>
#include <stdint.h>
#include <string.h>
struct Arg { uint64_t c27, s0, s1; };
int main(int ac, char **av) { @autoreleasepool {
    id<MTLDevice> d = MTLCreateSystemDefaultDevice(); NSError *e = nil;
    id<MTLLibrary> l0 = [d newLibraryWithURL:[NSURL fileURLWithPath:@(av[1])] error:&e];
    id<MTLLibrary> l1 = [d newLibraryWithURL:[NSURL fileURLWithPath:@(av[2])] error:&e];
    if (!l0 || !l1) { puts(e.description.UTF8String); return 2; }
    id<MTLComputePipelineState> p0 = [d newComputePipelineStateWithFunction:[l0 newFunctionWithName:@"main0"] error:&e];
    id<MTLComputePipelineState> p1 = [d newComputePipelineStateWithFunction:[l1 newFunctionWithName:@"main0"] error:&e];
    // 11 valid words -> threads 0..2 fully inside (unaligned 4B offsets 1,4,7), thread 3 straddles boundary (10 in, 11..12 OOB -> sparse fallback!), thread 4 all OOB
    id<MTLBuffer> c27 = [d newBufferWithLength:48 * 16 options:MTLResourceStorageModeShared];
    uint32_t *u = c27.contents; memset(u, 0, c27.length); u[0] = 0; u[1] = 11; u[2] = 0; u[3] = 11;
    id<MTLBuffer> s0 = [d newBufferWithLength:64 options:MTLResourceStorageModeShared];
    uint32_t *inw = s0.contents; for (int i = 0; i < 16; i++) inw[i] = 0x10203000u + (uint32_t)i * 17u;
    id<MTLBuffer> out[2], arg = [d newBufferWithLength:sizeof(struct Arg) options:MTLResourceStorageModeShared];
    id<MTLCommandQueue> q = [d newCommandQueue];
    for (int k = 0; k < 2; k++) {
        out[k] = [d newBufferWithLength:64 options:MTLResourceStorageModeShared];
        memset(out[k].contents, 0x55, 64);
        struct Arg *a = arg.contents; a->c27 = c27.gpuAddress; a->s0 = s0.gpuAddress; a->s1 = out[k].gpuAddress;
        id<MTLCommandBuffer> cb = [q commandBuffer]; id<MTLComputeCommandEncoder> ce = [cb computeCommandEncoder];
        [ce setComputePipelineState:(k == 0 ? p0 : p1)]; [ce setBuffer:arg offset:0 atIndex:0];
        [ce useResource:c27 usage:MTLResourceUsageRead]; [ce useResource:s0 usage:MTLResourceUsageRead];
        [ce useResource:out[k] usage:MTLResourceUsageRead | MTLResourceUsageWrite];
        [ce dispatchThreads:MTLSizeMake(5, 1, 1) threadsPerThreadgroup:MTLSizeMake(5, 1, 1)];
        [ce endEncoding]; [cb commit]; [cb waitUntilCompleted];
    }
    int diff = memcmp(out[0].contents, out[1].contents, 64) != 0;
    const uint32_t *w1 = out[1].contents;
    int sentinel_ok = (w1[0] == 0x55555555u && w1[11] == 0x55555555u && w1[10] != 0x55555555u);
    printf("diff=%d sentinel=%d\\n", diff, sentinel_ok);
    return (diff == 0 && sentinel_ok) ? 0 : 1;
} }
'''
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            for tag, s in (('s', src), ('w', opt)):
                (d / f'{tag}.metal').write_text(s)
                r = subprocess.run(['xcrun', '-sdk', 'macosx', 'metal', '-c', str(d / f'{tag}.metal'), '-o', str(d / f'{tag}.air')], capture_output=True, text=True)
                if 'unable to find utility' in r.stderr or 'missing Metal Toolchain' in r.stderr: self.skipTest('no Metal toolchain')
                self.assertEqual(r.returncode, 0, r.stderr)
                subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(d / f'{tag}.air'), '-o', str(d / f'{tag}.metallib')], check=True)
            (d / 'r.m').write_text(runner)
            subprocess.run(['clang', '-fobjc-arc', '-framework', 'Metal', '-framework', 'Foundation', str(d / 'r.m'), '-o', str(d / 'r')], check=True, capture_output=True)
            out = subprocess.run([str(d / 'r'), str(d / 's.metallib'), str(d / 'w.metallib')], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertIn('diff=0 sentinel=1', out.stdout)

if __name__ == '__main__':
    unittest.main()
