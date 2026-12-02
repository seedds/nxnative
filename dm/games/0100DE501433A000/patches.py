from nso_asm import B, MOVX


def skip_missing_eos_delegate(ctx):
    # The game mode looks up RedpointEOS while starting offline. Its delegate
    # registration dereferences the result even when the subsystem is absent.
    # Leave through the original epilogue before allocating the delegate.
    site = 0x9E4464
    leave = 0x9E451C
    ctx.site(site, 'f40300aa')  # mov x20, x0: keep the subsystem pointer
    ctx.site(leave, 'fd7b43a9f50b40f9f44f42a9ff030191c0035fd6')

    guard = ctx.here()
    ctx.emit(0xB5000040)  # cbnz x0, .+8: keep the original registration path
    ctx.emit(B(ctx.here(), leave))
    ctx.emit(MOVX(20, 0))
    ctx.emit(B(ctx.here(), site + 4))
    ctx.put(site, [B(site, guard)], 'offline startup: skip delegate registration when RedpointEOS is absent')


STUBS = {'02e64f62153c1f009b699806197e82db': skip_missing_eos_delegate}

BINDING = [
    {'what': 'guard delegate registration when RedpointEOS is absent',
     'now': 'build', 'goal': 'game', 'purpose': 'runtime',
     'why': 'the game dereferences the null RedpointEOS subsystem during offline startup',
     'blocked': 'the 1.0.0 game-mode function has no unwind entry for the existing function matcher',
     'checked': '1.0.0 startup with and without the stub and disassembly of the subsystem lookup and epilogue'},
]
