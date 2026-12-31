"""Maxwell global memory through the translator, on synthetic compute shaders only (no game inputs): ATOM.CAS, and the signed displacement of LDG / STG / RED / ATOM
addresses with the extended (.E) high word.

  DMSH_TEST_XLATE=/absolute/path/to/dmsh_xlate python3 -m unittest -v dm/tools/tests/test_global_memory.py

Requires spirv-val on PATH (spirv-cross is the in-repo build). DMSH_TEST_METAL=1 also compiles each shader with the builds' own Metal compiles (DMSH_TEST_METAL_SDKS:
macosx, iphoneos or both; default macosx), and DMSH_TEST_GPU=1 with it runs each one on the Mac's GPU (dm/gfx/tests/t_global_memory.m) and checks all 1,024 words of
its buffer against the reference model below.

Every shader reaches one 4 KB buffer at a 40-bit guest address, which c0 holds as a descriptor (the address at c0 0x140 / 0x144, the size at 0x148). Two routes:
- 'c0': the address is the descriptor's, plus an advance from the thread ID (a 64-bit IADD.CC / IADD.X, as compiled code adds an index). The translator turns the
  access into the descriptor's storage buffer (GlobalToStorage), at an offset from the low words.
- 'pointer': the address is a pointer the shader loads from words 2 / 3 of the buffer, which the translator cannot trace to a descriptor, so the access goes
  through the memory pool table (dmsh_abi.h DMSH_GMEM_MAP_*), whose lookup takes the whole 40-bit address. There an extended address with a negative displacement
  missed its pool before: its high word came out one too high, 4 GB up.
"""
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
RYU = ROOT / 'dm/third_party/ryujinx/src/Ryujinx.Graphics.Shader'
sys.path[:0] = [str(ROOT / 'dm/gfx/tools'), str(ROOT / 'dm/ios/tools')]
import dmsh_abi, dmsh_chain, ios_metal   # noqa: E402  (the builds' Metal compiles)
SPIRV_CROSS = ROOT / 'dm/gfx/tools/spirv_cross_bin/spirv-cross'
XC = dmsh_chain.CROSS_MSL
OP_ATOMIC_COMPARE_EXCHANGE = 230
INIT = [0xabcd0000 + i for i in range(1024)]   # t_global_memory.m's starting words
PLACEHOLDER = 123   # R4 (and Rd) before the instruction under test


def encoder():
    table = (RYU / 'Decoders/InstTable.cs').read_text()
    def base(name):
        found = re.search(r'Add\("([01x]{64})", InstName\.' + name + r'\s*,', table)
        assert found, name
        return int(found[1].replace('x', '0'), 2)
    return base


