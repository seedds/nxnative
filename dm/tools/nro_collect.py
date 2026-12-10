#!/usr/bin/env python3
"""Collect the NRO modules a game registers (nn::ro): every SHA-256 its NRR files list (RomFS .nrr/*.nrr), found as loose files or inside the RomFS's archives.
Usage: nro_collect.py <RomFS> <out dir> [<nrr name>] [--missing-ok] [--also <RomFS>]...
Writes <out dir>/<name>.nro for each registered NRO found and <out dir>/nro.tsv (name, SHA-256, size, NRR, where it was found); exits 1 when a registered hash is not found.
With --missing-ok such a hash goes to <out dir>/missing.tsv (SHA-256, NRR) instead: a game may decode its NRO at run time, so that no file holds it (Mario Tennis Fever), and the NSP script then captures it from a boot.
Every registered NRO found is written, including online SDKs such as Epic Online Services: on an offline Switch ldr:ro still loads them, and the host's offline network/SSL/account boundary keeps them offline.
--also names another RomFS searched for the NROs after the game's own (the NSP script gives every DLC image): the NRRs are read from <RomFS> alone. Breath of the Wild – Switch 2 Edition
registers its NRO in its own RomFS (.nrr/AllDll.Nin_Ounce_NVN2.nrr) and ships it in the upgrade add-on (01007EF00011F003: .nro/libPorterDll.Nin_Ounce_NVN2.snro).
<nrr name> picks one NRR (default: every NRR; Super Smash Bros. Ultimate 13.0.5 ships 14, one per release, cross2_130004.nrr the newest, with the 98 current hashes).
The game passes nn::ro::LoadModule the NRO's bytes; the host finds the rewritten copy by that SHA-256 (hle_ro.c), so the names here are only labels: nro<index> in hash order.
Where: a loose file whose bytes at +0x10 are NRO0 (Hades and Hades II ship their EOS SDK so); the .nro files among the current files of an archive with an index (Super Smash Bros. Ultimate's data.arc,
read by dm/gfx/tools/smash_arc.py: 98 NROs, while the NRRs of every older release also register 666 superseded copies the archive still holds, which are left out); else a scan of the
other RomFS files for stored NROs and zstd frames that inflate to one (on data.arc: all 764 registered hashes in 7 minutes); and NERD's Hagi .nrolz files, an NRO compressed with
LZ4 (the uncompressed size as a big-endian u32, then one LZ4 block), which Hagi unpacks and loads (Super Mario 3D All-Stars' Super Mario Sunshine: its statically recompiled game);
zstd-compressed .nro.zs / .nro.zst files, including frames compressed with the dictionaries of Pack/ZsDic.pack.zs (Tears of the Kingdom – Switch 2 Edition);
Yaz0-compressed .snro files (Nintendo EPD's .s prefix for a Yaz0 file: Breath of the Wild – Switch 2 Edition), or .nro files that start with Yaz0;
and Nintendo 64 – Nintendo Classics embeds its per-title NROs in zlib-compressed .dtz archives."""
from contextlib import ExitStack
import hashlib, struct, sys
from multiprocessing import Pool
from multiprocessing.util import Finalize
from decomp import ZSTD_MAGIC, lz4_block, sarc_zs_dicts, zs_dict_id, zstd_mod as _zstd_mod
from hovercraft import read_dtz
from romfs import os, open, mmap, reuse_descriptors
from yaz0dec import YAZ0_MAGIC, yaz0

_ZDICTS, _ZD = {}, {}   # raw zstd dictionaries by ID (set in pool workers) and their digested form in this process


def _scan_init(zdicts, roots):
    global _ZDICTS, _ZD
    _ZDICTS, _ZD = zdicts, {}
    descriptors = ExitStack()
    descriptors.enter_context(reuse_descriptors(roots))
    Finalize(None, descriptors.close, exitpriority=0)


def zstd_mod():
    return _zstd_mod(exit_on_missing=True)


