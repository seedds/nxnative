"""Skip the boot system-data minimum-display hold that deadlocks on fast storage."""
import struct

from nso_match import MatchError, locator_searches

boot_sysload_hold = 'Atelier Lydie & Suelle DX boot system-load banner deadlock'
_nop_hex = struct.pack('<I', 0xd503201f).hex()


def _locate_boot_sysload_hold(module):
    """Locate the boot scene's `cbnz wG, ...` that stalls waiting for a 1.0 s banner timer.

    When SaveLoadNX_ExecuteSystemLoad finishes in under one 60 Hz frame on fast storage,
    the main thread never sees the in-flight status (3) that opens the "Loading System Data"
    banner; the banner stays closed, its 1.0 s timer never ticks, and state 2 loops forever
    once system-data-loaded is set. NOPping the `cbnz` lets state 2 close the dialog (a safe
    no-op when unopened) and advance to state 3 immediately after load completion.
    """
    img = module.image
    fn_of, scan_words = locator_searches(module)
    matches = []

    for pc in scan_words([0x710f9c1f]):  # cmp w0, #0x3e7
        bounds = fn_of(pc)
        if bounds is None or pc + 52 > bounds[1]:
            continue
        w1, w2, w3, w4, w5, w6, w7, w8, w9, w10, w11, w12 = struct.unpack_from('<12I', img, pc + 4)
        if (w1 & 0xff00001f) != 0x54000001:  # b.ne <still loading>
            continue
        if (w2 & 0xffc00000) != 0xbd400000:  # ldr sA, [xB, #timer_off]
            continue
        s_a, x_b = w2 & 31, (w2 >> 5) & 31
        if (w3 & 0xffffffe0) != 0x1e2e1000:  # fmov sC, #1.0
            continue
        s_c = w3 & 31
        if w4 != (0x1e202000 | (s_c << 16) | (s_a << 5)):  # fcmp sA, sC
            continue
        if w5 != 0x540000a5:  # b.pl +20 -> state = 3
            continue
        if (w6 & 0x9f000000) != 0x90000000:  # adrp xG, ...
            continue
        x_g = w6 & 31
        if (w7 & 0xffc003ff) != (0xf9400000 | (x_g << 5) | x_g):  # ldr xG, [xG, #got_off]
            continue
        if w8 != (0x39400000 | (x_g << 5) | x_g):  # ldrb wG, [xG]
            continue
        if (w9 & 0xff00001f) != (0x35000000 | x_g):  # cbnz wG, <return>
            continue
        if (w10 & 0xffc003ff) != (0xf9400000 | (x_b << 5)):  # ldr x0, [xB, #dialog_off]
            continue
        if (w11 & 0xffffffe0) not in (0x320007e0, 0x52800060):  # mov wS, #3
            continue
        w_s = w11 & 31
        if (w12 & 0xffc003ff) != (0xb9000000 | (x_b << 5) | w_s):  # str wS, [xB, #state_off]
            continue
        fn_start = bounds[0]
        cut_off = pc + 36 - fn_start
        matches.append((fn_start, [(cut_off, struct.pack('<I', w9).hex(), _nop_hex, boot_sysload_hold)]))

    if len(matches) != 1:
        raise MatchError(f'expected 1 boot system-load banner wait, found {len(matches)}')
    return matches[0]


MATCH_CUTS = {'main': [{
    'name': boot_sysload_hold,
    'locate': _locate_boot_sysload_hold,
}]}

BINDING = [
    {'what': boot_sysload_hold, 'now': 'game', 'goal': 'game', 'purpose': 'race',
     'checked': 'disassembled boot scene state 2 (main+0x1327b0..0x132ec0), status getter 0xd6560, dialog 0x2f880, and SaveLoadNX_ExecuteSystemLoad 0x40b00 on 1.0.3 (v196608); structural match verified on both 1.0.3 (main+0x1329b0) and base 1.0.0 (main+0x132620), with 5/5 clean boots on Mac',
     'why': 'game-specific race in the boot scene: when SaveLoadNX_ExecuteSystemLoad finishes in under one frame on fast storage, the loading banner never opens, its 1.0 s hold timer stays 0.0, and state 2 deadlocks'},
]
