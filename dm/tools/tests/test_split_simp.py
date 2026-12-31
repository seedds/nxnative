"""shader_split: Thekla packages ('simp' version 1, Order of the Sinking Star): LZ4 block and stored entries, the TOC's bounds, and damaged packages.
Synthetic bytes only."""
import contextlib
import io
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import lz4.block

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools'))
sys.path.insert(0, str(REPO / 'dm/tools/fuzz'))
import fuzz_shader_split as fz
import romfs_image

ss = fz.ss


def stage(original, word):
    ctl, code = original
    return ctl, code[:0x80] + bytes.fromhex(word) * 8


def lz4_entry(body, header=0x18):
    """An entry as the game stores its .shader files: u16 2, u16 0x40, u16 3, u16 header length, u32 header + decoded length, then one LZ4 block."""
    return struct.pack('<HHHHI', 2, 0x40, 3, header, header + len(body)) + bytes(header - 0x0c) + lz4.block.compress(body, store_size=False)


def material(outputs):
    """A decoded .shader entry: the material's parameters, then whole GLSLC outputs."""
    return b'\x05\xa9\0\0material_flags\0DIFFR_tex\0' + bytes(0x40) + b''.join(outputs)


def simp(entries, version=1):
    """Build a Thekla package. entries: [(name, stored bytes)]; data after the 0x40-byte header, then the TOC."""
    data, toc = bytearray(), bytearray()
    for name, raw in entries:
        n = name.encode()
        toc += struct.pack('<I', len(n)) + n + b'\0' + struct.pack('<QQ', len(raw), ss.SIMP_HEADER + len(data))
        data += raw
    at = ss.SIMP_HEADER + len(data)
    head = ss.SIMP_PACKAGE + struct.pack('<IQQ', version, 0, at) + bytes(0x28)
    return head + bytes(data) + ss.SIMP_TOC + struct.pack('<II', 0, len(entries)) + bytes(0x34) + bytes(toc)


def toc_at(pkg):
    return struct.unpack_from('<Q', pkg, 0x10)[0]


