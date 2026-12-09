#!/usr/bin/env python3
"""A storage buffer access at a buffer address plus a uniform word << 4, through the offline translator: the shifted word is the offset, not a bindless constant buffer handle
(GlobalToStorage.cs TryUnwrapHandle). EA SPORTS FC 27's vertex shaders (Maxwell) index their bone matrices so; with the word itself as the offset they read the wrong element and players
lost their heads. Maxwell code has no bindless constant buffers, so there a word << 4 is never a handle; Ampere code takes it for one only as the base, and LEA adds an index << 4 to a
buffer address the same way. And a 16-bit store into a storage buffer the game binds at any byte address: with the job flag sb_unaligned (the profile's shader_sb_unaligned) the
offset counts from the binding rounded down to 16 bytes, its address read from c0 at run time, so the word index and the half keep the binding's low bits. Needs DMSH_TEST_XLATE
(the translator) like the other translator tests."""
import json, os, struct, subprocess, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_dmsh_maxwell_ftz import EXIT, PT, RZ, TOOLS, code, s2r_tid, sts   # noqa: E402
from test_dmsh_nvn2_buffers import EXIT as A_EXIT, MOV_R6_C3_10, SUATOM_R5, ULDC64_C0_10   # noqa: E402
sys.path.insert(0, str(TOOLS)); import dmsh_chain   # noqa: E402  (the chain's MSL version)


def mov_c(rd, slot, offset): return 0x4c98 << 48 | 0xf << 39 | slot << 34 | offset // 4 << 20 | PT << 16 | rd                                 # MOV rd, c[slot][offset]
def shl_i(rd, a, n): return 0x3848 << 48 | n << 20 | PT << 16 | a << 8 | rd                                                                 # SHL rd, a, n
def iadd_c(rd, a, slot, offset, cc=False, x=False): return 0x4c10 << 48 | cc << 47 | x << 43 | slot << 34 | offset // 4 << 20 | PT << 16 | a << 8 | rd   # IADD[.CC][.X] rd, a, c[slot][offset]
def ldg(rd, a): return 0xeed0 << 48 | 4 << 48 | 1 << 45 | PT << 16 | a << 8 | rd                                                            # LDG.E.32 rd, [a]
def stg_u16(a, rd): return 0xeed8 << 48 | 2 << 48 | 1 << 45 | PT << 16 | a << 8 | rd                                                      # STG.E.U16 rd, [a.64]
def mov32i(rd, imm): return 0x010 << 52 | (imm & 0xffffffff) << 20 | PT << 16 | rd                                                          # MOV32I rd, imm
def local_word(op, reg, offset): return op << 48 | offset << 20 | PT << 16 | RZ << 8 | reg                                                  # LDL.B32 / STL.B32


# Ampere (hi, lo)
LEA_R2_R6_UR4_4 = (0x000fc200078000ff | 4 << 11, 0x0000000406027c11)   # LEA R2, P0, R6, UR4, 0x4: (R6 << 4) + UR4
MOV_R3_UR5 = (0x000fe20008000000, 0x0000000500037c02)                 # MOV R3, UR5: the address's high word
LDG_R5_R2 = (0x000ea200001e8900, 0x0000000002057981)                  # LDG.E R5, [R2.64]


def inst(hi, lo): return struct.pack('<QQ', lo, hi)


