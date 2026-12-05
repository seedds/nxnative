"""NSP script: a game folder on an exFAT / FAT external drive. macOS writes an AppleDouble `._<name>` beside every file there: scan_nsps must not read one as a game file, and rmtree
must treat an entry that vanished between the listing and its unlink (the `._x` that goes with `x`) as removed, and the shader steps' small files leave the drive. No game files or keys needed."""
import errno
import importlib.util
import os
from pathlib import Path
import re
import shutil
import struct
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('build_ipa_from_nsp', REPO / 'scripts/build_ipa_from_nsp.py')
if spec is None or spec.loader is None: raise ImportError('scripts/build_ipa_from_nsp.py')
nsp = importlib.util.module_from_spec(spec); spec.loader.exec_module(nsp)

APP = 0x010020D01AD24000


def pfs0(path, names):   # a PFS0 holding empty files with these names
    strs = b''.join(n.encode() + b'\0' for n in names); ent, o = b'', 0
    for n in names: ent += struct.pack('<QQII', 0, 0, o, 0); o += len(n) + 1
    path.write_bytes(b'PFS0' + struct.pack('<III', len(names), len(strs), 0) + ent + strs)

def meta(tid, ver=0):   # the name of a stand-in meta NCA that says what the package's content meta says: fake_contents reads it back
    kind = 'Application' if tid & 0xFFF == 0 else 'Patch' if tid & 0xFFF == 0x800 else 'AddOnContent'
    return f'{kind}-{tid:016x}-{ver}.cnmt.nca'


def fake_contents(paths):   # stands in for package_reader's contents (nx_extract --contents): the content metas its stand-in meta NCAs name
    return {p: [(k, int(t, 16), int(v)) for k, t, v in re.findall(r'(\w+)-([0-9a-f]{16})-(\d+)\.cnmt\.nca', p.read_bytes().decode('latin-1'))] for p in paths}



