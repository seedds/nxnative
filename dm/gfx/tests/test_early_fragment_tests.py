"""Early fragment tests come from control +0x718 of a pixel shader (NVN2: +0x5b), unless its SPH writes depth (dmsh_build.py early_fragment_tests); a flagged colour-writing
shader that may discard keeps main0 late and gets the read-only early entry instead (early_killer)."""
import ast
import hashlib
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest

path = Path(__file__).resolve().parents[1] / 'tools/dmsh_build.py'
nodes = [n for n in ast.parse(path.read_text()).body if isinstance(n, ast.FunctionDef) and n.name in ('early_fragment_tests', 'early_flag', 'kills_pixels', 'early_killer', 'ps_omap', 'job_for', 'unity_acescc_lut')]
sys.path.insert(0, str(path.parent)); import dmsh_ampere, dmsh_abi, dmsh_reflect
scope = {'struct': struct, 'os': os, 'hashlib': hashlib, 'dmsh_ampere': dmsh_ampere, 'abi': dmsh_abi, 'FACTS': {}, 'tf_layout': lambda key, ctl: None, 'vertex_ab': lambda key, code, ctl: None}
exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), scope)
early = scope['early_fragment_tests']; killer = scope['early_killer']; job_for = scope['job_for']


def control(flag, size=0x880):
    c = bytearray(size); c[:4] = bytes.fromhex('34127698')
    if size > 0x718: c[0x718] = flag
    return bytes(c)


def sph(word19=0, word0=0, word18=0):   # word 18: the colour output map (OmapTargets)
    return struct.pack('<20I', *([word0] + [0] * 17 + [word18, word19])) + bytes(0x40)   # the SPH, then instructions


def control2(flags=b'', size=0xe0, sub=0x11):   # an NVN2 control section (magic, version 0xc9, sub-version at +0x08), the pixel shader's flag bytes from +0x58
    c = bytearray(size); struct.pack_into('<III', c, 0, 0x98761234, 0xc9, sub)
    c[0x58:0x58 + len(flags)] = flags[:max(0, size - 0x58)]
    return bytes(c)


def sph2(word19=0, word0=0, word18=0):   # NVN2's 0x80-byte SPH (version 4), words 0, 18 and 19 where Maxwell's are
    return struct.pack('<32I', *([word0] + [0] * 17 + [word18, word19] + [0] * 12)) + bytes(0x40)


class EarlyFragmentTests(unittest.TestCase):
    def test_flag_set(self):
        self.assertTrue(early(control(1), sph()))

    def test_flag_clear(self):
        self.assertFalse(early(control(0), sph()))

    def test_short_control_section(self):   # 0x850 (SDK 10's 3D World) still holds +0x718
        self.assertTrue(early(control(1, 0x850), sph()))
        self.assertFalse(early(control(1, 0x700), sph()))

    def test_depth_writer_left_late(self):   # SPH word 19 bit 1: OmapDepth
        self.assertFalse(early(control(1), sph(2)))
        self.assertTrue(early(control(1), sph(1)))   # bit 0, the sample mask output, does not matter

    def test_pixel_killer_left_late(self):   # SPH word 0 bit 15: KillsPixels, with a colour output (word 18); main0 late, the read-only early entry instead
        self.assertFalse(early(control(1), sph(word0=1 << 15, word18=0xf)))
        self.assertTrue(killer(control(1), sph(word0=1 << 15, word18=0xf)))
        self.assertTrue(early(control(1), sph(word0=1 << 14, word18=0xf)))   # bit 14, MRT enable, does not matter
        self.assertFalse(killer(control(1), sph(word0=1 << 14, word18=0xf)))
        self.assertFalse(killer(control(0), sph(word0=1 << 15, word18=0xf)))   # no flag: nothing early
        self.assertFalse(killer(control(1), sph(2, word0=1 << 15, word18=0xf)))   # a depth writer stays late in both

    def test_colourless_killer_stays_early(self):   # no colour output: its depth, stencil and query effects are all it has (Donkey Kong Bananza's efabb79819477273 discards every fragment)
        self.assertTrue(early(control(1), sph(word0=1 << 15)))
        self.assertFalse(killer(control(1), sph(word0=1 << 15)))

    def test_no_sph(self):
        self.assertFalse(early(control(1), bytes(0x20)))


