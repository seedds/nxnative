"""Synthetic Maxwell tests for buffer-texture handle provenance. Civilization VI's compute handles loaded through c0 must keep their uniform slot and offset.
Demon Slayer's aura shaders merge an embedded c1 literal with a c2 handle. The optional GPU check executes the uniform-handle fetch."""
import json, os, shutil, struct, subprocess, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_dmsh_maxwell_ftz import EXIT, PT, RZ, TOOLS, code, s2r_tid, sts   # noqa: E402
from test_dmsh_storage_offset import iadd_c, ldg, mov_c, shl_i   # noqa: E402
from test_dmsh_hull_cbe import isetp_ne, mov32i, stg   # noqa: E402
sys.path.insert(0, str(TOOLS))
import dmsh_abi as abi, dmsh_chain, dmsh_geometry, dmsh_reflect   # noqa: E402
from dmsh_chain import MAC_METAL   # noqa: E402


def lop_or(rd, a, b): return 0x5c40 << 48 | PT << 48 | 1 << 41 | b << 20 | PT << 16 | a << 8 | rd
def lop_and(rd, a, b): return 0x5c40 << 48 | PT << 48 | b << 20 | PT << 16 | a << 8 | rd
def tld_b(rd, handle): return 0xdd << 56 | PT << 51 | 1 << 31 | handle << 20 | PT << 16 | RZ << 8 | rd   # TLD.B.LZ Rrd, RZ, Rhandle, 1D, x


def kernel(first=12, second=13, offset=24, reverse=False, single=False, dynamic=False, masked=False, base=abi.C0_CS_UBO):
    address = base + abi.C0_ROW * first
    body = [mov_c(2, 0, address), mov_c(3, 0, address + 4), ldg(4, 2)]
    if not single:
        address = base + abi.C0_ROW * second
        if dynamic:
            body += [s2r_tid(1), iadd_c(6, 1, 0, address, cc=True), iadd_c(7, RZ, 0, address + 4, x=True)]
        else:
            body += [mov_c(6, 0, address), mov_c(7, 0, address + 4)]
        body += [ldg(5, 6) | offset << 20]
        if masked:
            body += [mov32i(9, 0xfff00000), lop_and(4, 4, 9), mov32i(9, 0xfffff), lop_and(5, 5, 9)]
        body += [lop_or(8, 5 if reverse else 4, 4 if reverse else 5)]
    body += [tld_b(10, 4 if single else 8), mov_c(20, 0, abi.C0_SSBO_CS), mov_c(21, 0, abi.C0_SSBO_CS + 4), stg(20, 10), EXIT]
    return code(*body)


def spilled_handle_kernel():
    def local_access(opcode, register, byte_offset):
        return opcode << 48 | PT << 16 | RZ << 8 | byte_offset << 20 | register

    # LDL.B32 / STL.B32 through two different words of thread-local memory.
    return code(mov_c(4, 2, 0x168), mov_c(5, 2, 0x570), lop_or(8, 4, 5),
                local_access(0xef54, 8, 36), local_access(0xef44, 9, 36),
                local_access(0xef54, 9, 148), local_access(0xef44, 11, 148), tld_b(10, 11),
                mov_c(20, 0, abi.C0_SSBO_CS), mov_c(21, 0, abi.C0_SSBO_CS + 4), stg(20, 10), EXIT)