class Simp(unittest.TestCase):
    def scan(self, name, data):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as log:
            path = Path(tmp) / name
            path.write_bytes(data)
            result = ss.scan_file((str(path), name))
        return result, log.getvalue()

    def test_lz4_and_stored_entries_are_scanned(self):
        vs1, ps1 = stage(fz.VS, '1100000000000001'), stage(fz.PS, '2200000000000002')
        vs2 = stage(fz.VS, '3300000000000003')
        blob = simp([
            ('data-switch2/basic--43009.shader', lz4_entry(material([fz.glslc([vs1, ps1])]))),
            ('data-switch2/viewpoint_c--43008.shader', lz4_entry(bytes(0x200))),
            ('data-switch2/plain--43008.shader', material([fz.glslc([vs2])])),
            ('data-switch2/empty--43008.shader', b''),
        ])
        (rel, keys, pairs, extra), log = self.scan('shaders.package', blob)
        self.assertEqual((rel, extra, log), ('shaders.package', {}, ''))
        self.assertEqual(set(keys), {ss.skey(*vs1), ss.skey(*ps1), ss.skey(*vs2)})
        self.assertTrue(keys[ss.skey(*vs1)][0].startswith('/shaders.package/data-switch2/basic--43009.shader#GLSLC@'), keys[ss.skey(*vs1)])
        self.assertEqual(pairs, {(ss.skey(*vs1), ss.skey(*ps1))})

    def test_any_file_name_and_a_romfs_image_end_to_end(self):
        vs1, ps1 = stage(fz.VS, '5500000000000005'), stage(fz.PS, '6600000000000006')
        blob = simp([('data-switch2/basic--43009.shader', lz4_entry(material([fz.glslc([vs1, ps1])])))])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            romfs = root / 'RomFS'
            (romfs / 'data').mkdir(parents=True)
            (romfs / 'data/other.bin').write_bytes(blob)
            image = root / 'RomFS.img'
            romfs_image.pack(romfs, image)
            main = root / 'main'
            main.write_bytes(b'NSO0' + bytes(0xfc))
            out = [root / name for name in ('pkg', 'map.tsv', 'facts.tsv', 'pairs.tsv', 'pso.tsv')]
            r = subprocess.run(
                [sys.executable, REPO / 'dm/gfx/tools/shader_split.py', image, main, *out],
                env=dict(os.environ, DM_GAME='01007BB017812000', J='2'),
                capture_output=True, text=True,
            )
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertNotIn('[RED]', r.stdout)
            rows = [line.split('\t') for line in out[1].read_text().splitlines() if not line.startswith('#')]
            got = {row[3]: row[4] for row in rows if row[0].endswith('.bin')}
            self.assertEqual(set(got), {ss.skey(*vs1), ss.skey(*ps1)})
            self.assertTrue(all(src.startswith('/data/other.bin/data-switch2/basic--43009.shader#GLSLC@') for src in got.values()), got)

    def test_lz4_bomb_stops_without_unbounded_allocation(self):
        bomb = struct.pack('<HHHHI', 2, 0x40, 3, 0x18, 0x18 + 0x100000) + bytes(0x0c) + bytes(4)
        (_, keys, _, extra), log = self.scan('bomb.package', simp([('x.shader', bomb)]))
        self.assertEqual((keys, extra[0]), ({}, 'unreadable'))
        self.assertIn('255 to 1', extra[1])
        self.assertTrue(log.startswith('[RED] /bomb.package/x.shader:'), log)

    def test_damaged_packages_are_reported_as_unreadable(self):
        good = simp([('x.shader', lz4_entry(bytes(0x100)))])
        at = toc_at(good)

        def poke(pkg, off, fmt, value):
            d = bytearray(pkg); struct.pack_into(fmt, d, off, value); return bytes(d)

        name_at = at + 0x40 + 4
        entry_at = name_at + len('x.shader') + 1
        cases = (
            ('short', good[:0x20], 'not a Thekla package'),
            ('version', poke(good, 4, '<I', 2), 'Thekla package version 2 (only version 1 is read)'),
            ('toc_outside', poke(good, 0x10, '<Q', len(good)), 'lies outside the file'),
            ('toc_magic', poke(good, at, '<4s', b'nope'), 'not ' + repr(ss.SIMP_TOC)),
            ('count', poke(good, at + 8, '<I', 2), 'entry 1 of 2 runs past the TOC'),
            ('name_nul', poke(good, at + 0x40, '<I', 9), 'its name has no NUL'),
            ('entry_past_toc', poke(good, entry_at, '<Q', at), 'lie outside the package data'),
            ('entry_in_header', poke(good, entry_at + 8, '<Q', 0x10), 'lie outside the package data'),
            ('trailing', good + b'junk', '4 bytes after the 1 entries of the TOC'),
            ('bad_header_len', simp([('x.shader', struct.pack('<HHHHI', 2, 0x40, 3, 4, 0x20) + bytes(0x10))]), 'a compression header of 0x4 bytes'),
            ('bad_lz4', simp([('x.shader', struct.pack('<HHHHI', 2, 0x40, 3, 0x18, 0x118) + bytes(0x0c) + b'\xff' * 0x40)]), 'invalid LZ4 block'),
        )
        for label, data, why in cases:
            with self.subTest(case=label):
                (_, keys, _, extra), log = self.scan(f'{label}.package', data)
                self.assertEqual(keys, {})
                self.assertEqual(extra[0], 'unreadable')
                self.assertIn(why, extra[1])
                self.assertTrue(log.startswith(f'[RED] /{label}.package'), log)

    def test_simp_is_only_a_package_at_the_start(self):
        vs1 = stage(fz.VS, '7700000000000007')
        blob = b'xxxxsimp' + fz.glslc([vs1])
        (_, keys, _, extra), log = self.scan('plain.bin', blob)
        self.assertEqual((set(keys), extra, log), ({ss.skey(*vs1)}, {}, ''))


if __name__ == '__main__':
    unittest.main()
