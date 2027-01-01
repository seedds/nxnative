"""Monolith engine-wide rewriter patches (ml::Memory::Region recursive mutex for Switch 1 & Switch 2)."""

import struct

from nso_match import Function, MatchError

from .common import (
    _bl_target,
    _find_cstring,
    _find_string_refs,
    _find_x2_string_refs,
    _is_branch_or_ret,
)


def locate_monolith_region_lock(module):
    """Enable the recursive mutex on Monolith's ml::Memory::Region heaps.

    Monolith creates several regions (including CloudData and LayerData) through its
    Region::create wrapper with isThreadSafe=0 (w3=wzr), then immediately queues multiple
    concurrent async DevFileThread loads into them (five cloud assets into CloudData;
    shd_layout.wishp, layer_lut.witx and lay_noise.witx into LayerData). On Horizon OS
    all four DevFileThread workers share Core 1 at equal priority 46 and never preempt
    each other during mspace_malloc; on nxnative they run on separate cores and corrupt
    dlmalloc's treebin or loaded buffers (GitHub issue #796; 9/25 unpatched XCDE 1.1.2
    Mac boots crashed: 2/25 in CloudData mspace_malloc, 7/25 in LayerData FlushDataCache).
    Every ml::Memory::Region slot already initializes its recursive nn::os::MutexType, so
    rewriting `and w3, w3, #1` to `mov w3, #1` in Region::create's wrapper serializes
    Region::allocate and Region::free across all regions created through it (0/30 crashes).
    """
    img, text_end = module.image, module.text_end
    data_va = _find_cstring(img, text_end, b'CloudData')
    top_va = _find_cstring(img, text_end, b'CloudTop')
    work_va = _find_cstring(img, text_end, b'CloudWork')

    words = module.text
    data_refs = _find_x2_string_refs(words, 0, len(words), data_va)
    if len(data_refs) != 1:
        raise MatchError(f'{len(data_refs)} x2 references to CloudData (need exactly one)')
    data_adrp, data_add = data_refs[0]
    owners = [(s, e) for s, e in module.functions.items() if s <= data_adrp and data_add < e]
    if len(owners) != 1:
        raise MatchError(f'{len(owners)} unwind functions own CloudData reference at {data_adrp:#x}')
    start, end = owners[0]

    top_refs = _find_x2_string_refs(words, start // 4, end // 4, top_va)
    work_refs = _find_x2_string_refs(words, start // 4, end // 4, work_va)
    if len(top_refs) != 1 or len(work_refs) != 1:
        raise MatchError(f'expected unique CloudTop/CloudWork refs in {start:#x} (got {len(top_refs)}/{len(work_refs)})')
    if not (top_refs[0][1] < data_adrp and data_add < work_refs[0][0]):
        raise MatchError(f'CloudTop/CloudData/CloudWork order mismatch in {start:#x}')

    def next_bl_after(add_pc):
        for pc in range(add_pc + 4, min(add_pc + 68, end), 4):
            w = words[pc // 4]
            target = _bl_target(w, pc)
            if target is not None:
                return pc, target
            if (w & 0xfc000000) == 0x14000000 or (w & 0xff000010) == 0x54000000 or (w & 0x7e000000) in (0x34000000, 0x36000000) or w == 0xd65f03c0:
                break
        raise MatchError(f'no straight-line bl after string load at {add_pc:#x}')

    _, top_callee = next_bl_after(top_refs[0][1])
    _, wrap = next_bl_after(data_add)
    _, work_callee = next_bl_after(work_refs[0][1])
    if not (top_callee == wrap == work_callee):
        raise MatchError(f'CloudTop/CloudData/CloudWork call different functions ({top_callee:#x}, {wrap:#x}, {work_callee:#x})')
    if wrap not in module.functions:
        raise MatchError(f'Region::create wrapper at {wrap:#x} has no unwind entry')

    wrap_end = module.functions[wrap]
    wrap_size = wrap_end - wrap
    if not (0x20 <= wrap_size <= 0x80):
        raise MatchError(f'Region::create wrapper at {wrap:#x} has unexpected size {wrap_size:#x}')
    wrap_pcs = list(range(wrap, wrap_end, 4))
    wrap_words = [words[pc // 4] for pc in wrap_pcs]
    and_pcs = [pc for pc, w in zip(wrap_pcs, wrap_words) if w == 0x12000063]  # and w3, w3, #1
    if len(and_pcs) != 1:
        raise MatchError(f'Region::create wrapper at {wrap:#x} has {len(and_pcs)} `and w3, w3, #1` instructions (need 1)')
    if not any(w in (0x320003e4, 0x52800024) for w in wrap_words):  # mov w4, #1
        raise MatchError(f'Region::create wrapper at {wrap:#x} does not set w4=#1')
    if not any(w in (0x321c03e5, 0x52800205) for w in wrap_words):  # mov w5, #0x10
        raise MatchError(f'Region::create wrapper at {wrap:#x} does not set w5=#0x10')
    wrap_bls = [(pc, t) for pc, w in zip(wrap_pcs, wrap_words) if (t := _bl_target(w, pc)) is not None]
    if len(wrap_bls) != 1 or wrap_bls[0][1] not in module.functions:
        raise MatchError(f'Region::create wrapper at {wrap:#x} does not call a single unwind function')
    and_pc, bl_pc = and_pcs[0], wrap_bls[0][0]
    if not (and_pc < bl_pc):
        raise MatchError(f'Region::create wrapper `and w3, w3, #1` at {and_pc:#x} is not before bl at {bl_pc:#x}')

    # Confirm no branch or later write to w3/x3 occurs between `and w3, w3, #1` and `bl`.
    between = bytes(img[and_pc + 4:bl_pc])
    ins = list(module.md.disasm(between, and_pc + 4))
    if len(ins) * 4 != len(between):
        raise MatchError(f'undecodable instruction in Region::create wrapper at {wrap:#x}')
    for op in ins:
        if op.mnemonic in ('b', 'bl', 'br', 'blr', 'ret', 'cbz', 'cbnz', 'tbz', 'tbnz') or op.mnemonic.startswith('b.'):
            raise MatchError(f'branch {op.mnemonic} inside Region::create wrapper at {op.address:#x}')
        _, written = op.regs_access()
        if {'x3', 'w3'} & {op.reg_name(r) for r in written}:
            raise MatchError(f'w3 overwritten at {op.address:#x} before Region::create bl')

    return wrap, [(
        and_pc - wrap,
        '63000012',  # and w3, w3, #1
        '23008052',  # mov w3, #1
        'Monolith ml::Memory::Region: enable recursive mutex (and w3, w3, #1 → mov w3, #1) for concurrent DevFileThread loads',
    )]


def _find_monolith_region_flag_cut(module, words, start, label):
    """Locate the unique `tst w*, #1; mov wF, #0x38; mov wT, #0x3a; ... csel; ... ldr/and #~2/orr/str [x*, #0xc8]` site.

    Returns (slot_alloc_target, pc_38, r_false). Fails closed unless exactly one verified
    straight-line sequence immediately follows a region-slot allocation call.
    """
    end = module.functions[start]
    img = module.image
    targets = Function(module, start, []).branch_targets()
    matches = []

    def reg_names(op, regs):
        return {op.reg_name(r) for r in regs}

    def touches_reg(names, num):
        return bool({f'w{num}', f'x{num}'} & names)

    def writes_flags(op, written):
        return 'nzcv' in written or op.mnemonic in (
            'cmp', 'cmn', 'tst', 'fcmp', 'fcmpe', 'ccmp', 'ccmn', 'msr',
            'adds', 'subs', 'ands', 'bics', 'adcs', 'sbcs',
        )

    for pc_38 in range(start, end, 4):
        w_38 = words[pc_38 // 4]
        if (w_38 & 0xffffffe0) != 0x52800700:  # mov wD, #0x38
            continue
        r_false = w_38 & 31

        # Find the immediately preceding straight-line bl (region slot allocator).
        slot_bl_pc = slot_alloc = None
        for back in range(pc_38 - 4, max(start - 4, pc_38 - 48), -4):
            bw = words[back // 4]
            target = _bl_target(bw, back)
            if target is not None:
                slot_bl_pc, slot_alloc = back, target
                break
            if _is_branch_or_ret(bw):
                break
        if slot_bl_pc is None or slot_alloc is None or slot_alloc not in module.functions:
            continue

        # Collect the straight-line block after bl slot_alloc (up to 24 instructions).
        blk_start = slot_bl_pc + 4
        blk_end = min(end, blk_start + 96)
        for cur in range(blk_start, blk_end, 4):
            if _is_branch_or_ret(words[cur // 4]):
                blk_end = cur
                break
        if pc_38 >= blk_end:
            continue

        blk_pcs = list(range(blk_start, blk_end, 4))
        blk_words = [words[p // 4] for p in blk_pcs]
        # Locate tst w*, #1, mov wT, #0x3a, and csel selecting between wT and wF.
        tst_pcs = [p for p, w in zip(blk_pcs, blk_words) if (w & 0xfffffc1f) == 0x7200001f]
        t3a_hits = [(p, w & 31) for p, w in zip(blk_pcs, blk_words) if (w & 0xffffffe0) == 0x52800740]
        if len(tst_pcs) != 1 or len(t3a_hits) != 1:
            continue
        tst_pc = tst_pcs[0]
        pc_3a, r_true = t3a_hits[0]
        if r_true == r_false:
            continue

        csel_hit = None
        for p, w in zip(blk_pcs, blk_words):
            if p <= max(tst_pc, pc_38, pc_3a) or (w & 0xffe00c00) != 0x1a800000:
                continue
            rm, cond, rn, rd = (w >> 16) & 31, (w >> 12) & 15, (w >> 5) & 31, w & 31
            if (cond == 1 and rn == r_true and rm == r_false) or (cond == 0 and rn == r_false and rm == r_true):
                csel_hit = (p, rd)
                break
        if csel_hit is None:
            continue
        csel_pc, r_out = csel_hit

        # Locate ldr w*, [xS, #0xc8]; ... and w*, w*, #~2; ... orr w*, w*, w_out; ... str w*, [xS, #0xc8].
        flag_tail = None
        for idx, (p, w) in enumerate(zip(blk_pcs, blk_words)):
            if p <= csel_pc or (w & 0xfffffc00) != 0xb940c800:  # ldr wT, [xN, #0xc8]
                continue
            r_slot, r_ldr = (w >> 5) & 31, w & 31
            and_hit = orr_hit = str_hit = None
            for p2, w2 in zip(blk_pcs[idx + 1:], blk_words[idx + 1:]):
                if and_hit is None:
                    if (w2 & 0xfffffc00) == 0x121e7800 and ((w2 >> 5) & 31) == r_ldr:
                        and_hit = (p2, w2 & 31)
                elif orr_hit is None:
                    if (w2 & 0xffe0fc00) == 0x2a000000 and {(w2 >> 5) & 31, (w2 >> 16) & 31} == {and_hit[1], r_out}:
                        orr_hit = (p2, w2 & 31)
                else:
                    if (w2 & 0xfffffc00) == 0xb900c800 and ((w2 >> 5) & 31) == r_slot and (w2 & 31) == orr_hit[1]:
                        str_hit = p2
                        break
            if and_hit is not None and orr_hit is not None and str_hit is not None:
                flag_tail = (p, r_slot, r_ldr, and_hit[0], and_hit[1], orr_hit[0], orr_hit[1], str_hit)
                break
        if flag_tail is None:
            continue
        ldr_pc, r_slot, r_ldr, and_pc, r_and, orr_pc, r_orr, str_pc = flag_tail
        if targets & set(range(blk_start + 4, str_pc + 4, 4)):
            continue

        # Disassemble blk_start..str_pc+4 and check dataflow / flag preservation.
        raw = bytes(img[blk_start:str_pc + 4])
        ins = list(module.md.disasm(raw, blk_start))
        if len(ins) * 4 != len(raw):
            continue
        ok = True
        for op in ins:
            addr = op.address
            r_set, w_set = op.regs_access()
            reads, writes = reg_names(op, r_set), reg_names(op, w_set)
            if tst_pc < addr < csel_pc and writes_flags(op, writes):
                ok = False; break
            if pc_38 < addr < csel_pc and (touches_reg(reads, r_false) or touches_reg(writes, r_false)):
                ok = False; break
            if pc_3a < addr < csel_pc and touches_reg(writes, r_true):
                ok = False; break
            if csel_pc < addr < orr_pc and touches_reg(writes, r_out):
                ok = False; break
            if ldr_pc < addr < str_pc and touches_reg(writes, r_slot):
                ok = False; break
            if ldr_pc < addr < and_pc and touches_reg(writes, r_ldr):
                ok = False; break
            if and_pc < addr < orr_pc and touches_reg(writes, r_and):
                ok = False; break
            if orr_pc < addr < str_pc and touches_reg(writes, r_orr):
                ok = False; break
        if not ok:
            continue
        if r_out != r_false:
            # Ensure r_false is dead after csel (written before any read in straight-line code).
            dead = False
            for check_pc in range(csel_pc + 4, blk_end, 4):
                op_list = list(module.md.disasm(bytes(img[check_pc:check_pc + 4]), check_pc))
                if len(op_list) != 1:
                    break
                r_set, w_set = op_list[0].regs_access()
                if touches_reg(reg_names(op_list[0], r_set), r_false):
                    break
                if touches_reg(reg_names(op_list[0], w_set), r_false):
                    dead = True
                    break
            if not dead:
                continue
        matches.append((slot_alloc, pc_38, r_false))

    if len(matches) != 1:
        raise MatchError(f'{label} at {start:#x}: {len(matches)} verified region-flag sequences (need 1)')
    return matches[0]


def locate_monolith_region_lock_s2(module):
    """Enable the recursive mutex on Monolith's Switch 2 / stripped-name ml::Memory::Region heaps.

    Switch 2 Monolith builds (e.g. Xenoblade Chronicles 2 – Nintendo Switch 2 Edition 3.0.1)
    strip all region debug names (`""` / `"no name"`), expand Region::create for the 60 GB
    virtual allocator (`vtable+0x20 == 3`, size > 0x80), and have 15+ unlocked callers invoke
    Region::create_impl directly. Anchoring on the non-stripped RomFS cloud shader path
    `/monolib/shader/cloud/shd_cloud.wishp` → CloudShaderHolder → CloudSystem → Region::create →
    Region::create_impl → Region::register locates both functions that write bit 1 (`isThreadSafe`)
    of `[region + 0xc8]` and rewrites `mov w*, #0x38` → `mov w*, #0x3a` in both atomically.
    """
    img, text_end = module.image, module.text_end
    shd_va = _find_cstring(img, text_end, b'/monolib/shader/cloud/shd_cloud.wishp')

    words = module.text
    shd_refs = _find_string_refs(words, 0, len(words), shd_va)
    if len(shd_refs) != 1:
        raise MatchError(f'{len(shd_refs)} references to shd_cloud.wishp (need exactly one)')
    ref_lo, ref_hi = shd_refs[0]
    holder_owners = [(s, e) for s, e in module.functions.items() if s <= ref_lo and ref_hi < e]
    if len(holder_owners) != 1:
        raise MatchError(f'{len(holder_owners)} unwind functions own shd_cloud.wishp reference at {ref_lo:#x}')
    holder_start, _ = holder_owners[0]

    # CloudSystem::CloudSystem is the sole direct caller of CloudShaderHolder.
    holder_callers = [i * 4 for i, w in enumerate(words) if _bl_target(w, i * 4) == holder_start]
    if len(holder_callers) != 1:
        raise MatchError(f'{len(holder_callers)} direct callers of CloudShaderHolder at {holder_start:#x} (need 1)')
    holder_call_pc = holder_callers[0]
    cloud_owners = [(s, e) for s, e in module.functions.items() if s <= holder_call_pc < e]
    if len(cloud_owners) != 1:
        raise MatchError(f'{len(cloud_owners)} unwind functions own CloudShaderHolder call at {holder_call_pc:#x}')
    cloud_start, _ = cloud_owners[0]

    # CloudSystem creates CloudTop, CloudData, and CloudWork via three consecutive Region::create calls.
    prior_bls = [t for pc in range(cloud_start, holder_call_pc, 4) if (t := _bl_target(words[pc // 4], pc)) is not None]
    triples = {prior_bls[i] for i in range(len(prior_bls) - 2) if prior_bls[i] == prior_bls[i + 1] == prior_bls[i + 2]}
    if len(triples) != 1:
        raise MatchError(f'expected 1 callee called 3 times consecutively in CloudSystem at {cloud_start:#x} (got {len(triples)})')
    wrap, = triples
    if wrap not in module.functions:
        raise MatchError(f'Region::create wrapper at {wrap:#x} has no unwind entry')

    # Strictly disjoint from the Switch 1 wrapper (0x20..0x80): Switch 2 branches between w4=#3 and w4=#1.
    wrap_end = module.functions[wrap]
    wrap_size = wrap_end - wrap
    if not (0x80 < wrap_size <= 0x180):
        raise MatchError(f'Switch 2 Region::create wrapper at {wrap:#x} has unexpected size {wrap_size:#x}')
    wrap_pcs = list(range(wrap, wrap_end, 4))
    wrap_words = [words[pc // 4] for pc in wrap_pcs]
    if not any(w in (0x52800064, 0x320007e4) for w in wrap_words):  # mov w4, #3
        raise MatchError(f'Switch 2 Region::create wrapper at {wrap:#x} does not set w4=#3')
    if not any(w in (0x52800024, 0x320003e4) for w in wrap_words):  # mov w4, #1
        raise MatchError(f'Switch 2 Region::create wrapper at {wrap:#x} does not set w4=#1')
    if not any(w in (0x321c03e5, 0x52800205) for w in wrap_words):  # mov w5, #0x10
        raise MatchError(f'Switch 2 Region::create wrapper at {wrap:#x} does not set w5=#0x10')
    wrap_bls = [t for pc, w in zip(wrap_pcs, wrap_words) if (t := _bl_target(w, pc)) is not None]
    if len(wrap_bls) != 1 or wrap_bls[0] not in module.functions:
        raise MatchError(f'Switch 2 Region::create wrapper at {wrap:#x} does not call a single unwind function')
    impl = wrap_bls[0]

    # Region::create_impl delegates non-virtual subregions to Region::register with `and w3, w*, #1`.
    impl_end = module.functions[impl]
    reg_targets = set()
    for pc in range(impl, impl_end, 4):
        if (words[pc // 4] & 0xfffffc1f) != 0x12000003:  # and w3, wR, #1
            continue
        for nxt in range(pc + 4, min(pc + 36, impl_end), 4):
            nw = words[nxt // 4]
            target = _bl_target(nw, nxt)
            if target is not None:
                if target in module.functions and target != impl:
                    reg_targets.add(target)
                break
            if _is_branch_or_ret(nw):
                break
    if len(reg_targets) != 1:
        raise MatchError(f'Region::create_impl at {impl:#x}: {len(reg_targets)} Region::register callees after `and w3, w*, #1` (need 1)')
    reg, = reg_targets

    impl_alloc, impl_pc, impl_rd = _find_monolith_region_flag_cut(module, words, impl, 'Region::create_impl')
    reg_alloc, reg_pc, reg_rd = _find_monolith_region_flag_cut(module, words, reg, 'Region::register')
    if impl_alloc != reg_alloc:
        raise MatchError(f'Region::create_impl ({impl_alloc:#x}) and Region::register ({reg_alloc:#x}) use different slot allocators')

    def cut_for(fn_start, cut_pc, rd, fn_label):
        old_hex = struct.pack('<I', 0x52800700 | rd).hex()
        new_hex = struct.pack('<I', 0x52800740 | rd).hex()
        return (fn_start, [(
            cut_pc - fn_start,
            old_hex,
            new_hex,
            f'Monolith ml::Memory::{fn_label}: enable recursive mutex (mov w{rd}, #0x38 → #0x3a)',
        )])

    return [
        cut_for(impl, impl_pc, impl_rd, 'Region::create_impl'),
        cut_for(reg, reg_pc, reg_rd, 'Region::register'),
    ]
