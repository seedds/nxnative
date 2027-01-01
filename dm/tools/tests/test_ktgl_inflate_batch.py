"""Verify the KTGL compressed-stream parallel inflate batching engine stub."""
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'dm/tools'))
import engine_patches  # noqa: E402
import nso_asm  # noqa: E402
import nso_match  # noqa: E402

BASE = 0x100000
PATCH = 0x110000
CAP_SITE = BASE + 0x84
LOOP_ENTRY = BASE + 0x140
NEXT_SITE = BASE + 0x2a0
STOP_CAP = BASE + 0x88
STOP_DONE = BASE + 0x2a4
MASK64 = (1 << 64) - 1


def _emit_stub():
    orig = {
        CAP_SITE: bytes.fromhex('1aff4ed3'),
        LOOP_ENTRY: bytes.fromhex('981a60f9'),
        NEXT_SITE: bytes.fromhex('f70213eb'),
    }
    words = []
    puts = {}

    def check_site(address, expected):
        if orig.get(address) != bytes.fromhex(expected):
            raise AssertionError(f'mismatch at {address:#x}')

    def put_site(address, instructions, reason):
        puts[address] = (list(instructions), reason)

    ctx = SimpleNamespace(
        base=BASE,
        here=lambda: PATCH + 4 * len(words),
        emit=words.append,
        site=check_site,
        put=put_site,
    )
    engine_patches.ktgl_batch_inflate_tasks(ctx)
    return words, puts


def _sign_extend(value, bits):
    return value - (1 << bits) if value & (1 << (bits - 1)) else value


def _step_arm64(mem, regs, flags, pc):
    """Execute one instruction from the small AArch64 subset emitted by ktgl_batch_inflate_tasks."""
    w = mem[pc]
    if (w & 0xfc000000) == 0x14000000:  # b target
        return pc + _sign_extend(w & 0x3ffffff, 26) * 4, flags
    if (w & 0xff00001f) == 0x54000009:  # b.ls target (C == 0 or Z == 1)
        off = _sign_extend((w >> 5) & 0x7ffff, 19) * 4
        return (pc + off if (not flags['C'] or flags['Z']) else pc + 4), flags
    if (w & 0xff000000) == 0xb4000000:  # cbz xt, target
        rt = w & 0x1f
        off = _sign_extend((w >> 5) & 0x7ffff, 19) * 4
        return (pc + off if regs[rt] == 0 else pc + 4), flags
    if (w & 0xfffffc00) == 0xd34efc00:  # lsr xd, xn, #14
        rd, rn = w & 0x1f, (w >> 5) & 0x1f
        regs[rd] = (regs[rn] & MASK64) >> 14
        return pc + 4, flags
    if (w & 0xffc0001f) == 0xf100001f:  # cmp xn, #imm12
        rn = (w >> 5) & 0x1f
        imm = (w >> 10) & 0xfff
        a = regs[rn] & MASK64
        res = (a - imm) & MASK64
        return pc + 4, {'Z': res == 0, 'C': a >= imm}
    if (w & 0xffe00000) == 0x52800000:  # movz wd, #imm16
        rd = w & 0x1f
        regs[rd] = (w >> 5) & 0xffff
        return pc + 4, flags
    if (w & 0xffe0fc00) == 0xcb000000:  # sub xd, xn, xm
        rd, rn, rm = w & 0x1f, (w >> 5) & 0x1f, (w >> 16) & 0x1f
        regs[rd] = (regs[rn] - regs[rm]) & MASK64
        return pc + 4, flags
    if (w & 0xffe0fc00) == 0xeb000000:  # subs xd, xn, xm
        rd, rn, rm = w & 0x1f, (w >> 5) & 0x1f, (w >> 16) & 0x1f
        a, b = regs[rn] & MASK64, regs[rm] & MASK64
        regs[rd] = (a - b) & MASK64
        return pc + 4, {'Z': regs[rd] == 0, 'C': a >= b}
    raise AssertionError(f'unexpected instruction {w:#010x} at {pc:#x}')


