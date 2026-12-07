"""Romancing SaGa 3's frame-counted script and transition timers at 60 fps."""

from nso_asm import ADRP, B, BL, CBNZW, LDP, LDP_POST, LDRX, STP, STP_PRE


def timing_steps(ctx, gs_slot):
    """Emit a leaf that returns the transition step in w16 and script tick in w17."""
    pointer, level, levels, stride, count = ctx.unity_qs
    start = ctx.here()
    stock = start + 21 * 4
    ctx.emit(ADRP(16, ctx.here(), pointer))
    ctx.emit(LDRX(16, 16, (pointer & 0xfff) // 8))
    ctx.emit(CBNZW(16, ctx.here(), stock) ^ 0x81000000)  # cbz x16
    ctx.emit(0xb9800211 | (level // 4 << 10))  # ldrsw x17, [x16, level]
    ctx.emit(LDRX(16, 16, levels // 8))
    ctx.emit(CBNZW(16, ctx.here(), stock) ^ 0x81000000)  # cbz x16
    ctx.emit(0x5280000f | (stride << 5))  # mov w15, stride
    ctx.emit(0x9b0f4230)  # madd x16, x17, x15, x16
    ctx.emit(0xb9400210 | (count // 4 << 10))  # ldr w16, [x16, count]
    ctx.emit(0x51000610)  # sub w16, w16, #1
    ctx.emit(CBNZW(16, ctx.here(), stock))
    ctx.emit(ADRP(17, ctx.here(), gs_slot))
    ctx.emit(LDRX(17, 17, (gs_slot & 0xfff) // 8))
    ctx.emit(LDRX(17, 17))  # GS's managed class
    ctx.emit(CBNZW(17, ctx.here(), stock) ^ 0x81000000)  # cbz x17
    ctx.emit(LDRX(17, 17, 0xa0 // 8))  # static fields
    ctx.emit(CBNZW(17, ctx.here(), stock) ^ 0x81000000)  # cbz x17
    ctx.emit(0xb9400e31)  # ldr w17, [x17, #12] (GS.m_framecount)
    ctx.emit(0x12000231)  # and w17, w17, #1
    ctx.emit(0x52800030)  # mov w16, #1
    ctx.emit(0xd65f03c0)  # ret
    assert ctx.here() == stock
    ctx.emit(0x52800050)  # mov w16, #2
    ctx.emit(0x52800031)  # mov w17, #1
    ctx.emit(0xd65f03c0)  # ret
    return start


def correct_timers(ctx):
    if any(address is None for address in ctx.others.values()) or ctx.unity_qs is None:
        return
    functions = ctx.others
    steps = timing_steps(ctx, ctx.address(functions['GS.SwapBuffer'] + 0xc4))

    def start_stub():
        start = ctx.here()
        ctx.emit(STP_PRE(15, 16, 31, -32))
        ctx.emit(STP(17, 30, 31, 16))
        ctx.emit(BL(ctx.here(), steps))
        return start

    def restore():
        ctx.emit(LDP(17, 30, 31, 16))
        ctx.emit(LDP_POST(15, 16, 31, 32))

    def advance(site, original, register, reason):
        ctx.site(site, original)
        start = start_stub()
        # Keep the ADD's width and operands. Use the step register in place of its immediate.
        add = int.from_bytes(bytes.fromhex(original), 'little')
        ctx.emit((add & 0x800003ff) | 0x0b000000 | (register << 16))
        restore()
        ctx.emit(B(ctx.here(), site + 4))
        ctx.put(site, [B(site, start)], reason)

    intro = functions['Openning.Update']
    movie = functions['EventUtil.UpdateSSMovie']
    script = ctx.base
    advance(intro + 0x2ac, '28050011', 17, 'opening logo timer advances on game ticks')
    advance(intro + 0x418, '09050011', 17, 'second opening logo timer advances on game ticks')
    advance(movie + 0x1c8, '08050011', 17, 'sprite movie opacity timer advances on game ticks')
    advance(script + 0x1f0, '08050091', 17, 'script virtual frame counts game ticks')
    advance(functions['Field.UpdateEventScroll'] + 0x48, '29050011', 17, 'scripted camera scroll advances on game ticks')

    for offset, after in ((0x15c, 0x174), (0x2a4, 0x324)):
        site = script + offset
        ctx.site(site, '08050071')  # subs w8, w8, #1
        start = start_stub()
        ctx.emit(CBNZW(17, ctx.here(), ctx.here() + 16))
        restore()
        ctx.emit(B(ctx.here(), script + after))  # skip the store and expiry handling on a draw-only tick
        restore()
        ctx.emit(0x71000508)  # subs w8, w8, #1
        ctx.emit(B(ctx.here(), site + 4))
        ctx.put(site, [B(site, start)], 'script countdown and expiry advance on game ticks')

    for function, offset, original in (
        ('EventUtil.UpdateFade', 0x64, '21090011'),
        ('GS.UpdateFade', 0xe0, '21090011'),
        ('GS.TransitionUpdate', 0xa0, '21090011'),
        ('GS.FlashUpdate', 0x64, '21090011'),
        ('GS.SwapBuffer', 0x128, '21090011'),
        ('BattleFader.Fader', 0x5c, '01090011'),
    ):
        advance(functions[function] + offset, original, 16, f'{function} advances one 60 Hz step per draw')

    for offset, function in ((0x178, 'ScriptDrive.Process1Step'), (0x1b0, 'ActionVM.Process1Action')):
        site = script + offset
        target = functions[function]
        ctx.site(site, BL(site, target).to_bytes(4, 'little').hex())
        start = start_stub()
        ctx.emit(CBNZW(17, ctx.here(), ctx.here() + 20))
        restore()
        ctx.emit(0x2a1f03e0)  # mov w0, wzr
        ctx.emit(0xd65f03c0)  # ret
        restore()
        ctx.emit(B(ctx.here(), target))
        ctx.put(site, [BL(site, start)], f'{function} runs on game ticks')

    # These void updates change state that separate draw routines consume every frame.
    for function, prologue, reason in (
        ('SSObject.Update', 'f50f1df8', 'sprite animation frame indices advance on game ticks'),
        ('Field.CharaUpdate', 'f85fbca9', 'character position advances on game ticks'),
    ):
        site = functions[function]
        ctx.site(site, prologue)
        start = start_stub()
        ctx.emit(CBNZW(17, ctx.here(), ctx.here() + 16))
        restore()
        ctx.emit(0xd65f03c0)  # ret
        restore()
        ctx.emit(int.from_bytes(bytes.fromhex(prologue), 'little'))
        ctx.emit(B(ctx.here(), site + 4))
        ctx.put(site, [B(site, start)], reason)
    ctx.fps_ready = True


def versions(size, update, base):
    return {'size': size, 'fingerprints': [update, base]}


# Each layout and site was checked in v131072 and v0. Matching the entire set is required before enabling the engine's frame target.
MATCH_STUBS = {'main': [{
    'name': 'script and transition timing under the Unity 60 fps target',
    **versions(0x338, '8be1c5d932ed93f37050e7f2a2a779dd0d684707d5e875b2efa60807a5b6f646',
               '29bbc94db5c66c3fb1ed4383b51c222c84b76089fe30b0e224daaaaed1d39cd7'),
    'others': {
        'GS.SwapBuffer': versions(0x708, '1eca15031dd7eebe5690c905a599aeaf8ee93d18b290dd5d670db7accd8313a5',
                                  '926542ef45252c89817f495f869950f40f9ca735f14808ee92de34ab2ec3c0d2'),
        'Openning.Update': versions(0x8d8, '98dba54868baf2c9f7cf283f17369a142c5448750dae5a4b1371a3ce3e5b19ca',
                                     '88f46e009272cb3c821cce20f472e21756b4eae9cbc145d2e2855ce7d5343790'),
        'EventUtil.UpdateSSMovie': versions(0x28c, '6638ae7c1654f9b6315d940859fcb7193447a707305c09a7ad6b3bd66ba6b8b6',
                                            '981fe0efe2e040e1323632191db75a97f7147339530170d4152106982228b9bb'),
        'EventUtil.UpdateFade': versions(0x1b8, '41440d4850d33dc77e07fcd9c215ddd22b7720dbfd9b0bf0abb4d6e868414fb0',
                                         'fc52ee430b8521f64efa29036057da08fc4e0c69a41856ebcddcb14c3db85d70'),
        'GS.UpdateFade': versions(0x2f4, '8bae364261a73d355a061d154aaaef62190c3b4bd176b0efb7a26aff0e4339ae',
                                   '41acb479040b3299a06f4190412d1576b14907294b65649981adaad897dd8109'),
        'GS.TransitionUpdate': versions(0x868, '4f24c8f3c302db27b6f42e90cb0873b8c7d151a31c522f1ebc83ee34d2b718ea',
                                         '0cd8f8710c288cdb0819e7f77f78a3ab0728391e2e1c9390639fa0b366925610'),
        'GS.FlashUpdate': versions(0x1c0, 'bf66c8db4e4a29ecfbbd1cf7756b6487901d93b7f3110a2e24c167995f314e89',
                                    '17ea445e8b04dd05ad632d0d62d81524d0280b6d71da30785c5bb8ce746924f5'),
        'BattleFader.Fader': versions(0x2dc, 'cd31a84e6237ea0116cfa0eb6ff55b18cc903277292556cafc8581bde5a16506',
                                       'de3dae56e3e9c20ecc4aa6ae21a3efc581391346d0b364831e00b6f6e0b12fe4'),
        'ScriptDrive.Process1Step': versions(0x348, 'ad10daeb35684e1e32f42cf927a8f371a85c3dc8c8f439693bb604c1143b4e12',
                                             '918b1c6455a2a1a37329701f2ac4852835a3efe9de51278c236caba22eac56cb'),
        'ActionVM.Process1Action': versions(0x5d4, 'dab2e63b9dcb8fae122e79e1e60f3a5360ba0e9c9552184fe22ff24a2c163d90',
                                            'aff315d1c0243642013bb2c8c682efc5a9c51b628778fa9cdcf5f1d0ed753815'),
        'SSObject.Update': versions(0x118, 'e1a42fd60bb289fdf617e640db4d156290db4fa01c69389cf5dec16877ae210f',
                                     '77e2bee966d9acba219c8c4cbce847cb550bd09866e344c6719ae2474f69a1ec'),
        'Field.CharaUpdate': versions(0x584, 'efc8817bec30f2bdac4073143790d93e8bb1acaf8fce16dbd152a2b3ca731dc1',
                                       'fc62e5c30a5bea49ecabb181a073aa5ffbd3bf24a5d7995e5aac78a9f93908ce'),
        'Field.UpdateEventScroll': versions(0xfc, '0620d948ef24f52adb8fa031b38315b25044867332366f6c08ce349eba9662b2',
                                            'fbb6002f4e31396ef86ca72a13018c9e3b670cc9cff30283773c8b8ade3325a6'),
    },
    'stub': correct_timers,
    'fps_required': True,
}]}

BINDING = [{
    'what': 'script and transition timing under the Unity 60 fps target',
    'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
    'why': 'Scripts, sprites and field movement count 30 Hz game ticks. Fades use a 60 Hz counter. Preserve their cadence while drawing at 60 fps.',
    'checked': 'function identities, instruction sites and caller edges in Switch 1.0.0 and 1.0.2',
}]
