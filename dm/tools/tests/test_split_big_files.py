"""shader_split's generic scan of a file above GENERIC_READ_MAX (GitHub issue #3838: an 11 GB ROM2 archive no reader takes was read whole in a worker):
the file is mapped, its embedded signatures are scanned in one chunked pass, a file a reader takes by its header is still read whole,
mappings are closed on return and on error, and every result matches the whole read from a folder and from a RomFS image."""
import gzip
from pathlib import Path
import random
import struct
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

REPO = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(REPO / 'dm/tools/fuzz'), str(REPO / 'dm/tools')]
import fuzz_shader_split as fz   # noqa: E402  (its format builders, and shader_split with a profile)
import romfs   # noqa: E402
import romfs_image   # noqa: E402
ss = fz.ss

LIMIT = 4096


def noise(n, seed): return random.Random(seed).randbytes(n)


class Reads:
    """shader_split's open, noting files read whole and counting chunked read bytes"""
    def __init__(self): self.whole, self.chunked, self.open = [], 0, ss.open
    def __call__(self, path, *args, **kwargs):
        f = self.open(path, *args, **kwargs); read = f.read
        def noted(size=-1):
            data = read(size)
            if size is None or size < 0: self.whole.append(Path(path).name)
            elif size == ss._blob.SCAN_CHUNK: self.chunked += len(data)
            return data
        proxy = MagicMock(wraps=f)
        proxy.read, proxy.__enter__.return_value = noted, proxy
        proxy.__exit__.side_effect = lambda *_: f.close()
        return proxy


