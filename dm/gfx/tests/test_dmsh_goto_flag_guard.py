#!/usr/bin/env python3
"""Goto-flag specialization (T-179 R2) through GuardEntryCondition temps: folded and refused shapes, run before and after on every input."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


class GotoFlagGuard(unittest.TestCase):
    @classmethod
    def run_checked(cls, command):
        result = subprocess.run(command, capture_output=True, text=True, timeout=300)
        if result.returncode:
            raise AssertionError(f'{command!r}\n{result.stdout}\n{result.stderr}')
        return result.stdout

    @classmethod
    def setUpClass(cls):
        cls.dotnet = shutil.which(os.environ.get('DMSH_TEST_DOTNET', 'dotnet'))
        if not cls.dotnet:
            raise unittest.SkipTest('needs .NET SDK10+')
        major = cls.run_checked([cls.dotnet, '--version']).strip().split('.')[0]
        if not major.isdigit() or int(major) < 10:
            raise unittest.SkipTest('needs .NET SDK10 or newer')
        cls.tmp = tempfile.TemporaryDirectory(prefix='dm-goto-flag-guard-')
        cls.addClassCleanup(cls.tmp.cleanup)
        work = Path(cls.tmp.name)
        command = [cls.dotnet, 'build', str(HERE / 'goto_flag_guard/GotoFlagGuard.csproj'), '-c', 'Release',
                   '--disable-build-servers', '-p:UseSharedCompilation=false',
                   '--artifacts-path', str(work / 'artifacts'), '-o', str(work / 'bin')]
        if os.environ.get('DMSH_TEST_RYU_SRC'):
            command.append('-p:RyuSrc=' + str(Path(os.environ['DMSH_TEST_RYU_SRC']).resolve()))
        cls.run_checked(command)
        cls.output = cls.run_checked([cls.dotnet, str(work / 'bin/GotoFlagGuard.dll')])

    def test_folded_shapes(self):
        for name in ('g1-decided', 'g1-unknown', 'g2-decided', 'g2-unknown', 'g1-in-g2', 'c-flag-true', 'c-flag-false', 'c-reads-flag',
                     'p-c-true', 'p-c-false', 'g2-p-kept', 'e-mixed', 'e-two-flags-unknown'):
            self.assertIn(f'{name}: folded, same outputs', self.output)

    def test_refused_shapes(self):
        for name in ('r-read-outside', 'statement-between', 'split-across-blocks', 'p-unknown-flag'):
            self.assertIn(f'{name}: left, same outputs', self.output)

    def test_no_undefined_reads(self):
        self.assertIn('output checks passed; no undefined reads', self.output)


if __name__ == '__main__':
    unittest.main()
