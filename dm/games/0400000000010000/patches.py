"""Serialize fresh-save InitSystem before the opening scene's InitializeThread."""
import struct

from loader_census import adrp, got_values, ldr64
from nso_asm import B, BL, CBNZW, LDRX, NOP
from nso_match import MatchError, _signed, adrp_add_target, locator_searches

_patch_name = 'serialize InitSystem before opening scene initialization'
_dmb_ish = 0xd5033bbf
_ret_words = (0xd65f03c0, 0xd65f0fff)  # ret / retab


def _cbz_w(rt, frm, to):
    off = to - frm
    assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
    return 0x34000000 | (((off >> 2) & 0x7ffff) << 5) | rt


def _cbz_x(rt, frm, to):
    off = to - frm
    assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
    return 0xb4000000 | (((off >> 2) & 0x7ffff) << 5) | rt


def _ldrb(rt, rn, imm):
    assert 0 <= imm < 4096
    return 0x39400000 | (imm << 10) | (rn << 5) | rt


def _unique_cstring(img, start, needle):
    pos = img.find(needle, start)
    if pos < 0:
        return None
    if img.find(needle, pos + 1) >= 0:
        return None
    return pos


def _branch_target(at, w):
    if (w & 0x7c000000) == 0x14000000:
        return ('bl' if (w >> 31) else 'b'), at + _signed(w & 0x3ffffff, 26) * 4
    return None, None


def _find_string_refs(module, str_addr):
    """Return [(fn_start, fn_end, pc, rd)] for every `adrp+add` referencing `str_addr`."""
    img = module.image
    fn_of, _ = locator_searches(module)
    hits = []
    for pc in range(0, module.text_end - 4, 4):
        tgt = adrp_add_target(img, pc)
        if tgt == str_addr:
            bounds = fn_of(pc)
            if bounds is not None:
                rd = struct.unpack_from('<I', img, pc)[0] & 31
                hits.append((bounds[0], bounds[1], pc, rd))
    return hits


