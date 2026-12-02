"""NRO collection/rewrite cache lifecycle, using synthetic manifests and a fake rewriter."""
import importlib.util
from pathlib import Path
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/games'))
import game
spec = importlib.util.spec_from_file_location('build_ipa_from_nsp', REPO / 'scripts/build_ipa_from_nsp.py')
nsp = importlib.util.module_from_spec(spec); spec.loader.exec_module(nsp)


class NroPack(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)
        self.repo = self.tmp / 'repo'; self.exe = self.tmp / 'game/ExeFS'; self.rom = self.exe.parent / 'RomFS'
        self.exe.mkdir(parents=True); self.rom.mkdir(); (self.exe / 'main').write_bytes(b'NSO0' + bytes(0x50))
        (self.rom / 'game.nrr').write_bytes(b'registered')
        for f in ('dm/tools/nro_collect.py', 'dm/tools/nso_syms.py', 'dm/tools/patch_nso.py', 'dm/tools/nso_code.py', 'dm/tools/nso_asm.py', 'dm/tools/nso_match.py', 'dm/tools/sdk_patches.py', 'dm/gfx/tools/smash_arc.py'):
            p = self.repo / f; p.parent.mkdir(parents=True, exist_ok=True); p.write_text('v1')
        self.out = self.tmp / 'patched_test'; self.logs = self.tmp / 'logs'; self.logs.mkdir()
        self.g = types.SimpleNamespace(words=lambda k: ['main'], modules_in=lambda folder: ['main'])
        self.row = 'refused\t' + 'ab' * 32 + '\t128\tgame.nrr\tloose sdk.nro\n'
        self.collections = self.rewrites = 0
        for cm in (mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'run', self.collect),
                   mock.patch.object(nsp.proc_group, 'Group', self.rewrite_process), mock.patch.object(nsp.time, 'sleep')):
            cm.__enter__(); self.addCleanup(cm.__exit__, None, None, None)

    def collect(self, cmd, log, **kwargs):
        self.collections += 1; dst = Path(cmd[3]); dst.mkdir(parents=True)
        (dst / 'nro.tsv').write_text('# name\tsha256\tsize\tnrr\twhere\n' + self.row)

    def rewrite_process(self, cmd, **kwargs):
        self.rewrites += 1
        out, mod = Path(cmd[3]), cmd[4]
        (out / f'{mod}.patched.bin').write_bytes(b'rewritten')
        (out / f'{mod}.fixups.tsv').write_text('# BUILD_ID\taaa\n')
        (out / f'{mod}.gates.tsv').write_text('')
        return types.SimpleNamespace(p=types.SimpleNamespace(poll=lambda: 0, returncode=0), finish=lambda: 0, stragglers=[])

    def build(self): nsp.rewrite(sys.executable, self.repo, self.exe, self.out, {}, self.logs, self.g)

    def test_refused_only_manifest_survives_and_invalidates_rewrite(self):
        self.build()
        self.assertIn(self.row, (self.out / 'nro.tsv').read_text())
        self.build(); self.assertEqual((self.collections, self.rewrites), (1, 1))
        self.row = self.row.replace('ab' * 32, 'cd' * 32)
        (self.rom / 'game.nrr').write_bytes(b'new registration')
        self.build()
        self.assertIn(self.row, (self.out / 'nro.tsv').read_text())
        self.assertEqual((self.collections, self.rewrites), (2, 2))

    def test_parser_changes_recollect(self):
        self.build()
        (self.repo / 'dm/gfx/tools/smash_arc.py').write_text('v2'); self.build()
        self.assertEqual((self.collections, self.rewrites), (2, 1))   # identical collected bytes can reuse the rewrite
        (self.repo / 'dm/tools/nso_syms.py').write_text('v2'); self.build()
        self.assertEqual((self.collections, self.rewrites), (3, 2))   # the rewriter also reads symbols directly

    def test_removed_registration_drops_stale_manifest(self):
        self.build(); (self.rom / 'game.nrr').unlink(); self.build()
        self.assertFalse((self.out / 'nro.tsv').exists())
        self.assertFalse((self.tmp / 'nro_test').exists())
        self.assertEqual(self.rewrites, 2)

    def test_missing_rewrite_product_invalidates_reuse(self):
        self.build()
        for missing in ('main.patched.bin', 'main.fixups.tsv', 'main.gates.tsv', 'nro.tsv'):
            with self.subTest(missing=missing):
                (self.out / missing).unlink()
                before = self.rewrites
                self.build()
                self.assertEqual(self.rewrites, before + 1)
                self.assertTrue((self.out / missing).is_file())

    def test_incomplete_staged_rewrite_fails_without_publishing(self):
        def partial(cmd, **kwargs):
            (Path(cmd[3]) / f'{cmd[4]}.patched.bin').write_bytes(b'only-bin')
            return types.SimpleNamespace(p=types.SimpleNamespace(poll=lambda: 0, returncode=0), finish=lambda: 0, stragglers=[])
        with mock.patch.object(nsp.proc_group, 'Group', partial):
            with self.assertRaisesRegex(nsp.BuildError, 'main.fixups.tsv.*main.gates.tsv'):
                self.build()
        self.assertFalse(self.out.exists())
        self.assertFalse(self.out.with_name(self.out.name + '.key').exists())

    def test_unknown_build_reuse_counts_selected_rules_and_matcher(self):
        selected = self.repo / 'dm/games/0100000000000001/patches.py'
        foreign = self.repo / 'dm/games/0100000000000002/patches.py'
        for p in (selected, foreign): p.parent.mkdir(parents=True); p.write_text('MATCH_CUTS = {}')
        env = {'DM_GAME': selected.parent.name, 'DM_GAMES_DIR': '/derived/profile', 'DM_GAMES_FIRST': '1'}
        def build(): nsp.rewrite(sys.executable, self.repo, self.exe, self.out, env, self.logs, self.g)
        build(); build(); self.assertEqual(self.rewrites, 1)
        foreign.write_text('MATCH_CUTS = {} # unrelated change')
        build(); self.assertEqual(self.rewrites, 1)
        selected.write_text('MATCH_CUTS = {} # selected change')
        build(); self.assertEqual(self.rewrites, 2)
        (self.repo / 'dm/tools/nso_match.py').write_text('matcher changed')
        build(); self.assertEqual(self.rewrites, 3)
        env['DM_GAME'] = foreign.parent.name
        build(); self.assertEqual(self.rewrites, 4)


