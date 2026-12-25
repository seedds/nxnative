#!/usr/bin/env python3
"""Synthetic RT formatted-store dispatch, native decoding and typed SPIR-V.

No game assets or GPU required. Needs .NET SDK 10+, spirv-val and SPIRV-Cross.
"""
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


class RayTracingSurfaces(unittest.TestCase):
    @classmethod
    def run_checked(cls, command, timeout=90):
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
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
        cls.tmp = tempfile.TemporaryDirectory(prefix='dm-rt-surfaces-')
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.work = Path(cls.tmp.name)
        cls.validation = cls.run_checked([*translator_fixtures.program(), 'rt_surfaces', str(cls.work)])

    def test_class_control_flow_native_surface_forms_and_slot_bounds(self):
        self.assertIn('checks passed', self.validation)

    def test_generated_spirv_has_distinct_metal_component_types(self):
        source = self.work / 'surfaces.spv'
        self.run_checked([self.validator, '--target-env', 'vulkan1.2', str(source)])
        metal = source.with_suffix('.metal')
        self.run_checked([self.cross, str(source), '--msl', '--msl-version', '40000', '--output', str(metal)])
        text = metal.read_text()
        for component in ('float', 'int', 'uint'):
            self.assertIn(f'texture2d<{component}, access::write>', text)
        self.assertEqual(text.count('.write('), 6)


if __name__ == '__main__':
    unittest.main()
