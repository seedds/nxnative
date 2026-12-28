"""NSP script with a dump folder (scripts/pack_dump.py): the folder's layout is read and packed into what the script's later steps read, and the script asks for no keys.
The run stops at the prerequisite check; no game files, keys or Xcode needed."""
import collections
import importlib.util
import inspect
import os
from pathlib import Path
import plistlib
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/games'))
sys.path.insert(0, str(REPO / 'dm/tools'))
import nacp
import profile_guess
import romfs_image
spec = importlib.util.spec_from_file_location('build_ipa_from_nsp', REPO / 'scripts/build_ipa_from_nsp.py')
if spec is None or spec.loader is None: raise ImportError('scripts/build_ipa_from_nsp.py')
nsp = importlib.util.module_from_spec(spec); spec.loader.exec_module(nsp)
nsp.__dict__.update(pg=profile_guess, nacp=nacp)   # main sets them
pack_dump = nsp.pack_dump

TID = 0x040074A01BF12000   # a game with a profile in dm/games, whose registered version is an update
VER = 458752


def npdm(tid):
    d = bytearray(0x100)
    d[:4] = b'META'
    struct.pack_into('<II', d, 0x70, 0x80, 0x20)
    d[0x80:0x84] = b'ACI0'
    struct.pack_into('<Q', d, 0x90, tid)
    return bytes(d)


def make_nacp(title, display='1.0.0', lang_mask=0b101, aoc_base=0, owner=0):
    d = bytearray(0x4000)
    raw = title.encode('utf-8')
    d[:len(raw)] = raw
    struct.pack_into('<I', d, 0x302C, lang_mask)
    ver = display.encode('ascii')
    d[0x3060:0x3060 + len(ver)] = ver
    struct.pack_into('<QQ', d, nacp.NACP_AOC_BASE, aoc_base, owner)
    return bytes(d)


def version(folder, tid=TID, main=b'code', marker='marker'):
    (folder / 'exefs').mkdir(parents=True); (folder / 'romfs/dir').mkdir(parents=True)
    (folder / 'exefs/main').write_bytes(main)
    (folder / 'exefs/main.npdm').write_bytes(npdm(tid))
    (folder / 'exefs/.listing').write_text('not a module')
    (folder / f'romfs/dir/{marker}').write_text('data')


