#!/usr/bin/env python3
"""dm/tools/nvdisasm_shader.py on synthetic package records (no game files, and no NVIDIA tool: a stand-in nvdisasm): the shader found by key prefix and by file.bin:index,
the instruction bytes given to nvdisasm for NVN2 and NVN graphics and compute stages and a VertexA / VertexB pair, the zero padding left out, and the code cut and
disassembled again where nvdisasm stops at an illegal word."""
import io, os, stat, struct, sys, tempfile, textwrap, unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools'))
import nvdisasm_shader as nd   # noqa: E402

SPH = bytes(range(0x50))   # stands for a header or SPH: never in the bytes given to nvdisasm


def record(key, code, ctl):   # shader_split.py's record: the marker, the key at +0x08, control and code lengths at +0x28, the code area from +0x38, then the control section
    rec = bytearray(b'BTCDBTCD' + bytes.fromhex(key) + bytes(0x28)); struct.pack_into('<2I', rec, 0x28, len(ctl), len(code))
    return bytes(rec) + code + ctl


def nvn2_ctl(inst_len, stage_byte=None):   # magic, version 0xc9, the instructions' length (SPH included) at +0x38
    ctl = bytearray(0xe0); struct.pack_into('<II', ctl, 0, 0x98761234, 0xc9); struct.pack_into('<I', ctl, 0x38, inst_len)
    if stage_byte is not None: ctl[0x56] = stage_byte
    return bytes(ctl)


def nvn_ctl(c1, ab=None):   # version 1, 0x880 bytes, c1 from +0x700; ab: VertexA / VertexB SPH offsets and lengths at +0x748
    ctl = bytearray(0x880); struct.pack_into('<II', ctl, 0, 0x98761234, 1); struct.pack_into('<II', ctl, 0x700, c1, c1)
    if ab: struct.pack_into('<6I', ctl, 0x748, ab[0], ab[1], 0, ab[2], ab[3], 0)
    return bytes(ctl)


def gfx(code, w0=0x0461):   # an NVN graphics code area: the 0x12345678 header, SPH word 0 (type 1, a vertex shader), the code
    return bytes.fromhex('78563412') + bytes(0x2c) + struct.pack('<I', w0) + SPH[4:] + code


class Programs(unittest.TestCase):
    def test_switch_2_graphics_stage_loses_its_sph_and_what_follows_the_instructions(self):
        code = SPH + bytes(0x30) + b'\x11' * 32 + b'\xc1' * 0x100   # the 0x80-byte SPH, two instructions, then the c1 segment
        self.assertEqual(nd.programs(code, nvn2_ctl(0xa0), 'ps'), [('', 'SM86', b'\x11' * 32)])

    def test_switch_2_compute_is_whole(self):
        self.assertEqual(nd.programs(b'\x22' * 48 + b'\xc1' * 16, nvn2_ctl(48), 'cs'), [('', 'SM86', b'\x22' * 48)])

    def test_switch_1_graphics_stage_starts_at_a_control_word(self):
        self.assertEqual(nd.programs(gfx(b'\x33' * 64 + b'\xc1' * 0x100), nvn_ctl(0xc0), 'ps'), [('', 'SM53', b'\x33' * 64)])

    def test_switch_1_compute_with_and_without_a_header(self):
        headed = bytes.fromhex('79563412') + bytes(0xfc) + b'\x44' * 32
        self.assertEqual(nd.programs(headed, nvn_ctl(0x120), 'cs'), [('', 'SM53', b'\x44' * 32)])
        self.assertEqual(nd.programs(b'\x55' * 64, nvn_ctl(0), 'cs'), [('', 'SM53', b'\x55' * 64)])

    def test_vertex_a_and_b_are_two_parts(self):
        a, b = b'\xaa' * 64, b'\xbb' * 32   # A's SPH at +0x30 (shader type 0), B's 0x30-byte header and SPH after it
        code = gfx(a, w0=0x0001) + bytes.fromhex('78563412') + bytes(0x2c) + SPH + b
        b_sph = 0x80 + len(a) + 0x30
        self.assertEqual(nd.programs(code, nvn_ctl(0x80 + len(a), (0x30, 0x50 + len(a), b_sph, 0x50 + len(b))), 'vs'),
                         [('VertexA', 'SM53', a), ('VertexB', 'SM53', b)])

    def test_records_without_one_program(self):
        with self.assertRaises(ValueError): nd.programs(b'\x11' * 32, bytes(0x100), 'ps')   # no control section
        with self.assertRaises(ValueError): nd.programs(b'\x11' * 32, nvn2_ctl(32), 'rt')   # an RTCore module by filename
        with self.assertRaises(ValueError): nd.programs(b'\x11' * 32, nvn2_ctl(32, stage_byte=8), 'cs')   # an RTCore module by control stage byte


