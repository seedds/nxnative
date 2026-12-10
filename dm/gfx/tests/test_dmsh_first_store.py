"""First-invocation compute preamble stores (Ryujinx StructuredIr FirstStoreHoist, TranslationFlags.MetalFirstStore):
recognised on the typed AST before SPIR-V emission and storage-bounds/sparse lowering, taken out of the shader for the host
(nvn_mtl.m storage_initial_store), while anything else stays untouched. Covers Splatoon Raiders' Hoian_Proc 029d9c3ec1fcb39f
and Mario Kart World's scenery/grass builders 2ce9071c2f22d74f, 5fea9b7ddb30e8a8, 0823b08c2027a38d, a52144763f3f4d33,
9d65b36d2c14177f and 649e36162cad9e79."""
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_dmsh_maxwell_ftz import EXIT, PT, RZ, TOOLS, code, op, sts   # noqa: E402
from test_dmsh_nvn2_buffers import EXIT as A_EXIT, ULDC64_C0_10, inst   # noqa: E402
from test_dmsh_storage_offset import iadd_c, ldg, shl_i   # noqa: E402
sys.path.insert(0, str(TOOLS))
import dmsh_chain, dmsh_geometry   # noqa: E402

DEFAULT_XLATE = TOOLS / 'dmsh_xlate_bin/dmsh_xlate'
XLATE = os.environ.get('DMSH_TEST_XLATE') or (str(DEFAULT_XLATE) if DEFAULT_XLATE.exists() else '')

# Maxwell encoders
SR_TID_X, SR_TID_Y, SR_CTAID_X, SR_CTAID_Y, SR_CTAID_Z = 0x21, 0x22, 0x25, 0x26, 0x27
BAR_SYNC = 0xf0a8000000070000   # BAR.SYNC 0
CMP_EQ, CMP_NE = 2, 5


def s2r(rd, sr): return op(0xf0c8, 48) | sr << 20 | rd
def iadd_neg_a(rd, ra, rb): return op(0x5c10, 48, rd=rd, a=ra, b=rb) | 1 << 49   # IADD Rd, -Ra, Rb
def isetp(p, cmp_op, ra, rb, pred=PT, psrc=PT, bop=0):
    # ISETP.<cmp>.<AND|OR|XOR> p, PT, ra, rb, psrc (bop: 0=AND, 1=OR, 2=XOR at bits 45..46)
    return 0x5b60 << 48 | cmp_op << 49 | bop << 45 | psrc << 39 | rb << 20 | pred << 16 | ra << 8 | p << 3 | PT
def mov32i(rd, imm, pred=PT): return 0x010 << 52 | (imm & 0xffffffff) << 20 | pred << 16 | rd
def stg_off(a, rs, off, pred=PT): return 0xeed8 << 48 | 4 << 48 | 1 << 45 | (off & 0xffffff) << 20 | pred << 16 | a << 8 | rs


# Ampere encoders (hi, lo)
def a_wait(i): return (i[0] | 0x3f << 52, i[1])
def a_s2r(rd, sr): return (0x000e260000000000 | sr << 8, 0x0000000000007919 | rd << 16)
def a_shl(rd, ra, sh): return (0x000fe20000000000 | 3 << 9 | 1 << 11 | 0xff, 0x7819 | rd << 16 | ra << 24 | sh << 32)
def a_neg(rd, ra): return (0x000fe20000000000 | 1 << 8 | 7 << 17 | 7 << 20 | 0xff, 0x7210 | rd << 16 | ra << 24 | 0xff << 32)
def a_isetp(p, cmp_op, ra, rb, psrc=7):
    return (0x000fe20000000000 | cmp_op << 12 | p << 17 | 7 << 20 | psrc << 23, 0x720c | ra << 24 | rb << 32)
def a_mov_imm(rd, imm, pred=7): return (0x000fe20000000f00, 0x802 | pred << 12 | rd << 16 | (imm & 0xffffffff) << 32)
def a_mov_reg(rd, rb, pred=7): return (0x000fe20000000f00, 0x202 | pred << 12 | rd << 16 | rb << 32)
def a_mov_c(rd, bank, off, pred=7): return (0x000fe20000000f00, 0xa02 | pred << 12 | rd << 16 | off << 38 | bank << 54)
def a_add(rd, ra, rb): return (0x000fe20000000000 | 7 << 17 | 7 << 20 | 0xff, 0x7210 | rd << 16 | ra << 24 | rb << 32)
def a_bra(skip_insts, pred=7):
    w = 0x947 | pred << 12 | 0xff << 24 | ((skip_insts * 4) & ((1 << 48) - 1)) << 34 | 7 << 87
    return (w >> 64, w & ((1 << 64) - 1))