class Base(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(); self.addCleanup(td.cleanup)
        self.dump = Path(td.name).resolve() / 'dump'
        version(self.dump / 'base', marker='old')
        version(self.dump / f'updates/{VER}', main=b'new code', marker='new')
        (self.dump / 'dlc/040074a01bf13001/0/romfs').mkdir(parents=True)
        (self.dump / 'dlc/040074a01bf13001/0/romfs/dlcfile').write_text('dlc')
        (self.dump / 'dlc/.listing').write_text('not a DLC')


class Scan(Base):
    def test_layout(self):
        self.assertEqual(pack_dump.scan(self.dump), (TID, {VER: self.dump / f'updates/{VER}'}, {TID + 0x1001: self.dump / 'dlc/040074a01bf13001/0/romfs'}))

    def test_base_alone(self):
        d = self.dump.parent / 'alone'; version(d / 'base')
        self.assertEqual(pack_dump.scan(d), (TID, {}, {}))

    def test_whole_switch_2_update_uses_its_program_and_the_base_dlc(self):
        d = self.dump.parent / 'edition'
        owner = TID - (3 << 56)
        update = d / f'updates/{VER}'
        version(d / 'base', tid=owner)
        version(update, tid=TID)
        dlc = owner + 0x1001
        content = d / f'dlc/{dlc:016x}/romfs'
        content.mkdir(parents=True)
        pid, family = nsp.scan_dump(d)
        self.assertEqual(pid, TID)
        self.assertEqual(nsp.nsp_versions(family), {f'v{VER}': update})
        self.assertEqual(family['aoc_base'], owner + 0x1000)
        self.assertEqual(family['dlc'], [(dlc, None, content)])
        pid, family = nsp.scan_dump(d, package='v0')
        self.assertEqual((pid, nsp.nsp_versions(family)), (owner, {'v0': None}))
        (update / 'exefs/main.npdm').write_bytes(npdm(TID + 0x2000))
        with self.assertRaisesRegex(nsp.BuildError, 'the base is'): nsp.scan_dump(d)

    def test_update_romfs_alone(self):   # the update's RomFS is whole, so a dump may leave the base's out; only packing the base itself then fails
        d = self.dump.parent / 'slim'; version(d / 'base'); version(d / f'updates/{VER}', main=b'new code', marker='new')
        shutil.rmtree(d / 'base/romfs')
        self.assertTrue(pack_dump.is_dump(d))
        self.assertEqual(pack_dump.scan(d), (TID, {VER: d / f'updates/{VER}'}, {}))
        with self.assertRaisesRegex(pack_dump.Error, 'no exefs/main'): pack_dump.pack_version(d / 'base', TID, d / 'out', say=lambda s: None)
        shutil.rmtree(d / f'updates/{VER}/romfs')
        self.assertFalse(pack_dump.is_dump(d))

    def test_update_alone(self):   # an update's folder is the whole game, so a dump may have no base/ (Fire Emblem Fortune's Weave)
        d = self.dump.parent / 'update'; version(d / f'updates/{VER}')
        self.assertTrue(nsp.dump_folder(d))
        self.assertEqual(pack_dump.scan(d), (TID, {VER: d / f'updates/{VER}'}, {}))
        app, fam = nsp.scan_dump(d)
        self.assertIsNone(fam['base'])
        self.assertEqual(nsp.nsp_versions(fam), {f'v{VER}': d / f'updates/{VER}'})

    def test_title_id_of_the_newest_whole_update(self):
        d = self.dump.parent / 'updates2'; version(d / f'updates/{VER}'); (d / f'updates/{VER + 1}/romfs').mkdir(parents=True)
        self.assertEqual(pack_dump.scan(d)[0], TID)

    def test_flat_folder_is_the_base_game(self):   # exefs/ and romfs/ directly in the folder, as nup extract writes them (issue #1265)
        d = self.dump.parent / 'flat'; version(d)
        self.assertTrue(nsp.dump_folder(d))
        self.assertEqual(pack_dump.scan(d), (TID, {}, {}))
        app, fam = nsp.scan_dump(d)
        self.assertEqual((app, fam['base']), (TID, d))
        self.assertEqual(nsp.nsp_versions(fam), {'v0': None})
        (d / 'base/exefs').mkdir(parents=True); (d / 'base/romfs').mkdir(); (d / 'base/exefs/main.npdm').write_bytes(npdm(TID + 0x2000))
        self.assertEqual(pack_dump.scan(d)[0], TID + 0x2000)   # base/ wins

    def test_refuses(self):
        (self.dump / 'dlc/0100000000000000/romfs').mkdir(parents=True)
        with self.assertRaisesRegex(pack_dump.Error, 'is not a DLC of'): pack_dump.scan(self.dump)
        d = self.dump.parent / 'patch'; version(d / 'base', tid=TID + 0x800)
        with self.assertRaisesRegex(pack_dump.Error, 'not a base title ID'): pack_dump.scan(d)
        with self.assertRaisesRegex(pack_dump.Error, 'no base/exefs'): pack_dump.scan(self.dump.parent)

    def test_npdm_bounds_and_header_aci0_text(self):
        p = self.dump / 'test.npdm'
        with self.assertRaises(FileNotFoundError): pack_dump.program_id(p)
        # Earlier ACI0 in header text is ignored in favor of the header-declared ACI0 section
        d = bytearray(npdm(TID)); d[0x20:0x24] = b'ACI0'; d[0x30:0x38] = b'1.0.0\0\0\0'
        p.write_bytes(bytes(d))
        self.assertEqual(pack_dump.program_id(p), TID)
        # Truncated META header and out-of-bounds ACI0 raise pack_dump.Error, never struct.error
        for raw, msg in ((b'META', 'not an NPDM'),
                         (b'META' + bytes(0x70), 'not an NPDM'),
                         (d[:0x90], 'no ACI0 section')):
            p.write_bytes(bytes(raw))
            with self.assertRaisesRegex(pack_dump.Error, msg): pack_dump.program_id(p)
        bad = bytearray(d); struct.pack_into('<II', bad, 0x70, 0x20, 0x20)
        p.write_bytes(bytes(bad))
        with self.assertRaisesRegex(pack_dump.Error, 'no ACI0 section'): pack_dump.program_id(p)
        bad = bytearray(d); struct.pack_into('<II', bad, 0x70, 0x80, 0x200)
        p.write_bytes(bytes(bad))
        with self.assertRaisesRegex(pack_dump.Error, 'no ACI0 section'): pack_dump.program_id(p)

    def test_packages_win_over_the_layout(self):
        self.assertTrue(nsp.dump_folder(self.dump))
        (self.dump / 'game.nsp').write_bytes(b'x')
        self.assertFalse(nsp.dump_folder(self.dump))

    def test_appledouble_is_no_package(self):
        (self.dump / '._game.nsp').write_bytes(b'x')
        self.assertTrue(nsp.dump_folder(self.dump))


class Pack(Base):
    def out(self): return self.dump / 'out'

    def test_update_packed_on_its_own(self):
        pack_dump.pack_version(self.dump / f'updates/{VER}', TID, self.out(), say=lambda s: None)
        self.assertEqual((self.out() / 'ExeFS/main').read_bytes(), b'new code')
        self.assertFalse((self.out() / 'ExeFS/.listing').exists())
        names = romfs_image.read_index(self.out() / 'RomFS.img')
        self.assertIn('dir/new', names)
        self.assertNotIn('dir/old', names)   # an update's RomFS is the patched tree, never laid over the base

    def test_extracted_control_and_edition_identity(self):
        src = self.dump / f'updates/{VER}'
        (src / 'control/Acd_1').mkdir(parents=True)
        std_nacp = make_nacp('Standard Title', '1.0.0', 0b01)
        ed_nacp = make_nacp('Edition Title', '1.2.1', 0b101)
        (src / 'control/control.nacp').write_bytes(std_nacp)
        (src / 'control/icon_AmericanEnglish.dat').write_bytes(b'normal icon')
        (src / 'control/Acd_1/control.nacp').write_bytes(ed_nacp)
        (src / 'control/Acd_1/icon_AmericanEnglish.dat').write_bytes(b'edition icon')
        (src / 'control.nacp').write_bytes(make_nacp('Legacy Loose'))
        # Switch 1 (0100) program uses control/, ignoring Acd_1/.
        (src / 'exefs/main.npdm').write_bytes(npdm(0x010015100B514000))
        pack_dump.copy_control(src, self.out())
        self.assertEqual(nacp.name(self.out() / 'control.nacp'), 'Standard Title')
        self.assertEqual(nacp.display_version(self.out() / 'control.nacp'), '1.0.0')
        self.assertEqual(nacp.languages(self.out() / 'control.nacp'), ['en-US'])
        self.assertEqual((self.out() / 'icon.jpg').read_bytes(), b'normal icon')
        # Ounce (0400) program prefers Acd_1/ for both NACP and icon; pack_version and survey_dump agree.
        (src / 'exefs/main.npdm').write_bytes(npdm(0x040015100B514001))
        pack_dump.pack_version(src, 0x040015100B514001, self.out(), say=lambda s: None)
        self.assertEqual(nacp.name(self.out() / 'control.nacp'), 'Edition Title')
        self.assertEqual(nacp.display_version(self.out() / 'control.nacp'), '1.2.1')
        self.assertEqual(nacp.languages(self.out() / 'control.nacp'), ['en-US', 'ja'])
        self.assertEqual((self.out() / 'icon.jpg').read_bytes(), b'edition icon')
        survey = self.dump / 'survey'
        nsp.survey_dump(src, survey)
        self.assertEqual(nacp.name(survey / 'control.nacp'), 'Edition Title')
        self.assertEqual((survey / 'icon.jpg').read_bytes(), b'edition icon')
        # Partial Acd_1: missing Acd_1 icon falls back to control/ icon; missing Acd_1 NACP falls back to control/ NACP.
        (src / 'control/Acd_1/icon_AmericanEnglish.dat').unlink()
        pack_dump.copy_control(src, self.out())
        self.assertEqual(nacp.name(self.out() / 'control.nacp'), 'Edition Title')
        self.assertEqual((self.out() / 'icon.jpg').read_bytes(), b'normal icon')
        (src / 'control/Acd_1/icon_BritishEnglish.dat').write_bytes(b'edition uk icon')
        (src / 'control/Acd_1/control.nacp').unlink()
        pack_dump.copy_control(src, self.out())
        self.assertEqual(nacp.name(self.out() / 'control.nacp'), 'Standard Title')
        self.assertEqual((self.out() / 'icon.jpg').read_bytes(), b'edition uk icon')

    def test_icon_locale_priority_matches_nx_extract(self):
        src = self.dump / f'updates/{VER}'
        (src / 'control').mkdir()
        (src / 'control/icon_BrazilianPortuguese.dat').write_bytes(b'pt-br')
        (src / 'control/icon_BritishEnglish.dat').write_bytes(b'en-gb')
        pack_dump.copy_control(src, self.out())
        self.assertEqual((self.out() / 'icon.jpg').read_bytes(), b'en-gb')   # BritishEnglish beats alphabetically earlier BrazilianPortuguese
        (src / 'control/icon_BritishEnglish.dat').unlink()
        pack_dump.copy_control(src, self.out())
        self.assertEqual((self.out() / 'icon.jpg').read_bytes(), b'pt-br')
        (src / 'control/icon_BrazilianPortuguese.dat').unlink()
        (src / 'control/icon_CustomLocale.dat').write_bytes(b'custom')
        pack_dump.copy_control(src, self.out())
        self.assertEqual((self.out() / 'icon.jpg').read_bytes(), b'custom')   # unknown locale caught by sorted fallback

    def test_control_removal_clears_stale_without_parent_fallback(self):
        src = self.dump / f'updates/{VER}'
        # Place decoy metadata in top-level dump/ and updates/ parents: must never be read for src.
        (self.dump / 'control').mkdir()
        (self.dump / 'control/control.nacp').write_bytes(make_nacp('Wrong Top-Level'))
        (self.dump / 'control/icon_AmericanEnglish.dat').write_bytes(b'wrong top icon')
        (self.dump / 'updates/control.nacp').write_bytes(make_nacp('Wrong Parent'))
        (self.dump / 'updates/icon.jpg').write_bytes(b'wrong parent icon')
        (src / 'control').mkdir()
        (src / 'control/control.nacp').write_bytes(make_nacp('Chosen Version', '2.0.0'))
        (src / 'control/icon_German.dat').write_bytes(b'de icon')
        pack_dump.copy_control(src, self.out())
        self.assertEqual(nacp.name(self.out() / 'control.nacp'), 'Chosen Version')
        self.assertEqual((self.out() / 'icon.jpg').read_bytes(), b'de icon')
        # Unchanged rerun keeps existing files in place; read-only destination still updates cleanly on change.
        before_ino = (self.out() / 'icon.jpg').stat().st_ino
        pack_dump.copy_control(src, self.out())
        self.assertEqual((self.out() / 'icon.jpg').stat().st_ino, before_ino)
        os.chmod(self.out() / 'icon.jpg', 0o444)
        (src / 'control/icon_German.dat').write_bytes(b'de icon v2')
        with mock.patch.object(pack_dump.subprocess, 'run', return_value=subprocess.CompletedProcess(['cp'], 1)):
            pack_dump.copy_control(src, self.out())
        self.assertEqual((self.out() / 'icon.jpg').read_bytes(), b'de icon v2')
        # Moving/deleting src/control removes stale outputs instead of falling back to parent directories.
        shutil.rmtree(src / 'control')
        pack_dump.copy_control(src, self.out())
        self.assertFalse((self.out() / 'control.nacp').exists())
        self.assertFalse((self.out() / 'icon.jpg').exists())
        # Loose src/control.nacp and src/icon.jpg still work when present in src itself.
        (src / 'control.nacp').write_bytes(make_nacp('Loose Title', '3.0.0'))
        (src / 'icon.jpg').write_bytes(b'loose icon')
        pack_dump.copy_control(src, self.out())
        self.assertEqual(nacp.name(self.out() / 'control.nacp'), 'Loose Title')
        self.assertEqual((self.out() / 'icon.jpg').read_bytes(), b'loose icon')

    def test_other_title_refused(self):
        with self.assertRaisesRegex(pack_dump.Error, 'the base is'): pack_dump.pack_version(self.dump / f'updates/{VER}', TID + 0x2000, self.out(), say=lambda s: None)

    def test_repeat_keeps_what_is_unchanged(self):
        src = self.dump / f'updates/{VER}'
        pack_dump.pack_version(src, TID, self.out(), say=lambda s: None)
        main, img = self.out() / 'ExeFS/main', self.out() / 'RomFS.img'
        before = main.stat().st_ino, img.stat().st_mtime_ns
        pack_dump.pack_version(src, TID, self.out(), say=lambda s: None)
        self.assertEqual((main.stat().st_ino, img.stat().st_mtime_ns), before)
        (src / 'exefs/main').write_bytes(b'patched code')
        pack_dump.pack_version(src, TID, self.out(), say=lambda s: None)
        self.assertEqual(main.read_bytes(), b'patched code')

    def test_transition_removes_stale_nsp_html_and_nup_siblings_only_on_success(self):
        # Seed offline HTML via the real NSP helper and extract.key, then verify preflight failure, late write failure, and clean dump transition.
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import test_nsp_nup
        out = self.out()
        repo = self.dump.parent / 'repo'; (repo / 'dm/tools/nx_extract').mkdir(parents=True)
        (repo / 'dm/tools/nx_extract/Program.cs').write_text('// stub\n')
        (repo / 'dm/tools/nx_extract/nx_extract.csproj').write_text('<Project/>\n')
        base_nsp = self.dump.parent / 'base.nsp'; base_nsp.write_bytes(b'nsp')
        def fake_nx(cmd, log, **kw):
            target = Path(cmd[4]); (target / 'html0').mkdir(parents=True); (target / 'html0/page.html').write_text('nsp page')
        out.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(nsp, 'run', fake_nx), mock.patch.object(nsp, 'PROGRAM_INDEX', 0), mock.patch.object(nsp, 'ALLOW_DAMAGED', False):
            nsp.extract_html(self.dump.parent / 'nx_extract', self.dump.parent / 'prod.keys', out, base_nsp, None, self.dump.parent, TID, repo)
        (out / 'extract.key').write_text('nsp-key\n')
        src = self.dump / f'updates/{VER}'
        (src / 'control.nacp').write_bytes(make_nacp('Dump Title', '1.2.3'))
        with self.assertRaises(pack_dump.Error):
            pack_dump.pack_version(src, TID + 0x2000, out, say=lambda s: None)
        self.assertTrue((out / 'extract.key').is_file())
        self.assertTrue((out / 'html/html0/page.html').is_file())
        self.assertTrue((out / 'html.key').is_file())
        with mock.patch.object(pack_dump, 'pack', side_effect=pack_dump.Error('disk full')), self.assertRaises(pack_dump.Error):
            pack_dump.pack_version(src, TID, out, say=lambda s: None)
        self.assertFalse((out / 'extract.key').exists())
        self.assertTrue((out / 'html/html0/page.html').is_file())
        self.assertTrue((out / 'html.key').is_file())
        pack_dump.pack_version(src, TID, out, say=lambda s: None)
        self.assertFalse((out / 'html').exists())
        self.assertFalse((out / 'html.key').exists())
        self.assertTrue((out / 'RomFS.img').is_file())
        self.assertTrue((out / 'RomFS.img.inputs.json').is_file())
        self.assertEqual(nacp.name(out / 'control.nacp'), 'Dump Title')

        # Multi-program NUP (Switch 2 Edition, program 1 with sibling 0.img) followed by an index-1 single-program dump: romfs_programs goes whole.
        ed_out = self.dump.parent / 'edition_out'
        nup_path = self.dump.parent / 'edition.nup'
        test_nsp_nup.write_nup(nup_path, test_nsp_nup.edition())
        with nsp.pack_nup.Game(nup_path) as n:
            app, base, _, _ = nsp.pack_nup.scan(n)
            nsp.pack_nup.pack_version(n, base, base, app, ed_out, say=lambda s: None)
        (ed_out / 'romfs_programs/0.img.formats').write_text('0 0\n')
        self.assertTrue((ed_out / 'romfs_programs/0.img').is_file())
        self.assertTrue((ed_out / 'romfs_programs/0.img.inputs.json').is_file())
        s2_dump = self.dump.parent / 's2_dump'
        version(s2_dump, tid=test_nsp_nup.S2, main=b's2 dump code', marker='s2only')
        pack_dump.pack_version(s2_dump, test_nsp_nup.S2, ed_out, say=lambda s: None)
        self.assertFalse((ed_out / 'romfs_programs').exists())
        self.assertEqual((ed_out / 'ExeFS/main').read_bytes(), b's2 dump code')
        self.assertIn('dir/s2only', set(romfs_image.read_index(ed_out / 'RomFS.img')))

    def test_dlc_images_follow_the_folder(self):
        aoc = self.out() / 'aoc'
        aoc.mkdir(parents=True); (aoc / '7.img').write_bytes(b'gone'); (aoc / '7.img.inputs.json').write_text('{}')
        _, _, dlc = pack_dump.scan(self.dump)
        pack_dump.pack_dlc(TID, dlc, aoc, say=lambda s: None)
        self.assertEqual(sorted(p.name for p in aoc.iterdir()), ['1.img', '1.img.inputs.json'])
        self.assertIn('dlcfile', romfs_image.read_index(aoc / '1.img'))

    def test_cli_and_packer_preserve_edition_program_id_and_aoc_base(self):
        cli = REPO / 'scripts/pack_dump.py'
        sw1_app = 0x010015100B514000
        sw2_ed = 0x040015100B514001
        explicit_aoc = 0x010015100B516000
        cases = (
            ('program_zero', sw1_app, None, sw1_app + 0x1001, None, None),
            ('edition_owner_fallback', sw2_ed, ('Acd_1', make_nacp('Wonder S2E', '2.0.0', owner=sw1_app)), sw1_app + 0x1001, 'Wonder S2E', False),
            ('explicit_nacp_aoc_base', sw2_ed, ('Acd_1', make_nacp('Wonder Explicit', '2.0.1', aoc_base=explicit_aoc, owner=sw1_app)), explicit_aoc + 1, 'Wonder Explicit', False),
            ('edition_absent_metadata', sw2_ed, None, (sw2_ed & ~0xFFF) + 0x1001, None, False),
            ('edition_base_plus_update', sw2_ed, ('Acd_1', make_nacp('Wonder Update', '2.1.0', owner=sw1_app)), sw1_app + 0x1001, 'Wonder Update', True),
        )
        for label, pid, ctrl, dlc_tid, expect_title, with_update in cases:
            with self.subTest(case=label):
                d = self.dump.parent / f'case_{label}'
                version(d / 'base', tid=pid, marker='base_m')
                if with_update:
                    version(d / f'updates/{VER}', tid=pid, main=b'upd', marker='upd_m')
                    target_dir = d / f'updates/{VER}'
                    ver_tag = f'v{VER}'
                else:
                    target_dir = d / 'base'
                    ver_tag = 'v0'
                if ctrl is not None:
                    sub, nacp_bytes = ctrl
                    cdir = target_dir / 'control' / sub
                    cdir.mkdir(parents=True)
                    (cdir / 'control.nacp').write_bytes(nacp_bytes)
                    (cdir / 'icon_AmericanEnglish.dat').write_bytes(b'ed-icon')
                    # Decoy control/ with wrong owner/title must be ignored for Ounce 0400 when Acd_1/ exists
                    (target_dir / 'control/control.nacp').write_bytes(make_nacp('Decoy', owner=0x0100999999990000))
                dlc_dir = d / f'dlc/{dlc_tid:016x}/0/romfs'
                dlc_dir.mkdir(parents=True)
                (dlc_dir / 'bonus.bin').write_text(label)

                # Standalone pack_dump.py CLI
                r = subprocess.run([sys.executable, str(cli), str(d)], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn(f'{pid:016X}', r.stdout)
                work = d / f'{pid:016X}_build'
                out_ver = work / 'extract' / ver_tag
                self.assertTrue((out_ver / 'ExeFS/main').is_file())
                self.assertTrue((out_ver / 'RomFS.img').is_file())
                if expect_title is not None:
                    self.assertEqual(nacp.name(out_ver / 'control.nacp'), expect_title)
                    self.assertEqual((out_ver / 'icon.jpg').read_bytes(), b'ed-icon')
                self.assertIn('bonus.bin', romfs_image.read_index(work / 'aoc/1.img'))

                # Main packer scan_dump + extract_aoc agree on identity and aoc/1.img
                app, fam = nsp.scan_dump(d)
                self.assertEqual(app, pid)
                work2 = self.dump.parent / f'main_{label}'
                work2.mkdir()
                with mock.patch.object(nsp, 'PROG'):
                    aoc_out = nsp.extract_aoc(None, None, REPO, work2, app, fam, work2)
                self.assertEqual(aoc_out, work2 / 'aoc')
                self.assertIn('bonus.bin', romfs_image.read_index(work2 / 'aoc/1.img'))

        # Foreign DLC rejected by both standalone CLI and main packer
        bad = self.dump.parent / 'case_foreign_dlc'
        version(bad / 'base', tid=sw2_ed)
        (bad / 'base/control/Acd_1').mkdir(parents=True)
        (bad / 'base/control/Acd_1/control.nacp').write_bytes(make_nacp('Wonder S2E', owner=sw1_app))
        (bad / 'dlc/0100000000001001/0/romfs').mkdir(parents=True)
        r = subprocess.run([sys.executable, str(cli), str(bad)], capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('is not a DLC of', r.stderr)
        with self.assertRaisesRegex(nsp.BuildError, 'is not a DLC of'):
            nsp.scan_dump(bad)


class Stop(Exception): pass


class Main(Base):
    def run_main(self, *opts):
        args = nsp.parse_args([str(self.dump), *opts])
        seen, said = {}, []
        def stop(env, *a): seen.update(env); raise Stop()
        with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'WORK_DIR', ''), mock.patch.object(nsp, 'PROD_KEYS', ''), \
             mock.patch.object(nsp, 'check_prereqs', side_effect=stop), mock.patch.object(nsp, 'say', side_effect=said.append), \
             mock.patch.object(nsp, 'ask', side_effect=AssertionError('asked for something')), mock.patch.object(nsp, 'package_reader', side_effect=AssertionError('read a package')):
            with self.assertRaises(Stop): nsp.main(args)
        return Path(seen['DM_ROOT']), said

    def test_needs_no_keys_and_builds_beside_the_dump(self):
        work, said = self.run_main()
        self.assertEqual(work, self.dump / f'{TID:016X}_build')
        self.assertTrue(any(s.startswith('a dump folder: ') for s in said), said)

    def test_icon_is_checked_before_the_build(self):   # a dump has no control data, so --icon / ICON is its only icon: a wrong path stops at once, not after the extraction
        with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'WORK_DIR', ''), \
             mock.patch.object(nsp, 'check_prereqs', side_effect=AssertionError('went on')), self.assertRaisesRegex(nsp.BuildError, r'no such icon file \(--icon / ICON\)'):
            nsp.main(nsp.parse_args([str(self.dump), '--icon', str(self.dump / 'missing.png')]))
        (self.dump.parent / 'icon.png').write_bytes(b'png')
        self.run_main('--icon', str(self.dump.parent / 'icon.png'))
        with mock.patch.object(nsp, 'ICON', str(self.dump / 'missing.jpg')), self.assertRaisesRegex(nsp.BuildError, 'no such icon file'): self.run_main()

    def test_fallback_icon_never_replaces_the_games_own(self):   # --fallback-icon / FALLBACK_ICON: a front end's stand-in, passed without knowing whether the game carries an icon
        with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'WORK_DIR', ''), \
             mock.patch.object(nsp, 'check_prereqs', side_effect=AssertionError('went on')), self.assertRaisesRegex(nsp.BuildError, r'no such icon file \(--fallback-icon / FALLBACK_ICON\)'):
            nsp.main(nsp.parse_args([str(self.dump), '--fallback-icon', str(self.dump / 'missing.png')]))
        with mock.patch.object(nsp, 'FALLBACK_ICON', str(self.dump / 'missing.jpg')), self.assertRaisesRegex(nsp.BuildError, 'no such icon file'): self.run_main()
        given, spare = self.dump.parent / 'given.png', self.dump.parent / 'spare.png'; given.write_bytes(b'png'); spare.write_bytes(b'png')
        self.run_main('--fallback-icon', str(spare))
        game, base = self.dump.parent / 'icons/v', self.dump.parent / 'icons/base'; game.mkdir(parents=True); base.mkdir()
        self.assertEqual(nsp.app_icon(None, None, game, base), (None, False))
        self.assertEqual(nsp.app_icon(None, spare, game, base), (spare, True))        # a dump, a NUP without an icon: the stand-in
        self.assertEqual(nsp.app_icon(given, spare, game, base), (given, False))      # --icon is asked for by name: it wins over both
        (base / 'icon.jpg').write_bytes(b'base')
        self.assertEqual(nsp.app_icon(None, spare, game, base), (base / 'icon.jpg', False))   # the game's own icon stays
        (game / 'icon.jpg').write_bytes(b'game')
        self.assertEqual(nsp.app_icon(None, spare, game, base), (game / 'icon.jpg', False))   # the packed version's before the base game's
        self.assertEqual(nsp.app_icon(given, None, game, base), (given, False))

    def test_kept_icon_reads_existing_mac_app_bundle(self):
        work = self.dump.parent / 'work'; work.mkdir()
        app = self.dump.parent / 'Game.app'
        self.assertIsNone(nsp.kept_icon(app, work))   # no app yet
        (app / 'Contents/Resources').mkdir(parents=True)
        plist = app / 'Contents/Info.plist'
        plist.write_bytes(b'<plist><dict><key>broken')   # malformed XML raises ExpatError, not ValueError
        self.assertIsNone(nsp.kept_icon(app, work))
        plist.write_bytes(plistlib.dumps(['not', 'a', 'dict']))
        self.assertIsNone(nsp.kept_icon(app, work))
        for bad in (123, '', '../escape.icns'):
            plist.write_bytes(plistlib.dumps({'CFBundleIconFile': bad}))
            self.assertIsNone(nsp.kept_icon(app, work))
        plist.write_bytes(plistlib.dumps({'CFBundleIconFile': 'AppIcon'}))
        self.assertIsNone(nsp.kept_icon(app, work))   # missing .icns
        icns = app / 'Contents/Resources/AppIcon.icns'; icns.write_bytes(b'icns')
        calls = []
        def fake_sips(cmd, **kw):
            calls.append(cmd)
            out = Path(cmd[cmd.index('--out') + 1])
            out.write_bytes(b'png-from-' + Path(cmd[4]).read_bytes())
            return subprocess.CompletedProcess(cmd, 0)
        with mock.patch.object(nsp.subprocess, 'run', side_effect=fake_sips):
            got = nsp.kept_icon(app, work)
        self.assertEqual(got, work / 'kept-icon.png')
        self.assertEqual((work / 'kept-icon.png').read_bytes(), b'png-from-icns')
        self.assertEqual(calls[0][:5], ['sips', '-s', 'format', 'png', str(icns)])
        # Explicit .icns extension in CFBundleIconFile
        custom = app / 'Contents/Resources/Custom.icns'; custom.write_bytes(b'custom')
        plist.write_bytes(plistlib.dumps({'CFBundleIconFile': 'Custom.icns'}))
        with mock.patch.object(nsp.subprocess, 'run', side_effect=fake_sips):
            got = nsp.kept_icon(app, work)
        self.assertEqual(got, work / 'kept-icon.png')
        self.assertEqual((work / 'kept-icon.png').read_bytes(), b'png-from-custom')
        # Failed sips must not reuse a stale kept-icon.png from an earlier run
        with mock.patch.object(nsp.subprocess, 'run', return_value=subprocess.CompletedProcess(['sips'], 1)):
            self.assertIsNone(nsp.kept_icon(app, work))
        self.assertFalse((work / 'kept-icon.png').exists())
        with mock.patch.object(nsp.subprocess, 'run', side_effect=OSError('no sips')):
            self.assertIsNone(nsp.kept_icon(app, work))

    def test_mac_app_rebuild_in_place_icon_selection(self):
        out_app = self.dump.parent / 'Game.app'
        (out_app / 'Contents/Resources').mkdir(parents=True)
        (out_app / 'Contents/Info.plist').write_bytes(plistlib.dumps({'CFBundleIconFile': 'AppIcon'}))
        (out_app / 'Contents/Resources/AppIcon.icns').write_bytes(b'old-icns')
        explicit = self.dump.parent / 'new.png'; explicit.write_bytes(b'new')
        named_kept = self.dump.parent / 'kept-icon.png'; named_kept.write_bytes(b'spare')

        def run_to_say_game(*opts, game_icon=False, in_programs=None):
            args = nsp.parse_args([str(self.dump), '--platform', 'mac-app', '-o', str(out_app), *opts])
            if in_programs is not None: args.in_programs = in_programs
            said, game_events, kept_calls = [], [], []
            def fake_extract(ex, ver, src, app, total=None):
                d = ex / ver; (d / 'ExeFS').mkdir(parents=True, exist_ok=True); (d / 'RomFS').mkdir(exist_ok=True)
                if game_icon: (d / 'icon.jpg').write_bytes(b'game-jpg')
                else: (d / 'icon.jpg').unlink(missing_ok=True)
                return d
            def fake_kept(app_path, work):
                kept_calls.append(app_path)
                out = work / 'kept-icon.png'; out.write_bytes(b'kept-png'); return out
            def fake_say_game(app, name, version, bundle_id, out, icon, build=None):
                game_events.append((out, icon))
            src_stub = {'graphics': ('vulkan', 'Vulkan'), 'glslc_capture': (False, ''), 'vk_capture': (False, ''),
                        'gl_capture': (False, ''), 'gl_fixed': (False, ''), 'ue_decode': (False, ''),
                        'oodle_packs': (False, ''), 'ue_legacy': (False, '')}
            with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'WORK_DIR', ''), \
                 mock.patch.object(nsp, 'PROD_KEYS', ''), mock.patch.object(nsp, 'ICON', ''), mock.patch.object(nsp, 'FALLBACK_ICON', ''), \
                 mock.patch.object(nsp, 'apple_silicon', return_value=True), mock.patch.object(nsp, 'check_prereqs'), \
                 mock.patch.object(nsp, 'extract_dump', side_effect=fake_extract), mock.patch.object(nsp, 'check_formats'), \
                 mock.patch.object(nsp, 'check_versions_aarch64'), mock.patch.object(nsp, 'build_mismatch', return_value=[]), \
                 mock.patch.object(nsp, 'build_sources', return_value=src_stub), mock.patch.object(nsp, 'extract_aoc', return_value=None), \
                 mock.patch.object(nsp, 'kept_icon', side_effect=fake_kept), mock.patch.object(nsp, 'say_game', side_effect=fake_say_game), \
                 mock.patch.object(nsp, 'say', side_effect=said.append), mock.patch.object(nsp, 'rewrite', side_effect=Stop()), \
                 mock.patch.object(nsp, 'ask', side_effect=AssertionError('asked')):
                with self.assertRaises(Stop): nsp.main(args)
            return game_events, said, kept_calls

        # Terminal rebuild in place with no icon option and no game icon keeps the existing app's icon
        events, said, kept_calls = run_to_say_game()
        self.assertEqual(kept_calls, [out_app])
        self.assertEqual(events[0][1].name, 'kept-icon.png')
        self.assertTrue(any('keeps the icon it has (Game.app)' in s for s in said), said)

        # Rebuild that chooses a different explicit --icon overrides the existing app's icon
        events, said, kept_calls = run_to_say_game('--icon', str(explicit))
        self.assertEqual(kept_calls, [])
        self.assertEqual(events[0][1], explicit)
        self.assertFalse(any('keeps the icon it has' in s for s in said), said)

        # Rebuild with explicit --fallback-icon overrides the existing app's icon, even if named kept-icon.png
        events, said, kept_calls = run_to_say_game('--fallback-icon', str(named_kept))
        self.assertEqual(kept_calls, [])
        self.assertEqual(events[0][1], named_kept)
        self.assertTrue(any('takes the fallback icon' in s for s in said), said)
        self.assertFalse(any('keeps the icon it has' in s for s in said), said)

        # A game with its own extracted icon.jpg uses it instead of the old app's icon
        events, said, kept_calls = run_to_say_game(game_icon=True)
        self.assertEqual(kept_calls, [])
        self.assertEqual(events[0][1].name, 'icon.jpg')

        # Secondary program call in a multi-program build does not extract kept_icon
        events, said, kept_calls = run_to_say_game(in_programs=True)
        self.assertEqual(kept_calls, [])
        self.assertEqual(events, [])

    def test_mac_app_last_build_only_saves_user_icon_options(self):
        out_app = self.dump.parent / 'Game.app'
        (out_app / 'Contents/MacOS').mkdir(parents=True)
        (out_app / 'Contents/MacOS/dmhost').write_bytes(b'host')
        (out_app / 'Contents/Resources').mkdir(parents=True)
        (out_app / 'Contents/Info.plist').write_bytes(plistlib.dumps({'CFBundleIconFile': 'AppIcon'}))
        (out_app / 'Contents/Resources/AppIcon.icns').write_bytes(b'old-icns')
        named_kept = self.dump.parent / 'kept-icon.png'; named_kept.write_bytes(b'spare')

        def run_to_save(*opts, source=self.dump, retained=True, generated=None):
            args = nsp.parse_args([str(source), '--platform', 'mac-app', '-o', str(out_app), *opts])
            saved = []
            def fake_extract(ex, ver, src, app, total=None):
                d = ex / ver; (d / 'ExeFS').mkdir(parents=True, exist_ok=True); (d / 'RomFS').mkdir(exist_ok=True)
                (d / 'icon.jpg').unlink(missing_ok=True)
                return d
            def fake_kept(app_path, work):
                if not retained: return None
                out = work / 'kept-icon.png'; out.write_bytes(b'kept-png'); return out
            def fake_save_last_build(*a, **kw):
                saved.append(kw)
            src_stub = {'graphics': ('vulkan', 'Vulkan'), 'glslc_capture': (False, ''), 'vk_capture': (False, ''),
                        'gl_capture': (False, ''), 'gl_fixed': (False, ''), 'ue_decode': (False, ''),
                        'oodle_packs': (False, ''), 'ue_legacy': (False, '')}
            patches = [
                mock.patch.object(nsp, 'find_repo', return_value=REPO),
                mock.patch.object(nsp, 'WORK_DIR', ''),
                mock.patch.object(nsp, 'PROD_KEYS', ''),
                mock.patch.object(nsp, 'ICON', ''),
                mock.patch.object(nsp, 'FALLBACK_ICON', ''),
                mock.patch.object(nsp, 'apple_silicon', return_value=True),
                mock.patch.object(nsp, 'check_native_python'),
                mock.patch.object(nsp, 'check_prereqs'),
                mock.patch.object(nsp, 'extract_dump', side_effect=fake_extract),
                mock.patch.object(nsp, 'check_formats'),
                mock.patch.object(nsp, 'check_versions_aarch64'),
                mock.patch.object(nsp, 'build_mismatch', return_value=[]),
                mock.patch.object(nsp, 'build_sources', return_value=src_stub),
                mock.patch.object(nsp, 'extract_aoc', return_value=None),
                mock.patch.object(nsp, 'kept_icon', side_effect=fake_kept),
                mock.patch.object(nsp, 'rewrite', side_effect=lambda *a, **kw: a[6]),
                mock.patch.object(nsp, 'chain_header'),
                mock.patch.object(nsp, 'capture_nro', side_effect=lambda *a, **kw: a[7]),
                mock.patch.object(nsp, 'build_vk_shaders', return_value=self.dump.parent / 'vk'),
                mock.patch.object(nsp, 'uses_jit', return_value=False),
                mock.patch.object(nsp, 'build_env_file', return_value=None),
                mock.patch.object(nsp, 'packed_romfs', return_value=self.dump / 'base/romfs'),
                mock.patch.object(nsp, 'other_programs', return_value={}),
                mock.patch.object(nsp, 'mac_host', return_value=(out_app / 'Contents/MacOS/dmhost', self.dump.parent / 'font')),
                mock.patch.object(nsp, 'report_profile_status'),
                mock.patch.object(nsp, 'save_last_build', side_effect=fake_save_last_build),
                mock.patch.object(nsp, 'ask', side_effect=AssertionError('asked')),
            ]
            with nsp.contextlib.ExitStack() as stack, mock.patch.object(nsp.PROG, 'event') as event, \
                 mock.patch.object(nsp, 'say') as say, mock.patch.object(nsp, 'mac_app') as pack:
                for p in patches:
                    stack.enter_context(p)
                nsp.main(args)
            icons = [c.kwargs['icon'] for c in event.call_args_list if c.args[0] == 'game']
            packed = inspect.signature(nsp.mac_app).bind(*pack.call_args.args, **pack.call_args.kwargs).arguments['icon']
            self.assertEqual(icons, [str(packed) if packed else None])
            self.assertEqual(any('icon will be blank' in c.args[0] for c in say.call_args_list), packed is None)
            self.assertEqual(any('uses the NxNative icon' in c.args[0] for c in say.call_args_list), generated is not None)
            if generated: self.assertEqual(packed, generated)
            return saved[0]

        # Generated kept-icon.png inside the disposable work folder is never persisted as fallbackIconPath
        kw_auto = run_to_save()
        self.assertIsNone(kw_auto['fallback_icon_path'])
        # User-supplied --fallback-icon (even if named kept-icon.png) IS persisted
        kw_user = run_to_save('--fallback-icon', str(named_kept))
        self.assertEqual(kw_user['fallback_icon_path'], named_kept.resolve())

        # A NUP with no icon gets the built-in image only after trying the existing app. Neither generated path is a user setting.
        with mock.patch.object(sys, 'path', [str(Path(__file__).resolve().parent), *sys.path]):
            import test_nsp_nup
        nup = self.dump.parent / 'game.nup'
        tree = {'exefs': {'main': b'code', 'main.npdm': npdm(TID)[:0xa0]}, 'romfs': {'marker': b'data'}}
        test_nsp_nup.write_nup(nup, [(0, TID, 0, tree, b''), (1, TID, VER, tree, b'')])
        with mock.patch.object(nsp, 'nxnative_icon', return_value=self.dump.parent / 'nxnative.png') as render:
            run_to_save(retained=False)   # a dump still has no default
            run_to_save(source=nup)
            run_to_save('--fallback-icon', str(named_kept), source=nup, retained=False)
            render.assert_not_called()
            saved = run_to_save(source=nup, retained=False, generated=render.return_value)
            render.assert_called_once()
            self.assertIsNone(saved['icon_path'])
            self.assertIsNone(saved['fallback_icon_path'])

    def test_packed_update_control_name_beats_base(self):
        out_app = self.dump.parent / 'Game.app'
        seen = []
        args = nsp.parse_args([str(self.dump), '--platform', 'mac-app', '-o', str(out_app)])
        def fake_extract(ex, ver, src, app, total=None):
            d = ex / ver; (d / 'ExeFS').mkdir(parents=True, exist_ok=True); (d / 'RomFS').mkdir(exist_ok=True)
            title = 'Update Edition Name' if ver == f'v{VER}' else 'Base Name'
            (d / 'control.nacp').write_bytes(make_nacp(title, '1.2.1' if ver == f'v{VER}' else '1.0.0'))
            return d
        src_stub = {'graphics': ('vulkan', 'Vulkan'), 'glslc_capture': (False, ''), 'vk_capture': (False, ''),
                    'gl_capture': (False, ''), 'gl_fixed': (False, ''), 'ue_decode': (False, ''),
                    'oodle_packs': (False, ''), 'ue_legacy': (False, '')}
        with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'WORK_DIR', ''), \
             mock.patch.object(nsp, 'PROD_KEYS', ''), mock.patch.object(nsp, 'ICON', ''), mock.patch.object(nsp, 'FALLBACK_ICON', ''), \
             mock.patch.object(nsp, 'apple_silicon', return_value=True), mock.patch.object(nsp, 'check_prereqs'), \
             mock.patch.object(nsp, 'extract_dump', side_effect=fake_extract), mock.patch.object(nsp, 'check_formats'), \
             mock.patch.object(nsp, 'check_versions_aarch64'), mock.patch.object(nsp, 'build_mismatch', return_value=[]), \
             mock.patch.object(nsp, 'build_sources', return_value=src_stub), mock.patch.object(nsp, 'extract_aoc', return_value=None), \
             mock.patch.object(nsp, 'say_game', side_effect=lambda app, name, ver, *a: seen.append((name, ver))), \
             mock.patch.object(nsp, 'say'), mock.patch.object(nsp, 'rewrite', side_effect=Stop()), \
             mock.patch.object(nsp, 'ask', side_effect=AssertionError('asked')):
            with self.assertRaises(Stop): nsp.main(args)
        self.assertEqual(seen, [('Update Edition Name', '1.2.1')])

    def test_title_id_must_match(self):
        with mock.patch.object(nsp, 'find_repo', return_value=REPO), self.assertRaisesRegex(nsp.BuildError, 'which holds'):
            nsp.main(nsp.parse_args([str(self.dump), '--title-id', '0100000000010000']))

    def surveyed(self, d):   # the real survey on a dump with no profile: this NPDM is a 32-bit program's, which stops it right after the code modules and the manifest
        with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'WORK_DIR', ''), mock.patch.object(nsp, 'PROD_KEYS', ''), \
             mock.patch.object(nsp, 'check_capstone'), mock.patch.object(nsp, 'say'), \
             mock.patch.object(nsp, 'find_nx_extract', side_effect=AssertionError('built nx_extract')), mock.patch.object(nsp, 'ask', side_effect=AssertionError('asked for something')), \
             self.assertRaisesRegex(nsp.BuildError, rf'{d.name} \(0400000000000000\) is a 32-bit'):
            nsp.main(nsp.parse_args([str(d)]))
        self.assertTrue((d / '0400000000000000_survey/extract/ExeFS/main').is_file())

    def test_no_profile_surveyed(self):   # it used to stop: the survey read NSPs only. The folder names the game, as a dump has no control data
        d = self.dump.parent / 'unknown'; version(d / 'base', tid=0x0400000000000000); self.surveyed(d)

    def test_update_alone_surveyed(self):
        d = self.dump.parent / 'update'; version(d / f'updates/{VER}', tid=0x0400000000000000); self.surveyed(d)

    def test_flat_folder_surveyed(self):
        d = self.dump.parent / 'flat'; version(d, tid=0x0400000000000000); self.surveyed(d)


