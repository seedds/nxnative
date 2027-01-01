"""Ampere (SM86) hardware TTU inline RayQuery translation (InstEmitAmpereTtu.cs, RayQuery.cs,
AMapC0 acceleration structure slots, GlobalToStorage c0[0x900] exclusion, WARPSYNC Rb 0x348,
and dmsh_reflect as_slot reflection) on synthetic compute shaders only (no game inputs).

  python3 -m unittest -v dm/tools/tests/test_dmsh_ampere_ttu.py

Uses the in-repo dmsh_xlate (or DMSH_TEST_XLATE if set) and in-repo spirv-cross. When xcrun
metal is available on macOS, also compiles the generated Metal source with the macosx Metal 4
ray-tracing flags."""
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
import dmsh_abi, dmsh_chain, dmsh_reflect  # noqa: E402

XLATE = Path(os.environ.get('DMSH_TEST_XLATE') or ROOT / 'dm/gfx/tools/dmsh_xlate_bin/dmsh_xlate')
SPIRV_CROSS = ROOT / 'dm/gfx/tools/spirv_cross_bin/spirv-cross'
PT = 7
RZ = 255
# Ampere scoreboard: write barrier = 7 (none) at bits 110..113, read barrier = 7 (none) at bits 113..116
NO_BARRIER = (7 << (110 - 64)) | (7 << (113 - 64))


def _enc(op, rd=0, ra=0, rb=0, rc=0, pred=PT, hi_extra=0, lo_extra=0):
    lo = (op & 0xfff) | ((pred & 7) << 12) | ((rd & 0xff) << 16) | ((ra & 0xff) << 24) | ((rb & 0xff) << 32) | lo_extra
    hi = (rc & 0xff) | NO_BARRIER | hi_extra
    return (lo, hi)


def mov_imm(rd, val):
    # Form 4 (imm) MOV: opcode 0x802, imm32 at lo[32:64], lane mask 0xf at bits 72..76
    lo = 0x802 | (PT << 12) | ((rd & 0xff) << 16) | ((val & 0xffffffff) << 32)
    return (lo, (0xf << 8) | NO_BARRIER)


def ldc(rd, bank, offset, size=4):
    # LDC Rd, c[bank][RZ + offset]: opcode 0xb82, Ra=RZ, offset at [38:54], bank at [54:59], size at [73:76] (4=32b, 5=64b)
    lo = 0xb82 | (PT << 12) | ((rd & 0xff) << 16) | (RZ << 24) | ((offset & 0xffff) << 38) | ((bank & 0x1f) << 54)
    hi = ((size & 7) << 9) | NO_BARRIER
    return (lo, hi)


def ldg_e(rd, ra, offset=0, size=4):
    # LDG.E Rd, [Ra + offset]: opcode 0x381, offset at [40:64], E=1 at bit 72 (hi bit 8), size at [73:76]
    lo = 0x381 | (PT << 12) | ((rd & 0xff) << 16) | ((ra & 0xff) << 24) | ((offset & 0xffffff) << 40)
    hi = ((size & 7) << 9) | (1 << 8) | NO_BARRIER
    return (lo, hi)


def stg_e(ra, rb, offset=0, size=4):
    # STG.E [Ra + offset], Rb: opcode 0x386, offset at [40:64], E=1 at bit 72 (hi bit 8), size at [73:76]
    lo = 0x386 | (PT << 12) | ((ra & 0xff) << 24) | ((rb & 0xff) << 32) | ((offset & 0xffffff) << 40)
    hi = ((size & 7) << 9) | (1 << 8) | NO_BARRIER
    return (lo, hi)


def warpsync_reg(rb):
    return _enc(0x348, rb=rb)


def ttuopen():
    return _enc(0x3d0)


def ttumacro(n=1):
    return _enc(0x9d4, lo_extra=(n & 0xff) << 32)


def ttust(slot, rc, rb):
    lo = 0x3d1 | (PT << 12) | ((rb & 0xff) << 32) | ((slot & 0xffffff) << 40)
    hi = (rc & 0xff) | NO_BARRIER
    return (lo, hi)


def ttugo():
    return _enc(0x3d3)


