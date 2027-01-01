"""shader_split: CryEngine's .pak archives (zip members whose local header spells the name with backslashes, local_zip_member) and its CPCK shader caches (.fxcb:
an entry directory at the end, LZSS-compressed entries, one bare GLSLC record each, cpck_shaders). No game files needed."""
import io
import struct
import sys
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'fuzz'))
import fuzz_shader_split as fz

ss = fz.ss


def backslash_zip(members, method=zipfile.ZIP_DEFLATED):
    """A zip whose central directory has slashes and whose local headers have backslashes, as CryEngine's resource compiler writes them"""
    b = io.BytesIO()
    with zipfile.ZipFile(b, 'w', method) as z:
        for name, data in members: z.writestr(name, data)
    d = bytearray(b.getvalue())
    with zipfile.ZipFile(io.BytesIO(bytes(d))) as z:
        for i in z.infolist():
            n = struct.unpack_from('<H', d, i.header_offset + 26)[0]
            at = i.header_offset + 30
            d[at:at + n] = d[at:at + n].replace(b'/', b'\\')
    return bytes(d)


def literals(data):
    """CryEngine's LZSS with every item a literal: a 0xff flag byte before each 8"""
    out = bytearray()
    for o in range(0, len(data), 8): out += b'\xff' + data[o:o + 8]
    return bytes(out)


def cpck(entries, packed=True):
    """'CPCK', version 10, the entry count, the directory offset; entries from +0x10 (a compressed one: u32 size, then LZSS), the directory of 12-byte entries at the end"""
    body, dirs = bytearray(), bytearray()
    for h, e in entries:
        off = 16 + len(body)
        blob = struct.pack('<I', len(e)) + literals(e) if packed else e
        body += blob
        dirs += struct.pack('<3I', h, len(blob) | (0x8c << 24 if packed else 0), off)
    return b'CPCK' + struct.pack('<3I', 10, len(entries), 16 + len(body)) + bytes(body) + bytes(dirs)


def record(ncode=0x100, nctl=0x780, lead=b'\x01\x01\0\0' + bytes(0x68)):
    """A bare GLSLC record as the caches hold it: a lead-in, the code area (magic 0x12345678 first), then the control section (0x98761234, its length at +0x20, the code length at +0x704)"""
    code = ss.GFX_MAGIC + bytes(ncode - 4)
    ctl = bytearray(nctl); ctl[:4] = ss.CTL_MAGIC
    struct.pack_into('<I', ctl, 0x20, nctl); struct.pack_into('<I', ctl, 0x704, ncode)
    return lead + code + bytes(ctl), code, bytes(ctl)


def stage_record(stage, lead=b'\x01\x01\0\0' + bytes(0x68)):
    ctl, code = stage
    return lead + code + ctl


class CryLzss(unittest.TestCase):
    def test_literals_and_a_reference(self):
        # 8 literals land at ring 4078..4085; a reference to 4078 of length 3 repeats the first three
        src = b'\xff' + b'ABCDEFGH' + b'\x00' + bytes([4078 & 0xff, (4078 >> 8) << 4 | 0])
        self.assertEqual(ss.cry_lzss(src, 11, 'test'), b'ABCDEFGHABC')

    def test_reference_into_the_unwritten_ring(self):   # Okumura's ring starts filled with spaces: with zeros, Crysis 3 Remastered's colour chart shader had another key
        src = b'\xfd' + b'A' + bytes([0x00, 0x01]) + b'B'   # literal, 4 bytes from the ring's start (spaces), literal
        self.assertEqual(ss.cry_lzss(src, 6, 'test'), b'A    B')

    def test_short_input_is_red(self):
        with self.assertRaises(SystemExit): ss.cry_lzss(literals(b'ABCD'), 8, 'test')


