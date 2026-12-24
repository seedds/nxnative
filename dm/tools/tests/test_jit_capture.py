"""jit_capture.py: captures from two runs in different layouts make one position-independent image (address sequences become adrp / add to the canonical layout, a request
moved off its captured offset keeps its branches out of the block, output words that are host addresses become relocations), and keys follow the profile's request bytes."""
import contextlib
import hashlib
import io
import importlib.util
from pathlib import Path
import shutil
import struct
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('jit_capture', REPO / 'dm/tools/jit_capture.py')
assert spec and spec.loader
jc = importlib.util.module_from_spec(spec); spec.loader.exec_module(jc)

RX, RO, MAIN = 0x100000, 0x4000, 0x8000


def mov64(rd, v):   # movz xd, #v[63:48], lsl #48; movk lsl #32; movk lsl #16; movk
    return [0xd2e00000 | ((v >> 48) & 0xffff) << 5 | rd, 0xf2c00000 | ((v >> 32) & 0xffff) << 5 | rd, 0xf2a00000 | ((v >> 16) & 0xffff) << 5 | rd, 0xf2800000 | (v & 0xffff) << 5 | rd]


def b(disp): return 0x14000000 | (disp // 4) & 0x3ffffff
BR_X16, RET = 0xd61f0200, 0xd65f03c0


def record(path, cmd, off, words, out, regs, data=b'', key='k'):
    code = struct.pack(f'<{len(words)}I', *words); d32 = data.ljust(32, b'\0')
    blob = b'DMJ5' + struct.pack('<I', cmd) + struct.pack('<4Q', off, RX - off, 0, len(data)) + bytes(32) + d32 + d32
    blob += struct.pack('<Q', len(out)) + struct.pack('<i', 0) + struct.pack('<2Q', off, len(code)) + struct.pack('<2Q', 0, 0) + struct.pack('<I', len(regs))
    for name, base, size in regs: blob += name.encode().ljust(16, b'\0') + struct.pack('<3Q', base, size, 0)
    (path / f'{key}.jit').write_bytes(blob + code + out)


def decode_adrp_add(img, pos):
    adrp, add = struct.unpack_from('<2I', img, pos)
    assert adrp & 0x9f000000 == 0x90000000 and add & 0xffc00000 == 0x91000000
    imm = ((adrp >> 29) & 3) | ((adrp >> 5) & 0x7ffff) << 2
    if imm & 1 << 20: imm -= 1 << 21
    return ((pos >> 12) + imm << 12) + ((add >> 10) & 0xfff)


class JitCapture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)

    def session(self, name, main_base, rx_base, dyn_pc):
        d = self.tmp / name; d.mkdir()
        regs = [('main', main_base, MAIN), ('jit_rx', rx_base, RX), ('jit_ro', 0x7000000000, RO), ('jit_tmem', 0x7100000000, 0x4000)]
        # The boot request at 0: an address into main, then a jump; its output holds a pointer into its own code (+0x1c)
        boot = mov64(16, main_base + 0x1234) + [BR_X16] + [RET] * 3
        record(d, 1, 0, boot, struct.pack("<QQ", 7, rx_base + 0x1c), regs, key='boot')
        # A request at 0x100 met in play (each session another one): an address into the boot code, a branch back to it, a branch inside itself
        dyn = mov64(17, rx_base + 0x10) + [b(-0x100 - 16), b(8), RET, RET]
        record(d, 4, 0x100, dyn, struct.pack('<II', 3, 0), regs, data=struct.pack('<II', dyn_pc, 1), key=f'dyn{dyn_pc:x}')
        return d

    def test_image(self):
        a = self.session('a', 0x10_0000_0000, 0x20_0000_0000, 0x80001000)
        b_ = self.session('b', 0x10_0400_0000, 0x20_0800_0000, 0x80002000)
        out = self.tmp / 'img'
        self.assertEqual(jc.build([str(a), str(b_)], str(out)), 0)
        img = (out / 'jit.img').read_bytes(); rows = (out / 'jit.tsv').read_text().splitlines()
        mods = {r.split('\t')[1]: int(r.split('\t')[2], 16) for r in rows if r.startswith('mod\t')}
        self.assertEqual(mods['main'], RX)   # the module right after the code memory, 16 KB aligned
        reqs = {r.split('\t')[2] + ':' + r.split('\t')[3]: r.split('\t') for r in rows if r.startswith('req\t')}
        boot = next(v for k, v in reqs.items() if k.startswith('1:'))
        self.assertEqual(int(boot[3], 16), 0)   # in both captures at 0: kept
        self.assertEqual(decode_adrp_add(img, 0), mods['main'] + 0x1234)
        self.assertEqual(struct.unpack_from('<2I', img, 8), (jc.NOP, jc.NOP))
        self.assertEqual(boot[10], '8=jit_rx+1c')   # the pointer that differs by the code memory's base, as an image offset
        dyn = sorted(int(v[3], 16) for k, v in reqs.items() if k.startswith('4:'))
        # Each was met in one capture only, so both move after the code every capture placed alike (the boot request), each to an offset of its own
        self.assertNotIn(0x100, dyn)
        self.assertGreaterEqual(dyn[0], 32); self.assertGreaterEqual(dyn[1], dyn[0] + 32)
        for p in dyn:
            self.assertEqual(decode_adrp_add(img, p), 0x10)   # the address of the boot code, wherever the request sits
            w = struct.unpack_from('<I', img, p + 16)[0]; disp = (((w & 0x3ffffff) ^ 0x2000000) - 0x2000000) * 4
            self.assertEqual(p + 16 + disp, 0, 'the branch back to the boot code')
            self.assertEqual(struct.unpack_from('<I', img, p + 20)[0], b(8), 'a branch inside the request is unchanged')

    def test_legacy_session_without_boot_recovers_fixed_spans(self):
        # A legacy play session (no spans_*.tsv) whose boot request was skipped because an earlier session in the same folder wrote it:
        # references into unambiguous fixed boot code are still relocated instead of dropping the session.
        a = self.session('a', 0x10_0000_0000, 0x20_0000_0000, 0x80001000)
        b_ = self.session('b', 0x10_0400_0000, 0x20_0800_0000, 0x80002000)
        c = self.tmp / 'c'; c.mkdir(); rx = 0x20_1000_0000
        regs = [('main', 0x10_0800_0000, MAIN), ('jit_rx', rx, RX), ('jit_ro', 0x7000000000, RO), ('jit_tmem', 0x7100000000, 0x4000)]
        record(c, 4, 0x100, mov64(17, rx + 0x10) + [b(-0x100 - 16), RET], struct.pack('<II', 3, 0), regs, data=struct.pack('<II', 0x80003000, 1), key='dyn80003000')
        out = self.tmp / 'part'
        err = io.StringIO()
        with contextlib.redirect_stderr(err): self.assertEqual(jc.build([str(a), str(b_), str(c)], str(out)), 0)
        self.assertNotIn('left out', err.getvalue())
        rows = [r.split('\t') for r in (out / 'jit.tsv').read_text().splitlines() if r.startswith('req\t')]
        self.assertEqual(len([r for r in rows if r[2] == '4']), 3)

    def test_session_with_unplaced_nonfixed_offset_left_out(self):
        # Without spans_*.tsv, a session referencing a non-fixed offset that none of its own records holds is still left out with [RED]
        a = self.session('a', 0x10_0000_0000, 0x20_0000_0000, 0x80001000)
        b_ = self.session('b', 0x10_0400_0000, 0x20_0800_0000, 0x80002000)
        c = self.tmp / 'c'; c.mkdir(); rx = 0x20_1000_0000
        regs = [('main', 0x10_0800_0000, MAIN), ('jit_rx', rx, RX), ('jit_ro', 0x7000000000, RO), ('jit_tmem', 0x7100000000, 0x4000)]
        record(c, 4, 0x100, mov64(17, rx + 0x200) + [RET], struct.pack('<II', 3, 0), regs, data=struct.pack('<II', 0x80003000, 1), key='dyn80003000')
        whole, part = self.tmp / 'whole', self.tmp / 'part'
        self.assertEqual(jc.build([str(a), str(b_)], str(whole)), 0)
        err = io.StringIO()
        with contextlib.redirect_stderr(err): self.assertEqual(jc.build([str(a), str(b_), str(c)], str(part)), 0)
        self.assertIn(f'capture session {rx:#x} left out', err.getvalue())
        for f in ('jit.img', 'jit.out', 'jit.tsv'): self.assertEqual((part / f).read_bytes(), (whole / f).read_bytes(), f)

    def test_session_with_spans_tsv(self):
        # Play session 2 skips writing boot and dyn1 (already on disk) but records its layout in spans_<rx>.tsv; dyn3 calls both boot and dyn1
        a = self.session('a', 0x10_0000_0000, 0x20_0000_0000, 0x80001000)
        b_ = self.session('b', 0x10_0400_0000, 0x20_0800_0000, 0x80002000)
        c = self.tmp / 'c'; c.mkdir(); rx = 0x20_1000_0000
        regs = [('main', 0x10_0800_0000, MAIN), ('jit_rx', rx, RX), ('jit_ro', 0x7000000000, RO), ('jit_tmem', 0x7100000000, 0x4000)]
        # dyn3 at 0x200 references boot (+0x10) and dyn1 (placed at 0x100 in session c, +0x108)
        record(c, 4, 0x200, mov64(17, rx + 0x10) + mov64(19, rx + 0x108) + [b(-0x100 - 32), RET], struct.pack('<II', 3, 0), regs,
               data=struct.pack('<II', 0x80003000, 1), key='dyn80003000')
        d1 = struct.pack('<II', 0x80001000, 1).ljust(32, b'\0').hex(); z = (b'\0' * 32).hex()
        (c / f'spans_{rx:x}.tsv').write_text(
            f'{rx:x}\t1\t0\t{z}\t{z}\t{z}\t0\t20\n'
            f'{rx:x}\t4\t8\t{d1}\t{d1}\t{z}\t100\t20\n'
        )
        out = self.tmp / 'spans_out'
        err = io.StringIO()
        with contextlib.redirect_stderr(err): self.assertEqual(jc.build([str(a), str(b_), str(c)], str(out)), 0)
        self.assertNotIn('left out', err.getvalue())
        img = (out / 'jit.img').read_bytes()
        rows = {r.split('\t')[1]: r.split('\t') for r in (out / 'jit.tsv').read_text().splitlines() if r.startswith('req\t')}
        k1 = jc.rekey({'cmd': 4, 'dsize': 8, 'data': bytes.fromhex(d1), 'raw': bytes.fromhex(d1), 'insha': bytes(32)}, {})
        d3 = struct.pack('<II', 0x80003000, 1).ljust(32, b'\0')
        k3 = jc.rekey({'cmd': 4, 'dsize': 8, 'data': d3, 'raw': d3, 'insha': bytes(32)}, {})
        p1, p3 = int(rows[k1][3], 16), int(rows[k3][3], 16)
        self.assertEqual(decode_adrp_add(img, p3), 0x10)
        self.assertEqual(decode_adrp_add(img, p3 + 16), p1 + 8)
        w = struct.unpack_from('<I', img, p3 + 32)[0]; disp = (((w & 0x3ffffff) ^ 0x2000000) - 0x2000000) * 4
        self.assertEqual(p3 + 32 + disp, p1)

    def play(self, d, main_base, rx, reqs, spans=True):
        # A session of the Mac host in the folder d (hle_jit.c jit_capture): each request's span, and the request itself only when no <key>.jit is there yet
        d.mkdir(exist_ok=True); z = bytes(32).hex(); new = []
        regs = [('main', main_base, MAIN), ('jit_rx', rx, RX), ('jit_ro', 0x7000000000, RO), ('jit_tmem', 0x7100000000, 0x4000)]
        for key, off, words, out in reqs:
            data = struct.pack('<II', int(key[3:], 16), 1); h = data.ljust(32, b'\0').hex()
            if spans:
                with open(d / f'spans_{rx:x}.tsv', 'a') as f: f.write(f'{rx:x}\t4\t8\t{h}\t{h}\t{z}\t{off:x}\t{4 * len(words):x}\n')
            if not (d / f'{key}.jit').exists(): record(d, 4, off, words, out, regs, data=data, key=key); new.append(key)
        return new

    def image(self, dirs, name, **kw):   # (image, key → jit.tsv row, what was said)
        out = self.tmp / name; err = io.StringIO()
        with contextlib.redirect_stderr(err): self.assertEqual(jc.build([str(d) for d in dirs], str(out), **kw), 0)
        return (out / 'jit.img').read_bytes(), {r.split('\t')[1]: r.split('\t') for r in (out / 'jit.tsv').read_text().splitlines() if r.startswith('req\t')}, err.getvalue()

    @staticmethod
    def key(pc):
        d = struct.pack('<II', pc, 1).ljust(32, b'\0')
        return jc.rekey({'cmd': 4, 'dsize': 8, 'data': d, 'raw': d, 'insha': bytes(32)}, {})

    def test_request_of_left_out_session_is_captured_again(self):
        boots = [self.session('a', 0x10_0000_0000, 0x20_0000_0000, 0x80001000), self.session('b', 0x10_0400_0000, 0x20_0800_0000, 0x80002000)]
        play = self.tmp / 'play'; out = struct.pack('<II', 3, 0)
        def block(rx, first): return mov64(17, rx + first) + [RET]   # an address in the block the session met first
        # Two sessions of a host that wrote no spans: the second one's block refers to the first one's, which it met too but did not write (already on disk)
        s1, s2, s3, s4 = 0x20_1000_0000, 0x20_1800_0000, 0x20_2000_0000, 0x20_2800_0000
        self.assertEqual(self.play(play, 0x10_0800_0000, s1, [('dyn80003000', 0x100, [RET] * 4, out)], spans=False), ['dyn80003000'])
        self.assertEqual(self.play(play, 0x10_0c00_0000, s2, [('dyn80003000', 0x200, [RET] * 4, out), ('dyn80004000', 0x240, block(s2, 0x200), out)], spans=False), ['dyn80004000'])
        held = {f.read_bytes() for f in play.iterdir()}
        with contextlib.redirect_stderr(io.StringIO()): self.assertEqual(jc.build([str(d) for d in boots + [play]]), 0)
        self.assertEqual(sorted(f.name for f in play.iterdir()), ['dyn80003000.jit', 'dyn80004000.jit'], 'a check changes no capture')
        _, rows, said = self.image(boots + [play, boots[0] / '../play'], 'one')   # a folder named twice adds nothing
        self.assertIn(f'capture session {s2:#x} left out', said); self.assertIn(', 1 of them captured in no other session: build for the Mac again', said)
        self.assertIn(self.key(0x80003000), rows); self.assertNotIn(self.key(0x80004000), rows)
        self.assertEqual({f.read_bytes() for f in play.iterdir()}, held, 'every capture is kept')
        # The same places played again: only the request the image lacks is written, in this session's layout. Once more with the old host, left out too, then with the current one
        self.assertEqual(self.play(play, 0x10_1000_0000, s3, [('dyn80003000', 0x300, [RET] * 4, out), ('dyn80004000', 0x380, block(s3, 0x300), out)], spans=False), ['dyn80004000'])
        self.assertNotIn(self.key(0x80004000), self.image(boots + [play], 'again')[1])
        self.assertEqual(self.play(play, 0x10_1400_0000, s4, [('dyn80003000', 0x180, [RET] * 4, out), ('dyn80004000', 0x1c0, block(s4, 0x180), out)]), ['dyn80004000'])
        held |= {f.read_bytes() for f in play.iterdir()}; self.assertEqual(len(held), 5)   # four captures and the spans
        img, rows, said = self.image(boots + [play], 'two')
        self.assertNotIn('left out', said); self.assertIn(self.key(0x80004000), rows)
        self.assertEqual(decode_adrp_add(img, int(rows[self.key(0x80004000)][3], 16)), int(rows[self.key(0x80003000)][3], 16))
        self.assertEqual({f.read_bytes() for f in play.iterdir()}, held, 'every capture is kept')
        # Once the image has every request, playing writes nothing more
        s5 = 0x20_3000_0000
        self.assertEqual(self.play(play, 0x10_1800_0000, s5, [('dyn80003000', 0x300, [RET] * 4, out), ('dyn80004000', 0x380, block(s5, 0x300), out)]), [])

    def test_session_waits_for_a_request_that_is_recorded_again(self):
        # A session with spans that refers to a request only a left-out session holds is left out too, but it can be placed as soon as that request is recorded again: its files keep their names
        boots = [self.session('a', 0x10_0000_0000, 0x20_0000_0000, 0x80001000), self.session('b', 0x10_0400_0000, 0x20_0800_0000, 0x80002000)]
        play = self.tmp / 'play'; out = struct.pack('<II', 3, 0); k1, k2, k3 = 'dyn80003000', 'dyn80004000', 'dyn80005000'
        s3, s4, s5, s6 = 0x20_1000_0000, 0x20_1800_0000, 0x20_2000_0000, 0x20_2800_0000
        def to(rx, off): return mov64(17, rx + off) + [RET]
        self.play(play, 0x10_0800_0000, s3, [(k1, 0x100, [RET] * 5, out)], spans=False)
        self.play(play, 0x10_0c00_0000, s4, [(k1, 0x200, [RET] * 5, out), (k2, 0x240, to(s4, 0x200), out)], spans=False)
        self.play(play, 0x10_1000_0000, s5, [(k1, 0x300, [RET] * 5, out), (k2, 0x340, to(s5, 0x300), out), (k3, 0x380, to(s5, 0x340), out)])
        rows, said = self.image(boots + [play], 'one')[1:]; self.assertEqual(said.count('left out'), 2); self.assertIn(self.key(0x80003000), rows)
        self.assertEqual(sorted(f.name for f in play.glob('*.jit')), [f'{k1}.jit', f'{k2}.1.jit', f'{k3}.jit'])
        # The next session meets the blocks in another order, so its code for the third would differ: only the second is written
        self.assertEqual(self.play(play, 0x10_1400_0000, s6, [(k1, 0x100, [RET] * 5, out), (k3, 0x140, to(s6, 0x100), out), (k2, 0x180, to(s6, 0x100), out)]), [k2])
        img, rows, said = self.image(boots + [play], 'two'); self.assertNotIn('left out', said)
        at = {k: int(rows[self.key(int(k[3:], 16))][3], 16) for k in (k1, k2, k3)}
        self.assertEqual(decode_adrp_add(img, at[k2]), at[k1]); self.assertEqual(decode_adrp_add(img, at[k3]), at[k2])

    def test_session_set_aside_counts_no_more_once_its_requests_are_recorded_again(self):
        # The session that cannot be placed compiled a request of another folder to other code: while it is left out that does not matter, and it must not come back into the comparison either
        boots = [self.session('a', 0x10_0000_0000, 0x20_0000_0000, 0x80001000), self.session('b', 0x10_0400_0000, 0x20_0800_0000, 0x80002000)]
        route, play = self.tmp / 'route', self.tmp / 'play'; out = struct.pack('<II', 3, 0); k1, k2, k4 = 'dyn80003000', 'dyn80004000', 'dyn80005000'
        s2, s3, s4, s5 = 0x20_1000_0000, 0x20_1800_0000, 0x20_2000_0000, 0x20_2800_0000
        def to(rx, off): return mov64(17, rx + off) + [RET]
        self.play(route, 0x10_0800_0000, s2, [(k1, 0x100, [RET] * 5, out), (k2, 0x140, to(s2, 0x100), out)])
        self.play(play, 0x10_0c00_0000, s3, [(k1, 0x100, [RET] * 5, out)], spans=False)
        self.play(play, 0x10_1000_0000, s4, [(k2, 0x200, [RET] * 2, out), (k1, 0x240, [RET] * 5, out), (k4, 0x280, to(s4, 0x240), out)], spans=False)
        dirs = boots + [route, play]; self.assertIn(f'capture session {s4:#x} left out', self.image(dirs, 'one')[2])
        self.assertEqual(sorted(f.name for f in play.glob('*.jit')), [f'{k1}.jit', f'{k2}.jit', f'{k4}.1.jit'])
        self.assertEqual(self.play(play, 0x10_1400_0000, s5, [(k1, 0x100, [RET] * 5, out), (k2, 0x140, to(s5, 0x100), out), (k4, 0x180, to(s5, 0x100), out)]), [k4])
        rows, said = self.image(dirs, 'two')[1:]; self.assertNotIn('left out', said); self.assertIn(self.key(0x80005000), rows)

    def test_new_capture_at_the_address_of_one_set_aside_counts(self):
        boots = [self.session('a', 0x10_0000_0000, 0x20_0000_0000, 0x80001000), self.session('b', 0x10_0400_0000, 0x20_0800_0000, 0x80002000)]
        play = self.tmp / 'play'; out = struct.pack('<II', 3, 0); k1, k2, k5 = 'dyn80003000', 'dyn80004000', 'dyn80005000'; s3, s4 = 0x20_1000_0000, 0x20_1800_0000
        def to(off): return mov64(17, s4 + off) + [RET]
        self.play(play, 0x10_0800_0000, s3, [(k1, 0x100, [RET] * 5, out), (k5, 0x140, [RET] * 5, out)], spans=False)
        self.play(play, 0x10_0c00_0000, s4, [(k1, 0x100, [RET] * 5, out), (k2, 0x140, to(0x100), out)], spans=False); self.image(boots + [play], 'one')
        self.assertEqual(self.play(play, 0x10_1000_0000, s4, [(k5, 0x100, [RET] * 5, out), (k1, 0x140, [RET] * 5, out), (k2, 0x180, to(0x140), out)]), [k2])
        img, rows, _ = self.image(boots + [play], 'two')
        self.assertEqual(decode_adrp_add(img, int(rows[self.key(0x80004000)][3], 16)), int(rows[self.key(0x80003000)][3], 16))

    def test_every_session_left_out_is_captured_again(self):
        play = self.tmp / 'play'; rx = 0x20_1000_0000; req = [('dyn80003000', 0x100, mov64(17, rx + 0x200) + [RET], struct.pack('<II', 3, 0))]
        self.play(play, 0x10_0800_0000, rx, req, spans=False)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit): jc.build([str(play)], str(self.tmp / 'img'))
        self.assertEqual(self.play(play, 0x10_0800_0000, rx, req), ['dyn80003000'])

    def test_outcode_command_does_not_displace_fixed_boot(self):
        # Even if a movable outcode command (4) is captured in more sessions than boot command 1, boot command 1 stays at offset 0
        a = self.session('a', 0x10_0000_0000, 0x20_0000_0000, 0x80001000)
        b_ = self.session('b', 0x10_0400_0000, 0x20_0800_0000, 0x80001000)
        c = self.tmp / 'c'; c.mkdir(); rx = 0x20_1000_0000
        regs = [('main', 0x10_0800_0000, MAIN), ('jit_rx', rx, RX), ('jit_ro', 0x7000000000, RO), ('jit_tmem', 0x7100000000, 0x4000)]
        record(c, 4, 0x100, mov64(17, rx + 0x10) + [b(-0x100 - 16), b(8), RET, RET], struct.pack('<II', 3, 0), regs,
               data=struct.pack('<II', 0x80001000, 1), key='dyn80001000_extra')
        out = self.tmp / 'outcode_out'
        recs = jc.load([str(a), str(b_), str(c)], {})
        self.assertEqual(jc.build_from(recs, {}, {4: (4, 0x20004, 0x20000)}, str(out)), 0)
        rows = [r.split('\t') for r in (out / 'jit.tsv').read_text().splitlines() if r.startswith('req\t')]
        boot = next(r for r in rows if r[2] == '1')
        dyn = next(r for r in rows if r[2] == '4')
        self.assertEqual(int(boot[3], 16), 0)
        self.assertGreaterEqual(int(dyn[3], 16), 64)

    def test_output_relocation_picks_differing_base(self):
        # If the first two sessions share main's base but a third differs, pick the third instead of warning [RED]
        a = self.session('a', 0x10_0000_0000, 0x20_0000_0000, 0x80001000)
        b_ = self.session('b', 0x10_0000_0000, 0x20_0800_0000, 0x80002000)
        c = self.session('c', 0x10_0400_0000, 0x20_1000_0000, 0x80003000)
        out = self.tmp / 'reloc_out'
        err = io.StringIO()
        with contextlib.redirect_stderr(err): self.assertEqual(jc.build([str(a), str(b_), str(c)], str(out)), 0)
        self.assertNotIn('main was at the same base', err.getvalue())

    def test_output_needs_second_capture(self):
        a = self.session('a', 0x10_0000_0000, 0x20_0000_0000, 0x80001000)
        with self.assertRaises(AssertionError):   # the boot output's pointer cannot be told from data in one capture
            jc.build([str(a)], str(self.tmp / 'img'))

    def test_key_bytes(self):
        # With the profile's request bytes the key takes exactly those bytes, as hle_jit.c jit_key does
        r = {'cmd': 4, 'dsize': 32, 'data': b'\xff' * 32, 'raw': struct.pack('<IIQQII', 0x802bbb5c, 1, 0x1234, 0xd8ed00, 0x4000, 1), 'insha': bytes(range(32))}
        mask = bytes([0xff] * 8 + [0] * 16 + [0xff] * 4 + [0] * 4)
        k = jc.rekey(r, {4: mask})
        want = hashlib.sha256(struct.pack('<QQ', 4, 32) + struct.pack('<IIQQII', 0x802bbb5c, 1, 0, 0, 0x4000, 0) + bytes(range(32))).hexdigest()[:32]
        self.assertEqual(k, want)
        r2 = dict(r, raw=r['raw'][:28] + b'\x07\0\0\0')   # other padding: the same request
        self.assertEqual(jc.rekey(r2, {4: mask}), k)
        self.assertNotEqual(jc.rekey(r, {}), k)   # without request bytes: the value-masked data

    def test_span_mask(self):   # ranges are inclusive, and a span of one byte has no dash
        self.assertEqual(jc.span_mask('0-7,24-27'), bytes([0xff] * 8 + [0] * 16 + [0xff] * 4 + [0] * 4))
        self.assertEqual(jc.span_mask('30'), bytes([0] * 30 + [0xff] + [0]))
        self.assertEqual(jc.span_mask('0x1f,0-0'), bytes([0xff] + [0] * 30 + [0xff]))


if __name__ == '__main__':
    unittest.main()
