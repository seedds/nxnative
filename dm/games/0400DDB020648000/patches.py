import bisect
import struct

from nso_asm import B, CBNZW, NOP
from nso_match import Function, MatchError, _relative, _signed

_ret_words = (0xd65f03c0, 0xd65f0bff, 0xd65f0fff)   # ret, retaa, retab


def _enclosing_fn(starts, functions, addr):
    idx = bisect.bisect_right(starts, addr) - 1
    if idx < 0:
        return None
    start = starts[idx]
    return start if start <= addr < functions[start] else None


def _branch_target(pc, word):
    """Target address of a direct non-link branch, or None (calls bl return None)."""
    if (word & 0xfc000000) == 0x94000000:   # bl
        return None
    rel = _relative(word)
    return pc + rel[1] if rel else None


def _reg_names(reg):
    return (f'x{reg}', f'w{reg}')


def _reg_written(ins, reg):
    _, writes = ins.regs_access()
    names = _reg_names(reg)
    return any(ins.reg_name(r) in names for r in writes)


def _reg_read(ins, reg):
    reads, _ = ins.regs_access()
    names = _reg_names(reg)
    return any(ins.reg_name(r) in names for r in reads)


def _dead_after_reserve(fn, idx, rt):
    """True when the swpal output register rt is dead after fn.words[idx]."""
    if rt == 31:
        return True
    if rt >= 19:
        return False
    decoded = fn._decoded()
    for j in range(idx + 1, len(decoded)):
        ins = decoded[j]
        w = fn.words[j]
        if (w & 0xfc000000) == 0x94000000 or ins.mnemonic == 'blr':
            return 8 <= rt <= 18   # caller-saved temp clobbered by call; argument regs x0..x7 are read by callee
        if _branch_target(ins.address, w) is not None or ins.mnemonic in ('br', 'ret', 'retaa', 'retab'):
            return False
        if _reg_read(ins, rt):
            return False
        if _reg_written(ins, rt):
            return True
    return False


def _find_mov_imm_before(fn, decoded, idx, rs, mov_word):
    """True when mov_word (mov wRs, #1 or #-1) sets wRs 1..3 words before idx without clobbering it."""
    for k in range(idx - 1, max(-1, idx - 4), -1):
        if fn.words[k] == mov_word:
            return True
        if _branch_target(decoded[k].address, fn.words[k]) is not None or (fn.words[k] & 0xfc000000) == 0x94000000:
            return False
        if _reg_written(decoded[k], rs):
            return False
    return False


