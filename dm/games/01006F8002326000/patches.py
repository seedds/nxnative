# Animal Crossing: New Horizons (01006F8002326000): the rewriter's patches of this game's own builds. dm/tools/patch_nso.py loads every profile's patches.py and applies those of a module's NSO build
# ID (FRAME_STEP as described there, "Registered patches"). The game has no frame step stubs: FRAME_STEP only gives its main the state page that the screen shape stubs read
# (DM_SCREEN_ASPECT, as for Breath of the Wild); with DM_SCREEN_ASPECT unset the page stays zero and every stub runs the original instructions.
import hashlib
import struct
from pathlib import Path
from nso_asm import ADRP, B, BL, BCOND, CBZ, LDP_POST, STP_PRE, STRX, TBZ, TBNZ

# Screen shape (DM_SCREEN_ASPECT, loader.c): a screen taller than 16:9 takes the height of its ratio (state +0x48, 1344 at 1.43) and keeps the picture's width (1920), or narrows it
# when the height would pass the game's layout tables (1880 x 2040 at 0.92; state +0x64 is the output's width); the layout space is 1280 wide by 2/3 of the height (+0x4c, 896;
# +0x50 the same as a float). Every size below is the game's own 1920-wide value scaled by the output's width and height (each mode of the table: 960 → 940, 1280 → 1253).
# The window's own size (state +0x68 x +0x6c, loader.c DM_SCREEN_ASPECT_UNION): the game builds its window textures once, at start, from the display size below, and
# never rebuilds them while it runs; a phone that turns asks for another shape than the one it started with, so the display size is the union of every shape the profile's
# range allows, and the picture is the output's rectangle of it. 0 = the window is the output's size (one shape). The display-size sites read it first. The game's
# display buffer object (main+0x59ea928 +0x3a8 / +0x3ac, where the render scale and the screen mapping read the framebuffer's size) takes the output's size every
# frame instead, so the scene and the captures map the picture: with the union's size there, the game rendered a picture of the window's shape for the present to crop:
# The game's platform config (vtable main+0x47fa0e0, no RTTI) hands its sizes out three ways:
#   main+0x5c9b44 (vtable main+0x47f9c08) fills the graphics create arg: +0x60 the display size (the table main+0x4076728 of 960x540 .. 3840x2160 by the mode at [main+0x512e2e0]
#     when [main+0x5131900] is set, else 1920x1080), +0x20 1280x720
#   main+0x5cdce0 (slot 7) a static display size main+0x4b87524 (the same choice), main+0x5cdd88 (slot 8) a static 1280.0 x 720.0 (main+0x4b87538)
#   main+0x5cdcb8 (slot 3) another arg's +0x14: 1920x1080
# Each stub is one bit of the conversion site mask (+0x54, DM_SCREEN_ASPECT_SITES, all on by default); a height of 0 (16:9) leaves the original value. x16 / x17 are free at every site.
# Bit 10 makes the size table use the docked entry while the console is handheld, for a window that holds every shape (DM_SCREEN_ASPECT_UNION): see the mode stub below
# ==== BEGIN GENERATED VIEW CODE (gen_view_stubs.py; do not edit) ====
# Generated from view.s by dm/games/01006F8002326000/gen_view_stubs.py; do not edit.
source_sha256 = 'ce991bdd60e61a4133af49b4ee7184c763555503d3734cbe8e8ce5f9e38510f1'
words = [
    0x2d558801, 0x9000000f, 0x910001ef, 0xb941cdf0, 0xb94059f1, 0x35000090,
    0x34000211, 0x2a1103f0, 0xb901cdf0, 0x1e270206, 0x1e263846, 0x1e20c0c6,
    0x1e20c045, 0x1c002d64, 0x1e2408a5, 0x1e2520c0, 0x540000c8, 0x34000071,
    0x1e270222, 0x1400000e, 0x1c002c02, 0x1400000c, 0x34000171, 0x1c002ba6,
    0x1e262040, 0x54000101, 0x1e270227, 0x1e2718c6, 0x1e2e1003, 0x1e2348c6,
    0x1e260821, 0x1e2040e2, 0x1e2c1003, 0x14000000, 0x39402008, 0x350004a8,
    0x9000000f, 0x910001ef, 0xb94059ef, 0x3400042f, 0xadbe07e0, 0xad010fe2,
    0xd53b420f, 0xf81f0fef, 0xf940000f, 0x90000010, 0x91000210, 0xeb1001ff,
    0x54000281, 0xbd40b000, 0x1c002841, 0x1e212000, 0x54000201, 0x9000000f,
    0x910001ef, 0xb94059ef, 0x3400004f, 0x1e2701e0, 0xbd400c01, 0xbd402002,
    0x1e211841, 0x1e20c021, 0x1e203821, 0x1e20c021, 0x1c0026e2, 0x1e220802,
    0x1e222020, 0x1a9f97e8, 0xf84107ef, 0xd51b420f, 0xad410fe2, 0xacc207e0,
    0xd65f03c0, 0x91002100, 0xa9bf7be8, 0xadbf07e0, 0xa9bf2be9, 0x9400002c,
    0x9000000f, 0x910001ef, 0x9400017f, 0x2a0803e9, 0x94000186, 0x2a080129,
    0x34000069, 0xb940a9f0, 0xb901f1f0, 0xb940a9f0, 0xb941f1f1, 0x2a1f03ea,
    0x340000b1, 0x4b110210, 0x7100921f, 0x54000048, 0x5280002a, 0x1c0002e1,
    0x1c0002e2, 0x1e221821, 0x3500004a, 0x1e2703e1, 0xbd01c5e1, 0xbd41c9e2,
    0x1e222020, 0x54000160, 0xbd01c9e1, 0x1e223821, 0x1c0001a2, 0x1e220821,
    0x1c000182, 0x1e220821, 0x1e214021, 0xbd401c00, 0x1e212800, 0xbd001c00,
    0xa8c12be9, 0xacc107e0, 0xa8c17be8, 0xd65f03c0, 0x43a18000, 0x44340000,
    0x4008b7dd, 0x2a1f03e8, 0x9000000f, 0x910001ef, 0xb94059f0, 0x34000710,
    0xb9403c10, 0x350006d0, 0xb9403810, 0x52b7f00e, 0x6b0e021f, 0x54000641,
    0xb9402810, 0x1800064e, 0x6b0e021f, 0x540005c1, 0xb9402c10, 0x180005ee,
    0x6b0e021f, 0x54000541, 0xb9400810, 0xb940180e, 0x2a0e0210, 0x350004d0,
    0xbd400000, 0xbd401401, 0x1c000482, 0x1c001c23, 0x1c001c64, 0x1e223802,
    0x1e20c042, 0x1e242040, 0x54000189, 0x1e202008, 0x5400036d, 0x1c000362,
    0x1e222000, 0x54000308, 0x1e230842, 0x1e223822, 0x1e20c042, 0x1e242040,
    0x54000268, 0x1e231820, 0xb94055f0, 0x365801f0, 0xb94059f0, 0x34000050,
    0x1e270203, 0x1c0001a0, 0x1c001942, 0x1e231842, 0x1e2e1004, 0x1e245842,
    0x1e220800, 0x1e230801, 0xbd000000, 0xbd001401, 0x52800028, 0x14000002,
    0x2a1f03e8, 0xd65f03c0, 0x3fc5d182, 0xbf80068e, 0xc0000347, 0x9000000f,
    0x910001ef, 0xbd41c5e4, 0x1e202088, 0x54000140, 0x1cfff725, 0x1e250884,
    0x1e214084, 0xbd400462, 0xbd400c63, 0x1e242842, 0x1e242863, 0xbd000462,
    0xbd000c63, 0xd10703ff, 0x14000000, 0x1e221803, 0x1e241822, 0xa9bf43ef,
    0xa9bf47ee, 0x9000000f, 0x910001ef, 0xb94059ef, 0x340002cf, 0xb9404e70,
    0x35000290, 0xadbe9be5, 0x3d800be7, 0xbd402665, 0xbd401266, 0x1e2618a5,
    0x1e20c0a5, 0xf940626f, 0x2d451de6, 0x1e2718c6, 0x1e2618a5, 0x1e2e1006,
    0x1e2558c6, 0x1e260842, 0x1e2e1006, 0x1e2518c5, 0x1e2658a5, 0x1e250863,
    0x3dc00be7, 0xacc19be5, 0xa8c147ee, 0xa8c143ef, 0x14000000, 0x1e221922,
    0xa9bf43ef, 0x9000000f, 0x910001ef, 0xb94059ef, 0x340002cf, 0xb9404eb0,
    0x35000290, 0xadbe97e4, 0x3d800be6, 0xbd4026a4, 0xbd4012a5, 0x1e251884,
    0x1e20c084, 0xf94062af, 0x2d4519e5, 0x1e2618a5, 0x1e251884, 0x1e2e1005,
    0x1e2458a5, 0x1e250863, 0x1e2e1005, 0x1e2418a4, 0x1e255884, 0x1e240842,
    0x3dc00be6, 0xacc197e4, 0xa8c143ef, 0x14000000, 0xf81f0fef, 0x9000000f,
    0x910001ef, 0xb94059ef, 0x3400028f, 0xadbf0fe2, 0x1e2701e2, 0x1c000ce1,
    0x1e221820, 0x1e211841, 0x1e2e1002, 0x1c000ca3, 0x1e230800, 0x1e224800,
    0x1e230821, 0x1e224821, 0x1e200908, 0x1e20098c, 0x1e210929, 0x1e2109ad,
    0xbd404be2, 0x1e210842, 0xbd004be2, 0xacc10fe2, 0xf84107ef, 0x1e293940,
    0x14000000, 0xf81e0fef, 0x3d8007e7, 0x9000000f, 0x910001ef, 0xb94059ef,
    0x3400022f, 0xadbf0be1, 0x1e2701e2, 0x1c000967, 0x1e2218e0, 0x1e271841,
    0x1c000947, 0x1e270800, 0x1e270821, 0x1e2e1007, 0x1e274800, 0x1e274821,
    0x1e20094a, 0x1e20096b, 0x1e210908, 0x1e210929, 0xacc10be1, 0x3dc007e7,
    0xf84207ef, 0xbd400280, 0xd65f03c0, 0xb9400008, 0xf81f0fef, 0x9000000f,
    0x910001ef, 0xb94059ef, 0x3400004f, 0x531f7908, 0xf84107ef, 0x14000000,
    0xbd40ac01, 0x9000000f, 0x910001ef, 0xb94059ef, 0x3400014f, 0x1c000566,
    0xbd40b007, 0x1e2720c0, 0x540000c1, 0x1e2701e7, 0x1e2718c6, 0x1e2e1010,
    0x1e3048c6, 0x1e260821, 0x14000000, 0x2d558c02, 0x9000000f, 0x910001ef,
    0xb94059ef, 0x3400014f, 0x1c000386, 0x1e2320c0, 0x540000e1, 0x1e2701e7,
    0x1e2718c6, 0x1e2e1010, 0x1e3048c6, 0x1e260842, 0x1e2040e3, 0x14000000,
    0xf81f0fef, 0x9000000f, 0x910001ef, 0xb94059ef, 0x340000ef, 0x1e200802,
    0x1f010822, 0x1f0d09a2, 0x1e21c042, 0x1e290840, 0x14000006, 0x1e212000,
    0x1e21cc00, 0x1e2021a0, 0x1e20cda0, 0x1e290800, 0xf84107ef, 0x14000000,
    0x3fe38e39, 0x44a00000, 0x3f8ccccd, 0x3727c5ac, 0x3a83126f, 0xa9bb2be9,
    0xa90133eb, 0xa9023bed, 0xa90343ef, 0xf90023f1, 0xd53b4211, 0x9000000f,
    0x910001ef, 0xb94059f0, 0x340003d0, 0xb94002a9, 0x1800058a, 0x6b0a013f,
    0x54000341, 0xb9400ea9, 0x5286d78a, 0x6b0a013f, 0x540000e0, 0x52856c8a,
    0x6b0a013f, 0x54000261, 0x5800038d, 0xd2819b8e, 0x14000003, 0x580002ed,
    0xd2816b8e, 0xaa1503ea, 0x5800030b, 0x5800032c, 0x38401548, 0xca08016b,
    0x9b0c7d6b, 0x51000529, 0x35ffff89, 0xeb0d017f, 0x54000081, 0xb82e6abf,
    0x52800030, 0xb900a1f0, 0xd51b4211, 0xf94023f1, 0xa94343ef, 0xa9423bed,
    0xa94133eb, 0xa8c52be9, 0x79400ea8, 0x14000000, 0x7f41e3bf, 0x1e453d08,
    0xfd75c925, 0xb7299d38, 0x84222325, 0xcbf29ce4, 0x000001b3, 0x00000100,
    0x54594c46, 0xa9be43ef, 0xa9017bf1, 0xd2800111, 0x94000015, 0xa9417bf1,
    0xa8c243ef, 0xd102c3ff, 0x14000000, 0xa9bd3fee, 0xa90147f0, 0xa9027bed,
    0xd53b420d, 0xf940000e, 0x90000010, 0x91000210, 0xeb1001df, 0x54000061,
    0xd2800211, 0x94000006, 0xd51b420d, 0xa9427bed, 0xa94147f0, 0xa8c33fee,
    0xd65f03c0, 0x9000000f, 0x910001ef, 0xf94055f0, 0x8b1101ef, 0xc89ffdf0,
    0xd65f03c0, 0xf94055f0, 0x2a1f03e8, 0xf94059f1, 0xb40000b1, 0xcb110211,
    0xf1000a3f, 0x54000048, 0x52800028, 0xd65f03c0, 0x2a1f03e8, 0x9109d1f1,
    0xb9400231, 0x340000d1, 0xb940a9f0, 0x4b110210, 0x7100121f, 0x54000048,
    0x52800028, 0xd65f03c0, 0xa9bf7be0, 0x91004000, 0x94000003, 0xa8c17be0,
    0xd65f03c0, 0xa9bf7bef, 0x9000000f, 0x910001ef, 0xb941e9f0, 0x11000610,
    0xb901e9f0, 0x97fffe8c, 0x340002e8, 0x9000000f, 0x910001ef, 0xb941edf0,
    0x11000610, 0xb901edf0, 0x1cfff001, 0xb94059f0, 0x34000050, 0x1e270201,
    0x1cffef82, 0x1e222020, 0x5400016a, 0x97ffffd4, 0x34000128, 0x1e221821,
    0x1e2e1002, 0x1e213841, 0xbd401803, 0xbd4085e4, 0x1e241821, 0x1e212861,
    0xbd001801, 0xa8c17bef, 0xd65f03c0, 0x2d411905, 0xa9be3fee, 0xa90147f0,
    0xadbe9fe0, 0x3d800bf0, 0xd53b4211, 0x9000000f, 0x910001ef, 0xb94059f0,
    0x340002d0, 0xb9404e70, 0x35000290, 0xbd401267, 0xbd402670, 0x1e271a10,
    0x1cffebc7, 0x1e271a10, 0x1e2e1007, 0x1e3038f0, 0xbd402a67, 0x1e2020e8,
    0x5400014d, 0x1e3038e0, 0x1e20c000, 0x1cffeb10, 0x1e302000, 0x540000a8,
    0x1e2c1010, 0x1e2608e7, 0x1e3008e7, 0x1e273842, 0xd51b4211, 0x3dc00bf0,
    0xacc19fe0, 0xa94147f0, 0xa8c23fee, 0x14000000, 0xa9bf7be1, 0x94000000,
    0xf94003e2, 0xaa1303e0, 0xaa1403e1, 0x94000004, 0xf94007fe, 0x910043ff,
    0xd65f03c0, 0xf81f0ffe, 0x2a1f03e3, 0x9400022f, 0xf84107fe, 0x35001788,
    0x9000000f, 0x910001ef, 0xb94059f0, 0x34001710, 0xf9405810, 0x9257fa10,
    0x580016ce, 0xeb0e021f, 0x54001840, 0x580016ae, 0xeb0e021f, 0x540017e0,
    0x39416c10, 0x12000e0e, 0x710021df, 0x54001588, 0x12000610, 0x35001550,
    0xb940b010, 0x18001dee, 0x6b0e021f, 0x540004c0, 0x18001dae, 0x6b0e021f,
    0x54000460, 0x18001d6e, 0x6b0e021f, 0x54000400, 0x18001d2e, 0x6b0e021f,
    0x540003a0, 0x18001cee, 0x6b0e021f, 0x54000340, 0x18001cae, 0x6b0e021f,
    0x540002e0, 0x18001c6e, 0x6b0e021f, 0x54000280, 0x18001c2e, 0x6b0e021f,
    0x54000220, 0xf9405810, 0x58001bce, 0xeb0e021f, 0x54000160, 0x58001bae,
    0xeb0e021f, 0x54000080, 0x58001b8e, 0xeb0e021f, 0x540010e1, 0x79417010,
    0x7100c21f, 0x54001081, 0x14000003, 0x3942e010, 0x35001030, 0x2a1f03eb,
    0x2d4a0400, 0x1e202008, 0x54000fad, 0x1e202028, 0x54000f6d, 0xf9406030,
    0xb4000f30, 0x2d450e02, 0x1e222000, 0x54000ec1, 0x1e232020, 0x54000e81,
    0xbd421044, 0xbd421445, 0x1e202080, 0x54000e01, 0x1e2120a0, 0x54000dc1,
    0xb9404c30, 0x35000d90, 0xbd402422, 0xbd401023, 0x1e202068, 0x54000d0d,
    0x1e231842, 0xbd4059e4, 0x1e243845, 0x1e20c0a5, 0x1cffdca6, 0x1e2408c6,
    0x1e2620a0, 0x54000c08, 0xf9406031, 0x2d451223, 0x1e241863, 0x1e231842,
    0x1e202048, 0x54000b4d, 0x1e2e1003, 0x1e232040, 0x5400028c, 0x54000aca,
    0x1e221863, 0x1e230824, 0xbd021444, 0x1e2c1005, 0x1e213884, 0x1e250884,
    0xbd402826, 0x1e2108c6, 0x1e2308c6, 0x1f0510c4, 0xbd421c45, 0x1e252884,
    0xbd021c44, 0x3500090b, 0xd2801c90, 0xd2800209, 0xd280040a, 0x14000022,
    0x350001cb, 0x1e204043, 0x1e230804, 0xbd021044, 0x1e203884, 0x1e2c1005,
    0x1e250884, 0xbd421845, 0x1e2438a5, 0xbd021845, 0xd2801c10, 0xd2800409,
    0xd280020a, 0x14000014, 0xbd405000, 0xbd421044, 0x1e242000, 0x54000641,
    0x1e2e1003, 0x1e233842, 0xbd402a23, 0x1e230842, 0x1e2c1003, 0x1e230842,
    0x1e222884, 0xbd021044, 0x3942c810, 0x7101321f, 0x540004e1, 0xbd421844,
    0x1e223884, 0xbd021844, 0x14000023, 0x5280006e, 0xd280310d, 0x3943c40c,
    0x38ed6831, 0x6b0c023f, 0x54000322, 0xbc706840, 0x8b0a0211, 0xbc716841,
    0x1e203821, 0x1e2c1002, 0x1e204064, 0x1e2e1005, 0x1e253884, 0x1e220884,
    0x1e210884, 0x1e243800, 0xbc306840, 0x8b090211, 0xbc716840, 0x1e243800,
    0xbc316840, 0x8b0a0211, 0xbc716840, 0x1e242800, 0xbc316840, 0x9100c211,
    0xbc716840, 0x1e242800, 0xbc316840, 0x910005ad, 0x91010210, 0x710005ce,
    0x54fffc41, 0xd65f03c0, 0x5f4c5f50, 0x00003030, 0x5f525f50, 0x00003030,
    0x69435f50, 0x656c6372, 0x6e495f4e, 0x5f74754f, 0x746f6f52, 0x656e6150,
    0x44f00000, 0x44870000, 0x41f00000, 0x41f00000, 0xf9400c11, 0xb4fffe11,
    0xf9405a30, 0x58fffe6e, 0xeb0e021f, 0x54fffd81, 0xb940ba30, 0x3942d40d,
    0x53103dad, 0x52860bee, 0x2a0d01ce, 0x6b0e021f, 0x54fffca1, 0xf9400e31,
    0xb4fffc71, 0xf9405a30, 0x58fffd0e, 0xeb0e021f, 0x54fffbe1, 0xb940ba30,
    0x3942d40d, 0x53185dad, 0x5280060e, 0x2a0d01ce, 0x6b0e021f, 0x54fffb01,
    0xf9402a30, 0x58fffc6e, 0xeb0e021f, 0x54fffa81, 0xf9400e31, 0xb4fffa51,
    0xf9405a30, 0x58fffb2e, 0xeb0e021f, 0x54fff9c1, 0x3942e230, 0x35fff990,
    0xf9402a30, 0x58fffaae, 0xeb0e021f, 0x54fff901, 0xf9406031, 0xb4fff8d1,
    0xf9401630, 0xeb0e021f, 0x54fff861, 0xbd405401, 0xbd402e22, 0x1e222020,
    0x54fff7e1, 0xbd421442, 0x1e222020, 0x54fff781, 0x5280002b, 0x17ffff4d,
    0x47425f50, 0x67425f50, 0x69465f50, 0x61505f50, 0x6f445f50, 0x6f435f50,
    0x6c415f50, 0x74535f50, 0x65545f50, 0x30305f78, 0x61425f50, 0x305f6573,
    0x61465f50, 0x305f6564, 0x2a1f03e8, 0xf940580e, 0x5800100f, 0xeb0f01df,
    0x54000421, 0xb940b80e, 0x5286060f, 0x6b0f01df, 0x540003a1, 0xf940280e,
    0x58000f8f, 0xeb0f01df, 0x54000321, 0xf9400c11, 0xb40002f1, 0xf9402a2e,
    0x58000f0f, 0xeb0f01df, 0x54000261, 0xf9401411, 0x9100800e, 0xeb0e023f,
    0x540001e0, 0xb40001d1, 0xd1002231, 0xf9405a2e, 0x58000d4f, 0xeb0f01df,
    0x54000121, 0xb940ba2e, 0x5286060f, 0x6b0f01df, 0x540000a1, 0xf9402a2e,
    0x58000d0f, 0xeb0f01df, 0x1a9f17e8, 0xd65f03c0, 0xa9bd7be8, 0xa9013fee,
    0xa90247f0, 0xd53b4210, 0x9000000f, 0x910001ef, 0xb94059f1, 0x340001d1,
    0x9109d1f1, 0xb9400231, 0x34000111, 0xb940a9f0, 0x4b110210, 0x7100121f,
    0x54000088, 0x52800030, 0x39007450, 0x14000004, 0x97ffffc8, 0x34000048,
    0x32000063, 0xd51b4210, 0xa94247f0, 0xa9413fee, 0xa8c37be8, 0xfc1b0fe8,
    0x14000000, 0xa9bc7be8, 0xa9013fee, 0xa90247f0, 0xf9001bed, 0xadbf0fe2,
    0xadbf07e0, 0xd10043ff, 0xbd0003e3, 0xd53b420d, 0x9000000f, 0x910001ef,
    0xb94059f1, 0x34000531, 0xb94101f0, 0x11000610, 0xb90101f0, 0x97ffffaf,
    0x34000488, 0x9000000f, 0x910001ef, 0xb94105f0, 0x11000610, 0xb90105f0,
    0x1c0006a3, 0xbd0003e3, 0x1400001c, 0x9000000f, 0x910001ef, 0xb94059f0,
    0x34000310, 0xb94059f0, 0x340002d0, 0x1cffb920, 0x1e270201, 0x1e202020,
    0x5400024a, 0x97fffe20, 0x1e211800, 0x1e2e1001, 0x1e213800, 0x1c000461,
    0x36000148, 0x1f010c03, 0x9000000f, 0x910001ef, 0xbd4081e2, 0x1e2f1004,
    0x1e240842, 0x1e222863, 0xbd0003e3, 0x14000003, 0x1f018c03, 0xbd0003e3,
    0xd51b420d, 0xbd4003e3, 0x910043ff, 0xacc107e0, 0xacc10fe2, 0xf9401bed,
    0xa94247f0, 0xa9413fee, 0xa8c47be8, 0x53067d4a, 0x14000000, 0xd503201f,
    0x6e495f4e, 0x5f74754f, 0x6c415f4e, 0x5f6e6769, 0x41f00000, 0x41f00000,
    0x44f00000, 0x44870000, 0x44e24000, 0x42c80000, 0x44070000, 0x461c4000,
    0xa9bf7be0, 0x94000004, 0xa8c17be0, 0x39442808, 0x14000000, 0xa9bc37e8,
    0xa9013fee, 0xa90247f0, 0xa9037be0, 0xd53b420d, 0xf940000e, 0x9000000f,
    0x910001ef, 0xeb0f01df, 0x54000b41, 0xf940580e, 0x58000bcf, 0xeb0f01df,
    0x54000ac1, 0xb940b80e, 0x5286260f, 0x6b0f01df, 0x54000a41, 0xf940280e,
    0x58000c8f, 0xeb0f01df, 0x540009c1, 0xf9400c11, 0xb4000991, 0xf9405a2e,
    0x58000a4f, 0xeb0f01df, 0x54000901, 0xb940ba2e, 0x5286260f, 0x6b0f01df,
    0x54000881, 0xf9402a2e, 0x58000b0f, 0xeb0f01df, 0x54000801, 0xf9400e31,
    0xb40007d1, 0xf9405a2e, 0x580008cf, 0xeb0f01df, 0x54000741, 0xb940ba2e,
    0x5286260f, 0x6b0f01df, 0x540006c1, 0xf9402a2e, 0x5800094f, 0xeb0f01df,
    0x54000641, 0xf9400e31, 0xb4000611, 0xf9405a2e, 0x5800074f, 0xeb0f01df,
    0x54000120, 0x5800072f, 0xeb0f01df, 0x54000521, 0x3942e22e, 0x350004ee,
    0xf9400e31, 0xb40004b1, 0x14000009, 0x3942e22e, 0x3500044e, 0xf9400e31,
    0xb4000411, 0xf9405a2e, 0x5800060f, 0xeb0f01df, 0x54000260, 0xf9405a2e,
    0x5800054f, 0xeb0f01df, 0x54000301, 0xb940ba2e, 0x5280060f, 0x6b0f01df,
    0x54000281, 0xf9402a2e, 0x5800058f, 0xeb0f01df, 0x54000201, 0xf9400e31,
    0xb40001d1, 0xf9405a2e, 0x580003cf, 0xeb0f01df, 0x54000141, 0xf9402a2e,
    0x5800040f, 0xeb0f01df, 0x540000c1, 0x9000000f, 0x910001ef, 0xf94055f0,
    0x9100e1ef, 0xc89ffdf0, 0xd51b420d, 0xa9437be0, 0xa94247f0, 0xa9413fee,
    0xa8c437e8, 0xd65f03c0, 0x61425f57, 0x5f4c6573, 0x63535f4e, 0x5f656c61,
    0x61565f4e, 0x5f64696c, 0x74425f4c, 0x30305f6e, 0x74425f4c, 0x31305f6e,
    0x6f4c5f4e, 0x305f706f, 0x6f525f4e, 0x0000746f, 0x43d20000, 0x42f00000,
    0x41f00000, 0x42200000, 0x41200000, 0x42d80000, 0x41f00000, 0x41f00000,
    0xa9bf7be1, 0x94000000, 0xf94003e2, 0xd1010042, 0xaa1303e0, 0xaa1403e1,
    0x52800023, 0x94000003, 0xa8c17be1, 0xd65f03c0, 0x9000000f, 0x910001ef,
    0xb94059ee, 0x3400324e, 0xb94059ee, 0x3400320e, 0x1e2701c0, 0x1cffa0e1,
    0x1e212000, 0x54003180, 0xf9406030, 0xb4003150, 0xf9401a11, 0xb4003111,
    0xb940022e, 0x1800312d, 0x6b0d01df, 0x54000560, 0x180030ed, 0x6b0d01df,
    0x54000081, 0x3940122e, 0x340004ce, 0x1400017e, 0xf940022e, 0x5800302d,
    0xeb0d01df, 0x54000121, 0xb9400a2e, 0x18002fed, 0x6b0d01df, 0x54002ec1,
    0x79401a2e, 0x710195df, 0x54000340, 0x14000172, 0x58002f2d, 0xeb0d01df,
    0x54000121, 0xb9400a2e, 0x18002eed, 0x6b0d01df, 0x54002d61, 0x79401a2e,
    0x7101d1df, 0x540001e0, 0x14000167, 0x58002e2d, 0xeb0d01df, 0x54002c81,
    0xf940062e, 0x58002ded, 0xeb0d01df, 0x54002c01, 0xb940122e, 0x18002dad,
    0x6b0d01df, 0x54002b81, 0x3940522e, 0x35002b4e, 0xf940160e, 0x58002d0d,
    0xeb0d01df, 0x54002a81, 0xf940580a, 0x10002ce9, 0x5280024b, 0xa8c1352c,
    0x8a0d014e, 0xeb0c01df, 0x54000080, 0x5100056b, 0x35ffff6b, 0x1400014a,
    0xb9404c2e, 0x3500290e, 0xb940482e, 0x52b7f00d, 0x6b0d01df, 0x54002881,
    0xf940202e, 0x920079ce, 0xb500282e, 0xbd401020, 0xbd402421, 0x1e202008,
    0x540027ad, 0x1e202028, 0x5400276d, 0x1e201822, 0xbd4059e3, 0x1e233842,
    0x1e20c042, 0x1cff969e, 0x1e3e0863, 0x1e232040, 0x54002668, 0xd280000b,
    0xf86b684c, 0x9100402a, 0xf86b694d, 0xeb0d019f, 0x540025a1, 0x9100216b,
    0xf101017f, 0x54ffff21, 0xd280000b, 0x91010049, 0x9102002a, 0xf86b692c,
    0xf86b694d, 0xeb0d019f, 0x54002461, 0x9100216b, 0xf100c17f, 0x54ffff41,
    0xbd404442, 0x1e202048, 0x540023a1, 0xbd405042, 0x1e202048, 0x54002341,
    0xbd406042, 0x1e202048, 0x540022e1, 0xbd406442, 0x1e202048, 0x54002281,
    0xbd404044, 0xbd405445, 0xbd404c46, 0xbd405c47, 0xbd406c5d, 0x1e202088,
    0x540021a0, 0x1e2020a8, 0x54002160, 0x1e2023a8, 0x5400212a, 0x1e2143bd,
    0x1e201bba, 0x1e211bbb, 0x2d456618, 0x1e2c101f, 0x1e3f0b18, 0x1e3f0b39,
    0xbd40183c, 0x1e3a0b9c, 0xbd40283d, 0x1e3b0bbd, 0x1e3c3b54, 0x1e383a94,
    0x1e3c2b55, 0x1e383ab5, 0x1e3d3b76, 0x1e393ad6, 0x1e3d2b77, 0x1e393af7,
    0x1e2703ff, 0x1e3f4a94, 0x1e3f4ab5, 0x1e3f4ad6, 0x1e3f4af7, 0x2d4a0400,
    0xbd421842, 0xbd421c43, 0x35000103, 0xbd42105c, 0xbd42145d, 0x1e202380,
    0x54001d21, 0x1e2123a0, 0x54001ce1, 0x14000024, 0xbd42105c, 0xbd42145d,
    0x1e2c101f, 0x1e3f081e, 0x1e3e2380, 0x54001c01, 0x1e3f083e, 0x1e3e23a0,
    0x54001ba1, 0x1e202048, 0x54001b61, 0x1e202068, 0x54001b21, 0x39416c0e,
    0x120005cd, 0x71000dbf, 0x54001aa0, 0x1e2703e2, 0x3500008d, 0x1e3f0802,
    0x1e214042, 0x14000004, 0x710009bf, 0x54000041, 0x1e214002, 0x53020dcd,
    0x71000dbf, 0x54001940, 0x1e2703e3, 0x3500006d, 0x1e3f0823, 0x14000004,
    0x710009bf, 0x54000041, 0x1e204023, 0x1f021890, 0x1e202840, 0x1f001891,
    0x1e315a1c, 0x1e314a11, 0x1e204390, 0x1f031cb2, 0x1e213861, 0x1f011cb3,
    0x1e335a5c, 0x1e334a53, 0x1e204392, 0x1c00195f, 0x1e20c21c, 0x1e3f2380,
    0x54001662, 0x1e20c23c, 0x1e3f2380, 0x54001602, 0x1e20c25c, 0x1e3f2380,
    0x540015a2, 0x1e20c27c, 0x1e3f2380, 0x54001542, 0x1e352a9c, 0x1e372add,
    0x1e3d2b9c, 0x1e3f2380, 0x540014a2, 0x1cff845e, 0x1e3e0b1c, 0x1e3e0b3d,
    0x1e21431e, 0x1e3c2bde, 0x1e3e2200, 0x5400006c, 0x1e343a14, 0x14000002,
    0x1e204214, 0x1e3c3b1e, 0x1e3e2220, 0x5400006b, 0x1e352a35, 0x14000002,
    0x1e204235, 0x1e21433e, 0x1e3d2bde, 0x1e3e2240, 0x5400006c, 0x1e363a56,
    0x14000002, 0x1e204256, 0x1e3d3b3e, 0x1e3e2260, 0x5400006b, 0x1e372a77,
    0x14000002, 0x1e204277, 0x1e302280, 0x540000e1, 0x1e3122a0, 0x540000a1,
    0x1e3222c0, 0x54000061, 0x1e3322e0, 0x54001000, 0x35000543, 0xbd405000,
    0x1e240800, 0x1e260011, 0x37f80091, 0x1e204280, 0x1e343aa1, 0x14000003,
    0x1e2042a0, 0x1e353a81, 0x1e263800, 0x1e241800, 0x1e241821, 0xbd405402,
    0x1e250842, 0x1e260051, 0x37f80091, 0x1e2042e2, 0x1e363ae3, 0x14000003,
    0x1e2042c2, 0x1e373ac3, 0x1e273842, 0x1e251842, 0x1e251863, 0x1e20c01c,
    0x1e3f2380, 0x54000c82, 0x1e20c03c, 0x1e3f2380, 0x54000c22, 0x1e20c05c,
    0x1e3f2380, 0x54000bc2, 0x1e20c07c, 0x1e3f2380, 0x54000b62, 0xbd021041,
    0xbd021443, 0xbd021840, 0xbd021c42, 0x14000056, 0x1e303a20, 0x1e323a61,
    0x1e202008, 0x540003cd, 0x1e202028, 0x5400038d, 0x1e343aa2, 0x1e363ae3,
    0x1e201842, 0x1e211863, 0x1e3038c0, 0x1e3238e1, 0x1f025000, 0x1f035821,
    0x1e220884, 0x1e2308a5, 0x1e20c09c, 0x1e3f2380, 0x54000862, 0x1e20c0bc,
    0x1e3f2380, 0x54000802, 0x1e20c01c, 0x1e3f2380, 0x540007a2, 0x1e20c03c,
    0x1e3f2380, 0x54000742, 0xbd004044, 0xbd005445, 0xbd004c40, 0xbd005c41,
    0x14000035, 0x1e343aa0, 0x1e363ae1, 0x1e20c082, 0x1e20c0a3, 0x1e221800,
    0x1e231821, 0x1e2c101c, 0x1e3c0800, 0x1e3c0821, 0xb9405011, 0x36f80051,
    0x1e214000, 0xb9405411, 0x36f80051, 0x1e214021, 0x1e352a82, 0x1e372ac3,
    0x1e3c0842, 0x1e3c0863, 0x39416c0e, 0x120005cd, 0x340000ed, 0x1e20401d,
    0x710009bf, 0x54000041, 0x1e2143bd, 0x1e3d089d, 0x1e3d3842, 0x53020dcd,
    0x340000ed, 0x1e21403d, 0x710009bf, 0x54000041, 0x1e2143bd, 0x1e3d08bd,
    0x1e3d3863, 0x1e20c01c, 0x1e3f2380, 0x540001c2, 0x1e20c03c, 0x1e3f2380,
    0x54000162, 0x1e20c05c, 0x1e3f2380, 0x54000102, 0x1e20c07c, 0x1e3f2380,
    0x540000a2, 0xbd021040, 0xbd021441, 0xbd004c42, 0xbd005c43, 0x52800028,
    0xd65f03c0, 0x2a1f03e8, 0xd65f03c0, 0xd503201f, 0x65706957, 0x65646146,
    0x65646956, 0x6d61676f, 0x64614665, 0x7069574c, 0x6d695465, 0x69644565,
    0x756f6c43, 0x6c734964, 0x57646e61, 0x44657069, 0x6d616572, 0x44f00000,
    0x44870000, 0x7f800000, 0x61425f50, 0x005f6573, 0xffffffff, 0x00ffffff,
    0x61425f50, 0x005f6b63, 0xffffffff, 0x00ffffff, 0x61465f50, 0x005f6564,
    0xffffffff, 0x00ffffff, 0x67425f50, 0x0000005f, 0xffffffff, 0x000000ff,
    0x47425f50, 0x0000005f, 0xffffffff, 0x000000ff, 0x69575f50, 0x00006570,
    0xffffffff, 0x0000ffff, 0x754f5f50, 0x00000074, 0xffffffff, 0x000000ff,
    0x70555f50, 0x0000005f, 0xffffffff, 0x000000ff, 0x6f445f50, 0x005f6e77,
    0xffffffff, 0x00ffffff, 0x61505f50, 0x72657474, 0xffffffff, 0xffffffff,
    0x5f4c5f50, 0x00000000, 0xffffffff, 0x00000000, 0x5f525f50, 0x00000000,
    0xffffffff, 0x00000000, 0x5f545f50, 0x00000000, 0xffffffff, 0x00000000,
    0x5f425f50, 0x00000000, 0xffffffff, 0x00000000, 0x4e4c5f50, 0x616d726f,
    0xffffffff, 0xffffffff, 0x4e525f50, 0x616d726f, 0xffffffff, 0xffffffff,
    0x4e545f50, 0x616d726f, 0xffffffff, 0xffffffff, 0x4e425f50, 0x616d726f,
    0xffffffff, 0xffffffff,
]
symbols = {'_dm_view_area': 1156, '_dm_view_backdrop': 2260, '_dm_view_backdrop_call': 2224, '_dm_view_cache': 136, '_dm_view_capture': 932, '_dm_view_clip': 740, '_dm_view_create': 1048, '_dm_view_footer_match': 3368, '_dm_view_footer_recalc': 3520, '_dm_view_footer_y': 3628, '_dm_view_keyboard_frame': 1732, '_dm_view_keyboard_window': 3956, '_dm_view_keyboard_window_call': 3936, '_dm_view_layout': 1508, '_dm_view_matrix': 0, '_dm_view_near_xy': 1356, '_dm_view_near_y': 1296, '_dm_view_panel_projection': 1948, '_dm_view_scissor': 804, '_dm_view_scissor_origin': 2076, '_dm_view_sphere': 1416, '_dm_view_touch_page': 1764, '_dm_view_transition': 4504, '_dm_view_transition_fast_call': 4464, '_dm_view_ui_override': 292, '_dm_view_ui_projection': 1928, '_dm_view_units': 1260}
relocations = [(4, 3, '_dm_view_state'), (8, 4, '_dm_view_state'), (132, 2, '_dm_return_037e5978'), (144, 3, '_dm_view_state'), (148, 4, '_dm_view_state'), (180, 3, '_dm_code_04a65608'), (184, 4, '_dm_code_04a65608'), (212, 3, '_dm_view_state'), (216, 4, '_dm_view_state'), (312, 3, '_dm_view_state'), (316, 4, '_dm_view_state'), (488, 3, '_dm_view_state'), (492, 4, '_dm_view_state'), (740, 3, '_dm_view_state'), (744, 4, '_dm_view_state'), (800, 2, '_dm_return_0031d44b4'), (820, 3, '_dm_view_state'), (824, 4, '_dm_view_state'), (928, 2, '_dm_return_03a308f0'), (940, 3, '_dm_view_state'), (944, 4, '_dm_view_state'), (1044, 2, '_dm_return_03a2eac0'), (1052, 3, '_dm_view_state'), (1056, 4, '_dm_view_state'), (1152, 2, '_dm_return_013a29a8'), (1164, 3, '_dm_view_state'), (1168, 4, '_dm_view_state'), (1268, 3, '_dm_view_state'), (1272, 4, '_dm_view_state'), (1292, 2, '_dm_return_01462bb8'), (1300, 3, '_dm_view_state'), (1304, 4, '_dm_view_state'), (1352, 2, '_dm_return_037e5a50'), (1360, 3, '_dm_view_state'), (1364, 4, '_dm_view_state'), (1412, 2, '_dm_return_037e5a80'), (1420, 3, '_dm_view_state'), (1424, 4, '_dm_view_state'), (1484, 2, '_dm_return_013a37c8'), (1532, 3, '_dm_view_state'), (1536, 4, '_dm_view_state'), (1692, 2, '_dm_return_00268ee4'), (1760, 2, '_dm_return_03268180'), (1784, 3, '_dm_code_049adc80'), (1788, 4, '_dm_code_049adc80'), (1828, 3, '_dm_view_state'), (1832, 4, '_dm_view_state'), (1952, 3, '_dm_view_state'), (1956, 4, '_dm_view_state'), (1980, 3, '_dm_view_state'), (1984, 4, '_dm_view_state'), (2100, 3, '_dm_view_state'), (2104, 4, '_dm_view_state'), (2220, 2, '_dm_return_03a30988'), (2228, 2, '_dm_code_00264a10'), (2280, 3, '_dm_view_state'), (2284, 4, '_dm_view_state'), (3536, 3, '_dm_view_state'), (3540, 4, '_dm_view_state'), (3624, 2, '_dm_return_0027d4c4'), (3664, 3, '_dm_view_state'), (3668, 4, '_dm_view_state'), (3700, 3, '_dm_view_state'), (3704, 4, '_dm_view_state'), (3732, 3, '_dm_view_state'), (3736, 4, '_dm_view_state'), (3800, 3, '_dm_view_state'), (3804, 4, '_dm_view_state'), (3880, 2, '_dm_return_0027d7c0'), (3952, 2, '_dm_return_0029a18c'), (3980, 3, '_dm_code_0474de58'), (3984, 4, '_dm_code_0474de58'), (4332, 3, '_dm_view_state'), (4336, 4, '_dm_view_state'), (4468, 2, '_dm_code_00265220'), (4504, 3, '_dm_view_state'), (4508, 4, '_dm_view_state')]
# ==== END GENERATED VIEW CODE ====