class Survey(Base):
    def test_files_as_the_manifest_pass_leaves_them(self):
        src = self.dump.parent / 'v'; version(src, marker='a.bin')
        nro = b'\0' * 16 + b'NRO0' + b'x' * 300
        (src / 'romfs/nro').mkdir(); (src / 'romfs/nro/m.NRO').write_bytes(nro)
        out = self.dump.parent / 'out'
        self.assertEqual(nsp.survey_dump(src, out), 2)
        self.assertEqual((out / 'ExeFS/main').read_bytes(), b'code')
        self.assertFalse((out / 'ExeFS/.listing').exists())
        rows = (out / 'romfs_manifest.tsv').read_text().splitlines()
        self.assertEqual(rows[0], nsp.MANIFEST_HEAD.rstrip('\n'))
        self.assertEqual(sorted(rows[1:]), sorted([f'/dir/a.bin\t4\t{b"data".hex()}', f'/nro/m.NRO\t{len(nro)}\t{nro[:32].hex()}']))
        self.assertEqual((out / 'romfs_nro/nro/m.NRO').read_bytes(), nro)

    def test_a_version_without_code_or_romfs_stops(self):
        src = self.dump.parent / 'v'; (src / 'romfs').mkdir(parents=True)
        with self.assertRaisesRegex(nsp.BuildError, 'no exefs/main.npdm and romfs'): nsp.survey_dump(src, self.dump.parent / 'out')

    def test_same_build_reads_main_from_the_folders(self):   # a known build under another title ID: the newest update's main, then the base game's; an update with no code is passed over
        def nso(bid): return b'NSO0' + bytes(0x3c) + bytes.fromhex(bid) + bytes(0x50)
        d = self.dump.parent / 'alias'; version(d / 'base', main=nso('ab' * 16)); version(d / f'updates/{VER}', main=nso('cd' * 16))
        app, fam = nsp.scan_dump(d)
        seen, prof = [], mock.Mock(id='P', builds=lambda: {'v0': {'main': 'ab' * 16}})
        games = mock.Mock(by_build=lambda bid, skip=(): seen.append(bid) or (prof if bid == 'ab' * 16 else None))
        with mock.patch.dict(sys.modules, {'game': games}), mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'find_nx_extract', side_effect=AssertionError('built nx_extract')):
            self.assertEqual(nsp.same_build(d, app, fam, None, REPO, {}), (prof, 'v0', 'ab' * 16))
            self.assertEqual(seen, ['cd' * 16, 'ab' * 16])
            shutil.rmtree(d / f'updates/{VER}/exefs'); seen.clear()
            self.assertEqual(nsp.same_build(d, app, fam, None, REPO, {}), (prof, 'v0', 'ab' * 16))
            self.assertEqual(seen, ['ab' * 16])

    def test_preflight_romfs_size_reused_for_extract_progress_and_low_space_refused(self):
        d = self.dump.parent / 'sized'; version(d / 'base', marker='a.bin'); version(d / f'updates/{VER}', marker='b.bin')
        (d / f'updates/{VER}/romfs/big.bin').write_bytes(b'x' * 4096)
        args = nsp.parse_args([str(d), '--platform', 'mac'])
        real_tree_size, walked, stages = nsp.tree_size, [], []
        def counting_tree_size(path):
            walked.append(Path(path))
            return real_tree_size(path)
        def fake_stage(title, **kw): stages.append((title, kw.get('total')))
        prog = mock.Mock(stage=mock.Mock(side_effect=fake_stage))
        with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'WORK_DIR', ''), \
             mock.patch.object(nsp, 'PROD_KEYS', ''), mock.patch.object(nsp, 'apple_silicon', return_value=True), \
             mock.patch.object(nsp, 'check_prereqs'), mock.patch.object(nsp, 'free_gb', return_value=1.0), \
             mock.patch.object(nsp, 'tree_size', side_effect=counting_tree_size), mock.patch.object(nsp, 'say'), \
             mock.patch.object(nsp, 'ask', side_effect=AssertionError('asked')), \
             self.assertRaisesRegex(nsp.BuildError, 'less than .* GB free'):
            nsp.main(args)
        self.assertEqual(len(walked), 1)   # only the selected version walked before low-space refusal
        walked.clear(); stages.clear()
        with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'WORK_DIR', ''), \
             mock.patch.object(nsp, 'PROD_KEYS', ''), mock.patch.object(nsp, 'apple_silicon', return_value=True), \
             mock.patch.object(nsp, 'check_prereqs'), mock.patch.object(nsp, 'free_gb', return_value=100.0), \
             mock.patch.object(nsp, 'tree_size', side_effect=counting_tree_size), mock.patch.object(nsp, 'PROG', prog), \
             mock.patch.object(nsp, 'check_formats', side_effect=Stop()), mock.patch.object(nsp, 'say'), \
             mock.patch.object(nsp, 'ask', side_effect=AssertionError('asked')):
            with self.assertRaises(Stop): nsp.main(args)
        expected_romfs = d / f'updates/{VER}/romfs'
        self.assertEqual(walked, [expected_romfs])   # preflight + extract_dump progress share one walk
        self.assertEqual(stages, [(f'pack v{VER}', real_tree_size(expected_romfs)[1])])

    def test_survey_queries_package_size_once_per_row(self):
        d = self.dump.parent / 'survey_once'
        version(d / 'base', tid=0x0400000000000000)
        version(d / f'updates/{VER}', tid=0x0400000000000000)
        dlc_lic = d / 'dlc' / f'{0x0400000000001001:016X}'; (dlc_lic / 'romfs').mkdir(parents=True)
        (dlc_lic / 'romfs/ticket.bin').write_bytes(b'x' * 512)
        dlc_big = d / 'dlc' / f'{0x0400000000001002:016X}'; (dlc_big / 'romfs').mkdir(parents=True)
        (dlc_big / 'romfs/content.bin').write_bytes(b'y' * (2 * 1024 * 1024))
        app, fam = nsp.scan_dump(d)
        real_pkg_size, queried = nsp.package_size, []
        def counting_pkg_size(f, k):
            queried.append(k)
            return real_pkg_size(f, k)
        with mock.patch.object(nsp, 'package_size', side_effect=counting_pkg_size): text = survey_text(d, app, fam)
        self.assertEqual(len(queried), 4)   # 1 base + 1 update + 2 DLC rows
        self.assertIn('- base: `base` (0.00 GB)', text)
        self.assertIn(f'- update: `{VER}` (v{VER}, 0.00 GB) (used for this survey)', text)
        self.assertIn('- DLC: `romfs` (0 KB, licence only, no content)', text)
        self.assertIn('- DLC: `romfs` (2048 KB)', text)
        self.assertNotIn('- DLC: `romfs` (2048 KB, licence only', text)


