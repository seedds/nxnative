"""HAL Basil engine-wide rewriter patch (BaseSystem initialization barrier)."""

import bisect
import struct

import nso_asm
from loader_census import got_values
from nso_match import MatchError, _signed, adrp_add_target


# HAL Laboratory's Basil engine (Kirby and the Forgotten Land, Kirby's Dream
# Buffet, Kirby's Return to Dream Land Deluxe): Scn.Step.Modules.Initialize
# queues InitializeBaseSystem, InitializeInfo and InitializeDecor in one
# parallel batch. InitializeInfo dereferences managers that InitializeBaseSystem
# creates (_sfxManager, GamePauseManager, etc.), while InitializeBaseSystem's
# Advice.Manager constructor creates AdviceWindow.MasterImpl whose OnSetup reads
# Scn.Step.Info.Manager.__bf_ReplaceTextureMaster (created at the start of
# InitializeInfo). Wrap Parallel.Manager.Add so adding
# Scn.Step.Modules.InitializeBaseSystem drains it immediately via ExecuteAndWait,
# wrap the task runner and CreateMaster's OnSetup call so any UiSys.Master
# created on the InitializeBaseSystem worker defers OnSetup, and wrap
# Parallel.Manager.ExecuteAndWait to flush those deferred OnSetup calls right
# after the subsequent InitializeInfo/InitializeDecor batch completes.
#
# Structural anchor: locate Parallel.Manager.Add (hash 0x8d9bcd82) and
# ExecuteAndWait (hash 0x0b8ea035) in Basil's native-method registration
# function, derive args_offset (0x80 / 0x88 / ...) and prologues directly from
# Add, ExecuteAndWait and the task runner, verify the runner's
# [instance - 8] -> [type + 8] class-name layout, and locate UiSys.Master's
# "%s.OnSetup(UiSys.Master)" helper and its single call site inside
# UiSys.Manager.CreateMaster (hash 0xf5f9771c).
_hal_basil_add_hash = 0x8d9bcd82
_hal_basil_exec_hash = 0x0b8ea035
_hal_basil_create_master_hash = 0xf5f9771c
_hal_basil_onsetup_fmt = b'%s.OnSetup(UiSys.Master)\0'
_hal_basil_defer_cap = 12


