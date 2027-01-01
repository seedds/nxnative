#!/usr/bin/env python3
"""Unity's frame-rate settings, found from the engine's internal calls and NVN device methods. patch_nso.py records their locations in main's fixups, and hle_fpslock.c
applies the profile's selected fps_target.
IL2CPP registers the engine's internal calls from two parallel tables in main's data: one of name strings ("UnityEngine.Application::set_targetFrameRate"), and right after it one of
the native functions, in the same order (relative relocations, so each entry is found through the module's relocations). Unity 2022.3 registers each module's internal calls in a loop
over a rodata table of 32-bit signed offsets from the table base to each name string and a parallel data table of relocated function pointers (icall_offset_table). Unity 2019.4 and
2017.4 register them from code instead, one call per name with the function in x1 and the name in x0 (icall_code). From the functions:
- Application.set_targetFrameRate stores its argument into a global int32 (adrp xN; str w0, [xN, #lo]), possibly behind a branch: UNITY_TARGET_FPS, that global's offset.
- QualitySettings.get_vSyncCount reads the current quality level's count: the QualitySettings object from a global (adrp; ldr xQ, [xP, #lo]) or from the engine's managers array
  (bl to mov w0, #K; b to adrp; add; ldr x0, [x8, w0, sxtw #3]: GetManagerFromContext(K)), the level index (ldrsw xI, [xQ, #IDX]), the levels (ldr xA, [xQ, #ARR]), the level
  (add xL, xA, xI, lsl #S, or mov wT, #SIZE followed by madd or smaddl), the count (ldr w0, [xL, #VSYNC]): UNITY_QS_PTR (the global), _IDX, _ARR, _SIZE, _VSYNC.
- Unity's NVN device can also wait for its own vblank period. Its setter writes the integer count and count / 60.0 seconds, and its vblank method on the same vtable
  compares elapsed time against 0.9 times that seconds field. The locator requires both method shapes and the engine's NVN thread name, independently of internal-call registration.
Found on The Rogue Prince of Persia 1.1.0 (Unity 6000.0.64f1): targetFrameRate at main+0x8d33de8, vSyncCount at [[main+0x90957d8]+0x20] + [[main+0x90957d8]+0x64] * 0x100 + 0x88,
which the game sets to 2 (present interval 2) and leaves targetFrameRate at -1. Checked on the Unity mains on the drives (2026-11-08): Donkey Kong Country Returns HD (6000.0.28f1)
has the same layout; Super Mario RPG (2021.3.15f1) reaches QualitySettings through GetManagerFromContext(11) and has levels of 0xa8 bytes with the count at +0x68, its
targetFrameRate setter behind a branch; Fire Emblem Engage (2020.3.18f1) the same as Super Mario RPG. Pokémon Brilliant Diamond (2019.4) registers from code and keeps a frame in
the manager getter; Return of the Obra Dinn (2017.4) registers from code (get_vSyncCount only), its managers-array lookup adding the index before an offset load. Unity 2022.3
(Dungeons 4, 2022.3.31f1) registers each module from a relative int32 offset table in rodata and a relocated function table in data: targetFrameRate at main+0xf368668, vSyncCount at
[[main+0xf63f2e0]+0x30] + [[main+0xf63f2e0]+0x74] * 0xf8 + 0x88.
Usage on its own: unity_fps.py <module>... (what it finds in each)"""
import os, re, struct, sys

TFR, VSYNC = 'UnityEngine.Application::set_targetFrameRate', 'UnityEngine.QualitySettings::get_vSyncCount'
RET = 0xD65F03C0

def adrp_page(w, pc):
    imm = ((((w >> 5) & 0x7FFFF) << 2) | ((w >> 29) & 3)) << 12
    if imm & (1 << 32): imm -= 1 << 33
    return (pc & ~0xFFF) + imm
def is_adrp(w): return (w & 0x9F000000) == 0x90000000
def branch(w, pc):   # the target of b / bl at pc
    off = (w & 0x3FFFFFF) << 2
    return pc + (off - (1 << 28) if off & (1 << 27) else off)

def relocated(img):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from loader_census import got_values
    return got_values(img)

def _name_at(img, ro_off, data_off, v):
    if not ro_off <= v < data_off: return None
    e = img.find(b'\0', v, v + 256)
    s = img[v:e] if e > v else b''
    return s.decode() if b'::' in s and s.isascii() else None


