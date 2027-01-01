#!/usr/bin/env python3
"""Prepare a separate Mac 60 fps variant from an ACNH build and tmouh's SpeedFix v1.4.6 sources."""

import argparse
from hashlib import sha256
import os
from pathlib import Path
import shlex
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

TOOLS = Path(__file__).resolve().parents[1] / 'dm/tools'
sys.path.insert(0, str(TOOLS))
import nso
import romfs

GAME = '01006F8002326000'
LAUNCHER = 'Play Animal Crossing at 60 FPS.command'
PACING = dict(DM_FPS_TARGET=0, DM_PRESENT_INTERVAL='display', DM_PRESENT_HZ=60, DM_FRAMEGEN=0)
# The patch data stays in the upstream checkout (CC BY-NC 4.0). Select it by the game module's build ID.
MAIN_PATCHES = {
    '5D913CF71EB24CB22C5105B1FA3EFD97': '4a0a2f19627cbca40a4617ba5f05a4fe5ccbc6708e045501d7b509ade85c982e',
    '8F2CB7A9774959C89189C994FE4CC988': '016f2c8d963dff1c0bdd1995aa4982dd06f8a6d8e1884060e48a8939eec67b1e',
    'FCD2BB238ABE99E925B4E452DF1F41F1': 'acc28fe083f5c268c8065ac9397fe726ec5e394f6d9dfc75f7564803d02f5c0d',
    'FF1D1C05670DB6021C85B624A710B963': 'b3c5b6993ae03658c4a2f340f80eefe072c4f0f51bd36d2df96e98d961fb197a',
}
PACK = 'Pack/StaticParam.pack'
PACK_ORIGINAL = '4a3d6530d6430b6b967467f16784f91700a3cd8baad5f5b28fe3c6cfe4983298'
PACK_PATCH = 'd2b0cbe172f966d1294e9850f6c9903b56864aedb9a2e5c729eec32d9fd25ddc'
PACK_60 = '0ac83f400c56185f96258ecf484e41408cca22c541fa701fdbbf2dfdf166fdcb'
BCSV = {
    'Bcsv/ItemNpcFtrActionParam.bcsv': 'fa285b04f48774dadf6bcf1d8c608f8751c1825d1635870ec6e7f274e8e6688d',
    'Bcsv/ItemNpcWherearenFtrActionParam.bcsv': 'c61bf2046ffcb46d3dc6c005c44abbf7584ed9cd43e40ab7c73e720c127188a3',
    'Bcsv/NpcInterest.bcsv': 'eed347d2511367bfdb7803e12d1314fb36a18c873e95306ea05ae473ecf6c7e9',
}


def checked(path, digest):
    data = path.read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError(f'{path}: unexpected SHA-256')
    return data


def records(patch, magic, end):
    """Read the literal, in-place records used by the pinned SpeedFix patches."""
    if not patch.startswith(magic):
        raise ValueError(f'expected a {magic.decode()} patch')
    at = len(magic)
    width = len(end)
    while not (len(patch) == at + width and patch.endswith(end)):
        if at + width + 2 > len(patch):
            raise ValueError('missing IPS end marker or truncated record header')
        offset = int.from_bytes(patch[at:at + width], 'big')
        size = int.from_bytes(patch[at + width:at + width + 2], 'big')
        at += width + 2
        if not size or at + size > len(patch):
            raise ValueError('invalid literal IPS record')
        yield offset, patch[at:at + size]
        at += size


def patch_main(header, module, patch, output):
    for offset, data in records(patch, b'IPS32', b'EEOF'):
        offset -= 0x100  # Atmosphère offsets include the NSO header; the rewriter's image starts at text.
        if offset % 4 or len(data) % 4 or not any(
            start <= offset and offset + len(data) <= start + size for start, size in module.segments
        ):
            raise ValueError(f'SpeedFix record at {offset:#x} is outside an NSO segment or unaligned')
        module.image[offset:offset + len(data)] = data

    # Write a regular uncompressed NSO for the standard rewriter, with the original memory layout and build ID.
    flags, = struct.unpack_from('<I', header, 0x0c)
    struct.pack_into('<I', header, 0x0c, (flags & ~(nso.NSO_ZSTD | 7)) | 0x38)
    with output.open('wb') as f:
        f.write(header)
        for i, (start, size) in enumerate(module.segments):
            segment = memoryview(module.image)[start:start + size]
            struct.pack_into('<I', header, 0x10 + 0x10 * i, f.tell())
            struct.pack_into('<I', header, 0x60 + 4 * i, size)
            header[0xa0 + 0x20 * i:0xc0 + 0x20 * i] = sha256(segment).digest()
            f.write(segment)
        f.seek(0)
        f.write(header)


