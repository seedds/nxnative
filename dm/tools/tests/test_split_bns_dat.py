"""Bandai Namco sector-aligned .DAT archives (DISC.DAT / RIZ.DAT / SHD.DAT) in shader_split."""
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'fuzz'))
import fuzz_shader_split as fixture

ss = fixture.ss


def make_bnsh(vs, ps):
    """Minimal valid BNSH holding one variation (vertex + pixel)."""
    ctl_vs, code_vs = vs
    ctl_ps, code_ps = ps
    # Layout:
    # 0x00..0xc0: BNSH header + grsc at +0x60 (+0x7c nvar=1, +0x80 pvar=0xc0)
    # 0xc0..0x100: variation[0] (+0x10 prog=0x100)
    # 0x100..0x140: program (+0x08 vs_sc=0x140, +0x28 ps_sc=0x168)
    # 0x140..0x168: vs stage (+0x08 pctl, pcode, ncode, nctl)
    # 0x168..0x190: ps stage (+0x08 pctl, pcode, ncode, nctl)
    # 0x200..: ctl_vs, code_vs, ctl_ps, code_ps
    buf = bytearray(0x200)
    buf[0:8] = b'BNSH\0\0\0\0'
    buf[0x60:0x64] = b'grsc'
    struct.pack_into('<IQ', buf, 0x7c, 1, 0xc0)
    struct.pack_into('<Q', buf, 0xc0 + 0x10, 0x100)
    struct.pack_into('<Q', buf, 0x100 + 8 + 8 * 0, 0x140)
    struct.pack_into('<Q', buf, 0x100 + 8 + 8 * 4, 0x168)

    pctl_vs = len(buf); buf += ctl_vs
    pcode_vs = len(buf); buf += code_vs
    pctl_ps = len(buf); buf += ctl_ps
    pcode_ps = len(buf); buf += code_ps
    struct.pack_into('<QQII', buf, 0x140 + 8, pctl_vs, pcode_vs, len(code_vs), len(ctl_vs))
    struct.pack_into('<QQII', buf, 0x168 + 8, pctl_ps, pcode_ps, len(code_ps), len(ctl_ps))
    return bytes(buf)


def pad_sectors(data, right_align=False):
    nsec = max(1, (len(data) + 0x7ff) // 0x800)
    total = nsec * 0x800
    pad = bytes(total - len(data))
    return (pad + data if right_align else data + pad), nsec


class BnsDatTest(unittest.TestCase):
    def test_discovers_table_and_extracts_compressed_and_raw_bnsh(self):
        bnsh_z = make_bnsh(fixture.VS, fixture.PS)
        bnsh_r = make_bnsh(fixture.VS, fixture.PS)
        comp = zlib.compress(bnsh_z, level=9)
        sec_z, nsec_z = pad_sectors(comp, right_align=True)
        sec_r, nsec_r = pad_sectors(bnsh_r, right_align=False)
        # Pad archive to >= 0x10000 bytes (32 sectors) so candidate size filter admits it
        tail_nsec = max(0, 32 - (nsec_z + nsec_r))
        dat_bytes = sec_z + sec_r + bytes(tail_nsec * 0x800)

        # Synthetic main image with basename string, entry names, and 40-byte table
        img = bytearray(0x2000)
        name_dat = 0x1100; img[name_dat:name_dat + 9] = b'DISC.DAT\0'
        name_e0 = 0x1120; img[name_e0:name_e0 + 6] = b'EffCT\0'
        name_e1 = 0x1130; img[name_e1:name_e1 + 7] = b'RawEff\0'
        tbl = 0x1200
        # Entry 0: compressed right-aligned zlib
        struct.pack_into('<IIIIIIQQ', img, tbl, 0, nsec_z, 0, 2, len(comp), len(bnsh_z), 0, name_e0)
        # Entry 1: raw sectors
        struct.pack_into('<IIIIIIQQ', img, tbl + 0x28, nsec_z, nsec_r, 0, 0, 0, 0, 0, name_e1)
        # Trailing unnamed padding entry matching exact archive size
        if tail_nsec:
            struct.pack_into('<IIIIIIQQ', img, tbl + 0x50, nsec_z + nsec_r, tail_nsec, 0, 0, 0, 0, 0, 0)

        with tempfile.TemporaryDirectory() as tmp:
            dat_path = Path(tmp) / 'DISC.DAT'
            dat_path.write_bytes(dat_bytes)
            files = [(str(dat_path), 'DISC.DAT')]
            with mock.patch.object(ss._comp, 'nso_image', return_value=bytes(img)):
                jobs, claimed = ss.bns_dat_jobs(files, ['/fake/main'])
            self.assertEqual(claimed, {str(dat_path)})
            self.assertTrue(jobs)
            found = []
            for p, rel, spec in jobs:
                self.assertEqual(spec[0], ss.BNS_DAT)
                ss.bns_dat_shaders(p, rel, spec[1], found)
            sources = {where.split('#BNSH')[0] for where, *_ in found}
            self.assertEqual(sources, {'/DISC.DAT#EffCT', '/DISC.DAT#RawEff'})
            keys = ss.uniq_keys(found)
            self.assertEqual(set(keys), {ss.skey(fixture.VS[0], fixture.VS[1]), ss.skey(fixture.PS[0], fixture.PS[1])})

    def test_corrupt_zlib_fails_loudly(self):
        with tempfile.TemporaryDirectory() as tmp:
            dat_path = Path(tmp) / 'DISC.DAT'
            dat_path.write_bytes(b'\x78\xda\xff\xff\xff\xff' + bytes(0x800))
            with self.assertRaises(SystemExit):
                ss.bns_dat_shaders(str(dat_path), 'DISC.DAT', [('Bad', 0, 6, 2, 100)], [])


if __name__ == '__main__':
    unittest.main()
