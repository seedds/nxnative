"""Torna's player-camera timing, matched by function across the base and update."""

from monolith_fps import REVIEWED as reviewed
from nso_asm import ADRP, B, BEQ, LDRX


def camera_step(ctx):
    """Keep the 30 Hz stick sensitivity at the native 60 Hz interval."""
    setter = ctx.others['Monolith interval setter']
    if setter is None:
        return
    interval = ctx.address(setter)  # GOT slot for the live interval
    assert interval % 8 == 0
    angular_step = ctx.base + 0x8b4
    ctx.site(angular_step, '2909201e')  # fmul s9, s9, s0

    # Both velocities have already passed through the stick response curve
    # and the configured gain. The camera update's time argument stays at
    # 1/30 s even at 60 Hz. Only the native one-vsync mode halves the step.
    # x9, s2 and the condition flags are dead here. x8 must keep its page.
    step = ctx.here()
    ctx.emit(0x1e200929)  # fmul s9, s9, s0
    ctx.emit(ADRP(9, ctx.here(), interval))
    ctx.emit(LDRX(9, 9, (interval & 0xfff) // 8))
    ctx.emit(0xb9400129)  # ldr w9, [x9]
    ctx.emit(0x7100053f)  # cmp w9, #1
    ctx.emit(BEQ(ctx.here(), ctx.here() + 16) | 1)  # b.ne to the return branch
    ctx.emit(0x1e2c1002)  # fmov s2, #0.5
    ctx.emit(0x1e220908)  # fmul s8, s8, s2
    ctx.emit(0x1e220929)  # fmul s9, s9, s2
    ctx.emit(B(ctx.here(), angular_step + 4))
    ctx.put(angular_step, [B(angular_step, step)], 'player camera: scale yaw and pitch for a one-vsync interval')
    ctx.fps_ready = True


camera_update = {'size': 0x984,
                 'fingerprints': ['bb539f22f8095c1dbdf9f8f3a31627cd808abffe0a1043520307b1ae94467705',
                                  '2f3f27cca5de3f79f0f863293700570ede9ff55fca500f8fa86a0c2147157330']}
interval_setter = next(variant.setter for variant in reviewed if variant.name == 'Monolith 2')

# The orbit routine has one direct caller and no address taken in the reviewed builds.
MATCH_STUBS = {'main': [
    {'name': 'player camera angular step follows the native interval', 'size': 0xa34,
     'fingerprints': ['758916545f0c04b13cc101de759bc20ef19bc5421a5475bbf7c5db34e107b001',
                      '9717027db79c45a8bec9e2e7c9d7238bef4c7a70c76783df00c1339ec56a368f'],
     'stub': camera_step, 'fps_required': True,
     'called_by': {**camera_update, 'call': 0x1b8},
     'others': {'Monolith interval setter': {'size': interval_setter.size, 'fingerprints': [interval_setter.fingerprint]}},
     },
]}


BINDING = [
    {'what': 'player camera angular step follows the native interval', 'now': 'game', 'goal': 'game',
     'purpose': 'frame rate',
     'why': 'The BF2 player camera adds its stick turn once per update and its time argument stays at 1/30 s. Halve yaw and pitch when the engine sets a one-vsync interval.',
     'checked': 'unique camera call edge, angular updates and interval setter checked in the 1.0.0 base and 2.0.1 update'},
]
