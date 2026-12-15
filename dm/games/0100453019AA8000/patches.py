# Xenoblade Chronicles X DE: changes to the game's own module, by NSO build ID.
# Nintendo SDK changes belong to dm/tools/sdk_patches.py.
import bisect
import struct

from loader_census import adrp, got_values
from monolith_region import locate_compact_region_and_arena
from nso_asm import ADRP, B, LDRX
from nso_match import MatchError


def _bl_target(w, pc):
    if (w & 0xfc000000) != 0x94000000:
        return None
    imm = w & 0x3ffffff
    if imm & (1 << 25):
        imm -= 1 << 26
    return pc + (imm << 2)


def _adrp_add(img, pc):
    w0, w1 = struct.unpack_from('<2I', img, pc)
    page = adrp(w0, pc)
    if page is None or (w1 & 0xffc00000) != 0x91000000:
        return None
    rd0 = page[0]
    rn1, rd1 = (w1 >> 5) & 0x1f, w1 & 0x1f
    if rn1 != rd0 or rd1 != rd0:
        return None
    return page[1] + ((w1 >> 10) & 0xfff)


def _locate_camera_step(module):
    img, text_end = module.image, module.text_end
    starts = sorted(module.functions)
    ends = [module.functions[s] for s in starts]

    def fn_of(addr):
        i = bisect.bisect_right(starts, addr) - 1
        if i >= 0 and starts[i] <= addr < ends[i]:
            return starts[i], ends[i]
        return None

    def scan_words(pat_words):
        pat = struct.pack('<' + 'I' * len(pat_words), *pat_words)
        hits, pos = [], img.find(pat, 0, text_end)
        while pos >= 0:
            if pos % 4 == 0:
                hits.append(pos)
            pos = img.find(pat, pos + 1, text_end)
        return hits

    # 1. clamped task step: unique 60 / interval -> scvtf -> fdiv s9 -> bl elapsed_sec -> fadd s1, s9, s9 -> fmov s2, #30.
    cs_sig = (0x52800789, 0x1ac80d28, 0x1e220108, 0xb9000fe8, 0x1e281809, 0xbd0013e9)
    cs_hits = scan_words(cs_sig)
    if len(cs_hits) != 1 or fn_of(cs_hits[0]) is None:
        raise MatchError(f'expected 1 XCX clamped task step anchor, found {len(cs_hits)}')
    cs_s, cs_e = fn_of(cs_hits[0])
    mark = cs_hits[0]

    # Locate elapsed_sec call immediately after str s9, [sp, #0x10].
    es_s = _bl_target(struct.unpack_from('<I', img, mark + 24)[0], mark + 24)
    if es_s is None or es_s not in module.functions or module.functions[es_s] - es_s != 32:
        raise MatchError('clamped task step does not call 32-byte elapsed seconds getter')
    if (struct.unpack_from('<I', img, es_s + 8)[0], struct.unpack_from('<I', img, es_s + 24)[0],
            struct.unpack_from('<I', img, es_s + 28)[0]) != (0xf9400108, 0x2f00e400, 0xd65f03c0):
        raise MatchError('unexpected elapsed seconds body')
    es_ldr = struct.unpack_from('<I', img, es_s + 16)[0]
    if (es_ldr & 0xffc003ff) != 0xbd400100:
        raise MatchError('elapsed seconds getter does not load float from [x8, #off]')

    # Locate interval getter call just before cmp w0, #0; mov w8, #2 in clamped task step.
    getters = [
        _bl_target(struct.unpack_from('<I', img, p)[0], p)
        for p in range(max(cs_s, mark - 0x20), mark, 4)
        if _bl_target(struct.unpack_from('<I', img, p)[0], p) is not None
        and struct.unpack_from('<2I', img, p + 4) == (0x7100001f, 0x52800048)
    ]
    if len(getters) != 1 or getters[0] not in module.functions or module.functions[getters[0]] - getters[0] != 16:
        raise MatchError(f'expected 1 16-byte interval getter call, found {len(getters)}')
    g_s = getters[0]
    interval_addr = _adrp_add(img, g_s)
    if interval_addr is None or struct.unpack_from('<2I', img, g_s + 8) != (0xb9400100, 0xd65f03c0):
        raise MatchError('unexpected interval getter body')

    # 2. interval setter: unique 32-byte function writing w0 to GOT[0] (== interval_addr) and previous to GOT[1].
    relocs = got_values(img)
    setters = []
    for s, e in module.functions.items():
        if e - s != 32:
            continue
        if struct.unpack_from('<4I', img, s + 16) != (0xb940010a, 0xb9000100, 0xb900012a, 0xd65f03c0):
            continue
        p0, p1 = adrp(struct.unpack_from('<I', img, s)[0], s), adrp(struct.unpack_from('<I', img, s + 4)[0], s + 4)
        l0, l1 = struct.unpack_from('<2I', img, s + 8)
        if (p0 and p1 and p0[0] == 8 and p1[0] == 9
                and (l0 & 0xffc003ff) == 0xf9400108 and (l1 & 0xffc003ff) == 0xf9400129):
            got0 = p0[1] + ((l0 >> 10) & 0xfff) * 8
            got1 = p1[1] + ((l1 >> 10) & 0xfff) * 8
            if relocs.get(got0) == interval_addr and relocs.get(got1) == interval_addr + 4:
                setters.append(s)
    if len(setters) != 1:
        raise MatchError(f'expected 1 interval setter, found {len(setters)}')
    setter_s = setters[0]

    # 3. orbit controller: unique ldr s8, [x21, #0xb4]; mov w8, #0x37bd; movk w8, #0x3586, lsl #16 (1e-6f).
    orb_hits = scan_words((0xbd40b6a8, 0x5286f7a8, 0x72a6b0c8))
    if len(orb_hits) != 1 or fn_of(orb_hits[0]) is None:
        raise MatchError(f'expected 1 camera orbit controller site, found {len(orb_hits)}')
    orb_s, _ = fn_of(orb_hits[0])
    site = orb_hits[0]

    return orb_s, {
        'site_delta': site - orb_s,
        'gain_orig': bytes(img[site:site + 4]).hex(),
        'elapsed_ldr_s2': (es_ldr & 0xffffffe0) | 2,
    }, {
        'interval setter': setter_s,
        'elapsed seconds': es_s,
        'clamped task step': cs_s,
    }


