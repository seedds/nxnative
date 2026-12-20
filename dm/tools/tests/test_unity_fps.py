"""Unity's frame-rate settings, found through the engine's internal-call table (dm/tools/unity_fps.py), on synthetic code, no game files: Unity 6000's layout (the QualitySettings
global read directly, levels of 1 << 8 bytes), Unity 2021's (a thunk to the targetFrameRate setter, QualitySettings from the managers array, levels of 0xa8 bytes by madd), a getter
it cannot read, names with no function table after them, and a main without the table; Unity 2019.4's registration from code (a name registered with two
functions gives none) with a framed manager getter, and Unity 2017.4's managers-array lookup."""
import struct
import sys
import unittest
from typing import Any
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nso_asm import ADRP, ADDI, LDRX, B
import unity_fps

RET = 0xd65f03c0
TEXT, RO, DATA, END = 0x8000, 0x8000, 0xa000, 0xc000
MOD0, DYN, RELA, STRINGS, NAMES = 0x40, 0x9000, 0x9100, 0x8800, 0xa100
TFR_G, QS_G, CTX = 0xa800, 0xa808, 0xa900   # the targetFrameRate global, the QualitySettings global, the managers array
OTHER, REAL = 'UnityEngine.Application::get_targetFrameRate', 'UnityEngine.Internal::SetTargetFrameRate'


