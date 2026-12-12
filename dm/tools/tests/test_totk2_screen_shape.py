"""Run the emitted Switch 2 screen-shape stubs on Apple silicon without a game image."""
import ctypes
import math
from pathlib import Path
import platform
import runpy
import shutil
import struct
import subprocess
import sys
import tempfile
import types
import unittest

DM = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(DM / 'tools'))
from nso_asm import ADRP  # noqa: E402

PATCH = runpy.run_path(str(DM / 'games/0400F2C0115B6001/patches.py'))
BUILD = '6fc84352f8ff29908d3e708f11be183a'
BASE, STATE = 0x4000000, 0x3c34000


def target(pc, word):
    return pc + (((word & 0x3ffffff) ^ 0x2000000) - 0x2000000) * 4


def assemble():
    words, starts, guards, caps = [], {}, {}, set()

    def put(pc, replacement, why):
        branch, = replacement
        assert branch >> 26 == 5
        starts[pc] = target(pc, branch)

    PATCH['FRAME_STEP'][BUILD](types.SimpleNamespace(
        emit=words.append, here=lambda: BASE + len(words) * 4, put=put,
        site=guards.__setitem__, state=STATE, capabilities=caps))
    return words, starts, guards, caps


class Shape(unittest.TestCase):
    def test_exact_build_and_guards(self):
        self.assertEqual(list(PATCH['FRAME_STEP']), [BUILD])
        words, starts, guards, caps = assemble()
        self.assertEqual(caps, {'SCREEN_ASPECT'})
        self.assertEqual(guards.keys(), starts.keys())
        self.assertEqual(len(starts), 10)
        for site, entry in starts.items():
            self.assertEqual(struct.pack('<I', words[(entry - BASE) // 4]).hex(), guards[site])

    @unittest.skipUnless(platform.system() == 'Darwin' and platform.machine() == 'arm64' and shutil.which('clang'),
                         'uses the native Apple silicon ABI')
    def test_native_stubs(self):
        words, starts, _, _ = assemble()
        # Supply the live registers, relocate the state page, guest math imports
        # and branches back to the game. Internal branches stay byte-for-byte.
        asm = ['.data', '.p2align 14', '.globl _state', '_state: .space 0x100', '.text']
        for site, start in starts.items():
            asm += [f'.globl _site{site:x}', f'_site{site:x}:',
                    'stp x19,x20,[sp,#-32]!', 'stp x21,x30,[sp,#16]', 'str d8,[sp,#-16]!',
                    'mov x19,x0', 'mov x20,x0', 'mov x21,#1', 'fmov s1,#0.5',
                    'ldp q5,q4,[x0,#0x80]', 'mov x11,#1920', 'mov x9,#2560']
            if site == 0x610480:
                asm += ['mov x9,x0', 'mov x8,#0']
            for pc in range(start, BASE + 4 * len(words), 4):
                w = words[(pc - BASE) // 4]
                if w == ADRP(16, pc, STATE):
                    asm.append('adrp x16,_state@PAGE')
                elif w >> 26 == 37:
                    asm.append('bl ' + {0x2c98810: '_tanf', 0x2c98820: '_atanf'}[target(pc, w)])
                elif w >> 26 == 5:
                    self.assertEqual(target(pc, w), site + 4)
                    break
                elif w == 0xd65f03c0:
                    asm.append('b 1f')
                    if pc == BASE + len(words) * 4 - 4:
                        break
                else:
                    asm.append(f'.long {w}')
            asm += ['1:', 'str x8,[x19,#0x08]', 'str x9,[x19,#0x10]', 'str x11,[x19,#0x18]',
                    'str s8,[x19,#0x20]', 'ldr d8,[sp],#16', 'ldp x21,x30,[sp,#16]',
                    'ldp x19,x20,[sp],#32', 'ret']
        with tempfile.TemporaryDirectory() as tmp:
            src, lib = Path(tmp) / 'shape.s', Path(tmp) / 'shape.dylib'
            src.write_text('\n'.join(asm) + '\n')
            subprocess.run(['clang', '-dynamiclib', src, '-o', lib], check=True)
            dll = ctypes.CDLL(str(lib))
        state = (ctypes.c_float * 64).in_dll(dll, 'state')
        buf = ctypes.create_string_buffer(512)

        def call(site, angle=0):
            fn = getattr(dll, f'site{site:x}')
            fn.restype = ctypes.c_float
            return fn(buf, ctypes.c_float(angle))

        def read(offset, fmt='f'):
            return struct.unpack_from('<' + fmt, buf, offset)[0]

        wide = 16 / 9
        for height in (0, 1200, 1344):
            h = height or 1080
            ratio, scale = 1920 / h, h / 1080
            struct.pack_into('<I', state, 0x48, height)
            state[22], state[23], state[24] = ratio, scale, 0.01
            state[29], state[32], state[33] = wide, (h - 1080) / 3, scale
            call(0xd53b3c)
            self.assertEqual(read(0x10, 'Q'), (h * 4 // 3 << 32) | 2560)
            call(0xd53b2c)
            self.assertEqual(read(0x18, 'Q'), (h << 32) | 1920)
            for width, expected in ((1920, h), (3840, 2160)):
                struct.pack_into('<II', buf, 0, width, width * 9 // 16)
                call(0x610480)
                self.assertEqual(read(8, 'Q'), (expected << 32) | width)
            for aspect in (wide, 1, ratio):
                struct.pack_into('<f', buf, 0x140, aspect)
                for angle in (0.37, 0.87, 1.23, 0.87):
                    new = call(0x6e0714, angle)
                    self.assertAlmostEqual(read(0x20), new / 2, places=6)
                    out = call(0x6e0748)
                    self.assertAlmostEqual(out, ratio if aspect == wide else aspect, places=6)
                    self.assertAlmostEqual(math.tan(new/2) * out, math.tan(angle/2) * aspect, places=6)
                    self.assertAlmostEqual(read(0x140), aspect, places=6)
            for width in (960, 400):
                struct.pack_into('<f', buf, 0x24, 1/540)
                for _ in range(2):
                    struct.pack_into('<f', buf, 0x10, 1/width)
                    call(0x37b89c)
                    self.assertAlmostEqual(read(0x24), 2/h if width == 960 else 1/540, places=8)
            call(0x7c1ff4)
            self.assertEqual(read(8), h/2)
            shift = (h - 1080) / 2
            for name, y, delta, sy in [('Pa_HeartGauge', 465, shift, 1), ('A_Align_00', -477, -shift, 1),
                                       ('N_Footer_00', -540, -shift, 1), ('A_Align_00', 0, 0, 1),
                                       ('P_BG_00', 0, 0, scale), ('P_Movie_00', 0, 0, 1)]:
                struct.pack_into('<16s', buf, 0xb0, name.encode())
                struct.pack_into('<ff', buf, 0x50, 1920, 1080)
                struct.pack_into('<fff', buf, 0x84, 1, 0, y)
                call(0x1124744)
                self.assertAlmostEqual(read(0x84), sy, places=6)
                self.assertEqual(read(0x8c), y + delta)

            parent = ctypes.create_string_buffer(256)
            struct.pack_into('<16s', buf, 0xb0, b'P_Pict_00')
            for owner, width, expected in [(b'N_In_00', 1920, scale), (b'N_In_00', 960, 1), (b'Art', 1920, 1)]:
                struct.pack_into('<16s', parent, 0xb0, owner)
                struct.pack_into('<Q', buf, 0x18, ctypes.addressof(parent))
                struct.pack_into('<f', buf, 0x50, width)
                struct.pack_into('<f', buf, 0x84, 1)
                call(0x11248d4)
                self.assertAlmostEqual(read(0x84), expected, places=6)
