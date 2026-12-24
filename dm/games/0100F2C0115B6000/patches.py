# The Legend of Zelda: Tears of the Kingdom (0100F2C0115B6000): the rewriter's patches of this game's own builds. dm/tools/patch_nso.py loads every profile's patches.py and applies those of a module's NSO build ID;
# CUTS, OBS and FRAME_STEP as described there ("Registered patches"). Patches of Nintendo SDK module builds are in dm/tools/sdk_patches.py
import bisect
import struct
from nso_asm import ADDI, ADRP, B, BL, BLR, CMPR, LDP, LDP_POST, LDRX, MOVX, NOP, STP, STP_PRE, STRX
from nso_match import Function, MatchError, adrp_add_target, locator_searches

# Tears of the Kingdom 1.4.x picks a present interval each frame (1.4.3 main+0x2db174: 2 = 30 fps, 3 under load) and steps its game time by 60 / fps (int fps at timing +0x50,
# read at 1.4.3 main+0x2daa54 and main+0x3e562c). In whole-step mode int fps = 60 / step, and the float fps (timing +0x24, unused, per masagrator's FPSLocker config,
# which found the sites) the same, which the consumers read. Until the host has decided a step (the first frames) the step is the measured frame time (timing frame +0xd8, 19.2 MHz
# ticks), clamped to [1 / cap, 1 / 15 s]; game time that ran ahead after a short frame (the "lead", at most 0.25 s; totk-mobile) is paid back by later frames. Prerendered movies
# hold 30 (the host's movie flag, state +4, hle_movie.c dm_movie_hz), the D-pad menu fade starts at full rate (FPSLocker's fix) and the swapchain argument becomes 1 as in FPSLocker.
#
# All six functions are located without fixed addresses or whole-function fingerprints (anchored on the one caller of nn::oe::TryPopNotificationMessage, read1, which calls step
# directly right before reading timing +0x250), so updates that move code or reallocate registers (such as 1.4.2's D-pad fade using x25/s9 where 1.4.3 uses x24/s10) still match
# with every assumption verified in that build's code, and earlier layouts (1.0.0's interval-based timing object) fail closed cleanly.
# 1.5.0's compiler also inlined the D-pad fade's function into its caller, behind a comparison of the virtual call's target with that function: the screens that do not override it
# run the copy, so every copy gets the stub (FPSLocker's 1.5.0 config changes only the function itself).

_others = ('frame step', 'game step reader 2', 'menu fade', 'swapchain argument', 'view render size')
_anchor = '_ZN2nn2oe25TryPopNotificationMessageEPj'


def _signed(n, bits):
    return n - (1 << bits) if n & (1 << (bits - 1)) else n


def _find_word(img, te, word):
    pat = struct.pack('<I', word)
    out, pos = [], 0
    while True:
        i = img.find(pat, pos, te)
        if i < 0: return out
        if i % 4 == 0: out.append(i)
        pos = i + 4


def _overwrites_reg(module, addr, names):
    """True when the instruction at addr writes one of names without reading any of them."""
    ins = list(module.md.disasm(bytes(module.image[addr:addr + 4]), addr))
    if len(ins) != 1: return False
    rd, wr = ins[0].regs_access()
    read = {ins[0].reg_name(r) for r in rd}
    written = {ins[0].reg_name(r) for r in wr}
    return bool(written & names) and not (read & names)


def _compares_with(fn, target):
    """True when fn forms target's address (adrp xN; add xN,xN,#lo) and then compares with it (cmp xM,xN or cmp xN,xM), as before a copy of target inlined in place of a virtual call."""
    for i, w in enumerate(fn.words[:-1]):
        rd = w & 31
        if rd == 31 or w & 0x9f000000 != 0x90000000 or fn.words[i + 1] & 0xffc003ff != 0x91000000 | rd << 5 | rd: continue
        page = (fn.start + 4 * i & ~0xfff) + (_signed((w >> 5 & 0x7ffff) << 2 | w >> 29 & 3, 21) << 12)
        if page + (fn.words[i + 1] >> 10 & 0xfff) != target: continue
        for u in fn.words[i + 2:i + 6]:
            if u & 0xfffffc1f == 0xeb00001f | rd << 16 or u & 0xffe0ffff == 0xeb00001f | rd << 5: return True
    return False


def _check_reader(fn, site_off):
    """Verify ldr s0,[xR,#0x250] at site_off inside fn converts integer fps to 60.0 / float(fps) * 0.5 with s0 untouched before scvtf s0,s0; returns (site_off, cvt_off, r)."""
    words, i = fn.words, site_off // 4
    w = words[i]
    if w & 0xfffffc1f != 0xbd425000: raise MatchError(f'expected ldr s0,[xR,#0x250] at {fn.start + site_off:#x}')
    r = (w >> 5) & 31
    if r in (16, 17, 31): raise MatchError(f'reader at {fn.start + site_off:#x} uses stub register x{r}')
    cvt_i = next((j for j in range(i + 1, min(len(words), i + 16)) if words[j] == 0x5e21d800), None)
    if cvt_i is None: raise MatchError(f'no scvtf s0,s0 after reader at {fn.start + site_off:#x}')
    win = words[i + 1:min(len(words), cvt_i + 12)]
    has_60 = any(u & 0xffffffe0 == 0x52a84e00 for u in words[max(0, i - 6):min(len(words), cvt_i + 12)])
    if not has_60 or not any(u & 0xfffffc1f == 0x1e201800 for u in win) or 0x1e2c1001 not in win:
        raise MatchError(f'reader at {fn.start + site_off:#x} does not compute 60.0 / fps * 0.5')
    # s0 must stay untouched and control must not branch out or land between the load and scvtf.
    mid_addr = fn.start + site_off + 4
    mid_bytes = bytes(fn.module.image[mid_addr:fn.start + 4 * cvt_i])
    ins = list(fn.module.md.disasm(mid_bytes, mid_addr))
    if len(ins) * 4 != len(mid_bytes): raise MatchError(f'undecodable instructions after reader at {fn.start + site_off:#x}')
    s0_regs = {'s0', 'd0', 'q0', 'v0', 'b0', 'h0'}
    for op in ins:
        if op.mnemonic.startswith(('b', 'cb', 'tb', 'ret')):
            raise MatchError(f'branch {op.mnemonic} between reader and scvtf at {op.address:#x}')
        rd, wr = op.regs_access()
        if {op.reg_name(reg) for reg in (*rd, *wr)} & s0_regs:
            raise MatchError(f's0 touched between reader and scvtf at {op.address:#x}')
    targets = fn.branch_targets()
    if any(fn.start + site_off < t <= fn.start + 4 * cvt_i for t in targets):
        raise MatchError(f'branch target lands between reader and scvtf at {fn.start + site_off:#x}')
    return site_off, 4 * cvt_i, r


def _parse_step(module, start):
    """Verify the frame-step function at start and return (site_off, epilogue_off)."""
    if start not in module.functions:
        raise MatchError(f'frame step target {start:#x} is not a verified unwind function')
    fn = Function(module, start, [])
    words = fn.words
    if len(words) < 16 or words[0] & 0xffc003ff != 0xd10003ff:
        raise MatchError(f'frame step at {start:#x} does not start with sub sp,sp,#frame')
    frame = (words[0] >> 10) & 0xfff
    # Walk the prologue saves (stp/str onto sp and add x29,sp,#fp) to find the first body instruction.
    saves, idx = [], 1
    while idx < min(len(words), 12):
        w = words[idx]
        if w & 0xffc003e0 == 0xa90003e0:   # stp xRt,xRt2,[sp,#imm]
            saves.append(('stp', w & 0x3fffff))
        elif w & 0xffc003e0 == 0xf90003e0:  # str xRt,[sp,#imm]
            saves.append(('str', w & 0x3fffff))
        elif w & 0xffc003ff == 0x910003fd:  # add x29,sp,#fp
            pass
        else:
            break
        idx += 1
    if not saves or words[idx] != 0x39416009:
        raise MatchError(f'frame step at {start:#x} lacks ldrb w9,[x0,#0x58] after prologue')
    site_off = 4 * idx
    head = words[idx + 1:idx + 8]
    fw_reg = next((u & 31 for u in head if u & 0xffffffe0 == 0xaa0103e0), None)
    tm_reg = next((u & 31 for u in head if u & 0xffffffe0 == 0xaa0003e0), None)
    if fw_reg is None or tm_reg is None or 0xf9408c28 not in head:
        raise MatchError(f'frame step at {start:#x} does not match expected x0/x1 timing setup')
    # Confirm timing +0x50 receives 60 / interval and timing +0x24 is never referenced on x0 / x<tm_reg>.
    has_fps_store = any(
        words[k] & 0xffffffe0 == 0x52800780
        and any(u & 0xffe0fc00 == 0x1ac00c00 for u in words[k + 1:k + 8])
        and any(u & 0xffffffe0 == (0xb9005000 | (tm_reg << 5)) for u in words[k + 1:k + 10])
        for k in range(idx, len(words))
    )
    if not has_fps_store:
        raise MatchError(f'frame step at {start:#x} does not store 60 / interval to [x{tm_reg},#0x50]')
    for op in fn._decoded():
        if '#0x24' in op.op_str and any(r in op.op_str for r in ('[x0,', f'[x{tm_reg},')):
            raise MatchError(f'frame step at {start:#x} uses timing +0x24 at {op.address:#x}')
    if fn.uses({'v16', 'v17', 'v18', 'v19'}):
        raise MatchError(f'frame step at {start:#x} uses scratch vector registers')
    rets = [k for k, w in enumerate(words) if w == 0xd65f03c0]
    if len(rets) != 1:
        raise MatchError(f'frame step at {start:#x} has {len(rets)} returns (need one)')
    ret_i, = rets
    if ret_i < len(saves) + 1 or words[ret_i - 1] != (0x910003ff | (frame << 10)):
        raise MatchError(f'frame step at {start:#x} epilogue does not restore sp frame {frame:#x}')
    restores, ep_i = [], ret_i - 2
    while ep_i >= idx:
        w = words[ep_i]
        if w & 0xffc003e0 == 0xa94003e0: restores.append(('stp', w & 0x3fffff))
        elif w & 0xffc003e0 == 0xf94003e0: restores.append(('str', w & 0x3fffff))
        else: break
        ep_i -= 1
    if sorted(restores) != sorted(saves):
        raise MatchError(f'frame step at {start:#x} epilogue restores do not match prologue saves')
    return site_off, 4 * (ep_i + 1)


