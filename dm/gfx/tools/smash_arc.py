#!/usr/bin/env python3
"""Super Smash Bros. Ultimate's data.arc: the file-system table and the current file of each path (files), and a file's bytes (read). Used by shader_split.py (its shaders) and
dm/tools/nro_collect.py (its NROs). The paths are only Hash40 values (CRC-32 of the path and its length); the extension Hash40 (crc32(b'nro') | 3 << 32) tells a file's kind."""
import os, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../../tools'))
from romfs import os, open
from decomp import zstd_mod as _zstd_mod

MAGIC = struct.pack('<Q', 0xABCDEF9876543210)
ZSTD_MAGIC = bytes.fromhex('28b52ffd')


def zstd_mod():
    return _zstd_mod(exit_on_missing=True)


def v1_files(fs, file_off, archive_size, regions=False, label='data.arc'):
    """Uncompressed launch-format table: a 0x44-byte header, streams at +0x68, directories, offsets, child hashes, 40-byte file records and 16-byte data records.
    The directory index is packed with the path length; directories point to offsets, while each file points directly to data (no v2 path/index/InfoToData tables).
    Layout corroborated against ArcCross's ReadFileSystemV1 and GetFileInformation(_sFileInformationV1)."""
    if len(fs) < 0x68: raise ValueError(f'{label}: truncated launch file system header')
    size, ndir, noff, _, ndata, _, nchild, ninfo, noff2, ndata2, a, b = struct.unpack_from('<12I', fs)
    if size != len(fs) or (a, b) != (0x10, 0x10): raise ValueError(f'{label}: unknown uncompressed file system layout')
    nregion = fs[0x30]
    part1, part2, music = struct.unpack_from('<3I', fs, 0x38)
    dirs = 0x68 + part1 * 20 + part2 * 4 + music * 16 + nregion * 12
    offsets = dirs + ndir * 0x34
    infos = offsets + (noff + noff2) * 0x1c + nchild * 8
    data = infos + ninfo * 40
    if data + (ndata + ndata2) * 16 > size: raise ValueError(f'{label}: launch file system tables exceed their declared size')
    # A data record with bit 27 set redirects to the shared data array. Its low 24 bits are that array's index, not a directory-relative offset.
    # Shared directory offsets describe ranges of those indices; the canonical shared data record supplies the actual offset and sizes.
    shared_dirs = {}
    for di in range(noff, noff + noff2):
        start, count = struct.unpack_from('<II', fs, offsets + di * 0x1c + 16)
        if start + count > ndata2: raise ValueError(f'{label}: launch shared directory range out of bounds')
        for index in range(start, start + count):
            if index in shared_dirs: raise ValueError(f'{label}: overlapping launch shared directory ranges')
            shared_dirs[index] = di
    out, seen = [], set()
    for i in range(ninfo):
        original = struct.unpack_from('<10I', fs, infos + 40 * i)
        info, visited = original, {i}
        while info[9] & 0x00300000 == 0x00300000:
            if info[8] >= ndata + ndata2: raise ValueError(f'{label}: launch redirect data index out of bounds')
            target = struct.unpack_from('<I', fs, data + 16 * info[8] + 12)[0] & 0xffffff
            if target >= ninfo or target in visited: raise ValueError(f'{label}: invalid or cyclic launch file redirect')
            visited.add(target); info = struct.unpack_from('<10I', fs, infos + 40 * target)
        di = info[1] >> 8
        if di >= ndir: raise ValueError(f'{label}: launch directory index out of bounds')
        oi = struct.unpack_from('<I', fs, dirs + di * 0x34 + 4)[0] >> 8
        regional = info[3] >> 8
        if regional and not nregion: raise ValueError(f'{label}: launch regional file with zero regions')
        for region in range(nregion if regions and regional else 1):
            doi = oi + 1 + region if regional else oi
            fdi = regional + region if regional else info[8]
            if doi >= noff + noff2 or fdi >= ndata + ndata2: raise ValueError(f'{label}: launch file data index out of bounds')
            off, stored, raw, flags = struct.unpack_from('<4I', fs, data + fdi * 16)
            if flags & 0x08000000:
                shared = flags & 0xffffff
                if shared not in shared_dirs: raise ValueError(f'{label}: launch shared data index out of bounds')
                doi = shared_dirs[shared]
                off, stored, raw = struct.unpack_from('<3I', fs, data + (ndata + shared) * 16)
            at = file_off + struct.unpack_from('<Q', fs, offsets + doi * 0x1c)[0] + 4 * off
            if at + stored > archive_size: raise ValueError(f'{label}: launch file data exceeds the archive')
            if at in seen or not stored: continue
            seen.add(at)
            out.append((original[0] | (original[1] & 0xff) << 32, at, stored, raw, original[2] | (original[3] & 0xff) << 32))
    return sorted(out, key=lambda e: e[1])