class EarlyFragmentTestsNvn2(unittest.TestCase):
    def test_flag_set(self):   # PRAGMATA's streaming feedback shaders: +0x5b set, no depth
        self.assertTrue(early(control2(bytes([0, 0, 0, 1])), sph2()))
        self.assertTrue(early(control2(bytes([0, 0, 1, 1])), sph2()))   # +0x5a beside it

    def test_flag_clear(self):
        self.assertFalse(early(control2(), sph2()))
        for o in (0, 1, 2, 4, 5, 6, 7):   # the other fragment bytes are not the flag
            self.assertFalse(early(control2(bytes(o) + b'\1'), sph2()), o)

    def test_nvn1_offset_ignored(self):   # a long NVN2 section's +0x718 is not NVN1's flag
        c = bytearray(control2(size=0x880)); c[0x718] = 1
        self.assertFalse(early(bytes(c), sph2()))

    def test_depth_writer_left_late(self):   # +0x58 and SPH word 19 bit 1 go together; the SPH decides
        self.assertFalse(early(control2(bytes([1, 1, 0, 1, 0, 0, 0, 1])), sph2(2)))
        self.assertTrue(early(control2(bytes([0, 0, 0, 1])), sph2(1)))   # a sample mask output (bit 0) does not keep it late, as on NVN1 (the console tests early too)

    def test_pixel_killer_left_late(self):   # Fallout 4's hair (638c4ddd089f2096): +0x5b set and a discard; tested early, its cut-out pixels kept their depth
        self.assertFalse(early(control2(bytes([0, 0, 0, 1])), sph2(word0=1 << 15, word18=0xffffff)))
        self.assertTrue(killer(control2(bytes([0, 0, 0, 1])), sph2(word0=1 << 15, word18=0xffffff)))
        self.assertFalse(killer(control2(), sph2(word0=1 << 15, word18=0xffffff)))
        self.assertTrue(early(control2(bytes([0, 0, 0, 1])), sph2(word0=1 << 15)))   # no colour output: early as flagged
        self.assertFalse(killer(control2(bytes([0, 0, 0, 1])), sph2(word0=1 << 15)))

    def test_sub_versions(self):   # the driver reads +0x5b in every control section version: 11 (Donkey Kong Bananza), 0x11 (PRAGMATA), 0x14 (Ocarina of Time, Orbitals) and the older ones
        for sub in (0, 2, 7, 11, 0x11, 0x14):
            self.assertTrue(early(control2(bytes([0, 0, 0, 1]), sub=sub), sph2()), sub)

    def test_short_control_section(self):
        self.assertFalse(early(control2(bytes([0, 0, 0, 1]), size=0x5b), sph2()))
        self.assertTrue(early(control2(bytes([0, 0, 0, 1]), size=0x5c), sph2()))

    def test_no_sph(self):
        self.assertFalse(early(control2(bytes([0, 0, 0, 1])), bytes(0x20)))


class JobFor(unittest.TestCase):   # the job a pixel shader record gives: NVN2's flag reaches it (job_for read it in its NVN1 branch only), NVN1's still does
    def job(self, code, ctl, stage='ps'):
        with tempfile.TemporaryDirectory() as w:
            return job_for('k', stage + '_k', bytes(0x38) + code + ctl, w)[0]

    def nvn2(self, flags, word19=0, word0=0, word18=0):
        code = sph2(word19, word0, word18)
        c = bytearray(control2(flags)); struct.pack_into('<III', c, 0x38, len(code), len(code), len(code))
        return code, bytes(c)

    def test_nvn2(self):
        self.assertTrue(self.job(*self.nvn2(bytes([0, 0, 0, 1])))['early_fragment_tests'])
        self.assertNotIn('early_fragment_tests', self.job(*self.nvn2(b'')))
        self.assertNotIn('early_fragment_tests', self.job(*self.nvn2(bytes([1, 0, 0, 1]), word19=2)))   # depth writer
        self.assertNotIn('early_fragment_tests', self.job(*self.nvn2(bytes([0, 0, 0, 1])), stage='vs'))

    def test_killer(self):   # a flagged shader that may discard: no attribute on main0, the read-only early entry asked for
        j = self.job(*self.nvn2(bytes([0, 0, 0, 1]), word0=1 << 15, word18=0xf))
        self.assertNotIn('early_fragment_tests', j); self.assertTrue(j['early_killer'])
        self.assertNotIn('early_killer', self.job(*self.nvn2(b'', word0=1 << 15, word18=0xf)))
        j = self.job(*self.nvn2(bytes([0, 0, 0, 1]), word0=1 << 15))   # no colour output: early as flagged
        self.assertTrue(j['early_fragment_tests']); self.assertNotIn('early_killer', j)
        self.assertNotIn('early_killer', self.job(*self.nvn2(bytes([0, 0, 0, 1]))))

    def test_nvn1(self):
        self.assertTrue(self.job(bytes(0x30) + sph(), control(1))['early_fragment_tests'])
        self.assertNotIn('early_fragment_tests', self.job(bytes(0x30) + sph(), control(0)))


class FragmentStores(unittest.TestCase):
    def test_plain_and_pool_mark(self):
        self.assertFalse(dmsh_reflect.fragment_stores('fragment float4 main0() { discard_fragment(); return float4(1); }'))
        self.assertFalse(dmsh_reflect.fragment_stores(dmsh_reflect.POOL_MARK + '\nfragment float4 main0() { discard_fragment(); return float4(1); }'))
        self.assertFalse(dmsh_reflect.fragment_stores('const device float* buf;\nfragment float4 main0() { return float4(buf[0]); }'))

    def test_own_writes(self):
        self.assertTrue(dmsh_reflect.fragment_stores('device uint* out;\nfragment float4 main0() { out[0] = 1; return float4(1); }'))
        self.assertTrue(dmsh_reflect.fragment_stores('fragment float4 main0() { atomic_fetch_min_explicit(p, 1u, memory_order_relaxed); return float4(1); }'))
        self.assertTrue(dmsh_reflect.fragment_stores('fragment float4 main0() { img.write(float4(1), uint2(0)); return float4(1); }'))


if __name__ == '__main__':
    unittest.main()
