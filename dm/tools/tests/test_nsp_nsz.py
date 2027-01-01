"""NSP script: NSZ / XCZ files in the NSP folder are listed by their content metas like NSPs (scan_nsps) and converted on demand with nsz -D into a temporary folder under the
build folder (NszDecompressor): outputs (extract, extract_html, extract_aoc, discover_sibling_programs) key on the compressed source packages so warm rebuilds skip decompression,
and temporary conversions are deleted once extraction finishes. nsz itself is stood in for (no game files, keys or nsz needed)."""
import contextlib
import importlib.util
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from typing import Any
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools'))
import romfs_image  # noqa: E402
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


class Nsz(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)
        self.base = self.tmp / 'Game [v0].nsz'; pfs0(self.base, [meta(APP), 'a.ncz'])
        self.upd = self.tmp / 'Game [v65536].nsz'; pfs0(self.upd, [meta(APP | 0x800, 65536), 'b.ncz'])
        self.keys = self.tmp / 'custom keys' / 'console.keys'; self.keys.parent.mkdir(); self.keys.write_text('test keys\n')
        self.work = self.tmp / f'{APP:016X}_build'
        self.runs, self.fail_conversion, self.expect_key_symlink = [], False, True
        for cm in (mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'say', lambda m: None), mock.patch.object(nsp, 'run', self.fake_nsz),
                   mock.patch.object(importlib.util, 'find_spec', lambda m, *a: object() if m == 'nsz' else None)):
            cm.__enter__(); self.addCleanup(cm.__exit__, None, None, None)

    def make_conv(self, work=None, env=None):
        c = nsp.NszDecompressor(work or self.work, self.keys, env if env is not None else {})
        self.addCleanup(c.close)
        return c

    def fake_nsz(self, cmd, log, env=None, cwd=None, on_line=None):   # nsz -D -o OUT SRC, with keys.txt available before import; or a partial output and a non-zero exit
        src, out = Path(cmd[-1]), Path(cmd[cmd.index('-o') + 1])
        self.assertTrue(src.is_absolute())
        self.assertTrue(out.is_absolute())
        if cmd[0] == nsp.sys.executable:
            self.assertNotIn('--keys', cmd)   # the module: nsz 4.6.1's argument parser rejects it
            self.assertEqual(cmd[2], nsp.NSZ_MAIN)
        else: self.assertEqual([str(x) for x in cmd[1:3]], ['--keys', str(self.keys.resolve())])   # the standalone executable finds no keys in cwd
        self.assertEqual(Path(cwd), out)
        staged = Path(cwd) / 'keys.txt'
        if self.expect_key_symlink:
            self.assertTrue(staged.is_symlink())
            self.assertEqual(staged.resolve(), self.keys.resolve())
        else:
            self.assertFalse(staged.is_symlink())
            self.assertTrue(staged.is_file())
        self.assertEqual(staged.read_text(), 'test keys\n')
        self.runs.append(src.name)
        if src.suffix not in nsp.COMPRESSED: return   # the real nsz: PathTools.isCompressedGame takes a lowercase extension only, skips anything else and exits 0 with no output
        self.assertEqual(src, src.resolve())   # and it resolves a symlink before it looks at the extension
        (out / (src.stem + nsp.COMPRESSED[src.suffix])).write_bytes(b'partial' if self.fail_conversion else b'nsp of ' + src.name.encode())
        if self.fail_conversion: raise nsp.BuildError('nsz exit code 1')

    def test_scan_convert_reuse_within_run_and_cleanup(self):
        app, fam = nsp.scan_nsps(self.tmp, fake_contents)
        self.assertEqual((app, fam['base'], fam['updates']), (APP, self.base, [(65536, self.upd)]))
        conv = nsp.NszDecompressor(self.work, self.keys, {})
        b, u = conv.ensure(fam['base'], fam['updates'][0][1])
        out = self.work / 'nsp.partial'
        self.assertEqual((b, u), (out / 'Game [v0].nsp', out / 'Game [v65536].nsp'))
        self.assertEqual(b.read_bytes(), b'nsp of Game [v0].nsz')
        self.assertFalse((out / 'working').exists())
        self.assertEqual(conv.ensure(fam['base'], fam['updates'][0][1]), (b, u))   # reused within the same run
        self.assertEqual(len(self.runs), 2)
        conv.close()
        self.assertFalse(out.exists())
        self.assertFalse((self.work / 'nsp').exists())

    def test_merged_package_converted_once_in_ensure(self):
        conv = self.make_conv()
        b, u = conv.ensure(self.base, self.base)
        self.assertEqual(b, u)
        self.assertEqual(self.runs, [self.base.name])

    def test_work_dir_and_set_work(self):   # --work-dir / alias resolution: conversions go to the resolved build folder, nothing to the NSP folder
        work = self.tmp / 'builds' / 'game'
        conv = self.make_conv(self.work)
        conv.set_work(work)
        b = conv.resolve(self.base)
        self.assertEqual(b, work / 'nsp.partial' / 'Game [v0].nsp')
        self.assertFalse(self.work.exists())
        conv.close()
        self.assertFalse((work / 'nsp.partial').exists())

    def test_close_removes_empty_parent_created_for_survey_or_alias(self):
        survey_logs = self.tmp / f'{APP:016X}_survey' / 'logs'
        conv = nsp.NszDecompressor(self.work, self.keys, {})
        conv.resolve(self.base, logs=survey_logs)
        self.assertTrue((self.work / 'nsp.partial').is_dir())
        conv.close()
        self.assertFalse(self.work.exists())   # no stray empty <app>_build left behind

    def test_relative_paths(self):
        previous_cwd = Path.cwd(); self.addCleanup(os.chdir, previous_cwd); os.chdir(self.tmp)
        app, fam = nsp.scan_nsps(Path('.'), fake_contents)
        conv = nsp.NszDecompressor(Path(f'{app:016X}_build'), self.keys.relative_to(self.tmp), {})
        self.addCleanup(conv.close)
        b = conv.resolve(fam['base'])
        self.assertEqual(b.resolve(), (self.tmp / f'{APP:016X}_build/nsp.partial/Game [v0].nsp').resolve())
        self.assertFalse((b.parent / 'working').exists())

    def test_xcz_uses_the_selected_keys(self):
        self.base.rename(self.base.with_suffix('.xcz')); self.upd.unlink()
        app, fam = nsp.scan_nsps(self.tmp, fake_contents)
        conv = self.make_conv()
        b = conv.resolve(fam['base'])
        self.assertEqual(b.suffix, '.xci')
        self.assertEqual(b.read_bytes(), b'nsp of Game [v0].xcz')
        self.assertFalse((b.parent / 'working').exists())

    def test_extension_in_capitals_is_converted(self):
        self.upd.unlink()
        for capitals, lower, made in (('.NSZ', '.nsz', '.nsp'), ('.XCZ', '.xcz', '.xci')):
            with self.subTest(capitals=capitals):
                src = self.base.with_suffix(capitals); self.base.rename(src); content = src.read_bytes()
                app, fam = nsp.scan_nsps(self.tmp, fake_contents)
                self.assertEqual(fam['base'], src)
                conv = nsp.NszDecompressor(self.work, self.keys, {})
                b = conv.resolve(fam['base'])
                self.assertEqual(b, self.work / 'nsp.partial' / f'Game [v0]{made}')
                self.assertEqual(b.read_bytes(), f'nsp of Game [v0]{lower}'.encode())
                self.assertEqual((sorted(p.name for p in self.tmp.iterdir() if p.is_file()), src.read_bytes()), ([src.name], content))   # the player's file stays as it was
                self.assertFalse((b.parent / 'working').exists())
                conv.close()
                src.rename(self.base)

    def test_extension_in_capitals_without_a_hard_link(self):   # another volume, exFAT
        self.upd.unlink(); src = self.base.with_suffix('.NSZ'); self.base.rename(src)
        app, fam = nsp.scan_nsps(self.tmp, fake_contents)
        conv = self.make_conv()
        with mock.patch.object(os, 'link', side_effect=OSError('no hard links')):
            b = conv.resolve(fam['base'])
        self.assertEqual(b.read_bytes(), b'nsp of Game [v0].nsz')
        self.assertTrue(src.is_file())

    def test_keys_copy_fallback_without_symlinks(self):   # Windows without Developer Mode, or filesystems without symlinks
        self.upd.unlink(); self.expect_key_symlink = False
        app, fam = nsp.scan_nsps(self.tmp, fake_contents)
        conv = self.make_conv()
        with mock.patch.object(Path, 'symlink_to', side_effect=OSError(1314, 'no symlink privilege')):
            b = conv.resolve(fam['base'])
        self.assertEqual(b.read_bytes(), b'nsp of Game [v0].nsz')
        self.assertFalse((b.parent / 'working').exists())

    def test_lowercase_extension_is_given_as_it_is(self):
        self.upd.unlink()
        conv = self.make_conv()
        with mock.patch.object(os, 'link') as link: conv.resolve(nsp.scan_nsps(self.tmp, fake_contents)[1]['base'])
        link.assert_not_called()
        self.assertEqual(self.runs, [self.base.name])

    def test_failed_conversion_is_not_kept(self):
        app, fam = nsp.scan_nsps(self.tmp, fake_contents); self.fail_conversion = True
        conv = nsp.NszDecompressor(self.work, self.keys, {})
        with self.assertRaises(nsp.BuildError): conv.resolve(fam['base'])
        self.assertEqual(sorted(p.name for p in (self.work / 'nsp.partial').iterdir()), [])   # no partial file left
        conv.close()
        self.assertFalse((self.work / 'nsp.partial').exists())
        self.fail_conversion = False
        conv2 = self.make_conv()
        self.assertEqual(conv2.resolve(fam['base']).read_bytes(), b'nsp of Game [v0].nsz')

    def test_an_nsp_beside_wins_and_nsps_need_no_nsz(self):
        pfs0(self.tmp / 'Game [v0].nsp', [meta(APP)]); self.upd.unlink()
        app, fam = nsp.scan_nsps(self.tmp, fake_contents)
        self.assertEqual((fam['base'], fam['updates']), (self.tmp / 'Game [v0].nsp', []))
        conv = self.make_conv()
        with mock.patch.object(importlib.util, 'find_spec', lambda m, *a: None):
            self.assertEqual(conv.resolve(fam['base']), self.tmp / 'Game [v0].nsp')
        self.assertFalse(self.work.exists())

    def test_missing_nsz(self):
        app, fam = nsp.scan_nsps(self.tmp, fake_contents)
        conv = self.make_conv(env={'PATH': '/nowhere'})
        with mock.patch.object(importlib.util, 'find_spec', lambda m, *a: None), mock.patch.object(shutil, 'which', lambda *a, **k: None), self.assertRaisesRegex(nsp.BuildError, 'pip install nsz'):
            conv.resolve(fam['base'])

    def standalone(self, help_text):   # no nsz module; a standalone executable on PATH whose --help prints help_text
        done = subprocess.CompletedProcess([], 0, stdout=help_text)
        return (mock.patch.object(importlib.util, 'find_spec', lambda m, *a: None), mock.patch.object(shutil, 'which', lambda n, path=None: '/tools/nsz' if n == 'nsz' else None),
                mock.patch.object(subprocess, 'run', lambda *a, **k: done))

    def test_nsz_executable_on_path(self):   # no nsz module: a standalone nsz 5 executable on PATH converts instead, its keys given by --keys
        app, fam = nsp.scan_nsps(self.tmp, fake_contents); cmds = []
        fake = lambda cmd, log, env=None, cwd=None, on_line=None: (cmds.append(cmd), self.fake_nsz(cmd, log, env, cwd))
        a, b, c = self.standalone('usage: nsz [-D] ... --keys KEYS')
        conv = self.make_conv(env={'PATH': '/tools'})
        with a, b, c, mock.patch.object(nsp, 'run', fake):
            out_b, out_u = conv.ensure(fam['base'], fam['updates'][0][1])
        self.assertEqual({str(x[0]) for x in cmds}, {'/tools/nsz'})
        self.assertEqual(out_b.read_bytes(), b'nsp of Game [v0].nsz')
        self.assertEqual(out_u.read_bytes(), b'nsp of Game [v65536].nsz')

    def test_nsz_executable_without_keys_option(self):   # an nsz before 5.0 on PATH: it would find no keys, so the build stops and says why
        app, fam = nsp.scan_nsps(self.tmp, fake_contents)
        a, b, c = self.standalone('usage: nsz [-D] ...')
        conv = self.make_conv(env={'PATH': '/tools'})
        with a, b, c, self.assertRaisesRegex(nsp.BuildError, 'no --keys option'):
            conv.resolve(fam['base'])

    def test_old_nsz_does_not_hide_the_release_binary(self):
        app, fam = nsp.scan_nsps(self.tmp, fake_contents)
        old, release = '/tools/nsz', '/tools/nsz-cli-macos-arm64'
        conv = self.make_conv(env={'PATH': '/tools'})
        with mock.patch.object(importlib.util, 'find_spec', return_value=None), mock.patch.object(shutil, 'which', side_effect=[old, release]), \
             mock.patch.object(subprocess, 'run', side_effect=[subprocess.CompletedProcess([], 0, stdout='usage: nsz [-D]'),
                                                           subprocess.CompletedProcess([], 0, stdout='usage: nsz --keys KEYS')]) as probe:
            conv.ensure(fam['base'], fam['updates'][0][1])
        self.assertEqual([c.args[0][0] for c in probe.call_args_list], [old, release])
        self.assertEqual(self.runs, [self.base.name, self.upd.name])

    def test_failed_help_does_not_select_an_executable(self):
        old, release = '/tools/nsz', '/tools/nsz-cli-macos-arm64'
        with mock.patch.object(importlib.util, 'find_spec', return_value=None), mock.patch.object(shutil, 'which', side_effect=[old, release]), \
             mock.patch.object(subprocess, 'run', side_effect=[subprocess.CompletedProcess([], 1, stdout='failed to parse --keys'),
                                                           subprocess.CompletedProcess([], 0, stdout='usage: nsz --keys KEYS')]):
            self.assertEqual(nsp.nsz_command({'PATH': '/tools'}), [release])

    def test_relative_path_executable_runs_in_conversion_directory(self):
        previous_cwd = Path.cwd(); self.addCleanup(os.chdir, previous_cwd); os.chdir(self.tmp)
        tools = self.tmp / 'tools'; tools.mkdir()
        exe = tools / 'nsz'
        exe.write_text('#!/bin/sh\nif [ "$1" = "--help" ]; then echo "usage: nsz --keys KEYS"; exit 0; fi\n'
                       '[ "$1" = "--keys" ] && [ -f "$2" ] || exit 1\nshift 2\n[ "$1" = "-D" ] && [ "$2" = "-o" ] || exit 1\n'
                       'out=$3; src=$4; name=${src##*/}; name=${name%.nsz}.nsp\nprintf "converted" > "$out/$name"\n')
        exe.chmod(0o755)
        app, fam = nsp.scan_nsps(self.tmp, fake_contents)
        conv = self.make_conv(env={'PATH': 'tools'})
        with mock.patch.object(importlib.util, 'find_spec', return_value=None), mock.patch.object(nsp, 'run', side_effect=lambda cmd, log, **kw: subprocess.run(cmd, check=True, env=kw['env'], cwd=kw['cwd'])):
            out_b, out_u = conv.ensure(fam['base'], fam['updates'][0][1])
        self.assertEqual(out_b.read_bytes(), b'converted')
        self.assertEqual(out_u.read_bytes(), b'converted')

    def test_clean_legacy_nsp_dir_removes_converted_files_and_keeps_unrelated(self):
        legacy = self.work / 'nsp'; legacy.mkdir(parents=True)
        (legacy / 'Game.nsp').write_bytes(b'old nsp')
        (legacy / 'Game.nsp.key').write_text('key\n')
        (legacy / 'Orphan.xci.key').write_text('key\n')
        (legacy / 'partial').mkdir(); (legacy / 'partial/tmp.nsp').write_bytes(b'p')
        (self.work / 'nsp.partial').mkdir(); (self.work / 'nsp.partial/a.nsp').write_bytes(b't')
        nsp.clean_legacy_nsp_dir(self.work)
        self.assertFalse(legacy.exists())
        self.assertFalse((self.work / 'nsp.partial').exists())

        # Unrelated user files inside an explicit work dir's nsp/ folder are not deleted.
        legacy.mkdir(parents=True)
        user_file = legacy / 'manual.nsp'; user_file.write_bytes(b'user')
        (legacy / 'Game.nsp').write_bytes(b'old nsp')
        (legacy / 'Game.nsp.key').write_text('key\n')
        nsp.clean_legacy_nsp_dir(self.work)
        self.assertTrue(user_file.is_file())
        self.assertFalse((legacy / 'Game.nsp').exists())
        self.assertFalse((legacy / 'Game.nsp.key').exists())

    def test_extract_bytes_adds_temp_space_for_compressed_packages(self):
        nsp_base = self.tmp / 'plain.nsp'; nsp_base.write_bytes(b'x' * 100)
        nsz_base = self.tmp / 'comp.nsz'; nsz_base.write_bytes(b'x' * 100)
        self.assertEqual(nsp.extract_bytes({'v0': (nsp_base, None)}, False), 100)
        self.assertEqual(nsp.extract_bytes({'v0': (nsz_base, None)}, False), 200)


