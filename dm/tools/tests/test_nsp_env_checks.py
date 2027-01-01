"""NSP script environment checks (scripts/build_ipa_from_nsp.py), all before the extraction: an iOS build without Xcode's iOS SDK, a shader translator that does not start
with the .NET it is given, a missing glslangValidator, and a Python under Rosetta each stop the build at once instead of at a shader step minutes later.
Every input (xcrun, xcode-select, sysctl, the translator, PATH) is mocked: no Xcode, .NET, glslang or Rosetta needed."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('build_ipa_from_nsp', REPO / 'scripts/build_ipa_from_nsp.py')
assert spec and spec.loader
nsp = importlib.util.module_from_spec(spec); spec.loader.exec_module(nsp)
sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
import dmsh_chain  # noqa: E402
import tool_lock  # noqa: E402


def fake_run(sdk_rc=0, sdk='27.1', devdir='/Applications/Xcode.app/Contents/Developer', xlate=(0, 'f21af1efa737a270\n', ''), translated='0', calls=None):
    def run(cmd, **kw):
        cmd = [str(c) for c in cmd]
        if calls is not None: calls.append(cmd)
        if cmd[:2] == ['xcrun', '--sdk']: return subprocess.CompletedProcess(cmd, sdk_rc, '' if sdk_rc else sdk + '\n', 'xcrun: error: SDK "iphoneos" cannot be located' if sdk_rc else '')
        if cmd[0] == 'xcode-select': return subprocess.CompletedProcess(cmd, 0, devdir + '\n', '')
        if cmd[0] == 'sysctl': return subprocess.CompletedProcess(cmd, 0, translated + '\n', '')
        if cmd[-1] == '--source-sha':
            if isinstance(xlate, BaseException): raise xlate
            return subprocess.CompletedProcess(cmd, *xlate)
        return subprocess.CompletedProcess(cmd, 0, '', '')   # xcrun metal --version
    return run


def fake_capstone(major):   # the installed capstone's version does not matter to these tests
    return types.SimpleNamespace(__version__=f'{major}.0.0', cs_version=lambda: (major, 0, major << 8))


class ToolPath(unittest.TestCase):   # issue #1474: TOOL_PATHS are fallbacks, so the tools the caller's PATH selects are the ones that run
    def test_caller_tools_win_and_fallbacks_find_the_rest(self):
        with tempfile.TemporaryDirectory() as folder:
            caller, fallback = Path(folder) / 'Project Tools', Path(folder) / 'fallback'   # a space in the caller's folder
            for directory, names in ((caller, ('zstd', 'make')), (fallback, ('zstd', 'make', 'xcodegen'))):
                directory.mkdir()
                for name in names: tool = directory / name; tool.write_text('#!/bin/sh\n'); tool.chmod(0o755)
            with mock.patch.object(nsp, 'TOOL_PATHS', [str(fallback)]):
                env = nsp.tool_env({'PATH': str(caller), 'HOME': '/h', 'DM_SAVE_SYNC': '/cloud', 'DM_SAVE_SYNC_CHOICE': 'cloud'})   # the build's host runs play on scratch saves: never the player's cloud (docs/reference/services.md)
            self.assertEqual(env, {'PATH': os.pathsep.join([str(caller), str(fallback)]), 'HOME': '/h', 'DM_SAVE_SYNC': '0'})
            for name in ('zstd', 'make'): self.assertEqual(shutil.which(name, path=env['PATH']), str(caller / name))
            self.assertEqual(shutil.which('xcodegen', path=env['PATH']), str(fallback / 'xcodegen'))

    def test_no_path_takes_the_system_path(self):   # unset or empty: an empty PATH entry would search the current folder
        for environ in ({}, {'PATH': ''}):
            with self.subTest(environ=environ), mock.patch.object(nsp, 'TOOL_PATHS', ['/fallback']):
                self.assertEqual(nsp.tool_env(environ)['PATH'], '/usr/bin:/bin:/usr/sbin:/sbin:/fallback')


class Prereqs(unittest.TestCase):
    def check(self, mac=False, which=lambda *a, **k: '/x', capstone=5, **kw):
        calls = []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(nsp, '_importable', lambda m: True), mock.patch.object(nsp.shutil, 'which', which), \
                mock.patch.object(nsp.subprocess, 'run', fake_run(calls=calls, **kw)), mock.patch.dict(sys.modules, capstone=fake_capstone(capstone)):
            xlate = Path(d) / 'dmsh_xlate'; xlate.write_text('')
            try: nsp.check_prereqs({'PATH': '/usr/bin'}, xlate, mac)
            finally: self.calls = calls

    def test_ios_without_sdk_stops_before_the_metal_check(self):   # whose message would blame the Metal toolchain
        with self.assertRaisesRegex(nsp.BuildError, r'iOS SDK is not installed.*Components.*downloadPlatform iOS'): self.check(sdk_rc=1)
        self.assertFalse(any('metal' in c for c in self.calls))

    def test_command_line_tools_selected(self):
        with self.assertRaisesRegex(nsp.BuildError, r'Command Line Tools.*xcode-select -s /Applications/Xcode.app'): self.check(sdk_rc=1, devdir='/Library/Developer/CommandLineTools')

    def test_mac_build_does_not_ask_for_the_ios_sdk(self):   # own_compilers.py lets a Mac-only shader build go on without the iOS compiler
        self.check(mac=True, sdk_rc=1)
        self.assertFalse(any('iphoneos' in c for c in self.calls))

    def test_old_sdk_stops_before_the_metal_check(self):   # Xcode 26.3: the host's compile would fail on MetalFX properties, after the whole extraction
        for mac, sdk in ((True, 'macosx'), (False, 'iphoneos')):
            with self.subTest(sdk=sdk):
                with self.assertRaisesRegex(nsp.BuildError, rf'{sdk} SDK is 26\.2\).*Xcode 27\.0 or later'): self.check(mac=mac, sdk='26.2')
                self.assertFalse(any('metal' in c for c in self.calls))
                self.assertEqual(sum(1 for c in self.calls if '--show-sdk-version' in c), 1)

    def test_minimum_newer_or_unreadable_sdk_goes_on(self):
        for sdk in ('27', '27.0', '27.2', '28.0', ''):
            with self.subTest(sdk=sdk):
                self.check(mac=False, sdk=sdk)
                self.assertEqual(sum(1 for c in self.calls if '--show-sdk-version' in c), 1)

    def test_sdk_check_uses_min_sdk_not_minor_xcode(self):   # Xcode minor releases may ship the previous minor SDK (e.g. Xcode 26.3 -> SDK 26.2)
        with mock.patch.object(nsp.own_compilers, 'MIN_XCODE_VERSION', '27.2'), mock.patch.object(nsp.own_compilers, 'MIN_SDK_VERSION', '27.0'):
            self.check(mac=True, sdk='27.1')

    def test_translator_runs_once_with_the_scripts_environment(self):
        run = mock.Mock(side_effect=fake_run())
        with tempfile.TemporaryDirectory() as d, mock.patch.object(nsp.subprocess, 'run', run):
            xlate = Path(d) / 'dmsh_xlate'; nsp.check_translator(xlate, {'PATH': '/bin', 'TMPDIR': '/work/tmp/'})
        self.assertEqual(run.call_args.args[0], [str(xlate), '--source-sha'])
        self.assertEqual(run.call_args.kwargs['env']['TMPDIR'], '/work/tmp/'); self.assertTrue(run.call_args.kwargs['timeout'])

    def test_translator_that_does_not_run_stops(self):   # its first error line, not an empty `xlate_source` at the shader step
        with self.assertRaises(nsp.BuildError) as e: self.check(xlate=(137, '', 'Killed: 9\nmore'))
        self.assertIn('does not run (Killed: 9)', str(e.exception)); self.assertIn('check out the repository again', str(e.exception))
        with self.assertRaisesRegex(nsp.BuildError, r'does not run \(exit code 0\)'): self.check(xlate=(0, ' \n', ''))

    def test_translator_that_cannot_start_or_hangs_stops(self):
        for exc in (OSError('Exec format error'), subprocess.TimeoutExpired('dmsh_xlate', 60)):
            with self.subTest(exc=exc), self.assertRaisesRegex(nsp.BuildError, 'does not start'): self.check(xlate=exc)

    def test_glslang_is_a_prerequisite(self):   # README installs it; an OpenGL game would otherwise stop only after its run-time capture
        with self.assertRaisesRegex(nsp.BuildError, r'glslangValidator \(brew install glslang\)'): self.check(which=lambda t, **k: None if t == 'glslangValidator' else '/x')

    def test_zbic_is_a_prerequisite(self):   # README installs it; a game with ZBIC modules would otherwise stop only at the rewrite, after its whole RomFS is unpacked (Ocarina of Time: 23 minutes)
        with mock.patch.object(nsp, '_importable', lambda m: m != 'zbic'), self.assertRaisesRegex(nsp.BuildError, r'missing modules: zbic \(pip install .*zbic'):
            nsp.check_prereqs({'PATH': '/usr/bin'}, Path('/nonexistent'), True)

    def test_capstone_5_passes(self):
        with mock.patch.dict(sys.modules, capstone=fake_capstone(5)): nsp.check_capstone()

    def test_other_capstone_stops_with_the_install_command(self):   # Capstone 6 renamed CS_ARCH_ARM64 and the operand constants patch_nso.py uses
        for major in (4, 6):
            with self.subTest(major=major), mock.patch.dict(sys.modules, capstone=fake_capstone(major)):
                with self.assertRaisesRegex(nsp.BuildError, rf'Capstone {major}\.0\.0 is unsupported.*-m pip install .capstone>=5,<6'): nsp.check_capstone()
        with self.assertRaisesRegex(nsp.BuildError, 'Capstone 6'): self.check(capstone=6, which=lambda *a, **k: None)   # before the tools and the Metal check


class Rosetta(unittest.TestCase):
    def check(self, translated, platform='darwin'):
        with mock.patch.object(nsp.sys, 'platform', platform), mock.patch.object(nsp.subprocess, 'run', fake_run(translated=translated)):
            nsp.check_native_python()

    def test_translated_stops(self):
        with self.assertRaisesRegex(nsp.BuildError, r'running under Rosetta.*arm64 Python'): self.check('1')

    def test_native_or_intel_mac_passes(self):   # an Intel Mac has no sysctl.proc_translated
        self.check('0'); self.check('')

    def test_other_systems_are_not_asked(self):
        with mock.patch.object(nsp.sys, 'platform', 'linux'), mock.patch.object(nsp.subprocess, 'run', side_effect=AssertionError): nsp.check_native_python()


class AppleSilicon(unittest.TestCase):   # the Mac host runs the game's arm64 code natively: --platform mac / mac-app and the heap check need Apple silicon
    def check(self, rc, out, machine, platform='darwin'):
        def sysctl(cmd, **kw):
            return subprocess.CompletedProcess(cmd, rc, out, '' if rc == 0 else 'sysctl: sysctl fmt -1 1024 1: Operation not permitted\n')
        with mock.patch.object(nsp.sys, 'platform', platform), mock.patch.object(nsp.subprocess, 'run', side_effect=sysctl), \
                mock.patch.object(nsp.os, 'uname', return_value=types.SimpleNamespace(machine=machine)):
            return nsp.apple_silicon()

    def test_native_arm64_does_not_ask_sysctl(self):   # avoids Seatbelt sysctl refusal on Apple silicon
        with mock.patch.object(nsp.sys, 'platform', 'darwin'), mock.patch.object(nsp.os, 'uname', return_value=types.SimpleNamespace(machine='arm64')), \
                mock.patch.object(nsp.subprocess, 'run', side_effect=AssertionError):
            self.assertTrue(nsp.apple_silicon())

    def test_x86_64_asks_sysctl_for_rosetta_vs_intel(self):   # 1 under Rosetta on Apple silicon; 0 or refused/missing on an Intel Mac (or Rosetta in a sandbox)
        self.assertTrue(self.check(0, '1\n', 'x86_64'))
        self.assertFalse(self.check(0, '0\n', 'x86_64'))
        self.assertFalse(self.check(1, '', 'x86_64'))

    def test_other_systems_are_not_asked(self):
        with mock.patch.object(nsp.sys, 'platform', 'linux'), mock.patch.object(nsp.os, 'uname', return_value=types.SimpleNamespace(machine='arm64')), \
                mock.patch.object(nsp.subprocess, 'run', side_effect=AssertionError):
            self.assertFalse(nsp.apple_silicon())


class ChainCheck(unittest.TestCase):   # dmsh_build.py run directly (tool_lock.check_tools) names the translator that does not run, not an empty `xlate_source`
    def embedded(self, xlate):
        with mock.patch.object(tool_lock.subprocess, 'run', fake_run(xlate=xlate)): return tool_lock.xlate_embedded()

    def test_embedded(self):
        self.assertEqual(self.embedded((0, 'f21af1efa737a270\n', '')), 'f21af1efa737a270')
        self.assertEqual(self.embedded((137, '', 'Killed: 9\nmore')), 'does not run (Killed: 9)')
        self.assertEqual(self.embedded((0, ' \n', '')), 'does not run (exit code 0)')
        for exc in (OSError('Exec format error'), subprocess.TimeoutExpired('dmsh_xlate', 60)):
            with self.subTest(exc=exc): self.assertTrue(self.embedded(exc).startswith('does not run ('))

    def check(self, xlate_source):
        with open(dmsh_chain.LOCK) as f: lock = dict(l.rstrip('\n').split('\t', 1) for l in f if '\t' in l and not l.startswith('#'))
        with mock.patch.object(tool_lock, 'tools_now', lambda: {**lock, 'xlate_source': xlate_source}): return tool_lock.check_tools()

    def test_checks_are_outside_the_chain(self):   # a fix to a check changes neither V nor any shader's cache key (dmsh_build.py CODE_FP takes dmsh_chain.py's code form)
        self.assertNotIn('tools/tool_lock.py', dmsh_chain.FILES)
        for name in ('tools_now', 'check_tools', 'xlate_embedded'): self.assertFalse(hasattr(dmsh_chain, name), name)

    def test_check_tools(self):
        bad = self.check('does not run (Killed: 9)')
        self.assertEqual(len(bad), 1, bad); self.assertIn('the translator does not run (Killed: 9)', bad[0]); self.assertIn('native_tools.sh', bad[0])
        bad = self.check('0123456789abcdef')   # a translator that runs but was built from other source: the lock line and the rebuild line
        self.assertEqual(len(bad), 2, bad); self.assertIn('xlate_source: lock', bad[0]); self.assertIn('native_tools.sh dmsh_xlate', bad[1])

    def test_update_lock_refuses_missing_tools(self):
        with open(dmsh_chain.LOCK) as f: lock = dict(l.rstrip('\n').split('\t', 1) for l in f if '\t' in l and not l.startswith('#'))
        with tempfile.TemporaryDirectory() as d:
            dst = Path(d) / 'dmsh_chain.lock'; dst.write_text('keep\n')
            with mock.patch.object(tool_lock, 'tools_now', lambda: {**lock, 'xlate_source': dmsh_chain.xlate_source_sha(), 'metal_macosx': 'missing', 'metal_iphoneos': 'missing'}):
                with self.assertRaises(SystemExit) as cm: tool_lock.update_lock(str(dst))
            self.assertIn('missing tools: metal_macosx, metal_iphoneos', str(cm.exception))
            self.assertEqual(dst.read_text(), 'keep\n')


if __name__ == '__main__': unittest.main()
