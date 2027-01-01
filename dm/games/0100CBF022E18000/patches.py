# FrameLock_InitModule initializes channel 0 to two vsyncs and every other channel to one.
# Its maximum feeds the engine clock and NVN presentation. Change only the default;
# FrameLock_Request still controls explicit locks.
import bisect
import struct

from nso_match import Function, MatchError, _relative, _signed
from nso_syms import _read_symtab

default_frame_lock = 'Visual Concepts default frame lock 2 → 1 vsync'
_init_symbol = '_Z20FrameLock_InitModulev'


def _word_hex(word):
    return (word & 0xffffffff).to_bytes(4, 'little').hex()


def _lookup_exported_symbol(img, sym_name):
    """Return defined ELF64 dynamic symbol offsets matching sym_name, or [] if absent/stripped."""
    try:
        is32, symtab, strtab, n = _read_symtab(img)
    except (AssertionError, KeyError, ValueError, IndexError, struct.error):
        return []
    if is32:
        return []
    hits = []
    for i in range(1, n):
        pos = symtab + i * 24
        if pos + 24 > len(img):
            break
        name_off, _info, _other, shndx, value, _size = struct.unpack_from('<IBBHQQ', img, pos)
        if shndx == 0:
            continue
        end = img.find(b'\0', strtab + name_off)
        if end < 0:
            continue
        if img[strtab + name_off:end] == sym_name.encode('ascii'):
            hits.append(value)
    return hits


def _match_frame_lock_init(module, fn_start):
    """Verify FrameLock_InitModule's channel-table init + max-reduction body and return its cut."""
    fn = Function(module, fn_start, [])
    ws = fn.words
    if len(ws) < 20:
        return None
    # Tail-call `b <set_present_interval>` outside the function.
    if (ws[-1] & 0xfc000000) != 0x14000000:
        return None
    tail_tgt = fn.end - 4 + _signed(ws[-1] & 0x3ffffff, 26) * 4
    if fn_start <= tail_tgt < fn.end:
        return None

    # Find `mov xA, #0x100000001` (`0xb20003e0 | A`) and `mov xB, #0x200000000` (`0xd2c00040 | B`).
    ones_hits = [(i, w & 31) for i, w in enumerate(ws) if (w & 0xffffffe0) == 0xb20003e0 and (w & 31) != 31]
    twos_hits = [(i, w & 31) for i, w in enumerate(ws) if (w & 0xffffffe0) == 0xd2c00040 and (w & 31) != 31]
    if len(ones_hits) != 1 or len(twos_hits) != 1:
        return None
    ones_i, reg_a = ones_hits[0]
    twos_i, reg_b = twos_hits[0]
    if reg_a == reg_b:
        return None

    # Verify straight-line channel-table stores using reg_a (#0x100000001) and reg_b (#0x200000000):
    # `stp xB, xA, [xBase, #off]` plus `stp xA, xA, [xBase, #off2]` and `str xA, [xBase, #off3]`.
    targets = fn.branch_targets()
    init_lo = min(ones_i, twos_i)
    base_reg = None
    saw_pair_ba = False
    saw_pair_aa = False
    saw_str_a = False
    for j in range(init_lo + 1, min(init_lo + 16, len(ws))):
        if (fn_start + j * 4) in targets:
            break
        u = ws[j]
        if _relative(u) or (u & 0xfc000000) == 0x94000000 or u == 0xd65f03c0:
            break
        if (u & 0xffc00000) == 0xa9000000:  # stp xRt, xRt2, [xRn, #imm7*8]
            rt, rn, rt2 = u & 31, (u >> 5) & 31, (u >> 10) & 31
            if rt == reg_b and rt2 == reg_a:
                if base_reg is None:
                    base_reg = rn
                if rn == base_reg:
                    saw_pair_ba = True
            elif rt == reg_a and rt2 == reg_a:
                if base_reg is None:
                    base_reg = rn
                if rn == base_reg:
                    saw_pair_aa = True
        elif (u & 0xffc00000) == 0xf9000000 and (u & 31) == reg_a:  # str xA, [xRn, #imm]
            rn = (u >> 5) & 31
            if base_reg is None:
                base_reg = rn
            if rn == base_reg:
                saw_str_a = True
    if not (saw_pair_ba and saw_pair_aa and saw_str_a and base_reg not in (None, 31)):
        return None

    # Verify the channel-max reduction: >=6 `csel wD, wN, wM, gt`, `cmp wM, #1; csinc wM, wM, wzr, gt`,
    # and `csel w0, wM, wzr, eq` feeding the tail-call.
    gt_csels = sum(1 for u in ws if (u & 0xffe0fc00) == 0x1a80c000)
    if gt_csels < 6:
        return None
    clamp_regs = {
        (ws[k] >> 5) & 31
        for k in range(len(ws) - 1)
        if (ws[k] & 0xfffffc1f) == 0x7100041f
        and ws[k + 1] == (0x1a9fc400 | (((ws[k] >> 5) & 31) << 5) | ((ws[k] >> 5) & 31))
    }
    if not any((0x1a9f0000 | (r << 5)) in ws for r in clamp_regs):
        return None

    old_word = ws[twos_i]
    new_word = 0xd2c00020 | reg_b  # mov x<reg_b>, #0x100000000 (channel 0 = 1 vsync)
    return [(twos_i * 4, _word_hex(old_word), _word_hex(new_word), default_frame_lock)]


