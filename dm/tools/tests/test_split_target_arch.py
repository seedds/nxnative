"""Target GPU architecture filtering in shader_split.py: Switch 2 (Ounce / NVN2) vs Switch 1 (Maxwell / NVN1).

Checks sdk_arch / target_arch detection from ExeFS/sdk (the filtering runs only when the profile opts in with
shader_skip_other_target on), early skipping of opposite-target NintendoWare graphics archives without touching
Phive physics files, and architecture filtering of merged shader records and pairs (including mixed-architecture
assets such as Switch 2 Editions shipping Switch 1 Maxwell programs alongside NVN2 programs). Synthetic inputs only."""
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
sys.path.insert(0, str(REPO / 'dm/tools'))
os.environ.setdefault('DM_GAME', '010015100B514000')
import shader_split as ss  # noqa: E402


def fake_nso(ro_payload: bytes) -> bytes:
    """Minimal uncompressed NSO0 carrying ro_payload in its .rodata segment."""
    text = b'\x1f\x20\x03\xd5' * 4
    ro = ro_payload + b'\0' * ((16 - len(ro_payload) % 16) % 16)
    data = b'\0' * 16
    off_text = 0x100
    off_ro = off_text + len(text)
    off_data = off_ro + len(ro)
    hdr = bytearray(0x100)
    hdr[:4] = b'NSO0'
    struct.pack_into('<III', hdr, 0x10, off_text, 0, len(text))
    struct.pack_into('<III', hdr, 0x20, off_ro, 0x1000, len(ro))
    struct.pack_into('<III', hdr, 0x30, off_data, 0x2000, len(data))
    struct.pack_into('<III', hdr, 0x60, len(text), len(ro), len(data))
    return bytes(hdr) + text + ro + data


def maxwell_shader(seed: int, stage: str = 'vs'):
    ctl = bytearray(0x880)
    ctl[:4] = ss.CTL_MAGIC
    struct.pack_into('<I', ctl, 0x20, 0x880)
    struct.pack_into('<I', ctl, 0x704, 0x80)
    ctl[0x100] = seed & 0xff
    code = bytearray(0x80)
    code[:4] = ss.CS_MAGIC if stage == 'cs' else ss.GFX_MAGIC
    code[0x40] = seed & 0xff
    return bytes(ctl), bytes(code)


def nvn2_shader(seed: int, stage: str = 'vs'):
    ctl = bytearray(0xd8)
    ctl[:4] = ss.CTL_MAGIC
    ctl[4:8] = b'\xc9\0\0\0'
    struct.pack_into('<I', ctl, 0x30, 0xd8)
    struct.pack_into('<I', ctl, 0x44, 0x100)
    ctl[0x10] = seed & 0xff
    if stage == 'cs': ctl[0x56] = 5
    elif stage == 'ts': ctl[0x56] = 6
    elif stage == 'ms': ctl[0x56] = 7
    code = bytearray(0x100)
    code[0x80] = seed & 0xff
    return bytes(ctl), bytes(code)


