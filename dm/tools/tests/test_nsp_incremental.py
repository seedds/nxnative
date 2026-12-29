"""NSP script reuse across derived and provisional builds. Real fingerprints and mock tool runs; no game files, keys or Xcode needed."""
import ast
import collections
from functools import partial
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import tracemalloc
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/games')); sys.path.insert(0, str(REPO / 'dm/tools')); sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
import dmsh_chain, game, nacp, profile_guess
spec = importlib.util.spec_from_file_location('build_ipa_from_nsp', REPO / 'scripts/build_ipa_from_nsp.py')
nsp = importlib.util.module_from_spec(spec); spec.loader.exec_module(nsp)
nsp.pg, nsp.nacp = profile_guess, nacp   # main sets them

TID = 0x0100AAAA00000000
BID, BID2 = 'ab' * 16, 'cd' * 16


def nso(path, bid):   # an NSO header: the build ID at +0x40
    path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(b'NSO0' + bytes(0x3c) + bytes.fromhex(bid) + bytes(0x50))


def control(path, disp):   # control.nacp with the display version at 0x3060
    path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(bytes(0x3060) + disp.encode().ljust(0x10, b'\0') + bytes(0xa0))


class ProvisionalVersionSelection(unittest.TestCase):
    def test_stale_base_profile_never_silently_ignores_update(self):
        with self.assertRaisesRegex(nsp.BuildError, "profile-out.*Refusing to silently"):
            nsp.provisional_version({"v0": None, "v983040": None}, {"v0": {}}, "", Path("cached-profile"))

    def test_explicit_base_selection_is_preserved(self):
        self.assertEqual(nsp.provisional_version({"v0": None, "v983040": None}, {"v0": {}}, "v0", Path("cached-profile")), "v0")

    def test_selected_update_must_be_available(self):
        with self.assertRaisesRegex(nsp.BuildError, "not in the input folder"):
            nsp.provisional_version({"v0": None}, {"v0": {}, "v983040": {}}, "v983040", Path("cached-profile"))

    def test_current_profile_uses_numeric_newest_input(self):
        self.assertEqual(nsp.provisional_version({"v0": None, "v9": None, "v10": None}, {"v0": {}, "v9": {}, "v10": {}}, "", Path("cached-profile")), "v10")

    def test_input_version_uses_numeric_max_and_rejects_missing(self):
        have = {"v0": None, "v9": None, "v10": None}
        self.assertEqual(nsp.input_version(have, ""), "v10")
        self.assertEqual(nsp.input_version(have, None), "v10")
        self.assertEqual(nsp.input_version(have, "v0"), "v0")
        with self.assertRaisesRegex(nsp.BuildError, "not in the input folder"):
            nsp.input_version(have, "v99")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve(); self.addCleanup(shutil.rmtree, self.tmp)
        self.src = self.tmp / 'games' / f'{TID:016X}'; self.src.mkdir(parents=True)
        (self.src / 'game.tsv').write_text('\n'.join([f'title_id\t{TID:016X}', f'program_id\t{TID:016X}', 'name\tTest Game', 'modules\tmain', 'app_category\tpublic.app-category.games',
                                                      'romfs_marker\ta/b', f'build\tv0\t1.0.0\tmain={BID}', 'package\tv0', 'shader_versions\tv0']) + '\n')
        (self.src / 'shader_map.tsv').write_text('# registered\npkg.bin\t0\tvertex\tregistered\tx\n')
        (self.src / 'shader_facts_manual.tsv').write_text('k\t{"manual": 1}\n')
        (self.src / 'pso_manifest.tsv').write_text('S\tk\tvertex\n')
        (self.src / 'dmsh_chain.h').write_text('#define DMSH_CHAIN "old"\n')
        self.ex = self.tmp / 'extract/v65536'; nso(self.ex / 'ExeFS/main', BID2); control(self.ex / 'control.nacp', '1.1.0')
        (self.ex / 'RomFS').mkdir(); (self.ex / 'RomFS/a.bin').write_bytes(b'romfs')
        self.pdir = self.tmp / 'derived' / f'{TID:016X}'
        self.imported = {}   # what main imports from modules the list leaves out (profile_guess.main_modules, with its own tests: these NSOs are headers only)
        for cm in (mock.patch.dict(os.environ, {'DM_GAMES_DIR': str(self.tmp / 'games')}), mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'say', lambda m: None),
                   mock.patch.object(nsp.pg, 'main_modules', lambda exefs, mods: self.imported)):
            cm.__enter__(); self.addCleanup(cm.__exit__, None, None, None)

    def derive(self, ver='v65536', mods=('main',), app=None):
        return nsp.derive_profile(game.Game(self.src), self.pdir, ver, self.ex, list(mods), app)

    def redump(self, path):   # identical bytes and size, but a fresh extraction or capture timestamp
        before = path.stat()
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))


