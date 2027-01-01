"""Regression tests for shader readers using synthetic inputs."""
import contextlib
import io
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import zlib

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools/fuzz'))
import fuzz_shader_split as fz

ss = fz.ss


def net_str(text: bytes) -> bytes:
    """Encode bytes with a .NET 7-bit length prefix."""
    n = len(text)
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | 0x80 if n else b)
        if not n:
            return bytes(out) + text


def raw_deflate(data: bytes) -> bytes:
    comp = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    return comp.compress(data) + comp.flush()


def mgfx_v10_effect(profile: int = 0x28, cb_name: bytes = b'global') -> bytes:
    """Build a spec-accurate MonoGame MGFX v10 effect with one vertex and one pixel shader."""
    out = bytearray(b'MGFX')
    out += struct.pack('<BBI', 10, profile, 0x12345678)
    # 1 constant buffer: name, i16 size, i32 param_count=1, {i32 param=0, u16 offset=0}
    out += struct.pack('<i', 1)
    out += net_str(cb_name) + struct.pack('<hi', 16, 1) + struct.pack('<iH', 0, 0)
    # 2 shaders: vertex (1), pixel (0)
    out += struct.pack('<i', 2)
    for is_vs, (ctl, code) in ((1, fz.VS), (0, fz.PS)):
        bc = struct.pack('<I', len(ctl)) + ctl + struct.pack('<I', len(code)) + code
        out += struct.pack('<BI', is_vs, len(bc)) + bc
        out += bytes((0, 1, 0, 0))   # 0 samplers, 1 cbuffer index (0), 0 attributes
    # 1 parameter: class=0, type=3 (Single), name, semantic, 0 annotations, 1x4, 0 elements, 0 members, 4 floats
    out += struct.pack('<i', 1)
    out += bytes((0, 3)) + net_str(b'Tint') + net_str(b'') + struct.pack('<i', 0) + bytes((1, 4))
    out += struct.pack('<ii', 0, 0) + bytes(16)
    # 1 technique, 2 passes (one VS+PS, one PS-only with -1 sentinel)
    out += struct.pack('<i', 1) + net_str(b'Main') + struct.pack('<ii', 0, 2)
    out += net_str(b'P0') + struct.pack('<iii', 0, 0, 1) + bytes((0, 0, 0))
    out += net_str(b'P1') + struct.pack('<iii', 0, -1, 1) + bytes((0, 0, 0))
    out += b'MGFX'
    return bytes(out)


def mgfx_v8_effect() -> bytes:
    """Build a spec-accurate MonoGame MGFX v8 effect (u8 counts, 255 none sentinel, no MGFX tail)."""
    out = bytearray(b'MGFX')
    out += struct.pack('<BBI', 8, 1, 0x12345678)
    out += bytes((1,)) + net_str(b'global') + struct.pack('<hBBH', 16, 1, 0, 0)
    out += bytes((1,))
    ctl, code = fz.PS
    bc = struct.pack('<I', len(ctl)) + ctl + struct.pack('<I', len(code)) + code
    out += struct.pack('<BI', 0, len(bc)) + bc + bytes((0, 1, 0, 0))
    out += bytes((0, 1)) + net_str(b'Main') + bytes((0, 1)) + net_str(b'P0') + bytes((0, 255, 0, 0, 0, 0))
    return bytes(out)


def xnb_effect(effect: bytes) -> bytes:
    reader = b'Microsoft.Xna.Framework.Content.EffectReader, MonoGame.Framework'
    body = b'\x01' + net_str(reader) + bytes(5) + b'\x01' + struct.pack('<I', len(effect)) + effect
    return b'XNBS\x05\x01' + struct.pack('<I', 10 + len(body)) + body


