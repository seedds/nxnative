"""shader_split: Cars 3: Driven to Win's shaders.zip (a count and a table before a standard zip) is read as a zip, and its .vp / .fp members (8 bytes, an odd-length control section, the code area)
are read as one-stage programs; files of another layout are left alone. No game files needed."""
import io
import os
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
_had = os.environ.get('DM_GAME'); os.environ['DM_GAME'] = '0100199023B2E000'   # shader_split loads a profile at import; other tests expect no default game
import shader_split as ss
if _had is None: del os.environ['DM_GAME']
else: os.environ['DM_GAME'] = _had


def shader(sph_word, nctl=0x7d1, ncode=0x400):
    ctl = bytearray(nctl); ctl[:4] = ss.CTL_MAGIC
    struct.pack_into('<I', ctl, 0x20, nctl); struct.pack_into('<I', ctl, 0x704, ncode)
    code = bytearray(ncode); code[:4] = ss.GFX_MAGIC
    struct.pack_into('<I', code, 0x30, sph_word)
    return struct.pack('<II', nctl, 0) + bytes(ctl) + bytes(code)


def prefixed_zip(members):
    z = io.BytesIO()
    with zipfile.ZipFile(z, 'w', zipfile.ZIP_DEFLATED) as f:
        for nm, d in members.items(): f.writestr(nm, d)
    return ss.PKFF + struct.pack('<I', len(members)) + bytes(8 * len(members)) + z.getvalue()


class LenCtl(unittest.TestCase):
    def test_vertex_and_pixel_files(self):
        for sph, st in ((0x461, 'vs'), (0x1461, 'ps')):
            out = ss.lenctl_shader(shader(sph), '/a.vp') or []
            self.assertEqual([(o[1], len(o[2]), len(o[3])) for o in out], [(st, 0x7d1, 0x400)])
            self.assertIn('#LENCTL', out[0][0])

    def test_other_files_are_left_alone(self):
        self.assertIsNone(ss.lenctl_shader(b'shd.list' * 400, '/a.list'))
        self.assertIsNone(ss.lenctl_shader(shader(0x461) + b'x', '/a.vp'))   # bytes the lengths do not account for

    def test_scan_reads_the_prefixed_zip(self):
        members = {'a.vp': shader(0x461), 'b.fp': shader(0x1461), 'shaderPrograms.list': b'a.vp\0b.fp\0'}
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, 'shaders.zip')
            with open(p, 'wb') as f: f.write(prefixed_zip(members))
            jobs, zips = ss.zip_jobs([(p, 'assets/shaders/shaders.zip')])
            self.assertEqual(zips, {p})
            found = {}
            for job in jobs: found.update(ss.scan_file_in(job)[1])
        self.assertEqual(sorted(v[1] for v in found.values()), ['ps', 'vs'])


if __name__ == '__main__':
    unittest.main()
