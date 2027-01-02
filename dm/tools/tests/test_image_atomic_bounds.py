"""Native Metal image atomic contract (MSL 3.1 texture atomics behind the IGN bounds guard),
using synthetic shaders only.

Portable tests require Python. To exercise the actual rebuilt offline compiler:
  DMSH_TEST_XLATE=/absolute/path/to/dmsh_xlate python3 -m unittest discover \
    -s dm/tools/tests -p test_image_atomic_bounds.py -v
Requires spirv-val on PATH (spirv-cross is the in-repo build, dm/gfx/tools/spirv_cross_bin); optionally DMSH_TEST_METAL=1 on Mac
also compiles and links each generated MSL file. DMSH_TEST_METAL_SDKS defaults
to macosx; set macosx,iphoneos to check both SDKs with the production flags.
Set DMSH_TEST_GPU=1 with DMSH_TEST_METAL=1 to execute the returning buffer
fixtures (buffer, 2D, 2D-array and 3D textures) on a Mac GPU and check returned
values and surrounding sentinels.
No game inputs are used.
"""
import ast
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
RYU = ROOT / 'dm/third_party/ryujinx/src/Ryujinx.Graphics.Shader'
spec = importlib.util.spec_from_file_location('dmsh_atomic', ROOT / 'dm/gfx/tools/dmsh_atomic.py')
atomic = importlib.util.module_from_spec(spec); spec.loader.exec_module(atomic)
sys.path[:0] = [str(ROOT / 'dm/gfx/tools'), str(ROOT / 'dm/ios/tools')]
import dmsh_chain, ios_metal   # noqa: E402  (the builds' Metal compiles)
import dmsh_abi   # noqa: E402
TBIAS_BANK = dmsh_abi.TBIAS_BANK
SPIRV_CROSS = ROOT / 'dm/gfx/tools/spirv_cross_bin/spirv-cross'   # the build dmsh_build.py runs (dmsh_chain.SPIRV_CROSS)
XC = dmsh_chain.CROSS_MSL  # dmsh_build.XC without fragment padding


def cross(spv, msl):
    """spirv-cross as dmsh_build runs it (MSL 3.2): image atomics must come out as native texture atomics"""
    subprocess.run([str(SPIRV_CROSS), *XC, str(spv), '--output', str(msl)], check=True)
    source = atomic.check_msl(msl.read_text())
    assert ('.atomic_fetch_' in source or re.search(r'<ulong, access::read_write>.*\.atomic_(max|min)\(', source, re.S)) and 'access::read_write' in source, msl
    return source


def offset(coord, extent):
    """Reference algebra, not a substitute for executing the compiler fixture."""
    if not all((x & 0xffffffff) < n for x, n in zip(coord, extent)):
        return None
    return coord[0] + extent[0] * (coord[1] + extent[1] * coord[2])


def synthetic_shader(x, y, layer=0, *, array=True, mode=0, discard=True, reduction=False, size=0, dim=None, bindless=None, consume_result=False, cas=None):
    table = (RYU / 'Decoders/InstTable.cs').read_text()
    def base(name):
        pattern = re.search(r'Add\("([01x]{64})", InstName\.' + name + r'\s*,', table)[1]
        return int(pattern.replace('x', '0'), 2)
    def mov(reg, value):
        return base('Mov32i') | ((value & 0xffffffff) << 20) | (7 << 16) | (15 << 12) | reg
    instructions = [mov(0, x), mov(1, y), mov(2, layer), mov(3, cas[0] if cas else 1)]
    dim = (4 if array else 3) if dim is None else dim
    if cas:
        # SUATOM.CAS R4, [R0..R2], R3, R4: compare with R3, swap in R4, the old texel into R4.
        assert not reduction and not discard and bindless is None
        instructions.append(mov(4, cas[1]))
        # Bit 54 set, as in the real encoding (0xEAC...): clear, the word also matches SUATOM's pattern.
        op = base('SuatomCas') | (1 << 54) | (mode << 49) | (0x48 << 36) | (dim << 33) | (3 << 20) | (7 << 16) | 4
    elif reduction:
        op = base('Sured') | (mode << 49) | (0x48 << 36) | (dim << 33) | (2 << 24) | (7 << 16) | 3
    else:
        op = base('Suatom') | (mode << 49) | (0x48 << 36) | (dim << 33) | (2 << 29) | (3 << 20) | (7 << 16) | (255 if discard else 4)
    op |= size << (20 if reduction else 51)
    if bindless is not None:
        assert reduction  # This fixture uses SURED.B's non-returning form.
        if bindless == 'cbuf':
            # LDC.32 R4, c[2][0x120], RZ: the descriptor for image slot zero.
            instructions.append(base('Ldc') | (4 << 48) | (2 << 36) | (0x120 << 20) | (7 << 16) | (255 << 8) | 4)
            handle = 4
        else:
            assert bindless == 'unresolved'
            handle = 3  # The constant in R3 cannot resolve to a descriptor.
        op = base('SuredB') | (handle << 39) | (mode << 49) | (dim << 33) | (2 << 24) | (size << 20) | (7 << 16) | 3
    assert ((op >> 49) & 3) == mode
    instructions.append(op)
    if consume_result:
        assert not discard and not reduction and bindless is None
        # A valid second atomic consumes R4, including when the first coordinate is invalid.
        instructions += [mov(0, 0), mov(1, 0), mov(2, 0)]
        instructions.append(base('Suatom') | (0x48 << 36) | (dim << 33) | (4 << 20) | (7 << 16) | 255)
    instructions.append(base('Exit') | (7 << 16) | 15)
    words = []
    for i, instruction in enumerate(instructions):
        if i % 3 == 0: words.append(0)  # Maxwell scheduling word
        words.append(instruction)
    return struct.pack('<%dQ' % len(words), *words)