class DeriveProfile(Base):
    def later_stages(self):   # what later stages (a check boot, the shader split) write into the derived profile
        nsp.set_keys(game.Game(self.pdir), {'mem_used': ('0x4800000', 'rewritten modules')}, 'After the rewrite')
        (self.pdir / 'shader_map.tsv').write_text('# split\npkg.bin\t0\tvertex\tderived\tx\n')

    def assert_kept(self):
        self.assertEqual(game.Game(self.pdir).get('mem_used'), '0x4800000')
        self.assertIn('derived', (self.pdir / 'shader_map.tsv').read_text())

    def assert_fresh(self):
        self.assertNotIn('mem_used', [k for k, _ in game.Game(self.pdir).rows])
        self.assertFalse((self.pdir / 'shader_map.tsv').exists())

    def test_cross_title_marker_uses_actual_regional_resources(self):
        import romfs_image
        for image in (False, True):
            for present in (True, False):
                with self.subTest(image=image, original_marker_present=present):
                    rom = self.ex / 'RomFS'
                    shutil.rmtree(rom, ignore_errors=True); rom.mkdir()
                    (self.ex / 'RomFS.img').unlink(missing_ok=True)
                    (rom / 'CPK').mkdir()
                    (rom / 'CPK/ALL_ASIA.CPK').write_bytes(b'fixture' * 10)
                    if present: (rom / 'CPK/ALL_USEU.CPK').write_bytes(b'fixture')
                    text = (self.src / 'game.tsv').read_text().replace('romfs_marker\ta/b', 'romfs_marker\tCPK/ALL_USEU.CPK')
                    (self.src / 'game.tsv').write_text(text)
                    if image:
                        romfs_image.pack(str(rom), str(self.ex / 'RomFS.img'))
                        shutil.rmtree(rom)
                    self.derive(app=TID + 0x1000)
                    marker = 'CPK/ALL_USEU.CPK' if present else 'CPK/ALL_ASIA.CPK'
                    self.assertEqual(game.Game(self.pdir).get('romfs_marker'), marker)
                    self.assertTrue((nsp.rfs.source(self.ex) / marker).is_file())
                    self.later_stages(); self.derive(app=TID + 0x1000); self.assert_kept()
                    self.assertEqual(game.Game(self.src).get('romfs_marker'), 'CPK/ALL_USEU.CPK')

    def test_same_title_keeps_missing_marker_for_validation(self):
        self.derive(app=TID)
        self.assertEqual(game.Game(self.pdir).get('romfs_marker'), 'a/b')

    def test_cross_title_empty_romfs_keeps_missing_marker_for_validation(self):
        (self.ex / 'RomFS/a.bin').unlink()
        self.derive(app=TID + 0x1000)
        self.assertEqual(game.Game(self.pdir).get('romfs_marker'), 'a/b')

    def test_shader_only_profile_keeps_missing_marker(self):
        nsp.derive_profile(game.Game(self.src), self.pdir, 'v65536', self.ex, ['main'], app=TID + 0x1000, shader_only=True)
        self.assertEqual(game.Game(self.pdir).get('romfs_marker'), 'a/b')

    def test_unchanged_inputs_keep_later_stages(self):
        self.assertEqual(self.derive(), '1.1.0')
        self.later_stages()
        self.assertEqual(self.derive(), '1.1.0')
        self.assert_kept()
        self.assertEqual(game.Game(self.pdir).builds()['v65536']['main'], BID2)
        self.assertEqual(self.derive(), '1.1.0'); self.assert_kept()   # still kept on a third run

    def test_a_module_the_version_does_not_ship_is_left_out(self):   # Mario Kart World 1.0.0 has no subsdk1, which the 1.8.0 profile loads
        (self.src / 'game.tsv').write_text((self.src / 'game.tsv').read_text().replace('modules\tmain\n', 'modules\tmain subsdk1 sdk\n'))
        nso(self.ex / 'ExeFS/sdk', BID)
        self.derive(mods=('main', 'subsdk1', 'sdk'))
        g = game.Game(self.pdir)
        self.assertEqual(g.words('modules'), ['main', 'sdk'])
        self.assertIn('# this version ships no subsdk1', (self.pdir / 'game.tsv').read_text())
        self.assertNotIn('subsdk1', g.builds()['v65536'])
        nso(self.ex / 'ExeFS/subsdk1', BID2); self.derive(mods=('main', 'subsdk1', 'sdk'))   # a version that ships it keeps the profile's list
        self.assertEqual(game.Game(self.pdir).words('modules'), ['main', 'subsdk1', 'sdk'])

    def test_a_module_main_imports_that_the_list_leaves_out_is_added(self):   # Absolum: subsdk2 was the movie module in 1.1.2; 1.2.1 ships it as subsdk0, and no subsdk2 (issue #1211)
        (self.src / 'game.tsv').write_text((self.src / 'game.tsv').read_text().replace('modules\tmain\n', 'modules\tmain subsdk2 sdk\n'))
        nso(self.ex / 'ExeFS/sdk', BID); nso(self.ex / 'ExeFS/subsdk0', 'ee' * 16); nso(self.ex / 'ExeFS/subsdk1', 'ff' * 16)
        self.imported = {'subsdk0': 'NintendoSDK_movie'}
        self.derive(mods=('main', 'subsdk2', 'sdk'))
        g = game.Game(self.pdir); text = (self.pdir / 'game.tsv').read_text()
        self.assertEqual(g.words('modules'), ['main', 'subsdk0', 'sdk'])
        self.assertEqual(g.build_modules()[BID2], ['main', 'subsdk0', 'sdk'])   # the host loads what the row names; subsdk1 stays out
        self.assertIn('# this version ships no subsdk2', text)
        self.assertIn('# main imports from subsdk0 (NintendoSDK_movie), which the profile does not list', text)
        self.assertEqual(g.builds()['v65536']['subsdk0'], 'ee' * 16)
        self.assertNotIn('subsdk1', g.builds()['v65536'])

    def test_nothing_imported_keeps_the_list(self):
        (self.src / 'game.tsv').write_text((self.src / 'game.tsv').read_text().replace('modules\tmain\n', 'modules\tmain sdk\n'))
        nso(self.ex / 'ExeFS/sdk', BID); nso(self.ex / 'ExeFS/subsdk0', 'ee' * 16)
        self.derive(mods=('main', 'sdk'))
        g = game.Game(self.pdir)
        self.assertEqual(g.words('modules'), ['main', 'sdk'])
        self.assertNotIn('# main imports', (self.pdir / 'game.tsv').read_text())
        self.assertNotIn('subsdk0', g.builds()['v65536'])

    def test_shader_tables_alone_add_no_module(self):
        self.imported = {'subsdk0': 'NintendoSDK_movie'}
        nsp.derive_profile(game.Game(self.src), self.pdir, 'v65536', self.ex, ['main'], shader_only=True)
        self.assertEqual(game.Game(self.pdir).words('modules'), ['main'])

    def test_a_profile_is_never_derived_onto_its_own_folder(self):
        own = self.tmp / 'profile' / f'{TID:016X}'; shutil.copytree(self.src, own)   # this script's own profile, where its derived copy would go
        before = {p.name: p.read_bytes() for p in own.iterdir()}
        with self.assertRaises(nsp.BuildError):   # before: the folder's files were deleted, then copied from themselves (Chained Echoes: FileNotFoundError, its tables gone)
            nsp.derive_profile(game.Game(own), own, 'v65536', self.ex, ['main'], shader_only=True)
        self.assertEqual({p.name: p.read_bytes() for p in own.iterdir()}, before)

    def test_the_same_profile_in_another_checkout_keeps_later_stages(self):
        self.derive(); self.later_stages()
        other = self.tmp / 'checkout2' / 'games' / f'{TID:016X}'; shutil.copytree(self.src, other)   # the repository cloned again, or a front end's own copy of it
        nsp.derive_profile(game.Game(other), self.pdir, 'v65536', self.ex, ['main'])
        self.assert_kept()
        self.assertNotIn(str(self.tmp), (self.pdir / 'game.tsv').read_text())

    def test_changed_inputs_derive_again(self):
        changes = {
            'source game.tsv': lambda: (self.src / 'game.tsv').write_text((self.src / 'game.tsv').read_text() + 'pad_layout\tfull\n'),
            'source manual table': lambda: (self.src / 'shader_facts_manual.tsv').write_text('k\t{"manual": 2}\n'),
            'main build': lambda: nso(self.ex / 'ExeFS/main', 'ef' * 16),
            'display version': lambda: control(self.ex / 'control.nacp', '1.2.0'),
        }
        for what, change in changes.items():
            with self.subTest(what):
                self.derive(); self.later_stages(); self.derive(); self.assert_kept()
                change(); self.derive(); self.assert_fresh()
                for p in self.src.iterdir():
                    if p.name not in nsp.DERIVED_SKIP: self.assertEqual((self.pdir / p.name).read_bytes(), p.read_bytes())
        self.assertEqual(game.Game(self.pdir).builds()['v65536'], {'display': '1.2.0', 'main': 'ef' * 16})

    def test_changed_arguments_derive_again(self):
        nso(self.ex / 'ExeFS/sdk', BID)   # in the build row only when the modules name it
        for what, kw in (('version', {'ver': 'v131072'}), ('modules', {'mods': ('main', 'sdk')}), ('title', {'app': 0x0100AAAA00FFF000})):
            with self.subTest(what):
                self.derive(); self.later_stages(); self.derive(); self.assert_kept()
                self.derive(**kw); self.assert_fresh()
        self.assertEqual(game.Game(self.pdir).title_id, 0x0100AAAA00FFF000)

    def test_a_file_the_split_does_not_read_refreshes_the_copies_and_keeps_later_stages(self):   # a geo_mesh.tsv row used to wipe the split's tables
        changes = {
            'source chain header': lambda: (self.src / 'dmsh_chain.h').write_text('#define DMSH_CHAIN "new"\n'),
            'new source file': lambda: (self.src / 'bf_want.tsv').write_text('# new\n'),
            'edited source file': lambda: (self.src / 'pso_manifest.tsv').write_text('S\tk3\tpixel\n'),
        }
        for what, change in changes.items():
            with self.subTest(what):
                self.derive(); self.later_stages(); self.derive(); self.assert_kept()
                change(); self.derive(); self.assert_kept()
                for p in self.src.iterdir():
                    if p.name not in nsp.DERIVED_SKIP: self.assertEqual((self.pdir / p.name).read_bytes(), p.read_bytes())
                self.assertEqual(self.derive(), '1.1.0'); self.assert_kept()   # and the next run reuses the folder as it is

    def test_removed_source_file_goes(self):
        self.derive(); self.later_stages(); self.derive(); self.assert_kept()
        (self.src / 'pso_manifest.tsv').unlink(); self.derive()
        self.assertFalse((self.pdir / 'pso_manifest.tsv').exists()); self.assert_kept()

    def test_no_split_key_derives_again(self):   # a folder derived before the split key, or one whose split key is gone
        self.derive(); self.later_stages()
        nsp.derived_split_key(self.pdir).unlink()
        (self.src / 'pso_manifest.tsv').write_text('S\tk3\tpixel\n'); self.derive(); self.assert_fresh()

    def test_edited_copy_is_kept_until_inputs_change(self):   # the stored digest is of the inputs, not of the derived files
        self.derive(); (self.pdir / 'pso_manifest.tsv').write_text('S\tk2\tpixel\n'); self.derive()
        self.assertEqual((self.pdir / 'pso_manifest.tsv').read_text(), 'S\tk2\tpixel\n')

    def test_shader_only_derivation_preserves_builds_without_linking_patches(self):
        source = self.src / 'game.tsv'
        source.write_text(source.read_text() + f'build\tv65536\t1.1.0\tmain={BID2}\nshader_versions\tv0 v65536\n')
        patch = self.src / 'patches.py'; patch.write_text(f'CUTS = {{"{BID}": []}}\n')
        g = game.Game(self.src)
        with mock.patch.object(Path, 'symlink_to', side_effect=OSError('no symlinks')):
            nsp.derive_profile(g, self.pdir, 'v65536', self.ex, ['main'], shader_only=True)
        derived = game.Game(self.pdir)
        self.assertEqual(derived.rows, g.rows)
        self.assertEqual(derived.builds(), g.builds())
        self.assertFalse((self.pdir / 'patches.py').exists())
        self.assertFalse((self.pdir / 'patches.py').is_symlink())
        derived.table('shader_map.tsv').write_text('generated DLC shader rows\n')
        nsp.derive_profile(g, self.pdir, 'v65536', self.ex, ['main'], shader_only=True)
        self.assertEqual(derived.table('shader_map.tsv').read_text(), 'generated DLC shader rows\n')

    def test_shader_only_derivation_keeps_the_registered_gl_capture_list(self):
        capture = self.src / 'gl_capture.tsv'
        capture.write_text('0123456789abcdef.vert\n')
        g = game.Game(self.src)
        nsp.derive_profile(g, self.pdir, 'v65536', self.ex, ['main'], shader_only=True)
        copied = self.pdir / capture.name
        self.assertEqual(copied.read_text(), capture.read_text())

        shader_map = self.pdir / 'shader_map.tsv'
        shader_map.write_text('generated shader rows\n')
        capture.write_text('fedcba9876543210.frag\n')
        nsp.derive_profile(g, self.pdir, 'v65536', self.ex, ['main'], shader_only=True)
        self.assertEqual(copied.read_text(), capture.read_text())

        capture.unlink()
        nsp.derive_profile(g, self.pdir, 'v65536', self.ex, ['main'], shader_only=True)
        self.assertFalse(copied.exists())
        self.assertEqual(shader_map.read_text(), 'generated shader rows\n')

        capture.write_text('0123456789abcdef.vert\n')
        self.derive()
        self.assertFalse(copied.exists())

    def test_derived_profile_keeps_generated_gl_capture_list_across_copied_file_refresh(self):
        self.derive()
        self.later_stages()
        generated = '# GLSL shader stages captured during GLSLC boot\n5af104ec5292c8b1.vert\nb415201fc53812c3.frag\n'
        (self.pdir / 'gl_capture.tsv').write_text(generated)

        # Updating or removing a copied file keeps both the NVN split tables and the derived build's own GL capture list.
        (self.src / 'pso_manifest.tsv').write_text('S\tk3\tpixel\n')
        self.derive()
        self.assert_kept()
        self.assertEqual((self.pdir / 'gl_capture.tsv').read_text(), generated)
        self.assertEqual((self.pdir / 'pso_manifest.tsv').read_text(), 'S\tk3\tpixel\n')

        (self.src / 'pso_manifest.tsv').unlink()
        (self.src / 'gl_capture.tsv').write_text('0123456789abcdef.vert\n')   # registered list stays ignored by another build
        self.derive()
        self.assert_kept()
        self.assertEqual((self.pdir / 'gl_capture.tsv').read_text(), generated)
        self.assertFalse((self.pdir / 'pso_manifest.tsv').exists())

        # Changing a split input still starts fresh without carrying the previous build's capture list.
        (self.src / 'game.tsv').write_text((self.src / 'game.tsv').read_text() + 'pad_layout\tfull\n')
        self.derive()
        self.assert_fresh()
        self.assertFalse((self.pdir / 'gl_capture.tsv').exists())

    def test_derived_main_without_frame_step_stubs_keeps_the_games_step(self):
        source = self.src / 'game.tsv'; source.write_text(source.read_text() + 'fps_target\t60\n')
        (self.src / 'patches.py').write_text(f'def frame_step(ctx): pass\nFRAME_STEP = {{"{BID}": frame_step}}\n')   # stubs for the registered main only, never run
        self.derive()
        self.assertEqual(game.Game(self.pdir).get('fps_target'), '0')
        self.assertIn('frame step stubs for other builds only', (self.pdir / 'game.tsv').read_text())
        (self.src / 'patches.py').write_text(f'FRAME_STEP = {{"{BID}": 1, "{BID2}": 2}}\n')   # the derived main has stubs too
        self.derive(); self.assertEqual(game.Game(self.pdir).get('fps_target'), '60')
        (self.src / 'patches.py').write_text('CUTS = {}\n'); self.derive()   # no frame step in the profile
        self.assertEqual(game.Game(self.pdir).get('fps_target'), '60')
        (self.src / 'patches.py').write_text(f'FRAME_STEP = {{"{BID}": 1}}\n'); self.derive()
        nsp.derive_profile(game.Game(self.src), self.pdir, 'v65536', self.ex, ['main'], shader_only=True)   # shader tables only: the settings stay
        self.assertEqual(game.Game(self.pdir).get('fps_target'), '60')
        (self.src / 'patches.py').write_text(f'FRAME_STEP = {{"{BID}": 1}}\nMATCH_FRAME_STEP = {{"main": []}}\n'); self.derive()   # stubs placed by function may serve it
        self.assertEqual(game.Game(self.pdir).get('fps_target'), '60')

    def test_missing_corrupt_and_duplicate_override_rows_derive_again(self):
        for change in ('missing', 'corrupt', 'override', 'indented override', 'truncated'):
            with self.subTest(change):
                self.derive(); p = self.pdir / 'game.tsv'; original = p.read_text()
                if change == 'missing': broken = original.replace('romfs_marker\ta/b\n', '')
                elif change == 'corrupt': broken = original.replace('romfs_marker\ta/b', 'romfs_marker\tx/y')
                elif change == 'override': broken = 'romfs_marker\tx/y\n' + original
                elif change == 'indented override': broken = ' romfs_marker\tx/y\n' + original
                else: broken = original[:original.index('romfs_marker')]
                p.write_text(broken)
                self.derive()
                self.assertEqual(p.read_text(), original)

    def test_repeated_source_rows_and_computed_additions_are_kept(self):
        p = self.src / 'game.tsv'; p.write_text(p.read_text() + 'extra\tone\nextra\tone\n')
        self.derive(); self.later_stages(); self.derive(); self.assert_kept()
        p = self.pdir / 'game.tsv'; p.write_text(p.read_text().replace('extra\tone\n', '', 1))
        self.derive()
        self.assertEqual(game.Game(self.pdir).values('extra'), [['one'], ['one']])

    def test_derived_replace_failure_preserves_original(self):
        self.derive(); p = self.pdir / 'game.tsv'; before = p.read_bytes()
        with mock.patch.object(nsp.os, 'replace', side_effect=OSError('interrupted replace')):
            with self.assertRaisesRegex(OSError, 'interrupted replace'): self.derive(ver='v131072')
        self.assertEqual(p.read_bytes(), before)

    def test_set_keys_replace_failure_preserves_original(self):
        self.derive(); g = game.Game(self.pdir); before = g.table('game.tsv').read_bytes()
        with mock.patch.object(nsp.os, 'replace', side_effect=OSError('interrupted replace')):
            with self.assertRaisesRegex(OSError, 'interrupted replace'):
                nsp.set_keys(g, {'mem_used': ('0x4800000', 'rewritten modules')}, 'After the rewrite')
        self.assertEqual(g.table('game.tsv').read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.pdir.iterdir() if p.name.startswith('.game.tsv')), [])

    def test_heap_stamp_replace_failure_preserves_original(self):
        self.derive(); nsp.set_keys(game.Game(self.pdir), {'mem_alias': ('0x80000000', '')}, 'A profile'); g = game.Game(self.pdir); before = g.table('game.tsv').read_bytes()
        logs = self.tmp / 'logs'; logs.mkdir()
        def boot(*args): (logs / 'heap_check.log').write_text('>>> nnMain\n'); return 0
        with mock.patch.object(nsp, 'build_mac_host'), mock.patch.object(nsp, 'boot_mac', side_effect=boot), \
             mock.patch.object(nsp.pg, 'heap_signals', return_value={}), mock.patch.object(nsp.os, 'replace', side_effect=OSError('interrupted replace')):
            with self.assertRaisesRegex(OSError, 'interrupted replace'):
                nsp.heap_check(REPO, self.ex, self.tmp / 'patched', self.tmp / 'work', {}, logs, g)
        self.assertEqual(g.table('game.tsv').read_bytes(), before)

    def test_heap_check_runs_on_the_profiles_alias_region(self):   # its keys are for that layout, the iPhone's, not the Mac host's 64 GB
        self.derive(); nsp.set_keys(game.Game(self.pdir), {'mem_alias': ('0x80000000', '')}, 'A profile'); g = game.Game(self.pdir)
        logs = self.tmp / 'logs'; logs.mkdir(); seen = {}
        def boot(host, patched, henv, *args): seen.update(henv); (logs / 'heap_check.log').write_text('>>> nnMain\n'); return 0
        with mock.patch.object(nsp, 'build_mac_host'), mock.patch.object(nsp, 'boot_mac', side_effect=boot), mock.patch.object(nsp.pg, 'heap_signals', return_value={}):
            nsp.heap_check(REPO, self.ex, self.tmp / 'patched', self.tmp / 'work', {}, logs, g)
        self.assertEqual(seen['DM_ALIAS_SIZE'], '0x80000000')

    def test_heap_check_boots_again_after_it_resizes_the_heap_region(self):   # the app pool check behind the heap request runs only on the second boot
        with (self.src / 'game.tsv').open('a') as f: f.write('mem_alias\t0x80000000\nmem_reserve\t0x140000000\nmem_stack\t0x10000000\napp_pool\t0xc8000000\n')
        self.derive(); logs = self.tmp / 'logs'; logs.mkdir(); aliases = []
        runs = iter(['>>> nnMain\n[dm] SetHeapSize OOM: req 0xc9000000 > cap 0x8000000\n', '>>> nnMain\n[mem] SetHeapSize 0xc9000000 > app pool 0xc8000000 less used memory 0x4000000\n'])
        def boot(host, patched, henv, *args): aliases.append(henv['DM_ALIAS_SIZE']); (logs / 'heap_check.log').write_text(next(runs)); return 0
        with mock.patch.object(nsp, 'build_mac_host'), mock.patch.object(nsp, 'boot_mac', side_effect=boot):
            g = nsp.heap_check(REPO, self.ex, self.tmp / 'work/patched_v65536', self.tmp / 'work', {}, logs, game.Game(self.pdir))
        self.assertEqual(aliases, ['0x80000000', '0x50000000'])   # the second boot runs on the resized layout, and there is no third
        self.assertEqual((g.get('mem_alias'), g.values('mem_used')), ('0x50000000', []))   # the host charges the used memory it reports: no module size to make up for
        self.assertIn('the heap request did not fit, then the heap did not fit the app pool less used memory; set mem_alias', g.table('game.tsv').read_text())

    def test_a_heap_check_whose_boot_stopped_early_runs_again(self):   # its stamp counted as a finished check, so every later build kept the guessed heap (GitHub issues #4157 and #3782: exit 0 before nnMain)
        with (self.src / 'game.tsv').open('a') as f: f.write('mem_alias\t0x118000000\nmem_reserve\t0x140000000\nmem_stack\t0x10000000\napp_pool\t0xcd500000\n')
        logs = self.tmp / 'logs'; logs.mkdir(); patched = self.tmp / 'work/patched_v65536'; patched.parent.mkdir(); patched.with_name(patched.name + '.key').write_text('a' * 64 + '\n')
        too_big = ('>>> nninitStartup\n[dm] SetHeapSize OOM: req 0xc6600000 > cap 0x8000000\n', 134); fits = ('>>> nninitStartup\n[dm] [mem] heap 3.10 GB (heap region 3.12 GB)\n', None)
        def build(*boots):   # main's rule: the check runs unless the profile's stamp says it is done. boots: the host log and exit code (None: still running) of each boot to come; (boots taken, mem_alias after them)
            left, g = list(boots), game.Game(self.pdir)
            def boot(*args): text, rc = left.pop(0); (logs / 'heap_check.log').write_text(text); return rc
            with mock.patch.object(nsp, 'build_mac_host'), mock.patch.object(nsp, 'boot_mac', side_effect=boot):
                if not nsp.heap_checked(g): g = nsp.heap_check(REPO, self.ex, patched, self.tmp / 'work', {}, logs, g)
            return len(boots) - len(left), g.get('mem_alias')
        def stamps(): return [l.split(', ', 1)[1] for l in (self.pdir / 'game.tsv').read_text().splitlines() if l.startswith('# heap check: ')]
        for how, first, sized, then, last in (
                ('the host stopped before nnMain (exit 0)', [('>>> nninitStartup\n[dm] svcExitProcess\n', 0)], '0x118000000', [too_big, fits], 'the heap request did not fit, then heap 3.10 GB; set mem_alias'),
                ('no nnMain within the time limit', [('>>> nninitStartup\n', None)], '0x118000000', [too_big, fits], 'the heap request did not fit, then heap 3.10 GB; set mem_alias'),
                ('the heap request did not fit, then the host stopped before nnMain (exit 1); set mem_alias', [too_big, ('>>> nninitStartup\n', 1)], '0x58000000', [fits], 'heap 3.10 GB'),
                ('the host stopped before the end of the check window (exit 134)', [('>>> nnMain\n', 134)], '0x118000000', [too_big, fits], 'the heap request did not fit, then heap 3.10 GB; set mem_alias')):
            with self.subTest(how):
                shutil.rmtree(self.pdir, ignore_errors=True); self.derive(); nsp.PROG.reset_mock()
                self.assertEqual(build(*first), (len(first), sized)); said, end, stamped = nsp.PROG.say.call_args, nsp.PROG.end.call_args, stamps()
                with (self.pdir / 'game.tsv').open('a') as f: f.write(f'\n# address regions: 2026-12-27, no address regions (rewrite {"a" * 12})\n')   # the region check of the same build
                self.assertEqual(build(*then), (len(then), '0x58000000'), 'the next build, whose host gets the game to its heap request')
                self.assertEqual((stamped, stamps()), ([how], [last]))   # one stamp, which says how the last check ended
                self.assertEqual(nsp.region_checked(game.Game(self.pdir), patched), 'set ' not in last)   # another layout: the region check runs again
                self.assertEqual(build(fits), (0, '0x58000000'), 'the check is done')
                self.assertIn('[RED] heap check: ' + how.partition('; ')[0] + ': the next build checks again', said.args[0]); self.assertTrue(end.kwargs['warn'])
        shutil.rmtree(self.pdir); self.derive()   # a game that sets no heap: still running at the end of its time in nnMain, so the check is done
        self.assertEqual((build(('>>> nnMain\n', None)), stamps(), build(fits)), ((1, '0x118000000'), ['no heap set'], (0, '0x118000000'))); self.assertFalse(nsp.PROG.end.call_args.kwargs.get('warn'))

    def test_a_finished_heap_check_stays_done(self):   # the stamps of earlier versions too; only one whose last boot stopped early is not
        for how, done in (('heap 3.10 GB', True), ('no heap set; set stdalloc_cap', True), ('the heap request did not fit, then heap 3.10 GB; set mem_alias, depth_mode', True),
                          ('the heap request did not fit', True), ('the heap request did not fit, then the heap did not fit the app pool less used memory; set mem_alias', True),
                          ('the host stopped before nnMain (exit 0)', False), ('the host stopped before nnMain (exit 134); set depth_mode', False), ('no nnMain within the time limit', False),
                          ('the heap request did not fit, then the host stopped before nnMain (exit -6); set mem_alias', False)):
            with self.subTest(how):
                self.derive(); p = self.pdir / 'game.tsv'; text = p.read_text()
                self.assertFalse(nsp.heap_checked(game.Game(self.pdir)))
                p.write_text(text + f'\n# heap check: 2026-12-17, {how}\n')
                self.assertEqual(nsp.heap_checked(game.Game(self.pdir)), done)
                p.write_text(text)

    def check_boot(self, name, log):   # a check on the derived profile, whose boot writes this log; the profile after it
        logs = self.tmp / 'logs'; logs.mkdir(exist_ok=True); patched = self.tmp / 'work/patched_v65536'
        def boot(*args): (logs / f'{name}_check.log').write_text(log); return 0
        with mock.patch.object(nsp, 'build_mac_host'), mock.patch.object(nsp, 'boot_mac', side_effect=boot):
            if name == 'heap': return nsp.heap_check(REPO, self.ex, patched, self.tmp / 'work', {}, logs, game.Game(self.pdir))
            return nsp.region_check(REPO, self.ex, patched, self.tmp / 'work', {}, logs, game.Game(self.pdir))

    def test_a_check_boot_sets_the_depth_mode_the_game_calls(self):   # before the prebuild reads it (Super Mario RPG: 0 of 34 lookups hit an archive made at the default mode)
        with (self.src / 'game.tsv').open('a') as f: f.write('mem_alias\t0x80000000\nmem_reserve\t0x140000000\nmem_stack\t0x10000000\napp_pool\t0x40000000\n')
        for name in ('heap', 'region'):
            with self.subTest(check=name):
                self.derive()
                self.assertEqual(self.check_boot(name, '>>> nnMain\n').get('depth_mode', 'none'), 'none')   # no call: unknown, not GL
                g = self.check_boot(name, '>>> nnMain\n[dm] [nvn] depth mode near=0 (as D3D / Metal)\n')
                self.assertEqual(g.get('depth_mode'), 'zero')
                self.assertEqual(g.get('mem_alias'), '0x80000000')   # the keys around it stay
                g = self.check_boot(name, '>>> nnMain\n')   # a later boot that stops earlier keeps what an earlier one saw
                self.assertEqual(g.get('depth_mode'), 'zero')
                self.assertEqual([k for k, _ in g.rows].count('depth_mode'), 1)
                (self.pdir / 'game.tsv').unlink()   # the next check derives afresh

    def test_depth_mode_is_no_shader_input(self):   # a check that sets it must not schedule the game's shaders again
        self.derive(); before = dmsh_chain.inputs(game.Game(self.pdir))
        g = nsp.set_keys(game.Game(self.pdir), {'depth_mode': ('zero', 'seen')}, 'Address region check')
        self.assertEqual(dmsh_chain.inputs(g), before)

    def test_a_provisional_profile_moves_to_dm_games_with_its_shader_inputs(self):   # Super Mario RPG: "(provisional profile)" in the note scheduled all 82,032 libraries again for identical shaders
        F = {'romfs': {'dirs': collections.Counter(), 'extb': {}, 'exts': {}, 'extc': {}, 'biggest': (0, 'big.bin')}, 'sdk': '14', 'program': None, 'mods': {'main': {'bid': BID}}}
        pdir = self.tmp / 'provisional' / f'{TID:016X}'
        with mock.patch.object(nsp.pg, 'guess', return_value={'modules': ('main', '')}):
            nsp.write_profile(pdir, TID, {'F': F, 'name': 'Some Game', 'survey': 'survey.md', 'version': 'v0', 'display': '1.0.0'})
        g = game.Game(pdir)
        self.assertEqual(g.get('shader_note'), 'Some Game shaders')
        self.assertIn('Provisional game profile', g.table('game.tsv').read_text())   # the file still says what it is, in a comment
        moved = self.tmp / 'moved' / f'{TID:016X}'; shutil.copytree(pdir, moved)
        text = [l for l in (moved / 'game.tsv').read_text().splitlines() if not l.startswith('#')]   # a registered profile's own comments
        (moved / 'game.tsv').write_text('\n'.join(text) + '\n')
        self.assertEqual(dmsh_chain.inputs(game.Game(moved)), dmsh_chain.inputs(g))

    def test_provisional_prep_seeds_manifest_from_repo_manifest_only_folder(self):
        F = {'romfs': {'dirs': collections.Counter(), 'extb': {}, 'exts': {}, 'extc': {}, 'biggest': (0, 'big.bin')}, 'sdk': '14', 'program': None, 'mods': {'main': {'bid': BID}}}
        fake_repo = self.tmp / 'repo'
        repo_dir = fake_repo / 'dm/games' / f'{TID:016X}'
        repo_dir.mkdir(parents=True)
        seed = game.gzip_bytes('# Prewarm\nC\t0000000000000001_b\n')
        (repo_dir / 'pso_manifest.tsv.gz').write_bytes(seed)

        pdir = self.tmp / 'provisional_seeded' / f'{TID:016X}'
        with mock.patch.object(nsp.pg, 'guess', return_value={'modules': ('main', '')}):
            nsp.write_profile(pdir, TID, {'F': F, 'name': 'Some Game', 'survey': 'survey.md', 'version': 'v0', 'display': '1.0.0'})
        nsp.provisional_prep(sys.executable, fake_repo, {}, self.tmp, game.Game(pdir))
        self.assertEqual((pdir / 'pso_manifest.tsv.gz').read_bytes(), seed)
        self.assertFalse((pdir / 'pso_manifest.tsv').exists())

        # Existing non-empty local pso_manifest.tsv is preserved.
        pdir2 = self.tmp / 'provisional_recorded' / f'{TID:016X}'
        with mock.patch.object(nsp.pg, 'guess', return_value={'modules': ('main', '')}):
            nsp.write_profile(pdir2, TID, {'F': F, 'name': 'Some Game', 'survey': 'survey.md', 'version': 'v0', 'display': '1.0.0'})
        (pdir2 / 'pso_manifest.tsv').write_text('# Local\nC\t0000000000000002_b\n')
        nsp.provisional_prep(sys.executable, fake_repo, {}, self.tmp, game.Game(pdir2))
        self.assertFalse((pdir2 / 'pso_manifest.tsv.gz').exists())
        self.assertIn('0000000000000002_b', (pdir2 / 'pso_manifest.tsv').read_text())

    def test_region_stamp_follows_the_rewrite(self):   # a derived build is checked once per rewrite: a new cut checks again, a reused derivation keeps the stamp
        with (self.src / 'game.tsv').open('a') as f: f.write('mem_alias\t0x80000000\n')   # every profile has one (the host is built with it)
        self.derive(); patched = self.tmp / 'work/patched_v65536'
        logs = self.tmp / 'logs'; logs.mkdir()
        aoc = self.tmp / 'aoc'
        def boot(host, patched_dir, henv, *args):
            self.assertNotIn('DM_ALIAS_SIZE', henv)
            self.assertEqual(henv.get('DM_KEEP_ALIAS_CUTS'), '1')
            self.assertEqual(henv.get('DM_AOC_DIR'), str(aoc))
            (logs / 'region_check.log').write_text('>>> nnMain\n'); (logs / 'regions.tsv').write_text('# table\n'); return 0
        def check(key):
            patched.with_name(patched.name + '.key').parent.mkdir(parents=True, exist_ok=True); patched.with_name(patched.name + '.key').write_text(key + '\n')
            with mock.patch.object(nsp, 'build_mac_host'), mock.patch.object(nsp, 'boot_mac', side_effect=boot):
                return nsp.region_check(REPO, self.ex, patched, self.tmp / 'work', {'DM_ALIAS_SIZE': '0x118000000'}, logs, game.Game(self.pdir), aoc=aoc)
        g = check('a' * 64)
        self.assertTrue(nsp.region_checked(g, patched))
        self.derive(); self.assertTrue(nsp.region_checked(game.Game(self.pdir), patched))   # the derivation's inputs are unchanged: its stamp stays
        patched.with_name(patched.name + '.key').write_text('b' * 64 + '\n')
        self.assertFalse(nsp.region_checked(game.Game(self.pdir), patched))
        g = check('b' * 64)
        stamps = [l for l in g.table('game.tsv').read_text().splitlines() if l.startswith('# address regions: ')]
        self.assertEqual(len(stamps), 1); self.assertTrue(stamps[0].endswith(f'(rewrite {"b" * 12})'))
        self.assertNotIn('\n\n\n', g.table('game.tsv').read_text())

    def test_a_mac_only_stamp_does_not_answer_for_an_ipa(self):   # issue #2860: the Mac-only pack ends ok, early exits report why, and the next build with an IPA still boots the game and reports the regions in red
        with (self.src / 'game.tsv').open('a') as f: f.write('mem_alias\t0x20000000\n')
        self.derive(); patched = self.tmp / 'work/patched_v65536'; key = patched.with_name(patched.name + '.key')
        key.parent.mkdir(parents=True); key.write_text('a' * 64 + '\n')
        logs = self.tmp / 'logs'; logs.mkdir()
        table = ['# alias region 0x1000000000; offset\tsize\twho\tmapped\tfirst opened\tend\tvia\n' + f'{0x7000000:#x}\t{37 << 30:#x}\tmain+0x185a8e0\t{0x14800000:#x}\t0\t{0x920000000:#x}\t0\n']
        boots = []
        exits: list[int | None] = [None]   # boot_mac: None, still running when the window ended; otherwise the exit code
        log_text = ['>>> nnMain\n']
        def boot(*args): boots.append(1); (logs / 'region_check.log').write_text(log_text[0]); (logs / 'regions.tsv').write_text(table[0]); return exits[0]
        def check(mac_only):   # main's rule: the check runs unless this build's stamp is there. (what it said, whether the step ended ok), None when it did not run
            g = game.Game(self.pdir)
            if nsp.region_checked(g, patched, mac_only): return None
            said, end = [], mock.Mock()
            with mock.patch.object(nsp, 'build_mac_host'), mock.patch.object(nsp, 'boot_mac', side_effect=boot), mock.patch.object(nsp, 'say', said.append), mock.patch.object(nsp.PROG, 'end', end):
                nsp.region_check(REPO, self.ex, patched, self.tmp / 'work', {}, logs, g, mac_only)
            return said, end.call_args.kwargs['ok']
        def ran(mac_only):   # a check that must run
            result = check(mac_only); self.assertIsNotNone(result); assert result is not None
            return result
        def stamp(): return next(l for l in (self.pdir / 'game.tsv').read_text().splitlines() if l.startswith('# address regions: '))
        def clear_stamp(): (self.pdir / 'game.tsv').write_text(''.join(l for l in (self.pdir / 'game.tsv').read_text().splitlines(True) if not l.startswith('# address regions: ')))

        # Early exit or timeout during the check: a refused request leaves no row, so Mac-only stays red with the explicit stop reason and a Mac-only stamp
        for rc, text, why in ((1, '>>> nnMain\n', 'the host stopped before the end of the check window (exit 1)'),
                              (1, '', 'the host stopped before nnMain (exit 1)'),
                              (None, '', 'the host never reached nnMain within the time limit')):
            with self.subTest(rc=rc, nnmain=bool(text)):
                clear_stamp(); exits[0] = rc; log_text[0] = text
                said, ok = ran(True)
                self.assertFalse(ok)
                self.assertTrue(any(m.startswith('[RED] address regions:') and why in m for m in said), said)
                self.assertFalse(any('fixed offsets' in m for m in said), said)
                self.assertTrue(stamp().endswith(f'(rewrite {"a" * 12}, Mac only)'))

        clear_stamp(); boots.clear(); exits[0] = None; log_text[0] = '>>> nnMain\n'
        said, ok = ran(True)   # a Mac app that ran through its window: no failure, and no red line
        self.assertTrue(ok); self.assertFalse([m for m in said if '[RED]' in m])
        self.assertTrue(any("within this Mac-only build's 64.00 GB alias region" in m for m in said), said)
        self.assertTrue(stamp().endswith(f'(rewrite {"a" * 12}, Mac only)'))
        self.assertIsNone(check(True)); self.assertEqual(len(boots), 1)   # the next Mac-only build skips it
        said, ok = ran(False)   # the same rewrite with an IPA: boots again and is red, as before
        self.assertEqual(len(boots), 2); self.assertFalse(ok)
        self.assertTrue(any(m.startswith('[RED] address regions:') and 'the iPhone layout' in m for m in said), said)
        self.assertFalse(any('Mac-only' in m for m in said))
        self.assertTrue(stamp().endswith(f'(rewrite {"a" * 12})'))
        self.assertEqual(sum(l.startswith('# address regions: ') for l in (self.pdir / 'game.tsv').read_text().splitlines()), 1)
        self.assertIsNone(check(False)); self.assertIsNone(check(True)); self.assertEqual(len(boots), 2)   # its verdict answers for either build

        key.write_text('b' * 64 + '\n'); table[0] = table[0].split('\n')[0] + '\n0x4000000\t0x1000000\tmain+0x10\t0\t-\t-\t0\n'   # a new rewrite whose regions fit the iPhone too
        said, ok = ran(True)
        self.assertTrue(ok); self.assertTrue(stamp().endswith(f'(rewrite {"b" * 12})'))   # verdict holds for an iPhone too
        self.assertIsNone(check(False)); self.assertEqual(len(boots), 3)

    def test_main_tells_the_region_check_the_builds_target(self):   # the stamp and the verdict above depend on it
        text = (Path(REPO) / 'scripts/build_ipa_from_nsp.py').read_text()
        self.assertIn('not region_checked(g, patched, mac)', text); self.assertIn('g = region_check(repo, game, patched, work, env, logs, g, mac, aoc=aoc)', text)

    def test_region_check_sets_stdalloc_cap(self):   # set when the regions need it, worked out again by a later check, never over a value set by hand
        with (self.src / 'game.tsv').open('a') as f: f.write('mem_alias\t0x118000000\n')
        self.derive(); patched = self.tmp / 'work/patched_v65536'; key = patched.with_name(patched.name + '.key')
        key.parent.mkdir(parents=True); key.write_text('a' * 64 + '\n')
        logs = self.tmp / 'logs'; logs.mkdir()
        def boot(*args): (logs / 'region_check.log').write_text('>>> nnMain\n'); (logs / 'regions.tsv').write_text('0x4000000\t0xa00000000\tmain+0x10\t0\t-\t-\t0\n'); return 0
        def check(need):
            with mock.patch.object(nsp, 'build_mac_host'), mock.patch.object(nsp, 'boot_mac', side_effect=boot), \
                 mock.patch.object(nsp.pg, 'stdalloc_cap_needed', return_value=need) if not isinstance(need, Exception) else mock.patch.object(nsp.pg, 'stdalloc_cap_needed', side_effect=need):
                return nsp.region_check(REPO, self.ex, patched, self.tmp / 'work', {}, logs, game.Game(self.pdir))
        g = check(0xa4000000)
        self.assertEqual(g.get('stdalloc_cap'), '0xa4000000'); self.assertTrue(nsp.checked_cap(g))
        self.derive(); self.assertEqual(game.Game(self.pdir).get('stdalloc_cap'), '0xa4000000')   # a reused derivation keeps it
        g = check(0xa2000000); self.assertEqual(g.get('stdalloc_cap'), '0xa2000000')
        self.assertEqual(sum(l.startswith('stdalloc_cap\t') for l in g.table('game.tsv').read_text().splitlines()), 1)
        g = check(None); self.assertFalse(g.values('stdalloc_cap'))   # no longer needed: the value it set goes
        g = nsp.set_keys(g, {'stdalloc_cap': ('0xa0000000', 'by hand')}, 'Memory')
        g = check(AssertionError('a value set by hand is checked, not worked out again'))
        self.assertEqual(g.get('stdalloc_cap'), '0xa0000000')

    def test_the_heap_checks_stdalloc_cap_survives_the_region_check(self):   # issue #2830: the heap check limits StandardAllocator's region, not the pool the game reads as its memory
        with (self.src / 'game.tsv').open('a') as f: f.write('mem_alias\t0x118000000\nmem_reserve\t0x140000000\nmem_stack\t0x10000000\napp_pool\t0xCD500000\nsys_resource\t0x3000000\n')
        self.derive(); patched = self.tmp / 'work/patched_v65536'; key = patched.with_name(patched.name + '.key')
        key.parent.mkdir(parents=True); key.write_text('a' * 64 + '\n')
        g = self.check_boot('heap', '>>> nnMain\n[dm] [mem] alias region mapped up to +4.26 GB (alias region 4.38 GB)\n')
        self.assertEqual((g.get('stdalloc_cap'), g.get('app_pool')), ('0x40000000', '0xCD500000'))
        self.assertFalse(nsp.checked_cap(g))   # the region check checks it as a value set by hand rather than working it out again (and taking it out)
        logs = self.tmp / 'logs'
        def boot(*args): (logs / 'region_check.log').write_text('>>> nnMain\n'); (logs / 'regions.tsv').write_text('0x4000000\t0x40000000\tmain+0x10\t0\t-\t-\t0\n'); return 0
        with mock.patch.object(nsp, 'build_mac_host'), mock.patch.object(nsp, 'boot_mac', side_effect=boot), \
             mock.patch.object(nsp.pg, 'stdalloc_cap_needed', side_effect=AssertionError('a value the heap check set is checked, not worked out again')):
            g = nsp.region_check(REPO, self.ex, patched, self.tmp / 'work', {}, logs, game.Game(self.pdir))
        self.assertEqual(g.get('stdalloc_cap'), '0x40000000')

    def test_region_check_reads_unreal_region_site_from_fixups(self):
        with (self.src / 'game.tsv').open('a') as f: f.write('mem_alias\t0xC8000000\n')
        self.derive(); patched = self.tmp / 'work/patched_v65536'; key = patched.with_name(patched.name + '.key')
        patched.mkdir(parents=True); key.write_text('a' * 64 + '\n')
        (patched / 'main.fixups.tsv').write_text('# PATCH_OFF\t0x1000\n# UE_REGION_RET\t0x14394\n# BUILD_ID\t' + 'a' * 32 + '\n')
        logs = self.tmp / 'logs'; logs.mkdir()
        row = ['# alias region 0x1000000000; offset\tsize\twho\tmapped\tfirst opened\tend\tvia\n'
               '0x4000000\t0xf80000000\tmain+0x14394\t0xfe0f000\t0\t0x565c4000\t0\n']
        def boot(*args): (logs / 'region_check.log').write_text('>>> nnMain\n'); (logs / 'regions.tsv').write_text(row[0]); return 0
        def run():
            said, ok = [], []
            with mock.patch.object(nsp, 'build_mac_host'), mock.patch.object(nsp, 'boot_mac', side_effect=boot), \
                 mock.patch.object(nsp, 'say', side_effect=said.append), mock.patch.object(nsp.PROG, 'end', side_effect=lambda *a, **kw: ok.append(kw.get('ok', True))):
                nsp.region_check(REPO, self.ex, patched, self.tmp / 'work', {}, logs, game.Game(self.pdir))
            return said, ok[-1]
        said, ok = run()
        self.assertTrue(ok, said)
        self.assertFalse(any(m.startswith('[RED]') for m in said), said)
        self.assertTrue(any("only by Unreal's engine region, which the host makes fit" in m for m in said), said)

        # opened past the 2.81 GB the host gives it on the 3.12 GB alias region: stays red
        row[0] = ('# alias region 0x1000000000; offset\tsize\twho\tmapped\tfirst opened\tend\tvia\n'
                  '0x4000000\t0xf80000000\tmain+0x14394\t0xfe0f000\t0\t0xc0000000\t0\n')
        said, ok = run()
        self.assertFalse(ok, said)
        self.assertTrue(any(m.startswith('[RED]') and 'more than the 2.81 GB the host gives it' in m for m in said), said)

        # without UE_REGION_RET in main.fixups.tsv, the 62 GB request stays red
        (patched / 'main.fixups.tsv').write_text('# PATCH_OFF\t0x1000\n# BUILD_ID\t' + 'a' * 32 + '\n')
        row[0] = ('# alias region 0x1000000000; offset\tsize\twho\tmapped\tfirst opened\tend\tvia\n'
                  '0x4000000\t0xf80000000\tmain+0x14394\t0xfe0f000\t0\t0x565c4000\t0\n')
        said, ok = run()
        self.assertFalse(ok, said)
        self.assertTrue(any(m.startswith('[RED]') and 'takes 62.00 GB' in m for m in said), said)

    def test_provisional_run_invalidates_derivation(self):
        self.derive()
        key = nsp.derived_key(self.pdir)
        self.assertTrue(key.is_file())
        nsp.set_keys(game.Game(self.pdir), {'mem_alias': ('0x80000000', '')}, 'Heap check')
        keys = self.tmp / 'prod.keys'; keys.write_text('test')
        fam = {'base': self.tmp / 'base.nsp', 'updates': [], 'dlc': []}
        args = nsp.parse_args([str(self.tmp), '-k', str(keys), '--platform', 'mac', '--provisional', '--profile-out', str(self.pdir.parent)])
        with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'apple_silicon', return_value=True), \
             mock.patch.object(nsp, '_importable', return_value=True), mock.patch.object(nsp.shutil, 'which', return_value='/dotnet'), \
             mock.patch.object(nsp, 'scan_nsps', return_value=(TID, fam)), \
             mock.patch.object(nsp, 'nsp_versions', side_effect=RuntimeError('profile selected')):
            with self.assertRaisesRegex(RuntimeError, 'profile selected'): nsp.main(args)
        self.assertFalse(key.exists())
        self.derive()
        self.assertFalse(game.Game(self.pdir).values('mem_alias'))


