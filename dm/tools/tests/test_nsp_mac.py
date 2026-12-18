"""NSP script Mac-only build (scripts/build_ipa_from_nsp.py --platform mac): the shader steps build only the Mac's libraries, each output keeps its own reuse key, a Mac-only build is
rebuilt after an iOS-only NVN build and an iOS build is not reused after a Mac-only one but builds its Mac libraries again (kept for the Mac run command), neither key without the Mac outputs' stamp (inputs.tsv, which the one
chain version's c1_full.tsv / cb_extent.tsv name); the run command's environment file is read as the iOS app reads it.
No game files, keys or Xcode needed (temporary files only in a temporary folder)."""
import contextlib
import importlib.util
import io
from pathlib import Path
import re
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / 'scripts/build_ipa_from_nsp.py'
spec = importlib.util.spec_from_file_location('build_ipa_from_nsp', SCRIPT)
nsp = importlib.util.module_from_spec(spec); spec.loader.exec_module(nsp)
CHAIN, INPUTS = '0123456789ab', 'aaaaaaaaaaaa'
LIVE, OLD, NEW = 'a' * 64, 'b' * 64, 'c' * 64


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)
        self.sh, self.logs, self.ran = self.tmp / 'shader', self.tmp / 'logs', []
        self.lib_bytes, self.nvn_inputs, self.omit_targets, self.omit_tables, self.fail_partial, self.layer_failed = b'lib', INPUTS, set(), set(), False, 0
        self.cas_used = [LIVE]   # the cache entries a full dmsh_build.py run lists as used
        self.logs.mkdir()
        for cm in (mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'say', lambda m: None), mock.patch.object(nsp, 'run', self.fake_run)):
            cm.__enter__(); self.addCleanup(cm.__exit__, None, None, None)

    def fake_run(self, cmd, log, env=None, cwd=None, on_line=None):   # stands in for the translators: writes the libraries a real run writes
        self.ran.append(([str(c) for c in cmd], dict(env or {})))
        tool = Path(cmd[1]).name
        if tool in ('vk_shaders.py', 'gl_shaders.py'):
            api, a = tool[:2], [str(c) for c in cmd]
            mac_out = Path(a[a.index('--ios') - 1]) if '--ios' in a else Path(a[-1])
            outs = [('mac', mac_out)] + ([('ios', Path(a[a.index('--ios') + 1]))] if '--ios' in a else [])
            for target, o in outs:
                if target in self.omit_targets: continue
                (o / api).mkdir(parents=True, exist_ok=True); (o / api / f'{api}_shaders.metallib').write_bytes(self.lib_bytes)
                if target not in self.omit_tables: (o / api / f'{api}_shaders.tsv').write_text('# table\n')
            suffix = f'; {self.layer_failed} failed' if self.layer_failed else ''
            log.write_text(f'macosx: 3 shaders{suffix}\n' + (f'iphoneos: 3 shaders{suffix}\n' if '--ios' in a else ''))
            if self.fail_partial: raise nsp.BuildError('simulated translator failure after partial write')
        elif tool == 'own_compilers.py':   # a full dmsh_build.py run: the libraries, their stamp, and the profile's tables naming it
            outs = [self.sh / 'cache'] + ([Path(env['IOSOUT'])] if 'IOSOUT' in env else [])
            targets = (env or {}).get('DMSH_TARGETS', 'mac').split(',')
            for o in outs:
                d = o / f'b-{CHAIN}'; shutil.rmtree(d, ignore_errors=True); d.mkdir(parents=True)
                target = 'mac' if o == self.sh / 'cache' else 'ios'
                if target in targets: (d / 'k_b.metallib').write_bytes(self.lib_bytes)
                if target == 'mac': (d / 'k_b.metal').write_text('MSL'); (d / 'k_b.json').write_text('{}'); (d / '_b_cas.txt').write_text(''.join(x + '\n' for x in self.cas_used))
                (o / f'b-{CHAIN}' / 'inputs.tsv').write_text(f'# stamp\ngame\t0100535012974000\ninputs\t{self.nvn_inputs}\n')
            for n in ('c1_full.tsv', 'cb_extent.tsv'): (self.tmp / n).write_text(f'# chain b-{CHAIN} inputs {self.nvn_inputs} 2026-10-23T00:00:00+00:00\n')
            log.write_text('shaders 1: ok 1\n')
            if self.fail_partial: raise nsp.BuildError('simulated NVN failure after partial write')


