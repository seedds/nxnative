# Minecraft Dungeons II (0100A7C01B792000): the rewriter's patches of this game's own builds. dm/tools/patch_nso.py loads every profile's patches.py;
# MATCH_STUBS as described there ("Registered patches"). Patches of Nintendo SDK module builds are in dm/tools/sdk_patches.py
import struct

from nso_asm import B, BEQ, CBNZW, LDRX
from nso_match import MatchError

# Offline (/Script/NoInternetLoginFlow), both the main login graph and the local co-op guest login graph run UFetchDynamicEntitlementsState followed by
# UVerifyOfflineLoadoutsAreEntitledState::OnEnter. UDynamicEntitlementsHandlerSubsystem's entitlement set (TSet<FString> at +0x110 in 1.1.3.0) is populated only by
# PlayFab/Minecraft API's RequestDynamicEntitlements response (or a cached auth_dynamic_ent.jwt.bin saved by a prior online login); neither nn::aoc, nn::ec, nor
# nn::account writes to it. Offline without a prior online login, that set is empty (ArrayNum == NumFreeIndices).
#
# UEntitledCosmeticsFunctionLibrary::GetAvailableCosmeticOfType handles an empty set explicitly by falling back to each cosmetic's CosmeticAvailabilityData::bAlwaysAvailable
# flag, so all base-game skins remain selectable in the appearance UI. UVerifyOfflineLoadoutsAreEntitledState::OnEnter omits that empty-set check, calls HasEntitlement
# unconditionally against the empty set, gets false for every hero's skin, resets it to SW.Skin.Valorie, and commits every Character* file back to disk.
#
# UVerifyOfflineLoadoutsAreEntitledState::OnEnter has no .eh_frame unwind entry in main, so the locator finds it through Unreal's compiled-in class registration
# (L"UVerifyOfflineLoadoutsAreEntitledState" -> FClassRegisterCompiledInInfo -> GetPrivateStaticClass -> InternalConstructor -> vtable -> OnEnter), derives the loop
# branch, subsystem register and TSet empty-check field offsets directly from OnEnter and HasEntitlement, and guards the reset loop with the same empty-set check used
# by GetAvailableCosmeticOfType.


def _cbnzx(t, frm, to):
    off = to - frm
    assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
    return 0xB5000000 | (((off >> 2) & 0x7FFFF) << 5) | t