class ProvisionalModules(Base):
    """provisional_modules: the subsdks the NROs import from go into modules, and the build row of this ExeFS's main names every module of modules the ExeFS has, which the host loads
    (game.py build_modules). Mario Golf: Super Rush's movie module went into modules alone and stayed unloaded (PR #2215)"""
    SUB = 'ee' * 16

    def setUp(self):
        super().setUp()
        self.ex = self.tmp / 'extract/v0/ExeFS'; nso(self.ex / 'main', BID); nso(self.ex / 'sdk', BID2); nso(self.ex / 'subsdk0', self.SUB)
        self.add = {}
        cm = mock.patch.object(nsp.pg, 'nro_modules', lambda exefs, nros, modules: {m: k for m, k in self.add.items() if m not in modules})
        cm.__enter__(); self.addCleanup(cm.__exit__, None, None, None)

    def profile(self, modules, *rows):
        (self.src / 'game.tsv').write_text('\n'.join([f'title_id\t{TID:016X}', 'name\tTest Game', f'modules\t{modules}', *rows]) + '\n')
        return game.Game(self.src)

    def test_a_module_the_nros_import_from_goes_into_modules_and_the_row(self):
        self.add = {'subsdk0': 'NintendoSDK_movie'}
        g = nsp.provisional_modules(self.profile('main sdk', f'build\tv0\t4.0.0\tmain={BID}\tsdk={BID2}'), self.ex, {'a.nro': 'x'})
        self.assertEqual(g.words('modules'), ['main', 'subsdk0', 'sdk'])
        self.assertEqual(g.build_modules()[BID], ['main', 'subsdk0', 'sdk'])
        self.assertEqual(g.builds()['v0']['subsdk0'], self.SUB)

    def test_a_profile_written_before_gets_its_row_completed(self):   # modules already lists subsdk0, the row does not: nothing is added, the row is repaired
        g = nsp.provisional_modules(self.profile('main subsdk0 sdk', f'build\tv0\t4.0.0\tmain={BID}\tsdk={BID2}'), self.ex, {'a.nro': 'x'})
        self.assertEqual(g.build_modules()[BID], ['main', 'subsdk0', 'sdk'])
        g = nsp.provisional_modules(self.profile('main subsdk0 sdk', f'build\tv0\t4.0.0\tmain={BID}\tsdk={BID2}'), self.ex, {})   # also with no NROs
        self.assertEqual(g.build_modules()[BID], ['main', 'subsdk0', 'sdk'])

    def test_another_versions_row_is_left_as_it_is(self):   # a provisional profile is reused for the versions packed from its folder
        other = f'build\tv65536\t4.1.0\tmain={"77" * 16}\tsdk={BID2}'
        self.add = {'subsdk0': 'NintendoSDK_movie'}
        g = nsp.provisional_modules(self.profile('main sdk', other, f'build\tv0\t4.0.0\tmain={BID}\tsdk={BID2}'), self.ex, {'a.nro': 'x'})
        self.assertNotIn('subsdk0', g.builds()['v65536'])
        self.assertEqual(g.builds()['v0']['subsdk0'], self.SUB)

    def test_a_complete_profile_is_not_written(self):   # subsdk0 is in the ExeFS but not in modules: it stays out, and the file is not touched
        self.profile('main sdk', f'build\tv0\t4.0.0\tmain={BID}\tsdk={BID2}'); p = self.src / 'game.tsv'
        os.utime(p, ns=(10**18, 10**18))
        g = nsp.provisional_modules(game.Game(self.src), self.ex, {'a.nro': 'x'})
        self.assertEqual(p.stat().st_mtime_ns, 10**18)
        self.assertEqual(g.build_modules()[BID], ['main', 'sdk'])


class DlcOnlyShaders(Base):
    def test_only_dlc_rows_and_facts_can_change(self):
        tables = self.tmp / 'new-tables'; tables.mkdir()
        base = 'pkg.bin\t8\tcompute\tbase\t/base.shader\n'
        dlc = 'pkg.bin\t0\tvertex\tdlc\t/aoc/5/new.shader\n'
        old_facts = 'base\t{"local":[8,1,1]}\ndlc\t{"other":1}\n'
        self.src.joinpath('shader_map.tsv').write_text(base + dlc)
        self.src.joinpath('shader_facts.tsv').write_text(old_facts)
        g = game.Game(self.src)
        cases = [
            ('removed DLC and reindexed base', base.replace('\t8\t', '\t0\t'), 'base\t{"local":[8,1,1]}\n', True),
            ('added DLC', base + dlc + 'pkg.bin\t9\tpixel\tnew-dlc\t/aoc/7/new.shader\n', old_facts, True),
            ('added mod', base + dlc + 'pkg.bin\t9\tpixel\tnew-mod\t/mods/new.shader\n', old_facts, True),
            ('shaderless DLC', base + dlc, old_facts, False),
            ('changed base key', base.replace('\tbase\t', '\tother\t'), old_facts, False),
            ('changed base source', base.replace('/base.shader', '/different.shader'), old_facts, False),
            ('changed base facts', base, old_facts.replace('[8,1,1]', '[4,1,1]'), False),
            ('no DLC difference', base + dlc, old_facts.replace('[8,1,1]', '[4,1,1]'), False),
            ('invalid map', 'not a shader map\n', old_facts, False),
        ]
        for name, shader_map, facts, want in cases:
            with self.subTest(name=name):
                tables.joinpath('shader_map.tsv').write_text(shader_map)
                tables.joinpath('shader_facts.tsv').write_text(facts)
                self.assertEqual(nsp.optional_shader_change(g, tables), want)

    def test_a_shader_the_dlc_shares_with_the_game(self):   # issue #2439: the split gives a shared shader the game's row (merge_keys), so both directions are DLC-only changes
        tables = self.tmp / 'new-tables'; tables.mkdir()
        game_rows = 'vs_sdf.bin\t0\tvertex\tbase\t/re_chunk_000.pak#1#SDF#var0\nvs_sdf.bin\t1\tvertex\tshared\t/re_chunk_000.pak#1#SDF#var619\n'
        dlc_rows = 'vs_other.bin\t0\tvertex\tdlc\t/aoc/1/re_dlc_000.pak#2#SDF#var1\n'
        facts = 'base\t{}\n'
        for name, profile, split, want in (
            ('registered with the DLC, packed without it', game_rows + dlc_rows, game_rows, True),
            ('registered without the DLC, packed with it', game_rows, game_rows + dlc_rows, True),
            ('registered under the old crediting (the shared shader as the DLC\'s), packed without it',   # such a profile is split again, not accepted
             game_rows.splitlines(True)[0] + dlc_rows + 'vs_other.bin\t1\tvertex\tshared\t/aoc/1/re_dlc_000.pak#2#SDF#var619\n', game_rows, False)):
            with self.subTest(name=name):
                self.src.joinpath('shader_map.tsv').write_text(profile); self.src.joinpath('shader_facts.tsv').write_text(facts)
                tables.joinpath('shader_map.tsv').write_text(split); tables.joinpath('shader_facts.tsv').write_text(facts)
                self.assertEqual(nsp.optional_shader_change(game.Game(self.src), tables), want)

    def test_play_pair_can_change_with_the_same_shader_map(self):
        tables = self.tmp / 'new-tables'; tables.mkdir()
        base = 'vs_other.bin\t0\tvertex\tbase\t/base.shader\nps_other.bin\t0\tpixel\tknown\t/known.shader\n'
        captured = 'vs_other.bin\t1\tvertex\tplayed\t/glslc_play/capture.glslc#GLSLC@0x0\n'
        for d in (self.src, tables):
            (d / 'shader_map.tsv').write_text(base + captured)
            (d / 'shader_facts.tsv').write_text('')
        (self.src / 'shader_pairs.tsv').write_text('')
        (tables / 'shader_pairs.tsv').write_text('played\tknown\n')
        g = game.Game(self.src)
        self.assertTrue(nsp.optional_shader_change(g, tables))
        (tables / 'shader_pairs.tsv').write_text('base\tknown\n')
        self.assertFalse(nsp.optional_shader_change(g, tables))
        (tables / 'shader_map.tsv').write_text(base)
        self.assertTrue(nsp.optional_shader_change(g, tables))

    def test_partial_build_includes_new_gameplay_captures(self):
        known, captured, modded = 'a' * 16, 'b' * 16, 'c' * 16
        (self.src / 'shader_map.tsv').write_text(f'vs_other.bin\t0\tvertex\t{known}\t/base.shader\n'
                                                f'ps_other.bin\t0\tpixel\t{captured}\t/glslc_play/capture.glslc#GLSLC@0x0\n'
                                                f'ps_other.bin\t1\tpixel\t{modded}\t/mods/mod.bin#GLSLC@0x0\n')
        (self.src / 'shader_seen.tsv').write_text(f'{known}\n')
        self.assertEqual(nsp.seen_keys(game.Game(self.src), self.tmp / 'shader', []), [known, captured, modded])

    def test_mod_pair_can_change_with_the_same_shader_map(self):
        tables = self.tmp / 'new-tables'; tables.mkdir()
        base = 'vs_other.bin\t0\tvertex\tbase\t/base.shader\nps_other.bin\t0\tpixel\tknown\t/known.shader\n'
        modded = 'vs_other.bin\t1\tvertex\tmodded\t/mods/mod.bin#BNSH@0x0#var0\n'
        for d in (self.src, tables):
            (d / 'shader_map.tsv').write_text(base + modded)
            (d / 'shader_facts.tsv').write_text('')
        (self.src / 'shader_pairs.tsv').write_text('')
        (tables / 'shader_pairs.tsv').write_text('modded\tknown\n')
        g = game.Game(self.src)
        self.assertTrue(nsp.optional_shader_change(g, tables))
        (tables / 'shader_pairs.tsv').write_text('base\tknown\n')
        self.assertFalse(nsp.optional_shader_change(g, tables))


class ComputeReaderAdditions(Base):
    V, P, C = 'a' * 16, 'b' * 16, 'c' * 16
    SOURCE = '/payload#Skinning#run.0'

    def setUp(self):
        super().setUp()
        self.tables = self.tmp / 'new-tables'; self.tables.mkdir()
        self.old = {'shader_map.tsv': f'vs_data.bin\t0\tvertex\t{self.V}\t/original-vs\nps_data.bin\t0\tpixel\t{self.P}\t/original-ps\n',
                    'shader_facts.tsv': f'{self.V}\t{{"manual":1}}\n', 'shader_pairs.tsv': f'{self.V}\t{self.P}\n',
                    'pso_pairs.tsv': '# no supplemental pairs\n'}
        self.new = dict(self.old)
        self.new['shader_map.tsv'] += f'cs_data.bin\t0\tcompute\t{self.C}\t{self.SOURCE}\n'
        self.new['shader_facts.tsv'] += f'{self.C}\t{{"local":[8,1,1],"shared":0}}\n'
        self.log = 'unity compute source: ' + json.dumps([self.C, self.SOURCE]) + '\n'
        for n, text in self.old.items(): (self.src / n).write_text(text)

    def check(self, tables=None, log=None):
        for n, text in (self.new if tables is None else tables).items(): (self.tables / n).write_text(text)
        return nsp.compute_reader_additions(game.Game(self.src), self.tables, self.log if log is None else log)

    def test_only_new_reader_proven_compute_kernels_qualify(self):
        self.assertTrue(self.check())
        changed = dict(self.new, **{'shader_map.tsv': self.new['shader_map.tsv'].replace('\t0\tvertex', '\t9\tvertex')})
        self.assertTrue(self.check(changed))  # Existing package indices may move; their identities cannot.
        changed['pso_pairs.tsv'] = f'{self.V}\t{self.P}\n'
        self.assertTrue(self.check(changed))  # Supplemental pass covers may be added beside the compute reader.
        for what, tables, log in (
            ('no additions', self.old, self.log),
            ('no reader evidence', self.new, ''),
            ('different source evidence', self.new, self.log.replace(self.SOURCE, '/other')),
            ('malformed evidence', self.new, 'unity compute source: broken\n'),
            ('wrong evidence type', self.new, 'unity compute source: {"key":"source"}\n'),
            ('graphics addition', dict(self.new, **{'shader_map.tsv': self.new['shader_map.tsv'].replace('\tcompute\t', '\tvertex\t')}), self.log),
            ('missing new facts', dict(self.new, **{'shader_facts.tsv': self.old['shader_facts.tsv']}), self.log),
            ('extra facts', dict(self.new, **{'shader_facts.tsv': self.new['shader_facts.tsv'] + 'other\t{}\n'}), self.log),
        ):
            with self.subTest(what=what): self.assertFalse(self.check(tables, log))

    def test_original_shaders_facts_and_pairs_cannot_change(self):
        for what, name, text in (
            ('removed shader', 'shader_map.tsv', self.new['shader_map.tsv'].split('\n', 1)[1]),
            ('changed key', 'shader_map.tsv', self.new['shader_map.tsv'].replace(self.V, 'd' * 16)),
            ('changed source', 'shader_map.tsv', self.new['shader_map.tsv'].replace('/original-vs', '/other')),
            ('changed package', 'shader_map.tsv', self.new['shader_map.tsv'].replace('vs_data.bin', 'vs_other.bin')),
            ('changed stage', 'shader_map.tsv', self.new['shader_map.tsv'].replace('\tvertex\t', '\tpixel\t')),
            ('duplicate key', 'shader_map.tsv', self.new['shader_map.tsv'] + self.old['shader_map.tsv']),
            ('changed fact', 'shader_facts.tsv', self.new['shader_facts.tsv'].replace('"manual":1', '"manual":2')),
            ('removed fact', 'shader_facts.tsv', self.new['shader_facts.tsv'].split('\n', 1)[1]),
            ('removed evidence pair', 'shader_pairs.tsv', '# none\n'),
            ('changed evidence pair', 'shader_pairs.tsv', f'{self.P}\t{self.V}\n'),
            ('compute in supplemental pair', 'pso_pairs.tsv', f'{self.V}\t{self.C}\n'),
        ):
            with self.subTest(what=what): self.assertFalse(self.check(dict(self.new, **{name: text})))
        (self.src / 'pso_pairs.tsv').write_text(f'{self.V}\t{self.P}\n')
        self.assertFalse(self.check())
        self.assertTrue(self.check(dict(self.new, **{'pso_pairs.tsv': f'{self.V}\t{self.P}\n'})))

    def test_registered_geometry_pairs_cannot_disappear(self):   # geo_pairs.tsv: a lost pair would lose its mesh library
        G = 'e' * 16
        (self.src / 'geo_pairs.tsv').write_text(f'{self.V}\t{G}\n')
        self.assertFalse(self.check(dict(self.new, **{'geo_pairs.tsv': '# none\n'})))
        self.assertTrue(self.check(dict(self.new, **{'geo_pairs.tsv': f'{self.V}\t{G}\n'})))


