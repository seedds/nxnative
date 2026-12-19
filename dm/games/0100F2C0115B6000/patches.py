# The Legend of Zelda: Tears of the Kingdom (0100F2C0115B6000): the rewriter's patches of this game's own builds. dm/tools/patch_nso.py loads every profile's patches.py and applies those of a module's NSO build ID;
# CUTS, OBS and FRAME_STEP as described there ("Registered patches"). Patches of Nintendo SDK module builds are in dm/tools/sdk_patches.py
import bisect
import struct
from nso_asm import ADRP, B, LDRX, NOP, STP_PRE, STRX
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
        fade_hits.append((s, (4 * i - s, base, dst)))
    if len(fade_hits) != 1:
        raise MatchError(f'{len(fade_hits)} D-pad menu fade sites in main (need one)')
    (fade_start, fade_info), = fade_hits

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
    # D-pad menu fade (w8 is overwritten right after the site; base and dst vary by build: x24/s10 on 1.4.3, x25/s9 on 1.4.2)
    fade_off, fade_base, fade_dst = f['fade']
    fmadd = 0x1f080400 | fade_dst
    fs_site(fade + fade_off, '0820201e' + struct.pack('<I', fmadd).hex())
    start = here(); emit(ADRP(8, here(), FS_STATE_OFF))
    for w in (0xb9400108, 0x340001a8,                  # ldr w8,[x8]; cbz w8,off (+52)
              0x1e202028, 0x54000101,                  # fcmp s1,#0.0; b.ne go
              0x785fa008 | fade_base << 5, 0x7100151f, 0x540000a1,   # ldurh w8,[x<base>,#-6]; cmp w8,#5; b.ne go
              0x785f8008 | fade_base << 5, 0x7100151f, 0x54000041,   # ldurh w8,[x<base>,#-8]; cmp w8,#5; b.ne go
              0x1e2e1008,                              # fmov s8,#1.0
              fmadd, 0x1e202008, 0x14000003,           # go: fmadd s<dst>,s0,s8,s1; fcmp s0,#0.0; b end
              0x1e202008, fmadd):                      # off: the original fcmp s0,#0.0; fmadd s<dst>,s0,s8,s1
        emit(w)
    emit(B(here(), fade + fade_off + 8))
    fs_put(fade + fade_off, [B(fade + fade_off, start), NOP], 'D-pad menu fade starts at full rate under fractional steps (FPSLocker)')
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
# dead registers in each build's code: survives updates that move code or change register allocation (1.4.3 checked byte-identical; 1.4.2's x25/s9 menu fade variant covered).
MATCH_FRAME_STEP = {'main': [
    {'name': '60 fps frame step and render scale', 'calls': _anchor, 'others': _others, 'find': find_frame_step, 'stub': stub,
     'reviewed': [
         {'step': (0x18, 0x110), 'read1': (0x34, 0x4c, 19), 'read2': (0x4c, 0x58, 22), 'fade': (0x130, 24, 10), 'swap': (0x1a4, 0x3940a261), 'view': (0x9c, 0x15c)},   # 1.4.3
         {'step': (0x18, 0x110), 'read1': (0x34, 0x4c, 19), 'read2': (0x4c, 0x58, 22), 'fade': (0x130, 25, 9), 'swap': (0x1a4, 0x3940a261), 'view': (0x9c, 0x15c)},    # 1.4.2 fade registers (x25/s9)
     ]},
]}


