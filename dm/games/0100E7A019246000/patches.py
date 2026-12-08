# Library Of Ruina's title controller can run before the Unity splash finishes.
from nso_asm import ADDI, BL, LDP_POST, LDRX, MOVX, STP_PRE


title_options = 'Use initialized game options when the title controller runs before the splash ends'


def load_title_options(ctx):
    manager = ctx.others.get('GlobalGameManager.get_Instance')
    # SetOption confirms the layout of the singleton's option field.
    if manager is None or ctx.others.get('GlobalGameManager.SetOption') is None:
        return

    site = ctx.base + 0xdc
    ctx.site(site, '681240f9')  # ldr x8,[x19,#0x20]: EntryScene._option
    start = ctx.here()
    ctx.emit(LDRX(8, 19, 4))
    ctx.emit(0xb5000128)  # cbnz x8,+0x24: return the local options if already initialized
    ctx.emit(STP_PRE(29, 30, 31, -16))
    ctx.emit(ADDI(29, 31, 0))
    ctx.emit(MOVX(0, 31))  # method info argument
    ctx.emit(BL(ctx.here(), manager))
    ctx.emit(MOVX(8, 31))
    ctx.emit(0xb4000040)  # cbz x0,+8: keep the original null check if the singleton is absent
    ctx.emit(LDRX(8, 0, 4))  # GlobalGameManager._option, loaded before this callback
    ctx.emit(LDP_POST(29, 30, 31, 16))
    ctx.emit(0xd65f03c0)  # ret
    ctx.put(site, [BL(site, start)], title_options)


MATCH_STUBS = {'main': [{
    'name': title_options,
    'size': 0x1b4,  # EntryScene.GoToTitle_Controller
    'fingerprints': ['dc2038bc0f6416d9b7ea9a5234253f29f4e6c81957f7bbc5f12d2c2026bd465c'],
    'others': {
        'GlobalGameManager.get_Instance': {
            'size': 0x4c,
            'fingerprints': ['9e595384a82aba0c141416019f9af2c52004e902b1b3dcad21b5c5fc8d39684e'],
        },
        'GlobalGameManager.SetOption': {
            'size': 0x2d0,
            'fingerprints': ['1a225187d44bb7d94dac67868650d20eae574512cd99c6e21309f5843b078aed'],
        },
    },
    'stub': load_title_options,
}]}

BINDING = [
    {'what': title_options, 'now': 'game', 'goal': 'game', 'purpose': 'runtime',
     'why': "the game's EntryScene reads its own options before its splash callback assigns them; "
            "the global game manager has already loaded the options that govern this transition",
     'checked': 'Switch 1.03 title controller and option layout'},
]
