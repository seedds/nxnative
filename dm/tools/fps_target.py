#!/usr/bin/env python3
"""A target frame rate the game steps by, found in main by the code that reads and sets it, without a build ID: patch_nso.py writes its place into main's fixups (FPS_TARGET_PTR, the
global pointer's offset, and FPS_TARGET_FIELD, the field's offset in the object it points to), and the host writes the profile's fps_target there (hle_fpslock.c).
For an int32 frame rate, readers load it into a float register, convert it and divide 60.0 by it: the vsyncs one frame stands for, by which
they step the game (ldr sN, [xB, #F]; scvtf sC, sN; fdiv sD, s60, sC, the 60.0 made by movz wK, #0x4270, lsl #16 and fmov). The game sets it with an immediate 30 or 60 (str wK, [xB, #F]).
The object's address is loaded from the global each time: ldr xB, [xA], xA made by adrp + add (the global) or adrp + ldr (its GOT slot, the module's relative relocations applied).
A field with at least MIN_READERS such readers and a store of 30 is the target; exactly one must be, or nothing is written (two give a [RED] line).
Found on Fire Emblem Fortune's Weave v131072 (Intelligent Systems' engine, its gxc graphics object; 59 readers, 30 set where gameplay starts and 60 for the title and menus, and its present
asks for interval 60 / target). Checked on 100 mains on the drives (2026-11-03): it finds 55 of those 59 readers, and not one reader in any other main, Paper Mario: The Origami King
and The Thousand-Year Door (Intelligent Systems' older engine) among them.
Usage on its own: fps_target.py <module>... (what it finds in each)"""
import struct, sys, os

# A reader is the division of 60.0 by the field. Fortune's Weave has 59; a lone division of 60 by an int field (a rate in a menu, a timer) must not count as the game's step
MIN_READERS = 8
SIXTY = 0x42700000   # 60.0f

def adrp_page(w, pc):
    imm = ((((w >> 5) & 0x7FFFF) << 2) | ((w >> 29) & 3)) << 12
    if imm & (1 << 32): imm -= 1 << 33
    return (pc & ~0xFFF) + imm
def is_adrp(w): return (w & 0x9F000000) == 0x90000000
def movz_w(w):   # movz wD, #imm{, lsl #16}: (d, value), or None
    if (w & 0xFF800000) != 0x52800000: return None
    return w & 31, ((w >> 5) & 0xFFFF) << (16 * ((w >> 21) & 1))

def writes(u):   # the general register an instruction writes, roughly: Rd of anything but stores, branches and FP / SIMD loads (None)
    if (u & 0x0A000000) == 0x08000000:   # loads and stores
        if not (u >> 22) & 1 or (u >> 26) & 1: return None   # a store, or a load into an FP / SIMD register
        return u & 31
    if (u & 0x1C000000) == 0x14000000: return None   # branches, system instructions
    if (u & 0x1F000000) == 0x1E000000 and (u >> 29) & 1 == 0 and (u & 0xFFFFFC00) not in (0x1E260000, 0x9E660000): return None   # FP data processing (fmov wD, sN writes a general one)
    return u & 31

def relocated(img):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from loader_census import got_values
    return got_values(img)

def globals_of(img):
    """global_of(i, b): the global whose value register xB holds at word offset i (ldr xB, [xA] a few words before, xA the global's address made by adrp + add, or loaded from
    its GOT slot by adrp + ldr, the module's relative relocations applied), or None. Also used by ue_fixed_rate.py (Unreal's GEngine)"""
    word = lambda a: struct.unpack_from('<I', img, a)[0]
    rel = None
    def page_of(i, a):
        """The page adrp xA made a few words before word offset i, with xA written by nothing in between, or None"""
        for k in range(i - 4, max(0, i - 24), -4):
            u = word(k)
            if is_adrp(u) and u & 31 == a: return adrp_page(u, k)
            if writes(u) == a: return None
        return None
    def global_of(i, b):
        """The global whose value xB holds at word offset i (ldr xB, [xA] a few words before, xA the global's address), or None"""
        nonlocal rel
        for k in range(i - 4, max(0, i - 40), -4):
            u = word(k)
            if u & 31 == b and (u & 0xFFC00000) == 0xF9400000:   # ldr xB, [xA, #imm]
                if (u >> 10) & 0xFFF: return None
                a = (u >> 5) & 31
                for k2 in range(k - 4, max(0, k - 32), -4):
                    v = word(k2)
                    if v & 31 != a: continue
                    if (v & 0xFFC00000) == 0x91000000 and (v >> 5) & 31 == a:   # add xA, xA, #lo
                        page = page_of(k2, a)
                        return page + ((v >> 10) & 0xFFF) if page is not None else None
                    if (v & 0xFFC00000) == 0xF9400000 and (v >> 5) & 31 == a:   # ldr xA, [xA, #got]: the GOT slot
                        page = page_of(k2, a)
                        if page is None: return None
                        if rel is None: rel = relocated(img)
                        return rel.get(page + ((v >> 10) & 0xFFF) * 8)
                    return None
                return None
            if writes(u) == b: return None   # xB written by something else
        return None
    return global_of

def find(img, text_end, ro_off, data_off):
    """(offset of the global pointer, offset of the field, reason), or (None, None, why not); why starts '[RED] ' when more than one field qualifies"""
    word = lambda a: struct.unpack_from('<I', img, a)[0]
    global_of = globals_of(img)
    readers, stores = {}, {}
    for i in range(0, text_end, 4):
        u = word(i)
        if (u & 0xFFC00000) == 0xBD400000:   # ldr sT, [xB, #F]
            t, b, f = u & 31, (u >> 5) & 31, ((u >> 10) & 0xFFF) * 4
            conv = next((k for k in range(i + 4, min(text_end, i + 24), 4) if (word(k) & 0xFFFFFFE0) == 0x5E21D800 | t << 5), None)   # scvtf sC, sT
            if conv is None: continue
            c = word(conv) & 31
            div = next((k for k in range(conv + 4, min(text_end, conv + 20), 4) if (word(k) & 0xFFE0FC00) == 0x1E201800 and (word(k) >> 16) & 31 == c), None)   # fdiv sD, sM, sC
            if div is None: continue
            m = (word(div) >> 5) & 31
            fm = next((k for k in range(div - 4, max(0, div - 48), -4) if (word(k) & 0xFFFFFC1F) == 0x1E270000 | m), None)   # fmov sM, wK
            if fm is None or not any((z := movz_w(word(k))) and z == ((word(fm) >> 5) & 31, SIXTY) for k in range(fm - 4, max(0, fm - 32), -4)): continue
            g = global_of(i, b)
            if g is not None and g >= data_off: readers.setdefault((g, f), []).append(i)
        elif (u & 0xFFC00000) == 0xB9000000:   # str wK, [xB, #F]
            k_, b, f = u & 31, (u >> 5) & 31, ((u >> 10) & 0xFFF) * 4
            val = next((z[1] for k in range(i - 4, max(0, i - 32), -4) if (z := movz_w(word(k))) and z[0] == k_), None)
            if val not in (30, 60): continue
            g = global_of(i, b)
            if g is not None and g >= data_off: stores.setdefault((g, f), []).append((i, val))
    found = [(g, f) for (g, f), r in readers.items() if len(r) >= MIN_READERS and any(v == 30 for _, v in stores.get((g, f), ()))]
    if not found:
        best = max(readers.items(), key=lambda x: len(x[1]), default=None)
        return None, None, 'no target frame rate' + (f' (most readers: {len(best[1])} of [{best[0][0]:#x}]+{best[0][1]:#x}, stores {[v for _, v in stores.get(best[0], ())]})' if best else '')
    if len(found) > 1: return None, None, '[RED] target frame rate: ' + ', '.join(f'[{g:#x}]+{f:#x}' for g, f in found) + ' qualify'
    g, f = found[0]
    st = stores[(g, f)]
    return g, f, f'target frame rate at [{g:#x}]+{f:#x}: {len(readers[(g, f)])} readers of 60 / target, set to ' + ', '.join(f'{v} at {a:#x}' for a, v in st)


def _find_re_engine_all(img, text_end, data_off, data_end=None):
    """Find the float MaxFps of via.Application and its GameThread loop read site(s).

    Returns (ptr, field, cap_sites, why) where cap_sites is a sorted tuple of
    (cap_pc, cap_insn) for the ldr s1,[x19,#MaxFps] instructions inside the
    reviewed GameThread timing loop.
    """
    if not all(name in img for name in (b'via.Application\0', b'get_MaxFps\0', b'set_MaxFps\0')):
        return None, None, (), ''
    if data_end is None:
        data_end = len(img)
    # The reviewed GameThread loop compares elapsed frame units (stored to [x19, #0x41c]
    # immediately before or after the compare) with BaseFps / MaxFps. Its fixed-step
    # branch divides the same pair of fields inside the same FDE without changing BaseFps.
    from nso_code import fde_ranges
    import bisect
    ranges = fde_ranges(img)
    starts = [start for start, _ in ranges]
    elapsed_store = 0xbd041e60  # str s0,[x19,#0x41c]
    store_bytes = struct.pack('<I', elapsed_store)
    field_sites = {}
    for at in _sites(img, store_bytes, text_end):
        i = bisect.bisect_right(starts, at) - 1
        if i < 0: continue
        start, end = ranges[i]
        if not (start <= at < end): continue
        for fcmp_at in (at - 4, at + 4):
            if not (start <= fcmp_at <= end - 4): continue
            fcmp = struct.unpack_from('<I', img, fcmp_at)[0]
            if (fcmp & 0xfffffc1f) != 0x1e202000: continue               # fcmp sD,s0
            d = (fcmp >> 5) & 31
            # Switch 1 schedules ldr s1; fdiv sD,sB,s1 right before fcmp/str; Switch 2
            # interleaves the elapsed-time conversion between ldr s1, fdiv, and fcmp.
            scan_hi = min(at, fcmp_at)
            div_pc = None
            div_w = 0
            for k in range(scan_hi - 4, max(start, scan_hi - 64) - 4, -4):
                w = struct.unpack_from('<I', img, k)[0]
                if (w & 0xfffffc1f) == (0x1e211800 | d):                 # fdiv sD,sB,s1
                    div_pc, div_w = k, w
                    break
            if div_pc is None: continue
            b = (div_w >> 5) & 31
            cap_pc = None
            cap = 0
            for k in range(div_pc - 4, max(start, div_pc - 48) - 4, -4):
                w = struct.unpack_from('<I', img, k)[0]
                if (w & 0xffc003ff) == 0xbd400261:                       # ldr s1,[x19,#MaxFps]
                    cap_pc, cap = k, w
                    break
            if cap_pc is None: continue
            limit = (cap >> 10 & 0xfff) * 4
            if limit < 4: continue
            base_load = ((cap & 0x003ffc00) - 0x400) | 0xbd400260 | b    # ldr sB,[x19,#BaseFps]
            if not any(struct.unpack_from('<I', img, k)[0] == base_load for k in range(start, div_pc, 4)): continue
            fixed_load = cap - 1                                         # ldr s0,[x19,#MaxFps]
            fdiv_fixed0 = 0x1e201800 | b << 5                            # fdiv s0,sB,s0
            fdiv_fixed1 = 0x1e201801 | b << 5                            # fdiv s1,sB,s0
            matched_fixed = False
            for k in range(max(at, fcmp_at) + 4, end - 8, 4):
                if struct.unpack_from('<I', img, k)[0] != fixed_load: continue
                nxt = struct.unpack_from('<3I', img, k + 4) if k + 16 <= end else struct.unpack_from('<2I', img, k + 4)
                if nxt[1] == fdiv_fixed1 and (nxt[0] == 0xf9000bf9 or (nxt[0] & 0xffe0ffe0) == 0xaa0003e0):
                    matched_fixed = True; break
                if nxt[0] == fdiv_fixed0 and elapsed_store in nxt[1:]:
                    matched_fixed = True; break
            if matched_fixed:
                field_sites.setdefault(limit, set()).add((cap_pc, cap))
    if not field_sites: return None, None, (), ''

    # Four neighboring accessors get/set BaseFps and get/set MaxFps through
    # the same singleton: Switch 1 uses packed 20-byte GOT loads; Switch 2 uses
    # 16-byte-aligned (32-byte stride, udf/nop padded) direct adrp+add loads.
    rel = relocated(img)
    candidates = set()
    for limit in field_sites:
        base = limit - 4
        getter = struct.pack('<3I', 0xf9400108, 0xbd400100 | base << 8, 0xd65f03c0)
        for at in _sites(img, getter, text_end):
            first = at - 8
            if first < 0: continue
            for stride in (20, 32):
                if first + 3 * stride + 20 > text_end: continue
                slots = set()
                for j, field in enumerate((base, base, limit, limit)):
                    pc = first + j * stride
                    page, addr_lo, obj, access, ret = struct.unpack_from('<5I', img, pc)
                    op = 0xbd400100 if j % 2 == 0 else 0xbd000100
                    if page & 0x9f00001f != 0x90000008 or obj != 0xf9400108 or access != op | field << 8 or ret != 0xd65f03c0:
                        break
                    if addr_lo & 0xffc003ff == 0xf9400108:
                        slot = rel.get(adrp_page(page, pc) + (addr_lo >> 10 & 0xfff) * 8)
                    elif addr_lo & 0xffc003ff == 0x91000108:
                        slot = adrp_page(page, pc) + (addr_lo >> 10 & 0xfff)
                    else:
                        break
                    if stride == 32 and j < 3:
                        pad = struct.unpack_from('<3I', img, pc + 20)
                        if not all(p in (0, 0xd503201f) for p in pad):
                            break
                    slots.add(slot)
                else:
                    if len(slots) != 1: continue
                    ptr = slots.pop()
                    if ptr is not None and data_off <= ptr <= data_end - 8 and ptr % 8 == 0:
                        candidates.add((ptr, limit))
    if len(candidates) > 1:
        return None, None, (), '[RED] multiple via.Application MaxFps candidates'
    if not candidates: return None, None, (), ''
    ptr, field = candidates.pop()
    sites = tuple(sorted(field_sites[field]))
    return ptr, field, sites, f'RE Engine MaxFps at [{ptr:#x}]+{field:#x}'


