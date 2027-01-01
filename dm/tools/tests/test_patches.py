"""The rewriter's per-build patch files (dm/tools/sdk_patches.py, dm/games/<id>/patches.py, loaded by dm/tools/patch_nso.py): no build ID is claimed twice, every entry has
the form patch_nso.py expects, a game's file names only builds of its own profile's non-sdk modules, sdk_patches.py only sdk modules some profile ships; and the NSP script's
rewrite step keys its reuse on the patch files of the game's builds only. No game files needed (temporary files only in a temporary folder)."""
import glob
import importlib.util
import os
from pathlib import Path
import re
import runpy
import shutil
import sys
import tempfile
import types
from typing import Any
import unittest
from unittest import mock

_tests_dir = str(Path(__file__).resolve().parent)
if _tests_dir not in sys.path:
    sys.path.insert(0, _tests_dir)
from patch_fixtures import (   # noqa: E402
    MODS,
    REGISTRY_CODE,
    REPO,
    STUB_ADDRESS_CODE,
    builds_of,
)
import docs_patches   # noqa: E402
import game   # noqa: E402

HEX = re.compile(r'[0-9a-f]+$')


class Registry(unittest.TestCase):
    def test_stub_data_address_accepts_interleaved_low_instruction(self):
        import struct
        from nso_asm import ADRP, LDRX
        words = [ADRP(8, 0, 0x123450), ADRP(9, 4, 0x456700), LDRX(8, 8, 0x450 // 8)]
        env = {'struct': struct, 'ORIG_TEXT': struct.pack('<3I', *words)}
        exec(STUB_ADDRESS_CODE, env)
        self.assertEqual(env['stub_address'](0, 'test', 8), 0x123450)
        with self.assertRaisesRegex(AssertionError, 'adrp register'): env['stub_address'](4, 'test', 8)
        with self.assertRaisesRegex(AssertionError, 'invalid address'): env['stub_address'](0, 'test', 0)

    def test_no_build_claimed_twice(self):
        for kind in ('CUTS', 'ALIAS_CUTS', 'OBS', 'FRAME_STEP', 'STUBS', 'CAPABILITIES'):
            seen = {}
            for p, m in MODS.items():
                for bid in getattr(m, kind, {}):
                    self.assertNotIn(bid, seen, f'{kind} of {bid} in {seen.get(bid)} and {p}'); seen[bid] = p

    def test_entry_forms(self):
        for p, m in MODS.items():
            for bid, cuts in getattr(m, 'CUTS', {}).items():
                self.assertRegex(bid, r'^[0-9a-f]{32}$')
                for off, ob, nb, why in cuts:
                    self.assertTrue(isinstance(off, int) and HEX.match(ob) and HEX.match(nb) and len(ob) == len(nb) and len(ob) % 8 == 0 and why, f'{p} {bid} {off:#x}')
            for bid, offs in getattr(m, 'ALIAS_CUTS', {}).items():
                self.assertRegex(bid, r'^[0-9a-f]{32}$')
                own = {c[0] for c in getattr(m, 'CUTS', {}).get(bid, [])}
                self.assertTrue(offs and len(offs) == len(set(offs)) and set(offs) <= own, f'{p} ALIAS_CUTS {bid}: not offsets of its CUTS')
            for bid, gates in getattr(m, 'OBS', {}).items():
                for off, oid, word, why in gates:
                    self.assertTrue(isinstance(off, int) and isinstance(oid, int) and HEX.match(word) and len(word) == 8 and why, f'{p} {bid} {off:#x}')
            for kind in ('FRAME_STEP', 'STUBS'):
                for bid, fn in getattr(m, kind, {}).items():
                    self.assertTrue(callable(fn), f'{p} {kind} {bid}')
            for bid, names in getattr(m, 'CAPABILITIES', {}).items():
                self.assertRegex(bid, r'^[0-9a-f]{32}$')
                self.assertEqual(len(names), len(set(names)))
                for name in names: self.assertRegex(name, r'^[A-Z][A-Z0-9_]*$')
            self.assertFalse({k for k in vars(m) if k.isupper() and k not in ('CUTS', 'ALIAS_CUTS', 'OBS', 'FRAME_STEP', 'STUBS', 'CAPABILITIES', 'MATCH_CUTS', 'MATCH_FRAME_STEP', 'MATCH_STUBS', 'BINDING')} - set(dir(__import__('nso_asm'))),
                             f'{p}: a table patch_nso.py does not read')
            # every patch file states each patch's binding (docs_patches.py "Binding"), and no goal is tighter than the binding now
            self.assertTrue(getattr(m, 'BINDING', None), f'{p}: no BINDING (docs/agents/game-patches.md, "Binding")')
            for e in m.BINDING: self.assertIsNone(docs_patches.binding_error(e, own=p.name == 'patches.py'), f'{p}')

    def test_patch_classification_invariants(self):
        import patch_classify
        self.assertEqual(patch_classify.audit(), [])

    def test_unreviewed_goals_stay_in_a_games_own_build_bound_patches(self):
        e = {'what': 'a cut', 'now': 'build', 'goal': 'unreviewed', 'purpose': 'memory', 'why': 'found at bring-up'}
        self.assertIsNone(docs_patches.binding_error(e, own=True))
        self.assertIsNotNone(docs_patches.binding_error(e))   # sdk_patches.py, host rows, translator rules and switches review theirs
        self.assertIsNotNone(docs_patches.binding_error(dict(e, now='game'), own=True))
        self.assertIsNotNone(docs_patches.binding_error(dict(e, blocked='why'), own=True))
        self.assertEqual(docs_patches.status(e), 'unreviewed')
        reviewed = (dict(e, goal='sdk'), [], {'a', 'b'})
        self.assertLess(docs_patches.payoff(reviewed), docs_patches.payoff((e, [], {'a', 'b', 'c'})))   # after every reviewed gap

    def test_function_match_rules(self):
        from nso_match import validate
        for p, m in MODS.items():
            for module, rules in getattr(m, 'MATCH_CUTS', {}).items():
                if p.name == 'sdk_patches.py':   # SDK-wide: Nintendo's sdk module of any game
                    self.assertEqual(module, 'sdk')
                else:
                    self.assertEqual(p.name, 'patches.py')
                    self.assertIn(module, game.load(p.parent.name).words('modules'))
                    self.assertNotEqual(module, 'sdk', 'SDK fixes belong in sdk_patches.py, for every game')
                self.assertTrue(rules)
                for rule in rules: validate(rule)

    def test_engine_rules(self):
        # engine-wide rules (engine_patches.py): function-matched cuts and stubs of a game's own modules, never of Nintendo's sdk, whatever the profile
        from nso_match import validate, validate_stub
        m = runpy.run_path(str(REPO / 'dm/tools/engine_patches.py'))
        self.assertTrue(m['MATCH_CUTS'])
        self.assertFalse({k for k in m if k.isupper()} - {'MATCH_CUTS', 'MATCH_STUBS'}, 'engine_patches.py holds only MATCH_CUTS and MATCH_STUBS: no build-keyed tables')
        for module, rules in m['MATCH_CUTS'].items():
            self.assertNotEqual(module, 'sdk', "Nintendo's SDK fixes belong in sdk_patches.py")
            for rule in rules: validate(rule)
        for module, rules in m.get('MATCH_STUBS', {}).items():
            self.assertNotEqual(module, 'sdk', "Nintendo's SDK fixes belong in sdk_patches.py")
            for rule in rules: validate_stub(rule)

    def test_engine_patches_import_and_path_loader_parity(self):
        import engine_patches
        import tool_inputs
        m = runpy.run_path(str(REPO / 'dm/tools/engine_patches.py'))
        for tbl in ('MATCH_CUTS', 'MATCH_STUBS'):
            imp_tbl = getattr(engine_patches, tbl)
            path_tbl = m[tbl]
            self.assertEqual(list(imp_tbl), list(path_tbl), tbl)
            for mod in imp_tbl:
                self.assertEqual([r['name'] for r in imp_tbl[mod]], [r['name'] for r in path_tbl[mod]], (tbl, mod))
        tracked = set(tool_inputs.rewriter_tool_files(REPO))
        pkg_files = set((REPO / 'dm/tools/patches').glob('*.py'))
        self.assertIn(REPO / 'dm/tools/patches/__init__.py', pkg_files)
        self.assertTrue(pkg_files <= tracked, sorted(pkg_files - tracked))

    def test_function_matched_frame_steps(self):
        # one frame step per main, in a game's own patches.py; its stub writes only inside the function it was matched by and the other functions it names (docs_patches.frame_step_sites
        # with that base), and writes no site in another function it could not find (ctx.others[label] None)
        from nso_match import validate_stub
        for p, m in MODS.items():
            for kind, module, rules in ((table_kind, mod_name, entries) for table_kind in ('MATCH_FRAME_STEP', 'MATCH_STUBS') for mod_name, entries in getattr(m, table_kind, {}).items()):
                self.assertEqual((p.name, module), ('patches.py', 'main'), f'{p}')
                self.assertTrue(rules)
                if kind == 'MATCH_FRAME_STEP':
                    self.assertEqual(len({r['name'] for r in rules}), 1, f'{p}: a main has one frame step')
                for rule in rules:
                    if 'fps_required' in rule:
                        self.assertEqual(kind, 'MATCH_STUBS'); self.assertIsInstance(rule['fps_required'], bool)
                    validate_stub({k: v for k, v in rule.items() if k != 'fps_required'})
                    if 'find' in rule or 'locate' in rule:   # the finder/locator resolves the anchor and any companion functions together
                        for found in rule['reviewed']:
                            sites, _, in_others, _ = docs_patches.frame_step_sites(rule['stub'], base=0x100000, others=rule.get('others', ()), found=found)
                            self.assertTrue(sites or any(in_others.values()), f'{p}: {rule["name"]} writes no site')
                            if 'size' in rule:
                                self.assertTrue(all(0x100000 <= off < 0x100000 + rule['size'] for off, _ in sites), f'{p}: {rule["name"]} writes outside its function')
                            # Import anchors may also return verified sites before or after their own function.
                            # Moving the anchor moves every such site, while independently located companions stay put.
                            moved, _, moved_others, _ = docs_patches.frame_step_sites(rule['stub'], base=0x101000, others=rule.get('others', ()), found=found)
                            self.assertEqual(moved, [(off + 0x1000, why) for off, why in sites])
                            self.assertEqual(moved_others, in_others)
                            for label, got in in_others.items():
                                self.assertTrue(all(0 <= off < docs_patches.OTHER_STEP for off, _ in got), f'{p}: {label} writes outside its function')
                        continue
                    sites, _, in_others, _ = docs_patches.frame_step_sites(rule['stub'], base=0x100000, others=rule.get('others', {}))
                    self.assertTrue(sites, f'{p}: {rule["name"]} writes no site')
                    for off, why in sites: self.assertTrue(0x100000 <= off < 0x100000 + rule['size'], f'{p}: {rule["name"]} site {off:#x} outside its function')
                    for label, got in in_others.items():   # a function named only as a precondition (its fields read) has no site
                        for off, why in got: self.assertTrue(0 <= off < rule['others'][label]['size'], f'{p}: {label} site {off:#x} outside its function')
                    if rule.get('others'):   # none found: the stub leaves those parts out
                        rest = []
                        ctx = types.SimpleNamespace(here=lambda: 0x8000000, emit=lambda w: None, site=lambda off, orig: None, put=lambda off, words, why, rest=rest: rest.append(off),
                                                                 state=0x9000000, render_scale=0, step_max=0, base=0x100000, others={label: None for label in rule['others']}, capabilities=set(), fps_ready=False)
                        rule['stub'](ctx)
                        self.assertTrue(all(0x100000 <= off < 0x100000 + rule['size'] for off in rest), f'{p}: {rule["name"]} writes outside its function without its others')
                        if rule.get('fps_required'): self.assertFalse(ctx.fps_ready, f'{p}: incomplete correction enables a native frame target')

    def test_mario_kart_world_declares_its_largest_step(self):
        # its stub caps the step it gives the game at 2 (mov w8,#2; csel ls), the game's own intervals, and says so (ctx.step_max), or the host holds frames 3 vsyncs while the game
        # steps 2 (slow motion) and loses the debt it pays back with a step of 3
        m = MODS[REPO / 'dm/games/0400C3F00006E000/patches.py']
        rule = m.MATCH_FRAME_STEP['main'][0]
        words = []
        ctx = types.SimpleNamespace(here=lambda: 0x8000000, emit=words.append, site=lambda off, orig: None, put=lambda off, words, why: None, state=0x9000000,
                                    render_scale=0, step_max=0, base=0x100000, others={}, found=rule['reviewed'][0], capabilities=set(), address=lambda off: 0)
        rule['stub'](ctx)
        self.assertIn(0x52800048, words)   # mov w8,#2: the cap
        self.assertEqual(ctx.step_max, 2)

    def test_game_files_name_their_own_builds(self):
        for p, m in MODS.items():
            if p.name != 'patches.py' or not (p.parent / 'game.tsv').is_file(): continue
            own = builds_of(p.parent.name)
            for kind in ('CUTS', 'OBS', 'FRAME_STEP', 'STUBS', 'CAPABILITIES'):
                for bid in getattr(m, kind, {}):
                    self.assertIn(bid, own, f'{p}: {kind} of {bid}, which is no build of profile {p.parent.name}')
                    self.assertNotEqual(own[bid], 'sdk', f'{p}: {bid} is an sdk build; its patches go in dm/tools/sdk_patches.py')

    def test_sdk_file_names_sdk_builds(self):
        sdk = {bid for g in game.all_games() for bid, m in builds_of(g).items() if m == 'sdk'}
        m = MODS[REPO / 'dm/tools/sdk_patches.py']
        self.assertFalse(getattr(m, 'OBS', {}) or getattr(m, 'FRAME_STEP', {}) or getattr(m, 'STUBS', {}))
        for bid in getattr(m, 'CUTS', {}): self.assertIn(bid, sdk, f'sdk_patches.py: {bid} is no sdk build of any profile')


class ExternalRegistry(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)
        self.tools = self.tmp / 'repo/tools'; self.tools.mkdir(parents=True)
        (self.tools / 'sdk_patches.py').write_text('')
        (self.tools / 'engine_patches.py').write_text('')
        self.gid = '0100000000000000'
        self.external = self.tmp / 'profiles'

    def patch_file(self, root, text):
        p = root / self.gid / 'patches.py'; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(text)
        return p

    def registry(self, roots=None, *, raw=None):
        ns: dict[str, Any] = dict(__file__=str(self.tools / 'patch_nso.py'), os=os, glob=glob, importlib=importlib)   # exec adds the registry's tables to these globals
        val = game.join_games_dir(roots or [self.external]) if raw is None else raw
        with mock.patch.dict(os.environ, DM_GAMES_DIR=val):
            exec(REGISTRY_CODE, ns)
        return ns['PATCHES'], ns['PATCH_WHERE']

    def test_external_registered_patches_are_loaded(self):
        bid = '5e' * 16
        p = self.patch_file(self.external, f"CUTS = {{'{bid}': []}}\nOBS = {{'{bid}': []}}\nFRAME_STEP = {{'{bid}': lambda ctx: None}}\n")
        tables, where = self.registry()
        for kind in ('CUTS', 'OBS', 'FRAME_STEP'):
            self.assertIn(bid, tables[kind]); self.assertEqual(Path(where[kind, bid]), p)

    def test_external_patches_under_path_separator_directory(self):
        bid = '5e' * 16
        odd = self.tmp / f'Tomb Raider IV{os.pathsep}V{os.pathsep}VI' / 'profile'
        p = self.patch_file(odd, f"CUTS = {{'{bid}': []}}\n")
        for kw in ({'roots': [odd, self.external]}, {'raw': str(odd)}):
            with self.subTest(kw=kw):
                tables, where = self.registry(**kw)
                self.assertIn(bid, tables['CUTS'])
                self.assertEqual(Path(where['CUTS', bid]), p)

    def test_shared_rules_merge_by_module(self):
        (self.tools / 'sdk_patches.py').write_text("MATCH_CUTS = {'sdk': ['sdk rule']}\n")
        (self.tools / 'engine_patches.py').write_text("MATCH_CUTS = {'main': ['engine rule'], 'sdk': ['engine sdk rule']}\nMATCH_STUBS = {'main': ['engine stub']}\n")
        tables, _ = self.registry()
        self.assertEqual(tables['SDK_MATCH_CUTS'], {'sdk': ['sdk rule', 'engine sdk rule'], 'main': ['engine rule']})
        self.assertEqual(tables['SDK_MATCH_STUBS'], {'main': ['engine stub']})

    def test_repository_patches_under_bracketed_directory(self):
        tools = self.tmp / 'game [0400486024DEC000][v131072]' / 'dm/tools'; tools.mkdir(parents=True)
        for f in ('sdk_patches.py', 'engine_patches.py'): (tools / f).write_text('')
        bid = '6a' * 16
        patch = self.patch_file(tools.parent / 'games', f"FRAME_STEP = {{'{bid}': lambda ctx: None}}\n")
        with mock.patch.object(self, 'tools', tools):
            tables, where = self.registry()
        self.assertIn(bid, tables['FRAME_STEP'])
        self.assertEqual(Path(where['FRAME_STEP', bid]).resolve(), patch.resolve())

    def test_derived_profile_keeps_repository_match_rules(self):
        self.patch_file(self.tools.parent / 'games', "MATCH_CUTS = {'main': ['repository']}\n")
        self.patch_file(self.external, "MATCH_CUTS = {'main': ['external']}\n")
        tables, _ = self.registry()
        self.assertEqual(tables['MATCH_CUTS'][self.gid], {'main': ['repository']})

    def test_frame_step_rules_are_scoped_like_match_rules(self):
        self.patch_file(self.tools.parent / 'games', "MATCH_FRAME_STEP = {'main': ['repository']}\n")
        self.patch_file(self.external, "MATCH_FRAME_STEP = {'main': ['external']}\n")
        tables, _ = self.registry()
        self.assertEqual(tables['MATCH_FRAME_STEP'][self.gid], {'main': ['repository']})

    def test_native_stub_rules_are_scoped_like_match_rules(self):
        self.patch_file(self.tools.parent / 'games', "MATCH_STUBS = {'main': ['repository']}\n")
        self.patch_file(self.external, "MATCH_STUBS = {'main': ['external']}\n")
        tables, _ = self.registry()
        self.assertEqual(tables['MATCH_STUBS'][self.gid], {'main': ['repository']})

    def test_external_rules_cannot_enroll_a_repository_profile(self):
        (self.tools.parent / 'games' / self.gid).mkdir(parents=True)
        self.patch_file(self.external, "MATCH_CUTS = {'main': ['external']}\n")
        tables, _ = self.registry()
        self.assertNotIn(self.gid, tables['MATCH_CUTS'])

    def test_provisional_profile_can_supply_match_rules(self):
        self.patch_file(self.external, "MATCH_CUTS = {'main': ['external']}\n")
        tables, _ = self.registry()
        self.assertEqual(tables['MATCH_CUTS'][self.gid], {'main': ['external']})

    def test_provisional_rules_follow_the_first_profile(self):
        second = self.tmp / 'second'
        self.patch_file(second, "MATCH_CUTS = {'main': ['second']}\n")
        first = self.patch_file(self.external, "MATCH_CUTS = {'main': ['first']}\n")
        tables, _ = self.registry([self.external, second])
        self.assertEqual(tables['MATCH_CUTS'][self.gid], {'main': ['first']})
        first.unlink()   # a selected profile with no rules must not inherit another directory's rules
        tables, _ = self.registry([self.external, second])
        self.assertNotIn(self.gid, tables['MATCH_CUTS'])

    def test_repeated_roots_do_not_load_a_file_twice(self):
        self.patch_file(self.external, "CUTS = {'" + '5e' * 16 + "': []}\n")
        alias = self.tmp / 'alias'; alias.symlink_to(self.external, target_is_directory=True)
        tables, _ = self.registry([self.external, self.external, alias])
        self.assertEqual(len(tables['CUTS']), 1)

    def test_distinct_files_cannot_claim_the_same_build(self):
        text = "CUTS = {'" + '5e' * 16 + "': []}\n"
        self.patch_file(self.tools.parent / 'games', text)
        self.patch_file(self.external, text)
        with self.assertRaisesRegex(AssertionError, 'in both'):
            self.registry()


class RewriteKey(unittest.TestCase):
    def test_patch_files_of_the_games_builds(self):
        spec = importlib.util.spec_from_file_location('build_ipa_from_nsp', REPO / 'scripts/build_ipa_from_nsp.py')
        assert spec is not None and spec.loader is not None
        nsp = importlib.util.module_from_spec(spec); spec.loader.exec_module(nsp)
        tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, tmp)
        gid = '01000F0002BB6000'   # Wargroove: a kept build-bound main in its own patches.py, an sdk build in sdk_patches.py
        for bid, m in builds_of(gid).items():
            if m in ('main', 'sdk'): (tmp / m).write_bytes(b'NSO0' + bytes(0x3c) + bytes.fromhex(bid))
        got = nsp.patch_files(REPO, tmp, ['main', 'sdk'])
        self.assertEqual(got, [REPO / 'dm/tools/sdk_patches.py', REPO / 'dm/tools/engine_patches.py', REPO / 'dm/games' / gid / 'patches.py'])
        (tmp / 'main').write_bytes(b'NSO0' + bytes(0x3c) + bytes(16)); (tmp / 'sdk').write_bytes(b'NSO0' + bytes(0x3c) + bytes(16))
        sdk_wide = [REPO / 'dm/tools/sdk_patches.py', REPO / 'dm/tools/engine_patches.py']   # their SDK-wide and engine-wide MATCH_CUTS apply to any build, so they always count
        self.assertEqual(nsp.patch_files(REPO, tmp, ['main', 'sdk']), sdk_wide)   # an unregistered build: no game's patch file counts
        self.assertEqual(nsp.patch_files(REPO, tmp, ['main', 'sdk'], gid), sdk_wide + [REPO / 'dm/games' / gid / 'patches.py'])
        # Switch 2 TotK shares its ScreenPicker rule via engine_patches.py (always in sdk_wide), so edits invalidate its rewrite cache.
        self.assertEqual(nsp.patch_files(REPO, tmp, ['main'], '0400F2C0115B6001'), sdk_wide + [REPO / 'dm/games/0400F2C0115B6001/patches.py'])
        g = game.load(gid)
        self.assertNotIn(REPO / 'dm/games' / gid / 'patches.py', nsp.profile_files(g))   # only the rewrite step reads it

    def test_patch_files_of_a_provisional_profile(self):
        spec = importlib.util.spec_from_file_location('build_ipa_from_nsp', REPO / 'scripts/build_ipa_from_nsp.py')
        assert spec is not None and spec.loader is not None
        nsp = importlib.util.module_from_spec(spec); spec.loader.exec_module(nsp)
        tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, tmp)
        bid = '5e' * 16   # a build that no repository profile knows
        (tmp / 'exe').mkdir(); (tmp / 'exe/main').write_bytes(b'NSO0' + bytes(0x3c) + bytes.fromhex(bid))
        mine, other = tmp / 'profiles/0100000000000000/patches.py', tmp / 'profiles/0100000000000001/patches.py'
        for f, text in ((mine, f"CUTS = {{'{bid}': []}}\n"), (other, "CUTS = {'" + '6f' * 16 + "': []}\n")):
            f.parent.mkdir(parents=True); f.write_text(text)
        sdk_wide = [REPO / 'dm/tools/sdk_patches.py', REPO / 'dm/tools/engine_patches.py']
        with mock.patch.dict(os.environ, {'DM_GAMES_DIR': str(tmp / 'profiles')}):
            self.assertEqual(nsp.patch_files(REPO, tmp / 'exe', ['main']), sdk_wide + [mine])   # of the games' files, only the one that names the module's build
            self.assertEqual(nsp.patch_files(REPO, tmp / 'exe', ['main'], '0100000000000001'), sdk_wide + [mine, other])   # the selected game's file counts for any build
        with mock.patch.dict(os.environ, {'DM_GAMES_DIR': ''}):
            self.assertEqual(nsp.patch_files(REPO, tmp / 'exe', ['main']), sdk_wide)
        with mock.patch.dict(os.environ, {'DM_GAMES_DIR': os.pathsep.join([str(tmp / 'profiles')] * 2)}):
            self.assertEqual(nsp.patch_files(REPO, tmp / 'exe', ['main']), sdk_wide + [mine])
        odd = tmp / f'Tomb Raider IV{os.pathsep}V{os.pathsep}VI' / 'profile'
        odd_patch = odd / '0100000000000002/patches.py'; odd_patch.parent.mkdir(parents=True)
        odd_patch.write_text(f"CUTS = {{'{bid}': []}}\n")
        for val in (game.join_games_dir([odd, tmp / 'profiles']), str(odd)):
            with mock.patch.dict(os.environ, {'DM_GAMES_DIR': val}):
                self.assertIn(odd_patch, nsp.patch_files(REPO, tmp / 'exe', ['main']))


if __name__ == '__main__':
    unittest.main()