def survey_text(d, app, fam, *, mags=(), exts=(), imports=('nvnBootstrapLoader',), exports=(), **facts):
    """survey()'s report for facts given here instead of read from code modules and a RomFS manifest"""
    F = {'mods': {'main': {'kind': 'main', 'bid': '00' * 16, 'sizes': (0, 0, 0), 'bss': 0, 'imports': set(imports), 'exports': set(exports)}},
         'romfs': {'n': 1, 'bytes': 4, 'tops': collections.Counter(), 'topb': collections.Counter(), 'mags': collections.Counter(mags), 'magb': collections.Counter(), 'exts': collections.Counter(exts)},
         'program': app, 'sysres': 0, 'sdkver': set(), 'comps': set(), 'unity': set(), 'markers': {}, 'glsl_src': 0, 'glslc': 0, **facts}
    def fake_run(cmd, log, **kw): log.parent.mkdir(parents=True, exist_ok=True); log.write_text('ok\n')
    with mock.patch.object(nsp, 'check_aarch64'), mock.patch.object(nsp, 'say'), mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'run', side_effect=fake_run), \
         mock.patch.object(nsp.pg, 'facts_of', return_value=F), mock.patch.object(nsp.pg, 'guess', return_value={'modules': ('main', '')}):
        nsp.survey(d, app, fam, None, REPO, Path(sys.executable), {})
    return (d / f'{app:016X}_survey/survey.md').read_text()