class ExternalDrive(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)
        cm = mock.patch.object(nsp, 'say', lambda m: None); cm.__enter__(); self.addCleanup(cm.__exit__, None, None, None)

    def test_scan_skips_appledouble(self):
        base = self.tmp / f'Game [{APP:016X}][v0].nsp'; pfs0(base, [meta(APP)])
        upd = self.tmp / f'Update [{APP | 0x800:016X}].nsp'; pfs0(upd, [meta(APP | 0x800, 65536)])
        for p in (base, upd): (self.tmp / ('._' + p.name)).write_bytes(b'\0\x05\x16\x07' + b'\0' * 4092)   # what macOS writes: 4 KB, no PFS0
        for ext in ('xci', 'nsz', 'xcz'): (self.tmp / f'._Other [{APP | 0x800:016X}].{ext}').write_bytes(b'\0' * 4096)
        app, fam = nsp.scan_nsps(self.tmp, fake_contents)   # with the `._` copies this raised (more than one game) or listed them as updates
        self.assertEqual(app, APP)
        self.assertEqual(fam['base'], base)
        self.assertEqual([p for _, p in fam['updates']], [upd])
        self.assertEqual(fam['dlc'], [])   # with the `._` copies the untagged update was counted more than once

    def test_rmtree_tolerates_partner_vanishing(self):
        d = self.tmp / 'tree'; (d / 'sub').mkdir(parents=True)
        for n in ('a', '._a', 'sub/b', 'sub/._b'): (d / n).write_bytes(b'x')
        real = os.unlink

        def unlink(path, *a, **kw):   # deleting `x` takes `._x` with it (and the other way round), as on an exFAT volume
            real(path, *a, **kw)
            head, name = os.path.split(path); partner = os.path.join(head, name[2:] if name.startswith('._') else '._' + name)   # a bare name under dir_fd, a full path otherwise
            try: real(partner, *a, **kw)
            except FileNotFoundError: pass
        with mock.patch('os.unlink', unlink), mock.patch('os.remove', unlink):
            nsp.rmtree(d)
        self.assertFalse(d.exists())

    def test_rmtree_reports_other_errors(self):
        d = self.tmp / 'tree'; d.mkdir(); (d / 'a').write_bytes(b'x')
        def unlink(path, *a, **kw): raise PermissionError(errno.EACCES, 'denied', str(path))
        with mock.patch('os.unlink', unlink), mock.patch('os.remove', unlink):
            with self.assertRaises(PermissionError): nsp.rmtree(d)
        self.assertTrue(d.exists())

    MOUNT = ('/dev/disk3s1s1 on / (apfs, sealed, local, read-only, journaled)\n'
             '/dev/disk3s5 on /System/Volumes/Data (apfs, local, journaled, nobrowse, protect, root data)\n'
             '/dev/disk6s1 on /Volumes/SSD (exfat, local, nodev, nosuid, noowners, noatime, fskit)\n'
             '/dev/disk7s1 on /Volumes/SSD 2 (apfs, local, nodev, nosuid, journaled, noowners)\n'
             '/dev/disk8s1 on /Volumes/USB (msdos, local, nodev, nosuid, noowners, fskit)\n'
             '/dev/disk9s1 on /Volumes/Games (2) (exfat, local, nodev, nosuid, noowners, fskit)\n')

    def fs_of(self, path):
        with mock.patch.object(nsp.subprocess, 'run', return_value=mock.Mock(stdout=self.MOUNT)), mock.patch.object(nsp.os.path, 'realpath', str):
            return nsp.volume_fs(path)

    def test_volume_fs_takes_the_longest_mount_point(self):   # a volume whose name starts with another's is not that one; a name may hold " ("
        for path, fs in (('/Volumes/SSD/Game/0100_build/tmp', 'exfat'), ('/Volumes/SSD', 'exfat'), ('/Volumes/SSD 2/Game/tmp', 'apfs'),
                         ('/Volumes/SSDX/tmp', 'apfs'), ('/Volumes/USB/x', 'msdos'), ('/Volumes/Games (2)/x/tmp', 'exfat'), ('/Users/me/Games/tmp', 'apfs')):
            with self.subTest(path=path): self.assertEqual(self.fs_of(path), fs)
        with mock.patch.object(nsp.subprocess, 'run', side_effect=OSError('no mount')): self.assertEqual(nsp.volume_fs('/Volumes/SSD/x'), '')

    def test_scratch_leaves_an_exfat_drive(self):   # the shader steps' small files go to a folder of this run's in the system's temporary folder, removed at the end
        sys_tmp = self.tmp / 'T'; sys_tmp.mkdir(); tmp = self.tmp / '0100_build/tmp'
        with mock.patch.object(nsp.tempfile, 'gettempdir', return_value=str(sys_tmp)), mock.patch.object(nsp, 'say') as say, \
             mock.patch.object(nsp, 'free_gb', return_value=100.0):
            with mock.patch.object(nsp, 'volume_fs', return_value='apfs'):
                self.assertNotIn('WORK', nsp.scratch_environ(tmp, {}))
            with mock.patch.object(nsp, 'volume_fs', return_value='exfat'):
                self.assertEqual(nsp.scratch_environ(tmp, {'WORK': '/elsewhere'}), {'WORK': '/elsewhere'})   # the caller's WORK wins
                env = nsp.scratch_environ(tmp, {})
                self.assertEqual(env['WORK'], str(sys_tmp))
                with nsp.scratch_work(tmp, '0100', env) as own:
                    self.assertEqual(own.parent, sys_tmp.resolve()); self.assertTrue(own.is_dir())
                self.assertFalse(own.exists())
                with mock.patch.object(nsp, 'free_gb', return_value=1.0):   # too little room there: tmp/ stays, and the build says why
                    self.assertNotIn('WORK', nsp.scratch_environ(tmp, {}))
                    self.assertIn('less than', say.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
