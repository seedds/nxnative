"""Generate a checked docked canvas overlay from the player's own RomFS."""
import hashlib
from pathlib import Path
import re
import runpy
import struct

import decomp
import romfs


def profile_for(game_id):
    if not re.fullmatch('[0-9A-F]{16}', game_id):
        return None
    recipe = Path(__file__).resolve().parents[1] / 'games' / game_id / 'canvas.py'
    return runpy.run_path(str(recipe)) if recipe.is_file() else None


def edit(data, digest, edits):
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError('unexpected resource revision')
    result = bytearray(data)
    for off, old, new in edits:
        fmt = '<I'
        if result[off:off + 4] != struct.pack(fmt, old):
            raise ValueError(f'unexpected value at {off:#x}')
        struct.pack_into(fmt, result, off, new)
    return bytes(result)


def resources(root, profile, zstd):
    root = romfs.Path(root)
    files = {}
    for name, (source, digest, edits) in profile['FILES'].items():
        raw = (root / source).read_bytes()
        try:
            data = edit(zstd.decompress(raw), digest, edits)
        except ValueError as e:
            raise ValueError(f'{name}: {e}') from e
        files[name] = zstd.compress(data, level=16)
        if zstd.decompress(files[name]) != data:
            raise ValueError(f'{name}: compression round trip failed')
    limits = [value for pair in profile['CAPACITIES'] for value in pair[:2]]
    fields = [profile['BUILD'], 'native-v1', profile['STOCK_WIDTH'], profile['SCENE_WIDTH'], profile['MAX_UPSCALE'], *limits]
    files['.canvas-4k'] = ('\t'.join(map(str, fields)) + '\n').encode()
    return files


def for_app(game_id, patched, root):
    """Only a verified pair of window hooks and the matching resource revision qualify."""
    profile = profile_for(game_id)
    if not profile:
        return None
    path = Path(patched) / 'main.fixups.tsv'
    if not path.is_file():
        return None
    keys = dict(re.findall(r'^# (\w+)\t(\S+)', path.read_text(), re.M))
    if keys.get('NATIVE_CANVAS') != '1' or keys.get('BUILD_ID') != profile['BUILD']:
        return None
    zstd = decomp.zstd_mod()
    try:
        return resources(root, profile, zstd)
    except (KeyError, zstd.ZstdError) as e:
        raise ValueError(f'cannot read compressed 4K resources: {e}') from e


def write(folder, files):
    for name, raw in files.items():
        dest = folder / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
