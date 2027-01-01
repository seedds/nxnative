"""Shared Super Mario Odyssey (Switch 1 & Switch 2) opening InitSystem ordering patch."""

import struct

import nso_asm
from loader_census import adrp, got_values, ldr64
from nso_match import MatchError, _relative, _signed, locator_searches


_smo_opening_patch_name = 'serialize InitSystem before opening scene initialization'
_smo_dmb_ish = 0xd5033bbf
_smo_ret_words = (0xd65f03c0, 0xd65f0fff)  # ret / retab


def _smo_cbz_w(rt, frm, to):
    off = to - frm
    assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
    return 0x34000000 | (((off >> 2) & 0x7ffff) << 5) | rt


def _smo_cbz_x(rt, frm, to):
    off = to - frm
    assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
    return 0xb4000000 | (((off >> 2) & 0x7ffff) << 5) | rt


def _smo_ldrb(rt, rn, imm):
    assert 0 <= imm < 4096
    return 0x39400000 | (imm << 10) | (rn << 5) | rt


def _smo_unique_cstring(img, start, needle):
    pos = img.find(needle, start)
    if pos < 0:
        return None
    if img.find(needle, pos + 1) >= 0:
        return None
    return pos


def _smo_branch_target(at, w):
    if (w & 0x7c000000) == 0x14000000:
        return ('bl' if (w >> 31) else 'b'), at + _signed(w & 0x3ffffff, 26) * 4
    return None, None


