"""shader_split.trpfs_jobs: Trinity archive / descriptor pack matching, including mod descriptors that drop individual files or whole packs from arc/data.trpfd. Synthetic archives, no game files needed."""
import contextlib
import io
import os
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
sys.path.insert(0, str(REPO / 'dm/tools'))
_had = os.environ.get('DM_GAME'); os.environ['DM_GAME'] = '0100A3D008C5C000'   # shader_split loads a profile at import; other tests expect no default game
import shader_split as ss
if _had is None: del os.environ['DM_GAME']
else: os.environ['DM_GAME'] = _had


class FlatBuilder:
    """Minimal forward-written FlatBuffers helper matching shader_split.fb_*."""
    def __init__(self):
        self.buf = bytearray()

    def align(self, n=4):
        rem = len(self.buf) % n
        if rem:
            self.buf += bytes(n - rem)

    def patch_ref(self, slot, target):
        struct.pack_into('<I', self.buf, slot, target - slot)

    def add_string(self, text):
        self.align(4)
        off = len(self.buf)
        raw = text.encode('utf-8')
        self.buf += struct.pack('<I', len(raw)) + raw + b'\0'
        return off

    def add_u64_vec(self, vals):
        self.align(8)
        off = len(self.buf)
        self.buf += struct.pack('<I', len(vals))
        for v in vals:
            self.buf += struct.pack('<Q', v)
        return off

    def add_ref_vec(self, count):
        """Reserve a vector of `count` uoffset slots and return (vec_off, [slot_off, ...])."""
        self.align(4)
        off = len(self.buf)
        self.buf += struct.pack('<I', count)
        slots = []
        for _ in range(count):
            slots.append(len(self.buf))
            self.buf += bytes(4)
        return off, slots

    def add_table(self, fields):
        """Write a vtable + table. Each entry in fields is None (absent), ('u64', val), or 'ref'.
        Returns (table_off, {field_index: ref_slot_off})."""
        self.align(4)
        vtable_off = len(self.buf)
        vtable_len = 4 + 2 * len(fields)
        field_offs = []
        cursor = 4   # table begins with i32 soffset to vtable
        for item in fields:
            if item is None:
                field_offs.append(0)
                continue
            align = 8 if isinstance(item, tuple) and item[0] == 'u64' else 4
            if cursor % align:
                cursor += align - (cursor % align)
            field_offs.append(cursor)
            cursor += align
        self.buf += struct.pack('<HH', vtable_len, cursor)
        for fo in field_offs:
            self.buf += struct.pack('<H', fo)
        self.align(8)
        table_off = len(self.buf)
        self.buf += struct.pack('<i', table_off - vtable_off)
        ref_slots = {}
        for idx, (item, fo) in enumerate(zip(fields, field_offs)):
            if item is None:
                continue
            pad = (table_off + fo) - len(self.buf)
            if pad:
                self.buf += bytes(pad)
            if item == 'ref':
                ref_slots[idx] = len(self.buf)
                self.buf += bytes(4)
            elif item[0] == 'u64':
                self.buf += struct.pack('<Q', item[1])
            else:
                raise ValueError(item)
        return table_off, ref_slots


def build_trpfd(file_entries, pack_specs):
    """Build a synthetic arc/data.trpfd.
    file_entries: [(file_hash, pack_index)] (pack_index 0 omits field 0 as FlatBuffers default).
    pack_specs: [(pack_name, pack_size)] (pack_size None omits field 0 as FlatBuffers default 0)."""
    fb = FlatBuilder()
    fb.buf += bytes(4)   # root offset placeholder at 0
    root, refs = fb.add_table(['ref', 'ref', 'ref', 'ref'])
    fb.patch_ref(0, root)
    fb.patch_ref(refs[0], fb.add_u64_vec([h for h, _ in file_entries]))
    names_vec, name_slots = fb.add_ref_vec(len(pack_specs))
    fb.patch_ref(refs[1], names_vec)
    for slot, (name, _) in zip(name_slots, pack_specs):
        fb.patch_ref(slot, fb.add_string(name))
    file_infos_vec, file_info_slots = fb.add_ref_vec(len(file_entries))
    fb.patch_ref(refs[2], file_infos_vec)
    for slot, (_, idx) in zip(file_info_slots, file_entries):
        t, _ = fb.add_table([None if idx == 0 else ('u64', idx)])
        fb.patch_ref(slot, t)
    pack_infos_vec, pack_info_slots = fb.add_ref_vec(len(pack_specs))
    fb.patch_ref(refs[3], pack_infos_vec)
    for slot, (_, size) in zip(pack_info_slots, pack_specs):
        t, _ = fb.add_table([None if size is None else ('u64', size)])
        fb.patch_ref(slot, t)
    return bytes(fb.buf)


