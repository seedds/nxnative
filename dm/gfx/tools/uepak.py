#!/usr/bin/env python3
# Unreal Engine game files for the shader tools: pak files (version 11, UE 4.26 and later; Octopath Traveler 0 is UE5), shader code archives (.ushaderbytecode version 2) and the job files the Mac host decodes Oodle with
# (DM_OODLE_JOB, dm/host/hle_oodle.c). Octopath Traveler 0 keeps everything in one pak, Octopath_Traveler0/Content/Paks/pakchunk0-Switch.pak (1.5 GB, 159,757 files): its index is AES-256 encrypted,
# its files are stored or Oodle-compressed in blocks. Its two shader code archives are stored, but every shader inside is Oodle-compressed (Mermaid, block header 8C 0A), which no decoder in this
# repository can undo, so the game's own OodleLZ_Decompress decodes them in the Mac host (the NSP script's decode_ue_shaders, for any game with Unreal paks).
# Unreal Engine 4.27 (DRAGON QUEST VII Reimagined) keeps its packages in IoStore containers (.utoc / .ucas) and the rest in pakchunk0-Switch.pak (3,972 files, index not encrypted), among them
#   two stored shader code archives (ShaderArchive-Global-SF_GLSL_SWITCH, 1,764 shaders, and ShaderArchive-DOLL_Chunk0-SF_GLSL_SWITCH, 63,185): every shader in them is an LZ4 block, the
#   engine's default shader compression since 4.26, decoded here (lz4_shaders) without the host.
# Unreal Engine 5.6 (FINAL FANTASY RESONANCE) has no shader code archive in its pak (FFRS-Switch.pak holds configs only): the cooker converted both libraries into its IoStore container
#   (FFRS-Switch.utoc / .ucas, Oodle in 64 KB blocks, not encrypted) as one ShaderCodeLibrary chunk each (the tables) and one ShaderCode chunk per group of shaders, every group Oodle-compressed
#   on its own (Toc, io_archive). Both layers need the game's decoder, which runs in the Mac host's tool mode (OodleHost); the libraries come out as version 2 archives with every shader decoded.
# The AES key is in main (Unreal embeds it): the 32-byte window of main's read-only or data segment that decrypts the index start to its mount point ("../../../"; Octopath Traveler 0: one window of
#   116,287 tried), or, where clang split the key into two 16-byte literals, the pair main's code loads and stores together (code_keys; DRAGON QUEST III HD-2D Remake). It is only kept in
#   memory, never printed or written.
# Pak footer (version 11, the last 0xdd bytes): encryption key GUID (16), encrypted index flag (u8), magic 0x5A6F12E1, version (u32), index offset (u64), index size (u64), index SHA-1 (20),
#   5 compression method names (32 bytes each).
# Index: mount point (FString), entry count (i32), path hash seed (u64), path hash index (i32 flag, then u64 offset, u64 size, SHA-1), full directory index (the same, encrypted like the index),
#   encoded entries (i32 size + bytes), the count of unencoded entries (0 here). Directory index: i32 count, then per directory its name (FString) and its files (i32 count, then name + i32 offset into
#   the encoded entries). FString: i32 length with the NUL, UTF-8; a negative length is UTF-16.
# Encoded entry: u32 bits (0-5 compression block size >> 11, 0x3f = a u32 follows; 6-21 block count; 22 encrypted; 23-28 compression method, 1-based; 29 stored size fits 32 bits; 30 raw size fits
#   32 bits; 31 offset fits 32 bits), then offset, raw size, stored size (compressed entries only) and, for several blocks or an encrypted one, each block's u32 stored size. The data starts after
#   the FPakEntry the pak repeats in front of it (53 bytes, + 4 + 16 per block when compressed); blocks follow each other, 16-aligned when encrypted.
# Version 8 paks (UE 4.22 to 4.25: DRAGON BALL Z: KAKAROT, pakchunk0-Switch.pak 4.5 GB / 126,978 files and pakchunk1-Switch.pak 1.9 GB / 41,080 files, index not encrypted,
#   Zlib blocks) read like version 4 below, except that the footer is version 11's and an FPakEntry's compression method is an index (from 1) into its names.
# Version 9 adds a FrozenIndex byte before those names (magic 0xcd from the end). When set, the index is a UE4 memory image with relative pointers, 80-byte FPakEntry records and sparse
#   directory maps (frozen_pak_index); when clear, it is version 8's serialized index. Demon Slayer -Kimetsu no Yaiba- The Hinokami Chronicles 1.53 uses frozen indices and Zlib blocks.
# Older paks (version 4, UE 4.18: DRAGON QUEST XI S, pakchunk0-Switch.pak 6.6 GB / 264,844 files and pakchunk1-Switch.pak 7.2 GB / 147,824 files, the update's *_0_P.pak beside them) keep the
#   legacy layout. Footer (the last 0x2d bytes): encrypted index flag (u8), magic, version, index offset, index size, SHA-1. Index: mount point, entry count, then per file its name (relative to the
#   mount point) and its FPakEntry: offset, stored size, raw size (i64 each), compression flags (i32), SHA-1 (20), for a compressed file the block count (i32) and each block's start and end
#   (i64, from the file start before version 5, from the entry after), the encrypted flag (u8) and the compression block size (u32). The FPakEntry is repeated in front of the data.
#   The compression flags are no names: 1 zlib, 2 gzip, 4 custom; DRAGON QUEST XI S's engine uses 3, which is LZ5 2.0 (main exports LZ5_*; every block starts with its level, 0x2d = 45), and only the
#   game's own decoder reads it (hle_oodle.c, through a decode function given to Pak.read).
# Version 7 paks (UE 4.21) keep version 6's index and entries; only the footer grows, by a 16-byte encryption key GUID in front of the encrypted index flag, so the magic stays 0x2c from the end.
#   No game is known to ship one. The layout is that of two public readers: repak (github.com/trumank/repak: footer.rs, entry.rs, Version::size in lib.rs) and CUE4Parse (github.com/FabianFG/CUE4Parse: FPakInfo.cs).
# Unreal Engine 4.27 with bShareMaterialShaderCode off (OCTOPATH TRAVELER II: Majesty/Content/Paks/Majesty-Switch.pak, version 11, 3.3 GB / 376,601 files, index not encrypted, Zlib blocks)
#   has no shader code archive at all: each material keeps its shaders in its own cooked package (.uexp) and the engine's global shaders are in Engine/GlobalShaderCache-SF_GLSL_SWITCH.bin,
#   every shader an LSLG record stored without compression, as in a legacy pak (inline_shaders; shader_split.py ue_legacy_jobs reads them). Zlib and LZ4 blocks are decoded here (Pak.read).
#   Unreal Engine 5.4 for the Switch 2 (Yoshi and the Mysterious Book: PJ045-Sage.utoc / .ucas, TOC version 6) does the same with export chunks of Unreal Engine 5's numbering, each shader an Oodle stream holding an NVN2 record with no LSLG (shader_map_entries, sage_record).
#   With IoStore on as well (Mario & Luigi: Brothership: Vermillion-Switch.utoc / .ucas, Oodle in 256 KB blocks, TOC version 3) the cooked packages are the container's export bundles (Toc.export_bundles,
#   named by Toc.names); the pak beside it keeps everything else, the global shader cache too.
# Shader code archive (version 2): shader map hashes (20 bytes each), shader hashes (20 each), shader map entries {u32 first index, u32 shader count, u32 first preload, u32 preload count}, shader
#   entries {u64 offset, u32 size, u32 raw size, u8 frequency} (17 bytes, packed), preload entries (16 each), shader indices (u32): each array is a u32 count and its elements; the code follows,
#   offsets relative to its start. A shader whose size differs from its raw size is compressed.
# Usage: uepak.py list <pak> <main NSO> <out tsv>                       every file in the pak: path, raw size, stored size, compression, encrypted, blocks
#        uepak.py job <RomFS> <main NSO> <work dir> [<Mac host> <rewritten modules>]   the shader code archives of every pak, and an Oodle job of their Oodle-compressed shaders (LZ4 ones
#                                                                       decoded at once); IoStore shader libraries (UE 5.6) decoded at once through the game's Oodle in the host (OodleHost)
#        uepak.py finish <work dir> <out dir>                           after the host has run the job: the archives with every shader decoded
import json, os, posixpath, re, struct, sys
from typing import cast
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../../tools'))
from romfs import os, open
from decomp import lz4_block, zstd_block, zstd_mod

PAK_MAGIC, ARCHIVE_VERSION = 0x5A6F12E1, 2
JOB_MAGIC, OUT_MAGIC = 0x4a4f4d44, 0x524f4d44   # "DMOJ", "DMOR" (hle_oodle.c)
FREQ = {0: 'vs', 1: 'hs', 2: 'ds', 3: 'ps', 4: 'gs', 5: 'cs'}   # EShaderFrequency (the archive's frequency census: 0 vertex, 3 pixel, 5 compute)

from aes import decrypt as aes_decrypt

_M, _K0, _K1, _K2 = (1 << 64) - 1, 0xc3a5c85c97cb3127, 0xb492b66fbe98f273, 0x9ae16a3b2f90404f
def _rot(v, s): return ((v >> s) | (v << (64 - s))) & _M if s else v
def _f64(s, i): return struct.unpack_from('<Q', s, i)[0]
def _bswap(v): return int.from_bytes((v & _M).to_bytes(8, 'little'), 'big')
def _h16(u, v, mul=0x9ddfea08eb382d69):
    a = ((u ^ v) * mul) & _M; a ^= a >> 47
    b = ((v ^ a) * mul) & _M; b ^= b >> 47
    return (b * mul) & _M
