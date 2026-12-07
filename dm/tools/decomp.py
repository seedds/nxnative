"""Shared zstd and LZ4 block decompression helpers for game archive and module tools."""
import importlib
import struct
import sys

# An LZ4 block expands at most 255x: each extra match-length byte adds 255 output bytes for one input byte.
LZ4_MAX_RATIO = 255
ZSTD_MAGIC = b'\x28\xb5\x2f\xfd'
ZDICT_MAGIC = b'\x37\xa4\x30\xec'

_ZSTD = None


def zstd_mod(*, exit_on_missing=False):
    """Return compression.zstd (Python 3.14+) or backports.zstd, caching the imported module."""
    global _ZSTD
    if _ZSTD is None:
        try:
            from compression import zstd
        except ImportError:
            try:
                zstd = importlib.import_module('backports.zstd')
            except ImportError:
                if exit_on_missing:
                    sys.exit(f'[RED] Python {sys.version_info[0]}.{sys.version_info[1]} has no compression.zstd (3.14+): pip install backports.zstd')
                raise
        _ZSTD = zstd
    return _ZSTD


def zstd_block(data, size):
    """Decode one Zstandard frame bounded by its exact raw size, including frames without a content size."""
    zstd = zstd_mod()
    if size < 0:
        raise zstd.ZstdError(f'negative zstd block size {size}')
    z = zstd.ZstdDecompressor()
    out = z.decompress(data, max_length=size + 1)
    if not z.eof or z.unused_data or len(out) != size:
        raise zstd.ZstdError(f'the frame does not end at its {size:#x} raw bytes')
    return out


def zs_dict_id(data):
    """Return the zstd dictionary ID named in a frame header, or 0 when absent or truncated."""
    if len(data) <= 5 or data[:4] != ZSTD_MAGIC:
        return 0
    fhd = data[4]
    size = (0, 1, 2, 4)[fhd & 3]
    offset = 6 - ((fhd >> 5) & 1)   # follows the window descriptor, which single-segment frames omit
    return int.from_bytes(data[offset:offset + size], 'little') if size and offset + size <= len(data) else 0


def sarc_zs_dicts(data, label='/Pack/ZsDic.pack.zs'):
    """Extract {dict_id: raw_dict} from a SARC archive of *.zsdic files (Nintendo EPD Pack/ZsDic.pack.zs)."""
    if len(data) < 0x14 or data[:4] != b'SARC':
        raise ValueError(f'{label}: not a SARC archive')
    bom = data[6:8]
    if bom == b'\xff\xfe':
        order = '<'
    elif bom == b'\xfe\xff':
        order = '>'
    else:
        raise ValueError(f'{label}: invalid SARC byte-order mark {bom.hex()}')
    hdr_sz, _, _, data_off = struct.unpack_from(order + 'HHII', data, 4)
    if hdr_sz < 0x14 or hdr_sz + 12 > len(data) or data[hdr_sz:hdr_sz + 4] != b'SFAT':
        raise ValueError(f'{label}: invalid SARC SFAT header')
    count = struct.unpack_from(order + 'H', data, hdr_sz + 6)[0]
    names = hdr_sz + 12 + 16 * count + 8
    if not names <= data_off <= len(data):
        raise ValueError(f'{label}: SARC data at {data_off:#x}, its {count} entries and the names end at {names:#x}, the archive at {len(data):#x}')
    entry = struct.Struct(order + 'IIII')
    out = {}
    for i in range(count):
        _, _, start, end = entry.unpack_from(data, hdr_sz + 12 + entry.size * i)
        if not start <= end <= len(data) - data_off:
            raise ValueError(f'{label}: SARC member {i} at {start:#x}..{end:#x} of the data lies outside its {len(data) - data_off:#x} bytes')
        member = data[data_off + start:data_off + end]
        if len(member) >= 8 and member[:4] == ZDICT_MAGIC:
            out[struct.unpack_from('<I', member, 4)[0]] = member
    return out


def lz4_block(data, size, *, dictionary=None, check_size=True, where=None):
    """Decode one raw LZ4 block with ratio-based bomb protection before allocation."""
    import lz4.block

    prefix = f'{where}: ' if where else ''
    if size < 0:
        raise ValueError(f'{prefix}negative LZ4 block size {size}')
    if size == 0 and not data:
        return b''
    if size and (not data or size > LZ4_MAX_RATIO * len(data)):
        raise ValueError(f'{prefix}an LZ4 block of {len(data)} bytes that would expand to {size} (exceeds {LZ4_MAX_RATIO} to 1)')
    try:
        if dictionary is not None:
            out = lz4.block.decompress(data, uncompressed_size=size, dict=dictionary)
        else:
            out = lz4.block.decompress(data, uncompressed_size=size)
    except lz4.block.LZ4BlockError as e:
        raise ValueError(f'{prefix}invalid LZ4 block: {e}') from e
    if check_size and len(out) != size:
        raise ValueError(f'{prefix}LZ4 decoded {len(out):#x} bytes, expected {size:#x}')
    return out
