"""Layer 1b MonoGame XNB/LZX decompression and MGFX effect shader reader."""
import re
import struct
import zlib

from decomp import lz4_block
from romfs import open, os
from shader_binary import CTL_MAGIC, GFX_MAGIC, check, red, sph_stage
from split import compression as _comp, glslc as _glslc
from split.compression import NEST, _zlib_header


class LzxError(Exception):
    pass


# MonoGame's compressed XNB (Stardew Valley: 3,535 of its 3,549 .xnb files): ContentManager.cs knows
# ContentCompressedLzx = 0x80 and ContentCompressedLz4 = 0x40 (XNA's LZX flag was 0x40, MonoGame's own writer
# uses these). The LZX is as XMemCompress writes it: a CHMLib-style LZX decoder (jedwing/CHMLib src/lzx.c, from
# cabextract) with a 2^16 window, inside XNB block framing (MonoGame's LzxDecoderStream): each block is two
# bytes, 0xff then the u16be output and input sizes, or the u16be input size with an 0x8000 output. The LZ4 is
# one raw LZ4 block (its Lz4DecoderStream)
LZX_EXTRA = (0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13, 14, 14,
             15, 15, 16, 16, 17, 17, 17, 17, 17, 17, 17, 17, 17, 17, 17, 17, 17, 17)
LZX_BASE = (0, 1, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 256, 384, 512, 768, 1024, 1536, 2048, 3072,
            4096, 6144, 8192, 12288, 16384, 24576, 32768, 49152, 65536, 98304, 131072, 196608, 262144, 393216,
            524288, 655360, 786432, 917504, 1048576, 1179648, 1310720, 1441792, 1572864, 1703936, 1835008, 1966080, 2097152)


def _lzx_table(nsyms, nbits, length):
    """make_decode_table: a huffman lookup table out of canonical code lengths (David Tritscher's, as in cabextract)"""
    table = [0] * ((1 << nbits) + nsyms * 2)
    pos, bit_num, table_mask = 0, 1, 1 << nbits
    bit_mask = table_mask >> 1
    next_symbol = bit_mask
    while bit_num <= nbits:
        for sym in range(nsyms):
            if length[sym] == bit_num:
                leaf = pos
                pos += bit_mask
                if pos > table_mask: raise LzxError('decode table overrun')
                for i in range(leaf, pos): table[i] = sym
        bit_mask >>= 1; bit_num += 1
    if pos != table_mask:
        for sym in range(pos, table_mask): table[sym] = 0
        pos <<= 16; table_mask <<= 16; bit_mask = 1 << 15
        while bit_num <= 16:
            for sym in range(nsyms):
                if length[sym] == bit_num:
                    leaf = pos >> 16
                    for fill in range(bit_num - nbits):
                        if table[leaf] == 0:
                            table[next_symbol << 1] = 0
                            table[(next_symbol << 1) + 1] = 0
                            table[leaf] = next_symbol; next_symbol += 1
                        leaf = table[leaf] << 1
                        if (pos >> (15 - fill)) & 1: leaf += 1
                    table[leaf] = sym
                    pos += bit_mask
                    if pos > table_mask: raise LzxError('decode table overflow')
            bit_mask >>= 1; bit_num += 1
    if pos != table_mask and any(length[:nsyms]): raise LzxError('a bad or incomplete huffman table')
    return table


