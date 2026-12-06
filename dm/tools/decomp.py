"""Shared zstd and LZ4 block decompression helpers for game archive and module tools."""
import importlib
import sys

# An LZ4 block expands at most 255x: each extra match-length byte adds 255 output bytes for one input byte.
LZ4_MAX_RATIO = 255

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
