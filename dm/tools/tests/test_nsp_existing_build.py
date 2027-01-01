"""An existing build folder can be the game's input after its package or NUP is gone."""
import importlib.util
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/games'))
sys.path.insert(0, str(REPO / 'dm/tools'))
import nacp  # noqa: E402
import profile_guess  # noqa: E402
import romfs_image  # noqa: E402

spec = importlib.util.spec_from_file_location('build_ipa_from_nsp', REPO / 'scripts/build_ipa_from_nsp.py')
if spec is None or spec.loader is None: raise ImportError('scripts/build_ipa_from_nsp.py')
nsp = importlib.util.module_from_spec(spec); spec.loader.exec_module(nsp)
nsp.__dict__.update(pg=profile_guess, nacp=nacp)

TID = 0x04003F40232DE000
VER = 196608
UNKNOWN_TID = 0x0400FACE00001000
AOI_MODS = {
    'main': '659cb288b5c5b2b49853add616c0d5bf',
    'subsdk0': '2f1ad4154aecbb0c128030906af67685',
    'sdk': '820cd7d096aac448693f504400cc2375',
}
AOI_MAIN_BID = AOI_MODS['main']


def npdm(tid, aarch64=True):
    data = bytearray(0x100)
    data[:4] = b'META'
    data[0x0C] = 1 if aarch64 else 0
    struct.pack_into('<II', data, 0x70, 0x80, 0x20)
    data[0x80:0x84] = b'ACI0'
    struct.pack_into('<Q', data, 0x90, tid)
    return bytes(data)


def fake_nso(bid_hex):
    # Minimal valid uncompressed NSO0 with MOD0 and an empty dynamic symbol table.
    text = bytearray(0x60)
    struct.pack_into('<I', text, 4, 0x08)             # MOD0 offset
    text[0x08:0x0C] = b'MOD0'
    struct.pack_into('<i', text, 0x0C, 0x10)          # dynamic offset relative to MOD0 -> 0x18
    struct.pack_into('<qQ', text, 0x18, 6, 0x48)      # DT_SYMTAB
    struct.pack_into('<qQ', text, 0x28, 5, 0x48)      # DT_STRTAB (0 symbols)
    data = bytearray(0x100) + text
    data[:4] = b'NSO0'
    struct.pack_into('<III', data, 0x10, 0x100, 0, len(text))         # text
    struct.pack_into('<III', data, 0x20, 0x100 + len(text), 0x1000, 0)  # ro
    struct.pack_into('<III', data, 0x30, 0x100 + len(text), 0x1000, 0)  # data
    struct.pack_into('<I', data, 0x60, len(text))
    data[0x40:0x50] = bytes.fromhex(bid_hex)
    return bytes(data)


def pack_romfs(dst, files):
    src = dst.parent / f'.src-{dst.name}'
    if src.exists(): shutil.rmtree(src)
    for rel, content in files.items():
        p = src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
    romfs_image.pack(src, dst)
    shutil.rmtree(src)


def extracted(root, version=VER, tid=TID, main_bid=AOI_MAIN_BID, files=None, extra_mods=None):
    out = root / f'extract/v{version}'
    (out / 'ExeFS').mkdir(parents=True)
    (out / 'ExeFS/main').write_bytes(fake_nso(main_bid))
    for name, bid in (extra_mods if extra_mods is not None else ({k: v for k, v in AOI_MODS.items() if k != 'main'} if tid == TID else {})).items():
        (out / 'ExeFS' / name).write_bytes(fake_nso(bid))
    (out / 'ExeFS/main.npdm').write_bytes(npdm(tid))
    pack_romfs(out / 'RomFS.img', files or {'marker': b'x'})
    return out