def _locate_default_frame_lock(module):
    """Locate FrameLock_InitModule via its exported symbol (or channel-init scan if stripped)."""
    img = module.image
    text_end = min(module.text_end, len(img))

    # 1. Primary anchor: exported C++ symbol `_Z20FrameLock_InitModulev`.
    sym_hits = _lookup_exported_symbol(img, _init_symbol)
    if len(sym_hits) > 1:
        raise MatchError(f'expected at most 1 {_init_symbol} symbol, found {len(sym_hits)}')
    if len(sym_hits) == 1:
        fn_start = sym_hits[0]
        if fn_start not in module.functions:
            raise MatchError(f'{_init_symbol} at {fn_start:#x} is not a verified unwind function')
        cuts = _match_frame_lock_init(module, fn_start)
        if cuts is None:
            raise MatchError(f'{_init_symbol} at {fn_start:#x} failed channel-table structural check')
        return fn_start, cuts

    # 2. Fallback structural scan when dynamic symbols are stripped.
    starts = sorted(module.functions)
    cand_fns = set()
    pos = 0
    while True:
        hit = img.find(b'\x00\xc0\xd2', pos, text_end)  # mov xB, #0x200000000 (0xd2c00040 | B)
        if hit < 0:
            break
        pos = hit + 1
        if hit % 4 != 1:
            continue
        at = hit - 1
        w = struct.unpack_from('<I', img, at)[0]
        if (w & 0xffffffe0) != 0xd2c00040:
            continue
        idx = bisect.bisect_right(starts, at) - 1
        if idx >= 0:
            fn_start = starts[idx]
            if fn_start <= at < module.functions[fn_start]:
                cand_fns.add(fn_start)

    matches = []
    for fn_start in sorted(cand_fns):
        cuts = _match_frame_lock_init(module, fn_start)
        if cuts is not None:
            matches.append((fn_start, cuts))
    if len(matches) != 1:
        raise MatchError(f'expected 1 FrameLock_InitModule, found {len(matches)}')
    return matches[0]


MATCH_CUTS = {'main': [{
    'name': default_frame_lock,
    'locate': _locate_default_frame_lock,
}]}

BINDING = [
    {'what': default_frame_lock, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'structural locator (exported _Z20FrameLock_InitModulev + channel-table/max-reduction verification and stripped fallback) verified with byte-identical rewrite parity on 1.00 (main+0xffa140) and 1.10 (main+0x1009350)',
     'why': 'the per-title default feeds both the engine clock and presentation, and the same function matches across builds'},
]
