# The Legend of Zelda: Breath of the Wild (01007EF00011E000).
# Its one timing rule matches the native interval controller and every game-time consumer it corrects.
import struct
from loader_census import adrp, got_values
from nso_asm import ADDI, ADRP, B, BEQ, BL, CBNZW, LDRX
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
    'initialize': (0xdc, '7f4e08fbbb946da81229af4cfb4737228120ef44ab3011796c553a0aafbb58a6'),
    'ramp': (0x110, '2cec7e40f1ec1444cdb50926af386341afe6fa9e9c2e702245a078d4167bee3a'),
    'allocate': (0x84, '4a0ee04c1fa34b2625ac1b276d78c2dfe44219baed807144b5b6836d8246b45e'),
    'reset': (0x94, '3ee6839d03ad187f5b0f3015d1a6b6031287f67d77b546edf2885b51c5aaa5e1'),
    'target': (0x88, '22591f1b2066873aa1eef2fbe2acb56ce66f808e98f7d90e2b58d847e10b4539'),
    'integer': (0x64, '644e073820a5a53fbc2bc325206f32d2a4e00f00fad3641979e12533af86c9d9'),
    'scaled': (0x5c, '4477e50d5d29ddbc0a6279075466211e52ee6e58e5a6089f52ea5e840ba95f96'),
    'actor_delta': (0x5c, '09e2b9342b5169a4f1d27127e4cbdfcc1488ee96442ca6a0b47750dcc11ae45f'),
    'fade': (0x135c, '6cedf2bbf4804469f15d6b00c8f893318994c6b6adca10a14235bef81769e7e9'),
    'layout': (0xcc, '62a6c49974cdee5c04baa31e14e9dd125624337c53e5af463d11eb012c768afe'),
    'sound': (0x7c, '4f87f420968fe6becd5f43bf2a09cecaed46bed550bf850c827a90d8349c4550'),
    'solver': (0x110, '219f03483492db8577d437e2fda72d1f8d02249cf962b660b32e21b29352f0a9'),
    'arrow': (0x160, '884d28f28c86a94ef9bc3bfeb2efa0f1a789aa25c9f0a7bdea304cf074290669'),
    'platform': (0x354, '41a3fc2e00e7f7ec9da3108f614a6eb97ea4a2b21697c7f85bfe52b9696bfc5a'),
    'angle': (0x50, '1b057fb92a7806118294ce62cb1ff66964066c76e4be1c650f9fd97514edb152'),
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
    """Tie the engine's virtual setter/getter to the two VFR updates and its base interval."""
    setter = _clock_owner(module, 'setter')
    scene = _clock_owner(module, 'scene')
    delegate = _clock_owner(module, 'delegate')
    initialize = _clock_owner(module, 'initialize')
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
    incoming = {update: [], initialize: []}
    for i, word in enumerate(memoryview(module.image)[:module.text_end // 4 * 4].cast('I')):
        if word & 0x7c000000 == 0x14000000:
            target = (i + _signed(word & 0x3ffffff, 26)) * 4
            if target in incoming: incoming[target].append(i * 4)
    if set(incoming[update]) != {scene + 0x50, delegate + 0xc4} or update in relocated.values():
        raise MatchError('BotW: unexpected callers of the VFR update')
    vfr = _clock_address(module, scene + 0x2c, scene + 0x30, 0x91000000, 1)
    slot_vfr = _clock_address(module, delegate + 0x40, delegate + 0x48, 0xf9400000, 8)
    mod0, = struct.unpack_from('<I', module.image, 4)
    bss_lo, bss_hi = struct.unpack_from('<ii', module.image, mod0 + 8)
    if (vfr & 7 or not mod0 + bss_lo <= vfr <= mod0 + bss_hi - 8 or relocated.get(slot_vfr) != vfr):
        raise MatchError('BotW: the two VFR updates do not load the same global instance')
    # The independent multiplier phases need base interval 2 and seven entries.
    # Check the one initializer call without binding the entire startup routine.
    if len(incoming[initialize]) != 1 or initialize in relocated.values():
        raise MatchError('BotW: expected one VFR initializer call')
    init_call, = incoming[initialize]
    start = init_call - 16
    if start < 12: raise MatchError('BotW: VFR arguments precede the module')
    base, ramps, instance, heap = struct.unpack_from('<4I', module.image, start)
    if (base != 0x52800041 or ramps != 0x528000e2
            or instance != 0xf9400100 or heap != 0xaa1703e3 or _clock_branch(module, init_call) != initialize):
        raise MatchError('BotW: VFR initializer does not receive base interval 2 and seven multipliers')
    init_slot = _clock_address(module, start - 12, start - 4, 0xf9400000, 8)
    if relocated.get(init_slot) != vfr: raise MatchError('BotW: initializer belongs to a different VFR instance')
    return dict(vfr=vfr, setter=setter, vtable=slot - 0x130, initialize=initialize, relocated=relocated, delegate=delegate)


def find_clock(fn):
    from ue_region import plt_stubs
    module, update = fn.module, fn.start
    contract = _vfr_interval_contract(module, update)
    controller = match_interval_controller(module, contract)
    vfr, relocated = contract['vfr'], contract['relocated']
    ramp = _clock_owner(module, 'ramp', _clock_branch(module, update + 0xe8))
    _clock_owner(module, 'allocate', _clock_branch(module, contract['initialize'] + 0x48))
    reset = _clock_owner(module, 'reset')
    _clock_owner(module, 'target')
    if _clock_branch(module, reset + 0x54) != _clock_branch(module, update + 0x108):
        raise MatchError('BotW: ramp reset does not update the same VFR state')
    peers = {label: _clock_owner(module, label) for label in (
        'fade', 'layout', 'sound', 'solver', 'arrow', 'platform', 'menu',
        'world_st', 'world_mt', 'body_free', 'body_constr')}
    integer = _clock_owner(module, 'integer', _clock_branch(module, ramp + 0x58))
    fade, layout, sound, menu = (peers[label] for label in ('fade', 'layout', 'sound', 'menu'))
    if not (_clock_branch(module, fade + 0x22c) == _clock_branch(module, layout + 0x88) == integer):
        raise MatchError('BotW: fade and layout do not read the same interval as the ramps')
    delegate = contract['delegate']
    scaled = _clock_owner(module, 'scaled', _clock_branch(module, sound + 0x34))
    if _clock_branch(module, delegate + 0xe4) != scaled or _clock_branch(module, delegate + 0x104) != peers['solver']:
        raise MatchError('BotW: sound and the solver do not receive the same scaled VFR time')
    physics_slot = _clock_address(module, delegate + 0xc8, delegate + 0xcc, 0xf9400000, 8)
    platform = peers['platform']
    if relocated.get(physics_slot) != _clock_address(module, platform + 0x4c, platform + 0x50, 0x91000000, 1):
        raise MatchError('BotW: the platform time scale belongs to a different physics system')
    # Arrow acceleration is a field of this actor. Both functions that advance
    # its velocity read their per-core delta from this same VFR object.
    advance = _clock_branch(module, peers['arrow'] + 0x38)
    average = _clock_branch(module, peers['arrow'] + 0x58)
    actor_delta = _clock_owner(module, 'actor_delta', _clock_branch(module, advance + 0x24))
    if _clock_branch(module, average + 0x30) != actor_delta:
        raise MatchError('BotW: arrow velocity uses different time sources')
    thread_keys = {relocated.get(_clock_address(module, getter + 0xc, getter + 0x14, 0xf9400000, 8))
                   for getter in (integer, scaled, actor_delta)}
    if len(thread_keys) != 1 or None in thread_keys: raise MatchError('BotW: VFR getters select different thread clocks')
    if not (vfr == _clock_address(module, ramp + 0x50, ramp + 0x54, 0xf9400000, 8)
            == _clock_address(module, layout + 0x7c, layout + 0x80, 0x91000000, 1)
            == _clock_address(module, sound + 0x10, sound + 0x14, 0x91000000, 1)
            == relocated.get(_clock_address(module, fade + 0x220, fade + 0x224, 0xf9400000, 8))
            == relocated.get(_clock_address(module, advance + 0x10, advance + 0x1c, 0xf9400000, 8))
            == _clock_address(module, average + 0x14, average + 0x18, 0x91000000, 1)):
        raise MatchError('BotW: a ramp, UI, sound or arrow reader uses a different VFR instance')
    # The fingerprint masks relocated literals. Check what both ramp branches,
    # the fade and the held-button counter actually read before publishing timing.
    constants = (
        (_clock_address(module, ramp + 0x6c, ramp + 0x74, 0xbd400000, 4), 0.01),
        (_clock_address(module, ramp + 0xac, ramp + 0xb0, 0xbd400000, 4), 0.01),
        (_clock_address(module, fade + 0x238, fade + 0x244, 0xbd400000, 4), 0.2),
        (relocated.get(_clock_address(module, menu + 0x88, menu + 0x90, 0xf9400000, 8), 0), 1.0))
    for at, value in constants:
        if at < module.text_end or module.image[at:at + 4] != struct.pack('<f', value):
            raise MatchError(f'BotW: relocated clock literal at {at:#x} is not {value}')
    angle = _clock_owner(module, 'angle', _clock_branch(module, peers['platform'] + 0x264))
    atan2 = plt_stubs(module.image, module.text_end, 'atan2f')
    if len(atan2) != 1: raise MatchError('BotW: expected one atan2f import for the moving-platform angle')
    powf = plt_stubs(module.image, module.text_end, 'powf')
    if len(powf) != 1: raise MatchError('BotW: expected one powf import for Havok deactivation scaling')
    powf_plt = powf.pop()
    if _clock_branch(module, peers['solver'] + 0x9c) != powf_plt:
        raise MatchError('BotW: Havok solver does not call the resolved powf import')
    if (struct.unpack_from('<I', module.image, peers['body_free'] + 0xb8c + 0xc0)[0] != 0xf85883ad
            or struct.unpack_from('<I', module.image, peers['body_constr'] + 0x74c + 0xc0)[0] != 0xf9401fed):
        raise MatchError('BotW: Havok body integration solver-info load changed')
    return ({'vfr': vfr - fn.start, 'atan2': atan2.pop() - fn.start, 'powf': powf_plt - fn.start},
            dict(peers, setter=contract['setter'], ramp=ramp, angle=angle, **controller))


# The setter is called once per frame. The two VFR updates can land on opposite sides
# of a host present, so neither may take a second sample from the host.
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
        clear = here(); emit(0xb9030e1f); emit(0xb9030a1f); emit(B(here(), original))   # clear the latch and pending sample
        return original, clear

    site = owners['setter']
    original, clear = entry(site)
    deliver = here(); if_zero(17, clear)
    for w in (0x2a1103e1, 0xf9401a11, 0x8b214231, 0xf9001a11):   # w1 = step; count the whole units at +0x30
        emit(w)
    emit(0xb9030e09); emit(0xb9030a09)   # latch the float bits at +0x30c and mark that sample unconsumed at +0x308
    emit(B(here(), original))
    legacy = here(); emit(0x2a1f03e9); emit(0xb9402211); emit(B(here(), deliver))   # zero ratio; the step at +0x20
    start = here(); emit(ADRP(16, here(), state)); emit(0xb9400211)   # target
    if_zero(17, clear)
    emit(ADRP(17, here(), vfr)); emit(LDRX(17, 17, (vfr & 0xfff) // 8))
    if_zero(17, clear, wide=True)
    emit(0x3940a631); emit(CBNZW(17, here(), clear))    # the game fixes its interval
    emit(0xb9400611); emit(CBNZW(17, here(), legacy))   # movie already started
    emit(0xf9418209); if_zero(9, legacy, wide=True)      # the aligned ratio/ticks pair is one host publication
    emit(0xd360fd31); emit(B(here(), deliver))           # high word = conserved whole ticks; low word = measured ratio
    ctx.put(site, [B(site, start)], 'setWaitVsyncInterval: latch one clock sample per frame and deliver the whole-vsync interval')

    site = ctx.base
    original, clear = entry(site)
    fixed = here(); emit(0xb9402c11); emit(0xb9002611); emit(B(here(), clear))   # publish VFR +0x2c for the host
    start = here(); emit(ADRP(16, here(), state)); emit(0xb9400211)
    if_zero(17, clear)
    emit(0x3940a411); emit(CBNZW(17, here(), fixed))   # override can start before the next setter call
    emit(0xb900261f)                                   # no game-fixed interval
    emit(0xb9400611); emit(CBNZW(17, here(), clear))   # discard a stale sample on movie entry
    emit(0xb9430211); if_zero(17, clear)               # host returned to whole-vsync timing
    emit(B(here(), original))
    ctx.put(site, [B(site, start)], 'VFR::updateInterval: publish its own fixed step and retire the latched ratio on override or movie entry')

    # The VFR recomputes +0x30 only when its integer interval changes, compares it to
    # the previous frame's +0x3c, and updates +0x3c. Inject the ratio before the
    # comparison so the existing per-core getters and time multipliers all see it.
    # The loop reloads x9 before its next read.
    ratio_site = ctx.base + 0xb4
    words(ratio_site, 0x1e202020, 0x3900a268, 0x54000040, 0xbd003e61)
    compare = here(); emit(0x1e202020); emit(B(here(), ratio_site + 4))   # original fcmp s1,s0
    start = here(); emit(ADRP(16, here(), state)); emit(0xb9430e09)    # ldr w9,[x16,#0x30c]
    if_zero(9, compare)
    emit(0x1e270121)   # fmov s1,w9
    # Count this sample when it actually reaches the VFR. An override may discard
    # it between setter and update, and either of two updates may consume it first.
    emit(ADDI(17, 16, 0x308))
    for w in (0x885f7e29, 0x880a7e3f, 0x35ffffca):   # ldxr w9,[x17]; stxr w10,wzr,[x17]; retry on contention
        emit(w)
    if_zero(9, compare)
    for w in (0x1e22c030, 0x1e67d011, 0x1e711a10,    # fcvt d16,s1; fmov d17,#30; ratio / 30
              0xfd400e11, 0x1e712a10, 0xfd000e10):   # add the consumed seconds to +0x18
        emit(w)
    emit(B(here(), compare))
    ctx.put(ratio_site, [B(ratio_site, start)], 'VFR::calc: the latched frame duration in 1/30 s ticks')

    # Each site has a caller-saved x16 available (the call sites and surrounding
    # instructions are covered by their owner fingerprints). CBZ preserves NZCV.
    def with_ratio(site, original_word, instructions, why):
        words(site, original_word)
        start = here(); emit(original_word); emit(ADRP(16, here(), state)); emit(0xb9430e10)   # w16 = latched float bits
        if_zero(16, here() + (len(instructions) + 1) * 4)
        for w in instructions: emit(w)
        emit(B(here(), site + 4))
        ctx.put(site, [B(site, start)], why)

    # At interval 1 the game alternately updates and skips each active time
    # multiplier according to its counter (+0xc). A variable host interval needs
    # a per-multiplier fraction of a 30 Hz tick. VFR initializes seven 16-byte
    # entries. Their counters start at zero and are reset on each target change.
    # Keep seven separate Q24 remainders (+1 so zero means inactive) on our page
    # and leave the full native counter and its common increment in the game.
    # At one console frame or longer the native path already scales by elapsed s8.
    ramp = owners['ramp'] + 0x5c   # cmp w0,#1, just after the integer VFR getter
    words(ramp, 0x7100041f, 0x54000241, 0xb9400e68, 0x370001a8)
    words(ramp + 0x40, 0x11000508, 0xb9000e68)
    original = here(); emit(0x7100041f); emit(B(here(), ramp + 4))     # cmp w0,#1
    clear = here(); emit(0xb900015f); emit(B(here(), original))         # str wzr,[x10]
    slow = here(); emit(B(here(), ramp + 0x4c))
    start = here(); emit(ADRP(9, here(), vfr)); emit(LDRX(9, 9, (vfr & 0xfff) // 8)); if_zero(9, original, wide=True)
    emit(LDRX(9, 9, 0x80 // 8)); emit(0xcb090269)                       # byte offset of this entry = x19 - array
    emit(0xf101c13f); emit(BEQ(here(), original) | 2)                    # cmp x9,#7*16; b.hs original
    emit(0xf2400d3f); emit(BEQ(here(), original) | 1)                    # only whole entries
    emit(ADRP(16, here(), state)); emit(ADDI(10, 16, 0x320)); emit(0x8b49094a)   # x10 = private phase at index*4
    emit(0xb9430e10); if_zero(16, clear)
    for w in (0x1e270210, 0x1e2e1011, 0x1e312200): emit(w)            # fcmp ratio,1.0
    emit(BEQ(here(), slow) | 2)
    for w in (0xb9400e68, 0x1e19a211, 0xb9400149,                      # native counter; ratio in Q24; private phase
              0x34000088, 0x34000069, 0x51000529, 0x14000004,          # re-seed on native reset or no phase, else decode
              0x7200011f, 0x52a01009, 0x1a9f0129,                     # even starts half a tick ahead, odd at zero
              0x0b090231, 0x12005e29, 0x11000529, 0xb9000149,          # add duration, encode and store the remainder
              0x37c00051): emit(w)                                    # bit 24 set: one native step is due
    emit(B(here(), ramp + 0x40)); emit(B(here(), ramp + 0x10))    # skip / apply a native 30 Hz update
    ctx.put(ramp, [B(ramp, start)], 'VFR time multipliers: advance each active ramp at its native 30 Hz')

    # Both original readers compute max(interval,1) * 0.5. Use the same fractional
    # time as the VFR, before the fade's 0.2 multiplier and the UI layout store.
    for site, why in ((owners['fade'] + 0x240, 'screen fade'), (owners['layout'] + 0xa4, 'layout animation')):
        with_ratio(site, 0x1e210800, (0x1e270200,), why + ': take the VFR frame duration')   # fmov s0,w16

    # The sound timer floors a scaled delta at half a console frame during slow
    # motion. Its minimum per update must scale with the frame too. s0 (delta)
    # and the original compare/select are intact. s2 is dead through the next BL.
    sound = owners['sound'] + 0x38
    words(sound, 0x1e2c1001, 0x1e212000, 0x1e204c28)
    with_ratio(sound, 0x1e2c1001, (0x1e270202, 0x1e220821),   # fmov s2,w16; fmul s1,s1,s2
               'sound frame: floor the scaled delta at half of this frame in console ticks')

    # Use the original elapsed-time argument for simulation. Only the subdivision
    # count needs its tested 60 fps minimum (three), to keep ragdolls stable.
    # The ratio is separately stored in the physics system at +0x6c: change only
    # the intermediate round(6 * ratio) at the solver, not the engine's saved ratio.
    with_ratio(owners['solver'] + 0x48, 0x1e220822, (0x1e211010, 0x1e304842),   # fmov s16,#3.0; fmax s2,s2,s16
               'Havok solver: keep three substeps at high frame rates and preserve the true frame duration')

    # Arrow fall adds a console-frame acceleration to the direction each update.
    # s3 is dead after the preceding add. The body still receives metres/second.
    with_ratio(owners['arrow'] + 0xcc, 0xbd410a81, (0x1e270203, 0x1e230821),   # fmov s3,w16; fmul s1,s1,s3
               'falling arrows: scale the vertical acceleration by the console frames elapsed')

    # Quaternion calculation adapted from Enzo Ferronha's b87be2a6. The MIT notice is listed in dm/third_party/README.md.
    # A keyframed body turns by 2*acos(abs(w)). Below a milliradian a unit
    # quaternion's w rounds to 1.0f, and the floor of Vah Medoh stops turning until
    # the omitted movement accumulates. Use the vector part as well as w at this
    # call site. The normal entry and the game's atan2f both obey its existing ABI.
    site, angle = owners['platform'] + 0x264, owners['angle']
    words(site, BL(site, angle))
    fallback = here(); emit(B(here(), angle))
    start = here(); emit(ADRP(16, here(), state)); emit(0xb9430e10); if_zero(16, fallback)
    for w in (0x3dc00000, 0x6e20dc01, 0x7e30d822, 0x5e140423, 0x1e232842,   # |xyz|²
              0x5e1c0401, 0x1e20c021, 0x1e21c040, 0xa9bf7bfd, 0x910003fd):             # |w|; |xyz|; save LR
        emit(w)
    emit(BL(here(), ctx.base + ctx.found['atan2']))   # atan2f(|xyz|,|w|)
    for w in (0xa8c17bfd, 0x1e202800, 0xd65f03c0): emit(w)   # restore LR; return twice the angle
    ctx.put(site, [BL(site, start)], 'keyframed-body rotation: use the vector part to retain small angles between frames')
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
    # rendered frame calibrated for 30 fps. At 60 fps (whole-vsync or variable step),
    # deactivation counters (hkpWorld +0x3ef, hkpMotion +0xd) halve the sleep window
    # (0.8 s -> 0.4 s), while hkSolveConstraints applies per-step slow-body damping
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
    ctx.capabilities.add('FRAME_STEP_VARIABLE')


MATCH_FRAME_STEP = {'main': [
    {'name': 'VFR frame step', 'size': _clock_functions['update'][0], 'fingerprints': [_clock_functions['update'][1]],
     'others': ('interval_floor', 'interval_gpu', 'setter', 'ramp', 'fade', 'layout', 'sound', 'solver', 'arrow',
                'platform', 'angle', 'menu', 'world_st', 'world_mt', 'body_free', 'body_constr'),
     'find': find_clock, 'stub': clock_step, 'reviewed': [{'vfr': 0x9764c0, 'atan2': 0x82b40, 'powf': 0x82b70}]},   # 1.9.0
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
    {'what': 'native interval controller, whole-vsync and fractional frame step', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': 'the native interval floor, ksys::VFR, its UI, audio and physics consumers, and Havok deactivation pacing belong to this game\'s 60 fps frame step (no other supported 30->60 fps title on the drive shares Havok 2014\'s hkpWorld). The host supplies elapsed time through the shared state page',
     'checked': '1.9.0 matches all 22 timing edits, including with a different build ID. The 1.0.0 setter clamps at two vsyncs and its multiplier records have a different layout'},
    {'what': 'render scale', 'now': 'build', 'goal': 'game', 'purpose': 'rendering',
     'why': "these stubs hook the game's dynamic-resolution apply block",
     'checked': '2 render-scale sites in the 1.9.0 executable',
     'kept': 'the render-scale sites have only been verified at their 1.9.0 addresses'},
]
