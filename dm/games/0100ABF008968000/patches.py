"""Keep Pokémon Sword's battle animation, text and input timing at 60 Hz."""
import struct

from engine_patches import sword_shield_scheduler, sword_shield_scheduler_binding
from nso_asm import ADRP, B, BEQ, BL, CBNZW, CMPR, LDRX, STRX
from nso_match import MatchError

# The input repeat timer counts updates. Double the initial delay, repeat
# interval and live countdown together. A fresh press still fires immediately.
menu_repeat = {
    'size': 0x24,
    'fingerprints': ['1d5797097c299ea37f114d81275c3fbd386a02dd96363df2d841493cfb55e0d5'],
    'cuts': [
        (0x8, '490180d26900c0f2', '890280d2c900c0f2', 'repeat held input after 20 updates, then every 6 at 60 fps'),
        (0x18, '48018052', '88028052', 'initialize the live input repeat countdown to 20 at 60 fps'),
    ],
}


# The battle task list takes a whole-tick step in w1. The three motion tasks
# store the clamped elapsed count before converting w9 to float for easing.
# On a zero step, sample half a tick ahead without advancing the stored count
# or the completion test. w9 and the flags are dead after the conversion.
half_tick = struct.pack(
    '<4I',
    0x0b090129,  # add w9, w9, w9
    0x7100003f,  # cmp w1, #0
    0x1a891529,  # cinc w9, w9, eq
    0x1e02fd20,  # scvtf s0, w9, #1
).hex()
battle_motion = [{
    'size': 0x124,
    'fingerprints': ['c2befa71119d2406ecfd0da333b5166e8b61d8ac7586b62735e9141f6725a2bb'],
    'cuts': [(0x38, '2001221e', half_tick, 'sample battle vector motion every half tick')],
}, {
    'size': 0x250,
    'fingerprints': ['63b6f57018c3f93dcf7842da418b45a2023793c8400959853d4d839edc26ca0e'],
    'cuts': [(0x38, '2001221e', half_tick, 'sample battle arc motion every half tick')],
}, {
    'size': 0x1d8,
    'fingerprints': ['a3c3694e34ac1f2b98f66639b8b6fc5c9fadf94ce9c91595da9ec2e0627cf881'],
    'cuts': [(0x34, '2001221e', half_tick, 'sample battle camera motion every half tick')],
}]

# The send-out task advances its own curves by one per call regardless of w1.
# Its timeout counter jumps to 100 at the end of the initial delay.
send_out = {
    'size': 0x818,
    'fingerprints': ['a7fc9f2bf117d18835447e03b9b53af7789807fd3fbc26db3286162d568fa686'],
    'cuts': [
        (0x90, '0823c0d2', '8839c0d2', 'keep the send-out timeout at 100 + 360 updates'),
        (0x450, 'e80b0032', 'c8018052', 'run the first release curve over 14 updates'),
        (0x6b0, 'e80b60b2', 'c801c0d2', 'run the second release curve over 14 updates'),
    ],
}
send_out_update = {
    'size': 0x2050,
    'fingerprints': ['abef1f828a907dc688a5d40ed00c00670b98571322723eb3cffedc657610db1e'],
    'cuts': [
        (0x1930, 'a800c0d2', '4801c0d2', 'run the landing curve over 10 updates'),
        (0x1b64, '1f110071', '1f250071', 'finish the initial delay on update 10'),
        (0x1f70, '1f790071', '1ff10071', 'retain the send-out effect for 60 updates'),
    ],
}


def _scheduler_getter(module):
    # The app calls this getter immediately before dispatching the update.
    # Its caller's fingerprint covers the dispatcher's frame and clock stores.
    return module.locate_rule({
        'size': 0x10,
        'fingerprints': ['8061cf1f9035be75a7a4c72a714fd24d9f2e9d94813b501b84f9ca590a179f45'],
        'called_by': {'size': 0x70, 'call': 0x54,
                      'fingerprints': ['9316fb9e6b93497727b8861dc232d0fea209cb08d6e0325fb40160a17d3cab71']},
    })


