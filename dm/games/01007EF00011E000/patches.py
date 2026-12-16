# The Legend of Zelda: Breath of the Wild (01007EF00011E000).
# Its one timing rule matches the native interval controller and every game-time consumer it corrects.
import struct
from loader_census import adrp, got_values
from nso_asm import ADRP, B, BL, CBNZW, LDRX
from nso_match import MatchError, _signed


def match_interval_controller(module, contract):
    """Check the native controller also used with the host clock off or the VFR override set."""
    owners = {}
    for name, rule in _interval_functions.items():
        try: owners[name] = module.locate_rule(rule)
        except MatchError as e: raise MatchError(f'BotW {name}: {e}') from e
    floor, gpu = owners['interval_floor'], owners['interval_gpu']
    relocated, vtable = contract['relocated'], contract['vtable']
    if (relocated.get(vtable + 0xe0), relocated.get(vtable + 0xe8)) != (floor, gpu):
        raise MatchError('BotW: the VFR framework does not run these interval and GPU timing functions')

    # The loop converts the measured tick span to vsyncs and rounds its fractional
    # part at 0.9. The function fingerprints mask these two data addresses.
    threshold = _clock_address(module, floor + 0x64, floor + 0x68, 0xbd400000, 4)
    if threshold < module.text_end or module.image[threshold:threshold + 4] != struct.pack('<f', 0.9):
        raise MatchError('BotW: the interval rounding threshold changed')
    frequency = _clock_address(module, floor + 0x34, floor + 0x3c, 0xf9400000, 8)
    # The complete initializer calls nn::os::GetSystemTickFrequency and stores x0.
    writer = module.locate(0x1c, ['2cd5acaddd312e126cd5a7f1052c25c724449d7e4f54398f5219b65debab8c49'])
    if relocated.get(frequency) != _clock_address(module, writer + 0xc, writer + 0x10, 0xf9000000, 8):
        raise MatchError('BotW: the interval controller does not read the system tick frequency')
    return owners


def apply_interval_controller(ctx):
    for owner, rule in _interval_functions.items():
        for offset, original, replacement, why in rule['cuts']:
            site = ctx.others[owner] + offset
            ctx.site(site, original)
            ctx.put(site, [replacement], why.format(skip=site + 0x18, take=site + 0xc))


# The framework lowers its own floor to one vsync and passes the interval to
# both presentation and ksys::VFR (game time = current interval / base 2).
# The GPU path records the CPU span before the fence, then takes the maximum
# with the difference of two GPU timestamps. Both replacement branches land
# inside this same function, past the debug flag check.
_interval_functions = {
    'interval_floor': {'size': 0x1cc, 'fingerprints': ['0695ffc1af68746dc367a22e4bd6f29843f1a253348bb2f35e27eaf87be30de2'],
     'cuts': [
         (0x100, '6041201e', 0x1e204140, 'lower bound of the candidate interval: fmov s0,s11 (2.0) → fmov s0,s10 (1.0)'),
         (0x104, '7f0b0071', 0x7100077f, 'lower bound of the candidate interval: cmp w27,#2 → cmp w27,#1'),
         (0x050, '78008052', 0x52800058, 'step-down target recorded when stepping up, max(candidate, w24) − 1: mov w24,#3 → mov w24,#2'),
         (0x13c, '1f0d0071', 0x7100091f, 'step-down target recorded when stepping up: cmp w8,#3 → cmp w8,#2'),
         (0x188, '3f0d0071', 0x7100093f, 'stepping down stops at < 3 → at < 2: cmp w9,#3 → cmp w9,#2'),
     ]},
    'interval_gpu': {'size': 0x1e0, 'fingerprints': ['ee1fe889adad1c8d3daa35bd74a3ee5c3e3a4c87069e450b892aeeb69f5e917c'],
     'cuts': [
         (0x144, 'c00000b4', 0x14000003, 'interval controller always takes the GPU time path (CPU span timing): cbz x0,#{skip:#x} → b #{take:#x}'),
         (0x19c, 'c00000b4', 0x14000003, 'interval controller always takes the GPU time path (takes max(CPU span, GPU time)): cbz x0,#{skip:#x} → b #{take:#x}'),
     ]},
}

