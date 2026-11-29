"""TT Games / Double Eleven .DATNX archives and self-contained LZHAM decoder, without game files."""
import base64
import contextlib
import io
import struct
import tempfile
import unittest
from pathlib import Path

from dm.tools.tests.test_split_adjacent import compute
from dm.tools.tests.test_split_gzip import fz, ss
import datnx
import lzham
import tool_inputs

# Upstream lzham_codec (dict_size_log2=15, LZHAM_COMP_FLAG_WRITE_ZLIB_STREAM) test vectors.
LZHAM_EMPTY = bytes.fromhex('0e88c000000001')
LZHAM_VS = base64.b64decode(
    'DohCZ4Gqw0EnaYABdGgAgA/YT9/Qn9/QTU/RxQwAD9u3V4VjQSAAAnYQQAAEkPXUILDA7kcEjg=='
)
RAW_40K = bytes((i * 13 + (i >> 8)) & 0xff for i in range(40000))
LZHAM_40K = base64.b64decode(
    'DohAAAAAgADRonNEFOW2h11IKPnKm2w9Dd6vcEER4rOEXrUl9seYaToK26x9Th7vsIFSIvPElWY3'
    'B9ipeksb7L2OXy/wwZXSYzQE1aZ3SBjpuotcLP3On2AxAdKjdEUV5reIWSn6y5xtPg7foHFCEuO0'
    'hVYm98iZajsL3K1+Tx/gsYJTI/TFlmc4CNmqe0wc7b6PUCDxwpNkNQXWp3hJGeq7jF0t/s+QYTIC'
    '06R1RhbnuIlaKvvMnW4/D9ChckMT5LWGVyf4yZprPAzdrn9AEOGyg1Qk9caXaDkJ2qt8TR3uv4BR'
    'IfLDlGU2BteoeUoa67yNXi7/wJFiMwPUpXZHF+i5ilsr/M2ebz5IU+sBrcd3xm+CDm+CPm+C9m+C'
    'b1uCb4MKb4JupYIAgAAgCAACAIAlgH2+9IdOUEf4PZ/YD9gbP9gP3Ah/2A4f2B/YCZfYP9gP2AAf2'
    'A/Y+AfYD9gf2AALAHxZ6z5OUEf4b/+wAEAEcA4AAEAAAAwAAIAAAGgAAIAABYB7DNhYTlBH+GAhA'
    'AQAAOAAAAQAAMAACAAAAoAACACwedbHLQ5QR/jAAAAgADgAEAAwAAAgAZAAEALAeLcaQA5QR/jAA'
    'ACAAcAAgAGAAQADwAEAACx3rNAADlBH+MAAgAABwACAAYABAASAAIAWAHaw+UAOUEf4wACAAAHAA'
    'IABgAEAA8ABAAB1x0AAAII/zAAgAcAAAgAwAgGGAIAAdQlnAACCP8wAgBwAgBgAAQN8AMCDgtfk'
)


def build_datnx(items, *, version=datnx.VERSION, marker=datnx.MARKER, extra_index=b''):
    """Build a synthetic .DATNX archive from [(stored_bytes, decoded_size, flags)]."""
    body = bytearray()
    records = bytearray()
    hashes = bytearray()
    for i, (stored_bytes, decoded_size, flags) in enumerate(items):
        off = datnx.HEADER_SIZE + len(body) if stored_bytes else 0
        body.extend(stored_bytes)
        records.extend(struct.pack('<QIIII', off, marker, len(stored_bytes), decoded_size, flags))
        hashes.extend(struct.pack('<I', 0x811c9dc5 ^ i))
    index_offset = datnx.HEADER_SIZE + len(body)
    index = struct.pack('<iI', version, len(items)) + bytes(records) + bytes(hashes) + extra_index
    header = struct.pack('<QQ', index_offset, len(index))
    return header + bytes(body) + index


