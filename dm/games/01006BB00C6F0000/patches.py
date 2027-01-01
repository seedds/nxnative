# The Legend of Zelda: Link's Awakening (01006BB00C6F0000): the rewriter's patches of this game's own builds.
# PhysX Substep Completion Task (`NpSceneCompletion`): the physics step (main thread) rebuilds each world's completion task in place
# (a PxLightCpuTask at world+0xc8) and passes it to simulate. A worker runs it (fetchResults, world+0x1d8 done = 1, notify, unlock)
# and then calls its release, which calls the task's own destructor (vtable back to PxLightCpuTask base, mTm = 0). At 30 fps the game
# steps twice per frame; when the worker is descheduled between unlock and release, the main thread's next step rebuilds the task before
# the late destructor runs and wipes mTm = 0, causing NpSceneCompletion::release on the next step to crash. The release becomes a plain ret:
# the destructor only resets the vtable and mTm (no resources), the step rebuilds every field, and this release serves this one vtable only.
import struct
from nso_match import MatchError, adrp_add_target


def _locate_physx_completion_release(module):
    img, text_end = module.image, module.text_end
    sig = b'Substep Completion Task\0'
    str_at = img.find(sig)
    if str_at < 0 or img.find(sig, str_at + 1) >= 0:
        raise MatchError('unique "Substep Completion Task" string not found')

    get_names = [
        s for s, e in module.functions.items()
        if e - s == 0xc and s + 0xc <= text_end
        and adrp_add_target(img, s) == str_at
        and struct.unpack_from('<I', img, s + 8)[0] == 0xd65f03c0
    ]
    if len(get_names) != 1:
        raise MatchError(f'expected 1 Substep Completion Task getName FDE, found {len(get_names)}')
    get_name = get_names[0]

    release_sig = bytes.fromhex('080040f9010140f920001fd6')  # ldr x8, [x0]; ldr x1, [x8]; br x1
    releases = [
        s for s in range(max(0, get_name - 0x40), min(text_end - 0xc, get_name + 0x40), 4)
        if module.functions.get(s) == s + 0xc and bytes(img[s:s + 0xc]) == release_sig
    ]
    if len(releases) != 1:
        raise MatchError(f'expected 1 PhysX completion release beside getName at {get_name:#x}, found {len(releases)}')
    return releases[0], [(
        0, '080040f9', 'c0035fd6',
        'physics completion task release (calls its own destructor): ldr x8,[x0] → ret (no longer destroyed; the step function rebuilds it in place every step)',
    )]


MATCH_CUTS = {'main': [
    {'name': 'PhysX completion task release', 'locate': _locate_physx_completion_release},
]}

BINDING = [
    {'what': 'PhysX completion task release', 'now': 'game', 'goal': 'game', 'purpose': 'race',
     'why': "a lifetime race in the game's own completion task (its release slot serves this one vtable)",
     'checked': '1.0.0 (main+0x10ccfa0) and 1.1.0 (main+0x10cd070) structural match and rewrite parity offline; completion task race and release vtable in 1.1.0'},
]
