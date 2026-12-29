"""RE Engine perspective on Resident Evil 4 v131072. See the game note for the UI passes."""
import struct

from nso_asm import ADRP, B, CBNZW
import ultrawide as wide

build = 'beb533cc1045e1ef3f33080b52df2324'

# Site, instruction to replay, aspect register, read M00 into s19, write it back.
# x8, x9, v19, v20 and flags are dead before the next call or return. The other lanes
# of the register destinations were zeroed when the projection column was constructed.
sites = (
    (0x9c0fab8, 0x52b7f008, 8,  0xbd400273, 0xbd000273),  # projection, [x19]
    (0x9c0fc38, 0xad4217e4, 8,  0x1e204053, 0x1e204262),  # view-projection, s2
    (0xab09808, 0xad0113e5, 10, 0x1e2040b3, 0x1e204265),  # inlined view-projection, s5
    (0xabc9ea0, 0x52b7f008, 8,  0xbd404273, 0xbd004273),  # secondary projection, [x19,#0x40]
)


def ultrawide(ctx):
    ctx.ultrawide_width = 1920
    for at, original, aspect, load, store in sites:
        ctx.site(at, struct.pack('<I', original).hex())
        # These sites in the 185 MB text segment can reach the back patch area only.
        ctx.use_area(at)
        start = ctx.here()
        words = []
        if at == 0x9c0fc38:
            # Identity and orthographic matrices also reach this join. Perspective is type zero.
            words.extend((0xb9404e88, 0))   # ldr w8,[x20,#0x4c] / cbnz w8,replay
        words.extend((
            0x1e260008 | (aspect << 5),              # fmov w8,s<aspect>
            0x53107d08,                             # lsr w8,w8,#16
            0x52800009 | (0x3fe3 << 5),             # upper half of the 16:9 aspect
            0x6b09011f,                             # cmp w8,w9
            0x54000161,                             # b.ne replay (including square scope views)
            ADRP(8, start + 4 * (len(words) + 5), ctx.state),
            0xbd400114 | ((wide.SCALE_X // 4) << 10),    # ldr s20,[x8,#SCALE_X]
            0x1e260289,                             # fmov w9,s20
            0x340000e9,                             # cbz w9,replay (unused state page)
            0x52a7f008,                             # mov w8,#0x3f800000
            0x6b08013f,                             # cmp w9,w8
            0x54000082,                             # b.hs replay (original or invalid scale)
            load,
            0x1e340a73,                             # fmul s19,s19,s20
            store,
        ))
        if at == 0x9c0fc38:
            words[1] = CBNZW(8, start + 4, start + 4 * len(words))
        for word in words:
            ctx.emit(word)
        ctx.emit(original)
        ctx.emit(B(ctx.here(), at + 4))
        ctx.put(at, [B(at, start)], 'RE Engine: widen horizontal perspective on 16:9 cameras')


STUBS = {build: ultrawide}
CAPABILITIES = {build: ('ULTRAWIDE',)}
BINDING = [
    {'what': 'RE Engine perspective and projected interaction prompts', 'now': 'build', 'goal': 'game', 'purpose': 'rendering',
     'why': 'the 16:9 scene target fixes horizontal framing independently of the display',
     'blocked': 'only v131072 verified. Projection sites, live registers and UI shaders need checking on any other build'},
]
