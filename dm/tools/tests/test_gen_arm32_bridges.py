"""gen_arm32_bridges.py: per-parameter size_t/uint64_t variant signatures and AAPCS32 8-byte struct sret ('R')."""
import importlib.util
from pathlib import Path
import unittest

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('gen_arm32_bridges', REPO / 'dm/tools/gen_arm32_bridges.py')
assert spec is not None and spec.loader is not None
gb = importlib.util.module_from_spec(spec); spec.loader.exec_module(gb)


class GenArm32BridgesTest(unittest.TestCase):
    def test_nvn_separate_handles_are_structs_only_on_return(self):
        for kind in ('Texture', 'Sampler'):
            handle = f'NVNseparate{kind}Handle'
            self.assertEqual(gb.classify_ret(handle), 'R')
            self.assertEqual(gb.classify_param(handle + ' h', f'nvnCommandBufferBindSeparate{kind}', 3), 'l')
        self.assertEqual(gb.classify_ret('NVNtextureHandle'), 'l')

    def test_mount_system_data_keeps_u64_id_in_j_variant(self):
        m = '_ZN2nn2fs15MountSystemDataEPKcNS_3ncm12SystemDataIdEPvm'
        params = ['const char *name', 'uint64_t id', 'void *cache', 'size_t sz']
        arg_chs = [gb.classify_param(p, m, i) for i, p in enumerate(params)]
        self.assertEqual(arg_chs, ['P', 'l', 'P', 'i'])
        variants = dict(gb.arm32_mangled_variants(m, params, arg_chs))
        self.assertEqual(
            variants['_ZN2nn2fs15MountSystemDataEPKcNS_3ncm12SystemDataIdEPvj'],
            ['P', 'l', 'P', 'i'],
        )

    def test_query_system_data_cache_size_keeps_u64_id(self):
        m = '_ZN2nn2fs29QueryMountSystemDataCacheSizeEPmNS_3ncm12SystemDataIdE'
        params = ['size_t *out', 'uint64_t id']
        arg_chs = [gb.classify_param(p, m, i) for i, p in enumerate(params)]
        self.assertEqual(arg_chs, ['Z', 'l'])
        variants = dict(gb.arm32_mangled_variants(m, params, arg_chs))
        self.assertEqual(
            variants['_ZN2nn2fs29QueryMountSystemDataCacheSizeEPjNS_3ncm12SystemDataIdE'],
            ['Z', 'l'],
        )

    def test_sret_u64_struct_returns(self):
        self.assertEqual(gb.classify_ret('uint64_t', '_ZN2nn2oe18GetDesiredLanguageEv'), 'R')
        self.assertEqual(gb.classify_ret('uint64_t', '_ZN2nn8settings12LanguageCode4MakeENS0_8LanguageE'), 'R')
        self.assertEqual(gb.classify_ret('int64_t', '_ZN2nn4time19StandardSteadyClock3nowEv'), 'R')
        self.assertEqual(gb.classify_ret('uint64_t', '_ZN2nn6applet23GetAppletResourceUserIdEv'), 'l')


if __name__ == '__main__':
    unittest.main()