def _weak(s, i, a, b):
    w, x, y, z = _f64(s, i), _f64(s, i + 8), _f64(s, i + 16), _f64(s, i + 24)
    a = (a + w) & _M; b = _rot((b + a + z) & _M, 21); c = a
    a = (a + x + y) & _M; b = (b + _rot(a, 44)) & _M
    return ((a + z) & _M, (b + c) & _M)
def city64(s):
    """CityHash64 (Google's CityHash 1.1, the one Unreal's Core links; checked against python-cityhash 0.4.10 on 1,500 random inputs of 0 to 299 bytes)"""
    n = len(s)
    if n <= 16:
        if n >= 8:
            mul = _K2 + n * 2; a = (_f64(s, 0) + _K2) & _M; b = _f64(s, n - 8)
            return _h16((_rot(b, 37) * mul + a) & _M, ((_rot(a, 25) + b) * mul) & _M, mul)
        if n >= 4:
            mul = _K2 + n * 2
            return _h16((n + (struct.unpack_from('<I', s, 0)[0] << 3)) & _M, struct.unpack_from('<I', s, n - 4)[0], mul)
        if n:
            y, z = s[0] + (s[n >> 1] << 8), n + (s[n - 1] << 2); v = ((y * _K2) ^ (z * _K0)) & _M
            return ((v ^ (v >> 47)) * _K2) & _M
        return _K2
    mul = _K2 + n * 2
    if n <= 32:
        a = (_f64(s, 0) * _K1) & _M; b = _f64(s, 8); c = (_f64(s, n - 8) * mul) & _M; d = (_f64(s, n - 16) * _K2) & _M
        return _h16((_rot((a + b) & _M, 43) + _rot(c, 30) + d) & _M, (a + _rot((b + _K2) & _M, 18) + c) & _M, mul)
    if n <= 64:
        a = (_f64(s, 0) * _K2) & _M; b = _f64(s, 8); c = _f64(s, n - 24); d = _f64(s, n - 32)
        e = (_f64(s, 16) * _K2) & _M; f = (_f64(s, 24) * 9) & _M; g = _f64(s, n - 8); h = (_f64(s, n - 16) * mul) & _M
        u = (_rot((a + g) & _M, 43) + (_rot(b, 30) + c) * 9) & _M; v = (((a + g) ^ d) + f + 1) & _M
        w = (_bswap((u + v) * mul) + h) & _M; x = (_rot((e + f) & _M, 42) + c) & _M
        y = ((_bswap((v + w) * mul) + g) * mul) & _M; z = (e + f + c) & _M
        a = (_bswap((x + z) * mul + y) + b) & _M; b = ((z + a) * mul + d + h) & _M; b = ((b ^ (b >> 47)) * mul) & _M
        return (b + x) & _M
    x = _f64(s, n - 40); y = (_f64(s, n - 16) + _f64(s, n - 56)) & _M; z = _h16((_f64(s, n - 48) + n) & _M, _f64(s, n - 24))
    v = _weak(s, n - 64, n, z); w = _weak(s, n - 32, (y + _K1) & _M, x); x = (x * _K1 + _f64(s, 0)) & _M
    left, i = (n - 1) & ~63, 0
    while left:
        x = (_rot((x + y + v[0] + _f64(s, i + 8)) & _M, 37) * _K1) & _M
        y = (_rot((y + v[1] + _f64(s, i + 48)) & _M, 42) * _K1) & _M
        x ^= w[1]; y = (y + v[0] + _f64(s, i + 40)) & _M; z = (_rot((z + w[0]) & _M, 33) * _K1) & _M
        v = _weak(s, i, (v[1] * _K1) & _M, (x + w[0]) & _M); w = _weak(s, i + 32, (z + w[1]) & _M, (y + _f64(s, i + 16)) & _M)
        z, x = x, z; i += 64; left -= 64
    return _h16((_h16(v[0], w[0]) + (y ^ (y >> 47)) * _K1 + z) & _M, (_h16(v[1], w[1]) + x) & _M)

def nso_image(path):
    """A decompressed NSO image (dm/tools/nso.py) and its (read-only start, data end); nso.Error (a ValueError) on a damaged file"""
    import nso
    with open(path, 'rb') as f: m = nso.load(f.read(), path)
    return bytes(m.image), m.segments[1][0], len(m.image)

