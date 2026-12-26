"""Version 7 paks (Unreal Engine 4.21): version 6's index and entries, with the encryption key GUID in front of the legacy footer. Synthetic data only."""
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

REPO = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(REPO / 'dm/gfx/tools'), str(REPO)]
from dm.tools.tests.test_uepak_legacy_key import aes_encrypt, fstr, ss, uepak   # it loads shader_split with a game profile
from dm.tools.tests.test_uepak_v8 import v1_archive

GUID, KEY, BLOCK = bytes(range(1, 17)), bytes(range(32)), 0x10000


def pak(path, files, version=7, key=None):
    """(name, data, compress) entries, a compressed one in Zlib blocks of 64 KiB; data None: a delete record. With key, the file data and the index are encrypted"""
    seal = (lambda b: aes_encrypt(key, b)) if key else bytes
    body, index = bytearray(), fstr('../../../') + struct.pack('<i', len(files))
    for name, data, comp in files:
        if data is None:
            index += fstr(name) + bytes(28) + bytes(20) + struct.pack('<BI', 2, 0); continue
        parts = [zlib.compress(data[i:i + BLOCK]) for i in range(0, len(data), BLOCK)] if comp else [data]
        at, bounds, stored = 53 + (4 + 16 * len(parts) if comp else 0), [], b''
        for p in parts: bounds.append((at + len(stored), at + len(stored) + len(p))); stored += seal(p)
        entry = struct.pack('<qqqi', len(body), len(stored) if comp else len(data), len(data), int(comp)) + bytes(20)
        if comp: entry += struct.pack('<i', len(bounds)) + b''.join(struct.pack('<qq', *b) for b in bounds)
        entry += struct.pack('<BI', bool(key), BLOCK if comp else 0)
        index += fstr(name) + entry; body += entry + stored
    foot = struct.pack('<BIIQQ', bool(key), uepak.PAK_MAGIC, version, len(body), len(index)) + bytes(20)
    path.write_bytes(bytes(body) + seal(index) + (GUID if version == 7 else b'') + foot)


class Version7(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.root = Path(tmp.name); self.p = self.root / 'game-Switch.pak'
        self.big = bytes(i * i >> 7 & 0xff for i in range(BLOCK * 2 + 100))   # three blocks
        shader = b'LSLG' + bytes(range(256)) * 8
        self.archive = v1_archive([(bytes(20), zlib.compress(shader), len(shader), 0)])
        self.files = [('Game/a.ini', b'[x]\n', False), ('Game/M_Test.uexp', self.big, True), ('Game/ShaderArchive-Global.ushaderbytecode', self.archive, True), ('Game/Old.uexp', None, False)]

    def read_all(self, key=None):
        p = uepak.Pak(str(self.p), key)
        with p.f: return p.mount, {n: None if p.entry(n)['deleted'] else p.read(n) for n in p.files}

    def test_the_footer_and_every_kind_of_entry(self):
        for version in (6, 7):   # version 6 without the GUID reads as it did
            with self.subTest(version=version):
                pak(self.p, self.files, version)
                self.assertEqual(self.p.read_bytes()[-0x3d:-0x2d] == GUID, version == 7)
                with self.p.open('rb') as f:
                    self.assertEqual(uepak.magic_back(f), (0x2c, version))
                    self.assertEqual((uepak.footer(f)[0], uepak.footer(f)[4]), (0, version))
                self.assertEqual(self.read_all(), ('../../../', {n: d for n, d, _ in self.files}))

    def test_the_split_and_the_shader_archives_find_it(self):
        pak(self.p, self.files)
        self.assertEqual(uepak.pak_shader_sources(str(self.p)), (True, True))
        jobs, _ = ss.ue_legacy_jobs([(str(self.p), self.p.name)])
        self.assertEqual(jobs, [(str(self.p), self.p.name, (ss.UE_LEGACY, ('Game/M_Test.uexp',)))])
        self.assertFalse(uepak.pak_archives_need_decoder(str(self.root)))
        listing, need_oodle = uepak.job(str(self.root), 'unused-main', str(self.root / 'work'))
        self.assertEqual(([(x['name'], x['shaders']) for x in listing], need_oodle), ([('ShaderArchive-Global.ushaderbytecode', 1)], 0))

    @unittest.skipUnless(sys.platform == 'darwin', 'CommonCrypto')
    def test_an_encrypted_index_and_its_key(self):
        pak(self.p, self.files, key=KEY)
        with self.p.open('rb') as f: self.assertEqual((uepak.footer(f)[0], uepak.footer(f)[4]), (1, 7))
        with self.assertRaisesRegex(ValueError, 'the index is encrypted and no key was given'): uepak.Pak(str(self.p))
        self.assertEqual(uepak.find_key(bytes(64) + KEY + bytes(64), 0, 160, str(self.p)), KEY)
        self.assertEqual(self.read_all(KEY), ('../../../', {n: d for n, d, _ in self.files}))
        with patch.object(uepak, 'nso_image', return_value=(bytes(64) + KEY + bytes(64), 0, 160)):
            jobs, _ = ss.ue_legacy_jobs([(str(self.p), self.p.name)], mains=['main'])
        self.assertEqual(jobs, [(str(self.p), self.p.name, (ss.UE_LEGACY, ('Game/M_Test.uexp',), KEY))])

    @unittest.skipUnless(sys.platform == 'darwin', 'CommonCrypto')
    def test_the_guid_names_the_key_of_an_encrypted_index(self):
        pak(self.root / 'a.pak', self.files, version=6, key=KEY)   # no GUID in its footer: the 16 bytes there are the index's
        pak(self.p, self.files, key=KEY)
        self.assertEqual(uepak.encrypted_pak_indexes(str(self.root)), {GUID: str(self.p)})


if __name__ == '__main__': unittest.main()