# Ultrahand / Recall screen-pick use-after-free (issues #2155, #4232):
# Model(Analyze/Opa) writes each pickable actor's 8-byte GameModelController->0x20 pointer (holding Actor*) into the transient "ptr" target, ScreenPicker reads it back with a 2-frame
# double-buffered lag into [Player+0x6b0], and BaseProcExecutor dereferences *[Player+0x6b0] after BaseProcMgr::updateDeleteList has already run tryFinalize. ModelComponent::tryFinalize
# and ModelUnit::isRenderFinished only wait 1 frame (max(model->last_drawn_frame) < current_frame), and GameModelController::tryFinalize only guards the Camera/Compendium picker
# ([SceneRenderer+0xb70]), leaving Ultrahand/Recall's ScreenPicker unguarded so BaseProcCreateAndDeleteThread frees both the 8-byte block and the Actor before Player reads them.
# Fix at actor deletion: require 2 extra frames (max_drawn_frame + 2 < current_frame when max_drawn_frame != 0) in ModelComponent::tryFinalize and ModelUnit::isRenderFinished, and
# clear *GameModelController->0x20 once GameModelController::tryFinalize passes the Camera/Compendium guard so a dying actor is never handed back during the 2-frame drain.
_pick_others = ('model unit render finished', 'game model controller try finalize')


