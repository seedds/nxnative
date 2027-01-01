"""The rewriter's per-build patch files (dm/tools/sdk_patches.py, dm/games/<id>/patches.py, loaded by dm/tools/patch_nso.py): no build ID is claimed twice, every entry has
the form patch_nso.py expects, a game's file names only builds of its own profile's non-sdk modules, sdk_patches.py only sdk modules some profile ships; and the NSP script's
rewrite step keys its reuse on the patch files of the game's builds only. No game files needed (temporary files only in a temporary folder)."""
import ast
import glob
import importlib.util
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import types
from typing import Any
import runpy
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools')); sys.path.insert(0, str(REPO / 'dm/games'))
import game   # noqa: E402
import docs_patches   # noqa: E402

FILES = [REPO / 'dm/tools/sdk_patches.py'] + sorted((REPO / 'dm/games').glob('*/patches.py'))


def load(path, n):
    spec = importlib.util.spec_from_file_location(f'patches_{n}', path); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


MODS = {p: load(p, n) for n, p in enumerate(FILES)}
HEX = re.compile(r'[0-9a-f]+$')

# Execute the driver's actual file discovery and registry without loading a game image.
source = REPO / 'dm/tools/patch_nso.py'; tree = ast.parse(source.read_text())
start = next(i for i, n in enumerate(tree.body) if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == 'SHARED')   # the shared files, then PATCH_FILES
end = next(i for i, n in enumerate(tree.body[start:], start) if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == 'BUILD_ID')
REGISTRY_CODE = compile(ast.Module(body=tree.body[start:end], type_ignores=[]), str(source), 'exec')
_STUB_ADDRESS_FN = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'stub_address')
STUB_ADDRESS_CODE = compile(ast.Module(body=[_STUB_ADDRESS_FN], type_ignores=[]), str(source), 'exec')


def builds_of(g):   # {build ID: module name} of a profile's build rows (a profile or its title ID)
    return {bid: m for row in (game.load(g) if isinstance(g, str) else g).builds().values() for m, bid in row.items() if m != 'display'}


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

    def test_gsys_model_cmd_pool_round_stub(self):
        import types
        import nso_asm
        m = runpy.run_path(str(REPO / 'dm/tools/engine_patches.py'))
        rules = [r for r in m['MATCH_STUBS']['main'] if r['stub'].__name__ == 'gsys_model_cmd_pool_round']
        self.assertEqual(len(rules), 1)
        stub = rules[0]['stub']

        def run_stub(others, got=0x1d6ea90):
            base, patch_base = 0xfafc1c, 0x1ea0000
            emitted, sites, puts = [], [], []
            ctx = types.SimpleNamespace(
                base=base, others=others,
                here=lambda: patch_base + 4 * len(emitted),
                emit=lambda w: emitted.append(w & 0xffffffff),
                site=lambda off, orig: sites.append((off, orig)),
                put=lambda off, words, why: puts.append((off, list(words), why)),
                address=lambda off, lo_off=None: got,
            )
            stub(ctx)
            return base, patch_base, emitted, sites, puts

        # Missing required companion functions leaves the code untouched
        self.assertEqual(run_stub({'GPUMemBlockBase::allocImpl': None, 'GPUMemMgr::alloc': 0xec0640})[4], [])
        self.assertEqual(run_stub({'GPUMemBlockBase::allocImpl': 0xebf740, 'GPUMemMgr::alloc': None})[4], [])

        base, patch_base, words, sites, puts = run_stub({'GPUMemBlockBase::allocImpl': 0xebf740, 'GPUMemMgr::alloc': 0xec0640})
        site = base + 0xc1c
        self.assertEqual(sites, [(site, '01f57e92')])
        self.assertEqual(len(puts), 1)
        self.assertEqual(puts[0][0], site)
        self.assertEqual(puts[0][1], [nso_asm.B(site, patch_base)])
        self.assertEqual(len(words), 15)
        self.assertEqual(words[-1], nso_asm.B(patch_base + 56, site + 4))

        # Execute the emitted ARM64 sequence across all control-flow paths
        got, s_inst_ptr, mgr_ptr = 0x1d6ea90, 0x2000000, 0x3000000

        def eval_stub(x8_in, mgr_valid=True, flags=2, min_pool=0x4000):
            regs = {i: 0 for i in range(32)}
            regs[8] = x8_in
            mem64 = {got: s_inst_ptr, s_inst_ptr: mgr_ptr if mgr_valid else 0, mgr_ptr + 0x78: min_pool}
            mem8 = {mgr_ptr + 0x80: flags}
            hi_flag = False
            pc = patch_base
            for _ in range(32):
                if pc == site + 4:
                    return regs[1]
                idx = (pc - patch_base) // 4
                w = words[idx]
                if w == 0x927ef501: regs[1] = regs[8] & ~3
                elif w == 0x913ffc28: regs[8] = (regs[1] + 0xfff) & ((1 << 64) - 1)
                elif w == 0x9274cd08: regs[8] &= ~0xfff
                elif (w & 0x9f000000) == 0x90000000:
                    rd = w & 31
                    imm = (((w >> 5) & 0x7ffff) << 2 | (w >> 29) & 3) << 12
                    if imm & (1 << 32): imm -= 1 << 33
                    regs[rd] = (pc & ~0xfff) + imm
                elif (w & 0xffc00000) == 0xf9400000:
                    rd, rn, imm = w & 31, (w >> 5) & 31, ((w >> 10) & 0xfff) * 8
                    regs[rd] = mem64[regs[rn] + imm]
                elif (w & 0xff000000) == 0xb4000000:
                    rt = w & 31
                    imm = ((w >> 5) & 0x7ffff) << 2
                    if regs[rt] == 0: pc += imm; continue
                elif (w & 0xffc00000) == 0x39400000:
                    rd, rn, imm = w & 31, (w >> 5) & 31, (w >> 10) & 0xfff
                    regs[rd] = mem8[regs[rn] + imm]
                elif (w & 0x7f000000) == 0x37000000:
                    rt, bit, imm = w & 31, ((w >> 19) & 0x1f), ((w >> 5) & 0x3fff) << 2
                    if (regs[rt] >> bit) & 1: pc += imm; continue
                elif w == 0x913ffd29: regs[9] = (regs[9] + 0xfff) & ((1 << 64) - 1)
                elif w == 0x9274cd29: regs[9] &= ~0xfff
                elif w == 0xeb09011f: hi_flag = regs[8] > regs[9]
                elif w == 0x9a898101: regs[1] = regs[8] if hi_flag else regs[9]
                elif (w & 0xfc000000) == 0x14000000:
                    imm = w & 0x3ffffff
                    if imm & (1 << 25): imm -= 1 << 26
                    pc += imm * 4; continue
                else:
                    self.fail(f'unexpected stub word {w:#010x} at {pc:#x}')
                pc += 4
            self.fail('stub did not return to site + 4')

        self.assertEqual(eval_stub(0x2478 + 0x203), 0x4000)           # BotW FldObj_RuinStatueKnight_A-03: rounded to min_pool_size
        self.assertEqual(eval_stub(0x5200 + 0x203), 0x6000)           # larger than min_pool_size: rounded to 4 KB multiple
        self.assertEqual(eval_stub(0x3e00 + 0x203), 0x4000)           # exact min_pool_size boundary
        self.assertEqual(eval_stub(0x2478 + 0x203, min_pool=0x1500), 0x3000)  # non-4K min_pool_size rounds to 0x2000 < align4K(0x2678)
        self.assertEqual(eval_stub(0x2478 + 0x203, mgr_valid=False), 0x2678)  # null sInstance keeps original req_size
        self.assertEqual(eval_stub(0x2478 + 0x203, flags=3), 0x2678)          # single-block pool mode keeps original req_size

    def test_gsys_model_cmd_pool_locator(self):
        import struct
        from nso_asm import ADRP, BL, LDRX, NOP
        from nso_match import locate_stubs
        m = runpy.run_path(str(REPO / 'dm/tools/engine_patches.py'))
        rule, = [r for r in m['MATCH_STUBS']['main'] if r['stub'].__name__ == 'gsys_model_cmd_pool_round']
        self.assertTrue(callable(rule.get('locate')))

        def make_img(*, r_tmp=8, r_size=19, flags_off=0x80, min_pool_off=0x78, via_wrapper=True,
                     clobber_scratch=False, omit_add200=False, omit_108=False, omit_ubfx=False):
            img = bytearray(0x4000)
            te = 0x2000
            struct.pack_into('<I', img, 4, 0x20); img[0x20:0x24] = b'MOD0'
            model_fn, alloc_wrap, alloc_impl, mgr_alloc = 0x200, 0x400, 0x500, 0x600
            target_alloc = alloc_wrap if via_wrapper else alloc_impl

            mws = [
                0x91080c00 | (r_size << 5) | r_tmp,                              # add xTmp, xSize, #0x203
                0x927ef401 | (r_tmp << 5),                                       # and x1, xTmp, #~3
                0x52800083,                                                      # mov w3, #4
                0x52800024,                                                      # mov w4, #1
                *([0xaa0903e2] if clobber_scratch else []),                      # optional mov x2, x9 (reads scratch x9!)
                BL(model_fn + 4 * (4 + int(clobber_scratch)), target_alloc),
                0x91080000 | (r_size << 5) | r_size if not omit_add200 else NOP, # add xSize, xSize, #0x200
                0xd65f03c0,
            ]
            wrap_ws = [BL(alloc_wrap, alloc_impl), 0x79005693, 0xd65f03c0]       # bl allocImpl; strh w19, [x20, #0x2a]; ret
            impl_ws = [
                0x3940a008,                                                      # ldrb w8, [x0, #0x28]
                0xf900181f,                                                      # str xzr, [x0, #0x30]
                0x7900541f,                                                      # strh wzr, [x0, #0x2a]
                ADRP(8, alloc_impl + 12, 0x2080),
                LDRX(8, 8, 0x80 // 8),
                0xf9400100,                                                      # ldr x0, [x8]
                BL(alloc_impl + 24, mgr_alloc),
                0xd65f03c0,
            ]
            mgr_ws = [
                0x913ffc68,                                                      # add x8, x3, #0xfff
                0x39400308 | (flags_off << 10),                                  # ldrb w8, [x24, #flags_off]
                0x36000088,                                                      # tbz w8, #0, +16
                0x52802108 if not omit_108 else NOP,                             # mov w8, #0x108
                0xd65f03c0,
                0xf9400308 | ((min_pool_off // 8) << 10),                        # ldr x8, [x24, #min_pool_off]
                0x913ffd08,                                                      # add x8, x8, #0xfff
                0x9274cd06,                                                      # and x6, x8, #~0xfff
                0x39400308 | (flags_off << 10),                                  # ldrb w8, [x24, #flags_off]
                0x53010508 if not omit_ubfx else NOP,                            # ubfx w8, w8, #1, #1
                0xd65f03c0,
            ]
            fns = {model_fn: mws, alloc_impl: impl_ws, mgr_alloc: mgr_ws}
            if via_wrapper:
                fns[alloc_wrap] = wrap_ws
            struct.pack_into('<ii', img, 0x30, 0x3000 - 0x20, 0x300c + len(fns) * 8 - 0x20)
            img[0x3000:0x3004] = bytes((1, 0x1b, 3, 0x3b))
            struct.pack_into('<iI', img, 0x3004, 0x3200 - 0x3004, len(fns))
            struct.pack_into('<II', img, 0x3200, 16, 0); img[0x3208:0x3211] = b'\x01zR\0\x04\x78\x1e\x01\x1b'
            for idx, (s, code) in enumerate(sorted(fns.items())):
                struct.pack_into('<' + 'I' * len(code), img, s, *code)
                fde = 0x3240 + idx * 24
                struct.pack_into('<ii', img, 0x300c + idx * 8, s - 0x3000, fde - 0x3000)
                struct.pack_into('<IIiI', img, fde, 16, fde + 4 - 0x3200, s - (fde + 8), 4 * len(code))
            return img, te, model_fn, alloc_impl, mgr_alloc

        # Matches BotW layout (via alloc wrapper) and shifted registers/offsets (direct allocImpl).
        for r_tmp, r_size, f_off, p_off, wrap in ((8, 19, 0x80, 0x78, True), (11, 21, 0x88, 0x80, False)):
            img, te, model_fn, alloc_impl, mgr_alloc = make_img(
                r_tmp=r_tmp, r_size=r_size, flags_off=f_off, min_pool_off=p_off, via_wrapper=wrap)
            got = locate_stubs(img, te, [rule], lambda _: None, red=False)
            self.assertEqual(len(got), 1)
            _, base, others, found = got[0]
            self.assertEqual(base, model_fn)
            self.assertEqual(others, {'GPUMemBlockBase::allocImpl': alloc_impl, 'GPUMemMgr::alloc': mgr_alloc})
            self.assertEqual(found, {'site_off': 4, 'src_reg': r_tmp, 'adrp_off': 12, 'ldr_off': 16, 'flags_off': f_off, 'min_pool_off': p_off})

        for label, img, te in (
            ('live scratch x9 before bl', *make_img(clobber_scratch=True)[:2]),
            ('missing add +0x200', *make_img(omit_add200=True)[:2]),
            ('missing single-block 0x108', *make_img(omit_108=True)[:2]),
            ('missing flags ubfx', *make_img(omit_ubfx=True)[:2]),
        ):
            self.assertEqual(locate_stubs(img, te, [rule], lambda _: None, red=False), [], label)

    def test_redengine_va_reserve_locator(self):
        import engine_patches as m
        import nso_asm
        from nso_match import MatchError, validate
        rules = [r for r in m.MATCH_CUTS['main'] if r['name'].startswith('REDengine 3 virtual address reservation')]
        self.assertEqual(len(rules), 1)
        rule = rules[0]
        validate(rule)
        self.assertTrue(rule.get('alias_only'))
        locate = rule['locate']

        plt_alloc, va1_fn, va2_fn, va2_fn2, helper1, helper2 = 0x100, 0x200, 0x400, 0x600, 0x800, 0x820
        g_va_base = 0x3008

        def b_imm26(op, pc, tgt):
            return op | (((tgt - pc) // 4) & 0x3ffffff)

        def build(
            *,
            sym='_ZN2nn2os21AllocateAddressRegionEPmm',
            use_movz=True,
            r8=9,
            r32=9,
            pad_va1=0,
            pad_va2=0,
            drop_page_size=False,
            drop_x0_addr=False,
            drop_flag3=False,
            swap_8_32=False,
            drop_mid_bl=False,
            duplicate_va2=False,
            wrong_48g=False,
        ):
            w48 = (0xd2c00181 if use_movz else 0xb25e07e1) if not wrong_48g else 0xd2c00101
            w8 = (0xd2c00040 | r8) if use_movz else (0xb25f03e0 | r8)
            w32 = (0xd2c00100 | r32) if use_movz else (0xb25d03e0 | r32)
            v1 = [0xd503201f] * pad_va1 + [0xa9bf7bf3, 0xaa0003f3]
            if not drop_x0_addr:
                v1.append(nso_asm.ADRP(0, va1_fn + len(v1) * 4, g_va_base))
                v1.append(0x91000000 | ((g_va_base & 0xfff) << 10))
            off48 = len(v1) * 4
            v1.append(w48)
            v1.append(b_imm26(0x94000000, va1_fn + len(v1) * 4, plt_alloc))
            if not drop_page_size:
                v1.append(0x321403e8)  # mov w8, #0x1000
                v1.append(0xb9000a68)  # str w8, [x19, #8]
            v1.extend([0xa8c17bf3, 0xd65f03c0])

            def make_va2(fn_addr):
                v2 = [0xd503201f] * pad_va2 + [0xd10143ff, 0xa9047bf3]
                if swap_8_32:
                    o32 = len(v2) * 4
                    v2.append(w32)
                    if not drop_mid_bl:
                        v2.append(b_imm26(0x94000000, fn_addr + len(v2) * 4, helper1))
                    o8 = len(v2) * 4
                    v2.append(w8)
                else:
                    o8 = len(v2) * 4
                    v2.append(w8)
                    if not drop_mid_bl:
                        v2.append(b_imm26(0x94000000, fn_addr + len(v2) * 4, helper1))
                    o32 = len(v2) * 4
                    v2.append(w32)
                if not drop_flag3:
                    v2.append(0x320007e8)  # mov w8, #3
                v2.append(b_imm26(0x94000000, fn_addr + len(v2) * 4, helper2))
                v2.extend([0xa9447bf3, 0x910143ff, 0xd65f03c0])
                return v2, o8, o32

            v2, o8, o32 = make_va2(va2_fn)
            cw = [
                (helper1, [0xd65f03c0]),
                (helper2, [0xd65f03c0]),
                (va1_fn, v1),
                (va2_fn, v2),
            ]
            funcs = {
                helper1: helper1 + 4,
                helper2: helper2 + 4,
                va1_fn: va1_fn + len(v1) * 4,
                va2_fn: va2_fn + len(v2) * 4,
            }
            if duplicate_va2:
                v2b, _, _ = make_va2(va2_fn2)
                cw.append((va2_fn2, v2b))
                funcs[va2_fn2] = va2_fn2 + len(v2b) * 4
            mod = _synth_module(funcs=funcs, code_writes=cw, imports=[(plt_alloc, sym)])
            return mod, (off48, w48), (o8, w8), (o32, w32)

        # Positive 1: 4.04b style (movz encodings, x9 for both 8 GiB and 32 GiB).
        mod404, (off48, _), (o8, _), (o32, _) = build(use_movz=True, r8=9, r32=9)
        hits404 = locate(mod404)
        self.assertEqual([h[0] for h in hits404], [va1_fn, va2_fn])
        self.assertEqual(hits404[0][1][0][:3], (off48, '8101c0d2', '0100b6d2'))
        self.assertEqual([c[:3] for c in hits404[1][1]], [(o8, '4900c0d2', '0900a3d2'), (o32, '0901c0d2', '0900b2d2')])

        # Positive 2: 3.7/3.2 style (orr bitmask encodings, x9 for 8 GiB, x8 for 32 GiB, shifted prologues).
        mod37, (off48b, _), (o8b, _), (o32b, _) = build(use_movz=False, r8=9, r32=8, pad_va1=2, pad_va2=4)
        hits37 = locate(mod37)
        self.assertEqual([h[0] for h in hits37], [va1_fn, va2_fn])
        self.assertEqual(hits37[0][1][0][:3], (off48b, 'e1075eb2', '0100b6d2'))
        self.assertEqual([c[:3] for c in hits37[1][1]], [(o8b, 'e9035fb2', '0900a3d2'), (o32b, 'e8035db2', '0800b2d2')])

        for label, bad_mod in (
            ('wrong_import', build(sym='_ZN2nn2os17FreeAddressRegionEm')[0]),
            ('wrong_48g', build(wrong_48g=True)[0]),
            ('missing_page_size', build(drop_page_size=True)[0]),
            ('missing_x0_addr', build(drop_x0_addr=True)[0]),
            ('missing_flag3', build(drop_flag3=True)[0]),
            ('swapped_8_32', build(swap_8_32=True)[0]),
            ('missing_mid_bl', build(drop_mid_bl=True)[0]),
            ('duplicate_va2', build(duplicate_va2=True)[0]),
        ):
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_redengine_histogram_clear_barrier_3x_locator(self):
        import engine_patches as m
        import nso_asm
        from nso_match import MatchError, validate_stub
        rules = [r for r in m.MATCH_STUBS['main']
                 if r['name'] == 'REDengine 3 luminance histogram clear barrier'
                 and r['stub'] is m.redengine_histogram_clear_barrier_37]
        self.assertEqual(len(rules), 1)
        rule = rules[0]
        validate_stub(rule)
        locate = rule['locate']

        fn_addr, helper_addr = 0x1000, 0x800
        dev_va, bar_va = 0x86c8, 0x8508

        def b_imm26(op, pc, tgt):
            return op | (((tgt - pc) // 4) & 0x3ffffff)

        def build(
            *,
            idx_lo=0x3718,
            cmd_lo=0xf360,
            extra_pre=(),
            barrier_mask=0x21,
            stride=0x22f0,
            drop_vtable=False,
            drop_add40=False,
            small_fn=False,
        ):
            # Place fill dispatch around +0x80 inside a >=0x4000 function (unless small_fn).
            w = [0xd503201f] * 0x20
            if not drop_vtable:
                w.extend([0xf9400008, 0xf9403508])  # ldr x8, [x0]; ldr x8, [x8, #0x68]
            w.extend([0x2a1b03e1, 0x320003e2, 0x320003e3])  # mov w1, w27; mov w2, #1; mov w3, #1
            w.extend(extra_pre)
            fill_off = len(w) * 4
            w.append(0xd63f0100)  # blr x8
            w.extend([
                0x910e83e0,  # add x0, sp, #0x3a0
                0x2a1f03e1,  # mov w1, wzr
                0xb903a3ff,  # str wzr, [sp, #0x3a0]
                b_imm26(0x94000000, fn_addr + (len(w) + 3) * 4, helper_addr),
            ])
            dev_off = len(w) * 4
            w.append(nso_asm.ADRP(8, fn_addr + dev_off, dev_va))
            w.append(nso_asm.LDRX(8, 8, (dev_va & 0xfff) // 8))
            w.extend([0xd503201f] * 6)
            lookup_off = len(w) * 4
            lookup = (
                0x52800009 | ((idx_lo & 0xffff) << 5),
                0x72a00029,
                0x5280000a | ((stride & 0xffff) << 5),
                0xb8696909,
                0x51000529,
                0x9baa2128,
                0x52800009 | ((cmd_lo & 0xffff) << 5),
                0x72a00ec9,
                0xf8696908,
            )
            w.extend(lookup)
            w.append(0x91010100 if not drop_add40 else 0x91010500)  # add x0, x8, #0x40
            barrier_off = len(w) * 4
            w.append(nso_asm.ADRP(8, fn_addr + barrier_off, bar_va))
            w.append(nso_asm.LDRX(8, 8, (bar_va & 0xfff) // 8))
            w.append(0x52800001 | ((barrier_mask & 0xffff) << 5))  # mov w1, #0x21
            w.append(0xd63f0100)  # blr x8
            w.append(0xd65f03c0)
            fn_end = fn_addr + (len(w) * 4 if small_fn else 0x4200)
            mod = _synth_module(
                funcs={helper_addr: helper_addr + 4, fn_addr: fn_end},
                code_writes=[(helper_addr, [0xd65f03c0]), (fn_addr, w)],
                text_end=0x6000,
                img_size=0x10000,
            )
            return mod, {'fill_off': fill_off, 'dev_off': dev_off, 'lookup_off': lookup_off, 'barrier_off': barrier_off, 'lookup': lookup}

        # Positive 1: 3.7 layout and offsets.
        mod37, want37 = build()
        self.assertEqual(locate(mod37), (fn_addr, want37))

        # Positive 2: 3.2 layout (0x3698 / 0xf2e0 offsets, extra callee-saved instructions before blr x8).
        mod32, want32 = build(idx_lo=0x3698, cmd_lo=0xf2e0, extra_pre=(0x521f0179, 0xd503201f))
        self.assertEqual(locate(mod32), (fn_addr, want32))

        for label, bad_mod in (
            ('wrong_barrier_mask', build(barrier_mask=0x11)[0]),
            ('wrong_stride', build(stride=0x2200)[0]),
            ('missing_vtable', build(drop_vtable=True)[0]),
            ('missing_add40', build(drop_add40=True)[0]),
            ('too_small_fn', build(small_fn=True)[0]),
        ):
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_redengine_histogram_clear_barrier_404_locator(self):
        import engine_patches as m
        import nso_asm
        from nso_match import MatchError, validate_stub
        rules = [r for r in m.MATCH_STUBS['main']
                 if r['name'] == 'REDengine 3 luminance histogram clear barrier'
                 and r['stub'] is m.redengine_histogram_clear_barrier_404]
        self.assertEqual(len(rules), 1)
        rule = rules[0]
        validate_stub(rule)
        locate = rule['locate']

        helper_addr = 0x800
        loader_addr = 0x1000
        bar_addr = 0x1200
        clear_addr = 0x1400
        eye_addr = 0x1800
        str_va = 0x6200
        bar_slot_va = 0x7660

        def b_imm26(op, pc, tgt):
            return op | (((tgt - pc) // 4) & 0x3ffffff)

        def build(
            *,
            got_indirect=True,
            include_string=True,
            barrier_mask=0x21,
            extra_bar_bl=False,
            drop_add40=False,
            drop_wg_calc=False,
            early_ret=False,
            drop_fill_dispatch=False,
        ):
            # Loader: adrp/add x1, "nvnCommandBufferBarrier"; blr x19; store x0 into GOT/global slot.
            lw = [
                nso_asm.ADRP(1, loader_addr, str_va),
                nso_asm.ADDI(1, 1, str_va & 0xfff),
                0xd63f0260,  # blr x19
                nso_asm.ADRP(8, loader_addr + 12, bar_slot_va),
            ]
            if got_indirect:
                lw.extend([
                    nso_asm.LDRX(8, 8, (bar_slot_va & 0xfff) // 8),
                    0xf9000100,  # str x0, [x8]
                ])
            else:
                lw.append(0xf9000100 | (((bar_slot_va & 0xfff) // 8) << 10))  # str x0, [x8, #off]
            lw.append(0xd65f03c0)

            # Barrier0x21: 0-arg 1-bl tail-call wrapper invoking nvnCommandBufferBarrier(cmd, 0x21).
            bw = [0xf81f0ffe]  # str x30, [sp, #-0x10]!
            if extra_bar_bl:
                bw.append(b_imm26(0x94000000, bar_addr + len(bw) * 4, helper_addr))
            bw.append(b_imm26(0x94000000, bar_addr + len(bw) * 4, helper_addr))
            bw.extend([
                0xf9412808,  # ldr x8, [x0, #0x250]
                0x52800001 | ((barrier_mask & 0xffff) << 5),
                0x91010100 if not drop_add40 else 0x91010500,  # add x0, x8, #0x40
                nso_asm.ADRP(8, bar_addr + (len(bw) + 3) * 4, bar_slot_va),
            ])
            if got_indirect:
                bw.extend([
                    nso_asm.LDRX(8, 8, (bar_slot_va & 0xfff) // 8),
                    0xf9400102,  # ldr x2, [x8]
                ])
            else:
                bw.append(nso_asm.LDRX(2, 8, (bar_slot_va & 0xfff) // 8))
            bw.extend([
                0xf84107fe,  # ldr x30, [sp], #0x10
                0xd61f0040,  # br x2
            ])

            # ClearBuffer: computes ((bytes >> 2) + 0x3f) >> 6, dispatches (w1, 1, 1) via vtable +0x68, ends with ret.
            cw = [0xd503201f] * 6
            if early_ret:
                cw.append(0xd65f03c0)
            cw.extend([
                0x52800022,  # mov w2, #1
                0x52800023,  # mov w3, #1
            ])
            if not drop_wg_calc:
                cw.extend([
                    0x53027d08,  # lsr w8, w8, #2
                    0x1100fd08,  # add w8, w8, #0x3f
                    0x53067d01,  # lsr w1, w8, #6
                ])
            cw.extend([
                0xf9400008,  # ldr x8, [x0]
                0xf9403508,  # ldr x8, [x8, #0x68]
                0xd63f0100,  # blr x8
            ])
            cw.extend([0xd503201f] * 6)
            ret_off = len(cw) * 4
            cw.append(0xd65f03c0)

            # Eye adaptation caller: bl ClearBuffer; ... fill dispatch ...; bl Barrier0x21; ret.
            ew = [
                0xd503201f,
                b_imm26(0x94000000, eye_addr + 4, clear_addr),
                0xd503201f,
            ]
            if not drop_fill_dispatch:
                ew.extend([
                    0x52800022,  # mov w2, #1
                    0x52800023,  # mov w3, #1
                    0xf9400008,  # ldr x8, [x0]
                    0xf9403508,  # ldr x8, [x8, #0x68]
                    0xd63f0100,  # blr x8
                ])
            ew.append(b_imm26(0x94000000, eye_addr + len(ew) * 4, bar_addr))
            ew.append(0xd65f03c0)

            ro_writes = [(str_va, b'nvnCommandBufferBarrier\x00')] if include_string else []
            mod = _synth_module(
                funcs={
                    helper_addr: helper_addr + 4,
                    loader_addr: loader_addr + len(lw) * 4,
                    bar_addr: bar_addr + len(bw) * 4,
                    clear_addr: clear_addr + len(cw) * 4,
                    eye_addr: eye_addr + len(ew) * 4,
                },
                code_writes=[
                    (helper_addr, [0xd65f03c0]),
                    (loader_addr, lw),
                    (bar_addr, bw),
                    (clear_addr, cw),
                    (eye_addr, ew),
                ],
                ro_writes=ro_writes,
                text_end=0x6000,
                img_size=0x10000,
            )
            return mod, ret_off

        for label, got_indirect in (('got_indirect', True), ('direct_global', False)):
            with self.subTest(label=label):
                mod, ret_off = build(got_indirect=got_indirect)
                self.assertEqual(locate(mod), (clear_addr, {'ret_off': ret_off}, {'barrier': bar_addr}))

        for label, bad_mod in (
            ('missing_string', build(include_string=False)[0]),
            ('wrong_barrier_mask', build(barrier_mask=0x12)[0]),
            ('extra_bar_bl', build(extra_bar_bl=True)[0]),
            ('missing_add40', build(drop_add40=True)[0]),
            ('missing_wg_calc', build(drop_wg_calc=True)[0]),
            ('early_ret', build(early_ret=True)[0]),
            ('missing_fill_dispatch', build(drop_fill_dispatch=True)[0]),
        ):
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_unreal_movie_end_marker_locator(self):
        import engine_patches as m
        import nso_asm
        from nso_match import MatchError, validate_stub
        rules = [r for r in m.MATCH_STUBS['main']
                 if r['name'] == 'Unreal movie end marker timing']
        self.assertEqual(len(rules), 1)
        rule = rules[0]
        validate_stub(rule)
        locate = rule['locate']

        fn_addr = 0x1000
        alloc_addr = 0x800
        sym_va = 0x6100
        global_va = 0x7380

        def b_imm26(op, pc, tgt):
            return op | (((tgt - pc) // 4) & 0x3ffffff)

        def b_cond(cond, pc, tgt):
            return 0x54000000 | ((((tgt - pc) // 4) & 0x7ffff) << 5) | cond

        def build(
            *,
            include_sym=True,
            flip_branch=False,
            idx_sp=0x1c,
            ts_sp=0x10,
            flags_sp=0x0c,
            rem_sp=0x18,
            scratch=9,
            global_off=0x380,
            check_eos_in_video=False,
            drop_global_load=False,
            drop_sub=False,
            drop_dmb=False,
            drop_eos_cmp=False,
            drop_loop=False,
            live_scratch=False,
        ):
            g_va = (global_va & ~0xfff) + global_off
            w = [
                nso_asm.ADRP(23, fn_addr, g_va),
            ]
            loop_off = len(w)
            w.extend([
                0xf9400288,  # ldr x8, [x20]
                0xf9403108,  # ldr x8, [x8, #0x60]
                0x910003e1 | (idx_sp << 10),
                0x910003e2 | (ts_sp << 10),
                0x910003e3 | (flags_sp << 10),
                0x910003e4 | (rem_sp << 10),
                0xaa1403e0,  # mov x0, x20
                0xd63f0100,  # blr x8
            ])
            cbnz_i = len(w)
            w.append(0)  # placeholder cbnz w0, exit
            w.extend([
                0xf94026a8,  # ldr x8, [x21, #0x48]
                0xeb14011f,  # cmp x8, x20
            ])
            br_i = len(w)
            w.append(0)  # placeholder b.eq / b.ne

            site_word = 0x3954daa0 | scratch  # ldrb w<scratch>, [x21, #0x536]
            raw_ldr = 0xf94003f8 | ((ts_sp // 8) << 10)  # ldr x24, [sp, #ts_sp]

            if not flip_branch:
                raw_k = len(w)
                w.extend([raw_ldr, 0])  # b enqueue placeholder
                video_k = len(w)
                raw_b_i = raw_k + 1
            else:
                video_k = len(w)
                raw_k = raw_b_i = 0

            w.append(site_word)
            if check_eos_in_video:
                w.append(0xb94003e8 | ((flags_sp // 4) << 10))
            w.append(0xf94003e8 | ((ts_sp // 8) << 10))  # ldr x8, [sp, #ts_sp]
            if not drop_sub:
                w.append(0xcb090109)  # sub x9, x8, x9
            w.append(0xf90002e9 | ((global_off // 8) << 10))  # str x9, [x23, #global_off]
            if not drop_global_load:
                w.append(0xf94002e9 | ((global_off // 8) << 10))  # ldr x9, [x23, #global_off]
            w.extend([0xd503201f] * 12)

            if flip_branch:
                v_skip_b = len(w)
                w.append(0)  # b enqueue
                raw_k = len(w)
                w.extend([raw_ldr, 0])
                raw_b_i = raw_k + 1
            else:
                v_skip_b = -1

            enq_k = len(w)
            if live_scratch:
                w.append(0x0b000000 | (scratch << 16) | 8)  # add w8, w0, w<scratch>
            w.append(b_imm26(0x94000000, fn_addr + len(w) * 4, alloc_addr))
            if not drop_dmb:
                w.append(0xd5033bbf)  # dmb ish
            w.append(0xb94003e8 | ((flags_sp // 4) << 10))  # ldr w8, [sp, #flags_sp]
            w.append(0x7100111f if not drop_eos_cmp else 0x7100211f)  # cmp w8, #4
            w.append(0xb94003e8 | ((rem_sp // 4) << 10))  # ldr w8, [sp, #rem_sp]
            w.append(0x7100011f)  # cmp w8, #0
            if not drop_loop:
                w.append(b_cond(0xc, fn_addr + len(w) * 4, fn_addr + loop_off * 4))  # b.gt loop_top
            exit_k = len(w)
            w.extend([0xd503201f] * 4)
            w.append(0xd65f03c0)

            w[cbnz_i] = 0x35000000 | (((exit_k - cbnz_i) & 0x7ffff) << 5)
            if not flip_branch:
                w[br_i] = b_cond(0, fn_addr + br_i * 4, fn_addr + video_k * 4)
            else:
                w[br_i] = b_cond(1, fn_addr + br_i * 4, fn_addr + raw_k * 4)
                w[v_skip_b] = b_imm26(0x14000000, fn_addr + v_skip_b * 4, fn_addr + enq_k * 4)
            w[raw_b_i] = b_imm26(0x14000000, fn_addr + raw_b_i * 4, fn_addr + enq_k * 4)

            ro_writes = [(sym_va, b'_ZN5movie7DecoderC1Ev\x00')] if include_sym else []
            mod = _synth_module(
                funcs={alloc_addr: alloc_addr + 4, fn_addr: fn_addr + len(w) * 4},
                code_writes=[(alloc_addr, [0xd65f03c0]), (fn_addr, w)],
                ro_writes=ro_writes,
                text_end=0x6000,
                img_size=0x10000,
            )
            want = {
                'site_off': video_k * 4,
                'raw_off': raw_k * 4,
                'flags_sp': flags_sp,
                'scratch_reg': scratch,
                'site_word': site_word,
            }
            return mod, want

        for label, kw in (
            ('beq_tsa_layout', {}),
            ('bne_shifted_layout', {'flip_branch': True, 'flags_sp': 0x24, 'ts_sp': 0x28, 'rem_sp': 0x30, 'idx_sp': 0x34, 'scratch': 11, 'global_off': 0xd20}),
        ):
            with self.subTest(label=label):
                mod, want = build(**kw)
                self.assertEqual(locate(mod), (fn_addr, want))

        for label, bad_mod in (
            ('missing_movie_decoder_sym', build(include_sym=False)[0]),
            ('already_eos_guarded', build(check_eos_in_video=True)[0]),
            ('missing_global_load', build(drop_global_load=True)[0]),
            ('missing_sub', build(drop_sub=True)[0]),
            ('missing_dmb', build(drop_dmb=True)[0]),
            ('missing_eos_cmp', build(drop_eos_cmp=True)[0]),
            ('missing_loop_back', build(drop_loop=True)[0]),
            ('live_scratch_at_enqueue', build(live_scratch=True)[0]),
        ):
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_monolith_region_lock_locator(self):
        import struct
        from nso_asm import ADDI, ADRP, B, BL, NOP
        from nso_match import resolve
        m = runpy.run_path(str(REPO / 'dm/tools/engine_patches.py'))
        rules = [r for r in m['MATCH_CUTS']['main'] if 'ml::Memory::Region' in r['name']]
        self.assertEqual(len(rules), 2)

        def build(
            *,
            strings=(b'CloudTop', b'CloudData', b'CloudWork'),
            different_callee=False,
            wrap_and_w3=0x12000063,      # and w3, w3, #1
            wrap_w4=0x320003e4,          # mov w4, #1
            wrap_w5=0x321c03e5,          # mov w5, #0x10
            clobber_w3_after_and=False,
            branch_in_wrap=False,
            dup_clouddata=False,
        ):
            img = bytearray(0x4000)
            text_end = 0x2000
            struct.pack_into('<I', img, 4, 0x20)
            img[0x20:0x24] = b'MOD0'
            ro = 0x2200
            vas = {}
            for s in strings:
                img[ro:ro + len(s) + 1] = s + b'\0'
                vas[s] = ro
                ro += len(s) + 1
            if dup_clouddata:
                img[ro:ro + 10] = b'CloudData\0'

            impl = 0x1000
            wrap = 0x1100
            wrap2 = 0x1200
            init = 0x0400

            wrap_words = [
                0xd10083ff,             # sub sp, sp, #0x20
                wrap_and_w3,
                wrap_w4,
                wrap_w5,
            ]
            if clobber_w3_after_and:
                wrap_words.append(0x2a1f03e3)  # mov w3, wzr
            if branch_in_wrap:
                wrap_words.append(B(wrap + 4 * len(wrap_words), wrap + 4 * len(wrap_words) + 4))
            wrap_words.extend([
                BL(wrap + 4 * len(wrap_words), impl),
                0x910083ff,             # add sp, sp, #0x20
                0xd65f03c0,             # ret
                NOP,
            ])
            and_pc = wrap + 4
            impl_words = [NOP, 0xd65f03c0]

            top_va = vas.get(b'CloudTop', 0x2300)
            data_va = vas.get(b'CloudData', 0x2320)
            work_va = vas.get(b'CloudWork', 0x2340)

            code = []
            def emit(w): code.append(w)
            def pc(): return init + 4 * len(code)

            for va, callee in ((top_va, wrap), (data_va, wrap2 if different_callee else wrap), (work_va, wrap)):
                emit(ADRP(2, pc(), va))
                emit(ADDI(2, 2, va & 0xfff))
                emit(0x2a1f03e3)
                emit(BL(pc(), callee))
            emit(0xd65f03c0)

            funcs = {init: code, impl: impl_words, wrap: wrap_words}
            if different_callee:
                funcs[wrap2] = [0xd10083ff, wrap_and_w3, wrap_w4, wrap_w5, BL(wrap2 + 0x10, impl), 0x910083ff, 0xd65f03c0, NOP]

            # Build minimal eh_frame_hdr + eh_frame FDEs
            struct.pack_into('<ii', img, 0x30, 0x3000 - 0x20, 0x300c + len(funcs) * 8 - 0x20)
            img[0x3000:0x3004] = bytes((1, 0x1b, 3, 0x3b))
            struct.pack_into('<iI', img, 0x3004, 0x3200 - 0x3004, len(funcs))
            struct.pack_into('<II', img, 0x3200, 16, 0)
            img[0x3208:0x3211] = b'\x01zR\0\x04\x78\x1e\x01\x1b'
            for idx, (s, ws) in enumerate(sorted(funcs.items())):
                struct.pack_into('<' + 'I' * len(ws), img, s, *ws)
                fde = 0x3240 + idx * 24
                struct.pack_into('<ii', img, 0x300c + idx * 8, s - 0x3000, fde - 0x3000)
                struct.pack_into('<IIiI', img, fde, 16, fde + 4 - 0x3200, s - (fde + 8), 4 * len(ws))
            return img, text_end, and_pc

        # Matches Region::create wrapper with both orr and movz encodings for w4/w5.
        for w4, w5 in ((0x320003e4, 0x321c03e5), (0x52800024, 0x52800205)):
            img, te, and_pc = build(wrap_w4=w4, wrap_w5=w5)
            got = resolve(img, te, rules, lambda _: None, red=False)
            self.assertEqual([c[:3] for c in got], [(and_pc, '63000012', '23008052')])

        # Fails closed on every invalid variant.
        for label, (img, te, _) in (
            ('missing CloudData', build(strings=(b'CloudTop', b'CloudWork'))),
            ('duplicate CloudData string', build(dup_clouddata=True)),
            ('different callee', build(different_callee=True)),
            ('missing and w3', build(wrap_and_w3=NOP)),
            ('missing w4=#1', build(wrap_w4=NOP)),
            ('missing w5=#0x10', build(wrap_w5=NOP)),
            ('clobbered w3', build(clobber_w3_after_and=True)),
            ('branch in wrapper', build(branch_in_wrap=True)),
        ):
            self.assertEqual(resolve(img, te, rules, lambda _: None, red=False), [], f'should fail closed for {label}')

    def test_monolith_region_lock_s2_locator(self):
        import struct
        from nso_asm import ADDI, ADRP, BL, NOP
        from nso_match import resolve
        m = runpy.run_path(str(REPO / 'dm/tools/engine_patches.py'))
        rules = [r for r in m['MATCH_CUTS']['main'] if 'ml::Memory::Region' in r['name']]

        def adr(rd, pc, target):
            imm = target - pc
            immlo = imm & 3
            immhi = (imm >> 2) & 0x7ffff
            return 0x10000000 | (immlo << 29) | (immhi << 5) | rd

        def build(
            *,
            include_shd=True,
            use_adr=False,
            include_s1_names=False,
            extra_holder_caller=False,
            wrap_calls=3,
            small_wrap=False,
            wrap_w4_3=0x52800064,        # mov w4, #3
            wrap_w4_1=0x52800024,        # mov w4, #1
            wrap_w5=0x52800205,          # mov w5, #0x10
            include_reg_and=True,
            same_slot_alloc=True,
            r_false=9,
            r_true=10,
            r_out=None,
            r_bits=8,
            r_slot=0,
            csel_eq=False,
            flag_clobber=False,
            clobber_false_before_csel=False,
            clobber_out_before_orr=False,
            bad_and_mask=False,
            bad_str_off=False,
            use_false_after_csel=False,
        ):
            if r_out is None:
                r_out = r_false
            img = bytearray(0x4000)
            text_end = 0x2000
            struct.pack_into('<I', img, 4, 0x20)
            img[0x20:0x24] = b'MOD0'
            ro = 0x2200
            shd = b'/monolib/shader/cloud/shd_cloud.wishp'
            shd_va = ro
            if include_shd:
                img[ro:ro + len(shd) + 1] = shd + b'\0'
                ro += len(shd) + 1
            s1_vas = {}
            if include_s1_names:
                for s in (b'CloudTop', b'CloudData', b'CloudWork'):
                    img[ro:ro + len(s) + 1] = s + b'\0'
                    s1_vas[s] = ro
                    ro += len(s) + 1

            slot_alloc = 0x0300
            slot_alloc2 = 0x0320
            holder = 0x0400
            cloud = 0x0500
            extra_caller = 0x0600
            wrap = 0x0700
            impl = 0x0900
            reg = 0x0b00

            holder_words = ([adr(8, holder, shd_va), 0xd65f03c0] if use_adr else
                            [ADRP(8, holder, shd_va), ADDI(8, 8, shd_va & 0xfff), 0xd65f03c0])

            cloud_words = []
            def cpc(): return cloud + 4 * len(cloud_words)
            if include_s1_names:
                for s in (b'CloudTop', b'CloudData', b'CloudWork')[:wrap_calls]:
                    va = s1_vas[s]
                    cloud_words.extend([ADRP(2, cpc(), va), ADDI(2, 2, va & 0xfff), BL(cpc() + 8, wrap)])
            else:
                for _ in range(wrap_calls):
                    cloud_words.append(BL(cpc(), wrap))
            cloud_words.extend([BL(cpc(), holder), 0xd65f03c0])

            wrap_pad = 0 if small_wrap else 28
            wrap_words = [
                0x120002a3,              # and w3, w21, #1
                wrap_w4_3,
                wrap_w4_1,
                wrap_w5,
                *([NOP] * wrap_pad),
                BL(wrap + 4 * (4 + wrap_pad), impl),
                0xd65f03c0,
            ]

            def flag_block(base, alloc_target, *, mutate=False):
                ws = [BL(base, alloc_target)]
                ws.append(0x720002ff)                             # tst w23, #1
                pc_38 = base + 4 * len(ws)
                ws.append(0x52800700 | r_false)                   # mov wF, #0x38
                ws.append(0x52800740 | r_true)                    # mov wT, #0x3a
                if mutate and flag_clobber:
                    ws.append(0x7100011f)                         # cmp w8, #0
                if mutate and clobber_false_before_csel:
                    ws.append(0x52800000 | r_false)               # mov wF, #0
                cond = 0 if csel_eq else 1
                rn, rm = (r_false, r_true) if csel_eq else (r_true, r_false)
                ws.append(0x1a800000 | (rm << 16) | (cond << 12) | (rn << 5) | r_out)
                if mutate and clobber_out_before_orr:
                    ws.append(0x52800000 | r_out)                 # mov wOut, #0
                ws.append(0xb940c800 | (r_slot << 5) | r_bits)    # ldr wB, [xS, #0xc8]
                if mutate and bad_and_mask:
                    ws.append(0x12000000 | (r_bits << 5) | r_bits)
                else:
                    ws.append(0x121e7800 | (r_bits << 5) | r_bits)  # and wB, wB, #0xfffffffd
                ws.append(0x2a000000 | (r_out << 16) | (r_bits << 5) | r_bits)  # orr wB, wB, wOut
                str_op = 0xb900cc00 if (mutate and bad_str_off) else 0xb900c800
                ws.append(str_op | (r_slot << 5) | r_bits)        # str wB, [xS, #0xc8]
                if r_out != r_false:
                    if mutate and use_false_after_csel:
                        ws.append(0x2a0003e0 | (r_false << 16))   # mov w0, wF (reads wF!)
                    ws.append(0x52800000 | r_false)               # mov wF, #0 (kills wF)
                ws.append(0xd65f03c0)
                return ws, pc_38

            impl_prefix = [0x120002e3 if include_reg_and else NOP, BL(impl + 4, reg)]
            impl_tail, impl_pc = flag_block(impl + 8, slot_alloc, mutate=True)
            impl_words = impl_prefix + impl_tail
            reg_words, reg_pc = flag_block(reg, slot_alloc if same_slot_alloc else slot_alloc2, mutate=False)

            funcs = {
                slot_alloc: [NOP, 0xd65f03c0],
                slot_alloc2: [NOP, 0xd65f03c0],
                holder: holder_words,
                cloud: cloud_words,
                wrap: wrap_words,
                impl: impl_words,
                reg: reg_words,
            }
            if extra_holder_caller:
                funcs[extra_caller] = [BL(extra_caller, holder), 0xd65f03c0]

            struct.pack_into('<ii', img, 0x30, 0x3000 - 0x20, 0x300c + len(funcs) * 8 - 0x20)
            img[0x3000:0x3004] = bytes((1, 0x1b, 3, 0x3b))
            struct.pack_into('<iI', img, 0x3004, 0x3200 - 0x3004, len(funcs))
            struct.pack_into('<II', img, 0x3200, 16, 0)
            img[0x3208:0x3211] = b'\x01zR\0\x04\x78\x1e\x01\x1b'
            for idx, (s, ws) in enumerate(sorted(funcs.items())):
                struct.pack_into('<' + 'I' * len(ws), img, s, *ws)
                fde = 0x3240 + idx * 24
                struct.pack_into('<ii', img, 0x300c + idx * 8, s - 0x3000, fde - 0x3000)
                struct.pack_into('<IIiI', img, fde, 16, fde + 4 - 0x3200, s - (fde + 8), 4 * len(ws))
            return img, text_end, impl_pc, reg_pc

        # Standard Switch 2 stripped layout and alternate registers / adr / csel eq / non-stripped names all match impl 2 only.
        for label, built, rd in (
            ('default stripped S2', build(), 9),
            ('alt regs + adr + csel eq + S1 names kept', build(
                use_adr=True, include_s1_names=True, r_false=11, r_true=12, r_out=13, r_bits=14, r_slot=19,
                csel_eq=True, wrap_w4_3=0x320007e4, wrap_w4_1=0x320003e4, wrap_w5=0x321c03e5,
            ), 11),
        ):
            with self.subTest(case=label):
                img, te, impl_pc, reg_pc = built
                old_hex = struct.pack('<I', 0x52800700 | rd).hex()
                new_hex = struct.pack('<I', 0x52800740 | rd).hex()
                got = resolve(img, te, rules, lambda _: None, red=False)
                self.assertEqual([c[:3] for c in got], [(impl_pc, old_hex, new_hex), (reg_pc, old_hex, new_hex)])

        # Fails closed on every broken invariant.
        for label, built in (
            ('missing shd_cloud.wishp', build(include_shd=False)),
            ('two CloudShaderHolder callers', build(extra_holder_caller=True)),
            ('only two Region::create calls', build(wrap_calls=2)),
            ('Switch 1 wrapper size', build(small_wrap=True)),
            ('missing w4=#3', build(wrap_w4_3=NOP)),
            ('missing w4=#1', build(wrap_w4_1=NOP)),
            ('missing w5=#0x10', build(wrap_w5=NOP)),
            ('missing and w3 delegation', build(include_reg_and=False)),
            ('mismatched slot allocators', build(same_slot_alloc=False)),
            ('flag clobber before csel', build(flag_clobber=True)),
            ('w_false clobber before csel', build(clobber_false_before_csel=True)),
            ('w_out clobber before orr', build(clobber_out_before_orr=True)),
            ('wrong and mask', build(bad_and_mask=True)),
            ('wrong store offset', build(bad_str_off=True)),
            ('live r_false read after csel', build(r_out=13, use_false_after_csel=True)),
        ):
            with self.subTest(bad=label):
                img, te, _, _ = built
                self.assertEqual(resolve(img, te, rules, lambda _: None, red=False), [], f'should fail closed for {label}')

    def test_sora_allocator_multiplier_finder(self):
        # sora_allocator_reservation anchors on the sole AllocateAddressRegion caller, survives register
        # reallocation and offset shifts (as between 1st Chapter SDK 19 and 2nd Chapter SDK 21), and fails
        # closed if any part of the multiplier computation or post-call tail-range usage changes.
        import struct
        from nso_asm import ADDI, ADRP, BL, NOP
        from nso_match import resolve
        m = runpy.run_path(str(REPO / 'dm/tools/engine_patches.py'))
        rule = m['sora_allocator_reservation']

        def sora_words(start, plt, *, cap_reg=20, size_reg=24, mul_fp=0, fmov_word=None,
                       align_word=None, tail_sub_word=None, ok_ldr_word=None, extra_post=(),
                       keep_bl_after_sub=True, clobber_cap_on_ok=False, cbz_word=None, pad_before=0):
            if fmov_word is None: fmov_word = 0x1e649000 | mul_fp          # fmov d<mul_fp>, #10.0
            if align_word is None: align_word = 0x926ba900 | size_reg      # and x<size_reg>, x8, #~0x1fffff
            if tail_sub_word is None: tail_sub_word = 0xcb000002 | (cap_reg << 16) | (size_reg << 5)  # sub x2, x<size>, x<cap>
            if ok_ldr_word is None: ok_ldr_word = 0xf94007f5               # ldr x21, [sp, #8]
            pre = [NOP] * pad_before + [
                0x9270be00 | (cap_reg << 5) | cap_reg,                     # and x<cap>, x<cap>, #~0xffff
                fmov_word,                                                 # fmov d<mul_fp>, #10.0
                0x12bffc09,                                                # mov w9, #0x1fffff
                0x9e630008 | (cap_reg << 5),                               # ucvtf d8, x<cap>
                0x910023e0,                                                # add x0, sp, #8
                0x1e600900 | (mul_fp << 16) | mul_fp,                      # fmul d<mul_fp>, d8, d<mul_fp>
                0x9e790008 | (mul_fp << 5),                                # fcvtzu x8, d<mul_fp>
                0x8b090108,                                                # add x8, x8, x9
                align_word,                                                # and x<size>, x8, #~0x1fffff
                0xaa0003e1 | (size_reg << 16),                             # mov x1, x<size>
            ]
            call_pc = start + 4 * len(pre)
            err = [
                0x2a1f03e0 | cap_reg,                                      # mov w<cap>, wzr (error path clobber is allowed)
                0xf94023e0 | size_reg,                                     # ldr x<size>, [sp, #0x40] (epilogue restore)
                0xd65f03c0,                                                # ret
            ]
            ok_off = 4 * (len(pre) + 2 + len(err))
            cbz = cbz_word if cbz_word is not None else (0x34000000 | (((ok_off - 4 * (len(pre) + 1)) // 4) << 5))
            ok = [
                ok_ldr_word,
                *([0xd2800000 | cap_reg] if clobber_cap_on_ok else []),    # optional bad clobber of x<cap>
                tail_sub_word,
                *extra_post,
                BL(start + ok_off + 4 * (2 + int(clobber_cap_on_ok) + len(extra_post)), start + 0x400) if keep_bl_after_sub else NOP,
                0xd65f03c0,
            ]
            return pre + [BL(call_pc, plt), cbz] + err + ok

        def make_image(functions, sym='_ZN2nn2os21AllocateAddressRegionEPmm', plt=0x1800, slot=0x2500):
            img = bytearray(0x4000)
            struct.pack_into('<I', img, 4, 0x20)
            img[0x20:0x24] = b'MOD0'
            struct.pack_into('<i', img, 0x24, 0x2100 - 0x20)
            struct.pack_into('<ii', img, 0x30, 0x3000 - 0x20, 0x300c + len(functions) * 8 - 0x20)
            img[0x3000:0x3004] = bytes((1, 0x1b, 3, 0x3b))
            struct.pack_into('<iI', img, 0x3004, 0x3200 - 0x3004, len(functions))
            struct.pack_into('<II', img, 0x3200, 16, 0)
            img[0x3208:0x3211] = b'\x01zR\0\x04\x78\x1e\x01\x1b'
            for i, (start, words) in enumerate(sorted(functions.items())):
                struct.pack_into('<' + 'I' * len(words), img, start, *words)
                fde = 0x3240 + i * 24
                struct.pack_into('<ii', img, 0x300c + i * 8, start - 0x3000, fde - 0x3000)
                struct.pack_into('<IIiI', img, fde, 16, fde + 4 - 0x3200, start - (fde + 8), len(words) * 4)
            for i, (tag, val) in enumerate(((20, 7), (23, 0x2200), (2, 24), (6, 0x2300), (5, 0x2400), (0, 0))):
                struct.pack_into('<qQ', img, 0x2100 + i * 16, tag, val)
            struct.pack_into('<QQq', img, 0x2200, slot, (1 << 32) | 1026, 0)
            struct.pack_into('<I', img, 0x2318, 1)
            raw = b'\0' + sym.encode() + b'\0'
            img[0x2400:0x2400 + len(raw)] = raw
            lo = slot & 0xfff
            struct.pack_into('<4I', img, plt, ADRP(16, plt, slot), 0xf9400211 | (lo // 8) << 10, ADDI(16, 16, lo), 0xd61f0220)
            return img

        # Both 1st-Chapter (x24/d0) and 2nd-Chapter-style (x25/d1, shifted offset) layouts match with alias_only.
        for words, want_off, want_old, want_new in (
            (sora_words(0x100, 0x1800, cap_reg=20, size_reg=24, mul_fp=0, pad_before=0), 0x104, '0090641e', '00d0601e'),
            (sora_words(0x100, 0x1800, cap_reg=22, size_reg=25, mul_fp=1, pad_before=3), 0x110, '0190641e', '01d0601e'),
        ):
            img = make_image({0x100: words, 0x500: [0xd65f03c0]})
            alias, msgs = set(), []
            cuts = resolve(img, 0x2000, [rule], msgs.append, alias_only=alias)
            self.assertEqual(len(cuts), 1, msgs)
            self.assertEqual(cuts[0][:3], (want_off, want_old, want_new))
            self.assertEqual(alias, {want_off})

        # Fail closed on mutated multiplier, alignment, post-call usage, capacity clobber, missing call, or two callers.
        bad_cases = [
            ('fmov #8.0', sora_words(0x100, 0x1800, fmov_word=0x1e641000)),
            ('64 KiB align', sora_words(0x100, 0x1800, align_word=0x9270be18)),
            ('extra xSize read', sora_words(0x100, 0x1800, extra_post=(0xaa1803e3,))),
            ('cap clobber on ok', sora_words(0x100, 0x1800, clobber_cap_on_ok=True)),
            ('wrong out_slot', sora_words(0x100, 0x1800, ok_ldr_word=0xf9400bf5)),
            ('no bl after sub', sora_words(0x100, 0x1800, keep_bl_after_sub=False)),
            ('missing cbz w0', sora_words(0x100, 0x1800, cbz_word=NOP)),
        ]
        for label, words in bad_cases:
            with self.subTest(bad=label):
                img = make_image({0x100: words, 0x500: [0xd65f03c0]})
                alias, msgs = set(), []
                self.assertEqual(resolve(img, 0x2000, [rule], msgs.append, alias_only=alias), [])
                self.assertEqual(alias, set())
                self.assertTrue(msgs[0].startswith('[RED]'), msgs)

        two = make_image({0x100: sora_words(0x100, 0x1800), 0x600: sora_words(0x600, 0x1800), 0x500: [0xd65f03c0]})
        self.assertEqual(resolve(two, 0x2000, [rule], lambda _: None), [])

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

    def test_sword_shield_path_lifetime(self):
        import struct
        from engine_patches import sword_shield_path_lifetime
        from nso_asm import ADDI, ADRP, B, BEQ, BL, BLR, BR, CBNZW, CMPR, LDRX, MOVX, NOP, STP, STRX, SUBI
        from nso_match import locate_stubs

        rule = sword_shield_path_lifetime
        lookup, ctor, retain, release, destroy, erase, find = 0x100, 0x400, 0x500, 0x600, 0x700, 0x900, 0xc00
        table, slot = 0x2200, 0x2140
        ret = 0xd65f03c0

        def build(*, base=0x48, bias=8, output=20, node=1, pad=0, duplicate=False, broken=''):
            count = base + bias
            # Both the lookup and the destructor's erase operate under the manager lock.
            def lock(offset):
                return [MOVX(19, 0), ADDI(26, 19, offset), 0xc85fff48, 0xb5000068, 0xc8087f56, CBNZW(8, 12, 0)]

            unlock = [0xc85f7f5f, 0xc808ff5f, CBNZW(8, 8, 0), ret]

            def vcall(method):
                return [0xf8400c08 | base << 12, LDRX(8, 8, method), BLR(8)]

            def lookup_body(start):
                words = [MOVX(output, 8), MOVX(21, 1), *lock(0x60), 0xd284c8a8, 0xf2b08448, 0xf2d39c88, 0xf2f97e48] + [NOP] * pad
                words += [ADDI(22, 19, 0x68), ADDI(1, 31, 8), MOVX(0, 22), STRX(8, 31, 1)]
                words += [BL(start + len(words) * 4, find), LDRX(0, 0), STRX(0, output), 0xb40000a0 + (pad << 5)]
                hit = start + 4 * len(words)
                words += [*vcall(2), NOP] + [NOP] * pad
                words += [MOVX(0, 10 if broken == 'scratch' else 19), MOVX(8, 21), MOVX(23, 0), MOVX(0, 23), MOVX(1, 21)]
                words += [BL(start + len(words) * 4, ctor)]
                words += [MOVX(0, 23), *vcall(2), LDRX(0, output), 0xb40000a0, *vcall(3), STRX(31, output)]
                if broken == 'release branch':
                    words[-5] = NOP
                if broken in ('output', 'table register', 'lock register'):
                    words.append(MOVX({'output': output, 'table register': 22, 'lock register': 26}[broken], 19))
                if broken == 'hit interior':
                    words.append(BEQ(start + len(words) * 4, hit + 4))
                words += [NOP] * pad + [ADDI(1, 31, 8), MOVX(0, 19 if broken == 'other table' else 22), STRX(23, output)]
                words += [BL(start + len(words) * 4, find), STRX(23, 0)]
                words[(hit - start) // 4 + 3] = B(hit + 12, start + len(words) * 4)
                if broken == 'miss':
                    words[(hit - start) // 4 - 1] = 0xb4000040  # jumps into the retain call
                return words + unlock

            removal = [MOVX(20, 1), *lock(0x68 if broken == 'lock' else 0x60)]
            first = len(removal) * 4 + 4
            gap = 0 if broken == 'adjacent absent' else pad + 1
            second = first + 16 + gap * 4
            done = second + 16
            for position in (first, second):
                removal += [MOVX(node, 31), LDRX(9, node, 3), CMPR(9, 20), BEQ(position + 8, done) | 1]
                if position == first:
                    removal += [NOP] * gap
            removal += [B(second + 12, first + 12), *unlock]
            methods = {
                lookup: lookup_body(lookup), find: [ADDI(0, 20, 24), ret], erase: removal,
                ctor: [MOVX(19, 0), ADRP(9, ctor + 4, slot), LDRX(9, 9, (slot & 0xfff) // 8),
                       ADDI(10, 9, 16), 0xb900027f | count << 8, STP(10, 8, 19, 0), ADDI(8, 9, 72), STRX(8, 19, base // 8), ret],
                retain: [ADDI(8, 0, bias), 0x885ffd09, 0x11000529, 0x880afd09, CBNZW(10, 12, 0), ret],
                release: [MOVX(8, 0), SUBI(0, 0, base), ADDI(8, 8, bias), 0x885ffd09, 0x71000529, 0x880afd09,
                          CBNZW(10, 12, 0), 0x54000081, LDRX(8, 0), LDRX(1, 8, 2), BR(1), ret],
                destroy: [MOVX(19, 0), MOVX(1, 19), BL(destroy + 8, erase), ret],
            }
            if duplicate:
                methods[0xe00] = lookup_body(0xe00)
            if broken == 'count':
                methods[release][2] = ADDI(8, 8, bias + 4)
            if broken == 'node':
                methods[find][0] = ADDI(0, 20, 32)
            if broken == 'init':
                methods[ctor][4] = NOP
            if broken == 'clobber':
                methods[ctor].insert(6, MOVX(9, 21))
            if broken == 'unlink':
                methods[destroy][2] = BL(destroy + 8, find)
            if broken == 'wrong owner':
                methods[destroy][1:3] = [MOVX(19, 8), MOVX(1, 19), BL(destroy + 12, erase)]
            if broken == 'rejoin':
                removal[second // 4 + 3] = B(second + 12, first + 8)
            image = self._make_fde_image(methods)
            struct.pack_into('<q', image, table + 56, -base)
            struct.pack_into('<i', image, 0x24, 0x2400 - 0x20)
            relocs = [(slot, table), (table + 32, destroy), (table + 88, retain), (table + 96, release)]
            struct.pack_into('<6Q', image, 0x2400, 7, 0x2600, 8, len(relocs) * 24, 0, 0)
            for index, (address, target) in enumerate(relocs):
                if broken == ('table', 'destroy', 'retain', 'release')[index]:
                    target = 0
                struct.pack_into('<QQQ', image, 0x2600 + index * 24, address, 1027, target)
            return image

        def locate(image):
            return locate_stubs(image, 0x2000, [rule], report=lambda *_: None)

        for base, bias, output, node, pad in ((0x48, 8, 20, 1, 0), (0x60, 12, 25, 3, 5)):
            image = build(base=base, bias=bias, output=output, node=node, pad=pad)
            (_, start, others, found), = locate(image)
            self.assertEqual((start, others), (lookup, {'erase': erase}))
            emitted, _, changes = self._run_stub_ctx(rule, start, others, found, image)
            hit = lookup + found['hit']
            self.assertEqual(emitted[0], ADDI(8, 0, base + bias))
            self.assertEqual(emitted[-2], STRX(31, output))
            self.assertEqual(emitted[-1], B(0x1800 + 36, hit + 16 + 4 * pad))
            self.assertEqual(len(changes), 3)
            self.assertEqual(changes[1][1][0] & 31, node)
        self.assertEqual(locate(build(duplicate=True)), [])
        for broken in ('table', 'retain', 'release', 'destroy', 'count', 'init', 'clobber', 'unlink', 'lock',
                       'rejoin', 'miss', 'node', 'release branch', 'output', 'table register', 'lock register',
                       'other table', 'scratch', 'wrong owner', 'hit interior', 'adjacent absent'):
            with self.subTest(broken=broken):
                self.assertEqual(locate(build(broken=broken)), [])

    def test_sword_shield_path_lifetime_stub(self):
        import struct
        import capstone
        from engine_patches import sword_shield_path_lifetime
        from nso_asm import B

        # Relocate the two functions independently. A lookup must never claim a
        # zero count. The outgoing owner may outlive even the replacement.
        lookup, erase, stub = 0x100, 0x900, 0x1800
        image = bytearray(0x2000)
        struct.pack_into('<I', image, lookup + 0xc8, 0xf8448c08)
        struct.pack_into('<II', image, erase + 0x120, 0xf9400c29, 0xeb14013f)
        struct.pack_into('<I', image, erase + 0x160, 0xaa1f03e1)
        rule = sword_shield_path_lifetime
        emitted, _, changes = self._run_stub_ctx(rule, lookup, {'erase': erase}, rule['reviewed'][0], image, patch_base=stub)
        patches = {site: words for site, words, _ in changes}
        self.assertEqual(patches[lookup + 0xc8], [B(lookup + 0xc8, stub)])
        decoder = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_ARM)

        def decode(words, address):
            code = struct.pack(f'<{len(words)}I', *words)
            return [(op.mnemonic, op.op_str) for op in decoder.disasm(code, address)]

        self.assertEqual(decode(emitted, stub), [
            ('add', 'x8, x0, #0x50'), ('ldaxr', 'w9, [x8]'), ('cbz', f'w9, #{stub + 28:#x}'),
            ('add', 'w9, w9, #1'), ('stlxr', 'w10, w9, [x8]'), ('cbnz', f'w10, #{stub + 4:#x}'),
            ('b', f'#{lookup + 0xd4:#x}'), ('clrex', ''), ('str', 'xzr, [x20]'), ('b', f'#{lookup + 0xd8:#x}'),
        ])
        self.assertEqual(decode(patches[erase + 0x120], erase + 0x120), [
            ('cbz', f'x1, #{erase + 0x26c:#x}'), ('b', f'#{erase + 0x164:#x}'),
        ])
        self.assertEqual(patches[erase + 0x160], [B(erase + 0x160, erase + 0x26c)])

    def test_sword_shield_scheduler_structural_locator(self):
        # Sword and Shield share one structural fps_60 rule covering the scheduler constructor, both app period setters, the .bseq clock (+0x7a0 in 1.0.0 / +0x7a4 in 1.3.2)
        # and the material float-track evaluator (whole-frame fmov s0, s9 at 60 fps). Every site must fail closed if its anchor or verification check breaks.
        import struct
        from engine_patches import sword_shield_battle_timing, sword_shield_path_lifetime, sword_shield_scheduler, sword_shield_ui_and_curves
        from nso_asm import ADRP, LDRX
        from nso_match import resolve

        for gid in ('0100ABF008968000', '01008DB008C2C000'):
            mod = MODS[REPO / f'dm/games/{gid}/patches.py']
            self.assertEqual(mod.MATCH_CUTS['main'], [sword_shield_scheduler, sword_shield_ui_and_curves])
            self.assertEqual(mod.MATCH_STUBS['main'], [sword_shield_battle_timing, sword_shield_path_lifetime])
        self.assertTrue(sword_shield_scheduler['fps_60'])
        self.assertTrue(callable(sword_shield_scheduler.get('locate')))
        self.assertTrue(sword_shield_ui_and_curves['fps_60'])
        self.assertTrue(callable(sword_shield_ui_and_curves.get('locate')))
        self.assertTrue(callable(sword_shield_battle_timing.get('locate')))

        def make_img(*, cnt_off=0x7a4, bad_periods=False, bad_clock_step=False, bad_eval_save=False, split_vtable=False):
            img = bytearray(0x6000)
            te = 0x3000
            struct.pack_into('<I', img, 4, 0x20); img[0x20:0x24] = b'MOD0'
            # Relocated data in [0x3000..0x6000): GOT slots, scheduler vtable, period table, app vtable, ELF dynamic + RELA
            vtable_va = 0x3200
            table_va = 0x3280
            app_vtable_va = 0x3300
            got_vtable = 0x3100
            got_table = 0x3108
            setter_va = 0x200
            store_va = 0x240
            pres_va = 0x280
            upd_va = 0x2a0
            ctor_va = 0x300
            clock_va = 0x600
            eval_va = 0x700

            # Period table
            p0, p1 = (16_666_667, 33_333_334) if not bad_periods else (16_666_667, 16_666_667)
            struct.pack_into('<QQ', img, table_va, p0, p1)

            # Scheduler setter & store
            setter_ws = [ADRP(8, setter_va, got_table), LDRX(8, 8, (got_table & 0xfff) // 8)]
            img[setter_va:setter_va + 8] = struct.pack('<2I', *setter_ws)
            img[setter_va + 8:setter_va + 24] = bytes.fromhex('02d962f8 080040f9 030940f9 60001fd6')
            img[store_va:store_va + 12] = bytes.fromhex('08d0218b 020900f9 c0035fd6')

            # Presentation and update setters (0x18 bytes each)
            img[pres_va:pres_va + 0x18] = struct.pack('<6I', 0xf940a000, 0xf9400008, 0xf9400503, 0x320003e2, 0x2a1f03e1, 0xd61f0060)
            img[upd_va:upd_va + 0x18] = struct.pack('<6I', 0xf940a000, 0xf9400008, 0xf9400503, 0x320003e1, 0x320003e2, 0xd61f0060)

            # Scheduler constructor (0x200 bytes)
            ctor_ws = [0xd503201f] * (0x200 // 4)
            ctor_ws[0x40] = 0x52940ac9   # movz w9, #0xa056
            ctor_ws[0x41] = 0x72a03f89   # movk w9, #0x1fc, lsl #16
            ctor_ws[0x44] = 0xa912267f   # stp xzr, x9, [x19, #0x120]
            ctor_ws[0x45] = 0xa913267f   # stp xzr, x9, [x19, #0x130]
            ctor_ws[0x46] = 0x91046269   # add x9, x19, #0x118
            ctor_ws[0x47] = 0xf900a269   # str x9, [x19, #0x140]
            ctor_ws[0x48] = ADRP(9, ctor_va + 0x48 * 4, got_vtable)
            ctor_ws[0x49] = LDRX(9, 9, (got_vtable & 0xfff) // 8)
            ctor_ws[0x4a] = 0x91004129   # add x9, x9, #0x10
            ctor_ws[-1] = 0xd65f03c0
            img[ctor_va:ctor_va + 0x200] = struct.pack(f'<{len(ctor_ws)}I', *ctor_ws)

            # .bseq sequence clock (0x68 bytes)
            cnt_imm = cnt_off // 4
            clock_ws = [
                0xf943d409, 0xd284c8a8, 0xf2b08448, 0xf2d39c88, 0xf2f97e48, 0xeb08013f, 0x54000221,
                0xf943d809, 0xeb08013f, 0x540001c1,
                0xf943dc09, 0xeb08013f, 0x54000161,
                0xf943e009, 0xeb08013f, 0x54000101,
                0xf943e409, 0xeb08013f, 0x540000a1,
                0xb9400008 | (cnt_imm << 10),
                0x37f80088,                                              # tbnz w8, #31, +0x10 (reset)
                0x11000408 if bad_clock_step else 0x11000908,            # add w8, w8, #2 (or #1)
                0xb9000008 | (cnt_imm << 10),
                0xd65f03c0,
                0xb900001f | (cnt_imm << 10),
                0xd65f03c0,
            ]
            img[clock_va:clock_va + 0x68] = struct.pack(f'<{len(clock_ws)}I', *clock_ws)

            # Material evaluator (0x1e4 bytes)
            eval_ws = [0xd503201f] * (0x1e4 // 4)
            eval_ws[0] = 0xd503201f if bad_eval_save else 0x6dbc23e9       # stp d9, d8, [sp, #-0x40]!
            eval_ws[0x31] = 0x1e25c109                                   # frintz s9, s8
            eval_ws[0x37] = 0x39414288                                   # ldrb w8, [x20, #0x50]
            eval_ws[0x39] = 0x7100011f                                   # cmp w8, #0
            eval_ws[0x3b] = 0x1e290d00                                   # fcsel s0, s8, s9, eq
            eval_ws[0x4e] = 0xd63f0100                                   # blr x8
            eval_ws[0x4f] = 0xbd005680                                   # str s0, [x20, #0x54]
            eval_ws[0x58] = 0x39414288
            eval_ws[0x5a] = 0x7100011f
            eval_ws[0x5c] = 0x1e290d00
            eval_ws[0x6f] = 0xd63f0100
            eval_ws[0x70] = 0x3d801a80                                   # str q0, [x20, #0x60]
            eval_ws[-1] = 0xd65f03c0
            img[eval_va:eval_va + 0x1e4] = struct.pack(f'<{len(eval_ws)}I', *eval_ws)

            # R_AARCH64_RELATIVE (1027) entries for GOT and vtables
            relas = [
                (got_vtable, vtable_va),
                (got_table, table_va),
                (vtable_va + 0x18, setter_va),
                (vtable_va + 0x20, store_va),
                (app_vtable_va, upd_va),
                (app_vtable_va + (0x18 if split_vtable else 8), pres_va),
            ]
            rela_va = 0x3500
            for i, (off, addend) in enumerate(relas):
                struct.pack_into('<QQq', img, rela_va + i * 24, off, 1027, addend)
            dyn_va = 0x3400
            dyn_entries = [(7, rela_va), (8, len(relas) * 24), (9, 24), (0, 0)]
            for i, (tag, val) in enumerate(dyn_entries):
                struct.pack_into('<QQ', img, dyn_va + i * 16, tag, val)

            # Minimal .eh_frame_hdr + CIE + FDEs for all 5 functions + setter/store
            fns = [(setter_va, 0x20), (store_va, 0x10), (pres_va, 0x18), (upd_va, 0x18),
                   (ctor_va, 0x200), (clock_va, 0x68), (eval_va, 0x1e4)]
            eh_hdr, cie_va = 0x3800, 0x3900
            img[eh_hdr:eh_hdr + 4] = bytes((1, 0x1b, 3, 0x3b))
            struct.pack_into('<iI', img, eh_hdr + 4, cie_va - (eh_hdr + 4), len(fns))
            struct.pack_into('<II', img, cie_va, 16, 0)
            img[cie_va + 8:cie_va + 17] = b'\x01zR\0\x04\x78\x1e\x01\x1b'
            for i, (start, size) in enumerate(fns):
                fde = cie_va + 0x40 + i * 0x20
                struct.pack_into('<IIiI', img, fde, 16, (fde + 4) - cie_va, start - (fde + 8), size)
                struct.pack_into('<ii', img, eh_hdr + 12 + i * 8, start - eh_hdr, fde - eh_hdr)
            struct.pack_into('<iiiii', img, 0x24, dyn_va - 0x20, 0, 0, eh_hdr - 0x20, eh_hdr + 12 + len(fns) * 8 - 0x20)
            return img, te

        for cnt_off in (0x7a0, 0x7a4):
            img, te = make_img(cnt_off=cnt_off)
            fps_offs = set()
            # Without the battle/UI functions, the shared scheduler rule must still apply all 5 sites.
            cuts = resolve(img, te, [sword_shield_scheduler, sword_shield_ui_and_curves], report=lambda *_: None, fps_60=fps_offs)
            self.assertEqual(len(cuts), 5)
            self.assertEqual(len(fps_offs), 5)
            by_off = {off: (ob, nb) for off, ob, nb, _ in cuts}
            self.assertEqual(by_off[0x400], ('c90a9452893fa072', '69058a52c91fa072'))
            self.assertEqual(by_off[0x28c], ('e2030032', '02008052'))
            self.assertEqual(by_off[0x2b0], ('e2030032', '02008052'))
            self.assertEqual(by_off[0x654], ('08090011', '08050011'))
            self.assertEqual(by_off[0x700 + 0x3b * 4], ('000d291e', '2041201e'))

        for kwargs in ({'bad_periods': True}, {'bad_clock_step': True}, {'bad_eval_save': True}, {'split_vtable': True}):
            img, te = make_img(**kwargs)
            self.assertEqual(resolve(img, te, [sword_shield_scheduler], report=lambda *_: None), [])

    def test_sword_shield_battle_ui_and_task_structural_locators(self):
        # Verify the structural locators and emitted instructions for SetTextSpeed, SetAutoWait, menu_repeat,
        # all Task curve evaluators (clamped half-tick), battle .bseq reader, all 3 battle UpdateTaskList dispatches,
        # Task::Task padding zeroing, and all 5 w1-ignoring frame-counted battle tasks.
        import struct
        from engine_patches import sword_shield_battle_timing, sword_shield_ui_and_curves
        from nso_asm import ADDI, ADRP, B, BL, CBNZW, LDRX
        from nso_match import locate_stubs, resolve

        def make_img(*, bad_table=False, bad_autowait=False, bad_reader=False, drop_counted=False, drop_utl=False):
            img = bytearray(0x14000)
            te = 0xc000
            struct.pack_into('<I', img, 4, 0x20); img[0x20:0x24] = b'MOD0'
            fns = []
            relas = []
            cur = 0x200

            def add_fn(words):
                nonlocal cur
                start = cur
                img[start:start + len(words) * 4] = struct.pack(f'<{len(words)}I', *words)
                fns.append((start, len(words) * 4))
                cur += (len(words) * 4 + 0xf) & ~0xf
                return start

            # 1. SetSpeed (0x14) + SetAutoWait (0x18) + SetTextSpeed (0xb0) with 6 rodata speed tables
            set_speed = add_fn([0x39027401, 0x39029401, 0x39029002, 0x39029802, 0xd65f03c0])
            autowait = add_fn([
                0x71000c3f, 0x5400008c, 0xb9009001,
                0x39028801 if bad_autowait else 0x39028802,
                0x39028c1f, 0xd65f03c0,
            ])
            tables = [
                (2, 1, 0, 0), (1, 0, 0, 0),
                (2, 2, 2, 255), (1, 1, 1, 255),
                (2, 2, 4, 255), (1, 1, 3, 99 if bad_table else 255),
            ]
            tab_base = 0xc200
            for i, vals in enumerate(tables):
                struct.pack_into('<4I', img, tab_base + i * 0x20, *vals)
            sts_va = cur
            sts_ws = [0xd503201f] * (0xb0 // 4)
            sts_ws[4] = 0x12000048   # and w8, w2, #1
            sts_ws[5] = 0x2a0203f4   # mov w20, w2
            sts_ws[8] = 0x79033808   # strh w8, [x0, #0x19c]
            for i in range(6):
                pc = sts_va + (10 + i * 2) * 4
                tgt = tab_base + i * 0x20
                sts_ws[10 + i * 2] = ADRP(9, pc, tgt)
                sts_ws[11 + i * 2] = ADDI(9, 9, tgt & 0xfff)
            sts_ws[-1] = B(sts_va + 0xac, set_speed)
            sts = add_fn(sts_ws)

            # 2. menu_repeat (0x24)
            mr = add_fn([0xd503201f, 0xd503201f, 0xd2800149, 0xf2c00069, 0xd503201f, 0xa9002408, 0x52800148, 0xb9001008, 0xd65f03c0])

            # 3. tick (0x20) + battle .bseq reader (0xdc) + UpdateTaskList (0x20) + battle_update (0x200)
            tick = add_fn([0x39462008, 0x34000048, 0xd65f03c0, 0xd65f03c0])
            other_fn = add_fn([0xd65f03c0])
            reader_va = cur
            reader_ws = [0xd503201f] * (0xdc // 4)
            reader_ws[0x2e] = BL(reader_va + 0xb8, other_fn if bad_reader else tick)
            reader_ws[0x2f] = 0xf9400e60
            reader_ws[0x30] = 0xa9417bfd
            reader_ws[0x31] = 0xf84207f3
            reader_ws[0x32] = B(reader_va + 0xc8, tick)
            reader_ws[-1] = 0xd65f03c0
            reader = add_fn(reader_ws)

            utl = add_fn([0xd65f03c0])
            upd_va = cur
            upd_ws = [0xd503201f] * (0x200 // 4)
            upd_ws[5] = 0xaa0003f3                                # mov x19, x0 (+0x14)
            upd_ws[6] = BL(upd_va + 0x18, other_fn)
            upd_ws[0x17] = BL(upd_va + 0x5c, reader)
            list_slots = (0x1f, 0x35) if drop_utl else (0x1f, 0x35, 0x75)
            for s in list_slots:
                upd_ws[s] = 0x320003e1                            # mov w1, #1
                upd_ws[s + 1] = 0xaa1403e0                        # mov x0, x20
                upd_ws[s + 2] = BL(upd_va + (s + 2) * 4, utl)
            upd_ws[-1] = 0xd65f03c0
            upd = add_fn(upd_ws)

            # 4. Task::Task (0x48), KillTask (0xc), 20 curve tasks, 1 w1-aware non-curve task, 1 polling task, 5 counted tasks
            tctor = add_fn([0xd503201f] * 5 + [0xf9003e7f, 0xd503201f, 0xd503201f, 0xf806d27f, 0xa9067e7f] + [0xd503201f] * 7 + [0xd65f03c0])
            kill_fn = add_fn([0x52800028, 0x3901d008, 0xd65f03c0])

            got_cur = 0xc400
            vt_cur = 0xc800

            def add_subclass(upd_target):
                nonlocal got_cur, vt_cur
                got_va, vt_va = got_cur, vt_cur
                got_cur += 8; vt_cur += 0x60
                relas.append((got_va, vt_va))
                relas.append((vt_va + 0x48, upd_target))
                c_va = cur
                add_fn([
                    BL(c_va, tctor),
                    ADRP(8, c_va + 4, got_va),
                    LDRX(8, 8, (got_va & 0xfff) // 8),
                    0xd65f03c0,
                ])

            curve_fns = []
            for _ in range(20):
                c_va = cur
                c_fn = add_fn([
                    0x0b010129,          # add w9, w9, w1
                    0x6b09011f,          # cmp w8, w9
                    0xaa0003f3,          # mov x19, x0
                    0x1a89b109,          # csel w9, w8, w9, lt
                    0xb9012809,          # str w9, [x0, #0x128]
                    0x34000088,          # cbz w8, +16
                    0x1e220120,          # scvtf s0, w9 (+0x18)
                    0x1e220101,          # scvtf s1, w8
                    BL(c_va + 0x20, kill_fn),
                    0xd65f03c0,
                ])
                curve_fns.append(c_fn)
                add_subclass(c_fn)

            # w1-aware non-curve task (must NOT be selected as counted)
            w1_aware = add_fn([0x0b010108, B(cur + 4, kill_fn)])
            add_subclass(w1_aware)
            # animation-polling task without add #1 (must NOT be selected as counted)
            poller = add_fn([0xa9be4ff4, B(cur + 4, kill_fn)])
            add_subclass(poller)

            # 5 w1-ignoring frame-counted battle tasks
            counted_w0s = (0xd100c3ff, 0xd10183ff, 0xb9408008, 0x6db82beb, 0x6db82beb)
            counted_fns = []
            for w0 in (counted_w0s[:4] if drop_counted else counted_w0s):
                cf = add_fn([w0, 0x11000508, B(cur + 8, kill_fn)])
                counted_fns.append(cf)
                add_subclass(cf)

            # ELF dynamic + RELA + .eh_frame_hdr
            rela_va = 0xd800
            for i, (off, addend) in enumerate(relas):
                struct.pack_into('<QQq', img, rela_va + i * 24, off, 1027, addend)
            dyn_va = 0xd700
            for i, (tag, val) in enumerate([(7, rela_va), (8, len(relas) * 24), (9, 24), (0, 0)]):
                struct.pack_into('<QQ', img, dyn_va + i * 16, tag, val)

            eh_hdr, cie_va = 0x10000, 0x10400
            img[eh_hdr:eh_hdr + 4] = bytes((1, 0x1b, 3, 0x3b))
            struct.pack_into('<iI', img, eh_hdr + 4, cie_va - (eh_hdr + 4), len(fns))
            struct.pack_into('<II', img, cie_va, 16, 0)
            img[cie_va + 8:cie_va + 17] = b'\x01zR\0\x04\x78\x1e\x01\x1b'
            for i, (start, size) in enumerate(fns):
                fde = cie_va + 0x40 + i * 0x20
                struct.pack_into('<IIiI', img, fde, 16, (fde + 4) - cie_va, start - (fde + 8), size)
                struct.pack_into('<ii', img, eh_hdr + 12 + i * 8, start - eh_hdr, fde - eh_hdr)
            struct.pack_into('<iiiii', img, 0x24, dyn_va - 0x20, 0, 0, eh_hdr - 0x20, eh_hdr + 12 + len(fns) * 8 - 0x20)
            return img, te, {'sts': sts, 'autowait': autowait, 'mr': mr, 'curves': curve_fns,
                             'upd': upd, 'reader': reader, 'tick': tick, 'tctor': tctor, 'counted': counted_fns}

        img, te, info = make_img()
        fps_offs = set()
        cuts = resolve(img, te, [sword_shield_ui_and_curves], report=lambda *_: None, fps_60=fps_offs)
        self.assertEqual(len(cuts), 24)  # SetTextSpeed + SetAutoWait + 2x menu_repeat + 20 curves
        self.assertEqual(len(fps_offs), 24)
        by_off = {off: (ob, nb) for off, ob, nb, _ in cuts}
        self.assertEqual(by_off[info['sts'] + 0x10], ('48000012f403022a', '2800805234008052'))
        self.assertEqual(by_off[info['autowait'] + 0xc][0], '02880239')
        self.assertEqual(struct.unpack('<6I', bytes.fromhex(by_off[info['autowait'] + 0xc][1])),
                         (0x12001c49, 0x0b090129, 0x7103f93f, 0x52801fca, 0x1a898149, 0x39028809))
        self.assertEqual(by_off[info['mr'] + 0x8], ('490180d26900c0f2', '890280d2c900c0f2'))
        self.assertEqual(by_off[info['mr'] + 0x18], ('48018052', '88028052'))
        for cf in info['curves']:
            self.assertEqual(by_off[cf + 0x18][0], '2001221e')
            self.assertEqual(struct.unpack('<5I', bytes.fromhex(by_off[cf + 0x18][1])),
                             (0x6b08013f, 0x7a40b820, 0x0b090129, 0x1a891529, 0x1e02fd20))

        stubs = locate_stubs(img, te, [sword_shield_battle_timing], report=lambda *_: None)
        self.assertEqual(len(stubs), 1)
        rule, base, others, found = stubs[0]
        self.assertEqual(base, info['upd'])
        self.assertEqual(others['reader'], info['reader'])
        self.assertEqual(others['tick'], info['tick'])
        self.assertEqual(others['task_ctor'], info['tctor'])
        self.assertEqual([others[f'counted_{i}'] for i in range(5)], info['counted'])

        # With fps_mode=0 (scheduler rule did not apply), stub emits nothing.
        no_words = []
        ctx0 = types.SimpleNamespace(base=base, others=others, found=found, scratch=0x9000100, fps_mode=0,
                                     here=lambda: 0x800000 + 4 * len(no_words), emit=no_words.append,
                                     site=mock.Mock(), put=mock.Mock())
        rule['stub'](ctx0)
        self.assertEqual(no_words, [])
        ctx0.put.assert_not_called()

        # With fps_mode set, stub emits all 11 sites cleanly.
        words, puts = [], []
        entry = 0x800000
        ctx = types.SimpleNamespace(base=base, others=others, found=found, scratch=0x9000100, fps_mode=0x9000000,
                                    here=lambda: entry + 4 * len(words), emit=words.append,
                                    site=mock.Mock(), put=lambda off, ws, why: puts.append((off, ws, why)))
        rule['stub'](ctx)
        self.assertEqual(len(puts), 11)
        self.assertEqual(puts[0][:2], (info['tctor'] + 0x20, [0xf9003a7f]))
        self.assertEqual(puts[1][0], info['reader'] + 0xb8)
        self.assertEqual(puts[2][0], info['upd'] + 0x14)
        self.assertEqual([p[0] for p in puts[3:6]], [info['upd'] + 0x7c, info['upd'] + 0xd4, info['upd'] + 0x1d4])
        self.assertEqual([p[0] for p in puts[6:]], info['counted'])
        # Reader stub checks TIMING_PAGE (fps_mode) and tail-calls tick at 30 fps or returns at 60 fps.
        self.assertEqual(words[0:5], [
            ADRP(16, entry, 0x9000000), 0x39400210, CBNZW(16, entry + 8, entry + 16),
            B(entry + 12, info['tick']), 0xd65f03c0,
        ])

        # Fail closed when any required invariant breaks.
        for kwargs in ({'bad_table': True}, {'bad_autowait': True}, {'drop_counted': True}):
            bad_img, bad_te, _ = make_img(**kwargs)
            self.assertEqual(resolve(bad_img, bad_te, [sword_shield_ui_and_curves], report=lambda *_: None), [])
        for kwargs in ({'bad_reader': True}, {'drop_utl': True}, {'drop_counted': True}):
            bad_img, bad_te, _ = make_img(**kwargs)
            self.assertEqual(locate_stubs(bad_img, bad_te, [sword_shield_battle_timing], report=lambda *_: None), [])

    def test_ocarina_movie_player_takes_two_pictures_a_frame(self):
        # its movie player advances at most the pictures a frame its constructor sets (1 for the game's one caller), so a frame of two vsyncs left the picture behind the sound for
        # good. One cut of one word in the constructor: cinc wD, wOne, ge (1, or 2 for an argument of 2 or more) → mov wD, #2, into the register both stores take (the limit, and
        # twice it for the queue). Not 3: no value of the constructor's, and the game stopped at the movie's start with it
        import struct
        from nso_asm import ADDI, ADRP
        from nso_match import resolve
        m = MODS[REPO / 'dm/games/0400486024DEC000/patches.py']
        rules = m.MATCH_CUTS['main']
        self.assertEqual(len(rules), 3)
        rule = rules[0]
        self.assertTrue(callable(rule.get('locate')))

        def make_img(*, r_d=8, r_one=28, r_arg=27, r_self=19, r_16=26, include_mt=True, clobber_flags=False, wrong_const=False):
            img = bytearray(0x4000)
            te = 0x2000
            struct.pack_into('<I', img, 4, 0x20); img[0x20:0x24] = b'MOD0'
            mm_va, mt_va = 0x2200, 0x2220
            img[mm_va:mm_va + 15] = b'MultimediaHeap\0'
            if include_mt:
                img[mt_va:mt_va + 19] = b'MovieOperateThread\0'
            fn = 0x200
            ws = [
                0x52800020 | r_one,                                              # mov wOne, #1
                ADRP(8, fn + 4, mm_va), ADDI(8, 8, mm_va & 0xfff),
                0x7100081f | (r_arg << 5),                                       # cmp wArg, #2
                0x52800200 | r_16 if not wrong_const else 0x52800100 | r_16,     # mov w16, #0x10 (or #8)
                *([0x7100011f] if clobber_flags else []),                        # optional cmp w8, #0
            ]
            cinc_pc = fn + 4 * len(ws)
            cinc_w = 0x1a80b400 | (r_one << 16) | (r_one << 5) | r_d
            ws.extend([
                cinc_w,                                                          # cinc wD, wOne, ge
                0xb9002000 | (r_self << 5) | r_d,                                # str wD, [xSelf, #0x20]
                0x531f7800 | (r_d << 5) | r_d,                                   # lsl wD, wD, #1
                0x290a0000 | (r_16 << 10) | (r_self << 5) | r_d,                 # stp wD, w16, [xSelf, #0x50]
                ADRP(9, fn + 4 * (len(ws) + 4), mt_va), ADDI(9, 9, mt_va & 0xfff),
                0xd65f03c0,
            ])
            struct.pack_into('<' + 'I' * len(ws), img, fn, *ws)
            struct.pack_into('<ii', img, 0x30, 0x3000 - 0x20, 0x3014 - 0x20)
            img[0x3000:0x3004] = bytes((1, 0x1b, 3, 0x3b))
            struct.pack_into('<iI', img, 0x3004, 0x3200 - 0x3004, 1)
            struct.pack_into('<II', img, 0x3200, 16, 0); img[0x3208:0x3211] = b'\x01zR\0\x04\x78\x1e\x01\x1b'
            struct.pack_into('<ii', img, 0x300c, fn - 0x3000, 0x3240 - 0x3000)
            struct.pack_into('<IIiI', img, 0x3240, 16, 0x3244 - 0x3200, fn - 0x3248, 4 * len(ws))
            return img, te, cinc_pc, struct.pack('<I', cinc_w).hex(), struct.pack('<I', 0x52800040 | r_d).hex()

        # Matches v131072 registers and reallocated registers alike.
        for r_d, r_one, r_arg, r_self, r_16 in ((8, 28, 27, 19, 26), (10, 22, 25, 20, 24)):
            img, te, cinc_pc, old_hex, new_hex = make_img(r_d=r_d, r_one=r_one, r_arg=r_arg, r_self=r_self, r_16=r_16)
            got = resolve(img, te, [rule], lambda _: None)
            self.assertEqual([(c[0], c[1], c[2]) for c in got], [(cinc_pc, old_hex, new_hex)])
        # Fails closed when MovieOperateThread is absent, flags are clobbered before cinc, or queue const != 0x10.
        for label, bad in (
            ('missing MovieOperateThread', make_img(include_mt=False)),
            ('clobbered flags', make_img(clobber_flags=True)),
            ('wrong queue const', make_img(wrong_const=True)),
        ):
            self.assertEqual(resolve(bad[0], bad[1], [rule], lambda _: None), [], label)
        self.assertTrue(any(e['what'].startswith('movie pictures a frame') for e in m.BINDING))

    def test_ocarina_movie_update_caps_at_three(self):
        # the update's cap is its one read of the limit (ldr wCap, [xPlayer, #0x20]); 3 goes there into the same register, so a frame of three vsyncs can take three pictures while the
        # constructor's limit (2) keeps sizing the pool and the inputs
        import struct
        from nso_asm import BL
        from nso_match import resolve
        m = MODS[REPO / 'dm/games/0400486024DEC000/patches.py']
        rule, = [r for r in m.MATCH_CUTS['main'] if r['name'] == m.movie_cap]
        self.assertTrue(callable(rule.get('locate')))

        def make_img(*, r_cap=9, r_pl=0, r_pics=8, r_adv=20, r_self=19, live_cap=False, omit_fps=False):
            img = bytearray(0x4000)
            te = 0x2000
            struct.pack_into('<I', img, 4, 0x20); img[0x20:0x24] = b'MOD0'
            fn, helper = 0x200, 0x100
            ws = [
                0xbd432401 | (r_pl << 5) if not omit_fps else 0xd503201f,        # ldr s1, [xPlayer, #0x324]
                0x52a84e08,                                                      # mov w8, #0x42700000 (60.0f)
                0xbd000800 | (r_self << 5),                                      # str s0, [xSelf, #8]
                0xb9400c00 | (r_self << 5) | r_cap,                              # ldr wCap, [xSelf, #0xc]
                0x2a000000 | (r_cap << 16) | (r_pics << 5) | r_cap,              # orr wCap, wPics, wCap
                0x7100001f | (r_cap << 5),                                       # cmp wCap, #0
            ]
            ldr_pc = fn + 4 * len(ws)
            ldr_w = 0xb9402000 | (r_pl << 5) | r_cap
            ws.extend([
                ldr_w,                                                           # ldr wCap, [xPlayer, #0x20]
                0x1a9f1400 | (r_pics << 5) | r_pics,                             # csinc wPics, wPics, wzr, ne
                0x6b00001f | (r_cap << 16) | (r_pics << 5),                      # cmp wPics, wCap
                0x1a80b000 | (r_cap << 16) | (r_pics << 5) | r_adv,              # csel wAdv, wPics, wCap, lt
                *([0x2a0003e1 | (r_cap << 16)] if live_cap else []),             # optional read of wCap after csel
                BL(fn + 4 * (len(ws) + 4 + int(live_cap)), helper),
                0xb9400c00 | (r_self << 5) | r_pics,                             # ldr wPics, [xSelf, #0xc]
                0x0b000000 | (r_adv << 16) | (r_pics << 5) | r_pics,             # add wPics, wPics, wAdv
                0xb9000c00 | (r_self << 5) | r_pics,                             # str wPics, [xSelf, #0xc]
                0xd65f0fff,                                                      # retab
            ])
            fns = {helper: [0xd65f03c0], fn: ws}
            struct.pack_into('<ii', img, 0x30, 0x3000 - 0x20, 0x300c + len(fns) * 8 - 0x20)
            img[0x3000:0x3004] = bytes((1, 0x1b, 3, 0x3b))
            struct.pack_into('<iI', img, 0x3004, 0x3200 - 0x3004, len(fns))
            struct.pack_into('<II', img, 0x3200, 16, 0); img[0x3208:0x3211] = b'\x01zR\0\x04\x78\x1e\x01\x1b'
            for idx, (s, code) in enumerate(sorted(fns.items())):
                struct.pack_into('<' + 'I' * len(code), img, s, *code)
                fde = 0x3240 + idx * 24
                struct.pack_into('<ii', img, 0x300c + idx * 8, s - 0x3000, fde - 0x3000)
                struct.pack_into('<IIiI', img, fde, 16, fde + 4 - 0x3200, s - (fde + 8), 4 * len(code))
            return img, te, ldr_pc, struct.pack('<I', ldr_w).hex(), struct.pack('<I', 0x52800060 | r_cap).hex()

        for r_cap, r_pl, r_pics, r_adv, r_self in ((9, 0, 8, 20, 19), (11, 2, 10, 21, 20)):
            img, te, ldr_pc, old_hex, new_hex = make_img(r_cap=r_cap, r_pl=r_pl, r_pics=r_pics, r_adv=r_adv, r_self=r_self)
            got = resolve(img, te, [rule], lambda _: None)
            self.assertEqual([(c[0], c[1], c[2]) for c in got], [(ldr_pc, old_hex, new_hex)])
        for label, bad in (
            ('live wCap after csel', make_img(live_cap=True)),
            ('missing +0x324 fps load', make_img(omit_fps=True)),
        ):
            self.assertEqual(resolve(bad[0], bad[1], [rule], lambda _: None), [], label)
        self.assertTrue(any(e['what'].startswith('movie update cap') for e in m.BINDING))

    def test_ocarina_movie_frame_counts_pictures(self):
        # the movie's frame, which its event's timeline (subtitles, voice, logo) follows, gained 1 per frame drawn, half the pictures once the player takes two a frame. Both draws
        # replace ldr w8, [x20, #0x2f8]; add w8, w8, #1 with ldr x8, [x20, #0x10]; ldr w8, [x8, #0xc] (the player's pictures taken), keeping the store after them
        import struct
        from nso_asm import BL
        from nso_match import resolve
        m = MODS[REPO / 'dm/games/0400486024DEC000/patches.py']
        rule, = [r for r in m.MATCH_CUTS['main'] if r['name'] == m.movie_frame]
        self.assertTrue(callable(rule.get('locate')))
        def draw(start):
            return [0xf9400a80, BL(start + 4, 0x100), 0x360000c0, 0x52800028, 0x3900a688, 0xb942fa88, 0x11000508, 0xb902fa88, 0xd65f03c0]
        fns = {0x100: [0xd65f03c0], 0x200: draw(0x200), 0x300: draw(0x300)}
        out = bytearray(0x4000)
        struct.pack_into('<I', out, 4, 0x20); out[0x20:0x24] = b'MOD0'
        struct.pack_into('<ii', out, 0x30, 0x3000 - 0x20, 0x300c + len(fns) * 8 - 0x20)
        out[0x3000:0x3004] = bytes((1, 0x1b, 3, 0x3b))
        struct.pack_into('<iI', out, 0x3004, 0x3200 - 0x3004, len(fns))
        struct.pack_into('<II', out, 0x3200, 16, 0); out[0x3208:0x3211] = b'\x01zR\0\x04\x78\x1e\x01\x1b'
        for i, (s, ws) in enumerate(sorted(fns.items())):
            struct.pack_into('<' + 'I' * len(ws), out, s, *ws)
            fde = 0x3240 + i * 24
            struct.pack_into('<ii', out, 0x300c + i * 8, s - 0x3000, fde - 0x3000)
            struct.pack_into('<IIiI', out, fde, 16, fde + 4 - 0x3200, s - (fde + 8), len(ws) * 4)
        cuts = resolve(out, 0x2000, [rule], report=lambda _: None)
        self.assertEqual(len(cuts), 2)
        for off, old, new, why in cuts:
            self.assertEqual((old, new), ('88fa42b908050011', '880a40f9080d40b9'), why)
            self.assertIn(off, (0x214, 0x314))
        self.assertTrue(any(e['what'].startswith('movie frame') for e in m.BINDING))

    def _make_fde_image(self, fns):
        import struct
        out = bytearray(0x4000)
        struct.pack_into('<I', out, 4, 0x20)
        out[0x20:0x24] = b'MOD0'
        struct.pack_into('<ii', out, 0x30, 0x3000 - 0x20, 0x300c + len(fns) * 8 - 0x20)
        out[0x3000:0x3004] = bytes((1, 0x1b, 3, 0x3b))
        struct.pack_into('<iI', out, 0x3004, 0x3200 - 0x3004, len(fns))
        struct.pack_into('<II', out, 0x3200, 16, 0)
        out[0x3208:0x3211] = b'\x01zR\0\x04\x78\x1e\x01\x1b'
        for i, (s, ws) in enumerate(sorted(fns.items())):
            struct.pack_into('<' + 'I' * len(ws), out, s, *ws)
            fde = 0x3240 + i * 24
            struct.pack_into('<ii', out, 0x300c + i * 8, s - 0x3000, fde - 0x3000)
            struct.pack_into('<IIiI', out, fde, 16, fde + 4 - 0x3200, s - (fde + 8), len(ws) * 4)
        return out

    def test_cyberpunk_shader_cache_loader_locator(self):
        # Structural MATCH_STUBS locator for Cyberpunk 2077's shader-cache loader: locates reserve/typed/regular/compute/epilogue
        # on shifted offsets and reallocated registers, and fails closed on missing, ambiguous, clobbered, or extra-exit code.
        import types
        from nso_asm import B, BL, CBNZW, NOP
        from nso_match import locate_stubs

        m = MODS[REPO / 'dm/games/0400DDB020648000/patches.py']
        rule, = m.MATCH_STUBS['main']
        self.assertTrue(callable(rule.get('locate')))

        make_image = self._make_fde_image

        def bcond(cond, frm, to):
            return 0x54000000 | ((((to - frm) >> 2) & 0x7ffff) << 5) | cond

        def loader(start, *, ref_reg=23, rb_reg=None, mode_reg=11, res_rt=9,
                   with_lookup=True, post_res=None, extra_exit=False,
                   clobber_ref=False, clobber_comp_ref=False, epilogue_reads=()):
            if rb_reg is None:
                rb_reg = ref_reg
            # Layout (all sizes >= 32 words):
            # 0..5: lookup loop (ldapr; cmp #1; b.lt; casal; nop; nop)
            # 6..11: reserve (mov w9,#1; swpal w9, w<rt>, [x<ref>]; stlrb wzr,[x22]; post_res; bl helper; nop)
            # 12..15: body / clobber / extra_exit
            # 16..18: mode dispatch (cmp w<mode>,#2; b.eq comp; cbnz w<mode>, ret)
            # 19..21: regular load (nop; nop; b ret)
            # 22..25: rollback (mov w8,#-1; swpal w8,w8,[x<rb>]; mov w19,wzr; stlrb wzr,[x20])
            # 26..26+E: epilogue (optional reads of scratch regs; mov w0, w19; retab)
            # comp..comp+4: compute block (optional ref clobber; blr x8; nop; nop; b ret)
            ep_extra = [0xaa0003e0 | (r << 16) for r in epilogue_reads]   # mov x0, x<r>
            ret_i = 26
            comp_i = ret_i + len(ep_extra) + 2
            end_i = comp_i + 5
            ws = [NOP] * end_i
            if with_lookup:
                ws[0] = 0xb8bfc18e                   # ldapr w14, [x12]
                ws[1] = 0x710005df                   # cmp w14, #1
                ws[2] = bcond(0xb, start + 8, start) # b.lt start
                ws[3] = 0x88f0fd8f                   # casal w16, w15, [x12]
            ws[6] = 0x52800029                       # mov w9, #1
            ws[7] = 0xb8e98000 | (ref_reg << 5) | res_rt  # swpal w9, w<res_rt>, [x<ref_reg>]
            ws[8] = 0x089ffedf                       # stlrb wzr, [x22]
            ws[9] = post_res if post_res is not None else NOP
            ws[10] = BL(start + 40, 0x100)
            if clobber_ref:
                ws[12] = 0xd2800000 | ref_reg        # mov x<ref_reg>, #0
            if extra_exit:
                ws[13] = B(start + 52, start + 4 * ret_i)
            ws[16] = 0x7100081f | (mode_reg << 5)    # cmp w<mode>, #2
            ws[17] = bcond(0x0, start + 68, start + 4 * comp_i)
            ws[18] = CBNZW(mode_reg, start + 72, start + 4 * ret_i)
            ws[21] = B(start + 84, start + 4 * ret_i)
            ws[22] = 0x12800008                      # mov w8, #-1
            ws[23] = 0xb8e88008 | (rb_reg << 5)      # swpal w8, w8, [x<rb_reg>]
            ws[24] = 0x2a1f03f3                      # mov w19, wzr
            ws[25] = 0x089ffe9f                      # stlrb wzr, [x20]
            for k, ins_w in enumerate(ep_extra):
                ws[ret_i + k] = ins_w
            ws[ret_i + len(ep_extra)] = 0x2a1303e0   # mov w0, w19
            ws[ret_i + len(ep_extra) + 1] = 0xd65f0fff  # retab
            if clobber_comp_ref:
                ws[comp_i] = 0xd2800000 | ref_reg
            ws[comp_i + 1] = 0xd63f0100              # blr x8
            ws[end_i - 1] = B(start + 4 * (end_i - 1), start + 4 * ret_i)
            return ws

        # Positive: shifted offset (0x400), reallocated ref_reg=23, mode_reg=11, and w8 read in epilogue -> picks w9.
        img = make_image({0x100: [0xd65f03c0], 0x400: loader(0x400, epilogue_reads=(8,))})
        logs = []
        matched = locate_stubs(img, 0x2000, [rule], logs.append)
        self.assertEqual(len(matched), 1, logs)
        self.assertFalse([line for line in logs if line.startswith('[RED]')], logs)
        _, base, others, found = matched[0]
        self.assertEqual((base, others), (0x400, {}))
        self.assertEqual((found['ref_reg'], found['mode_reg'], found['scratch_reg']), (23, 11, 9))
        self.assertEqual(
            (found['reserve_off'], found['finish_typed_off'], found['finish_regular_off'],
             found['return_handle_off'], found['finish_compute_off']),
            (28, 72, 84, 104, 132),
        )
        emitted, sites, puts = [], [], []
        patch_base = 0x1000
        ctx = types.SimpleNamespace(
            base=base, others=others, found=found,
            here=lambda: patch_base + 4 * len(emitted),
            emit=lambda w: emitted.append(w & 0xffffffff),
            site=lambda off, orig: sites.append((off, orig)),
            put=lambda off, words, why: puts.append((off, list(words), why)),
        )
        rule['stub'](ctx)
        self.assertEqual(len(sites), 4)
        self.assertEqual(emitted[:2], [0x52800029, 0x889ffee9])   # mov w9, #1; stlr w9, [x23]
        self.assertEqual(emitted[2], B(patch_base + 8, base + 104))
        self.assertEqual(emitted[3], CBNZW(11, patch_base + 12, patch_base))
        self.assertEqual(emitted[4], B(patch_base + 16, base + 76))
        self.assertEqual([p[0] for p in puts], [base + 28, base + 72, base + 84, base + 132])
        self.assertEqual(puts[0][1], [NOP])

        # Fail-closed negatives: missing, ambiguous, clobbered ref_reg, live swpal output, extra exit, wrong rollback reg, no lookup, no dead scratch.
        negatives = [
            ('missing', {0x100: [0xd65f03c0]}),
            ('ambiguous', {0x100: [0xd65f03c0], 0x400: loader(0x400), 0x800: loader(0x800)}),
            ('clobber_ref', {0x100: [0xd65f03c0], 0x400: loader(0x400, clobber_ref=True)}),
            ('clobber_comp_ref', {0x100: [0xd65f03c0], 0x400: loader(0x400, clobber_comp_ref=True)}),
            ('live_reserve_rt', {0x100: [0xd65f03c0], 0x400: loader(0x400, post_res=0x11000520)}),   # add w0, w9, #1
            ('extra_exit', {0x100: [0xd65f03c0], 0x400: loader(0x400, extra_exit=True)}),
            ('mismatch_rollback_reg', {0x100: [0xd65f03c0], 0x400: loader(0x400, rb_reg=24)}),
            ('no_lookup', {0x100: [0xd65f03c0], 0x400: loader(0x400, with_lookup=False)}),
            ('no_dead_scratch', {0x100: [0xd65f03c0], 0x400: loader(0x400, epilogue_reads=tuple(range(8, 16)))}),
        ]
        for label, fns in negatives:
            with self.subTest(bad=label):
                bad_logs = []
                self.assertEqual(locate_stubs(make_image(fns), 0x2000, [rule], bad_logs.append), [])
                self.assertTrue(bad_logs and bad_logs[0].startswith('[RED]'), bad_logs)

    def _stub_address(self, img):
        import struct
        env = {'struct': struct, 'ORIG_TEXT': img}
        exec(STUB_ADDRESS_CODE, env)
        return lambda off, lo_off=None: env['stub_address'](off, 'stub', lo_off)

    def _run_stub_ctx(self, rule, base, others, found, img, *, patch_base=0x1800, slot=None, state=0x2800, unity_qs=None, unity_target=None):
        import types
        emitted, sites, puts = [], [], []
        addr_fn = (lambda off, lo_off=None: slot) if slot is not None else self._stub_address(img)
        ctx = types.SimpleNamespace(
            base=base, others=others, found=found, state=state if slot is None else slot,
            render_scale=0, step_max=0, capabilities=set(), unity_qs=unity_qs, unity_target=unity_target,
            here=lambda: patch_base + 4 * len(emitted),
            emit=lambda w: emitted.append(w & 0xffffffff),
            site=lambda off, orig: sites.append((off, orig)),
            put=lambda off, words, why: puts.append((off, list(words), why)),
            address=addr_fn,
        )
        rule['stub'](ctx)
        for off, orig in sites:
            want = bytes.fromhex(orig)
            self.assertEqual(bytes(img[off:off + len(want)]), want)
        return emitted, sites, puts

    def test_pikmin4_sequence_fade_rate_locator(self):
        import struct
        from nso_asm import B, LDRX, NOP
        from nso_match import locate_stubs

        m = MODS[REPO / 'dm/games/0100B7C00933A000/patches.py']
        rule, = m.MATCH_STUBS['main']
        self.assertTrue(callable(rule.get('locate')))

        def make_img(sites=(0x500,), *, with_player=True, with_time_fields=True):
            out = self._make_fde_image({})
            for s in sites:
                ws = [NOP] * 25
                if with_player:
                    ws[0] = 0xf9401e69                               # ldr x9, [x19, #0x38]
                    ws[1] = 0xb4000049                               # cbz x9, .+8
                if with_time_fields:
                    ws[4] = 0x91165128                               # add x8, x9, #0x594
                    ws[5] = 0xbd447921                               # ldr s1, [x9, #0x478]
                    ws[6] = 0x9111d128                               # add x8, x9, #0x474
                ws[18:25] = [
                    0x1e224c29, 0xb9400115, 0x90000008, 0xf9400908,
                    0xbd47a901, 0x1e210800, 0x1e380016,
                ]
                struct.pack_into(f'<{len(ws)}I', out, s - 0x48, *ws)
            return out

        img = make_img()
        logs = []
        matched = locate_stubs(img, 0x2000, [rule], logs.append)
        self.assertEqual(len(matched), 1, logs)
        self.assertFalse([line for line in logs if line.startswith('[RED]')], logs)
        _, base, others, found = matched[0]
        self.assertEqual((base, others), (0x500, {}))
        emitted, _, puts = self._run_stub_ctx(rule, base, others, found, img)
        self.assertEqual(emitted[2], LDRX(8, 19, 7))
        self.assertEqual(emitted[-2], 0x1e210800)
        self.assertEqual(emitted[-1], B(0x1800 + 4 * (len(emitted) - 1), 0x518))
        self.assertEqual(puts, [(0x500, [B(0x500, 0x1800)], rule['name'])])

        for label, bad_img in (
            ('missing_player', make_img(with_player=False)),
            ('missing_fields', make_img(with_time_fields=False)),
            ('ambiguous', make_img(sites=(0x400, 0x800))),
        ):
            with self.subTest(bad=label):
                bad_logs = []
                self.assertEqual(locate_stubs(bad_img, 0x2000, [rule], bad_logs.append), [])
                self.assertTrue(bad_logs and bad_logs[0].startswith('[RED]'), bad_logs)

    def _adrp_add_insns(self, pc, target, reg):
        page_delta = ((target & ~0xfff) - (pc & ~0xfff)) >> 12
        w0 = 0x90000000 | ((page_delta & 3) << 29) | (((page_delta >> 2) & 0x7ffff) << 5) | reg
        w1 = 0x91000000 | ((target & 0xfff) << 10) | (reg << 5) | reg
        return w0, w1

    def test_crossworlds_single_player_rate_locator(self):
        import struct
        from nso_match import locate_stubs

        m = MODS[REPO / 'dm/games/01006E001823C000/patches.py']
        rule, = m.MATCH_STUBS['main']
        self.assertTrue(callable(rule.get('locate')))

        def add_leaf(out, at, k=9, *, with_tbl_ref=True):
            ws = [0x7100041f, 0x52800020 | k, 0x1a80c400 | (k << 16) | (k << 5), 0xd65f03c0]
            struct.pack_into('<4I', out, at, *ws)
            if with_tbl_ref:
                struct.pack_into('<2I', out, at - 0x40, *self._adrp_add_insns(at - 0x40, 0x2200, 9))

        def add_inline(out, at, k=11, d=12, mode2=14, g_reg=13, *, with_tail=True):
            a0, a1 = self._adrp_add_insns(at + 12, 0x2400, g_reg)
            ws = [
                0x52800040 | mode2, 0x7100041f | (k << 5),
                0x52800020 | k, 0x1a80c400 | (k << 16) | (k << 5) | d,
                a0, a1,
                0x39000400 | (g_reg << 5) | d,
                0x39000000 | (g_reg << 5) | mode2,
                (0x39000800 if with_tail else 0xd503201f) | ((g_reg << 5) | mode2 if with_tail else 0),
            ]
            struct.pack_into(f'<{len(ws)}I', out, at, *ws)

        # Positive 1: standalone leaf (1.00 layout)
        leaf_img = self._make_fde_image({})
        leaf_img[0x2200:0x22a0] = m._timing_table_sig
        add_leaf(leaf_img, 0x500, k=9)
        matched = locate_stubs(leaf_img, 0x2000, [rule], lambda _: None)
        self.assertEqual(len(matched), 1)
        _, base, others, found = matched[0]
        self.assertEqual((base, found['k'], found['d']), (0x504, 9, 0))
        emitted, _, puts = self._run_stub_ctx(rule, base, others, found, leaf_img)
        self.assertEqual(emitted, [])
        self.assertEqual(puts, [(0x504, [0x52800089, 0x1a9fd520], m.single_player_rate)])

        # Positive 2: inlined selector (1.41 layout) with shifted k/d/mode2/g_reg
        inl_img = self._make_fde_image({})
        inl_img[0x2200:0x22a0] = m._timing_table_sig
        add_inline(inl_img, 0x700, k=11, d=12, mode2=14, g_reg=13)
        matched = locate_stubs(inl_img, 0x2000, [rule], lambda _: None)
        self.assertEqual(len(matched), 1)
        _, base, others, found = matched[0]
        self.assertEqual((base, found['k'], found['d']), (0x708, 11, 12))
        _, _, puts = self._run_stub_ctx(rule, base, others, found, inl_img)
        self.assertEqual(puts, [(0x708, [0x5280008b, 0x1a9fd56c], m.single_player_rate)])

        bad_no_tbl = self._make_fde_image({})
        add_leaf(bad_no_tbl, 0x500, with_tbl_ref=True)
        bad_dup_tbl = self._make_fde_image({})
        bad_dup_tbl[0x2200:0x22a0] = m._timing_table_sig
        bad_dup_tbl[0x2300:0x23a0] = m._timing_table_sig
        add_leaf(bad_dup_tbl, 0x500)
        bad_no_ref = self._make_fde_image({})
        bad_no_ref[0x2200:0x22a0] = m._timing_table_sig
        add_leaf(bad_no_ref, 0x500, with_tbl_ref=False)
        bad_tail = self._make_fde_image({})
        bad_tail[0x2200:0x22a0] = m._timing_table_sig
        add_inline(bad_tail, 0x700, with_tail=False)
        bad_both = self._make_fde_image({})
        bad_both[0x2200:0x22a0] = m._timing_table_sig
        add_leaf(bad_both, 0x500)
        add_inline(bad_both, 0x700)
        for label, bad_img in (
            ('missing_table', bad_no_tbl),
            ('dup_table', bad_dup_tbl),
            ('no_tbl_ref', bad_no_ref),
            ('missing_tail_strb', bad_tail),
            ('ambiguous_both', bad_both),
        ):
            with self.subTest(bad=label):
                bad_logs = []
                self.assertEqual(locate_stubs(bad_img, 0x2000, [rule], bad_logs.append), [])
                self.assertTrue(bad_logs and bad_logs[0].startswith('[RED]'), bad_logs)

    def test_grime2_order_first_run_loads_locator(self):
        import struct
        from nso_asm import ADRP, B, BL, STRX
        from nso_match import locate_stubs

        m = MODS[REPO / 'dm/games/010003402954C000/patches.py']
        rule, = m.MATCH_STUBS['main']
        self.assertTrue(callable(rule.get('locate')))

        def make_img(*, in_fde=True, with_splash_read=True, with_accepted=True, extra_anchor=False):
            s_reg, self_reg, boot_reg, obj_reg, load_reg, splash_off = 9, 19, 21, 23, 10, 0x50
            preload_off = splash_off + 1
            fn = [0xd503201f] * 36
            fn[0] = 0xb9401000 | (self_reg << 5) | s_reg             # ldr w<s_reg>, [x19, #0x10]
            fn[1] = 0x2a1f03e0
            fn[2] = 0x7100081f | (s_reg << 5)                        # cmp w<s_reg>, #2
            fn[3] = 0xf9401400 | (self_reg << 5) | boot_reg          # ldr x<boot_reg>, [x19, #0x28]
            if with_splash_read:
                fn[4] = 0x39400000 | (splash_off << 10) | (boot_reg << 5) | s_reg
            fn[8] = 0x52800080 | s_reg                               # mov w<s_reg>, #4
            fn[9] = B(0x400 + 36, 0x400 + 30 * 4)                    # b store_return
            fn[10] = 0x7100141f | (s_reg << 5)                       # cmp w<s_reg>, #5
            fn[11] = 0x54000041                                      # b.ne .+8
            fn[14] = 0x39000000 | (preload_off << 10) | (obj_reg << 5) | 20  # strb w20, [x<obj>, #preload_off]
            fn[16] = 0x90000000 | load_reg                           # adrp x<load_reg>, ...
            fn[17] = 0xf9400000 | (load_reg << 5)                    # ldr x0, [x<load_reg>, #0]
            fn[20:25] = [0x2a1f03e1, 0x2a1f03e2, 0x52800c83, 0x2a1f03e4, 0xaa1f03e5]
            fn[30] = 0xb9001000 | (self_reg << 5) | s_reg            # store_return: str w<s>, [x19, #0x10]
            fn[31] = 0x52800020                                      # mov w0, #1
            fn[32] = 0xd65f03c0

            splash = [0xd503201f] * 12
            if with_accepted:
                splash[2] = 0xaa1f03e0
                splash[3] = BL(0x800 + 12, 0x200)                    # get_Accepted at 0x200
                splash[4] = 0x36000080                               # tbz w0, #0, ...
                splash[6] = 0x39000000 | (splash_off << 10) | (obj_reg << 5) | 20
            fns = {0x200: [0xd65f03c0], 0x800: splash}
            if in_fde:
                fns[0x400] = fn
            out = self._make_fde_image(fns)
            if not in_fde:
                struct.pack_into(f'<{len(fn)}I', out, 0x400, *fn)
            if extra_anchor:
                struct.pack_into('<5I', out, 0xc00, *fn[20:25])
            return out

        img = make_img()
        logs = []
        matched = locate_stubs(img, 0x2000, [rule], logs.append)
        self.assertEqual(len(matched), 1, logs)
        _, base, others, found = matched[0]
        self.assertEqual(base, 0x400)
        self.assertEqual(
            (found['load_delta'], found['resume_delta'], found['store_delta'], found['get_accepted']),
            (0x40, 0x28, 0x78, 0x200),
        )
        self.assertEqual((found['state_reg'], found['boot_reg'], found['obj_reg'], found['splash_off']), (9, 21, 23, 0x50))
        emitted, sites, puts = self._run_stub_ctx(rule, base, others, found, img, slot=0x2800)
        self.assertEqual(len(sites), 2)
        self.assertEqual(emitted[1], BL(0x1804, 0x200))
        self.assertEqual(emitted[3], 0x394142e9)                       # ldrb w9, [x23, #0x50]
        self.assertEqual(emitted[5], STRX(31, 19, 3))
        self.assertEqual(emitted[7], B(0x181c, 0x478))
        self.assertEqual(emitted[8], ADRP(10, 0x1820, 0x2800))
        self.assertEqual(puts[0][0], 0x440)
        self.assertEqual(puts[1][0], 0x428)

        for label, bad_img in (
            ('outside_fde', make_img(in_fde=False)),
            ('missing_splash_read', make_img(with_splash_read=False)),
            ('missing_accepted', make_img(with_accepted=False)),
            ('ambiguous_anchor', make_img(extra_anchor=True)),
        ):
            with self.subTest(bad=label):
                bad_logs = []
                self.assertEqual(locate_stubs(bad_img, 0x2000, [rule], bad_logs.append), [])
                self.assertTrue(bad_logs and bad_logs[0].startswith('[RED]'), bad_logs)

    def _make_fde_import_image(self, fns, sym_plts):
        """Build a minimal 0x6000-byte MOD0+FDE image with PLT import stubs {sym: plt_off}."""
        import struct
        from nso_asm import ADRP
        out = self._make_fde_image(fns)
        out.extend(bytes(0x2000))  # extend to 0x6000 for dynamic/plt metadata cleanly below 0x4000..0x6000
        struct.pack_into('<i', out, 0x24, 0x4000 - 0x20)  # MOD0->DT_DYNAMIC at 0x4000
        strtab, symtab, jmprel, got = 0x4200, 0x4400, 0x4800, 0x5000
        str_pos = strtab + 1
        items = list(sym_plts.items())
        for idx, (sym, plt) in enumerate(items, 1):
            raw = sym.encode('ascii') + b'\0'
            out[str_pos:str_pos + len(raw)] = raw
            struct.pack_into('<I', out, symtab + idx * 24, str_pos - strtab)
            str_pos += len(raw)
            slot = got + idx * 8
            struct.pack_into('<QQq', out, jmprel + (idx - 1) * 24, slot, (idx << 32) | 1026, 0)
            lo = slot & 0xfff
            struct.pack_into(
                '<4I', out, plt,
                ADRP(16, plt, slot),
                0xf9400211 | ((lo // 8) << 10),
                0x91000210 | (lo << 10),
                0xd61f0220,
            )
        dyn = [(5, strtab), (6, symtab), (20, 7), (23, jmprel), (2, len(items) * 24), (0, 0)]
        for i, (t, v) in enumerate(dyn):
            struct.pack_into('<qQ', out, 0x4000 + i * 16, t, v)
        return out

    def test_links_awakening_physx_completion_release_locator(self):
        from nso_match import resolve

        m = MODS[REPO / 'dm/games/01006BB00C6F0000/patches.py']
        rule, = m.MATCH_CUTS['main']
        self.assertTrue(callable(rule.get('locate')))

        def make_img(*, get_name=0x500, rel_off=0x510, with_str=True, extra_str=False, wrong_release=False):
            a0, a1 = self._adrp_add_insns(get_name, 0x2100, 0)
            rel_ws = [0xaa0003e0 if wrong_release else 0xf9400008, 0xf9400101, 0xd61f0020]
            out = self._make_fde_image({get_name: [a0, a1, 0xd65f03c0], rel_off: rel_ws})
            if with_str:
                s = b'Substep Completion Task\0'
                out[0x2100:0x2100 + len(s)] = s
            if extra_str:
                out[0x2200:0x2218] = b'Substep Completion Task\0'
            return out

        cuts = resolve(make_img(), 0x2000, [rule], lambda _: None)
        self.assertEqual(cuts, [(0x510, '080040f9', 'c0035fd6', cuts[0][3])])
        for bad_img in (
            make_img(with_str=False),
            make_img(extra_str=True),
            make_img(wrong_release=True),
            make_img(rel_off=0x700),
        ):
            bad_logs = []
            self.assertEqual(resolve(bad_img, 0x2000, [rule], bad_logs.append), [])
            self.assertTrue(bad_logs and bad_logs[0].startswith('[RED]'), bad_logs)

    def test_paper_mario_ttyd_frame_step_locators(self):
        from nso_asm import B, BL, NOP
        from nso_match import locate_stub, resolve

        m = MODS[REPO / 'dm/games/0100ECD018EBE000/patches.py']
        cut_rule, = m.MATCH_CUTS['main']
        fs_rule, = m.MATCH_FRAME_STEP['main']
        self.assertEqual(cut_rule['calls'], fs_rule['calls'])

        def make_img(*, at=0x400, floor_reg=10, dup_caller=False, with_floor=True, with_step=True):
            plts = {'_ZN2nn2oe25GetProgramTotalActiveTimeEv': 0x1c00, '_ZN2nn2os13ConvertToTickENS_8TimeSpanE': 0x1c20}
            fn = [NOP] * 24
            fn[1] = BL(at + 4, 0x1c00)
            fn[2] = BL(at + 8, 0x1c20)
            if with_floor:
                fn[5] = 0x52800040 | floor_reg                  # mov w<reg>, #2
                fn[7] = 0x7100091f                              # cmp w8, #2
                fn[8] = 0x1a80c108 | (floor_reg << 16)          # csel w8, w8, w<reg>, gt
            if with_step:
                fn[14] = 0x91008260                             # add x0, x19, #0x20
                fn[15] = 0xbd004660                             # str s0, [x19, #0x44]
                fn[16] = BL(at + 64, 0x200)
                fn[17] = 0x91016260                             # add x0, x19, #0x58
            fns = {0x200: [0xd65f03c0], at: fn}
            if dup_caller:
                fns[0x700] = [BL(0x700, 0x1c00), BL(0x704, 0x1c20), 0xd65f03c0]
            return self._make_fde_import_image(fns, plts)

        img = make_img()
        cuts = resolve(img, 0x2000, [cut_rule], lambda _: None)
        self.assertEqual([(c[0], c[1], c[2]) for c in cuts], [(0x414, '4a008052', '2a008052')])
        fs_res = locate_stub(img, 0x2000, [fs_rule], lambda _: None)
        assert fs_res is not None
        _, base, others, found = fs_res
        self.assertEqual((base, found), (0x400, {'step_delta': 60, 'orig': '604600bd'}))
        emitted, sites, puts = self._run_stub_ctx(fs_rule, base, others, found, img)
        self.assertEqual(sites, [(0x43c, '604600bd')])
        self.assertEqual(emitted[-1], B(0x1800 + 4 * (len(emitted) - 1), 0x440))
        self.assertEqual(puts[0][0], 0x43c)

        for bad_kw in ({'dup_caller': True}, {'with_floor': False}):
            self.assertEqual(resolve(make_img(**bad_kw), 0x2000, [cut_rule], lambda _: None), [])
        for bad_kw in ({'dup_caller': True}, {'with_step': False}):
            self.assertIsNone(locate_stub(make_img(**bad_kw), 0x2000, [fs_rule], lambda _: None))

    def test_dark_souls_remastered_limiter_and_step_locators(self):
        import struct
        from nso_asm import ADRP, BL, NOP
        from nso_match import Image, resolve

        m = MODS[REPO / 'dm/games/01004AB00A260000/patches.py']
        lim_rule, step_rule = m.MATCH_CUTS['main']

        # Ensure synthetic step_fn matches _step_fn_fp using a 0x3c helper stub (identical words via nso_match body).
        # Build step_fn image first? Actually we check negative invariants + real signature logic by mocking _step_fn_fp or using exact words!
        # Since _step_fn_fp hashes 15 exact instructions + no branches, reproduce those exact 15 words from DSR:
        step_fn_words = [
            0xbd402001, 0x1e203821, 0x1e202028, 0xbd002001, 0x54000065,
            0xb900201f, 0x3900701f, 0xbd402801, 0x1e203820, 0x1e202008,
            0xbd002800, 0x54000065, 0xb9402408, 0xb9002808, 0xd65f03c0,
        ]
        self.assertEqual(Image(self._make_fde_image({0x300: step_fn_words}), 0x2000).fingerprint(0x300), m._step_fn_fp)

        def make_img(*, wrong_tick=False, extra_lim=False, wrong_const=False, dup_60=False):
            plts = {'_ZN2nn2os13GetSystemTickEv': 0x1c00}
            fns = {
                0x300: step_fn_words,
                0x360: [BL(0x360, 0x1c00), 0xd65f03c0] if not wrong_tick else [0xd65f03c0],
                0x500: [NOP, 0x321f0fe1, 0xaa1303e0, BL(0x50c, 0x360), 0xf9401660, 0xd65f03c0],
                0x600: [ADRP(8, 0x600, 0x2000), 0xbd404108, 0x4ea81d00, BL(0x60c, 0x300), 0xd65f03c0],  # +0x40 in page 0x2000
            }
            if extra_lim:
                fns[0x700] = [0x321f0fe1, 0xaa1303e0, BL(0x708, 0x360), 0xf9401660, 0xd65f03c0]
            out = self._make_fde_import_image(fns, plts)
            struct.pack_into('<I', out, 0x2040, 0x3f800000 if wrong_const else 0x3d088889)
            struct.pack_into('<I', out, 0x2080, 0x3c888889)  # imm12 = 0x20 -> 0xbd408108 = '088140bd'
            if dup_60:
                struct.pack_into('<I', out, 0x2084, 0x3c888889)
            return out

        img = make_img()
        cuts = resolve(img, 0x2000, [lim_rule, step_rule], lambda _: None)
        self.assertEqual([(c[0], c[1], c[2]) for c in cuts], [
            (0x504, 'e10f1f32', '81078052'),
            (0x604, '084140bd', '088140bd'),
        ])
        for bad_kw in ({'wrong_tick': True}, {'extra_lim': True}):
            self.assertEqual(resolve(make_img(**bad_kw), 0x2000, [lim_rule], lambda _: None), [])
        for bad_kw in ({'wrong_const': True}, {'dup_60': True}):
            self.assertEqual(resolve(make_img(**bad_kw), 0x2000, [step_rule], lambda _: None), [])

    def test_trails_from_zero_dxvk_predicates_locator(self):
        from nso_match import resolve

        m = MODS[REPO / 'dm/games/01001920156C2000/patches.py']
        rule, = m.MATCH_CUTS['main']
        self.assertTrue(callable(rule.get('locate')))

        def make_img(*, count=67, omit=None, split_fail=False):
            # Build DXVK feature checker at 0x200..0x200 + (count * 4 + 2) * 4 bytes
            ws = []
            fail_idx = count * 4
            offs = [0x14 + 4 * i for i in range(count - 1)] + [0x1e0]
            if omit is not None:
                offs = [0x200 + i * 4 if x == omit else x for i, x in enumerate(offs)]
            for idx, b_off in enumerate(offs):
                base = idx * 4
                target_idx = fail_idx + 1 if (split_fail and idx == 10) else fail_idx
                delta_words = target_idx - (base + 3)
                a_off = 0x75c + 4 * idx
                ws.extend([
                    0xb9400008 | ((a_off // 4) << 10),
                    0x35000068,
                    0xb9400028 | ((b_off // 4) << 10),
                    0x35000008 | ((delta_words & 0x7ffff) << 5),
                ])
            ws.extend([0x52800000, 0xd65f03c0])  # fail: mov w0, #0; ret
            return self._make_fde_image({0x200: ws})

        cuts = resolve(make_img(), 0x2000, [rule], lambda _: None)
        self.assertEqual(len(cuts), 9)
        self.assertTrue(all(c[2] == '1f2003d5' for c in cuts))
        for bad_img in (make_img(count=40), make_img(omit=0x24), make_img(split_fail=True)):
            self.assertEqual(resolve(bad_img, 0x2000, [rule], lambda _: None), [])

    def test_xc3_malloc_region_and_arena_locator(self):
        from nso_asm import B, NOP
        from nso_match import resolve

        m = MODS[REPO / 'dm/games/010074F013262000/patches.py']
        rule, = [r for r in m.MATCH_CUTS['main'] if r.get('alias_only')]

        def make_img(*, wrong_region=False, extra_arena=False, missing_cap=False):
            reg = [0xd2c001c0 if wrong_region else 0xd2c001e0, 0x52800021, 0x2a1f03e2, B(0x20c, 0x100)]
            arena = [NOP] * 16
            arena[2] = 0xb24083e9
            arena[3] = 0xf2a00049
            arena[8] = 0xb25f7be9
            arena[9] = 0xf2bfffc9
            arena[10] = NOP if missing_cap else 0xf2c00028
            fns = {0x100: [0xd65f03c0], 0x200: reg, 0x400: arena}
            if extra_arena:
                fns[0x600] = list(arena)
            return self._make_fde_image(fns)

        alias = set()
        cuts = resolve(make_img(), 0x2000, [rule], lambda _: None, alias_only=alias)
        self.assertEqual([(c[0], c[1], c[2]) for c in cuts], [
            (0x200, 'e001c0d2', '2000c0d2'),
            (0x408, 'e98340b2', 'e9ff9fd2'),
            (0x40c, '4900a0f2', '4900a4f2'),
            (0x420, 'e97b5fb2', 'e98361b2'),
            (0x424, 'c9ffbff2', 'c9ffbbf2'),
            (0x428, '2800c0f2', '4800a4f2'),
        ])
        self.assertEqual(alias, {0x200, 0x408, 0x40c, 0x420, 0x424, 0x428})
        for bad_kw in ({'wrong_region': True}, {'extra_arena': True}, {'missing_cap': True}):
            self.assertEqual(resolve(make_img(**bad_kw), 0x2000, [rule], lambda _: None), [])

    def test_batman_arkham_knight_gmalloc_and_task_ring_locators(self):
        from nso_asm import B, BL, NOP
        from nso_match import resolve

        m = MODS[REPO / 'dm/games/0100ACD0163D0000/patches.py']
        gm_rule, ring_rule = m.MATCH_CUTS['main']
        plts = {
            '__cxa_guard_acquire': 0x1c00,
            '__cxa_guard_release': 0x1c20,
            '_ZN2nn2os12TryLockMutexEPNS0_9MutexTypeE': 0x1c40,
        }

        def make_img(*, guard_mismatch=False, far_push=False, with_37gb=True):
            a0, a1 = self._adrp_add_insns(0x400, 0x2200, 0)
            r0, r1 = self._adrp_add_insns(0x440, 0x2220 if guard_mismatch else 0x2200, 0)
            s0, _ = self._adrp_add_insns(0x414, 0x2400, 8)
            gm = [NOP] * 20
            gm[0], gm[1], gm[2] = a0, a1, BL(0x408, 0x1c00)
            gm[3], gm[4], gm[5] = NOP, 0x34000040, s0
            gm[10], gm[11] = (0xd2a80001, 0xf2c00121) if with_37gb else (NOP, NOP)
            gm[16], gm[17], gm[18] = r0, r1, BL(0x448, 0x1c20)

            pop_fn = [
                BL(0x800, 0x1c40), 0xf9400268, 0x52800035,
                0xb9401e69, 0x92403d29, 0xf8697908, 0xd65f03c0,
            ]
            push_at = 0x1900 if far_push else 0xa00
            push_fn = [
                BL(push_at, 0x1c40), 0x92403d4a, 0xf82a7928,
                0xb9401a68, 0x11000508, 0xd65f03c0,
            ]
            return self._make_fde_import_image({0x400: gm, 0x800: pop_fn, push_at: push_fn}, plts)

        img = make_img()
        gm_cuts = resolve(img, 0x2000, [gm_rule], lambda _: None)
        self.assertEqual(len(gm_cuts), 1)
        self.assertEqual(gm_cuts[0][:3], (0x414, gm_cuts[0][1], (B(0x414, 0x440) & 0xffffffff).to_bytes(4, 'little').hex()))
        ring_cuts = resolve(img, 0x2000, [ring_rule], lambda _: None)
        self.assertEqual(len(ring_cuts), 7)
        self.assertEqual([c[0] for c in ring_cuts], [0xa04, 0xa08, 0xa0c, 0xa10, 0x804, 0x80c, 0x810])
        for bad_kw in ({'guard_mismatch': True}, {'with_37gb': False}):
            self.assertEqual(resolve(make_img(**bad_kw), 0x2000, [gm_rule], lambda _: None), [])
        self.assertEqual(resolve(make_img(far_push=True), 0x2000, [ring_rule], lambda _: None), [])

    def test_nfs_hot_pursuit_spin_limiter_locator(self):
        from nso_asm import BL, NOP
        from nso_match import resolve

        m = MODS[REPO / 'dm/games/010029B0118E8000/patches.py']
        rule, = m.MATCH_CUTS['main']
        self.assertTrue(callable(rule.get('locate')))
        plts = {'_ZN2nn2os13GetSystemTickEv': 0x1c00}

        def make_img(*, forward_branch=False, bad_loop=False, duplicate=False):
            benign = [BL(0x200, 0x1c00), NOP, 0xd65f03c0]
            def spin(start):
                bgt = 0x5400002c if forward_branch else 0x54ffff2c
                w1 = NOP if bad_loop else 0xa940a668
                return [BL(start, 0x1c00), w1, 0xf940126a, 0x8b000129, 0xcb080128, 0x8b0a0108, 0xeb0802ff, bgt, 0xd65f03c0]
            fns = {0x200: benign, 0x600: spin(0x600)}
            if duplicate:
                fns[0x800] = spin(0x800)
            return self._make_fde_import_image(fns, plts)

        cuts = resolve(make_img(), 0x2000, [rule], lambda _: None)
        self.assertEqual([(c[0], c[1], c[2]) for c in cuts], [(0x61c, '2cffff54', '1f2003d5')])
        for bad_kw in ({'forward_branch': True}, {'bad_loop': True}, {'duplicate': True}):
            self.assertEqual(resolve(make_img(**bad_kw), 0x2000, [rule], lambda _: None), [])

    def test_fe3h_interval_readers_and_render_wait_locators(self):
        import struct
        from nso_asm import ADRP, B, NOP
        from nso_match import locate_stubs, resolve

        m = MODS[REPO / 'dm/games/010055D009F78000/patches.py']
        cut_rule, = m.MATCH_CUTS['main']
        stub_rule, = m.MATCH_STUBS['main']
        self.assertTrue(cut_rule.get('fps_60'))
        self.assertTrue(callable(cut_rule.get('locate')))
        self.assertTrue(callable(stub_rule.get('locate')))

        def make_img(*, dup_int_table=False, missing_flt_reader=False, bad_const=False,
                     interior_branch=False, missing_forced=False):
            a0, a1 = self._adrp_add_insns(0x400, 0x2200, 9)
            b0, b1 = self._adrp_add_insns(0x600, 0x2200, 10)
            c0, c1 = self._adrp_add_insns(0x620, 0x2200, 10)
            d0, d1 = self._adrp_add_insns(0x800, 0x2240, 10)
            wait_ws = [NOP] * 24
            if interior_branch:
                wait_ws[0] = B(0xa00, 0xa14)
            wait_ws[4:9] = [0x1e2e1001, 0x1e201820, ADRP(8, 0xa18, 0x2400), 0xbd400908, 0x1e280800]
            if not missing_forced:
                wait_ws[12:17] = [0x2a080128, NOP, 0x7100011f, 0x321f03e8, 0x1a880123]
            wait_ws[-1] = 0xd65f03c0
            fns = {
                0x400: [a0, a1, 0xb8687920, 0xd65f03c0],
                0x600: [b0, b1, 0xb8697949, NOP, NOP, NOP, NOP, NOP, c0, c1, 0xb8697949, 0xd65f03c0],
                0x800: [d0 if missing_flt_reader else d0, d1, NOP if missing_flt_reader else 0xbc697941, 0xd65f03c0],
                0xa00: wait_ws,
            }
            if missing_flt_reader:
                fns[0x800] = [NOP, 0xd65f03c0]
            out = self._make_fde_image(fns)
            out[0x2200:0x2218] = m._t_int_sig
            if dup_int_table:
                out[0x2220:0x2238] = m._t_int_sig
            out[0x2240:0x2258] = m._t_flt_sig
            struct.pack_into('<f', out, 0x2008, 999.0 if bad_const else 1000.0)
            return out

        fps_offs = set()
        cuts = resolve(make_img(), 0x2000, [cut_rule], lambda _: None, fps_60=fps_offs)
        self.assertEqual([(c[0], c[1], c[2]) for c in cuts], [
            (0x408, '207968b8', 'e0030032'),
            (0x608, '497969b8', 'e9030032'),
            (0x628, '497969b8', 'e9030032'),
            (0x808, '417969bc', '01102e1e'),
        ])
        self.assertEqual(fps_offs, {0x408, 0x608, 0x628, 0x808})
        for bad_kw in ({'dup_int_table': True}, {'missing_flt_reader': True}):
            self.assertEqual(resolve(make_img(**bad_kw), 0x2000, [cut_rule], lambda _: None), [])

        img = make_img()
        matched = locate_stubs(img, 0x2000, [stub_rule], lambda _: None)
        self.assertEqual(len(matched), 1)
        _, base, others, found = matched[0]
        self.assertEqual((base, found['wait_delta'], found['forced_delta']), (0xa00, 0x10, 0x30))
        _, _, puts = self._run_stub_ctx(stub_rule, base, others, found, img)
        self.assertEqual([p[0] for p in puts], [0xa10, 0xa14, 0xa18, 0xa1c, 0xa30])
        self.assertEqual(puts[4][1], [0x2a1f03e8])
        for bad_kw in ({'bad_const': True}, {'interior_branch': True}, {'missing_forced': True}):
            self.assertEqual(locate_stubs(make_img(**bad_kw), 0x2000, [stub_rule], lambda _: None), [])

    def test_ori_wotw_registry_lock_locator(self):
        import struct
        from nso_asm import ADRP, B, BL, CBNZW, NOP
        from nso_match import locate_stubs

        m = MODS[REPO / 'dm/games/01008DD013200000/patches.py']
        rule, = m.MATCH_STUBS['main']
        self.assertTrue(callable(rule.get('locate')))
        plts = {
            '_ZN2nn2os9LockMutexEPNS0_9MutexTypeE': 0x1c00,
            '_ZN2nn2os11UnlockMutexEPNS0_9MutexTypeE': 0x1c20,
        }

        def pad(ws, n=26):
            return ws + [NOP] * (n - 1 - len(ws)) + [0xd65f03c0]

        def make_img(*, drop_lock=False, drop_copy=False, dup_bind=False):
            fns = {
                0x300: pad([0xb96f8808, CBNZW(8, 0x304, 0x140), 0x52862b17]),
                0x400: pad([0x2a2003e8, 0x72003d1f, 0x52860b08]),
                0x500: pad([NOP, NOP, NOP, 0xf9582c0a, NOP, 0x52860b08]),
                0x600: pad([0xb9400808, 0x3100051f, 0x784046e8]),
                0x700: pad([0x2a2603e8, 0x72003d1f, 0x39400108]),
                0x800: pad([0x52862b08, 0x52861609, 0x52861988]),
                0x900: pad([0xf9583409, 0xf958400a, 0x5280050b]),
                0xa00: pad([0x72003c76, 0x5ac012c8, 0x321b03e9]),
                0xb00: [0xf9583808, 0xf958340a, NOP, NOP, NOP, 0xd65f03c0],
            }
            if not drop_copy:
                fns[0xc00] = pad([0x52826008, 0x8b080000, 0x8b080021, 0x52845f08, 0x52846708, 0x52846f08])
            if dup_bind:
                fns[0xd00] = list(fns[0xb00])
            out = self._make_fde_import_image(fns, plts)
            if not drop_lock:
                struct.pack_into('<2I', out, 0x100, 0x91002000, B(0x104, 0x1c00))
            struct.pack_into('<2I', out, 0x110, 0x91002000, B(0x114, 0x1c20))
            struct.pack_into('<4I', out, 0x140, ADRP(0, 0x140, 0x2200), 0xf9400000, BL(0x148, 0x100), B(0x14c, 0x300))
            return out

        img = make_img()
        matched = locate_stubs(img, 0x2000, [rule], lambda _: None)
        self.assertEqual(len(matched), 1)
        _, base, others, found = matched[0]
        self.assertEqual((base, len(found['wrapped'])), (0x300, 10))
        _, sites, puts = self._run_stub_ctx(rule, base, others, found, img)
        self.assertEqual(len(sites), 10)
        self.assertEqual([p[0] for p in puts], [0x300, 0x400, 0x500, 0x600, 0x700, 0x800, 0x900, 0xa00, 0xb00, 0xc00])
        for bad_kw in ({'drop_lock': True}, {'drop_copy': True}, {'dup_bind': True}):
            bad_logs = []
            self.assertEqual(locate_stubs(make_img(**bad_kw), 0x2000, [rule], bad_logs.append), [])
            self.assertTrue(bad_logs and bad_logs[0].startswith('[RED]'), bad_logs)

    def test_atelier_boot_banner_wait(self):
        import engine_patches
        from nso_asm import NOP
        from nso_match import resolve

        rule, = [r for r in engine_patches.MATCH_CUTS['main'] if r.get('locate') is engine_patches._locate_boot_sysload_hold]

        def cuts(fns):
            return resolve(self._make_fde_image(fns), 0x2000, [rule], lambda _: None, red=False)

        # Synthetic scene: x20 owns the timer, dialog and state. w9 holds the loaded flag.
        scene = [0x710f9c1f, 0x54000181, 0xbd403680, 0x1e2e1001, 0x1e212000, 0x540000a5,
                 0x90000009, 0xf9400129, 0x39400129, 0x35000089, 0xf9402280, 0x5280006a, 0xb900328a, 0xd65f03c0]
        cut, = cuts({0x200: scene})
        self.assertEqual(cut[:3], (0x224, '89000035', '1f2003d5'))
        self.assertEqual(cuts({0x200: scene, 0x300: scene}), [])
        self.assertEqual(cuts({0x200: scene[:12], 0x230: scene[12:]}), [])
        for i, word in ((3, NOP), (9, 0x35000088), (10, 0xf9402260), (12, 0xb900328b)):
            with self.subTest(index=i):
                changed = scene.copy()
                changed[i] = word
                self.assertEqual(cuts({0x200: changed}), [])

    def test_unity_2018_threaded_stream_buffer_locator(self):
        import engine_patches
        from nso_asm import NOP
        from nso_match import resolve

        rule, = [r for r in engine_patches.MATCH_CUTS['main'] if 'ThreadedStreamBuffer' in r['name']]
        self.assertTrue(callable(rule.get('locate')))

        def make_img(*, drop_spin=False, drop_tail=False, dup_sleep=False, drop_ws=False):
            fn1 = [NOP, 0x710f9eff if not drop_spin else NOP, NOP, 0x91046268, 0x889ffd19, 0x91020268, 0xb9400108, 0xd65f03c0]
            fn2 = [
                NOP,
                0x91010269, 0x889ffd28, 0x91036268, 0xb9400108, NOP,
                0x91010269, 0x889ffd28, 0x91036268, 0xb9400108, NOP,
                0x91010269, 0x889ffd28, 0x7100069f, 0x54000080, 0xf9400fe8, NOP if drop_tail else 0xb9400108, 0x34000048,
                0xd65f03c0,
            ]
            fn3 = [
                NOP,
                0x91020269, 0x889ffd28, 0x91046268, 0xb9400108, NOP,
                0x91020269, 0x889ffd28, 0x91046268, 0xb9400108, NOP,
                0x91020269, 0x889ffd28, 0x7100069f, 0x54000080, 0xf9400be8, 0xb9400108, 0x34000048,
                0xd65f03c0,
            ]
            fn4 = [NOP, 0x710f9edf, NOP, 0x91036289, 0x889ffd39, 0x91010289, 0xb9400129, 0xd65f03c0]
            fns = {0x200: fn1, 0x300: fn2, 0x500: fn3}
            if not drop_ws:
                fns[0x700] = fn4
            if dup_sleep:
                fns[0x800] = list(fn1)
            return self._make_fde_image(fns)

        cuts = resolve(make_img(), 0x2000, [rule], lambda _: None, red=False)
        self.assertEqual([(c[0], c[1], c[2]) for c in cuts], [
            (0x218, '080140b9', '08fddf88'),
            (0x310, '080140b9', '08fddf88'),
            (0x324, '080140b9', '08fddf88'),
            (0x340, '080140b9', '08fddf88'),
            (0x510, '080140b9', '08fddf88'),
            (0x524, '080140b9', '08fddf88'),
            (0x540, '080140b9', '08fddf88'),
            (0x718, '290140b9', '29fddf88'),
        ])
        for bad_kw in ({'drop_spin': True}, {'drop_tail': True}, {'dup_sleep': True}, {'drop_ws': True}):
            self.assertEqual(resolve(make_img(**bad_kw), 0x2000, [rule], lambda _: None, red=False), [])

        # Unity 2018.1.2f1 (Katamari Damacy REROLL 1.2): other registers, the two stack slots swapped, a spin limit of 1,000 checked further from the store.
        def img_2018_1(**changed):
            fns = {
                0x200: [NOP, 0x710fa33f] + [NOP] * 22 + [0x91046288, 0x889ffd17, 0x91020288, 0xb9400108, 0xd65f03c0],
                0x300: [
                    NOP,
                    0x91010269, 0x889ffd28, 0x91036268, 0xb9400108, NOP,
                    0x91010269, 0x889ffd28, 0x91036268, 0xb9400108, NOP,
                    0x91010269, 0x889ffd28, 0x7100069f, 0x54000080, 0xf9400be8, 0xb9400108, 0x34000048,
                    0xd65f03c0,
                ],
                0x500: [
                    NOP,
                    0x91020269, 0x889ffd28, 0x91046268, 0xb9400108, NOP,
                    0x91020269, 0x889ffd28, 0x91046268, 0xb9400108, NOP,
                    0x91020269, 0x889ffd28, 0x7100069f, 0x54000080, 0xf9400fe8, 0xb9400108, 0x34000048,
                    0xd65f03c0,
                ],
                0x700: [NOP, 0x710fa13f] + [NOP] * 22 + [0x91036269, 0x889ffd37, 0x91010269, 0xb9400129, 0xd65f03c0],
            }
            for at, word in changed.items():
                start = int(at[1:4], 16)
                fns[start][int(at[5:])] = word
            return self._make_fde_image(fns)

        cuts = resolve(img_2018_1(), 0x2000, [rule], lambda _: None, red=False)
        self.assertEqual([(c[0], c[1], c[2]) for c in cuts], [
            (0x26c, '080140b9', '08fddf88'),
            (0x310, '080140b9', '08fddf88'),
            (0x324, '080140b9', '08fddf88'),
            (0x340, '080140b9', '08fddf88'),
            (0x510, '080140b9', '08fddf88'),
            (0x524, '080140b9', '08fddf88'),
            (0x540, '080140b9', '08fddf88'),
            (0x76c, '290140b9', '29fddf88'),
        ])
        for name, bad in (
            ('the store goes to another address', {'f200_25': 0x889ffd37}),
            ('the second address is off another register', {'f200_26': 0x91020268}),
            ('the load reads another address', {'f700_27': 0xb9400109}),
            ('no spin limit', {'f700_1': NOP}),
            ('the tail tests another register', {'f300_17': 0x34000049}),
        ):
            with self.subTest(name=name):
                self.assertEqual(resolve(img_2018_1(**bad), 0x2000, [rule], lambda _: None, red=False), [])

    def test_bf2_camera_step_locator(self):
        import struct
        import engine_patches
        from nso_asm import ADRP, BL, LDRX, NOP
        from nso_match import locate_stubs

        rule = engine_patches.bf2_camera_step
        self.assertTrue(callable(rule.get('locate')))

        def make_img(*, two_callers=False, wrong_got=False, drop_orbit=False, interleaved=False, prev_first=False):
            orb, c1, c2, setter = 0x200, 0x300, 0x400, 0x500
            interval_addr, got0, got1 = 0x2400, 0x2500, 0x2508
            orb_ws = [
                NOP, 0x528a5c09, 0xbc696900, NOP, NOP, NOP,
                0x1e200929 if not drop_orbit else NOP, 0xbd40ba60, 0x1e202900, 0xbd00be60, 0x1e212000, 0xd65f03c0,
            ]
            cur_ldr = 0xf9400108 | ((got0 & 0xfff) // 8 << 10)
            prev_ldr = 0xf9400129 | ((got1 & 0xfff) // 8 << 10)
            if not interleaved and not prev_first:
                setup = [ADRP(8, setter, got0), cur_ldr, ADRP(9, setter + 8, got1), prev_ldr]
            elif interleaved and not prev_first:
                setup = [ADRP(8, setter, got0), ADRP(9, setter + 4, got1), cur_ldr, prev_ldr]
            elif not interleaved and prev_first:
                setup = [ADRP(9, setter, got1), prev_ldr, ADRP(8, setter + 8, got0), cur_ldr]
            else:
                setup = [ADRP(9, setter, got1), ADRP(8, setter + 4, got0), prev_ldr, cur_ldr]
            set_ws = setup + [0xb940010a, 0xb9000100, 0xb900012a, 0xd65f03c0]
            fns = {orb: orb_ws, c1: [BL(c1, orb), 0xd65f03c0], setter: set_ws}
            if two_callers:
                fns[c2] = [BL(c2, orb), 0xd65f03c0]
            out = self._make_fde_image(fns)
            struct.pack_into('<i', out, 0x24, 0x3500 - 0x20)
            struct.pack_into('<qQqQqQ', out, 0x3500, 7, 0x3600, 8, 48, 0, 0)
            struct.pack_into('<QQq', out, 0x3600, got0, 1027, interval_addr + (0x10 if wrong_got else 0))
            struct.pack_into('<QQq', out, 0x3618, got1, 1027, interval_addr + 4)
            return out

        for interleaved, prev_first, want_offs in (
            (False, False, (0, 4)),
            (True, False, (0, 8)),
            (False, True, (8, 12)),
            (True, True, (4, 12)),
        ):
            with self.subTest(interleaved=interleaved, prev_first=prev_first):
                img = make_img(interleaved=interleaved, prev_first=prev_first)
                matched = locate_stubs(img, 0x2000, [{k: v for k, v in rule.items() if k != 'fps_required'}], lambda _: None)
                self.assertEqual(len(matched), 1)
                _, base, others, found = matched[0]
                self.assertEqual((base, others), (0x200, {'Monolith interval setter': 0x500}))
                self.assertEqual((found['interval_adrp'], found['interval_ldr']), want_offs)
                emitted, sites, puts = self._run_stub_ctx(rule, base, others, found, img)
                self.assertEqual(sites, [(0x218, '2909201e')])
                self.assertEqual(emitted[1:3], [ADRP(9, 0x1804, 0x2500), LDRX(9, 9, 0x500 // 8)])
                self.assertEqual(len(puts), 1)
        for bad_kw in ({'two_callers': True}, {'wrong_got': True}, {'drop_orbit': True}):
            bad_logs = []
            self.assertEqual(locate_stubs(make_img(**bad_kw), 0x2000, [{k: v for k, v in rule.items() if k != 'fps_required'}], bad_logs.append), [])
            self.assertTrue(bad_logs and bad_logs[0].startswith('[RED]'), bad_logs)

    def test_bf2_simulation_step_locator(self):
        import struct
        import engine_patches
        from nso_asm import ADRP, BL, NOP
        from nso_match import locate_stubs

        rule = engine_patches.bf2_simulation_step
        self.assertTrue(callable(rule.get('locate')))

        def make_img(*, drop_pre=False, drop_sv_set=False, drop_sv_mul=False,
                     drop_em_flag=False, drop_wait_got=False, drop_tora=False):
            pre, sv_set, sv_mul, setter, em_bind, em_fn, wait_fn, tora_fn = (
                0x200, 0x400, 0x500, 0x600, 0x700, 0x800, 0x900, 0xb00
            )
            interval_addr, em_addr = 0x2400, 0x2420
            got0, got1, got_em, tbl_slot = 0x2500, 0x2508, 0x2510, 0x2520
            se_str, tora_str = 0x2600, 0x2620

            pre_ws = [NOP] * (0x150 // 4)
            pre_ws[0:5] = [0x39400028, 0x34000548, 0xbd401400, 0x1e2e1001, 0x1e201820]
            pre_ws[0xac // 4:0xec // 4] = [
                0xbd408c01, 0xbd408000, 0x1e203822,
                ADRP(8, pre + 0xb8, 0x2000), 0xbd403103,
                0x1e20c042, 0x1e232040,
                NOP if drop_pre else 0x5400010d,
                0xbd401400, 0x1e2e1002, 0x1e201840, 0x1e200822,
                0xbd007800, 0x4ea11c20, 0x2d0f8402, 0xaa1f03e8,
            ]
            pre_ws[-1] = 0xd65f03c0

            sv_set_ws = [NOP if drop_sv_set else 0xf9400808, 0xbd1c8500, 0xd65f03c0]
            sv_mul_ws = [NOP if drop_sv_mul else 0xbd5c8660, 0xbd5c8a61, 0x1e210800, 0xd65f03c0]
            set_ws = [
                ADRP(8, setter, got0), 0xf9400108 | ((got0 & 0xfff) // 8 << 10),
                ADRP(9, setter + 8, got1), 0xf9400129 | ((got1 & 0xfff) // 8 << 10),
                0xb940010a, 0xb9000100, 0xb900012a, 0xd65f03c0,
            ]
            em_bind_ws = [
                NOP, NOP, NOP,
                ADRP(8, em_bind + 0xc, got_em), 0xf9400108 | ((got_em & 0xfff) // 8 << 10),
                NOP, 0xf9400100, BL(em_bind + 0x1c, em_fn), 0xd65f03c0,
            ]
            em_fn_ws = [
                NOP, NOP, NOP, NOP,
                NOP if drop_em_flag else 0xb9401e68,
                0x37080088, 0xd65f03c0,
            ]
            wait_ws = [NOP] * (0x90 // 4)
            if not drop_wait_got:
                wait_ws[0] = ADRP(19, wait_fn, got0)
                wait_ws[1] = 0xf9400273 | ((got0 & 0xfff) // 8 << 10)
            wait_ws[20:29] = [
                0xd63f0100, 0x340000b6, 0xbd400261, 0x5e21d821,
                0x1e210800, 0x14000002, 0x1e202800, 0x1e2a0800, 0x1e282000,
            ]
            wait_ws[-1] = 0xd65f03c0

            tora_ws = [
                0xa9bb67fc, NOP, 0xf9407a60, NOP,
                NOP if drop_tora else 0xb9464d08, 0x7100291f, 0xd65f03c0,
            ]

            fns = {
                pre: pre_ws, sv_set: sv_set_ws, sv_mul: sv_mul_ws,
                setter: set_ws, em_bind: em_bind_ws, em_fn: em_fn_ws,
                wait_fn: wait_ws, tora_fn: tora_ws,
            }
            out = self._make_fde_image(fns)
            out[se_str:se_str + 14] = b'setupSceneEnd\x00'
            out[tora_str:tora_str + 18] = b'minigame/tora.bin\x00'
            relas = [
                (got0, 1027, interval_addr),
                (got1, 1027, interval_addr + 4),
                (got_em, 1027, em_addr),
                (tbl_slot, 1027, se_str),
                (tbl_slot + 8, 1027, em_bind),
            ]
            struct.pack_into('<i', out, 0x24, 0x3500 - 0x20)
            struct.pack_into('<qQqQqQ', out, 0x3500, 7, 0x3600, 8, len(relas) * 24, 0, 0)
            for idx, r in enumerate(relas):
                struct.pack_into('<QQq', out, 0x3600 + idx * 24, *r)
            return out

        img = make_img()
        matched = locate_stubs(img, 0x2000, [{k: v for k, v in rule.items() if k != 'fps_required'}], lambda _: None)
        self.assertEqual(len(matched), 1)
        _, base, others, found = matched[0]
        self.assertEqual(base, 0x200)
        self.assertEqual(others, {
            'Monolith interval setter': 0x600,
            'BF2 EventManager binding': 0x700,
            'BF2 SceneView setTimeScale': 0x400,
            'Monolith frame wait': 0x900,
            'BF2 Tiger! Tiger! update': 0xb00,
        })
        _, sites, puts = self._run_stub_ctx(rule, base, others, found, img)
        self.assertEqual(sites, [(0x200, '28004039'), (0x2c8, '0d010054'), (0x400, '080840f9'), (0x954, 'b6000034'), (0xb00, 'fc67bba9')])
        self.assertEqual(len(puts), 5)
        for bad_kw in (
            {'drop_pre': True}, {'drop_sv_set': True}, {'drop_sv_mul': True},
            {'drop_em_flag': True}, {'drop_wait_got': True}, {'drop_tora': True},
        ):
            bad_logs = []
            self.assertEqual(
                locate_stubs(make_img(**bad_kw), 0x2000, [{k: v for k, v in rule.items() if k != 'fps_required'}], bad_logs.append),
                [],
            )
            self.assertTrue(bad_logs and bad_logs[0].startswith('[RED]'), bad_logs)

    def test_ffcc_cflat_timing_locator(self):
        from nso_asm import B, BL, NOP
        from nso_match import locate_stubs

        m = MODS[REPO / 'dm/games/0100CE4010AAC000/patches.py']
        rule, = [
            {k: v for k, v in r.items() if k != 'fps_required'}
            for r in m.MATCH_STUBS['main']
        ]
        self.assertTrue(callable(rule.get('locate')))

        def make_img(*, drop_pad=False, drop_late=False, drop_tmg=False, bad_upd_pro=False):
            upd, pad, late, tmu, tmg = 0x200, 0x400, 0x500, 0x600, 0x700
            pad_wrap = 0x3f0
            upd_ws = [NOP if bad_upd_pro else 0xa9be4ff4, NOP, 0xf9402a60, 0xaa1f03e1, BL(upd + 16, pad_wrap), 0xd65f03c0]
            pad_ws = [NOP] * 8
            if not drop_pad:
                pad_ws[1:7] = [0xb900017f, 0x2a080148, 0xb9000128, 0x3940b268, 0x34fffe28, 0xf9001274]
            pad_ws[7] = 0xd65f03c0
            late_ws = [0xa9bd57f6, NOP, 0x7100013f, 0x1a88b548, 0x121f7908, 0x4b080128, 0xb900f268, 0x39422268, 0xd65f03c0]
            if drop_late:
                late_ws[2] = NOP
            tmu_ws = [NOP, 0x2958a408, 0x11000508, 0xb900c408, 0x11000528, 0xb900c808, 0xb940d268, 0x7100051f, 0xfd003a61, 0xbd007e62, 0xd65f03c0]
            tmg_ws = [0xa9bf7bfd, 0x910003fd, NOP if drop_tmg else 0x32000be0, BL(tmg + 12, 0x100), 0xa8c17bfd, 0xd65f03c0]
            out = self._make_fde_image({0x100: [0xd65f03c0], upd: upd_ws, pad: pad_ws, late: late_ws, tmu: tmu_ws, tmg: tmg_ws})
            import struct
            struct.pack_into('<I', out, pad_wrap, B(pad_wrap, pad))
            return out

        img = make_img()
        matched = locate_stubs(img, 0x2000, [rule], lambda _: None)
        self.assertEqual(len(matched), 1)
        _, base, others, found = matched[0]
        self.assertEqual(
            (base, others),
            (0x200, {'PadController.UpdatePad': 0x400, 'CFlatEngine.LateUpdate': 0x500,
                     'Unity TimeManager frame update': 0x600, 'Unity GetTimeManager': 0x700}),
        )
        _, sites, puts = self._run_stub_ctx(rule, base, others, found, img, unity_target=0x2a00)
        self.assertEqual(len(sites), 4)
        self.assertEqual(len(puts), 3)
        for bad_kw in ({'drop_pad': True}, {'drop_late': True}, {'drop_tmg': True}, {'bad_upd_pro': True}):
            bad_logs = []
            self.assertEqual(locate_stubs(make_img(**bad_kw), 0x2000, [rule], bad_logs.append), [])
            self.assertTrue(bad_logs and bad_logs[0].startswith('[RED]'), bad_logs)

    def test_rs3_script_and_transition_timing_locator(self):
        from nso_asm import ADRP, BL, LDRX, NOP
        from nso_match import locate_stubs

        m = MODS[REPO / 'dm/games/0100D0400D27A000/patches.py']
        rule, = [
            {k: v for k, v in r.items() if k != 'fps_required'}
            for r in m.MATCH_STUBS['main']
        ]
        self.assertTrue(callable(rule.get('locate')))

        def make_img(*, drop_swap=False, dup_bf=False, wrong_ss_pro=False, drop_fc_caller=False):
            clamp = 0x100
            sd = 0x200
            step = 0x380
            act = 0x400
            ev_fade = 0x480
            gs_uf = 0x500
            gs_tr = 0x600
            gs_fl = 0x680
            gs_sb = 0x700
            op = 0x800
            mv = 0x900
            bf = 0x980
            bf_caller = 0xa00
            ss = 0xb00
            ss_caller = 0xb80
            fs = 0xc00
            fc = 0xc80
            fs_caller = 0xd00

            sd_ws = [NOP] * 0x40
            sd_ws[2:6] = [0x71000508, 0x540000ab, 0xb9000268, 0x540000a1]   # sub1 (+0x8, after=+0x28)
            sd_ws[8:10] = [BL(sd + 32, step), 0x36000000]
            sd_ws[14:17] = [BL(sd + 56, act), 0x910006b5, 0xf10102bf]
            sd_ws[20] = 0x91000508                                          # vframe (+0x50)
            sd_ws[24:26] = [0x528847e8, 0x72a001e8]                         # 999999
            sd_ws[30] = BL(sd + 120, ev_fade)
            sd_ws[34:38] = [0x71000508, 0x540000eb, 0xb9000268, 0x540000e1] # sub2 (+0x88, after=+0xb0)
            sd_ws[0x3f] = 0xd65f03c0

            ef_ws = [NOP, 0x11000921, BL(ev_fade + 8, clamp), 0xd65f03c0]
            gs_tr_ws = [NOP, 0x11000921, BL(gs_tr + 8, clamp), 0xd65f03c0]
            gs_fl_ws = [NOP, 0x11000921, BL(gs_fl + 8, clamp), 0xd65f03c0]
            gs_uf_ws = [
                NOP, 0x11000921, 0xaa1f03e0, 0xaa1f03e3, BL(gs_uf + 16, clamp),
                BL(gs_uf + 20, gs_tr), BL(gs_uf + 24, gs_fl), 0xd65f03c0,
            ]
            gs_sb_ws = [NOP] * 14
            gs_sb_ws[2] = ADRP(21, gs_sb + 8, 0x2200)
            gs_sb_ws[3] = LDRX(21, 21, 0)
            gs_sb_ws[5] = 0xf94002a8
            gs_sb_ws[6:10] = [0x11000921, 0xaa1f03e0, 0xaa1f03e3, BL(gs_sb + 36, clamp)]
            if not drop_swap:
                gs_sb_ws[11] = 0x32110129
            gs_sb_ws[13] = 0xd65f03c0

            op_ws = [NOP] * 24
            op_ws[2:6] = [0x11000528, 0xb9001268, 0x39409268, 0x7101653f]
            op_ws[8:11] = [0x11000509, 0x7101691f, 0xb9001269]
            op_ws[14] = BL(op + 56, sd)
            op_ws[18] = BL(op + 72, mv)
            op_ws[23] = 0xd65f03c0

            mv_ws = [NOP, 0xb9015a7f, 0x11000508, 0xb9015668, 0xd65f03c0]
            bf_ws = [NOP, 0x11000901, NOP, BL(bf + 12, clamp), 0xd65f03c0]
            bf_caller_ws = [NOP] * 16
            bf_caller_ws[2] = BL(bf_caller + 8, bf)
            bf_caller_ws[6] = BL(bf_caller + 24, bf)
            bf_caller_ws[12] = 0x52827254
            bf_caller_ws[15] = 0xd65f03c0

            ss_ws = [0x1100052b if wrong_ss_pro else 0xf81d0ff5, 0x1100052b, 0xd65f03c0]
            ss_caller_ws = [NOP, BL(ss_caller + 4, ss), 0xb9419a68, 0xb9419269, 0x11000508, 0x7100293f, 0xd65f03c0]
            fs_ws = [NOP, 0x11000529, 0x295ba668, 0xf80dc27f, 0x291aa668, 0xf80ec27f, 0xd65f03c0]
            fc_ws = [0xa9bc5ff8, NOP, 0xd65f03c0]
            fs_caller_ws = [
                NOP,
                0xaa0003e1, 0xaa1303e0, NOP if drop_fc_caller else BL(fs_caller + 12, fc),
                NOP, BL(fs_caller + 20, fs), 0xd65f03c0,
            ]

            fns = {
                clamp: [0xd65f03c0], sd: sd_ws, step: [NOP, 0xd65f03c0], act: [NOP, 0xd65f03c0],
                ev_fade: ef_ws, gs_uf: gs_uf_ws, gs_tr: gs_tr_ws, gs_fl: gs_fl_ws, gs_sb: gs_sb_ws,
                op: op_ws, mv: mv_ws, bf: bf_ws, bf_caller: bf_caller_ws,
                ss: ss_ws, ss_caller: ss_caller_ws, fs: fs_ws, fc: fc_ws, fs_caller: fs_caller_ws,
            }
            if dup_bf:
                fns[0xe00] = [0x52827254, 0xd65f03c0]
            return self._make_fde_image(fns)

        img = make_img()
        matched = locate_stubs(img, 0x2000, [rule], lambda _: None)
        self.assertEqual(len(matched), 1)
        _, base, others, found = matched[0]
        self.assertEqual(base, 0x200)
        self.assertEqual(set(others), set(rule['others']))
        _, sites, _ = self._run_stub_ctx(rule, base, others, found, img, unity_qs=(0x2a00, 0x10, 0x18, 8, 4))
        self.assertEqual(len(sites), 17)
        for bad_kw in ({'drop_swap': True}, {'dup_bf': True}, {'wrong_ss_pro': True}, {'drop_fc_caller': True}):
            bad_logs = []
            self.assertEqual(locate_stubs(make_img(**bad_kw), 0x2000, [rule], bad_logs.append), [])
            self.assertTrue(bad_logs and bad_logs[0].startswith('[RED]'), bad_logs)

    def test_xcx_de_locators(self):
        import struct
        from nso_asm import ADRP, B, BL, LDRX, NOP
        from nso_match import locate_stubs, resolve

        m = MODS[REPO / 'dm/games/0100453019AA8000/patches.py']
        cut_rule, = m.MATCH_CUTS['main']
        stub_rule, = [
            {k: v for k, v in r.items() if k != 'fps_required'}
            for r in m.MATCH_STUBS['main']
        ]
        self.assertTrue(callable(cut_rule.get('locate')))
        self.assertTrue(callable(stub_rule.get('locate')))

        # XCX uses x10 and a +8-byte gap between subtraction cuts in the first arena.
        reg = [0xd2c001e0, 0x52800021, 0x2a1f03e2, B(0x20c, 0x100)]
        arena = [NOP] * 16
        arena[2] = 0xb24083e9
        arena[3] = 0xf2a00049
        arena[8] = 0xb25f7bea
        arena[9] = NOP
        arena[10] = 0xf2bfffca
        arena[11] = 0xf2c00028
        img_cuts = self._make_fde_image({0x100: [0xd65f03c0], 0x200: reg, 0x400: arena})
        cuts = resolve(img_cuts, 0x2000, [cut_rule], lambda _: None)
        self.assertEqual([(c[0], c[1], c[2]) for c in cuts], [
            (0x200, 'e001c0d2', '2000c0d2'),
            (0x408, 'e98340b2', 'e9ff9fd2'),
            (0x40c, '4900a0f2', '4900a4f2'),
            (0x420, 'ea7b5fb2', 'ea8361b2'),
            (0x428, 'caffbff2', 'caffbbf2'),
            (0x42c, '2800c0f2', '4800a4f2'),
        ])

        def make_stub_img(*, drop_clamp=False, wrong_got=False, dup_orbit=False, interleaved=True, prev_first=False):
            cs, es, getter, setter, orb = 0x200, 0x300, 0x400, 0x500, 0x600
            interval_addr, got0, got1 = 0x2400, 0x2500, 0x2508
            es_ws = [ADRP(8, es, 0x2200), 0x91000108, 0xf9400108, 0xb4000068, 0xbd626d00, 0xd65f03c0, 0x2f00e400, 0xd65f03c0]
            get_ws = [ADRP(8, getter, interval_addr), 0x91000108 | ((interval_addr & 0xfff) << 10), 0xb9400100, 0xd65f03c0]
            cur_ldr = 0xf9400108 | ((got0 & 0xfff) // 8 << 10)
            prev_ldr = 0xf9400129 | ((got1 & 0xfff) // 8 << 10)
            if interleaved and not prev_first:
                setup = [ADRP(8, setter, got0), ADRP(9, setter + 4, got1), cur_ldr, prev_ldr]
            elif not interleaved and not prev_first:
                setup = [ADRP(8, setter, got0), cur_ldr, ADRP(9, setter + 8, got1), prev_ldr]
            elif interleaved and prev_first:
                setup = [ADRP(9, setter, got1), ADRP(8, setter + 4, got0), prev_ldr, cur_ldr]
            else:
                setup = [ADRP(9, setter, got1), prev_ldr, ADRP(8, setter + 8, got0), cur_ldr]
            set_ws = setup + [0xb940010a, 0xb9000100, 0xb900012a, 0xd65f03c0]
            cs_ws = [NOP] * 18
            cs_ws[2:5] = [BL(cs + 8, getter), 0x7100001f, 0x52800048]
            if not drop_clamp:
                cs_ws[6:12] = [0x52800789, 0x1ac80d28, 0x1e220108, 0xb9000fe8, 0x1e281809, 0xbd0013e9]
            cs_ws[12] = BL(cs + 48, es)
            cs_ws[17] = 0xd65f03c0
            orb_ws = [NOP, NOP, 0xbd40b6a8, 0x5286f7a8, 0x72a6b0c8, 0xd65f03c0]
            fns = {cs: cs_ws, es: es_ws, getter: get_ws, setter: set_ws, orb: orb_ws}
            if dup_orbit:
                fns[0x700] = list(orb_ws)
            out = self._make_fde_image(fns)
            # Attach DT_RELA relative entries in out[0x3500..] via MOD0+4.
            struct.pack_into('<i', out, 0x24, 0x3500 - 0x20)
            struct.pack_into('<qQqQqQ', out, 0x3500, 7, 0x3600, 8, 48, 0, 0)
            struct.pack_into('<QQq', out, 0x3600, got0, 1027, interval_addr + (0x10 if wrong_got else 0))
            struct.pack_into('<QQq', out, 0x3618, got1, 1027, interval_addr + 4)
            return out

        for interleaved, prev_first, want_offs in (
            (True, False, (0, 8)),
            (False, False, (0, 4)),
            (True, True, (4, 12)),
            (False, True, (8, 12)),
        ):
            with self.subTest(interleaved=interleaved, prev_first=prev_first):
                img = make_stub_img(interleaved=interleaved, prev_first=prev_first)
                matched = locate_stubs(img, 0x2000, [stub_rule], lambda _: None)
                self.assertEqual(len(matched), 1)
                _, base, others, found = matched[0]
                self.assertEqual((base, others), (0x600, {'interval setter': 0x500, 'elapsed seconds': 0x300, 'clamped task step': 0x200}))
                self.assertEqual((found['interval_adrp'], found['interval_ldr']), want_offs)
                emitted, sites, puts = self._run_stub_ctx(stub_rule, base, others, found, img)
                self.assertEqual(sites, [(0x608, 'a8b640bd')])
                self.assertEqual(emitted[1:3], [ADRP(8, 0x1804, 0x2500), LDRX(8, 8, 0x500 // 8)])
                self.assertEqual(len(puts), 1)
        for bad_kw in ({'drop_clamp': True}, {'wrong_got': True}, {'dup_orbit': True}):
            bad_logs = []
            self.assertEqual(locate_stubs(make_stub_img(**bad_kw), 0x2000, [stub_rule], bad_logs.append), [])
            self.assertTrue(bad_logs and bad_logs[0].startswith('[RED]'), bad_logs)

    def test_aoc_frame_step_locator(self):
        from nso_asm import ADRP, NOP
        from nso_match import locate_stub

        m = MODS[REPO / 'dm/games/01002B00111A2000/patches.py']
        rule, = m.MATCH_FRAME_STEP['main']
        self.assertTrue(callable(rule.get('locate')))

        def make_img(*, drop_kids=False, drop_nn=False, drop_sc=False, drop_bw=False):
            kids, nn, sc, bw = 0x200, 0x400, 0x500, 0x600
            kids_ws = [NOP] * 30
            if not drop_kids:
                kids_ws[2:5] = [0x39437368, 0xb940cb74, 0xb9000fe8]
            kids_ws[8:11] = [0xb94036e8, 0xb9001a68, 0xbd4046e0]
            kids_ws[14:22] = [
                ADRP(19, kids + 56, 0x2200), 0xf9400268, 0xb4000048, NOP,
                0xb96a9109, 0xb96a9508, 0x910143e0, 0x290b23e9,
            ]
            kids_ws[29] = 0xd65f03c0

            nn_ws = [NOP, 0xd28000a9, 0xf2c00049, 0x9104e3e1, 0xa914abe9, 0xb26003e9, 0xa915a7e8, 0xd65f03c0]
            if drop_nn:
                nn_ws[2] = NOP

            sc_ws = [NOP] * 20
            sc_ws[2:5] = [0x39400d2b, 0x1100054a, 0x3730004b]
            sc_ws[11:14] = [0x39400d2b, 0x5100054a, 0x3730004b]
            if drop_sc:
                sc_ws[12] = NOP
            sc_ws[19] = 0xd65f03c0

            bw_ws = [NOP, 0x53047d29, 0x321e0fea, 0x1ac9094a, 0x1e230140, ADRP(11, bw + 20, 0x2400), 0xb900016a, 0xd65f03c0]
            if drop_bw:
                bw_ws[1] = NOP

            return self._make_fde_image({kids: kids_ws, nn: nn_ws, sc: sc_ws, bw: bw_ws})

        img = make_img()
        res = locate_stub(img, 0x2000, [rule], lambda _: None)
        self.assertIsNotNone(res)
        assert res is not None
        _, base, others, found = res
        self.assertEqual((base, others), (0x200, {'nnMain': 0x400, 'scene update': 0x500, 'frame-rate block writer': 0x600}))
        _, sites, puts = self._run_stub_ctx(rule, base, others, found, img)
        self.assertEqual(len(sites), 5)
        self.assertEqual(len(puts), 5)
        for bad_kw in ({'drop_kids': True}, {'drop_nn': True}, {'drop_sc': True}, {'drop_bw': True}):
            bad_logs = []
            self.assertIsNone(locate_stub(make_img(**bad_kw), 0x2000, [rule], bad_logs.append))
            self.assertTrue(bad_logs and bad_logs[0].startswith('[RED]'), bad_logs)

    def test_sdk_wide_rules_change_what_their_names_say(self):
        # Every SDK-wide rule locates its target structurally (or by reviewed loop bytes for placement), preserving destination registers.
        # Verify positive matches, non-overlap between old_vamm and align, and fail-closed rejection on broken invariants.
        import nso_asm, nso_match
        m = MODS[REPO / 'dm/tools/sdk_patches.py']
        rules = {r['name']: r for r in m.MATCH_CUTS['sdk']}
        for rule in m.MATCH_CUTS['sdk']:
            with self.subTest(rule=rule['name']):
                self.assertTrue(callable(rule.get('locate')))

        NOP = 0xd503201f

        make_sdk_image = self._make_fde_image

        def make_node_fn(start, *, rd0=8, rd1=9, orr=False, stp_limit=False, with_stp12=True, with_limit_store=True):
            ws = [NOP] * 50
            c0 = (0x320b23e0 if orr else 0x52a7fc00) | rd0
            c1 = (0x320b23e0 if orr else 0x52a7fc00) | rd1
            ws[4] = c0
            ws[6] = 0x8b000020 | (rd0 << 16) | rd0   # add x<rd0>, x1, x<rd0>
            if with_stp12:
                ws[8] = 0xa9000801                    # stp x1, x2, [x0]
            if with_limit_store:
                ws[10] = (0xa9028000 | rd0) if stp_limit else (0xf9001400 | rd0)
            ws[12] = nso_asm.BL(start + 48, 0x100)
            ws[30] = c1
            ws[32] = 0xa9020000 | (rd1 << 10)         # stp x0, x<rd1>, [x0, #0x20]
            ws[49] = 0xd65f03c0
            return ws

        def make_old_vamm_node_fn(
            start,
            *,
            rd0=9,
            rd1=10,
            orr=True,
            direct_limit_store=False,
            pad=0,
            with_stp_base_size=True,
            with_limit_store=True,
            with_unit_heap=True,
            with_occ_store=True,
            with_sentinel=True,
            alloc_helper=0x100,
        ):
            ws = [NOP] * (56 + pad)
            p = pad
            c0 = (0x320203e0 if orr else 0x52a80000) | rd0
            c1 = (0x320203e0 if orr else 0x52a80000) | rd1
            ws[p + 1] = 0xaa0003f4                                # mov x20, x0
            ws[p + 2] = 0xaa0103e8                                # mov x8, x1
            ws[p + 3] = 0x321403e1 if orr else 0x52820001         # mov w1, #0x1000
            ws[p + 4] = 0xaa1403f5                                # mov x21, x20
            ws[p + 5] = c0
            if with_stp_base_size:
                ws[p + 6] = 0xa9000a88                            # stp x8, x2, [x20]
            ws[p + 7] = 0x8b000100 | (rd0 << 16) | rd0            # add x<rd0>, x8, x<rd0>
            if with_limit_store:
                if direct_limit_store:
                    ws[p + 9] = 0xf9001680 | rd0                  # str x<rd0>, [x20, #0x28]
                else:
                    ws[p + 8] = 0xf8018ea8                        # str x8, [x21, #0x18]!
                    ws[p + 9] = 0xf9000aa0 | rd0                  # str x<rd0>, [x21, #0x10]
            ws[p + 11] = nso_asm.BL(start + (p + 11) * 4, 0x140)  # bl AllocateMemoryPages
            if with_unit_heap:
                ws[p + 16] = 0x321403e1 if orr else 0x52820001    # mov w1, #0x1000
                ws[p + 17] = 0x321c07e2 if orr else 0x52800602    # mov w2, #0x30
            ws[p + 20] = nso_asm.BL(start + (p + 20) * 4, 0x180)  # bl UnitHeap::Initialize
            ws[p + 24] = nso_asm.BL(start + (p + 24) * 4, alloc_helper)  # bl alloc_node
            ws[p + 28] = c1
            if with_occ_store:
                ws[p + 30] = 0xa9020109 | (rd1 << 10)             # stp x9, x<rd1>, [x8, #0x20]
            if with_sentinel:
                ws[p + 36] = 0xa9027d09                           # stp x9, xzr, [x8, #0x20]
            ws[p + 55] = 0xd65f03c0
            return ws, (p + 5) * 4, (p + 28) * 4

        def make_align_fn(start=0x400, *, r32m=11, r1g=10, r4m=8, mid=10, out=10, sz_hi=20, sz_mid=20, orr=False, with_csel=True, with_guard=True, alloc_helper=0x100):
            ws = [NOP] * 60
            ws[4] = nso_asm.BL(start + 16, alloc_helper)
            ws[10] = 0xd35efc00 | (sz_hi << 5) | 10   # lsr x10, x<sz_hi>, #0x1e
            ws[11] = 0xd359fc00 | (sz_mid << 5) | 9   # lsr x9, x<sz_mid>, #0x19
            ws[12] = (0x320703e0 if orr else 0x52a04000) | r32m
            ws[14] = (0x320203e0 if orr else 0x52a80000) | r1g
            ws[16] = (0x320a03e0 if orr else 0x52a00800) | r4m
            if with_csel:
                ws[17] = 0x9a800000 | (r1g << 16) | (r32m << 5) | mid
                ws[19] = 0x9a800000 | (mid << 16) | (r4m << 5) | out
            if with_guard:
                ws[24] = 0xb2402c00 | (out << 5) | 9   # orr x9, x<out>, #0xfff
                ws[25] = 0xcb0003e0 | (out << 16) | out
            ws[59] = 0xd65f03c0
            return ws

        vamm_rule, node_rule, align_rule = rules[m.old_vamm], rules[m.node_area], rules[m.alignment]
        # The old allocator also matches the structural size-class test. Only
        # a complete old constructor + allocator pair owns its 1 GB instruction.
        old_ctor, c0_off, c1_off = make_old_vamm_node_fn(0x200)
        img_old = make_sdk_image({
            0x100: [0xd65f03c0], 0x140: [0xd65f03c0], 0x180: [0xd65f03c0],
            0x200: old_ctor, 0x400: make_align_fn(0x400, orr=True),
        })
        def resolve_sdk(data):
            return nso_match.resolve(data, 0x2000, m.MATCH_CUTS['sdk'], lambda _: None, red=False)
        self.assertEqual(
            [(c[0], c[2]) for c in resolve_sdk(img_old)],
            [(0x200 + c0_off, '0980a052'), (0x200 + c1_off, '0a80a052'), (0x438, '0a40a052')],
        )
        # SDK 5 copies x0 and x1 like the older constructor but reserves 0x3fe00000.
        # It gets the 62 MiB node area and all three 2 MiB alignment cuts together.
        saved, limit, occupied = make_old_vamm_node_fn(0x200, direct_limit_store=True)
        saved[limit // 4], saved[occupied // 4] = 0x320b23e9, 0x320b23ea
        self.assertEqual(
            [(c[0], c[2]) for c in resolve_sdk(make_sdk_image({
                0x100: [0xd65f03c0], 0x140: [0xd65f03c0], 0x180: [0xd65f03c0],
                0x200: saved, 0x400: make_align_fn(0x400, orr=True),
            }))],
            [(0x200 + limit, '097ca052'), (0x200 + occupied, '0a7ca052'),
             (0x430, '0b04a052'), (0x438, '0a04a052'), (0x440, '0804a052')],
        )
        # Without the 0x40000000 constructor, align() owns all three size classes.
        self.assertEqual(
            [c[2] for c in resolve_sdk(make_sdk_image({0x100: [0xd65f03c0], 0x400: make_align_fn(0x400, orr=True)}))],
            ['0b04a052', '0a04a052', '0804a052'],
        )
        # Reallocated registers, shifted prologue, movz encoding, and direct [x20, #0x28] limit store.
        old_ctor2, c0_off2, c1_off2 = make_old_vamm_node_fn(0x200, rd0=12, rd1=13, orr=False, direct_limit_store=True, pad=4)
        img_old2 = make_sdk_image({
            0x100: [0xd65f03c0], 0x140: [0xd65f03c0], 0x180: [0xd65f03c0],
            0x200: old_ctor2, 0x400: make_align_fn(0x400, r32m=15, r1g=14, r4m=13, mid=12, out=11, orr=False),
        })
        self.assertEqual(
            [(c[0], c[2]) for c in resolve_sdk(img_old2)],
            [(0x200 + c0_off2, '0c80a052'), (0x200 + c1_off2, '0d80a052'), (0x438, '0e40a052')],
        )

        for label, fns, exp_offs, exp_news in [
            ('node_mov_reallocated_regs', {0x100: [0xd65f03c0], 0x400: make_node_fn(0x400, rd0=12, rd1=14)},
             [0x400 + 16, 0x400 + 120], ['0c7ca052', '0e7ca052']),
            ('node_orr_stp_limit', {0x100: [0xd65f03c0], 0x400: make_node_fn(0x400, orr=True, stp_limit=True)},
             [0x400 + 16, 0x400 + 120], ['087ca052', '097ca052']),
        ]:
            with self.subTest(pos=label):
                cuts = nso_match.resolve(make_sdk_image(fns), 0x2000, [node_rule], lambda _: None, red=False)
                self.assertEqual([c[0] for c in cuts], exp_offs)
                self.assertEqual([c[2] for c in cuts], exp_news)

        for label, fns, exp_news in [
            ('align_mov_reallocated', {0x100: [0xd65f03c0], 0x400: make_align_fn(0x400, r32m=15, r1g=14, r4m=13, mid=12, out=11)},
             ['0f04a052', '0e04a052', '0d04a052']),
            ('align_orr', {0x100: [0xd65f03c0], 0x400: make_align_fn(0x400, orr=True)},
             ['0b04a052', '0a04a052', '0804a052']),
        ]:
            with self.subTest(pos=label):
                cuts = nso_match.resolve(make_sdk_image(fns), 0x2000, [align_rule], lambda _: None, red=False)
                self.assertEqual([c[2] for c in cuts], exp_news)

        helpers = {0x100: [0xd65f03c0], 0x140: [0xd65f03c0], 0x180: [0xd65f03c0], 0x1c0: [0xd65f03c0]}
        for label, rule, fns in [
            ('old_vamm_missing_stp_base_size', vamm_rule, {**helpers, 0x200: make_old_vamm_node_fn(0x200, with_stp_base_size=False)[0], 0x400: make_align_fn(0x400, orr=True)}),
            ('old_vamm_missing_limit_store', vamm_rule, {**helpers, 0x200: make_old_vamm_node_fn(0x200, with_limit_store=False)[0], 0x400: make_align_fn(0x400, orr=True)}),
            ('old_vamm_missing_unit_heap', vamm_rule, {**helpers, 0x200: make_old_vamm_node_fn(0x200, with_unit_heap=False)[0], 0x400: make_align_fn(0x400, orr=True)}),
            ('old_vamm_missing_occ_store', vamm_rule, {**helpers, 0x200: make_old_vamm_node_fn(0x200, with_occ_store=False)[0], 0x400: make_align_fn(0x400, orr=True)}),
            ('old_vamm_missing_sentinel', vamm_rule, {**helpers, 0x200: make_old_vamm_node_fn(0x200, with_sentinel=False)[0], 0x400: make_align_fn(0x400, orr=True)}),
            ('old_vamm_no_shared_callee', vamm_rule, {**helpers, 0x200: make_old_vamm_node_fn(0x200, alloc_helper=0x100)[0], 0x400: make_align_fn(0x400, orr=True, alloc_helper=0x1c0)}),
            ('old_vamm_no_align', vamm_rule, {**helpers, 0x200: make_old_vamm_node_fn(0x200)[0]}),
            ('old_vamm_ambiguous', vamm_rule, {**helpers, 0x200: make_old_vamm_node_fn(0x200)[0], 0x600: make_old_vamm_node_fn(0x600)[0], 0x400: make_align_fn(0x400, orr=True)}),
            ('node_mixed_ambiguous', node_rule, {**helpers, 0x200: saved, 0x400: make_node_fn(0x400)}),
            ('node_missing_stp12', node_rule, {0x100: [0xd65f03c0], 0x400: make_node_fn(0x400, with_stp12=False)}),
            ('node_missing_limit_store', node_rule, {0x100: [0xd65f03c0], 0x400: make_node_fn(0x400, with_limit_store=False)}),
            ('node_ambiguous', node_rule, {0x100: [0xd65f03c0], 0x400: make_node_fn(0x400), 0x600: make_node_fn(0x600)}),
            ('align_mismatched_sz_reg', align_rule, {0x100: [0xd65f03c0], 0x400: make_align_fn(0x400, sz_hi=20, sz_mid=19)}),
            ('align_no_csel', align_rule, {0x100: [0xd65f03c0], 0x400: make_align_fn(0x400, with_csel=False)}),
            ('align_no_guard', align_rule, {0x100: [0xd65f03c0], 0x400: make_align_fn(0x400, with_guard=False)}),
            ('align_ambiguous', align_rule, {0x100: [0xd65f03c0], 0x400: make_align_fn(0x400), 0x600: make_align_fn(0x600)}),
        ]:
            with self.subTest(neg=label):
                self.assertEqual(nso_match.resolve(make_sdk_image(fns), 0x2000, [rule], lambda _: None, red=False), [])

    def test_region_placement_takes_the_lowest_hole(self):
        # The placement rule's loop, run before and after its cuts by a small interpreter of the instructions it uses, over trees of regions laid out as the SDK's (node +0x0 left,
        # +0x8 right, +0x10 parent, +0x20 start, +0x28 size; a fixed region at the bottom and an empty one at the end). Before: the highest hole that fits, 4 KB clear on both sides.
        # After: the lowest hole that fits, regions may touch. Both fail with no hole, the cut search included at the empty top region (its successor climbs to the root, parent 0).
        import random, struct
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        from capstone.arm64 import ARM64_OP_REG, ARM64_OP_MEM
        import nso_match
        m = MODS[REPO / 'dm/tools/sdk_patches.py']
        loop = m._place_loop
        cut = bytearray(loop)
        for off, old, new, _ in m._place_cuts:
            self.assertEqual(loop[off:off + 4].hex(), old); cut[off:off + 4] = bytes.fromhex(new)
        CODE, M64 = 0x10000, (1 << 64) - 1
        md = Cs(CS_ARCH_ARM64, CS_MODE_ARM); md.detail = True
        def decode(code):   # address → (mnemonic, condition, operands: ('r', name) / ('i', value) / ('m', base name, displacement))
            prog = {}
            for i in md.disasm(bytes(code), CODE):
                ops = []
                for o in i.operands:
                    if o.type == ARM64_OP_REG: ops.append(('r', str(i.reg_name(o.reg))))
                    elif o.type == ARM64_OP_MEM: ops.append(('m', str(i.reg_name(o.mem.base)), o.mem.disp))
                    else: ops.append(('i', (o.imm & M64) << o.shift.value & M64))
                prog[i.address] = (i.mnemonic, i.cc, ops, i.op_str)
            self.assertEqual(len(prog) * 4, len(code))
            return prog
        def run(code, mem, header, align, size):
            prog = decode(code)
            x = {'x0': header, 'x9': 0, 'x10': align, 'x20': size, 'xzr': 0}
            nzcv = [0, 0, 0, 0]
            def sub_flags(a, b):
                r = (a - b) & M64
                nzcv[:] = [r >> 63, int(r == 0), int(a >= b), ((a ^ b) & (a ^ r)) >> 63 & 1]
            def cond(cc):   # capstone 5: EQ 1, NE 2, HS 3, LO 4, HI 9
                n, z, c, v = nzcv
                return {1: z, 2: not z, 3: c, 4: not c, 9: c and not z}[cc]
            def val(o): return x[o[1]] if o[0] == 'r' else o[1]
            def addr(o): return x[o[1]] + o[2]
            pc = CODE
            for _ in range(100000):
                if pc == CODE + len(code): return None                     # the cbz at +0x70 or fallthrough at +0xa0: no parent left, no hole
                if pc == CODE + len(code) + 0x14: return x['x13']        # the b at +0x68: the region starts at x13
                mn, cc, ops, text = prog[pc]; nxt = pc + 4
                rd = ops[0][1] if ops and ops[0][0] == 'r' else ''
                if mn == 'nop': pass
                elif mn == 'mov': x[rd] = val(ops[1])
                elif mn in ('add', 'sub', 'and', 'orr'):
                    a, b = val(ops[1]), val(ops[2])
                    x[rd] = {'add': a + b, 'sub': a - b, 'and': a & b, 'orr': a | b}[mn] & M64
                elif mn == 'neg': x[rd] = -val(ops[1]) & M64
                elif mn == 'cmp': sub_flags(x[rd], val(ops[1]))
                elif mn == 'ccmp':
                    if cond(cc): sub_flags(x[rd], val(ops[1]))
                    else: nzcv[:] = [ops[2][1] >> k & 1 for k in (3, 2, 1, 0)]
                elif mn == 'ldr': x[rd] = mem.get(addr(ops[1]), 0)
                elif mn == 'ldp': a = addr(ops[2]); x[rd], x[ops[1][1]] = mem.get(a, 0), mem.get(a + 8, 0)
                elif mn in ('cbz', 'cbnz'):
                    if (x[rd] == 0) == (mn == 'cbz'): nxt = ops[1][1]
                elif mn == 'b': nxt = ops[0][1]
                elif mn.startswith('b.'):
                    if cond(cc): nxt = ops[0][1]
                else: self.fail(f'{mn} {text}')
                x['xzr'] = 0; pc = nxt
            self.fail('the search did not end')
        def tree(regions, shape='balanced'):   # a tree of (start, size), in order; returns (memory, header address)
            mem, header = {}, 0x1000
            def build(lo, hi, parent):
                if lo >= hi: return 0
                mid = lo if shape == 'right' else hi - 1 if shape == 'left' else (lo + hi) // 2
                node = 0x100000 + mid * 0x40
                mem[node + 0x10], mem[node + 0x20], mem[node + 0x28] = parent, *regions[mid]
                mem[node], mem[node + 8] = build(lo, mid, node), build(mid + 1, hi, node)
                return node
            mem[header] = build(0, len(regions), 0)
            return mem, header
        def expect(regions, align, size, lowest):
            holes = [(a + n, b) for (a, n), (b, _) in zip(regions, regions[1:])]
            if lowest:
                fits = [s for lo, hi in holes for s in [(lo + align - 1) // align * align] if s + size <= hi]
                return fits[0] if fits else None
            fits = [s for lo, hi in reversed(holes) for s in [(lo + 0x1000 + align - 1) // align * align] if s + size + 0x1000 <= hi]
            return fits[0] if fits else None
        MB, base, end = 1 << 20, 0x8000000, 0x8000000 + (5 << 30)
        rng = random.Random(4079)
        for trial in range(300):
            regions, at = [(base, 62 * MB)], base + 62 * MB
            while at < end - 64 * MB:
                at += rng.choice((0, 0, 0x1000, 2 * MB, 64 * MB)) ; n = rng.choice((2 * MB, 2 * MB, 2 * MB - 0x1000, 4 * MB, 16 * MB, 200 * MB))
                if at + n > end - MB: break
                regions.append((at, n)); at += n
            regions.append((end, 0))
            mem, header = tree(regions)
            size = rng.choice((2 * MB, 2 * MB - 0x1000, 3 * MB, 192 * MB, 224 * MB, 6 << 30))
            align = 0x10000 if size < 2 * MB else 2 * MB
            with self.subTest(trial=trial, size=size):
                self.assertEqual(run(loop, mem, header, align, size), expect(regions, align, size, False))
                self.assertEqual(run(cut, mem, header, align, size), expect(regions, align, size, True))
        # edge topologies: 2-sentinel empty alias region, exact-fit touching the top sentinel, and left/right-skewed trees (exercises root-exit cbz and multi-step parent climbs)
        for label, regions, align, size in [
            ('two_sentinels_fit', [(base, 62 * MB), (end, 0)], 2 * MB, 2 * MB),
            ('two_sentinels_exact', [(base, 62 * MB), (end, 0)], 2 * MB, (5 << 30) - 62 * MB),
            ('two_sentinels_full', [(base, 62 * MB), (end, 0)], 2 * MB, 6 << 30),
            ('touching_regions', [(base, 62 * MB), (base + 62 * MB, 2 * MB), (base + 66 * MB, 2 * MB), (end, 0)], 2 * MB, 2 * MB),
            ('touching_top_sentinel', [(base, 62 * MB), (end - 4 * MB, 2 * MB), (end, 0)], 2 * MB, 2 * MB),
        ]:
            for shape in ('balanced', 'left', 'right'):
                mem, header = tree(regions, shape=shape)
                with self.subTest(edge=label, shape=shape):
                    self.assertEqual(run(loop, mem, header, align, size), expect(regions, align, size, False))
                    self.assertEqual(run(cut, mem, header, align, size), expect(regions, align, size, True))
        # two regions of 2 MB that touch, and a hole that holds a region exactly: only the cut search uses them
        regions = [(base, 62 * MB), (base + 62 * MB, 2 * MB), (base + 66 * MB, 2 * MB), (end, 0)]
        mem, header = tree(regions)
        self.assertEqual(run(cut, mem, header, 2 * MB, 2 * MB), base + 64 * MB)
        self.assertEqual(run(loop, mem, header, 2 * MB, 2 * MB), base + 70 * MB)
        # the locator finds the loop + +0xb4 exit once, propagates alias_only, and fails closed on duplicates, loop edits, or exit mismatches
        exit_words = list(struct.unpack('<2I', m._place_exit)) + [0x94000001]
        def place_fn(loop_bytes=loop, tail=None):
            tail = exit_words if tail is None else tail
            return [0xd503201f] * 10 + list(struct.unpack('<40I', loop_bytes)) + [0xd503201f] * 5 + tail + [0xd65f03c0]
        img = self._make_fde_image({0x400: place_fn()})
        rule = m.place()
        self.assertTrue(rule.get('alias_only'))
        alias_offs = set()
        cuts = nso_match.resolve(img, 0x2000, [rule], lambda _: None, red=False, alias_only=alias_offs)
        expected = [(0x400 + 40 + off, old, new) for off, old, new, _ in m._place_cuts]
        self.assertEqual([(c[0], c[1], c[2]) for c in cuts], expected)
        self.assertEqual(alias_offs, {o for o, _, _ in expected})
        twice = self._make_fde_image({0x400: place_fn(), 0x800: place_fn()})
        self.assertEqual(nso_match.resolve(twice, 0x2000, [rule], lambda _: None, red=False), [])
        changed = bytearray(loop); changed[0x30:0x34] = bytes.fromhex('1f2003d5')
        self.assertEqual(nso_match.resolve(self._make_fde_image({0x400: place_fn(changed)}), 0x2000, [rule], lambda _: None, red=False), [])
        self.assertEqual(nso_match.resolve(self._make_fde_image({0x400: place_fn(tail=[0xd503201f, 0xd503201f, 0x94000001])}), 0x2000, [rule], lambda _: None, red=False), [])
        self.assertEqual(nso_match.resolve(self._make_fde_image({0x400: place_fn(tail=exit_words[:2] + [0xd503201f])}), 0x2000, [rule], lambda _: None, red=False), [])

    def test_legends_za_60fps_locator(self):
        from nso_asm import ADRP, B, BL, NOP
        from nso_match import resolve

        m = MODS[REPO / 'dm/games/0100F43008C44000/patches.py']
        rule, = m.MATCH_CUTS['main']
        self.assertTrue(callable(rule.get('locate')))

        def make_img(*, fn_at=0x400, pad=0, mode_reg=20, base_reg=9, step_reg=22,
                     thresh_reg=9, mode_off=0x20, setter_off=0x140,
                     drop_threshold=False, wrong_flag_off=False, add_one_arg=False,
                     bad_getter=False, bad_setter=False, drop_overflow=False,
                     branch_mid=False, duplicate=False):
            getter_at, setter_at = 0x100, 0x140
            getter = [ADRP(0, getter_at, 0x2000), 0x91004000, 0xd65f03c0]
            if bad_getter:
                getter = [NOP, NOP, 0xd65f03c0]
            setter = [0xb9000001 | ((setter_off // 4) << 10), 0xd65f03c0]
            if bad_setter:
                setter = [0xb9000000, 0xd65f03c0]  # stores w0 instead of w1

            def build_fn(start):
                ws = [NOP] * pad
                for idx, (lo, hi) in enumerate(m._frame_thresholds):
                    if drop_threshold and idx == 3:
                        ws.extend([NOP, NOP])
                    else:
                        ws.extend([lo | thresh_reg, hi | thresh_reg])
                site_i = len(ws)
                if branch_mid:
                    ws.insert(0, B(start, start + (site_i + 3) * 4))
                    site_i += 1
                flag_off = mode_off + (2 if wrong_flag_off else 1)
                ws.append(0x39c00000 | (mode_off << 10) | (base_reg << 5) | mode_reg)   # ldrsb wM, [xB, #mode_off]
                ws.append(0x39400000 | (flag_off << 10) | (base_reg << 5) | base_reg)   # ldrb wB, [xB, #flag_off]
                ws.append(0x7100001f | (base_reg << 5))                                 # cmp wB, #0
                ws.append(0x1a880000 | (mode_reg << 5) | step_reg)                      # csel wS, wM, w8, eq
                ws.append(BL(start + len(ws) * 4, getter_at))                           # bl get_singleton
                ws.append(0xf9400000)                                                   # ldr x0, [x0]
                if add_one_arg:
                    ws.append(0x11000401 | (mode_reg << 5))                             # add w1, wM, #1 (Scarlet style)
                else:
                    ws.append(0x2a0003e1 | (mode_reg << 16))                            # mov w1, wM
                ws.append(BL(start + len(ws) * 4, setter_at))                           # bl set_present_interval
                ws.append(0x6b00001f | (mode_reg << 16) | (step_reg << 5))              # cmp wS, wM
                ws.append(0x1a80c000 | (mode_reg << 16) | (step_reg << 5) | mode_reg)   # csel wM, wS, wM, gt
                if not drop_overflow:
                    ws.extend([0xd2aa8008, 0xf2dbc868, 0xf2e83268, 0x52800080 | mode_reg])
                ws.append(0xd65f03c0)
                return ws, site_i * 4

            fn_ws, site_off = build_fn(fn_at)
            fns = {getter_at: getter, setter_at: setter, fn_at: fn_ws}
            if duplicate:
                fns[fn_at + 0x400], _ = build_fn(fn_at + 0x400)
            return self._make_fde_image(fns), fn_at + site_off

        # Positive 1: canonical Z-A registers and offsets
        img, cut_at = make_img()
        cuts = resolve(img, 0x2000, [rule], lambda _: None)
        self.assertEqual([(c[0], c[1], c[2]) for c in cuts], [(cut_at, '3481c039', 'f4031f2a')])

        # Positive 2: shifted offsets, reallocated registers (w23, x10, w24, +0x28/+0x29, setter +0x160)
        img2, cut_at2 = make_img(
            fn_at=0x600, pad=5, mode_reg=23, base_reg=10, step_reg=24,
            thresh_reg=11, mode_off=0x28, setter_off=0x160,
        )
        cuts2 = resolve(img2, 0x2000, [rule], lambda _: None)
        want_old = (0x39c00000 | (0x28 << 10) | (10 << 5) | 23).to_bytes(4, 'little').hex()
        want_new = (0x2a1f03e0 | 23).to_bytes(4, 'little').hex()
        self.assertEqual([(c[0], c[1], c[2]) for c in cuts2], [(cut_at2, want_old, want_new)])

        # Fail-closed negatives
        for label, bad_img in (
            ('drop_threshold', make_img(drop_threshold=True)[0]),
            ('wrong_flag_off', make_img(wrong_flag_off=True)[0]),
            ('add_one_arg', make_img(add_one_arg=True)[0]),
            ('bad_getter', make_img(bad_getter=True)[0]),
            ('bad_setter', make_img(bad_setter=True)[0]),
            ('drop_overflow', make_img(drop_overflow=True)[0]),
            ('caller_saved_mode', make_img(mode_reg=8)[0]),
            ('branch_mid', make_img(branch_mid=True)[0]),
            ('duplicate', make_img(duplicate=True)[0]),
        ):
            with self.subTest(bad=label):
                bad_logs = []
                self.assertEqual(resolve(bad_img, 0x2000, [rule], bad_logs.append), [])
                self.assertTrue(bad_logs and bad_logs[0].startswith('[RED]'), bad_logs)

    def test_time_stranger_rate_and_pose_locators(self):
        from nso_asm import B, BL, NOP
        from nso_match import resolve

        m = MODS[REPO / 'dm/games/010062E01FE0C000/patches.py']
        rate_rule, pose_rule = m.MATCH_CUTS['main']
        self.assertTrue(callable(rate_rule.get('locate')))
        self.assertTrue(callable(pose_rule.get('locate')))

        # ---- 1. Time Stranger 60 fps startup ----
        def make_rate_img(*, budget_reg=8, flag_reg=19, pad1=2, pad2=4,
                          drop_const=False, drop_cmp61=False, n_const30=2, clobber_w0=False):
            present_at, inner_at, outer_at = 0x100, 0x140, 0x1c0
            inner = [
                NOP if drop_const else (0x52909000 | budget_reg),       # movz wR, #0x8480
                0x72a003c0 | budget_reg,                                # movk wR, #0x1e, lsl #16 (2,000,000)
                0x1ac00c00 | (budget_reg << 5) | budget_reg,            # sdiv wR, wR, w0
                NOP if drop_cmp61 else 0x7100f41f,                      # cmp w0, #61
                0x1a9fa7e0,                                             # cset w0, lt
                0x11000400 | (budget_reg << 5) | budget_reg,            # add wR, wR, #1
                0x13017c00 | (budget_reg << 5) | budget_reg,            # asr wR, wR, #1
                0xb9000120 | budget_reg,                                # str wR, [x9]
                B(inner_at + 32, present_at),
            ]
            outer = [
                0x2a0103e0 | flag_reg,                                  # mov w<flag>, w1
                0xb9000100,                                             # str w0, [x8]
                BL(outer_at + 8, inner_at),
                0x39000100 | flag_reg,                                  # strb w<flag>, [x8]
                0xd65f03c0,
            ]
            fns = {
                present_at: [0xd65f03c0],
                inner_at: inner,
                outer_at: outer,
                # Dynamic option-handler caller (not mov w0, #30)
                0x240: [0xb9400100, 0x2a1f03e1, BL(0x248, outer_at), 0xd65f03c0],
            }
            cut_offs = []
            for idx, (at, pad) in enumerate(((0x300, pad1), (0x400, pad2), (0x500, 1))[:n_const30]):
                ws = [NOP] * pad + [0x528003c0]                         # mov w0, #30
                if clobber_w0 and idx == 0:
                    ws.append(0x52800020)                               # mov w0, #1
                ws.extend([0x2a1f03e1, BL(at + (len(ws) + 1) * 4, outer_at), 0xd65f03c0])
                fns[at] = ws
                cut_offs.append(at + pad * 4)
            return self._make_fde_image(fns), cut_offs

        r_img, r_offs = make_rate_img(budget_reg=10, flag_reg=21, pad1=3, pad2=5)
        r_cuts = resolve(r_img, 0x2000, [rate_rule], lambda _: None)
        self.assertEqual([(c[0], c[1], c[2]) for c in r_cuts], [
            (r_offs[0], 'c0038052', '80078052'),
            (r_offs[1], 'c0038052', '80078052'),
        ])
        for label, bad_img in (
            ('drop_const', make_rate_img(drop_const=True)[0]),
            ('drop_cmp61', make_rate_img(drop_cmp61=True)[0]),
            ('only_one_caller', make_rate_img(n_const30=1)[0]),
            ('three_callers', make_rate_img(n_const30=3)[0]),
            ('clobber_w0', make_rate_img(clobber_w0=True)[0]),
        ):
            with self.subTest(rate_bad=label):
                bad_logs = []
                self.assertEqual(resolve(bad_img, 0x2000, [rate_rule], bad_logs.append), [])
                self.assertTrue(bad_logs and bad_logs[0].startswith('[RED]'), bad_logs)

        # ---- 2. PoseManager lock scope ----
        plts = {
            m._sym_lock_mutex: 0x1c00,
            m._sym_unlock_mutex: 0x1c20,
            m._sym_std_lock: 0x1c40,
            m._sym_std_unlock: 0x1c60,
            m._sym_std_notify: 0x1c80,
        }

        def make_pose_img(*, use_thunks=True, mu_reg=19, extra_mid_nops=0,
                          worker_load=0xf85b83a0, drop_str=False, dup_str=False,
                          bad_restore_mismatch=False, drop_notify=False,
                          worker_load_mismatch=False, bad_cut5_target=False):
            lock_t = 0x100 if use_thunks else plts[m._sym_lock_mutex]
            unlock_t = 0x104 if use_thunks else plts[m._sym_unlock_mutex]
            str_va = 0x2200
            a0, a1 = self._adrp_add_insns(0x180, str_va, 2)
            pw_init = [a0, a1, 0xd65f03c0]

            mov_mu = 0xaa0003e0 | (mu_reg << 16)
            restores = [0xa9424ff4, 0xa94157f6, 0xa8c37bfd]
            enq_at = 0x300
            enq = [
                mov_mu, BL(enq_at + 4, lock_t),                         # hold mutex_A at entry
                # cut1 at idx 2:
                mov_mu, BL(enq_at + 12, unlock_t),                      # early unlock
                0xd343fd08,                                             # lsr x8, x8, #3
                0x7100211f,                                             # cmp w8, #8
                0x540000aa,                                             # b.ge set_state (+5 words -> idx 11)
                # cut2 at idx 7..10: early epilogue + ret
                *restores, 0xd65f03c0,
                # set_state at idx 11..14:
                0x52800028, 0x889ffe88,                                 # mov w8, #1; stlr w8, [x20]
                mov_mu, BL(enq_at + 56, lock_t),                        # cut3 at idx 13
                *([NOP] * extra_mid_nops),
            ]
            unlock_epi_i = len(enq)
            tail_restores = [NOP, *restores[1:]] if bad_restore_mismatch else restores
            enq.extend([mov_mu, *tail_restores, B(enq_at + (unlock_epi_i + 1 + len(tail_restores)) * 4, unlock_t)])

            wrk_at = 0x600
            # idx 0..1: lock_t call so WorkerRun calls both Lock and Unlock
            # idx 2..6: pending ldar+cbnz, cmp #3, b.ne unlock_mu (idx 18), stlr wzr
            # idx 7..8: cut4 (worker_load; bl unlock_t)
            # idx 9..16: std_lock, ldarb, stlrb wzr, notify_one, std_unlock
            # idx 17: cut5 (b idx 20)
            # idx 18..19: unlock_mu (worker_load; bl unlock_t)
            # idx 20: ret
            wrk = [
                mov_mu, BL(wrk_at + 4, lock_t),
                0x88dffd08, 0x35000008 | (((18 - 3) & 0x7ffff) << 5),   # ldar w8,[x8]; cbnz w8, idx 18
                0xf1000d1f, 0x54000001 | (((18 - 5) & 0x7ffff) << 5),   # cmp x8,#3; b.ne idx 18
                0x889ffe9f,                                             # stlr wzr, [x20]
                worker_load, BL(wrk_at + 32, unlock_t),                 # cut4 at idx 7
                NOP, BL(wrk_at + 40, plts[m._sym_std_lock]),
                0x08dffd09, 0x089ffd1f,                                 # ldarb w9,[x8]; stlrb wzr,[x8]
                NOP, NOP if drop_notify else BL(wrk_at + 56, plts[m._sym_std_notify]),
                NOP, BL(wrk_at + 64, plts[m._sym_std_unlock]),
                B(wrk_at + 68, wrk_at + (19 if bad_cut5_target else 20) * 4),  # cut5 at idx 17
                (0xf94003e0 if worker_load_mismatch else worker_load), BL(wrk_at + 76, unlock_t),
                0xd65f03c0,
            ]
            fns = {0x180: pw_init, enq_at: enq, wrk_at: wrk}
            if use_thunks:
                fns[0x100] = [B(0x100, plts[m._sym_lock_mutex])]
                fns[0x104] = [B(0x104, plts[m._sym_unlock_mutex])]
            out = self._make_fde_import_image(fns, plts)
            if not drop_str:
                out[str_va:str_va + len(m._pose_worker_str)] = m._pose_worker_str
            if dup_str:
                out[str_va + 0x40:str_va + 0x40 + len(m._pose_worker_str)] = m._pose_worker_str
            return out, enq_at, unlock_epi_i, wrk_at

        # Positive 1: 4-byte thunks, canonical registers
        p_img, enq_at, epi_i, wrk_at = make_pose_img()
        p_cuts = resolve(p_img, 0x2000, [pose_rule], lambda _: None)
        self.assertEqual([(c[0], c[2]) for c in p_cuts], [
            (enq_at + 8, '02000014'),
            (enq_at + 28, m._word_hex(B(28, epi_i * 4))),
            (enq_at + 52, '02000014'),
            (wrk_at + 28, '02000014'),
            (wrk_at + 68, '1f2003d5'),
        ])

        # Positive 2: direct PLT calls, reallocated mu_reg=23, shifted epilogue (+6 words), ldr x0, [sp, #0x20]
        p_img2, enq_at2, epi_i2, wrk_at2 = make_pose_img(
            use_thunks=False, mu_reg=23, extra_mid_nops=6, worker_load=0xf94013e0,
        )
        p_cuts2 = resolve(p_img2, 0x2000, [pose_rule], lambda _: None)
        self.assertEqual([(c[0], c[2]) for c in p_cuts2], [
            (enq_at2 + 8, '02000014'),
            (enq_at2 + 28, m._word_hex(B(28, epi_i2 * 4))),
            (enq_at2 + 52, '02000014'),
            (wrk_at2 + 28, '02000014'),
            (wrk_at2 + 68, '1f2003d5'),
        ])

        # Fail-closed negatives
        for label, bad_img in (
            ('drop_str', make_pose_img(drop_str=True)[0]),
            ('dup_str', make_pose_img(dup_str=True)[0]),
            ('bad_restore_mismatch', make_pose_img(bad_restore_mismatch=True)[0]),
            ('drop_notify', make_pose_img(drop_notify=True)[0]),
            ('worker_load_mismatch', make_pose_img(worker_load_mismatch=True)[0]),
            ('bad_cut5_target', make_pose_img(bad_cut5_target=True)[0]),
        ):
            with self.subTest(pose_bad=label):
                bad_logs = []
                self.assertEqual(resolve(bad_img, 0x2000, [pose_rule], bad_logs.append), [])
                self.assertTrue(bad_logs and bad_logs[0].startswith('[RED]'), bad_logs)

    def test_atelier_yumia_native_interval_locator(self):
        from nso_match import resolve

        m = MODS[REPO / 'dm/games/0100544020572000/patches.py']
        rule = next(r for r in m.MATCH_CUTS['main'] if r['name'] == m.native_interval)
        self.assertTrue(rule.get('fps_60'))
        self.assertTrue(callable(rule.get('locate')))

        def make_pair(*, ref_off=0x280, iv_off=0x284, flag_off=0x288,
                      ref_reg=8, flag_reg=8, iv_reg=9, out_reg=8,
                      swap_cmp_ldr=False, csel_ne=False, bad_ref_store=False, bad_csel=False):
            ref_fn = [
                0xb9400000 | ((ref_off // 4) << 10) | ref_reg,
                (0xb9000040 if bad_ref_store else 0xb9000020) | ref_reg,
                0xd65f03c0,
            ]
            w_ldrb = 0x39400000 | (flag_off << 10) | flag_reg
            w_cmp = 0x7100001f | (flag_reg << 5)
            w_ldr = 0xb9400000 | ((iv_off // 4) << 10) | iv_reg
            w_mid = [w_ldr, w_cmp] if swap_cmp_ldr else [w_cmp, w_ldr]
            if bad_csel:
                w_csel = 0x1a8023e0 | (iv_reg << 16) | out_reg          # cond=cs
            elif csel_ne:
                w_csel = 0x1a9f1000 | (iv_reg << 5) | out_reg           # csel wO, wI, wzr, ne
            else:
                w_csel = 0x1a8003e0 | (iv_reg << 16) | out_reg          # csel wO, wzr, wI, eq
            iv_fn = [w_ldrb, *w_mid, w_csel, 0xb9000020 | out_reg, 0xd65f03c0]
            return ref_fn, iv_fn

        def make_img(*, gap=0, duplicate=False, **kw):
            ref_fn, iv_fn = make_pair(**kw)
            fns = {0x400: ref_fn, 0x40c + gap: iv_fn}
            if duplicate:
                fns[0x600] = list(ref_fn)
                fns[0x60c] = list(iv_fn)
            return self._make_fde_image(fns)

        # Positive 1: canonical 1.0.0 (+0x288) and 1.2.1 (+0x28c)
        for flag_off in (0x288, 0x28c):
            fps_set = set()
            cuts = resolve(make_img(flag_off=flag_off), 0x2000, [rule], lambda _: None, fps_60=fps_set)
            self.assertEqual([(c[0], c[1], c[2]) for c in cuts], [
                (0x410, '1f010071098442b9', '098442b93f09007129159f1a1f010071'),
            ])
            self.assertEqual(fps_set, {0x410})

        # Positive 2: shifted offsets, reallocated regs, swapped ldr/cmp order, csel ne form
        fps_set2 = set()
        cuts2 = resolve(
            make_img(
                ref_off=0x300, iv_off=0x304, flag_off=0x314,
                ref_reg=13, flag_reg=10, iv_reg=11, out_reg=12,
                swap_cmp_ldr=True, csel_ne=True,
            ),
            0x2000, [rule], lambda _: None, fps_60=fps_set2,
        )
        want_ldr = 0xb9400000 | ((0x304 // 4) << 10) | 11
        want_cmp = 0x7100001f | (10 << 5)
        self.assertEqual([(c[0], c[1], c[2]) for c in cuts2], [(
            0x410,
            m._pack_words(want_ldr, want_cmp),
            m._pack_words(want_ldr, 0x7100081f | (11 << 5), 0x1a9f1400 | (11 << 5) | 11, want_cmp),
        )])
        self.assertEqual(fps_set2, {0x410})

        # Fail-closed negatives
        for label, bad_img in (
            ('non_adjacent', make_img(gap=4)),
            ('bad_ref_store', make_img(bad_ref_store=True)),
            ('iv_off_gap', make_img(iv_off=0x288, flag_off=0x28c)),
            ('flag_before_iv', make_img(flag_off=0x280)),
            ('flag_too_far', make_img(flag_off=0x300)),
            ('same_flag_iv_reg', make_img(flag_reg=9, iv_reg=9)),
            ('bad_csel', make_img(bad_csel=True)),
            ('duplicate', make_img(duplicate=True)),
        ):
            with self.subTest(bad=label):
                bad_logs = []
                self.assertEqual(resolve(bad_img, 0x2000, [rule], bad_logs.append), [])
                self.assertTrue(bad_logs and bad_logs[0].startswith('[RED]'), bad_logs)

    def test_atelier_yumia_va_reservation_locator(self):
        import struct
        from nso_asm import ADDI, ADRP, BL
        from nso_match import resolve

        m = MODS[REPO / 'dm/games/0100544020572000/patches.py']
        rule = next(r for r in m.MATCH_CUTS['main'] if r['name'] == m.va_reservation)
        self.assertTrue(rule.get('alias_only'))
        self.assertEqual(rule.get('calls'), '_ZN2nn2os21AllocateAddressRegionEPmm')

        def make_image(functions, sym='_ZN2nn2os21AllocateAddressRegionEPmm', plt=0x1800, slot=0x2500):
            img = bytearray(0x4000)
            struct.pack_into('<I', img, 4, 0x20)
            img[0x20:0x24] = b'MOD0'
            struct.pack_into('<i', img, 0x24, 0x2100 - 0x20)
            struct.pack_into('<ii', img, 0x30, 0x3000 - 0x20, 0x300c + len(functions) * 8 - 0x20)
            img[0x3000:0x3004] = bytes((1, 0x1b, 3, 0x3b))
            struct.pack_into('<iI', img, 0x3004, 0x3200 - 0x3004, len(functions))
            struct.pack_into('<II', img, 0x3200, 16, 0)
            img[0x3208:0x3211] = b'\x01zR\0\x04\x78\x1e\x01\x1b'
            for i, (start, words) in enumerate(sorted(functions.items())):
                struct.pack_into('<' + 'I' * len(words), img, start, *words)
                fde = 0x3240 + i * 24
                struct.pack_into('<ii', img, 0x300c + i * 8, start - 0x3000, fde - 0x3000)
                struct.pack_into('<IIiI', img, fde, 16, fde + 4 - 0x3200, start - (fde + 8), len(words) * 4)
            for i, (tag, val) in enumerate(((20, 7), (23, 0x2200), (2, 24), (6, 0x2300), (5, 0x2400), (0, 0))):
                struct.pack_into('<qQ', img, 0x2100 + i * 16, tag, val)
            struct.pack_into('<QQq', img, 0x2200, slot, (1 << 32) | 1026, 0)
            struct.pack_into('<I', img, 0x2318, 1)
            raw = b'\0' + sym.encode() + b'\0'
            img[0x2400:0x2400 + len(raw)] = raw
            lo = slot & 0xfff
            struct.pack_into('<4I', img, plt, ADRP(16, plt, slot), 0xf9400211 | (lo // 8) << 10, ADDI(16, 16, lo), 0xd61f0220)
            return img

        def fn_words(start=0x100, plt=0x1800, *, cap_reg=9, base_reg=8,
                     use_orr=False, shared_x1=False, clobber_x1=False,
                     skip_store=False, sp_store=False, extra_post=False,
                     wrong_size=False, second_call=False):
            mov60 = (0xb2600fe0 if use_orr else 0xd2c001e0)
            if wrong_size:
                mov60 = 0xd2c00100  # 32 GiB
            body = [0xd10143ff]  # sub sp, sp, #0x50
            if shared_x1:
                body.append(mov60 | 1)
                if not skip_store:
                    body.append(0xf9000000 | ((31 if sp_store else base_reg) << 5) | 1)
            else:
                body.append(mov60 | cap_reg)
                body.append(mov60 | 1)
                if not skip_store:
                    body.append(0xf9000000 | ((31 if sp_store else base_reg) << 5) | cap_reg)
            if clobber_x1:
                body.append(0xd2800001)  # mov x1, #0
            body.append(0xaa1303e0)  # mov x0, x19
            body.append(BL(start + len(body) * 4, plt))
            if second_call:
                body.append(BL(start + len(body) * 4, plt))
            if extra_post:
                body.append(0xd2c001ea)  # mov x10, #0xf00000000
            body.append(0xd65f03c0)  # ret
            return body

        # Positive 1: canonical two-register movz form (1.0.0 / 1.2.1)
        alias = set()
        cuts = resolve(make_image({0x100: fn_words()}), 0x2000, [rule], lambda _: None, alias_only=alias)
        self.assertEqual([(c[0], c[1], c[2]) for c in cuts], [
            (0x104, 'e901c0d2', 'e90f62b2'),
            (0x108, 'e101c0d2', 'e10f62b2'),
        ])
        self.assertEqual(alias, {0x104, 0x108})

        # Positive 2: reallocated register + orr immediate encoding
        alias2 = set()
        cuts2 = resolve(make_image({0x100: fn_words(cap_reg=12, base_reg=10, use_orr=True)}),
                        0x2000, [rule], lambda _: None, alias_only=alias2)
        self.assertEqual([(c[0], c[1], c[2]) for c in cuts2], [
            (0x104, 'ec0f60b2', 'ec0f62b2'),
            (0x108, 'e10f60b2', 'e10f62b2'),
        ])
        self.assertEqual(alias2, {0x104, 0x108})

        # Positive 3: compiler reuses x1 for both capacity store and AllocateAddressRegion argument
        alias3 = set()
        cuts3 = resolve(make_image({0x100: fn_words(shared_x1=True)}),
                        0x2000, [rule], lambda _: None, alias_only=alias3)
        self.assertEqual([(c[0], c[1], c[2]) for c in cuts3], [
            (0x104, 'e101c0d2', 'e10f62b2'),
        ])
        self.assertEqual(alias3, {0x104})

        # Fail-closed negatives
        for label, fns in (
            ('clobber_x1', {0x100: fn_words(clobber_x1=True)}),
            ('skip_store', {0x100: fn_words(skip_store=True)}),
            ('sp_store', {0x100: fn_words(sp_store=True)}),
            ('extra_post', {0x100: fn_words(extra_post=True)}),
            ('wrong_size', {0x100: fn_words(wrong_size=True)}),
            ('second_call', {0x100: fn_words(second_call=True)}),
            ('two_callers', {0x100: fn_words(start=0x100), 0x300: fn_words(start=0x300)}),
        ):
            with self.subTest(bad=label):
                bad_logs = []
                self.assertEqual(resolve(make_image(fns), 0x2000, [rule], bad_logs.append), [])
                self.assertTrue(bad_logs and bad_logs[0].startswith('[RED]'), bad_logs)

    def test_nba_2k26_default_frame_lock_locator(self):
        import struct
        from nso_asm import B, NOP
        from nso_match import resolve

        m = MODS[REPO / 'dm/games/0100CBF022E18000/patches.py']
        rule, = m.MATCH_CUTS['main']
        self.assertTrue(callable(rule.get('locate')))

        def make_fn(start, *, pad=0, reg_a=8, reg_b=9, base_reg=19, max_reg=9,
                    drop_ones=False, drop_pair=False, n_gt=7, drop_clamp=False,
                    ret_instead_of_tail=False):
            ws = [NOP] * pad
            ws.append(NOP if drop_ones else (0xb20003e0 | reg_a))               # mov xA, #0x100000001
            twos_off = len(ws) * 4
            ws.append(0xd2c00040 | reg_b)                                       # mov xB, #0x200000000
            ws.append(0xf9002000 | (base_reg << 5) | reg_a)                     # str xA, [xBase, #0x40]
            ws.append(0xa9007c00 | (base_reg << 5) | 31)                        # stp xzr, xzr, [xBase]
            ws.append(0xb9005000 | (base_reg << 5) | 31)                        # str wzr, [xBase, #0x50]
            ws.append(0xa9030000 | (reg_a << 10) | (base_reg << 5) | reg_a)     # stp xA, xA, [xBase, #0x30]
            ws.append(0xa9017c00 | (base_reg << 5) | 31)                        # stp xzr, xzr, [xBase, #0x10]
            if not drop_pair:
                ws.append(0xa9020000 | (reg_a << 10) | (base_reg << 5) | reg_b) # stp xB, xA, [xBase, #0x20]
            ws.append(0xf9002c00 | (base_reg << 5) | 31)                        # str xzr, [xBase, #0x58]
            for _ in range(n_gt):
                ws.append(0x1a8ac000 | (max_reg << 5) | max_reg)                # csel wM, wM, w10, gt
            if not drop_clamp:
                ws.append(0x7100041f | (max_reg << 5))                          # cmp wM, #1
                ws.append(0x1a9fc400 | (max_reg << 5) | max_reg)                # csinc wM, wM, wzr, gt
                ws.append(0x1a9f0000 | (max_reg << 5))                          # csel w0, wM, wzr, eq
            ws.append(0xd65f03c0 if ret_instead_of_tail else B(start + len(ws) * 4, 0x100))
            return ws, twos_off

        def make_img(*, fn_at=0x400, export_sym=True, bad_export_body=False, duplicate=False, **kw):
            fn_ws, twos_off = make_fn(fn_at, **kw)
            fns = {0x100: [0xd65f03c0], fn_at: [NOP, 0xd65f03c0] if bad_export_body else fn_ws}
            if duplicate:
                fns[0x800], _ = make_fn(0x800, **kw)
            out = self._make_fde_image(fns)
            if export_sym:
                out.extend(bytes(0x2000))
                struct.pack_into('<i', out, 0x24, 0x4000 - 0x20)                # MOD0->DT_DYNAMIC at 0x4000
                symtab, strtab = 0x4200, 0x4400
                raw = m._init_symbol.encode('ascii') + b'\0'
                out[strtab + 1:strtab + 1 + len(raw)] = raw
                struct.pack_into('<IBBHQQ', out, symtab + 24, 1, 0x12, 0, 2, fn_at, len(fns[fn_at]) * 4)
                dyn = [(5, strtab), (6, symtab), (11, 24), (0, 0)]
                for i, (t, v) in enumerate(dyn):
                    struct.pack_into('<qQ', out, 0x4000 + i * 16, t, v)
            return out, fn_at + twos_off

        # Positive 1: exported symbol, canonical registers
        img, cut_at = make_img(export_sym=True)
        cuts = resolve(img, 0x2000, [rule], lambda _: None)
        self.assertEqual([(c[0], c[1], c[2]) for c in cuts], [(cut_at, '4900c0d2', '2900c0d2')])

        # Positive 2: stripped binary fallback, shifted offset, reallocated registers
        img2, cut_at2 = make_img(
            fn_at=0x600, pad=3, reg_a=10, reg_b=11, base_reg=20, max_reg=12, export_sym=False,
        )
        cuts2 = resolve(img2, 0x2000, [rule], lambda _: None)
        self.assertEqual([(c[0], c[1], c[2]) for c in cuts2], [(cut_at2, '4b00c0d2', '2b00c0d2')])

        # Fail-closed negatives
        for label, bad_img in (
            ('drop_ones', make_img(export_sym=False, drop_ones=True)[0]),
            ('drop_pair', make_img(export_sym=False, drop_pair=True)[0]),
            ('too_few_gt', make_img(export_sym=False, n_gt=3)[0]),
            ('drop_clamp', make_img(export_sym=False, drop_clamp=True)[0]),
            ('no_tail_branch', make_img(export_sym=False, ret_instead_of_tail=True)[0]),
            ('bad_export_body', make_img(export_sym=True, bad_export_body=True, duplicate=True)[0]),
            ('duplicate_stripped', make_img(export_sym=False, duplicate=True)[0]),
        ):
            with self.subTest(bad=label):
                bad_logs = []
                self.assertEqual(resolve(bad_img, 0x2000, [rule], bad_logs.append), [])
                self.assertTrue(bad_logs and bad_logs[0].startswith('[RED]'), bad_logs)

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


class LunarControlBufferTest(unittest.TestCase):
    def _build_image(self, *, cur1_off=0x100, cur2_off=0x280, same_cur=False, extra_ref=False, bad_alloc=False):
        import struct
        from types import SimpleNamespace
        m = runpy.run_path(str(REPO / 'dm/tools/engine_patches.py'))
        locate = m['_locate_lunar_control_buffer']
        img = bytearray(0x4000)
        page = 0x3000
        rec_fn, init_fn, alloc_fn, malloc_fn = 0x200, 0x600, 0x700, 0x900
        text_end = 0x1000

        def adrp_x8(pc, tgt):
            imm = ((tgt & ~0xfff) - (pc & ~0xfff)) >> 12
            return 0x90000008 | ((imm & 3) << 29) | (((imm >> 2) & 0x7ffff) << 5)

        def ldr_x(rt, rn, off):
            return 0xf9400000 | ((off // 8) << 10) | (rn << 5) | rt

        def bl(pc, tgt):
            return 0x94000000 | (((tgt - pc) // 4) & 0x3ffffff)

        if same_cur:
            cur2_off = cur1_off

        # Recording function (>= 0x180 bytes): two sequential control-memory reservations
        rec = [0xd503201f] * 0x60
        b1 = 8
        rec[b1:b1 + 17] = [
            0x52a00203,  # mov w3, #0x100000
            *[0xd503201f] * 6,
            adrp_x8(rec_fn + (b1 + 7) * 4, page),
            0xcb0003ea,  # neg x10, x0
            ldr_x(8, 8, cur1_off),
            0x52808002,  # mov w2, #0x400
            0xf9400109,  # ldr x9, [x8]
            0x8b090009,  # add x9, x0, x9
            0xaa1403e0,  # mov x0, x20
            0xd1000529,  # sub x9, x9, #1
            0x8a0a0121,  # and x1, x9, x10
            0xf9000101,  # str x1, [x8]
        ]
        b2 = 30
        rec[b2:b2 + 12] = [
            0x52a00203,
            *[0xd503201f] * 6,
            adrp_x8(rec_fn + (b2 + 7) * 4, page),
            0xcb0003ea,
            ldr_x(8, 8, cur2_off),
            0x52808002,
            0xd503201f,
        ]
        struct.pack_into(f'<{len(rec)}I', img, rec_fn, *rec)

        # Initializer: loads cur2 and writes NULL
        init = [adrp_x8(init_fn, page), ldr_x(8, 8, cur2_off), 0xf900011f, 0xd65f03c0]  # str xzr, [x8]; ret
        struct.pack_into(f'<{len(init)}I', img, init_fn, *init)

        # 1 MiB allocator: allocates 0x100000 bytes (or bad size), stores x0 into cur2
        alloc = [
            0x52a00400 if bad_alloc else 0x52a00200,  # mov w0, #0x100000 (or #0x200000)
            bl(alloc_fn + 4, malloc_fn),
            adrp_x8(alloc_fn + 8, page),
            ldr_x(8, 8, cur2_off),
            0xf9000100,  # str x0, [x8]
            0xd65f03c0,
        ]
        struct.pack_into(f'<{len(alloc)}I', img, alloc_fn, *alloc)

        funcs = {rec_fn: rec_fn + len(rec) * 4, init_fn: init_fn + 0x20, alloc_fn: alloc_fn + 0x20}
        if extra_ref:
            ext_fn = 0x800
            struct.pack_into('<3I', img, ext_fn, adrp_x8(ext_fn, page), ldr_x(8, 8, cur2_off), 0xd65f03c0)
            funcs[ext_fn] = ext_fn + 0x10

        mod = SimpleNamespace(image=bytes(img), text_end=text_end, functions=funcs)
        return locate, mod, rec_fn, rec_fn + (b1 + 9) * 4, rec_fn + (b1 + 16) * 4

    def test_finds_shifted_lunar_cursor_and_fails_closed(self):
        locate, mod, rec_fn, ldr_off, str_off = self._build_image(cur1_off=0x120, cur2_off=0x300)
        start, cuts = locate(mod)
        self.assertEqual(start, rec_fn)
        self.assertEqual(len(cuts), 2)
        self.assertEqual(cuts[0][0], ldr_off - rec_fn)
        self.assertEqual(cuts[1][0], str_off - rec_fn)
        self.assertEqual(cuts[1][2], '21001091')

        from nso_match import MatchError
        for kw in ({'same_cur': True}, {'extra_ref': True}, {'bad_alloc': True}):
            locate_bad, mod_bad, _, _, _ = self._build_image(**kw)
            with self.assertRaises(MatchError):
                locate_bad(mod_bad)


def _synth_module(*, funcs, code_writes=(), ro_writes=(), imports=(), relas=(), text_end=0x2000, img_size=0x6000):
    """Build a minimal synthetic Module with MOD0, DT_JMPREL PLT imports, DT_RELA, code, and rodata."""
    import struct
    img = bytearray(img_size)
    # MOD0 at 0x10 pointing to DT_DYNAMIC at text_end + 0x100
    dyn = text_end + 0x100
    struct.pack_into('<I', img, 4, 0x10)
    img[0x10:0x14] = b'MOD0'
    struct.pack_into('<i', img, 0x14, dyn - 0x10)
    strtab, symtab, jmprel, rela_base, got_base = (
        text_end + 0x200, text_end + 0x600, text_end + 0xa00, text_end + 0xd00, text_end + 0x1000
    )
    for off, words in code_writes:
        struct.pack_into(f'<{len(words)}I', img, off, *words)
    for off, data in ro_writes:
        img[off:off + len(data)] = data
    dyn_entries = []
    if imports:
        dyn_entries.extend([(5, strtab), (6, symtab), (23, jmprel), (2, 24 * len(imports)), (20, 7)])
        s_pos = strtab + 1
        for idx, (plt_pc, sym_name) in enumerate(imports, 1):
            raw = sym_name.encode('ascii') + b'\0'
            img[s_pos:s_pos + len(raw)] = raw
            struct.pack_into('<I', img, symtab + idx * 24, s_pos - strtab)
            s_pos += len(raw)
            got = got_base + idx * 8
            struct.pack_into('<QQq', img, jmprel + (idx - 1) * 24, got, (idx << 32) | 1026, 0)
            imm = ((got & ~0xfff) - (plt_pc & ~0xfff)) >> 12
            lo = (got & 0xfff) // 8
            struct.pack_into('<4I', img, plt_pc,
                             0x90000010 | ((imm & 3) << 29) | (((imm >> 2) & 0x7ffff) << 5),
                             0xf9400211 | (lo << 10),
                             0x91000210 | ((lo * 8) << 10),
                             0xd61f0220)
    if relas:
        dyn_entries.extend([(7, rela_base), (8, 24 * len(relas))])
        for idx, (slot, target) in enumerate(relas):
            struct.pack_into('<QQq', img, rela_base + idx * 24, slot, 1027, target)
    if dyn_entries:
        dyn_entries.append((0, 0))
        for i, (t, v) in enumerate(dyn_entries):
            struct.pack_into('<qQ', img, dyn + i * 16, t, v)
    from nso_match import Image
    mod = Image.__new__(Image)
    mod.image, mod.text_end, mod.functions = bytes(img), text_end, dict(funcs)
    mod.imports, mod.bodies, mod.fingerprints = None, {}, {}
    return mod


def _adrp_enc(reg, pc, tgt):
    imm = ((tgt & ~0xfff) - (pc & ~0xfff)) >> 12
    return 0x90000000 | ((imm & 3) << 29) | (((imm >> 2) & 0x7ffff) << 5) | reg


def _add_imm_enc(rd, rn, imm):
    return 0x91000000 | ((imm & 0xfff) << 10) | (rn << 5) | rd


def _branch_enc(op, pc, tgt):
    return op | (((tgt - pc) // 4) & 0x3ffffff)


class Batch2StructuralLocatorTests(unittest.TestCase):
    def test_peace_walker_render_thread_sync_locator(self):
        from nso_match import MatchError
        m = runpy.run_path(str(REPO / 'dm/tools/engine_patches.py'))
        locate = m['_locate_peace_walker_render_thread_sync']
        sig_plt, wait_plt, clr_plt = 0x100, 0x120, 0x140
        sig_thk, wait_thk, clr_thk = 0x160, 0x164, 0x168
        sig_w, clr_w, wait_w = 0x200, 0x210, 0x220
        kick_fn, wait_fn, render_fn = 0x400, 0x600, 0x700
        do_r, kick_o, done_o, slot_b = 0x460, 0x480, 0x490, 0x190

        def build(bad_done=False):
            d_o = done_o + 4 if bad_done else done_o
            cw = [
                (sig_thk, [_branch_enc(0x14000000, sig_thk, sig_plt)]),
                (wait_thk, [_branch_enc(0x14000000, wait_thk, wait_plt)]),
                (clr_thk, [_branch_enc(0x14000000, clr_thk, clr_plt)]),
                (sig_w, [0xf9400000, _branch_enc(0x14000000, sig_w + 4, sig_thk)]),
                (clr_w, [0xf9400000, _branch_enc(0x14000000, clr_w + 4, clr_thk)]),
                (wait_w, [0xf9400000, _branch_enc(0x94000000, wait_w + 4, wait_thk), 0x52800020, 0xd65f03c0]),
                (wait_fn, [0xa9be7bfd, 0xa9014ff4, 0x910003fd, 0x52800909, 0x9ba90114]),
                (wait_fn + 0x48, [_add_imm_enc(19, 19, d_o), 0x2a1f03e1, 0xaa1303e0,
                                  _branch_enc(0x94000000, wait_fn + 0x54, wait_w),
                                  0xaa1303e0, 0xa9414ff4, 0xa8c27bfd, _branch_enc(0x14000000, wait_fn + 0x64, clr_w)]),
                (render_fn + 0x10, [_add_imm_enc(20, 0, kick_o),
                                    _branch_enc(0x94000000, render_fn + 0x14, wait_w),
                                    _branch_enc(0x94000000, render_fn + 0x18, clr_w),
                                    _add_imm_enc(21, 19, d_o),
                                    _branch_enc(0x94000000, render_fn + 0x20, sig_w),
                                    0x39400268 | (do_r << 10), 0x7100011f]),
                (kick_fn, [0xa9bc7bfd, 0xa9015ff8, 0xa90257f6, 0xa9034ff4, 0x910003fd, 0xaa0003f3,
                           0x39000001 | (do_r << 10), _add_imm_enc(0, 0, kick_o),
                           _branch_enc(0x94000000, kick_fn + 0x20, sig_w),
                           0xb9400268 | ((do_r - 8) << 10), 0xaa1303e0, 0x92400114,
                           _add_imm_enc(23, 19, slot_b)]),
                (kick_fn + 0x180, [0xa9434ff4, 0xa94257f6, 0xa9415ff8, 0xa8c47bfd, 0x14000001]),
            ]
            funcs = {sig_thk: sig_thk + 4, wait_thk: wait_thk + 4, clr_thk: clr_thk + 4,
                     sig_w: sig_w + 8, clr_w: clr_w + 8, wait_w: wait_w + 0x10,
                     wait_fn: wait_fn + 0x68, render_fn: render_fn + 0xa0, kick_fn: kick_fn + 0x194}
            imps = [(sig_plt, '_ZN2nn2os11SignalEventEPNS0_9EventTypeE'),
                    (wait_plt, '_ZN2nn2os9WaitEventEPNS0_9EventTypeE'),
                    (clr_plt, '_ZN2nn2os10ClearEventEPNS0_9EventTypeE')]
            return _synth_module(funcs=funcs, code_writes=cw, imports=imps)

        base, fnd, oth = locate(build())
        self.assertEqual((base, fnd), (kick_fn, {'do_render_off': do_r, 'done_off': done_o, 'x23_kick_off': 0x2f0,
                                                 'end_off': 0x180, 'wait_epilogue_off': 0x58}))
        self.assertEqual(oth['wait_render'], wait_fn)
        with self.assertRaises(MatchError):
            locate(build(bad_done=True))

    def test_saber_visibility_barrier_locator(self):
        from nso_match import MatchError
        m = runpy.run_path(str(REPO / 'dm/tools/engine_patches.py'))
        locate = m['_locate_saber_visibility_barrier']
        vis, direct, indirect, bar1, bar2 = 0x200, 0x900, 0x980, 0xa00, 0xc00

        def build(extra_bar_got=False):
            clear = vis + 0x200
            cw = [
                (clear - 12, [0x321f07e0, 0x2a1803e1, 0x320003e2, _branch_enc(0x94000000, clear, direct)]),
                (clear + 0x40, [0x2a1f03e0, 0x2a1803e1, 0x2a1503e2]),
                (clear + 0x98, [0xf9455a81, 0x321f03e0, _branch_enc(0x94000000, clear + 0xa0, indirect),
                                0x320007e0, 0x2a1803e1, 0x320003e2, 0xd503201f, 0xf9400320 | ((0xa10 // 8) << 10)]),
                (bar1 + 0x50, [0xf954f268, _adrp_enc(9, bar1 + 0x54, 0x3000), 0x321d03e1,
                               0xf9400129 | ((0x40 // 8) << 10), 0x91028100, 0xd63f0120]),
            ]
            if extra_bar_got:
                cw.append((bar2 + 0x10, [0xf954f268, _adrp_enc(9, bar2 + 0x14, 0x3000), 0x321d03e1,
                                         0xf9400129 | ((0x80 // 8) << 10), 0x91028100, 0xd63f0120]))
            funcs = {vis: vis + 0x320, direct: direct + 0x40, indirect: indirect + 0x40,
                     bar1: bar1 + 0x80, bar2: bar2 + 0x40}
            return _synth_module(funcs=funcs, code_writes=cw)

        start, fnd, oth = locate(build())
        self.assertEqual((start, fnd), (vis, {'clear_off': 0x200, 'pass0_off': 0x240, 'test_off': 0x2a0,
                                              'renderer_off': 0xa10, 'barrier_off': 0x50}))
        self.assertEqual(oth, {'direct': direct, 'indirect': indirect, 'barrier': bar1})
        with self.assertRaises(MatchError):
            locate(build(extra_bar_got=True))

    def test_ssbu_nu_allocator_locator(self):
        from nso_match import MatchError
        m = runpy.run_path(str(REPO / 'dm/games/01006A800016E000/patches.py'))
        locate = m['_locate_nu_allocator_region']
        aar_plt, amp_plt = 0x100, 0x120
        init, f2, f3, f4 = 0x300, 0x500, 0x600, 0x700

        def build(reg_mismatch=False, missing_companion=False):
            r_top_hi = 13 if reg_mismatch else 9
            cw = [
                (init + 0x10, [0xb26113e1, _branch_enc(0x94000000, init + 0x14, aar_plt),
                               0xb27c7fe9, 0xd2afe40c, 0xf2afe400 | r_top_hi, 0xf2c001ec,
                               0xb26113e9, _branch_enc(0x94000000, init + 0x2c, amp_plt),
                               0x528fe401, 0x72a001e1]),
                (f2 + 0x10, [0xb26113e9, _branch_enc(0x94000000, f2 + 0x14, amp_plt)]),
                (f3 + 0x10, [0xb26113e8, _branch_enc(0x94000000, f3 + 0x14, amp_plt)]),
            ]
            funcs = {init: init + 0x60, f2: f2 + 0x40, f3: f3 + 0x40}
            if not missing_companion:
                cw.append((f4 + 0x10, [0xb26113ea, _branch_enc(0x94000000, f4 + 0x14, amp_plt)]))
                funcs[f4] = f4 + 0x40
            imps = [(aar_plt, '_ZN2nn2os21AllocateAddressRegionEPmm'),
                    (amp_plt, '_ZN2nn2os19AllocateMemoryPagesEmm')]
            return _synth_module(funcs=funcs, code_writes=cw, imports=imps)

        entries = locate(build())
        self.assertEqual([s for s, _ in entries], [init, f2, f3, f4])
        self.assertEqual(sum(len(cs) for _, cs in entries), 11)
        for kw in ({'reg_mismatch': True}, {'missing_companion': True}):
            with self.assertRaises(MatchError):
                locate(build(**kw))

    def test_storm_connections_locator(self):
        import struct
        from nso_match import MatchError
        m = runpy.run_path(str(REPO / 'dm/games/0100D2D0190A4000/patches.py'))
        locate = m['_locate_storm_connections_60fps']
        enter, su, startup, wrap, setter, logo = 0x200, 0x280, 0x400, 0x500, 0x540, 0x600

        def build(dup_logo=False):
            cw = [
                (enter, [0xf81e0ffe, _adrp_enc(1, enter + 4, 0x2400), _add_imm_enc(1, 1, 0x400)]),
                (su + 0x14, [_branch_enc(0x94000000, su + 0x14, 0x100), 0x910003e0,
                             _branch_enc(0x94000000, su + 0x1c, 0x100),
                             0xa9454ff4, 0xf94023fe, 0x910183ff, 0xd65f03c0]),
                (startup + 0x14, [0x52800020, 0xaa0103f4, _adrp_enc(1, startup + 0x1c, 0x2480),
                                  _add_imm_enc(1, 1, 0x480), _adrp_enc(23, startup + 0x24, 0x3000),
                                  0xb9400e81, _branch_enc(0x94000000, startup + 0x2c, wrap)]),
                (wrap, [0x12001c21, _branch_enc(0x14000000, wrap + 4, setter)]),
                (setter, [0x7100f03f, 0x39280801, 0xd65f03c0]),
                (logo + 0x10, [0x3d680941, 0x7e21d821, 0x1e211800, 0x1e38000a]),
                (logo + 0x2c, [0x6b09015f]),
                (logo + 0x60, [0x6b09011f]),
            ]
            if dup_logo:
                cw.append((logo + 0x80, [0x3d680941, 0x7e21d821, 0x1e211800, 0x1e38000a]))
            ro = [(0x2400, b'ccSceneBattleStageSelect.cpp\0'), (0x2480, b'ccFramework.cpp\0'),
                  (0x2800, struct.pack('<4Q', enter, 0, 0, su))]
            funcs = {enter: enter + 0x20, su: su + 0x40, startup: startup + 0x60,
                     wrap: wrap + 8, setter: setter + 0x10, logo: logo + 0xc0}
            return _synth_module(funcs=funcs, code_writes=cw, ro_writes=ro)

        start, fnd, oth = locate(build())
        self.assertEqual((start, fnd), (enter, {'startup_fps_off': 0x28, 'app_off': 0x24,
                                                'logo_clock': 0x1c, 'transition_off': 0x18}))
        self.assertEqual(oth, {'startup': startup, 'boot logo': logo, 'stage update': su, 'rate setter': setter})
        with self.assertRaises(MatchError):
            locate(build(dup_logo=True))

    def test_romance_xiv_locator(self):
        import struct
        from nso_match import MatchError
        m = runpy.run_path(str(REPO / 'dm/games/0100ED7012DB2000/patches.py'))
        locate = m['_locate_romance_xiv_60fps']
        boost_plt, startup, disp, clk, cur = 0x100, 0x200, 0x400, 0x600, 0x700

        def build(bad_clk=False):
            lit_1_30 = struct.pack('<f', 1.0 / 60.0 if bad_clk else 1.0 / 30.0)
            lit_55k = struct.pack('<f', 55000.0)
            cw = [
                (startup + 8, [_branch_enc(0x94000000, startup + 8, boost_plt), 0xb900091f]),
                (disp + 0x20, [0xd28000a9, 0xd280f008, 0xf2c00049, 0xf2c08708]),
                (clk, [_adrp_enc(8, clk, 0x2400), 0xbd40a000, 0xbd400101 | ((0x400 // 4) << 10),
                       0x1e212800, 0xbd00a000, 0xd65f03c0]),
                (cur + 0x10, [0x1e20182a, 0xfd404a60, _adrp_enc(8, cur + 0x18, 0x2400),
                              0xbd400101 | ((0x404 // 4) << 10)]),
            ]
            ro = [(0x2400, lit_1_30 + lit_55k)]
            funcs = {startup: startup + 0x30, disp: disp + 0x40, clk: clk + 0x18, cur: cur + 0x30}
            return _synth_module(funcs=funcs, code_writes=cw, ro_writes=ro,
                                 imports=[(boost_plt, '_ZN2nn2oe15SetCpuBoostModeENS0_12CpuBoostModeE')])

        start, fnd, oth = locate(build())
        self.assertEqual((start, fnd), (startup, {'mode_off': 0xc, 'interval_off': 0x28, 'cursor_off': 0x18}))
        self.assertEqual(oth, {'display setup': disp, 'fixed-step clock': clk, 'map cursor': cur})
        with self.assertRaises(MatchError):
            locate(build(bad_clk=True))

    def test_strikers_60hz_locator(self):
        from nso_match import MatchError
        m = runpy.run_path(str(REPO / 'dm/games/0100801011C3E000/patches.py'))
        locate = m['_locate_strikers_60hz']
        ss_plt, ktgl = 0x100, 0xd00
        g_half, g_rate, g_step, g_float = 0x2100, 0x2200, 0x2204, 0x2300

        def writer_seq(pc, reg=9):
            return [
                _adrp_enc(8, pc, g_half), 0x320003e0 | reg, 0x39000100 | ((g_half & 0xfff) << 10) | reg,
                _adrp_enc(8, pc + 12, g_rate), 0x321f0fe0 | reg, 0xb9000100 | (((g_rate & 0xfff) // 4) << 10) | reg,
                0x321f03e0 | reg, 0xb9000100 | (((g_step & 0xfff) // 4) << 10) | reg,
                _adrp_enc(8, pc + 32, g_float), 0x52a83e00 | reg, 0xb9000100 | (((g_float & 0xfff) // 4) << 10) | reg,
            ]

        def build(missing_ktgl=False):
            cw = [(ss_plt - ss_plt + 0x200, [_branch_enc(0x94000000, 0x200, ss_plt)] + writer_seq(0x204, 10))]
            funcs = {0x200: 0x260}
            for i in range(5):
                fn = 0x300 + i * 0x100
                cw.append((fn, writer_seq(fn, 9 + (i % 3))))
                funcs[fn] = fn + 0x50
            if not missing_ktgl:
                cw.append((ktgl, [0xd28000a8, 0xf2c00048, 0xb26003e8]))
                funcs[ktgl] = ktgl + 0x20
            return _synth_module(funcs=funcs, code_writes=cw,
                                 imports=[(ss_plt, '_ZN2nn2oe16EnableScreenShotEv')])

        entries = locate(build())
        self.assertEqual(len(entries), 7)
        self.assertEqual(sum(len(cs) for _, cs in entries), 25)
        with self.assertRaises(MatchError):
            locate(build(missing_ktgl=True))

    def test_vc4_fenrir_locator(self):
        from nso_match import MatchError
        m = runpy.run_path(str(REPO / 'dm/games/01005C600AC68000/patches.py'))
        locate = m['_locate_fenrir_frame_step']
        main_fn, set_int, set_step, store_fn = 0x200, 0x400, 0x500, 0x600
        g_mult, g_base, g_scaled = 0x2100, 0x2108, 0x2200

        def ldr_got(pc_a, pc_l, rt, got):
            return [_adrp_enc(rt, pc_a, got), 0xf9400000 | (((got & 0xfff) // 8) << 10) | (rt << 5) | rt]

        def build(missing_main=False):
            cw = [
                (store_fn + 0x18, [_adrp_enc(8, store_fn + 0x18, 0x2400), 0xd503201f,
                                   _add_imm_enc(8, 8, 0x400), 0xb9003513, 0xbd003900]),
                (set_int + 0x10, [_branch_enc(0x94000000, set_int + 0x10, store_fn), 0x1e230260]),
                (set_int + 0x18, [ldr_got(set_int + 0x18, set_int + 0x1c, 8, g_mult)[0],
                                  ldr_got(set_int + 0x18, set_int + 0x1c, 8, g_mult)[1],
                                  ldr_got(set_int + 0x20, set_int + 0x24, 9, g_base)[0],
                                  ldr_got(set_int + 0x20, set_int + 0x24, 9, g_base)[1]]),
                (set_int + 0x2c, ldr_got(set_int + 0x2c, set_int + 0x30, 8, g_scaled)),
                (set_step, [_adrp_enc(8, set_step, g_base), _adrp_enc(9, set_step + 4, g_mult),
                            0xf9400000 | (((g_base & 0xfff) // 8) << 10) | (8 << 5) | 8,
                            0xf9400000 | (((g_mult & 0xfff) // 8) << 10) | (9 << 5) | 9]),
                (set_step + 0x18, ldr_got(set_step + 0x18, set_step + 0x1c, 8, g_scaled) + [0x1e200820, 0xbd000100]),
            ]
            if not missing_main:
                cw.append((main_fn + 0x20, [0x7100029f, 0x1a9f1682]))
                cw.append((main_fn + 0x60, [0xd65f03c0]))
            funcs = {main_fn: main_fn + 0x64, set_int: set_int + 0x50,
                     set_step: set_step + 0x2c, store_fn: store_fn + 0x34}
            return _synth_module(funcs=funcs, code_writes=cw)

        base, fnd, oth = locate(build())
        self.assertEqual((base, fnd), (main_fn, {'end_off': 0x60}))
        self.assertEqual(oth, {'interval setter': set_int, 'step setter': set_step, 'interval storage': store_fn})
        with self.assertRaises(MatchError):
            locate(build(missing_main=True))

    def test_fefw_physics_timing_locators_and_stub(self):
        import nso_asm
        from nso_match import MatchError
        m = runpy.run_path(str(REPO / 'dm/games/04007EF01F8AE000/patches.py'))
        locate_cloth = m['_locate_cloth_solver']
        patch_cloth = m['_patch_cloth_solver']
        locate_physx = m['_locate_physx_dispatchers']

        lam, upd, slv, px_a, px_b = 0x200, 0x300, 0x400, 0x800, 0x900
        time_mgr, rtti_off, ti_off, vt_off = 0x5200, 0x3400, 0x4000, 0x4100
        r_slot = 0x90

        def ldr_x(rt, rn, off):
            return 0xf9400000 | ((off // 8) << 10) | (rn << 5) | rt

        def build(missing_rtti=False, bad_damp=False, branch_to_damp=False, drop_px_b=False):
            cw = [
                (lam + 0x08, [_adrp_enc(9, lam + 0x08, time_mgr),
                              ldr_x(9, 9, time_mgr & 0xfff),
                              0xbd409d20,  # ldr s0, [x9, #0x9c]
                              _branch_enc(0x14000000, lam + 0x14, upd)]),
                (upd + 0x10, [0x1e200900, _branch_enc(0x94000000, upd + 0x14, slv)]),
                (slv + 0x04, [0x1e2e100e, 0x1e2e2000, 0x1e20cdc3, 0x3d8003e3 | ((r_slot // 16) << 10)]),
                (slv + 0x40, [0x52911128, 0x72b79108, 0xd503201f, 0xd503201f,
                              0x1e2239c0 if bad_damp else 0x1e2239c2,
                              0x4e23d403, 0x4e24d400, 0x1e270104, 0x1e240821, 0x6f00e404]),
                (slv + 0x80, [0x4e20d442, 0x3dc01300, 0x3dc003e1 | ((r_slot // 16) << 10),
                              0x4f819041, 0x4e21d400]),
                (slv + 0xb0, [0x1e2539c2, 0x4f859081, 0x4f829000]),
                # Async PhysX dispatcher (w9/x9)
                (px_a + 0x08, [0x52911129, 0x72a7a109, 0x1e270121,
                               _adrp_enc(9, px_a + 0x14, time_mgr), ldr_x(9, 9, time_mgr & 0xfff),
                               0x1e210800, 0xbd409d21, 0x1e210808]),
            ]
            if branch_to_damp:
                cw.append((slv + 0x20, [_branch_enc(0x14000000, slv + 0x20, slv + 0x50)]))
            if not drop_px_b:
                # Sync PhysX dispatcher (w8/x8)
                cw.append((px_b + 0x08, [0x52911128, 0xbd403800, 0x72a7a108, 0x1e270101,
                                         _adrp_enc(8, px_b + 0x18, time_mgr), ldr_x(8, 8, time_mgr & 0xfff),
                                         0x1e210800, 0xbd409d01, 0x1e210800]))
            ro = [] if missing_rtti else [(rtti_off, m['_cloth_lambda_rtti'])]
            relas = [(ti_off + 8, rtti_off + 1), (vt_off + 8, ti_off), (vt_off + 0x40, lam)]
            funcs = {lam: lam + 0x20, upd: upd + 0x24, slv: slv + 0xd0, px_a: px_a + 0x40, px_b: px_b + 0x40}
            return _synth_module(funcs=funcs, code_writes=cw, ro_writes=ro, relas=relas)

        start, fnd, oth = locate_cloth(build())
        self.assertEqual(start, lam)
        self.assertEqual(oth, {'cloth solver': slv})
        self.assertEqual(fnd, {
            'lambda_delta': 0x10, 'lambda_reg': 9, 'lambda_orig': '209d40bd', 'r_slot': r_slot,
            'damp_delta': 0x50, 'grav_delta': 0x60, 'wind_delta': 0x80,
            'inertia_delta': 0x8c, 'stiff_delta': 0xb0,
        })

        # Verify stub code generation (specifically fmsub 0x1f06b842, never fnmsub 0x1f26b842)
        patch_base = 0x10000
        emitted, sites, puts = [], [], []
        ctx = types.SimpleNamespace(
            base=start, others=oth, found=fnd,
            here=lambda: patch_base + 4 * len(emitted),
            emit=lambda w: emitted.append(w & 0xffffffff),
            site=lambda off, orig: sites.append((off, orig)),
            put=lambda off, words, why: puts.append((off, list(words), why)),
        )
        patch_cloth(ctx)
        self.assertEqual(len(puts), 6)
        self.assertIn(0x1f06b842, emitted)       # fmsub s2, s2, s6, s14 (1.0 - d * r)
        self.assertNotIn(0x1f26b842, emitted)    # fnmsub would negate Verlet velocity
        self.assertIn(0xbd40a120, emitted)       # ldr s0, [x9, #0xa0] (Clock3.step)
        self.assertEqual(puts[4][1], [0x4ea21c41])  # mov v1.16b, v2.16b
        self.assertEqual(puts[0][1], [nso_asm.B(lam + 0x10, patch_base)])

        # Verify PhysX structural cuts
        px_cuts = locate_physx(build())
        self.assertEqual([fn for fn, _ in px_cuts], [px_a, px_b])
        self.assertEqual(px_cuts[0][1][0][:3], (0x0c, '09a1a772', '0991a772'))
        self.assertEqual(px_cuts[0][1][1][:3], (0x20, '219d40bd', '21a140bd'))
        self.assertEqual(px_cuts[1][1][0][:3], (0x10, '08a1a772', '0891a772'))
        self.assertEqual(px_cuts[1][1][1][:3], (0x24, '019d40bd', '01a140bd'))

        # Verify fail-closed rejections
        with self.assertRaises(MatchError):
            locate_cloth(build(missing_rtti=True))
        with self.assertRaises(MatchError):
            locate_cloth(build(bad_damp=True))
        with self.assertRaises(MatchError):
            locate_cloth(build(branch_to_damp=True))
        with self.assertRaises(MatchError):
            locate_physx(build(drop_px_b=True))

    def test_mkw_frame_interval_locator(self):
        from capstone import CS_ARCH_ARM64, CS_MODE_ARM, Cs
        from nso_match import MatchError
        m = MODS[REPO / 'dm/games/0400C3F00006E000/patches.py']
        locate = m._locate_mkw_frame_interval
        hdr_plt = 0x100
        fn, other = 0x300, 0x900

        def b19(op, pc, tgt):
            return op | ((((tgt - pc) // 4) & 0x7ffff) << 5)

        def build(at=0x80, interval_delta=0x9c, clobber_x16=False, branch_to_next=False, dup_caller=False):
            site, interval, fixed = fn + at, fn + at + interval_delta, fn + 0x160
            cw = [
                (fn, [0xd503201f] * (0x1a0 // 4 - 1) + [0xd65f03c0]),
                (other, [0xd503201f] * (0x100 // 4 - 1) + [0xd65f03c0]),
                (fn, [_branch_enc(0x94000000, fn, hdr_plt)]),
                (site, [0xb9421268, b19(0x35000008, site + 4, fixed)]),
                (interval - 4, [0x52800028, 0xb9021668]),
                (fixed, [0x51000509, 0x7100093f, b19(0x54000003, fixed + 8, interval)]),
                (other, [_branch_enc(0x94000000, other, hdr_plt)]),
            ]
            if clobber_x16:
                cw.append((fn + 0x10, [0x52800030]))  # mov w16, #1
            if branch_to_next:
                cw.append((fn + 0x20, [_branch_enc(0x14000000, fn + 0x20, site + 4)]))
            if dup_caller:
                s2, i2, fx2 = other + 0x20, other + 0x80, other + 0xc0
                cw.extend([
                    (s2, [0xb9421268, b19(0x35000008, s2 + 4, fx2)]),
                    (i2 - 4, [0x52800028, 0xb9021668]),
                    (fx2, [0x51000509, 0x7100093f, b19(0x54000003, fx2 + 8, i2)]),
                ])
            funcs = {fn: fn + 0x1a0, other: other + 0x100}
            mod = _synth_module(funcs=funcs, code_writes=cw, imports=[(hdr_plt, m._hdr_status_sym)])
            mod.md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
            mod.md.detail = True
            return mod

        start, found = locate(build(at=0x80, interval_delta=0x9c))
        self.assertEqual((start, found), (fn, {'at': 0x80, 'interval': 0x11c}))
        start2, found2 = locate(build(at=0xa4, interval_delta=0x70))
        self.assertEqual((start2, found2), (fn, {'at': 0xa4, 'interval': 0x114}))

        for kw in ({'clobber_x16': True}, {'branch_to_next': True}, {'dup_caller': True}):
            with self.assertRaises(MatchError):
                locate(build(**kw))

    def test_skyrim_performance_default_locator(self):
        from capstone import CS_ARCH_ARM64, CS_MODE_ARM, Cs
        from nso_match import MatchError
        m = MODS[REPO / 'dm/games/04008C6024BB4000/patches.py']
        locate = m._locate_performance_default
        fn, str_va = 0x300, 0x2800

        def ref_block(pc, store, reg=9, live_x10=False):
            words = [
                _adrp_enc(reg, pc, str_va),
                _add_imm_enc(reg, reg, str_va & 0xfff),
                0xf9000900 | reg,  # str xR, [x8, #0x10]
            ]
            # Place str wzr, [x8, #8] at store and either read or clobber/call after it.
            pad = (store - (pc + 12)) // 4
            tail = [0xf9000109, 0xd65f03c0] if not live_x10 else [0xaa0a03e0, 0xd65f03c0]
            return words + [0xd503201f] * pad + [0xb900091f] + tail

        def build(s1=0x138, s2=0x218, one_ref=False, live_x10=False, dup_str=False, no_store=False):
            cw = [
                (fn, [0xd503201f] * (0x300 // 4 - 1) + [0xd65f03c0]),
                (fn + 0x120, ref_block(fn + 0x120, fn + s1, live_x10=live_x10)),
            ]
            if not one_ref:
                second = ref_block(fn + 0x200, fn + s2)
                if no_store:
                    second = second[:3] + [0xd503201f] * (len(second) - 3)
                cw.append((fn + 0x200, second))
            ro = [(str_va, m.setting)]
            if dup_str:
                ro.append((str_va + 0x100, m.setting))
            mod = _synth_module(funcs={fn: fn + 0x300}, code_writes=cw, ro_writes=ro)
            mod.md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
            mod.md.detail = True
            return mod

        start, found = locate(build(s1=0x138, s2=0x218))
        self.assertEqual((start, found), (fn, (0x138, 0x218)))
        start2, found2 = locate(build(s1=0x140, s2=0x220))
        self.assertEqual((start2, found2), (fn, (0x140, 0x220)))

        for kw in ({'one_ref': True}, {'live_x10': True}, {'dup_str': True}, {'no_store': True}):
            with self.assertRaises(MatchError):
                locate(build(**kw))

    def test_fft_job_pool_wake_locator(self):
        import nso_asm
        from nso_match import MatchError
        m = MODS[REPO / 'dm/games/010038B015560000/patches.py']
        locate = m._locate_job_pool_wake
        stub = m.job_pool_wake

        wait_plt, sig_plt, unlock_plt = 0x100, 0x120, 0x140
        wait_fn, decoy_sig, sig_fn = 0x300, 0x400, 0x420
        worker_fn, decoy_caller, submit_fn, extra_submit = 0x500, 0x600, 0x700, 0x800

        def b19(op, pc, tgt):
            return op | ((((tgt - pc) // 4) & 0x7ffff) << 5)

        def mov_x(rd, rm):
            return 0xaa0003e0 | (rm << 16) | rd

        def ldr_x(rt, rn, off):
            return 0xf9400000 | ((off // 8) << 10) | (rn << 5) | rt

        def ldr_w(rt, rn, off):
            return 0xb9400000 | ((off // 4) << 10) | (rn << 5) | rt

        def ldr_x_post(rt, rn, simm):
            return 0xf8400400 | ((simm & 0x1ff) << 12) | (rn << 5) | rt

        def build(
            *,
            pending_off=8,
            event_off=0x230,
            submit_event_off=None,
            state_off=0x20c,
            worker_reg=21,
            state_reg=22,
            save_base=19,
            save_pend=20,
            val_reg=8,
            st_reg=9,
            use_add_pend=False,
            reorder_cold=False,
            tail_submit=False,
            bad_stxr_reg=False,
            bad_resignal=False,
            drop_reload=False,
            drop_unlock=False,
            ambiguous_sig=False,
        ):
            if submit_event_off is None:
                submit_event_off = event_off
            # Wait wrapper: save x0, load [x0] -> bl WaitEvent -> atomic clear [x0, #pending_off] -> re-signal if nonzero.
            w_words = [
                0xa9be7bfd,  # stp x29, x30, [sp, #-0x20]!
                0xa9014ff4,  # stp x20, x19, [sp, #0x10]
                0x910003fd,  # mov x29, sp
                mov_x(save_base, 0),
            ]
            if use_add_pend:
                w_words.append(ldr_x(0, save_base, 0))
                w_words.append(_branch_enc(0x94000000, wait_fn + len(w_words) * 4, wait_plt))
                w_words.append(_add_imm_enc(save_pend, save_base, pending_off))
            else:
                w_words.append(mov_x(save_pend, 0))
                w_words.append(ldr_x_post(0, save_pend, pending_off))
                w_words.append(_branch_enc(0x94000000, wait_fn + len(w_words) * 4, wait_plt))
            ldxr_idx = len(w_words)
            st_val = 10 if bad_stxr_reg else 31
            w_words.extend([
                (0xc85ffc00 if use_add_pend else 0xc85f7c00) | (save_pend << 5) | val_reg,
                (0xc800fc00 if use_add_pend else 0xc8007c00) | (st_reg << 16) | (save_pend << 5) | st_val,
                b19(0x35000000 | st_reg, wait_fn + (ldxr_idx + 2) * 4, wait_fn + ldxr_idx * 4),
            ])
            br_idx = len(w_words)
            if reorder_cold:
                # Fallthrough = ret block (3 words), branch target = signal block.
                sig_blk = wait_fn + (br_idx + 4) * 4
                w_words.append(b19(0xb5000000 | val_reg, wait_fn + br_idx * 4, sig_blk))
                w_words.extend([0xa9414ff4, 0xa8c27bfd, 0xd65f03c0])
                if not drop_reload:
                    w_words.append(ldr_x(0, save_base, 0))
                w_words.extend([0xa9414ff4, 0xa8c27bfd])
                w_words.append(0xd65f03c0 if bad_resignal else _branch_enc(0x14000000, wait_fn + len(w_words) * 4, sig_plt))
            else:
                sig_len = (0 if drop_reload else 1) + 3
                ret_blk = wait_fn + (br_idx + 1 + sig_len) * 4
                w_words.append(b19(0xb4000000 | val_reg, wait_fn + br_idx * 4, ret_blk))
                if not drop_reload:
                    w_words.append(ldr_x(0, save_base, 0))
                w_words.extend([0xa9414ff4, 0xa8c27bfd])
                w_words.append(0xd65f03c0 if bad_resignal else _branch_enc(0x14000000, wait_fn + len(w_words) * 4, sig_plt))
                w_words.extend([0xa9414ff4, 0xa8c27bfd, 0xd65f03c0])

            # Two identical 8-byte SignalEvent wrappers: decoy_sig and sig_fn.
            decoy_words = [0xf9400000, _branch_enc(0x14000000, decoy_sig + 4, sig_plt)]
            sig_words = [0xf9400000, _branch_enc(0x14000000, sig_fn + 4, sig_plt)]

            # Worker loop calling UnlockMutex then ldr x0, [x19, #event_off]; bl wait_fn.
            wrk_words = [
                _branch_enc(0x94000000, worker_fn, unlock_plt),
                ldr_x(0, 19, event_off),
                ldr_w(1, 19, 0x208),
                _branch_enc(0x94000000, worker_fn + 12, wait_fn),
                0xd65f03c0,
            ]

            # Decoy caller: add x0, x0, #0x18; mov x1, #-1; b decoy_sig (no UnlockMutex / state check).
            dcall_words = [
                _add_imm_enc(0, 0, 0x18),
                0xd2800001,
                _branch_enc(0x14000000, decoy_caller + 8, decoy_sig),
            ]

            def make_submit(base, target):
                out = [ldr_w(state_reg, worker_reg, state_off), mov_x(0, 20)]
                if not drop_unlock:
                    out.append(_branch_enc(0x94000000, base + len(out) * 4, unlock_plt))
                out.extend([
                    0x7100041f | (state_reg << 5),  # cmp wState, #1
                    b19(0x54000001, base + (len(out) + 1) * 4, base + (len(out) + 7) * 4),  # b.ne skip
                    ldr_x(0, worker_reg, submit_event_off),
                    ldr_w(1, worker_reg, 0x208),
                ])
                if tail_submit:
                    out.extend([0xa9414ff4, 0xa8c27bfd])
                    out.append(_branch_enc(0x14000000, base + len(out) * 4, target))
                else:
                    out.append(_branch_enc(0x94000000, base + len(out) * 4, target))
                    out.append(0xd65f03c0)
                return out

            sub_words = make_submit(submit_fn, sig_fn)
            cw = [
                (wait_fn, w_words),
                (decoy_sig, decoy_words),
                (sig_fn, sig_words),
                (worker_fn, wrk_words),
                (decoy_caller, dcall_words),
                (submit_fn, sub_words),
            ]
            funcs = {
                wait_fn: wait_fn + len(w_words) * 4,
                decoy_sig: decoy_sig + 8,
                sig_fn: sig_fn + 8,
                worker_fn: worker_fn + len(wrk_words) * 4,
                decoy_caller: decoy_caller + len(dcall_words) * 4,
                submit_fn: submit_fn + len(sub_words) * 4,
            }
            if ambiguous_sig:
                ex_words = make_submit(extra_submit, decoy_sig)
                cw.append((extra_submit, ex_words))
                funcs[extra_submit] = extra_submit + len(ex_words) * 4
            return _synth_module(
                funcs=funcs,
                code_writes=cw,
                imports=[
                    (wait_plt, m._sym_wait_event),
                    (sig_plt, m._sym_signal_event),
                    (unlock_plt, m._sym_unlock_mutex),
                ],
            )

        # Positive 1: standard layout with adjacent decoy wrapper ignored.
        start, pending_off, oth = locate(build())
        self.assertEqual((start, pending_off, oth), (sig_fn, 8, {'wait wrapper': wait_fn}))
        emitted, sites, puts = [], [], []
        patch_base = 0x10000
        ctx = types.SimpleNamespace(
            base=start, others=oth, found=pending_off,
            here=lambda: patch_base + 4 * len(emitted),
            emit=lambda w: emitted.append(w & 0xffffffff),
            site=lambda off, orig: sites.append((off, orig)),
            put=lambda off, words, why: puts.append((off, list(words), why)),
        )
        stub(ctx)
        self.assertEqual(sites, [(sig_fn, '000040f9')])
        self.assertEqual(emitted, [nso_asm.STRX(0, 0, 1), nso_asm.LDRX(0, 0), nso_asm.B(patch_base + 8, sig_fn + 4)])
        self.assertEqual(puts[0][:2], (sig_fn, [nso_asm.B(sig_fn, patch_base)]))

        # Positive 2: reallocated registers, shifted pending_off/event_off/state_off, reordered cold block, tail-call submitter.
        mod2 = build(
            pending_off=0x10, event_off=0x280, state_off=0x240,
            worker_reg=25, state_reg=26, save_base=22, save_pend=23, val_reg=11, st_reg=12,
            use_add_pend=True, reorder_cold=True, tail_submit=True,
        )
        start2, pending2, oth2 = locate(mod2)
        self.assertEqual((start2, pending2, oth2), (sig_fn, 0x10, {'wait wrapper': wait_fn}))
        emitted2, puts2 = [], []
        ctx2 = types.SimpleNamespace(
            base=start2, others=oth2, found=pending2,
            here=lambda: patch_base + 4 * len(emitted2),
            emit=lambda w: emitted2.append(w & 0xffffffff),
            site=lambda off, orig: None,
            put=lambda off, words, why: puts2.append((off, list(words), why)),
        )
        stub(ctx2)
        self.assertEqual(emitted2[0], nso_asm.STRX(0, 0, 2))

        # Fail-closed rejections on every broken invariant.
        bad_cases = [
            ('stxr_nonzero', build(bad_stxr_reg=True)),
            ('no_resignal', build(bad_resignal=True)),
            ('drop_reload', build(drop_reload=True)),
            ('event_off_mismatch', build(submit_event_off=0x238)),
            ('drop_unlock', build(drop_unlock=True)),
            ('ambiguous_sig', build(ambiguous_sig=True)),
        ]
        for label, bad_mod in bad_cases:
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_peace_walker_60_fps_locator(self):
        import struct
        import engine_patches
        from nso_match import MatchError
        locate = engine_patches._locate_peace_walker_60_fps

        helper_fn, setter_fn, sel_fn = 0x200, 0x300, 0x500

        def b19(op, pc, tgt):
            return op | ((((tgt - pc) // 4) & 0x7ffff) << 5)

        def tb14(op, pc, tgt, reg):
            return op | ((((tgt - pc) // 4) & 0x3fff) << 5) | reg

        def mov_w(rd, rm):
            return 0x2a0003e0 | (rm << 16) | rd

        def build(
            *,
            out_reg=19,
            src_reg=8,
            mask_reg=23,
            ptr_reg=23,
            add_reg=8,
            pad_words=0,
            use_tbnz=False,
            bad_bound=False,
            drop_old_load=False,
            single_call=False,
            clobber_flags=False,
            drop_src_load=False,
            branch_to_csinc=False,
            wrong_call_reg=False,
            dup_csinc=False,
        ):
            # VBlank mode setter: cmp w0, #3; ldr w22, [xP]; b.hi skip; add wR, w0, #1; str wR, [xP]; skip: bl helper; ret
            s_words = [
                0x7100101f if bad_bound else 0x71000c1f,              # cmp w0, #4 / #3
                0xd503201f if drop_old_load else (0xb9400000 | (ptr_reg << 5) | 22),  # ldr w22, [xP]
                b19(0x54000008, setter_fn + 8, setter_fn + 20),       # b.hi skip
                0x11000400 | add_reg,                                 # add wR, w0, #1
                0xb9000000 | (ptr_reg << 5) | add_reg,                # str wR, [xP]
                _branch_enc(0x94000000, setter_fn + 20, helper_fn),   # bl helper
                0xd65f03c0,
            ]
            # Pad to at least 0x40 bytes (real setter is 0x90).
            s_words += [0xd503201f] * (16 - len(s_words))

            # Timing selector: optional pad + tst wMask, #1 + ldr wSrc, [x9] + csinc wOut, wSrc, wzr, ne + tbz/tbnz + calls.
            words = [0xd503201f] * pad_words
            if branch_to_csinc:
                # Branch straight to the csinc word (3 instructions ahead after tst+ldr).
                words.append(_branch_enc(0x14000000, sel_fn + len(words) * 4, sel_fn + (len(words) + 3) * 4))
            words.append(0x7200001f | (mask_reg << 5))                # tst wMask, #1
            if clobber_flags:
                words.append(0x7100041f | (mask_reg << 5))            # cmp wMask, #1 clobbers NZCV
            words.append(0xd503201f if drop_src_load else (0xb9400120 | src_reg))  # ldr wSrc, [x9]
            csinc_idx = len(words)
            csinc_word = 0x1a9f1400 | (src_reg << 5) | out_reg
            words.append(csinc_word)
            tb_op = 0x37000000 if use_tbnz else 0x36000000
            words.append(tb14(tb_op, sel_fn + len(words) * 4, sel_fn + (len(words) + 4) * 4, 20))
            words.extend([0xd503201f, 0xd503201f, 0xd503201f])
            if dup_csinc:
                words.append(0x7200001f | (mask_reg << 5))
                words.append(0xb9400120 | src_reg)
                words.append(csinc_word)
                words.append(tb14(tb_op, sel_fn + len(words) * 4, sel_fn + (len(words) + 2) * 4, 20))
                words.append(0xd503201f)
            arg_reg = (out_reg ^ 1) if wrong_call_reg else out_reg
            words.append(mov_w(0, arg_reg))
            words.append(_branch_enc(0x94000000, sel_fn + len(words) * 4, setter_fn))
            if not single_call:
                words.append(mov_w(0, out_reg))
                words.append(_branch_enc(0x94000000, sel_fn + len(words) * 4, setter_fn))
            words.append(0xd65f03c0)

            cw = [
                (helper_fn, [0xd65f03c0]),
                (setter_fn, s_words),
                (sel_fn, words),
            ]
            funcs = {
                helper_fn: helper_fn + 4,
                setter_fn: setter_fn + len(s_words) * 4,
                sel_fn: sel_fn + len(words) * 4,
            }
            return _synth_module(funcs=funcs, code_writes=cw), csinc_idx * 4, csinc_word

        # Positive 1: baseline registers (w19, w8) produce exact csinc -> csel bytes.
        mod1, delta1, _ = build()
        start1, cuts1 = locate(mod1)
        self.assertEqual(start1, sel_fn)
        self.assertEqual(cuts1, [(delta1, '13159f1a', '13119f1a', 'select one VBlank for ordinary game frames')])

        # Positive 2: reallocated registers, shifted offset, tbnz instead of tbz.
        mod2, delta2, w2 = build(out_reg=22, src_reg=10, mask_reg=24, ptr_reg=25, add_reg=11, pad_words=7, use_tbnz=True)
        start2, cuts2 = locate(mod2)
        self.assertEqual(start2, sel_fn)
        self.assertEqual(cuts2, [(delta2, struct.pack('<I', w2).hex(), struct.pack('<I', w2 & ~0x400).hex(),
                                  'select one VBlank for ordinary game frames')])

        # Fail-closed rejections on every broken invariant.
        bad_cases = [
            ('bad_bound', build(bad_bound=True)[0]),
            ('drop_old_load', build(drop_old_load=True)[0]),
            ('single_call', build(single_call=True)[0]),
            ('clobber_flags', build(clobber_flags=True)[0]),
            ('drop_src_load', build(drop_src_load=True)[0]),
            ('branch_to_csinc', build(branch_to_csinc=True)[0]),
            ('wrong_call_reg', build(wrong_call_reg=True)[0]),
            ('dup_csinc', build(dup_csinc=True)[0]),
        ]
        for label, bad_mod in bad_cases:
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_unity_renderer_cleanup_locator(self):
        import engine_patches
        import nso_asm
        from nso_match import MatchError
        locate = engine_patches._locate_unity_renderer_cleanup
        stub = engine_patches.unity_wait_before_renderer_release

        str_va = 0x2800
        base_fn, rc_fn, mgr_fn, rel_fn = 0x300, 0x400, 0x500, 0x540
        caller_fn, cleanup_fn, fcr_fn, destroy_fn = 0x600, 0x700, 0x900, 0xa00
        wait_fn, sync_fn, clear_fn, extra_caller = 0xb00, 0xc00, 0xc20, 0xc80

        def mov_x(rd, rm):
            return 0xaa0003e0 | (rm << 16) | rd

        def ldr_x(rt, rn, off=0):
            return 0xf9400000 | ((off // 8) << 10) | (rn << 5) | rt

        def movz_w(rd, imm16):
            return 0x52800000 | (imm16 << 5) | rd

        def movk_w16(rd, imm16):
            return 0x72a00000 | (imm16 << 5) | rd

        def add_x_reg(rd, rn, rm):
            return 0x8b000000 | (rm << 16) | (rn << 5) | rd

        def add_x_imm12(rd, rn, imm12, lsl12=False):
            return 0x91000000 | ((1 << 22) if lsl12 else 0) | (imm12 << 10) | (rn << 5) | rd

        def build(
            *,
            arr_off=0x10138,
            pad_base=0,
            use_add_imm=False,
            ctx_reg=19,
            arr_reg=20,
            cnt_reg=22,
            saved_x1=20,
            drop_str=False,
            multi_rc_callers=False,
            clobber_x0=False,
            drop_cnt_load=False,
            drop_null_guard=False,
            bad_wait_pairs=False,
            drop_sync_w1_zero=False,
        ):
            cnt_off = arr_off + 0x10
            # render_cameras: references 'Recursive rendering is not supported in SRP'
            rc_words = [
                _adrp_enc(9, rc_fn, str_va),
                _add_imm_enc(9, 9, str_va & 0xfff),
                0xd65f03c0,
            ]
            # base wrapper: save x1, bl render_cameras, bl get_manager, load [xSavedX1, #0x10], mov x2, xzr, bl release_renderers
            b_words = [0xa9be7bfd] + [0xd503201f] * pad_base
            b_words.append(mov_x(0, 2) if clobber_x0 else mov_x(saved_x1, 1))
            render_call_off = len(b_words) * 4
            b_words.append(_branch_enc(0x94000000, base_fn + render_call_off, rc_fn))
            b_words.append(_branch_enc(0x94000000, base_fn + len(b_words) * 4, mgr_fn))
            b_words.extend([
                ldr_x(8, saved_x1, 0x10),
                0xaa1f03e2,  # mov x2, xzr
                _branch_enc(0x94000000, base_fn + (len(b_words) + 2) * 4, rel_fn),
                0xd65f03c0,
            ])
            # Pad base_fn to >= 0x20 bytes.
            b_words += [0xd503201f] * max(0, 8 - len(b_words))

            # Caller of base that subsequently calls cleanup_frame
            c_words = [
                _branch_enc(0x94000000, caller_fn, base_fn),
                _branch_enc(0x94000000, caller_fn + 4, cleanup_fn),
                0xd65f03c0,
            ]

            # cleanup_frame: save x0 -> xCtx, bl get_manager, compute arr_reg = xCtx + arr_off & cnt_reg = xCtx + cnt_off,
            # read [cnt_reg], bl release_renderers, ldr x8, [arr_reg]; ldr x0, [x8, x24]; bl free_cull_results, then clobber cnt_reg with adrp.
            cl_words = [mov_x(ctx_reg, 0)]
            cl_words.append(_branch_enc(0x94000000, cleanup_fn + len(cl_words) * 4, mgr_fn))
            if use_add_imm:
                cl_words.append(add_x_imm12(arr_reg, ctx_reg, arr_off >> 12, lsl12=True))
                cl_words.append(add_x_imm12(arr_reg, arr_reg, arr_off & 0xfff))
                cl_words.append(add_x_imm12(cnt_reg, ctx_reg, cnt_off >> 12, lsl12=True))
                cl_words.append(add_x_imm12(cnt_reg, cnt_reg, cnt_off & 0xfff))
            else:
                cl_words.extend([
                    movz_w(8, arr_off & 0xffff),
                    movk_w16(8, arr_off >> 16),
                    add_x_reg(arr_reg, ctx_reg, 8),
                    movz_w(8, cnt_off & 0xffff),
                    movk_w16(8, cnt_off >> 16),
                    add_x_reg(cnt_reg, ctx_reg, 8),
                ])
            if not drop_cnt_load:
                cl_words.append(ldr_x(8, cnt_reg, 0))
            cl_words.append(_branch_enc(0x94000000, cleanup_fn + len(cl_words) * 4, rel_fn))
            cl_words.append(ldr_x(8, arr_reg, 0))
            cl_words.append(0xf8786900)  # ldr x0, [x8, x24]
            cl_words.append(_branch_enc(0x94000000, cleanup_fn + len(cl_words) * 4, fcr_fn))
            # Later reuse of cnt_reg via adrp+add must not corrupt earlier cnt_off tracking.
            cl_words.extend([_adrp_enc(cnt_reg, cleanup_fn + len(cl_words) * 4, str_va), _add_imm_enc(cnt_reg, cnt_reg, 0x10), 0xd65f03c0])

            # free_cull_results: cbz x0, ret; save x0 -> x19; mov x0, x19; bl destroy_cull_state; ret
            f_words = [
                0xd503201f if drop_null_guard else (0xb4000000 | (7 << 5)),
                mov_x(19, 0),
                mov_x(0, 19),
                _branch_enc(0x94000000, fcr_fn + 12, destroy_fn),
                0xd503201f, 0xd503201f, 0xd503201f, 0xd65f03c0,
            ]

            # destroy_cull_state: mov x19, x0; bl wait_for_culling; ret
            d_words = [mov_x(19, 0), _branch_enc(0x94000000, destroy_fn + 4, wait_fn), 0xd65f03c0]

            # wait_for_culling: 4 alternating pairs of (mov w1, wzr; bl sync_fn; bl clear_fn)
            w_words = []
            for p in range(4):
                if not drop_sync_w1_zero:
                    w_words.append(0x2a1f03e1)  # mov w1, wzr
                w_words.append(_branch_enc(0x94000000, wait_fn + len(w_words) * 4, sync_fn))
                second = sync_fn if (bad_wait_pairs and p == 2) else clear_fn
                w_words.append(_branch_enc(0x94000000, wait_fn + len(w_words) * 4, second))
            w_words.append(0xd65f03c0)

            cw = [
                (base_fn, b_words),
                (rc_fn, rc_words),
                (mgr_fn, [0xd65f03c0]),
                (rel_fn, [0xd65f03c0]),
                (caller_fn, c_words),
                (cleanup_fn, cl_words),
                (fcr_fn, f_words),
                (destroy_fn, d_words),
                (wait_fn, w_words),
                (sync_fn, [0xd65f03c0]),
                (clear_fn, [0xd65f03c0]),
            ]
            funcs = {
                base_fn: base_fn + len(b_words) * 4,
                rc_fn: rc_fn + len(rc_words) * 4,
                mgr_fn: mgr_fn + 4,
                rel_fn: rel_fn + 4,
                caller_fn: caller_fn + len(c_words) * 4,
                cleanup_fn: cleanup_fn + len(cl_words) * 4,
                fcr_fn: fcr_fn + len(f_words) * 4,
                destroy_fn: destroy_fn + len(d_words) * 4,
                wait_fn: wait_fn + len(w_words) * 4,
                sync_fn: sync_fn + 4,
                clear_fn: clear_fn + 4,
            }
            if multi_rc_callers:
                cw.append((extra_caller, [_branch_enc(0x94000000, extra_caller, rc_fn), 0xd65f03c0]))
                funcs[extra_caller] = extra_caller + 8
            ro = [] if drop_str else [(str_va, engine_patches._unity_srp_recursive_str + b'\0')]
            return _synth_module(funcs=funcs, code_writes=cw, ro_writes=ro), render_call_off

        # Positive 1: Unity 2019.3 baseline offsets (0x10138 / 0x10148).
        mod1, rco1 = build()
        base1, found1, oth1 = locate(mod1)
        self.assertEqual(base1, base_fn)
        self.assertEqual(found1, {'render_call_off': rco1, 'arr_off': 0x10138, 'cnt_off': 0x10148})
        self.assertEqual(oth1, {
            'render cameras': rc_fn, 'release renderers': rel_fn, 'cleanup frame': cleanup_fn,
            'free cull results': fcr_fn, 'destroy cull state': destroy_fn, 'wait for culling': wait_fn,
        })
        emitted1, puts1 = [], []
        patch_base = 0x10000
        ctx1 = types.SimpleNamespace(
            base=base1, others=oth1, found=found1,
            here=lambda: patch_base + 4 * len(emitted1),
            emit=lambda w: emitted1.append(w & 0xffffffff),
            site=lambda off, orig: None,
            put=lambda off, words, why: puts1.append((off, list(words), why)),
        )
        stub(ctx1)
        self.assertEqual(emitted1[2], nso_asm.ADDI(21, 0, 0x10, sh=1))
        self.assertEqual(emitted1[4], nso_asm.LDRX(22, 21, 0x138 // 8))
        self.assertEqual(emitted1[5], nso_asm.LDRX(23, 21, 0x148 // 8))
        self.assertEqual(puts1[0][:2], (base_fn + rco1, [nso_asm.BL(base_fn + rco1, patch_base)]))

        # Positive 2: shifted offsets (0x20240 / 0x20250 via add #imm12 lsl #12), shifted render_call_off, reallocated regs.
        mod2, rco2 = build(arr_off=0x20240, pad_base=3, use_add_imm=True, ctx_reg=23, arr_reg=24, cnt_reg=25, saved_x1=21)
        base2, found2, oth2 = locate(mod2)
        self.assertEqual((base2, found2), (base_fn, {'render_call_off': rco2, 'arr_off': 0x20240, 'cnt_off': 0x20250}))
        emitted2 = []
        ctx2 = types.SimpleNamespace(
            base=base2, others=oth2, found=found2,
            here=lambda: patch_base + 4 * len(emitted2),
            emit=lambda w: emitted2.append(w & 0xffffffff),
            site=lambda off, orig: None,
            put=lambda off, words, why: None,
        )
        stub(ctx2)
        self.assertEqual(emitted2[2], nso_asm.ADDI(21, 0, 0x20, sh=1))
        self.assertEqual(emitted2[4], nso_asm.LDRX(22, 21, 0x240 // 8))
        self.assertEqual(emitted2[5], nso_asm.LDRX(23, 21, 0x250 // 8))

        # Fail-closed rejections on every broken invariant.
        bad_cases = [
            ('drop_str', build(drop_str=True)[0]),
            ('multi_rc_callers', build(multi_rc_callers=True)[0]),
            ('clobber_x0', build(clobber_x0=True)[0]),
            ('drop_cnt_load', build(drop_cnt_load=True)[0]),
            ('drop_null_guard', build(drop_null_guard=True)[0]),
            ('bad_wait_pairs', build(bad_wait_pairs=True)[0]),
            ('drop_sync_w1_zero', build(drop_sync_w1_zero=True)[0]),
        ]
        for label, bad_mod in bad_cases:
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_xc3_event_completion_locator(self):
        import struct
        from capstone import CS_ARCH_ARM64, CS_MODE_ARM, Cs
        import nso_asm
        from nso_match import MatchError
        m = MODS[REPO / 'dm/games/010074F013262000/patches.py']
        locate = m._locate_event_completion
        stub = m._event_completion_step

        end_fn, alt_end_fn, base_fn, track_fn, setter_fn = 0x200, 0x240, 0x300, 0x500, 0x700
        got_cur, got_prev, global_cur = 0x2100, 0x2108, 0x2300

        def b19(op, pc, tgt):
            return op | ((((tgt - pc) // 4) & 0x7ffff) << 5)

        def mov_const32(reg, val):
            return [0x52800000 | ((val & 0xffff) << 5) | reg, 0x72a00000 | (((val >> 16) & 0xffff) << 5) | reg]

        def build(
            *,
            base_r30=8,
            base_r001=8,
            track_r30=21,
            track_r001=22,
            pad_base=0,
            interleaved_setter=False,
            drop_001=False,
            mismatch_callee=False,
            drop_ge=False,
            live_x8=False,
            branch_to_site=False,
            drop_setter=False,
        ):
            # Monolith 32-byte interval setter: sequential (ADRP/LDR/ADRP/LDR) or interleaved (ADRP/ADRP/LDR/LDR).
            s_a0, s_l0 = nso_asm.ADRP(8, setter_fn, got_cur), nso_asm.LDRX(8, 8, (got_cur & 0xfff) // 8)
            s_a1, s_l1 = nso_asm.ADRP(9, setter_fn + (4 if interleaved_setter else 8), got_prev), nso_asm.LDRX(9, 9, (got_prev & 0xfff) // 8)
            s_words = ([s_a0, s_a1, s_l0, s_l1] if interleaved_setter else [s_a0, s_l0, s_a1, s_l1]) + [
                0xb940010a, 0xb9000100, 0xb900012a, 0xd65f03c0,
            ]

            # base_fn (b.mi check): bl get_end_time; mov wR30, 1/30; fmov s1, wR30; mov wR001, 0.001; fmov s2, wR001; fadd s0, s0, s1; ldr s1, [x20, #0x10]; fadd s1, s1, s2; fcmp s1, s0; b.mi
            b_words = [0xd503201f] * pad_base
            if branch_to_site:
                b_words.append(_branch_enc(0x14000000, base_fn + len(b_words) * 4, base_fn + (len(b_words) + 4) * 4))
            b_words.append(_branch_enc(0x94000000, base_fn + len(b_words) * 4, end_fn))
            b_words.extend(mov_const32(base_r30, 0x3d088889))
            base_site = len(b_words) * 4
            base_fmov = 0x1e270001 | (base_r30 << 5)
            b_words.append(base_fmov)
            if not drop_001:
                b_words.extend(mov_const32(base_r001, 0x3a83126f))
            b_words.extend([
                0x1e270002 | (base_r001 << 5),          # fmov s2, wR001
                0x1e212800,                             # fadd s0, s0, s1
                0xbd401281,                             # ldr s1, [x20, #0x10]
                0x1e222821,                             # fadd s1, s1, s2
                0x1e202020,                             # fcmp s1, s0
                b19(0x54000004, base_fn + (len(b_words) + 5) * 4, base_fn + (len(b_words) + 7) * 4),  # b.mi
                0xd65f03c0,
                0xd65f03c0,
            ])

            # track_fn (b.ge check): load constants in prologue; bl get_end_time; fmov s1, wR30; fadd s0, s0, s1; ldr s1, [x19, #0x10]; fmov s2, wR001; fadd s1, s1, s2; fcmp s1, s0; b.ge
            t_words = mov_const32(track_r30, 0x3d088889) + mov_const32(track_r001, 0x3a83126f)
            t_words.append(_branch_enc(0x94000000, track_fn + len(t_words) * 4, alt_end_fn if mismatch_callee else end_fn))
            track_site = len(t_words) * 4
            track_fmov = 0x1e270001 | (track_r30 << 5)
            t_words.append(track_fmov)
            if live_x8:
                t_words.append(0xaa0803e9)  # mov x9, x8 (reads x8 while live!)
            t_words.extend([
                0x1e212800,                             # fadd s0, s0, s1
                0xbd401261,                             # ldr s1, [x19, #0x10]
                0x1e270002 | (track_r001 << 5),         # fmov s2, wR001
                0x1e222821,                             # fadd s1, s1, s2
                0x1e202020,                             # fcmp s1, s0
                b19(0x54000000 if drop_ge else 0x5400000a, track_fn + (len(t_words) + 5) * 4, track_fn + (len(t_words) + 7) * 4),
                0xd65f03c0,
                0xd65f03c0,
            ])

            cw = [
                (end_fn, [0xd65f03c0]),
                (alt_end_fn, [0xd65f03c0]),
                (base_fn, b_words),
                (track_fn, t_words),
            ]
            funcs = {
                end_fn: end_fn + 4,
                alt_end_fn: alt_end_fn + 4,
                base_fn: base_fn + len(b_words) * 4,
                track_fn: track_fn + len(t_words) * 4,
            }
            if not drop_setter:
                cw.append((setter_fn, s_words))
                funcs[setter_fn] = setter_fn + 32
            relas = [(got_cur, global_cur), (got_prev, global_cur + 4)]
            mod = _synth_module(funcs=funcs, code_writes=cw, relas=relas)
            mod.md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
            mod.md.detail = True
            return mod, base_site, base_fmov, track_site, track_fmov

        # Positive 1: baseline XC3 registers + sequential setter.
        mod1, bs1, bf1, ts1, tf1 = build()
        start1, found1, oth1 = locate(mod1)
        self.assertEqual(start1, base_fn)
        self.assertEqual(oth1, {'blocking event tracks': track_fn, 'Monolith interval setter': setter_fn})
        self.assertEqual(found1, {
            'base_delta': bs1, 'base_orig': struct.pack('<I', bf1).hex(),
            'track_delta': ts1, 'track_orig': struct.pack('<I', tf1).hex(),
            'setter_adrp': 0, 'setter_ldr': 4,
        })
        emitted1, puts1 = [], []
        patch_base = 0x10000
        ctx1 = types.SimpleNamespace(
            base=start1, others=oth1, found=found1, fps_ready=False,
            here=lambda: patch_base + 4 * len(emitted1),
            emit=lambda w: emitted1.append(w & 0xffffffff),
            site=lambda off, orig: None,
            put=lambda off, words, why: puts1.append((off, list(words), why)),
            address=lambda off, lo_off=None: got_cur,
        )
        stub(ctx1)
        self.assertTrue(ctx1.fps_ready)
        self.assertEqual([p[0] for p in puts1], [track_fn + ts1, base_fn + bs1])

        # Positive 2: reallocated registers, shifted offset, interleaved setter GOT load.
        mod2, bs2, bf2, ts2, tf2 = build(
            base_r30=10, base_r001=11, track_r30=23, track_r001=24, pad_base=5, interleaved_setter=True,
        )
        start2, found2, oth2 = locate(mod2)
        self.assertEqual(start2, base_fn)
        self.assertEqual(found2['setter_adrp'], 0)
        self.assertEqual(found2['setter_ldr'], 8)
        self.assertEqual(found2['base_orig'], struct.pack('<I', bf2).hex())
        self.assertEqual(found2['track_orig'], struct.pack('<I', tf2).hex())

        # Fail-closed rejections on every broken invariant.
        bad_cases = [
            ('drop_001', build(drop_001=True)[0]),
            ('mismatch_callee', build(mismatch_callee=True)[0]),
            ('drop_ge', build(drop_ge=True)[0]),
            ('live_x8', build(live_x8=True)[0]),
            ('branch_to_site', build(branch_to_site=True)[0]),
            ('drop_setter', build(drop_setter=True)[0]),
        ]
        for label, bad_mod in bad_cases:
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_snowdrop_unused_slot_pool_locator(self):
        import struct
        import engine_patches as m
        import nso_asm
        from nso_match import MatchError, validate
        rule = [r for r in m.MATCH_CUTS['main'] if 'Snowdrop unused 272-byte' in r['name']][0]
        validate(rule)
        self.assertTrue(rule.get('alias_only'))
        locate = rule['locate']

        plt_acq, plt_rel, plt_mem = 0x100, 0x110, 0x120
        pools_fn, reserve_fn, init_fn, init_fn2, pool_ctor = 0x200, 0x300, 0x400, 0x600, 0x800
        got_pool = 0x3100

        def b_imm26(op, pc, tgt):
            return op | (((tgt - pc) // 4) & 0x3ffffff)

        def build(
            *,
            include_snowdrop_pools=True,
            use_orr=False,
            r_pool=19,
            use_bss_add=False,
            use_cbz=False,
            swap_umull=False,
            pad_init=0,
            off1=0x48,
            off2=0x60,
            slot_size=0x110,
            drop_umull=False,
            drop_post_check=False,
            drop_guard_rel=False,
            drop_got_load=False,
            branch_into_setup=False,
            duplicate=False,
        ):
            # Minimal synthetic Snowdrop three-pool allocator accepted by snowdrop_pools.find().
            # f = 0x98 -> f/8 = 19, (f+0x10)/8 = 21, (f+0x18)/8 = 22, (f+0x28)/8 = 24
            p_words = [
                0xaa0003f3,                          # mov x19, x0
                0xd2c00028,                          # movz x8, #1, lsl #32 (4 GiB)
                0xa9000000 | (19 << 15) | (8 << 10) | (19 << 5) | 8,   # stp x8, x8, [x19, #0x98]
                0xf9000000 | (21 << 10) | (19 << 5) | 8,               # str x8, [x19, #0xa8]
                b_imm26(0x94000000, pools_fn + 16, reserve_fn + 4),    # bl meta_sz
                b_imm26(0x94000000, pools_fn + 20, reserve_fn),        # bl reserve
                0xa9000000 | (24 << 15) | (1 << 10) | (19 << 5) | 0,   # stp x0, x1, [x19, #0xc0]
                0xd2c00076,                          # movz x22, #3, lsl #32 (12 GiB)
                0xd2c00060,                          # movz x0, #3, lsl #32 (12 GiB)
                b_imm26(0x94000000, pools_fn + 36, reserve_fn),        # bl reserve
                0x8b160001,                          # add x1, x0, x22
                0xa9000000 | (22 << 15) | (1 << 10) | (19 << 5) | 0,   # stp x0, x1, [x19, #0xb0]
                0x52a00025,                          # movz w5, #0x10000
                b_imm26(0x94000000, pools_fn + 52, reserve_fn + 8),    # bl large_init
                0xd65f03c0,                          # ret
            ]

            def make_init(fn_addr):
                w = [0xd503201f] * pad_init
                w.append(b_imm26(0x94000000, fn_addr + len(w) * 4, plt_acq))
                w.append(b_imm26(0x94000000, fn_addr + len(w) * 4, plt_mem))
                if not drop_got_load:
                    w.append(nso_asm.ADRP(r_pool, fn_addr + len(w) * 4, got_pool))
                    if use_bss_add:
                        w.append(0x91000000 | ((got_pool & 0xfff) << 10) | (r_pool << 5) | r_pool)
                    else:
                        w.append(nso_asm.LDRX(r_pool, r_pool, (got_pool & 0xfff) // 8))
                if branch_into_setup:
                    # Branch forward into the middle of the argument setup (right onto mov w1).
                    w.append(b_imm26(0x14000000, fn_addr + len(w) * 4, fn_addr + (len(w) + 2) * 4))
                w.append(0x52800002 | ((slot_size & 0xffff) << 5))  # mov w2, #slot_size
                w1_off = len(w) * 4
                w_cnt = 0x320a03e1 if use_orr else 0x52a00801       # mov w1, #0x400000
                w.append(w_cnt)
                w.append(0x2a1f03e3)                                # mov w3, wzr
                w.append(0xaa0003e0 | (r_pool << 16))               # mov x0, xP
                w.append(0x52800004 if use_orr else 0x2a1f03e4)     # mov w4, #0 / wzr
                w.append(b_imm26(0x94000000, fn_addr + len(w) * 4, pool_ctor))
                if not drop_post_check:
                    w.append(0x34000060 if use_cbz else 0x36000060)  # cbz/tbz w0, +12
                else:
                    w.append(0xd503201f)
                w.append(0xf9400000 | ((off1 // 8) << 10) | (r_pool << 5) | 8)  # ldr x8, [xP, #off1]
                w.append(0xf9000000 | ((off2 // 8) << 10) | (r_pool << 5) | 8)  # str x8, [xP, #off2]
                if not drop_guard_rel:
                    w.append(b_imm26(0x94000000, fn_addr + len(w) * 4, plt_rel))
                w.append(0xd65f03c0)
                return w, w1_off, w_cnt

            ctor_words = [
                0xd503201f if drop_umull else (0x9ba27c23 if swap_umull else 0x9ba17c43),
                0xaa1f03e1,
                0xaa1f03e2,
                0xd65f03c0,
            ]
            i1_words, w1_off, w_cnt = make_init(init_fn)
            cw = [
                (reserve_fn, [0xd65f03c0, 0xd65f03c0, 0xd65f03c0]),
                (pool_ctor, ctor_words),
                (init_fn, i1_words),
            ]
            funcs = {
                reserve_fn: reserve_fn + 12,
                pool_ctor: pool_ctor + len(ctor_words) * 4,
                init_fn: init_fn + len(i1_words) * 4,
            }
            if include_snowdrop_pools:
                cw.append((pools_fn, p_words))
                funcs[pools_fn] = pools_fn + len(p_words) * 4
            if duplicate:
                i2_words, _, _ = make_init(init_fn2)
                cw.append((init_fn2, i2_words))
                funcs[init_fn2] = init_fn2 + len(i2_words) * 4
            imports = [(plt_acq, '__cxa_guard_acquire'), (plt_rel, '__cxa_guard_release'), (plt_mem, 'memset')]
            mod = _synth_module(funcs=funcs, code_writes=cw, imports=imports)
            return mod, w1_off, w_cnt

        # Positive 1: canonical Sparks of Hope encoding.
        mod1, off1_s, cnt1 = build()
        hits1 = locate(mod1)
        self.assertEqual(len(hits1), 1)
        self.assertEqual(hits1[0][0], init_fn)
        self.assertEqual(len(hits1[0][1]), 1)
        self.assertEqual(hits1[0][1][0][:3], (off1_s, struct.pack('<I', cnt1).hex(), '2100a052'))

        # Positive 2: orr bitmask encoding, shifted prologue, reallocated register x20, BSS adrp+add, cbz, swapped umull.
        mod2, off2_s, cnt2 = build(
            use_orr=True, r_pool=20, use_bss_add=True, use_cbz=True, swap_umull=True, pad_init=6, off1=0x50, off2=0x70,
        )
        hits2 = locate(mod2)
        self.assertEqual(len(hits2), 1)
        self.assertEqual(hits2[0][0], init_fn)
        self.assertEqual(hits2[0][1][0][:3], (off2_s, 'e1030a32', '2100a052'))

        # Fail-closed rejections on every broken invariant.
        bad_cases = [
            ('no_snowdrop_pools', build(include_snowdrop_pools=False)[0]),
            ('wrong_slot_size', build(slot_size=0x100)[0]),
            ('missing_umull', build(drop_umull=True)[0]),
            ('missing_post_check', build(drop_post_check=True)[0]),
            ('same_post_offsets', build(off1=0x48, off2=0x48)[0]),
            ('missing_guard_rel', build(drop_guard_rel=True)[0]),
            ('missing_got_load', build(drop_got_load=True)[0]),
            ('branch_into_setup', build(branch_into_setup=True)[0]),
            ('duplicate_init', build(duplicate=True)[0]),
        ]
        for label, bad_mod in bad_cases:
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_anvil_indirect_count_barrier_locator(self):
        import types
        import engine_patches as m
        import nso_asm
        from nso_match import MatchError, validate_stub
        rule, = [r for r in m.MATCH_STUBS['main'] if r['name'] == 'Anvil indirect culling count barrier']
        validate_stub(rule)
        locate = rule['locate']
        stub = rule['stub']

        init_fn, ctor_fn, clear_fn, cull_fn, caller_fn, caller2_fn = 0x100, 0x200, 0x300, 0x400, 0x500, 0x600
        str_layout, str_bar, str_disp = 0x2100, 0x2140, 0x2180
        g_bar, g_disp = 0x3108, 0x3110

        def b_imm26(op, pc, tgt):
            return op | (((tgt - pc) // 4) & 0x3ffffff)

        def build(*, ctx_reg=19, binder_ctx=19, wrap_reg=21, cmd_off=0x258, cbuf_off=0x18,
                  drop_layout=False, add_mid_barrier=False, bad_cull_off=False, duplicate=False):
            # NVN proc-pointer initializer loading bar_str -> g_bar and disp_str -> g_disp.
            init_w = [
                nso_asm.ADRP(1, init_fn, str_bar),
                0x91000021 | ((str_bar & 0xfff) << 10),
                0xd63f0100,  # blr x8 (GetProcAddress)
                nso_asm.ADRP(8, init_fn + 12, g_bar),
                0xf9000100 | (((g_bar & 0xfff) // 8) << 10),  # str x0, [x8, #g_bar_lo]
                nso_asm.ADRP(1, init_fn + 20, str_disp),
                0x91000021 | ((str_disp & 0xfff) << 10),
                0xd63f0100,  # blr x8
                nso_asm.ADRP(8, init_fn + 32, g_disp),
                0xf9000100 | (((g_disp & 0xfff) // 8) << 10),  # str x0, [x8, #g_disp_lo]
                0xd65f03c0,
            ]
            # FillBatchInstanceBufferLayout constructor.
            ctor_w = [
                nso_asm.ADRP(1, ctor_fn, str_layout),
                0x91000021 | ((str_layout & 0xfff) << 10),
                0xd65f03c0,
            ]

            def make_binder(fn_addr, *, calls_ctor, b_cmd_off):
                w = [
                    0xaa0103e0 | binder_ctx,  # mov x<binder_ctx>, x1
                    0xd503201f,
                    0xd503201f,
                    0xd503201f,
                    0xd503201f,
                    0xd503201f,
                ]
                if calls_ctor:
                    w.append(b_imm26(0x94000000, fn_addr + len(w) * 4, ctor_fn))
                w.extend([
                    0xf9400008 | ((b_cmd_off // 8) << 10) | (binder_ctx << 5),   # ldr x8, [x<binder_ctx>, #cmd_off]
                    0xf9400100 | wrap_reg,                                       # ldr x<wrap>, [x8]
                    0x3900451f,                                                  # strb wzr, [x8, #0x11]
                    0x29442408 | (wrap_reg << 5),                                # ldp w8, w9, [x<wrap>, #0x20]
                    0x2a090101,                                                  # orr w1, w8, w9
                ])
                cbnz_i = len(w)
                w.append(0)  # patched below to cbnz w1, bar_i
                w.extend([
                    0xf900101f | (wrap_reg << 5),                                # str xzr, [x<wrap>, #0x20]
                    nso_asm.ADRP(8, fn_addr + (cbnz_i + 2) * 4, g_disp),
                    0xf9400000 | ((cbuf_off // 8) << 10) | (wrap_reg << 5),      # ldr x0, [x<wrap>, #cbuf_off]
                    nso_asm.LDRX(8, 8, (g_disp & 0xfff) // 8),
                    0x320003e2,                                                  # mov w2, #1
                    0x320003e3,                                                  # mov w3, #1
                    0xd63f0100,                                                  # blr x8
                    0xd65f03c0,
                ])
                bar_i = len(w)
                w[cbnz_i] = 0x35000001 | (((bar_i - cbnz_i) & 0x7ffff) << 5)
                w.extend([
                    nso_asm.ADRP(8, fn_addr + bar_i * 4, g_bar),
                    0xf9400000 | ((cbuf_off // 8) << 10) | (wrap_reg << 5),
                    nso_asm.LDRX(8, 8, (g_bar & 0xfff) // 8),
                    0xd63f0100,
                    b_imm26(0x14000000, fn_addr + (bar_i + 4) * 4, fn_addr + (cbnz_i + 1) * 4),
                ])
                return w

            def make_caller(fn_addr):
                w = [
                    0xaa0003e1 | (ctx_reg << 16),  # mov x1, x<ctx_reg>
                    0xaa1f03e5,                    # mov x5, xzr
                    0xaa1f03e6,                    # mov x6, xzr
                ]
                clear_off = len(w) * 4
                w.append(b_imm26(0x94000000, fn_addr + clear_off, clear_fn))
                w.append(0xf9400281)               # ldr x1, [x20] (clobbers x1, doesn't read x0/x8)
                if add_mid_barrier:
                    w.append(nso_asm.ADRP(8, fn_addr + len(w) * 4, g_bar))
                    w.append(nso_asm.LDRX(8, 8, (g_bar & 0xfff) // 8))
                w.append(0xaa0003e2 | (ctx_reg << 16))  # mov x2, x<ctx_reg>
                cull_off = len(w) * 4
                w.append(b_imm26(0x94000000, fn_addr + cull_off, cull_fn))
                w.append(0xd65f03c0)
                return w, clear_off, cull_off

            clear_w = make_binder(clear_fn, calls_ctor=True, b_cmd_off=cmd_off)
            cull_w = make_binder(cull_fn, calls_ctor=False, b_cmd_off=(cmd_off + 8) if bad_cull_off else cmd_off)
            c1_w, clear_off, cull_off = make_caller(caller_fn)
            cw = [(init_fn, init_w), (ctor_fn, ctor_w), (clear_fn, clear_w), (cull_fn, cull_w), (caller_fn, c1_w)]
            funcs = {addr: addr + len(ws) * 4 for addr, ws in cw}
            if duplicate:
                c2_w, _, _ = make_caller(caller2_fn)
                cw.append((caller2_fn, c2_w))
                funcs[caller2_fn] = caller2_fn + len(c2_w) * 4
            ro = [(str_bar, b'nvnCommandBufferBarrier\x00'), (str_disp, b'nvnCommandBufferDispatchCompute\x00')]
            if not drop_layout:
                ro.append((str_layout, b'FillBatchInstanceBufferLayout\x00'))
            return _synth_module(funcs=funcs, code_writes=cw, ro_writes=ro), clear_off, cull_off

        # Positive 1: canonical offsets/registers.
        mod1, c1_off, u1_off = build()
        start1, found1, others1 = locate(mod1)
        self.assertEqual((start1, others1), (caller_fn, {'clear': clear_fn, 'cull': cull_fn}))
        self.assertEqual(found1, {'clear_call': c1_off, 'cull_call': u1_off, 'ctx_reg': 19,
                                  'cmd_off': 0x258, 'cbuf_off': 0x18, 'barrier': g_bar - caller_fn})

        # Positive 2: reallocated registers and shifted struct offsets + stub emission check.
        mod2, c2_off, u2_off = build(ctx_reg=22, binder_ctx=23, wrap_reg=24, cmd_off=0x260, cbuf_off=0x20)
        start2, found2, others2 = locate(mod2)
        self.assertEqual(found2['ctx_reg'], 22)
        self.assertEqual((found2['cmd_off'], found2['cbuf_off']), (0x260, 0x20))
        emitted, puts = [], []
        area = [0x10000]
        def emit(w):
            emitted.append(w)
            area[0] += 4
        ctx = types.SimpleNamespace(
            here=lambda: area[0], emit=emit, base=start2, others=others2, found=found2,
            site=lambda a, orig: None, put=lambda a, ws, why: puts.append((a, ws)),
        )
        stub(ctx)
        self.assertEqual(len(puts), 1)
        self.assertEqual(puts[0][0], start2 + c2_off)
        self.assertEqual(emitted[2], nso_asm.LDRX(8, 22, 0x260 // 8))
        self.assertEqual(emitted[4], nso_asm.LDRX(0, 8, 0x20 // 8))

        # Fail-closed cases.
        for label, bad_mod in (
            ('missing_layout_str', build(drop_layout=True)[0]),
            ('existing_mid_barrier', build(add_mid_barrier=True)[0]),
            ('mismatched_cull_cmd_off', build(bad_cull_off=True)[0]),
            ('duplicate_pass', build(duplicate=True)[0]),
        ):
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_snowdrop_histogram_clear_barrier_locator(self):
        import types
        import engine_patches as m
        import nso_asm
        from nso_match import MatchError, validate_stub
        rule, = [r for r in m.MATCH_STUBS['main'] if r['name'] == 'Snowdrop luminance histogram clear barrier']
        validate_stub(rule)
        locate = rule['locate']
        stub = rule['stub']

        nvn_init_fn, disp_fn, shared_init_fn, comp_fn = 0x100, 0x200, 0x300, 0x500
        str_clr, str_fil, str_buf, str_stg, str_bar, str_disp = 0x2100, 0x2180, 0x2200, 0x2240, 0x2280, 0x22c0
        g_bar, g_disp = 0x3108, 0x3110

        def build(*, ctx_reg=20, disp_reg=8, cbuf_off=0x2828, clear_sh_off=0x18, fill_sh_off=0x20, buf_off=0x28,
                  disp_vt_off=0x250, drop_clear_str=False, clear_has_barrier=False, add_mid_barrier=False,
                  bad_fill_vt=False):
            nvn_init_w = [
                nso_asm.ADRP(1, nvn_init_fn, str_bar),
                0x91000021 | ((str_bar & 0xfff) << 10),
                0xd63f0260,  # blr x19
                nso_asm.ADRP(8, nvn_init_fn + 12, g_bar),
                nso_asm.LDRX(8, 8, (g_bar & 0xfff) // 8),
                0xf9000100,  # str x0, [x8]
                nso_asm.ADRP(1, nvn_init_fn + 24, str_disp),
                0x91000021 | ((str_disp & 0xfff) << 10),
                0xd63f0260,  # blr x19
                nso_asm.ADRP(8, nvn_init_fn + 36, g_disp),
                nso_asm.LDRX(8, 8, (g_disp & 0xfff) // 8),
                0xf9000100,  # str x0, [x8]
                0xd65f03c0,
            ]
            disp_w = [
                0x52800008 | (cbuf_off << 5),   # movz w8, #cbuf_off
                nso_asm.ADDR(19, 0, 8),         # add x19, x0, x8
                nso_asm.ADRP(8, disp_fn + 8, g_disp),
                nso_asm.LDRX(8, 8, (g_disp & 0xfff) // 8),
                nso_asm.LDRX(8, 8),
                0xd63f0100,                     # blr x8
                0xd65f03c0,
            ]
            shared_init_w = [
                nso_asm.ADRP(0, shared_init_fn, str_clr),
                0x91000000 | ((str_clr & 0xfff) << 10),
                0xf9000260 | ((clear_sh_off // 8) << 10),   # str x0, [x19, #clear_sh_off]
                nso_asm.ADRP(0, shared_init_fn + 12, str_fil),
                0x91000000 | ((str_fil & 0xfff) << 10),
                0xf9000260 | ((fill_sh_off // 8) << 10),    # str x0, [x19, #fill_sh_off]
                nso_asm.ADRP(2, shared_init_fn + 24, str_buf),
                0x91000042 | ((str_buf & 0xfff) << 10),
                0xf9000260 | ((buf_off // 8) << 10),        # str x0, [x19, #buf_off]
                0xd65f03c0,
            ]
            comp_w = [
                0xf9400101 | ((clear_sh_off // 8) << 10),   # ldr x1, [x8, #clear_sh_off]
                0xd63f0100,                                 # blr x8 (SetComputeShader)
                0xaa0003e0 | (ctx_reg << 16),               # mov x0, x<ctx_reg>
                0x52800021,                                 # mov w1, #1
                0x52800022,                                 # mov w2, #1
                0x52800023,                                 # mov w3, #1
                nso_asm.LDRX(disp_reg, 8, disp_vt_off // 8),
                0x52800024 if clear_has_barrier else 0x2a1f03e4,  # mov w4, #1 / wzr
            ]
            clear_off = len(comp_w) * 4
            comp_w.append(nso_asm.BLR(disp_reg))
            comp_w.append(0xf9402e68)                       # ldr x8, [x19, #0x58] (overwrites x8)
            if add_mid_barrier:
                comp_w.append(nso_asm.ADRP(8, comp_fn + len(comp_w) * 4, g_bar))
                comp_w.append(nso_asm.LDRX(8, 8, (g_bar & 0xfff) // 8))
            comp_w.extend([
                0xf9400102 | ((buf_off // 8) << 10),        # ldr x2, [x8, #buf_off]
                0xf9400101 | ((fill_sh_off // 8) << 10),    # ldr x1, [x8, #fill_sh_off]
                0xd63f0100,                                 # blr x8 (SetComputeShader)
                0xaa0003e0 | (ctx_reg << 16),               # mov x0, x<ctx_reg>
                nso_asm.LDRX(disp_reg, 8, ((disp_vt_off + 8) if bad_fill_vt else disp_vt_off) // 8),
            ])
            fill_off = len(comp_w) * 4
            comp_w.extend([
                nso_asm.BLR(disp_reg),
                nso_asm.ADRP(2, comp_fn + (len(comp_w) + 1) * 4, str_stg),
                0x91000042 | ((str_stg & 0xfff) << 10),
                0xd65f03c0,
            ])
            cw = [(nvn_init_fn, nvn_init_w), (disp_fn, disp_w), (shared_init_fn, shared_init_w), (comp_fn, comp_w)]
            funcs = {addr: addr + len(ws) * 4 for addr, ws in cw}
            ro = [
                (str_fil, b'shaders/modules/graphics/postfx/hdr/histogram_compute.mshader\x00'),
                (str_buf, b'Gfx_Histogram/ComputeBuffer\x00'),
                (str_stg, b'Gfx_Histogram/Staging\x00'),
                (str_bar, b'nvnCommandBufferBarrier\x00'),
                (str_disp, b'nvnCommandBufferDispatchCompute\x00'),
            ]
            if not drop_clear_str:
                ro.append((str_clr, b'shaders/modules/graphics/postfx/hdr/histogram_compute_clear.mshader\x00'))
            return _synth_module(funcs=funcs, code_writes=cw, ro_writes=ro), clear_off, fill_off

        # Positive 1: canonical offsets/registers.
        mod1, c1_off, f1_off = build()
        start1, found1 = locate(mod1)
        self.assertEqual(start1, comp_fn)
        self.assertEqual(found1, {
            'clear_call': c1_off, 'fill_call': f1_off, 'ctx_reg': 20, 'disp_reg': 8, 'fill_disp_reg': 8,
            'cbuf_off': 0x2828, 'bar_got': g_bar - comp_fn,
        })

        # Positive 2: shifted offsets/registers + stub emission check.
        mod2, c2_off, f2_off = build(ctx_reg=22, disp_reg=9, cbuf_off=0x2830, clear_sh_off=0x28, fill_sh_off=0x30, buf_off=0x38, disp_vt_off=0x260)
        start2, found2 = locate(mod2)
        self.assertEqual((found2['ctx_reg'], found2['disp_reg'], found2['cbuf_off']), (22, 9, 0x2830))
        emitted, puts = [], []
        area = [0x10000]
        def emit(w):
            emitted.append(w)
            area[0] += 4
        ctx = types.SimpleNamespace(
            here=lambda: area[0], emit=emit, base=start2, others={}, found=found2,
            site=lambda a, orig: None, put=lambda a, ws, why: puts.append((a, ws)),
        )
        stub(ctx)
        self.assertEqual(len(puts), 1)
        self.assertEqual(puts[0][0], start2 + c2_off)
        self.assertEqual(emitted[1], nso_asm.BLR(9))
        self.assertEqual(emitted[2], 0x52800008 | (0x2830 << 5))
        self.assertEqual(emitted[3], nso_asm.ADDR(0, 22, 8))
        self.assertEqual(emitted[4], 0x52800621)

        # Fail-closed cases.
        for label, bad_mod in (
            ('missing_clear_str', build(drop_clear_str=True)[0]),
            ('clear_already_has_barrier', build(clear_has_barrier=True)[0]),
            ('existing_mid_barrier', build(add_mid_barrier=True)[0]),
            ('mismatched_fill_vt', build(bad_fill_vt=True)[0]),
        ):
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_smo_opening_init_order_locator(self):
        import importlib.util
        import types
        import engine_patches
        import nso_asm
        from nso_match import MatchError, validate_stub

        rule = engine_patches.smo_opening_init_order
        validate_stub(rule)
        for gid in ('0100000000010000', '0400000000010000'):
            spec = importlib.util.spec_from_file_location(
                f'smo_{gid}_patches',
                str(REPO / f'dm/games/{gid}/patches.py'),
            )
            assert spec is not None and spec.loader is not None
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            self.assertEqual(m.MATCH_STUBS['main'], [rule])
            self.assertEqual(m.BINDING, engine_patches.smo_opening_init_order_binding)
        locate, stub = rule['locate'], rule['stub']

        def adrp_add(rd, pc, target):
            return [nso_asm.ADRP(rd, pc, target), nso_asm.ADDI(rd, rd, target & 0xfff)]

        def build(
            *,
            this_reg=19,
            seq_off=0x18,
            init_thr_off=0x68,
            done_off=0x1f8,
            thr_done_off=0x18,
            shrink_wrapped_init=True,
            align_is_done_16=False,
            interleave_seq_adrp=False,
            orr_3c_with_mov_x0=False,
            drop_init_str=False,
            drop_done_store=False,
            done_store_base=19,
            done_store_reg=8,
            done_store_val_zero=False,
            done_skip_save_this=False,
            done_bl_before_store=False,
            bad_is_done=False,
            drop_start_after_create=False,
            drop_scene_store=False,
            scene_store_reg=20,
            scene_store_val_zero=False,
            clear_scene_after=False,
        ):
            scene_off = seq_off + 8
            is_first_fn = 0x800
            create_scene_fn = 0x810
            ge_step_fn = 0x820
            demo_ctor_fn = 0x900
            seq_init_fn = 0xa00
            init_sys_fn = 0xb00
            start_fn = 0xc00
            is_done_fn = 0xc30 if align_is_done_16 else 0xc24
            exe_start_fn = 0xd00

            str_demo = 0x5100
            str_init = 0x5120
            str_seq = 0x5140
            got_slot = 0x7080

            demo_w = adrp_add(1, demo_ctor_fn, str_demo) + [0xd65f03c0]
            seq_init_w = (
                adrp_add(10, seq_init_fn, str_init)
                + [
                    nso_asm.ADRP(9, seq_init_fn + 8, got_slot),
                    nso_asm.LDRX(9, 9, (got_slot & 0xfff) // 8),
                    nso_asm.BL(seq_init_fn + 16, demo_ctor_fn),
                    0xd65f03c0,
                ]
            )
            done_val_insn = 0x52800008 if done_store_val_zero else 0x52800028  # mov w8, #0 / #1
            done_store_insn = (
                0xd503201f
                if drop_done_store
                else (0x39000000 | (done_off << 10) | (done_store_base << 5) | done_store_reg)
            )
            if shrink_wrapped_init:
                init_sys_w = [
                    0x39400008 | (done_off << 10),        # ldrb w8, [x0, #done_off]
                    0x34000048,                           # cbz w8, +8 (init_sys_fn + 12)
                    0xd65f03c0,                           # ret
                ]
                if not done_skip_save_this:
                    init_sys_w.append(nso_asm.MOVX(19, 0))
                if done_bl_before_store:
                    init_sys_w.append(nso_asm.BL(init_sys_fn + len(init_sys_w) * 4, is_first_fn))
                init_sys_w.extend([
                    done_val_insn,
                    done_store_insn,
                    0xd65f03c0,
                ])
            else:
                init_sys_w = [
                    0xd503201f,                           # prologue nop
                    nso_asm.MOVX(19, 0),                  # mov x19, x0
                    0x39400268 | (done_off << 10),        # ldrb w8, [x19, #done_off]
                    0x35000068,                           # cbnz w8, +12 (epilogue at +24)
                    done_val_insn,
                    done_store_insn,
                    0xd503201f,                           # epilogue nop
                    0xd65f03c0,                           # ret
                ]
            start_w = [
                0xd503201f, 0xd503201f, 0xd503201f, 0xd503201f,
                0xd63f0100,                           # blr x8
                0x3900027f | (thr_done_off << 10),    # strb wzr, [x19, #thr_done_off]
                0xd503201f, 0xd503201f,
                0xd65f03c0,
            ]
            is_done_w = [
                0x39400000 | (((thr_done_off + 1) if bad_is_done else thr_done_off) << 10),
                0xd65f03c0,
            ]

            exe_w = [
                nso_asm.MOVX(this_reg, 0),
                nso_asm.BL(exe_start_fn + 4, is_first_fn),
                0,  # +8: tbz w0, #0, check_60f
                (0xd2800000 | scene_store_reg) if scene_store_val_zero else 0xd503201f,  # +12: body
                (0xd503201f if drop_scene_store else nso_asm.STRX(scene_store_reg, this_reg, scene_off // 8)),
                *(
                    [nso_asm.STRX(31, this_reg, scene_off // 8)]
                    if clear_scene_after
                    else []
                ),
                0xa9400408 | (((seq_off // 8) & 0x7f) << 15) | (this_reg << 5),  # ldp x8, x1, [xThis, #seq_off]
            ]
            if interleave_seq_adrp:
                adrp_pc = exe_start_fn + len(exe_w) * 4
                exe_w.extend([
                    nso_asm.ADRP(5, adrp_pc, str_seq),
                    0x9a8903e0,  # csel x0, xzr, x9, eq (interleaved)
                    nso_asm.ADDI(5, 5, str_seq & 0xfff),
                ])
            else:
                exe_w.extend(adrp_add(5, exe_start_fn + len(exe_w) * 4, str_seq))
            create_i = len(exe_w)
            exe_w.append(nso_asm.BL(exe_start_fn + create_i * 4, create_scene_fn))
            exe_w.append(nso_asm.LDRX(0, this_reg, init_thr_off // 8))
            start_call_i = len(exe_w)
            exe_w.append(0xd503201f if drop_start_after_create else nso_asm.BL(exe_start_fn + start_call_i * 4, start_fn))
            exe_w.append(0xd503201f)
            check_60f_i = len(exe_w)
            if orr_3c_with_mov_x0:
                exe_w.extend([
                    0x321e0fe1,                            # orr w1, wzr, #0x3c
                    0xaa0003e0 | (this_reg << 16),         # mov x0, xThis
                    nso_asm.BL(exe_start_fn + (check_60f_i + 2) * 4, ge_step_fn),
                    0,                                     # tbz w0, #0, epilogue
                    0xd503201f,
                ])
                tbz_ep_i = check_60f_i + 3
            else:
                exe_w.extend([
                    0x52800781,                            # movz w1, #0x3c
                    nso_asm.BL(exe_start_fn + (check_60f_i + 1) * 4, ge_step_fn),
                    0,                                     # tbz w0, #0, epilogue
                    0xd503201f,
                ])
                tbz_ep_i = check_60f_i + 2
            epilogue_i = len(exe_w)
            exe_w.extend([0xd503201f, 0xd65f0fff])  # retab

            exe_w[2] = 0x36000000 | (((check_60f_i - 2) & 0x3fff) << 5)
            exe_w[tbz_ep_i] = 0x36000000 | (((epilogue_i - tbz_ep_i) & 0x3fff) << 5)

            cw = [
                (is_first_fn, [0xd65f03c0]),
                (create_scene_fn, [0xd65f03c0]),
                (ge_step_fn, [0xd65f03c0]),
                (demo_ctor_fn, demo_w),
                (seq_init_fn, seq_init_w),
                (init_sys_fn, init_sys_w),
                (start_fn, start_w),
                (is_done_fn, is_done_w),
                (exe_start_fn, exe_w),
            ]
            funcs = {addr: addr + len(ws) * 4 for addr, ws in cw}
            ro = [
                (str_demo, b'StartOpeningDemo\x00'),
                (str_seq, b'Sequence=ProductSequence\x00'),
            ]
            if not drop_init_str:
                ro.append((str_init, b'InitSystem\x00'))
            mod = _synth_module(
                funcs=funcs, code_writes=cw, ro_writes=ro,
                relas=[(got_slot, init_sys_fn)], text_end=0x2000, img_size=0x8000,
            )
            return mod, exe_start_fn, init_sys_fn, start_fn, is_done_fn, start_call_i * 4

        # Positive 1: canonical Switch 2 1.4.1 shape.
        mod1, exe1, init1, start1, is_done1, sc1 = build()
        got_fn, found1, others1 = locate(mod1)
        self.assertEqual(got_fn, exe1)
        self.assertEqual(others1, {
            'InitSystem functor': init1,
            'AsyncFunctorThread::start': start1,
            'AsyncFunctorThread::isDone': is_done1,
        })
        self.assertEqual(
            (found1['this_reg'], found1['seq_off'], found1['scene_off'], found1['init_thr_off'], found1['done_off'], found1['thr_done_off']),
            (19, 0x18, 0x20, 0x68, 0x1f8, 0x18),
        )

        # Positive 2: Switch 1 1.0.0/1.4.1 compiler variants (non-shrink-wrapped initSystem, 16-byte aligned isDone,
        # interleaved adrp+add, orr #0x3c + mov x0, xThis) + shifted register/offsets + stub emission check.
        mod2, exe2, _, start2, is_done2, sc2 = build(
            this_reg=22, seq_off=0x28, init_thr_off=0x78, done_off=0x1e8, thr_done_off=0x20,
            shrink_wrapped_init=False, align_is_done_16=True, interleave_seq_adrp=True, orr_3c_with_mov_x0=True,
        )
        got_fn2, found2, others2 = locate(mod2)
        self.assertEqual(got_fn2, exe2)
        self.assertEqual(
            (found2['this_reg'], found2['seq_off'], found2['scene_off'], found2['init_thr_off'], found2['done_off'], found2['thr_done_off']),
            (22, 0x28, 0x30, 0x78, 0x1e8, 0x20),
        )
        emitted, puts = [], []
        area = [0x10000]
        def emit(w):
            emitted.append(w)
            area[0] += 4
        ctx = types.SimpleNamespace(
            here=lambda: area[0], emit=emit, base=got_fn2, others=others2, found=found2,
            site=lambda a, orig: None, put=lambda a, ws, why: puts.append((a, ws)),
        )
        stub(ctx)
        self.assertEqual(len(puts), 2)
        self.assertEqual(puts[0][0], got_fn2 + found2['tbz_delta'])
        self.assertEqual(puts[1], (got_fn2 + sc2, [nso_asm.NOP]))
        self.assertEqual(len(emitted), 17)
        self.assertEqual(emitted[1], nso_asm.LDRX(8, 22, 0x28 // 8))
        self.assertEqual(emitted[2], 0x39400000 | (0x1e8 << 10) | (8 << 5) | 8)
        self.assertEqual(emitted[6], nso_asm.BL(0x10018, start2))
        self.assertEqual(emitted[12], nso_asm.BL(0x10030, is_done2))
        self.assertEqual(emitted[15], 0xd5033bbf)  # dmb ish

        # Positive 3: shrink-wrapped leaf body storing done byte directly through x0 before any call.
        mod3, exe3, _, _, _, _ = build(done_skip_save_this=True, done_store_base=0)
        self.assertEqual(locate(mod3)[0], exe3)

        # Fail-closed cases.
        for label, bad_mod in (
            ('missing_init_str', build(drop_init_str=True)[0]),
            ('missing_done_store', build(drop_done_store=True)[0]),
            ('missing_done_store_non_shrink', build(shrink_wrapped_init=False, drop_done_store=True)[0]),
            ('done_store_wrong_object', build(done_store_base=20)[0]),
            ('done_store_wrong_object_non_shrink', build(shrink_wrapped_init=False, done_store_base=20)[0]),
            ('done_store_cleared_wzr', build(done_store_reg=31)[0]),
            ('done_store_cleared_wzr_wrong_object', build(done_store_base=20, done_store_reg=31)[0]),
            ('done_store_cleared_wzr_non_shrink', build(shrink_wrapped_init=False, done_store_base=20, done_store_reg=31)[0]),
            ('done_store_cleared_mov_zero', build(done_store_val_zero=True)[0]),
            ('done_store_x0_after_call', build(done_skip_save_this=True, done_bl_before_store=True, done_store_base=0)[0]),
            ('mismatched_is_done', build(bad_is_done=True)[0]),
            ('missing_start_call', build(drop_start_after_create=True)[0]),
            ('missing_scene_store', build(drop_scene_store=True)[0]),
            ('null_scene_store_xzr', build(scene_store_reg=31)[0]),
            ('null_scene_store_mov_zero', build(scene_store_val_zero=True)[0]),
            ('scene_store_cleared_after', build(clear_scene_after=True)[0]),
        ):
            with self.subTest(label=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)

    def test_idtech_offline_blas_locator(self):
        import struct
        from capstone import CS_ARCH_ARM64, CS_MODE_ARM, Cs
        import engine_patches
        import nso_asm
        from nso_match import MatchError

        rule, = [
            r for r in engine_patches.MATCH_CUTS['main']
            if r.get('locate') is engine_patches._locate_idtech_offline_blas
        ]
        locate = rule['locate']
        str_va = 0x3040
        cvar_va = 0x4020
        prev_cvar_va = 0x4080
        init_callee = 0x100
        init_fn = 0x200
        reader_fn = 0x400
        second_fn = 0x500

        def ldr64(rt, rn, off):
            return 0xf9400000 | ((off // 8) << 10) | (rn << 5) | rt

        def ldr32(rt, rn, off):
            return 0xb9400000 | ((off // 4) << 10) | (rn << 5) | rt

        def cbz_w(rt, disp_words):
            return 0x34000000 | ((disp_words & 0x7ffff) << 5) | rt

        def cbz_x(rt, disp_words):
            return 0xb4000000 | ((disp_words & 0x7ffff) << 5) | rt

        def mov_x(rd, rm):
            return 0xaa0003e0 | (rm << 16) | rd

        def mov_w(rd, rm):
            return 0x2a0003e0 | (rm << 16) | rd

        def build(init_words, reader_words, *, extra_fns=()):
            cw = [
                (init_callee, [0xd65f03c0]),
                (init_fn, init_words),
                (reader_fn, reader_words),
                *extra_fns,
            ]
            funcs = {addr: addr + len(ws) * 4 for addr, ws in cw}
            mod = _synth_module(
                funcs=funcs,
                code_writes=cw,
                ro_writes=[(str_va, b'r_accelerationStructureEnableOfflineKiwi\x00')],
                text_end=0x2000,
                img_size=0x6000,
            )
            mod.md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
            mod.md.detail = True
            return mod

        def canonical_init():
            return [
                _adrp_enc(0, init_fn, cvar_va),
                _add_imm_enc(0, 0, cvar_va & 0xfff),
                _adrp_enc(1, init_fn + 8, str_va),
                _add_imm_enc(1, 1, str_va & 0xfff),
                nso_asm.BL(init_fn + 16, init_callee),
                0xd65f03c0,
            ]

        def canonical_reader(reg=2, base=reader_fn, gap1=(), gap2=()):
            ws = [_adrp_enc(reg, base, cvar_va), *gap1]
            ws.append(ldr64(reg, reg, cvar_va & 0xfff))
            ws.extend(gap2)
            val_off = len(ws) * 4
            ws.extend([ldr32(reg, reg, 8), cbz_w(reg, 1), 0xd65f03c0])
            return ws, val_off

        # Positive 1: canonical x0-before-x1, x1-before-x0, interleaved adrp/add, and adjacent previous CVar init across bl.
        inits_ok = {
            'x0_before_x1': canonical_init(),
            'x1_before_x0': [
                _adrp_enc(8, init_fn, str_va),
                _add_imm_enc(1, 8, str_va & 0xfff),
                _adrp_enc(8, init_fn + 8, cvar_va),
                _add_imm_enc(0, 8, cvar_va & 0xfff),
                nso_asm.BL(init_fn + 16, init_callee),
                0xd65f03c0,
            ],
            'interleaved': [
                _adrp_enc(8, init_fn, cvar_va),
                _adrp_enc(1, init_fn + 4, str_va),
                _add_imm_enc(1, 1, str_va & 0xfff),
                _add_imm_enc(0, 8, cvar_va & 0xfff),
                nso_asm.BL(init_fn + 16, init_callee),
                0xd65f03c0,
            ],
            'adjacent_prev_cvar_across_bl': [
                _adrp_enc(0, init_fn, prev_cvar_va),
                _add_imm_enc(0, 0, prev_cvar_va & 0xfff),
                nso_asm.BL(init_fn + 8, init_callee),
                _adrp_enc(1, init_fn + 12, str_va),
                _add_imm_enc(1, 1, str_va & 0xfff),
                _adrp_enc(0, init_fn + 20, cvar_va),
                _add_imm_enc(0, 0, cvar_va & 0xfff),
                nso_asm.BL(init_fn + 28, init_callee),
                0xd65f03c0,
            ],
        }
        r_ok, val_off = canonical_reader(
            reg=2,
            gap1=[mov_x(9, 10)],
            gap2=[mov_x(11, 12), cbz_x(2, 3)],
        )
        for label, init_ws in inits_ok.items():
            with self.subTest(pos=label):
                mod = build(init_ws, r_ok)
                cuts = mod.match_patch(rule)
                self.assertEqual(len(cuts), 1)
                self.assertEqual(cuts[0][0], reader_fn + val_off)
                self.assertEqual(cuts[0][1], struct.pack('<I', ldr32(2, 2, 8)).hex())
                self.assertEqual(cuts[0][2], struct.pack('<I', 0x52800002).hex())

        # Positive 2: a valid reader and a clobbered unrelated load in the same binary -> only the valid reader is patched.
        bad_reader, _ = canonical_reader(reg=2, base=second_fn, gap2=[mov_x(2, 3)])
        mod_mixed = build(canonical_init(), r_ok, extra_fns=[(second_fn, bad_reader)])
        cuts_mixed = mod_mixed.match_patch(rule)
        self.assertEqual([c[0] for c in cuts_mixed], [reader_fn + val_off])

        # Fail-closed Search 2 cases: broken register provenance, control flow, interior branch targets, or xzr/sp.
        reader_bad_cases = {
            'mov_x2_x3_before_ldr32': canonical_reader(reg=2, gap2=[mov_x(2, 3)])[0],
            'mov_w2_w3_before_ldr32': canonical_reader(reg=2, gap2=[mov_w(2, 3)])[0],
            'mov_x2_x3_before_ldr64': canonical_reader(reg=2, gap1=[mov_x(2, 3)])[0],
            'post_index_writeback_before_ldr32': canonical_reader(reg=2, gap2=[0xf8408443])[0],  # ldr x3, [x2], #8
            'bl_before_ldr64_callee_saved': canonical_reader(reg=19, gap1=[nso_asm.BL(reader_fn + 4, init_callee)])[0],
            'bl_before_ldr32_callee_saved': canonical_reader(reg=19, gap2=[nso_asm.BL(reader_fn + 8, init_callee)])[0],
            'uncond_b_before_ldr32': canonical_reader(reg=2, gap2=[_branch_enc(0x14000000, reader_fn + 8, reader_fn + 24)])[0],
            'ret_before_ldr32': canonical_reader(reg=2, gap2=[0xd65f03c0])[0],
            'xzr_sp_reg31': canonical_reader(reg=31)[0],
            'branch_target_at_ldr64': [
                cbz_w(0, 2),  # jumps to ldr64 at +8
                _adrp_enc(2, reader_fn + 4, cvar_va),
                ldr64(2, 2, cvar_va & 0xfff),
                ldr32(2, 2, 8),
                cbz_w(2, 1),
                0xd65f03c0,
            ],
            'branch_target_at_ldr32': [
                cbz_w(0, 3),  # jumps to ldr32 at +12
                _adrp_enc(2, reader_fn + 4, cvar_va),
                ldr64(2, 2, cvar_va & 0xfff),
                ldr32(2, 2, 8),
                cbz_w(2, 1),
                0xd65f03c0,
            ],
        }
        for label, bad_reader_ws in reader_bad_cases.items():
            with self.subTest(bad_reader=label):
                with self.assertRaises(MatchError):
                    locate(build(canonical_init(), bad_reader_ws))

        # Fail-closed Search 1 cases: broken provenance, cross-call bleed, clobbered x0/x1, interior target, or xzr/sp.
        init_bad_cases = {
            'mov_clobbers_r0_before_add_x0': [
                _adrp_enc(8, init_fn, cvar_va),
                mov_x(8, 3),
                _add_imm_enc(0, 8, cvar_va & 0xfff),
                _adrp_enc(1, init_fn + 12, str_va),
                _add_imm_enc(1, 1, str_va & 0xfff),
                nso_asm.BL(init_fn + 20, init_callee),
                0xd65f03c0,
            ],
            'bl_between_x0_and_x1': [
                _adrp_enc(0, init_fn, prev_cvar_va),
                _add_imm_enc(0, 0, prev_cvar_va & 0xfff),
                nso_asm.BL(init_fn + 8, init_callee),
                _adrp_enc(1, init_fn + 12, str_va),
                _add_imm_enc(1, 1, str_va & 0xfff),
                nso_asm.BL(init_fn + 20, init_callee),
                0xd65f03c0,
            ],
            'x0_clobbered_by_str_adrp': [
                _adrp_enc(0, init_fn, cvar_va),
                _add_imm_enc(0, 0, cvar_va & 0xfff),
                _adrp_enc(0, init_fn + 8, str_va),
                _add_imm_enc(1, 0, str_va & 0xfff),
                nso_asm.BL(init_fn + 16, init_callee),
                0xd65f03c0,
            ],
            'r0_xzr_sp': [
                _adrp_enc(31, init_fn, cvar_va),
                _add_imm_enc(0, 31, cvar_va & 0xfff),
                _adrp_enc(1, init_fn + 8, str_va),
                _add_imm_enc(1, 1, str_va & 0xfff),
                nso_asm.BL(init_fn + 16, init_callee),
                0xd65f03c0,
            ],
            'r_str_xzr_sp': [
                _adrp_enc(0, init_fn, cvar_va),
                _add_imm_enc(0, 0, cvar_va & 0xfff),
                _adrp_enc(31, init_fn + 8, str_va),
                _add_imm_enc(1, 31, str_va & 0xfff),
                nso_asm.BL(init_fn + 16, init_callee),
                0xd65f03c0,
            ],
            'branch_target_at_add_x0': [
                cbz_w(9, 2),  # jumps to add x0 at +8
                _adrp_enc(0, init_fn + 4, cvar_va),
                _add_imm_enc(0, 0, cvar_va & 0xfff),
                _adrp_enc(1, init_fn + 12, str_va),
                _add_imm_enc(1, 1, str_va & 0xfff),
                nso_asm.BL(init_fn + 20, init_callee),
                0xd65f03c0,
            ],
        }
        for label, bad_init_ws in init_bad_cases.items():
            with self.subTest(bad_init=label):
                with self.assertRaises(MatchError):
                    locate(build(bad_init_ws, r_ok))

    def test_unity_fmod_output_stream_double_start_locator(self):
        import engine_patches
        import nso_asm
        from nso_match import MatchError

        rules = [
            r for r in engine_patches.MATCH_CUTS['main']
            if r.get('locate') is engine_patches._locate_unity_fmod_output_stream_double_start
        ]
        self.assertEqual(len(rules), 1)
        rule = rules[0]
        locate = rule['locate']

        open_sym = '_ZN2nn5audio16OpenOutputStreamEPNS0_16OutputStreamTypeEPvmRKNS0_15AudioDeviceNameERKNS0_12StreamFormatEi'
        state_sym = '_ZN2nn5audio20GetOutputStreamStateEPKNS0_16OutputStreamTypeE'
        start_sym = '_ZN2nn5audio17StartOutputStreamEPNS0_16OutputStreamTypeE'

        open_plt, state_plt, start_plt = 0x100, 0x120, 0x140
        poll_fn, other_fn = 0x300, 0x340
        cb_fn, init_fn, init2_fn = 0x400, 0x500, 0x600
        mov_w0_wzr = 0x2a1f03e0
        cmp_w0_1 = 0x7100041f
        bne_12 = 0x54000061
        ret = 0xd65f03c0

        def build(*, init_ws=None, cb_ws=None, extra_init_ws=None, drop_import=None,
                  init_poll=poll_fn, cb_poll=poll_fn, cb_tail=True, reg_setup_stream=None,
                  reg_setup_poll=None, init_ret_zero=True, ext_branch_to_interior=False):
            if reg_setup_stream is None:
                reg_setup_stream = nso_asm.MOVX(0, 21)
            if reg_setup_poll is None:
                reg_setup_poll = nso_asm.MOVX(0, 19)
            if init_ws is None:
                # 0x00: optional external branch into interior (+0x18) or nop
                # 0x04: bl OpenOutputStream
                # 0x08: bl GetOutputStreamState  (cut start, +0x08)
                # 0x0c: cmp w0, #1
                # 0x10: b.ne +0xc
                # 0x14: mov x0, x21
                # 0x18: bl StartOutputStream
                # 0x1c: mov x0, x19
                # 0x20: bl poll_fn
                # 0x24: mov w0, wzr
                # 0x28: ret
                head = nso_asm.BEQ(init_fn, init_fn + 0x18) if ext_branch_to_interior else nso_asm.NOP
                init_ws = [
                    head,
                    nso_asm.BL(init_fn + 0x04, open_plt),
                    nso_asm.BL(init_fn + 0x08, state_plt),
                    cmp_w0_1,
                    bne_12,
                    reg_setup_stream,
                    nso_asm.BL(init_fn + 0x18, start_plt),
                    reg_setup_poll,
                    nso_asm.BL(init_fn + 0x20, init_poll),
                    mov_w0_wzr if init_ret_zero else nso_asm.NOP,
                    ret,
                ]
            if cb_ws is None:
                cb_branch = (nso_asm.B if cb_tail else nso_asm.BL)(cb_fn + 0x20, cb_poll)
                cb_ws = [
                    nso_asm.BL(cb_fn + 0x00, state_plt),
                    cmp_w0_1,
                    bne_12,
                    nso_asm.MOVX(0, 20),
                    nso_asm.BL(cb_fn + 0x10, start_plt),
                    nso_asm.MOVX(0, 19),
                    nso_asm.NOP,
                    nso_asm.NOP,
                    cb_branch,
                    ret,
                ]
            funcs = {
                poll_fn: poll_fn + 8,
                other_fn: other_fn + 8,
                cb_fn: cb_fn + 4 * len(cb_ws),
                init_fn: init_fn + 4 * len(init_ws),
            }
            code_writes = [
                (poll_fn, [nso_asm.NOP, ret]),
                (other_fn, [nso_asm.NOP, ret]),
                (cb_fn, cb_ws),
                (init_fn, init_ws),
            ]
            if extra_init_ws is not None:
                funcs[init2_fn] = init2_fn + 4 * len(extra_init_ws)
                code_writes.append((init2_fn, extra_init_ws))
            imps = [(open_plt, open_sym), (state_plt, state_sym), (start_plt, start_sym)]
            if drop_import is not None:
                imps = [p for p in imps if p[1] != drop_import]
            return _synth_module(funcs=funcs, code_writes=code_writes, imports=imps)

        # Canonical Unity 6000.0 layout matches and cuts the 7 premature start instructions (5 + 2).
        mod = build()
        start, cuts = locate(mod)
        self.assertEqual(start, init_fn)
        self.assertEqual(len(cuts), 2)
        self.assertEqual((cuts[0][0], len(bytes.fromhex(cuts[0][1])), cuts[0][2]), (0x08, 20, '1f2003d5' * 5))
        self.assertEqual((cuts[1][0], len(bytes.fromhex(cuts[1][1])), cuts[1][2]), (0x1c, 8, '1f2003d5' * 2))
        matched = mod.match(rule)
        self.assertEqual([(o, n) for o, _, n, _ in matched], [
            (init_fn + 0x08, '1f2003d5' * 5),
            (init_fn + 0x1c, '1f2003d5' * 2),
        ])

        # Register / addressing variation (`add x0, x19, #0x38`, non-tail `bl` in startCallback).
        mod_var = build(
            reg_setup_stream=_add_imm_enc(0, 22, 0x3b8),
            reg_setup_poll=nso_asm.MOVX(0, 20),
            cb_tail=False,
        )
        start_v, cuts_v = locate(mod_var)
        self.assertEqual(start_v, init_fn)
        self.assertEqual([(c[0], c[2]) for c in cuts_v], [(0x08, '1f2003d5' * 5), (0x1c, '1f2003d5' * 2)])

        # Fail-closed cases: Unity 6000.3 fixed build (no StartOutputStream in init), mismatched target,
        # missing mov w0, wzr, external branch into cut interior, missing import, or duplicate init match.
        fixed_init = [nso_asm.NOP, nso_asm.BL(init_fn + 0x04, open_plt), mov_w0_wzr, ret]
        dup_init = [
            nso_asm.NOP,
            nso_asm.BL(init2_fn + 0x04, open_plt),
            nso_asm.BL(init2_fn + 0x08, state_plt),
            cmp_w0_1,
            bne_12,
            nso_asm.MOVX(0, 21),
            nso_asm.BL(init2_fn + 0x18, start_plt),
            nso_asm.MOVX(0, 19),
            nso_asm.BL(init2_fn + 0x20, poll_fn),
            mov_w0_wzr,
            ret,
        ]
        bad_cases = {
            'unity_6000_3_fixed': build(init_ws=fixed_init),
            'different_poll_target': build(cb_poll=other_fn),
            'missing_mov_w0_wzr': build(init_ret_zero=False),
            'external_branch_into_interior': build(ext_branch_to_interior=True),
            'missing_open_import': build(drop_import=open_sym),
            'duplicate_init_match': build(extra_init_ws=dup_init),
        }
        for label, bad_mod in bad_cases.items():
            with self.subTest(bad=label):
                with self.assertRaises(MatchError):
                    locate(bad_mod)


if __name__ == '__main__':
    unittest.main()
