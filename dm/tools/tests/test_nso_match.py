"""Function patch recognition through real AArch64 code and synthetic unwind tables.
No game files. Relocation is accepted; changed logic, callees, ambiguity and wrong
profile/module selection are refused through the rewriter's actual registry code.
A patch of several functions applies whole or not at all; the rewriter lists what an
unregistered build kept, and the NSP script reports it.
"""
import ast
import contextlib
import copy
import glob
import importlib.util
import io
import os
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
from nso_asm import ADRP, ADDI, B, NOP
from nso_match import Image, MatchError, locator_searches, resolve, validate

MOV = 0xaa1703e0  # mov x0, x23
ADD = 0x914012e0  # add x0, x23, #0x4000
RET = 0xd65f03c0


def image(functions):
    """A MOD0 and .eh_frame_hdr describing the supplied functions."""
    out = bytearray(0x4000)
    struct.pack_into('<I', out, 4, 0x20)
    out[0x20:0x24] = b'MOD0'
    struct.pack_into('<ii', out, 0x30, 0x3000 - 0x20, 0x300c + len(functions) * 8 - 0x20)
    out[0x3000:0x3004] = bytes((1, 0x1b, 3, 0x3b))
    struct.pack_into('<iI', out, 0x3004, 0x3200 - 0x3004, len(functions))
    # A zR CIE with pcrel/sdata4 PCs and four-byte lengths.
    struct.pack_into('<II', out, 0x3200, 16, 0)
    out[0x3208:0x3211] = b'\x01zR\0\x04\x78\x1e\x01\x1b'
    for i, (start, words) in enumerate(sorted(functions.items())):
        struct.pack_into('<' + 'I' * len(words), out, start, *words)
        fde = 0x3240 + i * 24
        struct.pack_into('<ii', out, 0x300c + i * 8, start - 0x3000, fde - 0x3000)
        struct.pack_into('<IIiI', out, fde, 16, fde + 4 - 0x3200, start - (fde + 8), len(words) * 4)
    return out


def caller(start, target, data=0x2200):
    return [ADRP(8, start, data), ADDI(8, 8, data & 0xfff), MOV,
            B(start + 12, target) | 0x80000000, 0x54000040, NOP, RET]  # bl; b.eq +8