class SplitShaders(Base):
    NAMES = ('shader_map.tsv', 'shader_facts.tsv', 'shader_pairs.tsv', 'pso_pairs.tsv')

    def setUp(self):
        super().setUp()
        self.repo = self.tmp / 'repo'
        for f in ('dm/gfx/tools/shader_split.py', 'dm/gfx/tools/dmsh_chain.lock', 'dm/games/game.py', 'dm/ios/tools/ios_metal.py'):
            p = self.repo / f; p.parent.mkdir(parents=True, exist_ok=True); p.write_text('v1')
        self.pkg, self.modules, self.logs = self.tmp / 'work/shader/pkg', self.tmp / 'patched', self.tmp / 'logs'; self.logs.mkdir()
        self.splits, self.rows, self.log = 0, 'derived', 'shaders: 3 (3 vertex)\n'
        self.mod_scans, self.mod_digest, self.mods_readable, self.mod_unread = 0, '', True, 0
        self.last_mod_env = {}
        cm = mock.patch.object(nsp, 'run', self.split); cm.__enter__(); self.addCleanup(cm.__exit__, None, None, None)

    def scan_mods(self, cmd, log, env=None):
        self.mod_scans += 1; self.last_mod_env = dict(env or {})
        dig = f'; digest: {self.mod_digest}' if self.mod_digest else ''
        Path(log).write_text(f'mod shaders: {1 if self.mod_digest else 0}; deferred: 0; unread: {self.mod_unread}{dig}\n')
        return int(not self.mods_readable)

    def split(self, cmd, log, env=None, cwd=None, on_line=None, fatal=True):   # shader_split.py: the package and the four tables, deterministic for the same rows
        if '--check-mods' in cmd: return self.scan_mods(cmd, log, env)
        self.splits += 1; self.last_cmd = list(cmd)
        args = list(cmd)
        if '--mods' in args: at = args.index('--mods'); del args[at:at + 2]
        out = Path(args[5]); out.mkdir(parents=True); (out / 'main.bin').write_bytes(self.rows.encode())
        for n, t in zip(self.NAMES, args[6:]): Path(t).write_text(self.table(n))
        Path(args[8]).with_name('geo_pairs.tsv').write_text(self.table('geo_pairs.tsv'))   # written beside shader_pairs.tsv
        Path(log).write_text(self.log)

    def table(self, n):   # tests that set their own tables need not name geo_pairs.tsv
        if hasattr(self, 'tables'): return self.tables[n] if n != 'geo_pairs.tsv' else self.tables.get(n, '# none\n')
        return f'# split header\n{n}\t{self.rows}\n'

    def go(self, g, own=True, oodle=None, dlc_roms=(), derive_dlc=None, derive_compute=None, env=None, glslc_play=(), mods=()):
        return nsp.split_shaders(sys.executable, self.repo, [self.ex / 'RomFS'], [self.ex / 'ExeFS/main'], self.pkg, env or {}, self.logs, g, own, oodle, dlc_roms, derive_dlc, derive_compute, glslc_play, mods=mods, modules=self.modules)

    def compute_addition(self):
        self.tables = {'shader_map.tsv': 'vs_data.bin\t0\tvertex\tbase\t/original\ncs_data.bin\t0\tcompute\tadded\t/assets#Compute#run.0\n',
                       'shader_facts.tsv': 'added\t{"local":[8,1,1],"shared":0}\n', 'shader_pairs.tsv': '# no pairs\n', 'pso_pairs.tsv': '# none\n'}
        old = dict(self.tables, **{'shader_map.tsv': self.tables['shader_map.tsv'].split('\n', 1)[0] + '\n', 'shader_facts.tsv': '# none\n'})
        for n, text in old.items(): (self.src / n).write_text(text)
        self.log = 'unity compute source: ' + json.dumps(['added', '/assets#Compute#run.0']) + '\nshaders: 2 (1 vertex, 1 compute)\n'
        return old

    def test_compute_reader_derivation_preserves_profile_and_reuses_only_verified_inputs(self):
        old = self.compute_addition(); g = game.Game(self.src)
        patch = self.src / 'patches.py'; patch.write_text(f'CUTS = {{"{BID}": []}}\n')
        def derive():
            nsp.derive_profile(g, self.pdir, 'v65536', self.ex, ['main'], shader_only=True)
            return game.Game(self.pdir)
        promote, dlc = mock.Mock(side_effect=derive), mock.Mock()
        first = self.go(g, own=False, derive_dlc=dlc, derive_compute=promote)
        self.assertEqual((self.splits, promote.call_count), (1, 1)); dlc.assert_not_called()
        self.assertTrue(self.pkg.with_name('pkg.compute.key').is_file())
        self.assertFalse(self.pkg.with_name('pkg.dlc.key').exists())
        derived = game.Game(self.pdir)
        self.assertEqual(derived.rows, g.rows)
        self.assertFalse((self.pdir / 'patches.py').exists())
        self.assertFalse((self.pdir / 'patches.py').is_symlink())
        for n in self.NAMES:
            self.assertEqual(g.table(n).read_text(), old[n])
            self.assertEqual(derived.table(n).read_text(), self.tables[n])
        self.assertEqual(self.go(g, own=False, derive_compute=promote), first)
        self.assertEqual((self.splits, promote.call_count), (1, 2))
        (self.repo / 'dm/gfx/tools/shader_split.py').write_text('reader_version = 2')
        self.go(g, own=False, derive_compute=promote)
        self.assertEqual((self.splits, promote.call_count), (2, 3))
        verifier = self.tmp / 'comparison-v2.py'; verifier.write_text('changed comparison code')
        with mock.patch.object(nsp, '__file__', str(verifier)):
            self.go(g, own=False, derive_compute=promote)
        self.assertEqual((self.splits, promote.call_count), (3, 4))
        g.table('shader_map.tsv').write_text(old['shader_map.tsv'].replace('/original', '/changed'))
        for _ in range(2):
            with self.assertRaisesRegex(nsp.BuildError, 'differ from game profile'):
                self.go(g, own=False, derive_compute=promote)
        self.assertEqual((self.splits, promote.call_count), (5, 4))  # Stale proof cannot hide changes or failed checks.

    def test_compute_reader_derivation_rejects_missing_evidence_and_does_not_promote_own_profiles(self):
        self.compute_addition(); g = game.Game(self.src); promote = mock.Mock()
        self.log = 'shaders: 2 (1 vertex, 1 compute)\n'
        with self.assertRaisesRegex(nsp.BuildError, 'differ from game profile'):
            self.go(g, own=False, derive_compute=promote)
        promote.assert_not_called()
        own = self.own()
        self.go(own, derive_compute=promote)
        promote.assert_not_called()

    def test_dlc_only_derivation_is_incremental_and_keeps_registered_tables(self):
        base = 'other.bin\t1\tvertex\tbase\t/base.shader\n'
        old = {'shader_map.tsv': 'other.bin\t0\tvertex\tdlc\t/aoc/7/new.shader\n' + base,
               'shader_facts.tsv': 'base\t{"fact":1}\ndlc\t{"fact":2}\n',
               'shader_pairs.tsv': 'base\tdlc\n', 'pso_pairs.tsv': '# none\n'}
        for n in self.NAMES: (self.src / n).write_text(old[n])
        g = game.Game(self.src)
        self.tables = {'shader_map.tsv': base.replace('\t1\t', '\t0\t'), 'shader_facts.tsv': 'base\t{"fact":1}\n',
                       'shader_pairs.tsv': '# none\n', 'pso_pairs.tsv': '# none\n'}
        def derive():
            nsp.derive_profile(g, self.pdir, 'v65536', self.ex, ['main'], shader_only=True)
            return game.Game(self.pdir)
        promote = mock.Mock(side_effect=derive)
        first = self.go(g, own=False, derive_dlc=promote)
        self.assertEqual((self.splits, promote.call_count), (1, 1))
        self.assertEqual(self.go(g, own=False, derive_dlc=promote), first)
        self.assertEqual((self.splits, promote.call_count), (1, 2))   # proof of the strict non-DLC comparison is reused
        self.assertEqual(game.Game(self.pdir).rows, g.rows)
        for n in self.NAMES:
            self.assertEqual(g.table(n).read_text(), old[n])
            self.assertEqual(game.Game(self.pdir).table(n).read_text(), self.tables[n])
        # A new DLC extraction, even of the same file sizes, must perform the strict comparison again.
        dlc = self.tmp / 'aoc/7'; dlc.mkdir(parents=True); asset = dlc / 'shader'; asset.write_bytes(b'bytes')
        self.go(g, own=False, dlc_roms=[dlc], derive_dlc=promote); self.assertEqual(self.splits, 2)
        self.redump(asset)
        self.go(g, own=False, dlc_roms=[dlc], derive_dlc=promote); self.assertEqual(self.splits, 3)
        moved = dlc.with_name('8'); dlc.rename(moved)
        self.go(g, own=False, dlc_roms=[moved], derive_dlc=promote); self.assertEqual(self.splits, 4)   # index changes count even if every file statistic is identical
        verifier = self.tmp / 'comparison-v2.py'; verifier.write_text('changed comparison code')
        with mock.patch.object(nsp, '__file__', str(verifier)):
            self.go(g, own=False, dlc_roms=[moved], derive_dlc=promote); self.assertEqual(self.splits, 5)

    def test_base_shader_mismatch_never_derives_for_dlc(self):
        (self.src / 'shader_map.tsv').write_text('p.bin\t0\tvertex\tbase\t/base\np.bin\t1\tvertex\tdlc\t/aoc/7/shader\n')
        (self.src / 'shader_facts.tsv').write_text('# none\n')
        (self.src / 'shader_pairs.tsv').write_text('# none\n')
        self.tables = {'shader_map.tsv': 'p.bin\t0\tvertex\twrong-base\t/base\n', 'shader_facts.tsv': '# none\n',
                       'shader_pairs.tsv': '# none\n', 'pso_pairs.tsv': '# none\n'}
        promote = mock.Mock()
        with self.assertRaisesRegex(nsp.BuildError, 'differ from game profile'):
            self.go(game.Game(self.src), own=False, derive_dlc=promote)
        promote.assert_not_called()

    def test_a_packed_dlc_image_copied_with_its_times_keeps_the_split(self):
        import romfs_image
        g = self.own()
        src = self.tmp / 'dlc_src'; src.mkdir(); (src / 'shader.bin').write_bytes(b'packed')
        image = self.tmp / 'work/aoc/1.img'; image.parent.mkdir(parents=True)
        romfs_image.pack(src, image)
        self.go(g, dlc_roms=[image]); self.assertEqual(self.splits, 1)
        before = image.stat(); copy = image.with_name('copy.img'); shutil.copy2(image, copy); image.unlink(); copy.rename(image)
        after = image.stat()
        self.assertNotEqual((after.st_ino, after.st_ctime_ns), (before.st_ino, before.st_ctime_ns))
        self.assertEqual((after.st_size, after.st_mtime_ns), (before.st_size, before.st_mtime_ns))
        self.go(g, dlc_roms=[image]); self.assertEqual(self.splits, 1)
        self.redump(image); self.go(g, dlc_roms=[image]); self.assertEqual(self.splits, 2)

    def test_a_split_without_shaders_names_the_unknown_files(self):   # a report of it often holds nothing else (GitHub issue #1088)
        import romfs_image
        self.log = 'shaders: 0 ()\n'
        (self.ex / 'RomFS/a.bin').write_bytes(b'BKHD' + bytes(60)); (self.ex / 'RomFS/a.nro').write_bytes(bytes(64))
        with self.assertRaises(nsp.BuildError) as media_only: self.go(self.own())
        self.assertTrue(str(media_only.exception).endswith('and add a reader'), media_only.exception)   # only media / NRO files: nothing to name
        (self.ex / 'RomFS/b.pak').write_bytes(b'VFS2' + bytes(60))   # an archive the split reads, and found nothing in
        (self.ex / 'RomFS/d.cpk').write_bytes(b'CPK ' + bytes(92))   # a MAGICS container the split also found nothing in
        src = self.tmp / 'dlc_src'; src.mkdir(); (src / 'c.bin').write_bytes(b'DLC1' * 32)
        romfs_image.pack(src, self.tmp / 'dlc.img')
        with self.assertRaises(nsp.BuildError) as unknown: self.go(self.own(), dlc_roms=[self.tmp / 'dlc.img'])
        first, *rest = str(unknown.exception).splitlines()
        self.assertEqual(first, str(media_only.exception))
        self.assertEqual(rest[3:], ['| 1 | 0.1 KB | `/c.bin` | `444c4331 444c4331 444c4331 444c4331` | `DLC1DLC1DLC1DLC1` |',
                                    '| 1 | 0.1 KB | `/d.cpk` | `43504b20 00000000 00000000 00000000` | `CPK ............` |',
                                    '| 1 | 0.1 KB | `/b.pak` | `56465332 00000000 00000000 00000000` | `VFS2............` |'])

    def test_dlc_shaders_are_passed_and_invalidate_the_split(self):
        g = self.own(); self.go(g); self.assertEqual(self.splits, 1)
        dlc = self.tmp / 'work/aoc/7'; dlc.mkdir(parents=True)
        asset = dlc / 'shader.archive'; asset.write_bytes(b'new shader')
        self.go(g, dlc_roms=[dlc]); self.assertEqual(self.splits, 2)
        self.assertEqual(json.loads(self.last_cmd[-1]), [str(dlc)])
        # Extra content has no main: the base RomFS/main pairing remains unchanged.
        self.assertEqual([json.loads(arg) for arg in self.last_cmd[3:5]], [[str(self.ex / 'RomFS')], [str(self.ex / 'ExeFS/main')]])
        self.go(g, dlc_roms=[dlc]); self.assertEqual(self.splits, 2)
        asset.write_bytes(b'updated DLC shader')
        self.go(g, dlc_roms=[dlc]); self.assertEqual(self.splits, 3)
        self.go(g); self.assertEqual(self.splits, 4)   # removing the DLC removes its shaders from the union

    def mod_folder(self):
        folder = self.tmp / 'mod/romfs'; folder.mkdir(parents=True)
        (folder / 'texture').write_bytes(b'texture')
        return folder

    def test_mods_without_shaders_keep_the_split(self):
        g = self.own(); self.go(g); mod = self.mod_folder()
        self.go(g, mods=[mod]); self.go(g, mods=[mod])
        self.assertEqual((self.splits, self.mod_scans), (1, 1))
        (mod / 'texture').write_bytes(b'another texture')
        self.go(g, mods=[mod]); self.assertEqual((self.splits, self.mod_scans), (1, 2))

    def test_only_the_shaders_of_mods_split_again(self):
        g = self.own(); self.go(g); mod = self.mod_folder()
        self.mod_digest = 'a' * 32
        self.go(g, mods=[mod]); self.assertEqual(self.splits, 2)
        self.assertIn('--mods', self.last_cmd)
        (mod / 'texture').write_bytes(b'another texture')
        self.go(g, mods=[mod]); self.assertEqual((self.splits, self.mod_scans), (2, 2))
        self.mod_digest = 'b' * 32
        (mod / 'shader').write_bytes(b'shader')
        self.go(g, mods=[mod]); self.assertEqual((self.splits, self.mod_scans), (3, 3))
        self.go(g); self.assertEqual((self.splits, self.mod_scans), (4, 3))
        self.assertNotIn('--mods', self.last_cmd)

    def test_unreadable_mods_leave_the_game_building(self):
        g = self.own(); self.go(g); mod = self.mod_folder(); self.mods_readable = False
        self.go(g, mods=[mod]); self.go(g, mods=[mod])
        self.assertEqual((self.splits, self.mod_scans), (1, 2))

    def test_gameplay_capture_content_invalidates_the_split(self):
        g = self.own(); self.go(g)
        folder = self.tmp / 'separate gameplay captures'; folder.mkdir()
        capture = folder / ('a' * 16 + '.glslc'); capture.write_bytes(b'first output')
        self.go(g, glslc_play=[folder]); self.assertEqual(self.splits, 2)
        self.assertEqual(json.loads(self.last_cmd[-2]), [])   # no DLC paths before the game-independent capture manifest
        self.go(g, glslc_play=[folder]); self.assertEqual(self.splits, 2)
        capture.write_bytes(b'other output')
        self.go(g, glslc_play=[folder]); self.assertEqual(self.splits, 3)
        self.go(g); self.assertEqual(self.splits, 4)

    def own(self):   # a derived profile with the empty tables, as main makes it
        self.derive(); g = game.Game(self.pdir); nsp.provisional_prep(sys.executable, self.repo, {}, self.logs, g); return g

    def test_own_profile_reuses_and_returns_the_package_key(self):
        g = self.own()
        k1 = self.go(g)
        self.assertEqual((self.splits, k1), (1, nsp.package_key(self.pkg)))
        for n in self.NAMES: self.assertEqual(g.table(n).read_text(), self.table(n))
        k2 = self.go(g)
        self.assertEqual((self.splits, k2), (1, k1))   # the key stored after the tables were written: the second run sees the same inputs

    def test_split_shaders_computes_package_key_once_per_hit_rebuild_or_replacement(self):
        g = self.own()
        calls = 0
        real_pkg_key = nsp.package_key
        def counting_pkg_key(pkg):
            nonlocal calls
            calls += 1
            return real_pkg_key(pkg)
        with mock.patch.object(nsp, 'package_key', side_effect=counting_pkg_key):
            # Fresh split: package_key computed once on the installed output.
            k1 = self.go(g)
            self.assertEqual(calls, 1)
            # Valid reuse hit: package_key computed once.
            k2 = self.go(g)
            self.assertEqual((calls, k2), (2, k1))
            # Replaced/tampered package triggers rebuild: 1 check on stale pkg + 1 on freshly installed output.
            (self.pkg / 'a.bin').write_bytes(b'tampered')
            k3 = self.go(g)
            self.assertEqual((calls, k3), (4, k1))
            # Disabled key (e.g. key=None): no package_key computation and returns None.
            with mock.patch.object(nsp, 'fingerprint', return_value=None):
                self.assertIsNone(self.go(g))
            self.assertEqual(calls, 4)

    def test_translation_and_profile_metadata_changes_keep_extraction(self):
        g = self.own(); before = self.go(g)
        for name in ('dmsh_build.py', 'dmsh_chain.py', 'pso_offline.py', 'unrelated_reader.py'):
            (self.repo / 'dm/gfx/tools' / name).write_text('version = 2\n')
            self.assertEqual(self.go(g), before)
            self.assertEqual(self.splits, 1, name)
        for name in ('README.md', 'bf_want.tsv', 'shader_facts.tsv.notes', 'dmsh_chain.h'):
            g.table(name).write_text('changed\n')
            self.assertEqual(self.go(g), before)
            self.assertEqual(self.splits, 1, name)
        g = nsp.set_keys(g, {'mem_used': ('0x4800000', ''), 'nvn_all_pulling': ('1', '')}, 'Runtime settings')
        self.assertEqual(self.go(g), before)
        self.assertEqual(self.splits, 1)

    def test_transitive_reader_dependency_changes_reextract(self):
        (self.repo / 'dm/gfx/tools/shader_split.py').write_text('import reader\n')
        (self.repo / 'dm/gfx/tools/reader.py').write_text('from reader_bits import FORMAT\n')
        helper = self.repo / 'dm/tools/reader_bits.py'; helper.parent.mkdir(parents=True)
        helper.write_text('FORMAT = 1\n')
        g = self.own(); self.go(g)
        helper.write_text('FORMAT = 2\n')
        self.go(g); self.assertEqual(self.splits, 2)
        helper.unlink()
        self.go(g); self.assertEqual(self.splits, 3)

    def test_extraction_settings_and_auxiliary_modules_reextract(self):
        g = self.own(); self.go(g)
        for i, (key, value) in enumerate((('shader_groups', 'foo=bar'), ('shader_note', 'Other sources'), ('shader_key_skip', '0x770+0x78'), ('modules', 'main sdk')), 2):
            g = nsp.set_keys(g, {key: (value, '')}, 'Extraction setting')
            self.go(g); self.assertEqual(self.splits, i)
        nso(self.ex / 'ExeFS/sdk', BID)
        self.go(g); self.assertEqual(self.splits, 6)
        nso(self.ex / 'ExeFS/sdk', BID2)
        self.go(g); self.assertEqual(self.splits, 7)

    def test_capture_overrides_are_inputs(self):
        g = self.own()
        for setting, suffix in (('DM_GLSLC_CAPTURE', '.glslc'), ('DM_UE_SHADERS', '.ushaderbytecode')):
            with self.subTest(setting=setting):
                capture = self.tmp / setting; capture.mkdir()
                file = capture / ('a' + suffix); file.write_bytes(b'first shader')
                env = {setting: str(capture)}
                self.go(g, env=env); before = self.splits
                file.write_bytes(b'new shader')
                self.go(g, env=env); self.assertEqual(self.splits, before + 1)
                self.go(g, env=env); self.assertEqual(self.splits, before + 1)
                moved = self.tmp / f'{setting}-moved'; shutil.copytree(capture, moved)   # the same files elsewhere: its contents are the input, not its location
                self.go(g, env={setting: str(moved)}); self.assertEqual(self.splits, before + 1)

    def test_missing_or_modified_package_is_not_reused(self):
        g = self.own(); self.go(g)
        output = self.pkg / 'main.bin'
        output.unlink()
        self.go(g); self.assertEqual(self.splits, 2)
        self.assertEqual(output.read_bytes(), b'derived')
        output.write_bytes(b'corrupt')
        self.go(g); self.assertEqual(self.splits, 3)
        self.assertEqual(output.read_bytes(), b'derived')

    def test_redumped_inputs_invalidate_only_own_split(self):
        for n in self.NAMES[:3]: (self.src / n).write_text(self.table(n))
        captures = [self.ex / 'glslc_capture/a.glslc', self.ex / 'ue_shaders/a.ushaderbytecode']
        for p in captures: p.parent.mkdir(); p.write_bytes(b'shader')
        for own in (False, True):
            g = self.own() if own else game.Game(self.src)
            self.go(g, own=own)
            for p in [self.ex / 'RomFS/a.bin', *captures]:
                with self.subTest(own=own, path=p):
                    before = self.splits; self.redump(p); self.go(g, own=own)
                    self.assertEqual(self.splits, before + int(own))
                    self.go(g, own=own); self.assertEqual(self.splits, before + int(own))

    def decoder(self):   # (the host's file, a module, the counted host build)
        host, modules, source = self.tmp / 'dmhost', self.modules, self.repo / nsp.DECODER
        modules.mkdir(); source.parent.mkdir(parents=True); source.write_text('decode v1')
        module = modules / 'main.patched.bin'; module.write_bytes(b'code'); host.write_bytes(b'host')
        return host, module, mock.Mock(return_value={'DM_OODLE_HOST': str(host), 'DM_OODLE_MODULES': str(modules)})

    def test_a_decoded_split_follows_the_decoder_not_the_host(self):   # any commit to the host's 140 files used to compile it and decode every pack again, to the same bytes
        g = self.own(); host, module, oodle = self.decoder()
        self.go(g, oodle=oodle); self.assertEqual((self.splits, oodle.call_count), (1, 1))
        host.write_bytes(b'host of another commit')
        self.go(g, oodle=oodle); self.assertEqual((self.splits, oodle.call_count), (1, 1), 'a reused split needs no host')
        for n, (what, change) in enumerate({'the decoder source': lambda: (self.repo / nsp.DECODER).write_text('decode v2'),
                                            'a rewritten module, same size and times': lambda: self.same_stat(module, b'edit'),
                                            'a new module': lambda: module.with_name('sdk.patched.bin').write_bytes(b'sdk')}.items(), 2):
            with self.subTest(what):
                change(); self.go(g, oodle=oodle); self.assertEqual((self.splits, oodle.call_count), (n, n))
                self.go(g, oodle=oodle); self.assertEqual((self.splits, oodle.call_count), (n, n))

    def test_oodle_split_requires_modules_dir(self):
        g = self.own(); _, _, oodle = self.decoder()
        with self.assertRaises(ValueError):
            nsp.split_shaders(sys.executable, self.repo, [self.ex / 'RomFS'], [self.ex / 'ExeFS/main'], self.pkg, {}, self.logs, g, True, oodle, modules=None)

    def test_mod_scan_builds_oodle_host_lazily_and_rechecks_unread_on_host_change(self):
        g = self.own(); host, _, oodle = self.decoder()
        mod = self.tmp / 'mod'; mod.mkdir(); (mod / 'a.trpfs').write_bytes(b'mod')
        self.mod_unread = 1
        self.go(g, oodle=oodle, mods=[mod])
        self.assertEqual((self.mod_scans, self.splits, oodle.call_count), (1, 1, 1))
        self.assertEqual(self.last_mod_env.get('DM_OODLE_HOST'), str(host))
        # While unread > 0, repeat runs check host bytes and reuse both mod scan and split when the host is unchanged.
        self.go(g, oodle=oodle, mods=[mod])
        self.assertEqual((self.mod_scans, self.splits, oodle.call_count), (1, 1, 2))
        # A fixed host re-runs the mod scan that previously had unread files, clears unread, and then stops building the host on reuse.
        host.write_bytes(b'fixed host'); self.mod_unread = 0; self.mod_digest = 'deadbeef'
        self.go(g, oodle=oodle, mods=[mod])
        self.assertEqual((self.mod_scans, self.splits, oodle.call_count), (2, 2, 3))
        host.write_bytes(b'host of a later commit')
        self.go(g, oodle=oodle, mods=[mod])
        self.assertEqual((self.mod_scans, self.splits, oodle.call_count), (2, 2, 3), 'clean mod scan and split reuse without building the host')

    def same_stat(self, p, data):
        st = p.stat(); self.assertEqual(st.st_size, len(data)); p.write_bytes(data); os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))

    def test_files_left_out_are_read_again_with_another_host(self):   # a host that stops says nothing about the files after it, so a host fix must reach them
        g = self.own(); host, _, oodle = self.decoder(); good = self.log
        self.log = '[RED] 3 file(s) could not be read, their shaders are left out (first: a)\n' + good
        self.go(g, oodle=oodle); self.go(g, oodle=oodle); self.assertEqual(self.splits, 1, 'the same host leaves out the same files')
        host.write_bytes(b'another host, no better')
        self.go(g, oodle=oodle); self.go(g, oodle=oodle); self.assertEqual(self.splits, 2)
        host.write_bytes(b'fixed host'); self.log = good
        self.go(g, oodle=oodle); self.assertEqual(self.splits, 3)
        host.write_bytes(b'host of a later commit'); built = oodle.call_count
        self.go(g, oodle=oodle); self.assertEqual((self.splits, oodle.call_count), (3, built), 'with every file read, the host is no input any more')

    def reading(self, method, key, value):   # a profile loader whose method returns value for key
        read = getattr(game.Game, method)
        return mock.patch.object(game.Game, method, lambda s, k, *a: value if k == key else read(s, k, *a))

    def test_the_profile_loader_counts_by_what_it_returns(self):
        loader = self.repo / nsp.PROFILE_LOADER; loader.parent.mkdir(parents=True, exist_ok=True); loader.write_text('SETTINGS = 1')
        (self.repo / 'dm/gfx/tools/shader_split.py').write_text('import game'); self.assertIn(loader, nsp.shader_split_files(self.repo))
        (self.src / 'game.tsv').write_text((self.src / 'game.tsv').read_text() + 'shader_groups\tab=one\n')
        g = self.own(); self.go(g)
        loader.write_text('SETTINGS = 2'); self.go(g); self.assertEqual(self.splits, 1)
        for method, key, value in (('words', 'modules', ['main', 'not in this ExeFS']), ('pairs', 'shader_groups', [('ab', 'two')])):   # the same game.tsv, read differently
            with self.subTest(key):
                self.go(g); before = self.splits
                with self.reading(method, key, value): self.go(g)
                self.assertEqual(self.splits, before + 1)

    def test_every_profile_read_of_the_split_is_in_its_key(self):   # PROFILE_LOADER is no input, so a key shader_split.py starts to read has to join split_profile_inputs
        asked = set()
        class Asked(game.Game):
            def values(self, key): asked.add(key); return super().values(key)
            def table(self, name): asked.add(name); return super().table(name)
        nsp.split_profile_inputs(Asked(self.src))
        reads = [(n.func.attr, n.args[0].value) for n in ast.walk(ast.parse((REPO / 'dm/gfx/tools/shader_split.py').read_text()))
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name) and n.func.value.id == 'GAME' and isinstance(n.args[0], ast.Constant)]
        self.assertGreaterEqual(len(reads), 5)
        self.assertLessEqual({key for _, key in reads}, asked)

    def test_own_profile_changes_split_again(self):
        changes = {'manual table': lambda g: g.table('shader_facts_manual.tsv').write_text('k\t{"manual": 3}\n'),
                   'main': lambda g: nso(self.ex / 'ExeFS/main', 'ef' * 16),
                   'RomFS': lambda g: (self.ex / 'RomFS/b.bin').write_bytes(b'more'),
                   'tool': lambda g: (self.repo / 'dm/gfx/tools/shader_split.py').write_text('v2')}
        g = self.own(); self.go(g)
        for i, (what, change) in enumerate(changes.items(), 2):
            with self.subTest(what):
                change(g); self.assertEqual(self.go(g), nsp.package_key(self.pkg)); self.assertEqual(self.splits, i)
                self.go(g); self.assertEqual(self.splits, i)

    def test_own_generated_tables_are_checked(self):   # an edited or missing table of the split is never taken as is: the split's output comes back (split again, or restored)
        g = self.own(); self.go(g)
        for n in self.NAMES:
            with self.subTest(edited=n):
                g.table(n).write_text('# edited\nstale\trow\n'); self.go(g)
                self.assertEqual(g.table(n).read_text(), self.table(n))
            with self.subTest(missing=n):
                g.table(n).unlink(); self.go(g)
                self.assertEqual(g.table(n).read_text(), self.table(n))
        runs = self.splits; self.go(g); self.assertEqual(self.splits, runs)

    def test_own_new_output_replaces_tables(self):   # a changed input whose split writes other rows: the profile takes them
        g = self.own(); self.go(g)
        self.rows = 'other'; (self.ex / 'RomFS/b.bin').write_bytes(b'more'); self.go(g)
        self.assertEqual(g.table('shader_map.tsv').read_text(), self.table('shader_map.tsv'))
        self.go(g); self.assertEqual(self.splits, 2)

    def test_unreadable_files_are_reported(self):   # the split leaves out a file no reader reads and goes on: a provisional build says so and packs, a registered profile stops
        self.log = '[RED] 2 file(s) could not be read, their shaders are left out (first: /a.dict: not in the layout)\nshaders: 3 (3 vertex)\n'
        g, said = self.own(), []
        with mock.patch.object(nsp, 'say', said.append): self.go(g)
        self.assertEqual(len([m for m in said if m.startswith('[RED] 2 file(s) could not be read')]), 1)
        self.go(g); self.assertEqual(self.splits, 1)
        self.assertIn('2 file(s) unreadable', nsp.PROG.end.call_args[0][0])   # the reused split still names them
        for n in self.NAMES[:3]: (self.src / n).write_text(self.table(n))
        with self.assertRaisesRegex(nsp.BuildError, r'^2 file\(s\) could not be read'): self.go(game.Game(self.src), own=False)

    def test_allow_damaged_registered_split_still_requires_matching_tables(self):
        self.log = '[RED] 1 file(s) could not be read (first: archive: bad compressed texture)\nshaders: 3 (3 vertex)\n'
        for n in self.NAMES: (self.src / n).write_text(self.table(n))
        g = game.Game(self.src)
        with mock.patch.object(nsp, 'ALLOW_DAMAGED', True):
            self.go(g, own=False)
            self.go(g, own=False)
            self.assertEqual(self.splits, 1)
            self.rows = 'missing shader'; (self.ex / 'RomFS/b.bin').write_bytes(b'changed')
            with self.assertRaisesRegex(nsp.BuildError, 'differ from game profile'):
                self.go(g, own=False)
        with self.assertRaisesRegex(nsp.BuildError, r'^1 file\(s\) could not be read'):
            self.go(g, own=False)

    def test_mode_is_in_the_key(self):   # the same files split as an own profile, then checked against them as a registered one
        g = self.own(); self.go(g)
        self.assertEqual(self.go(g, own=False), nsp.package_key(self.pkg)); self.assertEqual(self.splits, 2)
        self.go(g, own=False); self.assertEqual(self.splits, 2)
        self.go(g); self.assertEqual(self.splits, 3)

    def test_registered_tables_are_compared(self):
        for n in self.NAMES[:3]: (self.src / n).write_text(f'# older header\n{n}\t{self.rows}\n')
        g = game.Game(self.src)
        k = self.go(g, own=False)
        self.assertEqual((self.splits, k), (1, nsp.package_key(self.pkg)))
        self.assertEqual(self.go(g, own=False), k); self.assertEqual(self.splits, 1)
        self.assertEqual((self.src / 'shader_map.tsv').read_text(), '# older header\nshader_map.tsv\tderived\n')   # a registered profile's tables are not written
        self.rows = 'other'; (self.ex / 'RomFS/b.bin').write_bytes(b'more')
        with self.assertRaisesRegex(nsp.BuildError, 'differ from game profile'): self.go(g, own=False)
        self.assertEqual((self.src / 'shader_map.tsv').read_text(), '# older header\nshader_map.tsv\tderived\n')
        with self.assertRaisesRegex(nsp.BuildError, 'differ from game profile'): self.go(g, own=False)   # a failed check is not reused
        self.assertEqual(self.splits, 3)

    def test_damaged_reuses_only_the_same_extraction(self):
        # --allow-damaged: a repaired copy keeps every path and size, which is all 'tree' sees, so a damaged RomFS is keyed by its files' times as well ('stat': an extraction writes
        # them again) and by the damage check's list. Before, a damaged build never reused, and its None key kept the shader step from reusing too: Ocarina of Time's three damaged
        # textures cost every build the split (56 s) and all 42,848 shaders restored from the cache (about ten minutes)
        g = self.own()
        with mock.patch.object(nsp, 'ALLOW_DAMAGED', True):
            k = self.go(g); self.assertEqual(k, nsp.package_key(self.pkg))   # the shader step's key: its libraries are reused while the package is the same
            self.assertEqual(self.go(g), k); self.assertEqual(self.splits, 1)
            self.redump(self.ex / 'RomFS/a.bin')   # a repaired copy: the same size, extracted again
            self.go(g); self.assertEqual(self.splits, 2)
            self.go(g); self.assertEqual(self.splits, 2)
            (self.ex / 'RomFS.img.formats').write_text('1 2\nTex/a.bntx.zs\t10\t00000000\n')   # check_formats' list beside the image
            self.go(g); self.assertEqual(self.splits, 3)
        self.go(g); self.assertEqual(self.splits, 4)   # an undamaged run takes nothing a damaged one keyed, and the other way round
        with mock.patch.object(nsp, 'ALLOW_DAMAGED', True): self.go(g)
        self.assertEqual(self.splits, 5)

    def test_missing_split_pairs_are_generated_again(self):
        for n in self.NAMES[:3]: (self.src / n).write_text(self.table(n))
        g = game.Game(self.src)
        self.go(g, own=False)
        pairs = self.pkg.with_name('pso_pairs.tsv'); pairs.unlink()
        self.go(g, own=False)
        self.assertEqual(self.splits, 2)
        self.assertEqual(pairs.read_text(), self.table('pso_pairs.tsv'))
        pairs.write_text('corrupt\tpair\n')
        self.go(g, own=False)
        self.assertEqual(self.splits, 3)
        self.assertEqual(pairs.read_text(), self.table('pso_pairs.tsv'))
        geo = self.pkg.with_name('geo_pairs.tsv'); self.assertEqual(geo.read_text(), self.table('geo_pairs.tsv'))   # the vertex / geometry pairs likewise (mesh libraries)
        geo.unlink()
        self.go(g, own=False)
        self.assertEqual(self.splits, 4)
        self.assertEqual(geo.read_text(), self.table('geo_pairs.tsv'))

    def test_derived_rerun_is_incremental(self):   # the whole derived path of a second run: derive, prepare, rewrite keys, split
        g = self.own(); g = nsp.set_keys(g, {'mem_used': ('0x4800000', '')}, 'After the rewrite'); k = self.go(g)
        g = self.own(); self.assertEqual(g.get('mem_used'), '0x4800000')
        self.assertEqual(self.go(g), k); self.assertEqual(self.splits, 1)