def icall_table(img, rel, ro_off, data_off):
    """{internal call name: native function offset} from the name table and the function table right after it, or {} when main has neither (not Unity, or another layout)"""
    key = img.find(b'\0' + TFR.encode() + b'\0')
    if key < 0: return {}
    slot = next((a for a, v in rel.items() if v == key + 1), None)
    if slot is None: return {}
    start = end = slot
    while _name_at(img, ro_off, data_off, rel.get(start - 8, -1)): start -= 8
    while _name_at(img, ro_off, data_off, rel.get(end, -1)): end += 8
    n = (end - start) // 8
    if not all(0 < rel.get(end + 8 * i, 0) < ro_off for i in range(n)): return {}   # the functions right after the names, one per name
    return {_name_at(img, ro_off, data_off, rel[start + 8 * i]): rel[end + 8 * i] for i in range(n)}


_LDRSW_LSL2 = re.compile(b'.[\x78-\x7b][\xa0-\xbf]\xb8', re.DOTALL)


def icall_offset_table(img, rel, text_end, ro_off, data_off, names):
    """{internal call name: native function offset} from Unity 2022.3's per-module registration loops: a rodata table of int32 offsets from the table base to each name string and a
    parallel relocated function table (ldrsw xO,[xT,xI,lsl #2]; add x0,xT,xO; ldr x1,[xF,xI,lsl #3]; bl reg; add xI,xI,#1; cmp xI,#N|xC; b.ne loop). Any name mapped to two distinct
    functions is rejected."""
    if not any(img.find(b'\0' + nm.encode() + b'\0', ro_off, data_off) >= 0 for nm in names):
        return {}
    seen: dict[str, set[int]] = {}
    for m in _LDRSW_LSL2.finditer(img, 0, text_end):
        a = m.start()
        if a % 4 or a + 28 > text_end: continue
        u0, u1, u2, u3, u4, u5, u6 = struct.unpack_from('<7I', img, a)
        o, t, idx = u0 & 31, (u0 >> 5) & 31, (u0 >> 16) & 31
        if 31 in (o, t, idx): continue
        # Allow add x0 / ldr x1 in either order before bl.
        if (u1 & 0xFFE0FC1F) == 0x8B000000 and {(u1 >> 5) & 31, (u1 >> 16) & 31} == {t, o} and (u2 & 0xFFE0FC1F) == 0xF8607801 and ((u2 >> 16) & 31) == idx:
            f = (u2 >> 5) & 31
        elif (u2 & 0xFFE0FC1F) == 0x8B000000 and {(u2 >> 5) & 31, (u2 >> 16) & 31} == {t, o} and (u1 & 0xFFE0FC1F) == 0xF8607801 and ((u1 >> 16) & 31) == idx:
            f = (u1 >> 5) & 31
        else: continue
        if f == 31 or (u3 & 0xFC000000) != 0x94000000 or u4 != (0x91000400 | idx << 5 | idx): continue
        if (u6 & 0xFF00001F) != 0x54000001: continue
        off = (u6 >> 5) & 0x7FFFF
        if off - ((off & 0x40000) << 1) != -6: continue
        # Resolve loop prologue (index = 0, table bases T and F, optional register bound C).
        pages: dict[int, int] = {}; addrs: dict[int, int] = {}; imms: dict[int, int] = {}
        for pc in range(max(0, a - 64), a, 4):
            u = struct.unpack_from('<I', img, pc)[0]
            if u == RET or (u & 0x7C000000) == 0x14000000:
                pages.clear(); addrs.clear(); imms.clear(); continue
            d = u & 31
            if is_adrp(u): pages[d] = adrp_page(u, pc); addrs[d] = pages[d]; imms.pop(d, None)
            elif (u & 0xFFC00000) == 0x91000000:
                rn = (u >> 5) & 31
                if rn in pages: addrs[d] = pages[rn] + ((u >> 10) & 0xFFF)
                else: addrs.pop(d, None)
                pages.pop(d, None); imms.pop(d, None)
            elif u in (0xAA1F03E0 | d, 0x2A1F03E0 | d):
                imms[d] = 0; pages.pop(d, None); addrs.pop(d, None)
            elif (u & 0x7F800000) == 0x52800000:   # movz wD/xD, #imm{, lsl #s}
                imms[d] = ((u >> 5) & 0xFFFF) << (((u >> 21) & 3) * 16); pages.pop(d, None); addrs.pop(d, None)
            elif (u & 0x7F800000) == 0x72800000 and d in imms:   # movk
                sh = ((u >> 21) & 3) * 16; imms[d] = (imms[d] & ~(0xFFFF << sh)) | (((u >> 5) & 0xFFFF) << sh)
            elif (u & 0x0A000000) != 0x08000000 or (u >> 22) & 1:
                pages.pop(d, None); addrs.pop(d, None); imms.pop(d, None)
        if imms.get(idx) != 0: continue
        if (u5 & 0xFF8003FF) == (0xF100001F | idx << 5):
            n = ((u5 >> 10) & 0xFFF) << (12 if (u5 >> 22) & 1 else 0)
        elif (u5 & 0xFFE0FFFF) == (0xEB00001F | idx << 5):
            n = imms.get((u5 >> 16) & 31, 0)
        else: continue
        T, F = addrs.get(t), addrs.get(f)
        if not n or T is None or F is None or T % 4 or F % 8: continue
        if not (ro_off <= T and T + 4 * n <= data_off and data_off <= F and F + 8 * n <= len(img)): continue
        entries = []
        for i in range(n):
            sa = T + struct.unpack_from('<i', img, T + 4 * i)[0]
            nm = _name_at(img, ro_off, data_off, sa)
            fn = rel.get(F + 8 * i, 0)
            if not nm or not 0 < fn < text_end:
                entries = None; break
            entries.append((nm, fn))
        if entries is None: continue
        for nm, fn in entries:
            seen.setdefault(nm, set()).add(fn)
    return {nm: next(iter(fns)) for nm, fns in seen.items() if len(fns) == 1}

