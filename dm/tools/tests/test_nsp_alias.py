"""NSP script: a title ID no profile has, whose main is a build a profile registers (a regional release of the same build, GitHub issue #114), packs from a profile derived
from that one (same_build, game.py by_build, derive_profile with the folder's title ID, main.npdm's program ID and the prewarm list players of that title recorded). No game files, keys
or Xcode needed (temporary files only)."""
import gzip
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
sys.path.insert(0, str(REPO / 'dm/games')); sys.path.insert(0, str(REPO / 'dm/tools'))
import game, nacp, profile_guess
spec = importlib.util.spec_from_file_location('build_ipa_from_nsp', REPO / 'scripts/build_ipa_from_nsp.py')
nsp = importlib.util.module_from_spec(spec); spec.loader.exec_module(nsp)
nsp.pg, nsp.nacp = profile_guess, nacp   # main sets them

PROFILE, OTHER, PROGRAM = 0x0100AAAA00000000, 0x0100AAAA00FFF000, 0x0100AAAA00FFF000
BID, UPD_BID = 'ab' * 16, 'cd' * 16


OWN_LIST = '# The profile\'s\nC\t00000000000000a1_b\nR\taa0100\nC\t00000000000000a0_b\n'
TITLE_LIST = '# The title\'s\nG\t00000000000000c1\t00000000000000c0\nC\t00000000000000a0_b\nR\taa01000000\nR\taa0101\nC\t00000000000000b0_b\nR\taa0101\nM\t-\taa0100\n'


def nso(path, bid):   # an NSO header: the build ID at +0x40
    path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(b'NSO0' + bytes(0x3c) + bytes.fromhex(bid) + bytes(0x50))


