"""NSP script with a NUP container (scripts/pack_nup.py): the container is read and checked, its versions and DLC packed into what the script's later steps read, its control data saved,
and the script asks for no keys. The NUPs are written here (SPEC v1, https://github.com/a55uka/nup). The run stops at the prerequisite check; no game files, keys or Xcode needed."""
import collections
import contextlib
import errno
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import lz4.block

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/games'))
sys.path.insert(0, str(REPO / 'dm/tools'))
import nacp
import profile_guess
import romfs
import romfs_image
spec = importlib.util.spec_from_file_location('build_ipa_from_nsp', REPO / 'scripts/build_ipa_from_nsp.py')
if spec is None or spec.loader is None: raise ImportError('scripts/build_ipa_from_nsp.py')
nsp = importlib.util.module_from_spec(spec); spec.loader.exec_module(nsp)
pack_nup = nsp.pack_nup
zstd = pack_nup.zstd

TID = 0x040074A01BF12000   # a game with a profile in dm/games, whose registered version is an update
VER = 458752


def npdm(tid):
    d = bytearray(0x100)
    d[:4] = b'META'
    struct.pack_into('<II', d, 0x70, 0x80, 0x20)
    d[0x80:0x84] = b'ACI0'
    struct.pack_into('<Q', d, 0x90, tid)
    return bytes(d)


def tlv(recs):
    return b''.join(struct.pack('<HHI', t, 0, len(v)) + v for t, v in recs)


def write_nup(path, packages, *, update_flags=0, raw_romfs=False, program_exefs=None):
    """packages: [(kind, title ID, version, {'exefs': {name: bytes}, 'romfs': {path: bytes}}, meta bytes)] → a NUP file, every file of 200 bytes or more zstd-compressed"""
    dirs, files, slots, pool = [], [], [], bytearray()
    def walk(name, tree):   # tree: {name: bytes or dict}; dirs pre-order, children contiguous and sorted
        d = len(dirs); dirs.append([name, 0, 0])
        kids = sorted(tree.items(), key=lambda kv: kv[0].encode())
        first = len(slots); slots.extend([None] * len(kids)); dirs[d][1:] = [first, len(kids)]
        for j, (n, v) in enumerate(kids):
            if not isinstance(v, dict): slots[first + j] = ('f', len(files)); files.append((n, v))
        for j, (n, v) in enumerate(kids):
            if isinstance(v, dict): slots[first + j] = ('d', walk(n, v))
        return d
    def nest(flat):
        t = {}
        for p, v in flat.items():
            *ds, f = p.split('/'); c = t
            for x in ds: c = c.setdefault(x, {})
            c[f] = v
        return t
    recs = []
    for kind, tid, ver, tree, meta in packages:
        t = {k: nest(v) if k == 'romfs' and not raw_romfs else v for k, v in tree.items()}
        root = walk('', t)
        sub = {n: s[1] for n, s in zip(sorted(t), slots[dirs[root][1]:dirs[root][1] + dirs[root][2]])}
        if program_exefs is not None and 'program' in sub:
            directory = sub['program']
            for component in (str(program_exefs), 'exefs'):
                _, first, count = dirs[directory]
                directory = next(i for kind, i in slots[first:first + count] if kind == 'd' and dirs[i][0] == component)
            sub['exefs'] = directory
        recs.append([tid, root, sub.get('exefs', 0xFFFFFFFF), sub.get('romfs', 0xFFFFFFFF), ver, kind, meta])
    def name(s):
        b = s.encode(); off = len(pool); pool.extend(b); return off, len(b)
    toc_len = 0x30 + len(recs) * 0x40 + len(dirs) * 0x18 + len(files) * 0x50 + len(slots) * 4
    pool_off = toc_len
    names_d = [name(d[0]) for d in dirs]; names_f = [name(f[0]) for f in files]
    toc_size = (pool_off + len(pool) + 15) // 16 * 16
    pos = 0x80 + toc_size
    metas = []
    for r in recs:
        metas.append((pos, r[6])); pos = (pos + len(r[6]) + 15) // 16 * 16
    blob, blobs = pos, []
    ext, meta_f = [], []
    for n, data in files:
        if isinstance(data, tuple):
            decl_size, sha_bytes, stored, codec = data
        else:
            decl_size, sha_bytes = len(data), hashlib.sha256(data).digest()
            stored, codec = (zstd.compress(data), 1) if len(data) >= 200 else (data, 0)
        meta_f.append((decl_size, sha_bytes))
        if not decl_size and not stored: ext.append((0, 0, 0)); continue
        ext.append((pos, len(stored), codec)); blobs.append((pos, stored)); pos = (pos + len(stored) + 15) // 16 * 16
    toc = bytearray(struct.pack('<4sIQQQQQ', b'TOC\x01', len(recs), len(dirs), len(files), pool_off, len(pool), 0))
    for r, (moff, m) in zip(recs, metas):
        toc += struct.pack('<QIIIIBBHIQI20x', r[0], r[1], r[2], r[3], r[4], r[5], update_flags if r[5] == 1 else 0, 0, 0, moff if m else 0, len(m))
    for (o, ln), d in zip(names_d, dirs): toc += struct.pack('<IIIIQ', o, ln, d[1], d[2], 0)
    for (o, ln), (decl_size, sha_bytes), (eo, es, c) in zip(names_f, meta_f, ext): toc += struct.pack('<IIQQQ32sBBH12x', o, ln, decl_size, eo, es, sha_bytes, c, 0, 0)
    for k, i in slots: toc += struct.pack('<I', i if k == 'd' else len(dirs) + i)
    toc += pool; toc += b'\0' * (toc_size - len(toc))
    body = bytearray(pos)
    body[0x80:0x80 + toc_size] = toc
    for moff, m in metas: body[moff:moff + len(m)] = m
    for o, b in blobs: body[o:o + len(b)] = b
    uuid = hashlib.sha256(b''.join(struct.pack('<QIB', r[0], r[4], r[5]) for r in recs)).digest()[:16]
    body[:0x80] = struct.pack('<4sHHQQ32sQQII16s32s', b'NUP\x01', 0x80, 1, 0x80, toc_size, hashlib.sha256(toc).digest(), blob, pos, len(recs), 0, uuid, b'\0' * 32)
    Path(path).write_bytes(body)


def version(main=b'code', marker='marker', tid=TID):
    return {'exefs': {'main': main, 'main.npdm': npdm(tid), '.listing': b'not a module'}, 'romfs': {f'dir/{marker}': b'data' * 100, 'empty': b''}}


def control_nacp(name, jp, display):   # a console NACP's title entries (0x300 per language, Japanese the third) and display version
    b = bytearray(0x4000)
    b[:len(name)] = name.encode(); b[2 * 0x300:2 * 0x300 + len(jp.encode())] = jp.encode(); b[0x3060:0x3060 + len(display)] = display.encode()
    return bytes(b)


T_NAME = 5   # the packer's name label (SPEC 0x0005), which is not the game's name
META = tlv([(T_NAME, b'TG'), (pack_nup.T_NACP, control_nacp('Test Game', 'テス', '1.2.3')), (pack_nup.T_ICON, b'\xff\xd8 icon')])


