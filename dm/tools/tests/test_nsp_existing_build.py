"""An existing NSP-script build folder can be the game's input after its package or NUP is gone."""
import importlib.util
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/games'))
sys.path.insert(0, str(REPO / 'dm/tools'))
import profile_guess  # noqa: E402
import romfs_image  # noqa: E402

spec = importlib.util.spec_from_file_location('build_ipa_from_nsp', REPO / 'scripts/build_ipa_from_nsp.py')
if spec is None or spec.loader is None: raise ImportError('scripts/build_ipa_from_nsp.py')
nsp = importlib.util.module_from_spec(spec); spec.loader.exec_module(nsp)
nsp.__dict__.update(pg=profile_guess)

TID = 0x04003F40232DE000
VER = 196608


def npdm(tid):
    data = bytearray(0x100)
    data[:4] = b'META'
    struct.pack_into('<II', data, 0x70, 0x80, 0x20)
    data[0x80:0x84] = b'ACI0'
    struct.pack_into('<Q', data, 0x90, tid)
    return bytes(data)


def extracted(root, version=VER, tid=TID):
    out = root / f'extract/v{version}'
    (out / 'ExeFS').mkdir(parents=True)
    (out / 'ExeFS/main').write_bytes(b'main')
    (out / 'ExeFS/main.npdm').write_bytes(npdm(tid))
    source = root / f'romfs-{version}'; source.mkdir(exist_ok=True)
    (source / 'marker').write_bytes(b'x')
    romfs_image.pack(source, out / 'RomFS.img')
    return out


class ExistingBuild(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve(); self.addCleanup(shutil.rmtree, self.tmp)
        self.build = self.tmp / f'{TID:016X}_build'
        self.game = extracted(self.build)

    def test_detects_and_scans_the_extracted_versions(self):
        self.assertTrue(nsp.existing_build_folder(self.build))
        app, fam = nsp.scan_existing_build(self.build)
        self.assertEqual(app, TID)
        self.assertTrue(fam['extracted'])
        self.assertEqual(nsp.nsp_versions(fam), {f'v{VER}': self.game})

    def test_selects_the_requested_version_without_copying_it(self):
        older = extracted(self.build, VER - 65536)
        app, fam = nsp.scan_existing_build(self.build)
        have = nsp.nsp_versions(fam)
        picks = nsp.pick_nsps(fam, have, [f'v{VER - 65536}', f'v{VER}'])
        self.assertEqual(picks[f'v{VER - 65536}'], (None, older))
        self.assertEqual(picks[f'v{VER}'], (None, self.game))

    def test_uses_the_profile_name_when_the_extraction_has_no_control_name(self):
        self.assertEqual(nsp.extracted_app_name('', '', self.game, self.game, 'Profile Game'), 'Profile Game')
        self.assertEqual(nsp.extracted_app_name('Command Line', '', self.game, self.game, 'Profile Game'), 'Command Line')

    def test_rejects_an_invalid_or_mixed_build_folder(self):
        (self.game / 'RomFS.img').write_bytes(b'not an image')
        self.assertFalse(nsp.existing_build_folder(self.build))
        with self.assertRaisesRegex(nsp.BuildError, 'valid RomFS.img'):
            nsp.scan_existing_build(self.build)
        shutil.rmtree(self.build / 'extract')
        extracted(self.build, VER, TID)
        extracted(self.build, VER + 1, TID + 0x1000)
        with self.assertRaisesRegex(nsp.BuildError, 'different title IDs'):
            nsp.scan_existing_build(self.build)

    def test_refuses_a_different_work_folder(self):
        args = nsp.parse_args([str(self.build), '--platform', 'mac', '--work-dir', str(self.tmp / 'other')])
        with mock.patch.object(nsp, 'find_repo', return_value=REPO), self.assertRaisesRegex(nsp.BuildError, 'is already the work folder'):
            nsp.main(args)

    def test_main_asks_for_no_keys_and_skips_extraction(self):
        args = nsp.parse_args([str(self.build), '--platform', 'mac'])
        stopped = RuntimeError('stop after input validation')
        with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'apple_silicon', return_value=True), \
             mock.patch.object(nsp, 'check_prereqs', side_effect=stopped), mock.patch.object(nsp, 'ask', side_effect=AssertionError('asked')), \
             mock.patch.object(nsp, 'extract', side_effect=AssertionError('extracted NSP')), \
             mock.patch.object(nsp, 'extract_nup', side_effect=AssertionError('extracted NUP')), \
             mock.patch.object(nsp, 'extract_dump', side_effect=AssertionError('packed dump')):
            with self.assertRaisesRegex(RuntimeError, 'stop after input validation'):
                nsp.main(args)


if __name__ == '__main__':
    unittest.main()
