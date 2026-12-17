from nso_asm import B, CBNZW, LDRX


def open_completed_load_message(ctx, site, open_dialog):
    # The startup scene starts its timer only after the loading dialog opens.
    # The save thread can set loading (3) and finish (0xff) between frames, so
    # the scene misses the transient status. A successful load also returns 3
    # once from the scene's save poll. Use it to open the same dialog if needed.
    ctx.site(site, '08040011')  # add w8,w0,#1
    ctx.site(open_dialog, '602240f9')  # ldr x0,[x19,#0x40]
    start = ctx.here()
    original = start + 7 * 4
    ctx.emit(0x71000c1f)  # cmp w0,#3: successfully applied system data
    ctx.emit(0x540000c1)  # b.ne original
    ctx.emit(LDRX(8, 19, 0x40 // 8))  # the scene's loading dialog
    ctx.emit(0xb4000088)  # cbz x8,original
    ctx.emit(0x39402109)  # ldrb w9,[x8,#8]: dialog is already open
    ctx.emit(CBNZW(9, ctx.here(), original))
    ctx.emit(B(ctx.here(), open_dialog))
    ctx.emit(0x11000408)  # add w8,w0,#1: original result dispatch
    ctx.emit(B(ctx.here(), site + 4))
    ctx.put(site, [B(site, start)], 'open the startup dialog when a successful save load finished between frames')


def startup_100(ctx):
    open_completed_load_message(ctx, 0x115f6c, 0x1163b8)


def startup_107(ctx):
    # main+0xc5ac0 returns 3 once after applying SYSTEM_DATA. The worker's
    # status at +0x31284 can already be overwritten at +0x3135c by then.
    open_completed_load_message(ctx, 0x1217fc, 0x121cb8)


STUBS = {
    '9d3f2f4040a8cf6d713cecdc0f7d9463': startup_100,
    'bd1b26d1d892803fdc4c8bc4f1604c62': startup_107,
}

BINDING = [
    {'what': 'open the startup dialog when a successful save load finished between frames',
     'now': 'build', 'goal': 'game', 'purpose': 'race',
     'why': 'the startup scene and its dialog timer belong to the game',
     'blocked': 'the scene dispatch differs between builds and depends on the poll result and dialog layout',
     'checked': '1.0.0 and 1.0.7 disassembly and Mac probes of the worker, startup poll and dialog state'},
]
