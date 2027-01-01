#!/usr/bin/env python3
# One uncompressed tar in place of a folder of many small files that only a build reads: Xcode's derived data (ipa/build/ios/pkg/dd), which Xcode wants as a folder. A build unpacks the folder, uses it with ordinary paths and packs it at the end, so the tools that read it do not change. The tar sits
# beside the folder as <folder>.tar. A build that stops leaves the folder as it is, and the next one takes it. Times are kept: Xcode's incremental build and prune_shader_cache go by them.
# Every state a stop can leave is handled by unpack:
#   folder alone                a stopped build, or a build folder from before this: used as it is
#   folder and tar              stopped after the unpack's rename or the pack's rename: the folder is complete and at least as new, the tar goes
#   tar and <folder>.gone       stopped while the pack removed the folder: the tar is complete, the rest goes
#   <folder>.unpack, <tar>.part unfinished, they go
# unpack takes a lock on the parent folder that pack releases: regress.py's chain builds share a game's compile cache with the NSP script, and neither may pack it under the other.
import fcntl, os, shutil, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vol_space

QUIET_DAYS, QUIET_MIN_FILES, QUIET_FREE = 14, 100, 20 * 2**30   # pack_quiet
_locks = {}   # parent folder → descriptor: a second unpack in this process (Spyder runs each F5 in one process, after a build that raised) takes what it already holds


def tar_of(folder): return Path(f'{folder}.tar')
def exists(folder): return Path(folder).is_dir() or tar_of(folder).is_file()


def _remove(p):
    def gone(f, path, e):   # an AppleDouble ._x that an exFAT or FAT drive dropped with x is the goal reached
        if not isinstance(e, FileNotFoundError): raise e
    if p.is_dir() and not p.is_symlink(): shutil.rmtree(p, onexc=gone)
    else: p.unlink(missing_ok=True)


def _lock(folder, say=None):   # without say, it does not wait: False while another process holds the lock
    parent = str(Path(folder).parent)
    if parent in _locks or not os.path.isdir(parent): return True
    fd = os.open(parent, os.O_RDONLY)
    try:
        try: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if not say:
                os.close(fd); return False
            say(f'waiting for another build to finish with {folder}')
            fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError:   # a drive without flock: no lock, as before this file
        os.close(fd); return True
    _locks[parent] = fd
    return True


def _unlock(folder):
    fd = _locks.pop(str(Path(folder).parent), None)
    if fd is not None: os.close(fd)


def unpack(folder, say=print):
    """Make folder the ordinary folder its build reads. Returns False when there is nothing yet: the build then makes it. A damaged tar only costs the work it held: both uses are caches"""
    folder = Path(folder); tar = tar_of(folder); work = Path(f'{folder}.unpack'); gone = Path(f'{folder}.gone')
    _lock(folder, say)
    _remove(work); _remove(Path(f'{tar}.part'))
    if folder.is_dir():
        tar.unlink(missing_ok=True); _remove(gone); return True
    _remove(gone)
    if not tar.is_file(): return False
    work.mkdir()
    r = subprocess.run(['tar', '-xf', tar, '-C', work], capture_output=True, text=True, errors='replace')
    if r.returncode:
        say(f'[RED] could not unpack {tar}, the build goes on without it: {r.stderr.strip()[:300]}')
        _remove(work); tar.unlink(); return False
    os.rename(work, folder)
    tar.unlink()
    return True


def _publish_tar(part, tar, overwrite=True):
    if overwrite:
        os.replace(part, tar)
        return True
    try:
        os.link(part, tar)
    except FileExistsError:
        return False
    except OSError:   # filesystems without hard links (e.g. exFAT): re-check under the parent lock before replace
        if tar.exists(): return False
        os.replace(part, tar)
        return True
    part.unlink(missing_ok=True)
    return True


