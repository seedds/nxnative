"""Production reflection conversion with synthetic translator descriptors."""
from pathlib import Path
import sys
import unittest

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))
import dmsh_abi
import dmsh_reflect


REFLECT = dmsh_reflect.reflect


def bindings(stage, offsets, flags, cb_slot=0):
    source = 'struct spvDescriptorSetBuffer0\n{\n' + ''.join(
        f'    device uint* gp_s{i} [[id({i})]];\n' for i in range(len(offsets))) + '};\n'
    res = {'sbufs': [{'binding': 40 + i, 'slot': i, 'cb_slot': cb_slot,
                      'cb_offset': off // 4, 'flags': flag}
                     for i, (off, flag) in enumerate(zip(offsets, flags))]}
    return REFLECT('synthetic', stage, source, res)


class StorageBuffers(unittest.TestCase):
    def test_geometry_driver_table_offsets(self):
        got = bindings('gs', [0x410, 0x430], [1, 1])
        self.assertEqual([(b['kind'], b['reg']) for b in got], [('sbuf', 0), ('sbuf', 2)])

    def test_write_flag_from_translator_json(self):
        # BufferUsageFlags.Write = 1 << 0; Program.cs serializes it unchanged.
        got = bindings('cs', [0x310, 0x320], [1, 0])
        self.assertEqual([b['rw'] for b in got], [True, False])

    def test_write_flag_for_address_in_guest_uniform(self):
        got = bindings('gs', [0x38], [1], cb_slot=3)
        self.assertEqual((got[0]['kind'], got[0]['reg'], got[0]['off'], got[0]['rw']),
                         ('sbuf_ubo', 0, 0x38, True))

    def test_existing_stage_tables(self):
        for stage, base in [('vs', 0x110), ('cs', 0x310), ('ps', 0x510)]:
            with self.subTest(stage=stage):
                got = bindings(stage, [base, base + 15 * 16], [0, 0])
                self.assertEqual([b['reg'] for b in got], [0, 15])

    def test_unknown_or_unaligned_offsets_stay_unresolved(self):
        self.assertIsNone(bindings('gs', [0x414], [1])[0]['reg'])
        self.assertIsNone(bindings('hs', [0x410], [1])[0]['reg'])


class BufferImageOffsets(unittest.TestCase):
    # The translator gives each buffer image an index in the offset table (Program.cs "tbx", TranslationFlags.MetalBufferImageBias), and the reflection
    # gives it to the image's binding, found by the slot and the handle its name carries; the table itself is bank DMSH_TBIAS_BANK
    def test_offset_table_and_image_indices(self):
        source = ('struct spvDescriptorSetBuffer0\n{\n'
                  f'    constant _17* cp_c{dmsh_abi.TBIAS_BANK} [[id(0)]];\n'
                  '    texture_buffer<uint, access::read_write> cp_i_tcb_48_r32ui [[id(1)]];\n'
                  '    texture2d<uint, access::write> cp_i_tcb_4A_r32ui [[id(2)]];\n'
                  '    texture_buffer<uint, access::write> cp_i_cb3_A_r32ui [[id(3)]];\n'
                  '    texture_buffer<uint, access::write> cp_i_tcb_4C_r32ui [[id(4)]];\n'
                  '    texture2d<float, access::write> cp_i_cb24_44_ [[id(5)]];\n'
                  '    texture_buffer<uint, access::read_write> cp_i_cb24_48_r32ui [[id(6)]];\n'
                  '    texture2d<float, access::write> cp_i_cb24_200_ [[id(7)]];\n'
                  '};\n'
                  'void f() { cp_i_cb24_48_r32ui.atomic_fetch_add(0, 1u); }\n')
        res = {'sbufs': [], 'images': [
            {'binding': 1, 'cbuf_slot': -1, 'handle': 0x48, 'tbx': 0},
            {'binding': 2, 'cbuf_slot': -1, 'handle': 0x4A},
            {'binding': 3, 'cbuf_slot': 3, 'handle': 0xA, 'tbx': 1},
            {'binding': 4, 'cbuf_slot': -1, 'handle': 0x4C},   # past the table: no index
            {'binding': 5, 'cbuf_slot': 24, 'handle': 0x44},
            {'binding': 6, 'cbuf_slot': 24, 'handle': 0x48, 'tbx': 2}]}
        got = REFLECT('synthetic', 'cs', source, res)
        self.assertEqual([(b['kind'], b.get('tbx')) for b in got],
                         [(dmsh_abi.KIND_TBIAS, None), (dmsh_abi.KIND_IMG, 0), (dmsh_abi.KIND_IMG, None), (dmsh_abi.KIND_IMG_UBO, 1), (dmsh_abi.KIND_IMG, None),
                          (dmsh_abi.KIND_IMG_PUSH, None), (dmsh_abi.KIND_IMG_PUSH, 2), (dmsh_abi.KIND_IMG, None)])
        self.assertEqual([b.get('reg') for b in got[1:5]], [0, 1, 0, 2])
        self.assertEqual((got[5]['off'], got[5].get('reg'), got[5].get('atomic')), (0x110, None, None))
        self.assertEqual((got[6]['off'], got[6].get('reg'), got[6].get('atomic')), (0x120, None, True))
        self.assertIsNone(got[7].get('reg'))   # past DMSH_PUSH_BLOCKS * DMSH_PUSH_SIZE stays unresolved

    def test_slot_must_match(self):   # the same handle word in another constant buffer is another image
        res = {'images': [{'binding': 1, 'cbuf_slot': 3, 'handle': 0x48, 'tbx': 0}]}
        self.assertIsNone(dmsh_reflect.buffer_image_bias('cp_i_tcb_48_r32ui', res))
        self.assertEqual(dmsh_reflect.buffer_image_bias('cp_i_cb3_48_r32ui', res), 0)

    def test_buffer_texture_keeps_both_words_of_a_separate_handle(self):
        source = ('struct spvDescriptorSetBuffer0\n{\n'
                  '    texture_buffer<float> vp_t_cb1114127_10030000 [[id(0)]];\n'
                  '    texture_buffer<float> vp_t_cb15_0 [[id(1)]];\n'
                  '};\n')
        got = REFLECT('synthetic', 'vs', source, {'sbufs': []})
        self.assertEqual((got[0]['kind'], got[0]['reg'], got[0]['off'], got[0]['sreg'], got[0]['soff']),
                         ('tbuf_ubo', 12, 0, 13, 48))
        self.assertEqual((got[1]['kind'], got[1]['reg'], got[1]['off']), ('tbuf_ubo', 12, 0))
        self.assertNotIn('soff', got[1])

    def test_buffer_texture_indices(self):
        # A buffer texture read through a texture slot (c2 word 8: slot 0) or through a handle in a uniform buffer gets its index from the translator's textures, never from an
        # image with the same handle
        source = ('struct spvDescriptorSetBuffer0\n{\n'
                  f'    constant _17* cp_c{dmsh_abi.TBIAS_BANK} [[id(0)]];\n'
                  '    texture_buffer<float> cp_t_tcb_8 [[id(1)]];\n'
                  '    texture_buffer<uint> cp_t_cb3_A [[id(2)]];\n'
                  '    texture2d<float> cp_t_tcb_A [[id(3)]];\n'
                  '};\n')
        res = {'sbufs': [], 'images': [{'binding': 9, 'cbuf_slot': -1, 'handle': 0x8, 'tbx': 3}], 'textures': [
            {'binding': 1, 'cbuf_slot': -1, 'handle': 0x8, 'tbx': 0},
            {'binding': 2, 'cbuf_slot': 3, 'handle': 0xA, 'tbx': 1},
            {'binding': 3, 'cbuf_slot': -1, 'handle': 0xA}]}
        got = REFLECT('synthetic', 'cs', source, res)
        self.assertEqual([(b['kind'], b.get('tbx')) for b in got],
                         [(dmsh_abi.KIND_TBIAS, None), (dmsh_abi.KIND_TBUF, 0), (dmsh_abi.KIND_TBUF_UBO, 1), (dmsh_abi.KIND_TEX, None)])
        self.assertIsNone(dmsh_reflect.buffer_image_bias('cp_t_cb4_A', res))   # another uniform slot
        self.assertEqual(got[0]['n'], 4)   # the table's length: entries 0 to 3 in one uint4 (the image's entry 3 counts)

    def test_wrapped_buffer_fetch_offsets(self):
        source = ('struct spvDescriptorSetBuffer0\n{\n'
                  f'    constant _17* cp_c{dmsh_abi.TBIAS_BANK} [[id(0)]];\n'
                  '    texture2d<uint> cp_t_tcb_8 [[id(1)]];\n'
                  '};\n')
        res = {'sbufs': [], 'textures': [{'binding': 1, 'cbuf_slot': -1, 'handle': 8, 'array': 1, 'tbx': 0, 'row_bias': True}]}
        got = REFLECT('synthetic', 'cs', source, res)
        self.assertEqual(got[0]['n'], 4)   # lead and logical width, padded to uint4
        self.assertEqual((got[1]['tbx'], got[1]['fetch1d']), (0, True))

    def test_buffer_texture_arrays(self):
        # An array of buffer textures (a proven c2 dynamic slot array, cb0_40000000; an array of the driver table's handles, cb2) takes an entry per element from its first;
        # an unproven cb0_40000000 array stays unresolved (tbuf with reg=None / '?') and is refused at load time
        source = ('struct spvDescriptorSetBuffer0\n{\n'
                  f'    constant _17* vp_c{dmsh_abi.TBIAS_BANK} [[id(0)]];\n'
                  '    array<texture_buffer<float>, 32> vp_tb_cb0_40000000 [[id(1)]];\n'
                  '    array<sampler, 32> vp_s_cb0_40000000 [[id(33)]];\n'
                  '    array<texture2d<float>, 32> vp_t2d_cb0_40000000 [[id(65)]];\n'
                  '    array<texture_buffer<uint>, 301> vp_tb_cb2_0 [[id(97)]];\n'
                  '};\n')
        res = {'sbufs': [], 'images': [], 'textures': [
            {'binding': 1, 'type': 6, 'cbuf_slot': 0, 'handle': 0x40000000, 'array': 32, 'tbx': 0, 'c2_slots': True},
            {'binding': 33, 'type': 0, 'cbuf_slot': 0, 'handle': 0x40000000, 'array': 32, 'c2_slots': True},
            {'binding': 65, 'type': 2, 'cbuf_slot': 0, 'handle': 0x40000000, 'array': 32},
            {'binding': 97, 'type': 6, 'cbuf_slot': 2, 'handle': 0, 'array': 301, 'tbx': 32}]}
        got = {b['msl_name']: b for b in REFLECT('synthetic', 'vs', source, res)}
        self.assertEqual(got[f'vp_c{dmsh_abi.TBIAS_BANK}']['n'], 336)   # 32 + 301 entries, to whole uint4s
        self.assertEqual((got['vp_tb_cb0_40000000']['kind'], got['vp_tb_cb0_40000000'].get('tbx')), (dmsh_abi.KIND_TEX_C2D, 0))
        self.assertEqual(got['vp_s_cb0_40000000']['kind'], dmsh_abi.KIND_SAMP_C2D)
        self.assertIsNone(got['vp_t2d_cb0_40000000'].get('tbx'))
        self.assertEqual((got['vp_tb_cb2_0']['kind'], got['vp_tb_cb2_0'].get('tbx')), (dmsh_abi.KIND_TEX_C2A, 32))
        # Without c2_slots proof, cb0_40000000 stays unresolved so the host rejects it
        unproven = {'sbufs': [], 'images': [], 'textures': [
            {'binding': 1, 'type': 6, 'cbuf_slot': 0, 'handle': 0x40000000, 'array': 32, 'tbx': 0},
            {'binding': 33, 'type': 0, 'cbuf_slot': 0, 'handle': 0x40000000, 'array': 32}]}
        got_u = {b['msl_name']: b for b in REFLECT('synthetic', 'vs', source, unproven)}
        self.assertEqual((got_u['vp_tb_cb0_40000000']['kind'], got_u['vp_tb_cb0_40000000'].get('reg')), (dmsh_abi.KIND_TBUF, None))
        self.assertEqual(got_u['vp_s_cb0_40000000']['kind'], dmsh_abi.KIND_UNKNOWN)


class PoolTable(unittest.TestCase):
    # Global memory traced to no storage buffer (Donkey Kong Bananza's gsys vertex shader c9a56f796ea4a4cd): the translator reserves the host's pool table as a storage buffer
    # under the sentinel cb slot; it is not a game buffer, and it writes when one of the notes is a store or an atomic
    def reflect(self, notes):
        source = 'struct spvDescriptorSetBuffer0\n{\n    device uint* vp_s0 [[id(0)]];\n    device uint* vp_s1 [[id(1)]];\n};\n'
        res = {'sbufs': [{'binding': 40, 'slot': 0, 'cb_slot': 0, 'cb_offset': 0x110 // 4, 'flags': 0},
                         {'binding': 41, 'slot': 1, 'cb_slot': dmsh_abi.GMEM_MAP_CB_SLOT, 'cb_offset': 0, 'flags': 0}],
               'notes': notes}
        return REFLECT('synthetic', 'vs', source, res)

    def test_stores_make_it_writable(self):
        got = self.reflect(['Global memory operation "Store" traced to no storage buffer: it goes through the memory pool table.'])
        self.assertEqual([(b['kind'], b.get('reg'), b['rw']) for b in got], [('sbuf', 0, False), ('gmem_map', None, True)])

    def test_atomics_make_it_writable(self):
        got = self.reflect(['Global memory operation "AtomicAdd" traced to no storage buffer: it goes through the memory pool table.'])
        self.assertTrue(got[1]['rw'])

    def test_loads_only_read(self):
        got = self.reflect(['Global memory operation "Load" traced to no storage buffer: it goes through the memory pool table.'])
        self.assertEqual((got[1]['kind'], got[1]['rw']), ('gmem_map', False))

    def test_pointer_sources_use_the_existing_table(self):
        got = self.reflect(['translator: gptr site 1: c0[68] +0', 'translator: gptr site 0: c0[68] +8', 'translator: gptr site 2: c3[14] +16'])
        self.assertEqual([b['kind'] for b in got], ['sbuf', 'gmem_map'])
        self.assertEqual(got[1]['pointers'], [[0, 8], [0, 0]])
        self.assertFalse(got[1]['rw'])

    def test_pointer_sources_follow_each_stage_table(self):
        for stage, base in dmsh_reflect.SSBO.items():
            with self.subTest(stage=stage):
                got = dmsh_reflect.gptr_sites(stage, {'notes': [f'translator: gptr site 0: c0[{(base + dmsh_abi.C0_ROW) // 4}] +32']})
                self.assertEqual(got, [[1, 32]])
        with self.assertRaises(ValueError):
            dmsh_reflect.gptr_sites('vs', {'notes': ['translator: gptr site 1: c0[68] +0']})

    def test_write_log(self):   # the stores also log their pages in a host buffer reserved at offset 1 of the sentinel slot
        source = 'struct spvDescriptorSetBuffer0\n{\n    device uint* vp_s0 [[id(0)]];\n    device uint* vp_s1 [[id(1)]];\n};\n'
        res = {'sbufs': [{'binding': 40, 'slot': 0, 'cb_slot': dmsh_abi.GMEM_MAP_CB_SLOT, 'cb_offset': 0, 'flags': 0},
                         {'binding': 41, 'slot': 1, 'cb_slot': dmsh_abi.GMEM_MAP_CB_SLOT, 'cb_offset': dmsh_abi.GMEM_LOG_CB_OFFSET, 'flags': 1}],
               'notes': ['Global memory operation "Store" traced to no storage buffer: it goes through the memory pool table.']}
        got = REFLECT('synthetic', 'vs', source, res)
        self.assertEqual([(b['kind'], b['rw']) for b in got], [('gmem_map', True), ('gmem_log', True)])


class MemberPrefix(unittest.TestCase):
    def test_matches_the_trailing_member_chain(self):
        # The `a.b.` before a name, as re.search(r'([\w.]+)\.$', code[:at]) found it
        import random, re
        rng = random.Random(7)
        for _ in range(20000):
            code = ''.join(rng.choice('ab_9. ([;') for _ in range(rng.randint(0, 12)))
            m = re.search(r'([\w.]+)\.$', code)
            self.assertEqual(dmsh_reflect._member_prefix(code, len(code)), m.start() if m else len(code), code)
        self.assertEqual(dmsh_reflect._member_prefix('x = spvDescriptorSet0.cp_c0', 22), 4)


class DriverTableBindings(unittest.TestCase):
    def reflect(self, members):
        source = 'struct spvDescriptorSetBuffer0\n{\n' + ''.join(f'    {t} {n} [[id({i})]];\n' for t, n, i in members) + '};\n'
        return REFLECT('synthetic', 'ps', source, {'sbufs': []})

    def test_combined_handles(self):   # Luigi's Mansion 3's shadow cascades: element k = the handle at c2 byte 8k
        got = self.reflect([('array<texture2d_array<float>, 301>', 'fp_t2das_cb2_0', 0), ('array<sampler, 301>', 'fp_t2das_cb2_0Smplr', 301)])
        self.assertEqual([(b['kind'], b['off'], b.get('soff')) for b in got], [('tex_c2a', 0, None), ('samp_c2a', 0, None)])

    def test_one_separate_sampler_word(self):   # EA SPORTS FC 27's lights: texture words from c2 byte 0, the sampler word at c2 byte 0x570 ORed into each
        got = self.reflect([('array<texture2d<float>, 301>', 'fp_t2d_cb196610_10570000', 0), ('array<sampler, 301>', 'fp_t2d_cb196610_10570000Smplr', 301)])
        self.assertEqual([(b['kind'], b['off'], b.get('soff')) for b in got], [('tex_c2a', 0, 0x570), ('samp_c2a', 0, 0x570)])

    def test_sampler_word_in_another_buffer_is_not_a_driver_table_array(self):   # the sampler word in c3 (slots 0x40002): not this form
        got = self.reflect([('array<texture2d<float>, 301>', 'fp_t2d_cb262146_10570000', 0)])
        self.assertNotEqual(got[0]['kind'], 'tex_c2a')

    def test_direct_handle_in_sampler_table(self):
        tex, samp, twin = self.reflect([
            ('texture2d<float>', 'fp_t_tcb_15C', 0),
            ('sampler', 'fp_t_tcb_15CSmplr', 1),
            ('sampler', 'fp_t_tcb_15CSmplr_w', 2),
        ])
        self.assertEqual((tex['kind'], tex['off']), ('tex_c2a', 0x570))
        self.assertEqual((samp['kind'], samp['reg']), ('samp', 1))
        self.assertEqual((twin['kind'], twin['reg'], twin['border_bit']), ('samp', 1, 0))

    def test_direct_handle_outside_sampler_table_stays_unresolved(self):
        tex, samp = self.reflect([('texture2d<float>', 'fp_t_tcb_25A', 0), ('sampler', 'fp_t_tcb_25ASmplr', 1)])
        self.assertEqual((tex['kind'], tex['reg']), ('tex', None))
        self.assertEqual((samp['kind'], samp['reg']), ('samp_tex', None))


class UniformArraysWithDriverSampler(unittest.TestCase):
    def test_sampler_word_in_c2(self):   # Kirby Air Riders' shadows: texture handles in c[6], the separate sampler word at c2 byte 0x570
        source = 'struct spvDescriptorSetBuffer0\n{\n    array<depth2d<float>, 32> fp_t2ds_cb196614_10570000 [[id(0)]];\n    array<sampler, 32> fp_t2ds_cb196614_10570000Smplr [[id(32)]];\n};\n'
        tex, samp = REFLECT('synthetic', 'ps', source, {'sbufs': []})
        self.assertEqual((tex['kind'], tex['reg'], tex['off'], tex.get('soff')), ('tex_ubo', 3, 0, None))
        self.assertEqual((samp['kind'], samp['reg'], samp['off'], samp['soff'], samp['sreg']), ('samp_ubo', 3, 0, 0x570, dmsh_abi.SREG_C2))


class SeparateSamplerIds(unittest.TestCase):   # handle type 2: the sampler's uniform word holds the ID before shifting it into the handle
    def reflect(self, name):
        source = f'struct spvDescriptorSetBuffer0\n{{\n    texture2d<float> {name} [[id(0)]];\n    sampler {name}Smplr [[id(1)]];\n}};\n'
        return REFLECT('synthetic', 'ps', source, {'sbufs': []})

    def test_texture_in_c2_sampler_id_in_c10(self):   # The Witcher 3 (181 of its shaders): slots 0xb0002 (texture bank 2, sampler bank 10), separate texture word 0x5a, sampler word 0 of c10
        tex, samp = self.reflect('fp_t_cb720898_2000005A')
        self.assertEqual(tex['kind'], 'tex')
        self.assertEqual(tex['reg'], 128)   # c2 byte 0x168: separate texture slot 0 (NVN_SEPTEX_SLOT0)
        self.assertEqual((samp['kind'], samp['reg'], samp['off'], samp['raw_id']), ('samp_ubo', 7, 0, True))

    def test_sampler_word_offset(self):   # sampler word 1 of c10: byte 4
        tex, samp = self.reflect('fp_t_cb720898_2000405C')
        self.assertEqual(tex['reg'], 129)
        self.assertEqual((samp['reg'], samp['off'], samp['raw_id']), (7, 4, True))

    def test_sampler_word_is_not_taken_as_a_texture_word(self):   # sampler word 0x10 of c10 (byte 0x40) would be combined texture slot 4 if read as a c2 word
        tex, samp = self.reflect('fp_t_cb720898_2004005A')
        self.assertEqual(tex['reg'], 128)
        self.assertEqual((samp['reg'], samp['off']), (7, 0x40))

    def test_texture_and_sampler_both_in_game_uniforms(self):
        tex, samp = self.reflect('fp_t_cb393220_20E10012')
        self.assertEqual((tex['kind'], tex['reg'], tex['off'], tex['sreg'], tex['soff'], tex['raw_id']), ('tex_ubo', 1, 0x48, 2, 0xe10, True))
        self.assertEqual((samp['kind'], samp['reg'], samp['off'], samp['sreg'], samp['soff'], samp['raw_id']), ('samp_ubo', 2, 0xe10, 1, 0x48, True))

    def test_other_handle_types_carry_no_raw_id(self):   # type 1 with the same slots stays a separate texture + separate sampler pair
        _, samp = self.reflect('fp_t_cb720898_1000005A')
        self.assertNotIn('raw_id', samp)


def builder_unfillable():
    return lambda src, stage='ps': dmsh_reflect.unfillable(dmsh_reflect.drv_reads(src), stage)


UNFILLABLE = builder_unfillable()


class DriverReads(unittest.TestCase):
    def test_computed_c2_index_reads_the_filled_tables(self):   # EA SPORTS FC 27's lights: (*spvDescriptorSet0.fp_c2)._m0[int(_237)][_239]
        self.assertEqual(UNFILLABLE('float _241 = (*spvDescriptorSet0.fp_c2)._m0[int(_237)][_239];'), [])

    def test_computed_c0_index_is_refused(self):
        self.assertEqual(UNFILLABLE('float x = (*spvDescriptorSet0.fp_c0)._m0[int(_5)].x;'), ['c0 dynamic index'])

    def test_c2_word_outside_the_tables_is_refused(self):
        self.assertEqual(UNFILLABLE('float x = (*spvDescriptorSet0.fp_c2)._m0[0].x;'), ['c2+0x0'])

    # Metroid Prime Remastered's sample position lookup (04023899305e93e1): the 0x630 row's masks and shifts, then a byte of the table at 0x620 by a computed index
    SAMPLE_LOOKUP = ('int _79 = int(_70) & as_type<int>((*spvDescriptorSet0.fp_c0)._m0[99].w);\n'
                     'float _107 = (*spvDescriptorSet0.fp_c0)._m0[int(_103)][_105];')

    def test_sample_position_lookup_is_filled_in_a_pixel_shader(self):
        self.assertEqual(UNFILLABLE(self.SAMPLE_LOOKUP), [])

    def test_sample_rows_are_not_filled_for_other_stages(self):
        self.assertEqual(UNFILLABLE(self.SAMPLE_LOOKUP, 'vs'), ['c0 dynamic index', 'c0+0x630'])

    # PRAGMATA's sample position lookup without the grid (a689530d00090ebf): a byte of the table at 0x620 + the sample index, row 98
    SAMPLE_BYTE = ('float _115 = as_type<float>(gl_SampleID);\n'
                   'int _141 = as_type<int>(_115) + 1568;\n'
                   'uint _144 = uint(int(uint(_141) >> uint(2)));\n'
                   'uint _146 = uint(int(uint(int(_144)) >> uint(2)));\n'
                   'int _148 = int(_144) & 3;\n'
                   'float _150 = (*spvDescriptorSet0.fp_c0)._m0[int(_146)][_148];')

    def test_sample_byte_by_the_sample_index_is_filled_in_a_pixel_shader(self):
        self.assertEqual(UNFILLABLE(self.SAMPLE_BYTE), [])

    def test_sample_byte_is_not_filled_for_other_stages(self):
        self.assertEqual(UNFILLABLE(self.SAMPLE_BYTE, 'vs'), ['c0+0x620'])

    def test_index_reassigned_in_a_loop_stays_dynamic(self):
        self.assertEqual(UNFILLABLE(self.SAMPLE_BYTE.replace('int _148', '_146 = 7u;\nint _148')), ['c0 dynamic index'])


class DomainStorageBuffers(unittest.TestCase):
    def test_ds_storage_buffers_resolve_from_c0_0x310(self):
        src = (
            'struct tep_s0 { uint _m0[1]; };\n'
            'struct tep_s1 { uint _m0[1]; };\n'
            'struct spvDescriptorSetBuffer0 {\n'
            '    device tep_s0* tep_s0 [[id(0)]];\n'
            '    device tep_s1* tep_s1 [[id(1)]];\n'
            '};\n'
        )
        res = {
            'sbufs': [
                {'binding': 4, 'cb_slot': 0, 'cb_offset': 0x310 // 4, 'flags': 0, 'slot': 0},
                {'binding': 6, 'cb_slot': 0, 'cb_offset': 0x330 // 4, 'flags': 1, 'slot': 1},
            ],
        }
        binds = dmsh_reflect.reflect('test_ds', 'ds', src, res)
        self.assertEqual([(b['kind'], b['reg'], b['rw']) for b in binds], [('sbuf', 0, False), ('sbuf', 2, True)])


class ImagePoolMarks(unittest.TestCase):
    def test_writable_non_buffer_image_pool_is_marked(self):
        src = (
            'struct spvDescriptorSetBuffer0\n{\n'
            '    array<texture2d<float, access::write>, 1048576> cp_i2d_cb0_40000000 [[id(0)]];\n'
            '    array<texture2d<float, access::read>, 1048576> cp_i2dr_cb0_40000000 [[id(1048576)]];\n'
            '    array<texture_buffer<uint, access::write>, 1048576> cp_ib_cb0_40000000 [[id(2097152)]];\n'
            '};\n'
            'kernel void main0(constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]])\n{\n'
            '    spvDescriptorSet0.cp_i2d_cb0_40000000[1u].write(float4(1.0), uint2(0u));\n'
            '    float4 a = spvDescriptorSet0.cp_i2dr_cb0_40000000[2u].read(uint2(0u));\n'
            '    spvDescriptorSet0.cp_ib_cb0_40000000[3u].write(uint4(1u), 0u);\n'
            '}\n'
        )
        out = dmsh_reflect.pool_arrays(src)
        self.assertIn('dm_pool_mark(spvDescriptorSet0.cp_i2d_cb0_40000000,', out)
        self.assertNotIn('dm_pool_mark(spvDescriptorSet0.cp_i2dr_cb0_40000000,', out)
        self.assertNotIn('dm_pool_mark(spvDescriptorSet0.cp_ib_cb0_40000000,', out)

    def test_fullscreen_tri_detects_vertex_id_and_rejects_unsafe_cases(self):
        # RE Engine baseVertex-subtracting fullscreen triangle: (-1,1), (3,1), (-1,-3) -> CW in NDC, z in [0,1] for both modes.
        re_vs = (
            'vertex main0_out main0(constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]], uint gl_VertexIndex [[vertex_id]])\n'
            '{\n'
            '    main0_out out = {};\n'
            '    out.gl_Position.x = 0.0;\n'
            '    out.gl_Position.y = 0.0;\n'
            '    out.gl_Position.z = 0.0;\n'
            '    out.gl_Position.w = 1.0;\n'
            '    float _36 = as_type<float>(int(gl_VertexIndex));\n'
            '    int _39 = ~as_type<int>((*spvDescriptorSet0.vp_c0)._m0[100].x);\n'
            '    int _41 = as_type<int>(_36) + _39;\n'
            '    int _43 = _41 + 1;\n'
            '    int _45 = _43 << 1;\n'
            '    int _47 = _43 & 2;\n'
            '    int _49 = _45 & 2;\n'
            '    float _51 = float(uint(_47));\n'
            '    float _53 = float(uint(_49));\n'
            '    float _55 = _51 * (-2.0);\n'
            '    float _57 = _53 * 2.0;\n'
            '    float _59 = _55 + 1.0;\n'
            '    float _61 = _57 + (-1.0);\n'
            '    out.gl_Position.x = _61;\n'
            '    out.gl_Position.y = _59;\n'
            '    out.gl_Position.z = fma(out.gl_Position.z, 0.5, out.gl_Position.w * 0.5);\n'
            '    return out;\n'
            '}\n'
        )
        self.assertEqual(dmsh_reflect.fullscreen_tri(re_vs), 1 | 4 | 8)
        self.assertEqual(dmsh_reflect.raster_facts('vs', re_vs).get('fs_tri'), 1 | 4 | 8)

        # CCW fullscreen triangle with z = -0.5: valid in GL main0 (maps to 0.25), out of [0,1] in main0_z.
        ccw_vs = (
            'vertex main0_out main0(uint gl_VertexIndex [[vertex_id]])\n'
            '{\n'
            '    main0_out out = {};\n'
            '    out.gl_Position.w = 1.0;\n'
            '    int _1 = int(gl_VertexIndex) << 1;\n'
            '    int _2 = _1 & 2;\n'
            '    int _3 = int(gl_VertexIndex) & 2;\n'
            '    float _4 = float(_2) * 2.0;\n'
            '    float _5 = float(_3) * 2.0;\n'
            '    out.gl_Position.x = _4 - 1.0;\n'
            '    out.gl_Position.y = _5 - 1.0;\n'
            '    out.gl_Position.z = -0.5;\n'
            '    out.gl_Position.z = fma(out.gl_Position.z, 0.5, out.gl_Position.w * 0.5);\n'
            '    return out;\n'
            '}\n'
        )
        self.assertEqual(dmsh_reflect.fullscreen_tri(ccw_vs), 1 | 2 | 4)

        # Uniform-scaled position must be rejected.
        uniform_vs = re_vs.replace('out.gl_Position.x = _61;', 'out.gl_Position.x = _61 * (*spvDescriptorSet0.vp_c4)._m0[0].x;')
        self.assertEqual(dmsh_reflect.fullscreen_tri(uniform_vs), 0)

        # Clip distances or branched position writes must be rejected.
        self.assertEqual(dmsh_reflect.fullscreen_tri(re_vs.replace('out.gl_Position.z = 0.0;', 'out.gl_Position.z = 0.0; // clip_distance')), 0)
        branch_pos_vs = re_vs.replace('out.gl_Position.x = _61;', 'if (gl_VertexIndex == 0u) { out.gl_Position.x = _61; }')
        self.assertEqual(dmsh_reflect.fullscreen_tri(branch_pos_vs), 0)

        # Small non-covering triangle must be rejected.
        small_vs = ccw_vs.replace('float _4 = float(_2) * 2.0;', 'float _4 = float(_2) * 0.5;')
        self.assertEqual(dmsh_reflect.fullscreen_tri(small_vs), 0)

    def test_fullscreen_tri_bitcasts_constants_with_bit_31_set(self):
        # as_type<float> of an int/uint whose bit 31 is set (-1.0f is 0xBF800000): _i2f packs the masked pattern as an unsigned 32-bit
        # integer. struct.pack('<i', 0xBF800000) raised struct.error and stopped the shader build (Apollo Justice: Ace Attorney Trilogy).
        bitcast_vs = (
            'vertex main0_out main0(uint gl_VertexIndex [[vertex_id]])\n'
            '{\n'
            '    main0_out out = {};\n'
            '    out.gl_Position.w = 1.0;\n'
            '    int _1 = int(gl_VertexIndex) << 1;\n'
            '    int _2 = _1 & 2;\n'
            '    int _3 = int(gl_VertexIndex) & 2;\n'
            '    float _4 = float(_2) * 2.0;\n'
            '    float _5 = float(_3) * 2.0;\n'
            '    float _6 = as_type<float>(3212836864u);\n'
            '    float _7 = as_type<float>(-1082130432);\n'
            '    out.gl_Position.x = _4 + _6;\n'
            '    out.gl_Position.y = _5 + _7;\n'
            '    out.gl_Position.z = 0.0;\n'
            '    return out;\n'
            '}\n'
        )
        self.assertEqual(dmsh_reflect.fullscreen_tri(bitcast_vs), 1 | 2 | 4 | 8)

    def test_fullscreen_tri_rejects_non_finite_and_handles_f32_overflow(self):
        # NaN / Inf positions must never pass as a fullscreen triangle, and float32 overflow or int(Inf/NaN) must not crash reflection.
        for expr in (
            'as_type<float>(2143289344u)',      # +NaN
            'as_type<float>(4290772992u)',      # -NaN (bit 31 set)
            'as_type<float>(2139095040u)',      # +Inf
            '1.0e30 * 1.0e30',                  # float32 overflow -> +Inf
            'float(int(as_type<float>(2139095040u)))',   # int(+Inf) -> unprovable, no OverflowError
            'float(uint(as_type<float>(2143289344u)))',  # uint(NaN) -> unprovable, no ValueError
        ):
            vs = (
                'vertex main0_out main0(uint gl_VertexIndex [[vertex_id]])\n'
                '{\n'
                '    main0_out out = {};\n'
                f'    out.gl_Position.x = {expr};\n'
                f'    out.gl_Position.y = {expr};\n'
                '    out.gl_Position.z = 0.0;\n'
                '    out.gl_Position.w = 1.0;\n'
                '    return out;\n'
                '}\n'
            )
            self.assertEqual(dmsh_reflect.fullscreen_tri(vs), 0, expr)

    def test_pos_expr_extracts_ue5_screen_pass_and_rejects_unsafe_cases(self):
        ue_vs = (
            'struct main0_in\n{\n'
            '    float4 m_22 [[attribute(0)]];\n'
            '    float4 m_24 [[attribute(1)]];\n'
            '};\n'
            'vertex main0_out main0(main0_in in [[stage_in]], constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]])\n'
            '{\n'
            '    main0_out out = {};\n'
            '    out.gl_Position.x = 0.0;\n'
            '    out.gl_Position.y = 0.0;\n'
            '    out.gl_Position.z = 0.0;\n'
            '    out.gl_Position.w = 1.0;\n'
            '    float _41 = in.m_22.x;\n'
            '    float _43 = in.m_22.y;\n'
            '    float _49 = in.m_22.z;\n'
            '    float _51 = in.m_22.w;\n'
            '    float _53 = _43 * (*spvDescriptorSet0.vp_c4)._m0[0].y;\n'
            '    float _55 = _41 * (*spvDescriptorSet0.vp_c4)._m0[0].x;\n'
            '    float _57 = _53 + (*spvDescriptorSet0.vp_c4)._m0[0].w;\n'
            '    float _59 = _55 + (*spvDescriptorSet0.vp_c4)._m0[0].z;\n'
            '    float _65 = _57 * 2.0;\n'
            '    float _67 = _59 * 2.0;\n'
            '    float _73 = _65 * (*spvDescriptorSet0.vp_c4)._m0[2].y;\n'
            '    float _75 = _67 * (*spvDescriptorSet0.vp_c4)._m0[2].x;\n'
            '    out.gl_Position.z = _49;\n'
            '    float _77 = _73 + (-1.0);\n'
            '    float _79 = _75 + (-1.0);\n'
            '    out.gl_Position.w = _51;\n'
            '    float _81 = -_77;\n'
            '    float _83 = (-0.0) + _81;\n'
            '    float _99 = rsqrt(1.0 + in.m_24.x);\n'
            '    out.m_27.x = _99;\n'
            '    out.gl_Position.x = _79;\n'
            '    out.gl_Position.y = _83;\n'
            '    out.gl_Position.z = fma(out.gl_Position.z, 0.5, out.gl_Position.w * 0.5);\n'
            '    return out;\n'
            '}\n'
        )
        pe = dmsh_reflect.pos_expr(ue_vs)
        self.assertIsNotNone(pe)
        self.assertEqual(pe['attr'], 0)
        self.assertEqual(pe['z_remap'], 1)
        self.assertEqual(pe['ops'][0], [['a', 0], ['u', 1, 0], ['*'], ['u', 1, 8], ['+'], ['c', 2.0], ['*'], ['u', 1, 32], ['*'], ['c', -1.0], ['+']])
        self.assertEqual(pe['ops'][1], [['a', 1], ['u', 1, 4], ['*'], ['u', 1, 12], ['+'], ['c', 2.0], ['*'], ['u', 1, 36], ['*'], ['c', -1.0], ['+'], ['n']])
        self.assertEqual(pe['ops'][2], [['a', 2]])
        self.assertEqual(pe['ops'][3], [['a', 3]])
        self.assertEqual(dmsh_reflect.raster_facts('vs', ue_vs).get('pos_expr'), pe)

        # Reject multiple attributes contributing to gl_Position, clip distances, branches, or non-float attributes.
        two_attr = ue_vs.replace('float _43 = in.m_22.y;', 'float _43 = in.m_24.y;')
        self.assertIsNone(dmsh_reflect.pos_expr(two_attr))
        self.assertIsNone(dmsh_reflect.pos_expr(ue_vs.replace('out.gl_Position.w = 1.0;', 'out.gl_Position.w = 1.0; // clip_distance')))
        self.assertIsNone(dmsh_reflect.pos_expr(ue_vs.replace('out.gl_Position.x = _79;', 'if (_41 > 0.0) { out.gl_Position.x = _79; }')))
        self.assertIsNone(dmsh_reflect.pos_expr(ue_vs.replace('float4 m_22', 'uint4 m_22')))

        # Branch-invariant early return (Nintendo agl_common depth-copy / downsample vertex shader):
        # gl_Position is set unconditionally before the branch, and both return paths apply the same z_remap.
        agl_vs = (
            'struct main0_in\n{\n'
            '    float4 m_23 [[attribute(0)]];\n'
            '    float4 m_25 [[attribute(1)]];\n'
            '};\n'
            'vertex main0_out main0(main0_in in [[stage_in]], constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]])\n'
            '{\n'
            '    main0_out out = {};\n'
            '    out.gl_Position.x = 0.0;\n'
            '    out.gl_Position.y = 0.0;\n'
            '    out.gl_Position.z = 0.0;\n'
            '    out.gl_Position.w = 1.0;\n'
            '    float _126 = in.m_23.x;\n'
            '    float _128 = in.m_23.y;\n'
            '    out.gl_Position.x = _126 * 2.0;\n'
            '    out.gl_Position.y = _128 * 2.0;\n'
            '    out.gl_Position.z = 1.0;\n'
            '    if (!(_126 < 0.0))\n'
            '    {\n'
            '        out.gl_Position.z = fma(out.gl_Position.z, 0.5, out.gl_Position.w * 0.5);\n'
            '        return out;\n'
            '    }\n'
            '    out.m_28.x = in.m_25.x;\n'
            '    out.gl_Position.z = fma(out.gl_Position.z, 0.5, out.gl_Position.w * 0.5);\n'
            '    return out;\n'
            '}\n'
        )
        pe_agl = dmsh_reflect.pos_expr(agl_vs)
        self.assertIsNotNone(pe_agl)
        self.assertEqual(pe_agl['attr'], 0)
        self.assertEqual(pe_agl['z_remap'], 1)
        self.assertEqual(pe_agl['ops'][0], [['a', 0], ['c', 2.0], ['*']])
        self.assertEqual(pe_agl['ops'][1], [['a', 1], ['c', 2.0], ['*']])
        self.assertEqual(pe_agl['ops'][2], [['c', 1.0]])
        self.assertEqual(pe_agl['ops'][3], [['c', 1.0]])
        # Reject mismatched z_remap between returns, non-returning branch z_remap, or gl_Position mutation after early return.
        self.assertIsNone(dmsh_reflect.pos_expr(agl_vs.replace('        out.gl_Position.z = fma(out.gl_Position.z, 0.5, out.gl_Position.w * 0.5);\n', '')))
        self.assertIsNone(dmsh_reflect.pos_expr(agl_vs.replace('        return out;\n', '')))
        self.assertIsNone(dmsh_reflect.pos_expr(agl_vs.replace('    out.m_28.x = in.m_25.x;', '    out.gl_Position.z = 0.5;')))


class HoistPoolRead1D(unittest.TestCase):
    POOL_HDR = (
        'struct spvDescriptorSetBuffer0\n{\n'
        '    array<texture2d<float>, 1048576> cp_t2d_cb0_40000001 [[id(0)]];\n'
        '};\n'
    )

    def test_hoists_and_unswitches_loop_invariant_calls(self):
        src = self.POOL_HDR + '''
kernel void main0(constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]])
{
    int _10 = 7;
    int _11 = 9;
    int _20 = 0;
    do
    {
        int _30 = _10 & 1048575;
        uint _31 = min(uint(_30), 1048575u);
        float a = spvDescriptorSet0.cp_t2d_cb0_40000001[int(_31)].read(uint2(uint(_20), 0u), 0).x;
        int _32 = _10 & 1048575;
        uint _33 = min(uint(_32), 1048575u);
        float b = spvDescriptorSet0.cp_t2d_cb0_40000001[int(_33)].read(uint2(uint(_20 + 1), 0u), 0).x;
        int _34 = _10 & 1048575;
        uint _35 = min(uint(_34), 1048575u);
        float c = spvDescriptorSet0.cp_t2d_cb0_40000001[int(_35)].read(uint2(uint(_20 + 2), 0u), 0).x;
        int _36 = _11 & 1048575;
        uint _37 = min(uint(_36), 1048575u);
        float d = spvDescriptorSet0.cp_t2d_cb0_40000001[int(_37)].read(uint2(uint(_20 + 3), 0u), 0).x;
        _20 = _20 + 1;
    } while (_20 < 8);
}
'''
        out = dmsh_reflect.hoist_pool_read_1d(dmsh_reflect.pool_arrays(src), 'cs')
        self.assertEqual(out.count('dm_r1d_resolve('), 3)   # 1 def + 2 unique slots (_10, _11)
        self.assertIn('if (_dm_r1d_0.kind == 0u && _dm_r1d_1.kind == 0u)', out)
        self.assertEqual(out.count('dm_r1d_read_buf('), 5)   # 1 def + 4 fast reads
        self.assertEqual(out.count('dm_r1d_read_cold('), 5)   # 1 def + 4 cold reads
        self.assertEqual(out.count('dm_pool_read_1d('), 1)   # only the unused definition remains
        self.assertIn('static __attribute__((noinline)) auto dm_r1d_read_cold(', out)
        # Mesh stage keeps cold helper inline
        out_ms = dmsh_reflect.hoist_pool_read_1d(dmsh_reflect.pool_arrays(src), 'ms')
        self.assertIn('static inline __attribute__((always_inline)) auto dm_r1d_read_cold(', out_ms)

    def test_hoists_without_unswitching_for_two_or_three_calls(self):
        src = self.POOL_HDR + '''
kernel void main0(constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]])
{
    int _10 = 7;
    int _20 = 0;
    do
    {
        float a = spvDescriptorSet0.cp_t2d_cb0_40000001[_10].read(uint2(uint(_20), 0u), 0).x;
        float b = spvDescriptorSet0.cp_t2d_cb0_40000001[_10].read(uint2(uint(_20 + 1), 0u), 0).x;
        _20 = _20 + 1;
    } while (_20 < 4);
}
'''
        out = dmsh_reflect.hoist_pool_read_1d(dmsh_reflect.pool_arrays(src), 'cs')
        self.assertEqual(out.count('dm_r1d_resolve('), 2)   # 1 def + 1 slot
        self.assertNotIn('dm_r1d_read_buf(spvDescriptorSet0', out)
        self.assertEqual(out.count('dm_r1d_read(spvDescriptorSet0'), 2)

    def test_skips_loop_varying_and_conditional_indices(self):
        # Loop-varying index (_20) and conditional index (inside if / after break) must not be hoisted.
        src = self.POOL_HDR + '''
kernel void main0(constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]])
{
    int _10 = 7;
    int _20 = 0;
    do
    {
        float a = spvDescriptorSet0.cp_t2d_cb0_40000001[_20].read(uint2(0u, 0u), 0).x;
        if (_20 == 2) { break; }
        float b = spvDescriptorSet0.cp_t2d_cb0_40000001[_10].read(uint2(1u, 0u), 0).x;
        float c = spvDescriptorSet0.cp_t2d_cb0_40000001[_10].read(uint2(2u, 0u), 0).x;
        _20 = _20 + 1;
    } while (_20 < 4);
}
'''
        base = dmsh_reflect.pool_arrays(src)
        self.assertEqual(dmsh_reflect.hoist_pool_read_1d(base, 'cs'), base)

    def test_noinline_cap_and_fragment_early_z_preservation(self):
        reads = '\n'.join(f'    float v{i} = spvDescriptorSet0.fp_t2d_cb0_40000001[{i}u].read(uint2(0u, 0u), 0).x;' for i in range(18))
        src = (
            'struct spvDescriptorSetBuffer0\n{\n'
            '    array<texture2d<float>, 1048576> fp_t2d_cb0_40000001 [[id(0)]];\n'
            '};\n'
            'fragment float4 main0(constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]])\n{\n'
            f'{reads}\n'
            '    return float4(v0);\n}\n'
        )
        out = dmsh_reflect.hoist_pool_read_1d(dmsh_reflect.pool_arrays(src), 'ps')
        self.assertIn('static __attribute__((noinline)) auto dm_pool_read_1d(', out)
        self.assertFalse(dmsh_reflect.fragment_stores(out))


if __name__ == '__main__':
    unittest.main()
