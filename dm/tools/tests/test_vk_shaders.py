"""Vulkan shader-table tests: HLSL entry points and push constants, dual-source variants, compute sizes, and bindless argument-buffer rows."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import warnings
import zipfile
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
import vk_shaders as vs  # noqa: E402


def fragment(entry='main', pc_type=None, ubo=False, outs=('v4float',)):
    """Assembly of a fragment shader with constant outputs, an optional UBO and optional push constants."""
    asm = f'''OpCapability Shader
OpMemoryModel Logical GLSL450
OpEntryPoint Fragment %main "{entry}" {" ".join(f"%out{i}" for i in range(len(outs)))}
OpExecutionMode %main OriginUpperLeft
OpName %main "{entry}"
'''
    if pc_type: asm += f'OpName %PCT "{pc_type}"\nOpMemberName %PCT 0 "tint"\nOpName %pc "pc"\n'
    if ubo: asm += 'OpName %UBT "type.ubo"\nOpMemberName %UBT 0 "scale"\nOpName %ub "ub"\n'
    for i in range(len(outs)): asm += f'OpDecorate %out{i} Location {i}\n'
    if pc_type: asm += 'OpDecorate %PCT Block\nOpMemberDecorate %PCT 0 Offset 0\n'
    if ubo: asm += 'OpDecorate %UBT Block\nOpMemberDecorate %UBT 0 Offset 0\nOpDecorate %ub DescriptorSet 0\nOpDecorate %ub Binding 0\n'
    asm += '''%void = OpTypeVoid
%fn = OpTypeFunction %void
%float = OpTypeFloat 32
%v2float = OpTypeVector %float 2
%v4float = OpTypeVector %float 4
%int = OpTypeInt 32 1
%int0 = OpConstant %int 0
%half = OpConstant %float 0.5
%c2 = OpConstantComposite %v2float %half %half
%c4 = OpConstantComposite %v4float %half %half %half %half
%o_v2 = OpTypePointer Output %v2float
%o_v4 = OpTypePointer Output %v4float
'''
    if pc_type: asm += '%PCT = OpTypeStruct %v4float\n%pc_p = OpTypePointer PushConstant %PCT\n%pc_m = OpTypePointer PushConstant %v4float\n%pc = OpVariable %pc_p PushConstant\n'
    if ubo: asm += '%UBT = OpTypeStruct %v4float\n%ub_p = OpTypePointer Uniform %UBT\n%ub_m = OpTypePointer Uniform %v4float\n%ub = OpVariable %ub_p Uniform\n'
    for i, t in enumerate(outs): asm += f'%out{i} = OpVariable %o_{t[:2]} Output\n'
    asm += '%main = OpFunction %void None %fn\n%entry = OpLabel\n%v0 = OpCopyObject %v4float %c4\n'
    if pc_type: asm += '%pa = OpAccessChain %pc_m %pc %int0\n%pv = OpLoad %v4float %pa\n%v0b = OpFMul %v4float %v0 %pv\n'
    else: asm += '%v0b = OpCopyObject %v4float %v0\n'
    if ubo: asm += '%ua = OpAccessChain %ub_m %ub %int0\n%uv = OpLoad %v4float %ua\n%v0c = OpFMul %v4float %v0b %uv\n'
    else: asm += '%v0c = OpCopyObject %v4float %v0b\n'
    for i, t in enumerate(outs): asm += f'OpStore %out{i} ' + ('%v0c' if i == 0 and t == 'v4float' else '%c2' if t == 'v2float' else '%c4') + '\n'
    return asm + 'OpReturn\nOpFunctionEnd\n'


def spirv_with_bindings(bindings):
    words = [vs.MAGIC, 0x00010000, 0, 64, 0]
    for variable, descriptor_set, binding in bindings:
        words.extend(((4 << 16) | vs.OP_DECORATE, variable, vs.DEC_BINDING, binding))
        words.extend(((4 << 16) | vs.OP_DECORATE, variable, vs.DEC_SET, descriptor_set))
    return struct.pack(f'<{len(words)}I', *words)


class UcfbShaders(unittest.TestCase):
    def test_finds_size_delimited_modules_in_core_and_launcher(self):
        def chunk(tag, data):
            return struct.pack('<4sI', tag, len(data)) + data + bytes(-len(data) % 4)

        def shader(tag, data):
            return chunk(tag, struct.pack('<I', len(data)) + data)

        vertex = spirv_with_bindings([(1, 0, 3)])
        fragment = spirv_with_bindings([(1, 0, 4)])
        bad_length = struct.pack('<I', len(vertex) + 4) + vertex
        overrun = vertex + struct.pack('<I', (8 << 16) | 71)
        stages = chunk(b'VSP_', chunk(b'VS__', bad_length) + shader(b'VS__', vertex) + shader(b'VS__', overrun))
        stages += chunk(b'PSP_', shader(b'PS__', fragment))
        level = chunk(b'ucfb', chunk(b'SHDR', chunk(b'RTYP', b'ui\0') + chunk(b'PIPE', stages)))
        launcher = chunk(b'ucfb', chunk(b'BIN_', chunk(b'NAME', b'ui\0') + chunk(b'BIN_', level + b'\0\0')))

        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            (root / 'a.lvl').write_bytes(level)
            (root / 'b.lvl').write_bytes(launcher)
            (root / 'c.lvl').write_bytes(level[:-8])
            (root / 'd.lvl').write_bytes(chunk(b'ucfb', chunk(b'tex_', shader(b'VS__', vertex))))
            self.assertEqual(sorted(Path(p).name for p in vs.spirv_files(str(root))), ['a.lvl', 'b.lvl'])
            self.assertEqual({data for _, _, data in vs.spirv_sources([str(root)])}, {vertex, fragment})

    def test_spirv_sources_normalizes_windows_separators(self):
        shader = spirv_with_bindings([(1, 0, 0)])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'sub').mkdir()
            (root / 'sub/a.spv').write_bytes(shader)
            real_os = vs.os
            class _WinPath:
                @staticmethod
                def relpath(p, start_dir): return real_os.path.relpath(p, start_dir).replace('/', '\\')
                def __getattr__(self, name): return getattr(real_os.path, name)
            class _WinOS:
                sep = '\\'
                path = _WinPath()
                def __getattr__(self, name): return getattr(real_os, name)

            with patch.object(vs, 'os', _WinOS()):
                got = list(vs.spirv_sources([str(root)]))
            self.assertEqual(got, [(hashlib.sha256(shader).hexdigest()[:16], '/sub/a.spv', shader)])


@unittest.skipUnless(shutil.which('xcrun'), 'GRO shader decoding uses the Xcode C++ compiler')
class GroShaders(unittest.TestCase):
    def test_cache_members_decode_in_romfs_image_and_deduplicate(self):
        import romfs_image

        def record(bound, footer):
            # SMOL-V v0 encoding of OpCapability Shader, followed by the engine footer.
            return struct.pack('<4s5I', b'LOMS', 0x10000, 0, bound, 0, 28) + b'\x91\x02\x01' + bytes([footer, 0, 0, 0])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'RomFS'; root.mkdir()
            cache = root / 'shaders.gro'
            with zipfile.ZipFile(cache, 'w', zipfile.ZIP_DEFLATED) as archive:
                archive.writestr('ShaderCache/VLK-SPV/first.shc', record(1, 1))
                archive.writestr('ShaderCache/VLK-SPV/same.shc', record(1, 2))
                archive.writestr('ShaderCache/VLK-SPV/second.shc', record(2, 3))
                archive.writestr('ShaderCache/VLK-SPV/ignored.shc', b'ZIPO' + bytes(30))
                archive.writestr('assets/ignored.shc', record(3, 4))
            with zipfile.ZipFile(root / 'pipelines.gro', 'w') as archive:
                archive.writestr('ShaderCache/VLK-SPV/pc.shc', b'ZIPO' + bytes(30))
            image = Path(tmp) / 'RomFS.img'
            romfs_image.pack(root, image)

            self.assertEqual([Path(path).name for path in vs.spirv_files(str(image))], ['shaders.gro'])
            expected = []
            for name, bound in (('first', 1), ('second', 2)):
                data = struct.pack('<7I', vs.MAGIC, 0x10000, 0, bound, 0, 0x20011, 1)
                expected.append((hashlib.sha256(data).hexdigest()[:16], f'/shaders.gro!ShaderCache/VLK-SPV/{name}.shc', data))
            self.assertEqual(list(vs.spirv_sources([str(image)])), expected)

            with zipfile.ZipFile(cache, 'a') as archive:
                archive.writestr('ShaderCache/VLK-SPV/bad.shc', b'LOMS' + bytes(30))
            with self.assertRaisesRegex(ValueError, r'bad\.shc: SMOL-V decoder rejected the shader'):
                list(vs.spirv_sources([str(root)]))


class FslShaders(unittest.TestCase):
    @staticmethod
    def pack_fsl(modules, *, header_size=36, gap=0):
        header = bytearray(header_size)
        header[:4] = b'@FSL'
        struct.pack_into('<I', header, 4, len(modules))
        offset = header_size + 24 * len(modules) + gap
        table = bytearray()
        body = bytearray(gap)
        for index, module in enumerate(modules):
            table += struct.pack('<QQQ', index, offset, len(module))
            body += module
            offset += len(module)
        return bytes(header + table + body)

    def test_extracts_single_and_multi_derivative_containers_across_header_versions(self):
        first = spirv_with_bindings([(1, 0, 0)])
        second = spirv_with_bindings([(1, 0, 1)])
        self.assertEqual(list(vs.fsl_modules(self.pack_fsl([first]))), [(60, first)])
        self.assertEqual(
            list(vs.fsl_modules(self.pack_fsl([first, second]))),
            [(84, first), (84 + len(first), second)],
        )
        self.assertEqual(list(vs.fsl_modules(self.pack_fsl([first], gap=4))), [(64, first)])
        self.assertEqual(list(vs.fsl_modules(self.pack_fsl([first], header_size=12))), [(36, first)])
        self.assertEqual(
            list(vs.fsl_modules(self.pack_fsl([first, second], header_size=12))),
            [(60, first), (60 + len(first), second)],
        )

    def test_rejects_malformed_and_non_spirv_containers(self):
        valid = spirv_with_bindings([(1, 0, 0)])
        second = spirv_with_bindings([(1, 0, 1)])
        one = self.pack_fsl([valid])
        two = self.pack_fsl([valid, second])

        high_offset = bytearray(one)
        struct.pack_into('<Q', high_offset, 44, (1 << 32) | 60)
        high_size = bytearray(one)
        struct.pack_into('<Q', high_size, 52, (1 << 32) | len(valid))
        low_offset = bytearray(one)
        struct.pack_into('<Q', low_offset, 44, 20)
        overlap = bytearray(two)
        struct.pack_into('<Q', overlap, 68, 84)
        unaligned = bytearray(one)
        struct.pack_into('<Q', unaligned, 52, len(valid) - 1)
        huge_count = bytearray(one)
        struct.pack_into('<I', huge_count, 4, 0xffffffff)

        bad_cases = [
            b'XXXX' + one[4:],
            b'@FSL',
            self.pack_fsl([]),
            bytes(huge_count),
            bytes(high_offset),
            bytes(high_size),
            bytes(low_offset),
            bytes(overlap),
            one[:-4],
            bytes(unaligned),
            self.pack_fsl([valid + b'\0\0\0\0']),
            self.pack_fsl([b'DXBC' + bytes(40)]),
        ]
        for data in bad_cases:
            self.assertEqual(list(vs.fsl_modules(data)), [])

    def test_discovers_deduplicates_and_reads_romfs_image(self):
        import romfs_image

        first = spirv_with_bindings([(1, 0, 0)])
        second = spirv_with_bindings([(1, 0, 1)])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'RomFS'; root.mkdir()
            (root / 'one.frag').write_bytes(self.pack_fsl([first, second]))
            (root / 'two.vert').write_bytes(self.pack_fsl([first], header_size=12))
            (root / 'bad.frag').write_bytes(self.pack_fsl([b'DXBC' + bytes(40)]))
            (root / 'plain.spv').write_bytes(first)
            image = Path(tmp) / 'RomFS.img'
            romfs_image.pack(root, image)

            for source in (str(root), str(image)):
                inputs = sorted((Path(path).name, kind) for path, kind in vs.spirv_inputs(source))
                self.assertEqual(inputs, [('one.frag', 'fsl'), ('plain.spv', 'spirv'), ('two.vert', 'fsl')])
                found = list(vs.spirv_sources([source]))
                self.assertEqual(
                    found,
                    [
                        (hashlib.sha256(first).hexdigest()[:16], f'/one.frag@{84:#x}', first),
                        (hashlib.sha256(second).hexdigest()[:16], f'/one.frag@{84 + len(first):#x}', second),
                    ],
                )


def translate_file(path, tmp):
    data = Path(path).read_bytes()
    key = hashlib.sha256(data).hexdigest()[:16]
    return vs.one((key, '/' + Path(path).name, data), tmp)


GEOMETRY_VIEWPORT = '''OpCapability Geometry
OpCapability MultiViewport
OpMemoryModel Logical GLSL450
OpEntryPoint Geometry %main "main" %pos_in %route_in %pos_out %route_out
OpExecutionMode %main Triangles
OpExecutionMode %main OutputTriangleStrip
OpExecutionMode %main OutputVertices 3
OpExecutionMode %main Invocations 1
OpDecorate %pos_in BuiltIn Position
OpDecorate %route_in Location 1
OpDecorate %pos_out BuiltIn Position
OpDecorate %route_out BuiltIn ViewportIndex
%void = OpTypeVoid
%fn = OpTypeFunction %void
%bool = OpTypeBool
%uint = OpTypeInt 32 0
%int = OpTypeInt 32 1
%float = OpTypeFloat 32
%vec = OpTypeVector %float 4
%zero = OpConstant %int 0
%one = OpConstant %int 1
%three = OpConstant %int 3
%pos_array = OpTypeArray %vec %three
%route_array = OpTypeArray %uint %three
%pos_in_p = OpTypePointer Input %pos_array
%route_in_p = OpTypePointer Input %route_array
%vertex_p = OpTypePointer Input %vec
%instance_p = OpTypePointer Input %uint
%pos_out_p = OpTypePointer Output %vec
%route_out_p = OpTypePointer Output %uint
%pos_in = OpVariable %pos_in_p Input
%route_in = OpVariable %route_in_p Input
%pos_out = OpVariable %pos_out_p Output
%route_out = OpVariable %route_out_p Output
%main = OpFunction %void None %fn
%entry = OpLabel
OpBranch %loop
%loop = OpLabel
%i = OpPhi %int %zero %entry %next %emit
%more = OpSLessThan %bool %i %three
OpLoopMerge %done %emit None
OpBranchConditional %more %emit %done
%emit = OpLabel
%pv = OpAccessChain %vertex_p %pos_in %i
%rv = OpAccessChain %instance_p %route_in %i
%p = OpLoad %vec %pv
%r = OpLoad %uint %rv
OpStore %pos_out %p
OpStore %route_out %r
OpEmitVertex
%next = OpIAdd %int %i %one
OpBranch %loop
%done = OpLabel
OpReturn
OpFunctionEnd
'''

VERTEX_VIEWPORT = '''OpCapability Shader
OpMemoryModel Logical GLSL450
OpEntryPoint Vertex %main "main" %instance %position %route
OpDecorate %instance BuiltIn InstanceIndex
OpDecorate %position BuiltIn Position
OpDecorate %route Location 1
%void = OpTypeVoid
%fn = OpTypeFunction %void
%uint = OpTypeInt 32 0
%float = OpTypeFloat 32
%vec = OpTypeVector %float 4
%zero = OpConstant %float 0
%one = OpConstant %float 1
%pos = OpConstantComposite %vec %zero %zero %zero %one
%uint_in = OpTypePointer Input %uint
%uint_out = OpTypePointer Output %uint
%vec_out = OpTypePointer Output %vec
%instance = OpVariable %uint_in Input
%route = OpVariable %uint_out Output
%position = OpVariable %vec_out Output
%main = OpFunction %void None %fn
%entry = OpLabel
%index = OpLoad %uint %instance
OpStore %route %index
OpStore %position %pos
OpReturn
OpFunctionEnd
'''


class VkShaders(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(shutil.which('spirv-as'), 'spirv-as required to assemble the test shaders')
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)

    def assemble(self, asm):
        spv = self.tmp / 'shader.spv'
        subprocess.run(['spirv-as', '--target-env', 'vulkan1.1', '-o', str(spv), '-'], input=asm, text=True, check=True)
        subprocess.run(['spirv-val', '--target-env', 'vulkan1.1', str(spv)], check=True)
        return spv

    def translate(self, asm):
        """vk_shaders.one() on the assembled shader: (key, stage, resource rows, [MSL text of each variant])"""
        spv = self.assemble(asm)
        out = self.tmp / 'out'; out.mkdir(exist_ok=True)
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', ResourceWarning)   # the tool leaves its files to be closed at collection
            key, stage, res, msls, _ = translate_file(spv, str(out))
        self.assertEqual(key, hashlib.sha256(spv.read_bytes()).hexdigest()[:16])
        return key, stage, res, [Path(m).read_text() for m in msls]

    def test_geometry_pass_through_or_reordered_position(self):
        _, stage, resources, srcs = self.translate(GEOMETRY_VIEWPORT)
        self.assertEqual((stage, resources, srcs), ('geomvp:1', [], []))
        spv = self.assemble(GEOMETRY_VIEWPORT.replace('%pos_in %i', '%pos_in %zero'))
        self.assertEqual(translate_file(spv, str(self.tmp)), 'geom')

    def test_viewport_variant_requires_an_instance_uniform_index(self):
        key, _, _, srcs = self.translate(VERTEX_VIEWPORT)
        self.assertEqual(len(srcs), 2)
        self.assertIn('[[user(locn1)]]', srcs[0])
        self.assertIn('[[viewport_array_index]]', srcs[1])
        self.assertIn(f'vk_{key}_vp1(', srcs[1])
        self.assertEqual(len(self.translate(VERTEX_VIEWPORT.replace('BuiltIn InstanceIndex', 'BuiltIn VertexIndex'))[3]), 1)

    def test_same_entry_name_in_vertex_and_fragment(self):
        asm = VERTEX_VIEWPORT.replace('OpDecorate %instance', 'OpEntryPoint Fragment %fragment "main" %color\n'
                                      'OpExecutionMode %fragment OriginUpperLeft\nOpDecorate %color Location 1\nOpDecorate %instance', 1)
        asm = asm.replace('%main = OpFunction', '%color = OpVariable %vec_out Output\n%main = OpFunction')
        asm += '%fragment = OpFunction %void None %fn\n%fragment_entry = OpLabel\nOpStore %color %pos\nOpReturn\nOpFunctionEnd\n'
        path = self.assemble(asm)
        data = path.read_bytes()
        key = hashlib.sha256(data).hexdigest()[:16]
        rows = vs.module_entries((key, str(path), data), str(self.tmp))
        self.assertEqual([(k, row[1]) for k, _, row in rows], [(key, 'vert'), (key, 'frag')])
        self.assertEqual(rows[0][1], rows[1][1])
        vert, frag = [Path(row[3][0]).read_text() for _, _, row in rows]
        self.assertEqual(vert.count('[[user(locn1)]]'), 1)
        self.assertIn('[[position]]', vert)
        self.assertIn('[[color(1)]]', frag)
        self.assertNotIn('[[position]]', frag)

    def test_hovercraft_archive_reads_only_whole_shader_records(self):
        import zlib
        from hovercraft import RECORD

        data = self.assemble(VERTEX_VIEWPORT).read_bytes()
        def record(name, payload, size=None):
            if size is None: size = len(payload)
            return RECORD + bytes(12) + struct.pack('<HHH', len(name), size >> 16, size & 0xffff) + name + payload

        path = self.tmp / 'title.dtz'
        valid = record(b'vertex.spv\0', data)
        path.write_bytes(zlib.compress(record(b'metadata.cfg\0', b'{}') + valid +
                                       record(b'truncated.spv\0', data, len(data) + 4)))
        self.assertEqual([blob for _, blob in vs.embedded_modules(str(path), 'dtz')], [data])

    def test_viewport_variant_preserves_unsigned_bone_indices(self):
        asm = VERTEX_VIEWPORT.replace('%position %route', '%position %route %bones', 1)
        asm = asm.replace('OpDecorate %instance', 'OpName %bones "a_indices"\nOpDecorate %bones Location 2\nOpDecorate %instance', 1)
        asm = asm.replace('%uint = OpTypeInt 32 0', '%uint = OpTypeInt 32 0\n%int = OpTypeInt 32 1\n%int_in = OpTypePointer Input %int')
        asm = asm.replace('%pos = OpConstantComposite %vec %zero %zero %zero %one', '%bones = OpVariable %int_in Input')
        asm = asm.replace('OpStore %position %pos', '%index_data = OpLoad %int %bones\n%x = OpConvertSToF %float %index_data\n'
                          '%pos = OpCompositeConstruct %vec %x %zero %zero %one\nOpStore %position %pos')
        data = self.assemble(asm).read_bytes()
        key = hashlib.sha256(data).hexdigest()[:16]
        _, _, _, msls, _ = vs.one((key, '/synthetic.material.bin@0x0', data), str(self.tmp))
        self.assertEqual(len(msls), 2)
        combined = (self.tmp / f'{key}_vp1.metal').read_text()
        self.assertIn('uint a_indices [[attribute(2)]]', combined)
        self.assertIn('int(in.a_indices)', combined)
        self.assertIn('[[viewport_array_index]]', combined)

    def test_entry_point_of_an_hlsl_shader(self):   # DXC names it PSMain (or ps_*), spirv-cross renames that one to vk_<key>
        key, stage, _, srcs = self.translate(fragment(entry='PSMain'))
        self.assertEqual(stage, 'frag')
        self.assertEqual(len(srcs), 1)
        self.assertIn('fragment ', srcs[0]); self.assertIn(f'vk_{key}(', srcs[0])
        self.assertNotIn('PSMain', srcs[0])

    def test_entry_point_named_main(self):   # GLSL's name keeps working
        key, _, _, srcs = self.translate(fragment())
        self.assertIn(f'vk_{key}(', srcs[0])

    def test_named_entry_point_preserves_1d_lowering(self):
        _, _, res, srcs = self.translate('''OpCapability Shader
OpCapability Sampled1D
OpMemoryModel Logical GLSL450
OpEntryPoint Fragment %main "PSMain" %color
OpExecutionMode %main OriginUpperLeft
OpDecorate %color Location 0
OpDecorate %tex DescriptorSet 0
OpDecorate %tex Binding 0
%void = OpTypeVoid
%fn = OpTypeFunction %void
%float = OpTypeFloat 32
%rgba = OpTypeVector %float 4
%x = OpConstant %float 0.25
%out = OpTypePointer Output %rgba
%image = OpTypeImage %float 1D 0 0 0 1 Unknown
%sampled = OpTypeSampledImage %image
%uniform = OpTypePointer UniformConstant %sampled
%color = OpVariable %out Output
%tex = OpVariable %uniform UniformConstant
%main = OpFunction %void None %fn
%body = OpLabel
%sampler = OpLoad %sampled %tex
%value = OpImageSampleImplicitLod %rgba %sampler %x
OpStore %color %value
OpReturn
OpFunctionEnd
''')
        self.assertEqual(res, ['c:0.0=0'])
        self.assertIn('texture2d<float>', srcs[0])
        self.assertIn('float2(0.25, 0.5)', srcs[0])

    def test_argument_ids_for_adjacent_vulkan_bindings(self):
        _, _, resources, sources = self.translate('''OpCapability Shader
OpMemoryModel Logical GLSL450
OpEntryPoint Fragment %main "main" %color
OpExecutionMode %main OriginUpperLeft
OpName %textures "images"
OpName %sampler "imageSampler"
OpDecorate %textures DescriptorSet 0
OpDecorate %textures Binding 0
OpDecorate %sampler DescriptorSet 0
OpDecorate %sampler Binding 1
OpDecorate %color Location 0
%void = OpTypeVoid
%fn = OpTypeFunction %void
%float = OpTypeFloat 32
%float2 = OpTypeVector %float 2
%float4 = OpTypeVector %float 4
%uint = OpTypeInt 32 0
%n39 = OpConstant %uint 39
%n40 = OpConstant %uint 40
%half = OpConstant %float 0.5
%uv = OpConstantComposite %float2 %half %half
%image = OpTypeImage %float 2D 0 0 0 1 Unknown
%array = OpTypeArray %image %n40
%sampler_type = OpTypeSampler
%sampled = OpTypeSampledImage %image
%array_ptr = OpTypePointer UniformConstant %array
%image_ptr = OpTypePointer UniformConstant %image
%sampler_ptr = OpTypePointer UniformConstant %sampler_type
%out_ptr = OpTypePointer Output %float4
%textures = OpVariable %array_ptr UniformConstant
%sampler = OpVariable %sampler_ptr UniformConstant
%color = OpVariable %out_ptr Output
%main = OpFunction %void None %fn
%entry = OpLabel
%a = OpAccessChain %image_ptr %textures %n39
%t = OpLoad %image %a
%s = OpLoad %sampler_type %sampler
%ts = OpSampledImage %sampled %t %s
%c = OpImageSampleImplicitLod %float4 %ts %uv
OpStore %color %c
OpReturn
OpFunctionEnd
''')
        self.assertEqual(resources, ['T:0.0=0*40@0', 'S:0.1=0@40'])
        self.assertIn('images [[id(0)]]', sources[0])
        self.assertIn('imageSampler [[id(40)]]', sources[0])

    def test_push_constant_under_dxcs_type_name(self):   # type.PushConstant.RootConstants: spirv-cross writes it type_PushConstant_RootConstants
        _, _, res, srcs = self.translate(fragment(pc_type='type.PushConstant.RootConstants', ubo=True))
        self.assertEqual(res, ['u:0.0=0', 'p:0.0=1'])
        self.assertIn('constant type_PushConstant_RootConstants& pc [[buffer(1)]]', srcs[0])

    def test_push_constant_under_a_plain_type_name(self):   # GLSL's type name is already an identifier
        _, _, res, srcs = self.translate(fragment(pc_type='PushBlock', ubo=True))
        self.assertEqual(res, ['u:0.0=0', 'p:0.0=1'])
        self.assertIn('constant PushBlock& pc [[buffer(1)]]', srcs[0])

    def test_dual_source_variant_for_outputs_of_one_type(self):   # Super Mario Galaxy's GX shaders: two vec4 outputs, the second the blend source
        key, _, _, srcs = self.translate(fragment(outs=('v4float', 'v4float')))
        self.assertEqual(len(srcs), 2)
        self.assertIn(f'vk_{key}_d(', srcs[1]); self.assertIn('[[color(0), index(1)]]', srcs[1])
        self.assertNotIn('index(1)', srcs[0])

    def test_no_dual_source_variant_for_a_second_target_of_another_type(self):
        _, _, _, srcs = self.translate(fragment(outs=('v4float', 'v2float')))
        self.assertEqual(len(srcs), 1)
        self.assertIn('[[color(1)]]', srcs[0])

    def test_no_dual_source_variant_for_a_single_output(self):
        self.assertEqual(len(self.translate(fragment())[3]), 1)

    def test_no_dual_source_variant_past_two_outputs(self):
        self.assertEqual(len(self.translate(fragment(outs=('v4float', 'v4float', 'v4float')))[3]), 1)

    def test_texel_buffer_is_a_native_texture_buffer(self):   # Re:ZERO's ClusteredLight kernel: the host binds a buffer texture, the MSL must declare one
        asm = '''OpCapability Shader
OpCapability SampledBuffer
OpMemoryModel Logical GLSL450
OpEntryPoint GLCompute %main "main"
OpExecutionMode %main LocalSize 8 1 1
OpName %lights "lights"
OpDecorate %lights DescriptorSet 0
OpDecorate %lights Binding 0
OpDecorate %SB Block
OpMemberDecorate %SB 0 Offset 0
OpDecorate %out DescriptorSet 0
OpDecorate %out Binding 1
%void = OpTypeVoid
%fn = OpTypeFunction %void
%uint = OpTypeInt 32 0
%int = OpTypeInt 32 1
%v4uint = OpTypeVector %uint 4
%int0 = OpConstant %int 0
%uint5 = OpConstant %uint 5
%img = OpTypeImage %uint Buffer 0 0 0 1 Unknown
%img_p = OpTypePointer UniformConstant %img
%lights = OpVariable %img_p UniformConstant
%SB = OpTypeStruct %v4uint
%sb_p = OpTypePointer StorageBuffer %SB
%out = OpVariable %sb_p StorageBuffer
%m_p = OpTypePointer StorageBuffer %v4uint
%main = OpFunction %void None %fn
%entry = OpLabel
%i = OpLoad %img %lights
%t = OpImageFetch %v4uint %i %uint5
%dst = OpAccessChain %m_p %out %int0
OpStore %dst %t
OpReturn
OpFunctionEnd
'''
        _, stage, _, srcs = self.translate(asm)
        self.assertEqual(stage, 'comp:8,1,1')
        self.assertIn('texture_buffer<uint> lights', srcs[0])
        self.assertNotIn('spvTexelBufferCoord', srcs[0])


class ShaderTable(unittest.TestCase):
    def test_tessellation_interface_checks_locations_and_metal_alignment(self):
        producer = 'struct hull {\n    float2 uv;\n    spvUnsafeArray<float4, 2> lighting;\n};'
        consumer = 'struct domain {\n    float2 texcoord;\n    spvUnsafeArray<float4, 2> inputs;\n};'
        out = vs.tess_layout(producer, 'hull', [{'name': 'uv', 'location': 0}, {'name': 'lighting', 'location': 1}])
        assert out is not None
        self.assertEqual(out[0], 48)
        self.assertEqual(out, vs.tess_layout(consumer, 'domain', [{'name': 'texcoord', 'location': 0}, {'name': 'inputs', 'location': 1}]))
        self.assertNotEqual(out, vs.tess_layout(consumer, 'domain', [{'name': 'texcoord', 'location': 0}, {'name': 'inputs', 'location': 2}]))
        self.assertIsNone(vs.tess_layout(consumer, 'domain', [{'name': 'texcoord', 'location': 0}]))

    # T20: losing array kinds or offset rows breaks bindless lookup; a wrong stage or local size breaks compute dispatch.
    def test_argument_arrays_dynamic_offsets_and_discrete_sets(self):
        reflection = {
            'entryPoints': [{'name': 'PSMain', 'mode': 'frag'}],
            'separate_images': [
                {'set': 1, 'binding': 0, 'array': [512], 'name': 'textures'},
                {'set': 3, 'binding': 0, 'array': [20], 'name': 'smallArray'},
            ],
            'separate_samplers': [{'set': 0, 'binding': 0, 'array': [64], 'name': 'samplers'}],
            'ubos': [
                {'set': 0, 'binding': 80, 'name': 'dynamicUniform'},
                {'set': 2, 'binding': 0, 'name': 'ordinaryUniform'},
            ],
        }
        bindings = [(10, 1, 0), (11, 0, 0), (12, 0, 80), (13, 2, 0), (14, 3, 0)]
        msl = """struct Ubo { uint value; };\nstruct spvDescriptorSetBuffer0 { array<sampler, 64> samplers [[id(0)]]; device const uint* dynamicUniform [[id(64)]]; };\nstruct spvDescriptorSetBuffer1 { array<texture2d<float>, 512> textures [[id(0)]]; };\nfragment float4 PSMain(constant Ubo& ordinaryUniform [[buffer(0)]], constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(1)]], constant spvDescriptorSetBuffer1& spvDescriptorSet1 [[buffer(2)]], constant uint* spvDynamicOffsets [[buffer(3)]], texture2d<float> smallTexture [[texture(0)]]) { auto dynamic = spvDescriptorSet0.dynamicUniform + spvDynamicOffsets[0]; return float4(float(dynamic[0])); }\n"""
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'bindless.spv'
            path.write_bytes(spirv_with_bindings(bindings))

            def cross(args, **kwargs):
                if '--reflect' in args:
                    return SimpleNamespace(stdout=json.dumps(reflection), stderr='', returncode=0)
                name = args[args.index('--rename-entry-point') + 2]
                output = Path(args[args.index('--output') + 1])
                output.write_text(msl.replace('PSMain', name))
                return SimpleNamespace(stdout='', stderr='', returncode=0)

            with patch.object(vs.subprocess, 'run', side_effect=cross) as run:
                row = translate_file(path, td)

        self.assertEqual(row[1], 'frag')
        self.assertEqual(set(row[2]), {
            'S:0.0=1*64@0', 'T:1.0=2*512@0', 'U:0.80=1@64', 'u:2.0=0', 't:3.0=0*20', 'q:0.0=3', 'o:0.80=0',
        })
        command = run.call_args_list[1].args[0]
        self.assertIn('--msl-argument-buffers', command)
        tier = command.index('--msl-argument-buffer-tier')
        self.assertEqual(command[tier + 1], '1')
        dynamic = command.index('--msl-dynamic-buffer')
        self.assertEqual(command[dynamic + 1:dynamic + 3], ['0', '64'])
        discrete = [command[i + 1] for i, arg in enumerate(command) if arg == '--msl-discrete-descriptor-set']
        self.assertEqual(discrete, ['2', '3', '4', '5', '6', '7'])
        self.assertIn('PSMain', command)

    def test_compute_local_size_and_specialization_skip(self):
        with tempfile.TemporaryDirectory() as td:
            fixed = Path(td) / 'compute.spv'
            fixed.write_bytes(spirv_with_bindings([]))
            specialized = Path(td) / 'specialized.spv'
            specialized.write_bytes(spirv_with_bindings([(9, 0, 1)]))
            fixed_reflection = {'entryPoints': [{'name': 'CSMain', 'mode': 'comp', 'workgroup_size': [8, 8, 1]}]}
            spec_reflection = {'entryPoints': [{'name': 'CSMain', 'mode': 'comp', 'workgroup_size': [8, 8, 1], 'workgroup_size_is_spec_constant_id': [True, False, False]}]}

            reflect_index = 0
            def cross(args, **kwargs):
                nonlocal reflect_index
                if '--reflect' in args:
                    reflection = fixed_reflection if reflect_index == 0 else spec_reflection
                    reflect_index += 1
                    return SimpleNamespace(stdout=json.dumps(reflection), stderr='', returncode=0)
                name = args[args.index('--rename-entry-point') + 2]
                output = Path(args[args.index('--output') + 1])
                output.write_text(f'kernel void {name}() {{ }}\n')
                return SimpleNamespace(stdout='', stderr='', returncode=0)

            with patch.object(vs.subprocess, 'run', side_effect=cross) as run:
                row = translate_file(fixed, td)
                skipped = translate_file(specialized, td)

        self.assertEqual(row[1], 'comp:8,8,1')
        self.assertEqual(skipped, 'comp with a local size from specialization constants')
        self.assertEqual(run.call_count, 3, 'the specialized-size module must not be translated')
        self.assertIn('comp', run.call_args_list[1].args[0])
        self.assertNotIn('--msl', run.call_args_list[2].args[0])

    def test_aliased_bindings_get_distinct_slots(self):
        with tempfile.TemporaryDirectory() as td:
            spv = Path(td) / 'aliased.spv'
            spv.write_bytes(spirv_with_bindings([(10, 2, 0), (11, 2, 0), (12, 2, 0), (20, 3, 0)]))
            reflection = {
                'entryPoints': [{'name': 'main', 'mode': 'frag'}],
                'textures': [
                    {'type': 'sampler2D', 'name': '_10', 'set': 2, 'binding': 0},
                    {'type': 'sampler2D', 'name': '_11', 'set': 2, 'binding': 0},
                    {'type': 'sampler2D', 'name': '_12', 'set': 2, 'binding': 0},
                ],
                'ubos': [{'type': '_U', 'name': '_20', 'set': 3, 'binding': 0}],
            }
            rewritten_bindings = {}

            def cross(args, **kwargs):
                if '--reflect' in args:
                    return SimpleNamespace(stdout=json.dumps(reflection), stderr='', returncode=0)
                in_spv = Path(args[1]).read_bytes()
                words = list(struct.unpack(f'<{len(in_spv) // 4}I', in_spv))
                dec = vs.decorations(words)
                rewritten_bindings.update({vid: d['binding'] for vid, d in dec.items()})
                name = args[args.index('--rename-entry-point') + 2]
                output = Path(args[args.index('--output') + 1])
                output.write_text(
                    f'fragment void {name}(constant int& u [[buffer(0)]], '
                    f'texture2d<float> a [[texture({dec[10]["binding"]})]], '
                    f'texture2d<float> b [[texture({dec[11]["binding"]})]], '
                    f'texture2d<float> c [[texture({dec[12]["binding"]})]], '
                    f'sampler sa [[sampler({dec[10]["binding"]})]], '
                    f'sampler sb [[sampler({dec[11]["binding"]})]], '
                    f'sampler sc [[sampler({dec[12]["binding"]})]]) {{ }}\n'
                )
                return SimpleNamespace(stdout='', stderr='', returncode=0)

            with patch.object(vs.subprocess, 'run', side_effect=cross):
                row = translate_file(spv, td)

        self.assertEqual(row[1], 'frag')
        self.assertEqual((rewritten_bindings[10], rewritten_bindings[11], rewritten_bindings[12]), (0, 1, 2))
        self.assertEqual(row[2], ['c:2.0=0', 'c:2.0=1', 'c:2.0=2', 'u:3.0=0'])


@unittest.skipUnless(shutil.which('spirv-as'), 'geometry shader tests need spirv-as')
class GeomMeshLowering(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def assemble(self, asm):
        out = self.tmp / f'{hashlib.sha256(asm.encode()).hexdigest()[:12]}.spv'
        subprocess.run(['spirv-as', '--target-env', 'vulkan1.0', '-o', str(out)],
                       input=asm, text=True, check=True)
        return out

    def test_point_and_line_geometry_lower_to_valid_mesh_msl(self):
        import vk_geom
        point_gs = '''OpCapability Geometry
OpMemoryModel Logical GLSL450
OpEntryPoint Geometry %main "main" %gl_in %out_v %out_col %in_col
OpExecutionMode %main InputPoints
OpExecutionMode %main Invocations 1
OpExecutionMode %main OutputTriangleStrip
OpExecutionMode %main OutputVertices 4
OpDecorate %PC Block
OpMemberDecorate %PC 0 Offset 0
OpDecorate %PV Block
OpMemberDecorate %PV 0 BuiltIn Position
OpDecorate %PVO Block
OpMemberDecorate %PVO 0 BuiltIn Position
OpDecorate %in_col Location 0
OpDecorate %out_col Location 0
%void = OpTypeVoid
%fn = OpTypeFunction %void
%float = OpTypeFloat 32
%uint = OpTypeInt 32 0
%int = OpTypeInt 32 1
%v4f = OpTypeVector %float 4
%u1 = OpConstant %uint 1
%i0 = OpConstant %int 0
%f0 = OpConstant %float 0.0
%PC = OpTypeStruct %float
%p_pc = OpTypePointer PushConstant %PC
%p_pcf = OpTypePointer PushConstant %float
%pc = OpVariable %p_pc PushConstant
%PV = OpTypeStruct %v4f
%a_pv = OpTypeArray %PV %u1
%p_in_apv = OpTypePointer Input %a_pv
%p_in_v4 = OpTypePointer Input %v4f
%gl_in = OpVariable %p_in_apv Input
%a_v4 = OpTypeArray %v4f %u1
%p_in_av4 = OpTypePointer Input %a_v4
%in_col = OpVariable %p_in_av4 Input
%PVO = OpTypeStruct %v4f
%p_out_pv = OpTypePointer Output %PVO
%p_out_v4 = OpTypePointer Output %v4f
%out_v = OpVariable %p_out_pv Output
%out_col = OpVariable %p_out_v4 Output
%main = OpFunction %void None %fn
%entry = OpLabel
%hp = OpAccessChain %p_pcf %pc %i0
%h = OpLoad %float %hp
%nh = OpFNegate %float %h
%pp = OpAccessChain %p_in_v4 %gl_in %i0 %i0
%pos = OpLoad %v4f %pp
%cp = OpAccessChain %p_in_v4 %in_col %i0
%col = OpLoad %v4f %cp
%d0 = OpCompositeConstruct %v4f %nh %nh %f0 %f0
%d1 = OpCompositeConstruct %v4f %nh %h %f0 %f0
%d2 = OpCompositeConstruct %v4f %h %nh %f0 %f0
%d3 = OpCompositeConstruct %v4f %h %h %f0 %f0
%op = OpAccessChain %p_out_v4 %out_v %i0
%p0 = OpFAdd %v4f %pos %d0
OpStore %op %p0
OpStore %out_col %col
OpEmitVertex
%p1 = OpFAdd %v4f %pos %d1
OpStore %op %p1
OpStore %out_col %col
OpEmitVertex
%p2 = OpFAdd %v4f %pos %d2
OpStore %op %p2
OpStore %out_col %col
OpEmitVertex
%p3 = OpFAdd %v4f %pos %d3
OpStore %op %p3
OpStore %out_col %col
OpEmitVertex
OpEndPrimitive
OpReturn
OpFunctionEnd
'''
        data = self.assemble(point_gs).read_bytes()
        words = list(struct.unpack(f'<{len(data) // 4}I', data))
        mesh_words, info = vk_geom.lower_geometry_to_mesh(words)
        self.assertIsNotNone(mesh_words, info)
        self.assertEqual((info.in_verts, info.out_kind, info.max_verts, info.max_prims, info.invocations),
                         (1, 'triangles', 4, 2, 1))
        if shutil.which('spirv-val'):
            out_spv = self.tmp / 'mesh.spv'
            out_spv.write_bytes(struct.pack(f'<{len(mesh_words)}I', *mesh_words))
            r = subprocess.run(['spirv-val', '--target-env', 'vulkan1.2', str(out_spv)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)

        key = hashlib.sha256(data).hexdigest()[:16]
        _, field, res, msls, _ = vs.one((key, '/pt.spv', data), str(self.tmp), has_geom=True)
        self.assertEqual(field, 'geom:1,3,4,2,1')
        self.assertEqual(res, ['p:0.0=0'])
        self.assertEqual(len(msls), 1)
        src = Path(msls[0]).read_text()
        self.assertIn('[[mesh]]', src)
        self.assertIn('[[buffer(28)]]', src)
        self.assertIn('[[buffer(29)]]', src)
        self.assertIn('static inline void spvSetMeshOutputsEXT(', src)
        self.assertIn('-(spvV.gl_Position.y)', src)
        self.assertIn('topology::triangle', src)
        self.assertIn('>= 2u', src)
        self.assertNotIn('<= 2u', src)

    def test_geometry_output_line_strip_and_points_modes(self):
        import vk_geom
        cases = [
            ('InputLines', 2, 'OutputLineStrip', 'lines', 3, 'geom:2,2,4,3,1',
             'topology::line', '>= 1u', '<= 1u', 'gl_PrimitiveLineIndicesEXT'),
            ('InputPoints', 1, 'OutputPoints', 'points', 4, 'geom:1,1,4,4,1',
             'topology::point', '>= 0u', '<= 0u', 'gl_PrimitivePointIndicesEXT'),
        ]
        for in_mode, n_in, out_mode, out_kind, max_prims, want_field, want_topo, want_cmp, bad_cmp, want_idx in cases:
            asm = f'''OpCapability Geometry
OpMemoryModel Logical GLSL450
OpEntryPoint Geometry %main "main" %gl_in %out_v
OpExecutionMode %main {in_mode}
OpExecutionMode %main Invocations 1
OpExecutionMode %main {out_mode}
OpExecutionMode %main OutputVertices 4
OpDecorate %PV Block
OpMemberDecorate %PV 0 BuiltIn Position
OpDecorate %PVO Block
OpMemberDecorate %PVO 0 BuiltIn Position
%void = OpTypeVoid
%fn = OpTypeFunction %void
%float = OpTypeFloat 32
%uint = OpTypeInt 32 0
%int = OpTypeInt 32 1
%v4f = OpTypeVector %float 4
%u_in = OpConstant %uint {n_in}
%i0 = OpConstant %int 0
%PV = OpTypeStruct %v4f
%a_pv = OpTypeArray %PV %u_in
%p_in_apv = OpTypePointer Input %a_pv
%p_in_v4 = OpTypePointer Input %v4f
%gl_in = OpVariable %p_in_apv Input
%PVO = OpTypeStruct %v4f
%p_out_pv = OpTypePointer Output %PVO
%p_out_v4 = OpTypePointer Output %v4f
%out_v = OpVariable %p_out_pv Output
%main = OpFunction %void None %fn
%entry = OpLabel
%pp = OpAccessChain %p_in_v4 %gl_in %i0 %i0
%pos = OpLoad %v4f %pp
%op = OpAccessChain %p_out_v4 %out_v %i0
OpStore %op %pos
OpEmitVertex
OpStore %op %pos
OpEmitVertex
OpStore %op %pos
OpEmitVertex
OpStore %op %pos
OpEmitVertex
OpEndPrimitive
OpReturn
OpFunctionEnd
'''
            data = self.assemble(asm).read_bytes()
            words = list(struct.unpack(f'<{len(data) // 4}I', data))
            mesh_words, info = vk_geom.lower_geometry_to_mesh(words)
            self.assertIsNotNone(mesh_words, f'{out_mode}: {info}')
            self.assertEqual((info.in_verts, info.out_kind, info.max_verts, info.max_prims, info.invocations),
                             (n_in, out_kind, 4, max_prims, 1))
            if shutil.which('spirv-val'):
                out_spv = self.tmp / f'{out_mode}.spv'
                out_spv.write_bytes(struct.pack(f'<{len(mesh_words)}I', *mesh_words))
                r = subprocess.run(['spirv-val', '--target-env', 'vulkan1.2', str(out_spv)], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, f'{out_mode}: {r.stderr}')

            key = hashlib.sha256(data).hexdigest()[:16]
            _, field, _, msls, _ = vs.one((key, f'/{out_mode}.spv', data), str(self.tmp), has_geom=True)
            self.assertEqual(field, want_field)
            src = Path(msls[0]).read_text()
            self.assertIn(want_topo, src)
            self.assertIn(want_cmp, src)
            self.assertNotIn(bad_cmp, src)
            self.assertIn(want_idx, src)

    def test_vk_geom_spirv_constants_match_header(self):
        import vk_geom
        hdr = (REPO / 'dm/third_party/spirv-cross/spirv.hpp').read_text()
        enums = {}
        for kind, name, val in re.findall(
                r'\b(Op|Capability|ExecutionModel|ExecutionMode|StorageClass|Decoration|BuiltIn)([A-Za-z0-9_]+)\s*=\s*(\d+)',
                hdr):
            enums[(kind, name.lower())] = int(val)
        prefix_kind = {
            'OP_': 'Op',
            'CAP_': 'Capability',
            'EXEC_': 'ExecutionModel',
            'EM_': 'ExecutionMode',
            'SC_': 'StorageClass',
            'DEC_': 'Decoration',
            'BUILTIN_': 'BuiltIn',
        }
        aliases = {
            'primpointindicesext': 'primitivepointindicesext',
            'primlineindicesext': 'primitivelineindicesext',
            'primtriangleindicesext': 'primitivetriangleindicesext',
        }
        checked = 0
        for attr, val in vars(vk_geom).items():
            if not isinstance(val, int):
                continue
            for pfx, kind in prefix_kind.items():
                if attr.startswith(pfx):
                    stem = attr[len(pfx):].replace('_', '').lower()
                    stem = aliases.get(stem, stem)
                    self.assertIn((kind, stem), enums, f'missing spirv.hpp entry for {attr}')
                    self.assertEqual(val, enums[(kind, stem)], f'{attr} disagrees with spirv.hpp')
                    checked += 1
                    break
        self.assertGreaterEqual(checked, 60)

    def test_vertex_capture_layout_with_push_constants_and_geom(self):
        vert_asm = '''OpCapability Shader
OpMemoryModel Logical GLSL450
OpEntryPoint Vertex %main "main" %in_pos %out_pos %out_col
OpDecorate %UB Block
OpMemberDecorate %UB 0 Offset 0
OpDecorate %ub DescriptorSet 0
OpDecorate %ub Binding 0
OpDecorate %PC Block
OpMemberDecorate %PC 0 Offset 0
OpDecorate %in_pos Location 0
OpDecorate %out_pos BuiltIn Position
OpDecorate %out_col Location 0
%void = OpTypeVoid
%fn = OpTypeFunction %void
%float = OpTypeFloat 32
%int = OpTypeInt 32 1
%i0 = OpConstant %int 0
%v4f = OpTypeVector %float 4
%UB = OpTypeStruct %v4f
%p_ub = OpTypePointer Uniform %UB
%p_ub4 = OpTypePointer Uniform %v4f
%ub = OpVariable %p_ub Uniform
%PC = OpTypeStruct %v4f
%p_pc = OpTypePointer PushConstant %PC
%p_pc4 = OpTypePointer PushConstant %v4f
%pc = OpVariable %p_pc PushConstant
%p_in4 = OpTypePointer Input %v4f
%p_out4 = OpTypePointer Output %v4f
%in_pos = OpVariable %p_in4 Input
%out_pos = OpVariable %p_out4 Output
%out_col = OpVariable %p_out4 Output
%main = OpFunction %void None %fn
%entry = OpLabel
%a = OpLoad %v4f %in_pos
%up = OpAccessChain %p_ub4 %ub %i0
%uv = OpLoad %v4f %up
%pp = OpAccessChain %p_pc4 %pc %i0
%pv = OpLoad %v4f %pp
%pos = OpFAdd %v4f %a %uv
OpStore %out_pos %pos
OpStore %out_col %pv
OpReturn
OpFunctionEnd
'''
        data = self.assemble(vert_asm).read_bytes()
        key = hashlib.sha256(data).hexdigest()[:16]
        _, field, res, msls, _ = vs.one((key, '/v.spv', data), str(self.tmp), has_geom=True)
        self.assertEqual(res, ['u:0.0=0', 'p:0.0=1'])
        self.assertTrue(field.startswith('vert:g:32,'), field)
        self.assertEqual(len(msls), 2)
        tv = (self.tmp / f'{key}_tv.metal').read_text()
        self.assertIn('[[buffer(0)]]', tv)
        self.assertIn('[[buffer(1)]]', tv)
        self.assertIn('[[buffer(28)]]', tv)

    def test_unsupported_adjacency_geometry_returns_none(self):
        import vk_geom
        adj_gs = '''OpCapability Geometry
OpMemoryModel Logical GLSL450
OpEntryPoint Geometry %main "main"
OpExecutionMode %main InputLinesAdjacency
OpExecutionMode %main OutputTriangleStrip
OpExecutionMode %main OutputVertices 4
%void = OpTypeVoid
%fn = OpTypeFunction %void
%main = OpFunction %void None %fn
%entry = OpLabel
OpReturn
OpFunctionEnd
'''
        data = self.assemble(adj_gs).read_bytes()
        words = list(struct.unpack(f'<{len(data) // 4}I', data))
        mesh_words, _ = vk_geom.lower_geometry_to_mesh(words)
        self.assertIsNone(mesh_words)

    def test_precise_normalize_and_mac_relaxed_math(self):
        asm = '''OpCapability Shader
%ext = OpExtInstImport "GLSL.std.450"
OpMemoryModel Logical GLSL450
OpEntryPoint Fragment %main "main" %in_v %out_c
OpExecutionMode %main OriginUpperLeft
OpDecorate %in_v Location 0
OpDecorate %out_c Location 0
%void = OpTypeVoid
%fn = OpTypeFunction %void
%f32 = OpTypeFloat 32
%v3f = OpTypeVector %f32 3
%v4f = OpTypeVector %f32 4
%f0 = OpConstant %f32 0
%f1 = OpConstant %f32 1
%p_in = OpTypePointer Input %v3f
%p_out = OpTypePointer Output %v4f
%in_v = OpVariable %p_in Input
%out_c = OpVariable %p_out Output
%main = OpFunction %void None %fn
%entry = OpLabel
%v = OpLoad %v3f %in_v
%n = OpExtInst %v3f %ext Normalize %v
%m = OpExtInst %f32 %ext FMax %f0 %f1
%nx = OpCompositeExtract %f32 %n 0
%ny = OpCompositeExtract %f32 %n 1
%nz = OpCompositeExtract %f32 %n 2
%c = OpCompositeConstruct %v4f %nx %ny %nz %m
OpStore %out_c %c
OpReturn
OpFunctionEnd
'''
        spv = self.assemble(asm)
        data = spv.read_bytes()
        key = hashlib.sha256(data).hexdigest()[:16]
        _, _, _, msls, _ = vs.one((key, '/n.spv', data), str(self.tmp))
        src = Path(msls[0]).read_text()
        self.assertIn('precise::normalize(', src)
        self.assertNotIn('fast::normalize(', src)
        self.assertIn('precise::max(', src)

        seen_extra = []
        def fake_metallib(msl_files, out_dir, sdk, extra):
            Path(out_dir).mkdir(parents=True, exist_ok=True)
            seen_extra.append((sdk, list(extra)))
            lib = Path(out_dir) / 'vk_shaders.metallib'
            lib.write_bytes(b'MTLB')
            return str(lib)
        out_dir = self.tmp / 'out'
        with patch.object(sys, 'argv', ['vk_shaders.py', str(spv.parent), str(out_dir)]), \
             patch.object(vs, 'metallib', side_effect=fake_metallib):
            vs.main()
        self.assertEqual(len(seen_extra), 1)
        self.assertEqual(seen_extra[0][0], 'macosx')
        self.assertIn('-fmetal-math-mode=relaxed', seen_extra[0][1])

    def test_strips_helper_function_opname_collision(self):
        asm = '''OpCapability Shader
OpMemoryModel Logical GLSL450
OpEntryPoint Fragment %main "main" %out_c
OpExecutionMode %main OriginUpperLeft
OpName %main "main"
OpName %helper "length_squared(vf3;"
OpDecorate %out_c Location 0
%void = OpTypeVoid
%fn_void = OpTypeFunction %void
%f32 = OpTypeFloat 32
%v3f = OpTypeVector %f32 3
%v4f = OpTypeVector %f32 4
%p_fn_v3 = OpTypePointer Function %v3f
%fn_helper = OpTypeFunction %f32 %p_fn_v3
%p_out = OpTypePointer Output %v4f
%out_c = OpVariable %p_out Output
%f05 = OpConstant %f32 0.5
%f0 = OpConstant %f32 0
%f1 = OpConstant %f32 1
%cvec = OpConstantComposite %v3f %f05 %f05 %f0
%main = OpFunction %void None %fn_void
%entry = OpLabel
%arg = OpVariable %p_fn_v3 Function
OpStore %arg %cvec
%r = OpFunctionCall %f32 %helper %arg
%col = OpCompositeConstruct %v4f %r %f0 %f0 %f1
OpStore %out_c %col
OpReturn
OpFunctionEnd
%helper = OpFunction %f32 None %fn_helper
%p = OpFunctionParameter %p_fn_v3
%hl = OpLabel
%v = OpLoad %v3f %p
%d = OpDot %f32 %v %v
OpReturnValue %d
OpFunctionEnd
'''
        spv = self.assemble(asm)
        data = spv.read_bytes()
        key = hashlib.sha256(data).hexdigest()[:16]
        _, _, _, msls, _ = vs.one((key, '/len.spv', data), str(self.tmp))
        src = Path(msls[0]).read_text()
        self.assertNotIn('length_squared', src)
        self.assertIn('dot(', src)

    def test_skips_duplicate_fragment_input_locations(self):
        dup_asm = '''OpCapability Shader
OpMemoryModel Logical GLSL450
OpEntryPoint Fragment %main "main" %in0 %in1 %out_c
OpExecutionMode %main OriginUpperLeft
OpDecorate %in0 Location 0
OpDecorate %in1 Location 0
OpDecorate %out_c Location 0
%void = OpTypeVoid
%fn = OpTypeFunction %void
%f32 = OpTypeFloat 32
%v2f = OpTypeVector %f32 2
%v4f = OpTypeVector %f32 4
%p_in = OpTypePointer Input %v2f
%p_out = OpTypePointer Output %v4f
%in0 = OpVariable %p_in Input
%in1 = OpVariable %p_in Input
%out_c = OpVariable %p_out Output
%main = OpFunction %void None %fn
%entry = OpLabel
%a = OpLoad %v2f %in0
%b = OpLoad %v2f %in1
%ax = OpCompositeExtract %f32 %a 0
%ay = OpCompositeExtract %f32 %a 1
%bx = OpCompositeExtract %f32 %b 0
%by = OpCompositeExtract %f32 %b 1
%c = OpCompositeConstruct %v4f %ax %ay %bx %by
OpStore %out_c %c
OpReturn
OpFunctionEnd
'''
        spv = self.assemble(dup_asm)
        data = spv.read_bytes()
        key = hashlib.sha256(data).hexdigest()[:16]
        self.assertEqual(vs.one((key, '/dup.spv', data), str(self.tmp)), 'duplicate stage input location')

        split_asm = dup_asm.replace('OpDecorate %in1 Location 0', 'OpDecorate %in1 Location 0\nOpDecorate %in1 Component 2')
        spv2 = self.assemble(split_asm)
        data2 = spv2.read_bytes()
        key2 = hashlib.sha256(data2).hexdigest()[:16]
        res = vs.one((key2, '/split.spv', data2), str(self.tmp))
        self.assertNotIsInstance(res, str)


class TestCrabArchives(unittest.TestCase):
    @staticmethod
    def pack_crab(entries):
        body = bytearray(b'CRAB' + struct.pack('<I', 1))
        toc = bytearray()
        toc += struct.pack('<I', len(entries))
        for name, payload, flags in entries:
            off = len(body)
            body += payload
            raw_name = name.encode('utf-8') + b'\x00'
            toc += struct.pack('<IIBH', off, len(payload), flags, len(raw_name))
            toc += raw_name + struct.pack('<I', 0)
        toc_off = len(body)
        return bytes(body + toc + struct.pack('<I4s', toc_off, b'CAOE'))

    def test_discovers_and_reads_crab_archives(self):
        import romfs_image

        first = spirv_with_bindings([(1, 0, 0)])
        second = spirv_with_bindings([(1, 0, 1)])
        shader_bar = self.pack_crab([
            ('shaders_glsl/a.frag.spv', first, 0),
            ('shaders_glsl/b.vert.spv', second, 0),
            ('shaders_glsl/comp.spv', first, 1),   # compressed flag ignored
            ('shaders_glsl/note.txt', b'hello', 0),
        ])
        asset_bar = self.pack_crab([('data/tex.pvr', b'PVR!' * 8, 0)])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'RomFS'; root.mkdir()
            (root / 'shaders_glsl.bar').write_bytes(shader_bar)
            (root / 'data.bar').write_bytes(asset_bar)
            (root / 'bad.bar').write_bytes(b'CRAB' + struct.pack('<I', 1) + b'truncated')
            image = Path(tmp) / 'RomFS.img'
            romfs_image.pack(root, image)

            for source in (str(root), str(image)):
                inputs = sorted((Path(path).name, kind) for path, kind in vs.spirv_inputs(source))
                self.assertEqual(inputs, [('shaders_glsl.bar', 'crab')])
                found = list(vs.spirv_sources([source]))
                self.assertEqual(
                    found,
                    [
                        (hashlib.sha256(first).hexdigest()[:16], '/shaders_glsl.bar!shaders_glsl/a.frag.spv', first),
                        (hashlib.sha256(second).hexdigest()[:16], '/shaders_glsl.bar!shaders_glsl/b.vert.spv', second),
                    ],
                )


if __name__ == '__main__':
    unittest.main()
