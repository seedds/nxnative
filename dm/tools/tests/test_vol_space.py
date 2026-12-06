"""vol_space: 64-bit unallocated space via Darwin's statfs64 (avoiding 32-bit statvfs wrap on large SMB shares), APFS purgeable space via CoreFoundation
(important_bytes), free_bytes asking the nearest existing folder, and statfs64 file system type detection. No game files needed (temporary files only)."""
from pathlib import Path
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import vol_space


class FreeBytes(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)

    def raw_du(self, free): return mock.patch.object(vol_space.shutil, 'disk_usage', lambda p: types.SimpleNamespace(free=free))

    def test_purgeable_space_counts(self):   # 18.8 GiB unallocated, 68 GiB for important usage: the build may write 68
        with mock.patch.object(vol_space, 'raw_free_bytes', return_value=18 << 30), mock.patch.object(vol_space, 'important_bytes', return_value=68 << 30):
            self.assertEqual(vol_space.free_bytes(self.tmp), 68 << 30)

    def test_never_less_than_raw_free_bytes(self):
        with mock.patch.object(vol_space, 'raw_free_bytes', return_value=20 << 30), mock.patch.object(vol_space, 'important_bytes', return_value=5 << 30):
            self.assertEqual(vol_space.free_bytes(self.tmp), 20 << 30)

    def test_smb_uses_64bit_statfs_even_when_important_usage_is_zero(self):   # >4 TiB with 1 KiB blocks wraps 32-bit statvfs; statfs64 keeps the full 64-bit count
        fs = vol_space.Statfs64(f_bsize=1024, f_bavail=12_893_618_600)
        with mock.patch.object(vol_space, '_statfs', return_value=fs), mock.patch.object(vol_space, 'important_bytes', return_value=0), \
                mock.patch.object(vol_space.shutil, 'disk_usage') as disk_usage:
            self.assertEqual(vol_space.raw_free_bytes(self.tmp), 12_893_618_600 * 1024)
            self.assertEqual(vol_space.free_bytes(self.tmp), 12_893_618_600 * 1024)
            disk_usage.assert_not_called()

    def test_zero_statfs_free_does_not_use_wrapped_statvfs(self):
        fs = vol_space.Statfs64(f_bsize=1024, f_bavail=0)
        with self.raw_du(8 << 30), mock.patch.object(vol_space, '_statfs', return_value=fs), mock.patch.object(vol_space, 'important_bytes', return_value=0):
            self.assertEqual(vol_space.raw_free_bytes(self.tmp), 0)
            self.assertEqual(vol_space.free_bytes(self.tmp), 0)

    def test_statvfs_without_statfs_or_important_capacity(self):
        with self.raw_du(7 << 30), mock.patch.object(vol_space, '_statfs', return_value=None), mock.patch.object(vol_space, 'important_bytes', return_value=None):
            self.assertEqual(vol_space.raw_free_bytes(self.tmp), 7 << 30)
            self.assertEqual(vol_space.free_bytes(self.tmp), 7 << 30)

    def test_missing_path_asks_its_existing_parent(self):
        asked_raw, asked_imp = [], []
        with mock.patch.object(vol_space, 'raw_free_bytes', side_effect=lambda p: asked_raw.append(p) or 1), \
                mock.patch.object(vol_space, 'important_bytes', side_effect=lambda p: asked_imp.append(p) or 2):
            self.assertEqual(vol_space.free_bytes(self.tmp / 'a/b/c'), 2)
        self.assertEqual(asked_raw, [self.tmp])
        self.assertEqual(asked_imp, [self.tmp])

    def test_no_capacity_off_macos(self):
        with mock.patch.object(vol_space.sys, 'platform', 'linux'), self.raw_du(7 << 30):
            vol_space._cf.cache_clear(); self.addCleanup(vol_space._cf.cache_clear)
            self.assertIsNone(vol_space.important_bytes(self.tmp))
            self.assertEqual(vol_space.raw_free_bytes(self.tmp), 7 << 30)

    @unittest.skipUnless(sys.platform == 'darwin', 'the capacity for important usage is a macOS figure')
    def test_macos_reports_the_capacity(self):   # the real query: a figure for a folder and for a file, none for a path that does not exist
        (self.tmp / 'f').write_bytes(b'x')
        for p in (self.tmp, self.tmp / 'f'):
            self.assertGreater(vol_space.important_bytes(p) or 0, 0)
            self.assertGreater(vol_space.raw_free_bytes(p), 0)
        self.assertIsNone(vol_space.important_bytes(self.tmp / 'missing'))
        with self.assertRaises(FileNotFoundError): vol_space.raw_free_bytes(self.tmp / 'missing')
        du_free = shutil.disk_usage(self.tmp).free
        self.assertAlmostEqual(vol_space.raw_free_bytes(self.tmp), du_free, delta=1 << 30)
        self.assertGreaterEqual(vol_space.free_bytes(self.tmp), du_free - (1 << 30))   # the volume may change between the two reads

    def test_fs_type_walks_to_existing_parent_and_handles_non_darwin(self):
        asked = []
        with mock.patch.object(vol_space, 'statfs_type', side_effect=lambda p: asked.append(p) or b'exfat'):
            self.assertEqual(vol_space.fs_type(self.tmp / 'a/b/c'), 'exfat')
        self.assertEqual(asked, [self.tmp])
        with mock.patch.object(vol_space.sys, 'platform', 'linux'):
            self.assertEqual(vol_space.statfs_type(self.tmp), b'')
            self.assertEqual(vol_space.fs_type(self.tmp), '')

    @unittest.skipUnless(sys.platform == 'darwin', 'statfs64 is a macOS call')
    def test_macos_reports_fs_type(self):
        self.assertEqual(vol_space.statfs_type(self.tmp / 'missing'), b'')
        self.assertTrue(vol_space.statfs_type(self.tmp))
        self.assertEqual(vol_space.fs_type(self.tmp / 'missing/nested'), vol_space.statfs_type(self.tmp).decode('ascii'))


if __name__ == '__main__':
    unittest.main()