def _ldrw(t, n, off):
    assert 0 <= off < 0x4000 and off % 4 == 0
    return 0xB9400000 | ((off // 4) << 10) | (n << 5) | t


def _cmpw(n, m):
    return 0x6B00001F | (m << 16) | (n << 5)


def _signed(v, bits):
    return v - (1 << bits) if v & (1 << (bits - 1)) else v


def _adrp_target(w, pc):
    if (w & 0x9F000000) != 0x90000000:
        return None
    imm = (((w >> 5) & 0x7FFFF) << 2) | ((w >> 29) & 3)
    return (pc & ~0xFFF) + (_signed(imm, 21) << 12)


def _adr_target(w, pc):
    if (w & 0x9F000000) != 0x10000000:
        return None
    imm = (((w >> 5) & 0x7FFFF) << 2) | ((w >> 29) & 3)
    return pc + _signed(imm, 21)


def _add_imm(w):
    if (w & 0xFF800000) != 0x91000000:
        return None
    return w & 31, (w >> 5) & 31, ((w >> 10) & 0xFFF) << (12 * ((w >> 22) & 1))


def _bl_target(w, pc):
    if (w & 0xFC000000) != 0x94000000:
        return None
    return pc + _signed(w & 0x3FFFFFF, 26) * 4


def _cbz_w(w, pc):
    if (w & 0xFF000000) != 0x34000000:
        return None
    return w & 31, pc + _signed((w >> 5) & 0x7FFFF, 19) * 4


def _cbz_x(w, pc):
    if (w & 0xFF000000) != 0xB4000000:
        return None
    return w & 31, pc + _signed((w >> 5) & 0x7FFFF, 19) * 4


def _mov_x(w):
    # mov Xd, Xm -> orr Xd, xzr, Xm (0xAA0003E0 | (m << 16) | d)
    if (w & 0xFFE0FFE0) != 0xAA0003E0:
        return None
    return w & 31, (w >> 16) & 31


def _ldr_w_uoff(w):
    # ldr Wt, [Xn, #imm]
    if (w & 0xFFC00000) != 0xB9400000:
        return None
    return w & 31, (w >> 5) & 31, ((w >> 10) & 0xFFF) * 4


def _cmp_w_reg(w):
    # cmp Wn, Wm -> subs wzr, Wn, Wm (shifted-register with shift 0)
    if (w & 0xFFE0FC1F) != 0x6B00001F:
        return None
    return (w >> 5) & 31, (w >> 16) & 31


def _find_unique_bytes(buf, start, needle, label):
    pos = buf.find(needle, start)
    if pos < 0:
        raise MatchError(f'{label} not found')
    if buf.find(needle, pos + 1) >= 0:
        raise MatchError(f'{label} is not unique')
    return pos


def _find_unique_u64(buf, start, value, label):
    packed = struct.pack('<Q', value)
    hits = []
    pos = start
    while True:
        idx = buf.find(packed, pos)
        if idx < 0:
            break
        if idx % 8 == 0:
            hits.append(idx)
        pos = idx + 1
    if len(hits) != 1:
        raise MatchError(f'{label}: found {len(hits)} pointers (need 1)')
    return hits[0]


def _scan_func_end(img, text_end, start, max_insns=256):
    # Scan forward to the function's epilogue ret (stopping at ret followed by udf/prologue or end of window).
    end = min(text_end, start + max_insns * 4)
    rets = []
    for pc in range(start, end, 4):
        w = struct.unpack_from('<I', img, pc)[0]
        if w == 0xD65F03C0:
            rets.append(pc + 4)
            # Stop at the first ret whose following word is udf/padding or another function prologue (stp x29,x30 / sub sp / adrp)
            nxt = pc + 4
            if nxt >= end:
                return nxt
            nw = struct.unpack_from('<I', img, nxt)[0]
            if nw == 0 or (nw & 0xFFFF0000) == 0xD4200000:
                return nxt
            # Keep scanning if an earlier branch in the function jumps to or past nxt (early return)
            has_fwd = False
            for bpc in range(start, pc, 4):
                bw = struct.unpack_from('<I', img, bpc)[0]
                t = None
                if (bw & 0xFC000000) == 0x14000000:
                    t = bpc + _signed(bw & 0x3FFFFFF, 26) * 4
                elif (bw & 0xFF000010) == 0x54000000 or (bw & 0x7E000000) == 0x34000000:
                    t = bpc + _signed((bw >> 5) & 0x7FFFF, 19) * 4
                elif (bw & 0x7E000000) == 0x36000000:
                    t = bpc + _signed((bw >> 5) & 0x3FFF, 14) * 4
                if t is not None and nxt <= t < end:
                    has_fwd = True
                    break
            if not has_fwd:
                return nxt
    if rets:
        return rets[-1]
    raise MatchError(f'no ret found for function at {start:#x}')


def _refs_addr(img, text_end, fn_start, target_addr, depth=1, max_insns=96):
    if not (0 <= fn_start < text_end and fn_start % 4 == 0):
        return False
    try:
        end = _scan_func_end(img, text_end, fn_start, max_insns=max_insns)
    except MatchError:
        end = min(text_end, fn_start + max_insns * 4)
    pages = {}
    callees = []
    for pc in range(fn_start, end, 4):
        w = struct.unpack_from('<I', img, pc)[0]
        if (t := _adrp_target(w, pc)) is not None:
            pages[w & 31] = t
        elif (t := _adr_target(w, pc)) is not None:
            if t == target_addr:
                return True
            pages.pop(w & 31, None)
        elif (a := _add_imm(w)) is not None:
            d, n, imm = a
            if n in pages and pages[n] + imm == target_addr:
                return True
            if d != n:
                pages.pop(d, None)
        elif (t := _bl_target(w, pc)) is not None:
            if 0 <= t < text_end:
                callees.append(t)
            pages.clear()
        elif w == 0xD65F03C0:
            pages.clear()
    if depth > 0:
        for c in dict.fromkeys(callees):
            if _refs_addr(img, text_end, c, target_addr, depth - 1, max_insns):
                return True
    return False


def _has_entitlement_offsets(img, text_end, fn_start):
    """Extract and verify (off_num, off_free) from UDynamicEntitlementsHandlerSubsystem::HasEntitlement."""
    end = _scan_func_end(img, text_end, fn_start, max_insns=160)
    this_reg = None
    for pc in range(fn_start, min(end, fn_start + 12 * 4), 4):
        m = _mov_x(struct.unpack_from('<I', img, pc)[0])
        if m and m[1] == 0 and 19 <= m[0] <= 28:
            this_reg = m[0]
            break
    if this_reg is None:
        return None
    pairs = set()
    for pc in range(fn_start, end - 8, 4):
        l1 = _ldr_w_uoff(struct.unpack_from('<I', img, pc)[0])
        l2 = _ldr_w_uoff(struct.unpack_from('<I', img, pc + 4)[0])
        cmp = _cmp_w_reg(struct.unpack_from('<I', img, pc + 8)[0])
        if l1 and l2 and cmp and l1[1] == this_reg and l2[1] == this_reg:
            if cmp == (l1[0], l2[0]) and l1[2] < l2[2] < 0x4000:
                pairs.add((l1[2], l2[2]))
    if len(pairs) != 1:
        return None
    return next(iter(pairs))


def _flags_dead_at(md, img, start, end):
    """Verify no instruction reads NZCV flags before a call or flag-setting instruction."""
    for pc in range(start, min(end, start + 16 * 4), 4):
        w = struct.unpack_from('<I', img, pc)[0]
        if _bl_target(w, pc) is not None or w == 0xD65F03C0:
            return True
        ins = list(md.disasm(struct.pack('<I', w), pc))
        if len(ins) != 1:
            return False
        op = ins[0]
        # Conditional branches / selects / compares read NZCV
        if op.mnemonic.startswith(('b.', 'csel', 'cset', 'csinc', 'csinv', 'csneg', 'ccmp', 'ccmn', 'adc', 'sbc')):
            return False
        if op.mnemonic in ('cmp', 'cmn', 'tst') or op.mnemonic.endswith('s'):
            return True
    return False


def _locate_verify_offline_skins(module):
    img = bytes(module.image)
    text_end = module.text_end
    class_str = _find_unique_bytes(img, text_end, 'UVerifyOfflineLoadoutsAreEntitledState'.encode('utf-16le') + b'\x00\x00',
                                   'UVerifyOfflineLoadoutsAreEntitledState string')
    reg_ptr = _find_unique_u64(img, text_end, class_str, 'UVerifyOfflineLoadoutsAreEntitledState registration')
    static_class = struct.unpack_from('<Q', img, reg_ptr - 8)[0]
    if not (0 <= static_class < text_end and static_class % 4 == 0):
        raise MatchError(f'invalid GetPrivateStaticClass address {static_class:#x}')

    # Walk GetPrivateStaticClass to verify class name and recover InternalConstructor stored at [sp, #8]
    sc_end = _scan_func_end(img, text_end, static_class, max_insns=64)
    vals, ctor_va, saw_name = {}, None, False
    for pc in range(static_class, sc_end, 4):
        w = struct.unpack_from('<I', img, pc)[0]
        if (t := _adrp_target(w, pc)) is not None:
            vals[w & 31] = t
        elif (t := _adr_target(w, pc)) is not None:
            vals[w & 31] = t
        elif (a := _add_imm(w)) is not None:
            d, n, imm = a
            if n in vals:
                vals[d] = vals[n] + imm
            else:
                vals.pop(d, None)
        elif (w & 0xFFC003E0) == 0xA90003E0 and ((w >> 15) & 0x7F) == 0:
            # stp Xt, Xt2, [sp] -> Xt2 is at [sp, #8] (InternalConstructor arg to GetPrivateStaticClassBody)
            rt2 = (w >> 10) & 31
            if rt2 in vals:
                ctor_va = vals[rt2]
        elif (w & 0xFFC003E0) == 0xF90007E0:
            # str Xt, [sp, #8]
            rt = w & 31
            if rt in vals:
                ctor_va = vals[rt]
        elif _bl_target(w, pc) is not None:
            if vals.get(1) == class_str + 2:
                saw_name = True
    if not saw_name or ctor_va is None or not (0 <= ctor_va < text_end and ctor_va % 4 == 0):
        raise MatchError('could not locate UVerifyOfflineLoadoutsAreEntitledState InternalConstructor')

    # Walk InternalConstructor to recover vtable pointer written to [x19] after parent ctor call
    ctor_end = _scan_func_end(img, text_end, ctor_va, max_insns=32)
    vals, saw_bl, vtable_va = {}, False, None
    for pc in range(ctor_va, ctor_end, 4):
        w = struct.unpack_from('<I', img, pc)[0]
        if _bl_target(w, pc) is not None:
            saw_bl = True
            vals.clear()
        elif (t := _adrp_target(w, pc)) is not None:
            vals[w & 31] = t
        elif (a := _add_imm(w)) is not None:
            d, n, imm = a
            if n in vals:
                vals[d] = vals[n] + imm
        elif saw_bl and (w & 0xFFC00000) == 0xF9000000 and ((w >> 10) & 0xFFF) == 0:
            rt = w & 31
            if rt in vals and text_end <= vals[rt] < len(img) - 0x40 and vals[rt] % 8 == 0:
                vtable_va = vals[rt]
    if vtable_va is None:
        raise MatchError('could not locate UVerifyOfflineLoadoutsAreEntitledState vtable')

    valorie_str = _find_unique_bytes(img, text_end, b'SW.Skin.Valorie\x00', 'SW.Skin.Valorie string')
    ent_sub_str = _find_unique_bytes(img, text_end, 'DynamicEntitlementsHandlerSubsystem'.encode('utf-16le') + b'\x00\x00',
                                     'DynamicEntitlementsHandlerSubsystem string')

    # Scan vtable for the unique OnEnter method matching UVerifyOfflineLoadoutsAreEntitledState
    matches = []
    seen = set()
    for off in range(0, 160 * 8, 8):
        if vtable_va + off + 8 > len(img):
            break
        fn = struct.unpack_from('<Q', img, vtable_va + off)[0]
        if fn == 0:
            break
        if fn in seen or not (0 <= fn < text_end and fn % 4 == 0):
            continue
        seen.add(fn)
        try:
            fn_end = _scan_func_end(img, text_end, fn, max_insns=256)
        except MatchError:
            continue

        # Must reference DynamicEntitlementsHandlerSubsystem and SW.Skin.Valorie (via GetDefaultSkinTag)
        saw_ent_sub = False
        default_skin_pc = None
        for pc in range(fn, fn_end, 4):
            t = _bl_target(struct.unpack_from('<I', img, pc)[0], pc)
            if t is None:
                continue
            if not saw_ent_sub and _refs_addr(img, text_end, t, ent_sub_str, depth=0):
                saw_ent_sub = True
            if default_skin_pc is None and _refs_addr(img, text_end, t, valorie_str, depth=1):
                default_skin_pc = pc
        if not (saw_ent_sub and default_skin_pc is not None):
            continue

        # Locate cbz wCnt, #exit right after GetDefaultSkinTag
        site = exit_at = cnt_reg = None
        for pc in range(default_skin_pc + 4, min(fn_end, default_skin_pc + 8 * 4), 4):
            cbz = _cbz_w(struct.unpack_from('<I', img, pc)[0], pc)
            if cbz and pc < cbz[1] < fn_end:
                cnt_reg, exit_at = cbz
                site = pc
                break
        if site is None:
            continue

        # Inside (site, exit_at), find the HasEntitlement call and extract subsystem register + TSet field offsets
        found_ent = None
        for pc in range(site + 4, exit_at, 4):
            t = _bl_target(struct.unpack_from('<I', img, pc)[0], pc)
            if t is None:
                continue
            offs = _has_entitlement_offsets(img, text_end, t)
            if offs is None:
                continue
            sub_reg = None
            for back in range(pc - 4, max(site, pc - 5 * 4), -4):
                m = _mov_x(struct.unpack_from('<I', img, back)[0])
                if m and m[0] == 0 and 19 <= m[1] <= 28:
                    sub_reg = m[1]
                    break
            if sub_reg is not None:
                found_ent = (pc, sub_reg, offs[0], offs[1])
                break
        if found_ent is None:
            continue
        ent_call_pc, sub_reg, off_num, off_free = found_ent

        # Verify xSub is not modified between site and the HasEntitlement call, and x16/x17 are unused in fn
        code = img[fn:fn_end]
        ins = list(module.md.disasm(code, fn))
        if len(ins) * 4 != len(code):
            continue
        scratch_used = False
        sub_clobbered = False
        sub_names = {f'x{sub_reg}', f'w{sub_reg}'}
        for op in ins:
            try:
                read, written = op.regs_access()
            except Exception:
                scratch_used = True
                break
            regs = {op.reg_name(r) for r in (*read, *written)}
            if regs & {'x16', 'w16', 'x17', 'w17'}:
                scratch_used = True
                break
            if site < op.address < ent_call_pc and ({op.reg_name(r) for r in written} & sub_names):
                sub_clobbered = True
                break
        if scratch_used or sub_clobbered:
            continue
        if not (_flags_dead_at(module.md, img, site + 4, fn_end) and _flags_dead_at(module.md, img, exit_at, fn_end)):
            continue

        orig_word = struct.unpack_from('<I', img, site)[0]
        matches.append((fn, {
            'site': site - fn,
            'exit': exit_at - fn,
            'orig': struct.pack('<I', orig_word).hex(),
            'cnt_reg': cnt_reg,
            'sub_reg': sub_reg,
            'off_num': off_num,
            'off_free': off_free,
        }))

    if len(matches) != 1:
        raise MatchError(f'expected 1 UVerifyOfflineLoadoutsAreEntitledState::OnEnter match, found {len(matches)}')
    return matches[0]


def _stub_verify_offline_skins(ctx):
    """Mirror GetAvailableCosmeticOfType: skip resetting skins when EntitlementsSet is empty."""
    f = ctx.found
    site = ctx.base + f['site']
    exit_at = ctx.base + f['exit']
    cnt, sub, off_num, off_free = f['cnt_reg'], f['sub_reg'], f['off_num'], f['off_free']
    ctx.site(site, f['orig'])
    stub = ctx.here()
    ctx.emit(CBNZW(cnt, ctx.here(), ctx.here() + 8))          # cbnz wCnt, check_sub
    ctx.emit(B(ctx.here(), exit_at))                          # b exit (hero count == 0)
    ctx.emit(_cbnzx(sub, ctx.here(), ctx.here() + 8))         # cbnz xSub, check_empty
    ctx.emit(B(ctx.here(), exit_at))                          # b exit (null subsystem)
    ctx.emit(_ldrw(16, sub, off_num))                         # ldr w16, [xSub, #off_num] (ArrayNum)
    ctx.emit(_ldrw(17, sub, off_free))                        # ldr w17, [xSub, #off_free] (NumFreeIndices)
    ctx.emit(_cmpw(16, 17))                                   # cmp w16, w17
    ctx.emit(BEQ(ctx.here(), ctx.here() + 8) | 1)             # b.ne run_loop
    ctx.emit(B(ctx.here(), exit_at))                          # b exit (empty EntitlementsSet)
    ctx.emit(B(ctx.here(), site + 4))                         # b site + 4 (run normal verification loop)
    ctx.put(site, [B(site, stub)], 'offline skins: skip Valorie reset when dynamic entitlements set is empty')


def _lr_dead_from(md, img, start, end):
    """Verify x30 (lr) is overwritten (by a call or epilogue reload) before anything reads it."""
    for pc in range(start, end, 4):
        w = struct.unpack_from('<I', img, pc)[0]
        if _bl_target(w, pc) is not None:
            return True
        ins = list(md.disasm(struct.pack('<I', w), pc))
        if len(ins) != 1:
            return False
        op = ins[0]
        try:
            read, written = op.regs_access()
        except Exception:
            return False
        if 'x30' in {op.reg_name(r) for r in read}:
            return False
        if 'x30' in {op.reg_name(r) for r in written}:
            return True
    return False


def _locate_lobby_disconnect_null_guard(module):
    """Locate URecentlyLeftUserSubsystem's unchecked GetPrimaryPlayerController()->GetHUD() call."""
    img = bytes(module.image)
    text_end = module.text_end
    class_str = _find_unique_bytes(img, text_end, 'URecentlyLeftUserSubsystem'.encode('utf-16le') + b'\x00\x00',
                                   'URecentlyLeftUserSubsystem string')
    reg_ptr = _find_unique_u64(img, text_end, class_str, 'URecentlyLeftUserSubsystem registration')
    static_class = struct.unpack_from('<Q', img, reg_ptr - 8)[0]
    if not (0 <= static_class < text_end and static_class % 4 == 0):
        raise MatchError(f'invalid URecentlyLeftUserSubsystem GetPrivateStaticClass address {static_class:#x}')

    # Walk GetPrivateStaticClass to recover RegisterNativeFunc (x3 passed to GetPrivateStaticClassBody with Name = class_str + 2)
    sc_end = _scan_func_end(img, text_end, static_class, max_insns=96)
    vals, reg_natives = {}, None
    for pc in range(static_class, sc_end, 4):
        w = struct.unpack_from('<I', img, pc)[0]
        if (t := _adrp_target(w, pc)) is not None:
            vals[w & 31] = t
        elif (t := _adr_target(w, pc)) is not None:
            vals[w & 31] = t
        elif (a := _add_imm(w)) is not None:
            d, n, imm = a
            if n in vals:
                vals[d] = vals[n] + imm
            else:
                vals.pop(d, None)
        elif (m := _mov_x(w)) is not None:
            if m[1] in vals:
                vals[m[0]] = vals[m[1]]
            else:
                vals.pop(m[0], None)
        elif _bl_target(w, pc) is not None:
            if vals.get(1) == class_str + 2 and 3 in vals:
                reg_natives = vals[3]
                break
            for r in range(19):
                vals.pop(r, None)
    if reg_natives is None or not (0 <= reg_natives < text_end and reg_natives % 4 == 0):
        raise MatchError('could not locate URecentlyLeftUserSubsystem native registration')

    handler_str = _find_unique_bytes(img, text_end, b'HandleControllerConnectionChange\x00',
                                     'HandleControllerConnectionChange string')
    rn_end = _scan_func_end(img, text_end, reg_natives, max_insns=160)
    vals, stores = {}, {}
    for pc in range(reg_natives, rn_end, 4):
        w = struct.unpack_from('<I', img, pc)[0]
        if (t := _adrp_target(w, pc)) is not None:
            vals[w & 31] = t
        elif (t := _adr_target(w, pc)) is not None:
            vals[w & 31] = t
        elif (a := _add_imm(w)) is not None:
            d, n, imm = a
            if n in vals:
                vals[d] = vals[n] + imm
            else:
                vals.pop(d, None)
        elif (m := _mov_x(w)) is not None:
            if m[1] in vals:
                vals[m[0]] = vals[m[1]]
            else:
                vals.pop(m[0], None)
        elif (w & 0xFFC00000) == 0xA9000000:
            # stp Xt, Xt2, [Xn, #off]
            rt, rn, rt2 = w & 31, (w >> 5) & 31, (w >> 10) & 31
            off = _signed((w >> 15) & 0x7F, 7) * 8
            if rt in vals:
                stores[(rn, off)] = vals[rt]
            if rt2 in vals:
                stores[(rn, off + 8)] = vals[rt2]
        elif (w & 0xFFC00000) == 0xF9000000:
            # str Xt, [Xn, #off]
            rt, rn = w & 31, (w >> 5) & 31
            off = ((w >> 10) & 0xFFF) * 8
            if rt in vals:
                stores[(rn, off)] = vals[rt]
        elif _bl_target(w, pc) is not None:
            for r in range(19):
                vals.pop(r, None)

    name_slots = [(rn, off) for (rn, off), v in stores.items() if v == handler_str]
    if len(name_slots) != 1:
        raise MatchError(f'expected 1 HandleControllerConnectionChange registration slot, found {len(name_slots)}')
    rn, off = name_slots[0]
    exec_fn = stores.get((rn, off + 8))
    direct_fn = stores.get((rn, off + 0x10))
    if not (exec_fn is not None and direct_fn is not None and 0 <= exec_fn < text_end and 0 <= direct_fn < text_end and exec_fn % 4 == 0 and direct_fn % 4 == 0):
        raise MatchError('could not recover HandleControllerConnectionChange exec/direct pointers')
    exec_end = _scan_func_end(img, text_end, exec_fn, max_insns=128)
    if not any(_bl_target(struct.unpack_from('<I', img, pc)[0], pc) == direct_fn for pc in range(exec_fn, exec_end, 4)):
        raise MatchError(f'HandleControllerConnectionChange exec thunk {exec_fn:#x} does not call {direct_fn:#x}')

    hud_iface_str = _find_unique_bytes(img, text_end, 'SpicewoodMainMenuHUDInterface'.encode('utf-16le') + b'\x00\x00',
                                       'SpicewoodMainMenuHUDInterface string')
    disc_msg_str = _find_unique_bytes(img, text_end, 'SecondaryPlayerInputDisconnectedMessage'.encode('utf-16le') + b'\x00\x00',
                                      'SecondaryPlayerInputDisconnectedMessage string')

    # Find the secondary-player disconnect helper called by HandleControllerConnectionChange
    direct_end = _scan_func_end(img, text_end, direct_fn, max_insns=256)
    helpers = []
    seen = set()
    for pc in range(direct_fn, direct_end, 4):
        callee = _bl_target(struct.unpack_from('<I', img, pc)[0], pc)
        if callee is None or callee in seen or not (0 <= callee < text_end):
            continue
        seen.add(callee)
        try:
            c_end = _scan_func_end(img, text_end, callee, max_insns=256)
        except MatchError:
            continue
        saw_hud = saw_msg = False
        for cpc in range(callee, c_end, 4):
            t = _bl_target(struct.unpack_from('<I', img, cpc)[0], cpc)
            if t is None:
                continue
            if not saw_hud and _refs_addr(img, text_end, t, hud_iface_str, depth=0):
                saw_hud = True
            if not saw_msg and _refs_addr(img, text_end, t, disc_msg_str, depth=0):
                saw_msg = True
        if saw_hud and saw_msg:
            helpers.append((callee, c_end))
    if len(helpers) != 1:
        raise MatchError(f'expected 1 secondary-player disconnect helper, found {len(helpers)}')
    fn, fn_end = helpers[0]

    # Locate: bl GetPrimaryPlayerController; bl GetHUD (ldr x0, [x0, #hud_off]; ret); cbz x0, fallback
    matches = []
    for pc in range(fn + 4, fn_end - 4, 4):
        prev_bl = _bl_target(struct.unpack_from('<I', img, pc - 4)[0], pc - 4)
        getter = _bl_target(struct.unpack_from('<I', img, pc)[0], pc)
        cbz = _cbz_x(struct.unpack_from('<I', img, pc + 4)[0], pc + 4)
        if prev_bl is None or getter is None or cbz is None:
            continue
        if not (0 <= prev_bl < text_end and 0 <= getter <= text_end - 8):
            continue
        if cbz[0] != 0 or not (pc + 4 < cbz[1] < fn_end):
            continue
        gw0, gw1 = struct.unpack_from('<II', img, getter)
        if (gw0 & 0xFFC003FF) != 0xF9400000 or gw1 != 0xD65F03C0:
            continue
        hud_off = ((gw0 >> 10) & 0xFFF) * 8
        fallback = cbz[1]
        if not any(_refs_addr(img, text_end, t, hud_iface_str, depth=0)
                   for bpc in range(pc + 8, fallback, 4)
                   if (t := _bl_target(struct.unpack_from('<I', img, bpc)[0], bpc)) is not None):
            continue
        if not (_lr_dead_from(module.md, img, pc + 4, fn_end) and _lr_dead_from(module.md, img, fallback, fn_end)):
            continue
        orig_word = struct.unpack_from('<I', img, pc)[0]
        matches.append((fn, {
            'site': pc - fn,
            'fallback': fallback - fn,
            'orig': struct.pack('<I', orig_word).hex(),
            'hud_off': hud_off,
        }))
    if len(matches) != 1:
        raise MatchError(f'expected 1 unchecked GetHUD site in {fn:#x}, found {len(matches)}')
    return matches[0]


def _stub_lobby_disconnect_null_guard(ctx):
    """Guard null APlayerController from GetPrimaryPlayerController(true) before GetHUD()."""
    f = ctx.found
    site = ctx.base + f['site']
    fallback = ctx.base + f['fallback']
    hud_off = f['hud_off']
    assert 0 <= hud_off < 0x8000 and hud_off % 8 == 0
    ctx.site(site, f['orig'])
    stub = ctx.here()
    ctx.emit(_cbnzx(0, ctx.here(), ctx.here() + 8))          # cbnz x0, load_hud
    ctx.emit(B(ctx.here(), fallback))                         # b fallback (null primary player controller)
    ctx.emit(LDRX(0, 0, hud_off // 8))                        # ldr x0, [x0, #hud_off] (inlined GetHUD)
    ctx.emit(B(ctx.here(), site + 4))                         # b site + 4 (cbz x0, fallback)
    ctx.put(site, [B(site, stub)], 'lobby disconnect: guard null player controller before GetHUD')


MATCH_STUBS = {'main': [
    {
        'name': 'offline skin verification skips empty entitlement set',
        'anchor': 'UVerifyOfflineLoadoutsAreEntitledState::OnEnter via Unreal class registration',
        'locate': _locate_verify_offline_skins,
        'stub': _stub_verify_offline_skins,
        'reviewed': [
            # 1.1.3.0 (v131072, main c6b32f4d3d4243ff190b082b4f6aea18): OnEnter at main+0x52ae400
            {'site': 0x1a0, 'exit': 0x23c, 'orig': 'e8040034', 'cnt_reg': 8, 'sub_reg': 20, 'off_num': 0x118, 'off_free': 0x144},
        ],
    },
    {
        'name': 'lobby disconnect null-player guard',
        'anchor': 'URecentlyLeftUserSubsystem::HandleControllerConnectionChange via Unreal class registration',
        'locate': _locate_lobby_disconnect_null_guard,
        'stub': _stub_lobby_disconnect_null_guard,
        'reviewed': [
            # 1.1.3.0 (v131072, main c6b32f4d3d4243ff190b082b4f6aea18): helper at main+0x52c9254
            {'site': 0x198, 'fallback': 0x1e4, 'orig': '217a7597', 'hud_off': 0x358},
        ],
    },
]}

BINDING = [
    {'what': 'offline skin verification skips empty entitlement set', 'now': 'game', 'goal': 'game', 'purpose': 'runtime',
     'checked': '1.1.3.0 (v131072) main: UVerifyOfflineLoadoutsAreEntitledState::OnEnter, UEntitledCosmeticsFunctionLibrary::GetAvailableCosmeticOfType, UDynamicEntitlementsHandlerSubsystem::HasEntitlement and offline login graphs verified by disassembly and NSO rewrite (2026-12-03)',
     'why': "a bug in the game's own offline login state (UVerifyOfflineLoadoutsAreEntitledState::OnEnter omits the empty-set fallback GetAvailableCosmeticOfType uses when no PlayFab JWT is cached); located across updates via Unreal class registration"},
    {'what': 'lobby disconnect null-player guard', 'now': 'game', 'goal': 'game', 'purpose': 'runtime',
     'checked': '1.1.3.0 (v131072) main: URecentlyLeftUserSubsystem::HandleControllerConnectionChange, helper main+0x52c9254, UGameInstance::GetPrimaryPlayerController, APlayerController::GetHUD and UDungeonsLocalPlayer::GetPreferredUniqueNetId verified by disassembly and NSO rewrite (2026-12-07)',
     'why': "a bug in the game's own disconnect handler (URecentlyLeftUserSubsystem chains GetPrimaryPlayerController(true)->GetHUD() without checking for null when offline has no valid UniqueNetId); located across updates via Unreal class registration"},
]
