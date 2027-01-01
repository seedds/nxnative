"""Atelier Yumia structural patches: 60 Hz interval selection and iOS 15 GiB VA reservation."""
import struct

from nso_match import MatchError

native_interval = 'Atelier Yumia native 60 Hz interval'
va_reservation = 'Atelier Yumia 60 GiB address region to 15 GiB for iOS'

_mov_60g_masks = (0xd2c001e0, 0xb2600fe0)  # movz xR, #0xf, lsl #32 / orr xR, xzr, #0xf00000000
_mov_15g_base = 0xb2620fe0                 # orr xR, xzr, #0x3c0000000 (15 GiB)


def _pack_words(*words):
    return struct.pack(f'<{len(words)}I', *(w & 0xffffffff for w in words)).hex()


def _writes_gpr(w, reg):
    """Conservatively check whether AArch64 instruction word w may modify x<reg>/w<reg>."""
    if w == 0xd503201f:  # nop
        return False
    if (w & 0xfc000000) == 0x94000000 or (w & 0xfffffc1f) == 0xd63f0000:  # bl / blr clobber x0-x18
        return reg <= 18
    if (w & 0x1c000000) == 0x14000000:  # b / cbz / tbz / b.cond / ret / br
        return False
    if (w & 0x3b000000) == 0x39000000 and not (w & 0x00400000):  # unsigned-offset str*
        return False
    if (w & 0x3e000000) == 0x28000000:  # ldp / stp / ldnp / stnp
        rn_wb = bool(w & 0x00800000) and ((w >> 5) & 31) == reg
        if not (w & 0x00400000):  # store pair
            return rn_wb
        return (w & 31) == reg or ((w >> 10) & 31) == reg or rn_wb
    if (w & 0x3b200c00) == 0x38000000 and not (w & 0x00400000):  # unscaled stur*
        return False
    if (w & 0x3f00001f) == 0x3100001f or (w & 0x3f20001f) == 0x2b00001f:  # cmp/cmn
        return False
    return (w & 31) == reg


def _is_60g_load(w):
    return (w & ~0x1f) in _mov_60g_masks and (w & 31) != 31


def _is_str_x_non_sp(w, reg):
    """Unsigned-offset `str x<reg>, [xRn, #imm]` with Rn != sp/xzr."""
    if (w & 0xffc0001f) != (0xf9000000 | reg):
        return False
    rn = (w >> 5) & 31
    return rn != 31


def _find_va_reservation(fn):
    """Shrink nninitStartup's hardcoded 60 GiB reservation and stored VA capacity to 15 GiB on iOS.

    nninitStartup is main's unique caller of nn::os::AllocateAddressRegion: it stores 0xf00000000
    (60 GiB) into the global VA capacity read by the bump-slot allocator and passes 0xf00000000 as
    the region size without checking the return value. Atelier Yumia's 8 pools span ~7.5-12.8 GiB
    at most (4x Switch 1's 3.21 GiB pool), so 15 GiB fits inside entitled iOS's 16 GiB alias
    region while leaving the untouched 60 GiB layout on Mac via alias_only=True.
    """
    if len(fn.calls) != 1:
        raise MatchError(f'expected 1 AllocateAddressRegion call in nninitStartup, found {len(fn.calls)}')
    call_idx = fn.calls[0] // 4
    ws = fn.words

    if any(_is_60g_load(w) for w in ws[call_idx + 1:]):
        raise MatchError('unexpected 60 GiB load after AllocateAddressRegion')

    loads = [i for i in range(call_idx) if _is_60g_load(ws[i])]
    if len(loads) not in (1, 2):
        raise MatchError(f'expected 1 or 2 60 GiB loads before AllocateAddressRegion, found {len(loads)}')

    arg_idx = None
    cap_idx = None
    for idx in loads:
        rd = ws[idx] & 31
        reaches_call = rd == 1 and not any(_writes_gpr(ws[k], 1) for k in range(idx + 1, call_idx))
        stores_cap = False
        for k in range(idx + 1, call_idx):
            if _is_str_x_non_sp(ws[k], rd):
                stores_cap = True
                break
            if _writes_gpr(ws[k], rd):
                break
        if reaches_call:
            if arg_idx is not None:
                raise MatchError('duplicate 60 GiB size argument load for x1')
            arg_idx = idx
        if stores_cap and (len(loads) == 1 or not reaches_call):
            if cap_idx is not None:
                raise MatchError('duplicate 60 GiB capacity store load')
            cap_idx = idx
        if not reaches_call and not stores_cap:
            raise MatchError(f'60 GiB load at +{idx * 4:#x} (x{rd}) neither feeds x1 nor stores capacity')

    if arg_idx is None or cap_idx is None:
        raise MatchError(f'incomplete 60 GiB setup before AllocateAddressRegion (arg={arg_idx}, cap={cap_idx})')

    cuts = []
    for idx in sorted({arg_idx, cap_idx}):
        old_w = ws[idx]
        rd = old_w & 31
        new_w = _mov_15g_base | rd
        role = 'capacity and region size' if arg_idx == cap_idx else ('region size' if idx == arg_idx else 'VA capacity')
        cuts.append((idx * 4, _pack_words(old_w), _pack_words(new_w),
                     f'Atelier Yumia {role}: 60 GiB -> 15 GiB'))
    return cuts


