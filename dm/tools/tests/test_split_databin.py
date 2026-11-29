"""shader_split: Team NINJA databin / patchbin archives (Ninja Gaiden Sigma 1/2/3)."""
import os
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
os.environ.setdefault("DM_GAME", "0100E2F014F46000")
sys.path.insert(0, str(ROOT / "dm/gfx/tools"))
import shader_split as ss


def _make_databin(path: Path, chunks: list[bytes | None], pad_to: int = 0) -> None:
    n = len(chunks)
    # idx_off = 0x20: header (0x10 bytes) + ptr table (n * 4 bytes) + entries (0x1c each)
    ptr_base = 0x10
    ent_base = ptr_base + n * 4
    idx = bytearray(ent_base + n * 0x1c)
    struct.pack_into("<4I", idx, 0, n, ent_base, n, 0)
    data = bytearray()
    for i, raw in enumerate(chunks):
        ent_off = ent_base + i * 0x1c
        struct.pack_into("<I", idx, ptr_base + i * 4, ent_off)
        if raw is None:
            struct.pack_into("<4I", idx, ent_off, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0)
            continue
        comp = zlib.compress(raw)
        struct.pack_into("<4I", idx, ent_off, len(data), 0, len(raw), len(comp))
        data += comp
    idx_off = 0x20
    data_off = max(idx_off + len(idx), pad_to)
    hdr = struct.pack("<8I", 1, 0x18, 1, 0, idx_off, len(idx), 0x0A9BFFB9, 0)
    out = bytearray(hdr) + idx + b"\x00" * (data_off - (idx_off + len(idx))) + data
    path.write_bytes(bytes(out))


class DatabinSplitTests(unittest.TestCase):
    def test_databin_and_patchbin_jobs(self):
        with tempfile.TemporaryDirectory() as td:
            p_data = Path(td) / "databin"
            p_patch = Path(td) / "patchbin"
            # Entry 0: dummy, Entry 1: deleted sentinel, Entry 2: zlib payload
            _make_databin(p_data, [b"hello", None, b"world"])
            _make_databin(p_patch, [b"patch"], pad_to=0x10000)

            files = [(str(p_data), "databin/databin"), (str(p_patch), "patchbin/patchbin")]
            jobs, paths = ss.databin_jobs(files, parts=2)
            self.assertEqual(paths, {str(p_data), str(p_patch)})
            self.assertTrue(len(jobs) >= 2)

            seen_blobs = []
            orig_kt = ss.kt_shaders
            try:
                ss.kt_shaders = lambda d, label, out: seen_blobs.append((label, d))
                for p, r, spec in jobs:
                    self.assertEqual(spec[0], ss.TN_DATABIN)
                    out = []
                    ss.databin_shaders(p, r, spec[1], spec[2], out)
            finally:
                ss.kt_shaders = orig_kt

            self.assertEqual(
                sorted(seen_blobs),
                [
                    ("/databin/databin#0", b"hello"),
                    ("/databin/databin#2", b"world"),
                    ("/patchbin/patchbin#0", b"patch"),
                ],
            )


if __name__ == "__main__":
    unittest.main()
