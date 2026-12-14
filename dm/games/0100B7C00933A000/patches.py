# Pikmin 4: patches to the game's main module, located structurally.
import struct
from nso_asm import B, LDRX
from nso_match import MatchError


def _locate_sequence_fade_rate(module):
    # Locate the cutscene fade duration scheduler (no FDE in 1.1.1 / 1.0.0):
    # verify the sequence-player null check (ldr x9, [x19, #0x38]; cbz x9), the
    # neighboring CurrentTime/EndTime accesses (+0x474/+0x478/+0x594), and the
    # 7-instruction engine-rate window before truncation.
    img, text_end = module.image, module.text_end
    anchor = bytes.fromhex('294c221e150140b9')  # fcsel s9, s1, s2, mi; ldr w21, [x8]
    hits = []
    at = img.find(anchor, 0, text_end)
    while at >= 0:
        if at % 4 == 0 and at >= 0x48 and at + 28 <= text_end:
            w0, w1, adrp_w, ldr_w, w4, w5, w6 = struct.unpack_from('<7I', img, at)
            if (w0 == 0x1e224c29 and w1 == 0xb9400115
                    and (adrp_w & 0x9f00001f) == 0x90000008
                    and (ldr_w & 0xffc003ff) == 0xf9400108
                    and (w4, w5, w6) == (0xbd47a901, 0x1e210800, 0x1e380016)):
                pre = struct.unpack_from('<18I', img, at - 0x48)
                has_player = any(
                    pre[k] == 0xf9401e69 and (pre[k + 1] & 0xff00001f) == 0xb4000009
                    for k in range(len(pre) - 1)
                )
                if has_player and 0x91165128 in pre and 0xbd447921 in pre and 0x9111d128 in pre:
                    hits.append(at)
        at = img.find(anchor, at + 4, text_end)
    if len(hits) != 1:
        raise MatchError(f'expected 1 Pikmin 4 sequence fade scheduler site, found {len(hits)}')
    site = hits[0]
    return site, {'orig': bytes(img[site:site + 28]).hex()}


def sequence_fade_rate(ctx):
    # The fade duration is in seconds. The end and current positions are in
    # sequence frames, so use the playback position's input FFrameRate.
    # Enter before the two instructions that prepare the normal sequence end.
    # The alternate path joins at the second instruction and keeps its clock.
    site = ctx.base
    ctx.site(site, ctx.found['orig'])
    start = ctx.here()
    ctx.emit(0x1e224c29)  # fcsel s9,s1,s2,mi: original end subframe
    ctx.emit(0xb9400115)  # ldr w21,[x8]: original end frame
    ctx.emit(LDRX(8, 19, 0x38 // 8))  # the sequence player tested above
    for word in (
        0xb9458109,  # ldr w9,[x8,#0x580]: numerator
        0xb9458508,  # ldr w8,[x8,#0x584]: denominator
        0x1e220121,  # scvtf s1,w9
        0x1e220102,  # scvtf s2,w8
        0x1e221821,  # fdiv s1,s1,s2
        0x1e210800,  # fmul s0,s0,s1: fade duration in sequence frames
    ):
        ctx.emit(word)
    ctx.emit(B(ctx.here(), site + 0x18))  # original truncation and comparison
    ctx.put(site, [B(site, start)], 'cutscene fade scheduling uses the sequence frame rate')


MATCH_STUBS = {'main': [
    {'name': 'cutscene fade scheduling uses the sequence frame rate',
     'anchor': 'unwound-less fade scheduler 7-instruction signature with [x19, #0x38] sequence player prologue',
     'locate': _locate_sequence_fade_rate,
     'stub': sequence_fade_rate,
     'reviewed': [
         {'orig': '294c221e150140b9c81804f0084144f901a947bd0008211e1600381e'},  # 1.1.1 main+0x1ca4590
         {'orig': '294c221e150140b9c80904f0084144f901a947bd0008211e1600381e'},  # 1.0.0 main+0x1c47d7c
     ]},
]}

BINDING = [
    {'what': 'cutscene fade scheduling uses the sequence frame rate', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the title's fade scheduler compares sequence-frame positions after converting seconds with the engine frame rate",
     'checked': '1.0.0 (main+0x1c47d7c) and 1.1.1 (main+0x1ca4590) structural match and rewrite parity offline; 1.1.1 runtime trace of the fade trigger, sequence rate and opacity'},
]
