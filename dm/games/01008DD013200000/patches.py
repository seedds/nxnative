# Ori and the Will of the Wisps (01008DD013200000): the rewriter's patches of this game's own builds. dm/tools/patch_nso.py loads every profile's patches.py and applies those of a module's NSO
# build ID; MATCH_STUBS as described there ("Stubs"). Patches of Nintendo SDK module builds are in dm/tools/sdk_patches.py
import struct

from nso_asm import ADRP, B, BL, CBNZW, LDP, LDP_POST, LDRX, STP, STP_PRE, STRX
from nso_match import MatchError, _signed

# Unity 2018.4.24's GfxDevice keeps one table of constant-buffer layouts (UnityPerDraw, UnityPerMaterial, VGlobals, ...), a vector sorted by name hash | size << 32 of 40-byte entries,
# each holding a std::map of its members (device +0x3068), with their values at +0x3080. The shared device (thread index 0 at +0x2f88) uses it with no lock; the graphics-job devices
# (1-3) take the registry's mutex ([main+0x7e48960], recursive) before they add to it (main+0x2df18). Two threads use the shared device at once: the main thread queues "set this
# constant buffer" to the render thread (GfxDeviceClient slot 0x208, main+0xab7d0, command 0x2737), then registers the layout itself on the real device (slot 0x210, main+0x34f80:
# look it up, insert it, fill its member map) and looks members up (main+0x353c0), while UnityGfxDeviceWorker runs the commands and the draws, which look layouts up, insert the
# missing ones and write their values. Both inserted the same new layout within 0.1 ms, and a vector shift copying an entry's map while the other thread changed it crashed in the
# map copy (main+0x3e528, a node pointer 0x7e600004755): 3 of 7 Mac boots in the first second of the shader loading. The game's own race (it also runs without graphics jobs),
# which the Switch's timing hides. Probes of 45 s of loading: the main thread reaches the shared table only through the register and the member lookup; the render thread through
# the program-parameter apply, the sets and the value writes below. The stubs run Unity's own mutex around every function of the table's API when it works on the shared device,
# so each thread's lookup, insert and use of an entry is whole.


def _find_mutex_wrapper(module, sym):
    hits = []
    limit = min(module.text_end, len(module.image)) - 8
    for off in range(0, limit, 4):
        w0, w1 = struct.unpack_from('<2I', module.image, off)
        if w0 != 0x91002000 or (w1 & 0xfc000000) != 0x14000000:  # add x0, x0, #8; b PLT
            continue
        tgt = off + 4 + _signed(w1 & 0x3ffffff, 26) * 4
        if module._plt_import(tgt) == sym:
            hits.append(off)
    if len(hits) != 1:
        raise MatchError(f'expected 1 {sym} wrapper, found {len(hits)}')
    return hits[0]


