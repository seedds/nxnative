# The frame clock uses the mode byte for both the present interval and the simulation step.
# Mode 0 is one 60 Hz tick per frame; mode 1 is two. Keep the engine's own timing paths.
import bisect
import struct

from nso_match import Function, MatchError, _relative, _signed

# 60 Hz frame-time thresholds in nanoseconds (4/60 s, 3/60 s, 2/60 s, 1/60 s):
# each loaded as `movz wR, #lo16; movk wR, #hi16, lsl #16`.
_frame_thresholds = (
    (0x52881560, 0x72a07f20),  # 0x03f940ab = 66,666,667 ns (4/60 s)
    (0x529e1000, 0x72a05f40),  # 0x02faf080 = 50,000,000 ns (3/60 s)
    (0x52940ac0, 0x72a03f80),  # 0x01fca056 = 33,333,334 ns (2/60 s)
    (0x528a0560, 0x72a01fc0),  # 0x00fe502b = 16,666,667 ns (1/60 s)
)


def _has_mov_pair(ws, lo_mask, hi_mask):
    return any(
        (ws[i] & 0xffffffe0) == lo_mask
        and (ws[i + 1] & 0xffffffe0) == hi_mask
        and (ws[i] & 31) == (ws[i + 1] & 31)
        for i in range(len(ws) - 1)
    )


def _has_overflow_cap(ws, mode_reg):
    """Verify the 5/60 s (83,333,333.0 ns = 0x4193de4354000000) overflow clamp setting mode_reg = 4."""
    has_83ms = any(
        (ws[i] & 0xffffffe0) == 0xd2aa8000          # movz xR, #0x5400, lsl #16
        and (ws[i + 1] & 0xffffffe0) == 0xf2dbc860  # movk xR, #0xde43, lsl #32
        and (ws[i + 2] & 0xffffffe0) == 0xf2e83260  # movk xR, #0x4193, lsl #48
        and (ws[i] & 31) == (ws[i + 1] & 31) == (ws[i + 2] & 31)
        for i in range(len(ws) - 2)
    )
    return has_83ms and (0x52800080 | mode_reg) in ws  # mov w<mode_reg>, #4


def _is_singleton_getter(module, target):
    """3-instruction leaf returning a global address (`adrp x0; add/ldr x0; ret`)."""
    if module.functions.get(target) != target + 12:
        return False
    w0, w1, w2 = struct.unpack_from('<3I', module.image, target)
    return (
        (w0 & 0x9f00001f) == 0x90000000
        and ((w1 & 0xffc003ff) == 0x91000000 or (w1 & 0xffc003ff) == 0xf9400000)
        and w2 == 0xd65f03c0
    )


def _is_interval_setter(module, target):
    """2-instruction leaf storing w1 into [x0, #imm] (`str w1, [x0, #imm]; ret`)."""
    if module.functions.get(target) != target + 8:
        return False
    w0, w1 = struct.unpack_from('<2I', module.image, target)
    return (w0 & 0xffc003ff) == 0xb9000001 and w1 == 0xd65f03c0