def write_launcher(path, build, extracted, out):
    run = build / 'run'
    shader_map = build / 'profile' / GAME / 'shader_map.tsv'
    if not shader_map.is_file():
        shader_map = TOOLS.parent / 'games' / GAME / 'shader_map.tsv'
    host = build / 'tools/dmhost'
    for file in (host, shader_map):
        if not file.is_file():
            raise FileNotFoundError(f'{file} is missing. Finish the --platform mac build first.')
    for name in ('save', 'temp'):
        (run / name).mkdir(parents=True, exist_ok=True)
    env = dict(DM_ROOT=build, DM_ROMFS=extracted / 'RomFS.img', DM_ROMFS_OVERLAY=out / 'romfs',
               DM_SAVE=run / 'save', DM_TEMP=run / 'temp', DM_SAVE_SYNC=0, DM_OBSOLETE=build / 'obsolete',
               DM_MSL_DIR=build / 'shader/cache', DM_FONT_DIR=build / 'font', DM_AOC_DIR=build / 'aoc',
               DM_NVN_SHMAP=shader_map, DM_LANG='en-US', DM_WINDOW=1, DM_AUDIO=1, DM_METAL_HUD=1,
               **PACING)
    command = shlex.join(['env', *(f'{key}={value}' for key, value in env.items()), str(host), str(out / 'patched')])
    path.write_text(f'#!/bin/sh\ncd {shlex.quote(str(run))} || exit 1\nexec {command}\n')
    path.chmod(0o755)


def prepare_payload(extracted, stock, speedfix, stage, env):
    """Prepare matching code and data in a private staging directory for either packer."""
    source = extracted / 'ExeFS/main'
    original = source.read_bytes()
    module = nso.load(original, str(source))
    bid = module.build_id[:16].hex().upper()
    if bid not in MAIN_PATCHES:
        raise ValueError(f'no 60 fps SpeedFix for Animal Crossing main build {bid}')
    ips = speedfix / 'switch/atmosphere/exefs_patches/ACNH_60FPS_SpeedFix' / f'{bid}.ips'
    patch = checked(ips, MAIN_PATCHES[bid])
    rom = romfs.Path(extracted / 'RomFS.img')
    pack = bytearray(checked(rom / PACK, PACK_ORIGINAL))
    for offset, data in records(checked(speedfix / 'pack/StaticParam.pack.ips', PACK_PATCH), b'PATCH', b'EOF'):
        if offset + len(data) > len(pack):
            raise ValueError(f'StaticParam.pack record at {offset:#x} is outside the file')
        pack[offset:offset + len(data)] = data
    if sha256(pack).hexdigest() != PACK_60:
        raise ValueError('unexpected patched StaticParam.pack SHA-256')
    mod_rom = speedfix / f'switch60/atmosphere/contents/{GAME}/romfs'
    overlay = {name: checked(mod_rom / name, digest) for name, digest in BCSV.items()}
    overlay[PACK] = pack

    # Borrow the other modules from the stock rewrite of this extraction. A variant is only usable when both the code and the overlay are complete.
    for name in ('main', 'sdk', 'subsdk0'):
        with (extracted / 'ExeFS' / name).open('rb') as f:
            module_id = f.read(0x50)[0x40:0x50].hex()
        if f'# BUILD_ID\t{module_id}' not in (stock / f'{name}.fixups.tsv').read_text().splitlines():
            raise ValueError(f'{stock}: {name} is from a different build than {extracted}')
        if not (stock / f'{name}.patched.bin').is_file():
            raise FileNotFoundError(stock / f'{name}.patched.bin')

    patched = stage / 'patched'
    patched.mkdir(parents=True)
    for file in stock.iterdir():
        if file.is_file() and not file.name.startswith('main.'):
            shutil.copy2(file, patched / file.name)
    for name, data in overlay.items():
        dst = stage / 'romfs' / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
    with TemporaryDirectory(dir=stage, prefix='.main-') as scratch:
        main = Path(scratch) / 'main'
        patch_main(bytearray(original[:0x100]), module, patch, main)
        subprocess.run([sys.executable, str(TOOLS / 'patch_nso.py'), str(main), str(patched), 'main'],
                       env=dict(env, DM_GAME=GAME), check=True)
    with (patched / 'main.patched.bin').open('rb') as rewritten:
        for offset, data in records(patch, b'IPS32', b'EEOF'):
            rewritten.seek(offset - 0x100)
            if rewritten.read(len(data)) != data:
                raise ValueError(f'the rewriter changed a SpeedFix record at {offset - 0x100:#x}')


def prepare(build, package, speedfix, out):
    if out.exists():
        raise FileExistsError(f'{out} already exists. Choose a new --out directory.')
    extracted = build / 'extract' / package
    with TemporaryDirectory(dir=out.parent, prefix=f'.{out.name}-') as scratch:
        stage = Path(scratch) / 'variant'
        stage.mkdir()
        write_launcher(stage / LAUNCHER, build, extracted, out)
        prepare_payload(extracted, build / f'patched_{package}', speedfix, stage, os.environ)
        stage.rename(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('build', type=Path, help='Animal Crossing build folder from --platform mac')
    ap.add_argument('speedfix', type=Path, help='checkout of https://github.com/tmouh/acnh-60fps at bf461498')
    ap.add_argument('--package', default='v2228224', help='extracted package, default v2228224 (3.0.3)')
    ap.add_argument('--out', type=Path, help='new variant directory, default <build>/60fps-<package>')
    args = ap.parse_args()
    if not (args.package.startswith('v') and args.package[1:].isascii() and args.package[1:].isdigit()):
        ap.error('--package must be v followed by a package number')
    build = args.build.resolve()
    out = args.out.resolve() if args.out else build / f'60fps-{args.package}'
    try:
        prepare(build, args.package, args.speedfix.resolve(), out)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f'[RED] {exc}')
    print(f'Open {out / LAUNCHER}')


if __name__ == '__main__':
    main()
