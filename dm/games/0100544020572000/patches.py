"""Select Atelier Yumia's one-tick graphics and engine interval at 60 fps."""
import struct

from nso_match import MatchError

native_interval = 'Atelier Yumia native 60 Hz interval'


def _pack_words(*words):
    return struct.pack(f'<{len(words)}I', *(w & 0xffffffff for w in words)).hex()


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


MATCH_CUTS = {'main': [{
    'name': native_interval,
    'fps_60': True,
    'locate': _locate_native_interval,
}]}

BINDING = [
    {'what': native_interval, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'structural locator verified with byte-identical rewrite parity on 1.0.0 (main+0x23f4098, flag +0x288) and 1.2.1 (main+0x2476a48, flag +0x28c)',
     'why': 'the title uses this interval for NVN presentation and engine timing. Selecting one tick here also covers later settings writes and preserves the original mode.'},
]
