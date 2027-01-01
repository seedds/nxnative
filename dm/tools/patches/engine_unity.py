"""Unity engine-wide rewriter patches (2018 ThreadedStreamBuffer, 6000 FMOD double-start, 2019.3 SRP cleanup)."""

import struct

import nso_asm
from nso_match import MatchError, _relative, _signed, adrp_add_target, locator_searches


def locate_unity_2018_threaded_stream_buffer(module):
    """Locate Unity 2018 ThreadedStreamBuffer's four handshake functions structurally across Unity 2018.1/2018.3/2018.4 variants, whatever registers and stack slots the compiler chose."""
    img = module.image
    fn_of, _ = locator_searches(module)

    def words(at, n):
        return struct.unpack_from(f'<{n}I', img, at) if at + 4 * n <= module.text_end else (0,) * n

    def store_release(at):
        """add xA, xB, #off; stlr wV, [xA] at `at` → (xB, off)"""
        add, stlr = words(at, 2)
        if add & 0xffc00000 == 0x91000000 and stlr & 0xfffffc00 == 0x889ffc00 and stlr >> 5 & 31 == add & 31:
            return add >> 5 & 31, add >> 10 & 0xfff
        return None

    # Each site by (word stored, word loaded): "add; stlr" followed at once by "add xC, xB, #off; ldr wD, [xC]" (direct), or by "cmp wN, #1; b.eq; ldr xC, [sp, #slot]; ldr wD, [xC]; cbz wD"
    # (tail: the flag's address comes from the stack).
    direct, tail = {}, {}
    pos = img.find(b'\x9f\x88', 0, module.text_end)
    while pos >= 0:
        p = pos - 6
        pos = img.find(b'\x9f\x88', pos + 1, module.text_end)
        if p < 0 or p % 4 or (stored := store_release(p)) is None or stored[1] not in (0x40, 0x80, 0xd8, 0x118):
            continue
        base, off = stored
        w2, w3, w4, w5, w6 = words(p + 8, 5)
        if w2 & 0xffc003e0 == 0x91000000 | base << 5 and w3 & 0xfffffc00 == 0xb9400000 and w3 >> 5 & 31 == w2 & 31:
            direct.setdefault((off, w2 >> 10 & 0xfff), []).append(p + 12)
        elif (w2 & 0xfffffc1f == 0x7100041f and w3 & 0xff00001f == 0x54000000 and w4 & 0xffc003e0 == 0xf94003e0
              and w5 & 0xfffffc00 == 0xb9400000 and w5 >> 5 & 31 == w4 & 31 and w6 & 0xff00001f == 0x34000000 | w5 & 31):
            tail.setdefault(off, []).append(p + 20)

    def sleep(name, stored, loaded):
        # A side going to sleep spins about 1,000 times first (cmp #999 or #1000), then sets its flag and loads the other side's position again.
        hits = direct.get((stored, loaded), [])
        fn = fn_of(hits[0]) if len(hits) == 1 else None
        if fn is None:
            raise MatchError(f'expected 1 Unity 2018 ThreadedStreamBuffer {name} sleep site, found {len(hits)}')
        if not any(words(q, 1)[0] & 0xfffffc1f in (0x710f9c1f, 0x710fa01f) for q in range(fn[0], hits[0], 4)):
            raise MatchError(f'ThreadedStreamBuffer {name} sleep missing spin limit check')
        return fn[0], hits

    def wake(name, stored, loaded):
        # A side that moved its position checks the other side's flag: two inline checks and one tail check in one function.
        by_fn = {}
        for at in direct.get((stored, loaded), []):
            if (fn := fn_of(at)) is not None:
                by_fn.setdefault(fn, []).append(at)
        cands = [(fn[0], sorted(sites + tails)) for fn, sites in by_fn.items()
                 for tails in [[at for at in tail.get(stored, []) if fn[0] <= at < fn[1]]] if len(sites) == 2 and len(tails) == 1]
        if len(cands) != 1:
            raise MatchError(f'expected 1 Unity 2018 ThreadedStreamBuffer {name}, found {len(cands)}')
        return cands[0]

    def cuts(found, why):
        start, sites = found
        out = []
        for at in sites:
            ldr = words(at, 1)[0]
            ldar = 0x88dffc00 | ldr & 0x3ff
            out.append((at - start, struct.pack('<I', ldr).hex(), struct.pack('<I', ldar).hex(), f'{why[0]}: ldr w{ldr & 31},[x{ldr >> 5 & 31}] → ldar ({why[1]})'))
        return start, out

    return [
        cuts(sleep('reader', 0x118, 0x80), ('stream reader going to sleep', 'write position after the store-release of "reader sleeping"')),
        cuts(wake('reader', 0x40, 0xd8), ('stream reader', '"writer sleeping" after the store-release of the read position')),
        cuts(wake('writer', 0x80, 0x118), ('stream writer', '"reader sleeping" after the store-release of the write position')),
        cuts(sleep('writer', 0xd8, 0x40), ('stream writer going to sleep', 'read position after the store-release of "writer sleeping"')),
    ]


