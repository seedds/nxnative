#!/usr/bin/env python3
"""Prepare a native 60 FPS Mac variant from a FINAL FANTASY VII build and 7th Heaven NX."""

import argparse
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

GAMES = Path(__file__).resolve().parents[1] / 'dm/games'
TOOLS = GAMES.parent / 'tools'
sys.path[:0] = [str(TOOLS), str(GAMES)]
import game
import nso
import romfs

TITLE = '0100A5B00BDC6000'
LAUNCHER = 'Play FINAL FANTASY VII at 60 FPS.command'
TIMING_INPUTS = ('ff7/resources/ff7_1.02/ff7_en', 'ff7/workingdir/data/battle/battle.lgp')

# Keep the upstream patcher in its own process with its own imports. It selects
# and verifies the code and data patches against stock inputs.
BUILD_PATCH = """
import sys
import nxpaths
nxpaths.install()
import ff7nx_60fps

out, main, exe, battle = sys.argv[1:]
args = ff7nx_60fps.recommended_argv(out=out, nso=main, exe=exe, battle_lgp=battle)
sys.exit(0 if ff7nx_60fps.run(args) else 1)
"""


def write_launcher(stage, build, extracted, out):
    run = build / 'run'
    for name in ('save', 'temp'):
        (run / name).mkdir(parents=True, exist_ok=True)
    env = dict(DM_ROOT=build, DM_ROMFS=extracted / 'RomFS.img', DM_ROMFS_OVERLAY=out / 'romfs',
               DM_SAVE=run / 'save', DM_TEMP=run / 'temp', DM_OBSOLETE=build / 'obsolete',
               DM_MSL_DIR=build / 'shader', DM_FONT_DIR=build / 'font', DM_LANG='en-US',
               DM_WINDOW=1, DM_AUDIO=1, DM_METAL_HUD=1, DM_FRAMEGEN=0, DM_FPS_TARGET=0)
    command = shlex.join(['env', *(f'{key}={value}' for key, value in env.items()),
                          str(build / 'tools/dmhost'), str(out / 'patched')])
    launcher = stage / LAUNCHER
    launcher.write_text(f'#!/bin/sh\ncd {shlex.quote(str(run))} || exit 1\nexec {command}\n')
    launcher.chmod(0o755)


def prepare(build, package, checkout, out, profile):
    if out.exists():
        raise FileExistsError(f'{out} already exists. Choose a new --out directory.')
    extracted = build / 'extract' / package
    exefs = extracted / 'ExeFS'
    stock = build / f'patched_{package}'
    for needed in (build / 'tools/dmhost', build / 'shader/gl/gl_shaders.metallib'):
        if not needed.is_file():
            raise FileNotFoundError(f'{needed} is missing. Finish the --platform mac build first.')

    main_id = nso.read(exefs / 'main').build_id
    upstream = checkout / 'src'
    if not (upstream / 'fps60/ff7nx_60fps.py').is_file():
        raise FileNotFoundError(f'{checkout} is missing src/fps60/ff7nx_60fps.py')
    with TemporaryDirectory(dir=out.parent, prefix=f'.{out.name}-') as scratch_dir:
        scratch = Path(scratch_dir)
        stage = scratch / 'variant'
        patched = stage / 'patched'
        patched.mkdir(parents=True)
        modules = profile.build_modules().get(main_id[:16].hex(), profile.modules_in(exefs))
        for module in modules:
            if module == 'main':
                continue
            build_id = nso.read(exefs / module).build_id[:16].hex()
            fixups = stock / f'{module}.fixups.tsv'
            if f'# BUILD_ID\t{build_id}' not in fixups.read_text().splitlines():
                raise ValueError(f'{fixups} is from a different build than {exefs / module}')
            for suffix in ('patched.bin', 'fixups.tsv', 'gates.tsv'):
                shutil.copy2(stock / f'{module}.{suffix}', patched)

        image = romfs.Path(extracted / 'RomFS.img')
        inputs = [scratch / Path(name).name for name in TIMING_INPUTS]
        for name, dest in zip(TIMING_INPUTS, inputs):
            with (image / name).open('rb') as source, dest.open('wb') as output:
                shutil.copyfileobj(source, output)
        mod_out = scratch / 'mod'
        subprocess.run([sys.executable, '-B', '-c', BUILD_PATCH, str(mod_out),
                        str(exefs / 'main'), *(str(path) for path in inputs)],
                       cwd=upstream, check=True)
        mod = mod_out / 'atmosphere/contents' / TITLE
        replacement = mod / 'exefs/main'
        if nso.read(replacement).build_id != main_id:
            raise ValueError(f'{replacement} is from a different build than {exefs / "main"}')
        subprocess.run([sys.executable, str(TOOLS / 'patch_nso.py'), str(replacement), str(patched), 'main'],
                       env=dict(os.environ, DM_GAME=TITLE), check=True)
        for name in TIMING_INPUTS:
            dest = stage / 'romfs' / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            (mod / 'romfs' / name).rename(dest)
        write_launcher(stage, build, extracted, out)
        stage.rename(out)


def main():
    profile = game.Game(GAMES / TITLE)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('build', type=Path, help='FINAL FANTASY VII build folder from --platform mac')
    parser.add_argument('checkout', type=Path, help='checkout of https://github.com/ppkantorski/7th-Heaven-NX')
    parser.add_argument('--package', default=profile.get('package'), help='extracted package (default: the profile package)')
    parser.add_argument('--out', type=Path, help='new variant directory (default: <build>/60fps-<package>)')
    args = parser.parse_args()
    if not (args.package.startswith('v') and args.package[1:].isascii() and args.package[1:].isdigit()):
        parser.error('--package must be v followed by a package number')
    build = args.build.resolve()
    out = args.out.resolve() if args.out else build / f'60fps-{args.package}'
    try:
        prepare(build, args.package, args.checkout.resolve(), out, profile)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f'[RED] {exc}')
    print(f'Open {out / LAUNCHER}')


if __name__ == '__main__':
    main()