CUTS = {
    # Monolith's allocator directly reserves 60 GB, then a 4 GB + 128 KB
    # first arena. Neither fits the iPhone layout. The SDK StandardAllocator
    # gate cannot adapt these nn::os calls, and disabling virtual memory has
    # no fallback: nninitStartup discards that setting's result.
    # Keep the bump, subtraction and stored capacity consistent when reducing
    # the first arena to 512 MB + 128 KB inside a 4 GB outer region.
    # This is a platform-limit workaround; later-game allocation peaks remain
    # open. All six cuts must apply together (the atomic matcher below).
    '3f2425864cf226844511065f77aa3e36': [
        (0x13f3cf0, 'e001c0d2', '2000c0d2', 'malloc address region: 60 GB to 4 GB'),
        (0xbabe70, 'e98340b2', 'e9ff9fd2', 'first arena bump size, low part: mov x9,#0xffff'),
        (0xbabe80, '4900a0f2', '4900a4f2', 'first arena bump size: 512 MB + 128 KB + 64 KB - 1'),
        (0xbabf04, 'ea7b5fb2', 'ea8361b2', 'first arena subtraction, sign extension'),
        (0xbabf0c, 'caffbff2', 'caffbbf2', 'first arena subtraction: -(512 MB + 128 KB)'),
        (0xbabf1c, '2800c0f2', '4800a4f2', 'first arena stored capacity: 512 MB + 128 KB'),
    ],
}

# Both complete functions and their callees match in base 1.0.0 and 1.0.1.
# The base is static enrollment evidence, not another supported build row.
# A forged 1.0.1 build ID takes this rule and rewrites byte-identically to CUTS.
MATCH_CUTS = {'main': [
    {'name': 'Monolith malloc region and first arena',
     'locate': locate_compact_region_and_arena},
]}