class YcdReaders(unittest.TestCase):
    def test_relative_descriptors_and_stage_bounds(self):
        data = bytearray(0x140)
        data[:8] = b'YCD\0\x08\0\0\0'
        struct.pack_into('<4I', data, 0xc0, 32, 8, 16, 8)
        ctl, code = fz.VS
        shader = struct.pack('<II', len(ctl), len(code)) + ctl + code
        for i, (name, body) in enumerate(((b'sprite.vert.meta', b'ignored!'), (b'sprite.vert.bin', shader))):
            pos, at = 0xd0 + 32 * i, 0x110 + 17 * i
            data[at:at + len(name)] = name
            struct.pack_into('<8I', data, pos, 0, len(name), 16, at - pos - 8, len(body), 8, 16, len(data) - pos - 24)
            data.extend(body)
        struct.pack_into('<3Q', data, 0x28, 0xc0, 0x140, len(data))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'sample.pak.yc'
            path.write_bytes(data)
            _, shaders, pairs, _ = ss.scan_file_in((str(path), path.name))
        self.assertEqual(shaders, {ss.skey(*fz.VS): ('/sample.pak.yc#sprite.vert.bin#NVN@0x148', 'vs', *fz.VS)})
        self.assertFalse(pairs)
        with self.assertRaisesRegex(SystemExit, 'stage disagrees'):
            ss.ycd_shaders(data.replace(b'vert.bin', b'frag.bin'), 'sample')
        for offset, error in ((0xc0, 'directory'), (0xfc, 'name'), (0x10c, 'range'), (0x148, 'lengths')):
            bad = bytearray(data)
            struct.pack_into('<I', bad, offset, 0xffffffff)
            with self.subTest(offset=offset), self.assertRaisesRegex(SystemExit, error):
                ss.ycd_shaders(bad, 'sample')