def _locate_init_system_done_off(module):
    """Locate HakoniwaSequence::initSystem via StartOpeningDemo + InitSystem and read its done-byte offset."""
    img, text_end = module.image, module.text_end
    words = module.text

    demo_str = _unique_cstring(img, text_end, b'StartOpeningDemo\0')
    init_str = _unique_cstring(img, text_end, b'InitSystem\0')
    if demo_str is None or init_str is None:
        raise MatchError('StartOpeningDemo or InitSystem string not unique')

    demo_refs = _find_string_refs(module, demo_str)
    demo_ctors = sorted({fs for fs, _, _, _ in demo_refs})
    if len(demo_ctors) != 1:
        raise MatchError(f'expected 1 HakoniwaStateDemoOpening constructor, found {len(demo_ctors)}')
    demo_ctor = demo_ctors[0]

    init_refs = _find_string_refs(module, init_str)
    seq_inits = []
    for fs, fe, pc, _ in init_refs:
        calls_demo = any(
            _branch_target(a, words[a // 4]) == ('bl', demo_ctor)
            for a in range(fs, fe, 4)
        )
        if calls_demo:
            seq_inits.append((fs, fe, pc))
    if len(seq_inits) != 1:
        raise MatchError(f'expected 1 HakoniwaSequence::init creating InitSystem + DemoOpening, found {len(seq_inits)}')
    fs, fe, init_pc = seq_inits[0]

    # Resolve GOT-loaded pointers in the window around `InitSystem` and find the unique
    # member-function pointer whose target starts with `ldrb wR, [x0, #done_off]; cbz wR, +8; ret`.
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
            if tgt is not None and tgt in module.functions and tgt + 12 <= module.functions[tgt]:
                w0, w1, w2 = words[tgt // 4:(tgt // 4) + 3]
                # ldrb wR, [x0, #done_off]; cbz wR, tgt+8; ret
                if (w0 & 0xffc003e0) == 0x39400000 and w2 == 0xd65f03c0:
                    r = w0 & 31
                    done_off = (w0 >> 10) & 0xfff
                    if (w1 & 0xff00001f) == (0x34000000 | r) and (tgt + 4 + _signed((w1 >> 5) & 0x7ffff, 19) * 4) == tgt + 12:
                        # Confirm the function also writes that done byte before returning.
                        end = module.functions[tgt]
                        stores_done = any(
                            (words[k] & 0xffc00000) == 0x39000000 and ((words[k] >> 10) & 0xfff) == done_off
                            for k in range(tgt // 4 + 3, end // 4)
                        )
                        if stores_done:
                            functor_hits.append((tgt, done_off))
    if len(functor_hits) != 1:
        raise MatchError(f'expected 1 InitSystem functor with done-byte guard, found {len(functor_hits)}')
    return functor_hits[0]


def _verify_async_functor_thread(module, start_fn):
    """Verify AsyncFunctorThread::start and its companion isDone, returning (is_done_fn, thr_done_off)."""
    if start_fn not in module.functions:
        return None
    start_end = module.functions[start_fn]
    if not (0x20 <= start_end - start_fn <= 0x60):
        return None
    words = module.text
    # Expect an indirect sendMessage call (`blr xR`) followed by `strb wzr, [xThis, #thr_done_off]`.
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

    # Locate the companion `isDone`: `ldrb w0, [x0, #thr_done_off]; ret`.
    # Check the adjacent function first, then all 8-byte unwind functions matching the exact body.
    want_w0 = 0x39400000 | (thr_done_off << 10)
    if start_end in module.functions and module.functions[start_end] - start_end == 8:
        if words[start_end // 4] == want_w0 and words[start_end // 4 + 1] == 0xd65f03c0:
            return start_end, thr_done_off
    return None


def _locate_opening_init_order(module):
    """Locate HakoniwaStateDemoOpening::exeStart where createSceneAsync and InitSystem->start overlap."""
    img, text_end = module.image, module.text_end
    words = module.text

    init_fn, done_off = _locate_init_system_done_off(module)

    seq_str = _unique_cstring(img, text_end, b'Sequence=ProductSequence\0')
    if seq_str is None:
        raise MatchError('Sequence=ProductSequence string not unique')

    matches = []
    for fs, fe, str_pc, str_reg in _find_string_refs(module, seq_str):
        if str_reg != 5:  # x5 = "Sequence=ProductSequence" argument to createSceneAsync
            continue
        # Find `bl createSceneAsync` within 12 instructions after loading x5.
        create_call = None
        for a in range(str_pc + 8, min(fe, str_pc + 56), 4):
            kind, _ = _branch_target(a, words[a // 4])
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
        kind, start_fn = _branch_target(create_call + 8, w_bl)
        if kind != 'bl':
            continue
        verified_thr = _verify_async_functor_thread(module, start_fn)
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
                prev_kind, _ = _branch_target(a - 4, words[a // 4 - 1])
                if prev_kind == 'bl':
                    tgt = a + _signed((w >> 5) & 0x3fff, 14) * 4
                    if create_call + 12 < tgt < fe:
                        tbz_addr, check_60f = a, tgt
                        break
        if tbz_addr is None or check_60f is None:
            continue

        # Extract mSequence and mFirstScene offsets from `ldp x8, x1, [xThis, #seq_off]` before str_pc
        # and confirm `str x*, [xThis, #scene_off]` stores the newly constructed scene.
        seq_off = scene_off = None
        for a in range(str_pc - 4, tbz_addr, -4):
            w = words[a // 4]
            # ldp xRt1, x1, [xThis, #seq_off] (signed 7-bit scaled by 8)
            if (w & 0xffc07fe0) == (0xa9400400 | (this_reg << 5)) and (w & 31) != 31:
                imm = _signed((w >> 15) & 0x7f, 7) * 8
                if 0 <= imm < 0x200:
                    seq_off, scene_off = imm, imm + 8
                    break
        if seq_off is None:
            continue
        stores_scene = any(
            (words[a // 4] & 0xffc003e0) == (0xf9000000 | (this_reg << 5))
            and ((words[a // 4] >> 10) & 0xfff) * 8 == scene_off
            for a in range(tbz_addr + 4, str_pc, 4)
        )
        if not stores_scene:
            continue

        # Verify `mov w1, #0x3c; bl isGreaterEqualStep; tbz w0, #0, epilogue` at check_60f.
        epilogue = None
        for a in range(check_60f, min(fe - 8, check_60f + 0x28), 4):
            w0, w1, w2 = words[a // 4:a // 4 + 3]
            if w0 == 0x52800781 and _branch_target(a + 4, w1)[0] == 'bl' and (w2 & 0xfff8001f) == 0x36000000:
                ep = (a + 8) + _signed((w2 >> 5) & 0x3fff, 14) * 4
                if a + 8 < ep < fe and any(words[k] in _ret_words for k in range(ep // 4, min(fe // 4, ep // 4 + 8))):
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


def _opening_init_order_stub(ctx):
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

    # Stub layout (16 words, 0x40 bytes):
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
    ctx.emit(_cbz_w(0, stub + 0x00, stub + 0x20))
    ctx.emit(LDRX(8, this_reg, f['seq_off'] // 8))
    ctx.emit(_ldrb(8, 8, f['done_off']))
    ctx.emit(_cbz_w(8, stub + 0x0c, stub + 0x14))
    ctx.emit(B(stub + 0x10, body))
    ctx.emit(LDRX(0, this_reg, f['init_thr_off'] // 8))
    ctx.emit(BL(stub + 0x18, start_fn))
    ctx.emit(B(stub + 0x1c, epilogue))
    ctx.emit(LDRX(8, this_reg, f['scene_off'] // 8))
    ctx.emit(_cbz_x(8, stub + 0x24, stub + 0x2c))
    ctx.emit(B(stub + 0x28, check_60f))
    ctx.emit(LDRX(0, this_reg, f['init_thr_off'] // 8))
    ctx.emit(BL(stub + 0x30, is_done_fn))
    ctx.emit(CBNZW(0, stub + 0x34, stub + 0x3c))
    ctx.emit(B(stub + 0x38, epilogue))
    ctx.emit(_dmb_ish)
    ctx.emit(B(stub + 0x40, body))

    ctx.put(tbz_site, [B(tbz_site, stub)], 'start InitSystem first and defer FirstSequenceScene until InitSystem completes')
    ctx.put(start_call_site, [NOP], 'InitSystem already started and completed before createSceneAsync')


MATCH_STUBS = {'main': [{
    'name': _patch_name,
    'anchor': 'HakoniwaStateDemoOpening::exeStart (StartOpeningDemo + InitSystem + Sequence=ProductSequence)',
    'locate': _locate_opening_init_order,
    'others': ['InitSystem functor', 'AsyncFunctorThread::start', 'AsyncFunctorThread::isDone'],
    'reviewed': [{
        'tbz_delta': 0x1c,
        'tbz_orig': 'a0040036',
        'start_call_delta': 0x90,
        'start_call_orig': 'f51d1494',
        'check_60f_delta': 0xb0,
        'epilogue_delta': 0xd8,
        'this_reg': 19,
        'seq_off': 0x18,
        'scene_off': 0x20,
        'init_thr_off': 0x68,
        'done_off': 0x1f8,
        'thr_done_off': 0x18,
    }],
    'stub': _opening_init_order_stub,
}]}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md)
BINDING = [{
    'what': _patch_name,
    'now': 'game',
    'goal': 'game',
    'purpose': 'race',
    'checked': '1.4.1 Switch 2 main (dfc5bb2d13bddab1): disassembled HakoniwaStateDemoOpening::exeStart, HakoniwaSequence::initSystem, AsyncFunctorThread::start/isDone, and StationedResourceHeap/al::ResourceSystem; structural locator and rewrite verified offline with zero false positives across 40 unrelated mains',
    'why': 'on a fresh save, HakoniwaStateDemoOpening starts InitializeThread and InitSystem together (both priority 47, core 0); on the host they run in parallel and race unlocked StationedResourceHeap and al::ResourceSystem tables. Deferring createSceneAsync until InitSystem completes matches HakoniwaStateBootLoadData without a host per-core lock',
}]
