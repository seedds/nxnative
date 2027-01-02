"""Fixed storage-buffer pointer sources through the real translator and reflection.
Discovery is metadata only: scalar and vector accesses keep the raw pool table.
"""
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_dmsh_storage_offset as storage_offset  # noqa: E402
from test_dmsh_storage_offset import ldg, mov_c  # noqa: E402
from test_dmsh_maxwell_ftz import EXIT, code, sts, s2r_tid, fsetp  # noqa: E402
from dmsh_reflect import reflect  # noqa: E402


@unittest.skipUnless(os.environ.get('DMSH_TEST_XLATE'), 'set DMSH_TEST_XLATE to the offline translator')
class RawPointers(unittest.TestCase):
    def test_mixed_traced_and_loaded_pointer_paths(self):
        def predicated_mov(rd, src): return 0x5c98 << 48 | 0xf << 39 | src << 20 | rd  # @P0 MOV rd, src
        body = (s2r_tid(1), fsetp(1, 255), mov_c(2, 0, 0x310), mov_c(3, 0, 0x314), ldg(4, 2), ldg(5, 2) | 4 << 20,
                mov_c(6, 0, 0x310), mov_c(7, 0, 0x314), predicated_mov(6, 4), predicated_mov(7, 5), ldg(8, 6), sts(8, 0), EXIT)
        res, msl = storage_offset.StorageOffset.translate(self, dict(stage='cs', shared=0x1000), code(*body))
        self.assertTrue(any('some paths only' in n for n in res['notes']))
        table = [b for b in reflect('k', 'cs', msl, res) if b['kind'] == 'gmem_map']
        self.assertEqual(table[0]['pointers'], [[0, 0]])

    def test_complementary_predicated_pointer_loads_drop_spurious_gmem(self):
        # BotW cs_effect.bin pattern: r6..r7 previously hold an unrelated value (e.g. thread IDs),
        # then @P0 and @!P0 both load storage-buffer addresses (with an intervening @P0 diamond).
        # The prior value in r6..r7 is unreachable on every runtime path, so no gmem_map fallback is emitted.
        def pmov_c(pred, rd, slot, off): return (mov_c(rd, slot, off) & ~(0xf << 16)) | (pred << 16)
        def pmov_r(pred, rd, src): return 0x5c98 << 48 | 0xf << 39 | src << 20 | pred << 16 | rd
        body = (
            s2r_tid(6), s2r_tid(7), s2r_tid(1), fsetp(1, 255),
            pmov_c(0, 6, 0, 0x310), pmov_c(0, 7, 0, 0x314),    # @P0  MOV r6..r7, c[0][0x310..0x314]
            pmov_r(0, 9, 1),                                    # intervening @P0 diamond
            pmov_c(8, 6, 0, 0x310), pmov_c(8, 7, 0, 0x314),    # @!P0 MOV r6..r7, c[0][0x310..0x314]
            ldg(8, 6), sts(8, 0), EXIT,
        )
        res, msl = storage_offset.StorageOffset.translate(self, dict(stage='cs', shared=0x1000), code(*body))
        self.assertFalse(any('some paths only' in n for n in res['notes']), res['notes'])
        bindings = reflect('k', 'cs', msl, res)
        self.assertEqual([b['kind'] for b in bindings], ['sblen', 'drvcb', 'sbuf'])

    def test_complementary_predicated_two_storage_buffers_drop_gmem(self):
        # @P0 loads sbuf 0 and @!P0 loads sbuf 1 over unrelated prior register values: both paths are traced.
        def pmov_c(pred, rd, slot, off): return (mov_c(rd, slot, off) & ~(0xf << 16)) | (pred << 16)
        body = (
            s2r_tid(6), s2r_tid(7), s2r_tid(1), fsetp(1, 255),
            pmov_c(0, 6, 0, 0x310), pmov_c(0, 7, 0, 0x314),
            pmov_c(8, 6, 0, 0x320), pmov_c(8, 7, 0, 0x324),
            ldg(8, 6), sts(8, 0), EXIT,
        )
        res, msl = storage_offset.StorageOffset.translate(self, dict(stage='cs', shared=0x1000), code(*body))
        self.assertFalse(any('some paths only' in n for n in res['notes']), res['notes'])
        bindings = reflect('k', 'cs', msl, res)
        self.assertEqual([b['kind'] for b in bindings], ['sblen', 'drvcb', 'sbuf', 'sbuf'])

    def test_non_complementary_predicates_keep_gmem_fallback(self):
        # Negative soundness check: @P0 and @P1 are independent predicates, so (!P0 && !P1) still reaches
        # the loaded pointer in r6..r7 and MUST keep the gmem_map fallback.
        def pmov_c(pred, rd, slot, off): return (mov_c(rd, slot, off) & ~(0xf << 16)) | (pred << 16)
        fsetp_p1 = (fsetp(2, 255) & ~(7 << 3)) | (1 << 3)
        body = (
            s2r_tid(1), s2r_tid(2), fsetp(1, 255), fsetp_p1,
            mov_c(4, 0, 0x310), mov_c(5, 0, 0x314), ldg(6, 4), ldg(7, 4) | 4 << 20,
            pmov_c(0, 6, 0, 0x310), pmov_c(0, 7, 0, 0x314),    # @P0
            pmov_c(1, 6, 0, 0x310), pmov_c(1, 7, 0, 0x314),    # @P1 (not !P0)
            ldg(8, 6), sts(8, 0), EXIT,
        )
        res, msl = storage_offset.StorageOffset.translate(self, dict(stage='cs', shared=0x1000), code(*body))
        self.assertTrue(any('some paths only' in n for n in res['notes']), res['notes'])
        bindings = reflect('k', 'cs', msl, res)
        self.assertIn('gmem_map', [b['kind'] for b in bindings])

    def test_redefined_predicate_keeps_gmem_fallback(self):
        # Negative soundness check: P0 is redefined between @P0 and @!P0 (different SSA predicates),
        # so (old P0 == false && new P0 == true) still reaches the loaded pointer in r6..r7 and MUST keep gmem_map.
        def pmov_c(pred, rd, slot, off): return (mov_c(rd, slot, off) & ~(0xf << 16)) | (pred << 16)
        body = (
            s2r_tid(1), s2r_tid(2), fsetp(1, 255),
            mov_c(4, 0, 0x310), mov_c(5, 0, 0x314), ldg(6, 4), ldg(7, 4) | 4 << 20,
            pmov_c(0, 6, 0, 0x310), pmov_c(0, 7, 0, 0x314),    # @P0 (first P0)
            fsetp(2, 255),                                      # redefines P0!
            pmov_c(8, 6, 0, 0x310), pmov_c(8, 7, 0, 0x314),    # @!P0 (second P0)
            ldg(8, 6), sts(8, 0), EXIT,
        )
        res, msl = storage_offset.StorageOffset.translate(self, dict(stage='cs', shared=0x1000), code(*body))
        self.assertTrue(any('some paths only' in n for n in res['notes']), res['notes'])
        bindings = reflect('k', 'cs', msl, res)
        self.assertIn('gmem_map', [b['kind'] for b in bindings])

    def test_scalar_and_vector_loads_discover_the_same_pointer(self):
        for words, size in ((1, 4), (2, 5), (4, 6)):
            with self.subTest(words=words):
                # c0 + 0x310 is compute storage slot 0. Its words at bytes 8 and 12 hold the address of a second, otherwise untraceable buffer.
                raw = (ldg(8, 4) & ~(7 << 48)) | size << 48
                body = (mov_c(2, 0, 0x310), mov_c(3, 0, 0x314), ldg(4, 2) | 8 << 20, ldg(5, 2) | 12 << 20, raw,
                        *(sts(8 + k, k * 4) for k in range(words)), EXIT)
                res, msl = storage_offset.StorageOffset.translate(self, dict(stage='cs', shared=0x1000), code(*body))
                bindings = reflect('k', 'cs', msl, res)
                self.assertEqual([b['kind'] for b in bindings], ['sblen', 'sbuf', 'gmem_map'])
                self.assertEqual(bindings[2]['pointers'], [[0, 8]])
                self.assertEqual(len([n for n in res['notes'] if 'gptr site ' in n]), 1)
                if words > 1:
                    self.assertIn(f'reinterpret_cast<const device uint{words}*>', msl)


if __name__ == '__main__':
    unittest.main()