def _bcond_rel(from_i, to_i, cond):
    return 0x54000000 | (((to_i - from_i) & 0x7ffff) << 5) | cond


def _cbz_w_rel(from_i, to_i, rt):
    return 0x34000000 | (((to_i - from_i) & 0x7ffff) << 5) | rt


def _build_synthetic_reader(
    *,
    r_chunks=26,
    r_rem=24,
    r_total=23,
    r_done=19,
    r_self=20,
    r_sync=24,
    r_idx=25,
    sync_off=0x4030,
    cnt_off=0x34,
    pad_before_cap=0,
    pad_before_loop=0,
    use_llsc=False,
    add_udiv=False,
    variable_stride=False,
    flag_read_after_cap=False,
    clobber_total=False,
    clobber_sp=False,
    rem_live_at_loop=False,
    chunks_live_after_next=False,
    rem_live_after_next=False,
):
    """Build a synthetic ARM64 KTGL compressed-stream reader function for locator tests."""
    nop = 0xd503201f
    words = []
    # Prologue + setup: mov xSelf, x0; mov xTotal, x3; subs xRem, x3, xDone
    words.extend((
        0xaa0003e0 | r_self,                                   # mov xSelf, x0
        0xaa0303e0 | r_total,                                  # mov xTotal, x3
        0xeb000000 | (r_done << 16) | (3 << 5) | r_rem,        # subs xRem, x3, xDone
    ))
    words.extend([nop] * pad_before_cap)

    cap_i = len(words)
    words.append(0xd34efc00 | (r_rem << 5) | r_chunks)         # lsr xChunks, xRem, #14
    if flag_read_after_cap:
        words.append(0x9a800008)                               # csel x8, x0, x0, eq (reads NZCV!)
    else:
        words.append(nop)
    cbz_i = len(words)
    words.append(0)                                            # cbz wChunks, next_i (patched below)
    words.append(0x7100041f | (r_chunks << 5))                 # cmp wChunks, #1
    bne_loop_i = len(words)
    words.append(0)                                            # b.ne loop_i (patched below)

    # Single-chunk path placeholder
    words.extend([nop] * (3 + pad_before_loop))
    b_single_done_i = len(words)
    words.append(0)                                            # b ret_i

    # Parallel dispatch entry
    loop_i = len(words)
    if rem_live_at_loop:
        words.append(0xaa0003e8 | (r_rem << 16))               # mov x8, xRem (reads xRem before overwrite!)
    words.append(0xf9400000 | ((sync_off // 8) << 10) | (r_self << 5) | r_sync)  # ldr xSync, [xSelf, #sync_off]
    words.append(0x11000400 | (r_chunks << 5) | 8)             # add w8, wChunks, #1
    words.append(0x2a1f03e0 | r_idx)                           # mov wIdx, wzr
    words.append(0x91000000 | (cnt_off << 10) | (r_sync << 5) | 9)  # add x9, xSync, #cnt_off
    if use_llsc:
        words.append(0x885ffd2a)                               # ldaxr w10, [x9]
        words.append(0x880afd28)                               # stlxr w10, w8, [x9]
    else:
        words.append(0xb8e88128)                               # swpal w8, w8, [x9]
    if add_udiv:
        words.append(0x1ac90908)                               # udiv w8, w8, w9
    if clobber_total:
        words.append(0x91000400 | (r_total << 5) | r_total)    # add xTotal, xTotal, #1
    if clobber_sp:
        words.append(0xd10043ff)                               # sub sp, sp, #0x10

    disp_body_i = len(words)
    words.append(0xf9400000 | (r_self << 5) | 8)               # ldr x8, [xSelf]
    words.append(0xf9402000 | (8 << 5) | 8)                    # ldr x8, [x8, #0x40]
    words.append(0xd63f0100)                                   # blr x8
    if variable_stride:
        words.append(0x8b003800 | (r_chunks << 16) | (r_done << 5) | r_done)  # add xDone, xDone, xChunks, lsl #14
    else:
        words.append(0x91401000 | (r_done << 5) | r_done)      # add xDone, xDone, #4, lsl #12
    words.append(0x11000400 | (r_idx << 5) | r_idx)            # add wIdx, wIdx, #1
    words.append(0x6b00001f | (r_chunks << 16) | (r_idx << 5)) # cmp wIdx, wChunks
    words.append(_bcond_rel(len(words), disp_body_i, 1))       # b.ne disp_body

    # Drain loop
    words.append(0x91000000 | (cnt_off << 10) | (r_sync << 5) | 10)  # add x10, xSync, #cnt_off
    words.append(nso_asm.BL(len(words) * 4, (len(words) + 40) * 4))  # bl steal_helper
    words.append(0xb8e80148)                                   # ldaddal w8, w8, [x10]

    next_i = len(words)
    words.append(0xeb000000 | (r_done << 16) | (r_total << 5) | r_total)  # subs xTotal, xTotal, xDone
    bhi_tail_i = len(words)
    words.append(0)                                            # b.hi tail_i
    b_done_i = len(words)
    words.append(0)                                            # b ret_i

    tail_i = len(words)
    if rem_live_after_next:
        words.append(0xaa0003e8 | (r_rem << 16))               # mov x8, xRem (reads xRem!)
    elif chunks_live_after_next:
        words.append(0xaa0003e8 | (r_chunks << 16))            # mov x8, xChunks (reads xChunks!)
    else:
        words.append(0x52800000 | r_rem)                       # mov wRem, #0 (overwrites)
        words.append(0x52800000 | r_chunks)                    # mov wChunks, #0 (overwrites)

    ret_i = len(words)
    words.append(0xd65f03c0)                                   # ret

    words[cbz_i] = _cbz_w_rel(cbz_i, next_i, r_chunks)
    words[bne_loop_i] = _bcond_rel(bne_loop_i, loop_i, 1)
    words[b_single_done_i] = nso_asm.B(b_single_done_i * 4, ret_i * 4)
    words[bhi_tail_i] = _bcond_rel(bhi_tail_i, tail_i, 8)      # b.hi
    words[b_done_i] = nso_asm.B(b_done_i * 4, ret_i * 4)
    return words, {'cap_off': cap_i * 4, 'loop_off': loop_i * 4, 'next_off': next_i * 4}


def _make_synthetic_image(fn_word_lists):
    from capstone import CS_ARCH_ARM64, CS_MODE_ARM, Cs
    raw = bytearray()
    funcs = {}
    for words in fn_word_lists:
        start = len(raw)
        for w in words:
            raw += struct.pack('<I', w)
        funcs[start] = len(raw)
    # Add a small helper stub function for drain bl targets.
    helper_start = len(raw)
    raw += struct.pack('<I', 0xd65f03c0) * 64
    funcs[helper_start] = len(raw)
    md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
    md.detail = True
    data = bytes(raw)
    return SimpleNamespace(
        image=data,
        text_end=len(data),
        functions=funcs,
        md=md,
        text=memoryview(data).cast('I'),
    )


class KtglBatchInflateTest(unittest.TestCase):
    def test_rule_registered_in_engine_patches(self):
        rules = [
            r for r in engine_patches.MATCH_STUBS['main']
            if r.get('stub') is engine_patches.ktgl_batch_inflate_tasks
        ]
        self.assertEqual(len(rules), 1)
        self.assertIs(rules[0]['locate'], engine_patches._locate_ktgl_batch_inflate_tasks)
        self.assertNotIn('fingerprints', rules[0])
        self.assertTrue(rules[0]['reviewed'])

    def test_site_assertions_reject_wrong_bytes(self):
        for bad_site in (CAP_SITE, LOOP_ENTRY, NEXT_SITE):
            with self.subTest(bad_site=hex(bad_site)):
                orig = {
                    CAP_SITE: bytes.fromhex('1aff4ed3'),
                    LOOP_ENTRY: bytes.fromhex('981a60f9'),
                    NEXT_SITE: bytes.fromhex('f70213eb'),
                }
                orig[bad_site] = b'\x1f\x20\x03\xd5'
                ctx = SimpleNamespace(
                    base=BASE,
                    here=lambda: PATCH,
                    emit=lambda w: None,
                    site=lambda a, exp, o=orig: self.assertEqual(o.get(a), bytes.fromhex(exp)),
                    put=lambda a, insns, why: None,
                )
                with self.assertRaises(AssertionError):
                    engine_patches.ktgl_batch_inflate_tasks(ctx)

    def test_emitted_sites_and_batches_across_boundaries(self):
        words, puts = _emit_stub()
        self.assertEqual(len(words), 14)
        self.assertEqual(set(puts.keys()), {CAP_SITE, NEXT_SITE})
        mem = {PATCH + 4 * i: w for i, w in enumerate(words)}
        for addr, (insns, _) in puts.items():
            self.assertEqual(len(insns), 1)
            mem[addr] = insns[0]

        def run_until(pc, stops, regs, flags):
            for _ in range(32):
                pc, flags = _step_arm64(mem, regs, flags, pc)
                if pc in stops:
                    return pc, flags
            self.fail(f'stub did not reach {stops} (stuck at {pc:#x})')

        cases = [
            # (initial x19, total x23, expected parallel batches, expected tail x23)
            (0, 0x100, [], 0x100),
            (0x20, 0x4020, [1], 0),
            (0, 512 * 0x4000, [512], 0),
            (0x10, 512 * 0x4000 + 0x70, [512], 0x60),
            (0, 1025 * 0x4000 + 0x1234, [512, 512, 1], 0x1234),
            # 152.9 MB shader archive from Hyrule Warriors: Age of Imprisonment
            (0, 0x91cb548, [512] * 18 + [114], 0x3548),
        ]

        for init_x19, total_x23, want_batches, want_tail in cases:
            with self.subTest(init_x19=hex(init_x19), total_x23=hex(total_x23)):
                regs = {19: init_x19, 23: total_x23, 24: total_x23 - init_x19, 26: 0}
                flags = {'Z': False, 'C': False}

                pc, flags = run_until(CAP_SITE, {STOP_CAP}, regs, flags)
                self.assertEqual(pc, STOP_CAP)
                first_batch = regs[26]

                batches = []
                if first_batch == 0:
                    pc, flags = run_until(NEXT_SITE, {STOP_DONE, LOOP_ENTRY}, regs, flags)
                    self.assertEqual(pc, STOP_DONE)
                else:
                    batches.append(first_batch)
                    regs[19] += first_batch * 0x4000
                    while True:
                        pc, flags = run_until(NEXT_SITE, {STOP_DONE, LOOP_ENTRY}, regs, flags)
                        if pc == STOP_DONE:
                            break
                        self.assertEqual(pc, LOOP_ENTRY)
                        b = regs[26]
                        self.assertGreater(b, 0)
                        self.assertLessEqual(b, 512)
                        batches.append(b)
                        regs[19] += b * 0x4000

                self.assertEqual(batches, want_batches)
                self.assertEqual(regs[23], want_tail)
                # b.hi after next_site checks C == 1 and Z == 0
                self.assertEqual(flags['C'] and not flags['Z'], want_tail > 0)

    def test_structural_locator_matches_shifted_and_reallocated_variants(self):
        for label, kw in (
            ('canonical', {}),
            ('reallocated_llsc_shifted', {
                'r_chunks': 25, 'r_rem': 22, 'r_total': 21, 'r_done': 20, 'r_self': 19, 'r_sync': 22, 'r_idx': 27,
                'sync_off': 0x4038, 'cnt_off': 0x40, 'pad_before_cap': 5, 'pad_before_loop': 7, 'use_llsc': True,
            }),
        ):
            with self.subTest(variant=label):
                words, offs = _build_synthetic_reader(**kw)
                img = _make_synthetic_image([words])
                start, found = engine_patches._locate_ktgl_batch_inflate_tasks(img)
                self.assertEqual(start, 0)
                self.assertEqual(found['cap_off'], offs['cap_off'])
                self.assertEqual(found['loop_off'], offs['loop_off'])
                self.assertEqual(found['next_off'], offs['next_off'])
                self.assertEqual(found['r_chunks'], kw.get('r_chunks', 26))
                self.assertEqual(found['r_rem'], kw.get('r_rem', 24))
                self.assertEqual(found['r_total'], kw.get('r_total', 23))
                self.assertEqual(found['r_done'], kw.get('r_done', 19))

                # Emit stub with discovered layout and replay a multi-batch read on the reallocated registers.
                emitted, puts = [], {}
                cap_site = BASE + found['cap_off']
                loop_entry = BASE + found['loop_off']
                next_site = BASE + found['next_off']
                orig = {
                    cap_site: struct.pack('<I', words[found['cap_off'] // 4]),
                    loop_entry: struct.pack('<I', words[found['loop_off'] // 4]),
                    next_site: struct.pack('<I', words[found['next_off'] // 4]),
                }
                ctx = SimpleNamespace(
                    base=BASE, found=found, here=lambda e=emitted: PATCH + 4 * len(e), emit=emitted.append,
                    site=lambda a, exp, o=orig: self.assertEqual(o.get(a), bytes.fromhex(exp)),
                    put=lambda a, insns, why, p=puts: p.__setitem__(a, list(insns)),
                )
                engine_patches.ktgl_batch_inflate_tasks(ctx)
                self.assertEqual(len(emitted), 14)
                mem = {PATCH + 4 * i: w for i, w in enumerate(emitted)}
                for addr, insns in puts.items():
                    mem[addr] = insns[0]
                rc, rr, rt, rd = found['r_chunks'], found['r_rem'], found['r_total'], found['r_done']
                regs = {rd: 0, rt: 1025 * 0x4000 + 0x200, rr: 1025 * 0x4000 + 0x200, rc: 0}
                flags = {'Z': False, 'C': False}
                pc = cap_site
                for _ in range(16):
                    pc, flags = _step_arm64(mem, regs, flags, pc)
                    if pc == cap_site + 4:
                        break
                self.assertEqual(pc, cap_site + 4)
                batches = [regs[rc]]
                regs[rd] += regs[rc] * 0x4000
                while True:
                    pc = next_site
                    for _ in range(16):
                        pc, flags = _step_arm64(mem, regs, flags, pc)
                        if pc in (next_site + 4, loop_entry):
                            break
                    if pc == next_site + 4:
                        break
                    self.assertEqual(pc, loop_entry)
                    batches.append(regs[rc])
                    regs[rd] += regs[rc] * 0x4000
                self.assertEqual(batches, [512, 512, 1])
                self.assertEqual(regs[rt], 0x200)

    def test_structural_locator_fails_closed_on_broken_invariants(self):
        broken = (
            ('already_batched_udiv', {'add_udiv': True}),
            ('variable_stride', {'variable_stride': True}),
            ('flag_read_after_cap', {'flag_read_after_cap': True}),
            ('clobber_total', {'clobber_total': True}),
            ('clobber_sp', {'clobber_sp': True}),
            ('rem_live_at_loop', {'rem_live_at_loop': True}),
            ('chunks_live_after_next', {'chunks_live_after_next': True}),
            ('rem_live_after_next', {'rem_live_after_next': True}),
        )
        for label, kw in broken:
            with self.subTest(broken=label):
                words, _ = _build_synthetic_reader(**kw)
                img = _make_synthetic_image([words])
                with self.assertRaises(nso_match.MatchError):
                    engine_patches._locate_ktgl_batch_inflate_tasks(img)

        # Ambiguous duplicate functions fail closed too.
        w1, _ = _build_synthetic_reader()
        w2, _ = _build_synthetic_reader(pad_before_cap=2)
        dup_img = _make_synthetic_image([w1, w2])
        with self.assertRaises(nso_match.MatchError):
            engine_patches._locate_ktgl_batch_inflate_tasks(dup_img)


if __name__ == '__main__':
    unittest.main()
