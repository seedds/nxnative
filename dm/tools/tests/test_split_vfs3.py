"""Fixtures for Level-5 VFS3 shader assets, including dictionary-compressed blocks."""

import struct
import tempfile
import unittest
from pathlib import Path

from dm.tools.tests.test_split_vfs2 import glslc_record, ss
from vfs3 import HEADER, MAX_SHADER


def word(value):
    return struct.pack('<I', value)


def archive(files, dictionary=b''):
    entries, payload, chunks, names = bytearray(), bytearray(), bytearray(), bytearray()
    for index, (name, body, decoded, sizes, dict_id) in enumerate(files):
        entries += struct.pack('<QQQIIIhh', len(payload), len(body), decoded, 0, index, 0, 3, dict_id)
        payload += body
        chunks += word(4 * len(sizes)) + struct.pack(f'<{len(sizes)}i', *sizes)
        names += word(len(name)) + name
    index = HEADER + word(1) + bytes(28) + word(len(files)) + entries
    pad = bytes(-(len(index) + 24) % 16)
    chunk_start = len(index) + 24 + len(pad) + len(payload)
    chunk_table = word(len(chunks)) + chunks
    dict_start = chunk_start + len(chunk_table)
    dict_table = (word(len(dictionary)) + dictionary) if dictionary else b''
    name_start = dict_start + 8 + len(dict_table)
    return (index + struct.pack('<3Q', chunk_start, dict_start, name_start) + pad + payload + chunk_table
            + word(bool(dictionary)) + word(len(dict_table)) + dict_table + word(len(files)) + names + word(1) + word(0))


class Vfs3(unittest.TestCase):
    def scan(self, data):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'archive.vfs'
            path.write_bytes(data)
            return ss.scan_file_in((str(path), path.name))[1]

    def test_aligned_pack_with_legacy_zstd_frame(self):
        import ctypes
        import ctypes.util
        try:
            _ = ctypes.CDLL(ctypes.util.find_library('zstd') or 'libzstd.dylib').ZSTDv04_decompress
        except (AttributeError, OSError):
            self.skipTest('libzstd with v0.4 support unavailable')
        vs, ctl, code = glslc_record()
        body = b'PACK' + vs
        # A v0.4 frame with one uncompressed block and the end marker.
        frame = bytes.fromhex('24b52ffd08') + (0x400000 | len(body)).to_bytes(3, 'big') + body + bytes.fromhex('c00000')
        payload = word(len(body)) + frame
        folders = struct.pack('<IIiii', 0, 0, -1, 1, -1) + struct.pack('<IIiii', 1, 1, 0, -1, 0)
        index = b'VFS3' + word(16) + word(2) + folders + word(1) + struct.pack('<6I', 0, 0, 3, 1, 0, len(payload))
        start = (len(index) + 4 + 15) & ~15
        names = word(1) + word(5) + b'a.pac' + word(2) + word(0) + word(3) + b'gfx'
        data = (index + word(start + len(payload))).ljust(start, b'\0') + payload + names
        self.assertEqual(self.scan(data), {ss.skey(ctl, code): ('/archive.vfs/gfx/a.pac#GLSLC@0x4', 'vs', ctl, code)})
        with self.assertRaisesRegex(SystemExit, 'failed to decode'):
            ss.vfs_pack(word(len(body) - 1) + frame, 3, 'short')

    def test_wide_entries_with_shader_cache_and_raw_stage(self):
        vs, vctl, vcode = glslc_record()
        ps, pctl, pcode = glslc_record('ps')
        cache = bytes(16) + vs
        frame = ss.zstd_mod().compress(cache)
        folders = struct.pack('<IIiii', 0, 0, -1, 1, -1) + struct.pack('<IIiii', 1, 1, 0, -1, 0)
        names = word(2) + word(7) + b'a.cache' + word(4) + b'b.ps' + word(2) + word(0) + word(3) + b'gfx'
        for alignment in (16, 32):
            index = b'VFS3' + word(alignment) + word(2) + folders + word(2)
            payload = frame + bytes(-len(frame) % alignment)
            index += struct.pack('<QQQ4I', 0, len(frame), len(cache), 0, 0, 3, 1)
            index += struct.pack('<QQQ4I', len(payload), len(ps), len(ps), 0, 1, 0, 1)
            start = len(index) + 8 + (-(len(index) + 8) % alignment)
            data = (index + struct.pack('<Q', start + len(payload) + len(ps))).ljust(start, b'\0') + payload + ps + names
            self.assertEqual(self.scan(data), {
                ss.skey(vctl, vcode): ('/archive.vfs/gfx/a.cache#GLSLC@0x10', 'vs', vctl, vcode),
                ss.skey(pctl, pcode): ('/archive.vfs/gfx/b.ps#GLSLC@0x0', 'ps', pctl, pcode),
            })
            with self.assertRaisesRegex(SystemExit, 'invalid VFS3 zstd frame'):
                self.scan(data[:start] + b'!' + data[start + 1:])

    def test_reads_stored_asset_and_rebuilds_a_dictionary_frame(self):
        vs, vs_ctl, vs_code = glslc_record('vs')
        ps, ps_ctl, ps_code = glslc_record('ps')
        zstd = ss.zstd_mod()
        dictionary = zstd.train_dict([word(i) + ps for i in range(32)], 1024)
        # Reuse the encoder's single compressed block, dropping the frame and
        # block headers as VFS3 does. A second asset is stored without decoding.
        frame = zstd.compress(ps, zstd_dict=dictionary)
        descriptor = frame[4]
        block = 5 + (not descriptor & 0x20) + (0, 1, 2, 4)[descriptor & 3] + (1, 2, 4, 8)[descriptor >> 6]
        header = int.from_bytes(frame[block:block + 3], 'little')
        self.assertEqual(header & 7, 5)
        packed = frame[block + 3:block + 3 + (header >> 3)]
        files = [(b'other.bin', b'ignored', 7, (), -1), (b'graphics.vfxo', vs, len(vs), (), -1),
                 (b'pixel.pfxo', packed, len(ps), (len(packed),), 0)]
        self.assertEqual(self.scan(archive(files, dictionary.dict_content)), {
            ss.skey(vs_ctl, vs_code): ('/archive.vfs#1/graphics.vfxo#GLSLC@0x0', 'vs', vs_ctl, vs_code),
            ss.skey(ps_ctl, ps_code): ('/archive.vfs#2/pixel.pfxo#GLSLC@0x0', 'ps', ps_ctl, ps_code),
        })

    def test_rejects_bad_shader_payload_and_size(self):
        for body, decoded, blocks, expected in (
            (b'bad', MAX_SHADER + 1, (3,), 'invalid shader asset range'),
            (b'bad', 10, (-2,), 'invalid zstd block lengths'),
            (b'bad', 10, (-3,), 'invalid zstd data'),
            (b'bad', 3, (), 'no GLSLC output'),
        ):
            with self.subTest(expected=expected), self.assertRaisesRegex(SystemExit, expected):
                self.scan(archive([(b'shader.vfxo', body, decoded, blocks, -1)]))