def imported(name, plt=0x1800, slot=0x2500):
    out = image({0x100: caller(0x100, plt)})
    struct.pack_into('<i', out, 0x24, 0x2100 - 0x20)
    for i, (tag, value) in enumerate(((20, 7), (23, 0x2200), (2, 24), (6, 0x2300), (5, 0x2400), (0, 0))):
        struct.pack_into('<qQ', out, 0x2100 + i * 16, tag, value)
    struct.pack_into('<QQq', out, 0x2200, slot, (1 << 32) | 1026, 0)
    struct.pack_into('<I', out, 0x2318, 1)
    data = b'\0' + name.encode() + b'\0'; out[0x2400:0x2400 + len(data)] = data
    lo = slot & 0xfff
    struct.pack_into('<4I', out, plt, ADRP(16, plt, slot), 0xf9400211 | (lo // 8) << 10, ADDI(16, 16, lo), 0xd61f0220)
    return out


def two_callers(name):
    out = imported(name)
    return image_with(out, 0x800, caller(0x800, 0x1800), keep=0x100)


def image_with(img, start, words, keep=None):
    """img (from imported()) with its function replaced by words at start, or with a second function there (keep: the first one's start)"""
    out = image({**({keep: caller(keep, 0x1800)} if keep else {}), start: words})
    out[0x2000:0x3000] = img[0x2000:0x3000]   # the dynamic table, relocations, symbols and names
    out[0x1800:0x1810] = img[0x1800:0x1810]   # the PLT entry
    struct.pack_into('<i', out, 0x24, 0x2100 - 0x20)
    return out


def patch_registry_code():
    """Compile the rewriter's registry and cut application for the synthetic images."""
    source = TOOLS / 'patch_nso.py'
    body = ast.parse(source.read_text()).body

    def assignment(name):
        return next(i for i, node in enumerate(body)
                    if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == name)

    # Timing-page allocation depends on the NSO layout, exercised by the CLI tests.
    registry = body[assignment('SHARED'):assignment('HAS_FRAME_STEP')]
    cuts = body[assignment('ALIAS_APPLIED'):assignment('KEYS')]
    return compile(ast.Module(body=registry + cuts, type_ignores=[]), str(source), 'exec')


class Matching(unittest.TestCase):
    def setUp(self):
        self.original = image({0x100: caller(0x100, 0x500), 0x500: [0xd2800020, RET]})
        self.rule = Image(self.original, 0x2000).recipe(0x108, 'e00317aa', 'e0124091', 'heap')

    def test_locator_searches(self):
        module = SimpleNamespace(image=b'\xff' + bytes(23), text_end=20, functions={12: 20, 4: 8})
        fn_of, scan_words = locator_searches(module)
        # The first byte match is unaligned. Aligned matches overlap, including one in the unwind gap.
        self.assertEqual(scan_words((0, 0)), [4, 8, 12])
        self.assertEqual([fn_of(pc) for pc in (0, 4, 8, 12, 16, 20)],
                         [None, (4, 8), None, (12, 20), (12, 20), None])

    def test_relocated_function_callee_and_data_addresses(self):
        new = image({0x800: caller(0x800, 0x1200, 0x2980), 0x1200: [0xd2800020, RET]})
        before = bytes(new)
        cuts = resolve(new, 0x2000, [self.rule], lambda _: None)
        self.assertEqual(cuts[0][:3], (0x808, 'e00317aa', 'e0124091'))
        self.assertEqual(bytes(new), before)  # selection never writes partially verified patches

    def test_changed_logic_and_callee_are_not_matches(self):
        for off, word in ((0x108, 0xaa1603e0), (0x110, 0x54000020), (0x500, 0xd2800040)):
            with self.subTest(off=hex(off)):
                changed = bytearray(self.original); struct.pack_into('<I', changed, off, word)
                with self.assertRaisesRegex(MatchError, '0 matching'):
                    Image(changed, 0x2000).match(self.rule)

    def test_data_check_can_reject_matching_code(self):
        def check(module, start):
            self.assertEqual(start, 0x100)
            if module.image[0x2200] != 1:
                raise MatchError('unexpected data')

        rule = dict(self.rule, check=check)
        with self.assertRaisesRegex(MatchError, 'unexpected data'):
            Image(self.original, 0x2000).match(rule)
        self.original[0x2200] = 1
        self.assertEqual(Image(self.original, 0x2000).match(rule)[0][0], 0x108)

    def test_call_redirected_to_different_function(self):
        changed = image({0x100: caller(0x100, 0x600), 0x500: [0xd2800020, RET], 0x600: [0xd2800040, RET]})
        with self.assertRaisesRegex(MatchError, '0 matching'): Image(changed, 0x2000).match(self.rule)

    def test_import_identity_survives_relocation_but_not_redirection(self):
        old = Image(imported('allocate'), 0x2000)
        rule = old.recipe(0x108, 'e00317aa', 'e0124091', 'heap')
        moved = Image(imported('allocate', plt=0x1900, slot=0x2800), 0x2000)
        self.assertEqual(moved.match(rule)[0][0], 0x108)
        with self.assertRaisesRegex(MatchError, '0 matching'):
            Image(imported('free'), 0x2000).match(rule)

    def test_system_call_wrapper_is_identified_by_its_number(self):
        # the SDK's svc wrappers have no unwind entry: `svc #n; ret` stands for call n, and another number is another callee
        def module(svc, at=0x500):
            out = image({0x100: caller(0x100, at)})
            struct.pack_into('<2I', out, at, 0xd4000001 | svc << 5, RET)
            return out
        rule = Image(module(0x2c), 0x2000).recipe(0x108, 'e00317aa', 'e0124091', 'heap')
        self.assertEqual(Image(module(0x2c, 0x700), 0x2000).match(rule)[0][0], 0x108)
        with self.assertRaisesRegex(MatchError, '0 matching'): Image(module(0x2d), 0x2000).match(rule)
        longer = module(0x2c); struct.pack_into('<I', longer, 0x504, NOP)   # not a bare wrapper: no identity, no match
        with self.assertRaisesRegex(MatchError, 'no verified boundary'): Image(longer, 0x2000).fingerprint(0x100)

    def test_address_register_clobbers_preserve_member_offsets(self):
        for reg, move in ((8, 0x2a0003e8), (29, 0xaa0003fd)):
            words = [ADRP(reg, 0x100, 0x2000), move, 0xf9400000 | (reg << 5) | (8 << 10), MOV, RET]
            old = image({0x100: words})
            rule = Image(old, 0x2000).recipe(0x10c, 'e00317aa', 'e0124091', 'heap')
            words[2] += 1 << 10  # changed field offset after the address was overwritten
            with self.assertRaisesRegex(MatchError, '0 matching'):
                Image(image({0x100: words}), 0x2000).match(rule)

    def test_internal_adr_target_is_not_normalized(self):
        old = image({0x100: [MOV, 0x10000040, NOP, RET]})  # adr x0, function+12
        rule = Image(old, 0x2000).recipe(0x100, 'e00317aa', 'e0124091', 'heap')
        new = image({0x100: [MOV, 0x10000020, NOP, RET]})  # adr x0, function+8
        with self.assertRaisesRegex(MatchError, '0 matching'): Image(new, 0x2000).match(rule)

    def test_ambiguous_function_and_missing_callee_boundary(self):
        duplicate = image({0x100: caller(0x100, 0x500), 0x800: caller(0x800, 0x500), 0x500: [0xd2800020, RET]})
        with self.assertRaisesRegex(MatchError, '2 matching'): Image(duplicate, 0x2000).match(self.rule)
        missing = image({0x100: caller(0x100, 0x500)})
        with self.assertRaisesRegex(MatchError, '0 matching'): Image(missing, 0x2000).match(self.rule)

    def test_called_by_identifies_one_of_two_identical_callees(self):
        leaf = [0x52800020, RET]
        init = [0x52800080, RET]
        original = image({0x100: caller(0x100, 0x500), 0x500: leaf, 0x600: leaf, 0x700: init})
        parsed = Image(original, 0x2000)
        clock: dict[str, object] = dict(size=8, fingerprints=[parsed.fingerprint(0x500)], cuts=[(0, '20008052', '40008052', 'clock')])
        with self.assertRaisesRegex(MatchError, '2 matching'):
            parsed.match(dict(clock, name='clock'))

        clock['called_by'] = dict(size=28, fingerprints=[parsed.fingerprint(0x100)], call=12)
        startup = dict(size=8, fingerprints=[parsed.fingerprint(0x700)], cuts=[(0, '80008052', '60008052', 'startup')])
        rule = dict(name='rate', functions=[startup, clock])
        moved = image({0x800: caller(0x800, 0x1200), 0x1200: leaf, 0x1400: leaf, 0x1600: init})
        self.assertEqual([cut[0] for cut in Image(moved, 0x2000).match_patch(rule)], [0x1600, 0x1200])

        # A changed callee invalidates the caller fingerprint, so the startup cut is withheld as well.
        struct.pack_into('<I', moved, 0x1200, 0x52800040)
        self.assertEqual(resolve(moved, 0x2000, [rule], lambda _: None), [])

    def test_original_bytes_still_required(self):
        rule = copy.deepcopy(self.rule); rule['cuts'][0] = (8, '00000000', 'e0124091', 'heap')
        with self.assertRaisesRegex(MatchError, 'original bytes differ'): Image(self.original, 0x2000).match(rule)

    def test_relocations_in_replacement_are_rejected(self):
        for w in (B(0, 0x1000), ADRP(0, 0, 0x1000), 0x58000020):
            rule = copy.deepcopy(self.rule); rule['cuts'][0] = (8, 'e00317aa', struct.pack('<I', w).hex(), 'heap')
            with self.assertRaisesRegex(ValueError, 'PC-relative'): validate(rule)

    def test_replacement_branches_must_stay_inside_the_function(self):
        def cut(w): return (8, 'e00317aa', struct.pack('<I', w).hex(), 'heap')
        for target in (-8, 16):  # the function's first instruction and its last, from the cut at +8
            rule = copy.deepcopy(self.rule); rule['cuts'][0] = cut(B(0, target)); validate(rule)
        for target in (-12, 20):  # before the function and just past it
            rule = copy.deepcopy(self.rule); rule['cuts'][0] = cut(B(0, target))
            with self.assertRaisesRegex(ValueError, 'PC-relative'): validate(rule)
        # The second word of a replacement counts from its own place
        rule = copy.deepcopy(self.rule); rule['cuts'][0] = (8, 'e00317aa' + '00000014', struct.pack('<II', NOP, B(0, 16)).hex(), 'heap')
        with self.assertRaisesRegex(ValueError, 'PC-relative'): validate(rule)

    def test_trap_word_is_read_and_fingerprinted(self):
        words = caller(0x100, 0x500)
        def fingerprint(callee): return Image(image({0x100: words, 0x500: callee}), 0x2000).fingerprint(0x100)
        trapped = fingerprint([0xd2800020, RET, 0xe7ffdefe])
        self.assertNotEqual(trapped, fingerprint([0xd2800020, RET, 0xd4200000]))   # the word itself counts, not the brk it is read as
        with self.assertRaisesRegex(MatchError, 'undecodable'): fingerprint([0xd2800020, RET, 0xffffffff])  # any other undecodable word still refuses

    def test_no_boundaries_and_ambiguous_match_are_reported(self):
        for img in (bytearray(0x40), image({0x100: [RET]})):
            messages = []
            self.assertEqual(resolve(img, len(img), [self.rule], messages.append), [])
            self.assertTrue(messages[0].startswith('[RED] '))

    def test_frame_step_rule_locates_its_function_or_nothing(self):
        # MATCH_FRAME_STEP: the stub gets the start of the one matching function, wherever the build put it; none or two give a red line and no stub
        from nso_match import locate_stub
        stub = dict(name='step', size=self.rule['size'], fingerprints=self.rule['fingerprints'], stub=lambda ctx: None)
        moved = image({0x800: caller(0x800, 0x1200, 0x2980), 0x1200: [0xd2800020, RET]})
        messages = []
        self.assertEqual(locate_stub(moved, 0x2000, [stub], messages.append), (stub, 0x800, {}, None))
        self.assertFalse([m for m in messages if m.startswith('[RED]')], messages)
        # others: more functions the stub patches, found the same way; one that does not match is left out with a red line, the frame step itself still goes in
        leaf = Image(moved, 0x2000).fingerprint(0x1200)
        found = dict(stub, others={'leaf': dict(size=8, fingerprints=[leaf]), 'gone': dict(size=12, fingerprints=[leaf])})
        messages = []
        self.assertEqual(locate_stub(moved, 0x2000, [found], messages.append), (found, 0x800, {'leaf': 0x1200, 'gone': None}, None))
        self.assertEqual([m for m in messages if m.startswith('[RED]')], ["[RED] frame step 'step': gone left out: 0 matching functions (need exactly one)"])
        with self.assertRaisesRegex(ValueError, 'needs size and fingerprints'): locate_stub(moved, 0x2000, [dict(stub, others={'leaf': dict(size=8)})], messages.append)
        duplicate = image({0x100: caller(0x100, 0x500), 0x800: caller(0x800, 0x500), 0x500: [0xd2800020, RET]})
        for img in (duplicate, image({0x100: [RET]})):
            messages = []
            self.assertIsNone(locate_stub(img, 0x2000, [stub], messages.append))
            self.assertTrue(messages[0].startswith('[RED] frame step'), messages)
        self.assertIsNone(locate_stub(moved, 0x2000, [], messages.append))
        with self.assertRaisesRegex(ValueError, 'one frame step'): locate_stub(moved, 0x2000, [stub, dict(stub, name='other')], messages.append)
        with self.assertRaisesRegex(ValueError, 'stub'): locate_stub(moved, 0x2000, [dict(stub, stub=None)], messages.append)
        with self.assertRaisesRegex(ValueError, 'name, size'): locate_stub(moved, 0x2000, [dict(stub, cuts=[])], messages.append)

    def test_fingerprinted_finder_rechecks_relocated_data(self):
        from loader_census import addimm, adrp
        from nso_match import locate_stub, locate_stubs

        def find(fn):
            page = adrp(fn.words[0], fn.start)
            low = addimm(fn.words[1])
            if page is None or low is None:
                raise MatchError('different clock access')
            data = page[1] + low[2]
            if fn.module.image[data] != 7:
                raise MatchError('different clock layout')
            return data

        rule = dict(name='clock', size=self.rule['size'], fingerprints=self.rule['fingerprints'],
                    find=find, stub=lambda ctx: None, reviewed=[0x2200])
        for start, target, data in ((0x100, 0x500, 0x2200), (0x800, 0x1200, 0x2980)):
            with self.subTest(start=start):
                img = image({start: caller(start, target, data), target: [0xd2800020, RET]})
                img[data] = 7
                log = []
                expected = (rule, start, {}, data)
                self.assertEqual(locate_stub(img, 0x2000, [rule], log.append), expected)
                self.assertEqual(locate_stubs(img, 0x2000, [rule], log.append), [expected])
                img[data] = 6
                self.assertIsNone(locate_stub(img, 0x2000, [rule], log.append))
                self.assertIn('different clock layout', log[-1])

    def test_frame_step_alternative_implementations_resolve_only_their_own_others(self):
        # Multiple same-name implementations (e.g. two game builds): only the matched one's others are located, with no red lines for the other build's extras; none or two matches fail closed
        from nso_match import locate_stub
        alt_words = [ADRP(8, 0x900, 0x2980), ADDI(8, 8, 0x980), NOP, MOV, B(0x910, 0x1200) | 0x80000000, 0x54000040, NOP, RET]
        v1 = image({0x800: caller(0x800, 0x1200, 0x2980), 0x1200: [0xd2800020, RET], 0x1400: [0xd2800060, RET]})
        v0 = image({0x900: alt_words, 0x1200: [0xd2800020, RET]})
        p1, p0 = Image(v1, 0x2000), Image(v0, 0x2000)
        leaf, extra = p1.fingerprint(0x1200), p1.fingerprint(0x1400)
        r1 = dict(name='step', size=28, fingerprints=[p1.fingerprint(0x800)], stub=lambda ctx: None,
                  others={'leaf': dict(size=8, fingerprints=[leaf]), 'extra': dict(size=8, fingerprints=[extra])})
        r0 = dict(name='step', size=32, fingerprints=[p0.fingerprint(0x900)], stub=lambda ctx: None,
                  others={'leaf': dict(size=8, fingerprints=[leaf])})
        for img, want_rule, want_start, want_others in (
            (v1, r1, 0x800, {'leaf': 0x1200, 'extra': 0x1400}),
            (v0, r0, 0x900, {'leaf': 0x1200}),
        ):
            messages = []
            self.assertEqual(locate_stub(img, 0x2000, [r1, r0], messages.append), (want_rule, want_start, want_others, None))
            self.assertFalse([m for m in messages if m.startswith('[RED]')], messages)
        for img, why in (
            (image({0x100: [RET]}), '0 matching'),
            (image({0x800: caller(0x800, 0x1200, 0x2980), 0x900: alt_words, 0x1200: [0xd2800020, RET]}), '2 implementations match'),
        ):
            messages = []
            self.assertIsNone(locate_stub(img, 0x2000, [r1, r0], messages.append))
            self.assertTrue(messages[0].startswith('[RED] frame step') and why in messages[0], messages)

    def test_stub_rule_supports_called_by(self):
        # MATCH_STUBS / MATCH_FRAME_STEP: called_by disambiguates an identical short callee across relocations, with optional others
        from nso_match import locate_stub
        leaf = [0x52800020, RET]
        wait = [0x52800080, RET]
        original = image({0x100: caller(0x100, 0x500), 0x500: leaf, 0x600: leaf, 0x700: wait})
        parsed = Image(original, 0x2000)
        caller_rule = dict(size=28, fingerprints=[parsed.fingerprint(0x100)], call=12)
        rule = dict(
            name='wake', size=8, fingerprints=[parsed.fingerprint(0x500)], stub=lambda ctx: None,
            called_by=caller_rule,
            others={'wait': dict(size=8, fingerprints=[parsed.fingerprint(0x700)])},
        )
        moved = image({0x800: caller(0x800, 0x1200), 0x1200: leaf, 0x1400: leaf, 0x1600: wait})
        messages = []
        self.assertEqual(locate_stub(moved, 0x2000, [rule], messages.append), (rule, 0x1200, {'wait': 0x1600}, None))
        self.assertFalse([m for m in messages if m.startswith('[RED]')], messages)
        # Changing the callee invalidates the caller match and installs nothing.
        struct.pack_into('<I', moved, 0x1200, 0x52800040)
        messages = []
        self.assertIsNone(locate_stub(moved, 0x2000, [rule], messages.append))
        self.assertTrue(messages[0].startswith('[RED] '), messages)
        for bad in (dict(rule, called_by=dict(size=28)), dict(rule, called_by=dict(caller_rule, call=28))):
            with self.assertRaises(ValueError): locate_stub(original, 0x2000, [bad], messages.append)

    def test_locate_stubs_runs_named_groups_without_red_on_misses(self):
        # Engine-wide MATCH_STUBS: independent named groups, alternatives within a group, red=False on non-matching games
        from nso_match import locate_stubs
        fn_a = [0x52800020, RET]
        fn_b = [0x52800040, RET]
        other = [0x52800060, RET]
        img = image({0x100: fn_a, 0x200: fn_b, 0x300: other})
        parsed = Image(img, 0x2000)
        r_a = dict(name='patch-a', size=8, fingerprints=[parsed.fingerprint(0x100)], stub=lambda ctx: None,
                   others={'helper': dict(size=8, fingerprints=[parsed.fingerprint(0x300)])})
        r_a_alt = dict(name='patch-a', size=12, fingerprints=['0' * 64], stub=lambda ctx: None)
        r_miss = dict(name='patch-miss', size=12, fingerprints=['1' * 64], stub=lambda ctx: None)
        r_b = dict(name='patch-b', size=8, fingerprints=[parsed.fingerprint(0x200)], stub=lambda ctx: None)
        messages = []
        got = locate_stubs(img, 0x2000, [r_a, r_a_alt, r_miss, r_b], messages.append, red=False)
        self.assertEqual(got, [(r_a, 0x100, {'helper': 0x300}, None), (r_b, 0x200, {}, None)])
        self.assertFalse([m for m in messages if m.startswith('[RED]')], messages)
        # Missing helper for a matched primary function still reports red.
        img_no_other = image({0x100: fn_a})
        messages = []
        got = locate_stubs(img_no_other, 0x2000, [r_a], messages.append, red=False)
        self.assertEqual(got, [(r_a, 0x100, {'helper': None}, None)])
        self.assertTrue(any(m.startswith('[RED] stub') and 'helper' in m for m in messages), messages)

    def test_anchored_frame_step_finds_the_one_caller_or_nothing(self):
        # an anchored rule: the one function that calls the import, whatever its size or fingerprint, and what its find returned; find refusing, no caller or two give a red
        # line and no stub
        from nso_match import locate_stub
        def find(fn): return fn.calls
        stub = dict(name='step', calls='nn::vi::CreateLayer', find=find, stub=lambda ctx: None, reviewed=[[12]])
        img = imported('nn::vi::CreateLayer')   # the function at 0x100 calls it at +12
        messages = []
        self.assertEqual(locate_stub(img, 0x2000, [stub], messages.append), (stub, 0x100, {}, [12]))
        self.assertFalse([m for m in messages if m.startswith('[RED]')], messages)
        def refuse(fn): raise MatchError('not this code')
        for rule, img, why in ((dict(stub, find=refuse), imported('nn::vi::CreateLayer'), 'not this code'), (stub, imported('nn::vi::Other'), '0 functions call'),
                               (stub, two_callers('nn::vi::CreateLayer'), '2 functions call')):
            messages = []
            self.assertIsNone(locate_stub(img, 0x2000, [rule], messages.append))
            self.assertIn(why, messages[0]); self.assertTrue(messages[0].startswith('[RED] frame step'), messages)
        for bad in (dict(stub, reviewed=[]), dict(stub, size=8), {k: v for k, v in stub.items() if k != 'reviewed'}, dict(stub, find=None)):
            with self.assertRaises(ValueError): locate_stub(img, 0x2000, [bad], messages.append)

    def test_anchored_cut_finds_the_one_caller_and_marks_alias_only(self):
        # An import-anchored MATCH_CUTS rule locates the sole caller of an import, runs find(fn),
        # validates the returned cuts fail-closed, verifies original bytes, and propagates alias_only.
        def find_mov(fn):
            self.assertEqual(fn.calls, [12])
            return [(8, 'e00317aa', 'e0124091', 'anchored cut')]

        rule = dict(name='anchored', calls='allocate_region', find=find_mov, alias_only=True)
        img = imported('allocate_region')
        alias, messages = set(), []
        cuts = resolve(img, 0x2000, [rule], messages.append, alias_only=alias)
        self.assertEqual(cuts, [(0x108, 'e00317aa', 'e0124091', 'anchored cut [function match]')])
        self.assertEqual(alias, {0x108})
        self.assertFalse([m for m in messages if m.startswith('[RED]')], messages)

        # Missing import, ambiguous callers, finder refusal, wrong original bytes, and invalid finder cuts all fail closed.
        def refuse(fn): raise MatchError('pattern mismatch')
        for bad_rule, target_img, why in (
            (rule, imported('other_import'), '0 functions call'),
            (rule, two_callers('allocate_region'), '2 functions call'),
            (dict(rule, find=refuse), img, 'pattern mismatch'),
            (dict(rule, find=lambda fn: [(8, '00000000', 'e0124091', 'wrong')]), img, 'original bytes differ'),
            (dict(rule, find=lambda fn: []), img, 'no cuts'),
            (dict(rule, find=lambda fn: [(0x200, 'e00317aa', 'e0124091', 'oob')]), img, 'invalid function-relative cut'),
            (dict(rule, find=lambda fn: [(8, 'e00317aa', struct.pack('<I', B(0, 0x1000)).hex(), 'far')]), img, 'PC-relative'),
        ):
            alias, messages = set(), []
            self.assertEqual(resolve(target_img, 0x2000, [bad_rule], messages.append, alias_only=alias), [])
            self.assertEqual(alias, set())
            self.assertTrue(messages[0].startswith('[RED] function patch'), messages)
            self.assertIn(why, messages[0])

        for bad in (
            dict(name='', calls='allocate_region', find=find_mov),
            dict(name='anchored', calls='', find=find_mov),
            dict(name='anchored', calls='allocate_region', find=None),
            dict(name='anchored', calls='allocate_region', find=find_mov, size=28),
            dict(name='anchored', calls='allocate_region', find=find_mov, cuts=[]),
            dict(name='multi', functions=[dict(calls='allocate_region', find=find_mov), dict(size=8, fingerprints=['0' * 64], cuts=[(0, '1f2003d5', '1f2003d5', 'nop')])]),
        ):
            with self.assertRaises(ValueError): validate(bad)

    def test_function_view_reads_registers_and_branches(self):
        from nso_match import Function
        img = image({0x100: [0xaa1003e0, 0x1e300a31, 0x54000040, NOP, RET]})   # mov x0,x16; fmul s17,s17,s16; b.eq +8
        fn = Function(Image(img, 0x2000), 0x100, [])
        self.assertEqual(fn.uses({'x16', 'x17', 'v16', 'v17', 'v18'}), {'x16', 'v16', 'v17'})
        self.assertEqual(fn.branch_targets(), {0x110})

    def test_hades2_render_size_checks_its_site(self):
        # Hades II's find (its patches.py): the one 1280x720 pair after the CreateLayer call, once in the text, no branch onto its movk, none of the stub's registers used
        spec = importlib.util.spec_from_file_location('hades2_patches', TOOLS.parent / 'games/0100A00019DE0000/patches.py'); assert spec and spec.loader
        h = importlib.util.module_from_spec(spec); spec.loader.exec_module(h)
        rule, = h.MATCH_FRAME_STEP['main']
        size = [0xd280a008, 0xf2c05a08]   # mov x8,#0x500; movk x8,#0x2d0,lsl #32
        def build(after, before=()):
            img = imported('_ZN2nn2vi11CreateLayerEPPNS0_5LayerEPNS0_7DisplayE')
            words = [*before, *caller(0x100 + 4 * len(before), 0x1800)[:4], *after, RET]   # ... bl CreateLayer at +12 (after before), then the code after it
            return image_with(img, 0x100, words)
        messages = []
        from nso_match import locate_stub
        ok = build([*size, 0xf9000668])   # str x8,[x19,#8]
        got = locate_stub(ok, 0x2000, [rule], messages.append); assert got
        self.assertEqual(got[3], (16, 8))
        for img, why in ((build([0xaa1003e0, *size]), 'uses x16'), (build([*size, *size]), '2 1280x720 sizes in the function'),
                         (build([NOP], before=size), 'does not follow'), (build([*size, 0x54ffffe0]), 'lands on the movk')):   # b.eq back onto the movk
            messages = []
            self.assertIsNone(locate_stub(img, 0x2000, [rule], messages.append))
            self.assertIn(why, messages[0])

    def test_anchored_frame_step_with_others(self):
        # Anchored rules with others locate companion functions all-or-nothing, validating every companion start is a verified unwind function.
        from nso_match import locate_stub
        base = imported('nn::oe::TryPopNotificationMessage')
        img = image({0x100: caller(0x100, 0x1800), 0x400: [MOV, RET]})
        img[0x2000:0x3000] = base[0x2000:0x3000]; img[0x1800:0x1810] = base[0x1800:0x1810]
        struct.pack_into('<i', img, 0x24, 0x2100 - 0x20)
        rule = dict(name='multi', calls='nn::oe::TryPopNotificationMessage', others=('peer',),
                    find=lambda fn: (0, {'peer': 0x400}), stub=lambda ctx: None, reviewed=[0])
        messages = []
        self.assertEqual(locate_stub(img, 0x2000, [rule], messages.append), (rule, 0x100, {'peer': 0x400}, 0))
        self.assertFalse([m for m in messages if m.startswith('[RED]')], messages)
        for bad_find, why in (
            (lambda fn: 0, 'must return'),
            (lambda fn: (0, {}), 'others mismatch'),
            (lambda fn: (0, {'peer': 0x404}), 'not a verified unwind function'),
        ):
            messages = []
            self.assertIsNone(locate_stub(img, 0x2000, [dict(rule, find=bad_find)], messages.append))
            self.assertIn(why, messages[0])
        for bad_others in ((), ('a', 'a'), ('',), {'peer': {}}):
            with self.assertRaises(ValueError): locate_stub(img, 0x2000, [dict(rule, others=bad_others)], messages.append)

    def test_totk_anchored_frame_step(self):
        # Tears of the Kingdom's anchored locator finds all six functions on both 1.4.3 (x24/s10) and 1.4.2 (x25/s9) layouts and fails closed on broken assumptions.
        from nso_match import locate_stub
        spec = importlib.util.spec_from_file_location('totk_patches', TOOLS.parent / 'games/0100F2C0115B6000/patches.py'); assert spec and spec.loader
        totk = importlib.util.module_from_spec(spec); spec.loader.exec_module(totk)
        rule, = totk.MATCH_FRAME_STEP['main']
        base = imported(rule['calls'])

        def build(fade_base=24, fade_dst=10, *, r1=19, r2=22, extra_view=(), step_touch_24=False, fade_branch_mid=False, drop_r2=False, v100_anchor=False, fade_copy=None, fade_copy_swap_cmp=False):
            step_at, read1_at, read2_at, fade_at, swap_at, view_at = 0x300, 0x100, 0x500, 0x700, 0x900, 0xb00
            setter_at, iv_at = 0xd00, 0xd40
            # step: sub sp,#0x60; stp x29,x30,[sp,#0x20]; stp x20,x19,[sp,#0x50]; add x29,sp,#0x20; ldrb w9,[x0,#0x58]; mov x19,x1; mov x20,x0; ldr x8,[x1,#0x118]; ...
            step_w = [
                0xd10183ff, 0xa9027bfd, 0xa9054ff4, 0x910083fd,
                0x39416009, 0xaa0103f3, 0xaa0003f4, 0xf9408c28,
                0x52800788, 0x1ad50d09, 0xb9005289,
                *( [0xb9402408] if step_touch_24 else [NOP] ),
                0xa9454ff4, 0xa9427bfd, 0x910183ff, RET,
            ]
            # read1: calls step right before ldr s0,[xR,#0x250], converts 60.0 / float(fps) * 0.5, calls ANCHOR
            read1_w = [NOP, B(read1_at + 4, 0x1800) | 0x80000000, RET] if v100_anchor else [
                0x91080000 | (r1 << 5), 0xaa0003e1 | (r1 << 16),
                B(read1_at + 8, step_at) | 0x80000000,
                0xbd425000 | (r1 << 5), 0x52a84e08, 0x1e270101,
                0x5e21d800, 0x1e201820, 0x1e2c1001,
                B(read1_at + 36, 0x1800) | 0x80000000, RET,
            ]
            read2_w = [NOP, RET] if drop_r2 else [
                NOP, 0xbd425000 | (r2 << 5), 0x52a84e08, 0x5e21d800, 0x1e270101, 0x1e201820, 0x1e2c1001, RET,
            ]
            fade_w = [
                0xbc5e0001 | (fade_base << 5),
                0x1e202008, 0x1f080400 | fade_dst,
                0x79402808 | (fade_base << 5), 0x121c6d08, 0x79002808 | (fade_base << 5),
                0xbc1e0000 | (fade_base << 5) | fade_dst,
                *( [B(fade_at + 28, fade_at + 8)] if fade_branch_mid else [NOP] ),
                RET,
            ]
            setter_w = [0x7200003f, 0x52800048, 0x1a880508, 0x3902a408, RET]
            iv_w = [0x3942a008, RET]
            swap_w = [0x3940a261, B(swap_at + 4, setter_at) | 0x80000000, B(swap_at + 8, iv_at) | 0x80000000, RET]
            # view: join at +0 (ldr x8,[x0,#8]), view block at +4, ldr x8,[x0,#0x18] at +24, dyn block at +28
            view_w = [
                0xf9400408,
                0x52a8d008, 0x1e250840, 0x1e240861, 0x1e270104, 0x1e241006, 0xf9400c08,
                0xbd402906, 0x1e2608a5, 0x1e260884, B(view_at + 40, view_at),
                *extra_view, RET,
            ]
            functions = {read1_at: read1_w, step_at: step_w, read2_at: read2_w, fade_at: fade_w, swap_at: swap_w, view_at: view_w, setter_at: setter_w, iv_at: iv_w}
            if fade_copy is not None:   # 1.5.0: a second copy of the fade in its caller (x25/s9), after adrp x10; add x10,x10,#fade_copy; cmp x8,x10 (or cmp x10,x8)
                cmp_w = 0xeb08015f if fade_copy_swap_cmp else 0xeb0a011f
                functions[0xe00] = [0x9000000a, 0x9100014a | fade_copy << 10, cmp_w, 0xbc5e0321, 0x1e202008, 0x1f080409, 0x79402b28, 0x121c6d08, 0x79002b28, 0xbc1e0329, NOP, RET]
            img = image(functions)
            img[0x2000:0x3000] = base[0x2000:0x3000]; img[0x1800:0x1810] = base[0x1800:0x1810]
            struct.pack_into('<i', img, 0x24, 0x2100 - 0x20)
            return img

        for label, fade_base, fade_dst, fade_copy, swap_cmp, want_words in (
            ('1.4.3', 24, 10, None, False, (0x785fa308, 0x785f8308, 0x1e21280a, 0x1f08040a)),
            ('1.4.2', 25, 9, None, False, (0x785fa328, 0x785f8328, 0x1e212809, 0x1f080409)),
            ('1.5.0', 24, 10, 0x700, False, (0x785fa308, 0x785f8308, 0x1e21280a, 0x1f08040a, 0x785fa328, 0x785f8328, 0x1e212809, 0x1f080409)),
            ('1.5.0-cmp-swapped', 24, 10, 0x700, True, (0x785fa308, 0x785f8308, 0x1e21280a, 0x1f08040a, 0x785fa328, 0x785f8328, 0x1e212809, 0x1f080409)),
        ):
            with self.subTest(build=label):
                img = build(fade_base, fade_dst, fade_copy=fade_copy, fade_copy_swap_cmp=swap_cmp)
                messages = []
                got = locate_stub(img, 0x2000, [rule], messages.append)
                assert got is not None, messages
                self.assertFalse([m for m in messages if m.startswith('[RED]')], messages)
                _, start, others, found = got
                emitted, puts, pos = [], [], [0x10000]
                def _emit(w, emitted=emitted, pos=pos): emitted.append(w); pos[0] += 4
                def _site(off, orig, img=img): self.assertEqual(img[off:off + len(bytes.fromhex(orig))].hex(), orig)
                def _put(off, words, why, puts=puts): puts.append(off)
                def _here(pos=pos): return pos[0]
                ctx = SimpleNamespace(here=_here, emit=_emit, site=_site, put=_put, state=0x20000, render_scale=0, step_max=0,
                                      base=start, others=others, found=found, capabilities=set())
                totk.stub(ctx)
                self.assertEqual(others['menu fade'], 0x700)
                self.assertEqual(len(puts), 10 if fade_copy else 9)
                self.assertEqual(0xe10 in puts, bool(fade_copy))
                self.assertEqual(ctx.render_scale, 1)
                self.assertNotIn(0x1e2e1008, emitted)   # fade stub must not clobber callee-saved s8
                for w in want_words: self.assertIn(w, emitted)

        for bad_img, why in (
            (build(drop_r2=True), 'second fps-reader'),
            (build(fade_branch_mid=True), 'D-pad menu fade'),
            (build(fade_copy=0x704), 'inlined copies'),   # a second fade that is not a copy of the first
            (build(extra_view=[0x1e2e1010]), 'v7/v16'),
            (build(step_touch_24=True), 'timing +0x24'),
            (build(v100_anchor=True), 'step-call + fps-reader'),
        ):
            messages = []
            self.assertIsNone(locate_stub(bad_img, 0x2000, [rule], messages.append))
            self.assertIn(why, messages[0])

    def test_totk_screen_pick_finalization(self):
        # Tears of the Kingdom's structural screen-pick finalization stub matches both default and reallocated registers and fails closed on broken assumptions.
        from nso_asm import ADRP, ADDI, BL, BLR, LDRX, MOVX, STRX
        from nso_match import locate_stubs
        spec = importlib.util.spec_from_file_location('totk_patches', TOOLS.parent / 'games/0100F2C0115B6000/patches.py'); assert spec and spec.loader
        totk = importlib.util.module_from_spec(spec); spec.loader.exec_module(totk)
        rule, = totk.MATCH_STUBS['main']
        spec2 = importlib.util.spec_from_file_location('totk_sw2_patches', TOOLS.parent / 'games/0400F2C0115B6001/patches.py'); assert spec2 and spec2.loader
        totk_sw2 = importlib.util.module_from_spec(spec2); spec2.loader.exec_module(totk_sw2)
        self.assertEqual(totk_sw2.MATCH_STUBS['main'], [rule])
        self.assertFalse(hasattr(totk_sw2, 'MATCH_FRAME_STEP'))

        def build(*, mc_m=9, mc_f=8, mu_m=8, mu_f=9, im_m=8, im_f=9, im_r=21, im_use_got=True,
                  spr_s=21, reg_r=8, reg_c=1, gmc_s=0, gmc_d=8, gmc_mgr=20, gmc_use_got=True,
                  ren_off=0x128, spm_off=0xb00, fw_h=19, fw_w=20,
                  view_stride=0x158, spu_view_stride=None, mutex_off=0x28, vcnt_off=8, views_off=0x10,
                  list_off=0x120, head_off=0x128, noff_off=0x134, slot_cap_off=0x24,
                  rbbuf_off=0x98, ub_off=0x80, stride_off=0xc0, align_vt_off=0x28, tbl_off=0x10, field0_off=4,
                  spr_add_ub=False, spr_cse_align=False,
                  mu_global=0x3820, mc_branch_bhs=False, drop_mu=False, drop_im=False,
                  drop_spr=False, bad_spr_layout=False, drop_spr_tbl=False, bad_spr_tbl_base=False,
                  drop_spr_deref=False, drop_spr_f0=False, bad_spr_add=False, bad_spr_tbnz=False,
                  bad_spr_align_vcall=False, bad_spr_stride_math=False, bad_spr_stride_src=False, bad_spr_ub=False,
                  drop_reg=False, bad_reg_cap=False, reg_late_mov=False, reg_branch_mov=False,
                  reg_merge_mov=False, reg_xzr_sp=False, reg_post_clobber=False, reg_saved_callee=False,
                  reg_ind_br_merge=False, spr_late_mov=False, bad_spu_layout=False, bad_spu_clobber=False,
                  bad_spm_off=False, bad_gmc_skip=False, bad_gmc_prefix=False, bad_gmc_mgr=False,
                  drop_fw=False, dup_mc=False, mc_split=None):
            mc_at, mu_at, gmc_at, im_at, spr_at = 0x100, 0x300, 0x500, 0x700, 0x900
            reg_at, spu_at, spm_upd_at, ren_upd_at, fw_at = 0xa80, 0xb80, 0xd00, 0xe00, 0xe80
            lock_at, unlock_at = 0xf00, 0xf20
            mc_global, im_got, mgr_global, mgr_got = 0x3820, 0x2800, 0x3880, 0x2880
            if spu_view_stride is None: spu_view_stride = view_stride

            def make_mc(at):
                a, b_reg, c_reg = 11, 10, 12
                loop = [
                    0xf8408400 | (b_reg << 5) | a,                       # ldr xA, [xB], #8
                    0xf9400000 | (a << 5) | a,                           # ldr xA, [xA]
                    0xb9401800 | (a << 5) | a,                           # ldr wA, [xA, #0x18]
                    0x6b00001f | (a << 16) | (mc_m << 5),                # cmp wM, wA
                    0x1a808000 | (a << 16) | (mc_m << 5) | mc_m,         # csel wM, wM, wA, hi
                    0xf1002000 | (c_reg << 5) | c_reg,                   # subs xC, xC, #8
                    0x54ffff41,                                          # b.ne -24
                ]
                if mc_split: loop[-1:] = [mc_split, 0x17fffff9, 0x2a1f03e0 | mc_m]   # 1.5.0: b.eq out; b -28; mov wM, wzr
                adrp_pc = at + len(loop) * 4
                return loop + [
                    ADRP(mc_f, adrp_pc, mc_global),
                    ADDI(mc_f, mc_f, mc_global & 0xfff),
                    LDRX(mc_f, mc_f, 0),
                    0xb9400c00 | (mc_f << 5) | mc_f,                     # ldr wF, [xF, #0xc]
                    0x6b00001f | (mc_f << 16) | (mc_m << 5),             # cmp wM, wF  (+44)
                    0x54000062,                                          # b.hs +12 -> wait_bb (+48 -> +60)
                    0x52800020,                                          # mov w0, #1 (+52)
                    RET,                                                 # ret (+56)
                    0x2a1f03e0,                                          # wait_bb: mov w0, wzr (+60)
                    B(at + 64, at + 48) if mc_branch_bhs else RET,
                ]

            def make_mu(at):
                if drop_mu: return [NOP, RET]
                a, b_reg, c_reg = 11, 10, 12
                loop = [
                    0xf8408400 | (b_reg << 5) | a,
                    0xf9400000 | (a << 5) | a,
                    0xb9401800 | (a << 5) | a,
                    0x6b00001f | (a << 16) | (mu_m << 5),
                    0x1a808000 | (a << 16) | (mu_m << 5) | mu_m,
                    0xf1002000 | (c_reg << 5) | c_reg,
                    0x54ffff41,
                    B(at + 28, at + 36),
                    0x2a1f03e0 | mu_m,
                ]
                adrp_pc = at + len(loop) * 4
                return loop + [
                    ADRP(mu_f, adrp_pc, mu_global),
                    ADDI(mu_f, mu_f, mu_global & 0xfff),
                    LDRX(mu_f, mu_f, 0),
                    0xb9400c00 | (mu_f << 5) | mu_f,
                    0x6b00001f | (mu_f << 16) | (mu_m << 5),
                    0x1a9f27e0,                                          # cset w0, lo
                    RET,
                ]

            def make_im(at):
                if drop_im: return [NOP, RET]
                return [
                    ADRP(im_f, at, im_got if im_use_got else mc_global),
                    NOP,
                    LDRX(im_f, im_f, (im_got & 0xfff) // 8) if im_use_got else ADDI(im_f, im_f, mc_global & 0xfff),
                    LDRX(im_f, im_f, 0),
                    0xb9400c00 | (im_f << 5) | im_f,
                    0x6b00001f | (im_f << 16) | (im_m << 5),
                    0x1a9f27e0 | im_r,                                   # cset wR, lo
                    RET,
                ]

            def make_spr(at):
                if drop_spr: return [NOP, RET]
                a_reg, c_reg = 8, 22
                ub_reg = spr_s
                rb_reg, view_reg, st_reg = 19, 20, 25
                ins = [
                    0xb9400000 | ((vcnt_off // 4) << 10) | (0 << 5) | 8,               # ldr w8, [x0, #vcnt_off]
                    LDRX(10, 12 if spr_late_mov else 0, (0x48 if spr_late_mov else views_off) // 8),  # ldr x10, [xSp, #views_off]
                    *( [MOVX(12, 0)] if spr_late_mov else [] ),                        # late mov x12, x0 after views load
                    0x52800000 | (view_stride << 5) | 9,                               # mov w9, #view_stride
                    0x9b200000 | (9 << 16) | (10 << 10) | (8 << 5) | view_reg,         # smaddl xView, w8, w9, x10
                ]
                if bad_spr_ub:
                    ins += [MOVX(ub_reg, 10), NOP]
                elif spr_add_ub:
                    ins += [ADDI(ub_reg, view_reg, ub_off), NOP]
                else:
                    ins += [
                        MOVX(ub_reg, view_reg),
                        0xf8400c00 | ((ub_off & 0x1ff) << 12) | (ub_reg << 5) | 8,     # ldr x8, [xUb, #ub_off]!
                    ]
                if spr_add_ub:
                    # Direct stride load from xView, no pre-indexed xSt.
                    ins.append(NOP)
                else:
                    ins += [
                        MOVX(st_reg, view_reg),
                        0xb8400c00 | ((stride_off & 0x1ff) << 12) | (st_reg << 5) | 11,  # ldr w11, [xSt, #stride_off]!
                    ]
                # Readback slot calculation block:
                if spr_add_ub:
                    ins.append(NOP if bad_spr_stride_src else (0xb9400000 | ((stride_off // 4) << 10) | (view_reg << 5) | 24))
                    ins.append(NOP if bad_spr_layout else LDRX(rb_reg, view_reg, rbbuf_off // 8))
                else:
                    ins += [
                        0x52800000 | (view_stride << 5) | 8,                           # mov w8, #view_stride
                        NOP if bad_spr_stride_src else (0xb9400000 | (st_reg << 5) | 24),  # ldr w24, [xSt]
                        0x9b200000 | (8 << 16) | (10 << 10) | (2 << 5) | 8,            # smaddl x8, w2, w8, x10
                        NOP if bad_spr_layout else LDRX(rb_reg, 8, rbbuf_off // 8),    # ldr xRb, [x8, #rbbuf_off]
                    ]
                # First getAlign() vtable call on xUb:
                ins += [
                    MOVX(0, ub_reg),
                    LDRX(8, ub_reg, 0),
                    LDRX(8, 8, align_vt_off // 8),
                    BLR(8),
                ]
                if spr_cse_align:
                    ins += [
                        0x2a0003e0 | (0 << 16) | 26,                                   # mov w26, w0
                        0x0b000000 | (26 << 16) | (24 << 5) | 8,                       # add w8, w24, w26
                        0x51000400 | (8 << 5) | 24,                                    # sub w24, w8, #1
                        NOP if bad_spr_stride_math else (0x4b0003e0 | (26 << 16) | 8), # neg w8, w26
                    ]
                else:
                    vt2 = align_vt_off + 8 if bad_spr_align_vcall else align_vt_off
                    ins += [
                        0x0b000000 | (0 << 16) | (24 << 5) | 8,                        # add w8, w24, w0
                        MOVX(0, ub_reg),
                        0x51000400 | (8 << 5) | 24,                                    # sub w24, w8, #1
                        LDRX(8, ub_reg, 0),
                        LDRX(8, 8, vt2 // 8),
                        BLR(8),
                        NOP if bad_spr_stride_math else (0x4b0003e0 | (0 << 16) | 8),  # neg w8, w0
                    ]
                ins += [
                    0x0a000000 | (8 << 16) | (24 << 5) | 8,                            # and w8, w24, w8
                    0x9ba00000 | (8 << 16) | (rb_reg << 10) | (9 << 5) | rb_reg,       # umaddl xRb, w9, w8, xRb
                    # Member-table dereference chain feeding xS:
                    NOP if drop_spr_tbl else LDRX(8, view_reg if bad_spr_tbl_base else ub_reg, tbl_off // 8),
                    NOP if drop_spr_deref else LDRX(8, 8, 0),
                    NOP if drop_spr_f0 else (0xb9400000 | ((field0_off // 4) << 10) | (8 << 5) | 8),
                    0x8b000000 | (rb_reg << 16) | (8 << 5) | (12 if bad_spr_add else spr_s),
                    0x39402000 | (c_reg << 5) | 8,                                     # ldrb w8, [xC, #8]
                ]
                tbnz_idx = len(ins)
                cb_idx = tbnz_idx + 2
                tbnz_delta = 1 if bad_spr_tbnz else (cb_idx - tbnz_idx)
                ins += [
                    0x37080000 | ((tbnz_delta & 0x3fff) << 5) | 8,                     # tbnz w8, #1, cb_idx
                    RET,
                    # Pointer-callback dispatch:
                    LDRX(a_reg, c_reg, 0),
                    MOVX(0, c_reg),
                    LDRX(1, spr_s, 2),                                                 # ldr x1, [xS, #0x10]
                    LDRX(a_reg, a_reg, 3),                                             # ldr xA, [xA, #0x18]
                    BLR(a_reg),
                    0x39402000 | (c_reg << 5) | 8,                                     # ldrb w8, [xC, #8]
                    B(at + (cb_idx + 6) * 4, at + (cb_idx + 7) * 4),
                    RET,
                ]
                return ins

            def make_reg(at):
                if drop_reg: return [NOP, RET]
                cap_base = 12 if (bad_reg_cap or reg_late_mov or reg_branch_mov or reg_merge_mov or reg_ind_br_merge) else (
                    31 if reg_xzr_sp else (19 if reg_saved_callee else 0))
                cap_off = 0x48 if (reg_late_mov or reg_branch_mov or reg_merge_mov or reg_xzr_sp or reg_ind_br_merge) else slot_cap_off
                prefix = []
                if reg_branch_mov:
                    # Sibling returning branch assigns mov x12, x0 without flowing to the load.
                    prefix = [
                        0xb4000041,                                                    # cbz x1, +8 (sibling)
                        B(at + 4, at + 16),                                            # b body
                        MOVX(12, 0),                                                   # mov x12, x0 (returning branch)
                        RET,
                    ]
                elif reg_merge_mov:
                    # Only one of two incoming paths assigns mov x12, x0 before merging at the load.
                    prefix = [
                        0xb4000041,                                                    # cbz x1, +8 (assign)
                        B(at + 4, at + 12),                                            # b body
                        MOVX(12, 0),                                                   # mov x12, x0 (one path only)
                    ]
                elif reg_ind_br_merge:
                    # Unvisited switch case after br x8 merges into body without mov x12, x0.
                    prefix = [
                        0xb4000061,                                                    # cbz x1, +12 (default)
                        0xd61f0100,                                                    # br x8 (jump table)
                        B(at + 8, at + 16),                                            # case0 (unreachable directly) -> body
                        MOVX(12, 0),                                                   # default: mov x12, x0 -> body
                    ]
                elif reg_xzr_sp:
                    prefix = [0xaa0003ff]                                              # mov xzr, x0
                elif reg_saved_callee:
                    # Realistic prologue: save x0 in x19, call lock_fn (clobbering x0..x18), skip an early-return block.
                    prefix = [
                        MOVX(19, 0),                                                   # mov x19, x0
                        BL(at + 4, lock_at),                                           # bl lock_fn
                        0xb5000041,                                                    # cbnz x1, +8 (body)
                        RET,
                    ]
                body = [
                    0x3900d400 | (reg_c << 5) | 9,                                     # strb w9, [xC, #0x35] (slot[0])
                    0xb9400000 | ((cap_off // 4) << 10) | (cap_base << 5) | 10,        # ldr w10, [xBase, #cap_off]
                    0x1ac00800 | (10 << 16) | (9 << 5) | 11,                           # udiv w11, w9, w10
                    0x1b008000 | (10 << 16) | (9 << 10) | (11 << 5) | reg_r,           # msub wR, w11, w10, w9
                    0x3900d800 | (reg_c << 5) | reg_r,                                 # strb wR, [xC, #0x36] (slot[1])
                ]
                if reg_late_mov:
                    body.append(MOVX(12, 0))                                           # late mov x12, x0 after capacity load
                elif reg_post_clobber:
                    body.append(MOVX(0, 1))                                            # clobber x0 after capacity load (still valid)
                return prefix + body + [
                    0x52800040 | reg_r,                                                # mov wR, #2
                    0x3900dc00 | (reg_c << 5) | reg_r,                                 # strb wR, [xC, #0x37] (skip_frames)
                    RET,
                ]

            def make_fw(at):
                if drop_fw: return [NOP, RET]
                return [
                    LDRX(fw_w, fw_h, 1),                                 # ldr xW, [xH, #8]
                    0x9100c000 | (fw_w << 5),                            # add x0, xW, #0x30
                    0xaa1f03e1,                                          # mov x1, xzr
                    BL(at + 12, lock_at),                                # bl dtor_30
                    0x91002000 | (fw_w << 5),                            # add x0, xW, #8
                    BL(at + 20, lock_at),                                # bl dtor_8
                    MOVX(0, fw_w),                                       # mov x0, xW  (+24)
                    BL(at + 28, unlock_at),                              # bl free
                    STRX(31, fw_h, 1),                                   # str xzr, [xH, #8]
                    RET,
                ]

            def make_spu(at):
                sp_saved = 7 if bad_spu_clobber else 21
                return [
                    ADDI(19, 0, mutex_off),                                            # add x19, x0, #mutex_off
                    MOVX(sp_saved, 0),                                                 # mov xSp, x0 (sp)
                    MOVX(0, 19),                                                       # mov x0, x19
                    BL(at + 12, lock_at),                                              # bl lock_fn (clobbers x0..x18)
                    0xb9400000 | ((vcnt_off // 4) << 10) | (sp_saved << 5) | 9,        # ldr w9, [xSp, #vcnt_off]
                    0x52800000 | (spu_view_stride << 5) | 10,                          # mov w10, #view_stride
                    LDRX(8, sp_saved, views_off // 8),                                 # ldr x8, [xSp, #views_off]
                    0x9b200000 | (10 << 16) | (8 << 10) | (9 << 5) | 10,               # smaddl x10, w9, w10, x8
                    LDRX(12, 10, head_off // 8),                                       # ldr x12, [x10, #head_off]
                    ADDI(11, 10, list_off),                                            # add x11, x10, #list_off
                    0xeb00001f | (11 << 16) | (12 << 5),                               # cmp x12, x11
                    NOP if bad_spu_layout else (0xb9800000 | ((noff_off // 4) << 10) | (10 << 5) | 13),  # ldrsw x13, [x10, #noff_off]
                    0xcb000000 | (13 << 16) | (12 << 5) | 22,                          # sub x22, x12, x13
                    0x8b000000 | (13 << 16) | (22 << 5) | 28,                          # add x28, x22, x13
                    LDRX(28, 28, 1),                                                   # ldr x28, [x28, #8] (node->next)
                    BL(at + 60, spr_at),                                               # bl ScreenPicker::read
                    MOVX(0, 19),                                                       # mov x0, x19
                    B(at + 68, unlock_at),                                             # b unlock_fn
                ]

            def make_gmc(at):
                g_reg, a_reg, b_reg = 7, 9, 10
                cbz_imm = -3                                             # +44 -> +32
                bne_imm = (-8 if bad_gmc_skip else -9)                   # +68 -> +32 (or +36 when bad)
                mgr_tgt = mgr_got if gmc_use_got else mgr_global
                mgr_lo = LDRX(gmc_mgr, gmc_mgr, (mgr_got & 0xfff) // 8) if gmc_use_got else ADDI(gmc_mgr, gmc_mgr, mgr_global & 0xfff)
                return [
                    NOP if bad_gmc_mgr else ADRP(gmc_mgr, at, mgr_tgt),  # +0  adrp xMgr, page
                    NOP if bad_gmc_mgr else mgr_lo,                      # +4  ldr/add xMgr
                    NOP if drop_im else BL(at + 8, im_at),               # +8  call InstancedModel::isRenderFinished
                    LDRX(g_reg, gmc_mgr, 0),                             # +12 ldr xG, [xMgr]
                    LDRX(g_reg, g_reg, 0 if bad_gmc_prefix else ren_off // 8),  # +16 ldr xG, [xG, #ren_off]
                    0xb4000000 | ((3 & 0x7ffff) << 5) | g_reg,           # +20 cbz xG, skip (+32)
                    LDRX(g_reg, g_reg, 0xb70 // 8),                      # +24 ldr xG, [xG, #0xb70]
                    0xb5000000 | ((3 & 0x7ffff) << 5) | g_reg,           # +28 cbnz xG, guard (+40)
                    LDRX(gmc_d, gmc_s, 3),                               # +32 skip: ldr xD, [xS, #0x18]
                    RET,                                                 # +36
                    0xf9400400 | (g_reg << 5) | a_reg,                   # +40 guard: ldr xA, [xG, #8]
                    0xb4000000 | ((cbz_imm & 0x7ffff) << 5) | a_reg,     # +44 cbz xA, skip (+32)
                    0xf9400000 | (a_reg << 5) | a_reg,                   # +48 ldr xA, [xA]
                    0xf240001f | (a_reg << 5),                           # +52 tst xA, #1
                    0xf9400c00 | (gmc_s << 5) | b_reg,                   # +56 ldr xB, [xS, #0x18]
                    0x9a9f0000 | (a_reg << 5) | a_reg,                   # +60 csel xA, xA, xzr, eq
                    0xeb00001f | (a_reg << 16) | (b_reg << 5),           # +64 cmp xB, xA
                    0x54000001 | ((bne_imm & 0x7ffff) << 5),             # +68 b.ne skip (+32)
                    0x2a1f03e0,                                          # +72 mov w0, wzr
                    0x3900001f | (g_reg << 5),                           # +76 strb wzr, [xG]
                    RET,                                                 # +80
                ]

            fns = {
                mc_at: make_mc(mc_at), mu_at: make_mu(mu_at), gmc_at: make_gmc(gmc_at),
                im_at: make_im(im_at), spr_at: make_spr(spr_at), reg_at: make_reg(reg_at),
                spu_at: make_spu(spu_at), fw_at: make_fw(fw_at),
                spm_upd_at: [LDRX(0, 0, 1), BL(spm_upd_at + 4, spu_at), RET],
                ren_upd_at: [LDRX(0, 19, 0 if bad_spm_off else spm_off // 8), BL(ren_upd_at + 4, spm_upd_at), RET],
                lock_at: [RET], unlock_at: [RET],
            }
            if dup_mc: fns[0x1100] = make_mc(0x1100)
            out = image(fns)
            struct.pack_into('<Q', out, im_got, mc_global)
            struct.pack_into('<Q', out, mgr_got, mgr_global)
            return out

        for img, want_words, want_reg_word, want_reg_off in (
            (build(),
             (0x34000069, 0x31000d29, 0x340000a8, 0x31000d08, 0x1a9f27f5, STRX(31, 21, 2),
              LDRX(12, 12, (0x2880 & 0xfff) // 8), LDRX(12, 12, 0x128 // 8), LDRX(12, 12, 0xb00 // 8),
              LDRX(23, 26, 0x98 // 8), ADDI(25, 26, 0x80), LDRX(8, 8, 0x28 // 8), LDRX(11, 25, 0x10 // 8),
              STRX(31, 23, 2), LDRX(11, 0, 4), ADDI(0, 20, 0x40), BLR(8)),
             0x52800068, 20),
            (build(mc_m=13, mc_f=14, mu_m=15, mu_f=16, im_m=10, im_f=11, im_r=22, im_use_got=False,
                   spr_s=23, reg_r=12, reg_c=2, gmc_s=19, gmc_d=20, gmc_mgr=24, gmc_use_got=False,
                   ren_off=0x130, spm_off=0xb10, fw_h=21, fw_w=22,
                   view_stride=0x160, mutex_off=0x30, slot_cap_off=0x28, rbbuf_off=0xa8, ub_off=0x88,
                   stride_off=0xc8, align_vt_off=0x30, tbl_off=0x18, field0_off=8,
                   list_off=0x128, head_off=0x130, noff_off=0x13c, spr_add_ub=True, spr_cse_align=True),
             (0x3400006d, 0x31000dad, 0x340000af, 0x31000def, 0x31000d4a, 0x1a9f27f6, STRX(31, 23, 2),
              ADDI(12, 12, 0x3880 & 0xfff), LDRX(12, 12, 0x130 // 8), LDRX(12, 12, 0xb10 // 8),
              ADDI(0, 21, 0x30), LDRX(23, 26, 0xa8 // 8), ADDI(25, 26, 0x88), LDRX(8, 8, 0x30 // 8),
              LDRX(11, 25, 0x18 // 8), 0xb9400800 | (11 << 5) | 11, ADDI(26, 26, 0x160),
              STRX(31, 23, 2), LDRX(11, 19, 4), ADDI(0, 22, 0x40), BLR(8)),
             0x5280006c, 20),
            (build(mc_split=0x54000060), (0x34000069, 0x31000d29, 0x340000a8, 0x31000d08), 0x52800068, 20),   # b.eq +12, to the frame-counter load
            (build(reg_post_clobber=True), (0xb94026b6,), 0x52800068, 24),   # x0 clobbered after valid [x0, #0x24] load
            (build(reg_saved_callee=True), (0xb94026b6,), 0x52800068, 36),   # callee-saved x19 survives bl + branch to [x19, #0x24]
        ):
            matches = locate_stubs(img, 0x2000, [rule], lambda _: None)
            self.assertEqual(len(matches), 1)
            _, start, others, found = matches[0]
            self.assertEqual(
                (start, others['model unit render finished'], others['instanced model render finished'],
                 others['screen picker read'], others['screen picker register callback'],
                 others['game model controller try finalize'], others['pre actor model free wrapper']),
                (0x100, 0x300, 0x700, 0x900, 0xa80, 0x500, 0xe80),
            )
            emitted, puts, pos = [], [], [0x10000]
            def _emit(w, emitted=emitted, pos=pos): emitted.append(w); pos[0] += 4
            def _site(off, orig, img=img): self.assertEqual(img[off:off + len(bytes.fromhex(orig))].hex(), orig)
            def _put(off, words, why, puts=puts): puts.append((off, words))
            def _here(pos=pos): return pos[0]
            ctx = SimpleNamespace(here=_here, emit=_emit, site=_site, put=_put, base=start, others=others, found=found)
            rule['stub'](ctx)
            self.assertEqual(len(puts), 7)
            for w in want_words: self.assertIn(w, emitted)
            self.assertIn((0xa80 + want_reg_off, [want_reg_word]), puts)

        for bad_img, why in (
            (build(mu_global=0x3840), 'gsys frame counter global mismatch'),
            (build(mc_branch_bhs=True), 'ModelComponent::tryFinalize'),
            (build(mc_split=0x54000080), 'ModelComponent::tryFinalize'),   # b.eq past the start of the load
            (build(drop_mu=True), 'ModelUnit::isRenderFinished'),
            (build(drop_im=True), 'InstancedModel::isRenderFinished'),
            (build(drop_spr=True), 'ScreenPicker::read'),
            (build(bad_spr_layout=True), 'ScreenPicker::read'),
            (build(drop_spr_tbl=True), 'ScreenPicker::read'),
            (build(tbl_off=0x18), 'ScreenPicker::read'),                 # ub_off(0x80)+0x18 collides with rbbuf_off(0x98)
            (build(bad_spr_tbl_base=True), 'ScreenPicker::read'),
            (build(drop_spr_deref=True), 'ScreenPicker::read'),
            (build(drop_spr_f0=True), 'ScreenPicker::read'),
            (build(bad_spr_add=True), 'ScreenPicker::read'),
            (build(bad_spr_tbnz=True), 'ScreenPicker::read'),
            (build(bad_spr_align_vcall=True), 'ScreenPicker::read'),
            (build(bad_spr_stride_math=True), 'ScreenPicker::read'),
            (build(bad_spr_stride_src=True), 'ScreenPicker::read'),
            (build(bad_spr_ub=True), 'ScreenPicker::read'),
            (build(drop_reg=True), 'ScreenPicker::registerCallback'),
            (build(bad_reg_cap=True), 'ScreenPicker::registerCallback'),
            (build(reg_late_mov=True), 'ScreenPicker::registerCallback'),
            (build(reg_branch_mov=True), 'ScreenPicker::registerCallback'),
            (build(reg_merge_mov=True), 'ScreenPicker::registerCallback'),
            (build(reg_ind_br_merge=True), 'ScreenPicker::registerCallback'),
            (build(reg_xzr_sp=True), 'ScreenPicker::registerCallback'),
            (build(spr_late_mov=True), 'ScreenPicker::read'),
            (build(bad_spu_layout=True), 'ScreenPicker::update'),
            (build(bad_spu_clobber=True), 'ScreenPicker::update'),
            (build(spu_view_stride=0x160), 'view layout mismatch'),
            (build(bad_spm_off=True), 'ScreenPickerMgr'),
            (build(bad_gmc_skip=True), 'GameModelController::tryFinalize'),
            (build(bad_gmc_prefix=True), 'GameModelController::tryFinalize'),
            (build(bad_gmc_mgr=True), 'GameModelController::tryFinalize'),
            (build(drop_fw=True), 'PreActorModelHandle::freeWrapper'),
            (build(dup_mc=True), 'ModelComponent::tryFinalize'),
        ):
            messages = []
            self.assertEqual(locate_stubs(bad_img, 0x2000, [rule], messages.append), [])
            self.assertIn(why, messages[0])

    def test_zero_site_frame_step_clears_state_page(self):
        # When an all-or-nothing MATCH_FRAME_STEP stub returns without installing any site (missing companion function), patch_nso.py must not emit FPS_STATE_OFF.
        import subprocess
        img = image({0x100: [NOP, RET]})
        fp = Image(img, 0x2000).fingerprint(0x100)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Minimal valid uncompressed NSO wrapping img (text=0x2000, ro=0x2000, data=0).
            nso_hdr = bytearray(0x100)
            nso_hdr[0:4] = b'NSO0'
            struct.pack_into('<III', nso_hdr, 0x10, 0x100, 0, 0x2000)         # text: file_off, mem_off, size
            struct.pack_into('<III', nso_hdr, 0x20, 0x2100, 0x2000, 0x2000)   # ro: file_off, mem_off, size
            struct.pack_into('<III', nso_hdr, 0x30, 0x4100, 0x4000, 0)        # data
            struct.pack_into('<III', nso_hdr, 0x60, 0x2000, 0x2000, 0)        # file sizes
            build_id = 'aa' * 16
            nso_hdr[0x40:0x50] = bytes.fromhex(build_id)
            nso_path = root / 'main'
            nso_path.write_bytes(bytes(nso_hdr) + bytes(img))
            gid = '0100000000000099'
            pdir = root / 'profiles' / gid; pdir.mkdir(parents=True)
            (pdir / 'patches.py').write_text(
                'def stub(ctx):\n'
                '    if ctx.others.get("missing") is None: return\n'
                '    ctx.render_scale = 1\n'
                f'MATCH_FRAME_STEP = {{"main": [{{"name": "partial", "size": 8, "fingerprints": ["{fp}"], "stub": stub, '
                '"others": {"missing": {"size": 12, "fingerprints": ["' + '0' * 64 + '"]}}}]}\n'
                'def renderer(ctx):\n'
                '    if ctx.state:\n'
                '        ctx.render_scale = 1\n'
                '        ctx.capabilities.add("DYNAMIC_RESOLUTION")\n'
                f'STUBS = {{{build_id!r}: renderer}}\n'
            )
            out = root / 'out'; out.mkdir()
            env = {**os.environ, 'DM_GAME': gid, 'DM_GAMES_DIR': str(root / 'profiles')}
            r = subprocess.run([sys.executable, str(TOOLS / 'patch_nso.py'), str(nso_path), str(out), 'main'], env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            fixups = (out / 'main.fixups.tsv').read_text()
            self.assertNotIn('FPS_STATE_OFF', fixups)
            self.assertNotIn('RENDER_SCALE', fixups)
            self.assertNotIn('DYNAMIC_RESOLUTION', fixups)
            self.assertIn('[RED] frame step', r.stdout + r.stderr)

    def test_profile_match_stubs_runs_multiple_named_groups(self):
        # A game profile's MATCH_STUBS supports multiple independent named stub groups via locate_stubs,
        # and native FPS stays blocked unless every fps_required named group sets ctx.fps_ready = True.
        import subprocess
        img = image({0x100: [NOP, RET], 0x200: [MOV, RET]})
        mod = Image(img, 0x2000)
        fp_a, fp_b = mod.fingerprint(0x100), mod.fingerprint(0x200)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nso_hdr = bytearray(0x100)
            nso_hdr[0:4] = b'NSO0'
            struct.pack_into('<III', nso_hdr, 0x10, 0x100, 0, 0x2000)
            struct.pack_into('<III', nso_hdr, 0x20, 0x2100, 0x2000, 0x2000)
            struct.pack_into('<III', nso_hdr, 0x30, 0x4100, 0x4000, 0)
            struct.pack_into('<III', nso_hdr, 0x60, 0x2000, 0x2000, 0)
            nso_hdr[0x40:0x50] = bytes.fromhex('bb' * 16)
            nso_path = root / 'main'
            nso_path.write_bytes(bytes(nso_hdr) + bytes(img))
            gid = '0100000000000098'
            pdir = root / 'profiles' / gid; pdir.mkdir(parents=True)
            env = {**os.environ, 'DM_GAME': gid, 'DM_GAMES_DIR': str(root / 'profiles')}

            # Both independent named groups match and install; fps_required group sets fps_ready -> unblocked.
            (pdir / 'patches.py').write_text(
                'from nso_asm import B, NOP\n'
                'def stub_a(ctx):\n'
                '    site = ctx.base; ctx.site(site, "1f2003d5")\n'
                '    at = ctx.here(); ctx.emit(NOP); ctx.emit(B(ctx.here(), site + 4))\n'
                '    ctx.put(site, [B(site, at)], "group a")\n'
                '    ctx.fps_ready = True\n'
                'def stub_b(ctx):\n'
                '    site = ctx.base; ctx.site(site, "e00317aa")\n'
                '    at = ctx.here(); ctx.emit(0xaa1703e0); ctx.emit(B(ctx.here(), site + 4))\n'
                '    ctx.put(site, [B(site, at)], "group b")\n'
                f'MATCH_STUBS = {{"main": [\n'
                f'    {{"name": "group a", "size": 8, "fingerprints": ["{fp_a}"], "stub": stub_a, "fps_required": True}},\n'
                f'    {{"name": "group b", "size": 8, "fingerprints": ["{fp_b}"], "stub": stub_b}},\n'
                f']}}\n'
            )
            out1 = root / 'out1'; out1.mkdir()
            r1 = subprocess.run([sys.executable, str(TOOLS / 'patch_nso.py'), str(nso_path), str(out1), 'main'], env=env, capture_output=True, text=True)
            self.assertEqual(r1.returncode, 0, r1.stderr + r1.stdout)
            cuts1 = (out1 / 'main.cuts.tsv').read_text()
            self.assertIn('group a [function match]', cuts1)
            self.assertIn('group b [function match]', cuts1)
            self.assertNotIn('NATIVE_FPS_BLOCKED', (out1 / 'main.fixups.tsv').read_text())
            self.assertNotIn('[RED]', r1.stdout + r1.stderr)

            # An unmatched fps_required group logs [RED] and keeps NATIVE_FPS_BLOCKED while group b still installs.
            (pdir / 'patches.py').write_text(
                'from nso_asm import B\n'
                'def stub_a(ctx): ctx.fps_ready = True\n'
                'def stub_b(ctx):\n'
                '    site = ctx.base; ctx.site(site, "e00317aa")\n'
                '    at = ctx.here(); ctx.emit(0xaa1703e0); ctx.emit(B(ctx.here(), site + 4))\n'
                '    ctx.put(site, [B(site, at)], "group b")\n'
                f'MATCH_STUBS = {{"main": [\n'
                f'    {{"name": "group a", "size": 8, "fingerprints": ["{"0" * 64}"], "stub": stub_a, "fps_required": True}},\n'
                f'    {{"name": "group b", "size": 8, "fingerprints": ["{fp_b}"], "stub": stub_b}},\n'
                f']}}\n'
            )
            out2 = root / 'out2'; out2.mkdir()
            r2 = subprocess.run([sys.executable, str(TOOLS / 'patch_nso.py'), str(nso_path), str(out2), 'main'], env=env, capture_output=True, text=True)
            self.assertEqual(r2.returncode, 0, r2.stderr + r2.stdout)
            self.assertIn('group b [function match]', (out2 / 'main.cuts.tsv').read_text())
            self.assertIn('NATIVE_FPS_BLOCKED', (out2 / 'main.fixups.tsv').read_text())
            self.assertIn("[RED] stub 'group a' skipped", r2.stdout + r2.stderr)

    def test_overlapping_rules_are_rejected(self):
        other = dict(self.rule, name='another patch')
        with self.assertRaisesRegex(MatchError, 'overlap'):
            resolve(self.original, 0x2000, [self.rule, other], lambda _: None)

    def test_same_name_rules_are_alternative_implementations(self):
        # A later build changed the function (another size, the cut elsewhere in it): one rule per reviewed implementation, under one name
        def changed(start):  # caller() with one more instruction before the cut
            return [ADRP(8, start, 0x2200), ADDI(8, 8, 0x200), NOP, MOV, B(start + 16, 0x500) | 0x80000000, 0x54000040, NOP, RET]
        later = image({0x100: changed(0x100), 0x500: [0xd2800020, RET]})
        alt = Image(later, 0x2000).recipe(0x10c, 'e00317aa', 'e0124091', 'heap')
        self.assertNotEqual(alt['size'], self.rule['size'])
        for img, off in ((self.original, 0x108), (later, 0x10c)):
            with self.subTest(off=hex(off)):
                messages = []
                cuts = resolve(img, 0x2000, [self.rule, alt], messages.append)
                self.assertEqual([c[0] for c in cuts], [off])
                self.assertFalse([m for m in messages if m.startswith('[RED]')], messages)
        messages = []
        self.assertEqual(resolve(image({0x100: [RET]}), 0x2000, [self.rule, alt], messages.append), [])
        self.assertEqual(len(messages), 1); self.assertTrue(messages[0].startswith('[RED] '))
        both = image({0x100: caller(0x100, 0x500), 0x800: changed(0x800), 0x500: [0xd2800020, RET]})
        messages = []
        self.assertEqual(resolve(both, 0x2000, [self.rule, alt], messages.append), [])
        self.assertIn('2 implementations match', messages[0])

    def test_registry_scopes_rules_and_preserves_known_builds(self):
        code = patch_registry_code()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); (root / 'tools').mkdir(); (root / 'tools/sdk_patches.py').write_text(''); (root / 'tools/engine_patches.py').write_text('')
            for gid in ('0100000000000001', '0100000000000002'):
                p = root / 'games' / gid / 'patches.py'; p.parent.mkdir(parents=True)
                rule = copy.deepcopy(self.rule)
                replacement = 'e0124091' if gid.endswith('1') else '1f2003d5'  # different game, different fix
                rule['cuts'][0] = (8, 'e00317aa', replacement, 'heap')
                p.write_text(f'MATCH_CUTS = {{"main": [{rule!r}]}}\n' +
                             ("CUTS = {'" + 'ab' * 16 + "': [(0x108, 'e00317aa', '1f2003d5', 'known')]}\n" if gid.endswith('1') else ''))
            for gid, name, bid, expected in (
                    ('0100000000000001', 'main', '00' * 16, ADD),
                    ('0100000000000002', 'main', '00' * 16, NOP),
                    ('0100000000000003', 'main', '00' * 16, MOV),
                    ('0100000000000001', 'sdk', '00' * 16, MOV),
                    ('0100000000000001', 'main', 'ab' * 16, NOP)):
                with self.subTest(game=gid, module=name, build=bid):
                    img = bytearray(self.original)
                    out = root / 'out' / gid / name / bid; out.mkdir(parents=True)
                    ns = dict(__file__=str(root / 'tools/patch_nso.py'), os=os, glob=glob, importlib=importlib,
                              MOD=SimpleNamespace(build_id=bytes.fromhex(bid)), IMG=img, TEXT_END=0x2000, NAME=name, outdir=str(out))
                    with patch.dict(os.environ, DM_GAME=gid, DM_GAMES_DIR='/derived/profile', DM_GAMES_FIRST='1'):
                        exec(code, ns)
                    self.assertEqual(struct.unpack_from('<I', img, 0x108)[0], expected)
                    # an unregistered build with rules lists their results; a registered build and a module without rules write nothing
                    tsv = out / f'{name}.match.tsv'
                    self.assertEqual(tsv.is_file(), expected != MOV and bid == '00' * 16)
                    if tsv.is_file(): self.assertEqual([l.split('\t')[:3] for l in tsv.read_text().splitlines()[1:]], [['patch', 'heap', '0x108']])

    def test_registry_reports_what_an_unregistered_build_lost(self):
        # the repository profile's build rows name the registered builds of the module, whose CUTS the unregistered build did not get
        code = patch_registry_code()
        gid, known = '0100000000000001', 'ab' * 16
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); (root / 'tools').mkdir(); (root / 'tools/sdk_patches.py').write_text(''); (root / 'tools/engine_patches.py').write_text('')
            g = root / 'games' / gid; g.mkdir(parents=True)
            (g / 'patches.py').write_text("CUTS = {'" + known + "': [(0x108, 'e00317aa', '1f2003d5', 'a'), (0x10c, '1f2003d5', '1f2003d5', 'b')]}\n")
            (g / 'game.tsv').write_text(f'build\tv65536\t1.0.1\tmain={known}\tsdk={"cd" * 16}\n')
            img = bytearray(self.original)
            ns = dict(__file__=str(root / 'tools/patch_nso.py'), os=os, glob=glob, importlib=importlib,
                      MOD=SimpleNamespace(build_id=bytes(16)), IMG=img, TEXT_END=0x2000, NAME='main', outdir=str(root / 'out'))
            with patch.dict(os.environ, DM_GAME=gid): exec(code, ns)
            self.assertEqual(bytes(img), bytes(self.original))
            rows = [l.split('\t') for l in (root / 'out/main.match.tsv').read_text().splitlines()[1:]]
            self.assertEqual(rows, [['registered', known, '1.0.1', '2']])
            # the game's own build (a build row without CUTS) is no loss: no file
            ns.update(MOD=SimpleNamespace(build_id=bytes.fromhex('cd' * 16)), NAME='sdk', outdir=str(root / 'own'))
            with patch.dict(os.environ, DM_GAME=gid): exec(code, ns)
            self.assertFalse((root / 'own').exists())

    def test_sdk_wide_rules_apply_to_every_build_without_cuts(self):
        # sdk_patches.py's MATCH_CUTS apply to every game's sdk of a build with no CUTS, the selected profile's own builds too (without a match.tsv: they lost nothing); an empty
        # CUTS list keeps Nintendo's code; a miss is not red
        code = patch_registry_code()
        gid, own, kept = '0100000000000001', 'cd' * 16, 'ef' * 16
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); (root / 'tools').mkdir()
            (root / 'tools/sdk_patches.py').write_text(f'CUTS = {{{kept!r}: []}}\nMATCH_CUTS = {{"sdk": [{self.rule!r}]}}\n')
            (root / 'tools/engine_patches.py').write_text('')
            g = root / 'games' / gid; g.mkdir(parents=True)
            (g / 'game.tsv').write_text(f'build\tv0\t1.0.0\tmain={"ab" * 16}\tsdk={own}\n')
            for name, bid, gamed, expected in (('sdk', '00' * 16, gid, ADD), ('sdk', own, gid, ADD), ('sdk', own, '0100000000000002', ADD), ('sdk', kept, gid, MOV),
                                               ('main', '00' * 16, gid, MOV)):
                with self.subTest(module=name, build=bid, game=gamed):
                    img, out = bytearray(self.original), root / 'out' / f'{name}{bid}{gamed}'
                    ns = dict(__file__=str(root / 'tools/patch_nso.py'), os=os, glob=glob, importlib=importlib,
                              MOD=SimpleNamespace(build_id=bytes.fromhex(bid)), IMG=img, TEXT_END=0x2000, NAME=name, outdir=str(out))
                    with patch.dict(os.environ, DM_GAME=gamed): exec(code, ns)
                    self.assertEqual(struct.unpack_from('<I', img, 0x108)[0], expected)
                    if expected == ADD and (bid, gamed) != (own, gid):
                        self.assertEqual([l.split('\t')[:3] for l in (out / 'sdk.match.tsv').read_text().splitlines()[1:]], [['sdk', 'heap', '0x108']])
                    else: self.assertFalse((out / 'sdk.match.tsv').exists())
            printed = io.StringIO()
            with contextlib.redirect_stdout(printed):
                ns = dict(__file__=str(root / 'tools/patch_nso.py'), os=os, glob=glob, importlib=importlib,
                          MOD=SimpleNamespace(build_id=bytes(16)), IMG=bytearray(image({0x100: [RET]})), TEXT_END=0x2000, NAME='sdk', outdir=str(root / 'miss'))
                with patch.dict(os.environ, DM_GAME=gid): exec(code, ns)
            self.assertIn("function patch 'heap' skipped", printed.getvalue())
            self.assertNotIn('[RED]', printed.getvalue())

    def test_sdk_wide_rules_apply_to_nnsdk_in_subsdk(self):
        # Some titles ship nnSdk in subsdk0 rather than sdk (Hogwarts Legacy Switch 2); SDK-wide rules apply only when the nnSdk marker is present.
        code = patch_registry_code()
        gid = '04009570209F8000'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); (root / 'tools').mkdir()
            (root / 'tools/sdk_patches.py').write_text(f'MATCH_CUTS = {{"sdk": [{self.rule!r}]}}\n')
            (root / 'tools/engine_patches.py').write_text('')
            for marker, expected in ((b'NintendoSdk_nnSdk-Generic_20_5_7', ADD), (b'NintendoSDK_nnSdk-18_3_0', ADD), (b'NintendoSDK_movie-20_5_7', MOV)):
                with self.subTest(marker=marker):
                    img = bytearray(self.original); img[0x2800:0x2800 + len(marker)] = marker
                    out = root / 'out' / marker.decode()
                    ns = dict(__file__=str(root / 'tools/patch_nso.py'), os=os, glob=glob, importlib=importlib,
                              MOD=SimpleNamespace(build_id=bytes(16)), IMG=img, TEXT_END=0x2000, NAME='subsdk0', outdir=str(out))
                    with patch.dict(os.environ, DM_GAME=gid): exec(code, ns)
                    self.assertEqual(struct.unpack_from('<I', img, 0x108)[0], expected)

    def test_alias_only_cuts_recorded_for_both_registered_and_matched_rules(self):
        # ALIAS_CUTS (build-keyed CUTS) and alias_only=True on MATCH_CUTS both feed ALIAS_APPLIED for fixups.tsv
        with self.assertRaises(ValueError): validate(dict(self.rule, alias_only='yes'))
        code = patch_registry_code()
        gid, known = '0100000000000001', 'ab' * 16
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); (root / 'tools').mkdir(); (root / 'tools/sdk_patches.py').write_text(''); (root / 'tools/engine_patches.py').write_text('')
            g = root / 'games' / gid; g.mkdir(parents=True)
            rule = dict(self.rule, alias_only=True)
            (g / 'patches.py').write_text(
                f"CUTS = {{{known!r}: [(0x108, 'e00317aa', '1f2003d5', 'alias')]}}\n"
                f"ALIAS_CUTS = {{{known!r}: [0x108]}}\n"
                f"MATCH_CUTS = {{'main': [{rule!r}]}}\n")
            for bid, expected_nb in ((known, '1f2003d5'), ('00' * 16, 'e0124091')):
                img = bytearray(self.original)
                ns: dict[str, Any] = dict(__file__=str(root / 'tools/patch_nso.py'), os=os, glob=glob, importlib=importlib,
                                          MOD=SimpleNamespace(build_id=bytes.fromhex(bid)), IMG=img, TEXT_END=0x2000, NAME='main', outdir=str(root / f'out_{bid}'))
                with patch.dict(os.environ, DM_GAME=gid): exec(code, ns)
                self.assertEqual([(c[0], c[1], c[2]) for c in ns['ALIAS_APPLIED']], [(0x108, 'e00317aa', expected_nb)])


class RegionGates(unittest.TestCase):
    """The address region gates' sites (patch_nso.py "Address regions"): the SDK's symbols and the one store through the out pointer"""
    PRO, MOV_OUT, RETW = [0xa9bd7bfd, 0x910003fd], 0xaa0103f4, RET   # stp x29, x30, [sp, #-0x30]!; mov x29, sp; mov x20, x1; ret

    def test_the_one_store_through_the_out_pointer(self):
        from nso_code import out_store
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
        def fn(*words):
            img = bytearray(0x200); struct.pack_into('<' + 'I' * len(words), img, 0x100, *words); return img, 4 * len(words)
        img, n = fn(*self.PRO, self.MOV_OUT, NOP, 0xf9000296, NOP, self.RETW)   # str x22, [x20]
        self.assertEqual(out_store(img, 0x100, n, md), (0x110, 22))
        img, n = fn(*self.PRO, self.MOV_OUT, 0xf9000295, 0xf9000296, self.RETW)   # two stores: no single answer
        with self.assertRaisesRegex(ValueError, '2 stores'): out_store(img, 0x100, n, md)
        img, n = fn(*self.PRO, NOP, 0xf9000296, self.RETW)   # no copy of x1
        with self.assertRaisesRegex(ValueError, 'out pointer'): out_store(img, 0x100, n, md)
        img, n = fn(*self.PRO, self.MOV_OUT, 0xf9000696, self.RETW)   # str x22, [x20, #8]: a field, not the out value
        with self.assertRaisesRegex(ValueError, '0 stores'): out_store(img, 0x100, n, md)

    def test_defined_symbols(self):
        from nso_syms import defined
        img = imported('_ZN2nn2os6detail11VammManager21AllocateAddressRegionEPmm')
        self.assertEqual(defined(img), {})   # imported, not defined
        struct.pack_into('<HQQ', img, 0x2318 + 6, 1, 0x500, 0x90)   # st_shndx, st_value, st_size
        self.assertEqual(defined(img), {'_ZN2nn2os6detail11VammManager21AllocateAddressRegionEPmm': (0x500, 0x90)})
        self.assertEqual(defined(bytearray(0x100)), {})   # no MOD0


class Patches(unittest.TestCase):
    """A patch of several functions: one constant whose uses lie in different functions applies whole or not at all"""
    def setUp(self):
        self.original = image({0x100: caller(0x100, 0x500), 0x500: [0xd2800020, RET], 0x800: [MOV, NOP, RET]})
        self.rule = Image(self.original, 0x2000).patch_recipe([(0x108, 'e00317aa', 'e0124091', 'size'), (0x800, 'e00317aa', 'e0124091', 'bound')], 'region')

    def test_recipe_spans_functions(self):
        self.assertEqual(set(self.rule), {'name', 'functions'})
        self.assertEqual([(f['size'], [c[0] for c in f['cuts']]) for f in self.rule['functions']], [(28, [8]), (12, [0])])
        one = Image(self.original, 0x2000).patch_recipe([(0x108, 'e00317aa', 'e0124091', 'size')], 'region')
        self.assertEqual(set(one), {'name', 'size', 'fingerprints', 'cuts'})  # one function: the single form
        self.assertEqual(one['cuts'], [(8, 'e00317aa', 'e0124091', 'size')])

    def test_relocated_functions_match_together(self):
        moved = image({0x900: caller(0x900, 0x1200), 0x1200: [0xd2800020, RET], 0x300: [MOV, NOP, RET]})
        messages = []
        self.assertEqual([c[0] for c in resolve(moved, 0x2000, [self.rule], messages.append)], [0x908, 0x300])
        self.assertFalse([m for m in messages if m.startswith('[RED]')], messages)

    def test_one_changed_function_applies_none(self):
        changed = image({0x100: caller(0x100, 0x500), 0x500: [0xd2800020, RET], 0x800: [MOV, MOV, RET]})
        before, messages, outcomes = bytes(changed), [], []
        self.assertEqual(resolve(changed, 0x2000, [self.rule], messages.append, outcomes), [])
        self.assertEqual(bytes(changed), before)
        self.assertTrue(messages[0].startswith('[RED] ') and 'function 2 of 2' in messages[0] and 'the other 1 matched' in messages[0], messages)
        self.assertEqual(outcomes[0][:2], ('region', None))

    def test_alternative_implementations_of_a_patch(self):
        # a later build changed the bound's function: a second implementation of the same patch, which shares the first function
        later = image({0x100: caller(0x100, 0x500), 0x500: [0xd2800020, RET], 0x800: [NOP, MOV, NOP, RET]})
        alt = Image(later, 0x2000).patch_recipe([(0x108, 'e00317aa', 'e0124091', 'size'), (0x804, 'e00317aa', 'e0124091', 'bound')], 'region')
        for img, offs in ((self.original, [0x108, 0x800]), (later, [0x108, 0x804])):
            with self.subTest(offs=offs):
                outcomes = []
                self.assertEqual([c[0] for c in resolve(img, 0x2000, [self.rule, alt], lambda _: None, outcomes)], offs)
                self.assertEqual(outcomes[0][1], offs)

    def test_two_functions_cannot_match_one(self):
        rule = {'name': 'region', 'functions': [self.rule['functions'][1], dict(self.rule['functions'][1], cuts=[(4, '1f2003d5', '1f2003d5', 'again')])]}
        with self.assertRaisesRegex(MatchError, 'another one did'): Image(self.original, 0x2000).match_patch(rule)

    def test_malformed_patches_are_rejected(self):
        f = self.rule['functions'][0]
        for bad in ({'name': 'region', 'functions': [f]}, {'name': 'region', 'functions': [f, f], 'size': 4},
                    {'name': 'region', 'functions': [f, dict(f, name='other')]}, {'name': 'region', 'functions': [f, dict(f, cuts=[])]}):
            with self.assertRaises(ValueError): validate(bad)

    def test_pack_report(self):
        # the NSP script's summary of what modules of unregistered builds kept (report_fix_coverage)
        import importlib.util as iu
        repo = TOOLS.parents[1]
        sys.path.insert(0, str(repo / 'dm/games'))
        spec = iu.spec_from_file_location('build_ipa_from_nsp', repo / 'scripts/build_ipa_from_nsp.py'); assert spec and spec.loader
        nsp = iu.module_from_spec(spec); spec.loader.exec_module(nsp)
        reg = type('Reg', (), {'dir': Path('/repo/dm/games/0100000000000001')})()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / 'main.match.tsv').write_text('# main\nregistered\t' + 'ab' * 16 + '\t13.0.5\t11\n')
            (out / 'sdk.match.tsv').write_text('# sdk\npatch\tnode area\t0x10,0x20\timplementation 1 of 1\npatch\tregion\t-\tfunction 1 of 4: 0 matching functions\n')
            (out / 'subsdk0.match.tsv').write_text('# sdk\nregistered\t' + 'cd' * 16 + '\t1.0\t2\nsdk\tnode area\t0x10,0x20\timplementation 1 of 1\nsdk\talignment\t-\t0 matching\n')
            said = []
            with patch.object(nsp, 'say', said.append): nsp.report_fix_coverage(out, ['main', 'sdk', 'subsdk0'], reg)
        # an SDK-wide patch that applied carries the registered fixes: no red line, only what applied and what did not
        self.assertEqual(said[3:], ["subsdk0: SDK-wide patches applied: 'node area';  with no reviewed implementation in this build, so not applied: 'alignment'"])
        said = said[:3]
        self.assertEqual(len(said), 3, said)
        self.assertTrue(said[0].startswith('[RED] main: no function patch') and '13.0.5 (abababab…) has 11 cuts' in said[0], said[0])
        self.assertTrue(said[1].startswith('[RED] sdk: function patches not applied') and "'region' (function 1 of 4" in said[1], said[1])
        self.assertEqual(said[2], "sdk: function patches applied: 'node area'")


    def test_image_anchored_stub_rule(self):
        # Image-anchored rules locate functions without .eh_frame FDEs, fail closed on bad bounds or MatchError, and reject malformed specs.
        from nso_match import locate_stub, locate_stubs
        img = image({0x100: [MOV, RET]})
        rule = dict(name='no-fde', anchor='by reflection', locate=lambda m: (0x300, {'off': 4}), stub=lambda ctx: None, reviewed=[{'off': 4}])
        messages = []
        self.assertEqual(locate_stub(img, 0x2000, [rule], messages.append), (rule, 0x300, {}, {'off': 4}))
        self.assertIn('(by reflection)', messages[0])
        self.assertEqual(locate_stubs(img, 0x2000, [rule], lambda _: None), [(rule, 0x300, {}, {'off': 4})])
        for bad_loc, why in (
            (lambda m: (_ for _ in ()).throw(MatchError('missing class')), 'missing class'),
            (lambda m: 0x300, 'must return'),
            (lambda m: (0x302, {}), 'outside text'),
            (lambda m: (0x2000, {}), 'outside text'),
        ):
            messages = []
            self.assertIsNone(locate_stub(img, 0x2000, [dict(rule, locate=bad_loc)], messages.append))
            self.assertIn(why, messages[0]); self.assertTrue(messages[0].startswith('[RED] '), messages)
        for bad in (dict(rule, reviewed=[]), dict(rule, locate=None), dict(rule, anchor=''), {k: v for k, v in rule.items() if k != 'reviewed'}):
            with self.assertRaises(ValueError): locate_stub(img, 0x2000, [bad], lambda _: None)

    def test_fps_60_validation_and_trampoline_emission(self):
        # fps_60 MATCH_CUTS reject PC-relative old/new instructions and interior branch targets, and compile
        # into register/flag-preserving patch-area trampolines gated by TIMING_PAGE (FPS_CUT_MODE in fixups.tsv).
        import subprocess
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM

        # An equal-length multi-word cut and a one-word cut with a longer replacement.
        old_pair = (0x52940ac9, 0x72a03f89)  # mov w9, #0xa056; movk w9, #0x1fc, lsl #16 (33,333,334)
        new_pair = (0x528a0569, 0x72a01fc9)  # mov w9, #0x502b; movk w9, #0xfe, lsl #16  (16,666,667)
        old_sel = 0x320003e2  # orr w2, wzr, #1
        new_sel = (0x52800002, NOP)  # mov w2, #0; nop
        img = image({
            0x100: [NOP, old_pair[0], old_pair[1], RET],
            0x200: [old_sel, RET],
            0x300: [0x14000002, old_pair[0], old_pair[1], RET],  # b +8 targets interior word (+8) of cut at +4
        })
        mod = Image(img, 0x2000)
        fp1, fp2, fp3 = mod.fingerprint(0x100), mod.fingerprint(0x200), mod.fingerprint(0x300)

        old_pair_hex = struct.pack('<2I', *old_pair).hex()
        new_pair_hex = struct.pack('<2I', *new_pair).hex()
        old_sel_hex = struct.pack('<I', old_sel).hex()
        new_sel_hex = struct.pack('<2I', *new_sel).hex()

        # Validation: rejects non-bool, alias_only+fps_60, PC-relative original or replacement, and interior branch target.
        for bad in (
            {'name': 'f', 'size': 8, 'fingerprints': [fp2], 'fps_60': 1, 'cuts': [(0, old_sel_hex, new_sel_hex, 'r')]},
            {'name': 'f', 'size': 8, 'fingerprints': [fp2], 'fps_60': True, 'alias_only': True, 'cuts': [(0, old_sel_hex, new_sel_hex, 'r')]},
            {'name': 'f', 'size': 8, 'fingerprints': [fp2], 'fps_60': True, 'cuts': [(0, '01000014', new_sel_hex, 'r')]},  # b +4 in original
            {'name': 'f', 'size': 8, 'fingerprints': [fp2], 'fps_60': True, 'cuts': [(0, old_sel_hex, '01000014', 'r')]},  # b +4 in replacement
            {'name': 'f', 'size': 8, 'fingerprints': [fp2], 'fps_60': True, 'cuts': [(0, old_sel_hex, '', 'r')]},
            {'name': 'f', 'size': 8, 'fingerprints': [fp2], 'fps_60': True, 'cuts': [(0, old_sel_hex, '02', 'r')]},
            {'name': 'f', 'size': 8, 'fingerprints': [fp2], 'cuts': [(0, old_sel_hex, new_sel_hex, 'r')]},
        ):
            with self.assertRaises(ValueError):
                validate(bad)

        bad_interior = {'name': 'f', 'size': 16, 'fingerprints': [fp3], 'fps_60': True,
                        'cuts': [(4, old_pair_hex, new_pair_hex, 'interior')]}
        with self.assertRaisesRegex(MatchError, 'interior'):
            mod.match_patch(bad_interior)

        rule = {
            'name': 'synthetic 60 Hz scheduler',
            'fps_60': True,
            'functions': [
                {'size': 16, 'fingerprints': [fp1], 'cuts': [(4, old_pair_hex, new_pair_hex, 'init period')]},
                {'size': 8, 'fingerprints': [fp2], 'cuts': [(0, old_sel_hex, new_sel_hex, 'select period')]},
            ],
        }
        fps_offs = set()
        got = resolve(img, 0x2000, [rule], lambda _: None, fps_60=fps_offs)
        self.assertEqual([c[0] for c in got], [0x104, 0x200])
        self.assertEqual(fps_offs, {0x104, 0x200})

        # End-to-end patch_nso.py CLI run: emits FPS_CUT_MODE on TIMING_PAGE and exact trampolines.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nso_hdr = bytearray(0x100)
            nso_hdr[0:4] = b'NSO0'
            struct.pack_into('<III', nso_hdr, 0x10, 0x100, 0, 0x2000)
            struct.pack_into('<III', nso_hdr, 0x20, 0x2100, 0x2000, 0x2000)
            struct.pack_into('<III', nso_hdr, 0x30, 0x4100, 0x4000, 0)
            struct.pack_into('<III', nso_hdr, 0x60, 0x2000, 0x2000, 0)
            nso_hdr[0x40:0x50] = bytes.fromhex('cc' * 16)
            nso_path = root / 'main'
            nso_path.write_bytes(bytes(nso_hdr) + bytes(img))
            gid = '0100000000000097'
            pdir = root / 'profiles' / gid; pdir.mkdir(parents=True)
            (pdir / 'patches.py').write_text(f'MATCH_CUTS = {{"main": [{rule!r}]}}\n')
            out = root / 'out'; out.mkdir()
            env = {**os.environ, 'DM_GAME': gid, 'DM_GAMES_DIR': str(root / 'profiles')}
            r = subprocess.run([sys.executable, str(TOOLS / 'patch_nso.py'), str(nso_path), str(out), 'main'],
                               env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            hdr = dict(line[2:].split('\t', 1) for line in (out / 'main.fixups.tsv').read_text().splitlines() if line.startswith('# '))
            ko, ks = int(hdr['KEY_PAGE_OFF'], 16), int(hdr['KEY_PAGE_SIZE'], 16)
            po, fcm = int(hdr['PATCH_OFF'], 16), int(hdr['FPS_CUT_MODE'], 16)
            self.assertEqual(fcm, ko + ks)
            self.assertLess(fcm, po)

            patched = (out / 'main.patched.bin').read_bytes()
            md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
            # Check both sites branch to patch-area trampolines (with NOP in the second word of the 8-byte cut).
            for site, nwords, new_ws, orig_ws in (
                (0x104, 2, new_pair, old_pair),
                (0x200, 1, new_sel, (old_sel,)),
            ):
                site_ins = list(md.disasm(patched[site:site + 4 * nwords], site))
                self.assertEqual(site_ins[0].mnemonic, 'b')
                if nwords == 2:
                    self.assertEqual(site_ins[1].mnemonic, 'nop')
                target = int(site_ins[0].op_str.lstrip('#'), 16)
                self.assertGreaterEqual(target, po)
                n_tramp = 6 + len(new_ws) + 2 + len(orig_ws)
                tramp = list(md.disasm(patched[target:target + 4 * n_tramp], target))
                self.assertEqual([i.mnemonic for i in tramp[:5]], ['str', 'adrp', 'ldrb', 'cbz', 'ldr'])
                self.assertEqual(tramp[1].op_str, f'x16, #{fcm:#x}')
                self.assertEqual(struct.unpack_from(f'<{len(new_ws)}I', patched, target + 20), new_ws)
                orig_at = target + (6 + len(new_ws)) * 4
                self.assertEqual(tramp[3].op_str, f'w16, #{orig_at:#x}')
                self.assertEqual(struct.unpack_from(f'<{len(orig_ws)}I', patched, orig_at + 4), orig_ws)
                # Both branches return to site + 4 * nwords.
                ret_addr = f'#{site + 4 * nwords:#x}'
                self.assertEqual((tramp[5 + len(new_ws)].mnemonic, tramp[5 + len(new_ws)].op_str), ('b', ret_addr))
                self.assertEqual((tramp[-1].mnemonic, tramp[-1].op_str), ('b', ret_addr))

            changed_txt = (out / 'main.changed.tsv').read_text()
            self.assertIn('0x104\t0x8\n', changed_txt)
            self.assertIn('0x200\t0x4\n', changed_txt)

    def test_multi_import_calls_anchor(self):
        # A tuple of imported symbols intersects their callers and passes the first symbol's call offsets to find().
        def build(funcs):
            out = image(funcs)
            struct.pack_into('<i', out, 0x24, 0x2100 - 0x20)
            for i, (tag, value) in enumerate(((20, 7), (23, 0x2200), (2, 48), (6, 0x2300), (5, 0x2400), (0, 0))):
                struct.pack_into('<qQ', out, 0x2100 + i * 16, tag, value)
            names = [b'_ZN1a1fEv', b'_ZN1a1gEv']
            strtab = bytearray(b'\0')
            for idx, (sym, plt, slot) in enumerate(zip(names, (0x1800, 0x1820), (0x2500, 0x2508)), 1):
                name_off = len(strtab)
                strtab += sym + b'\0'
                struct.pack_into('<QQq', out, 0x2200 + (idx - 1) * 24, slot, (idx << 32) | 1026, 0)
                struct.pack_into('<I', out, 0x2300 + idx * 24, name_off)
                lo = slot & 0xfff
                struct.pack_into('<4I', out, plt, ADRP(16, plt, slot), 0xf9400211 | (lo // 8) << 10, ADDI(16, 16, lo), 0xd61f0220)
            out[0x2400:0x2400 + len(strtab)] = strtab
            return out

        bl = lambda pc, target: B(pc, target) | 0x80000000
        # 0x100 calls only f, 0x200 calls both f and g, 0x300 calls only g.
        img = build({
            0x100: [bl(0x100, 0x1800), RET],
            0x200: [MOV, bl(0x204, 0x1800), bl(0x208, 0x1820), RET],
            0x300: [bl(0x300, 0x1820), RET],
        })
        seen_calls = []
        rule = {
            'name': 'both imports',
            'fps_60': True,
            'calls': ('_ZN1a1fEv', '_ZN1a1gEv'),
            'find': lambda fn: (seen_calls.append(list(fn.calls)), [(0, 'e00317aa', 'e0031faa', 'clear')])[1],
        }
        fps_offs = set()
        got = resolve(img, 0x2000, [rule], lambda _: None, fps_60=fps_offs)
        self.assertEqual([c[0] for c in got], [0x200])
        self.assertEqual(fps_offs, {0x200})
        self.assertEqual(seen_calls, [[4]])

        # Ambiguous intersection (two functions call both) fails closed.
        amb = build({
            0x100: [MOV, bl(0x104, 0x1800), bl(0x108, 0x1820), RET],
            0x200: [MOV, bl(0x204, 0x1800), bl(0x208, 0x1820), RET],
        })
        with self.assertRaisesRegex(MatchError, '2 functions call _ZN1a1fEv and _ZN1a1gEv'):
            Image(amb, 0x2000).match_patch(rule)

        # Invalid multi-import declarations are rejected by validate().
        for bad_calls in ((), ('',), ('_ZN1a1fEv', '_ZN1a1fEv'), (123,)):
            with self.assertRaises(ValueError):
                validate(dict(rule, calls=bad_calls))

    def test_image_anchored_cut_locate(self):
        img = image({0x200: [MOV, RET], 0x300: [MOV, RET]})
        rule = {'name': 'located cut', 'locate': lambda m: (0x200, [(0, 'e00317aa', 'e0031faa', 'clear')])}
        got = resolve(img, 0x2000, [rule], lambda _: None)
        self.assertEqual([c[:3] for c in got], [(0x200, 'e00317aa', 'e0031faa')])

        # Multi-function list return applies all verified functions atomically.
        multi = {'name': 'located pair', 'locate': lambda m: [
            (0x200, [(0, 'e00317aa', 'e0031faa', 'clear 1')]),
            (0x300, [(0, 'e00317aa', 'e0031faa', 'clear 2')]),
        ]}
        got_multi = resolve(img, 0x2000, [multi], lambda _: None)
        self.assertEqual([c[:3] for c in got_multi], [(0x200, 'e00317aa', 'e0031faa'), (0x300, 'e00317aa', 'e0031faa')])

        # Must return verified distinct unwind functions and valid cuts.
        for bad_fn, pat in (
            (lambda m: 0x200, 'must return'),
            (lambda m: [], 'must return'),
            (lambda m: (0x204, [(0, 'c0035fd6', '1f2003d5', 'bad')]), 'not a verified unwind function'),
            (lambda m: (0x200, []), 'no cuts'),
            (lambda m: [(0x200, [(0, 'e00317aa', 'e0031faa', 'a')]), (0x200, [(0, 'e00317aa', 'e0031faa', 'b')])], 'more than once'),
            (lambda m: [(0x200, [(0, 'e00317aa', 'e0031faa', 'a')]), (0x304, [(0, 'c0035fd6', '1f2003d5', 'b')])], 'not a verified unwind function'),
            (lambda m: [(0x200, [(0, 'e00317aa', 'e0031faa', 'a')]), (0x300, [(0, '1f2003d5', 'e0031faa', 'b')])], 'original bytes differ'),
        ):
            with self.assertRaisesRegex(MatchError, pat):
                Image(img, 0x2000).match_patch({'name': 'bad', 'locate': bad_fn})

        # Malformed declarations are rejected by validate().
        for bad_rule in (
            {'name': '', 'locate': lambda m: (0x200, [])},
            {'name': 'bad', 'locate': None},
            {'name': 'bad', 'locate': lambda m: (0x200, []), 'cuts': []},
        ):
            with self.assertRaises(ValueError):
                validate(bad_rule)

    def test_image_shares_lazy_text_view(self):
        from nso_match import Function, locate_stub, locate_stubs
        img = image({0x200: [MOV, RET], 0x300: [MOV, RET]})
        mod = Image(img, 0x2000)
        self.assertIsNone(mod._text)
        fn1 = Function(mod, 0x200, [])
        fn2 = Function(mod, 0x300, [])
        # Constructing Function does not force a full .text copy until accessed.
        self.assertIsNone(mod._text)
        self.assertIs(fn1.text, mod.text)
        self.assertIs(fn2.text, mod.text)
        self.assertIs(fn1.text.obj, fn2.text.obj)
        # Reusing an Image across resolve / locate_stub / locate_stubs shares mod._text.
        got = resolve(mod, 0x2000, [{'name': 'located cut', 'locate': lambda m: (0x200, [(0, 'e00317aa', 'e0031faa', 'clear')])}], lambda _: None)
        self.assertEqual([c[:3] for c in got], [(0x200, 'e00317aa', 'e0031faa')])
        fs = locate_stub(mod, 0x2000, [{'name': 'step', 'locate': lambda m: (0x200, 'ok'), 'stub': lambda ctx: None, 'reviewed': ['ok']}], lambda _: None)
        assert fs is not None
        self.assertEqual(fs[1:], (0x200, {}, 'ok'))
        st = locate_stubs(mod, 0x2000, [{'name': 'stub', 'locate': lambda m: (0x300, 'ok'), 'stub': lambda ctx: None, 'reviewed': ['ok']}], lambda _: None)
        self.assertEqual(st[0][1:], (0x300, {}, 'ok'))
        # Test helpers built via Image.__new__(Image) or duck-typed mocks lazily expose .text.
        bare = Image.__new__(Image)
        bare.image, bare.text_end, bare.functions = img, 0x2000, {0x200: 0x208}
        self.assertEqual(Function(bare, 0x200, []).text[0x200 // 4], MOV)
        mock = SimpleNamespace(image=img, text_end=0x2000, functions={0x200: 0x208})
        self.assertEqual(Function(mock, 0x200, []).text[0x200 // 4], MOV)

    def test_dynamic_multiword_cuts_refuse_interior_branch(self):
        # Structural locate and calls multi-word cuts reject an interior branch target even when fps_60 is False.
        b_to_mid = ((0x208 - 0x200) // 4) & 0x3ffffff | 0x14000000   # b 0x208 (interior of 0x204..0x20c cut)
        img = image({0x200: [b_to_mid, MOV, NOP, RET]})
        loc_rule = {'name': 'located 2w', 'locate': lambda m: (0x200, [(4, 'e00317aa1f2003d5', '1f2003d51f2003d5', 'two words')])}
        with self.assertRaisesRegex(MatchError, 'branch targets interior of cut'):
            Image(img, 0x2000).match_patch(loc_rule)
        # Fingerprint-matched multi-word rules without fps_60 hash internal branches and may still span adjacent blocks.
        fp_rule = Image(img, 0x2000).patch_recipe([(0x204, 'e00317aa1f2003d5', '1f2003d51f2003d5', 'two words')], 'fp 2w')
        self.assertEqual([c[0] for c in Image(img, 0x2000).match_patch(fp_rule)], [0x204])
        # Direct calls + find multi-word cut refuses interior branches as well.
        calls_img = image_with(imported('_ZN1a1fEv'), 0x200, [B(0x200, 0x1800) | 0x80000000, B(0x204, 0x20c), MOV, NOP, RET])
        calls_rule = {'name': 'calls 2w', 'calls': '_ZN1a1fEv', 'find': lambda fn: [(8, 'e00317aa1f2003d5', '1f2003d51f2003d5', 'two words')]}
        with self.assertRaisesRegex(MatchError, 'branch targets interior of cut'):
            Image(calls_img, 0x2000).match_patch(calls_rule)


if __name__ == '__main__': unittest.main()
