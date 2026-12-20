"""VBF block decoding and unaligned Phyre NVN programs, without game files."""
from pathlib import Path
import os
import struct
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
os.environ.setdefault('DM_GAME', '010015100B514000')
import shader_split as split
import vbf


def program(stage):
    code = bytearray(0x100); code[:4] = split.GFX_MAGIC
    struct.pack_into('<I', code, 0x30, {'vs': 1, 'ps': 5}[stage] << 10)
    ctl = bytearray(0x880); ctl[:4] = split.CTL_MAGIC
    struct.pack_into('<I', ctl, 0x20, len(ctl))
    struct.pack_into('<I', ctl, 0x704, len(code))
    return bytes(code + ctl)


class Vbf(unittest.TestCase):
    def test_raw_compressed_and_shared_members(self):
        payload = bytes(range(256)) * 256 + b'last block' * 100
        compressed = zlib.compress(payload[65536:])
        names = b'a.fx.phyre\0shared.fx.phyre\0'
        hlen = 16 + 2 * 64 + 4 + len(names) + 6
        header = bytearray(struct.pack('<4sIQ', b'SRYK', hlen, 2) + bytes(64))
        header += struct.pack('<IIQQQ', 0, 0, len(payload), hlen, 0)
        header += struct.pack('<IIQQQ', 2, 0, 5, 0xffffffffffffffff, 11)
        header += struct.pack('<I', len(names) + 4) + names + struct.pack('<3H', 0, len(compressed), 5)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'test.vbf'; path.write_bytes(header + payload[:65536] + compressed)
            entries = vbf.entries(path)
            self.assertEqual(len(entries), 1)
            with path.open('rb') as f: self.assertEqual(vbf.read(f, entries[0]), payload)
            path.write_bytes(path.read_bytes()[:-2])
            with path.open('rb') as f:
                with self.assertRaises(ValueError): vbf.read(f, entries[0])

    def test_lz4_blocks(self):
        """FFXII TZA compresses its blocks as raw LZ4; FFX/X-2's zlib blocks still read the same"""
        import lz4.block
        payload = b'Language=cn\r\n' * 6000 + bytes(range(256)) * 40
        first, rest = payload[:65536], payload[65536:]
        c1, c2 = lz4.block.compress(first, store_size=False), lz4.block.compress(rest, store_size=False)
        names = b'gamedata/nxgamesetting.ini\0'
        hlen = 16 + 64 + 4 + len(names) + 4
        header = bytearray(struct.pack('<4sIQ', b'SRYK', hlen, 1) + bytes(32))
        header += struct.pack('<IIQQQ', 0, 0, len(payload), hlen, 0)
        header += struct.pack('<I', len(names) + 4) + names + struct.pack('<2H', len(c1), len(c2))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'lz4.vbf'; path.write_bytes(header + c1 + c2)
            entries = vbf.entries(path)
            with path.open('rb') as f: self.assertEqual(vbf.read(f, entries[0]), payload)
            path.write_bytes(header + c1 + b'\x00' + c2[1:])   # a match before any output: no LZ4 block
            with path.open('rb') as f:
                with self.assertRaises(ValueError): vbf.read(f, entries[0])
        self.assertEqual(vbf.block(zlib.compress(first), 65536, 'z'), first)
        with self.assertRaises(ValueError): vbf.block(b'\x00' * 10, 100, 'bad')

    def test_effect_and_loose_programs_use_same_key(self):
        vs, ps = program('vs'), program('ps')
        effect = b'RYHP' + bytes(9) + vs + bytes(7) + ps
        found = split.phyre_shaders(effect, 'effect')
        self.assertEqual([x[1] for x in found], ['vs', 'ps'])
        loose = struct.pack('<II', 0x100, 0x880) + vs
        self.assertEqual(split.skey(*found[0][2:]), split.skey(*split.phyre_shaders(loose, 'loose')[0][2:]))
        bad = bytearray(effect); struct.pack_into('<I', bad, 13 + 0x100 + 0x704, 0x104)
        self.assertEqual([x[1] for x in split.phyre_shaders(bad, 'bad')], ['ps'])
        self.assertEqual(split.phyre_shaders(b'RYHP' + split.CTL_MAGIC, 'short'), [])
        literal = bytearray(vs); literal[0x80:0x84] = split.CTL_MAGIC
        self.assertEqual([x[1] for x in split.phyre_shaders(b'RYHP' + literal, 'literal')], ['vs'])

    def test_stage_records_with_their_lengths_before_the_code(self):
        """Thumper's cache/shaders.nx (GitHub issue #4209): a 16-byte prefix, then stage records, each its code, its control section and the stage's variable
        bindings, the code's and the control's lengths in the 8 bytes before the code. Main read none of it: the code header is at +16, not at +8 as in FFX/X-2's loose programs"""
        def record(stage, mark, bindings):
            p = bytearray(program(stage)); p[0x40] = mark   # three different programs
            return struct.pack('<II', 0x100, 0x880) + bytes(p) + bindings
        cache = struct.pack('<II', 0x12, 3) + record('vs', 1, b'\x11' * 0x44) + record('ps', 2, b'\x22' * 0x58) + record('vs', 3, b'\x33' * 0x30)
        self.assertTrue(split.length_prefixed_code(cache))
        self.assertTrue(split.length_prefixed_code(struct.pack('<II', 0x100, 0x880) + program('vs')))   # FFX/X-2's loose program
        bad = bytearray(cache); struct.pack_into('<I', bad, 16 + 0x100 + 0x704, 0x104)   # the control section names another code length
        self.assertFalse(split.length_prefixed_code(bytes(bad)))
        self.assertFalse(split.length_prefixed_code(bytes(16) + program('vs')))   # no lengths before the code
        self.assertFalse(split.length_prefixed_code(struct.pack('<II', 0x12, 1) + struct.pack('<II', 0x100, 0x880) + program('vs')[:-0x100]))   # control section shorter than its declared length
        self.assertFalse(split.length_prefixed_code(struct.pack('<II', 0x12, 1) + struct.pack('<II', 0x100, 0xdeadbeef) + program('vs')))   # non-length word where control length belongs
        self.assertFalse(split.length_prefixed_code(b'RFX ' + struct.pack('<I', 10) + struct.pack('<II', 0x100, 0x880) + program('vs')))   # a version RFX's reader does not take
        with tempfile.TemporaryDirectory() as tmp:
            def scan(name, data):
                path = Path(tmp) / name; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(data)
                return split.scan_file_in((str(path), name))[1]
            keys = scan('cache/shaders.nx', cache)
            self.assertEqual(len(keys), 3)
            self.assertEqual(sorted(v[1] for v in keys.values()), ['ps', 'vs', 'vs'])
            self.assertEqual(len(scan('ffx/loose.bin', struct.pack('<II', 0x100, 0x880) + program('ps'))), 1)
            self.assertEqual(scan('other/shaders.nx', bytes(bad[:16]) + bytes(0x200)), {})

    def test_headerless_compute_is_bounded_by_the_effect(self):
        cs = bytearray(program('vs')); cs[:0x100] = bytes(0x100)
        struct.pack_into('<3I', cs, 0x100 + 0x748, 8, 4, 1)
        effect = b'RYHP' + bytes(9) + cs + program('ps')
        out = []; split.scan_blob(effect, 'effect', out)
        self.assertEqual([x[1] for x in out], ['cs', 'ps'])
        self.assertIsNone(split.check('effect', *out[0][1:]))
        self.assertEqual(split.phyre_shaders(cs, 'unframed'), [])
        for at, value in ((0x748, 0), (0x704, 0x100000), (0x20, 0x100000)):
            bad = bytearray(effect); struct.pack_into('<I', bad, 13 + 0x100 + at, value)
            self.assertEqual([x[1] for x in split.phyre_shaders(bad, 'bad')], ['ps'])
        bad = bytearray(effect); bad[13 + 4:13 + 8] = split.CTL_MAGIC
        self.assertEqual([x[1] for x in split.phyre_shaders(bad, 'overlap')], ['ps'])

    def test_effect_keeps_the_parent_archive_budget(self):
        effect = b'RYHP' + bytes(9) + program('ps')
        with self.assertRaisesRegex(SystemExit, 'archive members add up to more than'):
            split.scan_blob(effect, '/member', [], left=([1], [1]))

    def test_phyre_programs_in_main(self):
        """FFXII TZA: Phyre code area + control section pairs in main, unaligned, outside any RYHP container and referenced by nothing: raw_shaders takes the code area that ends at each"""
        vs, ps = program('vs'), program('ps')
        main = bytes(0x13) + vs + bytes(9) + ps + bytes(5)
        found = split.raw_shaders(main, 'main')
        self.assertEqual([(x[0], x[1]) for x in found], [('main#PHYRE@0x13', 'vs'), (f'main#PHYRE@{0x13 + len(vs) + 9:#x}', 'ps')])
        self.assertEqual(split.raw_shaders(main, 'main', {c[:struct.unpack_from('<I', c, 0x20)[0]] for _, _, c, _ in found}), [])   # taken by another reader: left out
        bad = bytearray(main); bad[0x13:0x17] = bytes(4)   # no header where the vertex shader's code area starts: unaligned, so not looked at
        self.assertEqual([x[1] for x in split.raw_shaders(bytes(bad), 'main')], ['ps'])
        self.assertEqual(split.raw_shaders(vs[0x10:] + bytes(4), 'short'), [])   # an aligned control section whose code area would start before main: none taken, a red line

if __name__ == '__main__': unittest.main()