def shader(op, *, via='c0', disp=0, advance=0, extended=True, pred=7, pred_inv=False, runtime_pred=False, compare=0, value=0, rd=4, rb=6, size64=False, bits50=0):
    """op: 'cas' (ATOM.CAS Rd, [R2 + disp], Rb, Rb+1), 'ldg' (LDG.32 Rd, [R2 + disp]), 'stg' (STG.32 [R2 + disp], R7) or 'red' (RED.ADD.U32 [R2 + disp], R7). R2 / R3: the guest address from c0
    plus the advance (via 'c0'), or the pointer in words 2 / 3 (via 'pointer'). The result register goes to word 8 (STG through c0's address)"""
    base = encoder()
    def mov(r, n): return base('Mov32i') | ((n & 0xffffffff) << 20) | (7 << 16) | (15 << 12) | r
    def ldc(r, off): return base('Ldc') | (4 << 48) | (off << 20) | (7 << 16) | (255 << 8) | r
    e = int(extended)
    if via == 'pointer':   # LDG.E.64 R2, [R12 + 8] with R12 / R13 the address from c0
        ops = [ldc(12, 0x140), ldc(13, 0x144), base('Ldg') | (5 << 48) | (1 << 45) | (8 << 20) | (7 << 16) | (12 << 8) | 2]
    else:
        ops = [ldc(2, 0x140), ldc(3, 0x144)]
    ops += [mov(4, PLACEHOLDER)] + ([mov(rb, compare), mov(rb + 1, value)] if rb < 255 else [])
    if rd not in (4, 255, rb, rb + 1, 2): ops.append(mov(rd, PLACEHOLDER))
    if advance and via == 'c0':   # S2R R10, SR_TID.X (0 on the one thread); IADD32I R10, R10, advance; IADD.CC R2, R2, R10; IADD.X R3, R3, RZ
        ops += [base('S2r') | (0x21 << 20) | (7 << 16) | 10, base('Iadd32i') | ((advance & 0xffffffff) << 20) | (7 << 16) | (10 << 8) | 10,
                base('Iadd') | (1 << 47) | (10 << 20) | (7 << 16) | (2 << 8) | 2, base('Iadd') | (1 << 43) | (255 << 20) | (7 << 16) | (3 << 8) | 3]
    if runtime_pred:   # ISETP.EQ P0, R10, R11 with R10 = c0 0x150, R11 = 1: not foldable, unlike PT (no case has both this and an advance, which also uses R10)
        ops += [ldc(10, 0x150), mov(11, 1), base('Isetp') | (2 << 49) | (7 << 39) | (11 << 20) | (7 << 16) | (10 << 8) | 7]
        pred = 0
    guard = (pred << 16) | (int(pred_inv) << 19)
    if op == 'cas':
        # gm107.c's 0xeef0 row: a signed byte displacement at 28..47, E at 48, .64 at 49
        ops.append(base('AtomCas') | (e << 48) | (int(size64) << 49) | (bits50 << 50) | ((disp & 0xfffff) << 28) | (rb << 20) | guard | (2 << 8) | rd)
    elif op == 'ldg':
        ops.append(base('Ldg') | (4 << 48) | (e << 45) | ((disp & 0xffffff) << 20) | guard | (2 << 8) | rd)
    elif op == 'stg':
        ops.append(base('Stg') | (4 << 48) | (e << 45) | ((disp & 0xffffff) << 20) | guard | (2 << 8) | (rb + 1))
    else:
        assert op == 'red'
        ops.append(base('Red') | (e << 48) | ((disp & 0xfffff) << 28) | guard | (2 << 8) | (rb + 1))
    out = 4 if rd == 255 else rd
    ops += [ldc(8, 0x140), ldc(9, 0x144), base('Stg') | (4 << 48) | (e << 45) | (0x20 << 20) | (7 << 16) | (8 << 8) | out, base('Exit') | (7 << 16) | 15]
    words = []
    for i, o in enumerate(ops):
        if i % 3 == 0: words.append(0)   # the scheduling word
        words.append(o)
    return struct.pack('<%dQ' % len(words), *words)


def expected(op, *, guest, via='c0', disp=0, advance=0, runs=True, compare=0, value=0, rd=4, **_):
    """The reference model: the words after the shader ran. advance: the address's offset from the buffer, by the thread ID (via 'c0') or in the pointer"""
    w = list(INIT)
    if via == 'pointer':
        w[2], w[3] = (guest + advance) & 0xffffffff, (guest + advance) >> 32
    at = (advance + disp) // 4   # the word, from the buffer's start
    assert 0 <= at < 1024
    result = PLACEHOLDER
    if runs:
        if op == 'cas':
            result = w[at]
            if w[at] == compare: w[at] = value
        elif op == 'ldg':
            result = w[at]
        elif op == 'stg':
            w[at] = value & 0xffffffff
        else:
            w[at] = (w[at] + value) & 0xffffffff
    w[8] = PLACEHOLDER if op in ('red', 'stg') or rd == 255 else result
    return w


