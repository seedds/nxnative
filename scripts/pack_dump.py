#!/usr/bin/env python3
# Game files already extracted (a console dump: folders, not NSPs) → the layout build_ipa_from_nsp.py extracts NSPs into. build_ipa_from_nsp.py calls this when it is given such a folder, and
# goes on with its other steps; run on its own, this script does only this step.
# The dump folder holds:
#   base/exefs/ (main, main.npdm, sdk, rtld, subsdk*), base/romfs/   (base/romfs is optional when an update has its RomFS: that one is whole, and nothing packs the base's for it)
#   updates/<version>/exefs/, updates/<version>/romfs/   (optional; <version> is the title version as a decimal number, 458752 = 0x70000)
#   dlc/<DLC title ID>/<n>/romfs/   (optional; the DLC title ID in hex)
#   A dump may have no base/ when it holds an update: the update's folder is the whole game (below), so the base game adds nothing to it (Fire Emblem Fortune's Weave: updates/131072 only).
#   exefs/ and romfs/ directly in the folder count as base/: one version of the game, as `nup extract` writes it (issue #1265).
# An update's RomFS in such a dump is the patched RomFS (base + the update's BKTR patch, the tree the game sees), not a patch: it is packed on its own, never laid over the base
# (Donkey Kong Bananza 458752 drops 42 base files, among them the Product.100 tables its Product.200 ones replace).
# Writes, under the build folder (<dump folder>/<title ID>_build unless --work-dir names another):
#   extract/v<version>/ExeFS/   the newest version's code modules (APFS clones, or copies on another volume)
#   extract/v<version>/RomFS.img   its RomFS as one image (dm/tools/romfs_image.py: the host's DM_ROMFS, the IPA's romfs.img)
#   aoc/<index>.img   each DLC's RomFS (index = DLC title ID − base title ID − 0x1000), the host's DM_AOC_DIR
#   extract/v<version>/control.nacp, icon.jpg   from an extracted Control NCA (control/control.nacp, control/icon_*.dat; an Ounce 0400 program prefers control/Acd_1/), or loose adjacent files, when present
# The title ID is the program ID in main.npdm. A repeat run keeps code modules that are the same and an image whose source tree, packer and image are unchanged (romfs_image.py --reuse).
# Usage: pack_dump.py <dump folder> [--version N] [--work-dir DIR]   (exit 1 on error)
import argparse, filecmp, hashlib, json, os, shutil, struct, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'dm/tools'))
import nacp as _nacp, npdm as _npdm, romfs_image

ICON_LANGS = tuple(name.replace(' ', '') for _, name in _nacp.LANGUAGES)   # Nintendo's Control NCA icon_<Language>.dat names, in NACP language order (matches nx_extract)


class Error(Exception): pass


def program_id(npdm):   # the ACI0 program ID of main.npdm
    try: return _npdm.program_id(npdm.read_bytes())
    except _npdm.Error as e: raise Error(f'{npdm}: {e}') from None

def version_program_id(src, app):
    """A whole update can target the Ounce counterpart of the base program."""
    if not has_code(src): raise Error(f'{src}: no exefs/main.npdm')
    pid = program_id(src / 'exefs/main.npdm')
    if pid == app or (app >> 56 == 1 and pid == app + (3 << 56)):
        return pid
    raise Error(f'{src}: program ID {pid:016X}, the base is {app:016X}')


def clone(src, dst):   # an APFS clone on the same volume, else a copy
    if subprocess.run(['cp', '-c', src, dst], capture_output=True).returncode != 0: shutil.copy2(src, dst)


def exefs(src, dst):
    files = sorted(f for f in src.iterdir() if f.is_file() and not f.name.startswith('.'))
    if dst.is_dir() and {f.name for f in files} == {f.name for f in dst.iterdir()} and all(filecmp.cmp(f, dst / f.name, shallow=False) for f in files): return
    tmp = dst.with_name(dst.name + '.partial')
    shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
    for f in files: clone(f, tmp / f.name)
    shutil.rmtree(dst, ignore_errors=True); tmp.rename(dst)


def pack(src, img, say=print):
    img.parent.mkdir(parents=True, exist_ok=True)
    say(f'packing {src} → {img}')
    try: n = romfs_image.pack(src, img, reuse=True)
    except RuntimeError as e: raise Error(f'{src}: {e}') from e   # the files changed while packing
    say(f'  {n:,} entries, {img.stat().st_size / 2**30:.2f} GB')


