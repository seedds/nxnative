#!/usr/bin/env python3
# Diablo III's console packages (Diablo III: Eternal Collection on the Switch: CPKs/*.cpk and Update/CPKs/*.cpk, 37 files, 16 GB). Not CRI's CPK: the file starts with the u32
# 0xa1b2c3d4 (little-endian; the game's reader, main+0x76088c and main+0x7611b0 in 2.7.7, also takes it byte-swapped) and a version (6 or 7), then bit-packed tables and the data
# in fixed sectors / sub-blocks (version 7: 0x48-byte header with sector size at +0x3c, 0x10000, and sub-block size at +0x40, 0x4000; version 6: 0x40-byte header with the same sizes).
# Compressed packages (flags bit 1) pack their logical byte stream (total_size at +0x08) sequentially across physical sub-blocks starting at data_start (header +0x1c in bytes when
# flags bit 3 is set, as in Update/CPKs/Patch*.cpk, else in sectors). Table 3 (after the file-entry and file-offset tables) stores each physical sub-block's logical byte offset in
# b4-bit MSB-first entries. Each physical sub-block holds sequential 6-byte-headed zlib records {u32 decoded_len, u16 stored_raw} whose decoded lengths add up to the sub-block's
# logical span:
#   - when a compressed stream fills a sub-block, the packer cuts it at the sub-block boundary without BFINAL / Adler-32 (z.eof is False, and the last byte may hold trailing bits
#     past decoded_len, so inflate stops at max_length = decoded_len as main+0x763084 does) and continues the file in a fresh zlib record at the next sub-block;
#   - when bit 15 (0x8000) of stored_raw is set (main+0x762f8c, main+0x7630c0), the stored_raw & 0x7fff bytes are obfuscated with an 8-byte CBC-XOR stream seeded with
#     0x873ae8e53c11d761 (plain[0..7] = cipher[0..7] ^ key; plain[i] = cipher[i] ^ cipher[i - 8]).
# Usage: d3cpk.py <file.cpk> prints the package header and sub-block summary.
from collections import namedtuple
import struct, sys, zlib
sys.path.insert(0, __import__('os').path.join(__import__('os').path.dirname(__file__), '../../tools'))
from romfs import os, open

MAGIC = struct.pack('<I', 0xa1b2c3d4)
MAGIC_BE = MAGIC[::-1]
HEAD_V6 = 0x40
HEAD_V7 = 0x48
XOR_KEY = struct.pack('<Q', 0x873ae8e53c11d761)


class Error(ValueError):
    """A damaged or unsupported Diablo III console package."""


Header = namedtuple(
    'Header',
    'version be total_size flags nfiles n2 data_start b1 b2 b3 b4 sector_size subblock_size head_len t3_off t3_len n_subblocks compressed',
)


def is_d3cpk(head):
    """The file's first 8 bytes are a Diablo III package's: the magic (LE or BE) and version 6 or 7."""
    if len(head) < 8: return False
    if head[:4] == MAGIC: return struct.unpack_from('<I', head, 4)[0] in (6, 7)
    if head[:4] == MAGIC_BE: return struct.unpack_from('>I', head, 4)[0] in (6, 7)
    return False


def unscramble(buf):
    """Invert the 8-byte CBC-XOR stream (main+0x762f8c) seeded with 0x873ae8e53c11d761."""
    n = len(buf)
    if not n: return b''
    pad = (XOR_KEY + buf)[:n]
    return (int.from_bytes(buf, 'little') ^ int.from_bytes(pad, 'little')).to_bytes(n, 'little')


def _unpack_bits(buf, count, width):
    """Unpack count MSB-first width-bit unsigned integers from buf (matches main+0x7618c0)."""
    if not count: return []
    if width == 32: return list(struct.unpack_from(f'>{count}I', buf, 0))
    if width == 16: return list(struct.unpack_from(f'>{count}H', buf, 0))
    if width == 8: return list(buf[:count])
    out = [0] * count
    bp = 0
    for i in range(count):
        val = 0
        rem_bits = width
        while rem_bits > 0:
            byte = buf[bp >> 3]
            avail = 8 - (bp & 7)
            take = rem_bits if rem_bits < avail else avail
            val = (val << take) | ((byte >> (avail - take)) & ((1 << take) - 1))
            bp += take
            rem_bits -= take
        out[i] = val
    return out


