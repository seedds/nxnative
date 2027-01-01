"""NRO collection/rewrite cache lifecycle, using synthetic manifests and a fake rewriter; the JIT capture's stage."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/games'))
import game
sys.path.insert(0, str(REPO / 'dm/tools/tests'))
import test_jit_capture as jit
spec = importlib.util.spec_from_file_location('build_ipa_from_nsp', REPO / 'scripts/build_ipa_from_nsp.py')
nsp = importlib.util.module_from_spec(spec); spec.loader.exec_module(nsp)


class NroPack(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)
        self.repo = self.tmp / 'repo'; self.exe = self.tmp / 'game/ExeFS'; self.rom = self.exe.parent / 'RomFS'
        self.exe.mkdir(parents=True); self.rom.mkdir(); (self.exe / 'main').write_bytes(b'NSO0' + bytes(0x50))
        (self.rom / 'game.nrr').write_bytes(b'registered')
        for f in ('dm/tools/nro_collect.py', 'dm/tools/decomp.py', 'dm/tools/nso.py', 'dm/tools/nso_syms.py', 'dm/tools/patch_nso.py', 'dm/tools/nso_code.py', 'dm/tools/nso_asm.py', 'dm/tools/nso_match.py', 'dm/tools/sdk_patches.py', 'dm/gfx/tools/smash_arc.py'):
            p = self.repo / f; p.parent.mkdir(parents=True, exist_ok=True); p.write_text('v1\n')
        (self.repo / 'dm/tools/patch_nso.py').write_text('import nso, nso_syms, nso_match\n')
        (self.repo / 'dm/tools/nso.py').write_text('import decomp\n')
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
        (self.repo / 'dm/tools/decomp.py').write_text('v2\n'); self.build()
        self.assertEqual((self.collections, self.rewrites), (3, 2))   # nso.py imports decomp.py for LZ4 NSO segments
        (self.repo / 'dm/tools/nso_syms.py').write_text('v2\n'); self.build()
        self.assertEqual((self.collections, self.rewrites), (4, 3))   # the rewriter also reads symbols directly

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
        (self.repo / 'dm/tools/nso_match.py').write_text('# matcher changed\n')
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

    def test_capture_nro_passes_shader_map(self):
        sha = '44' * 32
        g = self.profile()
        seen = []

        def fake_boot(host, out, henv, rd, log, secs, ready):
            p = Path(henv['DM_NVN_SHMAP'])
            seen.append((p, p.is_file()))
            (Path(henv['DM_NRO_CAPTURE']) / f'{sha}.nro').write_bytes(b'captured')

        # Without a shader_map.tsv in the profile, capture_nro supplies a readable fallback map in rd.
        (self.nro_dir / 'missing.tsv').write_text(f'{sha}\tgame.nrr\n')
        with (mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'say'),
              mock.patch.object(nsp, 'build_mac_host', return_value=self.tmp / 'dmhost'),
              mock.patch.object(nsp, 'boot_mac', side_effect=fake_boot),
              mock.patch.object(nsp, 'rewrite', return_value=g)):
            nsp.capture_nro(sys.executable, self.tmp, self.exe, self.out, self.nro_dir, {}, self.logs, g, False)
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0][1])
        self.assertEqual(seen[0][0].name, 'shader_map.tsv')
        self.assertNotEqual(seen[0][0], g.table('shader_map.tsv'))

        # With shader_map.tsv present (e.g. provisional profile), capture_nro passes the profile's map.
        shmap = g.table('shader_map.tsv')
        shmap.write_text('# map\n')
        (self.nro_dir / 'missing.tsv').write_text(f'{sha}\tgame.nrr\n')
        with (mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'say'),
              mock.patch.object(nsp, 'build_mac_host', return_value=self.tmp / 'dmhost'),
              mock.patch.object(nsp, 'boot_mac', side_effect=fake_boot),
              mock.patch.object(nsp, 'rewrite', return_value=g)):
            nsp.capture_nro(sys.executable, self.tmp, self.exe, self.out, self.nro_dir, {}, self.logs, g, False)
        self.assertEqual(seen[1], (shmap, True))

    def test_capture_nro_loops_over_multiple_missing_hashes(self):
        opt, req1, req2 = 'aa' * 32, 'bb' * 32, 'cc' * 32
        g = self.profile(f'nro_optional\t{opt}\n')
        (self.nro_dir / 'missing.tsv').write_text(f'{opt}\topt.nrr\n{req1}\treq1.nrr\n{req2}\treq2.nrr\n')
        pending = iter((req1, req2))

        def fake_boot(host, out, henv, rd, log, secs, ready):
            (Path(henv['DM_NRO_CAPTURE']) / f'{next(pending)}.nro').write_bytes(b'captured')

        with (mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'say') as say,
              mock.patch.object(nsp, 'build_mac_host', return_value=self.tmp / 'dmhost') as mk_host,
              mock.patch.object(nsp, 'boot_mac', side_effect=fake_boot) as boot,
              mock.patch.object(nsp, 'rewrite', return_value=g) as rw):
            nsp.capture_nro(sys.executable, self.tmp, self.exe, self.out, self.nro_dir, {}, self.logs, g, False)
        self.assertEqual((mk_host.call_count, boot.call_count, rw.call_count), (2, 2, 2))
        self.assertEqual((self.nro_dir / 'missing.tsv').read_text(), f'{opt}\topt.nrr\n')
        opt_msgs = [c.args[0] for c in say.call_args_list if 'optional NRO' in c.args[0]]
        self.assertEqual(len(opt_msgs), 1)

    def test_capture_skips_appledouble_sidecar(self):
        # On an exFAT drive macOS writes `._<sha>.nro` beside the capture; it sorts first and is not the module (Mario Tennis Fever).
        sha = '55' * 32
        (self.nro_dir / 'missing.tsv').write_text(f'{sha}\tgame.nrr\n')
        g = self.profile()
        def fake_boot(host, out, henv, rd, log, secs, ready):
            cap = Path(henv['DM_NRO_CAPTURE'])
            (cap / f'._{sha}.nro').write_bytes(b'\x00\x05\x16\x07' + bytes(4092))
            self.assertFalse(ready())
            (cap / f'{sha}.nro').write_bytes(b'captured')
            self.assertTrue(ready())
        with (mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'say'),
              mock.patch.object(nsp, 'build_mac_host', return_value=self.tmp / 'dmhost'),
              mock.patch.object(nsp, 'boot_mac', side_effect=fake_boot),
              mock.patch.object(nsp, 'rewrite', return_value=g)):
            nsp.capture_nro(sys.executable, self.tmp, self.exe, self.out, self.nro_dir, {}, self.logs, g, False)
        self.assertEqual((self.nro_dir / 'nro0.nro').read_bytes(), b'captured')
        self.assertIn(f'nro0\t{sha}\t8\tgame.nrr\tcapture\n', (self.nro_dir / 'nro.tsv').read_text())

    def test_capture_jit_passes_shader_map(self):
        g = self.profile()
        shmap = g.table('shader_map.tsv')
        shmap.write_text('# map\n')
        game_dir = self.exe.parent
        work = self.tmp / 'work'
        seen = []

        def fake_boot(host, patched, henv, rd, log, secs, ready):
            p = Path(henv['DM_NVN_SHMAP'])
            seen.append((p, p.is_file()))
            (Path(henv['DM_JIT_CAPTURE']) / 'boot.jit').write_bytes(b'x' * ((1 << 20) + 1))
            return 0

        def fake_run(cmd, log, **kwargs):
            Path(log).write_text('ok\n')
            Path(cmd[-1]).mkdir(parents=True, exist_ok=True)

        with (mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'say'),
              mock.patch.object(nsp, 'jit_stamp', return_value='stamp'),
              mock.patch.object(nsp, 'build_mac_host', return_value=self.tmp / 'dmhost'),
              mock.patch.object(nsp, 'boot_mac', side_effect=fake_boot),
              mock.patch.object(nsp, 'run', side_effect=fake_run)):
            nsp.capture_jit(sys.executable, self.tmp, game_dir, self.out, work, {}, self.logs, g)
        self.assertEqual(seen, [(shmap, True), (shmap, True)])

    def jit_folder(self, name, run, words=None, play=None):
        """One run's captures as jit_capture.py reads them, every region at a base of its own: the boot request, or (play) a request that points at that code offset"""
        d = self.exe.parent / 'jit_capture' / name; d.mkdir(parents=True, exist_ok=True)
        main, rx, ro, tmem = (b + (run << 26) for b in (0x10_0000_0000, 0x20_0000_0000, 0x70_0000_0000, 0x71_0000_0000))
        regs = [('main', main, jit.MAIN), ('jit_rx', rx, jit.RX), ('jit_ro', ro, jit.RO), ('jit_tmem', tmem, 0x4000)]
        if play is None: jit.record(d, 1, 0, jit.mov64(16, main + 0x1234) + (words or [jit.BR_X16, jit.RET, jit.RET, jit.RET]), struct.pack('<QQ', 7, rx + 0x1c), regs, key='boot')
        else: jit.record(d, 4, 0x100, jit.mov64(17, rx + play) + [jit.RET], struct.pack('<II', 3, 0), regs, data=struct.pack('<II', 0x80003000, 1), key='dyn')
        return rx

    def jit_stage(self):
        """capture_jit on the folders there (no boot), with the real jit_capture.py and run: (its error, the events of --progress json)"""
        g = self.profile(); out, err = io.StringIO(), None; prog = nsp.Progress('json')
        with contextlib.redirect_stdout(out), mock.patch.object(nsp, 'PROG', prog):
            try: nsp.capture_jit(sys.executable, REPO, self.exe.parent, self.out, self.tmp / 'work', dict(os.environ, DM_GAMES_DIR=str(self.tmp / 'profile')), self.logs, g)
            except nsp.BuildError as e: err = e
            finally: prog.close()
        return err, [json.loads(ln) for ln in out.getvalue().splitlines()]   # every line is one JSON object

    def test_capture_jit_says_which_captures_the_image_lacks(self):
        # jit_capture.py leaves out a session whose code points at code no request holds, with a [RED] line, and builds the image from the rest (exit 0): the stage must not look clean
        nsp.prepare_jit_capture(self.exe.parent / 'jit_capture', self.out, self.profile())
        for i, name in enumerate(('boot1', 'boot2')): self.jit_folder(name, i)
        def said(events): return [e['msg'].split('] ', 1)[1] for e in events if e['ev'] == 'say' and '[RED]' in e['msg']]
        self.jit_folder('play', 2, play=0x10)   # points into the boot code: placed
        err, events = self.jit_stage()
        self.assertIsNone(err); self.assertEqual(said(events), [])
        self.assertIn('2 requests from 3 captures', events[-1]['summary'])
        rx = self.jit_folder('play', 2, play=0x200)
        err, events = self.jit_stage()
        self.assertIsNone(err)
        self.assertEqual(len(said(events)), 1, events); self.assertTrue(said(events)[0].startswith(f'[RED] capture session {rx:#x} left out'), events)
        self.assertEqual((events[-1]['ev'], events[-1]['ok']), ('stage_end', True)); self.assertIn('1 requests from 2 captures', events[-1]['summary'])
        # A failure prints the log's last lines, which hold the tool's [RED] lines: not said a second time
        self.jit_folder('route', 3, words=[jit.BR_X16, jit.RET, jit.RET, jit.jc.NOP])   # other code for the boot request
        err, events = self.jit_stage()
        self.assertIn('jit_capture.py exit code 1', str(err))
        text = '\n'.join(e.get('msg', '') for e in events)
        for line in ('[RED] requests that differ between captures: ', f'[RED] capture session {rx:#x} left out'): self.assertEqual(text.count(line), 1, text)

    def test_prepare_jit_capture_preserves_play_across_mac_first_and_route_changes(self):
        class FakeProfile:
            def __init__(self, route='', boot_route='', key_data='4:0-7'):
                self.vals = {'jit_route': route, 'jit_boot_route': boot_route, 'jit_key_data': key_data, 'jit_out_code': '4:entries=4,count=0x20004,size=0x20000'}
            def get(self, k, default=''): return self.vals.get(k, default)

        patched = self.tmp / 'patched'; patched.mkdir()
        (patched / 'main.patched.bin').write_bytes(b'aaaa')
        caps = self.tmp / 'jit_capture'
        g1 = FakeProfile(route='10:A', boot_route='4:A')
        with mock.patch.object(nsp, 'say') as say:
            # Mac build initializes stamp.json before play captures arrive
            nsp.prepare_jit_capture(caps, patched, g1)
            for d in ('boot1', 'boot2', 'route', 'play'):
                (caps / d).mkdir(parents=True, exist_ok=True)
                (caps / d / 'k.jit').write_bytes(b'x')
            # Subsequent iOS build with identical modules & keys keeps play/
            nsp.prepare_jit_capture(caps, patched, g1)
            self.assertTrue((caps / 'play/k.jit').is_file())
            self.assertEqual(say.call_count, 0)
            # Changing jit_route clears only route/
            nsp.prepare_jit_capture(caps, patched, FakeProfile(route='20:B', boot_route='4:A'))
            self.assertFalse((caps / 'route').exists())
            self.assertTrue((caps / 'boot1/k.jit').is_file())
            self.assertTrue((caps / 'play/k.jit').is_file())
            # Changing jit_boot_route clears only boot1/ and boot2/
            (caps / 'route').mkdir(); (caps / 'route/k.jit').write_bytes(b'x')
            nsp.prepare_jit_capture(caps, patched, FakeProfile(route='20:B', boot_route='6:A'))
            self.assertFalse((caps / 'boot1').exists())
            self.assertFalse((caps / 'boot2').exists())
            self.assertTrue((caps / 'route/k.jit').is_file())
            self.assertTrue((caps / 'play/k.jit').is_file())
            # Changing module size clears everything with [RED]
            (patched / 'main.patched.bin').write_bytes(b'aaaaaaaa')
            nsp.prepare_jit_capture(caps, patched, FakeProfile(route='20:B', boot_route='6:A'))
            self.assertFalse((caps / 'play').exists())
            self.assertTrue(any('[RED]' in str(c.args[0]) for c in say.call_args_list))

    def test_provisional_main_runs_heap_check_before_capture_nro_and_region_check_after(self):
        import os
        import struct
        sys.path.insert(0, str(REPO / 'dm/tools'))
        import nacp
        import profile_guess
        import romfs_image

        env_before = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(env_before)))
        tid = 0x0400FACE00001001
        build = self.tmp / f'{tid:016X}_build'
        vdir = build / 'extract/v0'
        (vdir / 'ExeFS').mkdir(parents=True)
        rom_src = vdir / '.romfs_src'; rom_src.mkdir(parents=True)
        (rom_src / 'marker').write_bytes(b'ok')
        romfs_image.pack(rom_src, vdir / 'RomFS.img')
        shutil.rmtree(rom_src)
        # Minimal AArch64 NPDM + minimal uncompressed NSO0 with matching build ID.
        npdm_bytes = bytearray(0x100)
        npdm_bytes[:4] = b'META'; npdm_bytes[0x0C] = 1
        struct.pack_into('<II', npdm_bytes, 0x70, 0x80, 0x20)
        npdm_bytes[0x80:0x84] = b'ACI0'; struct.pack_into('<Q', npdm_bytes, 0x90, tid)
        (vdir / 'ExeFS/main.npdm').write_bytes(npdm_bytes)
        text = bytearray(0x60)
        struct.pack_into('<I', text, 4, 0x08); text[0x08:0x0C] = b'MOD0'
        struct.pack_into('<i', text, 0x0C, 0x10)
        struct.pack_into('<qQ', text, 0x18, 6, 0x48); struct.pack_into('<qQ', text, 0x28, 5, 0x48)
        nso = bytearray(0x100) + text
        nso[:4] = b'NSO0'
        struct.pack_into('<III', nso, 0x10, 0x100, 0, len(text))
        struct.pack_into('<III', nso, 0x20, 0x100 + len(text), 0x1000, 0)
        struct.pack_into('<III', nso, 0x30, 0x100 + len(text), 0x1000, 0)
        struct.pack_into('<I', nso, 0x60, len(text))
        nso[0x40:0x50] = bytes.fromhex('55' * 16)
        (vdir / 'ExeFS/main').write_bytes(nso)
        pdir = build / 'profile' / f'{tid:016X}'; pdir.mkdir(parents=True)
        (pdir / 'game.tsv').write_text(
            f'title_id\t{tid:016X}\nprogram_id\t{tid:016X}\nname\tProvisional NRO Game\n'
            f'ipa\tProvisionalNro.ipa\nbuild\tv0\t1.0.0\tmain={"55" * 16}\npackage\tv0\nshader_versions\tv0\n'
            f'modules\tmain\nromfs_marker\tmarker\nmem_reserve\t0x140000000\nmem_alias\t0x118000000\nmem_stack\t0x10000000\n'
        )
        events = []
        sized = []

        def fake_heap_check(repo, d, patched, work, env, logs, g):
            events.append('heap_check')
            (g.dir / 'game.tsv').write_text((g.dir / 'game.tsv').read_text().replace('0x140000000', '0x340000000') + '# heap check: test\n')
            return game.Game(g.dir)

        def fake_capture_nro(py, repo, exe_dir, out, nro_dir, env, logs, g, provisional, **_kw):
            events.append('capture_nro')
            sized.append(g.get('mem_reserve'))
            return g

        def fake_region_check(repo, d, patched, work, env, logs, g, mac_only=False, *, aoc=None):
            events.append('region_check')
            raise RuntimeError('stop after region_check')

        args = nsp.parse_args([str(build), '--platform', 'mac'])
        nsp.__dict__.update(pg=profile_guess, nacp=nacp)
        with (mock.patch.object(nsp, 'find_repo', return_value=REPO),
              mock.patch.object(nsp, 'apple_silicon', return_value=True),
              mock.patch.object(nsp, 'check_prereqs'), mock.patch.object(nsp, 'check_metal'),
              mock.patch.object(nsp, 'build_sources', return_value={'graphics': ('nvn', 'NVN'), 'glslc_capture': (False, ''), 'vk_capture': (False, ''), 'gl_capture': (False, ''), 'ue_decode': (False, ''), 'oodle_packs': (False, ''), 'ue_legacy': (False, '')}),
              mock.patch.object(nsp, 'rewrite', side_effect=lambda *a, **_kw: (events.append('rewrite'), a[6])[1]),
              mock.patch.object(nsp, 'chain_header', side_effect=lambda *a: events.append('chain_header')),
              mock.patch.object(nsp, 'provisional_prep', side_effect=lambda *a: events.append('provisional_prep')),
              mock.patch.object(profile_guess, 'heap_check_needed', return_value=True),
              mock.patch.object(profile_guess, 'has_va', return_value=True),
              mock.patch.object(nsp, 'heap_check', side_effect=fake_heap_check),
              mock.patch.object(nsp, 'capture_nro', side_effect=fake_capture_nro),
              mock.patch.object(nsp, 'region_check', side_effect=fake_region_check)):
            with self.assertRaisesRegex(RuntimeError, 'stop after region_check'):
                nsp.main(args)
        self.assertEqual(events, ['rewrite', 'chain_header', 'provisional_prep', 'heap_check', 'capture_nro', 'region_check'])
        self.assertEqual(sized, ['0x340000000'])


if __name__ == '__main__': unittest.main()
