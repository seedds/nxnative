"""Available disk space for the NSP script, app packer and offline shader prebuild.

On macOS, CoreFoundation's normal volume capacity avoids the 32-bit statvfs
block counter used by older Python builds on SMB. The capacity for important
usage also includes purgeable APFS data, such as local Time Machine snapshots.
Housekeeping and failure diagnostics only ask for unallocated space."""
import ctypes, functools, os, shutil, sys
from pathlib import Path

CF_PATH = '/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation'
K_CF_NUMBER_SINT64 = 4   # kCFNumberSInt64Type


@functools.cache
def _cf():
    if sys.platform != 'darwin': return None
    try:
        cf = ctypes.CDLL(CF_PATH)
        cf.CFURLCreateFromFileSystemRepresentation.restype = ctypes.c_void_p
        cf.CFURLCreateFromFileSystemRepresentation.argtypes = (ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_bool)
        cf.CFURLCopyResourcePropertyForKey.restype = ctypes.c_bool
        cf.CFURLCopyResourcePropertyForKey.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
        cf.CFNumberGetValue.restype = ctypes.c_bool
        cf.CFNumberGetValue.argtypes = (ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p)
        cf.CFRelease.restype = None
        cf.CFRelease.argtypes = (ctypes.c_void_p,)
        return cf
    except (AttributeError, OSError, ValueError): return None


def _capacity(path, key_name):
    cf = _cf()
    if cf is None: return None
    try: key = ctypes.c_void_p.in_dll(cf, key_name)
    except ValueError: return None
    b = os.fsencode(Path(path).resolve())
    url = cf.CFURLCreateFromFileSystemRepresentation(None, b, len(b), os.path.isdir(path))
    if not url: return None
    try:
        v, n = ctypes.c_void_p(), ctypes.c_int64()
        if not cf.CFURLCopyResourcePropertyForKey(url, key, ctypes.byref(v), None) or not v: return None
        try: return n.value if cf.CFNumberGetValue(v, K_CF_NUMBER_SINT64, ctypes.byref(n)) and n.value >= 0 else None
        finally: cf.CFRelease(v)
    finally: cf.CFRelease(url)


def important_bytes(path):
    """macOS's capacity for important usage on the volume of an existing path, if available."""
    return _capacity(path, 'kCFURLVolumeAvailableCapacityForImportantUsageKey')


def raw_free_bytes(path):
    """Unallocated bytes on the volume of an existing path."""
    capacity = _capacity(path, 'kCFURLVolumeAvailableCapacityKey')
    return shutil.disk_usage(path).free if capacity is None else capacity


def free_bytes(path):
    """The bytes a build may write on the volume of path, which need not exist yet (its nearest existing parent is asked)"""
    p = Path(path)
    while not p.exists() and p != p.parent: p = p.parent
    raw = raw_free_bytes(p)
    important = important_bytes(p)
    return raw if important is None else max(raw, important)