class SurveyShaderNotes(unittest.TestCase):
    """What survey.md says about where a game's shaders are: one answer, not "read by the split" and a fallback together (GitHub issues #4179, #4175 and #4177)."""
    LOCATE, PAK, UNITY = 'need locating only if the split finds none', 'Unreal pak(s): ', 'Unity: the shaders are Shader objects'
    UNREAL = {'markers': {'Unreal': ['main']}, 'main_markers': {'Unreal'}}
    IL2CPP = {'markers': {'Unity IL2CPP': ['main'], 'Unity': ['main']}, 'main_markers': {'Unity IL2CPP', 'Unity'}}

    def setUp(self):
        td = tempfile.TemporaryDirectory(); self.addCleanup(td.cleanup)
        self.d = Path(td.name).resolve() / 'game'; version(self.d / 'base', tid=0x0400000000000000)
        self.app, self.fam = nsp.scan_dump(self.d)

    def notes(self, **facts):
        text = survey_text(self.d, self.app, self.fam, **facts)
        return text.split('## What it means for a port\n', 1)[1].split('\n## ', 1)[0]

    def unity(self, *versions, **kw):   # the Unity note
        line, = [l for l in self.notes(unity=set(versions), exts={'.assets': 106}, **self.IL2CPP, **kw).splitlines() if self.UNITY in l]
        return line

    def test_unreal_paks_are_not_also_to_be_located(self):
        notes = self.notes(exts={'.pak': 1}, **self.UNREAL)
        self.assertIn('- 1 ' + self.PAK, notes); self.assertNotIn(self.LOCATE, notes)

    def test_unity_without_bundles_is_not_also_to_be_located(self):
        for facts in ({'exts': {'.assets': 106}, **self.IL2CPP}, {'mags': {'UnityFS': 13}}):
            notes = self.notes(**facts)
            self.assertIn(self.UNITY, notes); self.assertNotIn(self.LOCATE, notes)

    def test_shaders_with_no_known_place_are_to_be_located(self):
        for facts in ({}, {'exts': {'.pak': 1}},                               # a .pak is Unreal's only with Unreal in main
                      self.UNREAL,                                             # Unreal with no pak
                      {'markers': {'Unreal': ['subsdk1']}, 'exts': {'.pak': 1}},
                      {'markers': {'Unity': ['main']}, 'exts': {'.assets': 1}},   # the name alone, no IL2CPP metadata and no bundle
                      {'imports': ('nvnBootstrapLoader', 'glslcCompile'), 'exports': ('glslcCompile',), 'glsl_src': 9}):   # compiled at run time: only some of a game's shaders (Three Houses)
            with self.subTest(facts=facts):
                notes = self.notes(**facts)
                self.assertIn(self.LOCATE, notes); self.assertNotIn('must be located first', notes)
                self.assertNotIn(self.PAK, notes); self.assertNotIn(self.UNITY, notes)
        self.assertNotIn(self.LOCATE, self.notes(mags={'BNSH': 1}))

    def test_a_unity_version_already_read_is_said_to_be(self):
        for v, line in (('2018.4.31f1', '2018.4'), ('5.5.0p1', '5.5'), ('2017.1.2p4', '2017.1'), ('6000.0.58f2', '6000.0'), ('2019.2.21f1', '2019.2')):
            note = self.unity(v)
            self.assertTrue(note.endswith(f'it has read Unity {line} before'), note); self.assertNotIn('check first', note)
        self.assertTrue(self.unity('2021.3.16f1', '2021.3.9f1', '6000.3.13f1').endswith('it has read Unity 2021.3, 6000.3 before'))

    def test_a_unity_version_not_read_is_to_be_checked(self):
        for v in ('2016.1.0f1', '2018.40.1f1', '6000.9.0b1'):   # 2018.40 is not 2018.4
            note = self.unity(v)
            self.assertIn(f'it has not read Unity {v} yet (read so far: 5.5, ', note); self.assertIn('check first', note); self.assertNotIn('before', note)
        self.assertIn('it has not read Unity 6000.9.0b1 yet', self.unity('2019.4.39f1', '6000.9.0b1'))   # one of two is enough
        self.assertIn('main names no Unity version (read so far: 5.5, ', self.unity())