class LzhamDecoder(unittest.TestCase):
    def test_decompresses_empty_shader_and_multiwindow_streams(self):
        self.assertEqual(lzham.decompress(LZHAM_EMPTY, 0), b'')
        self.assertEqual(lzham.decompress(LZHAM_VS, len(fz.VS[0] + fz.VS[1])), fz.VS[0] + fz.VS[1])
        self.assertEqual(lzham.decompress(LZHAM_40K, len(RAW_40K)), RAW_40K)

    def test_rejects_bad_header_checksum_truncation_and_size(self):
        with self.assertRaisesRegex(ValueError, 'FAILED_BAD_ZLIB_HEADER'):
            lzham.decompress(b'uncompressed bytes', 18)
        bad_adler = LZHAM_VS[:-1] + bytes([LZHAM_VS[-1] ^ 1])
        with self.assertRaisesRegex(ValueError, 'FAILED_ADLER32'):
            lzham.decompress(bad_adler, len(fz.VS[0] + fz.VS[1]))
        with self.assertRaises(ValueError):
            lzham.decompress(LZHAM_VS[:-6], len(fz.VS[0] + fz.VS[1]))
        with self.assertRaisesRegex(ValueError, 'FAILED_DEST_BUF_TOO_SMALL|FAILED_BAD_CODE'):
            lzham.decompress(LZHAM_VS, 16)
        with self.assertRaisesRegex(ValueError, 'FAILED_DEST_BUF_TOO_SMALL|FAILED_BAD_CODE'):
            lzham.decompress(LZHAM_40K, 16)
        with self.assertRaisesRegex(ValueError, 'expected'):
            lzham.decompress(LZHAM_VS, len(fz.VS[0] + fz.VS[1]) + 1)
        with self.assertRaises(ValueError):
            lzham.decompress(LZHAM_EMPTY, -1)
        with self.assertRaises(ValueError):
            lzham.decompress(LZHAM_EMPTY, 0, dict_size_log2=14)


