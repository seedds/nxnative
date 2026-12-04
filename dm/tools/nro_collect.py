#!/usr/bin/env python3
"""Collect the NRO modules a game registers (nn::ro): every SHA-256 its NRR files list (RomFS .nrr/*.nrr), found as loose files or inside the RomFS's archives.
Usage: nro_collect.py <RomFS> <out dir> [<nrr name>] [--missing-ok]
Writes <out dir>/<name>.nro for each registered NRO found and <out dir>/nro.tsv (name, SHA-256, size, NRR, where it was found); exits 1 when a registered hash is not found.
With --missing-ok such a hash goes to <out dir>/missing.tsv (SHA-256, NRR) instead: a game may decode its NRO at run time, so that no file holds it (Mario Tennis Fever), and the NSP script then captures it from a boot.
Every registered NRO found is written, including online SDKs such as Epic Online Services: on an offline Switch ldr:ro still loads them, and the host's offline network/SSL/account boundary keeps them offline.
<nrr name> picks one NRR (default: every NRR; Super Smash Bros. Ultimate 13.0.5 ships 14, one per release, cross2_130004.nrr the newest, with the 98 current hashes).
The game passes nn::ro::LoadModule the NRO's bytes; the host finds the rewritten copy by that SHA-256 (hle_ro.c), so the names here are only labels: nro<index> in hash order.
Where: a loose file whose bytes at +0x10 are NRO0 (Hades and Hades II ship their EOS SDK so); the .nro files among the current files of an archive with an index (Super Smash Bros. Ultimate's data.arc,
read by dm/gfx/tools/smash_arc.py: 98 NROs, while the NRRs of every older release also register 666 superseded copies the archive still holds, which are left out); else a scan of the
other RomFS files for stored NROs and zstd frames that inflate to one (on data.arc: all 764 registered hashes in 7 minutes); and NERD's Hagi .nrolz files, an NRO compressed with
LZ4 (the uncompressed size as a big-endian u32, then one LZ4 block), which Hagi unpacks and loads (Super Mario 3D All-Stars' Super Mario Sunshine: its statically recompiled game).
Nintendo 64 – Nintendo Classics embeds its per-title NROs in zlib-compressed .dtz archives."""
import hashlib, struct, sys
from multiprocessing import Pool
from hovercraft import read_dtz
from romfs import os, open, mmap, reuse_descriptors

ZMAGIC = b'\x28\xb5\x2f\xfd'
ZDICT_MAGIC = b'\x37\xa4\x30\xec'


def zstd_mod():   # compression.zstd from Python 3.14, its backport before (pip install backports.zstd), the same API
    try: from compression import zstd
    except ImportError:
        try: from backports import zstd
        except ImportError: sys.exit(f'[RED] Python {sys.version_info[0]}.{sys.version_info[1]} has no compression.zstd (3.14+): pip install backports.zstd')
    return zstd


def zs_dicts(romfs):
    """Zstd dictionaries from Pack/ZsDic.pack.zs (a plain-zstd SARC of *.zsdic files, Tears of the Kingdom): {dict_id: bytes}, or {} when absent."""
    p = os.path.join(romfs, 'Pack/ZsDic.pack.zs')
    if not os.path.exists(p): return {}
    try:
        d = zstd_mod().decompress(open(p, 'rb').read())
    except Exception:
        return {}
    if len(d) < 0x14 or d[:4] != b'SARC': return {}
    hdr_sz, bom, _, data_off = struct.unpack_from('<HHII', d, 4)
    if bom != 0xfeff or hdr_sz + 12 > len(d) or d[hdr_sz:hdr_sz + 4] != b'SFAT': return {}
    cnt = struct.unpack_from('<H', d, hdr_sz + 6)[0]
    out = {}
    for i in range(cnt):
        at = hdr_sz + 12 + 16 * i
        if at + 16 > len(d): break
        s_off, e_off = struct.unpack_from('<II', d, at + 8)
        m = d[data_off + s_off:data_off + e_off]
        if len(m) >= 8 and m[:4] == ZDICT_MAGIC:
            out[struct.unpack_from('<I', m, 4)[0]] = m
    return out


def zs_dict_id(d):
    """The zstd dictionary ID named in a frame header (0 when none)."""
    fhd = d[4] if len(d) > 5 and d[:4] == ZMAGIC else 0
    n, o = (0, 1, 2, 4)[fhd & 3], 6 - (fhd >> 5 & 1)
    return int.from_bytes(d[o:o + n], 'little') if n and o + n <= len(d) else 0


