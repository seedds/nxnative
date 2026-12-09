# The Legend of Zelda: Tears of the Kingdom (0100F2C0115B6000): the rewriter's patches of this game's own builds. dm/tools/patch_nso.py loads every profile's patches.py and applies those of a module's NSO build ID;
# CUTS, OBS, FRAME_STEP and STUBS as described there ("Registered patches"). Patches of Nintendo SDK module builds are in dm/tools/sdk_patches.py
import bisect
import struct
from nso_asm import ADDI, ADRP, B, BEQ, BL, CBNZW, LDP_POST, NOP, STP_PRE
from nso_match import Function, MatchError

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


# These actor functions build a second animation clock from a literal 1/30 s and a
# per-actor factor. Match their code and direct callees across relocations. The two
# inlined sites overwrite x8 before its next use and do not use v31 anywhere.
_cloth_actors = ((0x7694, '107f0d7720f5c85c98ef0fd683aeab8423e95ef18619a730cb1921648581f5c2'),
                 (0x2088, '46cf1298f237f743d710787b1e24cdbeab4ea1bec628a9bb54a785479450eba4'),
                 (0x0ee4, '7d4529f36cc6038924f4be63a49ad34a2f86396e426b04a8a5d0bc85bb2f1add'))
# The three owners of the four integer mesh/actor fades. Their command constructors
# differ, but every increment reads the same game clock and the same 2.1f literal.
# A unique short sequence narrows the fingerprint check (many functions have the last one's size).
_fade_actors = (((0x1e380008, 0x3942792a, 0x0b080148, 0x39027928), '50ae647e52a957b9bfaac8062bdaabbf64b912bcecdbb15336942ad82a7f1713'),
                ((0x1e380008, 0x0b080128, 0x39027a88, 0xfd401be8), '19aa05da4276bc998aff0dcc9e945140f3a84729fa78d0f18fb2f094869a65d1'),
                ((0x1e38000a, 0x0b0a012b, 0xd503201f, 0x885f7e8c), 'c5a78f17fb2286d8a75cb3b34fd0b539dc8446ade05b6ca14433a5ad7e74f33e'))


