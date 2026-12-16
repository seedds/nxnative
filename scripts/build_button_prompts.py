#!/usr/bin/env python3
"""Build controller-specific RomFS overlays from a local nxnative build. See docs/playing.md."""
import argparse
import importlib.util
import os
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'dm/games'), str(ROOT / 'dm/tools')]
import game
import romfs

BUTTONS = 'A B X Y LS RS L R ZL ZR PLUS MINUS LEFT UP RIGHT DOWN'.split()


def mapping(spec, letters):
    """Physical positions in dm_input.h order -> game buttons, as in button_prompts.h."""
    dest = list(range(16))
    for entry in spec.upper().rstrip(',').split(',') if spec else ():
        if not entry:
            raise ValueError('empty DM_PAD_MAP entry')
        src, _, target = entry.partition('=')
        if src in ('GL', 'GR') and target in (*BUTTONS, 'NONE'):
            continue
        dest[BUTTONS.index(src)] = BUTTONS.index(target)
    if letters:
        dest[:4] = [dest[i] for i in (1, 0, 3, 2)]
    if len(set(dest)) != 16:
        raise ValueError('Prompts require a one-to-one button map. Include both sides of each swap.')
    return ''.join(format(i, 'x') for i in dest)


def publish(folder, files):
    # Readers only accept a complete pack. Replace individual files atomically so an
    # already opened file stays usable if this pack is built again.
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / 'files.tsv'
    marker.unlink(missing_ok=True)
    rows = []
    for path, data in files:
        out = folder / 'romfs' / path
        out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=out.parent, delete=False) as tmp:
            tmp.write(data)
        os.replace(tmp.name, out)
        rows.append(f'{len(data)}\t{path}\n')
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
        tmp.write(''.join(rows).encode())
    os.replace(tmp.name, marker)
    print(f'Built {folder / "romfs"}', flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('build', type=Path, help='the <title ID>_build folder')
    ap.add_argument('--version', help='package version, e.g. v131072 (default: the only installed supported build)')
    ap.add_argument('--link-mac', action='store_true', help='link the packs to this title in Mac Application Support')
    ap.add_argument('--fetch', action='store_true', help='download the pinned external prompt generator and fonts if missing')
    ap.add_argument('--pad-map', default=os.getenv('DM_PAD_MAP', ''), help='DM_PAD_MAP to prepare, e.g. A=B,B=A')
    ap.add_argument('--face', choices=['ps4', 'ps5', 'xbox'], action='append', help='repeat to select faces, default all')
    args = ap.parse_args()
    build = args.build.resolve()
    if not re.fullmatch('[0-9A-Fa-f]{16}_build', build.name) or not build.is_dir() or build.is_relative_to(ROOT):
        ap.error('expected an existing <title ID>_build folder outside the checkout')
    gid = build.name[:16].upper()
    profile = game.load(gid)
    builder = profile.table('prompts.py')
    if not builder.is_file():
        ap.error(f'no prompt builder for {gid}')
    versions = [v for v in profile.builds() if (build / f'patched_{v}/main.fixups.tsv').is_file()]
    version = args.version or (versions[0] if len(versions) == 1 else None)
    if version not in versions:
        ap.error(f'select one installed --version from {versions}')
    bid = profile.builds()[version]['main']
    fixups = (build / f'patched_{version}/main.fixups.tsv').read_text()
    if not re.search(rf'^# BUILD_ID\s+{re.escape(bid)}$', fixups, re.M):
        ap.error('main build ID does not match the game profile')
    source = romfs.source(build / 'extract' / version)
    work = build.parent / f'{gid}-work' / 'prompts'
    work.mkdir(parents=True, exist_ok=True)
    spec = importlib.util.spec_from_file_location('game_prompts', builder)
    if spec is None or spec.loader is None:
        raise ValueError(f'cannot load prompt builder {builder}')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    maps = [mapping(args.pad_map, letters) for letters in (False, True)]
    link = Path.home() / 'Library/Application Support/nxnative' / gid / 'prompts'
    packs = build / 'prompts'
    if args.link_mac and (link.exists() or link.is_symlink()) and link.resolve() != packs:
        ap.error(f'{link} already exists. Set DM_PROMPT_DIR={packs} instead.')
    assets = module.prepare(source, work, args.fetch)
    for face in dict.fromkeys(args.face or ['ps4', 'ps5', 'xbox']):
        for key in maps:
            publish(packs / bid / face / key, module.overlay(assets, face, key))
    if args.link_mac and not link.exists():
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(packs, target_is_directory=True)
        print(f'Linked {link} to {packs}')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, ImportError) as exc:
        sys.exit(f'Button prompts: {exc}')