def zs_decompressor(zstd, zdicts, did):
    if not did: return zstd.ZstdDecompressor()
    if did not in zdicts: return None
    return zstd.ZstdDecompressor(zstd_dict=zstd.ZstdDict(zdicts[did]))


def nrr_hashes(romfs, only=None):
    out = {}
    for dp, _, fs in os.walk(romfs):
        for f in sorted(fs):
            if not f.endswith('.nrr') or (only and f != only): continue
            d = open(os.path.join(dp, f), 'rb').read()
            if d[:4] != b'NRR0': continue
            off, cnt = struct.unpack_from('<II', d, 0x4c0 if d[5] == 1 else 0x340)   # version 1, the Switch 2's (Mario Tennis Fever), has a header 0x180 bytes longer
            for i in range(cnt): out.setdefault(d[off + 32 * i:off + 32 * i + 32], f)
    return out


def nro_size(h):   # an NRO header's total size, or 0 when the bytes are not one
    if len(h) < 0x40 or h[0x10:0x14] != b'NRO0': return 0
    n = struct.unpack_from('<I', h, 0x18)[0]
    return n if 0x40 < n < 1 << 30 else 0


def frame(mm, p, zstd, zdicts=None):
    dec = zs_decompressor(zstd, zdicts or {}, zs_dict_id(mm[p:p + 16]))
    if dec is None: return b''
    parts, q = [], p
    while not dec.eof and q < len(mm) and q - p < (1 << 30):
        parts.append(dec.decompress(mm[q:q + (8 << 20)])); q += 8 << 20
    return b''.join(parts)


def stored_nros(data, start, end, want):
    p = data.find(b'NRO0', start, end)
    while p != -1:
        off = p - 0x10
        size = nro_size(data[off:p + 0x30]) if off >= 0 else 0
        if size and off + size <= len(data):
            view = memoryview(data)[off:off + size]
            h = hashlib.sha256(view).digest()
            if h in want: yield h, off, bytes(view)
        p = data.find(b'NRO0', p + 4, end)


def scan(job):
    """NROs in [a, b) of one file: stored ones (NRO0 at +0x10) and zstd frames whose first block inflates to an NRO header. Returns [(sha256, path, offset, how, bytes)] of wanted ones"""
    path, a, b, want, *rest = job
    zdicts = rest[0] if rest else {}
    zstd = zstd_mod(); out = []
    with open(path, 'rb') as f:
        mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        for h, off, body in stored_nros(mm, a, b, want):
            out.append((h, path, off, 'stored', body))
        p = mm.find(ZMAGIC, a, b)
        while p != -1:
            try:
                dec = zs_decompressor(zstd, zdicts, zs_dict_id(mm[p:p + 16]))
                if dec is not None:
                    head = dec.decompress(mm[p:p + 0x48000], max_length=0x40)
                    if nro_size(head):
                        body = frame(mm, p, zstd, zdicts); h = hashlib.sha256(body).digest()
                        if h in want: out.append((h, path, p, 'zstd', body))
            except Exception:
                pass
            p = mm.find(ZMAGIC, p + 4, b)
        mm.close()
    return out