class LzxState:
    """The decoder state, which lives for the whole XNB: the ring window, the LRU offsets and the block in progress"""
    def __init__(self, window_bits=16):
        self.window_size = 1 << window_bits
        self.window = bytearray(self.window_size)
        self.posn = 0
        self.R0 = self.R1 = self.R2 = 1
        self.main_elements = 256 + ((window_bits << 1) << 3)   # position slots: window<<1
        self.header_read = False
        self.block_type = 0
        self.block_length = 0
        self.block_remaining = 0
        self.intel_filesize = 0
        self.intel_curpos = 0
        self.intel_started = False
        self.frames_read = 0
        self.main_len = bytearray(256 + 50 * 8 + 64)   # + LZX_LENTABLE_SAFETY: deltas are applied to them across blocks
        self.length_len = bytearray(249 + 1 + 64)
        self.main_tbl = self.length_tbl = self.al_tbl = None   # an LZX block can span XNB frames, so the tables persist with the state
        self.al_len = None
        self.d = b''
        self.ip = 0
        self.bb = 0
        self.bl = 0

    def _ensure(self, n):
        while self.bl < n:
            self.bb = (self.bb << 16) | (self.d[self.ip] | (self.d[self.ip + 1] << 8) if self.ip + 1 < len(self.d) else 0)   # a 16-bit overread past the block end is allowed, as in the C code
            self.bl += 16; self.ip += 2

    def _remove(self, n): self.bl -= n; self.bb &= (1 << self.bl) - 1

    def _read(self, n):
        self._ensure(n)
        v = self.bb >> (self.bl - n)
        self._remove(n)
        return v

    def _huffsym(self, table, nbits, maxsyms, lens):
        self._ensure(16)
        i = table[self.bb >> (self.bl - nbits)]
        if i >= maxsyms:
            k = 0
            while True:
                if self.bl - nbits - 1 - k < 0: raise LzxError('a huffman code longer than the bitstream')
                i = (i << 1) | ((self.bb >> (self.bl - nbits - 1 - k)) & 1)
                k += 1
                i = table[i]
                if i < maxsyms: break
        self._remove(lens[i])
        return i

    def _read_lens(self, lens, first, last):
        pre_len = [self._read(4) for _ in range(20)]
        pre = _lzx_table(20, 6, pre_len)
        x = first
        while x < last:
            z = self._huffsym(pre, 6, 20, pre_len)
            if z == 17:
                y = self._read(4) + 4
                while y: lens[x] = 0; x += 1; y -= 1
            elif z == 18:
                y = self._read(5) + 20
                while y: lens[x] = 0; x += 1; y -= 1
            elif z == 19:
                y = self._read(1) + 4
                z = self._huffsym(pre, 6, 20, pre_len)
                z = lens[x] - z
                if z < 0: z += 17
                while y: lens[x] = z; x += 1; y -= 1
            else:
                z = lens[x] - z
                if z < 0: z += 17
                lens[x] = z; x += 1

    def decompress(self, src, outlen):
        self.d, self.ip, self.bb, self.bl = src, 0, 0, 0
        togo = outlen
        if not self.header_read:
            if self._read(1):
                self.intel_filesize = (self._read(16) << 16) | self._read(16)
            self.header_read = True
        while togo > 0:
            if self.block_remaining == 0:
                if self.block_type == 3:   # after an uncompressed block the bitstream returns to a byte boundary
                    if self.block_length & 1: self.ip += 1
                    self.bb = 0; self.bl = 0
                self.block_type = self._read(3)
                self.block_remaining = self.block_length = (self._read(16) << 8) | self._read(8)
                if self.block_type == 2:
                    self.al_len = [self._read(3) for _ in range(8)]
                    self.al_tbl = _lzx_table(8, 7, self.al_len)
                if self.block_type in (1, 2):
                    self._read_lens(self.main_len, 0, 256)   # the lengths are deltas against the previous block's, so they persist
                    self._read_lens(self.main_len, 256, self.main_elements)
                    self.main_tbl = _lzx_table(256 + 50 * 8, 12, self.main_len)
                    if self.main_len[0xE8]: self.intel_started = True
                    self._read_lens(self.length_len, 0, 249)
                    self.length_tbl = _lzx_table(249 + 1, 12, self.length_len)
                elif self.block_type == 3:
                    self.intel_started = True
                    self._ensure(16)
                    if self.bl > 16: self.ip -= 2   # align the bitstream, as the C code does (the bits stay in the buffer)
                    self.R0 = int.from_bytes(self.d[self.ip:self.ip + 4], 'little'); self.ip += 4
                    self.R1 = int.from_bytes(self.d[self.ip:self.ip + 4], 'little'); self.ip += 4
                    self.R2 = int.from_bytes(self.d[self.ip:self.ip + 4], 'little'); self.ip += 4
                else: raise LzxError(f'block type {self.block_type}')
            if self.ip > len(self.d) and (self.ip > len(self.d) + 2 or self.bl < 16): raise LzxError('the block ended early')
            this_run = min(self.block_remaining, togo)
            togo -= this_run
            self.block_remaining -= this_run
            self.posn &= self.window_size - 1
            if self.posn + this_run > self.window_size: raise LzxError('a run straddles the window')
            posn = self.posn
            if self.block_type == 3:
                if self.ip + this_run > len(self.d): raise LzxError('the uncompressed block runs past the block')
                self.window[posn:posn + this_run] = self.d[self.ip:self.ip + this_run]
                self.ip += this_run; posn += this_run
            else:
                main, length, al_table, al_len = self.main_tbl, self.length_tbl, self.al_tbl, self.al_len
                while this_run > 0:
                    main_element = self._huffsym(main, 12, 256 + 50 * 8, self.main_len)
                    if main_element < 256:
                        self.window[posn] = main_element; posn += 1; this_run -= 1
                        continue
                    main_element -= 256
                    match_length = main_element & 7
                    if match_length == 7:
                        match_length += self._huffsym(length, 12, 249 + 1, self.length_len)
                    match_length += 2
                    match_offset = main_element >> 3
                    if match_offset > 2:
                        if self.block_type == 2:
                            extra = LZX_EXTRA[match_offset]
                            match_offset = LZX_BASE[match_offset] - 2
                            if extra > 3:
                                extra -= 3
                                match_offset += (self._read(extra) << 3) + self._huffsym(al_table, 7, 8, al_len)
                            elif extra == 3:
                                match_offset += self._huffsym(al_table, 7, 8, al_len)
                            elif extra > 0:
                                match_offset += self._read(extra)
                            else:
                                match_offset = 1
                        else:
                            if match_offset != 3:
                                match_offset = LZX_BASE[match_offset] - 2 + self._read(LZX_EXTRA[match_offset])
                            else:
                                match_offset = 1
                        self.R2, self.R1, self.R0 = self.R1, self.R0, match_offset
                    elif match_offset == 0: match_offset = self.R0
                    elif match_offset == 1: match_offset = self.R1; self.R1, self.R0 = self.R0, match_offset
                    else: match_offset = self.R2; self.R2, self.R0 = self.R0, match_offset
                    posn += match_length
                    if posn > self.window_size: raise LzxError('a match overruns the window')
                    this_run -= match_length
                    src = posn - match_length - match_offset
                    if src < 0: src += self.window_size
                    if match_offset >= match_length and src + match_length <= self.window_size:
                        self.window[posn - match_length:posn] = self.window[src:src + match_length]
                    else:
                        w = self.window; dst = posn - match_length
                        for i in range(match_length): w[dst + i] = w[(src + i) % self.window_size]
            self.posn = posn
        start = self.posn - outlen if self.posn else self.window_size - outlen
        out = bytes(self.window[start:self.posn or self.window_size])
        self.frames_read += 1
        if self.frames_read <= 32768 and self.intel_filesize != 0:   # the Intel E8 transform
            if outlen <= 6 or not self.intel_started:
                self.intel_curpos += outlen
            else:
                data = bytearray(out)
                curpos, filesize, pos, end = self.intel_curpos, self.intel_filesize, 0, outlen - 10
                self.intel_curpos = curpos + outlen
                while pos < end:
                    b = data[pos]; pos += 1
                    if b != 0xE8: curpos += 1; continue
                    abs_off = int.from_bytes(data[pos:pos + 4], 'little', signed=True)
                    if -curpos <= abs_off < filesize:
                        rel_off = abs_off - curpos if abs_off >= 0 else abs_off + filesize
                        data[pos:pos + 4] = (rel_off & 0xFFFFFFFF).to_bytes(4, 'little')
                    pos += 4
                    curpos += 5
                out = bytes(data)
        return out


