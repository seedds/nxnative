"""Apply reviewed, unit-relative word edits in a Basil XBIN script archive."""
import hashlib
import struct


XBIN = b'XBIN\x34\x12\x02\x00'


def archive_path(settings):
    if len(settings) < 2 or len(settings[0]) != 3:
        raise ValueError('expected a Basil archive path, unit name and SHA-256 followed by word edits')
    path = settings[0][0]
    if any(part in ('', '.', '..') for part in path.split('/')):
        raise ValueError('expected a path relative to the RomFS root')
    return path


def _u32(data, offset):
    if offset + 4 > len(data):
        raise ValueError('truncated Basil archive')
    return struct.unpack_from('<I', data, offset)[0]


def _unit(data, name):
    # Both XBIN headers store their byte length at +8. The two archive layouts
    # store the directory count and offset at +0x1c/+0x20. Each entry points to
    # a counted name and a unit.
    if not data.startswith(XBIN) or _u32(data, 8) != len(data) or _u32(data, 16) not in (0x00020007, 0x00060007):
        raise ValueError('unrecognized Basil archive')
    count, table = _u32(data, 28), _u32(data, 32)
    if table < 36 or table + count * 8 > len(data):
        raise ValueError('invalid Basil unit directory')
    matches = []
    for i in range(count):
        label, start = struct.unpack_from('<II', data, table + i * 8)
        size = _u32(data, label)
        if label + 4 + size > len(data):
            raise ValueError('truncated Basil unit name')
        if size == len(name) and data[label + 4:label + 4 + size] == name:
            matches.append(start)
    if len(matches) != 1:
        raise ValueError(f'expected one Basil unit named {name.decode()}')
    start, = matches
    length = _u32(data, start + 8)
    if length < 40 or start + length > len(data) or data[start:start + 8] != XBIN:
        raise ValueError('invalid Basil unit extent or header')
    return start, data[start:start + length]


def apply(data, settings):
    _, name, digest = settings[0]
    start, unit = _unit(data, name.encode())
    stock, updated = bytearray(unit), bytearray(unit)
    for offset, original, replacement in settings[1:]:
        at = int(offset, 0)
        before, after = bytes.fromhex(original), bytes.fromhex(replacement)
        if at < 0 or at % 4 or len(before) != 4 or len(after) != 4 or unit[at:at + 4] not in (before, after):
            raise ValueError(f'expected the reviewed Basil word at {name}+{offset}')
        stock[at:at + 4] = before
        updated[at:at + 4] = after
    # A repacked dump can already have the selected settings. Restore only those
    # words for the digest, so every other byte of the named controller must match.
    if hashlib.sha256(stock).hexdigest() != digest:
        raise ValueError(f'unrecognized implementation of {name}')
    if updated == unit:
        return data
    return data[:start] + updated + data[start + len(unit):]
