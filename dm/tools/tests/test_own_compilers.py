"""The Metal compiler policy (minimum + recommended/tested, GitHub issues #242 and #717): dm/gfx/tools/own_compilers.py requires the pinned spirv-cross,
allows Metal compilers at or above MIN_METAL_VERSION (Xcode 27.0 / 32023.920) with a note when they differ from the recommended tested compiler in
dmsh_chain.lock (Xcode 27.2), and stops on compilers below the minimum (or unparseable) unless DM_ALLOW_OTHER_METAL=1. --check-metal --strict enforces
the exact recommended lock for CI. A missing compiler or another translator still fails as dmsh_build.py reports it.
The NSP script checks the Metal compiler before an NVN game's shader steps (check_metal), prints any note for an accepted untested compiler, and
ALLOW_OTHER_METAL / --allow-other-metal skips the check and passes the override to the shader step. No Xcode, translator or game files needed."""
import importlib.util
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
import dmsh_chain  # noqa: E402
import own_compilers  # noqa: E402
spec = importlib.util.spec_from_file_location('build_ipa_from_nsp', REPO / 'scripts/build_ipa_from_nsp.py')
assert spec and spec.loader
nsp = importlib.util.module_from_spec(spec); spec.loader.exec_module(nsp)

with open(dmsh_chain.LOCK) as _f: LOCKED = dict(l.rstrip('\n').split('\t', 1) for l in _f if '\t' in l and not l.startswith('#'))
OLDER = 'Apple metal version 32023.850 (metalfe-32023.850.10)'   # below minimum (Xcode 26's, say)
AT_MIN = 'Apple metal version 32023.920 (metalfe-32023.920.1)'   # at minimum (Xcode 27.0)
ACCEPTED_OLD = 'Apple metal version 32023.921 (metalfe-32023.921.6)'   # above minimum, below recommended (Xcode 27.1)
NEWER = 'Apple metal version 32023.925 (metalfe-32023.925.2)'   # above recommended (Xcode 27.3)


def mismatch(key, actual): return f'{key}: lock {LOCKED[key]} / actual {actual}'


class VersionParsing(unittest.TestCase):
    def test_parse_metal_version(self):
        self.assertEqual(own_compilers.parse_metal_version(LOCKED['metal_macosx']), (32023, 922, 4))
        self.assertEqual(own_compilers.parse_metal_version(ACCEPTED_OLD), (32023, 921, 6))
        self.assertEqual(own_compilers.parse_metal_version('Apple metal version 32023.920'), (32023, 920))
        self.assertIsNone(own_compilers.parse_metal_version('missing'))
        self.assertIsNone(own_compilers.parse_metal_version('clang version 17.0.0'))

    def test_meets_minimum(self):
        for ok in (AT_MIN, 'Apple metal version 32023.920', ACCEPTED_OLD, LOCKED['metal_macosx'], NEWER, 'Apple metal version 32024.1 (metalfe-32024.1.0)'):
            self.assertTrue(own_compilers.meets_minimum(ok), ok)
        for bad in (OLDER, 'Apple metal version 32023.919 (metalfe-32023.919.9)', 'Apple metal version 31001.143 (metalfe-31001.143.1)', 'unknown', ''):
            self.assertFalse(own_compilers.meets_minimum(bad), bad)


