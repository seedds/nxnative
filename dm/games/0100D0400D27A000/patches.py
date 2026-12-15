"""Romancing SaGa 3's frame-counted script and transition timers at 60 fps."""

import bisect
import struct

from nso_asm import ADRP, B, BL, CBNZW, LDP, LDP_POST, LDRX, STP, STP_PRE
from nso_match import MatchError


def _b_or_bl(w, pc):
    op = w & 0xfc000000
    if op not in (0x14000000, 0x94000000):
        return None
    imm = w & 0x3ffffff
    if imm & (1 << 25):
        imm -= 1 << 26
    return pc + (imm << 2), op == 0x94000000


def _decode_adrp_ldr(img, pc):
    w0, w1 = struct.unpack_from('<2I', img, pc)
    if (w0 & 0x9f000000) != 0x90000000:
        return None
    rd = w0 & 0x1f
    if (w1 & 0xffc003e0) != (0xf9400000 | (rd << 5)):
        return None
    immlo = (w0 >> 29) & 3
    immhi = (w0 >> 5) & 0x7ffff
    imm = (immhi << 2) | immlo
    if imm & (1 << 20):
        imm -= 1 << 21
    page = (pc & ~0xfff) + (imm << 12)
    off12 = ((w1 >> 10) & 0xfff) << 3
    return page + off12, rd, w1 & 0x1f