class UeShaderDecodeStamp(Base):
    def setUp(self):
        super().setUp()
        sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
        sys.path.insert(0, str(REPO / 'dm/tools/tests'))
        import uepak
        import test_uepak_iostore as io_fix
        import test_uepak_v8 as v8_fix
        self.uepak = uepak
        self.io_fix = io_fix
        self.v8_fix = v8_fix
        self.work = self.tmp / 'work'; self.work.mkdir()
        self.logs = self.tmp / 'logs'; self.logs.mkdir()
        self.patched = self.tmp / 'patched'; self.patched.mkdir()
        self.g = game.Game(self.src)

    def _decode(self, d):
        class FakeOodle:
            def __init__(self, *a, **kw): pass
            def __call__(self, data, size): return data
            def close(self): pass
        with mock.patch.object(nsp, 'build_mac_host', return_value=self.tmp / 'dmhost'), \
             mock.patch.object(self.uepak, 'OodleHost', FakeOodle), \
             mock.patch.object(self.uepak, 'nso_image', return_value=(b'', 0, 0)), \
             mock.patch.object(nsp, 'say'):
            nsp.decode_ue_shaders(REPO, {'v0': d}, 'v0', self.patched, self.work, {}, self.logs, self.g)

    def _outputs(self, d):
        out = d / 'ue_shaders'
        return {p.name: p.read_bytes() for p in sorted(out.iterdir()) if p.name != 'stamp'}

    def _make_iostore(self, d, raw, *, part_size=0, packed=False):
        rdir = d / 'RomFS'
        if rdir.exists(): shutil.rmtree(rdir)
        (d / 'RomFS.img').unlink(missing_ok=True)
        rdir.mkdir(parents=True)
        self.io_fix.container(rdir, 'Game.utoc', [(self.io_fix.LIB, self.io_fix.library([(self.io_fix.GROUP, raw, raw)])),
                                                  (self.io_fix.GROUP, raw)], part_size=part_size)
        if packed:
            import romfs_image
            romfs_image.pack(rdir, d / 'RomFS.img')
            shutil.rmtree(rdir)

    def _make_pak(self, d, shader_bytes):
        rdir = d / 'RomFS'
        if rdir.exists(): shutil.rmtree(rdir)
        (d / 'RomFS.img').unlink(missing_ok=True)
        rdir.mkdir(parents=True)
        arch = self.v8_fix.v1_archive([(b'\x01' * 20, shader_bytes, len(shader_bytes), 3)])
        self.v8_fix.pak(rdir / 'Game.pak', [('Game/Content/ShaderArchive-Game-GLSL_SWITCH.ushaderbytecode', arch, False)])

    def test_equal_length_ucas_and_pak_replacements_match_clean_decode(self):
        # 1. Loose equal-length UCAS replacement
        d_inc = self.tmp / 'inc_ucas'; (d_inc / 'ExeFS').mkdir(parents=True); (d_inc / 'ExeFS/main').write_bytes(b'main-v1')
        d_clean = self.tmp / 'clean_ucas'; (d_clean / 'ExeFS').mkdir(parents=True); (d_clean / 'ExeFS/main').write_bytes(b'main-v1')
        raw1, raw2 = b'LSLG-shader-AAAA', b'LSLG-shader-BBBB'
        self.assertEqual(len(raw1), len(raw2))
        self._make_iostore(d_inc, raw1)
        self._decode(d_inc)
        # Unchanged rerun reuses without calling uepak.job
        with mock.patch.object(self.uepak, 'job', side_effect=AssertionError('should reuse unchanged UE shaders')):
            self._decode(d_inc)
        # Replace UCAS bytes with equal length and same mtime (ctime still changes via rewrite/replace)
        ucas = d_inc / 'RomFS/Game.ucas'
        old_data = ucas.read_bytes()
        st = ucas.stat()
        new_data = old_data.replace(raw1, raw2)
        self.assertEqual(len(new_data), len(old_data))
        ucas.write_bytes(new_data)
        os.utime(ucas, ns=(st.st_atime_ns, st.st_mtime_ns))
        self._decode(d_inc)
        self._make_iostore(d_clean, raw2)
        self._decode(d_clean)
        self.assertEqual(self._outputs(d_inc), self._outputs(d_clean))

        # 2. Loose equal-length pak replacement
        d_pak_inc = self.tmp / 'inc_pak'; (d_pak_inc / 'ExeFS').mkdir(parents=True); (d_pak_inc / 'ExeFS/main').write_bytes(b'main-v1')
        d_pak_clean = self.tmp / 'clean_pak'; (d_pak_clean / 'ExeFS').mkdir(parents=True); (d_pak_clean / 'ExeFS/main').write_bytes(b'main-v1')
        p1, p2 = b'LSLG-pak-1111111', b'LSLG-pak-2222222'
        self.assertEqual(len(p1), len(p2))
        self._make_pak(d_pak_inc, p1)
        self._decode(d_pak_inc)
        self._make_pak(d_pak_inc, p2)
        self._decode(d_pak_inc)
        self._make_pak(d_pak_clean, p2)
        self._decode(d_pak_clean)
        self.assertEqual(self._outputs(d_pak_inc), self._outputs(d_pak_clean))

    def test_numbered_partition_packed_image_warm_check_and_legacy_stamp(self):
        # Numbered _s1.ucas partition replacement invalidates stamp
        d = self.tmp / 'split_ucas'; (d / 'ExeFS').mkdir(parents=True); (d / 'ExeFS/main').write_bytes(b'main-v1')
        raw1 = b'LSLG-part-payload-' + b'A' * 64
        raw2 = b'LSLG-part-payload-' + b'B' * 64
        self._make_iostore(d, raw1, part_size=128)
        part1 = d / 'RomFS/Game_s1.ucas'
        self.assertTrue(part1.is_file())
        self._decode(d)
        first_out = self._outputs(d)
        part1.write_bytes(part1.read_bytes().replace(b'A', b'B'))
        self._decode(d)
        self.assertNotEqual(self._outputs(d), first_out)
        self.assertIn(raw2, next(iter(self._outputs(d).values())))

        # Legacy ue-archives-v2 stamp is treated as a miss and migrated
        (d / 'ue_shaders/stamp').write_text('ue-archives-v2\nGame.utoc\t10\n')
        with mock.patch.object(self.uepak, 'job', wraps=self.uepak.job) as job_spy:
            self._decode(d)
        self.assertEqual(job_spy.call_count, 1)
        self.assertTrue((d / 'ue_shaders/stamp').read_text().startswith('ue-archives-v3\n'))

        # Packed RomFS.img warm check does not scan full image payload and still invalidates on replacement
        d_img = self.tmp / 'packed_ucas'; (d_img / 'ExeFS').mkdir(parents=True); (d_img / 'ExeFS/main').write_bytes(b'main-v1')
        self._make_iostore(d_img, b'LSLG-img-AAAA', packed=True)
        self._decode(d_img)
        img_out1 = self._outputs(d_img)
        real_open = open
        img_path = str((d_img / 'RomFS.img').resolve())
        reads = []
        def tracking_open(file, *a, **kw):
            f = real_open(file, *a, **kw)
            if isinstance(file, (str, os.PathLike)) and os.path.abspath(os.fspath(file)) == img_path:
                orig_read = f.read
                def counted_read(n=-1):
                    data = orig_read(n)
                    reads.append(len(data))
                    return data
                f.read = counted_read
            return f
        with mock.patch('builtins.open', side_effect=tracking_open), \
             mock.patch.object(self.uepak, 'job', side_effect=AssertionError('should reuse packed image decode')):
            self._decode(d_img)
        self.assertLessEqual(sum(reads), 16, 'warm check must not scan full RomFS.img payload')
        self._make_iostore(d_img, b'LSLG-img-BBBB', packed=True)
        self._decode(d_img)
        self.assertNotEqual(self._outputs(d_img), img_out1)

    def test_mid_decode_input_replacement_preserves_previous_good_output(self):
        d = self.tmp / 'toctou_ucas'; (d / 'ExeFS').mkdir(parents=True); (d / 'ExeFS/main').write_bytes(b'main-v1')
        raw1, raw2, raw3 = b'LSLG-good-1111', b'LSLG-mid--2222', b'LSLG-new--3333'
        self._make_iostore(d, raw1)
        self._decode(d)
        prev_out = self._outputs(d)
        prev_stamp = (d / 'ue_shaders/stamp').read_text()

        # Trigger a decode for raw2, then replace the source with raw3 after finish() but before swap_in()
        self._make_iostore(d, raw2)
        real_finish = self.uepak.finish
        def finish_then_replace(jd, out):
            res = real_finish(jd, out)
            self._make_iostore(d, raw3)
            return res
        with mock.patch.object(self.uepak, 'finish', side_effect=finish_then_replace):
            with self.assertRaisesRegex(nsp.BuildError, 'changed while decoding'):
                self._decode(d)
        self.assertEqual(self._outputs(d), prev_out)
        self.assertEqual((d / 'ue_shaders/stamp').read_text(), prev_stamp)
        self.assertFalse((d / 'ue_shaders.partial').exists())
        # Subsequent run decodes raw3 cleanly and publishes its matching stamp
        self._decode(d)
        self.assertIn(raw3, next(iter(self._outputs(d).values())))

    def test_dlc_pak_shader_archives_decode_reuse_invalidate_and_clean(self):
        import romfs_image
        d = self.tmp / 'dlc_base'; (d / 'ExeFS').mkdir(parents=True); (d / 'ExeFS/main').write_bytes(b'main-v1')
        self._make_pak(d, b'LSLG-base-0000')
        dlc_src = self.tmp / 'dlc_src'; dlc_src.mkdir()
        dlc_img = self.tmp / '12.img'
        def pack_dlc(shader_bytes):
            arch = self.v8_fix.v1_archive([(b'\x02' * 20, shader_bytes, len(shader_bytes), 3)])
            self.v8_fix.pak(dlc_src / 'pakchunk2161-Switch.pak', [('ShaderArchive-Chunk2161-SF_GLSL_SWITCH.ushaderbytecode', arch, False)])
            romfs_image.pack(dlc_src, dlc_img)
        pack_dlc(b'LSLG-dlc--1111')
        self.assertTrue(nsp._dlc_has_ue_archives([dlc_img], d / 'ExeFS/main', REPO))
        with mock.patch.object(self.uepak, 'nso_image', return_value=(b'', 0, 0)), mock.patch.object(nsp, 'say'):
            nsp.decode_ue_shaders(REPO, {'v0': d}, 'v0', self.patched, self.work, {}, self.logs, self.g, dlc_roms=[dlc_img])
        aoc_file = self.work / 'aoc_ue_shaders/12/ShaderArchive-Chunk2161-SF_GLSL_SWITCH.ushaderbytecode'
        self.assertTrue(aoc_file.is_file())
        self.assertIn(b'LSLG-dlc--1111', aoc_file.read_bytes())
        # Unchanged rerun reuses both base and DLC archives without calling uepak.job
        with mock.patch.object(self.uepak, 'job', side_effect=AssertionError('should reuse unchanged base and DLC UE shaders')), \
             mock.patch.object(nsp, 'say'):
            nsp.decode_ue_shaders(REPO, {'v0': d}, 'v0', self.patched, self.work, {}, self.logs, self.g, dlc_roms=[dlc_img])
        # Updating the DLC image invalidates and re-decodes only the DLC archive
        pack_dlc(b'LSLG-dlc--2222')
        with mock.patch.object(self.uepak, 'nso_image', return_value=(b'', 0, 0)), \
             mock.patch.object(self.uepak, 'job', wraps=self.uepak.job) as job_spy, \
             mock.patch.object(nsp, 'say'):
            nsp.decode_ue_shaders(REPO, {'v0': d}, 'v0', self.patched, self.work, {}, self.logs, self.g, dlc_roms=[dlc_img])
        self.assertEqual(job_spy.call_count, 1)
        self.assertIn(b'LSLG-dlc--2222', aoc_file.read_bytes())
        # Building without DLC removes stale aoc_ue_shaders
        with mock.patch.object(nsp, 'say'):
            nsp.decode_ue_shaders(REPO, {'v0': d}, 'v0', self.patched, self.work, {}, self.logs, self.g, dlc_roms=[])
        self.assertFalse((self.work / 'aoc_ue_shaders').exists())

    def test_oodle_compressed_pak_shader_archive_starts_oodle_host(self):
        import test_uepak_v9 as v9_fix
        d = self.tmp / 'oodle_pak'; (d / 'ExeFS').mkdir(parents=True); (d / 'ExeFS/main').write_bytes(b'main-v1')
        rdir = d / 'RomFS'; rdir.mkdir()
        raw_arch = self.io_fix.IoStore.decoded_archive([(v9_fix.shader_record(), 3)])
        encode = lambda b: b'\x8c\x0a' + bytes(x ^ 0x5a for x in b)
        v9_fix.frozen_pak(rdir / 'Game.pak', [('Game/Content/ShaderArchive-Game-GLSL_SWITCH.ushaderbytecode', raw_arch, True)],
                          method='Oodle', compress=encode)
        opened = []
        class FakeOodle:
            def __init__(self, host, patched, env): opened.append((host, patched))
            def __call__(self, data, size): return bytes(x ^ 0x5a for x in data[2:2 + size])
            def close(self): pass
        with mock.patch.object(nsp, 'build_mac_host', return_value=self.tmp / 'dmhost') as build_host, \
             mock.patch.object(self.uepak, 'OodleHost', FakeOodle), \
             mock.patch.object(self.uepak, 'nso_image', return_value=(b'', 0, 0)), \
             mock.patch.object(nsp, 'say'):
            nsp.decode_ue_shaders(REPO, {'v0': d}, 'v0', self.patched, self.work, {}, self.logs, self.g)
        self.assertEqual(build_host.call_count, 1)
        self.assertEqual(opened, [(self.tmp / 'dmhost', self.patched)])
        self.assertEqual(self._outputs(d), {'ShaderArchive-Game-GLSL_SWITCH.ushaderbytecode': raw_arch})


class RewriteWorkers(Base):
    def test_explicit_workers_override_the_automatic_module_budget(self):
        g = game.Game(self.src)
        for value, expected in (('1', '1'), ('3', '3'), ('', '14')):
            with self.subTest(value=value):
                out = self.tmp / f'patched-{value or "auto"}'
                env = {'DM_GAME': str(self.src), 'DM_REWRITE_J': value}
                def fake_rewrite(cmd, **kw):
                    dst, mod = Path(cmd[3]), cmd[4]
                    (dst / f'{mod}.patched.bin').write_bytes(b'rewritten')
                    (dst / f'{mod}.fixups.tsv').write_text('# BUILD_ID\taaa\n')
                    (dst / f'{mod}.gates.tsv').write_text('')
                    return mock.Mock(p=mock.Mock(returncode=0, poll=lambda: 0), finish=lambda: 0, stragglers=[])
                with mock.patch.object(nsp, 'collect_nros', return_value={}), mock.patch.object(nsp, 'patch_files', return_value=[]), \
                     mock.patch.object(nsp.os, 'cpu_count', return_value=14), mock.patch.object(nsp.time, 'sleep'), \
                     mock.patch.object(nsp.proc_group, 'Group', side_effect=fake_rewrite) as popen:
                    nsp.rewrite(Path(sys.executable), REPO, self.ex / 'ExeFS', out, env, self.tmp / 'logs', g)
                self.assertEqual(popen.call_args.kwargs['env']['DM_REWRITE_J'], expected)
                self.assertEqual(env['DM_REWRITE_J'], value)

    def test_invalid_workers_fail_before_collecting_modules(self):
        for value in ('0', '-1', 'many'):
            with self.subTest(value=value), mock.patch.object(nsp, 'collect_nros') as collect:
                with self.assertRaisesRegex(nsp.BuildError, 'DM_REWRITE_J must be a positive integer'):
                    nsp.rewrite(Path(sys.executable), REPO, self.ex / 'ExeFS', self.tmp / 'patched',
                                {'DM_REWRITE_J': value}, self.tmp / 'logs', game.Game(self.src))
                collect.assert_not_called()


class CollectNrosDiscovery(Base):
    def test_nrr_discovery_matches_across_loose_tree_and_image_and_cleans_manifest(self):
        import romfs as rfs
        import romfs_image

        # 1. Empty tree -> no matches and removes any stale manifest/key
        empty = self.tmp / 'empty_romfs'; empty.mkdir()
        dst = self.tmp / 'nro_out'; dst.mkdir()
        (dst / 'nro.tsv').write_text('nro0\t00\t1\ta.nrr\tloose\n')
        kf = dst.with_name(dst.name + '.key'); kf.write_text('stale\n')
        self.assertEqual(nsp.collect_nros(Path(sys.executable), REPO, rfs.Path(empty), dst, {}, self.tmp / 'logs'), {})
        self.assertFalse(dst.exists())
        self.assertFalse(kf.exists())

        # 2. Loose tree with .nrr directory, mixed-case suffix, nested files, valid file symlink, and broken symlink
        loose = self.tmp / 'loose_romfs'; loose.mkdir()
        (loose / '.nrr').mkdir()
        (loose / '.nrr/zeta.nrr').write_bytes(b'NRR0-z')
        (loose / '.nrr/alpha.nrr').write_bytes(b'NRR0-a')
        (loose / '.nrr/UPPER.NRR').write_bytes(b'NRR0-u')
        (loose / 'sub/deep').mkdir(parents=True)
        (loose / 'sub/deep/ok.nrr').write_bytes(b'NRR0-d')
        (loose / 'sub/Mixed.Nrr').write_bytes(b'NRR0-m')
        (loose / 'sub/target.bin').write_bytes(b'NRR0-link')
        # Pack equivalent image before adding broken symlink
        img = self.tmp / 'RomFS.img'
        (loose / 'sub/link.nrr').symlink_to(loose / 'sub/target.bin')
        romfs_image.pack(loose, img)
        (loose / 'sub/broken.nrr').symlink_to(loose / 'sub/does_not_exist')

        loose_root = rfs.Path(loose)
        img_root = rfs.Path(img)
        loose_rel = [p.relative_to(loose_root).as_posix() for p in nsp._nrr_files(loose_root)]
        img_rel = [p.relative_to(img_root).as_posix() for p in nsp._nrr_files(img_root)]
        expected = ['.nrr/alpha.nrr', '.nrr/zeta.nrr', 'sub/deep/ok.nrr', 'sub/link.nrr']
        self.assertEqual(loose_rel, expected)
        self.assertEqual(img_rel, expected)
        self.assertEqual(loose_rel, sorted(p.relative_to(loose_root).as_posix() for p in loose_root.rglob('*.nrr') if p.is_file()))

        # 3. collect_nros runs when NRRs exist, reuses when unchanged, and cleans dst/key when the last match disappears
        runs = []
        def fake_run(cmd, log, env=None):
            runs.append(cmd)
            out = Path(cmd[3]); out.mkdir(parents=True, exist_ok=True)
            (out / 'nro.tsv').write_text('nro0\t' + '00' * 32 + '\t64\talpha.nrr\tloose\n')
            (out / 'nro0.nro').write_bytes(b'NRO0')
        with mock.patch.object(nsp, 'run', side_effect=fake_run):
            got = nsp.collect_nros(Path(sys.executable), REPO, loose_root, dst, {}, self.tmp / 'logs')
            self.assertEqual(set(got), {'nro0'})
            self.assertEqual(len(runs), 1)
            got2 = nsp.collect_nros(Path(sys.executable), REPO, loose_root, dst, {}, self.tmp / 'logs')
            self.assertEqual(got2, got)
            self.assertEqual(len(runs), 1)
        # Remove every matching .nrr file (leaving .nrr directory, UPPER.NRR, and broken.nrr)
        for rel in expected: (loose / rel).unlink()
        self.assertEqual(nsp.collect_nros(Path(sys.executable), REPO, loose_root, dst, {}, self.tmp / 'logs'), {})
        self.assertFalse(dst.exists())
        self.assertFalse(kf.exists())


