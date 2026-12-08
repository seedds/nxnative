"""Compatibility patches for Skyrim's main module."""

from functools import partial

from nso_asm import ADDI, ADRP, B, BEQ, CMPR, LDRX, SUBI


def havok_startup_threads(ctx, *, frame_size, file_io_ref, input_member):
    # Both startup singletons normally enter BSThread before its Havok listener is
    # installed. If both reach it late, they leave no router for the SaveLoad thread.
    # Ignore these objects in Havok's listener for both entry and exit events.
    startup = ctx.others['game startup']
    input_init = ctx.others['input singleton initializer']
    if startup is None or input_init is None:
        return
    file_io_slot = ctx.address(startup + file_io_ref)
    input_thread = ctx.address(input_init + 0x10) + input_member
    listener = ctx.base
    prologue = SUBI(31, 31, frame_size)
    ctx.site(listener, prologue.to_bytes(4, 'little').hex())
    start = ctx.here()
    skip = start + 4 * 13
    ctx.emit(LDRX(8, 1))  # event.thread
    ctx.emit(ADRP(9, ctx.here(), file_io_slot))
    ctx.emit(LDRX(9, 9, (file_io_slot & 0xfff) // 8))  # GOT -> file I/O singleton
    ctx.emit(ADDI(9, 9, 1, sh=1))
    ctx.emit(ADDI(9, 9, 0x310))  # AsyncFileIOThread member at +0x1310
    ctx.emit(CMPR(8, 9))
    ctx.emit(BEQ(ctx.here(), skip))
    ctx.emit(ADRP(9, ctx.here(), input_thread))
    ctx.emit(ADDI(9, 9, input_thread & 0xfff))
    ctx.emit(CMPR(8, 9))
    ctx.emit(BEQ(ctx.here(), skip))
    ctx.emit(prologue)
    ctx.emit(B(ctx.here(), listener + 4))
    assert ctx.here() == skip
    ctx.emit(0x2a1f03e0)  # mov w0, wzr (continue to other listeners)
    ctx.emit(0xd65f03c0)  # ret
    ctx.put(listener, [B(listener, start)], description)


description = 'keep startup input and file I/O outside the Havok router table'

# The two listener implementations have different stack frames. Each startup
# fingerprint checks the call to the file I/O constructor, which places the
# thread at +0x1310. The input initializer places its thread in static storage.
MATCH_STUBS = {'main': [
    {'name': description, 'size': 864,  # v0 (1.0.12.517175)
     'fingerprints': ['3cacce1d53cede34e974d96b9862d7ce30edce8969c17358b392ca1c18583d7d'],
     'stub': partial(havok_startup_threads, frame_size=0x50, file_io_ref=0x84, input_member=0x498),
     'others': {
         'game startup': {'size': 6164, 'fingerprints': ['044ca04724bdb8103c3dd107310f41ec7ec81f0f323771a5d2b3b84dd928a877']},
         'input singleton initializer': {'size': 252, 'fingerprints': ['62360440d22409d9aea11a473be76ebd7909a90bb1fcad529bbde067378708b7']},
     }},
    {'name': description, 'size': 856,  # update 1.1.404.0
     'fingerprints': ['d38dcdd2abbcfd0c2a84bce18b3a72fa2e6074151c259827f9dcb5295cdf3947'],
     'stub': partial(havok_startup_threads, frame_size=0x60, file_io_ref=0x88, input_member=0x490),
     'others': {
         'game startup': {'size': 6760, 'fingerprints': ['2c14c257b4994a5c5c2656956b50e6219229fc0fc42d88771eebf95c37577114']},
         'input singleton initializer': {'size': 268, 'fingerprints': ['411c3ef2f0cf0268d40416be0c16b16916b3802d19bd793b5fa6bfdf1efc6b68']},
     }},
]}

BINDING = [
    {'what': description, 'now': 'game', 'goal': 'game', 'purpose': 'race',
     'why': 'Skyrim starts the two helper threads before installing its Havok listener and their entry notifications can arrive after it is installed. The guard follows Skyrim’s singleton initializers',
     'checked': 'listener and singleton initialization on v0 and 1.1.404.0, a new build-ID copy of the update, and delayed-thread boot tests on the Mac'},
]
