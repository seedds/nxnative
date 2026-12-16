# Fire Emblem: Three Houses (010055D009F78000): the rewriter's patches of this game's own builds. dm/tools/patch_nso.py loads every profile's patches.py and applies those of a
# module's NSO build ID; CUTS, OBS and FRAME_STEP as described there ("Registered patches"). Patches of Nintendo SDK module builds are in dm/tools/sdk_patches.py
import struct

from nso_asm import ADRP
from nso_match import Function, MatchError, _signed, adrp_add_target

_t_int_sig = struct.pack('<6I', 2, 1, 2, 2, 1, 2)
_t_flt_sig = struct.pack('<6f', 2.0, 1.0, 2.0, 2.0, 1.0, 2.0)


def _rodata_unique_table(module, sig, label):
    hits = [off for off in range(module.text_end, len(module.image) - len(sig) + 1, 4)
            if module.image[off:off + len(sig)] == sig]
    if len(hits) != 1:
        raise MatchError(f'expected 1 {label} table in rodata, found {len(hits)}')
    target = hits[0]
    for pos in range(module.text_end, len(module.image) - 7, 8):
        if struct.unpack_from('<Q', module.image, pos)[0] == target:
            raise MatchError(f'unexpected direct pointer to {label} table at {pos:#x}')
    return target


def _locate_table_readers(module):
    """Locate every .text reader of the KTGL present-interval integer and float tables."""
    t_int = _rodata_unique_table(module, _t_int_sig, 't_int')
    t_flt = _rodata_unique_table(module, _t_flt_sig, 't_flt')
    tables = {t_int: ('int', 'per-render-mode present interval read → mov w{rt}, #1'),
              t_flt: ('flt', 'per-render-mode interval float read → fmov s{rt}, #1.0')}
    by_fn = {}
    seen = {t_int: 0, t_flt: 0}
    for off in range(0, min(module.text_end, len(module.image)) - 8, 4):
        w0 = struct.unpack_from('<I', module.image, off)[0]
        if (w0 & 0x9f000000) != 0x90000000:
            continue
        tgt = adrp_add_target(module.image, off)
        if tgt is None:
            continue
        for taddr, (kind, why_fmt) in tables.items():
            if not (taddr <= tgt < taddr + 24):
                continue
            if tgt != taddr:
                raise MatchError(f'unexpected interior reference {tgt:#x} into {kind} table at {off:#x}')
            seen[taddr] += 1
            rd_base = struct.unpack_from('<I', module.image, off + 4)[0] & 0x1f
            ldr_off = off + 8
            ldr_w = struct.unpack_from('<I', module.image, ldr_off)[0]
            fn = [s for s, e in module.functions.items() if s <= ldr_off < e]
            if len(fn) != 1:
                raise MatchError(f'{kind} table reader at {ldr_off:#x} has no unique FDE')
            fn_start = fn[0]
            if kind == 'int':
                if (ldr_w & 0xffe0fc00) != 0xb8607800 or ((ldr_w >> 5) & 0x1f) != rd_base:
                    raise MatchError(f'unexpected int table load {ldr_w:#08x} at {ldr_off:#x}')
                rt = ldr_w & 0x1f
                if rt == rd_base:
                    raise MatchError(f'int table load overwrites base register at {ldr_off:#x}')
                new_w = 0x320003e0 | rt  # mov wRt, #1
            else:
                if (ldr_w & 0xffe0fc00) != 0xbc607800 or ((ldr_w >> 5) & 0x1f) != rd_base:
                    raise MatchError(f'unexpected float table load {ldr_w:#08x} at {ldr_off:#x}')
                rt = ldr_w & 0x1f
                new_w = 0x1e2e1000 | rt  # fmov sRt, #1.0
            old_hex = bytes(module.image[ldr_off:ldr_off + 4]).hex()
            new_hex = struct.pack('<I', new_w).hex()
            by_fn.setdefault(fn_start, []).append((ldr_off - fn_start, old_hex, new_hex, why_fmt.format(rt=rt)))
    if not seen[t_int] or not seen[t_flt]:
        raise MatchError(f'missing KTGL interval table readers: int={seen[t_int]}, flt={seen[t_flt]}')
    return sorted(by_fn.items())