def _locate_script_and_transition_timing(module):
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

    # 1. ScriptDrive.Update: contains 999999 cap, two countdowns, virtual frame increment, Process1Step, ActionVM loop, and EventUtil.UpdateFade.
    sd_hits = []
    for p in scan_words((0x528847e8, 0x72a001e8)):
        fn = fn_of(p)
        if fn is None:
            continue
        s, e = fn
        subs = []
        for q in range(s, e - 16, 4):
            w0, w1, w2, w3 = struct.unpack_from('<4I', img, q)
            if (w0 == 0x71000508 and (w1 & 0xff00001f) == 0x5400000b
                    and (w2 & 0xffc003ff) == 0xb9000268 and (w3 & 0xff00001f) == 0x54000001):
                imm19 = (w3 >> 5) & 0x7ffff
                if imm19 & (1 << 18):
                    imm19 -= 1 << 19
                subs.append((q, (q + 12) + (imm19 << 2)))
        if len(subs) != 2:
            continue
        (sub1, after1), (sub2, after2) = subs
        if not (sub1 < p < sub2):
            continue
        vframes = [q for q in range(sub1, p, 4) if struct.unpack_from('<I', img, q)[0] == 0x91000508]
        step_calls = []
        for q in range(sub1 + 16, min(sub1 + 0x40, p), 4):
            w0, w1 = struct.unpack_from('<2I', img, q)
            t = _b_or_bl(w0, q)
            if t and t[1] and (w1 & 0xfff8001f) == 0x36000000:
                step_calls.append((q, t[0]))
        act_calls = []
        for q in range(sub1 + 16, p, 4):
            w0, w1, w2 = struct.unpack_from('<3I', img, q)
            t = _b_or_bl(w0, q)
            if t and t[1] and w1 == 0x910006b5 and w2 == 0xf10102bf:
                act_calls.append((q, t[0]))
        fade_calls = [q for q in range(p + 8, sub2, 4) if (t := _b_or_bl(struct.unpack_from('<I', img, q)[0], q)) and t[1]]
        if len(vframes) != 1 or len(step_calls) != 1 or len(act_calls) != 1 or not fade_calls:
            continue
        ev_fade_bl = fade_calls[-1]
        ev_fade = _b_or_bl(struct.unpack_from('<I', img, ev_fade_bl)[0], ev_fade_bl)[0]
        if fn_of(ev_fade) is None or fn_of(step_calls[0][1]) is None or fn_of(act_calls[0][1]) is None:
            continue
        sd_hits.append((s, e, sub1, after1, sub2, after2, vframes[0], step_calls[0], act_calls[0], ev_fade))
    if len(sd_hits) != 1:
        raise MatchError(f'expected 1 ScriptDrive.Update candidate, found {len(sd_hits)}')
    sd_s, _, sub1, after1, sub2, after2, vf, (step_bl, step_fn), (act_bl, act_fn), ev_fade = sd_hits[0]

    # 2. EventUtil.UpdateFade: unique add w1, w9, #2 followed by bl clamp_fn.
    ef_s, ef_e = fn_of(ev_fade)
    ef_adds = [
        q for q in range(ef_s, ef_e - 8, 4)
        if struct.unpack_from('<I', img, q)[0] == 0x11000921
        and (t := _b_or_bl(struct.unpack_from('<I', img, q + 4)[0], q + 4)) and t[1]
    ]
    if len(ef_adds) != 1:
        raise MatchError(f'expected 1 EventUtil.UpdateFade step site, found {len(ef_adds)}')
    ef_add = ef_adds[0]
    clamp_fn = _b_or_bl(struct.unpack_from('<I', img, ef_add + 4)[0], ef_add + 4)[0]

    # 3. GS.UpdateFade and GS.SwapBuffer via unique (add w1, w9, #2; mov x0, xzr; mov x3, xzr) before clamp_fn.
    gs_hits = scan_words((0x11000921, 0xaa1f03e0, 0xaa1f03e3))
    if len(gs_hits) != 2:
        raise MatchError(f'expected 2 GS fade/swap add sites, found {len(gs_hits)}')
    gs_uf = gs_sb = None
    for q in gs_hits:
        fn = fn_of(q)
        if fn is None:
            raise MatchError(f'GS candidate at {q:#x} outside unwind functions')
        s, e = fn
        tc = _b_or_bl(struct.unpack_from('<I', img, q + 12)[0], q + 12)
        if not tc or not tc[1] or tc[0] != clamp_fn:
            raise MatchError(f'GS candidate at {q:#x} does not clamp through {clamp_fn:#x}')
        children = []
        for r in range(s, e - 4, 4):
            tr = _b_or_bl(struct.unpack_from('<I', img, r)[0], r)
            if tr and tr[1] and (cf := fn_of(tr[0])):
                cs, ce = cf
                c_adds = [
                    cq for cq in range(cs, ce - 4, 4)
                    if struct.unpack_from('<I', img, cq)[0] == 0x11000921
                    and any(cq + d < ce and (tc2 := _b_or_bl(struct.unpack_from('<I', img, cq + d)[0], cq + d))
                            and tc2[1] and tc2[0] == clamp_fn
                            for d in (4, 8, 12))
                ]
                if len(c_adds) == 1:
                    children.append((cs, c_adds[0]))
        if len(children) == 2:
            if gs_uf is not None:
                raise MatchError('ambiguous GS.UpdateFade candidate')
            gs_uf = (s, q, children)
        else:
            if gs_sb is not None:
                raise MatchError('ambiguous GS.SwapBuffer candidate')
            if not any(struct.unpack_from('<I', img, r)[0] == 0x32110129 for r in range(max(s, e - 0x40), e, 4)):
                raise MatchError('GS.SwapBuffer missing closing 0x8000 bit set')
            ldr_x8 = [r for r in range(max(s, q - 0x20), q, 4) if (struct.unpack_from('<I', img, r)[0] & 0xfffffc1f) == 0xf9400008]
            if len(ldr_x8) != 1:
                raise MatchError('GS.SwapBuffer missing singleton load register')
            reg_r = (struct.unpack_from('<I', img, ldr_x8[0])[0] >> 5) & 0x1f
            slots = [r for r in range(s, ldr_x8[0], 4) if (d := _decode_adrp_ldr(img, r)) and d[1] == reg_r and d[2] == reg_r]
            if len(slots) != 1:
                raise MatchError(f'expected 1 GS_Slot load in GS.SwapBuffer, found {len(slots)}')
            gs_sb = (s, q, slots[0])
    if gs_uf is None or gs_sb is None:
        raise MatchError('failed to distinguish GS.UpdateFade and GS.SwapBuffer')
    gs_uf_s, gs_uf_add, fade_children = gs_uf
    (gs_tr_s, gs_tr_add), (gs_fl_s, gs_fl_add) = fade_children
    gs_sb_s, gs_sb_add, gs_slot_off = gs_sb

    # 4. Openning.Update + EventUtil.UpdateSSMovie: caller of ScriptDrive.Update with 90-frame logo timers.
    op_hits = []
    for i, w in enumerate(words):
        pc = i * 4
        t = _b_or_bl(w, pc)
        if t and t[1] and t[0] == sd_s and (fn := fn_of(pc)):
            s, e = fn
            c1 = [q for q in range(s, e - 16, 4)
                  if struct.unpack_from('<4I', img, q) == (0x11000528, 0xb9001268, 0x39409268, 0x7101653f)]
            c2 = [q for q in range(s, e - 12, 4)
                  if struct.unpack_from('<3I', img, q) == (0x11000509, 0x7101691f, 0xb9001269)]
            if len(c1) == 1 and len(c2) == 1:
                movies = []
                for r in range(pc + 4, min(e, pc + 0x80), 4):
                    tr = _b_or_bl(struct.unpack_from('<I', img, r)[0], r)
                    if tr and tr[1] and (mf := fn_of(tr[0])):
                        ms, me = mf
                        m_adds = [
                            mq + 4 for mq in range(ms, me - 8, 4)
                            if struct.unpack_from('<3I', img, mq) == (0xb9015a7f, 0x11000508, 0xb9015668)
                        ]
                        if len(m_adds) == 1:
                            movies.append((ms, m_adds[0]))
                if len(movies) == 1:
                    op_hits.append((s, c1[0], c2[0], movies[0]))
    if len(op_hits) != 1:
        raise MatchError(f'expected 1 Openning.Update candidate, found {len(op_hits)}')
    op_s, op_add1, op_add2, (mv_s, mv_add) = op_hits[0]

    # 5. BattleFader.Fader via unique battle fade scene setup (mov w20, #0x1392) calling Fader twice.
    bf_markers = scan_words((0x52827254,))
    if len(bf_markers) != 1:
        raise MatchError(f'expected 1 BattleFader caller marker, found {len(bf_markers)}')
    mp = bf_markers[0]
    t1 = _b_or_bl(struct.unpack_from('<I', img, mp - 0x28)[0], mp - 0x28)
    t2 = _b_or_bl(struct.unpack_from('<I', img, mp - 0x18)[0], mp - 0x18)
    if not t1 or not t2 or not t1[1] or not t2[1] or t1[0] != t2[0] or fn_of(t1[0]) is None:
        raise MatchError('BattleFader caller does not target a unique Fader function')
    bf_s, bf_e = fn_of(t1[0])
    bf_adds = [
        q for q in range(bf_s, bf_e - 12, 4)
        if struct.unpack_from('<I', img, q)[0] == 0x11000901
        and (tc := _b_or_bl(struct.unpack_from('<I', img, q + 8)[0], q + 8)) and tc[1] and tc[0] == clamp_fn
    ]
    if len(bf_adds) != 1:
        raise MatchError(f'expected 1 BattleFader.Fader step site, found {len(bf_adds)}')
    bf_add = bf_adds[0]

    # 6. SSObject.Update via its unique caller updating sprite state counters.
    ss_callers = scan_words((0xb9419a68, 0xb9419269, 0x11000508, 0x7100293f))
    if len(ss_callers) != 1 or fn_of(ss_callers[0]) is None:
        raise MatchError(f'expected 1 SSObject caller, found {len(ss_callers)}')
    ssc_s, _ = fn_of(ss_callers[0])
    bl_ss = [q for q in range(ssc_s, ss_callers[0], 4) if (t := _b_or_bl(struct.unpack_from('<I', img, q)[0], q)) and t[1]]
    if len(bl_ss) != 1:
        raise MatchError(f'expected 1 SSObject.Update call in caller, found {len(bl_ss)}')
    ss_target = _b_or_bl(struct.unpack_from('<I', img, bl_ss[0])[0], bl_ss[0])[0]
    ss_fn = fn_of(ss_target)
    if ss_fn is None:
        raise MatchError('SSObject.Update outside unwind functions')
    ss_s, ss_e = ss_fn
    if not any(struct.unpack_from('<I', img, q)[0] == 0x1100052b for q in range(ss_s, ss_e, 4)):
        raise MatchError('SSObject.Update missing frame index increment')
    ss_pro = bytes(img[ss_s:ss_s + 4]).hex()
    if ss_pro != 'f50f1df8':
        raise MatchError(f'unexpected SSObject.Update prologue {ss_pro}')

    # 7. Field.UpdateEventScroll and Field.CharaUpdate.
    scroll_tails = scan_words((0x295ba668, 0xf80dc27f, 0x291aa668, 0xf80ec27f))
    if len(scroll_tails) != 1 or fn_of(scroll_tails[0]) is None:
        raise MatchError(f'expected 1 Field.UpdateEventScroll tail, found {len(scroll_tails)}')
    fs_s, _ = fn_of(scroll_tails[0])
    fs_adds = [q for q in range(fs_s, scroll_tails[0], 4) if struct.unpack_from('<I', img, q)[0] == 0x11000529]
    if len(fs_adds) != 1:
        raise MatchError(f'expected 1 scroll increment in Field.UpdateEventScroll, found {len(fs_adds)}')
    fs_add = fs_adds[0]

    fc_targets = set()
    for i, w in enumerate(words):
        pc = i * 4
        t = _b_or_bl(w, pc)
        if t and t[1] and t[0] == fs_s and (cfn := fn_of(pc)):
            cs, _ = cfn
            loop_calls = [
                _b_or_bl(struct.unpack_from('<I', img, q)[0], q)[0]
                for q in range(max(cs, pc - 0x60), pc, 4)
                if (tr := _b_or_bl(struct.unpack_from('<I', img, q)[0], q)) and tr[1]
                and (q - 8 >= cs and struct.unpack_from('<2I', img, q - 8) == (0xaa0003e1, 0xaa1303e0))
            ]
            if len(loop_calls) != 1:
                raise MatchError(f'expected 1 Field.CharaUpdate call before UpdateEventScroll at {pc:#x}')
            fc_targets.add(loop_calls[0])
    if len(fc_targets) != 1 or fn_of(next(iter(fc_targets))) is None:
        raise MatchError(f'expected 1 Field.CharaUpdate target, found {len(fc_targets)}')
    fc_s = next(iter(fc_targets))
    fc_pro = bytes(img[fc_s:fc_s + 4]).hex()
    if fc_pro != 'f85fbca9':
        raise MatchError(f'unexpected Field.CharaUpdate prologue {fc_pro}')

    found = {
        'intro_add1': op_add1 - op_s,
        'intro_add2': op_add2 - op_s,
        'movie_add': mv_add - mv_s,
        'vframe_add': vf - sd_s,
        'scroll_add': fs_add - fs_s,
        'sub1': sub1 - sd_s,
        'sub1_after': after1 - sd_s,
        'sub2': sub2 - sd_s,
        'sub2_after': after2 - sd_s,
        'ef_add': ef_add - ef_s,
        'gs_uf_add': gs_uf_add - gs_uf_s,
        'gs_tr_add': gs_tr_add - gs_tr_s,
        'gs_fl_add': gs_fl_add - gs_fl_s,
        'gs_sb_add': gs_sb_add - gs_sb_s,
        'gs_slot_off': gs_slot_off - gs_sb_s,
        'bf_add': bf_add - bf_s,
        'step_call': step_bl - sd_s,
        'act_call': act_bl - sd_s,
        'ss_pro': ss_pro,
        'fc_pro': fc_pro,
    }
    others = {
        'GS.SwapBuffer': gs_sb_s,
        'Openning.Update': op_s,
        'EventUtil.UpdateSSMovie': mv_s,
        'EventUtil.UpdateFade': ef_s,
        'GS.UpdateFade': gs_uf_s,
        'GS.TransitionUpdate': gs_tr_s,
        'GS.FlashUpdate': gs_fl_s,
        'BattleFader.Fader': bf_s,
        'ScriptDrive.Process1Step': step_fn,
        'ActionVM.Process1Action': act_fn,
        'SSObject.Update': ss_s,
        'Field.CharaUpdate': fc_s,
        'Field.UpdateEventScroll': fs_s,
    }
    return sd_s, found, others