class TargetArch(unittest.TestCase):
    def test_sdk_arch_detects_ounce_and_switch1_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            s2 = root / 's2'; s2.mkdir()
            (s2 / 'main').write_bytes(fake_nso(b'game'))
            (s2 / 'sdk').write_bytes(fake_nso(b'NintendoSDK_nnSdk-Generic_20_5_22 spec: Ounce\0'))
            self.assertEqual(ss.sdk_arch(str(s2 / 'main')), 'nvn2')
            # Off by default: the profile opts in with shader_skip_other_target on, and without it target_arch is None, so nothing is skipped
            self.assertIsNone(ss.target_arch([str(s2 / 'main')]))
            saved, ss.SKIP_OTHER_TARGET = ss.SKIP_OTHER_TARGET, True
            try:
                self.assertEqual(ss.target_arch([str(s2 / 'main')]), 'nvn2')

                s1 = root / 's1'; s1.mkdir()
                (s1 / 'main').write_bytes(fake_nso(b'game'))
                (s1 / 'sdk').write_bytes(fake_nso(b'NintendoSDK_nnSdk-20_5_22 spec: NX\0'))
                self.assertEqual(ss.sdk_arch(str(s1 / 'main')), 'nvn1')
                self.assertEqual(ss.target_arch([str(s1 / 'main')]), 'nvn1')

                # Mixed or missing sdk fails closed to None
                self.assertIsNone(ss.target_arch([str(s1 / 'main'), str(s2 / 'main')]))
                bare = root / 'bare'; bare.mkdir()
                (bare / 'main').write_bytes(fake_nso(b'game'))
                self.assertIsNone(ss.sdk_arch(str(bare / 'main')))
                self.assertIsNone(ss.target_arch([str(bare / 'main')]))
            finally: ss.SKIP_OTHER_TARGET = saved

    def test_skip_opposite_target_preserves_physics_and_switch1_layout(self):
        # Switch 2 (nvn2): skips Switch 1 graphics archives, keeps Switch 2 archives, untagged BNSH and all Phive physics
        for path in (
            'Shader/material.Product.140.product.Nin_NX_NVN.bfsha.zs',
            'Shader/ApplicationPackage.Nin_NX_NVN.release.sarc.zs',
            'Lib/agl/agl_resource.Nin_NX_NVN.release.sarc.zs',
            'UI/LayoutArchive/Common.Product.140.Nin_NX_NVN.blarc.zs',
            'Font/Font.Nin_NX_NVN.bfarc.zs',
            'Effect/static.Nin_NX_NVN.esetb.byml.zs',
            'Effect/AssassinWindCutterFire.Nin_NX_NVN.esetb.byml.zs',
        ):
            self.assertTrue(ss.skip_opposite_target(path, 'nvn2'), path)
            self.assertFalse(ss.skip_opposite_target(path, 'nvn1'), path)
            self.assertFalse(ss.skip_opposite_target(path, None), path)

        for keep_on_both in (
            'Phive/Shape/Dcc/Obj.Nin_NX_NVN.bphsh.zs',
            'Phive/StaticCompoundBody/NormalStage/OpeningField.Nin_NX_NVN.bphsc.zs',
            'Phive/NavMesh/OpeningField.Nin_NX_NVN.bphnm.zs',
            'System/Resource/ResourceSizeTable.Product.143.Nin_NX_NVN.rsizetable.zs',
            'Lib/NintendoSDK/TextureShader.bnsh',
        ):
            self.assertFalse(ss.skip_opposite_target(keep_on_both, 'nvn2'), keep_on_both)
            self.assertFalse(ss.skip_opposite_target(keep_on_both, 'nvn1'), keep_on_both)

        for ounce_gfx in (
            'Shader/material.Product.140.product.Nin_Ounce_NVN2.bfsha.zs',
            'Effect/static.Nin_Ounce_NVN2.esetb.byml.zs',
            'Lib/Rouleau/rouleau_resource-legacy.Nin_Ounce_NVN2.sarc.zs',
            'UI/LayoutArchive/Title.Product.140.Nin_Ounce_NVN2.blarc.zs',
        ):
            self.assertFalse(ss.skip_opposite_target(ounce_gfx, 'nvn2'), ounce_gfx)
            self.assertTrue(ss.skip_opposite_target(ounce_gfx, 'nvn1'), ounce_gfx)

    def test_merge_keys_filters_mixed_architecture_programs_and_pairs(self):
        mx_vs_ctl, mx_vs_code = maxwell_shader(1, 'vs')
        mx_ps_ctl, mx_ps_code = maxwell_shader(2, 'ps')
        n2_vs_ctl, n2_vs_code = nvn2_shader(3, 'vs')
        n2_ps_ctl, n2_ps_code = nvn2_shader(4, 'ps')
        n2_ms_ctl, n2_ms_code = nvn2_shader(5, 'ms')

        k_mx_vs, k_mx_ps = ss.skey(mx_vs_ctl, mx_vs_code), ss.skey(mx_ps_ctl, mx_ps_code)
        k_n2_vs, k_n2_ps = ss.skey(n2_vs_ctl, n2_vs_code), ss.skey(n2_ps_ctl, n2_ps_code)
        k_n2_ms = ss.skey(n2_ms_ctl, n2_ms_code)

        # Simulate a Switch 2 Edition with Switch 1 Maxwell shaders in base RomFS (e.g. Xenoblade 0.img)
        # and Switch 2 NVN2 shaders in the upgrade add-on (aoc/1.img).
        results = [
            ('chr/shd.wishp', {
                k_mx_vs: ('/chr/shd.wishp#HCPS@0x0#var0.0', 'vs', mx_vs_ctl, mx_vs_code),
                k_mx_ps: ('/chr/shd.wishp#HCPS@0x0#var0.0', 'ps', mx_ps_ctl, mx_ps_code),
            }, {(k_mx_vs, k_mx_ps)}, {}),
            ('aoc/1/chr/shd.wishp', {
                k_n2_vs: ('/aoc/1/chr/shd.wishp#HCPS@0x0#var0.0', 'vs', n2_vs_ctl, n2_vs_code),
                k_n2_ps: ('/aoc/1/chr/shd.wishp#HCPS@0x0#var0.0', 'ps', n2_ps_ctl, n2_ps_code),
                k_n2_ms: ('/aoc/1/chr/shd.wishp#HCPS@0x0#var1.0', 'ms', n2_ms_ctl, n2_ms_code),
            }, {(k_n2_vs, k_n2_ps), ('-', k_n2_ms, k_n2_ps, 'mesh')}, {}),
        ]

        # nvn2 keeps only NVN2 keys and their pairs (including mesh with '-' task)
        keys2, pairs2, _ = ss.merge_keys(results, arch='nvn2')
        self.assertEqual(set(keys2), {k_n2_vs, k_n2_ps, k_n2_ms})
        self.assertEqual(pairs2, {(k_n2_vs, k_n2_ps), ('-', k_n2_ms, k_n2_ps, 'mesh')})

        # nvn1 keeps only Maxwell keys and their pairs
        keys1, pairs1, _ = ss.merge_keys(results, arch='nvn1')
        self.assertEqual(set(keys1), {k_mx_vs, k_mx_ps})
        self.assertEqual(pairs1, {(k_mx_vs, k_mx_ps)})

        # None keeps both (synthetic test compatibility)
        keys0, pairs0, _ = ss.merge_keys(results, arch=None)
        self.assertEqual(set(keys0), {k_mx_vs, k_mx_ps, k_n2_vs, k_n2_ps, k_n2_ms})
        self.assertEqual(len(pairs0), 3)

    def test_merge_keys_keeps_non_nvn_short_and_glslc_play_records(self):
        mx_ctl, mx_code = maxwell_shader(10, 'vs')
        n2_ctl, n2_code = nvn2_shader(11, 'ps')
        # A non-CTL_MAGIC record (e.g. custom/foreign header) and a short CTL_MAGIC header (< 0x760)
        # plus a /glslc_play/ capture record whose control section is neither Maxwell nor NVN2.
        other_ctl, other_code = b'CUST' + bytes(0x5c), b'\x01' * 0x40
        short_ctl = bytearray(0x60); short_ctl[:4] = ss.CTL_MAGIC; short_ctl[4:8] = b'\x02\0\0\0'
        short_ctl = bytes(short_ctl)
        play_ctl, play_code = b'PLAY' + bytes(0x3c), b'\x02' * 0x40

        self.assertTrue(ss.nvn1_ctl(mx_ctl))
        self.assertFalse(ss.nvn1_ctl(n2_ctl))
        self.assertFalse(ss.nvn1_ctl(other_ctl))
        self.assertFalse(ss.nvn1_ctl(short_ctl))
        self.assertFalse(ss.nvn1_ctl(play_ctl))

        k_mx = ss.skey(mx_ctl, mx_code)
        k_n2 = ss.skey(n2_ctl, n2_code)
        k_other = ss.skey(other_ctl, other_code)
        k_short = ss.skey(short_ctl, other_code)
        k_play = ss.skey(play_ctl, play_code)

        results = [
            ('mixed', {
                k_mx: ('/mixed#var0', 'vs', mx_ctl, mx_code),
                k_n2: ('/mixed#var1', 'ps', n2_ctl, n2_code),
                k_other: ('/mixed#var2', 'vs', other_ctl, other_code),
                k_short: ('/mixed#var3', 'vs', short_ctl, other_code),
            }, {(k_other, k_n2), (k_mx, k_n2)}, {}),
            ('glslc_play', {
                k_play: ('/glslc_play/0001.glslc#GLSLC@0x0', 'vs', play_ctl, play_code),
            }, {(k_play, k_n2)}, {}),
        ]

        # On nvn2: only the positively identified Maxwell record is dropped; non-NVN, short-header and glslc_play records survive.
        keys2, pairs2, _ = ss.merge_keys(results, arch='nvn2')
        self.assertEqual(set(keys2), {k_n2, k_other, k_short, k_play})
        self.assertEqual(pairs2, {(k_other, k_n2), (k_play, k_n2)})

        # On nvn1: only the positively identified NVN2 record is dropped; Maxwell, non-NVN, short-header and glslc_play records survive.
        keys1, pairs1, _ = ss.merge_keys(results, arch='nvn1')
        self.assertEqual(set(keys1), {k_mx, k_other, k_short, k_play})
        self.assertEqual(pairs1, set())


if __name__ == '__main__':
    unittest.main()
