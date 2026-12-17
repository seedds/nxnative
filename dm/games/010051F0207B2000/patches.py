# Tomodachi Life: Living the Dream (010051F0207B2000)
import struct

from nso_asm import ADRP, B, LDRX, STRX
from nso_match import MatchError


def _branch_target(pc, word):
    """Return signed target of a b.cond instruction, or None."""
    if (word & 0xff000010) != 0x54000000:
        return None
    imm = (word >> 5) & 0x7ffff
    if imm & (1 << 18):
        imm -= 1 << 19
    return pc + imm * 4


def _locate_interval_controller(module):
    """Locate the frame-interval controller structurally across updates."""
    img, text_end = module.image, module.text_end
    matches = []
    # Fixed instruction sequences verified on 1.0.0 (0x28b2b8) and 1.0.4 (0x27f474):
    # entry guard -> scvtf s0, x8 -> 60.0f ticks conversion; apply block -> nvnWindowSetPresentInterval.
    entry_seq = struct.pack('<5I', 0x39416009, 0xaa0103f3, 0x7100013f, 0xf9408c28, 0xfa400904)
    apply_seq = struct.pack('<4I', 0x52800788, 0xb9402409, 0xb9004014, 0x1ad40d0a)
    tail_seq = struct.pack('<3I', 0xf940aa68, 0x3942a109, 0x6b34013f)
    scale_bytes = struct.pack('<I', 0x52a84e08)   # mov w8, #0x42700000 (60.0f)

    for start, end in module.functions.items():
        if end > text_end or end - start > 0x1000:
            continue
        body = img[start:end]
        e_off = body.find(entry_seq)
        if e_off < 0 or e_off % 4 or body.find(entry_seq, e_off + 4) >= 0:
            continue
        site_off = e_off + 24
        if site_off + 4 > len(body):
            continue
        b_le, scvtf = struct.unpack_from('<2I', body, e_off + 20)
        if (b_le & 0xff00001f) != 0x5400000d or scvtf != 0x9e220100:   # b.le <exit>; scvtf s0, x8
            continue
        if scale_bytes not in body[site_off:site_off + 0x20]:
            continue
        a_off = body.find(apply_seq, site_off)
        if a_off < 0 or a_off % 4 or body.find(apply_seq, a_off + 4) >= 0:
            continue
        t_off = body.find(tail_seq, a_off)
        if t_off < 0 or t_off % 4 or t_off + 20 > len(body):
            continue
        b_ne, str_fw = struct.unpack_from('<2I', body, t_off + 12)
        if (b_ne & 0xff00001f) != 0x54000001 or str_fw != 0xb9008a74:  # b.ne <set_present>; str w20, [x19, #0x88]
            continue
        set_target = _branch_target(start + t_off + 12, b_ne)
        if set_target is None or not (start <= set_target <= end - 36):
            continue
        set_off = set_target - start
        s0, s1, s2 = struct.unpack_from('<3I', body, set_off)
        if s0 != 0xf9403900 or s1 != 0x3902a114 or (s2 & 0xff00001f) != 0xb4000000:
            continue   # ldr x0, [x8, #0x70]; strb w20, [x8, #0xa8]; cbz x0, ...
        set_words = struct.unpack_from('<6I', body, set_off + 12)
        if 0x12001e81 not in set_words or 0xd63f0100 not in set_words:  # and w1, w20, #0xff; blr x8
            continue
        # Verify scratch registers x16/x17 are untouched between function entry and site_off.
        if any(insn.reg_name(r) in ('x16', 'x17', 'w16', 'w17')
               for insn in module.md.disasm(body[:site_off], start)
               for regs in insn.regs_access() for r in regs):
            continue
        matches.append((start, {'site': site_off, 'apply_interval': a_off}))

    if len(matches) != 1:
        raise MatchError(f'{len(matches)} matching interval-controller functions (need exactly one)')
    return matches[0]


def frame_step(ctx):
    # The controller measures CPU time before present. Give its interval store the host's step
    # instead. The same store feeds the game's update clock and the rest of the NVN present path.
    # x16 and x17 are unused at site_off (verified by _locate_interval_controller).
    site = ctx.base + ctx.found['site']
    apply_interval = ctx.base + ctx.found['apply_interval']
    ctx.site(site, '0001229e')            # scvtf s0, x8
    ctx.site(apply_interval, '88078052')  # mov w8, #60, followed by the interval store

    start = ctx.here()
    ctx.emit(ADRP(16, start, ctx.state))
    for word in (
        0xb9400211,           # ldr w17, [x16]          target fps
        0x340000f1,           # cbz w17, native        target is off
        0xb9402214,           # ldr w20, [x16, #0x20]   host step in 1/60 s units
        0x340000b4,           # cbz w20, native        no host step yet
        LDRX(17, 16, 0x30 // 8),
        0x8b344231,           # add x17, x17, w20, uxtw
        STRX(17, 16, 0x30 // 8),  # vsyncs stepped, for game-time diagnostics
    ):
        ctx.emit(word)
    ctx.emit(B(ctx.here(), apply_interval))
    ctx.emit(0x9e220100)       # native: scvtf s0, x8
    ctx.emit(B(ctx.here(), site + 4))
    ctx.put(site, [B(site, start)], 'frame interval: take the host step when active, otherwise use the native controller')


interval = 'frame interval from the host step'
MATCH_FRAME_STEP = {'main': [
    # Structurally located across updates (1.0.4 reordered two cold blocks at +0x154).
    {'name': interval,
     'anchor': 'interval controller entry guard, 60 Hz apply block, and nvnWindowSetPresentInterval tail',
     'locate': _locate_interval_controller,
     'stub': frame_step,
     'reviewed': [{'site': 0x2c, 'apply_interval': 0xa0}]},
]}

BINDING = [
    {'what': interval, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "The game's own interval controller feeds its update clock. The shared NVN pacing needs to pass its step to that controller.",
     'checked': 'unique structural match and rewritten stub on 1.0.0 and 1.0.4 (1.0.2 shares the 1.0.0 controller); 1.0.2 island timing and 1.0.4 Mac opening timing at 60 fps'},
]
