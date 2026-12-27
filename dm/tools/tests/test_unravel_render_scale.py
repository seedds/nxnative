"""Unravel TWO's render-scale stubs (dm/games/0100E5D00CC0C000/patches.py): structural locator tests and native ARM64 execution of both the 3D GBuffer scaler and the NVN RT pool
size stub against a state page on an arm64 Mac. No game files needed; native execution skipped where arm64 code cannot run."""
import ctypes
import importlib.util
import math
import platform
import struct
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools'))
import nso_match   # noqa: E402

NATIVE = sys.platform == 'darwin' and platform.machine() == 'arm64'
HAS_CAPSTONE = importlib.util.find_spec('capstone') is not None
RET = 0xd65f03c0
MOV_X16_X1 = 0xaa0103f0


def load_patches():
    spec = importlib.util.spec_from_file_location('unravel_patches', REPO / 'dm/games/0100E5D00CC0C000/patches.py')
    assert spec is not None and spec.loader is not None
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def pack_words(words):
    return b''.join(struct.pack('<I', w) for w in words)


@unittest.skipUnless(HAS_CAPSTONE, 'requires capstone for nso_match register analysis')
class LocateRenderScale(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p = load_patches()

    def _synthetic_image(self, *, dup_gbuf=False, dup_pool=False, clobber_v16=False):
        # Two minimal functions: fn0 (GBuffer selector) and fn1 (RT pool alloc), each wrapped in stp/ret.
        fn0 = [
            0xa9bf7bfd,   # stp x29, x30, [sp, #-16]!
            0xf110e2bf,   # cmp x21, #0x438
            0x52804b08,   # mov w8, #0x258
            0x52807089,   # mov w9, #0x384
            0x9a880135,   # csel x21, x9, x8, eq
            0x52808548,   # mov w8, #0x42a
            0x5280b409,   # mov w9, #0x5a0
            0x9a880136,   # csel x22, x9, x8, eq
            0xa8c17bfd,   # ldp x29, x30, [sp], #16
            RET,
        ]
        if clobber_v16:
            fn0.insert(1, 0x1e2e1010)   # fmov s16, #1.0
        fn1 = [
            0xa9bf7bfd,   # stp x29, x30, [sp, #-16]!
            0x320607e8,   # mov w8, #0xc000000
            0x320607e0,   # mov w0, #0xc000000
            0x321403e1,   # mov w1, #0x1000
            0xa8c17bfd,   # ldp x29, x30, [sp], #16
            RET,
        ]
        body = list(fn0) + (list(fn0) if dup_gbuf else []) + list(fn1) + (list(fn1) if dup_pool else [])
        raw = pack_words(body)
        fns = {}
        off = 0
        for part in [fn0] + ([fn0] if dup_gbuf else []) + [fn1] + ([fn1] if dup_pool else []):
            fns[off] = off + 4 * len(part)
            off += 4 * len(part)
        import capstone
        img = object.__new__(nso_match.Image)
        img.image = raw
        img._text = memoryview(raw).cast('I')
        img.text_end = len(raw)
        img.functions = fns
        img.md = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_ARM)
        img.md.detail = True
        return img

    def test_unique_match(self):
        img = self._synthetic_image()
        start, found = self.p.locate_render_scale(img)
        self.assertEqual(start, 0)
        self.assertEqual(found['w_reg'], 22)
        self.assertEqual(found['h_reg'], 21)
        self.assertEqual(found['pool_reg'], 8)
        self.assertEqual(found['gbuf_off'], 28)

    def test_rejects_duplicate_gbuf(self):
        with self.assertRaises(nso_match.MatchError):
            self.p.locate_render_scale(self._synthetic_image(dup_gbuf=True))

    def test_rejects_duplicate_pool(self):
        with self.assertRaises(nso_match.MatchError):
            self.p.locate_render_scale(self._synthetic_image(dup_pool=True))

    def test_rejects_scratch_register_use(self):
        with self.assertRaises(nso_match.MatchError):
            self.p.locate_render_scale(self._synthetic_image(clobber_v16=True))


