"""Consume Longshot Oberon's optional offline prompt generator as a separate program.
Its GPL-3.0 sources and Kenney CC0 fonts live in the game's work folder, never in
the host. Format reference: nx2/prompt_assets.py and nx2/prompt_faces/README.md.
"""
import hashlib
import io
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

import zstandard as zs
from fontTools.ttLib import TTFont

REV = 'bd5c93982f2799055c5f5937959c1c7ae4e10618'
BASE = f'https://raw.githubusercontent.com/rimidalv333/longshot-oberon/{REV}/'
FONT = 'Font2/Scalable/External.Nin_Ounce_NVN2.bfotf.zs'
UI = 'UI/Layout2Archive/Common.Product.100.Nin_Ounce_NVN2.'
TEXTURES, LAYOUTS = UI + 'bntx.zs', UI + 'blarc.zs'
# External font code points in dm_input.h order. Longshot's pad IDs follow SDL.
CODES = (0xe040, 0xe041, 0xe042, 0xe043, 0xe056, 0xe057, 0xe044, 0xe045,
         0xe046, 0xe047, 0xe04b, 0xe04c, 0xe062, 0xe060, 0xe063, 0xe061)
PAD = (1, 0, 3, 2, 7, 8, 9, 10, 15, 16, 6, 4, 13, 11, 14, 12)


def generator(cache, dest, fetch):
    # Execute only verified inputs in a clean temporary copy (including on cache hits).
    for row in Path(__file__).with_name('longshot.sha256').read_text().splitlines():
        digest, name = row.split(maxsplit=1)
        path = cache / name
        if not path.exists() and not fetch:
            raise ValueError(f'{path} missing. Run again with --fetch to download Longshot Oberon {REV}.')
        data = path.read_bytes() if path.exists() else subprocess.check_output(
            ['curl', '-fsSL', '--retry', '2', BASE + name])
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f'checksum mismatch for {path}')
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        out = dest / name
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
    # Oberon's console uses touchpad click as Back. Apple routes the secondary
    # menu button instead. Keep the small button and its leader line together.
    faces = dest / 'nx2/prompt_faces.py'
    data = faces.read_text().replace('parts=_touchpad_back(', 'parts=(')
    for number, button in ((4, 'share'), (5, 'create')):
        data = data.replace(f'/playstation{number}_touchpad_press', f'/playstation{number}_button_{button}')
    faces.write_text(data)
    return dest / 'nx2/prompt_assets.py'


def prepare(source, work, fetch):
    tables = list((source / 'System/Resource').glob('ResourceSizeTable.*.rsizetable.zs'))
    if len(tables) != 1:
        raise ValueError('expected one resource size table')
    table = tables[0].relative_to(source).as_posix()
    files = [FONT, TEXTURES, LAYOUTS, table, 'Pack/ZsDic.pack.zs']
    for name in ('PIL', 'numpy', 'texture2ddecoder', 'astc_encoder', 'archspec'):
        __import__(name)
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        tool = generator(work / 'longshot', Path(tmp) / 'tool', fetch)
        rom = Path(tmp) / 'romfs'
        for name in files:
            (rom / name).parent.mkdir(parents=True, exist_ok=True)
            with (source / name).open('rb') as src, (rom / name).open('wb') as dst:
                shutil.copyfileobj(src, dst)
        assets = work / 'assets'
        subprocess.run([sys.executable, '-I', '-B', str(tool), '--romfs', str(rom), '--out', str(assets),
                        '--faces', 'switch,xbox,ps4,ps5'], check=True, env=dict(os.environ, TMPDIR=tmp))
    return assets, table


def bind_font(blob, face, buttons):
    # Decode the game's word-wrapped OpenType container. Keep the generated font's
    # allowance in the resource table. Only public code points are needed at launch.
    mask = int.from_bytes(blob[:4], 'little') ^ 0x18029a7f
    def transform(data):
        return bytes(b ^ (mask >> (8 * (n % 4)) & 255) for n, b in enumerate(data))
    font = TTFont(io.BytesIO(transform(blob[8:])), recalcTimestamp=False)
    base = 0xf700 + 32 * ('switch', 'xbox', 'ps4', 'ps5').index(face)
    for sub in font['cmap'].tables:
        cmap = sub.cmap
        for code, pad in zip(CODES, buttons):
            cmap[code] = cmap[base + pad]
        for i, code in enumerate((0xe049, 0xe064, 0xe065)):
            if base + 24 + i in cmap:
                cmap[code] = cmap[base + 24 + i]
        sub.cmap = {c: glyph for c, glyph in cmap.items() if c < 0xf000}
    out = io.BytesIO()
    font.save(out)
    body = out.getvalue()
    if len(body) > len(blob) - 8:
        raise ValueError('font exceeds generated size table')
    return blob[:8] + transform(body.ljust(len(blob) - 8, b'\0'))


def apply_runs(data, file, magic, enabled):
    with file.open('rb') as src:
        header, count = struct.unpack('<4sI', src.read(8))
        if header != magic:
            raise ValueError(f'unexpected format in {file}')
        for _ in range(count):
            a, b, c, _, n = struct.unpack('<4BI', src.read(8))
            use = enabled(a, b, c)
            for _ in range(n):
                offset, size = struct.unpack('<II', src.read(8))
                if offset + size > len(data):
                    raise ValueError(f'patch exceeds resource in {file}')
                block = src.read(size)
                if len(block) != size:
                    raise ValueError(f'truncated patch in {file}')
                if use:
                    data[offset:offset + size] = block


def layout(assets, face, buttons):
    data = bytearray((assets / 'Common.blarc').read_bytes())
    # Reserve actual face positions first. An action assigned to a shoulder
    # uses a spare slot on the four-way Talk ring.
    places = [PAD.index(p) if p < 4 else None for p in buttons[:4]]
    for i, p in enumerate(places):
        if p is None:
            places[i] = i if i not in places else next(j for j in range(4) if j not in places)
    if places != list(range(4)):
        apply_runs(data, assets / 'ring.bin', b'HPRG', lambda group, button, slot: places[button] == slot)
    hint = (assets / face / 'hint.bin').read_bytes()
    magic, n = struct.unpack_from('<4sI', hint)
    if magic != b'HPHN' or n != max(PAD) + 1:
        raise ValueError('unknown hint format')
    extra = struct.unpack_from(f'<{n}f', hint, 8)
    # L R Y X A, anchored at A. The accompanying text follows the leftmost note.
    widths = [extra[buttons[b]] for b in (6, 7, 3, 2)]
    shifts = [sum(widths[i:]) for i in (0, 1, 2, 3, 4, 0)]
    for offset, slot, x in struct.iter_unpack('<IB3xf', hint[12 + 4 * n:]):
        struct.pack_into('<f', data, offset, x - shifts[slot])
    return data


def overlay(prepared, face, key):
    assets, table = prepared
    buttons = [PAD[key.index(format(i, 'x'))] for i in range(16)]
    compress = zs.ZstdCompressor(level=3).compress
    yield table, (assets / 'rsizetable.zs').read_bytes()
    yield FONT, compress(bind_font((assets / 'External.bfotf').read_bytes(), face, buttons))
    yield LAYOUTS, compress(layout(assets, face, buttons))
    data = bytearray((assets / 'Common.bntx').read_bytes())
    apply_runs(data, assets / face / 'textures.bin', b'HPTX', lambda b, pad, _: b == 255 or buttons[b] == pad)
    yield TEXTURES, compress(data)
