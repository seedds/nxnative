# The Legend of Zelda: Ocarina of Time (0400486024DEC000): the rewriter's patches of this game's own code. dm/tools/patch_nso.py loads every profile's patches.py;
# MATCH_FRAME_STEP as described there ("Registered patches"). Patches of Nintendo SDK module builds are in dm/tools/sdk_patches.py
import bisect
import struct
from nso_asm import ADRP, B, BL
from nso_match import Function, MatchError, _relative, _signed

# The game's frame ratio. Once a frame the function at main+0x6e6be0 (v131072) divides its base rate (60.0, or 30.0 while bit 0 of [x21+0x24f] is set) by the int frame rate at
# [x21+0x2c8] (fdiv s8,s1,s0 at +0xe4) and hands the result to the time object (main+0x3b4e300: ratio at +0x10, 1 / ratio at +0x14, round(60 / ratio) at +0x1c), which the game
# steps by; the frame's own time never enters it, so a frame that takes two vsyncs at rate 60 plays at half speed. The stub gives the ratio the host's step instead: step × base / unit,
# the unit the ticks a second the host counts the step in (state +0x38: 120, written by the loader for this stub, so 2 / 3 / 4 ticks are 60 / 40 / 30 fps; 0, a page nothing wrote
# there, divides by 60: the division's value when the host keeps frames 60 / rate vsyncs), and counts the units stepped (+0x30). The ratio is a float, so 3 ticks (25 ms, 40 fps on a
# 120 Hz screen) are a ratio of 1.5 at base 60 and 0.75 at base 30. Until the host has decided a step, and at fps_target 0, the division runs.
# s0 and x16 / x17 are free there (s0 is written again on every path before it is read; the function uses neither x16 nor x17); s1 keeps the base rate.
# Lichii (a GPL emulator; only the fact was taken) found the division (its notes: main+0x6E6CC4, 60 / [x21+0x2C8])
frame_ratio = (   # after the ADRP of the state page into x16; the ADRP into x17 after the first 7 words (the add has read x17 then), a B back to the site + 4 after words 14 and 15
    0xb9400211,   # ldr w17,[x16]          target fps (0 = off)
    0x340001f1,   # cbz w17,orig (+15)
    0xb9402211,   # ldr w17,[x16,#0x20]    step
    0x340001b1,   # cbz w17,orig (+13)     not decided yet
    0x1e230220,   # ucvtf s0,w17
    0xf9401a10,   # ldr x16,[x16,#0x30]
    0x8b110210,   # add x16,x16,x17
    0xf9001a30,   # str x16,[x17,#0x30]    units stepped
    0x1e210808,   # fmul s8,s0,s1          step × base rate
    0xb9403a30,   # ldr w16,[x17,#0x38]    the step's ticks a second (0 = 60)
    0x35000050,   # cbnz w16,+2
    0x52800790,   # mov w16,#60
    0x1e230200,   # ucvtf s0,w16
    0x1e201908,   # fdiv s8,s8,s0          / the unit
    0x1e201828)   # orig: fdiv s8,s1,s0
def frame_step_at(ctx, at, rs=None):   # rs: optional render-scale override (frame_step reads ctx.found when anchored)
    here, emit, fs_site, fs_put, FS_STATE_OFF, base = ctx.here, ctx.emit, ctx.site, ctx.put, ctx.state, ctx.base
    site = base + at
    fs_site(site, '2818201e')   # fdiv s8,s1,s0
    start = here(); emit(ADRP(16, here(), FS_STATE_OFF))
    for w in frame_ratio[:7]: emit(w)
    emit(ADRP(17, here(), FS_STATE_OFF))
    for w in frame_ratio[7:14]: emit(w)
    emit(B(here(), site + 4))
    emit(frame_ratio[14]); emit(B(here(), site + 4))   # orig: fdiv s8,s1,s0; back
    fs_put(site, [B(site, start)], 'frame ratio: the host\'s step × base rate / its unit (state +0x38: 120 = ticks of 1/120 s, else 60) instead of base rate / the game\'s frame rate (state page target fps; 0 = the game\'s ratio)')
    ctx.capabilities.add('FRAME_STEP_120')   # takes its step in ticks of 1/120 s: the loader writes 120 at +0x38, and 40 fps (3 ticks) is offered
    dynamic_resolution(ctx)
    (rs or render_scale)(ctx)
    screen_shape(ctx)


def frame_step(ctx):
    found = getattr(ctx, 'found', None) or {}
    frame_step_at(ctx, found.get('frame_off', 0xe4))

# The game's dynamic resolution (game__gfx__DynamicResolutionParam: LoadThreshold, ReduceCounterMax, IncreaseCounterMax and a list of levels, each a ResolutionReduceScale and a
# Priority; on v131072 levels 0..9 at 0.75..0.333 of 2048x1152, 1536x864 to 683x384). Its update (main+0x805aa0) reads the frame's GPU load (about 0.2 ms a unit) into +0x8, subtracts
# its small model of the fixed costs and divides the rest by the square of the current scale: it takes the rest of the frame's cost to grow with the pixel count, as on the Switch 2
# its constants were tuned for. The level function (main+0x8065e0) adds that back times each level's scale squared and returns the best level under the threshold (+0x10, 83 = about
# 16.4 ms). On Apple GPUs this game's cost hardly depends on the resolution (mesh, compute and the upscaler's fixed 2048x1152 dominate): 683x384 cost 14.3 ms and 1536x864 14.7 ms on
# an M4 Pro, yet at 683x384 the extrapolation put 1536x864 at about 300 units against the 83 it allows, so the controller sat at its floor for good (game note, Dynamic resolution).
# The stub replaces the level function. With DM_DYNAMIC_RESOLUTION 0 (the default; state +0x40 0) it returns 0: full resolution. With 1 it climbs on what was measured at each
# level, with no model of how the cost grows. The threshold is the game's at 60 fps; under a host frame rate target below 60 (state +0, DM_FPS_TARGET 30) it is scaled by
# 60 / target, the GPU time a frame of that rate has (83 → 166, about 32.8 ms at 30 fps), so the resolution only drops when the frame would miss the target the player chose.
# One level down when the load (+0x8) has been over the threshold for 8 calls in a row, and that level is marked as not fitting; one level
# up when the load fits and the level above was never measured, fitted when it was last measured, or was measured more than 600 calls (about 10 s at 60 fps, 20 s at 30) ago; else the current level
# (+0x174). Nothing is decided or recorded until a level has held 8 calls: the load is read a few frames late, so before that it may be the previous level's. The 8 calls over in a
# row keep a single slow frame, or the first frames at a new size (its render targets), from marking a level that fits (on the full library at level 1: one burst to 90 against loads
# of 77-80 at levels 2 and 1). The game's counters still pace the steps (down after ReduceCounterMax frames, up after IncreaseCounterMax); its level count (+0x1a0) is the floor.
# The memory is in the state page: +0x200 calls, +0x204 the last call's level, +0x208 calls at it, +0x20c calls over in a row, +0x210 the load measured at each level (16 floats),
# +0x250 the call it was measured at (0 = never). Run against a model of the update (a level moves after the stub asked 5 times up or 2 times down; the load two frames late): a load
# of 70 at every level climbs from the floor to full size in 9 steps, as does Ocarina's measured 72-80 with a spike every 37 frames and a burst after each change; a load that grows
# with the pixel count settles at the highest level that fits and tries the one above once per 600 calls; a scene that gets lighter climbs again, a heavier one steps down.
# The function is a leaf: x2..x11, x16, x17 and s0..s2 are free, w0 its only result (the original also stores its predicted cost at +0x18, which only it and the update's own
# decision read). The update's fingerprint is required too: +0x8 and +0x174 are its fields
drs_controller = (   # drs_stub.s, assembled with clang; x0 the controller, x16 the state page (the ADRP before it)
    0xb9404211, 0x35000071, 0x2a1f03e0, 0xd65f03c0,                                                   # off (state +0x40 0): level 0
    0xbd401001, 0xbd400202, 0x1e202048, 0x540000ed, 0x52a84e0a, 0x1e270140, 0x1e202040, 0x5400006a,   # threshold, × 60 / the target fps (state +0, a float) under 60
    0x1e200821, 0x1e221821,
    0xbd400800, 0xb9417402, 0xb941a003, 0x7100005f, 0x1a9fa042, 0x528001e9, 0x6b09005f, 0x1a89d042,   # load, level (0..15), count
    0xb9420204, 0x11000484, 0xb9020204, 0xb9420605, 0xb9420a06, 0x6b0200bf, 0x1a8617e6, 0xb9020602,   # calls + 1; calls at this level
    0xb9020a06,
    0x35000046, 0xb9020e1f, 0x91084207, 0x91094208, 0x710020df, 0x540003cb,                           # a new level: none over; under 8 calls: stay
    0x1e212000, 0x540001ad, 0xb9420e0b, 0x1100056b, 0xb9020e0b, 0x7100217f, 0x540002eb,               # over: under 8 in a row, stay
    0xbc2258e0, 0xb8225904, 0x51000469, 0x1100044a, 0x6b09015f, 0x1a89d140, 0xd65f03c0,               # 8 in a row: record it, down one (to the floor)
    0xb9020e1f, 0xbc2258e0, 0xb8225904, 0x34000182, 0x51000449, 0xb869590a, 0x340000ea, 0x4b0a008a,   # fits: record it; at 0 stay; the level above's record
    0x7109615f, 0x54000088, 0xbc6958e2, 0x1e212040, 0x5400006a, 0x2a0903e0, 0xd65f03c0,               # never, stale or fitting: up one
    0x2a0203e0, 0xd65f03c0)                                                                           # or stay