def _locate_registry_lock(module):
    """Locate Unity Mutex::Lock/Unlock wrappers, the registry mutex pointer load, and all 10 table API functions."""
    lock = _find_mutex_wrapper(module, '_ZN2nn2os9LockMutexEPNS0_9MutexTypeE')
    unlock = _find_mutex_wrapper(module, '_ZN2nn2os11UnlockMutexEPNS0_9MutexTypeE')

    specs = (
        ('insert a layout', 0, lambda ws: len(ws) >= 25 and 0xb96f8808 in ws[:10] and 0x52862b17 in ws[:25]),
        ('register a layout and its members (main thread)', 0,
         lambda ws: len(ws) >= 24 and 0x2a2003e8 in ws[:16] and 0x72003d1f in ws[:18] and 0x52860b08 in ws[:24]),
        ('look up a member (main thread)', 0,
         lambda ws: len(ws) >= 6 and (ws[3] & 0xffffffe0) == 0xf9582c00 and (ws[5] & 0xffffffe0) == 0x52860b00),
        ("apply a program's parameters (render thread, per draw)", 1,
         lambda ws: len(ws) >= 20 and 0xb9400808 in ws[:12] and 0x3100051f in ws[:12] and 0x784046e8 in ws[:20]),
        ('set a constant buffer (render thread)', 0,
         lambda ws: len(ws) >= 24 and 0x2a2603e8 in ws[:12] and 0x72003d1f in ws[:20] and 0xb9400808 not in ws[:12] and 0x39400108 in ws[:24]),
        ('set several constant buffers (render thread)', 0,
         lambda ws: len(ws) >= 20 and 0x52862b08 in ws[:16] and 0x52861609 in ws[:16] and 0x52861988 in ws[:20]),
        ("write a buffer's values (render thread)", 0,
         lambda ws: len(ws) >= 20 and 0xf9583409 in ws[:16] and 0xf958400a in ws[:20] and 0x5280050b in ws[:16]),
        ("move a layout's bound slots (render thread)", 0,
         lambda ws: len(ws) >= 24 and 0x72003c76 in ws[:16] and 0x5ac012c8 in ws[:24] and 0x321b03e9 in ws[:24]),
        ("reset the layouts' slots", 0,
         lambda ws: len(ws) >= 6 and ws[0] == 0xf9583808 and ws[1] == 0xf958340a),
        ('copy the table into a graphics-job device', 1,
         lambda ws: len(ws) >= 24 and 0x52826008 in ws[:10] and 0x8b080000 in ws[:12] and 0x8b080021 in ws[:12]
         and 0x52845f08 in ws[:16] and 0x52846708 in ws[:20] and 0x52846f08 in ws[:24]),
    )

    found_fns = {}
    for s, e in module.functions.items():
        ws = struct.unpack_from(f'<{(e - s) // 4}I', module.image, s)
        for idx, (what, dev, pred) in enumerate(specs):
            if pred(ws):
                found_fns.setdefault(idx, []).append((s, dev, what))

    missing = [specs[i][0] for i in range(len(specs)) if len(found_fns.get(i, ())) != 1]
    if missing:
        raise MatchError(f'failed unique match for table API functions: {missing}')
    ordered = [found_fns[i][0] for i in range(len(specs))]
    if len({s for s, _, _ in ordered}) != len(specs):
        raise MatchError('matched table API functions overlap')

    base = ordered[0][0]  # insert a layout: holds cbnz w8, _mutex
    base_end = module.functions[base]
    mutex = None
    for off in range(base, min(base + 0x40, base_end - 4), 4):
        w = struct.unpack_from('<I', module.image, off)[0]
        if (w & 0xff00001f) == 0x35000008:  # cbnz w8, _mutex
            cand = off + _signed((w >> 5) & 0x7ffff, 19) * 4
            if cand + 12 <= len(module.image):
                m0, m1, m2 = struct.unpack_from('<3I', module.image, cand)
                if (m0 & 0x9f00001f) == 0x90000000 and (m1 & 0xffc003ff) == 0xf9400000 and (m2 & 0xfc000000) == 0x94000000:
                    if cand + 8 + _signed(m2 & 0x3ffffff, 26) * 4 == lock:
                        mutex = cand
                        break
    if mutex is None:
        raise MatchError('failed to verify registry mutex lock site in insert function')

    wrapped = tuple((s - base, bytes(module.image[s:s + 4]).hex(), dev, what) for s, dev, what in ordered)
    return base, {
        'lock_delta': lock - base,
        'unlock_delta': unlock - base,
        'mutex_delta': mutex - base,
        'wrapped': wrapped,
    }