def find_frame_step(fn):
    """Locate all six Tears of the Kingdom 1.4.x timing and render-scale functions and verify every site's instructions, branches and dead registers; returns (found, others)."""
    module = fn.module
    img, te, text = module.image, module.text_end, fn.text
    starts = sorted(module.functions)

    def fn_of(addr):
        pos = bisect.bisect_right(starts, addr) - 1
        if pos >= 0:
            s = starts[pos]
            if s <= addr < module.functions[s]: return s
        return None

    # 1 & 2. read1 (this anchor, the one caller of nn::oe::TryPopNotificationMessage) and step (its direct bl target).
    r1_hits = []
    for i in range(len(fn.words) - 1):
        w_bl, w_ld = fn.words[i], fn.words[i + 1]
        if w_bl & 0xfc000000 != 0x94000000 or w_ld & 0xfffffc1f != 0xbd425000: continue
        r = (w_ld >> 5) & 31
        pre = fn.words[max(0, i - 4):i]
        if (0x91080000 | (r << 5)) not in pre or (0xaa0003e1 | (r << 16)) not in pre: continue
        step_start = fn.start + 4 * i + _signed(w_bl & 0x3ffffff, 26) * 4
        r1_hits.append((step_start, _check_reader(fn, 4 * (i + 1))))
    if len(r1_hits) != 1:
        raise MatchError(f'{len(r1_hits)} step-call + fps-reader sites in {fn.start:#x} (need one)')
    (step_start, read1_info), = r1_hits
    step_info = _parse_step(module, step_start)

    # 3. read2: the one other ldr s0,[xR,#0x250] + 60.0 / float(fps) * 0.5 site in main.
    r2_hits = []
    for cvt_addr in _find_word(img, te, 0x5e21d800):   # scvtf s0,s0
        s = fn_of(cvt_addr)
        if s is None or s == fn.start: continue
        cvt_i = cvt_addr // 4
        for j in range(max(s // 4, cvt_i - 15), cvt_i):
            if text[j] & 0xfffffc1f != 0xbd425000: continue
            try:
                info = _check_reader(Function(module, s, []), 4 * j - s)
            except MatchError:
                continue
            if info[1] == cvt_addr - s: r2_hits.append((s, info))
    if len(r2_hits) != 1:
        raise MatchError(f'{len(r2_hits)} second fps-reader sites in main (need one)')
    (read2_start, read2_info), = r2_hits

    # 4. D-pad menu fade: unique 5-instruction pattern; base register (x24 on 1.4.3, x25 on 1.4.2) and destination (s10 / s9) are read from the code.
    fade_hits = []
    for and_addr in _find_word(img, te, 0x121c6d08):   # and w8,w8,#0xfffffff0
        i = and_addr // 4 - 3
        if i < 0 or i + 5 > len(text): continue
        if text[i] != 0x1e202008 or text[i + 1] & 0xffffffe0 != 0x1f080400 or text[i + 2] & 0xfffffc1f != 0x79402808: continue
        base, dst = (text[i + 2] >> 5) & 31, text[i + 1] & 31
        if base in (8, 31) or text[i + 4] != (0x79002808 | (base << 5)): continue
        s = fn_of(4 * i)
        if s is None or 4 * (i + 5) > module.functions[s]: continue
        fade_fn = Function(module, s, [])
        rel_i = (4 * i - s) // 4
        if (0xbc5e0001 | (base << 5)) not in fade_fn.words[max(0, rel_i - 8):rel_i]: continue
        if (0xbc1e0000 | (base << 5) | dst) not in fade_fn.words[rel_i + 5:rel_i + 24]: continue
        if 4 * i + 4 in fade_fn.branch_targets(): continue
        fade_hits.append((fade_fn, (4 * i - s, base, dst)))
    # The function itself: the one hit every other hit's function compares a virtual call's target with (1.5.0 inlined it into its caller).
    owners = [hit for hit in fade_hits if all(other is hit or _compares_with(other[0], hit[0].start) for other in fade_hits)]
    if len(owners) != 1:
        raise MatchError(f'{len(fade_hits)} D-pad menu fade sites in main (need one function and its inlined copies)')
    (fade_fn, fade_info), = owners
    fade_start = fade_fn.start
    fade_copies = tuple((copy.start + off - fn.start, base, dst) for copy, (off, base, dst) in fade_hits if copy is not fade_fn)

    # 5. Swapchain argument: unique 20-byte triple-buffer setter (2 vs 3 buffers) and its one direct caller.
    setters = []
    for s, e in module.functions.items():
        if e - s != 20: continue
        i = s // 4
        if text[i] != 0x7200003f or text[i + 1] & 0xffffffe0 != 0x52800040 or text[i + 4] != 0xd65f03c0: continue
        t = text[i + 1] & 31
        if text[i + 2] == (0x1a800400 | (t << 16) | (t << 5) | t) and text[i + 3] & 0xffc003ff == (0x39000000 | t):
            buf_off = (text[i + 3] >> 10) & 0xfff
            if buf_off > 0: setters.append((s, buf_off))
    if len(setters) != 1:
        raise MatchError(f'{len(setters)} triple-buffer setters in main (need one)')
    (setter_start, buf_off), = setters
    swap_hits = []
    for i, w in enumerate(text):
        if w & 0xfc000000 != 0x94000000: continue
        if 4 * i + _signed(w & 0x3ffffff, 26) * 4 != setter_start: continue
        s = fn_of(4 * i)
        if s is None or 4 * i - 4 < s: continue
        prev = text[i - 1]
        if prev & 0xfffffc1f != 0x3940a001 or ((prev >> 5) & 31) == 16: continue
        # Confirm setPresentInterval (reading [x0, buf_off - 1]) is called right after.
        iv_ok = False
        for k in range(i + 1, min(module.functions[s] // 4, i + 5)):
            if text[k] & 0xfc000000 != 0x94000000: continue
            t2 = 4 * k + _signed(text[k] & 0x3ffffff, 26) * 4
            if t2 in module.functions and text[t2 // 4] & 0xfffffc00 == (0x39400000 | ((buf_off - 1) << 10)):
                iv_ok = True; break
        if iv_ok: swap_hits.append((s, (4 * i - 4 - s, int(prev))))
    if len(swap_hits) != 1:
        raise MatchError(f'{len(swap_hits)} swapchain argument callers in main (need one)')
    (swap_start, swap_info), = swap_hits

    # 6. View render size + dynamic resolution multiplier inside the same unwind function.
    view_pat = bytes.fromhex('08d0a8524008251e6108241e0401271e0610241e')
    view_hits, pos = [], 0
    while True:
        at = img.find(view_pat, pos, te)
        if at < 0: break
        if at % 4 == 0: view_hits.append(at)
        pos = at + 4
    if len(view_hits) != 1:
        raise MatchError(f'{len(view_hits)} view render size sites in main (need one)')
    view_addr, = view_hits
    view_start = fn_of(view_addr)
    if view_start is None or view_addr + 0x18 > module.functions[view_start]:
        raise MatchError(f'view render size at {view_addr:#x} is not inside a verified unwind function')
    view_fn = Function(module, view_start, [])
    if any(view_addr < t < view_addr + 0x10 for t in view_fn.branch_targets()):
        raise MatchError(f'branch lands inside view render size block at {view_addr:#x}')
    if not _overwrites_reg(module, view_addr + 0x14, {'x8', 'w8'}):
        raise MatchError(f'w8 is not overwritten after view render size at {view_addr:#x}')
    if view_fn.uses({'v7', 'v16'}):
        raise MatchError(f'view render size at {view_start:#x} uses stub registers v7/v16')
    dyn_hits = []
    for j in range(len(view_fn.words) - 3):
        if view_fn.words[j:j + 3] != [0xbd402906, 0x1e2608a5, 0x1e260884]: continue
        wb = view_fn.words[j + 3]
        if wb & 0xfc000000 != 0x14000000: continue
        target = view_start + 4 * (j + 3) + _signed(wb & 0x3ffffff, 26) * 4
        if view_start <= target < view_fn.end and _overwrites_reg(module, target, {'x8', 'w8'}):
            dyn_hits.append(4 * j)
    if len(dyn_hits) != 1:
        raise MatchError(f'{len(dyn_hits)} dynamic-resolution sites in view render size at {view_start:#x} (need one)')
    view_info = (view_addr - view_start, dyn_hits[0])

    found = {'step': step_info, 'read1': read1_info, 'read2': read2_info, 'fade': fade_info, 'swap': swap_info, 'view': view_info}
    if fade_copies:
        found['fade copies'] = fade_copies
    others = {'frame step': step_start, 'game step reader 2': read2_start, 'menu fade': fade_start, 'swapchain argument': swap_start, 'view render size': view_start}
    return found, others


def stub(ctx):
    """Install the frame-step and render-scale stubs."""
    here, emit, fs_site, fs_put, FS_STATE_OFF = ctx.here, ctx.emit, ctx.site, ctx.put, ctx.state
    o, f = ctx.others, ctx.found
    step, read1, read2, fade, swap, view = o['frame step'], ctx.base, o['game step reader 2'], o['menu fade'], o['swapchain argument'], o['view render size']
    step_off, epilogue_off = f['step']
    # frame step (replaces ldrb w9,[x0,#0x58], the first instruction after the prologue)
    fs_site(step + step_off, '09604139')
    start = here(); emit(ADRP(16, here(), FS_STATE_OFF))
    for w in (0xbd400200,   # ldr s0,[x16]           target fps
              0x1e202008,   # fcmp s0,#0.0
              0x54000640,   # b.eq off (+50)        target 0: original path
              0xb9402202,   # ldr w2,[x16,#0x20]     step in vsyncs
              0x340001a2,   # cbz w2,elapsed (+13)   not decided yet: by the measured frame time
              0x1e230041,   # ucvtf s1,w2
              0x1e27d003,   # fmov s3,#30.0
              0x1e211872,   # fdiv s18,s3,s1
              0x1e322a52,   # fadd s18,s18,s18       fps = 60 / step
              0xbd002412,   # str s18,[x0,#0x24]     float fps
              0x52800785,   # mov w5,#60
              0x1ac208a5,   # udiv w5,w5,w2
              0xb9005005,   # str w5,[x0,#0x50]      integer fps
              0xf9401a04,   # ldr x4,[x16,#0x30]
              0x8b224084,   # add x4,x4,w2,uxtw
              0xf9001a04):  # str x4,[x16,#0x30]     vsyncs stepped
        emit(w)
    emit(B(here(), step + epilogue_off))                                # the original epilogue
    for w in (0xf9406c22,   # elapsed: ldr x2,[x1,#0xd8]  last frame time in 19.2 MHz ticks
              0x9e630041,   # ucvtf d1,x2
              0x529f0003,   # mov w3,#0xf800
              0x72a02483,   # movk w3,#0x124,lsl #16 (19,200,000)
              0x1e630062,   # ucvtf d2,w3
              0x1e621821,   # fdiv d1,d1,d2          elapsed seconds
              0xb9400604,   # ldr w4,[x16,#4]        movie flag
              0x1e27d003,   # fmov s3,#30.0
              0x7100009f,   # cmp w4,#0
              0x1e201c60,   # fcsel s0,s3,s0,ne      cap = movie ? 30 : target
              0x1e22c000,   # fcvt d0,s0
              0x1e6e1003,   # fmov d3,#1.0
              0x1e601864,   # fdiv d4,d3,d0          shortest step 1 / cap
              0x1e65d005,   # fmov d5,#15.0
              0x1e651865,   # fdiv d5,d3,d5          longest step 1 / 15
              0xfd400606,   # ldr d6,[x16,#8]        lead
              0x1e663827,   # fsub d7,d1,d6
              0x1e6448e7,   # fmax d7,d7,d4
              0x1e6558e7,   # fmin d7,d7,d5          step = clamp(elapsed - lead)
              0x1e6728c6,   # fadd d6,d6,d7
              0x1e6138c6,   # fsub d6,d6,d1          lead += step - elapsed
              0x2f00e410,   # movi d16,#0
              0x1e7048c6,   # fmax d6,d6,d16
              0x1e6a1011,   # fmov d17,#0.25
              0x1e7158c6,   # fmin d6,d6,d17         lead in [0, 0.25]
              0xfd000606,   # str d6,[x16,#8]
              0x1e671872,   # fdiv d18,d3,d7         fps = 1 / step
              0x1e624252,   # fcvt s18,d18
              0xbd002412,   # str s18,[x0,#0x24]     float fps
              0x1e380245,   # fcvtzs w5,s18
              0xb9005005,   # str w5,[x0,#0x50]      integer fps
              0xfd400e13,   # ldr d19,[x16,#0x18]
              0x1e672a73,   # fadd d19,d19,d7
              0xfd000e13):  # str d19,[x16,#0x18]    game seconds stepped
        emit(w)
    emit(B(here(), step + epilogue_off))                                # the original epilogue
    emit(0x39416009); emit(B(here(), step + step_off + 4))              # off: ldrb w9,[x0,#0x58]; back
    fs_put(step + step_off, [B(step + step_off, start)], 'frame step from the host in whole vsyncs, by elapsed time until it has decided one (state page target fps; 0 = original interval logic)')
    # the two readers of the integer fps: float fps when on; the scvtf a few instructions later moves into the stub (s0 is not touched in between)
    r1_off, r1_cvt, r1 = f['read1']
    r2_off, r2_cvt, r2 = f['read2']
    for site, cvt, r in ((read1 + r1_off, read1 + r1_cvt, r1), (read2 + r2_off, read2 + r2_cvt, r2)):
        fs_site(site, struct.pack('<I', 0xbd425000 | r << 5).hex()); fs_site(cvt, '00d8215e')
        start = here(); emit(STP_PRE(16, 17, 31, -16)); emit(ADRP(16, here(), FS_STATE_OFF))
        for w in (0xb9400211,                # ldr w17,[x16]
                  0x34000071,                # cbz w17,off (+12)
                  0xbd422400 | r << 5,       # ldr s0,[xR,#0x224]  float fps
                  0x14000003,                # b done (+12)
                  0xbd425000 | r << 5,       # off: ldr s0,[xR,#0x250]  integer fps
                  0x5e21d800,                # scvtf s0,s0
                  0xa8c147f0):               # done: ldp x16,x17,[sp],#16
            emit(w)
        emit(B(here(), site + 4))
        fs_put(site, [B(site, start)], 'game step reads the float fps (original integer fps and scvtf when off)')
        fs_put(cvt, [NOP], 'scvtf moved into the stub at the load')
    # D-pad menu fade (w8 is overwritten right after the site; base and dst vary by build: x24/s10 on 1.4.3 and 1.5.0, x25/s9 on 1.4.2 and in 1.5.0's inlined copy;
    # uses fadd s<dst>,s0,s1 instead of fmov s8,#1.0 so callee-saved s8 stays untouched in both the function and any inlined caller)
    fade_off, *fade_regs = f['fade']
    for site, fade_base, fade_dst in ((fade + fade_off, *fade_regs), *((read1 + off, *regs) for off, *regs in f.get('fade copies', ()))):
        fmadd = 0x1f080400 | fade_dst
        fs_site(site, '0820201e' + struct.pack('<I', fmadd).hex())
        start = here(); emit(ADRP(8, here(), FS_STATE_OFF))
        for w in (0xb9400108, 0x340001c8,                  # ldr w8,[x8]; cbz w8,off (+56)
                  0x1e202028, 0x54000121,                  # fcmp s1,#0.0; b.ne go (+36)
                  0x785fa008 | fade_base << 5, 0x7100151f, 0x540000c1,   # ldurh w8,[x<base>,#-6]; cmp w8,#5; b.ne go (+24)
                  0x785f8008 | fade_base << 5, 0x7100151f, 0x54000061,   # ldurh w8,[x<base>,#-8]; cmp w8,#5; b.ne go (+12)
                  0x1e212800 | fade_dst, 0x14000002,       # fadd s<dst>,s0,s1 (s0 * 1.0 + s1, s8 untouched); b cmp_s0 (+8)
                  fmadd, 0x1e202008, 0x14000003,           # go: fmadd s<dst>,s0,s8,s1; cmp_s0: fcmp s0,#0.0; b end (+12)
                  0x1e202008, fmadd):                      # off: the original fcmp s0,#0.0; fmadd s<dst>,s0,s8,s1
            emit(w)
        emit(B(here(), site + 8))
        fs_put(site, [B(site, start), NOP], 'D-pad menu fade starts at full rate under fractional steps (FPSLocker)')
    # swapchain argument (x16 is dead before the bl that follows)
    swap_off, swap_word = f['swap']
    fs_site(swap + swap_off, struct.pack('<I', swap_word).hex())
    start = here(); emit(ADRP(16, here(), FS_STATE_OFF))
    for w in (0xb9400210, 0x34000070, 0x52800021, 0x14000002, swap_word):   # ldr w16,[x16]; cbz w16,off; mov w1,#1; b end; off: original ldrb w1,[xR,#0x28]
        emit(w)
    emit(B(here(), swap + swap_off + 4))
    fs_put(swap + swap_off, [B(swap + swap_off, start)], 'swapchain argument 1 when on (FPSLocker)')
    # Render scale (state +0x10, float written by the loader: DM_RENDER_SCALE, 1.0 by default). view sizes each view: screen size x the view's scale (5/6 for the scene: 1600x896
    # docked) x the dynamic-resolution multiplier, clamped to 8..16384 and floored to the view's alignment. The stub multiplies both extents by the factor (s6, w8 and the flags are dead
    # at view_off: s6 is set to 8.0 right after); any factor but 1.0 also replaces the dynamic multiplier (dyn_off) with 1, so the size is fixed. 1.0 = bit-exact original
    view_off, dyn_off = f['view']
    fs_site(view + view_off, '08d0a8524008251e6108241e0401271e'); fs_site(view + dyn_off, '062940bd')
    start = here(); emit(ADRP(8, here(), FS_STATE_OFF))
    for w in (0xbd401106,   # ldr s6,[x8,#0x10]   render scale
              0x1e250840,   # fmul s0,s2,s5       (original)
              0x1e240861,   # fmul s1,s3,s4       (original)
              0x1e2020c8,   # fcmp s6,#0.0
              0x5400006d,   # b.le skip (+12)     not set
              0x1e260800,   # fmul s0,s0,s6
              0x1e260821,   # fmul s1,s1,s6
              0x52a8d008,   # skip: mov w8,#0x46800000 (original)
              0x1e270104):  # fmov s4,w8          (original)
        emit(w)
    emit(B(here(), view + view_off + 0x10))
    fs_put(view + view_off, [B(view + view_off, start)], 'view render size x the host render scale (1.0 = original)'); ctx.render_scale = 1
    start = here(); emit(0xbd402906); emit(ADRP(8, here(), FS_STATE_OFF))   # ldr s6,[x8,#0x28] (original: the dynamic multiplier); x8 is dead after it
    for w in (0xbd401107,   # ldr s7,[x8,#0x10]
              0x1e2e1010,   # fmov s16,#1.0
              0x1e3020e0,   # fcmp s7,s16
              0x54000080,   # b.eq done (+16)     scale 1: the game's dynamic resolution
              0x1e2020e8,   # fcmp s7,#0.0
              0x5400004d,   # b.le done (+8)      not set
              0x1e204206):  # fmov s6,s16         a fixed scale: no dynamic multiplier
        emit(w)
    emit(B(here(), view + dyn_off + 4))
    fs_put(view + dyn_off, [B(view + dyn_off, start)], 'dynamic resolution only at render scale 1.0')


# Anchored on the one caller of nn::oe::TryPopNotificationMessage (read1, which calls step directly), locating all six functions and verifying every site's instructions, branches and
# dead registers in each build's code: survives updates that move code or change register allocation (1.4.3 checked byte-identical; 1.4.2's x25/s9 menu fade variant covered) or inline
# the menu fade's function into its caller (1.5.0).
MATCH_FRAME_STEP = {'main': [
    {'name': '60 fps frame step and render scale', 'calls': _anchor, 'others': _others, 'find': find_frame_step, 'stub': stub,
     'reviewed': [
         {'step': (0x18, 0x110), 'read1': (0x34, 0x4c, 19), 'read2': (0x4c, 0x58, 22), 'fade': (0x130, 24, 10), 'swap': (0x1a4, 0x3940a261), 'view': (0x9c, 0x15c)},   # 1.4.3
         {'step': (0x18, 0x110), 'read1': (0x34, 0x4c, 19), 'read2': (0x4c, 0x58, 22), 'fade': (0x130, 25, 9), 'swap': (0x1a4, 0x3940a261), 'view': (0x9c, 0x15c)},    # 1.4.2 fade registers (x25/s9)
         {'step': (0x18, 0x110), 'read1': (0x34, 0x4c, 19), 'read2': (0x4c, 0x58, 22), 'fade': (0x128, 24, 10), 'fade copies': ((0x15b110, 25, 9),), 'swap': (0x1a4, 0x3940a261), 'view': (0x9c, 0x15c)},   # 1.5.0
     ]},
]}


# Ultrahand / Recall screen-pick use-after-free (issues #2155, #4232):
# Model(Analyze/Opa) writes each pickable actor's 8-byte GameModelController->0x20 pointer (holding Actor*) — or for LOD PreActors, &PreActorModelWrapper->0x40 (holding PreActor*|1) —
# into the transient "ptr" target, ScreenPicker::draw writes it to a circular-ring CPU-visible slot via a graphics-stage SSBO draw, ScreenPicker::update (running before draw in each
# frame) reads it back during render on frame F+2 into [Player+0x6b0] (leaving the slot non-zero), and BaseProcExecutor dereferences *[Player+0x6b0] on frame F+3 after
# BaseProcMgr::updateDeleteList has already run tryFinalize and enqueued the actor to BaseProcCreateAndDeleteThread (freeing both the 8-byte slot and the Actor on the same frame).
# Seven bugs compound: ModelComponent::tryFinalize, ModelUnit::isRenderFinished and GameModelController's bit-8 instanced-model check only wait 1 frame (last_drawn_frame < current_frame);
# ScreenPicker::read never zeroes [slot+0x10] after reading; ScreenPicker::registerCallback initializes cb->skip_frames = 2 instead of 3 and reuses unzeroed circular-ring slots
# (ScreenPicker #0 has 8 slots = 4 callback pairs), so calc(F0) decrements 2->1, draw(F0) writes only slot[1-p], calc(F1) decrements 1->0, and update(F1) reads the never-written
# slot[p] holding a freed pointer left behind by an earlier cancelled callback; GameModelController::tryFinalize only guards Camera/Compendium ([SceneRenderer+0xb70]), not
# ScreenPicker #0's active callbacks or readback_buf[]; and PreActorModelHandle::freeWrapper frees PreActorModelWrapper (0x50 bytes, +0x40) on map-cell teardown without scrubbing
# ScreenPicker #0.
# Root-cause fix across all seven sites (located structurally):
# 1-3. Require 3 extra frames (last_drawn_frame + 3 < current_frame when != 0, matching gsys's own 3-frame GPU drain) in ModelComponent::tryFinalize, ModelUnit::isRenderFinished,
#      and InstancedModel::isRenderFinished (GameModelController bit-8 path) so an actor and its 8-byte slot live through frame F+3 until frame F+3's ScreenPicker::update overwrites [Player+0x6b0].
# 4.   Consume-once ScreenPicker::read: zero [slot+0x10] right after reading it so skipped Analyze passes or late GPU writes never replay a stale, already-freed pointer.
# 5.   ScreenPicker::registerCallback: initialize cb->skip_frames to 3 instead of 2 so both ping-pong slots are drawn and GPU-completed 2 frames earlier before update() reads either.
# 6-7. Shared ScreenPicker #0 scrub helper called from GameModelController::tryFinalize (with this->0x20) and PreActorModelHandle::freeWrapper (with wrapper+0x40): zero *P and, under
#      ScreenPicker #0's mutex, clear any active ScreenPickCallback whose getPtr() equals P and zero any readback_buf[0..slot_count-1] entry whose [slot+0x10] equals P.
_pick_others = (
    'model unit render finished',
    'instanced model render finished',
    'screen picker read',
    'screen picker register callback',
    'game model controller try finalize',
    'pre actor model free wrapper',
)


def _reg_num(name):
    if name in ('fp', 'x29', 'w29'): return 29
    if name in ('lr', 'x30', 'w30'): return 30
    if len(name) >= 2 and name[0] in ('x', 'w') and name[1:].isdigit():
        n = int(name[1:])
        if 0 <= n <= 30: return n
    return None


def _fn_written_regs(module, start, end):
    """Return (words, written_sets) for [start:end], treating bl/blr as clobbering x0..x18 and x30."""
    code = bytes(module.image[start:end])
    words = list(struct.unpack('<' + 'I' * (len(code) // 4), code))
    insns = list(module.md.disasm(code, start))
    if len(insns) * 4 != len(code):
        raise MatchError(f'undecodable instruction in function at {start:#x}')
    written = []
    for ins in insns:
        out = set()
        if ins.mnemonic in ('bl', 'blr'):
            out.update(range(19))
            out.add(30)
        _, ws = ins.regs_access()
        for r in ws:
            n = _reg_num(ins.reg_name(r))
            if n is not None: out.add(n)
        written.append(out)
    return words, written


def _dec_ldr_x_imm(w):
    if w & 0xffc00000 == 0xf9400000: return w & 31, (w >> 5) & 31, ((w >> 10) & 0xfff) * 8
    return None


def _dec_ldr_w_imm(w):
    if w & 0xffc00000 == 0xb9400000: return w & 31, (w >> 5) & 31, ((w >> 10) & 0xfff) * 4
    return None


def _dec_ldrsw_imm(w):
    if w & 0xffc00000 == 0xb9800000: return w & 31, (w >> 5) & 31, ((w >> 10) & 0xfff) * 4
    return None


def _dec_ldr_x_pre(w):
    if w & 0xffe00c00 == 0xf8400c00: return w & 31, (w >> 5) & 31, _signed((w >> 12) & 0x1ff, 9)
    return None


def _dec_ldr_w_pre(w):
    if w & 0xffe00c00 == 0xb8400c00: return w & 31, (w >> 5) & 31, _signed((w >> 12) & 0x1ff, 9)
    return None


def _dec_add_x_imm(w):
    if w & 0xff800000 == 0x91000000:
        imm = (w >> 10) & 0xfff
        if w & (1 << 22): imm <<= 12
        return w & 31, (w >> 5) & 31, imm
    return None


def _dec_mov_x(w):
    if w & 0xffe0ffe0 == 0xaa0003e0 and (w & 31) != 31: return w & 31, (w >> 16) & 31
    return None


def _dec_mov_w(w):
    if w & 0xffe0ffe0 == 0x2a0003e0: return w & 31, (w >> 16) & 31
    return None


def _dec_movz_w(w):
    if w & 0xffe00000 == 0x52800000: return w & 31, (w >> 5) & 0xffff
    return None


def _dec_smaddl(w):
    if w & 0xffe08000 == 0x9b200000: return w & 31, (w >> 5) & 31, (w >> 16) & 31, (w >> 10) & 31
    return None


def _dec_umaddl(w):
    if w & 0xffe08000 == 0x9ba00000: return w & 31, (w >> 5) & 31, (w >> 16) & 31, (w >> 10) & 31
    return None


def _is_branch_or_call(w):
    return (w & 0x7c000000 == 0x14000000           # b / bl
            or w & 0xff000010 == 0x54000000        # b.cond
            or w & 0x7e000000 == 0x34000000        # cbz / cbnz
            or w & 0x7e000000 == 0x36000000        # tbz / tbnz
            or w & 0xfffffc1f == 0xd63f0000        # blr
            or w & 0xfffffc1f == 0xd61f0000        # br
            or w & 0xfffffc1f == 0xd65f0000)       # ret


def _entry_x0_regs(words, written):
    """Return per-instruction sets of GP registers guaranteed to hold entry x0 before each instruction executes."""
    n = len(words)
    if n == 0: return []
    in_sets = [None] * n
    in_sets[0] = frozenset((0,))
    work = [0]
    has_ind_br = False

    def run():
        nonlocal has_ind_br
        while work:
            k = work.pop()
            cur = in_sets[k]
            w = words[k]
            mv = _dec_mov_x(w)
            if mv is not None and mv[0] != 31 and mv[1] in cur:
                out = cur | {mv[0]}
            else:
                out = cur - written[k]
            if w & 0xfc000000 == 0x14000000:                         # b target
                tgt = k + _signed(w & 0x3ffffff, 26)
                succs = (tgt,) if 0 <= tgt < n else ()
            elif w & 0xfffffc1f == 0xd61f0000:                       # br xN (jump table or tail call)
                has_ind_br = True
                succs = ()
            elif w & 0xfffffc1f == 0xd65f0000 or w & 0xffe0001f == 0xd4200000:   # ret / brk
                succs = ()
            elif w & 0xff000010 == 0x54000000 or w & 0x7e000000 == 0x34000000:   # b.cond / cbz / cbnz
                tgt = k + _signed((w >> 5) & 0x7ffff, 19)
                succs = tuple(s for s in (k + 1, tgt) if 0 <= s < n)
            elif w & 0x7e000000 == 0x36000000:                       # tbz / tbnz
                tgt = k + _signed((w >> 5) & 0x3fff, 14)
                succs = tuple(s for s in (k + 1, tgt) if 0 <= s < n)
            else:
                succs = (k + 1,) if k + 1 < n else ()
            for s in succs:
                prev = in_sets[s]
                nxt = out if prev is None else (prev & out)
                if nxt != prev:
                    in_sets[s] = nxt
                    work.append(s)

    run()
    if has_ind_br:
        # Any otherwise-unreachable block could be a jump-table target; propagate empty entry state from it.
        for k in range(n):
            if in_sets[k] is None:
                in_sets[k] = frozenset()
                work.append(k)
        run()
    return [s if s is not None else frozenset() for s in in_sets]


def _verify_screen_picker_read(module, spr_start, spr_end, cb_abs_i, s_reg, c_reg):
    """Verify ScreenPicker::read's connected view/readback_buf/stride/align/member-table chain feeding [xS, #0x10]."""
    words, written = _fn_written_regs(module, spr_start, spr_end)
    n = len(words)
    cb_rel = cb_abs_i - spr_start // 4

    def preserved(lo, hi, reg):
        return all(reg not in written[k] for k in range(lo, hi))

    def last_write(before_i, reg, stop_branch=False):
        for k in range(before_i - 1, -1, -1):
            if reg in written[k]: return k
            if stop_branch and _is_branch_or_call(words[k]): return None
        return None

    def match_vcall(blr_i, obj_reg):
        w = words[blr_i]
        if w & 0xfffffc1f != 0xd63f0000: return None
        v_reg = (w >> 5) & 31
        # Verify mov x0, xObj (or xObj already x0) preserved into blr.
        has_this = False
        if obj_reg == 0 and preserved(max(0, blr_i - 8), blr_i, 0):
            has_this = True
        else:
            for k in range(blr_i - 1, max(-1, blr_i - 9), -1):
                mv = _dec_mov_x(words[k])
                if mv == (0, obj_reg) and preserved(k + 1, blr_i, 0) and preserved(k + 1, blr_i, obj_reg):
                    has_this = True
                    break
                if _is_branch_or_call(words[k]): break
        if not has_this: return None
        # Verify ldr xVt, [xObj, #0]; ldr xV, [xVt, #vt_off]; blr xV.
        vslot_i = last_write(blr_i, v_reg, stop_branch=True)
        if vslot_i is None or blr_i - vslot_i > 4: return None
        dec_slot = _dec_ldr_x_imm(words[vslot_i])
        if dec_slot is None or dec_slot[0] != v_reg: return None
        _, vt_reg, vt_off = dec_slot
        if vt_reg == 31 or not (0 < vt_off < 0x1000 and vt_off % 8 == 0): return None
        vt_i = last_write(vslot_i, vt_reg, stop_branch=True)
        if vt_i is None or vslot_i - vt_i > 4: return None
        dec_vt = _dec_ldr_x_imm(words[vt_i])
        if dec_vt != (vt_reg, obj_reg, 0): return None
        return vt_off

    def find_align_def(use_i, reg, obj_reg):
        cur_i, cur_reg = use_i, reg
        for _ in range(2):
            def_i = last_write(cur_i, cur_reg, stop_branch=False)
            if def_i is None: return None
            if words[def_i] & 0xfffffc1f == 0xd63f0000 and cur_reg == 0:
                vt_off = match_vcall(def_i, obj_reg)
                if vt_off is not None and preserved(def_i + 1, cur_i, 0):
                    return def_i, vt_off
                return None
            mv = _dec_mov_w(words[def_i])
            if mv is not None and mv[0] == cur_reg and mv[1] != 31 and preserved(def_i + 1, cur_i, cur_reg):
                cur_i, cur_reg = def_i, mv[1]
                continue
            return None
        return None

    # 1. Unique `ldrb wF, [xC, #8]; tbnz wF, #1, cb_rel` branching to the pointer-callback dispatch.
    tbnz_hits = []
    for k in range(1, n):
        wk = words[k]
        if wk & 0xfff80000 != 0x37080000: continue                         # tbnz wF, #1, target
        if k + _signed((wk >> 5) & 0x3fff, 14) != cb_rel: continue
        f_reg = wk & 31
        if words[k - 1] == (0x39402000 | (c_reg << 5) | f_reg):            # ldrb wF, [xC, #8]
            tbnz_hits.append(k)
    if len(tbnz_hits) != 1:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: expected 1 flag branch to pointer callback, got {len(tbnz_hits)}')
    tbnz_i, = tbnz_hits

    # 2. Connected member-table chain immediately before `ldrb wF, [xC, #8]` feeding xS (`spr_s`):
    #    ldr xT1, [xUb, #tbl_off] -> ldr xT2, [xT1] -> ldr wT3, [xT2, #field0_off] -> add xS, xT3, xRb
    add_i = last_write(tbnz_i - 1, s_reg, stop_branch=True)
    if add_i is None or tbnz_i - 1 - add_i > 4 or words[add_i] & 0xffe0fc00 != 0x8b000000 or (words[add_i] & 31) != s_reg:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing add xS, xField0, xRb feeding pointer callback')
    a_rn, a_rm = (words[add_i] >> 5) & 31, (words[add_i] >> 16) & 31
    if a_rn == 31 or a_rm == 31 or a_rn == a_rm:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid slot-address add operands')

    f0_match = None
    for cand_t3, cand_rb in ((a_rn, a_rm), (a_rm, a_rn)):
        fi = last_write(add_i, cand_t3, stop_branch=True)
        if fi is None or add_i - fi > 6: continue
        dec_f0 = _dec_ldr_w_imm(words[fi])
        if dec_f0 is None or dec_f0[0] != cand_t3: continue
        if not preserved(fi, add_i, cand_rb): continue
        if f0_match is not None:
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: ambiguous field0 offset load')
        f0_match = (fi, cand_t3, cand_rb, dec_f0[1], dec_f0[2])
    if f0_match is None:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing field0 offset load before slot add')
    f0_i, _, rb_reg, t2_reg, field0_off = f0_match
    if t2_reg == 31 or not (0 <= field0_off < 0x1000 and field0_off % 4 == 0):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid field0 offset {field0_off:#x}')

    deref_i = last_write(f0_i, t2_reg, stop_branch=True)
    if deref_i is None or f0_i - deref_i > 6:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing member-table entry load')
    dec_deref = _dec_ldr_x_imm(words[deref_i])
    if dec_deref is None or dec_deref[0] != t2_reg or dec_deref[2] != 0 or dec_deref[1] == 31:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: unexpected member-table entry load')
    t1_reg = dec_deref[1]

    tbl_i = last_write(deref_i, t1_reg, stop_branch=True)
    if tbl_i is None or deref_i - tbl_i > 6 or tbl_i >= cb_rel:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing member-table pointer load')
    dec_tbl = _dec_ldr_x_imm(words[tbl_i])
    if dec_tbl is None or dec_tbl[0] != t1_reg or dec_tbl[1] == 31:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: unexpected member-table pointer load')
    _, ub_reg, tbl_off = dec_tbl
    if not (0 < tbl_off < 0x1000 and tbl_off % 8 == 0):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid member-table offset {tbl_off:#x}')

    # 3. Connected stride-alignment and readback_buf indexing chain feeding xRb (`umaddl`):
    #    aligned_stride = (stride + align - 1) & -align; xRb = readback_buf + slot_idx * aligned_stride
    um_i = last_write(add_i, rb_reg, stop_branch=False)
    if um_i is None or not preserved(um_i + 1, add_i, rb_reg):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing umaddl feeding readback slot')
    # If an optional hook detour branches out between um_i and tbl_i and jumps back before add_i, ensure it preserves rb_reg and ub_reg.
    for bi in range(um_i + 1, tbl_i + 1):
        wb = words[bi]
        if wb & 0xff000010 == 0x54000000:
            tgt = bi + _signed((wb >> 5) & 0x7ffff, 19)
            if 0 <= tgt < n:
                for dk in range(tgt, min(n, tgt + 16)):
                    if rb_reg in written[dk] or ub_reg in written[dk]:
                        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: detour clobbers readback or ub register')
                    if words[dk] & 0xfc000000 == 0x14000000: break
    dec_um = _dec_umaddl(words[um_i])
    if dec_um is None or dec_um[0] != rb_reg or dec_um[3] == 31:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: readback slot is not computed by umaddl')
    _, um_rn, um_rm, rb_base_reg = dec_um

    and_match = None
    for cand_al in (um_rn, um_rm):
        ai = last_write(um_i, cand_al, stop_branch=True)
        if ai is None or um_i - ai > 6 or words[ai] & 0xffe0fc00 != 0x0a000000 or (words[ai] & 31) != cand_al:
            continue
        if and_match is not None:
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: ambiguous aligned-stride and')
        and_match = (ai, (words[ai] >> 5) & 31, (words[ai] >> 16) & 31)
    if and_match is None:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing aligned-stride mask (and)')
    and_i, and_rn, and_rm = and_match

    align_pair = None
    for cand_neg, cand_sub in ((and_rn, and_rm), (and_rm, and_rn)):
        ni = last_write(and_i, cand_neg, stop_branch=True)
        if ni is None or and_i - ni > 6: continue
        if words[ni] & 0xffe0ffe0 != 0x4b0003e0 or (words[ni] & 31) != cand_neg: continue  # neg wNeg, wAlign2
        align2_reg = (words[ni] >> 16) & 31
        si = last_write(and_i, cand_sub, stop_branch=False)
        if si is None or and_i - si > 14 or not preserved(si + 1, and_i, cand_sub): continue
        if words[si] & 0xffc00000 != 0x51000000 or (words[si] & 31) != cand_sub: continue  # sub wSub, wSum, #1
        if ((words[si] >> 10) & 0xfff) != 1: continue
        sum_reg = (words[si] >> 5) & 31
        if align_pair is not None:
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: ambiguous stride alignment operands')
        align_pair = (ni, align2_reg, si, sum_reg)
    if align_pair is None:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing (stride + align - 1) & -align sequence')
    neg_i, align2_reg, sub_i, sum_reg = align_pair

    sum_i = last_write(sub_i, sum_reg, stop_branch=True)
    if sum_i is None or sub_i - sum_i > 6 or words[sum_i] & 0xffe0fc00 != 0x0b000000 or (words[sum_i] & 31) != sum_reg:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing stride + align add')
    sum_rn, sum_rm = (words[sum_i] >> 5) & 31, (words[sum_i] >> 16) & 31

    align2 = find_align_def(neg_i, align2_reg, ub_reg)
    if align2 is None:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: align for neg does not come from ub vtable call')
    _, align_vt_off = align2

    stride_reg = None
    for cand_al, cand_st in ((sum_rn, sum_rm), (sum_rm, sum_rn)):
        a1 = find_align_def(sum_i, cand_al, ub_reg)
        if a1 is not None and a1[1] == align_vt_off:
            if stride_reg is not None:
                raise MatchError(f'ScreenPicker::read at {spr_start:#x}: ambiguous stride/align add operands')
            stride_reg = cand_st
    if stride_reg is None:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: align for add does not match ub vtable+{align_vt_off:#x}')

    # 4. Trace xUb, xView, readback_buf, and stride back to ScreenPicker* (`x0`) and view_stride.
    def trace_smaddl(view_reg, before_i):
        si = last_write(before_i, view_reg, stop_branch=False)
        if si is None or not preserved(si + 1, before_i, view_reg): return None
        dec = _dec_smaddl(words[si])
        if dec is None or dec[0] != view_reg: return None
        _, sm_rn, sm_rm, views_reg = dec
        vs = None
        for cand_vs in (sm_rn, sm_rm):
            mi = last_write(si, cand_vs, stop_branch=True)
            if mi is None or si - mi > 8: continue
            mz = _dec_movz_w(words[mi])
            if mz is not None and mz[0] == cand_vs and 0 < mz[1] < 0x1000:
                if vs is not None: return None
                vs = mz[1]
        if vs is None: return None
        return si, vs, views_reg

    # Trace xUb -> xView + ub_off.
    ub_i = last_write(tbl_i, ub_reg, stop_branch=False)
    if ub_i is None or not preserved(ub_i + 1, tbl_i, ub_reg):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: cannot trace ub base register')
    dec_ub_pre = _dec_ldr_x_pre(words[ub_i])
    dec_ub_add = _dec_add_x_imm(words[ub_i])
    if dec_ub_pre is not None and dec_ub_pre[1] == ub_reg:
        ub_off = dec_ub_pre[2]
        mv_i = last_write(ub_i, ub_reg, stop_branch=True)
        mv = _dec_mov_x(words[mv_i]) if mv_i is not None else None
        if mv is None or mv[0] != ub_reg or mv[1] == 31:
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: ub pre-index not initialized from view')
        view_reg, view_use_i = mv[1], mv_i
    elif dec_ub_add is not None and dec_ub_add[0] == ub_reg and dec_ub_add[1] != 31:
        view_reg, ub_off, view_use_i = dec_ub_add[1], dec_ub_add[2], ub_i
    else:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: unexpected ub base setup')
    if not (0 < ub_off < 0x1000 and ub_off % 8 == 0):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid ub offset {ub_off:#x}')

    entry_sm = trace_smaddl(view_reg, view_use_i)
    if entry_sm is None:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: view pointer not computed by smaddl')
    view_sm_i, view_stride, views_reg = entry_sm

    # Verify views_reg and view_count come from x0 (ScreenPicker*) at entry.
    sp_at = _entry_x0_regs(words, written)
    views_i = last_write(view_sm_i, views_reg, stop_branch=True)
    dec_views = _dec_ldr_x_imm(words[views_i]) if views_i is not None else None
    if dec_views is None or dec_views[0] != views_reg or dec_views[1] not in sp_at[views_i]:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: views array not loaded from ScreenPicker*')
    views_off = dec_views[2]
    if not (0 < views_off < 0x1000 and views_off % 8 == 0):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid views offset {views_off:#x}')

    cnt_offs = set()
    for k in range(view_sm_i):
        dec_cnt = _dec_ldr_w_imm(words[k])
        if dec_cnt is not None and dec_cnt[1] in sp_at[k] and 0 < dec_cnt[2] < 0x1000 and dec_cnt[2] != views_off:
            cnt_offs.add(dec_cnt[2])
    if len(cnt_offs) != 1:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: expected 1 view_count load from ScreenPicker*, got {len(cnt_offs)}')
    view_cnt_off, = cnt_offs

    # Trace readback_buf load from view.
    rbbuf_i = last_write(um_i, rb_base_reg, stop_branch=False)
    dec_rb = _dec_ldr_x_imm(words[rbbuf_i]) if rbbuf_i is not None and preserved(rbbuf_i + 1, um_i, rb_base_reg) else None
    if dec_rb is None or dec_rb[0] != rb_base_reg:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: readback_buf not loaded by ldr x')
    _, rb_view_reg, rbbuf_off = dec_rb
    if not (0 < rbbuf_off < 0x1000 and rbbuf_off % 8 == 0):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid readback_buf offset {rbbuf_off:#x}')
    view2_sm_i = None
    if rb_view_reg == view_reg and preserved(view_sm_i + 1, rbbuf_i, view_reg):
        pass
    else:
        sm2 = trace_smaddl(rb_view_reg, rbbuf_i)
        if sm2 is None or sm2[1] != view_stride:
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: readback_buf base is not a view pointer')
        view2_sm_i = sm2[0]

    # Trace stride load from view (either via pre-indexed/add stride_ptr or direct [view, #stride_off]).
    st_ld_i = last_write(sum_i, stride_reg, stop_branch=False)
    dec_st = _dec_ldr_w_imm(words[st_ld_i]) if st_ld_i is not None and preserved(st_ld_i + 1, sum_i, stride_reg) else None
    if dec_st is None or dec_st[0] != stride_reg:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: stride not loaded by ldr w')
    _, st_base_reg, st_imm = dec_st
    if st_imm == 0:
        st_def_i = last_write(st_ld_i, st_base_reg, stop_branch=False)
        if st_def_i is None or not preserved(st_def_i + 1, st_ld_i, st_base_reg):
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: cannot trace stride base register')
        dec_sp_pre = _dec_ldr_w_pre(words[st_def_i])
        dec_sp_add = _dec_add_x_imm(words[st_def_i])
        if dec_sp_pre is not None and dec_sp_pre[1] == st_base_reg:
            stride_off = dec_sp_pre[2]
            mv_i = last_write(st_def_i, st_base_reg, stop_branch=True)
            mv = _dec_mov_x(words[mv_i]) if mv_i is not None else None
            if mv is None or mv[0] != st_base_reg or mv[1] != view_reg or not preserved(view_sm_i + 1, mv_i, view_reg):
                raise MatchError(f'ScreenPicker::read at {spr_start:#x}: stride pre-index not initialized from view')
        elif dec_sp_add is not None and dec_sp_add[0] == st_base_reg and dec_sp_add[1] == view_reg and preserved(view_sm_i + 1, st_def_i, view_reg):
            stride_off = dec_sp_add[2]
        else:
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: unexpected stride base setup')
    else:
        same_v1 = st_base_reg == view_reg and preserved(view_sm_i + 1, st_ld_i, view_reg)
        same_v2 = view2_sm_i is not None and st_base_reg == rb_view_reg and st_ld_i > view2_sm_i and preserved(view2_sm_i + 1, st_ld_i, rb_view_reg)
        if not (same_v1 or same_v2):
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: stride base is not a view pointer')
        stride_off = st_imm
    if not (0 < stride_off < 0x1000 and stride_off % 4 == 0):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid stride offset {stride_off:#x}')

    member_tbl_off = ub_off + tbl_off
    if member_tbl_off >= 0x1000 or len({ub_off, member_tbl_off, rbbuf_off, stride_off}) != 4:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: conflicting view offsets ({ub_off:#x}, {member_tbl_off:#x}, {rbbuf_off:#x}, {stride_off:#x})')

    return view_stride, view_cnt_off, views_off, rbbuf_off, ub_off, stride_off, align_vt_off, tbl_off, field0_off, 0x10


def _verify_screen_picker_update(module, spu_start, spu_end):
    """Verify ScreenPicker::update's connected mutex, view-array, and intrusive-list layout."""
    words, written = _fn_written_regs(module, spu_start, spu_end)
    sp_at = _entry_x0_regs(words, written)
    n = len(words)

    def preserved(lo, hi, reg):
        return all(reg not in written[k] for k in range(lo, hi))

    def last_write(before_i, reg, stop_branch=False):
        for k in range(before_i - 1, -1, -1):
            if reg in written[k]: return k
            if stop_branch and _is_branch_or_call(words[k]): return None
        return None

    # 1. Mutex add xM, xSp, #mutex_off feeding bl lock_fn and tail-call b unlock_fn.
    lock_fn = unlock_fn = mutex_off = mutex_reg = lock_i = None
    for k, w in enumerate(words):
        if lock_fn is None and w & 0xfc000000 == 0x94000000:
            # Find add xM, xSp, #mutex_off before bl lock_fn feeding x0.
            arg0_i = last_write(k, 0, stop_branch=True)
            cand_m = None
            if arg0_i is not None:
                mv = _dec_mov_x(words[arg0_i])
                add0 = _dec_add_x_imm(words[arg0_i])
                if mv is not None and mv[0] == 0 and mv[1] != 31:
                    m_def = last_write(arg0_i, mv[1], stop_branch=True)
                    addm = _dec_add_x_imm(words[m_def]) if m_def is not None else None
                    if addm is not None and addm[0] == mv[1] and addm[1] in sp_at[m_def] and 0 < addm[2] < 0x1000:
                        cand_m = (mv[1], addm[2], m_def)
                elif add0 is not None and add0[0] == 0 and add0[1] in sp_at[arg0_i] and 0 < add0[2] < 0x1000:
                    cand_m = (0, add0[2], arg0_i)
            if cand_m is not None:
                mutex_reg, mutex_off, _ = cand_m
                lock_fn = spu_start + k * 4 + _signed(w & 0x3ffffff, 26) * 4
                lock_i = k
        elif lock_fn is not None and unlock_fn is None and w & 0xfc000000 == 0x14000000:
            tgt = spu_start + k * 4 + _signed(w & 0x3ffffff, 26) * 4
            if not spu_start <= tgt < spu_end:
                # Verify tail call passes mutex_reg (or add x0, xSp, #mutex_off) in x0.
                u0_i = last_write(k, 0, stop_branch=True)
                ok_unlock = False
                if u0_i is not None:
                    mv = _dec_mov_x(words[u0_i])
                    addu = _dec_add_x_imm(words[u0_i])
                    if mv == (0, mutex_reg) and mutex_reg != 0 and preserved(lock_i + 1, u0_i, mutex_reg):
                        ok_unlock = True
                    elif addu is not None and addu[0] == 0 and addu[1] in sp_at[u0_i] and addu[2] == mutex_off:
                        ok_unlock = True
                if ok_unlock:
                    unlock_fn = tgt
    if not (lock_fn and unlock_fn and mutex_off):
        raise MatchError(f'ScreenPicker::update at {spu_start:#x}: missing mutex lock/unlock chain')

    # 2. Connected view lookup on ScreenPicker* -> smaddl xView -> intrusive list (list_off, head_off, noff_off, node->next).
    sm_hits = []
    for k in range(lock_i + 1, n):
        dec = _dec_smaddl(words[k])
        if dec is None: continue
        v_reg, sm_rn, sm_rm, views_reg = dec
        views_i = last_write(k, views_reg, stop_branch=True)
        dec_views = _dec_ldr_x_imm(words[views_i]) if views_i is not None else None
        if dec_views is None or dec_views[0] != views_reg or dec_views[1] not in sp_at[views_i]: continue
        views_off = dec_views[2]
        if not (0 < views_off < 0x1000 and views_off % 8 == 0): continue
        vs = None
        for cand_vs in (sm_rn, sm_rm):
            mi = last_write(k, cand_vs, stop_branch=True)
            if mi is None or k - mi > 8: continue
            mz = _dec_movz_w(words[mi])
            if mz is not None and mz[0] == cand_vs and 0 < mz[1] < 0x1000:
                if vs is not None: vs = None; break
                vs = mz[1]
        if vs is None: continue
        # Find view_count load from ScreenPicker* before smaddl.
        cnt_offs = set()
        for j in range(lock_i + 1, k):
            dc = _dec_ldr_w_imm(words[j])
            if dc is not None and dc[1] in sp_at[j] and 0 < dc[2] < 0x1000 and dc[2] != views_off:
                cnt_offs.add(dc[2])
        if len(cnt_offs) != 1: continue
        view_cnt_off, = cnt_offs
        # Verify head = [xView, #head_off], sentinel = xView + list_off (either order), cmp xHead, xSent, and noff = [xView, #noff_off].
        heads, sents, noff_match = [], [], None
        for j in range(k + 1, min(n, k + 28)):
            if v_reg in written[j]: break
            dh = _dec_ldr_x_imm(words[j])
            if dh is not None and dh[1] == v_reg and 0 < dh[2] < 0x1000 and dh[2] % 8 == 0:
                heads.append((j, dh[0], dh[2]))
            ds = _dec_add_x_imm(words[j])
            if ds is not None and ds[1] == v_reg and 0 < ds[2] < 0x1000 and ds[2] % 8 == 0:
                sents.append((j, ds[0], ds[2]))
            dn = _dec_ldrsw_imm(words[j])
            if dn is not None and dn[1] == v_reg and 0 < dn[2] < 0x1000 and dn[2] % 4 == 0:
                if noff_match is None: noff_match = (j, dn[0], dn[2])
        if noff_match is None: continue
        n_i, noff_reg, noff_off = noff_match
        list_pairs = []
        for h_i, head_reg, head_off in heads:
            for s_i, sent_reg, list_off in sents:
                if list_off + 8 != head_off or noff_off <= head_off: continue
                cmp_lo = max(h_i, s_i) + 1
                if any(words[j] & 0xffe0fc1f == 0xeb00001f and {(words[j] >> 5) & 31, (words[j] >> 16) & 31} == {head_reg, sent_reg}
                       for j in range(cmp_lo, min(n, cmp_lo + 4))):
                    list_pairs.append((head_reg, head_off, list_off))
        if len(list_pairs) != 1: continue
        head_reg, head_off, list_off = list_pairs[0]
        # Verify sub xCb, xHead, xNoff and node->next load at +8.
        sub_i = None
        for j in range(n_i + 1, min(n, n_i + 10)):
            wj = words[j]
            if wj & 0xffe0fc00 == 0xcb000000 and ((wj >> 5) & 31) == head_reg and ((wj >> 16) & 31) == noff_reg:
                sub_i = (j, wj & 31)
                break
        if sub_i is None: continue
        cb_sub_i, cb_reg = sub_i
        node_regs = {head_reg}
        has_next = False
        for j in range(cb_sub_i + 1, min(n, cb_sub_i + 10)):
            wj = words[j]
            if wj & 0xffe0fc00 == 0x8b000000 and {(wj >> 5) & 31, (wj >> 16) & 31} == {cb_reg, noff_reg}:
                node_regs.add(wj & 31)
            dl = _dec_ldr_x_imm(wj)
            if dl is not None and dl[1] in node_regs and dl[2] == 8:
                has_next = True
                break
        if not has_next: continue
        sm_hits.append((vs, view_cnt_off, views_off, list_off, head_off, noff_off))
    if len(sm_hits) != 1:
        raise MatchError(f'ScreenPicker::update at {spu_start:#x}: expected 1 intrusive-list view chain, got {len(sm_hits)}')
    view_stride, view_cnt_off, views_off, list_off, head_off, noff_off = sm_hits[0]
    return lock_fn, unlock_fn, mutex_off, view_stride, view_cnt_off, views_off, list_off, head_off, noff_off


def _adrp_global_target(img, text, idx, end_i):
    """Decode `adrp xF, page` at idx followed within 3 insns by `add xF, xF, #imm` or GOT `ldr xF, [xF, #imm]`, returning (f_reg, global_addr, next_i) or None."""
    w0 = text[idx]
    if w0 & 0x9f000000 != 0x90000000: return None
    f = w0 & 31
    if f == 31: return None
    imm = (((w0 >> 5) & 0x7ffff) << 2) | ((w0 >> 29) & 3)
    page = ((idx * 4) & ~0xfff) + (_signed(imm, 21) << 12)
    for j in range(idx + 1, min(end_i, idx + 4)):
        w1 = text[j]
        if w1 & 0xff8003ff == (0x91000000 | (f << 5) | f):   # add xF, xF, #imm
            off = (w1 >> 10) & 0xfff
            if w1 & (1 << 22): off <<= 12
            return f, page + off, j + 1
        if w1 & 0xffc003ff == (0xf9400000 | (f << 5) | f):   # ldr xF, [xF, #imm] (GOT slot)
            got = page + (((w1 >> 10) & 0xfff) << 3)
            if 0 <= got <= len(img) - 8:
                return f, struct.unpack_from('<Q', img, got)[0], j + 1
    return None


def _locate_screen_pick_finalization(module):
    """Locate all seven screen-pick finalization sites structurally across ModelComponent, ModelUnit, InstancedModel, ScreenPicker, GameModelController and PreActorModelHandle."""
    img, te, text = module.image, module.text_end, module.text
    fn_of, scan_words = locator_searches(module)

    mc_hits, mu_hits = [], []
    # The 6-instruction max(model->last_drawn_frame) loop, as (first word, word it leaves to): closed by b.ne -24, or on 1.5.0 by b.eq out; b -28.
    loops = [(at // 4 - 6, at // 4 + 1) for at in scan_words((0x54ffff41,))]
    for at in scan_words((0x17fffff9,)):
        j = at // 4 - 1
        if j >= 0 and text[j] & 0xff00001f == 0x54000000: loops.append((j - 6, j + _signed((text[j] >> 5) & 0x7ffff, 19)))
    for i, k in loops:
        if i < 0: continue
        w0, w1, w2, w3, w4, w5 = text[i], text[i + 1], text[i + 2], text[i + 3], text[i + 4], text[i + 5]
        if w0 & 0xfffffc00 != 0xf8408400: continue                        # ldr xA, [xB], #8
        a = w0 & 31
        if a == 31: continue
        if w1 != (0xf9400000 | (a << 5) | a): continue                    # ldr xA, [xA]
        if w2 != (0xb9401800 | (a << 5) | a): continue                    # ldr wA, [xA, #0x18] (last_drawn_frame)
        if w3 & 0xfffffc1f != (0x6b00001f | (a << 16)): continue          # cmp wM, wA
        m = (w3 >> 5) & 31
        if m in (31, a) or w4 != (0x1a808000 | (a << 16) | (m << 5) | m): continue   # csel wM, wM, wA, hi
        if w5 & 0xfffffc00 != 0xf1002000 or ((w5 >> 5) & 31) != (w5 & 31): continue  # subs xC, xC, #8
        bounds = fn_of(i * 4)
        if bounds is None: continue
        fn_start, fn_end = bounds
        # Advance to the frame-counter load where the loop leaves to (following one optional internal `b`).
        if not fn_start <= k * 4 < fn_end: continue
        if text[k] & 0xfc000000 == 0x14000000:
            tgt = k * 4 + _signed(text[k] & 0x3ffffff, 26) * 4
            if not fn_start <= tgt < fn_end: continue
            k = tgt // 4
        if (k + 7) * 4 > fn_end: continue
        g_addr = adrp_add_target(img, k * 4)
        if g_addr is None: continue
        f = text[k] & 31
        if f in (31, m): continue
        if text[k + 2] != (0xf9400000 | (f << 5) | f): continue           # ldr xF, [xF]
        if text[k + 3] != (0xb9400c00 | (f << 5) | f): continue           # ldr wF, [xF, #0xc] (current_frame)
        w_cmp = text[k + 4]
        if w_cmp != (0x6b00001f | (f << 16) | (m << 5)): continue         # cmp wM, wF
        w_next, w_after = text[k + 5], text[k + 6]
        targets = Function(module, fn_start, []).branch_targets()
        if w_next & 0xff00001f == 0x54000002 and w_after == 0x52800020:   # b.hs wait_bb; mov w0, #1
            wait_bb = (k + 5) * 4 + _signed((w_next >> 5) & 0x7ffff, 19) * 4
            if not fn_start <= wait_bb < fn_end: continue
            if text[wait_bb // 4] not in (0x2a1f03e0, 0x52800000): continue   # mov w0, wzr
            if (k + 5) * 4 in targets: continue
            mc_hits.append((fn_start, g_addr, ((k + 4) * 4 - fn_start, wait_bb - fn_start, m, f, int(w_cmp), int(w_next))))
        elif w_next == 0x1a9f27e0 and w_after == 0xd65f03c0:              # cset w0, lo; ret
            if (k + 5) * 4 in targets or (k + 6) * 4 in targets: continue
            mu_hits.append((fn_start, g_addr, ((k + 4) * 4 - fn_start, m, f, int(w_cmp), int(w_next))))

    if len(mc_hits) != 1:
        raise MatchError(f'{len(mc_hits)} ModelComponent::tryFinalize sites in main (need one)')
    if len(mu_hits) != 1:
        raise MatchError(f'{len(mu_hits)} ModelUnit::isRenderFinished sites in main (need one)')
    (mc_start, mc_global, mc_info), = mc_hits
    (mu_start, mu_global, mu_info), = mu_hits
    if mc_global != mu_global:
        raise MatchError(f'gsys frame counter global mismatch ({mc_global:#x} vs {mu_global:#x})')

    # Locate GameModelController::tryFinalize via its unique Camera/Compendium picker guard:
    #   ldr xA,[xG,#8]; cbz xA,skip; ldr xA,[xA]; tst xA,#1; ldr xB,[xS,#0x18]; csel xA,xA,xzr,eq; cmp xB,xA; b.ne skip; mov w0,wzr; strb wzr,[xG]
    gmc_hits, pos = [], 0
    while True:
        at = img.find(b'\x9f\x9a', pos, te)   # upper halfword of `csel xA, xA, xzr, eq` (0x9a9f0000)
        if at < 0: break
        pos = at + 1
        if at < 2 or (at - 2) % 4 != 0: continue
        i = (at - 2) // 4
        if i < 5 or i + 5 >= len(text): continue
        w_csel = text[i]
        a = w_csel & 31
        if a == 31 or w_csel != (0x9a9f0000 | (a << 5) | a): continue     # csel xA, xA, xzr, eq
        if text[i - 2] != (0xf240001f | (a << 5)): continue               # tst xA, #1
        if text[i - 3] != (0xf9400000 | (a << 5) | a): continue           # ldr xA, [xA]
        w_cbz, w_ldptr, w_ldact = text[i - 4], text[i - 5], text[i - 1]
        if w_cbz & 0xff00001f != (0xb4000000 | a): continue               # cbz xA, skip
        if w_ldptr & 0xfffffc1f != (0xf9400400 | a): continue             # ldr xA, [xG, #8]
        g = (w_ldptr >> 5) & 31
        if g in (31, a): continue
        if w_ldact & 0xfffffc00 != 0xf9400c00: continue                   # ldr xB, [xS, #0x18]
        s, b = (w_ldact >> 5) & 31, w_ldact & 31
        if s in (11, 12, 30, 31) or b in (31, a): continue
        w_cmp, w_bne = text[i + 1], text[i + 2]
        if w_cmp not in (0xeb00001f | (a << 16) | (b << 5), 0xeb00001f | (b << 16) | (a << 5)): continue
        if w_bne & 0xff00001f != 0x54000001: continue                     # b.ne skip
        skip_cbz = (i - 4) * 4 + _signed((w_cbz >> 5) & 0x7ffff, 19) * 4
        skip_bne = (i + 2) * 4 + _signed((w_bne >> 5) & 0x7ffff, 19) * 4
        if skip_cbz != skip_bne: continue
        if text[i + 3] not in (0x2a1f03e0, 0x52800000): continue          # mov w0, wzr
        if text[i + 4] != (0x3900001f | (g << 5)): continue               # strb wzr, [xG]
        bounds = fn_of(i * 4)
        if bounds is None: continue
        gmc_start, gmc_end = bounds
        if not gmc_start + 20 <= skip_bne < gmc_end - 4: continue
        si = skip_bne // 4
        w_site = text[si]
        if w_site & 0xffffffe0 != (0xf9400c00 | (s << 5)): continue       # ldr xD, [xS, #0x18]
        d = w_site & 31
        if d in (31, s): continue
        # Verify the Camera/Compendium dispatch right before skip_bne to extract SceneMgr reg and SceneRenderer offset:
        #   ldr xG, [xMgr]; ldr xG, [xG, #ren_off]; cbz xG, skip_bne; ldr xG, [xG, #cam_off]; cbnz xG, cam_guard
        w_m, w_ren, w_cz, w_cam, w_cnz = text[si - 5], text[si - 4], text[si - 3], text[si - 2], text[si - 1]
        if w_m & 0xfffffc00 != 0xf9400000 or (w_m & 31) != g: continue
        mgr_reg = (w_m >> 5) & 31
        if mgr_reg in (11, 12, 30, 31, s): continue
        if w_ren & 0xffc003ff != (0xf9400000 | (g << 5) | g): continue
        ren_off = ((w_ren >> 10) & 0xfff) << 3
        if ren_off == 0: continue
        if w_cz & 0xff00001f != (0xb4000000 | g): continue
        if (si - 3) * 4 + _signed((w_cz >> 5) & 0x7ffff, 19) * 4 != skip_bne: continue
        if w_cam & 0xffc003ff != (0xf9400000 | (g << 5) | g): continue
        if w_cnz & 0xff00001f != (0xb5000000 | g): continue
        guard_tgt = (si - 1) * 4 + _signed((w_cnz >> 5) & 0x7ffff, 19) * 4
        if not (i - 7) * 4 <= guard_tgt <= (i - 5) * 4: continue
        # Locate the SceneMgr global/GOT address loaded into mgr_reg earlier in GameModelController::tryFinalize so the shared scrub helper can address SceneMgr from any caller.
        mgr_addr = mgr_is_got = None
        for k in range(si - 6, gmc_start // 4 - 1, -1):
            wk = text[k]
            if wk & 0x9f00001f != (0x90000000 | mgr_reg): continue        # adrp xMgr, page
            imm = (((wk >> 5) & 0x7ffff) << 2) | ((wk >> 29) & 3)
            page = ((k * 4) & ~0xfff) + (_signed(imm, 21) << 12)
            for j in range(k + 1, min(si - 5, k + 4)):
                wj = text[j]
                if wj & 0xffc003ff == (0xf9400000 | (mgr_reg << 5) | mgr_reg):   # ldr xMgr, [xMgr, #got_off]
                    mgr_addr, mgr_is_got = page + (((wj >> 10) & 0xfff) << 3), True
                    break
                if wj & 0xff8003ff == (0x91000000 | (mgr_reg << 5) | mgr_reg):   # add xMgr, xMgr, #imm
                    off = (wj >> 10) & 0xfff
                    if wj & (1 << 22): off <<= 12
                    mgr_addr, mgr_is_got = page + off, False
                    break
            if mgr_addr is not None: break
        if mgr_addr is None: continue
        gmc_hits.append((gmc_start, gmc_end, (skip_bne - gmc_start, s, d, mgr_addr, mgr_is_got, ren_off, int(w_site))))

    if len(gmc_hits) != 1:
        raise MatchError(f'{len(gmc_hits)} GameModelController::tryFinalize sites in main (need one)')
    (gmc_start, gmc_end, gmc_raw), = gmc_hits

    # Locate InstancedModel::isRenderFinished (GameModelController bit-8 direct callee) checking last_drawn_frame < current_frame against mc_global.
    im_hits = []
    seen_callees = set()
    for ci in range(gmc_start // 4, gmc_end // 4):
        w = text[ci]
        if w & 0xfc000000 != 0x94000000: continue
        callee = ci * 4 + _signed(w & 0x3ffffff, 26) * 4
        if callee in seen_callees or callee not in module.functions: continue
        seen_callees.add(callee)
        ce = module.functions[callee]
        c_targets = None
        for k in range(callee // 4, ce // 4 - 5):
            dec = _adrp_global_target(img, text, k, ce // 4)
            if dec is None: continue
            f, g_addr, nxt = dec
            if g_addr != mc_global or nxt + 3 >= ce // 4: continue
            if text[nxt] != (0xf9400000 | (f << 5) | f): continue         # ldr xF, [xF]
            if text[nxt + 1] != (0xb9400c00 | (f << 5) | f): continue     # ldr wF, [xF, #0xc]
            w_cmp, w_cset = text[nxt + 2], text[nxt + 3]
            if w_cmp & 0xfffffc1f != (0x6b00001f | (f << 16)): continue   # cmp wM, wF
            m = (w_cmp >> 5) & 31
            if m in (31, f): continue
            if w_cset & 0xffffffe0 != 0x1a9f27e0: continue                # cset wR, lo
            r = w_cset & 31
            if r == 31: continue
            if c_targets is None: c_targets = Function(module, callee, []).branch_targets()
            if (nxt + 3) * 4 in c_targets: continue
            im_hits.append((callee, ((nxt + 2) * 4 - callee, m, f, r, int(w_cmp), int(w_cset))))
    if len(im_hits) != 1:
        raise MatchError(f'{len(im_hits)} InstancedModel::isRenderFinished sites called from GameModelController::tryFinalize (need one)')
    (im_start, im_info), = im_hits

    # Locate ScreenPicker::read's unique pointer-callback dispatch:
    #   ldr xA, [xC]; mov x0, xC; ldr x1, [xS, #0x10]; ldr xA, [xA, #0x18]; blr xA; ldrb wB, [xC, #8]; b ...
    spr_hits = []
    for i in range(2, len(text) - 5):
        w2 = text[i]
        if w2 & 0xfffffc1f != 0xf9400801: continue                        # ldr x1, [xS, #0x10]
        s = (w2 >> 5) & 31
        if s in (0, 1, 31): continue
        w0, w1, w3, w4, w5, w6 = text[i - 2], text[i - 1], text[i + 1], text[i + 2], text[i + 3], text[i + 4]
        if w1 & 0xffe0ffff != 0xaa0003e0: continue                        # mov x0, xC
        c = (w1 >> 16) & 31
        if c in (0, 1, 31, s): continue
        if w0 & 0xffffffe0 != (0xf9400000 | (c << 5)): continue           # ldr xA, [xC]
        a = w0 & 31
        if a in (0, 1, 31, c, s): continue
        if w3 != (0xf9400c00 | (a << 5) | a): continue                    # ldr xA, [xA, #0x18]
        if w4 != (0xd63f0000 | (a << 5)): continue                        # blr xA
        if w5 & 0xffffffe0 != (0x39402000 | (c << 5)): continue           # ldrb wB, [xC, #8]
        if w6 & 0xfc000000 != 0x14000000: continue                        # b ...
        bounds = fn_of(i * 4)
        if bounds is None: continue
        spr_hits.append((bounds[0], (i * 4 - bounds[0], s, int(w2)), i - 2, c))
    if len(spr_hits) != 1:
        raise MatchError(f'{len(spr_hits)} ScreenPicker::read pointer-callback sites in main (need one)')
    (spr_start, spr_info, spr_cb_i, spr_c), = spr_hits
    spr_end = module.functions[spr_start]
    spr_layout = _verify_screen_picker_read(module, spr_start, spr_end, spr_cb_i, spr_info[1], spr_c)
    spr_view_stride, spr_vcnt_off, spr_views_off, rbbuf_off, ub_off, stride_off, align_vt_off, tbl_off, field0_off, ptr_off = spr_layout

    # Locate ScreenPicker::registerCallback's `mov wR, #2; strb wR, [xC, #0x37]` (cb->skip_frames) right after storing slot[0] ([xC, #0x35]) and slot[1] ([xC, #0x36]) modulo [x0, #slot_cap_off].
    reg_hits = []
    for i in range(16, len(text) - 1):
        w = text[i]
        if w & 0xffffffe0 != 0x52800040: continue                          # mov wR, #2
        r = w & 31
        if r == 31: continue
        w1 = text[i + 1]
        if w1 & 0xfffffc1f != (0x3900dc00 | r): continue                   # strb wR, [xC, #0x37]
        c = (w1 >> 5) & 31
        if c == 31: continue
        bounds = fn_of(i * 4)
        if bounds is None: continue
        fn_start, fn_end = bounds
        win_lo = max(fn_start // 4, i - 18)
        win = text[win_lo:i]
        has_s0 = any(u & 0xffffffe0 == (0x3900d400 | (c << 5)) for u in win)    # strb w?, [xC, #0x35]
        s1_pos = [k for k, u in enumerate(win) if u & 0xffffffe0 == (0x3900d800 | (c << 5))]
        if not (has_s0 and s1_pos): continue
        # Verify slot[1] comes from `ldr wCap, [xSp, #slot_cap_off]; udiv wQ, wN, wCap; msub wS1, wQ, wCap, wN; strb wS1, [xC, #0x36]`.
        reg_words, reg_written = _fn_written_regs(module, fn_start, fn_end)
        sp_at = _entry_x0_regs(reg_words, reg_written)
        reg_targets = Function(module, fn_start, []).branch_targets()
        s1_idx = win_lo - fn_start // 4 + s1_pos[-1]
        s1_reg = reg_words[s1_idx] & 31
        slot_cap_off = None
        if s1_reg != 31:
            for mi in range(s1_idx - 1, max(-1, s1_idx - 6), -1):
                wm = reg_words[mi]
                if wm & 0xffe08000 != 0x1b008000 or (wm & 31) != s1_reg: continue   # msub wS1, wQ, wCap, wN
                if any(s1_reg in reg_written[k] or _is_branch_or_call(reg_words[k]) for k in range(mi + 1, s1_idx)): continue
                q_reg, cap_reg, n_reg = (wm >> 5) & 31, (wm >> 16) & 31, (wm >> 10) & 31
                if cap_reg == 31: continue
                for ui in range(mi - 1, max(-1, mi - 4), -1):
                    wu = reg_words[ui]
                    if wu & 0xffe0fc00 != 0x1ac00800: continue                      # udiv wQ, wN, wCap
                    if (wu & 31) != q_reg or ((wu >> 5) & 31) != n_reg or ((wu >> 16) & 31) != cap_reg: continue
                    if any(reg_written[k] & {q_reg, cap_reg, n_reg} or _is_branch_or_call(reg_words[k]) for k in range(ui + 1, mi)): continue
                    for ci in range(ui - 1, max(-1, ui - 6), -1):
                        if _is_branch_or_call(reg_words[ci]): break
                        dc = _dec_ldr_w_imm(reg_words[ci])
                        if dc is not None and dc[0] == cap_reg and dc[1] in sp_at[ci] and 0 < dc[2] < 0x1000:
                            if not any(fn_start + k * 4 in reg_targets for k in range(ci + 1, s1_idx + 1)):
                                slot_cap_off = dc[2]
                            break
                        if cap_reg in reg_written[ci]: break
                    if slot_cap_off is not None: break
                if slot_cap_off is not None: break
        if slot_cap_off is None: continue
        reg_hits.append((fn_start, (i * 4 - fn_start, r, int(w)), slot_cap_off))
    if len(reg_hits) != 1:
        raise MatchError(f'{len(reg_hits)} ScreenPicker::registerCallback skip_frames sites in main (need one)')
    (reg_start, reg_info, slot_cap_off), = reg_hits

    # Locate PreActorModelHandle::freeWrapper's `mov x0, xW; bl free; str xzr, [xH, #8]` right after destroying wrapper->0x30 and wrapper->8.
    fw_hits = []
    for i in range(10, len(text)):
        w = text[i]
        if w & 0xfffffc1f != 0xf900041f: continue                          # str xzr, [xH, #8]
        h = (w >> 5) & 31
        if h == 31: continue
        if text[i - 1] & 0xfc000000 != 0x94000000: continue                # bl free
        w_mov = text[i - 2]
        if w_mov & 0xffe0ffff != 0xaa0003e0: continue                      # mov x0, xW
        wr = (w_mov >> 16) & 31
        if wr in (0, 30, 31, h): continue
        if text[i - 3] & 0xfc000000 != 0x94000000: continue                # bl dtor_8
        if text[i - 4] != (0x91002000 | (wr << 5)): continue               # add x0, xW, #8
        if text[i - 5] & 0xfc000000 != 0x94000000: continue                # bl dtor_30
        if text[i - 6] != 0xaa1f03e1: continue                             # mov x1, xzr
        if text[i - 7] != (0x9100c000 | (wr << 5)): continue               # add x0, xW, #0x30
        if not any(text[k] == (0xf9400400 | (h << 5) | wr) for k in range(i - 10, i - 7)): continue   # ldr xW, [xH, #8]
        bounds = fn_of(i * 4)
        if bounds is None: continue
        fn_start, _ = bounds
        if (i - 2) * 4 in Function(module, fn_start, []).branch_targets(): continue
        fw_hits.append((fn_start, ((i - 2) * 4 - fn_start, wr, int(w_mov))))
    if len(fw_hits) != 1:
        raise MatchError(f'{len(fw_hits)} PreActorModelHandle::freeWrapper sites in main (need one)')
    (fw_start, fw_info), = fw_hits

    # Locate ScreenPicker::update (unique direct caller of ScreenPicker::read) to verify ScreenPicker layout and extract LockMutex / UnlockMutex and ScreenPickerMgr offset.
    spu_callers = []
    for i, w in enumerate(text):
        if w & 0xfc000000 != 0x94000000: continue
        if i * 4 + _signed(w & 0x3ffffff, 26) * 4 != spr_start: continue
        bounds = fn_of(i * 4)
        if bounds is not None and bounds[0] not in [b[0] for b in spu_callers]:
            spu_callers.append(bounds)
    if len(spu_callers) != 1:
        raise MatchError(f'{len(spu_callers)} ScreenPicker::update callers of ScreenPicker::read (need one)')
    (spu_start, spu_end), = spu_callers
    lock_fn, unlock_fn, mutex_off, spu_view_stride, spu_vcnt_off, spu_views_off, list_off, head_off, noff_off = _verify_screen_picker_update(module, spu_start, spu_end)
    if (spr_view_stride, spr_vcnt_off, spr_views_off) != (spu_view_stride, spu_vcnt_off, spu_views_off):
        raise MatchError(f'ScreenPicker::read/update view layout mismatch ({spr_view_stride:#x}/{spr_vcnt_off:#x}/{spr_views_off:#x} vs {spu_view_stride:#x}/{spu_vcnt_off:#x}/{spu_views_off:#x})')
    if len({spr_vcnt_off, spr_views_off, slot_cap_off, mutex_off}) != 4:
        raise MatchError(f'ScreenPicker field offset collision ({spr_vcnt_off:#x}, {spr_views_off:#x}, {slot_cap_off:#x}, {mutex_off:#x})')
    if len({ub_off, ub_off + tbl_off, rbbuf_off, stride_off, list_off, head_off, noff_off}) != 7:
        raise MatchError('ScreenPicker::View field offset collision')

    # Find ScreenPickerMgr::update (caller of ScreenPicker::update passing [x0, #8] for picker #0) and its caller loading [SceneRenderer, #spm_off].
    spm_updaters = set()
    for i, w in enumerate(text):
        if w & 0xfc000000 != 0x94000000: continue
        if i * 4 + _signed(w & 0x3ffffff, 26) * 4 != spu_start: continue
        if i >= 2 and any(u & 0xfffffc1f == 0xf9400400 for u in text[i - 2:i]):   # ldr x0, [x?, #8]
            bounds = fn_of(i * 4)
            if bounds is not None: spm_updaters.add(bounds[0])
    if len(spm_updaters) != 1:
        raise MatchError(f'{len(spm_updaters)} ScreenPickerMgr::update callers of ScreenPicker::update (need one)')
    spm_upd, = spm_updaters
    spm_offs = set()
    for i, w in enumerate(text):
        if w & 0xfc000000 != 0x94000000: continue
        if i * 4 + _signed(w & 0x3ffffff, 26) * 4 != spm_upd: continue
        for u in text[max(0, i - 3):i]:
            if u & 0xffc0001f == 0xf9400000:                              # ldr x0, [xR, #spm_off]
                off = ((u >> 10) & 0xfff) << 3
                if off > 0: spm_offs.add(off)
    if len(spm_offs) != 1:
        raise MatchError(f'{len(spm_offs)} ScreenPickerMgr offsets on SceneRenderer (need one)')
    spm_off, = spm_offs

    gmc_info = gmc_raw + (spm_off, lock_fn, unlock_fn)
    layout = (spr_view_stride, mutex_off, spr_vcnt_off, spr_views_off, list_off, head_off, noff_off,
              slot_cap_off, rbbuf_off, ub_off, stride_off, align_vt_off, tbl_off, field0_off, ptr_off)
    found = {'mc': mc_info, 'mu': mu_info, 'im': im_info, 'spr': spr_info, 'reg': reg_info, 'gmc': gmc_info, 'fw': fw_info, 'layout': layout}
    others = {
        'model unit render finished': mu_start,
        'instanced model render finished': im_start,
        'screen picker read': spr_start,
        'screen picker register callback': reg_start,
        'game model controller try finalize': gmc_start,
        'pre actor model free wrapper': fw_start,
    }
    return mc_start, found, others


def stub_screen_pick_finalization(ctx):
    """Hold model finalization 3 extra frames, consume-once ScreenPicker::read, bump skip_frames 2->3, and scrub ScreenPicker #0 callbacks and readback_buf on GameModelController and PreActorModelWrapper teardown."""
    here, emit, st_site, st_put = ctx.here, ctx.emit, ctx.site, ctx.put
    mc_off, wait_off, mc_m, mc_f, mc_cmp_w, mc_bhs_w = ctx.found['mc']
    mu_off, mu_m, mu_f, mu_cmp_w, mu_cset_w = ctx.found['mu']
    im_off, im_m, im_f, im_r, im_cmp_w, im_cset_w = ctx.found['im']
    spr_off, spr_s, spr_site_w = ctx.found['spr']
    reg_off, reg_r, reg_site_w = ctx.found['reg']
    gmc_off, gmc_s, gmc_d, mgr_addr, mgr_is_got, ren_off, gmc_site_w, spm_off, lock_fn, unlock_fn = ctx.found['gmc']
    fw_off, fw_w, fw_site_w = ctx.found['fw']
    (view_stride, mutex_off, vcnt_off, views_off, list_off, head_off, noff_off,
     slot_cap_off, rbbuf_off, ub_off, stride_off, align_vt_off, tbl_off, field0_off, ptr_off) = ctx.found['layout']

    # 1. ModelComponent::tryFinalize: require max_drawn_frame + 3 < current_frame when max_drawn_frame != 0.
    mc_at, mc_wait, mc_allow = ctx.base + mc_off, ctx.base + wait_off, ctx.base + mc_off + 8
    st_site(mc_at, struct.pack('<II', mc_cmp_w, mc_bhs_w).hex())
    start = here()
    for w in (0x34000060 | mc_m,                                # cbz wM, +12 (never drawn: compare 0 vs wF)
              0x31000c00 | (mc_m << 5) | mc_m,                  # adds wM, wM, #3
              0x54000062,                                       # b.hs +12 (carry / overflow -> wait)
              0x6b00001f | (mc_f << 16) | (mc_m << 5),          # cmp wM, wF
              0x54000043):                                      # b.lo +8 (< current_frame -> allow)
        emit(w)
    emit(B(here(), mc_wait))
    emit(B(here(), mc_allow))
    st_put(mc_at, [B(mc_at, start), NOP], 'wait 3 extra frames for ScreenPicker readback before freeing model/actor')

    # 2. ModelUnit::isRenderFinished: same 3-frame margin for CrowdModel / ReplaceModel / SpecialFigure / Terrain.
    mu_base = ctx.others['model unit render finished']
    mu_at = mu_base + mu_off
    st_site(mu_at, struct.pack('<II', mu_cmp_w, mu_cset_w).hex())
    start = here()
    for w in (0x340000a0 | mu_m,                                # cbz wM, +20 (never drawn: compare 0 vs wF)
              0x31000c00 | (mu_m << 5) | mu_m,                  # adds wM, wM, #3
              0x54000063,                                       # b.lo +12 (no carry -> compare)
              0x2a1f03e0,                                       # mov w0, wzr
              0xd65f03c0,                                       # ret
              0x6b00001f | (mu_f << 16) | (mu_m << 5),          # cmp wM, wF
              0x1a9f27e0,                                       # cset w0, lo
              0xd65f03c0):                                      # ret
        emit(w)
    st_put(mu_at, [B(mu_at, start), NOP], 'wait 3 extra frames for ScreenPicker readback in ModelUnit::isRenderFinished')

    # 3. InstancedModel::isRenderFinished (GameModelController bit-8 path): same 3-frame margin.
    im_base = ctx.others['instanced model render finished']
    im_at = im_base + im_off
    st_site(im_at, struct.pack('<II', im_cmp_w, im_cset_w).hex())
    start = here()
    for w in (0x340000a0 | im_m,                                # cbz wM, +20
              0x31000c00 | (im_m << 5) | im_m,                  # adds wM, wM, #3
              0x54000063,                                       # b.lo +12
              0x2a1f03e0 | im_r):                               # mov wR, wzr
        emit(w)
    emit(B(here(), im_at + 8))
    emit(0x6b00001f | (im_f << 16) | (im_m << 5))               # cmp wM, wF
    emit(0x1a9f27e0 | im_r)                                     # cset wR, lo
    emit(B(here(), im_at + 8))
    st_put(im_at, [B(im_at, start), NOP], 'wait 3 extra frames for ScreenPicker readback in InstancedModel::isRenderFinished')

    # 4. ScreenPicker::read: zero [slot+0x10] right after loading ptr so skipped Analyze passes or late GPU writes never replay a stale pointer.
    spr_base = ctx.others['screen picker read']
    spr_at = spr_base + spr_off
    st_site(spr_at, struct.pack('<I', spr_site_w).hex())
    start = here()
    emit(LDRX(1, spr_s, 2))                                     # ldr x1, [xS, #0x10] (original)
    emit(STRX(31, spr_s, 2))                                    # str xzr, [xS, #0x10] (consume once)
    emit(B(here(), spr_at + 4))
    st_put(spr_at, [B(spr_at, start)], 'zero ScreenPicker readback pointer slot after reading so stale pointers cannot replay')

    # 5. ScreenPicker::registerCallback: initialize cb->skip_frames to 3 (not 2) so update(F1) does not read the unwritten circular-ring slot[p] before draw(F1) writes it.
    reg_base = ctx.others['screen picker register callback']
    reg_at = reg_base + reg_off
    st_site(reg_at, struct.pack('<I', reg_site_w).hex())
    st_put(reg_at, [0x52800060 | reg_r], 'initialize ScreenPicker callback skip_frames to 3 so unwritten ping-pong slot is not read on frame F1')

    # Shared AAPCS64 helper scrub_sp0(x0 = P): zero *P and, under ScreenPicker #0's mutex, clear any active callback holding P and any readback_buf slot holding P.
    scrub_sp0 = here()
    ops = [
        ('cbz64', 0, 'ret_early'),                              # cbz x0, ret_early
        STRX(31, 0, 0),                                         # str xzr, [x0] (*P = 0)
        ('adrp', 12, mgr_addr),                                 # adrp x12, page(mgr_addr)
        (LDRX(12, 12, (mgr_addr & 0xfff) // 8) if mgr_is_got else ADDI(12, 12, mgr_addr & 0xfff)),
        ('cbz64', 12, 'ret_early'),
        LDRX(12, 12, 0),                                        # ldr x12, [x12] (SceneMgr)
        ('cbz64', 12, 'ret_early'),
        LDRX(12, 12, ren_off // 8),                             # ldr x12, [x12, #ren_off] (SceneRenderer)
        ('cbz64', 12, 'ret_early'),
        LDRX(12, 12, spm_off // 8),                             # ldr x12, [x12, #spm_off] (ScreenPickerMgr)
        ('cbz64', 12, 'ret_early'),
        LDRX(12, 12, 1),                                        # ldr x12, [x12, #8] (ScreenPicker #0)
        ('cbz64', 12, 'ret_early'),
        STP_PRE(27, 30, 31, -80),
        STP(19, 20, 31, 16),
        STP(21, 22, 31, 32),
        STP(23, 24, 31, 48),
        STP(25, 26, 31, 64),
        MOVX(20, 0),                                            # x20 = P
        MOVX(21, 12),                                           # x21 = ScreenPicker #0
        ADDI(0, 21, mutex_off),                                 # &sp->mutex
        ('bl', lock_fn),
        0xb9400000 | ((vcnt_off // 4) << 10) | (21 << 5) | 27,  # ldr w27, [x21, #vcnt_off] (view_count)
        0x7100001f | (27 << 5),                                 # cmp w27, #0
        ('bcond', 0xd, 'unlock'),                               # b.le unlock
        LDRX(26, 21, views_off // 8),                           # ldr x26, [x21, #views_off] (views array)
        ('cbz64', 26, 'unlock'),
        ('label', 'view_loop'),
        # Scrub active ScreenPickCallbacks in view->list:
        ADDI(22, 26, list_off),                                 # sentinel = &view->list
        LDRX(23, 26, head_off // 8),                            # node = view->list.head
        ('cbz64', 23, 'scrub_rb'),
        CMPR(23, 22),
        ('bcond', 0x0, 'scrub_rb'),                             # b.eq scrub_rb
        0xb9800000 | ((noff_off // 4) << 10) | (26 << 5) | 24,  # ldrsw x24, [x26, #noff_off] (node_off)
        ('label', 'cb_loop'),
        0xcb000000 | (24 << 16) | (23 << 5) | 25,               # sub x25, x23, x24 (cb = node - node_off)
        LDRX(23, 23, 1),                                        # next = node->next
        0x39402000 | (25 << 5) | 8,                             # ldrb w8, [x25, #8] (cb->flags)
        ('tbz', 8, 1, 'next_cb'),                               # tbz w8, #1, next_cb
        MOVX(0, 25),
        LDRX(8, 25, 0),
        LDRX(8, 8, 2),                                          # cb->getPtr() (vtable + 0x10)
        BLR(8),
        CMPR(0, 20),                                            # getPtr() == P?
        ('bcond', 0x1, 'next_cb'),                              # b.ne next_cb
        MOVX(0, 25),
        MOVX(1, 31),                                            # NULL
        LDRX(8, 25, 0),
        LDRX(8, 8, 3),                                          # cb->setPtr(NULL) (vtable + 0x18)
        BLR(8),
        ('label', 'next_cb'),
        ('cbz64', 23, 'scrub_rb'),
        CMPR(23, 22),
        ('bcond', 0x1, 'cb_loop'),                              # b.ne cb_loop
        # Scrub all readback_buf[0..slot_count-1] slots in this view using the verified ub vtable getAlign() and member-table chain:
        ('label', 'scrub_rb'),
        0xb9400000 | ((slot_cap_off // 4) << 10) | (21 << 5) | 22,  # ldr w22, [x21, #slot_cap_off] (slot_count)
        0x7100001f | (22 << 5),                                 # cmp w22, #0
        ('bcond', 0xd, 'next_view'),                            # b.le next_view
        LDRX(23, 26, rbbuf_off // 8),                           # ldr x23, [x26, #rbbuf_off] (view->readback_buf)
        ('cbz64', 23, 'next_view'),
        0xb9400000 | ((stride_off // 4) << 10) | (26 << 5) | 24,  # ldr w24, [x26, #stride_off] (stride)
        ADDI(25, 26, ub_off),                                   # x25 = &view->ub
        LDRX(8, 25, 0),                                         # ub->vtable
        ('cbz64', 8, 'next_view'),
        LDRX(8, 8, align_vt_off // 8),                          # ub->vtable[+align_vt_off] (getAlign)
        ('cbz64', 8, 'next_view'),
        MOVX(0, 25),                                            # this = &view->ub
        BLR(8),                                                 # w0 = align
        ('cbz32', 0, 'next_view'),
        0x0b000000 | (0 << 16) | (24 << 5) | 10,                # add w10, w24, w0
        0x51000400 | (10 << 5) | 10,                            # sub w10, w10, #1
        0x4b0003e0 | (0 << 16) | 11,                            # neg w11, w0
        0x0a000000 | (11 << 16) | (10 << 5) | 10,               # and w10, w10, w11 (aligned_stride, zero-extended in x10)
        ('cbz32', 10, 'next_view'),
        LDRX(11, 25, tbl_off // 8),                             # ldr x11, [x25, #tbl_off] (member offset table)
        ('cbz64', 11, 'next_view'),
        LDRX(11, 11, 0),
        ('cbz64', 11, 'next_view'),
        0xb9400000 | ((field0_off // 4) << 10) | (11 << 5) | 11,  # ldr w11, [x11, #field0_off] (field0 offset)
        0x8b000000 | (11 << 16) | (23 << 5) | 23,               # add x23, x23, x11
        ('label', 'rb_loop'),
        LDRX(12, 23, ptr_off // 8),                             # ldr x12, [x23, #ptr_off] (slot->ptr)
        CMPR(12, 20),                                           # == P?
        ('bcond', 0x1, 'rb_next'),                              # b.ne rb_next
        STRX(31, 23, ptr_off // 8),                             # str xzr, [x23, #ptr_off]
        ('label', 'rb_next'),
        0x8b000000 | (10 << 16) | (23 << 5) | 23,               # add x23, x23, x10
        0x71000400 | (22 << 5) | 22,                            # subs w22, w22, #1
        ('bcond', 0x1, 'rb_loop'),                              # b.ne rb_loop
        ('label', 'next_view'),
        ADDI(26, 26, view_stride),                              # view += view_stride
        0x71000400 | (27 << 5) | 27,                            # subs w27, w27, #1
        ('bcond', 0x1, 'view_loop'),                            # b.ne view_loop
        ('label', 'unlock'),
        ADDI(0, 21, mutex_off),
        ('bl', unlock_fn),
        LDP(25, 26, 31, 64),
        LDP(23, 24, 31, 48),
        LDP(21, 22, 31, 32),
        LDP(19, 20, 31, 16),
        LDP_POST(27, 30, 31, 80),
        ('label', 'ret_early'),
        0xd65f03c0,                                             # ret
    ]
    labels, pc = {}, scrub_sp0
    for op in ops:
        if isinstance(op, tuple) and op[0] == 'label': labels[op[1]] = pc
        else: pc += 4
    for op in ops:
        if isinstance(op, tuple):
            kind = op[0]
            if kind == 'label': continue
            cur = here()
            if kind == 'cbz64':
                off = labels[op[2]] - cur; assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
                emit(0xb4000000 | (((off >> 2) & 0x7ffff) << 5) | op[1])
            elif kind == 'cbz32':
                off = labels[op[2]] - cur; assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
                emit(0x34000000 | (((off >> 2) & 0x7ffff) << 5) | op[1])
            elif kind == 'bcond':
                off = labels[op[2]] - cur; assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
                emit(0x54000000 | (((off >> 2) & 0x7ffff) << 5) | op[1])
            elif kind == 'tbz':
                off = labels[op[3]] - cur; assert -(1 << 15) <= off < (1 << 15) and off % 4 == 0
                emit(0x36000000 | ((op[2] & 0x1f) << 19) | (((off >> 2) & 0x3fff) << 5) | op[1])
            elif kind == 'adrp':
                emit(ADRP(op[1], cur, op[2]))
            elif kind == 'bl':
                emit(BL(cur, op[1]))
            elif kind == 'b':
                emit(B(cur, op[1]))
        else:
            emit(op)

    # 6. GameModelController::tryFinalize: scrub this->0x20 from ScreenPicker #0 callbacks and readback_buf.
    gmc_base = ctx.others['game model controller try finalize']
    gmc_at = gmc_base + gmc_off
    st_site(gmc_at, struct.pack('<I', gmc_site_w).hex())
    start = here()
    emit(LDRX(11, gmc_s, 4))                                    # ldr x11, [xS, #0x20]
    emit(0xb40000a0 | 11)                                       # cbz x11, +20 (skip call)
    emit(STP_PRE(gmc_s, 30, 31, -16))                           # stp xS, x30, [sp, #-16]!
    emit(MOVX(0, 11))                                           # mov x0, x11
    emit(BL(here(), scrub_sp0))                                 # bl scrub_sp0
    emit(LDP_POST(gmc_s, 30, 31, 16))                           # ldp xS, x30, [sp], #16
    emit(LDRX(gmc_d, gmc_s, 3))                                 # ldr xD, [xS, #0x18] (original)
    emit(B(here(), gmc_at + 4))
    st_put(gmc_at, [B(gmc_at, start)], 'clear *GameModelController->0x20 and scrub ScreenPicker #0 callbacks and readback_buf on tryFinalize')

    # 7. PreActorModelHandle::freeWrapper: scrub &wrapper->0x40 before freeing PreActorModelWrapper.
    fw_base = ctx.others['pre actor model free wrapper']
    fw_at = fw_base + fw_off
    st_site(fw_at, struct.pack('<I', fw_site_w).hex())
    start = here()
    emit(STP_PRE(fw_w, 30, 31, -16))                            # stp xW, x30, [sp, #-16]!
    emit(ADDI(0, fw_w, 0x40))                                   # add x0, xW, #0x40 (&wrapper->0x40)
    emit(BL(here(), scrub_sp0))                                 # bl scrub_sp0
    emit(LDP_POST(fw_w, 30, 31, 16))                            # ldp xW, x30, [sp], #16
    emit(MOVX(0, fw_w))                                         # mov x0, xW (original)
    emit(B(here(), fw_at + 4))
    st_put(fw_at, [B(fw_at, start)], 'clear wrapper->0x40 and scrub ScreenPicker #0 callbacks and readback_buf before freeing PreActorModelWrapper')


MATCH_STUBS = {'main': [
    {'name': 'screen-pick model finalization lifetime',
     'anchor': 'ModelComponent::tryFinalize max(last_drawn_frame) vs gsys frame counter',
     'others': _pick_others, 'locate': _locate_screen_pick_finalization, 'stub': stub_screen_pick_finalization,
     'reviewed': [
         {'mc': (0x84, 0x18c, 9, 8, 0x6b08013f, 0x54000822),
          'mu': (0x48, 8, 9, 0x6b09011f, 0x1a9f27e0),
          'im': (0xdc, 8, 9, 21, 0x6b09011f, 0x1a9f27f5),
          'spr': (0x1e8, 21, 0xf9400aa1),
          'reg': (0xe4, 8, 0x52800048),
          'gmc': (0x40, 0, 8, 0x395dc78, True, 0x128, 0xf9400c08, 0xb00, 0x2bb7a60, 0x2bb7a70),
          'fw': (0x40, 20, 0xaa1403e0),
          'layout': (0x158, 0x28, 0x8, 0x10, 0x120, 0x128, 0x134, 0x24, 0x98, 0x80, 0xc0, 0x28, 0x10, 0x4, 0x10)},   # 1.4.3
         {'mc': (0x8c, 0x194, 9, 8, 0x6b08013f, 0x54000822),
          'mu': (0x48, 8, 9, 0x6b09011f, 0x1a9f27e0),
          'im': (0xdc, 8, 9, 21, 0x6b09011f, 0x1a9f27f5),
          'spr': (0x1e8, 21, 0xf9400aa1),
          'reg': (0xe4, 8, 0x52800048),
          'gmc': (0x40, 0, 8, 0x3ac0c58, True, 0x128, 0xf9400c08, 0xb00, 0x2cce540, 0x2cce550),
          'fw': (0x40, 20, 0xaa1403e0),
          'layout': (0x158, 0x28, 0x8, 0x10, 0x120, 0x128, 0x134, 0x24, 0x98, 0x80, 0xc0, 0x28, 0x10, 0x4, 0x10)},   # 1.5.0
     ]},
]}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': '60 fps frame step and render scale', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the game's own 1.4.x timing object, anchored on the one caller of nn::oe::TryPopNotificationMessage (which calls the frame step directly) and locating all six functions "
            'and their registers structurally with full code checks, so updates that move code or reallocate registers (such as 1.4.2\'s D-pad fade using x25/s9 vs 1.4.3\'s x24/s10) match '
            'without per-build addresses or whole-function fingerprints; no engine sibling shares the code (BotW, SMO, MK8D, ACNH, Splatoon 2 / 3, Kirby, Mario Party, Ocarina, Smash, '
            'Metroid Dread, Origami King: no exact match, 2026-11-09)',
     'checked': '1.4.3 main: all six functions located uniquely and rewritten byte-identical to the former fingerprinted rule; 1.0.0 main (different interval-based timing object): '
                'fails closed cleanly with no state page; 1.4.2\'s nine sites and x25/s9 fade registers verified against PR #793 disassembly and synthetic image tests; '
                '1.5.0 main: all six functions, five of them at the addresses of FPSLocker\'s config, plus the inlined copy of the menu fade, every rewritten site emulated'},
    {'what': 'screen-pick model finalization lifetime', 'now': 'game', 'goal': 'game', 'purpose': 'race',
     'why': "fixes a guest use-after-free in TotK's Ultrahand/Recall ScreenPicker (issues #2155, #4232): ModelComponent::tryFinalize, ModelUnit::isRenderFinished and "
            'InstancedModel::isRenderFinished (GameModelController bit-8 path) only wait 1 frame while ScreenPicker reads GameModelController->0x20 back during frame F+2 render '
            '(consumed by BaseProcExecutor on frame F+3, and leaving the readback slot non-zero); ScreenPicker::registerCallback sets skip_frames=2 instead of 3 on unzeroed '
            'circular-ring slots so update(F1) reads the unwritten ping-pong slot; and neither GameModelController::tryFinalize nor PreActorModelHandle::freeWrapper scrubs '
            'ScreenPicker #0 callbacks and readback_buf[]; located structurally across all seven functions without fixed addresses or whole-function fingerprints; Ultrahand/Recall '
            'Analyze pick path is specific to TotK',
     'checked': '1.4.3 main: all seven functions (ModelComponent::tryFinalize, ModelUnit::isRenderFinished, InstancedModel::isRenderFinished, ScreenPicker::read, '
                'ScreenPicker::registerCallback, GameModelController::tryFinalize, PreActorModelHandle::freeWrapper) located uniquely and verified by full patch_nso.py rewrite, '
                "stub disassembly, and synthetic image tests; 1.5.0 main: the same seven, ModelComponent::tryFinalize's loop closed by b.eq out; b loop instead of b.ne loop, "
                'the other six at the same offsets in their functions and the same ScreenPicker layout, every rewritten site emulated'},
]
