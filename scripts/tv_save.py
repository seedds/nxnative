#!/usr/bin/env python3
"""Files for a game's save on the Apple TV: lay them out as the save holds them, bundle them with the app (build_ipa_from_nsp.py --platform tvos --save-files),
or copy them into the save of an app already installed.

Usage:
  python3 scripts/tv_save.py push <folder | file | pack> [...]   copy into the installed game's save (the game is closed first)
  python3 scripts/tv_save.py list [path in the save]              list the save's files (default: its top level)
  options: --device UDID (else TV_DEVICE, else the only paired Apple TV), --bundle ID (else TV_BUNDLE, else the only nxnative app on it)

What a source becomes (layout):
  a folder          its contents, at the same paths in the save (a folder holding games/... lands under the save's games/...)
  a file            the save's top level, under its own name
  a Minecraft pack  .mcpack / .mcaddon / .mctemplate / .zip, or a folder with a manifest.json: each pack it holds goes to games/com.mojang/<resource_packs|behavior_packs|
                    skin_packs|world_templates>/<pack folder>, where the game finds it; turn it on in the world's settings
  any other .zip    unpacked, then as a folder

The game runs from a copy of save/ (save.work/) made at each start and replaces save/ with it whenever it saves, so push closes the game first: files written while it runs would be lost.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

SAVE = 'Library/Caches/save'
PACK_DIRS = {'resources': 'resource_packs', 'data': 'behavior_packs', 'script': 'behavior_packs', 'skin_pack': 'skin_packs', 'world_template': 'world_templates'}
MINECRAFT_PACKS = 'games/com.mojang'
PACK_SUFFIXES = ('.mcpack', '.mcaddon', '.mctemplate')


class Error(Exception):
    pass


# ---------- Layout ----------

def _unzip(source, into):
    dest = into / source.stem
    with zipfile.ZipFile(source) as z: z.extractall(dest)
    for inner in list(dest.rglob('*')):   # a .mcaddon often holds .mcpack files rather than folders
        if inner.is_file() and inner.suffix.lower() in PACK_SUFFIXES:
            with zipfile.ZipFile(inner) as z: z.extractall(inner.with_suffix(''))
            inner.unlink()
    return dest


def minecraft_packs(folder):
    """(folder, kind folder, name) of each Minecraft pack under folder: a folder with a manifest.json whose modules name a known pack type."""
    packs = []
    for manifest in sorted(folder.rglob('manifest.json')):
        try: data = json.loads(manifest.read_text(encoding='utf-8-sig'))
        except (json.JSONDecodeError, UnicodeDecodeError): continue
        if not isinstance(data, dict): continue
        types = {m.get('type') for m in data.get('modules', []) if isinstance(m, dict)}
        kind = next((PACK_DIRS[t] for t in PACK_DIRS if t in types), None)
        if kind: packs.append((manifest.parent, kind, data.get('header', {}).get('name', manifest.parent.name)))
    return packs


def _copy_tree(src, dest, files):
    for f in sorted(p for p in src.rglob('*') if p.is_file() and not any(part.startswith('.') for part in p.relative_to(src).parts)):
        rel = f.relative_to(src)
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dest / rel)
        files.append(dest / rel)


def layout(sources, dest, say=print):
    """The sources laid out as the save holds them, in dest (made anew), with dest/.stamp: a hash of every path and byte, which the app compares to decide whether to copy again.
    Returns the number of files."""
    if dest.exists(): shutil.rmtree(dest)
    dest.mkdir(parents=True)
    files = []
    with tempfile.TemporaryDirectory() as tmp:
        for s in sources:
            src = Path(s).expanduser().resolve()
            if not src.exists(): raise Error(f'not found: {src}')
            if src.is_file() and src.suffix.lower() in PACK_SUFFIXES + ('.zip',): src = _unzip(src, Path(tmp))
            if src.is_file():
                shutil.copy2(src, dest / src.name); files.append(dest / src.name)
                say(f'save file: {src.name}'); continue
            packs = minecraft_packs(src)
            if packs:
                for folder, kind, name in packs:
                    n = len(files)
                    _copy_tree(folder, dest / MINECRAFT_PACKS / kind / folder.name, files)
                    say(f'Minecraft pack: {name} -> {MINECRAFT_PACKS}/{kind}/{folder.name} ({len(files) - n} files)')
            else:
                n = len(files)
                _copy_tree(src, dest, files)
                say(f'save files: {src.name}/ ({len(files) - n} files, at the same paths in the save)')
    stamp = hashlib.sha256()
    for f in sorted(files):
        stamp.update(f.relative_to(dest).as_posix().encode() + b'\0'); stamp.update(f.read_bytes())
    (dest / '.stamp').write_text(stamp.hexdigest() + '\n')
    return len(files)


# ---------- The installed app ----------

def _json(*args):
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / 'out.json'
        subprocess.run(['xcrun', 'devicectl', *args, '--quiet', '--json-output', str(out)], capture_output=True)
        return json.loads(out.read_text()) if out.is_file() else {}


def devicectl(*args, check=True):
    r = subprocess.run(['xcrun', 'devicectl', *args], capture_output=True, text=True)
    if check and r.returncode: raise Error(f'devicectl {" ".join(args[:2])} failed:\n{r.stderr.strip()[-1500:]}')
    return r


def find_device(given):
    if given: return given
    tvs = [d['hardwareProperties']['udid'] for d in _json('list', 'devices').get('result', {}).get('devices', [])
           if d.get('hardwareProperties', {}).get('deviceType') == 'appleTV' and d.get('connectionProperties', {}).get('pairingState') == 'paired']
    if len(tvs) != 1: raise Error(f'{len(tvs)} paired Apple TVs: pass --device <UDID> (or set TV_DEVICE)')
    return tvs[0]


def find_bundle(device, given):
    """The bundle ID given, else the only nxnative app on the Apple TV (its executable is DmIOS)."""
    if given: return given
    apps = [(a.get('bundleIdentifier', ''), a.get('name', '')) for a in _json('device', 'info', 'apps', '--device', device).get('result', {}).get('apps', [])
            if '/DmIOS.app' in a.get('url', '')]
    if len(apps) != 1: raise Error(f'{len(apps)} nxnative apps on the Apple TV ({", ".join(f"{b} ({n})" for b, n in apps) or "none"}): pass --bundle <ID> (or set TV_BUNDLE)')
    return apps[0][0]


def save_files(device, bundle, sub):
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / 'out.json'
        devicectl('device', 'info', 'files', '--device', device, '--domain-type', 'appDataContainer', '--domain-identifier', bundle,
                  '--subdirectory', f'{SAVE}/{sub}'.rstrip('/'), '--quiet', '--json-output', str(out), check=False)
        return json.loads(out.read_text()).get('result', {}).get('files', []) if out.is_file() else []


def close_game(device):
    procs = json.loads(devicectl('device', 'info', 'processes', '--device', device, '--quiet', '--json-output', '/dev/stdout', check=False).stdout or '{}')
    for proc in procs.get('result', {}).get('runningProcesses', []):
        if 'DmIOS.app' in proc.get('executable', ''):
            print('closing the game on the Apple TV')
            devicectl('device', 'process', 'terminate', '--device', device, '--pid', str(proc['processIdentifier']), check=False)


def push(sources, device, bundle):
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp) / 'save'
        if not layout(sources, tree): raise Error('nothing to copy')
        close_game(device)
        files = sorted(f for f in tree.rglob('*') if f.is_file() and f.name != '.stamp')
        for i, f in enumerate(files, 1):
            devicectl('device', 'copy', 'to', '--device', device, '--domain-type', 'appDataContainer', '--domain-identifier', bundle,
                      '--source', str(f), '--destination', f'{SAVE}/{f.relative_to(tree).as_posix()}')
            if i % 50 == 0: print(f'  {i}/{len(files)}')
        print(f'{len(files)} file(s) copied into {bundle}\'s save; start the game (Minecraft: turn the packs on in the world\'s settings)')


def main(argv):
    head, _, rest = (__doc__ or '').partition('\n\n')
    ap = argparse.ArgumentParser(description=head, formatter_class=argparse.RawDescriptionHelpFormatter, epilog=rest)
    ap.add_argument('command', choices=('push', 'list'))
    ap.add_argument('paths', nargs='*')
    ap.add_argument('--device', default=os.environ.get('TV_DEVICE'))
    ap.add_argument('--bundle', default=os.environ.get('TV_BUNDLE'))
    args = ap.parse_args(argv)
    device = find_device(args.device)
    bundle = find_bundle(device, args.bundle)
    if args.command == 'push':
        if not args.paths: raise Error('push: give the files, folders or packs to copy')
        push(args.paths, device, bundle)
    else:
        sub = args.paths[0] if args.paths else ''
        for e in save_files(device, bundle, sub):
            if '/' not in e.get('relativePath', '').rstrip('/'): print(e.get('relativePath'))


if __name__ == '__main__':
    try: main(sys.argv[1:])
    except Error as e: sys.exit(str(e))
