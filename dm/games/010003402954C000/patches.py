# GRIME II. The first-run license prefab loads through Unity's async queue.
# Bootstrap starts an inactive menu scene first, which blocks the queue if it
# reaches the activation gate before the license request completes.
import struct
from nso_asm import ADRP, B, BEQ, BL, CBNZW, MOVX, STRX
from nso_match import MatchError


def _b_target(img, at):
    """Return target offset of unconditional `b target` at `at`, or None."""
    w = struct.unpack_from('<I', img, at)[0]
    if (w & 0xfc000000) != 0x14000000:
        return None
    imm = w & 0x3ffffff
    if imm & (1 << 25):
        imm -= 1 << 26
    return at + (imm << 2)


def _bl_target(img, at):
    """Return target offset of `bl target` at `at`, or None."""
    w = struct.unpack_from('<I', img, at)[0]
    if (w & 0xfc000000) != 0x94000000:
        return None
    imm = w & 0x3ffffff
    if imm & (1 << 25):
        imm -= 1 << 26
    return at + (imm << 2)


def _locate_order_first_run_loads(module):
    # Locate Bootstrap.<Preload>.MoveNext via the unique LoadSceneAsync(..., 0x64)
    # call setup, bind its enclosing FDE, extract state dispatch and preloadFinished /
    # splashFinished layout, and locate GUI_EulaHandler.get_Accepted in the adjacent
    # splash coroutine.
    img, text_end = module.image, module.text_end
    sig = bytes.fromhex('e1031f2ae2031f2a830c8052e4031f2a')
    anchors = []
    at = img.find(sig, 0, text_end)
    while at >= 0:
        if at % 4 == 0 and at + 24 <= text_end and struct.unpack_from('<I', img, at + 16)[0] == 0xaa1f03e5:
            anchors.append(at)
        at = img.find(sig, at + (4 if at % 4 == 0 else 1), text_end)
    if len(anchors) != 1:
        raise MatchError(f'expected 1 GRIME II Bootstrap scene load anchor, found {len(anchors)}')
    anchor = anchors[0]

    fn = next(((s, e) for s, e in module.functions.items() if s <= anchor < e), None)
    if fn is None:
        raise MatchError(f'no unwind function encloses GRIME II anchor at {anchor:#x}')
    fn_start, fn_end = fn

    # Locate load_site (`adrp xR, slot; ldr x0, [xR, #imm]`) just before the anchor.
    load_site = load_reg = None
    for p in range(max(fn_start, anchor - 0x28), anchor - 8, 4):
        w0, w1 = struct.unpack_from('<2I', img, p)
        if (w0 & 0x9f000000) == 0x90000000 and (w1 & 0xffc003ff) == (0xf9400000 | ((w0 & 0x1f) << 5)):
            load_site, load_reg = p, w0 & 0x1f
            break
    if load_site is None:
        raise MatchError('cannot locate Addressables type slot load before scene load')

    # Locate preloadFinished store (`strb w?, [x<obj>, #preload_off]`) immediately before load_site.
    obj_reg = splash_off = preload_off = None
    for p in range(load_site - 4, max(fn_start, load_site - 0x28) - 4, -4):
        w = struct.unpack_from('<I', img, p)[0]
        if (w & 0xffc00000) == 0x39000000:
            rn = (w >> 5) & 0x1f
            imm = (w >> 10) & 0xfff
            if 19 <= rn <= 28 and imm > 0:
                obj_reg, preload_off, splash_off = rn, imm, imm - 1
                break
    if obj_reg is None:
        raise MatchError('cannot locate Bootstrap preloadFinished flag store before scene load')

    # Locate state_reg, self_reg, boot_reg in the state machine dispatch header.
    state_reg = self_reg = boot_reg = None
    for p in range(fn_start, fn_end - 16, 4):
        w0, w1, w2, w3 = struct.unpack_from('<4I', img, p)
        if ((w0 & 0xfffffc00) == 0xb9401000 and w1 == 0x2a1f03e0
                and w2 == (0x7100081f | ((w0 & 0x1f) << 5))
                and (w3 & 0xfffffc00) == 0xf9401400):
            state_reg = w0 & 0x1f
            self_reg = (w0 >> 5) & 0x1f
            boot_reg = w3 & 0x1f
            break
    if state_reg is None or self_reg != 19:
        raise MatchError('cannot locate Bootstrap.<Preload>.MoveNext state dispatch registers')

    # Verify Bootstrap splashFinished/preloadFinished flag reads inside MoveNext (`ldrb wS, [x<boot>, #off]`).
    if not any(struct.unpack_from('<I', img, p)[0] == (0x39400000 | (splash_off << 10) | (boot_reg << 5) | state_reg)
               for p in range(fn_start, fn_end, 4)):
        raise MatchError('cannot verify splashFinished offset inside Bootstrap.<Preload>.MoveNext')

    # Locate state 4 -> state 5 resume dispatch and state store tail.
    resumes = []
    for p in range(fn_start, fn_end - 16, 4):
        w0, w1, w2, w3 = struct.unpack_from('<4I', img, p)
        if (w0 == (0x52800080 | state_reg)
                and (tgt := _b_target(img, p + 4)) is not None
                and fn_start <= tgt < fn_end
                and w2 == (0x7100141f | (state_reg << 5))
                and (w3 & 0xff00001f) == 0x54000001):
            resumes.append((p + 8, tgt))
    if len(resumes) != 1:
        raise MatchError(f'expected 1 state-5 resume dispatch site, found {len(resumes)}')
    resume_site, store_return = resumes[0]
    if struct.unpack_from('<2I', img, store_return) != (0xb9001000 | (self_reg << 5) | state_reg, 0x52800020):
        raise MatchError(f'unexpected coroutine return tail at {store_return:#x}')

    # Locate GUI_EulaHandler.get_Accepted in the adjacent splash coroutine.
    scan_end = min(text_end, fn_end + 0x2000)
    accepted_hits = set()
    strb_mask = 0x39000000 | (splash_off << 10) | (obj_reg << 5)
    for p in range(fn_end, scan_end - 24, 4):
        w0, _, w2 = struct.unpack_from('<3I', img, p)
        if w0 == 0xaa1f03e0 and (tgt := _bl_target(img, p + 4)) is not None and (w2 & 0xfff8001f) == 0x36000000:
            if any((struct.unpack_from('<I', img, q)[0] & 0xffffffe0) == strb_mask
                   for q in range(p + 12, min(p + 0x28, scan_end), 4)):
                accepted_hits.add(tgt)
    if len(accepted_hits) != 1:
        raise MatchError(f'expected 1 GUI_EulaHandler.get_Accepted target, found {len(accepted_hits)}')
    get_accepted = next(iter(accepted_hits))

    return fn_start, {
        'load_delta': load_site - fn_start,
        'resume_delta': resume_site - fn_start,
        'store_delta': store_return - fn_start,
        'get_accepted': get_accepted,
        'load_reg': load_reg,
        'state_reg': state_reg,
        'self_reg': self_reg,
        'boot_reg': boot_reg,
        'obj_reg': obj_reg,
        'splash_off': splash_off,
        'next_state': 6,
        'load_orig': bytes(img[load_site:load_site + 4]).hex(),
        'resume_orig': bytes(img[resume_site:resume_site + 4]).hex(),
        'orig': f'preload+{preload_off:#x}',
    }