_unity_fmod_double_start = 'Unity 6000.0 FMOD OutputAudioStream::init: drop duplicate OutputPolled::start'


def _is_x0_reg_setup(w):
    """True for `mov x0, xR` or `add/sub x0, xR, #imm` with a non-SP source register."""
    if (w & 0xffe0ffff) == 0xaa0003e0:
        return ((w >> 16) & 31) != 31
    if (w & 0xff80001f) in (0x91000000, 0xd1000000):
        return ((w >> 5) & 31) != 31
    return False


def _locate_unity_fmod_output_stream_double_start(module):
    """Locate Unity 6000.0's FMOD Switch 2 OutputAudioStream::init premature start sequence.

    Unity 6000.0's built-in FMOD Switch 2 backend calls GetOutputStreamState / StartOutputStream /
    OutputPolled::start inside OutputAudioStream::init() even though FMOD::SystemI::init() calls
    OutputAudioStream::startCallback() (which runs the same sequence) right afterward. That spawns
    two 'FMOD mixer thread's on the same OutputPolled object and shared mix buffer; Horizon masks
    the race by pinning both equal-priority threads to core 1, whereas concurrent Darwin pthreads
    race in OutputPolled::mixThread and drop ~50% of 1024-frame blocks in WriteOutputStream.
    Unity 6000.3 (Harvest Moon: Echoes of Teradea 6000.3.7f1) fixed this upstream by removing the
    7-instruction premature start block from OutputAudioStream::init().
    """
    open_sym = '_ZN2nn5audio16OpenOutputStreamEPNS0_16OutputStreamTypeEPvmRKNS0_15AudioDeviceNameERKNS0_12StreamFormatEi'
    state_sym = '_ZN2nn5audio20GetOutputStreamStateEPKNS0_16OutputStreamTypeE'
    start_sym = '_ZN2nn5audio17StartOutputStreamEPNS0_16OutputStreamTypeE'

    imports = set(module._import_slots().values())
    if not {open_sym, state_sym, start_sym}.issubset(imports):
        raise MatchError('not a polling OutputStream binary')

    start_callers = module.callers(start_sym)
    if len(start_callers) < 2:
        raise MatchError(f'expected at least 2 StartOutputStream callers, found {len(start_callers)}')

    ws = module.text
    plt_cache = {}

    def plt_name(target):
        if target not in plt_cache:
            plt_cache[target] = module._plt_import(target)
        return plt_cache[target]

    init_candidates = []
    cb_targets = set()

    for fn_start, start_offs in start_callers.items():
        fn_end = module.functions[fn_start]
        fn_size = fn_end - fn_start
        fn_i0 = fn_start // 4
        fn_n = fn_size // 4

        open_offs = []
        for idx in range(fn_n):
            w = ws[fn_i0 + idx]
            if (w & 0xfc000000) == 0x94000000:
                target = fn_start + idx * 4 + _signed(w & 0x3ffffff, 26) * 4
                if plt_name(target) == open_sym:
                    open_offs.append(idx * 4)

        for start_off in start_offs:
            if start_off < 16:
                continue
            k = start_off // 4
            w_state = ws[fn_i0 + k - 4]
            if (w_state & 0xfc000000) != 0x94000000:
                continue
            state_addr = fn_start + start_off - 16
            if plt_name(state_addr + _signed(w_state & 0x3ffffff, 26) * 4) != state_sym:
                continue
            if ws[fn_i0 + k - 3] != 0x7100041f:  # cmp w0, #1 (Stopped)
                continue
            if ws[fn_i0 + k - 2] != 0x54000061:  # b.ne +0xc
                continue
            if not _is_x0_reg_setup(ws[fn_i0 + k - 1]):
                continue

            if any(o < start_off - 16 for o in open_offs):
                if start_off + 12 >= fn_size:
                    continue
                if not _is_x0_reg_setup(ws[fn_i0 + k + 1]):
                    continue
                w_poll = ws[fn_i0 + k + 2]
                if (w_poll & 0xfc000000) != 0x94000000:
                    continue
                poll_addr = fn_start + start_off + 8
                poll_target = poll_addr + _signed(w_poll & 0x3ffffff, 26) * 4
                if poll_target not in module.functions or plt_name(poll_target) is not None:
                    continue
                if ws[fn_i0 + k + 3] != 0x2a1f03e0:  # mov w0, wzr (FMOD_OK)
                    continue
                # Reject if any branch outside [state_addr, poll_addr] targets the interior of the 7-word cut.
                interior = range(state_addr + 4, poll_addr + 4, 4)
                has_external_entry = False
                for idx in range(fn_n):
                    addr = fn_start + idx * 4
                    if state_addr <= addr <= poll_addr:
                        continue
                    rel = _relative(ws[fn_i0 + idx])
                    if rel is not None and (addr + rel[1]) in interior:
                        has_external_entry = True
                        break
                if has_external_entry:
                    continue
                init_candidates.append((fn_start, start_off - 16, poll_target))
            elif not open_offs:
                for step in range(1, min(13, fn_n - k)):
                    w = ws[fn_i0 + k + step]
                    if (w & 0x7c000000) == 0x14000000:  # b or bl
                        cb_target = fn_start + (k + step) * 4 + _signed(w & 0x3ffffff, 26) * 4
                        if cb_target in module.functions and plt_name(cb_target) is None:
                            cb_targets.add(cb_target)
                        break
                    if _relative(w) is not None or w in (0xd65f03c0, 0xd65f0bff, 0xd65f0fff) or (w & 0xfffffc1f) in (0xd61f0000, 0xd63f0000):
                        break

    matched = [(fn_start, state_off) for fn_start, state_off, poll_target in init_candidates if poll_target in cb_targets]
    if len(matched) != 1:
        raise MatchError(f'expected 1 Unity 6000.0 FMOD OutputAudioStream::init double start, found {len(matched)}')

    fn_start, state_off = matched[0]
    cut_addr = fn_start + state_off
    # Split at +20 (where the internal `b.ne +0xc` lands) so neither cut has an interior branch target.
    orig_stream = bytes(module.image[cut_addr:cut_addr + 20]).hex()
    orig_poll = bytes(module.image[cut_addr + 20:cut_addr + 28]).hex()
    return fn_start, [
        (state_off, orig_stream, '1f2003d5' * 5, _unity_fmod_double_start),
        (state_off + 20, orig_poll, '1f2003d5' * 2, _unity_fmod_double_start),
    ]