# shape_anchor.c built with the command in its header comment (__text words, little-endian hex)
_shape_anchor = (
    '484840b928650034405c40bd01103e1e0028211ee890a8520101271e0108211e2820201e2d640054223840bd0890b8520001271e4008201e0390201e0020231e'
    '03d0231e02a4231e890a005409008052401ca24e0a0c40f98a6200b44b0940f94b6200b4680140b9081153511f552571c16100546c0d40f9ac0100b40d0080d2'
    'a8b893528823b0726e3280520e20a0728f696d38ef00003408010f4a087d0e1bad050091bfc100f141ffff54080080524d8140f94a7942794c3d0012ae0500d1'
    '4a3d40920f1680524a7daf9b707491d2d045b7f2105dd4f270d1e5f20d000dcbbf010aebaa7dd09b4afd45d34db50f9bc23140faa03940fa4a018c1aada38752'
    'cda0ba721f010d6b0d0700548ddb86528d9bbb721f010d6b6d0c0054addb86528d9bbb721f010d6bc01000542d398c522d2abc721f010d6b60130054edfc8e52'
    'ede6af721f010d6b6125005403e4006f5f290071cd1700545f310071cd2000545f350071a02900545f390071602c00545f510071012400540e0080526f2d9e52'
    'af46b2722d0080521089a8520402271e300080528d01001403102c1e0328231e6800381e63b8a15e63d8215e0020231ee913881a00e4006f401c201e28791e12'
    '1f150071205700543f19007141f4ff54223440bd03103c1e2108031f213400bd087cb752ae020014cd9a92526d63b5721f010d6b8c020054edfe8b520df0b272'
    '1f010d6b800700548ddc9c522d7eb3721f010d6b011f00544d3d0012bf0d0071601800545f610071601700545f190071211e00540e0080528f6c8c52af20ac72'
    'fd000014ed9a92526d63b5721f010d6be00500546d2e9d526d6cb6721f010d6ba11c005403e4006f5f4501716d0d00545f7101718c1300545f490171c0280054'
    '5f590171802600545f690171411b00540e00805210008052af488e52ef93a972d3000014cda38752cda0ba721f010d6bc0050054adf59652edefba721f010d6b'
    'a11900545f3d00716d0d00545f410071001a00545f4d0071801a00545f510071a11800540e0080522f4391522f17b972d100001403e4006f5f15007120080054'
    '5f7d007120070054bb0000145f050071200c00545f150071e11600540e0080520f9497526f1fa372d00080524d0080521169a8522302271e641ca34e23010014'
    '5f150071811500540e0080520faf81524f8aa272f0008052ad00805203e4006f119fa852180100145f110071600a00545f150071011400540e008052ef4f8152'
    'cf3ca3722d0080521000885290b3a8720402271e90a1a8520302271e300080520a01001403e4006f5f0d00716c0100545f090071e00f00545f0d0071c1110054'
    '0e008052afd98e52af32af72300080524d0080528d0000145f110071200100545f1d0071811000540e008052100080524d008052cffe88528fa4bc7283000014'
    '0e008052100080522d0080528f9c93520f56aa727d0000145f4100718d0d00545f450071c01a00545f010171801800545f450171010e00540e00805210008052'
    '8f4881526f4fa172690000145f1100712c0800545f090071801000545f0d0071a10c00540e0080520f8d83526f63bb72810000145f0d0071c00e00545f150071'
    'a10b00540e0080526f9d92528f70a272690000140e0080528f6a85520fd0a1724d008052100088525095a8720402271e10aea852090000140e0080520ff58552'
    '4fd7bf724d018052f0a0a8520402271e1000905230a1a8720302271ef0030aaaba0000145f750171201600545f790171e01300545f7d0171e10700540e008052'
    '300080520d018052aff29452afb6b872ac0000140e008052300080526d008052aff29452afb6b872450000140e008052cf4096524f03a97230008052eda0a852'
    'a401271eedafa852a301271eed030aaa9e0000145f150071200900545f190071a10400540e008052affc9d52cf73bd72460000145f2d0071800a00545f310071'
    'a10300540e0080526fc981522f53ae7230008052cd008052110090525192a8722402271e1199a8522302271e870000140e0080526faa83520f91b2722d008052'
    '04e4006f30008052800000145f2d0071a00a00545f410071e10000540e00805210008052cf2a86522fa6ae72ed008052060000140d008052100080520f008052'
    '2e00805203e4006f04e4006f6f0000140e008052300080526d008052cf4096524f03a972060000140e008052cf1091522ff7b872300080526d008052f1a0a852'
    '2402271ef1afa8522302271e5f0000140e008052eff892522fc8a972300080526d018052f6ffff170e0080526fbf83526f83bb72b0008052050000140e008052'
    '8f659d52cf13bd72300080526d008052519fa8524c0000140e008052cffb81522f73ae7230008052cd008052110090525192a8722402271e11009852319ba872'
    '2302271e410000140e0080520f9781522f33ae7230008052cd008052110090525192a8722402271e11008852519aa8722302271e350000140e0080522f2e8252'
    '2f93ae72300080524d008052110090525192a8722402271ed172a8522302271e2a0000140e0080526fe682528f22be72300080526d008052220000140e008052'
    '100080520f3f9b52cf7db1722d018052aeffff170e008052100080522f6d9052cfa5ad722d018052a8ffff170e0080520f1e8e522f02b372100000140e008052'
    '300080526d008052cf4096524f03a9720c0000140e00805210008052cf8195520fc0b5722d01805298ffff170e0080524faf9052cfb8a572300080528d008052'
    'f1a0a8522402271e5f010c6bb1319f1a51080034623940b95f000c6bcc059f1a4c2600370ca840b98c6516539f01106bc12500546c1140f98c2500b46b1540f9'
    '4b2500b48e596af8ae0100b4020080d2acb893528c23b072633280520320a072c4696238e40000348c01044a8c7d031b420400915fc000f141ffff540c008052'
    '9f010f6b212300546b596af8eb2200b46c3940b98c2907539f01106b612200548820201e80000054653140bda020241ec12100546820201e80000054652d40bd'
    'a020231e212100543f120071ed2300543f160071802400543f1a0071002600543f2a0071c1290054025840bd4020231e01010054035c40bd0210201e2210021f'
    '6020241e802b00546020221e402b005451018052500000145f010c6ba20900546d3940b9bf010c6b410900540ca840b98c0d0a120d28a0529f010d6ba1080054'
    '6b1540f96b0800b46a596af82a0800b44b3940b96b0d19127f010a71a1070054432d40bd0baea8526401271e6020241e01070054433140bdeaa0a8524401271e'
    '6020241e610600540a0080520b0080526d008052230040bd6540211e6820201ea54c231e231440bd6640211e6820201ec64c231ec618251eec4d82526c50a772'
    '8701271ea020271e05e4006fc5cc251ea020271e6d1b00540610201e2710061feca0a8529001271e2640061f7f010071e61c261ec618241ec618251e301040bd'
    '251840bdd108301e6708261e311c022dc608251e261800bd4a19003412102c1e8408321e303a301e3148462d10c6041fe338231e63c8041f300c062dc338251e'
    '6288041f223800bdf1030daa02000014110080523f0d0071001400543f11007160130054a9118a52e975bc721f01096b8d02005489f28f52a999a6721f01096b'
    '4d060054695a9e5209f9ab721f01096bac07005469168352895ca8721f01096b8c0f0054a9f28f52a999a6721f01096b4011005449648952e9e4a67282000014'
    '492e9d52696cb6721f01096b0c020054c9fe8b5209f0b2721f01096bad06005469dc9c52297eb3721f01096b4c0a0054e9fe8b5209f0b2721f01096be00e0054'
    '09d689528914b3726f000014a9a38752c9a0ba721f01096b2d06005429148952e9bcbb721f01096b4c090054c9a38752c9a0ba721f01096b000d0054a9f59652'
    'e9efba724900001409299d52c964a2721f01096bad050054a9609e5249fba5721f01096b8c08005429299d52c964a2721f01096bc00a005409b788520961a572'
    '5100001449c1845249fcad721f01096bec080054895a9e5209f9ab721f01096b60090054897b9752e9c6ad7246000014c9d28552a919b0721f01096be0080054'
    '29369c52695bb0721f01096b00080054c9179b52a9e0b2723b000014692e9d52696cb6721f01096b2007005469f49852e9d1b9721f01096b00070054c98e8052'
    '29ecb97230000014c9118a52e975bc721f01096b20060054c97e9452292dbe721f01096b40050054693a9a520941bf722500001489dc9c52297eb3721f01096b'
    'c0040054e9af9452a95fb6721e00001449148952e9bcbb721f01096b8003005429398c52292abc721f01096b600300541e000014c9609e5249fba5721f01096b'
    '60020054c9d79c52c955a6720e00001489168352895ca8721f01096b8001005429e186526969aa7207000014e9fc8e52e9e6af721f01096b0001005469c18452'
    '49fcad721f01096b01010054281e00511f050071c80000540868b7520101271e0028211e203800bdc0035fd6223440bd080090524884a8720301271e4020231e'
    '2a0100540310221e080090524884b8720401271e4020241ec80000544138211e020000142128221e213400bd0390221e0850b7520101271e6000011feaffff17'
    'f1030daa44ffff173f060071000600543f0a007141060054223440bd4238211e2d000014035c40bd2228241e6020241e61000054025c00bd431ca24e6020221e'
    '41fbff54223440bd03103c1e2108031f213400bd0878b752d1ffff175f3100710b0090522b91b8726201271e8b57a8526401271e820c221e5f2d00710a009c52'
    'ca90a8724401271e820c221e0aaea8524401271e8318231e2440211e2518462d270040fd4514071f4410a75fc228241e2508062de290830f220000fd220840bd'
    '6208221e220800bd13ffff17223440bd2228221e223400bd0fffff173f120071eb179f1a3f2e0071ea179f1a48e1ff542c0080528c21d11a0e2381529f010e6a'
    'a1daff543f26007161e0ff54223040bd4a8fa8524301271e4020231e2d010054223440bd4138211e213400bd0874b7529bffff17025c00bd51018052f6feff17'
    '31018052f4feff17')

# Per-view Vert+ helper for sead::PerspectiveProjection (x8 = proj, x16 = state; x9..x12, x17, s0..s5, nzcv free).
# Serialized by a leaf ARMv8.0 spinlock (ldaxr/stlxr + yield, stlr wzr on exit) at state +0x3fc because camera update
# and device proj run concurrently across main and worker threads. Keeps 64 move-to-front LRU slots of
# {u64 view, f32 fovy, f32 tan} packed from state +0x400 (MRU) to +0x7ff (LRU); first zero view ends the populated
# prefix. Steady-state hits at slot 0 return with zero table writes; evictions drop slot 63.
proj_apply_body = (
    0x910ff20a, 0x5280002c, 0x885ffd49, 0x35000069, 0x8809fd4c, 0x34000069, 0xd503203f, 0x17fffffb,   # acquire spinlock at state +0x3fc (ldaxr/stlxr + yield)
    0xbd40b105, 0xbd405a00, 0xbd00b100, 0xbd406200, 0x1e202008, 0x54000ded,                           # s5 = old aspect; aspect = r; tol <= 0 (Hor-): unlock & ret
    0xbd40a103, 0xbd40ad04, 0x1e202088, 0x54000d6d,                                                   # s3 = fovy, s4 = tan; tan <= 0 or NaN: unlock & ret
    0x9110020a, 0x9120020c, 0xaa0a03eb,                                                               # x10 = state+0x400 (MRU), x12 = state+0x800, x11 = x10
    0xf9400169, 0xeb08013f, 0x54000140, 0xb40000a9, 0x9100416b, 0xeb0c017f, 0x54ffff41, 0xd100418b,   # find view == x8 (hit), view == 0 (miss), or evict slot[63]
    0xbd405a01, 0x1e2120a0, 0x54000ba0, 0x1400000f,                                                   # miss: old aspect == r -> untracked view, unlock & ret; else promote
    0x2d410961, 0x1e232020, 0x54000060, 0x1e242040, 0x54000141,                                       # hit: check own slot's (fovy, tan) first; changed -> promote & widen
    0xeb0a017f, 0x54000aa0,                                                                           # steady state at slot[0] (MRU): zero-write fast unlock & ret
    0xa9ff4569, 0xa9014569, 0xeb0a017f, 0x54ffffa1, 0xf9000148, 0x2d010941, 0x1400004e,               # steady state at slot[i>0]: shift [0..i-1] -> [1..i], write MRU, unlock & ret
    0xeb0a017f, 0x540000a0, 0xa9ff4569, 0xa9014569, 0xeb0a017f, 0x54ffffa1, 0xf9000148,               # promote into slot[0]: shift [0..x11-16], slot[0].view = x8
    0x9100414b, 0xeb0c017f, 0x54000140, 0xf9400169, 0xb4000109,                                       # scan populated slot[1..63] (stop on view == 0) for copied angle
    0x2d410961, 0x1e232020, 0x540007c0, 0x1e242040, 0x54000780, 0x9100416b, 0x17fffff6,               # match fovy or tan -> record in slot[0] without double-widening
    0xbd405e01, 0x1e210880, 0xbd00ad00, 0x1e2e1001, 0x1f000402, 0x1e21c042, 0x1e221821, 0x1e210802,   # widen: tan' = tan * k; cos' = 1 / sqrt(1 + tan'^2); sin' = tan' * cos'
    0x2d148502,                                                                                       # stp sin', cos', [x8, #0xa4]
    0x52904f51, 0x72a80351, 0x1e270221, 0x1e212000, 0x5400010c,                                       # Cephes atanf range reduction: > tan(3pi/8) -> hi
    0x528279b1, 0x72a7da91, 0x1e270221, 0x1e212000, 0x5400012c, 0x1e2703e2, 0x1400000e,               # > tan(pi/8) -> mid; else base = 0
    0x5281fb71, 0x72a7f931, 0x1e270222, 0x1e3e1001, 0x1e201820, 0x14000008,                           # hi: base = pi/2, x = -1 / x
    0x5281fb71, 0x72a7e931, 0x1e270222, 0x1e2e1003, 0x1e233801, 0x1e232803, 0x1e231820,               # mid: base = pi/4, x = (x - 1) / (x + 1)
    0x1e200801, 0x529e1a31, 0x72a7b491, 0x1e270223, 0x528370b1, 0x72b7c1d1, 0x1e270224, 0x1f011063,   # odd degree-7 minimax polynomial in z = x^2
    0x52924bf1, 0x72a7c991, 0x1e270224, 0x1f011063, 0x52954551, 0x72b7d551, 0x1e270224, 0x1f011063,
    0x1e210863, 0x1f000063, 0x1e232842, 0x1e222842, 0xbd00a102,                                       # fovy' = 2 * atan(tan'); str fovy', [x8, #0xa0]
    0xbd40a103, 0xbd40ad04, 0x2d011143,                                                               # record (fovy', tan') in slot[0] + 8
    0x910ff20a, 0x889ffd5f, 0xd65f03c0)                                                               # release spinlock at state +0x3fc (stlr wzr); ret

