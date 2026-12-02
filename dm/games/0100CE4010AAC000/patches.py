"""Keep the CFlat gameplay loop at 30 Hz when Unity renders at 60 fps."""
from nso_asm import ADDI, ADRP, B, BEQ, BL, CBNZW, LDP, LDP_POST, STP, STP_PRE


timing = 'CFlat gameplay ticks under the Unity 60 fps target'
ret = 0xd65f03c0


def load_target(ctx, target):
    ctx.emit(ADRP(16, ctx.here(), target))
    ctx.emit(0xb9400210 | ((target & 0xfff) // 4 << 10))  # ldr w16,[x16,#lo]
    ctx.emit(0x7100f21f)  # cmp w16,#60


def correct_timing(ctx):
    if any(address is None for address in ctx.others.values()) or ctx.unity_target is None:
        return
    target = ctx.unity_target
    clock = ctx.others['Unity TimeManager frame update'] + 0x50
    update = ctx.base
    late_update = ctx.others['CFlatEngine.LateUpdate']
    ctx.site(clock, '68d240b9')  # ldr w8,[x19,#0xd0]: Time.captureFramerate
    ctx.site(update, 'f44fbea9')
    ctx.site(update + 0xac, '602a40f9')  # ldr x0,[x19,#0x50]: the PadController instance
    ctx.site(late_update, 'f657bda9')

    # BootController sets the capture clock to 30. At 60 fps use elapsed time for Unity's updates.
    capture = ctx.here()
    ctx.emit(0xb940d268)  # ldr w8,[x19,#0xd0]
    load_target(ctx, target)
    ctx.emit(0x1a8803e8)  # csel w8,wzr,w8,eq
    ctx.emit(B(ctx.here(), clock + 4))
    ctx.put(clock, [B(clock, capture)], 'Use elapsed time in Unity at 60 fps')

    # Both callbacks see the same wall clock and previous-frame delta. Run the pair when a
    # 30 Hz boundary was crossed, even if a draw took longer than one display refresh.
    tick = ctx.here()
    ctx.emit(STP_PRE(29, 30, 31, -16))
    ctx.emit(ADDI(29, 31, 0))
    ctx.emit(BL(ctx.here(), ctx.others['Unity GetTimeManager']))
    for word in (
        0xfd403800,  # ldr d0,[x0,#0x70]: real seconds at the start of the frame
        0xbd407c01,  # ldr s1,[x0,#0x7c]: real seconds since the previous frame
        0x1e22c021,  # fcvt d1,s1
        0x1e613801,  # fsub d1,d0,d1
        0x1e67d002,  # fmov d2,#30
        0x1e620800,  # fmul d0,d0,d2
        0x1e620821,  # fmul d1,d1,d2
        0x9e700008,  # fcvtms x8,d0: floor(now * 30)
        0x9e700029,  # fcvtms x9,d1: floor(previous * 30)
        0xeb09011f,  # cmp x8,x9
        0x1a9fd7e0,  # cset w0,gt
        LDP_POST(29, 30, 31, 16),
        ret,
    ):
        ctx.emit(word)

    # PadController samples at 30 Hz with CFlat, but Unity menus read its cached edges
    # every draw. Expire those edges before a draw without a new sample.
    clear_pad_edges = ctx.here()
    for word in (
        0xf9402810,  # ldr x16,[x0,#0x50]    CFlatEngine's PadController
        0xb40000f0,  # cbz x16,return
        0xf9401210,  # ldr x16,[x16,#0x20]   PadController.currentPadStatus
        0xb40000b0,  # cbz x16,return
        0xb900161f,  # str wzr,[x16,#0x14]   m_down
        0xf900121f,  # str xzr,[x16,#0x20]   m_downButtonAnalog and m_up
        0xb9002a1f,  # str wzr,[x16,#0x28]   m_repeat
        0xf9001a1f,  # str xzr,[x16,#0x30]   m_debugDown and m_debugRepeat
        ret,
    ):
        ctx.emit(word)

    for site, prologue, name in (
        (update, STP_PRE(20, 19, 31, -32), 'CFlatEngine.Update'),
        (late_update, STP_PRE(22, 21, 31, -48), 'CFlatEngine.LateUpdate'),
    ):
        start = ctx.here()
        load_target(ctx, target)
        branch = ctx.here()
        run = branch + 10 * 4
        ctx.emit(BEQ(branch, run) ^ 1)  # b.ne: the original path at the stock rate
        ctx.emit(STP_PRE(0, 1, 31, -32))
        ctx.emit(STP(29, 30, 31, 16))
        ctx.emit(ADDI(29, 31, 16))
        ctx.emit(BL(ctx.here(), tick))
        ctx.emit(0x2a0003f0)  # mov w16,w0
        ctx.emit(LDP(29, 30, 31, 16))
        ctx.emit(LDP_POST(0, 1, 31, 32))
        ctx.emit(CBNZW(16, ctx.here(), run))
        ctx.emit(B(ctx.here(), clear_pad_edges) if site == update else ret)
        assert ctx.here() == run
        ctx.emit(prologue)
        ctx.emit(B(ctx.here(), site + 4))
        ctx.put(site, [B(site, start)], f'{name}: run at 30 Hz while Unity renders at 60 fps')
    ctx.fps_ready = True


MATCH_STUBS = {'main': [{
    'name': timing,
    'size': 0x258,  # CFlatEngine.Update
    'fingerprints': [
        '361767eaa658393b5332723e0167b4a0ec57fd05558127dd3da961ffe9157e98',  # 1.0.3
        '1b1d6975316e927bbc7f6b1e5f201dca2f7b336d421bc1fec4ac19472a1d07fd',  # 1.0.0
    ],
    'others': {
        'PadController.UpdatePad': {'size': 0x274, 'fingerprints': [
            'f8a279e0cafb81f2bf6cf511fa19323380e9a09da7ac9084f2fa0474509482a7',
            '87ffe28cff31a8968512b563bd1222b984fa201631c0833fb307f4cb2b75103d',
        ]},
        'CFlatEngine.LateUpdate': {'size': 0x1a0, 'fingerprints': [
            '402020a60429b706344570ce891cfbabcf865164c31c638a52d6415ce632f86c',
            '66a43a1161b9aa11428ebd077c1d103660f656f5f73a7bff9286dac329adf4dd',
        ]},
        'Unity TimeManager frame update': {'size': 0x218, 'fingerprints': [
            'bca2aebab3f363a0112212ab78a7aabf91fd03651b5075ba02a13ef648e86349',
        ]},
        'Unity GetTimeManager': {'size': 0x18, 'fingerprints': [
            '5117c77ac68203d2be9cb1b5c15fe8aa26447257225f9c005250308146770cc3',
        ]},
    },
    'stub': correct_timing,
    'fps_required': True,
}]}

BINDING = [{
    'what': timing, 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
    'why': 'Crystal Chronicles sets a 30 Hz capture clock and advances its CFlat gameplay and fades in two per-draw callbacks. '
           'Give Unity elapsed time, keep the paired callbacks on 30 Hz ticks and expire input edges between them.',
    'checked': 'Switch 1.0.0 and 1.0.3 CFlat callbacks, Unity timing code and pad status layout',
}]
