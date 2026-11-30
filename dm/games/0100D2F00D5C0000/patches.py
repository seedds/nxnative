# Nintendo Switch Sports (0100D2F00D5C0000): the rewriter's patches of this game's own code. dm/tools/patch_nso.py loads every profile's patches.py
# (DM_GAMES_DIR included); MATCH_CUTS, MATCH_FRAME_STEP and MATCH_STUBS as described there ("Registered patches").
import struct
from nso_asm import ADDI, ADRP, B, LDRX, MOVX, STRX


# 1. Font glyph cache height (nn::font::TextureCache::Initialize, 1.5.0 main+0x238b74 / v0 main+0x233814):
# The game passes a 1024x32768 R8 linear glyph cache (InitializeArg width at +0 = 0x400, height at +4 = 0x8000). On pre-Apple10 Metal GPUs, 2D textures
# cap at 16384 (Apple10+ support 32768 natively), so the host refuses 1024x32768 and every glyph draws nothing. The function has one caller in both v0 and
# 1.5.0 and reads [x22, #4] once at +0x2e8 directly into [this+0x2c], which glyph placement and UVs follow, so reading 0x4000 keeps all glyphs on a
# 1024x16384 texture any Metal GPU can create.
MATCH_CUTS = {'main': [
    {'name': 'font glyph cache height clamped to 16384',
     'size': 0xd9c,
     'fingerprints': ['94612caa255a1eff902052ffd887661f4df12917cdf02d8c0bc354af866169fc'],
     'cuts': [
         (0x2e8, 'c80640b9', '08008852', 'font glyph cache height: ldr w8, [x22, #4] -> mov w8, #0x4000 (Metal 2D limit 16384)'),
     ]},
]}