def _variable_sites(fn, reader, reader2, fn_of):
    """Find the frame boundary, four secondary clock sites and four integer fades. A different actor
    implementation retains the ordinary frame step. The callee's third caller already
    supplies the ordinary clock for both pairs of arguments and needs no change."""
    module = fn.module
    off, _, r = reader
    i = off // 4
    if (i < 4 or fn.words[i - 4:i - 1] != [0x54000080, 0x91080000 | r << 5, 0xaa0003e1 | r << 16]
            or fn.words[i + 1] != 0x52a84e08):
        return None    # b.eq join; add x0,xR,#0x200; mov x1,xR; bl setter; join: read fps
    try:
        actor, inline, outline = (module.locate(size, [fingerprint]) for size, fingerprint in _cloth_actors)
        if fn.uses({'v31'}):     # our scratch at the frame boundary
            return None
        fades = []
        for words, fingerprint in _fade_actors:
            seq = struct.pack('<4I', *words)
            at = module.image.find(seq, 0, module.text_end)
            start = fn_of(at)
            if (at < 0 or at % 4 or start is None or module.image.find(seq, at + 1, module.text_end) >= 0
                    or module.fingerprint(start) != fingerprint):
                return None
            fades.append(at)
    except MatchError:
        return None
    # Fingerprints keep instructions and register assignments, masking relocated data
    # addresses. Verify that both constructors' ldr s still reads float(1/30).
    def address(page_at, load_at, width):
        page, load = fn.text[page_at // 4], fn.text[load_at // 4]
        disp = _signed(((page >> 5 & 0x7ffff) << 2) | (page >> 29 & 3), 21)
        return (page_at & ~0xfff) + disp * 4096 + (load >> 10 & 0xfff) * width

    first, second, pre_actor = fades
    for page, load, value in ((actor + 0x43a4, actor + 0x43ac, 1 / 30), (outline + 0x750, outline + 0x758, 1 / 30),
                              (first - 12, first - 8, 2.1), (second - 16, second - 8, 2.1),
                              (pre_actor - 12, pre_actor - 8, 2.1), (pre_actor + 0x70, pre_actor + 0x74, 2.1)):
        literal = address(page, load, 4)
        if literal < module.text_end or module.image[literal:literal + 4] != struct.pack('<f', value):
            return None
    # The second fps reader takes the FrameRateMgr from this GOT slot. The fade
    # operands must come from the same FrameRateMgr (not an independently scaled object).
    if (fn.text[reader2 // 4 - 4] & 0x9f00001f != 0x90000008 or fn.text[reader2 // 4 - 1] & 0xffc003ff != 0xf9400108
            or fn.text[reader2 // 4 + 1] != 0xf9400114):
        return None
    mgr = address(reader2 - 16, reader2 - 4, 8)
    if any(address(page, load, 8) != mgr for page, load in ((first - 0x13c, first - 0x134),
                                                              (second - 0x124, second - 0x11c),
                                                              (pre_actor - 0x94, pre_actor - 0x8c))):
        return None
    call_a, call_b = actor + 0x441c, outline + 0x788
    targets = [at + 4 * _signed(fn.text[at // 4] & 0x3ffffff, 26) for at in (call_a, call_b)]
    if targets[0] != targets[1]:
        return None
    return tuple(at - fn.start for at in (actor + 0x1e7c, inline + 0x698, call_a, call_b, targets[0],
                                          first, second, pre_actor, pre_actor + 0x7c))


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
    variable = _variable_sites(fn, read1_info, read2_start + read2_info[0], fn_of)
    if variable:
        found['variable'] = variable
    others = {'frame step': step_start, 'game step reader 2': read2_start, 'menu fade': fade_start, 'swapchain argument': swap_start, 'view render size': view_start}
    return found, others


def _variable_step(ctx, reader, sites):
    """Latch the host's measured 30 Hz ratio once per frame, before either frame-rate reader.
    Both original readers keep their own half-step / full-step and game-time multipliers."""
    here, emit = ctx.here, ctx.emit
    off, _, r = reader
    join = ctx.base + off
    decision = join - 16
    ctx.site(decision, '80000054')   # b.eq join, over the optional setter
    legacy = here()
    emit(0xf901861f)                    # str xzr,[x16,#0x308]: clear the latched clock and fade phase together
    emit(0xa8c147f0)                    # ldp x16,x17,[sp],#16
    emit(0x54000041)                    # b.ne +8; original b.eq join, with original flags
    emit(B(here(), join)); emit(B(here(), decision + 4))
    start = here()
    emit(STP_PRE(16, 17, 31, -16)); emit(ADRP(16, here(), ctx.state))
    emit(0xb9400211); emit(CBNZW(17, here(), legacy) ^ 0x01000000)   # cbz w17,legacy: game's own interval
    emit(0xb9400611); emit(CBNZW(17, here(), legacy))               # cbnz w17,legacy: movie
    emit(0xf9418211); emit(CBNZW(17, here(), legacy) ^ 0x01000000)   # ldr x17,[x16,#0x300]: both clock values in one sample
    for w in (0x1e270220, 0xd360fe28,  # fmov s0,w17: raw ratio; lsr x8,x17,#32: conserved ticks from the same sample
              0xb9430a11, 0x4a510631, 0x12000231,  # prior starting parity XOR prior tick count, masked to bit 0
              0x0b080631,              # w17 = (this frame's carried 60 Hz ticks << 1) | starting parity
              0x1e260008, 0xaa088231, 0xf9018611,  # pack raw ratio in the upper word; one aligned store publishes both
              0x1e27d01f, 0x1e201bff,              # fmov s31,#30; fdiv s31,s31,s0
              0xbd02241f | r << 5,   # str s31,[xR,#0x224]  float fps for both readers
              0x1e3803f1, 0xb9025011 | r << 5,  # fcvtzs w17,s31; str w17,[xR,#0x250]
              0x1e22c000, 0x1e67d01f, 0x1e7f1800,  # fcvt d0,s0; fmov d31,#30; fdiv d0,d0,d31
              0xfd400e1f, 0x1e602be0, 0xfd000e00,  # add ratio/30 to the double game-seconds counter
              0xa8c147f0):            # ldp x16,x17,[sp],#16
        emit(w)
    emit(B(here(), join))
    ctx.put(decision, [B(decision, start)], 'latch measured game time once before the two frame-step readers')

    inline_a, inline_b, call_a, call_b, callee, *fades = (ctx.base + off for off in sites)
    for site, mul, seconds, ratio, store in (
            (inline_a, 0x1e200940, 0x1e3f0800, 0x1e3f095f, 0xbd0367ff),
            (inline_b, 0x1e210801, 0x1e3f0821, 0x1e3f081f, 0xbd0117ff)):
        ctx.site(site, struct.pack('<I', mul).hex())
        start = here(); emit(ADRP(8, here(), ctx.state))
        for w in (0xb9430d08, 0x340000a8, 0x1e27011f,  # ldr w8,[x8,#0x30c]; cbz w8,original; fmov s31,w8
                  seconds, ratio, store, mul):          # seconds *= ratio; store factor * ratio; original fmul by factor
            emit(w)
        emit(B(here(), site + 4))
        ctx.put(site, [B(site, start)], 'advance the inline cloth and hair clock by the latched interval')
    start = here(); emit(ADRP(8, here(), ctx.state))
    for w in (0xb9430d08, 0x34000088, 0x1e270104, 0x1e240842, 0x1e240863):
        emit(w)   # ldr w8,[x8,#0x30c]; cbz w8,original; fmov s4,w8; fmul s2,s2,s4; fmul s3,s3,s4
    emit(B(here(), callee))           # tail call with the original LR and ordinary clock in s0/s1
    for site in (call_a, call_b):
        ctx.site(site, struct.pack('<I', BL(site, callee)).hex())
        ctx.put(site, [BL(site, start)], 'advance only the explicit actor animation clock by the latched interval')
    # The byte fades consume floor(2.1 * FrameRateMgr.ratio) at a native 30 Hz.
    # At 44 FPS, independently truncating each fractional increment loses 16 units/s.
    # Recover the original per-30-Hz-frame increment n from the game's scaled operand,
    # then apply it over the 60 Hz ticks crossed since the preceding frame. A half-step
    # can emit zero on one frame and one on the next. A paused clock still emits zero.
    for site, rd in zip(fades, (8, 8, 10, 10)):
        convert = 0x1e380000 | rd     # original fcvtzs wD,s0
        ctx.site(site, struct.pack('<I', convert).hex())
        start = here(); emit(ADRP(16, here(), ctx.state))
        for w in (0xf9418610, 0xd360fe11, 0x34000151,  # ldr x16,[x16,#0x308]; lsr x17,x16,#32; cbz w17,original
                  0x1e27023f, 0x1e3f181f, 0x1e3803e0 | rd,  # fmov s31,w17; fdiv s31,s0,s31; fcvtzs wD,s31
                  0x53017e11,                     # lsr w17,w16,#1 (ticks from the same guest frame)
                  0x0a000210 | rd << 16, 0x12000210,  # w16 = starting parity & n & 1
                  0x1b114000 | rd << 5 | rd,      # madd wD,wD,w17,w16
                  0x13017c00 | rd << 5 | rd):     # asr wD,wD,#1: (ticks*n + (starting parity & n & 1)) / 2
            emit(w)
        emit(B(here(), site + 4))
        emit(convert); emit(B(here(), site + 4))
        ctx.put(site, [B(site, start)], 'advance the integer fade across elapsed clock ticks')
    ctx.capabilities.add('FRAME_STEP_VARIABLE')


def stub(ctx):
    """Install the ordinary frame-step and render-scale stubs, plus measured time if all its actor consumers matched."""
    here, emit, fs_site, fs_put, FS_STATE_OFF = ctx.here, ctx.emit, ctx.site, ctx.put, ctx.state
    o, f = ctx.others, ctx.found
    step, read1, read2, fade, swap, view = o['frame step'], ctx.base, o['game step reader 2'], o['menu fade'], o['swapchain argument'], o['view render size']
    step_off, epilogue_off = f['step']
    if 'variable' in f:
        _variable_step(ctx, f['read1'], f['variable'])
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


def _wide_stub(ctx, site, original, emit_wide, why, *, original_first=False):
    """Replay the original instructions; the width gate preserves x16 and x17."""
    ctx.site(site, struct.pack(f'<{len(original)}I', *original).hex())
    start = ctx.here()
    if original_first:
        for word in original:
            ctx.emit(word)
    ctx.emit(STP_PRE(16, 17, 31, -16))
    ctx.emit(ADRP(16, ctx.here(), ctx.state))
    ctx.emit(0xb940a211)    # ldr w17,[x16,#0xa0]: 1080-line width, zero at any other shape
    gate = ctx.here()
    body = emit_wide(gate + 4)
    ctx.emit(CBNZW(17, gate, gate + 4 * (len(body) + 1)) ^ 0x01000000)
    for word in body:
        ctx.emit(word)
    ctx.emit(LDP_POST(16, 17, 31, 16))
    if not original_first:
        for word in original:
            ctx.emit(word)
    ctx.emit(B(ctx.here(), site + 4 * len(original)))
    ctx.put(site, [B(site, start)], why)


def _wide_pane(_):
    # nn::ui2d calculates the pane's local X scale s4 and translation s0
    # before composing with its parent's matrix. x0 is the pane, x9 its
    # parent, and x10/x11/s2 are dead at the injection site.
    # Keep authored UI at its 16:9 geometry, including full-size map content.
    # Only identified fades, backgrounds, and their captures fill the screen.
    body, targets, branches = [], {}, []

    def jump(label, opcode=0):
        branches.append((len(body), label, opcode))
        body.append(0)

    body.extend((0xb940500a, 0x52a89e0b, 0x6b0b015f))  # width == 1920
    jump('scissor', 0x54000001)                          # b.ne
    body.extend((0xb940540a, 0x52a890eb, 0x6b0b015f))  # height >= 1080
    jump('done', 0x54000003)                             # b.lo
    jump('backdrop', 0xb5000009)                         # cbnz x9
    body.extend((0xbd40b602, 0x1e221884, 0x1e221800))   # s4 and s0 /= state +0xb4
    jump('done')
    targets['backdrop'] = len(body)
    body.append(0xb940b00a)                            # ldr w10,[x0,#0xb0]: pane name
    for prefix in (b'P_BG', b'P_bg', b'P_Ca', b'C_Ca', b'P_Pi', b'P_Fa', b'P_Sy',
                   b'P_Gr', b'P_Bl', b'P_Bo', b'P_Sh', b'P_Co', b'P_Ab'):
        tag = int.from_bytes(prefix, 'little')
        body.extend((0x5280000b | ((tag & 0xffff) << 5),  # mov w11,#tag low
                     0x72a0000b | ((tag >> 16) << 5),   # movk w11,#tag high,lsl #16
                     0x6b0b015f))                       # cmp w10,w11
        jump('widen', 0x54000000)                       # b.eq
    jump('done')
    targets['scissor'] = len(body)
    # Camera shutter's 1922×1082 scissor; widen its subtree with it.
    body.extend((0xf940280a, 0xd288000b, 0xf2a89e0b, 0xf2c8000b, 0xf2e890eb, 0xeb0b015f))
    jump('done', 0x54000001)
    body.extend((0x7941600a, 0x528bea6b, 0x6b0b015f))  # name starts S_
    jump('done', 0x54000001)
    targets['widen'] = len(body)
    body.extend((0xbd40b602, 0x1e220884))                # s4 *= state +0xb4
    targets['done'] = len(body)
    for at, label, opcode in branches:
        src, dst = 4 * at, 4 * targets[label]
        body[at] = opcode | (BEQ(src, dst) & 0x00ffffe0) if opcode else B(src, dst)
    return body


def screen_wide(ctx):
    """Native 21:9 for the verified 1.4.3 main; earlier frame-step layouts remain independent."""
    if not ctx.state:
        return
    # nnMain passes {1920,1080} to the framework's swapchain allocation. Replace
    # its width before the original MOVK writes the height. The crop stays separate.
    _wide_stub(ctx, 0xbdb578, (0xd280f008,), lambda _: (0x2a1103e8,),
               '21:9 native swapchain width', original_first=True)  # mov w8,w17

    # Publish the requested width to display slot 0 and the active crop, retaining
    # the game's docked/handheld height. x9 is set again before it is read.
    def canvas(_):
        return (0xd360fc64,  # lsr x4,x3,#32
                0xb940aa09,  # ldr w9,[x16,#0xa8] (1680 at 720 lines)
                0x710b409f,  # cmp w4,#720
                0x1a891231,  # csel w17,w17,w9,ne
                0xb3407e23,  # bfi x3,x17,#0,#32
                0xf9000a63)  # str x3,[x19,#0x10]

    _wide_stub(ctx, 0x3dcb28, (0xd360fc64, 0xf9028663), canvas, '21:9 display canvas and presentation crop')

    # The renderer scales both scene axes by the display width relative to the
    # mode's nominal width. Undo that increase on its base height only, before
    # the normal dynamic-resolution and DM_RENDER_SCALE calculations.
    def scene_height(_):
        return (0x3c9f0ff1,  # str q17,[sp,#-16]!
                0xbd40b611,  # ldr s17,[x16,#0xb4] (21/16)
                0x1e311800,  # fdiv s0,s0,s17
                0x3cc107f1)  # ldr q17,[sp],#16

    _wide_stub(ctx, 0x585e54, (0x1e220140,), scene_height,
               '21:9 keeps the scene render height', original_first=True)

    # Only change the scene projection aspect. The two camera setup/update
    # paths have just stored the vertical angle and its sine/cosine/tangent.
    for site, word in ((0x628c74, 0xbd414260), (0xb43460, 0xbd406ac0),
                       (0x1ff04f4, 0x1e211800), (0x253fbb0, 0x1e211800)):
        def perspective(start):
            return (0x5291c731,  # mov w17,#0x8e39
                    0x72a7fc71,  # movk w17,#0x3fe3,lsl #16; 16/9
                    0x1e260010,  # fmov w16,s0
                    0x4a100231,  # eor w17,w17,w16
                    CBNZW(17, start + 16, start + 28),  # leave other aspects alone
                    ADRP(16, start + 20, ctx.state),
                    0xbd405a00)  # ldr s0,[x16,#0x58] (21/9)

        _wide_stub(ctx, site, (word,), perspective,
                   '21:9 scene perspective; vertical FOV unchanged', original_first=True)

    # Grow both the dynamic target heap and its Graphics parent. The named
    # HeapDef reader returns its result in bytes but loads the Size in KiB here.
    site = 0x92d94c
    dynamic_name = ctx.address(0xd46e30)
    graphics_name = ctx.address(0x2b3f6b8)
    def heap(start):
        return (0xf9400289,  # ldr x9,[x20], the requested name
                ADRP(17, start + 4, dynamic_name),
                ADDI(17, 17, dynamic_name & 0xfff),
                0xeb11013f,  # cmp x9,x17
                0x54000120,  # b.eq grow
                ADRP(17, start + 20, graphics_name),
                ADDI(17, 17, graphics_name & 0xfff),
                0xf940012a,  # ldr x10,[x9] (first eight name bytes)
                0xf9400231,  # ldr x17,[x17] ("Graphics")
                0xeb11015f,  # cmp x10,x17
                0x54000081,  # b.ne done
                0x3940212a,  # ldrb w10,[x9,#8]
                0x3500004a,  # cbnz w10,done
                ADDI(8, 8, 28, 1))  # add x8,x8,#28,lsl #12 (112 MiB in KiB)

    _wide_stub(ctx, site, (0xd376d508,), heap, '21:9 transient render-target and parent heap budgets')
    _wide_stub(ctx, 0x10d75d8, (0x2d471402,), _wide_pane,
               '21:9 Ui2d keeps centred UI geometry and covers the screen with backdrop panes')
    ctx.capabilities.add('SCREEN_ASPECT_WIDE')


STUBS = {'277178b7dba1b6d4949a84778d4abc58': screen_wide}


# Anchored on the one caller of nn::oe::TryPopNotificationMessage (read1, which calls step directly), locating all six functions and verifying every site's instructions, branches and
# dead registers in each build's code: survives updates that move code or change register allocation (1.4.3 checked byte-identical; 1.4.2's x25/s9 menu fade variant covered).
MATCH_FRAME_STEP = {'main': [
    {'name': '60 fps frame step and render scale', 'calls': _anchor, 'others': _others, 'find': find_frame_step, 'stub': stub,
     'reviewed': [
         {'step': (0x18, 0x110), 'read1': (0x34, 0x4c, 19), 'read2': (0x4c, 0x58, 22), 'fade': (0x130, 24, 10), 'swap': (0x1a4, 0x3940a261), 'view': (0x9c, 0x15c),
          'variable': (-0x93b74, 0x6aee4, -0x915d4, -0x4ed88, -0x39be0, -0x232f5c, 0x683304, 0x33abc4, 0x33ac40)},   # 1.4.3
         {'step': (0x18, 0x110), 'read1': (0x34, 0x4c, 19), 'read2': (0x4c, 0x58, 22), 'fade': (0x130, 25, 9), 'swap': (0x1a4, 0x3940a261), 'view': (0x9c, 0x15c)},    # 1.4.2 fade registers (x25/s9)
     ]},
]}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': 'native 21:9 output, 3D view and UI', 'now': 'build', 'goal': 'game', 'purpose': 'rendering',
     'why': '1.4.3 writes the swapchain and active canvas separately. Its scene, perspective and Ui2d transforms and named render heaps must match together.',
     'blocked': 'Other builds have not been checked at all of those sites; their frame-step rules remain independent.',
     'checked': 'original 1.4.3 main at every hook, and 1.4.3 layout pane dimensions. ARM64 tests exercise stock and wide output, scene height, projection, heap and pane transforms.'},
    {'what': 'fractional game, cloth and integer fade clocks', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': 'the timing object, four actor animation sites and four byte fades belong to this game. Matching the actor functions and direct callees plus the relocated '
            'time constants and shared FrameRateMgr slot allows code movement across updates. A changed clock layout retains the ordinary frame step.',
     'checked': '1.4.3 main, including the unmodified third animation caller. ARM64 execution covers both timing decisions, actor time factors and the carried 44/53 FPS fade increments'},
    {'what': '60 fps frame step and render scale', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the game's own 1.4.x timing object, anchored on the one caller of nn::oe::TryPopNotificationMessage (which calls the frame step directly) and locating all six functions "
            'and their registers structurally with full code checks, so updates that move code or reallocate registers (such as 1.4.2\'s D-pad fade using x25/s9 vs 1.4.3\'s x24/s10) match '
            'without per-build addresses or whole-function fingerprints; no engine sibling shares the code (BotW, SMO, MK8D, ACNH, Splatoon 2 / 3, Kirby, Mario Party, Ocarina, Smash, '
            'Metroid Dread, Origami King: no exact match, 2026-11-09)',
     'checked': '1.4.3 main: all six functions located uniquely and rewritten byte-identical to the former fingerprinted rule; 1.0.0 main (different interval-based timing object): '
                'fails closed cleanly with no state page; 1.4.2\'s nine sites and x25/s9 fade registers verified against PR #793 disassembly and synthetic image tests'},
]