class BackslashZip(unittest.TestCase):
    def test_members_read_from_the_local_header(self):
        for method in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED):
            with self.subTest(method=method):
                data = bytes(range(256)) * 40
                d = backslash_zip([('shadercache/nx/cgpshaders/a@b.fxcb', data), ('config/x.cfg', b'r_x=1'), ('config/empty.cfg', b'')], method)
                with zipfile.ZipFile(io.BytesIO(d)) as z:
                    with self.assertRaises(zipfile.BadZipFile): z.read('config/x.cfg')   # what zipfile alone does
                    self.assertEqual(ss.zip_member(z, 'shadercache/nx/cgpshaders/a@b.fxcb', False), data)
                    self.assertEqual(ss.zip_member(z, 'config/x.cfg', False), b'r_x=1')
                    self.assertEqual(ss.zip_member(z, 'config/empty.cfg', False), b'')

    def test_empty_deflate_placeholder_without_stream(self):
        d = bytearray(backslash_zip([('a/b.txt', b'')], zipfile.ZIP_STORED))
        with zipfile.ZipFile(io.BytesIO(d)) as z:
            struct.pack_into('<H', d, 8, zipfile.ZIP_DEFLATED)
            struct.pack_into('<H', d, z.start_dir + 10, zipfile.ZIP_DEFLATED)
        with zipfile.ZipFile(io.BytesIO(d)) as z:
            self.assertEqual(ss.zip_member(z, 'a/b.txt', False), b'')

    def test_terrain_only_skips_identified_pixel_data(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder) / 'terraintexture.pak'
            with zipfile.ZipFile(p, 'w') as z:
                z.writestr('tile0_0.raw', struct.pack('<II', 64, 64) + bytes(64 * 64 * 3))
                z.writestr('tile0_1.raw', struct.pack('<II', 64, 64) + bytes(12))
            with patch.object(ss._blob, 'scan_blob') as scan:
                ss.zip_shaders(p, p.name, ['tile0_0.raw', 'tile0_1.raw'], [])
                self.assertEqual(scan.call_count, 1)
                self.assertTrue(scan.call_args.args[1].endswith('/tile0_1.raw'))

    def test_another_name_is_red(self):
        d = bytearray(backslash_zip([('a/b.txt', b'x')]))
        d[30:37] = b'a\\c.txt'
        with zipfile.ZipFile(io.BytesIO(bytes(d))) as z, self.assertRaises(SystemExit): ss.zip_member(z, 'a/b.txt', False)

    def test_case_insensitive_local_header_name(self):
        d = bytearray(backslash_zip([('Objects/a/b.cgf', b'hello')], zipfile.ZIP_STORED))
        d[30:45] = b'objects\\a\\b.cgf'
        with zipfile.ZipFile(io.BytesIO(bytes(d))) as z:
            self.assertEqual(ss.zip_member(z, 'Objects/a/b.cgf', False), b'hello')

    def test_oodle_zip_version_64_method_15_and_empty_placeholder(self):
        # Build a standard stored zip, then rewrite entry 0 to extract_version 64 + method 15 (Oodle) and entry 1 to an empty method-15 placeholder.
        payload = b'CryEngine shader metadata payload'
        fake_oodle = b'\x8c\x0aFAKEOODLE'
        d = bytearray(backslash_zip([('Shaders/a.ext', fake_oodle), ('empty.txt', b''), ('plain.dat', b'raw')], zipfile.ZIP_STORED))
        with zipfile.ZipFile(io.BytesIO(bytes(d))) as z:
            infos = z.infolist()
            cd = z.start_dir
        # Patch local headers: entry 0 method=15, entry 1 method=15
        struct.pack_into('<H', d, infos[0].header_offset + 8, 15)
        struct.pack_into('<I', d, infos[0].header_offset + 14, zlib.crc32(payload) & 0xffffffff)
        struct.pack_into('<I', d, infos[0].header_offset + 22, len(payload))
        struct.pack_into('<H', d, infos[1].header_offset + 8, 15)
        # Patch central directory entries: walk 3 entries from cd
        off = cd
        for idx, (vext, method, crc, usz) in enumerate([
            (64, 15, zlib.crc32(payload) & 0xffffffff, len(payload)),
            (64, 15, 0, 0),
            (10, 0, zlib.crc32(b'raw') & 0xffffffff, 3),
        ]):
            assert d[off:off + 4] == b'PK\x01\x02'
            struct.pack_into('<H', d, off + 6, vext)
            struct.pack_into('<H', d, off + 10, method)
            struct.pack_into('<I', d, off + 16, crc)
            struct.pack_into('<I', d, off + 24, usz)
            nlen, xlen, clen = struct.unpack_from('<HHH', d, off + 28)
            off += 46 + nlen + xlen + clen
        raw = bytes(d)
        with self.assertRaises(NotImplementedError):
            zipfile.ZipFile(io.BytesIO(raw))
        with ss.open_zip(io.BytesIO(raw)) as z, patch.object(ss._comp, 'oodle', return_value=payload) as mock_oodle:
            self.assertEqual(ss.zip_member(z, 'Shaders/a.ext', False), payload)
            mock_oodle.assert_called_once_with(fake_oodle, len(payload))
            self.assertEqual(ss.zip_member(z, 'empty.txt', False), b'')
            self.assertEqual(ss.zip_member(z, 'plain.dat', False), b'raw')
        # Version 6.5 remains rejected.
        d65 = bytearray(raw)
        struct.pack_into('<H', d65, cd + 6, 65)
        with self.assertRaises(NotImplementedError):
            ss.open_zip(io.BytesIO(bytes(d65)))

    def test_oversized_deflate_for_zero_byte_entry_is_red(self):
        # Claiming file_size=0 in the central directory while the deflate stream expands to more bytes must fail bounded, not decompress unbounded.
        d = bytearray(backslash_zip([('a/b.txt', b'ABCDEFGH' * 4)], zipfile.ZIP_DEFLATED))
        with zipfile.ZipFile(io.BytesIO(bytes(d))) as z:
            cd = z.start_dir
        struct.pack_into('<I', d, cd + 24, 0)
        struct.pack_into('<I', d, cd + 16, zlib.crc32(b''))
        with zipfile.ZipFile(io.BytesIO(bytes(d))) as z, self.assertRaises(SystemExit):
            ss.zip_member(z, 'a/b.txt', False)