def find_re_engine(img, text_end, data_off, data_end=None):
    """Find the float MaxFps of via.Application through its timing loop and native accessors."""
    ptr, field, _, why = _find_re_engine_all(img, text_end, data_off, data_end)
    return ptr, field, why


def find_re_engine_cap_sites(img, text_end, data_off, data_end=None):
    """Return the verified ldr s1,[x19,#MaxFps] site(s) in RE Engine's GameThread timing loop."""
    ptr, _, sites, _ = _find_re_engine_all(img, text_end, data_off, data_end)
    return sites if ptr is not None else ()


def find_hedgehog_engine(img, text_end, data_off, data_end):
    """Find the Hedgehog Engine 2 frame clock through its settings writer and resolution budget reader."""
    word = struct.Struct('<I')
    global_of = globals_of(img)
    # The frame-clock reset copies its mode and FPS from the settings object, then starts a new timing sample.
    resets = (
        (struct.pack('<3I', 0x39407008, 0x39004268, 0xb9401808), 19, 0xb9000268, 0xb9014668),  # copy FPS bits through w8
        (struct.pack('<3I', 0x39407268, 0x39004288, 0xbd401a60), 20, 0xbd000280, 0xbd014680),  # copy FPS through s0
    )
    settings = set()
    for reset, base, store_fps, store_sample in resets:
        for at in _sites(img, reset, text_end):
            store = at + len(reset)
            if store + 8 > text_end: continue
            rate, measured = struct.unpack_from('<II', img, store)
            if rate & 0xffc003ff != store_fps or measured != store_sample: continue
            ptr = global_of(store, base)
            if ptr is not None and data_off <= ptr <= data_end - 8 and ptr % 8 == 0:
                settings.add((ptr, (rate >> 10 & 0xfff) * 4))
    # Dynamic resolution uses 1000 * (1 / FPS) from the same clock. The scheduler uses 1 / FPS for its wait and simulation step.
    # The compiler schedules the reciprocal, multiply and zero comparison differently in the two observed forms.
    budgets = (
        struct.pack('<8I', 0x1e2e1002, 0x1e231844, 0x52a88f48, 0x1e270105, 0x528aaac8, 0x72a830a8, 0x1e250884, 0x1e202068),
        struct.pack('<9I', 0x52a88f48, 0x1e270105, 0x528aaac8, 0x72a830a8, 0x1e231844, 0x1e202068, 0x1e270103, 0x1e250884, 0x1e23cc83),
    )
    candidates = set()
    if settings:
        for budget in budgets:
            for at in _sites(img, budget, text_end):
                load_at = at - 4
                if load_at < 0: continue
                load, = word.unpack_from(img, load_at)
                if load & 0xffc003ff != 0xbd400103: continue  # ldr s3,[x8,#FPS]
                clock = global_of(load_at, 8), (load >> 10 & 0xfff) * 4
                if clock in settings: candidates.add(clock)
    if len(candidates) > 1: return None, None, '[RED] multiple Hedgehog Engine 2 frame clocks'
    if not candidates: return None, None, ''
    ptr, field = candidates.pop()
    return ptr, field, f'Hedgehog Engine 2 frame clock at [{ptr:#x}]+{field:#x}'


def find_mt_framework(img, text_end, data_off, data_end):
    """MT Framework's sMain::move waits for base rate / cap elapsed ticks.
    Only the cap is a target. Changing the base rate also changes game time."""
    import nso_syms
    instance = '_ZN5sMain10mpInstanceE'
    move = '_ZN5sMain4moveEv'
    if instance.encode() + b'\0' not in img or move.encode() + b'\0' not in img:
        return None, None, ''
    symbols = nso_syms.defined(img)
    ptr, width = symbols.get(instance, (0, 0))
    start, size = symbols.get(move, (0, 0))
    if (width != 8 or ptr % 8 or not data_off <= ptr <= data_end - 8
            or start % 4 or size % 4 or not size or start + size > text_end):
        return None, None, ''

    # Verify the elapsed-time path in the named method. The wait polls until
    # s8 (elapsed) reaches s10 (base / cap), saving the step back to sMain.
    code = struct.unpack_from(f'<{size // 4}I', img, start)
    candidates = []
    for i in range(2, len(code) - 8):
        if code[i] != 0x1e21180a: continue                         # fdiv s10,s0,s1
        load = code[i - 2]
        if load & 0xffc003ff != 0xbd400261: continue               # ldr s1,[x19,#cap]
        cap = (load >> 10 & 0xfff) * 4
        base_load = 0xbd400260 | ((cap - 4) << 8)                 # ldr s0,[x19,#cap-4]
        if cap < 12 or base_load not in code[:i - 2]: continue     # both fields follow the vtable pointer
        if code[i + 4] != 0x1e283942: continue                     # fsub s2,s10,s8 (remaining wait)
        step = code[i + 7]
        if step & 0xffc003ff != 0xbd000268: continue               # str s8,[x19,#step]
        if (step >> 10 & 0xfff) * 4 <= cap: continue
        # The polling loop reloads the base into s1 and compares the same
        # two values in reverse order before storing the updated step.
        try:
            check = code.index(0x1e2a2100, i + 8)                 # fcmp s8,s10
            reload = code.index(base_load + 1, check + 1)
            retry = code.index(0x1e282140, reload + 1)            # fcmp s10,s8
        except ValueError:
            continue
        if retry + 3 >= len(code) or code[retry + 2] != step: continue
        branch = code[retry + 3]
        if branch & 0xff80001f != 0x5480000c: continue             # b.gt backwards
        loop = retry + 3 + (branch >> 5 & 0x7ffff) - 0x80000
        if not check < loop <= reload: continue
        candidates.append(cap)
    if not candidates: return None, None, ''
    if len(candidates) != 1: return None, None, '[RED] multiple MT Framework frame caps'
    field = candidates[0]
    return ptr, field, f'MT Framework sMain frame cap at [{ptr:#x}]+{field:#x}'


def find_float(img, text_end, data_off, data_end):
    ptr, field, why = find_re_engine(img, text_end, data_off, data_end)
    if why: return ptr, field, why
    ptr, field, why = find_mt_framework(img, text_end, data_off, data_end)
    return (ptr, field, why) if why else find_hedgehog_engine(img, text_end, data_off, data_end)


def lanoire_clock(img, text_end, data_off, data_end):
    """Find the paired L.A. Noire render-skip flag and NTSC clock field."""
    import nso_syms

    skip_name = 'g_LANoireEnableRenderSkip'
    clock_name = '_ZN9SingletonI9I3DEngineE10m_InstanceE'
    if skip_name.encode() + b'\0' not in img or clock_name.encode() + b'\0' not in img:
        return None, ''
    symbols = nso_syms.defined(img)
    skip, skip_size = symbols.get(skip_name, (0, 0))
    clock, clock_size = symbols.get(clock_name, (0, 0))
    if (skip_size != 1 or not data_off <= skip < data_end or clock_size != 8
            or clock % 8 or not data_off <= clock <= data_end - 8):
        return None, '[RED] L.A. Noire timing globals do not have the reviewed layout'

    rel = relocated(img)

    def x8_address(at, load, scale):
        page, lo = struct.unpack_from('<2I', img, at)
        if page & 0x9f00001f == 0x90000008 and lo & 0xffc003ff == load:
            return adrp_page(page, at) + (lo >> 10 & 0xfff) * scale
        return None

    # In the render-debt check, a false flag bypasses the compare. If enabled,
    # compare the accumulated debt against the clock period for this render.
    check = struct.pack('<6I', 0x39400108, 0x340001a8, 0x39406668, 0x35000168, 0xbd40a268, 0xaa1303e0)
    rates = []
    for at in _sites(img, check, text_end):
        if at < 8 or at + 32 > text_end or rel.get(x8_address(at - 8, 0xf9400108, 8)) != skip:
            continue
        call = at + len(check)
        branch, compare = struct.unpack_from('<2I', img, call)
        if branch & 0xfc000000 != 0x94000000 or compare != 0x1e202100:  # bl getter; fcmp s8,s0
            continue
        getter = call + 4 * ((branch & 0x1ffffff) - (branch & 0x2000000))
        if not 0 <= getter <= text_end - 56 or rel.get(x8_address(getter, 0xf9400108, 8)) != clock:
            continue
        # The getter multiplies the tick count by 1 / clock Hz. Its pre-init
        # default is one 59.94 Hz tick, verifying the time unit as well.
        deref, null, load, one, div, done = struct.unpack_from('<6I', img, getter + 8)
        if ((deref, null, one, div, done) != (0xf9400108, 0xb40000a8, 0x1e2e1001, 0x1e201820, 0x14000003)
                or load & 0xffc003ff != 0xbd400100):  # ldr s0,[x8,#rate]
            continue
        fallback = x8_address(getter + 32, 0xbd400100, 4)
        if fallback is None or not text_end <= fallback <= data_off - 4:
            continue
        if struct.unpack_from('<I', img, fallback)[0] != 0x3c88ab86:  # 0.016683351 s
            continue
        if struct.unpack_from('<4I', img, getter + 40) == (0xbd400801, 0x7e21d821, 0x1e210800, 0xd65f03c0):
            rates.append((load >> 10 & 0xfff) * 4)
    if len(rates) != 1:
        return None, f'[RED] L.A. Noire timing: {len(rates)} matching render-debt checks (need exactly one)'
    field, = rates
    return (clock, field, skip), f'L.A. Noire clock at [{clock:#x}]+{field:#x}, render skip at {skip:#x}'


def liquid_render_limit(img, text_end):
    """Find Liquid Engine's two immediate loads of the same pre-present period."""
    import nso_match
    import nso_syms

    # Compare the elapsed milliseconds to 33.333332f, then use the same value
    # to compute the remaining whole milliseconds for usleep. The branch skips
    # the entire sleep, and both paths continue to RenderingDeviceNvn::Present.
    wait = struct.pack('<14I', 0x528aaaa8, 0x72a840a8, 0x1e624000, 0x1e210800, 0x1e270101,
                       0x1e212000, 0x5400012a, 0x528aaaa9, 0x72a840a9, 0x1e270121,
                       0x52807d08, 0x1e203820, 0x1e390009, 0x1b087d20)
    if img.find(wait, 0, text_end) < 0:
        return ()
    symbols = nso_syms.defined(img)
    start, size = symbols.get('_ZN14LiquidRenderer17_OnProcessMessageEP13MessageHeader', (0, 0))
    present, present_size = symbols.get('_ZN18RenderingDeviceNvn7PresentEP8RDWindow', (0, 0))
    if (start | present) & 3 or not (0 < start < start + size <= text_end and 0 < present < present + present_size <= text_end):
        return ()
    sites = list(_sites(img[start:start + size], wait, size))
    if len(sites) != 1:
        return ()
    at = start + sites[0]
    sleep = at + len(wait)
    if sleep + 12 > start + size:
        return ()
    sleep_call, load_window, present_call = struct.unpack_from('<3I', img, sleep)

    def called_from(pc, word):
        if word & 0xfc000000 == 0x94000000:
            return pc + 4 * ((word & 0x1ffffff) - (word & 0x2000000))

    sleep_target = called_from(sleep, sleep_call)
    # The window argument loads into x0. Its field offset can vary by layout.
    if sleep_target is None or load_window & 0xffc0001f != 0xf9400000 or called_from(sleep + 8, present_call) != present:
        return ()
    try:
        if nso_match.Image(img, text_end)._plt_import(sleep_target) == 'usleep':
            return at, at + 0x1c
    except nso_match.MatchError:
        pass
    return ()


