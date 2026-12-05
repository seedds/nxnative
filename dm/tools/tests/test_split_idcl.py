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


def archive(payload, raw_size, *, version=12):
    # The shader references an odd string-pair index, as in the base archive.
    names = (b'image\0', b'texture\0', idcl.SHADER_TYPE, b'program\0')
    name_offsets, strings = [], bytearray()
    for name in names:
        name_offsets.append(len(strings))
        strings.extend(name)
    string_table = struct.pack('<5Q', len(names), *name_offsets) + strings
    name_refs = struct.pack('<5Q', 0, 1, 0, 2, 3)
    directory = 0x78
    string_start = directory + 2 * 0x90
    ids = string_start + len(string_table)
    data = ids + 4 + len(name_refs)
    blob = bytearray(string_start)
    struct.pack_into('<4sI', blob, 0, b'IDCL', version)
    struct.pack_into('<4I', blob, 0x28, 2, 0, 1, 5)
    struct.pack_into('<6Q', blob, 0x48, string_start, ids, directory, ids, ids, data)
    struct.pack_into('<Q', blob, directory + 0x20, 0)
    struct.pack_into('<3Q', blob, directory + 0x38, data, 1, 0x800000)
    struct.pack_into('<Q', blob, directory + 0x90 + 0x20, 3)
    struct.pack_into('<3Q', blob, directory + 0x90 + 0x38, data + 1, len(payload), raw_size)
    return blob + string_table + bytes(4) + name_refs + b'T' + payload


SWITCH, RETAIL = 48, idcl.RETAIL