@unittest.skipUnless(os.environ.get('DMSH_TEST_XLATE'), 'set DMSH_TEST_XLATE to the offline translator')
class StorageOffset(unittest.TestCase):
    def translate(self, job, code_bytes):   # the translator's report and the shader's Metal source
        with tempfile.TemporaryDirectory(prefix='storage_offset_') as d:
            work = Path(d); (work / 'k.bin').write_bytes(code_bytes)
            (work / 'jobs.json').write_text(json.dumps([dict(key='k', code=str(work / 'k.bin'), tex={}, img={}, attr={}, fout={}, local=[32, 1, 1], debug=True, **job)]))
            r = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(work / 'jobs.json'), d], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            res = json.loads((work / 'k.res.json').read_text())
            sys.path.insert(0, str(TOOLS)); import dmsh_geometry
            dmsh_geometry.flatten_sets(work / 'k.spv')
            r = subprocess.run([str(TOOLS / 'spirv_cross_bin/spirv-cross'), '--msl', '--msl-version', dmsh_chain.MSL_VERSION, '--msl-argument-buffers', str(work / 'k.spv')], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return res, r.stdout

    def test_a_shifted_uniform_word_stays_the_offset(self):
        body = (mov_c(1, 3, 0x4), shl_i(1, 1, 4), iadd_c(2, 1, 0, 0x110, cc=True), iadd_c(3, RZ, 0, 0x114, x=True), ldg(4, 2), sts(4, 8), EXIT)
        res, msl = self.translate(dict(stage='cs', shared=0x1000), code(*body))
        self.assertIn((0, 0x110 // 4), [(s['cb_slot'], s['cb_offset']) for s in res['sbufs']])   # the storage buffer at c[0] + 0x110
        self.assertIn('<< 4', msl, msl[:3000])   # the element offset c[3][4] << 4, which the read's word index (>> 2) is taken from

    def test_an_ampere_lea_index_stays_the_offset(self):
        # c0 as test_dmsh_nvn2_buffers.py's: push block 1 at 0x10 holds one buffer entry, mapped to c[24] + 0x100. The address is that entry + (c[3][0x10] << 4)
        body = inst(*ULDC64_C0_10) + inst(*MOV_R6_C3_10) + inst(*LEA_R2_R6_UR4_4) + inst(*MOV_R3_UR5) + inst(*LDG_R5_R2) + inst(*SUATOM_R5) + inst(*A_EXIT)
        res, msl = self.translate(dict(stage='cs', arch='sm86', nvn2_cs=[1, 0, 0, 0x40, 0, 0, 0, 0x10]), body)
        sbufs = [(s['cb_slot'], s['cb_offset'], s.get('handle', False)) for s in res['sbufs']]
        self.assertIn((24, 0x100 // 4), [s[:2] for s in sbufs], sbufs)   # the pushed entry is the base
        self.assertNotIn((3, 0x10 // 4), [s[:2] for s in sbufs], sbufs)   # not c[3][0x10] as a handle
        self.assertIn('<< 4', msl, msl[:3000])

    def test_a_halfword_store_keeps_the_binding_address_low_bits(self):
        # The list is the storage buffer at c[0] + 0x110, which the game binds at any byte address; element tid.x is a 16-bit word at tid.x * 2 bytes from it (the
        # address is that sum, 64 bits, with the carry). Without the job flag sb_unaligned (the profile's shader_sb_unaligned) the offset counts from the exact binding:
        # the word index and the half come from tid.x * 2 alone. With it the binding's address is read from c0 at run time (cp_c0 in the Metal of Maxwell code) and
        # the offset counts from that address rounded down to 16 bytes, so both see the binding's low bits
        body = (s2r_tid(4), shl_i(4, 4, 1), iadd_c(2, 4, 0, 0x110, cc=True), iadd_c(3, RZ, 0, 0x114, x=True), mov32i(5, 0x1234), stg_u16(2, 5), EXIT)
        res, msl = self.translate(dict(stage='cs', shared=0x1000), code(*body))
        self.assertIn((0, 0x110 // 4), [(s['cb_slot'], s['cb_offset']) for s in res['sbufs']])   # the storage buffer at c[0] + 0x110
        self.assertNotIn('cp_c0', msl)   # the binding's address is never read: the half-word's place comes from the offset alone
        self.assertNotIn('& (-16)', msl)
        res, msl = self.translate(dict(stage='cs', shared=0x1000, sb_unaligned=True), code(*body))
        self.assertIn((0, 0x110 // 4), [(s['cb_slot'], s['cb_offset']) for s in res['sbufs']])
        word = r'as_type<int>\(\(\*spvDescriptorSet0\.cp_c0\)\._m0\[17\]\.x\)'   # c0's word at 0x110: the binding's address, as the game set it
        # the full address (tid.x * 2 plus the binding's), then the binding rounded down to the host's storage buffer alignment (QueryHostStorageBufferOffsetAlignment: 16)
        full, rounded = r'int (_\d+) = (_\d+) \+ ' + word + r';', r'int (_\d+) = ' + word + r' & \(-16\);'
        # the offset is one less the other, and it is what the store takes, with the half-word
        self.assertRegex(msl, full + r'\n\s*' + rounded + r'\n\s*int (_\d+) = \1 - \3;\n\s*int (_\d+) = \4;\n\s*int (_\d+) = 4660;\n\s*_\d+\(\5, \6, ')

    def test_embedded_constants_are_not_storage_buffer_bases(self):
        c1 = bytes(0x48) + struct.pack('<2f', 1.0, 2.0)
        body = code(mov_c(1, 3, 4), shl_i(1, 1, 4), iadd_c(2, 1, 1, 0x48),
                    local_word(0xef54, 2, 40), local_word(0xef44, 6, 40), mov_c(7, 3, 8),
                    ldg(4, 6), sts(4, 8), EXIT)
        res, _ = self.translate(dict(stage='cs', c1=c1.hex(), shared=0x1000), body)
        self.assertEqual([s['cb_slot'] for s in res['sbufs']], [0xff], res['sbufs'])


if __name__ == '__main__':
    unittest.main()
