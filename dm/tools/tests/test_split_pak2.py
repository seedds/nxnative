"""Synthetic PAK2/RSC0 resources exercise the archive reader and GLSLC stage pairing."""
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'fuzz'))
import fuzz_shader_split as fixture

ss = fixture.ss


def resource(body, compressed):
    data = zlib.compress(body) if compressed else body
    return struct.pack('<4sIII16x', b'RSC0', len(data), len(body), int(compressed)) + data


def archive(entries):
    payload = bytearray(0x30)
    directory = bytearray()
    for number, (raw, compressed) in enumerate(entries):
        stored = zlib.compress(raw) if compressed else raw
        padding = -len(stored) % 16
        directory += struct.pack('<Q4I7xB', number, len(payload), len(stored), len(stored) + padding, len(raw), int(compressed))
        payload += stored + bytes(padding)
    struct.pack_into('<4sHHI4xQ', payload, 0, b'PAK2', 1, 1, len(entries), len(payload))
    return bytes(payload + directory)


class Pak2Test(unittest.TestCase):
    def test_two_zlib_layers_keep_the_whole_program_and_its_stage_pair(self):
        output = fixture.glslc([fixture.VS, fixture.PS])
        data = archive([
            (b'media', False),
            (resource(b'ordinary material', False), True),
            (resource(output, True), True),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'pack'
            path.write_bytes(data)
            _, keys, pairs, extra = ss.scan_file((str(path), path.name))
        vs, ps = ss.skey(*fixture.VS), ss.skey(*fixture.PS)
        self.assertEqual(extra, {})
        self.assertEqual({key: value[1:] for key, value in keys.items()},
                         {vs: ('vs', *fixture.VS), ps: ('ps', *fixture.PS)})
        self.assertEqual(pairs, {(vs, ps)})

    def test_stored_shader_and_damaged_entries(self):
        output = fixture.glslc([fixture.VS])
        raw = resource(output, False)
        data = archive([(raw, False)])
        self.assertEqual([item[1:] for item in ss.pak2_shaders(data, '/pack')], [('vs', *fixture.VS)])

        bad_range = bytearray(data)
        struct.pack_into('<I', bad_range, len(bad_range) - 24, len(bad_range))
        bad_size = bytearray(resource(output, True))
        struct.pack_into('<I', bad_size, 8, len(output) + 1)
        huge_size = bytearray(bad_size)
        struct.pack_into('<I', huge_size, 8, ss.PAK2_SHADER_MAX + 1)
        for damaged, error in (
            (data[:-1], 'index does not fit'),
            (bad_range, 'invalid PAK2 entry range'),
            (archive([(bad_size, True)]), 'zlib stream does not match'),
            (archive([(huge_size, True)]), 'shader resource exceeds'),
            (archive([(resource(output + b'extra', True), True)]), 'GLSLC output does not fill'),
        ):
            with self.subTest(error), self.assertRaisesRegex(SystemExit, error):
                ss.pak2_shaders(damaged, '/pack')


if __name__ == '__main__':
    unittest.main()