def level5_live_interval(img, text_end, ro_off, data_off, image_end):
    """Find the live byte that controls Level-5's frame wait and NVN present interval.

    Yo-kai Gakuen Y 4.0.0 reads it again each frame. The base game's startup
    caches its wait period, so it cannot take the same live override.
    """
    import nso_match
    import nso_syms

    # Load the live interval and wait-enable flag, save the interval for the
    # next present, and wait for 15 ms + (interval - 1) / 60 seconds.
    wait = struct.pack('<25I', 0xb9008fe9, 0x34000448, 0x4eac1d8a, 0x34000409,
                       0x51000528, 0x1e230100, 0x2d4d07e2, 0x1e210801, 0x1e2b3920,
                       0x1e222821, 0x1e212000, 0x4eac1d8a, 0x540002e5, 0x1e203820,
                       0x1e22c00a, 0xfd4013e0, 0x1e600940, 0x1e790008, 0x340000c8,
                       0x2a0803e8, 0x52884809, 0x72a001e9, 0x9b097d00, 0x14000002,
                       0xaa1603e0)
    if img.find(wait, 0, text_end) < 0:
        return None
    start, size = nso_syms.defined(img).get('nnMain', (0, 0))
    end = start + size
    if not 0 < start < end <= text_end:
        return None

    def word(at):
        return struct.unpack_from('<I', img, at)[0]

    def address(at, low, opcode, scale=1):
        hi, lo = word(at), word(low)
        if hi & 0x9f00001f == 0x90000008 and lo & 0xffc003ff == opcode:
            return adrp_page(hi, at) + ((lo >> 10) & 0xfff) * scale
        return None

    sites = [start + at for at in _sites(img[start:end], wait, size)]
    if len(sites) != 1:
        return None
    live = sites[0] - 0x3c
    if live < start or sites[0] + 0x8c > end:
        return None
    interval = address(live, live + 4, 0x91000108)  # adrp/add x8, then ldrb from x8
    if interval is None or not data_off <= interval < min(image_end - 1, 1 << 32):
        return None
    # Follow w9 from the byte read to the stack slot used by the wait and
    # present. Only address immediates in the intervening instructions vary.
    if struct.unpack_from('<5I', img, live + 8) != (0x1e624009, 0xfd000920, 0xaa0803e9, 0x39400508, 0x39400129):
        return None
    masks = (0xffffffff, 0x9f00001f, 0x9f00001f, 0xffc003ff, 0xffffffff,
             0x9f00001f, 0x9f00001f, 0xffc003ff)
    expected = (0x4eac1d8a, 0x90000013, 0x90000015, 0x910002b5, 0x12800017,
                0x90000018, 0x9000001b, 0x9100037b)
    if tuple(w & m for w, m in zip(struct.unpack_from('<8I', img, live + 0x1c), masks)) != expected:
        return None

    def offsets(opcodes):
        raw = struct.pack('<' + 'I' * len(opcodes), *opcodes)
        return [start + at for at in _sites(img[start:live], raw, live - start)]

    initial = offsets((0xb9008fe8,))   # nnMain's initial copy of the interval
    # The object's virtual call takes the interval in w1 and measured elapsed
    # seconds in d0. Check the slot-to-argument path, allowing field offsets.
    present = offsets((0xf9404508, 0x2a1303e1, 0xd63f0100))
    if (len(initial) != 1 or initial[0] < start + 8
            or address(initial[0] - 8, initial[0] - 4, 0x39400108) != interval
            or len(present) != 1 or present[0] < start + 0x38):
        return None
    before = struct.unpack_from('<14I', img, present[0] - 0x38)
    masks = (0xffffffff, 0xffc003ff, 0xffffffff, 0xfc000000, 0xffc003ff, 0xffffffff, 0xffc003ff,
             0xffffffff, 0xffc003ff, 0xffffffff, 0xffc003ff, 0xffc003ff, 0xffffffff, 0xffc003ff)
    expected = (0xb9408fe8, 0xf94002d5, 0x12001d13, 0x94000000, 0xf94002a8, 0xcb080008, 0xf90002a0,
                0x9e630100, 0xfd400301, 0x1e600820, 0xfd0002a0, 0xf94002c0, 0xf9400008, 0xfd000000)
    if tuple(w & m for w, m in zip(before, masks)) != expected:
        return None

    # Verify the two period literals and the calls that implement the wait.
    for store, back, load, literal in ((0xbd006be0, 12, 0xbd400100, 0x3c75c290),
                                       (0xbd006fe9, 0xa4, 0xbd400109, 0x3c888889)):
        loc = offsets((store,))
        if len(loc) != 1 or loc[0] < start + back:
            return None
        addr = address(loc[0] - back, loc[0] - back + 4, load, 4)
        if addr is None or not ro_off <= addr <= data_off - 4 or word(addr) != literal:
            return None
    sleep = sites[0] + len(wait)
    try:
        module = nso_match.Image(img, text_end)
        tick = '_ZN2nn2os13GetSystemTickEv'
        for at, name in ((sleep, '_ZN2nn2os11SleepThreadENS_8TimeSpanE'),
                         (sleep + 4, tick), (present[0] - 0x2c, tick)):
            inst = word(at)
            if inst & 0xfc000000 != 0x94000000:
                return None
            target = at + 4 * ((inst & 0x1ffffff) - (inst & 0x2000000))
            if module._plt_import(target) != name:
                return None
    except nso_match.MatchError:
        return None
    return interval


def level5_startup_interval(img, text_end, ro_off, data_off, image_end):
    """Locate the startup read for Level-5 loops that cache their interval.

    The same byte feeds the nominal rate, the sleep budget and the slot
    loaded for the present call. Later Level-5 loops reload it every frame.
    """
    import nso_match
    import nso_syms

    start, size = nso_syms.defined(img).get('nnMain', (0, 0))
    end = start + size
    if not 0 < start < end <= text_end:
        return None

    def word(at):
        return struct.unpack_from('<I', img, at)[0]

    def addr(at, reg, load_at, opcode, scale):
        hi, lo = word(at), word(load_at)
        if hi & 0x9f00001f != 0x90000000 | reg or lo & 0xffc003ff != opcode:
            return None
        return adrp_page(hi, at) + ((lo >> 10) & 0xfff) * scale

    def target(at, bits, shift=0):
        imm = (word(at) >> shift) & ((1 << bits) - 1)
        return at + 4 * (imm - ((imm << 1) & (1 << bits)))

    def sites(words, lo=start, hi=end):
        pattern = struct.pack(f'<{len(words)}I', *words)
        return [lo + at for at in _sites(img[lo:hi], pattern, hi - lo)]

    def literal(adrp, reg, load, opcode, value):
        at = addr(adrp, reg, load, opcode, 4)
        return at is not None and ro_off <= at <= data_off - 4 and word(at) == value

    # (interval - 1) / 60 + 0.015 seconds, and 60 / interval for
    # the nominal rate. The two known layouts differ in stack slots and
    # the register that holds the sleep budget.
    arith = sites((0x51000688, 0x1e230100))  # sub w8,w20,#1; ucvtf s0,w8
    if len(arith) != 1:
        return None
    calc, = arith
    load = calc - 0x20
    cache = calc + 0xc8
    if load - 12 < start or cache + 8 > end:
        return None
    interval = addr(load, 8, load + 4, 0x39400114, 1)  # ldrb w20,[x8,#imm]
    if interval is None or not data_off <= interval < image_end - 1:
        return None
    # x8 is overwritten immediately after the load, so the startup stub can
    # use it. Check the virtual call and the rate computation after it.
    if (word(load + 8) & 0x9f00001f != 0x90000008
            or word(load + 12) & 0xffc003ff != 0xf9400100
            or struct.unpack_from('<3I', img, load + 16) != (0xf9400008, 0xf9402508, 0xd63f0100)
            or struct.unpack_from('<2I', img, calc + 16) != (0x340000b4, 0x1e230281)
            or struct.unpack_from('<2I', img, calc + 28) != (0x1e211841, 0x14000002)
            or not literal(calc + 12, 9, calc + 24, 0xbd400122, SIXTY)
            or not literal(calc + 12, 9, calc + 36, 0xbd400121, SIXTY)
            or not literal(calc + 48, 8, calc + 64, 0xbd400108, 0x3c888889)
            or not literal(calc + 60, 9, calc + 80, 0xbd400121, 0x3c75c290)
            or word(calc + 72) != 0x1e280800):
        return None
    add, store, jump = word(calc + 84), word(cache), word(cache + 4)
    budget = add & 31
    if (add & 0xffffffe0 != 0x1e212800 or budget not in (11, 12)
            or store & 0xffc003ff != 0xb90003f4 or jump & 0xfc000000 != 0x14000000):
        return None
    loop = target(cache + 4, 26)
    if not cache + 8 <= loop < end:
        return None

    # The wait uses the cached budget and the engine's adjacent enable byte.
    # SleepThread takes the remaining nanoseconds. The loop measures elapsed
    # time with GetSystemTick and jumps back to the same body.
    waits = sites((0x1e2d3900, 0x1e202000 | (budget << 16)), loop)
    if len(waits) != 1:
        return None
    wait, = waits
    sleep = wait + 0x3c
    if (wait - 0x14 < loop or sleep + 8 > end
            or addr(wait - 16, 8, wait - 12, 0x39400108, 1) != interval + 1
            or word(wait - 20) & 0xff000000 != 0x34000000
            or word(wait + 16) != 0x1e203800 | (budget << 5)
            or struct.unpack_from('<3I', img, sleep - 20) != (0x52884809, 0x72a001e9, 0x9ba97d00)):
        return None
    backs = [at for at in range(sleep + 8, end, 4)
             if word(at) & 0xfff8001f == 0x37000000 and target(at, 14, 5) == loop]
    if len(backs) != 1:
        return None

    # The sole elapsed-time virtual present takes the cached stack slot in
    # w1. The two builds reload the slot into different callee-saved regs.
    present = sites((0xf9400008, 0xfd003800, 0xf9404508), loop, wait)
    if len(present) != 1:
        return None
    call, = present
    move = word(call + 12)
    reg = (move >> 16) & 31
    stack_load = 0xb9400000 | (store & 0x003fffe0)
    wait_reg = word(wait - 20) & 31
    if (call - 36 < loop or move & 0xffe0ffff != 0x2a0003e1 or not 19 <= reg <= 28
            or word(call + 16) != 0xd63f0100 or not sites((stack_load | reg,), loop, call)
            or (wait_reg != reg and not sites((stack_load | wait_reg,), call, wait - 20))
            or any(word(at) & ~31 == store & ~31 for at in range(loop, end, 4))):
        return None
    get_tick = '_ZN2nn2os13GetSystemTickEv'
    try:
        module = nso_match.Image(img, text_end)
        for at, name in ((load - 12, get_tick), (call - 36, get_tick),
                         (sleep, '_ZN2nn2os11SleepThreadENS_8TimeSpanE'), (sleep + 4, get_tick)):
            if word(at) & 0xfc000000 != 0x94000000 or module._plt_import(target(at, 26)) != name:
                return None
    except nso_match.MatchError:
        return None
    return load, interval