class LazyExtractionReuse(unittest.TestCase):
    """extract, extract_html, extract_aoc and discover_sibling_programs key on compressed source packages,
    decompress on demand during a cold build, clean up temporary NSPs, and never decompress on a warm rebuild."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)
        self.repo = self.tmp / 'repo'; (self.repo / 'dm/tools/nx_extract').mkdir(parents=True)
        (self.repo / 'dm/tools/nx_extract/Program.cs').write_text('// nx_extract\n')
        (self.repo / 'dm/tools/nx_extract/nx_extract.csproj').write_text('<Project/>\n')
        self.base = self.tmp / 'Game [v0].nsz'; pfs0(self.base, [meta(APP), 'a.ncz'])
        self.upd = self.tmp / 'Game [v65536].nsz'; pfs0(self.upd, [meta(APP | 0x800, 65536), 'b.ncz'])
        self.dlc = self.tmp / 'DLC [v0].nsz'; pfs0(self.dlc, [meta(APP + 0x1001, 0), 'c.ncz'])
        self.keys = self.tmp / 'prod.keys'; self.keys.write_text('test keys\n')
        self.work = self.tmp / f'{APP:016X}_build'
        self.ex = self.work / 'extract'; self.ex.mkdir(parents=True)
        self.logs = self.work / 'logs'; self.logs.mkdir(parents=True)
        self.nx = self.tmp / 'nx_extract'
        self.nsz_runs, self.nx_runs = [], []

        def fake_run(cmd, log, env=None, cwd=None, **kw):
            if '-D' in cmd:
                src, out = Path(cmd[-1]), Path(cmd[cmd.index('-o') + 1])
                self.nsz_runs.append(src.name)
                (out / (src.stem + nsp.COMPRESSED[src.suffix])).write_bytes(b'decompressed ' + src.name.encode())
                return
            self.nx_runs.append([str(c) for c in cmd])
            if '--list' in cmd:
                self.assertEqual(Path(cmd[2]).suffix, '.nsp')
                self.assertEqual(Path(cmd[3]).suffix, '.nsp')
                log.parent.mkdir(parents=True, exist_ok=True)
                log.write_text(f'base Program {APP:016x}\nbase Program {APP + 1:016x}\n')
                return
            if cmd[2] == '--aoc':
                src, out = Path(cmd[3]), Path(cmd[4])
                self.assertEqual(src.suffix, '.nsp')
                rom = self.tmp / f'dlc_rom_{len(self.nx_runs)}'; rom.mkdir(); (rom / 'a.bin').write_bytes(src.read_bytes())
                out.parent.mkdir(parents=True, exist_ok=True)
                romfs_image.pack(rom, out)
                return
            src_b, src_u, out = Path(cmd[2]), Path(cmd[3]), Path(cmd[4])
            self.assertEqual(src_b.suffix, '.nsp')
            self.assertEqual(src_u.suffix, '.nsp')
            if '--html' in cmd:
                (out / 'html0').mkdir(parents=True, exist_ok=True)
                (out / 'html0/index.html').write_text(f'html {len(self.nx_runs)}')
            else:
                (out / 'ExeFS').mkdir(parents=True, exist_ok=True)
                (out / 'ExeFS/main').write_text(f'main {len(self.nx_runs)}')
                rom = self.tmp / f'rom_{len(self.nx_runs)}'; rom.mkdir(); (rom / 'data.bin').write_text(f'run {len(self.nx_runs)}')
                romfs_image.pack(rom, out / 'RomFS.img')

        for cm in (mock.patch.object(nsp, 'run', fake_run), mock.patch.object(nsp, 'PROG', mock.Mock()),
                   mock.patch.object(nsp, 'PROGRAM_INDEX', 0), mock.patch.object(nsp, 'ALLOW_DAMAGED', False),
                   mock.patch.object(nsp, 'say', lambda *a, **k: None),
                   mock.patch.object(importlib.util, 'find_spec', lambda m, *a: object() if m == 'nsz' else None)):
            cm.__enter__(); self.addCleanup(cm.__exit__, None, None, None)

    def test_warm_rebuild_skips_nsz_after_temp_cleanup_and_source_change_invalidates(self):
        fam = {'base': self.base, 'updates': [(65536, self.upd)], 'dlc': [(APP + 0x1001, 0, self.dlc)]}

        # Cold run: base, update, and DLC decompress once, shared across extract / extract_html / discover_sibling_programs / extract_aoc.
        conv = nsp.NszDecompressor(self.work, self.keys, {})
        dst = nsp.extract(self.nx, self.keys, self.ex, 'v65536', self.base, self.upd, self.logs, APP, self.repo, nsz=conv)
        nsp.extract_html(self.nx, self.keys, dst, self.base, self.upd, self.logs, APP, self.repo, nsz=conv)
        siblings = nsp.discover_sibling_programs(fam, APP, self.base, self.upd, self.nx, self.keys, self.logs / 'list.log', {},
                                                 repo=self.repo, cache_dir=dst, nsz=conv)
        aoc = nsp.extract_aoc(self.nx, self.keys, self.repo, self.work, APP, fam, self.logs, nsz=conv)
        conv.close()

        self.assertEqual(self.nsz_runs, [self.base.name, self.upd.name, self.dlc.name])
        self.assertEqual(len(self.nx_runs), 4)
        self.assertEqual(siblings, {1: {'tid': APP + 1, 'in_base': True, 'in_update': False}})
        self.assertTrue((aoc / '1.img').is_file())
        self.assertFalse((self.work / 'nsp.partial').exists())
        self.assertFalse((self.work / 'nsp').exists())

        # Warm rebuild with a fresh decompressor (and no nsz available at all): everything reuses from source NSZ keys.
        conv2 = nsp.NszDecompressor(self.work, self.keys, {'PATH': '/nowhere'})
        with mock.patch.object(importlib.util, 'find_spec', return_value=None), mock.patch.object(shutil, 'which', return_value=None):
            dst2 = nsp.extract(self.nx, self.keys, self.ex, 'v65536', self.base, self.upd, self.logs, APP, self.repo, nsz=conv2)
            nsp.extract_html(self.nx, self.keys, dst2, self.base, self.upd, self.logs, APP, self.repo, nsz=conv2)
            siblings2 = nsp.discover_sibling_programs(fam, APP, self.base, self.upd, self.nx, self.keys, self.logs / 'list.log', {},
                                                      repo=self.repo, cache_dir=dst2, nsz=conv2)
            aoc2 = nsp.extract_aoc(self.nx, self.keys, self.repo, self.work, APP, fam, self.logs, nsz=conv2)
        conv2.close()

        self.assertEqual(len(self.nsz_runs), 3)
        self.assertEqual(len(self.nx_runs), 4)
        self.assertEqual(siblings2, siblings)
        self.assertEqual(aoc2, aoc)
        self.assertFalse((self.work / 'nsp.partial').exists())

        # Touching the update NSZ invalidates program, HTML, and sibling list, but NOT DLC.
        st = self.upd.stat(); os.utime(self.upd, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
        conv3 = nsp.NszDecompressor(self.work, self.keys, {})
        dst3 = nsp.extract(self.nx, self.keys, self.ex, 'v65536', self.base, self.upd, self.logs, APP, self.repo, nsz=conv3)
        nsp.extract_html(self.nx, self.keys, dst3, self.base, self.upd, self.logs, APP, self.repo, nsz=conv3)
        nsp.discover_sibling_programs(fam, APP, self.base, self.upd, self.nx, self.keys, self.logs / 'list.log', {},
                                      repo=self.repo, cache_dir=dst3, nsz=conv3)
        nsp.extract_aoc(self.nx, self.keys, self.repo, self.work, APP, fam, self.logs, nsz=conv3)
        conv3.close()

        self.assertEqual(self.nsz_runs[3:], [self.base.name, self.upd.name])   # DLC was still reused
        self.assertEqual(len(self.nx_runs), 7)
        self.assertFalse((self.work / 'nsp.partial').exists())

    def test_html_only_miss_decompresses_on_demand_and_cleans_up(self):
        conv = nsp.NszDecompressor(self.work, self.keys, {})
        dst = nsp.extract(self.nx, self.keys, self.ex, 'v65536', self.base, self.upd, self.logs, APP, self.repo, nsz=conv)
        nsp.extract_html(self.nx, self.keys, dst, self.base, self.upd, self.logs, APP, self.repo, nsz=conv)
        conv.close()
        shutil.rmtree(dst / 'html')

        conv2 = nsp.NszDecompressor(self.work, self.keys, {})
        nsp.extract(self.nx, self.keys, self.ex, 'v65536', self.base, self.upd, self.logs, APP, self.repo, nsz=conv2)
        self.assertEqual(len(self.nsz_runs), 2)   # extract hit cache
        nsp.extract_html(self.nx, self.keys, dst, self.base, self.upd, self.logs, APP, self.repo, nsz=conv2)
        conv2.close()
        self.assertEqual(self.nsz_runs[2:], [self.base.name, self.upd.name])
        self.assertFalse((self.work / 'nsp.partial').exists())


class MainNszLifecycle(unittest.TestCase):
    """End-to-end main() NSZ lifecycle: cleanup runs before IPA/Mac packing (and cleans legacy nsp/ + respects --no-keep-extracted),
    warm rebuilds never decompress, and multi-program builds share one temporary conversion across sibling programs."""

    SYNTH_APP = 0x0100BEEF00000000

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)
        self.nsps = self.tmp / 'nsps'; self.nsps.mkdir()
        self.keys = self.tmp / 'prod.keys'; self.keys.write_text('test keys\n')
        self.base = self.nsps / 'Game [v0].nsz'; pfs0(self.base, [meta(self.SYNTH_APP), 'a.ncz'])
        self.profiles = self.tmp / 'profiles'; self.profiles.mkdir()
        self.nsz_runs, self.events = [], []
        self._make_profile(self.SYNTH_APP)

    def _make_profile(self, tid, extra=()):
        pdir = self.profiles / f'{tid:016X}'; pdir.mkdir(parents=True, exist_ok=True)
        rows = [
            f'title_id\t{tid:016X}',
            f'name\tGame {tid & 0xFFF}',
            f'ipa\tGame{tid & 0xFFF}.ipa',
            'modules\tmain sdk',
            'graphics\tvulkan',
            'shader_versions\tv0',
            'romfs_marker\tmarker.bin',
            f'build\tv0\tdisplay=1.0.0\tmain={"11" * 16}\tsdk={"22" * 16}',
            *extra,
        ]
        (pdir / 'game.tsv').write_text('\n'.join(rows) + '\n')

    def _run_main(self, *cli_args):
        fam = {'base': self.base, 'base_version': 0, 'updates': [], 'dlc': []}
        args = nsp.parse_args([str(self.nsps), '-k', str(self.keys), *cli_args])
        work = self.nsps / f'{self.SYNTH_APP:016X}_build'

        def fake_run(cmd, log, env=None, cwd=None, **kw):
            if '-D' in cmd:
                src, out = Path(cmd[-1]), Path(cmd[cmd.index('-o') + 1])
                self.nsz_runs.append(src.name)
                (out / (src.stem + nsp.COMPRESSED[src.suffix])).write_bytes(b'decompressed ' + src.name.encode())
                return 0
            if str(cmd[0]) == '/bin/nx_extract':
                self.assertEqual(Path(cmd[2]).suffix, '.nsp')
                out = Path(cmd[4])
                if '--html' in cmd:
                    (out / 'html0').mkdir(parents=True, exist_ok=True)
                    (out / 'html0/p.html').write_text('ok')
                else:
                    (out / 'ExeFS').mkdir(parents=True, exist_ok=True)
                    (out / 'ExeFS/main').write_bytes(b'NSO0' + bytes(0x3c) + bytes.fromhex('11' * 16))
                    (out / 'ExeFS/sdk').write_bytes(b'NSO0' + bytes(0x3c) + bytes.fromhex('22' * 16))
                    rom = self.tmp / f'rom_{len(self.events)}'; rom.mkdir(exist_ok=True)
                    (rom / 'marker.bin').write_bytes(b'data')
                    romfs_image.pack(rom, out / 'RomFS.img')
                    self.events.append(('extract', work.joinpath('nsp.partial').exists()))
                return 0
            # build_ipa.sh
            self.events.append(('ipa', (work / 'nsp.partial').exists(), (work / 'nsp').exists()))
            Path(cmd[-1]).write_bytes(b'ipa')
            return 0

        def fake_rewrite(py, repo, exefs, patched, env, logs, g, prov, **_kw):
            patched.mkdir(parents=True, exist_ok=True)
            (patched / 'main.patched.bin').write_bytes(b'code')
            return g

        def fake_vk_shaders(py, repo, roots, sh, env, logs, g, mac=False, provisional=False, dlc_roms=(), mods=()):
            (sh / 'vk').mkdir(parents=True, exist_ok=True)
            (sh / 'vk/k.metallib').write_bytes(b'lib')
            return sh

        def fake_mac_host(py, repo, w, env, logs, g):
            self.events.append(('mac_host', (work / 'nsp.partial').exists(), (work / 'nsp').exists()))
            h = w / 'tools/dmhost'; h.parent.mkdir(parents=True, exist_ok=True); h.write_bytes(b'h')
            f = w / 'font'; f.mkdir(exist_ok=True)
            return h, f

        def fake_mac_app(py, repo, out, *a, **kw):
            out.mkdir(parents=True, exist_ok=True)

        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, {'DM_GAMES_DIR': str(self.profiles)}))
            patches: tuple[tuple[str, dict[str, Any]], ...] = (
                ('find_repo', {'return_value': REPO}), ('WORK_DIR', {'new': ''}), ('BUILD_ROOT', {'new': ''}),
                ('apple_silicon', {'return_value': True}), ('check_native_python', {}), ('check_prereqs', {}),
                ('package_reader', {}), ('scan_nsps', {'return_value': (self.SYNTH_APP, fam)}),
                ('find_nx_extract', {'return_value': Path('/bin/nx_extract')}),
                ('check_formats', {}), ('check_versions_aarch64', {}), ('free_gb', {'return_value': 100.0}),
                ('build_sources', {'return_value': {'graphics': ('vulkan', 'test'), 'vk_capture': (False, '')}}),
                ('rewrite', {'side_effect': fake_rewrite}), ('chain_header', {}), ('uses_jit', {'return_value': False}),
                ('build_vk_shaders', {'side_effect': fake_vk_shaders}),
                ('mac_host', {'side_effect': fake_mac_host}), ('mac_app', {'side_effect': fake_mac_app}),
                ('run', {'side_effect': fake_run}), ('say', {'new': lambda *a, **k: None}),
            )
            for attr, kw in patches:
                stack.enter_context(mock.patch.object(nsp, attr, **kw))
            stack.enter_context(mock.patch.object(importlib.util, 'find_spec', lambda m, *a: object() if m == 'nsz' else None))
            nsp.main(args)
        return work

    def test_single_program_cleans_before_ipa_and_no_keep_extracted_leaves_no_nsp(self):
        work = self.nsps / f'{self.SYNTH_APP:016X}_build'
        legacy = work / 'nsp'; legacy.mkdir(parents=True)
        (legacy / 'Game [v0].nsp').write_bytes(b'old')
        (legacy / 'Game [v0].nsp.key').write_text('oldkey\n')

        self._run_main('--platform', 'ios', '--no-keep-extracted', '--gpu', 'none', '--app-name', 'TestGame')
        self.assertEqual(self.nsz_runs, [self.base.name])
        # nsp.partial and legacy nsp/ were already cleaned BEFORE build_ipa.sh ran.
        self.assertIn(('ipa', False, False), self.events)
        self.assertFalse((work / 'extract').exists())
        self.assertFalse((work / 'nsp').exists())
        self.assertFalse((work / 'nsp.partial').exists())

    def test_warm_mac_app_rebuild_skips_decompression(self):
        work = self._run_main('--platform', 'mac-app', '--gpu', 'none', '--app-name', 'TestGame')
        self.assertEqual(self.nsz_runs, [self.base.name])
        self.assertIn(('mac_host', False, False), self.events)
        self.assertFalse((work / 'nsp.partial').exists())
        self.assertFalse((work / 'nsp').exists())

        # Second build: warm rebuild reuses extract/ and html/ with zero nsz -D calls.
        self._run_main('--platform', 'mac-app', '--gpu', 'none', '--app-name', 'TestGame')
        self.assertEqual(self.nsz_runs, [self.base.name])
        self.assertFalse((work / 'nsp.partial').exists())

    def test_multi_program_shares_one_decompression_across_programs(self):
        self._make_profile(self.SYNTH_APP, extra=(f'programs\t1={self.SYNTH_APP + 1:016X}',))
        self._make_profile(self.SYNTH_APP + 1)

        work = self._run_main('--platform', 'mac-app', '--gpu', 'none', '--app-name', 'TestMulti')
        # Program 0 and program 1 both extracted from the same base NSZ, decompressed only ONCE.
        self.assertEqual(self.nsz_runs, [self.base.name])
        self.assertEqual(sum(1 for e in self.events if e[0] == 'extract'), 2)
        self.assertIn(('mac_host', False, False), self.events)
        self.assertFalse((work / 'nsp.partial').exists())
        self.assertFalse((self.nsps / f'{self.SYNTH_APP + 1:016X}_build' / 'nsp.partial').exists())


if __name__ == '__main__':
    unittest.main()
