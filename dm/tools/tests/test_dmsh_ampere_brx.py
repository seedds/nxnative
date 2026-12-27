"""Ampere (SM86) BRX / BRXU c1 jump-table resolution across register files (DecoderAmpere.cs,
InstEmitAmpere.cs, InstEmitAmpereAlu.cs, InstEmitAmpereTensor.cs) on synthetic compute shaders
only (no game inputs).

  python3 -m unittest -v dm/tools/tests/test_dmsh_ampere_brx.py

Verifies that vector-guarded instructions writing a uniform destination register (R2UR 0x3c2,
VOTEU 0x886, REDUX 0x3c4) do not falsely clobber GPR BRX register tracking, and do clobber
uniform BRXU register tracking (and vice versa for GPR writes between ULDC and BRXU)."""
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'dm/gfx/tools')]
import dmsh_chain  # noqa: E402

XLATE = Path(os.environ.get('DMSH_TEST_XLATE') or ROOT / 'dm/gfx/tools/dmsh_xlate_bin/dmsh_xlate')
SPIRV_CROSS = ROOT / 'dm/gfx/tools/spirv_cross_bin/spirv-cross'
PT = 7
RZ = 255
URZ = 63
NO_BARRIER = (7 << (110 - 64)) | (7 << (113 - 64))


def mov_imm(rd, val):
    lo = 0x802 | (PT << 12) | ((rd & 0xff) << 16) | ((val & 0xffffffff) << 32)
    return (lo, (0xf << 8) | NO_BARRIER)


def ldc(rd, ra, bank, offset, size=4):
    lo = 0xb82 | (PT << 12) | ((rd & 0xff) << 16) | ((ra & 0xff) << 24) | ((offset & 0xffff) << 38) | ((bank & 0x1f) << 54)
    return (lo, ((size & 7) << 9) | NO_BARRIER)


def uldc(urd, ura, bank, offset, size=4):
    lo = 0xabb | (PT << 12) | ((urd & 0x3f) << 16) | ((ura & 0x3f) << 24) | ((offset & 0xffff) << 38) | ((bank & 0x1f) << 54)
    return (lo, ((size & 7) << 9) | NO_BARRIER)


def stg_e(ra, rb, offset=0, size=4):
    lo = 0x386 | (PT << 12) | ((ra & 0xff) << 24) | ((rb & 0xff) << 32) | ((offset & 0xffffff) << 40)
    return (lo, ((size & 7) << 9) | (1 << 8) | NO_BARRIER)


def r2ur(urd, ra):
    lo = 0x3c2 | (PT << 12) | ((urd & 0x3f) << 16) | ((ra & 0xff) << 24)
    return (lo, NO_BARRIER)


def voteu(urd):
    lo = 0x886 | (PT << 12) | ((urd & 0x3f) << 16)
    hi = (7 << (81 - 64)) | (PT << (87 - 64)) | NO_BARRIER
    return (lo, hi)


def redux_sum(urd, ra):
    lo = 0x3c4 | (PT << 12) | ((urd & 0x3f) << 16) | ((ra & 0xff) << 24)
    hi = (3 << (78 - 64)) | NO_BARRIER
    return (lo, hi)


def brx(ra, uniform=False):
    op = 0x958 if uniform else 0x949
    lo = op | (PT << 12) | ((ra & (0x3f if uniform else 0xff)) << 24)
    return (lo, NO_BARRIER)


def exit_op():
    lo = 0x94d | (PT << 12)
    hi = (PT << (87 - 64)) | NO_BARRIER
    return (lo, hi)


def pack_ops(ops):
    return b''.join(struct.pack('<QQ', lo, hi) for lo, hi in ops)


def nvn2_cs_layout(ssbos=1):
    return [0, ssbos, 0, 0x10 + 16 * ssbos, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]


