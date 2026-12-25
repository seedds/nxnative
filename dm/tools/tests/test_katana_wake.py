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
GOT_LOCK, GOT_UNLOCK, GOT_WAIT, GOT_NOTIFY = 0x5000, 0x5008, 0x5010, 0x5018
PLT_LOCK, PLT_UNLOCK, PLT_WAIT, PLT_NOTIFY = 0x3000, 0x3010, 0x3020, 0x3030
SLOTS = {
    GOT_LOCK: '_ZNSt3__15mutex4lockEv',
    GOT_UNLOCK: '_ZNSt3__15mutex6unlockEv',
    GOT_WAIT: '_ZNSt3__118condition_variable4waitERNS_11unique_lockINS_5mutexEEE',
    GOT_NOTIFY: '_ZNSt3__118condition_variable10notify_oneEv',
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


class KatanaWorkerWakeTest(unittest.TestCase):
    def make_image(self, *, use_ldar=False, duplicate_loop=False, drop_notify_plt=False):
        img = bytearray(0x6000)
        put_plt(img, PLT_LOCK, GOT_LOCK)
        put_plt(img, PLT_UNLOCK, GOT_UNLOCK)
        put_plt(img, PLT_WAIT, GOT_WAIT)
        if not drop_notify_plt:
            put_plt(img, PLT_NOTIFY, GOT_NOTIFY)

        put_worker_loop(img, 0x400, use_ldar=use_ldar)
        if duplicate_loop:
            put_worker_loop(img, 0x600, use_ldar=use_ldar)

        # Unlocked bl notify_one caller (worker + 0xbc) -> must match
        struct.pack_into('<3I', img, 0x1000, 0x91000100 | (0xBC << 10), BL(0x1004, PLT_NOTIFY), RET)
        # Unlocked tail-call b notify_one caller -> must match
        struct.pack_into('<2I', img, 0x1100, 0x910002C0 | (0xBC << 10), B(0x1104, PLT_NOTIFY))
        # Already-locked caller -> must be skipped
        struct.pack_into('<4I', img, 0x1200, BL(0x1200, PLT_LOCK), 0x91000100 | (0xBC << 10), BL(0x1208, PLT_NOTIFY), RET)
        # Different cv offset (+0xc4) -> must be skipped
        struct.pack_into('<3I', img, 0x1300, 0x91000100 | (0xC4 << 10), BL(0x1304, PLT_NOTIFY), RET)
        return bytes(img)

    def test_matches_casal_and_ldar_loops_and_filters_callers(self):
        for use_ldar in (False, True):
            matches, plan = katana_worker_wake_sites(self.make_image(use_ldar=use_ldar), TEXT, [(0, TEXT)], SLOTS)
            self.assertEqual(matches, [(0x410, 0xB4, 0xBC)])
            self.assertIsNotNone(plan)
            plt_lock, plt_unlock, plt_notify, mu_off, cv_off, sites = plan
            self.assertEqual((plt_lock, plt_unlock, plt_notify, mu_off, cv_off), (PLT_LOCK, PLT_UNLOCK, PLT_NOTIFY, 0xB4, 0xBC))
            self.assertEqual(sites, [(0x1004, True), (0x1104, False)])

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
