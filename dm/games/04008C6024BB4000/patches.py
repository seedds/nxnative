import bisect
import struct

from nso_asm import B
from nso_match import Function, MatchError, adrp_add_target, _relative


name = 'native Performance mode default'
setting = b'uVisualFidelity:Display\0'


def _x10_dead_from(ins_list, addr_to_idx, start_idx):
    """Fail-closed forward check that x10/w10 is never read before clobber, call, or ret."""
    seen, stack = set(), [start_idx]
    while stack:
        idx = stack.pop()
        while 0 <= idx < len(ins_list):
            if idx in seen:
                break
            seen.add(idx)
            op = ins_list[idx]
            try:
                read, written = op.regs_access()
            except Exception as e:
                raise MatchError(f'Skyrim: cannot inspect registers at {op.address:#x}: {e}') from e
            if any(op.reg_name(r) in ('x10', 'w10') for r in read):
                return False
            if op.mnemonic in ('bl', 'blr', 'ret', 'retaa', 'retab', 'br'):
                break
            if any(op.reg_name(r) in ('x10', 'w10') for r in written):
                break
            w = struct.unpack_from('<I', op.bytes, 0)[0]
            br = _relative(w)
            if br:
                tgt = addr_to_idx.get(op.address + br[1])
                if tgt is None:
                    return False
                if (w & 0xfc000000) == 0x14000000:
                    idx = tgt
                    continue
                stack.append(tgt)
            idx += 1
            if idx == len(ins_list):
                return False
    return True


def _locate_performance_default(module):
    """Locate Skyrim AE's uVisualFidelity:Display default stores structurally."""
    img, text_end = module.image, module.text_end
    starts = sorted(module.functions)
    str_offs, pos = [], text_end
    while True:
        idx = img.find(setting, pos)
        if idx < 0:
            break
        str_offs.append(idx)
        pos = idx + 1
    if len(str_offs) != 1:
        raise MatchError(f'Skyrim: expected 1 {setting!r} string, found {len(str_offs)}')
    str_off = str_offs[0]

    refs = []
    for pc in range(0, text_end - 4, 4):
        if adrp_add_target(img, pc) == str_off:
            refs.append(pc)
    if len(refs) != 2:
        raise MatchError(f'Skyrim: expected 2 references to uVisualFidelity:Display, found {len(refs)}')

    fn_start = None
    for pc in refs:
        fi = bisect.bisect_right(starts, pc) - 1
        if fi < 0 or pc + 8 > module.functions[starts[fi]]:
            raise MatchError(f'Skyrim: uVisualFidelity:Display reference at {pc:#x} is outside unwind functions')
        if fn_start is None:
            fn_start = starts[fi]
        elif fn_start != starts[fi]:
            raise MatchError('Skyrim: uVisualFidelity:Display references span distinct functions')

    fn_end = module.functions[fn_start]
    fn = Function(module, fn_start, [])
    ins_list = fn._decoded()
    addr_to_idx = {op.address: i for i, op in enumerate(ins_list)}

    stores = []
    for pc in refs:
        w_add = struct.unpack_from('<I', img, pc + 4)[0]
        reg = w_add & 0x1f
        store_pc = None
        for q in range(pc + 8, min(fn_end - 4, pc + 36), 4):
            w = struct.unpack_from('<I', img, q)[0]
            if w == 0xb900091f:  # str wzr, [x8, #8]
                # Require an intervening store of the setting name register to [x8, #0x10].
                str_name = 0xf9000900 | reg  # str xR, [x8, #0x10]
                if any(struct.unpack_from('<I', img, k)[0] == str_name for k in range(pc + 8, q, 4)):
                    store_pc = q
                    break
        if store_pc is None:
            raise MatchError(f'Skyrim: missing str wzr, [x8, #8] after uVisualFidelity:Display at {pc:#x}')
        s_idx = addr_to_idx.get(store_pc)
        if s_idx is None or not _x10_dead_from(ins_list, addr_to_idx, s_idx + 1):
            raise MatchError(f'Skyrim: scratch w10 may be live after store at {store_pc:#x}')
        stores.append(store_pc - fn_start)

    return fn_start, tuple(stores)


def performance_default(ctx):
    # The constructor defaults to Visuals (0). The game's preference loader
    # and menu can still select either mode after initialization.
    for offset in ctx.found:
        site = ctx.base + offset
        ctx.site(site, '1f0900b9')  # str wzr, [x8, #8]
        start = ctx.here()
        ctx.emit(0x5280002a)  # mov w10, #1 (scratch in both initializer paths)
        ctx.emit(0xb900090a)  # str w10, [x8, #8]
        ctx.emit(B(ctx.here(), site + 4))
        ctx.put(site, [B(site, start)], 'uVisualFidelity: default to Performance')


MATCH_STUBS = {'main': [{
    'name': name,
    'anchor': 'uVisualFidelity:Display string references and default str wzr, [x8, #8] stores',
    'locate': _locate_performance_default,
    'stub': performance_default,
    'reviewed': [(0x6cc, 0x760)],
}]}

BINDING = [
    {'what': name, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'the 1.7.86.0 preference initializer and both references to uVisualFidelity:Display verified structurally with w10 liveness and rewrite parity (2026-12-16)',
     'why': "The game's own Performance mode couples the native frame interval to the appropriate resolution and quality settings."},
]
