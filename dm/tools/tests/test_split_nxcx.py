"""The chunked large-file scan preserves the whole-file reader's shader results for NXCX, RMDP and other stored archives."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_unity_text_glslc import glslc_output, ss   # noqa: E402


class StoredArchiveSplit(unittest.TestCase):
    def test_glslc_magic_split_across_chunks(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'textures.mrg'
            with path.open('wb') as f:
                f.write(b'NXCX' + bytes(12))
                f.seek((16 << 20) - 2)
                f.write(glslc_output())
            args = (str(path), path.name)
            with patch.object(ss._blob, 'scan_generic_hits', wraps=ss._blob.scan_generic_hits) as chunked:
                actual = ss.scan_file_in(args)
                chunked.assert_called_once()
            with patch.object(ss._blob, 'GENERIC_READ_MAX', 1 << 30):
                expected = ss.scan_file_in(args)
            self.assertEqual(actual, expected)
            self.assertEqual(len(actual[1]), 1)

    def test_rmdp_uses_general_chunked_scan_above_threshold(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'data.rmdp'
            path.write_bytes(bytes(8192) + glslc_output())
            args = (str(path), path.name)
            expected = ss.scan_file_in(args)
            with patch.object(ss._blob, 'GENERIC_READ_MAX', 4096), patch.object(ss._blob, 'SCAN_CHUNK', 4096), patch.object(ss._blob, 'scan_generic_hits', wraps=ss._blob.scan_generic_hits) as chunked:
                actual = ss.scan_file_in(args)
                chunked.assert_called_once()
            self.assertEqual(actual, expected)
            self.assertEqual(len(expected[1]), 1)

    def test_nxcx_with_other_embedded_signatures_stays_in_chunked_scan(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'textures.mrg'
            path.write_bytes(b'NXCX' + bytes(8192) + b'BNSH\0\0\0\0' + bytes(64))
            args = (str(path), path.name)
            with patch.object(ss._blob, 'GENERIC_READ_MAX', 4096), patch.object(ss._blob, 'SCAN_CHUNK', 4096), patch.object(ss._blob, 'scan_generic_hits', wraps=ss._blob.scan_generic_hits) as chunked:
                actual = ss.scan_file_in(args)
                chunked.assert_called_once()
            self.assertEqual(actual, ('textures.mrg', {}, set(), {}))
