# Paper Mario: The Thousand-Year Door (0100ECD018EBE000): the rewriter's patches of this game's own builds.
# Every frame the clock updater measures time since the last frame (oe::GetProgramTotalActiveTime), rounds to 60 Hz vsyncs, clamps to
# [2, cap], and stores the result as the base clock's step ([x19, #0x44]) before updating the field and battle clocks. Lowering the clamp
# floor from 2 to 1 lets 60 fps step 1 vsync per frame; the frame-step stub writes the host's decided vsync step instead so game time
# matches real time below 60 fps too.
from nso_asm import ADRP, B
from nso_match import MatchError

_step_calls = ('_ZN2nn2oe25GetProgramTotalActiveTimeEv', '_ZN2nn2os13ConvertToTickENS_8TimeSpanE')


def _find_frame_step_floor(fn):
    ws = fn.words
    hits = []
    for i, w in enumerate(ws):
        if (w & 0xffffffe0) != 0x52800040:  # mov wR, #2
            continue
        reg = w & 0x1f
        csel_want = 0x1a80c108 | (reg << 16)  # csel w8, w8, wR, gt
        for j in range(i + 1, min(i + 14, len(ws) - 1)):
            if ws[j] == 0x7100091f and ws[j + 1] == csel_want:  # cmp w8, #2; csel w8, w8, wR, gt
                hits.append((i * 4, w))
                break
    if len(hits) != 1:
        raise MatchError(f'expected 1 Paper Mario 2-vsync clamp floor, found {len(hits)}')
    delta, w = hits[0]
    old_hex = w.to_bytes(4, 'little').hex()
    new_hex = ((w & ~0x3fffe0) | 0x20).to_bytes(4, 'little').hex()  # mov wR, #1
    return [(
        delta, old_hex, new_hex,
        'frame step floor in 60 Hz vsyncs: mov w9,#2 → mov w9,#1 (the game steps by the vsyncs that passed, down to one)',
    )]


def _find_frame_step(fn):
    ws = fn.words
    hits = [
        i * 4 for i in range(1, len(ws) - 2)
        if ws[i - 1] == 0x91008260          # add x0, x19, #0x20
        and ws[i] == 0xbd004660             # str s0, [x19, #0x44]
        and (ws[i + 1] & 0xfc000000) == 0x94000000
        and ws[i + 2] == 0x91016260         # add x0, x19, #0x58
    ]
    if len(hits) != 1:
        raise MatchError(f'expected 1 Paper Mario base clock step store, found {len(hits)}')
    return {'step_delta': hits[0], 'orig': '604600bd'}


def frame_step(ctx):
    here, emit, fs_site, fs_put, FS_STATE_OFF = ctx.here, ctx.emit, ctx.site, ctx.put, ctx.state
    site = ctx.base + ctx.found['step_delta']
    fs_site(site, ctx.found['orig'])
    start = here(); emit(ADRP(16, here(), FS_STATE_OFF))
    for w in (0xb9400211,   # ldr w17,[x16]          target fps (float bits; 0 = off)
              0x34000111,   # cbz w17,orig (+8)
              0xb9402211,   # ldr w17,[x16,#0x20]    step in vsyncs
              0x340000d1,   # cbz w17,orig (+6)      not decided yet
              0x1e230220,   # ucvtf s0,w17           the base clock's step
              0xf9401a10):  # ldr x16,[x16,#0x30]
        emit(w)
    emit(0x8b110210)                                                 # add x16,x16,x17
    emit(ADRP(17, here(), FS_STATE_OFF)); emit(0xf9001a30)           # str x16,[x17,#0x30]    vsyncs stepped
    emit(0xbd004660); emit(B(here(), site + 4))                      # orig: str s0,[x19,#0x44]; back
    fs_put(site, [B(site, start)], 'frame step: the base clock steps by the host\'s vsyncs (state page target fps; 0 = the game\'s measured step)')


MATCH_CUTS = {'main': [
    {'name': 'frame step floor in 60 Hz vsyncs', 'calls': _step_calls, 'find': _find_frame_step_floor},
]}

MATCH_FRAME_STEP = {'main': [
    {'name': 'frame step clock', 'calls': _step_calls, 'find': _find_frame_step,
     'stub': frame_step, 'reviewed': [{'step_delta': 0xa8, 'orig': '604600bd'}]},
]}

BINDING = [
    {'what': 'frame step floor 2 → 1 vsync, and its frame step', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the game's own clock floor and step; MATCH_CUTS and MATCH_FRAME_STEP locate both structurally from oe::GetProgramTotalActiveTime + os::ConvertToTick",
     'checked': '1.0.0 (main+0x2e7540) and 1.0.1 (main+0x2e7750) structural match and rewrite parity offline; 1.0.1 frame-step trace and 44 fps fade check'},
]
