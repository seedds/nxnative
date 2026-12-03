"""Mario Kart 8 Deluxe 4.0.1: screen dimensions at their game-side sources."""
from nso_asm import ADDI, ADRP, B, LDP_POST, LDRX, STP_PRE

# wide_ui.c: LLVM clang 23 -target aarch64-none-elf -O2 -ffreestanding -fno-builtin
# -fno-stack-protector -fno-jump-tables -fno-asynchronous-unwind-tables; .text, no relocations.
wide_ui_words = (
    '340000c152a89408bd4050001e2701011e21200054000040d65f03c052a88688bd4054001e2701011e21200054ffff613942e0087101411f540016407101491f54fffec13942e4087101bd1f54fffe613942e8087101bd1f54fffe013942ec08'
    '7101d11f54fffda13942f0087101411f54fffd413942f4087101851f54fffce13942f8087101b91f54fffc813942fc087101951f54fffc213943000835fffbe8b4fffbc2b94004487101511f54fffb61b9405449528c2e0872a62e686b08013f'
    '54fffac1b94058497100213f54fffa61b9405c4a514141096b09015f54fff9e1b940604a7101515f54fff9813941a04a7101395f54fff9213941a44a71017d5f54fff8c13941a84a7101055f54fff8613941ac4a7101b15f54fff8013941b04a'
    '7101b15f54fff7a13941b44a71017d5f54fff7413941b84a7100c15f54fff6e13941bc4a7100c15f54fff6813941c04a35fff64ab940b04a6b08015f54fff5e1b940b44a7100215f54fff581b940b84a6b09015f54fff521b940bc497101513f'
    '54fff4c1394310497101393f54fff4613943144971017d3f54fff401394318497101353f54fff3a139431c497101bd3f54fff341394320497101b93f54fff2e1394324497101bd3f54fff2813943284971019d3f54fff22139432c497101c93f'
    '54fff1c1394330497101853f54fff161394334497101b53f54fff1013943384971017d3f54fff0a139433c497100c13f54fff041394340497100c13f54ffefe13943444935ffefa9b9410c496b08013f54ffef41b94110487100211f54ffeee1'
    'b9411448528d2e0972a62c696b09011f54ffee41394480487101411f54ffede13944844871017d1f54ffed81394488487101091f54ffed2139448c487101b11f54ffecc1394490487101d51f54ffec61394494487101951f54ffec0139449848'
    '7101091f54ffeba139449c4871011d1f54ffeb413944a04871017d1f54ffeae13944a4487100c11f54ffea813944a8487100c11f54ffea213944ac4835ffe9e81e23002052a894081e2701011e211800fd4024010f809020fd002400d65f03c0'
    '3942e40871017d1f540003c13942e8087101091f540003613942ec087101b11f540003013942f0087101d51f540002a13942f4087101951f540002413942f8087101091f540001e13942fc0871011d1f540001813943000871017d1f54000121'
    '394304087100c11f540000c1394308087100c11f5400006139430c08340012683942e40871017d1f540006013942e8087101511f540005a13942ec087101a51f540005413942f0087101d11f540004e13942f4087101951f540004813942f808'
    '7101b11f540004213942fc087101951f540003c1394300087101091f540003613943040871011d1f54000301394308087101091f540002a139430c087101851f540002413943100871018d1f540001e1394314087101ad1f5400018139431808'
    '71017d1f5400012139431c087100c11f540000c1394320087100c11f540000613943240834000c283942e40871017d1f540002413942e8087101091f540001e13942ec0871011d1f540001813942f00871017d1f540001213942f4087100c11f'
    '540000c13942f8087100c11f540000613942fc08340009a83942e40871017d1f540003c13942e8087101191f540003613942ec087101851f540003013942f0087101911f540002a13942f4087101951f540002413942f8087101091f540001e1'
    '3942fc0871011d1f540001813943000871017d1f54000121394304087100c11f540000c1394308087100c11f5400006139430c08340005a83942e40871017d1f54ffd7c13942e8087101091f54ffd7613942ec087101b11f54ffd7013942f008'
    '7101851f54ffd6a13942f40871018d1f54ffd6413942f8087101ad1f54ffd5e13942fc0871013d1f54ffd581394300087101d51f54ffd521394304087101d11f54ffd4c1394308087101091f54ffd46139430c0871011d1f54ffd40139431008'
    '71017d1f54ffd3a1394314087100c11f54ffd341394318087100c11f54ffd2e139431c0835ffd2a81e230020bd005000d65f03c0'
)