def ttuld(slot, rd, rc, close=False):
    lo = 0x3d2 | (PT << 12) | ((rd & 0xff) << 16) | ((slot & 0xffffff) << 40)
    hi = (rc & 0xff) | ((1 << 10) if close else 0) | NO_BARRIER
    return (lo, hi)


def exit_op():
    return _enc(0x94d, hi_extra=PT << (87 - 64))


def pack_ops(ops):
    return b''.join(struct.pack('<QQ', lo, hi) for lo, hi in ops)


def nvn2_cs_layout(ssbos=1, accels=1):
    # [ubos, ssbos, textures, size, push0, sepTex, sepSamp, push1..7 (7 entries), images, accels]
    # c0 layout starts at 0x10: ssbos*16 bytes, then accels*8 bytes
    size = 0x10 + 16 * ssbos + 8 * accels
    return [0, ssbos, 0, size, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, accels]


def build_ttu_shader(n_as=1, with_pos_fetch=False, with_resume=False):
    as_base = 0x10 + 16  # 1 SSBO (16 bytes) at 0x10, AS slots follow at 0x20
    ops = [
        # Load SSBO0 address from c[0][0x10] (remapped to c[0][0x310]) into R2:R3
        ldc(2, 0, 0x10, size=5),
        # Load TLAS0 address from c[0][as_base] (remapped to c[0][0x900]) into R4:R5
        ldc(4, 0, as_base, size=5),
    ]
    if n_as > 1:
        # Also reference AS slot 1 so both cs_as_0 and cs_as_1 are live
        ops.append(ldc(6, 0, as_base + 8, size=5))
    ops += [
        # Read TLAS + 0x20 root offset via LDG.E.64 (must go via gmem_map, not a bogus storage buffer)
        ldg_e(8, 4, offset=0x20, size=5),
        # WARPSYNC Rb (0x348)
        mov_imm(10, 0xffffffff),
        warpsync_reg(10),
        # Prepare ray inputs: flags, origin(0,0,10)/tmin(0.001), dir(0,0,-1)/tmax(1000), w1(0)
        mov_imm(12, 0xff000000), mov_imm(13, 0), mov_imm(14, 0), mov_imm(15, 0),
        mov_imm(16, 0), mov_imm(17, 0), mov_imm(18, 0x41200000), mov_imm(19, 0x3a83126f),
        mov_imm(20, 0), mov_imm(21, 0), mov_imm(22, 0xbf800000), mov_imm(23, 0x447a0000),
        # TTU initial trace
        ttuopen(),
        ttumacro(6),
        ttust(0x000, 12, 14),
        ttust(0x040, 16, 18),
        ttust(0x050, 20, 22),
        ttust(0x080, 14, 14),
        ttust(0x200, 4, 14),
        ttugo(),
        ttuld(0x300, 24, 26),
        ttuld(0x320, 28, RZ),
        ttuld(0x380, 30, RZ, close=True),
        # Store hit result words + TLAS+0x20 root offset into SSBO0 (keeps TLAS gmem load live)
        stg_e(2, 24, offset=0, size=6),  # R24..R27 (packedGeomPrim, hitT, baryU, baryV)
        stg_e(2, 28, offset=16, size=5),  # R28..R29 (flags, instID+1)
        stg_e(2, 30, offset=24, size=5),  # R30..R31 (0, stackNonEmpty)
        stg_e(2, 8, offset=112, size=5),  # R8..R9 (TLAS+0x20 via gmem_map)
    ]
    if with_resume:
        ops += [
            ttuopen(),
            ttust(0x050, 20, 22),
            ttust(0x100, 30, RZ),
            ttugo(),
            ttuld(0x300, 24, 26, close=True),
            stg_e(2, 24, offset=32, size=6),
        ]
    if with_pos_fetch:
        ops += [
            # Position fetch via 0x280 -> 0x340, 0x350, 0x360
            ttuopen(),
            ttust(0x280, 4, RZ),
            ttugo(),
            ttuld(0x340, 32, 34),
            ttuld(0x350, 36, 38),
            ttuld(0x360, 40, RZ, close=True),
            stg_e(2, 32, offset=48, size=6),  # v0.xyz, v1.x
            stg_e(2, 36, offset=64, size=6),  # v1.yz, v2.xy
            stg_e(2, 40, offset=80, size=4),  # v2.z
        ]
    if n_as > 1:
        # Trace second AS slot as well
        ops += [
            ttuopen(),
            ttust(0x200, 6, 14),
            ttugo(),
            ttuld(0x300, 44, 46, close=True),
            stg_e(2, 44, offset=96, size=6),
        ]
    ops.append(exit_op())
    return pack_ops(ops)


