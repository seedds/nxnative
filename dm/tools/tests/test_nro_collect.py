#!/usr/bin/env python3
"""nro_collect.py: an NRR's hash table in both header layouts, and an NRO no file holds (a game that decodes it at run time, listed in missing.tsv for the NSP script's capture)."""
import hashlib, os, struct, subprocess, sys, tempfile, unittest, zlib
from pathlib import Path
TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'nro_collect.py')


def nrr(hashes, version):
    table = 0x4d0 if version else 0x350
    d = bytearray(table + 32 * len(hashes))
    d[:4] = b'NRR0'; d[5] = version
    struct.pack_into('<II', d, 0x4c0 if version else 0x340, table, len(hashes))
    for i, h in enumerate(hashes): d[table + 32 * i:table + 32 * i + 32] = h
    return bytes(d)


def nro(fill):
    d = bytearray(0x100); d[0x10:0x14] = b'NRO0'; struct.pack_into('<I', d, 0x18, len(d)); d[0x40:] = bytes([fill]) * 0xc0
    return bytes(d)


class Collect(unittest.TestCase):
    def run_tool(self, version, *flags):
        here, gone = nro(1), nro(2)
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        rom, out = os.path.join(tmp.name, 'rom'), os.path.join(tmp.name, 'out')
        os.makedirs(os.path.join(rom, '.nrr'))
        open(os.path.join(rom, '.nrr', 'game.nrr'), 'wb').write(nrr([hashlib.sha256(here).digest(), hashlib.sha256(gone).digest()], version))
        open(os.path.join(rom, 'here.nro'), 'wb').write(here)
        open(os.path.join(rom, 'archive'), 'wb').write(b'CRA.' + bytes(0x100))   # scrambled: not scanned
        p = subprocess.run([sys.executable, TOOL, rom, out, *flags], capture_output=True, text=True)
        return p, out, hashlib.sha256(here).hexdigest(), hashlib.sha256(gone).hexdigest()

    def test_missing_ok(self):
        for version in (0, 1):
            p, out, here, gone = self.run_tool(version, '--missing-ok')
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn(here, open(os.path.join(out, 'nro.tsv')).read())
            self.assertEqual(open(os.path.join(out, 'missing.tsv')).read(), f'{gone}\tgame.nrr\n')

    def test_missing_stops_without_the_flag(self):
        p, out, _, _ = self.run_tool(1)
        self.assertEqual(p.returncode, 1)
        self.assertFalse(os.path.exists(os.path.join(out, 'missing.tsv')))

    def test_zlib_archive_matches_registered_nro_inside_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reg = root / 'rom/.nrr'
            reg.mkdir(parents=True)
            wanted, other = nro(1), nro(2)
            digest = hashlib.sha256(wanted).digest()
            (reg / 'game.nrr').write_bytes(nrr([digest], 0))
            out = root / 'out'
            archive = root / 'rom/title.dtz'
            archive.write_bytes(zlib.compress(b'prefix' + other + wanted)[:-1])
            cmd = [sys.executable, TOOL, str(reg.parent), str(out), '--missing-ok']
            subprocess.run(cmd, capture_output=True, check=True)
            self.assertEqual((out / 'missing.tsv').read_text(), f'{digest.hex()}\tgame.nrr\n')
            archive.write_bytes(zlib.compress(b'prefix' + other + wanted))
            valid = root / 'valid'
            cmd[3] = str(valid)
            subprocess.run(cmd, capture_output=True, check=True)
            self.assertEqual((valid / 'nro0.nro').read_bytes(), wanted)
            self.assertIn('zlib title.dtz+0x106', (valid / 'nro.tsv').read_text())
            self.assertFalse((valid / 'missing.tsv').exists())

    def test_online_sdk_nro_is_collected(self):
        # An NRO exporting EOS_Platform_Create is collected like any other registered NRO (not refused).
        d = bytearray(0x200)
        struct.pack_into('<I', d, 4, 0x80)                      # MOD0 offset
        d[0x10:0x14] = b'NRO0'
        struct.pack_into('<I', d, 0x18, len(d))
        d[0x80:0x84] = b'MOD0'
        struct.pack_into('<i', d, 0x84, 0x20)                   # dynamic table at 0xa0
        struct.pack_into('<qQ', d, 0xa0, 6, 0x100)              # DT_SYMTAB
        struct.pack_into('<qQ', d, 0xb0, 5, 0x130)              # DT_STRTAB
        struct.pack_into('<qQ', d, 0xc0, 0, 0)                  # DT_NULL
        struct.pack_into('<IBBHQQ', d, 0x118, 1, 0x10, 0, 1, 0x40, 0)   # defined global sym #1
        d[0x130:0x145] = b'\0EOS_Platform_Create\0'
        eos = bytes(d)
        digest = hashlib.sha256(eos).digest()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reg = root / 'rom/.nrr'; reg.mkdir(parents=True)
            (reg / 'game.nrr').write_bytes(nrr([digest], 0))
            (root / 'rom/EOSSDK-Switch-Shipping.nro').write_bytes(eos)
            out = root / 'out'
            p = subprocess.run([sys.executable, TOOL, str(root / 'rom'), str(out)], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual((out / 'nro0.nro').read_bytes(), eos)
            manifest = (out / 'nro.tsv').read_text()
            self.assertIn(f'nro0\t{digest.hex()}\t{len(eos)}\tgame.nrr\tloose EOSSDK-Switch-Shipping.nro', manifest)
            self.assertNotIn('refused\t', manifest)

    def _zstd_and_sarc(self):
        try: from compression import zstd
        except ImportError:
            try: from backports import zstd   # pyright: ignore[reportMissingImports]  # an optional package, only Python before 3.14 needs it
            except ImportError: self.skipTest('zstd module unavailable')
        samples = [nro(i) for i in range(1, 20)]
        zdict = zstd.train_dict(samples, 4096)
        raw_dict = zdict.dict_content
        sfnt = b'SFNT' + struct.pack('<HH', 8, 0) + b'zs.zsdic\0\0\0\0'
        data_off = (0x14 + 12 + 16 + len(sfnt) + 7) & ~7
        sarc = bytearray(data_off + len(raw_dict))
        sarc[:4] = b'SARC'
        struct.pack_into('<HHIII', sarc, 4, 0x14, 0xfeff, len(sarc), data_off, 0x100)
        sarc[0x14:0x18] = b'SFAT'
        struct.pack_into('<HHI', sarc, 0x18, 12, 1, 0x65)
        struct.pack_into('<IIII', sarc, 0x20, 0, 0x01000000, 0, len(raw_dict))
        sarc[0x30:0x30 + len(sfnt)] = sfnt
        sarc[data_off:data_off + len(raw_dict)] = raw_dict
        return zstd, zdict, zstd.compress(bytes(sarc))

    def test_zstd_dict_nro_is_collected(self):
        zstd, zdict, pack = self._zstd_and_sarc()
        wanted = nro(7)
        digest = hashlib.sha256(wanted).digest()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'rom/.nrr').mkdir(parents=True)
            (root / 'rom/.nro').mkdir(parents=True)
            (root / 'rom/Pack').mkdir(parents=True)
            (root / 'rom/.nrr/AllDll.nrr').write_bytes(nrr([digest], 1))
            (root / 'rom/Pack/ZsDic.pack.zs').write_bytes(pack)
            (root / 'rom/.nro/lib.nro.zs').write_bytes(zstd.compress(wanted, zstd_dict=zdict))
            out = root / 'out'
            p = subprocess.run([sys.executable, TOOL, str(root / 'rom'), str(out)], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual((out / 'nro0.nro').read_bytes(), wanted)
            self.assertIn(f'nro0\t{digest.hex()}\t{len(wanted)}\tAllDll.nrr\tzstd .nro/lib.nro.zs', (out / 'nro.tsv').read_text())

    def test_zstd_dict_nro_in_archive_scan_is_collected(self):
        zstd, zdict, pack = self._zstd_and_sarc()
        wanted = nro(9)
        digest = hashlib.sha256(wanted).digest()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'rom/.nrr').mkdir(parents=True)
            (root / 'rom/Pack').mkdir(parents=True)
            (root / 'rom/.nrr/AllDll.nrr').write_bytes(nrr([digest], 1))
            (root / 'rom/Pack/ZsDic.pack.zs').write_bytes(pack)
            # Embedded inside a non-.nro.zs container so collection exercises the Pool scan() worker path.
            (root / 'rom/data.bin').write_bytes(b'HEAD' + bytes(0x3c) + zstd.compress(wanted, zstd_dict=zdict))
            out = root / 'out'
            p = subprocess.run([sys.executable, TOOL, str(root / 'rom'), str(out)], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual((out / 'nro0.nro').read_bytes(), wanted)
            self.assertIn(f'nro0\t{digest.hex()}\t{len(wanted)}\tAllDll.nrr\tzstd data.bin+0x40', (out / 'nro.tsv').read_text())

    def test_malformed_zsdic_falls_back_cleanly(self):
        zstd, _, _ = self._zstd_and_sarc()
        wanted = nro(11)
        digest = hashlib.sha256(wanted).digest()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'rom/.nrr').mkdir(parents=True)
            (root / 'rom/.nro').mkdir(parents=True)
            (root / 'rom/Pack').mkdir(parents=True)
            (root / 'rom/.nrr/AllDll.nrr').write_bytes(nrr([digest], 1))
            (root / 'rom/Pack/ZsDic.pack.zs').write_bytes(b'corrupt')
            # Plain zstd .nro.zst still collects even when Pack/ZsDic.pack.zs is unreadable.
            (root / 'rom/.nro/plain.nro.zst').write_bytes(zstd.compress(wanted))
            out = root / 'out'
            p = subprocess.run([sys.executable, TOOL, str(root / 'rom'), str(out)], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual((out / 'nro0.nro').read_bytes(), wanted)
            self.assertIn(f'nro0\t{digest.hex()}\t{len(wanted)}\tAllDll.nrr\tzstd .nro/plain.nro.zst', (out / 'nro.tsv').read_text())


    def test_yaz0_nro_in_another_romfs(self):
        """Breath of the Wild – Switch 2 Edition: the game's RomFS registers the NRO (.nrr/AllDll.Nin_Ounce_NVN2.nrr) and its upgrade add-on ships it Yaz0-compressed
        (.nro/libPorterDll.Nin_Ounce_NVN2.snro): found through --also, labelled with that RomFS's name; without --also it is missing, as before"""
        wanted = nro(13)
        digest = hashlib.sha256(wanted).digest()
        stream = bytearray(b'Yaz0' + len(wanted).to_bytes(4, 'big') + bytes(8))   # every item a literal (back-references: test_split_yaz0 checks yaz0dec.yaz0 on them)
        for g in range(0, len(wanted), 8): stream += b'\xff' + wanted[g:g + 8]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'rom/.nrr').mkdir(parents=True); (root / 'aoc/3/.nro').mkdir(parents=True)
            (root / 'rom/.nrr/AllDll.nrr').write_bytes(nrr([digest], 1))
            (root / 'aoc/3/.nro/lib.snro').write_bytes(bytes(stream))
            out = root / 'out'
            p = subprocess.run([sys.executable, TOOL, str(root / 'rom'), str(out), '--missing-ok', '--also', str(root / 'aoc/3')], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual((out / 'nro0.nro').read_bytes(), wanted)
            self.assertIn(f'nro0\t{digest.hex()}\t{len(wanted)}\tAllDll.nrr\tyaz0 3:.nro/lib.snro', (out / 'nro.tsv').read_text())
            self.assertFalse((out / 'missing.tsv').exists())
            alone = root / 'alone'
            p = subprocess.run([sys.executable, TOOL, str(root / 'rom'), str(alone), '--missing-ok'], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual((alone / 'missing.tsv').read_text(), f'{digest.hex()}\tAllDll.nrr\n')


if __name__ == '__main__': unittest.main()