class SurveyUnknownFiles(unittest.TestCase):
    """survey.md shows the files no known header matches, so that a report on a container without a reader names it (GitHub issues #664, #2185 and #1088)."""
    HEAD = 'Files with any other header, '

    def survey(self, files):   # {path: (first bytes, size)} in the RomFS → the lines of the table
        with tempfile.TemporaryDirectory() as td:
            d = Path(td).resolve() / 'game'; version(d / 'base', tid=0x0400000000000000)
            shutil.rmtree(d / 'base/romfs/dir')
            for path, (head, size) in files.items():
                p = d / 'base/romfs' / path; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(head)
                os.truncate(p, size)   # sparse
            text = survey_text(d, *nsp.scan_dump(d))
        if self.HEAD not in text: return []
        return text.split(self.HEAD, 1)[1].split('\n\n')[1].splitlines()

    def test_grouped_by_header_and_extension_largest_first(self):
        fpd = b'FPD\0\1\0\0\0|`\x7f\xff' + bytes(3) + b'A' + b'not shown'
        table = self.survey({**{f'obb/{i}.bin': (fpd, (i + 1) << 20) for i in range(3)}, 'obb/x.dat': (fpd, 5 << 20), 'movie/a.cak': (b'CAK', 3)})
        self.assertEqual(table, ['| files | size | largest file | first 16 bytes | as text |', '|---|---|---|---|---|',
                                 '| 3 | 6.0 MB | `/obb/2.bin` | `46504400 01000000 7c607fff 00000041` | `FPD............A` |',
                                 '| 1 | 5.0 MB | `/obb/x.dat` | `46504400 01000000 7c607fff 00000041` | `FPD............A` |',
                                 '| 1 | 0.0 KB | `/movie/a.cak` | `43414b` | `CAK` |'])

    def test_known_files_are_not_listed(self):
        self.assertEqual(self.survey({'a.bin': (b'CPK \xff', 64), 'b.arc': (b'SARC', 64), 'c.nrr': (b'NRR0', 64), 'd.vert': (b'#version 330', 64), 'empty': (b'', 0)}), [])

    def test_markdown_metacharacters_in_path_are_sanitized(self):
        table = self.survey({'odd|name`x.bin': (b'FPD\0', 64)})
        self.assertEqual(table[2], '| 1 | 0.1 KB | `/odd.name.x.bin` | `46504400 00000000 00000000 00000000` | `FPD.............` |')

    def test_a_long_list_ends_in_one_row(self):
        table = self.survey({f'{i:02}.bin': (bytes([i + 1]) * 32, (40 - i) << 10) for i in range(18)})
        self.assertEqual(len(table), 2 + 15 + 1); self.assertIn('`/14.bin`', table[-2])
        self.assertEqual(table[-1], '| 3 | 72.0 KB | in 3 smaller groups | | |')