def icall_code(img, rel, text_end, ro_off, data_off, names):
    """{internal call name: native function offset} for those of names that main registers from code (Unity 2019.4, Pokémon Brilliant Diamond: adrp x1; ldr x1, [x1, #slot], the
    function through a relocated GOT slot, or adrp x1; add x1, the function itself; then adrp x0; add x0, the name; then bl the register call), each registered exactly once"""
    w = lambda a: struct.unpack_from('<I', img, a)[0]
    out = {}
    for name in names:
        s = img.find(b'\0' + name.encode() + b'\0', ro_off, data_off) + 1
        if s <= 0: continue
        lo, page, fns = s & 0xFFF, s & ~0xFFF, set()
        word = 0x91000000 | lo << 10   # add x0, x0, #lo (Rd = Rn = 0)
        for m in re.finditer(re.escape(struct.pack('<I', word)), img[:text_end]):
            j = m.start()
            if j % 4 or j < 16 or not is_adrp(w(j - 4)) or w(j - 4) & 31 or adrp_page(w(j - 4), j - 4) != page: continue
            if (w(j + 4) & 0xFC000000) != 0x94000000: continue                                       # bl the register call
            p, l = w(j - 12), w(j - 8)                                                                 # the function into x1, just before
            if not is_adrp(p) or p & 31 != 1: continue
            if (l & 0xFFC003FF) == 0xF9400021: f = rel.get(adrp_page(p, j - 12) + ((l >> 10) & 0xFFF) * 8)   # ldr x1, [x1, #slot]
            elif (l & 0xFFC003FF) == 0x91000021: f = adrp_page(p, j - 12) + ((l >> 10) & 0xFFF)            # add x1, x1, #lo
            else: continue
            if f is not None and 0 <= f < text_end: fns.add(f)
        if len(fns) == 1: out[name] = fns.pop()
    return out

def follow(img, f, text_end, hops=2):
    """f, or where the unconditional branches it starts with lead (up to hops of them: an internal call may be a thunk), or None outside the text"""
    for _ in range(hops):
        u = struct.unpack_from('<I', img, f)[0]
        if (u & 0xFC000000) != 0x14000000: break
        f = branch(u, f)
        if not 0 <= f < text_end: return None
    return f

def target_fps(img, f, text_end):
    """The global int32 the targetFrameRate setter stores w0 into (adrp xN, then str w0, [xN, #lo] among its first instructions), or None"""
    f = follow(img, f, text_end)
    if f is None: return None
    page = {}
    for i in range(8):
        a = f + 4 * i; u = struct.unpack_from('<I', img, a)[0]
        if is_adrp(u): page[u & 31] = adrp_page(u, a); continue
        if (u & 0xFFC00000) == 0xB9000000 and u & 31 == 0:   # str w0, [xN, #imm]
            n = (u >> 5) & 31
            return page[n] + ((u >> 10) & 0xFFF) * 4 if n in page else None
        if u == RET: return None
    return None

