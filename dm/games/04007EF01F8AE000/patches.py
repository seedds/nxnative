# Fire Emblem Fortune's Weave (04007EF01F8AE000): structural physics timing fixes for 60 / 120 fps.
# The game's app::time::Manager computes Clock3.step (+0xa0, in 60 Hz units) from the target frame rate
# (2.0 at 30 fps, 1.0 at 60 fps, 0.5 at 120 fps, 0.0 when paused, and real elapsed time when GPU-bound).
# Almost every simulation consumer reads Clock*.step, except three sites that read Clock3.speed_scale (+0x9c,
# constant 1.0 during normal play): the wld::ClothModule update lambda and two PhysX PxScene::simulate
# dispatchers that also hardcode 1/30 s.
import bisect
import struct

from loader_census import adrp, got_values
from nso_asm import B
from nso_match import Function, MatchError, _signed

_cloth_lambda_rtti = (
    b'\0NSt3__110__function6__funcIZN3wld11ClothModuleC1ERNS2_6ObjectE'
    b'RNS2_19ClothColliderModuleERNS2_15ClothWindModuleEE3$_0FvvEEE\0'
)


def _branch_target(w, pc, *, link=False):
    op = 0x94000000 if link else 0x14000000
    if (w & 0xfc000000) != op:
        return None
    return pc + _signed(w & 0x3ffffff, 26) * 4


def _fn_of(module, addr):
    starts = sorted(module.functions)
    i = bisect.bisect_right(starts, addr) - 1
    if i >= 0:
        start = starts[i]
        end = module.functions[start]
        if start <= addr < end:
            return start, end
    return None


def _resolve_adrp_ldr_x(img, end_pc, start_pc, reg):
    """Resolve `adrp xB, page; ...; ldr xReg, [xB, #lo]` ending before `end_pc`."""
    for pc in range(end_pc - 4, max(start_pc, end_pc - 36) - 4, -4):
        w = struct.unpack_from('<I', img, pc)[0]
        if (w & 0xffc0001f) == (0xf9400000 | reg):
            base = (w >> 5) & 31
            lo = ((w >> 10) & 0xfff) * 8
            for p in range(pc - 4, max(start_pc, pc - 36) - 4, -4):
                got = adrp(struct.unpack_from('<I', img, p)[0], p)
                if got is not None and got[0] == base:
                    return got[1] + lo
            return None
    return None


def _locate_cloth_lambda(module):
    """Locate wld::ClothModule's update lambda via its C++ RTTI vtable and derive app::time::Manager."""
    img = module.image
    pos = img.find(_cloth_lambda_rtti, module.text_end)
    if pos < 0 or img.find(_cloth_lambda_rtti, pos + 1) >= 0:
        raise MatchError('expected unique wld::ClothModule update lambda RTTI string')
    name_off = pos + 1

    rel = got_values(img)
    ti_hits = [slot - 8 for slot, target in rel.items() if target == name_off and slot >= 8]
    if len(ti_hits) != 1:
        raise MatchError(f'expected 1 ClothModule lambda typeinfo, found {len(ti_hits)}')
    ti_off = ti_hits[0]

    vt_hits = [slot - 8 for slot, target in rel.items() if target == ti_off and slot >= 8]
    if len(vt_hits) != 1:
        raise MatchError(f'expected 1 ClothModule lambda vtable, found {len(vt_hits)}')
    vt_off = vt_hits[0]

    # Itanium ABI vtable for libc++ std::__function::__func:
    # +0x00 offset-to-top, +0x08 typeinfo, +0x10/~0x18 dtors, +0x20/+0x28 clone,
    # +0x30/+0x38 destroy, +0x40 operator()().
    lambda_start = rel.get(vt_off + 0x40)
    if lambda_start is None or lambda_start not in module.functions:
        raise MatchError('ClothModule lambda operator() is not a verified unwind function')
    lambda_end = module.functions[lambda_start]

    hits = []
    for pc in range(lambda_start, lambda_end - 4, 4):
        w, nxt = struct.unpack_from('<2I', img, pc)
        # ldr s0, [xR, #0x9c]; b <cloth_update>
        if (w & 0xfffffc1f) != 0xbd409c00:
            continue
        upd = _branch_target(nxt, pc + 4, link=False)
        if upd is None or upd not in module.functions:
            continue
        reg = (w >> 5) & 31
        mgr = _resolve_adrp_ldr_x(img, pc, lambda_start, reg)
        if mgr is not None:
            hits.append((pc, reg, w, upd, mgr))
    if len(hits) != 1:
        raise MatchError(f'expected 1 Clock3.speed_scale tail-call in ClothModule lambda, found {len(hits)}')
    ldr_pc, reg, ldr_word, update_start, time_mgr = hits[0]
    if ldr_pc in Function(module, lambda_start, []).branch_targets():
        raise MatchError('branch targets ClothModule lambda speed_scale load')
    return lambda_start, ldr_pc, reg, ldr_word, update_start, time_mgr


