"""Control sections with an extension after their standard 0x880 bytes in a raw Unreal shader archive (Professor Layton and the New World of Steam), with synthetic records only."""
from pathlib import Path
import struct
import sys
import unittest

REPO = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(REPO / 'dm/gfx/tools'), str(Path(__file__).parent)]
import uepak


def record(nctl_total, base, ext, total_field, *, code_len=0x200, filler=0):
    """A raw record in the untagged layout: u32 code length, the code area, u32 control length, the control section.
    The control section starts with CTL_MAGIC; its header words +0x14, +0x18 and +0x20 are given, as is the length word before the magic."""
    code = bytes([0x78, 0x56, 0x34, 0x12]) + bytes(code_len - 4)
    ctl = bytearray(filler.to_bytes(1, 'big') * nctl_total)
    ctl[0:4] = uepak.CTL_MAGIC
    struct.pack_into('<I', ctl, 0x704, code_len)   # the control section's own word for the code area's length
    struct.pack_into('<I', ctl, 0x14, base); struct.pack_into('<I', ctl, 0x18, ext); struct.pack_into('<I', ctl, 0x20, total_field)
    return struct.pack('<I', code_len) + code + struct.pack('<I', nctl_total) + bytes(ctl)


class ExtendedControl(unittest.TestCase):
    def test_extended_control_section_reads_as_the_standard_part(self):
        # 0x878 + 0x7908 + 7 = 0x8188: the first of Professor Layton's four
        s = record(0x8188, 0x878, 0x7908, 0x8188, filler=0xA5)
        got = uepak.raw_record(s)
        self.assertIsNotNone(got, 'an extended control section is a raw record')
        assert got is not None
        ctl, code = got
        self.assertEqual(len(ctl), 0x880); self.assertEqual(len(code), 0x200)
        self.assertEqual(struct.unpack_from('<I', ctl, 0x20)[0], 0x880, '+0x20 names the standard length, so the host reads the section as one without an extension')
        self.assertEqual(ctl[0x100], 0xA5, 'the standard part is the record\'s own bytes')
        self.assertTrue(all(ctl[i] == 0xA5 for i in range(0x100, 0x700)), 'nothing of the extension leaks in')

    def test_every_extended_length_is_taken(self):
        for total, ext, gap in ((0xe4ba8, 0xe432c, 4), (0x84488, 0x83c0c, 4), (0x16f00, 0x16681, 7)):
            self.assertEqual(total, 0x878 + ext + gap)
            self.assertEqual(total % 4, 0)
            got = uepak.raw_record(record(total, 0x878, ext, total, code_len=0x40))
            self.assertIsNotNone(got, f'{total:#x}'); assert got is not None; self.assertEqual(len(got[0]), 0x880)

    def test_a_header_that_does_not_describe_the_layout_is_refused(self):
        s = record(0x8188, 0x878, 0x7908, 0x8188)
        words = bytearray(s); struct.pack_into('<I', words, 4 + 0x200, 0x8180)   # the length word before the magic
        self.assertIsNone(uepak.raw_record(bytes(words)), 'the length word before the magic differs from +0x20')
        self.assertIsNone(uepak.raw_record(record(0x8188, 0x870, 0x7908, 0x8188)), 'the base length is not 0x878')
        self.assertIsNone(uepak.raw_record(record(0x8188, 0x878, 0, 0x8188)), 'no extension: 0x8188 bytes are not the standard layout')
        self.assertIsNone(uepak.raw_record(record(0x8188, 0x878, 0x7908, 0x8188) + b'\0' * 0x100 + record(0x8188, 0x878, 0x7908, 0x8188)), 'two valid layouts: not unique')
        self.assertIsNone(uepak.raw_record(record(0x8186, 0x878, 0x7906, 0x8186)), 'a length that is not a multiple of 4')

    def test_the_standard_layout_still_reads(self):
        s = record(0x880, 0x878, 0, 0x880)
        got = uepak.raw_record(s)
        self.assertIsNotNone(got); assert got is not None; self.assertEqual(len(got[0]), 0x880)
        self.assertEqual(struct.unpack_from('<I', got[0], 0x20)[0], 0x880, 'an unextended section is handed out as it is')
        self.assertIsNone(uepak.raw_record(b'LSLG' + s[4:]), 'an LSLG record is not raw')


if __name__ == '__main__':
    unittest.main()