def context_global(img, f, text_end):
    """The managers-array slot a manager getter reads (mov w0, #K; b H, with H: adrp x8; add x8, x8, #lo; ldr x0, [x8, w0, sxtw #3]), or None. Unity 2019.4 (Pokémon Brilliant
    Diamond) keeps a frame: stp x29, x30, [sp, #-16]!; mov x29, sp; mov w0, #K; bl H; ldp x29, x30, [sp], #16; ret; Unity 2018.4 without a frame pointer saves only x30:
    str x30, [sp, #-16]!; mov w0, #K; bl H; ldr x30, [sp], #16; ret"""
    w = lambda a: struct.unpack_from('<I', img, a)[0]
    framed = f + 24 <= text_end and w(f) == 0xA9BF7BFD and w(f + 4) == 0x910003FD and w(f + 16) == 0xA8C17BFD and w(f + 20) == RET
    lr_only = not framed and f + 20 <= text_end and w(f) == 0xF81F0FFE and w(f + 12) == 0xF84107FE and w(f + 16) == RET
    if framed: f += 8
    elif lr_only: f += 4
    u = w(f)
    if (u & 0xFFE0001F) != 0x52800000: return None   # mov w0, #K
    v = w(f + 4)
    if (v & 0xFC000000) != (0x94000000 if (framed or lr_only) else 0x14000000): return None   # b H (bl H when saving return address)
    h = branch(v, f + 4)
    if not 0 <= h < text_end - 12: return None
    a, b, c, d = w(h), w(h + 4), w(h + 8), w(h + 12)
    if not is_adrp(a) or (b & 0xFFC00000) != 0x91000000 or (b >> 5) & 31 != a & 31: return None
    base, r = adrp_page(a, h) + ((b >> 10) & 0xFFF), b & 31
    if (c & 0xFFE0FC00) == 0xF860D800 and (c >> 5) & 31 == r and (c >> 16) & 31 == 0: return base + 8 * ((u >> 5) & 0xFFFF)   # ldr x0, [xR, w0, sxtw #3]
    # Unity 2017.4 (Return of the Obra Dinn): add xR, xR, w0, sxtw #3; ldr x0, [xR, #off]
    if (c & 0xFFE0FC00) == 0x8B20CC00 and (c >> 16) & 31 == 0 and c & 31 == (c >> 5) & 31 == r and (d & 0xFFC003FF) == 0xF9400000 | r << 5:
        return base + ((d >> 10) & 0xFFF) * 8 + 8 * ((u >> 5) & 0xFFFF)
    return None

def vsync_count(img, f, text_end):
    """(QualitySettings global, level index offset, levels offset, level size, count offset) from the vSyncCount getter, read straight-line, or None"""
    f = follow(img, f, text_end)
    if f is None: return None
    regs: dict[int, tuple] = {}   # register → ('page', address) / ('q',) / ('idx',) / ('arr',) / ('imm', value) / ('lvl', size)
    q = idx = arr = None
    for i in range(24):
        a = f + 4 * i; u = struct.unpack_from('<I', img, a)[0]
        d, n, m = u & 31, (u >> 5) & 31, (u >> 16) & 31
        if u == RET: return None   # returned before the count was read
        if is_adrp(u): regs[d] = ('page', adrp_page(u, a))
        elif (u & 0xFC000000) == 0x94000000:   # bl: a manager getter, its result in x0
            t = branch(u, a)
            q = context_global(img, t, text_end) if 0 <= t < text_end - 8 else None
            if q is None: return None
            regs = {0: ('q',)}
        elif (u & 0xFFC00000) == 0xF9400000:   # ldr xD, [xN, #imm]
            r = regs.get(n); imm = ((u >> 10) & 0xFFF) * 8
            if r and r[0] == 'page' and q is None: q = r[1] + imm; regs[d] = ('q',)
            elif r and r[0] == 'q': arr = imm; regs[d] = ('arr',)
            else: regs.pop(d, None)
        elif (u & 0xFFC00000) == 0xB9800000:   # ldrsw xD, [xN, #imm]
            if regs.get(n, ('',))[0] == 'q': idx = ((u >> 10) & 0xFFF) * 4; regs[d] = ('idx',)
            else: regs.pop(d, None)
        elif (u & 0x7FE00000) == 0x52800000:   # mov wD / xD, #imm
            regs[d] = ('imm', (u >> 5) & 0xFFFF)
        elif (u & 0xFFE00000) == 0x8B000000 and (u >> 22) & 3 == 0:   # add xD, xN, xM, lsl #s
            if regs.get(n, ('',))[0] == 'arr' and regs.get(m, ('',))[0] == 'idx': regs[d] = ('lvl', 1 << ((u >> 10) & 63))
            else: regs.pop(d, None)
        elif (u & 0xFFE08000) in (0x9B000000, 0x9B200000):   # madd xD, xN, xM, xA or smaddl xD, wN, wM, xA
            ri, rt, ra = regs.get(n, ('',)), regs.get(m, ('',)), regs.get((u >> 10) & 31, ('',))
            if ri[0] == 'idx' and rt[0] == 'imm' and ra[0] == 'arr': regs[d] = ('lvl', rt[1])
            else: regs.pop(d, None)
        elif (u & 0xFFC00000) == 0xB9400000:   # ldr wD, [xN, #imm]: the count, from the level
            r = regs.get(n, ('',))
            return (q, idx, arr, r[1], ((u >> 10) & 0xFFF) * 4) if r[0] == 'lvl' and d == 0 and None not in (q, idx, arr) else None
        elif (u & 0x0A000000) != 0x08000000 or (u >> 22) & 1: regs.pop(d, None)   # anything else that may write a register (stores and FP loads do not)
    return None


