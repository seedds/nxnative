"""IDRK/PDRK boundary slicing, per-entry deduplication, and disk-backed shader spooling in shader_split.py."""
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'fuzz'))
import fuzz_shader_split as fixture

ss: Any = fixture.ss


def make_glslc_output(ctl: bytes, code: bytes) -> bytes:
    """Wrap one NVN stage (control, code) in a minimal GLSLC compiler output."""
    body = ctl + code
    size = 0x50 + len(body)
    hdr = bytearray(0x50)
    hdr[:4] = fixture.GLSLC
    struct.pack_into('<I', hdr, 0x44, size)
    return bytes(hdr) + body


def make_idrk_entry(payload: bytes, *, flags: int = 0) -> bytes:
    esz = 0x38 + len(payload)
    hdr = bytearray(0x38)
    hdr[:8] = ss.IDRK
    struct.pack_into('<QQQ', hdr, 8, esz, len(payload), len(payload))
    struct.pack_into('<I', hdr, 0x2c, flags)
    return bytes(hdr) + payload


def make_pdrk_archive(entries, *, pad_align: int = 16) -> bytes:
    out = bytearray(ss.PDRK + struct.pack('<Q', 0x10))
    for payload in entries:
        if pad_align > 1 and len(out) % pad_align:
            out.extend(bytes(pad_align - (len(out) % pad_align)))
        out.extend(make_idrk_entry(payload))
    return bytes(out)


def variant_stage(base, tag_byte: int):
    ctl, code = base
    code_b = bytearray(code)
    code_b[-1] = tag_byte
    return ctl, bytes(code_b)