class LayerShaders(Base):
    def test_loose_vulkan_gro_digest_tracks_shader_content(self):
        import zipfile

        root = self.tmp / 'gro'; root.mkdir()
        cache = root / 'shaders.gro'

        def write(path, member, data):
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr(member, data)

        member = 'ShaderCache/VLK-SPV/shader.shc'
        write(cache, member, b'LOMS' + bytes(30))
        initial = nsp.layer_shader_content(root, 'vk')
        write(root / 'pipelines.gro', member, b'ZIPO' + bytes(30))
        self.assertEqual(nsp.layer_shader_content(root, 'vk'), initial)
        write(cache, member, b'LOMS' + bytes(29) + b'\x01')
        self.assertNotEqual(nsp.layer_shader_content(root, 'vk'), initial)

    def test_loose_vulkan_fsl_digest_tracks_shader_content(self):
        root = self.tmp / 'fsl'; root.mkdir()
        shader = root / 'pass.frag'
        shader.write_bytes(b'@FSL' + bytes(64))
        initial = nsp.layer_shader_content(root, 'vk')
        (root / 'texture.bin').write_bytes(b'TEX0' + bytes(64))
        self.assertEqual(nsp.layer_shader_content(root, 'vk'), initial)
        shader.write_bytes(b'@FSL' + bytes(63) + b'\x01')
        self.assertNotEqual(nsp.layer_shader_content(root, 'vk'), initial)

    @staticmethod
    def _min_frag_spv(float_bits):
        import struct
        words = [
            0x07230203, 0x00010000, 0, 11, 0,
            (2 << 16) | 17, 1,
            (3 << 16) | 14, 0, 1,
            (6 << 16) | 15, 4, 1, 0x6E69616D, 0, 9,
            (3 << 16) | 16, 1, 7,
            (4 << 16) | 71, 9, 30, 0,
            (2 << 16) | 19, 2,
            (3 << 16) | 33, 3, 2,
            (3 << 16) | 22, 4, 32,
            (4 << 16) | 23, 5, 4, 4,
            (4 << 16) | 43, 4, 6, float_bits,
            (7 << 16) | 44, 5, 7, 6, 6, 6, 6,
            (4 << 16) | 32, 8, 3, 5,
            (4 << 16) | 59, 8, 9, 3,
            (5 << 16) | 54, 2, 1, 0, 3,
            (2 << 16) | 248, 10,
            (3 << 16) | 62, 9, 7,
            (1 << 16) | 253,
            (1 << 16) | 56,
        ]
        return struct.pack(f'<{len(words)}I', *words)

    @staticmethod
    def _pack_crab(entries):
        import struct
        body = bytearray(b'CRAB' + struct.pack('<I', 1))
        toc = bytearray(struct.pack('<I', len(entries)))
        for name, payload, flags in entries:
            off = len(body)
            body += payload
            raw_name = name.encode('utf-8') + b'\x00'
            toc += struct.pack('<IIBH', off, len(payload), flags, len(raw_name))
            toc += raw_name + struct.pack('<I', 0)
        return bytes(body + toc + struct.pack('<I4s', len(body), b'CAOE'))

    def test_loose_vulkan_crab_digest_and_incremental_rebuild(self):
        import vk_shaders as vs
        spv1, spv2 = self._min_frag_spv(0x3E800000), self._min_frag_spv(0x3F400000)
        self.assertEqual(len(spv1), len(spv2))
        key1 = hashlib.sha256(spv1).hexdigest()[:16]
        key2 = hashlib.sha256(spv2).hexdigest()[:16]

        root = self.tmp / 'crab_romfs'; root.mkdir()
        shader_bar = root / 'shaders_glsl.bar'
        asset_bar = root / 'data.bar'
        shader_bar.write_bytes(self._pack_crab([
            ('shaders_glsl/a.frag.spv', spv1, 0),
            ('shaders_glsl/note.txt', b'note-1', 0),
            ('shaders_glsl/comp.spv', spv1, 1),
        ]))
        asset_bar.write_bytes(self._pack_crab([('data/tex.pvr', b'PVR1' * 8, 0)]))
        initial = nsp.layer_shader_content(root, 'vk')

        # Non-shader CRAB archives and non-shader members inside a shader archive do not alter the digest.
        asset_bar.write_bytes(self._pack_crab([('data/tex.pvr', b'PVR2' * 8, 0)]))
        self.assertEqual(nsp.layer_shader_content(root, 'vk'), initial)
        shader_bar.write_bytes(self._pack_crab([
            ('shaders_glsl/a.frag.spv', spv1, 0),
            ('shaders_glsl/note.txt', b'note-2', 0),
            ('shaders_glsl/comp.spv', spv2, 1),
        ]))
        self.assertEqual(nsp.layer_shader_content(root, 'vk'), initial)

        # End-to-end incremental build: an equal-length .spv replacement (even with preserved mtime) rebuilds once, then reuses.
        self.derive(); g = game.Game(self.pdir)
        logs = self.tmp / 'logs'; logs.mkdir()
        sh = self.tmp / 'crab_vk_sh'
        env = dict(os.environ, WORK=str(self.tmp))
        calls = []
        def run_vk(cmd, log, **kw):
            calls.append(cmd)
            def fake_metallib(msls, out_dir, sdk, extra):
                Path(out_dir).mkdir(parents=True, exist_ok=True)
                lib = Path(out_dir) / 'vk_shaders.metallib'
                lib.write_bytes(b'MTLB')
                return str(lib)
            argv = [str(x) for x in cmd[1:]]
            with mock.patch.object(sys, 'argv', argv), mock.patch.object(vs, 'metallib', side_effect=fake_metallib):
                vs.main()
            Path(log).write_text('macosx: 1\n')
        with mock.patch.object(nsp, 'run', side_effect=run_vk), mock.patch.object(nsp, 'toolchain', return_value=()):
            nsp.build_vk_shaders(sys.executable, REPO, [root], sh, env, logs, g, mac=True, provisional=False)
            self.assertEqual(len(calls), 1)
            tsv = (sh / 'vk/vk_shaders.tsv').read_text()
            self.assertIn(key1, tsv); self.assertNotIn(key2, tsv)

            st = shader_bar.stat()
            shader_bar.write_bytes(self._pack_crab([
                ('shaders_glsl/a.frag.spv', spv2, 0),
                ('shaders_glsl/note.txt', b'note-2', 0),
                ('shaders_glsl/comp.spv', spv2, 1),
            ]))
            os.utime(shader_bar, ns=(st.st_atime_ns, st.st_mtime_ns))
            self.assertNotEqual(nsp.layer_shader_content(root, 'vk'), initial)

            nsp.build_vk_shaders(sys.executable, REPO, [root], sh, env, logs, g, mac=True, provisional=False)
            self.assertEqual(len(calls), 2)
            tsv = (sh / 'vk/vk_shaders.tsv').read_text()
            self.assertIn(key2, tsv); self.assertNotIn(key1, tsv)

            nsp.build_vk_shaders(sys.executable, REPO, [root], sh, env, logs, g, mac=True, provisional=False)
            self.assertEqual(len(calls), 2)

    def test_loose_vulkan_ucfb_and_dtz_digest_track_shader_content(self):
        import struct, zlib
        spv1, spv2 = self._min_frag_spv(0x3E800000), self._min_frag_spv(0x3F400000)

        def chunk(tag, payload):
            pad = (-len(payload)) & 3
            return struct.pack('<4sI', tag, len(payload)) + payload + bytes(pad)

        def ucfb_file(tex_bytes, spv):
            ps = chunk(b'PS__', struct.pack('<I', len(spv)) + spv)
            return chunk(b'ucfb', chunk(b'tex_', tex_bytes) + chunk(b'SHDR', chunk(b'PIPE', chunk(b'PSP_', ps))))

        ucfb_root = self.tmp / 'ucfb'; ucfb_root.mkdir()
        lvl = ucfb_root / 'level.lvl'
        lvl.write_bytes(ucfb_file(b'TEX1' * 8, spv1))
        initial_ucfb = nsp.layer_shader_content(ucfb_root, 'vk')
        lvl.write_bytes(ucfb_file(b'TEX2' * 8, spv1))
        self.assertEqual(nsp.layer_shader_content(ucfb_root, 'vk'), initial_ucfb)
        lvl.write_bytes(ucfb_file(b'TEX2' * 8, spv2))
        self.assertNotEqual(nsp.layer_shader_content(ucfb_root, 'vk'), initial_ucfb)

        dtz_root = self.tmp / 'dtz'; dtz_root.mkdir()
        archive = dtz_root / 'title.dtz'
        archive.write_bytes(zlib.compress(b'shader-v1'))
        initial_dtz = nsp.layer_shader_content(dtz_root, 'vk')
        archive.write_bytes(zlib.compress(b'shader-v2'))
        self.assertNotEqual(nsp.layer_shader_content(dtz_root, 'vk'), initial_dtz)

    def test_redumped_romfs_and_captures_invalidate_only_own_libraries(self):
        cap = self.ex / 'capture'; cap.mkdir(); (cap / 'shader.bin').write_bytes(b'shader')
        self.derive(); g = game.Game(self.pdir)
        logs = self.tmp / 'logs'; logs.mkdir(); runs = []
        def translate(cmd, log, **kw):
            api = Path(cmd[1]).stem.split('_')[0]
            out = Path(cmd[-1]) / api
            out.mkdir(parents=True)
            (out / f'{api}_shaders.metallib').write_bytes(b'library')
            (out / f'{api}_shaders.tsv').write_text('# table\n')
            Path(log).write_text('macosx: 1\n'); runs.append(api)
        with mock.patch.object(nsp, 'run', side_effect=translate), mock.patch.object(nsp, 'toolchain', return_value=()), \
             mock.patch.object(nsp.shutil, 'which', return_value='/glslangValidator'), \
             mock.patch.object(nsp.subprocess, 'run', return_value=mock.Mock(stdout='compiler', stderr='')):
            for api, build in (('vk', nsp.build_vk_shaders), ('gl', nsp.build_gl_shaders)):
                roots = [self.ex / 'RomFS', cap] + ([self.ex / 'ExeFS/main'] if api == 'gl' else [])
                for own in (False, True):
                    sh = self.tmp / f'{api}-{own}'
                    go = partial(build, sys.executable, REPO, roots, sh, {'WORK': str(self.tmp), 'PATH': ''}, logs, g, mac=True, provisional=own)
                    go(); go()
                    for p in (self.ex / 'RomFS/a.bin', cap / 'shader.bin'):
                        with self.subTest(api=api, own=own, path=p):
                            before = len(runs); self.redump(p); go()
                            self.assertEqual(len(runs), before + int(own))
                            go(); self.assertEqual(len(runs), before + int(own))

    def test_gl_table_only_main_detects_missing_romfs_shaders(self):
        tsv = self.tmp / 'gl_shaders.tsv'
        self.assertFalse(nsp.gl_table_only_main(tsv))
        tsv.write_text('# GL shader ABI 2\n0123456789abcdef\tfrag\tr:-1:0\tmain#0\n')
        self.assertTrue(nsp.gl_table_only_main(tsv))
        tsv.write_text('# GL shader ABI 2\n0123456789abcdef\tfrag\tr:-1:0\tmain#0\nfedcba9876543210\tfrag\tr:-1:0\t/shaders/sprite.glsl\n')
        self.assertFalse(nsp.gl_table_only_main(tsv))

    def test_packed_gl_romfs_img_invalidates_and_reuses_with_controls(self):
        import romfs_image
        self.derive(); g = game.Game(self.pdir)
        logs = self.tmp / 'logs'; logs.mkdir(); runs = []
        def translate(cmd, log, **kw):
            out = Path(cmd[-1]) / 'gl'
            out.mkdir(parents=True, exist_ok=True)
            (out / 'gl_shaders.metallib').write_bytes(b'library')
            (out / 'gl_shaders.tsv').write_text('# GL shader ABI 3\n')
            Path(log).write_text('macosx: 1\n'); runs.append(cmd)
        src = self.tmp / 'gl_src'; (src / 'shaders').mkdir(parents=True)
        (src / 'shaders/a.frag').write_text('#version 330\nvoid main() {}\n')
        img = self.ex / 'RomFS.img'
        romfs_image.pack(src, img)
        loose = self.tmp / 'gl_loose'; (loose / 'shaders').mkdir(parents=True)
        (loose / 'shaders/a.frag').write_text('#version 330\nvoid main() {}\n')
        with mock.patch.object(nsp, 'run', side_effect=translate), mock.patch.object(nsp, 'toolchain', return_value=()), \
             mock.patch.object(nsp.shutil, 'which', return_value='/glslangValidator'), \
             mock.patch.object(nsp.subprocess, 'run', return_value=mock.Mock(stdout='compiler', stderr='')):
            for prov in (False, True):
                with self.subTest(provisional=prov):
                    sh = self.tmp / f'gl-img-{prov}'
                    roots = [nsp.rfs.Path(img), self.ex / 'ExeFS/main']
                    go = partial(nsp.build_gl_shaders, sys.executable, REPO, roots, sh, {'WORK': str(self.tmp), 'PATH': ''}, logs, g, mac=True, provisional=prov)
                    runs.clear()
                    go(); self.assertEqual(len(runs), 1)
                    go(); self.assertEqual(len(runs), 1)   # untouched image reuses
                    (src / 'shaders/b.frag').write_text('#version 330\nvoid main() {}\n')
                    romfs_image.pack(src, img)
                    go(); self.assertEqual(len(runs), 2)   # added GLSL file repacked to same path triggers rebuild
                    go(); self.assertEqual(len(runs), 2)
            # Controls: loose directory and ExeFS/main
            sh_loose = self.tmp / 'gl-loose'
            lroots = [loose, self.ex / 'ExeFS/main']
            runs.clear()
            nsp.build_gl_shaders(sys.executable, REPO, lroots, sh_loose, {'WORK': str(self.tmp), 'PATH': ''}, logs, g, mac=True, provisional=False)
            nsp.build_gl_shaders(sys.executable, REPO, lroots, sh_loose, {'WORK': str(self.tmp), 'PATH': ''}, logs, g, mac=True, provisional=False)
            self.assertEqual(len(runs), 1)
            (loose / 'shaders/b.frag').write_text('#version 330\nvoid main() {}\n')
            nsp.build_gl_shaders(sys.executable, REPO, lroots, sh_loose, {'WORK': str(self.tmp), 'PATH': ''}, logs, g, mac=True, provisional=False)
            self.assertEqual(len(runs), 2)
            nso(self.ex / 'ExeFS/main', BID)
            nsp.build_gl_shaders(sys.executable, REPO, lroots, sh_loose, {'WORK': str(self.tmp), 'PATH': ''}, logs, g, mac=True, provisional=False)
            self.assertEqual(len(runs), 3)

    def test_replacing_packed_dlc_equal_length_shader_rebuilds_registered_build(self):
        import romfs_image
        self.derive(); g = game.Game(self.pdir)
        logs = self.tmp / 'logs'; logs.mkdir(); runs = []
        def translate(cmd, log, **kw):
            api = Path(cmd[1]).stem.split('_')[0]
            out = Path(cmd[-1]) / api
            out.mkdir(parents=True, exist_ok=True)
            (out / f'{api}_shaders.metallib').write_bytes(b'library')
            (out / f'{api}_shaders.tsv').write_text('# table\n')
            Path(log).write_text('macosx: 1\n'); runs.append(cmd)
        base_src = self.tmp / 'base_romfs'; (base_src / 'shaders').mkdir(parents=True)
        (base_src / 'shaders/base.frag').write_text('#version 330\nvoid main(){int b=0;}\n')
        base_img = self.ex / 'RomFS.img'
        romfs_image.pack(base_src, base_img)
        with mock.patch.object(nsp, 'run', side_effect=translate), mock.patch.object(nsp, 'toolchain', return_value=()), \
             mock.patch.object(nsp.shutil, 'which', return_value='/glslangValidator'), \
             mock.patch.object(nsp.subprocess, 'run', return_value=mock.Mock(stdout='compiler', stderr='')):
            cases = (
                ('gl', nsp.build_gl_shaders, 'shaders/dlc.frag', b'#version 330\nvoid main(){int a=1;}\n', b'#version 330\nvoid main(){int b=2;}\n'),
                ('vk', nsp.build_vk_shaders, 'shaders/dlc.spv', b'\x03\x02\x23\x07AAAA', b'\x03\x02\x23\x07BBBB'),
            )
            for api, build, rel, first, second in cases:
                self.assertEqual(len(first), len(second))
                with self.subTest(api=api):
                    dlc_src = self.tmp / f'{api}_dlc_src'; (dlc_src / 'shaders').mkdir(parents=True)
                    (dlc_src / rel).write_bytes(first)
                    dlc_img = self.tmp / f'{api}_aoc/1.img'; dlc_img.parent.mkdir(parents=True)
                    romfs_image.pack(dlc_src, dlc_img)
                    sh = self.tmp / f'{api}-dlc-img'
                    roots = [nsp.rfs.Path(base_img), self.ex / 'ExeFS/main']
                    def go(dlc_list, build=build, roots=roots, sh=sh):
                        build(sys.executable, REPO, roots, sh, {'WORK': str(self.tmp), 'PATH': ''}, logs, g, mac=True, provisional=False, dlc_roms=dlc_list)
                    runs.clear()
                    go([dlc_img]); self.assertEqual(len(runs), 1)
                    self.assertIn(dlc_img, runs[-1])
                    go([dlc_img]); self.assertEqual(len(runs), 1)   # unchanged image reuses
                    (dlc_src / rel).write_bytes(second)
                    romfs_image.pack(dlc_src, dlc_img)
                    go([dlc_img]); self.assertEqual(len(runs), 2)   # equal-length replacement rebuilds once
                    go([dlc_img]); self.assertEqual(len(runs), 2)   # following unchanged run reuses
                    moved = dlc_img.with_name('2.img'); dlc_img.rename(moved)
                    go([moved]); self.assertEqual(len(runs), 3)     # DLC index change invalidates even with identical bytes
                    go([moved]); self.assertEqual(len(runs), 3)
                    # Loose DLC directory control: equal-length replacement with fresh mtime also rebuilds once
                    loose_dlc = self.tmp / f'{api}_aoc_loose/1'; (loose_dlc / 'shaders').mkdir(parents=True)
                    (loose_dlc / rel).write_bytes(first)
                    go([loose_dlc]); self.assertEqual(len(runs), 4)
                    go([loose_dlc]); self.assertEqual(len(runs), 4)
                    (loose_dlc / rel).write_bytes(second); self.redump(loose_dlc / rel)
                    go([loose_dlc]); self.assertEqual(len(runs), 5)
                    go([loose_dlc]); self.assertEqual(len(runs), 5)

    def test_vk_and_gl_mods_only_rebuild_when_mod_shaders_change(self):
        self.derive(); g = game.Game(self.pdir)
        logs = self.tmp / 'logs'; logs.mkdir(); runs = []
        def translate(cmd, log, **kw):
            api = Path(cmd[1]).stem.split('_')[0]
            out = Path(cmd[-1]) / api
            out.mkdir(parents=True, exist_ok=True)
            (out / f'{api}_shaders.metallib').write_bytes(b'MTLB')
            (out / f'{api}_shaders.tsv').write_text('# table\n')
            Path(log).write_text('macosx: 1\n'); runs.append(list(cmd))
        with mock.patch.object(nsp, 'run', side_effect=translate), mock.patch.object(nsp, 'toolchain', return_value=()), \
             mock.patch.object(nsp.shutil, 'which', return_value='/glslangValidator'), \
             mock.patch.object(nsp.subprocess, 'run', return_value=mock.Mock(stdout='compiler', stderr='')):
            cases = (
                ('gl', nsp.build_gl_shaders, 'shaders/mod.frag', b'#version 330\nvoid main(){int a=1;}\n', b'#version 330\nvoid main(){int b=2;}\n'),
                ('vk', nsp.build_vk_shaders, 'shaders/mod.spv', b'\x03\x02\x23\x07AAAA', b'\x03\x02\x23\x07BBBB'),
            )
            for api, build, rel, first, second in cases:
                with self.subTest(api=api):
                    base = self.tmp / f'{api}_mod_base'; (base / 'shaders').mkdir(parents=True)
                    (base / rel).write_bytes(first)
                    mod = self.tmp / f'{api}_mod_overlay'; mod.mkdir()
                    (mod / 'texture.bin').write_bytes(b'tex')
                    sh = self.tmp / f'{api}_mod_sh'
                    roots = [base, self.ex / 'ExeFS/main']
                    def go(mods=(), build=build, roots=roots, sh=sh):
                        build(sys.executable, REPO, roots, sh, {'WORK': str(self.tmp), 'PATH': ''}, logs, g, mac=True, provisional=False, mods=mods)
                    runs.clear()
                    go(); self.assertEqual(len(runs), 1)
                    go([mod]); self.assertEqual(len(runs), 1)   # shaderless mod keeps the cache
                    (mod / rel).parent.mkdir(parents=True, exist_ok=True)
                    (mod / rel).write_bytes(first)
                    go([mod]); self.assertEqual(len(runs), 2)
                    self.assertIn(mod, runs[-1])
                    (mod / 'texture.bin').write_bytes(b'edited tex')
                    go([mod]); self.assertEqual(len(runs), 2)   # non-shader mod edit keeps the cache
                    (mod / rel).write_bytes(second)
                    go([mod]); self.assertEqual(len(runs), 3)
                    go(); self.assertEqual(len(runs), 4)
                    self.assertNotIn(mod, runs[-1])

    def test_copied_packed_base_and_dlc_images_keep_vk_and_gl_libraries(self):
        import romfs_image
        self.derive(); g = game.Game(self.pdir)
        logs = self.tmp / 'logs'; logs.mkdir(); runs = []
        def translate(cmd, log, **kw):
            api = Path(cmd[1]).stem.split('_')[0]
            out = Path(cmd[-1]) / api
            out.mkdir(parents=True, exist_ok=True)
            (out / f'{api}_shaders.metallib').write_bytes(b'library')
            (out / f'{api}_shaders.tsv').write_text('# table\n')
            Path(log).write_text('macosx: 1\n'); runs.append(cmd)
        def copy_preserving_times(path):
            before = path.stat()
            copy = path.with_name(path.name + '.copy')
            shutil.copy2(path, copy); path.unlink(); copy.rename(path)
            after = path.stat()
            self.assertNotEqual((after.st_ino, after.st_ctime_ns), (before.st_ino, before.st_ctime_ns))
            self.assertEqual((after.st_size, after.st_mtime_ns), (before.st_size, before.st_mtime_ns))
        with mock.patch.object(nsp, 'run', side_effect=translate), mock.patch.object(nsp, 'toolchain', return_value=()), \
             mock.patch.object(nsp.shutil, 'which', return_value='/glslangValidator'), \
             mock.patch.object(nsp.subprocess, 'run', return_value=mock.Mock(stdout='compiler', stderr='')):
            cases = (
                ('gl', nsp.build_gl_shaders, 'shaders/a.frag', b'#version 330\nvoid main(){}\n'),
                ('vk', nsp.build_vk_shaders, 'shaders/a.spv', b'\x03\x02\x23\x07AAAA'),
            )
            for api, build, rel, data in cases:
                with self.subTest(api=api):
                    base_src = self.tmp / f'{api}_copy_base'; (base_src / 'shaders').mkdir(parents=True)
                    (base_src / rel).write_bytes(data)
                    base_img = self.tmp / f'{api}_copy_RomFS.img'
                    romfs_image.pack(base_src, base_img)
                    dlc_src = self.tmp / f'{api}_copy_dlc'; (dlc_src / 'shaders').mkdir(parents=True)
                    (dlc_src / rel).write_bytes(data)
                    dlc_img = self.tmp / f'{api}_copy_aoc/1.img'; dlc_img.parent.mkdir(parents=True)
                    romfs_image.pack(dlc_src, dlc_img)
                    sh = self.tmp / f'{api}-copy-img'
                    roots = [nsp.rfs.Path(base_img), self.ex / 'ExeFS/main']
                    go = partial(build, sys.executable, REPO, roots, sh, {'WORK': str(self.tmp), 'PATH': ''}, logs, g, mac=True, provisional=False, dlc_roms=[dlc_img])
                    runs.clear()
                    go(); self.assertEqual(len(runs), 1)
                    copy_preserving_times(base_img)
                    copy_preserving_times(dlc_img)
                    go(); self.assertEqual(len(runs), 1)
                    self.redump(base_img); go(); self.assertEqual(len(runs), 2)
                    self.redump(dlc_img); go(); self.assertEqual(len(runs), 3)

    def test_equal_length_registered_base_image_and_loose_capture_rebuild(self):
        import romfs_image
        self.derive(); g = game.Game(self.pdir)
        logs = self.tmp / 'logs'; logs.mkdir(); runs = []
        def translate(cmd, log, **kw):
            api = Path(cmd[1]).stem.split('_')[0]
            out = Path(cmd[-1]) / api
            out.mkdir(parents=True, exist_ok=True)
            (out / f'{api}_shaders.metallib').write_bytes(b'library')
            (out / f'{api}_shaders.tsv').write_text('# table\n')
            Path(log).write_text('macosx: 1\n'); runs.append(cmd)
        with mock.patch.object(nsp, 'run', side_effect=translate), mock.patch.object(nsp, 'toolchain', return_value=()), \
             mock.patch.object(nsp.shutil, 'which', return_value='/glslangValidator'), \
             mock.patch.object(nsp.subprocess, 'run', return_value=mock.Mock(stdout='compiler', stderr='')):
            cases = (
                ('gl', nsp.build_gl_shaders, 'shaders/a.frag', b'#version 330\nvoid main(){int a=1;}\n', b'#version 330\nvoid main(){int b=2;}\n'),
                ('vk', nsp.build_vk_shaders, 'shaders/a.spv', b'\x03\x02\x23\x07AAAA', b'\x03\x02\x23\x07BBBB'),
            )
            for api, build, rel, first, second in cases:
                self.assertEqual(len(first), len(second))
                with self.subTest(api=api):
                    # 1. Registered packed base RomFS.img: equal-length replacement rebuilds once, then reuses
                    src = self.tmp / f'{api}_base_src'; (src / 'shaders').mkdir(parents=True)
                    (src / rel).write_bytes(first)
                    img = self.tmp / f'{api}_RomFS.img'
                    romfs_image.pack(src, img)
                    sh_img = self.tmp / f'{api}-base-img'
                    roots_img = [nsp.rfs.Path(img), self.ex / 'ExeFS/main']
                    go_img = partial(build, sys.executable, REPO, roots_img, sh_img, {'WORK': str(self.tmp), 'PATH': ''}, logs, g, mac=True, provisional=False)
                    runs.clear()
                    go_img(); self.assertEqual(len(runs), 1)
                    key1 = (sh_img / f'{api}.key').read_text()
                    go_img(); self.assertEqual(len(runs), 1)
                    (src / rel).write_bytes(second)
                    romfs_image.pack(src, img)
                    go_img(); self.assertEqual(len(runs), 2)
                    key2 = (sh_img / f'{api}.key').read_text()
                    self.assertNotEqual(key1, key2)
                    go_img(); self.assertEqual(len(runs), 2)

                    # 2. Registered loose root + loose capture: timestamp-only touch reuses; same-size edit (even same mtime) rebuilds once
                    loose = self.tmp / f'{api}_loose'; (loose / 'shaders').mkdir(parents=True)
                    cap = self.tmp / f'{api}_cap'; cap.mkdir(parents=True)
                    lp = loose / rel; lp.write_bytes(first)
                    cp = cap / Path(rel).name; cp.write_bytes(first)
                    sh_loose = self.tmp / f'{api}-loose-reg'
                    roots_loose = [loose, self.ex / 'ExeFS/main', cap]
                    go_loose = partial(build, sys.executable, REPO, roots_loose, sh_loose, {'WORK': str(self.tmp), 'PATH': ''}, logs, g, mac=True, provisional=False)
                    runs.clear()
                    go_loose(); self.assertEqual(len(runs), 1)
                    self.redump(lp); self.redump(cp)
                    go_loose(); self.assertEqual(len(runs), 1)   # timestamp-only touch with identical shader bytes reuses
                    st_lp = lp.stat()
                    lp.write_bytes(second)
                    os.utime(lp, ns=(st_lp.st_atime_ns, st_lp.st_mtime_ns))
                    go_loose(); self.assertEqual(len(runs), 2)   # same-size edit in loose root rebuilds once
                    go_loose(); self.assertEqual(len(runs), 2)
                    st_cp = cp.stat()
                    cp.write_bytes(second)
                    os.utime(cp, ns=(st_cp.st_atime_ns, st_cp.st_mtime_ns))
                    go_loose(); self.assertEqual(len(runs), 3)   # same-size edit in loose capture rebuilds once
                    go_loose(); self.assertEqual(len(runs), 3)

                    # 3. Provisional loose root: timestamp touch still invalidates
                    sh_prov = self.tmp / f'{api}-loose-prov'
                    go_prov = partial(build, sys.executable, REPO, [loose], sh_prov, {'WORK': str(self.tmp), 'PATH': ''}, logs, g, mac=True, provisional=True)
                    runs.clear()
                    go_prov(); self.assertEqual(len(runs), 1)
                    self.redump(lp)
                    go_prov(); self.assertEqual(len(runs), 2)

    def test_real_vulkan_stage_rebuilds_on_equal_length_base_image_edit(self):
        import romfs_image, struct, vk_shaders as vs
        def min_frag_spv(float_bits):
            words = [
                0x07230203, 0x00010000, 0, 11, 0,
                (2 << 16) | 17, 1,
                (3 << 16) | 14, 0, 1,
                (6 << 16) | 15, 4, 1, 0x6E69616D, 0, 9,
                (3 << 16) | 16, 1, 7,
                (4 << 16) | 71, 9, 30, 0,
                (2 << 16) | 19, 2,
                (3 << 16) | 33, 3, 2,
                (3 << 16) | 22, 4, 32,
                (4 << 16) | 23, 5, 4, 4,
                (4 << 16) | 43, 4, 6, float_bits,
                (7 << 16) | 44, 5, 7, 6, 6, 6, 6,
                (4 << 16) | 32, 8, 3, 5,
                (4 << 16) | 59, 8, 9, 3,
                (5 << 16) | 54, 2, 1, 0, 3,
                (2 << 16) | 248, 10,
                (3 << 16) | 62, 9, 7,
                (1 << 16) | 253,
                (1 << 16) | 56,
            ]
            return struct.pack(f'<{len(words)}I', *words)
        spv1, spv2 = min_frag_spv(0x3E800000), min_frag_spv(0x3F400000)
        self.assertEqual(len(spv1), len(spv2))
        key1 = hashlib.sha256(spv1).hexdigest()[:16]
        key2 = hashlib.sha256(spv2).hexdigest()[:16]
        self.derive(); g = game.Game(self.pdir)
        logs = self.tmp / 'logs'; logs.mkdir()
        src = self.tmp / 'real_vk_src'; (src / 'shaders').mkdir(parents=True)
        (src / 'shaders/s.spv').write_bytes(spv1)
        img = self.tmp / 'real_vk_RomFS.img'
        romfs_image.pack(src, img)
        sh = self.tmp / 'real_vk_sh'
        env = dict(os.environ, WORK=str(self.tmp))
        calls = []
        def run_vk(cmd, log, **kw):
            calls.append(cmd)
            def fake_metallib(msls, out_dir, sdk, extra):
                Path(out_dir).mkdir(parents=True, exist_ok=True)
                lib = Path(out_dir) / 'vk_shaders.metallib'
                lib.write_bytes(b'MTLB')
                return str(lib)
            argv = [str(x) for x in cmd[1:]]
            with mock.patch.object(sys, 'argv', argv), mock.patch.object(vs, 'metallib', side_effect=fake_metallib):
                vs.main()
            Path(log).write_text('macosx: 1\n')
        with mock.patch.object(nsp, 'run', side_effect=run_vk), mock.patch.object(nsp, 'toolchain', return_value=()):
            nsp.build_vk_shaders(sys.executable, REPO, [nsp.rfs.Path(img)], sh, env, logs, g, mac=True, provisional=False)
            self.assertEqual(len(calls), 1)
            tsv = (sh / 'vk/vk_shaders.tsv').read_text()
            self.assertIn(key1, tsv); self.assertNotIn(key2, tsv)
            (src / 'shaders/s.spv').write_bytes(spv2)
            romfs_image.pack(src, img)
            nsp.build_vk_shaders(sys.executable, REPO, [nsp.rfs.Path(img)], sh, env, logs, g, mac=True, provisional=False)
            self.assertEqual(len(calls), 2)
            tsv = (sh / 'vk/vk_shaders.tsv').read_text()
            self.assertIn(key2, tsv); self.assertNotIn(key1, tsv)
            nsp.build_vk_shaders(sys.executable, REPO, [nsp.rfs.Path(img)], sh, env, logs, g, mac=True, provisional=False)
            self.assertEqual(len(calls), 2)   # unchanged run reuses

    def test_vk_and_gl_fingerprints_exclude_profile_and_unrelated_tools_and_track_min_os(self):
        # Verify exact resolved tool sets against the real repo first.
        vk_rels = [str(p.relative_to(REPO)) for p in nsp.layer_tool_files(REPO, 'vk')]
        gl_rels = [str(p.relative_to(REPO)) for p in nsp.layer_tool_files(REPO, 'gl')]
        self.assertIn('dm/mac/min_os.mk', vk_rels)
        self.assertIn('dm/mac/min_os.mk', gl_rels)
        for name in ('decode.cpp', 'smolv.cpp', 'smolv.h'):
            self.assertIn(f'dm/gfx/tools/smolv/{name}', vk_rels)
        self.assertIn('dm/gfx/tools/mvgl.py', gl_rels)
        self.assertNotIn('dm/gfx/tools/mvgl.py', vk_rels)
        for rel in ('dm/gfx/tools/dmsh_build.py', 'dm/gfx/tools/dmsh_chain.lock', 'dm/games/game.py'):
            self.assertNotIn(rel, vk_rels)
            self.assertNotIn(rel, gl_rels)

        # Build a miniature editable repo copy to test warm hits and invalidations end-to-end.
        fake_repo = self.tmp / 'repo'
        for rel in set(vk_rels) | set(gl_rels) | {'dm/gfx/tools/dmsh_build.py', 'dm/gfx/tools/dmsh_chain.lock', 'dm/games/game.py'}:
            dst = fake_repo / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes((REPO / rel).read_bytes())

        self.derive(); g = game.Game(self.pdir)
        logs = self.tmp / 'logs'; logs.mkdir()
        runs = []
        env = {'WORK': str(self.tmp), 'PATH': ''}
        roots = [self.ex / 'RomFS']
        def translate(cmd, log, **kw):
            api = Path(cmd[1]).stem.split('_')[0]
            ios_out = Path(cmd[cmd.index('--ios') + 1]) if '--ios' in cmd else None
            mac_out = Path(cmd[2 + len(roots)])
            for target_root in [mac_out] + ([ios_out] if ios_out else []):
                out = target_root / api
                out.mkdir(parents=True, exist_ok=True)
                (out / f'{api}_shaders.metallib').write_bytes(b'library')
                (out / f'{api}_shaders.tsv').write_text('# table\n')
            Path(log).write_text('macosx: 1\niphoneos: 1\n')
            runs.append((api, '--fixed-function' in cmd, '--ios' in cmd))

        with mock.patch.object(nsp, 'run', side_effect=translate), mock.patch.object(nsp, 'toolchain', return_value=()), \
             mock.patch.object(nsp.shutil, 'which', return_value='/glslangValidator'), \
             mock.patch.object(nsp.subprocess, 'run', return_value=mock.Mock(stdout='compiler', stderr='')):
            for mac in (True, False):
                sh_vk = self.tmp / f'sh-vk-{mac}'
                sh_gl = self.tmp / f'sh-gl-{mac}'
                go_vk = partial(nsp.build_vk_shaders, sys.executable, fake_repo, roots, sh_vk, env, logs, g, mac=mac, provisional=False)
                go_gl = partial(nsp.build_gl_shaders, sys.executable, fake_repo, roots, sh_gl, env, logs, g, mac=mac, provisional=False)
                runs.clear()
                go_vk(); go_gl()
                self.assertEqual(len(runs), 2)

                # Editing profile files or unrelated NVN tools must keep both VK and GL warm.
                (g.dir / 'README.md').write_text('# changed note\n')
                (g.dir / 'usage.tsv').write_text('x\t1\n')
                (g.dir / 'game.tsv').write_text((g.dir / 'game.tsv').read_text() + '# comment\n')
                (fake_repo / 'dm/gfx/tools/dmsh_build.py').write_text('# unrelated edit\n')
                (fake_repo / 'dm/gfx/tools/dmsh_chain.lock').write_text('changed\n')
                (fake_repo / 'dm/games/game.py').write_text('# unrelated edit\n')
                go_vk(); go_gl()
                self.assertEqual(len(runs), 2)

                # Editing mvgl.py invalidates GL only; VK stays warm.
                mvgl = fake_repo / 'dm/gfx/tools/mvgl.py'
                mvgl.write_text(mvgl.read_text() + '\n# edit\n')
                go_vk(); self.assertEqual(len(runs), 2)
                go_gl(); self.assertEqual(len(runs), 3)

                # Editing dm/mac/min_os.mk invalidates both VK and GL.
                min_os = fake_repo / 'dm/mac/min_os.mk'
                min_os.write_text(min_os.read_text() + '\n# bump\n')
                go_vk(); go_gl()
                self.assertEqual(len(runs), 5)

                # Editing shared imported helper ios_metal.py invalidates both VK and GL.
                ios_metal = fake_repo / 'dm/ios/tools/ios_metal.py'
                ios_metal.write_text(ios_metal.read_text() + '\n# edit\n')
                go_vk(); go_gl()
                self.assertEqual(len(runs), 7)

                # Deleting an expected output forces a rebuild despite a matching stamp.
                missing = (sh_vk / 'vk/vk_shaders.tsv') if mac else (sh_vk / 'ios/vk/vk_shaders.metallib')
                missing.unlink()
                go_vk()
                self.assertEqual(len(runs), 8)

            # GL fixed-function toggle invalidates and reuses independently.
            sh_fx = self.tmp / 'sh-gl-fixed'
            runs.clear()
            nsp.build_gl_shaders(sys.executable, fake_repo, roots, sh_fx, env, logs, g, mac=True, provisional=False, fixed=False)
            nsp.build_gl_shaders(sys.executable, fake_repo, roots, sh_fx, env, logs, g, mac=True, provisional=False, fixed=False)
            self.assertEqual(len(runs), 1)
            nsp.build_gl_shaders(sys.executable, fake_repo, roots, sh_fx, env, logs, g, mac=True, provisional=False, fixed=True)
            nsp.build_gl_shaders(sys.executable, fake_repo, roots, sh_fx, env, logs, g, mac=True, provisional=False, fixed=True)
            self.assertEqual(len(runs), 2)
            self.assertEqual([r[1] for r in runs], [False, True])