_NVN_SET_STORE = re.compile(re.escape(struct.pack('<4I', 0x1e220020, 0x52a84e09, 0x1e270121, 0xb9000101)))
_NVN_WAIT_READ = struct.pack('<4I', 0xbd4002c0, 0x1e22c000, 0xc8dffea8, 0x9e670101)
_NVN_WAIT_COMPARE = struct.pack('<3I', 0x1e623821, 0x1e690800, 0x1e602020)  # subtract timestamps, multiply period by 0.9, compare
_NVN_ADJACENT_SET_SCALE = re.compile(re.escape(struct.pack('<3I', 0x1e220020, 0x52a84e08, 0x1e270101)))
_NVN_ADJACENT_WAIT_COMPARE = re.compile(re.escape(struct.pack('<4I', 0x1e623821, 0x1e6a0800, 0x1e602020, 0x54000185)))


def _adrp_add(page, add, at, reg):
    if page & 0x9f00001f != 0x90000000 | reg or add & 0xffc003ff != 0x91000000 | reg << 5 | reg:
        return None
    return adrp_page(page, at) + ((add >> 10) & 0xfff)


def _nvn_wait_reads(img, wait, text_end, period):
    # The wait loads the period through x22 and the vblank stamp through x21.
    # The intervening instructions build the 0.9 literal and the SDK wait's arguments.
    # Returns None if not matched, False if matched without a verified fresh-stamp wait,
    # or True if the waiter also independently waits for and consumes a newer nonzero stamp.
    if not 0 < wait < text_end or wait % 4:
        return None
    at = img.find(_NVN_WAIT_READ, wait, min(wait + 0x140, text_end))
    if at < wait + 48 or at % 4 or at + 32 > text_end:
        return None
    p = struct.unpack_from('<12I', img, at - 48)
    consumed_load = struct.unpack_from('<I', img, at + 16)[0]
    if not (_adrp_add(p[1], p[2], at - 44, 22) == period and
            _adrp_add(p[4], p[5], at - 32, 21) is not None and
            _adrp_add(p[9], p[10], at - 12, 19) is not None and
            p[8] & 0x9f00001f == 0x90000014 and
            (p[0], p[3], p[6], p[7], p[11]) == (0xb202e7e8, 0xf29999a8, 0xf2e7fd88, 0x9e670109, 0x1400000c) and
            consumed_load & 0xffc003ff == 0xfd400282 and
            img[at + 20:at + 32] == _NVN_WAIT_COMPARE):
        return None
    if at + 88 <= text_end:
        consumed_imm = consumed_load & 0x003ffc00
        tail = struct.unpack_from('<14I', img, at + 32)
        fresh = (0xc8dffea8, 0xfd400281 | consumed_imm, 0x9e670100, 0x1e602020, 0x54fffe24,
                 0xc8dffea8, 0xf240f91f, 0x54fffee1, 0x17ffffed)
        if tail[:2] == (0x54000185, 0xaa1303e0) and tail[2] & 0xfc000000 == 0x94000000 and tail[3:12] == fresh:
            saved = tail[12] & 31
            write_consumed = (struct.unpack_from('<I', img, at + 88)[0]
                              if tail[13] == 0x1e693900 and at + 92 <= text_end else tail[13])
            if (saved not in (20, 21, 31) and tail[12] == (0xc8dffea0 | saved) and
                    write_consumed == (0xf9000280 | consumed_imm | saved)):
                return True
    return False


