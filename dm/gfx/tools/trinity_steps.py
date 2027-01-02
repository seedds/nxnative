"""Move Scarlet/Violet's two indoor movement accumulators to the native 60 Hz cadence."""
import argparse
import os
from pathlib import Path
import struct
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
for _path in (os.path.join(_HERE, '../../tools'), _HERE):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import romfs   # noqa: E402
from split.compression import oodle_ask, oodle_said, oodle_stop   # noqa: E402
from split.formats import ONEPACK, fb_field, fb_refs, fb_root, fb_vec   # noqa: E402


DESCRIPTOR = 'arc/data.trpfd'
ARCHIVE = 'arc/data.trpfs'
SCRIPT = 'script/lua/bin/release/main/main.blua'
PACK = b'arc/scriptluabinreleasemainmain.blua.trpak'
OLD_STEP = struct.pack('<d', 1 / 30)
NEW_STEP = struct.pack('<d', 1 / 60)
# Each Lua 5.4 prototype compares its accumulator against the double and
# subtracts that same constant when it dispatches a step. The adjacent typed
# constants identify the two loops across assets without a fixed byte offset.
LOOPS = (
    (b'\x04\x8afC0E2CAD0\x03' + bytes(8) + b'\x13', b'\x04\x92FC0150FC2959FFA71'),
    (b'\x13', b'\x04\x92F19F6CA8D7CAC788A\x04\x92FFF664BA8D793018D'),
)


def patch_script(data):
    if not data.startswith(b'\x1bLuaT\x00'):
        raise ValueError('the main script is not a Lua 5.4 chunk')
    needles = [before + OLD_STEP + after for before, after in LOOPS]
    counts = [data.count(needle) for needle in needles]
    if counts == [0, 0]:
        return None
    if counts != [1, 1]:
        raise ValueError(f'expected one match for each indoor movement accumulator, found {counts}')
    script = bytearray(data)
    for (before, _), needle in zip(LOOPS, needles):
        offset = data.index(needle) + len(before)
        script[offset:offset + 8] = NEW_STEP
    return script


def read_archive(source, decode):
    """Return the descriptor, Lua file index, and decoded standalone Lua pack."""
    descriptor = (source / DESCRIPTOR).read_bytes()
    root = fb_root(descriptor)
    matches = [
        i for i, name in enumerate(fb_refs(descriptor, root, 1))
        if descriptor[name + 4:name + 4 + struct.unpack_from('<I', descriptor, name)[0]] == PACK
    ]
    if len(matches) != 1:
        raise ValueError('expected one standalone Trinity Lua pack')
    pack_index = matches[0]
    hashes, count = fb_vec(descriptor, root, 0)
    files = fb_refs(descriptor, root, 2)
    if len(files) != count:
        raise ValueError('the Trinity descriptor file and hash counts differ')
    matches = [
        i for i, table in enumerate(files)
        if (field := fb_field(descriptor, table, 0)) is not None
        and struct.unpack_from('<Q', descriptor, field)[0] == pack_index
    ]
    if len(matches) != 1:
        raise ValueError('expected one file in the Trinity Lua pack')
    index = matches[0]
    file_hash, = struct.unpack_from('<Q', descriptor, hashes + 8 * index)
    with (source / ARCHIVE).open('rb') as stream, romfs.mmap.mmap(stream.fileno(), 0, access=romfs.mmap.ACCESS_READ) as archive:
        if archive[:8] != ONEPACK:
            raise ValueError('invalid Trinity archive signature')
        header = fb_root(archive, struct.unpack_from('<Q', archive, 8)[0])
        start, count = fb_vec(archive, header, 1)
        packs = []
        for (offset,) in struct.iter_unpack('<Q', archive[start:start + 8 * count]):
            pack = fb_root(archive, offset)
            hashes, count = fb_vec(archive, pack, 0)
            if count == 1 and struct.unpack_from('<Q', archive, hashes)[0] == file_hash:
                packs.append(pack)
        if len(packs) != 1:
            raise ValueError('expected one archived pack with the main script hash')
        file, = fb_refs(archive, packs[0], 1)
        method_at, size_at = fb_field(archive, file, 1), fb_field(archive, file, 3)
        method = archive[method_at] if method_at is not None else 0
        size = struct.unpack_from('<Q', archive, size_at)[0] if size_at is not None else 0
        start, stored = fb_vec(archive, file, 4)
        data = archive[start:start + stored]
        if method == 3:
            data = decode(data, size)
        elif method != 0 or stored != size:
            raise ValueError(f'unsupported main script compression {method} ({stored} to {size} bytes)')
    return descriptor, index, data


def remove_file(descriptor, index):
    """Remove the hash and its parallel offset so Trinity looks up a loose file."""
    result = bytearray(descriptor)
    root = fb_root(descriptor)
    hashes, count = fb_vec(descriptor, root, 0)
    files, _ = fb_vec(descriptor, root, 2)
    for i in range(index, count - 1):
        offset, = struct.unpack_from('<I', descriptor, files + 4 * (i + 1))
        struct.pack_into('<I', result, files + 4 * i, offset + 4)
    result[hashes + 8 * index:hashes + 8 * (count - 1)] = descriptor[hashes + 8 * (index + 1):hashes + 8 * count]
    for start in (hashes, files):
        struct.pack_into('<I', result, start - 4, count - 1)
    return result


def decode_script(data, size):
    raw, _ = oodle_ask(data, size)
    if raw is None:
        raise ValueError('the game decoder refused the main script\n' + oodle_said()[-3000:])
    return raw


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('romfs', type=romfs.Path)
    parser.add_argument('overlay', type=Path)
    args = parser.parse_args()
    try:
        descriptor, index, script = read_archive(args.romfs, decode_script)
        update = patch_script(script)
        if update is not None:
            for relative, data in ((SCRIPT, update), (DESCRIPTOR, remove_file(descriptor, index))):
                path = args.overlay / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
    except (ValueError, struct.error) as error:
        parser.exit(1, f'{error}\n')
    finally:
        oodle_stop()


if __name__ == '__main__':
    main()