class MgfxV10Readers(unittest.TestCase):
    def test_embedded_mgfx8_still_parses(self):
        rows = ss.mgfx_shaders(b'prefix' + mgfx_v8_effect() + b'suffix', 'main')
        self.assertEqual([row[1] for row in rows], ['ps'])
        self.assertEqual(rows[0][2:], fz.PS)

    def test_embedded_mgfx10_structural_and_profile_agnostic(self):
        # Include b'MGFX' inside a constant buffer name and a non-0x28 profile byte to confirm structural parsing.
        effect = mgfx_v10_effect(profile=0x29, cb_name=b'MGFX_cb')
        rows = ss.mgfx_shaders(b'prefix' + effect + b'suffix', 'main')
        self.assertEqual([row[1] for row in rows], ['vs', 'ps'])
        self.assertEqual(rows[0][2:], fz.VS)
        self.assertEqual(rows[1][2:], fz.PS)

    def test_embedded_mgfx10_missing_tail_reports_red(self):
        effect = mgfx_v10_effect()
        with self.assertRaises(SystemExit) as ctx:
            ss.mgfx_shaders(effect[:-4], 'main')
        self.assertIn('[RED]', str(ctx.exception))
        self.assertIn('trailing MGFX', str(ctx.exception))

    def test_deflated_zxnb_effect(self):
        xnb = xnb_effect(mgfx_v10_effect())
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as log:
            path = Path(tmp) / 'Effect.zxnb'
            path.write_bytes(raw_deflate(xnb))
            _, shaders, _, extra = ss.scan_file((str(path), 'Content/Shaders/Effect.zxnb'))
        self.assertEqual({row[1] for row in shaders.values()}, {'vs', 'ps'})
        self.assertEqual(extra, {})
        self.assertEqual(log.getvalue(), '')

    def test_xnz_length_prefixed_zlib(self):
        xnb = xnb_effect(mgfx_v8_effect())
        packed = struct.pack('<I', len(xnb)) + zlib.compress(xnb)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'Effect.XNZ'
            path.write_bytes(packed)
            _, shaders, _, extra = ss.scan_file((str(path), path.name))
            self.assertEqual(set(shaders), {ss.skey(*fz.PS)})
            self.assertEqual(extra, {})
            for bad in (packed[:-2], struct.pack('<I', len(xnb) + 1) + packed[4:]):
                path.write_bytes(bad)
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(ss.scan_file((str(path), path.name))[3][0], 'unreadable')

    def test_zxnb_skips_sound_effect_reader_and_non_effect_assets(self):
        sfx = b'XNBS\x05\x01' + struct.pack('<I', 0x20000) + b'\x01' + net_str(b'Microsoft.Xna.Framework.Content.SoundEffectReader') + bytes(0x20000)
        tex = b'XNBS\x05\x01' + struct.pack('<I', 0x20000) + b'\x01' + net_str(b'Microsoft.Xna.Framework.Content.Texture2DReader') + bytes(0x20000)
        for name, payload in (('LogoSFX.zxnb', sfx), ('Sprite.zxnb', tex)):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as log:
                path = Path(tmp) / name
                path.write_bytes(raw_deflate(payload))
                _, shaders, pairs, extra = ss.scan_file((str(path), f'Content/{name}'))
                self.assertEqual((shaders, pairs, extra, log.getvalue()), ({}, set(), {}, ''))

    def test_zxnb_damaged_effect_reports_unreadable(self):
        bad_tail = raw_deflate(xnb_effect(mgfx_v10_effect()[:-4]))
        truncated = raw_deflate(xnb_effect(mgfx_v10_effect()))[:-12]
        for label, payload in (('missing tail', bad_tail), ('truncated stream', truncated)):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as log:
                path = Path(tmp) / 'Broken.zxnb'
                path.write_bytes(payload)
                _, shaders, pairs, extra = ss.scan_file((str(path), 'Content/Shaders/Broken.zxnb'))
                self.assertEqual((shaders, pairs), ({}, set()))
                self.assertIsInstance(extra, tuple)
                self.assertEqual(extra[0], 'unreadable')
                self.assertIn('[RED]', log.getvalue())

    def test_non_deflate_zxnb_falls_through_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as log:
            path = Path(tmp) / 'Plain.zxnb'
            path.write_bytes(b'NOT_DEFLATE_DATA' * 16)
            _, shaders, pairs, extra = ss.scan_file((str(path), 'Content/Plain.zxnb'))
        self.assertEqual((shaders, pairs, extra, log.getvalue()), ({}, set(), {}, ''))

    def test_zxnb_effect_reader_past_512_bytes(self):
        # Multiple long type readers push .EffectReader well past the old 0x200-byte peek window.
        effect = mgfx_v10_effect()
        filler_readers = [
            f'Example.Game.Content.CustomReader{i}, Example.Game.Content, Version=1.0.0.0, Culture=neutral, PublicKeyToken=null'.encode()
            for i in range(6)
        ]
        effect_reader = b'Microsoft.Xna.Framework.Content.EffectReader, MonoGame.Framework'
        readers = filler_readers + [effect_reader]
        table = bytearray([len(readers)])
        for name in readers:
            table += net_str(name) + bytes(4)
        self.assertGreater(10 + len(table) - len(effect_reader) - 4, 512)
        body = bytes(table) + b'\x00' + bytes([len(readers)]) + struct.pack('<I', len(effect)) + effect
        xnb = b'XNBS\x05\x01' + struct.pack('<I', 10 + len(body)) + body
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as log:
            plain = Path(tmp) / 'Effect.xnb'
            packed = Path(tmp) / 'Effect.zxnb'
            plain.write_bytes(xnb)
            packed.write_bytes(raw_deflate(xnb))
            _, plain_shaders, _, plain_extra = ss.scan_file((str(plain), 'Content/Shaders/Effect.xnb'))
            _, zxnb_shaders, _, zxnb_extra = ss.scan_file((str(packed), 'Content/Shaders/Effect.zxnb'))
        self.assertEqual({row[1] for row in plain_shaders.values()}, {'vs', 'ps'})
        self.assertEqual({k: v[1:] for k, v in zxnb_shaders.items()}, {k: v[1:] for k, v in plain_shaders.items()})
        self.assertEqual((plain_extra, zxnb_extra, log.getvalue()), ({}, {}, ''))

    def test_zxnb_many_non_effect_readers_past_512_bytes_skipped(self):
        filler_readers = [
            f'Example.Game.Content.TextureReader{i}, Example.Game.Content, Version=1.0.0.0, Culture=neutral, PublicKeyToken=null'.encode()
            for i in range(8)
        ]
        table = bytearray([len(filler_readers)])
        for name in filler_readers:
            table += net_str(name) + bytes(4)
        body = bytes(table) + b'\x00' + bytes(0x10000)
        xnb = b'XNBS\x05\x01' + struct.pack('<I', 10 + len(body)) + body
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as log:
            packed = Path(tmp) / 'Sprite.zxnb'
            packed.write_bytes(raw_deflate(xnb))
            _, shaders, pairs, extra = ss.scan_file((str(packed), 'Content/Sprite.zxnb'))
        self.assertEqual((shaders, pairs, extra, log.getvalue()), ({}, set(), {}, ''))

    def test_zxnb_effect_reader_past_512_bytes_without_mgfx_reports_red(self):
        filler_readers = [
            f'Example.Game.Content.CustomReader{i}, Example.Game.Content, Version=1.0.0.0, Culture=neutral, PublicKeyToken=null'.encode()
            for i in range(6)
        ]
        readers = filler_readers + [b'Microsoft.Xna.Framework.Content.EffectReader, MonoGame.Framework']
        table = bytearray([len(readers)])
        for name in readers:
            table += net_str(name) + bytes(4)
        body = bytes(table) + b'\x00\x07\x00\x00\x00\x00'
        xnb = b'XNBS\x05\x01' + struct.pack('<I', 10 + len(body)) + body
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as log:
            packed = Path(tmp) / 'EmptyEffect.zxnb'
            packed.write_bytes(raw_deflate(xnb))
            _, shaders, pairs, extra = ss.scan_file((str(packed), 'Content/Shaders/EmptyEffect.zxnb'))
        self.assertEqual((shaders, pairs), ({}, set()))
        self.assertIsInstance(extra, tuple)
        self.assertEqual(extra[0], 'unreadable')
        self.assertIn('[RED]', log.getvalue())