RUNNER = r'''#import <Metal/Metal.h>
#include <stdio.h>
int main(int ac, char **av) { @autoreleasepool {
    if (ac != 8) return 2;
    id<MTLDevice> d = MTLCreateSystemDefaultDevice(); NSError *e = nil;
    id<MTLLibrary> l = [d newLibraryWithURL:[NSURL fileURLWithPath:@(av[1])] error:&e];
    if (!l) { puts(e.description.UTF8String); return 2; }
    id<MTLFunction> f = [l newFunctionWithName:@"main0"];
    id<MTLComputePipelineState> p = [d newComputePipelineStateWithFunction:f error:&e];
    if (!p) { puts(e.description.UTF8String); return 2; }
    id<MTLArgumentEncoder> a = [f newArgumentEncoderWithBufferIndex:0];
    id<MTLBuffer> args = [d newBufferWithLength:a.encodedLength options:MTLResourceStorageModeShared];
    id<MTLBuffer> out = [d newBufferWithLength:64 options:MTLResourceStorageModeShared];
    id<MTLBuffer> bias = [d newBufferWithLength:64 options:MTLResourceStorageModeShared];
    id<MTLBuffer> lengths = [d newBufferWithLength:256 options:MTLResourceStorageModeShared];
    ((uint32_t *)lengths.contents)[2 * atoi(av[6]) + 1] = (uint32_t)out.length;
    id<MTLBuffer> driver = atoi(av[7]) < 0 ? nil : [d newBufferWithLength:4096 options:MTLResourceStorageModeShared];
    id<MTLBuffer> data = [d newBufferWithLength:256 options:MTLResourceStorageModeShared];
    ((float *)data.contents)[0] = 37.5f;
    MTLTextureDescriptor *td = [MTLTextureDescriptor textureBufferDescriptorWithPixelFormat:MTLPixelFormatR32Float width:64 resourceOptions:MTLResourceStorageModeShared usage:MTLTextureUsageShaderRead];
    id<MTLTexture> tex = [data newTextureWithDescriptor:td offset:0 bytesPerRow:256];
    [a setArgumentBuffer:args offset:0]; [a setTexture:tex atIndex:atoi(av[2])];
    [a setBuffer:out offset:0 atIndex:atoi(av[3])]; [a setBuffer:bias offset:0 atIndex:atoi(av[4])];
    [a setBuffer:lengths offset:0 atIndex:atoi(av[5])];
    if (driver) [a setBuffer:driver offset:0 atIndex:atoi(av[7])];
    id<MTLCommandBuffer> c = [[d newCommandQueue] commandBuffer]; id<MTLComputeCommandEncoder> ce = [c computeCommandEncoder];
    [ce setComputePipelineState:p]; [ce setBuffer:args offset:0 atIndex:0];
    [ce useResource:tex usage:MTLResourceUsageRead]; [ce useResource:out usage:MTLResourceUsageWrite]; [ce useResource:bias usage:MTLResourceUsageRead];
    [ce useResource:lengths usage:MTLResourceUsageRead];
    if (driver) [ce useResource:driver usage:MTLResourceUsageRead];
    [ce dispatchThreads:MTLSizeMake(1,1,1) threadsPerThreadgroup:MTLSizeMake(1,1,1)]; [ce endEncoding]; [c commit]; [c waitUntilCompleted];
    if (c.error) { puts(c.error.description.UTF8String); return 2; }
    printf("%.1f\n", ((float *)out.contents)[0]); return 0;
} }
'''


