"""Avalanche Octane PK\\xff\\xff indexed ZIP shader archive reader (Cars 3: Driven to Win)."""
import io
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'fuzz'))
import fuzz_shader_split as fixture

ss = fixture.ss


def make_octane_shader(stage: str, ctl_size: int = 0x838, code_size: int = 0x200) -> bytes:
    ctl = bytearray(ctl_size)
    struct.pack_into('<I', ctl, 0, 0x98761234)
    struct.pack_into('<I', ctl, 0x20, ctl_size)
    struct.pack_into('<I', ctl, 0x704, code_size)
    if stage == 'cs':
        struct.pack_into('<3I', ctl, 0x748, 64, 1, 1)
        code = b'\xf0\x07\x20\xe2' + bytes(code_size - 4)
    else:
        sph_kind = {'vs': 1, 'ps': 5}[stage]
        code = bytearray(code_size)
        struct.pack_into('<I', code, 0, 0x12345678)
        struct.pack_into('<I', code, 0x30, (sph_kind << 10) | 0x61)
    return struct.pack('<Q', ctl_size) + bytes(ctl) + bytes(code)


def write_octane_zip(path: Path, members: dict[str, bytes]) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    prefix = b'PK\xff\xff' + struct.pack('<I', len(members)) + bytes(len(members) * 8)
    raw = buf.getvalue()
    # Adjust central directory local-header offsets and EOCD CD offset by len(prefix)
    # Wait: zipfile.ZipFile automatically handles prepended bytes when reading via EOCD!
    path.write_bytes(prefix + raw)


class OctaneZipShaderTests(unittest.TestCase):
    def test_octane_shader_stages_and_ctl_sizes(self):
        for stage, ctl_size in [('vs', 0x7d1), ('ps', 0x838), ('cs', 0x838)]:
            blob = make_octane_shader(stage, ctl_size=ctl_size)
            found = []
            ss.scan_blob(blob, f'/assets/shaders/shaders.zip/test.{stage}', found)
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0][1], stage)
            self.assertEqual(len(found[0][2]), ctl_size)

    def test_zip_jobs_schedules_only_shaders_and_claims_non_shader_zips(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sh_zip = root / 'shaders.zip'
            asset_zip = root / 'mcqueen.zip'
            vs_blob = make_octane_shader('vs', 0x838)
            ps_blob = make_octane_shader('ps', 0x838)
            cs_blob = make_octane_shader('cs', 0x838)
            write_octane_zip(sh_zip, {
                'shaderPrograms.list': b'a.vp\0b.fp\0c.cp\0',
                'a.vp': vs_blob,
                'b.fp': ps_blob,
                'c.cp': cs_blob,
                'vformat.vtxf': b'return {}',
            })
            write_octane_zip(asset_zip, {
                'body.tbody': b'\x00' * 128,
                'mesh.oct': b'\x01' * 128,
            })
            files = [(str(sh_zip), 'assets/shaders/shaders.zip'), (str(asset_zip), 'assets/characters/mcqueen.zip')]
            jobs, claimed = ss.zip_jobs(files)
            self.assertEqual(claimed, {str(sh_zip), str(asset_zip)})
            scheduled = {nm for _, _, (_, nms) in jobs for nm in nms}
            self.assertEqual(scheduled, {'a.vp', 'b.fp', 'c.cp'})
            out = []
            for p, r, (_, nms) in jobs:
                ss.zip_shaders(p, r, nms, out)
            self.assertEqual(sorted(st for _, st, _, _ in out), ['cs', 'ps', 'vs'])

    def test_missing_listed_member_fails_loud(self):
        with tempfile.TemporaryDirectory() as td:
            sh_zip = Path(td) / 'shaders.zip'
            write_octane_zip(sh_zip, {
                'shaderPrograms.list': b'missing.vp\0',
                'other.txt': b'hi',
            })
            with self.assertRaises(SystemExit):
                ss.zip_jobs([(str(sh_zip), 'assets/shaders/shaders.zip')])


if __name__ == '__main__':
    unittest.main()