def fromsoft_flipper_table(img, text_end, ro_off, data_off):
    """Find FromSoftware's CSFlipper target frame-time table in rodata without a build ID.

    CSFlipper::Execute reads table[mode - 4] (10 floats: 1/30, 1/60, 1/40x6, 1/120, 1/40)
    and spin-waits on nn::os::GetSystemTick until elapsed >= target_dt while stepping
    simulation by real elapsed time (Game.IsVFRMode = 1). Returns (table_off, count, why)
    or (None, 0, why). Fails closed on missing verification or multiple candidates.
    """
    if (b'CSFlipper\0' not in img
            or 'Game.FlipMode\0'.encode('utf-16le') not in img
            or 'Game.IsVFRMode\0'.encode('utf-16le') not in img):
        return None, 0, ''

    count = 10
    span = count * 4
    dt30, dt60, dt120 = 0x3d088889, 0x3c888889, 0x3c088889
    head = struct.pack('<2I', dt30, dt60)
    cands = []
    pos = ro_off
    while pos + span <= data_off:
        at = img.find(head, pos, data_off - span + len(head))
        if at < 0:
            break
        pos = at + 1
        if at & 3:
            continue
        words = struct.unpack_from(f'<{count}I', img, at)
        floats = struct.unpack_from(f'<{count}f', img, at)
        if words[8] == dt120 and all(0.008 <= f <= 0.05 for f in floats):
            cands.append(at)
    if not cands:
        return None, 0, ''

    import bisect
    import nso_code
    import nso_match

    cand_set = set(cands)
    cand_pages = {c & ~0xfff for c in cands}
    insns = struct.unpack_from(f'<{text_end // 4}I', img, 0)
    word = lambda pc: insns[pc >> 2]

    def resolve_adrp_add(start_pc, end_pc, reg):
        for k in range(end_pc - 4, max(start_pc - 4, -4), -4):
            u = word(k)
            if (u & 0xffc00000) == 0x91000000 and (u & 31) == reg:
                rn = (u >> 5) & 31
                lo = (u >> 10) & 0xfff
                for k2 in range(k - 4, max(start_pc - 4, -4), -4):
                    v = word(k2)
                    if is_adrp(v) and (v & 31) == rn:
                        return adrp_page(v, k2) + lo
                    if writes(v) == rn:
                        return None
                return None
            if writes(u) == reg:
                return None
        return None

    refs = {c: [] for c in cands}
    for idx, u in enumerate(insns):
        if not is_adrp(u):
            continue
        pc = idx * 4
        page = adrp_page(u, pc)
        if page not in cand_pages:
            continue
        rd = u & 31
        for j in range(1, 8):
            if idx + j >= len(insns):
                break
            v = insns[idx + j]
            if (v & 0xffc00000) == 0x91000000 and ((v >> 5) & 31) == rd:
                tgt = page + ((v >> 10) & 0xfff)
                if tgt in cand_set:
                    refs[tgt].append((pc + j * 4, v & 31))
                    break
            if writes(v) == rd:
                break

    ranges = nso_code.fde_ranges(img)
    starts = [s for s, _ in ranges]
    try:
        module = nso_match.Image(img, text_end)
    except nso_match.MatchError:
        return None, 0, ''

    verified = []
    for tbl in cands:
        sites = refs[tbl]
        if not sites:
            continue
        ok_sites = []
        bad = False
        for add_pc, reg_a in sites:
            ldr_s = None
            for pc in range(add_pc + 4, min(text_end, add_pc + 36), 4):
                u = word(pc)
                # ldr sD, [xA, wM, uxtw/sxtw #2]
                if (u & 0xffe0cc00) == 0xbc604800 and ((u >> 5) & 31) == reg_a and ((u >> 12) & 1):
                    ldr_s = (pc, u & 31, (u >> 16) & 31)
                    break
                if writes(u) == reg_a:
                    break
            if ldr_s is None:
                bad = True
                break
            ldr_pc, sreg, mreg = ldr_s
            # Store loaded target_dt into CSFlipper object: str sD, [xObj, #off]
            has_store = any(
                (word(pc) & 0xffc0001f) == (0xbd000000 | sreg)
                for pc in range(ldr_pc + 4, min(text_end, ldr_pc + 36), 4)
            )
            # Paired present-interval table load: ldr wI, [xB, wM, uxtw/sxtw #2]
            has_itv = False
            for pc in range(max(0, ldr_pc - 24), min(text_end, ldr_pc + 28), 4):
                u = word(pc)
                if (u & 0xffe0cc00) == 0xb8604800 and ((u >> 16) & 31) == mreg and ((u >> 12) & 1):
                    reg_b = (u >> 5) & 31
                    itv_tbl = resolve_adrp_add(max(0, pc - 40), pc, reg_b)
                    if itv_tbl is not None and ro_off <= itv_tbl and itv_tbl + span <= data_off and (itv_tbl & 3) == 0:
                        itvs = struct.unpack_from(f'<{count}I', img, itv_tbl)
                        if all(v <= 4 for v in itvs) and itvs[0] >= 1 and itvs[8] == 0:
                            has_itv = True
                            break
            if not (has_store and has_itv):
                bad = True
                break
            # Verify enclosing function calls nn::os::GetSystemTick
            fi = bisect.bisect_right(starts, ldr_pc) - 1
            if fi < 0:
                bad = True
                break
            fstart, fend = ranges[fi]
            if not (fstart <= ldr_pc < fend):
                bad = True
                break
            has_tick = False
            for pc in range(fstart, fend, 4):
                u = word(pc)
                if (u & 0xfc000000) == 0x94000000:
                    imm = u & 0x03ffffff
                    if imm & 0x02000000:
                        imm -= 0x04000000
                    tgt = pc + imm * 4
                    try:
                        if module._plt_import(tgt) == '_ZN2nn2os13GetSystemTickEv':
                            has_tick = True
                            break
                    except nso_match.MatchError:
                        pass
            if not has_tick:
                bad = True
                break
            ok_sites.append(ldr_pc)
        if not bad and ok_sites:
            verified.append((tbl, ok_sites[0]))

    if not verified:
        return None, 0, ''
    if len(verified) > 1:
        desc = ', '.join(f'main+{t:#x}' for t, _ in verified)
        return None, 0, f'[RED] FromSoftware CSFlipper frame-time tables {desc} qualify'
    tbl, site = verified[0]
    return tbl, count, f'FromSoftware CSFlipper frame-time table at main+{tbl:#x} ({count} slots, reader at main+{site:#x})'


def _sites(img, pattern, end):
    at = img.find(pattern, 0, end)
    while at >= 0:
        if at % 4 == 0: yield at
        at = img.find(pattern, at + 1, end)


def _bl_targets(img, text_end):
    """Map branch target -> sorted list of direct bl sites in [0, text_end)."""
    out = {}
    for at in range(0, text_end, 4):
        w = struct.unpack_from('<I', img, at)[0]
        if w >> 26 == 0x25:
            imm = (w & 0x3ffffff) - ((w & 0x2000000) << 1)
            out.setdefault(at + imm * 4, []).append(at)
    return out


def find_nlg_limiter(img, text_end, ro_off, data_off):
    """Find Next Level Games' 33.333332f ms frame-limiter target in .rodata.

    Anchored on the unique function calling nn::os::SleepThread, GetSystemTick,
    and GetTlsValue that bounds a 65-slot table (cmp wN, #0x41) and reads an
    unpooled 33.333332f constant from .rodata.
    """
    need = (
        b'_ZN2nn2os11SleepThreadENS_8TimeSpanE\0',
        b'_ZN2nn2os13GetSystemTickEv\0',
        b'_ZN2nn2os11GetTlsValueENS0_7TlsSlotE\0',
    )
    if not all(s in img for s in need):
        return None, ''
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import nso_match

    try:
        module = nso_match.Image(img, text_end)
    except nso_match.MatchError:
        return None, ''
    cands = sorted(
        set(module.callers('_ZN2nn2os11SleepThreadENS_8TimeSpanE'))
        & set(module.callers('_ZN2nn2os13GetSystemTickEv'))
        & set(module.callers('_ZN2nn2os11GetTlsValueENS0_7TlsSlotE'))
    )
    if not cands:
        return None, ''

    word = lambda a: struct.unpack_from('<I', img, a)[0]
    hits = {}
    for start in cands:
        end = module.functions[start]
        if not any((word(pc) & 0xfffffc1f) == 0x7101041f for pc in range(start, end, 4)):  # cmp wN, #0x41
            continue
        pages = {}
        addrs = set()
        for pc in range(start, end, 4):
            w = word(pc)
            if is_adrp(w):
                pages[w & 31] = adrp_page(w, pc)
                continue
            if (w & 0xffc00000) == 0xbd400000:  # ldr sT, [xB, #imm]
                rn = (w >> 5) & 31
                if rn in pages:
                    addr = pages[rn] + ((w >> 10) & 0xfff) * 4
                    if ro_off <= addr <= data_off - 4 and (addr & 3) == 0:
                        fval = struct.unpack_from('<f', img, addr)[0]
                        if abs(fval - 1000.0 / 30.0) < 0.001:
                            addrs.add(addr)
            r = writes(w)
            if r is not None:
                pages.pop(r, None)
        if len(addrs) == 1:
            hits[next(iter(addrs))] = (start, end)
        elif len(addrs) > 1:
            return None, f'[RED] NLG frame limiter: {len(addrs)} targets inside {start:#x}'

    if not hits:
        return None, ''
    if len(hits) != 1:
        desc = ', '.join(f'main+{a:#x}' for a in sorted(hits))
        return None, f'[RED] NLG frame limiter: ambiguous targets {desc}'
    target, (fn_start, fn_end) = next(iter(hits.items()))

    # Confirm no instruction outside fn_start..fn_end reads the same .rodata float.
    pages = {}
    for pc in range(0, text_end, 4):
        w = word(pc)
        if is_adrp(w):
            pages[w & 31] = adrp_page(w, pc)
            continue
        if (w & 0xffc00000) == 0xbd400000:
            rn = (w >> 5) & 31
            if rn in pages and pages[rn] + ((w >> 10) & 0xfff) * 4 == target and not (fn_start <= pc < fn_end):
                return None, f'[RED] NLG frame limiter: main+{target:#x} is also read at main+{pc:#x}'
        r = writes(w)
        if r is not None:
            pages.pop(r, None)
    return target, f'NLG frame limiter target at main+{target:#x} (in main+{fn_start:#x})'


