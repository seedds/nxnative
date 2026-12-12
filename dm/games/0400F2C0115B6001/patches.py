# Tears of the Kingdom – Switch 2 Edition 1.4.3. FRAME_STEP supplies the
# existing Picture shape page only. The game owns its clock.
import struct

from nso_asm import ADRP, B, BEQ, BL, CBNZW, CMPR, LDRX, LDP_POST, STP_PRE


def _float(f):
    return struct.unpack('<I', struct.pack('<f', f))[0]


def _constant(reg, value):
    # movz / movk Wd
    return [0x52800000 | (value & 65535) << 5 | reg, 0x72a00000 | value >> 16 << 5 | reg]


def _when_equal(ops):
    return [BEQ(0, 4 * (1 + len(ops))) | 1, *ops]  # b.ne past ops


def _if_shape(ops):
    return [0xb9404a11,  # ldr w17,[x16,#0x48] (zero for stock)
            CBNZW(17, 0, 4 * (1 + len(ops))) ^ 0x01000000, *ops]  # cbz w17, done


def _anchors():
    # nn::ui2d::Pane::CalculateGlobalMtx, before children inherit the result.
    # Never touch local animation data or a cached matrix. Only named groups
    # own an edge. Other panes (including movie surfaces and the controller
    # illustration) keep their authored size. x0 = pane, x16 = state.
    code = [LDRX(8, 0, 0xb0 // 8)]  # inline name, first eight bytes

    def name_is(reg, prefix, action):
        assert len(prefix) == 8
        match = int.from_bytes(prefix.encode('ascii'), 'little')
        ops = [0xd2800009 | (match & 65535) << 5]  # movz x9
        for i in range(1, 4):
            ops.append(0xf2800009 | i << 21 | (match >> (16 * i) & 65535) << 5)  # movk x9
        return [*ops, CMPR(reg, 9), *_when_equal(action)]

    def rule(name, offset, value, action):
        # Require the expected pane dimension or authored position too.
        check = [
            0xb940000a | offset // 4 << 10, *_constant(9, _float(value)),  # ldr w10,[x0,#offset]
            0x6b09015f, *_when_equal([*action, 0xd65f03c0]),                # cmp w10,w9
        ]
        # Several menus reuse the first eight bytes. Match the remaining
        # chunks of the inline name before adjusting an inventory group.
        for i in reversed(range(8, len(name), 8)):
            chunk = name[i:i+8]
            load = [LDRX(10, 0, (0xb0 + i) // 8)]
            if len(chunk) < 7:
                # Include the terminator, ignoring uninitialized bytes after it.
                bits = 8 * (len(chunk) + 1)
                load.append(0xd340014a | (bits - 1) << 10)  # ubfx x10,x10,#0,#bits
            check = [*load, *name_is(10, chunk.ljust(8, '\0'), check)]
        code.extend(name_is(8, name[:8], check))

    # The host's edge shift is in 720 units. This game's layout is 1080.
    def shift(up):
        return [0xbd408200, 0x1e2f1001, 0x1e210800,   # s0 = shift * 1.5
                0xbd408c01, 0x1e202820 if up else 0x1e203820, 0xbd008c00]  # global y +/- s0

    background = [0xbd408600, 0xbd408401, 0x1e200821, 0xbd008401]  # sy *= layout scale
    rule('Pa_HeartGauge_00', 0x8c, 465, shift(True))
    rule('A_Align_', 0x8c, -477, shift(False))
    rule('N_HeartPos_00', 0x54, 30, shift(True))
    # The System submenu header slides from y=540 to 527. Match its fixed
    # height so the edge shift applies throughout the slide in both directions.
    rule('N_Header_00', 0x54, 40, shift(True))
    # Move the action window's placement area with the grid. Moving the
    # parent too would apply the shift twice and cover the tab bar.
    rule('N_Slide_00', 0x54, 60, shift(True))
    rule('N_DisplayArea_00', 0x54, 936, shift(True))
    rule('W_BaseFB_00', 0x54, 984, background)
    rule('W_BaseLine_00', 0x54, 1067, background)
    rule('Pa_HeartGauge_00', 0x8c, 478, shift(True))
    rule('N_Align_01', 0x8c, 492, shift(True))
    rule('N_DisplayPlayerStatus_00', 0x54, 60, shift(True))
    rule('N_Info_00', 0x50, 50, shift(False))
    rule('N_Footer', 0x8c, -540, shift(False))

    def full_width(action):
        # Check the width at pane +0x50 before growing a 1080-high background.
        return [0xb940500a, *_constant(9, _float(1920)), 0x6b09015f, *_when_equal(action)]

    rule('W_SideBG', 0x54, 1080, background)
    for name in ('P_BG_00\0', 'P_BG_01\0', 'P_Grid_0', 'P_Bar_00', 'P_Captur', 'P_ColorC', 'P_SystemBG_00'):
        rule(name, 0x54, 1080, full_width(background))

    # The opening fade is a plain 1920x1080 picture under N_In_00.
    # P_Pict alone is also used for artwork elsewhere.
    fade = name_is(10, 'N_In_00\0', full_width(background))
    rule('P_Pict_0', 0x54, 1080, [
        LDRX(10, 0, 0x18 // 8),  # parent
        0xb400000a | (2 + len(fade)) << 5,  # cbz x10, ret
        LDRX(10, 10, 0xb0 // 8), *fade,
    ])
    return code


def screen_shape(ctx):
    emit, here = ctx.emit, ctx.here

    def hook(site, word, body, why, *, save=False):
        ctx.site(site, struct.pack('<I', word).hex())
        start = here()
        emit(word)
        if save:
            emit(STP_PRE(16, 17, 31, -16))
        emit(ADRP(16, here(), ctx.state))
        for op in _if_shape(body):
            emit(op(here()) if callable(op) else op)
        if save:
            emit(LDP_POST(16, 17, 31, 16))
        emit(B(here(), site + 4))
        ctx.put(site, [B(site, start)], why)

    # Keep the 4K backing store. Change the game's packed active sizes so it
    # allocates the scene targets and chooses the window crop itself.
    def height(reg):
        return [
            0x1b117c11 | reg << 5,           # mul w17, width, w17
            0x5280f010, 0x1ad00a31,          # udiv w17, w17, 1920
            0xb3607e20 | reg,                # bfi pair, x17, #32, #32
        ]

    hook(0xd53b2c, 0xf2c0870b, height(11), '1920-wide scene size', save=True)
    hook(0xd53b3c, 0xf2c0b409, height(9), '2560-wide scene size', save=True)
    # Handheld also clamps the scene to the 1920 entry of the display table.
    # Don't change docked limits or the shared table itself.
    hook(0x610480, 0xf8687928, [
        0x511e0110, CBNZW(16, 0, 8),       # sub w16,w8,#1920; cbnz w16,done
        0xb3607e28,                         # bfi x8,x17,#32,#32
    ], 'handheld display height limit', save=True)

    # x19 holds the untouched camera inputs, x20 the view built from them.
    # Widen exactly once before the game caches fovy and sin/cos/tan(fovy/2)
    # for the frustum. Both stores match the same input aspect. The function
    # already saves LR and s8 and calls sinf at +0x6e0720.
    def perspective(ops):
        return [
            0xbd414262, 0xbd407603,        # s2 = input aspect, s3 = 16:9
            0x1e233842, 0x1e20c042,        # fabs(input - 16:9)
            0xbd406203, 0x1e232040,        # compare with tolerance (+0x60)
            BEQ(0, 4 * (1 + len(ops))) | 2,  # b.hs done
            *ops,
        ]

    def half_angle():
        # atanf(tanf(angle / 2) * (16:9) / aspect), with s0 in and out.
        return [
            lambda pc: BL(pc, 0x2c98810),
            lambda pc: ADRP(16, pc, ctx.state),
            0xbd405e01, 0x1e210800,
            lambda pc: BL(pc, 0x2c98820),
        ]

    hook(0x6e0714, 0x1e210808, perspective([
        0x1e204100,                         # fmov s0, s8 (half angle)
        *half_angle(),
        0x1e204008, 0x1e202800,             # s8 = half angle, s0 = full angle
    ]), 'field camera vertical angle, preserving horizontal framing')
    hook(0x6e0748, 0xbd414260, perspective([0xbd405a00]), 'field camera aspect')

    # Inventory preview: the fixed 30 degree lens is read anew before the
    # original camera setter. The game supplies the model position and shift.
    hook(0x8c96d0, 0xbd4c5100, [
        0xbd405a01, 0xbd00b261,             # aspect = shape
        0x1e2c1001, 0x1e210800,             # halve vertical angle
        *half_angle(),
        0x1e202800, 0xaa1303e0,             # double it, restore x0 for setFovY
    ], 'inventory character preview aspect and vertical angle')

    # The capture source packs the scene into a 1280x720 texture. Keep the
    # original central composition in the fixed 512x288 save slot JPEG, so
    # old and new saves need the same layout. Do not affect album captures.
    # x4 points at the local scale. Replace the shared zero offset (x5)
    # with a local pair in this branch's unused first eight stack bytes.
    caption = [
        0xb942b668, *_constant(9, _float(288)), 0x6b09011f,
        *_when_equal([
            0xbd408601, 0xbd400480, 0x1e210800, 0xbd000480,  # scale.y *= layout scale
            0xbd42b662, 0x1e2e1000, 0x1e213800, 0x1e220800,
            0x1e2c1001, 0x1e210800,                          # 288 * (1 - scale) / 2
            0x910003e5, 0xb90000bf, 0xbd0004a0,              # x5 = {0, offset.y}
        ]),
    ]
    hook(0x7d5cd0, 0xaa1603e2, [
        0xb9446268, 0x53017d08, CBNZW(8, 0, 4 * (1 + len(caption))),  # kind 0 or 1
        *caption,
    ], 'save thumbnail framing')

    # The main orthographic layout has (+1/960, +1/540) on the diagonal.
    # Do not rescale an already adjusted layout or a texture-space projection.
    update_y = [
        0xbd402680, *_constant(9, _float(1 / 540)), 0x1e270121, 0x1e212000,  # fcmp s0,s1
        *_when_equal([0xbd408601, 0x1e211800, 0xbd002680]),  # m[5] /= layout scale
    ]
    hook(0x37b89c, 0xf9006295, [
        0xb9401288, *_constant(9, _float(1 / 960)), 0x6b09011f, *_when_equal(update_y),
    ], 'extend the 1920-wide HUD canvas')
    # The world-to-HUD conversion uses 960 and 540 after dividing by W.
    # Keep x, replace the y multiplier with half the new layout height.
    hook(0x7c1ff4, 0x52a880e8, [
        0x53017e28, 0x1e230103, 0x1e260068,  # lsr w8,w17,#1; ucvtf s3,w8; fmov w8,s3
    ], 'world markers in the taller HUD space')

    # Clipping and projective texture coordinates both read the authored
    # canvas dimensions independently of the orthographic matrix. Matching
    # only the latter cuts off borders and clamps the paused scene at its
    # top and bottom. Keep the layout object itself unchanged.
    def canvas(width_reg, height_reg):
        return [
            STP_PRE(10, 11, 31, -16),
            0x1e26000a | width_reg << 5, *_constant(11, _float(1920)), 0x6b0b015f,
            *_when_equal([
                0x1e26000a | height_reg << 5, *_constant(11, _float(1080)), 0x6b0b015f,
                *_when_equal([0x1e230220 | height_reg]),  # ucvtf sN, w17
            ]),
            LDP_POST(10, 11, 31, 16),
        ]

    hook(0x28615c, 0x2d450921, canvas(1, 2), 'menu scissor canvas height', save=True)
    hook(0x1120be8, 0x2d450101, canvas(1, 0), 'projected menu texture height', save=True)

    # Dialogs blur a snapshot of the previous screen. C_Capture_00 reads
    # its own size before the mask code below. A 1080-row snapshot crops
    # the taller scene and compounds the zoom on each nested dialog.
    # Only extend full-canvas snapshots, leaving partial captures alone.
    hook(0x6c23f4, 0x2d4a240a, canvas(10, 9), 'full-screen capture height', save=True)

    # A scrolling mask first copies the background under it. Size the
    # offscreen target and project its source rectangle in the same units,
    # or the mask repeats adjacent text (notably in the Continue list).
    hook(0x6c2440, 0x2d451122, canvas(2, 4), 'scroll mask capture size', save=True)
    hook(0x6c2ddc, 0x2d451122, canvas(2, 4), 'scroll mask capture fallback size', save=True)
    hook(0x6c2b80, 0x2d454106, canvas(6, 16), 'scroll mask source rectangle', save=True)

    # The initial layout and subsequent dirty walks share these three exits.
    # Each finishes the same matrix store, with x0 still pointing to the pane.
    start = here()
    emit(0xad041005)  # stp q5,q4,[x0,#0x80]
    emit(ADRP(16, here(), ctx.state))
    for word in _if_shape(_anchors()):
        emit(word)
    emit(0xd65f03c0)
    for site in (0x1124744, 0x11248d4, 0x1124960):
        ctx.site(site, '051004ad')
        ctx.put(site, [B(site, start)], 'anchor HUD groups and fill menu backgrounds')
    ctx.capabilities.add('SCREEN_ASPECT')


FRAME_STEP = {'6fc84352f8ff29908d3e708f11be183a': screen_shape}
BINDING = [
    {'what': 'screen shape for the Switch 2 edition', 'now': 'build', 'goal': 'game', 'purpose': 'rendering',
     'why': 'the active sizes, camera and UI layout are specific to this program',
     'blocked': 'these functions have only been checked in the 1.4.3 Switch 2 executable'},
]
