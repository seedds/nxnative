# Unravel TWO (0100E5D00CC0C000): the rewriter's patches of this game's own builds. dm/tools/patch_nso.py loads every profile's patches.py;
# MATCH_FRAME_STEP as described there ("Registered patches"). Patches of Nintendo SDK module builds are in dm/tools/sdk_patches.py
from nso_asm import ADRP, B
from nso_match import Function, MatchError

# 3D scene GBuffer render scale (DM_RENDER_SCALE, 0.5 to 2.0; 1.0 = stock 1440x900 docked / 1066x600 handheld).
# PhyreEngine selects the 3D scene GBuffer dimensions in one function by comparing the display height against 1080 (#0x438):
#   cmp  x<h>, #0x438
#   mov  wA,   #0x258   (600, handheld height)
#   mov  wB,   #0x384   (900, docked height)
#   ...
#   csel x<h>, xB, xA, eq
#   mov  wC,   #0x42a   (1066, handheld width)
#   mov  wD,   #0x5a0   (1440, docked width)
#   csel x<w>, xD, xC, eq
# The first stub hooks the width csel, executes it to obtain the game's original (w, h), and multiplies both by the host's
# render scale at state +0x10 (rounded to a multiple of 4); 1.0 or unset keeps the game's exact values.
# When scaling above 1.0, the game's 192 MiB NVN compressible render-target pool (mov wR, #0xc000000; mov w0, #0xc000000;
# mov w1, #0x1000) is enlarged to 384 MiB by the second stub; scale <= 1.0 keeps the original 192 MiB allocation.


def _is_csel_eq_x(w):
    return (w & 0xffe0fc00) == 0x9a800000


def _is_gbuf_select(words, i):
    """Match PhyreEngine's docked (1440x900) / handheld (1066x600) GBuffer selection sequence at words[i]."""
    if i + 8 >= len(words):
        return None
    if (words[i] & 0xfffffc1f) != 0xf110e01f:   # cmp xN, #0x438 (1080)
        return None
    win = [w & 0xffffffe0 for w in words[i + 1:i + 9]]
    if not (0x52804b00 in win and 0x52807080 in win and 0x52808540 in win and 0x5280b400 in win):
        return None
    csels = [j for j in range(i + 1, i + 9) if _is_csel_eq_x(words[j])]
    if len(csels) != 2:
        return None
    h_idx, w_idx = csels
    h_reg = words[h_idx] & 31
    w_reg = words[w_idx] & 31
    if h_reg == w_reg or h_reg in (16, 17, 31) or w_reg in (16, 17, 31):
        return None
    return w_idx, words[w_idx], w_reg, h_reg


def _is_rt_pool(words, i):
    """Match the 192 MiB NVN RT pool allocation: mov wR, #0xc000000; mov w0, #0xc000000; mov w1, #0x1000."""
    if i + 2 >= len(words):
        return None
    w0, w1, w2 = words[i], words[i + 1], words[i + 2]
    if (w0 & 0xffffffe0) != 0x320607e0 or w1 != 0x320607e0 or w2 != 0x321403e1:
        return None
    r = w0 & 31
    if r in (0, 1, 16, 17, 31):
        return None
    return r, w0, w1


def _enclosing_fn(module, addr):
    for fn_start, fn_end in module.functions.items():
        if fn_start <= addr < fn_end:
            return Function(module, fn_start, fn_end)
    raise MatchError(f'no enclosing function for {addr:#x}')


def locate_render_scale(module):
    """Structurally locate both the 3D GBuffer size selector and the 192 MiB NVN RT pool allocation."""
    words = module.text
    gbuf_hits = [(4 * i, m) for i in range(len(words)) if (m := _is_gbuf_select(words, i)) is not None]
    if len(gbuf_hits) != 1:
        raise MatchError(f'{len(gbuf_hits)} 1440x900/1066x600 GBuffer selectors in main (need one)')
    (_, (w_idx, gbuf_word, w_reg, h_reg)), = gbuf_hits
    gbuf_site = 4 * w_idx

    pool_hits = [(4 * i, m) for i in range(len(words)) if (m := _is_rt_pool(words, i)) is not None]
    if len(pool_hits) != 1:
        raise MatchError(f'{len(pool_hits)} 192 MiB NVN RT pool allocations in main (need one)')
    (pool_site, (pool_reg, pool_w0, pool_w1)), = pool_hits

    gbuf_fn = _enclosing_fn(module, gbuf_site)
    pool_fn = _enclosing_fn(module, pool_site)
    for label, fn, site, span in (('GBuffer selector', gbuf_fn, gbuf_site, 4), ('RT pool alloc', pool_fn, pool_site, 8)):
        used = fn.uses({'x16', 'x17', 'v16', 'v17', 'v18'})
        if used:
            raise MatchError(f'{label} at {fn.start:#x} uses {", ".join(sorted(used))}, which the stub writes')
        bt = fn.branch_targets()
        for off in range(0, span, 4):
            if site + off in bt:
                raise MatchError(f'a branch lands inside {label} site at {site + off:#x}')

    return gbuf_fn.start, {
        'gbuf_off': gbuf_site - gbuf_fn.start,
        'gbuf_word': gbuf_word,
        'w_reg': w_reg,
        'h_reg': h_reg,
        'pool_off': pool_site - gbuf_fn.start,
        'pool_reg': pool_reg,
        'pool_w0': pool_w0,
        'pool_w1': pool_w1,
    }