class CaptureNro(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)
        self.exe = self.tmp / 'game/ExeFS'; self.rom = self.exe.parent / 'RomFS'
        self.exe.mkdir(parents=True); self.rom.mkdir()
        self.out = self.tmp / 'work/patched_v0'; self.nro_dir = self.tmp / 'work/nro_v0'; self.logs = self.tmp / 'logs'
        for d in (self.out, self.nro_dir, self.logs): d.mkdir(parents=True)
        (self.nro_dir / 'nro.tsv').write_text('# name\tsha256\tsize\tnrr\twhere\n')

    def profile(self, extra=''):
        pdir = self.tmp / 'profile/0100000000000001'; pdir.mkdir(parents=True, exist_ok=True)
        (pdir / 'game.tsv').write_text('title_id\t0100000000000001\nmodules\tmain\n' + extra)
        return game.Game(pdir)

    def test_missing_without_nro_optional_captures(self):
        sha = '11' * 32
        (self.nro_dir / 'missing.tsv').write_text(f'{sha}\tgame.nrr\n')
        g = self.profile()
        def fake_boot(host, out, henv, rd, log, secs, ready):
            (Path(henv['DM_NRO_CAPTURE']) / f'{sha}.nro').write_bytes(b'captured')
            self.assertTrue(ready())
        with (mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'say'),
              mock.patch.object(nsp, 'build_mac_host', return_value=self.tmp / 'dmhost') as mk_host,
              mock.patch.object(nsp, 'boot_mac', side_effect=fake_boot) as boot,
              mock.patch.object(nsp, 'rewrite', return_value=g) as rw):
            res = nsp.capture_nro(sys.executable, self.tmp, self.exe, self.out, self.nro_dir, {}, self.logs, g, False)
            self.assertIs(res, g)
            self.assertEqual((mk_host.call_count, boot.call_count, rw.call_count), (1, 1, 1))
            self.assertEqual((self.nro_dir / 'nro0.nro').read_bytes(), b'captured')
            self.assertIn(f'nro0\t{sha}\t8\tgame.nrr\tcapture\n', (self.nro_dir / 'nro.tsv').read_text())
            self.assertEqual((self.nro_dir / 'missing.tsv').read_text(), '')
            # A follow-up call with the now-empty missing.tsv returns without booting.
            res2 = nsp.capture_nro(sys.executable, self.tmp, self.exe, self.out, self.nro_dir, {}, self.logs, g, False)
            self.assertIs(res2, g)
            self.assertEqual((mk_host.call_count, boot.call_count), (1, 1))

    def test_nro_optional_skips_only_listed_hashes(self):
        opt, req = '22' * 32, '33' * 32
        g = self.profile(f'nro_optional\t{opt}\n')
        (self.nro_dir / 'missing.tsv').write_text(f'{opt}\tgame.nrr\n')
        with (mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'say'),
              mock.patch.object(nsp, 'build_mac_host') as mk_host, mock.patch.object(nsp, 'boot_mac') as boot):
            self.assertIs(nsp.capture_nro(sys.executable, self.tmp, self.exe, self.out, self.nro_dir, {}, self.logs, g, False), g)
            self.assertEqual((mk_host.call_count, boot.call_count), (0, 0))
        (self.nro_dir / 'missing.tsv').write_text(f'{opt}\topt.nrr\n{req}\treq.nrr\n')
        def fake_boot(host, out, henv, rd, log, secs, ready):
            (Path(henv['DM_NRO_CAPTURE']) / f'{req}.nro').write_bytes(b'required')
        with (mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'say'),
              mock.patch.object(nsp, 'build_mac_host', return_value=self.tmp / 'dmhost') as mk_host,
              mock.patch.object(nsp, 'boot_mac', side_effect=fake_boot) as boot,
              mock.patch.object(nsp, 'rewrite', return_value=g) as rw):
            nsp.capture_nro(sys.executable, self.tmp, self.exe, self.out, self.nro_dir, {}, self.logs, g, False)
            self.assertEqual((mk_host.call_count, boot.call_count, rw.call_count), (1, 1, 1))
            self.assertEqual((self.nro_dir / 'missing.tsv').read_text(), f'{opt}\topt.nrr\n')
            # Once only the optional hash remains, capture_nro stops without booting again.
            nsp.capture_nro(sys.executable, self.tmp, self.exe, self.out, self.nro_dir, {}, self.logs, g, False)
            self.assertEqual((mk_host.call_count, boot.call_count), (1, 1))


if __name__ == '__main__': unittest.main()