def parse_header(head, file_size):
    """Parse a Diablo III v6/v7 package header and validate its table/data bounds against file_size."""
    if len(head) < HEAD_V6 or not is_d3cpk(head): raise Error('not a Diablo III package')
    be = head[:4] == MAGIC_BE
    e = '>' if be else '<'
    _, ver, total_sz, flags, nf, n2, doff, b1, b2, b3, b4, _, _, _ = struct.unpack_from(e + 'IIQIIIIIIIIIII', head, 0)
    if ver == 7:
        if len(head) < HEAD_V7: raise Error('truncated v7 header')
        sec, sub = struct.unpack_from(e + 'II', head, 0x3c)
        head_len = HEAD_V7
    else:
        sec, sub = 0x10000, 0x4000
        head_len = HEAD_V6
    if not sec or not sub: raise Error(f'invalid sector/sub-block size ({sec:#x}/{sub:#x})')
    data_start = doff if (flags & 8) else doff * sec
    if data_start < head_len or data_start > file_size:
        raise Error(f'data start {data_start:#x} outside file ({file_size:#x})')
    compressed = bool(flags & 2)
    if total_sz == 0:
        return Header(ver, be, 0, flags, nf, n2, data_start, b1, b2, b3, b4, sec, sub, head_len, head_len, 0, 0, compressed)
    if compressed:
        n_sub = (file_size - data_start + sub - 1) // sub
        if not 0 < b4 <= 64: raise Error(f'invalid offset bit width {b4}')
        t1_len = ((64 + b1 + b2 + b3) * nf + 7) >> 3
        t2_len = (b4 * n2 + 7) >> 3
        t3_off = head_len + t1_len + t2_len
        t3_len = (b4 * n_sub + 7) >> 3
        if t3_off + t3_len > data_start:
            raise Error(f'sub-block offset table {t3_off:#x}+{t3_len:#x} past data start {data_start:#x}')
    else:
        if data_start + total_sz > file_size:
            raise Error(f'uncompressed data {data_start:#x}+{total_sz:#x} past file ({file_size:#x})')
        n_sub = (total_sz + sub - 1) // sub
        t3_off = t3_len = 0
    return Header(ver, be, total_sz, flags, nf, n2, data_start, b1, b2, b3, b4, sec, sub, head_len, t3_off, t3_len, n_sub, compressed)


def read_subblock_offsets(f, hdr):
    """Return [offset_0, ..., offset_{n_subblocks - 1}, total_size] of logical byte offsets per physical sub-block."""
    if not hdr.n_subblocks: return [0]
    if not hdr.compressed:
        return [min(k * hdr.subblock_size, hdr.total_size) for k in range(hdr.n_subblocks + 1)]
    f.seek(hdr.t3_off)
    t3 = f.read(hdr.t3_len)
    if len(t3) != hdr.t3_len: raise Error(f'short read of sub-block table ({len(t3):#x} of {hdr.t3_len:#x})')
    vals = _unpack_bits(t3, hdr.n_subblocks, hdr.b4)
    vals.append(hdr.total_size)
    prev = 0
    for i, v in enumerate(vals):
        if v < prev or v > hdr.total_size:
            raise Error(f'non-monotonic sub-block offset at #{i}: {v:#x} (prev {prev:#x}, total {hdr.total_size:#x})')
        prev = v
    return vals


def decode_subblock(blk, want, *, be=False):
    """Decode one compressed physical sub-block into want logical bytes (exact match to main+0x762e20..0x763254)."""
    if not want: return b''
    rec_fmt = '>IH' if be else '<IH'
    pos = 0
    out = bytearray()
    limit = len(blk)
    while pos + 6 <= limit and len(out) < want:
        n, st_raw = struct.unpack_from(rec_fmt, blk, pos)
        if not n and not st_raw: break
        scr = bool(st_raw & 0x8000)
        st = st_raw & 0x7fff
        if not n or st < 3 or pos + 6 + st > limit:
            raise Error(f'bad record at sub-block+{pos:#x} (decoded={n:#x}, stored={st_raw:#x}, len={limit:#x})')
        raw = blk[pos + 6:pos + 6 + st]
        if scr: raw = unscramble(raw)
        z = zlib.decompressobj()
        try: x = z.decompress(raw, n)
        except zlib.error as e:
            raise Error(f'zlib error at sub-block+{pos:#x} (decoded={n:#x}, stored={st_raw:#x}): {e}') from None
        if len(x) != n or (z.eof and z.unused_data):
            raise Error(f'record length mismatch at sub-block+{pos:#x} (got {len(x):#x}, want {n:#x}, eof={z.eof}, unused={len(z.unused_data)})')
        out += x
        pos += 6 + st
    if len(out) != want:
        raise Error(f'sub-block decoded {len(out):#x} of {want:#x} bytes')
    return bytes(out)


def iter_subblocks(f, hdr, offsets, start=0, end=None):
    """Yield (subblock_index, logical_offset, decoded_bytes) for sub-blocks in [start, end)."""
    end = hdr.n_subblocks if end is None else min(end, hdr.n_subblocks)
    if start >= end: return
    f.seek(hdr.data_start + start * hdr.subblock_size)
    for k in range(start, end):
        want = offsets[k + 1] - offsets[k]
        blk = f.read(hdr.subblock_size)
        if not want: continue
        if hdr.compressed:
            data = decode_subblock(blk, want, be=hdr.be)
        else:
            if len(blk) < want: raise Error(f'short read at sub-block #{k} ({len(blk):#x} of {want:#x})')
            data = blk[:want]
        yield k, offsets[k], data


if __name__ == '__main__':
    path = sys.argv[1]
    size = os.path.getsize(path)
    with open(path, 'rb') as f:
        hdr = parse_header(f.read(HEAD_V7), size)
        offs = read_subblock_offsets(f, hdr)
    print(f'{path}: v{hdr.version} {"BE" if hdr.be else "LE"} flags={hdr.flags:#x} files={hdr.nfiles} '
          f'data={hdr.data_start:#x} sub={hdr.subblock_size:#x} subblocks={hdr.n_subblocks} total={hdr.total_size:#x}')
    if offs: print(f'  logical range: {offs[0]:#x}..{offs[-1]:#x}')
