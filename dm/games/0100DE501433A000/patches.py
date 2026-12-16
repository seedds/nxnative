# Tetris Effect: Connected: patches to the game's main module, located structurally.
import struct
from nso_asm import B, MOVX
from nso_match import MatchError, adrp_add_target

_redpoint_eos_u16 = 'RedpointEOS\0'.encode('utf-16-le')


def _is_epilogue_word(w):
    """True if `w` is a stack restore (`ldp`/`ldr` [sp, #...]) or `add sp, sp, #...`."""
    return (
        (w & 0xffc003ff) == 0x910003ff       # add sp, sp, #imm
        or (w & 0xffc003e0) == 0xa94003e0    # ldp xA, xB, [sp, #imm]
        or (w & 0xffc003e0) == 0xf94003e0    # ldr xA, [sp, #imm]
    )


def _locate_eos_delegate_guard(module):
    # Locate the game-mode RedpointEOS subsystem lookup (no unwind entry in 1.0.0)
    # and its delegate registration + epilogue so offline startup skips the null dereference.
    img, text_end = module.image, module.text_end
    sig = bytes.fromhex('082d40f900013fd6')  # ldr x8, [x8, #0x58]; blr x8
    hits = []
    at = img.find(sig, 0, text_end)
    while at >= 0:
        if at % 4 == 0 and at >= 0x60 and at + 0x100 <= text_end:
            site = at + 8
            w0, w1, w2, w3 = struct.unpack_from('<4I', img, site)
            reg = w0 & 0x1f
            if ((w0 & 0xffffffe0) == 0xaa0003e0 and 19 <= reg <= 28
                    and w1 == 0xaa1f03e0
                    and w2 in (0x321c07e1, 0x52800601)
                    and w3 == 0x2a1f03e2):
                has_eos = any(
                    (target := adrp_add_target(img, p)) is not None
                    and img[target:target + len(_redpoint_eos_u16)] == _redpoint_eos_u16
                    for p in range(at - 0x60, at - 4, 4)
                )
                deref = (0xf9400008 | (reg << 5), 0xf940bd08, 0xaa0003e0 | (reg << 16), 0xd63f0100)
                deref_at = next(
                    (p for p in range(at + 24, min(at + 0x90, text_end - 16), 4)
                     if struct.unpack_from('<4I', img, p) == deref),
                    None,
                )
                if has_eos and deref_at is not None:
                    ret_at = next(
                        (p for p in range(deref_at + 16, min(at + 0x100, text_end), 4)
                         if struct.unpack_from('<I', img, p)[0] == 0xd65f03c0),
                        None,
                    )
                    if ret_at is not None:
                        leave = next(
                            (p for p in range(ret_at - 4, deref_at + 12, -4)
                             if (struct.unpack_from('<I', img, p)[0] & 0xffc07fff) == 0xa9407bfd),
                            None,
                        )
                        if leave is not None and ret_at - leave <= 0x20:
                            epilogue = struct.unpack_from(f'<{(ret_at - leave) // 4}I', img, leave)
                            if all(_is_epilogue_word(w) for w in epilogue):
                                hits.append((site, leave, reg, bytes(img[leave:ret_at + 4]).hex()))
        at = img.find(sig, at + (4 if at % 4 == 0 else 1), text_end)
    if len(hits) != 1:
        raise MatchError(f'expected 1 RedpointEOS delegate guard site, found {len(hits)}')
    site, leave, reg, leave_orig = hits[0]
    return site, {
        'leave_delta': leave - site,
        'reg': reg,
        'site_orig': bytes(img[site:site + 4]).hex(),
        'leave_orig': leave_orig,
    }


def _skip_missing_eos_delegate(ctx):
    # The game mode looks up RedpointEOS while starting offline. Its delegate
    # registration dereferences the result even when the subsystem is absent.
    # Leave through the original epilogue before allocating the delegate.
    site = ctx.base
    leave = ctx.base + ctx.found['leave_delta']
    reg = ctx.found['reg']
    ctx.site(site, ctx.found['site_orig'])
    ctx.site(leave, ctx.found['leave_orig'])

    guard = ctx.here()
    ctx.emit(0xB5000040)  # cbnz x0, .+8: keep the original registration path
    ctx.emit(B(ctx.here(), leave))
    ctx.emit(MOVX(reg, 0))
    ctx.emit(B(ctx.here(), site + 4))
    ctx.put(site, [B(site, guard)], 'offline startup: skip delegate registration when RedpointEOS is absent')


MATCH_STUBS = {'main': [
    {'name': 'guard delegate registration when RedpointEOS is absent',
     'anchor': 'unwound-less RedpointEOS GetOnlineSubsystem lookup + delegate epilogue',
     'locate': _locate_eos_delegate_guard,
     'stub': _skip_missing_eos_delegate,
     'reviewed': [
         {'leave_delta': 0x9e451c - 0x9e4464, 'reg': 20, 'site_orig': 'f40300aa',
          'leave_orig': 'fd7b43a9f50b40f9f44f42a9ff030191c0035fd6'},  # 1.0.0 main+0x9e4464 (mov x20, x0)
     ]},
]}

BINDING = [
    {'what': 'guard delegate registration when RedpointEOS is absent',
     'now': 'game', 'goal': 'game', 'purpose': 'runtime',
     'why': 'the game dereferences the null RedpointEOS subsystem during offline startup',
     'checked': '1.0.0 startup with and without the stub, disassembly of the subsystem lookup and epilogue, and structural rewrite parity offline'},
]