def _match_shader_cache_fn(module, start):
    """Verify REDengine 4's shader-cache loader at start and return its relative sites and registers, or None."""
    fn = Function(module, start, [])
    ws = fn.words
    n = len(ws)
    if n < 32 or n > 0x400:
        return None
    try:
        decoded = fn._decoded()
    except MatchError:
        return None

    # 1. Locate the unique reserve (mov #1; swpal; stlrb unlock) and rollback (mov #-1; swpal) on one callee-saved ref_reg.
    reserves, rollbacks = [], []
    for i, w in enumerate(ws):
        if (w & 0xffe0fc00) != 0xb8e08000:   # swpal wS, wT, [xN]
            continue
        rs, rn, rt = (w >> 16) & 31, (w >> 5) & 31, w & 31
        if rs == 31 or not 19 <= rn <= 28:
            continue
        if _find_mov_imm_before(fn, decoded, i, rs, 0x52800020 | rs):   # mov wS, #1
            if any((ws[j] & 0xfffffc1f) == 0x089ffc1f for j in range(i + 1, min(n, i + 4))):   # stlrb wzr, [xLock]
                reserves.append((i, rn, rt))
        elif _find_mov_imm_before(fn, decoded, i, rs, 0x12800000 | rs):   # mov wS, #-1
            rollbacks.append((i, rn))
    if len(reserves) != 1 or len(rollbacks) != 1:
        return None
    res_i, ref_reg, res_rt = reserves[0]
    rb_i, rb_reg = rollbacks[0]
    if ref_reg != rb_reg or not res_i < rb_i:
        return None

    # 2. Verify the lookup loop before reserve acquire-loads the refcount, skips nonpositive entries, and increments via casal.
    has_lookup = False
    has_casal = False
    for i in range(res_i):
        w = ws[i]
        if (w & 0xffe0fc00) == 0x88e0fc00:   # casal wS, wT, [xN]
            has_casal = True
        if i + 2 < res_i and (w & 0xfffffc00) == 0xb8bfc000:   # ldapr wL, [xN]
            rl = w & 31
            if ws[i + 1] == (0x7100041f | (rl << 5)) and (ws[i + 2] & 0xff00001f) == 0x5400000b:   # cmp wL, #1; b.lt
                has_lookup = True
    if not (has_lookup and has_casal):
        return None

    # 3. Locate the unique mode dispatch (cmp wM, #2; b.eq compute; cbnz wM, return_handle) between reserve and rollback.
    dispatches = []
    for i in range(res_i + 1, rb_i - 2):
        w0, w1, w2 = ws[i], ws[i + 1], ws[i + 2]
        if (w0 & 0xfffffc1f) != 0x7100081f:   # cmp wM, #2
            continue
        mode_reg = (w0 >> 5) & 31
        if mode_reg == 31 or mode_reg == ref_reg:
            continue
        if (w1 & 0xff00001f) != 0x54000000:   # b.eq compute_block
            continue
        if (w2 & 0xff00001f) != (0x35000000 | mode_reg):   # cbnz wM, return_handle
            continue
        comp_addr = start + 4 * (i + 1) + _signed((w1 >> 5) & 0x7ffff, 19) * 4
        ret_addr = start + 4 * (i + 2) + _signed((w2 >> 5) & 0x7ffff, 19) * 4
        if start <= comp_addr < fn.end and start <= ret_addr < fn.end:
            dispatches.append((i + 2, mode_reg, (comp_addr - start) // 4, (ret_addr - start) // 4))
    if len(dispatches) != 1:
        return None
    typed_i, mode_reg, comp_i, ret_i = dispatches[0]
    if not (res_i < typed_i < rb_i < ret_i < comp_i < n):
        return None

    # 4. Locate finish_regular: sole unconditional b return_handle between finish_typed and rollback.
    ret_addr = start + 4 * ret_i
    reg_exits = [
        i for i in range(typed_i + 1, rb_i)
        if (ws[i] & 0xfc000000) == 0x14000000 and _branch_target(start + 4 * i, ws[i]) == ret_addr
    ]
    if len(reg_exits) != 1:
        return None
    reg_i = reg_exits[0]

    # 5. Locate finish_compute at the end of the straight-line compute block.
    comp_end_i = n - 1
    if (ws[comp_end_i] & 0xfc000000) != 0x14000000 or _branch_target(start + 4 * comp_end_i, ws[comp_end_i]) != ret_addr:
        return None
    for i in range(comp_i, comp_end_i):
        if _branch_target(start + 4 * i, ws[i]) is not None or decoded[i].mnemonic in ('br', 'ret', 'retaa', 'retab'):
            return None

    # 6. Verify branch targets and control-flow isolation across reserve, typed, regular, compute, and rollback.
    targets = fn.branch_targets()
    if (start + 4 * res_i) in targets or (start + 4 * typed_i) in targets:
        return None
    comp_addr = start + 4 * comp_i
    for i in range(n):
        if i == typed_i - 1:
            continue
        tgt = _branch_target(start + 4 * i, ws[i])
        if tgt is not None and comp_addr <= tgt < fn.end:
            return None
    if not _dead_after_reserve(fn, res_i, res_rt):
        return None

    # Verify ref_reg is preserved on every initialization path and no other path exits to return_handle or returns early.
    for lo, hi in ((res_i + 1, rb_i), (comp_i, comp_end_i)):
        for i in range(lo, hi):
            if _reg_written(decoded[i], ref_reg):
                return None
            if decoded[i].mnemonic in ('br', 'ret', 'retaa', 'retab'):
                return None
            if i not in (typed_i, reg_i):
                tgt = _branch_target(start + 4 * i, ws[i])
                if tgt == ret_addr:
                    return None
    rb_addr = start + 4 * rb_i
    for i in range(rb_i, ret_i):
        if decoded[i].mnemonic in ('br', 'ret', 'retaa', 'retab'):
            return None
        tgt = _branch_target(start + 4 * i, ws[i])
        if tgt is not None and not rb_addr <= tgt <= ret_addr:
            return None

    # 7. Verify straight-line epilogue at return_handle..compute_block and pick a dead caller-saved scratch register.
    if ws[comp_i - 1] not in _ret_words:
        return None
    for i in range(ret_i, comp_i - 1):
        if _branch_target(start + 4 * i, ws[i]) is not None or decoded[i].mnemonic in ('br', 'blr', 'ret', 'retaa', 'retab'):
            return None
    scratch_reg = None
    for cand in range(8, 16):
        if any(_reg_read(decoded[i], cand) for i in range(ret_i, comp_i - 1)):
            continue
        scratch_reg = cand
        break
    if scratch_reg is None:
        return None

    return {
        'reserve_off': 4 * res_i,
        'reserve_orig': struct.pack('<I', ws[res_i]).hex(),
        'finish_typed_off': 4 * typed_i,
        'finish_typed_orig': struct.pack('<I', ws[typed_i]).hex(),
        'finish_regular_off': 4 * reg_i,
        'finish_regular_orig': struct.pack('<I', ws[reg_i]).hex(),
        'finish_compute_off': 4 * comp_end_i,
        'finish_compute_orig': struct.pack('<I', ws[comp_end_i]).hex(),
        'return_handle_off': 4 * ret_i,
        'ref_reg': ref_reg,
        'mode_reg': mode_reg,
        'scratch_reg': scratch_reg,
    }


def locate_shader_cache_loader(module):
    """Locate REDengine 4's shader-cache loader structurally across Switch 2 builds."""
    starts = sorted(module.functions)
    raw = bytes(module.image[:module.text_end])
    seen, matches = set(), []
    pos = 0
    # Prefilter on `mov wR, #1` (0x52800020 | r, bytes 1..3 == 0x00 0x80 0x52) near a `swpal` reserve.
    while True:
        idx = raw.find(b'\x00\x80\x52', pos)
        if idx < 0:
            break
        pos = idx + 1
        off = idx - 1
        if off < 0 or off & 3 or off + 8 > module.text_end:
            continue
        w0 = struct.unpack_from('<I', raw, off)[0]
        if (w0 & 0xffffffe0) != 0x52800020 or (w0 & 31) == 31:
            continue
        rs = w0 & 31
        has_swpal = False
        for delta in (4, 8, 12):
            if off + delta + 4 <= module.text_end:
                w = struct.unpack_from('<I', raw, off + delta)[0]
                if (w & 0xffe0fc00) == 0xb8e08000 and ((w >> 16) & 31) == rs:
                    has_swpal = True
                    break
        if not has_swpal:
            continue
        fn_start = _enclosing_fn(starts, module.functions, off)
        if fn_start is None or fn_start in seen:
            continue
        seen.add(fn_start)
        got = _match_shader_cache_fn(module, fn_start)
        if got is not None:
            matches.append((fn_start, got))
    if len(matches) != 1:
        raise MatchError(f'{len(matches)} shader-cache loaders match (need exactly one)')
    return matches[0]


def publish_shader_after_initialization(ctx):
    # REDengine takes a slot off the free list under its cache lock, then fills
    # the shader record outside the lock. Keep its refcount nonpositive until
    # that work is complete. Cache lookups already skip nonpositive refcounts
    # and acquire-load the count before reading the record.
    f = ctx.found
    base = ctx.base
    reserve = base + f['reserve_off']
    finish_typed = base + f['finish_typed_off']
    finish_regular = base + f['finish_regular_off']
    finish_compute = base + f['finish_compute_off']
    return_handle = base + f['return_handle_off']
    ref_reg = f['ref_reg']
    mode_reg = f['mode_reg']
    scratch_reg = f['scratch_reg']
    for site, original in (
        (reserve, f['reserve_orig']),
        (finish_typed, f['finish_typed_orig']),
        (finish_regular, f['finish_regular_orig']),
        (finish_compute, f['finish_compute_orig']),
    ):
        ctx.site(site, original)

    publish = ctx.here()
    ctx.emit(0x52800020 | scratch_reg)                          # mov w<scratch>, #1
    ctx.emit(0x889FFC00 | (ref_reg << 5) | scratch_reg)         # stlr w<scratch>, [x<ref>], paired with the lookup's ldapr
    ctx.emit(B(ctx.here(), return_handle))

    typed = ctx.here()
    ctx.emit(CBNZW(mode_reg, typed, publish))                   # loader modes with no more setup
    ctx.emit(B(ctx.here(), finish_typed + 4))                   # mode zero still has metadata to fill

    # Cache hits and failures retain their original exits. Two misses for the
    # same key can reserve separate entries, as in the original miss path.
    ctx.put(reserve, [NOP], 'shader cache: keep reserved entry private')
    ctx.put(finish_typed, [B(finish_typed, typed)], 'shader cache: publish after fast load')
    ctx.put(finish_regular, [B(finish_regular, publish)], 'shader cache: publish after metadata load')
    ctx.put(finish_compute, [B(finish_compute, publish)], 'shader cache: publish after compute program initialization')


MATCH_STUBS = {'main': [
    {'name': 'Publish shader-cache references after initialization',
     'anchor': 'the unique shader-cache loader with atomic reserve/rollback and three load exits',
     'locate': locate_shader_cache_loader,
     'stub': publish_shader_after_initialization,
     'reviewed': [
         {  # v262144 (afd670b6..., main+0x84dbe0)
             'reserve_off': 0x150, 'reserve_orig': '6983e9b8',
             'finish_typed_off': 0x2f8, 'finish_typed_orig': '8a0d0035',
             'finish_regular_off': 0x404, 'finish_regular_orig': '29000014',
             'finish_compute_off': 0x574, 'finish_compute_orig': 'cdffff17',
             'return_handle_off': 0x4a8, 'ref_reg': 27, 'mode_reg': 10, 'scratch_reg': 8,
         },
         {  # v0 base (36c60f76..., main+0x84ae20)
             'reserve_off': 0x150, 'reserve_orig': '6983e9b8',
             'finish_typed_off': 0x2f8, 'finish_typed_orig': 'aa090035',
             'finish_regular_off': 0x388, 'finish_regular_orig': '29000014',
             'finish_compute_off': 0x4f8, 'finish_compute_orig': 'cdffff17',
             'return_handle_off': 0x42c, 'ref_reg': 27, 'mode_reg': 10, 'scratch_reg': 8,
         },
     ]},
]}

BINDING = [
    {'what': 'Publish shader-cache references after initialization',
     'now': 'game', 'goal': 'engine', 'purpose': 'race',
     'why': 'REDengine publishes a positive reference count while the shader record is still being filled. A second worker can acquire the half-initialized record.',
     'blocked': 'only Switch 2 Cyberpunk 2077 builds (v0 and v262144) verified so far',
     'checked': 'v0 (main+0x84ae20) and v262144 (main+0x84dbe0) structural match and rewrite parity verified offline; v262144 Mac builds previously verified engine record read before publication, original SDK shader-control access, and all loader return paths'},
]