class ExistingBuild(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve(); self.addCleanup(shutil.rmtree, self.tmp)
        self.env_before = dict(os.environ)
        self.addCleanup(self._restore_env)
        self.build = self.tmp / f'{TID:016X}_build'
        self.game = extracted(self.build)

    def _restore_env(self):
        for k in os.environ.keys() - self.env_before.keys():
            del os.environ[k]
        os.environ.update(self.env_before)

    def test_detects_and_scans_versions_in_numeric_order(self):
        older = extracted(self.build, 65536)
        self.assertTrue(nsp.existing_build_folder(self.build))
        app, fam = nsp.scan_existing_build(self.build)
        self.assertEqual(app, TID)
        self.assertTrue(fam['extracted'])
        self.assertEqual(fam['updates'], [(65536, older), (VER, self.game)])
        self.assertEqual(nsp.nsp_versions(fam), {'v65536': older, f'v{VER}': self.game})

    def test_selects_the_requested_version_without_copying_it(self):
        older = extracted(self.build, VER - 65536)
        _, fam = nsp.scan_existing_build(self.build)
        have = nsp.nsp_versions(fam)
        picks = nsp.pick_nsps(fam, have, [f'v{VER - 65536}', f'v{VER}'])
        self.assertEqual(picks[f'v{VER - 65536}'], (None, older))
        self.assertEqual(picks[f'v{VER}'], (None, self.game))

    def test_uses_the_profile_name_when_the_extraction_has_no_control_name(self):
        self.assertEqual(nsp.extracted_app_name('', '', self.game, self.game, 'Profile Game'), 'Profile Game')
        self.assertEqual(nsp.extracted_app_name('Command Line', '', self.game, self.game, 'Profile Game'), 'Command Line')

    def test_rejects_invalid_missing_mixed_or_corrupt_sibling_build_folder(self):
        (self.game / 'RomFS.img').write_bytes(b'not an image')
        # A damaged build folder is still recognized so main diagnoses it instead of asking for prod.keys.
        self.assertTrue(nsp.existing_build_folder(self.build))
        with self.assertRaisesRegex(nsp.BuildError, 'valid RomFS.img'):
            nsp.scan_existing_build(self.build)

        shutil.rmtree(self.build / 'extract')
        g = extracted(self.build, VER, TID)
        (g / 'ExeFS/main.npdm').unlink()
        self.assertTrue(nsp.existing_build_folder(self.build))
        with self.assertRaisesRegex(nsp.BuildError, 'ExeFS/main and ExeFS/main.npdm'):
            nsp.scan_existing_build(self.build)

        shutil.rmtree(self.build / 'extract')
        g = extracted(self.build, VER, TID)
        sib = g / nsp.pack_nup.PROGRAMS / '0.img'
        sib.parent.mkdir()
        sib.write_bytes(b'bad sibling')
        with self.assertRaisesRegex(nsp.BuildError, 'invalid sibling RomFS image'):
            nsp.scan_existing_build(self.build)

        shutil.rmtree(self.build / 'extract')
        extracted(self.build, VER, TID)
        extracted(self.build, VER + 1, TID + 0x1000)
        with self.assertRaisesRegex(nsp.BuildError, 'different title IDs'):
            nsp.scan_existing_build(self.build)

    def test_packages_take_precedence_over_extract_folder(self):
        (self.build / 'game.nsp').write_bytes(b'PFS0')
        self.assertFalse(nsp.existing_build_folder(self.build))

    def test_refuses_a_different_work_folder_and_accepts_same_work_folder(self):
        args = nsp.parse_args([str(self.build), '--platform', 'mac', '--work-dir', str(self.tmp / 'other')])
        with mock.patch.object(nsp, 'find_repo', return_value=REPO), self.assertRaisesRegex(nsp.BuildError, 'is already the work folder'):
            nsp.main(args)

        same = nsp.parse_args([str(self.build), '--platform', 'mac', '--work-dir', str(self.build)])
        stopped = RuntimeError('stop after input validation')
        with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'apple_silicon', return_value=True), \
             mock.patch.object(nsp, 'check_prereqs', side_effect=stopped), mock.patch.object(nsp, 'ask', side_effect=AssertionError('asked')):
            with self.assertRaisesRegex(RuntimeError, 'stop after input validation'):
                nsp.main(same)

    def test_main_asks_for_no_keys_and_skips_extraction(self):
        args = nsp.parse_args([str(self.build), '--platform', 'mac'])
        stopped = RuntimeError('stop after input validation')
        with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'apple_silicon', return_value=True), \
             mock.patch.object(nsp, 'check_prereqs', side_effect=stopped), mock.patch.object(nsp, 'ask', side_effect=AssertionError('asked')), \
             mock.patch.object(nsp, 'extract', side_effect=AssertionError('extracted NSP')), \
             mock.patch.object(nsp, 'extract_nup', side_effect=AssertionError('extracted NUP')), \
             mock.patch.object(nsp, 'extract_dump', side_effect=AssertionError('packed dump')):
            with self.assertRaisesRegex(RuntimeError, 'stop after input validation'):
                nsp.main(args)
        self.assertIsNone(args.work_dir)

    def test_registered_repo_profile_beats_stale_local_profile_and_derives_cleanly(self):
        # Every normal build materializes <build>/profile/<id>/ via shader_only derive_profile.
        # A stale local copy must never shadow dm/games/<id> or fail derive_profile onto itself.
        local = self.build / 'profile' / f'{TID:016X}'
        local.mkdir(parents=True)
        (local / 'game.tsv').write_text(f'title_id\t{TID:016X}\nprogram_id\t{TID:016X}\nname\tStale Local Name\nipa\tStale.ipa\nbuild\tv0\t1.0.0\tmain=00000000000000000000000000000000\npackage\tv0\nshader_versions\tv0\nmodules\tmain\n')
        extracted(self.build, VER + 65536, TID, main_bid='11' * 16)   # unregistered update forces derive_profile
        args = nsp.parse_args([str(self.build), '--platform', 'mac', '--no-heap-check'])
        seen_profile = {}

        def fake_rewrite(py, repo, exe_dir, out, env, logs, g, provisional, **_kw):
            seen_profile['dir'] = g.dir
            seen_profile['name'] = g.get('name')
            seen_profile['provisional'] = provisional
            raise RuntimeError('stop at rewrite')

        with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'apple_silicon', return_value=True), \
             mock.patch.object(nsp, 'check_prereqs'), mock.patch.object(nsp, 'check_metal'), \
             mock.patch.object(nsp, 'build_sources', return_value={'graphics': ('nvn', 'NVN'), 'glslc_capture': (False, ''), 'vk_capture': (False, ''), 'gl_capture': (False, ''), 'ue_decode': (False, ''), 'oodle_packs': (False, ''), 'ue_legacy': (False, '')}), \
             mock.patch.object(nsp, 'rewrite', side_effect=fake_rewrite):
            with self.assertRaisesRegex(RuntimeError, 'stop at rewrite'):
                nsp.main(args)
        self.assertEqual(seen_profile['dir'], local.resolve())
        self.assertEqual(seen_profile['name'], 'Hyrule Warriors: Age of Imprisonment')
        self.assertFalse(seen_profile['provisional'])

    def test_existing_build_folder_reports_no_cleanable_build_in_game_event(self):
        # An existing <id>_build folder is the user's game input: say_game must report build=None so a front end cannot delete it.
        args = nsp.parse_args([str(self.build), '--platform', 'mac-app', '--no-heap-check'])
        seen_builds = []

        def fake_say_game(app, name, version, bundle_id, out, icon, build=None):
            seen_builds.append(build)

        with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'apple_silicon', return_value=True), \
             mock.patch.object(nsp, 'check_prereqs'), mock.patch.object(nsp, 'check_metal'), \
             mock.patch.object(nsp, 'build_sources', return_value={'graphics': ('nvn', 'NVN'), 'glslc_capture': (False, ''), 'vk_capture': (False, ''), 'gl_capture': (False, ''), 'ue_decode': (False, ''), 'oodle_packs': (False, ''), 'ue_legacy': (False, '')}), \
             mock.patch.object(nsp, 'say_game', side_effect=fake_say_game), \
             mock.patch.object(nsp, 'rewrite', side_effect=RuntimeError('stop at rewrite')):
            with self.assertRaisesRegex(RuntimeError, 'stop at rewrite'):
                nsp.main(args)
        self.assertEqual(seen_builds, [None])

    def test_provisional_local_profile_stays_provisional_and_skips_sibling_discovery(self):
        build = self.tmp / f'{UNKNOWN_TID:016X}_build'
        extracted(build, 0, UNKNOWN_TID, main_bid='22' * 16)
        pdir = build / 'profile' / f'{UNKNOWN_TID:016X}'
        pdir.mkdir(parents=True)
        (pdir / 'game.tsv').write_text(
            f'title_id\t{UNKNOWN_TID:016X}\nprogram_id\t{UNKNOWN_TID:016X}\nname\tProvisional Game\n'
            f'ipa\tProvisionalGame.ipa\nbuild\tv0\t1.0.0\tmain={"22" * 16}\npackage\tv0\nshader_versions\tv0\nmodules\tmain\nromfs_marker\tmarker\n'
        )
        args = nsp.parse_args([str(build), '--platform', 'mac', '--no-heap-check'])
        seen = {}

        def fake_rewrite(py, repo, exe_dir, out, env, logs, g, provisional, **_kw):
            seen['provisional'] = provisional
            seen['dir'] = g.dir
            return g

        with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'apple_silicon', return_value=True), \
             mock.patch.object(nsp, 'check_prereqs'), mock.patch.object(nsp, 'check_metal'), \
             mock.patch.object(nsp, 'build_sources', return_value={'graphics': ('vulkan', 'Vulkan'), 'glslc_capture': (False, ''), 'vk_capture': (False, ''), 'gl_capture': (False, ''), 'ue_decode': (False, ''), 'oodle_packs': (False, ''), 'ue_legacy': (False, '')}), \
             mock.patch.object(nsp, 'rewrite', side_effect=fake_rewrite), \
             mock.patch.object(nsp, 'chain_header'), mock.patch.object(nsp, 'provisional_prep'), \
             mock.patch.object(nsp, 'build_vk_shaders', return_value=build / 'shader'), \
             mock.patch.object(nsp, 'list_nsp_programs', side_effect=AssertionError('ran nx_extract --list')), \
             mock.patch.object(nsp, 'mac_host', side_effect=RuntimeError('stop at mac_host')):
            with self.assertRaisesRegex(RuntimeError, 'stop at mac_host'):
                nsp.main(args)
        self.assertTrue(seen['provisional'])
        self.assertEqual(seen['dir'], pdir.resolve())

    def test_same_build_matches_registered_profile_directly(self):
        build = self.tmp / f'{UNKNOWN_TID:016X}_build'
        extracted(build, VER, UNKNOWN_TID, main_bid=AOI_MAIN_BID)
        app, fam = nsp.scan_existing_build(build)
        with mock.patch.object(nsp, 'find_nx_extract', side_effect=AssertionError('called nx_extract')):
            found = nsp.same_build(build, app, fam, None, REPO, {}, skip={build / 'profile'})
        self.assertIsNotNone(found)
        g, ver, bid = found
        self.assertEqual(g.id, f'{TID:016X}')
        self.assertEqual(ver, f'v{VER}')
        self.assertEqual(bid, AOI_MAIN_BID)
        self.assertFalse((build.parent / f'{UNKNOWN_TID:016X}_survey').exists())

    def test_survey_extracted_lists_own_and_sibling_romfs_and_control(self):
        sib = self.game / nsp.pack_nup.PROGRAMS / '0.img'
        sib.parent.mkdir()
        pack_romfs(sib, {'sib.bin': b'hello'})
        (self.game / 'control.nacp').write_bytes(b'nacp-bytes')
        out = self.tmp / 'survey_out'
        count = nsp.survey_extracted(self.game, out)
        self.assertEqual(count, 2)
        manifest = (out / 'romfs_manifest.tsv').read_text()
        self.assertIn('/marker\t1\t78\n', manifest)
        self.assertIn('/sib.bin\t5\t68656c6c6f\tprogram:0\n', manifest)
        self.assertEqual((out / 'control.nacp').read_bytes(), b'nacp-bytes')

    def test_no_keep_extracted_on_ios_preserves_extract_folder(self):
        out_ipa = self.tmp / 'out.ipa'
        args = nsp.parse_args([str(self.build), '--platform', 'ios', '--no-keep-extracted', '-o', str(out_ipa), '--gpu', 'none'])

        def fake_run(cmd, log, env=None, on_line=None, **kw):
            out_ipa.write_bytes(b'PK\x03\x04')

        messages = []
        with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'check_prereqs'), \
             mock.patch.object(nsp, 'free_gb', return_value=100.0), \
             mock.patch.object(nsp, 'build_sources', return_value={'graphics': ('vulkan', 'Vulkan'), 'glslc_capture': (False, ''), 'vk_capture': (False, ''), 'gl_capture': (False, ''), 'ue_decode': (False, ''), 'oodle_packs': (False, ''), 'ue_legacy': (False, '')}), \
             mock.patch.object(nsp, 'rewrite', side_effect=lambda py, repo, exe, out, env, logs, g, prov, **_kw: g), \
             mock.patch.object(nsp, 'chain_header'), \
             mock.patch.object(nsp, 'build_vk_shaders', return_value=self.build / 'shader'), \
             mock.patch.object(nsp, 'run', side_effect=fake_run), \
             mock.patch.object(nsp, 'say', side_effect=messages.append):
            nsp.main(args)
        self.assertTrue((self.game / 'RomFS.img').is_file())
        self.assertFalse(any('delete extract/' in m for m in messages))

    def test_mac_app_missing_icon_never_suggests_deleting_extract(self):
        out_app = self.tmp / 'Game.app'
        args = nsp.parse_args([str(self.build), '--platform', 'mac-app', '-o', str(out_app)])
        messages = []
        with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'apple_silicon', return_value=True), \
             mock.patch.object(nsp, 'check_prereqs'), \
             mock.patch.object(nsp, 'build_sources', return_value={'graphics': ('vulkan', 'Vulkan'), 'glslc_capture': (False, ''), 'vk_capture': (False, ''), 'gl_capture': (False, ''), 'ue_decode': (False, ''), 'oodle_packs': (False, ''), 'ue_legacy': (False, '')}), \
             mock.patch.object(nsp, 'rewrite', side_effect=lambda py, repo, exe, out, env, logs, g, prov, **_kw: g), \
             mock.patch.object(nsp, 'chain_header'), \
             mock.patch.object(nsp, 'build_vk_shaders', return_value=self.build / 'shader'), \
             mock.patch.object(nsp, 'mac_host', return_value=(self.build / 'dmhost', self.build / 'font')), \
             mock.patch.object(nsp, 'mac_app'), \
             mock.patch.object(nsp, 'tree_size', return_value=(1, 1024)), \
             mock.patch.object(nsp, 'say', side_effect=messages.append):
            nsp.main(args)
        self.assertTrue(any('existing build carries none' in m for m in messages))
        self.assertFalse(any('delete extract/' in m for m in messages))

    def test_extract_aoc_reuses_valid_images_ignores_appledouble_and_rejects_corrupt(self):
        fam = {'base': None, 'updates': [(VER, self.game)], 'dlc': [], 'extracted': True}
        self.assertIsNone(nsp.extract_aoc(None, None, REPO, self.build, TID, fam, self.build / 'logs'))

        aoc = self.build / 'aoc'
        aoc.mkdir()
        (aoc / '._1.img').write_bytes(b'appledouble')
        self.assertIsNone(nsp.extract_aoc(None, None, REPO, self.build, TID, fam, self.build / 'logs'))

        pack_romfs(aoc / '1.img', {'dlc.bin': b'ok'})
        self.assertEqual(nsp.extract_aoc(None, None, REPO, self.build, TID, fam, self.build / 'logs'), aoc)

        (aoc / '2.img').write_bytes(b'corrupt')
        with self.assertRaisesRegex(nsp.BuildError, 'invalid DLC RomFS image'):
            nsp.extract_aoc(None, None, REPO, self.build, TID, fam, self.build / 'logs')


if __name__ == '__main__':
    unittest.main()
