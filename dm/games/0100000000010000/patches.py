# Super Mario Odyssey, the main shared by 1.3.0 and 1.4.1. Offsets are relative to NSO text.
from nso_asm import ADRP, B, CBNZW, LDP_POST, STP_PRE


def _ldr_w(dst, src, off):
    return 0xb9400000 | ((off // 4) << 10) | (src << 5) | dst


def _mov_w(dst, value):
    return 0x52800000 | (value << 5) | dst


def _cbz_w(reg, pc, target):
    return CBNZW(reg, pc, target) ^ 0x01000000


# Each tuple names a position-independent instruction and its wide replacement. The destination is
# also safe as the state pointer: the original instruction overwrites it without reading it.
_width_sites = (
    (0x4bf2a4, '09c880d2', 9, 2100, 'NVN swapchain: backing texture width at 900p'),
    (0x4bf34c, '04c88052', 4, 2100, 'render framework: 900p backing framebuffer width'),
    (0x4bf354, '06a08052', 6, 1680, 'render framework: 720p backing framebuffer width'),
    (0x4e27bc, '03c88052', 3, 2100, 'NVN present crop: docked width'),
    (0x4e27d8, '03a08052', 3, 1680, 'NVN present crop: handheld width'),
    (0x74f1f0, '00a08052', 0, 1680, 'main logical framebuffer: perspective aspect follows width/height'),
    (0x74f198, '00a08052', 0, 1680, 'screen layout viewport and projection: width at unchanged layout scale'),
)

def _replace_width(ctx, site, orig, reg, width, why):
    entry = ctx.here()
    ctx.emit(ADRP(reg, entry, ctx.state))
    ctx.emit(_ldr_w(reg, reg, 0xa0))
    ctx.emit(_cbz_w(reg, ctx.here(), entry + 20))
    ctx.emit(_mov_w(reg, width))
    ctx.emit(B(ctx.here(), site + 4))
    ctx.emit(int.from_bytes(bytes.fromhex(orig), 'little'))
    ctx.emit(B(ctx.here(), site + 4))
    ctx.put(site, [B(site, entry)], why)


def _guarded(ctx, site, orig, wide, why, *, original_first=False):
    """Preserve x16/x17 and the condition flags at an interior site."""
    entry = ctx.here()
    original = int.from_bytes(bytes.fromhex(orig), 'little')
    if original_first:
        ctx.emit(original)
    ctx.emit(STP_PRE(16, 17, 31, -16))
    ctx.emit(ADRP(16, ctx.here(), ctx.state))
    ctx.emit(_ldr_w(17, 16, 0xa0))
    ctx.emit(_cbz_w(17, ctx.here(), ctx.here() + 4 * (1 + len(wide) + (0 if original_first else 2))))
    for word in wide:
        ctx.emit(word)
    if not original_first:
        ctx.emit(LDP_POST(16, 17, 31, 16))
        ctx.emit(B(ctx.here(), site + 4))
        ctx.emit(original)
    ctx.emit(LDP_POST(16, 17, 31, 16))
    ctx.emit(B(ctx.here(), site + 4))
    ctx.put(site, [B(site, entry)], why)


def _scale_width(dst, src, *, tile_units=False):
    # Build 21*src using shifted adds. Texture-pool descriptors encode width in units of 8;
    # round those allocations up so the true 2100-pixel viewport fits a 2104-pixel allocation.
    yield 0x0b000000 | (src << 16) | (2 << 10) | (src << 5) | 17  # add w17, wSrc, wSrc, lsl #2
    yield 0x0b000000 | (17 << 16) | (2 << 10) | (src << 5) | 17   # add w17, wSrc, w17, lsl #2
    yield 0x11000231 | ((15 if tile_units else 8) << 10)            # add w17, w17, #15 (ceil) or #8 (nearest)
    yield 0x53047e20 | dst                                         # lsr wDst, w17, #4
    if tile_units:
        yield 0x531d7000 | (dst << 5) | dst                        # lsl wDst, wDst, #3


# Picture panes authored at the full 1280-unit width, not their parents or UI artwork. PicWipeT/B
# animate height, and the menu's capture is drawn behind the independently sized controls.
_cover_panes = (b'PicFade', b'PicBG00', b'PicBG01', b'PicBG', b'PicCaptureUse', b'PicWipeT', b'PicWipeB')


def _covers(ctx, site, orig):
    entry = ctx.here()

    def load_literal(target):
        ctx.emit(0x58000011 | (((target - ctx.here()) // 4) << 5))  # ldr x17, =pane name

    def compare(n):
        ctx.emit(0xca110211)                                        # eor x17, x16, x17
        # Include the terminator but ignore anything after it. SetName writes one NUL.
        ctx.emit(0xd3400231 | ((8 * n - 1) << 10))                  # ubfx x17, x17, #0, #(8*n)

    ctx.emit(int.from_bytes(bytes.fromhex(orig), 'little'))          # ldr w8, [x25]: authored pane width
    ctx.emit(STP_PRE(16, 17, 31, -16))
    ctx.emit(ADRP(16, ctx.here(), ctx.state))
    ctx.emit(_ldr_w(17, 16, 0xa0))
    # eor/cbz rather than changing NZCV at the interior site.
    matched = ctx.here() + 24 + 4 * sum(4 if len(name) < 8 else 9 for name in _cover_panes)
    done = matched + 8
    consts = done + 8
    ctx.emit(_cbz_w(17, ctx.here(), done))
    ctx.emit(0x52a89411)                                            # mov w17, #0x44a00000 (1280.0f)
    ctx.emit(0x4a080231)                                            # eor w17, w17, w8
    ctx.emit(CBNZW(17, ctx.here(), done))
    ctx.emit(0xf9405e70)                                            # ldr x16, [x19, #0xb8]
    for i, name in enumerate(_cover_panes):
        target = consts + 16 * i
        load_literal(target)
        if len(name) < 8:
            compare(len(name) + 1)
            ctx.emit(_cbz_w(17, ctx.here(), matched) | 0x80000000)
        else:
            ctx.emit(0xca110211)                                    # exact eight-byte prefix
            ctx.emit(CBNZW(17, ctx.here(), ctx.here() + 28) | 0x80000000)
            ctx.emit(0xf9406270)                                    # ldr x16, [x19, #0xc0]
            load_literal(target + 8)
            compare(len(name) - 7)
            ctx.emit(CBNZW(17, ctx.here(), done) | 0x80000000)
            ctx.emit(B(ctx.here(), matched))
    ctx.emit(B(ctx.here(), done))
    assert ctx.here() == matched
    ctx.emit(ADRP(16, ctx.here(), ctx.state))
    ctx.emit(_ldr_w(8, 16, 0xac))                                   # wide layout width (float)
    ctx.emit(LDP_POST(16, 17, 31, 16))
    ctx.emit(B(ctx.here(), site + 4))
    for name in _cover_panes:
        data = name.ljust(16, b'\0')
        for off in range(0, 16, 4):
            ctx.emit(int.from_bytes(data[off:off + 4], 'little'))
    ctx.put(site, [B(site, entry)], 'UI2D: extend full-screen fades, wipes, and menu shade/capture panes')


def screen_wide(ctx):
    # Validate all sites before writing any of them: output, projection, allocation and 2D must agree.
    limit = 0x5efc24, '090040b9'
    tiles = ((0x789d74, '1a711d53', 26, 8), (0x78a6c8, '29711d53', 9, 9))
    cover = 0x908bcc, '280340b9'
    for site, orig, *_ in (*_width_sites, limit, *tiles, cover):
        ctx.site(site, orig)
    for site, orig, reg, wide, why in _width_sites:
        _replace_width(ctx, site, orig, reg, wide, why)

    # Clamp against the 21:9 width at the same height; retain the original clamp and its per-scene
    # and dynamic-resolution decisions. x0's configured maximum width is read by the original ldr.
    _guarded(ctx, *limit, tuple(_scale_width(9, 9)), 'scene resolution: widen the configured width limit', original_first=True)
    for site, orig, dst, src in tiles:
        _guarded(ctx, site, orig, tuple(_scale_width(dst, src, tile_units=True)),
                 'screen effect buffer: keep allocation and reported tiled width in sync')
    _covers(ctx, *cover)
    ctx.capabilities.update(('SCREEN_ASPECT_WIDE', 'SCREEN_ASPECT_WIDE_ONLY'))


# Request the writable settings page; there is deliberately no timing hook.
FRAME_STEP = {'b424be150a8e7d78701cbe7a439d9ebf': screen_wide}

BINDING = [
    {'what': 'native 21:9 swapchain, views and layout covers (DM_SCREEN_ASPECT)', 'now': 'build', 'goal': 'game', 'purpose': 'rendering',
     'why': 'The NVN crop, dynamic scene targets, projection and layout canvas must agree on the wider frame.',
     'blocked': 'Only the shared 1.3.0/1.4.1 main has been reviewed; the hooks depend on its register and pane layouts.'},
]
