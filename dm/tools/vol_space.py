"""The space on a path's volume that a write the user started can use, for the checks that stop a build before it writes (the NSP script, pack_app.py, pso_offline.py).

On macOS, raw_free_bytes reads Darwin's 64-bit statfs64 (f_bavail * f_bsize), avoiding statvfs's 32-bit block count that wraps every 4 TiB on 1,024-byte SMB shares
in older Python builds. On APFS, space held by purgeable data (local Time Machine snapshots, caches the system deletes on demand) is not in unallocated blocks, and
macOS frees that space while the build writes: Finder showed 68 GB available where statvfs showed 18.8 GB, and a build wrote 92 GB there. macOS reports that figure
as kCFURLVolumeAvailableCapacityForImportantUsageKey, the capacity for writes a user asked for. free_bytes takes it, never less than raw_free_bytes, so no check
becomes stricter (SMB reports 0 for important usage). Housekeeping nobody asked for (tree_tar.pack_quiet) and a failure's diagnosis (what was really left) read raw_free_bytes."""
import ctypes, functools, os, shutil, sys
from pathlib import Path

CF_PATH = '/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation'
K_CF_NUMBER_SINT64 = 4   # kCFNumberSInt64Type


@functools.cache
def _cf():   # CoreFoundation and the key, loaded once; None off macOS or when it cannot be loaded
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
        return cf, ctypes.c_void_p.in_dll(cf, 'kCFURLVolumeAvailableCapacityForImportantUsageKey')
    except (AttributeError, OSError, ValueError): return None


def important_bytes(path):
    """macOS's capacity for important usage on the volume of path (an existing path), in bytes; None where macOS does not give one (another system, a volume without it)"""
    lib = _cf()
    if not lib: return None
    cf, key = lib
    b = os.fsencode(Path(path).resolve())
    url = cf.CFURLCreateFromFileSystemRepresentation(None, b, len(b), os.path.isdir(path))
    if not url: return None
    try:
        v, n = ctypes.c_void_p(), ctypes.c_int64()
        if not cf.CFURLCopyResourcePropertyForKey(url, key, ctypes.byref(v), None) or not v: return None
        try: return n.value if cf.CFNumberGetValue(v, K_CF_NUMBER_SINT64, ctypes.byref(n)) and n.value >= 0 else None
        finally: cf.CFRelease(v)
    finally: cf.CFRelease(url)


def _existing_parent(path):
    p = Path(path)
    while not p.exists() and p != p.parent: p = p.parent
    return p


class Statfs64(ctypes.Structure):   # Darwin's statfs64 layout from sys/mount.h, including the fields after f_fstypename
    _fields_ = [('f_bsize', ctypes.c_uint32), ('f_iosize', ctypes.c_int32),
                ('f_blocks', ctypes.c_uint64), ('f_bfree', ctypes.c_uint64), ('f_bavail', ctypes.c_uint64),
                ('f_files', ctypes.c_uint64), ('f_ffree', ctypes.c_uint64),
                ('f_fsid', ctypes.c_int32 * 2), ('f_owner', ctypes.c_uint32), ('f_type', ctypes.c_uint32),
                ('f_flags', ctypes.c_uint32), ('f_fssubtype', ctypes.c_uint32),
                ('f_fstypename', ctypes.c_char * 16), ('f_mntonname', ctypes.c_char * 1024), ('f_mntfromname', ctypes.c_char * 1024), ('reserved', ctypes.c_uint32 * 8)]


@functools.cache
def _statfs64_fn():   # Darwin's statfs64 symbol, resolved once
    fn = ctypes.CDLL(None).statfs64
    fn.argtypes = (ctypes.c_char_p, ctypes.c_void_p)
    fn.restype = ctypes.c_int
    return fn


def _statfs(path):
    """Darwin's 64-bit statfs64 record for an existing path; None off macOS, on missing paths, or on error."""
    if sys.platform != 'darwin': return None
    fs = Statfs64()
    try:
        if _statfs64_fn()(os.fsencode(path), ctypes.byref(fs)) == 0: return fs
    except (AttributeError, OSError): pass
    return None


def statfs_type(path):
    """The file system type name of an existing path via Darwin's statfs64 (e.g. b'apfs', b'exfat', b'msdos'); b'' off macOS, on missing paths, or on error."""
    fs = _statfs(path)
    return fs.f_fstypename if fs is not None else b''


SLOW_SCRATCH_FS = ('exfat', 'msdos', 'smbfs', 'nfs')   # file systems where a build's scratch files are slow or fragile (FSKit user-space exFAT/FAT, network SMB/NFS): the NSP script's
# shader steps (scratch_environ) and pso_offline.py's metal-tt / metal-pack (Scratch) work elsewhere


def fs_type(path):
    """The file system type name of the volume holding path, which need not exist yet (its nearest existing parent is asked): 'apfs', 'exfat', 'msdos', ...; '' when unknown."""
    return statfs_type(_existing_parent(path)).decode('ascii', 'ignore')


def raw_free_bytes(path):
    """Unallocated bytes available on the volume of an existing path (64-bit statfs64 on macOS, shutil.disk_usage otherwise)."""
    fs = _statfs(path)
    return fs.f_bavail * fs.f_bsize if fs is not None else shutil.disk_usage(path).free


def free_bytes(path):
    """The bytes a build may write on the volume of path, which need not exist yet (its nearest existing parent is asked)"""
    p = _existing_parent(path)
    raw = raw_free_bytes(p)
    important = important_bytes(p)
    return raw if important is None else max(raw, important)