def archive7(entries):
    """An id Tech 7 archive (DOOM Eternal's placement: counts at +0x20, offsets at +0x40, directory at 0x7c) of
    [(type, name, variation, stored, decoded size)]."""
    strings = sorted({s for e in entries for s in e[:2]})
    index = {s: i for i, s in enumerate(strings)}
    text, offsets = bytearray(), []
    for s in strings:
        offsets.append(len(text))
        text += s + b'\0'
    table = struct.pack(f'<{len(strings) + 1}Q', len(strings), *offsets) + text
    refs = [x for t, n, *_ in entries for x in (index[t], index[n])]
    directory = 0x7c
    names = directory + 0x90 * len(entries)
    deps = names + len(table)
    data = deps + 8 * len(refs)
    blob = bytearray(directory)
    struct.pack_into('<4sI', blob, 0, b'IDCL', 12)
    struct.pack_into('<4I', blob, 0x20, len(entries), 0, 0, len(refs))
    struct.pack_into('<6Q', blob, 0x40, names, deps, directory, deps, deps, data)
    payload = bytearray()
    for i, (_, _, variation, stored, size) in enumerate(entries):
        entry = bytearray(0x90)
        struct.pack_into('<Q', entry, 0x20, 2 * i)
        struct.pack_into('<3Q', entry, 0x38, data + len(payload), len(stored), size)
        entry[0x70] = 2 if len(stored) != size else 0
        struct.pack_into('<H', entry, 0x72, variation)
        blob += entry
        payload += stored
    return bytes(blob + table + struct.pack(f'<{len(refs)}Q', *refs) + payload)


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

    def test_other_version_is_left_to_loose_scan(self):
        self.path.write_bytes(archive(self.raw, len(self.raw), version=13))
        self.assertFalse(idcl.needs_oodle(self.path))
        plan, loose = jobs(self.root, self.path)
        self.assertEqual(plan, [])
        self.assertEqual(loose, [(str(self.path), self.path.name)])

    def test_id_tech_7_newest_retail_copy_becomes_keyed_records(self):
        # DOOM Eternal: the base keeps each program as SWITCH and RETAIL; patch1 and patch2 replace b; c has no RETAIL copy
        prog = idcl.SHADER_TYPE[:-1]
        old = b'old ' + fz.glslc([fz.VS, fz.PS])
        vs2 = (fz.VS[0], fz.VS[1][:-8] + bytes.fromhex('1f00000000000000'))
        new = b'new ' + fz.glslc([vs2, fz.PS])
        dev = b'dev ' + fz.glslc([(fz.VS[0], fz.VS[1][:-8] + bytes.fromhex('2f00000000000000')), fz.PS])
        base = self.root / 'gameresources.resources'
        base.write_bytes(archive7([(prog, b'a', SWITCH, dev, len(dev)), (prog, b'a', RETAIL, self.raw, len(self.raw)),
                                   (prog, b'b', RETAIL, old, len(old)), (prog, b'c', SWITCH, dev, len(dev)),
                                   (b'image', b'a', RETAIL, b'img', 3)]))
        (self.root / 'gameresources_patch1.resources').write_bytes(archive7([(prog, b'b', RETAIL, old, len(old))]))
        packed = b'\x8c\x06compressed'
        (self.root / 'gameresources_patch2.resources').write_bytes(archive7([(prog, b'b', RETAIL, packed, len(new))]))
        self.assertEqual(idcl.archive_shaders(base)[0], 7)
        self.assertTrue(idcl.needs_oodle(self.root / 'gameresources_patch2.resources'))
        self.assertFalse(idcl.needs_oodle(base))
        self.assertEqual(profile_guess.decoder_archives([self.root])['oodle_idcl'], 1)
        files = [(str(p), p.name) for p in sorted(self.root.iterdir())]
        heads = dict(zip((p for p, _ in files), ss.file_heads([p for p, _ in files])))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            plan, loose = ss.plan_jobs(files, heads, [str(self.root)], [])
        self.assertEqual(loose, [])
        self.assertIn('1 renderProgResource name(s) without a RES_VAR_RENDERPROG_SWITCH_RETAIL copy, left out: c', out.getvalue())
        taken = {(Path(path).name, entry[0]) for path, _, (_, entries) in plan for entry in entries}
        self.assertEqual(taken, {('gameresources.resources', 'a'), ('gameresources_patch2.resources', 'b')})
        keys, pairs = {}, set()
        with mock.patch.object(ss, 'oodle', return_value=new) as decoder:
            for job in plan:
                _, found, found_pairs, extra = ss.scan_file(job)
                self.assertEqual(extra, {})
                keys.update(found)
                pairs |= found_pairs
        decoder.assert_called_once_with(packed, len(new))
        want = {ss.skey(*fz.VS), ss.skey(*fz.PS), ss.skey(*vs2)}
        self.assertEqual(set(keys), want)
        self.assertEqual(pairs, {(ss.skey(*fz.VS), ss.skey(*fz.PS)), (ss.skey(*vs2), ss.skey(*fz.PS))})
        # each package record carries its key, as every other source's does
        pkg = self.root.parent / 'pkg'
        with contextlib.redirect_stdout(io.StringIO()):
            ss.write_packages(str(pkg), keys)
        records = [r for f in sorted(pkg.glob('*.bin')) for r in f.read_bytes().split(b'BTCDBTCD')[1:]]
        self.assertEqual({r[:8].hex() for r in records}, want)

    def test_id_tech_6_header_is_not_read_as_id_tech_7(self):
        self.path.write_bytes(archive(self.raw, len(self.raw)))
        generation, members = idcl.archive_shaders(self.path)
        self.assertEqual((generation, [m[4] for m in members]), (6, [None]))

    def test_empty_archive_ends_before_payload_alignment(self):
        empty = bytearray(0x84)
        empty[:8] = idcl.MAGIC
        struct.pack_into('<6Q', empty, 0x48, 0x78, 0x80, 0x78, 0x80, 0x80, 0xc0)
        empty[0x80:] = b'IDCL'
        self.path.write_bytes(empty)
        self.assertEqual(idcl.shaders(self.path), [])
        self.assertEqual(jobs(self.root, self.path), ([], []))
