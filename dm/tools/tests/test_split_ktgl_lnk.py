"""shader_split: Team Ninja .lnk archives (DEAD OR ALIVE Xtreme 3 Scarlet: bNNN header, 32-byte member records, 16-byte-aligned chunked zlib streams) expose GLSLC outputs in tdpack and G2S members. No game files needed."""
import os
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
_had = os.environ.get('DM_GAME')
os.environ['DM_GAME'] = '01009CC00C97C000'   # shader_split loads a profile at import; other tests expect no default game
import shader_split as ss
if _had is None:
    del os.environ['DM_GAME']
else:
    os.environ['DM_GAME'] = _had


def pack_lnk_chunks(data, *, raw_chunk_indices=(), chunk_size=0x4000):
    out = bytearray()
    for idx, off in enumerate(range(0, len(data), chunk_size)):
        part = data[off:off + chunk_size]
        if idx in raw_chunk_indices:
            out += struct.pack('<I', len(part)) + part
        else:
            z = zlib.compress(part)
            out += struct.pack('<I', 0x8000 | len(z)) + z
        pad = (-len(out)) & 15
        if pad:
            out += bytes(pad)
    return bytes(out)


def make_lnk(members, *, magic=b'b000\0\0\0\0', align=0x800, archive_size_override=None):
    header_size = 0x20 + len(members) * 32
    pos = (header_size + align - 1) & ~(align - 1)
    records = []
    payload = bytearray(pos - header_size)
    for raw_size, stored, flags in members:
        records.append(struct.pack('<4Q', pos, raw_size, len(stored), flags))
        payload += stored
        pos += len(stored)
        pad = (-pos) & (align - 1)
        if pad:
            payload += bytes(pad)
            pos += pad
    total = pos if archive_size_override is None else archive_size_override
    return struct.pack('<8s3Q', magic, len(members), total, align) + b''.join(records) + bytes(payload)


class KtglLnk(unittest.TestCase):
    def test_inflate_compressed_and_raw_chunks(self):
        data = bytes(range(256)) * 160   # 40,960 bytes: 3 chunks
        blob = pack_lnk_chunks(data, raw_chunk_indices=(1,))
        self.assertEqual(ss.ktgl_lnk_inflate(blob, 0, len(blob), len(data), 'test'), data)
        self.assertEqual(ss.ktgl_lnk_inflate(blob, 0, len(blob), len(data), 'test', limit=8), data[:8])

    def test_scan_reads_tdpack_and_g2s_members(self):
        td_raw = b'tdpack\0\0' + ss.GLSLC_MAGIC + bytes(64)
        td_comp = b'tdpack\0\0' + bytes(range(256)) * 80 + ss.GLSLC_MAGIC + bytes(32)
        g2s_comp = b'_S2G3000' + ss.GLSLC_MAGIC + bytes(64)
        # Non-shader member with truncated trailing bytes after chunk 0: header probe skips it without full inflate.
        non_shader = b'TMC\0\0\0\0\0' + bytes(0x4000)
        non_shader_blob = pack_lnk_chunks(non_shader[:0x4000]) + struct.pack('<I', 0xdeadbeef)
        tex_only = b'tdpack\0\0' + bytes(64)

        archive = make_lnk([
            (len(td_raw), td_raw, 0),
            (len(td_comp), pack_lnk_chunks(td_comp), 1),
            (len(g2s_comp), pack_lnk_chunks(g2s_comp, raw_chunk_indices=(0,)), 1),
            (len(non_shader), non_shader_blob, 1),
            (len(tex_only), tex_only, 0),
        ])
        with patch.object(ss._glslc, 'glslc_shaders', return_value=[]) as glslc_shaders, tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, 'data_00.lnk')
            with open(p, 'wb') as f:
                f.write(archive)
            ss.scan_file_in((p, '00/data_00.lnk'))
        self.assertEqual([bytes(call.args[0]) for call in glslc_shaders.call_args_list], [td_raw, td_comp, g2s_comp])

    def test_malformed_lnk_rejected(self):
        td = b'tdpack\0\0' + ss.GLSLC_MAGIC + bytes(64)
        cases = [
            ('bad_archive_size', make_lnk([(len(td), td, 0)], archive_size_override=0x100)),
            ('bad_flags', make_lnk([(len(td), td, 2)])),
            ('inflated_size_mismatch', make_lnk([(len(td) + 16, pack_lnk_chunks(td), 1)])),
        ]
        for name, blob in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as t:
                p = os.path.join(t, 'data_00.lnk')
                with open(p, 'wb') as f:
                    f.write(blob)
                with self.assertRaises(SystemExit):
                    ss.ktgl_lnk_shaders(p, '/00/data_00.lnk')


if __name__ == '__main__':
    unittest.main()