def zs_dicts(romfs):
    """Zstd dictionaries from Pack/ZsDic.pack.zs (a plain-zstd SARC of *.zsdic files, Nintendo EPD): {dict_id: bytes}, or {} when absent or unreadable."""
    p = os.path.join(romfs, 'Pack/ZsDic.pack.zs')
    if not os.path.exists(p): return {}
    try:
        with open(p, 'rb') as fh:
            d = zstd_mod().decompress(fh.read())
        return sarc_zs_dicts(d, '/Pack/ZsDic.pack.zs')
    except Exception:
        return {}


def _zstd_dict(zstd, zdicts, cache, did):
    """Return (ok, ZstdDict | None) for dictionary ID did, caching digested dictionaries per process."""
    if not did: return True, None
    if did in cache: return cache[did]
    if did not in zdicts: return False, None
    try:
        res = (True, zstd.ZstdDict(zdicts[did]))
    except Exception:
        res = (False, None)
    cache[did] = res
    return res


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


def frame(mm, p, zstd, zdict=None):
    dec = zstd.ZstdDecompressor(zstd_dict=zdict) if zdict is not None else zstd.ZstdDecompressor()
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
    path, a, b, want = job
    zstd = zstd_mod(); out = []
    with open(path, 'rb') as f:
        mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        for h, off, body in stored_nros(mm, a, b, want):
            out.append((h, path, off, 'stored', body))
        p = mm.find(ZSTD_MAGIC, a, b)
        while p != -1:
            try:
                ok, zd = _zstd_dict(zstd, _ZDICTS, _ZD, zs_dict_id(mm[p:p + 16]))
                if ok:
                    dec = zstd.ZstdDecompressor(zstd_dict=zd) if zd is not None else zstd.ZstdDecompressor()
                    head = dec.decompress(mm[p:p + 0x48000], max_length=0x40)
                    if nro_size(head):
                        body = frame(mm, p, zstd, zd); h = hashlib.sha256(body).digest()
                        if h in want: out.append((h, path, p, 'zstd', body))
            except Exception:
                pass
            p = mm.find(ZSTD_MAGIC, p + 4, b)
        mm.close()
    return out


def parse(argv):   # (RomFS, out dir, NRR name or None, missing-ok, the --also RomFS list)
    args, also, missing_ok, i = [], [], False, 0
    while i < len(argv):
        a = argv[i]; i += 1
        if a == '--missing-ok': missing_ok = True
        elif a == '--also':
            if i == len(argv): sys.exit('[RED] --also needs a RomFS')
            also.append(argv[i]); i += 1
        else: args.append(a)
    if len(args) not in (2, 3): sys.exit('usage: nro_collect.py <RomFS> <out dir> [<nrr name>] [--missing-ok] [--also <RomFS>]...')
    return args[0], args[1], args[2] if len(args) > 2 else None, missing_ok, also