def str_w0(n, off): return 0xB9000000 | (off // 4) << 10 | n << 5
def ldrsw(t, n, off): return 0xB9800000 | (off // 4) << 10 | n << 5 | t
def ldr_w(t, n, off): return 0xB9400000 | (off // 4) << 10 | n << 5 | t
def add_lsl(d, n, m, s): return 0x8B000000 | m << 16 | s << 10 | n << 5 | d
def madd(d, n, m, a): return 0x9B000000 | m << 16 | a << 10 | n << 5 | d
def movz(d, v): return 0x52800000 | v << 5 | d
def bl(frm, to): return 0x94000000 | (((to - frm) >> 2) & 0x3FFFFFF)
def ldr_idx(t, n, m): return 0xF860D800 | m << 16 | n << 5 | t   # ldr xT, [xN, wM, sxtw #3]


def setter(at): return [ADRP(8, at, TFR_G), str_w0(8, TFR_G & 0xfff), RET]


def getter6000(at): return [ADRP(8, at, QS_G), LDRX(8, 8, (QS_G & 0xfff) // 8), ldrsw(9, 8, 0x64), LDRX(8, 8, 0x20 // 8), add_lsl(8, 8, 9, 8), ldr_w(0, 8, 0x88), RET]


def getter6000_signed(at):
    return [ADRP(8, at, QS_G), movz(10, 0x108), LDRX(8, 8, (QS_G & 0xfff) // 8), ldrsw(9, 8, 0x64),
            LDRX(8, 8, 0x20 // 8), 0x9b2a2128, ldr_w(0, 8, 0x88), RET]   # smaddl x8, w9, w10, x8


def context(at):   # GetManagerFromContext(K) at at + 8: mov w0, #11; b there; adrp x8; add x8, x8, #lo; ldr x0, [x8, w0, sxtw #3]; ret
    return [movz(0, 11), B(at + 4, at + 8), ADRP(8, at + 8, CTX), ADDI(8, 8, CTX & 0xfff), ldr_idx(0, 8, 0), RET]


def context2019(at):   # Unity 2019.4 (Pokémon Brilliant Diamond): a framed getter, stp; mov x29, sp; mov w0, #11; bl H; ldp; ret, with H as in context
    return [0xA9BF7BFD, 0x910003FD, movz(0, 11), bl(at + 12, at + 24), 0xA8C17BFD, RET, ADRP(8, at + 24, CTX), ADDI(8, 8, CTX & 0xfff), ldr_idx(0, 8, 0), RET]


def context2017(at):   # Unity 2017.4 (Return of the Obra Dinn): framed, and H adds the index first: add x8, x8, w0, sxtw #3; ldr x0, [x8, #0xc0]
    return [0xA9BF7BFD, 0x910003FD, movz(0, 11), bl(at + 12, at + 24), 0xA8C17BFD, RET, ADRP(8, at + 24, CTX), ADDI(8, 8, CTX & 0xfff), 0x8B20CD08, LDRX(0, 8, 0xc0 // 8), RET]


def context2018_lr_only(at):   # Unity 2018.4 (Moving Out): no frame pointer, saves only x30: str x30, [sp, #-16]!; mov w0, #11; bl H; ldr x30, [sp], #16; ret
    return [0xF81F0FFE, movz(0, 11), bl(at + 8, at + 20), 0xF84107FE, RET, ADRP(8, at + 20, CTX), ADDI(8, 8, CTX & 0xfff), 0x8B20CD08, LDRX(0, 8, 0xc0 // 8), RET]


GOT = 0xa200   # the relocated slots code registration loads the functions from


def register(names):
    """Unity 2019.4's registration from code: per name, adrp x1; ldr x1, [x1, #slot] (the function), adrp x0; add x0, x0, #lo (the name), bl the register call (at 'reg')"""
    def code(at, reg):
        w, s = [], STRINGS
        for i, name in enumerate(names):
            a = at + 4 * len(w)
            w += [ADRP(1, a, GOT), LDRX(1, 1, (GOT & 0xfff) // 8 + i), ADRP(0, a + 8, s), ADDI(0, 0, s & 0xfff), bl(a + 16, reg)]
            s += len(name) + 1
        return w + [RET]
    return code


def getter2021(at, ctx):
    return [0xA9BF7BFD, bl(at + 4, ctx), ldrsw(8, 0, 0x4c), movz(10, 0xa8), LDRX(9, 0, 0x30 // 8), madd(8, 8, 10, 9), ldr_w(0, 8, 0x68), 0xA8C17BFD, RET]


def image(funcs: dict, names=(unity_fps.TFR, OTHER, unity_fps.VSYNC), table=True, got=()):
    """funcs: {name: code(at) or (code(at, *refs), ref names)}; the name table at NAMES with the function table right after it (relative relocations); got: (slot, function
    name) relocated slots, as code registration reads them. Functions not named in names are placed first, in funcs' order, so later ones can refer to them"""
    img = bytearray(END)
    struct.pack_into('<I', img, 4, MOD0); img[MOD0:MOD0 + 4] = b'MOD0'; struct.pack_into('<i', img, MOD0 + 4, DYN - MOD0)
    rel, at, s, placed = [], 0x1000, STRINGS, {}
    for name in tuple(k for k in funcs if k not in names) + tuple(names):
        f: Any = funcs.get(name)
        if f is None: continue
        code, refs = f if isinstance(f, tuple) else (f, [])
        words = code(at, *[placed[r] for r in refs])
        struct.pack_into('<' + 'I' * len(words), img, at, *words); placed[name] = at; at += 4 * len(words) + 0x20
    for i, name in enumerate(names):
        img[s:s + len(name) + 1] = name.encode() + b'\0'
        rel.append((NAMES + 8 * i, s)); s += len(name) + 1
        if table: rel.append((NAMES + 8 * (len(names) + i), placed.get(name, 0x10)))
    rel += [(slot, placed[target] if isinstance(target, str) else target) for slot, target in got]
    struct.pack_into('<qQqQqQ', img, DYN, 7, RELA, 8, 24 * len(rel), 0, 0)
    for k, (off, val) in enumerate(rel): struct.pack_into('<QQq', img, RELA + 24 * k, off, 1027, val)   # R_AARCH64_RELATIVE
    return img


def find(img): return unity_fps.find(bytes(img), TEXT, RO, DATA)


NVN_COUNT, NVN_PERIOD, NVN_VTABLE = 0xaa10, 0xaa1c, 0xa300


def nvn_setter(at, got=GOT, period=NVN_PERIOD):
    return [ADRP(8, at, got), 0x7100043f, LDRX(8, 8, (got & 0xfff) // 8), 0x1a9f8421,
            0xb9400109, 0x6b01013f, 0x540001a0, 0x1e220020, 0x52a84e09, 0x1e270121,
            0xb9000101, ADRP(8, at + 44, period), ADDI(8, 8, period & 0xfff), 0x1e211800, 0xbd000100, RET]


def nvn_wait(at, period=NVN_PERIOD, fresh=False, account_wait=False):
    words = [0xb202e7e8, ADRP(22, at + 4, period), ADDI(22, 22, period & 0xfff), 0xf29999a8,
             ADRP(21, at + 16, 0xab00), ADDI(21, 21, 0xb00), 0xf2e7fd88, 0x9e670109,
             ADRP(20, at + 32, 0xac00), ADRP(19, at + 36, 0xad00), ADDI(19, 19, 0xd00), 0x1400000c,
             0xbd4002c0, 0x1e22c000, 0xc8dffea8, 0x9e670101, 0xfd45c282, 0x1e623821, 0x1e690800, 0x1e602020]
    if not fresh:
        return words + [RET]
    wait_call = at + 88
    extra = [0x1e693900] if account_wait else []
    return words + [0x54000185, 0xaa1303e0, bl(wait_call, at + 156),
                    0xc8dffea8, 0xfd45c281, 0x9e670100, 0x1e602020, 0x54fffe24,
                    0xc8dffea8, 0xf240f91f, 0x54fffee1, 0x17ffffed,
                    0xc8dffeb3, *extra, 0xf905c293, RET]


def nvn_adjacent_setter(at, count=NVN_COUNT, store=NVN_COUNT):
    return [ADRP(8, at, count), 0x7100043f, ldr_w(8, 8, count & 0xfff), 0x1a9f8421, 0x6b01011f, 0x54000041, RET,
            0x1e220020, 0x52a84e08, 0x1e270101,
            ADRP(8, at + 40, GOT), ADRP(9, at + 44, NVN_VTABLE), LDRX(8, 8, (GOT & 0xfff) // 8),
            ADRP(10, at + 52, store), ADDI(10, 10, store & 0xfff), LDRX(0, 9, (NVN_VTABLE & 0xfff) // 8),
            0xb9000141, 0x1e211800, 0xf9400102, 0xbd000540, 0xd61f0040]


def nvn_adjacent_wait(at, period=NVN_COUNT + 4, alternate=False):
    stamp, page, saved = (23, 22, 22) if alternate else (20, 21, 8)
    current = 0xc8dffc08 | stamp << 5
    pad = [0xd503201f] if alternate else []
    account_wait = [] if alternate else [0x1e693900]
    wait_call = at + 80 + 4 * len(pad)
    return [0xb202e7e8, ADRP(stamp, at + 4, 0xab00), ADDI(stamp, stamp, 0xb00), 0xf29999a8, ADRP(page, at + 16, period),
            ADRP(19, at + 20, 0xad00), ADDI(19, 19, 0xd00), 0xf2e7fd88, 0x9e67010a, B(at + 36, wait_call + 4), *pad,
            0xbd400000 | (period & 0xfff) // 4 << 10 | page << 5,
            0x1e22c000, current, 0x9e670101, 0xfd400802 | stamp << 5,
            0x1e623821, 0x1e6a0800, 0x1e602020, 0x54000185, 0xaa1303e0, bl(wait_call, at + 132),
            current, 0xfd400801 | stamp << 5, 0x9e670100, 0x1e602020, 0x54fffe24, current, 0xf240f91f, 0x54fffee1, 0x17ffffed,
            0xc8dffc00 | stamp << 5 | saved, *account_wait, 0xf9000800 | stamp << 5 | saved, RET]


def nvn_image(setter=nvn_setter, wait=nvn_wait, marker=True, duplicate=False):
    funcs = {'nvn_set': setter, 'nvn_wait': wait}
    got = [(GOT, NVN_COUNT), (NVN_VTABLE, 'nvn_set'), (NVN_VTABLE - 0x58, 'nvn_wait')]
    if duplicate:
        funcs.update(nvn_set2=lambda at: nvn_setter(at, GOT + 8, NVN_PERIOD + 4),
                     nvn_wait2=lambda at: nvn_wait(at, NVN_PERIOD + 4))
        got += [(GOT + 8, NVN_COUNT + 4), (NVN_VTABLE + 0x100, 'nvn_set2'), (NVN_VTABLE + 0xa8, 'nvn_wait2')]
    img = image(funcs, names=(), got=got)
    if marker:
        name = b'GfxDeviceNvn.GPUEndFrameThread\0'
        img[STRINGS:STRINGS + len(name)] = name
    return img


class FindTest(unittest.TestCase):
    def test_unity6000(self):
        out, why = find(image({unity_fps.TFR: setter, unity_fps.VSYNC: getter6000}))
        self.assertEqual(out, {'target': TFR_G, 'qs': (QS_G, 0x64, 0x20, 0x100, 0x88)}, why)

    def test_unity6000_signed_quality_level_index(self):
        out, why = find(image({unity_fps.TFR: setter, unity_fps.VSYNC: getter6000_signed}))
        self.assertEqual(out, {'target': TFR_G, 'qs': (QS_G, 0x64, 0x20, 0x108, 0x88)}, why)

    def test_unity2021_thunk_and_managers_array(self):
        thunk = (lambda at, real: [B(at, real)], [REAL])
        funcs = {'ctx': context, unity_fps.VSYNC: (getter2021, ['ctx']), REAL: setter, unity_fps.TFR: thunk}
        out, why = find(image(funcs, names=(REAL, unity_fps.TFR, OTHER, unity_fps.VSYNC)))
        self.assertEqual(out, {'target': TFR_G, 'qs': (CTX + 8 * 11, 0x4c, 0x30, 0xa8, 0x68)}, why)

    def test_unity2019_code_registration(self):
        names = (unity_fps.TFR, OTHER, unity_fps.VSYNC)
        for ctx, qs in ((context2019, CTX + 8 * 11), (context2017, CTX + 0xc0 + 8 * 11), (context2018_lr_only, CTX + 0xc0 + 8 * 11)):
            funcs = {'ctx': ctx, 'reg': lambda at: [RET], unity_fps.TFR: setter, OTHER: lambda at: [RET], unity_fps.VSYNC: (getter2021, ['ctx']),
                     'init': (register(names), ['reg'])}
            got = [(GOT + 8 * i, n) for i, n in enumerate(names)]
            out, why = find(image(funcs, names=names, table=False, got=got))
            self.assertEqual(out, {'target': TFR_G, 'qs': (qs, 0x4c, 0x30, 0xa8, 0x68)}, why)

    def test_unity2022_offset_table_registration(self):
        names = (unity_fps.TFR, OTHER, unity_fps.VSYNC)
        off_tbl, fn_tbl = 0x8c00, 0xa300
        def offset_loop(n, reg_bound=False, swap_loads=False, off_base=off_tbl, fn_base=fn_tbl):
            def code(at, reg):
                w = [0xAA1F03F3, ADRP(20, at + 4, off_base), ADDI(20, 20, off_base & 0xfff),
                     ADRP(21, at + 12, fn_base), ADDI(21, 21, fn_base & 0xfff)]
                if reg_bound:
                    w.append(movz(22, n))
                loop = at + 4 * len(w)
                ldrsw_op = 0xB8A07800 | (19 << 16) | (20 << 5) | 8          # ldrsw x8, [x20, x19, lsl #2]
                add_x0 = 0x8B000000 | (8 << 16) | (20 << 5) | 0             # add x0, x20, x8
                ldr_x1 = 0xF8607801 | (19 << 16) | (21 << 5)                # ldr x1, [x21, x19, lsl #3]
                body = [ldrsw_op, ldr_x1, add_x0] if swap_loads else [ldrsw_op, add_x0, ldr_x1]
                cmp_op = (0xEB00001F | (22 << 16) | (19 << 5)) if reg_bound else (0xF100001F | (n << 10) | (19 << 5))
                bne_op = 0x54000001 | ((-6 & 0x7FFFF) << 5)
                w += body + [bl(loop + 12, reg), 0x91000400 | (19 << 5) | 19, cmp_op, bne_op, RET]
                return w
            return code
        for reg_bound, swap_loads in ((False, False), (True, False), (False, True)):
            with self.subTest(reg_bound=reg_bound, swap_loads=swap_loads):
                funcs = {'ctx': context, 'reg': lambda at: [RET], unity_fps.TFR: setter, OTHER: lambda at: [RET],
                         unity_fps.VSYNC: (getter2021, ['ctx']),
                         'init': (offset_loop(len(names), reg_bound=reg_bound, swap_loads=swap_loads), ['reg'])}
                got = [(fn_tbl + 8 * i, nm) for i, nm in enumerate(names)]
                img = image(funcs, names=names, table=False, got=got)
                s = STRINGS
                for i, nm in enumerate(names):
                    struct.pack_into('<i', img, off_tbl + 4 * i, s - off_tbl)
                    s += len(nm) + 1
                out, why = find(img)
                self.assertEqual(out, {'target': TFR_G, 'qs': (CTX + 8 * 11, 0x4c, 0x30, 0xa8, 0x68)}, why)
        # Corrupted entry inside the offset table rejects the whole table.
        funcs = {'ctx': context, 'reg': lambda at: [RET], unity_fps.TFR: setter, OTHER: lambda at: [RET],
                 unity_fps.VSYNC: (getter2021, ['ctx']), 'init': (offset_loop(len(names)), ['reg'])}
        got = [(fn_tbl + 8 * i, nm) for i, nm in enumerate(names)]
        bad = image(funcs, names=names, table=False, got=got)
        s = STRINGS
        for i, nm in enumerate(names):
            struct.pack_into('<i', bad, off_tbl + 4 * i, s - off_tbl)
            s += len(nm) + 1
        struct.pack_into('<i', bad, off_tbl + 4, 0)   # points to non-ASCII offset table itself
        out, why = find(bad)
        self.assertEqual(out, {}, why)
        # Conflicting duplicate registration across loops rejects that name.
        funcs2 = {'ctx': context, 'reg': lambda at: [RET], 'other_fn': lambda at: [RET], unity_fps.TFR: setter,
                  OTHER: lambda at: [RET], unity_fps.VSYNC: (getter2021, ['ctx']),
                  'init1': (offset_loop(len(names), off_base=off_tbl, fn_base=fn_tbl), ['reg']),
                  'init2': (offset_loop(1, off_base=off_tbl + 0x40, fn_base=fn_tbl + 0x40), ['reg'])}
        got2 = [(fn_tbl + 8 * i, nm) for i, nm in enumerate(names)] + [(fn_tbl + 0x40, 'other_fn')]
        dup = image(funcs2, names=names, table=False, got=got2)
        s = STRINGS
        for i, nm in enumerate(names):
            struct.pack_into('<i', dup, off_tbl + 4 * i, s - off_tbl)
            s += len(nm) + 1
        struct.pack_into('<i', dup, off_tbl + 0x40, STRINGS - (off_tbl + 0x40))
        out, why = find(dup)
        self.assertNotIn('target', out, why)
        self.assertEqual(out.get('qs'), (CTX + 8 * 11, 0x4c, 0x30, 0xa8, 0x68), why)

    def test_code_registration_twice_is_none(self):
        # the same name registered with two functions: neither is taken
        names = (unity_fps.TFR, unity_fps.TFR + 'X', unity_fps.VSYNC)
        two = lambda at, reg: register((unity_fps.TFR,))(at, reg)[:-1] + [ADRP(1, at + 20, GOT), LDRX(1, 1, (GOT & 0xfff) // 8 + 1), ADRP(0, at + 28, STRINGS),
                                                                         ADDI(0, 0, STRINGS & 0xfff), bl(at + 36, reg), RET]
        funcs = {'reg': lambda at: [RET], 'other': lambda at: [RET], unity_fps.TFR: setter, 'init': (two, ['reg'])}
        out, why = find(image(funcs, names=names, table=False, got=[(GOT, unity_fps.TFR), (GOT + 8, 'other')]))
        self.assertNotIn('target', out, why)

    def test_unread_getter_is_red(self):
        out, why = find(image({unity_fps.TFR: setter, unity_fps.VSYNC: lambda at: [movz(0, 1), RET]}))
        self.assertEqual(out, {'target': TFR_G}, why)
        self.assertIn('[RED] vSyncCount getter', why)

    def test_names_without_functions(self):
        out, why = find(image({unity_fps.TFR: setter, unity_fps.VSYNC: getter6000}, table=False))
        self.assertEqual(out, {}, why)

    def test_not_unity(self):
        out, why = find(image({}, names=('Foo::bar',)))
        self.assertEqual(out, {}, why)

    def test_nvn_vblank_without_internal_call_table(self):
        out, why = find(nvn_image())
        self.assertEqual(out, {'nvn': (NVN_COUNT, NVN_PERIOD)}, why)

    def test_nvn_vblank_relocated_fresh_stamp(self):
        for account_wait in (False, True):
            with self.subTest(account_wait=account_wait):
                out, why = find(nvn_image(wait=lambda at, aw=account_wait: nvn_wait(at, fresh=True, account_wait=aw)))
                self.assertEqual(out, {'nvn': (NVN_COUNT, NVN_PERIOD), 'nvn_single_vblank': True}, why)
        # Breaking the fresh-stamp check or consumed-stamp store keeps nvn without nvn_single_vblank.
        for index, bits in ((24, 1 << 10), (27, 1), (33, 1)):
            def broken_wait(at, index=index, bits=bits):
                words = nvn_wait(at, fresh=True)
                words[index] ^= bits
                return words
            with self.subTest(index=index):
                out, why = find(nvn_image(wait=broken_wait))
                self.assertEqual(out, {'nvn': (NVN_COUNT, NVN_PERIOD)}, why)

    def test_nvn_vblank_requires_the_engine_and_matching_wait(self):
        for img in (nvn_image(marker=False),
                    nvn_image(wait=lambda at: nvn_wait(at, NVN_PERIOD + 4)),
                    nvn_image(setter=lambda at: nvn_setter(at)[:13] + [RET, 0xbd000100])):
            out, why = find(img)
            self.assertNotIn('nvn', out, why)

    def test_nvn_vblank_rejects_multiple_distinct_pairs(self):
        out, why = find(nvn_image(duplicate=True))
        self.assertNotIn('nvn', out, why)

    def test_nvn_vblank_adjacent_count_and_period(self):
        for alternate in (False, True):
            with self.subTest(alternate=alternate):
                out, why = find(nvn_image(setter=nvn_adjacent_setter, wait=lambda at, alternate=alternate: nvn_adjacent_wait(at, alternate=alternate)))
                self.assertEqual(out, {'nvn': (NVN_COUNT, NVN_COUNT + 4), 'nvn_single_vblank': True}, why)

    def test_nvn_vblank_adjacent_layout_requires_matching_loads(self):
        for img in (nvn_image(setter=nvn_adjacent_setter, wait=lambda at: nvn_adjacent_wait(at, NVN_PERIOD)),
                    nvn_image(setter=lambda at: nvn_adjacent_setter(at, store=NVN_COUNT + 8), wait=nvn_adjacent_wait)):
            out, why = find(img)
            self.assertNotIn('nvn', out, why)

    def test_nvn_vblank_adjacent_layout_requires_fresh_stamp(self):
        def without_fresh_stamp(at):
            words = nvn_adjacent_wait(at)
            words[25] = RET   # replace the branch that accepts only a newer stamp
            return words

        out, why = find(nvn_image(setter=nvn_adjacent_setter, wait=without_fresh_stamp))
        self.assertNotIn('nvn', out, why)

    def test_nvn_vblank_adjacent_layout_consumes_the_stamp_it_waited_for(self):
        for index, bits in ((9, 1), (23, 1 << 5), (32, 1)):
            # Change the entry branch, the previous stamp's base, or the final store's source.
            def broken_wait(at, index=index, bits=bits):
                words = nvn_adjacent_wait(at, alternate=True)
                words[index] ^= bits
                return words

            with self.subTest(index=index):
                out, why = find(nvn_image(setter=nvn_adjacent_setter, wait=broken_wait))
                self.assertNotIn('nvn', out, why)


if __name__ == '__main__':
    unittest.main()
