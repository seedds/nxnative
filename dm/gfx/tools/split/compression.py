"""Layer 0 decompression codecs, expansion budgets, Zstd dictionaries, and Oodle worker host."""
from contextlib import suppress
import ctypes
import functools
import gzip
import io
from multiprocessing.util import Finalize
from pathlib import Path
import re
import struct
import subprocess
import tempfile
from typing import NoReturn
import zlib

from decomp import ZSTD_MAGIC, sarc_zs_dicts, zs_dict_id
from romfs import open, os
from shader_binary import field, red, zstd_mod

NEST = 16   # archives in archives scan_blob opens (SARC, PlatinumGames' DAT): real files nest a few. A damaged or crafted one could nest one per header's length, or have every
            # member point at the same inner archive, its work doubling with each level. Two budgets start at NEST times the file: left[0], the members a file's archives open,
            # each counted by what it takes up in its archive, and left[1], what compressed members expand to (shared across the whole file). A decoded compressed member gives
            # only its own subtree a traversal budget for its remaining levels without crediting siblings or growing left[1]. Counting a Yaz0 member by what it expands to in the
            # first budget paid twice for the same bytes, once for the member and once for its members (GitHub issue #640: Mario Kart 8 Deluxe's UI/<lang>/race.sarc, 204 KB, holds
            # one layout archive that expands 9 times, which then added up to 18 times the file)
NSGZ_MAX = 16 << 20   # top-level expansion floor (matches fuzzlib.allowed); sparse BNSH controls compress 30x+, past NEST * len(d)
GZIP_FLOOR = 1 << 30   # ungzip's budget for any file: deflate reaches about 1000x on repetitive data, and a file over budget counts as unreadable, which stops a registered game's build even if it holds no shaders
LZ4_FRAME_MAGIC = bytes.fromhex('04224d18')   # the frame of HAL's other .cmp container (the ubin/ map data)
EMZ = b'#EMZ'
ZLIB_HEAD = re.compile(b'\x78[\x01\x5e\x9c\xda]')

YAZ0_RUNS = tuple((len(r[0]), tuple(map(len, r[1:]))) for r in (format(h, '08b').split('0') for h in range(256)))   # a group header's literal runs: before its first back-reference, and after each one
YAZ0_REF = tuple((b >> 4 and (b >> 4) + 2, ((b & 15) << 8) + 1) for b in range(256))   # a back-reference's first byte: its length (0: one more byte + 0x12) and its distance less the second byte
YAZ0_RATIO = 91   # the most one byte of a Yaz0 stream decodes to: a back-reference of 3 bytes copies at most 0x111
_YAZ0_NATIVE = os.environ.get('DM_YAZ0_NATIVE') != '0'   # False when DM_YAZ0_NATIVE=0, in fuzz_shader_split, or in workers after a failed parent build

ZDICTS = {}   # zstd dictionaries by ID (given when the pool starts)
_ZD = {}      # digested ZstdDict objects in this process

_OODLE = None
_OODLE_FIN = None


def configure_compression(zdicts, yaz0_ok=True):
    """Configure process-local zstd dictionaries and native Yaz0 state for a worker."""
    global ZDICTS, _ZD, _YAZ0_NATIVE
    ZDICTS = zdicts
    _ZD = {}
    _YAZ0_NATIVE = yaz0_ok


def shutdown():
    """Release process-local decompression helpers (Oodle worker host)."""
    oodle_stop()


def _oodle_close(p):
    """Close a DM_OODLE_SERVE host's pipes and reap it; a host that died before flush() leaves the request in stdin's buffer, so closing stdin can raise BrokenPipeError (or OSError EINVAL on Windows) while still closing the pipe."""
    for f in (p.stdin, p.stdout):
        if f and not f.closed:
            with suppress(OSError): f.close()
    p.wait()


def oodle_stop():
    global _OODLE, _OODLE_FIN
    if _OODLE_FIN is not None: _OODLE_FIN.cancel(); _OODLE_FIN = None
    if _OODLE is None: return
    p, err = _OODLE; _OODLE = None
    if p is not None: _oodle_close(p)
    err.close()


