"""Read the BL shader archive with synthetic tables and GLSLC payloads."""
import io
import random
import struct
import unittest
import zipfile

from dm.gfx.tests.test_d11_pack import glslc_stage, split, stage_pair


def archive_data(masks, corrupt=False):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_STORED if corrupt else zipfile.ZIP_DEFLATED) as z:
        z.writestr('shaders.pac', b'ARC\0\0\1' + bytes(26) + glslc_stage('vs', 5))
        z.comment = bytes((3 - archive.tell()) % 4)
    decoded = bytearray(archive.getvalue())
    if corrupt:
        decoded[30 + len('shaders.pac') + 7] ^= 1
    seed = decoded[15] & 0x7f
    for offset in range(16, len(decoded) - 3, 4):
        mask = masks[15 + (seed + (offset - 16) // 4) % 17]
        struct.pack_into('<I', decoded, offset, struct.unpack_from('<I', decoded, offset)[0] ^ mask)
    for offset in range(0, len(decoded) - 3, 4):
        mask = masks[(8 + offset // 4) % 15]
        struct.pack_into('<I', decoded, offset, struct.unpack_from('<I', decoded, offset)[0] ^ mask)
    return bytes((byte >> 3) | ((decoded[i - 1] & 7) << 5) for i, byte in enumerate(decoded))


class BLShaderArchiveTests(unittest.TestCase):
    def setUp(self):
        rng = random.Random(28)
        self.masks = [rng.getrandbits(32) for _ in range(32)]
        self.main = bytes(92) + struct.pack('<32I', *self.masks) + bytes(8)

    def test_reads_glslc_with_relocated_tables(self):
        data = archive_data(self.masks)
        label = '/Data/Shaders/Shader.dat'
        ctl, code = stage_pair('vs', 5)
        expected = [(f'{label}#shaders.pac#GLSLC@0x20', 'vs', ctl, code)]
        self.assertEqual(split.bl_shader_archive(data, self.main, label), expected)
        self.assertEqual(split.bl_shader_archive(data, bytes(44) + self.main, label), expected)
        self.assertEqual(split.bl_shader_archive(data, bytes(len(self.main)), label), [])

    def test_bad_member_crc_is_reported(self):
        with self.assertRaisesRegex(SystemExit, 'Bad CRC'):
            split.bl_shader_archive(archive_data(self.masks, corrupt=True), self.main, 'Shader.dat')
