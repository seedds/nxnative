# Pikmin 4 – Nintendo Switch 2 Edition: patches to the game's main module, keyed by NSO build ID.
from nso_asm import B


def sequence_fade_rate(ctx):
    # The fade duration is in seconds. The end position is in sequence frames,
    # so use the sequence player's input FFrameRate (x9, +0x3d0 / +0x3d4)
    # in place of GEngine->FixedFrameRate.
    site = 0x9815e0
    ctx.site(site, '681b0490089d46f900a947bd')
    start = ctx.here()
    for word in (
        0xb943d128,  # ldr w8,[x9,#0x3d0]: numerator
        0xb943d52a,  # ldr w10,[x9,#0x3d4]: denominator
        0x1e220100,  # scvtf s0,w8
        0x1e220141,  # scvtf s1,w10
        0x1e211800,  # fdiv s0,s0,s1: sequence frames per second
    ):
        ctx.emit(word)
    ctx.emit(B(ctx.here(), site + 0xc))  # original fmul by the fade seconds
    ctx.put(site, [B(site, start)], 'cutscene fade scheduling uses the sequence frame rate')


STUBS = {
    'd3a417650133546a11edfb4ef0fe70b9': sequence_fade_rate,
}

BINDING = [
    {'what': 'cutscene fade scheduling uses the sequence frame rate', 'now': 'build', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the title's fade scheduler compares sequence-frame positions after converting seconds with the engine frame rate",
     'blocked': 'not yet tried with the function matcher on this build',
     'checked': '2.0.0 disassembly; the player is the UMovieSceneSequencePlayer whose GetEndTime reads +0x2c0/+0x2c4 and +0x3d0'},
]