def has_code(src):   # base/ or updates/<version>/ with its code
    return (src / 'exefs/main.npdm').is_file()


def is_version(src):   # base/ or updates/<version>/ with its code and its RomFS
    return has_code(src) and (src / 'romfs').is_dir()


def updates(folder):   # {version: updates/<version>/}
    u = folder / 'updates'
    return {int(p.name): p for p in u.iterdir() if p.is_dir() and p.name.isdigit()} if u.is_dir() else {}


def programs(folder):
    """{program index: its folder} of a KaiDump of a Nintendo Switch 2 Edition (game_switch1/ = program 0, game_switch2/ = the Switch 2 program, each with exefs/ and romfs/), else {}.
    Returns {} cleanly on invalid or colliding main.npdm so boolean folder probes (is_dump) never raise."""
    s1, s2 = folder / 'game_switch1', folder / 'game_switch2'
    if not (is_version(s1) and is_version(s2)): return {}
    try:
        p1 = program_id(s1 / 'exefs/main.npdm') & 0xFFF
        p2 = program_id(s2 / 'exefs/main.npdm') & 0xFFF
    except (Error, OSError):
        return {}
    if p1 != 0 or p2 == 0: return {}
    return {0: s1, p2: s2}


def base_of(folder):   # the base game's folder: game_switch1/ of a KaiDump, base/, or the folder itself when it holds the version directly; None when it has neither
    if programs(folder): return folder / 'game_switch1'
    if has_code(folder / 'base'): return folder / 'base'
    return folder if is_version(folder) else None


def is_dump(folder):   # whether a folder has the layout above: a base game's code with a RomFS beside it or in an update, or an update with its code and RomFS and no base
    base, ups = base_of(folder), updates(folder).values()
    if base: return (base / 'romfs').is_dir() or any((p / 'romfs').is_dir() for p in ups)
    return any(is_version(p) for p in ups)


def identities(dump, app, vers):
    """(application owner ID, add-on content base ID) from the dump's selected control metadata (newest update, then base),
    falling back to owner = app & ~0xFFF and aoc_base = owner + 0x1000 (matching pack_nup.py)."""
    base = base_of(dump)
    ordered = [vers[v] for v in sorted(vers, reverse=True)] + ([base] if base else [])
    parsed = [_nacp.ids(p) for src in ordered if (p := control_sources(src, app=app)['control.nacp']) is not None]
    owner = next((o for o, _ in parsed if o is not None), app & ~0xFFF)
    aoc = next((a for _, a in parsed if a is not None), owner + 0x1000)
    return owner, aoc


def scan(dump):
    """What a dump folder holds: (title ID, {update version: its folder}, {DLC title ID: its RomFS folder}). The title ID is the base game's program ID, else the newest whole update's"""
    if not is_dump(dump): raise Error(f'{dump}: no base/exefs/main.npdm with a RomFS in base/ or updates/<version>/, nor exefs/main.npdm and romfs in the folder or in updates/<version>/')
    vers = updates(dump)
    app = program_id((base_of(dump) or max((p for p in vers.values() if is_version(p)), key=lambda p: int(p.name))) / 'exefs/main.npdm')
    if app & 0x800: raise Error(f'{dump}: base program ID {app:016X} is not a base title ID')
    owner, aoc_base = identities(dump, app, vers)
    dlc = {}
    for d in sorted(p for p in (dump / 'dlc').iterdir() if p.is_dir()) if (dump / 'dlc').is_dir() else []:
        try: tid = int(d.name, 16)
        except ValueError: raise Error(f'{d}: not a DLC title ID') from None
        if not 0 < tid - aoc_base <= 2000:
            raise Error(f'{d}: {tid:016X} is not a DLC of {owner:016X} (its add-on content IDs start at {aoc_base:016X})')
        roms = sorted(d.glob('*/romfs')) or ([d / 'romfs'] if (d / 'romfs').is_dir() else [])
        if len(roms) != 1: raise Error(f'{d}: expected one <n>/romfs folder, found {len(roms)}')
        dlc[tid] = roms[0]
    return app, vers, dlc