def oodle_ask(comp, n, *, legacy_lzna=False):
    """The game's own decoder: OodleLZ_Decompress (Trinity's packs are Oodle Mermaid, Pokémon Legends: Arceus's GFPAK entries Oodle Kraken, and Oodle is linked into main), or LZ5_decompress_safe (DRAGON QUEST XI S's legacy Unreal paks):
    one Mac host per worker process in its tool mode (dm/host/hle_oodle.c, DM_OODLE_SERVE), fed over a pipe. DM_OODLE_HOST = the host, DM_OODLE_MODULES = the rewritten modules it loads
    (the NSP script sets both for a game with Trinity packs, Oodle PKZ or GFPAK entries, Anvil / Scimitar forges, or legacy Unreal paks, profile_guess.py shader_sources). → (the decoded bytes or None, the host is gone)"""
    global _OODLE, _OODLE_FIN
    if _OODLE is None:
        host, mods = os.environ.get('DM_OODLE_HOST'), os.environ.get('DM_OODLE_MODULES')
        if not host or not mods: red('Oodle- or LZ5-compressed game files: set DM_OODLE_HOST (the Mac host, make -C dm/host GAME=<id> dmhost) and DM_OODLE_MODULES (the rewritten modules) to decode them with the game\'s own decoder')
        err = tempfile.TemporaryFile()
        _OODLE = (subprocess.Popen([host, mods], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, env=dict(os.environ, DM_OODLE_SERVE='1')), err)
        _OODLE_FIN = Finalize(None, oodle_stop, exitpriority=0)
    p, err = _OODLE
    if p is None: return None, True
    stdin, stdout = p.stdin, p.stdout
    assert stdin is not None and stdout is not None
    try:
        request = n | (1 << 63) if legacy_lzna else n   # hle_oodle.c DM_OODLE_SERVE
        stdin.write(struct.pack('<QQ', len(comp), request)); stdin.write(comp); stdin.flush()
        got = struct.unpack('<Q', stdout.read(8))[0]
    except (OSError, struct.error):   # a host that has exited: BrokenPipeError on macOS, OSError EINVAL on Windows
        _oodle_close(p); _OODLE = (None, err)
        return None, True
    if got == n:
        body = stdout.read(n)
        if len(body) == n: return body, False
        _oodle_close(p); _OODLE = (None, err)
        return None, True
    return None, got != 0   # 0: the decoder refused the stream, and the host goes on


def oodle_said():   # what the host wrote so far
    assert _OODLE
    _OODLE[1].seek(0)
    return _OODLE[1].read().decode(errors='replace')


def oodle_red(comp, n) -> NoReturn:
    red(f'the game\'s decoder in the Mac host failed on a {len(comp)} → {n} byte stream; ---- host output ----\n' + oodle_said()[-3000:])


def oodle(comp, n, *, legacy_lzna=False):
    s, _ = oodle_ask(comp, n, legacy_lzna=legacy_lzna)
    if s is None: oodle_red(comp, n)
    return s


def oodle_supposed(comp, n):
    """A stream a blind scan only supposes (uepak.shader_map_entries): None when the decoder refuses it, or main has no decoder to refuse it (hle_oodle.c lzd_find: OCTOPATH TRAVELER's Unreal 4.18 links no
    Oodle). A host that is gone for any other reason is red, as it says nothing about the stream"""
    s, gone = oodle_ask(comp, n)
    if gone and 'no streaming decoder to find' not in oodle_said(): oodle_red(comp, n)
    return s


def ungzip(d, label):
    """Validate every gzip member and bound decoded bytes before looking for shader containers."""
    limit = max(GZIP_FLOOR, NEST * len(d))
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(d)) as stream: out = stream.read(limit + 1)
    except (OSError, EOFError, zlib.error) as e: red(f'{label}: invalid gzip stream ({e})')
    if len(out) > limit: red(f'{label}: gzip stream expands beyond its {limit:#x} byte budget')
    return out


@functools.cache
def yaz0_native():
    """dm_yaz0 of dm/gfx/tools/yaz0.c through ctypes, or None where disabled (DM_YAZ0_NATIVE=0) or where it cannot be built or loaded (native_c.load): yaz0 then decodes in Python alone, with the same output"""
    if os.environ.get('DM_YAZ0_NATIVE') == '0': return None
    import native_c
    src = Path(__file__).resolve().parents[1] / 'yaz0.c'
    lib = native_c.load(str(src))
    if lib is None: return None
    f = lib.dm_yaz0; f.restype = ctypes.c_int; f.argtypes = (ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t)
    return f