class Find(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.build = Path(tmp.name) / 'game_build'
        self.pkg = self.build / 'shader' / 'pkg'; self.pkg.mkdir(parents=True)
        code = SPH + bytes(0x30) + b'\x11' * 16
        (self.pkg / 'ps_a.bin').write_bytes(record('0123456789abcdef', code, nvn2_ctl(0x90)) + record('0123aaaaaaaaaaaa', code, nvn2_ctl(0x90)))
        (self.pkg / 'vs_b.bin').write_bytes(record('fedcba9876543210', gfx(b'\x33' * 32), nvn_ctl(0xa0)))

    def test_build_and_shader_folders_find_the_packages(self):
        for p in (self.build, self.build / 'shader', self.pkg): self.assertEqual(nd.package_dir(str(p)), str(self.pkg))

    def test_by_key_prefix_and_by_index(self):
        self.assertEqual([(n, i) for n, i, *_ in nd.find(str(self.pkg), 'FEDCBA')], [('vs_b.bin', 0)])
        self.assertEqual([k for _, _, k, *_ in nd.find(str(self.pkg), '0123')], ['0123456789abcdef', '0123aaaaaaaaaaaa'])   # two shaders: main() refuses the prefix
        self.assertEqual([(n, k) for n, _, k, *_ in nd.find(str(self.pkg), 'pkg/ps_a.bin:1')], [('ps_a.bin', '0123aaaaaaaaaaaa')])
        found = nd.find(str(self.pkg), None)
        self.assertIs(iter(found), found)   # streams records lazily instead of materializing whole multi-GB packages in RAM
        self.assertEqual(len(list(found)), 3)


# A stand-in nvdisasm: one line per 16-byte word; a word of 0xff bytes is illegal, as a real one reports it
FAKE = textwrap.dedent('''\
    import sys
    args = sys.argv[1:]; code = open(args[-1], 'rb').read()
    for at in range(0, len(code), 16):
        if code[at:at + 16] == b'\\xff' * 16:
            sys.stderr.write(f"nvdisasm error   : Unrecognized operation for functional unit 'uC' at address 0x{at:08x}\\nnvdisasm error   : Illegal instruction found\\n"); sys.exit(1)
    print(' '.join(args[:-1]))
    for at in range(0, len(code), 16): print(f'        /*{at:04x}*/ {code[at:at + 16].hex()}')
''')


class Disassemble(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        tool = self.tmp / 'nvdisasm'
        tool.write_text(f'#!{sys.executable}\n' + FAKE); tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
        patch = mock.patch.dict(os.environ, {'NVDISASM_SM86': str(tool), 'NVDISASM_SM53': str(tool)}); patch.start(); self.addCleanup(patch.stop)

    def test_runs_the_tool_on_the_code_without_its_zero_padding(self):
        out, notes, used = nd.disassemble(b'\x11' * 32 + bytes(32), 'SM86', extra=['--print-raw'])
        self.assertEqual(out.split('\n')[0], '-b SM86 --print-raw')
        self.assertEqual(out.count('/*'), 2)
        self.assertEqual(notes, ['0x20 bytes of zero padding left out'])
        self.assertEqual(used, b'\x11' * 32)

    def test_an_illegal_word_cuts_the_code_there(self):
        out, notes, used = nd.disassemble(b'\x11' * 48 + b'\xff' * 16 + b'\x22' * 16, 'SM86')
        self.assertEqual(out.count('/*'), 3)
        self.assertEqual(len(notes), 1); self.assertIn('the code is cut at 0x30 of 0x50', notes[0])
        self.assertEqual(used, b'\x11' * 48)

    def test_raw_writes_trimmed_bytes_and_splits_vertex_ab(self):
        pkg = self.tmp / 'pkg'; pkg.mkdir()
        code = SPH + bytes(0x30) + b'\x11' * 32 + bytes(16)
        (pkg / 'ps_a.bin').write_bytes(record('0123456789abcdef', code, nvn2_ctl(0xb0)))
        a, b = b'\xaa' * 32 + bytes(32), b'\xbb' * 32
        ab_code = gfx(a, w0=0x0001) + bytes.fromhex('78563412') + bytes(0x2c) + SPH + b
        b_sph = 0x80 + len(a) + 0x30
        (pkg / 'vs_b.bin').write_bytes(record('fedcba9876543210', ab_code, nvn_ctl(0x80 + len(a), (0x30, 0x50 + len(a), b_sph, 0x50 + len(b)))))

        raw_ps = self.tmp / 'ps.bin'
        with redirect_stdout(io.StringIO()):
            nd.main([str(pkg), '01234567', '--raw', str(raw_ps)])
        self.assertEqual(raw_ps.read_bytes(), b'\x11' * 32)

        raw_vs = self.tmp / 'vs.bin'
        with redirect_stdout(io.StringIO()):
            nd.main([str(pkg), 'fedcba98', '--raw', str(raw_vs)])
        self.assertFalse(raw_vs.exists())
        self.assertEqual((self.tmp / 'vs_VertexA.bin').read_bytes(), b'\xaa' * 32)
        self.assertEqual((self.tmp / 'vs_VertexB.bin').read_bytes(), b'\xbb' * 32)

    def test_no_tool(self):
        with mock.patch.dict(os.environ, {'NVDISASM_SM86': '/nonexistent/nvdisasm'}), self.assertRaises(SystemExit) as e:
            nd.disassemble(b'\x11' * 16, 'SM86')
        self.assertIn('--lima', str(e.exception.code))


if __name__ == '__main__':
    unittest.main()
