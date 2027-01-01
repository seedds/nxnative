# The Legend of Zelda: Breath of the Wild (01007EF00011E000).
# Both rules use structural locators (no whole-function fingerprints or fixed build offsets):
# - VFR frame step: anchored on the unique caller of nn::oe::TryPopNotificationMessage
#   (sead::GameFrameworkNx::procFrame_), locating the framework vtable, interval controller,
#   ksys::VFR::updateInterval, sead::ControllerBase::updateDerivativeParams_, and Havok
#   world/body deactivation pacing sites.
# - render scale: anchored on the uking_dynamic_resolution_ratio shader uniform string.
import bisect
import struct
from loader_census import adrp, got_values
from nso_asm import ADRP, B, BL, CBNZW, LDRX
from nso_match import Function, MatchError, _pc_relative, _relative, _signed, adrp_add_target


def _fn_of(starts, functions, addr):
    pos = bisect.bisect_right(starts, addr) - 1
    if pos >= 0:
        s = starts[pos]
        if s <= addr < functions[s]:
            return s
    return None


def _clock_branch(module, at, opcode=0x94000000):
    word, = struct.unpack_from('<I', module.image, at)
    if word & 0xfc000000 != opcode:
        raise MatchError(f'BotW: unexpected branch at {at:#x}')
    target = at + 4 * _signed(word & 0x3ffffff, 26)
    if not 0 <= target < module.text_end:
        raise MatchError(f'BotW: branch at {at:#x} leaves the text segment')
    return target


def _overwrites_reg(module, addr, names):
    """True when the instruction at addr writes one of names without reading any of them."""
    ins = list(module.md.disasm(bytes(module.image[addr:addr + 4]), addr))
    if len(ins) != 1:
        return False
    rd, wr = ins[0].regs_access()
    read = {ins[0].reg_name(r) for r in rd}
    written = {ins[0].reg_name(r) for r in wr}
    return bool(written & names) and not (read & names)


def _reg_dead_before_read(fn, start_idx, names):
    """True if every intra-function path from start_idx overwrites one of names before reading any of them."""
    ins = fn._decoded()
    n = len(ins)
    work, seen = [start_idx], set()
    while work:
        i = work.pop()
        while i < n:
            if i in seen:
                break
            seen.add(i)
            op = ins[i]
            rd, wr = op.regs_access()
            read = {op.reg_name(r) for r in rd}
            written = {op.reg_name(r) for r in wr}
            if read & names:
                return False
            if written & names:
                break
            w = fn.words[i]
            if w & 0xfc000000 == 0x94000000:   # direct bl: safe only if callee does not touch names
                tgt = fn.start + 4 * i + 4 * _signed(w & 0x3ffffff, 26)
                if tgt not in fn.module.functions:
                    return False
                base = {('v' + r[1:] if r[0] in 'bhsdqv' and r[1:].isdigit()
                         else 'x' + r[1:] if r[0] == 'w' and r[1:].isdigit() else r) for r in names}
                if Function(fn.module, tgt, []).uses(base):
                    return False
                i += 1
                continue
            if w & 0xfc000000 == 0x14000000:   # unconditional b
                t = i + _signed(w & 0x3ffffff, 26)
                if not 0 <= t < n:
                    return False
                i = t
                continue
            if w & 0xff000010 == 0x54000000 or w & 0x7e000000 == 0x34000000:   # b.cc / cbz / cbnz
                t = i + _signed((w >> 5) & 0x7ffff, 19)
                if not 0 <= t < n:
                    return False
                work.append(t)
                i += 1
                continue
            if w & 0x7e000000 == 0x36000000:   # tbz / tbnz
                t = i + _signed((w >> 5) & 0x3fff, 14)
                if not 0 <= t < n:
                    return False
                work.append(t)
                i += 1
                continue
            if op.mnemonic in ('br', 'blr', 'ret'):
                return False
            i += 1
        else:
            return False
    return True


def _adrp_mem_target(words, start, idx, low_opcode, scale):
    """Resolve adrp at idx + matching add/ldr/str within the next 8 words -> (target, lo_idx, lo_word) or None."""
    page = adrp(words[idx], start + 4 * idx)
    if page is None:
        return None
    rd, base = page
    for j in range(idx + 1, min(len(words), idx + 9)):
        u = words[j]
        if u & 0xffc00000 == low_opcode and ((u >> 5) & 31) == rd:
            return base + ((u >> 10) & 0xfff) * scale, j, u
        if u & 0x7c000000 == 0x14000000 or u & 0xfe000000 == 0xd6000000:
            break
    return None


