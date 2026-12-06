"""Build capacity uses the nearest existing folder and includes purgeable APFS space."""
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

    def raw(self, free): return mock.patch.object(vol_space.shutil, 'disk_usage', lambda p: types.SimpleNamespace(free=free))

    def test_purgeable_space_counts(self):   # 18.8 GiB unallocated, 68 GiB for important usage: the build may write 68
        with mock.patch.object(vol_space, 'raw_free_bytes', return_value=18 << 30), mock.patch.object(vol_space, 'important_bytes', return_value=68 << 30):
            self.assertEqual(vol_space.free_bytes(self.tmp), 68 << 30)

    def test_smb_uses_normal_capacity_even_when_important_usage_is_zero(self):
        def capacity(path, key):
            return 12 << 40 if key == 'kCFURLVolumeAvailableCapacityKey' else 0

        with mock.patch.object(vol_space, '_capacity', side_effect=capacity), mock.patch.object(vol_space.shutil, 'disk_usage') as disk_usage:
            self.assertEqual(vol_space.raw_free_bytes(self.tmp), 12 << 40)
            self.assertEqual(vol_space.free_bytes(self.tmp), 12 << 40)
            disk_usage.assert_not_called()

    def test_zero_normal_capacity_does_not_use_wrapped_statvfs(self):
        with self.raw(8 << 30), mock.patch.object(vol_space, '_capacity', return_value=0):
            self.assertEqual(vol_space.free_bytes(self.tmp), 0)

    def test_statvfs_without_the_capacity(self):
        with self.raw(7 << 30), mock.patch.object(vol_space, '_capacity', return_value=None):
            self.assertEqual(vol_space.free_bytes(self.tmp), 7 << 30)

    def test_missing_path_asks_its_existing_parent(self):
        asked = []
        with mock.patch.object(vol_space, 'raw_free_bytes', return_value=1), mock.patch.object(vol_space, 'important_bytes', lambda p: asked.append(p) or 2):
            self.assertEqual(vol_space.free_bytes(self.tmp / 'a/b/c'), 2)
        self.assertEqual(asked, [self.tmp])

    def test_no_capacity_off_macos(self):
        with mock.patch.object(vol_space.sys, 'platform', 'linux'), self.raw(7 << 30):
            vol_space._cf.cache_clear(); self.addCleanup(vol_space._cf.cache_clear)
            self.assertIsNone(vol_space.important_bytes(self.tmp))
            self.assertEqual(vol_space.raw_free_bytes(self.tmp), 7 << 30)

    @unittest.skipUnless(sys.platform == 'darwin', 'the capacity for important usage is a macOS figure')
    def test_macos_reports_the_capacity(self):   # the real query: a figure for a folder and for a file, none for a path that does not exist
        (self.tmp / 'f').write_bytes(b'x')
        for p in (self.tmp, self.tmp / 'f'): self.assertGreater(vol_space.important_bytes(p) or 0, 0)
        self.assertIsNone(vol_space.important_bytes(self.tmp / 'missing'))
        self.assertGreaterEqual(vol_space.free_bytes(self.tmp), shutil.disk_usage(self.tmp).free - (1 << 30))   # the volume may change between the two reads


if __name__ == '__main__':
    unittest.main()
