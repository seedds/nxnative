# Animal Crossing: New Horizons (01006F8002326000): the rewriter's patches of this game's own builds. dm/tools/patch_nso.py loads every profile's patches.py and applies those of a module's NSO build
# ID (MATCH_FRAME_STEP as described there, "Registered patches"). The game has no frame step stubs: MATCH_FRAME_STEP only gives its main the state page that the screen shape stubs read
# (DM_SCREEN_ASPECT, as for Breath of the Wild); with DM_SCREEN_ASPECT unset the page stays zero and every stub runs the original instructions.
from collections import Counter
import struct

from nso_asm import ADRP, B
from nso_match import MatchError, _signed

# Screen shape (DM_SCREEN_ASPECT, loader.c): a screen taller than 16:9 keeps the picture's width (1920) and takes the height of the screen's ratio (state +0x48, 1344 at 1.43), the
# layout space 1280 x 2/3 of it (+0x4c, 896; +0x50 the same as a float). Each stub is one bit of the conversion site mask (+0x54, DM_SCREEN_ASPECT_SITES, all on by default); a height of 0 (16:9) leaves the original value. x16 / x17 are free at every site.
_size_specs = (
    ('ui_base_a', [
        0xb9405611,   # ldr w17, [x16, #0x54]   sites
        0x360000d1,   # tbz w17, #0, orig
        0xb9404a11,   # ldr w17, [x16, #0x48]   the output's height (0 = 16:9)
        0x34000091,   # cbz w17, orig
        0x1b117d28,   # mul w8, w9, w17         height = width x the output's height / 1920 (each mode of the table: 960 → 672, 1280 → 896, 1920 → 1344)
        0x5280f011,   # mov w17, #1920
        0x1ad10908,   # udiv w8, w8, w17
        0x290c2029,   # orig: stp w9, w8, [x1, #0x60]
    ], 'graphics create arg +0x60: the display size in the screen\'s shape (bit 0)'),
    ('ui_base_b', [
        0xb9405611,   # ldr w17, [x16, #0x54]
        0x36080091,   # tbz w17, #1, orig
        0xb9404e11,   # ldr w17, [x16, #0x4c]   the layout height (0 = 16:9)
        0x34000051,   # cbz w17, orig
        0xb3607e28,   # bfi x8, x17, #32, #32   1280 x the layout height
        0xf9001028,   # orig: str x8, [x1, #0x20]
    ], 'graphics create arg +0x20: 1280 x the layout height (bit 1)'),
    ('ui_w_scale', [
        0xb9405611,   # ldr w17, [x16, #0x54]
        0x361000d1,   # tbz w17, #2, orig
        0xb9404a11,   # ldr w17, [x16, #0x48]
        0x34000091,   # cbz w17, orig
        0x1b117d28,   # mul w8, w9, w17
        0x5280f011,   # mov w17, #1920
        0x1ad10908,   # udiv w8, w8, w17
        0x29002149,   # orig: stp w9, w8, [x10]
    ], 'platform config slot 7: the static display size in the screen\'s shape (bit 2)'),
    ('ui_h_scale', [
        0xb9405611,   # ldr w17, [x16, #0x54]
        0x361800b1,   # tbz w17, #3, orig
        0xb9404e11,   # ldr w17, [x16, #0x4c]
        0x34000071,   # cbz w17, orig
        0xb9405211,   # ldr w17, [x16, #0x50]   the layout height as a float
        0xb3607e29,   # bfi x9, x17, #32, #32   1280.0 x the layout height
        None,         # orig: str x9, [x8, #imm]
    ], 'platform config slot 8: the static layout size 1280.0 x the layout height (bit 3)'),
    ('ui_set_0', [
        0xb9405611,   # ldr w17, [x16, #0x54]
        0x36200091,   # tbz w17, #4, orig
        0xb9404a11,   # ldr w17, [x16, #0x48]
        0x34000051,   # cbz w17, orig
        0xb3607e28,   # bfi x8, x17, #32, #32   1920 x the output's height
        0xf8014028,   # orig: stur x8, [x1, #0x14]
    ], 'platform config slot 3: the arg\'s 1920x1080 in the screen\'s shape (bit 4)'),
)