def find_criterion_timing(img, text_end, data_off, data_end=None):
    """Find Criterion's 60 fps mode flag, game step pointer, and frame ticks offset.

    Walks the call chain:
      spin_wait (calls nn::os::GetSystemTick >= 2x with spin loop & ldpsw [xB,#0x28])
        <- fn_tick (passes x19 + timer_off, reads mode_getter()->+mode_field == 1, loads [x19,#0x50])
        <- fn_main (initializes env_base, calls setup_fn which publishes step_ptr and env_base)
    Returns ((mode_off, step_ptr, ticks_off), reason) where:
      - main + mode_off holds the uint32 60 fps mode flag
      - [main + step_ptr] + 0x30 / + 0x50 hold the 2D and 3D game steps
      - [main + step_ptr] + ticks_off and +(ticks_off + 8) hold ticks/10 and ticks
    """
    if b'_ZN2nn2os13GetSystemTickEv\0' not in img:
        return None, ''
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import bisect
    import nso_match

    try:
        module = nso_match.Image(img, text_end)
    except nso_match.MatchError:
        return None, ''
    gt_callers = module.callers('_ZN2nn2os13GetSystemTickEv')
    if not gt_callers:
        return None, ''

    word = lambda a: struct.unpack_from('<I', img, a)[0]

    def fn_of(pc):
        if pc in module.functions:
            return pc
        i = bisect.bisect_right(starts, pc) - 1
        if i >= 0 and starts[i] <= pc < module.functions[starts[i]]:
            return starts[i]
        return None

    def mov_imm32(lo, hi, reg):
        # Decode `movz wR, #imm` or `movz wR, #lo; movk wR, #hi, lsl #16`, or None.
        if (hi & 0xffe0001f) == (0x72a00000 | reg) and (lo & 0xffe0001f) == (0x52800000 | reg):
            return ((lo >> 5) & 0xffff) | (((hi >> 5) & 0xffff) << 16)
        if (hi & 0xffe0001f) == (0x52800000 | reg):
            return (hi >> 5) & 0xffff
        return None

    def reg_plus_offset_into_x0(call_pc, base_reg):
        # Decode x0 = x<base_reg> + const_off immediately before call_pc.
        for back in range(4, 48, 4):
            pc = call_pc - back
            if pc < 0:
                break
            w = word(pc)
            # add x0, x<base_reg>, #imm12{, lsl #12}
            if (w & 0xff8003ff) == (0x91000000 | (base_reg << 5)):
                sh = 12 if ((w >> 22) & 1) else 0
                return ((w >> 10) & 0xfff) << sh
            # add x0, x<base_reg>, xM (32-bit unsigned offset built in wM/xM just before)
            if (w & 0xffe0ffff) == (0x8b206000 | (base_reg << 5)) or (w & 0xffe0ffff) == (0x8b000000 | (base_reg << 5)):
                mreg = (w >> 16) & 31
                if pc >= 8:
                    v = mov_imm32(word(pc - 8), word(pc - 4), mreg)
                    if v is not None:
                        return v
        return None

    starts = sorted(module.functions)
    spin_cands = []
    for f in sorted(gt_callers):
        offs = gt_callers[f]
        if len(offs) < 2:
            continue
        end = module.functions[f]
        # Verify saved x0 -> x19 (or xB), spin backward loop around GetSystemTick,
        # ldr x*, [xB, #0x20], and ldpsw x*, x*, [xB, #0x28].
        base_reg = None
        for pc in range(f, min(f + 64, end), 4):
            w = word(pc)
            if (w & 0xffffffe0) == 0xaa0003e0:  # mov xB, x0
                base_reg = w & 31
        if base_reg is None:
            continue
        has_20 = any((word(pc) & 0xffc003e0) == (0xf9400000 | (base_reg << 5)) and ((word(pc) >> 10) & 0xfff) * 8 == 0x20 for pc in range(f, end, 4))
        has_28 = any((word(pc) & 0xffc003e0) == (0x69400000 | (base_reg << 5)) and (((word(pc) >> 15) & 0x7f) * 4 == 0x28) for pc in range(f, end, 4))
        has_back_loop = False
        for off in offs:
            bl_pc = f + off
            for pc in range(bl_pc + 4, min(bl_pc + 48, end), 4):
                w = word(pc)
                if (w & 0xff000010) == 0x54000000:  # b.cond
                    imm = ((w >> 5) & 0x7ffff)
                    if imm & 0x40000:
                        imm -= 0x80000
                    if f <= pc + imm * 4 <= bl_pc:
                        has_back_loop = True
                        break
        if has_20 and has_28 and has_back_loop:
            spin_cands.append(f)

    if not spin_cands:
        return None, ''
    if len(spin_cands) != 1:
        return None, f'[RED] Criterion timing: expected 1 spin waiter, found {len(spin_cands)}'
    spin_fn = spin_cands[0]

    bls = _bl_targets(img, text_end)
    tick_sites = bls.get(spin_fn, [])
    tick_fns = sorted({f for pc in tick_sites if (f := fn_of(pc)) is not None})
    if len(tick_fns) != 1 or len(tick_sites) != 1:
        return None, f'[RED] Criterion timing: expected 1 tick caller of {spin_fn:#x}, found {len(tick_fns)}'
    tick_fn = tick_fns[0]
    spin_call = tick_sites[0]
    tick_end = module.functions[tick_fn]

    # Identify self register saved from x0 at entry of tick_fn (after mov x20, x0 / mov x19, x0)
    self_regs = [word(pc) & 31 for pc in range(tick_fn, min(tick_fn + 48, tick_end), 4) if (word(pc) & 0xffffffe0) == 0xaa0003e0]
    if not self_regs:
        return None, f'[RED] Criterion timing: no self register in {tick_fn:#x}'
    timer_off = None
    for sr in reversed(self_regs):
        timer_off = reg_plus_offset_into_x0(spin_call, sr)
        if timer_off is not None:
            self_reg = sr
            break
    if timer_off is None:
        return None, f'[RED] Criterion timing: cannot decode timer offset before {spin_call:#x}'

    # Confirm tick_fn reads [x<self_reg>, #0x50] (ldp s0, s1, [xSelf, #0x50])
    has_step_read = any((word(pc) & 0xffc003e0) == (0x2d400000 | (self_reg << 5)) and (((word(pc) >> 15) & 0x7f) * 4 == 0x50) for pc in range(spin_call + 4, tick_end, 4))
    if not has_step_read:
        return None, f'[RED] Criterion timing: missing step pair load in {tick_fn:#x}'

    # Identify mode_field from ldr wM, [x0, #mode_field]; ...; cmp wM, #1 after calling a 3-insn getter
    mode_fields = set()
    for pc in range(tick_fn, spin_call, 4):
        w = word(pc)
        if w >> 26 != 0x25:
            continue
        imm = (w & 0x3ffffff) - ((w & 0x2000000) << 1)
        callee = pc + imm * 4
        if not (0 <= callee <= text_end - 12):
            continue
        g0, g1, g2 = struct.unpack_from('<3I', img, callee)
        if g2 != 0xd65f03c0 or g0 != 0xf9400408 or (g1 & 0xffc003ff) != 0xf9400100:
            continue  # ldr x8,[x0,#8]; ldr x0,[x8,#imm]; ret
        for q in range(pc + 4, min(pc + 32, spin_call), 4):
            u = word(q)
            if (u & 0xffc003e0) == 0xb9400000:  # ldr wM, [x0, #imm]
                mreg = u & 31
                foff = ((u >> 10) & 0xfff) * 4
                if any(word(r) == (0x7100041f | (mreg << 5)) for r in range(q + 4, min(q + 24, spin_call), 4)):
                    mode_fields.add(foff)
                break
    if len(mode_fields) != 1:
        return None, f'[RED] Criterion timing: expected 1 mode field in {tick_fn:#x}, found {len(mode_fields)}'
    mode_field = mode_fields.pop()

    # Follow caller of tick_fn -> fn_main
    main_calls = bls.get(tick_fn, [])
    main_fns = sorted({f for pc in main_calls if (f := fn_of(pc)) is not None})
    if len(main_fns) != 1:
        return None, f'[RED] Criterion timing: expected 1 caller of {tick_fn:#x}, found {len(main_fns)}'
    fn_main = main_fns[0]
    first_tick_call = min(main_calls)

    # Extract env_base from repeated `adrp xR; add xR, xR, #lo; mov x0, xR; bl ...` in fn_main
    env_bases = set()
    for pc in range(fn_main, first_tick_call - 12, 4):
        tgt = nso_match.adrp_add_target(img, pc)
        if tgt is None or tgt < data_off:
            continue
        reg = word(pc) & 31
        u0, b0, u1, b1 = struct.unpack_from('<4I', img, pc + 8)
        if u0 == (0xaa0003e0 | (reg << 16)) and (b0 >> 26) == 0x25 and u1 == u0 and (b1 >> 26) == 0x25:
            env_bases.add(tgt)
    if len(env_bases) != 1:
        return None, f'[RED] Criterion timing: expected 1 env base in {fn_main:#x}, found {len(env_bases)}'
    env_base = env_bases.pop()

    # Right before the first tick_fn loop, setup_fn populates step_ptr and fn_main loads [step_ptr + 8]
    step_ptrs = set()
    for pc in range(max(fn_main, first_tick_call - 32), first_tick_call, 4):
        w = word(pc)
        if w >> 26 != 0x25:
            continue
        imm = (w & 0x3ffffff) - ((w & 0x2000000) << 1)
        setup_fn = pc + imm * 4
        if not (0 <= setup_fn < text_end) or setup_fn not in module.functions:
            continue
        setup_end = module.functions[setup_fn]
        # Verify post-call load [step_ptr + 8] in fn_main and matching base inside setup_fn
        load_targets = set()
        for q in range(pc + 4, first_tick_call, 4):
            wq = word(q)
            if (wq & 0xffc0001f) == 0xf9400000:  # ldr x0, [xB, #imm]
                breg = (wq >> 5) & 31
                imm8 = ((wq >> 10) & 0xfff) * 8
                for k in range(q - 4, max(fn_main - 4, q - 36), -4):
                    wk = word(k)
                    if is_adrp(wk) and (wk & 31) == breg:
                        load_targets.add(adrp_page(wk, k) + imm8)
                        break
                    if writes(wk) == breg:
                        break
        for q in range(setup_fn, setup_end - 8, 4):
            cand = nso_match.adrp_add_target(img, q)
            if cand is None or cand < data_off:
                continue
            r_ptr = word(q) & 31
            # Expect `str x?, [x<r_ptr>]` and `str x?, [x<r_ptr>, #8]` and `cand + 8` in load_targets
            if cand + 8 not in load_targets:
                continue
            has_st0 = any((word(r) & 0xffffffe0) == (0xf9000000 | (r_ptr << 5)) for r in range(q + 8, setup_end, 4))
            has_st8 = any((word(r) & 0xffffffe0) == (0xf9000400 | (r_ptr << 5)) for r in range(q + 8, setup_end, 4))
            has_env = any(cand + ((word(r) >> 10) & 0xfff) == env_base for r in range(q + 8, min(q + 24, setup_end), 4) if (word(r) & 0xffc003e0) == (0x91000000 | (r_ptr << 5)))
            if has_st0 and has_st8 and has_env:
                step_ptrs.add(cand)
    if len(step_ptrs) != 1:
        return None, f'[RED] Criterion timing: expected 1 step pointer via {fn_main:#x}, found {len(step_ptrs)}'
    step_ptr = step_ptrs.pop()

    end_limit = len(img) if data_end is None else data_end
    mode_off = env_base + mode_field
    ticks_off = timer_off + 0x18
    if not (data_off <= mode_off <= end_limit - 4 and data_off <= step_ptr <= end_limit - 16):
        return None, f'[RED] Criterion timing: mode {mode_off:#x} or step_ptr {step_ptr:#x} outside writable data'
    return (mode_off, step_ptr, ticks_off), f'Criterion timing: mode main+{mode_off:#x}, step [main+{step_ptr:#x}], ticks +{ticks_off:#x}'