class RenderDragonNVNReaders(unittest.TestCase):
    @staticmethod
    def record(tag, shader, padding=0):
        ctl, code = shader
        return tag + b'hash' + bytes(2) + b'reflection' + struct.pack('<II', len(ctl) + padding, len(code)) + ctl + bytes(padding) + code

    def test_material_keeps_padded_control_and_pairs_its_stages(self):
        vs = self.record(b'VSH\x05', fz.VS, padding=0x80)
        ps = self.record(b'FSH\x05', fz.PS)
        material = ss.RENDERDRAGON_MATERIAL + struct.pack('<I', len(vs)) + vs + struct.pack('<I', len(ps)) + ps
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'Effect.material.bin'
            path.write_bytes(material)
            _, shaders, pairs, extra = ss.scan_file((str(path), path.name))

        vs_key = ss.skey(*fz.VS)
        ps_key = ss.skey(*fz.PS)
        self.assertEqual(shaders[vs_key][2:], (fz.VS[0] + bytes(0x80), fz.VS[1]))
        self.assertEqual(shaders[ps_key][2:], fz.PS)
        self.assertEqual(pairs, {(vs_key, ps_key)})
        self.assertEqual(extra, {})

    def test_embedded_tag_inside_shader_bytes_is_ignored(self):
        shader = (fz.VS[0], fz.VS[1][:-4] + b'FSH\x05')
        vs = self.record(b'VSH\x05', shader)
        ps = self.record(b'FSH\x05', fz.PS)
        material = ss.RENDERDRAGON_MATERIAL + struct.pack('<I', len(vs)) + vs + struct.pack('<I', len(ps)) + ps
        rows = ss.renderdragon_nvn_material(material, 'effect.material.bin')
        self.assertEqual([row[2:] for row in rows], [shader, fz.PS])

    def test_corrupt_material_entry_is_rejected(self):
        vs = self.record(b'VSH\x05', fz.VS)
        material = ss.RENDERDRAGON_MATERIAL + struct.pack('<I', len(vs)) + vs[:-4]
        with self.assertRaisesRegex(SystemExit, 'NVN sections exceed the bgfx entry'):
            ss.renderdragon_nvn_material(material, 'broken.material.bin')

    def test_non_nvn_material_entries_are_ignored(self):
        payload = b'VSH\x05' + b'hash' + bytes(2) + struct.pack('<I', 4) + b'\x03\x02\x23\x07'
        material = ss.RENDERDRAGON_MATERIAL + struct.pack('<I', len(payload)) + payload
        self.assertEqual(ss.renderdragon_nvn_material(material, 'vulkan.material.bin'), [])