def _nvn_adjacent_wait_reads(img, wait, text_end, period):
    # This layout loads the period directly from an ADRP page and keeps the
    # 0.9 threshold in d10. The current and consumed stamps share a base register.
    for match in _NVN_ADJACENT_WAIT_COMPARE.finditer(img, wait + 60, min(wait + 0x140, text_end)):
        at = match.start() - 20
        if at % 4 or at + 92 > text_end:
            continue
        load, convert, current, to_float, consumed = struct.unpack_from('<5I', img, at)
        period_reg, stamp_reg = (load >> 5) & 31, (current >> 5) & 31
        # Both bases survive the wait call. x19 holds the event object.
        if not (20 <= stamp_reg <= 28 and 20 <= period_reg <= 28 and stamp_reg != period_reg):
            continue
        stamp_base = stamp_reg << 5
        read_current = 0xc8dffc08 | stamp_base   # ldar x8, [stamp]
        if (load & 0xffc0001f != 0xbd400000 or (convert, current, to_float, consumed) !=
                (0x1e22c000, read_current, 0x9e670101, 0xfd400802 | stamp_base)):
            continue
        # The entry jump must reach the fresh-stamp check before testing the period.
        padding = 4 if struct.unpack_from('<I', img, at - 4)[0] == 0xd503201f else 0
        prefix = at - 40 - padding
        if prefix < wait:
            continue
        w = struct.unpack_from('<10I', img, prefix)
        if ((w[0], w[3], w[7], w[8]) != (0xb202e7e8, 0xf29999a8, 0xf2e7fd88, 0x9e67010a) or
                w[9] & 0xfc000000 != 0x14000000 or branch(w[9], prefix + 36) != at + 44 or
                _adrp_add(w[1], w[2], prefix + 4, stamp_reg) is None or _adrp_add(w[5], w[6], prefix + 20, 19) is None or
                w[4] & 0x9f00001f != 0x90000000 | period_reg or
                adrp_page(w[4], prefix + 16) + ((load >> 10) & 0xfff) * 4 != period):
            continue
        # Check the wait for a newer, nonzero stamp and its consumption on exit.
        loop = struct.unpack_from('<14I', img, at + 36)
        fresh = (read_current, 0xfd400801 | stamp_base, 0x9e670100, 0x1e602020, 0x54fffe24,
                 read_current, 0xf240f91f, 0x54fffee1, 0x17ffffed)
        if loop[0] != 0xaa1303e0 or loop[1] & 0xfc000000 != 0x94000000 or loop[2:11] != fresh:
            continue
        saved = loop[11] & 31
        write_consumed = loop[13] if loop[12] == 0x1e693900 else loop[12]
        if (saved not in (stamp_reg, 31) and loop[11] == (0xc8dffc00 | stamp_base | saved) and
                write_consumed == (0xf9000800 | stamp_base | saved)):
            return True
    return False