@unittest.skipIf(zstd is None, 'no zstd module')
class Base(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(); self.addCleanup(td.cleanup)
        self.dir = Path(td.name).resolve() / 'game'; self.dir.mkdir()
        self.path = self.dir / 'game.nup'
        write_nup(self.path, [(0, TID, 0, version(marker='old'), META), (1, TID, VER, version(main=b'new code', marker='new'), b''),
                              (2, TID + 0x1001, 0, {'romfs': {'dlcfile': b'dlc'}}, b'')])

    def open(self):
        n = pack_nup.Game(self.path); self.addCleanup(n.close); return n


class ChildNames(unittest.TestCase):
    def test_rejects_exefs_names_that_are_not_path_components(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            target = root / 'sentinel'
            target.write_bytes(b'original')
            archive = root / 'game.nup'
            dst = root / 'build' / 'ExeFS'
            for name in (str(target), '../sentinel', 'nested/file', '', '.', '..', 'bad\0name'):
                with self.subTest(name=name):
                    tree = {'exefs': {name: b'overwritten'}}
                    write_nup(archive, [(0, TID, 0, tree, b'')])
                    with self.assertRaisesRegex(pack_nup.Error, 'invalid file name'):
                        pack_nup.Nup(archive)
                    self.assertEqual(target.read_bytes(), b'original')
                    self.assertFalse(dst.exists())
                    self.assertFalse(dst.with_name('ExeFS.partial').exists())

    def test_rejects_romfs_file_and_directory_names_before_extraction(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            target = root / 'sentinel.nro'
            target.write_bytes(b'original')
            archive = root / 'game.nup'
            exefs = {'main': b'code', 'main.npdm': npdm(TID)}
            for name in (str(target), '../sentinel.nro', 'nested/file.nro', '', '.', '..', 'bad\0name.nro'):
                with self.subTest(kind='file', name=name):
                    tree = {'exefs': exefs, 'romfs': {name: b'overwritten'}}
                    write_nup(archive, [(0, TID, 0, tree, b'')], raw_romfs=True)
                    with self.assertRaisesRegex(pack_nup.Error, 'invalid file name'):
                        pack_nup.Nup(archive)
                    with self.assertRaisesRegex(nsp.BuildError, 'invalid file name'):
                        nsp.scan_nup([archive])
                    self.assertEqual(target.read_bytes(), b'original')
            for name in (str(target.parent), '../sentinel', 'nested/dir', '', '.', '..', 'bad\0dir'):
                with self.subTest(kind='folder', name=name):
                    tree = {'exefs': exefs, 'romfs': {name: {'sentinel.nro': b'overwritten'}}}
                    write_nup(archive, [(0, TID, 0, tree, b'')], raw_romfs=True)
                    with self.assertRaisesRegex(pack_nup.Error, 'invalid folder name'):
                        pack_nup.Nup(archive)
                    with self.assertRaisesRegex(nsp.BuildError, 'invalid folder name'):
                        nsp.scan_nup([archive])
                    self.assertEqual(target.read_bytes(), b'original')

    def test_preserves_unnamed_package_root_with_padded_slot_table(self):
        with tempfile.TemporaryDirectory() as td:
            archive = Path(td) / 'padded.nup'
            tree = {'exefs': {'main': b'code', 'main.npdm': npdm(TID)}, 'romfs': {'dir/file': b'ok'}}
            write_nup(archive, [(0, TID, 0, tree, b'')])
            raw = bytearray(archive.read_bytes())
            # Insert 4 zero bytes of padding between the slot table and the string pool so slot table ends with 0 (dir 0, unnamed root).
            toc_off, toc_size = struct.unpack_from('<QQ', raw, 0x08)
            blob, fsize = struct.unpack_from('<QQ', raw, 0x38)
            _, _, _, _, pool_off, pool_size, _ = pack_nup.TOC.unpack_from(raw, toc_off)
            toc = bytearray(raw[toc_off:toc_off + toc_size])
            new_pool_off = pool_off + 4
            new_toc = toc[:pool_off] + b'\0' * 4 + toc[pool_off:pool_off + pool_size]
            new_toc_size = (len(new_toc) + 15) // 16 * 16
            new_toc += b'\0' * (new_toc_size - len(new_toc))
            struct.pack_into('<Q', new_toc, 0x18, new_pool_off)
            delta = new_toc_size - toc_size
            out = bytearray(raw[:toc_off]) + new_toc + raw[toc_off + toc_size:]
            # Adjust metadata and file extent offsets if toc_size grew.
            if delta:
                npkg = struct.unpack_from('<I', out, 0x48)[0]
                tpkg, ndirs, nfiles = struct.unpack_from('<IQQ', new_toc, 4)
                assert tpkg == npkg
                p = pack_nup.TOC.size
                for i in range(npkg):
                    moff, msz = struct.unpack_from('<QI', new_toc, p + i * pack_nup.PKG.size + 28)
                    if msz: struct.pack_into('<Q', new_toc, p + i * pack_nup.PKG.size + 28, moff + delta)
                p += npkg * pack_nup.PKG.size + ndirs * pack_nup.DIR.size
                for i in range(nfiles):
                    sz, eoff = struct.unpack_from('<QQ', new_toc, p + i * pack_nup.FILE.size + 8)
                    if sz or eoff: struct.pack_into('<Q', new_toc, p + i * pack_nup.FILE.size + 16, eoff + delta)
                out[toc_off:toc_off + new_toc_size] = new_toc
                struct.pack_into('<Q', out, 0x10, new_toc_size)
                struct.pack_into('<QQ', out, 0x38, blob + delta, fsize + delta)
            out[0x18:0x38] = hashlib.sha256(bytes(out[toc_off:toc_off + new_toc_size])).digest()
            archive.write_bytes(out)
            with pack_nup.Nup(archive) as n:
                self.assertEqual(n.dirs[n.packages[0].root][0], b'')
                self.assertEqual(n.read(n.child(n.packages[0].exefs, b'main')), b'code')


class Read(Base):
    def test_scan(self):
        n = self.open()
        app, base, vers, dlc = pack_nup.scan(n)
        self.assertEqual((app, base.kind, sorted(vers), sorted(dlc)), (TID, 0, [VER], [TID + 0x1001]))

    def test_damaged_file_refused(self):
        b = bytearray(self.path.read_bytes()); b[0x90] ^= 1; self.path.write_bytes(b)   # a TOC byte
        with self.assertRaisesRegex(pack_nup.Error, 'SHA-256'): pack_nup.Nup(self.path)
        self.path.write_bytes(b[:-16])
        with self.assertRaisesRegex(pack_nup.Error, 'header says'): pack_nup.Nup(self.path)

    def test_folder_cycle_refused(self):   # a TOC whose hash matches but whose folder names an ancestor as a child: the tree walks would recurse for ever
        n = self.open().nups[0]; ndirs, slots, dirs = n.ndirs, list(n.slots), list(n.dirs)
        slots_at = 0x80 + 0x30 + len(n.packages) * 0x40 + ndirs * 0x18 + len(n.files) * 0x50; n.close()
        orig = self.path.read_bytes(); toc_size = struct.unpack_from('<Q', orig, 0x10)[0]
        def folders(d): _, first, count = dirs[d]; return [first + j for j in range(count) if slots[first + j] < ndirs]   # the slots of d's folder children
        j = next(j for j in folders(0) if folders(slots[j])); sub = slots[j]   # the base's romfs/, which has a folder
        for at, to in ((j, 0), (folders(sub)[0], sub)):   # romfs/ made the root itself; then romfs/dir made romfs/ (a cycle of two)
            b = bytearray(orig); struct.pack_into('<I', b, slots_at + 4 * at, to)
            b[0x18:0x38] = hashlib.sha256(bytes(b[0x80:0x80 + toc_size])).digest(); self.path.write_bytes(b)
            with self.assertRaisesRegex(pack_nup.Error, 'contains itself'): pack_nup.Nup(self.path)
        r = subprocess.run([sys.executable, str(REPO / 'scripts/pack_nup.py'), str(self.path)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1); self.assertIn('contains itself', r.stderr); self.assertNotIn('Traceback', r.stderr)

    def test_damaged_content_refused(self):
        n = self.open(); app, base, vers, _ = pack_nup.scan(n)
        i = next(i for i, f in enumerate(n.nups[0].files) if f[5] == 1)
        b = bytearray(self.path.read_bytes()); b[n.nups[0].files[i][3] + n.nups[0].files[i][4] - 1] ^= 0xFF; n.close(); self.path.write_bytes(b)
        n = self.open()
        with self.assertRaises(pack_nup.Error): n.nups[0].read(i)

    def test_read_returns_bytes_for_empty_raw_and_compressed(self):
        n = self.open(); _, base, _, _ = pack_nup.scan(n)
        romfs_kids = {name: i for name, _, i in n.nups[0].children(base.romfs)}
        targets = (
            (romfs_kids[b'empty'], 0, b''),
            (n.nups[0].child(base.exefs, b'main'), 0, b'code'),
            (n.nups[0].child(romfs_kids[b'dir'], b'old'), 1, b'data' * 100),
        )
        for idx, codec, expected in targets:
            self.assertEqual(n.nups[0].files[idx][5], codec)
            got = n.nups[0].read(idx)
            self.assertIs(type(got), bytes)
            self.assertEqual(got, expected)

    def test_bounded_zstd_streaming_and_frame_validation(self):
        class CountingSink:
            def __init__(self): self.writes = []; self.hash = hashlib.sha256(); self.total = 0
            def write(self, b):
                self.writes.append(len(b)); self.hash.update(b); self.total += len(b); return len(b)

        def compress_csum(data):
            return zstd.compress(data, options={zstd.CompressionParameter.checksum_flag: 1})

        one_mib = b'A' * (1 << 20)
        two_mib = b'B' * (1 << 20) + b'C' * (1 << 20)
        multi_mib = (b'0123456789abcdef' * 4096) * 56   # 3.5 MiB highly compressible
        short_raw = b'raw short'
        c_one, c_two, c_multi = compress_csum(one_mib), compress_csum(two_mib), compress_csum(multi_mib)
        tree = {
            'exefs': {'main': b'code', 'main.npdm': npdm(TID)},
            'romfs': {
                'empty': b'',
                'raw': short_raw,
                'one': (len(one_mib), hashlib.sha256(one_mib).digest(), c_one, 1),
                'two': (len(two_mib), hashlib.sha256(two_mib).digest(), c_two, 1),
                'multi': (len(multi_mib), hashlib.sha256(multi_mib).digest(), c_multi, 1),
            },
        }
        write_nup(self.path, [(0, TID, 0, tree, b'')])
        with pack_nup.Game(self.path) as n:
            app, base, _, _ = pack_nup.scan(n)
            by_name = {f[0]: idx for idx, f in enumerate(n.nups[0].files)}
            # Exact 1 MiB, 2 MiB, multi-block compressible, raw, and empty all verify and respect the 1 MiB write cap.
            for fname, expected in ((b'empty', b''), (b'raw', short_raw), (b'one', one_mib), (b'two', two_mib), (b'multi', multi_mib)):
                sink = CountingSink()
                got = n.nups[0].copy(by_name[fname], sink)
                self.assertEqual((got, sink.total, sink.hash.digest()), (len(expected), len(expected), hashlib.sha256(expected).digest()))
                if sink.writes: self.assertLessEqual(max(sink.writes), 1 << 20)
            # Checksum split into the next input chunk on exact 1 MiB and 2 MiB boundaries.
            for fname, expected, comp in ((b'one', one_mib, c_one), (b'two', two_mib, c_two)):
                sink = CountingSink()
                with mock.patch.object(pack_nup.Nup, 'READ_CHUNK', len(comp) - 4):
                    got = n.nups[0].copy(by_name[fname], sink)
                self.assertEqual((got, sink.total, sink.hash.digest()), (len(expected), len(expected), hashlib.sha256(expected).digest()))
                self.assertLessEqual(max(sink.writes), 1 << 20)
            # Real verify and pack_version entry points succeed cleanly.
            self.assertEqual(pack_nup.verify(n.nups[0], say=lambda s: None), 0)
            out = self.dir / 'bounded_out'
            pack_nup.pack_version(n, base, base, app, out, say=lambda s: None)
            self.assertEqual((romfs.Path(out / 'RomFS.img') / 'multi').read_bytes(), multi_mib)

        # Invalid streams: rejected block must never reach the sink; verify counts damaged members; pack cleans up .part.
        over_payload = b'Z' * ((1 << 20) + 17)
        c_over = compress_csum(over_payload)
        second_frame = c_one + compress_csum(b'extra')
        stray_bytes = c_one + b'junk'
        bad_cases = [
            ('truncated', (len(one_mib), hashlib.sha256(one_mib).digest(), c_one[:-5], 1), None),
            ('overlength_small_decl', (100, hashlib.sha256(over_payload[:100]).digest(), c_over, 1), None),
            ('overlength_at_1mib', (len(one_mib), hashlib.sha256(one_mib).digest(), c_over, 1), None),
            ('wrong_digest', (len(one_mib), b'\x00' * 32, c_one, 1), None),
            ('stray_same_chunk', (len(one_mib), hashlib.sha256(one_mib).digest(), stray_bytes, 1), None),
            ('stray_next_chunk', (len(one_mib), hashlib.sha256(one_mib).digest(), stray_bytes, 1), len(c_one)),
            ('second_frame_same_chunk', (len(one_mib), hashlib.sha256(one_mib).digest(), second_frame, 1), None),
            ('second_frame_next_chunk', (len(one_mib), hashlib.sha256(one_mib).digest(), second_frame, 1), len(c_one)),
        ]
        for label, entry, read_chunk in bad_cases:
            with self.subTest(case=label):
                bad_nup = self.dir / f'bad_{label}.nup'
                write_nup(bad_nup, [(0, TID, 0, {'exefs': {'main': b'code', 'main.npdm': npdm(TID)}, 'romfs': {'bad': entry}}, b'')])
                with pack_nup.Game(bad_nup) as n:
                    app, base, _, _ = pack_nup.scan(n)
                    idx = next(i for i, f in enumerate(n.nups[0].files) if f[0] == b'bad')
                    sink = CountingSink()
                    ctx = mock.patch.object(pack_nup.Nup, 'READ_CHUNK', read_chunk) if read_chunk else contextlib.nullcontext()
                    with ctx:
                        with self.assertRaises(pack_nup.Error): n.nups[0].copy(idx, sink)
                        self.assertLessEqual(sink.total, entry[0])   # rejected oversized block never reaches the sink
                        self.assertEqual(pack_nup.verify(n.nups[0], say=lambda s: None), 1)
                        fail_out = self.dir / f'out_{label}'
                        with self.assertRaises(pack_nup.Error): pack_nup.pack_version(n, base, base, app, fail_out, say=lambda s: None)
                        self.assertFalse((fail_out / 'RomFS.img').exists())
                        self.assertFalse((fail_out / 'RomFS.img.part').exists())

    def test_no_base_refused(self):
        write_nup(self.path, [(1, TID, VER, version(), b'')])
        with self.assertRaisesRegex(pack_nup.Error, 'no base game'): pack_nup.scan(self.open())

    def test_addon_alone_is_not_a_standalone_program(self):
        write_nup(self.path, [(2, TID + 0x1001, 0, {'romfs': {'dlc': b'dlc'}}, b'')])
        with self.assertRaisesRegex(pack_nup.Error, 'no base game'): pack_nup.scan(self.open())

    def test_standalone_updates_keep_identity_and_version_checks(self):
        for packages, error in (([(1, TID, 0, version(), b'')], 'update of version 0'),
                                ([(1, TID, VER, version(), b'')] * 2, 'two updates of version'),
                                ([(1, TID, VER, version(), b''), (1, TID + 0x2000, VER + 1, version(tid=TID + 0x2000), b'')], 'different applications')):
            with self.subTest(error=error):
                write_nup(self.path, packages, update_flags=pack_nup.STANDALONE)
                with pack_nup.Game(self.path) as n, self.assertRaisesRegex(pack_nup.Error, error): pack_nup.scan(n)

    def test_folder_or_file(self):
        self.assertEqual(nsp.nup_files(self.dir), [self.path])
        self.assertEqual(nsp.nup_files(self.path), [self.path])
        (self.dir / 'game.nsp').write_bytes(b'x')
        self.assertEqual(nsp.nup_files(self.dir), [])   # the packages win, as over a dump's layout


class Head(Base):
    def test_first_bytes_of_stored_and_compressed_files(self):   # the survey's manifest: a file of 200 bytes or more is zstd-compressed here, a shorter one stored
        n = self.open(); base = next(k for k in n.packages if k.kind == pack_nup.BASE)
        romfs = {name: i for name, _, i in n.nups[0].children(base.romfs)}
        big = n.nups[0].child(romfs[b'dir'], b'old')   # dir/old: 400 bytes
        self.assertEqual(n.nups[0].files[big][5], 1)
        self.assertEqual(n.nups[0].head(big), (b'data' * 100)[:32])
        self.assertEqual(n.nups[0].head(big, 1000), b'data' * 100)   # never more than the file
        self.assertEqual(n.nups[0].head(romfs[b'empty']), b'')
        write_nup(self.path, [(0, TID, 0, {'exefs': version()['exefs'], 'romfs': {'short': b'abc'}}, b'')])
        n = self.open(); k = n.packages[0]
        self.assertEqual(n.nups[0].head(n.nups[0].child(k.romfs, b'short')), b'abc')


class Lz4b(Base):
    def setUp(self):
        super().setUp()
        self.first = b'A' * 4096
        self.second = b'raw tail'
        compressed = lz4.block.compress(self.first, store_size=False)
        self.raw = self.first + self.second
        self.payload = (
            struct.pack('<4sIII3Q', b'LZ4B', 12, 2, 0, 40, 40 + len(compressed), 40 + len(compressed) + len(self.second))
            + compressed + self.second
        )

    def archive(self, payload, digest):
        control = npdm(TID)
        exefs = {'main': b'code', 'main.npdm': (len(control), hashlib.sha256(control).digest(), control, 0)}
        tree = {'exefs': exefs, 'romfs': {'lz4b.bin': (len(self.raw), digest, payload, 2)}}
        write_nup(self.path, [(0, TID, 0, tree, b'')])
        return pack_nup.Game(self.path)

    def test_prefix_verify_and_extract_mixed_blocks(self):
        with self.archive(self.payload, hashlib.sha256(self.raw).digest()) as n:
            app, base, _, _ = pack_nup.scan(n)
            idx = base.nup.child(base.romfs, b'lz4b.bin')
            self.assertEqual(base.nup.head(idx), self.first[:32])
            self.assertEqual(base.nup.head(idx, len(self.first) + 3), self.first + self.second[:3])
            self.assertEqual(base.nup.head(idx, len(self.raw) + 1), self.raw)
            with mock.patch.object(pack_nup, 'zstd', None):
                self.assertEqual(pack_nup.verify(base.nup, say=lambda _: None), 0)
            out = self.dir / 'packed'
            pack_nup.pack_version(n, base, base, app, out, say=lambda _: None)
            self.assertEqual((romfs.Path(out / 'RomFS.img') / 'lz4b.bin').read_bytes(), self.raw)

    def test_refuses_invalid_lz4b_members(self):
        digest = hashlib.sha256(self.raw).digest()
        invalid = [
            (self.payload[:12], digest, 'truncated LZ4B header'),
            (self.payload[:32], digest, 'truncated LZ4B offset table'),
            (self.payload[:-1], digest, 'invalid LZ4B extent bounds'),
            (self.payload, b'\0' * 32, 'SHA-256'),
        ]
        for fmt, offset, value, error in (
            ('<I', 4, 17, 'invalid LZ4B header'),
            ('<I', 8, 1, 'invalid LZ4B block count'),
            ('<Q', 24, 40, 'invalid LZ4B block 0 bounds'),
            ('<Q', 24, 41, 'LZ4 block'),
        ):
            payload = bytearray(self.payload)
            struct.pack_into(fmt, payload, offset, value)
            invalid.append((payload, digest, error))
        for payload, sha, error in invalid:
            with self.subTest(error=error), self.archive(payload, sha) as n:
                idx = n.nups[0].child(n.packages[0].romfs, b'lz4b.bin')
                with self.assertRaisesRegex(pack_nup.Error, error):
                    n.nups[0].read(idx)


def trailing_toc(path):
    """A NUP from write_nup rewritten with its TOC after the data, as The Witcher 3's LZ4B NUP has it: the data stays where it was, the TOC moves to the end
    (16-aligned), and 0x38 / 0x40 hold the file's length and the sum of its files' sizes instead of blob_offset and file_size. Returns the TOC's new offset."""
    b = bytearray(Path(path).read_bytes())
    toc_off, toc_size = struct.unpack_from('<QQ', b, 0x08)
    toc = bytes(b[toc_off:toc_off + toc_size])
    b[toc_off:toc_off + toc_size] = bytes(toc_size)
    new_off = (len(b) + 15) // 16 * 16
    b += bytes(new_off - len(b)) + toc
    _, npkg, ndirs, nfiles, _, _, _ = pack_nup.TOC.unpack_from(toc)
    files_at = pack_nup.TOC.size + npkg * pack_nup.PKG.size + ndirs * pack_nup.DIR.size
    sizes = sum(struct.unpack_from('<Q', toc, files_at + i * pack_nup.FILE.size + 8)[0] for i in range(nfiles))
    struct.pack_into('<Q', b, 0x08, new_off)
    struct.pack_into('<QQ', b, 0x38, len(b), sizes)
    Path(path).write_bytes(b)
    return new_off


class TrailingToc(Base):   # a TOC written after the data: SPEC v1 puts it at the header's end, the producer of The Witcher 3 (Switch 2) NUP put it last
    def test_reads_as_the_spec_layout(self):
        n = self.open(); want = ([(f[0], f[1], f[2]) for f in n.nups[0].files], [n.nups[0].read(i) for i, f in enumerate(n.nups[0].files)]); n.close()
        trailing_toc(self.path)
        n = self.open()
        self.assertEqual(([(f[0], f[1], f[2]) for f in n.nups[0].files], [n.nups[0].read(i) for i, f in enumerate(n.nups[0].files)]), want)
        app, base, vers, dlc = pack_nup.scan(n)
        self.assertEqual((app, base.kind, sorted(vers), sorted(dlc)), (TID, 0, [VER], [TID + 0x1001]))
        self.assertEqual(pack_nup.verify(n.nups[0], say=lambda _: None), 0)

    def test_cut_or_extended_copy_refused(self):
        trailing_toc(self.path); b = self.path.read_bytes()
        for damaged in (b[:-1], b + b'\0' * 16):
            self.path.write_bytes(damaged)
            with self.subTest(size=len(damaged)), self.assertRaisesRegex(pack_nup.Error, 'table of contents ends at'): pack_nup.Nup(self.path)

    def test_extent_into_the_toc_refused(self):
        toc_off = trailing_toc(self.path)
        n = self.open().nups[0]; i = next(i for i, f in enumerate(n.files) if f[1])
        at = toc_off + pack_nup.TOC.size + len(n.packages) * pack_nup.PKG.size + n.ndirs * pack_nup.DIR.size + i * pack_nup.FILE.size; n.close()
        b = bytearray(self.path.read_bytes())
        toc_size = struct.unpack_from('<Q', b, 0x10)[0]
        struct.pack_into('<Q', b, at + 0x10, toc_off)   # the extent now starts at the TOC
        b[0x18:0x38] = hashlib.sha256(bytes(b[toc_off:toc_off + toc_size])).digest(); self.path.write_bytes(b)
        with self.assertRaisesRegex(pack_nup.Error, 'out of bounds'): pack_nup.Nup(self.path)

    def test_toc_inside_the_header_refused(self):
        b = bytearray(self.path.read_bytes()); struct.pack_into('<Q', b, 0x08, 0x40); self.path.write_bytes(b)
        with self.assertRaisesRegex(pack_nup.Error, 'unsupported NUP header'): pack_nup.Nup(self.path)


NEW = 0x0400000000123000   # a title no profile has


class Survey(Base):
    def test_files_as_the_manifest_pass_leaves_them(self):   # ExeFS, romfs_manifest.tsv (path, size, first 32 bytes), the NROs whole, the update's control data, else the base game's
        nro = b'\0' * 16 + b'NRO0' + b'x' * 300
        write_nup(self.path, [(0, NEW, 0, version(tid=NEW), META),
                              (1, NEW, VER, {'exefs': version(main=b'new', tid=NEW)['exefs'], 'romfs': {'a/big': b'z' * 500, 'nro/m.nro': nro, 'empty': b''}}, b'')])
        n = self.open(); app, base, vers, _ = pack_nup.scan(n)
        out = self.dir / 'survey'
        self.assertEqual(nsp.survey_nup(n, vers[VER], base, out), 3)
        self.assertEqual((out / 'ExeFS/main').read_bytes(), b'new')
        self.assertFalse((out / 'ExeFS/.listing').exists())
        rows = (out / 'romfs_manifest.tsv').read_text().splitlines()
        self.assertEqual(rows[0], nsp.MANIFEST_HEAD.rstrip('\n'))
        self.assertEqual(sorted(rows[1:]), sorted([f'/a/big\t500\t{(b"z" * 32).hex()}', '/empty\t0\t', f'/nro/m.nro\t{len(nro)}\t{nro[:32].hex()}']))
        self.assertEqual((out / 'romfs_nro/nro/m.nro').read_bytes(), nro)
        self.assertEqual(nacp.name(out / 'control.nacp'), 'Test Game')   # the update has none: the base game's

    def test_a_nup_without_a_profile_is_surveyed(self):   # it used to stop: the survey that makes a provisional profile read NSPs only
        write_nup(self.path, [(1, NEW, VER, version(tid=NEW), META)], update_flags=pack_nup.STANDALONE)
        seen = {}
        def survey(nsp_dir, app, fam, keys, repo, py, env):
            seen.update(app=app, nup=fam['nup'], base=fam['base']); raise Stop()
        with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'WORK_DIR', ''), mock.patch.object(nsp, 'PROD_KEYS', ''), \
             mock.patch.object(nsp, 'survey', side_effect=survey), mock.patch.object(nsp, 'check_capstone'), \
             mock.patch.object(nsp, 'say'), mock.patch.object(nsp, 'find_nx_extract', side_effect=AssertionError('built nx_extract')), \
             mock.patch.object(nsp, 'ask', side_effect=AssertionError('asked for something')), mock.patch.object(nsp, 'package_reader', side_effect=AssertionError('read a package')):
            with self.assertRaises(Stop): nsp.main(nsp.parse_args([str(self.path), '--survey-only']))
        self.assertEqual(seen['app'], NEW)
        self.assertIsNone(seen['base'])

    def test_same_build_reads_main_from_the_container(self):   # a known build under another title ID: the newest update's main, then the base game's, read from the packages
        def nso(bid): return b'NSO0' + bytes(0x3c) + bytes.fromhex(bid) + bytes(0x50)
        write_nup(self.path, [(0, NEW, 0, version(main=nso('ab' * 16), tid=NEW), META), (1, NEW, VER, version(main=nso('cd' * 16), tid=NEW), b'')])
        app, fam = nsp.scan_nup([self.path]); self.addCleanup(fam['nup'].close)
        seen, prof = [], mock.Mock(id='P', builds=lambda: {'v0': {'main': 'ab' * 16}})
        games = mock.Mock(by_build=lambda bid, skip=(): seen.append(bid) or (prof if bid == 'ab' * 16 else None))
        with mock.patch.dict(sys.modules, {'game': games}), mock.patch.object(nsp, 'PROG', mock.Mock()), \
             mock.patch.object(nsp, 'find_nx_extract', side_effect=AssertionError('built nx_extract')):
            self.assertEqual(nsp.same_build(self.dir, app, fam, None, REPO, {}), (prof, 'v0', 'ab' * 16))
        self.assertEqual(seen, ['cd' * 16, 'ab' * 16])

    @staticmethod
    def fake_facts(app, bid='00' * 16):
        return {
            'mods': {'main': {'kind': 'main', 'bid': bid, 'sizes': (0, 0, 0), 'bss': 0, 'imports': {'nvnBootstrapLoader'}, 'exports': set()}},
            'romfs': {'n': 1, 'bytes': 4, 'tops': collections.Counter(), 'topb': collections.Counter(), 'dirs': collections.Counter(),
                      'mags': collections.Counter(), 'magb': collections.Counter(), 'exts': collections.Counter(),
                      'extb': collections.Counter(), 'extc': collections.Counter(), 'biggest': (4, 'dir/marker')},
            'program': app, 'sdk': '16_2_0', 'sysres': 0, 'sdkver': {'16_2_0'}, 'comps': set(), 'unity': set(), 'markers': {}, 'glsl_src': 0, 'glslc': 0,
        }

    def test_survey_selects_requested_version_and_marks_report(self):
        write_nup(self.path, [
            (0, NEW, 0, version(main=b'c0', marker='base.bin', tid=NEW), tlv([(pack_nup.T_DISPLAY, b'1.0.0')])),
            (1, NEW, VER, version(main=b'c1', marker='u1.bin', tid=NEW), tlv([(pack_nup.T_DISPLAY, b'1.1.0')])),
            (1, NEW, 2 * VER, version(main=b'c2', marker='u2.bin', tid=NEW), tlv([(pack_nup.T_DISPLAY, b'1.2.0')])),
        ])
        app, fam = nsp.scan_nup([self.path]); self.addCleanup(fam['nup'].close)
        def fake_run(cmd, log, **kw): log.parent.mkdir(parents=True, exist_ok=True); log.write_text('ok\n')
        fake_pg = mock.Mock(facts_of=mock.Mock(return_value=self.fake_facts(app)), guess=mock.Mock(return_value={'modules': ('main', '')}),
                            MAGICS=profile_guess.MAGICS, GL_FILES=profile_guess.GL_FILES, UNITY_READ=profile_guess.UNITY_READ,
                            romfs_files=profile_guess.romfs_files, shader_sources=profile_guess.shader_sources,
                            romfs_nro_imports=profile_guess.romfs_nro_imports, load_order=profile_guess.load_order)
        with mock.patch.object(nsp, 'pg', fake_pg, create=True), mock.patch.object(nsp, 'nacp', nacp, create=True), \
             mock.patch.object(nsp, 'check_aarch64'), mock.patch.object(nsp, 'say'), mock.patch.object(nsp, 'PROG', mock.Mock()), \
             mock.patch.object(nsp, 'run', side_effect=fake_run):
            facts = nsp.survey(self.dir, app, fam, None, REPO, Path(sys.executable), {}, requested=f'v{VER}')
            self.assertEqual((facts['version'], facts['display']), (f'v{VER}', '1.1.0'))
            self.assertEqual((self.dir / f'{app:016X}_survey/extract/ExeFS/main').read_bytes(), b'c1')
            manifest = (self.dir / f'{app:016X}_survey/extract/romfs_manifest.tsv').read_text()
            self.assertIn('/dir/u1.bin\t', manifest)
            self.assertNotIn('/dir/u2.bin\t', manifest)
            report = (self.dir / f'{app:016X}_survey/survey.md').read_text()
            self.assertIn(f'(v{VER}, 0.00 GB) (used for this survey)', report)
            self.assertNotIn(f'(v{2 * VER}, 0.00 GB) (used for this survey)', report)
            self.assertNotIn('game.nup (base)` (0.00 GB) (used for this survey)', report)

            facts_base = nsp.survey(self.dir, app, fam, None, REPO, Path(sys.executable), {}, requested='v0')
            self.assertEqual((facts_base['version'], facts_base['display']), ('v0', '1.0.0'))
            self.assertEqual((self.dir / f'{app:016X}_survey/extract/ExeFS/main').read_bytes(), b'c0')
            report_base = (self.dir / f'{app:016X}_survey/survey.md').read_text()
            self.assertIn('game.nup (base)` (0.00 GB) (used for this survey)', report_base)
            self.assertNotIn(f'(v{VER}, 0.00 GB) (used for this survey)', report_base)

            with self.assertRaisesRegex(nsp.BuildError, 'not in the input folder'):
                nsp.survey(self.dir, app, fam, None, REPO, Path(sys.executable), {}, requested='v999999')

    def test_first_provisional_build_with_older_package_passes_version_check(self):
        write_nup(self.path, [
            (0, NEW, 0, version(main=b'c0', marker='base.bin', tid=NEW), tlv([(pack_nup.T_DISPLAY, b'1.0.0')])),
            (1, NEW, VER, version(main=b'c1', marker='u1.bin', tid=NEW), tlv([(pack_nup.T_DISPLAY, b'1.1.0')])),
            (1, NEW, 2 * VER, version(main=b'c2', marker='u2.bin', tid=NEW), tlv([(pack_nup.T_DISPLAY, b'1.2.0')])),
        ])
        work = self.dir / 'work'
        picked = []
        def fake_run(cmd, log, **kw): log.parent.mkdir(parents=True, exist_ok=True); log.write_text('ok\n')
        def stop_at_pick(fam, have, versions): picked.append(list(versions)); raise Stop()
        with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(nsp, 'find_repo', return_value=REPO), \
             mock.patch.object(nsp, 'WORK_DIR', ''), mock.patch.object(nsp, 'PROD_KEYS', ''), mock.patch.object(nsp, 'PACKAGE', ''), \
             mock.patch.object(nsp, 'same_build', return_value=None), mock.patch.object(nsp, 'check_capstone'), \
             mock.patch.object(nsp, 'check_aarch64'), mock.patch.object(nsp, 'check_prereqs'), mock.patch.object(nsp, 'say'), \
             mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'run', side_effect=fake_run), \
             mock.patch.object(nsp, 'pick_nsps', side_effect=stop_at_pick), \
             mock.patch.object(profile_guess, 'facts_of', return_value=self.fake_facts(NEW, 'ab' * 16)), \
             mock.patch.object(profile_guess, 'guess', return_value={'modules': ('main', '')}):
            with self.assertRaises(Stop):
                nsp.main(nsp.parse_args([str(self.path), '-p', f'v{VER}', '--work-dir', str(work)]))
            self.assertEqual(picked, [[f'v{VER}']])
            tsv = (work / f'profile/{NEW:016X}/game.tsv').read_text()
            self.assertIn(f'build\tv{VER}\t1.1.0\tmain={"ab" * 16}', tsv)
            self.assertIn(f'package\tv{VER}', tsv)
            with self.assertRaisesRegex(nsp.BuildError, rf'cached provisional profile describes v{VER}, but inputs select v{2 * VER}'):
                nsp.main(nsp.parse_args([str(self.path), '--work-dir', str(work)]))

    def test_romfs_only_base_skipped_by_same_build_and_rejected_by_survey(self):
        def nso(bid): return b'NSO0' + bytes(0x3c) + bytes.fromhex(bid) + bytes(0x50)
        write_nup(self.path, [
            (0, NEW, 0, {'romfs': {'shared': b'data'}}, META),
            (1, NEW, VER, version(main=nso('cd' * 16), tid=NEW), b''),
        ])
        app, fam = nsp.scan_nup([self.path]); self.addCleanup(fam['nup'].close)
        seen = []
        games = mock.Mock(by_build=lambda bid, skip=(): seen.append(bid) and None)
        with mock.patch.dict(sys.modules, {'game': games}), mock.patch.object(nsp, 'PROG', mock.Mock()):
            self.assertIsNone(nsp.same_build(self.dir, app, fam, None, REPO, {}))
        self.assertEqual(seen, ['cd' * 16])
        out = self.dir / 'romfs_only_survey'
        with self.assertRaisesRegex(nsp.BuildError, 'no exefs/main and exefs/main.npdm'):
            nsp.survey_nup(fam['nup'], fam['base'], fam['base'], out)
        self.assertFalse(out.exists())
        with mock.patch.object(nsp, 'say'), mock.patch.object(nsp, 'PROG', mock.Mock()):
            with self.assertRaisesRegex(nsp.BuildError, 'no exefs/main and exefs/main.npdm'):
                nsp.survey(self.dir, app, fam, None, REPO, Path(sys.executable), {}, requested='v0')


class SplitContainers(Base):
    """A game whose base, updates and DLC are NUPs of their own, and updates that hold only what changed since the version below them"""
    BASE = {'dir/kept': b'kept', 'dir/changed': b'v0', 'dir/gone': b'gone', 'old/gone': b'gone', 'other': b'o' * 300}

    def nup(self, name, *packages, flags=pack_nup.STANDALONE):
        write_nup(self.dir / name, packages, update_flags=flags); return self.dir / name

    def tree(self, main, romfs, **notes):
        return {'exefs': {'main': main, 'main.npdm': npdm(TID)}, **({'romfs': romfs} if romfs is not None else {}), **{f'{k}-FILES.txt': v for k, v in notes.items()}}

    def packed(self, paths, ver):   # {guest path: bytes} of the version's image, and its main
        out = self.dir / f'out{ver}'; shutil.rmtree(out, ignore_errors=True)
        with pack_nup.Game(*paths) as n:
            app, base, vers, _ = pack_nup.scan(n)
            pack_nup.pack_version(n, vers[ver] if ver else base, base, app, out, say=lambda s: None)
        data = (out / 'RomFS.img').read_bytes()
        return {p: data[off:off + size] for p, (isdir, off, size) in romfs_image.read_index(out / 'RomFS.img').items() if not isdir}, (out / 'ExeFS/main').read_bytes()

    def test_split_game_packs_as_the_merged_one(self):
        merged = [(0, TID, 0, version(marker='old'), META), (1, TID, VER, version(main=b'new code', marker='new'), b''), (2, TID + 0x1001, 0, {'romfs': {'dlcfile': b'dlc'}}, b'')]
        parts = [self.nup(f'{name}.nup', k) for name, k in zip('zab', merged)]   # the base's name sorts last
        self.path.unlink()
        self.assertEqual(sorted(nsp.nup_files(self.dir)), sorted(parts))
        app, fam = nsp.scan_nup(nsp.nup_files(self.dir)); n = fam['nup']; self.addCleanup(n.close)
        self.assertEqual((app, fam['base'].nup.path, [v for v, _ in fam['updates']], [t for t, _, _ in fam['dlc']]), (TID, parts[0], [VER], [TID + 0x1001]))
        self.nup('merged.nup', *merged)
        for ver in (0, VER): self.assertEqual(self.packed(parts, ver), self.packed([self.dir / 'merged.nup'], ver))
        pack_nup.pack_version(n, fam['updates'][0][1], fam['base'], app, self.dir / 'v', say=lambda s: None)
        self.assertEqual((self.dir / 'v/icon.jpg').read_bytes(), b'\xff\xd8 icon')   # from the base game's container
        pack_nup.pack_dlc(n, app, {t: k for t, _, k in fam['dlc']}, self.dir / 'aoc', say=lambda s: None)
        self.assertIn('dlcfile', ' '.join(romfs_image.read_index(self.dir / 'aoc/1.img')))

    def test_folder_of_two_games_or_versions_twice_is_refused(self):
        base = self.nup('base.nup', (0, TID, 0, version(), META))
        other = self.nup('other.nup', (0, TID + 0x100000, 0, version(tid=TID + 0x100000), b''))
        one, two = (self.nup(f'{i}.nup', (1, TID, VER, version(), b'')) for i in (1, 2))
        opened = []
        real_game = pack_nup.Game
        def track(*paths):
            g = real_game(*paths); opened.append(g); return g
        with mock.patch.object(pack_nup, 'Game', side_effect=track):
            for paths, error in (([base, other], 'different applications.*one game per folder'), ([base, one, two], 'two updates of version'), ([base, base], '2 base packages')):
                with self.subTest(error=error), self.assertRaisesRegex(nsp.BuildError, error): nsp.scan_nup(paths)
            with self.assertRaisesRegex(nsp.BuildError, 'no game'): nsp.scan_nup([base], want=TID + 0x100000)
        self.assertTrue(all(n.mm.closed for g in opened for n in g.nups))

    def test_update_of_changed_files_is_laid_over_the_version_below(self):
        base = (0, TID, 0, self.tree(b'c0', self.BASE), META)
        first = (1, TID, VER, self.tree(b'c1', {'dir/changed': b'v1', 'new/file': b'n1'}, CHANGED=b'dir/changed\r\nnew/file\r\n', REMOVED=b'dir/gone\r\nold\\gone\r\nnot/there\r\n'), b'')
        second = (1, TID, 2 * VER, self.tree(b'c2', {'dir/changed': b'v2', 'dir/gone': b'back'}, CHANGED=b'dir/changed\n', REMOVED=b'new/file\n'), b'')
        code = (1, TID, 3 * VER, self.tree(b'c3', None, CHANGED=b'', REMOVED=b''), b'')   # no RomFS file changed
        want = {VER: {'dir/kept': b'kept', 'dir/changed': b'v1', 'new/file': b'n1', 'other': b'o' * 300},
                2 * VER: {'dir/kept': b'kept', 'dir/changed': b'v2', 'dir/gone': b'back', 'other': b'o' * 300}}
        want[3 * VER] = want[2 * VER]
        merged, split = [self.nup('all.nup', base, first, second, code)], [self.nup(f'{i}.nup', k) for i, k in enumerate((base, first, second, code))]
        for paths in (merged, split):
            for ver, files in want.items():
                with self.subTest(paths=len(paths), ver=ver):
                    got, main = self.packed(paths, ver)
                    self.assertEqual(({p.lstrip('/'): b for p, b in got.items()}, main), (files, b'c%d' % (ver // VER)))
                    folders = {p.strip('/') for p, (isdir, _, _) in romfs_image.read_index(self.dir / f'out{ver}/RomFS.img').items() if isdir}
                    self.assertEqual(folders - {''}, {p.rpartition('/')[0] for p in files} - {''})   # none that the removed files left empty
                    app, fam = nsp.scan_nup(paths); self.addCleanup(fam['nup'].close)
                    k, out = dict(fam['updates'])[ver], self.dir / f'survey{len(paths)}_{ver}'
                    self.assertEqual(nsp.survey_nup(fam['nup'], k, fam['base'], out), len(files))
                    self.assertEqual({r.split('\t')[0].lstrip('/') for r in (out / 'romfs_manifest.tsv').read_text().splitlines()[1:]}, set(files))
                    self.assertEqual(pack_nup.romfs_bytes(fam['nup'], k, fam['base']), sum(map(len, files.values())))

    def test_changed_files_marked_as_a_base_game_are_an_update(self):   # as nupmngr diff writes them
        base = self.nup('base.nup', (0, TID, 0, self.tree(b'c0', self.BASE), META))
        diff = self.nup('diff.nup', (0, TID, VER, self.tree(b'c1', {'dir/changed': b'v1'}, CHANGED=b'dir/changed\r\n', REMOVED=b''), b''))
        got, main = self.packed([diff, base], VER)
        self.assertEqual(({p.lstrip('/'): b for p, b in got.items()}, main), ({**self.BASE, 'dir/changed': b'v1'}, b'c1'))
        with pack_nup.Game(diff) as n, self.assertRaisesRegex(pack_nup.Error, 'no base game: add the NUP'): pack_nup.scan(n)

    def test_changed_files_without_the_version_below_are_refused(self):
        update = self.nup('update.nup', (1, TID, VER, self.tree(b'c1', {'dir/changed': b'v1'}, REMOVED=b''), b''))
        with self.assertRaisesRegex(pack_nup.Error, 'no base game: add the NUP'): self.packed([update], VER)
        with_empty_base = self.nup('empty_base.nup', (0, 0, 0, {}, META), (1, TID, VER, self.tree(b'c1', {'dir/changed': b'v1'}, REMOVED=b''), b''))
        with self.assertRaisesRegex(pack_nup.Error, 'only what changed since the version below it: add the NUP'): self.packed([with_empty_base], VER)

    def test_changed_files_over_standalone_update(self):
        standalone = self.nup('standalone.nup', (1, TID, VER, self.tree(b'c1', self.BASE), META))
        diff = self.nup('diff.nup', (0, TID, 2 * VER, self.tree(b'c2', {'dir/changed': b'v2'}, CHANGED=b'dir/changed\r\n', REMOVED=b'\xef\xbb\xbfdir/gone\r\n./old/gone\r\n'), b''), flags=0)
        got, main = self.packed([diff, standalone], 2 * VER)
        want = {k: v for k, v in self.BASE.items() if k not in ('dir/gone', 'old/gone')} | {'dir/changed': b'v2'}
        self.assertEqual(({p.lstrip('/'): b for p, b in got.items()}, main), (want, b'c2'))

    def test_complete_update_without_lists_replaces_base_even_when_smaller(self):
        base = self.nup('base.nup', (0, TID, 0, self.tree(b'c0', self.BASE), META))
        smaller = self.nup('update.nup', (1, TID, VER, self.tree(b'c1', {'consolidated.pak': b'all'}), b''))
        got, _ = self.packed([base, smaller], VER)
        self.assertEqual({p.lstrip('/'): b for p, b in got.items()}, {'consolidated.pak': b'all'})

    def test_non_base_package_with_change_list_stays_its_own_kind(self):
        base = self.nup('base.nup', (0, TID, 0, self.tree(b'c0', self.BASE), META))
        addon = self.nup('dlc.nup', (2, TID + 0x1001, VER, {'romfs': {'dlcfile': b'dlc'}, 'CHANGED-FILES.txt': b'dlcfile\n'}, b''))
        with pack_nup.Game(base, addon) as n:
            _, _, vers, dlc = pack_nup.scan(n)
            self.assertEqual((sorted(vers), sorted(dlc)), ([], [TID + 0x1001]))

    def test_partial_updates_without_romfs_do_not_collide_in_reuse_digest(self):
        merged = self.nup('all.nup',
                          (0, TID, 0, self.tree(b'c0', self.BASE), META),
                          (1, TID, VER, self.tree(b'c1', None, REMOVED=b'dir/gone\n'), b''),
                          (1, TID, 2 * VER, self.tree(b'c2', None, REMOVED=b'old/gone\n'), b''))
        img = self.dir / 'reused.img'
        with pack_nup.Game(merged) as n:
            _, base, vers, _ = pack_nup.scan(n)
            self.assertEqual(pack_nup.pack([base, vers[VER]], img, say=lambda s: None), 'packed')
            self.assertEqual(pack_nup.pack([base, vers[2 * VER]], img, say=lambda s: None), 'packed')
            names = {p.lstrip('/') for p, (isdir, _, _) in romfs_image.read_index(img).items() if not isdir}
            self.assertIn('dir/gone', names)
            self.assertNotIn('old/gone', names)


class ImageReuse(Base):
    def cached(self):
        n = self.open()
        _, base, versions, _ = pack_nup.scan(n)
        packages = pack_nup.romfs_of(versions[VER], base)
        img = self.dir / 'cached.img'
        pack_nup.pack(packages, img, say=lambda s: None)
        return packages[0].nup, packages, img

    def invalidate(self, img):
        stamp = Path(str(img) + '.inputs.json')
        row = json.loads(stamp.read_text())
        row['source'] = 'previous-packer'
        row['image'] = [999] + row['image']
        stamp.write_text(json.dumps(row))

    def test_old_five_field_stamp_is_verified_and_migrated_without_unpacking(self):
        n, d, img = self.cached()
        self.invalidate(img)
        before = romfs_image.file_identity(img)
        with mock.patch.object(n, 'copy', side_effect=AssertionError('unpacked')), \
             mock.patch.object(romfs_image, 'write', side_effect=AssertionError('rewrote image')):
            self.assertEqual(pack_nup.pack(d, img, say=lambda s: None), 'verified')
        self.assertEqual(romfs_image.file_identity(img), before)
        row = json.loads(Path(str(img) + '.inputs.json').read_text())
        self.assertEqual(row['image'], before)
        with mock.patch.object(pack_nup, 'verified', side_effect=AssertionError('verified twice')):
            self.assertEqual(pack_nup.pack(d, img, say=lambda s: None), 'kept')

    def test_image_of_an_older_layout_is_packed_again(self):   # the check compares romfs_image.layout's bytes, so a format change still repacks
        n, d, img = self.cached()
        self.invalidate(img)
        layout = romfs_image.layout
        def newer(ents, end):
            head, idx = layout(ents, end)
            return head, idx + b'\0'
        with mock.patch.object(romfs_image, 'layout', newer):
            self.assertIsNone(pack_nup.verified(pack_nup.entries(d), str(img)))
            self.assertEqual(pack_nup.pack(d, img, say=lambda s: None), 'packed')

    def test_ctime_only_change_reuses_after_payload_verification(self):
        n, d, img = self.cached()
        before = img.read_bytes()
        os.chmod(img, 0o600)
        with mock.patch.object(n, 'copy', side_effect=AssertionError('unpacked')):
            pack_nup.pack(d, img, say=lambda s: None)
        self.assertEqual(img.read_bytes(), before)

    def test_bad_payload_rejected_even_if_size_and_mtime_match(self):
        n, d, img = self.cached()
        good = img.read_bytes()
        st = img.stat()
        with img.open('r+b') as f:
            f.seek(romfs_image.HEAD.size)
            b = f.read(1)
            f.seek(romfs_image.HEAD.size)
            f.write(bytes([b[0] ^ 1]))
        os.utime(img, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.invalidate(img)
        self.assertIsNone(pack_nup.verified(pack_nup.entries(d), str(img)))
        with mock.patch.object(n, 'copy', wraps=n.copy) as copy:
            self.assertEqual(pack_nup.pack(d, img, say=lambda s: None), 'packed')
        self.assertGreater(copy.call_count, 0)
        self.assertEqual(img.read_bytes(), good)

    def test_wrong_index_or_truncated_image_is_not_reused(self):
        n, d, img = self.cached()
        good = img.read_bytes()
        for data in [good[:-1], good[:-1] + bytes([good[-1] ^ 1])]:
            with self.subTest(size=len(data)):
                img.write_bytes(data)
                self.assertIsNone(pack_nup.verified(pack_nup.entries(d), str(img)))

    def test_image_changed_during_verification_is_rejected(self):
        n, d, img = self.cached()
        before = romfs_image.file_identity(img)
        after = before.copy()
        after[-1] += 1
        with mock.patch.object(romfs_image, 'file_identity', side_effect=[before, after]):
            self.assertIsNone(pack_nup.verified(pack_nup.entries(d), str(img)))

    def test_extract_stage_reports_verified_reuse(self):
        n = self.open()
        app, base, versions, _ = pack_nup.scan(n)
        ex = self.dir / 'extract'
        version = 'v' + str(VER)
        dst = ex / version
        pack_nup.pack_version(n, versions[VER], base, app, dst, say=lambda s: None)
        self.invalidate(dst / 'RomFS.img')
        with mock.patch.object(nsp, 'PROG') as progress, \
             mock.patch.object(romfs_image, 'write', side_effect=AssertionError('rewrote image')):
            self.assertEqual(nsp.extract_nup(ex, version, versions[VER], base, app, n), dst)
        self.assertIn('reused (image checked)', progress.end.call_args.args[0])


class Pack(Base):
    def test_package_root_control_supplies_scan_ids_and_extracted_version(self):
        control = bytearray(control_nacp('Test Game', '', '3.0.0'))
        struct.pack_into('<I', control, 0x302C, 5)
        struct.pack_into('<QQ', control, nacp.NACP_AOC_BASE, TID + 0x3000, TID)
        tree = {**version(), 'control.nacp': bytes(control)}
        write_nup(self.path, [(1, TID, VER, tree, shifted([(1, npdm(TID))])),
                              (2, TID + 0x3001, 0, {'romfs': {'data': b'dlc'}}, b'')], update_flags=pack_nup.STANDALONE)
        n = self.open(); app, base, updates, dlc = pack_nup.scan(n)
        self.assertEqual(list(dlc), [n.aoc_base + 1])
        pack_nup.pack_version(n, updates[VER], base, app, self.out(), say=lambda s: None)
        path = self.out() / 'control.nacp'
        self.assertEqual(nacp.display_version(path), '3.0.0')
        self.assertEqual(nacp.languages(path), ['en-US', 'ja'])

    def test_package_root_control_is_only_a_fallback(self):
        root = control_nacp('Other', '', '2.0.0')
        write_nup(self.path, [(0, TID, 0, {**version(), 'control.nacp': root}, META),
                              (1, TID, VER, {**version(), 'control.nacp': b'short'}, b'')])
        _, base, updates, _ = pack_nup.scan(self.open())
        self.assertEqual(nacp.version_data(base.meta()[pack_nup.T_NACP]), '1.2.3')
        self.assertNotIn(pack_nup.T_NACP, updates[VER].meta())

    def test_display_label_is_numeric_and_belongs_to_the_package(self):
        labels = [(b'1.1.1', '1.1.1'), (b'v1.8.0', '1.8.0'), (b'2.1', '2.1'), (b'4', '4'),
                  (b'', ''), (b'1.8.0 beta', ''), (b'1.2.3.4', ''), ('١.٢.٣'.encode(), ''),
                  (b'1.2\0', ''), (b'1' * 16, ''), (f'v{VER + 10}'.encode(), '')]
        packages = [(0, TID, 0, version(), tlv([(pack_nup.T_DISPLAY, b'9.9.9')]))]
        packages += [(1, TID, VER + i, version(), tlv([(pack_nup.T_DISPLAY, raw)]) if raw else b'')
                     for i, (raw, _) in enumerate(labels)]
        write_nup(self.path, packages)
        _, _, updates, _ = pack_nup.scan(self.open())
        for i, (raw, expected) in enumerate(labels):
            with self.subTest(raw=raw):
                self.assertEqual(pack_nup.display_label(updates[VER + i]), expected)

    def out(self): return self.dir / 'out'

    def test_standalone_updates_keep_their_versions_and_dlc(self):
        write_nup(self.path, [(1, TID, VER, version(marker='older'), META),
                              (1, TID, VER + 1, version(main=b'newest', marker='newest'), tlv([(pack_nup.T_ICON, b'new icon')])),
                              (2, TID + 0x1001, 0, {'romfs': {'dlc': b'dlc'}}, b'')], update_flags=pack_nup.STANDALONE)
        n = self.open(); app, base, vers, dlc = pack_nup.scan(n)
        self.assertIsNone(base)
        self.assertEqual((app, sorted(vers), sorted(dlc)), (TID, [VER, VER + 1], [TID + 0x1001]))
        app, fam = nsp.scan_nup([self.path]); self.addCleanup(fam['nup'].close)
        have = nsp.nsp_versions(fam)
        self.assertEqual(set(have), {f'v{VER}', f'v{VER + 1}'})
        with mock.patch.object(nsp, 'say'):
            picks = nsp.pick_nsps(fam, have, sorted(have))
        self.assertTrue(all(b is None and u.version == int(v[1:]) for v, (b, u) in picks.items()))
        for ver in (VER, VER + 1):
            out = self.out() / f'v{ver}'
            pack_nup.pack_version(n, vers[ver], base, app, out, say=lambda s: None)
            self.assertEqual((out / 'ExeFS/main').read_bytes(), b'code' if ver == VER else b'newest')
            self.assertIn('dir/older' if ver == VER else 'dir/newest', romfs_image.read_index(out / 'RomFS.img'))
        self.assertEqual(nacp.name(self.out() / f'v{VER}/control.nacp'), 'Test Game')
        self.assertEqual(nacp.name(self.out() / f'v{VER + 1}/control.nacp'), 'Test Game')
        self.assertEqual((self.out() / f'v{VER + 1}/icon.jpg').read_bytes(), b'new icon')
        pack_nup.pack_dlc(n, app, dlc, self.out() / 'aoc', say=lambda s: None)
        self.assertIn('dlc', romfs_image.read_index(self.out() / 'aoc/1.img'))

    def test_standalone_update_needs_its_own_romfs(self):
        write_nup(self.path, [(1, TID, VER, version(), b''),
                              (1, TID, VER + 1, {'exefs': version()['exefs']}, b'')], update_flags=pack_nup.STANDALONE)
        n = self.open(); app, base, vers, _ = pack_nup.scan(n)
        with self.assertRaisesRegex(pack_nup.Error, 'no romfs/'):
            pack_nup.pack_version(n, vers[VER + 1], base, app, self.out())
        with self.assertRaisesRegex(nsp.BuildError, 'no romfs/'):
            nsp.extract_nup(self.out(), f'v{VER + 1}', vers[VER + 1], base, app, n)
        self.assertFalse(self.out().exists())

    def test_standalone_update_needs_main(self):
        tree = version(); del tree['exefs']['main']
        write_nup(self.path, [(1, TID, VER, tree, b'')], update_flags=pack_nup.STANDALONE)
        n = self.open(); app, base, vers, _ = pack_nup.scan(n)
        with self.assertRaisesRegex(pack_nup.Error, 'no exefs/main'):
            pack_nup.pack_version(n, vers[VER], base, app, self.out())
        self.assertFalse(self.out().exists())

    def test_empty_base_is_no_base(self):
        for tree in ({'exefs': {}}, {}, {'exefs': {}, 'romfs': {}}, {'exefs': {'.listing': b'not a file of the game'}}):
            with self.subTest(tree=tree):
                write_nup(self.path, [(0, 0, 0, tree, META), (1, TID, VER, version(), b'')])   # the update's flag is clear, as the older packer left it
                with pack_nup.Game(self.path) as n:
                    app, base, vers, _ = pack_nup.scan(n)
                    self.assertIsNone(base)
                    self.assertEqual(app, TID)
                    self.assertEqual(set(nsp.nsp_versions({'base': base, 'updates': sorted(vers.items())})), {f'v{VER}'})
                    pack_nup.pack_version(n, vers[VER], base, app, self.out(), say=lambda s: None)
                    self.assertIn('dir/marker', romfs_image.read_index(self.out() / 'RomFS.img'))
                    self.assertEqual((self.out() / 'ExeFS/main').read_bytes(), b'code')
                    self.assertEqual(nacp.name(self.out() / 'control.nacp'), 'Test Game')   # application metadata stays on the base record (SPEC §5.1)

    def test_update_metadata_wins_over_the_empty_bases(self):
        write_nup(self.path, [(0, 0, 0, {}, tlv([(pack_nup.T_ICON, b'old icon')])), (1, TID, VER, version(), tlv([(pack_nup.T_ICON, b'new icon')]))])
        n = self.open(); app, base, vers, _ = pack_nup.scan(n)
        pack_nup.pack_version(n, vers[VER], base, app, self.out(), say=lambda s: None)
        self.assertEqual((self.out() / 'icon.jpg').read_bytes(), b'new icon')

    def test_base_with_files_stays_a_base(self):
        for tree in ({'romfs': {'shared': b'data'}}, {'exefs': version()['exefs']}):
            with self.subTest(tree=tree):
                write_nup(self.path, [(0, TID, 0, tree, b''), (1, TID, VER, version(), b'')])
                with pack_nup.Game(self.path) as n: self.assertIsNotNone(pack_nup.scan(n)[1])

    def test_selected_version_needs_romfs(self):
        tree = {'exefs': version()['exefs']}
        write_nup(self.path, [(0, TID, 0, tree, b''), (1, TID, VER, tree, b'')])
        n = self.open(); app, base, vers, _ = pack_nup.scan(n)
        with self.assertRaisesRegex(pack_nup.Error, 'no romfs/'):
            pack_nup.pack_version(n, vers[VER], base, app, self.out())
        self.assertFalse(self.out().exists())

    def test_update_without_romfs_uses_base(self):
        write_nup(self.path, [(0, TID, 0, version(marker='base'), b''),
                              (1, TID, VER, {'exefs': version(main=b'updated')['exefs']}, b'')])
        n = self.open(); app, base, vers, _ = pack_nup.scan(n)
        pack_nup.pack_version(n, vers[VER], base, app, self.out(), say=lambda s: None)
        self.assertIn('dir/base', romfs_image.read_index(self.out() / 'RomFS.img'))
        self.assertEqual((self.out() / 'ExeFS/main').read_bytes(), b'updated')

    def test_update_without_an_icon_takes_its_base_games(self):   # a build may pack only the update: Ocarina of Time's NUP has the icon on its base record, and the Mac app had none
        n = self.open(); app, base, vers, _ = pack_nup.scan(n)
        u = self.out() / 'u'; pack_nup.pack_version(n, vers[VER], base, app, u, say=lambda s: None)
        self.assertEqual((u / 'icon.jpg').read_bytes(), b'\xff\xd8 icon')
        self.assertFalse((u / 'control.nacp').exists())   # the NACP stays the package's own: its display version and languages are that version's
        self.assertEqual(nsp.app_icon(None, None, u, u), (u / 'icon.jpg', False))   # what the script reads when no folder holds the base game alone
        licons = lambda d: b''.join(bytes([len(t)]) + t.encode() + struct.pack('<I', len(b)) + b for t, b in d.items())   # the localized icons record (SPEC 0x000A)
        for base_meta, own, want in ((META, tlv([(pack_nup.T_ICON, b'new icon')]), b'new icon'),                                                  # the update's own icon stays
                                     (tlv([(pack_nup.T_LICONS, licons({'ja': b'ja icon', 'en-US': b'en icon'}))]), b'', b'en icon'),                # the base game's localized icons
                                     (b'', b'', None)):                                                                                             # none anywhere: none written, an earlier one goes
            write_nup(self.path, [(0, TID, 0, version(), base_meta), (1, TID, VER, version(), own)])
            n = self.open(); app, base, vers, _ = pack_nup.scan(n)
            pack_nup.pack_version(n, vers[VER], base, app, u, say=lambda s: None)
            self.assertEqual((u / 'icon.jpg').read_bytes() if (u / 'icon.jpg').exists() else None, want)

    def test_mismatched_program_ids_refused(self):
        write_nup(self.path, [(0, TID, 0, version(), b''), (1, TID, VER, version(tid=TID + 0x2000), b'')])
        with self.assertRaisesRegex(pack_nup.Error, 'different applications'): pack_nup.scan(self.open())

    def test_npdm_bounds_and_header_aci0_text(self):
        d = bytearray(npdm(TID)); d[0x20:0x24] = b'ACI0'; d[0x30:0x38] = b'1.0.0\0\0\0'
        self.assertEqual(pack_nup.program_id(bytes(d), 'test'), TID)
        for raw, msg in ((b'META', 'not an NPDM'),
                         (b'META' + bytes(0x70), 'not an NPDM'),
                         (d[:0x90], 'no ACI0 section')):
            with self.assertRaisesRegex(pack_nup.Error, msg): pack_nup.program_id(bytes(raw), 'test')
        for off, size in ((0x20, 0x20), (0x80, 0x17), (0x80, 0x200)):
            bad = bytearray(d); struct.pack_into('<II', bad, 0x70, off, size)
            with self.assertRaisesRegex(pack_nup.Error, 'no ACI0 section'): pack_nup.program_id(bytes(bad), 'test')

    def test_update_packed_on_its_own_with_control_data(self):
        n = self.open(); app, base, vers, _ = pack_nup.scan(n)
        pack_nup.pack_version(n, vers[VER], base, app, self.out() / 'u', say=lambda s: None)
        u = self.out() / 'u'
        self.assertEqual((u / 'ExeFS/main').read_bytes(), b'new code')
        self.assertFalse((u / 'ExeFS/.listing').exists())
        names = romfs_image.read_index(u / 'RomFS.img')
        self.assertIn('dir/new', names); self.assertNotIn('dir/old', names); self.assertEqual(names['empty'], (False, names['empty'][1], 0))
        self.assertFalse((u / 'control.nacp').exists())   # the update carries no control data: the script takes the base's
        pack_nup.pack_version(n, base, base, app, self.out() / 'b', say=lambda s: None)
        b = self.out() / 'b'
        self.assertEqual((nacp.name(b / 'control.nacp'), nacp.version(b / 'control.nacp')), ('Test Game', '1.2.3'))
        self.assertEqual((b / 'icon.jpg').read_bytes(), b'\xff\xd8 icon')
        jp = (b / 'control.nacp').read_bytes()[2 * 0x300:2 * 0x300 + 0x200].split(b'\0')[0]
        self.assertEqual(jp.decode(), 'テス')

    def test_settings_read_the_base_games_languages_when_the_update_has_no_control_data(self):   # a Switch 2 game's settings had no Game language row (LNPANDY/NX2Apple#619)
        sys.path.insert(0, str(REPO / 'dm/games')); import settings
        vars(nsp)['nacp'] = nacp   # main sets it
        n = self.open(); app, base, vers, _ = pack_nup.scan(n)
        pack_nup.pack_version(n, vers[VER], base, app, self.out() / 'u', say=lambda s: None)
        pack_nup.pack_version(n, base, base, app, self.out() / 'b', say=lambda s: None)
        u, b = self.out() / 'u', self.out() / 'b'
        nac = bytearray((b / 'control.nacp').read_bytes()); struct.pack_into('<I', nac, 0x302C, 0b101)   # American English and Japanese
        (b / 'control.nacp').write_bytes(nac)
        self.assertFalse((u / 'control.nacp').exists())
        control = nsp.languages_control(u, b)
        self.assertEqual(nacp.languages(control), ['en-US', 'ja'])
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'main.fixups.tsv').write_text('')
            row = lambda path: [s for s in settings.build(f'{TID:016X}', tmp, str(path))['settings'] if s['env'] == 'DM_LANG']
            self.assertEqual(row(control)[0]['options'], [['en-US', 'American English'], ['ja', 'Japanese']])
            self.assertEqual(row(control)[0]['note'], '')   # the list is the game's own
        self.assertEqual(nsp.languages_control(b, u), b / 'control.nacp')   # the packed version's own list wins when it has one
        nac = bytearray(nac); struct.pack_into('<I', nac, 0x302C, 0b11); (u / 'control.nacp').write_bytes(nac)
        self.assertEqual(nsp.languages_control(u, b), u / 'control.nacp')

    def test_ipa_settings_read_the_picked_file_and_the_version_the_packed_one(self):   # build_ipa.sh's own lines: CONTROL is the NSP script's languages_control
        self.assertIn('CONTROL=str(control)', (REPO / 'scripts/build_ipa_from_nsp.py').read_text(encoding='utf-8'))
        script = (REPO / 'dm/ios/tools/build_ipa.sh').read_text(encoding='utf-8')
        lines = script[script.index('VNACP=$(dirname "$ROMFS")'):]
        lines = lines[:lines.index('\n', lines.index('VNACP=${CONTROL:-$VNACP}'))]
        self.assertIn('[ "$PN" != 0 ] || VNACP=${CONTROL:-$VNACP}', script)   # a game of several programs: its first program's list
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp); (tmp / 'u').mkdir(); (tmp / 'b').mkdir()
            (tmp / 'u/control.nacp').write_bytes(control_nacp('Test Game', 'テス', '1.2.3')); (tmp / 'b/control.nacp').write_bytes(control_nacp('Test Game', 'テス', '1.0.0'))
            def after(**env):
                out = subprocess.run(['bash', '-c', f't() {{ :; }}\n{lines}\necho "$VNACP|$DM_APP_VERSION"'], capture_output=True, text=True, check=True,
                                     env={'PATH': os.environ['PATH'], 'DM': str(REPO / 'dm'), 'W': str(tmp / 'w'), 'ROMFS': str(tmp / 'u/RomFS.img'), **env})
                return out.stdout.strip()
            self.assertEqual(after(CONTROL=str(tmp / 'b/control.nacp')), f'{tmp}/b/control.nacp|1.2.3')
            self.assertEqual(after(), f'{tmp}/u/control.nacp|1.2.3')   # by hand, without the NSP script

    def test_name_label_without_nacp_writes_none(self):   # the script then takes the profile's name, as for a dump
        write_nup(self.path, [(0, TID, 0, version(), tlv([(T_NAME, b'TG'), (pack_nup.T_ICON, b'\xff\xd8 icon')]))])
        n = self.open(); app, base, _, _ = pack_nup.scan(n)
        pack_nup.pack_version(n, base, base, app, self.out(), say=lambda s: None)
        self.assertFalse((self.out() / 'control.nacp').exists())
        self.assertEqual((self.out() / 'icon.jpg').read_bytes(), b'\xff\xd8 icon')

    def test_repeat_keeps_what_is_unchanged(self):
        n = self.open(); app, base, vers, _ = pack_nup.scan(n)
        pack_nup.pack_version(n, vers[VER], base, app, self.out(), say=lambda s: None)
        main, img = self.out() / 'ExeFS/main', self.out() / 'RomFS.img'
        before = main.stat().st_ino, img.stat().st_mtime_ns
        pack_nup.pack_version(n, vers[VER], base, app, self.out(), say=lambda s: None)
        self.assertEqual((main.stat().st_ino, img.stat().st_mtime_ns), before)

    def test_dlc(self):
        n = self.open(); app, _, _, dlc = pack_nup.scan(n)
        aoc = self.out() / 'aoc'; aoc.mkdir(parents=True); (aoc / '7.img').write_bytes(b'gone')
        pack_nup.pack_dlc(n, app, dlc, aoc, say=lambda s: None)
        self.assertEqual(sorted(p.name for p in aoc.iterdir()), ['1.img', '1.img.inputs.json'])
        self.assertIn('dlcfile', romfs_image.read_index(aoc / '1.img'))

    def test_nsp_dlc_not_reused_after_nup(self):   # the NUP packs into the aoc/ the NSP extraction keyed: the same NSPs again extract again
        n = self.open(); app, _, _, dlc = pack_nup.scan(n)
        work, logs, p = self.out(), self.out() / 'logs', self.dir / 'dlc.nsp'
        logs.mkdir(parents=True); p.write_bytes(b'nsp')
        runs = []
        def extract(argv, log, **kw): runs.append(argv); Path(argv[4]).parent.mkdir(parents=True, exist_ok=True); Path(argv[4]).write_bytes(b'from the NSP')
        nsp_fam, nup_fam = {'dlc': [(TID + 0x1001, 0, p)]}, {'dlc': [(t, None, k) for t, k in dlc.items()], 'nup': n}
        with mock.patch.object(nsp, 'run', side_effect=extract):
            for fam in (nsp_fam, nsp_fam, nup_fam): aoc = nsp.extract_aoc('nx', 'keys', REPO, work, app, fam, logs)
            self.assertEqual(len(runs), 1)   # reused while the NSPs and aoc/ are unchanged
            self.assertIn('dlcfile', romfs_image.read_index(aoc / '1.img'))
            nsp.extract_aoc('nx', 'keys', REPO, work, app, nsp_fam, logs)
        self.assertEqual(len(runs), 2)
        self.assertEqual(sorted(f.name for f in aoc.iterdir()), ['1.img'])
        self.assertEqual((aoc / '1.img').read_bytes(), b'from the NSP')


ICON = b'\xff\xd8 icon'
BUILD_ID = bytes(range(32))
# a whole meta block in SPEC §5's numbers: NPDM 1, NACP 2, icon 3, display version 4, title 5, publisher 6, build ID 7 (32 bytes), source name 8
FULL = [(1, npdm(TID)), (2, control_nacp('Test Game', 'テス', '1.2.3')), (3, ICON), (4, b'1.2.3'), (5, b'TG'), (6, b'Pub'), (7, BUILD_ID), (8, b'game.nsp')]


def shifted(recs):   # the block as nup writes it since its PR #20 (merged 2026-11-04): every type one too low (NPDM 0 … localized icons 9)
    return tlv([(t - 1, v) for t, v in recs])


class ShiftedMeta(Base):
    """NUPs whose meta block numbers every record one too low (nup since its PR #20): told apart by the rule of nup PR #32 (a record of type 0, or one of type 7 that is not
    32 bytes) and read one type up; a block in SPEC §5's numbers is read as it is. A "NACP" that is not 0x4000 bytes is left out, never saved as control.nacp"""
    def out(self): return self.dir / 'out'

    def pack(self, meta):   # a base game with this meta block, packed; returns the lines said
        write_nup(self.path, [(0, TID, 0, version(), meta)])
        n = self.open(); app, base, _, _ = pack_nup.scan(n)
        said = []
        pack_nup.pack_version(n, base, base, app, self.out(), say=said.append)
        return said

    def control(self):
        return nacp.name(self.out() / 'control.nacp'), nacp.version(self.out() / 'control.nacp'), (self.out() / 'icon.jpg').read_bytes()

    def test_shifted_block_read_one_type_up(self):
        for what, recs in (('whole block', FULL), ('marked by its NPDM (type 0) alone', [r for r in FULL if r[0] != 8]),
                           ('marked by its source name (type 7, not 32 bytes) alone', [r for r in FULL if r[0] != 1])):
            with self.subTest(what):
                said = self.pack(shifted(recs))
                self.assertEqual(self.control(), ('Test Game', '1.2.3', ICON))   # it was the icon JPEG as control.nacp and the display version as icon.jpg
                lines = [s for s in said if 'one too low' in s]
                self.assertEqual(len(lines), 1, said)
                self.assertTrue(lines[0].startswith('game.nup (base): '), lines[0])

    def test_shifted_localized_icons(self):   # localized icons (SPEC 10, shifted 9) with no default icon: the American English one
        local = b''.join(bytes([len(t)]) + t + struct.pack('<I', len(i)) + i for t, i in ((b'ja', b'ja icon'), (b'en-US', b'us icon')))
        self.pack(shifted([(1, npdm(TID)), (2, control_nacp('Test Game', 'テス', '1.2.3')), (10, local)]))
        self.assertEqual(self.control(), ('Test Game', '1.2.3', b'us icon'))

    def test_spec_block_read_as_it_is(self):   # older nup: SPEC numbers, a 32-byte build ID at type 7 and no type 0
        for what, recs in (('whole block', FULL), ('build ID only', [r for r in FULL if r[0] in (2, 3, 7)])):
            with self.subTest(what):
                said = self.pack(tlv(recs))
                self.assertEqual(self.control(), ('Test Game', '1.2.3', ICON))
                self.assertFalse([s for s in said if 'one too low' in s or 'NACP' in s], said)

    def test_type_7_record_decides(self):   # the same records without an NPDM: a 32-byte type 7 is SPEC's build ID, another size the shifted source name
        for source, expected_type in ((BUILD_ID, 7), (b'game.nsp', 8)):
            with self.subTest(source=source):
                write_nup(self.path, [(0, TID, 0, version(), tlv([(7, source)]))])
                with pack_nup.Nup(self.path) as n:
                    self.assertEqual(n.packages[0].meta(), {expected_type: source})

    def test_wrong_size_nacp_left_out(self):   # a NACP record of another size is no NACP: never saved as control.nacp (the icon at SPEC's type 3 keeps the block as it is)
        for size in (0, 0x3FFF, 0x4001):
            with self.subTest(size=size):
                said = self.pack(tlv([(2, bytes(size)), (3, ICON), (5, b'TG')]))
                self.assertFalse((self.out() / 'control.nacp').exists())
                self.assertEqual((self.out() / 'icon.jpg').read_bytes(), ICON)
                self.assertEqual([s for s in said if 'NACP' in s], [f'game.nup (base): its NACP record is {size:,} bytes, not 16,384 (0x4000): it is not a NACP, left out'])

    def test_wrong_size_nacp_cannot_supply_scan_ids(self):
        for size in (0x3FFF, 0x4001):
            with self.subTest(size=size):
                payload = bytearray(size)
                struct.pack_into('<QQ', payload, pack_nup.NACP_AOC_BASE, TID + 0x5000, TID + 0x4000)
                records = tlv([(pack_nup.T_NACP, bytes(payload))])
                dlc_id = TID + 0x1001
                write_nup(self.path, [(0, TID, 0, version(), records),
                                      (2, dlc_id, 0, {'romfs': {'addon': b'data'}}, b'')])
                with pack_nup.Game(self.path) as n:
                    app, base, _, dlc = pack_nup.scan(n)
                    self.assertEqual((app, n.application, n.aoc_base, list(dlc)), (TID, TID, TID + 0x1000, [dlc_id]))
                    pack_nup.pack_version(n, base, base, app, self.out(), say=lambda s: None)
                self.assertFalse((self.out() / 'control.nacp').exists())

    def test_nacp_title_starting_with_meta(self):
        payload = control_nacp('METAL', 'テス', '1.2.3')
        for records in ([(2, payload), (7, bytes(20))], [(1, payload)]):
            with self.subTest(record_type=records[0][0]):
                self.pack(tlv(records))
                self.assertEqual(nacp.name(self.out() / 'control.nacp'), 'METAL')

    def test_records_decide_before_the_rule(self):
        """nup PR #32's rule misses a shifted block with no type 0 or 7 record, and takes a SPEC block with a type 0 record or a type 7 record of another size than 32 for a shifted one:
        where the NACP (0x4000 bytes) or the icon (a JPEG, PNG, or WebP) is decides first, the rule only when they cannot"""
        nacp_ = control_nacp('Test Game', 'テス', '1.2.3')
        png = b'\x89PNG\r\n\x1a\n icon'
        webp = b'RIFF\x00\x00\x00\x00WEBP icon'
        self.assertFalse(pack_nup.image(b'RIFF\x00\x00\x00\x00WAVE'))
        self.assertFalse(pack_nup.image(b'RIFF'))
        for what, recs, shifted_, icon in (
                ('shifted, no type 0 or 7 (an update with no NPDM)', [(1, nacp_), (2, ICON), (3, b'1.2.3')], True, ICON),
                ('shifted, no type 0 or 7, icon only', [(2, png), (3, b'1.2.3'), (4, b'TG')], True, png),
                ('shifted, no type 0 or 7, WebP icon only', [(2, webp), (3, b'1.2.3'), (4, b'TG')], True, webp),
                ('shifted, a NACP of the wrong size: the icon decides', [(1, b'short'), (2, ICON), (3, b'1.2.3')], True, ICON),
                ('SPEC, with a packer\'s own type 0', [(0, b'vendor'), (2, nacp_), (3, ICON)], False, ICON),
                ('SPEC, a 64-character build ID at type 7', [(1, npdm(TID)), (2, nacp_), (3, ICON), (7, b'ab' * 32)], False, ICON),
                ('SPEC, no NACP, a 20-byte build ID: the icon decides', [(1, npdm(TID)), (3, ICON), (7, bytes(20))], False, ICON),
                ('SPEC, no NACP, a 20-byte build ID: WebP icon decides', [(1, npdm(TID)), (3, webp), (7, bytes(20))], False, webp),
                ('SPEC, an NPDM of 0x4000 bytes is no NACP', [(1, npdm(TID) + bytes(0x4000 - 0x100)), (2, nacp_), (3, ICON), (7, bytes(20))], False, ICON),
                ('neither place holds a NACP or an icon: the rule', [(0, npdm(TID)), (3, b'TG')], True, None),
                ('shifted, no NACP, an icon of 0x4000 bytes is no NACP', [(0, npdm(TID)), (2, ICON + bytes(0x4000 - len(ICON))), (3, b'1.2.3')], True, ICON + bytes(0x4000 - len(ICON))),
                ('shifted, no NACP, a WebP icon of 0x4000 bytes is no NACP', [(0, npdm(TID)), (2, webp + bytes(0x4000 - len(webp))), (3, b'1.2.3')], True, webp + bytes(0x4000 - len(webp))),
                ('SPEC, no NACP, an icon of 0x4000 bytes', [(1, npdm(TID)), (3, ICON + bytes(0x4000 - len(ICON))), (4, b'1.2.3')], False, ICON + bytes(0x4000 - len(ICON)))):
            with self.subTest(what):
                said = self.pack(tlv(recs))
                self.assertEqual(len([s for s in said if pack_nup.SHIFTED in s]), int(shifted_), said)
                if not shifted_ and any(t == 0 or t == 7 and len(v) != 32 for t, v in recs):   # the rule said shifted, the records not: a line says so
                    self.assertTrue(any('read as it is' in s for s in said), said)
                got = self.out() / 'icon.jpg'
                self.assertEqual(got.read_bytes() if got.exists() else None, icon)
                if any(v == nacp_ for _, v in recs): self.assertEqual(nacp.name(self.out() / 'control.nacp'), 'Test Game')
                else: self.assertFalse((self.out() / 'control.nacp').exists())

    def test_duplicate_and_odd_records(self):   # the first record of a type counts; an empty record is no icon; a truncated record is a clear error, not a misread
        self.pack(tlv([(2, control_nacp('First', 'テス', '1.0.0')), (2, control_nacp('Second', 'テス', '2.0.0')), (3, b''), (3, ICON)]))
        self.assertEqual(nacp.name(self.out() / 'control.nacp'), 'First')
        self.assertFalse((self.out() / 'icon.jpg').exists())
        self.pack(tlv([(2, control_nacp('Test Game', 'テス', '1.2.3')), (3, ICON)]) + b'\3\0\0')   # a trailing scrap shorter than a record header is ignored
        self.assertEqual(self.control(), ('Test Game', '1.2.3', ICON))
        cut = tlv([(2, control_nacp('Test Game', 'テス', '1.2.3')), (3, ICON)])[:-2]
        with self.assertRaisesRegex(pack_nup.Error, r'package 0: meta record 0x3 runs past its block'): self.pack(cut)

    def test_huge_icon(self):   # an icon of 48 MiB is copied as it is (sips scales it), in seconds
        big = ICON + bytes(48 << 20)
        self.pack(tlv([(2, control_nacp('Test Game', 'テス', '1.2.3')), (3, big)]))
        self.assertEqual((self.out() / 'icon.jpg').stat().st_size, len(big))

    def test_wrong_size_nacp_falls_back_to_the_base_records(self):   # a standalone update's own bad NACP leaves the empty base record's good one in place
        write_nup(self.path, [(0, 0, 0, {}, tlv([(2, control_nacp('Test Game', 'テス', '1.2.3'))])), (1, TID, VER, version(), tlv([(2, b'short'), (3, ICON)]))])
        n = self.open(); app, base, vers, _ = pack_nup.scan(n)
        said = []
        pack_nup.pack_version(n, vers[VER], base, app, self.out(), say=said.append)
        self.assertEqual(self.control(), ('Test Game', '1.2.3', ICON))
        self.assertEqual(len([s for s in said if 'not a NACP' in s]), 1, said)

    def test_said_once_per_package(self):   # the survey and the extraction both read a version's control data
        write_nup(self.path, [(0, TID, 0, version(), shifted(FULL))])
        n = self.open(); _, base, _, _ = pack_nup.scan(n)
        said = []
        for _ in range(2): pack_nup.control(base, self.dir, say=said.append)
        self.assertEqual(len(said), 1, said)

    def test_build_says_the_line(self):   # the NSP script's extraction keeps the packing quiet, not the lines about the control data (a profile: no survey)
        write_nup(self.path, [(0, TID, 0, version(), shifted(FULL)), (1, TID, VER, version(main=b'new code'), tlv([(1, b'short'), (2, ICON)]))])
        said = []
        with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'WORK_DIR', ''), mock.patch.object(nsp, 'PROD_KEYS', ''), \
             mock.patch.object(nsp, 'check_prereqs'), mock.patch.object(nsp, 'say', side_effect=said.append), mock.patch.object(nsp, 'check_versions_aarch64', side_effect=Stop), \
             mock.patch.object(nsp, 'ask', side_effect=AssertionError('asked for something')):
            with self.assertRaises(Stop): nsp.main(nsp.parse_args([str(self.path)]))
        self.assertEqual([s for s in said if 'one too low' in s or 'not a NACP' in s], [f'game.nup (update {VER}): {pack_nup.SHIFTED}',
                         f'game.nup (update {VER}): its NACP record is 5 bytes, not 16,384 (0x4000): it is not a NACP, left out'])

    def test_survey_reads_a_shifted_block(self):   # the NSP script's survey (a NUP with no profile) saves the same control data, and says the line through its own output
        write_nup(self.path, [(0, NEW, 0, version(tid=NEW), shifted(FULL))])
        n = self.open(); _, base, _, _ = pack_nup.scan(n)
        said = []
        with mock.patch.object(nsp, 'say', side_effect=said.append): nsp.survey_nup(n, base, base, self.dir / 'survey')
        self.assertEqual(nacp.name(self.dir / 'survey/control.nacp'), 'Test Game')
        self.assertTrue(any('one too low' in s for s in said), said)


class Stop(Exception): pass


S1, S2 = 0x0100F00000010000, 0x0400F00000010001   # a Switch 2 Edition of a Switch 1 game: the Switch 1 program (index 0) and the Switch 2 program (index 1) of application S1


def program_nacp(owner=S1, aoc=S1 + 0x1000):   # a Switch 2 program's NACP: its application (SaveDataOwnerId) and add-on content base, as Super Mario Bros. Wonder's names them
    b = bytearray(control_nacp('Test Game S2', 'テス', '1.2.1')); struct.pack_into('<QQ', b, pack_nup.NACP_AOC_BASE, aoc, owner)
    return tlv([(pack_nup.T_NACP, bytes(b))])


def edition(s1_updates=(), s2_updates=(), nacp=None):
    """The packages of a Switch 2 Edition NUP (PR #2692's layout): the Switch 1 program with all the game data, the Switch 2 program whose RomFS holds one file of its own, the upgrade add-on.
    sN_updates: (version, marker) of updates"""
    def prog(tid, marker, main): return {'exefs': {'main': main, 'main.npdm': npdm(tid)}, 'romfs': {f'data/{marker}': b'data' * 100, 'System/RegionLangMask.txt': marker.encode()}}
    s2 = prog(S2, 's2', b'switch 2 code'); s2['romfs'] = {'System/RegionLangMask.txt': b'own'}
    return ([(0, S1, 0, prog(S1, 's1', b'switch 1 code'), META), (0, S2, 0, s2, program_nacp() if nacp is None else nacp)]
            + [(1, S1 + 0x800, v, prog(S1, m, b'switch 1 ' + m.encode()), b'') for v, m in s1_updates]
            + [(1, S2 + 0x800, v, prog(S2, m, b'switch 2 ' + m.encode()), b'') for v, m in s2_updates]
            + [(2, S1 + 0x1001, 0, {'romfs': {'System/AocUpgradeVersion.txt': b'1', 'data/upgrade': b'u'}}, b'')])


class Programs(Base):
    """One application of several programs (issue/PR #2692): the program packed runs on its own RomFS, the others' RomFS go beside it as romfs_programs/<index>.img (the game mounts them by
    program index, nn::fs::MountRom(name, index, ...)), and the add-on is DLC only, indexed from the NACP's AddOnContentBaseId"""
    def out(self): return self.dir / 'out'

    def names(self, img): return set(romfs_image.read_index(img))

    def test_romfs_beside_indexed_program_exefs(self):
        tree = {'program': {'0': {'exefs': version(tid=S1)['exefs'], 'romfs': {'other.bin': b'other'}},
                            '1': {'exefs': version(tid=S2)['exefs'], 'romfs': {'dummy.bin': b'own'}}}}
        write_nup(self.path, [(1, S2, VER, tree, program_nacp()),
                              (2, S1 + 0x1009, 0, {'romfs': {'upgrade.bin': b'upgrade'}}, b'')],
                  update_flags=pack_nup.STANDALONE, raw_romfs=True, program_exefs=1)
        n = self.open(); app, base, vers, dlc = pack_nup.scan(n)
        update = vers[VER]
        self.assertEqual((app, base, pack_nup.romfs_bytes(n, update, base)), (S2, None, 3))
        survey = self.dir / 'survey'
        self.assertEqual(nsp.survey_nup(n, update, base, survey), 1)
        self.assertIn('/dummy.bin\t3\t', (survey / 'romfs_manifest.tsv').read_text())
        pack_nup.pack_version(n, update, base, app, self.out(), say=lambda s: None)
        self.assertEqual(self.names(self.out() / 'RomFS.img'), {'dummy.bin'})
        pack_nup.pack_dlc(n, app, dlc, self.out() / 'aoc', say=lambda s: None)
        self.assertEqual(self.names(self.out() / 'aoc/9.img'), {'upgrade.bin'})

    def test_switch_2_program_by_default_with_the_other_beside_it(self):
        write_nup(self.path, edition())
        n = self.open(); app, base, vers, dlc = pack_nup.scan(n)
        self.assertEqual((app, n.application, n.aoc_base, sorted(n.siblings), vers), (S2, S1, S1 + 0x1000, [0], {}))
        pack_nup.pack_version(n, base, base, app, self.out(), say=lambda s: None)
        self.assertEqual((self.out() / 'ExeFS/main').read_bytes(), b'switch 2 code')
        own, s1 = self.names(self.out() / 'RomFS.img'), self.names(self.out() / 'romfs_programs/0.img')
        self.assertIn('System/RegionLangMask.txt', own); self.assertNotIn('data/s1', own)   # its own files only
        self.assertIn('data/s1', s1); self.assertNotIn('data/upgrade', s1 | own)   # the add-on is laid over nothing: the game mounts it itself
        self.assertEqual(nacp.name(self.out() / 'control.nacp'), 'Test Game S2')
        pack_nup.pack_dlc(n, app, dlc, self.out() / 'aoc', say=lambda s: None)
        self.assertIn('data/upgrade', self.names(self.out() / 'aoc/1.img'))   # index 1 from S1 + 0x1000, not from the Switch 2 program's ID

    def test_program_picks_the_other(self):
        write_nup(self.path, edition())
        n = self.open(); app, base, _, _ = pack_nup.scan(n, 0)
        self.assertEqual((app, sorted(n.siblings)), (S1, [1]))
        pack_nup.pack_version(n, base, base, app, self.out(), say=lambda s: None)
        self.assertIn('data/s1', self.names(self.out() / 'RomFS.img'))
        self.assertEqual(self.names(self.out() / 'romfs_programs/1.img'), {'System', 'System/RegionLangMask.txt'})
        with self.assertRaisesRegex(pack_nup.Error, r'no program 5; it holds 0 \(0100F00000010000\), 1 \(0400F00000010001\)'): pack_nup.scan(self.open(), 5)

    def test_expect_title_id_and_program_selection_in_main(self):
        write_nup(self.path, edition())
        def run_to_profile(*opts):
            args = nsp.parse_args([str(self.path), '--platform', 'mac-app', *opts])
            seen = []
            def fake_by_title(app_id, own):
                seen.append(app_id)
                raise Stop()
            with mock.patch.object(nsp, 'find_repo', return_value=REPO), \
                 mock.patch.object(nsp, 'PROGRAM_INDEX', 0), \
                 mock.patch.object(nsp, 'TITLE_ID', ''), \
                 mock.patch.object(nsp, 'apple_silicon', return_value=True), \
                 mock.patch.object(nsp, 'check_native_python'), \
                 mock.patch.object(nsp.gamemod, 'by_title', side_effect=fake_by_title), \
                 mock.patch.object(nsp, 'say'):
                with self.assertRaises(Stop):
                    nsp.main(args)
            return seen[0]

        # Automatic selection resolves S2; expecting S1 rejects before packing
        with self.assertRaisesRegex(nsp.BuildError, f'{S2:016X} does not match expected {S1:016X}'):
            run_to_profile('--expect-title-id', f'{S1:016X}')
        # Explicit --program 0 resolves S1 and satisfies --expect-title-id S1
        self.assertEqual(run_to_profile('--program', '0', '--expect-title-id', f'{S1:016X}'), S1)
        # Automatic selection satisfies --expect-title-id S2
        self.assertEqual(run_to_profile('--expect-title-id', f'{S2:016X}'), S2)
        # Invalid --expect-title-id or negative --program fail fast
        with self.assertRaisesRegex(nsp.BuildError, '--expect-title-id'):
            run_to_profile('--expect-title-id', 'not-a-tid')
        with self.assertRaisesRegex(nsp.BuildError, '--program'):
            run_to_profile('--program', '-1')

        # Nested child builds spawned by other_programs clear expect_title_id
        seen_children = []
        class FakeProfile:
            title_id = S1
            def get(self, key, default=''): return '1=0400F00000010001' if key == 'programs' else default
            def pairs(self, key): return [('1', '0400F00000010001')] if key == 'programs' else []
        parent_args = nsp.parse_args([str(self.path), '--platform', 'mac-app', '--expect-title-id', f'{S1:016X}'])
        with mock.patch.object(nsp, 'main', side_effect=lambda sub: seen_children.append((sub.program, sub.expect_title_id)) or {'tid': S2}), \
             mock.patch.object(nsp, 'say'):
            nsp.other_programs(parent_args, FakeProfile(), app=S1)
        self.assertEqual(seen_children, [(1, None)])

    def test_both_programs_with_updates(self):   # updates of one version for both programs, as Horizon patches an application's programs together; the other program at its newest no higher
        write_nup(self.path, edition(s1_updates=[(VER - 1, 's1old'), (VER, 's1new')], s2_updates=[(VER, 's2new'), (VER + 1, 's2newest')]))
        n = self.open(); app, base, vers, _ = pack_nup.scan(n)
        self.assertEqual((app, sorted(vers)), (S2, [VER, VER + 1]))
        for k, want in ((base, 'data/s1'), (vers[VER], 'data/s1new'), (vers[VER + 1], 'data/s1new')):
            with self.subTest(version=k.version):
                out = self.out() / f'v{k.version}'
                pack_nup.pack_version(n, k, base, app, out, say=lambda s: None)
                self.assertIn(want, self.names(out / 'romfs_programs/0.img'))
        self.assertEqual((self.out() / f'v{VER}/ExeFS/main').read_bytes(), b'switch 2 s2new')
        n = self.open(); app, base, vers, _ = pack_nup.scan(n, 0)
        self.assertEqual((app, sorted(vers)), (S1, [VER - 1, VER]))
        pack_nup.pack_version(n, vers[VER - 1], base, app, self.out() / 's1', say=lambda s: None)
        self.assertEqual(self.names(self.out() / 's1/romfs_programs/1.img'), {'System', 'System/RegionLangMask.txt'})   # the Switch 2 program's base: it has no update of VER − 1 or lower

    def test_one_switch_2_program_alone(self):   # the layout of a NUP whose packer laid the add-on over the Switch 2 program's RomFS itself: one base, program index 1, DLC from its NACP
        tree = {'exefs': {'main': b'switch 2 code', 'main.npdm': npdm(S2)}, 'romfs': {'data/merged': b'm'}}
        write_nup(self.path, [(0, S2, 0, tree, program_nacp()), (2, S1 + 0x1001, 0, {'romfs': {'data/upgrade': b'u'}}, b'')])
        n = self.open(); app, base, vers, dlc = pack_nup.scan(n)
        self.assertEqual((app, n.application, n.siblings, sorted(dlc)), (S2, S1, {}, [S1 + 0x1001]))
        (self.out() / 'romfs_programs').mkdir(parents=True); (self.out() / 'romfs_programs/0.img').write_bytes(b'stale')
        pack_nup.pack_version(n, base, base, app, self.out(), say=lambda s: None)
        self.assertFalse((self.out() / 'romfs_programs').exists())   # a sibling of an earlier pack goes

    def test_switch_2_program_without_nacp_uses_switch_1_addon_base(self):
        # No NACP (e.g. a Switch 2 Edition standalone update NUP with its Switch 1 upgrade add-on): accept Switch 1 add-ons in the counterpart's range, while still refusing unrelated or mixed add-ons and respecting an explicit NACP.
        s2_prog = S1 + (3 << 56)
        tree = {'exefs': {'main': b'switch 2 code', 'main.npdm': npdm(s2_prog)}, 'romfs': {'data/main': b'm'}}
        write_nup(self.path, [(1, s2_prog, VER, tree, b''), (2, S1 + 0x1001, 0, {'romfs': {'data/upgrade': b'u'}}, b'')], update_flags=pack_nup.STANDALONE)
        n = self.open(); app, base, vers, dlc = pack_nup.scan(n)
        self.assertEqual((app, base, sorted(vers), n.aoc_base, sorted(dlc)), (s2_prog, None, [VER], S1 + 0x1000, [S1 + 0x1001]))
        pack_nup.pack_dlc(n, app, dlc, self.out() / 'aoc', say=lambda s: None)
        self.assertIn('data/upgrade', self.names(self.out() / 'aoc/1.img'))
        # Native Switch 2 add-ons without a NACP still index from the Switch 2 application's own base.
        write_nup(self.path, [(1, s2_prog, VER, tree, b''), (2, s2_prog + 0x1002, 0, {'romfs': {'data/s2dlc': b'd'}}, b'')], update_flags=pack_nup.STANDALONE)
        n = self.open(); app, _, _, dlc = pack_nup.scan(n)
        self.assertEqual((n.aoc_base, sorted(dlc)), (s2_prog + 0x1000, [s2_prog + 0x1002]))
        # Foreign Switch 1 add-ons, mixed Switch 1/Switch 2 add-ons, or an explicit NACP disagreeing with the add-on stay refused.
        for label, pkgs in (
            ('foreign s1', [(1, s2_prog, VER, tree, b''), (2, S1 + 0x5001, 0, {'romfs': {'a': b'a'}}, b'')]),
            ('mixed s1 and s2', [(1, s2_prog, VER, tree, b''), (2, S1 + 0x1001, 0, {'romfs': {'a': b'a'}}, b''), (2, s2_prog + 0x1002, 0, {'romfs': {'b': b'b'}}, b'')]),
            ('explicit nacp', [(1, s2_prog, VER, tree, program_nacp(owner=s2_prog, aoc=s2_prog + 0x1000)), (2, S1 + 0x1001, 0, {'romfs': {'a': b'a'}}, b'')]),
        ):
            with self.subTest(case=label):
                write_nup(self.path, pkgs, update_flags=pack_nup.STANDALONE)
                with pack_nup.Game(self.path) as n, self.assertRaisesRegex(pack_nup.Error, 'is not a DLC of'): pack_nup.scan(n)

    def test_sidecar_cleanup_and_sibling_pruning_happen_only_on_success(self):
        write_nup(self.path, edition())
        n = self.open(); app, base, _, _ = pack_nup.scan(n)
        out = self.out()
        # Seed offline HTML through the real NSP helper and extract.key.
        repo = self.dir / 'repo'; (repo / 'dm/tools/nx_extract').mkdir(parents=True)
        (repo / 'dm/tools/nx_extract/Program.cs').write_text('// stub\n')
        (repo / 'dm/tools/nx_extract/nx_extract.csproj').write_text('<Project/>\n')
        base_nsp = self.dir / 'base.nsp'; base_nsp.write_bytes(b'nsp')
        def fake_nx(cmd, log, **kw):
            target = Path(cmd[4]); (target / 'html0').mkdir(parents=True); (target / 'html0/page.html').write_text('nsp page')
        out.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(nsp, 'run', fake_nx), mock.patch.object(nsp, 'PROGRAM_INDEX', 0), mock.patch.object(nsp, 'ALLOW_DAMAGED', False):
            nsp.extract_html(self.dir / 'nx_extract', self.dir / 'prod.keys', out, base_nsp, None, self.dir, app, repo)
        (out / 'extract.key').write_text('nsp-key\n')
        progs = out / 'romfs_programs'; progs.mkdir()
        (progs / '9.img').write_bytes(b'stale sibling')
        (progs / 'stray_dir').mkdir(); (progs / 'stray_dir/junk').write_text('junk')
        (progs / '0.img.stale').write_text('unrelated suffix')
        (progs / '0.img.formats').write_text('0 0\n')
        outside = self.dir / 'outside'; outside.mkdir(); (outside / 'keep.txt').write_text('do not delete')
        (progs / 'link_out').symlink_to(outside)

        # Preflight rejection keeps the original key and all sidecars intact.
        with self.assertRaises(pack_nup.Error):
            pack_nup.pack_version(n, base, base, app + 0x2000, out, say=lambda s: None)
        self.assertTrue((out / 'extract.key').is_file())
        self.assertTrue((out / 'html/html0/page.html').is_file())
        self.assertTrue((out / 'html.key').is_file())
        self.assertTrue((progs / '9.img').is_file())

        # Forced last-output failure (control) clears extract.key but leaves old sidecars intact until retry succeeds.
        with mock.patch.object(pack_nup, 'control', side_effect=OSError('disk full')), self.assertRaises(OSError):
            pack_nup.pack_version(n, base, base, app, out, say=lambda s: None)
        self.assertFalse((out / 'extract.key').exists())
        self.assertTrue((out / 'html/html0/page.html').is_file())
        self.assertTrue((out / 'html.key').is_file())
        self.assertTrue((progs / '9.img').is_file())

        # Successful retry removes NSP HTML/key and obsolete/stray romfs_programs entries while keeping valid sibling image + stamps and link target.
        pack_nup.pack_version(n, base, base, app, out, say=lambda s: None)
        self.assertFalse((out / 'html').exists())
        self.assertFalse((out / 'html.key').exists())
        self.assertEqual({p.name for p in progs.iterdir()}, {'0.img', '0.img.inputs.json', '0.img.formats'})
        self.assertEqual((outside / 'keep.txt').read_text(), 'do not delete')

        # Repeat NUP-to-NUP preserves valid siblings and reuses unchanged images.
        before = (progs / '0.img').stat().st_mtime_ns
        how = pack_nup.pack_version(n, base, base, app, out, say=lambda s: None)
        self.assertEqual(how, 'kept')
        self.assertEqual({p.name for p in progs.iterdir()}, {'0.img', '0.img.inputs.json', '0.img.formats'})
        self.assertEqual((progs / '0.img').stat().st_mtime_ns, before)

    def test_refusals(self):
        other = edition(nacp=program_nacp(owner=0x0100F00000020000))
        two = edition() + [(0, S2, 0, {'exefs': {'main': b'x', 'main.npdm': npdm(S2)}, 'romfs': {'a': b'a'}}, b'')]
        dlc = edition(nacp=program_nacp(aoc=S1 + 0x5000))
        for packages, error in ((other, 'packages of different applications'), (two, '2 base packages of program 0400F00000010001'), (dlc, 'is not a DLC of 0100F00000010000')):
            with self.subTest(error=error):
                write_nup(self.path, packages)
                with pack_nup.Game(self.path) as n, self.assertRaisesRegex(pack_nup.Error, error): pack_nup.scan(n)

    def test_same_family_multi_program_collection_defaults_to_program_zero(self):
        # A multi-title collection NUP (all programs under the same base ID, e.g. ACA NEOGEO SELECTION Vol.9: programs 0, 1, 6)
        # defaults to program 0 (the launcher), leaves sibling_romfs empty (each program is packed as its own executable), and exposes
        # sibling indices (including program 6) for build_ipa_from_nsp.py's provisional discovery.
        c0, c1, c6 = 0x01008E3025222000, 0x01008E3025222001, 0x01008E3025222006
        write_nup(self.path, [
            (0, c0, 0, {'exefs': version(tid=c0)['exefs'], 'romfs': {'menu.bin': b'launcher'}}, META),
            (0, c1, 0, {'exefs': version(tid=c1)['exefs'], 'romfs': {'g1.bin': b'game1'}}, b''),
            (0, c6, 0, {'exefs': version(tid=c6)['exefs'], 'romfs': {'g6.bin': b'magician-lord'}}, b''),
        ])
        n = self.open()
        app, base, vers, dlc = pack_nup.scan(n)
        self.assertEqual((app, n.application, n.multi_program, sorted(n.siblings), vers, dlc), (c0, c0, True, [1, 6], {}, {}))
        self.assertEqual(pack_nup.sibling_romfs(n, base), {})
        discovered = nsp.discover_sibling_programs({'nup': n}, c0, base, None, None, None, self.dir / 'list.log', {})
        self.assertEqual(discovered, {
            1: {'tid': c1, 'in_base': True, 'in_update': False},
            6: {'tid': c6, 'in_base': True, 'in_update': False},
        })
        out = self.dir / 'out_coll'
        pack_nup.pack_version(n, base, base, app, out, say=lambda s: None)
        self.assertFalse((out / pack_nup.PROGRAMS).exists())
        # Explicit --program 6 selects Magician Lord cleanly.
        app6, base6, _, _ = pack_nup.scan(self.open(), 6)
        self.assertEqual(app6, c6)
        self.assertEqual(base6.title_id, c6)

    def test_program_of_starts_the_build_in_that_program(self):   # Super Mario Party Jamboree's cartridge: Jamboree TV (the Switch 2 program) names program 0, which starts first
        write_nup(self.path, edition())
        def load(tid):
            if tid == f'{S2:016X}': return mock.Mock(get=lambda k, d='': f'{S1:016X}' if k == 'program_of' else d)
            raise SystemExit(f'no profile {tid}')
        with mock.patch.object(nsp.gamemod, 'load', side_effect=load):
            got, fam = nsp.scan_nup([self.path]); self.addCleanup(fam['nup'].close)
            self.assertEqual((got, sorted(fam['nup'].siblings)), (S1, [1]))
            got, fam = nsp.scan_nup([self.path], None, 1); self.addCleanup(fam['nup'].close)
            self.assertEqual(got, S2)   # --program still picks either
            got, fam = nsp.scan_nup([self.path], S2); self.addCleanup(fam['nup'].close)
            self.assertEqual(got, S2)   # explicit --title-id for the Switch 2 program stays on S2 instead of flipping to S1 and failing
            got, fam = nsp.scan_nup([self.path], S1); self.addCleanup(fam['nup'].close)
            self.assertEqual(got, S1)
        with mock.patch.object(nsp.gamemod, 'load', side_effect=SystemExit('no profile')):
            got, fam = nsp.scan_nup([self.path]); self.addCleanup(fam['nup'].close)
            self.assertEqual(got, S2)   # without the key (Super Mario Bros. Wonder) the Switch 2 program, as before

    @staticmethod
    def jamboree_profiles(tid):   # the profiles of a game that starts in its Switch 1 program and packs the Switch 2 one beside it (Super Mario Party Jamboree)
        keys = {f'{S1:016X}': {'programs': f'1={S2:016X}'}, f'{S2:016X}': {'program_of': f'{S1:016X}'}}
        if tid not in keys: raise SystemExit(f'no profile {tid}')
        return mock.Mock(get=lambda k, d='': keys[tid].get(k, d))

    def test_program_packed_into_the_app_gets_no_copy_beside_the_other(self):   # each program of the app has its own RomFS; DM_PROGRAMS resolves sibling MountRom
        write_nup(self.path, edition())
        with mock.patch.object(nsp.gamemod, 'load', side_effect=self.jamboree_profiles), mock.patch.object(nsp, 'PROG', mock.Mock()):
            for program, packed_with, app, apart, own in ((None, None, S1, {1}, 400 + 2), (1, S1, S2, {0}, 3)):
                with self.subTest(program=program):
                    got, fam = nsp.scan_nup([self.path], None, program, packed_with); n = fam['nup']; self.addCleanup(n.close)
                    self.assertEqual((got, n.apart, pack_nup.romfs_bytes(n, fam['base'], fam['base'])), (app, apart, own))
                    d = nsp.extract_nup(self.dir / f'ex{program}', 'v0', fam['base'], fam['base'], got, n)
                    self.assertFalse((d / pack_nup.PROGRAMS).exists())
            got, fam = nsp.scan_nup([self.path], None, 1); n = fam['nup']; self.addCleanup(n.close)   # the Switch 2 program packed alone, for bring-up: the copy stays
            self.assertEqual(n.apart, set())
            self.assertTrue((nsp.extract_nup(self.dir / 'alone', 'v0', fam['base'], fam['base'], got, n) / 'romfs_programs/0.img').is_file())

    def test_app_takes_the_switch_2_programs_name_and_icon(self):   # the Switch 2 home menu shows the Switch 2 program's; the bundle ID stays program 0's
        write_nup(self.path, edition(nacp=program_nacp() + tlv([(pack_nup.T_ICON, b'\xff\xd8 s2 icon')])))
        with mock.patch.object(nsp.gamemod, 'load', side_effect=self.jamboree_profiles), mock.patch.object(nsp, 'nacp', nacp, create=True):   # main imports nacp
            got, fam = nsp.scan_nup([self.path]); self.addCleanup(fam['nup'].close)
            d = nsp.edition_control(self.dir / 'w1', got, fam)
            self.assertEqual((nacp.name(d / 'control.nacp'), (d / 'icon.jpg').read_bytes()), ('Test Game S2', b'\xff\xd8 s2 icon'))
            self.assertEqual(nsp.extracted_app_name('', '', self.dir, self.dir, '', d), 'Test Game S2')
            self.assertEqual(nsp.extracted_app_name('Mine', '', self.dir, self.dir, '', d), 'Mine')   # --app-name still wins
        write_nup(self.path, edition())   # no icon of its own: the application's
        with mock.patch.object(nsp.gamemod, 'load', side_effect=self.jamboree_profiles):
            got, fam = nsp.scan_nup([self.path]); self.addCleanup(fam['nup'].close)
            d = nsp.edition_control(self.dir / 'w2', got, fam)
            self.assertEqual((nacp.name(d / 'control.nacp'), (d / 'icon.jpg').read_bytes()), ('Test Game S2', b'\xff\xd8 icon'))
        # An S2 update with no metadata of its own falls back to S2's base NACP (not S1's), and still gets the application icon fallback.
        write_nup(self.path, edition(s2_updates=[(VER, 's2upd')]))
        with mock.patch.object(nsp.gamemod, 'load', side_effect=self.jamboree_profiles):
            got, fam = nsp.scan_nup([self.path]); self.addCleanup(fam['nup'].close)
            d = nsp.edition_control(self.dir / 'w2u', got, fam)
            self.assertEqual((nacp.name(d / 'control.nacp'), (d / 'icon.jpg').read_bytes()), ('Test Game S2', b'\xff\xd8 icon'))
        # If S2 has no NACP anywhere (e.g. a standalone S2 package without NACP), never fall back to program 0's Switch 1 NACP.
        with mock.patch.object(nsp.gamemod, 'load', side_effect=self.jamboree_profiles):
            got, fam = nsp.scan_nup([self.path]); n = fam['nup']; self.addCleanup(n.close)
            empty_s2 = mock.Mock(meta=lambda **kw: {})
            n.siblings[1] = (S2, None, {VER: empty_s2})
            self.assertIsNone(nsp.edition_control(self.dir / 'w_nonacp', got, fam))
        with mock.patch.object(nsp.gamemod, 'load', side_effect=SystemExit('no profile')):   # without the profile's programs (Super Mario Bros. Wonder): nothing
            got, fam = nsp.scan_nup([self.path], None, 0); self.addCleanup(fam['nup'].close)
            self.assertIsNone(nsp.edition_control(self.dir / 'w3', got, fam))

    def test_script_reads_the_program_and_its_siblings(self):   # --program, --title-id (the program's or the application's), the survey's manifest, the disk estimate, the format check
        write_nup(self.path, edition(s1_updates=[(VER, 's1new')]))
        for program, want, app in ((None, S2, S2), (0, S1, S1), (None, S1, S2)):
            with self.subTest(program=program, want=want):
                got, fam = nsp.scan_nup([self.path], want, program); self.addCleanup(fam['nup'].close)
                self.assertEqual(got, app)
        with self.assertRaisesRegex(nsp.BuildError, 'no game'): nsp.scan_nup([self.path], 0x0100F00000020000)
        got, fam = nsp.scan_nup([self.path]); n = fam['nup']; self.addCleanup(n.close)
        out = self.dir / 'survey'
        self.assertEqual(nsp.survey_nup(n, fam['base'], fam['base'], out), 2)
        rows = (out / 'romfs_manifest.tsv').read_text().splitlines()[1:]
        self.assertIn(f'/System/RegionLangMask.txt\t3\t{b"own".hex()}', rows)   # its own file wins over the other program's of that path
        self.assertIn(f'/data/s1\t400\t{(b"data" * 8).hex()}\tprogram:0', rows)
        self.assertEqual(pack_nup.romfs_bytes(n, fam['base'], fam['base']), 3 + 400 + 2)
        with mock.patch.object(nsp, 'PROG', mock.Mock()):
            d = nsp.extract_nup(self.dir / 'ex', 'v0', fam['base'], fam['base'], got, n)
            self.assertTrue((d / 'romfs_programs/0.img').is_file())
            bad = edition(); bad[0][3]['romfs']['data/x.zs'] = b'\0' * 64
            write_nup(self.path, bad); got, fam = nsp.scan_nup([self.path]); self.addCleanup(fam['nup'].close)
            nsp.extract_nup(self.dir / 'ex', 'v0', fam['base'], fam['base'], got, fam['nup'])
            with mock.patch.object(nsp, 'ALLOW_DAMAGED', False), self.assertRaisesRegex(nsp.BuildError, r'v0 program 0: 1 file'): nsp.check_formats({'v0': d})

    def test_provisional_romfs_marker_stays_in_packed_program(self):   # issue #3289: a sibling program's larger RomFS stays in the combined inventory, never becomes romfs_marker
        for case, own_romfs, program, want_marker, want_n, want_bytes in (
            ('small own file vs large sibling', {'dummy.bin': b'12345'}, None, 'dummy.bin', 2, 5 + 800),
            ('empty own RomFS vs large sibling', {}, None, '', 1, 800),
            ('path collision keeps own row eligible', {'System/RegionLangMask.txt': b'own'}, None, 'System/RegionLangMask.txt', 2, 3 + 800),
            ('program 0 selected picks its own largest file', {'dummy.bin': b'12345'}, 0, 'sound/jp.pck', 2, 5 + 800),
        ):
            with self.subTest(case=case):
                s1 = {'exefs': {'main': b'switch 1 code', 'main.npdm': npdm(S1)},
                      'romfs': {'sound/jp.pck': b'AKPK' + b'x' * 796, **({'System/RegionLangMask.txt': b's1'} if 'System/RegionLangMask.txt' in own_romfs else {})}}
                s2 = {'exefs': {'main': b'switch 2 code', 'main.npdm': npdm(S2)}, 'romfs': own_romfs}
                write_nup(self.path, [(0, S1, 0, s1, META), (0, S2, 0, s2, program_nacp())])
                got, fam = nsp.scan_nup([self.path], program=program); self.addCleanup(fam['nup'].close)
                survey_out = self.dir / f'survey_{case.split()[0]}'
                self.assertEqual(nsp.survey_nup(fam['nup'], fam['base'], fam['base'], survey_out), want_n)
                facts = profile_guess.facts_of(survey_out / 'ExeFS', survey_out / 'romfs_manifest.tsv')
                self.assertEqual((facts['romfs']['n'], facts['romfs']['bytes']), (want_n, want_bytes))
                self.assertEqual(facts['romfs']['mags']['Wwise pck'], 1)
                self.assertEqual(facts['romfs']['biggest'][1], want_marker)
                facts['mods'] = {'main': {'bid': '00' * 16}}
                pdir = self.dir / f'profile_{case.split()[0]}'
                with mock.patch.object(nsp, 'pg', profile_guess, create=True), \
                     mock.patch.object(profile_guess, 'guess', return_value={'modules': ('main', '')}), mock.patch.object(nsp, 'say'):
                    nsp.write_profile(pdir, got, {'F': facts, 'name': 'Test', 'survey': 'survey.md', 'version': 'v0', 'display': '2.0.0'})
                marker = next(line.partition('\t')[2] for line in (pdir / 'game.tsv').read_text().splitlines() if line.startswith('romfs_marker\t'))
                self.assertEqual(marker, want_marker)
                ex_dir = self.dir / f'ex_{case.split()[0]}'
                pack_nup.pack_version(fam['nup'], fam['base'], fam['base'], got, ex_dir, say=lambda s: None)
                self.assertTrue((romfs.Path(ex_dir / 'RomFS.img') / marker).exists())

    def test_preflight_nup_romfs_bytes_reused_for_progress(self):
        write_nup(self.path, edition(s1_updates=[(VER, 's1new')]))
        got, fam = nsp.scan_nup([self.path]); n = fam['nup']; self.addCleanup(n.close)
        real_romfs_bytes, calls, stages = pack_nup.romfs_bytes, [], []
        def counting_bytes(nup_obj, k, base):
            val = real_romfs_bytes(nup_obj, k, base)
            calls.append((k.name, val))
            return val
        class Stop(Exception): pass
        prog = mock.Mock(stage=mock.Mock(side_effect=lambda title, **kw: stages.append((title, kw.get('total')))))
        args = nsp.parse_args([str(self.path), '--platform', 'mac'])
        prof = mock.Mock(id=f'{S2:016X}', builds=lambda: {'v0': {}}, versions=lambda: ['v0'],
                         shader_versions=lambda: ['v0'],
                         words=lambda k, d='': ['main'] if k == 'modules' else [],
                         get=lambda k, d='': 'Game.ipa' if k == 'ipa' else d,
                         table=lambda n: self.dir / 'missing.tsv')
        gm = mock.Mock(load=lambda tid: prof if tid == f'{S2:016X}' else None, by_title=lambda *a, **k: prof, by_build=lambda *a, **k: None)
        with mock.patch.dict(sys.modules, {'game': gm}), mock.patch.object(nsp, 'gamemod', gm), \
             mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'WORK_DIR', ''), \
             mock.patch.object(nsp, 'PROD_KEYS', ''), mock.patch.object(nsp, 'apple_silicon', return_value=True), \
             mock.patch.object(nsp, 'check_prereqs'), mock.patch.object(nsp, 'free_gb', return_value=100.0), \
             mock.patch.object(nsp, 'find_nx_extract', return_value=Path('/bin/true')), \
             mock.patch.object(pack_nup, 'romfs_bytes', side_effect=counting_bytes), \
             mock.patch.object(nsp, 'PROG', prog), mock.patch.object(nsp, 'check_formats', side_effect=Stop()), \
             mock.patch.object(nsp, 'say'), mock.patch.object(nsp, 'ask', side_effect=AssertionError('asked')):
            with self.assertRaises(Stop): nsp.main(args)
        self.assertEqual(calls, [(fam['base'].name, 3 + 400 + 2)])   # combined multi-program size computed once
        self.assertEqual(stages, [('unpack v0', 3 + 400 + 2)])

    def test_reused_provisional_profile_reconciles_stale_sibling_marker(self):
        # Retrying a multi-program NUP with a provisional profile created before 2cc4cda2 must replace
        # the stale sibling romfs_marker while preserving hand-edited settings and comments.
        import game as gamemod
        for case, own_romfs, want_marker in (
            ('small own file replaces stale sibling marker', {'dummy.bin': b'12345'}, 'dummy.bin'),
            ('empty own RomFS clears stale sibling marker', {}, ''),
            ('valid hand-edited marker stays untouched', {'dummy.bin': b'12345', 'keep.dat': b'1'}, 'keep.dat'),
        ):
            with self.subTest(case=case):
                s1 = {'exefs': {'main': b'switch 1 code', 'main.npdm': npdm(S1)}, 'romfs': {'sound/jp.pck': b'AKPK' + b'x' * 796}}
                s2 = {'exefs': {'main': b'switch 2 code', 'main.npdm': npdm(S2)}, 'romfs': own_romfs}
                write_nup(self.path, [(0, S1, 0, s1, META), (0, S2, 0, s2, program_nacp())])
                got, fam = nsp.scan_nup([self.path]); self.addCleanup(fam['nup'].close)
                ex_dir = self.dir / f'ex_retry_{case.split()[0]}'
                pack_nup.pack_version(fam['nup'], fam['base'], fam['base'], got, ex_dir, say=lambda s: None)
                pdir = self.dir / f'prof_retry_{case.split()[0]}' / f'{got:016X}'
                pdir.mkdir(parents=True)
                initial_marker = 'keep.dat' if want_marker == 'keep.dat' else 'sound/jp.pck'
                (pdir / 'game.tsv').write_text(
                    f'# hand-edited provisional profile\n'
                    f'title_id\t{got:016X}\n'
                    f'modules\tmain\n'
                    f'romfs_marker\t{initial_marker}\n'
                    f'# user custom tuning\n'
                    f'mem_reserve\t0x12340000\n',
                    encoding='utf-8',
                )
                g = gamemod.Game(pdir)
                with mock.patch.object(nsp, 'say'):
                    g2 = nsp.reconcile_provisional_marker(g, nsp.rfs.source(ex_dir))
                self.assertEqual(g2.get('romfs_marker'), want_marker)
                self.assertEqual(g2.get('mem_reserve'), '0x12340000')
                text = (pdir / 'game.tsv').read_text(encoding='utf-8')
                self.assertIn('# hand-edited provisional profile', text)
                self.assertIn('# user custom tuning', text)
                self.assertTrue((romfs.Path(ex_dir / 'RomFS.img') / want_marker).exists())


class StandaloneCLI(Base):
    def test_default_and_explicit_versions_and_missing_base(self):
        write_nup(self.path, [(1, TID, VER, version(), META),
                              (1, TID, VER + 1, version(main=b'newest'), b'')], update_flags=pack_nup.STANDALONE)
        work = self.dir / 'cli'
        cmd = [sys.executable, str(REPO / 'scripts/pack_nup.py'), str(self.path), '--work-dir', str(work)]
        for args, ver, main in (([], VER + 1, b'newest'), (['--version', str(VER)], VER, b'code')):
            r = subprocess.run(cmd + args, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual((work / f'extract/v{ver}/ExeFS/main').read_bytes(), main)
            self.assertIn(pack_nup.NO_BASE, r.stdout)
        r = subprocess.run(cmd + ['--version', '0'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn('no base game (version 0)', r.stderr)
        self.assertNotIn('Traceback', r.stderr)
        self.assertFalse((work / 'extract/v0').exists())


class ExternalDlc(Base):
    def setUp(self):
        super().setUp()
        self.source = self.dir / 'player-dlc'; self.source.mkdir()
        self.work = self.dir / 'build'
        self.romfs = self.dir / 'dlc-romfs'; self.romfs.mkdir()
        self.marker = self.romfs / 'marker'

    def image(self, name, content):
        self.marker.write_bytes(content)
        img = self.source / name
        romfs_image.pack(self.romfs, img)
        return img

    def test_rebuild_uses_only_current_selected_images(self):
        old = self.open()
        app, _, _, dlc = pack_nup.scan(old)
        cached = self.work / 'aoc'
        pack_nup.pack_dlc(old, app, dlc, cached, say=lambda _: None)   # a stamped image from a previous pack
        (cached / '4.img').write_bytes((cached / '1.img').read_bytes())   # an earlier NSP extraction had only a directory-wide key
        (self.work / 'aoc.key').write_text('previous extraction')
        one = self.image('1.img', b'original')
        two = self.image('2.IMG', b'other')
        (self.source / '._1.img').write_bytes(b'AppleDouble')

        staged = nsp.stage_external_dlc(self.work, self.source)
        assert staged is not None
        self.assertEqual(sorted(p.name for p in staged.iterdir()), ['1.img', '2.img'])
        self.assertEqual((staged / '1.img').read_bytes(), one.read_bytes())
        self.assertEqual((staged / '2.img').read_bytes(), two.read_bytes())
        with mock.patch.object(nsp.shutil, 'copyfile', side_effect=AssertionError('copied unchanged DLC')):
            self.assertEqual(nsp.stage_external_dlc(self.work, self.source), staged)

        before = one.stat()
        self.image(one.name, b'replaced')
        os.utime(one, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(one.stat().st_size, before.st_size)
        self.assertEqual(nsp.stage_external_dlc(self.work, self.source), staged)
        self.assertEqual(nsp.rfs.Path(staged / '1.img/marker').read_bytes(), b'replaced')
        two.unlink()
        self.assertEqual(nsp.stage_external_dlc(self.work, self.source), staged)
        self.assertEqual(sorted(p.name for p in staged.iterdir()), ['1.img'])
        self.assertEqual((staged / '1.img').read_bytes(), one.read_bytes())
        self.assertEqual(nsp.rfs.Path(staged / '1.img/marker').read_bytes(), b'replaced')

        nsp.rmtree(staged.parent)   # a front end can discard the stage after a successful build
        self.assertEqual(nsp.stage_external_dlc(self.work, self.source), staged)
        self.assertEqual(nsp.rfs.Path(staged / '1.img/marker').read_bytes(), b'replaced')
        one.unlink()
        self.assertIsNone(nsp.stage_external_dlc(self.work, self.source))
        self.assertEqual(list(staged.iterdir()), [])
        self.assertEqual(sorted(p.name for p in cached.iterdir()), ['1.img', '1.img.inputs.json', '4.img'])

    def test_invalid_image_keeps_the_previous_stage(self):
        one = self.image('1.img', b'original')
        staged = nsp.stage_external_dlc(self.work, self.source)
        assert staged is not None
        before = one.read_bytes()
        self.image(one.name, b'replaced')
        broken = self.source / '2.img'; broken.write_bytes(b'not a RomFS image')
        with self.assertRaisesRegex(nsp.BuildError, r'invalid RomFS image .*2\.img'):
            nsp.stage_external_dlc(self.work, self.source)
        self.assertEqual(list(staged.iterdir()), [staged / '1.img'])
        self.assertEqual((staged / '1.img').read_bytes(), before)
        self.assertFalse(staged.parent.with_suffix('.partial').exists())
        broken.unlink()
        self.assertEqual(nsp.stage_external_dlc(self.work, self.source), staged)
        self.assertEqual((staged / '1.img').read_bytes(), one.read_bytes())

    def test_invalid_index_is_rejected(self):
        img = self.image('2001.img', b'dlc')
        with self.assertRaisesRegex(nsp.BuildError, r'indices 1 to 2000: .*2001\.img'):
            nsp.stage_external_dlc(self.work, self.source)
        self.assertTrue(img.is_file())

    def test_option_requires_a_nup_without_embedded_dlc(self):
        for target in (self.source, self.path):
            with self.subTest(target=target), self.assertRaisesRegex(nsp.BuildError, 'requires a NUP without embedded DLC'):
                nsp.main(nsp.parse_args([str(target), '--aoc-dir', str(self.source)]))


class Main(Base):
    def test_aoc_dir_supplies_the_builds_dlc(self):
        write_nup(self.path, [(0, TID, 0, version(), META), (1, TID, VER, version(), b'')])
        romfs = self.dir / 'dlc-romfs'; romfs.mkdir()
        (romfs / 'marker').touch()
        source = self.dir / 'aoc'; source.mkdir()
        romfs_image.pack(romfs, source / '1.img')
        work = self.dir / f'{TID:016X}_build'
        stale = work / 'aoc'; stale.mkdir(parents=True)
        romfs_image.pack(romfs, stale / '2.img')
        from game import Game
        game = Game(REPO / 'dm/games' / f'{TID:016X}')
        sources = {'graphics': ('gl', 'test'), 'gl_capture': (False, ''), 'gl_fixed': (False, '')}
        with mock.patch.object(nsp, 'check_prereqs'), mock.patch.object(nsp, 'check_versions_aarch64'), \
             mock.patch.object(nsp, 'build_mismatch', return_value=[]), mock.patch.object(nsp, 'build_sources', return_value=sources), \
             mock.patch.object(nsp, 'rewrite', return_value=game), mock.patch.object(nsp, 'chain_header'), \
             mock.patch.object(nsp, 'say'), mock.patch.object(nsp, 'build_gl_shaders', side_effect=Stop) as shaders:
            for extra, expected in ((['--aoc-dir', str(source)], [work / 'external-dlc/aoc/1.img']), ([], [])):
                with self.subTest(extra=extra), self.assertRaises(Stop):
                    nsp.main(nsp.parse_args([str(self.path)] + extra))
                self.assertEqual(len(shaders.call_args.args[2]), 2)
                self.assertEqual(shaders.call_args.kwargs['dlc_roms'], expected)

    def test_app_version_from_a_nup_when_only_the_update_is_extracted(self):
        tid, ver = 0x0400486024DEC000, 131072
        from game import Game
        row = Game(REPO / 'dm/games' / f'{tid:016X}').builds()[f'v{ver}']
        update = version(tid=tid)
        for module, bid in row.items():
            if module != 'display': update['exefs'][module] = b'NSO0' + bytes(0x3c) + bytes.fromhex(bid)
        npdm64 = bytearray(update['exefs']['main.npdm']); npdm64[0xc] = 1
        update['exefs']['main.npdm'] = bytes(npdm64)
        label = tlv([(pack_nup.T_DISPLAY, b'v1.1.1')])
        base_label = tlv([(pack_nup.T_DISPLAY, b'1.0.0')])
        update_nacp = tlv([(pack_nup.T_NACP, control_nacp('Test Game', '', '2.3.4'))])
        sources = {'graphics': ('gl', 'test'), 'gl_capture': (False, '')}
        registered = row['display']
        for expected, display, base_meta, update_meta in (('1.1.1', '?', base_label, label), ('1.0', '?', base_label, b''),
                                                          ('1.2.3', '?', META, label), ('1.1.1', registered, META, label),
                                                          ('1.1.1', registered, b'', b''), ('2.3.4', registered, META, label + update_nacp)):
            with self.subTest(expected=expected, display=display):
                write_nup(self.path, [(0, tid, 0, version(tid=tid), base_meta), (1, tid, ver, update, update_meta)])
                with mock.patch.object(Game, 'builds', return_value={f'v{ver}': {**row, 'display': display}}), \
                     mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'WORK_DIR', ''), \
                     mock.patch.object(nsp, 'check_prereqs'), mock.patch.object(nsp, 'build_sources', return_value=sources), \
                     mock.patch.object(nsp, 'say'), mock.patch.object(nsp, 'say_game', side_effect=Stop) as app:
                    with self.assertRaises(Stop): nsp.main(nsp.parse_args([str(self.path), '--platform', 'ios']))
                self.assertEqual(app.call_args.args[2], expected)
                self.assertFalse((self.dir / f'{tid:016X}_build/extract/v0').exists())

    def run_main(self, target, *, extract=False, package=None):
        seen, said = {}, []
        def stop(env, *a):
            seen.update(env)
            if not extract: raise Stop()
        with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'WORK_DIR', ''), mock.patch.object(nsp, 'PROD_KEYS', ''), \
             mock.patch.object(nsp, 'check_prereqs', side_effect=stop), mock.patch.object(nsp, 'say', side_effect=said.append), \
             mock.patch.object(nsp, 'check_versions_aarch64', side_effect=Stop), \
             mock.patch.object(nsp, 'ask', side_effect=AssertionError('asked for something')), mock.patch.object(nsp, 'package_reader', side_effect=AssertionError('read a package')):
            with self.assertRaises(Stop): nsp.main(nsp.parse_args([str(target)] + (['--package', package] if package else [])))
        return Path(seen['DM_ROOT']), said

    def test_needs_no_keys_and_builds_beside_the_nup(self):
        for target in (self.dir, self.path):
            work, said = self.run_main(target)
            self.assertEqual(work, self.dir / f'{TID:016X}_build')
            self.assertTrue(any(s.startswith('a NUP: game.nup') for s in said), said)

    def test_standalone_update_reaches_extraction_without_a_base(self):
        write_nup(self.path, [(1, TID, VER, version(), META)], update_flags=pack_nup.STANDALONE)
        for target in (self.dir, self.path):
            work, said = self.run_main(target, extract=True)
            self.assertFalse((work / 'extract/v0').exists())
            self.assertEqual((work / f'extract/v{VER}/ExeFS/main').read_bytes(), b'code')
            self.assertEqual(nacp.name(work / f'extract/v{VER}/control.nacp'), 'Test Game')
            self.assertFalse(any(s.startswith('base:') for s in said))
            self.assertIn(pack_nup.NO_BASE, said)
            with self.assertRaisesRegex(nsp.BuildError, 'version to pack .* is not in the folder'):
                self.run_main(target, package='v0')

    def test_both_forms_of_no_base_pack_alike(self):   # Wonder generates shader tables from the registered update alone
        tid, ver = 0x010015100B514000, 327680
        for packages, flags in (([(1, tid, ver, version(tid=tid), META)], pack_nup.STANDALONE), ([(0, 0, 0, {'exefs': {}}, META), (1, tid, ver, version(tid=tid), b'')], 0)):
            with self.subTest(flags=flags):
                write_nup(self.path, packages, update_flags=flags)
                work, said = self.run_main(self.path, extract=True)
                self.assertFalse((work / 'extract/v0').exists())
                self.assertEqual((work / f'extract/v{ver}/ExeFS/main').read_bytes(), b'code')
                self.assertEqual(nacp.name(work / f'extract/v{ver}/control.nacp'), 'Test Game')
                self.assertIn(f'game profile: {tid:016X}', said)
                self.assertFalse(any('from a profile derived from it' in s for s in said), said)
                self.assertIn(pack_nup.NO_BASE, said)

    def test_a_version_it_cannot_pack_is_a_red_line(self):   # through cli(): the disk check reads the RomFS folder before any extraction
        exefs_only = {'exefs': version()['exefs']}
        for packages, flags, package in (([(1, TID, VER, exefs_only, b'')], pack_nup.STANDALONE, None),   # the only update
                                         ([(1, TID, VER - 1, version(), b''), (1, TID, VER, exefs_only, b'')], pack_nup.STANDALONE, None),   # the newest, picked by default
                                         ([(0, TID, 0, exefs_only, b''), (1, TID, VER, version(), b'')], 0, 'v0')):   # a base with code and no RomFS
            with self.subTest(flags=flags, package=package):
                write_nup(self.path, packages, update_flags=flags)
                argv = [str(self.path)] + (['--package', package] if package else [])
                with mock.patch.object(nsp, 'find_repo', return_value=REPO), mock.patch.object(nsp, 'WORK_DIR', ''), mock.patch.object(nsp, 'PROD_KEYS', ''), \
                     mock.patch.object(nsp, 'check_prereqs'), mock.patch.object(nsp, 'say'), mock.patch.object(nsp.PROG, 'say') as red:
                    self.assertEqual(nsp.cli(argv), 1)
                self.assertRegex(red.call_args.args[0], r'^\[RED\] .*no romfs/')


class WriterErrors(Base):
    def test_copy_failure_closes_mmap_and_preserves_original_error(self):
        tree = {
            'exefs': {'main': b'code', 'main.npdm': npdm(TID)},
            'romfs': {'stored.bin': b'short-stored-entry', 'compressed.bin': b'zstd-entry-' * 40},
        }
        write_nup(self.path, [(0, TID, 0, tree, META)])

        class EnospcSink:
            def write(self, data):
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

        for member, expected_codec in ((b'stored.bin', 0), (b'compressed.bin', 1)):
            with self.subTest(member=member):
                holder = {}
                with self.assertRaises(OSError) as ctx:
                    with pack_nup.Nup(self.path) as n:
                        holder['n'] = n
                        idx = n.child(n.packages[0].romfs, member)
                        self.assertIsNotNone(idx)
                        self.assertEqual(n.files[idx][5], expected_codec)
                        n.copy(idx, EnospcSink())
                self.assertEqual(ctx.exception.errno, errno.ENOSPC)
                self.assertTrue(holder['n'].mm.closed)

        # Corrupted zstd payload also closes the mapping and propagates pack_nup.Error (not BufferError)
        raw = bytearray(self.path.read_bytes())
        with pack_nup.Nup(self.path) as n:
            idx = n.child(n.packages[0].romfs, b'compressed.bin')
            eoff = n.files[idx][3]
        raw[eoff:eoff + 4] = b'\xff\xff\xff\xff'
        bad_nup = self.dir / 'bad_zstd.nup'
        bad_nup.write_bytes(raw)
        holder = {}
        with self.assertRaises(pack_nup.Error):
            with pack_nup.Nup(bad_nup) as n:
                holder['n'] = n
                n.copy(idx, EnospcSink())
        self.assertTrue(holder['n'].mm.closed)

    def test_top_level_pack_enospc_preserves_previous_image_and_reports_oserror(self):
        # First pack a finished image
        v1 = {'exefs': {'main': b'code', 'main.npdm': npdm(TID)}, 'romfs': {'stored.bin': b'first-image', 'z.bin': b'a' * 300}}
        v2 = {'exefs': {'main': b'code', 'main.npdm': npdm(TID)}, 'romfs': {'stored.bin': b'second-image', 'z.bin': b'b' * 300}}
        write_nup(self.path, [(0, TID, 0, v1, META)])
        work = self.dir / 'work'
        with mock.patch.object(sys, 'argv', ['pack_nup.py', str(self.path), '--work-dir', str(work)]):
            pack_nup.main()
        img = work / 'extract/v0/RomFS.img'
        previous = img.read_bytes()

        # Replace NUP with updated RomFS and fail writing RomFS.img.part with ENOSPC
        write_nup(self.path, [(0, TID, 0, v2, META)])
        real_open = open

        class FailingWriter:
            def __init__(self, f):
                self._f = f
                self._writes = 0
            def write(self, data):
                self._writes += 1
                if self._writes >= 2:
                    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
                return self._f.write(data)
            def __enter__(self): return self
            def __exit__(self, *a): return self._f.__exit__(*a)
            def __getattr__(self, name): return getattr(self._f, name)

        def patched_open(file, mode='r', *a, **kw):
            f = real_open(file, mode, *a, **kw)
            if 'w' in mode and os.fspath(file).endswith('RomFS.img.part'):
                return FailingWriter(f)
            return f

        with mock.patch.object(romfs_image, 'open', side_effect=patched_open, create=True), \
             mock.patch.object(sys, 'argv', ['pack_nup.py', str(self.path), '--work-dir', str(work)]):
            with self.assertRaises(SystemExit) as ctx:
                pack_nup.main()
        self.assertIn('[RED]', str(ctx.exception))
        self.assertIn(os.strerror(errno.ENOSPC), str(ctx.exception))
        self.assertEqual(img.read_bytes(), previous)
        self.assertFalse(Path(str(img) + '.part').exists())


class Verify(Base):
    def test_clean_container_succeeds_and_writes_nothing(self):
        with pack_nup.Nup(self.path) as n:
            nfiles = len(n.files)
        before = sorted(p.name for p in self.dir.iterdir())
        work = self.dir / 'should_not_exist'
        r = subprocess.run([sys.executable, str(REPO / 'scripts/pack_nup.py'), str(self.path), '--verify', '--work-dir', str(work)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stderr, '')
        self.assertIn(f'all {nfiles} files match their size and SHA-256', r.stdout)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), before)
        self.assertFalse(work.exists())

    def test_damaged_entries_are_all_reported_and_exit_one(self):
        tree = {
            'exefs': {'main': b'code', 'main.npdm': npdm(TID)},
            'romfs': {'stored.bin': b'short-stored-entry', 'compressed.bin': b'zstd-entry-' * 40, 'healthy.bin': b'intact', 'empty.bin': b''},
        }
        write_nup(self.path, [(0, TID, 0, tree, META)])
        with pack_nup.Nup(self.path) as n:
            total = len(n.files)
            stored = n.child(n.packages[0].romfs, b'stored.bin')
            comp = n.child(n.packages[0].romfs, b'compressed.bin')
            assert stored is not None and comp is not None
            self.assertEqual((n.files[stored][5], n.files[comp][5]), (0, 1))
            stored_off, comp_off = n.files[stored][3], n.files[comp][3]
        raw = bytearray(self.path.read_bytes())
        raw[stored_off] ^= 0xFF
        raw[comp_off:comp_off + 4] = b'\xff\xff\xff\xff'
        self.path.write_bytes(raw)

        said = []
        with pack_nup.Nup(self.path) as n:
            self.assertEqual(pack_nup.verify(n, say=said.append), 2)
        self.assertEqual(len(said), 2, said)
        self.assertTrue(any('[RED]' in s and 'stored.bin' in s for s in said), said)
        self.assertTrue(any('[RED]' in s and 'compressed.bin' in s for s in said), said)
        self.assertFalse(any('healthy.bin' in s for s in said), said)

        work = self.dir / 'should_not_exist'
        r = subprocess.run([sys.executable, str(REPO / 'scripts/pack_nup.py'), str(self.path), '--verify', '--work-dir', str(work)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn('stored.bin', r.stdout)
        self.assertIn('compressed.bin', r.stdout)
        self.assertNotIn('healthy.bin', r.stdout)
        self.assertIn(f'[RED] 2 of {total} files are damaged', r.stderr)
        self.assertNotIn('Traceback', r.stderr)
        self.assertFalse(work.exists())

    def test_missing_zstd_guard(self):
        said = []
        with pack_nup.Nup(self.path) as n, mock.patch.object(pack_nup, 'zstd', None):
            with self.assertRaisesRegex(pack_nup.Error, 'zstd module'):
                pack_nup.verify(n, say=said.append)
        self.assertEqual(said, [])

        raw_only = self.dir / 'raw.nup'
        write_nup(raw_only, [(0, TID, 0, {'exefs': {'main': b'code'}, 'romfs': {'a': b'raw'}}, b'')])
        with pack_nup.Nup(raw_only) as n, mock.patch.object(pack_nup, 'zstd', None):
            self.assertEqual(pack_nup.verify(n, say=said.append), 0)
        self.assertEqual(said, [])

    def test_pack_reusable_skips_entries_enumeration(self):
        img = self.dir / 'out/RomFS.img'
        with pack_nup.Nup(self.path) as n:
            d = n.packages[:1]
            with mock.patch.object(pack_nup, 'entries', wraps=pack_nup.entries) as spy:
                self.assertEqual(pack_nup.pack(d, img, say=lambda _: None), 'packed')
                self.assertEqual(spy.call_count, 1)

                # Cache hit returns 'kept' without enumerating the container tree.
                spy.reset_mock()
                self.assertEqual(pack_nup.pack(d, img, say=lambda _: None), 'kept')
                self.assertEqual(spy.call_count, 0)

                # Stale stamp with intact image enumerates once and verifies in place.
                Path(str(img) + '.inputs.json').write_text('{"source": "stale", "image": []}\n')
                spy.reset_mock()
                self.assertEqual(pack_nup.pack(d, img, say=lambda _: None), 'verified')
                self.assertEqual(spy.call_count, 1)


if __name__ == '__main__':
    unittest.main()
