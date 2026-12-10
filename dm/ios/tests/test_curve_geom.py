"""Curve geometry shared by the visionOS mesh and the pinch hit test. Compiles the C and runs it. No headset."""
import subprocess
import tempfile
import unittest
from pathlib import Path

IOS = Path(__file__).resolve().parents[1]
SRC = IOS / 'Sources/Vision/curve_geom.c'
HARNESS = IOS / 'tests/t_curve_geom.c'


class CurveGeomTests(unittest.TestCase):
    def test_radius_plane_roundtrip_and_arc_cap(self):
        with tempfile.TemporaryDirectory() as temporary:
            exe = Path(temporary) / 't_curve_geom'
            compiled = subprocess.run(['xcrun', 'clang', '-std=c11', '-I', str(SRC.parent), str(SRC), str(HARNESS), '-o', str(exe)],
                                      capture_output=True, text=True)
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            ran = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(ran.returncode, 0, ran.stderr)


if __name__ == '__main__':
    unittest.main()