def _locate_cloth_solver(module):
    """Locate wld::ClothModule's update lambda and Verlet solver scaling sites."""
    img = module.image
    lambda_start, ldr_pc, reg, ldr_word, update_start, _ = _locate_cloth_lambda(module)
    update_end = module.functions[update_start]

    # Cloth update scales [x19, #0x18] by s8 (`fmul s0, s8, s0`) before calling the Verlet solver.
    solver_targets = set()
    for pc in range(update_start, update_end, 4):
        tgt = _branch_target(struct.unpack_from('<I', img, pc)[0], pc, link=True)
        if tgt is None or tgt not in module.functions:
            continue
        window = range(max(update_start, pc - 24), pc, 4)
        if any(struct.unpack_from('<I', img, p)[0] == 0x1e200900 for p in window):
            solver_targets.add(tgt)
    if len(solver_targets) != 1:
        raise MatchError(f'expected 1 ClothModule Verlet solver callee, found {len(solver_targets)}')
    solver_start = solver_targets.pop()
    solver_end = module.functions[solver_start]

    # Verify s14 = 1.0f, step clamp s3 = min(s0, 1.0f), and stack spill `str q3, [sp, #r_slot]`.
    clamp_hits = []
    has_one = False
    for pc in range(solver_start, solver_end - 12, 4):
        w0, w1 = struct.unpack_from('<2I', img, pc)
        if w0 == 0x1e2e100e:  # fmov s14, #1.0
            has_one = True
        if (w0, w1) == (0x1e2e2000, 0x1e20cdc3):  # fcmp s0, s14; fcsel s3, s14, s0, gt
            for qpc in range(pc + 8, min(solver_end, pc + 24), 4):
                qw = struct.unpack_from('<I', img, qpc)[0]
                if (qw & 0xffc003ff) == 0x3d8003e3:  # str q3, [sp, #r_slot]
                    clamp_hits.append(((qw >> 10) & 0xfff) * 16)
                    break
    if not has_one or len(clamp_hits) != 1:
        raise MatchError(f'expected 1 Verlet step clamp spill in solver {solver_start:#x}, found {len(clamp_hits)}')
    r_slot = clamp_hits[0]
    if r_slot % 16 or r_slot >= 0x4000:
        raise MatchError(f'unexpected Verlet step stack slot {r_slot:#x}')

    # Site 1 (damping `1 - d`) & Site 2 (gravity `g * (-1/60)`), anchored by -1/60.0f (0xbc888889).
    dg_hits = []
    for pc in range(solver_start, solver_end - 0x28, 4):
        w0, w1 = struct.unpack_from('<2I', img, pc)
        if (w0 & 0xffffffe0) != 0x52911120 or (w1 & 0xffffffe0) != 0x72b79100 or (w0 & 31) != (w1 & 31):
            continue
        greg = w0 & 31
        block = struct.unpack_from('<6I', img, pc + 0x10)
        # fsub s2,s14,s2; fadd v3.4s,v0,v3; fadd v0.4s,v0,v4; fmov s4,wG; fmul s1,s1,s4; movi v4.2d,#0
        if block == (0x1e2239c2, 0x4e23d403, 0x4e24d400, 0x1e270004 | (greg << 5), 0x1e240821, 0x6f00e404):
            dg_hits.append((pc + 0x10, pc + 0x20))
    if len(dg_hits) != 1:
        raise MatchError(f'expected 1 Verlet damping/gravity block in solver {solver_start:#x}, found {len(dg_hits)}')
    damp_pc, grav_pc = dg_hits[0]

    # Site 3 (wind add) & Site 4 (inertia `* r`), anchored by `ldr q1, [sp, #r_slot]; fmul v1.4s, v2.4s, v1.s[0]`.
    ldr_q1_r = 0x3dc003e1 | ((r_slot // 16) << 10)
    wi_hits = []
    for pc in range(solver_start + 8, solver_end - 8, 4):
        w_wind, w_ldpos, w_ldr, w_fmul, w_fadd = struct.unpack_from('<5I', img, pc - 8)
        if (w_wind == 0x4e20d442 and (w_ldpos & 0xffc0001f) == 0x3dc00000
                and w_ldr == ldr_q1_r and w_fmul == 0x4f819041 and w_fadd == 0x4e21d400):
            wi_hits.append((pc - 8, pc + 4))
    if len(wi_hits) != 1:
        raise MatchError(f'expected 1 Verlet wind/inertia sequence in solver {solver_start:#x}, found {len(wi_hits)}')
    wind_pc, inertia_pc = wi_hits[0]

    # Site 5 (stiffness restoration `lerp(dir, rest_dir, s5)`).
    stiff_hits = []
    for pc in range(inertia_pc + 4, solver_end - 8, 4):
        w0, w1, w2 = struct.unpack_from('<3I', img, pc)
        if (w0, w1, w2) == (0x1e2539c2, 0x4f859081, 0x4f829000):
            stiff_hits.append(pc)
    if len(stiff_hits) != 1:
        raise MatchError(f'expected 1 Verlet stiffness lerp in solver {solver_start:#x}, found {len(stiff_hits)}')
    stiff_pc = stiff_hits[0]

    targets = Function(module, solver_start, []).branch_targets()
    if targets & {damp_pc, grav_pc, wind_pc, inertia_pc, stiff_pc}:
        raise MatchError(f'branch targets a patched Verlet solver instruction in {solver_start:#x}')

    return lambda_start, {
        'lambda_delta': ldr_pc - lambda_start,
        'lambda_reg': reg,
        'lambda_orig': struct.pack('<I', ldr_word).hex(),
        'r_slot': r_slot,
        'damp_delta': damp_pc - solver_start,
        'grav_delta': grav_pc - solver_start,
        'wind_delta': wind_pc - solver_start,
        'inertia_delta': inertia_pc - solver_start,
        'stiff_delta': stiff_pc - solver_start,
    }, {'cloth solver': solver_start}


def _patch_cloth_solver(ctx):
    """Scale wld::ClothModule's Verlet integration from fixed 30 Hz to Clock3.step * 0.5."""
    solver = ctx.others.get('cloth solver')
    if solver is None:
        return
    f = ctx.found
    r_slot = f['r_slot']
    ldr_s2_r = 0xbd4003e2 | ((r_slot // 4) << 10)
    ldr_s4_r = 0xbd4003e4 | ((r_slot // 4) << 10)
    ldr_s6_r = 0xbd4003e6 | ((r_slot // 4) << 10)
    ldr_s1_r = 0xbd4003e1 | ((r_slot // 4) << 10)

    # 1. wld::ClothModule update lambda: pass r = Clock3.step (+0xa0) * 0.5f.
    s0_site = ctx.base + f['lambda_delta']
    ctx.site(s0_site, f['lambda_orig'])
    s0 = ctx.here()
    ctx.emit(0xbd40a000 | (f['lambda_reg'] << 5))  # ldr  s0, [xR, #0xa0] (Clock3.step)
    ctx.emit(0x1e2c1001)                           # fmov s1, #0.5
    ctx.emit(0x1e210800)                           # fmul s0, s0, s1
    ctx.emit(B(ctx.here(), s0_site + 4))
    ctx.put(s0_site, [B(s0_site, s0)], 'cloth update: step by Clock3.step * 0.5f instead of Clock3.speed_scale')

    # 2. Verlet damping: keep = 1.0 - d * r (fmsub: s14 - s2 * s6; s6 is dead here while q4 holds live pos).
    s1_site = solver + f['damp_delta']
    ctx.site(s1_site, 'c239221e')  # fsub s2, s14, s2
    s1 = ctx.here()
    ctx.emit(ldr_s6_r)                             # ldr   s6, [sp, #r_slot]
    ctx.emit(0x1f06b842)                           # fmsub s2, s2, s6, s14 (1.0 - d * r)
    ctx.emit(B(ctx.here(), s1_site + 4))
    ctx.put(s1_site, [B(s1_site, s1)], 'cloth Verlet damping: scale linear damping 1.0 - d * r')

    # 3. Verlet gravity: scale per-30Hz-tick gravity by r^2 (s4 is overwritten by movi v4 next).
    s2_site = solver + f['grav_delta']
    ctx.site(s2_site, '2108241e')  # fmul s1, s1, s4
    s2 = ctx.here()
    ctx.emit(0x1e240821)                           # fmul s1, s1, s4
    ctx.emit(ldr_s4_r)                             # ldr  s4, [sp, #r_slot]
    ctx.emit(0x1e240884)                           # fmul s4, s4, s4
    ctx.emit(0x1e240821)                           # fmul s1, s1, s4
    ctx.emit(B(ctx.here(), s2_site + 4))
    ctx.put(s2_site, [B(s2_site, s2)], 'cloth Verlet gravity: scale acceleration term by r^2')

    # 4. Verlet wind: v2 += wind * r^2 (v1 is overwritten by ldr q1, [sp, #r_slot] two instructions later).
    s3_site = solver + f['wind_delta']
    ctx.site(s3_site, '42d4204e')  # fadd v2.4s, v2.4s, v0.4s
    s3 = ctx.here()
    ctx.emit(ldr_s1_r)                             # ldr  s1, [sp, #r_slot]
    ctx.emit(0x1e210821)                           # fmul s1, s1, s1
    ctx.emit(0x4f811002)                           # fmla v2.4s, v0.4s, v1.s[0]
    ctx.emit(B(ctx.here(), s3_site + 4))
    ctx.put(s3_site, [B(s3_site, s3)], 'cloth Verlet wind: scale acceleration term by r^2')

    # 5. Verlet inertia: preserve (pos - prev_pos) without multiplying a second time by r.
    s4_site = solver + f['inertia_delta']
    ctx.site(s4_site, '4190814f')  # fmul v1.4s, v2.4s, v1.s[0]
    ctx.put(s4_site, [0x4ea21c41], 'cloth Verlet inertia: mov v1.16b, v2.16b (preserve velocity step)')

    # 6. Stiffness restoration: scale spring factor s5 by r^2 so restoring frequency and static droop stay invariant.
    s5_site = solver + f['stiff_delta']
    ctx.site(s5_site, 'c239251e')  # fsub s2, s14, s5
    s5 = ctx.here()
    ctx.emit(ldr_s2_r)                             # ldr  s2, [sp, #r_slot]
    ctx.emit(0x1e220842)                           # fmul s2, s2, s2
    ctx.emit(0x1e2208a5)                           # fmul s5, s5, s2
    ctx.emit(0x1e2539c2)                           # fsub s2, s14, s5
    ctx.emit(B(ctx.here(), s5_site + 4))
    ctx.put(s5_site, [B(s5_site, s5)], 'cloth Verlet stiffness: scale restoration factor by r^2')


def _locate_physx_dispatchers(module):
    """Locate the two PhysX PxScene::simulate dispatchers multiplying 1/30 s by Clock3.speed_scale."""
    img = module.image
    _, _, _, _, _, time_mgr = _locate_cloth_lambda(module)
    by_fn = {}

    for pc in range(0, module.text_end - 8, 4):
        w = struct.unpack_from('<I', img, pc)[0]
        # ldr s1, [xM, #0x9c]
        if (w & 0xfffffc1f) != 0xbd409c01:
            continue
        mreg = (w >> 5) & 31
        fn = _fn_of(module, pc)
        if fn is None:
            continue
        fn_start, fn_end = fn
        if _resolve_adrp_ldr_x(img, pc, fn_start, mreg) != time_mgr:
            continue

        # Look back within 8 instructions for `mov wK, #0x8889; ...; movk wK, #0x3d08, lsl #16; fmov s1, wK; ...; fmul s0, s0, s1`.
        movk_hits = []
        win_lo = max(fn_start, pc - 32)
        for kpc in range(win_lo, pc, 4):
            kw = struct.unpack_from('<I', img, kpc)[0]
            if (kw & 0xffffffe0) != 0x72a7a100:  # movk wK, #0x3d08, lsl #16 (1/30.0f)
                continue
            kreg = kw & 31
            has_mov = any(struct.unpack_from('<I', img, p)[0] == (0x52911120 | kreg)
                          for p in range(max(fn_start, kpc - 8), kpc, 4))
            has_fmov = (kpc + 4 < pc and struct.unpack_from('<I', img, kpc + 4)[0] == (0x1e270001 | (kreg << 5)))
            has_mul1 = any(struct.unpack_from('<I', img, p)[0] == 0x1e210800 for p in range(kpc + 8, pc, 4))
            has_mul2 = any((struct.unpack_from('<I', img, p)[0] & 0xffffffe0) == 0x1e210800
                           for p in range(pc + 4, min(fn_end, pc + 20), 4))
            if has_mov and has_fmov and has_mul1 and has_mul2:
                movk_hits.append((kpc, kreg, kw))
        if len(movk_hits) != 1:
            raise MatchError(f'expected 1 1/30.0f multiplier before Clock3.speed_scale load at {pc:#x}')
        movk_pc, kreg, movk_word = movk_hits[0]
        if fn_start in by_fn:
            raise MatchError(f'multiple PhysX timestep sites in function {fn_start:#x}')
        # 1/60.0f (0x3c888889) * 2.0f == 0x3d088889 (exact IEEE-754 parity at 30 fps).
        new_movk = 0x72a79100 | kreg   # movk wK, #0x3c88, lsl #16
        new_ldr = 0xbd40a001 | (mreg << 5)  # ldr s1, [xM, #0xa0] (Clock3.step)
        by_fn[fn_start] = [
            (movk_pc - fn_start, struct.pack('<I', movk_word).hex(), struct.pack('<I', new_movk).hex(),
             'PhysX timestep base: 1/30 s to 1/60 s'),
            (pc - fn_start, struct.pack('<I', w).hex(), struct.pack('<I', new_ldr).hex(),
             'PhysX time scale: Clock3.speed_scale (+0x9c) to Clock3.step (+0xa0)'),
        ]

    if len(by_fn) != 2:
        raise MatchError(f'expected 2 PhysX timestep dispatchers, found {len(by_fn)}')
    return sorted(by_fn.items())


MATCH_CUTS = {
    'main': [
        {
            'name': 'PhysX scene simulation timestep',
            'locate': _locate_physx_dispatchers,
        },
    ],
}

MATCH_STUBS = {
    'main': [
        {
            'name': 'cloth and hair Verlet solver timing',
            'anchor': 'wld::ClothModule RTTI vtable -> Clock3.speed_scale lambda and Verlet solver',
            'locate': _locate_cloth_solver,
            'others': ('cloth solver',),
            'stub': _patch_cloth_solver,
            'reviewed': [{
                'lambda_delta': 0x24,
                'lambda_reg': 9,
                'lambda_orig': '209d40bd',
                'r_slot': 0x90,
                'damp_delta': 0x1b0,
                'grav_delta': 0x1c0,
                'wind_delta': 0x358,
                'inertia_delta': 0x364,
                'stiff_delta': 0x458,
            }],
        },
    ],
}

BINDING = [
    {'what': 'cloth and hair Verlet solver timing above 30 fps', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the wld::ClothModule update lambda reads Clock3.speed_scale (+0x9c, constant 1.0) and its Verlet solver assumes a 30 Hz step; anchored structurally on its C++ RTTI vtable and Verlet equations",
     'checked': 'v131072 main (db93b012): structural locator, full rewrite, and ARM64 stub disassembly verified'},
    {'what': 'PhysX scene simulation timestep above 30 fps', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': 'both game-owned PhysX dispatchers hardcode (1/30 s) * Clock3.speed_scale (+0x9c) instead of (1/60 s) * Clock3.step (+0xa0); located structurally via the app::time::Manager global',
     'checked': 'v131072 main (db93b012): both dispatchers matched structurally and rewritten cleanly'},
]
