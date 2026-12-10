from nso_asm import B


def script_rate(ctx):
    # SetFPS passes its rate in w1 to the game wrapper, which selects elapsed-time updates.
    site = ctx.base + 0x1c
    ctx.site(site, 'e103132a')  # mov w1, w19
    start = ctx.here()
    ctx.emit(0x71007A7F)  # cmp w19, #30
    ctx.emit(0x52800781)  # mov w1, #60
    ctx.emit(0x1A930021)  # csel w1, w1, w19, eq
    ctx.emit(B(ctx.here(), site + 4))
    ctx.put(site, [B(site, start)], 'SetFPS: select 60 for a script request of 30')


rate = 'Cyber Sleuth scripted 60 fps'
MATCH_STUBS = {'main': [{
    'name': rate,
    'size': 0x28,
    'fingerprints': ['f47e7c1eb28263a1ee127e8854e895af8dd2fb0fcbf322c870ea23864f89a912'],
    'stub': script_rate,
}]}

BINDING = [
    {'what': rate, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'the SetFPS wrapper and its engine timing path match on v0 and 1.0.3',
     'why': 'the game scripts choose 30 fps through SetFPS. Its native movie players select their rates through separate calls'},
]