class Layer(Base):
    APIS = (('vk', 'Vulkan'), ('gl', 'GL'))

    def run_layer(self, api, name, mac, key='K', payload=b'lib'):
        self.ran.clear()
        self.lib_bytes = payload
        return nsp.layer_shaders(sys.executable, REPO, api, name, [self.tmp / 'romfs'], self.sh, key, self.logs, {'WORK': str(self.tmp)}, mac)

    def test_mac_only(self):   # no --ios, only the Mac key, the Mac folder for DM_MSL_DIR
        for api, name in self.APIS:
            with self.subTest(api=api):
                shutil.rmtree(self.sh, ignore_errors=True)
                self.assertEqual(self.run_layer(api, name, True), self.sh)
                self.assertNotIn('--ios', self.ran[0][0])
                self.assertTrue((self.sh / f'{api}.key').is_file()); self.assertFalse((self.sh / f'ios/{api}.key').exists())
                self.assertEqual(self.run_layer(api, name, True), self.sh); self.assertEqual(self.ran, [])   # reused

    def test_mac_after_ios_and_legacy_unstamped_layout(self):   # dual builds stamp both targets; a missing Mac stamp triggers one rebuild
        for api, name in self.APIS:
            with self.subTest(api=api):
                shutil.rmtree(self.sh, ignore_errors=True)
                self.assertEqual(self.run_layer(api, name, False), self.sh / 'ios')
                self.assertIn('--ios', self.ran[0][0])
                self.assertEqual(self.run_layer(api, name, False), self.sh / 'ios'); self.assertEqual(self.ran, [])   # dual reuse
                self.assertEqual(self.run_layer(api, name, True), self.sh); self.assertEqual(self.ran, [])   # Mac reuses kmac
                (self.sh / f'{api}.key').unlink()   # legacy unstamped layout: no Mac stamp
                self.assertEqual(self.run_layer(api, name, True), self.sh); self.assertEqual(len(self.ran), 1)
                self.assertTrue((self.sh / f'{api}.key').is_file())
                self.assertEqual(self.run_layer(api, name, True), self.sh); self.assertEqual(self.ran, [])   # rebuilt once, then reused

    def test_dual_a_mac_b_mac_a_rebuilds_with_distinct_bytes(self):
        for api, name in self.APIS:
            with self.subTest(api=api):
                shutil.rmtree(self.sh, ignore_errors=True)
                lib = self.sh / api / f'{api}_shaders.metallib'
                ios_lib = self.sh / f'ios/{api}/{api}_shaders.metallib'
                self.run_layer(api, name, False, 'A', b'bytes-A')
                self.assertEqual((lib.read_bytes(), ios_lib.read_bytes()), (b'bytes-A', b'bytes-A'))
                self.run_layer(api, name, True, 'B', b'bytes-B')
                self.assertEqual((len(self.ran), lib.read_bytes(), ios_lib.read_bytes()), (1, b'bytes-B', b'bytes-A'))
                # Requesting Mac A again must not falsely hit ios/<api>.key = A while Mac holds bytes-B.
                self.run_layer(api, name, True, 'A', b'bytes-A')
                self.assertEqual((len(self.ran), lib.read_bytes()), (1, b'bytes-A'))

    def test_failed_mac_partial_output_does_not_reuse_ios_stamp(self):
        for api, name in self.APIS:
            with self.subTest(api=api):
                shutil.rmtree(self.sh, ignore_errors=True)
                self.run_layer(api, name, False, 'A', b'bytes-A')
                self.fail_partial = True
                try:
                    with self.assertRaises(nsp.BuildError):
                        self.run_layer(api, name, True, 'B', b'partial-B')
                finally:
                    self.fail_partial = False
                lib = self.sh / api / f'{api}_shaders.metallib'
                self.assertEqual(lib.read_bytes(), b'partial-B')
                self.assertFalse((self.sh / f'{api}.key').exists())
                # iOS A stamp is still intact, yet Mac A must rebuild instead of returning partial-B.
                self.assertEqual(nsp.reused(self.sh / f'ios/{api}.key', 'A'), '3 shaders for the Mac and iOS')
                self.run_layer(api, name, True, 'A', b'bytes-A')
                self.assertEqual((len(self.ran), lib.read_bytes()), (1, b'bytes-A'))

    def test_dual_missing_mac_output_does_not_publish_stamps(self):
        for api, name in self.APIS:
            with self.subTest(api=api):
                shutil.rmtree(self.sh, ignore_errors=True)
                self.omit_targets = {'mac'}
                try:
                    with self.assertRaisesRegex(nsp.BuildError, 'no Mac'):
                        self.run_layer(api, name, False, 'A', b'bytes-A')
                finally:
                    self.omit_targets = set()
                self.assertFalse((self.sh / f'{api}.key').exists())
                self.assertFalse((self.sh / f'ios/{api}.key').exists())

    def test_ios_after_mac(self):   # a Mac-only build made no iPhone library: an iOS build runs
        for api, name in self.APIS:
            with self.subTest(api=api):
                shutil.rmtree(self.sh, ignore_errors=True)
                self.run_layer(api, name, True)
                self.assertEqual(self.run_layer(api, name, False), self.sh / 'ios'); self.assertEqual(len(self.ran), 1)
                self.assertTrue((self.sh / f'ios/{api}/{api}_shaders.metallib').is_file())

    def test_changed_inputs(self):
        self.run_layer('vk', 'Vulkan', False)
        self.run_layer('vk', 'Vulkan', True, 'K2'); self.assertEqual(len(self.ran), 1)
        self.assertTrue((self.sh / 'ios/vk/vk_shaders.metallib').is_file())   # the iPhone library stays, under its own (older) key
        self.assertEqual(nsp.reused(self.sh / 'ios/vk.key', 'K'), '3 shaders for the Mac and iOS')

    def test_failed_shaders_reported_in_summary(self):
        self.layer_failed = 5
        try:
            self.run_layer('gl', 'GL', False, 'K')
        finally:
            self.layer_failed = 0
        expected_log = self.logs / 'gl_shaders.log'
        self.assertEqual(nsp.PROG.end.call_args.args[0], f'3 shaders for the Mac and iOS; 5 failed, reasons in {expected_log}')
        self.assertEqual(nsp.reused(self.sh / 'gl.key', 'K'), f'3 shaders for the Mac; 5 failed, reasons in {expected_log}')
        self.assertEqual(nsp.reused(self.sh / 'ios/gl.key', 'K'), f'3 shaders for the Mac and iOS; 5 failed, reasons in {expected_log}')

    def test_missing_table_triggers_rebuild_and_keeps_targets_independent(self):
        for api, name in self.APIS:
            with self.subTest(api=api):
                shutil.rmtree(self.sh, ignore_errors=True)
                self.run_layer(api, name, False, 'A', b'bytes-A')
                mac_tsv = self.sh / api / f'{api}_shaders.tsv'
                ios_tsv = self.sh / f'ios/{api}/{api}_shaders.tsv'
                self.assertTrue(mac_tsv.is_file() and ios_tsv.is_file())
                # Deleting Mac's table leaves iOS reusable, while Mac must rebuild and restore the table.
                mac_tsv.unlink()
                self.assertEqual(self.run_layer(api, name, False, 'A', b'bytes-A'), self.sh / 'ios')
                self.assertEqual(self.ran, [])
                self.assertEqual(self.run_layer(api, name, True, 'A', b'bytes-A'), self.sh)
                self.assertEqual(len(self.ran), 1)
                self.assertTrue(mac_tsv.is_file())
                self.assertEqual(self.run_layer(api, name, True, 'A', b'bytes-A'), self.sh)
                self.assertEqual(self.ran, [])
                # Deleting iOS's table leaves Mac reusable, while iOS must rebuild and restore the table.
                ios_tsv.unlink()
                self.assertEqual(self.run_layer(api, name, True, 'A', b'bytes-A'), self.sh)
                self.assertEqual(self.ran, [])
                self.assertEqual(self.run_layer(api, name, False, 'A', b'bytes-A'), self.sh / 'ios')
                self.assertEqual(len(self.ran), 1)
                self.assertTrue(ios_tsv.is_file() and mac_tsv.is_file())
                self.assertEqual(self.run_layer(api, name, False, 'A', b'bytes-A'), self.sh / 'ios')
                self.assertEqual(self.ran, [])

    def test_omitted_table_cannot_publish_stamps(self):
        for api, name in self.APIS:
            for mac, omit, pattern in ((True, {'mac'}, f'no Mac.*{api}_shaders\\.tsv'),
                                       (False, {'ios'}, f'no iOS.*{api}_shaders\\.tsv'),
                                       (False, {'mac'}, f'no Mac.*{api}_shaders\\.tsv')):
                with self.subTest(api=api, mac=mac, omit=sorted(omit)):
                    shutil.rmtree(self.sh, ignore_errors=True)
                    self.omit_tables = set(omit)
                    try:
                        with self.assertRaisesRegex(nsp.BuildError, pattern):
                            self.run_layer(api, name, mac, 'A', b'bytes-A')
                    finally:
                        self.omit_tables = set()
                    self.assertFalse((self.sh / f'{api}.key').exists())
                    self.assertFalse((self.sh / f'ios/{api}.key').exists())