def a_stg_ur(ur, rb, off, pred=7):
    return (0x000fe20008000000 | 4 << 9 | ur, 0x986 | pred << 12 | 0xff << 24 | rb << 32 | (off & 0xffffff) << 40)
def a_stg_ur_reg(ur, ra, rb, pred=7):
    return (0x000fe20008000000 | 4 << 9 | ur, 0x986 | pred << 12 | ra << 24 | rb << 32)


def translate(code_bytes, **job_extra):
    with tempfile.TemporaryDirectory(prefix='first_store_') as d:
        work = Path(d)
        (work / 'k.bin').write_bytes(code_bytes)
        job = dict(key='k', stage='cs', code=str(work / 'k.bin'), tex={}, img={}, attr={}, fout={}, shared=0x1000, debug=True)
        job.update(job_extra)
        if job.get('local') is None:
            job.pop('local', None)
        (work / 'jobs.json').write_text(json.dumps([job]))
        r = subprocess.run([XLATE, str(work / 'jobs.json'), d], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
        res = json.loads((work / 'k.res.json').read_text())
        dmsh_geometry.flatten_sets(work / 'k.spv')
        r = subprocess.run([str(TOOLS / 'spirv_cross_bin/spirv-cross'), '--msl', '--msl-version', dmsh_chain.MSL_VERSION,
                            '--msl-argument-buffers', '--msl-texture-buffer-native', str(work / 'k.spv')],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        return res, r.stdout


def maxwell_1d(shift=5, cmp_op=CMP_NE, stores=None, extra_pre=(), extra_post=(), ssbo_bank=0, ssbo_off=0x310):
    if stores is None:
        stores = [(0, RZ, 4)]   # (slot_delta_bytes, value_reg, word_byte_off)
    body = [
        s2r(1, SR_CTAID_X), s2r(2, SR_TID_X), shl_i(3, 1, shift),
        iadd_neg_a(4, 2, RZ), isetp(0, cmp_op, 4, 3),
        *extra_pre,
    ]
    used_slots = sorted({d for d, _, _ in stores})
    slot_reg = {}
    reg = 10
    for delta in used_slots:
        body += [iadd_c(reg, RZ, ssbo_bank, ssbo_off + delta, cc=True), iadd_c(reg + 1, RZ, ssbo_bank, ssbo_off + delta + 4, x=True)]
        slot_reg[delta] = reg
        reg += 2
    for delta, val_reg, off in stores:
        body.append(stg_off(slot_reg[delta], val_reg, off, pred=8))   # @!P0
    body += [*extra_post, sts(3, 0), EXIT]
    return code(*body)


@unittest.skipUnless(XLATE, 'dmsh_xlate binary not available')
class FirstStoreMaxwell(unittest.TestCase):
    def test_the_pattern(self):
        res, msl = translate(maxwell_1d(), local=[32, 1, 1])
        self.assertEqual(res.get('first_store'), [{'reg': 0, 'word': 1, 'value': 0}])
        self.assertNotIn('cp_s0', msl)
        self.assertNotIn('dmsh_sparse_storage_store', msl)

    def test_two_stores_across_two_ssbos(self):
        body = maxwell_1d(extra_pre=(mov32i(5, 7),), stores=[(0, RZ, 4), (0x20, 5, 12)])
        res, msl = translate(body, local=[32, 1, 1])
        self.assertEqual(res.get('first_store'), [{'reg': 0, 'word': 1, 'value': 0}, {'reg': 2, 'word': 3, 'value': 7}])
        self.assertNotIn('cp_s', msl)

    def test_split_blocks_with_held_local(self):
        # Mario Kart World 2ce9071c2f22d74f / 5fea9b7ddb30e8a8 shape: held local set under the same guard, 4 guarded stores
        body = maxwell_1d(
            shift=6,
            extra_pre=(iadd_neg_a(5, 2, RZ), mov32i(5, 1, pred=8)),
            stores=[(0, RZ, 0), (0, 5, 8), (0, 5, 12), (0, RZ, 4)],
            extra_post=(BAR_SYNC, sts(5, 4)),
        )
        for debug in (True, False):
            with self.subTest(debug=debug):
                res, msl = translate(body, local=[64, 1, 1], debug=debug)
                self.assertEqual(res.get('first_store'), [
                    {'reg': 0, 'word': 0, 'value': 0},
                    {'reg': 0, 'word': 2, 'value': 1},
                    {'reg': 0, 'word': 3, 'value': 1},
                    {'reg': 0, 'word': 1, 'value': 0},
                ])
                self.assertNotIn('dmsh_sparse_storage_store', msl)
                self.assertIn('threadgroup_barrier', msl)

    def test_other_shapes_stay(self):
        for name, raw, extra in (
            ('wrong_shift', maxwell_1d(shift=4), dict(local=[32, 1, 1])),
            ('opposite_cond', maxwell_1d(cmp_op=CMP_EQ), dict(local=[32, 1, 1])),
            ('2d_local_on_1d_guard', maxwell_1d(), dict(local=[32, 2, 1])),
            ('no_local', maxwell_1d(), dict(local=None)),
            ('unknown_value', maxwell_1d(stores=[(0, 3, 4)]), dict(local=[32, 1, 1])),
            ('more_than_four_stores', maxwell_1d(stores=[(0, RZ, 4 * i) for i in range(5)]), dict(local=[32, 1, 1])),
            ('guarded_store_after_barrier', maxwell_1d(extra_post=(BAR_SYNC, stg_off(10, RZ, 36, pred=8))), dict(local=[32, 1, 1])),
            ('non_c0_sbufu', maxwell_1d(ssbo_bank=3, ssbo_off=0x10), dict(local=[32, 1, 1])),
            ('mesh_stage_skipped', maxwell_1d(), dict(local=[32, 1, 1], mesh_stage={'kind': 'ms'})),
            ('preceding_storage_load', maxwell_1d(extra_pre=(iadd_c(12, RZ, 0, 0x310, cc=True), iadd_c(13, RZ, 0, 0x314, x=True), ldg(6, 12), sts(6, 8))), dict(local=[32, 1, 1])),
        ):
            with self.subTest(case=name):
                res, msl = translate(raw, **extra)
                self.assertIsNone(res.get('first_store'), res.get('first_store'))
                self.assertIn('cp_s0', msl)

    def test_2d_rows_and_setup(self):
        # Mario Kart World 0823b08c2027a38d ([8, 8, 1]): (-tid.y == cta.y << 3) && (-tid.x == cta.x << 3) && (cta.z == 0)
        def rows(extra_in_guard=()):
            body = (
                s2r(1, SR_CTAID_Y), s2r(2, SR_TID_Y), s2r(3, SR_TID_X), s2r(4, SR_CTAID_X), s2r(5, SR_CTAID_Z),
                shl_i(6, 1, 3), iadd_neg_a(7, 2, RZ), isetp(0, CMP_NE, 7, 6),          # P0 = (-tid.y != cta.y << 3)
                shl_i(8, 4, 3), iadd_neg_a(9, 3, RZ), isetp(1, CMP_EQ, 9, 8, psrc=8),  # P1 = (-tid.x == cta.x << 3) && !P0
                isetp(2, CMP_EQ, 5, RZ, psrc=1),                                       # P2 = (cta.z == 0) && P1
                iadd_c(10, RZ, 0, 0x310, cc=True), iadd_c(11, RZ, 0, 0x314, x=True),
                stg_off(10, RZ, 4, pred=2),                                            # @P2 STG [s0+4], 0
                *extra_in_guard,
                BAR_SYNC, sts(5, 0), EXIT,
            )
            return code(*body)

        res, msl = translate(rows(), local=[8, 8, 1])
        self.assertEqual(res.get('first_store'), [{'reg': 0, 'word': 1, 'value': 0}])
        self.assertNotIn('cp_s0', msl)

        for local in ([8, 4, 1], [4, 8, 1], [8, 8, 2], [64, 1, 1]):
            with self.subTest(local=local):
                res, _ = translate(rows(), local=local)
                self.assertIsNone(res.get('first_store'))

        # More than stores inside the guarded block (649e36162cad9e79 shape: also writes shared memory under @P2) stays untouched
        sts_p2 = (op(0xef58, 48, rd=5, a=RZ) & ~(0xf << 16)) | 2 << 16 | 4 << 48 | 8 << 20
        res, msl = translate(rows(extra_in_guard=(sts_p2,)), local=[8, 8, 1])
        self.assertIsNone(res.get('first_store'))
        self.assertIn('cp_s0', msl)


@unittest.skipUnless(XLATE, 'dmsh_xlate binary not available')
class FirstStoreAmpere(unittest.TestCase):
    """Switch 2 (Ampere sm86) Mario Kart World 2ce9071c2f22d74f / 5fea9b7ddb30e8a8: four split guarded stores of literals
    and a held local to a sized sparse c[0] SSBO, plus a later unconditional store to the same SSBO (GitHub issue #3662)."""

    def mkw_split(self):
        return b''.join(inst(*i) for i in (
            ULDC64_C0_10,            # UR4:UR5 = c[0][0x10] -> SSBO slot 0 (nvn2_cs=[0, 1, 0, 0x20, 0])
            a_s2r(1, SR_CTAID_X),    # R1 = CTAID.X
            a_s2r(2, SR_TID_X),      # R2 = TID.X
            a_wait(a_shl(3, 1, 6)),  # R3 = R1 << 6
            a_wait(a_neg(4, 2)),     # R4 = ~R2 + 1
            a_isetp(0, CMP_NE, 4, 3),
            a_mov_reg(5, 4),         # R5 = -tid.x
            a_mov_imm(5, 1, 8),      # @!P0 R5 = 1
            a_stg_ur(4, 0xff, 0, 8),
            a_stg_ur(4, 5, 8, 8),
            a_stg_ur(4, 5, 12, 8),
            a_stg_ur(4, 0xff, 4, 8),
            a_stg_ur(4, 5, 16, 7),   # unconditional store to word 4 stays in shader with bounded + sparse fallback
            A_EXIT,
        ))

    def test_mkw_split_sparse_held_local(self):
        for debug in (True, False):
            with self.subTest(debug=debug):
                res, msl = translate(self.mkw_split(), arch='sm86', nvn2_cs=[0, 1, 0, 0x20, 0], local=[64, 1, 1], debug=debug)
                self.assertEqual(res.get('first_store'), [
                    {'reg': 0, 'word': 0, 'value': 0},
                    {'reg': 0, 'word': 2, 'value': 1},
                    {'reg': 0, 'word': 3, 'value': 1},
                    {'reg': 0, 'word': 1, 'value': 0},
                ])
                # Only the unconditional word-4 store remains in main0 (with its sparse fallback); words 0..3 are gone
                self.assertEqual(msl.count('dmsh_sparse_storage_store('), 2, msl)   # definition + word 4 call
                self.assertIn('dmsh_sparse_storage_store(uint(4),', msl)
                for w in (0, 1, 2, 3):
                    self.assertNotIn(f'dmsh_sparse_storage_store(uint({w}),', msl)

    def test_wrong_local_size_stays(self):
        res, msl = translate(self.mkw_split(), arch='sm86', nvn2_cs=[0, 1, 0, 0x20, 0], local=[32, 1, 1])
        self.assertIsNone(res.get('first_store'))
        self.assertEqual(msl.count('dmsh_sparse_storage_store('), 6, msl)   # definition + all 5 calls

    def test_mkw_rows_2d_sparse(self):
        # Switch 2 Ampere 0823b08c2027a38d ([8, 8, 1]): (-tid.y == cta.y << 3) && (-tid.x == cta.x << 3) && (cta.z == 0)
        # P0 = (-tid.y != cta.y << 3); P1 = (-tid.x == cta.x << 3) && !P0; P2 = (cta.z == 0) && P1; @P2 STG [s0+4], RZ
        code_2d = b''.join(inst(*i) for i in (
            ULDC64_C0_10,
            a_s2r(1, SR_CTAID_Y), a_s2r(2, SR_TID_Y), a_s2r(3, SR_TID_X), a_s2r(4, SR_CTAID_X), a_s2r(5, SR_CTAID_Z),
            a_wait(a_shl(6, 1, 3)), a_wait(a_neg(7, 2)), a_isetp(0, CMP_NE, 7, 6),
            a_wait(a_shl(8, 4, 3)), a_wait(a_neg(9, 3)), a_isetp(1, CMP_EQ, 9, 8, psrc=8),
            a_wait(a_isetp(2, CMP_EQ, 5, 0xff, psrc=1)),
            a_stg_ur(4, 0xff, 4, pred=2),
            A_EXIT,
        ))
        res, msl = translate(code_2d, arch='sm86', nvn2_cs=[0, 1, 0, 0x20, 0], local=[8, 8, 1])
        self.assertEqual(res.get('first_store'), [{'reg': 0, 'word': 1, 'value': 0}])
        self.assertNotIn('dmsh_sparse_storage_store', msl)
        for bad_local in ([8, 4, 1], [4, 8, 1], [8, 8, 2], [64, 1, 1]):
            with self.subTest(local=bad_local):
                res, _ = translate(code_2d, arch='sm86', nvn2_cs=[0, 1, 0, 0x20, 0], local=bad_local)
                self.assertIsNone(res.get('first_store'))

    def mkw_grass_cull_c1(self, *, off_bank=1, off_byte=0, val_from_c1=False, escape_local=False, branched=True):
        # Mario Kart World GrassCullGrid (a52144763f3f4d33 / 9d65b36d2c14177f, [32, 1, 1]):
        # if ((cta.x << 5) + tid.x == 0) { word = c[1][off_byte] >> 2; s0[word] = val; }
        body = [
            ULDC64_C0_10,            # UR4:UR5 = c[0][0x10] -> SSBO slot 0
            a_s2r(1, SR_CTAID_X),    # R1 = CTAID.X
            a_s2r(2, SR_TID_X),      # R2 = TID.X
            a_wait(a_shl(3, 1, 5)),  # R3 = R1 << 5
            a_wait(a_add(4, 3, 2)),  # R4 = (CTAID.X << 5) + TID.X
            a_wait(a_isetp(0, CMP_NE, 4, 0xff)),
        ]
        if escape_local:
            body.append(a_mov_imm(6, 0))
        guarded = [a_mov_c(6, off_bank, off_byte, pred=7 if branched else 8)]
        val_reg = 0xff
        if val_from_c1:
            guarded.append(a_mov_c(7, 1, 4, pred=7 if branched else 8))
            val_reg = 7
        guarded.append(a_stg_ur_reg(4, 6, val_reg, pred=7 if branched else 8))
        if branched:
            body.append(a_bra(len(guarded), pred=0))   # @P0 BRA past the guarded block
        body.extend(guarded)
        # Keep the SSBO live with an unconditional later store; optionally escape R6 out of the guarded block
        body.append(a_stg_ur(4, 6 if escape_local else 4, 16, pred=7))
        body.append(A_EXIT)
        return b''.join(inst(*i) for i in body)

    def test_mkw_grass_cull_c1_offset_and_value(self):
        c1_hex = struct.pack('<4I', 8, 42, 0, 0).hex()
        for branched in (True, False):
            for debug in (True, False):
                with self.subTest(case='offset_only', branched=branched, debug=debug):
                    res, msl = translate(
                        self.mkw_grass_cull_c1(branched=branched),
                        arch='sm86', nvn2_cs=[0, 1, 0, 0x20, 0], local=[32, 1, 1], c1=c1_hex, debug=debug,
                    )
                    self.assertEqual(res.get('first_store'), [{'reg': 0, 'word': 2, 'value': 0}])
                    self.assertEqual(msl.count('dmsh_sparse_storage_store('), 2, msl)   # definition + unconditional word-4 call
                    self.assertIn('dmsh_sparse_storage_store(uint(4),', msl)

                with self.subTest(case='offset_and_value', branched=branched, debug=debug):
                    res, msl = translate(
                        self.mkw_grass_cull_c1(val_from_c1=True, branched=branched),
                        arch='sm86', nvn2_cs=[0, 1, 0, 0x20, 0], local=[32, 1, 1], c1=c1_hex, debug=debug,
                    )
                    self.assertEqual(res.get('first_store'), [{'reg': 0, 'word': 2, 'value': 42}])
                    self.assertEqual(msl.count('dmsh_sparse_storage_store('), 2, msl)

    def test_c1_and_block_local_negative_cases(self):
        c1_hex = struct.pack('<4I', 8, 42, 0, 0).hex()
        for name, raw, extra in (
            ('missing_c1', self.mkw_grass_cull_c1(), dict(c1='')),
            ('oob_c1_offset', self.mkw_grass_cull_c1(off_byte=0x10), dict(c1=c1_hex)),
            ('non_c1_uniform', self.mkw_grass_cull_c1(off_bank=3, off_byte=0), dict(c1=c1_hex)),
            ('escaping_block_local', self.mkw_grass_cull_c1(escape_local=True), dict(c1=c1_hex)),
        ):
            with self.subTest(case=name):
                res, msl = translate(raw, arch='sm86', nvn2_cs=[0, 1, 0, 0x20, 0], local=[32, 1, 1], **extra)
                self.assertIsNone(res.get('first_store'), res.get('first_store'))
                self.assertEqual(msl.count('dmsh_sparse_storage_store('), 3, msl)   # definition + both stores stay


if __name__ == '__main__':
    unittest.main()
