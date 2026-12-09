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
                  '};\n')
        res = {'sbufs': [], 'images': [
            {'binding': 1, 'cbuf_slot': -1, 'handle': 0x48, 'tbx': 0},
            {'binding': 2, 'cbuf_slot': -1, 'handle': 0x4A},
            {'binding': 3, 'cbuf_slot': 3, 'handle': 0xA, 'tbx': 1},
            {'binding': 4, 'cbuf_slot': -1, 'handle': 0x4C}]}   # past the table: no index
        got = REFLECT('synthetic', 'cs', source, res)
        self.assertEqual([(b['kind'], b.get('tbx')) for b in got],
                         [(dmsh_abi.KIND_TBIAS, None), (dmsh_abi.KIND_IMG, 0), (dmsh_abi.KIND_IMG, None), (dmsh_abi.KIND_IMG_UBO, 1), (dmsh_abi.KIND_IMG, None)])
        self.assertEqual([b.get('reg') for b in got[1:]], [0, 1, 0, 2])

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


class DriverSegmentStorageRows(unittest.TestCase):
    # DOOM (2016)'s culling geometry kernel as the profile key shader_sb_unaligned translates it (1751093df6fb9610_bl0): each store counts from its storage
    # buffer's address, which the kernel reads from the row of that buffer's slot in driver segment c0 (nvn_geometry.inc geo_c0_known reads the fact)
    GS, VS = dmsh_abi.C0_SSBO_GS, dmsh_abi.C0_SSBO_VS   # the geometry and the vertex stages' storage buffer tables in c0

    def reflected(self, stage, prefix, base, slots, body, extra=''):
        source = ('struct spvDescriptorSetBuffer0 {\n' + ''.join(f'    device uint* {prefix}_s{i} [[id({i})]];\n' for i in range(len(slots)))
                  + f'    constant int4* {prefix}_c0 [[id({len(slots) + 1})]];\n' + extra + '};\n'
                  + 'kernel void main0(constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]]) {\n' + body + '}\n')
        res = {'sbufs': [{'binding': i, 'slot': r, 'cb_slot': 0, 'cb_offset': (base + dmsh_abi.C0_ROW * r) // 4, 'flags': 1} for i, r in enumerate(slots)]}
        return {b['msl_name']: b for b in REFLECT('synthetic', stage, source, res)}

    def test_the_rows_of_declared_storage_buffers(self):
        gs = self.reflected('gs', 'gp', self.GS, (0, 1), '    int _6575 = as_type<int>((*spvDescriptorSet0.gp_c0)._m0[65].x) & (-16);\n'
                                                  '    int _6683 = _6665 + as_type<int>((*spvDescriptorSet0.gp_c0)._m0[66].x);\n')
        self.assertTrue(gs['gp_c0']['sbuf_rows'])

    def test_a_vertex_shader_counts_from_its_own_table(self):
        vs = self.reflected('vs', 'vp', self.VS, (0,), '    int _49 = _47 + as_type<int>((*spvDescriptorSet0.vp_c0)._m0[17].x);\n')
        self.assertTrue(vs['vp_c0']['sbuf_rows'])

    def test_a_row_of_a_slot_the_shader_does_not_declare_is_no_fact(self):
        gs = self.reflected('gs', 'gp', self.GS, (0, 2), '    int _1 = as_type<int>((*spvDescriptorSet0.gp_c0)._m0[66].x);\n')
        self.assertNotIn('sbuf_rows', gs['gp_c0'])

    def test_another_row_of_the_segment_is_no_fact(self):
        gs = self.reflected('gs', 'gp', self.GS, (0,), '    int _1 = as_type<int>((*spvDescriptorSet0.gp_c0)._m0[65].x);\n'
                                                '    float _2 = (*spvDescriptorSet0.gp_c0)._m0[99].w;\n')
        self.assertNotIn('sbuf_rows', gs['gp_c0'])

    def test_another_stages_table_is_no_fact(self):
        gs = self.reflected('gs', 'gp', self.GS, (0,), '    int _1 = as_type<int>((*spvDescriptorSet0.gp_c0)._m0[17].x);\n')   # row 17: the vertex stage's slot 0
        self.assertNotIn('sbuf_rows', gs['gp_c0'])

    def test_a_computed_index_is_no_fact(self):
        gs = self.reflected('gs', 'gp', self.GS, (0, 1), '    int _1 = as_type<int>((*spvDescriptorSet0.gp_c0)._m0[65].x);\n'
                                                   '    int _2 = as_type<int>((*spvDescriptorSet0.gp_c0)._m0[int(_5)].x);\n')
        self.assertNotIn('sbuf_rows', gs['gp_c0'])

    def test_the_member_handed_to_a_function_is_no_fact(self):
        gs = self.reflected('gs', 'gp', self.GS, (0, 1), '    int _1 = as_type<int>((*spvDescriptorSet0.gp_c0)._m0[65].x);\n'
                                                   '    int _2 = helper((*spvDescriptorSet0.gp_c0), 1);\n')
        self.assertNotIn('sbuf_rows', gs['gp_c0'])

    def test_segment_c2_never_carries_the_fact(self):
        gs = self.reflected('gs', 'gp', self.GS, (0,), '    int _1 = as_type<int>((*spvDescriptorSet0.gp_c2)._m0[65].x);\n',
                             extra='    constant int4* gp_c2 [[id(2)]];\n')
        self.assertEqual(gs['gp_c2']['bank'], 2)
        self.assertNotIn('sbuf_rows', gs['gp_c2'])

    def test_a_stage_whose_table_was_never_measured_is_no_fact(self):
        hs = self.reflected('hs', 'hp', 0, (0,), '    int _1 = as_type<int>((*spvDescriptorSet0.hp_c0)._m0[65].x);\n')
        self.assertNotIn('sbuf_rows', hs['hp_c0'])


if __name__ == '__main__':
    unittest.main()