class Nvn(Base):
    def setUp(self):
        super().setUp()
        self.g = types.SimpleNamespace(table=lambda n: self.tmp / n, dir=self.tmp)
        self.nvn_key = 'K'
        for cm in (mock.patch.object(nsp, 'fingerprint', lambda *a, **k: self.nvn_key), mock.patch.object(nsp, 'chain_of', lambda repo: CHAIN)):   # one chain version for every game
            cm.__enter__(); self.addCleanup(cm.__exit__, None, None, None)

    def build(self, mac, key='K', inputs=INPUTS, payload=b'lib'):
        self.ran.clear()
        self.nvn_key = key
        self.nvn_inputs = inputs
        self.lib_bytes = payload
        return nsp.build_shaders(sys.executable, REPO, self.sh, REPO / 'dm/gfx/tools/dmsh_xlate_bin/dmsh_xlate', {'WORK': str(self.tmp), 'IOSOUT': '/elsewhere'}, self.logs, self.g, pkg_key='P', mac=mac)

    def test_mac_only(self):   # no IOSOUT (not even the caller's), the Mac key beside the cache folder, not in it
        self.assertEqual(self.build(True), self.sh / 'cache')
        self.assertNotIn('IOSOUT', self.ran[0][1])
        self.assertTrue((self.sh / f'mac-b-{CHAIN}.key').is_file()); self.assertEqual([p.name for p in (self.sh / 'cache').iterdir()], [f'b-{CHAIN}.img'])
        self.assertEqual(self.build(True), self.sh / 'cache'); self.assertEqual(self.ran, [])

    def test_mac_after_ios(self):
        self.assertEqual(self.build(False), self.sh / 'ios')
        self.assertEqual(self.ran[0][1]['IOSOUT'], str(self.sh / 'ios'))
        self.assertEqual(self.ran[0][1]['DMSH_TARGETS'], 'ios')
        self.assertFalse((self.sh / f'mac-b-{CHAIN}.key').exists())
        self.assertFalse(nsp.shader_lib.has_library(self.sh / 'cache' / f'b-{CHAIN}'))
        self.assertEqual(self.build(True), self.sh / 'cache'); self.assertEqual(len(self.ran), 1)
        self.assertEqual(self.ran[0][1]['DMSH_TARGETS'], 'mac')
        self.assertEqual(self.build(True), self.sh / 'cache'); self.assertEqual(self.ran, [])

    def test_ios_repeat_reuses_its_target(self):
        self.build(False)
        self.assertEqual(self.build(False), self.sh / 'ios'); self.assertEqual(self.ran, [])

    def test_ios_after_mac_keeps_mac_libraries(self):   # the Mac run command a Mac-only build printed still finds its libraries after an iOS build
        self.build(True)
        self.assertEqual(self.build(False), self.sh / 'ios'); self.assertEqual(len(self.ran), 1)
        self.assertEqual(self.ran[0][1]['DMSH_TARGETS'], 'mac,ios')
        self.assertTrue(nsp.shader_lib.has_library(self.sh / 'cache' / f'b-{CHAIN}')); self.assertTrue(nsp.shader_lib.has_library(self.sh / 'ios' / f'b-{CHAIN}'))
        self.assertEqual(self.build(True), self.sh / 'cache'); self.assertEqual(self.ran, [])   # both keys written: the Mac build is reused
        self.assertEqual(self.build(False), self.sh / 'ios'); self.assertEqual(self.ran, [])

    def test_ios_after_mac_of_another_chain(self):   # libraries of another chain version are not this build's to keep
        self.build(True)
        (self.sh / 'cache' / f'b-{CHAIN}.img').rename(self.sh / 'cache' / 'b-ba9876543210.img')
        self.build(False); self.assertEqual(self.ran[0][1]['DMSH_TARGETS'], 'ios')

    def _lib_bytes(self, root):
        return (nsp.shader_lib.view(root / f'b-{CHAIN}') / 'k_b.metallib').read_bytes()

    def _table_heads(self):
        return tuple((self.tmp / n).read_text().splitlines()[0] for n in ('c1_full.tsv', 'cb_extent.tsv'))

    def test_ios_a_mac_b_mac_a_rebuilds_with_a_outputs(self):
        in_a, in_b = 'aaaaaaaaaaaa', 'bbbbbbbbbbbb'
        self.build(False, key='A', inputs=in_a, payload=b'lib-A')
        self.build(True, key='B', inputs=in_b, payload=b'lib-B')
        self.assertFalse((self.sh / 'ios' / f'b-{CHAIN}.key').exists())
        self.assertEqual(self._lib_bytes(self.sh / 'cache'), b'lib-B')
        self.assertTrue(all(f'inputs {in_b}' in h for h in self._table_heads()))

        # Requesting Mac A must not hit any stale iOS key or serve B's library/tables.
        self.assertEqual(self.build(True, key='A', inputs=in_a, payload=b'lib-A'), self.sh / 'cache')
        self.assertEqual(len(self.ran), 1)
        self.assertEqual(self._lib_bytes(self.sh / 'cache'), b'lib-A')
        self.assertTrue(all(f'inputs {in_a}' in h for h in self._table_heads()))

    def test_ios_a_mac_b_ios_a_rebuilds_with_a_tables_and_libs(self):
        in_a, in_b = 'aaaaaaaaaaaa', 'bbbbbbbbbbbb'
        self.build(False, key='A', inputs=in_a, payload=b'lib-A')
        self.build(True, key='B', inputs=in_b, payload=b'lib-B')

        # Requesting iOS A must rebuild so iOS libraries and reflection tables both match A.
        self.assertEqual(self.build(False, key='A', inputs=in_a, payload=b'lib-A'), self.sh / 'ios')
        self.assertEqual(len(self.ran), 1)
        self.assertEqual(self.ran[0][1]['DMSH_TARGETS'], 'mac,ios')
        self.assertEqual(self._lib_bytes(self.sh / 'ios'), b'lib-A')
        self.assertEqual(self._lib_bytes(self.sh / 'cache'), b'lib-A')
        self.assertTrue(all(f'inputs {in_a}' in h for h in self._table_heads()))

    def test_preexisting_inconsistent_folder_never_falsely_reuses(self):
        in_a, in_b = 'aaaaaaaaaaaa', 'bbbbbbbbbbbb'
        kf = self.sh / 'ios' / f'b-{CHAIN}.key'

        # Case 1: inputs.tsv stamps diverge between ios/b-<chain> (A) and cache/b-<chain> (B), with stale kf=A.
        self.build(False, key='A', inputs=in_a, payload=b'lib-A')
        self.build(True, key='B', inputs=in_b, payload=b'lib-B')
        kf.write_text('A\n1 of 1 shaders ready\n')
        self.build(True, key='A', inputs=in_a, payload=b'lib-A-mac')
        self.assertEqual(len(self.ran), 1)
        self.assertEqual(self._lib_bytes(self.sh / 'cache'), b'lib-A-mac')

        self.build(True, key='B', inputs=in_b, payload=b'lib-B')
        kf.write_text('A\n1 of 1 shaders ready\n')
        self.build(False, key='A', inputs=in_a, payload=b'lib-A-ios')
        self.assertEqual(len(self.ran), 1)
        self.assertEqual(self._lib_bytes(self.sh / 'ios'), b'lib-A-ios')
        self.assertTrue(all(f'inputs {in_a}' in h for h in self._table_heads()))

        # Case 2: same inputs.tsv stamp (e.g. pkg_key changed) while kmac=B and stale kf=A.
        self.build(False, key='A', inputs=in_a, payload=b'lib-A')
        self.build(True, key='B', inputs=in_a, payload=b'lib-B')
        kf.write_text('A\n1 of 1 shaders ready\n')
        self.build(False, key='A', inputs=in_a, payload=b'lib-A-fresh')
        self.assertEqual(len(self.ran), 1)
        self.assertEqual(self._lib_bytes(self.sh / 'ios'), b'lib-A-fresh')

    def test_ios_a_mac_a_ios_a_keeps_same_input_reuse(self):
        in_a = 'aaaaaaaaaaaa'
        self.build(False, key='A', inputs=in_a, payload=b'lib-A')
        self.build(True, key='A', inputs=in_a, payload=b'lib-A')
        self.assertEqual(len(self.ran), 1)
        self.assertEqual(self.build(False, key='A', inputs=in_a, payload=b'lib-A'), self.sh / 'ios')
        self.assertEqual(self.ran, [])
        self.assertEqual(self.build(True, key='A', inputs=in_a, payload=b'lib-A'), self.sh / 'cache')
        self.assertEqual(self.ran, [])

    def test_failed_mac_b_invalidates_incompatible_ios_a_key(self):
        in_a, in_b = 'aaaaaaaaaaaa', 'bbbbbbbbbbbb'
        self.build(False, key='A', inputs=in_a, payload=b'lib-A')
        self.fail_partial = True
        try:
            with self.assertRaises(nsp.BuildError):
                self.build(True, key='B', inputs=in_b, payload=b'partial-B')
        finally:
            self.fail_partial = False
        self.assertFalse((self.sh / 'ios' / f'b-{CHAIN}.key').exists())
        self.build(False, key='A', inputs=in_a, payload=b'lib-A-rebuilt')
        self.assertEqual(len(self.ran), 1)
        self.assertEqual(self._lib_bytes(self.sh / 'ios'), b'lib-A-rebuilt')
        self.assertTrue(all(f'inputs {in_a}' in h for h in self._table_heads()))

    def stale(self):   # two older chain versions' libraries and keys, in both library folders
        for old in ('157e1b96c8da', 'a78f966a7b38'):
            for d in (self.sh / 'cache', self.sh / 'ios'):
                (d / f'b-{old}').mkdir(parents=True); (d / f'b-{old}' / 'k_b.metallib').write_bytes(b'x' * 100)
            (self.sh / 'ios' / f'b-{old}.key').write_text('K\n'); (self.sh / f'mac-b-{old}.key').write_text('K\n')

    def left(self):
        return sorted(str(p.relative_to(self.sh)) for p in self.sh.rglob('*') if p.parent.name in ('cache', 'ios', 'shader') and (p.name.startswith(('b-', 'mac-b-'))))

    def test_prune_stale_chains_after_success(self):   # the old chain versions go with their keys, the current one stays, the size is logged once
        self.stale()
        said = []
        with mock.patch.object(nsp, 'say', said.append):
            self.assertEqual(self.build(False), self.sh / 'ios')
        self.assertEqual(self.left(), [f'cache/b-{CHAIN}.img', f'ios/b-{CHAIN}.img', f'ios/b-{CHAIN}.key'])
        self.assertTrue(nsp.shader_lib.has_library(self.sh / 'ios' / f'b-{CHAIN}'))
        self.assertEqual([m for m in said if m.startswith('removed old shader libraries')], ['removed old shader libraries b-157e1b96c8da, b-a78f966a7b38 (0.4 KB) to obsolete/'])
        moved = list((self.sh.parent / 'obsolete').iterdir())   # into this build's folder there, at their places in the build folder
        self.assertEqual(len(moved), 1); self.assertTrue(nsp.STAMP.match(moved[0].name) and moved[0].name.endswith(' build'), moved[0].name)
        self.assertTrue((moved[0] / 'shader/ios/b-157e1b96c8da').exists() and (moved[0] / 'shader/mac-b-a78f966a7b38.key').exists())
        self.stale(); said.clear()   # a reused build prunes too
        with mock.patch.object(nsp, 'say', said.append):
            self.build(False)
        self.assertEqual(self.ran, []); self.assertEqual(len(self.left()), 3)

    def test_failed_build_keeps_stale_chains(self):   # nothing goes before the new libraries exist
        self.stale(); before = self.left()
        def failing(cmd, log, env=None, cwd=None, on_line=None): raise nsp.BuildError('translator failed')
        with mock.patch.object(nsp, 'run', failing), self.assertRaises(nsp.BuildError): self.build(False)
        self.assertEqual(self.left(), before)
        with mock.patch.object(nsp, 'run', lambda *a, **k: None), self.assertRaises(nsp.BuildError): self.build(False)   # no libraries written
        self.assertEqual(self.left(), before)

    def test_failed_prune_keeps_the_build(self):   # a folder that cannot be removed is a [RED] line; the others go and the build still returns its libraries
        self.stale()
        real, said = nsp.retire, []
        def stuck(work, p):
            if p.name == 'b-157e1b96c8da' and p.parent.name == 'ios': raise PermissionError(13, 'Permission denied', str(p))
            real(work, p)
        with mock.patch.object(nsp, 'retire', stuck), mock.patch.object(nsp, 'say', said.append):
            self.assertEqual(self.build(False), self.sh / 'ios')
        self.assertEqual(self.left(), sorted([f'cache/b-{CHAIN}.img', 'ios/b-157e1b96c8da', f'ios/b-{CHAIN}.img', f'ios/b-{CHAIN}.key']))
        self.assertEqual(len([m for m in said if m.startswith('[RED] could not remove old shader libraries')]), 1)
        self.assertEqual(len([m for m in said if m.startswith('removed old shader libraries b-157e1b96c8da, b-a78f966a7b38 (')]), 1)

    def test_prune_ignores_other_names(self):   # only b-<12 hex> folders and their keys, never the compile cache or another folder
        self.build(True)
        for n in ('cas', 'b-notahexchain', 'b-0123456789abcd', 'mine'): (self.sh / 'cache' / n).mkdir()
        (self.sh / 'cache' / 'b-ffffffffffff').write_text('a file, not a library folder')
        self.build(False)
        self.assertEqual(sorted(p.name for p in (self.sh / 'cache').iterdir()), sorted(['b-0123456789abcd', 'b-ffffffffffff', 'b-notahexchain', f'b-{CHAIN}.img', 'mine']))   # an empty old cache's folder goes

    def test_a_folder_from_before_becomes_one_file_without_a_build(self):   # a reused step: nothing is translated again
        self.build(True); lib = self.sh / 'cache' / f'b-{CHAIN}'
        nsp.shader_lib.expand(lib); self.assertTrue(lib.is_dir())
        self.assertEqual(self.build(True), self.sh / 'cache'); self.assertEqual(self.ran, [])
        self.assertFalse(lib.exists()); self.assertTrue(lib.with_name(lib.name + '.img').is_file())

    def test_a_build_starts_without_the_old_image_and_ends_with_a_new_one(self):   # a stopped build must not read as the old library with a few new shaders
        self.build(True); image = self.sh / 'cache' / f'b-{CHAIN}.img'; before = image.stat().st_ino
        (self.sh / f'mac-b-{CHAIN}.key').unlink()
        real, there = nsp.run, []
        def spy(cmd, *a, **k): there.append(image.exists()); return real(cmd, *a, **k)
        with mock.patch.object(nsp, 'run', spy): self.build(True)
        self.assertFalse(there[0]); self.assertTrue(image.is_file()); self.assertNotEqual(image.stat().st_ino, before)
        self.assertFalse((self.sh / 'cache' / f'b-{CHAIN}').exists())

    def build_ios(self, pull):
        self.ran.clear()
        return nsp.build_shaders(sys.executable, REPO, self.sh, REPO / 'dm/gfx/tools/dmsh_xlate_bin/dmsh_xlate', {'WORK': str(self.tmp), 'IOSOUT': '/elsewhere'}, self.logs, self.g, pkg_key='P', mac=False, pull=pull)

    def test_the_iphone_image_leaves_out_what_its_app_does_not_read(self):
        real = nsp.shader_lib.pack
        def with_pulling(lib, say=print, leave_out=False, on_progress=None):   # the stand-in build makes no pulling library: one in the folder, as dmsh_build.py's
            if Path(lib).is_dir(): (Path(lib) / 'k_bp.metallib').write_bytes(b'pull')
            return real(lib, say, leave_out, on_progress=on_progress)
        ios = self.sh / 'ios' / f'b-{CHAIN}'
        with mock.patch.object(nsp.shader_lib, 'pack', with_pulling):
            self.build_ios(False)
            self.assertEqual(len(self.ran), 1); self.assertTrue(nsp.shader_lib.left_out_pulling(ios))
            self.assertEqual(self.ran[0][1].get('DMSH_IOS_PULL'), '0')   # not compiled either
            self.assertFalse((nsp.shader_lib.view(ios) / 'k_bp.metallib').exists())
            self.assertTrue((nsp.shader_lib.view(self.sh / 'cache' / f'b-{CHAIN}') / 'k_bp.metallib').exists(), 'only the iPhone\'s')
            image = Path(f'{ios}.img'); before = image.stat().st_mtime_ns
            self.build_ios(False); self.assertEqual(self.ran, []); self.assertEqual(image.stat().st_mtime_ns, before)   # reused, and the file the IPA reuses is untouched
            self.build_ios(True); self.assertEqual(len(self.ran), 1)   # now the app reads them: not reused, and made again
            self.assertNotIn('DMSH_IOS_PULL', self.ran[0][1])
            self.assertFalse(nsp.shader_lib.left_out_pulling(ios)); self.assertTrue((nsp.shader_lib.view(ios) / 'k_bp.metallib').exists())
            self.build_ios(True); self.assertEqual(self.ran, [])
            self.build_ios(False); self.assertEqual(self.ran, []); self.assertTrue(nsp.shader_lib.left_out_pulling(ios))   # no longer read: taken out with no build

    def test_who_reads_the_iphones_pulling_libraries(self):
        def g(pairs=False):
            return types.SimpleNamespace(get=lambda k, d='': d, table=lambda n: self.tmp / ('c1_full.tsv' if pairs else 'absent'))
        want = nsp.ios_wants_pulling
        self.build(True)   # the stand-in writes the file that stands for a game's shader pairs here
        self.assertTrue(want(g(), 'none', False, {}))   # Metal 4/prebuild is on by default on iOS
        self.assertTrue(want(g(), 'none', True, {}))   # the Xcode copy phase takes them always
        self.assertFalse(want(g(), 'none', False, {'IOS_PULL': '0'}))
        self.assertTrue(want(g(), 'none', False, {'IOS_PULL': '1'}))
        self.assertTrue(want(g(pairs=True), 'g18p', False, {}))   # the archive is made of them
        self.assertTrue(want(g(pairs=True), 'g18p', False, {'IOS_PULL': '0'}))   # an offline archive always keeps pulling libraries
        self.assertTrue(want(g(), 'g18p', False, {}))   # no offline archive: runtime lists can still need pulling entries
        self.assertEqual(nsp.ios_gpus(''), 'none')
        self.assertEqual(nsp.ios_gpus('none'), 'none')
        self.assertEqual(nsp.ios_gpus('g16p'), 'g16p')
        self.assertEqual(nsp.ios_gpus('applegpu_g19p,g18p'), 'applegpu_g19p,g18p')
        for bad in ('g19p none', 'g19p;rm', 'g19p,', ',g19p', 'applegpu_none', 'g'):
            with self.assertRaises(nsp.BuildError, msg=bad):
                nsp.ios_gpus(bad)
        # Early validation in main() rejects invalid --gpu before scanning or extraction.
        dump = self.tmp / 'dump_early_gpu'; (dump / 'exefs').mkdir(parents=True); (dump / 'romfs').mkdir()
        with mock.patch.object(nsp, 'scan_dump', side_effect=AssertionError('went on')), \
             mock.patch.object(nsp, 'check_prereqs', side_effect=AssertionError('went on')), \
             self.assertRaisesRegex(nsp.BuildError, re.escape('--gpu / PSO_GPUS')):
            nsp.main(nsp.parse_args([str(dump), '--platform', 'ios', '--gpu', 'bad!']))

    def test_old_chain_images_go_too(self):
        self.build(True)
        for n in ('b-157e1b96c8da.img', 'b-a78f966a7b38.img.part'): (self.sh / 'cache' / n).write_bytes(b'x')
        self.build(True)
        self.assertEqual(sorted(p.name for p in (self.sh / 'cache').iterdir() if p.name.startswith('b-')), [f'b-{CHAIN}.img'])

    def test_stale_chain_note_names_a_packed_library(self):
        self.build(True); lib = self.sh / 'cache' / f'b-{CHAIN}'
        (lib.with_name(lib.name + '.img')).rename(self.sh / 'cache' / 'b-ba9876543210.img')
        with mock.patch.object(nsp, 'shader_keys', lambda g: ['k']):
            self.assertEqual(nsp.stale_shaders(sys.executable, REPO, {}, [self.sh / 'cache'], CHAIN, self.g)[:3], ('chain', 'b-ba9876543210', f'b-{CHAIN}'))

    def test_cli_tidies_the_work_folder_after_a_build_that_succeeded(self):
        folder = self.sh.parent / 'nsp'; (folder / '0100000000000000-work').mkdir(parents=True); (folder / 'notes-work').mkdir()
        def failed(args): raise nsp.BuildError('stopped')
        with mock.patch.object(nsp, 'NSP_FOLDER', folder), mock.patch.object(nsp, 'parse_args'), mock.patch.object(nsp.PROG, 'say'), mock.patch.object(nsp.tree_tar, 'pack_quiet') as tidy:   # NSP_FOLDER as main leaves it
            with mock.patch.object(nsp, 'main', failed): self.assertEqual(nsp.cli([]), 1)
            tidy.assert_not_called()
            with mock.patch.object(nsp, 'main'): self.assertEqual(nsp.cli([]), 0)
        self.assertEqual([c.args[0].name for c in tidy.call_args_list], ['0100000000000000-work'])

    def test_a_cache_from_before_moves_into_the_one_file(self):   # even by a reused build, and a build that runs never finds a folder
        self.build(False)
        old = self.sh / 'cache/cas/metallib/mac/ab'; old.mkdir(parents=True); (old / 'abcd.metallib').write_bytes(b'compiled')
        self.build(False)
        self.assertEqual(self.ran, [])
        self.assertFalse((self.sh / 'cache/cas').exists())
        self.assertEqual(self.store().get('metallib/mac/abcd.metallib'), b'compiled')
        (self.sh / 'ios' / f'b-{CHAIN}.key').unlink()
        seen = []
        real = nsp.run
        def looks(cmd, log, env=None, cwd=None, on_line=None):
            seen.append((self.sh / 'cache/cas').exists())
            return real(cmd, log, env=env, cwd=cwd, on_line=on_line)
        with mock.patch.object(nsp, 'run', looks): self.build(False)
        self.assertEqual(seen, [False])

    def store(self):
        s = nsp.shader_cache.Store(self.sh / f'cache/cas-{CHAIN}.db'); self.addCleanup(s.close)
        return s

    def entries(self):   # the shaders the cache holds, as the next build that runs would read them
        return {n.split('/')[1] for n in self.store().names('shader/')}

    def cas(self, *names, when=0):   # cache entries with a source and a library, last changed at when
        s = self.store()
        for n in names:
            s.put(f'shader/{n}/mac/k_b.metal', bytes(range(100)), when); s.put(f'shader/{n}/mac/k_b.metallib', b'l' * 1000, when)
        s.close()

    def test_prune_shader_cache(self):   # entries the build did not list go once it succeeded; a listed one, one newer than the list and other names stay; only the sources count
        self.cas(LIVE, OLD, 'notadigest')
        said = []
        with mock.patch.object(nsp, 'say', said.append): self.build(False)
        self.cas(NEW, when=nsp.time.time() + 3600)   # published by another build sharing the cache after this one's list
        self.assertEqual(self.entries(), {LIVE, NEW, 'notadigest'})
        self.assertEqual([m for m in said if 'shader cache entries' in m], ['removed old shader cache entries: 1 (0.1 KB)'])
        self.cas(OLD); said.clear()   # a reused build prunes too
        with mock.patch.object(nsp, 'say', said.append): self.build(False)
        self.assertEqual(self.ran, []); self.assertNotIn(OLD, self.entries()); self.assertIn(NEW, self.entries())

    def test_older_compile_caches_go_with_a_build(self):   # other chains' files and the one file from before generations, once this chain has its own; a failed build keeps them
        old = nsp.shader_cache.Store(self.sh / 'cache/cas.db'); old.put('metallib/ios/i.metallib', b'ios'); old.close()
        other = nsp.shader_cache.Store(self.sh / 'cache/cas-fedcba987654.db'); other.put('metallib/mac/m.metallib', b'mac'); other.close()
        self.build(False)
        self.assertTrue((self.sh / 'cache/cas.db').exists())   # the chain has no file of its own yet
        self.store().put('metallib/mac/a.metallib', b'a')
        (self.sh / 'ios' / f'b-{CHAIN}.key').unlink()   # not reused: the step runs, and fails
        def failing(cmd, log, env=None, cwd=None, on_line=None): raise nsp.BuildError('translator failed')
        with mock.patch.object(nsp, 'run', failing), self.assertRaises(nsp.BuildError): self.build(False)
        self.assertTrue((self.sh / 'cache/cas-fedcba987654.db').exists())
        said = []
        with mock.patch.object(nsp, 'say', said.append): self.build(False)
        self.assertEqual(sorted(p.name for p in (self.sh / 'cache').glob('cas*.db')), [f'cas-{CHAIN}.db'])
        self.assertEqual(self.store().get('metallib/ios/i.metallib'), b'ios')
        self.assertTrue(any(m.startswith('removed old shader compile caches ') and m.endswith(' to obsolete/') for m in said), said)
        self.assertEqual(sorted(p.name for p in (self.sh.parent / 'obsolete').glob('* build/shader/cache/cas*.db')), ['cas-fedcba987654.db', 'cas.db'])

    def test_obsolete_emptied_by_the_next_successful_build(self):   # what earlier builds and runs moved there goes; what this build moved stays, and one line says how much
        ob = self.sh.parent / 'obsolete'
        for name in ('2026-01-02 030405 build', '2026-01-02 030406 pso_archive', 'loose file'):
            (ob / name).mkdir(parents=True); (ob / name / 'x').write_bytes(b'x' * 10)
        (ob / '2026-02-01 000000 build').mkdir(); (ob / '2026-02-01 000000 build' / 'y').write_bytes(b'y' * 2048)
        said = []
        with mock.patch.object(nsp, 'BUILD_STARTED', '2026-02-01 000000'), mock.patch.object(nsp, 'say', said.append): nsp.empty_obsolete(self.sh.parent)
        self.assertEqual([p.name for p in ob.iterdir()], ['2026-02-01 000000 build'])
        self.assertEqual(said, [f'no longer used: 2.0 KB in {ob}, removed after the next successful build (deleting the folder now costs nothing)'])
        said.clear()
        with mock.patch.object(nsp, 'BUILD_STARTED', '2026-03-01 000000'), mock.patch.object(nsp, 'say', said.append): nsp.empty_obsolete(self.sh.parent)
        self.assertFalse(ob.exists()); self.assertEqual(said, [])

    def test_prune_shader_cache_needs_success_and_the_list(self):   # a failed build, or libraries from before the list, keep every entry
        self.build(False); self.cas(OLD)
        (self.sh / 'ios' / f'b-{CHAIN}.key').unlink()   # not reused: the step runs, and fails
        def failing(cmd, log, env=None, cwd=None, on_line=None): raise nsp.BuildError('translator failed')
        with mock.patch.object(nsp, 'run', failing), self.assertRaises(nsp.BuildError): self.build(False)
        self.assertIn(OLD, self.entries())
        self.build(False); self.assertNotIn(OLD, self.entries())
        nsp.shader_lib.expand(self.sh / 'cache' / f'b-{CHAIN}'); (self.sh / 'cache' / f'b-{CHAIN}' / '_b_cas.txt').unlink(); self.cas(OLD)
        self.build(False)
        self.assertEqual(self.ran, []); self.assertIn(OLD, self.entries())

    def test_no_stamp(self):   # Mac libraries no full build stamped (an interrupted one): no table can name them, so neither key reuses them
        self.build(False)
        nsp.shader_lib.expand(self.sh / 'cache' / f'b-{CHAIN}'); (self.sh / 'cache' / f'b-{CHAIN}' / 'inputs.tsv').unlink()
        self.assertEqual(self.build(True), self.sh / 'cache'); self.assertEqual(len(self.ran), 1)
        self.assertEqual(nsp.shader_lib.read_stamp(self.sh / 'cache' / f'b-{CHAIN}')['game'], '0100535012974000')

    def test_stale_tables(self):   # a reused build makes a table again when it does not name the Mac libraries' stamp
        self.build(True)
        (self.tmp / 'cb_extent.tsv').write_text(f'# chain b-{CHAIN} inputs bbbbbbbbbbbb 2026-10-23T00:00:00+00:00\n')
        self.assertEqual(self.build(True), self.sh / 'cache'); self.assertEqual([Path(c[1]).name for c, _ in self.ran], ['cb_extent.py'])

    def test_the_build_hands_the_table_memo(self):   # c1_guard.py / cb_extent.py keep their answers in the shader cache (DMSH_TABLE_MEMO)
        self.build(True)
        self.assertEqual(self.ran[0][1]['DMSH_TABLE_MEMO'], str(self.sh / 'cache'))

    def test_split_pairs_invalidate_shader_reuse(self):
        # A registered profile may have no pso_pairs.tsv: the split's copy feeds vs_pad.
        def fingerprint(*args, **kwargs):
            path = next(x[1][0] for x in args if isinstance(x, tuple) and x[0] == 'files' and x[1] and x[1][0].name == 'pso_pairs.tsv')
            return str(path.read_bytes() if path.is_file() else b'missing')
        with mock.patch.object(nsp, 'fingerprint', side_effect=fingerprint):
            self.build(True); self.assertEqual(len(self.ran), 1)
            self.build(True); self.assertEqual(self.ran, [])
            (self.sh / 'pso_pairs.tsv').write_text('v\tf1\n')
            self.build(True); self.assertEqual(len(self.ran), 1)
            (self.sh / 'pso_pairs.tsv').write_text('v\tf2\n')
            self.build(True); self.assertEqual(len(self.ran), 1)
            self.build(True); self.assertEqual(self.ran, [])

    def test_shader_watch_reads_the_progress_file(self):   # dmsh_build.py DMSH_PROGRESS
        p = self.tmp / 'progress.json'; watch = nsp.ShaderWatch(p)
        self.assertIsNone(watch())   # not written yet
        p.write_text('{"step": "cache check", "done": 3, "total": 10, "cached": 2}')
        self.assertEqual(watch(), {'step': 'cache check', 'done': 3, 'total': 10, 'unit': 'shaders', 'note': '2 cached'})
        p.write_text('{"step": "compiling", "done": 7, "total": 10, "cached": 6, "misses": 4}')
        self.assertEqual(watch(), {'step': 'compiling', 'done': 7, 'total': 10, 'unit': 'shaders', 'note': '4 not cached'})
        p.write_text('{"step": "comp')   # half written: no progress this time, not an error
        self.assertIsNone(watch())

    def test_shader_watch_follows_all_phases(self):   # RT, mesh, single/dual library images, and table tools straight from DMSH_PROGRESS
        p = self.tmp / 'progress.json'; watch = nsp.ShaderWatch(p)
        p.write_text('{"step": "compiling", "done": 42848, "total": 42848, "cached": 42848, "misses": 0}')
        self.assertEqual(watch(), {'step': 'compiling', 'done': 42848, 'total': 42848, 'unit': 'shaders', 'note': ''})
        p.write_text('{"step": "compiling RT library", "done": 0, "total": 1}')
        self.assertEqual(watch(), {'step': 'compiling RT library', 'done': 0, 'total': 1})
        p.write_text('{"step": "compiling mesh libraries", "done": 3, "total": 12, "unit": "pairs"}')
        self.assertEqual(watch(), {'step': 'compiling mesh libraries', 'done': 3, 'total': 12, 'unit': 'pairs'})
        p.write_text('{"step": "writing the library image", "done": 0, "total": 100, "unit": "files", "bytes": 0}')
        self.assertEqual(watch(), {'step': 'writing the library image', 'done': 0, 'total': 100, 'unit': 'files'})
        p.write_text('{"step": "writing the Mac library image", "done": 50, "total": 100, "unit": "files", "bytes": 2097152}')
        self.assertEqual(watch(), {'step': 'writing the Mac library image', 'done': 50, 'total': 100, 'unit': 'files', 'note': '2.0 MB'})
        p.write_text('{"step": "writing the iOS library image", "done": 10, "total": 40, "unit": "files", "bytes": 1048576}')
        self.assertEqual(watch(), {'step': 'writing the iOS library image', 'done': 10, 'total': 40, 'unit': 'files', 'note': '1.0 MB'})
        p.write_text('{"step": "c1 guard"}')
        self.assertEqual(watch(), {'step': 'c1 guard'})
        p.write_text('{"step": "uniform read extents"}')
        self.assertEqual(watch(), {'step': 'uniform read extents'})
        with contextlib.redirect_stdout(io.StringIO()):
            prog = nsp.Progress('off'); prog.plan(1); prog.stage('iOS shaders')
            for step_payload in (
                '{"step": "writing the Mac library image", "done": 50, "total": 100, "unit": "files", "bytes": 2097152}',
                '{"step": "writing the iOS library image", "done": 10, "total": 40, "unit": "files", "bytes": 1048576}',
                '{"step": "c1 guard"}',
            ):
                p.write_text(step_payload)
                got = watch(); assert got is not None; prog.set(**got)
            assert prog.cur is not None
            self.assertEqual((prog.cur.step, prog.cur.done, prog.cur.total, prog.cur.unit, prog.cur.note), ('c1 guard', None, None, '', ''))
            prog.close()