class DatnxSplit(unittest.TestCase):
    def test_extracts_lzham_raw_empty_and_ignores_accidental_magic(self):
        vs_ctl, vs_code = fz.VS
        ps_ctl, ps_code = fz.PS
        cs_ctl, cs_code = compute()
        # Fake aligned headerless compute (non-zero thread group, no EXIT instruction).
        fake_ctl, fake_code = compute(None)
        accidental = (
            b'ordinary asset'
            + ss.CTL_MAGIC + b'\xff' * 12
            + bytes(0x10) + fake_ctl + fake_code
            + b'tail' + ss.CTL_MAGIC
        )
        items = [
            (LZHAM_VS, len(vs_ctl) + len(vs_code), datnx.FLAG_LZHAM),
            (ps_ctl + bytes(0x100) + ps_code, len(ps_ctl) + 0x100 + len(ps_code), datnx.FLAG_RAW),
            (LZHAM_EMPTY, 0, datnx.FLAG_LZHAM),
            (b'', 0, datnx.FLAG_RAW),
            (accidental, len(accidental), datnx.FLAG_RAW),
            (cs_ctl + cs_code, len(cs_ctl) + len(cs_code), datnx.FLAG_RAW),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'HARRY2.DATNX'
            path.write_bytes(build_datnx(items))
            jobs, taken = ss.datnx_jobs([(str(path), 'harry2_dll/HARRY2.DATNX')], parts=2)
            self.assertEqual(taken, {str(path)})
            self.assertGreaterEqual(len(jobs), 1)
            keys = {}
            for job in jobs:
                rel, found, pairs, extra = ss.scan_file(job)
                self.assertEqual((rel, pairs, extra), ('harry2_dll/HARRY2.DATNX', set(), {}))
                keys.update(found)
            self.assertEqual(
                set(keys),
                {ss.skey(vs_ctl, vs_code), ss.skey(ps_ctl, ps_code), ss.skey(cs_ctl, cs_code)},
            )
            self.assertEqual(keys[ss.skey(vs_ctl, vs_code)][0], '/harry2_dll/HARRY2.DATNX#0#RAW@0x0')

    def test_empty_archive_is_consumed_without_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'EMPTY.DATNX'
            path.write_bytes(build_datnx([]))
            jobs, taken = ss.datnx_jobs([(str(path), 'EMPTY.DATNX')])
            self.assertEqual(taken, {str(path)})
            self.assertEqual(jobs, [])

    def test_unrecognized_data_is_left_for_other_readers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'OTHER.DATNX'
            path.write_bytes(b'not a DATNX archive at all' * 4)
            self.assertIsNone(datnx.entries(str(path)))
            jobs, taken = ss.datnx_jobs([(str(path), path.name)])
            self.assertEqual((jobs, taken), ([], set()))

    def test_malformed_index_and_entries_report_unreadable(self):
        vs_raw = fz.VS[0] + fz.VS[1]
        base = build_datnx([(LZHAM_VS, len(vs_raw), datnx.FLAG_LZHAM)])
        idx_off, _ = struct.unpack_from('<QQ', base, 0)
        cases = [
            ('truncated index', base[:idx_off + 12], 'exceeds'),
            ('extra index bytes', build_datnx([(vs_raw, len(vs_raw), datnx.FLAG_RAW)], extra_index=b'\0\0\0\0'), 'disagrees'),
            ('bad marker', build_datnx([(vs_raw, len(vs_raw), datnx.FLAG_RAW)], marker=0xdeadbeef), 'marker'),
            ('unknown flags', build_datnx([(vs_raw, len(vs_raw), 0x01010101)]), 'unsupported compression flags'),
            ('raw size mismatch', build_datnx([(vs_raw, len(vs_raw) + 1, datnx.FLAG_RAW)]), 'raw entry'),
        ]
        for name, data, reason in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
                path = Path(tmp) / 'BAD.DATNX'
                path.write_bytes(data)
                jobs, taken = ss.datnx_jobs([(str(path), path.name)])
                self.assertEqual(taken, {str(path)})
                self.assertEqual(len(jobs), 1)
                rel, keys, _, extra = ss.scan_file(jobs[0])
                self.assertEqual((rel, keys, extra[0]), (path.name, {}, 'unreadable'))
                self.assertIn(reason, extra[1])

    def test_corrupt_lzham_member_reports_unreadable(self):
        bad = LZHAM_VS[:-1] + bytes([LZHAM_VS[-1] ^ 0xff])
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            path = Path(tmp) / 'CORRUPT.DATNX'
            path.write_bytes(build_datnx([(bad, len(fz.VS[0] + fz.VS[1]), datnx.FLAG_LZHAM)]))
            jobs, taken = ss.datnx_jobs([(str(path), path.name)])
            self.assertEqual(taken, {str(path)})
            rel, keys, _, extra = ss.scan_file(jobs[0])
            self.assertEqual((rel, keys, extra[0]), (path.name, {}, 'unreadable'))
            self.assertIn('FAILED_ADLER32', extra[1])

    def test_entry_overlapping_header_or_index_is_rejected(self):
        raw = bytearray(build_datnx([(b'abcd', 4, datnx.FLAG_RAW)]))
        idx_off, _ = struct.unpack_from('<QQ', raw, 0)
        # Overlap header (offset 8)
        bad_hdr = bytearray(raw)
        struct.pack_into('<Q', bad_hdr, idx_off + 8, 8)
        # Overlap index (offset idx_off)
        bad_idx = bytearray(raw)
        struct.pack_into('<Q', bad_idx, idx_off + 8, idx_off)
        for label, blob, msg in (('header', bad_hdr, 'overlaps archive header'), ('index', bad_idx, 'overlaps DATNX index')):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'OV.DATNX'
                path.write_bytes(blob)
                with self.assertRaisesRegex(ValueError, msg):
                    datnx.entries(str(path))

    def test_ttdat_programs_strict_vs_probe_mode(self):
        fake_ctl, fake_code = compute(None)
        with self.assertRaises(SystemExit):
            ss.ttdat_programs(b'junk' + ss.CTL_MAGIC, 'strict')
        self.assertEqual(ss.ttdat_programs(b'junk' + ss.CTL_MAGIC, 'probe', strict=False), [])
        self.assertEqual(ss.ttdat_programs(fake_ctl + fake_code, 'probe', strict=False), [])

    def test_shader_split_files_tracks_datnx_and_lzham_sources(self):
        repo = Path(__file__).resolve().parents[3]
        names = {p.relative_to(repo).as_posix() for p in tool_inputs.shader_split_files(repo)}
        self.assertIn('dm/gfx/tools/datnx.py', names)
        self.assertIn('dm/gfx/tools/lzham.py', names)
        self.assertIn('dm/gfx/tools/lzham_api.cpp', names)
        self.assertIn('dm/third_party/lzham/lzhamdecomp/lzham_lzdecomp.cpp', names)


if __name__ == '__main__':
    unittest.main()
