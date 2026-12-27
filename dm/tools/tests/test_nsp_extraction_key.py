"""NSP script: what nx_extract wrote for a version, its program (extract: ExeFS/ and RomFS.img) and its offline HTML pages (extract_html), is extracted again when nx_extract,
the packages (name, size, time) or the options change, and reused otherwise (extraction_key). Both were reused for as long as they existed, so pages an older nx_extract had read
wrongly stayed in every later build (Super Smash Bros. Ultimate 13.0.5's How to Play page, PR #1545), and so did an image packed with --allow-damaged. No game files, keys, .NET or
Xcode needed: nx_extract is a stand-in that writes one page, or an ExeFS main and an image. The image is reused for its key and a valid index, whatever it holds: the profile's
RomFS marker was checked too, but that is the registered profile's, so another edition's files (Persona 5 Royal's Asian title: CPK/ALL_ASIA.CPK, no CPK/ALL_USEU.CPK) were
extracted again on every build."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import romfs_image  # noqa: E402
from test_nsp_nup import npdm, write_nup  # noqa: E402
spec = importlib.util.spec_from_file_location('build_ipa_from_nsp', REPO / 'scripts/build_ipa_from_nsp.py')
if spec is None or spec.loader is None: raise ImportError('scripts/build_ipa_from_nsp.py')
nsp = importlib.util.module_from_spec(spec); spec.loader.exec_module(nsp)
APP = 0x0100AAAA00000000
VER = 65536


class Inputs(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)
        self.repo = self.tmp / 'repo'; (self.repo / 'dm/tools/nx_extract').mkdir(parents=True)
        (self.repo / 'dm/tools/nx_extract/Program.cs').write_text('// reads a patch alone\n')
        (self.repo / 'dm/tools/nx_extract/nx_extract.csproj').write_text('<Project/>\n')
        self.base, self.upd = self.tmp / 'base.nsp', self.tmp / 'update.nsp'
        self.base.write_bytes(b'b' * 10); self.upd.write_bytes(b'u' * 20)
        self.ex = self.tmp / 'extract'; self.ex.mkdir()
        self.dst = self.ex / 'v65536'
        self.runs = []
        def run(cmd, log, **kw):   # nx_extract: what it writes names the run that wrote it
            self.runs.append([str(c) for c in cmd]); out, n = Path(cmd[4]), len(self.runs)
            if cmd[5] == '--html': (out / 'html0').mkdir(); (out / 'html0/page.html').write_text(f'run {n}')
            else:   # another edition's RomFS: none of a registered profile's files
                (out / 'ExeFS').mkdir(parents=True); (out / 'ExeFS/main').write_text(f'run {n}')
                rom = self.tmp / f'romfs{n}'; (rom / 'CPK').mkdir(parents=True); (rom / 'CPK/ALL_ASIA.CPK').write_text(f'run {n}')
                romfs_image.pack(rom, out / 'RomFS.img')
        for cm in (mock.patch.object(nsp, 'run', run), mock.patch.object(nsp, 'PROGRAM_INDEX', 0), mock.patch.object(nsp, 'ALLOW_DAMAGED', False),
                   mock.patch.object(nsp, 'say', lambda *a, **k: None)):
            cm.__enter__(); self.addCleanup(cm.__exit__, None, None, None)

    def program(self, upd=True):
        d = nsp.extract(self.tmp / 'nx_extract', self.tmp / 'prod.keys', self.ex, self.dst.name, self.base, self.upd if upd else None, self.tmp, APP, self.repo)
        return (nsp.rfs.source(d) / 'CPK/ALL_ASIA.CPK').read_text()

    def pages(self, upd=True):
        self.dst.mkdir(exist_ok=True)
        nsp.extract_html(self.tmp / 'nx_extract', self.tmp / 'prod.keys', self.dst, self.base, self.upd if upd else None, self.tmp, APP, self.repo)
        return (self.dst / 'html/html0/page.html').read_text()

    def change_nx_extract(self, text):
        (self.repo / 'dm/tools/nx_extract/Program.cs').write_text(text)


class Pages(Inputs):
    def test_the_same_inputs_reuse_the_pages(self):
        self.assertEqual(self.pages(), 'run 1')
        self.assertEqual(self.pages(), 'run 1')
        self.assertEqual(len(self.runs), 1)
        self.assertEqual(self.runs[0][3:6], [str(self.upd), str(self.dst / 'html.partial'), '--html'])

    def test_a_changed_nx_extract_reads_them_again(self):
        self.assertEqual(self.pages(), 'run 1')
        self.change_nx_extract('// reads a patch over the base game\'s\n')
        self.assertEqual(self.pages(), 'run 2')
        self.assertEqual(self.pages(), 'run 2')

    def test_pages_from_a_build_before_the_key_are_read_again_once(self):
        (self.dst / 'html/html0').mkdir(parents=True); (self.dst / 'html/html0/page.html').write_text('an older build, 1,641 files short')
        self.assertEqual(self.pages(), 'run 1')
        self.assertEqual(self.pages(), 'run 1')

    def test_another_package_or_option_reads_them_again(self):
        self.assertEqual(self.pages(), 'run 1')
        self.upd.write_bytes(b'u' * 21)                       # another update file
        self.assertEqual(self.pages(), 'run 2')
        self.assertEqual(self.pages(upd=False), 'run 3')      # the base game alone
        with mock.patch.object(nsp, 'ALLOW_DAMAGED', True): self.assertEqual(self.pages(upd=False), 'run 4')
        self.assertEqual(self.pages(upd=False), 'run 5')      # and back

    def test_a_good_copy_of_the_same_size_reads_them_again(self):
        self.assertEqual(self.pages(), 'run 1')
        st = self.upd.stat(); os.utime(self.upd, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))   # the same name and size, copied in later
        self.assertEqual(self.pages(), 'run 2')

    def test_a_failed_extraction_leaves_no_key(self):
        self.assertEqual(self.pages(), 'run 1')
        self.change_nx_extract('// another\n')
        def fail(cmd, log, **kw): raise nsp.BuildError('nx_extract exit code 4')
        with mock.patch.object(nsp, 'run', fail), self.assertRaises(nsp.BuildError): self.pages()
        self.assertFalse((self.dst / 'html.key').exists())
        self.assertEqual(self.pages(), 'run 2')               # the old pages are not taken for this nx_extract's


class Program(Inputs):
    def test_the_same_inputs_reuse_the_image(self):
        self.assertEqual(self.program(), 'run 1')
        self.assertEqual(self.program(), 'run 1')
        self.assertEqual(self.runs[0][3:6], [str(self.upd), str(self.ex / 'v65536.partial'), '--romfs-image'])

    def test_a_changed_nx_extract_extracts_again_and_drops_the_pages(self):
        self.assertEqual(self.program(), 'run 1'); self.assertEqual(self.pages(), 'run 2')
        self.change_nx_extract('// reads a cartridge dump\'s base NCAs only\n')
        self.assertEqual(self.program(), 'run 3')
        self.assertFalse((self.dst / 'html').exists())        # the old folder went whole: the pages are read with this nx_extract too
        self.assertEqual(self.pages(), 'run 4')
        self.assertEqual(self.program(), 'run 3'); self.assertEqual(self.pages(), 'run 4')

    def test_an_image_from_a_build_before_the_key_is_extracted_again_once(self):
        (self.dst / 'ExeFS').mkdir(parents=True); (self.dst / 'ExeFS/main').write_text('old')
        rom = self.tmp / 'old'; (rom / 'CPK').mkdir(parents=True); (rom / 'CPK/ALL_ASIA.CPK').write_text('an older nx_extract'); romfs_image.pack(rom, self.dst / 'RomFS.img')
        self.assertEqual(self.program(), 'run 1')
        self.assertEqual(self.program(), 'run 1')

    def test_an_invalid_image_under_its_key_is_extracted_again(self):
        self.assertEqual(self.program(), 'run 1')
        img = self.dst / 'RomFS.img'; img.write_bytes(img.read_bytes()[:-1])   # its index cut short
        self.assertEqual(self.program(), 'run 2')
        self.assertEqual(self.program(), 'run 2')

    def test_a_damaged_image_is_not_kept_for_a_good_copy_or_without_the_option(self):
        with mock.patch.object(nsp, 'ALLOW_DAMAGED', True): self.assertEqual(self.program(), 'run 1')
        self.assertEqual(self.program(), 'run 2')             # packed again without --allow-damaged
        st = self.upd.stat(); os.utime(self.upd, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
        self.assertEqual(self.program(), 'run 3')             # a good copy of the same name and size

    def make_dump(self, name='dump', *, tid=APP, main=b'dump main', marker='dump romfs'):
        dump = self.tmp / name
        upd = dump / f'updates/{VER}'
        (upd / 'exefs').mkdir(parents=True); (upd / 'romfs/CPK').mkdir(parents=True)
        (upd / 'exefs/main').write_bytes(main)
        (upd / 'exefs/main.npdm').write_bytes(npdm(tid))
        (upd / 'romfs/CPK/ALL_ASIA.CPK').write_text(marker)
        return dump, upd

    def make_nup(self, name='game.nup', *, tid=APP, main=b'nup main', marker=b'nup romfs'):
        path = self.tmp / name
        base_tree = {'exefs': {'main': b'base main', 'main.npdm': npdm(tid)}, 'romfs': {'CPK/ALL_ASIA.CPK': b'base romfs'}}
        upd_tree = {'exefs': {'main': main, 'main.npdm': npdm(tid)}, 'romfs': {'CPK/ALL_ASIA.CPK': marker}}
        write_nup(path, [(0, tid, 0, base_tree, b''), (1, tid + 0x800, VER, upd_tree, b'')])
        return path

    def test_standalone_dump_cli_invalidates_extract_key(self):
        self.assertEqual(self.program(), 'run 1')
        dump, _ = self.make_dump()
        r = subprocess.run([sys.executable, str(REPO / 'scripts/pack_dump.py'), str(dump), '--version', str(VER), '--work-dir', str(self.tmp)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.dst / 'extract.key').exists())
        self.assertEqual((self.dst / 'ExeFS/main').read_bytes(), b'dump main')
        self.assertEqual((nsp.rfs.source(self.dst) / 'CPK/ALL_ASIA.CPK').read_text(), 'dump romfs')
        self.assertEqual(self.program(), 'run 2')
        self.assertEqual(len(self.runs), 2)
        self.assertEqual((self.dst / 'ExeFS/main').read_text(), 'run 2')

    def test_standalone_nup_cli_invalidates_extract_key(self):
        self.assertEqual(self.program(), 'run 1')
        nup_path = self.make_nup()
        r = subprocess.run([sys.executable, str(REPO / 'scripts/pack_nup.py'), str(nup_path), '--version', str(VER), '--work-dir', str(self.tmp)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.dst / 'extract.key').exists())
        self.assertEqual((self.dst / 'ExeFS/main').read_bytes(), b'nup main')
        self.assertEqual((nsp.rfs.source(self.dst) / 'CPK/ALL_ASIA.CPK').read_text(), 'nup romfs')
        self.assertEqual(self.program(), 'run 2')
        self.assertEqual(len(self.runs), 2)
        self.assertEqual((self.dst / 'ExeFS/main').read_text(), 'run 2')

    def test_preflight_rejection_preserves_extract_key_and_outputs(self):
        self.assertEqual(self.program(), 'run 1')
        key_before = (self.dst / 'extract.key').read_text()
        _, bad_dump = self.make_dump('bad_dump', tid=APP + 0x2000)
        with self.assertRaises(nsp.pack_dump.Error):
            nsp.pack_dump.pack_version(bad_dump, APP, self.dst, say=lambda s: None)
        bad_nup = self.make_nup('bad.nup', tid=APP + 0x2000)
        with nsp.pack_nup.Game(bad_nup) as n:
            _, base, vers, _ = nsp.pack_nup.scan(n)
            with self.assertRaises(nsp.pack_nup.Error):
                nsp.pack_nup.pack_version(n, vers[VER], base, APP, self.dst, say=lambda s: None)
        self.assertEqual((self.dst / 'extract.key').read_text(), key_before)
        self.assertEqual((self.dst / 'ExeFS/main').read_text(), 'run 1')
        self.assertEqual(self.program(), 'run 1')
        self.assertEqual(len(self.runs), 1)

    def test_mid_write_failure_clears_extract_key_for_clean_retry(self):
        # Dump writer fails after updating ExeFS: extract.key must already be gone so the NSP re-extracts cleanly.
        self.assertEqual(self.program(), 'run 1')
        _, upd = self.make_dump('fail_dump')
        with mock.patch.object(nsp.pack_dump, 'pack', side_effect=nsp.pack_dump.Error('disk full')), self.assertRaises(nsp.pack_dump.Error):
            nsp.pack_dump.pack_version(upd, APP, self.dst, say=lambda s: None)
        self.assertFalse((self.dst / 'extract.key').exists())
        self.assertEqual((self.dst / 'ExeFS/main').read_bytes(), b'dump main')
        self.assertEqual(self.program(), 'run 2')
        self.assertEqual(len(self.runs), 2)
        self.assertEqual((self.dst / 'ExeFS/main').read_text(), 'run 2')

        # NUP writer fails after updating ExeFS: same clean invalidation and retry.
        nup_path = self.make_nup('fail.nup')
        with nsp.pack_nup.Game(nup_path) as n:
            _, base, vers, _ = nsp.pack_nup.scan(n)
            with mock.patch.object(nsp.pack_nup, 'pack', side_effect=nsp.pack_nup.Error('disk full')), self.assertRaises(nsp.pack_nup.Error):
                nsp.pack_nup.pack_version(n, vers[VER], base, APP, self.dst, say=lambda s: None)
        self.assertFalse((self.dst / 'extract.key').exists())
        self.assertEqual((self.dst / 'ExeFS/main').read_bytes(), b'nup main')
        self.assertEqual(self.program(), 'run 3')
        self.assertEqual(len(self.runs), 3)
        self.assertEqual((self.dst / 'ExeFS/main').read_text(), 'run 3')

    def test_a_failed_extraction_keeps_the_old_folder_and_no_key_for_it(self):
        self.assertEqual(self.program(), 'run 1')
        self.change_nx_extract('// another\n')
        def fail(cmd, log, **kw): raise nsp.BuildError('nx_extract exit code 4')
        with mock.patch.object(nsp, 'run', fail), self.assertRaises(nsp.BuildError): self.program()
        self.assertEqual((nsp.rfs.source(self.dst) / 'CPK/ALL_ASIA.CPK').read_text(), 'run 1')
        self.assertEqual(self.program(), 'run 2')


if __name__ == '__main__':
    unittest.main()