def screen_shape(ctx):
    ctx.capabilities.add('SCREEN_WIDE')
    # State +0xa0: output width; +0xa4: layout width (zero leaves Switch sizes).
    # 0x87de00 returns the output size as width | height << 32. The graphics
    # create argument at 0x3c7338 takes it; its logical size comes from the
    # 1280x720 pair at 0xf73cf4 through 0x3c733c. Changing the dimensions here
    # lets the engine derive its render targets and viewport aspect itself.
    for site, original, words, why in (
        (0x87de08, 'c0035fd6',
         [0xb940a211, 0x34000051, 0xb3407e20, 0xd65f03c0],
         'output size: wider width, original 1080 height'),
        (0x3c733c, '09214029',
         [0x29402109, 0xb940a611, 0x34000051, 0x2a1103e9],
         'graphics create argument: wider logical width, original 720 height'),
    ):
        ctx.site(site, original)
        start = ctx.here()
        ctx.emit(ADRP(16, ctx.here(), ctx.state))
        for word in words:
            ctx.emit(word)
        if site != 0x87de08:
            ctx.emit(B(ctx.here(), site + 4))
        ctx.put(site, [B(site, start)], why)

    # The same logical-size constant also feeds cameras, render buffers and UI.
    # Redirect its GOT loads to the state's width/height pair, retaining the
    # original pointer when disabled. Preserve the scratch registers at these
    # interior instruction sites (they are not function-call boundaries).
    for site, reg in ((0x3c9c34, 21), (0x3e3c08, 8), (0x3e461c, 23),
                      (0x3e4b58, 9), (0x3f0e34, 10), (0x4e50dc, 9),
                      (0x522f04, 8), (0x5275c0, 8), (0x7e3728, 8)):
        original = LDRX(reg, reg, 0xd40 // 8)
        ctx.site(site, original.to_bytes(4, 'little').hex())
        start = ctx.here()
        ctx.emit(original)
        ctx.emit(STP_PRE(16, 17, 31, -16))
        ctx.emit(ADRP(16, ctx.here(), ctx.state))
        ctx.emit(0xb940a611)  # ldr w17,[x16,#0xa4]
        ctx.emit(0x34000051)  # cbz w17, skip pointer replacement
        ctx.emit(ADDI(reg, 16, 0xa4))
        ctx.emit(LDP_POST(16, 17, 31, 16))
        ctx.emit(B(ctx.here(), site + 4))
        ctx.put(site, [B(site, start)], 'shared logical screen size: wider width, original height')

    # The graphics create argument reserves 88 MiB for the render-target pool.
    # Wider targets otherwise collide with live allocations on pause: 0x64b390
    # rejects the overlap, frees light_prepass_light_buffer, and 0x64b58c
    # dereferences its null backing allocation. Scale capacity with pixel area
    # (height is unchanged), rounded to the allocator's 64 KiB granularity.
    site = 0x3c735c
    ctx.site(site, '08b0a052')
    start = ctx.here()
    ctx.emit(STP_PRE(16, 17, 31, -16))
    ctx.emit(ADRP(16, ctx.here(), ctx.state))
    for word in (0x52a0b008, 0xb940a611, 0x340000f1, 0x9b117d08,
                 0xd280a011, 0x9ad10908, 0xd29ffff1, 0x8b110108,
                 0x9270bd08):
        ctx.emit(word)
    ctx.emit(LDP_POST(16, 17, 31, 16))
    ctx.emit(B(ctx.here(), site + 4))
    ctx.put(site, [B(site, start)], 'render-target pool capacity follows wider pixel area')

    # UI camera setup (0x3ce73c) derives its aspect from separate centered
    # rectangles, resetting the camera to 16:9 even with a wider viewport.
    # Expand those horizontal bounds; retain height and authored pane scale.
    for site, original, reg, shift, negative in (
        (0x3cebf4, 0x52b88408, 8, 1, True),
        (0x3cebfc, 0x52b8740c, 12, 2, True),
        (0x3cec28, 0x52a88409, 9, 1, False),
        (0x3cec38, 0x52a8740d, 13, 2, False),
    ):
        ctx.site(site, original.to_bytes(4, 'little').hex())
        start = ctx.here()
        ctx.emit(original)
        ctx.emit(STP_PRE(16, 17, 31, -16))
        ctx.emit(0x3c9f0ff0)  # str q16,[sp,#-16]!
        ctx.emit(ADRP(16, ctx.here(), ctx.state))
        ctx.emit(0xb940a611)  # ldr w17,[x16,#0xa4]
        ctx.emit(0x340000b1)  # cbz w17, restore
        ctx.emit(0x53007e31 | (shift << 16))  # lsr w17,w17,shift
        ctx.emit(0x1e230230)  # ucvtf s16,w17
        ctx.emit(0x1e260200 | reg)  # fmov wN,s16
        ctx.emit((0x32010000 | (reg << 5) | reg) if negative else 0xd503201f)
        ctx.emit(0x3cc107f0)  # ldr q16,[sp],#16
        ctx.emit(LDP_POST(16, 17, 31, 16))
        ctx.emit(B(ctx.here(), site + 4))
        ctx.put(site, [B(site, start)], 'UI camera horizontal bounds follow the screen width')

    helper = ctx.here()
    for i in range(0, len(wide_ui_words), 8):
        ctx.emit(int(wide_ui_words[i:i + 8], 16))
    site = 0x591f4c
    ctx.site(site, 'e923416d')  # ldp d9,d8,[sp,#0x10]
    start = ctx.here()
    ctx.emit(STP_PRE(0, 1, 31, -16))
    ctx.emit(0xaa1303e0)  # mov x0,x19 (pane)
    ctx.emit(0xaa1503e2)  # mov x2,x21 (pane resource)
    ctx.emit(ADRP(1, ctx.here(), ctx.state))
    ctx.emit(0xb940a421)  # ldr w1,[x1,#0xa4]
    ctx.emit(B(ctx.here(), helper) | 0x80000000)
    ctx.emit(LDP_POST(0, 1, 31, 16))
    ctx.emit(0x6d4123e9)
    ctx.emit(B(ctx.here(), site + 4))
    ctx.put(site, [B(site, start)], 'full-screen backing pictures cover the wider canvas')


FRAME_STEP = {'158c0c7399aabd7bf83795c2ef3484c7': screen_shape}

BINDING = [
    {'what': 'wider screen dimensions', 'now': 'build', 'goal': 'game',
     'purpose': 'rendering',
     'why': 'the output and logical-size sources are instructions in this build',
     'blocked': 'function matching across builds remains open'},
]