def registry_lock(ctx):
    here, emit = ctx.here, ctx.emit
    f = ctx.found
    lock = ctx.base + f['lock_delta']
    unlock = ctx.base + f['unlock_delta']
    slot = ctx.address(ctx.base + f['mutex_delta'])

    def mutex_call(fn):
        emit(ADRP(0, here(), slot)); emit(LDRX(0, 0, (slot & 0xfff) // 8)); emit(BL(here(), fn))

    for delta, first, dev, what in f['wrapped']:
        fn = ctx.base + delta
        ctx.site(fn, first)
        start = here(); orig = start + 4 * 23   # the original first instruction, after the 23 words below
        emit(0xb96f8810 | dev << 5)        # ldr w16, [x<dev>, #0x2f88]   device thread index (x16 is dead at a call)
        emit(CBNZW(16, here(), orig))      # a job device: as before (its own table is its thread's; it locks where it adds to the shared one)
        emit(STP_PRE(29, 30, 31, -0x60)); emit(0x910003fd)   # stp x29, x30, [sp, #-0x60]!; mov x29, sp
        for i in range(4): emit(STP(2 * i, 2 * i + 1, 31, 0x10 + 0x10 * i))   # the arguments x0..x7 (none of these functions takes more)
        mutex_call(lock)
        for i in range(4): emit(LDP(2 * i, 2 * i + 1, 31, 0x10 + 0x10 * i))
        emit(BL(here(), orig))
        emit(STRX(0, 31, 2))               # str x0, [sp, #0x10]   the result (the insert's entry)
        mutex_call(unlock)
        emit(LDRX(0, 31, 2)); emit(LDP_POST(29, 30, 31, 0x60)); emit(0xd65f03c0)   # ret
        assert here() == orig
        emit(int.from_bytes(bytes.fromhex(first), 'little')); emit(B(here(), fn + 4))
        ctx.put(fn, [B(fn, start)], f"Unity's constant-buffer table: {what} on the shared device under the registry mutex")


MATCH_STUBS = {
    'main': [
        {
            'name': "Unity's constant-buffer table locked on the shared device",
            'locate': _locate_registry_lock,
            'anchor': 'nn::os::LockMutex/UnlockMutex wrappers and 10 constant-buffer table API functions',
            'stub': registry_lock,
            'reviewed': [{
                'lock_delta': 0xcbebd0 - 0x2d640,
                'unlock_delta': 0xcbebe0 - 0x2d640,
                'mutex_delta': 0x2df18 - 0x2d640,
                'wrapped': (
                    (0x0, 'ff4302d1', 0, 'insert a layout'),
                    (0x34f80 - 0x2d640, 'ffc301d1', 0, 'register a layout and its members (main thread)'),
                    (0x353c0 - 0x2d640, 'f60f1df8', 0, 'look up a member (main thread)'),
                    (0x24550 - 0x2d640, 'ff0302d1', 1, "apply a program's parameters (render thread, per draw)"),
                    (0x24de0 - 0x2d640, 'ffc301d1', 0, 'set a constant buffer (render thread)'),
                    (0x2d200 - 0x2d640, 'ff0302d1', 0, 'set several constant buffers (render thread)'),
                    (0x35510 - 0x2d640, 'ff0301d1', 0, "write a buffer's values (render thread)"),
                    (0x25110 - 0x2d640, 'fc6fbaa9', 0, "move a layout's bound slots (render thread)"),
                    (0x29330 - 0x2d640, '083858f9', 0, "reset the layouts' slots"),
                    (0x29120 - 0x2d640, 'f40f1ef8', 1, 'copy the table into a graphics-job device'),
                ),
            }],
        },
    ],
}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open; checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': "Unity's constant-buffer table locked on the shared device", 'now': 'game', 'goal': 'engine', 'purpose': 'race',
     'why': "Unity 2018.4's threaded GfxDevice: the main thread registers layouts on the real device while the render thread uses the same table; located structurally across the 10 table API functions",
     'blocked': 'no other Unity 2018.4 build on the drive shares this exact table layout (Ori and the Blind Forest 1.0.2 differs); could widen to engine once verified on another Unity 2018.4 title',
     'checked': "probes of both threads inserting the same key and of the table API's callers by thread; exact stub parity verified on 1.2.1 (11c33c7c2dbd3c54)"},
]