def _hal_basil_hash_refs(module, hash_val):
    """Return [(reg_fn, ins_addr, target_fn)] for movz/movk(hash_val) followed by adrp+add -> unwind function."""
    lo16, hi16 = hash_val & 0xffff, (hash_val >> 16) & 0xffff
    w_lo = 0x52800000 | (lo16 << 5)
    w_hi = 0x72a00000 | (hi16 << 5)
    words = module.text
    starts = sorted(module.functions)
    ends = [module.functions[s] for s in starts]
    hits = []
    for i in range(len(words) - 5):
        if (words[i] & 0xffffffe0) != w_lo or (words[i + 1] & 0xffffffe0) != w_hi or (words[i] & 31) != (words[i + 1] & 31):
            continue
        pos = bisect.bisect_right(starts, i * 4) - 1
        if pos < 0 or not (starts[pos] <= i * 4 < ends[pos]):
            continue
        reg_fn = starts[pos]
        for j in range(i + 2, min(ends[pos] // 4 - 1, i + 6)):
            tgt = adrp_add_target(module.image, j * 4)
            if tgt is not None and tgt in module.functions:
                hits.append((reg_fn, i * 4, tgt))
                break
    return hits


def _hal_basil_parse_add(module, add_fn, relocs):
    """Verify Parallel.Manager.Add and return (add_prologue, args_offset, task_runner)."""
    end = module.functions[add_fn]
    if not (0x40 <= end - add_fn <= 0x200):
        raise MatchError(f'HAL Basil Add {add_fn:#x} has unexpected size {end - add_fn:#x}')
    words = module.text
    lo, hi = add_fn // 4, min(end // 4, add_fn // 4 + 24)
    add_prologue = words[lo]
    if (add_prologue & 0xff8003ff) != 0xd10003ff:  # sub sp, sp, #imm
        raise MatchError(f'HAL Basil Add {add_fn:#x} prologue is not sub sp, sp, #imm')
    # Track xA = [x0] -> xB = [xA, #args_offset] -> ldp [xB] + ldr [xB, #0x10].
    ctx_reg = args_reg = args_offset = None
    has_ldp = has_ldr10 = False
    vtable_runners = []
    for idx in range(lo + 1, hi):
        w = words[idx]
        if ctx_reg is None and (w & 0xffffffe0) == 0xf9400000:
            ctx_reg = w & 31
        elif ctx_reg is not None and args_reg is None and (w & 0xffc003e0) == (0xf9400000 | (ctx_reg << 5)):
            off = ((w >> 10) & 0xfff) * 8
            if 0 < off <= 0x7ff8:
                args_reg, args_offset = w & 31, off
        elif args_reg is not None:
            if (w & 0xffff83e0) == (0xa9400000 | (args_reg << 5)):  # ldp xOwner, xInst, [xArgs]
                has_ldp = True
            elif (w & 0xffffffe0) == (0xf9400800 | (args_reg << 5)):  # ldr xMethod, [xArgs, #0x10]
                has_ldr10 = True
        if idx + 1 < hi:
            vt = adrp_add_target(module.image, idx * 4)
            if vt is not None:
                runner = relocs.get(vt + 0x18)
                if runner is not None and runner in module.functions:
                    vtable_runners.append(runner)
    if args_offset is None or not (has_ldp and has_ldr10):
        raise MatchError(f'HAL Basil Add {add_fn:#x} missing expected VM argument-slot layout')
    if len(set(vtable_runners)) != 1:
        raise MatchError(f'HAL Basil Add {add_fn:#x}: expected 1 task-vtable runner, found {len(set(vtable_runners))}')
    return add_prologue, args_offset, vtable_runners[0]


def _hal_basil_parse_execute(module, exec_fn, expected_args_offset):
    """Verify Parallel.Manager.ExecuteAndWait uses the same args_offset and return its first instruction."""
    end = module.functions[exec_fn]
    if not (0x40 <= end - exec_fn <= 0x200):
        raise MatchError(f'HAL Basil ExecuteAndWait {exec_fn:#x} has unexpected size {end - exec_fn:#x}')
    words = module.text
    lo, hi = exec_fn // 4, min(end // 4, exec_fn // 4 + 16)
    exec_prologue = words[lo]
    if (exec_prologue & 0xffc003e0) != 0xa98003e0 and (exec_prologue & 0xff8003ff) != 0xd10003ff:
        raise MatchError(f'HAL Basil ExecuteAndWait {exec_fn:#x} has unexpected prologue {exec_prologue:#x}')
    ctx_reg = args_reg = None
    has_queue_load = False
    for idx in range(lo + 1, hi):
        w = words[idx]
        if ctx_reg is None and (w & 0xffffffe0) == 0xf9400000:
            ctx_reg = w & 31
        elif ctx_reg is not None and args_reg is None and (w & 0xffc003e0) == (0xf9400000 | (ctx_reg << 5)):
            if ((w >> 10) & 0xfff) * 8 != expected_args_offset:
                raise MatchError(f'HAL Basil ExecuteAndWait {exec_fn:#x} args_offset mismatch')
            args_reg = w & 31
        elif args_reg is not None and (w & 0xffffffe0) == (0xf9400000 | (args_reg << 5)):  # ldr xMgr, [xArgs]
            has_queue_load = True
            break
    if not has_queue_load:
        raise MatchError(f'HAL Basil ExecuteAndWait {exec_fn:#x} missing VM queue argument load')
    return exec_prologue


def _hal_basil_verify_runner(module, runner_fn):
    """Verify task runner prologue and [xSelf, #0x10] -> [xInst, #-8] -> [xType, #8] class-name load."""
    end = module.functions[runner_fn]
    words = module.text
    lo, hi = runner_fn // 4, end // 4
    runner_prologue = words[lo]
    if (runner_prologue & 0xff8003ff) != 0xd10003ff:  # sub sp, sp, #imm
        raise MatchError(f'HAL Basil task runner {runner_fn:#x} prologue is not sub sp, sp, #imm')
    self_reg = None
    for idx in range(lo, min(hi, lo + 16)):
        w = words[idx]
        if (w & 0xffe0ffe0) == 0xaa0003e0 and ((w >> 16) & 31) == 0 and 19 <= (w & 31) <= 28:
            self_reg = w & 31
            break
    if self_reg is None:
        raise MatchError(f'HAL Basil task runner {runner_fn:#x} does not save task pointer x0')
    for idx in range(lo, hi - 2):
        w0, w1, w2 = words[idx], words[idx + 1], words[idx + 2]
        # ldp xInst, xMethod, [xSelf, #0x10] OR ldr xInst, [xSelf, #0x10]
        inst_reg = None
        if (w0 & 0xffff83e0) == (0xa9410000 | (self_reg << 5)):
            inst_reg = w0 & 31
        elif (w0 & 0xffffffe0) == (0xf9400800 | (self_reg << 5)):
            inst_reg = w0 & 31
        if inst_reg is None or inst_reg == 31:
            continue
        if (w1 & 0xffffffe0) == (0xf85f8000 | (inst_reg << 5)):  # ldur xType, [xInst, #-8]
            type_reg = w1 & 31
            if type_reg != 31 and (w2 & 0xffffffe0) == (0xf9400400 | (type_reg << 5)):  # ldr xCls, [xType, #8]
                return runner_prologue
    raise MatchError(f'HAL Basil task runner {runner_fn:#x} missing [instance - 8] -> [type + 8] class-name load')


def _hal_basil_locate_ui_onsetup(module):
    """Locate UiSys.Master's OnSetup dispatcher and its single call site inside UiSys.Manager.CreateMaster."""
    str_va = module.image.find(_hal_basil_onsetup_fmt)
    if str_va < 0 or module.image.find(_hal_basil_onsetup_fmt, str_va + 1) >= 0:
        raise MatchError('HAL Basil "%s.OnSetup(UiSys.Master)" string not found uniquely')
    starts = sorted(module.functions)
    ends = [module.functions[s] for s in starts]

    def fn_of(addr):
        pos = bisect.bisect_right(starts, addr) - 1
        return starts[pos] if pos >= 0 and starts[pos] <= addr < ends[pos] else None

    words = module.text
    onsetup_fns = set()
    for i in range(len(words) - 1):
        if adrp_add_target(module.image, i * 4) == str_va:
            fn = fn_of(i * 4)
            if fn is not None:
                onsetup_fns.add(fn)
    if len(onsetup_fns) != 1:
        raise MatchError(f'expected 1 HAL Basil UiSys.Master OnSetup function, found {len(onsetup_fns)}')
    onsetup_fn, = onsetup_fns

    call_sites = []
    for i, w in enumerate(words):
        if (w & 0xfc000000) == 0x94000000:
            tgt = i * 4 + (_signed(w & 0x3ffffff, 26) << 2)
            if tgt == onsetup_fn:
                cfn = fn_of(i * 4)
                if cfn is not None:
                    call_sites.append((cfn, i * 4))
    if len(call_sites) != 1:
        raise MatchError(f'expected 1 HAL Basil OnSetup call site, found {len(call_sites)}')
    create_master_fn, call_site = call_sites[0]

    cm_targets = sorted({tgt for _, _, tgt in _hal_basil_hash_refs(module, _hal_basil_create_master_hash)})
    if cm_targets != [create_master_fn]:
        raise MatchError(f'HAL Basil CreateMaster hash (0xf5f9771c) does not match OnSetup caller {create_master_fn:#x}')
    return create_master_fn, onsetup_fn, call_site - create_master_fn


def _locate_hal_basil_init(module):
    """Locate HAL Basil's Parallel.Manager Add/ExecuteAndWait, task runner, and UiSys OnSetup structurally."""
    add_hits = _hal_basil_hash_refs(module, _hal_basil_add_hash)
    if not add_hits:
        raise MatchError('HAL Basil Parallel.Manager.Add hash (0x8d9bcd82) not found')
    exec_hits = _hal_basil_hash_refs(module, _hal_basil_exec_hash)
    if not exec_hits:
        raise MatchError('HAL Basil Parallel.Manager.ExecuteAndWait hash (0x0b8ea035) not found')
    pairs = []
    for reg_a, _, add_fn in add_hits:
        for reg_e, _, exec_fn in exec_hits:
            if reg_a == reg_e and add_fn != exec_fn:
                pairs.append((add_fn, exec_fn))
    pairs = sorted(set(pairs))
    if len(pairs) != 1:
        raise MatchError(f'expected 1 HAL Basil Add/ExecuteAndWait pair, found {len(pairs)}')
    add_fn, exec_fn = pairs[0]
    relocs = got_values(module.image)
    add_prologue, args_offset, runner_fn = _hal_basil_parse_add(module, add_fn, relocs)
    exec_prologue = _hal_basil_parse_execute(module, exec_fn, args_offset)
    runner_prologue = _hal_basil_verify_runner(module, runner_fn)
    create_master_fn, onsetup_fn, onsetup_call_off = _hal_basil_locate_ui_onsetup(module)
    return (
        add_fn,
        {
            'args_offset': args_offset,
            'add_prologue': struct.pack('<I', add_prologue).hex(),
            'execute_prologue': struct.pack('<I', exec_prologue).hex(),
            'runner_prologue': struct.pack('<I', runner_prologue).hex(),
            'onsetup_call_off': onsetup_call_off,
        },
        {
            'execute and wait': exec_fn,
            'task runner': runner_fn,
            'create master': create_master_fn,
            'ui onsetup': onsetup_fn,
        },
    )


def _hal_basil_initialize_base_system(ctx, args_offset, execute_prologue, add_prologue, runner_prologue, onsetup_call_off):
    """Complete BaseSystem before Info/Decor, deferring BaseSystem's UiSys.Master::OnSetup until Info finishes."""
    execute = ctx.others.get('execute and wait')
    runner = ctx.others.get('task runner')
    create_master = ctx.others.get('create master')
    onsetup = ctx.others.get('ui onsetup')
    scratch = getattr(ctx, 'scratch', 0)
    if None in (execute, runner, create_master, onsetup) or not scratch:
        return  # Missing companion or scratch slot; install nothing.
    add = ctx.base
    onsetup_call = create_master + onsetup_call_off
    ctx.site(add, add_prologue)
    ctx.site(execute, execute_prologue)
    ctx.site(runner, runner_prologue)
    ctx.site(onsetup_call, struct.pack('<I', nso_asm.BL(onsetup_call, onsetup)).hex())
    start, words, labels = ctx.here(), [], {}

    def label(name):
        labels[name] = start + 4 * len(words)

    def addr_label(reg, name):
        words.append(lambda pc, r=reg, n=name: nso_asm.ADRP(r, pc, labels[n]))
        words.append(lambda pc, r=reg, n=name: nso_asm.ADDI(r, r, labels[n] & 0xfff))

    def addr_abs(reg, target):
        words.append(lambda pc, r=reg, t=target: nso_asm.ADRP(r, pc, t))
        words.append(lambda pc, r=reg, t=target: nso_asm.ADDI(r, r, t & 0xfff))

    def cbz_x(reg, target_label):
        words.append(lambda pc, r=reg, n=target_label: nso_asm.CBNZW(r, pc, labels[n]) ^ 0x81000000)

    def cbnz_x(reg, target_label):
        words.append(lambda pc, r=reg, n=target_label: nso_asm.CBNZW(r, pc, labels[n]) ^ 0x80000000)

    def match_string(str_name, fail_label, loop_name):
        addr_label(10, str_name)
        label(loop_name)
        words.extend((0x3840152b, 0x3840154c, 0x6b0c017f))  # ldrb w11,[x9],#1; ldrb w12,[x10],#1; cmp w11,w12
        words.append(lambda pc, fl=fail_label: nso_asm.BEQ(pc, labels[fl]) | 1)  # b.ne fail_label
        words.append(lambda pc, ln=loop_name: nso_asm.CBNZW(11, pc, labels[ln]))

    # Scratch layout at `scratch` (128 bytes, zero-initialized on TIMING_PAGE):
    #   +0x00 defer_active  (1 while InitializeBaseSystem drains inside Add)
    #   +0x08 worker_sp     (sp of the InitializeBaseSystem worker inside task runner)
    #   +0x10 pending_queue (Parallel.Manager* awaiting deferred OnSetup flush)
    #   +0x18 count         (number of deferred UiSys.Master* in slots[0..11])
    #   +0x20 slots[12]     (deferred UiSys.Master* pointers)
    dmb_ish = 0xd5033bbf

    # 1) Parallel.Manager.Add wrapper: drain InitializeBaseSystem before Info/Decor are added.
    label('add_wrapper')
    words.extend((nso_asm.STP_PRE(29, 30, 31, -0x20), 0x910003fd, nso_asm.STRX(0, 31, 2)))
    words.append(lambda pc: nso_asm.BL(pc, labels['add_original']))
    words.extend((nso_asm.LDRX(0, 31, 2), nso_asm.LDRX(8, 0), nso_asm.LDRX(8, 8, args_offset // 8), nso_asm.LDRX(9, 8, 2)))
    cbz_x(9, 'add_return')
    match_string('method', 'add_return', 'add_method_loop')
    words.append(nso_asm.LDRX(9, 8, 1))
    cbz_x(9, 'add_return')
    words.extend((nso_asm.LDUR(9, 9, -8), nso_asm.LDRX(9, 9, 1)))
    cbz_x(9, 'add_return')
    match_string('class', 'add_return', 'add_class_loop')
    addr_abs(10, scratch)
    words.extend((
        nso_asm.STRX(31, 10, 1),  # worker_sp = 0
        nso_asm.STRX(31, 10, 2),  # pending_queue = 0
        nso_asm.STRX(31, 10, 3),  # count = 0
        0x5280002b,               # mov w11, #1
        dmb_ish,
        nso_asm.STRX(11, 10, 0),  # defer_active = 1
        dmb_ish,
        nso_asm.LDRX(0, 31, 2),
    ))
    words.append(lambda pc: nso_asm.BL(pc, labels['exec_original']))
    addr_abs(10, scratch)
    words.extend((
        nso_asm.STRX(31, 10, 0),  # defer_active = 0
        nso_asm.STRX(31, 10, 1),  # worker_sp = 0
        dmb_ish,
        nso_asm.LDRX(11, 10, 3),  # count
    ))
    cbz_x(11, 'add_return')
    words.extend((
        nso_asm.LDRX(0, 31, 2),
        nso_asm.LDRX(8, 0),
        nso_asm.LDRX(8, 8, args_offset // 8),
        nso_asm.LDRX(8, 8, 0),    # Parallel.Manager* queue
        nso_asm.STRX(8, 10, 2),   # pending_queue = queue
    ))
    label('add_return')
    words.extend((nso_asm.LDP_POST(29, 30, 31, 0x20), 0xd65f03c0))
    label('add_original')
    words.append(int.from_bytes(bytes.fromhex(add_prologue), 'little'))
    words.append(lambda pc: nso_asm.B(pc, add + 4))

    # 2) Task runner wrapper: record worker_sp while Scn.Step.Modules runs under defer_active.
    label('runner_wrapper')
    addr_abs(16, scratch)
    words.append(nso_asm.LDRX(17, 16, 0))  # defer_active
    cbnz_x(17, 'runner_defer')
    label('runner_original')
    words.append(int.from_bytes(bytes.fromhex(runner_prologue), 'little'))
    words.append(lambda pc: nso_asm.B(pc, runner + 4))
    label('runner_defer')
    words.append(nso_asm.LDRX(9, 0, 2))    # [task + 0x10] = instance
    cbz_x(9, 'runner_original')
    words.extend((nso_asm.LDUR(9, 9, -8), nso_asm.LDRX(9, 9, 1)))
    cbz_x(9, 'runner_original')
    match_string('class', 'runner_original', 'runner_class_loop')
    words.extend((
        nso_asm.STP_PRE(29, 30, 31, -0x10),
        0x910003fd,
        nso_asm.ADDI(17, 31, 0),  # mov x17, sp
        nso_asm.STRX(17, 16, 1),  # worker_sp = sp
        dmb_ish,
    ))
    words.append(lambda pc: nso_asm.BL(pc, labels['runner_original']))
    addr_abs(16, scratch)
    words.extend((
        nso_asm.STRX(31, 16, 1),  # worker_sp = 0
        dmb_ish,
        nso_asm.LDP_POST(29, 30, 31, 0x10),
        0xd65f03c0,
    ))

    # 3) CreateMaster -> UiSys.Master::OnSetup call wrapper: defer only on the BaseSystem worker stack.
    label('onsetup_wrapper')
    addr_abs(16, scratch)
    words.append(nso_asm.LDRX(17, 16, 1))  # worker_sp
    cbz_x(17, 'onsetup_run')
    words.extend((
        nso_asm.ADDI(9, 31, 0),            # mov x9, sp
        0xcb090229,                        # sub x9, x17, x9
        0xf140213f,                        # cmp x9, #0x8000 (32 KiB)
    ))
    words.append(lambda pc: nso_asm.BEQ(pc, labels['onsetup_run']) | 2)  # b.hs onsetup_run
    cbz_x(9, 'onsetup_run')
    words.extend((
        nso_asm.LDRX(10, 16, 3),           # count
        0xf100001f | (_hal_basil_defer_cap << 10) | (10 << 5),  # cmp x10, #12
    ))
    words.append(lambda pc: nso_asm.BEQ(pc, labels['onsetup_run']) | 2)  # b.hs onsetup_run
    words.extend((
        nso_asm.ADDI(11, 16, 0x20),        # &slots[0]
        0xf82a7960,                        # str x0, [x11, x10, lsl #3]
        nso_asm.ADDI(10, 10, 1),
        nso_asm.STRX(10, 16, 3),           # count = count + 1
        0xd65f03c0,                        # ret (deferred)
    ))
    label('onsetup_run')
    addr_abs(16, onsetup)
    words.append(nso_asm.BR(16))

    # 4) Parallel.Manager.ExecuteAndWait wrapper: flush deferred OnSetup calls after Info/Decor finish.
    label('exec_wrapper')
    addr_abs(16, scratch)
    words.append(nso_asm.LDRX(17, 16, 2))  # pending_queue
    cbnz_x(17, 'exec_check')
    label('exec_original')
    words.append(int.from_bytes(bytes.fromhex(execute_prologue), 'little'))
    words.append(lambda pc: nso_asm.B(pc, execute + 4))
    label('exec_check')
    words.extend((
        nso_asm.LDRX(8, 0),
        nso_asm.LDRX(8, 8, args_offset // 8),
        nso_asm.LDRX(8, 8, 0),             # queue
        nso_asm.CMPR(8, 17),
    ))
    words.append(lambda pc: nso_asm.BEQ(pc, labels['exec_original']) | 1)  # b.ne exec_original
    words.extend((
        nso_asm.STP_PRE(29, 30, 31, -0x30),
        0x910003fd,
        nso_asm.STP(19, 20, 31, 0x10),
        nso_asm.STRX(21, 31, 4),
    ))
    words.append(lambda pc: nso_asm.BL(pc, labels['exec_original']))
    addr_abs(19, scratch)
    words.extend((
        nso_asm.STRX(31, 19, 2),           # pending_queue = 0
        nso_asm.LDRX(20, 19, 3),           # total = count
        nso_asm.STRX(31, 19, 3),           # count = 0
        nso_asm.MOVX(21, 31),              # i = 0
    ))
    label('flush_loop')
    words.append(nso_asm.CMPR(21, 20))
    words.append(lambda pc: nso_asm.BEQ(pc, labels['flush_done']) | 2)  # b.hs flush_done
    words.extend((
        nso_asm.ADDI(8, 19, 0x20),
        0xf8757900,                        # ldr x0, [x8, x21, lsl #3]
        nso_asm.ADDI(21, 21, 1),
    ))
    addr_abs(16, onsetup)
    words.append(nso_asm.BLR(16))
    words.append(lambda pc: nso_asm.B(pc, labels['flush_loop']))
    label('flush_done')
    words.extend((
        nso_asm.LDRX(21, 31, 4),
        nso_asm.LDP(19, 20, 31, 0x10),
        nso_asm.LDP_POST(29, 30, 31, 0x30),
        0xd65f03c0,
    ))

    for name, value in [('method', b'InitializeBaseSystem\0'), ('class', b'Scn.Step.Modules\0')]:
        label(name)
        value += b'\0' * (-len(value) % 4)
        words.extend(struct.unpack('<' + 'I' * (len(value) // 4), value))
    for word in words:
        ctx.emit(word(ctx.here()) if callable(word) else word)
    ctx.put(add, [nso_asm.B(add, labels['add_wrapper'])],
            'HAL Basil: complete Modules.InitializeBaseSystem before Info/Decor are added')
    ctx.put(runner, [nso_asm.B(runner, labels['runner_wrapper'])],
            'HAL Basil: track InitializeBaseSystem worker stack for deferred UiSys OnSetup')
    ctx.put(onsetup_call, [nso_asm.BL(onsetup_call, labels['onsetup_wrapper'])],
            'HAL Basil: defer UiSys.Master::OnSetup during InitializeBaseSystem until Info completes')
    ctx.put(execute, [nso_asm.B(execute, labels['exec_wrapper'])],
            'HAL Basil: flush deferred UiSys.Master::OnSetup after Info/Decor complete')


def hal_basil_initialize_base_system(ctx):
    f = ctx.found
    _hal_basil_initialize_base_system(
        ctx, f['args_offset'], f['execute_prologue'], f['add_prologue'], f['runner_prologue'], f['onsetup_call_off'],
    )