@unittest.skipUnless(os.environ.get('DMSH_TEST_XLATE'), 'set DMSH_TEST_XLATE to the offline translator')
class ComputeUniformHandles(unittest.TestCase):
    def translate(self, work, stage='cs', blob=None, **options):
        if blob is None: blob = kernel(**options)
        if stage == 'vs': blob = struct.pack('<I', 1 | 1 << 10) + bytes(0x4c) + blob
        (work / 'k.bin').write_bytes(blob)
        (work / 'jobs.json').write_text(json.dumps([dict(key='k', stage=stage, code=str(work / 'k.bin'), tex={}, img={}, attr={}, fout={}, local=[1, 1, 1], debug=True)]))
        r = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(work / 'jobs.json'), str(work)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        res = json.loads((work / 'k.res.json').read_text())
        dmsh_geometry.flatten_sets(work / 'k.spv')
        r = subprocess.run([str(TOOLS / 'spirv_cross_bin/spirv-cross'), '--msl', '--msl-version', dmsh_chain.MSL_VERSION, '--msl-argument-buffers', '--msl-texture-buffer-native', str(work / 'k.spv')], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return res, r.stdout, dmsh_reflect.reflect('k', stage, r.stdout, res)

    def test_two_words_keep_their_slots_in_both_orders(self):
        for reverse in (False, True):
            for offset in (0, 16, 24, 32, 40):
                with self.subTest(reverse=reverse, offset=offset), tempfile.TemporaryDirectory() as d:
                    res, _, binds = self.translate(Path(d), reverse=reverse, offset=offset)
                    self.assertFalse(any('Failed' in n for n in res['notes']), res['notes'])
                    b, = [b for b in binds if b['kind'] == abi.KIND_TBUF_UBO]
                    self.assertEqual({(b['reg'], b['off']), (b['sreg'], b['soff'])}, {(12, 0), (13, offset)})
                    self.assertIn('tbx', b)

    def test_masked_words_keep_their_slots(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse), tempfile.TemporaryDirectory() as d:
                res, _, binds = self.translate(Path(d), reverse=reverse, masked=True)
                self.assertFalse(any('Failed' in n for n in res['notes']), res['notes'])
                b, = [b for b in binds if b['kind'] == abi.KIND_TBUF_UBO]
                self.assertEqual((b['reg'], b['off'], b['sreg'], b['soff']), (13, 24, 12, 0))

    def test_single_word(self):
        with tempfile.TemporaryDirectory() as d:
            res, _, binds = self.translate(Path(d), single=True, first=0)
            self.assertFalse(any('Failed' in n for n in res['notes']), res['notes'])
            b, = [b for b in binds if b['kind'] == abi.KIND_TBUF_UBO]
            self.assertEqual((b['reg'], b['off']), (0, 0)); self.assertNotIn('sreg', b)

    def test_other_storage_origins_are_not_uniform_handles(self):
        for base in (abi.C0_CS_UBO - abi.C0_ROW, abi.C0_CS_UBO + 4, abi.C0_SSBO_CS):
            with self.subTest(base=base), tempfile.TemporaryDirectory() as d:
                _, _, binds = self.translate(Path(d), single=True, first=0, base=base)
                self.assertFalse(any(b['kind'] == abi.KIND_TBUF_UBO for b in binds), binds)

    def test_reserved_slots_are_not_game_uniform_banks(self):
        with tempfile.TemporaryDirectory() as d:
            _, _, binds = self.translate(Path(d), single=True, first=abi.CBSIZE_SLOTS)
            self.assertFalse(any(b['kind'] == abi.KIND_TBUF_UBO for b in binds), binds)

    def test_dynamic_word_is_not_a_fixed_handle(self):
        with tempfile.TemporaryDirectory() as d:
            res, _, _ = self.translate(Path(d), dynamic=True)
            self.assertTrue(any('Failed' in n for n in res['notes']), res['notes'])

    def test_word_past_the_uniform_address_space_is_not_fixed(self):
        with tempfile.TemporaryDirectory() as d:
            res, _, _ = self.translate(Path(d), offset=65536)
            self.assertTrue(any('Failed' in n for n in res['notes']), res['notes'])

    def test_graphics_c0_is_not_the_compute_uniform_table(self):
        with tempfile.TemporaryDirectory() as d:
            _, _, binds = self.translate(Path(d), stage='vs', single=True)
            self.assertFalse(any(b['kind'] == abi.KIND_TBUF_UBO for b in binds), binds)

    def test_literal_load_does_not_hide_a_guarded_c2_handle(self):
        def if_p1(instruction):
            return instruction & ~(0xf << 16) | 1 << 16

        for bank, has_literals in ((1, True), (1, False), (3, True)):
            with self.subTest(bank=bank, has_literals=has_literals), tempfile.TemporaryDirectory() as d:
                work = Path(d)
                # P0 = tid != 0 guards handle setup. The stricter P1 = tid > 1 guards the fetch,
                # so the earlier LDC reaches the handle phi but cannot supply a handle to the fetch.
                ldc = 0xef94000000070208 | bank << 36   # LDC R8, c[bank][R2]
                skip_setup = 0xe24000000208000f        # @!P0 BRA +0x20
                isetp_gt = 0x5b6903800037010f          # ISETP.GT.AND P1, PT, R1, R3, PT
                blob = code(s2r_tid(1), shl_i(2, 1, 2), ldc, isetp_ne(1, RZ), skip_setup,
                            mov_c(4, 2, 0x178), mov_c(5, 2, 0x568), lop_or(8, 4, 5),
                            mov32i(3, 1), isetp_gt, if_p1(tld_b(10, 8)), if_p1(sts(10, 0)), EXIT)
                (work / 'k.bin').write_bytes(blob)
                job = dict(key='k', stage='cs', code=str(work / 'k.bin'), local=[32, 1, 1], shared=32,
                           c1='00100000' * 32 if has_literals else '')
                (work / 'jobs.json').write_text(json.dumps([job]))
                r = subprocess.run([os.environ['DMSH_TEST_XLATE'], str(work / 'jobs.json'), d], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                res = json.loads((work / 'k.res.json').read_text())
                lost = any('Failed to find handle source' in note for note in res['notes'])
                if bank == 1 and has_literals:
                    self.assertFalse(lost, res['notes'])
                    texture, = res['textures']
                    self.assertEqual((texture['cbuf_slot'], texture['handle'], texture['array']), (0x30002, 0x1056805e, 1))
                else:
                    self.assertTrue(lost, res['notes'])
                    self.assertEqual(res['textures'], [])

    def test_dynamic_c2_slot_array_proof(self):
        # Choose between two constant-buffer handle words via a branch phi:
        #   if (tid != 0) R4 = c[b0][off0] else R4 = c[b1][off1]; TLD.B R10, RZ, R4
        def pc(i): return (i // 3) * 32 + 8 + (i % 3) * 8
        def bra(pred, src_i, dst_i):
            delta = (pc(dst_i) - (pc(src_i) + 8)) & 0xffffff
            return 0xe240 << 48 | delta << 20 | pred << 16 | 0xf

        def phi_blob(b0, off0, b1, off1, extra=None):
            # 0: s2r, 1: isetp, 2: @!P0 bra 5, 3: mov then, 4: bra 6, 5: mov else, 6: tld_b
            ops = [s2r_tid(1), isetp_ne(1, RZ), bra(8, 2, 5),
                   mov_c(4, b0, off0), bra(PT, 4, 6),
                   mov_c(4, b1, off1),
                   tld_b(10, 4)]
            if extra is not None:
                eb0, eoff0, eb1, eoff1 = extra
                # 7: @!P0 bra 10, 8: mov then, 9: bra 11, 10: mov else, 11: tld_b, 12: sts
                ops += [bra(8, 7, 10), mov_c(5, eb0, eoff0), bra(PT, 9, 11),
                        mov_c(5, eb1, eoff1), tld_b(11, 5), sts(11, 4)]
            ops += [sts(10, 0), EXIT]
            return code(*ops)

        cases = [
            ('separate_c2_slots', (2, abi.C2_SEPTEX, 2, abi.C2_SEPTEX + abi.C2_ROW), None, True),
            ('combined_c2_slots', (2, abi.C2_TEX, 2, abi.C2_TEX + abi.C2_ROW * 31), None, True),
            ('c2_slot_32_out_of_range', (2, abi.C2_SEPTEX, 2, abi.C2_SEPTEX + abi.C2_ROW * 32), None, False),
            ('c2_image_table_word', (2, abi.C2_IMG, 2, abi.C2_IMG + abi.C2_ROW), None, False),
            ('game_uniform_bank', (3, 0, 3, 8), None, False),
            ('mixed_proven_and_unproven', (2, abi.C2_SEPTEX, 2, abi.C2_SEPTEX + abi.C2_ROW), (3, 0, 3, 8), False),
        ]
        for label, first, extra, want_proven in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as d:
                res, _, binds = self.translate(Path(d), blob=phi_blob(*first, extra=extra))
                dyn = [t for t in res['textures'] if t['cbuf_slot'] == 0 and t['handle'] == 0x40000000 and t['array'] == 32]
                self.assertTrue(dyn, res)
                self.assertEqual(all(t.get('c2_slots') is True for t in dyn), want_proven, dyn)
                tb = [b for b in binds if b['msl_name'].endswith('_tb_cb0_40000000')]
                self.assertEqual(len(tb), 1, binds)
                if want_proven:
                    self.assertEqual(tb[0]['kind'], abi.KIND_TEX_C2D, tb[0])
                    self.assertIn('tbx', tb[0])
                else:
                    self.assertEqual((tb[0]['kind'], tb[0].get('reg')), (abi.KIND_TBUF, None), tb[0])

        # Nested phi combining separate-texture | separate-sampler words (proven c2_slots) vs a constant sampler ID (resolved statically by TryTableHandle)
        def nested_or_blob(const_sampler):
            # P0 = tid != 0, P1 = (tid & 2) != 0 (via isetp_ne on R2)
            # if P0: { if P1: R4 = c2[0x168] | samp0 else: R4 = c2[0x170] | samp1 } else: R4 = c2[0x178]
            if const_sampler:
                s0 = mov32i(6, 0x10500000)
                s1 = mov32i(7, 0x10600000)
            else:
                s0 = mov_c(6, 2, abi.C2_SAMP)
                s1 = mov_c(7, 2, abi.C2_SAMP + abi.C2_ROW)
            # 0: s2r R1, 1: isetp P0, R1!=0, 2: mov32i R2, 2, 3: lop_and R2, R1, R2,
            # 4: isetp P1, R2!=0 (bit 3 = P1), 5: @!P0 bra 15, 6: @!P1 bra 11,
            # 7: mov_c R4, c2[0x168], 8: s0, 9: lop_or R4, R4, R6, 10: bra 14 (inner join),
            # 11: mov_c R4, c2[0x170], 12: s1, 13: lop_or R4, R4, R7, 14: bra 16 (outer join),
            # 15: mov_c R4, c2[0x178], 16: tld_b R10, R4, 17: sts, 18: exit
            isetp_p1 = isetp_ne(2, RZ) | (1 << 3)
            ops = [s2r_tid(1), isetp_ne(1, RZ), mov32i(2, 2), lop_and(2, 1, 2),
                   isetp_p1, bra(8, 5, 15), bra(9, 6, 11),
                   mov_c(4, 2, abi.C2_SEPTEX), s0, lop_or(4, 4, 6), bra(PT, 10, 14),
                   mov_c(4, 2, abi.C2_SEPTEX + abi.C2_ROW), s1, lop_or(4, 4, 7), bra(PT, 14, 16),
                   mov_c(4, 2, abi.C2_SEPTEX + abi.C2_ROW * 2),
                   tld_b(10, 4), sts(10, 0), EXIT]
            return code(*ops)

        with self.subTest(label='nested_c2_or_sampler'), tempfile.TemporaryDirectory() as d:
            res, _, binds = self.translate(Path(d), blob=nested_or_blob(False))
            dyn = [t for t in res['textures'] if t['cbuf_slot'] == 0 and t['handle'] == 0x40000000 and t['array'] == 32]
            self.assertTrue(dyn, res)
            self.assertTrue(all(t.get('c2_slots') is True for t in dyn), dyn)
            tb = [b for b in binds if b['msl_name'].endswith('_tb_cb0_40000000')]
            self.assertEqual(len(tb), 1, binds)
            self.assertEqual(tb[0]['kind'], abi.KIND_TEX_C2D, tb[0])

        with self.subTest(label='nested_const_sampler_resolved_statically'), tempfile.TemporaryDirectory() as d:
            res, _, binds = self.translate(Path(d), blob=nested_or_blob(True))
            self.assertFalse(any(t['cbuf_slot'] == 0 and t['handle'] == 0x40000000 for t in res['textures']), res)
            tbufs = sorted(b['reg'] for b in binds if b['kind'] == abi.KIND_TBUF)
            self.assertEqual(tbufs, [128, 129, 130], binds)

    def test_chained_same_predicate_handle_copy_resolves_statically(self):
        # Unreal Niagara pattern (issue #3718): handle built and copied under the same predicate while the register holds unrelated arithmetic on the untaken path.
        # Utils.FindLastOperation must follow chained matching-condition phis so TryConvertBindless resolves the read to a single static binding.
        def pred(ins, p): return (ins & ~(0xf << 16)) | p << 16
        def mov_r(rd, rb, p=PT): return 0x5c98 << 48 | 0xf << 39 | rb << 20 | p << 16 | rd
        def pc(i): return (i // 3) * 32 + 8 + (i % 3) * 8
        def bra(p, src_i, dst_i):
            delta = (pc(dst_i) - (pc(src_i) + 8)) & 0xffffff
            return 0xe240 << 48 | delta << 20 | p << 16 | 0xf

        # R6 holds a nested phi of unrelated values on the untaken path (if P1: R6 = tid + 1 else R6 = tid + 2),
        # then under @!P0: R4 = c2[0x180]; R4 |= c2[0x578]; R6 = R4; TLD.B R10, RZ, R6.
        isetp_p1 = isetp_ne(2, RZ) | (1 << 3)
        ops = [
            s2r_tid(1), isetp_ne(1, RZ), mov32i(2, 2), lop_and(2, 1, 2), isetp_p1,
            bra(9, 5, 8), iadd_c(6, 1, 3, 0), bra(PT, 7, 9), iadd_c(6, 1, 3, 4),
            pred(mov_c(4, 2, abi.C2_SEPTEX + abi.C2_ROW * 3), 8),
            mov_c(5, 2, abi.C2_SAMP + abi.C2_ROW * 2),
            pred(lop_or(4, 4, 5), 8),
            mov_r(6, 4, 8),
            pred(tld_b(10, 6), 8),
            sts(10, 0), EXIT,
        ]
        with tempfile.TemporaryDirectory() as d:
            res, _, binds = self.translate(Path(d), blob=code(*ops))
            self.assertFalse(any('Failed to find handle source' in n for n in res['notes']), res['notes'])
            self.assertFalse(any('Bindless handle' in n for n in res['notes']), res['notes'])
            self.assertFalse(any(t['cbuf_slot'] == 0 and t['handle'] == 0x40000000 for t in res['textures']), res)
            tbufs = [b for b in binds if b['kind'] == abi.KIND_TBUF]
            self.assertEqual([b['reg'] for b in tbufs], [131], binds)

    def test_nested_phi_with_non_handle_falls_back_to_table_handle(self):
        # A 2-level nested phi merging non-handle arithmetic with a c[2] handle under a different predicate (so FindLastOperation cannot match it)
        # must NOT be accepted by IsBindlessHandleAllowed; TryTableHandle resolves it statically instead of emitting an unproven cb0_40000000 array.
        def pred(ins, p): return (ins & ~(0xf << 16)) | p << 16
        def mov_r(rd, rb, p=PT): return 0x5c98 << 48 | 0xf << 39 | rb << 20 | p << 16 | rd
        def pc(i): return (i // 3) * 32 + 8 + (i % 3) * 8
        def bra(p, src_i, dst_i):
            delta = (pc(dst_i) - (pc(src_i) + 8)) & 0xffffff
            return 0xe240 << 48 | delta << 20 | p << 16 | 0xf

        isetp_p1 = isetp_ne(2, RZ) | (1 << 3)
        ops = [
            s2r_tid(1), isetp_ne(1, RZ), mov32i(2, 2), lop_and(2, 1, 2), isetp_p1,
            bra(9, 5, 8), iadd_c(6, 1, 3, 0), bra(PT, 7, 9), iadd_c(6, 1, 3, 4),
            pred(mov_c(4, 2, abi.C2_SEPTEX + abi.C2_ROW * 3), 8),
            mov_c(5, 2, abi.C2_SAMP + abi.C2_ROW * 2),
            pred(lop_or(4, 4, 5), 8),
            mov_r(6, 4, 8),
            pred(tld_b(10, 6), 9),   # different predicate @!P1: FindLastOperation cannot match @!P0
            sts(10, 0), EXIT,
        ]
        with tempfile.TemporaryDirectory() as d:
            res, _, binds = self.translate(Path(d), blob=code(*ops))
            self.assertFalse(any('Failed to find handle source' in n for n in res['notes']), res['notes'])
            self.assertTrue(any('Bindless handle taken from the one constant buffer handle' in n for n in res['notes']), res['notes'])
            self.assertFalse(any(t['cbuf_slot'] == 0 and t['handle'] == 0x40000000 for t in res['textures']), res)
            tbufs = [b for b in binds if b['kind'] == abi.KIND_TBUF]
            self.assertEqual([b['reg'] for b in tbufs], [131], binds)

    @unittest.skipUnless(os.environ.get('DMSH_TEST_GPU') == '1' and shutil.which('xcrun'), 'set DMSH_TEST_GPU=1 on a Mac with Xcode')
    def test_translated_fetch_on_gpu(self):
        with tempfile.TemporaryDirectory() as d:
            work = Path(d); _, msl, binds = self.translate(work)
            self.run_fetch(work, msl, binds, abi.KIND_TBUF_UBO)

    @unittest.skipUnless(os.environ.get('DMSH_TEST_GPU') == '1' and shutil.which('xcrun'), 'set DMSH_TEST_GPU=1 on a Mac with Xcode')
    def test_spilled_descriptor_fetch_on_gpu(self):
        with tempfile.TemporaryDirectory() as d:
            work = Path(d); res, msl, binds = self.translate(work, blob=spilled_handle_kernel())
            self.assertFalse(any('Failed to find handle source' in note for note in res['notes']), res['notes'])
            texture, = [b for b in binds if b['kind'] == abi.KIND_TBUF]
            self.assertEqual(texture['reg'], 128)
            self.run_fetch(work, msl, binds, abi.KIND_TBUF)

    def run_fetch(self, work, msl, binds, texture_kind):
        (work / 'k.metal').write_text(msl); (work / 'r.m').write_text(RUNNER)
        subprocess.run(MAC_METAL + [str(work / 'k.metal'), '-o', str(work / 'k.air')], check=True, capture_output=True)
        subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(work / 'k.air'), '-o', str(work / 'k.metallib')], check=True, capture_output=True)
        subprocess.run(['clang', '-fobjc-arc', '-framework', 'Metal', '-framework', 'Foundation', str(work / 'r.m'), '-o', str(work / 'r')], check=True, capture_output=True)
        resources = {b['kind']: b for b in binds}
        ids = [str(resources[k]['arg_id']) for k in (texture_kind, abi.KIND_SBUF, abi.KIND_TBIAS, abi.KIND_SBLEN)]
        driver = resources.get(abi.KIND_DRVCB, {})
        ids.extend((str(resources[abi.KIND_SBUF]['sbx']), str(driver.get('arg_id', -1))))
        r = subprocess.run([str(work / 'r'), str(work / 'k.metallib'), *ids], capture_output=True, text=True, timeout=30)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, '37.5'), r.stdout + r.stderr)


if __name__ == '__main__':
    unittest.main()