def xnb_decompress(d, first_block=False):
    """The decompressed content of a compressed XNB (flags 0x80 LZX, 0x40 LZ4; the u32 at 6 is the file size,
    the u32 at 10 the decompressed size). first_block stops after the first LZX block: the reader names sit
    at the start of the content, so an effect file is recognized there without decompressing the rest"""
    dec_size = struct.unpack_from('<I', d, 10)[0]
    body = d[14:struct.unpack_from('<I', d, 6)[0]]
    if d[5] & 0x80:
        st = LzxState(16)
        out = bytearray(); p = 0
        while len(out) < dec_size:
            hi = body[p]; p += 1
            if hi == 0xFF:
                dst_size = (body[p] << 8) | body[p + 1]; src_size = (body[p + 2] << 8) | body[p + 3]; p += 4
            else:
                dst_size = 0x8000
                src_size = (hi << 8) | body[p]; p += 1
            if src_size == 0 or dst_size == 0: break
            out += st.decompress(body[p:p + src_size], dst_size)
            p += src_size
            if first_block: break
        return bytes(out)
    if d[5] & 0x40:
        return lz4_block(body, dec_size)
    return d[14:]


class _Rd:   # a little-endian reader over bytes, with .NET's BinaryReader strings (7-bit encoded length + UTF-8)
    def __init__(self, d, p): self.d, self.p = d, p
    def u8(self): self.p += 1; return self.d[self.p - 1]
    def i32(self) -> int:
        v: int = struct.unpack_from('<i', self.d, self.p)[0]
        self.p += 4
        return v
    def u32(self) -> int:
        v: int = struct.unpack_from('<I', self.d, self.p)[0]
        self.p += 4
        return v
    def un(self, f): v = struct.unpack_from(f, self.d, self.p); self.p += struct.calcsize(f); return v[0] if len(v) == 1 else v
    def raw(self, n): self.p += n; return self.d[self.p - n:self.p]
    def str(self):
        n = sh = 0
        while True:
            b = self.u8(); n |= (b & 0x7f) << sh; sh += 7
            if b < 0x80: return self.raw(n)

