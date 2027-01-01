"""Shared Xenoblade Chronicles 2 / BF2 60 Hz camera and simulation timing patches."""

import bisect
import struct

import nso_asm
from loader_census import adrp, got_values, ldr64
from monolith_fps import locate_interval_setter, setter_current_got_offsets
from nso_match import MatchError, _signed


def _bf2_camera_step(ctx):
    """Keep the 30 Hz stick sensitivity at the native 60 Hz interval."""
    setter = ctx.others['Monolith interval setter']
    if setter is None:
        return
    f = ctx.found
    interval = ctx.address(setter + f['interval_adrp'], setter + f['interval_ldr'])  # GOT slot for the live interval
    assert interval % 8 == 0
    angular_step = ctx.base + f['step_delta']
    ctx.site(angular_step, f['orig'])  # fmul s9, s9, s0

    # The camera still uses a 1/30 s step after applying its stick curve and gain.
    # x9, s2 and the condition flags are dead here. x8 must keep its page.
    step = ctx.here()
    ctx.emit(0x1e200929)  # fmul s9, s9, s0
    ctx.emit(nso_asm.ADRP(9, ctx.here(), interval))
    ctx.emit(nso_asm.LDRX(9, 9, (interval & 0xfff) // 8))
    ctx.emit(0xb9400129)  # ldr w9, [x9]
    ctx.emit(0x7100053f)  # cmp w9, #1
    ctx.emit(nso_asm.BEQ(ctx.here(), ctx.here() + 16) | 1)  # b.ne to the return branch
    ctx.emit(0x1e2c1002)  # fmov s2, #0.5
    ctx.emit(0x1e220908)  # fmul s8, s8, s2
    ctx.emit(0x1e220929)  # fmul s9, s9, s2
    ctx.emit(nso_asm.B(ctx.here(), angular_step + 4))
    ctx.put(angular_step, [nso_asm.B(angular_step, step)], 'player camera: scale yaw and pitch for a one-vsync interval')
    ctx.fps_ready = True


def _locate_bf2_camera_step(module):
    """Locate BF2's player camera orbit routine and Monolith interval setter structurally."""
    img, text_end = module.image, module.text_end
    starts = sorted(module.functions)
    ends = [module.functions[s] for s in starts]
    words = memoryview(img)[:text_end // 4 * 4].cast('I')

    def fn_of(addr):
        i = bisect.bisect_right(starts, addr) - 1
        if i >= 0 and starts[i] <= addr < ends[i]:
            return starts[i], ends[i]
        return None

    hits = []
    pos = img.find(struct.pack('<2I', 0x528a5c09, 0xbc696900), 0, text_end)
    while pos >= 0:
        if pos % 4 == 0 and pos + 40 <= text_end:
            w = struct.unpack_from('<10I', img, pos)
            if (w[5] == 0x1e200929 and w[6] == 0xbd40ba60 and w[7] == 0x1e202900
                    and w[8] == 0xbd00be60 and w[9] == 0x1e212000 and (fn := fn_of(pos))):
                hits.append((fn[0], pos + 20))
        pos = img.find(struct.pack('<2I', 0x528a5c09, 0xbc696900), pos + 1, text_end)
    if len(hits) != 1:
        raise MatchError(f'expected 1 BF2 camera orbit step, found {len(hits)}')
    orbit_s, step_at = hits[0]

    callers = set()
    for i, w in enumerate(words):
        if (w & 0xfc000000) == 0x94000000:
            imm = w & 0x3ffffff
            if imm & (1 << 25):
                imm -= 1 << 26
            if (i * 4) + (imm << 2) == orbit_s and (cfn := fn_of(i * 4)):
                callers.add(cfn[0])
    if len(callers) != 1:
        raise MatchError(f'expected 1 direct caller of BF2 camera orbit, found {len(callers)}')

    setter_s = locate_interval_setter(module)
    itv_adrp, itv_ldr = setter_current_got_offsets(module, setter_s)
    return orbit_s, {
        'step_delta': step_at - orbit_s,
        'orig': '2909201e',
        'interval_adrp': itv_adrp,
        'interval_ldr': itv_ldr,
    }, {'Monolith interval setter': setter_s}


# The orbit routine has one direct caller in each reviewed build. The camera is BF2 game code,
# so the Xenoblade Chronicles 2 and standalone Torna profiles opt in to this rule.
bf2_camera_step = {
    'name': 'player camera angular step follows the native interval',
    'anchor': 'BF2 camera orbit gain + single caller + Monolith interval setter',
    'locate': _locate_bf2_camera_step,
    'others': ('Monolith interval setter',),
    'stub': _bf2_camera_step,
    'fps_required': True,
    'reviewed': [{'step_delta': 0x8b4, 'orig': '2909201e', 'interval_adrp': 0, 'interval_ldr': 4}],
}
bf2_camera_binding = [
    {'what': 'player camera angular step follows the native interval', 'now': 'game', 'goal': 'game',
     'purpose': 'frame rate',
     'why': 'The BF2 player camera adds its stick turn once per update using a fixed 1/30 s step. Halve yaw and pitch at a one-vsync interval.',
     'checked': 'structural locator verified against Xenoblade Chronicles 2 1.0.0/2.1.0 and Torna 1.0.0/2.0.1'},
]


def _bf2_simulation_step(ctx):
    """Scale BF2 FieldManager/SceneView timing to the native interval, holding active events and Tiger! Tiger! at 30 Hz."""
    setter = ctx.others['Monolith interval setter']
    em_bind = ctx.others['BF2 EventManager binding']
    sv_set = ctx.others['BF2 SceneView setTimeScale']
    wait_fn = ctx.others['Monolith frame wait']
    tora_fn = ctx.others['BF2 Tiger! Tiger! update']
    scratch = getattr(ctx, 'scratch', 0x9000100)
    if None in (setter, em_bind, sv_set, wait_fn, tora_fn) or not scratch:
        return

    f = ctx.found
    interval_got = ctx.address(setter + f['interval_adrp'], setter + f['interval_ldr'])
    event_mgr_got = ctx.address(em_bind + f['em_adrp'], em_bind + f['em_ldr'])
    assert interval_got % 8 == 0 and event_mgr_got % 8 == 0

    pre = ctx.base
    scale_branch = pre + f['scale_branch_delta']
    wait_cbz = wait_fn + f['wait_cbz_delta']
    wait_reg = f['wait_reg']

    ctx.site(pre, '28004039')            # ldrb w8, [x1]
    ctx.site(scale_branch, '0d010054')   # b.le +0x20
    ctx.site(sv_set, '080840f9')         # ldr x8, [x0, #0x10]
    ctx.site(wait_cbz, f['wait_cbz_orig'])
    ctx.site(tora_fn, f['tora_orig'])

    def cbzx(rt, frm, to):
        off = to - frm
        assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
        return 0xb4000000 | (((off >> 2) & 0x7ffff) << 5) | rt

    def cbzw(rt, frm, to):
        off = to - frm
        assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
        return 0x34000000 | (((off >> 2) & 0x7ffff) << 5) | rt

    def tbnz(rt, bit, frm, to):
        off = to - frm
        assert -(1 << 15) <= off < (1 << 15) and off % 4 == 0
        return 0x37000000 | (bit << 19) | (((off >> 2) & 0x3fff) << 5) | rt

    # 1) FieldManager::preUpdate entry: write nominal fps (60.0f / 30.0f) to [x0, #0x14].
    #    Active EventManager scenes ([EventManager + 0x1c] & 1) stay at 30 Hz.
    #    Only x8 (overwritten by original ldrb), x9, x10 and flags are clobbered.
    pre_entry = ctx.here()
    ctx.emit(nso_asm.ADRP(9, ctx.here(), interval_got))
    ctx.emit(nso_asm.LDRX(9, 9, (interval_got & 0xfff) // 8))
    ctx.emit(0xb9400129)                              # ldr w9, [x9]
    ctx.emit(0x7100053f)                              # cmp w9, #1
    ctx.emit(nso_asm.BEQ(ctx.here(), ctx.here() + 9 * 4) | 1)  # b.ne mode_30
    ctx.emit(nso_asm.ADRP(9, ctx.here(), event_mgr_got))
    ctx.emit(nso_asm.LDRX(9, 9, (event_mgr_got & 0xfff) // 8))
    ctx.emit(nso_asm.LDRX(9, 9, 0))                   # x9 = g_eventManager
    ctx.emit(cbzx(9, ctx.here(), ctx.here() + 3 * 4)) # cbz x9, mode_60
    ctx.emit(0x3940712a)                              # ldrb w10, [x9, #0x1c]
    ctx.emit(tbnz(10, 0, ctx.here(), ctx.here() + 3 * 4))  # tbnz w10, #0, mode_30
    # mode_60:
    ctx.emit(0x52a84e09)                              # movz w9, #0x4270, lsl #16 (60.0f)
    ctx.emit(nso_asm.B(ctx.here(), ctx.here() + 2 * 4))  # b apply
    # mode_30:
    ctx.emit(0x52a83e09)                              # movz w9, #0x41f0, lsl #16 (30.0f)
    # apply:
    ctx.emit(0xb9001409)                              # str w9, [x0, #0x14]
    ctx.emit(0x39400028)                              # ldrb w8, [x1]
    ctx.emit(nso_asm.B(ctx.here(), pre + 4))
    ctx.put(pre, [nso_asm.B(pre, pre_entry)], 'FieldManager::preUpdate: update nominal fps from native interval')

    # 2) FieldManager::preUpdate unchanged-scale path: always refresh raw_dt (+0x78) and
    #    scaled_dt (+0x7c) from [x0, #0x14] while preserving s0 (current scale) and its 1e-6 deadband.
    scale_stub = ctx.here()
    ctx.emit(nso_asm.BEQ(ctx.here(), ctx.here() + 7 * 4) | 0xc)  # b.gt changed
    ctx.emit(0xbd401402)                              # ldr s2, [x0, #0x14]
    ctx.emit(0x1e2e1003)                              # fmov s3, #1.0
    ctx.emit(0x1e221862)                              # fdiv s2, s3, s2
    ctx.emit(0x1e220803)                              # fmul s3, s0, s2
    ctx.emit(0x2d0f0c02)                              # stp s2, s3, [x0, #0x78]
    ctx.emit(nso_asm.B(ctx.here(), scale_branch + 0x20))
    # changed:
    ctx.emit(nso_asm.B(ctx.here(), scale_branch + 4))
    ctx.put(scale_branch, [nso_asm.B(scale_branch, scale_stub)], 'FieldManager::preUpdate: recompute UpdateInfo dt every frame')

    # 3) SceneView::setTimeScale(x0, float s0): halve the caller's time scale at a one-vsync
    #    interval outside active EventManager scenes, preserving pause (0.0) and slow-motion.
    #    x8, x9, s1 and flags are caller-saved scratch at function entry.
    sv_stub = ctx.here()
    ctx.emit(nso_asm.ADRP(9, ctx.here(), interval_got))
    ctx.emit(nso_asm.LDRX(9, 9, (interval_got & 0xfff) // 8))
    ctx.emit(0xb9400129)                              # ldr w9, [x9]
    ctx.emit(0x7100053f)                              # cmp w9, #1
    ctx.emit(nso_asm.BEQ(ctx.here(), ctx.here() + 9 * 4) | 1)  # b.ne store_sv
    ctx.emit(nso_asm.ADRP(9, ctx.here(), event_mgr_got))
    ctx.emit(nso_asm.LDRX(9, 9, (event_mgr_got & 0xfff) // 8))
    ctx.emit(nso_asm.LDRX(9, 9, 0))                   # x9 = g_eventManager
    ctx.emit(cbzx(9, ctx.here(), ctx.here() + 3 * 4)) # cbz x9, half_sv
    ctx.emit(0x39407128)                              # ldrb w8, [x9, #0x1c]
    ctx.emit(tbnz(8, 0, ctx.here(), ctx.here() + 3 * 4))  # tbnz w8, #0, store_sv
    # half_sv:
    ctx.emit(0x1e2c1001)                              # fmov s1, #0.5
    ctx.emit(0x1e210800)                              # fmul s0, s0, s1
    # store_sv:
    ctx.emit(0xf9400808)                              # ldr x8, [x0, #0x10]
    ctx.emit(nso_asm.B(ctx.here(), sv_set + 4))
    ctx.put(sv_set, [nso_asm.B(sv_set, sv_stub)], 'SceneView::setTimeScale: halve renderer step at a one-vsync interval')

    # 4) ml::DevGraph::wait: hold active EventManager scenes at two vsyncs (30 fps)
    #    when the interval is 1, matching the 30 Hz evt:: cutscene player without host changes.
    #    x8, x9 and flags are dead immediately after context->period()'s blr x8.
    wait_stub = ctx.here()
    ctx.emit(cbzw(wait_reg, ctx.here(), ctx.here() + 10 * 4))  # cbz wR, wait_two
    ctx.emit(0x7100041f | (wait_reg << 5))                     # cmp wR, #1
    ctx.emit(nso_asm.BEQ(ctx.here(), ctx.here() + 7 * 4) | 1)  # b.ne wait_mul
    ctx.emit(nso_asm.ADRP(9, ctx.here(), event_mgr_got))
    ctx.emit(nso_asm.LDRX(9, 9, (event_mgr_got & 0xfff) // 8))
    ctx.emit(nso_asm.LDRX(9, 9, 0))                            # x9 = g_eventManager
    ctx.emit(cbzx(9, ctx.here(), ctx.here() + 3 * 4))          # cbz x9, wait_mul
    ctx.emit(0x39407128)                                       # ldrb w8, [x9, #0x1c]
    ctx.emit(tbnz(8, 0, ctx.here(), ctx.here() + 2 * 4))       # tbnz w8, #0, wait_two
    # wait_mul:
    ctx.emit(nso_asm.B(ctx.here(), wait_cbz + 4))
    # wait_two:
    ctx.emit(nso_asm.B(ctx.here(), wait_cbz + 0x14))
    ctx.put(wait_cbz, [nso_asm.B(wait_cbz, wait_stub)], 'ml::DevGraph::wait: hold active BF2 events at 30 fps')

    # 5) Tiger! Tiger! minigame: run every second frame at a one-vsync interval (matches Switch 2 3.0.1).
    tora_stub = ctx.here()
    ctx.emit(nso_asm.ADRP(9, ctx.here(), interval_got))
    ctx.emit(nso_asm.LDRX(9, 9, (interval_got & 0xfff) // 8))
    ctx.emit(0xb9400129)                              # ldr w9, [x9]
    ctx.emit(0x7100053f)                              # cmp w9, #1
    ctx.emit(nso_asm.BEQ(ctx.here(), ctx.here() + 6 * 4) | 1)  # b.ne run_orig
    ctx.emit(nso_asm.ADRP(9, ctx.here(), scratch))
    ctx.emit(0x3940012a | ((scratch & 0xfff) << 10))       # ldrb w10, [x9, #scratch_lo]
    ctx.emit(0x5200014a)                                       # eor w10, w10, #1
    ctx.emit(0x3900012a | ((scratch & 0xfff) << 10))       # strb w10, [x9, #scratch_lo]
    ctx.emit(cbzw(10, ctx.here(), ctx.here() + 3 * 4))         # cbz w10, skip_ret
    # run_orig:
    ctx.emit(struct.unpack('<I', bytes.fromhex(f['tora_orig']))[0])
    ctx.emit(nso_asm.B(ctx.here(), tora_fn + 4))
    # skip_ret:
    ctx.emit(0xd65f03c0)                                       # ret
    ctx.put(tora_fn, [nso_asm.B(tora_fn, tora_stub)], 'Tiger! Tiger!: throttle update to 30 Hz at a one-vsync interval')

    ctx.fps_ready = True


def _locate_bf2_simulation_step(module):
    """Locate BF2's FieldManager::preUpdate, SceneView, EventManager, DevGraph::wait and Tiger! Tiger! structurally."""
    img, text_end = module.image, module.text_end
    ws = module.text
    starts = sorted(module.functions)
    ends = [module.functions[s] for s in starts]

    def fn_of(addr):
        i = bisect.bisect_right(starts, addr) - 1
        if i >= 0 and starts[i] <= addr < ends[i]:
            return starts[i], ends[i]
        return None

    relocs = got_values(img)

    # 1) Monolith interval setter and live interval global.
    setter_s = locate_interval_setter(module)
    itv_adrp, itv_ldr = setter_current_got_offsets(module, setter_s)
    itv_page = adrp(ws[(setter_s + itv_adrp) // 4], setter_s + itv_adrp)
    itv_ld = ldr64(ws[(setter_s + itv_ldr) // 4])
    if itv_page is None or itv_ld is None or itv_ld[1] != itv_page[0]:
        raise MatchError('Monolith interval setter has no valid current GOT load')
    interval_va = relocs.get(itv_page[1] + itv_ld[2])
    if interval_va is None:
        raise MatchError('Monolith interval setter GOT slot has no relative relocation')

    # 2) FieldManager::preUpdate: entry + unchanged-scale UpdateInfo update block.
    pre_hits = []
    for s, e in zip(starts, ends):
        if e - s < 0xec:
            continue
        i = s // 4
        if (ws[i] == 0x39400028 and ws[i + 1] == 0x34000548 and ws[i + 2] == 0xbd401400
                and ws[i + 3] == 0x1e2e1001 and ws[i + 4] == 0x1e201820
                and ws[i + 0xac // 4] == 0xbd408c01 and ws[i + 0xb0 // 4] == 0xbd408000
                and ws[i + 0xb4 // 4] == 0x1e203822
                and adrp(ws[i + 0xb8 // 4], s + 0xb8) is not None
                and (ws[i + 0xbc // 4] & 0xffc003ff) == 0xbd400103
                and ws[i + 0xc0 // 4] == 0x1e20c042 and ws[i + 0xc4 // 4] == 0x1e232040
                and ws[i + 0xc8 // 4] == 0x5400010d and ws[i + 0xcc // 4] == 0xbd401400
                and ws[i + 0xd0 // 4] == 0x1e2e1002 and ws[i + 0xd4 // 4] == 0x1e201840
                and ws[i + 0xd8 // 4] == 0x1e200822 and ws[i + 0xdc // 4] == 0xbd007800
                and ws[i + 0xe0 // 4] == 0x4ea11c20 and ws[i + 0xe4 // 4] == 0x2d0f8402
                and ws[i + 0xe8 // 4] == 0xaa1f03e8):
            pre_hits.append(s)
    if len(pre_hits) != 1:
        raise MatchError(f'expected 1 BF2 FieldManager::preUpdate, found {len(pre_hits)}')
    pre_s = pre_hits[0]

    # Locate SceneView::setTimeScale (12-byte virtual setter writing [SceneView + 0x1c84])
    # and confirm its +0x1c84 * +0x1c88 -> +0x1c8c consumer.
    sv_set_pat = struct.pack('<3I', 0xf9400808, 0xbd1c8500, 0xd65f03c0)
    sv_set_hits = []
    pos = img.find(sv_set_pat, 0, text_end)
    while pos >= 0:
        if pos in module.functions and module.functions[pos] - pos == 12:
            sv_set_hits.append(pos)
        pos = img.find(sv_set_pat, pos + 4, text_end)
    if len(sv_set_hits) != 1:
        raise MatchError(f'expected 1 BF2 SceneView::setTimeScale, found {len(sv_set_hits)}')
    sv_set_s = sv_set_hits[0]

    sv_mul = struct.pack('<3I', 0xbd5c8660, 0xbd5c8a61, 0x1e210800)  # ldr s0,[x19,#0x1c84]; ldr s1,[x19,#0x1c88]; fmul s0,s0,s1
    if img.find(sv_mul, 0, text_end) < 0:
        raise MatchError('BF2 SceneView +0x1c84/+0x1c88 step multiplier not found')

    # 3) EventManager singleton via the "setupSceneEnd" script binding + +0x1c flag check.
    se_str = img.find(b'setupSceneEnd\x00', text_end)
    if se_str < 0 or img.find(b'setupSceneEnd\x00', se_str + 1) >= 0:
        raise MatchError('expected 1 BF2 setupSceneEnd script name')
    em_bind_hits = []
    for slot, tgt in relocs.items():
        if tgt != se_str:
            continue
        bfn = relocs.get(slot + 8)
        if bfn is not None and bfn in module.functions:
            em_bind_hits.append(bfn)
    if len(em_bind_hits) != 1:
        raise MatchError(f'expected 1 BF2 setupSceneEnd binding, found {len(em_bind_hits)}')
    em_bind_s = em_bind_hits[0]
    em_bind_e = module.functions[em_bind_s]

    em_loads = []
    pages = {}
    for at in range(em_bind_s, em_bind_e, 4):
        w = ws[at // 4]
        p = adrp(w, at)
        if p:
            pages[p[0]] = (at, p[1])
            continue
        ld = ldr64(w)
        if ld:
            if ld[1] in pages:
                adrp_at, page = pages[ld[1]]
                if (page + ld[2]) in relocs:
                    em_loads.append((adrp_at - em_bind_s, at - em_bind_s, ld[0]))
            pages.pop(ld[0], None)
    if len(em_loads) != 1:
        raise MatchError(f'expected 1 EventManager GOT load in setupSceneEnd binding, found {len(em_loads)}')
    em_adrp, em_ldr, _ = em_loads[0]

    # Verify the binding calls an EventManager method checking [x19, #0x1c] bit 1.
    em_verified = False
    for at in range(em_bind_s + em_ldr + 4, em_bind_e, 4):
        w = ws[at // 4]
        if (w & 0xfc000000) == 0x94000000:
            callee = at + (_signed(w & 0x3ffffff, 26) << 2)
            if callee in module.functions:
                ce = module.functions[callee]
                cws = ws[callee // 4:ce // 4]
                if any(cws[k] == 0xb9401e68 and k + 1 < len(cws) and (cws[k + 1] & 0xfff8001f) == 0x37080008
                       for k in range(len(cws))):
                    em_verified = True
                    break
    if not em_verified:
        raise MatchError('setupSceneEnd target does not test EventManager +0x1c flags')

    # 4) ml::DevGraph::wait: verify interval GOT reference and tail cbz wR, +0x14 -> fadd s0, s0, s0.
    wait_hits = []
    for s, e in zip(starts, ends):
        if e - s < 0x80:
            continue
        s_i, e_i = s // 4, e // 4
        for k in range(s_i + 1, e_i - 7):
            if (ws[k - 1] == 0xd63f0100
                    and (ws[k] & 0xffffffe0) == 0x340000a0
                    and (ws[k + 1] & 0xfffffc1f) == 0xbd400001
                    and ws[k + 2] == 0x5e21d821
                    and ws[k + 3] == 0x1e210800
                    and ws[k + 4] == 0x14000002
                    and ws[k + 5] == 0x1e202800
                    and (ws[k + 6] & 0xffe0fc1f) == 0x1e200800
                    and (ws[k + 7] & 0xffe0fc1f) == 0x1e202000):
                # Confirm this wait reads the same live interval global through GOT.
                wpages, refs_itv = {}, False
                for at in range(s, e, 4):
                    ww = ws[at // 4]
                    wp = adrp(ww, at)
                    if wp:
                        wpages[wp[0]] = wp[1]
                        continue
                    wld = ldr64(ww)
                    if wld and wld[1] in wpages and relocs.get(wpages[wld[1]] + wld[2]) == interval_va:
                        refs_itv = True
                        break
                if refs_itv:
                    cbz_w = ws[k]
                    wait_hits.append((s, k * 4 - s, cbz_w & 31, struct.pack('<I', cbz_w).hex()))
                    break
    if len(wait_hits) != 1:
        raise MatchError(f'expected 1 Monolith frame wait, found {len(wait_hits)}')
    wait_s, wait_cbz_delta, wait_reg, wait_cbz_orig = wait_hits[0]

    # 5) Tiger! Tiger! update (minigame/tora.bin): unique entry with stp x28, xR, [sp, #-imm]!.
    if img.find(b'minigame/tora.bin\x00', text_end) < 0:
        raise MatchError('BF2 minigame/tora.bin string not found')
    tora_pat = struct.pack('<2I', 0xb9464d08, 0x7100291f)  # ldr w8,[x8,#0x64c]; cmp w8,#0xa
    tora_hits = []
    pos = img.find(tora_pat, 0, text_end)
    while pos >= 0:
        if pos % 4 == 0 and (fn := fn_of(pos)):
            ts, _ = fn
            w0 = ws[ts // 4]
            if (w0 & 0xffc003ff) == 0xa98003fc and any(ws[k] == 0xf9407a60 for k in range(ts // 4, pos // 4)):
                tora_hits.append((ts, struct.pack('<I', w0).hex()))
        pos = img.find(tora_pat, pos + 1, text_end)
    if len(tora_hits) != 1:
        raise MatchError(f'expected 1 BF2 Tiger! Tiger! update, found {len(tora_hits)}')
    tora_s, tora_orig = tora_hits[0]

    found = {
        'interval_adrp': itv_adrp,
        'interval_ldr': itv_ldr,
        'scale_branch_delta': 0xc8,
        'em_adrp': em_adrp,
        'em_ldr': em_ldr,
        'wait_cbz_delta': wait_cbz_delta,
        'wait_reg': wait_reg,
        'wait_cbz_orig': wait_cbz_orig,
        'tora_orig': tora_orig,
    }
    others = {
        'Monolith interval setter': setter_s,
        'BF2 EventManager binding': em_bind_s,
        'BF2 SceneView setTimeScale': sv_set_s,
        'Monolith frame wait': wait_s,
        'BF2 Tiger! Tiger! update': tora_s,
    }
    return pre_s, found, others


bf2_simulation_step = {
    'name': 'BF2 simulation, SceneView, cutscene and minigame timing follows the native interval',
    'anchor': 'BF2 FieldManager::preUpdate + SceneView::setTimeScale + EventManager + Monolith frame wait + Tiger! Tiger!',
    'locate': _locate_bf2_simulation_step,
    'others': ('Monolith interval setter', 'BF2 EventManager binding', 'BF2 SceneView setTimeScale', 'Monolith frame wait', 'BF2 Tiger! Tiger! update'),
    'stub': _bf2_simulation_step,
    'scratch': 16,
    'fps_required': True,
    'reviewed': [
        {'interval_adrp': 0x0, 'interval_ldr': 0x4, 'scale_branch_delta': 0xc8,
         'em_adrp': 0xc, 'em_ldr': 0x10, 'wait_cbz_delta': 0x178, 'wait_reg': 22,
         'wait_cbz_orig': 'b6000034', 'tora_orig': 'fc5fbca9'},
        {'interval_adrp': 0x0, 'interval_ldr': 0x4, 'scale_branch_delta': 0xc8,
         'em_adrp': 0xc, 'em_ldr': 0x10, 'wait_cbz_delta': 0x178, 'wait_reg': 22,
         'wait_cbz_orig': 'b6000034', 'tora_orig': 'fc67bba9'},
    ],
}
bf2_simulation_binding = [
    {'what': 'BF2 simulation, SceneView, cutscene and minigame timing follows the native interval', 'now': 'game', 'goal': 'game',
     'purpose': 'frame rate',
     'why': 'BF2 hardcodes FieldManager nominal fps to 30.0f and SceneView step multiplier to 1.0f, while its evt:: cutscene player advances by integer 30 Hz frames and Tiger! Tiger! runs once per update. Scale FieldManager and SceneView at a one-vsync interval, hold active EventManager scenes at two vsyncs (30 fps), and throttle Tiger! Tiger! to every second frame.',
     'checked': 'structural locator verified against Xenoblade Chronicles 2 1.0.0/2.1.0 and Torna 1.0.0/2.0.1; cross-checked against Switch 2 Edition 3.0.1'},
]