class CheckTools(unittest.TestCase):
    def check(self, bad, allow=False):
        env = {k: v for k, v in os.environ.items() if k != own_compilers.ALLOW}
        if allow: env[own_compilers.ALLOW] = '1'
        out = io.StringIO()
        with mock.patch.object(own_compilers, 'strict', lambda: list(bad)), mock.patch.dict(os.environ, env, clear=True), redirect_stdout(out):
            return own_compilers.check_tools(), out.getvalue()

    def test_below_minimum_metal_stops(self):
        for key in ('metal_macosx', 'metal_iphoneos'):
            for actual in (OLDER, 'unparseable compiler'):
                with self.subTest(key=key, actual=actual), self.assertRaises(SystemExit) as e: self.check([mismatch(key, actual)])
                msg = str(e.exception.code)
                self.assertTrue(msg.startswith('[RED] '), msg)
                for want in (key, actual, LOCKED[key], own_compilers.MIN_METAL_VERSION, f'Xcode {own_compilers.MIN_XCODE_VERSION}',
                             f'Xcode {own_compilers.XCODE_VERSION}', 'macOS 26.6', 'xcodebuild -downloadComponent MetalToolchain',
                             'DM_ALLOW_OTHER_METAL=1', '#242'):
                    self.assertIn(want, msg)

    def test_at_or_above_minimum_metal_warns_and_continues(self):
        for actual in (AT_MIN, ACCEPTED_OLD, NEWER):
            with self.subTest(actual=actual):
                bad, out = self.check([mismatch('metal_macosx', actual), mismatch('metal_iphoneos', actual)])
                self.assertEqual(bad, [])
                self.assertTrue(out.startswith('note: built with this Mac\'s compilers, not the recommended tested one (dmsh_chain.lock): '), out)
                self.assertIn(f'metal_macosx {actual}', out)
                self.assertIn(own_compilers.MIN_METAL_VERSION, out)
                self.assertIn(f'Xcode {own_compilers.MIN_XCODE_VERSION}', out)
                self.assertIn(LOCKED['metal_macosx'], out)
                self.assertIn(f'Xcode {own_compilers.XCODE_VERSION}', out)
                self.assertNotIn('DM_ALLOW_OTHER_METAL=1', out)

    def test_mixed_sdks_stop_when_one_is_below_minimum(self):
        with self.assertRaises(SystemExit) as e:
            self.check([mismatch('metal_macosx', NEWER), mismatch('metal_iphoneos', OLDER)])
        msg = str(e.exception.code)
        self.assertIn('metal_iphoneos', msg)
        self.assertIn(OLDER, msg)
        self.assertNotIn('metal_macosx', msg)

    def test_other_metal_says_to_select_the_tested_xcode(self):   # another Xcode selected downloads its own toolchain again (GitHub issue #717)
        sel = ' (selected: Xcode 27.3 in /Applications/Xcode.app/Contents/Developer)'
        for strict_mode in (False, True):
            with self.subTest(strict=strict_mode), mock.patch.object(own_compilers, 'selected_xcode', lambda: sel):
                msg = own_compilers.other_metal_message([('metal_macosx', LOCKED['metal_macosx'], OLDER)], strict=strict_mode)
            app = own_compilers.XCODE_APP
            for want in (sel, 'https://developer.apple.com/download/all/', f'sudo xcode-select -s {app}', f'DEVELOPER_DIR={app}/Contents/Developer'):
                self.assertIn(want, msg)
            self.assertLess(msg.index('xcode-select -s'), msg.index('-downloadComponent'), 'select the recommended Xcode before downloading its toolchain')

    def test_selected_xcode_without_xcode(self):   # no xcode-select or xcodebuild: the message goes without the selected Xcode
        with mock.patch.object(own_compilers.subprocess, 'run', side_effect=FileNotFoundError):
            self.assertEqual(own_compilers.selected_xcode(), '')

    def test_below_minimum_metal_allowed_with_override(self):
        bad, out = self.check([mismatch('metal_macosx', OLDER), mismatch('metal_iphoneos', OLDER)], allow=True)
        self.assertEqual(bad, [])
        self.assertTrue(out.startswith('note: built with this Mac\'s compilers'), out)
        self.assertIn(f'metal_macosx {OLDER}', out); self.assertIn(LOCKED['metal_macosx'], out); self.assertIn('DM_ALLOW_OTHER_METAL=1', out)

    def test_other_spirv_cross_stops_even_with_metal_override(self):
        failure = mismatch('spirv-cross', '0123456789abcdef')
        for allow in (False, True):
            bad, out = self.check([failure], allow=allow)
            self.assertEqual(bad, [failure]); self.assertEqual(out, '')

    def test_missing_or_translator_still_fail(self):   # returned to dmsh_build.py, which stops with its own message
        xlate = mismatch('dmsh_xlate', '0' * 16)
        for bad, want in (([mismatch('metal_macosx', 'missing')],) * 2, ([mismatch('spirv-cross', 'missing')],) * 2, ([xlate, mismatch('metal_macosx', OLDER)], [xlate])):
            got, out = self.check(bad)
            self.assertEqual(got, want); self.assertEqual(out, '')

    def test_missing_ios_compiler_fails_only_for_ios(self):   # a Mac-only build (DMSH_TARGETS=mac) on a Mac without Xcode's iOS platform
        missing = mismatch('metal_iphoneos', 'missing')
        for targets, want in (('mac', []), ('mac,ios', [missing]), ('ios', [missing])):
            with self.subTest(targets=targets), mock.patch.dict(os.environ, {'DMSH_TARGETS': targets}):
                self.assertEqual(self.check([missing])[0], want)
        with mock.patch.dict(os.environ, {'DMSH_TARGETS': 'mac'}): self.assertEqual(self.check([mismatch('metal_macosx', 'missing')])[0], [mismatch('metal_macosx', 'missing')])

    def test_check_metal(self):   # --check-metal (minimum + note) and --check-metal --strict (exact recommended lock for CI)
        cases = (
            (LOCKED['metal_macosx'], False, False, False, False),
            (LOCKED['metal_macosx'], False, True, False, False),
            (NEWER, False, False, False, True),
            (ACCEPTED_OLD, False, False, False, True),
            (AT_MIN, False, False, False, True),
            (NEWER, False, True, True, False),
            (NEWER, True, True, True, False),   # --strict ignores DM_ALLOW_OTHER_METAL
            (OLDER, False, False, True, False),
            (OLDER, True, False, False, True),
            ('missing', False, False, False, False),
            ('missing', False, True, False, False),
        )
        for actual, allow, strict_mode, want_stop, want_note in cases:
            with self.subTest(actual=actual, allow=allow, strict=strict_mode):
                env = {k: v for k, v in os.environ.items() if k != own_compilers.ALLOW}
                if allow: env[own_compilers.ALLOW] = '1'
                with mock.patch.object(own_compilers, 'metal_version', lambda sdk, a=actual: a), mock.patch.dict(os.environ, env, clear=True):
                    stop, note = own_compilers.inspect_metal(strict=strict_mode)
                    self.assertEqual(own_compilers.check_metal(strict=strict_mode), stop)
                self.assertEqual(bool(stop), want_stop)
                self.assertEqual(bool(note), want_note)
                if want_stop: self.assertIn(f'metal_macosx {actual}', stop); self.assertIn(f'metal_iphoneos {actual}', stop)
                if want_note: self.assertIn(f'metal_macosx {actual}', note); self.assertIn(f'metal_iphoneos {actual}', note)

    def test_metal_version_retries_with_kill_cache_on_stale_xcrun_db(self):
        calls = []
        def fake_run(cmd, **_kw):
            calls.append(cmd)
            if '--kill-cache' in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout=LOCKED['metal_macosx'] + '\n', stderr='')
            return subprocess.CompletedProcess(cmd, 1, stdout='', stderr='missing Metal Toolchain')
        with mock.patch.object(own_compilers.subprocess, 'run', fake_run):
            self.assertEqual(own_compilers.metal_version('macosx'), LOCKED['metal_macosx'])
        self.assertEqual(calls, [
            ['xcrun', '-sdk', 'macosx', 'metal', '--version'],
            ['xcrun', '--kill-cache', '-sdk', 'macosx', 'metal', '--version'],
        ])
        import tool_lock
        tcalls = []
        def fake_tl_run(cmd, **_kw):
            tcalls.append(cmd)
            if cmd[0] == 'xcrun':
                if '--kill-cache' in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=LOCKED['metal_macosx'] + '\n', stderr='')
                return subprocess.CompletedProcess(cmd, 1, stdout='', stderr='missing Metal Toolchain')
            return subprocess.CompletedProcess(cmd, 0, stdout='abc\n', stderr='')
        with mock.patch.object(tool_lock.subprocess, 'run', fake_tl_run), mock.patch.object(tool_lock, 'xlate_embedded', lambda: 'abc'):
            now = tool_lock.tools_now(check_metal=True)
        self.assertEqual(now['metal_macosx'], LOCKED['metal_macosx'])
        self.assertEqual(now['metal_iphoneos'], LOCKED['metal_macosx'])
        self.assertIn(['xcrun', '--kill-cache', '-sdk', 'macosx', 'metal', '--version'], tcalls)
        self.assertIn(['xcrun', '--kill-cache', '-sdk', 'iphoneos', 'metal', '--version'], tcalls)


