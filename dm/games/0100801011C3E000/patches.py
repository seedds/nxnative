"""Select Strikers' native 60 Hz timing mode and its matching KTGL present interval."""
import bisect
import struct

from nso_match import MatchError

# Strikers counts gameplay in 1/60 s units. Its 30 Hz mode adds two units per
# update and supplies 30 Hz to float-based timers. Setting the native rate here
# also selects the KIDS task's own wait and time step. Keep the startup and scene
# reset writers together so a transition cannot restore half-rate timing.
_full_rate = 'select the 60 Hz timing mode'
_rate = 'set the integer update rate to 60 Hz'
_step = 'advance gameplay counters by one 60 Hz unit per update'
_float_rate = 'set the float update rate to 60 Hz'


def _signed21(w):
    v = (((w >> 5) & 0x7ffff) << 2) | ((w >> 29) & 3)
    return v - (1 << 21) if v & (1 << 20) else v


def _adrp_page(w, pc):
    if (w & 0x9f000000) != 0x90000000:
        return None
    return (pc & ~0xfff) + (_signed21(w) << 12)


def _locate_strikers_60hz(module):
    """Locate all 30 Hz timing-global writers and the KTGL swap interval init structurally."""
    img, text_end = module.image, module.text_end
    starts = sorted(module.functions)

    def fn_of(addr):
        i = bisect.bisect_right(starts, addr) - 1
        return starts[i] if i >= 0 and addr < module.functions[starts[i]] else None

    def branch_target(w, pc):
        if (w & 0x7c000000) == 0x14000000:
            v = w & 0x3ffffff
            imm = v - (1 << 26) if v & (1 << 25) else v
            return pc + imm * 4
        if (w & 0xff000010) == 0x54000000 or (w & 0x7e000000) == 0x34000000:
            v = (w >> 5) & 0x7ffff
            imm = v - (1 << 19) if v & (1 << 18) else v
            return pc + imm * 4
        if (w & 0x7e000000) == 0x36000000:
            v = (w >> 5) & 0x3fff
            imm = v - (1 << 14) if v & (1 << 13) else v
            return pc + imm * 4
        return None

    # 1. Anchor on nn::oe::EnableScreenShotEv caller that writes (half=1, rate=30, step=2, float=30.0f) together.
    ss_callers = sorted(module.callers('_ZN2nn2oe16EnableScreenShotEv'))
    anchors = []
    for s in ss_callers:
        e = module.functions[s]
        pages = {}
        writes = []  # (pc, kind, addr)
        last_imm = {}
        for p in range(s, e, 4):
            w = struct.unpack_from('<I', img, p)[0]
            page = _adrp_page(w, p)
            if page is not None:
                pages[w & 31] = page
                continue
            if w & 0xffffffe0 == 0x320003e0:       # mov wR, #1
                last_imm[w & 31] = (p, 1)
            elif w & 0xffffffe0 == 0x321f0fe0:     # mov wR, #0x1e
                last_imm[w & 31] = (p, 30)
            elif w & 0xffffffe0 == 0x321f03e0:     # mov wR, #2
                last_imm[w & 31] = (p, 2)
            elif w & 0xffffffe0 == 0x52a83e00:     # mov wR, #0x41f00000
                last_imm[w & 31] = (p, 0x41f00000)
            elif (w & 0xffc00000) == 0x39000000:   # strb wT, [xN, #imm]
                rt, rn, imm = w & 31, (w >> 5) & 31, (w >> 10) & 0xfff
                if rn in pages and rt in last_imm and p - last_imm[rt][0] <= 16 and last_imm[rt][1] == 1:
                    writes.append((p, 'half', pages[rn] + imm))
            elif (w & 0xffc00000) == 0xb9000000:   # str wT, [xN, #imm*4]
                rt, rn, imm = w & 31, (w >> 5) & 31, ((w >> 10) & 0xfff) * 4
                if rn in pages and rt in last_imm and p - last_imm[rt][0] <= 16:
                    writes.append((p, {30: 'rate', 2: 'step', 0x41f00000: 'float'}.get(last_imm[rt][1]), pages[rn] + imm))
        for pf, kind, g_float in writes:
            if kind != 'float':
                continue
            near = {k: a for p, k, a in writes if k and abs(p - pf) <= 0x40}
            if {'half', 'rate', 'step', 'float'} <= near.keys() and near['step'] == near['rate'] + 4:
                anchors.append((s, near['half'], near['rate'], near['step'], near['float']))
    if len(anchors) != 1:
        raise MatchError(f'expected 1 Strikers EnableScreenShot timing initializer, found {len(anchors)}')
    _, g_half, g_rate, g_step, g_float = anchors[0]
    g_addrs = {g_half, g_rate, g_step, g_float}

    # 2. Find every function containing `mov wR, #0x41f00000` stored to `g_float`, and extract its cuts.
    out = []
    seen_fns = set()
    for p_hit in range(0, text_end, 4):
        w_hit = struct.unpack_from('<I', img, p_hit)[0]
        if (w_hit & 0xffffffe0) != 0x52a83e00:
            continue
        s = fn_of(p_hit)
        if s is None or s in seen_fns:
            continue
        e = module.functions[s]
        # Verify this `mov wR, #0x41f00000` stores to `g_float` inside `s`.
        rt_hit = w_hit & 31
        stores_g_float = False
        for q in range(max(s, p_hit - 16), p_hit, 4):
            wq = struct.unpack_from('<I', img, q)[0]
            if _adrp_page(wq, q) == (g_float & ~0xfff):
                rn_page = wq & 31
                for r in range(p_hit + 4, min(e, p_hit + 24), 4):
                    wr = struct.unpack_from('<I', img, r)[0]
                    if (wr & 0xffc00000) == 0xb9000000 and (wr & 31) == rt_hit and ((wr >> 5) & 31) == rn_page:
                        if ((wr >> 10) & 0xfff) * 4 == (g_float & 0xfff):
                            stores_g_float = True
        if not stores_g_float:
            continue
        seen_fns.add(s)

        # Collect the timing constant stores (and optional step==2 check) in `s`, propagating adrp pages along forward edges.
        pages = {}
        edge_pages = {}
        fallthrough = True
        last_imm = {}
        cuts = []
        used = set()
        for p in range(s, e, 4):
            if p in edge_pages:
                if not fallthrough:
                    pages = dict(edge_pages[p])
                else:
                    for reg, val in edge_pages[p].items():
                        pages.setdefault(reg, val)
            fallthrough = True
            w = struct.unpack_from('<I', img, p)[0]
            tgt = branch_target(w, p)
            if tgt is not None and p < tgt < e:
                edge_pages.setdefault(tgt, {}).update(pages)
            if (w & 0xfc000000) == 0x14000000 or w in (0xd65f03c0, 0xd61f0000):
                fallthrough = False
                last_imm.clear()
                continue
            page = _adrp_page(w, p)
            if page is not None:
                pages[w & 31] = page
                continue
            if w & 0xffffffe0 == 0x320003e0:
                last_imm[w & 31] = (p, 1, w)
            elif w & 0xffffffe0 == 0x321f0fe0:
                last_imm[w & 31] = (p, 30, w)
            elif w & 0xffffffe0 == 0x321f03e0:
                last_imm[w & 31] = (p, 2, w)
            elif w & 0xffffffe0 == 0x52a83e00:
                last_imm[w & 31] = (p, 0x41f00000, w)
            elif (w & 0xffc00000) == 0x39000000:
                rt, rn, imm = w & 31, (w >> 5) & 31, (w >> 10) & 0xfff
                if rn in pages and pages[rn] + imm == g_half and rt in last_imm and p - last_imm[rt][0] <= 24:
                    ip, val, iw = last_imm[rt]
                    if val == 1 and ip not in used:
                        used.add(ip)
                        cuts.append((ip - s, iw.to_bytes(4, 'little').hex(),
                                     (0x52800000 | (iw & 31)).to_bytes(4, 'little').hex(), _full_rate))
            elif (w & 0xffc00000) == 0xb9400000:   # ldr wT, [xN, #step_lo]; cmp wT, #2
                rt, rn, imm = w & 31, (w >> 5) & 31, ((w >> 10) & 0xfff) * 4
                if rn in pages and pages[rn] + imm == g_step and p + 4 < e:
                    wc = struct.unpack_from('<I', img, p + 4)[0]
                    if wc == (0x7100081f | (rt << 5)) and (p + 4) not in used:
                        used.add(p + 4)
                        cuts.append((p + 4 - s, wc.to_bytes(4, 'little').hex(),
                                     (0x7100041f | (rt << 5)).to_bytes(4, 'little').hex(),
                                     'compare the current step against the one-unit scene default'))
            elif (w & 0xffc00000) == 0xb9000000:
                rt, rn, imm = w & 31, (w >> 5) & 31, ((w >> 10) & 0xfff) * 4
                if rn in pages and (pages[rn] + imm) in g_addrs and rt in last_imm and p - last_imm[rt][0] <= 24:
                    target = pages[rn] + imm
                    ip, val, iw = last_imm[rt]
                    if ip in used:
                        continue
                    r = iw & 31
                    if target == g_rate and val == 30:
                        used.add(ip)
                        cuts.append((ip - s, iw.to_bytes(4, 'little').hex(),
                                     (0x52800780 | r).to_bytes(4, 'little').hex(), _rate))
                    elif target == g_step and val == 2:
                        used.add(ip)
                        cuts.append((ip - s, iw.to_bytes(4, 'little').hex(),
                                     (0x52800020 | r).to_bytes(4, 'little').hex(), _step))
                    elif target == g_float and val == 0x41f00000:
                        used.add(ip)
                        cuts.append((ip - s, iw.to_bytes(4, 'little').hex(),
                                     (0x52a84e00 | r).to_bytes(4, 'little').hex(), _float_rate))
        if len(cuts) < 3:
            raise MatchError(f'Strikers timing writer {s:#x} incomplete ({len(cuts)} cuts)')
        out.append((s, sorted(cuts)))
    if len(out) != 6:
        raise MatchError(f'expected 6 Strikers gameplay timing writers, found {len(out)}')

    # 3. KTGL device startup interval: unique `mov x8, #5; movk x8, #2, lsl #32` + `mov x8, #0x100000000`.
    pat_ktgl = bytes.fromhex('a80080d24800c0f2')
    ktgl_hits, pos = [], 0
    while True:
        idx = img.find(pat_ktgl, pos, text_end - 16)
        if idx < 0:
            break
        if any(struct.unpack_from('<I', img, q)[0] == 0xb26003e8 for q in range(idx + 8, idx + 20, 4)):
            ktgl_hits.append(idx + 4)
        pos = idx + 4
    if len(ktgl_hits) != 1:
        raise MatchError(f'expected 1 Strikers KTGL swap interval site, found {len(ktgl_hits)}')
    ktgl_fn = fn_of(ktgl_hits[0])
    if ktgl_fn is None:
        raise MatchError('Strikers KTGL swap interval site outside unwind function')
    out.append((ktgl_fn, [(ktgl_hits[0] - ktgl_fn, '4800c0f2', '2800c0f2',
                           'initialize the KTGL device with a one-vsync interval')]))
    return sorted(out)


MATCH_CUTS = {'main': [
    {'name': '60 Hz gameplay timing and presentation', 'locate': _locate_strikers_60hz},
]}

BINDING = [
    {'what': '60 Hz gameplay timing and presentation', 'purpose': 'frame rate',
     'now': 'game', 'goal': 'game',
     'why': 'Strikers sets its own integer and float update rates, counter step and half-rate mode at startup and on scene changes, '
            'structurally located from nn::oe::EnableScreenShotEv and the KTGL swap init. Changing the host or KTGL interval alone leaves those writers at 30 Hz.',
     'checked': '1.0.0 main (c4df04f6…): all 7 functions and 24 cuts verified byte-identical to the prior fingerprint cuts'},
]
