"""Camera and layout constants for verified 16:9 games. The host fills the state before the guest starts."""
import struct

from nso_asm import ADRP, B

# Four floats in the writable page after the key page. Keep in sync with loader.c.
ASPECT, SCALE_X, WIDTH, LEFT = 0x48, 0x4c, 0x50, 0x54


def literal(ctx, at, reg, field):
    """Replace a float built by MOVZ [and MOVK] in a W register. Preserve NZCV and all other registers."""
    assert 0 <= reg < 31 and reg != 18
    width = ctx.ultrawide_width
    value, name = {
        ASPECT: (16 / 9, 'camera default aspect'),
        WIDTH: (width, 'projected marker width'),
        LEFT: (-width / 2, 'projected marker left edge'),
    }[field]
    lo, hi = struct.unpack('<HH', struct.pack('<f', value))
    original = (0x52800000 | lo << 5 | reg, 0x72a00000 | hi << 5 | reg) if lo else (0x52a00000 | hi << 5 | reg,)
    ctx.site(at, b''.join(struct.pack('<I', word) for word in original).hex())
    start = ctx.here()
    ctx.emit(ADRP(reg, start, ctx.state))
    ctx.emit(0xb9400000 | (field // 4) << 10 | reg << 5 | reg)   # ldr wN,[xN,#field]
    ctx.emit(B(ctx.here(), at + 4 * len(original)))
    ctx.put(at, [B(at, start)], name)