class EnvFile(Base):
    def test_pairs(self):
        p = self.tmp / 'env.txt'; p.write_text('# a comment\nDM_A=1\n  DM_B = x=y\n=nokey\nnoeq\n\nDM_C=\n')
        self.assertEqual(nsp.env_file_pairs(p), {'DM_A': '1', 'DM_B': ' x=y', 'DM_C': ''})

    def test_missing(self):
        with self.assertRaises(nsp.BuildError): nsp.env_file_pairs(self.tmp / 'none.txt')

    def test_mac_run_romfs_overlay_merges_after_env_file(self):
        work, game, patched = self.tmp / 'work', self.tmp / 'game', self.tmp / 'patched'
        for d in (work, game / 'RomFS', patched): d.mkdir(parents=True)
        g = types.SimpleNamespace(table=lambda n: self.tmp / n, get={}.get)
        parts = {}
        cmd = nsp.mac_run(work, game, patched, self.tmp / 'dmhost', self.tmp / 'font', self.tmp / 'msl', None, 'vulkan', 'en-US', {}, self.logs, g,
                          parts=parts, romfs_overlay='/mods/a:/mods/b')
        self.assertEqual(parts['env']['DM_ROMFS_OVERLAY'], '/mods/a:/mods/b')
        self.assertIn('DM_ROMFS_OVERLAY=/mods/a:/mods/b', cmd)

        ef = self.tmp / 'env.txt'; ef.write_text('DM_ROMFS_OVERLAY=/user/first\n')
        parts2 = {}
        cmd2 = nsp.mac_run(work, game, patched, self.tmp / 'dmhost', self.tmp / 'font', self.tmp / 'msl', None, 'vulkan', 'en-US', {}, self.logs, g,
                           env_file=str(ef), parts=parts2, romfs_overlay='/mods/a:/mods/b')
        self.assertEqual(parts2['env']['DM_ROMFS_OVERLAY'], '/user/first:/mods/a:/mods/b')
        self.assertIn('DM_ROMFS_OVERLAY=/user/first:/mods/a:/mods/b', cmd2)


if __name__ == '__main__':
    unittest.main()