MGFX = b'MGFX'

XNB_EXTENSIONS = ('.xnb', '.zxnb', '.xnz')

def mgfx_effect(d, p, label):
    """A MonoGame effect at d[p:] (Celeste: MonoGame for the Switch, its C# compiled to C++ by Sickhead's BRUTE; 13 in Content/Effects/*.xnb, whose XNB 'S' files are read by EffectReader,
    and SpriteBatch's in main): 'MGFX', u8 version 8, u8 profile, u32 effect key; the constant buffers {name, i16 size, u8 count, {u8 parameter, u16 offset} each}; the shaders {u8 vertex (1) or
    pixel (0), u32 length, the bytecode, u8 sampler count, {u8 type, u8 texture slot, u8 sampler slot, u8 has state (then 20 bytes of state), name, u8 parameter} each, u8 count + constant buffer
    indices, u8 count + attributes {name, u8 usage, u8 index, i16 location}}; the bytecode is u32 control length, the control section, u32 code length, the code area. Then the parameters and the
    techniques and passes, read to the end so that a misread shows: a pass names its vertex and pixel shader by index, 255 for none. → [(label, stage, ctl, code)], or None when the header is not
    version 5, 8 or 10's or its first shader is not an NVN one (four bytes 'MGFX' anywhere in a main).
    Version 5 (Bastion: MonoGame 3.0's EffectReader, 24 XNB files in Content/Effects and 7 .dx11.mgfxo files in Resources) has no effect key and no constant buffer names, each shader's
    bytecode is a whole GLSLC output of one stage, and its shaders are written in MonoGame's DirectX layout: no sampler names and no attribute list.
    Version 10 (MonoGame 3.8+, TMNT: Shredder's Revenge: 6 stock effects in main and 13 Content/Shaders/*.zxnb effects) widens the effect-level counts and indices (constant buffers, their
    parameter bindings, shaders, parameters, annotations, techniques, passes and pass shader indices, -1 for none) from u8 to i32 and ends with a trailing 'MGFX' signature."""
    ver = d[p + 4] if p + 5 <= len(d) else None
    if ver not in (5, 8, 10): return None
    v5, v10 = ver == 5, ver == 10
    xnb = label.lower().endswith(XNB_EXTENSIONS)
    r = _Rd(d, p + (6 if v5 else 10))
    def count() -> int: return r.i32() if v10 else r.u8()
    try:
        ncb = count()
        if not 0 <= ncb < 0x1000: return None
        for _ in range(ncb):
            if not v5: r.str()
            r.raw(2)
            npar = count()
            if not 0 <= npar < 0x10000: return None
            r.raw((6 if v10 else 3) * npar)
        nsh = count()
        if not 0 < nsh < 0x1000 or r.p + 13 > len(d): return None
        if d[r.p + 5:r.p + 9] != b'\x91\x68\x86\x19' if v5 else d[r.p + 9:r.p + 13] != CTL_MAGIC: return None   # the first shader's stage, length (and control length)
    except (IndexError, struct.error): return None
    def no_annotations():
        if count(): red(f'{label} MGFX @{p:#x}: annotations (MonoGame writes none)')
    out = []
    try:
        for i in range(nsh):
            vs, n = r.u8(), r.u32()
            if r.p + n > len(d):   # a shader whose length runs past the data: a stray 'MGFX' in other content, not an effect
                if xnb: red(f'{label} MGFX @{p:#x}: shader {i} claims {n:#x} bytes past the end of the file')
                return None
            bc = r.raw(n)
            if v5:
                g = _glslc.glslc_shaders(bc, f'{label} MGFX @{p:#x} shader {i}', need=False)
                if vs > 1 or len(g) != 1 or bc[:4] != b'\x91\x68\x86\x19' or struct.unpack_from('<I', bc, 0x44)[0] != n: red(f'{label} MGFX @{p:#x} shader {i}: {n:#x} bytes, not one GLSLC output of one stage')
                (_, st, ctl, code), = g
            else:
                nctl = struct.unpack_from('<I', bc, 0)[0]; ncode = struct.unpack_from('<I', bc, 4 + nctl)[0] if 8 + nctl <= n else -1
                if vs > 1 or 8 + nctl + ncode != n: red(f'{label} MGFX @{p:#x} shader {i}: {n:#x} bytes, not a control section and a code area')
                ctl, code = bc[4:4 + nctl], bc[8 + nctl:]
                st = sph_stage(code) if code[:4] == GFX_MAGIC else None
            why = check(label, st, ctl, code) if st == ('ps', 'vs')[vs] else f'the SPH stage is {st}, the effect says {("pixel", "vertex")[vs]}'
            if why: red(f'{label} MGFX @{p:#x} shader {i}: {why}')
            out.append((f'{label}#MGFX@{p:#x}#{i}', st, ctl, code))
            for _ in range(r.u8()):
                r.raw(3)
                if r.u8(): red(f'{label} MGFX @{p:#x} shader {i}: a sampler state (none in the version 5 effects seen)') if v5 else r.raw(20)   # address u / v / w, border colour, filter, max anisotropy, max mip level, mip LOD bias
                if not v5: r.str()
                r.u8()
            r.raw(r.u8())
            if not v5:
                for _ in range(r.u8()): r.str(); r.raw(4)
        def params():   # {u8 class, u8 type, name, semantic, annotations, u8 rows, u8 columns, elements, struct members, the value when it has neither} each → how many
            n = count()
            if not 0 <= n < 0x10000: red(f'{label} MGFX @{p:#x}: invalid parameter count {n}')
            for _ in range(n):
                typ = r.raw(2)[1]; r.str(); r.str(); no_annotations()
                rows, cols = r.u8(), r.u8()
                if params() + params(): continue
                if typ in (1, 2, 3): r.raw(4 * rows * cols)   # bool, int32, single
                elif typ == 4: r.str()
            return n
        params()
        none = -1 if v10 else 255
        ntech = count()
        if not 0 <= ntech < 0x1000: red(f'{label} MGFX @{p:#x}: invalid technique count {ntech}')
        for _ in range(ntech):   # techniques
            r.str(); no_annotations()
            npass = count()
            if not 0 <= npass < 0x1000: red(f'{label} MGFX @{p:#x}: invalid pass count {npass}')
            for _ in range(npass):   # passes: name, annotations, vertex / pixel shader index, then the blend, depth-stencil and rasterizer states when present
                r.str(); no_annotations(); v, f = count(), count()
                if v != none and not 0 <= v < len(out) or f != none and not 0 <= f < len(out): red(f'{label} MGFX @{p:#x}: a pass names shader {v} / {f} of {len(out)}')
                for n in (18, 25, 12):
                    if r.u8(): r.raw(n)
        if v10 and r.raw(4) != MGFX: red(f'{label} MGFX @{p:#x}: missing trailing MGFX signature at {r.p - 4:#x}')
    except (IndexError, struct.error):
        red(f'{label} MGFX @{p:#x}: effect is truncated at {r.p:#x} (size {len(d):#x})')
    # in Bastion's 24 XNB files the length in front of 'MGFX' (EffectReader reads that many bytes) runs to the file's end, about 0xff0 bytes past the effect, all zeros
    if r.p > len(d) or xnb and d[r.p:].strip(b'\0'): red(f'{label} MGFX @{p:#x}: the effect ends at {r.p:#x}, the file at {len(d):#x}')
    return out