# 2. 60 fps host frame step (IntervalController::update, 1.5.0 main+0x274d244 / v0 main+0x200d2b4):
# Once a frame, GameFrameworkNx::procFrame calls IntervalController::update(fw+0x248, fw), which picks a vsync interval (1 = 60 fps, 2 = 30 fps), stores it
# at [fw+0x25c] (cur_interval, read by 128 dt = interval / 60 sites across the game and copied as a float into g_frame_step for sead::ControllerBase), passes
# it to nvnWindowSetPresentInterval, and stores it at [fw+0x88]. Stock scenes like Spocco Square, 4-player/Survival/Replay Bowling, ResultDirect, and AI
# sequences lock fw+0x26c = 1 and interval = 2 while also setting App->flags_4e0 |= 1 and App->interval_4e4 = 2 (read by 17 Spocco Square timers and 8
# gameplay/animation scalers).
# The stub substitutes the host's frame step (state +0x20), capped at 2 (the game's own intervals; ctx.step_max = 2), counts vsyncs stepped (state +0x30),
# keeps App->flags_4e0 bit 0 set and App->interval_4e4 equal to the chosen step (locating App** through AISeqSetFrameworkIntervalFrame, which matches in both
# v0 and 1.5.0), and jumps into the original store + nvnWindowSetPresentInterval tail at +0x100. At fps_target 0 or before the host decides a step, the
# original controller runs unchanged. x8-x10 and x16-x17 are free at +0x0c; x19 and x20 are already saved by the prologue.
def frame_step(ctx):
    app_fn = ctx.others.get('app_interval')
    if app_fn is None:
        return
    here, emit, fs_site, fs_put, base = ctx.here, ctx.emit, ctx.site, ctx.put, ctx.base
    site = base + 0x0c
    store = base + 0x100
    app_got = ctx.address(app_fn + 0x1c)
    ctx.step_max = 2
    fs_site(site, '288c40f9')    # ldr x8, [x1, #0x118]
    fs_site(store, '141400b9')   # str w20, [x0, #0x14]

    start = here()
    emit(ADRP(16, here(), ctx.state))
    for w in (
        0xb9400211,              # ldr w17, [x16]           target fps (0 = off)
        0x34000271,              # cbz w17, orig (+19)
        0xb9402211,              # ldr w17, [x16, #0x20]    host step in vsyncs
        0x34000231,              # cbz w17, orig (+17)      not decided yet
        MOVX(19, 1),             # mov x19, x1              GameFrameworkNx*
        0x52800054,              # mov w20, #2
        0x71000a3f,              # cmp w17, #2
        0x1a949234,              # csel w20, w17, w20, ls   at most 2 (the game's own intervals)
        LDRX(17, 16, 0x30 // 8),
        0x8b344231,              # add x17, x17, w20, uxtw
        STRX(17, 16, 0x30 // 8), # vsyncs stepped (host game-time diagnostics)
    ):
        emit(w)
    emit(ADRP(8, here(), app_got))
    emit(LDRX(8, 8, (app_got & 0xfff) // 8))
    emit(LDRX(8, 8, 0))          # App*
    for w in (
        0xb40000a8,              # cbz x8, apply (+5)
        ADDI(9, 8, 0x4e0),       # &App->flags_4e0
        0x5280002a,              # mov w10, #1
        0xb82a313f,              # stset w10, [x9]          App->flags_4e0 |= 1 (atomic, no exclusive pair)
        0x39139114,              # strb w20, [x8, #0x4e4]   App->interval_4e4 = step
    ):
        emit(w)
    emit(B(here(), store))       # apply: store cur_interval, set present interval, store [fw+0x88]
    emit(0xf9408c28)             # orig: ldr x8, [x1, #0x118]
    emit(B(here(), site + 4))
    fs_put(site, [B(site, start)],
           'frame interval: take the host step (at most 2) and sync App interval state (state page target fps; 0 = native)')


MATCH_FRAME_STEP = {'main': [
    {'name': 'frame interval from the host step',
     'size': 0x138,
     'fingerprints': ['4d4f43df5ec901d834be59d451f724161befb0176502e3e8287e18a76852bc62'],
     'stub': frame_step,
     'others': {
         'app_interval': {
             'size': 0xf4,
             'fingerprints': ['9180cccce7dc0cd86af8b80164f5a5b1935c9b499b56f6a14c08e2aa4bca7577'],
         },
     }},
]}


# 3. Bowling cached step sync (BowlingSequence::update, 1.5.0 main+0xa8b1ec / v0 main+0x925498):
# Unlike the other sports, Bowling's 4-player / Survival / Replay state-entry handlers also cache a step rate in BowlingSequence (float at +0x360 on 1.5.0,
# int at +0x320 on v0), which Bowling's timers and sampling loops read directly. Syncing that field from the framework's float step (*g_frame_step, written
# every frame by GameFrameworkNx::procFrame) right after Sequence::update() keeps Bowling at 1x speed at both 60 fps and 30 fps (and is a no-op at native rate).
def bowling_step_sync(ctx, field_off, orig_hex, is_float):
    proc_frame = ctx.others.get('proc_frame')
    if proc_frame is None:
        return
    here, emit, site = ctx.here, ctx.emit, ctx.base + 0x28
    step_got = ctx.address(proc_frame + 0x20, proc_frame + 0x2c)
    ctx.site(site, orig_hex)
    orig_word, = struct.unpack('<I', bytes.fromhex(orig_hex))

    start = here()
    emit(ADRP(8, here(), step_got))
    emit(LDRX(8, 8, (step_got & 0xfff) // 8))
    emit(0xbd400100)             # ldr s0, [x8]             *g_frame_step (1.0f or 2.0f)
    emit(0x1e202008)             # fcmp s0, #0.0
    if is_float:
        emit(0x5400004d)         # b.le skip (+2)
        emit(0xbd000260 | ((field_off // 4) << 10))   # str s0, [x19, #field_off]
    else:
        emit(0x5400006d)         # b.le skip (+3)
        emit(0x1e380008)         # fcvtzs w8, s0
        emit(0xb9000268 | ((field_off // 4) << 10))   # str w8, [x19, #field_off]
    emit(orig_word)              # skip: original ldr w8, [x19, #0x3b8/#0x378]
    emit(B(here(), site + 4))
    ctx.put(site, [B(site, start)],
            f'BowlingSequence::update: sync cached step at +{field_off:#x} from framework frame step')


_proc_frame_other = {
    'proc_frame': {
        'size': 0x48,
        'fingerprints': ['bb31ee63d1e5a435ee154b57226db5b905370222114c32893379f1f41aa365fb'],
    },
}

MATCH_STUBS = {'main': [
    # 1.5.0 (v589824): BowlingSequence::update at main+0xa8b1ec (float step at +0x360)
    {'name': 'Bowling step rate synced to the framework interval',
     'size': 0xaac,
     'fingerprints': ['8eed825320188fafb8db809b3e11c37cd04e9fa2afa6f29e544b173c6976b9e9'],
     'stub': lambda ctx: bowling_step_sync(ctx, 0x360, '68ba43b9', True),
     'others': _proc_frame_other},
    # 1.0.0 (v0): BowlingSequence::update at main+0x925498 (int step at +0x320)
    {'name': 'Bowling step rate synced to the framework interval',
     'size': 0x870,
     'fingerprints': ['7b134031f769ef3ba8e138542b93aab5f1da8ffa6446d4665409906ffb66984c'],
     'stub': lambda ctx: bowling_step_sync(ctx, 0x320, '687a43b9', False),
     'others': _proc_frame_other},
]}

BINDING = [
    {'what': 'font glyph cache height clamped to 16384', 'now': 'game', 'goal': 'game', 'purpose': 'rendering',
     'checked': 'v0 (main+0x233814) and 1.5.0 (main+0x238b74) match the exact fingerprint (single caller, single read of InitializeArg+4); 0 matches in 66 other Switch mains (2026-11-30)',
     'why': 'pre-Apple10 Metal GPUs cap 2D textures at 16384 (Apple10+ support 32768 natively); the game allocates a 1024x32768 glyph cache and glyph UVs follow [this+0x2c] inside nn::font::TextureCache::Initialize'},
    {'what': 'frame interval from the host step', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': 'v0 (main+0x200d2b4, app_interval +0x173be20) and 1.5.0 (main+0x274d244, app_interval +0x1e6cc40) match the exact fingerprints; 0 matches in 66 other Switch mains (2026-11-30)',
     'why': "the game's own interval controller and App fixed-interval state feed its 128 dt = interval/60 sites, 17 Spocco Square timers, and 8 animation scalers; function-matched across updates"},
    {'what': 'Bowling step rate synced to the framework interval', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': '1.5.0 (main+0xa8b1ec, float +0x360) and v0 (main+0x925498, int +0x320) plus GameFrameworkNx::procFrame (exact fingerprint in both) verified by disassembly (2026-11-30)',
     'why': "Bowling's 4-player / Survival / Replay states cache a separate step rate on BowlingSequence instead of reading the framework interval directly; syncing it from g_frame_step keeps Bowling at 1x speed at both 60 and 30 fps"},
]
