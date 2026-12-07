"""The shader split of a legacy Unreal pak whose index and entries are encrypted (Little Nightmares II: Helios-Switch.pak): the key comes from main and goes with the jobs; a synthetic pak
and main, no game files or keys."""
import contextlib
import io
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
import uepak
_had = os.environ.get('DM_GAME'); os.environ['DM_GAME'] = '010029B0118E8000'   # shader_split loads a profile at import; other tests expect no default
import shader_split as ss
if _had is None: del os.environ['DM_GAME']
else: os.environ['DM_GAME'] = _had


def aes_encrypt(key, data):
    import ctypes
    data += bytes(-len(data) % 16)
    cc = ctypes.CDLL('/usr/lib/libSystem.B.dylib').CCCrypt
    out = ctypes.create_string_buffer(len(data)); moved = ctypes.c_size_t()
    assert cc(0, 0, 2, key, len(key), None, data, len(data), out, len(data), ctypes.byref(moved)) == 0
    return out.raw[:moved.value]


def fstr(s):
    b = s.encode() + b'\0'
    return struct.pack('<i', len(b)) + b


def legacy_pak(path, key, files):
    """A version 4 pak: each file stored without compression behind a 53-byte entry header, its bytes and the index AES-encrypted with key (the 0x2d footer of Unreal Engine 4.18)"""
    data, index = bytearray(), fstr('../../../') + struct.pack('<i', len(files))
    for name, body in files.items():
        off = len(data)
        data += bytes(53) + aes_encrypt(key, body)
        index += fstr(name) + struct.pack('<qqqi', off, len(body), len(body), 0) + bytes(20) + struct.pack('<BI', 1, 0)
    ioff = len(data)
    data += aes_encrypt(key, bytes(index))
    data += struct.pack('<BIIQQ', 1, uepak.PAK_MAGIC, 4, ioff, len(index)) + bytes(20)
    path.write_bytes(bytes(data))


class InlineShaderZlib(unittest.TestCase):
    def test_shader_header_can_follow_multiple_input_chunks(self):
        code = ss.GFX_MAGIC + bytes(0x7c)
        control = bytearray(0x880)
        control[:4] = uepak.CTL_MAGIC
        struct.pack_into('<I', control, 0x20, len(control))
        struct.pack_into('<I', control, 0x704, len(code))
        record = b'LSLGSV' + struct.pack('<I', len(code)) + code + struct.pack('<I', len(control)) + control
        stream = zlib.compress(record)
        # Non-final empty stored blocks delay the first output past the probe's first chunk.
        stream = stream[:2] + b'\x00\x00\x00\xff\xff' * 70 + stream[2:]
        package = struct.pack('<I', len(stream)) + stream
        out = []
        ss.ue_inline_shaders(package, '/Game.pak#M', out)
        self.assertEqual(out, [('/Game.pak#M#UE4', 'vs', bytes(control), code)])

    def test_matching_header_requires_a_stream_that_fills_its_declared_span(self):
        stream = zlib.compress(b'LSLG') + b'trailing bytes'
        out = []
        ss.ue_inline_shaders(struct.pack('<I', len(stream)) + stream, '/Game.pak#M', out)
        self.assertEqual(out, [])


