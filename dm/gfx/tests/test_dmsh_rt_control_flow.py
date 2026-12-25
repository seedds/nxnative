#!/usr/bin/env python3
"""Synthetic production decoder/RPC validation; no captured game data or GPU required."""
from pathlib import Path
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import translator_fixtures   # noqa: E402


class RayTracingControlFlow(unittest.TestCase):
    def test_native_driver_transfers_and_rejections(self):
        result = subprocess.run([*translator_fixtures.program(), 'rt_control_flow'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('checks passed', result.stdout)


if __name__ == '__main__':
    unittest.main()