_unity_srp_recursive_str = b'Recursive rendering is not supported in SRP'


def _unity_direct_calls(module, start):
    """Return [(addr, target, kind)] for all direct b/bl instructions in unwind function `start`."""
    end = module.functions[start]
    words = module.text
    out = []
    for idx in range(start // 4, end // 4):
        w = words[idx]
        if (w & 0x7c000000) == 0x14000000:
            addr = idx * 4
            out.append((addr, addr + _signed(w & 0x3ffffff, 26) * 4, 'bl' if (w >> 31) else 'b'))
    return out


def _unity_direct_callers(module, target):
    """Return [(fn_start, call_addr, kind)] for every direct b/bl to `target`."""
    words = module.text
    out = []
    for fs, fe in module.functions.items():
        for idx in range(fs // 4, fe // 4):
            w = words[idx]
            if (w & 0x7c000000) == 0x14000000:
                addr = idx * 4
                if addr + _signed(w & 0x3ffffff, 26) * 4 == target:
                    out.append((fs, addr, 'bl' if (w >> 31) else 'b'))
    return out


def _unity_parse_base_wrapper(module, base, render_cameras):
    """Verify the Unity 2019.3 render-cameras wrapper and return (render_call_off, get_manager, release_renderers)."""
    end = module.functions[base]
    if not (0x20 <= end - base <= 0xc0):
        raise MatchError(f'Unity SRP wrapper {base:#x} has unexpected size {end - base:#x}')
    bls = [(addr, tgt) for addr, tgt, kind in _unity_direct_calls(module, base) if kind == 'bl']
    if len(bls) != 3 or bls[0][1] != render_cameras:
        raise MatchError(f'Unity SRP wrapper {base:#x} does not have the 3 expected bl calls')
    render_call, get_mgr_call, release_call = bls
    words = module.text
    # Before `bl render_cameras`, x0 must remain the caller's frame context and x1 must be saved to a callee-saved reg.
    saved_x1 = None
    for idx in range(base // 4, render_call[0] // 4):
        w = words[idx]
        if (w & 0xffe0ffe0) == 0xaa0003e0:  # mov xRd, xRm
            rd, rm = w & 31, (w >> 16) & 31
            if rd == 0 and rm != 0:
                raise MatchError(f'Unity SRP wrapper {base:#x} overwrites x0 before render_cameras')
            if rm == 1 and 19 <= rd <= 28:
                saved_x1 = rd
        elif (w & 0x1f) == 0 and (w & 0xffc003e0) not in (0xa90003e0, 0xa98003e0, 0xf90003e0) and (w & 0xffe00fe0) != 0xf8000fe0:
            raise MatchError(f'Unity SRP wrapper {base:#x} clobbers x0 before render_cameras')
    if saved_x1 is None:
        raise MatchError(f'Unity SRP wrapper {base:#x} does not save camera-list pointer x1')
    # Between get_manager and release_renderers: check count load `[xSavedX1, #0x10]` and `mov x2, xzr` before `bl release`.
    lo, hi = get_mgr_call[0] // 4 + 1, release_call[0] // 4
    has_cnt_load = any((words[i] & 0xffffffe0) == (0xf9400800 | (saved_x1 << 5)) for i in range(lo, hi))
    has_x2_zero = any(words[i] in (0xaa1f03e2, 0xd2800002, 0x2a1f03e2, 0x52800002) for i in range(max(lo, hi - 4), hi))
    if not (has_cnt_load and has_x2_zero):
        raise MatchError(f'Unity SRP wrapper {base:#x} missing camera-trim loop before release_renderers')
    return render_call[0] - base, get_mgr_call[1], release_call[1]


def _unity_parse_cleanup_frame(module, cleanup, release_renderers):
    """Derive (arr_off, cnt_off, free_cull_results) from Unity's cleanup_frame function."""
    end = module.functions[cleanup]
    words = module.text
    lo, hi = cleanup // 4, end // 4
    ctx_regs = {0: 0}
    imm_vals = {}
    loaded_ctx_offs = set()
    hits = []
    for idx in range(lo, hi):
        w = words[idx]
        if (w & 0xfffffc00) == 0xf9400000:  # ldr xRt, [xRn]
            rt, rn = w & 31, (w >> 5) & 31
            if rn in ctx_regs:
                loaded_ctx_offs.add(ctx_regs[rn])
            ctx_regs.pop(rt, None)
            imm_vals.pop(rt, None)
            continue
        if (w & 0x9f000000) == 0x90000000:  # adrp xRd, page
            rd = w & 31
            ctx_regs.pop(rd, None)
            imm_vals.pop(rd, None)
            continue
        if (w & 0xffe0ffe0) == 0xaa0003e0:  # mov xRd, xRm
            rd, rm = w & 31, (w >> 16) & 31
            if rd != 31:
                if rm in ctx_regs:
                    ctx_regs[rd] = ctx_regs[rm]
                else:
                    ctx_regs.pop(rd, None)
                imm_vals.pop(rd, None)
        elif (w & 0xff800000) == 0x52800000:  # movz wRd, #imm16{, lsl #16}
            rd = w & 31
            shift = ((w >> 21) & 3) * 16
            if rd != 31:
                imm_vals[rd] = ((w >> 5) & 0xffff) << shift
                ctx_regs.pop(rd, None)
        elif (w & 0xff800000) == 0x72800000:  # movk wRd, #imm16, lsl #shift
            rd = w & 31
            shift = ((w >> 21) & 3) * 16
            if rd in imm_vals:
                imm_vals[rd] = (imm_vals[rd] & ~(0xffff << shift)) | (((w >> 5) & 0xffff) << shift)
        elif (w & 0xff20fc00) == 0x8b000000:  # add xRd, xRn, xRm (unshifted)
            rd, rn, rm = w & 31, (w >> 5) & 31, (w >> 16) & 31
            if rd != 31:
                if rn in ctx_regs and rm in imm_vals:
                    ctx_regs[rd] = ctx_regs[rn] + imm_vals[rm]
                elif rm in ctx_regs and rn in imm_vals:
                    ctx_regs[rd] = ctx_regs[rm] + imm_vals[rn]
                else:
                    ctx_regs.pop(rd, None)
                imm_vals.pop(rd, None)
        elif (w & 0xff800000) == 0x91000000:  # add xRd, xRn, #imm12{, lsl #12}
            rd, rn = w & 31, (w >> 5) & 31
            if rd != 31:
                if rn != 31 and rn in ctx_regs:
                    imm = ((w >> 10) & 0xfff) << (12 if (w >> 22) & 1 else 0)
                    ctx_regs[rd] = ctx_regs[rn] + imm
                else:
                    ctx_regs.pop(rd, None)
                imm_vals.pop(rd, None)
        elif (w & 0xfc000000) == 0x94000000:  # bl
            tgt = idx * 4 + _signed(w & 0x3ffffff, 26) * 4
            if tgt == release_renderers:
                for j in range(idx + 1, min(hi, idx + 8)):
                    wj = words[j]
                    if (wj & 0xfc000000) == 0x94000000:
                        fcr = j * 4 + _signed(wj & 0x3ffffff, 26) * 4
                        if fcr in module.functions and j >= lo + 2:
                            w_arr, w_elem = words[j - 2], words[j - 1]
                            if (w_arr & 0xfffffc00) == 0xf9400000 and (w_elem & 0xffe04c1f) == 0xf8604800:
                                arr_ptr_reg, arr_reg = w_arr & 31, (w_arr >> 5) & 31
                                if ((w_elem >> 5) & 31) == arr_ptr_reg and arr_reg in ctx_regs:
                                    hits.append((ctx_regs[arr_reg], fcr))
                        break
                    if (wj & 0x7c000000) == 0x14000000 or (wj & 0xfe000000) == 0x54000000 or (wj & 0x7e000000) == 0x34000000:
                        break
            ctx_regs = {r: off for r, off in ctx_regs.items() if 19 <= r <= 28}
            imm_vals.clear()

    if len(hits) != 1:
        raise MatchError(f'Unity cleanup_frame {cleanup:#x}: expected 1 cull-results free site, found {len(hits)}')
    arr_off, free_cull_results = hits[0]
    cnt_off = arr_off + 0x10
    if cnt_off not in loaded_ctx_offs:
        raise MatchError(f'Unity cleanup_frame {cleanup:#x}: missing results-count load at +{cnt_off:#x}')
    page = arr_off & ~0xfff
    if arr_off <= 0 or arr_off % 8 != 0 or page > 0xfff000 or cnt_off - page > 0x7ff8:
        raise MatchError(f'Unity cleanup_frame {cleanup:#x}: unencodable results offsets {arr_off:#x}/{cnt_off:#x}')
    return arr_off, cnt_off, free_cull_results


def _unity_verify_cull_wait_chain(module, free_cull_results):
    """Walk free_cull_results -> destroy_cull_state -> wait_for_culling and verify the fence-drain pairs."""
    f_end = module.functions[free_cull_results]
    if not (0x20 <= f_end - free_cull_results <= 0x100):
        raise MatchError(f'Unity free_cull_results {free_cull_results:#x} has unexpected size {f_end - free_cull_results:#x}')
    words = module.text
    f_lo, f_hi = free_cull_results // 4, f_end // 4
    if (words[f_lo] & 0xff00001f) != 0xb4000000:  # cbz x0, ret
        raise MatchError(f'Unity free_cull_results {free_cull_results:#x} missing null guard')
    saved = None
    for idx in range(f_lo + 1, min(f_hi, f_lo + 8)):
        w = words[idx]
        if (w & 0xffe0ffe0) == 0xaa0003e0 and ((w >> 16) & 31) == 0 and 19 <= (w & 31) <= 28:
            saved = w & 31
            break
    if saved is None:
        raise MatchError(f'Unity free_cull_results {free_cull_results:#x} does not save x0')
    mov_x0_saved = 0xaa0003e0 | (saved << 16)
    destroy_hits = []
    for idx in range(f_lo + 1, f_hi):
        w = words[idx]
        if (w & 0xfc000000) == 0x94000000 and any(words[k] == mov_x0_saved for k in range(max(f_lo, idx - 2), idx)):
            tgt = idx * 4 + _signed(w & 0x3ffffff, 26) * 4
            if tgt in module.functions:
                destroy_hits.append(tgt)
    if len(destroy_hits) != 1:
        raise MatchError(f'Unity free_cull_results {free_cull_results:#x}: expected 1 destroy_cull_state call, found {len(destroy_hits)}')
    destroy = destroy_hits[0]

    # Inside destroy_cull_state, the first bl receives unmodified x0 and is wait_for_culling.
    d_end = module.functions[destroy]
    d_lo, d_hi = destroy // 4, d_end // 4
    wait = None
    for idx in range(d_lo, min(d_hi, d_lo + 16)):
        w = words[idx]
        if (w & 0xfc000000) == 0x94000000:
            tgt = idx * 4 + _signed(w & 0x3ffffff, 26) * 4
            if tgt in module.functions:
                wait = tgt
            break
        if (w & 0xffe0ffe0) == 0xaa0003e0 and (w & 31) == 0 and ((w >> 16) & 31) != 0:
            break
    if wait is None:
        raise MatchError(f'Unity destroy_cull_state {destroy:#x}: missing initial wait_for_culling call')

    # Verify wait_for_culling drains >= 3 alternating (SyncFence(fence, 0), ClearFence(fence)) pairs.
    w_bls = [(addr, tgt) for addr, tgt, kind in _unity_direct_calls(module, wait) if kind == 'bl']
    if len(w_bls) < 6 or len(w_bls) % 2 != 0:
        raise MatchError(f'Unity wait_for_culling {wait:#x}: expected >=3 fence-drain pairs, found {len(w_bls)} calls')
    sync_fn, clear_fn = w_bls[0][1], w_bls[1][1]
    if sync_fn == clear_fn:
        raise MatchError(f'Unity wait_for_culling {wait:#x}: sync and clear callees are identical')
    for k, (addr, tgt) in enumerate(w_bls):
        if tgt != (sync_fn if k % 2 == 0 else clear_fn):
            raise MatchError(f'Unity wait_for_culling {wait:#x}: call {k} breaks alternating sync/clear pattern')
        if k % 2 == 0:
            cidx = addr // 4
            if not any(words[j] in (0x2a1f03e1, 0x52800001) for j in range(max(wait // 4, cidx - 3), cidx)):
                raise MatchError(f'Unity wait_for_culling {wait:#x}: sync call at {addr:#x} missing w1 = 0')
    return destroy, wait


def _locate_unity_renderer_cleanup(module):
    """Locate Unity 2019.3 SRP render-cameras wrapper, cleanup_frame layout, and cull-fence drain structurally."""
    pos = module.image.find(_unity_srp_recursive_str)
    if pos == -1 or module.image.find(_unity_srp_recursive_str, pos + 1) != -1:
        raise MatchError('Unity SRP recursive-rendering diagnostic string not found uniquely')
    rc_hits = []
    for s, e in module.functions.items():
        for a in range(s, e - 4, 4):
            if adrp_add_target(module.image, a) == pos:
                rc_hits.append(s)
                break
    if len(rc_hits) != 1:
        raise MatchError(f'expected 1 Unity SRP render_cameras function, found {len(rc_hits)}')
    render_cameras = rc_hits[0]

    rc_callers = _unity_direct_callers(module, render_cameras)
    if len(rc_callers) != 1 or rc_callers[0][2] != 'bl':
        raise MatchError(f'expected 1 Unity SRP render_cameras wrapper caller, found {len(rc_callers)}')
    base = rc_callers[0][0]
    render_call_off, get_manager, release_renderers = _unity_parse_base_wrapper(module, base, render_cameras)

    base_callers = _unity_direct_callers(module, base)
    if not base_callers:
        raise MatchError(f'Unity SRP wrapper {base:#x} has no callers')
    post_callees = set()
    for fs, call_addr, _ in base_callers:
        for addr, tgt, kind in _unity_direct_calls(module, fs):
            if kind == 'bl' and addr > call_addr and tgt in module.functions:
                post_callees.add(tgt)
    cleanup_cands = []
    for cand in sorted(post_callees):
        targets = {tgt for _, tgt, kind in _unity_direct_calls(module, cand) if kind == 'bl'}
        if get_manager in targets and release_renderers in targets:
            cleanup_cands.append(cand)
    if len(cleanup_cands) != 1:
        raise MatchError(f'expected 1 Unity SRP cleanup_frame callee, found {len(cleanup_cands)}')
    cleanup_frame = cleanup_cands[0]

    arr_off, cnt_off, free_cull_results = _unity_parse_cleanup_frame(module, cleanup_frame, release_renderers)
    destroy_cull_state, wait_for_culling = _unity_verify_cull_wait_chain(module, free_cull_results)
    return (
        base,
        {'render_call_off': render_call_off, 'arr_off': arr_off, 'cnt_off': cnt_off},
        {
            'render cameras': render_cameras,
            'release renderers': release_renderers,
            'cleanup frame': cleanup_frame,
            'free cull results': free_cull_results,
            'destroy cull state': destroy_cull_state,
            'wait for culling': wait_for_culling,
        },
    )


def unity_wait_before_renderer_release(ctx):
    render = ctx.others['render cameras']
    release = ctx.others['release renderers']
    cleanup = ctx.others['cleanup frame']
    free_results = ctx.others['free cull results']
    destroy = ctx.others['destroy cull state']
    wait = ctx.others['wait for culling']
    if None in (render, release, cleanup, free_results, destroy, wait):
        return

    f = getattr(ctx, 'found', None) or {'render_call_off': 0x14, 'arr_off': 0x10138, 'cnt_off': 0x10148}
    site = ctx.base + f['render_call_off']
    arr_off, cnt_off = f['arr_off'], f['cnt_off']
    page = arr_off & ~0xfff
    arr_lo, cnt_lo = arr_off - page, cnt_off - page
    ctx.site(site, nso_asm.BL(site, render).to_bytes(4, 'little').hex())

    # Rendering queues culling jobs in this frame context. Drain the whole
    # results array before the first camera trim can release their renderers.
    entry = ctx.here()
    ctx.emit(nso_asm.STP_PRE(21, 30, 31, -32))
    ctx.emit(nso_asm.STP(22, 23, 31, 16))
    ctx.emit(nso_asm.ADDI(21, 0, page >> 12, sh=1))  # frame context + page
    ctx.emit(nso_asm.BL(ctx.here(), render))
    ctx.emit(nso_asm.LDRX(22, 21, arr_lo // 8))      # results array
    ctx.emit(nso_asm.LDRX(23, 21, cnt_lo // 8))      # results count
    ctx.emit(nso_asm.MOVX(21, 0))                    # preserve render call's return value
    loop = ctx.here()
    ctx.emit(nso_asm.CMPR(23, 31))
    ctx.emit(nso_asm.BEQ(ctx.here(), ctx.here() + 0x18))  # skip the five loop-body instructions
    ctx.emit(nso_asm.LDRX(0, 22))
    ctx.emit(nso_asm.BL(ctx.here(), wait))
    ctx.emit(nso_asm.ADDI(22, 22, 8))
    ctx.emit(nso_asm.SUBI(23, 23, 1))
    ctx.emit(nso_asm.B(ctx.here(), loop))
    ctx.emit(nso_asm.MOVX(0, 21))
    ctx.emit(nso_asm.LDP(22, 23, 31, 16))
    ctx.emit(nso_asm.LDP_POST(21, 30, 31, 32))
    ctx.emit(0xD65F03C0)  # ret
    ctx.put(site, [nso_asm.BL(site, entry)], 'Unity: join camera culling jobs before releasing renderer caches')
