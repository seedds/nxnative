"""Glacier v2 index, variable references and material-relative NVN2 offsets."""
import struct
import tempfile
import unittest
from pathlib import Path

import lz4.block

from dm.tools.tests.test_split_gzip import ss


def archive(compressed, delta=0):
    code = struct.pack('<I', 0x0461) + bytes(0x7c)
    ctl = bytearray(0xe0)
    struct.pack_into('<4sI', ctl, 0, ss.CTL_MAGIC, 0xc9)
    struct.pack_into('<I16xI', ctl, 0x30, len(ctl), len(code))
    program = struct.pack('<III', len(code), len(ctl), 0x90 + len(code) + delta) + bytes(0x84) + code + ctl
    body = struct.pack('<8xII', 1, 16) + struct.pack('<I12xII56x', 0xf0f1f2f3, 96, len(program)) + program
    material = struct.pack('<II8x', 16, len(body)) + body
    stored = lz4.block.compress(material, store_size=False) if compressed else material
    meta = struct.pack('<4sI16x5x', b'TXET', 5) + struct.pack('<4s8xI8x', b'ETAM', len(material))
    header = struct.pack('<5s8xIII', b'2KPR\x01', 2, 40, len(meta))
    index = bytes(20) + struct.pack('<QQI', 7, len(header) + 40 + len(meta), len(stored) if compressed else 0)
    return header + index + meta + stored, (bytes(ctl), code)


class GlacierArchives(unittest.TestCase):
    def test_embedded_pair_needs_both_loader_references(self):
        img = bytearray(0x400)
        expected = []
        for i in range(2):
            k, c = 0x180 - i * 0x80, 0x200 + i * 0xe0
            struct.pack_into('<II', img, k, 0x0461, i)
            struct.pack_into('<4sI', img, c, ss.CTL_MAGIC, 0xc9)
            struct.pack_into('<I16xI', img, c + 0x30, 0xe0, 0x80)
            # adrp/add x1 and x2, mov w3, #0xe0
            struct.pack_into('<5I', img, i * 32, 0x90000001, 0x91000021 | k << 10,
                             0x90000002, 0x91000042 | c << 10, 0x52801c03)
            expected.append(img[k:k + 0x80])
        self.assertEqual([x[3] for x in ss.glacier_embedded(bytes(img), 'main')], expected)
        struct.pack_into('<I', img, 48, 0)
        self.assertEqual(ss.glacier_embedded(bytes(img), 'main'), [])

    def test_material_after_unrelated_entry(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'a.rpkg'
            for compressed in (False, True):
                blob, shader = archive(compressed)
                path.write_bytes(blob)
                _, found, pairs, _ = ss.scan_file_in((str(path), path.name))
                self.assertEqual(list(found.values()), [('/a.rpkg#0000000000000007.MATE#0', 'vs', *shader)])
                self.assertFalse(pairs)

    def test_bad_payload_and_truncated_archive(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'a.rpkg'
            for blob, message in [(archive(True, 1)[0], 'program lengths'), (archive(False)[0][:-1], 'outside RPKG')]:
                path.write_bytes(blob)
                with self.assertRaisesRegex(SystemExit, message):
                    ss.scan_file_in((str(path), path.name))