class MacApp(Base):
    def test_packer_reports_reuse_and_first_pack_steps(self):
        t = self.tmp; out = t / 'Game.app'; packs = []
        def pack(cmd, log, env=None, on_line=None):
            if not on_line: return   # the launcher settings (dm/games/settings.py)
            packs.append(cmd)
            (out / 'Contents/MacOS').mkdir(parents=True, exist_ok=True)
            (out / 'Contents/MacOS/dmhost').write_bytes(b'host')
            if len(packs) == 1: on_line('step: launcher and host (clones of the game files)')
            on_line(f'app: {out}' + (', reused (inputs unchanged)' if len(packs) > 1 else ''))
        with mock.patch.object(nsp, 'run', side_effect=pack):
            for i in range(2):
                result = nsp.mac_app(sys.executable, REPO, out, TID, t, self.ex, t / 'patched', t / 'host', t / 'font', t / 'shader', None, 'vulkan', 'en-US',
                                     game.Game(self.src), 'Game', '1.0.0', 'org.nxnative.test', None, '', {}, t)
                self.assertIsNone(result)
                if i: nsp.PROG.end.assert_called_with('Game.app, reused (inputs unchanged)')
                else: nsp.PROG.set.assert_called_with(step='launcher and host (clones of the game files)')
        self.assertEqual(len(packs), 2)   # pack_app owns the reuse decision and sidecar key


class GlslcCapture(Base):
    def test_capture_minimum_rejects_short_boot_and_truncated_cache(self):
        logs = self.tmp / 'logs'; logs.mkdir()
        cap = self.ex / 'glslc_capture'; cap.mkdir()
        first, later = '0123456789abcdef.glslc', 'abcdef0123456789.glslc'
        blob = b'\x91\x68\x86\x19' + bytes(0x40) + (0x48).to_bytes(4, 'little')
        (cap / first).write_bytes(blob)
        (self.src / 'shader_map.tsv').write_text(f'pkg.bin\t0\tvertex\tkey\t/glslc_capture/{first}#GLSLC@0\n')
        with (self.src / 'game.tsv').open('a') as f:
            f.write('glslc_capture_route\t55\tf900:B\nglslc_capture_min\t2\n')
        calls = []
        def boot(host, patched, env, rd, log, secs, done):
            calls.append(env['DM_KEYS'])
            folder = Path(env['DM_GLSLC_CAPTURE']); folder.mkdir()
            (folder / first).write_bytes(blob)
            self.assertFalse(done())   # the old map is already covered, the new route has more to see
            log.write_text('booted\n')
            if len(calls) > 1: (folder / later).write_bytes(blob)
        def capture():
            with mock.patch.object(nsp, 'build_mac_host'), mock.patch.object(nsp, 'boot_mac', side_effect=boot):
                nsp.capture_glslc(REPO, {'v65536': self.ex}, 'v65536', self.tmp / 'patched', self.tmp / 'work', {}, logs, game.Game(self.src))
        with self.assertRaisesRegex(nsp.BuildError, 'captured only 1 run-time shaders.*at least 2'): capture()
        self.assertEqual(nsp.glslc_done(cap), {first})
        capture()
        capture()
        self.assertEqual(len(calls), 2)
        (cap / later).write_bytes(b'truncated')
        capture()
        self.assertEqual(calls, ['f900:B'] * 3)
        self.assertEqual(nsp.glslc_done(cap), {first, later})

    def test_capture_minimum_must_be_positive(self):
        base = (self.src / 'game.tsv').read_text()
        for value in ('0', '-1', 'two'):
            (self.src / 'game.tsv').write_text(base + f'glslc_capture_min\t{value}\n')
            with self.subTest(value=value), self.assertRaisesRegex(nsp.BuildError, 'glslc_capture_min'):
                nsp.capture_glslc(REPO, {}, 'v65536', None, self.tmp, {}, self.tmp, game.Game(self.src))

    def test_the_capture_boot_presses_a(self):   # Crash Team Racing Nitro-Fueled compiles its run-time programs only after its title screen has had a button press
        g = game.Game(self.src); ex = self.tmp / 'extract/v0'; (ex / 'RomFS').mkdir(parents=True); logs = self.tmp / 'logs'; logs.mkdir()
        out = bytearray(0x48); out[:4] = b'\x91\x68\x86\x19'; out[0x44:0x48] = (0x48).to_bytes(4, 'little')   # a whole GLSLC output: its magic and its own length
        seen = {}
        def boot(host, patched, henv, rd, log, secs, done):
            seen.update(henv); cap = Path(henv['DM_GLSLC_CAPTURE']); cap.mkdir(parents=True); (cap / '0123456789abcdef.glslc').write_bytes(out); return None
        with mock.patch.object(nsp, 'build_mac_host'), mock.patch.object(nsp, 'boot_mac', side_effect=boot), mock.patch.object(nsp, 'PROG'):
            nsp.capture_glslc(REPO, {'v0': ex}, 'v0', self.tmp / 'patched', self.tmp / 'work', {}, logs, g)
        self.assertEqual(seen['DM_KEYS'], nsp.GLSLC_KEYS)
        self.assertTrue(nsp.GLSLC_KEYS.startswith('5:A'))   # the first press comes well within the run (GLSLC_SECS)
        self.assertEqual(sorted(p.name for p in (ex / 'glslc_capture').iterdir()), ['0123456789abcdef.glslc'])

    def test_interactive_capture_uses_the_profile_route_and_requires_an_output(self):
        with (self.src / 'game.tsv').open('a') as f:
            f.write('glslc_capture_route\t75\t18:L+R,21:A\tRacer\n')
        logs = self.tmp / 'logs'; logs.mkdir()
        def boot(host, patched, env, rd, log, secs, done):
            self.assertEqual((secs, env['DM_KEYS'], env['DM_KBD']), (75, '18:L+R,21:A', 'Racer'))
            log.write_text('[RED] shader 0123456789abcdef is not in the shader map\n')
            return None
        with mock.patch.object(nsp, 'build_mac_host'), mock.patch.object(nsp, 'boot_mac', side_effect=boot):
            with self.assertRaisesRegex(nsp.BuildError, 'captured only 0'):
                nsp.capture_glslc(REPO, {'v65536': self.ex}, 'v65536', self.tmp / 'patched', self.tmp / 'work', {}, logs, game.Game(self.src))

    def test_capture_glslc_collects_supplemental_gl_shaders_and_skips_empty_ones(self):
        g = game.Game(self.src); ex = self.tmp / 'extract/v0'; (ex / 'RomFS').mkdir(parents=True); logs = self.tmp / 'logs'; logs.mkdir()
        out = bytearray(0x48); out[:4] = b'\x91\x68\x86\x19'; out[0x44:0x48] = (0x48).to_bytes(4, 'little')
        seen = {}
        def boot(host, patched, henv, rd, log, secs, done):
            seen.update(henv)
            cap = Path(henv['DM_GLSLC_CAPTURE']); cap.mkdir(parents=True)
            (cap / 'fe26ff659b48d300.glslc').write_bytes(out)
            gcap = Path(henv['DM_GL_CAPTURE'])
            (gcap / '5af104ec5292c8b1.vert').write_text('#version 330\nvoid main() {}\n')
            (gcap / 'b415201fc53812c3.frag').write_text('#version 330\nvoid main() {}\n')
            (gcap / 'e3b0c44298fc1c14.frag').write_bytes(b'')
            (gcap / '5af104ec5292c8b1.vert.123.tmp').write_text('partial')
            return None
        with mock.patch.object(nsp, 'build_mac_host'), mock.patch.object(nsp, 'boot_mac', side_effect=boot), mock.patch.object(nsp, 'PROG'):
            nsp.capture_glslc(REPO, {'v0': ex}, 'v0', self.tmp / 'patched', self.tmp / 'work', {}, logs, g, capture_gl=True)
        self.assertIn('DM_GL_CAPTURE', seen)
        self.assertNotIn('DM_GL_CAPTURE_COMPILER', seen)
        self.assertEqual(sorted(p.name for p in (ex / 'gl_capture').iterdir()), ['5af104ec5292c8b1.vert', 'b415201fc53812c3.frag'])
        self.assertEqual(nsp.capture_wanted(g, 'gl'), {'5af104ec5292c8b1.vert', 'b415201fc53812c3.frag'})
        self.assertFalse((ex / 'gl_capture.partial').exists())

    def test_capture_glslc_leaves_nvn_only_profile_without_gl_capture(self):
        g = game.Game(self.src); ex = self.tmp / 'extract/v0'; (ex / 'RomFS').mkdir(parents=True); logs = self.tmp / 'logs'; logs.mkdir()
        out = bytearray(0x48); out[:4] = b'\x91\x68\x86\x19'; out[0x44:0x48] = (0x48).to_bytes(4, 'little')
        def boot(host, patched, henv, rd, log, secs, done):
            cap = Path(henv['DM_GLSLC_CAPTURE']); cap.mkdir(parents=True)
            (cap / '0123456789abcdef.glslc').write_bytes(out)
            (Path(henv['DM_GL_CAPTURE']) / 'e3b0c44298fc1c14.frag').write_bytes(b'')
            return None
        with mock.patch.object(nsp, 'build_mac_host'), mock.patch.object(nsp, 'boot_mac', side_effect=boot), mock.patch.object(nsp, 'PROG'):
            nsp.capture_glslc(REPO, {'v0': ex}, 'v0', self.tmp / 'patched', self.tmp / 'work', {}, logs, g, capture_gl=True)
        self.assertFalse((ex / 'gl_capture').exists())
        self.assertFalse((ex / 'gl_capture.partial').exists())
        self.assertFalse((g.dir / 'gl_capture.tsv').exists())

    def test_capture_glslc_cleans_gl_partial_on_failure(self):
        g = game.Game(self.src); ex = self.tmp / 'extract/v0'; (ex / 'RomFS').mkdir(parents=True); logs = self.tmp / 'logs'; logs.mkdir()
        def boot(host, patched, henv, rd, log, secs, done):
            (Path(henv['DM_GL_CAPTURE']) / '5af104ec5292c8b1.vert').write_text('#version 330\nvoid main() {}\n')
            log.write_text('stopped\n')
            return 1
        with mock.patch.object(nsp, 'build_mac_host'), mock.patch.object(nsp, 'boot_mac', side_effect=boot), mock.patch.object(nsp, 'PROG'):
            with self.assertRaisesRegex(nsp.BuildError, 'captured only 0'):
                nsp.capture_glslc(REPO, {'v0': ex}, 'v0', self.tmp / 'patched', self.tmp / 'work', {}, logs, g, capture_gl=True)
        self.assertFalse((ex / 'gl_capture').exists())
        self.assertFalse((ex / 'gl_capture.partial').exists())
        self.assertFalse((g.dir / 'gl_capture.tsv').exists())

    def test_glslc_log_gl_detection_and_default_keys(self):
        log = self.tmp / 'glslc_capture.log'
        self.assertFalse(nsp.glslc_log_saw_gl_shaders(log))
        log.write_text('[dm] [gl] [RED] fragment shader e3b0c44298fc1c14 (0 bytes of GLSL) is not in the library (DM_GL_CAPTURE collects it)\n')
        self.assertFalse(nsp.glslc_log_saw_gl_shaders(log))
        log.write_text('[dm] [gl] [RED] vertex shader 5af104ec5292c8b1 (279 bytes of GLSL) is not in the library (DM_GL_CAPTURE collects it)\n')
        self.assertTrue(nsp.glslc_log_saw_gl_shaders(log))

        g = game.Game(self.src); ex = self.tmp / 'extract/v0'; (ex / 'RomFS').mkdir(parents=True); logs = self.tmp / 'logs'; logs.mkdir()
        seen = {}
        def boot(host, patched, henv, rd, blog, secs, done, *, group=False):
            seen.update(henv)
            (Path(henv['DM_GL_CAPTURE']) / '5af104ec5292c8b1.vert').write_text('#version 330\nvoid main() {}\n')
            return None
        with (mock.patch.object(nsp, 'require_glslang'), mock.patch.object(nsp, 'build_mac_host'),
              mock.patch.object(nsp, 'boot_mac', side_effect=boot), mock.patch.object(nsp, 'PROG'),
              mock.patch.object(nsp.subprocess, 'run', return_value=mock.Mock(returncode=1, stdout='', stderr=''))):
            cap = nsp.capture_shaders(REPO, ex, self.tmp / 'patched', self.tmp / 'work', {}, logs, g, 'gl', default_keys=nsp.GLSLC_KEYS)
        self.assertEqual(seen['DM_KEYS'], nsp.GLSLC_KEYS)
        self.assertEqual(nsp.record_gl_capture(g, cap, 'at run time'), ['5af104ec5292c8b1.vert'])
        self.assertEqual(nsp.capture_wanted(g, 'gl'), {'5af104ec5292c8b1.vert'})

        # An explicit gl_capture_route still takes precedence over default_keys.
        (self.src / 'game.tsv').write_text((self.src / 'game.tsv').read_text() + 'gl_capture_route\t24:Down,25:A\n')
        shutil.rmtree(ex / 'gl_capture')
        seen.clear()
        with (mock.patch.object(nsp, 'require_glslang'), mock.patch.object(nsp, 'build_mac_host'),
              mock.patch.object(nsp, 'boot_mac', side_effect=boot), mock.patch.object(nsp, 'PROG'),
              mock.patch.object(nsp.subprocess, 'run', return_value=mock.Mock(returncode=1, stdout='', stderr=''))):
            nsp.capture_shaders(REPO, ex, self.tmp / 'patched', self.tmp / 'work', {}, logs, game.Game(self.src), 'gl', default_keys=nsp.GLSLC_KEYS)
        self.assertEqual(seen['DM_KEYS'], '24:Down,25:A')

    def test_nvn_gl_recapture_default_keys_follow_own_profile(self):
        class Stop(Exception): pass
        dump = self.tmp / 'dump'; (dump / 'base/exefs').mkdir(parents=True); (dump / 'base/romfs').mkdir(parents=True)
        npdm = bytearray(0xa0); npdm[0:4] = b'META'; npdm[0xc] = 1
        npdm[0x70:0x78] = (0x80).to_bytes(4, 'little') + (0x20).to_bytes(4, 'little')
        npdm[0x80:0x84] = b'ACI0'; npdm[0x90:0x98] = TID.to_bytes(8, 'little')
        (dump / 'base/exefs/main.npdm').write_bytes(bytes(npdm))
        (dump / 'base/romfs/placeholder').write_bytes(b'x')
        (self.src / 'game.tsv').write_text((self.src / 'game.tsv').read_text() + 'ipa\tTest.ipa\n')
        src_stub = {'graphics': ('nvn', 'NVN'), 'glslc_capture': (False, ''), 'vk_capture': (False, ''),
                    'gl_capture': (False, ''), 'gl_fixed': (False, ''), 'ue_decode': (False, ''),
                    'oodle_packs': (False, ''), 'ue_legacy': (False, '')}

        def run_to_gl_capture(label, bid, *, preseed_derived=False, trigger_shader_only=False):
            work = self.tmp / f'work_{label}'
            nso(dump / 'base/exefs/main', bid)
            seen = {}
            def fake_extract(ex, ver, src, app, total=None):
                d = ex / ver; (d / 'ExeFS').mkdir(parents=True, exist_ok=True); (d / 'RomFS').mkdir(exist_ok=True)
                nso(d / 'ExeFS/main', bid)
                if preseed_derived:
                    pdir = work / 'profile' / f'{TID:016X}'
                    nsp.derive_profile(game.Game(self.src), pdir, ver, d, ['main'])
                    (pdir / 'gl_capture.tsv').write_text('5af104ec5292c8b1.vert\n')
                return d
            def fake_split(*a, **k):
                if trigger_shader_only:
                    a[11]()   # derive_dlc -> derive_shader_tables sets derived on a registered shader-only build
                return 'pkey'
            def fake_capture(*a, **k):
                seen['default_keys'] = k.get('default_keys', '')
                return work / 'extract/v0/gl_capture'
            args = nsp.parse_args([str(dump), '--platform', 'mac', '--work-dir', str(work), '--title-id', f'{TID:016X}'])
            with mock.patch.dict(os.environ, {'DM_GAMES_DIR': str(self.tmp / 'games')}), \
                 mock.patch.multiple(
                     nsp, find_repo=mock.Mock(return_value=REPO), WORK_DIR='', PROD_KEYS='', PROFILE_OUT='',
                     apple_silicon=mock.Mock(return_value=True), check_prereqs=mock.Mock(), check_metal=mock.Mock(),
                     extract_dump=mock.Mock(side_effect=fake_extract), check_formats=mock.Mock(),
                     check_versions_aarch64=mock.Mock(), build_sources=mock.Mock(return_value=src_stub),
                     extract_aoc=mock.Mock(return_value=None), rewrite=mock.Mock(side_effect=lambda *a, **k: a[6]),
                     chain_header=mock.Mock(), split_shaders=mock.Mock(side_effect=fake_split),
                     build_shaders=mock.Mock(return_value=work / 'shader'),
                     capture_shaders=mock.Mock(side_effect=fake_capture),
                     record_gl_capture=mock.Mock(side_effect=AssertionError('should not overwrite existing gl_capture.tsv')),
                     build_gl_shaders=mock.Mock(side_effect=Stop()),
                     ask=mock.Mock(side_effect=AssertionError('asked')),
                 ):
                with self.assertRaises(Stop): nsp.main(args)
            return seen

        # Derived build (own=True) whose generated gl_capture.tsv survived a fresh extraction still gets GLSLC_KEYS.
        got_derived = run_to_gl_capture('derived', BID2, preseed_derived=True)
        self.assertEqual(got_derived['default_keys'], nsp.GLSLC_KEYS)

        # Registered build (own=False) that derives shader-only tables mid-split keeps empty default_keys.
        (self.src / 'gl_capture.tsv').write_text('5af104ec5292c8b1.vert\n')
        got_shader_only = run_to_gl_capture('shader_only', BID, trigger_shader_only=True)
        self.assertEqual(got_shader_only['default_keys'], '')


class GlslcCacheCoverage(Base):
    KEY = '0123456789abcdef'

    def capture(self, rc=None, observed=True, required=False, partial=False, capture_error=False):
        work, logs = self.tmp / 'work', self.tmp / 'logs'; logs.mkdir(exist_ok=True)
        def boot(host, patched, env, rd, log, secs, done):
            shmap = Path(env['DM_NVN_SHMAP'])
            if required:
                self.assertEqual(shmap, self.src / 'shader_map.tsv')
            else:
                self.assertEqual(shmap.read_text(), '# GLSLC capture: observe submitted shaders\n')
            if partial:
                cap = Path(env['DM_GLSLC_CAPTURE'])
                cap.mkdir()
                (cap / 'aaaaaaaaaaaaaaaa.glslc').write_bytes(b'partial output')
            text = f'[dm] [nvn-mtl] [RED] shader {self.KEY} is not in the shader map\n' if observed else ''
            if capture_error:
                text += '[dm] [RED] glslc: unknown output header\n'
            log.write_text(text)
            return rc
        with mock.patch.object(nsp, 'build_mac_host', return_value=work / 'dmhost'), mock.patch.object(nsp, 'boot_mac', side_effect=boot):
            return nsp.capture_glslc(REPO, {'v65536': self.ex}, 'v65536', work / 'patched', work, {}, logs, game.Game(self.src))

    def test_surviving_boot_defers_to_offline_coverage(self):
        observed = self.capture()
        self.assertEqual(observed, {self.KEY})
        (self.src / 'shader_map.tsv').write_text(f'pkg.bin\t0\tvertex\t{self.KEY}\t/cache#GLSLC@0x80\n')
        nsp.check_glslc_coverage(observed, game.Game(self.src))

    def test_empty_capture_still_fails_without_boot_evidence(self):
        for rc in (139, 0):
            with self.subTest(rc=rc), self.assertRaisesRegex(nsp.BuildError, 'captured only 0'):
                self.capture(rc=rc)
        for kwargs in ({'observed': False}, {'partial': True}, {'capture_error': True}):
            with self.subTest(**kwargs), self.assertRaisesRegex(nsp.BuildError, 'captured only 0'):
                self.capture(**kwargs)

    def test_registered_capture_requirements_are_not_relaxed(self):
        (self.src / 'shader_map.tsv').write_text(f'pkg.bin\t0\tvertex\t{self.KEY}\t/glslc_capture/aaaaaaaaaaaaaaaa.glslc#GLSLC@0x0\n')
        with self.assertRaisesRegex(nsp.BuildError, 'profile needs 1'):
            self.capture(required=True)

    def test_missing_offline_key_and_no_observations_fail(self):
        for observed, msg in (({self.KEY}, 'observed shaders absent'), (set(), 'no submitted shader keys')):
            with self.subTest(observed=observed), self.assertRaisesRegex(nsp.BuildError, msg):
                nsp.check_glslc_coverage(observed, game.Game(self.src))


