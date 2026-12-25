#!/usr/bin/env python3
"""Ordinary CFG entry-condition definedness, paths, SPIR-V and Metal diagnostics."""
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


class GotoConditions(unittest.TestCase):
    @classmethod
    def run_checked(cls, command):
        result = subprocess.run(command, capture_output=True, text=True, timeout=90)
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
        cls.tmp = tempfile.TemporaryDirectory(prefix='dm-goto-conditions-')
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.work = Path(cls.tmp.name)
        cls.validation = cls.run_checked([*translator_fixtures.program(), 'goto_conditions', str(cls.work)])
        for mode in ('optimized', 'debug'):
            source = cls.work / f'{mode}.spv'
            cls.run_checked([cls.validator, str(source)])
            cls.run_checked([cls.cross, str(source), '--msl', '--msl-version', '24000',
                             '--output', str(source.with_suffix('.metal'))])

    def test_exhaustive_cfg_paths_and_no_undefined_ast_reads(self):
        self.assertIn('3145728 path/output checks passed; no undefined AST reads', self.validation)

    @unittest.skipUnless(platform.system() == 'Darwin' and shutil.which('xcrun'), 'needs the macOS Metal compiler')
    def test_metal_has_no_conditional_uninitialized_reads(self):
        for mode in ('optimized', 'debug'):
            self.run_checked(['xcrun', '-sdk', 'macosx', 'metal', '-std=macos-metal2.4',
                              '-Werror=sometimes-uninitialized', '-Wno-unused-variable', '-c',
                              str(self.work / f'{mode}.metal'), '-o', str(self.work / f'{mode}.air')])


if __name__ == '__main__':
    unittest.main()
