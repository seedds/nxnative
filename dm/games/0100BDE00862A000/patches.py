"""Keep Mario Tennis Aces at 60 fps when the Adventure map camera is still."""

import struct

from loader_census import adrp, ldr64
from nso_match import MatchError

half_rate_rule = 'Mario Tennis Aces 60 fps render scheduler'


def _signed(n, bits):
    return n - (1 << bits) if n & (1 << (bits - 1)) else n


def _rel_target(word, off):
    if word & 0xfc000000 == 0x14000000:
        return off + _signed(word & 0x3ffffff, 26) * 4
    if word & 0x7e000000 == 0x34000000:
        return off + _signed((word >> 5) & 0x7ffff, 19) * 4
    if word & 0x7e000000 == 0x36000000:
        return off + _signed((word >> 5) & 0x3fff, 14) * 4
    return None


def _got_slot(words, base, off, reg):
    i = off // 4
    if i < 0 or i + 1 >= len(words):
        return None
    page = adrp(words[i], base + off)
    load = ldr64(words[i + 1])
    if page is None or load is None or page[0] != reg or load[:2] != (reg, reg):
        return None
    return page[1] + load[2]


def find_half_rate_check(fn):
    """Locate the half-rate render-skip check in the frame scheduler.

    The scheduler sets g_shouldRender = 1 each 60 Hz tick, throttles out-of-focus
    frames to 15 fps via nn::oe::GetCurrentFocusState, and otherwise checks the
    Adventure map's static-camera half-rate flag to alternate g_shouldRender =
    ~(g_frameCount) & 1 (30 fps, present interval 2). At 60 fps, treat the
    half-rate flag load as zero while keeping focus throttling and the original
    30 fps path intact when DM_FPS_TARGET=30.
    """
    if len(fn.calls) != 1:
        raise MatchError(f'expected 1 GetCurrentFocusState call, found {len(fn.calls)}')
    call_off = fn.calls[0]
    words = fn.words
    size = len(words) * 4

    # When focus returns, the check branches back to the half-rate flag load.
    back_off = call_off + 0x20
    if back_off + 4 > size:
        raise MatchError('focus-return branch is past function end')
    if (words[(call_off + 4) // 4] != 0x7100041f       # cmp w0, #1
            or words[(call_off + 8) // 4] != 0x1a9f17e8  # cset w8, eq
            or words[(call_off + 12) // 4] != 0x39000288):  # strb w8, [x20]
        raise MatchError('unexpected focus-state check after GetCurrentFocusState')
    half_off = _rel_target(words[back_off // 4], back_off)
    if half_off is None or not 0x24 <= half_off < call_off - 0x28 or half_off % 4:
        raise MatchError('focus-return branch does not target the half-rate block')

    # Verify the default 60 fps store, focus branch, half-rate guard and parity toggle.
    load_off = half_off + 8
    cbz_half = words[(half_off + 12) // 4]
    tbnz_skip = words[(half_off + 16) // 4]
    branch_store = words[(half_off + 40) // 4]
    done_off = _rel_target(cbz_half, half_off + 12)
    store_off = _rel_target(branch_store, half_off + 40)
    focus_off = _rel_target(words[(half_off - 8) // 4], half_off - 8)
    if (done_off is None or store_off is None or focus_off is None
            or store_off != done_off - 4
            or _rel_target(tbnz_skip, half_off + 16) != done_off
            or not half_off + 44 <= focus_off < call_off < store_off < size):
        raise MatchError('half-rate control flow does not match')

    if (words[(half_off - 28) // 4] != 0x320003e8      # mov w8, #1
            or words[(half_off - 24) // 4] != 0x39000268  # strb w8, [x19]
            or words[(half_off - 12) // 4] != 0x39400288  # ldrb w8, [x20]
            or words[(half_off - 4) // 4] != 0x2a1f03e8   # mov w8, wzr
            or words[load_off // 4] != 0x39400129         # ldrb w9, [x9]
            or words[(half_off + 28) // 4] != 0xb9400108  # ldr w8, [x8]
            or words[(half_off + 32) // 4] != 0x2a2803e8  # mvn w8, w8
            or words[(half_off + 36) // 4] != 0x12000108  # and w8, w8, #1
            or words[store_off // 4] != 0x39000268):      # strb w8, [x19]
        raise MatchError('half-rate instruction sequence does not match')

    half_got = _got_slot(words, fn.start, half_off, 9)
    frame_got_half = _got_slot(words, fn.start, half_off + 20, 8)
    frame_got_focus = _got_slot(words, fn.start, focus_off, 21)
    if half_got is None or frame_got_half is None or frame_got_half != frame_got_focus:
        raise MatchError('half-rate or frame-counter GOT loads do not match')

    old = struct.pack('<I', 0x39400129).hex()  # ldrb w9, [x9]
    new = struct.pack('<I', 0x2a1f03e9).hex()  # mov w9, wzr
    return [(load_off, old, new, 'ignore the Adventure map half-rate flag at 60 fps')]


MATCH_CUTS = {'main': [{
    'name': half_rate_rule,
    'fps_60': True,
    'calls': ('_ZN2nn2oe20GetCurrentFocusStateEv', '_ZN2nn2os13ConvertToTickENS_8TimeSpanE'),
    'find': find_half_rate_check,
}]}

BINDING = [
    {'what': half_rate_rule, 'now': 'game', 'goal': 'engine', 'purpose': 'frame rate',
     'blocked': 'other supported Camelot titles (Mario Golf: Super Rush, Mario Tennis Fever) already run at 60 fps and ship game code in an NRO not on the local drives',
     'checked': 'verified import-anchored match and rewritten trampolines on Mario Tennis Aces 1.0.0 and 3.1.1; all other g_half_rate references audited in both builds',
     'why': 'Camelot\'s core render scheduler halves rendering and doubles the NVN present interval whenever the Adventure map static-camera flag is set; clearing that read at 60 fps keeps every focused 60 Hz tick rendered while DM_FPS_TARGET=30 restores original timing'},
]
