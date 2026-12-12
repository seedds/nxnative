"""Depth prepass input selection. DMSH_TEST_METAL=1 exercises all selectors on a Mac GPU."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))
import dmsh_chain as chain   # noqa: E402
from dmsh_rewrite import depth_varying_reads   # noqa: E402


# The two scalar loads of a texture coordinate, as emitted by the pinned SPIRV-Cross.
def fixture(n=16):
    fields = ''.join(f'    float4 m_12_{i} [[user(locn{i})]];\n' for i in range(n))
    stores = ''.join(f'    _12[{i}] = in.m_12_{i};\n' for i in range(n))
    return f'''struct main0_in
{{
{fields}}};

fragment void main0(main0_in in [[stage_in]], constant uint& _8 [[buffer(0)]])
{{
    spvUnsafeArray<float4, {n}> _12 = {{}};
{stores}    int _9 = int(_8 & 3u);
    float _26 = _12[int(_8)][_9];
    float _28 = _12[_9][0];
    if (_26 * _28 * _12[1].w < 0.5)
    {{
        discard_fragment();
    }}
}}
'''


# Keep the index and component in separate SSA values as the guest translator does.
FRAG = """#version 450
layout(location=0) in vec4 a[16];
layout(push_constant) uniform K { int k; int c; };
void main() {
    int i = k & 15;
    int j = c & 3;
    float t = a[i][j];
    if (t < 0.5) discard;
}
"""


def triangle():
    fields = ''.join(f'    float4 a{i} [[user(locn{i})]];\n' for i in range(16))
    values = ''.join(f'    o.a{i} = float4(x + {i}/32.f) + float4(0,1,2,3)/256.f;\n' for i in range(16))
    return f'''
struct V {{
    float4 p [[position]];
{fields}}};
vertex V vs(uint id [[vertex_id]]) {{
    V o;
    float x = id == 1 ? 2.f : 0.f;
    o.p = float4(x*2-1, id == 2 ? 3.f : -1.f, 0.5f, 1.f);
{values}    return o;
}}
'''


class DepthVaryings(unittest.TestCase):
    def test_indices(self):
        for n in (4, 16):
            src, count = depth_varying_reads(fixture(n))
            self.assertEqual(count, 2)
            self.assertEqual(src.count('switch (index)'), 1)
            self.assertEqual(src.count('case '), n)
            for i in range(n): self.assertIn(f'case {i}: return a[{i}];', src)
            self.assertIn(f'dm_depth_input_{n}(_12, int(_8))[_9]', src)
            self.assertIn(f'dm_depth_input_{n}(_12, _9)[0]', src)
            self.assertIn('_12[1].w', src)
            self.assertIs(depth_varying_reads(src)[0], src)

    def test_unchanged(self):
        for before, after in [('fragment void', 'fragment main0_out'), ('fragment void', 'vertex void'),
                              ('discard_fragment();', 'return;'), ('in.m_12_4;', 'float4(1);'),
                              ('main0_in in', 'Other in')]:
            s = fixture().replace(before, after)
            with self.subTest(after=after): self.assertIs(depth_varying_reads(s)[0], s)

        static = fixture().replace('_12[int(_8)]', '_12[0]').replace('_12[_9]', '_12[1]')
        self.assertIs(depth_varying_reads(static)[0], static)

    @unittest.skipUnless(os.environ.get('DMSH_TEST_DEPTH_PKG'), 'needs a local guest package and two shader keys')
    def test_package(self):
        """Set DM_GAME and DMSH_TEST_DEPTH_PKG, and give DMSH_TEST_DEPTH_KEYS a matching and an unaffected PS key, space separated."""
        sys.path.insert(0, str(TOOLS.parents[1] / 'tools'))
        import shader_lib
        affected, control = os.environ['DMSH_TEST_DEPTH_KEYS'].split()
        with tempfile.TemporaryDirectory() as tmp:
            env = {k: v for k, v in os.environ.items() if not k.startswith('DMSH_') and k != 'IOSOUT'}
            env.update(DMSH_PROCS='0', J='2')
            subprocess.run([sys.executable, TOOLS/'dmsh_build.py', os.environ['DMSH_TEST_DEPTH_PKG'], tmp, affected, control],
                           env=env, check=True, timeout=180)
            lib = shader_lib.view(Path(tmp)/('b-' + chain.version()))
            for key in (affected, control):
                source = (lib/(key + '_b.metal')).read_text()
                self.assertIn('fragment ', source)
                self.assertEqual('dm_depth_input_' in source, key == affected)
                self.assertTrue((lib/(key + '_b.metallib')).read_bytes().startswith(b'MTLB'))

    @unittest.skipUnless(shutil.which('glslangValidator') and Path(chain.SPIRV_CROSS).is_file(), 'needs glslang and spirv-cross')
    def test_cross(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            def cross(src):
                (d/'test.frag').write_text(src)
                subprocess.check_output(['glslangValidator', '-V', '-g0', 'test.frag', '-o', 'test.spv'], cwd=d)
                return subprocess.check_output([chain.SPIRV_CROSS, *chain.CROSS_MSL, '--msl-pad-fragment-output', 'test.spv'], cwd=d, text=True)

            for src in (FRAG.replace('a[i]', 'a[0]'),
                        FRAG.replace('void main', 'layout(location=0) out vec4 o; void main').replace('discard;', 'discard; o = vec4(t);')):
                control = cross(src)
                self.assertIs(depth_varying_reads(control)[0], control)
            out, count = depth_varying_reads(cross(FRAG))
            self.assertEqual(count, 1)
            if os.environ.get('DMSH_TEST_METAL') != '1': return
            (d/'test.metal').write_text(out + triangle())
            subprocess.run([*chain.MAC_METAL, 'test.metal', '-o', 'test.air'], cwd=d, check=True)
            subprocess.run(['xcrun', 'metallib', 'test.air', '-o', 'test.metallib'], cwd=d, check=True)
            harness = Path(__file__).resolve().with_name('t_depth_varyings.m')
            subprocess.run(['clang', '-fobjc-arc', '-framework', 'Foundation', '-framework', 'Metal', harness, '-o', 'run'], cwd=d, check=True)
            subprocess.run([d/'run', d/'test.metallib'], check=True, timeout=30)


if __name__ == '__main__':
    unittest.main()