def _match_refresh_reader(img, start):
    """Verify the adjacent 12-byte refresh-rate reader (`ldr wR, [x0, #off]; str wR, [x1]; ret`) and return #off."""
    w0, w1, w2 = struct.unpack_from('<3I', img, start)
    if (w0 & 0xffc003e0) != 0xb9400000 or w2 != 0xd65f03c0:
        return None
    rr = w0 & 31
    if rr == 31 or w1 != (0xb9000020 | rr):  # str wR, [x1]
        return None
    return ((w0 >> 10) & 0xfff) * 4


def _locate_native_interval(module):
    """Locate the 24-byte native interval reader immediately following the 12-byte refresh-rate reader."""
    img = module.image
    starts = sorted(module.functions)
    matches = []

    for idx in range(1, len(starts)):
        fn_start = starts[idx]
        prev_start = starts[idx - 1]
        if module.functions[fn_start] - fn_start != 24:
            continue
        if module.functions[prev_start] - prev_start != 12 or prev_start + 12 != fn_start:
            continue
        ref_off = _match_refresh_reader(img, prev_start)
        if ref_off is None:
            continue

        w0, w1, w2, w3, w4, w5 = struct.unpack_from('<6I', img, fn_start)
        if w5 != 0xd65f03c0:
            continue
        # +00: ldrb wF, [x0, #flag_off]
        if (w0 & 0xffc003e0) != 0x39400000:
            continue
        flag_reg = w0 & 31
        flag_off = (w0 >> 10) & 0xfff
        if flag_reg == 31:
            continue

        # +04/+08: `cmp wF, #0` and `ldr wI, [x0, #iv_off]` in either order.
        want_cmp = 0x7100001f | (flag_reg << 5)
        if w1 == want_cmp and (w2 & 0xffc003e0) == 0xb9400000:
            w_cmp, w_ldr = w1, w2
        elif w2 == want_cmp and (w1 & 0xffc003e0) == 0xb9400000:
            w_ldr, w_cmp = w1, w2
        else:
            continue

        iv_reg = w_ldr & 31
        iv_off = ((w_ldr >> 10) & 0xfff) * 4
        if iv_reg in (flag_reg, 31):
            continue
        # The interval field sits immediately after the refresh-rate field (+0x280 -> +0x284),
        # and the disable flag follows it (+0x288 in 1.0.0, +0x28c in 1.2.1).
        if iv_off != ref_off + 4 or not (iv_off < flag_off <= iv_off + 0x40):
            continue

        # +0c: `csel wO, wzr, wI, eq` or `csel wO, wI, wzr, ne`
        # +10: `str wO, [x1]`
        out_reg = w3 & 31
        if out_reg == 31:
            continue
        want_csel_eq = 0x1a8003e0 | (iv_reg << 16) | out_reg
        want_csel_ne = 0x1a9f1000 | (iv_reg << 5) | out_reg
        if w3 not in (want_csel_eq, want_csel_ne):
            continue
        if w4 != (0xb9000020 | out_reg):
            continue

        # At 60 fps, translate two ticks to one before the original select handles
        # the disable flag. Keep explicit zero, one and three ticks as written:
        # ldr wI, [x0, #iv_off]; cmp wI, #2; csinc wI, wI, wzr, ne; cmp wF, #0
        old_hex = _pack_words(w1, w2)
        new_hex = _pack_words(
            w_ldr,
            0x7100081f | (iv_reg << 5),                  # cmp wI, #2
            0x1a9f1400 | (iv_reg << 5) | iv_reg,         # csinc wI, wI, wzr, ne
            w_cmp,                                       # cmp wF, #0
        )
        matches.append((fn_start, [(4, old_hex, new_hex, native_interval)]))

    if len(matches) != 1:
        raise MatchError(f'expected 1 Atelier Yumia interval reader, found {len(matches)}')
    return matches[0]


MATCH_CUTS = {'main': [
    {
        'name': native_interval,
        'fps_60': True,
        'locate': _locate_native_interval,
    },
    {
        'name': va_reservation,
        'calls': '_ZN2nn2os21AllocateAddressRegionEPmm',
        'find': _find_va_reservation,
        'alias_only': True,
    },
]}

BINDING = [
    {'what': native_interval, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'structural locator verified with byte-identical rewrite parity on 1.0.0 (main+0x23f4098, flag +0x288) and 1.2.1 (main+0x2476a48, flag +0x28c)',
     'why': 'the title uses this interval for NVN presentation and engine timing. Selecting one tick here also covers later settings writes and preserves the original mode.'},
    {'what': va_reservation, 'now': 'game', 'goal': 'game', 'purpose': 'address space',
     'checked': 'structural locator verified offline on 1.0.0 (main+0x242ceb0) and 1.2.1 (main+0x24aff80), and Mac 16 GiB alias boot under DM_ALIAS_SIZE=0x400000000 DM_KEEP_ALIAS_CUTS=1',
     'why': 'Gust hardcodes a 60 GiB VA reservation in nninitStartup without checking failure, while the game pools stay under 15 GiB; shrinking to 15 GiB fits entitled iOS 16 GiB alias regions (increased-memory-limit) and alias_only restores 60 GiB on Mac.'},
]