screen_shape_functions = {
    'graphics init': {'size': 0x570, 'fingerprints': ['f2c5558922a471ab585d374cc9293013d48da1562d43169367efdc8ea90a3fe8']},   # main+0x1202ce0
    'scene app init': {'size': 0x273c, 'fingerprints': ['2227b93a9fa9dd0fd9aeb64359649df6e2ade519a8e47fa560f840efcdb5d7e7']},   # main+0x31f3890
    'base scene defaults': {'size': 0x3cc, 'fingerprints': ['4d34ae0b1d0fa05603a24e64aae393040502bdfda2fc053a5c3c02ffda42053e']},   # main+0x108b300
    'display mgr defaults': {'size': 0x4e0, 'fingerprints': ['871e4f9e24b2007d3a9ddbb061b6d1a3709c05f623b356daba35fe1dfeb2004c']},   # main+0x36b2bc0
    'base res read': {'size': 0x1a0, 'fingerprints': ['c49c68fad34b6fce5c0dc0f519f5ddda261ad56778917dc2a711553a10cf4db1']},   # main+0xe82f30
    'display target a': {'size': 0x58, 'fingerprints': ['125411e6b2df56ae4e8c0f9c16f134b4ed9247aca4e426c72b406b1f838bfbb9']},   # main+0xd565a0
    'display target b': {'size': 0x1a8, 'fingerprints': ['212c9a344038bdcf99e4a462ecbe1bb58a2b6374d364debd0d0a0664e1dc1175']},   # main+0xebf370
    'display target c': {'size': 0x188, 'fingerprints': ['0b669aaafc4c17cef5c96ac9e4054895152937e9c780f0c72893973256e9dca7']},   # main+0xf96310
    'layout ortho': {'size': 0x7b0, 'fingerprints': ['fed0ce1f2ad6c8f6118a974ec7d5d5a346194a4c10a0fc01f894cfec3d0a1b68']},   # main+0x1520c80
    'layout view ortho': {'size': 0x62c, 'fingerprints': ['103de33fb929cda858c2fbd57b726e6e1bca705bad66de872701819fbf5c6089']},   # main+0x773b90
    'perspective proj': {'size': 0xb8, 'fingerprints': ['e36f61aa83e94dfacc860ab4dd60dd1362cdab40fa490aee9e921a7ae0f3156d']},   # main+0x3485cc0
    'camera update': {'size': 0x1648, 'fingerprints': ['66a50abf2237dee694c40d6a2371071d62e91379d40b643869d680f597bfab02']},   # main+0x33a8c0
    'device proj': {'size': 0x3b0, 'fingerprints': ['ab5c2809cdbc7f9e30b966872350ac69301aa246a9169610d038ea9480bde910']},   # main+0x23b910
    'layout calc matrix': {'size': 0x208, 'fingerprints': ['0e057804c3c8c7d14ff833983335d834e0bd7505e05263e9c065472b9d206c74']},   # main+0x14e9980
    'pane global matrix': {'size': 0x46c, 'fingerprints': ['4eba5ac4bdf9d227e40612fa426d39fbe1abaf00fc069d5d6ba382809b5c5a5c']},   # main+0x152caa0
    # shape_anchor.c reads the array bounds and class fields written by these two functions.
    'layout pane array': {'size': 0x1d0, 'fingerprints': ['cbf1ceccfe3fca0e81ff2f0c4013e728f16c16de2ee4fc928ec2e9f848d2be8f']},   # main+0x1525d60
    'pane constructor': {'size': 0xfbc, 'fingerprints': ['48ccdf26b4c9a8212e6f4b169b89bb834b3c32f8804bb07a172f37b52f8535ef']},   # main+0x1529620
    'movie draw': {'size': 0x158, 'fingerprints': ['cc1ca04feb1ca4e553a6c7a4f36f99b13f56977185eea8ef5cd8dd3dbbdcdbcd']},  # main+0x3b5c710
}

# 1.1.3 (main b2881798): the same eighteen functions at their 1.1.3 addresses, each matched once. Their code is v131072's with a global loaded at another in-page offset, a
# block the compiler laid out elsewhere or a callee that changed; every stub site is the same word at the same offset, so each site's free registers are v131072's. Five keep
# v131072's fingerprint. The HUD helper's layouts are 1.1.1's byte for byte (all 999 UI files of the RomFS), and it verifies each pane it edits
screen_shape_functions_113 = {
    'graphics init': {'size': 0x570, 'fingerprints': ['dbd8aaf654540519a23a34ab46fc576df0c6b0df6da7886132701203a2117901']},   # main+0x11da720
    'scene app init': {'size': 0x273c, 'fingerprints': ['043cfc4ce33ffba9f68a19a2561db7a5510f8ba2cef8b74745dc82df753c03e6']},   # main+0x31c7800
    'base scene defaults': {'size': 0x3cc, 'fingerprints': ['0048c00e0791d7464581dc6b8a5c1d2080270616b06ea51ab813068fcf996108']},   # main+0x106ce50
    'display mgr defaults': {'size': 0x4e0, 'fingerprints': ['871e4f9e24b2007d3a9ddbb061b6d1a3709c05f623b356daba35fe1dfeb2004c']},   # main+0x368c2e0, v131072's
    'base res read': {'size': 0x1a0, 'fingerprints': ['c49c68fad34b6fce5c0dc0f519f5ddda261ad56778917dc2a711553a10cf4db1']},   # main+0xe3ca20, v131072's
    'display target a': {'size': 0x58, 'fingerprints': ['125411e6b2df56ae4e8c0f9c16f134b4ed9247aca4e426c72b406b1f838bfbb9']},   # main+0xd1def0, v131072's
    'display target b': {'size': 0x1a8, 'fingerprints': ['212c9a344038bdcf99e4a462ecbe1bb58a2b6374d364debd0d0a0664e1dc1175']},   # main+0xead980, v131072's
    'display target c': {'size': 0x188, 'fingerprints': ['378221aea7d67f03a6d574704e36b359fe15682d40a86229259a353c2deb7fc5']},   # main+0xf91a00
    'layout ortho': {'size': 0x7b0, 'fingerprints': ['eeb2f16ee02859876779e5bc91f72b25b4f6b3bb13d983cdcfe48995d19f3a67']},   # main+0x14f4720
    'layout view ortho': {'size': 0x62c, 'fingerprints': ['10605ddb8896689412a1926192eee5783b0e84eeefae45ceda6d46a70f1809d8']},   # main+0x8412a0
    'perspective proj': {'size': 0xb8, 'fingerprints': ['a8298cf318343c1b90129214a61ccaec09091e98a9139af3a2cae51c9af4cdb6']},   # main+0x345ec20
    'camera update': {'size': 0x1648, 'fingerprints': ['cd3ad74123553502667069e391e06e813878a835e5d2ca9f239ca4f58c4222d6']},   # main+0x37d6e0
    'device proj': {'size': 0x3b0, 'fingerprints': ['abcd05a917ec2e1f8a9398496bc1b6c7b146c3174884deac13e38cac0d8596b1']},   # main+0x29f0d0
    'layout calc matrix': {'size': 0x208, 'fingerprints': ['37bd72815700bc0843a1efdf38b92c3b8f4411a8d5fa4501c458a23d35ca66e9']},   # main+0x14bd420
    'pane global matrix': {'size': 0x46c, 'fingerprints': ['4eba5ac4bdf9d227e40612fa426d39fbe1abaf00fc069d5d6ba382809b5c5a5c']},   # main+0x1500540, v131072's
    'layout pane array': {'size': 0x1d0, 'fingerprints': ['52f3e288f492837351af867e332ec2e258b34fe903ef410ea3de0369742bad6d']},   # main+0x14f9800
    'pane constructor': {'size': 0xfbc, 'fingerprints': ['43e7e29c9fc1e09bc76e2d7f338ad78d60fbaacffe0ad2f08d689ab97358bc65']},   # main+0x14fd0c0
    'movie draw': {'size': 0x158, 'fingerprints': ['75954eb04eb31fd020ea9cfe1e13cb6f0ff491d8a76f2a9df3993a89021a2693']},   # main+0x3b3e050
}