def _smo_find_string_refs(module, str_addr):
    """Return [(fn_start, fn_end, add_pc, out_reg)] for `adrp`+`add` (up to 3 interleaved insns) referencing `str_addr`."""
    words = module.text
    fn_of, _ = locator_searches(module)
    want_page = str_addr & ~0xfff
    want_off = str_addr & 0xfff
    n = len(words)
    hits = []
    for i in range(n - 1):
        p = adrp(words[i], i * 4)
        if p is None or p[1] != want_page:
            continue
        rd = p[0]
        bounds = fn_of(i * 4)
        if bounds is None:
            continue
        max_j = min(n, bounds[1] // 4, i + 5)
        for j in range(i + 1, max_j):
            w2 = words[j]
            if (w2 & 0xffc003e0) == (0x91000000 | (rd << 5)) and ((w2 >> 10) & 0xfff) == want_off:
                hits.append((bounds[0], bounds[1], j * 4, w2 & 31))
                break
            if _relative(w2) or (w2 & 0xfe000000) == 0xd6000000:
                break
            if adrp(w2, j * 4) is not None and (w2 & 31) == rd:
                break
    return hits


def _smo_writes_zero(words, idx, rt):
    if rt == 31:
        return True
    if idx > 0:
        prev = words[idx - 1]
        if prev in (0x52800000 | rt, 0xd2800000 | rt, 0x2a1f03e0 | rt, 0xaa1f03e0 | rt):
            return True
    return False


def _smo_extract_init_system_done_off(module, tgt):
    """If `tgt` is HakoniwaSequence::initSystem guarded by a done byte, return its offset, else None."""
    if tgt not in module.functions:
        return None
    end = module.functions[tgt]
    if end - tgt < 12:
        return None
    words = module.text
    done_off = None
    body_start = None
    this_reg = 0
    # Form A (shrink-wrapped, e.g. 1.4.1): `ldrb wR, [x0, #done_off]; cbz wR, tgt+12; ret`.
    w0, w1, w2 = words[tgt // 4:tgt // 4 + 3]
    if (w0 & 0xffc003e0) == 0x39400000 and (w0 & 31) not in (0, 31) and w2 == 0xd65f03c0:
        r = w0 & 31
        cand = (w0 >> 10) & 0xfff
        if (w1 & 0xff00001f) == (0x34000000 | r) and (tgt + 4 + _signed((w1 >> 5) & 0x7ffff, 19) * 4) == tgt + 12:
            done_off = cand
            body_start = tgt + 12
    # Form B (non-shrink-wrapped prologue, e.g. 1.0.0): `mov xThis, x0; ldrb wR, [xThis, #done_off]; cbnz wR, epilogue`.
    if done_off is None:
        scan_hi = min(end - 4, tgt + 0x30)
        for a in range(tgt, scan_hi, 4):
            w = words[a // 4]
            if (w & 0xffffffe0) == 0xaa0003e0 and 19 <= (w & 31) <= 28:
                this_reg = w & 31
                continue
            if (w & 0xffc003e0) == (0x39400000 | (this_reg << 5)) and (w & 31) not in (this_reg, 31):
                r = w & 31
                cand = (w >> 10) & 0xfff
                wn = words[a // 4 + 1]
                if (wn & 0xff00001f) == (0x35000000 | r):
                    ep = (a + 4) + _signed((wn >> 5) & 0x7ffff, 19) * 4
                    if a + 4 < ep < end and any(
                        words[k] in _smo_ret_words for k in range(ep // 4, min(end // 4, ep // 4 + 6))
                    ):
                        done_off = cand
                        body_start = a + 8
                        break
            if _relative(w) or (w & 0xfe000000) == 0xd6000000:
                break
    if done_off is None or body_start is None:
        return None
    # In shrink-wrapped bodies (or if `ldrb` preceded `mov xThis, x0`), `this` is saved in the body prologue.
    if this_reg == 0:
        for a in range(body_start, min(end, body_start + 0x80), 4):
            w = words[a // 4]
            if (w & 0xffffffe0) == 0xaa0003e0 and 19 <= (w & 31) <= 28:
                this_reg = w & 31
                break
            if _relative(w) or (w & 0xfe000000) == 0xd6000000:
                break
    store_end = end
    if this_reg == 0:
        for a in range(body_start, end, 4):
            w = words[a // 4]
            if _relative(w) or (w & 0xfe000000) == 0xd6000000:
                store_end = a
                break
    done_stores = [
        (k, words[k] & 31)
        for k in range(body_start // 4, store_end // 4)
        if (words[k] & 0xffc003e0) == (0x39000000 | (this_reg << 5))
        and ((words[k] >> 10) & 0xfff) == done_off
    ]
    if not done_stores or any(_smo_writes_zero(words, k, rt) for k, rt in done_stores):
        return None
    return done_off


def _smo_locate_init_system_done_off(module):
    """Locate HakoniwaSequence::initSystem via StartOpeningDemo + InitSystem and read its done-byte offset."""
    img, text_end = module.image, module.text_end
    words = module.text

    demo_str = _smo_unique_cstring(img, text_end, b'StartOpeningDemo\0')
    init_str = _smo_unique_cstring(img, text_end, b'InitSystem\0')
    if demo_str is None or init_str is None:
        raise MatchError('StartOpeningDemo or InitSystem string not unique')

    demo_refs = _smo_find_string_refs(module, demo_str)
    demo_ctors = sorted({fs for fs, _, _, _ in demo_refs})
    if len(demo_ctors) != 1:
        raise MatchError(f'expected 1 HakoniwaStateDemoOpening constructor, found {len(demo_ctors)}')
    demo_ctor = demo_ctors[0]

    init_refs = _smo_find_string_refs(module, init_str)
    seq_inits = []
    for fs, fe, pc, _ in init_refs:
        calls_demo = any(
            _smo_branch_target(a, words[a // 4]) == ('bl', demo_ctor)
            for a in range(fs, fe, 4)
        )
        if calls_demo:
            seq_inits.append((fs, fe, pc))
    if len(seq_inits) != 1:
        raise MatchError(f'expected 1 HakoniwaSequence::init creating InitSystem + DemoOpening, found {len(seq_inits)}')
    fs, fe, init_pc = seq_inits[0]

    gots = got_values(img)
    win_lo = max(fs, init_pc - 0x40)
    win_hi = min(fe, init_pc + 0x50)
    adrp_pages = {}
    functor_hits = []
    for a in range(win_lo, win_hi, 4):
        w = words[a // 4]
        p = adrp(w, a)
        if p is not None:
            adrp_pages[p[0]] = p[1]
            continue
        ld = ldr64(w)
        if ld is not None and ld[1] in adrp_pages:
            slot = adrp_pages[ld[1]] + ld[2]
            tgt = gots.get(slot)
            if tgt is not None:
                done_off = _smo_extract_init_system_done_off(module, tgt)
                if done_off is not None:
                    functor_hits.append((tgt, done_off))
    if len(functor_hits) != 1:
        raise MatchError(f'expected 1 InitSystem functor with done-byte guard, found {len(functor_hits)}')
    return functor_hits[0]


def _smo_verify_async_functor_thread(module, start_fn):
    """Verify AsyncFunctorThread::start and its companion isDone, returning (is_done_fn, thr_done_off)."""
    if start_fn not in module.functions:
        return None
    start_end = module.functions[start_fn]
    if not (0x20 <= start_end - start_fn <= 0x60):
        return None
    words = module.text
    saw_blr = False
    thr_done_off = None
    for a in range(start_fn, start_end, 4):
        w = words[a // 4]
        if (w & 0xfffffc1f) == 0xd63f0000:
            saw_blr = True
        elif saw_blr and (w & 0xffc0001f) == 0x3900001f:  # strb wzr, [xRn, #imm]
            thr_done_off = (w >> 10) & 0xfff
            break
    if thr_done_off is None:
        return None

    # Companion `isDone`: `ldrb w0, [x0, #thr_done_off]; ret`, immediately after `start` or 16-byte aligned.
    want_w0 = 0x39400000 | (thr_done_off << 10)
    cands = [start_end]
    aligned = (start_end + 15) & ~15
    if aligned != start_end:
        cands.append(aligned)
    for cand in cands:
        if cand in module.functions and module.functions[cand] - cand == 8:
            if words[cand // 4] == want_w0 and words[cand // 4 + 1] == 0xd65f03c0:
                return cand, thr_done_off
    return None


def _locate_smo_opening_init_order(module):
    """Locate HakoniwaStateDemoOpening::exeStart where createSceneAsync and InitSystem->start overlap."""
    img, text_end = module.image, module.text_end
    words = module.text

    init_fn, done_off = _smo_locate_init_system_done_off(module)

    seq_str = _smo_unique_cstring(img, text_end, b'Sequence=ProductSequence\0')
    if seq_str is None:
        raise MatchError('Sequence=ProductSequence string not unique')

    matches = []
    for fs, fe, str_pc, str_reg in _smo_find_string_refs(module, seq_str):
        if str_reg != 5:  # x5 = "Sequence=ProductSequence" argument to createSceneAsync
            continue
        create_call = None
        for a in range(str_pc + 4, min(fe, str_pc + 56), 4):
            kind, _ = _smo_branch_target(a, words[a // 4])
            if kind == 'bl':
                create_call = a
                break
            if kind == 'b':
                break
        if create_call is None or create_call + 12 > fe:
            continue

        # Immediately after createSceneAsync: `ldr x0, [xThis, #init_thr_off]; bl start_fn`.
        w_ldr, w_bl = words[create_call // 4 + 1], words[create_call // 4 + 2]
        if (w_ldr & 0xffc0001f) != 0xf9400000:
            continue
        this_reg = (w_ldr >> 5) & 31
        if not (19 <= this_reg <= 28):
            continue
        init_thr_off = ((w_ldr >> 10) & 0xfff) * 8
        kind, start_fn = _smo_branch_target(create_call + 8, w_bl)
        if kind != 'bl':
            continue
        verified_thr = _smo_verify_async_functor_thread(module, start_fn)
        if verified_thr is None:
            continue
        is_done_fn, thr_done_off = verified_thr

        # Verify `mov xThis, x0; bl isFirstStep; tbz w0, #0, check_60f` near function entry.
        tbz_addr = check_60f = None
        saw_this_mov = False
        for a in range(fs, min(str_pc, fs + 0x30), 4):
            w = words[a // 4]
            if w == (0xaa0003e0 | this_reg):  # mov xThis, x0
                saw_this_mov = True
            elif saw_this_mov and (w & 0xfff8001f) == 0x36000000:  # tbz w0, #0, target
                prev_kind, _ = _smo_branch_target(a - 4, words[a // 4 - 1])
                if prev_kind == 'bl':
                    tgt = a + _signed((w >> 5) & 0x3fff, 14) * 4
                    if create_call + 12 < tgt < fe:
                        tbz_addr, check_60f = a, tgt
                        break
        if tbz_addr is None or check_60f is None:
            continue

        # Extract mSequence and mFirstScene offsets from `ldp xRt1, x1, [xThis, #seq_off]` before str_pc
        # and confirm `str x*, [xThis, #scene_off]` stores a non-null newly constructed scene.
        seq_off = scene_off = ldp_pc = None
        for a in range(str_pc - 4, tbz_addr, -4):
            w = words[a // 4]
            if (w & 0xffc07fe0) == (0xa9400400 | (this_reg << 5)) and (w & 31) != 31:
                imm = _signed((w >> 15) & 0x7f, 7) * 8
                if 0 <= imm < 0x200:
                    seq_off, scene_off, ldp_pc = imm, imm + 8, a
                    break
        if seq_off is None:
            continue
        scene_stores = []
        for a in range(tbz_addr + 4, create_call, 4):
            w = words[a // 4]
            if (w & 0xffc003e0) == (0xf9000000 | (this_reg << 5)) and ((w >> 10) & 0xfff) * 8 == scene_off:
                scene_stores.append((a, w & 31))
            elif (w & 0xffc003e0) == (0xa9000000 | (this_reg << 5)):
                imm = _signed((w >> 15) & 0x7f, 7) * 8
                if imm == scene_off:
                    scene_stores.append((a, w & 31))
                elif imm + 8 == scene_off:
                    scene_stores.append((a, (w >> 10) & 31))
        if not any(a < ldp_pc for a, _ in scene_stores) or any(
            _smo_writes_zero(words, a // 4, rt) for a, rt in scene_stores
        ):
            continue

        # Verify `mov w1, #0x3c; [mov x0, xThis;] bl isGreaterEqualStep; tbz w0, #0, epilogue` at check_60f.
        epilogue = None
        mov_x0_this = 0xaa0003e0 | (this_reg << 16)
        for a in range(check_60f, min(fe - 8, check_60f + 0x28), 4):
            if words[a // 4] not in (0x52800781, 0x321e0fe1):  # movz / orr w1, #0x3c
                continue
            bl_at = a + 8 if (a + 12 < fe and words[a // 4 + 1] == mov_x0_this) else a + 4
            if bl_at + 8 > fe:
                continue
            w1, w2 = words[bl_at // 4], words[bl_at // 4 + 1]
            if _smo_branch_target(bl_at, w1)[0] == 'bl' and (w2 & 0xfff8001f) == 0x36000000:
                ep = (bl_at + 4) + _signed((w2 >> 5) & 0x3fff, 14) * 4
                if bl_at + 4 < ep < fe and any(
                    words[k] in _smo_ret_words for k in range(ep // 4, min(fe // 4, ep // 4 + 8))
                ):
                    epilogue = ep
                    break
        if epilogue is None:
            continue

        found = {
            'tbz_delta': tbz_addr - fs,
            'tbz_orig': struct.pack('<I', words[tbz_addr // 4]).hex(),
            'start_call_delta': (create_call + 8) - fs,
            'start_call_orig': struct.pack('<I', w_bl).hex(),
            'check_60f_delta': check_60f - fs,
            'epilogue_delta': epilogue - fs,
            'this_reg': this_reg,
            'seq_off': seq_off,
            'scene_off': scene_off,
            'init_thr_off': init_thr_off,
            'done_off': done_off,
            'thr_done_off': thr_done_off,
        }
        matches.append((fs, found, {
            'InitSystem functor': init_fn,
            'AsyncFunctorThread::start': start_fn,
            'AsyncFunctorThread::isDone': is_done_fn,
        }))

    if len(matches) != 1:
        raise MatchError(f'expected 1 HakoniwaStateDemoOpening::exeStart site, found {len(matches)}')
    return matches[0]


def _smo_opening_init_order_stub(ctx):
    """Run InitSystem to completion before creating FirstSequenceScene and starting InitializeThread."""
    start_fn = ctx.others.get('AsyncFunctorThread::start')
    is_done_fn = ctx.others.get('AsyncFunctorThread::isDone')
    if start_fn is None or is_done_fn is None:
        return

    f = ctx.found
    base = ctx.base
    tbz_site = base + f['tbz_delta']
    body = tbz_site + 4
    start_call_site = base + f['start_call_delta']
    check_60f = base + f['check_60f_delta']
    epilogue = base + f['epilogue_delta']
    this_reg = f['this_reg']

    ctx.site(tbz_site, f['tbz_orig'])
    ctx.site(start_call_site, f['start_call_orig'])

    # Stub layout (17 words, 0x44 bytes):
    #   +0x00: cbz  w0, +0x20 (check_scene)
    #   +0x04: ldr  x8, [xThis, #seq_off]
    #   +0x08: ldrb w8, [x8, #done_off]
    #   +0x0c: cbz  w8, +0x14 (start_init)
    #   +0x10: b    body
    #   +0x14: ldr  x0, [xThis, #init_thr_off]
    #   +0x18: bl   AsyncFunctorThread::start
    #   +0x1c: b    epilogue
    #   +0x20: ldr  x8, [xThis, #scene_off]
    #   +0x24: cbz  x8, +0x2c (check_done)
    #   +0x28: b    check_60f
    #   +0x2c: ldr  x0, [xThis, #init_thr_off]
    #   +0x30: bl   AsyncFunctorThread::isDone
    #   +0x34: cbnz w0, +0x3c (go_body)
    #   +0x38: b    epilogue
    #   +0x3c: dmb  ish
    #   +0x40: b    body
    stub = ctx.here()
    ctx.emit(_smo_cbz_w(0, stub + 0x00, stub + 0x20))
    ctx.emit(nso_asm.LDRX(8, this_reg, f['seq_off'] // 8))
    ctx.emit(_smo_ldrb(8, 8, f['done_off']))
    ctx.emit(_smo_cbz_w(8, stub + 0x0c, stub + 0x14))
    ctx.emit(nso_asm.B(stub + 0x10, body))
    ctx.emit(nso_asm.LDRX(0, this_reg, f['init_thr_off'] // 8))
    ctx.emit(nso_asm.BL(stub + 0x18, start_fn))
    ctx.emit(nso_asm.B(stub + 0x1c, epilogue))
    ctx.emit(nso_asm.LDRX(8, this_reg, f['scene_off'] // 8))
    ctx.emit(_smo_cbz_x(8, stub + 0x24, stub + 0x2c))
    ctx.emit(nso_asm.B(stub + 0x28, check_60f))
    ctx.emit(nso_asm.LDRX(0, this_reg, f['init_thr_off'] // 8))
    ctx.emit(nso_asm.BL(stub + 0x30, is_done_fn))
    ctx.emit(nso_asm.CBNZW(0, stub + 0x34, stub + 0x3c))
    ctx.emit(nso_asm.B(stub + 0x38, epilogue))
    ctx.emit(_smo_dmb_ish)
    ctx.emit(nso_asm.B(stub + 0x40, body))

    ctx.put(tbz_site, [nso_asm.B(tbz_site, stub)], 'start InitSystem first and defer FirstSequenceScene until InitSystem completes')
    ctx.put(start_call_site, [nso_asm.NOP], 'InitSystem already started and completed before createSceneAsync')


smo_opening_init_order = {
    'name': _smo_opening_patch_name,
    'anchor': 'HakoniwaStateDemoOpening::exeStart (StartOpeningDemo + InitSystem + Sequence=ProductSequence)',
    'locate': _locate_smo_opening_init_order,
    'others': ['InitSystem functor', 'AsyncFunctorThread::start', 'AsyncFunctorThread::isDone'],
    'reviewed': [
        {   # Switch 2 1.4.1 (dfc5bb2d13bddab1)
            'tbz_delta': 0x1c, 'tbz_orig': 'a0040036',
            'start_call_delta': 0x90, 'start_call_orig': 'f51d1494',
            'check_60f_delta': 0xb0, 'epilogue_delta': 0xd8,
            'this_reg': 19, 'seq_off': 0x18, 'scene_off': 0x20,
            'init_thr_off': 0x68, 'done_off': 0x1f8, 'thr_done_off': 0x18,
        },
        {   # Switch 1 1.4.1 (b424be150a8e7d78)
            'tbz_delta': 0x18, 'tbz_orig': 'a0040036',
            'start_call_delta': 0x8c, 'start_call_orig': '29cf0b94',
            'check_60f_delta': 0xac, 'epilogue_delta': 0xd4,
            'this_reg': 19, 'seq_off': 0x18, 'scene_off': 0x20,
            'init_thr_off': 0x68, 'done_off': 0x1f8, 'thr_done_off': 0x18,
        },
        {   # Switch 1 1.0.0 (3ca12dfaaf9c82da)
            'tbz_delta': 0x18, 'tbz_orig': 'a0040036',
            'start_call_delta': 0x8c, 'start_call_orig': '01651494',
            'check_60f_delta': 0xac, 'epilogue_delta': 0xd4,
            'this_reg': 19, 'seq_off': 0x18, 'scene_off': 0x20,
            'init_thr_off': 0x68, 'done_off': 0x1e8, 'thr_done_off': 0x18,
        },
    ],
    'stub': _smo_opening_init_order_stub,
}

smo_opening_init_order_binding = [{
    'what': _smo_opening_patch_name,
    'now': 'game',
    'goal': 'game',
    'purpose': 'race',
    'checked': 'Switch 2 1.4.1 (dfc5bb2d…), Switch 1 1.4.1 (b424be15…), and Switch 1 1.0.0 (3ca12dfa…) mains: disassembled HakoniwaStateDemoOpening::exeStart, HakoniwaSequence::initSystem, AsyncFunctorThread::start/isDone, and unlocked StationedResourceHeap; structural locator verified offline with zero false positives across 40 unrelated mains and live Mac fresh-save boots on Switch 2 1.4.1',
    'why': 'on a fresh save, HakoniwaStateDemoOpening starts InitializeThread and InitSystem together (both priority 47, core 0); on the host they run in parallel and race unlocked StationedResourceHeap and al::ResourceSystem tables. Deferring createSceneAsync until InitSystem completes matches HakoniwaStateBootLoadData without a host per-core lock',
}]
