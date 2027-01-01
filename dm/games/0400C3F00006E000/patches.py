# Mario Kart World (0400C3F00006E000): the rewriter's patches of this game's own code. dm/tools/patch_nso.py loads every profile's patches.py;
# MATCH_FRAME_STEP as described there ("Registered patches"). Patches of Nintendo SDK module builds are in dm/tools/sdk_patches.py
import struct
from nso_asm import ADRP, B
from nso_match import Function, MatchError, _relative

_hdr_status_sym = '_ZN2nn2vi21QueryDisplayHdrStatusEPbPNS0_15HdrOutputFormatEPtPKNS0_7DisplayE'


def _locate_mkw_frame_interval(module):
    """Locate Mario Kart World's frame-interval selector structurally without whole-function fingerprints."""
    callers = module.callers(_hdr_status_sym)
    if not callers:
        raise MatchError(f'MKW: no caller of {_hdr_status_sym}')
    img = module.image
    ldr_mode = bytes.fromhex('681242b9')       # ldr w8, [x19, #0x210]
    str_interval = bytes.fromhex('681602b9')   # str w8, [x19, #0x214]
    mov_w8_1 = bytes.fromhex('28008052')       # mov w8, #1
    matches = []

    for fn_start in sorted(callers):
        fn_end = module.functions[fn_start]
        fn = Function(module, fn_start, callers[fn_start])
        targets = fn.branch_targets()
        for site in range(fn_start, fn_end - 8, 4):
            if img[site:site + 4] != ldr_mode:
                continue
            w_cbnz = struct.unpack_from('<I', img, site + 4)[0]
            if (w_cbnz & 0xff00001f) != 0x35000008:  # cbnz w8, fixed_mode
                continue
            br_cbnz = _relative(w_cbnz)
            if br_cbnz is None:
                continue
            fixed = site + 4 + br_cbnz[1]
            # Validate fixed-mode block: sub w9, w8, #1; cmp w9, #2; b.lo interval
            if not (fn_start <= fixed <= fn_end - 12
                    and img[fixed:fixed + 8] == bytes.fromhex('090500513f090071')):
                continue
            w_blo = struct.unpack_from('<I', img, fixed + 8)[0]
            br_blo = _relative(w_blo)
            if (w_blo & 0xff00001f) != 0x54000003 or br_blo is None:  # b.lo
                continue
            interval = fixed + 8 + br_blo[1]
            if not (site < interval <= fn_end - 4
                    and img[interval - 4:interval + 4] == mov_w8_1 + str_interval):
                continue
            if site + 4 in targets:
                raise MatchError(f'MKW: unexpected branch into site+4 at {site + 4:#x}')
            if fn.uses({'x16', 'x17'}):
                raise MatchError('MKW: x16 or x17 is no longer free in frame-interval function')
            matches.append((fn_start, {'at': site - fn_start, 'interval': interval - fn_start}))

    if len(matches) != 1:
        raise MatchError(f'MKW: expected 1 frame-interval selector, found {len(matches)}')
    return matches[0]


