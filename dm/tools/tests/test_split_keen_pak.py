"""shader_split: the Keen PakFileDevice ('KPKl' / 'bKPK') aPLib archive reader (Darksiders Warmastered Edition's
embedded /linkedresourcespakfile in main holds 77 BNSH engine shaders in 4 KiB aPLib-compressed blocks).
"""
import struct
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools/fuzz'))
import fuzz_shader_split as fz
ss = fz.ss


def aplib_compress_literals_and_rle(data):
    """Minimal valid aPLib encoder: literal bytes plus aPLib short/gamma/4-bit matches to exercise every decoder branch."""
    if not data:
        return b''
    out = bytearray([data[0]])

    def enc_gamma(v):
        s = bin(v)[3:]
        r = []
        for j, ch in enumerate(s):
            r.append(int(ch))
            r.append(1 if j + 1 < len(s) else 0)
        return r

    # Build token list (bits, bytes) so bit tag bytes are inserted exactly when bitcount hits 0
    tokens = []
    i = 1
    n = len(data)
    last_offs = 0
    lwm = 0
    while i < n:
        # Exercise zero-byte 4-bit opcode (111 + 0000)
        if data[i] == 0:
            tokens.append(([1, 1, 1, 0, 0, 0, 0], b''))
            i += 1
            lwm = 0
            continue
        # Exercise gamma match (10 + gamma(offs) + gamma(len)) for runs of >= 4 matching a previous offset
        if i >= 4 and data[i:i + 4] == data[i - 4:i]:
            run = 4
            while i + run < n and data[i + run] == data[i - 4 + run] and run < 64:
                run += 1
            if lwm == 0 and last_offs == 4:
                # repeat-offset path (lwm == 0, offs == 2 -> reuse r0)
                tokens.append(([1, 0] + enc_gamma(2) + enc_gamma(run), b''))
            else:
                # offs = 4 (< 128 => decoder adds 2 to length), high byte = 0 => encoded offs = 3 if lwm==0 else 2
                tokens.append(([1, 0] + enc_gamma(3 if lwm == 0 else 2) + enc_gamma(run - 2), bytes([4])))
                last_offs = 4
            i += run
            lwm = 1
            continue
        # Exercise short match (110) for 2-byte match at offset 1..15
        if i >= 2 and i + 2 <= n and data[i:i + 2] == data[i - 2:i]:
            tokens.append(([1, 1, 0], bytes([(2 << 1) | 0])))
            last_offs = 2
            i += 2
            lwm = 1
            continue
        # Literal byte (0 + byte)
        tokens.append(([0], bytes([data[i]])))
        i += 1
        lwm = 0
    # End marker: short match with offset 0 (110 + 0x00)
    tokens.append(([1, 1, 0], b'\x00'))

    # Interleave tag bytes whenever the decoder needs a new tag byte
    tag_idx = -1
    tag_val = 0
    bitcount = 0
    for t_bits, t_bytes in tokens:
        # In aPLib, gamma matches with an offset byte read it between gamma(hi) and gamma(len)
        if len(t_bits) > 2 and t_bits[:2] == [1, 0] and len(t_bytes) == 1:
            prefix, suffix = t_bits[:4], t_bits[4:]
            for b in prefix:
                if bitcount == 0:
                    tag_idx = len(out); out.append(0); tag_val = 0; bitcount = 8
                tag_val = (tag_val << 1) | b
                bitcount -= 1
                if bitcount == 0:
                    out[tag_idx] = tag_val
            out.extend(t_bytes)
            for b in suffix:
                if bitcount == 0:
                    tag_idx = len(out); out.append(0); tag_val = 0; bitcount = 8
                tag_val = (tag_val << 1) | b
                bitcount -= 1
                if bitcount == 0:
                    out[tag_idx] = tag_val
        else:
            for b in t_bits:
                if bitcount == 0:
                    tag_idx = len(out); out.append(0); tag_val = 0; bitcount = 8
                tag_val = (tag_val << 1) | b
                bitcount -= 1
                if bitcount == 0:
                    out[tag_idx] = tag_val
            out.extend(t_bytes)
    if bitcount > 0:
        out[tag_idx] = (tag_val << bitcount) & 0xff
    return bytes(out)


def make_kpk(entries, *, magic=b'KPKl', align=16, chunk_size=4096):
    """Build a KPKl / bKPK archive from [(raw_bytes, compressed_bool), ...]."""
    order = '<' if magic == b'KPKl' else '>'
    body = bytearray(0x20)
    dir_entries = []
    for i, (raw, comp) in enumerate(entries):
        while len(body) % align:
            body.append(0)
        off_units = len(body) // align
        dir_entries.append((0x1000 + i, off_units))
        if not comp:
            body.extend(struct.pack(order + 'II', len(raw), 0))
            body.extend(raw)
        else:
            blks = [aplib_compress_literals_and_rle(raw[j:j + chunk_size]) for j in range(0, len(raw), chunk_size)]
            body.extend(struct.pack(order + 'II', len(raw), len(blks)))
            for b in blks:
                body.extend(struct.pack(order + 'I', len(b)))
            for b in blks:
                body.extend(b)
    dir_off = len(body)
    body.extend(struct.pack(order + 'I', len(dir_entries)))
    for h, off_u in dir_entries:
        body.extend(struct.pack(order + 'II', h, off_u))
    struct.pack_into(order + '4sIIIQQ', body, 0, magic, 0, align, chunk_size, dir_off, 0)
    return bytes(body)


BNSH = fz.bnsh()


class KeenPakTests(unittest.TestCase):
    def test_aplib_roundtrip(self):
        sample = b'BNSH\x00\x00\x00\x00ABCDABCDABCD' + bytes(64) + b'XYZXY' + b'\x34\x12\x76\x98' * 8
        comp = aplib_compress_literals_and_rle(sample)
        self.assertEqual(ss.aplib_decompress(comp, len(sample)), sample)

    def test_aplib_rejects_truncation_and_overflow(self):
        with self.assertRaises(ValueError):
            ss.aplib_decompress(b'', 16)
        with self.assertRaises(ValueError):
            ss.aplib_decompress(b'A\x00', 16)   # truncated literal
        comp = aplib_compress_literals_and_rle(b'hello world' * 4)
        with self.assertRaises(ValueError):
            ss.aplib_decompress(comp, 4)        # exceeds max_out

    def test_embedded_kpkl_and_string_literal_skipped(self):
        pak = make_kpk([(BNSH, True), (b'names_table', False)])
        # Prepend a false-positive 'KPKl\0' string literal as in main .rodata
        blob = b'\x00PAKl\x00KPKl\x00bKPK\x00' + bytes(32) + pak + b'\x00' * 16
        found = ss.keen_pak_shaders(blob, 'main')
        self.assertEqual(len(found), 2)
        self.assertEqual({s for _, s, _, _ in found}, {'vs', 'ps'})
        self.assertTrue(all('#KPK@' in w and '#BNSH@0x0' in w for w, *_ in found))

    def test_big_endian_bkpk_and_romfs_dispatch(self):
        pak = make_kpk([(BNSH, True)], magic=b'bKPK')
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'shaders.pak'
            p.write_bytes(pak)
            rel, keys, pairs, trees = ss.scan_file_in((str(p), 'shaders.pak'))
            self.assertEqual((rel, len(keys), len(pairs), trees), ('shaders.pak', 2, 1, {}))
            self.assertEqual({v[1] for v in keys.values()}, {'vs', 'ps'})


if __name__ == '__main__':
    unittest.main()