def gbuf_scale_words(gbuf_word, state_adrp, w_reg, h_reg):
    """20-word body scaling (w_reg, h_reg) by state+0x10 (rounded to a multiple of 4); 1.0 or <=0 keeps original."""
    return (
        gbuf_word,                       # csel x<w_reg>, ... (consumes NZCV from cmp x<h>, #0x438)
        state_adrp,                      # adrp x16, state (or mov x16, x1 in unit tests)
        0xbd401210,                      # ldr s16, [x16, #0x10]
        0x1e2e1011,                      # fmov s17, #1.0
        0x1e312200,                      # fcmp s16, s17
        0x540001e0,                      # b.eq done (+15 -> after body)
        0x1e202208,                      # fcmp s16, #0.0
        0x540001ad,                      # b.le done (+13 -> after body)
        0x1e230011 | (w_reg << 5),       # ucvtf s17, w<w_reg>
        0x1e300a31,                      # fmul s17, s17, s16
        0x1e200231,                      # fcvtns w17, s17
        0x11000a31,                      # add w17, w17, #2
        0x121e7631,                      # and w17, w17, #0xfffffffc
        0x2a1103e0 | w_reg,              # mov w<w_reg>, w17
        0x1e230011 | (h_reg << 5),       # ucvtf s17, w<h_reg>
        0x1e300a31,                      # fmul s17, s17, s16
        0x1e200231,                      # fcvtns w17, s17
        0x11000a31,                      # add w17, w17, #2
        0x121e7631,                      # and w17, w17, #0xfffffffc
        0x2a1103e0 | h_reg,              # mov w<h_reg>, w17
    )


def rt_pool_words(state_adrp, pool_reg, pool_w0, pool_w1, ret_scaled, ret_stock):
    """11-word stub: keep 192 MiB RT pool when render scale <= 1.0 (or unset), enlarge to 384 MiB when > 1.0."""
    return (
        state_adrp,                      # adrp x16, state (or mov x16, x1 in unit tests)
        0xbd401210,                      # ldr s16, [x16, #0x10]
        0x1e2e1011,                      # fmov s17, #1.0
        0x1e312200,                      # fcmp s16, s17
        0x5400008d,                      # b.le stock (+4 -> word 8)
        0x52a30000 | pool_reg,           # movz w<pool_reg>, #0x1800, lsl #16 (384 MiB)
        0x52a30000,                      # movz w0, #0x1800, lsl #16          (384 MiB)
        ret_scaled,                      # b pool_site + 8 (or ret in unit tests)
        pool_w0,                         # stock: mov w<pool_reg>, #0xc000000 (192 MiB)
        pool_w1,                         #        mov w0, #0xc000000          (192 MiB)
        ret_stock,                       # b pool_site + 8 (or ret in unit tests)
    )


def render_scale(ctx):
    here, emit, fs_site, fs_put = ctx.here, ctx.emit, ctx.site, ctx.put
    f = ctx.found
    gbuf_site = ctx.base + f['gbuf_off']
    fs_site(gbuf_site, f['gbuf_word'].to_bytes(4, 'little').hex())
    start = here()
    for w in gbuf_scale_words(f['gbuf_word'], ADRP(16, start + 4, ctx.state), f['w_reg'], f['h_reg']):
        emit(w)
    emit(B(here(), gbuf_site + 4))
    fs_put(gbuf_site, [B(gbuf_site, start)],
           '3D GBuffer size x host render scale (state +0x10; 1.0 = stock 1440x900 docked / 1066x600 handheld)')

    pool_site = ctx.base + f['pool_off']
    fs_site(pool_site, f['pool_w0'].to_bytes(4, 'little').hex() + f['pool_w1'].to_bytes(4, 'little').hex())
    pstart = here()
    for w in rt_pool_words(ADRP(16, pstart, ctx.state), f['pool_reg'], f['pool_w0'], f['pool_w1'],
                           B(pstart + 28, pool_site + 8), B(pstart + 40, pool_site + 8)):
        emit(w)
    fs_put(pool_site, [B(pool_site, pstart)],
           'NVN compressible RT pool: 192 MiB at scale <= 1.0, 384 MiB when DM_RENDER_SCALE > 1.0')
    ctx.render_scale = 2   # 0.5x to 2.0x (720x450 to 2880x1800 docked 3D GBuffer)


MATCH_FRAME_STEP = {'main': [
    {'name': 'render scale',
     'locate': locate_render_scale,
     'anchor': 'unique 1440x900/1066x600 GBuffer selector and 192 MiB NVN RT pool allocation',
     'stub': render_scale,
     'reviewed': [{
         'gbuf_off': 0xb0, 'gbuf_word': 0x9a880136, 'w_reg': 22, 'h_reg': 21,
         'pool_off': 0x3396b0, 'pool_reg': 8, 'pool_w0': 0x320607e8, 'pool_w1': 0x320607e0,
     }]},   # 1.0.1 (v65536)
]}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md)
BINDING = [
    {'what': 'render scale', 'now': 'game', 'goal': 'game', 'purpose': 'rendering',
     'why': "PhyreEngine's 3D GBuffer size table (1440x900 docked / 1066x600 handheld) and 192 MiB NVN RT pool allocation, "
            'located structurally across main.text with no build-ID dependency; default 1.0 keeps stock sizes and pool',
     'checked': '1.0.1 (v65536) main: both sites match uniquely with 0 red lines; ARM64 stub execution verified at 0.0..2.0x in test_unravel_render_scale.py'},
]