def _xnb_varint(buf, pos):
    """Read a non-negative .NET 7-bit encoded int at buf[pos:] → (value, next_pos), (None, pos) if short, or (-1, pos) if malformed."""
    val = sh = 0
    while pos < len(buf):
        b = buf[pos]; pos += 1
        val |= (b & 0x7f) << sh
        if b < 0x80: return val, pos
        sh += 7
        if sh >= 35: return -1, pos
    return None, pos

def _xnb_has_effect_reader(d):
    """Whether an uncompressed XNB buffer (with or without its 10-byte XNB header) lists an .EffectReader in its type reader table."""
    if d[:3] == b'XNB':
        if len(d) < 11 or (d[4] == 5 and d[5] & 0xC0): return False
        pos = 10
    else:
        pos = 0
    n, pos = _xnb_varint(d, pos)
    if n is None or not 0 <= n <= 0x10000: return False
    for _ in range(n):
        ln, pos = _xnb_varint(d, pos)
        if ln is None or not 0 <= ln <= 0x10000 or pos + ln + 4 > len(d): return False
        if b'.EffectReader' in d[pos:pos + ln]: return True
        pos += ln + 4
    return False

def mgfx_shaders(d, label, offsets=None):
    out = []
    for at in ((m.start() for m in re.finditer(MGFX, d)) if offsets is None else offsets): out += mgfx_effect(d, at, label) or []
    if label.lower().endswith(XNB_EXTENSIONS) and (_xnb_has_effect_reader(d) or b'.EffectReader' in d[:0x200]) and not out:
        red(f'{label}: an XNB effect without an MGFX version 5, 8 or 10 effect of NVN shaders')
    return out