# The HUD at the taller screen's edges: duo_anchor.c, compiled by clang to position-independent code without data (-O2 -ffreestanding -fno-builtin -fno-stack-protector
# -fno-jump-tables -fno-asynchronous-unwind-tables; the words of its __text, duo_calc at _duo_calc). nn::ui2d::Pane::Calculate (vtable slot 19)
# calls CalculateGlobalMatrix when the pane or a parent changed and returns right before the children's Calculate (vtable +0x98): the stub there
# calls duo_calc(pane, state + 0x80, nn::ui2d::Pane::DrawSelf) while the output's height is set (bit 9 of the sites). x0..x18 and x30 are dead there (the function reloads
# x30 from its frame), d8 is callee-saved
_duo_anchor = 'bd4000211e20202854000041d65f03c0f9400c08b4ffffc852800609aa0803eaf9400d4bb400008baa0b03ea7100052954ffff81bd40554052a88f491e2701221e2220001e2e10001e2f10021e20ac40bd4070022d4a14031e2208641e2288621e2020881e244c44bd4084031e2308a21e2388a51e2020481e224ca5f94014099100800abd4010221e2208021e222080540003cbbd4014261e2608061e2620a05400034bbd4018261e2608061e2620a0540002c8bd407c061e20c0c652a8440b1e2701671e2708071e2720c0540001e5bd408c061e20c0d01e27220054000165eb0a013f54fff941f9400008f9405508eb02011f54fff8c0bd400420bd4080011e2108001400001ceb0a013f540004c1bd4014261e2608061e2620a05400044b52a886891e2701261e260806bd4004271e3010101f0740c61e2620a054000345bd408c061e20c0d052a844091e2701311e3108111e31220054000265f9400009f9405529eb02013f540001e0bd4080001e2008e0bd008000bd4004201e200860bd008400bd400420bd4088011e210800bd008800bd4004201e2008c0bd008c00d65f03c01e222080540000abbd4014231e2308031e2320a054fff2aaf9400009f940552952a8500a1e2701431e230803eb02013f540000811e2320801e2354a854fff1641e2008215280060914000004aa0a03e87100052954000440f9400d0ab400034abd4071042d4a19051e2408a71e2488a41e2020e81e274c84bd4085051e2508c71e2588c51e2020e81e274ca51e222080540000abbd4014261e2608061e2620a054fffd6af9400108f9405508eb02011f54ffedc11e2320801e2354a854fffc8417ffff6a2d460d021e2308631f020c421e2a10031e23204054ffec8cbd407c021e20c04252a879081e2701031e2308031e23204052a870e81e27010252a86cc81e2701031e22ac621e220802bd408c001e20c0031e22206054ffea8b1e2140221e2020081e22cc211e212800bd008c00d65f03c0'
_duo_calc = 0x0


def _bl(frm, to): return 0x94000000 | (((to - frm) >> 2) & 0x3FFFFFF)


def _find_unique_text(module, hex_pat, label):
    pat = bytes.fromhex(hex_pat)
    limit = min(module.text_end, len(module.image)) - len(pat)
    hits = []
    pos = 0
    while pos <= limit:
        idx = module.image.find(pat, pos, module.text_end)
        if idx < 0:
            break
        if idx % 4 == 0:
            hits.append(idx)
        pos = idx + 4
    if len(hits) != 1:
        raise MatchError(f'expected 1 {label} site in .text, found {len(hits)}')
    return hits[0]