def _pack_locked(folder, say=print, xattrs=False, overwrite=True, verify=None):
    folder = Path(folder); tar = tar_of(folder); part = Path(f'{tar}.part'); gone = Path(f'{folder}.gone')
    if not folder.is_dir() or folder.is_symlink(): return False
    if not overwrite and tar.exists(): return False
    try:
        subprocess.run(['tar', '--xattrs' if xattrs else '--no-xattrs', '--format=pax', '-cf', part, '-C', folder, '.'], check=True, capture_output=True, env=dict(os.environ, COPYFILE_DISABLE='1'))
        if verify is not None and not verify():
            part.unlink(missing_ok=True)
            return False
        if not _publish_tar(part, tar, overwrite=overwrite):
            part.unlink(missing_ok=True)
            return False
        os.rename(folder, gone)
        _remove(gone)
        return True
    except (OSError, subprocess.CalledProcessError) as e:
        say(f'[RED] could not pack {folder}, it stays a folder: {getattr(e, "stderr", b"")[:300] if isinstance(e, subprocess.CalledProcessError) else e}')
        try: part.unlink(missing_ok=True)
        except OSError: pass
        return False


def pack(folder, say=print, xattrs=False):
    """Replace folder with its tar and release unpack's lock. A folder another build is using is left to that build, which packs it at its end.
    A pack that fails (a full drive) is one [RED] line, not an error: the build is done, and the folder stays for the next one.
    xattrs: keep extended attributes, which `tar --xattrs -xf` restores (a RomFS folder's case-collision names, hle_fs.c's guest_name; the two caches have none they need)"""
    folder = Path(folder)
    if not _lock(folder): return
    try: _pack_locked(folder, say, xattrs=xattrs, overwrite=True)
    finally: _unlock(folder)


def _quiet_size(folder, since):   # (files, bytes) under folder; None as soon as anything in it changed at or after since (a walk of a folder in use ends early)
    stack, n, size = [folder], 0, 0
    while stack:
        with os.scandir(stack.pop()) as it:
            for e in it:
                st = e.stat(follow_symlinks=False)
                if max(st.st_mtime, st.st_ctime) >= since: return None   # ctime too: a folder just unpacked to work on has old times, and a recent ctime
                if e.is_dir(follow_symlinks=False): stack.append(e.path)
                else: n += 1; size += st.st_size
    return n, size


def pack_quiet(work, say=print, days: float = QUIET_DAYS, min_files=QUIET_MIN_FILES):
    """Each top-level folder of a game's work folder (<NSP folder>/<id>-work) untouched for days becomes <name>.tar, `tar --xattrs -xf <name>.tar -C <name>` in a new folder bringing it back:
    what agents and investigations leave there, hundreds of thousands of files nothing reads again. regress/ is regress.py's own, a folder of few files is left readable, and a Python virtual
    environment (pyvenv.cfg) stays, however long it goes unchanged: its files are read and not written, and scripts run it by its path.
    An existing <name>.tar is never overwritten. The tar must fit on the drive beside the folder, with QUIET_FREE to spare. Returns the names packed"""
    done, since = [], time.time() - days * 86400
    work_p = Path(work)
    if not work_p.is_dir() or str(work_p) in _locks: return done
    sentinel = work_p / '_'
    if not _lock(sentinel): return done
    try:
        try:
            with os.scandir(work_p) as it: entries = sorted((e for e in it if e.is_dir(follow_symlinks=False)), key=lambda e: e.name)
        except OSError: return done
        for e in entries:
            if e.name == 'regress' or e.name.endswith(('.gone', '.unpack')) or tar_of(e.path).exists() or os.path.isfile(os.path.join(e.path, 'pyvenv.cfg')): continue
            try:
                if os.stat(e.path, follow_symlinks=False).st_ctime >= since or not (size := _quiet_size(e.path, since)) or size[0] < min_files: continue
                if vol_space.raw_free_bytes(work_p) < size[1] + QUIET_FREE:   # unallocated space only (not free_bytes): housekeeping nobody asked for makes macOS purge nothing
                    say(f'{e.path} stays a folder: no room for its {size[1] / 2**30:.1f} GB tar'); continue
            except OSError: continue
            say(f'packing {e.path}, untouched for {days} days: {size[0]:,} files into one file')

            def still_quiet(path=e.path):
                try:
                    return (
                        not tar_of(path).exists()
                        and not os.path.isfile(os.path.join(path, 'pyvenv.cfg'))
                        and os.stat(path, follow_symlinks=False).st_ctime < since
                        and _quiet_size(path, since) is not None
                    )
                except OSError:
                    return False

            if _pack_locked(e.path, say, xattrs=True, overwrite=False, verify=still_quiet):
                done.append(e.name)
    finally: _unlock(sentinel)
    return done
