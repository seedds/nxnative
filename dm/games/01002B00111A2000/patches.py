# Hyrule Warriors: Age of Calamity (01002B00111A2000): the rewriter's patches of this game's own builds. dm/tools/patch_nso.py loads every profile's patches.py and applies those of a module's NSO build ID;
# CUTS, OBS and FRAME_STEP as described there ("Registered patches"). Patches of Nintendo SDK module builds are in dm/tools/sdk_patches.py
import struct
from nso_asm import ADRP, B, BL
from nso_match import MatchError, locator_searches
# Hyrule Warriors: Age of Calamity steps its game a fixed amount per update, from two 30 fps values. A KIDS task (main+0x166d980, on a KIDSTaskScheduler thread, once per update)
# waits until 1 / fps has passed since the last update (fps at time +0x30: 30 from a frame-rate object, main+0x166daa4; csinc at main+0x166db80) and then steps the game clock
# (system +0x3348, the step at +0x3350) by that object's step (x23 +0x34: 1/30 s times the game's timescale, a second time at +0x44, fps 30 at +0x48), not by the time that
# passed (the measured path, main+0x166dca8, runs only without the object). The battle itself steps 1 / the game's frame rate per update: a block at main+0x269e150 {fps,
# interval, fps, float fps} = {30, 2, 30, 30.0}, read by the scene update's caller (main+0x8c3610: step = 1.0 / fps) and its jobs (32 reads; the game's own writers at
# main+0x8a35e0 / main+0xfc1618, a run-time interval request at +0x1d58, never ran in a probe). The event scripts step by the KTGL device's frame rate (device +0x32d0, from the
# interval in its config: the third stub). The updates are not held by the presents (a task kept 60 a second while the host held frames 3 vsyncs), so they run at the cap and
# the host's frame step paces only the presents: at main+0x166dab4 (where both fps paths join, before the update's tasks and the wait) the task's fps and the frame-rate block
# become the cap (60, or 30 at a 30 cap), the update's vsyncs (60 / cap) are marked (+0x28) and the device frame rate becomes 59.94 / those vsyncs; at main+0x166dc60 the
# object's steps are scaled by its fps × vsyncs / 60 and the vsyncs are counted. Every step is then per update as on the Switch, so an update rate below the cap slows them all
# together. With only the task's wait at 1/60 s the game clock ran at twice real time; with the clock fixed and the block left at 30, battles still ran at twice (Link covered
# twice the ground in a 3 s stick hold; enemy waves came early). Off (target 0), the device frame rate follows the game's fps (29.97 at 30, as with interval 2) and the steps and
# the block stay the game's. x16, x17, s16–s18 and the flags are dead at both sites; the function uses no x16 / x17
def stub(ctx, kids, nn_main, scene, block, device, rate=None, found=None):
    """The frame step at the KIDS frame task (kids), nnMain's device config (nn_main), the scene update's event counters (scene), the game's frame-rate block (block: its four
    words) and the global holding the KTGL device (device); rate is 59.94's float in read-only data, or None to make it in a register (one instruction more)"""
    here, emit, fs_site, fs_put, FS_STATE_OFF = ctx.here, ctx.emit, ctx.site, ctx.put, ctx.state
    assert block % 4 == 0 and (block & 0xfff) + 0xc < 0x1000 and device % 8 == 0
    more = 0 if rate else 1   # the forward branches over the device part
    f = found or {}
    s_task = kids + f.get('task', 0x134)
    s_steps = kids + f.get('steps', 0x2e0)
    s_device = nn_main + f.get('device_cfg', 0x1e60)
    fs_site(s_task, '68734339'); fs_site(s_steps, 'e83640b9'); fs_site(s_device, '4900c0f2')
    # nnMain builds KTGL's device config on its stack and inits the device once (main+0x8d94c4 → main+0x17c34f0): {1920, 1080, 3, 9, 5, interval 2, 9, …}. The device keeps the
    # interval (main+0x17c4ba8 → device +0x2aa4, passed to every present at main+0x17ced78, which sets it on the window when it changes) and its frame rate, 59.94 / interval
    # (main+0x17c37c8 → device +0x32d0). Interval 1 above a 30 fps cap (the engine's own 60 fps mode), else the game's 2. x16, x17 and the flags are dead up to the init call
    start = here(); emit(ADRP(16, here(), FS_STATE_OFF))
    for w in (0xb9400210,   # ldr w16,[x16]          target fps (float bits)
              0x52a83e11,   # mov w17,#0x41f00000    30.0
              0x6b11021f,   # cmp w16,w17
              0x5400006d,   # b.le two (+3)
              0xf2c00029):  # movk x9,#0x1,lsl #32   interval 1
        emit(w)
    emit(B(here(), s_device + 4)); emit(0xf2c00049); emit(B(here(), s_device + 4))   # two: movk x9,#0x2,lsl #32 (the original)
    fs_put(s_device, [B(s_device, start)], 'KTGL device config present interval: 1 above a 30 fps cap, else the game\'s 2 (state page target fps)')
    start = here(); emit(ADRP(16, here(), FS_STATE_OFF))
    for w in (0xbd400210,   # ldr s16,[x16]          target fps (0 = off)
              0x1e202208,   # fcmp s16,#0.0
              0x540001ad,   # b.le off (+13)
              0x1e380208,   # fcvtzs w8,s16          the cap
              0xb9003268,   # str w8,[x19,#0x30]     the task's fps
              0x52800791,   # mov w17,#60
              0x1ac80a31,   # udiv w17,w17,w8        vsyncs per update
              0xb9002a11):  # str w17,[x16,#0x28]    this update's vsyncs (on)
        emit(w)
    emit(ADRP(16, here(), block)); lo = block & 0xfff
    for w in (0xb9000208 | lo // 4 << 10,         # str w8,[x16,#lo]       the game's frame-rate block: fps
              0xb9000211 | (lo + 4) // 4 << 10,   # str w17,[x16,#lo+4]    interval
              0xb9000208 | (lo + 8) // 4 << 10,   # str w8,[x16,#lo+8]     fps
              0x1e220111,                         # scvtf s17,w8
              0xbd000211 | (lo + 12) // 4 << 10,  # str s17,[x16,#lo+12]   float fps (the battle's step is 1 / it)
              0x14000007,   # b dev (+7)
              0xb9002a1f,   # off: str wzr,[x16,#0x28]
              0xb9403268,   # ldr w8,[x19,#0x30]     the game's fps
              0x34000008 | (12 + more) << 5,   # cbz w8,orig
              0x52800791,   # mov w17,#60
              0x1ac80a31,   # udiv w17,w17,w8        vsyncs per update at that fps
              0x34000011 | (9 + more) << 5):   # cbz w17,orig
        emit(w)
    emit(ADRP(16, here(), device))                                   # dev:
    for w in (0xf9400210 | (device & 0xfff) // 8 << 10,   # ldr x16,[x16,#lo]     the KTGL device
              0xb4000010 | (6 + more) << 5):              # cbz x16,orig
        emit(w)
    if rate: emit(ADRP(8, here(), rate)); emit(0xbd400110 | (rate & 0xfff) // 4 << 10)   # ldr s16,[x8,#lo]  59.94
    else:
        bits = struct.unpack('<I', struct.pack('<f', 59.94))[0]
        emit(0x52800008 | (bits & 0xffff) << 5); emit(0x72a00008 | (bits >> 16) << 5); emit(0x1e270110)   # mov / movk w8; fmov s16,w8: 59.94
    for w in (0x1e230231,   # ucvtf s17,w17
              0x1e311a10,   # fdiv s16,s16,s17
              0xbd32d210,   # str s16,[x16,#0x32d0]  the device frame rate
              0x39437368):  # orig: ldrb w8,[x27,#0xdc]
        emit(w)
    emit(B(here(), s_task + 4))
    fs_put(s_task, [B(s_task, start)], 'KIDS frame task: fps and the frame-rate block = the cap, vsyncs per update marked; device frame rate 59.94 / vsyncs (state page target fps; 0 = the game\'s 30)')
    start = here(); emit(0xbd4036f0)   # ldr s16,[x23,#0x34]    the frame-rate object's step
    emit(ADRP(16, here(), FS_STATE_OFF))
    for w in (0xb9402a11,   # ldr w17,[x16,#0x28]    vsyncs per update (0 = off)
              0x340001f1,   # cbz w17,off (+15)
              0xf9401a08,   # ldr x8,[x16,#0x30]
              0x8b314108,   # add x8,x8,w17,uxtw
              0xf9001a08,   # str x8,[x16,#0x30]     vsyncs stepped
              0xb9404ae8,   # ldr w8,[x23,#0x48]     the object's fps
              0x34000148,   # cbz w8,off (+10)
              0x1b087e31,   # mul w17,w17,w8
              0x1e230231,   # ucvtf s17,w17
              0x52800788,   # mov w8,#60
              0x1e230112,   # ucvtf s18,w8
              0x1e321a31,   # fdiv s17,s17,s18       its fps × vsyncs / 60
              0xbd4046e0,   # ldr s0,[x23,#0x44]
              0x1e310a10,   # fmul s16,s16,s17
              0x1e310800,   # fmul s0,s0,s17
              0x14000002,   # b out (+2)
              0xbd4046e0,   # off: ldr s0,[x23,#0x44]
              0x1e260208,   # out: fmov w8,s16
              0xb9001a68):  # str w8,[x19,#0x18]     the update's step
        emit(w)
    emit(B(here(), s_steps + 0xc))
    fs_put(s_steps, [B(s_steps, start)], 'KIDS frame task: the frame-rate object\'s steps × its fps × vsyncs per update / 60 (state page target fps; 0 = as the game sets them)')
    # In-engine cutscenes (events) count whole 30 fps frames, one per update. While an event plays, the scene's update (main+0x857510, called from the scene update's
    # caller at main+0x8c39a8) keeps the cutscene's frame ([sp,#0x14]: property 0x91a41ad2, which the event timeline reads at main+0xb0be68 as its target frame) and
    # its frames left ([sp,#0x10], counting down from the cutscene's length; the frame advances only while two or more are left). Each update adds 1 to the frame
    # (main+0x857d7c) and takes 1 from the frames left (main+0x857da0), whatever the update's length, so at a 60 fps cap the cameras and animations ran at twice
    # their speed while voices and subtitles kept real time. Both counters now move on every other update at a 60 fps cap (the state page's vsyncs per update = 1,
    # on even counted vsyncs, +0x30, which the stub at main+0x166dc60 steps once per update); at a 30 fps cap or with the frame step off they move on every update,
    # as the game does. Moving only the frame froze the cutscene halfway: its frames left ran out first. x16, x17 and the flags are dead at both sites
    sc_add = scene + f.get('scene_add', 0x86c)
    sc_sub = scene + f.get('scene_sub', 0x890)
    fs_site(sc_add, '4a050011'); fs_site(sc_sub, '4a050051')
    for site, step, what in ((sc_add, 0x1100054a, 'frame'), (sc_sub, 0x5100054a, 'frames left')):
        start = here(); emit(ADRP(16, here(), FS_STATE_OFF))
        for w in (0xb9402a11,   # ldr w17,[x16,#0x28]    vsyncs per update (1 at a 60 fps cap, 2 at 30, 0 off)
                  0x7100063f,   # cmp w17,#1
                  0x54000061,   # b.ne step (+3)
                  0xf9401a11,   # ldr x17,[x16,#0x30]    vsyncs counted
                  0x37000051,   # tbnz w17,#0,back (+2)  odd: not on this update
                  step):        # step: add / sub w10,w10,#1 (the original)
            emit(w)
        emit(B(here(), site + 4))                        # back
        fs_put(site, [B(site, start)], f"event cutscene's {what}: stepped on every other update at a 60 fps cap (state page vsyncs per update; 30 fps frames, as on the Switch)")

def _locate_aoc_frame_step(module):
    img, text_end = module.image, module.text_end
    fn_of, scan_words = locator_searches(module)

    # 1. KIDS frame task: unique frame-rate wait check (`ldrb w8,[x27,#0xdc]; ldr w20,[x27,#0xc8]; str w8,[sp,#0xc]`)
    # paired with step scaling (`ldr w8,[x23,#0x34]; str w8,[x19,#0x18]; ldr s0,[x23,#0x44]`) and KTGL device read.
    task_hits = scan_words((0x39437368, 0xb940cb74, 0xb9000fe8))
    if len(task_hits) != 1 or fn_of(task_hits[0]) is None:
        raise MatchError(f'expected 1 KIDS frame task site, found {len(task_hits)}')
    kids_s, kids_e = fn_of(task_hits[0])
    task_at = task_hits[0]

    step_hits = [
        p for p in range(task_at, kids_e - 12, 4)
        if struct.unpack_from('<3I', img, p) == (0xb94036e8, 0xb9001a68, 0xbd4046e0)
    ]
    if len(step_hits) != 1:
        raise MatchError(f'expected 1 KIDS step scaling site, found {len(step_hits)}')
    steps_at = step_hits[0]

    dev_hits = [
        p for p in range(steps_at, kids_e - 32, 4)
        if (struct.unpack_from('<I', img, p)[0] & 0x9f00001f) == 0x90000013
        and (struct.unpack_from('<I', img, p + 4)[0] & 0xffc003ff) == 0xf9400268
        and (struct.unpack_from('<I', img, p + 8)[0] & 0xff00001f) == 0xb4000008
        and struct.unpack_from('<4I', img, p + 16) == (0xb96a9109, 0xb96a9508, 0x910143e0, 0x290b23e9)
    ]
    if len(dev_hits) != 1:
        raise MatchError(f'expected 1 KTGL device global read in KIDS task, found {len(dev_hits)}')
    dev_at = dev_hits[0]

    # 2. nnMain: unique KTGL device config initializer with interval 2 (`movk x9, #2, lsl #32`).
    nn_hits = scan_words((0xd28000a9, 0xf2c00049, 0x9104e3e1, 0xa914abe9, 0xb26003e9, 0xa915a7e8))
    if len(nn_hits) != 1 or fn_of(nn_hits[0]) is None:
        raise MatchError(f'expected 1 nnMain KTGL device config site, found {len(nn_hits)}')
    nn_s, _ = fn_of(nn_hits[0])
    nn_at = nn_hits[0] + 4

    # 3. scene update: unique event cutscene frame + frames-left pair (`add w10,w10,#1` / `sub w10,w10,#1`).
    sc_hits = [
        p for p in scan_words((0x39400d2b, 0x1100054a, 0x3730004b))
        if p + 48 <= text_end and struct.unpack_from('<3I', img, p + 36) == (0x39400d2b, 0x5100054a, 0x3730004b)
    ]
    if len(sc_hits) != 1 or fn_of(sc_hits[0]) is None:
        raise MatchError(f'expected 1 AoC scene update event counter pair, found {len(sc_hits)}')
    sc_s, _ = fn_of(sc_hits[0])
    sc_add_at, sc_sub_at = sc_hits[0] + 4, sc_hits[0] + 40

    # 4. frame-rate block writer: unique `60 / divider -> ucvtf -> adrp+str` writer.
    bw_hits = [
        p for p in scan_words((0x53047d29, 0x321e0fea, 0x1ac9094a, 0x1e230140))
        if p + 24 <= text_end
        and (struct.unpack_from('<I', img, p + 16)[0] & 0x9f00001f) == 0x9000000b
        and (struct.unpack_from('<I', img, p + 20)[0] & 0xffc003ff) == 0xb900016a
    ]
    if len(bw_hits) != 1 or fn_of(bw_hits[0]) is None:
        raise MatchError(f'expected 1 AoC frame-rate block writer, found {len(bw_hits)}')
    bw_s, _ = fn_of(bw_hits[0])
    bw_at = bw_hits[0] + 16

    return kids_s, {
        'task': task_at - kids_s,
        'steps': steps_at - kids_s,
        'device_load': dev_at - kids_s,
        'device_cfg': nn_at - nn_s,
        'scene_add': sc_add_at - sc_s,
        'scene_sub': sc_sub_at - sc_s,
        'block_store': bw_at - bw_s,
    }, {
        'nnMain': nn_s,
        'scene update': sc_s,
        'frame-rate block writer': bw_s,
    }


def matched_frame_step(ctx):
    """Any build whose KIDS frame task, nnMain, scene update and frame-rate block writer match: all four or nothing, as a part alone runs the game at the wrong speed (the
    locator prints a red line for the one not found). The KTGL device's global comes from the task's own load of it, the frame-rate block from its writer's store
    of the fps; 59.94 is made in a register"""
    o = ctx.others
    f = ctx.found
    if None in (o.get('nnMain'), o.get('scene update'), o.get('frame-rate block writer')): return
    stub(ctx, kids=ctx.base, nn_main=o['nnMain'], scene=o['scene update'],
         block=ctx.address(o['frame-rate block writer'] + f['block_store']),
         device=ctx.address(ctx.base + f['device_load']), found=f)

# Placed structurally (verified on v458752 / 1.4.1).
MATCH_FRAME_STEP = {'main': [
    {'name': '60 fps frame step: the KIDS frame task, frame-rate block and event cutscene counters',
     'anchor': 'KIDS frame task + nnMain device config + scene cutscene counters + frame-rate block writer',
     'locate': _locate_aoc_frame_step,
     'others': ('nnMain', 'scene update', 'frame-rate block writer'),
     'stub': matched_frame_step,
     'reviewed': [{
         'task': 0x134, 'steps': 0x2e0, 'device_load': 0xd70,
         'device_cfg': 0x1e60, 'scene_add': 0x86c, 'scene_sub': 0x890, 'block_store': 0x3c,
     }]},
]}

# KIDS's resource scheduler reads files ahead, with no limit in this game (2^31 - 1 files), into buffers of a 48 MB heap (main+0xfef998: heap->Allocate(file size)); the KIDSTaskScheduler threads unpack them. The
# same heap holds the temporary upload buffer each new texture is filled through (main+0x17d29e0: heap->Allocate(size + 0x1c8)). When a story film starts in "Air and Lightning", before the Vah Medoh
# battle, the game asks for the next battle's files at once. Read faster than they are unpacked, 62 files fill the heap (46.9 of 48 MB) and leave no room to unpack any of them: the upload buffer's
# allocation returns null, the texture is dropped (the scheduler's queue has passed it, nothing asks for it again) and BackReadThread waits for it for ever on the loading screen (issue #4663). Two changes:
#   - reading ahead leaves read_ahead_room of the heap free, in one piece. The scheduler has its own path for "no memory to read ahead": the thread reads and unpacks that file itself.
#   - an upload buffer that still finds no room asks again every 1 ms, up to upload_tries times, before it fails as the game's does. Alone this is not enough: with the heap full of files, all the
#     threads can end up waiting for each other (4 of 20 runs).
read_ahead_room = 0x1000000   # 16 MB: an upload buffer is the whole texture with its mips (2048 x 2048 BC7: 5.6 MB), one per thread

def _locate_kids_read_ahead(module):
    img = module.image
    fn_of, scan_words = locator_searches(module)
    # ldr x0,[x19,#0x10]; mov w8,#0x3069; stur w8,[x29,#-0x68]; stur xzr,[x29,#-0x60]; ldr x8,[x0]; ldr x20,[x19,#0x40]; sub x2,x29,#0x68; mov x1,x20; ldr x8,[x8,#0x30]; blr x8
    hits = scan_words((0xf9400a60, 0x52860d28, 0xb81983a8, 0xf81a03bf, 0xf9400008, 0xf9402274, 0xd101a3a2, 0xaa1403e1, 0xf9401908, 0xd63f0100))
    if len(hits) != 1 or fn_of(hits[0]) is None:
        raise MatchError(f'expected 1 KIDS read-ahead buffer allocation, found {len(hits)}')
    start, end = fn_of(hits[0])
    call = hits[0] + 36
    test = struct.unpack_from('<I', img, call + 4)[0]
    if call + 8 > end or test & 0xff00001f != 0xb4000000:
        raise MatchError('KIDS read-ahead buffer allocation: no null test after it')
    return start, {'call': call - start}

def read_ahead_reserve(ctx):
    call = ctx.base + ctx.found['call']
    here, emit = ctx.here, ctx.emit
    ctx.site(call, '00013fd6')
    start = here()
    for w in (0xa9bd7bfd,   # stp x29,x30,[sp,#-0x30]!
              0x910003fd,   # mov x29,sp
              0xa90107e0,   # stp x0,x1,[sp,#0x10]     the heap, the file's size
              0xa90223e2,   # stp x2,x8,[sp,#0x20]     the request, heap->Allocate
              0x91400021 | (read_ahead_room // 2 >> 12) << 10,   # add x1,x1,#read_ahead_room / 2 (twice: the immediate ends at 0xfff000)
              0x91400021 | (read_ahead_room // 2 >> 12) << 10,
              0xd63f0100):  # blr x8                   is there room for the file and the reserve?
        emit(w)
    emit(0xb4000000 | 9 << 5)   # cbz x0,out          no: nothing allocated, the scheduler's own path
    for w in (0xaa0003e1,   # mov x1,x0
              0xf9400be0,   # ldr x0,[sp,#0x10]
              0xf9400008,   # ldr x8,[x0]
              0xf9403108,   # ldr x8,[x8,#0x60]        heap->Free
              0xd63f0100,   # blr x8
              0xa94107e0,   # ldp x0,x1,[sp,#0x10]
              0xa94223e2,   # ldp x2,x8,[sp,#0x20]
              0xd63f0100,   # blr x8                   the file's buffer
              0xa8c37bfd,   # out: ldp x29,x30,[sp],#0x30
              0xd65f03c0):  # ret
        emit(w)
    ctx.put(call, [BL(call, start)], f'KIDS resource scheduler: files read ahead leave {read_ahead_room >> 20} MB of the heap free for unpacking')


upload_tries = 1000

def _locate_ktgl_upload_buffer(module):
    img = module.image
    fn_of, scan_words = locator_searches(module)
    word = lambda at: struct.unpack_from('<I', img, at)[0]
    # mov x2,sp; mov x0,x24; mul x26,x8,x25; add x8,x27,x26; add x1,x8,#0x1c8; ldr x8,[x24]; ldr x8,[x8,#0x30]; blr x8; cbz x0,<fail>; fail: str xzr,[x20]; b <out>
    hits = scan_words((0x910003e2, 0xaa1803e0, 0x9b197d1a, 0x8b1a0368, 0x91072101, 0xf9400308, 0xf9401908, 0xd63f0100))
    if len(hits) != 1 or fn_of(hits[0]) is None:
        raise MatchError(f'expected 1 KTGL upload buffer allocation, found {len(hits)}')
    start, end = fn_of(hits[0])
    test = hits[0] + 32
    if word(test) & 0xff00001f != 0xb4000000:
        raise MatchError('KTGL upload buffer allocation: no null test after it')
    fail = test + 4 * (word(test) >> 5 & 0x7ffff)
    if not test < fail < end or word(fail) != 0xf900029f or word(fail + 4) & 0xfc000000 != 0x14000000:
        raise MatchError('KTGL upload buffer allocation: other code where it fails')
    # nn::os::SleepThread's import stub: the target of every "mov w0,#0x4240; movk w0,#0xf,lsl #16; bl" (1 ms) of the resource loader
    sleeps = {p + 8 + 4 * ((word(p + 8) & 0x3ffffff ^ 0x2000000) - 0x2000000) for p in scan_words((0x52884800, 0x72a001e0)) if word(p + 8) & 0xfc000000 == 0x94000000}
    if len(sleeps) != 1:
        raise MatchError(f'expected 1 target of the 1 ms sleeps, found {len(sleeps)}')
    return start, {'test': test - start, 'fail': fail - start}, {'SleepThread': sleeps.pop()}

def upload_buffer_retry(ctx):
    sleep = ctx.others.get('SleepThread')
    if sleep is None: return
    test, fail = ctx.base + ctx.found['test'], ctx.base + ctx.found['fail']
    here, emit = ctx.here, ctx.emit
    ctx.site(fail, '9f0200f9')
    start = here()
    emit(0x52800016 | upload_tries << 5)   # mov w22,#upload_tries
    loop = here()
    emit(0x52884800); emit(0x72a001e0)     # mov w0,#0x4240; movk w0,#0xf,lsl #16    1 ms
    emit(BL(here(), sleep))
    for w in (0x528000a8,   # mov w8,#5             the allocation's own arguments again
              0xb90003e8,   # str w8,[sp]
              0xf90007ff,   # str xzr,[sp,#8]
              0x910003e2,   # mov x2,sp
              0xaa1803e0,   # mov x0,x24            the heap
              0x8b1a0368,   # add x8,x27,x26
              0x91072101,   # add x1,x8,#0x1c8
              0xf9400308,   # ldr x8,[x24]
              0xf9401908,   # ldr x8,[x8,#0x30]
              0xd63f0100,   # blr x8
              0xb4000040):  # cbz x0,+2
        emit(w)
    emit(B(here(), test + 4))              # got one: on after the null test
    emit(0x710006d6)                       # subs w22,w22,#1
    emit(0x54000001 | ((loop - here()) // 4 & 0x7ffff) << 5)   # b.ne loop
    emit(0xf900029f)                       # str xzr,[x20]         the original: no buffer
    emit(B(here(), fail + 4))
    ctx.put(fail, [B(fail, start)], f'KTGL texture upload buffer: a full graphics heap is asked again every 1 ms, up to {upload_tries} times, before the texture is dropped')


MATCH_STUBS = {'main': [
    {'name': 'KIDS read-ahead: leave room to unpack',
     'anchor': 'read-ahead buffer allocation of the resource scheduler',
     'locate': _locate_kids_read_ahead,
     'stub': read_ahead_reserve,
     'reviewed': [{'call': 0x26c}]},
    {'name': 'KTGL texture upload buffer: wait for the graphics heap',
     'anchor': 'upload buffer allocation (size + 0x1c8) and its failure exit',
     'locate': _locate_ktgl_upload_buffer,
     'others': ('SleepThread',),
     'stub': upload_buffer_retry,
     'reviewed': [{'test': 0x11c, 'fail': 0x21c}]},
]}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': '60 fps frame step: the KIDS frame task, frame-rate block and event cutscene counters', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the game's own frame code, placed structurally across four functions, with the KTGL device global and frame-rate block decoded from their code. No KTGL sibling shares "
            'it: the KIDS task has no exact match in Three Hopes, Taiko Risshiden V DX, Three Houses, Hyrule Warriors: Definitive Edition or Age of Imprisonment',
     'checked': 'v458752 main: structural locator, five stub sites and decoded globals verified; nso_fnmap into those five mains (2026-11-09)'},
    {'what': 'KIDS read-ahead: leave room to unpack', 'now': 'game', 'goal': 'engine', 'purpose': 'memory',
     'why': "KIDS's own scheduler code; other games on it may fill their heap the same way, not checked",
     'checked': 'v327680 main (0xfed0e0) and v458752 main (0xfef750)'},
    {'what': 'KTGL texture upload buffer: wait for the graphics heap', 'now': 'game', 'goal': 'engine', 'purpose': 'memory',
     'why': "KTGL's own upload code; other KTGL games on the KIDS resource scheduler may drop textures the same way, not checked",
     'checked': 'v327680 main (0x17d0370) and v458752 main (0x17d29e0)'},
]
