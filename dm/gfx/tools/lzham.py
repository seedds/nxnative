"""Self-contained LZHAM decompressor backed by dm/third_party/lzham/lzhamdecomp.

Compiles a small cached shared library on demand with clang++ (already required
by the host and Metal toolchain) so archive readers need no external pylzham
install and decode in-process across worker pools.
"""
import ctypes
import functools
import hashlib
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
THIRD_PARTY = HERE.parents[1] / 'third_party' / 'lzham'
API_SOURCE = HERE / 'lzham_api.cpp'

FLAG_COMPUTE_ADLER32 = 2
FLAG_READ_ZLIB_STREAM = 4
DEFAULT_FLAGS = FLAG_COMPUTE_ADLER32 | FLAG_READ_ZLIB_STREAM

STATUS_SUCCESS = 3
STATUS_NAMES = {
    0: 'NOT_FINISHED',
    1: 'HAS_MORE_OUTPUT',
    2: 'NEEDS_MORE_INPUT',
    3: 'SUCCESS',
    4: 'FAILED_INITIALIZING',
    5: 'FAILED_DEST_BUF_TOO_SMALL',
    6: 'FAILED_EXPECTED_MORE_RAW_BYTES',
    7: 'FAILED_BAD_CODE',
    8: 'FAILED_ADLER32',
    9: 'FAILED_BAD_RAW_BLOCK',
    10: 'FAILED_BAD_COMP_BLOCK_SYNC_CHECK',
    11: 'FAILED_BAD_ZLIB_HEADER',
    12: 'FAILED_NEED_SEED_BYTES',
    13: 'FAILED_BAD_SEED_BYTES',
    14: 'FAILED_BAD_SYNC_BLOCK',
    15: 'INVALID_PARAMETER',
}


def source_files():
    """All C/C++ sources and headers compiled into the LZHAM decoder library."""
    inc = THIRD_PARTY / 'include'
    decomp = THIRD_PARTY / 'lzhamdecomp'
    return sorted([API_SOURCE, *inc.glob('*.h'), *decomp.glob('*.h'), *decomp.glob('*.cpp')])


def _source_digest(files):
    h = hashlib.sha256()
    h.update(f'{sys.platform}:{platform.machine()}\n'.encode())
    for p in files:
        h.update(p.name.encode('utf-8') + b'\0')
        h.update(p.read_bytes())
    return h.hexdigest()[:16]


def _build_dylib():
    files = source_files()
    cpps = [str(p) for p in files if p.suffix == '.cpp']
    if not API_SOURCE.is_file() or len(cpps) < 2:
        raise ValueError(f'LZHAM decompressor sources missing under {THIRD_PARTY}')
    ext = '.dll' if sys.platform == 'win32' else ('.dylib' if sys.platform == 'darwin' else '.so')
    out = Path(tempfile.gettempdir()) / f'nxnative-lzham-{platform.machine()}-{_source_digest(files)}{ext}'
    if out.is_file():
        return out
    tmp = out.with_name(f'{out.name}.{os.getpid()}.tmp{ext}')
    pic = [] if sys.platform == 'win32' else ['-fPIC']
    cmd = [
        'clang++', '-O2', '-fno-strict-aliasing', '-DNDEBUG', *pic, '-shared', '-w',
        f'-I{THIRD_PARTY / "include"}', f'-I{THIRD_PARTY / "lzhamdecomp"}',
        *cpps, '-o', str(tmp),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise ValueError(f'failed to compile LZHAM decompressor: {(res.stderr or res.stdout).strip()}')
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return out


@functools.cache
def load():
    """Compile (if not cached) and load the native LZHAM decompressor function."""
    lib = ctypes.CDLL(str(_build_dylib()))
    fn = lib.dm_lzham_decompress
    fn.argtypes = (
        ctypes.c_char_p, ctypes.c_size_t,
        ctypes.c_char_p, ctypes.POINTER(ctypes.c_size_t),
        ctypes.c_uint32, ctypes.c_uint32,
    )
    fn.restype = ctypes.c_int
    return fn


def decompress(data, size, dict_size_log2=15, flags=DEFAULT_FLAGS):
    """Decompress one LZHAM stream to exactly `size` bytes, raising ValueError on any failure."""
    if size < 0:
        raise ValueError(f'LZHAM invalid decoded size {size}')
    if not 15 <= dict_size_log2 <= 29:
        raise ValueError(f'LZHAM invalid dict_size_log2 {dict_size_log2}')
    raw = bytes(data)
    dst = ctypes.create_string_buffer(size) if size else None
    out_len = ctypes.c_size_t(size)
    rc = load()(raw, len(raw), dst, ctypes.byref(out_len), dict_size_log2, flags)
    if rc != STATUS_SUCCESS:
        name = STATUS_NAMES.get(rc, f'STATUS_{rc}')
        raise ValueError(f'LZHAM decompression failed ({name}, status {rc})')
    if out_len.value != size:
        raise ValueError(f'LZHAM decoded {out_len.value:#x} bytes, expected {size:#x}')
    return dst.raw if dst is not None else b''