def build_trpfs(pack_file_hashes):
    """Build a synthetic arc/data.trpfs with one pack per list of file hashes in pack_file_hashes."""
    fb = FlatBuilder()
    fb.buf += ss.ONEPACK + bytes(8)   # u64 root_at placeholder at +8
    pack_offsets = []
    for hashes in pack_file_hashes:
        fb.align(8)
        pack_off = len(fb.buf)
        fb.buf += bytes(4)   # pack root offset placeholder at pack_off
        pt, prefs = fb.add_table(['ref'])
        fb.patch_ref(pack_off, pt)
        fb.patch_ref(prefs[0], fb.add_u64_vec(hashes))
        pack_offsets.append(pack_off)
    fb.align(8)
    root_at = len(fb.buf)
    fb.buf += bytes(4)   # filesystem root offset placeholder at root_at
    sr, srefs = fb.add_table(['ref', 'ref'])
    fb.patch_ref(root_at, sr)
    fb.patch_ref(srefs[0], fb.add_u64_vec([0x1000 + i for i in range(len(pack_offsets))]))
    fb.patch_ref(srefs[1], fb.add_u64_vec(pack_offsets))
    struct.pack_into('<Q', fb.buf, 8, root_at)
    return bytes(fb.buf), pack_offsets


class TrpfsJobs(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def run_jobs(self, trpfd, trpfs, parts=64):
        arc = self.tmp / 'arc'
        arc.mkdir(exist_ok=True)
        p_fs = arc / 'data.trpfs'
        p_fd = arc / 'data.trpfd'
        p_fs.write_bytes(trpfs)
        p_fd.write_bytes(trpfd)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            jobs, taken = ss.trpfs_jobs([(str(p_fs), 'arc/data.trpfs'), (str(p_fd), 'arc/data.trpfd')], parts=parts)
        packs = [entry for _, _, batch in jobs for entry in batch]
        return packs, taken, out.getvalue(), {str(p_fs), str(p_fd)}

    def test_all_packs_listed(self):
        trpfs, offs = build_trpfs([[0x11, 0x12], [0x21]])
        trpfd = build_trpfd(
            [(0x11, 0), (0x12, 0), (0x21, 1)],
            [('arc/system_resource.trpak', 4096), ('arc/ik_effect.trpak', 8192)],
        )
        packs, taken, log, expected_taken = self.run_jobs(trpfd, trpfs)
        self.assertEqual(packs, [(offs[0], 'arc/system_resource.trpak'), (offs[1], 'arc/ik_effect.trpak')])
        self.assertEqual(taken, expected_taken)
        self.assertEqual(log, '')

    def test_first_file_dropped_and_whole_packs_skipped(self):
        # Pack 0: first file (0x11) moved loose by mod, second file (0x12) remains in descriptor.
        # Pack 1: all files moved loose by mod (unlisted).
        # Pack 2: empty pack (no file hashes).
        # Pack 3: listed with FlatBuffers omitted default-0 pack size.
        trpfs, offs = build_trpfs([[0x11, 0x12], [0x21, 0x22], [], [0x41]])
        trpfd = build_trpfd(
            [(0x12, 0), (0x41, 1)],
            [('arc/system_resource.trpak', 4096), ('arc/zero_size.trpak', None)],
        )
        packs, taken, log, expected_taken = self.run_jobs(trpfd, trpfs)
        self.assertEqual(packs, [(offs[0], 'arc/system_resource.trpak'), (offs[3], 'arc/zero_size.trpak')])
        self.assertEqual(taken, expected_taken)
        self.assertEqual(log.strip(), 'arc/data.trpfs: skipped 2 pack(s) with no file listed in the descriptor')

    def test_zero_matching_packs_is_red(self):
        trpfs, _ = build_trpfs([[0x11], [0x21]])
        trpfd = build_trpfd([(0x99, 0)], [('arc/other.trpak', 1024)])
        with self.assertRaises(SystemExit) as ctx:
            self.run_jobs(trpfd, trpfs)
        self.assertIn('[RED] arc/data.trpfs: no pack has any file the descriptor lists', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