def _locate_za_60fps(module):
    """Locate Legends Z-A's frame-clock mode-byte load structurally."""
    img = module.image
    text_end = min(module.text_end, len(img))
    starts = sorted(module.functions)
    cand_fns = set()
    pos = 0
    while True:
        hit = img.find(b'\x15\x88\x52', pos, text_end)
        if hit < 0:
            break
        pos = hit + 1
        if hit % 4 != 1:
            continue
        at = hit - 1
        w = struct.unpack_from('<I', img, at)[0]
        if (w & 0xffffffe0) != 0x52881560:
            continue
        idx = bisect.bisect_right(starts, at) - 1
        if idx >= 0:
            fn_start = starts[idx]
            if fn_start <= at < module.functions[fn_start]:
                cand_fns.add(fn_start)

    matches = []
    for fn_start in sorted(cand_fns):
        fn = Function(module, fn_start, [])
        ws = fn.words
        if not all(_has_mov_pair(ws, lo, hi) for lo, hi in _frame_thresholds):
            continue
        targets = fn.branch_targets()
        sites = []
        for i, w in enumerate(ws):
            if (w & 0xffc00000) != 0x39c00000:  # ldrsb wM, [xB, #mode_off]
                continue
            mode_reg = w & 31
            base_reg = (w >> 5) & 31
            mode_off = (w >> 10) & 0xfff
            if not (19 <= mode_reg <= 28) or base_reg == 31 or mode_off >= 0xfff:
                continue
            # Straight-line sequence after ldrsb:
            # 1) adjacent ldrb wF, [xB, #(mode_off + 1)], cmp wF, #0, csel wS, wM, wT, eq
            # 2) bl get_singleton; ldr x0, [x0]; mov w1, wM; bl set_present_interval
            # 3) cmp wS, wM; csel wM, ...
            want_flag_ldrb = 0x39400000 | ((mode_off + 1) << 10) | (base_reg << 5)
            want_mov_w1 = 0x2a0003e1 | (mode_reg << 16)
            saw_flag = False
            step_reg = None
            bl_targets = []
            saw_mov_w1 = False
            saw_max_cmp = False
            for j in range(i + 1, min(i + 14, len(ws))):
                u = ws[j]
                if (fn_start + j * 4) in targets:
                    break
                if (u & 0xfc000000) == 0x94000000:  # bl target
                    tgt = fn_start + j * 4 + _signed(u & 0x3ffffff, 26) * 4
                    bl_targets.append((j, tgt))
                    continue
                if _relative(u) or u == 0xd65f03c0:
                    break
                if not saw_flag and (u & 0xffffffe0) == want_flag_ldrb:
                    saw_flag = True
                elif saw_flag and step_reg is None and (u & 0xffe0fc00) == 0x1a800000:  # csel wS, wN, wK, eq
                    if ((u >> 5) & 31) == mode_reg or ((u >> 16) & 31) == mode_reg:
                        step_reg = u & 31
                elif u == want_mov_w1:
                    saw_mov_w1 = True
                elif (len(bl_targets) == 2 and step_reg is not None
                      and (u & 0xffe0fc1f) == 0x6b00001f):  # cmp wA, wB
                    regs = {(u >> 5) & 31, (u >> 16) & 31}
                    if regs == {step_reg, mode_reg}:
                        saw_max_cmp = True
                        break
            if (saw_flag and step_reg is not None and saw_mov_w1 and saw_max_cmp
                    and len(bl_targets) == 2
                    and _is_singleton_getter(module, bl_targets[0][1])
                    and _is_interval_setter(module, bl_targets[1][1])
                    and _has_overflow_cap(ws, mode_reg)):
                sites.append((i * 4, w, mode_reg))
        if len(sites) > 1:
            raise MatchError(f'ambiguous Z-A frame-clock mode loads in {fn_start:#x}')
        if len(sites) == 1:
            delta, old_word, mode_reg = sites[0]
            old_hex = old_word.to_bytes(4, 'little').hex()
            new_hex = (0x2a1f03e0 | mode_reg).to_bytes(4, 'little').hex()  # mov w<mode_reg>, wzr
            matches.append((fn_start, [(delta, old_hex, new_hex, 'select one vsync in the frame clock')]))

    if len(matches) != 1:
        raise MatchError(f'expected 1 Legends Z-A frame clock, found {len(matches)}')
    return matches[0]


MATCH_CUTS = {'main': [
    {
        'name': 'Legends Z-A native 60 fps mode',
        'locate': _locate_za_60fps,
    },
]}

BINDING = [
    {'what': 'Legends Z-A native 60 fps mode', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the same game clock input controls presentation and simulation. The host and SDK see the resulting present interval",
     'checked': "structural locator verified with byte-identical rewrite parity on Z-A 1.0.0 (main+0x19e3730, cut +0x78) and 2.0.2 (main+0x1b29660, cut +0x78); clean fail-closed rejection on Scarlet 1.0.0 and 4.0.0"},
]
