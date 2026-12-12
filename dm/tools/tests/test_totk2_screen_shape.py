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
        self.assertEqual(len(starts), 18)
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
            if site == 0x6c23f4:
                asm += ['stp d9,d10,[sp,#-16]!']
            if site == 0x610480:
                asm += ['mov x9,x0', 'mov x8,#0']
            if site in (0x8c96d0, 0x1120be8, 0x6c2b80):
                asm += ['mov x8,x0']
            if site in (0x28615c, 0x6c2440, 0x6c2ddc):
                asm += ['mov x9,x0']
            if site == 0x7d5cd0:
                asm += ['sub sp,sp,#16', 'add x4,x0,#0x40', 'add x5,x0,#0x48']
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
            if site == 0x8c96d0:
                asm += ['str x0,[x19,#0x30]']
            if site == 0x6c23f4:
                asm += ['fmov s0,s9', 'str s10,[x19,#0x38]', 'ldp d9,d10,[sp],#16']
            if site == 0x28615c:
                asm += ['fmov s0,s2']
            if site in (0x6c2440, 0x6c2ddc):
                asm += ['fmov s0,s4']
            if site == 0x6c2b80:
                asm += ['fmov s0,s16']
            if site == 0x7d5cd0:
                asm += ['ldr d0,[x5]', 'str d0,[x19,#0x50]', 'add sp,sp,#16']
            asm += ['1:', 'str x8,[x19,#0x08]', 'str x9,[x19,#0x10]', 'str x11,[x19,#0x18]',
                    'str s8,[x19,#0x20]', 'ldr d8,[sp],#16', 'ldp x21,x30,[sp,#16]',
                    'ldp x19,x20,[sp],#32', 'ret']
        with tempfile.TemporaryDirectory() as tmp:
            src, lib = Path(tmp) / 'shape.s', Path(tmp) / 'shape.dylib'
            src.write_text('\n'.join(asm) + '\n')
            subprocess.run(['clang', '-dynamiclib', src, '-o', lib], check=True)
            dll = ctypes.CDLL(str(lib))
        state = (ctypes.c_float * 64).in_dll(dll, 'state')
        buf = ctypes.create_string_buffer(4096)

        def call(site, angle: float = 0.0):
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
            angle = math.radians(30)
            struct.pack_into('<f', buf, 0xc50, angle)
            struct.pack_into('<f', buf, 0xb0, wide)
            for _ in range(3):
                new = call(0x8c96d0)
                self.assertEqual(read(0x30, 'Q'), ctypes.addressof(buf))
                self.assertAlmostEqual(read(0xb0), ratio, places=6)
                self.assertAlmostEqual(math.tan(new / 2) * ratio, math.tan(angle / 2) * wide, places=6)
                self.assertAlmostEqual(read(0xc50), angle)
            for kind, pixels in ((0, 288), (1, 288), (2, 288), (1, 720)):
                struct.pack_into('<I', buf, 0x460, kind)
                struct.pack_into('<f', buf, 0x2b4, pixels)
                struct.pack_into('<4f', buf, 0x40, 0.4, 0.4, 0, 0)
                call(0x7d5cd0)
                k = scale if kind < 2 and pixels == 288 else 1
                self.assertAlmostEqual(read(0x40), 0.4)
                self.assertAlmostEqual(read(0x44), 0.4 * k)
                self.assertEqual(read(0x48, 'Q'), 0)
                self.assertEqual(read(0x50), 0)
                self.assertAlmostEqual(read(0x54), (1 - k) * pixels / 2, places=4)
            for width, rows in ((1920, 1080), (1280, 1080), (1920, 1200)):
                struct.pack_into('<ff', buf, 0x28, width, rows)
                for site in (0x28615c, 0x1120be8, 0x6c2440, 0x6c2ddc, 0x6c2b80):
                    self.assertEqual(call(site), h if (width, rows) == (1920, 1080) else rows)
                    self.assertEqual(read(0x2c), rows)
                    self.assertEqual(read(0x18, 'Q'), 1920)
            # Opening another dialog must neither crop the first nor change
            # the authored capture pane. Smaller masks keep their own sizes.
            for width, rows in ((1920, 1080), (1920, 1200), (1280, 1080), (720, 450), (780, 60)):
                struct.pack_into('<ff', buf, 0x50, width, rows)
                for _ in range(2):
                    self.assertEqual(call(0x6c23f4), h if (width, rows) == (1920, 1080) else rows)
                    self.assertEqual(read(0x38), width)
                    self.assertEqual(struct.unpack_from('<ff', buf, 0x50), (width, rows))
            for width in (960, 400):
                struct.pack_into('<f', buf, 0x24, 1/540)
                for _ in range(2):
                    struct.pack_into('<f', buf, 0x10, 1/width)
                    call(0x37b89c)
                    self.assertAlmostEqual(read(0x24), 2/h if width == 960 else 1/540, places=8)
            call(0x7c1ff4)
            self.assertEqual(read(8), h/2)
            shift = (h - 1080) / 2
            slide = (540, 539.4375, 537.96875, 535.890625, 533.5, 531.109375, 529.03125, 527.5625, 527)
            for name, width, rows, y, delta, sy in [
                ('Pa_HeartGauge_00', 642, 403, 465, shift, 1),
                ('Pa_HeartGauge_00', 642, 403, 478, shift, 1),
                ('N_HeartPos_00', 30, 30, 0, shift, 1),
                ('A_Align_00', 1500, 70, -477, -shift, 1),
                ('A_Align_00', 1500, 70, 0, 0, 1),
                ('N_Footer_00', 30, 40, -540, -shift, 1),
                *(('N_Header_00', 30, 40, y, shift, 1) for y in (*slide, *reversed(slide))),
                ('N_Header_00', 30, 60, 527, 0, 1),
                ('N_Header_00x', 30, 40, 527, 0, 1),
                ('N_Slide_00', 45, 60, 0, shift, 1),
                ('N_Slide_01', 45, 60, 0, 0, 1),
                ('N_DisplayPlayerStatus_00', 60, 60, 0, shift, 1),
                ('N_DisplayPlayerStatus_01', 60, 60, 0, 0, 1),
                ('Pa_ActionWindow_00', 1844, 988, 0, 0, 1),
                ('N_DisplayArea_00', 982, 936, 26, shift, 1),
                ('N_Info_00', 50, 60, 0, -shift, 1),
                ('W_BaseFB_00', 898, 984, 0, 0, scale),
                ('W_BaseLine_00', 894, 1067, 0, 0, scale),
                ('P_SystemBG_00', 1920, 1080, 0, 0, scale),
                ('P_BG_00', 1920, 1080, 0, 0, scale),
                ('P_Movie_00', 1920, 1080, 0, 0, 1),
            ]:
                name_bytes = (name.encode() + b'\0').ljust(24, b'\xa5')
                struct.pack_into('<24s', buf, 0xb0, name_bytes)
                struct.pack_into('<ff', buf, 0x50, width, rows)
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
                struct.pack_into('<f', buf, 0x54, 1080)
                struct.pack_into('<f', buf, 0x84, 1)
                call(0x11248d4)
                self.assertAlmostEqual(read(0x84), expected, places=6)