def spirv_opcodes(path):
    data = path.read_bytes(); words = struct.unpack('<%dI' % (len(data) // 4), data)
    result = []; i = 5
    while i < len(words):
        result.append(words[i] & 0xffff); i += words[i] >> 16
    return result


# (name, op, shader and model arguments, the buffer's guest address (high, low), the predicate input at c0 0x150)
HI, LO = 2, 0x10000   # the buffer at guest address 0x2_0001_0000
CASES = [
    ('cas_swap', 'cas', dict(compare=INIT[0], value=99), (HI, LO), 1),
    ('cas_mismatch', 'cas', dict(compare=7, value=99), (HI, LO), 1),
    ('cas_positive_disp', 'cas', dict(disp=4, compare=INIT[1], value=99), (HI, LO), 1),
    ('cas_negative_disp', 'cas', dict(disp=-4, advance=8, compare=INIT[1], value=99), (HI, LO), 1),
    ('cas_negative_disp_borrow', 'cas', dict(disp=-8, advance=12, compare=INIT[1], value=99), (1, 0xfffffff8), 1),   # 0x1_fffffff8 + 12 - 8 = 0x1_fffffffc
    ('cas_not_executed', 'cas', dict(pred_inv=True, compare=INIT[0], value=99, runs=False), (HI, LO), 1),
    ('cas_runtime_pred', 'cas', dict(runtime_pred=True, compare=INIT[0], value=99), (HI, LO), 1),
    ('cas_runtime_pred_false', 'cas', dict(runtime_pred=True, compare=INIT[0], value=99, runs=False), (HI, LO), 0),
    ('cas_32bit_address', 'cas', dict(extended=False, compare=INIT[0], value=99), (0, LO), 1),
    ('cas_rd_is_ra', 'cas', dict(rd=2, rb=8, compare=INIT[0], value=99), (HI, LO), 1),   # EA SPORTS FC 27's form: ATOM.E.CAS R6, [R6], R8, R9
    ('cas_rd_is_rb', 'cas', dict(rd=6, compare=INIT[0], value=99), (HI, LO), 1),
    ('cas_rd_is_rb1', 'cas', dict(rd=7, compare=INIT[0], value=99), (HI, LO), 1),
    ('cas_rd_rz', 'cas', dict(rd=255, compare=INIT[0], value=99), (HI, LO), 1),
    ('ldg_negative_disp', 'ldg', dict(disp=-4, advance=8), (HI, LO), 1),
    ('ldg_negative_disp_borrow', 'ldg', dict(disp=-8, advance=12), (1, 0xfffffff8), 1),
    ('red_negative_disp', 'red', dict(disp=-4, advance=8, value=5), (HI, LO), 1),
    ('stg_negative_disp', 'stg', dict(disp=-4, advance=8, value=0x5a5a1234), (HI, LO), 1),
    ('red_negative_disp_32bit_address', 'red', dict(extended=False, disp=-4, advance=8, value=5), (0, LO), 1),
    ('pointer_cas', 'cas', dict(via='pointer', compare=INIT[0], value=99), (HI, LO), 1),
    ('pointer_cas_negative_disp', 'cas', dict(via='pointer', disp=-4, advance=8, compare=INIT[1], value=99), (HI, LO), 1),
    ('pointer_cas_negative_disp_borrow', 'cas', dict(via='pointer', disp=-8, advance=12, compare=INIT[1], value=99), (1, 0xfffffff8), 1),
    ('pointer_ldg_negative_disp', 'ldg', dict(via='pointer', disp=-4, advance=8), (HI, LO), 1),
    ('pointer_ldg_negative_disp_borrow', 'ldg', dict(via='pointer', disp=-8, advance=12), (1, 0xfffffff8), 1),
    ('pointer_red_negative_disp', 'red', dict(via='pointer', disp=-4, advance=8, value=5), (HI, LO), 1),
    ('pointer_stg', 'stg', dict(via='pointer', advance=16, value=0x5a5a1234), (HI, LO), 1),
    ('pointer_stg_negative_disp', 'stg', dict(via='pointer', disp=-4, advance=8, value=0x5a5a1234), (HI, LO), 1),
    ('pointer_stg_negative_disp_borrow', 'stg', dict(via='pointer', disp=-8, advance=12, value=0x5a5a1234), (1, 0xfffffff8), 1),
]
SHADER_ARGS = ('via', 'disp', 'advance', 'extended', 'pred_inv', 'runtime_pred', 'compare', 'value', 'rd', 'rb')


@unittest.skipUnless(os.environ.get('DMSH_TEST_XLATE'), 'translator not configured (DMSH_TEST_XLATE)')
class GlobalMemory(unittest.TestCase):
    def translate(self, work, key, code):
        (work / (key + '.bin')).write_bytes(code)
        (work / 'jobs.json').write_text(json.dumps([dict(key=key, stage='cs', code=str(work / (key + '.bin')), local=[1, 1, 1], debug=True)]))
        return subprocess.run([os.environ['DMSH_TEST_XLATE'], str(work / 'jobs.json'), str(work)], capture_output=True, text=True)

    def test_cases(self):
        with tempfile.TemporaryDirectory(prefix='dm-global-memory-') as tmp:
            work = Path(tmp)
            for name, op, args, (hi, lo), pred_input in CASES:
                with self.subTest(name):
                    result = self.translate(work, name, shader(op, **{k: v for k, v in args.items() if k in SHADER_ARGS}))
                    self.assertEqual(result.returncode, 0, result.stderr)
                    res = json.loads((work / (name + '.res.json')).read_text())
                    self.assertFalse([n for n in res['notes'] if 'not implemented' in n], res['notes'])
                    pool = {(b['cb_slot'], b['cb_offset']) for b in res['sbufs']} & {(255, 0), (255, 1)}   # the pool table and its write log
                    self.assertEqual(bool(pool), args.get('via') == 'pointer', res['sbufs'])
                    spv = work / (name + '.spv')
                    subprocess.run(['spirv-val', '--target-env', 'vulkan1.1', str(spv)], check=True)
                    if op == 'cas' and args.get('runs', True):
                        self.assertIn(OP_ATOMIC_COMPARE_EXCHANGE, spirv_opcodes(spv), 'ATOM.CAS must compare and exchange')
                    msl = work / (name + '.metal')
                    subprocess.run([str(SPIRV_CROSS), *XC, str(spv), '--output', str(msl)], check=True)
                    c0 = {0x140: lo, 0x144: hi, 0x148: 4096, 0x150: pred_input}
                    want = expected(op, guest=hi << 32 | lo, **args)
                    self.metal(work, name, msl, res['sbufs'], c0, want, [f'w{i}={want[i]:#x}' for i in (2, 3)] + [f'guest={hi << 32 | lo:#x}'] if pool else [])

    def metal(self, work, name, msl, sbufs, c0, want, extra):
        if os.environ.get('DMSH_TEST_METAL') != '1':
            return
        for sdk in os.environ.get('DMSH_TEST_METAL_SDKS', 'macosx').split(','):
            self.assertIn(sdk, ('macosx', 'iphoneos'))
            air, lib = work / f'{name}.{sdk}.air', work / f'{name}.{sdk}.metallib'
            subprocess.run([*(dmsh_chain.MAC_METAL if sdk == 'macosx' else ios_metal.METAL), str(msl), '-o', str(air)], check=True)
            subprocess.run(['xcrun', '-sdk', sdk, 'metallib', str(air), '-o', str(lib)], check=True)
            if sdk != 'macosx' or os.environ.get('DMSH_TEST_GPU') != '1':
                continue
            exe = work / 't_global_memory'
            if not exe.exists():
                subprocess.run(['clang', '-fobjc-arc', '-O1', '-Wall', '-Werror', str(ROOT / 'dm/gfx/tests/t_global_memory.m'),
                                '-framework', 'Foundation', '-framework', 'Metal', '-o', str(exe)], check=True)
            ids = dict(re.findall(r'\b(cp_\w+) \[\[id\((\d+)\)\]\]', msl.read_text()))   # argument buffer members
            role = {(255, 0): 'map', (255, 1): 'log'}
            members = [f'{role[b["cb_slot"], b["cb_offset"]]}={ids["cp_s%d" % b["slot"]]}' for b in sbufs if (b['cb_slot'], b['cb_offset']) in role]
            members.append('s=' + ','.join(ids['cp_s%d' % b['slot']] for b in sbufs if b['cb_slot'] == 0))   # every one of the c0 descriptor's storage buffers
            if 'cp_c0' in ids: members.append('c0=' + ids['cp_c0'])
            sblen_key = f'cp_c{dmsh_abi.SBLEN_BANK}'
            if sblen_key in ids:
                bounded = ','.join(str(b['slot']) for b in sbufs if b['cb_slot'] == 0 and b['flags'] & 2)
                members.append(f'sblen={ids[sblen_key]}:{bounded}')
            run = subprocess.run([str(exe), str(lib), *members, *(f'{o:#x}={v:#x}' for o, v in c0.items()), *extra],
                                 check=True, capture_output=True, text=True, env=dict(os.environ, MTL_DEBUG_LAYER='1'))
            got = [int(x, 16) for x in run.stdout.split()]
            bad = [f'word {i}: {g:#x}, want {w:#x}' for i, (g, w) in enumerate(zip(got, want)) if g != w]
            self.assertEqual((len(got), bad), (1024, []))

    def test_unsupported_cas_forms_fail(self):
        # The 64-bit form, bits 50..51 set, an odd Rb and RZ: no compiled form has them, so translation stops rather than guess
        with tempfile.TemporaryDirectory(prefix='dm-global-cas-reject-') as tmp:
            work = Path(tmp)
            for name, code in (('b64', shader('cas', size64=True)), ('bits50_1', shader('cas', bits50=1)), ('bits50_2', shader('cas', bits50=2)),
                               ('bits50_3', shader('cas', bits50=3)), ('rb_odd', shader('cas', rb=5)), ('rb_rz', shader('cas', rb=255))):
                with self.subTest(name):
                    result = self.translate(work, name, code)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('ATOM.CAS at 0x', result.stderr)
                    self.assertFalse((work / (name + '.spv')).exists())

    def test_prmt_constant_selector(self):
        # Constant-selector PRMT must fold into shift+mask ops with zero extract_bits (air.ubfe)
        # and produce bit-exact results across generic packs, identity, zero-source, sign-extension, and F4E mode.
        base = encoder()
        prmt_base = int('001101101100' + '0' * 52, 2)   # InstEmit.PrmtI (InstTable.cs row 239)
        def ldc(r, off): return base('Ldc') | (4 << 48) | (off << 20) | (7 << 16) | (255 << 8) | r
        def ldg(rd, rbase, disp): return base('Ldg') | (4 << 48) | (1 << 45) | ((disp & 0xffffff) << 20) | (7 << 16) | (rbase << 8) | rd
        def stg(rval, rbase, disp): return base('Stg') | (4 << 48) | (1 << 45) | ((disp & 0xffffff) << 20) | (7 << 16) | (rbase << 8) | rval
        def prmti(rd, ra, imm16, rc, mode=0):
            return prmt_base | ((mode & 0xf) << 48) | (rc << 39) | ((imm16 & 0xffff) << 20) | (7 << 16) | (ra << 8) | rd

        # Load two runtime words from buffer[0] and buffer[1] (so constant folding cannot erase them):
        # INIT[0] = 0xabcd0000, INIT[1] = 0xabcd0001
        a_val, b_val = INIT[0], INIT[1]
        cases = [
            (0x7610, 0, False),  # half2 low/high pack: (a & 0xffff) | (b & 0xffff0000)
            (0x5410, 0, False),  # (a & 0xffff) | (b << 16)
            (0x7632, 0, False),  # (a >> 16) | (b & 0xffff0000)
            (0x5432, 0, False),  # (a >> 16) | (b << 16)
            (0x3210, 0, False),  # identity low
            (0x7654, 0, False),  # identity high
            (0x8880, 0, False),  # sign-extend byte 0 of a (0x00 -> 0x00)
            (0xbbb3, 0, False),  # sign-extend byte 3 of a (0xab -> 0xff)
            (0x4440, 0, True),   # high = RZ (constant 0) -> a & 0xff
            (0x0001, 1, False),  # F4E s=1 -> bytes 1,2,3 of a + byte 0 of b
            (0x0002, 2, False),  # B4E s=2 -> bytes 2,1,0 of a + byte 7 of b
        ]
        def ref_prmt(lo, hi, sel, mode):
            out = 0
            for i in range(4):
                if mode == 0: k = (sel >> (i * 4)) & 0xf
                elif mode == 1: k = (sel & 3) + i
                elif mode == 2: k = ((sel & 3) - i) & 7
                else: raise ValueError(mode)
                src = hi if (k & 4) else lo
                bv = (src >> ((k & 3) * 8)) & 0xff
                if k & 8: bv = 0xff if (bv & 0x80) else 0
                out |= bv << (i * 8)
            return out

        ops = [ldc(2, 0x140), ldc(3, 0x144), ldg(4, 2, 0), ldg(5, 2, 4)]
        want = list(INIT)
        for idx, (sel, mode, high_zero) in enumerate(cases):
            rc = 255 if high_zero else 5
            ops.append(prmti(6, 4, sel, rc, mode))
            ops.append(stg(6, 2, (16 + idx) * 4))
            want[16 + idx] = ref_prmt(a_val, 0 if high_zero else b_val, sel, mode)
        ops.append(base('Exit') | (7 << 16) | 15)
        words = []
        for i, o in enumerate(ops):
            if i % 3 == 0: words.append(0)
            words.append(o)
        code = struct.pack('<%dQ' % len(words), *words)

        with tempfile.TemporaryDirectory(prefix='dm-prmt-const-') as tmp:
            work = Path(tmp)
            result = self.translate(work, 'prmt_const', code)
            self.assertEqual(result.returncode, 0, result.stderr)
            spv = work / 'prmt_const.spv'
            subprocess.run(['spirv-val', str(spv)], check=True)
            msl = work / 'prmt_const.metal'
            subprocess.run([str(SPIRV_CROSS), str(spv), *XC, '--output', str(msl)], check=True)
            msl_text = msl.read_text()
            self.assertNotIn('extract_bits', msl_text)
            res = json.loads((work / 'prmt_const.res.json').read_text())
            self.metal(work, 'prmt_const', msl, res['sbufs'], {0x140: 0, 0x144: 0, 0x148: 4096}, want, [])

    def test_raw_coalesce_value_numbering_and_intra_region_base_sharing(self):
        # Structural value numbering (pure ALU, read-only SSBO reloads, uniform-input Phis) and intra-region
        # same-base sharing at LCD across >= 3 guarded blocks without hoisting across mega-loops.
        base = encoder()
        table = (RYU / 'Decoders/InstTable.cs').read_text()
        def base_emit(emit):
            found = re.search(r'Add\("([01x]{64})", InstName\.\w+\s*,\s*InstEmit\.' + emit + r'\s*,', table)
            assert found, emit
            return int(found[1].replace('x', '0'), 2)
        shli = base_emit('ShlI')
        def mov(r, n): return base('Mov32i') | ((n & 0xffffffff) << 20) | (7 << 16) | (15 << 12) | r
        def ldc(r, off): return base('Ldc') | (4 << 48) | (off << 20) | (7 << 16) | (255 << 8) | r
        def ldg32(rd, ra, disp=0): return base('Ldg') | (4 << 48) | (1 << 45) | ((disp & 0xffffff) << 20) | (7 << 16) | (ra << 8) | rd
        def ldg64(rd, ra, disp=0): return base('Ldg') | (5 << 48) | (1 << 45) | ((disp & 0xffffff) << 20) | (7 << 16) | (ra << 8) | rd
        def stg32(rv, ra, disp=0): return base('Stg') | (4 << 48) | (1 << 45) | ((disp & 0xffffff) << 20) | (7 << 16) | (ra << 8) | rv
        def sts32(rv, ra, disp=0): return base('Sts') | (4 << 48) | ((disp & 0xffffff) << 20) | (7 << 16) | (ra << 8) | rv
        def iadd(rd, ra, rb, cc=False, x=False):
            return base('Iadd') | (int(cc) << 47) | (int(x) << 43) | (rb << 20) | (7 << 16) | (ra << 8) | rd
        def iadd32i(rd, ra, imm): return base('Iadd32i') | ((imm & 0xffffffff) << 20) | (7 << 16) | (ra << 8) | rd
        def shl_i(rd, ra, imm): return shli | ((imm & 0xfffff) << 20) | (7 << 16) | (ra << 8) | rd
        def isetp_eq(pd, ra, rb): return base('Isetp') | (2 << 49) | (7 << 39) | (rb << 20) | (7 << 16) | (ra << 8) | (pd << 3) | 7
        def pack_ops(items):
            # items: ints (instructions) or ('label', name) or ('bra', pred, inv, target_name)
            # Assign byte addresses accounting for 1 scheduling word per 3 instructions.
            insts = []
            labels = {}
            for it in items:
                if isinstance(it, tuple) and it[0] == 'label':
                    labels[it[1]] = len(insts)
                else:
                    insts.append(it)
            def byte_addr(idx):
                return (idx + (idx // 3) + 1) * 8
            words = []
            for i, it in enumerate(insts):
                if i % 3 == 0:
                    words.append(0)
                if isinstance(it, tuple) and it[0] == 'bra':
                    _, pred, inv, tgt = it
                    rel = byte_addr(labels[tgt]) - (byte_addr(i) + 8)
                    op = base('Bra') | ((rel & 0xffffff) << 20) | (int(inv) << 19) | (pred << 16) | 15
                    words.append(op)
                else:
                    words.append(it)
            return struct.pack('<%dQ' % len(words), *words)

        def add64_ptr_off(dst, ptr, off):
            return [iadd(dst, ptr, off, cc=True), iadd(dst + 1, ptr + 1, 255, x=True)]

        with tempfile.TemporaryDirectory(prefix='dm-raw-vn-share-') as tmp:
            work = Path(tmp)
            guest = (HI << 32) | LO

            # 1) Pure-ALU + uniform-Phi value numbering coalesces two raw loads whose (idx << 2) offset is
            #    recomputed independently inside a runtime branch and merged via Phi before the second load.
            vn_ops = [
                ldc(12, 0x140), ldc(13, 0x144),
                ldg64(2, 12, 8),               # R2/R3 = raw pointer P
                ldc(10, 0x154),                # R10 = runtime word index (e.g. 5)
                shl_i(14, 10, 2),              # R14 = idx << 2
                *add64_ptr_off(16, 2, 14),     # R16/R17 = P + (idx << 2)
                ldg32(4, 16, 0),               # R4 = [P + (idx << 2)]
                ldc(20, 0x150), mov(21, 1), isetp_eq(0, 20, 21),
                ('bra', 0, True, 'skip_recomp'),
                shl_i(14, 10, 2),              # distinct SSA R14 = idx << 2
                ('label', 'skip_recomp'),
                iadd32i(15, 14, 4),            # R15 = phi(R14) + 4
                *add64_ptr_off(18, 2, 15),     # R18/R19 = P + (idx << 2) + 4
                ldg32(5, 18, 0),               # R5 = [P + (idx << 2) + 4]
                iadd(6, 4, 5),
                stg32(6, 12, 0x20),            # out[8] = R4 + R5
                base('Exit') | (7 << 16) | 15,
            ]
            res = self.translate(work, 'vn_phi', pack_ops(vn_ops))
            self.assertEqual(res.returncode, 0, res.stderr)
            spv, msl = work / 'vn_phi.spv', work / 'vn_phi.metal'
            subprocess.run(['spirv-val', '--target-env', 'vulkan1.1', str(spv)], check=True)
            subprocess.run([str(SPIRV_CROSS), *XC, str(spv), '--output', str(msl)], check=True)
            msl_text = msl.read_text()
            self.assertEqual(len(re.findall(r'\bdmsh_raw_base\(', msl_text)), 2, 'expected 1 dmsh_raw_base def + 1 call')
            meta = json.loads((work / 'vn_phi.res.json').read_text())
            for cond_val in (0, 1):
                want = list(INIT)
                want[2], want[3] = LO, HI
                want[8] = (want[5] + want[6]) & 0xffffffff
                c0 = {0x140: LO, 0x144: HI, 0x148: 4096, 0x150: cond_val, 0x154: 5}
                self.metal(work, f'vn_phi_{cond_val}', msl, meta['sbufs'], c0, want,
                           [f'w2={LO:#x}', f'w3={HI:#x}', f'guest={guest:#x}'])

            # 2) Intra-region same-base sharing (Step 3): 3 distinct guarded blocks sharing one raw base pointer
            #    pre-resolve it once with dmsh_raw_inv_base at their LCD and use dmsh_raw_base_fast in each block.
            share_ops = [
                ldc(12, 0x140), ldc(13, 0x144),
                ldg64(2, 12, 8),               # R2/R3 = raw pointer P
                mov(6, 0),                     # accumulator
                mov(21, 1),
            ]
            for bi, (cond_off, idx_off) in enumerate(((0x150, 0x154), (0x160, 0x158), (0x164, 0x15c))):
                lbl = f'skip_{bi}'
                share_ops += [
                    ldc(20, cond_off), isetp_eq(0, 20, 21),
                    ('bra', 0, True, lbl),
                    ldc(14, idx_off),          # dynamic word index
                    shl_i(14, 14, 2),          # dynamic byte offset d_i = idx << 2
                    *add64_ptr_off(16, 2, 14),
                    ldg32(4, 16, 0),
                    iadd32i(15, 14, 4),
                    *add64_ptr_off(18, 2, 15),
                    ldg32(5, 18, 0),
                    iadd(6, 6, 4),
                    iadd(6, 6, 5),
                    ('label', lbl),
                ]
            share_ops += [
                stg32(6, 12, 0x20),
                base('Exit') | (7 << 16) | 15,
            ]
            res = self.translate(work, 'intra_share', pack_ops(share_ops))
            self.assertEqual(res.returncode, 0, res.stderr)
            spv, msl = work / 'intra_share.spv', work / 'intra_share.metal'
            subprocess.run(['spirv-val', '--target-env', 'vulkan1.1', str(spv)], check=True)
            subprocess.run([str(SPIRV_CROSS), *XC, str(spv), '--output', str(msl)], check=True)
            msl_text = msl.read_text()
            self.assertEqual(len(re.findall(r'\bdmsh_raw_inv_base\(', msl_text)), 2, 'expected 1 dmsh_raw_inv_base def + 1 call at LCD')
            self.assertEqual(len(re.findall(r'\bdmsh_raw_base_fast\(', msl_text)), 4, 'expected 1 dmsh_raw_base_fast def + 3 calls')
            meta = json.loads((work / 'intra_share.res.json').read_text())
            want = list(INIT)
            want[2], want[3] = LO, HI
            want[8] = (want[4] + want[5] + want[10] + want[11] + want[16] + want[17]) & 0xffffffff
            c0 = {0x140: LO, 0x144: HI, 0x148: 4096, 0x150: 1, 0x160: 1, 0x164: 1, 0x154: 4, 0x158: 10, 0x15c: 16}
            self.metal(work, 'intra_share', msl, meta['sbufs'], c0, want,
                       [f'w2={LO:#x}', f'w3={HI:#x}', f'guest={guest:#x}'])

            # 3) Read-only SSBO reload + Phi coalescing (zero global/SSBO writes -> coalesces) vs
            #    soundness guard (shader with STG -> stays conservatively uncoalesced across reloaded pointer).
            def ro_reload_shader(with_global_write):
                ops = [
                    ldc(12, 0x140), ldc(13, 0x144),
                    ldg64(2, 12, 8),           # R2/R3 = P from SSBO
                    ldg32(4, 2, 0),            # R4 = [P + 0]
                    ldc(20, 0x150), mov(21, 1), isetp_eq(0, 20, 21),
                    ('bra', 0, True, 'skip_reload'),
                    ldg64(2, 12, 8),           # reload P' from same SSBO + offset
                    ('label', 'skip_reload'),
                    mov(15, 4),
                    *add64_ptr_off(18, 2, 15), # R18/R19 = phi(P, P') + 4
                    ldg32(5, 18, 0),           # R5 = [phi(P, P') + 4]
                    iadd(6, 4, 5),
                ]
                if with_global_write:
                    ops.append(stg32(6, 12, 0x20))
                else:
                    ops += [mov(22, 0), sts32(6, 22, 0)]
                ops.append(base('Exit') | (7 << 16) | 15)
                return pack_ops(ops)

            for name, with_write, want_calls in (('ro_sbuf_coalesce', False, 2), ('rw_sbuf_no_alias', True, 0)):
                res = self.translate(work, name, ro_reload_shader(with_write))
                self.assertEqual(res.returncode, 0, res.stderr)
                spv, msl = work / f'{name}.spv', work / f'{name}.metal'
                subprocess.run(['spirv-val', '--target-env', 'vulkan1.1', str(spv)], check=True)
                subprocess.run([str(SPIRV_CROSS), *XC, str(spv), '--output', str(msl)], check=True)
                self.assertEqual(len(re.findall(r'\bdmsh_raw_base\(', msl.read_text())), want_calls, name)


if __name__ == '__main__':
    unittest.main()