def relocated_words(words, relocations, symbols, address, state):
    """Resolve the adapter's ARM64 relocations; _dm_view_state becomes the frame step page."""
    result = list(words)
    for offset, kind, name in relocations:
        assert offset % 4 == 0 and 0 <= offset < 4 * len(result), 'adapter relocation outside code'
        pc = address + offset; word = result[offset // 4]
        if name == '_dm_view_state': target = state
        elif name.startswith('_dm_return_'): target = int(name[len('_dm_return_'):], 16)
        elif name.startswith('_dm_code_'): target = int(name[len('_dm_code_'):], 16)
        elif name in symbols: target = address + symbols[name]
        else: raise ValueError('Unknown adapter relocation: ' + name)
        if kind == 2:
            assert word & 0x7c000000 == 0x14000000
            result[offset//4] = (word & 0xfc000000) | (B(pc, target) & 0x3ffffff)
        elif kind == 3:
            assert word & 0x9f000000 == 0x90000000
            result[offset//4] = ADRP(word & 31, pc, target)
        elif kind == 4:
            assert word & 0xffc00000 == 0x91000000
            result[offset//4] = (word & ~(0xfff << 10)) | ((target & 0xfff) << 10)
        else: raise ValueError('Unknown adapter relocation kind')
    return result


# Adapter sites, keyed by the 3.0.3 main build ID. 0x265140 is absent: the
# chained bit 6 stub owns that site (one rewrite site per address).
_view_sites = [
    (0x4a65660, "68597e0300000000"),
    (0x474de58 + 21*8, struct.pack("<Q", 0x29a17c).hex()),
    (0x269134, "000d40bd602a00bd001140bd08710091682603a9602e00bd"),
]
_view_hooks = [(0x283e9c,"e184ff97","_dm_view_transition_fast_call",True),
        (0x29a188,"08284439","_dm_view_keyboard_window_call",False),
        (0x27d4c0,"e80f1bfc","_dm_view_footer_recalc",False),
        (0x27d7bc,"4a7d0653","_dm_view_footer_y",False),
        (0x326817c,"ffc302d1","_dm_view_keyboard_frame",False),
        (0x2af1258,"c0035fd6","_dm_view_touch_page",False),
        (0x3a30984,"0519412d","_dm_view_scissor_origin",False),
        (0x284048,"7282ff97","_dm_view_backdrop_call",True),
        (0x2840e4,"4b82ff97","_dm_view_backdrop_call",True),
        (0x268ee0,"a80e4079","_dm_view_layout",False),
        (0x5ce924,"00210091","_dm_view_ui_override",False),
        (0x31d44b0,"ff0307d1","_dm_view_clip",False),
        (0x37e5974,"0188552d","_dm_view_matrix",False),
        (0x3a308e8,"0318221e2218241e","_dm_view_scissor",False),
        (0x3a2eabc,"2219221e","_dm_view_capture",False),
        (0x13a29a4,"4039291e","_dm_view_create",False),
        (0x1126144,"800240bd","_dm_view_area",True),
        (0x1125fe4,"800240bd","_dm_view_area",True),
        (0x1462bb4,"080040b9","_dm_view_units",False),
        (0x37e5a4c,"01ac40bd","_dm_view_near_y",False),
        (0x37e5a7c,"028c552d","_dm_view_near_xy",False),
        (0x13a37b4,"0020211e00cc211ea021201ea0cd201e0008291e","_dm_view_sphere",False),
]
_view_caches = [(0x15083c,20,8,"88224039"),
        (0x2b8888,0,8,"08204039"),
        (0x5ce93c,19,8,"68224039"),
        (0x31c3074,20,8,"88224039"),
        (0x3268228,21,8,"a8224039"),
        (0x37b0eec,19,8,"68224039"),
        (0x37c1b0c,25,8,"28234039"),
        (0x37e5654,0,8,"08204039"),
        (0x38189d8,3,8,"68204039"),
        (0x3818a34,22,8,"c8224039"),
        (0x3818c70,24,8,"08234039"),
        (0x3819a08,24,8,"08234039"),
        (0x384225c,23,8,"e8224039"),
        (0x38423d8,23,8,"e8224039"),
        (0x386a888,21,8,"a8224039"),
        (0x3883a94,20,8,"88224039"),
        (0x389ebc0,21,8,"a8224039"),
        (0x3908dc8,19,8,"68224039"),
        (0x39af314,20,9,"89224039"),
        (0x39af334,20,9,"89224039"),
        (0x3a77ac4,27,8,"68234039"),
        (0x3a789d4,24,8,"08234039"),
        (0x3ab6100,21,8,"a8224039"),
        (0x3ab7190,24,8,"08234039"),
        (0x3abb650,21,8,"a8224039"),
        (0x3abc700,24,8,"08234039"),
        (0x3b2235c,26,8,"48234039"),
        (0x3b55694,20,8,"88224039"),
        (0x3db2bf0,27,8,"68234039"),
]


_size_sites = [
    # (site, the stub's items after ADRP x16 (state), the last one the site's original instruction, reason)
    (0x5c9b80, [
        0xb9405611,   # ldr w17, [x16, #0x54]   sites
        ('tbz', 17, 0, 'orig'),
        0xb9406a09,   # ldr w9, [x16, #0x68]    the window that holds every shape: its width (DM_SCREEN_ASPECT_UNION, 0 = none)
        ('cbz', 9, 'scaled'),
        0xb9406e08,   # ldr w8, [x16, #0x6c]    its height
        ('b', 'orig'),
        'scaled',
        0xb9404a11,   # ldr w17, [x16, #0x48]   the output's height (0 = 16:9)
        ('cbz', 17, 'orig'),
        0xb9406610,   # ldr w16, [x16, #0x64]   the output's width
        0x1b117d28,   # mul w8, w9, w17         height = width x the output's height / 1920 (each mode of the table at 1880x2040: 960 → 1020, 1280 → 1360, 1920 → 2040)
        0x1b107d29,   # mul w9, w9, w16         width = width x the output's width / 1920 (960 → 940, 1280 → 1253, 1920 → 1880)
        0x5280f011,   # mov w17, #1920
        0x1ad10908,   # udiv w8, w8, w17
        0x1ad10929,   # udiv w9, w9, w17
        'orig',
        0x290c2029,   # orig: stp w9, w8, [x1, #0x60]
    ], 'graphics create arg +0x60: the display size in the screen\'s shape, or the window that holds every shape (bit 0)'),
    (0x5c9b94, [
        0xb9405611,   # ldr w17, [x16, #0x54]
        ('tbz', 17, 1, 'orig'),
        0xb9404e11,   # ldr w17, [x16, #0x4c]   the layout height (0 = 16:9)
        ('cbz', 17, 'orig'),
        0xb3607e28,   # bfi x8, x17, #32, #32   1280 x the layout height
        'orig',
        0xf9001028,   # orig: str x8, [x1, #0x20]
    ], 'graphics create arg +0x20: 1280 x the layout height (bit 1)'),
    (0x5cdd74, [
        0xb9405611,   # ldr w17, [x16, #0x54]
        ('tbz', 17, 2, 'orig'),
        0xb9406a09,   # ldr w9, [x16, #0x68]    the window that holds every shape: its width (0 = none)
        ('cbz', 9, 'scaled'),
        0xb9406e08,   # ldr w8, [x16, #0x6c]    its height
        ('b', 'orig'),
        'scaled',
        0xb9404a11,   # ldr w17, [x16, #0x48]
        ('cbz', 17, 'orig'),
        0xb9406610,   # ldr w16, [x16, #0x64]
        0x1b117d28,   # mul w8, w9, w17         height = width x the output's height / 1920
        0x1b107d29,   # mul w9, w9, w16         width = width x the output's width / 1920
        0x5280f011,   # mov w17, #1920
        0x1ad10908,   # udiv w8, w8, w17
        0x1ad10929,   # udiv w9, w9, w17
        'orig',
        0x29002149,   # orig: stp w9, w8, [x10]
    ], 'platform config slot 7: the static display size in the screen\'s shape, or the window that holds every shape (bit 2)'),
    (0x5cddd4, [
        0xb9405611,   # ldr w17, [x16, #0x54]
        ('tbz', 17, 3, 'orig'),
        0xb9404e11,   # ldr w17, [x16, #0x4c]
        ('cbz', 17, 'orig'),
        0xb9405211,   # ldr w17, [x16, #0x50]   the layout height as a float
        0xb3607e29,   # bfi x9, x17, #32, #32   1280.0 x the layout height
        'orig',
        0xf9029d09,   # orig: str x9, [x8, #0x538]
    ], 'platform config slot 8: the static layout size 1280.0 x the layout height (bit 3)'),
    (0x5cdcc8, [
        0xb9405611,   # ldr w17, [x16, #0x54]
        ('tbz', 17, 4, 'orig'),
        0xb9406a11,   # ldr w17, [x16, #0x68]   the window that holds every shape: its width (0 = none)
        ('cbz', 17, 'scaled'),
        0x2a1103e8,   # mov w8, w17             width in the low half
        0xb9406e11,   # ldr w17, [x16, #0x6c]   its height
        0xb3607e28,   # bfi x8, x17, #32, #32   width x height
        ('b', 'orig'),
        'scaled',
        0xb9404a11,   # ldr w17, [x16, #0x48]
        ('cbz', 17, 'orig'),
        0xb3607e28,   # bfi x8, x17, #32, #32   1920 x the output's height
        0xb9406610,   # ldr w16, [x16, #0x64]   the output's width (the game's own width here is 1920, so the scaled one is the output's)
        0xb3407e08,   # bfi x8, x16, #0, #32    the output's width x the output's height
        'orig',
        0xf8014028,   # orig: stur x8, [x1, #0x14]
    ], 'platform config slot 3: the arg\'s 1920x1080 in the screen\'s shape, or the window that holds every shape (bit 4)'),
]

# The HUD at the taller screen's edges: duo_anchor.c, compiled by clang to position-independent code without data (-O2 -ffreestanding -fno-builtin -fno-stack-protector
# -fno-jump-tables -fno-asynchronous-unwind-tables; the words of its __text, duo_calc at _duo_calc). nn::ui2d::Pane::Calculate (main+0x27d4c0, vtable main+0x474d1f8 slot 19)
# calls CalculateGlobalMatrix (main+0x27d74c) when the pane or a parent changed and returns to main+0x27d570, before the children's Calculate (vtable +0x98): the stub there
# calls duo_calc(pane, state + 0x80, nn::ui2d::Pane::DrawSelf) while the output's height is set (bit 9 of the sites). x0..x18 and x30 are dead there (the function reloads
# x30 from its frame), d8 is callee-saved
_duo_anchor = '2d4040261e2020c8528cccc872a7f0c81e2701001e200600540020adf9400c08bd4070022d4a10031e2208601e2288611e2020081e204c20bd4084051e2508811e2588871e2020281e214ce74ea31c71b400012852800609aa0803eaf9400d4bb400008baa0b03ea7100052954ffff81bd405151b940282a5290000972a89da91e2701211e2122201e2e10011e2f10121e21ae41528cccc972a7f0c91e2701321e3222005400066d52a886891e2701321e320a101e2118f252a844091e2701331e332a531e3322005400054df94014099100800beb0b013f540004c1f9400009f9405529eb02013f54000440bd4010331e3308331e332000540003cb1e211a311e211813529999a972a7f1891e2701341e340a31bd4018341e340834bd407c151e20c2b552a844091e2701361e360836bd408c171e20c2f71e3122601e34c4e21e3696a01e3646e0540001451e321a071e270842bd0070021e2708a5bd008405bd4000271e2020e854001620140000044ea61cc71e2020e8540015a0f940580b52803e89d28be9acf2ace84cf2cc29acf2ed6e6ceb0c017f540001ac528be9cc72a00a4ceb0c017f540002e0d28beae9f2ac2849f2ccae69f2ebe989eb09017f5400024152802e091400000fd28be9ccf2ace84cf2cc29acf2ed6e6ceb0c017f54000120d28be989f2ae8849f2c9cdc9f2ed8da9eb09017f54000081b900302a52803f09b829682ab94030294b09014b7100013f7a4319621a9f27e9b941f42b4b0b014a7100017f7a4519421a9f27eab4000fe8f9400d0bb4000fab1e2108c6bd4014271e2108e752b8590b1e2701701e3008301e3c10111f1140e71e2c1010aa0003ebbd408d71bd405572bd4085731e330a541e338a521e2022881e324e921f1046511e27222054000d24f9400d6bb5fffeab1e2208671e2288621e2020e81e274c471e2508821e2588831e2020481e224c64bd4010221e2208221e2220e0540000abbd4014231e2308231e23208054000aeaf940000bf940556b52a8500c1e2701831e230823eb02017f540000811e2320e01e235488540009a45280060b14000004aa0c03e87100056b54000500f9400d0cb400034cbd4071042d4a1d051e2408b01e2488a41e2022081e304c84bd4085051e2508f01e2588e51e2022081e304ca51e222080540000abbd4014271e2708271e2720a054fffd6af9400108f9405508eb02011f540006211e2320801e2354a854fffc841400002d2d4611031e2408841f0310635293334872a7e3281e2701041e2408421e2a10041e2420601e22d4005400010b140000215293334872a7e3281e2701031e2308421e2220005400036abd407c001e20c00052a879081e2701021e2208221e22200052a870e81e27010052a86cc81e2701021e20ac401e200821bd408c001e2020082a0a01281a8853e81e20c0021e2120405400010b370000e81e2140c11e2020081e21ccc11e212800bd008c00d65f03c0d65f03c0'
_duo_calc = 0x0
_pane_draw_self = 0x27e2c8   # nn::ui2d::Pane::DrawSelf (vtable main+0x474d1f8 slot 21, empty): the game's null panes, alignments, captures and parts keep it
_tanf_plt, _atanf_plt = 0x3f03330, 0x3f03360   # main's PLT stubs of the SDK's tanf, atanf


def _emit_stub(here, emit, items):
    """Assemble a stub whose branches name a label instead of a word count.

    An item is an instruction word, a label (a str, at the instruction after it), or one of
    ('adrp', rt, target), ('b', target), ('bl', target), ('cbz', rt, label), ('tbz', rt, bit, label),
    ('tbnz', rt, bit, label) and ('b.gt', label); a ('b', label) / ('bl', label) names a label of this
    stub as well as an absolute address. The branch targets come from the stub's own layout, so
    inserting an instruction cannot leave one pointing at the wrong place; a stub that names no
    label is emitted as it stands."""
    label, n = {}, 0
    for it in items:
        if isinstance(it, str): label[it] = n
        else: n += 1
    base, idx = here(), 0
    for it in items:
        if isinstance(it, str): continue
        at = base + 4 * idx
        if isinstance(it, tuple):
            k = it[0]
            if k == 'adrp': emit(ADRP(it[1], at, it[2]))
            elif k == 'b': emit(B(at, it[1] if isinstance(it[1], int) else base + 4 * label[it[1]]))
            elif k == 'bl': emit(BL(at, it[1] if isinstance(it[1], int) else base + 4 * label[it[1]]))
            elif k == 'cbz': emit(CBZ(it[1], at, base + 4 * label[it[2]]))
            elif k == 'tbz': emit(TBZ(it[1], it[2], at, base + 4 * label[it[3]]))
            elif k == 'tbnz': emit(TBNZ(it[1], it[2], at, base + 4 * label[it[3]]))
            elif k == 'b.gt': emit(BCOND(12, at, base + 4 * label[it[1]]))
            elif k == 'b.eq': emit(BCOND(0, at, base + 4 * label[it[1]]))
            elif k == 'b.ne': emit(BCOND(1, at, base + 4 * label[it[1]]))
            else: raise ValueError('stub item ' + k)
        else: emit(it)
        idx += 1


def screen_shape(ctx):
    here, emit, site, put, STATE = ctx.here, ctx.emit, ctx.site, ctx.put, ctx.state

    # view.s must match the generated words. The adapter shares the frame step
    # state page: no VIEW table, no VIEW_STATE_OFF, no host-managed state.
    assert hashlib.sha256(Path(__file__).with_name('view.s').read_bytes()).hexdigest() == source_sha256, \
        'regenerate view stubs after editing view.s'
    view_base = here()
    for w in relocated_words(words, relocations, symbols, view_base, STATE):
        emit(w)
    for at, ws, why in _size_sites:
        site(at, struct.pack('<I', ws[-1]).hex())
        start = here()
        _emit_stub(here, emit, [('adrp', 16, STATE)] + list(ws) + [('b', at + 4)])
        put(at, [B(at, start)], why)
    # The taller picture costs memory the game's fixed heap does not have: the display's capture buffers and layers grow with its height (1880 x 2040 against
    # 1920 x 1080), and an allocation in the render path (main+0x37c6a10) fails. The size table at main+0x404d658 (cSys) gives 168.9 MB; +32 MB (200.9) holds the
    # picture's buffers
    site(0x404d658, '00f08d0a')
    put(0x404d658, [0x0c8df000], 'the fixed heap: 200.9 MB, room for the taller picture\'s capture buffers')
    # The capture manager (main+0x3848e10) keeps the object its lookup (main+0x3867170) returns at [x22+0xa0]; when one of the three layer-table comparisons
    # matches, it destroys the object and clears the field (0x3849768..0x3849774), and the frame reads the field twice afterwards (0x38497c0, 0x38497dc). At 0.92
    # the comparison matches once, on the frame the display's capture is rebuilt, and the second read takes the null (0x38497e0, fault address 0x85). The branch to
    # 0x38497a8 is the path a frame without a match takes, which keeps the object the reads expect: the destroy is not taken
    site(0x3849768, 'e00314aa')
    put(0x3849768, [B(0x3849768, 0x38497a8)], 'capture manager: keep the object the destroy path clears before reading it (taller layouts)')
    # Every frame main+0x1527ebc picks the resolution table's mode (3, 1920x1080, in the console mode; 1, 1280x720, handheld) into [main+0x512e2e0] / +0x2e4, divides the
    # entry by the framebuffer's size ([main+0x59ea928] +0x3a8 / +0x3ac) into the 3D views' render scale (+0x4c8 / +0x4cc), and sets the display buffer's crop
    # ([main+0x59e77d8] +0x50, +0x4c..+0x58) to the entry: the presented picture was cropped back to the top 1920x1080 of the 1920x1344 window. The two loads of the
    # entry (main+0x1527f00, main+0x1527f2c) take the screen's shape: the entry's width and height each scaled from the game's 1920-wide value by the output's
    # width and height in integers (1920 x 2040 / 1920 exactly; a float product truncated to one less). Bit 7 of the sites. s4.., w8 and x16 / x17 are free there
    # (w9 is not: site 2's function keeps x9 in it, w10 holds 1 for main+0x1527f50, and x11 is the table's base for the add after each site)
    # The first read of the state page in the frame also applies a shape the host changed while the game ran (loader.c shape_apply): the host writes
    # the new fields to the single request record (+0x200, its sequence there; +0x21c holds the sequence this frame's copy last applied) and the frame
    # copies them here, before any stub of the frame reads them. A change landing between the reads of a frame mixed two shapes in it (a cleared
    # 1880x880 strip of a 1920x880 target at a turn), and the present cut the new rectangle from the frame rendered at the old one. The copy is a dmb
    # away from the host's release: the record is complete before the sequence it reads, and a request that arrives during the copy keeps its own
    # sequence and is applied whole on the next frame. The live fields below (+0x48..+0x64) remain the consumers: every size stub, view.s and
    # hle_touch reads them.
    _shape_commit = [
        ('adrp', 16, STATE),
        0xb942020f,             # ldr w15, [x16, #0x200]  the shape request's sequence, first read (0 = none)
        ('cbz', 15, 'shape_done'),
        ('tbnz', 15, 0, 'shape_done'),   # odd: the host is writing the record; this frame keeps the live shape
        0xd5033bbf,             # dmb ish                 the record's fields are the ones sequence w15 belongs to
        0xb9421e0e,             # ldr w14, [x16, #0x21c]  the sequence this copy last applied
        0x4b0e01ed,             # sub w13, w15, w14
        ('cbz', 13, 'shape_done'),
        0xb942060d,             # ldr w13, [x16, #0x204]  the output's width
        0xb9420a0e,             # ldr w14, [x16, #0x208]  its height
        0xb900660d,             # str w13, [x16, #0x64]
        0xb9004a0e,             # str w14, [x16, #0x48]
        0xb9420e0d,             # ldr w13, [x16, #0x20c]  the layout's height, as an integer
        0xb942120e,             # ldr w14, [x16, #0x210]  and as a float
        0xb9004e0d,             # str w13, [x16, #0x4c]
        0xb900520e,             # str w14, [x16, #0x50]
        0xb942160d,             # ldr w13, [x16, #0x214]  the picture's ratio
        0xb9421a0e,             # ldr w14, [x16, #0x218]  and the field of view's factor
        0xb9005a0d,             # str w13, [x16, #0x58]
        0xb9005e0e,             # str w14, [x16, #0x5c]
        0xb942020d,             # ldr w13, [x16, #0x200]  the sequence, second read
        0x6b0f01bf,             # cmp w13, w15            the host wrote another request meanwhile: this copy may be torn
        ('b.ne', 'shape_done'),
        0xd5033bbf,             # dmb ish                 the live fields are in place (release for the host's watch)
        0xb9021e0f,             # str w15, [x16, #0x21c]
        'shape_done']
    for at, orig, cvt, w, h in ((0x1527f00, 0x2d400500, 0x1e380010, 0x1e220100, 0x1e220221),   # ldp s0, s1, [x8]; fcvtzs w16, s0; scvtf s0, w8; scvtf s1, w17
                                (0x1527f2c, 0x2d400d02, 0x1e380050, 0x1e220102, 0x1e220223)):  # ldp s2, s3, [x8]; fcvtzs w16, s2; scvtf s2, w8; scvtf s3, w17
        site(at, struct.pack('<I', orig).hex())
        start = here()
        _emit_stub(here, emit, (
            [orig] +                        # the original load
            (_shape_commit if at == 0x1527f00 else []) +   # the frame applies a shape a runtime change asked for
            [
            ('adrp', 16, STATE),
            0xb9405611,             # ldr w17, [x16, #0x54]   sites
            ('tbz', 17, 7, 'back'),
            0xb9404a11,             # ldr w17, [x16, #0x48]   the output's height (0 = 16:9)
            ('cbz', 17, 'back'),
            0xb9406608,             # ldr w8, [x16, #0x64]    the output's width (both loads come before cvt: w16 is its destination)
            cvt,                    # fcvtzs w16, <width>     the entry's width, the game's own (1920 / 1280 / 960)
            0x1b117e11,             # mul w17, w16, w17       height = width x the output's height
            0x1b087e08,             # mul w8, w16, w8         width = width x the output's width
            0x5280f010,             # mov w16, #1920
            0x1ad00a31,             # udiv w17, w17, w16
            0x1ad00908,             # udiv w8, w8, w16
            w,                      # scvtf <width>, w8
            h,                      # scvtf <height>, w17
            'back',
            ('b', at + 4)]))
        put(at, [B(at, start)], 'resolution table entry of the frame (crop, render scale): the screen\'s shape (bit 7), after a runtime change\'s fields')
    # The display buffer's own size ([main+0x59ea928] +0x3a8 / +0x3ac): what the render scale above divides by, and what everything that maps the screen
    # reads (the layouts' captures and scissors, the scene camera's aspect). In a window that holds every shape the buffer is the union (1920x2040)
    # while the picture is the output's rectangle, and the game rendered a picture of the buffer's shape that the present cropped: a phone lying down
    # showed the upper half of its standing picture, stretched. The buffer's size is the output's in every frame instead; the window's textures stay the
    # union, and the present takes the output's rectangle of them. At 16:9 (+0x48 = 0) the game's own value stands. x16 / x17 are free; x9 holds the buffer
    site(0x1527f10, '22a943bd')
    start = here()
    _emit_stub(here, emit, [
        ('adrp', 16, STATE),
        0xb9404a11,             # ldr w17, [x16, #0x48]   the output's height (0 = 16:9)
        ('cbz', 17, 'orig'),
        0xb9406610,             # ldr w16, [x16, #0x64]   the output's width
        0xb903a930,             # str w16, [x9, #0x3a8]   the display buffer's width
        0xb903ad31,             # str w17, [x9, #0x3ac]   its height
        'orig',
        0xbd43a922,             # orig: ldr s2, [x9, #0x3a8]
        0xbd43ad23,             # orig: ldr s3, [x9, #0x3ac]
        ('b', 0x1527f18)])
    put(0x1527f10, [B(0x1527f10, start)], 'the display buffer\'s size is the picture\'s, not the window\'s, in a window that holds every shape')
    # The size table's mode itself: the function above takes the entry by the console flag ([mode] = 3 docked, 1920x1080; 1 handheld, 1280x720). A window that holds
    # every shape (state +0x68, DM_SCREEN_ASPECT_UNION) makes the picture the output's rectangle, which is the docked entry's shape: with bit 10 of the sites the mode
    # is 3 even while the console is handheld (touches, the keyboard, the HUD's world stay handheld; only the table's entry changes). Bits 0, 2 and 7 must be on as well:
    # they are the display size's and the entry's own stubs, and the union's assumptions hold only with them. x16 / x17 are free (the reads do not touch the flags
    # the original csinc tests; the union's window is 0 without the union, so the original runs there)
    site(0x1527ee4, '29159f1a')
    start = here()
    _emit_stub(here, emit, [
        ('adrp', 16, STATE),
        0xb9406a11,             # ldr w17, [x16, #0x68]   the window that holds every shape: its width (0 = none)
        ('cbz', 17, 'orig'),
        0xb9405611,             # ldr w17, [x16, #0x54]   sites
        ('tbz', 17, 10, 'orig'),
        ('tbz', 17, 7, 'orig'),
        ('tbz', 17, 2, 'orig'),
        ('tbz', 17, 0, 'orig'),
        0x52800069,             # mov w9, #3              the docked entry while the console is handheld
        ('b', 'back'),
        'orig',
        0x1a9f1529,             # orig: csinc w9, w9, wzr, ne   console ? 3 : 1
        'back',
        ('b', 0x1527ee8)])
    put(0x1527ee4, [B(0x1527ee4, start)], 'the size table\'s mode: the docked entry in a window that holds every shape (bit 10)')
    # The layouts' DrawInfo ([+0x60] of the renderer at main+0x31cee50) takes the framebuffer's size twice, 1920.0 x 1080.0 at +0x108 (main+0x31cee58..60) and 1920 x 1080
    # at +0x138 (main+0x31cee98..9c), which nn::ui2d's scissors and captures map the screen with: both take the output's width and height. Each stub runs the site's original
    # movk first. v16 is dead there (a call follows with x0 only), x16 / x17 free. Bit 8 of the sites
    for at, orig, ws in ((0x31cee60, 0xf2e890f8, (0x1e230230, 0x1e260211, 0xb3607e38,   # movk x24, #0x4487, lsl #48; ucvtf s16, w17; fmov w17, s16; bfi x24, x17, #32, #32
                                                0xb9406610, 0x1e230210, 0x1e260211, 0xb3407e38)),   # ldr w16, [x16, #0x64]; ucvtf s16, w16; fmov w17, s16; bfi x24, x17, #0, #32
                            (0x31cee9c, 0xf2c08708, (0xb3607e28,                                   # movk x8, #0x438, lsl #32; bfi x8, x17, #32, #32
                                                     0xb9406610, 0xb3407e08))):                    # ldr w16, [x16, #0x64]; bfi x8, x16, #0, #32
        site(at, struct.pack('<I', orig).hex())
        start = here()
        _emit_stub(here, emit, [
            orig,
            ('adrp', 16, STATE),
            0xb9405611,             # ldr w17, [x16, #0x54]   sites
            ('tbz', 17, 8, 'back'),
            0xb9404a11,             # ldr w17, [x16, #0x48]   the output's height (0 = 16:9)
            ('cbz', 17, 'back'),
            *ws,
            'back',
            ('b', at + 4)])
        put(at, [B(at, start)], 'layouts\' DrawInfo: the framebuffer\'s size in the screen\'s shape (bit 8)')
    # The scene camera's vertical angle: the field camera (main+0x7a8xxx) keeps it in radians at +0x2cc (0.384, 22 degrees, on the island) and reads it twice, for its
    # sead::PerspectiveProjection ([+0x80] of the view, main+0x7a895c: fovy +0xa0 and the half angle's sin / cos / tan) and for main+0x151424c (main+0x7a89a8), the views
    # that follow it. Their aspect already follows the taller viewport (1.43), so the picture kept the vertical angle and lost a fifth of each side (Mac, an island
    # save: the tent 1.23 times as wide as at 16:9). Both loads widen it to 2 atan(tan(fovy / 2) k), k = (16/9) / the screen's ratio (state +0x5c), so the sides are
    # 16:9's and the taller screen shows more above and below; every view and its culling take the wider angle from there, and the camera writes +0x2cc afresh, so it
    # never widens twice. The second site's x0 is main+0x151424c's argument: saved around the calls. Bit 5 of the sites
    for at in (0x7a895c, 0x7a89a8):
        site(at, '80ce42bd')
        start = here()
        _emit_stub(here, emit, [
            0xbd42ce80,             # orig: ldr s0, [x20, #0x2cc]
            ('adrp', 16, STATE),
            0xb9405611,             # ldr w17, [x16, #0x54]   sites
            ('tbz', 17, 5, 'back'),
            0xb9404a11,             # ldr w17, [x16, #0x48]   the output's height (0 = 16:9)
            ('cbz', 17, 'back'),
            0xf81f0fe0,             # str x0, [sp, #-16]!: the stub tail-branches back into the function,
                                    # whose own epilogue restores x30, so only the argument is saved
            0x1e2c1001,             # fmov s1, #0.5
            0x1e210800,             # fmul s0, s0, s1
            ('bl', _tanf_plt),
            ('adrp', 16, STATE),
            0xbd405e01,             # ldr s1, [x16, #0x5c]   k
            0x1e210800,             # fmul s0, s0, s1
            ('bl', _atanf_plt),
            0x1e202800,             # fadd s0, s0, s0        the widened angle
            0xf84107e0,             # ldr x0, [sp], #16
            'back',
            ('b', at + 4)])
        put(at, [B(at, start)], 'field camera: its vertical angle widened so the taller screen keeps 16:9\'s sides (bit 5)')
    # The camera's photo (main+0x3849e90): the quad drawer the capture path main+0x386e348 calls with a 1280x720 target (x1+0x30),
    # the picture as its source (x2, 1200x1304 at 0.92) and a rectangle at x3 whose +0xc is its vertical radius. On the taller picture
    # it copies the whole 1200x1304 into 1280x720: measured on the Mac, the tent 380x202 in the photo against 360x386 in the picture,
    # 1.056 across and 0.523 down (1280/1200 and 720/1304). The photo takes the picture's middle 16:9 band instead: the vertical radius
    # / k, k = (16/9) / the picture's ratio (state +0x5c), as the camera photo fix of Breath of the Wild does. A 16:9 picture has k = 0
    # and is left alone. x16 and s0/s1 are free at the entry (the function's arguments are x0..x5)
    site(0x3849e90, 'ffc305d1')
    start = here()
    _emit_stub(here, emit, [
        0xb9403030,             # ldr w16, [x1, #0x30]    the target's width (the photo's 1280)
        0x7114021f,             # cmp w16, #0x500
        ('b.ne', 'back'),
        ('adrp', 16, STATE),
        0x91000210,             # add x16, x16, #0        the frame step state page
        0xbd405e01,             # ldr s1, [x16, #0x5c]    k
        0x1e202028,             # fcmp s1, #0.0
        ('b.eq', 'back'),
        0xbd400c60,             # ldr s0, [x3, #0xc]      the rectangle's vertical radius
        0x1e211800,             # fdiv s0, s0, s1
        0xbd000c60,             # str s0, [x3, #0xc]
        'back',
        0xd105c3ff,             # orig: sub sp, sp, #0x170
        ('b', 0x3849e94)])
    put(0x3849e90, [B(0x3849e90, start)], "camera photo (1280x720 target): the picture's middle 16:9 band, not the whole taller picture")
    code = here()
    for i in range(0, len(_duo_anchor), 8): emit(int(_duo_anchor[i:i + 8], 16))
    site(0x27d570, '68624139')
    start = here()
    _emit_stub(here, emit, [
        ('adrp', 16, STATE),
        0xb9405611,             # ldr w17, [x16, #0x54]   sites
        ('tbz', 17, 9, 'orig'),
        0xb9404a11,             # ldr w17, [x16, #0x48]   the output's height (0 = 16:9)
        ('cbz', 17, 'orig'),
        0xaa1303e0,             # mov x0, x19             the pane
        0x91020201,             # add x1, x16, #0x80      the parameters
        ('adrp', 2, _pane_draw_self),
        0x91000042 | ((_pane_draw_self & 0xFFF) << 10),   # add x2, x2, #lo12: nn::ui2d::Pane::DrawSelf
        ('bl', code + _duo_calc),
        'orig',
        0x39416268,             # orig: ldrb w8, [x19, #0x58]
        ('b', 0x27d574)])
    put(0x27d570, [B(0x27d570, start)], 'nn::ui2d::Pane::Calculate after the global matrix: duo_calc (the composition classifier; the shift is 0 at every shape the profile accepts, so the per-pane rules do not run)')
    # The field of view: the game camera (main+0x386a6a0, the scene camera's update) copies its sead::PerspectiveProjection ([camera +0x80]: near +0x98, far +0x9c,
    # fovy +0xa0, its half angle's sin / cos / tan +0xa4..+0xac, aspect +0xb0) into its parameters ([camera +0x1f8] + 0x108), sets near, far and the vertical angle
    # there from the parameters (+0xe8, +0xec, +0xf0 in degrees x pi/180) and copies them back. A taller picture of the same vertical angle shows less at the sides:
    # the angle is widened where it is computed (main+0x386a7a0: fmul s8, s0, s9, the half angle; s9 = 0.5) to 2 atan(tan(fovy / 2) k), k = (16/9) / the screen's
    # ratio (state +0x5c), so the sides stay those of 16:9 and the taller screen shows more above and below. The degrees come from the parameters every time, so it
    # never widens twice, and everything after it (sin / cos / tan, the copy back, the matrix, culling) takes the wider angle. Bit 5 of the sites. Caller-saved
    # registers are dead there but s0 (the game calls sinf right after)
    site(0x386a7a0, '0808291e')
    start = here()
    _emit_stub(here, emit, [
        ('adrp', 16, STATE),
        0xb9404a11,             # ldr w17, [x16, #0x48]   the output's height (0 = 16:9)
        ('cbz', 17, 'orig'),
        0xb9405611,             # ldr w17, [x16, #0x54]   sites
        ('tbz', 17, 5, 'orig'),
        0x1e2c1002,             # fmov s2, #0.5
        0x1e220800,             # fmul s0, s0, s2
        ('bl', _tanf_plt),
        ('adrp', 16, STATE),
        0xbd405e01,             # ldr s1, [x16, #0x5c]   k
        0x1e210800,             # fmul s0, s0, s1
        ('bl', _atanf_plt),
        0x1e202800,             # fadd s0, s0, s0        the widened angle
        'orig',
        0x1e290808,             # orig: fmul s8, s0, s9
        ('b', 0x386a7a4)])
    put(0x386a7a0, [B(0x386a7a0, start)], 'game camera: the vertical angle widened so the taller screen keeps 16:9\'s sides (bit 5)')
    # The layouts' projection: nn::ui2d::DrawInfo::SetProjectionMtx (main+0x265100, 13 callers) copies the game's projection of a layout's rectangle (1920x1080 or
    # 1280x720) into DrawInfo +0x10 (4x4). On the taller screen it would stretch every layout to it; its y row is divided by the vertical stretch (layout height / 720,
    # state +0x84) before the return, so layouts keep their shape, centred, with room above and below (the edges and backgrounds: duo_calc). Indices 1, 4, 5, 6, 7, 9
    # and 13 are the y row in either storage order (row-major 4..7, column-major 1, 5, 9, 13); the others of the union are zero in any projection without rotation.
    # Only a 16:9 projection is divided (|m5| / |m0| within 5 % of 16/9: the layouts' perspective camera, m0 1.545, m5 2.747, fovy 40 degrees): the game copies a
    # DrawInfo's projection into another, and the title's layouts came out divided twice (0.65 of their height); another shape (a square render target) is left
    # alone. Bit 6 of the sites. At the return s0..s4 are free
    site(0x265140, 'c0035fd6')
    start = here()
    items = [('adrp', 16, STATE),
             0xb9404a11,             # ldr w17, [x16, #0x48]   the output's height (0 = 16:9)
             ('cbz', 17, 'ret'),     # the y row is untouched at 16:9
             0xb9405611,             # ldr w17, [x16, #0x54]
             ('tbz', 17, 6, 'ret'),  # bit 6 off
             0xbd401001,             # ldr s1, [x0, #0x10]
             0x1e20c021,             # fabs s1, s1
             0xbd402402,             # ldr s2, [x0, #0x24]
             0x1e20c042,             # fabs s2, s2
             0x5291c731,             # mov w17, #0x8e39
             0x72a7fc71,             # movk w17, #0x3fe3, lsl #16
             0x1e270223,             # fmov s3, w17
             0x1e230823,             # fmul s3, s1, s3
             0x7ea3d443,             # fabd s3, s2, s3
             0x529999b1,             # mov w17, #0xcccd
             0x72a7a991,             # movk w17, #0x3d4c, lsl #16
             0x1e270224,             # fmov s4, w17
             0x1e240824,             # fmul s4, s1, s4
             0x1e242060,             # fcmp s3, s4
             ('b.gt', 'ret'),        # not a 16:9 projection, as it is
             0xbd408600]             # ldr s0, [x16, #0x84]
    for i in (1, 4, 5, 6, 7, 9, 13):
        o = (0x10 + 4 * i) // 4
        items += [0xbd400001 | (o << 10),   # ldr s1, [x0, #0x10 + 4 i]
                  0x1e201821,               # fdiv s1, s1, s0
                  0xbd000001 | (o << 10)]   # str s1, [x0, #0x10 + 4 i]
    # The adapter's keyboard dock follows the upstream y-row division. Its
    # Lscreen_projection rewrites m0/m5, so the 16:9 test above MUST run first.
    # x30 is saved with x0: the bl below overwrites it with the return address,
    # and the ret at the end needs the caller's. Saving x0 alone sent the ret
    # back to itself, and the stub then walked the stack up a page at a time.
    items += [STP_PRE(0, 30, 31, -16),                  # save DrawInfo and lr
              ('adrp', 15, STATE),                      # x15 = state for the adapter
              ('bl', view_base + symbols['_dm_view_ui_projection']),
              LDP_POST(0, 30, 31, 16),
              'ret', 0xd65f03c0]
    _emit_stub(here, emit, items)
    put(0x265140, [B(0x265140, start)], 'nn::ui2d::DrawInfo::SetProjectionMtx: y row divided by the stretch, then the keyboard UI dock (bit 6, one chained stub)')
    ctx.capabilities.add('SCREEN_ASPECT')


    # Adapter site assertions, hooks and caches. 0x27d4c0 (Pane::Calculate entry)
    # and the upstream 0x27d570 (after CalculateGlobalMatrix) coexist.
    for off, orig in _view_sites:
        site(off, orig)
    for off, orig, sym, link in _view_hooks:
        site(off, orig)
        put(off, [B(off, view_base + symbols[sym]) | (0x80000000 if link else 0)],
            'adaptive-view ' + sym)
    for off, src, dst, orig in _view_caches:
        site(off, orig)
        body = here()
        for w in (STP_PRE(0,30,31,-16), STP_PRE(8,9,31,-16), STP_PRE(15,16,31,-16),
                  0xaa0003e0 | (src << 16)): emit(w)
        emit(B(here(), view_base + symbols['_dm_view_cache']) | 0x80000000)
        emit(STRX(8, 31, 2 if dst == 8 else 3))
        emit(LDP_POST(15,16,31,16)); emit(LDP_POST(8,9,31,16))
        emit(LDP_POST(0,30,31,16))
        emit(B(here(), off + 4))
        put(off, [B(off, body)], 'refresh cached projection after a view target change')


FRAME_STEP = {
    'ff1d1c05670db6021c85b624a710b963': screen_shape,   # 3.0.3 (v2228224) main
}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open
BINDING = [
    {'what': "screen shape: the sizes, the view, the layouts' projection and their edge widgets (DM_SCREEN_ASPECT)", 'now': 'build', 'goal': 'game', 'purpose': 'rendering',
     'why': "the output size is the host's, but where the game takes its sizes, its cameras and its layouts are this build's code",
     'blocked': 'the stubs have no function-matched form yet'},
    {'what': "adaptive view: cached projections, scissors, captures, field ranges and UI docking (DM_SCREEN_ASPECT)", 'now': 'build', 'goal': 'game', 'purpose': 'rendering',
     'why': "the state page is the host's, but every adapter site is this build's code",
     'blocked': 'the stubs have no function-matched form yet'},
]