def _locate_screen_pick_finalization(module):
    """Locate ModelComponent::tryFinalize, ModelUnit::isRenderFinished and GameModelController::tryFinalize structurally."""
    img, te, text = module.image, module.text_end, module.text
    fn_of, scan_words = locator_searches(module)

    mc_hits, mu_hits = [], []
    for bne_addr in scan_words((0x54ffff41,)):   # b.ne -24 (6-instruction max(model->last_drawn_frame) loop)
        j = bne_addr // 4
        i = j - 6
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
        # Advance to the frame-counter load immediately after the loop (following one optional internal `b`).
        k = j + 1
        if k * 4 < fn_end and text[k] & 0xfc000000 == 0x14000000:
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
        if s == 31 or b in (31, a): continue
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
        if not gmc_start <= skip_bne < gmc_end - 4: continue
        w_site = text[skip_bne // 4]
        if w_site & 0xffffffe0 != (0xf9400c00 | (s << 5)): continue       # ldr xD, [xS, #0x18]
        d = w_site & 31
        if d in (31, s): continue
        gmc_hits.append((gmc_start, (skip_bne - gmc_start, s, d, int(w_site))))

    if len(gmc_hits) != 1:
        raise MatchError(f'{len(gmc_hits)} GameModelController::tryFinalize sites in main (need one)')
    (gmc_start, gmc_info), = gmc_hits
    found = {'mc': mc_info, 'mu': mu_info, 'gmc': gmc_info}
    others = {'model unit render finished': mu_start, 'game model controller try finalize': gmc_start}
    return mc_start, found, others


def stub_screen_pick_finalization(ctx):
    """Hold model finalization 2 extra frames for ScreenPicker and clear *GameModelController->0x20 once tryFinalize clears the Camera guard."""
    here, emit, st_site, st_put = ctx.here, ctx.emit, ctx.site, ctx.put
    mc_off, wait_off, mc_m, mc_f, mc_cmp_w, mc_bhs_w = ctx.found['mc']
    mu_off, mu_m, mu_f, mu_cmp_w, mu_cset_w = ctx.found['mu']
    gmc_off, gmc_s, gmc_d, gmc_site_w = ctx.found['gmc']

    # 1. ModelComponent::tryFinalize: require max_drawn_frame + 2 < current_frame when max_drawn_frame != 0.
    mc_at, mc_wait, mc_allow = ctx.base + mc_off, ctx.base + wait_off, ctx.base + mc_off + 8
    st_site(mc_at, struct.pack('<II', mc_cmp_w, mc_bhs_w).hex())
    start = here()
    for w in (0x34000060 | mc_m,                                # cbz wM, +12 (never drawn: compare 0 vs wF)
              0x31000800 | (mc_m << 5) | mc_m,                  # adds wM, wM, #2
              0x54000062,                                       # b.hs +12 (carry / overflow -> wait)
              0x6b00001f | (mc_f << 16) | (mc_m << 5),          # cmp wM, wF
              0x54000043):                                      # b.lo +8 (< current_frame -> allow)
        emit(w)
    emit(B(here(), mc_wait))
    emit(B(here(), mc_allow))
    st_put(mc_at, [B(mc_at, start), NOP], 'wait 2 extra frames for ScreenPicker readback before freeing model/actor')

    # 2. ModelUnit::isRenderFinished: same 2-frame margin for CrowdModel / ReplaceModel / SpecialFigure / Terrain.
    mu_base = ctx.others['model unit render finished']
    mu_at = mu_base + mu_off
    st_site(mu_at, struct.pack('<II', mu_cmp_w, mu_cset_w).hex())
    start = here()
    for w in (0x340000a0 | mu_m,                                # cbz wM, +20 (never drawn: compare 0 vs wF)
              0x31000800 | (mu_m << 5) | mu_m,                  # adds wM, wM, #2
              0x54000063,                                       # b.lo +12 (no carry -> compare)
              0x2a1f03e0,                                       # mov w0, wzr
              0xd65f03c0,                                       # ret
              0x6b00001f | (mu_f << 16) | (mu_m << 5),          # cmp wM, wF
              0x1a9f27e0,                                       # cset w0, lo
              0xd65f03c0):                                      # ret
        emit(w)
    st_put(mu_at, [B(mu_at, start), NOP], 'wait 2 extra frames for ScreenPicker readback in ModelUnit::isRenderFinished')

    # 3. GameModelController::tryFinalize: clear *this->0x20 once the Camera/Compendium guard passes, so Ultrahand/Recall skips the dying actor during the 2-frame drain.
    gmc_base = ctx.others['game model controller try finalize']
    gmc_at = gmc_base + gmc_off
    st_site(gmc_at, struct.pack('<I', gmc_site_w).hex())
    start = here()
    for w in (LDRX(gmc_d, gmc_s, 4),                            # ldr xD, [xS, #0x20] (analyze user-data slot)
              0xb4000040 | gmc_d,                               # cbz xD, +8
              STRX(31, gmc_d, 0),                               # str xzr, [xD] (*slot = 0)
              LDRX(gmc_d, gmc_s, 3)):                           # ldr xD, [xS, #0x18] (original)
        emit(w)
    emit(B(here(), gmc_at + 4))
    st_put(gmc_at, [B(gmc_at, start)], 'clear *GameModelController->0x20 on tryFinalize so Ultrahand/Recall skips dying actors')


MATCH_STUBS = {'main': [
    {'name': 'screen-pick model finalization lifetime',
     'anchor': 'ModelComponent::tryFinalize max(last_drawn_frame) vs gsys frame counter',
     'others': _pick_others, 'locate': _locate_screen_pick_finalization, 'stub': stub_screen_pick_finalization,
     'reviewed': [
         {'mc': (0x84, 0x18c, 9, 8, 0x6b08013f, 0x54000822),
          'mu': (0x48, 8, 9, 0x6b09011f, 0x1a9f27e0),
          'gmc': (0x40, 0, 8, 0xf9400c08)},   # 1.4.3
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
                'fails closed cleanly with no state page; 1.4.2\'s nine sites and x25/s9 fade registers verified against PR #793 disassembly and synthetic image tests'},
    {'what': 'screen-pick model finalization lifetime', 'now': 'game', 'goal': 'game', 'purpose': 'race',
     'why': "fixes a guest use-after-free in TotK's Ultrahand/Recall ScreenPicker (issues #2155, #4232): ModelComponent::tryFinalize and ModelUnit::isRenderFinished wait 1 frame "
            'while ScreenPicker reads GameModelController->0x20 back with a 2-frame double-buffered lag and GameModelController::tryFinalize only guards Camera/Compendium '
            '([SceneRenderer+0xb70]); located structurally via the unique max(last_drawn_frame) loop, shared gsys frame-counter global, and Camera picker guard without fixed addresses '
            'or whole-function fingerprints; Ultrahand/Recall Analyze pick path is specific to TotK',
     'checked': '1.4.3 main: all three functions (ModelComponent::tryFinalize, ModelUnit::isRenderFinished, GameModelController::tryFinalize) located uniquely and verified by '
                'disassembly and synthetic image tests'},
]