def _nvn_setters(img, rel, text_end):
    for m in _NVN_SET_STORE.finditer(img, 28, text_end):
        at = m.start() - 28
        if at % 4 or at + 60 > text_end:
            continue
        w = struct.unpack_from('<15I', img, at)
        # cmp/csinc clamps w1 to at least 1. Skip the two stores if the count is unchanged.
        if (w[0] & 0x9f00001f != 0x90000008 or w[2] & 0xffc003ff != 0xf9400108 or
                (w[1], *w[3:7]) != (0x7100043f, 0x1a9f8421, 0xb9400109, 0x6b01013f, 0x540001a0) or
                w[13:] != (0x1e211800, 0xbd000100)):
            continue
        count = rel.get(adrp_page(w[0], at) + ((w[2] >> 10) & 0xfff) * 8)
        period = _adrp_add(w[11], w[12], at + 44, 8)
        yield at, count, period
    for m in _NVN_ADJACENT_SET_SCALE.finditer(img, 28, text_end):
        at = m.start() - 28
        if at % 4 or at + 84 > text_end:
            continue
        w = struct.unpack_from('<21I', img, at)
        # A direct count load, clamp and same-count return, followed by
        # count / 60.0 and two adjacent stores before the NVN tail call.
        if (w[0] & 0x9f00001f != 0x90000008 or w[2] & 0xffc003ff != 0xb9400108 or
                (w[1], *w[3:7]) != (0x7100043f, 0x1a9f8421, 0x6b01011f, 0x54000041, RET) or
                w[10] & 0x9f00001f != 0x90000008 or w[11] & 0x9f00001f != 0x90000009 or
                w[12] & 0xffc003ff != 0xf9400108 or w[15] & 0xffc003ff != 0xf9400120 or
                w[16:] != (0xb9000141, 0x1e211800, 0xf9400102, 0xbd000540, 0xd61f0040)):
            continue
        count = adrp_page(w[0], at) + ((w[2] >> 10) & 0xfff) * 4
        if _adrp_add(w[13], w[14], at + 52, 10) == count:
            yield at, count, count + 4


def nvn_vblank(img, rel, text_end, ro_off, data_off):
    """Find one pair of NVN device timing globals through their setter and waiter."""
    if img.find(b'GfxDeviceNvn.GPUEndFrameThread\0', ro_off, data_off) < 0:
        return None
    matches = set()
    for at, count, period in _nvn_setters(img, rel, text_end):
        if (count is None or period is None or count == period or
                any(v % 4 or not data_off <= v <= len(img) - 4 for v in (count, period))):
            continue
        # In the reviewed NVN vtables the vblank method precedes SetVSyncCount by 11 slots.
        for slot, fn in rel.items():
            if fn != at or slot < data_off + 0x58 or slot % 8:
                continue
            wait = rel.get(slot - 0x58, 0)
            if 0 < wait < text_end and wait % 4 == 0:
                if _nvn_adjacent_wait_reads(img, wait, text_end, period):
                    matches.add((count, period, True))
                else:
                    single = _nvn_wait_reads(img, wait, text_end, period)
                    if single is not None:
                        matches.add((count, period, single))
    return matches.pop() if len(matches) == 1 else None


def find(img, text_end, ro_off, data_off):
    """Return the recognized frame-rate settings and a reason. A known internal call with an unread setter or getter gives a red reason."""
    rel = relocated(img)
    calls = icall_table(img, rel, ro_off, data_off) or icall_offset_table(img, rel, text_end, ro_off, data_off, (TFR, VSYNC)) or icall_code(img, rel, text_end, ro_off, data_off, (TFR, VSYNC))
    out, why = {}, []
    if TFR in calls:
        g = target_fps(img, calls[TFR], text_end)
        if g is not None and g >= data_off: out['target'] = g; why.append(f'targetFrameRate at {g:#x}')
        else: why.append(f'[RED] targetFrameRate setter at {calls[TFR]:#x} not read')
    if VSYNC in calls:
        v = vsync_count(img, calls[VSYNC], text_end)
        if v is not None and v[0] >= data_off: out['qs'] = v; why.append(f'vSyncCount at [[{v[0]:#x}]+{v[2]:#x}] + [[{v[0]:#x}]+{v[1]:#x}] * {v[3]:#x} + {v[4]:#x}')
        else: why.append(f'[RED] vSyncCount getter at {calls[VSYNC]:#x} not read')
    nvn = nvn_vblank(img, rel, text_end, ro_off, data_off)
    if nvn:
        count, period, single_vblank = nvn
        out['nvn'] = count, period
        if single_vblank: out['nvn_single_vblank'] = True
        why.append(f'NVN vblank interval at {count:#x}, period at {period:#x}' + (' with a fresh-stamp wait' if single_vblank else ''))
    if calls: return out, f'Unity internal calls ({len(calls)}): ' + ', '.join(why)
    return out, 'Unity ' + why[0] if why else 'no Unity internal-call table'

if __name__ == '__main__':
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import nso
    for path in sys.argv[1:]:
        try: m = nso.read(path)
        except nso.Error as e: print(f'{path}\t-\t{e}'); continue
        out, why = find(bytes(m.image), m.text_end, m.segments[1][0], m.segments[2][0])
        print(f'{path}\t{m.build_id[:16].hex()}\t{why}')
