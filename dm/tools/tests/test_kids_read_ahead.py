"""Run Hyrule Warriors: Age of Calamity's graphics heap stubs (its patches.py MATCH_STUBS) against a small heap, and their locators on made-up code."""
import importlib.util
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'dm/tools'))
import nso_match  # noqa: E402

spec = importlib.util.spec_from_file_location('aoc_patches', ROOT / 'dm/games/01002B00111A2000/patches.py')
assert spec and spec.loader
aoc = importlib.util.module_from_spec(spec); spec.loader.exec_module(aoc)

CODE, PATCH, SLEEP, ALLOC, FREE = 0x100000, 0x110000, 0x120000, 0x130000, 0x130100
HEAP, VTABLE, OBJECT, REQUEST, STACK, BLOCK = 0x2000, 0x3000, 0x4000, 0x5000, 0x9000, 0x40000
MB = 1 << 20


def signed(v, bits): return v - (1 << bits) if v >> (bits - 1) & 1 else v


def emit_stub(stub, found, sites, others=None):
    """The stub's words by address, with its site's branch, and the site."""
    words, puts = [], {}

    def site(at, original):
        if sites.get(at) != original: raise AssertionError(f'other code at {at:#x}')
    ctx = SimpleNamespace(base=CODE, found=found, others=others or {}, here=lambda: PATCH + 4 * len(words), emit=words.append, site=site,
                          put=lambda at, code, reason: puts.update({at: code}))
    stub(ctx)
    code = {PATCH + 4 * i: w for i, w in enumerate(words)}
    for at, new in puts.items(): code.update({at + 4 * i: w for i, w in enumerate(new)})
    return code, list(puts)


class Cpu:
    """The few AArch64 instructions the two stubs use, with a heap whose Allocate and Free are at the vtable's +0x30 and +0x60."""
    def __init__(self, code, room, frees_after=None):
        self.code, self.room, self.frees_after = code, room, frees_after   # frees_after: (sleeps, bytes) the heap gets back meanwhile
        self.x = [0] * 32; self.x[31] = STACK
        self.mem = {HEAP: VTABLE, VTABLE + 0x30: ALLOC, VTABLE + 0x60: FREE}
        self.live, self.calls, self.sleeps, self.z = {}, [], 0, False

    def host(self, pc):
        x = self.x
        if pc == ALLOC:
            self.calls.append((x[0], x[1], x[2])); size = x[1]; x[0] = 0
            if size <= self.room: self.room -= size; x[0] = BLOCK + len(self.calls) * 0x100; self.live[x[0]] = size
        elif pc == FREE: self.room += self.live.pop(x[1]); x[0] = 0
        elif pc == SLEEP:
            assert x[0] == 1000000, 'the sleep is not 1 ms'
            self.sleeps += 1
            if self.frees_after and self.sleeps == self.frees_after[0]: self.room += self.frees_after[1]
        for r in range(1, 18): x[r] = 0xdead0000 + r   # a call keeps only x19-x30
        return x[30]

    def run(self, pc, stops):
        for _ in range(100000):
            if pc in (ALLOC, FREE, SLEEP): pc = self.host(pc); continue
            if pc in stops: return pc
            pc = self.step(pc, self.code[pc])
        raise AssertionError('the stub does not end')

    def step(self, pc, w):
        x, mem = self.x, self.mem; d, n, t2 = w & 31, w >> 5 & 31, w >> 10 & 31
        get = lambda r: 0 if r == 31 else x[r]
        if w & 0x7c000000 == 0x14000000:                        # b, bl
            if w >> 31: x[30] = pc + 4
            return pc + 4 * signed(w & 0x3ffffff, 26)
        if w & 0xfffffc1f == 0xd63f0000: x[30], to = pc + 4, x[n]; return to   # blr
        if w == 0xd65f03c0: return x[30]                        # ret
        if w & 0xff000000 == 0xb4000000: return pc + (4 * signed(w >> 5 & 0x7ffff, 19) if get(d) == 0 else 4)   # cbz x
        if w & 0xff00001f == 0x54000001: return pc + (4 if self.z else 4 * signed(w >> 5 & 0x7ffff, 19))   # b.ne
        if w & 0xfe000000 == 0xa8000000:                        # stp, ldp x
            off, mode, load = 8 * signed(w >> 15 & 0x7f, 7), w >> 23 & 3, w >> 22 & 1
            at = x[n] + (0 if mode == 1 else off)
            for r, a in ((d, at), (t2, at + 8)):
                if load: x[r] = mem[a]
                else: mem[a] = get(r)
            if mode != 2: x[n] += off
        elif w & 0xffc00000 == 0xf9400000: x[d] = mem[x[n] + 8 * (w >> 10 & 0xfff)]   # ldr x
        elif w & 0xbfc00000 in (0xb9000000,): mem[x[n] + (8 if w >> 30 & 1 else 4) * (w >> 10 & 0xfff)] = get(d)   # str x, str w
        elif w & 0xff000000 == 0x91000000: x[d] = x[n] + ((w >> 10 & 0xfff) << (12 if w >> 22 & 1 else 0))   # add x,#imm
        elif w & 0xffc00000 == 0x71000000: x[d] = get(n) - (w >> 10 & 0xfff) & 0xffffffff; self.z = x[d] == 0   # subs w,#imm
        elif w & 0xffe0ffe0 == 0xaa0003e0: x[d] = get(w >> 16 & 31)   # mov x
        elif w & 0xffe0fc00 == 0x8b000000: x[d] = get(n) + get(w >> 16 & 31)   # add x
        elif w & 0xffe00000 == 0x52800000: x[d] = w >> 5 & 0xffff   # mov w,#imm
        elif w & 0xffe00000 == 0x72a00000: x[d] = x[d] & 0xffff | (w >> 5 & 0xffff) << 16   # movk w,#imm,lsl #16
        else: raise AssertionError(f'instruction {w:#010x} at {pc:#x} is not one the test knows')
        return pc + 4


