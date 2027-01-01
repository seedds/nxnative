"""Bounded IDCL resource selection for the NVN splitter and decoder probe."""

import contextlib
import io
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dm.tools.tests.test_split_gzip import fz, ss
import idcl
import profile_guess
import romfs_image


def archive(payload, raw_size, *, version=12, extended=False):
    # The shader references an odd string-pair index, as in the base archive.
    names = (b'image\0', b'texture\0', idcl.SHADER_TYPE, b'program\0')
    name_offsets, strings = [], bytearray()
    for name in names:
        name_offsets.append(len(strings))
        strings.extend(name)
    string_table = struct.pack('<5Q', len(names), *name_offsets) + strings
    name_refs = struct.pack('<5Q', 0, 1, 0, 2, 3)
    directory = 0x7c if extended else 0x78
    string_start = directory + 2 * 0x90
    string_end = string_start + len(string_table)
    metadata = bytes(32) if extended else b''
    ids = string_end + len(metadata)
    data = ids + 4 + len(name_refs)
    blob = bytearray(string_start)
    struct.pack_into('<4sI', blob, 0, b'IDCL', version)
    struct.pack_into('<4I', blob, 0x20 if extended else 0x28, 2, int(extended), 1, 5)
    struct.pack_into('<6Q', blob, 0x40 if extended else 0x48, string_start, string_end, directory, string_end, ids, data)
    struct.pack_into('<Q', blob, directory + 0x20, 0)
    struct.pack_into('<3Q', blob, directory + 0x38, data, 1, 0x800000)
    struct.pack_into('<Q', blob, directory + 0x90 + 0x20, 3)
    struct.pack_into('<3Q', blob, directory + 0x90 + 0x38, data + 1, len(payload), raw_size)
    return blob + string_table + metadata + bytes(4) + name_refs + b'T' + payload


def jobs(root, path):
    files = [(str(path), path.name)]
    heads = {str(path): ss.file_heads([str(path)])[0]}
    return ss.plan_jobs(files, heads, [str(root)], [])