@unittest.skipUnless(XLATE.is_file() and SPIRV_CROSS.is_file(), 'in-repo dmsh_xlate or spirv-cross missing')
class AmpereTtu(unittest.TestCase):
    def compile_case(self, key, code, n_as):
        with tempfile.TemporaryDirectory(prefix='dm-ampere-ttu-') as tmp:
            work = Path(tmp)
            code_path = work / (key + '.bin')
            code_path.write_bytes(code)
            job = dict(
                key=key, stage='cs', arch='sm86', code=str(code_path),
                local=[32, 1, 1], nvn2_cs=nvn2_cs_layout(ssbos=1, accels=n_as),
            )
            jobs = work / 'jobs.json'
            jobs.write_text(json.dumps([job]))
            r = subprocess.run([str(XLATE), str(jobs), str(work)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            spv = work / (key + '.spv')
            self.assertTrue(spv.is_file(), 'dmsh_xlate produced no SPIR-V')

            msl_path = work / (key + '.metal')
            rc = subprocess.run([str(SPIRV_CROSS), str(spv), '--output', str(msl_path), *dmsh_chain.CROSS_MSL],
                                capture_output=True, text=True)
            self.assertEqual(rc.returncode, 0, rc.stderr + rc.stdout)
            msl = msl_path.read_text()

            res = json.loads((work / (key + '.res.json')).read_text())
            binds = dmsh_reflect.reflect(key, 'cs', msl, res)
            if os.environ.get('DMSH_TEST_METAL') and shutil.which('xcrun'):
                air = work / (key + '.air')
                m = subprocess.run(
                    [*dmsh_chain.MAC_METAL, '-o', str(air), str(msl_path)],
                    capture_output=True, text=True,
                )
                self.assertEqual(m.returncode, 0, f'xcrun metal failed for {key}:\n{m.stderr}')
            return msl, binds

    def test_single_as_and_warpsync(self):
        msl, binds = self.compile_case('ttu_single', build_ttu_shader(n_as=1, with_resume=True), n_as=1)
        self.assertIn('cp_as_0', msl)
        self.assertIn('raytracing::intersection_query', msl)
        as_bindings = [b for b in binds if b['kind'] == dmsh_abi.KIND_AS]
        self.assertEqual([b['reg'] for b in as_bindings], [0])
        # TLAS+0x20 read must stay on gmem_map and never produce bogus storage bindings for c0[0x900]
        sb_bindings = [b for b in binds if b['kind'] == dmsh_abi.KIND_SBUF]
        self.assertEqual([b['reg'] for b in sb_bindings], [0])
        unknown = [b for b in binds if b['kind'] not in (
            dmsh_abi.KIND_DRVCB, dmsh_abi.KIND_SBLEN, dmsh_abi.KIND_SBUF, dmsh_abi.KIND_AS,
            dmsh_abi.KIND_GMEM_MAP, dmsh_abi.KIND_GMEM_LOG,
        )]
        self.assertEqual(unknown, [])

    def test_multi_as_dispatch(self):
        msl, binds = self.compile_case('ttu_multi', build_ttu_shader(n_as=2), n_as=2)
        self.assertIn('cp_as_0', msl)
        self.assertIn('cp_as_1', msl)
        as_bindings = sorted(b['reg'] for b in binds if b['kind'] == dmsh_abi.KIND_AS)
        self.assertEqual(as_bindings, [0, 1])

    def test_position_fetch_0x280(self):
        msl, binds = self.compile_case('ttu_posfetch', build_ttu_shader(n_as=1, with_pos_fetch=True), n_as=1)
        self.assertIn('cp_as_0', msl)
        kinds = {b['kind'] for b in binds}
        self.assertIn(dmsh_abi.KIND_AS, kinds)
        self.assertIn(dmsh_abi.KIND_GMEM_MAP, kinds)


if __name__ == '__main__':
    unittest.main()
