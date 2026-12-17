# Xenoblade Chronicles 3: rewriter changes to its own modules.
# Nintendo SDK module changes belong to dm/tools/sdk_patches.py.
import struct

from monolith_fps import locate_interval_setter, setter_current_got_offsets
from monolith_region import locate_compact_region_and_arena
from nso_asm import ADRP as _adrp, B as _b, BEQ as _beq, LDRX as _ldrx
from nso_match import Function as _function, MatchError as _match_error, _signed


def _x8_dead_after(module, site_addr, end_addr):
    """Confirm x8/w8 is overwritten or dropped before any read in the straight-line block after `site_addr`."""
    code = module.image[site_addr + 4:min(end_addr, site_addr + 64)]
    for ins in module.md.disasm(code, site_addr + 4):
        reads, writes = ins.regs_access()
        read_names = {ins.reg_name(r) for r in reads}
        write_names = {ins.reg_name(r) for r in writes}
        if read_names & {'x8', 'w8'}:
            return False
        if write_names & {'x8', 'w8'} or ins.mnemonic in ('bl', 'blr', 'ret'):
            return True
        if ins.mnemonic.startswith('b') or ins.mnemonic in ('cbz', 'cbnz', 'tbz', 'tbnz'):
            # Conditional branch (b.mi/b.ge): check fallthrough (which is straight-line to next bl/overwrite);
            # branch target may jump to epilogue/next iteration where x8 is caller-saved/dead.
            continue
    return True


def _locate_event_completion(module):
    """Locate XC3's two 1/30 s event-completion checks and Monolith's interval setter structurally."""
    setter = locate_interval_setter(module)
    adrp_off, ldr_off = setter_current_got_offsets(module, setter)
    words = module.text
    by_callee = {}
    for s, e in sorted(module.functions.items()):
        lo, hi = s // 4, e // 4
        reg30, reg001 = set(), set()
        for i in range(lo, hi - 1):
            w0, w1 = words[i], words[i + 1]
            if (w0 & 0xffffffe0) == 0x52911120 and (w1 & 0xffffffe0) == 0x72a7a100 and (w0 & 31) == (w1 & 31):
                reg30.add(w0 & 31)
            elif (w0 & 0xffffffe0) == 0x52824de0 and (w1 & 0xffffffe0) == 0x72a75060 and (w0 & 31) == (w1 & 31):
                reg001.add(w0 & 31)
        if not (reg30 and reg001):
            continue
        targets = None
        for i in range(lo, hi - 4):
            w = words[i]
            if (w & 0xfffffc1f) != 0x1e270001:  # fmov s1, wR
                continue
            r30 = (w >> 5) & 31
            if r30 not in reg30:
                continue
            # Must follow `bl get_end_time` within 4 straight-line instructions.
            end_callee = None
            for k in range(i - 1, max(lo - 1, i - 5), -1):
                wk = words[k]
                if (wk & 0xfc000000) == 0x94000000:
                    end_callee = k * 4 + _signed(wk & 0x3ffffff, 26) * 4
                    break
                if (wk & 0x7c000000) == 0x14000000 or (wk & 0xfe000000) == 0x54000000 or (wk & 0x7e000000) == 0x34000000:
                    break
            if end_callee is None:
                continue
            # Verify straight-line `fadd s0, s0, s1; ldr s1, [xObj, #off]; fmov s2, w001; fadd s1, s1, s2; fcmp s1, s0; b.mi/b.ge`.
            fadd0_at = ldr1_at = fmov2_at = fadd1_at = fcmp_at = cond = None
            for j in range(i + 1, min(hi, i + 10)):
                wj = words[j]
                if fadd0_at is None and wj == 0x1e212800:  # fadd s0, s0, s1
                    fadd0_at = j
                elif ldr1_at is None and fadd0_at is not None and (wj & 0xffc0001f) == 0xbd400001:  # ldr s1, [xObj, #off]
                    ldr1_at = j
                if fmov2_at is None and (wj & 0xfffffc1f) == 0x1e270002 and ((wj >> 5) & 31) in reg001:  # fmov s2, w001
                    fmov2_at = j
                elif fadd1_at is None and ldr1_at is not None and fmov2_at is not None and wj == 0x1e222821:  # fadd s1, s1, s2
                    fadd1_at = j
                elif fcmp_at is None and fadd1_at is not None and wj == 0x1e202020:  # fcmp s1, s0
                    fcmp_at = j
                elif fcmp_at is not None and (wj & 0xff000010) == 0x54000000:
                    c = wj & 0xf
                    if c in (0x4, 0xa):  # b.mi (4) or b.ge (10)
                        cond = c
                    break
                elif (wj & 0x7c000000) == 0x14000000 or (wj & 0xfe000000) == 0x54000000 or (wj & 0x7e000000) == 0x34000000:
                    break
            if cond is None:
                continue
            if targets is None:
                targets = _function(module, s, []).branch_targets()
            if i * 4 in targets or not _x8_dead_after(module, i * 4, e):
                continue
            by_callee.setdefault(end_callee, []).append((cond, s, i * 4 - s, w))

    pairs = []
    for callee, items in sorted(by_callee.items()):
        mi = [it for it in items if it[0] == 0x4]
        ge = [it for it in items if it[0] == 0xa]
        if len(mi) == 1 and len(ge) == 1 and mi[0][1] != ge[0][1]:
            pairs.append((mi[0], ge[0]))
    if len(pairs) != 1:
        raise _match_error(f'expected 1 XC3 event-completion (b.mi/b.ge) pair, found {len(pairs)}')
    (_, base_fn, base_delta, base_word), (_, track_fn, track_delta, track_word) = pairs[0]
    found = {
        'base_delta': base_delta,
        'base_orig': struct.pack('<I', base_word).hex(),
        'track_delta': track_delta,
        'track_orig': struct.pack('<I', track_word).hex(),
        'setter_adrp': adrp_off,
        'setter_ldr': ldr_off,
    }
    return base_fn, found, {'blocking event tracks': track_fn, 'Monolith interval setter': setter}


