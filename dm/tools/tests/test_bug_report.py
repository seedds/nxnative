"""scripts/bug_report.py: only the allow-listed text files go in, the home folder is written as ~, key-like lines are dropped, the size cap holds, a missing log is a note, the run's mods list, the exit codes."""
import importlib.util
import os
import plistlib
import shutil
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('bug_report', REPO / 'scripts/bug_report.py')
assert spec and spec.loader
br = importlib.util.module_from_spec(spec); spec.loader.exec_module(br)

TID = '0100AAAA0000B000'
KEY = '0123456789abcdef0123456789abcdef'


class BugReport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / 'home'
        self.system = self.root / 'system/Library/Logs/DiagnosticReports'
        self.system.mkdir(parents=True)
        (self.home / 'Library/Logs/nxnative').mkdir(parents=True)
        (self.home / 'Library/Logs/DiagnosticReports').mkdir(parents=True)
        (self.home / f'Library/Application Support/nxnative/{TID}').mkdir(parents=True)
        (self.home / f'Library/Application Support/nxnative/{TID}/env.txt').write_text('DM_FPS_TARGET=60\n')
        (self.home / f'Library/Logs/nxnative/{TID}.log').write_text(f'start {self.home}/Games/x\ntitle_key = {KEY}\nok\n')
        self.app = self.root / 'Game.app'; (self.app / 'Contents').mkdir(parents=True)
        (self.app / 'Contents/Info.plist').write_bytes(plistlib.dumps({'DMTitleID': TID, 'CFBundleDisplayName': 'Fake Game', 'CFBundleShortVersionString': '1.2.3',
                                                                      'CFBundleExecutable': 'FakeGame', 'DMCommit': 'abc1234'}))
        self.nsp = self.root / 'nsp'; b = self.nsp / f'{TID}_build'
        (b / 'logs').mkdir(parents=True); (b / 'extract').mkdir(); (b / 'shader/b-deadbeef0001').mkdir(parents=True); (b / 'run').mkdir()
        (b / 'logs/dmsh_build.log').write_text('translated 10\n')
        (b / 'logs/blob.log').write_bytes(b'\0\1\2')
        (b / 'logs/sub').mkdir(); (b / 'logs/sub/inner.log').write_text('nested\n')
        (b / 'extract/main.nso').write_bytes(b'NSO0decoy'); (b / 'run/save.bin').write_bytes(b'save')
        (b / 'shader/b-deadbeef0001/lib.metallib').write_bytes(b'metallib')
        (self.nsp / 'game.nsp').write_bytes(b'nsp')
        self.patches = [mock.patch.object(br, 'read_prefs', return_value={'launcher.DM_FPS_TARGET': '30', 'dataFolder': f'{self.home}/data'}),
                        mock.patch.object(br, 'device', return_value={'Mac': 'Mac99,1', 'Chip': 'Apple M9', 'macOS': '27.0', 'Xcode': 'Xcode 27.1', 'Metal compiler': 'metal 1'}),
                        mock.patch.object(br, 'SYSTEM_REPORTS', str(self.system))]
        self.mocks = [p.start() for p in self.patches]
        for p in self.patches: self.addCleanup(p.stop)

    def run_main(self, *args, out=None):
        out = out or self.root / 'out.zip'
        with mock.patch.object(Path, 'home', return_value=self.home), mock.patch.dict(os.environ, {'HOME': str(self.home)}):
            with mock.patch('sys.stdout'), mock.patch('sys.stderr'):
                try: code = br.main([*args, '--out', str(out)])
                except SystemExit as e: code = e.code
        return code, out

    def names(self, out): return set(zipfile.ZipFile(out).namelist())

    def test_only_allowed_files(self):
        (self.home / f'Library/Logs/nxnative/{TID}.prev.log').write_text('prev\n')
        code, out = self.run_main(str(self.nsp))
        self.assertEqual(code, 0)
        n = self.names(out)
        self.assertEqual(n, {'report.md', f'logs/mac-app/{TID}.log', f'logs/mac-app/{TID}.prev.log', 'logs/build/dmsh_build.log'})
        z = zipfile.ZipFile(out)
        blob = b''.join(z.read(i) for i in n)
        for decoy in (b'NSO0decoy', b'save', b'metallib', b'nested'): self.assertNotIn(decoy, blob)

    def test_app_report(self):
        code, out = self.run_main(str(self.app))
        self.assertEqual(code, 0)
        r = zipfile.ZipFile(out).read('report.md').decode()
        for s in ('Fake Game', TID, '1.2.3', 'abc1234', 'Apple M9', 'DM_FPS_TARGET=60', 'launcher.DM_FPS_TARGET = 30', 'Mac app'): self.assertIn(s, r)
        self.assertIn('Collector checkout', r)

    def test_current_packer_metadata(self):
        # Use the producer's plist rather than inventing provenance fields it does not write.
        spec = importlib.util.spec_from_file_location('pack_app_report', REPO / 'dm/mac/pack_app.py')
        assert spec and spec.loader
        packer = importlib.util.module_from_spec(spec); spec.loader.exec_module(packer)
        args = packer.parse([str(self.app), '--host', 'host', '--patched', 'patched', '--romfs', 'romfs', '--msl', 'msl',
                             '--tables', 'profile', '--font', 'font', '--title-id', TID, '--name', 'Packed Game', '--version', '4.5.6',
                             '--bundle-id', 'org.example.packed'])
        (self.app / 'Contents/Info.plist').write_bytes(plistlib.dumps(packer.info_plist(args, '26.0', False)))
        res = self.app / 'Contents/Resources'
        (res / 'msl/b-0123456789ab').mkdir(parents=True)
        (res / 'msl/b-0123456789ab/secret.metallib').write_bytes(b'library decoy')
        (res / 'dm').mkdir()
        (res / 'dm/env.txt').write_text(f'DM_MOTION=0\nDM_ROOT={self.home}/game\ntitle_key = {KEY}\n')
        with mock.patch.object(br, 'git_state', return_value='collector-commit'), mock.patch.object(br, 'chain_version', return_value='collector-chain'), \
                mock.patch.object(br, 'read_prefs', return_value={}) as prefs:
            code, out = self.run_main(str(self.app))
        self.assertEqual(code, 0)
        z = zipfile.ZipFile(out); report = z.read('report.md').decode()
        self.assertIn(f'Packed Game, {TID}, 4.5.6', report)
        self.assertIn('## nxnative commit\nunknown (not recorded by the app)', report)
        self.assertIn('## Shader chain version\n0123456789ab', report)
        self.assertIn('Contents/Resources/msl/b-0123456789ab', report)
        self.assertIn('Collector checkout: collector-commit; shader chain: collector-chain', report)
        for value in ('DM_FPS_TARGET=60', 'DM_MOTION=0', 'DM_ROOT=~/game'): self.assertIn(value, report)
        for value in (KEY, str(self.home), 'library decoy'): self.assertNotIn(value, report)
        prefs.assert_called_once_with('org.example.packed')

    def test_stamped_app_provenance_wins(self):
        p = self.app / 'Contents/Info.plist'; info = plistlib.loads(p.read_bytes())
        info['DMChain'] = 'abcdef012345'; p.write_bytes(plistlib.dumps(info))
        with mock.patch.object(br, 'git_state', return_value='other-commit'), mock.patch.object(br, 'chain_version', return_value='other-chain'):
            code, out = self.run_main(str(self.app))
        self.assertEqual(code, 0)
        report = zipfile.ZipFile(out).read('report.md').decode()
        self.assertIn('## nxnative commit\nabc1234', report)
        self.assertIn('## Shader chain version\nabcdef012345', report)

    def test_build_shader_locations_and_unknown_provenance(self):
        b = self.nsp / f'{TID}_build'
        for sub in ('cache/b-0123456789ab', 'ios/b-abcdef012345'):
            (b / 'shader' / sub).mkdir(parents=True)
        with mock.patch.object(br, 'git_state', return_value='unrelated-commit'), mock.patch.object(br, 'chain_version', return_value='unrelated-chain'):
            code, out = self.run_main(str(self.nsp))
        self.assertEqual(code, 0)
        report = zipfile.ZipFile(out).read('report.md').decode()
        self.assertIn('## nxnative commit\nunknown (not recorded by the build)', report)
        for folder in ('shader/cache/b-0123456789ab', 'shader/ios/b-abcdef012345', 'shader/b-deadbeef0001'):
            self.assertIn(folder, report)

    def nsp_app(self, name, tid=TID):
        """a Mac app the NSP script wrote into the NSP folder, stamped with DMCommit and DMChain"""
        app = self.nsp / name; (app / 'Contents/Resources/msl/b-abcdef012345').mkdir(parents=True)
        (app / 'Contents/Info.plist').write_bytes(plistlib.dumps({'DMTitleID': tid, 'CFBundleDisplayName': 'Beside Game', 'CFBundleShortVersionString': '9.9.9',
                                                                  'CFBundleExecutable': 'FakeGame', 'DMCommit': 'abc1234', 'DMChain': 'abcdef012345'}))
        (app / 'Contents/Resources/dm').mkdir(); (app / 'Contents/Resources/dm/env.txt').write_text('DM_BESIDE=1\n')
        return app

    def nsp_report(self, target=None):
        with mock.patch.object(br, 'git_state', return_value='collector-commit'), mock.patch.object(br, 'chain_version', return_value='collector-chain'):
            code, out = self.run_main(str(target or self.nsp))
        self.assertEqual(code, 0)
        return zipfile.ZipFile(out).read('report.md').decode(), self.names(out)

    def test_nsp_folder_takes_its_one_app(self):
        self.nsp_app('Fake Game.app')
        for target in (self.nsp, self.nsp / f'{TID}_build'):
            report, names = self.nsp_report(target)
            self.assertIn('## nxnative commit\nabc1234 (recorded by Fake Game.app in the NSP folder)', report)
            self.assertIn('## Shader chain version\nabcdef012345 (recorded by Fake Game.app in the NSP folder)', report)
            self.assertIn('Contents/Resources/msl/b-abcdef012345, shader/b-deadbeef0001', report)
            self.assertIn('Mac app in the NSP folder: Fake Game.app', report)
            self.assertIn('logs/build/dmsh_build.log', names)   # the build's logs still go in
            self.assertIn('## How it was built and run\nfill in', report)   # the app beside the build need not be what ran
            for value in ('Beside Game', '9.9.9', 'DM_BESIDE'): self.assertNotIn(value, report)   # only its stamps are taken

    def test_nsp_folder_never_guesses_between_apps(self):
        self.nsp_app('Fake Game.app'); self.nsp_app('Fake Game-provisional.app')
        report, _ = self.nsp_report()
        self.assertIn('## nxnative commit\nunknown (not recorded by the build)', report)
        self.assertIn('## Shader chain version\nunknown (not recorded by the build)', report)
        self.assertIn('Mac app in the NSP folder: 2 with title ID', report)

    def test_nsp_folder_app_of_another_title(self):
        self.nsp_app('Other Game.app', tid='0100BBBB0000C000')
        (self.nsp / 'Not An App.app').mkdir()   # no Info.plist
        report, _ = self.nsp_report()
        self.assertIn('## nxnative commit\nunknown (not recorded by the build)', report)
        self.assertIn('## Shader chain version\nunknown (not recorded by the build)', report)
        self.assertIn(f'Mac app in the NSP folder: none with title ID {TID}', report)
        self.assertEqual(br.nsp_apps(self.root / 'missing', TID), [])

    def test_runtime_log_provenance_for_title_id_and_nsp_folder(self):
        log = self.home / f'Library/Logs/nxnative/{TID}.log'
        log.write_text(f'[dm] build: commit 786715256f37+dirty, shader chain ded41f8d62ed, profile {TID}\n')
        with mock.patch.object(br, 'git_state', return_value='collector-commit'), mock.patch.object(br, 'chain_version', return_value='collector-chain'):
            code, out = self.run_main(TID)
        self.assertEqual(code, 0)
        report = zipfile.ZipFile(out).read('report.md').decode()
        self.assertIn(f'## nxnative commit\n786715256f37+dirty (logged by logs/mac-app/{TID}.log)', report)
        self.assertIn(f'## Shader chain version\nded41f8d62ed (logged by logs/mac-app/{TID}.log)', report)
        # Runtime log beats a stale sibling .app in the NSP folder.
        self.nsp_app('Fake Game.app')
        report, _ = self.nsp_report()
        self.assertIn(f'## nxnative commit\n786715256f37+dirty (logged by logs/mac-app/{TID}.log)', report)
        self.assertIn(f'## Shader chain version\nded41f8d62ed (logged by logs/mac-app/{TID}.log)', report)
        # "commit not recorded" in a runtime log keeps commit unknown instead of mixing with the sibling .app.
        log.write_text(f'[dm] build: commit not recorded, shader chain ded41f8d62ed, profile {TID}\n')
        report, _ = self.nsp_report()
        self.assertIn(f'## nxnative commit\nunknown (not recorded by logs/mac-app/{TID}.log)', report)
        self.assertIn(f'## Shader chain version\nded41f8d62ed (logged by logs/mac-app/{TID}.log)', report)
        # Falls back to .prev.log only when .log is absent.
        log.unlink()
        (self.home / f'Library/Logs/nxnative/{TID}.prev.log').write_text(f'[dm] build: commit 111122223333, shader chain 444455556666, profile {TID}\n')
        with mock.patch.object(br, 'git_state', return_value='collector-commit'), mock.patch.object(br, 'chain_version', return_value='collector-chain'):
            code, out = self.run_main(TID)
        self.assertEqual(code, 0)
        report = zipfile.ZipFile(out).read('report.md').decode()
        self.assertIn(f'## nxnative commit\n111122223333 (logged by logs/mac-app/{TID}.prev.log)', report)
        self.assertIn(f'## Shader chain version\n444455556666 (logged by logs/mac-app/{TID}.prev.log)', report)

    def test_mods_of_the_last_host_start(self):
        log = self.home / f'Library/Logs/nxnative/{TID}.log'
        log.write_text(f'[dm] build: commit aaaa, shader chain 111111111111, profile {TID}\n[dm] mods: cheat on: Old run\n'
                       f'[dm] mods: 0 ExeFS patches baked in, 0 RomFS overlays, 0 add-on content overlays, 0 code plugins, 1 cheat on\n'
                       f'[dm] build: commit bbbb, shader chain 222222222222, profile {TID}\n'
                       '[dm] mods: ExeFS patch 60fps.pchtxt baked into main (fnv64 0123456789abcdef)\n'
                       f'[dm] [RED] mods: RomFS overlay {self.home}/mods/gone/romfs is not a folder: nothing is read from it\n'
                       '[dm] cheats: unrelated line\n[dm] mods: cheat on: Infinite health\n'
                       '[dm] mods: 1 ExeFS patch baked in, 0 RomFS overlays, 0 add-on content overlays, 0 code plugins, 1 cheat on\n[dm] later: no mods here\n')
        code, out = self.run_main(TID)
        self.assertEqual(code, 0)
        report = zipfile.ZipFile(out).read('report.md').decode()
        block = report.split(f'Mods in the run (its "mods:" lines, logged by logs/mac-app/{TID}.log):\n```\n', 1)[1].split('\n```', 1)[0].splitlines()
        self.assertEqual(block, ['[dm] mods: ExeFS patch 60fps.pchtxt baked into main (fnv64 0123456789abcdef)',
                                 '[dm] [RED] mods: RomFS overlay ~/mods/gone/romfs is not a folder: nothing is read from it',
                                 '[dm] mods: cheat on: Infinite health',
                                 '[dm] mods: 1 ExeFS patch baked in, 0 RomFS overlays, 0 add-on content overlays, 0 code plugins, 1 cheat on'])
        self.assertLess(report.index('## Settings and environment overrides'), report.index('Mods in the run'))
        self.assertLess(report.index('Mods in the run'), report.index('## Logs and files included'))
        # A host from before the list
        log.write_text(f'[dm] build: commit cccc, shader chain 333333333333, profile {TID}\n[dm] cheats: off\n')
        code, out = self.run_main(TID)
        report = zipfile.ZipFile(out).read('report.md').decode()
        self.assertIn(f'Mods in the run: not recorded by logs/mac-app/{TID}.log (a host from before its "mods:" lines, or a run that ended before them)', report)
        # No run log at all
        log.unlink()
        code, out = self.run_main(TID)
        report = zipfile.ZipFile(out).read('report.md').decode()
        self.assertIn('Mods in the run: no run log collected', report)
        # An iPhone log's own list, never the Mac log's
        log.write_text(f'[dm] build: commit dddd, shader chain 444444444444, profile {TID}\n[dm] mods: cheat on: Mac only\n')
        ios = self.root / 'log.txt'
        ios.write_text(f'[dm] build: commit eeee, shader chain 555555555555, profile {TID}\n[dm] mods: none (no ExeFS patch baked in, no RomFS or add-on content overlay, no code plugin, no cheat on)\n')
        code, out = self.run_main(str(self.nsp), '--ios-log', str(ios))
        report = zipfile.ZipFile(out).read('report.md').decode()
        self.assertIn('Mods in the run (its "mods:" lines, logged by logs/ios/log.txt):\n```\n[dm] mods: none (', report)
        self.assertNotIn('Mac only', report.split('## Logs and files included')[0])
        # Missing --ios-log: says no run log collected instead of naming an uncollected log
        code, out = self.run_main(str(self.nsp), '--ios-log', str(self.root / 'missing.txt'))
        report = zipfile.ZipFile(out).read('report.md').decode()
        self.assertIn('Mods in the run: no run log collected', report)
        self.assertNotIn('Mac only', report.split('## Logs and files included')[0])

    def test_ios_log_provenance_does_not_use_mac_sources(self):
        (self.home / f'Library/Logs/nxnative/{TID}.log').write_text(f'[dm] build: commit mac111111111, shader chain aaaaaaaaaaaa, profile {TID}\n')
        self.nsp_app('Fake Game.app')
        ios = self.root / 'log.txt'
        ios.write_text(f'[dm] build: commit ios222222222, shader chain bbbbbbbbbbbb, profile {TID}\n')
        code, out = self.run_main(str(self.nsp), '--ios-log', str(ios))
        self.assertEqual(code, 0)
        report = zipfile.ZipFile(out).read('report.md').decode()
        self.assertIn('## nxnative commit\nios222222222 (logged by logs/ios/log.txt)', report)
        self.assertIn('## Shader chain version\nbbbbbbbbbbbb (logged by logs/ios/log.txt)', report)
        # Without a build line in --ios-log, do not cross-attribute Mac log or sibling Mac .app stamps.
        ios.write_text('early crash\n')
        code, out = self.run_main(str(self.nsp), '--ios-log', str(ios))
        self.assertEqual(code, 0)
        report = zipfile.ZipFile(out).read('report.md').decode()
        self.assertIn('## nxnative commit\nunknown (not recorded by the iPhone log)', report)
        self.assertIn('## Shader chain version\nunknown (not recorded by the iPhone log)', report)

    def test_data_bundle_msl_and_img_chain_fallback(self):
        app = self.root / 'Bundled.app'
        bundle_msl = app / 'Contents/PlugIns/ShaderLibraries.bundle/Contents/Resources/msl'
        bundle_msl.mkdir(parents=True)
        (bundle_msl / 'b-0123456789ab.img').write_bytes(b'img')
        res = app / 'Contents/Resources'; res.mkdir(parents=True)
        (app / 'Contents/Info.plist').write_bytes(plistlib.dumps({'DMTitleID': TID, 'CFBundleDisplayName': 'Bundled Game', 'CFBundleExecutable': 'nxnative'}))
        code, out = self.run_main(str(app))
        self.assertEqual(code, 0)
        report = zipfile.ZipFile(out).read('report.md').decode()
        self.assertIn('## Shader chain version\n0123456789ab\n', report)
        self.assertIn('Contents/PlugIns/ShaderLibraries.bundle/Contents/Resources/msl/b-0123456789ab.img', report)
        # An XSym placeholder at Contents/Resources/msl (older app on SMB) still finds ShaderLibraries.bundle.
        (res / 'msl').write_bytes(b'XSym\n' + b'0' * 1062)
        self.assertEqual(br.shader_dirs(app, None), ['Contents/PlugIns/ShaderLibraries.bundle/Contents/Resources/msl/b-0123456789ab.img'])
        # A symlink pointing outside the .app bundle is still ignored (both in Resources and PlugIns).
        outside = self.root / 'outside_msl'; (outside / 'b-fedcba987654').mkdir(parents=True)
        shutil.rmtree(app / 'Contents/PlugIns')
        (res / 'msl').unlink(); (res / 'msl').symlink_to(outside)
        self.assertEqual(br.shader_dirs(app, None), [])
        (app / 'Contents/PlugIns/ShaderLibraries.bundle/Contents/Resources').mkdir(parents=True)
        (app / 'Contents/PlugIns/ShaderLibraries.bundle/Contents/Resources/msl').symlink_to(outside)
        self.assertEqual(br.shader_dirs(app, None), [])

    def test_home_redacted(self):
        code, out = self.run_main(str(self.app))
        z = zipfile.ZipFile(out)
        for i in z.namelist():
            self.assertNotIn(str(self.home), z.read(i).decode(), i)
        self.assertIn('~/Games/x', z.read(f'logs/mac-app/{TID}.log').decode())
        self.assertIn('~/data', z.read('report.md').decode())

    def test_key_lines_dropped(self):
        code, out = self.run_main(TID)
        z = zipfile.ZipFile(out)
        t = z.read(f'logs/mac-app/{TID}.log').decode()
        self.assertNotIn(KEY, t); self.assertIn('ok', t); self.assertIn('1 line(s)', t)
        for line, bad in (('master_key_00 = ' + KEY, True), (f'"titlekey": "{KEY.upper()}"', True), ('aes_kek_generation_source = ' + KEY, True),
                          ('build ID main=' + KEY, False), ('key pressed, short abcd', False), ('keyboard 1234', False)):
            self.assertEqual(br.redact(line + '\n', '/nope')[1], 1 if bad else 0, line)

    def test_size_cap(self):
        (self.home / f'Library/Logs/nxnative/{TID}.log').write_text('HEAD\n' + 'x' * 100 + '\n' * 1 + ('line\n' * 5000) + 'TAIL\n')
        b, _ = br.collect(br.resolve(TID), None, home=str(self.home), file_cap=2000)
        t = b.files[f'logs/mac-app/{TID}.log']
        self.assertLess(len(t), 2500); self.assertIn('HEAD', t); self.assertIn('TAIL', t); self.assertIn('bytes cut here', t)
        b, _ = br.collect(br.resolve(str(self.nsp)), None, home=str(self.home), total_cap=300)
        self.assertLessEqual(b.used, 300); self.assertTrue(any('cap' in n for n in b.notes))

    def test_big_file_read_both_ends(self):
        p = self.root / 'big.log'; p.write_text('HEAD\n' + 'a' * (br.FILE_CAP * 2) + '\nTAIL\n')
        t = br.read_text(p)
        self.assertLess(len(t), br.FILE_CAP + 200); self.assertIn('HEAD', t); self.assertIn('TAIL', t)

    def test_large_log_cut_does_not_bypass_key_redaction(self):
        half = br.FILE_CAP // 2
        key_line = f'title_key = {KEY}\n'
        # At the head cut only half the value survives; at the tail cut the
        # entire value survives without the key name. Neither matches redaction.
        for side in ('head', 'tail'):
            with self.subTest(side=side):
                if side == 'head':
                    prefix = 'HEAD\n' + 'x' * (half - len('HEAD\n') - len('title_key = ') - 16 - 1) + '\n'
                    text = prefix + key_line + 'x' * br.FILE_CAP + '\nTAIL\n'
                else:
                    # Whitespace after '=' is valid key syntax. Leave enough
                    # that the bundle's final byte cap still keeps the value.
                    value = ' ' * 128 + KEY
                    suffix = '\n' + 'x' * (half - len(value) - len('\nTAIL\n') - 1) + '\nTAIL\n'
                    text = 'HEAD\n' + 'x' * br.FILE_CAP + '\ntitle_key =' + value + suffix
                path = self.home / f'Library/Logs/nxnative/{TID}.log'
                path.write_text(text)
                code, out = self.run_main(TID)
                self.assertEqual(code, 0)
                with zipfile.ZipFile(out) as z:
                    log = z.read(f'logs/mac-app/{TID}.log').decode()
                self.assertIn('HEAD\n', log); self.assertIn('TAIL\n', log)
                self.assertIn('bytes cut here', log)
                self.assertFalse(KEY[:16] in log, 'key material survived in the report zip')
                redacted, _ = br.redact(br.read_text(path), str(self.home))
                self.assertFalse(KEY[:16] in redacted, 'a cut line bypassed redaction')

    def test_large_log_keeps_complete_boundary_lines(self):
        head = b'HEAD\n' + b'h' * 122 + b'\n'
        tail = b'TAIL\n' + b't' * 123   # the final line has no newline
        middle = b'm' * 256 + b'\n'
        p = self.root / 'big.log'; p.write_bytes(head + middle + tail)
        with mock.patch.object(br, 'FILE_CAP', 256):
            text = br.read_text(p)
        self.assertTrue(text.startswith(head.decode()))
        self.assertTrue(text.endswith(tail.decode()))
        self.assertIn(f'{len(middle)} bytes cut here', text)

    def test_report_and_utf8_text_share_hard_caps(self):
        self.mocks[0].return_value = {'launcher.DM_TEST': '\u00e9' * 20000}
        for name in (f'{TID}.log', f'{TID}.prev.log'):
            (self.home / 'Library/Logs/nxnative' / name).write_text('log\n' * 600)
        code, out = self.run_main(str(self.app))
        self.assertEqual(code, 0)
        b, report = br.collect(br.resolve(str(self.app)), home=str(self.home), total_cap=5000, file_cap=2000)
        self.assertLessEqual(len(report.encode()), 2000)
        self.assertLessEqual(len(report.encode()) + sum(len(t.encode()) for t in b.files.values()), 5000)
        for cap in (0, 1, 20, 100, 2000):
            text, was_cut = br.cut('\u00e9' * 5000, cap)
            self.assertTrue(was_cut); self.assertLessEqual(len(text.encode()), cap)

    def test_explicit_keys_file_is_not_read(self):
        path = self.root / 'prod.keys'; path.write_text('synthetic decoy\n')
        with mock.patch('builtins.open', side_effect=AssertionError('must not read .keys')):
            self.assertIsNone(br.read_text(path))
        code, out = self.run_main(TID, '--ios-log', str(path))
        self.assertEqual(code, 0)
        self.assertNotIn('logs/ios/prod.keys', self.names(out))

    def test_missing_log_is_a_note(self):
        (self.home / f'Library/Logs/nxnative/{TID}.log').unlink()
        code, out = self.run_main(TID)
        self.assertEqual(code, 0)
        self.assertIn('not found', zipfile.ZipFile(out).read('report.md').decode())

    def test_ios_log_and_binary(self):
        ios = self.root / 'log.txt'; ios.write_text('ios line\n')
        code, out = self.run_main(TID, '--ios-log', str(ios))
        self.assertIn('logs/ios/log.txt', self.names(out))
        ios.write_bytes(b'\0\0binary')
        code, out = self.run_main(TID, '--ios-log', str(ios))
        self.assertEqual(code, 0); self.assertNotIn('logs/ios/log.txt', self.names(out))

    def test_crash_reports(self):
        d = self.home / 'Library/Logs/DiagnosticReports'
        for i in range(5):
            (d / f'dmhost-{i}.ips').write_text(f'crash {i}\n')
            os.utime(d / f'dmhost-{i}.ips', (time.time() - i * 60, time.time() - i * 60))
        (d / 'dmhost-old.ips').write_text('old\n'); os.utime(d / 'dmhost-old.ips', (time.time() - 30 * 86400, time.time() - 30 * 86400))
        (d / 'Safari-1.ips').write_text('other\n')
        code, out = self.run_main(TID)
        n = {i for i in self.names(out) if i.startswith('crash/')}
        self.assertEqual(n, {'crash/dmhost-0.ips', 'crash/dmhost-1.ips', 'crash/dmhost-2.ips'})

    def _put_gpu_event(self, folder, name, age_s=60, text=None):
        p = folder / name
        p.write_text(text or '{"bug_type":"284","timestamp":"2026-11-15 13:55:50.00 +0000"}\n{"process_name":"dmhost","analysis":{"restart_reason_desc":"firmware-detected lockup","signature":577}}\n')
        t = time.time() - age_s; os.utime(p, (t, t)); return p

    def _set_run_log(self, name, start_age_s, end_age_s):
        p = self.home / 'Library/Logs/nxnative' / name
        p.write_text('[RED] command buffer error: Caused GPU Hang Error\n')
        now = time.time()
        # Setting an earlier mtime also moves APFS st_birthtime back; the second call advances only mtime to the run's end.
        os.utime(p, (now - start_age_s, now - start_age_s))
        os.utime(p, (now - end_age_s, now - end_age_s))
        return p

    def test_gpu_event_reports_sources_filtering_and_cap(self):
        self._set_run_log(f'{TID}.log', 600, 10)
        user_d = self.home / 'Library/Logs/DiagnosticReports'
        self._put_gpu_event(user_d, 'gpuEvent-dmhost-2026-11-15-135550.ips', age_s=60)
        self._put_gpu_event(user_d, 'gpuEvent-Safari-2026-11-15-135551.ips', age_s=60)
        self._put_gpu_event(self.system, 'gpuEvent-dmhost-2026-11-15-135550.ips', age_s=50, text='{"bug_type":"284"}\n{"analysis":{"restart_reason_desc":"MMU interrupt"}}\n')   # same name in both folders: newer wins, once
        self._put_gpu_event(self.system, 'gpuEvent-dmhost-2026-11-15-135550.000.ips', age_s=55)
        self._put_gpu_event(self.system, 'gpuEvent--2026-11-15-135550.ips', age_s=55)          # unattributed empty process name
        self._put_gpu_event(self.system, 'gpuEvent-WindowServer-2026-11-15-135552.ips', age_s=55)
        self._put_gpu_event(self.system, 'gpuEvent-dmhost-2026-10-01-000000.ips', age_s=30 * 86400)
        (self.system / 'gpuEvent-dmhost-link.ips').symlink_to(self.system / 'gpuEvent-dmhost-2026-11-15-135550.000.ips')
        (user_d / 'dmhost-2026-11-15-135600.ips').write_text('crash\n')
        b, _ = br.collect(br.resolve(str(self.app)), home=str(self.home), system_reports=str(self.system))
        crash = {n for n in b.files if n.startswith('crash/')}
        self.assertEqual(crash, {'crash/dmhost-2026-11-15-135600.ips', 'crash/gpuEvent-dmhost-2026-11-15-135550.ips', 'crash/gpuEvent-dmhost-2026-11-15-135550.000.ips'})
        self.assertIn('MMU interrupt', b.files['crash/gpuEvent-dmhost-2026-11-15-135550.ips'])
        # Cap at GPU_EVENT_MAX (newest 10)
        for i in range(12):
            self._put_gpu_event(self.system, f'gpuEvent-dmhost-cap-{i:02d}.ips', age_s=20 + i)
        gpu, other = br.gpu_event_reports(str(self.home), ['dmhost'], str(self.system), windows=br.run_windows(str(self.home), TID))
        self.assertEqual(len(gpu), br.GPU_EVENT_MAX); self.assertEqual(other, 0)
        self.assertEqual(gpu[0].name, 'gpuEvent-dmhost-cap-00.ips')

    def test_gpu_event_reports_run_windows_and_no_log_fallback(self):
        self._set_run_log(f'{TID}.log', 600, 120)
        self._set_run_log(f'{TID}.prev.log', 7200, 6800)
        self._put_gpu_event(self.system, 'gpuEvent-dmhost-current.ips', age_s=300)
        self._put_gpu_event(self.system, 'gpuEvent-dmhost-margin.ips', age_s=60)      # within +120s after log's last write
        self._put_gpu_event(self.system, 'gpuEvent-dmhost-prev.ips', age_s=7000)      # during .prev.log run
        self._put_gpu_event(self.system, 'gpuEvent-dmhost-other.ips', age_s=3600)     # between runs: another game
        b, report = br.collect(br.resolve(str(self.app)), home=str(self.home), system_reports=str(self.system))
        crash = {n for n in b.files if n.startswith('crash/')}
        self.assertEqual(crash, {'crash/gpuEvent-dmhost-current.ips', 'crash/gpuEvent-dmhost-margin.ips', 'crash/gpuEvent-dmhost-prev.ips'})
        self.assertIn("1 from outside this game's last two Mac app runs left out", report)
        # No Mac app logs: fall back to last 7 days, explicitly marked as not matched
        (self.home / f'Library/Logs/nxnative/{TID}.log').unlink()
        (self.home / f'Library/Logs/nxnative/{TID}.prev.log').unlink()
        b, report = br.collect(br.resolve(str(self.app)), home=str(self.home), system_reports=str(self.system))
        self.assertIn('crash/gpuEvent-dmhost-other.ips', b.files)
        self.assertIn('not matched to this game', report)

    def _put_compiler(self, folder, name, responsible, age_s=60, coalition='com.apple.Terminal'):
        # what macOS writes when MTLCompilerService crashes (issue #2911: EXC_BAD_ACCESS in setReg, a mesh pipeline of the host): a one-line header, then the body naming the
        # process the service compiled for and the coalition of the app that launched it
        p = folder / name
        p.write_text('{"app_name":"MTLCompilerService","bug_type":"309","name":"MTLCompilerService"}\n'
                     '{\n  "procName" : "MTLCompilerService",\n  "parentProc" : "launchd",\n  "coalitionName" : "%s",\n  "responsibleProc" : "%s",\n'
                     '  "exception" : {"type":"EXC_BAD_ACCESS"},\n  "threads" : [{"frames":[{"symbol":"setReg"}]}]\n}\n' % (coalition, responsible))
        t = time.time() - age_s; os.utime(p, (t, t)); return p

    def test_compiler_reports_of_the_host_during_its_runs(self):
        self._set_run_log(f'{TID}.log', 600, 10)
        user_d, mine, other_app = self.home / 'Library/Logs/DiagnosticReports', f'org.nxnative.{TID.lower()}', 'org.nxnative.0100000000010000'
        self._put_compiler(user_d, 'MTLCompilerService-2026-11-16-174859.ips', 'dmhost', age_s=300)
        self._put_compiler(self.system, 'MTLCompilerService-2026-11-16-174900.ips', 'dmhost', age_s=200)
        self._put_compiler(user_d, 'MTLCompilerService-2026-11-16-174900.ips', 'dmhost', age_s=250)            # same name in both folders: the newer once
        self._put_compiler(user_d, 'MTLCompilerService-2026-11-16-174901.ips', 'Xcode', age_s=100)             # compiling for another process
        self._put_compiler(user_d, 'MTLCompilerService-2026-11-16-170000.ips', 'dmhost', age_s=3600)           # a terminal's host before this game's run: another game's
        self._put_compiler(user_d, 'MTLCompilerService-2026-11-16-150000.ips', 'dmhost', age_s=7200, coalition=mine)   # this app's coalition: this game's, outside the windows
        self._put_compiler(user_d, 'MTLCompilerService-2026-11-16-174902.ips', 'dmhost', age_s=90, coalition=other_app)   # another packed game's, inside the window
        self._put_compiler(user_d, 'MTLCompilerService-2026-10-01-000000.ips', 'dmhost', age_s=30 * 86400)    # older than 7 days
        (user_d / 'MTLCompilerService-link.ips').symlink_to(user_d / 'MTLCompilerService-2026-11-16-174859.ips')
        b, report = br.collect(br.resolve(str(self.app)), home=str(self.home), system_reports=str(self.system))
        crash = {n for n in b.files if n.startswith('crash/MTLCompilerService')}
        self.assertEqual(crash, {'crash/MTLCompilerService-2026-11-16-174859.ips', 'crash/MTLCompilerService-2026-11-16-174900.ips', 'crash/MTLCompilerService-2026-11-16-150000.ips'})
        self.assertIn('setReg', b.files['crash/MTLCompilerService-2026-11-16-174859.ips'])
        self.assertIn("Metal compiler crash reports: 1 from outside this game's last two Mac app runs and its build left out", report)
        self.assertNotIn('not matched to this game', report)
        # Capped at COMPILER_MAX, the newest first, with how many more were left out: one run can leave dozens of the same fault (#2911 attached 16)
        for i in range(8): self._put_compiler(user_d, f'MTLCompilerService-cap-{i:02d}.ips', 'dmhost', age_s=20 + i)
        comp, outside, more = br.compiler_reports(str(self.home), ['dmhost'], str(self.system), windows=br.run_windows(str(self.home), TID), bundle_id=mine)
        self.assertEqual([p.name for p, _ in comp], [f'MTLCompilerService-cap-{i:02d}.ips' for i in range(5)])
        self.assertEqual((outside, more), (1, 6))   # the earlier run's report; 8 + 3 kept, 5 taken
        b, report = br.collect(br.resolve(str(self.app)), home=str(self.home), system_reports=str(self.system))
        self.assertIn('Metal compiler crash reports: 6 more of these runs left out (the newest 5 taken)', report)
        # No Mac app log and no build: those of the last 7 days, this app's coalition matched and the others marked as not matched
        (self.home / f'Library/Logs/nxnative/{TID}.log').unlink()
        comp, outside, more = br.compiler_reports(str(self.home), ['dmhost'], str(self.system), bundle_id=mine)
        self.assertEqual(outside, 0); self.assertEqual(len(comp), 5)
        self.assertTrue(all(not ok for _, ok in comp))
        b, report = br.collect(br.resolve(str(self.app)), home=str(self.home), system_reports=str(self.system))
        self.assertIn('Metal compiler crash reports: 7 more from the last 7 days left out (the newest 5 taken)', report)
        self.assertNotIn('more of these runs left out', report)
        mine_only = [p for p in user_d.iterdir() if p.name.startswith('MTLCompilerService') and p.name != 'MTLCompilerService-2026-11-16-150000.ips']
        for p in mine_only: p.unlink()
        comp, _, _ = br.compiler_reports(str(self.home), ['dmhost'], str(self.system), bundle_id=mine)
        self.assertEqual({(p.name, ok) for p, ok in comp}, {('MTLCompilerService-2026-11-16-150000.ips', True), ('MTLCompilerService-2026-11-16-174900.ips', False)})

    def test_compiler_reports_of_the_nsp_scripts_build(self):
        # Only host-running build logs (pso_prebuild.log, pso_offline_mac.log, legacy pso_prewarm_mac.log, nro_capture.log) open build windows;
        # long non-host steps such as dmsh_build.log do not, avoiding false attribution during parallel title builds.
        self._set_run_log(f'{TID}.log', 600, 10)
        logs = self.nsp / f'{TID}_build' / 'logs'; logs.mkdir(parents=True, exist_ok=True)
        now = time.time()
        def set_window(path, start_age_s, end_age_s):
            path.write_text('build step\n')
            os.utime(path, (now - start_age_s, now - start_age_s))
            os.utime(path, (now - end_age_s, now - end_age_s))
        set_window(logs / 'pso_prebuild.log', 5000, 4000)
        set_window(logs / 'pso_offline_mac.log', 3500, 3000)
        set_window(logs / 'dmsh_build.log', 2800, 1500)   # shader translation only: must not open a host window
        d = self.home / 'Library/Logs/DiagnosticReports'
        self._put_compiler(d, 'MTLCompilerService-prebuild.ips', 'dmhost', age_s=4500)
        self._put_compiler(d, 'MTLCompilerService-offline.ips', 'dmhost', age_s=3200)
        self._put_compiler(d, 'MTLCompilerService-during-dmsh.ips', 'dmhost', age_s=2000)
        b, report = br.collect(br.resolve(str(self.nsp)), home=str(self.home), system_reports=str(self.system))
        self.assertIn('crash/MTLCompilerService-prebuild.ips', b.files)
        self.assertIn('crash/MTLCompilerService-offline.ips', b.files)
        self.assertNotIn('crash/MTLCompilerService-during-dmsh.ips', b.files)
        self.assertIn("Metal compiler crash reports: 1 from outside this game's last two Mac app runs and its build left out", report)

    def test_exit_codes(self):
        self.assertEqual(self.run_main('/nonexistent/thing')[0], 2)
        self.assertEqual(self.run_main(str(self.root))[0], 2)
        (self.nsp / 'AAAAAAAAAAAAAAAA_build').mkdir()
        self.assertEqual(self.run_main(str(self.nsp))[0], 2)   # two build folders: ambiguous
        self.assertEqual(self.run_main(TID, out=self.root / 'no/such/dir/o.zip')[0], 1)
        self.assertEqual(self.run_main()[0], 2)


if __name__ == '__main__':
    unittest.main()