S1, S2 = 0x0100F00000010000, 0x0400F00000010001   # a Switch 2 Edition: program 0 (Switch 1) and program 1 (Switch 2)


class KaiDump(unittest.TestCase):
    """A KaiDump of a Nintendo Switch 2 Edition: game_switch1/ is program 0 with the whole RomFS, game_switch2/ the Switch 2 program."""
    def setUp(self):
        td = tempfile.TemporaryDirectory(); self.addCleanup(td.cleanup)
        self.dump = Path(td.name).resolve() / 'dump'
        version(self.dump / 'game_switch1', tid=S1, main=b's1 code', marker='s1')
        version(self.dump / 'game_switch2', tid=S2, main=b's2 code', marker='s2')
        (self.dump / 'game_switch1/romfs/dir/shared').write_text('s1')
        (self.dump / 'game_switch2/romfs/dir/shared').write_text('s2')
        (self.dump / 'game_switch1/control.nacp').write_bytes(make_nacp('Test Game S1', '1.0.0'))
        (self.dump / 'game_switch2/control.nacp').write_bytes(make_nacp('Test Game S2', '2.3.0'))
        (self.dump / 'game_switch2/icon_AmericanEnglish.dat').write_bytes(b'\xff\xd8s2 icon')
        for f in self.dump.glob('game_switch*/exefs/main.npdm'):   # 64-bit programs
            d = bytearray(f.read_bytes()); d[0x0C] |= 1; f.write_bytes(bytes(d))

    @staticmethod
    def jamboree_profiles(tid):
        keys = {f'{S1:016X}': {'programs': f'1={S2:016X}'}, f'{S2:016X}': {'program_of': f'{S1:016X}'}}
        if tid not in keys: raise SystemExit(f'no profile {tid}')
        return mock.Mock(get=lambda k, d='': keys[tid].get(k, d))

    def test_programs_base_and_corrupt_npdm_safety(self):
        self.assertEqual(pack_dump.programs(self.dump), {0: self.dump / 'game_switch1', 1: self.dump / 'game_switch2'})
        self.assertEqual(pack_dump.base_of(self.dump), self.dump / 'game_switch1')
        self.assertEqual(pack_dump.scan(self.dump)[0], S1)
        self.assertTrue(nsp.dump_folder(self.dump))
        self.assertEqual(pack_dump.programs(self.dump / 'game_switch1'), {})
        self.assertEqual(pack_dump.programs(self.dump / 'game_switch2'), {})
        # A corrupt or colliding main.npdm must not raise inside is_dump() / dump_folder().
        bad = self.dump.parent / 'bad_kaidump'
        version(bad / 'game_switch1', tid=S1, main=b's1', marker='s1')
        version(bad / 'game_switch2', tid=S2, main=b's2', marker='s2')
        (bad / 'game_switch2/exefs/main.npdm').write_bytes(b'corrupt')
        self.assertEqual(pack_dump.programs(bad), {})
        self.assertFalse(nsp.dump_folder(bad))

    def test_switch_2_program_layered_directly_without_temp_tree(self):
        src = self.dump / 'game_switch2'
        under = self.dump / 'game_switch1/romfs'
        out = self.dump / 'out'
        pack_dump.pack_version(src, S2, out, say=lambda s: None, under=under)
        names = romfs_image.read_index(out / 'RomFS.img')
        self.assertTrue({'dir/s1', 'dir/s2', 'dir/shared'} <= set(names))
        self.assertFalse((out / 'romfs.layered').exists())   # packed directly from both trees; no hard-link or copy tree on disk
        self.assertEqual((out / 'icon.jpg').read_bytes(), b'\xff\xd8s2 icon')   # KaiDump keeps icon_<Language>.dat beside control.nacp
        # Check own wins over under on dir/shared inside the packed RomFS.img.
        _, off, sz = names['dir/shared']
        with open(out / 'RomFS.img', 'rb') as f:
            f.seek(off); self.assertEqual(f.read(sz), b's2')
        # Unchanged inputs reuse the image (mtime unchanged).
        before = (out / 'RomFS.img').stat().st_mtime_ns
        pack_dump.pack_version(src, S2, out, say=lambda s: None, under=under)
        self.assertEqual((out / 'RomFS.img').stat().st_mtime_ns, before)
        # Deleting a file from under triggers a repack without it.
        (under / 'dir/s1').unlink()
        pack_dump.pack_version(src, S2, out, say=lambda s: None, under=under)
        self.assertNotIn('dir/s1', romfs_image.read_index(out / 'RomFS.img'))

    def test_conorig_switch_2_program_keeps_program_0_separate(self):
        # Without program_of (e.g. Wonder / BotW), scan_dump defaults to program 1 and keeps game_switch1/romfs in romfs_programs/0.img rather than flattening it.
        with mock.patch.object(nsp.gamemod, 'load', side_effect=SystemExit('no profile')):
            app, fam = nsp.scan_dump(self.dump)
        self.assertEqual((app, fam['base']), (S2, self.dump / 'game_switch2'))
        self.assertIsNone(fam.get('under'))
        self.assertEqual(fam.get('sibling_romfs'), {0: self.dump / 'game_switch1/romfs'})
        out = self.dump / 'out_conorig'
        pack_dump.pack_version(fam['base'], app, out, say=lambda s: None, under=fam.get('under'), siblings=fam.get('sibling_romfs'))
        own_names = romfs_image.read_index(out / 'RomFS.img')
        sib_names = romfs_image.read_index(out / 'romfs_programs/0.img')
        self.assertIn('dir/s2', own_names); self.assertNotIn('dir/s1', own_names)
        self.assertIn('dir/s1', sib_names); self.assertNotIn('dir/s2', sib_names)

    def test_scan_dump_matches_scan_nup_selection_and_checks_title_id(self):
        with mock.patch.object(nsp.gamemod, 'load', side_effect=self.jamboree_profiles):
            app, fam = nsp.scan_dump(self.dump)
            self.assertEqual((app, fam['base']), (S1, self.dump / 'game_switch1'))
            self.assertIsNone(fam.get('under'))
            app, fam = nsp.scan_dump(self.dump, want=S2)
            self.assertEqual((app, fam['base'], fam.get('under')), (S2, self.dump / 'game_switch2', self.dump / 'game_switch1/romfs'))
            app, fam = nsp.scan_dump(self.dump, program=1, packed_with=S1)
            self.assertEqual((app, fam['base'], fam['updates'], fam.get('under')), (S2, self.dump / 'game_switch2', [], self.dump / 'game_switch1/romfs'))
            ed = nsp.edition_control(self.dump / 'work', S1, {'dump': True}, self.dump)
            self.assertEqual((nsp.nacp.name(ed / 'control.nacp'), (ed / 'icon.jpg').read_bytes()), ('Test Game S2', b'\xff\xd8s2 icon'))
            with self.assertRaises(nsp.BuildError): nsp.scan_dump(self.dump, want=0x0100F00000090000, program=1)
            with self.assertRaises(nsp.BuildError): nsp.scan_dump(self.dump, program=2)
            with self.assertRaises(nsp.BuildError): nsp.scan_dump(self.dump, package='v65536')

    def test_survey_dump_layered_and_sibling(self):
        out_l = self.dump / 'survey_layered'
        nsp.survey_dump(self.dump / 'game_switch2', out_l, under=self.dump / 'game_switch1/romfs')
        rows_l = (out_l / 'romfs_manifest.tsv').read_text().splitlines()[1:]
        self.assertTrue(any(r.startswith('/dir/s1\t') and '\tprogram:0' not in r for r in rows_l))
        self.assertTrue(any(r.startswith('/dir/s2\t') for r in rows_l))
        out_s = self.dump / 'survey_sibling'
        nsp.survey_dump(self.dump / 'game_switch2', out_s, siblings={0: self.dump / 'game_switch1/romfs'})
        rows_s = (out_s / 'romfs_manifest.tsv').read_text().splitlines()[1:]
        self.assertTrue(any(r.startswith('/dir/s1\t') and r.endswith('\tprogram:0') for r in rows_s))

    def run_main(self, dump, *opts):   # → the title ID the run reaches the survey with (no profile for the synthetic title), or what stopped it first
        args = nsp.parse_args([str(dump), *opts])
        seen = {}
        def stop(src, app, *a, **k): seen['app'] = app; raise Stop()
        with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'WORK_DIR', ''), mock.patch.object(nsp, 'PROD_KEYS', ''), \
             mock.patch.object(nsp, 'PROGRAM_INDEX', 0), mock.patch.object(nsp, 'TITLE_ID', ''), mock.patch.object(nsp, 'apple_silicon', return_value=True), \
             mock.patch.object(nsp, 'survey', side_effect=stop), mock.patch.object(nsp, 'say'), \
             mock.patch.object(nsp, 'ask', side_effect=AssertionError('asked for something')), mock.patch.object(nsp, 'package_reader', side_effect=AssertionError('read a package')):
            try: nsp.main(args)
            except Stop: return seen['app']
            except (SystemExit, nsp.BuildError) as e: return e
        return None

    def test_aoc_dir_and_program_in_main(self):
        aoc = self.dump.parent / 'aoc'; aoc.mkdir()
        self.assertEqual(self.run_main(self.dump, '--aoc-dir', str(aoc)), S2)   # unregistered Switch 2 Edition defaults to Switch 2 program (matching NUP)
        self.assertEqual(self.run_main(self.dump, '--aoc-dir', str(aoc), '--program', '0'), S1)
        self.assertEqual(self.run_main(self.dump, '--aoc-dir', str(aoc), '--program', '1'), S2)
        with mock.patch.object(nsp.gamemod, 'load', side_effect=self.jamboree_profiles), mock.patch.object(nsp.gamemod, 'by_title', return_value=None):
            self.assertEqual(self.run_main(self.dump, '--aoc-dir', str(aoc)), S1)   # with program_of, starts in program 0
        (self.dump / 'dlc/0100f00000011001/0/romfs').mkdir(parents=True)
        (self.dump / 'dlc/0100f00000011001/0/romfs/f').write_text('dlc')
        self.assertIsInstance(self.run_main(self.dump, '--aoc-dir', str(aoc)), nsp.BuildError)   # its own DLC and --aoc-dir together: refused cleanly as BuildError


if __name__ == '__main__':
    unittest.main()