def instructions(path):
    data = path.read_bytes(); words = struct.unpack('<%dI' % (len(data) // 4), data)
    assert words[0] == 0x07230203
    result = []; i = 5
    while i < len(words):
        n, op = words[i] >> 16, words[i] & 0xffff
        assert n > 0 and i + n <= len(words)
        result.append((op, list(words[i + 1:i + n]))); i += n
    return result


def buffer_image_bias(defs, coord_id):
    """A buffer image's coordinate as the translator moves it (TranslationFlags.MetalBufferImageBias; Instructions.cs BiasBufferImageCoordinate): s32(before ? c : c + bias),
    before = c + bias < bias (unsigned), bias a u32 of the offset table (dmsh_abi.h DMSH_TBIAS_BANK). Checks that dataflow and returns the constant c"""
    op, cast = defs[coord_id]; assert op == 124  # OpBitcast to s32
    op, select = defs[cast[2]]; assert op == 169  # OpSelect(before, c, moved)
    op, before = defs[select[2]]; assert op == 176  # OpULessThan(moved, bias)
    op, original = defs[select[3]]; assert op == 124
    op, moved = defs[select[4]]; assert op == 128 and moved[2] == select[3]  # OpIAdd(c, bias)
    assert before[2] == select[4] and before[3] == moved[3]
    op, load = defs[moved[3]]; assert op == 61  # the bias: a load of the table
    op, chain = defs[load[2]]; assert op == 65 and len(chain) == 6  # OpAccessChain table, 0, index / 4, index % 4
    op, constant = defs[original[2]]; assert op == 43
    return constant[2]


def check_coordinate_guard(ops, expected):
    """Verify actual emitted dataflow, not merely a guard-opcode census."""
    defs, blocks, predecessors, branches, pointers = {}, {}, {}, [], []
    current = None
    for op, args in ops:
        if op in (43, 80, 124, 61, 104, 176, 155, 60, 65, 128, 169): defs[args[1]] = (op, args)
        if op == 248:
            current = args[0]; blocks[current] = []; predecessors.setdefault(current, set())
        if current is not None: blocks[current].append((op, args))
        if op == 60: pointers.append((current, args))
        if op == 249: predecessors.setdefault(args[0], set()).add(current)
        if op == 250:
            branches.append((current, args))
            for target in args[1:3]: predecessors.setdefault(target, set()).add(current)
    assert len(pointers) == 1
    pointer_block, pointer = pointers[0]
    coord_id = pointer[3]
    op, coord = defs[coord_id]
    if len(expected) == 1:  # Native texture-buffer indexing keeps a scalar coordinate, moved by the image's offset (buffer_image_bias)
        assert buffer_image_bias(defs, coord_id) == (expected[0] & 0xffffffff)
    else:
        assert op == 80
        assert tuple(defs[c][1][2] for c in coord[2:]) == tuple(v & 0xffffffff for v in expected)
        assert all(defs[c][0] == 43 for c in coord[2:])
    guard_block, branch = next((b, a) for b, a in branches if a[1] == pointer_block and a[2] != pointer_block)
    assert predecessors[pointer_block] == {guard_block}
    op, comparison = defs[branch[0]]
    if len(expected) != 1:
        assert op == 155  # OpAll
        op, comparison = defs[comparison[2]]
    assert op == 176
    op, cast = defs[comparison[2]]; assert op == 124 and cast[2] == coord_id
    op, query = defs[comparison[3]]; assert op == 104
    op, load = defs[query[2]]; assert op == 61 and load[2] == pointer[2]
    entry = next(iter(blocks))
    dominators = {b: ({b} if b == entry else set(blocks)) for b in blocks}
    while True:
        updated = {b: ({b} if b == entry else {b} | set.intersection(*(dominators[p] for p in predecessors[b]))) for b in blocks}
        if updated == dominators: break
        dominators = updated
    assert guard_block in dominators[pointer_block]
    assert [b for b, body in blocks.items() if any(op == 239 for op, _ in body)] == [pointer_block]


class Portable(unittest.TestCase):
    def test_axis_bounds_not_flattened_bounds(self):
        for coord in [(-1, 1, 0), (8, 0, 0), (0, -1, 0), (0, 4, 0), (0, 0, -1), (0, 0, 3), (-2**31, 0, 0)]:
            self.assertIsNone(offset(coord, (8, 4, 3)), coord)
        self.assertEqual(offset((0, 0, 0), (8, 4, 3)), 0)
        self.assertEqual(offset((7, 3, 2), (8, 4, 3)), 95)
        self.assertEqual([offset((0, 0, z), (8, 4, 3)) for z in range(3)], [0, 32, 64])

    def test_pointer_emulation_rejected(self):
        native = 'uint _1 = spvDescriptorSet0.img.atomic_fetch_add(uint3(c), 1u).x;'
        self.assertEqual(atomic.check_msl(native), native)
        for emulated in ('    device atomic_uint* img_atomic [[id(2)]];', 'device atomic_int* cp_i_cb2_4C_r32i_atomic [[id(1)]];',
                         '#define spvImage2DAtomicCoord(tc, tex) ((tc).x)'):
            with self.assertRaises(ValueError): atomic.check_msl(emulated)

    def test_mode_and_result_are_retained(self):
        src = (RYU / 'Instructions/InstEmitSurface.cs').read_text()
        self.assertEqual(src.count('                op.Clamp,'), 5)
        self.assertEqual(src.count('EmitSured(context, op.Dim, op.Clamp,'), 2)
        self.assertIn('dest == RegisterConsts.RegisterZeroIndex && !compareAndSwap', src)
        self.assertEqual(src.count('(TextureFlags)((int)clamp << 20)'), 2)
        instructions_source = (RYU / 'CodeGen/Spirv/Instructions.cs').read_text()
        part = instructions_source.split('private static OperationResult GenerateImageAtomic', 1)[1].split('private static OperationResult GenerateImageLoad', 1)[0]
        self.assertLess(part.index('context.BranchConditional(inside'), part.index('context.ImageTexelPointer'))
        self.assertIn('context.ULessThan(compareType, coords, extent)', part)
        self.assertNotIn('context.IMul(uintType, height, layer)', part)
        self.assertEqual(part.count('pCoords ='), 2)  # scalar/vector construction only; never folded
        self.assertIn('context.HostCapabilities.MetalImageAtomics', part)
        self.assertIn('texOp.Type != SamplerType.Texture3D', part)
        self.assertIn('texOp.Format != TextureFormat.R32Uint', part)
        self.assertIn('texOp.Format != TextureFormat.R32Sint', part)
        self.assertEqual(src.count('size is not (SuatomSize.U32 or SuatomSize.S32 or SuatomSize.Sd32)'), 2)

    def test_helper_participates_in_cache_digest(self):
        source = (ROOT / 'dm/gfx/tools/dmsh_build.py').read_text()
        assignment = next(n for n in ast.parse(source).body if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'CODE_FP' for t in n.targets))
        self.assertIn('dmsh_atomic', {n.id for n in ast.walk(assignment) if isinstance(n, ast.Name)})
        self.assertIn("'tools/dmsh_atomic.py'", (ROOT / 'dm/gfx/tools/dmsh_chain.py').read_text())

    def test_synthetic_inputs(self):
        for mode in range(4):
            data = synthetic_shader(0, -1, mode=mode)
            self.assertEqual(len(data), 64)
            op = struct.unpack_from('<Q', data, 48)[0]
            self.assertEqual((op >> 49) & 3, mode)
            self.assertEqual(op & 255, 255)


@unittest.skipUnless(os.environ.get('DMSH_TEST_XLATE'), 'rebuilt .NET translator not configured; portable tests only')
class Compiler(unittest.TestCase):
    def test_returning_ign_atomic(self):
        with tempfile.TemporaryDirectory(prefix='dm-image-atomic-return-') as temp:
            work = Path(temp)
            for dim, image in ((1, 'buf'), (3, '2d'), (4, '2darray'), (5, '3d')):
                for x in (-1, 0, 8):
                    key = 'return_%d_%d' % (dim, x)
                    code = work / (key + '.bin')
                    code.write_bytes(synthetic_shader(x, 0, dim=dim, discard=False, consume_result=True))
                    jobs = work / 'jobs.json'
                    jobs.write_text(json.dumps([dict(key=key, stage='cs', code=str(code),
                        img={'0': dict(type=image, fmt='R32Uint')}, local=[1, 1, 1], debug=True)]))
                    result = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(jobs), str(work)], capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    spv = work / (key + '.spv')
                    subprocess.run(['spirv-val', '--target-env', 'vulkan1.1', str(spv)], check=True)
                    ops = instructions(spv)
                    definitions = {args[1]: (op, args) for op, args in ops if op in (43, 234, 239, 245)}
                    phis = [args for op, args in ops if op == 245]
                    self.assertEqual(len(phis), 1)
                    phi = phis[0]
                    # The valid edge supplies the actual old texel; the invalid edge supplies zero.
                    self.assertEqual(definitions[phi[2]][0], 239)
                    self.assertEqual(definitions[phi[4]][0], 43)
                    self.assertEqual(definitions[phi[4]][1][2], 0)
                    # Debug translation may pass the phi through a local and a bitcast.
                    dependencies = {}
                    for op, args in ops:
                        if op in (61, 83, 124):
                            dependencies.setdefault(args[1], set()).add(args[2])
                        elif op == 62:
                            dependencies.setdefault(args[0], set()).add(args[1])
                    def reaches(value, target, seen=None):
                        seen = set() if seen is None else seen
                        if value == target: return True
                        if value in seen: return False
                        seen.add(value)
                        return any(reaches(source, target, seen) for source in dependencies.get(value, ()))
                    self.assertTrue(any(op == 234 and reaches(args[-1], phi[1]) for op, args in ops))
                    msl = work / (key + '.metal')
                    cross(spv, msl)
                    self.compile_metal(msl, work, key, gpu=('buffer' if image == 'buf' else image, 6 if x == 0 else 3))

    def test_compare_and_swap(self):
        # Texel 0 holds 3. A CAS at x swaps in 7 when it compares equal and returns the old texel,
        # which a second atomic adds to texel 0: 7 + 3 = 10 (swapped), 3 + 3 = 6 (compared unequal), 3 (outside).
        with tempfile.TemporaryDirectory(prefix='dm-image-atomic-cas-') as temp:
            work = Path(temp)
            for dim, image in ((1, 'buf'), (3, '2d'), (4, '2darray'), (5, '3d')):
                for x in (-1, 0, 8):
                    for compare in (3, 2):
                        key = 'cas_%d_%d_%d' % (dim, x, compare)
                        code = work / (key + '.bin')
                        code.write_bytes(synthetic_shader(x, 0, dim=dim, discard=False, consume_result=True, cas=(compare, 7)))
                        jobs = work / 'jobs.json'
                        jobs.write_text(json.dumps([dict(key=key, stage='cs', code=str(code),
                            img={'0': dict(type=image, fmt='R32Uint')}, local=[1, 1, 1], debug=True)]))
                        result = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(jobs), str(work)], capture_output=True, text=True)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        spv = work / (key + '.spv')
                        subprocess.run(['spirv-val', '--target-env', 'vulkan1.1', str(spv)], check=True)
                        self.assertTrue(any(op == 230 for op, _ in instructions(spv)))  # OpAtomicCompareExchange
                        msl = work / (key + '.metal')
                        self.assertIn('atomic_compare_exchange_weak', cross(spv, msl))
                        expected = (10 if compare == 3 else 6) if x == 0 else 3
                        self.compile_metal(msl, work, key, gpu=('buffer' if image == 'buf' else image, expected))

    def test_descriptor_sized_formats(self):
        # Sd32 takes its format from the descriptor. Validate that original
        # format before the legacy translator can default it to R32Sint.
        with tempfile.TemporaryDirectory(prefix='dm-image-atomic-format-') as temp:
            work = Path(temp)
            for reduction, bindless in ((False, None), (True, None), (True, 'cbuf')):
                for fmt in ('R32Uint', 'R32Sint', 'R16Float', 'R32Float', 'R8G8B8A8Unorm', 'Unknown'):
                    key = ('sured' if reduction else 'suatom') + '_' + str(bindless) + '_' + fmt
                    code = work / (key + '.bin')
                    code.write_bytes(synthetic_shader(0, 0, reduction=reduction, size=6, bindless=bindless))
                    jobs = work / 'jobs.json'
                    jobs.write_text(json.dumps([dict(key=key, stage='cs', code=str(code),
                        img={'0': dict(type='2darray', fmt=fmt)}, local=[1, 1, 1], debug=True)]))
                    result = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(jobs), str(work)], capture_output=True, text=True)
                    spv = work / (key + '.spv')
                    if fmt in ('R32Uint', 'R32Sint'):
                        self.assertEqual(result.returncode, 0, result.stderr)
                        subprocess.run(['spirv-val', '--target-env', 'vulkan1.1', str(spv)], check=True)
                    else:
                        self.assertNotEqual(result.returncode, 0, fmt)
                        self.assertIn('require an R32 integer descriptor format', result.stderr)
                        self.assertFalse(spv.exists())

    def test_unresolved_bindless_atomic_indexes_the_image_pool(self):
        # A handle the build cannot trace to c2 or a uniform buffer (Cyberpunk 2077 loads its handles from memory): the atomic indexes the image pool, read as R32Uint,
        # as other dynamic images do (BindlessElimination.GenerateBindlessAccess). It was refused before
        with tempfile.TemporaryDirectory(prefix='dm-image-atomic-bindless-') as temp:
            work = Path(temp)
            code = work / 'unresolved.bin'
            code.write_bytes(synthetic_shader(0, 0, reduction=True, bindless='unresolved'))
            jobs = work / 'jobs.json'
            jobs.write_text(json.dumps([dict(key='unresolved', stage='cs', code=str(code),
                img={'0': dict(type='2darray', fmt='R32Uint')}, local=[1, 1, 1], debug=True)]))
            result = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(jobs), str(work)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            subprocess.run(['spirv-val', '--target-env', 'vulkan1.1', str(work / 'unresolved.spv')], check=True)
            images = json.loads((work / 'unresolved.res.json').read_text())['images']
            self.assertEqual([(i['format'], i['handle'], i['array'] > 32) for i in images], [('R32Uint', 0x40000000, True)])

    def compile_metal(self, msl, work, key, gpu=None):
        if os.environ.get('DMSH_TEST_METAL') != '1':
            return
        metal_sdks = os.environ.get('DMSH_TEST_METAL_SDKS', 'macosx').split(',')
        self.assertTrue(metal_sdks and all(sdk in ('macosx', 'iphoneos') for sdk in metal_sdks),
                        'DMSH_TEST_METAL_SDKS must be macosx, iphoneos or macosx,iphoneos')
        for sdk in metal_sdks:
            metal = dmsh_chain.MAC_METAL if sdk == 'macosx' else ios_metal.METAL   # the builds' own compiles
            air = work / (key + '.' + sdk + '.air')
            library = work / (key + '.' + sdk + '.metallib')
            subprocess.run([*metal,str(msl),'-o',str(air)],check=True)
            subprocess.run(['xcrun','-sdk',sdk,'metallib',str(air),'-o',str(library)],check=True)
            self.assertGreater(air.stat().st_size, 0)
            self.assertGreater(library.stat().st_size, 0)
            print('synthetic Metal compile/link passed:', key, sdk, library.stat().st_size, 'bytes')
            if sdk == 'macosx' and gpu and os.environ.get('DMSH_TEST_GPU') == '1':
                executable = work / 'atomic-return'
                if not executable.exists():
                    subprocess.run(['clang', '-fobjc-arc', '-O1', '-Wall', '-Werror',
                        str(ROOT / 'dm/gfx/tests/t_atomic_return.m'), '-framework', 'Foundation',
                        '-framework', 'Metal', '-o', str(executable)], check=True)
                shape, expected = gpu
                table = re.search(r'_c%d\s*\[\[id\((\d+)\)\]\]' % TBIAS_BANK, msl.read_text())   # a buffer image's offset table (buffer_image_bias)
                image = re.search(r'texture_buffer<[^>]*>\s+\w+\s*\[\[id\((\d+)\)\]\]', msl.read_text())
                self.assertEqual(table is not None, shape == 'buffer', key)
                self.assertEqual(image is not None, shape == 'buffer', key)
                for bias in ((0, 2) if table else (None,)):   # 2: the image at word 2 of its view, as the host binds one at a pool offset 8 mod 16
                    subprocess.run([str(executable), str(library), str(expected), shape, *([str(bias), table.group(1), image.group(1)] if table and image else [])], check=True,
                                   env=dict(os.environ, MTL_DEBUG_LAYER='1'))

    def test_dimension_routes(self):
        # 1D routes retain the existing y=0 normalization; buffer images stay
        # scalar; 3D images keep all three coordinates.
        shapes = [('1d', (1, 0)), ('buffer', (1,)), ('1darray', (1, 0, 2)),
                  ('2d', (1, 2)), ('2darray', (1, 2, 3)), ('3d', (1, 2, 3))]
        with tempfile.TemporaryDirectory(prefix='dm-image-atomic-dim-') as temp:
            work = Path(temp)
            for reduction in (False, True):
                for dim, (shape, expected) in enumerate(shapes):
                    key = ('sured' if reduction else 'suatom') + '_dim_' + shape
                    code = work / (key + '.bin')
                    code.write_bytes(synthetic_shader(1, 2, 3, reduction=reduction, dim=dim))
                    jp = work / 'jobs.json'
                    jp.write_text(json.dumps([dict(key=key, stage='cs', code=str(code),
                        img={'0': dict(type=shape, fmt='R32Uint')}, local=[1, 1, 1], debug=True)]))
                    result = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(jp), str(work)], capture_output=True, text=True)
                    spv = work / (key + '.spv')
                    self.assertEqual(result.returncode, 0, result.stderr)
                    subprocess.run(['spirv-val', '--target-env', 'vulkan1.1', str(spv)], check=True)
                    check_coordinate_guard(instructions(spv), expected)
                    msl = work / (key + '.metal')
                    source = cross(spv, msl)
                    self.assertIn({'buffer': 'texture_buffer<', '3d': 'texture3d<'}.get(shape, 'texture2d_array<' if 'array' in shape else 'texture2d<'), source)
                    if shape == '3d': self.assertIn('.get_depth()', source)
                    self.compile_metal(msl, work, key)

    def test_source_size_gate(self):
        with tempfile.TemporaryDirectory(prefix='dm-image-atomic-width-') as temp:
            work = Path(temp)
            for reduction in (False, True):
                for size in range(8):
                    key = ('sured' if reduction else 'suatom') + '_size_' + str(size)
                    code = work / (key + '.bin')
                    code.write_bytes(synthetic_shader(0, 0, reduction=reduction, size=size))
                    jp = work / 'jobs.json'
                    jp.write_text(json.dumps([dict(key=key, stage='cs', code=str(code),
                        img={'0': dict(type='2darray', fmt='R32Uint')}, local=[1, 1, 1], debug=True)]))
                    result = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(jp), str(work)], capture_output=True, text=True)
                    spv = work / (key + '.spv')
                    if size in (0, 1, 6):  # U32, S32, descriptor-sized32.
                        self.assertEqual(result.returncode, 0, result.stderr)
                        subprocess.run(['spirv-val', '--target-env', 'vulkan1.1', str(spv)], check=True)
                        msl = work / (key + '.metal')
                        cross(spv, msl)
                        self.compile_metal(msl, work, key)
                    elif size == 2:  # U64: a max with no result is Metal's 64-bit texture atomic (dmsh_atomic.wide_atomics); every other form is refused (PR #1801)
                        if result.returncode == 0:
                            # Universal SPIR-V, not Vulkan: the 32-bit atomic pair on the rg32ui texel is a marker for the Metal rewrite, which Vulkan's
                            # texel-pointer format rule (R32 / R64 only) refuses; it never reaches a Vulkan driver.
                            subprocess.run(['spirv-val', '--target-env', 'spv1.3', str(spv)], check=True)
                            msl = work / (key + '.metal')
                            self.assertIn('texture2d_array<ulong, access::read_write>', cross(spv, msl))
                            self.compile_metal(msl, work, key)
                        else:  # Maxwell's SURED (InstEmitSurface.EmitSured) keeps the 32-bit gate; SUATOM forms other than a max / min with no result name the 64-bit rule
                            self.assertRegex(result.stderr, 'Metal 64-bit image atomics|require a 32-bit integer source size')
                            self.assertFalse(spv.exists())
                    elif size in (3, 4):  # F32FtzRn / F16x2FtzRn: Add uses a bounded R32Uint CAS loop; non-Add (this fixture uses Max) stays refused.
                        self.assertNotEqual(result.returncode, 0, key)
                        self.assertIn('Metal float image atomics support Add only', result.stderr)
                        self.assertFalse(spv.exists())
                    else:  # S64 and descriptor-sized64.
                        self.assertNotEqual(result.returncode, 0, key)
                        self.assertIn('require a 32-bit integer source size', result.stderr)
                        self.assertFalse(spv.exists())

    def test_buffer_image_load_store_moved(self):
        # SULD.D R4, [R0] of buffer image slot 0, then SUST.D [R1], R4: both coordinates move by the image's element offset (buffer_image_bias), from one table entry
        table = (RYU / 'Decoders/InstTable.cs').read_text()
        def base(name):
            m = re.search(r'Add\("([01x]{64})", InstName\.' + name + r'\s*,', table); assert m, name
            return int(m[1].replace('x', '0'), 2)
        def mov(reg, value): return base('Mov32i') | ((value & 0xffffffff) << 20) | (7 << 16) | (15 << 12) | reg
        surface = (0x48 << 36) | (1 << 33) | (4 << 20) | (7 << 16)   # image slot 0 (c2 byte 0x120), a 1D buffer (SuDim 1), 32 bits
        program = [mov(0, 5), mov(1, 6), base('SuldD') | surface | (0 << 8) | 4, base('SustD') | surface | (1 << 8) | 4, base('Exit') | (7 << 16) | 15]
        words = []
        for i, instruction in enumerate(program):
            if i % 3 == 0: words.append(0)
            words.append(instruction)
        with tempfile.TemporaryDirectory(prefix='dm-buffer-image-') as temp:
            work = Path(temp); code = work / 'ldst.bin'; code.write_bytes(struct.pack('<%dQ' % len(words), *words))
            jp = work / 'jobs.json'
            jp.write_text(json.dumps([dict(key='ldst', stage='cs', code=str(code), img={'0': dict(type='buffer', fmt='R32Uint')}, local=[1, 1, 1], debug=True)]))
            subprocess.run([os.environ['DMSH_TEST_XLATE'], str(jp), str(work)], check=True)
            spv = work / 'ldst.spv'
            subprocess.run(['spirv-val', '--target-env', 'vulkan1.1', str(spv)], check=True)
            ops = instructions(spv)
            defs = {args[1]: (op, args) for op, args in ops if op in (43, 61, 65, 124, 128, 169, 176)}
            reads = [args for op, args in ops if op == 98]; writes = [args for op, args in ops if op == 99]   # OpImageRead, OpImageWrite
            self.assertEqual((len(reads), len(writes)), (1, 1))
            self.assertEqual(buffer_image_bias(defs, reads[0][3]), 5)
            self.assertEqual(buffer_image_bias(defs, writes[0][1]), 6)
            res = json.loads((work / 'ldst.res.json').read_text())
            self.assertEqual([i.get('tbx') for i in res['images']], [0])   # Program.cs: the image's index in the offset table
            msl = work / 'ldst.metal'
            subprocess.run([str(SPIRV_CROSS), *XC, str(spv), '--output', str(msl)], check=True)
            source = msl.read_text()
            self.assertRegex(source, r'_c%d\s*\[\[id\(\d+\)\]\]' % TBIAS_BANK)
            self.assertEqual(len(re.findall(r'_c%d\)\._m0\[0\]\.x' % TBIAS_BANK, source)), 4, source)   # entry 0, read in each access's sum and again in its comparison (spirv-cross inlines the load)
            self.compile_metal(msl, work, 'ldst')

    def test_buffer_texture_fetch_and_size_moved(self):
        # TLD R4, R0 of a buffer texture in texture slot 0 (c2 byte 0x20), TXQ R5 of its size, then SUST.D of each to buffer image slot 0: the fetch's coordinate moves by the
        # texture's table entry (taken first: 0), the size query gives the view's width less it, and the stores' coordinates move by the image's (1)
        table = (RYU / 'Decoders/InstTable.cs').read_text()
        def base(name):
            m = re.search(r'Add\("([01x]{64})", InstName\.' + name + r'\s*,', table); assert m, name
            return int(m[1].replace('x', '0'), 2)
        def mov(reg, value): return base('Mov32i') | ((value & 0xffffffff) << 20) | (7 << 16) | (15 << 12) | reg
        texture = (0x8 << 36) | (1 << 31) | (7 << 16)   # texture slot 0 (c2 word 8), 1D (TexDim 0), component x
        surface = (0x48 << 36) | (1 << 33) | (4 << 20) | (7 << 16)   # image slot 0 (c2 byte 0x120), a 1D buffer (SuDim 1), 32 bits
        program = [mov(0, 5), mov(1, 6), mov(2, 7), base('Tld') | texture | (255 << 20) | (0 << 8) | 4, base('Txq') | texture | (1 << 22) | (255 << 8) | 5,
                   base('SustD') | surface | (1 << 8) | 4, base('SustD') | surface | (2 << 8) | 5, base('Exit') | (7 << 16) | 15]
        words = []
        for i, instruction in enumerate(program):
            if i % 3 == 0: words.append(0)
            words.append(instruction)
        with tempfile.TemporaryDirectory(prefix='dm-buffer-texture-') as temp:
            work = Path(temp); code = work / 'tbuf.bin'; code.write_bytes(struct.pack('<%dQ' % len(words), *words))
            jp = work / 'jobs.json'
            jp.write_text(json.dumps([dict(key='tbuf', stage='cs', code=str(code), tex={'0': 'buffer'}, img={'0': dict(type='buffer', fmt='R32Uint')}, local=[1, 1, 1], debug=True)]))
            subprocess.run([os.environ['DMSH_TEST_XLATE'], str(jp), str(work)], check=True)
            spv = work / 'tbuf.spv'
            subprocess.run(['spirv-val', '--target-env', 'vulkan1.1', str(spv)], check=True)
            ops = instructions(spv)
            defs = {args[1]: (op, args) for op, args in ops if op in (43, 61, 65, 95, 104, 124, 128, 130, 169, 176)}
            fetches = [args for op, args in ops if op == 95]; sizes = [args for op, args in ops if op == 104]; writes = [args for op, args in ops if op == 99]   # OpImageFetch, OpImageQuerySize, OpImageWrite
            self.assertEqual((len(fetches), len(sizes), len(writes)), (1, 1, 2))
            self.assertEqual(buffer_image_bias(defs, fetches[0][3]), 5)
            def entry(load_id):   # the table entry a bias load reads: OpAccessChain table, 0, index / 4, index % 4
                op, load = defs[load_id]; self.assertEqual(op, 61)
                op, chain = defs[load[2]]; self.assertEqual(op, 65)
                return 4 * defs[chain[4]][1][2] + defs[chain[5]][1][2]
            op, fetch_cast = defs[fetches[0][3]]; op, select = defs[fetch_cast[2]]; op, moved = defs[select[4]]
            self.assertEqual(entry(moved[3]), 0)
            less = [args for op, args in ops if op == 130 and args[2] == sizes[0][1]]   # OpISub(size, bitcast(bias))
            self.assertEqual(len(less), 1)
            op, bias_cast = defs[less[0][3]]; self.assertEqual(op, 124)
            self.assertEqual(entry(bias_cast[2]), 0)
            self.assertEqual(buffer_image_bias(defs, writes[0][1]), 6)
            op, write_cast = defs[writes[0][1]]; op, select = defs[write_cast[2]]; op, moved = defs[select[4]]
            self.assertEqual(entry(moved[3]), 1)
            res = json.loads((work / 'tbuf.res.json').read_text())
            self.assertEqual([t.get('tbx') for t in res['textures']], [0])   # Program.cs: each one's index in the offset table
            self.assertEqual([i.get('tbx') for i in res['images']], [1])
            msl = work / 'tbuf.metal'
            subprocess.run([str(SPIRV_CROSS), *XC, str(spv), '--output', str(msl)], check=True)
            self.assertRegex(msl.read_text(), r'_c%d\s*\[\[id\(\d+\)\]\]' % TBIAS_BANK)
            self.compile_metal(msl, work, 'tbuf')

    def test_buffer_pool_live_offset_msl(self):
        import dmsh_reflect
        source = ('#include <metal_stdlib>\nusing namespace metal;\n'
                  'struct spvDescriptorSetBuffer0\n{\n'
                  '    array<texture_buffer<uint>, 33> cp_t_cb0_40000000 [[id(0)]];\n'
                  '    device uint* output [[id(33)]];\n};\n'
                  'kernel void k(constant spvDescriptorSetBuffer0& a [[buffer(0)]]) { '
                  'a.output[0] = a.cp_t_cb0_40000000[32].read(3).x; '
                  'a.output[1] = a.cp_t_cb0_40000000[32].get_width(); }\n')
        leaf = 'static uint leaf(constant array<texture_buffer<uint>, 33>& cp_t_cb0_40000000) { return cp_t_cb0_40000000[32].read(uint(cp_t_cb0_40000000[1].read(0).x)).x + cp_t_cb0_40000000[32].get_width(); }\n'
        source = source.replace('kernel void k(', leaf + 'kernel void k(')
        source = source.replace('a.output[1] = a.cp_t_cb0_40000000[32].get_width();', 'a.output[1] = leaf(a.cp_t_cb0_40000000);')
        rewritten = dmsh_reflect.pool_arrays(source)
        bindings = dmsh_reflect.reflect('pool', 'cs', rewritten, {'sbufs': []})
        self.assertEqual(bindings[0]['kind'], dmsh_abi.KIND_TEX_POOL)
        self.assertEqual(bindings[1]['arg_id'], 1)
        with tempfile.TemporaryDirectory(prefix='dm-buffer-pool-') as temp:
            work = Path(temp); msl = work / 'pool.metal'; msl.write_text(rewritten)
            self.compile_metal(msl, work, 'pool')

    def test_wrapped_buffer_fetch_offset_before_row_split(self):
        table = (RYU / 'Decoders/InstTable.cs').read_text()
        def base(name):
            m = re.search(r'Add\("([01x]{64})", InstName\.' + name + r'\s*,', table)
            assert m is not None, name
            return int(m[1].replace('x', '0'), 2)
        def mov(reg, value): return base('Mov32i') | ((value & 0xffffffff) << 20) | (7 << 16) | (15 << 12) | reg
        texture = (8 << 36) | (1 << 31) | (7 << 16)
        surface = (0x48 << 36) | (1 << 33) | (4 << 20) | (7 << 16)
        program = [mov(0, 16383), mov(1, 0), base('Tld') | texture | (255 << 20) | 4,
                   base('SustD') | surface | (1 << 8) | 4, mov(1, 1),
                   base('Txq') | texture | (1 << 22) | (255 << 8) | 5,
                   base('SustD') | (surface & ~(0xff << 20)) | (5 << 20) | (1 << 8) | 5, base('Exit') | (7 << 16) | 15]
        words = []
        for i, instruction in enumerate(program):
            if i % 3 == 0: words.append(0)
            words.append(instruction)
        with tempfile.TemporaryDirectory(prefix='dm-buffer-rows-') as temp:
            work = Path(temp); code = work / 'rows.bin'; code.write_bytes(struct.pack('<%dQ' % len(words), *words))
            jobs = work / 'jobs.json'
            jobs.write_text(json.dumps([dict(key='rows', stage='cs', code=str(code), tex={},
                img={'0': dict(type='buffer', fmt='R32Uint')}, local=[1, 1, 1], debug=True)]))
            subprocess.run([os.environ['DMSH_TEST_XLATE'], str(jobs), str(work)], check=True)
            spv = work / 'rows.spv'; subprocess.run(['spirv-val', '--target-env', 'vulkan1.1', str(spv)], check=True)
            res = json.loads((work / 'rows.res.json').read_text())
            self.assertTrue(res['textures'][0]['row_bias'])
            self.assertEqual(res['textures'][0]['tbx'], 0)
            self.assertEqual(res['images'][0]['tbx'], 2)   # row lead and logical width precede the writable image's offset
            ops = instructions(spv)
            defs = {a[1]: (op, a) for op, a in ops if op in (43, 61, 65, 80, 95, 124, 128, 169, 176, 194, 196, 197, 199)}
            fetch = next(a for op, a in ops if op == 95)
            op, coords = defs[fetch[3]]; self.assertEqual(op, 80)
            op, xcast = defs[coords[2]]; self.assertEqual(op, 124)
            op, x = defs[xcast[2]]; self.assertEqual(op, 199)
            op, ycast = defs[coords[3]]; self.assertEqual(op, 124)
            op, y = defs[ycast[2]]; self.assertEqual(op, 194)
            self.assertEqual(x[2], y[2])   # both coordinates split the same moved linear index
            self.assertEqual(defs[x[3]][1][2], 16383)
            self.assertEqual(defs[y[3]][1][2], 14)
            def depends_on_add(value, seen=None):
                seen = set() if seen is None else seen
                if value in seen or value not in defs: return False
                seen.add(value); op, a = defs[value]
                return op == 128 or (op != 43 and any(depends_on_add(v, seen) for v in a[2:]))
            self.assertTrue(depends_on_add(x[2]))
            msl = work / 'rows.metal'
            subprocess.run([str(SPIRV_CROSS), *XC, str(spv), '--output', str(msl)], check=True)
            self.compile_metal(msl, work, 'rows')

    def test_real_translation_and_cross(self):
        self.assertTrue(os.access(SPIRV_CROSS, os.X_OK), f'{SPIRV_CROSS} required for compiler acceptance')
        self.assertIsNotNone(shutil.which('spirv-val'), 'spirv-val required for compiler acceptance')
        with tempfile.TemporaryDirectory(prefix='dm-image-atomic-') as temp:
            work = Path(temp)
            cases = [('negative_x', -1, 1, 0), ('negative_y', 0, -1, 0), ('int_min', -2**31, 0, 0),
                     ('width_edge', 8, 0, 0), ('height_edge', 0, 4, 0), ('layer_edge', 0, 0, 3),
                     ('valid_origin', 0, 0, 0), ('valid_last', 7, 3, 2)]
            for array in (False, True):
                for reduction in (False, True):
                    jobs = []; expected = {}
                    for name, x, y, z in cases:
                        key = name + ('_array' if array else '_2d') + ('_sured' if reduction else '_suatom')
                        code = work / (key + '.bin'); code.write_bytes(synthetic_shader(x, y, z, array=array, reduction=reduction))
                        expected[key] = (x, y, z) if array else (x, y)
                        jobs.append(dict(key=key, stage='cs', code=str(code), img={'0':dict(type='2darray' if array else '2d',fmt='R32Uint')},local=[1,1,1],debug=True))
                    jp = work / 'jobs.json'; jp.write_text(json.dumps(jobs))
                    subprocess.run([os.environ['DMSH_TEST_XLATE'], str(jp), str(work)], check=True)
                    for job in jobs:
                        spv = work / (job['key'] + '.spv')
                        subprocess.run(['spirv-val', '--target-env', 'vulkan1.1', str(spv)], check=True)
                        ops = instructions(spv)
                        check_coordinate_guard(ops, expected[job['key']])
                        current = None; pointer_blocks = []; branches = []
                        for op, args in ops:
                            if op == 248: current = args[0]
                            if op == 60: pointer_blocks.append(current)
                            if op == 250: branches.append(args)
                        self.assertEqual(len(pointer_blocks), 1)
                        self.assertTrue(any(b[1] == pointer_blocks[0] and b[2] != pointer_blocks[0] for b in branches))
                        self.assertTrue(any(op == 104 for op, _ in ops))  # OpImageQuerySize
                        self.assertTrue(any(op == 176 for op, _ in ops))  # OpULessThan
                        self.assertTrue(any(op == 239 for op, _ in ops))  # OpAtomicUMax
                        msl = work / (job['key'] + '.metal')
                        source = cross(spv, msl)
                        self.assertIn('.get_height()', source)
                        if array: self.assertIn('.get_array_size()', source)
                        self.compile_metal(msl, work, job['key'])
            for mode, discard in [(1, True), (2, True), (3, True)]:
                key = 'reject_%d_%d' % (mode, discard)
                code=work/(key+'.bin'); code.write_bytes(synthetic_shader(0,0,mode=mode,discard=discard))
                jp.write_text(json.dumps([dict(key=key,stage='cs',code=str(code),img={'0':dict(type='2darray',fmt='R32Uint')},local=[1,1,1],debug=True)]))
                result=subprocess.run([os.environ['DMSH_TEST_XLATE'],str(jp),str(work)],capture_output=True,text=True)
                self.assertNotEqual(result.returncode,0)
                self.assertIn('require IGN without a predicate result',result.stderr)
                self.assertFalse((work/(key+'.spv')).exists())


if __name__ == '__main__': unittest.main()
