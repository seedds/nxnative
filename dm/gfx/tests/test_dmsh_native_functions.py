#!/usr/bin/env python3
"""Synthetic native-function state and typed traversal through production code.

Needs .NET SDK 10+, spirv-val and SPIRV-Cross. DMSH_TEST_GPU=1 checks all state,
hit, miss, procedural-rejection and guard words on Metal. No game data required.
"""
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import translator_fixtures   # noqa: E402
FIXTURE = HERE / 'native_functions'


class NativeFunctions(unittest.TestCase):
    @classmethod
    def run_checked(cls, command, **kwargs):
        result = subprocess.run(command, capture_output=True, text=True, **kwargs)
        if result.returncode:
            raise AssertionError(f'{command!r}\n{result.stdout}\n{result.stderr}')
        return result.stdout

    @classmethod
    def setUpClass(cls):
        translator_fixtures.dotnet()   # skips without the .NET SDK
        cls.validator = shutil.which('spirv-val')
        cls.cross = shutil.which('spirv-cross')
        bundled = HERE.parent / 'tools/spirv_cross_bin/spirv-cross'
        if not cls.cross and platform.system() == 'Darwin' and bundled.is_file():
            cls.cross = str(bundled)
        if not all((cls.validator, cls.cross)):
            raise unittest.SkipTest('needs spirv-val and SPIRV-Cross')
        cls.tmp = tempfile.TemporaryDirectory(prefix='dm-native-functions-')
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.work = Path(cls.tmp.name)
        cls.validation = cls.run_checked([*translator_fixtures.program(), 'native_functions', str(cls.work)])
        for kind in ('state', 'trace'):
            for mode in ('optimized', 'debug'):
                source = cls.work / f'{kind}-{mode}.spv'
                cls.run_checked([cls.validator, str(source)])
                cls.run_checked([cls.cross, str(source), '--msl', '--msl-version', '40000',
                                 '--msl-decoration-binding', '--output', str(source.with_suffix('.metal'))])

    def test_native_validation_and_spirv(self):
        self.assertIn('5 unsupported operations rejected', self.validation)
        self.assertIn('Native resource inputs: module AS slots and 6 unsupported forms checked', self.validation)

    @unittest.skipUnless(os.environ.get('DMSH_TEST_GPU') == '1', 'set DMSH_TEST_GPU=1 for Metal execution')
    def test_state_and_real_ray_query_on_gpu(self):
        if platform.system() != 'Darwin' or not shutil.which('clang'):
            self.skipTest('needs macOS, clang and a Metal device')
        executable = self.work / 'gpu'
        self.run_checked(['clang', '-O1', '-Wall', '-Wextra', '-Werror', '-fobjc-arc', str(FIXTURE / 'gpu.m'),
                          '-framework', 'Foundation', '-framework', 'Metal', '-o', str(executable)])
        result = subprocess.run([str(executable), str(self.work)], capture_output=True, text=True,
                                env=dict(os.environ, MTL_DEBUG_LAYER='1'))
        if result.returncode == 77:
            self.skipTest('needs Metal ray tracing')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for kind, words in (('state', 736), ('trace', 288)):
            for mode in ('optimized', 'debug'):
                self.assertIn(f'{kind}-{mode}: {words} words, 0 mismatches', result.stdout)


if __name__ == '__main__':
    unittest.main()