def main():
    romfs, out, only, missing_ok, also = parse(sys.argv[1:])
    roots = [romfs] + also
    def rel(p, root):   # where a file is, for nro.tsv: its path in the game's RomFS, or <the other RomFS's name>:<path>
        return os.path.relpath(p, root) if root == romfs else f'{os.path.basename(os.path.normpath(root))}:{os.path.relpath(p, root)}'
    with reuse_descriptors(roots):
        want = nrr_hashes(romfs, only)
        if not want: sys.exit(f'no NRR file with hashes in {romfs}')
        os.makedirs(out, exist_ok=True)
        zdicts, zcache = zs_dicts(romfs), {}
        found, big, indexed = {}, [], 0
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'gfx', 'tools'))
        import smash_arc
        for root, (dp, _, fs) in ((r, w) for r in roots for w in os.walk(r)):
            if not indexed and len(found) == len(want): break
            for f in sorted(fs):
                if not indexed and len(found) == len(want): break
                p = os.path.join(dp, f); sz = os.path.getsize(p)
                if f.endswith('.nrr'): continue
                fl = f.lower()
                if fl.endswith('.dtz') and want.keys() - found.keys():
                    data = read_dtz(p)
                    for h, off, body in stored_nros(data, 0, len(data), want.keys() - found.keys()):
                        found[h] = (f'{rel(p, root)}+{off:#x}', 'zlib', body)
                if fl.endswith(('.nro.zs', '.nro.zst')) and sz >= 8 and want.keys() - found.keys():
                    with open(p, 'rb') as fh: raw = fh.read()
                    if raw[:4] == ZSTD_MAGIC:
                        zstd = zstd_mod()
                        ok, zd = _zstd_dict(zstd, zdicts, zcache, zs_dict_id(raw))
                        if ok:
                            try:
                                body = zstd.decompress(raw, zstd_dict=zd) if zd is not None else zstd.decompress(raw)
                            except Exception:
                                body = b''
                            if nro_size(body[:0x40]) == len(body):
                                h = hashlib.sha256(body).digest()
                                if h in want:
                                    found[h] = (rel(p, root), 'zstd', body)
                                    continue
                    if sz >= 0x40: big.append((p, sz, root))
                    continue
                if sz < 0x40: continue
                with open(p, 'rb') as fh: head = fh.read(0x40)
                if fl.endswith(('.snro', '.nro')) and head[:4] == YAZ0_MAGIC:
                    if want.keys() - found.keys():
                        try: body = yaz0(open(p, 'rb').read(), rel(p, root))
                        except ValueError as e: print(f'[RED] {e}'); body = b''
                        if nro_size(body[:0x40]) == len(body):
                            h = hashlib.sha256(body).digest()
                            if h in want: found[h] = (rel(p, root), 'yaz0', body)
                    continue
                if fl.endswith('.nrolz'):   # NERD's Hagi: LZ4 block behind its big-endian uncompressed size
                    raw = open(p, 'rb').read()
                    try: body = lz4_block(raw[4:], struct.unpack('>I', raw[:4])[0])
                    except ValueError: body = b''
                    if nro_size(body[:0x40]) == len(body):
                        h = hashlib.sha256(body).digest()
                        if h in want: found[h] = (rel(p, root), 'lz4', body)
                    continue
                if nro_size(head) == sz:
                    body = open(p, 'rb').read(); h = hashlib.sha256(body).digest()
                    if h in want: found[h] = (rel(p, root), 'loose', body)
                elif head[:8] == smash_arc.MAGIC:
                    # an archive with an index (Super Smash Bros. Ultimate's data.arc): the .nro files among its current files. Its superseded copies, which every older release's NRR still
                    # registers (764 hashes in 14 NRRs, 98 current), are never loaded and are left out
                    indexed += 1; nro = smash_arc.hash40('nro')
                    with open(p, 'rb') as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as m:
                        for e in smash_arc.files(p):
                            if e[4] != nro: continue
                            body = smash_arc.read(m, e); h = hashlib.sha256(body).digest()
                            if h in want: found[h] = (f'{rel(p, root)}#{e[0]:010x}', 'index', body)
                            else: print(f'[RED] {rel(p, root)}#{e[0]:010x}: an NRO that no NRR registers')
                elif head[:4] != b'CRA.': big.append((p, sz, root))   # Camelot's archive is scrambled, so no scan can find anything in it (dm/gfx/tools/cra.py)
        if indexed:   # the NROs a game loads are the current files of its archives: the hashes not among them belong to superseded copies
            print(f'{len(found)} NROs among the current files of {indexed} indexed archive(s); {len(want) - len(found)} registered hashes are superseded copies, left out')
            want = {h: n for h, n in want.items() if h in found}
        left = {h for h in want if h not in found}
        if left and big:
            jobs = []
            for p, sz, _ in big:
                step = max(64 << 20, (sz + 47) // 48)
                jobs += [(p, a, min(sz, a + step + 0x40), left) for a in range(0, sz, step)]
            print(f'{len(want)} registered NROs, {len(found)} loose; scanning {len(big)} files ({sum(s for _, s, _ in big) / 2**30:.1f} GB) for the other {len(left)}', flush=True)
            root_of = {p: root for p, _, root in big}
            with Pool(min(10, os.cpu_count() or 4), initializer=_scan_init, initargs=(zdicts, roots)) as pool:
                for r in pool.imap_unordered(scan, jobs):
                    for h, path, off, how, body in r:
                        found.setdefault(h, (f'{rel(path, root_of[path])}+{off:#x}', how, body))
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
