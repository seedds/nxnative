# Need for Speed: Hot Pursuit Remastered (010029B0118E8000): the rewriter's patches of this game's own builds. dm/tools/patch_nso.py loads every profile's patches.py and applies those of a
# module's NSO build ID; CUTS, OBS and FRAME_STEP as described there ("Registered patches"). Patches of Nintendo SDK module builds are in dm/tools/sdk_patches.py
import struct

from nso_match import MatchError, _signed


def _locate_frame_limiter_spin(module):
    """Locate the sole nn::os::GetSystemTick() caller whose busy-wait loop branches back onto the tick read."""
    matches = []
    for start, call_offs in module.callers('_ZN2nn2os13GetSystemTickEv').items():
        end = module.functions[start]
        for rel in call_offs:
            bl = start + rel
            if bl + 0x20 > end:
                continue
            _, w1, w2, w3, w4, w5, w6, w7 = struct.unpack_from('<8I', module.image, bl)
            # Loop pattern: bl GetSystemTick; ldp xA, xB, [xS, #8]; ldr xC, [xS, #0x20];
            # add xB, xB, x0; sub xA, xB, xA; add xA, xA, xC; cmp xLim, xA; b.gt bl
            if (w7 & 0xff00001f) != 0x5400000c:  # b.gt
                continue
            disp = _signed((w7 >> 5) & 0x7ffff, 19) * 4
            if bl + 7 * 4 + disp != bl:
                continue
            if (w1 & 0xffc00000) != 0xa9400000 or ((w1 >> 15) & 0x7f) != 1:  # ldp xA, xB, [xS, #8]
                continue
            if (w2 & 0xffc00000) != 0xf9400000 or ((w2 >> 10) & 0xfff) * 8 != 0x20:  # ldr xC, [xS, #0x20]
                continue
            if (w3 & 0xffe0fc00) != 0x8b000000 or ((w3 >> 16) & 0x1f) != 0:  # add xB, xB, x0
                continue
            if (w4 & 0xff200000) != 0xcb000000 or (w5 & 0xff200000) != 0x8b000000:  # sub / add
                continue
            if (w6 & 0xffe0001f) != 0xeb00001f:  # cmp xLim, xAcc
                continue
            matches.append((start, [(rel + 7 * 4, bytes(module.image[bl + 7 * 4:bl + 8 * 4]).hex(),
                                     '1f2003d5', 'frame limiter spin: b.gt GetSystemTick → nop (the host paces the frames)')]))
    if len(matches) != 1:
        raise MatchError(f'expected 1 GetSystemTick spin limiter, found {len(matches)}')
    return matches[0]


MATCH_CUTS = {
    'main': [
        {
            'name': 'frame limiter spin: its branch back cut',
            'locate': _locate_frame_limiter_spin,
        },
    ],
}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': 'frame limiter spin: its branch back cut', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': 'located structurally via nn::os::GetSystemTick busy-wait loop; carried across builds cleanly',
     'checked': 'verified exact cut parity on 1.0.3 (799d1061182c1302) and structural match on 1.0.0 (3515e683e1d5e5a1)'},
]
