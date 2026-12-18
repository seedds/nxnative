"""Switch 2 RE Engine virtual allocator (32 GiB) and QueryMemoryInfo GPU budget clamp (16 GiB)
locator tests (dm/tools/re_engine_region.py) on synthetic images, no game files:
- single-hop (RE Village / RE Requiem) and 2-hop non-FDE thunk (PRAGMATA / MH Stories 3) forms,
- movz and orr encodings, str and stp stores in QMI fn 1,
- clean non-matches (no [RED]) for non-RE-Engine binaries,
- fail-closed [RED] diagnostics for partial, ambiguous, or invalid-register matches."""
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import re_engine_region as rer


class _SynthModule:
    def __init__(self, *, funcs, code_writes, imports, text_end=0x1000):
        img = bytearray(text_end)
        for addr, words in code_writes:
            for i, w in enumerate(words):
                struct.pack_into('<I', img, addr + i * 4, w)
        self.image = bytes(img)
        self.text_end = text_end
        self.text = struct.unpack_from(f'<{text_end // 4}I', self.image)
        self.functions = dict(funcs)
        self._imports = dict(imports)

    def callers(self, sym):
        targets = {addr for addr, name in self._imports.items() if name == sym}
        out = {}
        for fn, end in self.functions.items():
            hits = []
            for p in range(fn, end, 4):
                w = self.text[p // 4]
                if (w & 0xFC000000) == 0x94000000:
                    imm = w & 0x3FFFFFF
                    if imm & 0x2000000:
                        imm -= 0x4000000
                    if p + imm * 4 in targets:
                        hits.append(p - fn)
            if hits:
                out[fn] = hits
        return out


def _b_imm26(op, pc, tgt):
    return op | (((tgt - pc) // 4) & 0x3FFFFFF)


def _build(
    *,
    two_hop=False,
    use_movz=True,
    r_val=8,
    r_cap=9,
    alloc_sym=rer.ALLOC_REGION,
    pages_sym=rer.ALLOC_PAGES,
    drop_610000=False,
    drop_2e8=False,
    wrong_32g=False,
    dup_caller=False,
    wrong_16g=False,
    drop_qmi_pre=False,
    drop_256m=False,
    qmi_no_ret=False,
    dup_qmi=False,
):
    plt_alloc, plt_pages, plt_qmi = 0x100, 0x110, 0x120
    va_init, mid_fn, thunk, caller_fn, qmi_pre, qmi_fn, qmi_fn2 = 0x200, 0x400, 0x4FC, 0x600, 0x780, 0x800, 0xA00

    arg_init = 1 if two_hop else 4
    r_saved, r_tmp, r_al = (20, 8, 21) if two_hop else (21, 9, 22)
    vi = [
        0xD503237F,
        0xAA0003E0 | (arg_init << 16) | r_saved,
        0x52A00C21 if not drop_610000 else 0x52A00C01,
        _b_imm26(0x94000000, va_init + 12, plt_alloc),
        0x52A00C21,
        _b_imm26(0x94000000, va_init + 20, plt_pages),
        0x529FFFE8,
        0x8B080000 | (r_saved << 5) | r_tmp,
        0x9270BC00 | (r_tmp << 5) | r_al,
        0x52805D02 if not drop_2e8 else 0x52805CE2,
        0xAA0003E1 | (r_al << 16),
        _b_imm26(0x94000000, va_init + 44, plt_alloc),
        0xD65F0FFF,
    ]

    arg_top = 3 if two_hop else 4
    w32 = (0xD2C00100 | arg_top) if use_movz else (0xB25D03E0 | arg_top)
    if wrong_32g:
        w32 = 0xD2C00080 | arg_top

    cw = [(va_init, vi)]
    funcs = {va_init: va_init + len(vi) * 4}

    if two_hop:
        mf = [
            0xD503237F,
            0xAA0203E1,
            _b_imm26(0x94000000, mid_fn + 8, va_init),
            0xD65F0FFF,
        ]
        tk = [
            0xAA0303E2,
            _b_imm26(0x14000000, thunk + 4, mid_fn),
        ]
        cf = [0xD503237F, w32, _b_imm26(0x94000000, caller_fn + 8, thunk), 0xD65F0FFF]
        cw.extend([(mid_fn, mf), (thunk, tk), (caller_fn, cf)])
        funcs[mid_fn] = mid_fn + len(mf) * 4
        funcs[caller_fn] = caller_fn + len(cf) * 4
    else:
        cf = [0xD503237F, w32, _b_imm26(0x94000000, caller_fn + 8, va_init), 0xD65F0FFF]
        cw.append((caller_fn, cf))
        funcs[caller_fn] = caller_fn + len(cf) * 4

    if dup_caller:
        dc = [0xD503237F, w32, _b_imm26(0x94000000, 0x700 + 8, va_init), 0xD65F0FFF]
        cw.append((0x700, dc))
        funcs[0x700] = 0x700 + len(dc) * 4

    w16 = (0xD2C00080 | r_cap) if use_movz else (0xB25E03E0 | r_cap)
    if wrong_16g:
        w16 = 0xD2C00100 | r_cap

    r_pre_cap = 10 if not two_hop else r_cap
    if not drop_qmi_pre:
        w16_pre = (0xD2C00080 | r_pre_cap) if use_movz else (0xB25E03E0 | r_pre_cap)
        if wrong_16g:
            w16_pre = 0xD2C00100 | r_pre_cap
        qp = [
            0xD503237F,
            _b_imm26(0x94000000, qmi_pre + 4, plt_qmi),
            w16_pre,
            0xD503201F,
            0xD503201F,
            0x52A2000B if not drop_256m else 0x52A1000B,
            0xEB00001F | (r_val << 5) | (r_pre_cap << 16),
            0x9A803000 | (r_pre_cap << 16) | (r_val << 5) | r_val,
            0x926A3000 | (r_val << 5) | r_val,
            (0xA9002920 | r_val) if two_hop else (0xF9000120 | r_val),
            0xD65F0FFF,
        ]
        cw.append((qmi_pre, qp))
        funcs[qmi_pre] = qmi_pre + len(qp) * 4

    def make_qmi(base):
        return [
            0xD503237F,
            _b_imm26(0x94000000, base + 4, plt_qmi),
            0xEB00001F | (r_val << 5) | (r_cap << 16),
            0x9A803000 | (r_cap << 16) | (r_val << 5) | r_val,
            w16,
            0xEB00001F | (r_val << 5) | (r_cap << 16),
            0x9A803000 | (r_cap << 16) | (r_val << 5) | r_val,
            0x926A3000 | (r_val << 5) | (8 if qmi_no_ret else 0),
            0xF9000108 if qmi_no_ret else 0x910203FF,
            0xD65F0FFF,
        ]

    qf = make_qmi(qmi_fn)
    cw.append((qmi_fn, qf))
    funcs[qmi_fn] = qmi_fn + len(qf) * 4
    if dup_qmi:
        qf2 = make_qmi(qmi_fn2)
        cw.append((qmi_fn2, qf2))
        funcs[qmi_fn2] = qmi_fn2 + len(qf2) * 4

    mod = _SynthModule(
        funcs=funcs,
        code_writes=cw,
        imports=[
            (plt_alloc, alloc_sym),
            (plt_pages, pages_sym),
            (plt_qmi, rer.QUERY_MEM),
        ],
    )
    return mod, {
        'va': (caller_fn + 4, arg_top),
        'qmi_pre': (qmi_pre + 8, r_pre_cap),
        'qmi_ret': (qmi_fn + 16, r_cap),
    }


class ReEngineRegionTest(unittest.TestCase):
    def test_single_hop_requiem_village_form(self):
        mod, want = _build(two_hop=False, use_movz=True, r_val=8, r_cap=9)
        sites, why = rer.locate(mod)
        self.assertEqual(sites, want, why)
        self.assertFalse(why.startswith('[RED] '), why)

    def test_two_hop_thunk_pragmata_form(self):
        mod, want = _build(two_hop=True, use_movz=False, r_val=10, r_cap=11)
        sites, why = rer.locate(mod)
        self.assertEqual(sites, want, why)
        self.assertFalse(why.startswith('[RED] '), why)

    def test_non_re_engine_binaries_are_not_red(self):
        for label, mod in (
            ('wrong_alloc_import', _build(alloc_sym='_ZN2nn2os17FreeAddressRegionEm')[0]),
            ('wrong_pages_import', _build(pages_sym='_ZN2nn2os15FreeMemoryPagesEmm')[0]),
            ('missing_610000', _build(drop_610000=True)[0]),
            ('missing_2e8', _build(drop_2e8=True)[0]),
            ('non_switch2_constants', _build(wrong_32g=True, wrong_16g=True)[0]),
        ):
            with self.subTest(label=label):
                sites, why = rer.locate(mod)
                self.assertIsNone(sites)
                self.assertFalse(why.startswith('[RED] '), why)

    def test_partial_or_ambiguous_switch2_matches_are_red(self):
        for label, mod in (
            ('wrong_32g_with_16g_qmi', _build(wrong_32g=True)[0]),
            ('dup_caller', _build(dup_caller=True)[0]),
            ('wrong_16g_with_32g_va', _build(wrong_16g=True)[0]),
            ('missing_qmi_pre', _build(drop_qmi_pre=True)[0]),
            ('missing_256m', _build(drop_256m=True)[0]),
            ('qmi_no_ret_x0', _build(qmi_no_ret=True)[0]),
            ('dup_qmi', _build(dup_qmi=True)[0]),
            ('x18_cap_reg', _build(r_cap=18)[0]),
        ):
            with self.subTest(label=label):
                sites, why = rer.locate(mod)
                self.assertIsNone(sites)
                self.assertTrue(why.startswith('[RED] '), why)


if __name__ == '__main__':
    unittest.main()