# Fingerprints include local branches, field offsets, register use and direct
# callees. The cross-function checks below resolve the addresses that they mask.
_clock_functions = {
    'update': (0x148, '60882703e44d6e5b6e876f3f617571e0277a94fb3e37b40febd9656752b867df'),
    'setter': (0x30, 'ce295d1ba2a0a63c0e62197a464cb97fd87cd70c4f1d50b5324365c18c139b8a'),
    'scene': (0x240, '5d2f0cf2a7146d862f7c2c3c79e029c57da408cadc4f8b6beff6043d92e264fe'),
    'delegate': (0x178, '6e496f94aeacc2cdb9e6960554505fe2ba94a0facfd5ccab93a1d2f3f929a888'),
    'menu': (0x1a0, '0e7c1bc32036d76e6deaac5abc292746e1129cb5bee79aab94a796a9a6c525d4'),
    'world_st': (0x62c, '87a64860fd0baba7a1e3778152d563dc45b8ef8d9b88c030f58e4437d4db162d'),
    'world_mt': (0x53c, '2a94092d3e2c7f60a1fb35841bc4ab9a85a4eaf0b47dd0b64cfdc718320eb9de'),
    'body_free': (0xdf8, 'dacb8ec3c206f9fff24205c2f8df05c5a6c466f6ad25b684605178b6a056e5ab'),
    'body_constr': (0x9bc, '0b253ef1d54bbd99631b6e69987465396496b75993634540e469811c6c16bf30'),
}


def _clock_owner(module, label, target=None):
    size, digest = _clock_functions[label]
    if target is None:
        try: return module.locate(size, [digest])
        except MatchError as e: raise MatchError(f'BotW {label}: {e}') from e
    if module.functions.get(target) != target + size or module.fingerprint(target) != digest:
        raise MatchError(f'BotW {label}: unexpected callee at {target:#x}')
    return target


def _clock_branch(module, at, opcode=0x94000000):
    word, = struct.unpack_from('<I', module.image, at)
    if word & 0xfc000000 != opcode: raise MatchError(f'BotW: unexpected branch at {at:#x}')
    target = at + 4 * _signed(word & 0x3ffffff, 26)
    if not 0 <= target < module.text_end: raise MatchError(f'BotW: branch at {at:#x} leaves the text segment')
    return target


def _clock_address(module, at, low, low_opcode, scale):
    high, = struct.unpack_from('<I', module.image, at)
    word, = struct.unpack_from('<I', module.image, low)
    page = adrp(high, at)
    if page is None or word & 0xffc00000 != low_opcode or (word >> 5) & 31 != page[0]:
        raise MatchError(f'BotW: invalid global access at {at:#x}/{low:#x}')
    return page[1] + ((word >> 10) & 0xfff) * scale


