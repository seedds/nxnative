# Sonic Racing: CrossWorlds: patches to the game's main module, located structurally.
import struct
from nso_match import MatchError, adrp_add_target

single_player_rate = 'Select the native 60 fps timing mode for one-player races'

# Five 32-byte entries from the game's native frame-timing table in .rodata
# (uninitialized zero row, 25/50 mode, 30/60 mode, 50/50 mode, 60/60 mode).
_timing_table_sig = bytes(32) + bytes.fromhex(
    '190000003200000001000000020000000ad7233d0ad7a33c9a99993f01000000'
    '1e0000003c00000001000000020000008988083d8988883c0000803f01000000'
    '320000003200000001000000010000000ad7a33c0ad7a33c9a99993f03000000'
    '3c0000003c00000001000000010000008988883c8988883c0000803f03000000'
)


def _locate_single_player_rate(module):
    # Locate the timing-mode selector (`cmp wX, #1; mov wK, #1; cinc wD, wK, le`),
    # matching both the 1.00 standalone leaf beside the timing-table readers and the
    # 1.41 inlined selector that writes mode {2, sim, 2} directly.
    img, text_end = module.image, module.text_end
    tbl_at = img.find(_timing_table_sig)
    if tbl_at < 0 or img.find(_timing_table_sig, tbl_at + 1) >= 0:
        raise MatchError('unique CrossWorlds native timing table not found')

    hits = []
    pat = b'\x00\x80\x52'
    idx = img.find(pat, 5, text_end - 8)
    while idx >= 0:
        off = idx - 1
        if off % 4 == 0:
            w_prev, w0, w1, w2 = struct.unpack_from('<4I', img, off - 4)
            k = w0 & 0x1f
            d = w1 & 0x1f
            if 0x20 <= (w0 & 0xff) <= 0x3e and (w1 & 0xffffffe0) == (0x1a80c400 | (k << 16) | (k << 5)):
                if w2 == 0xd65f03c0 and w_prev == 0x7100041f and d == 0:
                    lo, hi = max(0, off - 0x200), min(text_end - 8, off + 0x200)
                    if any(adrp_add_target(img, q) == tbl_at for q in range(lo, hi, 4)):
                        hits.append((off, k, d))
                elif w_prev == (0x7100041f | (k << 5)) and off >= 0x20 and off + 36 <= text_end:
                    pre = struct.unpack_from('<7I', img, off - 0x20)
                    mode2 = next((w & 0x1f for w in pre if (w & 0xffffffe0) == 0x52800040), None)
                    g_ptr = adrp_add_target(img, off + 8)
                    g_reg = w2 & 0x1f
                    tail = struct.unpack_from('<5I', img, off + 16)
                    if (mode2 is not None and g_ptr is not None
                            and tail[0] == (0x39000400 | (g_reg << 5) | d)
                            and (0x39000000 | (g_reg << 5) | mode2) in tail[1:]
                            and (0x39000800 | (g_reg << 5) | mode2) in tail[1:]):
                        hits.append((off, k, d))
        idx = img.find(pat, idx + (4 if off % 4 == 0 else 1), text_end - 8)

    if len(hits) != 1:
        raise MatchError(f'expected 1 CrossWorlds timing-mode selector, found {len(hits)}')
    site, k, d = hits[0]
    return site, {'orig': bytes(img[site:site + 8]).hex(), 'k': k, 'd': d}


def _apply_single_player_rate(ctx):
    # The original selection requests mode 2 (30 Hz) for one player and mode 1
    # (25 Hz) for more players. Select mode 4 (60 Hz) for one player in place.
    site = ctx.base
    k, d = ctx.found['k'], ctx.found['d']
    ctx.site(site, ctx.found['orig'])
    ctx.put(site, [0x52800080 | k, 0x1a9fd400 | (k << 5) | d], single_player_rate)


MATCH_STUBS = {'main': [
    {'name': single_player_rate,
     'anchor': 'timing-table-verified 1P/MP frame-rate mode selector (leaf or inlined)',
     'locate': _locate_single_player_rate,
     'stub': _apply_single_player_rate,
     'reviewed': [
         {'orig': '2a0080524ac58a1a', 'k': 10, 'd': 10},  # 1.41 main+0x4bce820
         {'orig': '2800805200c5881a', 'k': 8, 'd': 0},    # 1.00 main+0x344ac6c
     ]},
]}

BINDING = [{
    'what': single_player_rate, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
    'why': 'Sonic chooses its simulation and Unreal rates together. The shared Unreal override alone leaves the 30 Hz race step and speeds up the countdown.',
    'checked': 'the selector and native timing table in base (1.00 main+0x344ac6c) and 1.41 (main+0x4bce820) and structural rewrite parity offline; the race startup reads the requested row to set Unreal, the race interval and the race scale',
}]