class ReadAhead(unittest.TestCase):
    CALL = CODE + 0x26c

    def read_ahead(self, room, size=2 * MB):
        code, at = emit_stub(aoc.read_ahead_reserve, {'call': 0x26c}, {self.CALL: '00013fd6'}); self.assertEqual(at, [self.CALL])
        c = Cpu(code, room); c.x[0], c.x[1], c.x[2], c.x[8], c.x[29] = HEAP, size, REQUEST, ALLOC, 0x7777
        c.run(self.CALL, {self.CALL + 4})
        self.assertEqual((c.x[31], c.x[29]), (STACK, 0x7777), 'the caller gets its stack and frame back')
        return c

    def test_room_for_the_file_and_the_reserve(self):
        c = self.read_ahead(2 * MB + aoc.read_ahead_room)
        self.assertEqual(c.live, {c.x[0]: 2 * MB}, 'one buffer of the size the game asked for')
        self.assertEqual(c.calls[-1], (HEAP, 2 * MB, REQUEST), "the game's own arguments")

    def test_no_room_for_the_reserve(self):
        c = self.read_ahead(2 * MB + aoc.read_ahead_room - 1)
        self.assertEqual((c.x[0], c.live), (0, {}), "null, the scheduler's own path, and nothing kept")

    def test_reserve(self): self.assertEqual(aoc.read_ahead_room, 16 * MB)


class UploadBuffer(unittest.TestCase):
    TEST, FAIL = CODE + 0x11c, CODE + 0x21c

    def upload(self, room, frees_after=None, size=5 * MB):
        code, at = emit_stub(aoc.upload_buffer_retry, {'test': 0x11c, 'fail': 0x21c}, {self.FAIL: '9f0200f9'}, {'SleepThread': SLEEP}); self.assertEqual(at, [self.FAIL])
        c = Cpu(code, room, frees_after); c.x[20], c.x[24], c.x[26], c.x[27] = OBJECT, HEAP, size, 0; c.mem[OBJECT] = 0x1234
        return c, c.run(self.FAIL, {self.TEST + 4, self.FAIL + 4})

    def test_room_after_a_while(self):
        c, end = self.upload(0, (7, 8 * MB))
        self.assertEqual((end, c.sleeps, len(c.calls)), (self.TEST + 4, 7, 7), 'on after the null test, with the first buffer there is')
        self.assertEqual((c.live[c.x[0]], c.mem[OBJECT], c.x[31]), (5 * MB + 0x1c8, 0x1234, STACK))

    def test_never_any_room(self):
        c, end = self.upload(0)
        self.assertEqual((end, c.sleeps, c.mem[OBJECT]), (self.FAIL + 4, aoc.upload_tries, 0), "the game's own failure, once")


class Locators(unittest.TestCase):
    READ = (0xf9400a60, 0x52860d28, 0xb81983a8, 0xf81a03bf, 0xf9400008, 0xf9402274, 0xd101a3a2, 0xaa1403e1, 0xf9401908, 0xd63f0100)
    UPLOAD = (0x910003e2, 0xaa1803e0, 0x9b197d1a, 0x8b1a0368, 0x91072101, 0xf9400308, 0xf9401908, 0xd63f0100)
    NOP = 0xd503201f

    def module(self, *functions):
        words, spans = [], {}
        for f in functions: spans[4 * len(words)] = 4 * (len(words) + len(f)); words.extend(f)
        return SimpleNamespace(image=struct.pack(f'<{len(words)}I', *words), text_end=4 * len(words), functions=spans)

    def upload_function(self, store=0xf900029f):   # the call, its null test, a 1 ms sleep, the failure exit
        return (self.NOP,) + self.UPLOAD + (0xb4000000 | 5 << 5, 0x52884800, 0x72a001e0, 0x94000100, self.NOP, store, 0x14000002, self.NOP)

    def test_read_ahead(self):
        f = (self.NOP, self.NOP) + self.READ + (0xb4000040, self.NOP, self.NOP)
        self.assertEqual(aoc._locate_kids_read_ahead(self.module((self.NOP,) * 3, f)), (12, {'call': 4 * 11}))
        for bad in ((f, f), ((self.NOP,) * 8,), ((self.NOP, self.NOP) + self.READ + (self.NOP,) * 3,)):
            with self.assertRaises(nso_match.MatchError): aoc._locate_kids_read_ahead(self.module(*bad))

    def test_upload_buffer(self):
        f = self.upload_function()
        self.assertEqual(aoc._locate_ktgl_upload_buffer(self.module(f)), (0, {'test': 4 * 9, 'fail': 4 * 14}, {'SleepThread': 4 * 12 + 0x400}))
        for bad in ((f, f), ((self.NOP,) * 8,), (self.upload_function(store=self.NOP),)):
            with self.assertRaises(nso_match.MatchError): aoc._locate_ktgl_upload_buffer(self.module(*bad))


if __name__ == '__main__': unittest.main()