class OodleHost:
    """The game's own OodleLZ_Decompress in the Mac host's tool mode (DM_OODLE_SERVE, dm/host/hle_oodle.c: served before the SDK starts, so no boot), called as decode(compressed, raw length).
    host = the Mac host built for the game, modules = its rewritten modules, env = the host's environment (default: this process's)"""
    def __init__(self, host, modules, env=None):
        import subprocess, tempfile
        self.err = tempfile.TemporaryFile()
        self.p = subprocess.Popen([str(host), str(modules)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err, env=dict(env or os.environ, DM_OODLE_SERVE='1'))
        self.n = 0
    def __call__(self, comp, n):
        try:
            self.p.stdin.write(struct.pack('<QQ', len(comp), n)); self.p.stdin.write(comp); self.p.stdin.flush()
            got = struct.unpack('<Q', self.p.stdout.read(8))[0]
        except (OSError, struct.error): got = None   # a host that has exited: BrokenPipeError on macOS, OSError EINVAL on Windows
        if got != n:
            self.err.seek(0)
            raise ValueError(f'the game\'s Oodle in the Mac host failed on a {len(comp)} → {n} byte stream; ---- host output ----\n' + self.err.read().decode(errors='replace')[-3000:])
        self.n += 1
        return self.p.stdout.read(n)
    def close(self):
        if self.p.poll() is None:
            try: self.p.stdin.close()
            except OSError: pass
            try: self.p.wait(10)
            except Exception: self.p.kill()

class R:
    """A reader over a table from the game files (what = its name in the errors): a read past its end is the ValueError of a damaged file, not a struct.error or a short slice"""
    def __init__(self, b, o=0, what='table'): self.b, self.o, self.what = b, o, what
    def need(self, n):
        if n < 0 or not 0 <= self.o <= len(self.b) - n: raise ValueError(f'{self.what}: {n:#x} bytes at {self.o:#x} do not fit in its {len(self.b):#x}')
    def take(self, fmt):
        self.need(struct.calcsize(fmt))
        v = struct.unpack_from(fmt, self.b, self.o); self.o += struct.calcsize(fmt); return v if len(v) > 1 else v[0]
    def raw(self, n): self.need(n); v = self.b[self.o:self.o + n]; self.o += n; return v
    def array(self, c, n): return struct.unpack(f'<{n}{c}', self.raw(struct.calcsize(c) * n))   # n elements of struct code c, checked before unpacking
    def count(self): return self.array('i', 1)[0]   # a TArray's length
    def fstr(self):
        n = self.take('<i')
        if n < 0: return self.raw(-2 * n).decode('utf-16-le')[:-1]
        return self.raw(n)[:-1].decode('utf-8', 'replace') if n else ''

LEGACY_FOOTER = (4, 5, 6, 7)   # version 5 makes compressed block bounds relative to their entry; version 7 puts the encryption key GUID in front of this footer
LEGACY = (*LEGACY_FOOTER, 8, 9)   # per-file entries; version 9 may freeze them into a memory image. Version 8 (DRAGON BALL Z: KAKAROT, UE 4.2x) keeps version 4's index with the FPakEntry
#   compression method as an index (from 1) into the footer's method names, and version 11's footer: key GUID, encrypted flag, magic 0xcc from the end, five 32-byte names after the SHA-1
LEGACY_METHODS = {1: 'Zlib', 2: 'Gzip', 3: 'LZ5', 4: 'Custom'}   # compression flags of a legacy pak (3: DRAGON QUEST XI S's engine, see the header)
BUILTIN_METHODS = ('', 'Zlib', 'Zstd', 'LZ4')   # pak entry methods Pak.read decodes in Python; others (Oodle, LZ5) need decode=OodleHost
SHORT_V8_MAGIC_BACK = 0xac   # four compression method slots, with a one-byte method in each FPakEntry

def magic_back(f):
    """(how far from the end the footer's magic is, the pak version): a legacy footer is the last 0x2d bytes (magic 0x2c from the end); version 11's magic is 0xc8 from the end in
    Octopath Traveler 0 (UE5) and 0xcc in Unreal Engine 4.27 (DRAGON QUEST VII Reimagined: five whole 32-byte compression method names after the SHA-1); version 9 adds one flag, at 0xcd"""
    size = f.seek(0, 2)
    for back, foot in ((0x2c, 0x2d), (0xc8, 0xc8 + 21), (0xcc, 0xcc + 21), (0xcd, 0xcd + 21), (SHORT_V8_MAGIC_BACK, SHORT_V8_MAGIC_BACK + 21)):
        if size < foot: continue   # shorter than this footer
        f.seek(-back, 2); m, ver = struct.unpack('<II', f.read(8))
        if m == PAK_MAGIC and (back != SHORT_V8_MAGIC_BACK or ver == 8): return back, ver
    raise ValueError('no pak footer')

def magic_in_tail(f, span=0x100):
    """Whether the pak magic lies in the last span bytes: an Unreal pak, even with a footer magic_back / footer do not read (GitHub issue #2134: a version 9 footer at
    0xcd, before that layout was read, left the pak out with no word, and the split of a game that keeps its shaders there ended with none)"""
    size = f.seek(0, 2); f.seek(max(0, size - span))
    return struct.pack('<I', PAK_MAGIC) in f.read()

def pak_version(f):
    return magic_back(f)[1]

def frozen_index(f, ver):
    """Version 9 alone puts a FrozenIndex byte between the index SHA-1 and the five compression names."""
    if ver != 9: return False
    f.seek(-161, 2); flag = f.read(1)
    if flag not in (b'\0', b'\1'): raise ValueError('invalid version 9 FrozenIndex flag')
    return flag == b'\1'

def footer(f):
    """(encrypted index, index offset, index size, compression method names by number from 1, version); ValueError when the index does not lie inside the file"""
    back, ver = magic_back(f)
    if ver not in (*LEGACY, 11, 12): raise ValueError(f'pak version {ver}, only {", ".join(map(str, LEGACY))}, 11 and 12 are read')
    if (ver in LEGACY_FOOTER) != (back == 0x2c) or (ver == 9) != (back == 0xcd): raise ValueError(f'a version {ver} pak footer with its magic {back:#x} bytes from the end, where that version has none')
    if ver in LEGACY_FOOTER:
        f.seek(-0x2d, 2); ft = f.read(0x2d); ioff, isz = struct.unpack_from('<QQ', ft, 9)
        enc, methods = ft[0], [LEGACY_METHODS.get(i, f'flags {i}') for i in range(1, 8)]
    else:
        f.seek(-(back + 21), 2); ft = f.read(back + 21); k = 21
        ioff, isz = struct.unpack_from('<QQ', ft, k + 8)
        frozen_index(f, ver)   # validate the flag even when only the footer is requested
        names = k + 44 + (ver == 9)
        slots = 4 if back == SHORT_V8_MAGIC_BACK else 5   # 0xc8 still has a fifth slot, shortened by four bytes
        enc, methods = ft[k - 1], [ft[names + 32 * i:names + 32 * (i + 1)].rstrip(b'\0').decode('latin1') for i in range(slots)]
    if ioff + isz > f.seek(0, 2): raise ValueError(f'the index ({isz:#x} bytes at {ioff:#x}) runs past the end of the pak')
    return enc, ioff, isz, methods, ver

def encrypted_pak_indexes(romfs):
    """Map each encryption GUID to a pak index that can verify the game's key for it."""
    sources = {}
    for path in paks(romfs):
        try:
            with open(path, 'rb') as f:
                encrypted, *_ = footer(f)
                if not encrypted: continue
                back, version = magic_back(f)
                if version < 7: continue   # no GUID in the footer
                f.seek(-(back + 17), 2)   # 16-byte GUID, then encrypted-index flag and footer magic
                sources.setdefault(f.read(16), path)
        except (OSError, ValueError, struct.error): continue
    return sources

def read_range(f, off, n, what):
    """n bytes of the file at off, after checking that they lie inside it: a size from a damaged pak would otherwise be allocated by f.read first (up to 2^64)"""
    if off < 0 or n < 0 or off + n > f.seek(0, 2): raise ValueError(f'{what}: {n:#x} bytes at {off:#x} do not lie inside the file')
    f.seek(off); return f.read(n)

def frozen_pak_index(data, methods, what):
    """UE4's 64-bit frozen FPakFileData: FString, TArray<FPakEntry>, TMap<FString, TMap<FString, int32>>.
    Frozen pointers are signed displacements from their own address, shifted left one with bit 0 set. Arrays, sparse-map allocation bits and entry indices are bounded before use.
    These in-memory entries are 80 bytes; the serialized headers before file data are still 53 bytes plus any compression-block table."""
    def reader(at, size):
        r = R(data, at, what); r.need(size); return r
    def pointer(at, size):
        packed = reader(at, 8).array('q', 1)[0]
        if not packed & 1: raise ValueError(f'{what}: unfrozen pointer at {at:#x}')
        target = at + (packed >> 1)
        reader(target, size)
        return target
    def array(at, stride, exact=True):
        n, cap = reader(at + 8, 8).take('<ii')
        if n < 0 or cap < n or exact and cap != n: raise ValueError(f'{what}: invalid frozen array at {at:#x}')
        return (pointer(at, n * stride) if n else 0), n
    def string(at):
        start, n = array(at, 2)
        if not n: return ''
        raw = reader(start, n * 2).raw(n * 2)
        if raw[-2:] != b'\0\0': raise ValueError(f'{what}: unterminated frozen string at {at:#x}')
        try: return raw[:-2].decode('utf-16-le')
        except UnicodeDecodeError as e: raise ValueError(f'{what}: invalid frozen string at {at:#x}') from e
    def slots(at, stride):
        reader(at, 52)
        start, n = array(at, stride, exact=False)
        bits, capacity = reader(at + 24, 8).take('<ii')
        if bits < n or capacity < bits: raise ValueError(f'{what}: invalid sparse allocation bits at {at:#x}')
        flags = pointer(at + 16, ((bits + 31) // 32) * 4) if bits else 0
        for i in range(n):
            if data[flags + i // 8] & (1 << (i % 8)): yield start + i * stride

    mount = string(0)
    start, count = array(16, 80)
    entries = []
    for i in range(count):
        at = start + i * 80
        off, size, raw = reader(at, 24).take('<qqq')
        blocks_at, nblocks = array(at + 48, 16)
        bsz, meth, flags = reader(at + 64, 9).take('<IiB')
        if min(off, size, raw, meth) < 0 or flags & ~3: raise ValueError(f'{what}: invalid frozen entry {i}')
        if meth > len(methods) or meth and not methods[meth - 1]: raise ValueError(f'{what}: entry {i} names unknown compression method {meth}')
        blocks = []
        for j in range(nblocks):
            s, t = reader(blocks_at + j * 16, 16).take('<qq')
            if s < 0 or t < s: raise ValueError(f'{what}: invalid compression block in entry {i}')
            blocks.append((s, t - s))
        if meth and (not blocks or not bsz): raise ValueError(f'{what}: compressed entry {i} has no blocks or block size')
        entries.append(dict(off=off, size=size, raw=raw, method=methods[meth - 1] if meth else '', encrypted=flags & 1, block_size=bsz, blocks=blocks or [(53, size)], deleted=bool(flags & 2)))
    files = {}
    for directory in slots(32, 80):
        dn = string(directory)
        for item in slots(directory + 16, 32):
            name = (dn + string(item)).lstrip('/')
            index = reader(item + 16, 4).count()
            if not 0 <= index < count: raise ValueError(f'{what}: {name} names entry {index} outside the entry array')
            e = entries[index]
            if e['deleted'] and not e['size']: continue
            if name in files: raise ValueError(f'{what}: duplicate file {name}')
            files[name] = e
    return mount, files

def code_keys(img, lo):
    """32-byte keys that main's code stores from two 16-byte literals: stp qA, qB, [x0] after ldr qA / qB, each from an adrp page plus its offset, within 8 instructions before it.
    UE_REGISTER_ENCRYPTION_KEY's callback copies a 32-byte array into its argument, and clang may split the array into two 16-byte constants that do not lie side by side
    (DRAGON QUEST III HD-2D Remake: main+0xa3fd24 is adrp, adrp, ldr q0, ldr q1, stp q0, q1, [x0], ret), so no window of main holds the key"""
    w = struct.unpack_from(f'<{lo // 4}I', img)
    out = []
    for i, x in enumerate(w):
        if x & 0xFFFF83E0 != 0xAD000000: continue   # stp qA, qB, [x0, #0] (signed offset)
        page, half = {}, {}
        for j in range(max(0, i - 8), i):
            y = w[j]
            if y & 0x9F000000 == 0x90000000:   # adrp: the page of pc + the 21-bit immediate pages
                imm = (y >> 29 & 3) | (y >> 5 & 0x7FFFF) << 2
                page[y & 31] = (j * 4 & ~0xFFF) + ((imm - (1 << 21) if imm & 1 << 20 else imm) << 12)
            elif y & 0xFFC00000 == 0x3DC00000 and (y >> 5 & 31) in page:   # ldr qT, [xN, #imm12 * 16] on an adrp base
                half[y & 31] = page[y >> 5 & 31] + (y >> 10 & 0xFFF) * 16
            else: page.pop(y & 31, None); half.pop(y & 31, None)   # anything else that may write the register ends what it held
        a, b = half.get(x & 31), half.get(x >> 10 & 31)
        if a is not None and b is not None and a + 16 <= len(img) and b + 16 <= len(img): out.append(img[a:a + 16] + img[b:b + 16])
    return out

def find_key(img, lo, hi, pak, first=()):
    """The AES key that decrypts the index start to a short mount point: one of first (a key another pak of the game opened with), one main's code stores from two 16-byte literals
    (code_keys), else one of main's 32-byte windows (read-only and data segments, 4-aligned, at least 20 distinct bytes)"""
    with open(pak, 'rb') as f:
        _, ioff, isz, _, ver = footer(f); frozen = frozen_index(f, ver); f.seek(ioff); blk = f.read(16)
    def opens(k):   # the index starts with its mount point, an FString: length with the NUL (< 512), then a path from "." or "/": "../../../", or "/" in the empty paks beside
        d = aes_decrypt(k, blk)   # IoStore containers (DRAGON BALL Sparking! ZERO's pakchunk1-17); the 12 bytes the block holds are printable up to the NUL
        if frozen:
            ptr, n, cap = struct.unpack('<qii', d)
            at = ptr >> 1
            if not ptr & 1 or not 1 < n < 512 or n != cap or not 16 <= at <= isz - n * 2: return False
            # ECB permits checking the pointed-to mount directly, without allocating a candidate's entire index.
            begin, end = at & ~15, (at + n * 2 + 15) & ~15
            with open(pak, 'rb') as f: raw = aes_decrypt(k, read_range(f, ioff + begin, end - begin, pak))[at - begin:at - begin + n * 2]
            try: s = raw.decode('utf-16-le')
            except UnicodeDecodeError: return False
            return s.startswith(('.', '/')) and s.endswith('\0') and all(c >= ' ' and not '\x7f' <= c <= '\x9f' for c in s[:-1])
        n = struct.unpack_from('<i', d)[0]
        if not 1 < n < 512 or d[4] not in b'./': return False
        s = d[4:min(4 + n, 16)]
        return all(0x20 <= c < 0x7F for c in s[:n - 1]) and (len(s) < n or s[n - 1] == 0)
    for k in first:   # before code_keys, which reads all of main's code
        if opens(k): return k
    for k in code_keys(img, lo):
        if opens(k): return k
    for a in range(lo, hi - 32, 4):
        w = img[a:a + 32]
        if len(set(w)) >= 20 and opens(w): return w
    return None

class Keys:
    """The AES keys of a game's paks, from its mains (the ExeFS main of each version, base game first): keys(pak) → None for a pak whose index is not encrypted, else the key find_key finds,
    trying each main in turn; ValueError when none opens it. Each main is loaded once, at the first encrypted pak, and a key found is tried first on the next pak, so a game's
    second pak or version does not search main again (the shader code archives, job; the paks with the shaders inline, shader_split.py ue_legacy_jobs)"""
    def __init__(self, mains):
        self.mains, self.imgs, self.found = list(mains), {}, []
    def __call__(self, pak):
        with open(pak, 'rb') as f: enc = footer(f)[0]
        if not enc: return None
        for m in self.mains:
            if m not in self.imgs: self.imgs[m] = nso_image(m)
            img, lo, hi = self.imgs[m]
            k = find_key(img, lo, hi, pak, first=self.found)
            if k:
                if k not in self.found: self.found.append(k)
                return k
        raise ValueError(f'{pak}: the index is encrypted and no key in main (a 32-byte window or two 16-byte literals its code stores together) decrypts it')


def pak6_entries(r, count, data_end, compact):
    """Version 6's standard FPakEntry, which version 7 keeps, or the compact layout used by Borderlands 3.
    Both have relative block offsets. The compact layout omits the hash and uses 64 KiB blocks.
    Validate the entire index before selecting a layout, since the footer is the same for both."""
    entry_format, stored_header = ('<qIIB', 18) if compact else ('<qqqi', 53)
    if not 0 <= count <= (len(r.b) - r.o) // (5 + stored_header): raise ValueError('invalid version 6 entry count')
    files = {}
    for _ in range(count):
        name = r.fstr()
        off, size, raw, method = r.take(entry_format)
        if not compact: r.raw(20)
        if not name or '\0' in name or min(size, raw) < 0 or not 0 <= method <= 7:
            raise ValueError('invalid version 6 entry name, size or method')
        n = r.count() if method else 0
        if not 0 <= n <= (len(r.b) - r.o) // 16: raise ValueError('invalid version 6 block count')
        bounds = [r.take('<qq') for _ in range(n)]
        flags = r.take('<B')
        block_size = 65536 if compact else r.take('<I')
        if flags & ~3: raise ValueError('unknown version 6 entry flags')
        encrypted, deleted = flags & 1, bool(flags & 2)
        header = stored_header + (4 + 16 * n if method else 0)
        if not deleted:
            padded = (size + 15) & ~15 if encrypted else size
            if off < 0 or off + header + padded > data_end: raise ValueError('version 6 file data out of range')
            if method:
                if not block_size or n != (raw + block_size - 1) // block_size:
                    raise ValueError('version 6 blocks do not cover the raw size')
                end = header
                for a, b in bounds:
                    next_end = a + ((b - a + 15) & ~15) if encrypted else b
                    if not end <= a < b <= next_end <= header + padded: raise ValueError('version 6 compressed block out of range')
                    end = next_end
        files[name] = dict(off=off, size=size, raw=raw, method=LEGACY_METHODS.get(method, f'flags {method}') if method else '',
                           encrypted=encrypted, deleted=deleted, block_size=block_size,
                           blocks=[(a, b - a) for a, b in bounds])
    padding = r.b[r.o:]
    if len(padding) > 15 or (any(padding) and padding != r.b[:len(padding)]):
        raise ValueError('unconsumed version 6 index bytes')
    return stored_header, files


class Pak:
    def __init__(self, path, key=None):
        self.path, self.key = path, key; self.f = open(path, 'rb')
        enc, ioff, isz, self.methods, self.version = footer(self.f)
        short = self.version == 8 and len(self.methods) == 4
        self.stored_header = 50 if short else 53
        if enc and not key: raise ValueError(f'{path}: the index is encrypted and no key was given')
        r = R(self.read_at(ioff, isz, enc), what=f'{path}: the index')
        if frozen_index(self.f, self.version):
            self.mount, self.files = frozen_pak_index(r.b, self.methods, r.what)
            self.count = len(self.files)
            return
        self.mount = r.fstr(); self.count = r.take('<i')
        if self.version in (6, 7):
            start, errors = r.o, []
            for compact in (False, True):
                r.o = start
                try: self.stored_header, self.files = pak6_entries(r, self.count, ioff, compact)
                except ValueError as e: errors.append(str(e)); continue
                return
            raise ValueError(f'{path}: neither version 6 index layout is valid for its version {self.version} index: {"; ".join(errors)}')
        if self.version in LEGACY:   # one FPakEntry per file, kept as parsed
            self.files = {}
            for _ in range(self.count):
                name = r.fstr(); off, size, raw, meth = r.take('<qqqB' if short else '<qqqi'); r.raw(20)
                blocks = [r.take('<qq') for _ in range(r.take('<i'))] if meth else []
                e, bsz = r.take('<BI'); head = self.stored_header + (4 + 16 * len(blocks) if meth else 0)
                if self.version < 5: blocks = [(s - off, t - s) for s, t in blocks]
                else: blocks = [(s, t - s) for s, t in blocks]
                self.files[name] = dict(off=off, raw=raw, size=size, method=(LEGACY_METHODS.get(meth, f'flags {meth}') if self.version < 8 else self.methods[meth - 1] if 0 < meth <= len(self.methods) else f'method {meth}') if meth else '', encrypted=e, block_size=bsz, blocks=blocks or [(head, size)])
            return
        r.take('<Q')
        if r.take('<i'): r.take('<QQ'); r.raw(20)   # path hash index (not needed with the full directory index)
        if not r.take('<i'): raise ValueError(f'{path}: no full directory index')
        doff, dsz = r.take('<QQ'); r.raw(20)
        self.enc = r.raw(r.take('<i'))
        if r.take('<i'): raise ValueError(f'{path}: unencoded entries are not read')
        d = R(self.read_at(doff, dsz, enc), what=f'{path}: the directory index'); self.files = {}
        for _ in range(d.take('<i')):
            dn = d.fstr()
            for _ in range(d.take('<i')): fn = d.fstr(); self.files[(dn + fn).lstrip('/')] = d.take('<i')
    def read_at(self, off, n, enc):
        if enc and not self.key: raise ValueError(f'{self.path}: {n:#x} encrypted bytes at {off:#x} and no key was given')
        b = read_range(self.f, off, (n + 15) & ~15 if enc else n, self.path)
        return aes_decrypt(self.key, b)[:n] if enc else b
    def entry(self, path):
        if self.version in LEGACY: return self.files[path]
        r = R(self.enc, self.files[path], what=f'{self.path}: the entry of {path}'); v = r.take('<I')
        bsz = (v & 0x3f) << 11
        if v & 0x3f == 0x3f: bsz = r.take('<I')
        nblk, enc, meth = v >> 6 & 0xffff, v >> 22 & 1, v >> 23 & 0x3f
        off = r.take('<I' if v >> 31 & 1 else '<Q'); raw = r.take('<I' if v >> 30 & 1 else '<Q')
        size = r.take('<I' if v >> 29 & 1 else '<Q') if meth else raw
        cur, blocks = 53 + (4 + 16 * nblk if meth else 0), []
        if nblk == 1: bsz = raw   # a single-block entry always holds raw bytes: UE 4.26 stores (raw >> 11) & 0x3f (truncated to 2 KB, e.g. 0x3800 for a ~15 KB file), UE 5.6 stores 0
        if nblk == 1 and not enc: blocks = [(cur, size)]
        else:
            for _ in range(nblk): s = r.take('<I'); blocks.append((cur, s)); cur += (s + 15) & ~15 if enc else s
        if meth > len(self.methods) or meth and not self.methods[meth - 1]: raise ValueError(f'{self.path}: {path} names compression method {meth}, which the footer does not')
        return dict(off=off, raw=raw, size=size, method=self.methods[meth - 1] if meth else '', encrypted=enc, block_size=bsz, blocks=blocks)
    def read(self, path, decode=None):
        """A file's bytes, block by block (each block holds block_size raw bytes, the last one the rest). Zlib, LZ4 and Zstd blocks are decoded here (OCTOPATH TRAVELER II: Zlib, BRAVELY DEFAULT II: Zstd); any other
        method needs decode(block bytes, raw length) → bytes: the game's own decoder in the Mac host (shader_split.py oodle); Octopath Traveler 0's archives go through the Oodle job instead"""
        e = self.entry(path)
        if e.get('deleted'): raise ValueError(f'{self.path}: {path} is a deleted pak entry')
        raw = cast(int, e['raw'])
        # The result must fit in one Python bytes object. Zstd also needs a representable one-byte overrun check.
        if not 0 <= raw < sys.maxsize: raise ValueError(f'{self.path}: {path} has an out-of-range raw size {raw:#x}')
        if not e['method']: return self.read_at(cast(int, e['off']) + self.stored_header, e['size'], e['encrypted'])
        import zlib
        bad = (zlib.error,)   # a block its decoder refuses
        if e['method'] == 'Zlib': decode = zlib_block
        elif e['method'] == 'Zstd':
            zstd = zstd_mod()
            decode = zstd_block; bad = (zstd.ZstdError,)
        elif e['method'] == 'LZ4': decode = lz4_block; bad = (ValueError,)
        elif not decode: raise ValueError(f'{path} is {e["method"]}-compressed in the pak')
        out, left = [], raw
        bsz = left if len(e['blocks']) == 1 else cast(int, e['block_size'])
        if len(e['blocks']) > 1 and bsz <= 0: raise ValueError(f'{self.path}: {path} has non-positive block size {bsz:#x}')
        for i, (s, n) in enumerate(e['blocks']):
            k = min(left, bsz)
            try: b = decode(self.read_at(e['off'] + s, n, e['encrypted']), k)
            except bad as x: raise ValueError(f'{self.path}: {path} block {i} does not decode ({x})') from None
            if len(b) != k: raise ValueError(f'{self.path}: {path} block {i} decodes to {len(b):#x} bytes, not {k:#x}')
            out.append(b); left -= k
        if left: raise ValueError(f'{self.path}: {path} decoded {raw - left:#x} bytes, not {raw:#x}')
        return b''.join(out)

def zlib_block(b, k):
    """A Zlib block of k raw bytes: inflated no further than k (a damaged stream could inflate about 1,000 times its size), short when the stream ends early"""
    import zlib
    z = zlib.decompressobj(); out = z.decompress(b, max(k, 1))   # (a max_length of 0 means no limit)
    if not z.eof: raise zlib.error(f'the stream does not end within its {k:#x} raw bytes')
    return out

def archive(b, what='shader code archive') -> dict:
    """A shader code archive's tables: {'maps': [(first index, count)], 'shaders': [(offset, size, raw size, frequency)], 'indices': [...], 'code': start of the code}; what names it in errors"""
    r = R(b, what=what)
    if r.take('<I') != ARCHIVE_VERSION: raise ValueError('not a version 2 shader code archive')
    nmap = r.take('<I'); r.raw(20 * nmap); nsh = r.take('<I'); r.raw(20 * nsh)
    maps = [r.take('<IIII')[:2] for _ in range(r.take('<I'))]
    shaders = [r.take('<QIIB') for _ in range(r.take('<I'))]
    r.raw(16 * r.take('<I'))
    indices = list(r.array('I', r.take('<I')))
    return dict(maps=maps, shaders=shaders, indices=indices, code=r.o)

def archive_v1_decoded(b, what):
    """Normalize the v1 table of hashes and stored or Zlib-compressed Switch records to v2, without any shader maps."""
    import zlib
    r = R(b, what=what)
    if r.take('<I') != 1: raise ValueError(f'{what}: expected a version 1 shader archive')
    count, = r.array('I', 1)
    r.need(37 * count)
    code = r.o + 37 * count
    hashes, entries, decoded = bytearray(), bytearray(), bytearray()
    max_decoded = 1032 * (len(b) - code)   # the maximum Deflate expansion, also bounding repeated references to the same bytes
    for i in range(count):
        hashes.extend(r.raw(20))
        off, size, raw, freq = r.take('<QIIB')
        if (not 0 < size <= raw <= 32 << 20 or code + off + size > len(b) or freq not in FREQ
                or raw > 1032 * size or len(decoded) + raw > max_decoded):
            raise ValueError(f'{what}: invalid version 1 shader entry {i}')
        shader = b[code + off:code + off + size]
        if size != raw:
            z = zlib.decompressobj()
            try: shader = z.decompress(shader, raw + 1)
            except zlib.error as e: raise ValueError(f'{what}: shader {i} does not decode ({e})') from None
            if not z.eof or z.unused_data or len(shader) != raw:
                raise ValueError(f'{what}: shader {i} does not decode to {raw:#x} bytes')
        if not shader.startswith(b'LSLG'): raise ValueError(f'{what}: shader {i} is missing its LSLG header')
        entries.extend(struct.pack('<QIIB', len(decoded), raw, raw, freq))
        decoded.extend(shader)
    return (struct.pack('<III', ARCHIVE_VERSION, 0, count) + hashes + struct.pack('<II', 0, count)
            + entries + bytes(8) + decoded)

def decoded_archive(b, raws):
    """The archive with every shader replaced by its decoded bytes (raws, in entry order): the same tables, each entry's size = its raw size, the code laid out again
    (the preload entries keep their old file ranges; only the shader tools read these copies)"""
    a = archive(b); r = R(b, what='shader code archive'); r.take('<I')
    for elem in (20, 20, 16): r.raw(elem * r.take('<I'))
    head, ents_at = b[:r.o + 4], r.o + 4; n = len(a['shaders']); tail_at = ents_at + 17 * n
    ents, off = bytearray(), 0
    for (_, _, raw, fr), d in zip(a['shaders'], raws):
        if len(d) != raw: raise ValueError(f'decoded shader of {len(d)} bytes, the archive says {raw}')
        ents += struct.pack('<QIIB', off, raw, raw, fr); off += raw
    return head + bytes(ents) + b[tail_at:a['code']] + b''.join(raws)

def lz4_shaders(b, a):
    """Decode an LZ4 shader archive after checking that each compressed record expands to its declared size as LSLG or as a Switch 2 Sage record.
    Return None for archives that need the game's Oodle decoder, such as OCTOPATH TRAVELER 0's."""
    out = []
    for off, size, raw, _ in a['shaders']:
        c = b[a['code'] + off:a['code'] + off + size]
        if size == raw: out.append(c); continue
        try: d = lz4_block(c, raw)
        except ValueError: return None
        if not d.startswith(b'LSLG') and sage_record(d) is None: return None
        out.append(d)
    return out

TOC_MAGIC, IO_SHADER_LIBRARY, IO_SHADER_CODE = b'-==--==--==--==-', 8, 9   # EIoChunkType in Unreal Engine 5 (TOC version 4 and later; 4.27 numbers its chunk types otherwise)
IO_EXPORT_BUNDLE, IO_EXPORT_BUNDLE_427 = 1, 2   # a cooked package's exports: EIoChunkType in Unreal Engine 5 (TOC version 4 and later), in Unreal Engine 4.27 (TOC version 3)

def _ucas_paths(path, parts):
    base = path[:-5] if path.endswith('.utoc') else path
    return [base + ('.ucas' if not k else f'_s{k}.ucas') for k in range(max(parts, 1))]

def toc_ucas_paths(path):
    """Partition .ucas paths referenced by an IoStore .utoc, reading only the 144-byte TOC header."""
    try:
        with open(path, 'rb') as f:
            head = f.read(144)
        if len(head) >= 56 and head[:16] == TOC_MAGIC:
            nparts = struct.unpack_from('<I', head, 52)[0]
            return _ucas_paths(os.fspath(path), nparts)
    except OSError:
        pass
    return _ucas_paths(os.fspath(path), 1)

class Toc:
    """An IoStore container: the .utoc's chunk table and compression blocks, the data in the .ucas beside it (<name>_s<n>.ucas for partitions after the first). A chunk is a range of the
    container's uncompressed stream, which is cut into blocks of one size, each stored or compressed on its own (method index 0 = stored, else the TOC's method names from 1).
    Header (FIoStoreTocHeader, 144 bytes): magic, u8 version, u8, u16, u32 header size, entry count, block count, block entry size (12), method count, method name length, block size,
    directory index size, partition count, u64 container ID, encryption key GUID (16), u8 flags (1 compressed, 2 encrypted, 4 signed, 8 indexed), u8, u16, u32 perfect hash seed count,
    u64 partition size, u32 count of chunks without a perfect hash, then reserved words. After it: chunk IDs (12 bytes: u64 hash, u16 index, u8, u8 type), offsets and lengths
    (5 + 5 bytes, big-endian), the perfect hash seeds and overflow list (u32 each), the blocks (5-byte offset, 3-byte stored size, 3-byte raw size, u8 method; little-endian), the method names"""
    def __init__(self, path, key=None):
        b = open(path, 'rb').read()
        if b[:16] != TOC_MAGIC: raise ValueError(f'{path}: not an IoStore TOC')
        self.path, self.key, self.version = path, key, b[16]
        hsz, n, nblk, bsz, nmeth, mlen, self.block_size, dsz, nparts = struct.unpack_from('<9I', b, 20)
        if bsz != 12: raise ValueError(f'{path}: compression block entries of {bsz} bytes')
        self.encrypted, self.parts = b[80] >> 1 & 1, nparts
        self.key_guid = b[64:80]
        nseeds = struct.unpack_from('<I', b, 84)[0] if self.version >= 4 else 0
        self.part_size = struct.unpack_from('<Q', b, 88)[0] if self.version >= 3 and nparts > 1 else 1 << 64
        nover = struct.unpack_from('<I', b, 96)[0] if self.version >= 5 else 0
        o = hsz; self.ids = [b[o + 12 * i:o + 12 * i + 12] for i in range(n)]; o += 12 * n
        self.ranges = [(int.from_bytes(b[o + 10 * i:o + 10 * i + 5], 'big'), int.from_bytes(b[o + 10 * i + 5:o + 10 * i + 10], 'big')) for i in range(n)]; o += 10 * n + 4 * nseeds + 4 * nover
        self.blocks = []
        for i in range(nblk):
            e = b[o + 12 * i:o + 12 * i + 12]
            self.blocks.append((int.from_bytes(e[:5], 'little'), int.from_bytes(e[5:8], 'little'), int.from_bytes(e[8:11], 'little'), e[11]))
        o += 12 * nblk
        self.methods = [b[o + mlen * i:o + mlen * (i + 1)].rstrip(b'\0').decode('latin1') for i in range(nmeth)]
        o += mlen * nmeth
        # the directory index follows unless a signature comes first (flag 4); an encrypted container's (flag 2) is encrypted with the data's key (DRAGON BALL Sparking! ZERO), b'' without it
        d = b[o:o + dsz] if b[80] & 8 and not b[80] & 4 else b''
        self.dir_index = (aes_decrypt(key, d + bytes(-len(d) % 16))[:len(d)] if key else b'') if d and self.encrypted else d
        self.index = {c: i for i, c in enumerate(self.ids)}; self.files = {}
    def of_type(self, t):
        """Indices of the chunks of one EIoChunkType (Unreal Engine 5 numbering: TOC version 4 and later)"""
        return [i for i, c in enumerate(self.ids) if c[11] == t] if self.version >= 4 else []
    def export_bundles(self):
        """Indices of the cooked packages' export chunks: chunk type 2 in Unreal Engine 4.27's numbering (TOC version 3 and before), 1 in Unreal Engine 5's"""
        t = IO_EXPORT_BUNDLE if self.version >= 4 else IO_EXPORT_BUNDLE_427
        return [i for i, c in enumerate(self.ids) if c[11] == t]
    def ucas_paths(self):
        return _ucas_paths(self.path, self.parts)
    def names(self):
        """{chunk index: file path} from the directory index (FIoDirectoryIndexResource: mount point, directories {name, first child, next sibling, first file}, files {name, next file,
        chunk index}, string table; 0xffffffff ends a list), joined to the mount point with its leading ../ removed, as shader_split.py labels a pak's files (DRAGON BALL Sparking! ZERO's
        pakchunk2-17 mount at ../../../SparkingZERO/Content/L10N/<language>/…, the others at ../../../); {} when the container has none"""
        if not self.dir_index: return {}
        r = R(self.dir_index, what=f'{self.path}: the directory index'); mount = r.fstr()
        dirs = [r.take('<4I') for _ in range(r.count())]; files = [r.take('<3I') for _ in range(r.count())]
        strs = [r.fstr() for _ in range(r.count())]
        out, none = {}, 0xffffffff; todo = [(0, '')] if dirs else []
        while todo:
            d, at = todo.pop(); name, child, sib, f = dirs[d]
            here = at + strs[name] + '/' if name != none else at
            if sib != none: todo.append((sib, at))
            if child != none: todo.append((child, here))
            while f != none: nm, f, chunk = files[f]; out[chunk] = here + strs[nm]
        return {c: re.sub(r'^(\.\./)+', '', posixpath.normpath(mount + v)) for c, v in out.items()}   # / on every host so ../ strips and labels match profile shader_groups
    def ucas(self, part):
        if part not in self.files: self.files[part] = open(self.path[:-5] + ('.ucas' if not part else f'_s{part}.ucas'), 'rb')
        return self.files[part]
    def read(self, i, decode=None):
        """Chunk i's bytes; Oodle blocks need decode(block bytes, raw length) → bytes (the game's own decoder, OodleHost)"""
        # TOC metadata is unencrypted. Check the selected chunk here: a patch can replace an encrypted library or refer to an encrypted group-only container.
        if self.encrypted and not self.key: raise ValueError(f'{self.path}: the container is encrypted and no key was given')
        off, ln = self.ranges[i]; first = off // self.block_size; out = []
        for k in range(first, (off + ln - 1) // self.block_size + 1 if ln else first):
            at, size, raw, m = self.blocks[k]; f = self.ucas(at // self.part_size); f.seek(at % self.part_size)
            d = f.read((size + 15) & ~15 if self.encrypted else size)
            if self.encrypted: d = aes_decrypt(self.key, d)[:size]
            meth = self.methods[m - 1] if m else ''
            if not meth: out.append(d[:raw])
            elif meth == 'Oodle':
                if not decode: raise ValueError(f'{self.path}: chunk {i} is Oodle-compressed and no decoder was given')
                out.append(decode(d, raw))
            elif meth == 'Zlib': import zlib; out.append(zlib.decompress(d))
            elif meth == 'LZ4': out.append(lz4_block(d, raw, where=self.path))
            else: raise ValueError(f'{self.path}: compression method {meth} is not read')
        s = off - first * self.block_size
        return b''.join(out)[s:s + ln]

def io_library_name(toc, i, names):
    """A shader library chunk's archive name: Unreal makes its chunk ID from CityHash64 of "<library>-<format>" lowercased, in UTF-16 (FINAL FANTASY RESONANCE: global-sf_glsl_switch-sp_glsl_switch
    → be76feab0415c156, the hash's bytes in memory order), names = the candidate "ShaderArchive-<library>-<format>" names (the RomFS manifests list them); a chunk none matches is named by its ID"""
    h = toc.ids[i][:8]
    for n in names:
        if city64(n[len('ShaderArchive-'):].lower().encode('utf-16-le')).to_bytes(8, 'little') == h: return n
    return f'ShaderArchive-IoStore-{h.hex()}'

def _io_library_tables(r: R, hash_size: int):
    maph = r.raw(hash_size * r.take('<I'))
    nsh = r.take('<I'); shh = r.raw(hash_size * nsh)
    gids = [r.raw(12) for _ in range(cast(int, r.take('<I')))]
    maps = [r.take('<II') for _ in range(cast(int, r.take('<I')))]
    n = r.take('<I'); ents = r.array('Q', n)
    groups = [r.take('<IIII') for _ in range(cast(int, r.take('<I')))]
    idx = r.array('I', r.take('<I'))
    if r.o != len(r.b) or n != nsh or len(gids) != len(groups): raise ValueError(f'{r.what} does not parse with {hash_size}-byte hashes')
    return maph, shh, gids, maps, ents, groups, idx

def _widen_io_hashes(hashes):
    """Append 12 zero bytes to each xxHash64 for the version 2 archive."""
    return b''.join(hashes[k:k + 8] + bytes(12) for k in range(0, len(hashes), 8))

def io_archive(toc, i, decode, chunk=None):
    """An IoStore shader library (FIoStoreShaderCodeArchive) as a version 2 shader code archive with every shader decoded, the form the shader tools read.
    The library chunk: u32 version (1), shader map hashes, shader hashes (20-byte SHA-1 in FINAL FANTASY RESONANCE, 8-byte xxHash64 in Godzilla), the shader groups' chunk IDs (12 each),
    shader map entries {u32 first index, u32 shader count},
    shader entries (u64: frequency in bits 0-3, group in 4-33, offset in the group's decoded bytes from bit 34), group entries {u32 first index, u32 shader count, u32 raw size, u32 stored size},
    shader indices (u32): each a u32 count and its elements. Each group is one ShaderCode chunk holding its shaders end to end, Oodle-compressed as a whole when its stored size is below its raw
    size (FINAL FANTASY RESONANCE: 5,919 groups of 74,244 shaders); a shader runs to the next shader's offset in its group, or to the group's end. chunk(chunk ID) → (container, index) looks a
    group up in every container under the RomFS: a patch container's library lists the groups it did not change from the base container's"""
    r = R(toc.read(i, decode), what=f'{toc.path}: shader library chunk {i}')
    if r.take('<I') != 1: raise ValueError(f'{toc.path}: shader library chunk {i} is not version 1')
    try:
        maph, shh, gids, maps, ents, groups, idx = _io_library_tables(r, 20)
    except ValueError:
        r.o = 4   # The version is shared by both layouts.
        maph, shh, gids, maps, ents, groups, idx = _io_library_tables(r, 8)
        maph, shh = _widen_io_hashes(maph), _widen_io_hashes(shh)
    n = len(ents)
    code: list[bytes | None] = [None] * n
    for g, (gid, (first, cnt, raw, stored)) in enumerate(zip(gids, groups)):
        owner = chunk(gid) if chunk else (toc, toc.index.get(gid))
        if not owner or owner[1] is None: raise ValueError(f'{toc.path}: shader group {g} ({gid.hex()}) is in no container under the RomFS')
        d = owner[0].read(owner[1], decode)
        if len(d) != stored: raise ValueError(f'{toc.path}: shader group {g} is {len(d)} bytes, its entry says {stored}')
        if stored < raw: d = decode(d, raw)
        mine = sorted(((ents[s] >> 34, s) for s in idx[first:first + cnt]))
        for (at, s), (nxt, _) in zip(mine, mine[1:] + [(raw, None)]):
            if (ents[s] >> 4) & 0x3FFFFFFF != g: raise ValueError(f'{toc.path}: shader {s} is listed in group {g} but names another')
            code[s] = d[at:nxt]
    if any(c is None for c in code): raise ValueError(f'{toc.path}: {sum(c is None for c in code)} shaders in no group')
    shaders = cast(list[bytes], code)
    out, off = bytearray(struct.pack('<II', ARCHIVE_VERSION, len(maph) // 20) + maph + struct.pack('<I', n) + shh + struct.pack('<I', len(maps))), 0
    for a, c in maps: out += struct.pack('<IIII', a, c, 0, 0)
    out += struct.pack('<I', n)
    for e, c in zip(ents, shaders): out += struct.pack('<QIIB', off, len(c), len(c), e & 0xF); off += len(c)
    out += struct.pack('<I', 0) + struct.pack(f'<I{len(idx)}I', len(idx), *idx)
    return bytes(out) + b''.join(shaders)

def mount_order(path):
    """A container's place in the mount stack: the game's container first, then the numbered patch chunks in order. A chunk ID that two containers both have resolves to the later container, as in
    the engine: the update's Glow-Switch_0_P.utoc (LEGO Horizon Adventures) carries the shader libraries' full tables with the base container's Glow-Switch.utoc, and lists the groups it did not
    change with that container's chunk IDs"""
    m = re.search(r'(?:_(\d+))?_P\.utoc$', os.path.basename(path), re.IGNORECASE)
    return (1, int(m.group(1) or 0), path) if m else (0, 0, path)

def io_tocs(romfs):
    """Every IoStore container under the RomFS, in mount order (mount_order): the base game's, then its patch chunks. A shader library's groups may live in any of them. TOC metadata needs no
    key; Toc.read refuses encrypted data when a selected library or group would have to be read"""
    out = []
    for dp, _, fs in os.walk(romfs):
        for f in fs:
            if not f.endswith('.utoc'): continue
            try: out.append(Toc(os.path.join(dp, f)))
            except (OSError, ValueError, struct.error): pass
    return sorted(out, key=lambda t: mount_order(t.path))

def io_shader_tocs(romfs):
    """The IoStore containers under the RomFS that hold Unreal Engine 5 shader libraries"""
    return [t.path for t in io_tocs(romfs) if t.of_type(IO_SHADER_LIBRARY)]

def archive_names(romfs):
    """The shader code archive names ("ShaderArchive-<library>-<format>") the RomFS's manifests list (Unreal's Manifest_UFSFiles_<platform>.txt)"""
    import re
    names = set()
    for f in os.listdir(romfs):
        if f.startswith('Manifest_') and f.endswith('.txt'):
            names |= set(re.findall(r'(ShaderArchive-[\w-]+?)\.ushaderbytecode', open(os.path.join(romfs, f), encoding='utf-8', errors='replace').read()))
    return sorted(names)

def paks(romfs):
    """Every pak under the RomFS"""
    return sorted(os.path.join(dp, f) for dp, _, fs in os.walk(romfs) for f in fs if f.endswith('.pak'))

def inline_in_containers(path):
    """Whether the containers in a pak's folder hold its cooked packages with their shaders inline: export bundles, the only part shader_split.py ue_legacy_jobs reads and only from this folder, and
    no shader libraries, which every Unreal Engine 5 container with shared shader code has beside its export bundles (FINAL FANTASY RESONANCE)"""
    folder = os.path.dirname(os.path.abspath(path))
    dp, _, fs = next(os.walk(folder), (folder, [], []))
    tocs = []
    for f in fs:
        if not f.endswith('.utoc'): continue
        try: tocs.append(Toc(os.path.join(dp, f)))
        except (OSError, ValueError, struct.error): pass
    return any(t.export_bundles() for t in tocs) and not any(t.of_type(IO_SHADER_LIBRARY) for t in tocs)

def pak_shader_sources(path, key=None):
    """(scan inline packages or adjacent IoStore bundles, try extracting shader archives).
    Version 4 uses the inline scan. Versions 5 to 9 can supply both sources: .ushaderbytecode for extraction, and .uexp, a global shader cache or adjacent inline export bundles.
    Versions 11 and 12 select archives by name and select inline shaders from .uexp or a global cache beside inline export bundles. Content-only paks supply neither.
    A global cache without those bundles still requests archive preparation, which reports the missing material shaders if there are no shared archives.
    Encrypted paks with no key that can hold shared archives are sent for extraction so it can report the missing key."""
    with open(path, 'rb') as f:
        enc, ioff, isz, _, ver = footer(f)
        if ver in (5, 6, 7, 8, 9):
            if enc and not key: return False, True
            pak = Pak(path, key)
            with pak.f:
                archives = any(n.endswith('.ushaderbytecode') and not pak.entry(n).get('deleted') for n in pak.files)
                members = any(n.endswith('.uexp') or os.path.basename(n).startswith('GlobalShaderCache-') for n in pak.files)
            return members or inline_in_containers(path), archives
        if ver in LEGACY: return True, False
        if enc and not key: return False, True
        def at(off, n):   # the index and the full directory index are encrypted alike (Pak.read_at)
            b = read_range(f, off, (n + 15) & ~15 if enc else n, path)
            return aes_decrypt(key, b)[:n] if enc else b
        r = R(at(ioff, isz), what=f'{path}: the index'); r.fstr(); count, _ = r.take('<iQ')
        if not count: return False, False
        if r.take('<i'): r.take('<QQ'); r.raw(20)
        if not r.take('<i'): return False, True
        doff, dsz = r.take('<QQ'); d = at(doff, dsz)
    def indexed(marker):
        return marker.encode('ascii') in d or marker.encode('utf-16-le') in d
    if indexed('.ushaderbytecode\0'): return False, True
    if indexed('.uexp\0'): return True, False
    if indexed('GlobalShaderCache-'):
        inline = inline_in_containers(path)
        return inline, not inline
    return False, False

def inline_shaders(path, key=None):
    """True when the split should scan inline shaders, False for archive extraction alone, None for neither."""
    inline, archives = pak_shader_sources(path, key)
    if inline: return True
    return False if archives else None

def unreal_paks(romfs, inline=None, mains=()):
    """Unreal paks under the RomFS. inline=None lists all parsed paks, True selects the inline scan, False selects archive extraction (pak_shader_sources).
    A mixed v8 or v9 pak appears in both selections. mains: the ExeFS mains whose key opens an encrypted index (Keys)."""
    out, keys = [], Keys(mains)
    for p in paks(romfs):
        try: k = keys(p) if mains else None
        except (OSError, ValueError, struct.error): k = None
        try: scan_inline, extract_archives = pak_shader_sources(p, k)
        except (OSError, ValueError, struct.error): continue   # shorter than a footer, or no Unreal pak
        if inline is None or (scan_inline if inline else extract_archives): out.append(p)
    return out

def pak_archives_need_decoder(romfs, mains=()):
    """Whether any .ushaderbytecode entry in an Unreal pak under romfs uses a pak compression method Pak.read cannot decode in Python (such as Oodle)."""
    keys = Keys(mains)
    for pak in unreal_paks(romfs, inline=False, mains=mains):
        p = Pak(pak, keys(pak))
        with p.f:
            for path in p.files:
                if not path.endswith('.ushaderbytecode'): continue
                e = p.entry(path)
                if not e.get('deleted') and e['method'] not in BUILTIN_METHODS: return True
    return False

def job(romfs, main_nso, work, decode=None):
    """The shader code archives of every pak under the RomFS into <work>/archives, and one Oodle job (<work>/oodle.job) of every compressed shader in them; <work>/job.json lists them.
    The shader libraries of IoStore containers (Unreal Engine 5.6, FINAL FANTASY RESONANCE: no archive in the pak) go there already decoded: their container blocks and shader groups are
    Oodle-compressed, two layers, so they need decode (OodleHost: the game's decoder over a pipe) rather than the job"""
    os.makedirs(os.path.join(work, 'archives'), exist_ok=True)
    keys = Keys([main_nso]); listing, recs = [], []
    tocs = io_tocs(romfs)
    libs = [t for t in tocs if t.of_type(IO_SHADER_LIBRARY)]
    if libs and not decode: raise ValueError(f'{libs[0].path}: IoStore shader libraries need the game\'s decoder (decode)')
    names = archive_names(romfs)
    key_sources = encrypted_pak_indexes(romfs) if libs and any(t.encrypted for t in tocs) else {}
    io_keys = {}
    def keyed(toc):
        if toc.encrypted and toc.key is None:
            guid = toc.key_guid
            if guid not in io_keys:
                pak = key_sources.get(guid)
                if pak is None: raise ValueError(f'{toc.path}: the container is encrypted and no key was given (no pak index with the same encryption GUID)')
                io_keys[guid] = keys(pak)
            toc.key = io_keys[guid]
        return toc

    # Chunk ID → (container, index), newest container first: a patch container's library lists the shader groups it did not change with the base container's chunk IDs
    chunk = {}
    for t in reversed(tocs):
        for k, c in enumerate(t.ids): chunk.setdefault(c, (t, k))
    def group_owner(cid):
        if cid in chunk:
            owner, index = chunk[cid]
            return keyed(owner), index

    seen = set()
    for t in reversed(tocs):
        for i in t.of_type(IO_SHADER_LIBRARY):
            if t.ids[i] in seen: continue   # a library the patch container replaces: its chunk ID is the same, and its tables are the current ones
            seen.add(t.ids[i])
            name = io_library_name(t, i, names) + '.ushaderbytecode'; b = io_archive(keyed(t), i, decode, group_owner)
            open(os.path.join(work, 'archives', name), 'wb').write(b)
            listing.append(dict(name=name, pak=os.path.relpath(t.path, romfs), path=f'chunk {t.ids[i].hex()}', shaders=len(archive(b)['shaders']), compressed=0, compression='IoStore, decoded'))
    for pak in unreal_paks(romfs, inline=False, mains=[main_nso]):
        p = Pak(pak, keys(pak))
        with p.f:
            for path in sorted(x for x in p.files if x.endswith('.ushaderbytecode') and not p.entry(x).get('deleted')):
                b = p.read(path, decode=decode); what = f'{pak}: {path}'; name = os.path.basename(path)
                v1 = b.startswith(b'\x01\0\0\0')
                if v1: b = archive_v1_decoded(b, what)
                a = archive(b, what)
                if v1: comp, how = [], 'v1, decoded'
                else:
                    comp = [i for i, (_, size, raw, _) in enumerate(a['shaders']) if size != raw]
                    raws = lz4_shaders(b, a) if comp else None
                    if raws: b = decoded_archive(b, raws); comp, how = [], 'LZ4'   # decoded here: the Oodle job gets none of them
                    else: how = 'Oodle' if comp else ''
                open(os.path.join(work, 'archives', name), 'wb').write(b)
                for i in comp:
                    off, size, raw, _ = a['shaders'][i]; recs.append((name, i, b[a['code'] + off:a['code'] + off + size], raw))
                listing.append(dict(name=name, pak=os.path.relpath(pak, romfs), path=path, shaders=len(a['shaders']), compressed=len(comp), compression=how))
    with open(os.path.join(work, 'oodle.job'), 'wb') as f:
        f.write(struct.pack('<II', JOB_MAGIC, len(recs)))
        for _, _, c, raw in recs: f.write(struct.pack('<II', len(c), raw)); f.write(c)
    json.dump(dict(archives=listing, records=[(n, i) for n, i, _, _ in recs]), open(os.path.join(work, 'job.json'), 'w'), indent=1)
    return listing, len(recs)

def finish(work, out):
    """The decoded archives into out, from <work>/oodle.job.out (the host's results, in job order)"""
    meta = json.load(open(os.path.join(work, 'job.json')))
    b = open(os.path.join(work, 'oodle.job.out'), 'rb').read() if meta['records'] else struct.pack('<II', OUT_MAGIC, 0)   # no Oodle shader: no host run
    magic, n = struct.unpack_from('<II', b)
    if magic != OUT_MAGIC or n != len(meta['records']): raise ValueError('the job output does not match the job')
    o, dec = 8, {}
    for name, i in meta['records']:
        l = struct.unpack_from('<I', b, o)[0]; o += 4
        if not l: raise ValueError(f'{name}: shader {i} was not decoded')
        dec[(name, i)] = b[o:o + l]; o += l
    os.makedirs(out, exist_ok=True)
    for x in meta['archives']:
        src = open(os.path.join(work, 'archives', x['name']), 'rb').read(); a = archive(src, x['name'])
        raws = [dec.get((x['name'], i)) or src[a['code'] + off:a['code'] + off + size] for i, (off, size, _, _) in enumerate(a['shaders'])]
        tmp = os.path.join(out, x['name'] + '.partial'); open(tmp, 'wb').write(decoded_archive(src, raws)); os.replace(tmp, os.path.join(out, x['name']))
    return [x['name'] for x in meta['archives']]

CTL_MAGIC = b'\x34\x12\x76\x98'
CTL_NVN2 = CTL_MAGIC + b'\xc9\0\0\0'
MAXWELL_SECTION_MIN = 0x708
LSLG_MIN_SIZE = 8 + MAXWELL_SECTION_MIN  # the two length words before the control section and the last word read from it

def _maxwell_sections(s, k, control_size=None):
    if k < 8 or k + MAXWELL_SECTION_MIN > len(s): return None
    nctl, ncode = struct.unpack_from('<I', s, k - 4)[0], struct.unpack_from('<I', s, k + 0x704)[0]
    if control_size is not None and nctl != control_size: return None
    c = k - 4 - ncode
    if c < 4 or struct.unpack_from('<I', s, c - 4)[0] != ncode or k + nctl > len(s): return None
    return s[k:k + nctl], s[c:c + ncode]

def lslg(s):
    """A decoded Switch shader (LSLG): 'LSLG', a stage tag (SV vertex, SP pixel, SC compute, ...), a header with the shader's source name, then u32 code length, the code area,
    u32 control length and the control section (0x880 bytes), and a short tail (24 or 29 bytes). → (tag, control section, code area), or None if the layout differs"""
    if s[:4] != b'LSLG': return None
    sections = _maxwell_sections(s, s.find(CTL_MAGIC))
    if sections is None: return None
    return s[4:6].decode('latin1'), *sections

def lslg_rt_records(s):
    """Read the sequential code areas and control sections in an Unreal LSLG ray shader.

    A hit group can contain two modules. Each RT control section ends with 16 bytes after its metadata.
    """
    first = s.find(CTL_NVN2)
    if first < 8: return None
    end = first + struct.unpack_from('<I', s, first - 4)[0]
    if end > len(s): return None
    controls, pos = [], first
    while pos < end:
        if end - pos < 0x68 or s[pos:pos + 8] != CTL_NVN2 or s[pos + 0x56] != 8: return None
        nmeta, pmeta, ncode = struct.unpack_from('<III', s, pos + 0x5c)
        limit = pos + pmeta + nmeta + 16
        if pmeta < 0x68 or not nmeta or not ncode or limit > end: return None
        controls.append((s[pos:limit], ncode))
        pos = limit
    total = sum(n for _, n in controls)
    pos = first - 4 - total
    if not controls or pos < 4 or struct.unpack_from('<I', s, pos - 4)[0] != total: return None
    records = []
    for ctl, ncode in controls:
        records.append((ctl, s[pos:pos + ncode]))
        pos += ncode
    return records

def raw_record(s):
    """A decoded Switch shader in the untagged layout (Godzilla's Unreal 4.27 and UE 5.5/5.6 IoStore libraries). Code and control use the same length fields as LSLG, with the control section's own +0x20 length
    (0x880, or larger when NV assembly text follows +0x878) matching its record length before the tail. The stage comes from the archive's frequency. → (control section, code area), or None without a unique valid layout."""
    if s[:4] == b'LSLG': return None
    found = None
    for marker in re.finditer(CTL_MAGIC, s):
        k = marker.start()
        if s[k:k + 8] == CTL_NVN2: continue
        sections = _maxwell_sections(s, k)
        if sections is None: continue
        ctl = sections[0]
        if len(ctl) < 0x880 or struct.unpack_from('<I', ctl, 0x20)[0] != len(ctl): continue
        if found is not None: return None
        found = sections
    return found

def sage_record(s):
    """A decoded Switch 2 shader (Unreal Engine 5.4's SP_GLSL_SAGE, Yoshi and the Mysterious Book): a 0x3e-byte header with no magic, u32 name length, the name ("Global/<type>/0:/Engine/Private/<file>.usf|<entry>"),
    u32 code length, the code area (Ampere), u32 control length, the control section (an NVN2 one, version 0xc9) and a tail of 12 bytes. → (name, control section, code area), or None if the layout differs"""
    k = s.find(CTL_NVN2)
    if k < 12 or k + 0x48 > len(s): return None
    nctl, ncode = struct.unpack_from('<I', s, k - 4)[0], struct.unpack_from('<I', s, k + 0x44)[0]
    c = k - 4 - ncode
    if c < 4 or struct.unpack_from('<I', s, c - 4)[0] != ncode or k + nctl > len(s): return None
    return bytes(s[:c - 4]).rstrip(b'\0').rsplit(b'\0', 1)[-1].decode('latin1'), s[k:k + nctl], s[c:c + ncode]

OODLE_BLOCK = re.compile(b'\x8c[\x06\x0a\x0b\x0c]')   # the first bytes of a stream: Kraken, Mermaid, Selkie, Leviathan
def shader_map_entries(d, proved=None):
    """The entries of the FShaderMapResourceCode tables in a cooked package or global shader cache whose shaders Oodle compressed: a count, that many 20-byte hashes, the count again, then
    that many {i32 length, code, i32 raw size, u8 frequency}. A table is found by a first entry's stream and held by its two counts and by the walk over all its entries, as a stream's two first bytes
    turn up inside other data. That is no proof: an entry of a package's export list reads as a one-entry table (OCTOPATH TRAVELER II: name number 1, flags 8, then the 8 bytes of the size 0xb8c and
    the offset 30650). So proved(first row), when given, has the last word, as a decode has for the other streams of a blind scan, and a table it refuses hides nothing that lies inside it.
    → [(offset of the code, length, raw size, frequency)] of the tables that hold"""
    out, end = [], 0
    for m in OODLE_BLOCK.finditer(d):
        i = m.start()
        if i < end or i < 12: continue
        count = int.from_bytes(d[i - 8:i - 4], 'little'); hashes = i - 8 - 20 * count
        if not 1 <= count <= 1 << 20 or hashes < 4 or int.from_bytes(d[hashes - 4:hashes], 'little') != count: continue
        rows, p = [], i - 4
        for _ in range(count):
            if p + 4 > len(d): break
            n = int.from_bytes(d[p:p + 4], 'little'); q = p + 4 + n
            if not 1 <= n or q + 5 > len(d): break
            raw, f = int.from_bytes(d[q:q + 4], 'little'), d[q + 4]
            if not n <= raw <= 1 << 28 or f > 15: break
            rows.append((p + 4, n, raw, f)); p = q + 5
        if len(rows) == count and (proved is None or proved(rows[0])): out += rows; end = p
    return out

if __name__ == '__main__':
    try:
        cmd = sys.argv[1] if len(sys.argv) > 1 else ''
        if cmd == 'list':
            p = Pak(sys.argv[2], Keys([sys.argv[3]])(sys.argv[2]))
            with open(sys.argv[4], 'w') as f:
                f.write('path\traw\tstored\tmethod\tencrypted\tblocks\n')
                for path in sorted(p.files):
                    e = p.entry(path); f.write(f"{path}\t{e['raw']}\t{e['size']}\t{e['method'] or 'none'}\t{e['encrypted']}\t{len(e['blocks'])}\n")
            used = sorted({p.entry(x)['method'] for x in p.files} - {''})
            print(f'pak version {p.version}, mount {p.mount}, {len(p.files)} files, compression {used}')
        elif cmd == 'job':
            dec = OodleHost(*sys.argv[5:7]) if len(sys.argv) > 6 else None
            try: listing, n = job(*sys.argv[2:5], decode=dec)
            finally:
                if dec: dec.close()
            for x in listing: print(f"{x['name']}: {x['shaders']} shaders, {x['compressed']} compressed")
            print(f'{n} records in {os.path.join(sys.argv[4], "oodle.job")}')
        elif cmd == 'finish':
            print('decoded:', ', '.join(finish(*sys.argv[2:4])))
        else: sys.exit(__doc__ or 'usage: uepak.py list | job | finish (see the header)')
    except ValueError as e: sys.exit(f'[RED] {e}')   # a damaged main (nso.Error), pak or archive