class JitBootDone(unittest.TestCase):
    def test_needs_the_boot_code_and_ten_seconds_with_nothing_new(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.object(nsp.time, 'time', return_value=100.0) as now:
            part = Path(t); done = nsp.jit_boot_done(part)
            self.assertFalse(done())   # nothing captured yet
            (part / 'small.jit').write_bytes(b'x'); now.return_value = 200.0
            self.assertFalse(done())   # a request, but not the boot code
            (part / 'boot.jit').write_bytes(bytes((1 << 20) + 1)); now.return_value = 201.0
            self.assertFalse(done())   # the boot code, just now
            now.return_value = 211.0
            self.assertFalse(done())
            now.return_value = 211.5
            self.assertTrue(done())
            (part / 'late.jit').write_bytes(b'x')
            self.assertFalse(done())   # something new starts the wait again


class ShaderToolFiles(Base):
    def test_the_chain_is_keyed_without_the_profile_loader(self):   # shader_profile_key has what the loader returns; its bytes restored every library for a launcher setting
        files = {p.relative_to(REPO).as_posix() for p in nsp.chain_files(REPO)}
        self.assertNotIn(nsp.PROFILE_LOADER, files)
        self.assertLessEqual({f'dm/gfx/tools/{n}' for n in ('dmsh_build.py', 'dmsh_chain.py', 'dmsh_rewrite.py', 'dmsh_facts.py', 'dmsh_chain.lock')} | {'dm/ios/tools/ios_metal.py'}, files)


class ShaderProfileKey(Base):   # the shader step's key takes the profile's shader inputs (dmsh_chain.py --inputs), not every file's bytes
    def key(self):
        env = dict(os.environ, DM_GAME=f'{TID:016X}', DM_GAMES_DIR=str(self.tmp / 'games'))
        return nsp.fingerprint(nsp.shader_profile_key(sys.executable, REPO, env, game.Game(self.src)))

    def test_files_no_shader_build_reads_keep_the_key(self):   # a note edit used to restore every library
        before = self.key()
        (self.src / 'README.md').write_text('# a note\n')
        (self.src / 'pso_manifest.tsv').write_text('S\tk2\tpixel\n')
        (self.src / 'game.tsv').write_text((self.src / 'game.tsv').read_text() + 'pad_layout\tfull\n')
        self.assertEqual(self.key(), before)

    def test_shader_inputs_change_the_key(self):
        changes = {
            'shader map': lambda: (self.src / 'shader_map.tsv').write_text('# registered\npkg.bin\t0\tvertex\tother\tx\n'),
            'geo_mesh.tsv': lambda: (self.src / 'geo_mesh.tsv').write_text('a\tb\n'),
            'an nvn_ key': lambda: (self.src / 'game.tsv').write_text((self.src / 'game.tsv').read_text() + 'nvn_test\ton\n'),
        }
        for what, change in changes.items():
            with self.subTest(what):
                before = self.key(); change(); self.assertNotEqual(self.key(), before)

    def test_the_loader_counts_by_what_it_returns(self):
        repo = self.tmp / 'repo'; loader = repo / nsp.PROFILE_LOADER
        for f in ('dm/gfx/tools/dmsh_chain.py', nsp.PROFILE_LOADER): (repo / f).parent.mkdir(parents=True, exist_ok=True); shutil.copyfile(REPO / f, repo / f)
        (self.src / 'game.tsv').write_text((self.src / 'game.tsv').read_text() + 'nvn_test\ton\n')
        env = dict(os.environ, DM_GAME=f'{TID:016X}', DM_GAMES_DIR=str(self.tmp / 'games'), PYTHONDONTWRITEBYTECODE='1')
        def key(): return nsp.shader_profile_key(sys.executable, repo, env, game.Game(self.src))
        before = key(); self.assertEqual(before[0], 'shader inputs')
        loader.write_text(loader.read_text() + '\nNEW_LAUNCHER_SETTING = 1\n'); self.assertEqual(key(), before)
        loader.write_text(loader.read_text() + '\ndef load(name=None, first=load):\n    g = first(name); g.rows = [(k, v) for k, v in g.rows if k != "nvn_test"]; return g\n')
        self.assertNotEqual(key(), before)
        loader.write_text('broken('); self.assertIn(loader, key()[1])   # no digest: the loader's bytes count



class BuildSources(unittest.TestCase):   # profile_guess.py build_sources reads the head of every file of the RomFS: 19 s of every build of Ocarina of Time, kept beside the image
    def setUp(self):
        self.t = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.t)
        self.game = self.t / 'v0'; (self.game / 'ExeFS').mkdir(parents=True)
        (self.game / 'ExeFS/main').write_bytes(b'code'); (self.game / 'RomFS.img').write_bytes(b'image')
        self.reader = self.t / 'reader.py'; self.reader.write_text('# the readers\n')
        self.calls, self.src = [], {'graphics': ('nvn', 'main imports nvnBootstrapLoader'), 'glslc_capture': (False, ''), 'ue_decode': (0, 'no shader code archive'), 'modules': (['main'], '')}
        def read(exefs, romfs, mods, *, captured_gl, graphics=''): self.calls.append((exefs, romfs, list(mods), captured_gl, graphics)); return dict(self.src)
        for patch in (mock.patch.object(nsp, 'pg', mock.Mock(build_sources=read)), mock.patch.object(nsp, 'python_tool_files', lambda *a: [self.reader])):
            patch.start(); self.addCleanup(patch.stop)

    def sources(self, mods=('main',)): return nsp.build_sources(REPO, self.game, list(mods))

    def test_kept_while_the_image_the_modules_and_the_readers_are_the_same(self):
        self.assertEqual(self.sources(), self.src)
        self.assertEqual(self.calls, [(self.game / 'ExeFS', nsp.rfs.source(self.game), ['main'], False, '')])
        got = self.sources(); self.assertEqual(len(self.calls), 1)   # from RomFS.img.sources
        self.assertEqual(got, self.src); self.assertEqual(got['graphics'][0], 'nvn'); self.assertIs(got['glslc_capture'][0], False)
        changes = (lambda: (self.game / 'RomFS.img').write_bytes(b'another image'), lambda: (self.game / 'ExeFS/main').write_bytes(b'c0de'),
                   lambda: (self.game / 'ExeFS/subsdk0').write_bytes(b'more'), lambda: self.reader.write_text('# other readers\n'),
                   lambda: (self.game / 'RomFS.img.sources').write_text('not what it wrote'))
        for n, change in enumerate(changes, 2):
            with self.subTest(change=n):
                change(); self.assertEqual(self.sources(), self.src); self.assertEqual(len(self.calls), n)
                self.sources(); self.assertEqual(len(self.calls), n)
        self.sources(('main', 'sdk')); self.assertEqual(len(self.calls), 7)   # the modules the profile loads
        st = (self.game / 'RomFS.img').stat(); os.utime(self.game / 'RomFS.img', ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))   # the image written again, the same size
        self.sources(('main', 'sdk')); self.assertEqual(len(self.calls), 8)

    def test_capture_evidence_invalidates_the_memo(self):
        self.sources()
        for _ in range(2):
            nsp.build_sources(REPO, self.game, ['main'], captured_gl=True)
        for _ in range(2):
            nsp.build_sources(REPO, self.game, ['main'], graphics='vulkan')
        self.assertEqual([(call[3], call[4]) for call in self.calls], [(False, ''), (True, ''), (False, 'vulkan')])

    def test_a_romfs_folder_is_read_each_time(self):
        (self.game / 'RomFS.img').unlink(); (self.game / 'RomFS').mkdir()
        self.sources(); self.sources(); self.assertEqual(len(self.calls), 2)
        self.assertEqual(sorted(p.name for p in self.game.iterdir()), ['ExeFS', 'RomFS'])

    def test_what_json_does_not_give_back_is_not_kept(self):
        self.src['nro_imports'] = (frozenset({'glslcCompile'}), '')
        self.assertEqual(self.sources(), self.src); self.assertEqual(self.sources(), self.src); self.assertEqual(len(self.calls), 2)
        self.assertFalse((self.game / 'RomFS.img.sources').exists())


class DlcDecoderSources(unittest.TestCase):
    """DLC decoder-archive discovery works for both .img and directory DLC, caches outside aoc/, and wires DM_OODLE_HOST into split_shaders."""

    def setUp(self):
        self.t = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.t)
        self.work = self.t / 'work'; self.work.mkdir()
        self.game = self.work / 'extract/v0'; (self.game / 'ExeFS').mkdir(parents=True)
        (self.game / 'ExeFS/main').write_bytes(b'code')
        self.aoc = self.work / 'aoc'; self.aoc.mkdir()
        self.reader = self.t / 'reader.py'; self.reader.write_text('# readers\n')

    @staticmethod
    def _forge(ver):
        return b'scimitar\0' + ver.to_bytes(4, 'little') + bytes(16)

    def _pack_dlc(self, name, files):
        import romfs_image
        src = self.t / f'src_{name}'; src.mkdir(parents=True, exist_ok=True)
        for rel, data in files.items():
            p = src / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(data)
        img = self.aoc / name
        romfs_image.pack(src, img)
        return img

    def test_image_dlc_cached_outside_aoc_and_invalidated(self):
        img = self._pack_dlc('1.img', {'ACB/DataNX.forge': self._forge(25)})
        before = sorted(p.name for p in self.aoc.iterdir())
        calls = []
        real = profile_guess.decoder_sources
        def spy(roots, mains=()): calls.append((list(roots), list(mains))); return real(roots, mains=mains)
        with mock.patch.object(nsp.pg, 'decoder_sources', side_effect=spy), \
             mock.patch.object(nsp, 'python_tool_files', lambda *a: [self.reader]):
            got = nsp.dlc_decoder_sources(REPO, self.work, self.game, [img])
            self.assertTrue(got['oodle_packs'][0], got)
            self.assertEqual(len(calls), 1)
            self.assertEqual(sorted(p.name for p in self.aoc.iterdir()), before)   # memo must not sit inside aoc/
            self.assertTrue((self.work / 'aoc.sources').is_file())
            self.assertEqual(nsp.dlc_decoder_sources(REPO, self.work, self.game, [img]), got)
            self.assertEqual(len(calls), 1)   # cache hit
            changes = (
                lambda: self._pack_dlc('1.img', {'ACB/DataNX.forge': self._forge(25), 'extra.bin': b'1'}),
                lambda: os.utime(img, ns=(img.stat().st_atime_ns, img.stat().st_mtime_ns + 1_000_000_000)),
                lambda: (self.game / 'ExeFS/main').write_bytes(b'c0de'),
                lambda: self.reader.write_text('# readers v2\n'),
                lambda: (self.work / 'aoc.sources').write_text('corrupt'),
            )
            for n, change in enumerate(changes, 2):
                with self.subTest(change=n):
                    change()
                    nsp.dlc_decoder_sources(REPO, self.work, self.game, [img])
                    self.assertEqual(len(calls), n)
            img2 = self._pack_dlc('2.img', {'ACR/placeholder.txt': b'x'})
            nsp.dlc_decoder_sources(REPO, self.work, self.game, [img, img2])
            self.assertEqual(len(calls), 7)

    def test_directory_dlc_read_each_time_without_writing_cache(self):
        dlc_dir = self.aoc / '1'; (dlc_dir / 'ACB').mkdir(parents=True)
        (dlc_dir / 'ACB/DataNX.forge').write_bytes(self._forge(25))
        calls = []
        real = profile_guess.decoder_sources
        def spy(roots, mains=()): calls.append(list(roots)); return real(roots, mains=mains)
        with mock.patch.object(nsp.pg, 'decoder_sources', side_effect=spy):
            self.assertTrue(nsp.dlc_decoder_sources(REPO, self.work, self.game, [dlc_dir])['oodle_packs'][0])
            self.assertTrue(nsp.dlc_decoder_sources(REPO, self.work, self.game, [dlc_dir])['oodle_packs'][0])
        self.assertEqual(len(calls), 2)
        self.assertFalse((self.work / 'aoc.sources').exists())

    def test_main_enables_oodle_host_from_image_or_directory_dlc(self):
        class Stop(Exception): pass
        dump = self.t / 'dump'; (dump / 'base/exefs').mkdir(parents=True); (dump / 'base/romfs').mkdir(parents=True)
        (dump / 'base/exefs/main').write_bytes(b'NSO0' + bytes(0x80))
        npdm = bytearray(0xa0); npdm[0:4] = b'META'; npdm[0xc] = 1
        npdm[0x70:0x78] = (0x80).to_bytes(4, 'little') + (0x20).to_bytes(4, 'little')
        npdm[0x80:0x84] = b'ACI0'; npdm[0x90:0x98] = TID.to_bytes(8, 'little')
        (dump / 'base/exefs/main.npdm').write_bytes(bytes(npdm))
        (dump / 'base/romfs/placeholder').write_bytes(b'x')
        prof_dir = self.t / 'profiles' / f'{TID:016X}'; prof_dir.mkdir(parents=True)
        (prof_dir / 'game.tsv').write_text(f'title_id\t{TID:016X}\nname\tTest Game\nipa\tTest.ipa\nmodules\tmain\nbuild\tv0\t1.0\tmain={BID}\nshader_versions\tv0\n')
        g = game.Game(prof_dir)

        def run_to_split(dlc_setup, base_oodle=False):
            work = self.t / f'run_{len(os.listdir(self.t))}'
            aoc = work / 'aoc'; aoc.mkdir(parents=True)
            dlc_setup(aoc)
            said, captured = [], {}
            def fake_extract(ex, ver, src, app, total=None):
                d = ex / ver; (d / 'ExeFS').mkdir(parents=True, exist_ok=True); (d / 'RomFS').mkdir(exist_ok=True)
                nso(d / 'ExeFS/main', BID); return d
            def fake_split(*a, **k):
                captured['oodle'] = a[9]
                captured['oodle_env'] = a[9]() if a[9] else None
                captured['modules'] = k['modules']
                captured['dlc_roms'] = a[10]
                raise Stop()
            src_stub = {'graphics': ('nvn', 'NVN'), 'glslc_capture': (False, ''), 'vk_capture': (False, ''),
                        'gl_capture': (False, ''), 'gl_fixed': (False, ''), 'ue_decode': (False, ''),
                        'oodle_packs': (base_oodle, 'base oodle' if base_oodle else ''), 'ue_legacy': (False, '')}
            args = nsp.parse_args([str(dump), '--platform', 'mac', '--work-dir', str(work), '--title-id', f'{TID:016X}'])
            with mock.patch.dict(os.environ, {'DM_GAMES_DIR': str(self.t / 'profiles')}), \
                 mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'WORK_DIR', ''), \
                 mock.patch.object(nsp, 'PROD_KEYS', ''), mock.patch.object(nsp, 'apple_silicon', return_value=True), \
                 mock.patch.object(nsp, 'check_prereqs'), mock.patch.object(nsp, 'check_metal'), \
                 mock.patch.object(nsp, 'extract_dump', side_effect=fake_extract), mock.patch.object(nsp, 'check_formats'), \
                 mock.patch.object(nsp, 'check_versions_aarch64'), mock.patch.object(nsp, 'build_mismatch', return_value=[]), \
                 mock.patch.object(nsp, 'build_sources', return_value=src_stub), mock.patch.object(nsp, 'extract_aoc', return_value=aoc), \
                 mock.patch.object(nsp, 'rewrite', return_value=g), mock.patch.object(nsp, 'chain_header'), \
                 mock.patch.object(nsp, 'build_mac_host', return_value=work / 'tools/dmhost') as build_host, \
                 mock.patch.object(nsp, 'split_shaders', side_effect=fake_split), \
                 mock.patch.object(nsp, 'say', side_effect=said.append), \
                 mock.patch.object(nsp, 'ask', side_effect=AssertionError('asked')):
                with self.assertRaises(Stop): nsp.main(args)
            return captured, said, build_host

        import romfs_image
        def make_img(ver):
            def setup(aoc):
                src = aoc.parent / 'tmp_src'; (src / 'ACB').mkdir(parents=True)
                (src / 'ACB/DataNX.forge').write_bytes(self._forge(ver))
                romfs_image.pack(src, aoc / '1.img')
            return setup
        def make_dir(ver):
            def setup(aoc):
                (aoc / '1/ACB').mkdir(parents=True)
                (aoc / '1/ACB/DataNX.forge').write_bytes(self._forge(ver))
            return setup

        for label, setup in (('img-v25', make_img(25)), ('dir-v25', make_dir(25))):
            with self.subTest(case=label):
                cap, said, build_host = run_to_split(setup)
                self.assertIsNotNone(cap['oodle'])
                self.assertEqual(Path(cap['oodle_env']['DM_OODLE_HOST']).name, 'dmhost')
                self.assertEqual(cap['oodle_env']['DM_OODLE_MODULES'], str(cap['modules']))
                build_host.assert_called_once()
                self.assertTrue(any(s.startswith('DLC: 1 Anvil forge(s)') for s in said), said)

        for label, setup in (('img-v27-lzo', make_img(27)), ('dir-v27-lzo', make_dir(27))):
            with self.subTest(case=label):
                cap, said, _ = run_to_split(setup)
                self.assertIsNone(cap['oodle'])
                self.assertFalse(any(s.startswith('DLC: ') for s in said), said)

        with mock.patch.object(nsp, 'dlc_decoder_sources', side_effect=AssertionError('should not scan DLC when base already triggers Oodle')):
            cap, _, _ = run_to_split(make_img(25), base_oodle=True)
            self.assertIsNotNone(cap['oodle'])


class StreamedFingerprints(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)

    def _ref_files_fp(self, paths):
        h = hashlib.sha256()
        h.update(b'\0files\0')
        for p in map(nsp.rfs.Path, paths):
            h.update(p.name.encode() + b'\0')
            try: h.update(hashlib.sha256(p.read_bytes()).digest())
            except OSError: h.update(b'missing')
        return h.hexdigest()

    def test_streamed_fingerprint_matches_whole_file_and_missing_error_handling(self):
        import romfs_image
        empty = self.tmp / 'empty.bin'; empty.write_bytes(b'')
        loose = self.tmp / 'loose.bin'; loose.write_bytes(b'hello-' * 500000)
        missing = self.tmp / 'does_not_exist.bin'
        src = self.tmp / 'rsrc'; src.mkdir()
        (src / 'in_img.bin').write_bytes(b'romfs-data-' * 120000)
        (src / 'img_empty.bin').write_bytes(b'')
        img = self.tmp / 'RomFS.img'; romfs_image.pack(src, img)
        paths = [empty, missing, loose, nsp.rfs.Path(img / 'in_img.bin'), nsp.rfs.Path(img / 'img_empty.bin'), nsp.rfs.Path(img / 'missing.bin')]
        self.assertEqual(nsp.fingerprint(('files', paths)), self._ref_files_fp(paths))

        # An OSError mid-stream must still produce the exact missing-file digest without corrupting the outer hash.
        expected_missing = self._ref_files_fp([self.tmp / 'nonexistent' / loose.name])
        class FailingStream:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n): raise OSError('disk read error')
        with mock.patch.object(nsp.rfs, 'open', return_value=FailingStream()):
            self.assertEqual(nsp.fingerprint(('files', [loose])), expected_missing)

    def test_streamed_fingerprint_has_bounded_peak_allocation(self):
        big = self.tmp / 'big.bin'
        big.write_bytes(b'x' * (6 << 20))
        tracemalloc.start()
        try:
            tracemalloc.clear_traces()
            digest = nsp.fingerprint(('files', [big]))
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertEqual(digest, self._ref_files_fp([big]))
        self.assertLess(peak, 3 << 20)


class ExtractAocCleanup(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)
        self.work = self.tmp / 'work'; self.work.mkdir()
        self.logs = self.tmp / 'logs'; self.logs.mkdir()

    def _make_img(self, dst):
        import romfs_image
        src = self.tmp / f'src_{dst.stem}_{len(list(self.tmp.iterdir()))}'
        src.mkdir(parents=True)
        (src / 'dlc.bin').write_bytes(b'dlc-data')
        dst.parent.mkdir(parents=True, exist_ok=True)
        romfs_image.pack(src, dst)

    def test_removed_dlc_retires_cached_aoc_and_keeps_external_dlc(self):
        app = 0x0100000000000000
        tid = app + 0x1001
        dlc_nsp = self.tmp / 'dlc1.nsp'; dlc_nsp.write_bytes(b'nsp-dlc-1')
        ext_dir = self.tmp / 'ext_dlc'; self._make_img(ext_dir / '1.img')

        def fake_run(cmd, log, **kw):
            self._make_img(Path(cmd[4]))

        with mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'say'), \
             mock.patch.object(nsp, 'run', side_effect=fake_run):
            ext_out = nsp.stage_external_dlc(self.work, ext_dir)
            self.assertEqual(ext_out, self.work / 'external-dlc/aoc')

            out = nsp.extract_aoc(Path('nx'), Path('keys'), REPO, self.work, app, {'dlc': [(tid, 0, dlc_nsp)]}, self.logs)
            self.assertEqual(out, self.work / 'aoc')
            self.assertTrue((self.work / 'aoc/1.img').is_file())
            self.assertTrue((self.work / 'aoc.key').is_file())

            # Seed leftover partials and decoder source memo alongside work/aoc.
            (self.work / 'aoc.partial').mkdir()
            (self.work / 'aoc.old.partial').mkdir()
            (self.work / 'aoc.sources').write_text('stale\n')

            # Source rebuild with 0 DLC removes all cached DLC artifacts and does not touch external-dlc.
            res = nsp.extract_aoc(Path('nx'), Path('keys'), REPO, self.work, app, {'dlc': []}, self.logs)
            self.assertIsNone(res)
            for stale in ('aoc', 'aoc.key', 'aoc.partial', 'aoc.old.partial', 'aoc.sources'):
                self.assertFalse((self.work / stale).exists(), stale)
            self.assertTrue((self.work / 'external-dlc/aoc/1.img').is_file())

            # Subsequent existing-build repack sees no ghost DLC.
            repack = nsp.extract_aoc(Path('nx'), Path('keys'), REPO, self.work, app, {'extracted': True, 'dlc': []}, self.logs)
            self.assertIsNone(repack)

    def test_nup_and_dump_pack_dlc_clear_stale_nsp_key(self):
        app = 0x0100000000000000
        tid = app + 0x1001
        with mock.patch.object(nsp, 'PROG', mock.Mock()):
            (self.work / 'aoc.key').write_text('stale-nsp-key\n')
            with mock.patch.object(nsp.pack_nup, 'pack_dlc') as pack_nup_dlc:
                out = nsp.extract_aoc(Path('nx'), Path('keys'), REPO, self.work, app, {'nup': object(), 'dlc': [(tid, 0, 'k')]}, self.logs)
            self.assertEqual(out, self.work / 'aoc')
            pack_nup_dlc.assert_called_once()
            self.assertFalse((self.work / 'aoc.key').exists())

            (self.work / 'aoc.key').write_text('stale-nsp-key\n')
            with mock.patch.object(nsp.pack_dump, 'pack_dlc') as pack_dump_dlc:
                out = nsp.extract_aoc(Path('nx'), Path('keys'), REPO, self.work, app, {'dump': True, 'dlc': [(tid, 0, [])]}, self.logs)
            self.assertEqual(out, self.work / 'aoc')
            pack_dump_dlc.assert_called_once()
            self.assertFalse((self.work / 'aoc.key').exists())


class CheckFormatsStamp(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)

    def _pack_zs(self, name, payload):
        import romfs_image
        src = self.tmp / f'src_{name}'; src.mkdir()
        (src / 'a.zs').write_bytes(payload)
        img = self.tmp / f'{name}.img'
        romfs_image.pack(src, img)
        return img

    def test_same_size_and_mtime_replacement_invalidates_stamp(self):
        import romfs_image
        vdir = self.tmp / 'v0'; vdir.mkdir()
        img = vdir / 'RomFS.img'
        good = self._pack_zs('good', b'\x28\xb5\x2f\xfd' + b'x' * 28)
        bad = self._pack_zs('bad', b'\x00\x00\x00\x00' + b'x' * 28)
        shutil.copyfile(good, img)
        orig_st = img.stat()
        stamp = vdir / 'RomFS.img.formats'

        with mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'ALLOW_DAMAGED', False):
            with mock.patch.object(romfs_image, 'format_mismatches', wraps=romfs_image.format_mismatches) as fm:
                nsp.check_formats({'v0': vdir})
                self.assertEqual(fm.call_count, 1)
                self.assertEqual(stamp.read_text().splitlines()[0], json.dumps(romfs_image.file_identity(img)))
                # Unchanged image reuses the stamp without rescanning.
                nsp.check_formats({'v0': vdir})
                self.assertEqual(fm.call_count, 1)

            # Replace with damaged image of identical size and identical mtime_ns.
            os.utime(bad, ns=(orig_st.st_atime_ns, orig_st.st_mtime_ns))
            os.replace(bad, img)
            new_st = img.stat()
            self.assertEqual(new_st.st_size, orig_st.st_size)
            self.assertEqual(new_st.st_mtime_ns, orig_st.st_mtime_ns)
            with self.assertRaisesRegex(nsp.BuildError, r'v0: 1 file'):
                nsp.check_formats({'v0': vdir})

    def test_legacy_and_malformed_stamps_trigger_rescan(self):
        import romfs_image
        vdir = self.tmp / 'v0_malformed'; vdir.mkdir()
        img = vdir / 'RomFS.img'
        shutil.copyfile(self._pack_zs('good2', b'\x28\xb5\x2f\xfd' + b'y' * 28), img)
        st = img.stat()
        ident = json.dumps(romfs_image.file_identity(img))
        stamp = vdir / 'RomFS.img.formats'

        for label, body in (
            ('legacy', f'{st.st_size} {st.st_mtime_ns}\n'),
            ('truncated_cols', f'{ident}\na.zs\t32\n'),
            ('bad_size', f'{ident}\na.zs\tnotanint\t0000\n'),
            ('bad_hex', f'{ident}\na.zs\t32\tzzzz\n'),
        ):
            with self.subTest(label=label):
                stamp.write_text(body)
                with mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'ALLOW_DAMAGED', False), \
                     mock.patch.object(romfs_image, 'format_mismatches', wraps=romfs_image.format_mismatches) as fm:
                    nsp.check_formats({'v0': vdir})
                    self.assertEqual(fm.call_count, 1)
                self.assertEqual(stamp.read_text(), f'{ident}\n')

    def test_image_changed_mid_scan_fails_without_stamping(self):
        import romfs_image
        vdir = self.tmp / 'v0_race'; vdir.mkdir()
        img = vdir / 'RomFS.img'
        shutil.copyfile(self._pack_zs('good3', b'\x28\xb5\x2f\xfd' + b'z' * 28), img)
        replacement = self._pack_zs('rep3', b'\x00\x00\x00\x00' + b'z' * 28)
        stamp = vdir / 'RomFS.img.formats'

        def mutate_during_scan(path, cb=None):
            os.replace(replacement, path)
            return []

        with mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'ALLOW_DAMAGED', False), \
             mock.patch.object(romfs_image, 'format_mismatches', side_effect=mutate_during_scan):
            with self.assertRaisesRegex(nsp.BuildError, 'changed while checking file formats'):
                nsp.check_formats({'v0': vdir})
        self.assertFalse(stamp.exists())


if __name__ == '__main__': unittest.main()