class FromSoftwareCgsbReaders(unittest.TestCase):
    @staticmethod
    def nvn2_shader(stage_sph=1):
        code = struct.pack('<I', (stage_sph << 10) | 0x3) + bytes(0x80 - 4) + bytes(0x20)
        ctl = bytearray(0x68)
        ctl[0:4] = ss.CTL_MAGIC
        ctl[4:8] = b'\xc9\0\0\0'
        struct.pack_into('<I', ctl, 0x30, len(ctl))
        struct.pack_into('<I', ctl, 0x44, len(code))
        return bytes(ctl), code

    @classmethod
    def cgsb(cls, ctl, code):
        nvn_off = 0x18
        code_off = 0x68
        ctl_off = code_off + len(code)
        hdr = struct.pack('<4sIHHIQ', b'CGSB', 0x00112233, 1, 0, 0, nvn_off)
        blk = struct.pack('<4sIQ4Q', b'NVN ', 1, 0, code_off, len(code), ctl_off, len(ctl)) + bytes(0x20)
        return hdr + blk + code + ctl

    @staticmethod
    def bnd4(members, fmt=0x74, uni=1):
        hdr_sz = 0x40
        ent_sz = 0x24
        names = bytearray()
        name_offs = []
        base_nm = hdr_sz + ent_sz * len(members)
        for nm, _ in members:
            name_offs.append(base_nm + len(names))
            names += nm.encode('utf-16-le') + b'\0\0' if uni else nm.encode('shift-jis') + b'\0'
        data_off = base_nm + len(names)
        ents = bytearray()
        blobs = bytearray()
        for i, (_, blob) in enumerate(members):
            off = data_off + len(blobs)
            ents += struct.pack('<IIQQIII', 0x40, 0xffffffff, len(blob), len(blob), off, i, name_offs[i])
            blobs += blob
        hdr = bytearray(hdr_sz)
        hdr[0:4] = b'BND4'
        struct.pack_into('<IQ8sQQ', hdr, 0x0c, len(members), hdr_sz, b'07D7R6\0\0', ent_sz, data_off)
        hdr[0x30] = uni
        hdr[0x31] = fmt
        return bytes(hdr) + bytes(ents) + bytes(names) + bytes(blobs)

    @staticmethod
    def dcx(raw, method=b'DFLT'):
        body = zlib.compress(raw) if method == b'DFLT' else raw
        hdr = bytearray(0x4c)
        hdr[0:4] = b'DCX\0'
        hdr[0x18:0x1c] = b'DCS\0'
        struct.pack_into('>II', hdr, 0x1c, len(raw), len(body))
        hdr[0x24:0x28] = b'DCP\0'
        hdr[0x28:0x2c] = method
        hdr[0x44:0x48] = b'DCA\0'
        struct.pack_into('>I', hdr, 0x48, 8)
        return bytes(hdr) + body

    def test_cgsb_nested_bnd4_in_dflt_and_krak_dcx(self):
        from unittest import mock
        vs = self.nvn2_shader(stage_sph=1)
        ps = self.nvn2_shader(stage_sph=5)
        inner = self.bnd4([('main_ps.cgsb', self.cgsb(*ps))], fmt=0x54, uni=0)
        outer = self.bnd4([('a_vs.cgsb', self.cgsb(*vs)), ('sub.shaderbdle', inner)], fmt=0x74, uni=1)
        with tempfile.TemporaryDirectory() as tmp:
            p_dflt = Path(tmp) / 'all.shaderbdlebnd.dcx'
            p_dflt.write_bytes(self.dcx(outer, b'DFLT'))
            _, shaders, _, extra = ss.scan_file((str(p_dflt), 'shader/all.shaderbdlebnd.dcx'))
            self.assertEqual({row[1] for row in shaders.values()}, {'vs', 'ps'})
            self.assertEqual(extra, {})

            p_krak = Path(tmp) / 'grass.shaderbnd.dcx'
            p_krak.write_bytes(self.dcx(outer, b'KRAK'))
            with mock.patch.object(ss._comp, 'oodle', side_effect=lambda body, n: body):
                _, shaders_k, _, extra_k = ss.scan_file((str(p_krak), 'shader/grass.shaderbnd.dcx'))
            self.assertEqual(set(shaders_k), set(shaders))
            self.assertEqual(extra_k, {})

            # Non-shader .dcx assets are skipped without decoding.
            p_other = Path(tmp) / 'm10.mapbnd.dcx'
            p_other.write_bytes(b'DCX\0' + bytes(0x60))
            _, shaders_o, _, extra_o = ss.scan_file((str(p_other), 'map/m10.mapbnd.dcx'))
            self.assertEqual((shaders_o, extra_o), ({}, {}))

    def test_embedded_cgsb_scan_in_module(self):
        vs = self.nvn2_shader(stage_sph=1)
        blob = b'\x00' * 16 + self.cgsb(*vs) + b'\x00' * 16
        rows = ss.cgsb_scan(blob, 'main')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], 'vs')
        self.assertEqual(rows[0][2:], vs)


if __name__ == '__main__':
    unittest.main()
