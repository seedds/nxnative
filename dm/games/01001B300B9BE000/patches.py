# Diablo III: Eternal Collection (01001B300B9BE000): the rewriter's patches of this game's own builds.
import struct
from nso_asm import NOP
from nso_match import MatchError, locator_searches


def _hex(word):
    return struct.pack('<I', word & 0xFFFFFFFF).hex()


def _locate_job_ring_consumer_barriers(module):
    # GitHub issue #4807 (iPad mini A20 Pro, 2.7.7, SIGSEGV in JobWorker0 at main+0x103888 reading
    # a reused stack frame from a previous job batch): Blizzard's 1,024-slot job ring (+0x04 tail,
    # +0x50 slots[1024], +0x4050 head) orders the producer (stp slot; dmb ish; str tail), but both
    # consumer dequeue loops (JobWorker and WaitForJobs) read tail and slots[head] separated only
    # by `cmp; b.eq` (control dependency, no load->load order on AArch64). On Apple Silicon the
    # speculative `ldp` can observe the stale {fn, arg} from 1,024 jobs earlier. Collapse the
    # 6-instruction signed `(head + 1) % 1024` (head is always in [0, 1023]) to `add` + `and #0x3ff`
    # and place `dmb ishld` in-place before `ldp slots[head]` (off the empty-queue spin path).
    dmb_ish = 0xD5033BBF
    dmb_ishld = 0xD50339BF
    text = module.text
    n = len(text)
    fn_of, _ = locator_searches(module)
    hits = []

    for i in range(n - 17):
        if text[i + 1] != dmb_ish:
            continue
        w0 = text[i]
        if (w0 & 0xFFFFFC00) != 0xB9800000:  # ldrsw xH, [xHeadPtr]
            continue
        h_reg = w0 & 31
        head_ptr = (w0 >> 5) & 31

        w2 = text[i + 2]
        if (w2 & 0xFFFFFC00) != 0xB9400400:  # ldr wT, [xQ, #4]
            continue
        t_reg = w2 & 31
        q_reg = (w2 >> 5) & 31

        w3 = text[i + 3]
        cmp_th = 0x6B00001F | (h_reg << 16) | (t_reg << 5)
        cmp_ht = 0x6B00001F | (t_reg << 16) | (h_reg << 5)
        if w3 not in (cmp_th, cmp_ht):  # cmp wT, wH
            continue
        if (text[i + 4] & 0xFF00001F) != 0x54000000:  # b.eq empty
            continue

        # Signed `(head + 1) % 1024`:
        #   add wP, wH, #1; add wS, wH, #0x400; cmp wP, #0; csinc wS, wS, wH, lt;
        #   and wS, wS, #0xfffffc00; sub wNext, wP, wS
        w5 = text[i + 5]
        if (w5 & 0xFFFFFFE0) != (0x11000400 | (h_reg << 5)):
            continue
        p_reg = w5 & 31
        w6 = text[i + 6]
        if (w6 & 0xFFFFFFE0) != (0x11100000 | (h_reg << 5)):
            continue
        s_reg = w6 & 31
        if text[i + 7] != (0x7100001F | (p_reg << 5)):
            continue
        if text[i + 8] != (0x1A80B400 | (h_reg << 16) | (s_reg << 5) | s_reg):
            continue
        if text[i + 9] != (0x12165400 | (s_reg << 5) | s_reg):
            continue
        w10 = text[i + 10]
        if (w10 & 0xFFFFFFE0) != (0x4B000000 | (s_reg << 16) | (p_reg << 5)):
            continue
        next_reg = w10 & 31

        # Slot load: add xSlot, xQ, xH, lsl #4; ldp xFn, xArg, [xSlot, #0x50]
        w11 = text[i + 11]
        if (w11 & 0xFFFFFFE0) != (0x8B001000 | (h_reg << 16) | (q_reg << 5)):
            continue
        slot_reg = w11 & 31
        w12 = text[i + 12]
        if (w12 & 0xFFFF8000) != 0xA9450000 or ((w12 >> 5) & 31) != slot_reg:
            continue
        if slot_reg != s_reg:  # verify s_reg is dead before add xSlot overwrites it
            continue

        # Head CAS: ldaxr wTmp, [xHeadPtr]; cmp wTmp, wH; b.ne retry; stlxr wTmp, wNext, [xHeadPtr]
        w13 = text[i + 13]
        if (w13 & 0xFFFFFFE0) != (0x885FFC00 | (head_ptr << 5)):
            continue
        tmp_reg = w13 & 31
        w14 = text[i + 14]
        if w14 not in (0x6B00001F | (h_reg << 16) | (tmp_reg << 5),
                       0x6B00001F | (tmp_reg << 16) | (h_reg << 5)):
            continue
        if (text[i + 15] & 0xFF00001F) != 0x54000001:  # b.ne retry
            continue
        if text[i + 16] != (0x8800FC00 | (tmp_reg << 16) | (head_ptr << 5) | next_reg):
            continue

        at = i * 4
        bounds = fn_of(at)
        if bounds is None:
            raise MatchError(f'job ring dequeue at {at:#x} is outside unwind functions')
        fn_start, _ = bounds

        # Confirm the enclosing function derives xHeadPtr = xQ + 0x4050 before the loop.
        has_head_off = any(
            (text[j] & 0xFFFFFFE0) == 0x52880A00  # mov wR, #0x4050
            and text[j + 1] == (0x8B000000 | ((text[j] & 31) << 16) | (q_reg << 5) | head_ptr)
            for j in range(fn_start // 4, i - 1)
        )
        if not has_head_off:
            raise MatchError(f'job ring dequeue at {at:#x} has no +0x4050 head pointer setup in {fn_start:#x}')

        and_3ff = 0x12002400 | (p_reg << 5) | next_reg  # and wNext, wP, #0x3ff
        d = at - fn_start
        hits.append((fn_start, [
            (d + 0x18, _hex(w6), _hex(and_3ff),
             f'job ring dequeue: add w{s_reg}, w{h_reg}, #0x400 → and w{next_reg}, w{p_reg}, #0x3ff ((head + 1) & 0x3ff)'),
            (d + 0x1C, _hex(text[i + 7]), _hex(dmb_ishld),
             'job ring dequeue: cmp → dmb ishld (order Q->tail load before Q->slots[head] load)'),
            (d + 0x20, _hex(text[i + 8]), _hex(NOP), 'job ring dequeue: csinc → nop (replaced by and #0x3ff)'),
            (d + 0x24, _hex(text[i + 9]), _hex(NOP), 'job ring dequeue: and #0xfffffc00 → nop (replaced by and #0x3ff)'),
            (d + 0x28, _hex(w10), _hex(NOP), 'job ring dequeue: sub → nop (replaced by and #0x3ff)'),
        ]))

    if len(hits) != 2:
        raise MatchError(f'expected 2 job ring consumer dequeue sites (worker + wait), found {len(hits)}')
    return hits


MATCH_CUTS = {'main': [
    {'name': 'job ring consumer load-load barriers', 'locate': _locate_job_ring_consumer_barriers},
]}

BINDING = [
    {'what': 'job ring consumer load-load barriers', 'now': 'game', 'goal': 'game', 'purpose': 'race',
     'why': "a load-load ordering race in the game's own 1,024-slot job ring",
     'checked': '2.6.2 (v0, main+0x47cf70 / main+0x47d4e0) and 2.7.7 (v1441792, main+0x515b60 / main+0x5160d0) structural match and rewrite verified offline; Apple M4 Pro ordering test (148 stale reads in 2.50M pops -> 0 in 2.50M with dmb ishld)'},
]