def _timing_sites(module):
    # Both the cuts and the stubs need the same set of functions. In particular
    # a zero-step update needs half-tick sampling, and the send-out task must
    # only double its counters if the list runs on both halves of a tick.
    update = module.locate(0x728, ['a1c364e2a842f654c1980d8599e7c4bbb579dc4e0a9f9402715a829438609038'])
    reader = module.locate(0xdc, ['8e0203e38e283dfd13bf3d0521afdaf0d09164e4ebb4d0eb4d663d87873871df'])
    tick = module.locate(0x180, ['9d3baf8186e8255a9ca0e9803b1282792e7c67505e6586c5d76c350623985abd'])
    # Fingerprints normalize external branch destinations.
    if (module.text[(update + 0x5c) // 4] != BL(update + 0x5c, reader)
            or module.text[(reader + 0xb8) // 4] != BL(reader + 0xb8, tick)
            or module.text[(reader + 0xc8) // 4] != B(reader + 0xc8, tick)):
        raise MatchError('battle sequence tick calls changed')
    writer = module.locate(0x1c8, ['a1744e1e8352454275cdb983ee66b771fa832860ee528a352f992cca66ba8f08'])
    # The synchronous printer sets +0xbc around its update loop.
    module.locate(0x5c, ['dd7aabdc776c637bbecc022848e5089e4e422f57bd14dcb55319dabb985e18c8'])
    # A message window also polls synchronously without setting +0xbc.
    # Only the first call is inside the loop. The second handles normal input.
    window = module.locate(0x84, ['01067a60f25a4c64494bbdac51071074681b76024484fc5afea8e01a21119493'])
    poll = module.locate(0x13c, ['4a9469e9eab3b88dac6df4bf90f377c98bdf4a5d0e08dc387a131dda0854a142'])
    if any(module.text[site // 4] != BL(site, poll) for site in (window + 0x2c, window + 0x64)):
        raise MatchError('message window poll calls changed')
    cuts = [(module.locate_rule(rule), rule['cuts']) for rule in (menu_repeat, *battle_motion, send_out, send_out_update)]
    module.match_patch(sword_shield_scheduler)
    return cuts, (update, _scheduler_getter(module), {'reader': reader, 'tick': tick, 'writer': writer,
                                                     'window': window, 'poll': poll})


def _timing_cuts(module):
    return _timing_sites(module)[0]


def _timing_stubs(module):
    return _timing_sites(module)[1]


def _compare_60_hz(ctx, *, alternate):
    # Before dispatch, the first worker gets the same frame number and
    # scheduler as every other worker. Read that pair even if the task moves
    # between threads. x16 and x17 are scratch at all three sites.
    slot = ctx.address(ctx.found)
    ctx.emit(ADRP(16, ctx.here(), slot))
    ctx.emit(LDRX(16, 16, (slot & 0xfff) // 8))
    ctx.emit(LDRX(16, 16))
    ctx.emit(LDRX(16, 16, 0x10 // 8))
    if alternate:
        ctx.emit(0xb9436a11)  # ldr w17, [x16, #0x368] (frame)
        ctx.emit(0x370000f1)  # tbnz w17, #0, run
    ctx.emit(LDRX(16, 16, 0x360 // 8))
    ctx.emit(LDRX(16, 16, 0x20 // 8))  # update period in ns
    ctx.emit(0x528a0571)  # mov w17, #0x502b
    ctx.emit(0x72a01fd1)  # movk w17, #0xfe, lsl #16 (16,666,667)
    ctx.emit(CMPR(16, 17))


def _fixed_update(ctx, site, original, reason):
    entry = ctx.here()
    ctx.site(site, original.to_bytes(4, 'little').hex())
    _compare_60_hz(ctx, alternate=True)
    ctx.emit(BEQ(ctx.here(), ctx.here() + 12))  # even frame at 60 Hz
    run = ctx.here()
    ctx.emit(original)
    ctx.emit(B(ctx.here(), site + 4))
    ctx.put(site, [B(site, entry)], reason)
    return run


def _timing_update(ctx):
    # The original BL and tail B each advance one 60 Hz tick. Keep the tail
    # call on every frame. At 30 fps the stub forwards the first BL as well.
    site = ctx.others['reader'] + 0xb8
    tick = ctx.others['tick']
    entry = ctx.here()
    ctx.site(site, BL(site, tick).to_bytes(4, 'little').hex())
    _compare_60_hz(ctx, alternate=False)
    ctx.emit(BEQ(ctx.here(), ctx.here() + 8))
    ctx.emit(B(ctx.here(), tick))
    ctx.emit(0xd65f03c0)  # ret to the load before the tail call
    ctx.put(site, [BL(site, entry)], 'advance the battle sequence once per frame at 60 Hz')

    # The +0x530 list also drives the camera and the send-out pose. Dispatch
    # every frame, counting whole ticks only on odd frames for model lifetimes.
    site = ctx.base + 0x7c
    _fixed_update(ctx, site, 0x320003e1, 'step battle tasks by 0 and 1 on alternating 60 Hz updates')
    ctx.emit(0x52800001)  # mov w1, #0
    ctx.emit(B(ctx.here(), site + 4))

    # Only the character writer is frame-counted. Keep polling the message
    # window, including its input and choice handling, on every frame.
    run = _fixed_update(ctx, ctx.others['writer'], 0xd10103ff, 'keep the timed message character budget at 30 Hz')
    # A battle message can be drained in one frame. Returning "still printing"
    # to that loop prevents the scheduler from ever reaching the next frame.
    ctx.emit(0xb940bc10)  # ldr w16, [x0, #0xbc]
    ctx.emit(CBNZW(16, ctx.here(), run))
    # The sign window drains its own writer in one frame. Other windows
    # still use the timed path, even while this one is being drained.
    scratch = getattr(ctx, 'scratch', 0x9000100)  # Only the documentation pass lacks an allocated slot.
    slot = (scratch & 0xfff) // 8
    ctx.emit(ADRP(16, ctx.here(), scratch))
    ctx.emit(LDRX(16, 16, slot))
    ctx.emit(CMPR(16, 0))
    ctx.emit(BEQ(ctx.here(), run))
    ctx.emit(0x52800020)  # mov w0, #1 (still printing)
    ctx.emit(0xb9000020)  # str w0, [x1] (end this update's character loop)
    ctx.emit(0xd65f03c0)  # ret

    # Mark the writer only around the loop's poll. The window has saved LR.
    # Preserve the poll's w0 for the original loop check.
    site = ctx.others['window'] + 0x2c
    poll = ctx.others['poll']
    ctx.site(site, BL(site, poll).to_bytes(4, 'little').hex())
    ctx.put(site, [B(site, ctx.here())], 'finish synchronous message window text within the frame')
    ctx.emit(LDRX(16, 0, 0xa0 // 8))
    ctx.emit(ADRP(17, ctx.here(), scratch))
    ctx.emit(STRX(16, 17, slot))
    ctx.emit(BL(ctx.here(), poll))
    ctx.emit(ADRP(17, ctx.here(), scratch))
    ctx.emit(STRX(31, 17, slot))
    ctx.emit(B(ctx.here(), site + 4))


# Keep the shared scheduler available on builds without these additional matches.
MATCH_CUTS = {'main': [sword_shield_scheduler, {
    'name': 'Pokémon Sword battle motion and menu repeat',
    'fps_60': True, 'locate': _timing_cuts,
}]}
MATCH_STUBS = {'main': [{
    'name': 'Pokémon Sword battle and message clocks',
    'locate': _timing_stubs, 'anchor': 'the battle update, sequence reader and message writer',
    'others': ('reader', 'tick', 'writer', 'window', 'poll'), 'scratch': 8,
    'reviewed': [0x5d38b0], 'stub': _timing_update,
}]}
BINDING = [*sword_shield_scheduler_binding, {
    'what': MATCH_CUTS['main'][1]['name'], 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
    'checked': 'Sword 1.3.2 battle against Hop in Motostoke',
    'why': 'The battle camera and model curves need half ticks at 60 fps. Held input and send-out counters need twice as many updates.',
}, {
    'what': MATCH_STUBS['main'][0]['name'], 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
    'checked': 'Sword 1.3.2 dialogue, send-outs and move selection',
    'why': 'The sequence needs one tick per 60 Hz update. Model lifetimes and timed text count 30 Hz ticks. Synchronous text must finish within the same frame.',
}]
