"""Keep the J5 battle simulation at 60 ticks per second."""
import re
import struct

from nso_asm import ADRP, B, LDRX
from nso_match import MatchError
from nso_syms import defined
from ue_cvar import branch_target


_system_step = '_ZN19J5IFSystemInterface10SystemStepEf'
_add_substep = '4a158a1a'  # cinc w10, w10, eq

# The battle update has no unwind entry. Anchor on the mode check and two calls
# to the exported SystemStep(float). Both reviewed layouts branch past the
# additional call using w10 and overwrite the flags and x8/x9 before using them.
_mode_check = re.compile(re.escape(bytes.fromhex('ea030032 e8000035')) + b'[\xa8\xc8]' +
                         re.escape(bytes.fromhex('464f39 09050051 291d0012 3f050071 0499427a ' + _add_substep)))
_count_checks = (
    bytes.fromhex('00e4002f ff2b38f9 ff6336f9 f50700f9 5f090071 e02f38fd e06736fd a8825039 e82b0029 bf821039 230a0054'),
    bytes.fromhex('00e4006f ff2b38f9 e02f38fd ff6336f9 e06736fd c8825039 5b050051 7f070071 e80b00b9 b68319f8 df821039 ea0f00b9 ab090054'),
)


def _locate_battle_update(module):
    image = module.image
    step = defined(image).get(_system_step)
    if step is None:
        raise MatchError('J5 SystemStep(float) export missing')

    sites = []
    for match in _mode_check.finditer(image, 0, module.text_end):
        site = match.end() - 4
        if site % 4:
            continue
        if not image.startswith(_count_checks, site + 4):
            continue
        calls = []
        for pc in range(site + 4, min(site + 0x1a0, module.text_end), 4):
            word, = struct.unpack_from('<I', image, pc)
            if word & 0xfc000000 == 0x94000000 and branch_target(word, pc) == step[0]:
                calls.append(pc)
        if len(calls) == 2:
            sites.append(site)

    if len(sites) != 1:
        raise MatchError(f'{len(sites)} J5 battle substep selectors (need exactly one)')
    return sites[0], None


def _battle_substeps(ctx):
    max_fps = ctx.ue_cvars.get('t.MaxFPS')
    if max_fps is None:
        return

    site = ctx.base
    ctx.site(site, _add_substep)
    start = ctx.here()
    value_slot = max_fps + 0x10
    ctx.emit(int.from_bytes(bytes.fromhex(_add_substep), 'little'))  # original mode check
    ctx.emit(0x7100095f)  # cmp w10, #2
    ctx.emit(0x54000121)  # b.ne return
    ctx.emit(ADRP(8, ctx.here(), value_slot))
    ctx.emit(LDRX(8, 8, (value_slot & 0xfff) // 8))
    ctx.emit(0xb40000c8)  # cbz x8, return
    ctx.emit(0xb9400108)  # ldr w8, [x8]: the game-thread copy of t.MaxFPS
    ctx.emit(0x52a84e09)  # mov w9, #0x42700000 (60.0f)
    ctx.emit(0x6b09011f)  # cmp w8, w9
    ctx.emit(0x52800029)  # mov w9, #1
    ctx.emit(0x1a8a012a)  # csel w10, w9, w10, eq
    ctx.emit(B(ctx.here(), site + 4))
    ctx.put(site, [B(site, start)], 'J5 battle update: one native 1/60 s step when Unreal runs at 60 FPS')
    ctx.fps_ready = True


MATCH_STUBS = {'main': [
    {'name': 'J5 battle substep count follows t.MaxFPS',
     'anchor': 'J5 battle-mode selector and its two SystemStep calls',
     'locate': _locate_battle_update,
     'stub': _battle_substeps,
     'fps_required': True,
     'reviewed': [None]},
]}

BINDING = [
    {'what': 'combat substeps follow the Unreal frame cap', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': 'Only J5 selects the number of fixed steps per battle frame here. The locator checks both calls to its exported step function and the mode and count checks. Unreal supplies the cap by name.',
     'checked': 'base and 1.08 Switch mains'},
]
