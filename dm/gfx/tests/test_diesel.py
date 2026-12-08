"""Diesel record-store banks: two control sections and their code areas per record, without game data."""
from pathlib import Path
import hashlib
import os
import struct
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
_had = os.environ.get('DM_GAME'); os.environ['DM_GAME'] = '01007820196A6000'   # shader_split loads a profile at import; other tests expect no default game
import shader_split as split
if _had is None: del os.environ['DM_GAME']
else: os.environ['DM_GAME'] = _had


def program(stage, salt):
    """One NVN program's control section and code area; the salt makes two programs' bytes differ, the SPH word names the stage."""
    ctl, code = bytearray(0x848), bytearray(0x100)
    ctl[:4] = split.CTL_MAGIC
    struct.pack_into('<I', ctl, 0x20, len(ctl))
    struct.pack_into('<I', ctl, 0x704, len(code))
    struct.pack_into('<I', ctl, 0x100 - 4, salt)
    code[:4] = split.GFX_MAGIC
    struct.pack_into('<I', code, 0x30, (1 if stage == 'vs' else 5) << 10 | 1)
    struct.pack_into('<I', code, len(code) - 8, salt)
    return bytes(ctl), bytes(code)


def record(salt):
    """A bank record: control A, control B, the 0xD10 descriptor, code A, code B, and a pool after them."""
    a_ctl, a_code = program('vs', salt)
    b_ctl, b_code = program('ps', salt + 1)
    d = bytearray(split.DIESEL_CODE_A)
    d[0:0x848], d[0x848:0x1090] = a_ctl, b_ctl
    return bytes(d) + a_code + b_code + bytes(0x40)


def store(records, head=b'index area'):
    """A record store: u32 0xffffffff, its size, a count (not the record count, as the game's own header shows), then the records."""
    body = head + bytes(-len(head) % 8) + b''.join(records)
    return struct.pack('<3I', 0xffffffff, 12 + len(body), len(records)) + body


def frames(*parts):
    """A stream bundle: each part is (True, data) for a zlib frame and (False, data) for a stored record."""
    return b''.join(zlib.compress(data) if zipped else data for zipped, data in parts)


class Diesel(unittest.TestCase):
    def test_a_store_of_program_records_is_a_bank(self):
        found, rejects = [], []
        self.assertTrue(split.diesel_bank(store([record(0x11), record(0x22)]), '/bank', found, rejects))
        self.assertEqual(rejects, [])
        self.assertEqual(len(found), 4)
        self.assertEqual(sorted(st for _, st, _, _ in found), ['ps', 'ps', 'vs', 'vs'])
        for _, stage, ctl, code in found:   # the key is the control's own length (0x848 here) and the code area
            self.assertEqual(split.skey(ctl, code), hashlib.sha256(ctl[:0x848] + code).hexdigest()[:16])
            self.assertIsNone(split.check('test', stage, ctl, code))

    def test_bundle_frames_before_the_bank_are_left_out(self):
        bank = store([record(0x31)])
        found, rejects = split.diesel_bundle(frames((True, b'asset record' * 64), (False, b'\x5a' * 0x80), (True, bank), (False, bytes(16))), '/a.bundle')
        self.assertEqual(rejects, [])
        self.assertEqual([st for _, st, _, _ in found], ['vs', 'ps'])

    def test_scan_file_dispatches_a_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'stream_default_1.bundle'
            path.write_bytes(frames((True, b'asset record' * 64), (True, store([record(0x41), record(0x42)]))))
            rel, found, pairs, extra = split.scan_file((str(path), path.name))
        self.assertEqual(rel, 'stream_default_1.bundle')
        self.assertEqual(len(found), 4)
        self.assertEqual(sorted({st for _, st, _, _ in found.values()}), ['ps', 'vs'])
        self.assertEqual(len(pairs), 2)   # each record is one vertex/pixel variation of the same pipeline
        self.assertEqual(extra, {})

    def test_scan_file_dispatches_a_header_bundle(self):
        # a header bundle puts its first frame after eight bytes and a length (PAYDAY 2's 2,609 `_h.bundle`)
        bank = store([record(0x45)])
        frame = zlib.compress(bank)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'stream_default_h.bundle'
            path.write_bytes(struct.pack('<3I', len(bank), 0, len(frame) + 4) + frame)
            rel, found, pairs, extra = split.scan_file((str(path), path.name))
        self.assertEqual(rel, 'stream_default_h.bundle')
        self.assertEqual(sorted(st for _, st, _, _ in found.values()), ['ps', 'vs'])
        self.assertEqual(len(pairs), 1)

    def test_a_damaged_pair_is_left_out_and_counted(self):
        data = bytearray(store([record(0x51), record(0x52)]))
        at = data.find(split.CTL_MAGIC) + len(record(0x51)) + 0x848   # record 1's control B: its magic is gone, its code area is still there
        data[at:at + 4] = bytes(4)
        found, rejects = [], []
        self.assertTrue(split.diesel_bank(bytes(data), '/damaged', found, rejects))
        self.assertEqual([st for _, st, _, _ in found], ['vs', 'ps', 'vs'])
        self.assertEqual(len(rejects), 1)
        self.assertIn('no control section', rejects[0])

    def test_a_store_of_another_asset_type_is_skipped_without_a_word(self):
        other = struct.pack('<3I', 0xffffffff, 12 + 0x100, 3) + bytes(0x100)
        found, rejects = [], []
        self.assertFalse(split.diesel_bank(other, '/assets', found, rejects))
        self.assertEqual((found, rejects), ([], []))
        self.assertEqual(split.diesel_bundle(other + bytes(0x20), '/assets.bundle'), ([], []))

    def test_a_bank_inside_a_record_is_read_one_store_deeper(self):
        found, rejects = [], []
        split.diesel_store(store([zlib.compress(store([record(0x61)]))]), '/outer', found, rejects)
        self.assertEqual([st for _, st, _, _ in found], ['vs', 'ps'])
        self.assertEqual(rejects, [])


if __name__ == '__main__':
    unittest.main()
