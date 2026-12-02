"""Read zlib-compressed Hovercraft title archives (Nintendo 64 – Nintendo Classics)."""
import struct
import zlib

from romfs import open

RECORD = b'\xc7\x71\x16\x3e\x00\x00\xf8\x81'


def read_dtz(path):
    dec = zlib.decompressobj()
    with open(path, 'rb') as f:
        try: data = dec.decompress(f.read(), 1 << 30)
        except zlib.error: return b''
    return data if dec.eof and not dec.unused_data else b''


def records(data):
    """Yield (stored name, payload offset, end) from the expanded archive."""
    pos = 0
    while (header := data.find(RECORD, pos)) >= 0:
        name_start = header + 26
        if name_start > len(data): break
        name_size, size_high, size_low = struct.unpack_from('<HHH', data, header + 20)
        pos = header + len(RECORD)
        start = name_start + name_size
        end = start + (size_high << 16) + size_low
        if not name_size or end > len(data): continue
        name = data[name_start:start]
        if name[-1:] != b'\0' or b'\0' in name[:-1]: continue
        yield name[:-1], start, end
        pos = end