# The framework's frame interval. Once a frame the function (main+0x3a9e28 on v0; main+0x69cbb0 on 1.8.0; x19 the framework) picks the interval in vsyncs at [x19+0x214]: its frame
# mode at [x19+0x210] is 1 = interval 1, 2 = interval 2 (the game's 30 fps mode), 0 = chosen from the frame's CPU time alone ([x19+0x128], the time to the end of the calc call; the whole
# frame's is [x19+0xe8]), so a frame that waits on the GPU keeps interval 1. The interval is added to the vsync counter the game steps by (the global at main+0x33e6ae8; 1.8.0: main+0x37c8438) and set
# as the present interval. On a Mac whose frames take longer than a vsync the game played in slow motion (seen by the user, 2026-11-08). The stub hands the interval the host's step
# instead, at most 2 (the game's own intervals), and counts the vsyncs stepped; the game's 30 fps mode stays its own and is published as a step the game fixes (state +0x24), so the
# host holds those frames 2 vsyncs. Until the host has decided a step, and at fps_target 0, the game's own choice runs. x8, x16 and x17 are free at the site (x8 is loaded there;
# _locate_mkw_frame_interval verifies neither x16 nor x17 is used in the function). Lichii (a GPL emulator; only the facts were taken) found the mode load (its commit 8f70204825:
# ldr w8,[x19,#0x210], 2 = 30 fps, CPU time at +0x128, whole frame at +0xe8); _locate_mkw_frame_interval locates both sites structurally across updates via nn::vi::QueryDisplayHdrStatus.
def frame_step(ctx):
    here, emit, fs_site, fs_put, FS_STATE_OFF, base = ctx.here, ctx.emit, ctx.site, ctx.put, ctx.state, ctx.base
    site, interval = base + ctx.found['at'], base + ctx.found['interval']
    ctx.step_max = 2   # the stub caps the step at the game's own intervals: the host holds frames at most 2 vsyncs, or hold 3 played at 2/3 speed and the debt it paid back was lost
    fs_site(site, '681242b9')       # ldr w8,[x19,#0x210]
    fs_site(interval, '681602b9')   # str w8,[x19,#0x214]: the interval, then the frame goes on
    start = here(); emit(ADRP(16, here(), FS_STATE_OFF))
    for w in (0xb9400211,   # ldr w17,[x16]          target fps (0 = off)
              0x34000211,   # cbz w17,orig (+16)
              0xb9421268,   # ldr w8,[x19,#0x210]    the game's frame mode
              0x7100091f,   # cmp w8,#2
              0x54000100,   # b.eq fixed (+8)        its 30 fps mode
              0xb900261f,   # str wzr,[x16,#0x24]    no step the game fixes
              0xb9402211,   # ldr w17,[x16,#0x20]    step in vsyncs
              0x34000151,   # cbz w17,orig (+10)     not decided yet
              0x52800048,   # mov w8,#2
              0x71000a3f,   # cmp w17,#2
              0x1a889228,   # csel w8,w17,w8,ls      at most 2
              0x14000002,   # b count (+2)
              0xb9002608,   # fixed: str w8,[x16,#0x24]   the host holds 2 vsyncs
              0xf9401a11,   # count: ldr x17,[x16,#0x30]
              0x8b284231,   # add x17,x17,w8,uxtw
              0xf9001a11):  # str x17,[x16,#0x30]    vsyncs stepped
        emit(w)
    emit(B(here(), interval))
    emit(0xb9421268); emit(B(here(), site + 4))   # orig: ldr w8,[x19,#0x210]; back
    fs_put(site, [B(site, start)], 'frame interval: the host\'s step, at most 2, unless the game\'s 30 fps mode is set (state page target fps; 0 = the game\'s choice by CPU time)')

MATCH_FRAME_STEP = {'main': [{
    'name': 'frame interval from the host\'s step',
    'anchor': 'nn::vi::QueryDisplayHdrStatus caller selecting [x19, #0x210] frame mode and [x19, #0x214] present interval',
    'locate': _locate_mkw_frame_interval,
    'stub': frame_step,
    'reviewed': [
        {'at': 0xa0, 'interval': 0x13c},   # v0 main+0x3a9e28
        {'at': 0xa4, 'interval': 0x140},   # 1.8.0 (v917504) main+0x69cbb0
    ],
}]}

BINDING = [
    {'what': 'frame interval from the host\'s step', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the game's own interval choice, located structurally in the QueryDisplayHdrStatus caller on any build keeping those mode/interval fields and free x16/x17",
     'checked': 'v0 and 1.8.0 mains: structural match and byte-identical rewrite verified offline on 1.8.0 (d00e4f39); x16/x17 unused and sites checked (2026-12-16)'},
]