def _find_plt(module, sym):
    hits = []
    limit = min(module.text_end, len(module.image)) - 16
    for off in range(0, limit, 4):
        if module._plt_import(off) == sym:
            hits.append(off)
    if len(hits) != 1:
        raise MatchError(f'expected 1 {sym} PLT stub, found {len(hits)}')
    return hits[0]


def _fde_of(module, off, label):
    matches = [s for s, e in module.functions.items() if s <= off < e]
    if len(matches) != 1:
        raise MatchError(f'{label} at {off:#x} has no unique FDE')
    return matches[0]


def _locate_screen_shape(module):
    """Locate SetProjectionMtx and all 14 DM_SCREEN_ASPECT screen-shape sites + PLTs structurally."""
    spm_hit = _find_unique_text(
        module, '280040f9290840f9091000f9080800f9281040f9291840f9092000f9081800f9c0035fd6', 'SetProjectionMtx')
    base = _fde_of(module, spm_hit, 'SetProjectionMtx')
    spm_ret = spm_hit + 0x20

    calc_hit = _find_unique_text(module, '09011c126910492a', 'Pane::Calculate')
    calc_fn = _fde_of(module, calc_hit, 'Pane::Calculate')
    calc_site = calc_hit + 0x20
    if (struct.unpack_from('<I', module.image, calc_site - 4)[0] & 0xfc000000) != 0x94000000:
        raise MatchError('Pane::Calculate call to CalculateGlobalMatrix missing')
    if struct.unpack_from('<I', module.image, calc_site)[0] != 0x39416268:
        raise MatchError('Pane::Calculate ldrb w8, [x19, #0x58] mismatch')

    # nn::ui2d::Pane::DrawSelf sits 2 vtable slots (+16 bytes) after Pane::Calculate and is `ret` (`0xd65f03c0`).
    draw_self_counts = Counter()
    for pos in range(module.text_end, len(module.image) - 24, 8):
        if struct.unpack_from('<Q', module.image, pos)[0] == calc_fn:
            cand = struct.unpack_from('<Q', module.image, pos + 16)[0]
            if 0 <= cand < module.text_end - 4 and struct.unpack_from('<I', module.image, cand)[0] == 0xd65f03c0:
                draw_self_counts[cand] += 1
    if not draw_self_counts:
        raise MatchError('failed to find nn::ui2d::Pane::DrawSelf in Pane vtables')
    top = draw_self_counts.most_common(2)
    if len(top) > 1 and top[0][1] == top[1][1]:
        raise MatchError(f'ambiguous Pane::DrawSelf candidates: {top}')
    draw_self = top[0][0]

    ui_base_hit = _find_unique_text(module, '0887805209f0805229200c2908a080d20910a052085ac0f2', 'graphics create arg')
    ui_base_a = ui_base_hit + 8
    ui_base_b = ui_base_hit + 0x1c
    if struct.unpack_from('<I', module.image, ui_base_a)[0] != 0x290c2029 or struct.unpack_from('<I', module.image, ui_base_b)[0] != 0xf9001028:
        raise MatchError('graphics create arg store mismatch')

    ui_set_0_hit = _find_unique_text(module, '48008052280000b908f080d20887c0f2284001f8', 'platform config slot 3')
    ui_set_0 = ui_set_0_hit + 0x10

    w_scale_hit = _find_unique_text(module, '0987805208f08052', 'platform config slot 7')
    w_fn = _fde_of(module, w_scale_hit, 'platform config slot 7')
    w_end = module.functions[w_fn]
    ui_w_scale = None
    for off in range(w_scale_hit, w_end - 16, 4):
        if struct.unpack_from('<I', module.image, off)[0] == 0x29002149:  # stp w9, w8, [x10]
            bl_w = struct.unpack_from('<I', module.image, off + 12)[0]
            if (bl_w & 0xfc000000) == 0x94000000:
                tgt = off + 12 + _signed(bl_w & 0x3ffffff, 26) * 4
                if module._plt_import(tgt) == '__cxa_guard_release':
                    ui_w_scale = off
                    break
    if ui_w_scale is None:
        raise MatchError('platform config slot 7 stp w9, w8, [x10] before __cxa_guard_release not found')

    h_hits = []
    for h_fn, offs in module.callers('__cxa_guard_release').items():
        h_end = module.functions[h_fn]
        for rel in offs:
            bl_off = h_fn + rel
            if bl_off < h_fn + 24 or bl_off + 4 > h_end:
                continue
            movk_w = struct.unpack_from('<I', module.image, bl_off - 8)[0]
            str_w = struct.unpack_from('<I', module.image, bl_off - 4)[0]
            if movk_w != 0xf2e88689 or (str_w & 0xffc003ff) != 0xf9000109:
                continue
            if any(struct.unpack_from('<I', module.image, p)[0] == 0xd2a89409 for p in range(h_fn, bl_off - 8, 4)):
                h_hits.append((bl_off - 4, str_w))
    if len(h_hits) != 1:
        raise MatchError(f'expected 1 platform config slot 8 site, found {len(h_hits)}')
    ui_h_scale, ui_h_str = h_hits[0]

    res_tab_a = _find_unique_text(module, '0005402d48e582b9', 'resolution table')
    res_tab_b = res_tab_a + 0x2c
    if struct.unpack_from('<I', module.image, res_tab_b)[0] != 0x2d400d02:
        raise MatchError('resolution table second load mismatch')

    drawinfo_w = _find_unique_text(module, '189ea8d2e0030091f890e8f2', 'DrawInfo float height') + 8
    drawinfo_h = _find_unique_text(module, '08f080d20887c0f2ca2213a9', 'DrawInfo int height') + 4

    tanf_plt = _find_plt(module, 'tanf')
    atanf_plt = _find_plt(module, 'atanf')

    field_cam_a = _find_unique_text(module, '80ce42bd01102c1e0808211ea0a200bd', 'field camera fovy')
    field_cam_b = field_cam_a + 0x4c
    tan_bl = struct.unpack_from('<I', module.image, field_cam_a + 0x2c)[0]
    if (tan_bl & 0xfc000000) != 0x94000000 or field_cam_a + 0x2c + _signed(tan_bl & 0x3ffffff, 26) * 4 != tanf_plt:
        raise MatchError('field camera tanf call mismatch')
    if struct.unpack_from('<I', module.image, field_cam_b)[0] != 0xbd42ce80:
        raise MatchError('field camera second fovy load mismatch')

    game_cam = _find_unique_text(module, 'a8469f52c891a77277fe40f90101271ee0f240bd0008211e0808291e', 'game camera fovy') + 0x18

    return base, {
        'spm_delta': spm_ret - base,
        'calc_delta': calc_site - base,
        'draw_self_delta': draw_self - base,
        'tanf_delta': tanf_plt - base,
        'atanf_delta': atanf_plt - base,
        'ui_base_a_delta': ui_base_a - base,
        'ui_base_b_delta': ui_base_b - base,
        'ui_w_scale_delta': ui_w_scale - base,
        'ui_h_scale_delta': ui_h_scale - base,
        'ui_h_str': ui_h_str,
        'ui_set_0_delta': ui_set_0 - base,
        'res_tab_a_delta': res_tab_a - base,
        'res_tab_b_delta': res_tab_b - base,
        'drawinfo_w_delta': drawinfo_w - base,
        'drawinfo_h_delta': drawinfo_h - base,
        'field_cam_a_delta': field_cam_a - base,
        'field_cam_b_delta': field_cam_b - base,
        'game_cam_delta': game_cam - base,
    }


