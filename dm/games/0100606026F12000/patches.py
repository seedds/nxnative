# FINAL FANTASY RESONANCE (0100606026F12000): the rewriter's patches of this game's own builds (dm/tools/patch_nso.py "Registered patches").
from nso_asm import ADDI, B, LDRX

# GitHub issue #1424 (crash sig=11 addr=0x9c pc=main+0x142a0e0 on the RHI thread, at a random moment): a draw recorded with a null pixel shader. Cause: main+0x15d43c4, which every mesh
# draw asks for its bound shaders (from main+0x1990540), caches them in the shared pipeline state entry: pixel shader +0x10, geometry +0x20, vertex +8, then the flag +0x18, with plain
# stores, and reads flag and shaders with plain loads. Another thread can see the flag before the pixel shader and takes the null. The function's own instructions raced by four threads
# on a Mac gave 12,362 null pixel shaders in 1,505 million calls, and none in 637 million with the flag stored with release and loaded with acquire, which shader_cache_order does.
#   The null check below was the stopgap before the cause was known, and stays as a guard with its diagnostic. The RHI command that sets a shader's parameters
# (main+0x142a0cc, vtable main+0x68d4780) reads the shader's stage at +0x9c without a null check, and now and then a draw is recorded with a null pixel shader and that shader's three
# or four uniform buffers.  With the cut a null shader returns, as for a stage the function
# does not handle, so its parameters are not set and that draw has no pixel shader, as its pipeline state already says.
#   The room comes from the stage test: 0 / 3 / 4 → NVN stage 0 / 1 / 2 as w2 = w1 - 2, accepted when 1 or 2. Nothing branches into these ten instructions from outside.
#   The null path returns through the padding after main+0x147b620, where the diagnostic's gate is (dm/host/hle_nullshader.c: logs the draw; only null shaders pass it).
main_101 = '84e182f72ee1da4f477804bd05b54c15'
null_shader = 'shader parameters for a null shader are skipped (#1424)'
CUTS = {main_101: [
    # ldrb w1, [x11, #0x9c]; mov w2, w1; cbz w1, +0x20; cmp w1, #3; b.eq; cmp w1, #4; b.ne exit; mov w2, #2; b; mov w2, #1
    #   →  cbz x11, null; ldrb w1, [x11, #0x9c]; mov w2, w1; cbz w1, set; sub w2, w1, #2; cmp w2, #1; b.eq set; cmp w2, #2; b.ne exit; nop
    (0x142a0e0, '61714239e203012a010100343f0c0071a00000543f10007181010054420080520200001422008052',
     '2bb128b461714239e203012ae1000034220800515f040071800000545f080071410100541f2003d5', null_shader),
    (0x147b704, '0000000000000000', '1f2003d5c0035fd6', null_shader + ': the null path, nop; ret in padding'),
]}
OBS = {main_101: [(0x147b704, 20, 'd503201f', 'a null shader, before its parameters are skipped')]}


# Diagnostic: the two recorders of the pipeline state command (main+0x147b620, main+0x147b710) store its last flag as a byte at +0xdc; the stub stores a word there, whose free upper
# 24 bits take the recorder's return address >> 2, which hle_nullshader.c reads. The command's executor (main+0x142a374) loads the flag with ldrb
def pso_recorder(ctx):
    for site in (0x147b6e4, 0x147b7d4):
        ctx.site(site, '09710339')   # strb w9, [x8, #0xdc]
        start = ctx.here()
        ctx.emit(LDRX(11, 29, 1))    # ldr x11, [x29, #8]: the return address
        ctx.emit(0xD342656B)         # ubfx x11, x11, #2, #24
        ctx.emit(0x2A0B2129)         # orr w9, w9, w11, lsl #8
        ctx.emit(0xB900DD09)         # str w9, [x8, #0xdc]
        ctx.emit(B(ctx.here(), site + 4))
        ctx.put(site, [B(site, start)], 'pipeline state command: keep its recorder (#1424 diagnostic)')


def shader_cache_order(ctx):
    for site, orig, access in ((0x15d43ec, '88624039', 0x08DFFD08),    # ldrb w8, [x20, #0x18]  →  ldarb w8, [x8]
                               (0x15d4494, '96620039', 0x089FFD16)):   # strb w22, [x20, #0x18]  →  stlrb w22, [x8]
        ctx.site(site, orig)
        start = ctx.here()
        ctx.emit(ADDI(8, 20, 0x18))   # add x8, x20, #0x18: x8 is free at both sites (the next instruction to use it loads it)
        ctx.emit(access)
        ctx.emit(B(ctx.here(), site + 4))
        ctx.put(site, [B(site, start)], 'bound shader cache: its flag is ordered after the shaders (#1424)')


def stubs(ctx):
    shader_cache_order(ctx)
    pso_recorder(ctx)


STUBS = {main_101: stubs}

BINDING = [
    {'what': 'bound shader cache: its flag is ordered after the shaders (#1424)', 'now': 'build', 'goal': 'engine', 'purpose': 'race',
     'why': "the engine publishes lazily created shaders to other threads with plain stores; no host service is on the path",
     'blocked': 'not looked for in other Unreal Engine 5.6 games'},
    {'what': null_shader, 'now': 'build', 'goal': 'game', 'purpose': 'runtime',
     'why': "the null check is missing in the game's own RHI command, which no host service is on the path of",
     'kept': 'a guard behind the ordering fix, which removes the known cause'},
]