class BigFiles(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup); self.dir = Path(temp.name)

    def scan(self, name, data, limit, image=False, chunk=LIMIT):
        """(the scan's result or its red line, whether the file was read whole, chunked bytes read)"""
        files = self.dir / 'files'; files.mkdir(exist_ok=True); path = files / name; path.write_bytes(data)
        if image: romfs_image.pack(files, self.dir / 'RomFS.img'); path = romfs.Path(self.dir / 'RomFS.img') / name
        reads, taken = Reads(), []
        def whole(d, real=ss.whole):
            if not isinstance(d, bytes): taken.append(len(d))
            return real(d)
        with patch.object(ss._blob, 'GENERIC_READ_MAX', limit), patch.object(ss._blob, 'SCAN_CHUNK', chunk), patch.object(ss._scan, 'open', reads), patch.object(ss._comp, 'whole', whole):
            try: result = ss.scan_file_in((str(path), name))
            except SystemExit as e: result = str(e)
        return result, bool(reads.whole or taken), reads.chunked

    def both(self, name, data, chunk=LIMIT):
        self.assertGreater(len(data), LIMIT)
        read, was_read, _ = self.scan(name, data, len(data), chunk=chunk)
        self.assertTrue(was_read)   # at the limit: read, as every file was
        mapped, was_whole, chunked = self.scan(name, data, LIMIT, chunk=chunk)
        self.assertEqual(mapped, read, name)
        img_mapped, img_whole, img_chunked = self.scan(name, data, LIMIT, image=True, chunk=chunk)
        self.assertEqual((img_mapped, img_whole), (read, was_whole), name)
        if not was_whole:
            self.assertEqual(chunked, len(data), name)
            self.assertEqual(img_chunked, len(data), name)
        return mapped, was_whole

    def test_an_unknown_container_is_not_read_whole(self):
        plain = b'ROM2' + noise(1 << 16, 1)
        chance = bytearray(plain)   # 11 GB of compressed data holds each 4-byte magic two or three times
        for at, magic in ((100, b'BAHS'), (5000, ss.MGFX), (9000, ss.GLSLC_MAGIC), (20000, ss.CTL_MAGIC), (25000, b'NXVS')):
            chance[at:at + 4] = magic
        for data in (plain, bytes(chance)):
            self.assertEqual(self.both('data.rom', data), (('data.rom', {}, set(), {}), False))

    def test_shaders_inside_an_unknown_container_are_found_in_its_mapping(self):
        (ctl, code), glslc = fz.VS, fz.glslc([fz.VS])
        nvnsh = ss.NVNSH + b'\1\0' + struct.pack('<I', 0x34 + len(ctl) + len(code)) + bytes(20) + struct.pack('<4I', 0x34, 0x34 + len(ctl), len(code), len(ctl)) + bytes(4) + ctl + code
        nxsh = fz.nxsh(b'NXVS', fz.VS)
        for name, body, shaders in (('GLSLC', glslc, 1), ('BNSH', fz.bnsh(), 2), ('NVNsh', nvnsh, 1), ('NSGZ', fz.nsgz()[0x420:], 2), ('NXSH', nxsh + b'BAHS', 1)):
            with self.subTest(name):
                result, was_whole = self.both('pack.bin', b'ROM2' + noise(10001, 2) + body + noise(3000, 3))
                self.assertEqual((len(result[1]), was_whole), (shaders, False))

    def test_embedded_signatures_straddling_chunk_boundaries_are_found(self):
        (ctl, code), glslc = fz.VS, fz.glslc([fz.VS])
        nvnsh = ss.NVNSH + b'\1\0' + struct.pack('<I', 0x34 + len(ctl) + len(code)) + bytes(20) + struct.pack('<4I', 0x34, 0x34 + len(ctl), len(code), len(ctl)) + bytes(4) + ctl + code
        nxsh = fz.nxsh(b'NXVS', fz.VS)
        for name, body, shaders in (('GLSLC', glslc, 1), ('BNSH', fz.bnsh(), 2), ('NVNsh', nvnsh, 1), ('NSGZ', fz.nsgz()[0x420:], 2), ('NXSH', nxsh + b'BAHS', 1)):
            with self.subTest(name):
                # Place the magic 2 bytes before the chunk boundary so it straddles two chunks.
                prefix = b'ROM2' + noise(LIMIT - 6, 7)
                result, was_whole = self.both('straddle.bin', prefix + body + noise(LIMIT, 8), chunk=LIMIT)
                self.assertEqual((len(result[1]), was_whole), (shaders, False))

    def test_a_format_only_scan_blob_knows_is_read_through_the_mapping(self):
        """Files scan_blob takes by a header scan_file_in does not test: a signature inside brings them there, still mapped"""
        for name, data, shaders in (('BAHS', fz.bahs(), 2), ('RGXD', fz.rgxd().replace(b'\x07gWorld\0', b'\x0fgWorldViewProj\0'), 2), ('TFXO', ss.TFXO + b''.join(fz.VS + fz.PS) + fz.GLSLC, 2), ('NXVS', fz.nxsh(b'NXVS', fz.VS) + b'BAHS', 0)):
            with self.subTest(name):
                data += bytes(max(0, LIMIT + 1 - len(data)))
                result, was_whole = self.both(name.lower() + '.bin', data)
                self.assertFalse(was_whole)
                if shaders: self.assertEqual(len(result[1]), shaders, result)

    def test_a_file_a_reader_takes_by_its_header_is_read_whole(self):
        for name, data, shaders in (('a.arc.gz', gzip.compress(noise(8000, 4) + fz.glslc([fz.VS]), mtime=0), 1),
                                    ('a_empty.gz', gzip.compress(noise(8000, 5), mtime=0), 0),
                                    ('b.pack', fz.sarc([(b'a.szs', fz.yaz0(fz.bnsh()))]), 2), ('c.szs', fz.yaz0(fz.bnsh()), 2),
                                    ('d.bin', fz.mshd() + bytes(LIMIT), None), ('e.pac', ss.PACX402 + noise(8000, 9), None), ('f.bin', b'SHN!' + bytes(8000), None),
                                    ('g.cmp', struct.pack('<I', 9) + ss.ZSTD_MAGIC + noise(8000, 10), None), ('h.pak', b'KPKl' + noise(8000, 11), None)):
            with self.subTest(name):
                result, was_whole = self.both(name, data)
                self.assertTrue(was_whole)
                if shaders is not None: self.assertEqual(len(result[1]), shaders, result)

    def test_every_test_and_signature_of_the_generic_path_brings_a_file_to_scan_blob(self):
        loose = struct.pack('<4I', 0x760, 0x10, 0x80, 0x770) + ss.CTL_MAGIC + bytes(0x75c) + ss.GFX_MAGIC + bytes(0x7c)
        cases = {'loose .nvn': loose, 'SARC with Yaz0': b'SARC' + bytes(64) + b'Yaz0', 'SARC with zstd': b'SARC' + bytes(64) + ss.ZSTD_MAGIC, 'SARC with a control section': b'SARC' + bytes(64) + ss.CTL_MAGIC,
                 'NARC': b'NARC\xfe\xff'}
        cases |= {magic.hex(): magic for magic in (b'MSHD', b'NDSR', b'NDVE', b'ROUL', *ss.PACX4_ROOTS, ss.PACX402, ss.SUMO_MUX, ss.ANVIL_CODE)}
        cases |= {'inside: ' + magic.hex(): b'ROM2' + bytes(99) + magic for magic in (b'BNSH\0\0\0\0', b'BAHS', b'\x91\x68\x86\x19', b'MGFX', b'HNSHV002', b'Ninty_NX' + bytes(8), b'NVNsh\0', b'NSGZ    ')}
        for limit in (LIMIT, 1 << 20):
            for name, data in cases.items():
                with self.subTest(name, limit=limit), patch.object(ss._blob, 'scan_blob') as scan:
                    self.scan('x.bin', data + bytes(LIMIT), limit); scan.assert_called_once()
            for name, data in (('plain', b'ROM2'), ('SARC with nothing packed', b'SARC'), ('NARC of another byte order', b'NARC\0\1'), ('a magic cut short', b'ROM2' + b'BNSH\0\0\1\0')):
                with self.subTest(name, limit=limit), patch.object(ss._blob, 'scan_blob') as scan:
                    self.scan('x.bin', data + bytes(LIMIT), limit); scan.assert_not_called()

        with patch.object(ss._nvn, 'roulibr_table', return_value=True), patch.object(ss._blob, 'scan_blob') as scan:
            self.scan('x.bin', bytes(LIMIT + 1), LIMIT); scan.assert_called_once()

    def test_mapping_is_closed_on_return_and_on_error(self):
        created = []
        real_mmap = romfs.mmap.mmap
        def track_mmap(*args, **kwargs):
            m = real_mmap(*args, **kwargs); created.append(m); return m
        with patch.object(romfs.mmap, 'mmap', side_effect=track_mmap):
            self.scan('plain.rom', b'ROM2' + noise(LIMIT + 100, 12), LIMIT)
            self.scan('bad_bahs.bin', b'BAHS' + bytes(LIMIT + 100), LIMIT)
        self.assertEqual(len(created), 2)
        for m in created:
            self.assertTrue(m.closed)

    def test_an_empty_file(self):
        self.assertEqual(self.scan('empty.bin', b'', 0)[0], ('empty.bin', {}, set(), {}))


if __name__ == '__main__': unittest.main()