def camera_step(ctx):
    """Integrate stick-driven camera rotation with the game's elapsed frame time.

    The orbit controller curves each stick axis, then multiplies both angles by
    its configured common gain. That gain was applied once per update at the
    original 30 fps. Scale the loaded gain, keeping the input curve, saved
    sensitivities and parameter table unchanged. The task's own timing routine
    clamps elapsed seconds to [1/fps, 2/fps], with fps = 60/(interval or 2).
    """
    other = ctx.others
    if any(other.get(name) is None for name in ('interval setter', 'elapsed seconds', 'clamped task step')):
        return
    # The setter interleaves two ADRPs with their two loads. Its first pair
    # addresses the GOT slot pointing to the live interval, not a fixed global.
    interval = ctx.address(other['interval setter'], other['interval setter'] + 8)
    elapsed = ctx.address(other['elapsed seconds'])
    assert interval % 8 == elapsed % 8 == 0
    f = ctx.found
    site = ctx.base + f['site_delta']
    ctx.site(site, f['gain_orig'])
    start = ctx.here()
    ctx.emit(int.from_bytes(bytes.fromhex(f['gain_orig']), 'little'))  # ldr s8,[x21,#0xb4]: common angular gain
    ctx.emit(ADRP(8, ctx.here(), interval))
    ctx.emit(LDRX(8, 8, (interval & 0xfff) // 8))  # GOT -> interval pointer
    for word in (
        0xb9400108,  # ldr w8,[x8]
        0x7100011f,  # cmp w8,#0
        0x52800049,  # mov w9,#2
        0x1a880128,  # csel w8,w9,w8,eq
        0x52800789,  # mov w9,#60
        0x1ac80d28,  # sdiv w8,w9,w8: fps
        0x1e220101,  # scvtf s1,w8
        0x1e2e1002,  # fmov s2,#1
        0x1e211841,  # fdiv s1,s2,s1: nominal seconds
    ):
        ctx.emit(word)
    ctx.emit(ADRP(8, ctx.here(), elapsed))
    ctx.emit(LDRX(8, 8, (elapsed & 0xfff) // 8))  # frame object pointer
    for word in (
        0x1e204022,  # fmov s2,s1: absent frame object clamps to nominal
        0xb4000048,  # cbz x8,+8
        f['elapsed_ldr_s2'],  # ldr s2,[x8,#elapsed_off]: elapsed seconds
        0x1e212825,  # fadd s5,s1,s1: upper bound
        0x1e252040,  # fcmp s2,s5
        0x1e22cca5,  # fcsel s5,s5,s2,gt
        0x1e212040,  # fcmp s2,s1
        0x1e254c22,  # fcsel s2,s1,s5,mi
        0x1e27d001,  # fmov s1,#30
        0x1e210842,  # fmul s2,s2,s1: 30 Hz frame ratio
        0x1e220908,  # fmul s8,s8,s2: integrate angular speed
    ):
        ctx.emit(word)
    ctx.emit(B(ctx.here(), site + 4))
    # x8/x9 and s1/s2/s5 are overwritten before use after this site in both
    # reviewed bodies; the next FCMP replaces flags before a conditional use.
    ctx.put(site, [B(site, start)], 'camera angular integration: use the game\'s clamped elapsed frame time')
    ctx.fps_ready = True


# Both complete orbit functions have the same code and site; the four remaining
# fingerprint differences are delayed GOT/SIMD-table address loads. Their callees
# and the timing assumptions below were independently checked in base 1.0.0 and
# update 1.0.1. The base remains static evidence, not a supported profile build.
MATCH_STUBS = {'main': [
    {'name': 'camera angular integration uses elapsed time',
     'anchor': 'clamped task step + elapsed getter + interval setter + orbit gain',
     'locate': _locate_camera_step,
     'others': ('interval setter', 'elapsed seconds', 'clamped task step'),
     'stub': camera_step,
     'fps_required': True,
     'reviewed': [{'site_delta': 0x1ec, 'gain_orig': 'a8b640bd', 'elapsed_ldr_s2': 0xbd626d02}]},
]}

BINDING = [
    {'what': 'malloc region 60 GB → 4 GB and its first arena', 'now': 'game', 'goal': 'game', 'purpose': 'address space',
     'why': "Monolith's allocator calls nn::os directly; its sizes span two functions matched atomically. The 512 MB first arena is sized for this game; an engine rule needs shared-layout proof and dynamic sizing",
     'checked': 'structural locator verified against 1.0.0 main and 1.0.1 CUTS'},
    {'what': 'camera angular integration uses elapsed time', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the game's orbit camera integrates configured angular speed once per update; multiply the loaded gain by its own 30 Hz elapsed-time ratio. Engine input is amplitude state and must not be scaled",
     'checked': 'structural locator verified against 1.0.0 main (orbit gain, interval setter GOT, elapsed seconds getter, clamped task step)'},
]
