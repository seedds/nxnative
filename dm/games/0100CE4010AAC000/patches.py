"""Keep the CFlat gameplay loop at 30 Hz when Unity renders at 60 fps."""
import bisect
import struct

from nso_asm import ADDI, ADRP, B, BEQ, BL, CBNZW, LDP, LDP_POST, STP, STP_PRE
from nso_match import MatchError


def _b_or_bl(w, pc):
    op = w & 0xfc000000
    if op not in (0x14000000, 0x94000000):
        return None
    imm = w & 0x3ffffff
    if imm & (1 << 25):
        imm -= 1 << 26
    return pc + (imm << 2), op == 0x94000000


def _locate_cflat_timing(module):
    img, text_end = module.image, module.text_end
    starts = sorted(module.functions)
    ends = [module.functions[s] for s in starts]
    words = memoryview(img)[:text_end // 4 * 4].cast('I')

    def fn_of(addr):
        i = bisect.bisect_right(starts, addr) - 1
        if i >= 0 and starts[i] <= addr < ends[i]:
            return starts[i], ends[i]
        return None

    def scan_words(pat_words):
        pat = struct.pack('<' + 'I' * len(pat_words), *pat_words)
        hits, pos = [], img.find(pat, 0, text_end)
        while pos >= 0:
            if pos % 4 == 0:
                hits.append(pos)
            pos = img.find(pat, pos + 1, text_end)
        return hits

    # 1. PadController.UpdatePad -> unique wrapper `b UpdatePad` -> caller CFlatEngine.Update +0xac (`ldr x0,[x19,#0x50]`).
    pad_tails = scan_words((0xb900017f, 0x2a080148, 0xb9000128, 0x3940b268, 0x34fffe28, 0xf9001274))
    if len(pad_tails) != 1 or fn_of(pad_tails[0]) is None:
        raise MatchError(f'expected 1 PadController.UpdatePad tail, found {len(pad_tails)}')
    pad_s, _ = fn_of(pad_tails[0])

    pad_targets = {pad_s}
    for p in range(max(0, pad_s - 0x40), pad_s, 4):
        t = _b_or_bl(struct.unpack_from('<I', img, p)[0], p)
        if t and not t[1] and t[0] == pad_s:
            pad_targets.add(p)

    upd_cands = []
    for i, w in enumerate(words):
        pc = i * 4
        t = _b_or_bl(w, pc)
        if t and t[1] and t[0] in pad_targets and (fn := fn_of(pc)):
            u_s, _ = fn
            if pc - 8 >= u_s and struct.unpack_from('<2I', img, pc - 8) == (0xf9402a60, 0xaa1f03e1):
                upd_cands.append((u_s, pc - 8))
    if len(upd_cands) != 1:
        raise MatchError(f'expected 1 CFlatEngine.Update caller of UpdatePad, found {len(upd_cands)}')
    upd_s, pad_load = upd_cands[0]
    upd_pro = bytes(img[upd_s:upd_s + 4]).hex()
    if upd_pro != 'f44fbea9':
        raise MatchError(f'unexpected CFlatEngine.Update prologue {upd_pro}')

    # 2. CFlatEngine.LateUpdate: unique frame-counter subtraction tail.
    late_hits = scan_words((0x7100013f, 0x1a88b548, 0x121f7908, 0x4b080128, 0xb900f268, 0x39422268))
    if len(late_hits) != 1 or fn_of(late_hits[0]) is None:
        raise MatchError(f'expected 1 CFlatEngine.LateUpdate tail, found {len(late_hits)}')
    late_s, _ = fn_of(late_hits[0])
    late_pro = bytes(img[late_s:late_s + 4]).hex()
    if late_pro != 'f657bda9':
        raise MatchError(f'unexpected CFlatEngine.LateUpdate prologue {late_pro}')

    # 3. Unity TimeManager frame update: unique frame-count header (`ldp w8,w9,[x0,#0xc4]` .. `str w8,[x0,#0xc8]`) + Time.captureFramerate load.
    tmu_hits = scan_words((0x2958a408, 0x11000508, 0xb900c408, 0x11000528, 0xb900c808))
    if len(tmu_hits) != 1 or fn_of(tmu_hits[0]) is None:
        raise MatchError(f'expected 1 Unity TimeManager frame update, found {len(tmu_hits)}')
    tmu_s, tmu_e = fn_of(tmu_hits[0])
    clock_hits = [
        p for p in range(tmu_s, tmu_e - 16, 4)
        if struct.unpack_from('<4I', img, p) == (0xb940d268, 0x7100051f, 0xfd003a61, 0xbd007e62)
    ]
    if len(clock_hits) != 1:
        raise MatchError(f'expected 1 Time.captureFramerate check in TimeManager update, found {len(clock_hits)}')
    clock_at = clock_hits[0]

    # 4. Unity GetTimeManager: unique 24-byte manager getter (`mov w0, #7; bl GetManager`).
    tmg_hits = [
        s for s, e in module.functions.items()
        if e - s == 24 and struct.unpack_from('<3I', img, s) == (0xa9bf7bfd, 0x910003fd, 0x32000be0)
        and (t := _b_or_bl(struct.unpack_from('<I', img, s + 12)[0], s + 12)) and t[1]
        and struct.unpack_from('<2I', img, s + 16) == (0xa8c17bfd, 0xd65f03c0)
    ]
    if len(tmg_hits) != 1:
        raise MatchError(f'expected 1 Unity GetTimeManager getter, found {len(tmg_hits)}')
    tmg_s = tmg_hits[0]

    return upd_s, {
        'clock_off': clock_at - tmu_s,
        'pad_off': pad_load - upd_s,
        'upd_pro': upd_pro,
        'late_pro': late_pro,
    }, {
        'PadController.UpdatePad': pad_s,
        'CFlatEngine.LateUpdate': late_s,
        'Unity TimeManager frame update': tmu_s,
        'Unity GetTimeManager': tmg_s,
    }


timing = 'CFlat gameplay ticks under the Unity 60 fps target'
ret = 0xd65f03c0


def load_target(ctx, target):
    ctx.emit(ADRP(16, ctx.here(), target))
    ctx.emit(0xb9400210 | ((target & 0xfff) // 4 << 10))  # ldr w16,[x16,#lo]
    ctx.emit(0x7100f21f)  # cmp w16,#60


def correct_timing(ctx):
    if any(address is None for address in ctx.others.values()) or ctx.unity_target is None:
        return
    f = ctx.found
    target = ctx.unity_target
    clock = ctx.others['Unity TimeManager frame update'] + f['clock_off']
    update = ctx.base
    late_update = ctx.others['CFlatEngine.LateUpdate']
    ctx.site(clock, '68d240b9')  # ldr w8,[x19,#0xd0]: Time.captureFramerate
    ctx.site(update, f['upd_pro'])
    ctx.site(update + f['pad_off'], '602a40f9')  # ldr x0,[x19,#0x50]: the PadController instance
    ctx.site(late_update, f['late_pro'])

    # BootController sets the capture clock to 30. At 60 fps use elapsed time for Unity's updates.
    capture = ctx.here()
    ctx.emit(0xb940d268)  # ldr w8,[x19,#0xd0]
    load_target(ctx, target)
    ctx.emit(0x1a8803e8)  # csel w8,wzr,w8,eq
    ctx.emit(B(ctx.here(), clock + 4))
    ctx.put(clock, [B(clock, capture)], 'Use elapsed time in Unity at 60 fps')

    # Both callbacks see the same wall clock and previous-frame delta. Run the pair when a
    # 30 Hz boundary was crossed, even if a draw took longer than one display refresh.
    tick = ctx.here()
    ctx.emit(STP_PRE(29, 30, 31, -16))
    ctx.emit(ADDI(29, 31, 0))
    ctx.emit(BL(ctx.here(), ctx.others['Unity GetTimeManager']))
    for word in (
        0xfd403800,  # ldr d0,[x0,#0x70]: real seconds at the start of the frame
        0xbd407c01,  # ldr s1,[x0,#0x7c]: real seconds since the previous frame
        0x1e22c021,  # fcvt d1,s1
        0x1e613801,  # fsub d1,d0,d1
        0x1e67d002,  # fmov d2,#30
        0x1e620800,  # fmul d0,d0,d2
        0x1e620821,  # fmul d1,d1,d2
        0x9e700008,  # fcvtms x8,d0: floor(now * 30)
        0x9e700029,  # fcvtms x9,d1: floor(previous * 30)
        0xeb09011f,  # cmp x8,x9
        0x1a9fd7e0,  # cset w0,gt
        LDP_POST(29, 30, 31, 16),
        ret,
    ):
        ctx.emit(word)

    # PadController samples at 30 Hz with CFlat, but Unity menus read its cached edges
    # every draw. Expire those edges before a draw without a new sample.
    clear_pad_edges = ctx.here()
    for word in (
        0xf9402810,  # ldr x16,[x0,#0x50]    CFlatEngine's PadController
        0xb40000f0,  # cbz x16,return
        0xf9401210,  # ldr x16,[x16,#0x20]   PadController.currentPadStatus
        0xb40000b0,  # cbz x16,return
        0xb900161f,  # str wzr,[x16,#0x14]   m_down
        0xf900121f,  # str xzr,[x16,#0x20]   m_downButtonAnalog and m_up
        0xb9002a1f,  # str wzr,[x16,#0x28]   m_repeat
        0xf9001a1f,  # str xzr,[x16,#0x30]   m_debugDown and m_debugRepeat
        ret,
    ):
        ctx.emit(word)

    for site, prologue, name in (
        (update, STP_PRE(20, 19, 31, -32), 'CFlatEngine.Update'),
        (late_update, STP_PRE(22, 21, 31, -48), 'CFlatEngine.LateUpdate'),
    ):
        start = ctx.here()
        load_target(ctx, target)
        branch = ctx.here()
        run = branch + 10 * 4
        ctx.emit(BEQ(branch, run) ^ 1)  # b.ne: the original path at the stock rate
        ctx.emit(STP_PRE(0, 1, 31, -32))
        ctx.emit(STP(29, 30, 31, 16))
        ctx.emit(ADDI(29, 31, 16))
        ctx.emit(BL(ctx.here(), tick))
        ctx.emit(0x2a0003f0)  # mov w16,w0
        ctx.emit(LDP(29, 30, 31, 16))
        ctx.emit(LDP_POST(0, 1, 31, 32))
        ctx.emit(CBNZW(16, ctx.here(), run))
        ctx.emit(B(ctx.here(), clear_pad_edges) if site == update else ret)
        assert ctx.here() == run
        ctx.emit(prologue)
        ctx.emit(B(ctx.here(), site + 4))
        ctx.put(site, [B(site, start)], f'{name}: run at 30 Hz while Unity renders at 60 fps')
    ctx.fps_ready = True


MATCH_STUBS = {'main': [{
    'name': timing,
    'anchor': 'CFlatEngine.Update/LateUpdate + PadController.UpdatePad + Unity TimeManager',
    'locate': _locate_cflat_timing,
    'others': (
        'PadController.UpdatePad',
        'CFlatEngine.LateUpdate',
        'Unity TimeManager frame update',
        'Unity GetTimeManager',
    ),
    'stub': correct_timing,
    'fps_required': True,
    'reviewed': [{'clock_off': 0x50, 'pad_off': 0xac, 'upd_pro': 'f44fbea9', 'late_pro': 'f657bda9'}],
}]}

BINDING = [{
    'what': timing, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
    'why': 'Crystal Chronicles sets a 30 Hz capture clock and advances its CFlat gameplay and fades in two per-draw callbacks. '
           'Give Unity elapsed time, keep the paired callbacks on 30 Hz ticks and expire input edges between them.',
    'checked': 'structural locator verified against Switch 1.0.0 and 1.0.3 (CFlat callbacks, Unity timing code and pad status layout)',
}]