class Idcl(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'RomFS'
        self.root.mkdir()
        self.path = self.root / 'resources.dat'
        self.raw = b'render program metadata' + fz.glslc([fz.VS, fz.PS])

    def test_probe_and_split_select_only_shader_members(self):
        packed = b'\x8c\x06compressed'
        self.path.write_bytes(archive(packed, len(self.raw)))
        image = self.root.with_suffix('.img')
        romfs_image.pack(self.root, image)

        for root in (self.root, image):
            with self.subTest(root=root):
                path = root / self.path.name
                self.assertTrue(idcl.needs_oodle(path))
                self.assertEqual(profile_guess.decoder_archives([root])['oodle_idcl'], 1)
                plan, loose = jobs(root, path)
                self.assertEqual(loose, [])
                self.assertEqual(len(plan), 1)
                with mock.patch.object(ss._comp, 'oodle', return_value=self.raw) as decoder:
                    _, keys, pairs, extra = ss.scan_file(plan[0])
                decoder.assert_called_once_with(packed, len(self.raw))
                pair = (ss.skey(*fz.VS), ss.skey(*fz.PS))
                self.assertEqual(set(keys), set(pair))
                self.assertEqual(pairs, {pair})
                self.assertEqual(extra, {})

    def test_raw_shader_members_do_not_require_decoder(self):
        self.path.write_bytes(archive(self.raw, len(self.raw)))
        self.assertFalse(idcl.needs_oodle(self.path))
        self.assertEqual(profile_guess.decoder_archives([self.root])['oodle_idcl'], 0)
        plan, _ = jobs(self.root, self.path)
        with mock.patch.object(ss._comp, 'oodle') as decoder:
            _, keys, _, extra = ss.scan_file(plan[0])
        decoder.assert_not_called()
        self.assertEqual((len(keys), extra), (2, {}))

    def test_extended_header_reaches_name_references_after_metadata_and_ids(self):
        packed = b'\x8c\x06compressed'
        contents = archive(packed, len(self.raw), extended=True)
        self.path.write_bytes(contents)
        self.assertEqual(idcl.shaders(self.path), [('program', len(contents) - len(packed), len(packed), len(self.raw))])
        self.assertTrue(idcl.needs_oodle(self.path))

    def test_truncated_payload_and_bad_name_reference_are_reported(self):
        intact = archive(self.raw, len(self.raw))
        bad_ref = bytearray(intact)
        struct.pack_into('<Q', bad_ref, idcl.HEADER_SIZE + idcl.ENTRY_SIZE + 0x20, 4)
        oversized = archive(self.raw, idcl.MAX_MEMBER + 1)
        for data, error in ((intact[:-1], 'invalid payload'), (bad_ref, 'outside the type and name table'),
                            (oversized, 'payload exceeds 64 MiB')):
            with self.subTest(error=error), contextlib.redirect_stdout(io.StringIO()):
                self.path.write_bytes(data)
                self.assertFalse(idcl.needs_oodle(self.path))
                plan, loose = jobs(self.root, self.path)
                self.assertEqual(loose, [])
                _, keys, _, extra = ss.scan_file(plan[0])
                self.assertEqual(keys, {})
                self.assertEqual(extra[0], 'unreadable')
                self.assertIn(error, extra[1])

    def test_v13_header_and_lowercase_and_dxr_types(self):
        packed = b'\x8c\x06compressed'
        names = (b'image\0', b'texture\0', b'renderprogresource\0', b'program\0', b'renderprogdxrpipeline\0', b'dxr\0')
        name_offsets, strings = [], bytearray()
        for name in names:
            name_offsets.append(len(strings))
            strings.extend(name)
        string_table = struct.pack('<7Q', len(names), *name_offsets) + strings
        name_refs = struct.pack('<6Q', 0, 1, 2, 3, 4, 5)
        directory = idcl.V13_HEADER_SIZE
        string_start = directory + 3 * idcl.ENTRY_SIZE
        string_end = string_start + len(string_table)
        deps = bytes(32)
        ids = string_end + len(deps)
        extra = bytes(16)
        dep_idx = bytes(4)
        refs_end = ids + len(extra) + len(dep_idx) + len(name_refs)
        data = refs_end + 8
        blob = bytearray(string_start)
        struct.pack_into('<4sI', blob, 0, b'IDCL', 13)
        struct.pack_into('<5I', blob, 0x24, 3, 1, 1, 6, 1)
        struct.pack_into('<7Q', blob, 0x3c, len(string_table), string_start, string_end, directory, string_end, ids, data)
        struct.pack_into('<Q', blob, 0x78, refs_end)
        struct.pack_into('<Q', blob, directory + 0x20, 0)
        struct.pack_into('<3Q', blob, directory + 0x38, data, 1, 1)
        struct.pack_into('<Q', blob, directory + idcl.ENTRY_SIZE + 0x20, 2)
        struct.pack_into('<3Q', blob, directory + idcl.ENTRY_SIZE + 0x38, data + 1, len(packed), len(self.raw))
        struct.pack_into('<Q', blob, directory + 2 * idcl.ENTRY_SIZE + 0x20, 4)
        struct.pack_into('<3Q', blob, directory + 2 * idcl.ENTRY_SIZE + 0x38, data + 1 + len(packed), len(self.raw), len(self.raw))
        contents = bytes(blob) + string_table + deps + extra + dep_idx + name_refs + b'IDCL\0\0\0\0' + b'T' + packed + self.raw
        self.path.write_bytes(contents)
        self.assertEqual(idcl.shaders(self.path), [
            ('program', data + 1, len(packed), len(self.raw)),
            ('dxr', data + 1 + len(packed), len(self.raw), len(self.raw)),
        ])
        self.assertTrue(idcl.needs_oodle(self.path))
        self.assertEqual(profile_guess.decoder_archives([self.root])['oodle_idcl'], 1)
        plan, loose = jobs(self.root, self.path)
        self.assertEqual(loose, [])
        self.assertEqual(len(plan), 2)

    def test_v13_standard_header_and_empty_archive(self):
        packed = b'\x8c\x06compressed'
        contents = archive(packed, len(self.raw), version=13)
        self.path.write_bytes(contents)
        self.assertEqual(idcl.shaders(self.path), [('program', len(contents) - len(packed), len(packed), len(self.raw))])
        self.assertTrue(idcl.needs_oodle(self.path))
        self.assertEqual(profile_guess.decoder_archives([self.root])['oodle_idcl'], 1)

        empty = bytearray(0x84)
        empty[:8] = idcl.MAGIC_V13
        struct.pack_into('<6Q', empty, 0x48, 0x78, 0x80, 0x78, 0x80, 0x80, 0xc0)
        empty[0x80:] = b'IDCL'
        self.path.write_bytes(empty)
        self.assertEqual(idcl.shaders(self.path), [])
        self.assertEqual(jobs(self.root, self.path), ([], []))

    def test_other_version_is_left_to_loose_scan(self):
        self.path.write_bytes(archive(self.raw, len(self.raw), version=14))
        self.assertFalse(idcl.needs_oodle(self.path))
        plan, loose = jobs(self.root, self.path)
        self.assertEqual(plan, [])
        self.assertEqual(loose, [(str(self.path), self.path.name)])

    def test_empty_archive_ends_before_payload_alignment(self):
        empty = bytearray(0x84)
        empty[:8] = idcl.MAGIC
        struct.pack_into('<6Q', empty, 0x48, 0x78, 0x80, 0x78, 0x80, 0x80, 0xc0)
        empty[0x80:] = b'IDCL'
        self.path.write_bytes(empty)
        self.assertEqual(idcl.shaders(self.path), [])
        self.assertEqual(jobs(self.root, self.path), ([], []))

    def test_reflection_only_member_without_glslc_does_not_abort_batch(self):
        stub = b'reflection-only permutation stub with no compiled stages'
        with mock.patch.object(ss._fmt, 'open', mock.mock_open(read_data=stub + self.raw)):
            entries = [('stub', 0, len(stub), len(stub)), ('program', len(stub), len(self.raw), len(self.raw))]
            found = ss.idcl_shaders('archive.resources', 'base/archive.resources', entries)
        self.assertEqual(len(found), 2)