def find_anvil_limiter(img, text_end, ro_off, data_off, data_end=None):
    """Find Ubisoft Anvil's float FrameRateTarget limiter object and <40 fps mode flag without a build ID.

    Anchored on the engine's reflected FrameRateTarget / UseFrameRateLimiterInCutscene strings and the leaf
    setter that computes `low_fps = (0.0f < target && target < 40.0f)` (`movz wK, #0x4220, lsl #16`, `fcmp`,
    `fccmp #4, mi`, `cset gt`, `strb [low_flag]`) and stores `target` to `[main + lim_ptr] + field`. Verified
    against the matching 4-instruction leaf getter and the cutscene/backup restore site (`+field+4` -> `+field`),
    setting `copies = 2` when both active and saved backup slots exist. Fails closed on ambiguity.
    """
    if b'FrameRateTarget\0' not in img or b'UseFrameRateLimiterInCutscene\0' not in img:
        return None, ''
    end_limit = len(img) if data_end is None else data_end
    word = lambda a: struct.unpack_from('<I', img, a)[0]
    global_of = globals_of(img)

    def resolve_adrp_off(start, end, reg, lo_off):
        for k in range(end - 4, start - 4, -4):
            u = word(k)
            if is_adrp(u) and (u & 31) == reg:
                return adrp_page(u, k) + lo_off
            if writes(u) == reg:
                return None
        return None

    def resolve_ptr_load(start, at, reg):
        # Resolve x<reg> loaded from [main + ptr] via adrp + ldr [xB, #lo], adrp + add + ldr, or GOT.
        for j in range(at - 4, max(start - 4, at - 40), -4):
            v = word(j)
            if (v & 0xffc0001f) == (0xf9400000 | reg):
                lo8 = ((v >> 10) & 0xfff) * 8
                if lo8:
                    return resolve_adrp_off(start, j, (v >> 5) & 31, lo8)
                return global_of(at, reg)
            if writes(v) == reg:
                return None
        return None

    # Fast C-speed scan for `movz wK, #0x4220, lsl #16` (40.0f): bytes 1..3 are always 0x44, 0xa8, 0x52.
    sites40 = []
    pos = 0
    while True:
        at = img.find(b'\x44\xa8\x52', pos, text_end)
        if at < 0:
            break
        pos = at + 1
        pc = at - 1
        if pc >= 0 and (pc & 3) == 0 and (word(pc) & 0xffffffe0) == 0x52a84400:
            sites40.append(pc)
    if not sites40:
        return None, ''

    cands = {}
    for pc in sites40:
        f_end = None
        for k in range(pc + 4, min(text_end, pc + 64), 4):
            w = word(k)
            if w == 0xd65f03c0:   # ret
                f_end = k
                break
            if (w >> 26) == 0x25:   # bl -> not a leaf setter
                break
        if f_end is None:
            continue
        f_start = max(0, pc - 8)
        k_reg = word(pc) & 31
        s_40 = None
        has_cmp = False
        has_fccmp = False
        cset_reg = None
        low_flag = None
        lim_ptr = None
        field = None
        for k in range(f_start, f_end, 4):
            w = word(k)
            if (w & 0xffffffe0) == (0x1e270000 | (k_reg << 5)):
                s_40 = w & 31
            elif s_40 is not None and w == (0x1e202000 | (s_40 << 16)):   # fcmp s0, s_40
                has_cmp = True
            elif (w & 0xffe0fc1f) == 0x1e204404 and ((w >> 5) & 31) == 0:   # fccmp s0, s?, #4, mi
                has_fccmp = True
            elif (w & 0xffffffe0) == 0x1a9fd7e0:   # cset wC, gt
                cset_reg = w & 31
            elif cset_reg is not None and (w & 0xffc0001f) == (0x39000000 | cset_reg):   # strb wC, [xP, #imm]
                addr = resolve_adrp_off(f_start, k, (w >> 5) & 31, (w >> 10) & 0xfff)
                if addr is not None and data_off <= addr < end_limit:
                    low_flag = addr
            elif (w & 0xffc0001f) == 0xbd000000:   # str s0, [xQ, #field]
                q = (w >> 5) & 31
                foff = ((w >> 10) & 0xfff) * 4
                addr = resolve_ptr_load(f_start, k, q)
                if addr is not None and data_off <= addr <= end_limit - 8 and (addr & 7) == 0:
                    lim_ptr, field = addr, foff
        if has_cmp and has_fccmp and low_flag is not None and lim_ptr is not None:
            cands[(lim_ptr, field, low_flag)] = pc

    if not cands:
        return None, ''

    ret_bytes = struct.pack('<I', 0xd65f03c0)
    verified = {}
    for key, setter_pc in cands.items():
        lim_ptr, field, low_flag = key
        imm_w = (field // 4) << 10
        has_getter = False
        for at in _sites(img, ret_bytes, text_end):
            if at < 12:
                continue
            w_s0 = word(at - 4)
            if (w_s0 & 0xfffffc1f) != (0xbd400000 | imm_w):   # ldr s0, [xR, #field]
                continue
            r = (w_s0 >> 5) & 31
            if resolve_ptr_load(max(0, at - 24), at - 4, r) == lim_ptr:
                has_getter = True
                break
        if not has_getter:
            continue
        copies = 1
        for pc in sites40:
            if abs(pc - setter_pc) < 64:
                continue
            win_lo, win_hi = max(0, pc - 32), min(text_end, pc + 96)
            has_ld_bak = False
            has_st_cur = False
            has_flag = False
            for k in range(win_lo, win_hi, 4):
                w = word(k)
                if (w & 0xfffffc1f) == (0xbd400000 | (((field + 4) // 4) << 10)):
                    has_ld_bak = True
                elif (w & 0xfffffc1f) == (0xbd000000 | ((field // 4) << 10)):
                    has_st_cur = True
                elif (w & 0xffc00000) == 0x39000000 and ((w >> 10) & 0xfff) == (low_flag & 0xfff):
                    if resolve_adrp_off(win_lo, k, (w >> 5) & 31, low_flag & 0xfff) == low_flag:
                        has_flag = True
            if has_ld_bak and has_st_cur and has_flag:
                copies = 2
                break
        verified[key] = (setter_pc, copies)

    if len(verified) > 1:
        return None, '[RED] multiple Anvil frame-rate limiters qualify'
    if not verified:
        return None, ''
    (lim_ptr, field, low_flag), (setter_pc, copies) = next(iter(verified.items()))
    return (lim_ptr, field, low_flag, copies), (
        f'Anvil FrameRateTarget at [{lim_ptr:#x}]+{field:#x} ({copies} copies), '
        f'low-FPS flag at {low_flag:#x} (setter {setter_pc:#x})'
    )


def find_katana_fps_mode(img, text_end, ro_off, data_off, data_end=None):
    """Locate Koei Tecmo Katana Engine's uint8 MaxFPSType global (0=30, 1=60, 2=120 fps).

    Matches a leaf SetMaxFPS-like mapper comparing w0 against 30, 60 and 120, mapping them to
    0/1/2 and storing one byte to a writable global, then cross-checks that at least one reader
    loads that byte and indexes a (30, 60, 120) table in rodata (u32[3] or 12-byte stride at +8).
    """
    word = lambda a: struct.unpack_from('<I', img, a)[0]
    end_limit = len(img) if data_end is None else data_end
    pat30 = struct.pack('<I', 0x7100781f)   # cmp w0, #0x1e
    cands = {}

    def resolve_adrp_off(lo, k, reg, imm):
        off = imm
        r = reg
        for j in range(k - 4, lo - 4, -4):
            u = word(j)
            if is_adrp(u) and (u & 31) == r:
                return adrp_page(u, j) + off
            if (u & 0xffc00000) == 0x91000000 and (u & 31) == r and off == 0:
                off = (u >> 10) & 0xfff
                r = (u >> 5) & 31
                continue
            if writes(u) == r:
                return None
        return None

    for pc in _sites(img, pat30, text_end):
        f_start = pc
        for k in range(pc - 4, max(-4, pc - 36), -4):
            w = word(k)
            if w in (0xd65f03c0, 0xd65f0fff) or (w >> 26) == 0x25:
                break
            f_start = k
        f_end = None
        for k in range(pc + 4, min(text_end, pc + 96), 4):
            w = word(k)
            if w in (0xd65f03c0, 0xd65f0fff):
                f_end = k
                break
            if (w >> 26) == 0x25:
                break
        if f_end is None:
            continue
        has60 = has120 = has_m0 = has_m1 = has_m2 = False
        strb_addrs = set()
        for k in range(f_start, f_end, 4):
            w = word(k)
            if w == 0x7100f01f:
                has60 = True
            elif w == 0x7101e01f:
                has120 = True
            elif (w & 0xffffffe0) in (0x2a1f03e0, 0x52800000):
                has_m0 = True
            elif (w & 0xffffffe0) == 0x52800020:
                has_m1 = True
            elif (w & 0xffffffe0) == 0x52800040:
                has_m2 = True
            elif (w & 0xffc00000) == 0x39000000:   # strb wT, [xB, #imm]
                addr = resolve_adrp_off(f_start, k, (w >> 5) & 31, (w >> 10) & 0xfff)
                if addr is not None and data_off <= addr < end_limit:
                    strb_addrs.add(addr)
        if has60 and has120 and has_m0 and has_m1 and has_m2 and len(strb_addrs) == 1:
            cands[next(iter(strb_addrs))] = pc

    if not cands:
        return None, ''

    verified = {}
    for addr, setter_pc in cands.items():
        page = addr & ~0xfff
        off = addr & 0xfff
        ldrb_hi = 0x39400000 | (off << 10)
        add_hi = 0x91000000 | (off << 10)
        ok = False
        for pc in range(0, text_end - 4, 4):
            w = word(pc)
            if (w & 0xfffffc00) not in (ldrb_hi, add_hi):
                continue
            b = (w >> 5) & 31
            matched_adrp = False
            for j in range(pc - 4, max(-4, pc - 28), -4):
                u = word(j)
                if is_adrp(u) and (u & 31) == b:
                    matched_adrp = (adrp_page(u, j) == page)
                    break
                if writes(u) == b:
                    break
            if not matched_adrp:
                continue
            for k in range(pc + 4, min(text_end - 4, pc + 84), 4):
                u = word(k)
                if not is_adrp(u):
                    continue
                tp = adrp_page(u, k)
                tr = u & 31
                for k2 in range(k + 4, min(text_end, k + 24), 4):
                    v = word(k2)
                    if (v & 0xffc00000) == 0x91000000 and ((v >> 5) & 31) == tr:
                        taddr = tp + ((v >> 10) & 0xfff)
                        if ro_off <= taddr <= data_off - 36:
                            if struct.unpack_from('<3I', img, taddr) == (30, 60, 120):
                                ok = True
                                break
                            if (struct.unpack_from('<I', img, taddr + 8)[0],
                                struct.unpack_from('<I', img, taddr + 20)[0],
                                struct.unpack_from('<I', img, taddr + 32)[0]) == (30, 60, 120):
                                ok = True
                                break
                        break
                    if writes(v) == tr:
                        break
                if ok:
                    break
            if ok:
                break
        if ok:
            verified[addr] = setter_pc

    if len(verified) > 1:
        return None, '[RED] multiple Katana MaxFPSType globals qualify'
    if not verified:
        return None, ''
    addr, setter_pc = next(iter(verified.items()))
    return addr, f'Katana MaxFPSType enum at main+{addr:#x} (setter {setter_pc:#x})'


def find_katana_fps_table_mode(img, text_end, ro_off, data_off, data_end=None):
    """Locate Koei Tecmo Katana Engine's int32 FPS mode global indexing its 20-byte rodata table.

    The table rows are {uint32 fps, float dt, uint32 present_interval, uint32 u3, float max_dt}:
    [0]=60, [1]=30, [2]=60, [3]=120, ... Cross-checks that a single writable int32 global is both
    read (ldrsw + stride-20 multiply into that table, >=4 sites) and written (str in a table setter).
    """
    end_limit = len(img) if data_end is None else data_end
    pat = struct.pack('<IfIIfIfIIfIfIIfIfIIf',
                      60, 1.0 / 60.0, 1, 1, 1.0 / 15.0,
                      30, 1.0 / 30.0, 2, 2, 1.0 / 15.0,
                      60, 1.0 / 60.0, 1, 1, 1.0 / 15.0,
                      120, 1.0 / 120.0, 1, 1, 1.0 / 15.0)
    tpos = img.find(pat, ro_off, data_off)
    if tpos < 0:
        return None, ''
    if img.find(pat, tpos + 1, data_off) >= 0:
        return None, '[RED] multiple Katana 20-byte FPS tables qualify'

    word = lambda a: struct.unpack_from('<I', img, a)[0]
    rel = relocated(img)

    def is_cf(u):
        return ((u & 0x7c000000) == 0x14000000 or (u & 0xfe000000) == 0xd6000000 or
                (u & 0x7e000000) in (0x34000000, 0x36000000) or (u & 0xff000010) == 0x54000000)

    def clobbers(u, reg):
        if is_cf(u):
            return False
        if (u & 0x3e400000) == 0x28400000 and not ((u >> 26) & 1):  # ldp / ldnp / ldpsw
            if (u & 31) == reg or ((u >> 10) & 31) == reg:
                return True
            return ((u >> 23) & 3) in (1, 3) and ((u >> 5) & 31) == reg
        if (u & 0xffc00000) == 0xb9800000 or (u & 0xffe00c00) == 0xb8800000:  # ldrsw
            return (u & 31) == reg
        return writes(u) == reg

    def mov_src(u, rd):
        if (u & 0x7fe0ffe0) == 0x2a0003e0 and (u & 31) == rd:  # mov xD/wD, xM/wM
            rm = (u >> 16) & 31
            return rm if rm != 31 else None
        if (u & 0xfffffc00) == 0x93407c00 and (u & 31) == rd:  # sxtw xD, wN
            rn = (u >> 5) & 31
            return rn if rn != 31 else None
        return None

    def resolve_global_addr(lo, k, reg, off=0):
        r, extra = reg, off
        for j in range(k - 4, lo - 4, -4):
            u = word(j)
            if is_cf(u):
                return None
            if is_adrp(u) and (u & 31) == r:
                return adrp_page(u, j) + extra
            if (u & 0xffc00000) == 0x91000000 and (u & 31) == r and extra == off:
                extra += (u >> 10) & 0xfff
                r = (u >> 5) & 31
                continue
            if (u & 0xffc00000) == 0xf9400000 and (u & 31) == r and extra == 0:
                got_off = ((u >> 10) & 0xfff) * 8
                b = (u >> 5) & 31
                for j2 in range(j - 4, lo - 4, -4):
                    v = word(j2)
                    if is_cf(v):
                        return None
                    if is_adrp(v) and (v & 31) == b:
                        return rel.get(adrp_page(v, j2) + got_off)
                    if clobbers(v, b):
                        return None
                return None
            if clobbers(u, r):
                return None
        return None

    def holds_20(blk_lo, before_pc, reg):
        r = reg
        for k in range(before_pc - 4, blk_lo - 4, -4):
            u = word(k)
            if (z := movz_w(u)) and z[0] == r:
                return z[1] == 20
            src = mov_src(u, r)
            if src is not None:
                r = src
                continue
            if clobbers(u, r):
                return False
        return False

    tpage, tlo = tpos & ~0xfff, tpos & 0xfff
    readers, writers = {}, {}
    for pc in range(0, text_end - 4, 4):
        w = word(pc)
        if not is_adrp(w) or adrp_page(w, pc) != tpage:
            continue
        tr = w & 31
        add_pc = None
        for k in range(pc + 4, min(text_end, pc + 24), 4):
            u = word(k)
            if is_cf(u):
                break
            if (u & 0xffc00000) == 0x91000000 and ((u >> 5) & 31) == tr and ((u >> 10) & 0xfff) == tlo:
                add_pc = k
                break
            if clobbers(u, tr):
                break
        if add_pc is None:
            continue
        treg = word(add_pc) & 31
        blk_lo = pc
        for k in range(pc - 4, max(-4, pc - 0x44), -4):
            if is_cf(word(k)):
                break
            blk_lo = k
        blk_hi = add_pc + 4
        for k in range(add_pc + 4, min(text_end, add_pc + 0x40), 4):
            if is_cf(word(k)):
                break
            blk_hi = k + 4

        for mul_pc in range(blk_lo, blk_hi, 4):
            m = word(mul_pc)
            if (m & 0xffe08000) != 0x9b200000:   # smaddl / smull (bit 15 == 0; excludes smsubl)
                continue
            rd, rn, ra, rm = m & 31, (m >> 5) & 31, (m >> 10) & 31, (m >> 16) & 31
            uses_tab = False
            if ra != 31:
                if mul_pc > add_pc:
                    r = ra
                    for k in range(mul_pc - 4, add_pc, -4):
                        u = word(k)
                        src = mov_src(u, r)
                        if src is not None:
                            r = src
                        elif clobbers(u, r):
                            r = None
                            break
                    uses_tab = (r == treg)
            else:
                # smull xD, wN, wM combined with treg via add or register-offset ldr [treg, xD]
                t_ok = all(not clobbers(word(k), treg) for k in range(add_pc + 4, mul_pc + 4, 4)) if mul_pc > add_pc else True
                d_ok = all(not clobbers(word(k), rd) for k in range(mul_pc + 4, add_pc + 4, 4)) if add_pc > mul_pc else True
                if t_ok and d_ok:
                    for k in range(max(add_pc, mul_pc) + 4, blk_hi, 4):
                        c = word(k)
                        if (((c & 0xffe0fc00) == 0x8b000000 or
                             (c & 0xffe0fc00) in (0xb8606800, 0xf8606800, 0xbc606800, 0xfc606800, 0xb8a06800)) and
                                {(c >> 5) & 31, (c >> 16) & 31} == {treg, rd}):
                            uses_tab = True
                            break
                        if clobbers(c, treg) or clobbers(c, rd):
                            break
            if not uses_tab:
                continue

            rn20 = holds_20(blk_lo, mul_pc, rn)
            rm20 = holds_20(blk_lo, mul_pc, rm)
            if rn20 == rm20:
                continue
            idx_reg = rm if rn20 else rn
            if idx_reg == 31:
                continue

            r = idx_reg
            for k in range(mul_pc - 4, blk_lo - 4, -4):
                u = word(k)
                if (u & 0xffc00000) in (0xb9800000, 0xb9400000) and (u & 31) == r:   # ldrsw / ldr w
                    imm = ((u >> 10) & 0xfff) * 4
                    g = resolve_global_addr(max(blk_lo, k - 0x30), k, (u >> 5) & 31, imm)
                    if g is not None and data_off <= g <= end_limit - 4 and (g & 3) == 0:
                        readers.setdefault(g, set()).add(pc)
                    break
                if (u & 0xffc00000) == 0xb9000000 and (u & 31) == r:                 # str w
                    imm = ((u >> 10) & 0xfff) * 4
                    g = resolve_global_addr(max(blk_lo, k - 0x30), k, (u >> 5) & 31, imm)
                    if g is not None and data_off <= g <= end_limit - 4 and (g & 3) == 0:
                        writers.setdefault(g, set()).add(pc)
                    continue
                src = mov_src(u, r)
                if src is not None:
                    r = src
                    continue
                if clobbers(u, r):
                    break
            if rd != idx_reg:
                for k in range(mul_pc + 4, blk_hi, 4):
                    u = word(k)
                    if (u & 0xffc00000) == 0xb9000000 and (u & 31) == idx_reg:       # str w
                        imm = ((u >> 10) & 0xfff) * 4
                        g = resolve_global_addr(max(blk_lo, k - 0x30), k, (u >> 5) & 31, imm)
                        if g is not None and data_off <= g <= end_limit - 4 and (g & 3) == 0:
                            writers.setdefault(g, set()).add(pc)
                        continue
                    if clobbers(u, idx_reg):
                        break

    cands = [g for g, rs in readers.items() if len(rs) >= 4 and g in writers]
    if len(cands) > 1:
        return None, '[RED] multiple Katana int32 FPS mode globals qualify'
    if not cands:
        return None, ''
    g = cands[0]
    return g, f'Katana int32 FPS mode at main+{g:#x} ({len(readers[g])} readers, {len(writers[g])} writers of table main+{tpos:#x})'


def find_cryengine_fps(img, text_end, ro_off, data_off, data_end=None):
    """Locate CryEngine's sys_MaxFPS CVar int32 and Saber's render-thread minimum period float.

    sys_MaxFPS is anchored on IConsole::Register("sys_MaxFPS", &var, default, ...) in main.
    The render-thread period is anchored on the nn::os::SleepThread wait that sleeps
    (int64)((period - elapsed) * 1e6f) * 1000 ns when period > elapsed.
    """
    end_limit = len(img) if data_end is None else data_end
    if b'sys_MaxFPS\0' not in img[ro_off:data_off]:
        return None, ''
    word = lambda a: struct.unpack_from('<I', img, a)[0]

    def resolve_adrp_add(lo, k, reg, extra=0, allow_bl=False):
        off = extra
        r = reg
        for j in range(k - 4, lo - 4, -4):
            u = word(j)
            if u in (0xd65f03c0, 0xd65f0fff) or (u & 0xfffffc1f) == 0xd61f0000:
                return None
            if not allow_bl and ((u >> 26) == 0x25 or (u & 0xfffffc1f) == 0xd63f0000):
                return None
            if is_adrp(u) and (u & 31) == r:
                return adrp_page(u, j) + off
            if (u & 0xff800000) == 0x91000000 and (u & 31) == r and off == extra:
                off += ((u >> 10) & 0xfff) << (12 * ((u >> 22) & 1))
                r = (u >> 5) & 31
                continue
            if writes(u) == r:
                return None
        return None

    # Step 1: IConsole::Register("sys_MaxFPS", &g_sys_MaxFPS, default_imm, ...)
    str_vas = []
    pos = ro_off
    while True:
        idx = img.find(b'sys_MaxFPS\0', pos, data_off)
        if idx < 0:
            break
        if idx == ro_off or img[idx - 1] == 0:
            str_vas.append(idx)
        pos = idx + 1

    maxfps_cands = {}
    for str_va in str_vas:
        tlo = str_va & 0xfff
        for rn in range(31):
            pat = struct.pack('<I', 0x91000001 | (tlo << 10) | (rn << 5))
            for pc in _sites(img, pat, text_end):
                page_va = resolve_adrp_add(max(0, pc - 32), pc, rn, tlo)
                if page_va != str_va:
                    continue
                # Find the virtual call blr xV after loading the name into x1.
                blr_pc = None
                blr_reg = None
                for k in range(pc + 4, min(text_end, pc + 64), 4):
                    u = word(k)
                    if (u & 0xfffffc1f) == 0xd63f0000:
                        blr_pc = k
                        blr_reg = (u >> 5) & 31
                        break
                    if u in (0xd65f03c0, 0xd65f0fff) or (u & 0x7c000000) == 0x14000000 or (u & 0xfffffc1f) == 0xd61f0000:
                        break
                if blr_pc is None or blr_reg is None:
                    continue
                # Walk back to the start of this call setup block.
                blk_lo = max(0, pc - 40)
                for k in range(pc - 4, blk_lo - 4, -4):
                    u = word(k)
                    if (u in (0xd65f03c0, 0xd65f0fff) or (u & 0x7c000000) == 0x14000000 or
                            (u & 0xfffffc1f) in (0xd61f0000, 0xd63f0000) or
                            (u & 0x7e000000) == 0x34000000 or (u & 0x7e000000) == 0x36000000 or
                            (u & 0xff000010) == 0x54000000):
                        blk_lo = k + 4
                        break
                # Verify vtable dispatch through [x0], w3 immediate default, and x2 static global.
                vt_base = None
                has_vtable = False
                has_w3_imm = False
                x2_va = None
                for k in range(blr_pc - 4, blk_lo - 4, -4):
                    u = word(k)
                    if vt_base is None and (u & 0xffc0001f) == (0xf9400000 | blr_reg):
                        vt_base = (u >> 5) & 31
                    elif vt_base is not None and not has_vtable and u == (0xf9400000 | vt_base):
                        has_vtable = True
                    if not has_w3_imm:
                        if u == 0x2a1f03e3 or (u & 0xff80001f) in (0x52800003, 0x12800003):
                            has_w3_imm = True
                    if x2_va is None and (u & 0xff80001f) == 0x91000002:
                        lo = ((u >> 10) & 0xfff) << (12 * ((u >> 22) & 1))
                        va = resolve_adrp_add(blk_lo, k, (u >> 5) & 31, lo)
                        if va is not None and data_off <= va <= end_limit - 4 and (va & 3) == 0:
                            x2_va = va
                if has_vtable and has_w3_imm and x2_va is not None:
                    maxfps_cands[x2_va] = pc

    if len(maxfps_cands) > 1:
        return None, '[RED] multiple CryEngine sys_MaxFPS globals qualify'
    if not maxfps_cands:
        return None, ''
    maxfps_va, maxfps_site = next(iter(maxfps_cands.items()))

    # Step 2: Saber CryEngine render-thread minimum frame period float (seconds)
    # anchored on nn::os::SleepThread((int64)((period - elapsed) * 1e6f) * 1000).
    period_cands = {}
    if b'_ZN2nn2os11SleepThreadENS_8TimeSpanE\0' in img:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import nso_match
        try:
            module = nso_match.Image(img, text_end)
        except nso_match.MatchError:
            module = None
        if module is not None:
            pos = 0
            while True:
                idx = img.find(b'\x38\x9e', pos, text_end)
                if idx < 0:
                    break
                pos = idx + 2
                if (idx & 3) != 2:
                    continue
                pc = idx - 2
                w = word(pc)
                if (w & 0xfffffc00) != 0x9e380000:  # fcvtzs xD, sN
                    continue
                xd, sn = w & 31, (w >> 5) & 31
                # Require mul x0, xD, xM (with xM = 1000) and bl SleepThread shortly after.
                sleep_pc = None
                mul_reg = None
                for k in range(pc + 4, min(text_end, pc + 24), 4):
                    u = word(k)
                    if (u & 0xffe0fc1f) == 0x9b007c00:  # mul x0, xA, xB
                        ra, rb = (u >> 5) & 31, (u >> 16) & 31
                        if ra == xd:
                            mul_reg = rb
                        elif rb == xd:
                            mul_reg = ra
                    elif (u >> 26) == 0x25:
                        imm = (u & 0x3ffffff) - ((u & 0x2000000) << 1)
                        if module._plt_import(k + imm * 4) == '_ZN2nn2os11SleepThreadENS_8TimeSpanE':
                            sleep_pc = k
                        break
                    elif u in (0xd65f03c0, 0xd65f0fff) or (u & 0x7c000000) == 0x14000000 or (u & 0xfffffc1f) == 0xd61f0000:
                        break
                if sleep_pc is None or mul_reg is None:
                    continue
                has_1000 = any(
                    (word(k) & 0xffe0001f) == (0x52800000 | mul_reg) and ((word(k) >> 5) & 0xffff) == 1000
                    for k in range(max(0, pc - 24), sleep_pc, 4)
                )
                if not has_1000:
                    continue
                # Walk back to verify fmul 1e6f, fsub sPer - sElap, b.le over sleep, fcmp sPer, sElap, ldr sPer, [xB, #imm].
                win_lo = max(0, pc - 64)
                fmul_pc = s_diff = s_scale = None
                for k in range(pc - 4, win_lo - 4, -4):
                    u = word(k)
                    if (u & 0xffe0fc1f) == (0x1e200800 | sn):  # fmul sN, sA, sB
                        fmul_pc = k
                        sa, sb = (u >> 5) & 31, (u >> 16) & 31
                        # Check which operand is 1e6f (0x49742400).
                        for cand_scale, cand_diff in ((sb, sa), (sa, sb)):
                            for m in range(k - 4, max(0, k - 36) - 4, -4):
                                um = word(m)
                                if (um & 0xfffffc1f) == (0x1e270000 | cand_scale):  # fmov sScale, wT
                                    wt = (um >> 5) & 31
                                    lo16 = hi16 = None
                                    for c in range(m - 4, max(0, m - 24) - 4, -4):
                                        uc = word(c)
                                        if (uc & 0xffe0001f) == (0x72a00000 | wt):
                                            hi16 = (uc >> 5) & 0xffff
                                        elif (uc & 0xffe0001f) == (0x52800000 | wt):
                                            lo16 = (uc >> 5) & 0xffff
                                    if hi16 == 0x4974 and lo16 == 0x2400:
                                        s_scale, s_diff = cand_scale, cand_diff
                                    break
                                if (um & 0xffc0001f) == (0xbd400000 | cand_scale):  # ldr sScale, [xR, #imm]
                                    imm_f = ((um >> 10) & 0xfff) * 4
                                    va = resolve_adrp_add(max(0, m - 24), m, (um >> 5) & 31, imm_f)
                                    if va is not None and ro_off <= va <= data_off - 4 and word(va) == 0x49742400:
                                        s_scale, s_diff = cand_scale, cand_diff
                                    break
                            if s_scale is not None:
                                break
                        break
                if fmul_pc is None or s_diff is None:
                    continue
                fsub_pc = s_per = s_elap = None
                for k in range(fmul_pc - 4, max(0, fmul_pc - 24) - 4, -4):
                    u = word(k)
                    if (u & 0xffe0fc1f) == (0x1e203800 | s_diff):  # fsub sDiff, sPer, sElap
                        fsub_pc = k
                        s_per, s_elap = (u >> 5) & 31, (u >> 16) & 31
                        break
                if fsub_pc is None or s_per is None or s_elap is None:
                    continue
                ble_pc = None
                for k in range(fsub_pc - 4, max(0, fsub_pc - 24) - 4, -4):
                    u = word(k)
                    if (u & 0xff00001f) == 0x5400000d:  # b.le
                        imm19 = (u >> 5) & 0x7ffff
                        if imm19 & 0x40000:
                            imm19 -= 0x80000
                        tgt = k + imm19 * 4
                        if sleep_pc + 4 <= tgt <= sleep_pc + 16:
                            ble_pc = k
                        break
                if ble_pc is None:
                    continue
                fcmp_pc = None
                for k in range(ble_pc - 4, max(0, ble_pc - 16) - 4, -4):
                    u = word(k)
                    if u == (0x1e202000 | (s_elap << 16) | (s_per << 5)):  # fcmp sPer, sElap
                        fcmp_pc = k
                        break
                if fcmp_pc is None:
                    continue
                for k in range(fcmp_pc - 4, max(0, fcmp_pc - 20) - 4, -4):
                    u = word(k)
                    if (u & 0xffc0001f) == (0xbd400000 | s_per):  # ldr sPer, [xB, #imm]
                        xb = (u >> 5) & 31
                        imm_f = ((u >> 10) & 0xfff) * 4
                        va = resolve_adrp_add(max(0, k - 96), k, xb, imm_f, allow_bl=(xb >= 19))
                        if va is not None and data_off <= va <= end_limit - 4 and (va & 3) == 0:
                            period_cands[va] = k
                        break

    if len(period_cands) > 1:
        return None, '[RED] multiple CryEngine render-period globals qualify'
    period_va, period_site = next(iter(period_cands.items())) if period_cands else (None, None)
    desc = f'CryEngine sys_MaxFPS at main+{maxfps_va:#x} (reg {maxfps_site:#x})'
    if period_va is not None:
        desc += f', render period at main+{period_va:#x} (sleep {period_site:#x})'
    return (maxfps_va, period_va), desc


def find_dragon_fps_mode(img, text_end, ro_off, data_off, data_end=None):
    """Locate Ryu Ga Gotoku Studio's Dragon Engine uint32 FPS mode global (1=120, 2=90, 3=60, 4=30 fps).

    Anchors on Dragon Engine's two nanosecond period tables in rodata:
      T4 = (8333333, 11111111, 16666666, 33333333) indexed by (mode - 1) for min_dt clamping,
      T5 = (8333333, 8333333, 11111111, 16666666, 33333333) indexed by mode for fixed-dt fallback.
    Finds the single frame-clock function referencing both tables, verifies the 120/90/60/30 fps
    immediates and 60 / fps udiv present-interval computation, and traces the mode register backward
    through scene-cap clamps (csel/csinc) to its writable uint32 global in data (initial 1..4).
    """
    end_limit = len(img) if data_end is None else data_end
    t5_pat = struct.pack('<5I', 8333333, 8333333, 11111111, 16666666, 33333333)
    t4_pat = struct.pack('<4I', 8333333, 11111111, 16666666, 33333333)

    t5_pos = img.find(t5_pat, ro_off, data_off)
    if t5_pos < 0:
        return None, ''
    if img.find(t5_pat, t5_pos + 1, data_off) >= 0:
        return None, '[RED] multiple Dragon Engine 5-entry FPS period tables qualify'

    # T4 is also a suffix of T5 at t5_pos + 4; locate the standalone 4-entry table.
    t4_hits = []
    pos = ro_off
    while True:
        p = img.find(t4_pat, pos, data_off)
        if p < 0:
            break
        if p != t5_pos + 4:
            t4_hits.append(p)
        pos = p + 4
    if not t4_hits:
        return None, ''
    if len(t4_hits) > 1:
        return None, '[RED] multiple Dragon Engine 4-entry FPS period tables qualify'
    t4_pos = t4_hits[0]

    word = lambda a: struct.unpack_from('<I', img, a)[0]
    rel = relocated(img)

    def find_table_loads(table_va):
        """Return [(pc, idx_reg)] for adrp+add referencing table_va followed by ldr wD, [xT, wIdx, ext #2]."""
        tpage, tlo = table_va & ~0xfff, table_va & 0xfff
        out = []
        for pc in range(0, text_end - 8, 4):
            w = word(pc)
            if not is_adrp(w) or adrp_page(w, pc) != tpage:
                continue
            tr = w & 31
            add_pc = None
            treg = None
            for k in range(pc + 4, min(text_end, pc + 24), 4):
                u = word(k)
                if (u & 0xffc00000) == 0x91000000 and ((u >> 5) & 31) == tr and ((u >> 10) & 0xfff) == tlo:
                    add_pc = k
                    treg = u & 31
                    break
                if writes(u) == tr:
                    break
            if add_pc is None:
                continue
            for k in range(add_pc + 4, min(text_end, add_pc + 24), 4):
                u = word(k)
                # ldr wD, [xT, wIdx, uxtw/sxtw #2] or [xT, xIdx, lsl #2]: size=10, V=0, opc=01, bit12=1(scale)
                if (u & 0xffe01c00) == 0xb8601800 and ((u >> 5) & 31) == treg:
                    option = (u >> 13) & 7
                    if option in (2, 3, 6):  # uxtw, lsl, sxtw
                        out.append((pc, (u >> 16) & 31))
                        break
                if writes(u) == treg:
                    break
        return out

    def resolve_global_load(lo, ldr_pc, base_reg, imm_bytes):
        """Resolve a writable global address from ldr wM, [xBase, #imm_bytes] via adrp / adrp+add / GOT."""
        r, off = base_reg, imm_bytes
        for j in range(ldr_pc - 4, lo - 4, -4):
            u = word(j)
            if is_adrp(u) and (u & 31) == r:
                return adrp_page(u, j) + off
            if (u & 0xffc00000) == 0x91000000 and (u & 31) == r:
                off += (u >> 10) & 0xfff
                r = (u >> 5) & 31
                continue
            if (u & 0xffc00000) == 0xf9400000 and (u & 31) == r and off == 0:
                got_off = ((u >> 10) & 0xfff) * 8
                b = (u >> 5) & 31
                for j2 in range(j - 4, lo - 4, -4):
                    v = word(j2)
                    if is_adrp(v) and (v & 31) == b:
                        return rel.get(adrp_page(v, j2) + got_off)
                    if writes(v) == b:
                        return None
                return None
            if writes(u) == r:
                return None
        return None

    t4_loads = find_table_loads(t4_pos)
    t5_loads = find_table_loads(t5_pos)
    if not t4_loads or not t5_loads:
        return None, ''

    cands = {}
    for p4, idx4 in t4_loads:
        for p5, idx5 in t5_loads:
            if not (0 < p5 - p4 < 0x600):
                continue
            win_lo = max(0, p4 - 0x180)
            win_hi = min(text_end, p5 + 0x60)

            # Verify target FPS immediates (120, 90, 60, 30) and 60 / fps udiv in the same window.
            fps_imms = set()
            has_udiv_60 = False
            for k in range(max(0, p4 - 0x100), win_hi, 4):
                u = word(k)
                z = movz_w(u)
                if z and z[1] in (30, 60, 90, 120):
                    fps_imms.add(z[1])
                if k >= p5 and (u & 0xffe0fc00) == 0x1ac00800:  # udiv wD, wN, wM
                    wn = (u >> 5) & 31
                    for j in range(k - 4, max(p5 - 8, k - 24), -4):
                        z2 = movz_w(word(j))
                        if z2 and z2 == (wn, 60):
                            has_udiv_60 = True
                            break
                        if writes(word(j)) == wn:
                            break
            if fps_imms != {30, 60, 90, 120} or not has_udiv_60:
                continue

            # Find sub wIdx4, wMode, #1 before p4 (typically right before the jump table switch).
            sub_pc, mode_reg = None, None
            for k in range(p4 - 4, max(-4, p4 - 0x100), -4):
                u = word(k)
                if (u & 0xffc00000) == 0x51000000 and (u & 31) == idx4 and ((u >> 10) & 0xfff) == 1:
                    sub_pc = k
                    mode_reg = (u >> 5) & 31
                    break
            if sub_pc is None or mode_reg != idx5:
                continue

            # Trace mode_reg backward through scene-cap csel/csinc clamps to its ldr wMode, [xBase, #imm].
            cur_reg = mode_reg
            for k in range(sub_pc - 4, win_lo - 4, -4):
                u = word(k)
                if writes(u) != cur_reg:
                    continue
                # csel / csinc / csinv / csneg wD, wN, wM, cond: keep tracing wN if wN == cur_reg
                if (u & 0x3fe00800) == 0x1a800000:
                    rn = (u >> 5) & 31
                    rm = (u >> 16) & 31
                    if rn == cur_reg or rm == cur_reg:
                        continue
                    break
                # mov wD, wM
                if (u & 0x7fe0ffe0) == 0x2a0003e0:
                    rm = (u >> 16) & 31
                    if rm != 31:
                        cur_reg = rm
                        continue
                    break
                # ldr wD, [xBase, #imm]
                if (u & 0xffc00000) == 0xb9400000:
                    base_reg = (u >> 5) & 31
                    imm_b = ((u >> 10) & 0xfff) * 4
                    va = resolve_global_load(max(0, k - 48), k, base_reg, imm_b)
                    if va is not None and data_off <= va <= end_limit - 4 and (va & 3) == 0:
                        if va + 4 <= len(img):
                            init_val = struct.unpack_from('<I', img, va)[0]
                            if init_val not in (1, 2, 3, 4):
                                break
                        else:
                            init_val = 0
                        cands[va] = init_val
                break

    if len(cands) > 1:
        return None, '[RED] multiple Dragon Engine FPS mode globals qualify'
    if not cands:
        return None, ''
    va, init_val = next(iter(cands.items()))
    return va, f'Dragon Engine FPS mode at main+{va:#x} (initial {init_val})'


if __name__ == '__main__':
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import nso
    for path in sys.argv[1:]:
        try: m = nso.read(path)
        except nso.Error as e: print(f'{path}\t-\t{e}'); continue
        img = bytes(m.image)
        g, f, why = find_float(img, m.text_end, m.segments[2][0], len(img) + m.bss)
        if g is None and not why.startswith('[RED] '): g, f, why = find(img, m.text_end, m.segments[1][0], m.segments[2][0])
        if g is None and not why.startswith('[RED] '):
            av, av_why = find_anvil_limiter(img, m.text_end, m.segments[1][0], m.segments[2][0], len(img) + m.bss)
            if av_why: why = av_why
            else:
                km, km_why = find_katana_fps_mode(img, m.text_end, m.segments[1][0], m.segments[2][0], len(img) + m.bss)
                if km_why: why = km_why
                else:
                    kt, kt_why = find_katana_fps_table_mode(img, m.text_end, m.segments[1][0], m.segments[2][0], len(img) + m.bss)
                    if kt_why: why = kt_why
                    else:
                        dr, dr_why = find_dragon_fps_mode(img, m.text_end, m.segments[1][0], m.segments[2][0], len(img) + m.bss)
                        if dr_why: why = dr_why
                        else:
                            cr, cr_why = find_cryengine_fps(img, m.text_end, m.segments[1][0], m.segments[2][0], len(img) + m.bss)
                            if cr_why: why = cr_why
                            else:
                                t, t_why = find_nlg_limiter(img, m.text_end, m.segments[1][0], m.segments[2][0])
                                if t_why: why = t_why
                                else:
                                    c, c_why = find_criterion_timing(img, m.text_end, m.segments[2][0], len(img) + m.bss)
                                    if c_why: why = c_why
        print(f'{path}\t{m.build_id[:16].hex()}\t{why}')