@unittest.skipUnless(NATIVE, 'runs arm64 code natively: an arm64 Mac only')
class RenderScaleStubExec(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p = load_patches()
        libc = cls.libc = ctypes.CDLL(None)
        libc.mmap.restype = ctypes.c_void_p
        libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
        libc.pthread_jit_write_protect_np.argtypes = [ctypes.c_int]
        cls.libsys = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
        cls.libsys.sys_icache_invalidate.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        cls.page = libc.mmap(None, 0x4000, 7, 0x1002 | 0x800, -1, 0)
        assert cls.page and cls.page != ctypes.c_void_p(-1).value
        cls.state_buf = ctypes.create_string_buffer(0x1000)
        cls.state = ctypes.addressof(cls.state_buf)

    def _run_code(self, words, arg0, scale):
        ctypes.c_float.from_address(self.state + 0x10).value = scale
        blob = pack_words(words)
        self.libc.pthread_jit_write_protect_np(0)
        ctypes.memmove(self.page, blob, len(blob))
        self.libc.pthread_jit_write_protect_np(1)
        self.libsys.sys_icache_invalidate(self.page, len(blob))
        fn = ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint64)(self.page)
        return fn(arg0, self.state)

    def test_gbuf_stub_docked_and_handheld(self):
        # Wrapper: x0 = docked (1=1080 -> eq, 0=720 -> ne), x1 = state.
        # Sets up cmp x21,#0x438, csel x21 (h_reg=21), w8=1066, w9=1440, runs gbuf_scale_words, returns w22 | (w21 << 32).
        body = self.p.gbuf_scale_words(0x9a880136, MOV_X16_X1, 22, 21)
        pro = (
            0xa9be5bf5,   # stp x21, x22, [sp, #-32]!
            0x52808715,   # mov w21, #0x438 (1080)
            0x52805a08,   # mov w8, #0x2d0 (720)
            0x7100001f,   # cmp w0, #0
            0x9a8812b5,   # csel x21, x21, x8, ne
            0xf110e2bf,   # cmp x21, #0x438
            0x52804b08,   # mov w8, #0x258 (600)
            0x52807089,   # mov w9, #0x384 (900)
            0x9a880135,   # csel x21, x9, x8, eq
            0x52808548,   # mov w8, #0x42a (1066)
            0x5280b409,   # mov w9, #0x5a0 (1440)
        )
        epi = (
            0xaa1582c0,   # orr x0, x22, x21, lsl #32
            0xa8c25bf5,   # ldp x21, x22, [sp], #32
            RET,
        )
        code = pro + body + epi
        cases = [
            (1, 0.0,         1440, 900),
            (1, math.nan,    1440, 900),
            (1, 1.0,         1440, 900),
            (1, 0.5,          720, 452),
            (1, 0.75,        1080, 676),
            (1, 1.5,         2160, 1352),
            (1, 2.0,         2880, 1800),
            (0, 1.0,         1066, 600),
            (0, 0.5,          532, 300),
            (0, 2.0,         2132, 1200),
        ]
        for docked, sc, ew, eh in cases:
            out = self._run_code(code, docked, sc)
            gw, gh = out & 0xffffffff, out >> 32
            self.assertEqual((gw, gh), (ew, eh), f'docked={docked} scale={sc}')

    def test_rt_pool_stub(self):
        # Pack (w0 | w8 << 32) at return so we verify both registers match.
        ret_pack = 0x14000004   # b epi (4 words from word 7 -> word 11)
        ret_stock = 0x14000001  # b epi (1 word from word 10 -> word 11)
        body = self.p.rt_pool_words(MOV_X16_X1, 8, 0x320607e8, 0x320607e0, ret_pack, ret_stock)
        epi = (0xaa088000, RET)   # orr x0, x0, x8, lsl #32; ret
        code = body + epi
        for sc, exp in ((0.0, 0x0c000000), (math.nan, 0x0c000000), (0.5, 0x0c000000), (1.0, 0x0c000000),
                        (1.25, 0x18000000), (1.5, 0x18000000), (2.0, 0x18000000)):
            out = self._run_code(code, 0, sc)
            self.assertEqual((out & 0xffffffff, out >> 32), (exp, exp), f'scale={sc}')


if __name__ == '__main__':
    unittest.main()