class NspScript(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)

    def test_stops_with_the_script_override(self):
        msg = own_compilers.other_metal_message([('metal_macosx', LOCKED['metal_macosx'], OLDER)])
        done = subprocess.CompletedProcess([], 1, stdout=msg + '\n', stderr='')
        with mock.patch.object(nsp, 'ALLOW_OTHER_METAL', False), mock.patch.object(nsp.subprocess, 'run', return_value=done) as run, self.assertRaises(nsp.BuildError) as e:
            nsp.check_metal(sys.executable, REPO, {})
        self.assertIn('--check-metal', run.call_args[0][0])
        text = str(e.exception)
        self.assertIn(f'Xcode {own_compilers.MIN_XCODE_VERSION}', text)
        self.assertIn(f'Xcode {own_compilers.XCODE_VERSION}', text)
        self.assertIn('ALLOW_OTHER_METAL = True (--allow-other-metal)', text)
        self.assertFalse(text.startswith('[RED]'))

    def test_tested_metal_or_override_goes_on(self):
        with mock.patch.object(nsp, 'ALLOW_OTHER_METAL', False), mock.patch.object(nsp.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')), \
                mock.patch.object(nsp, 'say') as say:
            nsp.check_metal(sys.executable, REPO, {})
        say.assert_not_called()
        note = own_compilers.untested_metal_note([('metal_macosx', LOCKED['metal_macosx'], NEWER)])
        with mock.patch.object(nsp, 'ALLOW_OTHER_METAL', False), mock.patch.object(nsp.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, note + '\n', '')), \
                mock.patch.object(nsp, 'say') as say:
            nsp.check_metal(sys.executable, REPO, {})
        say.assert_called_once_with(note)
        with mock.patch.object(nsp, 'ALLOW_OTHER_METAL', True), mock.patch.object(nsp.subprocess, 'run') as run:
            nsp.check_metal(sys.executable, REPO, {})
        run.assert_not_called()

    def test_check_metal_runs(self):   # the real tool with the real lock: exit 0 or 1 with the message, never a traceback (no Xcode: no compiler, which dmsh_build.py reports)
        for args in (['--check-metal'], ['--check-metal', '--strict']):
            r = subprocess.run([sys.executable, str(REPO / 'dm/gfx/tools/own_compilers.py'), *args], capture_output=True, text=True,
                               env={k: v for k, v in os.environ.items() if k != own_compilers.ALLOW})
            self.assertIn(r.returncode, (0, 1), r.stderr)
            if r.returncode: self.assertIn(f'Xcode {own_compilers.XCODE_VERSION}', r.stdout)

    def test_flag(self):
        self.assertTrue(nsp.parse_args(['x', '--allow-other-metal']).allow_other_metal)
        self.assertFalse(nsp.parse_args(['x']).allow_other_metal)

    def test_override_reaches_the_shader_step(self):
        ran = []
        def fake_run(cmd, log, env=None, cwd=None, on_line=None):
            ran.append(dict(env or {})); raise nsp.BuildError('stop here')
        g = types.SimpleNamespace(table=lambda n: self.tmp / n, dir=self.tmp)
        for allow in (False, True):
            with mock.patch.object(nsp, 'ALLOW_OTHER_METAL', allow), mock.patch.object(nsp, 'run', fake_run), mock.patch.object(nsp, 'PROG', mock.Mock()), \
                    mock.patch.object(nsp, 'chain_of', lambda repo: '0123456789ab'), self.assertRaises(nsp.BuildError):
                nsp.build_shaders(sys.executable, REPO, self.tmp / 'shader', REPO / 'dm/gfx/tools/dmsh_xlate_bin/dmsh_xlate', {'WORK': str(self.tmp)}, self.tmp, g, pkg_key=None, mac=True)
            self.assertEqual(ran[-1].get('DM_ALLOW_OTHER_METAL'), '1' if allow else None)


if __name__ == '__main__':
    unittest.main()
