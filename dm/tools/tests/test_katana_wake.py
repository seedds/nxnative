"""patch_nso.py's Katana worker-pool condvar wake synchronization (katana_worker_wake_sites), without game files."""
import ast
from pathlib import Path
import struct
from typing import Any
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nso_asm import ADRP, B, BL, NOP

tree = ast.parse((Path(__file__).resolve().parents[1] / 'patch_nso.py').read_text())
ns: dict[str, Any] = {'struct': struct}
exec(compile(ast.Module([n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'katana_worker_wake_sites'], []), 'patch_nso.py', 'exec'), ns)
katana_worker_wake_sites = ns['katana_worker_wake_sites']

RET = 0xD65F03C0
TEXT = 0x4000
GOT_LOCK, GOT_UNLOCK, GOT_WAIT, GOT_NOTIFY, GOT_NN_LOCK = 0x5000, 0x5008, 0x5010, 0x5018, 0x5020
PLT_LOCK, PLT_UNLOCK, PLT_WAIT, PLT_NOTIFY, PLT_NN_LOCK = 0x3000, 0x3010, 0x3020, 0x3030, 0x3040
SLOTS = {
    GOT_LOCK: '_ZNSt3__15mutex4lockEv',
    GOT_UNLOCK: '_ZNSt3__15mutex6unlockEv',
    GOT_WAIT: '_ZNSt3__118condition_variable4waitERNS_11unique_lockINS_5mutexEEE',
    GOT_NOTIFY: '_ZNSt3__118condition_variable10notify_oneEv',
    GOT_NN_LOCK: '_ZN2nn2os9LockMutexEPNS0_9MutexTypeE',
}


