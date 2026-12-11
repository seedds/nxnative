"""RES shader selection through the splitter's loose and image paths."""

import io
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from dm.tools.tests.test_split_gzip import fz, ss
import idtech_res
import romfs
import romfs_image


def index(*entries):
    body = bytearray(struct.pack('>I', len(entries)))
    for patch, name, stored, size in entries:
        body += bytes(4)
        for field in (b'renderProg', b'', name):
            body += struct.pack('<I', len(field)) + field
        body += idtech_res.ENTRY_TAIL.pack(4, size, stored, patch)
    return idtech_res.MAGIC + struct.pack('>I', len(body)) + bytes(24) + body


class IdTechRes(unittest.TestCase):
    def test_latest_index_can_reference_both_patch_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'romfs'
            root.mkdir()
            glslc = fz.glslc([fz.VS, fz.PS])
            shader = struct.pack('>II', 42, len(glslc)) + glslc
            deflater = zlib.compressobj(wbits=-15)
            compressed = deflater.compress(shader) + deflater.flush(zlib.Z_SYNC_FLUSH)
            files = {
                'test.index': index((0, b'generated/nx/obsolete.sb', 1, 1)),
                'test.pindex': index((1, b'generated/nx/obsolete.sb', 1, 1)),
                'test_002.pindex': index((1, b'generated/nx/first.sb', len(shader), len(shader)),
                                         (2, b'generated/nx/second.sb', len(compressed), len(shader)),
                                         (2, b'generated/decls/renderprog/source.decl', 1, 1)),
                'test.resources': idtech_res.MAGIC,
                'test.patch': idtech_res.MAGIC + shader,
                'test_002.patch': idtech_res.MAGIC + compressed,
                'master.index': idtech_res.MAGIC,
            }
            for name, data in files.items():
                (root / name).write_bytes(data)
            image = root.with_suffix('.img')
            romfs_image.pack(root, image)
            for base in (root, image):
                with self.subTest(root=base):
                    paths = [(str(romfs.Path(base) / name), name) for name in files]
                    heads = dict(zip((p for p, _ in paths), ss.file_heads(p for p, _ in paths)))
                    jobs, loose = ss.plan_jobs(paths, heads, [str(base)], [])
                    self.assertEqual([rel for _, rel in loose], ['master.index'])
                    self.assertEqual([rel for _, rel, _ in jobs], ['test.patch', 'test_002.patch'])
                    pair = (ss.skey(*fz.VS), ss.skey(*fz.PS))
                    for job in jobs:
                        _, keys, pairs, extra = ss.scan_file(job)
                        self.assertEqual(set(keys), set(pair))
                        self.assertEqual(pairs, {pair})
                        self.assertEqual(extra, {})

    def test_reject_bad_shader_bounds(self):
        with self.assertRaisesRegex(ValueError, 'truncated RES shader'):
            idtech_res.read_shader(io.BytesIO(b'1234'), 2, 4, 4)
        with self.assertRaisesRegex(ValueError, 'invalid RES shader binary length'):
            idtech_res.read_shader(io.BytesIO(bytes(9)), 0, 9, 9)
