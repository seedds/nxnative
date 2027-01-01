"""Gx archives mix whole GLSLC outputs with compressed shader packages."""
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'fuzz'))
import fuzz_shader_split as fixture

ss = fixture.ss


def archive(*members):
    data = bytearray(struct.pack('<4sI', b'GDAT', len(members)) + bytes(8 * len(members)))
    for i, member in enumerate(members):
        struct.pack_into('<II', data, 8 + 8 * i, len(data), len(member))
        data.extend(member)
    return bytes(data)


def package(tag, body):
    stored = zlib.compress(body)
    return tag + bytes(124) + struct.pack('>4sIII', b'BILZ', len(body), len(stored), 7) + stored


class GdatTest(unittest.TestCase):
    def test_mixed_archive(self):
        vs, ps = fixture.VS, fixture.PS
        data = archive(fixture.glslc([vs]), package(b'\0kps', b''.join(ps)) + b'padding',
                       package(b'\0bsv', bytes(72) + b''.join(vs)), package(b'\0hsc', b'other'))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'data.dat'
            path.write_bytes(data)
            _, keys, _, extra = ss.scan_file((str(path), path.name))
        self.assertEqual(extra, {})
        self.assertEqual(set(keys), {ss.skey(*vs), ss.skey(*ps)})
        self.assertIn('#RAW@', keys[ss.skey(*ps)][0])
        self.assertIn('#GLSLC@', keys[ss.skey(*vs)][0])

    def test_individual_stages(self):
        for tag, stage, shader in ((b'\0bsv', 'vs', fixture.VS), (b'\0bsp', 'ps', fixture.PS)):
            data = archive(package(tag, bytes(72) + b''.join(shader)))
            self.assertEqual([row[1:] for row in ss.gdat_shaders(data, '/data')], [(stage, *shader)])

    def test_invalid_lengths(self):
        member = package(b'\0bsp', b''.join(fixture.PS))
        for damaged in (archive(member)[:-1], archive(member[:-1]), archive(member[:132] + bytes(4) + member[136:])):
            with self.assertRaises(SystemExit):
                ss.gdat_shaders(damaged, '/data.dat')
