"""Pak v9's frozen memory image and optional legacy index, using synthetic files only."""
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

REPO = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(REPO / 'dm/gfx/tools'), str(Path(__file__).parent)]
import uepak
import test_uepak_iostore as iostore
from test_uepak_v8 import entry, pak as pak8
from test_uepak_key import aes_encrypt

ss = iostore.ss


def frozen_pak(path, files, key=None, mount='../../../', method='Zlib', compress=None):
    """Build a UE4 memory image with holes in both sparse maps and backward string pointers.
    files = [(path, raw bytes, compress)]; file data has serialized headers, never frozen headers."""
    body, index, labels = bytearray(), bytearray(88), {}
    comp_fn = compress or zlib.compress

    def alloc(data):
        index.extend(bytes(-len(index) % 8))
        at = len(index); index.extend(data)
        return at
    def ptr(at, target):
        struct.pack_into('<q', index, at, ((target - at) << 1) | 1)
    def array(at, target, n):
        ptr(at, target); struct.pack_into('<ii', index, at + 8, n, n)
    def string(at, text):
        raw = (text + '\0').encode('utf-16-le')
        array(at, alloc(raw), len(raw) // 2)
    def sparse(at, stride, count):
        # Slot 0 is free and deliberately contains invalid pointers and indices.
        target = alloc(bytes([255]) * stride + bytes(stride * count))
        array(at, target, count + 1)
        bits = alloc(struct.pack('<I', ((1 << count) - 1) << 1))
        ptr(at + 16, bits)
        struct.pack_into('<iiii', index, at + 24, count + 1, 32, 0, 1)
        return [target + stride * (i + 1) for i in range(count)]

    string(0, mount)
    entries = alloc(bytes(80 * len(files))); array(16, entries, len(files))
    directories = {}
    for i, (name, data, comp) in enumerate(files):
        off, blocks = len(body), []
        chunks = [comp_fn(data[j:j + 64]) for j in range(0, len(data), 64)] if comp else []
        cur = 53 + (4 + 16 * len(chunks) if comp else 0)
        for chunk in chunks: blocks.append((cur, cur + len(chunk))); cur += len(chunk)
        stored = b''.join(chunks) if comp else data
        body.extend(entry(off, len(stored), len(data), int(comp), blocks, 64 if comp else 0) + stored)
        at = entries + i * 80
        struct.pack_into('<qqq', index, at, off, len(stored), len(data))
        if blocks: array(at + 48, alloc(b''.join(struct.pack('<qq', *b) for b in blocks)), len(blocks))
        struct.pack_into('<IiB', index, at + 64, 64 if comp else 0, int(comp), 0)
        dn, fn = name.rsplit('/', 1)
        directories.setdefault(dn + '/', []).append((fn, i))
    for at, (dn, names) in zip(sparse(32, 80, len(directories)), directories.items()):
        string(at, dn)
        # Allocate names first to force signed backward pointer displacements.
        strings = [alloc((fn + '\0').encode('utf-16-le')) for fn, _ in names]
        for item, text, (fn, i) in zip(sparse(at + 16, 32, len(names)), strings, names):
            array(item, text, len((fn + '\0').encode('utf-16-le')) // 2)
            struct.pack_into('<i', index, item + 16, i)
            labels[dn + fn] = item
    raw = bytes(index)
    encoded = aes_encrypt(key, raw + bytes(-len(raw) % 16)) if key else raw
    names = method.encode('ascii').ljust(32, b'\0') + bytes(32 * 4)
    footer = bytes(16) + bytes([bool(key)]) + struct.pack('<IIQQ', uepak.PAK_MAGIC, 9, len(body), len(raw)) + bytes(20) + b'\1' + names
    path.write_bytes(body + encoded + footer)
    return raw, labels


def shader_record():
    code = ss.GFX_MAGIC + bytes(0x7c)
    ctl = bytearray(0x880)
    ctl[:4] = ss.CTL_MAGIC
    struct.pack_into('<I', ctl, 0x704, len(code))
    return b'LSLGSP' + struct.pack('<I', len(code)) + code + struct.pack('<I', len(ctl)) + ctl


class Version9(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.p = Path(self.tmp.name) / 'pakchunk0-Switch.pak'
        self.data = b'LSLG' + bytes(range(256)) * 3
        self.files = [('Game/Content/\u706b.uexp', self.data, True), ('Engine/Config/a.ini', b'[x]\n', False)]
        self.index, self.labels = frozen_pak(self.p, self.files)

    def test_footer(self):
        with self.p.open('rb') as f:
            enc, _, _, methods, ver = uepak.footer(f)
            self.assertTrue(uepak.frozen_index(f, ver))
        self.assertEqual((enc, ver, methods), (0, 9, ['Zlib', '', '', '', '']))

    def test_sparse_maps_utf16_and_multiblock_files(self):
        p = uepak.Pak(str(self.p)); self.addCleanup(p.f.close)
        self.assertEqual(p.mount, '../../../')
        self.assertEqual(set(p.files), {f[0] for f in self.files})
        for name, data, _ in self.files: self.assertEqual(p.read(name), data)
        self.assertTrue(uepak.inline_shaders(str(self.p)))
        self.assertEqual(uepak.unreal_paks(self.tmp.name, inline=True), [str(self.p)])

    def test_nonfrozen_v9_still_uses_serialized_entries(self):
        pak8(self.p, self.files)
        data = bytearray(self.p.read_bytes())
        struct.pack_into('<I', data, len(data) - 200, 9)
        data[-160:-160] = b'\0'
        self.p.write_bytes(data)
        p = uepak.Pak(str(self.p)); self.addCleanup(p.f.close)
        for name, raw, _ in self.files: self.assertEqual(p.read(name), raw)

    def test_bad_frozen_flag_and_wrong_footer_layout(self):
        original = self.p.read_bytes()
        for pos, value in ((len(original) - 161, 2), (len(original) - 201, 8)):
            with self.subTest(pos=pos):
                data = bytearray(original); data[pos] = value; self.p.write_bytes(data)
                with self.p.open('rb') as f, self.assertRaises(ValueError): uepak.footer(f)

    def test_damaged_pointer_array_bitmap_and_file_reference(self):
        changes = [(0, '<q', 0), (0, '<q', (len(self.index) << 2) | 1), (24, '<i', -1), (56, '<i', 0),
                   (self.labels[self.files[0][0]] + 16, '<i', 500)]
        for at, fmt, value in changes:
            with self.subTest(at=at, value=value):
                data = bytearray(self.index); struct.pack_into(fmt, data, at, value)
                with self.assertRaises(ValueError): uepak.frozen_pak_index(data, ['Zlib'], 'synthetic index')

    def test_shader_archive_and_audio_classification(self):
        frozen_pak(self.p, [('Engine/ShaderArchive-Global.ushaderbytecode', b'library', False)])
        self.assertIs(uepak.inline_shaders(str(self.p)), False)
        frozen_pak(self.p, [('Stream/demo.awb', b'audio', False)])
        self.assertIsNone(uepak.inline_shaders(str(self.p)))
        self.assertEqual(uepak.unreal_paks(self.tmp.name, inline=False), [])

    def test_inline_iostore_without_a_global_cache_name(self):
        frozen_pak(self.p, [])
        record = shader_record()
        chunk = iostore.chunk_id(1, uepak.IO_EXPORT_BUNDLE_427)
        toc = iostore.container(self.p.parent, self.p.with_suffix('.utoc').name,
                                [(chunk, struct.pack('<I', len(record)) + record)], version=2)
        self.addCleanup(ss._PAKS.pop, str(toc), None)
        jobs, _ = ss.ue_legacy_jobs([(str(p), p.name) for p in (self.p, toc)])
        self.assertEqual(jobs, [(str(toc), toc.name, (ss.UE_IO, (0,)))])
        _, shaders, _, _ = ss.scan_file(jobs[0])
        self.assertEqual([s[1] for s in shaders.values()], ['ps'])

    def test_unscheduled_ue_containers_are_skipped_without_reading_whole(self):
        # Non-inline UE games keep multi-GB .ucas and .pak files out of ue_legacy_jobs; scan_file must skip them instead of reading them whole.
        record = shader_record()
        frozen_pak(self.p, [('Game/ShaderArchive-Global.ushaderbytecode', record, False)])
        toc = iostore.container(self.p.parent, self.p.with_suffix('.utoc').name,
                                [(iostore.chunk_id(1, uepak.IO_EXPORT_BUNDLE_427), record)], version=2)
        ucas = toc.with_suffix('.ucas')
        part = toc.with_name(toc.stem + '_s1.ucas')
        part.write_bytes(record)
        for path in (self.p, toc, ucas, part):
            with self.subTest(path=path.name):
                _, shaders, _, _ = ss.scan_file((str(path), path.name))
                self.assertEqual(shaders, {})

    def test_mixed_pak_supplies_both_shader_sources(self):
        cache = 'Engine/GlobalShaderCache-GLSL_SWITCH.bin'
        archive = 'ShaderArchive-Game.ushaderbytecode'
        record = shader_record()
        frozen_pak(self.p, [(cache, struct.pack('<I', len(record)) + record, True),
                            (f'Game/{archive}', iostore.IoStore.decoded_archive([(record, 3)]), True)])
        self.addCleanup(ss._PAKS.pop, str(self.p), None)
        self.assertEqual(uepak.unreal_paks(self.tmp.name, inline=True), [str(self.p)])
        self.assertEqual(uepak.unreal_paks(self.tmp.name, inline=False), [str(self.p)])
        jobs, _ = ss.ue_legacy_jobs([(str(self.p), self.p.name)])
        self.assertEqual(jobs, [(str(self.p), self.p.name, (ss.UE_LEGACY, (cache,)))])
        _, shaders, _, _ = ss.scan_file(jobs[0])
        self.assertEqual([s[1] for s in shaders.values()], ['ps'])
        work, out = self.p.parent / 'work', self.p.parent / 'ue_shaders'
        listing, need_oodle = uepak.job(self.tmp.name, 'unused-main', str(work))
        self.assertEqual(([entry['name'] for entry in listing], need_oodle), ([archive], 0))
        self.assertEqual(uepak.finish(str(work), str(out)), [archive])
        self.assertEqual([s[1] for s in ss.ue_shaders((out / archive).read_bytes(), archive)], ['ps'])

    def test_oodle_compressed_shader_archive_in_pak(self):
        archive = 'ShaderArchive-Game.ushaderbytecode'
        record = shader_record()
        raw_arch = iostore.IoStore.decoded_archive([(record, 3)])
        # Synthetic Oodle block encoding: prepend a 2-byte marker and invert bytes.
        encode = lambda b: b'\x8c\x0a' + bytes(x ^ 0x5a for x in b)
        decode = lambda b, n: bytes(x ^ 0x5a for x in b[2:2 + n])
        frozen_pak(self.p, [(f'Game/Content/{archive}', raw_arch, True)], method='Oodle', compress=encode)
        self.assertTrue(uepak.pak_archives_need_decoder(self.tmp.name))
        work, out = self.p.parent / 'work_oodle', self.p.parent / 'ue_shaders_oodle'
        with self.assertRaisesRegex(ValueError, 'Oodle-compressed in the pak'):
            uepak.job(self.tmp.name, 'unused-main', str(work))
        listing, need_oodle = uepak.job(self.tmp.name, 'unused-main', str(work), decode=decode)
        self.assertEqual(([entry['name'] for entry in listing], need_oodle), ([archive], 0))
        self.assertEqual(uepak.finish(str(work), str(out)), [archive])
        self.assertEqual([s[1] for s in ss.ue_shaders((out / archive).read_bytes(), archive)], ['ps'])

    def test_empty_and_deleted_files(self):
        frozen_pak(self.p, [])
        self.assertIsNone(uepak.inline_shaders(str(self.p)))
        index, _ = frozen_pak(self.p, [('Game/gone.uexp', b'', False)])
        data = bytearray(index)
        entries = 16 + (struct.unpack_from('<q', data, 16)[0] >> 1)
        data[entries + 72] = 2
        self.assertEqual(uepak.frozen_pak_index(data, ['Zlib'], 'index'), ('../../../', {}))

    @unittest.skipUnless(sys.platform == 'darwin', 'CommonCrypto')
    def test_encrypted_index_and_key_search(self):
        key = bytes(range(32))
        frozen_pak(self.p, self.files, key)
        self.assertFalse(uepak.inline_shaders(str(self.p)))
        self.assertEqual(uepak.find_key(b'', 0, 0, str(self.p), first=[bytes(32), key]), key)
        self.assertEqual(uepak.find_key(bytes(64) + key + bytes(64), 0, 160, str(self.p)), key)
        p = uepak.Pak(str(self.p), key); self.addCleanup(p.f.close)
        self.assertEqual(p.read(self.files[0][0]), self.data)
        self.assertTrue(uepak.inline_shaders(str(self.p), key))

    @unittest.skipUnless(sys.platform == 'darwin', 'CommonCrypto')
    def test_encrypted_utf16_mount_is_discovered_by_the_split(self):
        key = bytes(range(32))
        frozen_pak(self.p, self.files[:1], key, mount='/\u30b2\u30fc\u30e0\u3000Data/')
        with patch.object(uepak, 'nso_image', return_value=(bytes(64) + key + bytes(64), 0, 160)):
            jobs, _ = ss.ue_legacy_jobs([(str(self.p), self.p.name)], mains=['main'])
        self.assertEqual(jobs, [(str(self.p), self.p.name, (ss.UE_LEGACY, (self.files[0][0],), key))])


if __name__ == '__main__': unittest.main()