def order_first_run_loads(ctx):
    # Bootstrap.<Preload>.MoveNext sets preloadFinished before requesting the
    # scene. Keep that store so the splash can show the license. Use the game's
    # saved-acceptance check to keep parallel scene loading on repeat boots.
    f = ctx.found
    load_site = ctx.base + f['load_delta']
    resume_site = ctx.base + f['resume_delta']
    store_return = ctx.base + f['store_delta']
    state_reg = f['state_reg']
    obj_reg = f['obj_reg']
    next_state = f['next_state']
    ctx.site(load_site, f['load_orig'])
    ctx.site(resume_site, f['resume_orig'])
    slot = ctx.address(load_site)
    here, emit = ctx.here, ctx.emit
    start = here()
    wait = start + 3 * 4
    load = wait + 5 * 4
    emit(MOVX(0, 31))
    emit(BL(here(), f['get_accepted']))  # GUI_EulaHandler.get_Accepted
    emit(CBNZW(0, here(), load))
    assert here() == wait
    emit(0x39400000 | (f['splash_off'] << 10) | (obj_reg << 5) | state_reg)  # ldrb w<state>, [x<obj>, #splashFinished]
    emit(CBNZW(state_reg, here(), load))
    emit(STRX(31, f['self_reg'], 3))     # yield null (clear the current object)
    emit(0x52800000 | (next_state << 5) | state_reg)  # mov w<state>, #6 (new coroutine state)
    emit(B(here(), store_return))        # store state, return true
    assert here() == load
    emit(ADRP(f['load_reg'], here(), slot))
    emit(B(here(), load_site + 4))       # original scene load with activateOnLoad=false

    resume = here()
    emit(0x7100001f | (next_state << 10) | (state_reg << 5))  # cmp w<state>, #6
    emit(BEQ(here(), resume + 4 * 4))
    emit(int.from_bytes(bytes.fromhex(f['resume_orig']), 'little'))  # original state dispatch
    emit(B(here(), resume_site + 4))
    emit(MOVX(obj_reg, f['boot_reg']))   # dispatch has the Bootstrap instance
    emit(B(here(), wait))

    ctx.put(load_site, [B(load_site, start)], 'finish the first-run license before queuing the inactive menu scene')
    ctx.put(resume_site, [B(resume_site, resume)], 'resume first-run preload after its license wait')


MATCH_STUBS = {'main': [
    {'name': 'First-run license loads before the inactive menu scene',
     'anchor': 'Bootstrap.<Preload>.MoveNext priority=0x64 scene load + splash get_Accepted',
     'locate': _locate_order_first_run_loads,
     'stub': order_first_run_loads,
     'reviewed': [
         {'load_delta': 0x2d31dd8 - 0x2d30c80, 'resume_delta': 0x2d31128 - 0x2d30c80,
          'store_delta': 0x2d31f54 - 0x2d30c80, 'get_accepted': 0x2b0e760,
          'load_reg': 8, 'state_reg': 8, 'self_reg': 19, 'boot_reg': 20, 'obj_reg': 22,
          'splash_off': 0x48, 'next_state': 6, 'load_orig': 'a8d903d0', 'resume_orig': '1f150071',
          'orig': 'preload+0x49'},  # 1.3.19000 v0 MoveNext at 0x2d30c80
     ]},
]}

BINDING = [
    {'what': 'First-run license loads before the inactive menu scene', 'now': 'game', 'goal': 'game', 'purpose': 'runtime',
     'why': "GRIME II's startup coroutines can each wait for the other; future builds carry the patch via structural location of Bootstrap.<Preload>.MoveNext and GUI_EulaHandler.get_Accepted",
     'checked': 'fresh-save Mac boot through the agreement and title, saved-acceptance boot with parallel scene loading, and 1.3.19000 v0 structural rewrite parity offline'},
]