def _find_interval_gpu(fn):
    """Verify sead::GameFrameworkNx::procFrame_ (anchor) and locate its two GPU-time debug gates."""
    module, words = fn.module, fn.words
    imports = {}
    for i, w in enumerate(words):
        if w & 0xfc000000 == 0x94000000:
            tgt = fn.start + 4 * i + 4 * _signed(w & 0x3ffffff, 26)
            sym = module._plt_import(tgt)
            if sym:
                imports.setdefault(sym, []).append(i)
    for req in ('_ZN2nn2oe16GetOperationModeEv', '_ZN2nn2oe18GetPerformanceModeEv'):
        if req not in imports:
            raise MatchError(f'BotW interval_gpu: missing expected import {req}')
    tick_calls = imports.get('_ZN2nn2os13GetSystemTickEv', [])
    if len(tick_calls) < 3:
        raise MatchError('BotW interval_gpu: expected at least three GetSystemTick calls')

    targets = fn.branch_targets()
    hits = []
    for i in range(1, len(words) - 4):
        w0, w1, w2 = words[i], words[i + 1], words[i + 2]
        if w0 & 0xff00001f != 0xb4000000:   # cbz x0, +skip
            continue
        skip = _signed((w0 >> 5) & 0x7ffff, 19) * 4
        if skip <= 12 or w1 & 0xfc000000 != 0x94000000:   # bl helper
            continue
        if w2 & 0xfff8001f != 0x36000000:   # tbz w0, #0, +(skip - 8)
            continue
        if _signed((w2 >> 5) & 0x3fff, 14) * 4 != skip - 8:
            continue
        # Preceding ldr x0, [xFlag] within 2 words.
        flag_reg = None
        for p in (i - 1, i - 2):
            if p >= 0 and words[p] & 0xfffffc1f == 0xf9400000:
                flag_reg = (words[p] >> 5) & 31
                break
        if flag_reg is None:
            continue
        site = fn.start + 4 * i
        if (site + 4) in targets or (site + 8) in targets:
            continue
        helper = site + 4 + 4 * _signed(w1 & 0x3ffffff, 26)
        hits.append((i, skip, flag_reg, helper, w0))
    if len(hits) != 2:
        raise MatchError(f'BotW interval_gpu: found {len(hits)} GPU-time gates (need 2)')
    if hits[0][2] != hits[1][2] or hits[0][3] != hits[1][3]:
        raise MatchError('BotW interval_gpu: the two GPU-time gates do not share flag and helper')
    # Gate 2 sits after storing GPU ticks to [xSelf, #0x220] and passes xSelf + 0x220 before GetSystemTick.
    i2, skip2 = hits[1][0], hits[1][1]
    pre2 = words[max(0, i2 - 4):i2]
    post2 = words[i2 + 3:i2 + skip2 // 4]
    str_self = next(((u >> 5) & 31 for u in pre2 if u & 0xffc00000 == 0xf9000000 and ((u >> 10) & 0xfff) * 8 == 0x220), None)
    if str_self is None:
        raise MatchError('BotW interval_gpu: gate 2 does not follow GPU tick store at +0x220')
    if (0x91088001 | (str_self << 5)) not in post2 or (i2 + skip2 // 4) not in tick_calls:
        raise MatchError('BotW interval_gpu: gate 2 does not feed max(CPU, GPU) before GetSystemTick')
    return [(4 * i, int(w0), B(0, 0xc)) for i, _, _, _, w0 in hits]


def _find_vtable_and_setter(module, gpu_start, relocated):
    """Locate sead::GameFrameworkNx's vtable from interval_gpu (+0xe8) and verify setter/getter."""
    slots = [s for s, t in relocated.items() if t == gpu_start]
    if len(slots) != 1:
        raise MatchError(f'BotW: expected one framework vtable slot for interval_gpu, found {len(slots)}')
    vtable = slots[0] - 0xe8
    floor = relocated.get(vtable + 0xe0)
    setter = relocated.get(vtable + 0x130)
    getter = relocated.get(vtable + 0x138)
    for label, addr in (('interval_floor', floor), ('setter', setter), ('getter', getter)):
        if addr not in module.functions:
            raise MatchError(f'BotW: framework vtable {label} ({addr!r}) is not a verified function')
    if len({floor, gpu_start, setter, getter}) != 4:
        raise MatchError('BotW: framework vtable entries are not distinct')

    # Verify getter: 8-byte thunk `add x0, x0, #ctrl_off; b <read>` where <read> is `ldr w0, [x0, #iv_off]; ret`.
    if module.functions[getter] != getter + 8:
        raise MatchError('BotW: interval getter is not an 8-byte controller thunk')
    g_w0, = struct.unpack_from('<I', module.image, getter)
    if g_w0 & 0xffc003ff != 0x91000000:
        raise MatchError('BotW: interval getter does not add controller offset to x0')
    ctrl_off = (g_w0 >> 10) & 0xfff
    read = _clock_branch(module, getter + 4, 0x14000000)
    if read not in module.functions or module.functions[read] != read + 8:
        raise MatchError('BotW: interval getter target is not an 8-byte reader')
    r_w0, r_w1 = struct.unpack_from('<2I', module.image, read)
    if r_w0 & 0xffc003ff != 0xb9400000 or r_w1 != 0xd65f03c0:
        raise MatchError('BotW: interval getter target does not read the controller interval')
    iv_off = ((r_w0 >> 10) & 0xfff) * 4

    # Verify setter: pushes frame (rejects 1.0.0's 8-byte tail thunk), adds ctrl_off, calls <write>
    # which accepts interval 1 (cmp w1, #1 + fmov s0, #1.0, rejecting 1.0.0's floor-2 clamp) and stores [x0, #iv_off].
    sfn = Function(module, setter, [])
    s_w0 = sfn.words[0]
    if s_w0 & 0xffc07fff != 0xa9807bfd or not (s_w0 & (1 << 21)):
        raise MatchError('BotW: setter does not open with stp x29, x30, [sp, #-frame]!')
    add_ctrl = 0x91000000 | (ctrl_off << 10)
    bl_idxs = [i for i, w in enumerate(sfn.words) if w & 0xfc000000 == 0x94000000]
    if len(bl_idxs) != 1 or add_ctrl not in sfn.words[:bl_idxs[0]]:
        raise MatchError('BotW: setter does not forward controller +0x228 to interval writer')
    write = _clock_branch(module, setter + 4 * bl_idxs[0])
    if write not in module.functions:
        raise MatchError('BotW: setter interval writer is not a verified function')
    wfn = Function(module, write, [])
    if (len(wfn.words) < 6 or wfn.words[-1] != 0xd65f03c0
            or wfn.words[-2] & 0xffffffe0 != (0xb9000000 | ((iv_off // 4) << 10))):
        raise MatchError('BotW: interval setter and getter do not share the controller interval')
    if 0x7100043f not in wfn.words or 0x1e2e1000 not in wfn.words:
        raise MatchError('BotW: interval writer does not accept interval 1 (e.g. 1.0.0 clamps at 2)')
    return vtable, floor, setter, int(s_w0)


def _find_interval_floor_cuts(module, floor_start, relocated):
    """Verify sead::GameFrameworkNx::runImpl_ and locate its 5 interval-floor cuts structurally."""
    freq_callers = module.callers('_ZN2nn2os22GetSystemTickFrequencyEv')
    if len(freq_callers) != 1:
        raise MatchError(f'BotW: expected one GetSystemTickFrequency caller, found {len(freq_callers)}')
    (writer_start, writer_calls), = freq_callers.items()
    wfn = Function(module, writer_start, writer_calls)
    freq_addr = None
    for i in range(writer_calls[0] // 4 + 1, len(wfn.words)):
        res = _adrp_mem_target(wfn.words, writer_start, i, 0xf9000000, 8)
        if res is not None and (res[2] & 31) == 0:   # str x0, [xR, #lo]
            freq_addr = res[0]
            break
    if freq_addr is None:
        raise MatchError('BotW: cannot locate system tick frequency global stored by initializer')

    fn = Function(module, floor_start, [])
    words = fn.words
    # Verify interval_floor reads tick frequency (direct or via GOT) and 0.9f rounding threshold.
    has_freq = has_09 = False
    for i in range(len(words)):
        res_got = _adrp_mem_target(words, floor_start, i, 0xf9400000, 8)
        if res_got is not None and (res_got[0] == freq_addr or relocated.get(res_got[0]) == freq_addr):
            has_freq = True
        res_f32 = _adrp_mem_target(words, floor_start, i, 0xbd400000, 4)
        if (res_f32 is not None and module.text_end <= res_f32[0] <= len(module.image) - 4
                and module.image[res_f32[0]:res_f32[0] + 4] == struct.pack('<f', 0.9)):
            has_09 = True
    if not has_freq:
        raise MatchError('BotW: interval controller does not read the system tick frequency')
    if not has_09:
        raise MatchError('BotW: interval controller does not read the 0.9f rounding threshold')
    # Verify virtual calls to vtable +0xe8 (procFrame_) and +0x130 (setWaitVsyncInterval).
    if not any(w & 0xfffffc00 == 0xf9407400 for w in words) or not any(w & 0xfffffc00 == 0xf9409800 for w in words):
        raise MatchError('BotW: interval controller missing virtual calls to procFrame_ (+0xe8) or setter (+0x130)')

    ones = [w & 31 for w in words if w & 0xffffffe0 == 0x1e2e1000 and 8 <= (w & 31) <= 15]
    twos = [w & 31 for w in words if w & 0xffffffe0 == 0x1e201000 and 8 <= (w & 31) <= 15]
    if len(ones) != 1 or len(twos) != 1:
        raise MatchError('BotW interval_floor: expected unique callee-saved 1.0f and 2.0f constants')
    s_one, s_two = ones[0], twos[0]

    # Cuts 1 & 2: candidate interval floor `fmov s0, s<two>; cmp w<cand>, #2; b.lt; scvtf s1, w0; scvtf s0, w<cand>; fcmp s0, s1`.
    cand_hits = []
    fmov_two = 0x1e204000 | (s_two << 5)
    fmov_one = 0x1e204000 | (s_one << 5)
    for i in range(len(words) - 5):
        if words[i] != fmov_two:
            continue
        w_cmp = words[i + 1]
        if w_cmp & 0xfffffc1f != 0x7100081f:   # cmp w<cand>, #2
            continue
        cand = (w_cmp >> 5) & 31
        if (words[i + 2] & 0xff00001f == 0x5400000b
                and words[i + 3] == 0x1e220001
                and words[i + 4] == (0x1e220000 | (cand << 5))
                and words[i + 5] == 0x1e212000):
            cand_hits.append((i, cand, w_cmp))
    if len(cand_hits) != 1:
        raise MatchError(f'BotW interval_floor: found {len(cand_hits)} candidate floor clamps (need 1)')
    (i_cand, cand_reg, w_cand_cmp), = cand_hits

    # Cut 4 & Cut 3: step-up target `cmp w<cur>, #3; ... str w<cur>, [xSelf, #0x270]; ... csel w<t>, w<cur>, w<r3>, gt; ... sub w<t>, w<t>, #1; str w<t>, [xSelf, #0x274]`.
    up_hits = []
    for i in range(len(words) - 6):
        w_cmp = words[i]
        if w_cmp & 0xfffffc1f != 0x71000c1f:   # cmp w<cur>, #3
            continue
        cur = (w_cmp >> 5) & 31
        win = words[i + 1:min(len(words), i + 9)]
        str_270 = [u for u in win if u & 0xfffffc1f == (0xb9027000 | cur)]
        csels = [u for u in win if u & 0xffe0ffe0 == (0x1a80c000 | (cur << 5))]
        if len(str_270) != 1 or len(csels) != 1:
            continue
        self_reg = (str_270[0] >> 5) & 31
        csel = csels[0]
        tmp_reg, r3_reg = csel & 31, (csel >> 16) & 31
        if not (19 <= r3_reg <= 28):
            continue
        sub1 = 0x51000400 | (tmp_reg << 5) | tmp_reg
        str_274 = 0xb9027400 | (self_reg << 5) | tmp_reg
        if sub1 in win and str_274 in win:
            up_hits.append((i, cur, r3_reg, self_reg, w_cmp))
    if len(up_hits) != 1:
        raise MatchError(f'BotW interval_floor: found {len(up_hits)} step-up clamps (need 1)')
    (i_up, cur_reg, r3_reg, self_reg, w_up_cmp), = up_hits

    # Cut 3: unique `mov w<r3>, #3` initializing r3_reg (and no other write to r3_reg outside prologue/epilogue).
    mov3 = 0x52800060 | r3_reg
    mov2 = 0x52800040 | r3_reg
    r3_inits = [i for i, w in enumerate(words) if w == mov3]
    if len(r3_inits) != 1:
        raise MatchError(f'BotW interval_floor: found {len(r3_inits)} mov w{r3_reg},#3 initializers (need 1)')
    i_r3 = r3_inits[0]
    r3_names = {f'x{r3_reg}', f'w{r3_reg}'}
    for idx, op in enumerate(fn._decoded()):
        if idx == i_r3 or op.mnemonic in ('stp', 'ldp', 'str', 'ldr'):
            continue
        _, wr = op.regs_access()
        if {op.reg_name(r) for r in wr} & r3_names:
            raise MatchError(f'BotW interval_floor: unexpected write to w{r3_reg} at {op.address:#x}')

    # Cut 5: step-down stop `ldr w<t>, [xSelf, #0x274]; cmp w<t>, #3; str w<t>, [xSelf, #0x270]; b.lt`.
    dn_hits = []
    for i in range(1, len(words) - 2):
        w_ld = words[i - 1]
        if w_ld & 0xffffffe0 != (0xb9427400 | (self_reg << 5)):
            continue
        t = w_ld & 31
        w_cmp = words[i]
        if (w_cmp == (0x71000c1f | (t << 5))
                and words[i + 1] == (0xb9027000 | (self_reg << 5) | t)
                and words[i + 2] & 0xff00001f == 0x5400000b):
            dn_hits.append((i, t, w_cmp))
    if len(dn_hits) != 1:
        raise MatchError(f'BotW interval_floor: found {len(dn_hits)} step-down stops (need 1)')
    (i_dn, dn_reg, w_dn_cmp), = dn_hits

    return [
        (4 * i_cand, fmov_two, fmov_one),
        (4 * (i_cand + 1), int(w_cand_cmp), 0x7100041f | (cand_reg << 5)),
        (4 * i_r3, mov3, mov2),
        (4 * i_up, int(w_up_cmp), 0x7100081f | (cur_reg << 5)),
        (4 * i_dn, int(w_dn_cmp), 0x7100081f | (dn_reg << 5)),
    ]


def _resolve_vfr_in_caller(module, cfn, call_off, relocated):
    """Trace `mov x0, xObj` right before `bl update` back to the VFR singleton BSS slot."""
    words = cfn.words
    call_i = call_off // 4
    obj_reg = None
    for i in range(call_i - 1, max(-1, call_i - 6), -1):
        w = words[i]
        if w & 0xffe0ffff == 0xaa0003e0:   # mov x0, x<obj>
            obj_reg = (w >> 16) & 31
            break
    if obj_reg is None:
        raise MatchError(f'BotW: caller at {cfn.start + call_off:#x} does not pass VFR pointer in x0')
    # Find `ldr x<obj>, [x<slot>]` before mov x0, x<obj>.
    slot_reg, slot_i = None, None
    for j in range(i - 1, max(-1, i - 16), -1):
        w = words[j]
        if w & 0xfffffc1f == (0xf9400000 | obj_reg):   # ldr x<obj>, [x<slot>, #0]
            slot_reg, slot_i = (w >> 5) & 31, j
            break
    if slot_reg is None:
        raise MatchError(f'BotW: cannot trace VFR pointer load in caller {cfn.start:#x}')
    # Trace x<slot> back to `adrp + add` (direct BSS) or `adrp + ldr` (GOT -> relocated).
    for k in range(slot_i - 1, max(-1, slot_i - 40), -1):
        if words[k] & 0x9f00001f != (0x90000000 | slot_reg):
            continue
        res_add = _adrp_mem_target(words, cfn.start, k, 0x91000000, 1)
        if res_add is not None and (res_add[2] & 31) == slot_reg:
            return res_add[0]
        res_got = _adrp_mem_target(words, cfn.start, k, 0xf9400000, 8)
        if res_got is not None and (res_got[2] & 31) == slot_reg and res_got[0] in relocated:
            return relocated[res_got[0]]
    raise MatchError(f'BotW: cannot resolve VFR global address in caller {cfn.start:#x}')


def _find_vfr_update(module, starts, relocated):
    """Locate ksys::VFR::updateInterval via its two virtual-getter callers and verify all callers + BSS singleton."""
    text = module.text
    v138_targets = {}
    for i in range(len(text) - 6):
        w = text[i]
        if w & 0xfffffc00 != 0xf9409c00:   # ldr xR, [xB, #0x138]
            continue
        r = w & 31
        for j in range(i + 1, min(len(text) - 3, i + 4)):
            if text[j] == (0xd63f0000 | (r << 5)):   # blr xR
                for k in range(j + 1, min(len(text), j + 6)):
                    if text[k] & 0xfc000000 == 0x94000000:
                        if 0x2a0003e1 in text[j + 1:k]:   # mov w1, w0
                            tgt = 4 * k + 4 * _signed(text[k] & 0x3ffffff, 26)
                            v138_targets.setdefault(tgt, []).append(4 * k)
                        break
                break
    if len(v138_targets) != 1:
        raise MatchError(f'BotW: found {len(v138_targets)} VFR update candidates via getter vtable +0x138 (need 1)')
    (update, call_sites), = v138_targets.items()
    if update not in module.functions or len(call_sites) != 2:
        raise MatchError(f'BotW: expected VFR update with 2 getter-fed callers, got {len(call_sites)}')

    # Verify no other direct caller, tail branch, or address-taken pointer enters update.
    incoming = [4 * i for i, w in enumerate(text)
                if w & 0x7c000000 == 0x14000000 and (i + _signed(w & 0x3ffffff, 26)) * 4 == update]
    if set(incoming) != set(call_sites) or update in relocated.values():
        raise MatchError('BotW: unexpected callers of the VFR update')

    # Verify update's prologue and VFR override/ratio layout (+0x29 flag, +0x2c interval, +0x30/+0x3c ratio, +0x150 base).
    ufn = Function(module, update, [])
    u_w0 = ufn.words[0]
    if u_w0 & 0xffc07fff != 0xa9807bfd or not (u_w0 & (1 << 21)):
        raise MatchError('BotW: VFR update does not open with stp x29, x30, [sp, #-frame]!')
    has_override = (any(w & 0xffffffe0 == 0x3940a400 for w in ufn.words[:16])     # ldrb w?, [x0, #0x29]
                    and any(w & 0xffffffe0 == 0xb9402c00 for w in ufn.words[:16]) # ldr  w?, [x0, #0x2c]
                    and any(w & 0xffe0ffe0 == 0x1a800020 for w in ufn.words[:24])) # csel w?, w1, w?, eq
    has_ratio = (any(w & 0xfffffc00 == 0xbd415000 for w in ufn.words)             # ldr  s?, [x?, #0x150]
                 and any(w & 0xfffffc00 == 0xbd003000 for w in ufn.words)         # str  s?, [x?, #0x30]
                 and any(w & 0xfffffc00 == 0xbd003c00 for w in ufn.words))        # str  s?, [x?, #0x3c]
    if not (has_override and has_ratio):
        raise MatchError('BotW: VFR update does not match expected override and ratio fields')

    # Resolve the global VFR singleton in every caller and verify they agree inside BSS.
    vfrs = set()
    for c in call_sites:
        cs = _fn_of(starts, module.functions, c)
        if cs is None:
            raise MatchError(f'BotW: VFR caller at {c:#x} is not inside a verified function')
        vfrs.add(_resolve_vfr_in_caller(module, Function(module, cs, []), c - cs, relocated))
    if len(vfrs) != 1:
        raise MatchError('BotW: the two VFR updates do not load the same global instance')
    vfr, = vfrs
    mod0, = struct.unpack_from('<I', module.image, 4)
    bss_lo, bss_hi = struct.unpack_from('<ii', module.image, mod0 + 8)
    if vfr & 7 or not mod0 + bss_lo <= vfr <= mod0 + bss_hi - 8:
        raise MatchError(f'BotW: VFR global {vfr:#x} is outside BSS')
    return update, vfr, int(u_w0)


def _find_menu_repeat(module, relocated):
    """Locate sead::ControllerBase::updateDerivativeParams_ via its fmodf call and 1.0f step load."""
    hits = []
    for start, call_offs in module.callers('fmodf').items():
        fn = Function(module, start, call_offs)
        words = fn.words
        targets = fn.branch_targets()
        for off in call_offs:
            ci = off // 4
            if ci < 12 or ci + 2 >= len(words):
                continue
            # Immediately after bl fmodf: `fcmp s0, s<step>; b.pl`.
            w_cmp, w_br = words[ci + 1], words[ci + 2]
            if w_cmp & 0xffe0ffff != 0x1e202000 or w_br & 0xff00001f != 0x54000005:
                continue
            step_reg = (w_cmp >> 16) & 31
            if not (8 <= step_reg <= 15):
                continue
            # Before bl fmodf: `fsub s0, s<cnt>, s0; fcmp s0, #0.0; ... ucvtf s1, w?`.
            pre = words[ci - 8:ci]
            if 0x1e202008 not in pre or not any(u & 0xfffffc1f == 0x1e230001 for u in pre):
                continue
            # Before the loop: `ldr s<step>, [x<base>]` loading relocated 1.0f.
            for j in range(ci - 1, max(-1, ci - 32), -1):
                w_ld = words[j]
                if w_ld & 0xfffffc1f != (0xbd400000 | step_reg):
                    continue
                base_reg = (w_ld >> 5) & 31
                if base_reg >= 19:
                    continue
                # Trace x<base> back to GOT -> 1.0f literal (or direct rodata 1.0f).
                lit = None
                for k in range(j - 1, max(-1, j - 8), -1):
                    res = _adrp_mem_target(words, start, k, 0xf9400000, 8)
                    if res is not None and (res[2] & 31) == base_reg and res[0] in relocated:
                        lit = relocated[res[0]]
                        break
                if (lit is None or lit < module.text_end or lit + 4 > len(module.image)
                        or module.image[lit:lit + 4] != struct.pack('<f', 1.0)):
                    continue
                site_addr = start + 4 * j
                if site_addr in targets:
                    continue
                if not _overwrites_reg(module, site_addr + 4, {f'x{base_reg}', f'w{base_reg}'}):
                    continue
                if not _reg_dead_before_read(fn, j + 1, {'s0', 'd0', 'q0', 'v0'}):
                    continue
                hits.append((start, 4 * j, int(w_ld), base_reg, step_reg))
                break
    if len(hits) != 1:
        raise MatchError(f'BotW menu: found {len(hits)} held-button repeat sites (need 1)')
    return hits[0]


def _find_havok_worlds(module, starts, relocated):
    """Locate the two Havok hkpWorld deactivation counter blocks (ST and MT)."""
    text = module.text
    hits = []
    for i in range(len(text) - 21):
        w0 = text[i]
        if w0 & 0xfffffc00 != 0x394fbc00:   # ldrb wA, [xW, #0x3ef]
            continue
        wA, xW = w0 & 31, (w0 >> 5) & 31
        if xW != 8 or wA in (8, 9, 31):
            continue
        # add w9, wA, #1; add wA, wA, #5; strb w9, [x8, #0x3ef]
        if (text[i + 1] != (0x11000409 | (wA << 5))
                or text[i + 2] != (0x11001400 | (wA << 5) | wA)
                or text[i + 3] != 0x390fbd09):
            continue
        # Locate `and w9, w9, #0xf; cbnz w9, <skip>` followed by #0x3ee toggle and `strb wzr, [x8, #0x3ef]`.
        win = text[i + 4:i + 22]
        if 0x394fb500 | wA not in win or (0x52000100 | (wA << 5) | wA) not in win or (0x521f0100 | (wA << 5) | wA) not in win:
            continue
        andf = next((k for k, u in enumerate(win) if u == 0x12000d29), None)
        if andf is None or andf + 5 >= len(win):
            continue
        cbnz = win[andf + 1]
        if cbnz & 0xff00001f != 0x35000009:
            continue
        skip_target = 4 * (i + 4 + andf + 1) + 4 * _signed((cbnz >> 5) & 0x7ffff, 19)
        skip_i = skip_target // 4
        if skip_i <= i + 4 + andf + 2 or skip_i > i + 26:
            continue
        if text[skip_i - 1] != 0x390fbd1f:   # strb wzr, [x8, #0x3ef]
            continue
        site = 4 * i
        fn_start = _fn_of(starts, module.functions, site)
        if fn_start is None or skip_target >= module.functions[fn_start]:
            continue
        fn = Function(module, fn_start, [])
        # No branch from outside the counter block may land inside it.
        if any(not (site <= fn.start + 4 * j < skip_target)
               and (br := _relative(u)) is not None
               and site < fn.start + 4 * j + br[1] < skip_target
               for j, u in enumerate(fn.words)):
            continue
        hits.append((fn_start, site - fn_start, int(w0), skip_target - site))
    if len(hits) != 2 or hits[0][0] == hits[1][0]:
        raise MatchError(f'BotW Havok world: found {len(hits)} deactivation counter functions (need 2)')
    rel_targets = set(relocated.values())
    if (hits[0][0] in rel_targets) != (hits[1][0] in rel_targets):
        mt, st = (hits[0], hits[1]) if hits[0][0] in rel_targets else (hits[1], hits[0])
    else:
        st, mt = sorted(hits)
    return {'world_st': st, 'world_mt': mt}


def _find_havok_bodies(module, starts):
    """Locate the two Havok hkpMotion +0xd body deactivation functions (free and constrained)."""
    text = module.text
    hits = []
    for i in range(len(text) - 8):
        w0 = text[i]
        if w0 & 0xfffffc1f != 0x39403408:   # ldrb w8, [xM, #0xd]
            continue
        xm = (w0 >> 5) & 31
        if xm in (8, 9, 10, 11, 31):
            continue
        if (text[i + 1] != 0x11000508
                or text[i + 2] != (0x39003408 | (xm << 5))
                or text[i + 3] != 0x12000509
                or text[i + 4] & 0xff00001f != 0x35000009):
            continue
        site = 4 * i
        skip_target = 4 * (i + 4) + 4 * _signed((text[i + 4] >> 5) & 0x7ffff, 19)
        skip_off = skip_target - site
        if not (0x100 <= skip_off <= 0x300):
            continue
        fn_start = _fn_of(starts, module.functions, site)
        if fn_start is None or skip_target + 8 > module.functions[fn_start]:
            continue
        skip_i = skip_target // 4
        # Confirm body deactivation block tail (0x100 cap, zeroing +0xd) and skip target overwrites w8/w9.
        body = text[i + 5:skip_i]
        if 0x12000d09 not in body or 0x7104011f not in body or (0x3900341f | (xm << 5)) not in body:
            continue
        if not (_overwrites_reg(module, skip_target, {'w8', 'x8'})
                and _overwrites_reg(module, skip_target + 4, {'w9', 'x9'})):
            continue
        # Locate hkpSolverInfo* stack/frame load beside `ldrb wC, [xM, #0xcc]` + `add x?, xS, xC, lsl #5` + `#0x74`.
        load_hits = []
        for k in range(i + 5, skip_i - 4):
            if text[k] & 0xffffffe0 != (0x39433000 | (xm << 5)):   # ldrb wC, [xM, #0xcc]
                continue
            wc = text[k] & 31
            for m in range(k + 1, min(skip_i - 2, k + 5)):
                wm = text[m]
                is_fp = wm & 0xffe00fe0 == 0xf84003a0    # ldur xS, [x29, #simm9]
                is_sp = wm & 0xffc003e0 == 0xf94003e0    # ldr  xS, [sp, #imm]
                if not (is_fp or is_sp):
                    continue
                xs = wm & 31
                after = text[m + 1:min(skip_i, m + 5)]
                has_class = any(u & 0xffffffe0 == (0x8b001400 | (wc << 16) | (xs << 5)) for u in after)
                has_74 = any(u & 0xffc00000 == 0x91000000 and ((u >> 10) & 0xfff) == 0x74 for u in after)
                if has_class and has_74:
                    load_hits.append((m, int(wm), is_fp))
        if len(load_hits) != 1:
            continue
        (load_idx, load_word, is_fp), = load_hits
        # Verify sp/x29 are untouched between site and the stack/frame load.
        fn = Function(module, fn_start, [])
        base_names = {'x29', 'fp'} if is_fp else {'sp'}
        rel_site, rel_load = (site - fn_start) // 4, (4 * load_idx - fn_start) // 4
        if any({op.reg_name(r) for r in op.regs_access()[1]} & base_names for op in fn._decoded()[rel_site:rel_load]):
            continue
        load_x8 = (load_word & ~0x1f) | 8
        hits.append((fn_start, site - fn_start, int(w0), load_x8, skip_off, is_fp))
    if len(hits) != 2 or hits[0][0] == hits[1][0]:
        raise MatchError(f'BotW Havok body: found {len(hits)} deactivation functions (need 2)')
    if hits[0][5] != hits[1][5]:
        bf, bc = (hits[0], hits[1]) if hits[0][5] else (hits[1], hits[0])
    else:
        bf, bc = sorted(hits)
    return {'body_free': bf[:5], 'body_constr': bc[:5]}


def find_clock(fn):
    """Locate all BotW VFR, interval controller, menu repeat, and Havok deactivation sites structurally."""
    from ue_region import plt_stubs
    module = fn.module
    starts = sorted(module.functions)
    try:
        relocated = got_values(module.image)
    except (KeyError, IndexError, ValueError, struct.error) as e:
        raise MatchError(f'BotW: cannot read relocations: {e}') from e

    gpu_cuts = _find_interval_gpu(fn)
    _, floor, setter, setter_w0 = _find_vtable_and_setter(module, fn.start, relocated)
    floor_cuts = _find_interval_floor_cuts(module, floor, relocated)
    update, vfr, update_w0 = _find_vfr_update(module, starts, relocated)
    menu_start, menu_off, menu_orig, menu_base, menu_step = _find_menu_repeat(module, relocated)
    worlds = _find_havok_worlds(module, starts, relocated)
    bodies = _find_havok_bodies(module, starts)

    powf = plt_stubs(module.image, module.text_end, 'powf')
    if len(powf) != 1:
        raise MatchError('BotW: expected one powf import for Havok deactivation scaling')
    powf_plt = powf.pop()

    found = {
        'vfr': vfr - fn.start,
        'powf': powf_plt - fn.start,
        'gpu_cuts': gpu_cuts,
        'floor_cuts': floor_cuts,
        'setter_w0': setter_w0,
        'update_w0': update_w0,
        'menu': (menu_off, menu_orig, menu_base, menu_step),
        'world_st': worlds['world_st'][1:],
        'world_mt': worlds['world_mt'][1:],
        'body_free': bodies['body_free'][1:],
        'body_constr': bodies['body_constr'][1:],
    }
    others = {
        'update': update,
        'interval_floor': floor,
        'setter': setter,
        'menu': menu_start,
        'world_st': worlds['world_st'][0],
        'world_mt': worlds['world_mt'][0],
        'body_free': bodies['body_free'][0],
        'body_constr': bodies['body_constr'][0],
    }
    return found, others


_floor_reasons = (
    'lower bound of the candidate interval (float): 2.0 → 1.0',
    'lower bound of the candidate interval (int): 2 → 1',
    'step-down target recorded when stepping up (init): 3 → 2',
    'step-down target recorded when stepping up (cmp): 3 → 2',
    'stepping down stops at < 3 → at < 2',
)
_gpu_reasons = (
    'interval controller always takes the GPU time path (CPU span timing): cbz x0 → b +0xc',
    'interval controller always takes the GPU time path (takes max(CPU span, GPU time)): cbz x0 → b +0xc',
)


# The setter is called once per frame; deliver the host's whole-vsync interval
# unless the game's VFR override is active.
def clock_step(ctx):
    # Opening the native interval floor also needs the clock and menu to keep
    # normal speed. The finder verifies all owners before the first write.
    here, emit, state = ctx.here, ctx.emit, ctx.state
    owners, f = ctx.others, ctx.found
    vfr = ctx.base + f['vfr']

    def words(site, *values):
        ctx.site(site, struct.pack(f'<{len(values)}I', *values).hex())

    for (off, orig, repl), why in zip(f['floor_cuts'], _floor_reasons):
        site = owners['interval_floor'] + off
        words(site, orig)
        ctx.put(site, [repl], why)
    for (off, orig, repl), why in zip(f['gpu_cuts'], _gpu_reasons):
        site = ctx.base + off
        words(site, orig)
        ctx.put(site, [repl], why)

    def if_zero(reg, to, wide=False):
        # CBNZW and CBZ have the same immediate encoding. sf selects the X register.
        emit((CBNZW(reg, here(), to) ^ (1 << 24)) | (int(wide) << 31))

    # Rejoin the original function with its original arguments when no host step is available.
    def entry(site, w0):
        words(site, w0)
        original = here(); emit(w0); emit(B(here(), site + 4))
        return original

    site = owners['setter']
    original = entry(site, f['setter_w0'])
    start = here(); emit(ADRP(16, here(), state)); emit(0xb9400211)   # target
    if_zero(17, original)
    emit(ADRP(17, here(), vfr)); emit(LDRX(17, 17, (vfr & 0xfff) // 8))
    if_zero(17, original, wide=True)
    emit(0x3940a631); emit(CBNZW(17, here(), original))   # the game fixes its interval
    emit(0xb9402211); if_zero(17, original)               # host step at +0x20
    for w in (0x2a1103e1, 0xf9401a11, 0x8b214231, 0xf9001a11):   # w1 = step; count the whole units at +0x30
        emit(w)
    emit(B(here(), original))
    ctx.put(site, [B(site, start)], 'setWaitVsyncInterval: deliver the host whole-vsync interval')

    site = owners['update']
    original = entry(site, f['update_w0'])
    fixed = here(); emit(0xb9402c11); emit(0xb9002611); emit(B(here(), original))   # publish VFR +0x2c for the host
    start = here(); emit(ADRP(16, here(), state)); emit(0xb9400211)
    if_zero(17, original)
    emit(0x3940a411); emit(CBNZW(17, here(), fixed))   # override can start before the next setter call
    emit(0xb900261f)                                   # no game-fixed interval
    emit(B(here(), original))
    ctx.put(site, [B(site, start)], 'VFR::updateInterval: publish its own fixed step for the host')

    # The held-button repeat tests fmod(count - delay, pulse) against its running
    # increment. Use the live VFR ratio, retaining the game's 1.0f when unavailable.
    menu_off, menu_orig, menu_base, menu_step = f['menu']
    site = owners['menu'] + menu_off
    words(site, menu_orig)
    start = here(); emit(menu_orig)
    emit(ADRP(menu_base, here(), vfr)); emit(LDRX(menu_base, menu_base, (vfr & 0xfff) // 8))
    for w in (0xb40000a0 | menu_base,          # cbz x<base>,back (+5)
              0xbd403c00 | (menu_base << 5),   # ldr s0,[x<base>,#0x3c]  its ratio
              0x1e202008,                      # fcmp s0,#0.0
              0x5400004d,                      # b.le back (+2)
              0x1e204000 | menu_step):         # fmov s<step>,s0
        emit(w)
    emit(B(here(), site + 4))   # back
    ctx.put(site, [B(site, start)], 'held-button counts step by the VFR ratio (menu repeat in game time at any frame step)')

    # Havok island deactivation and slow-body velocity damping/zeroing run once per
    # rendered frame calibrated for 30 fps. At 60 fps, deactivation counters
    # (hkpWorld +0x3ef, hkpMotion +0xd) halve the sleep window (0.8 s -> 0.4 s),
    # while hkSolveConstraints applies per-step slow-body damping
    # (hkpWorld +0x314 + i*0x20 + 8) twice as often and zeros velocities below the
    # 30 fps cutoff (+0xc). Pace both counters to 30 Hz console steps via a per-world
    # table in the state page (+0x340, 8 x 128-byte slots) and scale each class by
    # powf(mult, r) and sleep * r from the live VFR ratio (<= 30 fps stays bit-exact).
    # Shared helper: input x8 = hkpWorld *; output w9 = tick (0 or 1); preserves all
    # other non-platform GPRs, q0..q31 and NZCV (x18 untouched per Darwin ABI).
    # Assembled and verified with clang -target arm64-apple-macos.
    havok_tick = here()
    for w in (
        0xd10b43ff, 0xa9007bfd, 0x910003fd, 0xa90107e0, 0xa9020fe2, 0xa90317e4, 0xa9041fe6, 0xa9052be8,
        0xa90633eb, 0xa9073bed, 0xa90843ef, 0xa9094ff1, 0xa90a57f4, 0xa90b5ff6, 0xd53b420a, 0xa90c2bf8,
        0xad0687e0, 0xad078fe2, 0xad0897e4, 0xad099fe6, 0xad0aa7e8, 0xad0bafea, 0xad0cb7ec, 0xad0dbfee,
        0xad0ec7f0, 0xad0fcff2, 0xad10d7f4, 0xad11dff6, 0xad12e7f8, 0xad13effa, 0xad14f7fc, 0xad15fffe,
        0xaa0803f4, 0xb4000ab4,
        'adrp_state',
        0x910d0273, 0x52800115, 0xc8dffe6a, 0xeb14015f, 0x540001c0, 0xb500012a, 0xc85ffe6a, 0xb500008a,
        0xc80bfe74, 0x35ffffab, 0x14000008, 0xd5033f5f, 0xeb14015f, 0x540000a0, 0x91020273, 0x710006b5,
        0x54fffe41, 0x14000042, 0x1e2e1008, 0x1e2e1009,
        'adrp_vfr', 'ldr_vfr',
        0xb40000ea, 0xbd403d40, 0x1e202008, 0x5400008d, 0x1e292000, 0x5400004c, 0x1e204008, 0xbd401660,
        0x1e282800, 0x5297ceea, 0x72a7efea, 0x1e270141, 0x1e212000, 0x1a9fb7f6, 0x34000096, 0x1e293800,
        0x2f00e402, 0x1e224800, 0xbd001660, 0x9100426a, 0x889ffd56, 0x910ac28b, 0xf940066c, 0xeb0b019f,
        0x54000060, 0x9100226a, 0xc89ffd4b, 0xbd401a6a, 0x52800015, 0x910c7297, 0x91008278, 0xf94002ea,
        0x1e202148, 0x54000080, 0xf9401b0b, 0xeb0b015f, 0x54000060, 0xf900030a, 0x14000003, 0x1e2a2100,
        0x540001a0, 0x2d402f00, 0x1e292100, 0x54000100, 0x1e28096b, 0x1e292000, 0x540000a0, 0x1e202008,
        0x5400006d, 0x1e204101,
        'bl_powf',
        0x2d002ee0, 0x2d062f00, 0x910082f7, 0x91002318, 0x110006b5, 0x71001abf, 0x54fffccb, 0xbd001a68,
        0x2a1603e9, 0x14000002, 0x52800029, 0xad55fffe, 0xad54f7fc, 0xad53effa, 0xad52e7f8, 0xad51dff6,
        0xad50d7f4, 0xad4fcff2, 0xad4ec7f0, 0xad4dbfee, 0xad4cb7ec, 0xad4bafea, 0xad4aa7e8, 0xad499fe6,
        0xad4897e4, 0xad478fe2, 0xad4687e0, 0xa94c2bf8, 0xd51b420a, 0xa94b5ff6, 0xa94a57f4, 0xa9494ff1,
        0xa94843ef, 0xa9473bed, 0xa94633eb, 0xa9452be8, 0xa9441fe6, 0xa94317e4, 0xa9420fe2, 0xa94107e0,
        0xa9407bfd, 0x910b43ff, 0xd65f03c0,
    ):
        if w == 'adrp_state': emit(ADRP(19, here(), state))
        elif w == 'adrp_vfr': emit(ADRP(10, here(), vfr))
        elif w == 'ldr_vfr': emit(LDRX(10, 10, (vfr & 0xfff) // 8))
        elif w == 'bl_powf': emit(BL(here(), ctx.base + f['powf']))
        else: emit(w)
    for owner, why in (
        ('world_st', 'Havok ST world step: pace deactivation counter at 30 Hz and scale slow-body classes'),
        ('world_mt', 'Havok MT world step: pace deactivation counter at 30 Hz and scale slow-body classes'),
    ):
        off, orig_ldrb, skip_off = f[owner]
        site = owners[owner] + off
        words(site, orig_ldrb)
        start = here()
        emit(0xa9bf7bf0)                  # stp x16, x30, [sp, #-16]!
        emit(BL(here(), havok_tick))      # w9 = tick (0 or 1)
        emit(0xa8c17bf0)                  # ldp x16, x30, [sp], #16
        emit(0x35000049)                  # cbnz w9, .+8
        emit(B(here(), site + skip_off))  # tick == 0 -> skip world deactivation counter
        emit(orig_ldrb)                   # original ldrb w10, [x8, #0x3ef]
        emit(B(here(), site + 4))
        ctx.put(site, [B(site, start)], why)
    for owner, why in (
        ('body_free', 'Havok unconstrained body step: pace deactivation check to world 30 Hz tick'),
        ('body_constr', 'Havok constrained body step: pace deactivation check to world 30 Hz tick'),
    ):
        off, orig_ldrb, load_x8, skip_off = f[owner]
        site = owners[owner] + off
        words(site, orig_ldrb)
        start = here()
        for w in (
            load_x8,                      # ldur/ldr x8, [x29/sp, #...] (hkpSolverInfo *) before sp changes
            0xa9bf2fea,                   # stp x10, x11, [sp, #-16]!
            0xb40001e8,                   # cbz x8, run_check (+15 insns)
            'adrp_state',                 # adrp x9, state
            0x910d0129, 0x5280010b,       # add x9, x9, #0x340; mov w11, #8
            0xf940052a, 0xcb08014a, 0xb40000aa, 0x91020129, 0x5100056b, 0x35ffff6b, 0x14000005,
            0xb940112a, 0x3500006a, 0xa8c12fea, 'b_skip',
            0xa8c12fea, orig_ldrb, 'b_back',
        ):
            if w == 'adrp_state': emit(ADRP(9, here(), state))
            elif w == 'b_skip': emit(B(here(), site + skip_off))
            elif w == 'b_back': emit(B(here(), site + 4))
            else: emit(w)
        ctx.put(site, [B(site, start)], why)


_reviewed_190 = {
    'vfr': 0xd6d0b8,
    'powf': 0x479768,
    'gpu_cuts': [(0x144, 0xb40000c0, 0x14000003), (0x19c, 0xb40000c0, 0x14000003)],
    'floor_cuts': [
        (0x100, 0x1e204160, 0x1e204140),
        (0x104, 0x71000b7f, 0x7100077f),
        (0x050, 0x52800078, 0x52800058),
        (0x13c, 0x71000d1f, 0x7100091f),
        (0x188, 0x71000d3f, 0x7100093f),
    ],
    'setter_w0': 0xa9be7bfd,
    'update_w0': 0xa9be7bfd,
    'menu': (0x98, 0xbd400108, 8, 8),
    'world_st': (0x238, 0x394fbd0a, 0x54),
    'world_mt': (0x410, 0x394fbd0a, 0x54),
    'body_free': (0xb8c, 0x39403688, 0xf85883a8, 0x204),
    'body_constr': (0x74c, 0x39403748, 0xf9401fe8, 0x204),
}

MATCH_FRAME_STEP = {'main': [
    {'name': 'VFR frame step',
     'calls': '_ZN2nn2oe25TryPopNotificationMessageEPj',
     'others': ('update', 'interval_floor', 'setter', 'menu', 'world_st', 'world_mt', 'body_free', 'body_constr'),
     'find': find_clock, 'stub': clock_step, 'reviewed': [_reviewed_190]},   # 1.9.0
]}


def locate_render_scale(module):
    """Locate BotW's dynamic-resolution apply block via the uking_dynamic_resolution_ratio uniform string."""
    img, te, text = module.image, module.text_end, module.text
    needle = b'uking_dynamic_resolution_ratio\x00'
    pos = img.find(needle, te)
    if pos < 0 or img.find(needle, pos + 1) >= 0:
        raise MatchError('BotW render scale: expected unique uking_dynamic_resolution_ratio string')
    starts = sorted(module.functions)
    hits = []
    for i in range(len(text) - 1):
        if text[i] & 0x9f000000 != 0x90000000 or adrp_add_target(img, 4 * i) != pos:
            continue
        fn_start = _fn_of(starts, module.functions, 4 * i)
        if fn_start is None:
            continue
        fn = Function(module, fn_start, [])
        words = fn.words
        ref_i = (4 * i - fn_start) // 4
        # Scan backward inside the apply block for `ldrb wF, [xSelf, #0x280]; tbnz wF, #4, apply; b skip`.
        for k in range(ref_i - 1, max(0, ref_i - 64), -1):
            w_tbnz = words[k]
            if w_tbnz & 0xfff80000 != 0x37200000:   # tbnz wF, #4, apply
                continue
            wf = w_tbnz & 31
            w_ldrb = words[k - 1]
            if w_ldrb & 0xfffffc1f != (0x394a0000 | wf):   # ldrb wF, [xSelf, #0x280]
                continue
            self_reg = (w_ldrb >> 5) & 31
            w_b = words[k + 1]
            if w_b & 0xfc000000 != 0x14000000:   # b skip_target
                continue
            apply_i = k + _signed((w_tbnz >> 5) & 0x3fff, 14)
            skip_i = (k + 1) + _signed(w_b & 0x3ffffff, 26)
            if not (k + 4 <= apply_i < ref_i < skip_i < len(words)):
                continue
            # Forced 0.5 / 0.75 selector between skip_site + 4 and apply_site gives scale_reg.
            forced = words[k + 2:apply_i]
            f05 = next((u & 31 for u in forced if u & 0xffffffe0 == 0x1e2c1000), None)
            f75 = next((u & 31 for u in forced if u & 0xffffffe0 == 0x1e2d1000), None)
            fcsels = [u for u in forced if f05 is not None and f75 is not None
                      and u & 0xffffffe0 == (0x1e200c00 | (f05 << 16) | (f75 << 5))]
            if len(fcsels) != 1:
                continue
            scale_reg = fcsels[0] & 31
            if not (8 <= scale_reg <= 15):
                continue
            # Clear bit 4 of [xSelf, #0x280] right before skip_target.
            tail = words[max(ref_i, skip_i - 4):skip_i]
            if not any(u & 0xffffffe0 == (0xb9028000 | (self_reg << 5)) for u in tail):
                continue
            # Confirm apply_site instruction is non-PC-relative, multiplies by s<scale_reg>, and x8/s0/s1 are dead.
            orig = int(words[apply_i])
            if _pc_relative(orig):
                continue
            if not any(u & 0xffe0fc00 == 0x1e200800 and (((u >> 5) & 31) == scale_reg or ((u >> 16) & 31) == scale_reg)
                       for u in words[apply_i + 1:min(len(words), apply_i + 5)]):
                continue
            apply_addr, skip_addr = fn_start + 4 * apply_i, fn_start + 4 * skip_i
            if not (_overwrites_reg(module, apply_addr, {'x8', 'w8'})
                    and _overwrites_reg(module, skip_addr, {'x8', 'w8'})):
                continue
            if not (_reg_dead_before_read(fn, apply_i + 1, {'s0', 'd0', 'q0', 'v0'})
                    and _reg_dead_before_read(fn, apply_i + 1, {'s1', 'd1', 'q1', 'v1'})):
                continue
            hits.append((fn_start, {
                'apply': 4 * apply_i,
                'skip': 4 * (k + 1),
                'skip_target': 4 * skip_i,
                'orig': orig,
                'scale_reg': scale_reg,
            }))
            break
    if len(hits) != 1:
        raise MatchError(f'BotW render scale: found {len(hits)} dynamic-resolution apply blocks (need 1)')
    return hits[0]


def render_step(ctx):
    if not ctx.state:
        return
    here, emit, fs_site, fs_put, FS_STATE_OFF = ctx.here, ctx.emit, ctx.site, ctx.put, ctx.state
    f = ctx.found
    apply_site = ctx.base + f['apply']
    skip_site = ctx.base + f['skip']
    skip_target = ctx.base + f['skip_target']
    orig, scale_reg = f['orig'], f['scale_reg']
    # Render scale (state +0x10, float written by the loader: DM_RENDER_SCALE, 1.0 by default; independent of the frame step).
    # The dynamic-resolution method keeps its scale in s<scale_reg> (0.8-1.0 rounded to 0.05 steps, or forced 0.75/0.5)
    # and applies it from apply_site to each view's scale and uking_dynamic_resolution_ratio. Setting s<scale_reg> there
    # keeps every consumer consistent; when the host factor != 1.0, skip_site enters the apply block every frame so the
    # factor holds with dynamic resolution off too. Factors above 1.0 are refused by the loader. x8, s0, s1 and flags are dead.
    fs_site(apply_site, struct.pack('<I', orig).hex())
    fs_site(skip_site, struct.pack('<I', B(skip_site, skip_target)).hex())
    apply = here(); emit(ADRP(8, here(), FS_STATE_OFF))
    for w in (0xbd401100,                  # ldr s0,[x8,#0x10]      render scale
              0x1e202008,                  # fcmp s0,#0.0
              0x540000ad,                  # b.le orig (+5)         not set
              0x1e2e1001,                  # fmov s1,#1.0
              0x1e212000,                  # fcmp s0,s1
              0x54000040,                  # b.eq orig (+2)         1.0: the game's own scale
              0x1e204000 | scale_reg,      # fmov s<scale_reg>,s0   the host's scale
              orig):                       # original apply_site instruction
        emit(w)
    emit(B(here(), apply_site + 4))
    fs_put(apply_site, [B(apply_site, apply)], '3D view scale = the host render scale (1.0 = the game\'s dynamic resolution)')
    ctx.render_scale = 1
    start = here(); emit(ADRP(8, here(), FS_STATE_OFF))
    for w in (0xb9401108,   # ldr w8,[x8,#0x10]      render scale (float bits)
              0x34000088,   # cbz w8,skip (+4)       not set
              0x52091908,   # eor w8,w8,#0x3f800000
              0x34000048):  # cbz w8,skip (+2)       1.0
        emit(w)
    emit(B(here(), apply_site)); emit(B(here(), skip_target))   # apply the host's scale; skip: the original branch
    fs_put(skip_site, [B(skip_site, start)], 'scale apply block taken every frame when the host render scale is not 1.0')


MATCH_STUBS = {'main': [
    {'name': 'render scale',
     'locate': locate_render_scale,
     'anchor': 'references uking_dynamic_resolution_ratio',
     'stub': render_step,
     'reviewed': [{'apply': 0x19c, 'skip': 0x188, 'skip_target': 0x26c, 'orig': 0xf940ae88, 'scale_reg': 8}]},   # 1.9.0
]}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': 'native interval controller and whole-vsync frame step', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': 'the native interval floor, ksys::VFR, menu repeat, and Havok deactivation pacing belong to this game\'s 60 fps frame step (no other supported 30->60 fps title on the drive shares Havok 2014\'s hkpWorld). The host supplies whole-vsync steps through the shared state page',
     'checked': '1.9.0 matches all 14 timing edits structurally (bit-exact with prior fingerprints); 1.0.0 fails closed; 0 false positives across 32 other local Switch mains'},
    {'what': 'render scale', 'now': 'game', 'goal': 'game', 'purpose': 'rendering',
     'why': "these stubs hook the game's dynamic-resolution apply block, anchored structurally on uking_dynamic_resolution_ratio",
     'checked': '1.9.0 matches both render-scale sites structurally (bit-exact with prior 1.9.0 fixed stubs); 1.0.0 fails closed; 0 false positives across 31 non-BotW local Switch mains (also matches BotW Switch 2 Edition)'},
]