def put_plt(img, at, got):
    lo = got & 0xFFF
    words = [
        ADRP(16, at, got),
        0xF9400211 | ((lo // 8) << 10),   # ldr x17, [x16, #lo]
        0x91000210 | (lo << 10),          # add x16, x16, #lo
        0xD61F0220,                       # br x17
    ]
    struct.pack_into('<4I', img, at, *words)


def put_worker_loop(img, at, mu_off=0xB4, cv_off=0xBC, use_ldar=False):
    lock_at = at + 0x10
    wait_at = at + 0x34
    words = [
        0x910002F4 | (mu_off << 10),      # add x20, x23, #mu_off
        0x910002F5 | (cv_off << 10),      # add x21, x23, #cv_off
        0xAA1403E0,                       # mov x0, x20
        NOP,
        BL(lock_at, PLT_LOCK),
        0x9100B2EA,                       # add x10, x23, #0x2c
        0x88DFFD48 if use_ldar else 0x88E8FD5F,  # ldar w8,[x10] / casal w8,wzr,[x10]
        0x9100C2EA,                       # add x10, x23, #0x30
        0x88DFFD49 if use_ldar else 0x88E9FD5F,  # ldar w9,[x10] / casal w9,wzr,[x10]
        0x6B09011F,                       # cmp w8, w9
        0x540000A1,                       # b.ne +0x14 (past wait_at)
        0xAA1503E0,                       # mov x0, x21
        NOP,
        BL(wait_at, PLT_WAIT),
        B(at + 0x38, at + 0x14),
        0xAA1403E0,                       # mov x0, x20
        BL(at + 0x40, PLT_UNLOCK),
        RET,
    ]
    struct.pack_into(f'<{len(words)}I', img, at, *words)


def put_wake_flag_site(img, at, *, mu_off=0xB4, cv_off=0xBC, backward=False):
    """Emit Katana's WakeWorkers guard: ldrb w9,[x8,#mu-4]; cbnz w9,skip; add x0,x8,#cv; bl notify; strb wzr,[x8,#mu-4]."""
    flag_off = mu_off - 4
    ldrb = 0x39400109 | (flag_off << 10)  # ldrb w9, [x8, #flag_off]
    strb = 0x3900011F | (flag_off << 10)  # strb wzr, [x8, #flag_off]
    add_cv = 0x91000100 | (cv_off << 10)  # add x0, x8, #cv_off
    if not backward:
        # at+0: ldrb, at+4: cbnz +12 (-> at+16), at+8: add, at+12: bl notify, at+16: strb, at+20: ret
        words = [ldrb, 0x35000069, add_cv, BL(at + 12, PLT_NOTIFY), strb, RET]
        struct.pack_into(f'<{len(words)}I', img, at, *words)
        return at + 12
    # Backward latch: at+0: strb, at+4: ldrb, at+8: cbnz -8 (-> at+0), at+12: add, at+16: bl notify, at+20: b at+0
    cbnz_back = 0x35000009 | (((-2) & 0x7FFFF) << 5)
    words = [strb, ldrb, cbnz_back, add_cv, BL(at + 16, PLT_NOTIFY), B(at + 20, at)]
    struct.pack_into(f'<{len(words)}I', img, at, *words)
    return at + 16


class KatanaWorkerWakeTest(unittest.TestCase):
    def make_image(self, *, use_ldar=False, duplicate_loop=False, drop_notify_plt=False,
                   thunk_in_data=False, thunk_locked_ref=False):
        img = bytearray(0x6000)
        put_plt(img, PLT_LOCK, GOT_LOCK)
        put_plt(img, PLT_UNLOCK, GOT_UNLOCK)
        put_plt(img, PLT_WAIT, GOT_WAIT)
        put_plt(img, PLT_NN_LOCK, GOT_NN_LOCK)
        if not drop_notify_plt:
            put_plt(img, PLT_NOTIFY, GOT_NOTIFY)

        put_worker_loop(img, 0x400, use_ldar=use_ldar)
        if duplicate_loop:
            put_worker_loop(img, 0x600, use_ldar=use_ldar)

        # 0x1000: Unlocked WakeWorkers forward guard -> must match at 0x100c
        put_wake_flag_site(img, 0x1000, backward=False)
        # 0x1040: Unlocked WakeWorkers backward latch -> must match at 0x1050
        put_wake_flag_site(img, 0x1040, backward=True)

        # 0x1100: Unlocked direct queue-atomic producer (with predecessor branch to wake block)
        #         and adrp+add reference to tiny wake thunk at 0x1180 -> must match at 0x1130
        prod = [
            ADRP(17, 0x1100, 0x1180),
            0x91000231 | (0x180 << 10),         # 0x1104: add x17, x17, #0x180 (&thunk)
            0x9100B2C8,                         # 0x1108: add x8, x22, #0x2c (head)
            0x88E8FD1F,                         # 0x110c: casal w8, wzr, [x8]
            0x9100C2C8,                         # 0x1110: add x8, x22, #0x30 (tail)
            0x88EAFD09,                         # 0x1114: casal w10, w9, [x8]
            0x54000041,                         # 0x1118: b.ne +8 (0x1120)
            0x54000081,                         # 0x111c: b.ne +16 (-> 0x112c wake block)
            RET,                                # 0x1120: early return
            NOP,                                # 0x1124
            B(0x1128, 0x1120),                  # 0x1128: barrier before cold wake block
            0x910002C0 | (0xBC << 10),          # 0x112c: add x0, x22, #0xbc
            BL(0x1130, PLT_NOTIFY),             # 0x1130: bl notify_one -> MUST MATCH
            RET,                                # 0x1134
        ]
        struct.pack_into(f'<{len(prod)}I', img, 0x1100, *prod)

        # 0x1180: Tiny tail-call wake thunk referenced by 0x1100 -> must match at 0x118c
        thunk = [
            0xF9401C08,                         # 0x1180: ldr x8, [x0, #0x38]
            0xB4000068,                         # 0x1184: cbz x8, +12 (0x1190)
            0x91000100 | (0xBC << 10),          # 0x1188: add x0, x8, #0xbc
            B(0x118C, PLT_NOTIFY),              # 0x118c: b notify_one -> MUST MATCH (unless rejected)
            RET,                                # 0x1190
        ]
        struct.pack_into(f'<{len(thunk)}I', img, 0x1180, *thunk)
        if thunk_in_data:
            struct.pack_into('<Q', img, 0x4800, 0x1180)
        if thunk_locked_ref:
            bad_ref = [
                BL(0x11C0, PLT_LOCK),
                ADRP(17, 0x11C4, 0x1180),
                0x91000231 | (0x180 << 10),
                RET,
            ]
            struct.pack_into(f'<{len(bad_ref)}I', img, 0x11C0, *bad_ref)

        # 0x1200: Already-locked caller (>80 bytes / 25 instructions away from notify_one!) -> MUST SKIP
        far_locked = [BL(0x1200, PLT_LOCK)] + [NOP] * 25
        struct.pack_into(f'<{len(far_locked)}I', img, 0x1200, *far_locked)
        put_wake_flag_site(img, 0x1200 + len(far_locked) * 4, backward=False)

        # 0x1300: Already-locked caller with an early RET before notify_one -> MUST SKIP
        early_ret_locked = [BL(0x1300, PLT_LOCK), RET]
        struct.pack_into(f'<{len(early_ret_locked)}I', img, 0x1300, *early_ret_locked)
        put_wake_flag_site(img, 0x1308, backward=False)

        # 0x1380: Caller holding nn::os::LockMutex -> MUST SKIP
        struct.pack_into('<I', img, 0x1380, BL(0x1380, PLT_NN_LOCK))
        put_wake_flag_site(img, 0x1384, backward=False)

        # 0x1400: Unrelated receiver (bare add x0, x8, #0xbc; bl notify_one, no worker identity) -> MUST SKIP
        struct.pack_into('<3I', img, 0x1400, 0x91000100 | (0xBC << 10), BL(0x1404, PLT_NOTIFY), RET)

        # 0x1440: Unrelated tail-call receiver (no worker identity, unreferenced) -> MUST SKIP
        struct.pack_into('<2I', img, 0x1440, 0x910002C0 | (0xBC << 10), B(0x1444, PLT_NOTIFY))

        # 0x1480: Different cv offset (+0xc4) even with flag guard -> MUST SKIP
        put_wake_flag_site(img, 0x1480, mu_off=0xB4, cv_off=0xC4, backward=False)

        return bytes(img)

    def test_matches_casal_and_ldar_loops_and_filters_callers(self):
        for use_ldar in (False, True):
            matches, plan = katana_worker_wake_sites(self.make_image(use_ldar=use_ldar), TEXT, [(0, TEXT)], SLOTS)
            self.assertEqual(matches, [(0x410, 0xB4, 0xBC)])
            self.assertIsNotNone(plan)
            plt_lock, plt_unlock, plt_notify, mu_off, cv_off, sites = plan
            self.assertEqual((plt_lock, plt_unlock, plt_notify, mu_off, cv_off), (PLT_LOCK, PLT_UNLOCK, PLT_NOTIFY, 0xB4, 0xBC))
            self.assertEqual(sites, [(0x100C, True), (0x1050, True), (0x1130, True), (0x118C, False)])

    def test_far_lock_early_ret_and_fde_boundaries_prevent_deadlock(self):
        img = self.make_image()
        # Explicit FDE table covering the far-locked function and the wake-flag function
        fdes = [
            (0x400, 0x448),
            (0x1000, 0x1018),
            (0x1040, 0x1058),
            (0x1100, 0x1138),
            (0x1180, 0x1194),
            (0x1200, 0x1280),
            (0x1300, 0x1320),
            (0x1380, 0x139C),
            (0x1400, 0x140C),
            (0x1440, 0x1448),
            (0x1480, 0x1498),
        ]
        _, plan = katana_worker_wake_sites(img, TEXT, [(0, TEXT)], SLOTS, fdes=fdes)
        self.assertIsNotNone(plan)
        self.assertEqual(plan[5], [(0x100C, True), (0x1050, True), (0x1130, True), (0x118C, False)])

    def test_thunk_rejected_when_in_data_or_referenced_from_locked_fn(self):
        _, plan_data = katana_worker_wake_sites(self.make_image(thunk_in_data=True), TEXT, [(0, TEXT)], SLOTS)
        self.assertIsNotNone(plan_data)
        self.assertNotIn((0x118C, False), plan_data[5])

        _, plan_locked = katana_worker_wake_sites(self.make_image(thunk_locked_ref=True), TEXT, [(0, TEXT)], SLOTS)
        self.assertIsNotNone(plan_locked)
        self.assertNotIn((0x118C, False), plan_locked[5])

    def test_duplicate_worker_loop_fails_closed(self):
        matches, plan = katana_worker_wake_sites(self.make_image(duplicate_loop=True), TEXT, [(0, TEXT)], SLOTS)
        self.assertEqual(len(matches), 2)
        self.assertIsNone(plan)

    def test_missing_plt_returns_none(self):
        matches, plan = katana_worker_wake_sites(self.make_image(drop_notify_plt=True), TEXT, [(0, TEXT)], SLOTS)
        self.assertEqual(matches, [])
        self.assertIsNone(plan)


if __name__ == '__main__':
    unittest.main()
