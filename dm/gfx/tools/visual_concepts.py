"""Visual Concepts' NVN shader entries in the executable and numbered RomFS stores."""
import io
import re
import struct
import zlib

from shader_binary import check


INDEX = b'\xbf\xb3\x00\xaa'
STORE = re.compile(r'[0-9A-Z]{2}\Z')
HEADER = re.compile(rb'PK\x03\x04.{26}((?:VS|HS|DS|GS|PS|CS)\.[0-9a-fA-F]{16}\.shader)', re.DOTALL)
STAGES = ('vs', 'hs', 'ds', 'gs', 'ps', 'cs')
LOCAL = struct.Struct('<HHH4xIIIHH')
BLOCK = 8 << 20
LOOKAHEAD = 55  # a local header and its shader name, minus one byte


def shaders(stream, start, end, label, oodle):
    """Read ZIP local entries by name. Several ZIP streams share a store, with gaps and data outside their central directories."""
    for offset in range(start, end, BLOCK):
        owned = min(BLOCK, end - offset)
        stream.seek(offset)
        data = stream.read(owned + LOOKAHEAD)
        for match in HEADER.finditer(data):
            if match.start() >= owned: break
            name = match[1].decode('ascii')
            version, flags, method, crc, stored, size, name_len, extra_len = LOCAL.unpack_from(data, match.start() + 4)
            if version != 20 or name_len != len(name): continue
            where = f'{label}#VC@{offset + match.start():#x}/{name}'
            if flags or not 0 < stored <= 16 << 20 or not 0 < size <= 16 << 20:
                raise ValueError(f'{where}: invalid local shader entry flags or lengths')
            stream.seek(offset + match.end() + extra_len)
            payload = stream.read(stored)
            if len(payload) != stored: raise ValueError(f'{where}: truncated shader entry')
            if method == 8:
                decoder = zlib.decompressobj(-15)
                raw = decoder.decompress(payload, size + 1)
                if not decoder.eof or decoder.unused_data: raise ValueError(f'{where}: invalid raw DEFLATE stream')
            elif method == 27:
                raw = oodle(payload, size)
            else:
                raise ValueError(f'{where}: unknown shader compression method {method}')
            if len(raw) != size or zlib.crc32(raw) != crc:
                raise ValueError(f'{where}: decoded shader length or CRC does not match its ZIP entry')
            if len(raw) < 24: raise ValueError(f'{where}: truncated shader wrapper')
            magic, stage, ctl_len, code_len = struct.unpack_from('<4I', raw)
            if magic != 0xc69e1ce8 or stage >= len(STAGES) or 24 + ctl_len + code_len != len(raw):
                raise ValueError(f'{where}: invalid shader wrapper')
            st = STAGES[stage]
            if st != name[:2].lower(): raise ValueError(f'{where}: the wrapper stage is {st}')
            ctl, code = raw[24:24 + ctl_len], raw[24 + ctl_len:]
            if why := check(where, st, ctl, code): raise ValueError(f'{where}: {why}')
            yield where, st, ctl, code


def embedded(image, label, oodle):
    """The same local records appear in the decompressed executable's data."""
    return shaders(io.BytesIO(image), 0, len(image), label, oodle)