def yaz0(s, label='Yaz0'):
    """Yaz0 decompression (Super Mario 3D World + Bowser's Fury: almost all of RomFS is .szs = SARC wrapped in Yaz0; Breath of the Wild's base RomFS: 31,304 Yaz0 files, 15.7 GB decoded).
    Group header bits: 1 = one literal byte; 0 = back-reference, 2 bytes {length high nibble, 12-bit distance} (distance + 1); length 0 reads one more byte + 0x12, else + 2. Overlapping copies are expanded by their period.
    The C decoder (yaz0.c) runs where it builds, into n bytes only when the stream can decode to that many (YAZ0_RATIO: a damaged header allocates no more than the item-by-item loop
    could reach). The Python decoder below runs where it does not, when DM_YAZ0_NATIVE=0, and after any failure of the C one, which gives no message: the same output and the same errors either way.
    In Python, whole groups go in batches: past the first 0x1000 bytes (no distance reaches before the start), g groups that can neither read past the stream (a group reads at most 1 + 8 * 3 bytes) nor pass n
    (it writes at most 8 * 0x111), each literal run one slice (YAZ0_RUNS). The rest, the start, the end and a damaged stream, goes item by item, with the same output and errors.
    About 70 MB/s per core in Python and 1,115 MB/s in C on Breath of the Wild's files (M5 Pro, Python 3.13; 79% of their items are literals, 31% of their headers 0xff)"""
    n = int.from_bytes(s[4:8], 'big'); slen = len(s)
    if _YAZ0_NATIVE and n and n <= YAZ0_RATIO * (slen - 16) and (dec := yaz0_native()):
        out = bytearray(n); src = s if isinstance(s, bytes) else bytes(s)
        if not dec(src, slen, ctypes.byref(ctypes.c_char.from_buffer(out)), n): return bytes(out)
    out = bytearray(); si = 16
    try:
        while len(out) < n:
            o = len(out)
            if o >= 0x1000 and (g := min((slen - si) // 25, (n - o) // 0x888)) > 0:
                for _ in range(g):
                    k, rest = YAZ0_RUNS[s[si]]; si += 1
                    if k: out += s[si:si + k]; si += k; o += k
                    for k in rest:
                        ln, dist = YAZ0_REF[s[si]]; dist += s[si + 1]
                        if ln: si += 2
                        else: ln = s[si + 2] + 0x12; si += 3
                        st = o - dist; o += ln
                        out += out[st:st + ln] if dist >= ln else (out[st:] * (ln // dist + 1))[:ln]
                        if k: out += s[si:si + k]; si += k; o += k
                continue
            h = s[si]; si += 1
            for _ in range(8):
                if h & 0x80:
                    out.append(s[si]); si += 1
                else:
                    b1, b2 = s[si], s[si + 1]; si += 2
                    dist, ln = ((b1 & 15) << 8 | b2) + 1, b1 >> 4
                    if ln: ln += 2
                    else: ln = s[si] + 0x12; si += 1
                    st = len(out) - dist
                    if st < 0: red(f'{label}: a back-reference at {si:#x} reaches {-st:#x} bytes before the start')
                    out += out[st:st + ln] if dist >= ln else (out[st:] * (ln // dist + 1))[:ln]
                if len(out) >= n: break
                h <<= 1
    except IndexError: red(f'{label}: the Yaz0 stream ends at {len(s):#x} with {len(out):#x} of its {n:#x} bytes decoded')
    return bytes(out[:n])


def zs_dicts(romfs):
    """Tears of the Kingdom compresses its RomFS files with zstd dictionaries (the frame header names one, ID 1 for the shader packages). They ship as Pack/ZsDic.pack.zs:
    a SARC (itself plain zstd) of *.zsdic files, each a zstd dictionary (magic 0xEC30A437, then its ID). → {ID: dictionary}; {} without that file (Mario's .zs are plain zstd)"""
    p = os.path.join(romfs, 'Pack/ZsDic.pack.zs')
    if not os.path.exists(p): return {}
    with open(p, 'rb') as fh:
        d = zstd_mod().decompress(fh.read())
    try:
        return sarc_zs_dicts(d, '/Pack/ZsDic.pack.zs')
    except ValueError as e:
        red(str(e))


def unzs_dict(d, did, where):
    """zstd frames that name dictionary did, decompressed with it from ZDICTS"""
    zstd = zstd_mod()
    if did not in ZDICTS: red(f'{where}: a frame needs zstd dictionary {did}, which Pack/ZsDic.pack.zs does not have')
    if did not in _ZD: _ZD[did] = zstd.ZstdDict(ZDICTS[did])
    return zstd.decompress(d, zstd_dict=_ZD[did])


def unzs(path):
    """Decompress all frames in process, using the dictionary from ZDICTS if the file names one."""
    with open(path, 'rb') as f: d = f.read()
    did = zs_dict_id(d)
    if not did: return zstd_mod().decompress(d)
    return unzs_dict(d, did, path)


def zstd_frame_len(d, p):
    """Stored length of the zstd frame at p, from its header and block headers (RFC 8878: frame header descriptor {bits 0-1 dictionary ID size, bit 2 checksum, bit 5 single segment,
    bits 6-7 content size}; 3-byte block headers {bit 0 last, bits 1-2 type (1 = RLE: one stored byte), bits 3-23 size})"""
    fhd = d[p + 4]; single = fhd >> 5 & 1
    q = p + 5 + (1 - single) + (0, 1, 2, 4)[fhd & 3] + ((single, 2, 4, 8)[fhd >> 6])
    while True:
        h = int.from_bytes(d[q:q + 3], 'little'); q += 3 + (1 if h >> 1 & 3 == 1 else h >> 3)
        if h & 1: return q + 4 * (fhd >> 2 & 1) - p


def frame_size(f):
    """The uncompressed size a zstd or LZ4 frame header records, None when it records none"""
    if f[:4] == LZ4_FRAME_MAGIC:   # FLG, BD, then the 8-byte content size when FLG bit 3 is set
        return int.from_bytes(f[6:14], 'little') if len(f) > 14 and f[4] & 8 else None
    fhd = f[4] if len(f) > 5 else 0
    single, n = fhd >> 5 & 1, (fhd >> 5 & 1, 2, 4, 8)[fhd >> 6]   # a single-segment frame always records it (1 byte at least), others only with a size flag
    if not n: return None
    o = 6 - single + (0, 1, 2, 4)[fhd & 3]   # after the window descriptor and the dictionary ID
    return int.from_bytes(f[o:o + n], 'little') + (256 if n == 2 else 0)


def nested_zstd(d, label, limit):
    """Decode one or more concatenated zstd frames within a byte budget."""
    zstd = zstd_mod(); parts = []; rem = limit; view = d
    while view:
        if view[:4] != ZSTD_MAGIC: red(f'{label}: incomplete or trailing data in a nested zstd frame')
        did = zs_dict_id(view)
        if did:
            if did not in ZDICTS: red(f'{label}: a frame needs zstd dictionary {did}, which Pack/ZsDic.pack.zs does not have')
            if did not in _ZD:
                try: _ZD[did] = zstd.ZstdDict(ZDICTS[did])
                except (zstd.ZstdError, ValueError) as e: red(f'{label}: invalid zstd dictionary {did} ({e})')
        declared = frame_size(view)
        if declared is not None and declared > rem: red(f'{label}: zstd archive members expand to more than {NEST} times the file')
        dec = zstd.ZstdDecompressor(zstd_dict=_ZD[did]) if did else zstd.ZstdDecompressor()
        try: chunk = dec.decompress(view, max_length=rem + 1)
        except zstd.ZstdError as e: red(f'{label}: invalid nested zstd frame ({e})')
        if len(chunk) > rem or not dec.eof and not dec.needs_input:
            red(f'{label}: zstd archive members expand to more than {NEST} times the file')
        if not dec.eof: red(f'{label}: incomplete or trailing data in a nested zstd frame')
        parts.append(chunk); rem -= len(chunk); view = dec.unused_data
    return parts[0] if len(parts) == 1 else b''.join(parts)


def unsized(d, where):
    """A size-prefixed frame (HAL's .cmp containers, Kirby and the Forgotten Land): a 4-byte little-endian uncompressed size, then a zstd frame (with a dictionary as for a zstd file)
    or an LZ4 frame (its ubin/ map data) → the frame decompressed. Bytes whose frame header records another size are not such a container and are returned as they are (Tears of the
    Kingdom's 1,202 Cave/…/C.crbin.<hash>/*.quad files: the word before the frame is that hash). A frame that records none must decompress to exactly the prefix's size; one that does not,
    or does not decompress, is reported and returned as it is. So is a dictionary ZDICTS does not have, rather than stopping the split as for a zstd file: the ID may be any bytes after a magic at +4"""
    n, f = struct.unpack_from('<I', d)[0], d[4:]
    if frame_size(f) not in (None, n): return d
    did = zs_dict_id(f)
    try:
        if f[:4] == LZ4_FRAME_MAGIC:
            import lz4.frame
            dec = lz4.frame.decompress(f)
        elif did and did not in ZDICTS: dec = None
        else: dec = unzs_dict(f, did, where) if did else zstd_mod().decompress(f)
    except Exception as e: why = str(e) or type(e).__name__
    else:
        if dec is None: why = f'the frame needs zstd dictionary {did}, which Pack/ZsDic.pack.zs does not have'
        elif len(dec) == n: return dec
        else: why = f'the size prefix says {n} bytes, the frame holds {len(dec)}'
    print(f'[RED] {where}: a size-prefixed frame that did not open ({why}): the file is read as it is', flush=True)   # a container that stays closed holds its shaders unread
    return d


def emz_decode(d, label, limit):
    """Decode the raw Deflate stream in an EMZ wrapper, within the archive budget."""
    size, start = field(d, '<II', 8, f'{label} EMZ header')
    if not 16 <= start < len(d): red(f'{label}: invalid EMZ stream offset {start:#x}')
    if size > limit: red(f'{label}: EMZ expands beyond the archive byte budget')
    stream = zlib.decompressobj(-zlib.MAX_WBITS)
    try: decoded = stream.decompress(d[start:], size + 1)
    except zlib.error as e: red(f'{label}: invalid EMZ Deflate stream ({e})')
    if len(decoded) != size or not stream.eof or stream.unused_data:
        red(f'{label}: EMZ stream does not end at its declared size ({size} bytes)')
    return decoded


def _zlib_header(d, at=0):
    """Check the RFC 1950 zlib header at `at` for deflate, a window up to 32 KiB and valid FCHECK."""
    if at + 2 > len(d): return False
    b0, b1 = d[at], d[at + 1]
    return (b0 & 0x0f) == 8 and (b0 >> 4) <= 7 and ((b0 << 8) | b1) % 31 == 0


def inflate_exact(d, start, size, decoded, label):
    stream = zlib.decompressobj()
    try: body = stream.decompress(d[start:start + size], decoded + 1)
    except zlib.error as e: red(f'{label}: invalid zlib stream ({e})')
    if len(body) != decoded or not stream.eof or stream.unused_data:
        red(f'{label}: zlib stream does not match its stored and decoded lengths')
    return body


def retro_lzss8(s, n):
    """Retro's LZSS on 8-bit units (CLZSSDecompressor::DecompressBuffer8, Tropical Freeze main+0xb4714): a flag byte read from its high bit; a set bit is a back reference
    of two bytes (length = high nibble + 3, distance = the other 12 bits), a clear one a literal byte. → the first n bytes, or None when the stream runs out or points before its start"""
    out, i, flags, left = bytearray(), 0, 0, 0
    try:
        while len(out) < n:
            if not left: flags, i, left = s[i], i + 1, 8
            if flags & 0x80:
                ln, dist = (s[i] >> 4) + 3, (s[i] & 0xf) << 8 | s[i + 1]; i += 2
                if not 0 < dist <= len(out): return None
                for _ in range(ln): out.append(out[-dist])
            else:
                out.append(s[i]); i += 1
            flags, left = flags << 1 & 0xff, left - 1
    except IndexError: return None
    return bytes(out[:n])


def cry_lzss(src, n, label):
    """CryEngine's LZSS (Okumura's: a flag byte per 8 items, bit set = a literal, else a 12-bit position and a 4-bit length + 3 in a 4 KB ring that starts at 4078, filled with
    spaces) → n bytes. The fill matters: a record's first references reach into ring bytes nothing wrote yet, and with zeros there a shader came out with 0x00 where the game has 0x20
    (control +0x0c and +0x70c, or one byte of the code: another key, so "not in the shader map")"""
    ring, r, out, i, flags = bytearray(b' ' * 4096), 4078, bytearray(), 0, 0
    while len(out) < n and i < len(src):
        flags >>= 1
        if not flags & 0x100: flags = src[i] | 0xff00; i += 1
        if flags & 1:
            if i >= len(src): break
            out.append(src[i]); ring[r] = src[i]; r = (r + 1) & 4095; i += 1
        else:
            if i + 1 >= len(src): break
            pos, ln = src[i] | (src[i + 1] & 0xf0) << 4, (src[i + 1] & 0x0f) + 3; i += 2
            for k in range(ln):
                c = ring[(pos + k) & 4095]; out.append(c); ring[r] = c; r = (r + 1) & 4095
    if len(out) != n: red(f'{label}: LZSS gives {len(out)} of {n} bytes')
    return bytes(out)


def aplib_decompress(src, max_out):
    """Decompress one aPLib block (aP_depack; used by Kaiko / Keen PakFileDevice, e.g. Darksiders Warmastered Edition main+0xeb5e20)."""
    if not src or max_out <= 0:
        raise ValueError('empty aPLib block')
    n = len(src)
    out = bytearray()
    pos = 1
    out.append(src[0])
    tag = 0
    bitcount = 0

    def getbit():
        nonlocal pos, tag, bitcount
        if bitcount == 0:
            if pos >= n:
                raise ValueError('truncated aPLib bitstream')
            tag = src[pos]; pos += 1
            bitcount = 8
        bit = (tag >> 7) & 1
        tag = (tag << 1) & 0xff
        bitcount -= 1
        return bit

    def getgamma():
        res = 1
        while True:
            res = (res << 1) | getbit()
            if res > 0x1000000:
                raise ValueError('overflow in aPLib gamma code')
            if not getbit():
                return res

    lwm = 0
    r0 = 0
    while True:
        if getbit():
            if getbit():
                if getbit():
                    offs = 0
                    for _ in range(4):
                        offs = (offs << 1) | getbit()
                    if len(out) >= max_out:
                        raise ValueError('aPLib block exceeds expected size')
                    if offs:
                        if offs > len(out):
                            raise ValueError(f'aPLib 4-bit offset {offs} exceeds output {len(out)}')
                        out.append(out[-offs])
                    else:
                        out.append(0)
                    lwm = 0
                else:
                    if pos >= n:
                        raise ValueError('truncated aPLib short match')
                    b = src[pos]; pos += 1
                    offs = b >> 1
                    if offs == 0:
                        break
                    length = 2 + (b & 1)
                    if offs > len(out):
                        raise ValueError(f'aPLib short offset {offs} exceeds output {len(out)}')
                    if len(out) + length > max_out:
                        raise ValueError('aPLib block exceeds expected size')
                    for _ in range(length):
                        out.append(out[-offs])
                    r0 = offs
                    lwm = 1
            else:
                offs = getgamma()
                if lwm == 0 and offs == 2:
                    length = getgamma()
                    if r0 == 0 or r0 > len(out):
                        raise ValueError(f'aPLib repeat offset {r0} invalid at output {len(out)}')
                    if len(out) + length > max_out:
                        raise ValueError('aPLib block exceeds expected size')
                    for _ in range(length):
                        out.append(out[-r0])
                else:
                    offs -= 3 if lwm == 0 else 2
                    if pos >= n:
                        raise ValueError('truncated aPLib match offset')
                    offs = (offs << 8) | src[pos]; pos += 1
                    length = getgamma()
                    if offs >= 32000: length += 1
                    if offs >= 1280: length += 1
                    if offs < 128: length += 2
                    if offs == 0 or offs > len(out):
                        raise ValueError(f'aPLib offset {offs} invalid at output {len(out)}')
                    if len(out) + length > max_out:
                        raise ValueError('aPLib block exceeds expected size')
                    for _ in range(length):
                        out.append(out[-offs])
                    r0 = offs
                lwm = 1
        else:
            if pos >= n:
                raise ValueError('truncated aPLib literal')
            if len(out) >= max_out:
                raise ValueError('aPLib block exceeds expected size')
            out.append(src[pos]); pos += 1
            lwm = 0
    return bytes(out)


def whole(d):
    """A file's bytes, read whole from its mapping (scan_file_in's generic path): for a reader that takes the file by its header"""
    return d if isinstance(d, bytes) else d[:]


def nso_image(path):   # an NSO's image (dm/tools/nso.py); nso.Error (a ValueError) on a damaged file
    import nso
    with open(path, 'rb') as f: return bytes(nso.load(f.read(), path).image)