def screen_shape(ctx):
    here, emit, site, put, STATE = ctx.here, ctx.emit, ctx.site, ctx.put, ctx.state
    base, f = ctx.base, ctx.found
    pane_draw_self = base + f['draw_self_delta']
    tanf_plt = base + f['tanf_delta']
    atanf_plt = base + f['atanf_delta']

    for key, words, why in _size_specs:
        at = base + f[f'{key}_delta']
        orig = f['ui_h_str'] if words[-1] is None else words[-1]
        seq = words[:-1] + [orig]
        site(at, struct.pack('<I', orig).hex())
        start = here(); emit(ADRP(16, here(), STATE))
        for w in seq: emit(w)
        emit(B(here(), at + 4))
        put(at, [B(at, start)], why)

    # Resolution table loads: scale entry height to screen ratio (bit 7).
    for delta, orig, cvt, back in (
        (f['res_tab_a_delta'], 0x2d400500, 0x1e380010, 0x1e220201),    # ldp s0, s1, [x8]; fcvtzs w16, s0; scvtf s1, w16
        (f['res_tab_b_delta'], 0x2d400d02, 0x1e380050, 0x1e220203),    # ldp s2, s3, [x8]; fcvtzs w16, s2; scvtf s3, w16
    ):
        at = base + delta
        site(at, struct.pack('<I', orig).hex())
        start = here(); emit(orig)   # the original load
        emit(ADRP(16, here(), STATE))
        for w in (0xb9405611,   # ldr w17, [x16, #0x54]   sites
                  0x36380111,   # tbz w17, #7, back (+8)
                  0xb9404a11,   # ldr w17, [x16, #0x48]   the output's height (0 = 16:9)
                  0x340000d1,   # cbz w17, back (+6)
                  cvt,          # fcvtzs w16, <width>
                  0x1b117e10,   # mul w16, w16, w17
                  0x5280f011,   # mov w17, #1920
                  0x1ad10a10,   # udiv w16, w16, w17
                  back):        # scvtf <height>, w16
            emit(w)
        emit(B(here(), at + 4))
        put(at, [B(at, start)], 'resolution table entry of the frame (crop, render scale): the height of the screen\'s shape (bit 7)')

    # Layouts' DrawInfo: framebuffer size at +0x108 and +0x138 (bit 8).
    for delta, orig, words in (
        (f['drawinfo_w_delta'], 0xf2e890f8, (0x1e230230, 0x1e260211, 0xb3607e38)),
        (f['drawinfo_h_delta'], 0xf2c08708, (0xb3607e28,)),
    ):
        at = base + delta
        site(at, struct.pack('<I', orig).hex())
        start = here(); emit(orig)
        emit(ADRP(16, here(), STATE))
        n = 3 + len(words)   # from the tbz to the branch back (the cbz: n - 2)
        emit(0xb9405611)                                          # ldr w17, [x16, #0x54]   sites
        emit(0x36400011 | (n << 5))                               # tbz w17, #8, back
        emit(0xb9404a11)                                          # ldr w17, [x16, #0x48]   the output's height (0 = 16:9)
        emit(0x34000011 | ((n - 2) << 5))                         # cbz w17, back
        for w in words: emit(w)
        emit(B(here(), at + 4))
        put(at, [B(at, start)], 'layouts\' DrawInfo: the framebuffer\'s size in the screen\'s shape (bit 8)')

    # Field camera vertical angle widened to preserve 16:9 horizontal FOV (bit 5).
    for delta in (f['field_cam_a_delta'], f['field_cam_b_delta']):
        at = base + delta
        site(at, '80ce42bd')
        start = here(); emit(0xbd42ce80)   # orig: ldr s0, [x20, #0x2cc]
        emit(ADRP(16, here(), STATE))
        emit(0xb9405611)   # ldr w17, [x16, #0x54]   sites
        emit(0x362801b1)   # tbz w17, #5, back (+13)
        emit(0xb9404a11)   # ldr w17, [x16, #0x48]   the output's height (0 = 16:9)
        emit(0x34000171)   # cbz w17, back (+11)
        emit(0xf81f0fe0)   # str x0, [sp, #-16]!
        emit(0x1e2c1001)   # fmov s1, #0.5
        emit(0x1e210800)   # fmul s0, s0, s1
        emit(_bl(here(), tanf_plt))
        emit(ADRP(16, here(), STATE))
        emit(0xbd405e01)   # ldr s1, [x16, #0x5c]   k
        emit(0x1e210800)   # fmul s0, s0, s1
        emit(_bl(here(), atanf_plt))
        emit(0x1e202800)   # fadd s0, s0, s0        the widened angle
        emit(0xf84107e0)   # ldr x0, [sp], #16
        emit(B(here(), at + 4))
        put(at, [B(at, start)], 'field camera: its vertical angle widened so the taller screen keeps 16:9\'s sides (bit 5)')

    code = here()
    for i in range(0, len(_duo_anchor), 8): emit(int(_duo_anchor[i:i + 8], 16))
    calc_at = base + f['calc_delta']
    site(calc_at, '68624139')
    start = here(); emit(ADRP(16, here(), STATE))
    emit(0xb9405611)   # ldr w17, [x16, #0x54]   sites
    emit(0x36480111)   # tbz w17, #9, orig (+8)
    emit(0xb9404a11)   # ldr w17, [x16, #0x48]   the output's height (0 = 16:9)
    emit(0x340000d1)   # cbz w17, orig (+6)
    emit(0xaa1303e0)   # mov x0, x19             the pane
    emit(0x91020201)   # add x1, x16, #0x80      the parameters
    emit(ADRP(2, here(), pane_draw_self)); emit(0x91000042 | ((pane_draw_self & 0xFFF) << 10))   # add x2, x2, #lo12: nn::ui2d::Pane::DrawSelf
    emit(_bl(here(), code + _duo_calc))
    emit(0x39416268)   # orig: ldrb w8, [x19, #0x58]
    emit(B(here(), calc_at + 4))
    put(calc_at, [B(calc_at, start)], 'nn::ui2d::Pane::Calculate after the global matrix: duo_calc (the HUD at the taller screen\'s edges, full-screen backgrounds stretched)')

    game_cam_at = base + f['game_cam_delta']
    site(game_cam_at, '0808291e')
    start = here(); emit(ADRP(16, here(), STATE))
    emit(0xb9404a11)   # ldr w17, [x16, #0x48]   the output's height (0 = 16:9)
    emit(0x34000171)   # cbz w17, orig (+11)
    emit(0xb9405611)   # ldr w17, [x16, #0x54]   sites
    emit(0x36280131)   # tbz w17, #5, orig (+9)
    emit(0x1e2c1002)   # fmov s2, #0.5
    emit(0x1e220800)   # fmul s0, s0, s2
    emit(_bl(here(), tanf_plt))
    emit(ADRP(16, here(), STATE))
    emit(0xbd405e01)   # ldr s1, [x16, #0x5c]   k
    emit(0x1e210800)   # fmul s0, s0, s1
    emit(_bl(here(), atanf_plt))
    emit(0x1e202800)   # fadd s0, s0, s0        the widened angle
    emit(0x1e290808)   # orig: fmul s8, s0, s9
    emit(B(here(), game_cam_at + 4))
    put(game_cam_at, [B(game_cam_at, start)], 'game camera: the vertical angle widened so the taller screen keeps 16:9\'s sides (bit 5)')

    spm_at = base + f['spm_delta']
    site(spm_at, 'c0035fd6')
    start = here(); emit(ADRP(16, here(), STATE))
    emit(0xb9404a11)   # ldr w17, [x16, #0x48]   the output's height (0 = 16:9)
    emit(0x34000511)   # cbz w17, ret (+41)
    emit(0xb9405611)   # ldr w17, [x16, #0x54]
    emit(0x363004d1)   # tbz w17, #6, ret (+39)
    emit(0xbd401001)   # ldr s1, [x0, #0x10]
    emit(0x1e20c021)   # fabs s1, s1
    emit(0xbd402402)   # ldr s2, [x0, #0x24]
    emit(0x1e20c042)   # fabs s2, s2
    emit(0x5291c731)   # mov w17, #0x8e39
    emit(0x72a7fc71)   # movk w17, #0x3fe3, lsl #16
    emit(0x1e270223)   # fmov s3, w17
    emit(0x1e230823)   # fmul s3, s1, s3
    emit(0x7ea3d443)   # fabd s3, s2, s3
    emit(0x529999b1)   # mov w17, #0xcccd
    emit(0x72a7a991)   # movk w17, #0x3d4c, lsl #16
    emit(0x1e270224)   # fmov s4, w17
    emit(0x1e240824)   # fmul s4, s1, s4
    emit(0x1e242060)   # fcmp s3, s4
    emit(0x540002ec)   # b.gt ret (+23)   not 16:9: as it is
    emit(0xbd408600)   # ldr s0, [x16, #0x84]
    for i in (1, 4, 5, 6, 7, 9, 13):
        o = (0x10 + 4 * i) // 4
        emit(0xbd400001 | (o << 10))   # ldr s1, [x0, #0x10 + 4 i]
        emit(0x1e201821)               # fdiv s1, s1, s0
        emit(0xbd000001 | (o << 10))   # str s1, [x0, #0x10 + 4 i]
    emit(0xd65f03c0)   # ret
    put(spm_at, [B(spm_at, start)], 'nn::ui2d::DrawInfo::SetProjectionMtx: the y row divided by the vertical stretch, layouts in their own shape (bit 6)')
    ctx.capabilities.add('SCREEN_ASPECT')


