"""Automatic patch classification and consistency-audit tests. No game files needed."""
import functools
from pathlib import Path
import sys
import types
from typing import Any
import unittest

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import patch_classify   # noqa: E402


def _make_stub(emit_word=None, *, render_scale=0, step_max=0, cap=None, put_other=False):
    def stub(ctx):
        if emit_word is not None:
            ctx.emit(emit_word)
        if render_scale:
            ctx.render_scale = render_scale
        if step_max:
            ctx.step_max = step_max
        if cap:
            ctx.capabilities.add(cap)
        ctx.put(ctx.base + 4, [0xD503201F], 'frame step test' if step_max else 'test site')
        if put_other and ctx.others.get('helper') is not None:
            ctx.put(ctx.others['helper'] + 8, [0xD503201F], 'helper site')
    return stub


class PatchClassification(unittest.TestCase):
    def test_derives_scope_locator_fde_mechanism_and_effects(self):
        # 1. MATCH_CUTS with alias_only + calls -> structural, FDE required, alias_only cut, address space.
        r_alias = patch_classify.classify_rule_group(
            'MATCH_CUTS', 'main',
            [{'name': 'va', 'calls': '_ZN2nn2os21AllocateAddressRegionEPmm', 'find': lambda fn: [], 'alias_only': True}],
            source_kind='game',
        )
        self.assertEqual(r_alias['now'], 'game')
        self.assertEqual(r_alias['locator'], 'structural')
        self.assertTrue(r_alias['fde_required'])
        self.assertEqual(r_alias['mechanism'], 'alias_only cut')
        self.assertEqual(r_alias['inferred_purposes'], ['address space'])
        self.assertIn('alias_only', r_alias['effects'])

        # 2. MATCH_CUTS with fps_60 -> fps_60 trampoline, frame rate.
        r_fps60 = patch_classify.classify_rule_group(
            'MATCH_CUTS', 'main',
            [{'name': 'sched', 'size': 16, 'fingerprints': ['0' * 64], 'fps_60': True, 'cuts': [(0, '1f2003d5', '1f2003d5', 'r')]}],
            source_kind='engine',
        )
        self.assertEqual(r_fps60['now'], 'engine')
        self.assertEqual(r_fps60['locator'], 'fingerprint')
        self.assertEqual(r_fps60['mechanism'], 'fps_60 trampoline')
        self.assertEqual(r_fps60['inferred_purposes'], ['frame rate'])

        # 3. MATCH_STUBS with locate -> structural, no FDE required, distinguishes in-place vs trampoline.
        r_inplace = patch_classify.classify_rule_group(
            'MATCH_STUBS', 'main',
            [{'name': 'inline', 'locate': lambda m: (0x100, None), 'stub': _make_stub(None), 'reviewed': [None]}],
            source_kind='game',
        )
        self.assertEqual(r_inplace['locator'], 'structural')
        self.assertFalse(r_inplace['fde_required'])
        self.assertEqual(r_inplace['mechanism'], 'in-place stub')
        self.assertEqual(r_inplace['sites'], 1)
        self.assertIn('in_place', r_inplace['effects'])
        self.assertIn('no_fde', r_inplace['effects'])

        r_tramp = patch_classify.classify_rule_group(
            'MATCH_STUBS', 'main',
            [{'name': 'tramp', 'locate': lambda m: (0x100, None), 'stub': _make_stub(0x14000000), 'fps_required': True, 'reviewed': [None]}],
            source_kind='game',
        )
        self.assertFalse(r_tramp['fde_required'])
        self.assertEqual(r_tramp['mechanism'], 'trampoline stub')
        self.assertEqual(r_tramp['inferred_purposes'], ['frame rate'])
        self.assertIn('fps_required', r_tramp['effects'])

        # 4. MATCH_FRAME_STEP with capabilities & others.
        r_fs = patch_classify.classify_rule_group(
            'MATCH_FRAME_STEP', 'main',
            [{
                'name': 'fstep', 'size': 16, 'fingerprints': ['0' * 64], 'find': lambda fn: None, 'reviewed': [None],
                'others': ('helper',),
                'stub': _make_stub(0x14000000, render_scale=2, step_max=3, cap='FRAME_STEP_120', put_other=True),
            }],
            source_kind='game',
        )
        self.assertEqual(r_fs['locator'], 'fingerprint + find')
        self.assertTrue(r_fs['fde_required'])
        self.assertEqual(r_fs['mechanism'], 'frame-step stub')
        self.assertEqual(r_fs['sites'], 2)
        self.assertEqual(r_fs['inferred_purposes'], ['frame rate'])
        self.assertIn('cap:FRAME_STEP_120', r_fs['effects'])
        self.assertIn('render_scale=2', r_fs['effects'])
        self.assertIn('step_max=3', r_fs['effects'])

        def rs_stub(ctx):
            ctx.render_scale = 1
            ctx.put(ctx.base + 4, [0xD503201F], "render scale framebuffer size")

        r_rs = patch_classify.classify_rule_group(
            'MATCH_FRAME_STEP', 'main',
            [{'name': 'render scale', 'locate': lambda m: (0x100, None), 'stub': rs_stub, 'reviewed': [None]}],
            source_kind='game',
        )
        self.assertEqual(r_rs['inferred_purposes'], [])

        # 5. sdk_patches.py rules classify as now='sdk'.
        r_sdk = patch_classify.classify_rule_group(
            'MATCH_CUTS', 'sdk',
            [{'name': 'node', 'locate': lambda m: (0x100, []), 'cuts': [(0, '1f2003d5', '1f2003d5', 'r')]}],
            source_kind='sdk',
        )
        self.assertEqual(r_sdk['now'], 'sdk')
        self.assertTrue(r_sdk['fde_required'])   # MATCH_CUTS locate still requires FDEs in nso_match.Image

    def test_fixed_table_classification(self):
        bid = 'ab' * 16
        mod = types.SimpleNamespace(
            CUTS={bid: [(0x100, '1f2003d5', '1f2003d5', 'alias cut')]},
            ALIAS_CUTS={bid: [0x100]},
            OBS={bid: [(0x200, 1, '1f2003d5', 'gate')]},
            FRAME_STEP={bid: _make_stub(0x14000000, step_max=2, cap='FRAME_STEP_120')},
            STUBS={bid: _make_stub(None)},
        )
        items = {item['table']: item for item in patch_classify.classify_fixed_tables(mod)}
        self.assertEqual(items['CUTS']['now'], 'build')
        self.assertEqual(items['CUTS']['locator'], 'fixed')
        self.assertFalse(items['CUTS']['fde_required'])
        self.assertEqual(items['CUTS']['mechanism'], 'alias_only cut')
        self.assertEqual(items['CUTS']['inferred_purposes'], ['address space'])
        self.assertEqual(items['OBS']['mechanism'], 'observation gate')
        self.assertEqual(items['FRAME_STEP']['mechanism'], 'frame-step stub')
        self.assertEqual(items['FRAME_STEP']['inferred_purposes'], ['frame rate'])
        self.assertEqual(items['STUBS']['mechanism'], 'in-place stub')

    def test_audit_fails_closed_on_mismatches(self):
        bid = 'cd' * 16
        base_b = {'what': 'test', 'now': 'game', 'goal': 'game', 'purpose': 'runtime', 'why': 'test'}

        bad_cases = [
            # Stale now='build' after removing STUBS/CUTS
            ('stale_build', types.SimpleNamespace(
                MATCH_STUBS={'main': [{'name': 's', 'locate': lambda m: (0x100, None), 'stub': _make_stub(None), 'reviewed': [None]}]},
                BINDING=[{**base_b, 'now': 'build'}],
            ), 'claims now=build'),
            # now='game' without MATCH_*
            ('game_without_match', types.SimpleNamespace(
                CUTS={bid: [(0x100, '1f2003d5', '1f2003d5', 'c')]},
                BINDING=[base_b],
            ), 'claims now=game'),
            # Build-bound table without now='build'
            ('missing_build', types.SimpleNamespace(
                STUBS={bid: _make_stub(None)},
                BINDING=[{**base_b, 'now': 'engine', 'goal': 'engine'}],
            ), 'without a now=build'),
            # Coexisting CUTS + MATCH_CUTS without build BINDING
            ('cuts_coexist_missing_build', types.SimpleNamespace(
                CUTS={bid: [(0x100, '1f2003d5', '1f2003d5', 'c')]},
                MATCH_CUTS={'main': [{'name': 'c', 'size': 8, 'fingerprints': ['0' * 64], 'cuts': [(0, '1f2003d5', '1f2003d5', 'c')]}]},
                BINDING=[base_b],
            ), 'both CUTS and MATCH_CUTS'),
            # Coexisting FRAME_STEP + MATCH_FRAME_STEP without build BINDING
            ('fs_coexist_missing_build', types.SimpleNamespace(
                FRAME_STEP={bid: _make_stub(0x14000000)},
                MATCH_FRAME_STEP={'main': [{'name': 'fs', 'locate': lambda m: (0x100, None), 'stub': _make_stub(0x14000000), 'reviewed': [None]}]},
                BINDING=[base_b],
            ), 'both FRAME_STEP and MATCH_FRAME_STEP'),
            # now='engine' in game patches.py without importing from engine_patches
            ('fake_engine', types.SimpleNamespace(
                MATCH_CUTS={'main': [{'name': 'own', 'size': 8, 'fingerprints': ['0' * 64], 'cuts': [(0, '1f2003d5', '1f2003d5', 'c')]}]},
                BINDING=[{**base_b, 'now': 'engine', 'goal': 'engine'}],
            ), 'claims now=engine'),
            # alias_only without 'address space'
            ('alias_missing_purpose', types.SimpleNamespace(
                MATCH_CUTS={'main': [{'name': 'va', 'size': 8, 'fingerprints': ['0' * 64], 'alias_only': True, 'cuts': [(0, '1f2003d5', '1f2003d5', 'c')]}]},
                BINDING=[base_b],
            ), "purpose 'address space'"),
            # fps_60 without 'frame rate'
            ('fps60_missing_purpose', types.SimpleNamespace(
                MATCH_CUTS={'main': [{'name': 'fps', 'size': 8, 'fingerprints': ['0' * 64], 'fps_60': True, 'cuts': [(0, '1f2003d5', '1f2003d5', 'c')]}]},
                BINDING=[base_b],
            ), "purpose 'frame rate'"),
        ]
        for label, mod, msg in bad_cases:
            with self.subTest(bad=label):
                errs = patch_classify.audit_module(mod, source_kind='game', label=label, engine_exported=())
                self.assertTrue(any(msg in e for e in errs), errs)

    def test_hidden_fingerprints_in_helpers(self):
        fp = lambda ch: ch * 64
        rodata_sig = bytes.fromhex('a' * 64)

        # 1. Pure structural locate with 64-hex rodata bytes.fromhex(...) stays structural + no-FDE.
        def pure_structural(module):
            _ = bytes.fromhex('b' * 64), rodata_sig
            return 0x100, None

        r_struct = patch_classify.classify_rule_group(
            'MATCH_STUBS', 'main',
            [{'name': 'rodata', 'locate': pure_structural, 'stub': _make_stub(None), 'reviewed': [None]}],
            source_kind='game',
        )
        self.assertEqual(r_struct['locator'], 'structural')
        self.assertFalse(r_struct['fde_required'])
        self.assertEqual(r_struct['fns'], 1)

        # 2. Direct hidden module.locate(size, [fp1, fp2]) downgrades locate -> fingerprint + find, FDE=True, 1 fn x 2 variants.
        def hidden_two_variants(module):
            return module.locate(0x40, ['1' * 64, '2' * 64]), None

        r_vars = patch_classify.classify_rule_group(
            'MATCH_STUBS', 'main',
            [{'name': 'vars', 'locate': hidden_two_variants, 'stub': _make_stub(None), 'reviewed': [None]}],
            source_kind='game',
        )
        self.assertEqual(r_vars['locator'], 'fingerprint + find')
        self.assertTrue(r_vars['fde_required'])
        self.assertEqual(r_vars['fns'], 1)
        self.assertEqual(r_vars['variants'], 2)

        # 3. Transitive helper with closure/table of 6 fingerprinted functions (TotK _variable_sites shape).
        table_a = ((0x100, fp('a')), (0x200, fp('b')), (0x300, fp('c')))
        table_b = (((1, 2), fp('d')), ((3, 4), fp('e')), ((5, 6), fp('f')))

        def helper_check(module):
            for size, digest in table_a:
                module.locate(size, [digest])
            for _, digest in table_b:
                if module.fingerprint(0x400) != digest:
                    return None
            return (0,)

        def outer_find(fn):
            return helper_check(fn.module), {'other1': 0x100, 'other2': 0x200}

        r_trans = patch_classify.classify_rule_group(
            'MATCH_FRAME_STEP', 'main',
            [{
                'name': 'trans', 'calls': '_ZN2nn2oe10DummyEntryEv', 'others': ('other1', 'other2'),
                'find': outer_find, 'stub': _make_stub(0x14000000), 'reviewed': [None],
            }],
            source_kind='game',
        )
        self.assertEqual(r_trans['locator'], 'fingerprint + find')
        self.assertTrue(r_trans['fde_required'])
        self.assertEqual(r_trans['fns'], 6)
        self.assertEqual(r_trans['variants'], 1)

        # 4. Partial-wrapped check callback on a functions rule adds distinct hidden fns without double-counting declared ones.
        def check_partial(module, _start, *, extra_fp, dup_fp):
            module.locate(0x80, [extra_fp])
            module.locate(0x40, [dup_fp])

        r_check = patch_classify.classify_rule_group(
            'MATCH_CUTS', 'main',
            [{
                'name': 'with_check',
                'functions': [
                    {'size': 0x40, 'fingerprints': [fp('3')], 'cuts': [(0, '1f2003d5', '1f2003d5', 'c1')]},
                    {
                        'size': 0x50, 'fingerprints': [fp('4')],
                        'check': functools.partial(check_partial, extra_fp=fp('5'), dup_fp=fp('3')),
                        'cuts': [(0, '1f2003d5', '1f2003d5', 'c2')],
                    },
                ],
            }],
            source_kind='game',
        )
        self.assertEqual(r_check['locator'], 'fingerprint')
        self.assertEqual(r_check['fns'], 3)
        self.assertEqual(r_check['variants'], 1)

        # 5. Helper called through a repo module attribute (mod.locate_extra).
        fake_mod: Any = types.ModuleType('fake_repo_helper')
        fake_mod.__file__ = __file__
        fake_mod.rules = {'r1': {'size': 0x60, 'fingerprints': [fp('6'), fp('7'), fp('8')]}}
        fake_mod.locate_extra = lambda module: module.locate_rule(fake_mod.rules['r1'])

        def via_module(module):
            return fake_mod.locate_extra(module), [(0, '1f2003d5', '1f2003d5', 'c')]

        r_mod = patch_classify.classify_rule_group(
            'MATCH_CUTS', 'main',
            [{'name': 'via_mod', 'locate': via_module}],
            source_kind='game',
        )
        self.assertEqual(r_mod['locator'], 'fingerprint + find')
        self.assertEqual(r_mod['fns'], 1)
        self.assertEqual(r_mod['variants'], 3)

    def test_repo_inventory_and_audit(self):
        self.assertEqual(patch_classify.audit(), [])
        recs = patch_classify.inventory(include_host_and_switches=True)
        tables = {r['table'] for r in recs}
        self.assertLessEqual({'MATCH_CUTS', 'MATCH_STUBS', 'MATCH_FRAME_STEP', 'CUTS', 'FRAME_STEP', 'host_table', 'shader_rule', 'profile_switch'}, tables)
        # Engine-wide rules from engine_patches.py are classified as now='engine'.
        engine_recs = [r for r in recs if r['source'] == 'dm/tools/engine_patches.py']
        self.assertGreaterEqual(len(engine_recs), 12)
        self.assertTrue(all(r['now'] == 'engine' for r in engine_recs))
        by_key = {(r['source'], r['name']): r for r in recs}
        # Hidden fingerprint helpers are surfaced accurately, while rodata hex signatures stay structural.
        totk = by_key[('dm/games/0100F2C0115B6000/patches.py', '60 fps frame step and render scale')]
        self.assertEqual(totk['locator'], 'structural')
        self.assertEqual(totk['fns'], 6)
        dsr_step = by_key[('dm/games/01004AB00A260000/patches.py', 'frame update step 1/30 → 1/60')]
        self.assertEqual(dsr_step['locator'], 'fingerprint + find')
        self.assertEqual(dsr_step['fns'], 1)
        dsr_lim = by_key[('dm/games/01004AB00A260000/patches.py', 'frame limiter target 30 → 60 fps')]
        self.assertEqual(dsr_lim['locator'], 'structural')
        botw = by_key[('dm/games/01007EF00011E000/patches.py', 'VFR frame step')]
        self.assertEqual(botw['locator'], 'structural')
        self.assertEqual(botw['fns'], 9)
        botw_rs = by_key[('dm/games/01007EF00011E000/patches.py', 'render scale')]
        self.assertEqual(botw_rs['locator'], 'structural')
        self.assertEqual(botw_rs['fns'], 1)
        tgaa = by_key[('dm/games/010036E00FB20000/patches.py', 'The Great Ace Attorney Chronicles 60 fps')]
        self.assertEqual(tgaa['locator'], 'fingerprint')
        self.assertEqual(tgaa['fns'], 3)
        crossworlds = [r for r in recs if r['source'] == 'dm/games/01006E001823C000/patches.py' and r['table'].startswith('MATCH_')]
        self.assertTrue(crossworlds and all(r['locator'] == 'structural' for r in crossworlds))


if __name__ == '__main__':
    unittest.main()