class InlineShaderOodle(unittest.TestCase):
    def test_framed_stream_without_literal_lslg(self):
        code = ss.GFX_MAGIC + bytes(0x7c)
        control = bytearray(0x880)
        control[:4] = uepak.CTL_MAGIC
        struct.pack_into('<I', control, 0x20, len(control))
        struct.pack_into('<I', control, 0x704, len(code))
        record = b'LSLGSV' + struct.pack('<I', len(code)) + code + struct.pack('<I', len(control)) + control
        stream = b'\x8c\x0c' + b'encoded header'
        false_stream = b'\x8c\x0c' + b'not a shader'
        false_frame = struct.pack('<QI', len(record), len(false_stream)) + false_stream
        frame = struct.pack('<QI', len(record), len(stream)) + stream
        out = []
        with patch.object(ss, '_OODLE', object()), patch.object(ss, 'oodle_supposed', side_effect=[None, record]) as decode:
            ss.ue_inline_shaders(false_frame + frame, '/Game.pak#M', out)
        self.assertEqual(decode.call_count, 2)
        self.assertEqual(out, [(f'/Game.pak#M#UE{len(false_frame) + 12:x}', 'vs', bytes(control), code)])

    def test_frame_too_short_for_lslg_never_reaches_the_decoder(self):
        stream = b'\x8c\x06' + bytes(6)
        frame = struct.pack('<QI', 217, len(stream)) + stream
        with patch.object(ss, '_OODLE', object()), patch.object(ss, 'oodle_supposed') as decode:
            out = []
            ss.ue_inline_shaders(frame, '/Game.pak#M', out)
        decode.assert_not_called()
        self.assertEqual(out, [])

    def test_literal_inside_compressed_data_is_not_a_stored_shader(self):
        control = bytearray(0x880)
        control[:4] = uepak.CTL_MAGIC
        struct.pack_into('<I', control, 0x20, len(control))
        tag = b'LSLGSP'
        false_record = tag + struct.pack('<II', 0, len(control)) + control
        code = ss.GFX_MAGIC + bytes(0x7c)
        struct.pack_into('<I', control, 0x704, len(code))
        record = tag + struct.pack('<I', len(code)) + code + struct.pack('<I', len(control)) + control
        data = struct.pack('<I', len(false_record)) + false_record + struct.pack('<I', len(record)) + record
        out = []
        ss.ue_inline_shaders(data, '/Game.pak#M', out)
        self.assertEqual(out, [(f'/Game.pak#M#UE{len(false_record) + 8:x}', 'ps', bytes(control), code)])


@unittest.skipUnless(sys.platform == 'darwin', 'CommonCrypto')
class EncryptedLegacyPak(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name); self.key = bytes(range(7, 39))
        self.pak = self.tmp / 'Helios-Switch.pak'
        legacy_pak(self.pak, self.key, {'Engine/GlobalShaderCache-GLSL_SWITCH.bin': b'global shaders', 'Helios/M_A.uexp': b'a material'})
        ro = bytearray(os.urandom(0x2000)); ro[0x400:0x420] = self.key   # the key stored whole in main's read-only data
        self.main = (bytes(0x1000) + bytes(ro), 0x1000, 0x3000)
        ss._PAKS.pop(str(self.pak), None); self.addCleanup(ss._PAKS.pop, str(self.pak), None)

    def jobs(self, mains):
        with patch.object(uepak, 'nso_image', return_value=self.main):
            return ss.ue_legacy_jobs([(str(self.pak), 'Helios-Switch.pak')], mains=mains)

    def test_the_jobs_carry_the_key_from_main(self):
        jobs, taken = self.jobs(['main'])
        self.assertEqual(taken, {str(self.pak)})
        self.assertEqual(sorted(n for _, _, (tag, names, key) in jobs for n in names), ['Engine/GlobalShaderCache-GLSL_SWITCH.bin', 'Helios/M_A.uexp'])
        self.assertEqual({key for _, _, (_, _, key) in jobs}, {self.key})

    def test_the_next_main_is_tried_when_one_holds_no_key(self):
        other = (bytes(0x3000), 0x1000, 0x3000)
        with patch.object(uepak, 'nso_image', side_effect=[other, self.main]):
            jobs, _ = ss.ue_legacy_jobs([(str(self.pak), 'Helios-Switch.pak')], mains=['base main', 'update main'])
        self.assertEqual({key for _, _, (_, _, key) in jobs}, {self.key})

    def test_no_key_in_main_leaves_the_pak_out_with_a_red_line(self):
        said = io.StringIO()
        with contextlib.redirect_stdout(said): self.assertEqual(self.jobs([]), ([], {str(self.pak)}))
        self.assertIn(f'/Helios-Switch.pak: the pak cannot be read ({self.pak}: the index is encrypted and no key in main', said.getvalue())

    def test_a_job_reads_the_encrypted_files_with_its_key(self):
        jobs, _ = self.jobs(['main'])
        seen = []
        with patch.object(ss, 'ue_inline_shaders', side_effect=lambda d, label, out, *, scan_ue4_frames: seen.append((label, d, scan_ue4_frames))):
            for path, rel, args in jobs: ss.scan_file((path, rel, args))
        self.assertEqual(sorted(seen), [('/Helios-Switch.pak#Engine/GlobalShaderCache-GLSL_SWITCH.bin', b'global shaders', True),
                                        ('/Helios-Switch.pak#Helios/M_A.uexp', b'a material', True)])


if __name__ == '__main__': unittest.main()