def _locate_render_thread_wait(module):
    """Locate the render-thread wait-timeout computation and forced-interval flag."""
    wait_hits = []
    limit = min(module.text_end, len(module.image))
    for off in range(0, limit - 20, 4):
        w0, w1, w2, w3, w4 = struct.unpack_from('<5I', module.image, off)
        # fmov s1, #1.0; fdiv s0, s1, s0; adrp xR, page; ldr sK, [xR, #imm]; fmul s0, s0, sK
        if w0 != 0x1e2e1001 or w1 != 0x1e201820:
            continue
        if (w2 & 0x9f000000) != 0x90000000:
            continue
        rd = w2 & 0x1f
        if (w3 & 0xffc003e0) != (0xbd400000 | (rd << 5)):
            continue
        sreg = w3 & 0x1f
        if w4 != (0x1e200800 | (sreg << 16)):
            continue
        page = ((off + 8) & ~0xfff) + (_signed(((w2 >> 5) & 0x7ffff) << 2 | ((w2 >> 29) & 3), 21) << 12)
        target = page + ((w3 >> 10) & 0xfff) * 4
        if target < module.text_end or target + 4 > len(module.image):
            continue
        if struct.unpack_from('<f', module.image, target)[0] != 1000.0:
            continue
        wait_hits.append((off, rd, sreg, target, w3))
    if len(wait_hits) != 1:
        raise MatchError(f'expected 1 render-thread wait-timeout site, found {len(wait_hits)}')
    wait_off, rd, sreg, target, ldr_s = wait_hits[0]
    fn = [s for s, e in module.functions.items() if s <= wait_off < e]
    if len(fn) != 1:
        raise MatchError(f'render-thread wait-timeout at {wait_off:#x} has no unique FDE')
    fn_start = fn[0]
    fn_end = module.functions[fn_start]
    if wait_off + 16 > fn_end:
        raise MatchError(f'render-thread wait-timeout leaves FDE at {wait_off:#x}')
    targets = Function(module, fn_start, []).branch_targets()
    if targets & set(range(wait_off + 4, wait_off + 16, 4)):
        raise MatchError(f'branch targets interior of wait-timeout reorder at {wait_off:#x}')

    # Scan the same function for forced interval 2: orr wA, wB, wA; ...; cmp wA, #0; mov wA, #2; csel w3, wC, wA, eq
    forced_hits = []
    for pos in range(fn_start, fn_end - 20, 4):
        wa, _, wc, wd, we = struct.unpack_from('<5I', module.image, pos)
        if (wa & 0xffe0fc00) != 0x2a000000:  # orr wA, wB, wA
            continue
        reg_a = wa & 0x1f
        if ((wa >> 16) & 0x1f) != reg_a:
            continue
        if wc != (0x7100001f | (reg_a << 5)):  # cmp wA, #0
            continue
        if wd != (0x321f03e0 | reg_a):  # mov wA, #2
            continue
        if (we & 0xffe0fc00) != 0x1a800000 or (we & 0x1f) != 3 or ((we >> 16) & 0x1f) != reg_a:  # csel w3, wC, wA, eq
            continue
        forced_hits.append((pos, wa, reg_a))
    if len(forced_hits) != 1:
        raise MatchError(f'expected 1 forced-interval flag in render thread {fn_start:#x}, found {len(forced_hits)}')
    forced_off, forced_old, reg_a = forced_hits[0]

    return fn_start, {
        'wait_delta': wait_off - fn_start,
        'target_delta': target - fn_start,
        'rd': rd,
        'sreg': sreg,
        'ldr_s': ldr_s,
        'wait_orig': tuple(struct.unpack_from('<4I', module.image, wait_off)),
        'forced_delta': forced_off - fn_start,
        'forced_old': forced_old,
        'reg_a': reg_a,
    }


def _patch_render_thread_wait(ctx):
    f = ctx.found
    wait_off = ctx.base + f['wait_delta']
    forced_off = ctx.base + f['forced_delta']
    for i, w in enumerate(f['wait_orig']):
        ctx.site(wait_off + i * 4, struct.pack('<I', w).hex())
    ctx.site(forced_off, struct.pack('<I', f['forced_old']).hex())
    ctx.put(wait_off, [ADRP(f['rd'], wait_off, ctx.base + f['target_delta'])],
            'render thread wait timeout: fmov s1,#1.0 → adrp page(1000.0)')
    ctx.put(wait_off + 4, [f['ldr_s']], 'render thread wait timeout: fdiv s0,s1,s0 → ldr 1000.0')
    ctx.put(wait_off + 8, [0x1e201800 | (f['sreg'] << 5)],
            'render thread wait timeout: adrp → fdiv s0,sK,s0 (1000/fps)')
    ctx.put(wait_off + 12, [0xd503201f], 'render thread wait timeout: ldr → nop (moved up)')
    ctx.put(forced_off, [0x2a1f03e0 | f['reg_a']],
            'render thread forced interval 2: orr flag → mov wzr')


MATCH_CUTS = {
    'main': [
        {
            'name': 'render intervals: KTGL table readers',
            'locate': _locate_table_readers,
            'fps_60': True,
        },
    ],
}

MATCH_STUBS = {
    'main': [
        {
            'name': 'render wait timeout and forced-interval flag',
            'locate': _locate_render_thread_wait,
            'anchor': 'render thread wait-timeout 1000.0f load and forced-interval csel',
            'stub': _patch_render_thread_wait,
            'reviewed': [{
                'wait_delta': 0x28,
                'target_delta': 0x7a8290,
                'rd': 8,
                'sreg': 8,
                'ldr_s': 0xbd4b5108,
                'wait_orig': (0x1e2e1001, 0x1e201820, 0x90003d48, 0xbd4b5108),
                'forced_delta': 0x2bc,
                'forced_old': 0x2a080128,
                'reg_a': 8,
            }],
        },
    ],
}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': 'render intervals, the forced-interval flag and the render-wait timeout', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': 'located structurally via the KTGL present-interval tables and the render-thread wait sequence',
     'checked': 'verified all 4 table readers and both render-thread cuts on 1.2.0 (89048449ba238c8c) and 1.0.0 (cecf500cea4c214c)'},
]