MATCH_FRAME_STEP = {
    'main': [
        {
            'name': "screen shape: the sizes, the view, the layouts' projection and their edge widgets (DM_SCREEN_ASPECT)",
            'locate': _locate_screen_shape,
            'anchor': 'nn::ui2d::DrawInfo::SetProjectionMtx, Pane::Calculate/DrawSelf, resolution table, cameras, and UI size sites',
            'stub': screen_shape,
            'reviewed': [{
                'spm_delta': 0x265140 - 0x265100,
                'calc_delta': 0x27d570 - 0x265100,
                'draw_self_delta': 0x27e2c8 - 0x265100,
                'tanf_delta': 0x3f03330 - 0x265100,
                'atanf_delta': 0x3f03360 - 0x265100,
                'ui_base_a_delta': 0x5c9b80 - 0x265100,
                'ui_base_b_delta': 0x5c9b94 - 0x265100,
                'ui_w_scale_delta': 0x5cdd74 - 0x265100,
                'ui_h_scale_delta': 0x5cddd4 - 0x265100,
                'ui_h_str': 0xf9029d09,
                'ui_set_0_delta': 0x5cdcc8 - 0x265100,
                'res_tab_a_delta': 0x1527f00 - 0x265100,
                'res_tab_b_delta': 0x1527f2c - 0x265100,
                'drawinfo_w_delta': 0x31cee60 - 0x265100,
                'drawinfo_h_delta': 0x31cee9c - 0x265100,
                'field_cam_a_delta': 0x7a895c - 0x265100,
                'field_cam_b_delta': 0x7a89a8 - 0x265100,
                'game_cam_delta': 0x386a7a0 - 0x265100,
            }],
        },
    ],
}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open
BINDING = [
    {'what': "screen shape: the sizes, the view, the layouts' projection and their edge widgets (DM_SCREEN_ASPECT)", 'now': 'game', 'goal': 'game', 'purpose': 'rendering',
     'why': 'located structurally across SetProjectionMtx, Pane::Calculate/DrawSelf, UI size tables, DrawInfo, and cameras',
     'checked': 'exact stub parity verified on 3.0.3 (ff1d1c05670db602); 1.0.0 (7fc1baff976aeca4) predates the Switch 2 / 3.0 display table layout'},
]
