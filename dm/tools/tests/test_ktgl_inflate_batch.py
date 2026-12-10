"""Verify the KTGL compressed-stream parallel inflate batching engine stub."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'dm/tools'))
import engine_patches  # noqa: E402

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
    if w == 0xd34eff1a:  # lsr x26, x24, #14
        regs[26] = (regs[24] & MASK64) >> 14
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
    if w == 0xcb1302f8:  # sub x24, x23, x19
        regs[24] = (regs[23] - regs[19]) & MASK64
        return pc + 4, flags
    if w == 0xeb1302f7:  # subs x23, x23, x19
        a, b = regs[23] & MASK64, regs[19] & MASK64
        regs[23] = (a - b) & MASK64
        return pc + 4, {'Z': regs[23] == 0, 'C': a >= b}
    raise AssertionError(f'unexpected instruction {w:#010x} at {pc:#x}')


class KtglBatchInflateTest(unittest.TestCase):
    def test_rule_registered_in_engine_patches(self):
        rules = [
            r for r in engine_patches.MATCH_STUBS['main']
            if r.get('stub') is engine_patches.ktgl_batch_inflate_tasks
        ]
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0]['size'], 0x3b8)
        self.assertEqual(
            rules[0]['fingerprints'],
            ['79a55be4347acec26cd30842488e21ede0edb52068d8f4cf06493df296c2c1dc'],
        )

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


if __name__ == '__main__':
    unittest.main()