def build_brx_shader(between_op, uniform=False):
    """Build a compute shader whose indirect jump reads a 2-entry c[1][0] jump table, with
    `between_op` placed between the c1 load and BRX/BRXU."""
    # Indices:
    #   0 (0x00): LDC R2:R3, c[0][0x10] (SSBO0 base address)
    #   1 (0x10): LDC R4, c[0][0x20]    (runtime case index / value)
    #   2 (0x20): R2UR UR4, R4          (uniform copy for ULDC)
    #   3 (0x30): LDC R12, c[1][R4+0] or ULDC UR12, c[1][UR4+0]
    #   4 (0x40): between_op            (clobbers UR12 or R12)
    #   5 (0x50): BRX R12, 0 or BRXU UR12, 0   (next = 0x60)
    #   6 (0x60): target 0: MOV R6, 0x1111; STG [R2], R6; EXIT
    #   9 (0x90): target 1: MOV R6, 0x2222; STG [R2], R6; EXIT
    ops = [
        ldc(2, RZ, 0, 0x10, size=5),
        ldc(4, RZ, 0, 0x20, size=4),
        r2ur(4, 4),
        uldc(12, 4, 1, 0, size=4) if uniform else ldc(12, 4, 1, 0, size=4),
        between_op,
        brx(12, uniform=uniform),
        mov_imm(6, 0x1111),
        stg_e(2, 6, offset=0, size=4),
        exit_op(),
        mov_imm(6, 0x2222),
        stg_e(2, 6, offset=0, size=4),
        exit_op(),
    ]
    # Jump table at c[1][0]: relative to next = 0x60 -> targets 0x60 (+0x00) and 0x90 (+0x30).
    c1 = struct.pack('<II', 0x00, 0x30) + b'\x00' * 0x18
    return pack_ops(ops), c1


@unittest.skipUnless(XLATE.is_file() and SPIRV_CROSS.is_file(), 'in-repo dmsh_xlate or spirv-cross missing')
class AmpereBrxRegisterFile(unittest.TestCase):
    def run_xlate(self, key, code, c1):
        with tempfile.TemporaryDirectory(prefix='dm-ampere-brx-') as tmp:
            work = Path(tmp)
            code_path = work / (key + '.bin')
            code_path.write_bytes(code)
            job = dict(
                key=key, stage='cs', arch='sm86', code=str(code_path),
                c1=c1.hex(), local=[32, 1, 1], nvn2_cs=nvn2_cs_layout(ssbos=1),
            )
            jobs = work / 'jobs.json'
            jobs.write_text(json.dumps([job]))
            r = subprocess.run([str(XLATE), str(jobs), str(work)], capture_output=True, text=True)
            spv = work / (key + '.spv')
            msl = None
            if r.returncode == 0 and spv.is_file():
                msl_path = work / (key + '.metal')
                rc = subprocess.run([str(SPIRV_CROSS), str(spv), '--output', str(msl_path), *dmsh_chain.CROSS_MSL],
                                    capture_output=True, text=True)
                self.assertEqual(rc.returncode, 0, rc.stderr + rc.stdout)
                msl = msl_path.read_text()
                if os.environ.get('DMSH_TEST_METAL') and shutil.which('xcrun'):
                    air = work / (key + '.air')
                    m = subprocess.run([*dmsh_chain.MAC_METAL, '-o', str(air), str(msl_path)],
                                       capture_output=True, text=True)
                    self.assertEqual(m.returncode, 0, f'xcrun metal failed for {key}:\n{m.stderr}')
            return r.returncode, r.stderr + r.stdout, msl

    def test_gpr_brx_ignores_uniform_writes(self):
        for name, op in [('r2ur', r2ur(12, 4)), ('voteu', voteu(12)), ('redux', redux_sum(12, 4))]:
            with self.subTest(between=name):
                code, c1 = build_brx_shader(op, uniform=False)
                rc, out, msl = self.run_xlate('brx_' + name, code, c1)
                self.assertEqual(rc, 0, out)
                assert msl is not None
                self.assertIn('4369', msl)   # 0x1111 (target 0)
                self.assertIn('8738', msl)   # 0x2222 (target 1)

    def test_uniform_brxu_ignores_gpr_writes(self):
        code, c1 = build_brx_shader(mov_imm(12, 0), uniform=True)
        rc, out, msl = self.run_xlate('brxu_gpr_mov', code, c1)
        self.assertEqual(rc, 0, out)
        assert msl is not None
        self.assertIn('4369', msl)
        self.assertIn('8738', msl)

    def test_uniform_brxu_stops_at_uniform_clobbers(self):
        for name, op in [('r2ur', r2ur(12, 4)), ('voteu', voteu(12)), ('redux', redux_sum(12, 4))]:
            with self.subTest(clobber=name):
                code, c1 = build_brx_shader(op, uniform=True)
                rc, out, msl = self.run_xlate('brxu_clobber_' + name, code, c1)
                self.assertNotEqual(rc, 0, f'expected BRXU to fail when {name} clobbers UR12')
                self.assertIn('BRX with no target found in the c1 jump table', out)
                self.assertIsNone(msl)


if __name__ == '__main__':
    unittest.main()