def files(path, regions=False):
    """Super Smash Bros. Ultimate's data.arc (17.6 GB at 13.0.5): u64 magic 0xABCDEF9876543210, then u64 offsets of the music section, the file section, the shared file section,
    the file system table and its search table. The table is {u32 data start (0x10), u32 size, u32 stored size, u32 section size} and one zstd frame (or, in 1.0.0, an uncompressed
    table handled by v1_files). Inflated: a 0x58-byte header
    (u32 table size, path count, path-to-info index count, directory count, directory offset count, child hash count, file info count, info-to-data count, file data count,
    second directory offset count, second file data count, 0, 0x10, 0x10, u8 region count, u8 language count, u16, u32 version (0x000d0005 = 13.0.5), extra directory offsets,
    extra files, 0, extra files again, extra info-to-data, extra info-to-data sub count), the regions (12 bytes each), the stream header {quick directory count, stream hash count,
    stream file index count, stream offset count} and those tables (12, 8 + 12, 4 and 16 bytes each), {u32 path hash group count, u32 bucket count} with the buckets (8) and groups (8),
    then the paths (32 bytes: four Hash40 references {u32 CRC-32, u8 length, u24 index}: path, extension, parent, name), path-to-info indices (8: directory offset index, file info
    index), directory hashes (8) and directory infos (0x34), directory offsets (0x1c: u64 offset in the file section, sizes, first file, file count, directory index), child hashes (8),
    file infos (16: path index, path-to-info index, info-to-data index, flags), info-to-data (12: directory offset index, file data index, load type) and file data (16: offset in the
    directory / 4, stored size, size, flags; 3 = zstd). A file's data is at file section + its directory offset + 4 × its offset. The table ends with a section the lookups do not use.
    The update rewrote the archive in place and kept the superseded copies, which the file infos still reach (764 NROs for 98 paths); following each path to its file info gives the
    current file only. A regional file (file info flag 0x8000) has one info-to-data entry per region from its index on (the header's region count, 14): regions=True gives every
    region's data (the shader split: 128 of 13.0.5's effect shaders exist only in other regions' files), else the first.
    → [(path Hash40, absolute offset, stored size, size, extension Hash40)] in offset order, one per data, or None for another file"""
    with open(path, 'rb') as f:
        h = f.read(0x38)
        if len(h) < 0x38 or h[:8] != MAGIC: return None
        file_off, fs_off = struct.unpack_from('<Q', h, 0x10)[0], struct.unpack_from('<Q', h, 0x20)[0]
        f.seek(0, 2); archive_size = f.tell()
        if fs_off + 16 > archive_size: raise ValueError(f'{path}: file system table offset exceeds the archive')
        f.seek(fs_off); marker, size, stored, _ = struct.unpack('<4I', f.read(16))
        if marker != 0x10:
            if marker < 0x68 or fs_off + marker > archive_size: raise ValueError(f'{path}: invalid uncompressed file system size')
            f.seek(fs_off)
            return v1_files(f.read(marker), file_off, archive_size, regions, label=path)
        if fs_off + 16 + stored > archive_size: raise ValueError(f'{path}: compressed file system table exceeds the archive')
        fs = zstd_mod().decompress(f.read(stored))
    if len(fs) != size: sys.exit(f'[RED] {path}: file system table inflates to {len(fs):#x} bytes, its header says {size:#x}')
    (tsize, n_paths, n_idx, n_dirs, n_off1, n_hfold, n_info, n_sub, n_data, n_off2, n_data2, _) = struct.unpack_from('<12I', fs, 0)
    version, extra_dirs, extra_files, _, _, extra_f2d, _ = struct.unpack_from('<7I', fs, 0x3c)
    o = 0x58 + fs[0x38] * 12
    qd, sh, sfi, soe = struct.unpack_from('<4I', fs, o); o += 16 + qd * 12 + sh * 20 + sfi * 4 + soe * 16
    groups, buckets = struct.unpack_from('<2I', fs, o); o += 8 + buckets * 8 + groups * 8
    P = o; o += n_paths * 32
    IDX = o; o += n_idx * 8 + n_dirs * (8 + 0x34)
    DO = o; n_do = n_off1 + n_off2 + extra_dirs; o += n_do * 0x1c + n_hfold * 8
    FI = o; n_fi = n_info + n_data2 + extra_files; o += n_fi * 16
    F2D = o; n_f2d = n_sub + n_data2 + extra_f2d; o += n_f2d * 12
    FD = o; n_fd = n_data + n_data2 + extra_files; o += n_fd * 16
    if o > tsize: sys.exit(f'[RED] {path}: version {version:#x}: the file system table does not have the layout this reader knows (it would end at {o:#x} of {tsize:#x})')
    out, seen = [], set()
    for i in range(n_paths):
        c, w = struct.unpack_from('<II', fs, P + 32 * i); k = w >> 8
        if k >= n_idx: continue
        fii = struct.unpack_from('<I', fs, IDX + 8 * k + 4)[0]
        if fii >= n_fi: continue
        f2d0, flags = struct.unpack_from('<II', fs, FI + 16 * fii + 8)
        for f2di in range(f2d0, f2d0 + (fs[0x38] if regions and flags & 0x8000 else 1)):
            if f2di >= n_f2d: break
            doi, fdi = struct.unpack_from('<II', fs, F2D + 12 * f2di)
            if doi >= n_do or fdi >= n_fd: continue
            off_in, csz, usz = struct.unpack_from('<3I', fs, FD + 16 * fdi)
            at = file_off + struct.unpack_from('<Q', fs, DO + 0x1c * doi)[0] + 4 * off_in
            if at in seen or not csz: continue
            ec, ew = struct.unpack_from('<II', fs, P + 32 * i + 8)
            seen.add(at); out.append((c | (w & 0xff) << 32, at, csz, usz, ec | (ew & 0xff) << 32))
    return sorted(out, key=lambda e: e[1])


def hash40(s):   # a path's or extension's Hash40: CRC-32 and length
    import zlib
    return zlib.crc32(s.encode()) | len(s) << 32


def read(m, e):
    """A file's bytes (m: the archive's bytes or mmap; e: an entry of files()), inflated when stored as a zstd frame"""
    d = m[e[1]:e[1] + e[2]]
    return zstd_mod().decompress(d) if d[:4] == ZSTD_MAGIC else d[:e[3]]
