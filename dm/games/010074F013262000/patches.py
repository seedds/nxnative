# Xenoblade Chronicles 3: rewriter changes to its own modules.
# Nintendo SDK module changes belong to dm/tools/sdk_patches.py.
from monolith_fps import REVIEWED as _monolith_implementations
from nso_asm import ADRP as _adrp, B as _b, BEQ as _beq, LDRX as _ldrx

CUTS = {
    # 2.2.0 / 2.2.1 share this main build ID (issue #847; see README.md).
    # nninitStartup reserves 60 GB for Monolith's allocator. Its first
    # arena reserves 4 GB + 128 KB, maps the first 128 KB for bookkeeping, and
    # takes additional pages on demand. iOS cannot reserve that address space.
    # The original arena commits 203 MB at the title and 225 MB in the opening
    # battle. A 1 GB first arena inside a 4 GB container leaves too little room
    # for the battle's 390 MB core buffer: its 512 MB virtual window ends
    # 70.75 MB past the container (12429a4, before any physical mapping).
    # Reserve 512 MB for the first arena and 4 GB for the container, changing
    # the bump increment, subtraction and stored capacity together. This is
    # an address-space adaptation; physical limits still follow the Switch
    # pool. Later-game allocation peaks remain to test.
    '82d187fe9ef9be921b8e1b1cddf7bd28': [
        (0x128e58c, 'e001c0d2', '2000c0d2', 'malloc address region: 60 GB to 4 GB'),
        (0x1241870, 'e98340b2', 'e9ff9fd2', 'first arena bump size, low part: mov x9,#0xffff'),
        (0x1241880, '4900a0f2', '4900a4f2', 'first arena bump size: 512 MB + 128 KB + 64 KB - 1'),
        (0x12418d8, 'e97b5fb2', 'e98361b2', 'first arena subtraction, sign extension'),
        (0x12418dc, 'c9ffbff2', 'c9ffbbf2', 'first arena subtraction: -(512 MB + 128 KB)'),
        (0x12418e8, '2800c0f2', '4800a4f2', 'first arena stored capacity: 512 MB + 128 KB'),
    ],
}

# All six cuts exist only to fit an iPhone's 4.375 GB alias region (mem_alias). On the Mac, whose
# alias region is the Switch's 64 GB, the loader restores the original instructions at load so the
# game keeps Monolith's 60 GB layout (docs/reference/memory.md, Cuts that only fit an iPhone's alias region).
ALIAS_CUTS = {
    '82d187fe9ef9be921b8e1b1cddf7bd28': [0x128e58c, 0x1241870, 0x1241880, 0x12418d8, 0x12418dc, 0x12418e8],
}


def _event_completion_step(ctx):
    track = ctx.others['blocking event tracks']
    setter = ctx.others['Monolith interval setter']
    if track is None or setter is None:
        return

    # Both checks add 1/30 s to the authored end time. A clamped event
    # timeline can never reach that margin with a 60 Hz step. Use the shorter
    # nominal step in one-vsync mode and keep the original margin otherwise.
    interval_slot = ctx.address(setter)
    for site, original in ((track + 0x210, 'a102271e'), (ctx.base + 0x34, '0101271e')):
        ctx.site(site, original)
        stub = ctx.here()
        ctx.emit(int.from_bytes(bytes.fromhex(original), 'little'))  # fmov s1, w21 / w8 (1/30 s)
        # Both sites overwrite s2 before reading it, and x8 is dead here.
        ctx.emit(_adrp(8, ctx.here(), interval_slot))
        ctx.emit(_ldrx(8, 8, (interval_slot & 0xfff) // 8))
        ctx.emit(0xb9400108)  # ldr w8, [x8]
        ctx.emit(0x7100051f)  # cmp w8, #1
        ctx.emit(_beq(ctx.here(), ctx.here() + 12) | 1)  # b.ne to the return branch
        ctx.emit(0x1e2c1002)  # fmov s2, #0.5
        ctx.emit(0x1e220821)  # fmul s1, s1, s2
        ctx.emit(_b(ctx.here(), site + 4))
        ctx.put(site, [_b(site, stub)], 'event completion margin follows the native frame interval')
    ctx.fps_ready = True


_interval_setter = next(impl.setter for impl in _monolith_implementations if impl.name == 'Monolith 3')

MATCH_STUBS = {'main': [
    {'name': 'event completion follows the native frame interval', 'size': 0x1a8,
     'fingerprints': ['d580ffcdde3db10dc92ed33fefa0463c8868dea3b9108d8cd542ef7e78e0dbeb',
                      '0b7a4beb9a4cdb40fc8ede37c191208792d87894b7df046570c521e973903e73'],
     'others': {
         'blocking event tracks': {'size': 0x3a8,
                                   'fingerprints': ['30315c8047cfc027c685b89046031e7f32770a915ab1951ea7c9548b754ab133',
                                                    '2effb4698c2e032415a29f17f2a4da7689cbbdc54546bb6b08afcfcb7a885c38']},
         'Monolith interval setter': {'size': _interval_setter.size, 'fingerprints': [_interval_setter.fingerprint]},
     },
     'stub': _event_completion_step, 'fps_required': True},
]}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': 'malloc region 60 GB → 4 GB and its first arena', 'now': 'build', 'goal': 'game', 'purpose': 'address space',
     'why': "Monolith's own allocator; its constants span two functions (a multi-function rule). The cause, an iPhone's address space, is a platform limit"},
    {'what': 'event completion follows the native frame interval', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "XC3's event player adds a fixed 1/30 s margin in two completion checks. Both must use the shorter nominal margin at the engine's one-vsync interval.",
     'checked': 'both event checks and the Monolith interval setter in 1.0.0 and 2.2.1'},
]