class TestIdrkSlicingAndSpool(unittest.TestCase):
    def setUp(self):
        self._old_spool = ss._rec.SPOOL_DIR

    def tearDown(self):
        ss._rec._spool_close()
        ss._rec.SPOOL_DIR = self._old_spool

    def test_idrk_jobs_slicing_matches_unsliced_with_padding_and_false_magic(self):
        vs1 = variant_stage(fixture.VS, 1)
        vs2 = variant_stage(fixture.VS, 2)
        ps1 = variant_stage(fixture.PS, 3)
        ps2 = variant_stage(fixture.PS, 4)

        g2s_a = b'_S2G3000' + make_glslc_output(*vs1) + make_glslc_output(*ps1)
        g2s_dup = b'_S2G3000' + make_glslc_output(*vs1) + make_glslc_output(*ps2)
        # Non-shader entry containing embedded fake IDRK0000 bytes (invalid esz) to test boundary validation.
        noise = b'NOIS' + b'\x00' * 128 + ss.IDRK + struct.pack('<QQ', 0x40, 0x20) + b'\xaa' * 128
        dok_b = b'_DOK0000' + make_glslc_output(*vs2) + make_glslc_output(*ps1)

        for pad_align in (1, 16, 0x10000):
            with self.subTest(pad_align=pad_align), tempfile.TemporaryDirectory() as td:
                arc = Path(td) / 'shaders.fdata'
                arc.write_bytes(make_pdrk_archive([g2s_a, noise, g2s_dup, dok_b, g2s_a], pad_align=pad_align))

                # Unsliced baseline
                base_uniq, base_pairs = ss.idrk_shaders(str(arc), '/fdata_package/shaders.fdata')
                self.assertEqual(len(base_uniq), 4)

                # Sliced with tiny step so every entry boundary is exercised
                heads = {str(arc): ss.PDRK}
                jobs, paths = ss.idrk_jobs([(str(arc), 'fdata_package/shaders.fdata')], heads, parts=8, min_size=1)
                if len(jobs) == 0:
                    # 128 MiB min step clamps cuts when archive < 128 MiB; verify _idrk_next_boundary directly
                    with open(arc, 'rb') as f:
                        data = f.read()
                    c1 = ss._idrk_next_boundary(data, 0x11)
                    self.assertIsNotNone(c1)
                    self.assertTrue(ss._idrk_header_valid(data, c1))
                    # Ensure c1 is NOT the embedded false IDRK inside `noise`
                    fake_at = data.find(ss.IDRK, data.find(b'NOIS'))
                    self.assertNotEqual(c1, fake_at)
                    spans = [(0, c1), (c1, len(data))]
                else:
                    self.assertEqual(paths, {str(arc)})
                    spans = [j[2][1:] for j in jobs]

                results = []
                for a, b in spans:
                    u, pr = ss.idrk_shaders(str(arc), '/fdata_package/shaders.fdata', a, b)
                    results.append(('fdata_package/shaders.fdata', u, pr, {}))
                merged, merged_pairs, _ = ss.merge_keys(results)
                self.assertEqual(set(merged.keys()), set(base_uniq.keys()))
                self.assertEqual(merged_pairs, base_pairs)
                for k in base_uniq:
                    self.assertEqual(merged[k], base_uniq[k])

    def test_idrk_entries_skips_malformed_zero_esz(self):
        # Zero esz must not loop infinitely
        bad = ss.IDRK + struct.pack('<QQ', 0, 0) + bytes(0x28)
        self.assertEqual(list(ss.idrk_entries(bad)), [])

    def test_spooled_merge_cover_and_packages_match_in_memory(self):
        vs1 = variant_stage(fixture.VS, 0x11)
        vs2 = variant_stage(fixture.VS, 0x12)
        ps1 = variant_stage(fixture.PS, 0x21)
        ps2 = variant_stage(fixture.PS, 0x22)
        shaders = [
            ('/fdata_package/a.fdata#IDRK@0x10#GLSLC@0x8', 'vs', *vs1),
            ('/fdata_package/a.fdata#IDRK@0x20#GLSLC@0x8', 'vs', *vs2),
            ('/fdata_package/a.fdata#IDRK@0x30#GLSLC@0x8', 'ps', *ps1),
            ('/fdata_package/a.fdata#IDRK@0x40#GLSLC@0x8', 'ps', *ps2),
            # Duplicate with identical bytes
            ('/fdata_package/b.fdata#IDRK@0x10#GLSLC@0x8', 'vs', *vs1),
            # Duplicate with different trailing bytes past control +0x20 (same_shader must accept)
            ('/fdata_package/b.fdata#IDRK@0x30#GLSLC@0x8', 'ps', ps1[0] + b'\xde\xad\xbe\xef', ps1[1]),
        ]

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            mem_pkg = tdp / 'pkg_mem'
            spool_pkg = tdp / 'pkg_spool'
            spool_dir = tdp / 'spool'
            spool_dir.mkdir()

            # In-memory baseline
            mem_uniq1 = ss.uniq_keys(shaders[:4])
            mem_uniq2 = ss.uniq_keys(shaders[4:])
            mem_keys, _, _ = ss.merge_keys([('a', mem_uniq1, set(), {}), ('b', mem_uniq2, set(), {})])
            mem_sp, mem_cover = ss.separable_pairs(mem_keys)
            mem_rows, mem_facts, mem_stat = ss.write_packages(str(mem_pkg), mem_keys)

            # Spooled path
            ss._rec.SPOOL_DIR = str(spool_dir)
            sp_uniq1 = {k: ss._rec._spool_put(*v) for k, v in mem_uniq1.items()}
            sp_uniq2 = {k: ss._rec._spool_put(*v) for k, v in mem_uniq2.items()}
            assert ss._rec._SPOOL_FH is not None
            ss._rec._SPOOL_FH.flush()

            # Verify _filter_target_nvn2 handles SpoolRef
            _, kept_nvn1, _, _ = ss._filter_target_nvn2(('a', sp_uniq1, set(), {}), False)
            self.assertEqual(len(kept_nvn1), 4)
            _, kept_nvn2, _, _ = ss._filter_target_nvn2(('a', sp_uniq1, set(), {}), True)
            self.assertEqual(len(kept_nvn2), 0)

            sp_keys, _, _ = ss.merge_keys([('a', sp_uniq1, set(), {}), ('b', sp_uniq2, set(), {})])
            sp_sp, sp_cover = ss.separable_pairs(sp_keys)
            sp_rows, sp_facts, sp_stat = ss.write_packages(str(spool_pkg), sp_keys)

            self.assertEqual(sp_sp, mem_sp)
            self.assertEqual(sp_cover, mem_cover)
            self.assertEqual(sp_rows, mem_rows)
            self.assertEqual(sp_facts, mem_facts)
            self.assertEqual(sp_stat, mem_stat)

            mem_files = sorted(p.name for p in mem_pkg.glob('*.bin'))
            sp_files = sorted(p.name for p in spool_pkg.glob('*.bin'))
            self.assertEqual(sp_files, mem_files)
            for name in mem_files:
                self.assertEqual((spool_pkg / name).read_bytes(), (mem_pkg / name).read_bytes())


if __name__ == '__main__':
    unittest.main()