def main():
    args = [a for a in sys.argv[1:] if a != '--missing-ok']; missing_ok = len(args) != len(sys.argv) - 1
    romfs, out = args[0], args[1]
    with reuse_descriptors([romfs]):
        want = nrr_hashes(romfs, args[2] if len(args) > 2 else None)
        if not want: sys.exit(f'no NRR file with hashes in {romfs}')
        os.makedirs(out, exist_ok=True)
        zdicts = zs_dicts(romfs)
        found, big, indexed = {}, [], 0
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'gfx', 'tools'))
        import smash_arc
        for dp, _, fs in os.walk(romfs):
            if not indexed and len(found) == len(want): break
            for f in sorted(fs):
                if not indexed and len(found) == len(want): break
                p = os.path.join(dp, f); sz = os.path.getsize(p)
                if f.endswith('.nrr'): continue
                if f.lower().endswith('.dtz') and want.keys() - found.keys():
                    data = read_dtz(p)
                    for h, off, body in stored_nros(data, 0, len(data), want.keys() - found.keys()):
                        found[h] = (f'{os.path.relpath(p, romfs)}+{off:#x}', 'zlib', body)
                if f.lower().endswith('.nro.zs') and sz >= 8 and want.keys() - found.keys():
                    with open(p, 'rb') as fh: head = fh.read(0x40)
                    if head[:4] == ZMAGIC:
                        zstd = zstd_mod()
                        dec = zs_decompressor(zstd, zdicts, zs_dict_id(head))
                        if dec is not None:
                            try: body = dec.decompress(open(p, 'rb').read())
                            except Exception: body = b''
                            if nro_size(body[:0x40]) == len(body):
                                h = hashlib.sha256(body).digest()
                                if h in want: found[h] = (os.path.relpath(p, romfs), 'zstd', body); continue
                if sz < 0x40: continue
                with open(p, 'rb') as fh: head = fh.read(0x40)
                if f.lower().endswith('.nrolz'):   # NERD's Hagi: LZ4 block behind its big-endian uncompressed size
                    import lz4.block
                    raw = open(p, 'rb').read()
                    try: body = lz4.block.decompress(raw[4:], uncompressed_size=struct.unpack('>I', raw[:4])[0])
                    except Exception: body = b''
                    if nro_size(body[:0x40]) == len(body):
                        h = hashlib.sha256(body).digest()
                        if h in want: found[h] = (os.path.relpath(p, romfs), 'lz4', body)
                    continue
                if nro_size(head) == sz:
                    body = open(p, 'rb').read(); h = hashlib.sha256(body).digest()
                    if h in want: found[h] = (os.path.relpath(p, romfs), 'loose', body)
                elif head[:8] == smash_arc.MAGIC:
                    # an archive with an index (Super Smash Bros. Ultimate's data.arc): the .nro files among its current files. Its superseded copies, which every older release's NRR still
                    # registers (764 hashes in 14 NRRs, 98 current), are never loaded and are left out
                    indexed += 1; nro = smash_arc.hash40('nro')
                    with open(p, 'rb') as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as m:
                        for e in smash_arc.files(p):
                            if e[4] != nro: continue
                            body = smash_arc.read(m, e); h = hashlib.sha256(body).digest()
                            if h in want: found[h] = (f'{os.path.relpath(p, romfs)}#{e[0]:010x}', 'index', body)
                            else: print(f'[RED] {os.path.relpath(p, romfs)}#{e[0]:010x}: an NRO that no NRR registers')
                elif head[:4] != b'CRA.': big.append((p, sz))   # Camelot's archive is scrambled, so no scan can find anything in it (dm/gfx/tools/cra.py)
        if indexed:   # the NROs a game loads are the current files of its archives: the hashes not among them belong to superseded copies
            print(f'{len(found)} NROs among the current files of {indexed} indexed archive(s); {len(want) - len(found)} registered hashes are superseded copies, left out')
            want = {h: n for h, n in want.items() if h in found}
        left = {h for h in want if h not in found}
        if left and big:
            jobs = []
            for p, sz in big:
                step = max(64 << 20, (sz + 47) // 48)
                jobs += [(p, a, min(sz, a + step + 0x40), left, zdicts) for a in range(0, sz, step)]
            print(f'{len(want)} registered NROs, {len(found)} loose; scanning {len(big)} files ({sum(s for _, s in big) / 2**30:.1f} GB) for the other {len(left)}', flush=True)
            with Pool(min(10, os.cpu_count() or 4)) as pool:
                for r in pool.imap_unordered(scan, jobs):
                    for h, path, off, how, body in r:
                        found.setdefault(h, (f'{os.path.relpath(path, romfs)}+{off:#x}', how, body))
    rows = []
    for i, h in enumerate(sorted(found)):
        where, how, body = found[h]
        name = f'nro{i}'
        open(os.path.join(out, name + '.nro'), 'wb').write(body)
        rows.append(f'{name}\t{h.hex()}\t{len(body)}\t{want[h]}\t{how} {where}')
    open(os.path.join(out, 'nro.tsv'), 'w').write('# name\tsha256\tsize\tnrr\twhere\n' + '\n'.join(rows) + '\n')
    miss = [h.hex() for h in want if h not in found]
    print(f'{len(found)} of {len(want)} registered NROs found ({sum(len(found[h][2]) for h in found) / 2**20:.1f} MB) → {out}')
    if miss and missing_ok:
        open(os.path.join(out, 'missing.tsv'), 'w').write(''.join(f'{h.hex()}\t{want[h]}\n' for h in want if h not in found))
        print(f'{len(miss)} registered NROs in no file, first {miss[0]}: the game may decode them at run time')
    elif miss: print(f'[RED] {len(miss)} registered NROs not found, first {miss[0]}'); sys.exit(1)


if __name__ == '__main__': main()
