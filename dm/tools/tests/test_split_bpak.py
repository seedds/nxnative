"""BPAK archives (Beyond Good & Evil 20th Anniversary Edition's Data/Paks/*.pak); all bytes are generated."""
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

import lz4.block

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
_had = os.environ.get('DM_GAME'); os.environ['DM_GAME'] = '010015100B514000'
import shader_split as ss
if _had is None: del os.environ['DM_GAME']
else: os.environ['DM_GAME'] = _had

NVN_STAGE = {'vs': 0, 'ps': 1, 'cs': 5}


def program(stage, tag):
    code = bytearray(0x100 + tag * 8)
    code[:4] = ss.CS_MAGIC if stage == 'cs' else ss.GFX_MAGIC
    if stage != 'cs': struct.pack_into('<I', code, 0x30, (ss.STAGES.index(stage) + 1) << 10 | 1)
    if stage == 'ps': code[0x48] = 1   # generic input 0, so the pixel cover is not empty
    code[0x80] = tag
    ctl = bytearray(0x880); ctl[:4] = ss.CTL_MAGIC
    struct.pack_into('<I', ctl, 0x20, len(ctl)); struct.pack_into('<I', ctl, 0x704, len(code))
    return bytes(ctl), bytes(code)


def sbc(stage, ctl, code):
    """A '.sbc' entry: {u32 NVN stage, u32 control length, u32 code length, u32 0}, the code area, then the control section."""
    return struct.pack('<4I', NVN_STAGE[stage], len(ctl), len(code), 0) + code + ctl


def bpak(entries, version=1):
    """entries: [(name, body, compress)]. Header 'BPAK', version, two u32, entry count, index size; data from 0x18; the index last,
    per entry {u8 flags, u32 name length, name, u32 length, u32 stored length, u64 0, u64 offset from 0x18}."""
    data, index = bytearray(), bytearray()
    for name, body, compress in entries:
        stored = lz4.block.compress(body, store_size=False) if compress else body
        nm = name.encode()
        index += struct.pack('<BI', 0, len(nm)) + nm + struct.pack('<IIQQ', len(body), len(stored), 0, len(data))
        data += stored
    return struct.pack('<4s5I', b'BPAK', version, 0, 0, len(entries), len(index)) + bytes(data) + bytes(index)


class Bpak(unittest.TestCase):
    def scan(self, data, name='Data/Paks/Shaders.pak'):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root, 'Shaders.pak'); path.write_bytes(data)
            return ss.scan_file_in((str(path), name))

    def shaders(self):
        return [(st, *program(st, i + 1)) for i, st in enumerate(('vs', 'ps', 'cs'))]

    def test_reads_lz4_and_stored_entries_and_pairs_with_the_cover(self):
        progs = self.shaders()
        entries = [('Shaders/a.sbc', sbc(*progs[0]), True), ('Shaders/readme.txt', b'not a shader', True),
                   ('Shaders/b.sbc', sbc(*progs[1]), False), ('Shaders/c.sbc', sbc(*progs[2]), True)]
        rel, keys, pairs, trees = self.scan(bpak(entries))
        self.assertEqual(rel, 'Data/Paks/Shaders.pak')
        self.assertEqual(list(keys), [ss.skey(ctl, code) for _, ctl, code in progs])
        self.assertEqual([(st, ctl, code) for _, st, ctl, code in keys.values()], progs)
        self.assertEqual([row[0] for row in keys.values()],
                         [f'/Data/Paks/Shaders.pak/Shaders/{n}.sbc#BPAK@' for n in 'abc'])
        self.assertEqual(pairs, set()); self.assertEqual(trees, {})
        cover_pairs, cover = ss.separable_pairs(keys)
        vertex, pixel, _ = list(keys)
        self.assertEqual(cover_pairs, {(vertex, pixel)}); self.assertEqual(cover, [pixel])

    def test_pak_without_sbc_entries_is_left_alone(self):
        # The game's other paks: another version (Engine.pak's 0x201), another index layout, no '.sbc' name
        other = struct.pack('<4s5I', b'BPAK', 0x201, 0, 0, 3, 0x40) + bytes(0x100) + b'\x01' * 0x40
        self.assertEqual(self.scan(other, 'Data/Paks/Engine.pak')[1], {})
        self.assertEqual(ss.bpak_shaders(bpak([('Sounds/a.wem', bytes(0x40), True)]), '/x.pak'), [])
        self.assertEqual(ss.bpak_shaders(struct.pack('<4s5I', b'BPAK', 1, 0, 0, 1, 0x1000) + b'.sbc', '/x.pak'), [])

    def reject(self, d, why):
        with self.assertRaisesRegex(SystemExit, r'\[RED\] .*' + why):
            ss.bpak_shaders(d, '/Shaders.pak')

    def test_damaged_archives_are_named(self):
        st, ctl, code = self.shaders()[0]
        good = bpak([('a.sbc', sbc(st, ctl, code), True)])
        self.reject(good[:0x10], 'truncated BPAK header')
        self.reject(bpak([('a.sbc', sbc(st, ctl, code), True)], version=2), 'BPAK version 2')
        more = bytearray(good); struct.pack_into('<I', more, 0x10, 2)
        self.reject(bytes(more), 'BPAK index ends after 1 of its 2 entries')
        far = bytearray(good); struct.pack_into('<Q', far, len(far) - 8, len(far))
        self.reject(bytes(far), 'BPAK entry out of bounds')
        self.reject(bpak([('a.sbc', b'\xff' * 0x40, False)]), 'not its 0x10-byte header')
        body = bytearray(sbc(st, ctl, code)); body[0x10:0x14] = b'XXXX'
        self.reject(bpak([('a.sbc', bytes(body), True)]), 'without the NVN code and control magics')
        bad_lz4 = bytearray(good); i = good.index(b'a.sbc') + 5; struct.pack_into('<I', bad_lz4, i, len(sbc(st, ctl, code)) * 4)
        self.reject(bytes(bad_lz4), 'decompressed to 0x998 bytes, its index says 0x2660')
        stream = bytearray(good); stream[0x18:0x18 + 8] = b'\xff' * 8
        self.reject(bytes(stream), 'failed to decompress')

    def test_single_stage_label(self):
        self.assertIn('#BPAK@', ss.SINGLE_STAGE)


if __name__ == '__main__':
    unittest.main()
