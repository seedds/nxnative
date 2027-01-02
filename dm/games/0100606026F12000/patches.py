# FINAL FANTASY RESONANCE (0100606026F12000): the rewriter's patches of this game's own builds (dm/tools/patch_nso.py "Registered patches").
from nso_asm import ADDI, B

# GitHub issue #1424 (crash sig=11 addr=0x9c pc=main+0x142a0e0 on the RHI thread, at a random moment): a draw recorded with a null pixel shader. Cause: main+0x15d43c4, which every mesh
# draw asks for its bound shaders (from main+0x1990540), caches them in the shared pipeline state entry: pixel shader +0x10, geometry +0x20, vertex +0x08, then the flag +0x18, with plain
# stores, and reads the flag and shaders with plain loads. Another thread can see the flag before the pixel shader and take the null. Racing the function's own instructions across four
# threads on a Mac gave 12,362 null pixel shaders in 1,505 million calls, and none in 637 million with the flag stored with release and loaded with acquire, which shader_cache_order does.
main_101 = '84e182f72ee1da4f477804bd05b54c15'


def shader_cache_order(ctx):
    for site, orig, access in ((0x15d43ec, '88624039', 0x08DFFD08),    # ldrb w8, [x20, #0x18]  →  ldarb w8, [x8]
                               (0x15d4494, '96620039', 0x089FFD16)):   # strb w22, [x20, #0x18]  →  stlrb w22, [x8]
        ctx.site(site, orig)
        start = ctx.here()
        ctx.emit(ADDI(8, 20, 0x18))   # add x8, x20, #0x18: x8 is free at both sites (the next instruction to use it loads it)
        ctx.emit(access)
        ctx.emit(B(ctx.here(), site + 4))
        ctx.put(site, [B(site, start)], 'bound shader cache: its flag is ordered after the shaders (#1424)')


STUBS = {main_101: shader_cache_order}

BINDING = [
    {'what': 'bound shader cache: its flag is ordered after the shaders (#1424)', 'now': 'build', 'goal': 'engine', 'purpose': 'race',
     'why': 'the engine publishes lazily created shaders to other threads with plain stores; no host service is on the path',
     'blocked': 'no second Unreal Engine 5.6 build verified to establish an engine match; main+0x15d43c4 also lies in the 82 MB FDE-less stretch',
     'checked': '1.0.1 main+0x15d43c4 four-thread ordering test (12,362 null pixel shaders in 1.505B calls -> 0 in 637M with ldarb/stlrb) and 86 minutes of Mac play (PR #4811)'},
]