def pick_icon(directory):   # Control NCA localized JPEG in NACP language order (American English, British English, …), else first sorted icon_*.dat
    for lang in ICON_LANGS:
        p = directory / f'icon_{lang}.dat'
        if p.is_file(): return p
    return next((p for p in sorted(directory.glob('icon_*.dat')) if p.is_file()), None)


def control_sources(src, app=None):
    """Extracted Control NCA files inside a chosen version directory (src), with loose src/{control.nacp,icon.jpg} fallback.
    An Ounce (0400) program prefers control/Acd_1/ over control/; other programs ignore Acd_1/. Never walks above src."""
    ctrl = src / 'control'
    try: ounce = program_id(src / 'exefs/main.npdm') >> 56 == 0x04
    except (OSError, Error): ounce = (app >> 56 == 0x04) if app is not None else False
    acd = ctrl / 'Acd_1'
    dirs = (acd, ctrl) if ounce and acd.is_dir() else (ctrl,)
    nacp_src = next((p for p in (*(d / 'control.nacp' for d in dirs), src / 'control.nacp') if p.is_file()), None)
    icon_src = next((p for d in (*dirs, src) if (p := pick_icon(d)) is not None), None)   # KaiDump puts icon_<Language>.dat beside control.nacp
    if icon_src is None and (src / 'icon.jpg').is_file(): icon_src = src / 'icon.jpg'
    return {'control.nacp': nacp_src, 'icon.jpg': icon_src}


def copy_control(src, out):   # map extracted Control NCA metadata to nx_extract's layout (out/{control.nacp,icon.jpg}), clearing stale outputs
    for name, source in control_sources(src).items():
        dest = out / name
        if source is None: dest.unlink(missing_ok=True); continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.is_file() and not dest.is_symlink() and filecmp.cmp(source, dest, shallow=False): continue
        dest.unlink(missing_ok=True)
        clone(source, dest)


def _remove_entry(path):   # remove a generated file, symlink (without following it) or directory inside the version output folder
    if path.is_dir() and not path.is_symlink(): shutil.rmtree(path)
    else: path.unlink(missing_ok=True)


def layered_entries(under, own):
    """romfs_image.entries() for own's files laid over under's (own wins on collisions), skipping AppleDouble '._*' entries. Packs directly from the two trees without copying or linking."""
    ents = [[b'', (os.fspath(under), os.fspath(own)), True, 0, 0]]
    i = 0
    while i < len(ents):
        _, paths, isdir, _, _ = ents[i]
        if isdir:
            merged = {}
            for root in paths:
                for name, path, child_dir in romfs_image.children(root):
                    if name.startswith(b'._'): continue
                    prev = merged.get(name)
                    if child_dir and prev is not None and prev[1]:
                        merged[name] = (prev[0] + (path,), True)
                    else:
                        merged[name] = ((path,) if child_dir else path, child_dir)
            kids = sorted(merged.items())
            ents[i][3], ents[i][4] = len(ents), len(kids)
            ents.extend([name, p, d, 0, 0] for name, (p, d) in kids)
        i += 1
    return ents


def layered_digest(under, own, ents):
    h = hashlib.sha256(Path(romfs_image.__file__).read_bytes() + Path(__file__).read_bytes())
    h.update(os.fsencode(os.path.realpath(under)) + b'\0' + os.fsencode(os.path.realpath(own)) + b'\0')
    for name, path, isdir, _, _ in ents:
        h.update(struct.pack('<I?', len(name), isdir)); h.update(name)
        ids = [romfs_image.file_identity(p) for p in path] if isdir else romfs_image.file_identity(path)
        h.update(json.dumps(ids).encode() + b'\0')
    return h.hexdigest()


def layered_size(under, own):   # total bytes of the layered RomFS (own over under), for disk-space and progress estimates
    return sum(os.stat(path).st_size for _, path, isdir, _, _ in layered_entries(under, own) if not isdir)


def pack_layered(under, own, img, say=print):
    img.parent.mkdir(parents=True, exist_ok=True)
    dst = os.fspath(img)
    ents = layered_entries(under, own)
    digest = layered_digest(under, own, ents)
    if romfs_image.reusable(dst, digest):
        say(f'packing {own} over {under} → {img} (reused)')
        return
    say(f'packing {own} over {under} → {img}')
    part = dst + '.part'
    try:
        romfs_image.write(ents, dst, romfs_image.copy_file)
        if layered_digest(under, own, layered_entries(under, own)) != digest:
            raise Error(f'{own}: RomFS changed while packing; run the packer again when its files are stable')
        romfs_image.publish(part, dst, digest)
    except BaseException:
        try: Path(part).unlink(missing_ok=True)
        except OSError: pass
        raise
    say(f'  {len(ents):,} entries, {img.stat().st_size / 2**30:.2f} GB')