def deflated_xnb_effect(path, label):
    """Raw DEFLATE (.zxnb, TMNT) or a little-endian XNB size and a zlib stream (.xnz, Owlboy).
    Peek at the reader table and inflate only effects and internally compressed XNBs.
    Return b'' for other assets and None for an unrelated file with the same extension."""
    limit = max(_comp.GZIP_FLOOR, NEST * os.path.getsize(path))
    with open(path, 'rb') as f:
        expected = None
        if path.lower().endswith('.xnz'):
            prefix = f.read(6)
            if not _zlib_header(prefix, 4): return None
            expected = struct.unpack_from('<I', prefix)[0]
            f.seek(4)
        dec = zlib.decompressobj(zlib.MAX_WBITS if expected is not None else -zlib.MAX_WBITS)
        head = bytearray()
        def pull(need):
            while len(head) < need and not dec.eof and len(head) <= limit:
                want = min(need, limit + 1) - len(head)
                if dec.unconsumed_tail:
                    head.extend(dec.decompress(dec.unconsumed_tail, want))
                    continue
                chunk = f.read(4096)
                if not chunk: break
                head.extend(dec.decompress(chunk, want))
        def read_varint(pos):
            val = sh = 0
            while True:
                pull(pos + 1)
                if pos >= len(head): return None, pos
                b = head[pos]; pos += 1
                val |= (b & 0x7f) << sh
                if b < 0x80: return val, pos
                sh += 7
                if sh >= 35: return -1, pos
        try:
            pull(10)
        except zlib.error:
            return None
        if len(head) < 10 or head[:3] != b'XNB':
            return b''
        is_effect = head[4] == 5 and bool(head[5] & 0xC0)
        if not is_effect:
            try:
                n, pos = read_varint(10)
                if n is not None and 0 <= n <= 0x10000:
                    for _ in range(n):
                        ln, pos = read_varint(pos)
                        if ln is None or not 0 <= ln <= 0x10000: break
                        pull(pos + ln + 4)
                        if len(head) > limit: red(f'{label}: DEFLATE stream expands beyond its {limit:#x} byte budget')
                        if pos + ln > len(head):
                            if not dec.eof: red(f'{label}: truncated DEFLATE stream')
                            break
                        if b'.EffectReader' in head[pos:pos + ln]:
                            is_effect = True
                            break
                        pos += ln + 4
            except zlib.error as e:
                red(f'{label}: invalid DEFLATE stream ({e})')
        if not is_effect:
            return b''
        out, total = [bytes(head)], len(head)
        try:
            if dec.unconsumed_tail:
                part = dec.decompress(dec.unconsumed_tail, limit - total + 1)
                out.append(part); total += len(part)
            while not dec.eof and total <= limit:
                chunk = f.read(65536)
                if not chunk: break
                part = dec.decompress(chunk, limit - total + 1)
                out.append(part); total += len(part)
            if total <= limit:
                part = dec.flush()
                out.append(part); total += len(part)
        except zlib.error as e:
            red(f'{label}: invalid DEFLATE stream ({e})')
        if total > limit: red(f'{label}: DEFLATE stream expands beyond its {limit:#x} byte budget')
        if not dec.eof: red(f'{label}: truncated DEFLATE stream')
        if expected is not None and total != expected:
            red(f'{label}: XNZ declares {expected} bytes, decoded {total}')
        return b''.join(out)