class Alias(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)
        prof = self.tmp / 'games' / f'{PROFILE:016X}'; prof.mkdir(parents=True)
        (prof / 'game.tsv').write_text('\n'.join([f'title_id\t{PROFILE:016X}', f'program_id\t{PROFILE:016X}', 'name\tTest Game', 'modules\tmain',
                                                  f'build\tv0\t1.0.0\tmain={BID}', 'package\tv0', 'shader_versions\tv0', 'pad_layout\tfull']) + '\n')
        (prof / 'shader_map.tsv').write_text('# made again from the build\n')
        for cm in (mock.patch.dict(os.environ, {'DM_GAMES_DIR': str(self.tmp / 'games')}), mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'say', lambda m: None)):
            cm.__enter__(); self.addCleanup(cm.__exit__, None, None, None)

    def test_by_build(self):
        self.assertEqual(game.by_build(BID).id, f'{PROFILE:016X}')
        self.assertIsNone(game.by_build(UPD_BID))
        self.assertIsNone(game.by_title(OTHER))

    def test_same_build_tries_the_update_then_the_base(self):
        seen = []
        def fake_run(cmd, log, env=None, cwd=None, on_line=None, ok=()):   # nx_extract: the update's main is another build, the base game's is the profile's
            seen.append(cmd[3]); nso(Path(cmd[4]) / 'ExeFS/main', UPD_BID if cmd[3] != '-' else BID)
        fam = {'base': self.tmp / 'base.nsp', 'updates': [(65536, self.tmp / 'upd.nsp')], 'dlc': []}
        with mock.patch.object(nsp, 'find_nx_extract', lambda *a: 'nx'), mock.patch.object(nsp, 'run', fake_run):
            g, ver, bid = nsp.same_build(self.tmp, OTHER, fam, self.tmp / 'prod.keys', REPO, {})
        self.assertEqual((g.id, ver, bid), (f'{PROFILE:016X}', 'v0', BID))
        self.assertEqual(seen, [fam['updates'][0][1], '-'])
        with mock.patch.object(nsp, 'find_nx_extract', lambda *a: 'nx'), mock.patch.object(nsp, 'run', lambda cmd, log, **k: nso(Path(cmd[4]) / 'ExeFS/main', UPD_BID)):
            self.assertIsNone(nsp.same_build(self.tmp, OTHER, fam, self.tmp / 'prod.keys', REPO, {}))

    def test_same_build_goes_on_past_a_sparse_base(self):
        seen = []
        def fake_run(cmd, log, env=None, cwd=None, on_line=None, ok=()):   # nx_extract: the update's main is another build; the sparse base alone exits 4 without a main
            seen.append((cmd[3], ok))
            if cmd[3] != '-': nso(Path(cmd[4]) / 'ExeFS/main', UPD_BID)
            elif 4 not in ok: raise nsp.BuildError('nx_extract exit code 4')
        fam = {'base': self.tmp / 'base.nsp', 'updates': [(65536, self.tmp / 'upd.nsp')], 'dlc': []}
        with mock.patch.object(nsp, 'find_nx_extract', lambda *a: 'nx'), mock.patch.object(nsp, 'run', fake_run):
            self.assertIsNone(nsp.same_build(self.tmp, OTHER, fam, self.tmp / 'prod.keys', REPO, {}))
        self.assertEqual(seen, [(fam['updates'][0][1], ()), ('-', (4,))])

    def test_same_build_goes_on_past_an_unreadable_base_when_an_update_supplies_the_code(self):
        seen = []
        def fake_run(cmd, log, env=None, cwd=None, on_line=None, ok=()):   # nx_extract: the update's main is another build; the base game alone fails its hash check
            seen.append(cmd[3])
            if cmd[3] != '-': nso(Path(cmd[4]) / 'ExeFS/main', UPD_BID)
            else: raise nsp.BuildError('nx_extract exit code 1')
        fam = {'base': self.tmp / 'base.nsp', 'updates': [(65536, self.tmp / 'upd.nsp')], 'dlc': []}
        with mock.patch.object(nsp, 'find_nx_extract', lambda *a: 'nx'), mock.patch.object(nsp, 'run', fake_run):
            self.assertIsNone(nsp.same_build(self.tmp, OTHER, fam, self.tmp / 'prod.keys', REPO, {}))
        self.assertEqual(seen, [fam['updates'][0][1], '-'])
        base_only = {'base': self.tmp / 'base.nsp', 'updates': [], 'dlc': []}   # no update: the base game is the code, so its failure still stops the lookup
        with mock.patch.object(nsp, 'find_nx_extract', lambda *a: 'nx'), mock.patch.object(nsp, 'run', fake_run):
            with self.assertRaises(nsp.BuildError):
                nsp.same_build(self.tmp, OTHER, base_only, self.tmp / 'prod.keys', REPO, {})

    def test_derived_profile_takes_the_title_and_program_ids(self):
        d = self.tmp / 'extract/v0'; nso(d / 'ExeFS/main', BID)
        meta = bytearray(0xb8); meta[:4] = b'META'; meta[0x20:0x24] = b'ACI0'; meta[0x30:0x38] = b'1.0.0\0\0\0'
        struct.pack_into('<II', meta, 0x70, 0x80, 0x38); meta[0x80:0x84] = b'ACI0'; struct.pack_into('<Q', meta, 0x90, PROGRAM)
        (d / 'ExeFS/main.npdm').write_bytes(bytes(meta))
        g = game.load(f'{PROFILE:016X}'); out = self.tmp / 'derived' / g.id
        nsp.derive_profile(g, out, 'v0', d, ['main'], OTHER)
        h = game.Game(out)
        self.assertEqual((h.title_id, int(h.get('program_id'), 16)), (OTHER, PROGRAM))
        self.assertEqual((h.get('name'), h.get('pad_layout'), h.builds()['v0']['main']), ('Test Game', 'full', BID))
        self.assertFalse((out / 'shader_map.tsv').exists())   # made again from the build's own files
        nsp.derive_profile(g, out, 'v0', d, ['main'], PROFILE)   # the profile's own title: its IDs as they are
        self.assertEqual(game.Game(out).title_id, PROFILE)

    def test_derived_profile_keeps_the_display_version_the_profile_registers_for_the_build(self):
        # a NUP update or a dump has no control data: the game shows what the build row says (the host answers GetDisplayVersion from it by main's build ID)
        d = self.tmp / 'extract/v0'; nso(d / 'ExeFS/main', BID)
        g = game.load(f'{PROFILE:016X}'); out = self.tmp / 'derived' / g.id
        self.assertEqual(nsp.derive_profile(g, out, 'v0', d, ['main']), '1.0.0')
        self.assertEqual(game.Game(out).builds()['v0']['display'], '1.0.0')
        (d / 'control.nacp').write_bytes(bytes(0x3060) + b'2.3.4' + bytes(0x1000))   # the package's own control data comes first
        shutil.rmtree(out); self.assertEqual(nsp.derive_profile(g, out, 'v0', d, ['main']), '2.3.4')
        (d / 'control.nacp').write_bytes(bytes(0x3060) + b'1.0.2 b723' + bytes(0x1000))   # suffixes with spaces stay intact for GetDisplayVersion, while app_version_of stays numeric
        shutil.rmtree(out); self.assertEqual(nsp.derive_profile(g, out, 'v0', d, ['main']), '1.0.2 b723')
        self.assertEqual(game.Game(out).builds()['v0']['display'], '1.0.2 b723')
        self.assertEqual(nsp.app_version_of(d, d, game.Game(out), 'v0'), '1.0.2')
        (d / 'control.nacp').unlink(); nso(d / 'ExeFS/main', UPD_BID)   # a build the profile does not register, with no control data: unknown, as before
        shutil.rmtree(out); self.assertEqual(nsp.derive_profile(g, out, 'v0', d, ['main']), '?')
        self.assertEqual(game.Game(out).builds()['v0']['display'], '?')
        self.assertEqual(nsp.derive_profile(g, out, 'v0', d, ['main'], nup_label='1.8.0'), '1.8.0')
        self.assertEqual(game.Game(out).builds()['v0']['display'], '1.8.0')
        nso(d / 'ExeFS/main', BID)
        self.assertEqual(nsp.derive_profile(g, out, 'v0', d, ['main'], nup_label='1.8.0'), '1.0.0')

    def pack(self, app=OTHER):   # the profile a build packs from, after the steps that make its tables: (its folder, its prewarm list's rows)
        d = self.tmp / 'extract/v0'; nso(d / 'ExeFS/main', BID); g = game.load(f'{PROFILE:016X}'); out = self.tmp / 'derived' / g.id
        repo = self.tmp / 'repo'; (repo / 'dm').mkdir(parents=True, exist_ok=True)
        if not (repo / 'dm/games').exists(): (repo / 'dm/games').symlink_to(self.tmp / 'games')
        with mock.patch.object(game, 'HERE', self.tmp / 'games'):
            nsp.derive_profile(g, out, 'v0', d, ['main'], app); nsp.provisional_prep(sys.executable, repo, {}, self.tmp, game.Game(out))
        self.assertEqual(sum((out / n).is_file() for n in game.MANIFEST_NAMES), 1)   # one list, so no reader takes the other
        raw = game.Game(out).manifest().read_bytes()
        return out, [l for l in (gzip.decompress(raw) if raw.startswith(game.GZIP_MAGIC) else raw).decode().splitlines() if not l.startswith('#')]

    def prewarm_list(self, tid, text, name='pso_manifest.tsv.gz'):   # a repository list: dm/games/<title ID>/, with or without a profile beside it
        p = self.tmp / 'games' / f'{tid:016X}' / name; p.parent.mkdir(exist_ok=True); p.write_bytes(game.gzip_bytes(text) if name.endswith('.gz') else text.encode()); return p

    def test_the_titles_own_prewarm_list_reaches_the_build(self):   # Valiant Hearts 010099700B01A000 has a list, the profile that registers its main (01006C70146A2002) none
        self.prewarm_list(OTHER, TITLE_LIST); self.prewarm_list(0x0100AAAA00EEE000, 'C\t00000000000000e0_b\n')
        rows = [l for l in TITLE_LIST.splitlines() if not l.startswith('#')]
        self.assertEqual(self.pack()[1], rows)
        self.assertEqual(self.pack(PROFILE)[1], [])   # the profile's own title takes no other title's list

    def test_a_title_without_a_list_takes_only_the_profiles(self):
        self.prewarm_list(0x0100AAAA00EEE000, TITLE_LIST)   # an unrelated title's
        out, rows = self.pack()
        self.assertEqual((rows, (out / 'pso_manifest.tsv').read_text()), ([], nsp.EMPTY_TABLES['pso_manifest.tsv']))
        own = self.prewarm_list(PROFILE, OWN_LIST)
        for app in (OTHER, PROFILE):
            with self.subTest(app=f'{app:016X}'): self.assertEqual((self.pack(app)[0] / own.name).read_bytes(), own.read_bytes())

    def test_both_titles_prewarm_lists_are_merged(self):
        own = [l for l in OWN_LIST.splitlines() if not l.startswith('#')]
        for name in game.MANIFEST_NAMES:
            with self.subTest(profile_list=name):
                for p in [*self.tmp.glob('derived'), self.tmp / 'games' / f'{OTHER:016X}']: shutil.rmtree(p, ignore_errors=True)
                for n in game.MANIFEST_NAMES: (self.tmp / 'games' / f'{PROFILE:016X}' / n).unlink(missing_ok=True)
                src = self.prewarm_list(PROFILE, OWN_LIST.rstrip('\n'), name); before = src.read_bytes()
                self.assertEqual(self.pack()[1], own)
                self.prewarm_list(OTHER, TITLE_LIST)   # the title's list came after a first build: its rows arrive in the kept folder
                (self.tmp / 'derived' / f'{PROFILE:016X}/shader_map.tsv').write_text('# split\n')
                out, rows = self.pack()
                # the profile's rows first; of the title's, neither the C row nor the R row the profile has (a longer pipeline key, the same zero-extended), and its repeated row once.
                # An M row is not the R row with its key
                self.assertEqual(rows, own + ['G\t00000000000000c1\t00000000000000c0', 'R\taa0101', 'C\t00000000000000b0_b', 'M\t-\taa0100'])
                self.assertEqual((out / 'shader_map.tsv').read_text(), '# split\n')   # a new list keeps the split's tables
                self.assertEqual(src.read_bytes(), before)   # the repository's list is only read

    def test_a_repeat_build_keeps_the_merged_list(self):
        self.prewarm_list(PROFILE, OWN_LIST); title = self.prewarm_list(OTHER, TITLE_LIST)
        out, rows = self.pack(); p = out / 'pso_manifest.tsv.gz'; st = p.stat(), p.read_bytes()
        self.assertEqual(self.pack()[1], rows); self.assertEqual((p.stat().st_mtime_ns, p.stat().st_ino, p.read_bytes()), (st[0].st_mtime_ns, st[0].st_ino, st[1]))
        shutil.rmtree(out); self.pack(); self.assertEqual(p.read_bytes(), st[1])   # and a fresh folder gets the same bytes
        p.write_bytes(game.gzip_bytes('C\t00000000000000d0_b\n'))   # edited by hand: kept while the lists it was made from are the same
        self.assertEqual(self.pack()[1], ['C\t00000000000000d0_b'])
        self.prewarm_list(OTHER, TITLE_LIST.replace('R\taa0101\n', '')); self.assertEqual(self.pack()[1], [r for r in rows if r != 'R\taa0101'])   # a row taken out of the repository's list goes
        title.unlink(); self.assertEqual(self.pack()[1], [l for l in OWN_LIST.splitlines() if not l.startswith('#')])

    def test_a_damaged_prewarm_list_leaves_the_other(self):
        own, title = ([l for l in t.splitlines() if not l.startswith('#')] for t in (OWN_LIST, TITLE_LIST))
        whole = game.gzip_bytes(TITLE_LIST)
        for name, raw in {'cut short': whole[:-12], 'not deflate': whole[:10] + b'\xff' * 20, 'bad checksum': whole[:-8] + bytes(8), 'header only': whole[:4], 'not text': b'C\t\xff\n'}.items():
            with self.subTest(damage=name):
                shutil.rmtree(self.tmp / 'derived', ignore_errors=True)
                self.prewarm_list(PROFILE, OWN_LIST); self.prewarm_list(OTHER, TITLE_LIST).write_bytes(raw)
                self.assertEqual(self.pack()[1], own)
                self.prewarm_list(PROFILE, OWN_LIST).write_bytes(raw); self.prewarm_list(OTHER, TITLE_LIST)
                self.assertEqual(self.pack()[1], title)

    def test_app_version_normalizes_the_packed_build_before_using_the_label(self):
        d = self.tmp / 'extract/v0'
        g = mock.Mock(builds=lambda: {'v0': {'display': '1.4.0_5'}, 'v1': {'display': 'v1'}})
        self.assertEqual(nsp.app_version_of(d, d, g, 'v0'), '1.4.0')   # a dump has only the profile
        self.assertEqual(nsp.app_version_of(d, d, g, 'v0', '1.8.0'), '1.4.0')
        self.assertEqual(nsp.app_version_of(d, d, g, 'v1', '1.8.0'), '1.8.0')


if __name__ == '__main__':
    unittest.main()