def timing_steps(ctx, gs_slot):
    """Emit a leaf that returns the transition step in w16 and script tick in w17."""
    pointer, level, levels, stride, count = ctx.unity_qs
    start = ctx.here()
    stock = start + 21 * 4
    ctx.emit(ADRP(16, ctx.here(), pointer))
    ctx.emit(LDRX(16, 16, (pointer & 0xfff) // 8))
    ctx.emit(CBNZW(16, ctx.here(), stock) ^ 0x81000000)  # cbz x16
    ctx.emit(0xb9800211 | (level // 4 << 10))  # ldrsw x17, [x16, level]
    ctx.emit(LDRX(16, 16, levels // 8))
    ctx.emit(CBNZW(16, ctx.here(), stock) ^ 0x81000000)  # cbz x16
    ctx.emit(0x5280000f | (stride << 5))  # mov w15, stride
    ctx.emit(0x9b0f4230)  # madd x16, x17, x15, x16
    ctx.emit(0xb9400210 | (count // 4 << 10))  # ldr w16, [x16, count]
    ctx.emit(0x51000610)  # sub w16, w16, #1
    ctx.emit(CBNZW(16, ctx.here(), stock))
    ctx.emit(ADRP(17, ctx.here(), gs_slot))
    ctx.emit(LDRX(17, 17, (gs_slot & 0xfff) // 8))
    ctx.emit(LDRX(17, 17))  # GS's managed class
    ctx.emit(CBNZW(17, ctx.here(), stock) ^ 0x81000000)  # cbz x17
    ctx.emit(LDRX(17, 17, 0xa0 // 8))  # static fields
    ctx.emit(CBNZW(17, ctx.here(), stock) ^ 0x81000000)  # cbz x17
    ctx.emit(0xb9400e31)  # ldr w17, [x17, #12] (GS.m_framecount)
    ctx.emit(0x12000231)  # and w17, w17, #1
    ctx.emit(0x52800030)  # mov w16, #1
    ctx.emit(0xd65f03c0)  # ret
    assert ctx.here() == stock
    ctx.emit(0x52800050)  # mov w16, #2
    ctx.emit(0x52800031)  # mov w17, #1
    ctx.emit(0xd65f03c0)  # ret
    return start


def correct_timers(ctx):
    if any(address is None for address in ctx.others.values()) or ctx.unity_qs is None:
        return
    functions = ctx.others
    f = ctx.found
    steps = timing_steps(ctx, ctx.address(functions['GS.SwapBuffer'] + f['gs_slot_off']))

    def start_stub():
        start = ctx.here()
        ctx.emit(STP_PRE(15, 16, 31, -32))
        ctx.emit(STP(17, 30, 31, 16))
        ctx.emit(BL(ctx.here(), steps))
        return start

    def restore():
        ctx.emit(LDP(17, 30, 31, 16))
        ctx.emit(LDP_POST(15, 16, 31, 32))

    def advance(site, original, register, reason):
        ctx.site(site, original)
        start = start_stub()
        # Keep the ADD's width and operands. Use the step register in place of its immediate.
        add = int.from_bytes(bytes.fromhex(original), 'little')
        ctx.emit((add & 0x800003ff) | 0x0b000000 | (register << 16))
        restore()
        ctx.emit(B(ctx.here(), site + 4))
        ctx.put(site, [B(site, start)], reason)

    intro = functions['Openning.Update']
    movie = functions['EventUtil.UpdateSSMovie']
    script = ctx.base
    advance(intro + f['intro_add1'], '28050011', 17, 'opening logo timer advances on game ticks')
    advance(intro + f['intro_add2'], '09050011', 17, 'second opening logo timer advances on game ticks')
    advance(movie + f['movie_add'], '08050011', 17, 'sprite movie opacity timer advances on game ticks')
    advance(script + f['vframe_add'], '08050091', 17, 'script virtual frame counts game ticks')
    advance(functions['Field.UpdateEventScroll'] + f['scroll_add'], '29050011', 17, 'scripted camera scroll advances on game ticks')

    for offset, after in ((f['sub1'], f['sub1_after']), (f['sub2'], f['sub2_after'])):
        site = script + offset
        ctx.site(site, '08050071')  # subs w8, w8, #1
        start = start_stub()
        ctx.emit(CBNZW(17, ctx.here(), ctx.here() + 16))
        restore()
        ctx.emit(B(ctx.here(), script + after))  # skip the store and expiry handling on a draw-only tick
        restore()
        ctx.emit(0x71000508)  # subs w8, w8, #1
        ctx.emit(B(ctx.here(), site + 4))
        ctx.put(site, [B(site, start)], 'script countdown and expiry advance on game ticks')

    for function, key, original in (
        ('EventUtil.UpdateFade', 'ef_add', '21090011'),
        ('GS.UpdateFade', 'gs_uf_add', '21090011'),
        ('GS.TransitionUpdate', 'gs_tr_add', '21090011'),
        ('GS.FlashUpdate', 'gs_fl_add', '21090011'),
        ('GS.SwapBuffer', 'gs_sb_add', '21090011'),
        ('BattleFader.Fader', 'bf_add', '01090011'),
    ):
        advance(functions[function] + f[key], original, 16, f'{function} advances one 60 Hz step per draw')

    for key, function in (('step_call', 'ScriptDrive.Process1Step'), ('act_call', 'ActionVM.Process1Action')):
        site = script + f[key]
        target = functions[function]
        ctx.site(site, BL(site, target).to_bytes(4, 'little').hex())
        start = start_stub()
        ctx.emit(CBNZW(17, ctx.here(), ctx.here() + 20))
        restore()
        ctx.emit(0x2a1f03e0)  # mov w0, wzr
        ctx.emit(0xd65f03c0)  # ret
        restore()
        ctx.emit(B(ctx.here(), target))
        ctx.put(site, [BL(site, start)], f'{function} runs on game ticks')

    # These void updates change state that separate draw routines consume every frame.
    for function, key, reason in (
        ('SSObject.Update', 'ss_pro', 'sprite animation frame indices advance on game ticks'),
        ('Field.CharaUpdate', 'fc_pro', 'character position advances on game ticks'),
    ):
        site = functions[function]
        prologue = f[key]
        ctx.site(site, prologue)
        start = start_stub()
        ctx.emit(CBNZW(17, ctx.here(), ctx.here() + 16))
        restore()
        ctx.emit(0xd65f03c0)  # ret
        restore()
        ctx.emit(int.from_bytes(bytes.fromhex(prologue), 'little'))
        ctx.emit(B(ctx.here(), site + 4))
        ctx.put(site, [B(site, start)], reason)
    ctx.fps_ready = True


_others = (
    'GS.SwapBuffer',
    'Openning.Update',
    'EventUtil.UpdateSSMovie',
    'EventUtil.UpdateFade',
    'GS.UpdateFade',
    'GS.TransitionUpdate',
    'GS.FlashUpdate',
    'BattleFader.Fader',
    'ScriptDrive.Process1Step',
    'ActionVM.Process1Action',
    'SSObject.Update',
    'Field.CharaUpdate',
    'Field.UpdateEventScroll',
)

# Each layout and site was checked structurally in v131072 (1.0.2) and v0 (1.0.0). Matching the entire set is required before enabling the engine's frame target.
MATCH_STUBS = {'main': [{
    'name': 'script and transition timing under the Unity 60 fps target',
    'anchor': 'ScriptDrive.Update + Openning/EventUtil/GS/BattleFader/Field/SSObject call & clamp graph',
    'locate': _locate_script_and_transition_timing,
    'others': _others,
    'stub': correct_timers,
    'fps_required': True,
    'reviewed': [{
        'intro_add1': 0x2ac, 'intro_add2': 0x418,
        'movie_add': 0x1c8, 'vframe_add': 0x1f0, 'scroll_add': 0x48,
        'sub1': 0x15c, 'sub1_after': 0x174, 'sub2': 0x2a4, 'sub2_after': 0x324,
        'ef_add': 0x64, 'gs_uf_add': 0xe0, 'gs_tr_add': 0xa0,
        'gs_fl_add': 0x64, 'gs_sb_add': 0x128, 'gs_slot_off': 0xc4,
        'bf_add': 0x5c, 'step_call': 0x178, 'act_call': 0x1b0,
        'ss_pro': 'f50f1df8', 'fc_pro': 'f85fbca9',
    }],
}]}

BINDING = [{
    'what': 'script and transition timing under the Unity 60 fps target',
    'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
    'why': 'Scripts, sprites and field movement count 30 Hz game ticks. Fades use a 60 Hz counter. Preserve their cadence while drawing at 60 fps.',
    'checked': 'structural locator verified against Switch 1.0.0 and 1.0.2',
}]
