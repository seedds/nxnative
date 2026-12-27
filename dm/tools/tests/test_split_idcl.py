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
from dm.gfx.tests.test_dmsh_rt_build import record, replace
import romfs_image


def archive(payload, raw_size, *, version=12, extended=False, shader_type=None):
    # The shader references an odd string-pair index, as in the base archive.
    # Version 13 moves the extended layout four bytes on, adds a 16-byte record before the reference table and lower-cases the type.
    v13 = version == 13
    names = (b'image\0', b'texture\0', shader_type or (idcl.SHADER_TYPE_13 if v13 else idcl.SHADER_TYPE), b'program\0')
    name_offsets, strings = [], bytearray()
    for name in names:
        name_offsets.append(len(strings))
        strings.extend(name)
    string_table = struct.pack('<5Q', len(names), *name_offsets) + strings
    name_refs = struct.pack('<5Q', 0, 1, 0, 2, 3)
    directory = 0x88 if v13 else 0x7c if extended else 0x78
    string_start = directory + 2 * 0x90
    string_end = string_start + len(string_table)
    metadata = bytes(32) if extended or v13 else b''
    records = bytes(16) if v13 else b''
    ids = string_end + len(metadata)
    data = ids + len(records) + 4 + len(name_refs)
    blob = bytearray(string_start)
    struct.pack_into('<4sI', blob, 0, b'IDCL', version)
    if v13:
        struct.pack_into('<5I', blob, 0x24, 2, 1, 1, 5, 1)
    else:
        struct.pack_into('<4I', blob, 0x20 if extended else 0x28, 2, int(extended), 1, 5)
    struct.pack_into('<6Q', blob, 0x44 if v13 else 0x40 if extended else 0x48, string_start, string_end, directory, string_end, ids, data)
    struct.pack_into('<Q', blob, directory + 0x20, 0)
    struct.pack_into('<3Q', blob, directory + 0x38, data, 1, 0x800000)
    struct.pack_into('<Q', blob, directory + 0x90 + 0x20, 3)
    struct.pack_into('<3Q', blob, directory + 0x90 + 0x38, data + 1, len(payload), raw_size)
    return blob + string_table + metadata + records + bytes(4) + name_refs + b'T' + payload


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
                with mock.patch.object(ss, 'oodle', return_value=self.raw) as decoder:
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
        with mock.patch.object(ss, 'oodle') as decoder:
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

    def test_source_only_member_leaves_the_others_of_its_batch(self):
        # Indiana Jones and the Great Circle: a member with GLSL source and no GPU code used to drop every member of its job
        source = b'#version 460 core\nvoid main() {}\n'
        self.path.write_bytes(self.raw + source + self.raw)
        entries = [('a', 0, len(self.raw), len(self.raw)), ('source', len(self.raw), len(source), len(source)),
                   ('b', len(self.raw) + len(source), len(self.raw), len(self.raw))]
        with contextlib.redirect_stdout(io.StringIO()) as said:
            _, keys, pairs, extra = ss.scan_file((str(self.path), self.path.name, (idcl.MAGIC, entries)))
        self.assertEqual(set(keys), {ss.skey(*fz.VS), ss.skey(*fz.PS)})
        self.assertEqual(extra, {})
        self.assertIn('1 renderer member(s) hold GLSL source and no GPU code', said.getvalue())

    def test_version_13_selects_its_shader_members(self):
        packed = b'\x8c\x06compressed'
        self.path.write_bytes(archive(packed, len(self.raw), version=13))
        self.assertEqual(idcl.shaders(self.path), [('program', idcl.shaders(self.path)[0][1], len(packed), len(self.raw))])
        self.assertTrue(idcl.needs_oodle(self.path))
        plan, loose = jobs(self.root, self.path)
        self.assertEqual((len(plan), loose), (1, []))
        with mock.patch.object(ss, 'oodle', return_value=self.raw) as decoder:
            _, keys, pairs, extra = ss.scan_file(plan[0])
        decoder.assert_called_once_with(packed, len(self.raw))
        self.assertEqual(len(keys), 2)

    def test_version_13_ray_pipeline_yields_every_module(self):
        # A u32 length, then one NVN2 GLSLC output with more GPU code sections than an ordinary output may hold
        modules = []
        for i in range(17):
            module, _ = record()
            modules.append((module['control'], replace(module['code'], 0, 'I', 0x7918 + i)))
        output = bytearray(0xa8 + 0x98 * len(modules))
        output[:4] = ss.GLSLC_MAGIC
        struct.pack_into('<I', output, 0x30, 0xc9)
        struct.pack_into('<I', output, 0x64, len(modules))
        for i, (ctl, code) in enumerate(modules):
            at = len(output)
            output += ctl + code
            h = 0xa8 + 0x98 * i
            struct.pack_into('<III', output, h, len(ctl) + len(code), at, 0)
            struct.pack_into('<4I', output, h + 0x30, 0, len(ctl), len(code), len(ctl))
        struct.pack_into('<I', output, 0x5c, len(output))
        raw = struct.pack('<I', len(output)) + bytes(output)
        packed = b'\x8c\x06compressed'
        self.path.write_bytes(archive(packed, len(raw), version=13, shader_type=idcl.RAY_TYPE_13))
        self.assertEqual(idcl.shaders(self.path), [])
        self.assertEqual(len(idcl.shaders(self.path, ray=True)), 1)
        self.assertTrue(idcl.needs_oodle(self.path))
        plan, loose = jobs(self.root, self.path)
        self.assertEqual((len(plan), loose), (1, []))
        with mock.patch.object(ss, 'oodle', return_value=raw) as decoder:
            _, keys, pairs, extra = ss.scan_file(plan[0])
        decoder.assert_called_once_with(packed, len(raw))
        self.assertEqual(set(keys), {ss.skey(ctl, code) for ctl, code in modules})
        self.assertEqual((pairs, extra), (set(), {}))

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
