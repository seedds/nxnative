"""Big Ant Studios BLOB index (data-0.blobset.nx) and shaders.blob chunked-zstd reader."""
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'fuzz'))
import fuzz_shader_split as fixture

ss = fixture.ss


def chunk_zstd(data: bytes, chunk_size: int = 512) -> bytes:
    zstd = ss.zstd_mod()
    out = bytearray()
    for pos in range(0, len(data), chunk_size):
        frame = zstd.compress(data[pos:pos + chunk_size])
        out.extend(struct.pack('<I', 4 + len(frame)))
        out.extend(frame)
    return bytes(out)


def build_shaders_blob(gfx_programs, cs_shaders):
    """Build synthetic Big Ant shaders.blob (main_d, vram_d)."""
    vram = bytearray()
    ctls = bytearray()
    g_entries = bytearray()
    c_entries = bytearray()

    # Layout of main_d:
    # 0x00..0x40: header (+0x28 rel->g_table, +0x2c rel->c_table)
    # g_table: u32 g_count + g_count * 0x80
    # c_table: u32 c_count + c_count * 0x80
    # ctls: concatenated 0x880-byte control sections
    g_at = 0x40
    c_at = g_at + 4 + len(gfx_programs) * 0x80
    ctl_base = c_at + 4 + len(cs_shaders) * 0x80

    for stages in gfx_programs:
        ent = bytearray(0x80)
        struct.pack_into('<I', ent, 0, len(stages))
        ent_pos = g_at + 4 + len(g_entries)
        for s, (ctl, code) in enumerate(stages):
            code_off = len(vram)
            vram.extend(code)
            ctl_at = ctl_base + len(ctls)
            ctls.extend(ctl)
            ctl_rel = ctl_at - (ent_pos + 8 + s * 8)
            struct.pack_into('<Ii', ent, 4 + s * 8, code_off, ctl_rel)
        g_entries.extend(ent)

    for ctl, code in cs_shaders:
        ent = bytearray(0x80)
        ent_pos = c_at + 4 + len(c_entries)
        code_off = len(vram)
        vram.extend(code)
        ctl_at = ctl_base + len(ctls)
        ctls.extend(ctl)
        ctl_rel = ctl_at - (ent_pos + 4)
        struct.pack_into('<Ii', ent, 0, code_off, ctl_rel)
        c_entries.extend(ent)

    hdr = bytearray(0x40)
    struct.pack_into('<I', hdr, 0, 0x1cecf981)
    struct.pack_into('<I', hdr, 4, len(vram))
    struct.pack_into('<i', hdr, 0x28, g_at - 0x28)
    struct.pack_into('<i', hdr, 0x2c, c_at - 0x2c)

    main_d = bytes(hdr) + struct.pack('<I', len(gfx_programs)) + bytes(g_entries) + struct.pack('<I', len(cs_shaders)) + bytes(c_entries) + bytes(ctls)
    return main_d, bytes(vram)


def build_blobset(entries):
    """entries: list of (u64 hash, main_comp, main_decomp, vram_comp, vram_decomp)."""
    out = bytearray(struct.pack('<4sI', b'BLOB', len(entries)))
    for h, *_ in entries:
        out.extend(struct.pack('<Q', h))
    for _, mc, md, vc, vd in entries:
        out.extend(struct.pack('<4I', mc, md, vc, vd))
    return bytes(out)


def make_cs():
    ctl = bytearray(fixture.VS[0])
    code = ss.CS_MAGIC + bytes(0x3c)
    struct.pack_into('<I', ctl, 0x704, len(code))
    return bytes(ctl), code


class BigAntBlobTest(unittest.TestCase):
    def test_blobset_plans_shaders_and_skips_other_chunked_members(self):
        vs, ps, cs = fixture.VS, fixture.PS, make_cs()
        main_d, vram_d = build_shaders_blob([[vs, ps]], [cs])
        main_c = chunk_zstd(main_d, chunk_size=1024)
        vram_c = chunk_zstd(vram_d, chunk_size=1024)
        other_hash = 0x0011223344556677
        other_data = chunk_zstd(b'texture payload' * 200, chunk_size=256)

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / 'data'
            (data_dir / 'e4').mkdir(parents=True)
            (data_dir / '00').mkdir(parents=True)
            sh_path = data_dir / 'e4' / '5e4095ee55f1e2'
            sh_path.write_bytes(main_c + vram_c)
            other_path = data_dir / '00' / '11223344556677'
            other_path.write_bytes(other_data)
            idx_path = data_dir / 'data-0.blobset.nx'
            idx_path.write_bytes(build_blobset([
                (other_hash, len(other_data), len(b'texture payload' * 200), 0, 0),
                (ss.BIGANT_SHADERS_HASH, len(main_c), len(main_d), len(vram_c), len(vram_d)),
            ]))
            files = [
                (str(idx_path), 'data/data-0.blobset.nx'),
                (str(sh_path), 'data/e4/5e4095ee55f1e2'),
                (str(other_path), 'data/00/11223344556677'),
            ]
            heads = {p: Path(p).read_bytes()[:8] for p, _ in files}
            jobs, claimed = ss.bigant_blobset_jobs(files, heads)
            self.assertEqual(claimed, {str(idx_path), str(sh_path), str(other_path)})
            self.assertEqual(len(jobs), 1)
            _, keys, pairs, extra = ss.scan_file(jobs[0])

        self.assertEqual(extra, {})
        self.assertEqual(set(keys), {ss.skey(*vs), ss.skey(*ps), ss.skey(*cs)})
        self.assertIn((ss.skey(*vs), ss.skey(*ps)), pairs)

    def test_unchunk_accepts_raw_and_rejects_corrupt_streams(self):
        raw = b'uncompressed payload'
        self.assertEqual(ss.bigant_unchunk(raw, len(raw), '/test'), raw)
        with self.assertRaises(SystemExit):
            ss.bigant_unchunk(struct.pack('<I', 12) + b'NOPE1234', 100, '/test')
        good = chunk_zstd(b'hello' * 50)
        with self.assertRaises(SystemExit):
            ss.bigant_unchunk(good, len(b'hello' * 50) + 1, '/test')

    def test_missing_or_truncated_shaders_blob_fails(self):
        vs, ps = fixture.VS, fixture.PS
        main_d, vram_d = build_shaders_blob([[vs, ps]], [])
        main_c = chunk_zstd(main_d)
        vram_c = chunk_zstd(vram_d)
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / 'data'
            (data_dir / 'e4').mkdir(parents=True)
            sh_path = data_dir / 'e4' / '5e4095ee55f1e2'
            sh_path.write_bytes((main_c + vram_c)[:-1])
            with self.assertRaises(SystemExit):
                ss.bigant_blob_shaders(str(sh_path), '/data/e4/5e4095ee55f1e2', len(main_c), len(main_d), len(vram_c), len(vram_d))
            sh_path.unlink()
            idx_path = data_dir / 'data-0.blobset.nx'
            idx_path.write_bytes(build_blobset([(ss.BIGANT_SHADERS_HASH, len(main_c), len(main_d), len(vram_c), len(vram_d))]))
            files = [(str(idx_path), 'data/data-0.blobset.nx')]
            heads = {str(idx_path): idx_path.read_bytes()[:8]}
            with self.assertRaises(SystemExit):
                ss.bigant_blobset_jobs(files, heads)


if __name__ == '__main__':
    unittest.main()