def pack_version(src, app, out, say=print, under=None, siblings=None):   # one version's folder → out/ExeFS, out/RomFS.img, control metadata and optional romfs_programs/<index>.img
    if not (src / 'exefs/main').is_file() or not (src / 'exefs/main.npdm').is_file() or not (src / 'romfs').is_dir(): raise Error(f'{src}: no exefs/main, exefs/main.npdm and romfs')
    if (pid := program_id(src / 'exefs/main.npdm')) != app: raise Error(f'{src}: program ID {pid:016X}, the base is {app:016X}')
    _remove_entry(out / 'extract.key')   # not nx_extract's output: an NSP build of this version extracts it again
    exefs(src / 'exefs', out / 'ExeFS')
    copy_control(src, out)
    if under is not None: pack_layered(under, src / 'romfs', out / 'RomFS.img', say)
    else: pack(src / 'romfs', out / 'RomFS.img', say)
    progs = out / 'romfs_programs'
    if siblings:
        want = {f'{idx}.img': sd for idx, sd in sorted(siblings.items())}
        for name, sd in want.items(): pack(sd, progs / name, say)
        if progs.is_dir() and not progs.is_symlink():
            keep = {entry for w in want for entry in (w, w + '.inputs.json', w + '.formats')}
            for f in progs.iterdir():
                if f.name not in keep: _remove_entry(f)
    else:
        _remove_entry(progs)
    for name in ('html', 'html.key', 'romfs.layered'): _remove_entry(out / name)


def pack_dlc(app, dlc, aoc, say=print, *, aoc_base=None):   # {DLC title ID: its RomFS folder} → aoc/<index>.img; images of DLC no longer in the folder go
    base = (app & ~0xFFF) + 0x1000 if aoc_base is None else aoc_base
    want = {f'{tid - base}.img': roms for tid, roms in dlc.items()}
    if aoc.is_dir():
        for f in aoc.iterdir():
            if f.name.removesuffix('.inputs.json') not in want: f.unlink()
    for name, roms in want.items(): pack(roms, aoc / name, say)


def main():
    ap = argparse.ArgumentParser(description='Pack a dumped game (base/, updates/<version>/, dlc/) into the extraction layout of build_ipa_from_nsp.py')
    ap.add_argument('dump', type=Path, help='the dump folder (holds base/exefs with base/romfs or updates/<version>/romfs, or updates/<version>/ with exefs and romfs, or exefs and romfs directly)')
    ap.add_argument('--version', type=int, help='the update version to pack (default: the newest in updates/; 0 = the base game)')
    ap.add_argument('--work-dir', type=Path, help='the build folder (default: <dump>/<title ID>_build)')
    a = ap.parse_args()
    dump = a.dump.resolve()
    try:
        app, vers, dlc = scan(dump)
        ver = a.version if a.version is not None else max(vers, default=0)
        if ver and ver not in vers: raise Error(f'no updates/{ver} (have: {", ".join(map(str, sorted(vers))) or "none"})')
        base = base_of(dump)
        if not ver and not base: raise Error(f'{dump}: no base game (base/), only updates {", ".join(map(str, sorted(vers)))}')
        src = vers[ver] if ver else base
        _, aoc_base = identities(dump, app, vers)
        pid = version_program_id(src, app)
        work = (a.work_dir or dump / f'{pid:016X}_build').resolve()
        out = work / 'extract' / f'v{ver}'
        print(f'{pid:016X} version {ver}: {src}', flush=True)
        say = lambda s: print(s, flush=True)
        pack_version(src, pid, out, say)
        pack_dlc(app, dlc, work / 'aoc', say, aoc_base=aoc_base)
    except Error as e: sys.exit(f'[RED] {e}')
    print(f'done: {out}' + (f', {len(dlc)} DLC in {work / "aoc"}' if dlc else ''))


if __name__ == '__main__':
    main()
