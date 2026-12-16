#!/usr/bin/env python3
"""Generate the native fullscreen canvas overlays from Ocarina of Time 1.1.1's own extracted files."""
import argparse
from pathlib import Path
import sys
import tempfile

DM = Path(__file__).resolve().parents[1] / 'dm'
sys.path.insert(0, str(DM / 'tools'))
import canvas_4k
import decomp
import romfs

GAME = '0400486024DEC000'
PROFILE = canvas_4k.profile_for(GAME)


def build(extract, output, zstd):
    with (extract / 'ExeFS/main').open('rb') as f:
        header = f.read(80)
    if PROFILE is None:
        raise ValueError('missing Ocarina of Time canvas profile')
    if header[:4] != b'NSO0' or header[64:80].hex() != PROFILE['BUILD']:
        raise ValueError('expected Ocarina of Time v131072 (1.1.1)')
    files = canvas_4k.resources(romfs.source(extract), PROFILE, zstd)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(f'choose a new overlay folder, {output} already exists')
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / 'romfs'
        canvas_4k.write(stage, files)
        stage.rename(output)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('extract', type=Path, help='the build folder’s extract/v131072 directory')
    ap.add_argument('output', type=Path, help='new overlay directory in the game folder')
    args = ap.parse_args()
    zstd = decomp.zstd_mod(exit_on_missing=True)
    try:
        build(args.extract, args.output, zstd)
    except (OSError, ValueError, ImportError, KeyError, zstd.ZstdError) as e:
        sys.exit(f'[RED] {e}')
    print(f'DM_CANVAS_4K={args.output.resolve()}')


if __name__ == '__main__':
    main()