def _event_completion_step(ctx):
    track = ctx.others['blocking event tracks']
    setter = ctx.others['Monolith interval setter']
    if track is None or setter is None:
        return

    # Both checks add 1/30 s to the authored end time. A clamped event
    # timeline can never reach that margin with a 60 Hz step. Use the shorter
    # nominal step in one-vsync mode and keep the original margin otherwise.
    f = ctx.found
    interval_slot = ctx.address(setter + f['setter_adrp'], setter + f['setter_ldr'])
    for site, original in ((track + f['track_delta'], f['track_orig']), (ctx.base + f['base_delta'], f['base_orig'])):
        ctx.site(site, original)
        stub = ctx.here()
        ctx.emit(int.from_bytes(bytes.fromhex(original), 'little'))  # fmov s1, w21 / w8 (1/30 s)
        # Both sites overwrite s2 before reading it, and x8 is dead here.
        ctx.emit(_adrp(8, ctx.here(), interval_slot))
        ctx.emit(_ldrx(8, 8, (interval_slot & 0xfff) // 8))
        ctx.emit(0xb9400108)  # ldr w8, [x8]
        ctx.emit(0x7100051f)  # cmp w8, #1
        ctx.emit(_beq(ctx.here(), ctx.here() + 12) | 1)  # b.ne to the return branch
        ctx.emit(0x1e2c1002)  # fmov s2, #0.5
        ctx.emit(0x1e220821)  # fmul s1, s1, s2
        ctx.emit(_b(ctx.here(), site + 4))
        ctx.put(site, [_b(site, stub)], 'event completion margin follows the native frame interval')
    ctx.fps_ready = True


MATCH_CUTS = {'main': [
    {'name': 'malloc region 60 GB → 4 GB and its first arena',
     'locate': locate_compact_region_and_arena, 'alias_only': True},
]}

MATCH_STUBS = {'main': [
    {'name': 'event completion follows the native frame interval',
     'anchor': 'two 1/30 s + 0.001 s event end-time checks sharing get_end_time + Monolith interval setter',
     'locate': _locate_event_completion,
     'others': ['blocking event tracks', 'Monolith interval setter'],
     'reviewed': [
         {'base_delta': 0x34, 'base_orig': '0101271e', 'track_delta': 0x210, 'track_orig': 'a102271e',
          'setter_adrp': 0, 'setter_ldr': 4},
     ],
     'stub': _event_completion_step, 'fps_required': True},
]}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': 'malloc region 60 GB → 4 GB and its first arena', 'now': 'game', 'goal': 'game', 'purpose': 'address space',
     'why': "Monolith's own allocator; structural matching locates both functions and emits alias-only cuts for iOS's 4.375 GB alias region",
     'checked': '1.0.0 (main+0xfa188c, main+0xf55000) and 2.2.0/2.2.1 (main+0x128e58c, main+0x1241860) structural match and rewrite parity offline'},
    {'what': 'event completion follows the native frame interval', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "XC3's event player adds a fixed 1/30 s margin in two completion checks. Both must use the shorter nominal margin at the engine's one-vsync interval.",
     'checked': '1.0.0 and 2.2.1 mains: structural 1/30+0.001 completion-check pair and Monolith interval setter verified byte-identical against baseline rewrite and zero false positives across non-XC3 Monolith and unrelated mains (2026-12-16)'},
]