def screen_shape(ctx):
    # Render sizes, projections, panes and movies must agree on the output shape.
    found = getattr(ctx, 'found', None)
    ss = found.get('screen_shape') if isinstance(found, dict) and 'screen_shape' in found else ctx.others
    if not ss or any(ss.get(name) is None for name in screen_shape_functions):
        return
    here, emit, fs_site, fs_put, FS_STATE_OFF = ctx.here, ctx.emit, ctx.site, ctx.put, ctx.state
    def patch_height(site, orig_hex, state_off, kind, why):
        fs_site(site, orig_hex)
        start = here()
        emit(int.from_bytes(bytes.fromhex(orig_hex), 'little'))
        emit(ADRP(16, here(), FS_STATE_OFF))
        emit(0xb9400210 | ((state_off // 4) << 10))   # ldr w16, [x16, #state_off]
        if kind == 'hi32_4_3':
            body = (0x340000b0,   # cbz w16, +20
                    0x531e7610,   # lsl w16, w16, #2
                    0x52800071,   # mov w17, #3
                    0x1ad10a10,   # udiv w16, w16, w17
                    0xb3607e08)   # bfi x8, x16, #32, #32
        elif kind == 'hi32':
            body = (0x34000050,   # cbz w16, +8
                    0xb3607e08)   # bfi x8, x16, #32, #32
        elif kind == 'w10':
            body = (0x34000050,   # cbz w16, +8
                    0x2a1003ea)   # mov w10, w16
        elif kind == 'f32_w8':
            body = (0x34000070,   # cbz w16, +12
                    0x1e230200,   # ucvtf s0, w16 (s0 overwritten at site+4)
                    0x1e260008)   # fmov w8, s0
        for w in body: emit(w)
        emit(B(here(), site + 4))
        fs_put(site, [B(site, start)], why)

    # All 1920x1080, 2560x1440, 1280x720, and 1080.0f height sites across InitializeGraphicsSystem, scene defaults, and display manager.
    sites = [
        ('graphics init',        0x204, '08b4c0f2', 0x48, 'hi32_4_3', 'swapchain height = host oh * 4 / 3'),
        ('graphics init',        0x3c0, '8886e8f2', 0x50, 'hi32',     'virtual screen height = host layout height'),
        ('scene app init',       0x168, '08b4c0f2', 0x48, 'hi32_4_3', 'scene app RT height (2560x1440 -> 2560 x oh*4/3)'),
        ('scene app init',       0x174, '0887c0f2', 0x48, 'hi32',     'scene app RT height (1920x1080 -> 1920 x oh)'),
        ('base scene defaults',  0x38c, '0887c0f2', 0x48, 'hi32',     'base scene full height (1920x1080 -> 1920 x oh)'),
        ('base scene defaults',  0x39c, '085ac0f2', 0x4c, 'hi32',     'base scene layout height (1280x720 -> 1280 x lh)'),
        ('display mgr defaults', 0x00c, '0a878052', 0x48, 'w10',      'display mgr table height (1080 -> oh)'),
        ('base res read',        0x114, 'e890a852', 0x48, 'f32_w8',   'base res reference height (1080.0f -> (float)oh)'),
        ('display target a',     0x044, '0887c0f2', 0x48, 'hi32',     'display target height a (1920x1080 -> 1920 x oh)'),
        ('display target b',     0x110, '0887c0f2', 0x48, 'hi32',     'display target height b (1920x1080 -> 1920 x oh)'),
        ('display target c',     0x130, '0887c0f2', 0x48, 'hi32',     'display target height c (1920x1080 -> 1920 x oh)'),
    ]
    for key, off, orig_hex, state_off, kind, why in sites:
        patch_height(ss[key] + off, orig_hex, state_off, kind, why)

    # Layout2 ortho projection builder: scales 16:9 canvas height (>= 1000 wide, e.g. 1920x1080 or 1280x720) by state +0x5c (k = (16/9) / aspect) so UI widgets keep 1:1 pixel aspect.
    # At +0x208 (orig ldr q6, [sp, #0xa0]), x16/x17, v0..v3 and nzcv are free; stores updated {W, H'} back to [sp, #0xa0] for both ortho blocks (x19+0xbf0 and x19+0xca0).
    ortho_fn = ss['layout ortho']
    ortho_site = ortho_fn + 0x208
    fs_site(ortho_site, 'e62bc03d')   # ldr q6, [sp, #0xa0]
    start = here()
    emit(0x3dc02be6)
    emit(ADRP(16, here(), FS_STATE_OFF))
    for w in (0xb9404a11, 0x34000291, 0x52a88f51, 0x1e270222, 0x5e0404c0, 0x1e222000, 0x540001eb,
              0x5e0c04c1, 0x1e245002, 0x1e261003, 0x1e220800, 0x1e230822, 0x1e223800, 0x1e20c000,
              0x1e221002, 0x1e222000, 0x540000aa, 0xbd405e02, 0x1e220821, 0x6e0c0426, 0x3d802be6):
        emit(w)
    emit(B(here(), ortho_site + 4))
    fs_put(ortho_site, [B(ortho_site, start)], 'Layout2 ortho canvas height scaled by (16/9) / aspect when screen aspect is active')

    # Layout view draw (main+0x773b90): builds the screen-space OrthoProjection (-W/2..W/2, -H/2..H/2) at +0x398 (orig ldp s0, s1, [x0]) into the 0x90-byte UBO copied to Layout2.
    # Scales 16:9 viewport height s1 (W >= 1000) by state +0x5c (k = (16/9) / aspect) so 2D HUD widgets render 1:1 without vertical stretch. x16/x17, s2..s4 and nzcv are free there.
    vo_fn = ss['layout view ortho']
    vo_site = vo_fn + 0x398
    fs_site(vo_site, '0004402d')   # ldp s0, s1, [x0]
    start = here()
    emit(0x2d400400)
    emit(ADRP(16, here(), FS_STATE_OFF))
    for w in (0xb9404a11, 0x34000211, 0x52a88f51, 0x1e270222, 0x1e222000, 0x5400018b,
              0x1e245002, 0x1e261003, 0x1e220804, 0x1e230822, 0x1e223884, 0x1e20c084,
              0x1e221002, 0x1e222080, 0x5400006a, 0xbd405e02, 0x1e220821):
        emit(w)
    emit(B(here(), vo_site + 4))
    fs_put(vo_site, [B(vo_site, start)], 'Layout view ortho height scaled by (16/9) / aspect when screen aspect is active')

    # The 3D projections (sead::PerspectiveProjection: fovy +0xa0, sin/cos/tan of fovy/2 at +0xa4..+0xac, aspect +0xb0).
    # On a taller screen, a ~16:9 projection (|aspect - 16/9| <= 0.01), or one at the screen's ratio that the helper widened before, updates
    # the object itself before the matrix is built so every reader — including camera update (+0x33ab44/+0x33ab64) and scene view
    # culling and sun-shadow fitting (main+0x235be0, tanf at main+0x237468) — sees the view that is drawn (issue #3202).
    # - Always writes aspect = r (state +0x58) into +0xb0.
    # - When Vert+ is active (state +0x60 tol > 0; DM_SCREEN_FOV=off sets -1.0 for Hor-), updates +0xac = tan * k (state +0x5c),
    #   +0xa8 = 1 / sqrt(1 + tan'^2), +0xa4 = tan' * cos', and +0xa0 = 2 * atan(tan') (Cephes single-precision range reduction +
    #   degree-7 odd minimax polynomial, < 1e-7 rad error).
    # - Whether a view is widened already is kept per view in a 64-slot move-to-front LRU table at state +0x400..+0x7ff of
    #   {view, fovy, tan} as the helper last left them (populated entries packed from slot 0 upward, ending at view == 0),
    #   serialized by a leaf ARMv8.0 spinlock at state +0x3fc (camera update and device proj run across main and worker threads;
    #   issue #3827). A steady-state hit checks its own slot first (zero table writes when already MRU); an angle change (sead's
    #   setFovy writes fovy/sin/cos/tan, not the aspect) promotes the view and widens it unless another populated slot holds
    #   that widened fovy or tan (copied widened angle). Active views stay hot so transient projections evict only the LRU tail
    #   (slot 63). A view at r without a slot is left alone.
    #   The earlier guard keyed on aspect != 16:9 and a 64-entry ring of fovy values shared by all views: an angle set again
    #   after the aspect had become r was drawn unwidened (11% narrower at 16:10), and a widened angle evicted from the ring by
    #   other views' updates was widened twice, so the 3D view jumped between the two at random.
    # Fast path (shape off, or a projection of another shape, including NaN) uses only x16/x17/s0-s2/nzcv with no stack traffic;
    # slow path saves x8..x12 and x30 around the shared leaf helper (s0..s5, x16, x17, nzcv are free at all three sites).
    proj_apply = here()
    for w in proj_apply_body:
        emit(w)
    for key, off, orig_hex, base, what in (
            ('perspective proj', 0x000, '0084552d', 0, 'sead::PerspectiveProjection::doUpdateMatrixImpl_ (ldp s0, s1, [x0, #0xac])'),
            ('camera update',    0xf6c, '4084552d', 2, 'camera update inlined projection update (main+0x33b82c, ldp s0, s1, [x2, #0xac])'),
            ('device proj',      0x098, '008c552d', 0, 'device projection inlined update (main+0x23b9a8, ldp s0, s3, [x0, #0xac])')):
        site = ss[key] + off
        fs_site(site, orig_hex)
        start = here()
        emit(ADRP(16, here(), FS_STATE_OFF))
        for w in (0xb9404a11, 0x340002d1,                  # ldr w17, [x16, #0x48]; cbz w17, orig
                  0xbd40b000 | (base << 5),                # ldr s0, [P, #0xb0]
                  0xbd405a01, 0x1e212000, 0x54000140,      # ldr s1, [x16, #0x58]; fcmp s0, s1; b.eq helper (the screen's ratio: a view widened before whose angle the game may have set again)
                  0x5291c731, 0x72a7fc71, 0x1e270221,      # s1 = 16/9
                  0x7ea1d401,                              # fabd s1, s0, s1
                  0x529ae151, 0x72a78471, 0x1e270222,      # s2 = 0.01
                  0x1e222020, 0x54000128,                  # fcmp s1, s2; b.hi orig (also skips NaN)
                  0xa9bd27e8, 0xa9012fea, 0xa9027bec,      # stp x8,x9,[sp,#-0x30]!; stp x10,x11,[sp,#0x10]; stp x12,x30,[sp,#0x20]
                  0xaa0003e8 | (base << 16)):              # mov x8, P
            emit(w)
        emit(BL(here(), proj_apply))
        for w in (0xa9427bec, 0xa9412fea, 0xa8c327e8):     # ldp x12,x30,[sp,#0x20]; ldp x10,x11,[sp,#0x10]; ldp x8,x9,[sp],#0x30
            emit(w)
        emit(int.from_bytes(bytes.fromhex(orig_hex), 'little'))   # orig: reload updated tan and aspect from the object
        emit(B(here(), site + 4))
        fs_put(site, [B(site, start)], what + ': a ~16:9 projection updates aspect and Vert+ fovy/sin/cos/tan in the object (Hor- if DM_SCREEN_FOV=off)')

    # The movie's draw (main+0x3b5c710, the title screen's background and the opening): its sead::Viewport at x29 - 0x28 (min x, y at +0x8, +0xc, max x, y at +0x10, +0x14) is
    # the whole frame buffer, so the 16:9 movie (1920x1080, 2560x1440 after the upscale) filled a 2560x1920 frame at 4:3, 1.33x taller (an oval moon). At +0x64, after the viewport
    # is built and before main+0x2846e0 applies it (viewport and scissor), a rect taller than 16:9 becomes 16:9 about its centre; the frame is already cleared to black above and
    # below. x16 / x17 and s0-s7 are free there (x8 / x9 are loaded by the original instruction, the next call's arguments after it)
    movie_fn = ss['movie draw']
    movie_site = movie_fn + 0x64
    fs_site(movie_site, '69a241a9')   # ldp x9, x8, [x19, #0x18]
    start = here()
    emit(0xa941a269)
    emit(ADRP(16, here(), FS_STATE_OFF))
    for w in (0xb9404a11,   # ldr w17, [x16, #0x48]   oh (0 = 16:9)
              0x34000271,   # cbz w17, out
              0xd100a3b1,   # sub x17, x29, #0x28     the viewport
              0x2d410620,   # ldp s0, s1, [x17, #0x8]
              0x2d420e22,   # ldp s2, s3, [x17, #0x10]
              0x1e203844,   # fsub s4, s2, s0         width
              0x1e213865,   # fsub s5, s3, s1         height
              0x52a7e210,   # mov w16, #0x3f100000    9 / 16
              0x1e270206,   # fmov s6, w16
              0x1e260886,   # fmul s6, s4, s6         the 16:9 height
              0x1e2620a0,   # fcmp s5, s6
              0x5400012d,   # b.le out                not taller
              0x1e2638a7,   # fsub s7, s5, s6
              0x52a7e010,   # mov w16, #0x3f000000    0.5
              0x1e270204,   # fmov s4, w16
              0x1e2408e7,   # fmul s7, s7, s4         half the extra height
              0x1e272821,   # fadd s1, s1, s7
              0x1e273863,   # fsub s3, s3, s7
              0xbd000e21,   # str s1, [x17, #0xc]
              0xbd001623):  # str s3, [x17, #0x14]
        emit(w)
    emit(B(here(), movie_site + 4))   # out
    fs_put(movie_site, [B(movie_site, start)], 'Movie draw viewport kept 16:9 about its centre on a taller screen when screen aspect is active')


    # Layout2 pane matrix (main+0x14e9980): for fullscreen PicturePanes (width >= 1000, height >= 700, ~16:9), scales Y matrix row by state +0x5c (k = (16/9) / aspect) so full-screen faders cover the expanded canvas without letterboxing.
    calc_fn = ss['layout calc matrix']
    calc_site = calc_fn + 0x19c
    fs_site(calc_site, '6042883c')   # stur q0, [x19, #0x84]
    start = here()
    emit(ADRP(16, here(), FS_STATE_OFF))
    for w in (0xb9404a11, 0x34000351, 0xb940aab1, 0x53166631, 0x7100063f, 0x540002c1, 0x2d4b0ea2,
              0x52a88f51, 0x1e270224, 0x1e242040, 0x54000224, 0x52a885f1, 0x1e270224, 0x1e242060,
              0x540001a4, 0x1e245004, 0x1e261005, 0x1e240844, 0x1e250865, 0x1e253884, 0x1e20c084,
              0x52a86911, 0x1e270225, 0x1e252080, 0x5400006a, 0xbd405e02, 0x4f829000, 0x3c884260):
        emit(w)
    emit(B(here(), calc_site + 4))
    fs_put(calc_site, [B(calc_site, start)], 'Layout2 fullscreen picture panes scaled by (16/9) / aspect when screen aspect is active')

    # The HUD and the menu bars at the taller screen's edges (shape_anchor.c, which says what moves). The pane global matrix function (main+0x152caa0) has the new
    # matrix in v0-v3 at +0x3b0 on both paths. At 16:9 skip the stack and call. Otherwise save v0-v3, call shape_calc, reload v0-v3 and run the original instruction.
    # x0-x17 are written before they are read after this point, and x30 is reloaded by the epilogue. The helper leaves x18 alone.
    pane_fn = ss['pane global matrix']
    site = pane_fn + 0x3b0
    fs_site(site, '68c20091')   # add x8,x19,#0x30
    start = here()
    original = start + 13 * 4
    emit(ADRP(16, here(), FS_STATE_OFF))
    emit(0xb9404a11)   # ldr w17, [x16, #0x48]
    emit(0x34000011 | ((original - here()) // 4 << 5))   # cbz w17, original
    for w in (0xd10103ff,    # sub sp,sp,#0x40
              0xad0007e0,    # stp q0,q1,[sp]
              0xad010fe2,    # stp q2,q3,[sp,#0x20]
              0xaa1303e0,    # mov x0,x19            the pane
              0x910003e1,    # mov x1,sp             its matrix (q0-q3)
              0xaa1003e2):  # mov x2,x16            the state page
        emit(w)
    emit(BL(here(), original + 8))   # shape_calc follows the original instruction and its return branch
    for w in (0xad4007e0,    # ldp q0,q1,[sp]
              0xad410fe2,    # ldp q2,q3,[sp,#0x20]
              0x910103ff):  # add sp,sp,#0x40
        emit(w)
    assert here() == original
    emit(0x9100c268)                     # add x8,x19,#0x30      (the original)
    emit(B(here(), site + 4))
    for k in range(0, len(_shape_anchor), 8): emit(int.from_bytes(bytes.fromhex(_shape_anchor[k:k + 8]), 'little'))
    fs_put(site, [B(site, start)], 'Layout2 pane global matrix: HUD panes past the 16:9 edge region and the menu bars moved to the taller screen\'s edges with their subtrees (shape_anchor.c)')
    ctx.capabilities.add('SCREEN_ASPECT')


# Under a host render scale below 1.0 (state +0x10, float bits in 1..0x3f7fffff), return level 0 (the game's full size, which render_scale then multiplies) so
# DM_DYNAMIC_RESOLUTION=1 does not fight DM_RENDER_SCALE. Self-contained (no jump into drs_controller), emitted only when render_scale also matches
drs_render_scale_guard = (   # x16 the state page; w17, w2 free (same leaf contract as drs_controller)
    0xb9401211,   # ldr w17, [x16, #0x10]   the host render scale's bits (1.0 = the game's own size)
    0x340000d1,   # cbz w17, +6             unset (0): fall through to drs_controller
    0x52a7f002,   # mov w2, #0x3f800000     1.0
    0x6b02023f,   # cmp w17, w2
    0x54000062,   # b.hs +3                 1.0 or more, negative, or NaN: fall through to drs_controller
    0x2a1f03e0,   # mov w0, wzr             level 0
    0xd65f03c0)   # ret


def dynamic_resolution(ctx):
    here, emit, fs_site, fs_put, FS_STATE_OFF = ctx.here, ctx.emit, ctx.site, ctx.put, ctx.state
    site = ctx.others.get('dynamic resolution')
    if site is None or ctx.others.get('dynamic resolution update') is None: return   # not both found in this build (a red line from the locator): the game's own dynamic resolution
    fs_site(site, '017c40bd')   # ldr s1,[x0,#0x7c]
    has_render_scale = ctx.others.get('render scale') is not None
    start = here(); emit(ADRP(16, here(), FS_STATE_OFF))
    if has_render_scale:
        for w in drs_render_scale_guard: emit(w)
    for w in drs_controller: emit(w)
    why = ('dynamic resolution level: 0 (full resolution) also under a render scale below 1.0, or with state +0x40 (DM_DYNAMIC_RESOLUTION) a climb on the load measured at each level'
           if has_render_scale else
           'dynamic resolution level: 0 (full resolution), or with state +0x40 (DM_DYNAMIC_RESOLUTION) a climb on the load measured at each level')
    fs_put(site, [B(site, start)], why)
    ctx.capabilities.add('DYNAMIC_RESOLUTION')


# Render scale (DM_RENDER_SCALE, state +0x10, dm/host/loader.c): the 3D views at that fraction of the game's own size, the dynamic resolution held at its top level (as Tears of the
# Kingdom's and Breath of the Wild's). The views' sizes come from the scale the engine stores at +0xd48 of its view-size update (str s0,[x20,#0xe5c]; v131072 main+0x31d3200, found by
# its fingerprint; the only float store to #0xe5c in main): the level's ResolutionReduceScale (0.75 at the top level) normalized by [x20+0xe58]/[x20+0xe50]. That store and the size
# loop after it (+0xdd8, which clears the "scale changed" bit 3 of [x20+0xe2c]) run only in a frame where the dynamic-resolution update (main+0x805aa0, which always returns the
# level's float scale in w0) answers status 0, a new scale: at a steady frame rate it answers status 2, so a stub at the store alone changes nothing until the game comes under load.
# Two stubs: at the update's answer (+0xce4, ubfx of its status byte) a host scale in (0.0, 1.0) whose last stored value (state +0x290, private area after drs_controller) does not
# match [x20+0xe5c] makes any non-1 status 0 so that frame recomputes the sizes (and re-applies if [x20+0xe5c] is ever reset); at the store (+0xd48) the freshly computed s0 is
# multiplied by the host's scale and recorded at state +0x290. The level stub above returns level 0 under such a scale, so the size is fixed; 1.0 (the loader's default) runs the
# game's own code. Registers and flags are preserved except x8 (the status read next) and s0 (stored, dead after +0xd48: reloaded at +0xd84).
# 1.1.3 (main+0x31a72a0, 0xfc4 bytes) has the same function with its argument kept on the stack instead of in w22, and x22 where x23 was: eight bytes less before
# these sites, the same words at +0xcdc and +0xd40 there (render_scale_113)
def _bcond(frm, to, cond): return 0x54000000 | (((to - frm) >> 2) & 0x7ffff) << 5 | cond
def _cbz_w(frm, to, rt): return 0x34000000 | (((to - frm) >> 2) & 0x7ffff) << 5 | rt


def render_scale_status_body(state_adrp, reg=20, field=0xe5c):   # 19 words; state_adrp is word 4 (ADRP x16, state) or MOV x16, x1 in unit tests
    at = lambda k: 4 * k
    return (
        0xd3609c08,                       # ubfx x8,x0,#32,#8      the original
        0xa9be47f0,                       # stp x16,x17,[sp,#-32]!
        0xd53b4210,                       # mrs x16,nzcv
        0xf9000bf0,                       # str x16,[sp,#16]
        state_adrp,                       # x16 = state page
        0xb9401211,                       # ldr w17,[x16,#0x10]    the host scale's bits
        _cbz_w(at(6), at(16), 17),        # cbz w17,done           unset
        0x53177e31,                       # lsr w17,w17,#23        sign + exponent (< 0x7f iff positive finite < 1.0)
        0x7101fe3f,                       # cmp w17,#0x7f
        _bcond(at(9), at(16), 0x2),       # b.hs done              1.0 or more, negative or NaN: the game's own
        0xb9429210,                       # ldr w16,[x16,#0x290]   last scaled value stored to [x<reg>,#<field>]
        0xb9400011 | ((field // 4) << 10) | (reg << 5),   # ldr w17,[x<reg>,#<field>]  current view scale
        0x6b11021f,                       # cmp w16,w17
        _bcond(at(13), at(16), 0x0),      # b.eq done              already applied and intact
        0x7100051f,                       # cmp w8,#1
        0x1a9f0108,                       # csel w8,w8,wzr,eq      keep status 1; any other status -> 0 (recompute sizes)
        0xf9400bf0,                       # done: ldr x16,[sp,#16]
        0xd51b4210,                       # msr nzcv,x16
        0xa8c247f0)                       # ldp x16,x17,[sp],#32


def render_scale_store_body(state_adrp, reg=20, field=0xe5c):   # 16 words; state_adrp is word 2 (ADRP x16, state) or MOV x16, x1 in unit tests
    at = lambda k: 4 * k
    return (
        0xadbf7ffe,                       # stp q30,q31,[sp,#-32]!
        0xa9bf47f0,                       # stp x16,x17,[sp,#-16]!
        state_adrp,                       # x16 = state page
        0xd53b4211,                       # mrs x17,nzcv
        0xbd40121e,                       # ldr s30,[x16,#0x10]    the host scale
        0x1e2023c8,                       # fcmp s30,#0.0
        _bcond(at(6), at(12), 0xd),       # b.le original          unset, negative or NaN
        0x1e2e101f,                       # fmov s31,#1.0
        0x1e3f23c0,                       # fcmp s30,s31
        _bcond(at(9), at(12), 0xa),       # b.ge original          1.0 or more
        0x1e3e0800,                       # fmul s0,s0,s30         the game's scale x the host's
        0xbd029200,                       # str s0,[x16,#0x290]    applied value (checked by the status stub)
        0xbd000000 | ((field // 4) << 10) | (reg << 5),   # original: str s0,[x<reg>,#<field>]
        0xd51b4211,                       # msr nzcv,x17
        0xa8c147f0,                       # ldp x16,x17,[sp],#16
        0xacc17ffe)                       # ldp q30,q31,[sp],#32


def render_scale(ctx):
    here, emit = ctx.here, ctx.emit
    fn = ctx.others.get('render scale')
    if fn is None: return   # not found in this build: the game's own sizes
    found = getattr(ctx, 'found', None) or {}
    status_off, store_off, reg, field = found.get('render_scale', (0xce4, 0xd48, 20, 0xe5c))
    status, store = fn + status_off, fn + store_off
    store_word = 0xbd000000 | ((field // 4) << 10) | (reg << 5)
    ctx.site(status, '089c60d3')   # ubfx x8,x0,#32,#8: the update's status byte
    s = here()
    for w in render_scale_status_body(ADRP(16, s + 4 * 4, ctx.state), reg, field): emit(w)
    emit(B(here(), status + 4))
    ctx.put(status, [B(status, s)], 'dynamic-resolution status: a host render scale not yet stored asks for new 3D sizes (state +0x10)')
    ctx.site(store, struct.pack('<I', store_word).hex())   # str s0,[x<reg>,#<field>]
    s = here()
    for w in render_scale_store_body(ADRP(16, s + 4 * 2, ctx.state), reg, field): emit(w)
    emit(B(here(), store + 4))
    ctx.put(store, [B(store, s)], 'final 3D view scale x the host render scale below 1.0 (1.0 = the game\'s own)')
    ctx.render_scale = 1


# ---------- Structural locators (survive updates that move code, spill registers or change callees) ----------
_s0_regs = {'s0', 'd0', 'q0', 'v0', 'b0', 'h0'}
_screen_shape_tables = (screen_shape_functions, screen_shape_functions_113)


def _find_word(img, te, word):
    pat = struct.pack('<I', word)
    out, pos = [], 0
    while True:
        i = img.find(pat, pos, te)
        if i < 0: return out
        if i % 4 == 0: out.append(i)
        pos = i + 4


def _enclosing_fn(starts, functions, addr):
    i = bisect.bisect_right(starts, addr) - 1
    if i < 0: return None
    s = starts[i]
    return s if addr < functions[s] else None


def _reg_dead_after(fn, start_off, regs, *, kill_on_bl=True):
    """True when no intra-function path from start_off reads any register in regs before overwriting it, calling bl (if caller-saved), or returning."""
    ops = fn._decoded()
    n = len(ops)
    seen, stack = set(), [start_off // 4]
    while stack:
        i = stack.pop()
        if i in seen or not 0 <= i < n: continue
        seen.add(i)
        op = ops[i]
        try: rd, wr = op.regs_access()
        except Exception as e: raise MatchError(f'cannot read registers at {op.address:#x}: {e}') from e
        if {op.reg_name(r) for r in rd} & regs: return False
        if {op.reg_name(r) for r in wr} & regs: continue
        mn = op.mnemonic
        if mn in ('ret', 'retaa', 'retab') or (kill_on_bl and mn == 'bl'): continue
        if mn in ('br', 'blr'): return False
        br = _relative(fn.words[i])
        if br:
            tgt = (op.address + br[1] - fn.start) // 4
            if mn == 'b':
                if not 0 <= tgt < n: return False
                stack.append(tgt)
            else:
                if 0 <= tgt < n: stack.append(tgt)
                stack.append(i + 1)
        else:
            stack.append(i + 1)
    return True


def _s0_dead_after(fn, start_off):
    """True when no intra-function path from start_off reads s0/d0/q0/v0 before overwriting it, calling bl, or returning."""
    return _reg_dead_after(fn, start_off, _s0_regs)


def _callers_of(module, target):
    """{fn_start: [bl_offset_in_fn, ...]} for every verified unwind function that directly calls target."""
    words = module.text
    out = {}
    for start, end in module.functions.items():
        for i in range(start // 4, end // 4):
            w = words[i]
            if w & 0xfc000000 != 0x94000000: continue
            if 4 * i + _signed(w & 0x3ffffff, 26) * 4 == target:
                out.setdefault(start, []).append(4 * i - start)
    return out


def _locate_frame_ratio(module, starts):
    """Locate the game's frame-ratio division (fcsel s1,s1,s2,eq; fdiv s8,s1,s0) and check constants and free registers."""
    hits = []
    for addr in _find_word(module.image, module.text_end, 0x1e201828):   # fdiv s8, s1, s0
        start = _enclosing_fn(starts, module.functions, addr)
        if start is None: continue
        fn = Function(module, start, [])
        idx = (addr - start) // 4
        if idx < 8: continue
        words = fn.words
        if 0x1e220c21 not in words[max(0, idx - 4):idx]: continue   # fcsel s1, s1, s2, eq
        win = words[max(0, idx - 24):idx]
        if 0x1e27d002 not in win or 0x5e21d800 not in win: continue   # fmov s2, #30.0; scvtf s0, s0
        # 60.0f loaded into s1 via mov wR, #0x42700000; fmov s1, wR
        has_60 = any(
            (w & 0xffffffe0) == 0x52a84e00
            and any(u == (0x1e270001 | ((w & 31) << 5)) for u in win[k + 1:k + 5])
            for k, w in enumerate(win)
        )
        if not has_60: continue
        # ldr s0, [xB, #0x2c8] and ldrb wF, [xB, #0x24f]; tst wF, #1 on the same base register xB
        bases = {(w >> 5) & 31 for w in win if (w & 0xfffffc1f) == 0xbd42c800}
        has_flag = any(
            (w & 0xfffffc00) == 0x39493c00 and ((w >> 5) & 31) in bases
            and any(u == (0x7200001f | ((w & 31) << 5)) for u in win[k + 1:])
            for k, w in enumerate(win)
        )
        if not has_flag: continue
        if fn.uses({'x16', 'x17'}):
            raise MatchError(f'frame ratio at {start:#x} uses x16/x17')
        if not _s0_dead_after(fn, (idx + 1) * 4):
            raise MatchError(f'frame ratio at {start:#x}+{idx * 4:#x} reads s0 after fdiv')
        hits.append((start, idx * 4))
    if len(hits) != 1:
        raise MatchError(f'{len(hits)} frame-ratio functions match (need exactly one)')
    return hits[0]


def _locate_drs(module):
    """Locate the dynamic-resolution leaf level function and its unique twice-calling update function."""
    hits = []
    for start, end in module.functions.items():
        if end - start < 0x100 or end - start > 0x600: continue
        if struct.unpack_from('<I', module.image, start)[0] != 0xbd407c01: continue   # ldr s1, [x0, #0x7c]
        fn = Function(module, start, [])
        ws = fn.words
        if any((w & 0xfc000000) == 0x94000000 for w in ws) or 0xd65f03c0 not in ws: continue   # must be a leaf returning via ret
        if not (any((w & 0xffffffe0) == 0xbd401000 for w in ws)      # ldr s?, [x0, #0x10] (threshold)
                and any((w & 0xffffffe0) == 0xb941a000 for w in ws)  # ldr w?, [x0, #0x1a0] (level count)
                and any((w & 0xffffffe0) == 0xbd40a800 for w in ws)):
            continue
        callers = _callers_of(module, start)
        if len(callers) != 1: continue
        (du_start, call_offs), = callers.items()
        if len(call_offs) != 2: continue
        du = Function(module, du_start, [])
        du_ws = du.words
        # Controller this saved from x0 into a callee-saved register xR (mov xR, x0)
        this_regs = [w & 31 for w in du_ws[:24] if (w & 0xffffffe0) == 0xaa0003e0 and 19 <= (w & 31) <= 28]
        ok = any(
            any((w & 0xffffffe0) == (0xbd000800 | (r << 5)) for w in du_ws)       # str s?, [xR, #0x8] (load)
            and any((w & 0xffffffe0) == (0xbd001000 | (r << 5)) for w in du_ws)   # str s?, [xR, #0x10] (threshold)
            and any((w & 0xffffffe0) == (0xb9417400 | (r << 5)) for w in du_ws)   # ldr w?, [xR, #0x174] (level)
            and any((w & 0xffffffe0) == (0xb9017400 | (r << 5)) for w in du_ws)   # str w?, [xR, #0x174]
            for r in this_regs
        )
        if ok: hits.append((start, du_start))
    if len(hits) != 1:
        raise MatchError(f'{len(hits)} dynamic-resolution pairs match (need exactly one)')
    return hits[0]


def _locate_render_scale(module, du_start):
    """Locate the view-size update calling drs_update, its status ubfx and its final scale store [xR, #field]."""
    callers = _callers_of(module, du_start)
    if len(callers) != 1:
        raise MatchError(f'{len(callers)} callers of dynamic-resolution update {du_start:#x} (need exactly one)')
    (rs_start, call_offs), = callers.items()
    if len(call_offs) != 1:
        raise MatchError(f'render-scale function {rs_start:#x} calls dynamic-resolution update {len(call_offs)} times (need 1)')
    fn = Function(module, rs_start, [])
    ws = fn.words
    status_idx = call_offs[0] // 4 + 1
    if status_idx >= len(ws) or ws[status_idx] != 0xd3609c08:   # ubfx x8, x0, #32, #8
        raise MatchError(f'render-scale function {rs_start:#x} lacks ubfx x8,x0,#32,#8 after update call')
    hi = min(len(ws), status_idx + 0x28)
    win = ws[status_idx + 1:hi]
    if 0x1e2c1000 not in win or 0x1e2d1001 not in win or 0x1e270000 not in win:   # 0.5f, 0.75f, fmov s0, w0
        raise MatchError(f'render-scale function {rs_start:#x} lacks expected scale constants after status')
    stores = []
    for i in range(status_idx + 5, hi):
        w0, w1, w2, w3, w4 = ws[i - 4], ws[i - 3], ws[i - 2], ws[i - 1], ws[i]
        if w1 != 0x1e200820 or w3 != 0x1e211800: continue               # fmul s0, s1, s0; fdiv s0, s0, s1
        if (w0 & 0xffc0001f) != 0xbd400001 or (w2 & 0xffc0001f) != 0xbd400001: continue   # ldr s1, [xR, #a/#b]
        reg = (w0 >> 5) & 31
        if not 19 <= reg <= 28 or ((w2 >> 5) & 31) != reg: continue
        if (w4 & 0xffc003ff) != (0xbd000000 | (reg << 5)): continue     # str s0, [xR, #field]
        field = ((w4 >> 10) & 0xfff) * 4
        if field < 0x4000: stores.append((i * 4, reg, field))
    if len(stores) != 1:
        raise MatchError(f'render-scale function {rs_start:#x} has {len(stores)} scale stores (need 1)')
    store_off, reg, field = stores[0]
    status_off, store_idx = status_idx * 4, store_off // 4
    for i, w in enumerate(ws):
        if status_idx <= i < store_idx:
            continue
        br = _relative(w)
        if br and status_off < i * 4 + br[1] <= store_off:
            raise MatchError(f'render-scale function {rs_start:#x} enters status..store window at +{i * 4 + br[1]:#x}')
    base_regs = {f'x{reg}', f'w{reg}'}
    for op in fn._decoded()[status_idx + 1:store_idx]:
        try:
            _, wr = op.regs_access()
        except Exception as e:
            raise MatchError(f'cannot read registers at {op.address:#x}: {e}') from e
        if {op.reg_name(r) for r in wr} & base_regs:
            raise MatchError(f'render-scale function {rs_start:#x}+{op.address - rs_start:#x} overwrites x{reg}')
    if not _s0_dead_after(fn, store_off + 4):
        raise MatchError(f'render-scale function {rs_start:#x}+{store_off:#x} reads s0 after scale store')
    return rs_start, (status_off, store_off, reg, field)


def _locate_screen_shape(module):
    """Match a verified screen-shape fingerprint set as a whole, or return None so core patches still apply."""
    for table in _screen_shape_tables:
        try:
            return {label: module.locate(fn['size'], fn['fingerprints']) for label, fn in table.items()}
        except MatchError:
            continue
    return None


def locate_ocarina(module):
    starts = sorted(module.functions)
    fr_start, fr_off = _locate_frame_ratio(module, starts)
    dl_start, du_start = _locate_drs(module)
    rs_start, rs_info = _locate_render_scale(module, du_start)
    ss_map = _locate_screen_shape(module)
    found = {'frame_off': fr_off, 'render_scale': rs_info, 'screen_shape': ss_map}
    others = {'dynamic resolution': dl_start, 'dynamic resolution update': du_start, 'render scale': rs_start}
    return fr_start, found, others


_reviewed_ss = {label: 0x5000000 + i * 0x10000 for i, label in enumerate(screen_shape_functions)}
MATCH_FRAME_STEP = {'main': [
    {'name': 'frame ratio from the host\'s step',
     'anchor': 'frame-ratio division, DRS call chain and optional screen-shape tables',
     'locate': locate_ocarina,
     'others': ('dynamic resolution', 'dynamic resolution update', 'render scale'),
     'stub': frame_step,
     'reviewed': [
         {'frame_off': 0xe4,  'render_scale': (0xce4, 0xd48, 20, 0xe5c), 'screen_shape': _reviewed_ss},   # 1.1.1 (v131072)
         {'frame_off': 0x108, 'render_scale': (0xcdc, 0xd40, 20, 0xe5c), 'screen_shape': _reviewed_ss},   # 1.1.3 (v0)
         {'frame_off': 0x108, 'render_scale': (0xcd4, 0xd38, 20, 0xe54), 'screen_shape': None},           # 1.0.0 base
     ]},
]}

# The movie player's pictures per frame. Once a frame the player's update (main+0x3b5ca60 on v131072) adds the frame's time (the time object's +0x18, the frame ratio / 60 s, times
# 60) to a count at +0x8, takes its whole pictures (the movie's rate at the player's +0x324; the title's and the opening's are 60 fps) and advances that many (main+0x3b61ea0 pops them from its
# queue and shows the last), but never more than the player's +0x20 (csel at main+0x3b5cb2c), and the count keeps what was left. The constructor (main+0x3b5cec0) sets +0x20 to
# 1, or to 2 when its last argument is 2 or more (cmp w27, #2; cinc w8, w28, ge at +0x1c4, w28 = 1), and the queue's size at +0x50 to twice that; the game's one caller passes 1
# (main+0x3b5c55c). So a frame of two vsyncs shows one picture where the movie had two, the picture falls behind for good (the count only grows), and the movie's sound, a stream of
# the sound engine on real time, runs ahead and ends before the picture: at a 30 fps frame step a movie played at exactly 0.500 of its speed (58.00 s of movie in 115.95 s) with
# the count at 1,350 pictures after 45 s. The console holds one vsync a frame in its movies, so the limit never shows there; here the frame step hands the game steps of 2 and 3.
# The cut gives the constructor's own value for 2 (+0x20 = 2, +0x50 = 4), so a frame of two vsyncs shows every second picture and a movie that fell behind catches up at two
# pictures a frame: at the 30 fps frame step 1.000 (95.00 s in 94.97 s).
movie_pictures = 'movie pictures a frame: up to 2, the constructor\'s value for an argument of 2 or more, whatever its caller passes (1)'
# The update's cap, 3. The constructor's limit also sizes the decoder's pipeline: the picture pool is twice it (video-frame-count, registered from a four-slot array at the player's
# +0x168, which the teardown frees slot by slot) and the inputs in flight are as many as it (their buffers two slots at +0x188 and +0x190: main+0x3b5ff30 takes slot 0 for an id of
# 2 or more). So 3 cannot be the limit: with the game's pool of 6 the registration wrote over the two input buffers (the game stopped at the movie's start with a copy to a null
# pointer in sdk), and with the pool kept at 4 the third input reused slot 0 while in flight (a VideoToolbox decode error after 150 pictures of the title movie). The frame step's
# largest hold is 3 vsyncs, and with a cap of 2 each such frame left the picture one behind for as long as the step stayed at 2. The update reads the limit only for its cap
# (ldr w9, [x0, #0x20] at +0xc0, before the csel); the cut puts 3 there and leaves the limit, the pool and the inputs at the constructor's 2. The advance pops up to that many from
# its own queue and stops when the queue is empty, so a frame takes a third picture only when the decoder has one.
movie_cap = 'movie update cap: 3 pictures a frame, the frame step\'s largest hold, in place of the limit (2), which also sizes the decoder pipeline'
# The movie's frame, which its event follows. The event that plays a movie (its update main+0x3b3e9a0 on v131072) reads the movie's frame (its vtable's +0x78, main+0x3b3ec10: the
# movie object's int at +0x2f8) and moves its timeline up to it when the timeline is behind (main+0x122d520), then measures the movie's sound stream against it (main+0x3b3ea50).
# The opening's timeline carries its subtitles, the narrator's voice lines (EventFlowMsg/Dm_Kokiri_0000, played with them), its rumble and the title logo
# (EventOpenOpeningTitle). The movie's draw (main+0x3b5c710, and main+0x3b5c870 for its first draw) adds 1 to that frame each frame a picture is on screen (ldr, add #1,
# str at +0xb4 and +0x98), so the frame counts frames drawn, not pictures shown: the same while the player takes one picture a frame, half of them when it takes two. With the
# cut above, a frame of two vsyncs showed the picture in real time but the subtitles and voice at half speed, and the logo, due after the movie's end, never showed. The cut
# sets the frame to the pictures the player has taken (the player's +0xc: its update adds what it advances each frame; reset when a movie starts, as +0x2f8 is), so the
# timeline follows the picture whatever the frame takes. The player is the object at +0x10, already read by both draws (main+0x3b5ce80 on it) just before.
movie_frame = 'movie frame: the pictures the player has taken (its +0xc), not 1 more for each frame drawn'


_flag_writers = frozenset((
    'cmp', 'cmn', 'tst', 'fcmp', 'fcmpe', 'ccmp', 'ccmn', 'msr',
    'adds', 'subs', 'ands', 'bics', 'adcs', 'sbcs', 'bl', 'blr',
))


def _find_unique_cstr(img, te, text):
    needle = text + b'\0'
    hits, pos = [], te
    while True:
        i = img.find(needle, pos)
        if i < 0: break
        if i == te or img[i - 1] == 0: hits.append(i)
        pos = i + 1
    if len(hits) != 1:
        raise MatchError(f'expected 1 {text.decode("ascii")!r} string, found {len(hits)}')
    return hits[0]


def _str_ref_fns(module, starts, target_va):
    ws = module.text
    page, lo = target_va & ~0xfff, target_va & 0xfff
    fns = set()
    for i, w in enumerate(ws):
        pc = i * 4
        if (w & 0x9f000000) == 0x10000000:   # adr xD, target_va
            imm = _signed(((w >> 5) & 0x7ffff) << 2 | ((w >> 29) & 3), 21)
            if pc + imm == target_va and (fn := _enclosing_fn(starts, module.functions, pc)) is not None:
                fns.add(fn)
        elif (w & 0x9f000000) == 0x90000000:   # adrp xD, page; ... add x*, xD, #lo
            imm = _signed(((w >> 5) & 0x7ffff) << 2 | ((w >> 29) & 3), 21)
            if (pc & ~0xfff) + (imm << 12) == page:
                rd = w & 31
                for j in range(i + 1, min(i + 9, len(ws))):
                    u = ws[j]
                    if (u & 0xfffffc00) == (0x91000000 | (lo << 10)) and ((u >> 5) & 31) == rd:
                        if (fn := _enclosing_fn(starts, module.functions, pc)) is not None:
                            fns.add(fn)
                        break
                    if _relative(u) or u in (0xd65f03c0, 0xd65f0bff, 0xd65f0fff):
                        break
    return fns


def _locate_movie_pictures(module):
    """Locate the movie player constructor's 1-vs-2 picture-limit cinc structurally."""
    starts = sorted(module.functions)
    mm = _find_unique_cstr(module.image, module.text_end, b'MultimediaHeap')
    mt = _find_unique_cstr(module.image, module.text_end, b'MovieOperateThread')
    cands = sorted(_str_ref_fns(module, starts, mm) & _str_ref_fns(module, starts, mt))
    if len(cands) != 1:
        raise MatchError(f'expected 1 movie player constructor referencing MultimediaHeap/MovieOperateThread, found {len(cands)}')
    s = cands[0]
    fn = Function(module, s, [])
    ws, ops, targets = fn.words, fn._decoded(), fn.branch_targets()
    hits = []
    for i, w in enumerate(ws):
        if (w & 0xffe0fc00) != 0x1a80b400: continue   # cinc wD, wOne, ge
        r_d, r_n, r_m = w & 31, (w >> 5) & 31, (w >> 16) & 31
        if r_n != r_m or r_d == 31 or r_n == 31: continue
        # Preceding straight-line cmp wArg, #2 with no intervening branch, target, flag write, or wOne clobber.
        cmp_i = None
        for j in range(i - 1, max(-1, i - 14), -1):
            if s + (j + 1) * 4 in targets: break
            u = ws[j]
            if (u & 0xfffffc1f) == 0x7100081f:   # cmp wArg, #2
                cmp_i = j; break
            op = ops[j]
            if _relative(u) or op.mnemonic in _flag_writers or op.mnemonic in ('br', 'ret', 'retaa', 'retab'):
                break
            _, wr = op.regs_access()
            if {f'w{r_n}', f'x{r_n}', 'nzcv'} & {op.reg_name(r) for r in wr}:
                break
        if cmp_i is None: continue
        if not any(ws[k] in (0x52800020 | r_n, 0x320003e0 | r_n) for k in range(cmp_i)):
            continue
        # Follow straight-line: str wD, [xSelf, #0x20]; lsl wD2, wD, #1; stp wD2, w16, [xSelf, #0x50] (with w16 == #0x10).
        str_i = lsl_i = stp_i = None
        r_self = r_d2 = r_16 = None
        bad = False
        for j in range(i + 1, min(len(ws), i + 12)):
            if s + j * 4 in targets: break
            u = ws[j]
            if str_i is None and (u & 0xfffffc1f) == (0xb9002000 | r_d):
                rs = (u >> 5) & 31
                if 19 <= rs <= 28 and rs != r_d:
                    str_i, r_self = j, rs
                    continue
            elif str_i is not None and lsl_i is None and (u & 0xffffffe0) == (0x531f7800 | (r_d << 5)):
                cand_d2 = u & 31
                if cand_d2 != r_self:
                    lsl_i, r_d2 = j, cand_d2
                    continue
            elif lsl_i is not None and (u & 0xffff83ff) == (0x290a0000 | (r_self << 5) | r_d2):
                cand_16 = (u >> 10) & 31
                if cand_16 != r_self:
                    stp_i, r_16 = j, cand_16
                    break
            op = ops[j]
            if _relative(u) or op.mnemonic in ('bl', 'br', 'blr', 'ret', 'retaa', 'retab'):
                bad = True; break
            _, wr = op.regs_access()
            wset = {op.reg_name(r) for r in wr}
            if str_i is None and ({f'w{r_d}', f'x{r_d}'} & wset):
                bad = True; break
            if str_i is not None and ({f'w{r_self}', f'x{r_self}'} & wset):
                bad = True; break
            if str_i is not None and lsl_i is None and ({f'w{r_d}', f'x{r_d}'} & wset):
                bad = True; break
            if lsl_i is not None and ({f'w{r_d2}', f'x{r_d2}'} & wset):
                bad = True; break
        if bad or stp_i is None: continue
        mov16 = [k for k in range(max(0, cmp_i - 8), stp_i) if ws[k] in (0x52800200 | r_16, 0x321c03e0 | r_16)]
        if not mov16: continue
        if any({f'w{r_16}', f'x{r_16}'} & {ops[k].reg_name(r) for r in ops[k].regs_access()[1]} for k in range(mov16[-1] + 1, stp_i)):
            continue
        hits.append((i * 4, w, r_d))
    if len(hits) != 1:
        raise MatchError(f'expected 1 movie player limit cinc in {s:#x}, found {len(hits)}')
    off, old_w, r_d = hits[0]
    old_hex = struct.pack('<I', old_w).hex()
    new_hex = struct.pack('<I', 0x52800040 | r_d).hex()   # mov w<r_d>, #2
    why = f'{movie_pictures} (cinc w{r_d}, w{(old_w >> 5) & 31}, ge → mov w{r_d}, #2)'
    return s, [(off, old_hex, new_hex, why)]


def _locate_movie_cap(module):
    """Locate the movie player update's +0x20 cap load before its min(pictures, cap) clamp structurally."""
    starts = sorted(module.functions)
    ws = module.text
    hits = []
    for k, w in enumerate(ws):
        if (w & 0xfffffc00) != 0xb9402000: continue   # ldr wCap, [xPlayer, #0x20]
        r_cap, r_pl = w & 31, (w >> 5) & 31
        if r_cap == 31 or r_pl == 31 or r_cap == r_pl: continue
        if k < 4 or k + 12 >= len(ws): continue
        w_csinc, w_cmp, w_csel = ws[k + 1], ws[k + 2], ws[k + 3]
        if (w_csinc & 0xfffffc00) != 0x1a9f1400: continue   # csinc wPics, wPics, wzr, ne
        r_pics = w_csinc & 31
        if ((w_csinc >> 5) & 31) != r_pics or r_pics == r_cap: continue
        if w_cmp != (0x6b00001f | (r_cap << 16) | (r_pics << 5)): continue   # cmp wPics, wCap
        if (w_csel & 0xffffffe0) != (0x1a80b000 | (r_cap << 16) | (r_pics << 5)): continue   # csel wAdv, wPics, wCap, lt
        r_adv = w_csel & 31
        w_m3, w_m2, w_m1 = ws[k - 3], ws[k - 2], ws[k - 1]
        if (w_m3 & 0xfffffc00) != 0xb9400c00: continue   # ldr wTmp, [xSelf, #0xc]
        r_tmp, r_self = w_m3 & 31, (w_m3 >> 5) & 31
        if not (19 <= r_self <= 28): continue
        if (w_m2 & 0xffe0fc00) != 0x2a000000: continue   # orr wOrr, wPics, wTmp
        r_orr = w_m2 & 31
        if {(w_m2 >> 5) & 31, (w_m2 >> 16) & 31} != {r_pics, r_tmp}: continue
        if w_m1 != (0x7100001f | (r_orr << 5)): continue   # cmp wOrr, #0
        s = _enclosing_fn(starts, module.functions, k * 4)
        if s is None or (k + 4) * 4 > module.functions[s]: continue
        fn = Function(module, s, [])
        fws, targets = fn.words, fn.branch_targets()
        rel_k = k - s // 4
        if any(s + (rel_k + d) * 4 in targets for d in (0, 1, 2, 3)):
            continue
        # Verify movie fps load ([xPlayer, #0x324]), 60.0f constant, accumulator store ([xSelf, #8]),
        # post-clamp bl + taken counter increment ([xSelf, #0xc] += wAdv), and wCap dead after csel.
        has_fps = any((u & 0xffffffe0) == (0xbd432400 | (r_pl << 5)) for u in fws)
        has_60 = any((u & 0xffffffe0) == 0x52a84e00 for u in fws)
        has_acc = any((u & 0xffffffe0) == (0xbd000800 | (r_self << 5)) for u in fws)
        has_inc = any(
            (fws[j] & 0xffffffe0) == (0xb9400c00 | (r_self << 5))
            and j + 2 < len(fws)
            and fws[j + 1] == (0x0b000000 | (r_adv << 16) | ((fws[j] & 31) << 5) | (fws[j] & 31))
            and fws[j + 2] == (0xb9000c00 | (r_self << 5) | (fws[j] & 31))
            and any((fws[b] & 0xfc000000) == 0x94000000 for b in range(rel_k + 4, j))
            for j in range(rel_k + 5, min(len(fws) - 2, rel_k + 20))
        )
        if not (has_fps and has_60 and has_acc and has_inc): continue
        if not _reg_dead_after(fn, (rel_k + 4) * 4, {f'w{r_cap}', f'x{r_cap}'}, kill_on_bl=r_cap < 19):
            continue
        hits.append((s, rel_k * 4, w, r_cap, r_pl))
    if len(hits) != 1:
        raise MatchError(f'expected 1 movie player update cap site, found {len(hits)}')
    s, off, old_w, r_cap, r_pl = hits[0]
    old_hex = struct.pack('<I', old_w).hex()
    new_hex = struct.pack('<I', 0x52800060 | r_cap).hex()   # mov w<r_cap>, #3
    why = f'{movie_cap} (ldr w{r_cap}, [x{r_pl}, #0x20] → mov w{r_cap}, #3)'
    return s, [(off, old_hex, new_hex, why)]


def _locate_movie_frame(module):
    """Locate both movie draw functions' +0x2f8 frame increments (immune to callee-hash drift across updates)."""
    starts = sorted(module.functions)
    ws = module.text
    hits = []
    for add_addr in _find_word(module.image, module.text_end, 0x11000508):   # add w8, w8, #1
        k = add_addr // 4
        if k < 6 or k + 1 >= len(ws): continue
        ldr_w, str_w = ws[k - 1], ws[k + 1]
        if (ldr_w & 0xfffffc1f) != 0xb942f808: continue   # ldr w8, [xR, #0x2f8]
        reg = (ldr_w >> 5) & 31
        if not 19 <= reg <= 28 or str_w != (0xb902f808 | (reg << 5)): continue   # str w8, [xR, #0x2f8]
        # Directly preceded by: ldr x0, [xR, #0x10]; bl <helper>; tbz w0, #0, ...; mov w8, #1; strb w8, [xR, #0x29]
        if (ws[k - 6] != (0xf9400800 | (reg << 5))
                or (ws[k - 5] & 0xfc000000) != 0x94000000
                or (ws[k - 4] & 0xfff8001f) != 0x36000000
                or ws[k - 3] != 0x52800028
                or ws[k - 2] != (0x3900a408 | (reg << 5))):
            continue
        start = _enclosing_fn(starts, module.functions, add_addr)
        if start is None or add_addr - start < 24 or add_addr + 8 > module.functions[start]: continue
        idx = (add_addr - start) // 4
        helper = add_addr - 20 + _signed(ws[k - 5] & 0x3ffffff, 26) * 4
        old_hex = struct.pack('<II', ldr_w, 0x11000508).hex()
        new_hex = struct.pack('<II', 0xf9400808 | (reg << 5), 0xb9400d08).hex()   # ldr x8, [xR, #0x10]; ldr w8, [x8, #0xc]
        why = f'{movie_frame} (ldr w8, [x{reg}, #0x2f8]; add w8, w8, #1 → ldr x8, [x{reg}, #0x10]; ldr w8, [x8, #0xc])'
        hits.append((start, helper, ((idx - 1) * 4, old_hex, new_hex, why)))
    if len(hits) != 2 or hits[0][1] != hits[1][1] or hits[0][0] == hits[1][0]:
        raise MatchError(f'{len(hits)} movie draw frame-increment sites match (need 2 distinct draws sharing their player query)')
    return [(s, [cut]) for s, _, cut in sorted(hits)]


MATCH_CUTS = {'main': [
    {'name': movie_pictures, 'locate': _locate_movie_pictures},
    {'name': movie_cap, 'locate': _locate_movie_cap},
    {'name': movie_frame, 'locate': _locate_movie_frame},
]}

BINDING = [
    {'what': 'movie pictures a frame: up to 2', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the game's own movie player constructor, located structurally via its MultimediaHeap/MovieOperateThread string references and +0x20/+0x50 limit-and-queue setup so updates that reorder code, reallocate registers, or change callees still match; Breath of the Wild's and Tears of the Kingdom's movies go through subsdk0's movie::Decoder, not a player in main",
     'checked': 'v131072 (1.1.1) main: structural locator matches main+0x3b5cec0 +0x1c4 byte-identically to the former fingerprint and matches 0/40 other Switch 1/2 mains on the drive (2026-12-16); 1.0.0 (main+0x3aff870) and 1.1.3 (main+0x3b3e800) had the same constructor body and limit cut; the opening movie timed at a 30 fps frame step without and with the cut (2026-11-12, 1.1.3 2026-12-12)'},
    {'what': 'movie update cap: 3 pictures a frame', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the game's own movie player update, located structurally via its +0x324 fps division, +0x20 cap load, min(pictures, cap) clamp, and +0xc advance increment with post-csel register-liveness verification so updates still match; it goes with the player's two-picture cut and has no wider binding",
     'checked': 'v131072 (1.1.1) main: structural locator matches main+0x3b5ca60 +0xc0 byte-identically to the former fingerprint and matches 0/40 other Switch 1/2 mains on the drive (2026-12-16); 1.0.0 (main+0x3aff410) and 1.1.3 (main+0x3b3e3a0) had the same update body and cap cut; the opening with frames forced to three vsyncs at cap 2, limit 3 with pool 4 (decode error) and cap 3 (2026-11-16, 1.1.3 2026-12-12)'},
    {'what': 'movie frame: the pictures the player has taken', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the game's own movie draw functions, located structurally by their shared player-query call and +0x2f8 increment so updates that change callees or layout still match; it is the counter the same game's player keeps, so it goes with the player's two-picture cut and has no wider binding",
     'checked': '1.0.0 and v131072 mains: structural locator matches both draws uniquely (1.0.0 main+0x3aff0c0/+0x3aff220, 1.1.1 main+0x3b5c710/+0x3b5c870, byte-identical on 1.1.1); 1.1.3 draws verified in PR #4018 (main+0x3b3e050/+0x3b3e1b0, same normalized body and cuts); structural match on 1.1.3 pending retest'},
    {'what': 'frame ratio from the host\'s step', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the game's own frame-ratio division, located structurally by its 30/60 fcsel+fdiv pattern with x16/x17 and forward s0-liveness checks so updates that reorder code or globals still match",
     'checked': '1.0.0 and v131072 mains: structural locator matches uniquely (1.0.0 main+0x6b5900 +0x108, 1.1.1 main+0x6e6be0 +0xe4, byte-identical on 1.1.1); 1.1.3 main+0x6a3f30 +0x108 verified in PR #4018 (2026-12-12), structural match on 1.1.3 pending retest; stub in ticks of 1/120 s run natively in test_frame_ratio_stub.py'},
    {'what': 'dynamic resolution: full size, or a climb on the load measured at each level', 'now': 'game', 'goal': 'game', 'purpose': 'rendering',
     'why': "the game's own dynamic-resolution leaf level function and its unique twice-calling update, located structurally with controller-field (+0x8, +0x10, +0x174, +0x1a0) checks so updates still match; switchable (DM_DYNAMIC_RESOLUTION)",
     'checked': '1.0.0 and v131072 mains: structural locator matches uniquely (1.0.0 main+0x7e8920/0x7e7de0, 1.1.1 main+0x8065e0/0x805aa0, byte-identical on 1.1.1); 1.1.3 main+0x7e27c0/0x7e1c80 verified in PR #4018, structural match on 1.1.3 pending retest; 30 fps threshold scaling checked in test_ocarina_drs.py and in play on M2 Air (PR #1954)'},
    {'what': 'render scale: the 3D views at a fraction of the game\'s own size (DM_RENDER_SCALE)', 'now': 'game', 'goal': 'game', 'purpose': 'rendering',
     'why': "the game's own view-size update (unique caller of the dynamic-resolution update), located structurally with its status ubfx, final scale store register/offset and forward s0-liveness verified so site shifts and field-offset changes survive updates",
     'checked': '1.0.0 and v131072 mains: structural locator matches uniquely (1.0.0 main+0x317be20 +0xcd4/+0xd38 [x20,#0xe54], 1.1.1 main+0x31d3200 +0xce4/+0xd48 [x20,#0xe5c], byte-identical on 1.1.1); 1.1.3 main+0x31a72a0 +0xcdc/+0xd40 [x20,#0xe5c] verified in PR #4018, structural match on 1.1.3 pending retest; stubs executed on ARM64 in test_ocarina_drs.py'},
    {'what': 'screen shape: taller render targets, cameras, Layout2 panes and a 16:9 movie viewport (DM_SCREEN_ASPECT)', 'now': 'game', 'goal': 'game', 'purpose': 'rendering',
     'why': "the game's own display setup, camera, pane and movie code; installed together as an optional verified fingerprint set inside the anchored frame-step rule so an unmatched update still keeps frame step, dynamic resolution and render scale. Indexed pane edits verify the authored name, class and dimensions they use",
     'checked': 'v131072 and 1.1.3 mains: all 18 functions verified per fingerprint set with free-register scans and UIL archive parity (1.1.1 2026-11-23, 1.1.3 PR #4018 2026-12-12); executed on ARM64 in test_ocarina_screen_shape.py; physical iPad/iPhone retest pending'},
]