def _vfr_interval_contract(module, update) -> dict:
    """Tie the engine's virtual setter/getter to the two VFR updates."""
    setter = _clock_owner(module, 'setter')
    scene = _clock_owner(module, 'scene')
    delegate = _clock_owner(module, 'delegate')
    try: relocated = got_values(module.image)
    except (KeyError, IndexError, ValueError, struct.error) as e:
        raise MatchError(f'BotW: cannot read the VFR relocations: {e}') from e
    slots = [s for s, target in relocated.items() if target == setter and s + 8 in relocated]
    if len(slots) != 1: raise MatchError('BotW: expected one framework setter/getter vtable pair')
    slot, = slots
    getter = relocated[slot + 8]
    if (getter not in module.functions or module.functions[getter] != getter + 8
            or struct.unpack_from('<I', module.image, getter)[0] != 0x9108a000):
        raise MatchError('BotW: interval getter uses a different controller')
    read = _clock_branch(module, getter + 4, 0x14000000)
    write = _clock_branch(module, setter + 0x18)
    if (module.image[read:read + 8] != struct.pack('<2I', 0xb9401c00, 0xd65f03c0)
            or module.image[write + 0x38:write + 0x40] != struct.pack('<2I', 0xb9001c08, 0xd65f03c0)):
        raise MatchError('BotW: interval setter and getter do not share the controller interval')
    # A new entry into the VFR could advance its clock without the framework
    # setter. Count direct calls and tail branches; also reject address-taken
    # entry points where the callers cannot be determined from these branches.
    incoming = []
    for i, word in enumerate(memoryview(module.image)[:module.text_end // 4 * 4].cast('I')):
        if word & 0x7c000000 == 0x14000000:
            if (i + _signed(word & 0x3ffffff, 26)) * 4 == update:
                incoming.append(i * 4)
    if set(incoming) != {scene + 0x50, delegate + 0xc4} or update in relocated.values():
        raise MatchError('BotW: unexpected callers of the VFR update')
    vfr = _clock_address(module, scene + 0x2c, scene + 0x30, 0x91000000, 1)
    slot_vfr = _clock_address(module, delegate + 0x40, delegate + 0x48, 0xf9400000, 8)
    mod0, = struct.unpack_from('<I', module.image, 4)
    bss_lo, bss_hi = struct.unpack_from('<ii', module.image, mod0 + 8)
    if (vfr & 7 or not mod0 + bss_lo <= vfr <= mod0 + bss_hi - 8 or relocated.get(slot_vfr) != vfr):
        raise MatchError('BotW: the two VFR updates do not load the same global instance')
    return dict(vfr=vfr, setter=setter, vtable=slot - 0x130, relocated=relocated)


def find_clock(fn):
    from ue_region import plt_stubs
    module, update = fn.module, fn.start
    contract = _vfr_interval_contract(module, update)
    controller = match_interval_controller(module, contract)
    vfr, relocated = contract['vfr'], contract['relocated']
    peers = {label: _clock_owner(module, label) for label in (
        'menu', 'world_st', 'world_mt', 'body_free', 'body_constr')}
    menu = peers['menu']
    # The fingerprint masks relocated literals. Check that the held-button counter reads 1.0f.
    menu_one = relocated.get(_clock_address(module, menu + 0x88, menu + 0x90, 0xf9400000, 8), 0)
    if menu_one < module.text_end or module.image[menu_one:menu_one + 4] != struct.pack('<f', 1.0):
        raise MatchError(f'BotW: relocated clock literal at {menu_one:#x} is not 1.0')
    powf = plt_stubs(module.image, module.text_end, 'powf')
    if len(powf) != 1: raise MatchError('BotW: expected one powf import for Havok deactivation scaling')
    powf_plt = powf.pop()
    if (struct.unpack_from('<I', module.image, peers['body_free'] + 0xb8c + 0xc0)[0] != 0xf85883ad
            or struct.unpack_from('<I', module.image, peers['body_constr'] + 0x74c + 0xc0)[0] != 0xf9401fed):
        raise MatchError('BotW: Havok body integration solver-info load changed')
    return ({'vfr': vfr - fn.start, 'powf': powf_plt - fn.start},
            dict(peers, setter=contract['setter'], **controller))


# The setter is called once per frame; deliver the host's whole-vsync interval
# unless the game's VFR override is active.
def clock_step(ctx):
    # Opening the native interval floor also needs the clock and menu to keep
    # normal speed. The finder verifies all owners before the first write.
    apply_interval_controller(ctx)
    here, emit, state = ctx.here, ctx.emit, ctx.state
    owners = ctx.others
    vfr = ctx.base + ctx.found['vfr']
    def words(site, *values):
        ctx.site(site, struct.pack(f'<{len(values)}I', *values).hex())

    def if_zero(reg, to, wide=False):
        # CBNZW and CBZ have the same immediate encoding. sf selects the X register.
        emit((CBNZW(reg, here(), to) ^ (1 << 24)) | (int(wide) << 31))

    # Both displaced instructions push the same frame. Rejoin the original
    # function with its original arguments when no host step is available.
    def entry(site):
        words(site, 0xa9be7bfd)
        original = here(); emit(0xa9be7bfd); emit(B(here(), site + 4))
        return original

    site = owners['setter']
    original = entry(site)
    start = here(); emit(ADRP(16, here(), state)); emit(0xb9400211)   # target
    if_zero(17, original)
    emit(ADRP(17, here(), vfr)); emit(LDRX(17, 17, (vfr & 0xfff) // 8))
    if_zero(17, original, wide=True)
    emit(0x3940a631); emit(CBNZW(17, here(), original))   # the game fixes its interval
    emit(0xb9402211); if_zero(17, original)               # host step at +0x20
    for w in (0x2a1103e1, 0xf9401a11, 0x8b214231, 0xf9001a11):   # w1 = step; count the whole units at +0x30
        emit(w)
    emit(B(here(), original))
    ctx.put(site, [B(site, start)], 'setWaitVsyncInterval: deliver the host whole-vsync interval')

    site = ctx.base
    original = entry(site)
    fixed = here(); emit(0xb9402c11); emit(0xb9002611); emit(B(here(), original))   # publish VFR +0x2c for the host
    start = here(); emit(ADRP(16, here(), state)); emit(0xb9400211)
    if_zero(17, original)
    emit(0x3940a411); emit(CBNZW(17, here(), fixed))   # override can start before the next setter call
    emit(0xb900261f)                                   # no game-fixed interval
    emit(B(here(), original))
    ctx.put(site, [B(site, start)], 'VFR::updateInterval: publish its own fixed step for the host')

    # The held-button repeat tests fmod(count - delay, pulse) against its running
    # increment. Use the live VFR ratio, retaining the game's 1.0f when unavailable.
    site = owners['menu'] + 0x98
    words(site, 0xbd400108)
    start = here(); emit(0xbd400108)
    emit(ADRP(8, here(), vfr)); emit(LDRX(8, 8, (vfr & 0xfff) // 8))
    for w in (0xb40000a8,   # cbz x8,back (+5)
              0xbd403d00,   # ldr s0,[x8,#0x3c]      its ratio
              0x1e202008,   # fcmp s0,#0.0
              0x5400004d,   # b.le back (+2)
              0x1e204008):  # fmov s8,s0
        emit(w)
    emit(B(here(), site + 4))   # back
    ctx.put(site, [B(site, start)], 'held-button counts step by the VFR ratio (menu repeat in game time at any frame step)')

    # Havok island deactivation and slow-body velocity damping/zeroing run once per
    # rendered frame calibrated for 30 fps. At 60 fps, deactivation counters
    # (hkpWorld +0x3ef, hkpMotion +0xd) halve the sleep window (0.8 s -> 0.4 s),
    # while hkSolveConstraints applies per-step slow-body damping
    # (hkpWorld +0x314 + i*0x20 + 8) twice as often and zeros velocities below the
    # 30 fps cutoff (+0xc). Pace both counters to 30 Hz console steps via a per-world
    # table in the state page (+0x340, 8 x 128-byte slots) and scale each class by
    # powf(mult, r) and sleep * r from the live VFR ratio (<= 30 fps stays bit-exact).
    # Shared helper: input x8 = hkpWorld *; output w9 = tick (0 or 1); preserves all
    # other non-platform GPRs, q0..q31 and NZCV (x18 untouched per Darwin ABI).
    # Assembled and verified with clang -target arm64-apple-macos.
    havok_tick = here()
    for w in (
        0xd10b43ff, 0xa9007bfd, 0x910003fd, 0xa90107e0, 0xa9020fe2, 0xa90317e4, 0xa9041fe6, 0xa9052be8,
        0xa90633eb, 0xa9073bed, 0xa90843ef, 0xa9094ff1, 0xa90a57f4, 0xa90b5ff6, 0xd53b420a, 0xa90c2bf8,
        0xad0687e0, 0xad078fe2, 0xad0897e4, 0xad099fe6, 0xad0aa7e8, 0xad0bafea, 0xad0cb7ec, 0xad0dbfee,
        0xad0ec7f0, 0xad0fcff2, 0xad10d7f4, 0xad11dff6, 0xad12e7f8, 0xad13effa, 0xad14f7fc, 0xad15fffe,
        0xaa0803f4, 0xb4000ab4,
        'adrp_state',
        0x910d0273, 0x52800115, 0xc8dffe6a, 0xeb14015f, 0x540001c0, 0xb500012a, 0xc85ffe6a, 0xb500008a,
        0xc80bfe74, 0x35ffffab, 0x14000008, 0xd5033f5f, 0xeb14015f, 0x540000a0, 0x91020273, 0x710006b5,
        0x54fffe41, 0x14000042, 0x1e2e1008, 0x1e2e1009,
        'adrp_vfr', 'ldr_vfr',
        0xb40000ea, 0xbd403d40, 0x1e202008, 0x5400008d, 0x1e292000, 0x5400004c, 0x1e204008, 0xbd401660,
        0x1e282800, 0x5297ceea, 0x72a7efea, 0x1e270141, 0x1e212000, 0x1a9fb7f6, 0x34000096, 0x1e293800,
        0x2f00e402, 0x1e224800, 0xbd001660, 0x9100426a, 0x889ffd56, 0x910ac28b, 0xf940066c, 0xeb0b019f,
        0x54000060, 0x9100226a, 0xc89ffd4b, 0xbd401a6a, 0x52800015, 0x910c7297, 0x91008278, 0xf94002ea,
        0x1e202148, 0x54000080, 0xf9401b0b, 0xeb0b015f, 0x54000060, 0xf900030a, 0x14000003, 0x1e2a2100,
        0x540001a0, 0x2d402f00, 0x1e292100, 0x54000100, 0x1e28096b, 0x1e292000, 0x540000a0, 0x1e202008,
        0x5400006d, 0x1e204101,
        'bl_powf',
        0x2d002ee0, 0x2d062f00, 0x910082f7, 0x91002318, 0x110006b5, 0x71001abf, 0x54fffccb, 0xbd001a68,
        0x2a1603e9, 0x14000002, 0x52800029, 0xad55fffe, 0xad54f7fc, 0xad53effa, 0xad52e7f8, 0xad51dff6,
        0xad50d7f4, 0xad4fcff2, 0xad4ec7f0, 0xad4dbfee, 0xad4cb7ec, 0xad4bafea, 0xad4aa7e8, 0xad499fe6,
        0xad4897e4, 0xad478fe2, 0xad4687e0, 0xa94c2bf8, 0xd51b420a, 0xa94b5ff6, 0xa94a57f4, 0xa9494ff1,
        0xa94843ef, 0xa9473bed, 0xa94633eb, 0xa9452be8, 0xa9441fe6, 0xa94317e4, 0xa9420fe2, 0xa94107e0,
        0xa9407bfd, 0x910b43ff, 0xd65f03c0,
    ):
        if w == 'adrp_state': emit(ADRP(19, here(), state))
        elif w == 'adrp_vfr': emit(ADRP(10, here(), vfr))
        elif w == 'ldr_vfr': emit(LDRX(10, 10, (vfr & 0xfff) // 8))
        elif w == 'bl_powf': emit(BL(here(), ctx.base + ctx.found['powf']))
        else: emit(w)
    for owner, off, why in (
        ('world_st', 0x238, 'Havok ST world step: pace deactivation counter at 30 Hz and scale slow-body classes'),
        ('world_mt', 0x410, 'Havok MT world step: pace deactivation counter at 30 Hz and scale slow-body classes'),
    ):
        site = owners[owner] + off
        words(site, 0x394fbd0a)
        start = here()
        emit(0xa9bf7bf0)                  # stp x16, x30, [sp, #-16]!
        emit(BL(here(), havok_tick))      # w9 = tick (0 or 1)
        emit(0xa8c17bf0)                  # ldp x16, x30, [sp], #16
        emit(0x35000049)                  # cbnz w9, .+8
        emit(B(here(), site + 0x54))      # tick == 0 -> skip world deactivation counter
        emit(0x394fbd0a)                  # original ldrb w10, [x8, #0x3ef]
        emit(B(here(), site + 4))
        ctx.put(site, [B(site, start)], why)
    for owner, off, orig_ldrb, load_x8, why in (
        ('body_free', 0xb8c, 0x39403688, 0xf85883a8, 'Havok unconstrained body step: pace deactivation check to world 30 Hz tick'),
        ('body_constr', 0x74c, 0x39403748, 0xf9401fe8, 'Havok constrained body step: pace deactivation check to world 30 Hz tick'),
    ):
        site = owners[owner] + off
        words(site, orig_ldrb)
        start = here()
        for w in (
            load_x8,                      # ldur/ldr x8, [x29/sp, #...] (hkpSolverInfo *) before sp changes
            0xa9bf2fea,                   # stp x10, x11, [sp, #-16]!
            0xb40001e8,                   # cbz x8, run_check (+15 insns)
            'adrp_state',                 # adrp x9, state
            0x910d0129, 0x5280010b,       # add x9, x9, #0x340; mov w11, #8
            0xf940052a, 0xcb08014a, 0xb40000aa, 0x91020129, 0x5100056b, 0x35ffff6b, 0x14000005,
            0xb940112a, 0x3500006a, 0xa8c12fea, 'b_skip',
            0xa8c12fea, orig_ldrb, 'b_back',
        ):
            if w == 'adrp_state': emit(ADRP(9, here(), state))
            elif w == 'b_skip': emit(B(here(), site + 0x204))
            elif w == 'b_back': emit(B(here(), site + 4))
            else: emit(w)
        ctx.put(site, [B(site, start)], why)


MATCH_FRAME_STEP = {'main': [
    {'name': 'VFR frame step', 'size': _clock_functions['update'][0], 'fingerprints': [_clock_functions['update'][1]],
     'others': ('interval_floor', 'interval_gpu', 'setter', 'menu', 'world_st', 'world_mt', 'body_free', 'body_constr'),
     'find': find_clock, 'stub': clock_step, 'reviewed': [{'vfr': 0x9764c0, 'powf': 0x82b70}]},   # 1.9.0
]}


def render_step(ctx):
    if not ctx.state:
        return
    here, emit, fs_site, fs_put, FS_STATE_OFF = ctx.here, ctx.emit, ctx.site, ctx.put, ctx.state
    # Render scale (state +0x10, float written by the loader: DM_RENDER_SCALE, 1.0 by default; independent of the frame step). The dynamic-resolution method (main+0x12666e4) keeps a
    # scale in 0.8–1.0 rounded to 0.05 steps (+0x1218, main+0x1266818), or the game's forced 0.75 / 0.5 (+0x284 & 0x1800), in s8; from main+0x1266880 it applies s8: each view's
    # scale (+0x28a0 / +0x28a4 = s8 × base width (+0x1214: 1600 docked, 1280 handheld) / output width), from which the scene buffers are sized each frame (main+0x106340c), the
    # shader ratio uking_dynamic_resolution_ratio and the other readers (main+0xc3c3f4, an LOD check at main+0x14126b4). Setting s8 there keeps them all consistent (a multiply in the
    # size function, TOTK's way, would leave the ratio and those readers at the old scale). The apply block runs only when the dynamic path has just recomputed the scale (+0x280 bit 4,
    # set at main+0x1266830) or in a forced mode, else main+0x126686c skips it; with a factor it is taken every frame, as in the dynamic mode, so the factor holds with dynamic
    # resolution off too. Factors above 1.0 are refused by the loader: the per-frame texture pool's size is unknown. x8, s0, s1 and the flags are dead at both sites
    fs_site(0x1266880, '88ae40f9'); fs_site(0x126686c, struct.pack('<I', B(0x126686c, 0x1266950)).hex())
    apply = here(); emit(ADRP(8, here(), FS_STATE_OFF))
    for w in (0xbd401100,   # ldr s0,[x8,#0x10]      render scale
              0x1e202008,   # fcmp s0,#0.0
              0x540000ad,   # b.le orig (+5)         not set
              0x1e2e1001,   # fmov s1,#1.0
              0x1e212000,   # fcmp s0,s1
              0x54000040,   # b.eq orig (+2)         1.0: the game's own scale
              0x1e204008,   # fmov s8,s0             the host's scale
              0xf940ae88):  # orig: ldr x8,[x20,#0x158]
        emit(w)
    emit(B(here(), 0x1266884))
    fs_put(0x1266880, [B(0x1266880, apply)], '3D view scale = the host render scale (1.0 = the game\'s dynamic resolution)'); ctx.render_scale = 1
    start = here(); emit(ADRP(8, here(), FS_STATE_OFF))
    for w in (0xb9401108,   # ldr w8,[x8,#0x10]      render scale (float bits)
              0x34000088,   # cbz w8,skip (+4)       not set
              0x52091908,   # eor w8,w8,#0x3f800000
              0x34000048):  # cbz w8,skip (+2)       1.0
        emit(w)
    emit(B(here(), 0x1266880)); emit(B(here(), 0x1266950))   # apply the host's scale; skip: the original branch
    fs_put(0x126686c, [B(0x126686c, start)], 'scale apply block taken every frame when the host render scale is not 1.0')


STUBS = {'cd57b23fa4bbad65803d9788c01821ee': render_step}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': 'native interval controller and whole-vsync frame step', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': 'the native interval floor, ksys::VFR, menu repeat, and Havok deactivation pacing belong to this game\'s 60 fps frame step (no other supported 30->60 fps title on the drive shares Havok 2014\'s hkpWorld). The host supplies whole-vsync steps through the shared state page',
     'checked': '1.9.0 matches all 14 timing edits, including with a different build ID. The 1.0.0 setter clamps at two vsyncs'},
    {'what': 'render scale', 'now': 'build', 'goal': 'game', 'purpose': 'rendering',
     'why': "these stubs hook the game's dynamic-resolution apply block",
     'checked': '2 render-scale sites in the 1.9.0 executable',
     'kept': 'the render-scale sites have only been verified at their 1.9.0 addresses'},
]
