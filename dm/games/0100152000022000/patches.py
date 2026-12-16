"""Mario Kart 8 Deluxe. Keep graphics setup, UI projection and capture dimensions in sync."""
import struct

from nso_asm import ADDI, ADDR, ADRP, B, BEQ, BL, CBNZW, CMPR, LDP, LDP_POST, LDRX, LDUR, STP_PRE, STRX
from nso_match import MatchError


def find_screen(fn):
    # The fingerprints cover the register flow and constants but mask relocated
    # calls and data references. Check the call and its adjacent GOT load too.
    module = fn.module
    output = module.locate(0xc, ['891dfea83ceb7c6646449a9bed572c3befaff47e6839f41ad276f4836655b240'])
    pane = module.locate(0x398, ['b9493f71e260ce71d37129ede31b8969b9137f7f38e5ba7836cc896a4f93ce47'])
    canvas = module.locate(0x550, [
        '3c382964c153f0a1e32c8f1c633f64ac31d583d68952fba74120ff20e25423b1',
        '33b229e571870799ba77a545c86e969d54bf26ff91efa6dd992f9eb4444a7f28',
    ])
    project = module.locate(0x184, ['bb3de7fb12c4a4a4200f82c6ad4a75c99cb9a4290b66f9e192b9e886ddd64b02'])
    if fn.words[0xf0 // 4] != BL(fn.start + 0xf0, output):
        raise MatchError('graphics setup calls a different output size getter')
    pc = fn.start + 0xf4
    page, load = module.md.disasm(module.image[pc:pc + 8], pc)
    slot = page.operands[1].imm + load.operands[1].mem.disp
    if not module.text_end <= slot <= len(module.image) - 8 or slot % 8:
        raise MatchError('invalid logical size slot')
    pair, = struct.unpack_from('<Q', module.image, slot)
    if not module.text_end <= pair < slot or module.image[pair:pair + 8] != struct.pack('<II', 1280, 720):
        raise MatchError('logical size no longer points at 1280 x 720')
    return slot, {'output': output, 'pane': pane, 'canvas': canvas, 'project': project}


def screen_shape(ctx):
    ctx.capabilities.add('SCREEN_WIDE')

    def redirect(site, old, reason):
        ctx.site(site, struct.pack('<I', old).hex())
        ctx.put(site, [B(site, ctx.here())], reason)

    # The getter returns width | height << 32. Keep its original height and
    # leave the packed size untouched when the state page has zero widths.
    redirect(ctx.others['output'] + 8, 0xd65f03c0, 'output width at fixed height')
    ctx.emit(ADRP(16, ctx.here(), ctx.state))
    ctx.emit(0xb940a211)  # ldr w17,[x16,#0xa0]
    ctx.emit(0x34000051)  # cbz w17,ret
    ctx.emit(0xb3407e20)  # bfi x0,x17,#0,#32
    ctx.emit(0xd65f03c0)  # ret

    # At the pool size instruction graphics setup has just copied the logical
    # pair to [sp+0x20]. Update that copy and redirect the shared pointer for
    # later viewport and camera reads. The original size is read-only.
    site = ctx.base + 0x124
    redirect(site, 0x52a0b008, 'logical size and render-target pool capacity')
    ctx.emit(STP_PRE(16, 17, 31, -16))
    ctx.emit(ADRP(16, ctx.here(), ctx.state))
    ctx.emit(0x52a0b008)  # mov w8,#0x5800000
    ctx.emit(0xb940a611)  # ldr w17,[x16,#0xa4]
    ctx.emit(0x34000171)  # cbz w17,restore
    ctx.emit(0xb90033f1)  # str w17,[sp,#0x30] (0x20 before the push)
    ctx.emit(ADDI(16, 16, 0xa4))  # consecutive u32 width and height
    ctx.emit(0x9b117d08)  # mul x8,x8,x17
    ctx.emit(ADRP(17, ctx.here(), ctx.found))
    ctx.emit(STRX(16, 17, (ctx.found & 4095) // 8))
    # Pause needs all live targets to fit. Scale the original 88 MiB pool by
    # pixel area, rounding up to the allocator's 64 KiB granularity.
    ctx.emit(0xd280a011)  # mov x17,#1280
    ctx.emit(0x9ad10908)  # udiv x8,x8,x17
    ctx.emit(0xd29ffff1)  # mov x17,#65535
    ctx.emit(0x8b110108)  # add x8,x8,x17
    ctx.emit(0x9270bd08)  # and x8,x8,#-65536
    ctx.emit(LDP_POST(16, 17, 31, 16))
    ctx.emit(B(ctx.here(), site + 4))

    # UI2D divides the projected pane size by the lyt1 canvas size for both
    # the framebuffer capture and its sampling coordinates. With the old
    # divisor a full-width blur applies the aspect correction twice. Update
    # only a 1280 x 720 canvas. The next store uses w8 and reloads the
    # height separately. x9, s0 and the flags are dead at this load.
    site = ctx.others['canvas'] + 0x30c
    redirect(site, 0xb9400f08, 'layout canvas for framebuffer captures')
    ctx.emit(LDUR(8, 24, 12))  # lyt1 width and height, w8 is the original width
    ctx.emit(0xd2a89409)  # mov x9,#0x44a00000 (1280.0f)
    ctx.emit(0xf2e88689)  # movk x9,#0x4434,lsl #48 (720.0f)
    ctx.emit(CMPR(8, 9))
    ctx.emit(0x540000c1)  # b.ne resume
    ctx.emit(ADRP(9, ctx.here(), ctx.state))
    ctx.emit(0xb940a529)  # ldr w9,[x9,#0xa4]
    ctx.emit(0x34000069)  # cbz w9,resume
    ctx.emit(0x1e230120)  # ucvtf s0,w9
    ctx.emit(0x1e260008)  # fmov w8,s0
    ctx.emit(B(ctx.here(), site + 4))

    # The cursor reads button positions and sizes in layout coordinates,
    # then draws through an already wide projection. Scaling the roots would
    # scale the cursor twice. Change only the 16:9 matrix copied to DrawInfo.
    # The title particles use the original camera, so the flash still covers
    # the output. The Music background and loading layer already project wide.
    site = ctx.others['project'] + 0x10c
    redirect(site, 0xf9403260, 'project menu panes without changing cursor coordinates')
    ctx.emit(ADRP(8, ctx.here(), ctx.state))
    ctx.emit(0xb940a508)  # ldr w8,[x8,#0xa4]
    ctx.emit(0x34000248)  # cbz w8,original
    # The final matrix is on the stack, x1 = sp+0x40. Allow rounding in
    # the two focal lengths, |16 * m00 - 9 * m11| < 2^-14. Scratch registers
    # and flags are dead before the following call to set the projection.
    ctx.emit(0xbd4043f0)  # ldr s16,[sp,#0x40] (m00)
    ctx.emit(0xbd4057f1)  # ldr s17,[sp,#0x54] (m11)
    ctx.emit(0x1e261012)  # fmov s18,#16
    ctx.emit(0x1e320a12)  # fmul s18,s16,s18
    ctx.emit(0x1e245013)  # fmov s19,#9
    ctx.emit(0x1f13ca32)  # fmsub s18,s17,s19,s18
    ctx.emit(0x1e20c252)  # fabs s18,s18
    ctx.emit(0x52a71009)  # mov w9,#0x38800000
    ctx.emit(0x1e270133)  # fmov s19,w9
    ctx.emit(0x1e332240)  # fcmp s18,s19
    ctx.emit(0x540000e2)  # b.hs original
    ctx.emit(0x1e230112)  # ucvtf s18,w8
    ctx.emit(0x52a89409)  # mov w9,#1280.0f
    ctx.emit(0x1e270133)  # fmov s19,w9
    ctx.emit(0x1e321a72)  # fdiv s18,s19,s18
    ctx.emit(0x1e320a10)  # fmul s16,s16,s18
    ctx.emit(0xbd0043f0)  # str s16,[sp,#0x40]
    ctx.emit(0xf9403260)  # original: ldr x0,[x19,#0x60]
    ctx.emit(B(ctx.here(), site + 4))

    layout(ctx, ctx.others['pane'] + 0x2f4)


def layout(ctx, site):
    # At the Pane constructor's epilogue x19 is the pane and x21 its FLYT
    # record. Only caller-saved scratch registers are needed. Emit the exits
    # first so the name checks below can branch to their actual destinations.
    emit = ctx.emit
    done = ctx.here()
    emit(0x6d4123e9)  # displaced ldp d9,d8,[sp,#16]
    emit(B(ctx.here(), site + 4))

    # Only the decorative background gets uniform cover. Keep title art
    # within it at its original proportions. s1 = logical width / 1280.
    cover = ctx.here()
    emit(0xfd402662)  # ldr d2,[x19,#0x48] (scale X,Y)
    emit(0x0f819042)  # fmul v2.2s,v2.2s,v1.s[0]
    emit(0xfd002662)  # str d2,[x19,#0x48]
    emit(B(ctx.here(), done))

    # The confirmation shade has gradients at the two outside edges.
    # Scale the entire strip to keep those gradients outside the picture.
    scale_x = ctx.here()
    emit(0xbd404a62)  # ldr s2,[x19,#0x48]
    emit(0x1e210842)  # fmul s2,s2,s1
    emit(0xbd004a62)  # str s2,[x19,#0x48]
    emit(B(ctx.here(), done))

    # Compare zero-padded FLYT names and the static capture property as
    # two words. The title pictures already have cover.
    pictures = {'P_Border_T': scale_x, 'P_Border_B': scale_x,
                'P_TiteleBG_00': done, 'P_TiteleBG_01': done}
    names = {}
    for name in ('N_Monogram_00', 'CaptureOn', *pictures):
        names[name] = ctx.here()
        for word in struct.unpack('<4I', name.encode().ljust(16, b'\0')):
            emit(word)

    def match(name, target):
        emit(ADRP(14, ctx.here(), names[name]))
        emit(ADDI(14, 14, names[name] & 4095))
        emit(LDP(12, 13, 14, 0))
        emit(CMPR(10, 12))
        emit(0xfa4d0160)  # ccmp x11,x13,#0,eq
        emit(BEQ(ctx.here(), target))

    def compare_tag(tag):
        word, = struct.unpack('<I', tag)
        emit(0x5280000d | ((word & 0xffff) << 5))  # movz w13,low
        emit(0x72a0000d | ((word >> 16) << 5))  # movk w13,high,lsl #16
        emit(CMPR(12, 13))

    expand = ctx.here()
    emit(0xbd005260)  # str s0,[x19,#0x50] (width, not child scale)
    emit(B(ctx.here(), done))

    # The fade freezes a full-canvas pan1 before drawing it through a pic1.
    # A 1280-wide capture in a wider layout samples only the centre. Match
    # the first usd1 property, CaptureOn, leaving DynamicCaptureOn alone.
    capture = ctx.here()
    emit(0xb940566c)  # ldr w12,[x19,#0x54] (height)
    emit(0x52a8868d)  # mov w13,#720.0f
    emit(CMPR(12, 13))
    emit(BEQ(ctx.here(), done) | 1)
    emit(0xb94032ac)  # ldr w12,[x21,#48] (translation Y)
    emit(0x531f798c)  # accept both signs of zero
    emit(CBNZW(12, ctx.here(), done))
    emit(LDRX(12, 19, 0xa8 // 8))  # pane user data, optional
    emit(CBNZW(12, ctx.here(), done) ^ 0x81000000)  # cbz x12,done
    emit(0xb940058d)  # ldr w13,[x12,#4] (block size)
    emit(0x710061bf)  # cmp w13,#24 (header and first entry)
    emit(BEQ(ctx.here(), done) | 3)  # b.lo
    emit(0x7940118e)  # ldrh w14,[x12,#8] (entry count)
    emit(CBNZW(14, ctx.here(), done) ^ 0x01000000)
    emit(0xb9400d8e)  # ldr w14,[x12,#12] (name offset from entry)
    emit(ADDI(15, 14, 12 + len(b'CaptureOn\0')))
    emit(CMPR(15, 13))
    emit(BEQ(ctx.here(), done) | 8)  # b.hi: name outside block
    emit(ADDR(12, 12, 14))
    emit(LDUR(10, 12, 12))
    emit(0x7940298b)  # ldrh w11,[x12,#20] (last letter and terminator)
    match('CaptureOn', expand)
    emit(B(ctx.here(), done))

    ctx.site(site, 'e923416d')
    ctx.put(site, [B(site, ctx.here())], 'menu proportions and full-width backgrounds')
    emit(ADRP(8, ctx.here(), ctx.state))
    emit(0xb940a508)  # ldr w8,[x8,#0xa4]
    emit(CBNZW(8, ctx.here(), done) ^ 0x01000000)  # cbz w8,done
    emit(0x1e230100)  # ucvtf s0,w8
    emit(0x52a89409)  # mov w9,#1280.0f
    emit(0x1e270121)  # fmov s1,w9
    emit(0x1e211801)  # fdiv s1,s0,s1
    emit(LDUR(10, 21, 12))
    emit(LDUR(11, 21, 20))
    match('N_Monogram_00', cover)
    emit(0xb940526c)  # ldr w12,[x19,#0x50]
    emit(CMPR(12, 9))
    emit(BEQ(ctx.here(), done) | 1)
    emit(0xb9402eac)  # ldr w12,[x21,#44] (translation X)
    emit(0x531f798c)  # lsl w12,w12,#1 (accept both signs of zero)
    emit(CBNZW(12, ctx.here(), done))
    emit(0xb94002ac)  # ldr w12,[x21] (record type)
    compare_tag(b'pan1')
    emit(BEQ(ctx.here(), capture))
    # Resize the three patterned loading strips without moving the karts.
    compare_tag(b'pic1')
    emit(BEQ(ctx.here(), done) | 1)
    for name, effect in pictures.items():
        match(name, effect)
    emit(B(ctx.here(), expand))


MATCH_FRAME_STEP = {'main': [
    {'name': 'wider screen', 'size': 0x264,
     'fingerprints': ['e22bb259b423c6418d219e46e092a4633706e84c090e0e24b7c30e5a0e314c35'],
     'find': find_screen, 'others': ('output', 'pane', 'canvas', 'project'), 'stub': screen_shape,
     'reviewed': [0x1307d48, 0x1306d40]},  # GOT slots found on 4.0.0 and 4.0.1
]}

BINDING = [
    {'what': 'wider screen dimensions', 'now': 'game', 'goal': 'game', 'purpose': 'rendering',
     'why': 'graphics setup, the shared logical size and layout conventions belong to the game',
     'checked': '4.0.0 and 4.0.1 match the same graphics setup, output getter, pane constructor, layout reader and UI projection'},
]