class Cpck(unittest.TestCase):
    def test_records_are_read(self):
        r1, code1, ctl1 = record()
        r2, code2, ctl2 = record(ncode=0x200)
        for packed in (True, False):
            with self.subTest(packed=packed), patch.object(ss._glslc, 'glslc_stage', return_value='ps'), patch.object(ss._fmt, 'check', return_value=None):
                out = ss.cpck_shaders(cpck([(0x0a706f21, r1), (0x960e41c0, r2)], packed), 'x.fxcb')
                self.assertEqual([(k, st, bytes(c), bytes(co)) for k, st, c, co in out],
                                 [('x.fxcb#CPCK0a706f21', 'ps', ctl1, code1), ('x.fxcb#CPCK960e41c0', 'ps', ctl2, code2)])

    def test_scan_blob_reads_cpck(self):
        r, _, _ = record()
        out = []
        with patch.object(ss._glslc, 'glslc_stage', return_value='vs'), patch.object(ss._fmt, 'check', return_value=None):
            ss.scan_blob(cpck([(1, r)]), 'y.fxcb', out)
        self.assertEqual([k for k, *_ in out], ['y.fxcb#CPCK00000001'])

    def test_pak_and_loose_cpck_end_to_end_with_separable_pairs(self):
        ps_ctl, ps_code = fz.PS
        ps_code = bytearray(ps_code)
        struct.pack_into('<I', ps_code, 0x48, 1)   # pixel input location 0
        pixel = (ps_ctl, bytes(ps_code))
        vs_cache = cpck([(0x11111111, stage_record(fz.VS))], packed=True)
        ps_cache = cpck([(0x22222222, stage_record(pixel))], packed=False)
        pak = backslash_zip([
            ('shadercache/nx/cgvshaders/test.fxcb', vs_cache),
            ('shadercache/nx/cgpshaders/test.fxcb', ps_cache),
            ('shadercache/nx/lookupdata.bin', b'CPCK' + struct.pack('<I', 10) + b'0.1 0.1 ' * 4),
        ])
        with tempfile.TemporaryDirectory() as root:
            pak_path = Path(root) / 'shaders.pak'
            pak_path.write_bytes(pak)
            jobs, consumed = ss.zip_jobs([(str(pak_path), 'engine/shaders.pak')], parts=1)
            self.assertEqual(consumed, {str(pak_path)})
            found = []
            for path, label, (_, names) in jobs:
                ss.zip_shaders(path, label, names, found)
            loose_path = Path(root) / 'loose.fxcb'
            loose_path.write_bytes(vs_cache)
            _, loose_keys, _, _ = ss.scan_file_in((str(loose_path), 'loose.fxcb'))
        self.assertEqual([st for _, st, _, _ in found], ['vs', 'ps'])
        vs_key, ps_key = ss.skey(*fz.VS), ss.skey(*pixel)
        self.assertEqual(set(loose_keys), {vs_key})
        self.assertEqual(ss.separable_pairs(ss.uniq_keys(found)), ({(vs_key, ps_key)}, [ps_key]))

    def test_other_cpck_files_have_no_shaders(self):
        # the caches' lookupdata.bin also starts with 'CPCK' and version 10, with no directory at its end
        self.assertEqual(ss.cpck_shaders(b'CPCK', 'short.bin'), [])
        self.assertEqual(ss.cpck_shaders(b'CPCK' + struct.pack('<I', 10) + b'0.1 0.1 ' * 8, 'lookupdata.bin'), [])
        self.assertEqual(ss.cpck_shaders(b'CPCK' + struct.pack('<3I', 11, 0, 16), 'v11'), [])

    def test_invalid_entry_bounds_are_red(self):
        d = bytearray(cpck([(1, record()[0])]))
        struct.pack_into('<I', d, len(d) - 4, len(d))   # offset past the directory
        with self.assertRaises(SystemExit): ss.cpck_shaders(bytes(d), 'bad.fxcb')

        d = bytearray(cpck([(1, record()[0])]))
        struct.pack_into('<I', d, len(d) - 4, 8)   # offset overlapping the CPCK header
        with self.assertRaises(SystemExit): ss.cpck_shaders(bytes(d), 'hdr.fxcb')

        # compressed entry shorter than its 4-byte decoded length
        short_packed = b'CPCK' + struct.pack('<3I', 10, 1, 18) + b'\x00\x00' + struct.pack('<3I', 1, 2 | (0x80 << 24), 16)
        with self.assertRaises(SystemExit): ss.cpck_shaders(short_packed, 'short_packed.fxcb')


if __name__ == '__main__':
    unittest.main()
